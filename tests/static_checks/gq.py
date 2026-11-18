"""Static checks of group gq (no engine, no database).

The generator of the conversion table (``tools/tsql_read_cast_matrix.py``) derives the required cells of each key
(source family and class, target family and class, shape, syntax; the engine of the measurement) from the facts
model (``tsql_facts.final``, ``source_value``, ``convert``), and a CAST or TRY_CAST entry of a number family to a
number type, datetime or smalldatetime is certified exactly when the required cells of its keys are measured and
pass. No engine: the measurements here are synthetic.

* ``required_cover``: the generator gives the required cells of each listed target and source family (column and
  expression shapes, CAST and TRY_CAST, the literal shape of the literal families): just inside and just outside
  each bound that the source reaches, the binary64 neighbours of a grid midpoint, the decimal tie, the second and
  day carries, and the facts examples (CAST(1.00105E0 AS smallmoney) is 1.0010, CAST(CAST(-53691 AS int) AS
  datetime) raises Msg 8115); a literal is its SQL Server source value and takes the plan of the run-time value, also
  in TRY_CAST; the T-SQL parses and translates with no internal refusal.
* ``required_rule``: the generator certifies a key with complete required cells (the mark "required:<cells>"),
  refuses it when a required cell is missing, fails on the engine, or has a SQL Server result that the model does
  not give, keeps the parameter classes of the complete keys only, refuses an "assign" entry of a bounds pair of its
  own, and leaves a pair outside the rule alone; without a required index it keeps step 1 (every bounds pair refused)
  required mark, and without the filter of the required keys a measurement without a required cell certifies.
* ``roles_match_points``: the bound points of the required cells put each corrected bound role of the facts
  on its side of the range.
* ``reference_compare``: the compare of a SQL Server reference with the model reads the texts of the harness.
* ``table_state``: the committed table is the state of a step: before step 4 every entry of a step-1 pair is
  refused; a table of step 4 certifies a CAST or TRY_CAST entry of a planned pair only with the required mark.
* ``required_evidence``: a key certifies only from complete evidence: its class pairs only, and each evidence field of
a required row, removed or changed, refuses the key.

``required_verdict`` is the check of the pinned conversions of groups GB, GV and GX: certified exactly when the
required evidence exists.
"""

import ast
import contextlib
import datetime
import hashlib
import importlib.util
import io
import json
import math
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

_TOOL = {}
BOUNDS = "bounds and the grid"


def _reads(env):
    module = _TOOL.get("reads")
    if module is None:
        path = env.tool_dir / "tools" / "tsql_read_cast_matrix.py"
        spec = importlib.util.spec_from_file_location("tsql_read_cast_matrix_gq", str(path))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _TOOL["reads"] = module
    return module


def _facts(env):
    if str(env.tool_dir) not in sys.path:
        sys.path.insert(0, str(env.tool_dir))
    from tsql_translator import tsql_facts
    return tsql_facts


def _cells(env):
    found = _TOOL.get("cells")
    if found is None:
        found = _TOOL["cells"] = _reads(env).required_cells()
    return found


def required_verdict(env, text, target, mode, source, target_type, syntax, shape, sql_ok=None):
    """(ok, detail) of a pinned conversion: the entry that ``tsql_convert.lookup`` finds certifies it only with the
    required mark of complete cells, and then the translation goes through (``sql_ok`` of its SQL); an entry that
    does not certify it refuses the translation (R25), with the text of the bounds when the bounds rule refused it."""
    from tsql_translator import tsql_convert as tc
    reads = _reads(env)
    result = env.translate(text, target, mode)
    entry = tc.lookup(source, target_type, target, mode, syntax, shape=shape)
    state, count = reads.required_mark(entry)
    if entry is not None and entry.recipe != tc.RECIPE_REFUSE:
        ok = state == "certified" and count > 0 and result.ok and (sql_ok is None or sql_ok(result.sql or ""))
    else:
        ok = not result.ok and result.refusal.id == "R25" and (
            entry is None or BOUNDS not in entry.validation or BOUNDS in result.refusal.message)
    detail = (entry.recipe if entry is not None else None, (entry.evidence[:2] if entry is not None else None),
              state, (result.refusal.id, result.refusal.message[:160]) if not result.ok
              else " ".join((result.sql or "").split())[:200])
    return ok, detail


def _families(reads):
    """{(source family, class): source type} of every source family of the required cells."""
    out = {}
    for target in reads.REQUIRED_TARGETS:
        for source in reads.REQUIRED_SOURCES + tuple(reads._decimal_sources(target)):
            key = reads.required_key(source, target, "column", "cast")
            out.setdefault(key[:2], source)
    return out


def _by(cells):
    out = {}
    for c in cells:
        out[(c["source"], c["type"], c["shape"], c["syntax"], c["tag"])] = c
    return out


