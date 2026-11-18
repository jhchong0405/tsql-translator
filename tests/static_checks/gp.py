"""Static checks of group gp (no engine, no database).
"""

import collections
import datetime
import hashlib
import importlib.util
import json
import re
import sys
from decimal import Decimal
from fractions import Fraction

TYPE = r"[a-z]+(?:\(\d+(?:, ?\d+)?\))?"
LITERAL = r"'[^']*'|[-+0-9.E]+"
CAST_FORM = re.compile(r"^SELECT CONVERT\(varchar\(\d+\), (CAST|TRY_CAST)\(CAST\((?P<lit>%s) AS (?P<src>%s)\) AS "
                       r"(?P<tgt>%s)\)(?:, \d+)?\)$" % (LITERAL, TYPE, TYPE))
CONVERT_FORM = re.compile(r"^SELECT CONVERT\(varchar\(\d+\), CONVERT\((?P<tgt>%s), CAST\((?P<lit>%s) AS (?P<src>%s)\)\)"
                          r"(?:, \d+)?\)$" % (TYPE, LITERAL, TYPE))
FLOAT_LITERAL = re.compile(r"^SELECT CONVERT\(varchar\(\d+\), (?P<lit>[-+0-9.]+E[-+]?[0-9]+), 3\)$")
DAY_ZERO = datetime.datetime(1900, 1, 1)


def _modules(env):
    path = str(env.tool_dir)
    if path not in sys.path:
        sys.path.insert(0, path)
    from tsql_translator import tsql_facts
    from tsql_translator import tsql_facts_data
    return tsql_facts, tsql_facts_data