def _value(cell):
    numerator, _, denominator = cell["required"]["value"].partition("/")
    return Fraction(int(numerator), int(denominator))


def required_cover(env):
    reads = _reads(env)
    tf = _facts(env)
    cells = _cells(env)
    ids = [c["id"] for c in cells]
    prefixes = (reads.PREFIX, reads.IMPLICIT_PREFIX, reads.HELD_PREFIX)
    env.check("the required cells have unique ids under their own prefix %s (%d cells), which no other set uses"
              % (reads.REQUIRED_PREFIX, len(ids)),
              cells and len(ids) == len(set(ids)) and all(i.startswith(reads.REQUIRED_PREFIX) for i in ids)
              and not any(p.startswith(reads.REQUIRED_PREFIX) or reads.REQUIRED_PREFIX.startswith(p)
                          for p in prefixes) and "required" in reads.SETS,
              len(ids) - len(set(ids)))
    keys = {tuple(c["required"]["key"]) for c in cells}
    families = _families(reads)
    literal_families = {("int", ""), ("money", ""), ("float", "")} | {
        f for f in families if f[0] == "decimal" and f[1].endswith("s1")}
    missing = []
    for target in reads.REQUIRED_TARGETS:
        for family, source in families.items():
            t_class = reads.required_key(source, target, "column", "cast")[2:4]
            shapes = ("column", "expression") + (("literal",) if family in literal_families else ())
            for shape in shapes:
                for syntax in reads.REQUIRED_SYNTAXES:
                    if family + t_class + (shape, syntax) not in keys:
                        missing.append((family, target, shape, syntax))
    env.check("the generator gives required cells for each listed target (%d) and source family (%d: the int "
              "types, bit, money, smallmoney, float, real and the 8 decimal classes) in the column and expression "
              "shapes, the literal shape of the literal families, with CAST and TRY_CAST"
              % (len(reads.REQUIRED_TARGETS), len(families)), not missing, missing[:6])

    by = _by(cells)
    gaps = []
    for target in reads.REQUIRED_TARGETS:
        for source in reads.REQUIRED_SOURCES + tuple(reads._decimal_sources(target)):
            spec = reads.required_source(source)
            plan = tf.final(target, spec["name"])
            for side, point in reads._bound_points(plan):
                if not spec["low"] < point < spec["high"]:
                    continue
                inside = by.get((source, target, "req_expr", "cast", side + ("_below" if side == "hi" else "_above")))
                outside = by.get((source, target, "req_expr", "cast", side + ("_above" if side == "hi" else "_below")))
                twin = outside and by.get((source, target, "req_expr", "try_cast", outside["tag"]))
                if not (inside and outside and twin and inside["required"]["expect"].startswith("value:")
                        and outside["required"]["expect"].startswith("raise:")
                        and twin["required"]["expect"] == "null"):
                    gaps.append((source, target, side))
    env.check("each bound that a source reaches has a cell just inside (a value) and just outside (an error; NULL "
              "in TRY_CAST)", not gaps, gaps[:6])

    neighbours = []
    for target in ("smallmoney", "money", "decimal(10,3)", "datetime", "smalldatetime", "real", "int"):
        for tag in ("grid0", "gridn0", "hi", "lo"):
            below = by.get(("float", target, "req_expr", "cast", tag + "_below"))
            above = by.get(("float", target, "req_expr", "cast", tag + "_above"))
            at = by.get(("float", target, "req_expr", "cast", tag + "_at"))
            if below is None or above is None:
                neighbours.append((target, tag, "missing"))
                continue
            step = math.nextafter(float(_value(below)), math.inf)
            if at is not None:
                ok = step == float(_value(at)) and math.nextafter(step, math.inf) == float(_value(above))
            else:
                ok = step == float(_value(above))
            if not ok:
                neighbours.append((target, tag))
    env.check("a float source has the binary64 neighbours (math.nextafter) of each grid midpoint and bound point",
              not neighbours, neighbours[:6])

    carries = [(source, tag) for source in ("float", "decimal(18,10)", "real")
               for tag in ("carry_s_below", "carry_s_above", "carry_d_below", "carry_d_above", "carry_dn_below",
                           "carry_dn_above")
               if (source, "datetime", "req_col", "cast", tag) not in by]
    carries += [("smalldatetime", tag) for tag in ("carry_d_below", "carry_d_above")
                if ("float", "smalldatetime", "req_col", "cast", tag) not in by]
    env.check("datetime has the second carry, the day carry and the carry of a negative day, smalldatetime the day "
              "carry (float, real and decimal sources)", not carries, carries)

    def expect(source, target, shape, tag, syntax="cast"):
        found = by.get((source, target, shape, syntax, tag))
        return (found["tsql"], found["required"]["expect"]) if found else None
    examples = [
        (expect("float", "smallmoney", "req_lit", "grid0_below"),
         ("SELECT CAST(1.00105E0 AS smallmoney) AS v", "value:1001/1000")),
        (expect("float", "smallmoney", "req_lit", "grid0_above"),
         ("SELECT CAST(1.0010500000000002E0 AS smallmoney) AS v", "value:10011/10000")),
        (expect("int", "datetime", "req_expr", "lo_below"),
         ("SELECT CAST(CAST(-53691 AS int) AS datetime) AS v", "raise:8115")),
        (expect("int", "datetime", "req_expr", "lo_above"),
         ("SELECT CAST(CAST(-53690 AS int) AS datetime) AS v", "value:-53690/1")),
        (expect("int", "datetime", "req_lit", "hi_above", "try_cast"),
         ("SELECT TRY_CAST(2958464 AS datetime) AS v", "null")),
        (expect("decimal(18,10)", "datetime", "req_lit", "grid0_at"),
         ("SELECT CAST(1.0000015625 AS datetime) AS v", "value:25920041/25920000")),
        (expect("float", "decimal(10,3)", "req_lit", "grid0_below"),
         ("SELECT CAST(1.0105E0 AS decimal(10,3)) AS v", "value:101/100")),
        (expect("float", "money", "req_lit", "hi_above"),
         ("SELECT CAST(922337203685477.6E0 AS money) AS v", "raise:232")),
        (expect("bigint", "float", "req_expr", "grid1_at"),
         ("SELECT CAST(CAST(9007199254740993 AS bigint) AS float) AS v", "value:9007199254740992/1")),
    ]
    wrong = [(got, want) for got, want in examples if got != want]
    env.check("the facts examples: CAST(1.00105E0 AS smallmoney) is 1.0010 (the binary64 value) "
              "and its next binary64 1.0011; CAST(CAST(-53691 AS int) AS datetime) raises Msg "
              "8115; TRY_CAST(2958464 AS datetime) is NULL; the decimal tie 1.0000015625 (40.5 ticks) is a cell; "
              "1.0105E0 to decimal(10,3) is 1.010; the money bound from float raises Msg 232; 2^53 + 1 to float is "
              "2^53", not wrong, wrong[:3])

    plans, values, types = [], [], []
    grouped = {}
    for c in cells:
        family = tf.target_parts(c["source_type"])[0]
        _, precision, scale = tf.target_parts(c["source_type"])
        exact = tf.source_value(family, c["required"]["text"], precision, scale)
        result = tf.convert(c["type"], family, exact)
        if isinstance(result, tf.Raise):
            want = "null" if c["syntax"] == "try_cast" else "raise:%s" % ("" if result.msg is None else result.msg)
        else:
            want = "value:%d/%d" % (result.numerator, result.denominator)
        if want != c["required"]["expect"]:
            plans.append(c["id"])
        if exact != _value(c):
            values.append(c["id"])
        if reads.required_key(c["source_type"], c["type"], c["shape_key"], c["syntax"]) != tuple(
                c["required"]["key"]):
            types.append(c["id"])
        grouped.setdefault((c["source"], c["type"], c["syntax"], c["tag"]), set()).add(c["required"]["expect"])
    split = [k for k, found in grouped.items() if len(found) > 1]
    env.check("the expected result of every required cell is the model of its normalized source value "
              "(tsql_facts.source_value, then tsql_facts.convert; TRY_CAST: NULL where CAST raises)",
              not plans, plans[:4])
    env.check("a literal is normalized to its SQL Server source value (a float literal is its binary64 value): the "
              "source value of the text of each cell is the exact value of the cell", not values, values[:4])
    env.check("literals and run-time values take one plan: the literal, column and expression cells of a value "
              "expect one result, also in TRY_CAST", not split, split[:4])
    env.check("the source type of each cell (the natural type of a literal) has the parameter class of its key",
              not types, types[:4])

    import sqlglot
    from tsql_translator import tsql_dialects
    sample = cells[::53] + [c for c in cells if c["shape"] == "req_lit"][::17]
    broken = []
    for c in sample:
        try:
            sqlglot.parse_one(c["tsql"], read=tsql_dialects.TsqlX)
            if c["type_probe"]:
                sqlglot.parse_one(c["type_probe"], read=tsql_dialects.TsqlX)
        except Exception as exc:
            broken.append((c["id"], repr(exc)[:100]))
    env.check("the T-SQL and the type probe of the required cells parse (%d sampled cells)" % len(sample),
              not broken, broken[:3])
    internal = []
    for c in cells[::401]:
        for target in env.targets:
            result = env.translate(c["tsql"], target)
            if reads.internal_refusal(result):
                internal.append((c["id"], target, result.refusal.message[:120]))
    env.check("a sample of the required cells translates with no internal refusal on both targets (%d cells; the "
              "measurement runs --static --set required on all)" % len(cells[::401]), not internal, internal[:3])