def _tool(env):
    spec = importlib.util.spec_from_file_location("tsql_target_facts_tool", env.tool_dir / "tools" /
                                                  "tsql_target_facts.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _parse(sql):
    found = CAST_FORM.match(sql)
    if found:
        return found.group(1), found.group("lit"), found.group("src"), found.group("tgt")
    found = CONVERT_FORM.match(sql)
    if found:
        return "CONVERT", found.group("lit"), found.group("src"), found.group("tgt")
    found = FLOAT_LITERAL.match(sql)
    if found:
        return "CAST", found.group("lit"), "float", "float"
    return None


def _days_text(days, small):
    per = 1440 if small else 25920000
    count = days * per
    if count.denominator != 1:
        return None
    day, tick = divmod(count.numerator, per)
    date = (DAY_ZERO + datetime.timedelta(days=day)).strftime("%Y-%m-%d").rjust(10, "0")
    if small:
        return "%s %02d:%02d:00.000" % (date, tick // 60, tick % 60)
    second, rest = divmod(tick, 300)
    return "%s %02d:%02d:%02d.%03d" % (date, second // 3600, second // 60 % 60, second % 60, (rest * 10 + 1) // 3)


def _same(facts, form, target, got, text):
    if isinstance(got, facts.Raise):
        if form == "TRY_CAST":
            return text == "NULL"
        return text.startswith("Msg %s:" % got.msg) if got.msg is not None else text.startswith("Msg ")
    if text.startswith("Msg ") or text == "NULL":
        return False
    name, _, scale = facts.target_parts(target)
    if name in ("datetime", "smalldatetime"):
        return _days_text(got, name == "smalldatetime") == text
    if name in ("real", "float"):
        return float(text) == float(got)
    if name == "decimal":
        digits = text.split(".")[1] if "." in text else ""
        return Fraction(Decimal(text)) == got and len(digits) == scale
    return Fraction(Decimal(text)) == got


def replay(facts, data):
    """(counts, mismatches, pairs) of the replay of the measured facts ``data`` (the parsed JSON) through the model of
    ``facts``: every CAST, TRY_CAST and CONVERT of a literal of a number family to a target that ``facts.final``
    plans; ``pairs`` the (target, family) pairs that the replay reached."""
    counts = collections.Counter()
    bad = []
    pairs = set()
    for families in data["targets"].values():
        for fields in families.values():
            for value in fields.values():
                if not isinstance(value, dict):
                    continue
                evidence = value.get("evidence")
                for item in ([evidence] if isinstance(evidence, dict) else evidence or []):
                    runs = [(item.get("sql", ""), item.get("result", ""))]
                    runs += [(item[k]["sql"], item[k]["result"]) for k in ("try_cast", "convert")
                             if isinstance(item.get(k), dict)]
                    for sql, result in runs:
                        parsed = _parse(sql)
                        if parsed is None:
                            counts["not a CAST of a literal"] += 1
                            continue
                        form, text, source, target = parsed
                        family, precision, scale = facts.target_parts(source)
                        if facts.final(target, family) is None:
                            counts["outside the plans"] += 1
                            continue
                        got = facts.convert(target, family, facts.source_value(family, text, precision, scale))
                        counts["replayed"] += 1
                        pairs.add((facts.target_parts(target)[0], facts.FAMILY_NAMES.get(family, family)))
                        if _same(facts, form, target, got, result):
                            counts["match"] += 1
                        else:
                            bad.append("%s %s: %s gives %s, the model %s" % (item.get("id"), form, sql[25:140],
                                                                             result[:50], got))
    return counts, bad, pairs


def facts_table(env):
    """Step 2: the facts table is the text that the tool writes from the measured facts (one owner of the
    target-type facts), and it names its source by digest."""
    facts, data = _modules(env)
    raw = (env.tool_dir / "tools" / "tsql_target_facts.json").read_bytes()
    tool = _tool(env)
    text = tool.facts_text(raw)
    env.check("tsql_facts_data.py is the text of tools/tsql_target_facts.py --write",
              text == env.source("tsql_facts_data.py"), "run python -I -B tools/tsql_target_facts.py --write")
    env.check("the facts table names the digest of its JSON", data.DIGEST == hashlib.sha256(raw).hexdigest(),
              data.DIGEST)
    rows, targets, pairs = facts.facts_counts()
    env.check("the facts table holds 21 target types and every fact field of the JSON",
              targets == 21 and rows == len(tool.fact_rows(json.loads(raw))), (rows, targets, pairs))
    env.check("the facts count 1,861 facts of 2,812 SQL Server statements (1,857 of 2,804 before "
              "the 4 bound facts of the corrected roles)", data.COUNTS[:2] == (1861, 2812), data.COUNTS)


def facts_replay(env):
    """Step 2: the model of ``tsql_facts`` (the source value of a literal, the rounding, its step, the range and the
    error number of each bound) gives the SQL Server result of every measured fact of a number family converted to a
    number, datetime or smalldatetime target, in CAST, TRY_CAST and CONVERT."""
    facts, _ = _modules(env)
    data = json.loads((env.tool_dir / "tools" / "tsql_target_facts.json").read_text(encoding="utf-8"))
    counts, bad, pairs = replay(facts, data)
    env.check("the model replays at least 1,000 measured facts", counts["replayed"] >= 1000, dict(counts))
    env.check("the model gives the SQL Server result of every replayed fact", not bad, "; ".join(bad[:6]))
    for target in facts.NUMBER_TARGETS:
        reached = sorted(family for name, family in pairs if name == target)
        env.check("the replay reaches %s from the number families" % target, len(reached) >= 5, reached)


def facts_literals(env):
    """Step 4: a literal is its SQL Server source value before the target rounds it: 1.00105E0 is the binary64
    1.00104999.., which money rounds to 1.0010 (the decimal text would give 1.0011); a subnormal float literal is
    0; a real literal is its binary32 value."""
    facts, _ = _modules(env)
    value = facts.source_value("float", "1.00105E0")
    env.check("1.00105E0 is its binary64 value", value == Fraction(1.00105), value)
    env.check("CAST(1.00105E0 AS money) is 1.0010", facts.convert("money", "float", value) == Fraction("1.0010"),
              facts.convert("money", "float", value))
    env.check("CAST(1.00105 AS money) is 1.0011",
              facts.convert("money", "decimal", facts.source_value("decimal", "1.00105", 6, 5)) == Fraction("1.0011"))
    env.check("a subnormal float literal is 0", facts.source_value("float", "1E-310") == 0)
    env.check("CAST(-53691 AS int) to datetime raises Msg 8115",
              facts.convert("datetime", "int", Fraction(-53691)) == facts.Raise(8115))
    env.check("CAST(-1 AS bigint) to smalldatetime raises Msg 8115",
              facts.convert("smalldatetime", "bigint", Fraction(-1)) == facts.Raise(8115))


ROLES = ("min", "max", "error_below", "error_above")


def _reads(env):
    spec = importlib.util.spec_from_file_location("tsql_read_cast_matrix_gp", env.tool_dir / "tools" /
                                                  "tsql_read_cast_matrix.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def role_rows(facts, data):
    """[(target key, family key, role, evidence item, (form, literal, source, target), plan, exact, result)] of the
    bound rows (``ROLES``) of the JSON ``data`` whose evidence is a CAST of a literal to a target that ``facts.final``
    plans: the exact source value and the model result."""
    out = []
    for target_key, families in data["targets"].items():
        for family_key, fields in families.items():
            for role in ROLES:
                value = fields.get(role)
                if not isinstance(value, dict):
                    continue
                evidence = value.get("evidence")
                item = evidence if isinstance(evidence, dict) else (evidence or [{}])[0]
                parsed = _parse(item.get("sql", ""))
                if parsed is None:
                    continue
                family, precision, scale = facts.target_parts(parsed[2])
                plan = facts.final(parsed[3], family)
                if plan is None:
                    continue
                exact = facts.source_value(family, parsed[1], precision, scale)
                out.append((target_key, family_key, role, item, parsed, plan, exact,
                            facts.convert(parsed[3], family, exact)))
    return out


def role_problem(facts, reads, role, item, parsed, plan, exact, got, value=None):
    """None when a bound row holds its role in the model, else why not: a min or max row converts, and its result is
    the bound of the model (``Final.low``, ``Final.high``) or the next source value outward raises (no source value
    lies nearer the bound); an error_below or error_above row raises the error of its row, on its side of the range,
    and it is just outside: its rounded value is the first step outside, or the next source value inward converts.
    ``value`` the value field of the role (the result of its evidence)."""
    _, _, source, target = parsed
    family = facts.target_parts(source)[0]
    spec = reads.required_source(source)
    if value is not None and value != item.get("result"):
        return "the value of the role is not the result of its evidence"
    if role in ("min", "max"):
        if isinstance(got, facts.Raise):
            return "raises in the model"
        bound = plan.low if role == "min" else plan.high
        nearer = reads._side(spec, exact, "below" if role == "min" else "above") if spec else None
        if got != bound and not (nearer is None or isinstance(facts.convert(target, family, nearer), facts.Raise)):
            return "the result %s is not the bound and the next source value %s converts" % (got, nearer)
        return None
    if not isinstance(got, facts.Raise):
        return "converts in the model (%s)" % got
    if item.get("msg") is not None and got.msg is not None and item["msg"] != got.msg:
        return "Msg %s, the model Msg %s" % (item["msg"], got.msg)
    rounded = facts.round_value(plan, exact)
    if not (rounded < plan.low if role == "error_below" else rounded > plan.high):
        return "not on its side of the range"
    first = plan.step is not None and rounded == (plan.low - plan.step if role == "error_below"
                                                  else plan.high + plan.step)
    inward = reads._side(spec, exact, "above" if role == "error_below" else "below") if spec else None
    if not first and (inward is None or isinstance(facts.convert(target, family, inward), facts.Raise)):
        return "not just outside: the next source value inward %s raises" % inward
    return None


def bound_roles(facts, reads, data):
    """(rows checked, [problem]) of every bound row of ``data`` (``role_rows``, ``role_problem``)."""
    rows = role_rows(facts, data)
    bad = []
    for target_key, family_key, role, item, parsed, plan, exact, got in rows:
        value = data["targets"][target_key][family_key][role].get("value")
        problem = role_problem(facts, reads, role, item, parsed, plan, exact, got, value)
        if problem:
            bad.append("%s/%s %s %s: %s" % (target_key, family_key, role, item.get("id"), problem))
    return len(rows), bad


def facts_roles(env):
    """The roles min, max, error_below and
    error_above of the facts are checked against the model, not only their statement results (65378 and 65379 were
    the max and error_above of smalldatetime, whose range ends at day 65535). Each bound row holds its role
    (``role_problem``), and the replay of a copy with the old smalldatetime rows fails (negative control)."""
    facts, _ = _modules(env)
    reads = _reads(env)
    data = json.loads((env.tool_dir / "tools" / "tsql_target_facts.json").read_text(encoding="utf-8"))
    checked, bad = bound_roles(facts, reads, data)
    env.check("every bound row of a planned pair holds its role in the model (%d rows: min and max just inside, "
              "error_below and error_above just outside, with their error)" % checked, checked >= 200 and not bad,
              "; ".join(bad[:6]))
    sdt = data["targets"]["smalldatetime"]
    want = {("int", "max"): "d0000", ("int", "error_above"): "d0001", ("bigint", "max"): "d0004",
            ("bigint", "error_above"): "d0005", ("float", "max"): "d0008", ("float", "error_above"): "d0009",
            ("decimal", "max"): "d0012", ("decimal", "error_above"): "d0013", ("money", "max"): "d0016",
            ("money", "error_above"): "d0017", ("money", "error_below"): "c1366", ("real", "max"): "q0000",
            ("real", "error_above"): "d0021", ("real", "error_below"): "q0001"}
    got = {key: sdt[key[0]][key[1]]["evidence"]["id"] for key in want}
    got.update({("datetime real", role): data["targets"]["datetime"]["real"][role]["evidence"]["id"]
                for role in ("max", "error_below")})
    want.update({("datetime real", "max"): "q0002", ("datetime real", "error_below"): "q0003"})
    env.check("the corrected roles: smalldatetime max day 65535 and error_above day 65536 (facts d0000 to d0017), "
              "money -0.0004 below (c1366), real from the measured q0000 and q0001 and d0021; datetime from real "
              "q0002 and q0003", got == want, {k: v for k, v in got.items() if want.get(k) != v})
    broken = json.loads(json.dumps(data))
    fields = broken["targets"]["smalldatetime"]["int"]
    old = {item["id"]: item for item in fields["range_facts"]["evidence"]}
    fields["max"]["evidence"], fields["error_above"]["evidence"] = old["c1319"], old["c1320"]
    fields["max"]["value"], fields["error_above"]["value"] = old["c1319"]["result"], old["c1320"]["result"]
    _, bad = bound_roles(facts, reads, broken)
    env.check("negative control: the old smalldatetime/int rows (max 65378, error_above 65379) fail the role check",
              len(bad) == 2 and all("smalldatetime/int" in b for b in bad), bad)


def _flat(sql):
    return " ".join((sql or "").split())


def real_functions(env):
    """A scalar
    function whose result type is float computes on the double of its real argument (DECLARE @r real = 16777216;
    SELECT ABS(@r) + CAST(1 AS real) is 16777217; SQRT of the real 2 is 1.4142135623730951); native ABS, CEILING,
    FLOOR, ROUND and SIGN of a REAL or BINARY_FLOAT, and Oracle SQRT, EXP, LN and the trigonometric functions,
    kept binary32. Oracle ROUND of a BINARY_DOUBLE returns a NUMBER, which BINARY_FLOAT arithmetic read in binary32
    (ROUND(@f, 0) + CAST(1 AS real) gave 16777216): it is TO_BINARY_DOUBLE(<the exact binary round>)."""
    cases = (("DECLARE @r real = 16777216; SELECT ABS(@r) + CAST(1 AS real) AS v", "ABS"),
             ("DECLARE @r real = 2; SELECT SQRT(@r) AS v", "SQRT"), ("DECLARE @r real = 2; SELECT EXP(@r) AS v", "EXP"),
             ("DECLARE @r real = 0.1; SELECT SIN(@r) AS v", "SIN"),
             ("DECLARE @r real = 16777216; SELECT CEILING(@r) + CAST(1 AS real) AS v", "CEIL"),
             ("SELECT id, FLOOR(e_real) + CAST(1 AS real) AS v FROM w_edge", "FLOOR"))
    for text, name in cases:
        for target, needle in (("oracle", "%s(TO_BINARY_DOUBLE(" % name), ("postgres", "AS DOUBLE PRECISION)")):
            result = env.translate(text, target)
            sql = _flat(result.sql) if result.ok else ""
            env.check("%s: %s of a real reads its double" % (target, name), result.ok and needle in sql
                      and (target == "oracle" or "%s(" % name in sql), result.refusal or sql[:300])
    result = env.translate("DECLARE @f float = 16777216; SELECT ROUND(@f, 0) + CAST(1 AS real) AS v", "oracle")
    sql = _flat(result.sql) if result.ok else ""
    env.check("oracle: ROUND of a float is a BINARY_DOUBLE", result.ok
              and "TO_BINARY_DOUBLE( CASE WHEN 16777216.0E0D IS NULL THEN NULL" in sql, result.refusal or sql[:300])
    result = env.translate("DECLARE @f float = 1.5; SELECT ROUND(@f, 0, 1) AS v", "oracle")
    sql = _flat(result.sql) if result.ok else ""
    env.check("oracle: ROUND(float, n, 1) is a BINARY_DOUBLE", result.ok
              and "TO_BINARY_DOUBLE( CASE WHEN 1.5E0D IS NULL THEN NULL" in sql
              and "TRUNC( CAST(ABS(1.5E0D) * POWER(2D," in sql, result.refusal or sql[:300])


def cot_ratio(env):
    """COT(x) is COS(x) / SIN(x) in binary64 on SQL Server 2022; COT(0) stays an error on
    PostgreSQL (Msg 3623) and a volatile argument is refused (named twice)."""
    for target in env.targets:
        result = env.translate("SELECT COT(e_flt) AS v FROM w_edge", target)
        sql = _flat(result.sql) if result.ok else ""
        env.check("%s: COT is COS / SIN" % target, result.ok and "COS(" in sql and "SIN(" in sql and "TAN(" not in sql
                  and "COT(" not in sql.upper().replace("CASE", ""), result.refusal or sql[:300])
        result = env.translate("SELECT COT(RAND()) AS v", target)
        env.check("%s: COT of a random value is refused" % target, not result.ok and result.refusal.id == "R25",
                  result.refusal or result.sql)


def percentile_rewrite(env):
    """The star of a PERCENTILE_CONT select is its source columns (t__.* showed the helper column
    arr__ / n__); a constant fraction below 0, above 1 or NULL raises Msg 8727 and a fraction that reads a column Msg
    8726 (the rewrite gave NULL or a value); the Oracle qualifier keeps the quotes of the source name ([a b] gave
    ``a b.*``)."""
    star = "SELECT t.*, PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY t.x) OVER () AS p FROM (VALUES (10),(20)) t(x)"
    for target in env.targets:
        result = env.translate(star, target)
        sql = _flat(result.sql) if result.ok else ""
        env.check("%s: the star of a PERCENTILE_CONT select is its source columns" % target,
                  result.ok and sql.startswith("SELECT t__.x, ") and "t__.*" not in sql.split(" FROM ")[0],
                  result.refusal or sql[:200])
        for text, message in (("PERCENTILE_CONT(2)", "outside of range [0, 1]"),
                              ("PERCENTILE_CONT(-0.1)", "outside of range [0, 1]"),
                              ("PERCENTILE_CONT(NULL)", "outside of range [0, 1]"),
                              ("PERCENTILE_CONT(1.0 + 1)", "outside of range [0, 1]"),
                              ("PERCENTILE_CONT(x / 10.0)", "must be a constant")):
            result = env.translate("SELECT %s WITHIN GROUP (ORDER BY x) OVER () AS v FROM (VALUES (10),(20)) t(x)"
                                   % text, target)
            env.check("%s: %s is refused (%s)" % (target, text, message), not result.ok
                      and message in result.refusal.message, result.refusal or result.sql)
        result = env.translate("DECLARE @f float = 2; SELECT PERCENTILE_CONT(@f) WITHIN GROUP (ORDER BY x) OVER () AS v "
                               "FROM (VALUES (10),(20)) t(x)", target)
        env.check("%s: a variable fraction of 2 is refused" % target, not result.ok, result.sql)
        result = env.translate("SELECT PERCENTILE_CONT(0.25) WITHIN GROUP (ORDER BY x) OVER () AS v FROM (VALUES "
                               "(10),(20)) t(x)", target)
        env.check("%s: a fraction of 0.25 translates" % target, result.ok, result.refusal)
    result = env.translate("SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY [a b].x) OVER () AS p FROM (VALUES (10),"
                           "(20)) AS [a b](x)", "oracle")
    sql = _flat(result.sql) if result.ok else ""
    env.check("oracle: the qualifier of a quoted source keeps its quotes", result.ok and '"a b".*' in sql,
              result.refusal or sql[-200:])


CHECKS = [facts_table, facts_replay, facts_literals, facts_roles, real_functions, cot_ratio, percentile_rewrite]