def roles_match_points(env):
    from .gp import role_rows
    reads = _reads(env)
    tf = _facts(env)
    data = json.loads((env.tool_dir / "tools" / "tsql_target_facts.json").read_text(encoding="utf-8"))
    rows = role_rows(tf, data)
    wrong = []
    for target_key, family_key, role, item, parsed, plan, exact, _ in rows:
        points = dict(reads._bound_points(plan))
        if not points:
            continue
        low_inside = plan.rounding == "half_up"
        side = {"max": exact < points["hi"], "error_above": exact >= points["hi"],
                "min": exact >= points["lo"] if low_inside else exact > points["lo"],
                "error_below": exact < points["lo"] if low_inside else exact <= points["lo"]}[role]
        if not side:
            wrong.append("%s/%s %s %s" % (target_key, family_key, role, item.get("id")))
    env.check("the bound points of the required cells (tsql_read_cast_matrix._bound_points, from the model) put each "
              "corrected role of the facts on its side: min and max inside, error_below and error_above outside (%d "
              "rows)" % len(rows), rows and not wrong, wrong[:6])


def _reference(cell):
    """The SQL Server reference of a required cell as the harness records it, from the expected result (an
    independent writer of the harness texts: datetime with milliseconds, money at 4 decimals, a float as repr)."""
    expect = cell["required"]["expect"]
    if expect.startswith("raise:"):
        return {"ok": False, "error": "Msg %s: Arithmetic overflow error." % (expect[6:] or "8115")}
    if expect == "null":
        return {"ok": True, "rows": [[None]], "exact": [[None]]}
    numerator, _, denominator = expect[6:].partition("/")
    value = Fraction(int(numerator), int(denominator))
    name = cell["type"].partition("(")[0]
    if name in ("datetime", "smalldatetime"):
        per = 25920000 if name == "datetime" else 1440
        units = value * per
        days, rest = divmod(int(units), per)
        moment = datetime.datetime(1900, 1, 1) + datetime.timedelta(days=days)
        if name == "datetime":
            seconds, ticks = divmod(rest, 300)
            text = (moment + datetime.timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S") + \
                ".%03d" % int(Fraction(ticks * 10, 3) + Fraction(1, 2))
        else:
            text = (moment + datetime.timedelta(minutes=rest)).strftime("%Y-%m-%d %H:%M:%S")
        return {"ok": True, "exact": [[text]], "rows": [[text]]}
    if name in ("real", "float"):
        return {"ok": True, "exact": [[repr(float(value))]], "rows": [[repr(float(value))]]}
    scale = {"money": 4, "smallmoney": 4}.get(name, 0)
    if name == "decimal":
        scale = int(cell["type"].rstrip(")").split(",")[1])
    whole = abs(value) * 10 ** scale
    digits = str(whole.numerator // whole.denominator).rjust(scale + 1, "0")
    text = ("-" if value < 0 else "") + (digits[:-scale] + "." + digits[-scale:] if scale else digits)
    return {"ok": True, "exact": [[text]], "rows": [[text]]}


def _measured(cell, status="PASS", engines=("oracle", "postgres"), **extra):
    row = dict(cell, mssql=_reference(cell), mssql_source_type=cell["source_type"],
               targets={e: {"status": status} for e in engines})
    row.update(extra)
    return row


def _plain(cell_id, shape, source_type, target_type, status="PASS"):
    keys = {"col": "column", "expr": "expression", "lit": "literal"}
    return {"id": cell_id, "kind": "cast", "shape": shape, "shape_key": keys[shape], "source": "x", "tag": "v1",
            "form": "cast", "syntax": "cast", "type": target_type, "mssql_source_type": source_type,
            "targets": {t: {"status": status} for t in ("oracle", "postgres")}}


def _table(tc, reads, entries, rows, required):
    base = {e.key: e for e in entries}
    details = {}
    made, summary = reads.allowlist_entries({r["id"]: r for r in rows}, base, tc, details=details,
                                            required=required)
    with tempfile.TemporaryDirectory(prefix="tsqlt-gq-") as tmp:
        path = Path(tmp) / "allow.py"
        path.write_text(tc.allow_text(made, "gq check", "gq measurement"), encoding="utf-8")
        table = tc.load_allow(path)
    return table, summary, details


def _state(tc, reads, table, source, target, shape, syntax="cast", mode="read", engine="postgres"):
    entry = tc.lookup(source, target, engine, mode, syntax, table, shape)
    if entry is None:
        return None
    return entry.recipe, reads.required_mark(entry)[0], BOUNDS in entry.validation


def required_rule(env):
    from tsql_translator import tsql_convert as tc
    reads = _reads(env)
    cells = _cells(env)
    index = reads.required_index(cells)
    money = [c for c in cells if c["source"] == "float" and c["type"] == "smallmoney" and c["shape"] == "req_col"
             and c["syntax"] == "cast"]
    entry = tc.Conversion("float", "smallmoney", "postgres", tc.ANY, "cast", "x00_money_cast", evidence=("seed",))
    plain = _plain("p1", "col", "float", "smallmoney")
    full = [_measured(c) for c in money] + [plain]
    table, _, _ = _table(tc, reads, [entry], full, index)
    found = tc.lookup("float", "smallmoney", "postgres", "read", "cast", table, "column")
    env.check("generator: complete required cells certify the key (float to smallmoney, column, CAST, postgres) "
              "with the mark required:%d before the evidence" % len(money),
              found is not None and found.recipe == "x00_money_cast"
              and reads.required_mark(found) == ("certified", len(money)),
              found and found.evidence[:2])

    table, _, _ = _table(tc, reads, [entry], [_measured(money[0], "SILENT")] + full[1:], index)
    refused = tc.lookup("float", "smallmoney", "postgres", "read", "cast", table, "column")
    env.check("generator: a required cell that is SILENT on the engine refuses the shape as a silent member",
              refused is not None and refused.recipe == tc.RECIPE_REFUSE
              and money[0]["id"] + "@postgres" in refused.evidence, refused and refused.evidence[:3])
    cases = [("a missing required cell", full[1:]),
             ("a required cell of a value that the translator refuses (REFUSED_OK)",
              [_measured(money[0], "REFUSED_OK")] + full[1:]),
             ("a required cell whose SQL Server result is not the model's",
              [dict(full[0], mssql={"ok": True, "exact": [["1.2345"]], "rows": [["1.2345"]]})] + full[1:]),
             ("a required cell measured with another source type",
              [dict(full[0], mssql_source_type="decimal(10,2)")] + full[1:])]
    for name, rows in cases:
        table, _, details = _table(tc, reads, [entry], rows, index)
        got = _state(tc, reads, table, "float", "smallmoney", "column")
        refused = tc.lookup("float", "smallmoney", "postgres", "read", "cast", table, "column")
        env.check("generator: %s refuses the key, the other cells passing (the bounds text, evidence %s and the "
                  "cell)" % (name, reads.REQUIRED_REFUSED),
                  got == (tc.RECIPE_REFUSE, "refused", True) and money[0]["id"] + "@postgres" in refused.evidence
                  and any(p["cell"] == money[0]["id"] + "@postgres" for p in details["required_problems"]),
                  (got, refused and refused.evidence[:3], details["required_problems"][:2]))

    raises = [i for i, c in enumerate(money) if c["required"]["expect"].startswith("raise:")]
    values = [i for i, c in enumerate(money) if c["required"]["expect"].startswith("value:")]
    number = money[raises[0]]["required"]["expect"][6:] or "8115"
    got = []
    by_number = "R25 the value passes the range of smallmoney: SQL Server raises Msg %s" % number
    for at, detail in ((raises[0], by_number),
                       (raises[0], "R50 Arithmetic overflow error."),
                       (raises[0], "R25 This T-SQL construct is not supported by the translator: CAST(1E300 AS "
                                   "smallmoney)"),
                       (values[0], "R25 the value passes the range of smallmoney: SQL Server raises Msg 8115")):
        refused_row = _measured(money[at], "REFUSED_OK")
        refused_row["targets"]["postgres"]["detail"] = detail
        table, _, _ = _table(tc, reads, [entry], full[:at] + [refused_row] + full[at + 1:], index)
        got.append(_state(tc, reads, table, "float", "smallmoney", "column"))
    env.check("generator: a required cell whose model result is a raise passes when the translator refuses it with "
              "the SQL Server message (its number or its text), not with another message; a cell whose model result "
              "is a value never passes by a refusal",
              got == [("x00_money_cast", "certified", False), ("x00_money_cast", "certified", False),
                      (tc.RECIPE_REFUSE, "refused", True), (tc.RECIPE_REFUSE, "refused", True)]
              and bool(raises) and bool(values), (got, len(raises), len(values)))

    narrow, _, _ = _table(tc, reads, [entry], full, None)
    env.check("generator: without a required index the step-1 cut stays (every entry of a bounds pair refused, "
              "evidence bounds_scope)", _state(tc, reads, narrow, "float", "smallmoney", "column")
              == (tc.RECIPE_REFUSE, None, True))

    assign = tc.Conversion("float", "smallmoney", "postgres", "write", "assign", tc.RECIPE_NATIVE,
                           evidence=("seed",))
    text_int = tc.Conversion("varchar", "int", "postgres", tc.ANY, "cast", "x07_cast_text_int", evidence=("seed",))
    rows = full + [_plain("p2", "col", "varchar(40)", "int")]
    table, _, _ = _table(tc, reads, [entry, assign, text_int], rows, index)
    got = [_state(tc, reads, table, "float", "smallmoney", "column", "assign", "write"),
           _state(tc, reads, table, "varchar(40)", "int", "column")]
    env.check("generator: an assign entry of its own of a bounds pair is refused (no required cell measures it); a "
              "pair outside the rule (varchar to int) is certified without the mark",
              got == [(tc.RECIPE_REFUSE, None, True), ("x07_cast_text_int", None, False)], got)

    decimals = list(index.get(reads.required_key("float", "decimal(10,3)", "column", "cast")) or [])
    family = tc.Conversion("float", "decimal", "postgres", tc.ANY, "cast", "x00_decimal_cast", evidence=("seed",))
    rows = [_measured(c) for c in decimals] + [_plain("q1", "col", "float", "decimal(10,3)"),
                                               _plain("q2", "col", "float", "decimal(5,2)")]
    table, _, _ = _table(tc, reads, [family], rows, index)
    kept = tc.lookup("float", "decimal(12,2)", "postgres", "read", "cast", table, "column")
    other = tc.lookup("float", "decimal(5,2)", "postgres", "read", "cast", table, "column")
    env.check("generator: a family keeps the parameter classes of its complete keys only (class p10_18s1 of "
              "decimal(10,3) has its required cells, of each measured member; decimal(5,2), class p1_9s1, has none "
              "and is not certified)",
              kept is not None and kept.recipe == "x00_decimal_cast" and kept.param_domain == "target.dclass=p10_18s1"
              and reads.required_mark(kept)[0] == "certified" and (other is None or other.recipe == tc.RECIPE_REFUSE),
              (kept and (kept.param_domain, kept.evidence[:1]), other and other.recipe))

    with tempfile.TemporaryDirectory(prefix="tsqlt-gq-") as tmp:
        base_path, out_path, measured = Path(tmp) / "base.py", Path(tmp) / "out.py", Path(tmp) / "m.jsonl"
        base_path.write_text(tc.allow_text([entry], "gq base", None), encoding="utf-8")
        digest = hashlib.sha256(base_path.read_bytes()).hexdigest()

        def run(rows):
            lines = [{"meta": {"allow_sha256": digest}}] + rows
            measured.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = reads.main(["--allowlist", "--measured", str(measured), "--allow-base", str(base_path),
                                   "--allow-out", str(out_path)])
            table = tc.load_allow(out_path)
            label = _measurement(out_path)
            return code, _state(tc, reads, table, "float", "smallmoney", "column"), reads.REQUIRED_LABEL in label
        got = [run(full), run(full[1:])]
    env.check("the tool with a synthetic measurement file: complete required cells certify the key with the mark; "
              "the file without one required cell refuses it; the table names the required rule in its label",
              got == [(0, ("x00_money_cast", "certified", False), True), (0, (tc.RECIPE_REFUSE, "refused", True),
                                                                          True)], got)


def pinned_verdict(env):
    from tsql_translator import tsql_convert as tc
    reads = _reads(env)
    text = "SELECT CAST(s_flt AS decimal(10,2)) AS v FROM w_matrix"
    args = ("postgres", "read", "float", "decimal(10,2)", "cast", "column")
    kept = {k: v for k, v in tc.CONVERSIONS.items()
            if not (v.source == "float" and tc.type_family(v.target_type) == "decimal")}
    got = []
    for evidence in (("seed",), (reads.REQUIRED_MARK + "15", "seed"), (reads.REQUIRED_REFUSED, "seed")):
        entry = tc.Conversion("float", "decimal", "postgres", tc.ANY, "cast", "x00_decimal_cast", evidence=evidence)
        before = tc.install({**kept, entry.key: entry})
        try:
            got.append(required_verdict(env, text, *args)[0])
        finally:
            tc.install(before)
    env.check("negative control of the pinned checks: an entry certified without the required mark fails the "
              "report, the mark of complete cells passes it (the translation goes through), and a mark of the "
              "required refusal on a certified entry fails it", got == [False, True, False], got)
    real = reads.RequiredCheck.filter
    reads.RequiredCheck.filter = lambda self, entry, shape, passes: (passes, [], 0)
    try:
        cells = _cells(env)
        money = [c for c in cells if c["source"] == "float" and c["type"] == "smallmoney"
                 and c["shape"] == "req_col" and c["syntax"] == "cast"]
        entry = tc.Conversion("float", "smallmoney", "postgres", tc.ANY, "cast", "x00_money_cast", evidence=("seed",))
        table, _, _ = _table(tc, reads, [entry], [_measured(c) for c in money[1:]]
                             + [_plain("p1", "col", "float", "smallmoney")], reads.required_index(cells))
    finally:
        reads.RequiredCheck.filter = real
    env.check("mutant: without the filter of the required keys a measurement without one required cell certifies the "
              "key (the rule is what refuses it)",
              _state(tc, reads, table, "float", "smallmoney", "column")[0] == "x00_money_cast")


def _measurement(path):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and getattr(statement.targets[0], "id", None) == "MEASUREMENT":
            return ast.literal_eval(statement.value) or ""
    return ""


def reference_compare(env):
    reads = _reads(env)

    def cell(target, expect):
        return {"type": target, "required": {"expect": expect}}

    def ref(text):
        return {"ok": True, "exact": [[text]], "rows": [[text]]}
    cases = [
        ("datetime max tick", cell("datetime", "value:76683386879999/25920000"), ref("9999-12-31 23:59:59.997"), True),
        ("datetime tick 1 as milliseconds", cell("datetime", "value:1/25920000"), ref("1900-01-01 00:00:00.003"),
         True),
        ("datetime tick 1 as microseconds", cell("datetime", "value:1/25920000"), ref("1900-01-01 00:00:00.003333"),
         True),
        ("datetime tick 2 is not tick 1", cell("datetime", "value:1/25920000"), ref("1900-01-01 00:00:00.007"),
         False),
        ("datetime before 1900", cell("datetime", "value:-53690/1"), ref("1753-01-01 00:00:00"), True),
        ("smalldatetime minute", cell("smalldatetime", "value:1441/1440"), ref("1900-01-02 00:01:00"), True),
        ("money at 4 decimals", cell("smallmoney", "value:1001/1000"), ref("1.0010"), True),
        ("money off by one step", cell("smallmoney", "value:1001/1000"), ref("1.0011"), False),
        ("real as repr", cell("real", "value:16777216/1"), ref("16777216.0"), True),
        ("bit", cell("bit", "value:1/1"), ref("1"), True),
        ("NULL for TRY_CAST", cell("int", "null"), ref(None), True),
        ("a value where the model gives NULL", cell("int", "null"), ref("5"), False),
        ("the error of the model", cell("int", "raise:8115"), {"ok": False, "error": "Msg 8115: overflow"}, True),
        ("another error number", cell("int", "raise:8115"), {"ok": False, "error": "Msg 232: overflow"}, False),
        ("any error where the facts name none", cell("real", "raise:"), {"ok": False, "error": "Msg 232: x"}, True),
        ("a value where the model raises", cell("int", "raise:8115"), ref("5"), False),
    ]
    wrong = [name for name, c, r, same in cases if (reads.required_problem(c, {"mssql": r}) is None) != same]
    env.check("the compare of a SQL Server reference with the model reads the texts of the harness (datetime "
              "ticks from milliseconds or microseconds, money, real, bit, NULL, the error number)", not wrong, wrong)


def table_state(env):
    from tsql_translator import tsql_convert as tc
    reads = _reads(env)
    label = _measurement(env.tool_dir / "tsql_translator" / "tsql_convert_allow.py")
    entries = list(tc.CONVERSIONS.values())
    if reads.REQUIRED_LABEL in label:
        planned = [e for e in entries if e.syntax in reads.REQUIRED_SYNTAXES and e.mode in ("read", tc.ANY)
                   and reads.required_pair(e.source, e.target_type, tc)]
        unmarked = [e.key for e in planned if e.recipe != tc.RECIPE_REFUSE
                    and reads.required_mark(e)[0] != "certified"]
        textless = [e.key for e in planned if reads.required_mark(e)[0] == "refused" and BOUNDS not in e.validation]
        env.check("the table of step 4 certifies a CAST or TRY_CAST entry of a planned pair only with the mark of "
                  "complete required cells, and its refusals by the rule carry the bounds text (%d planned entries)"
                  % len(planned), planned and not unmarked and not textless, (unmarked[:4], textless[:4]))
        return
    open_pairs = [e.key for e in entries if e.recipe != tc.RECIPE_REFUSE
                  and reads._bounds_pair(e.source, e.target_type, tc)]
    marked = [e.key for e in entries if reads.required_mark(e)[0] is not None]
    env.check("the table before step 4 (label without '%s') refuses every entry of a step-1 bounds pair and has no "
              "required mark"
              % reads.REQUIRED_LABEL, not open_pairs and not marked, (open_pairs[:4], marked[:4]))


def _pair_cells(reads, tc, index, source_type, target_type):
    """The required cells of the key of a column CAST of ``source_type`` to ``target_type`` (every type of the two
    classes)."""
    return list(index.get(reads.required_key(tc.type_key(source_type), tc.type_key(target_type), "column", "cast",
                                             tc)) or [])


def required_evidence(env):
    """A key certifies only from
    complete evidence. (1) Two complete (source class, target class) pairs certify exactly those pairs, not the two
    combinations of their classes that no cell measured (the clause ``pair=`` of ``tsql_convert.param_domain_text``).
    (2, 3 and the mutation check) Each evidence field of one required row, removed or changed in turn, refuses its
    key: the measured source type (no fallback to the declared type), the SQL Server record, the error number of an
    expected raise, the target result, the T-SQL text, the engine and the class pair; the other key stays certified."""
    from tsql_translator import tsql_convert as tc
    reads = _reads(env)
    index = reads.required_index(_cells(env))
    first = _pair_cells(reads, tc, index, "decimal(9,2)", "decimal(5,0)")
    second = _pair_cells(reads, tc, index, "decimal(28,2)", "decimal(20,4)")
    entry = tc.Conversion("decimal", "decimal", "postgres", tc.ANY, "cast", "x00_decimal_cast", evidence=("seed",))
    full = [_measured(c) for c in first + second] + [_plain("e1", "col", "decimal(9,2)", "decimal(5,0)"),
                                                     _plain("e2", "col", "decimal(28,2)", "decimal(20,4)")]

    def states(rows):
        table, _, _ = _table(tc, reads, [entry], rows, index)
        return [(_state(tc, reads, table, a, b, "column") or (None,))[0] for a, b in
                (("decimal(9,2)", "decimal(5,0)"), ("decimal(28,2)", "decimal(20,4)"),
                 ("decimal(9,2)", "decimal(20,4)"), ("decimal(28,2)", "decimal(5,0)"))]
    got = states(full)
    env.check("generator: two complete class pairs (decimal(9,2) to decimal(5,0), decimal(28,2) to decimal(20,4)) "
              "certify exactly those pairs; the two combinations that no cell measured are not certified",
              first and second and got[:2] == ["x00_decimal_cast"] * 2 and got[2] in (None, tc.RECIPE_REFUSE)
              and got[3] in (None, tc.RECIPE_REFUSE), got)
    raised = next((i for i, c in enumerate(first) if c["required"]["expect"].startswith("raise:")
                   and c["required"]["expect"] != "raise:"), None)
    valued = next(i for i, c in enumerate(first) if not c["required"]["expect"].startswith(("raise:", "null")))

    def without(row, field):
        return {k: v for k, v in row.items() if k != field}
    mutations = [
        ("no measured source type", valued, lambda r: without(r, "mssql_source_type")),
        ("no SQL Server record", valued, lambda r: without(r, "mssql")),
        ("no SQL Server record of an expected raise", raised, lambda r: without(r, "mssql")),
        ("an expected raise without a message number", raised,
         lambda r: dict(r, mssql={"ok": False, "error": "Arithmetic overflow error."})),
        ("another error number", raised, lambda r: dict(r, mssql={"ok": False, "error": "Msg 245: Conversion failed."})),
        ("another SQL Server result", valued, lambda r: dict(r, mssql={"ok": True, "exact": [["7"]], "rows": [["7"]]})),
        ("a target result that is not a pass", valued, lambda r: dict(r, targets={"postgres": {"status": "LOUD"},
                                                                               "oracle": {"status": "PASS"}})),
        ("another T-SQL text", valued, lambda r: dict(r, tsql=r["tsql"] + " ")),
        ("no result on the engine", valued, lambda r: dict(r, targets={"oracle": {"status": "PASS"}})),
        ("another class pair (the measured source type of another class)", valued,
         lambda r: dict(r, mssql_source_type="decimal(28,2)" if r["source_type"] != "decimal(28,2)" else "int")),
    ]
    for name, at, change in mutations:
        if at is None:
            env.check("a required cell of decimal(9,2) to decimal(5,0) raises with a message number", False)
            continue
        rows = list(full)
        rows[at] = change(rows[at])
        got = states(rows)
        env.check("generator: %s in one required row refuses its key; the other complete pair stays certified" % name,
                  got[0] in (None, tc.RECIPE_REFUSE) and got[1] == "x00_decimal_cast", got)
    money = _pair_cells(reads, tc, index, "smallmoney", "datetime")
    bare = next((i for i, c in enumerate(money) if c["required"]["expect"] == "raise:"), None)
    native = tc.Conversion("smallmoney", "datetime", "postgres", tc.ANY, "cast", tc.RECIPE_NATIVE, evidence=("seed",))
    rows = [_measured(c) for c in money] + [_plain("e3", "col", "smallmoney", "datetime")]
    got = []
    for change in (None, lambda r: without(r, "mssql"),
                   lambda r: dict(r, mssql={"ok": False, "error": "Arithmetic overflow error."})):
        changed = list(rows)
        if change is not None and bare is not None:
            changed[bare] = change(changed[bare])
        table, _, _ = _table(tc, reads, [native], changed, index)
        got.append((_state(tc, reads, table, "smallmoney", "datetime", "column") or (None,))[0])
    env.check("generator: an expected raise without a message number in the model (smallmoney to datetime, %s) "
              "certifies with its SQL Server error record and refuses its key without the record or without a "
              "message number in it" % (money[bare]["id"] if bare is not None else "no such cell"),
              bare is not None and got[0] == tc.RECIPE_NATIVE and got[1] in (None, tc.RECIPE_REFUSE)
              and got[2] in (None, tc.RECIPE_REFUSE), got)


CHECKS = [required_cover, required_rule, pinned_verdict, roles_match_points, reference_compare, table_state,
          required_evidence]
