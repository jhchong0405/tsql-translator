"""Static checks of the target finalizer.

Every conversion owner of a listed target type (number targets, datetime and smalldatetime, char(n), nchar(n),
varchar(n), nvarchar(n), uniqueidentifier) builds its rounding and its range guard through ``tsql_casts.finalize``,
which reads the facts model of ``tsql_facts``; the model gives the SQL Server result of the facts that the finalizer
uses. The recipe checks install the seed table of ``tsql_convert`` for their translations (the generated table refuses
the pairs whose required cells are not measured yet) and restore the table in a ``finally``. No engine.
"""

import ast
import datetime
import re
import sys
from fractions import Fraction

from . import source_index
from .helpers import absent, sql_of
from .source_index import calls_of

RECIPE_OWNERS = ("x05_cast_int", "x07_cast_text_int", "x08_try_cast", "x17_cast_bit", "x09_cast_text", "x24_cast_uuid",
                 "x00_float_cast", "x00_money_cast", "x00_decimal_cast")
DATE_OWNERS = {"D14": "_d14", "D17": "_d17", "D21": "_d21", "D22": "_d22_cast"}
UNLISTED_DATE_OWNERS = {"D13": "date", "D15": "time"}
FINALIZER = "finalize"
FACT_READS = (("_final_plan", "final"), ("_final_fold", "convert"), ("_final_source", "source_value"),
              ("_final_days", "grid_bounds"), ("_final_text", "text_final"), ("_final_uuid", "UUID_TEXT"))
OLD_CONSTANTS = (("_int_range_guard", "INT_RANGES"), ("_int_try_guard", "INT_RANGES"),
                 ("x00_money_cast", "MONEY_TRY_RANGE", "MONEY_RANGES", "MONEY_RANGE"), ("_final_text", "TEXT_TOO_LONG"))
PLAN_READS = (("_decimal_try", ("high", "step")), ("_final_int", ("low", "high", "rounding")),
              ("_final_money", ("low", "high")))
DAY_TIES = (
    ("SELECT CONVERT(varchar(30), CAST(CAST(0.0000015625 AS decimal(38,30)) AS datetime), 121)",
     "1900-01-01 00:00:00.137"),
    ("SELECT CONVERT(varchar(30), CAST(CAST(-0.0000015625 AS decimal(38,30)) AS datetime), 121)",
     "1899-12-31 23:59:59.863"),
    ("SELECT CONVERT(varchar(30), CAST(CAST(-0.0000046875 AS decimal(38,30)) AS datetime), 121)",
     "1899-12-31 23:59:59.593"),
    ("SELECT CONVERT(varchar(30), CAST(0.0009765625E0 AS datetime), 121)", "1900-01-01 00:01:24.377"),
    ("SELECT CONVERT(varchar(30), CAST(-0.0009765625E0 AS datetime), 121)", "1899-12-31 23:58:35.623"),
    ("SELECT CONVERT(varchar(30), CAST(-1.0009765625E0 AS datetime), 121)", "1899-12-30 23:58:35.623"),
    ("SELECT CONVERT(varchar(30), CAST(CAST(-0.0009765625E0 AS real) AS datetime), 121)", "1899-12-31 23:58:35.623"),
    ("SELECT CONVERT(varchar(30), CAST(0.015625E0 AS smalldatetime), 121)", "1900-01-01 00:23:00.000"),
    ("SELECT CONVERT(varchar(30), CAST(CAST(0.046875 AS decimal(10,6)) AS smalldatetime), 121)",
     "1900-01-01 01:08:00.000"),
)
DAY_ZERO = datetime.datetime(1900, 1, 1)
TIE_FORM = re.compile(r"^SELECT CONVERT\(varchar\(30\), CAST\((?:CAST\((?P<inner>[-0-9.E]+) AS (?P<src>[a-z]+(?:\(\d+,"
                      r"\d+\))?)\)|(?P<lit>[-0-9.E]+)) AS (?P<tgt>datetime|smalldatetime)\), 121\)$")


def _modules(env):
    path = str(env.tool_dir)
    if path not in sys.path:
        sys.path.insert(0, path)
    from tsql_translator import tsql_convert
    from tsql_translator import tsql_facts
    return tsql_facts, tsql_convert


def _reaches(file_name, name, target, depth=3, seen=None):
    """True when the function ``name`` of ``file_name`` calls ``target`` itself or through the functions that it calls,
    also those that its module imports (at most ``depth`` calls deep)."""
    seen = set() if seen is None else seen
    if (file_name, name) in seen or file_name not in source_index.files():
        return False
    seen.add((file_name, name))
    called = {callee for _, node in source_index.functions(name, file_name) for callee in calls_of(node)}
    homes = {local: ("%s.py" % module, inner)
             for local, (module, inner) in source_index.imported(source_index.tree_of(file_name)).items()}
    return target in called or depth > 0 and any(
        _reaches(*homes.get(callee, (file_name, callee)), target, depth - 1, seen) for callee in sorted(called))


def _names(function):
    out = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Name):
            out.add(node.id)
        elif isinstance(node, ast.Attribute):
            out.add(node.attr)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            out.add(node.value)
    return out


def owners_call_finalizer(env):
    """Every recipe of the conversion table (``CONVERSION_RECIPES``: all of them convert to a listed
    target type) and every D rule builder of a listed target type (``CAST_BUILDERS``: D14, D17, D21, D22; D13 and
    D15 convert to date and time) reaches ``tsql_casts.finalize`` (an AST scan)."""
    from tsql_translator import tsql_casts
    from tsql_translator import tsql_date_casts
    recipes = {fn.__name__ for _, fn in tsql_casts.CONVERSION_RECIPES.values()}
    env.check("the recipes of the conversion table are the finalizer owners", recipes == set(RECIPE_OWNERS),
              sorted(recipes ^ set(RECIPE_OWNERS)))
    builders = set(tsql_date_casts.CAST_BUILDERS)
    env.check("the D rule builders are the listed and the unlisted owners",
              builders == set(DATE_OWNERS) | set(UNLISTED_DATE_OWNERS), sorted(builders))
    for name in RECIPE_OWNERS:
        env.check("tsql_casts.%s calls the target finalizer" % name, _reaches("tsql_casts.py", name, FINALIZER))
    for rid, name in DATE_OWNERS.items():
        env.check("tsql_date_casts.%s (%s) calls the target finalizer" % (name, rid),
                  _reaches("tsql_date_casts.py", name, FINALIZER))
    defined = source_index.function(FINALIZER)
    env.check("tsql_casts.finalize is defined", defined is not None)


def finalizer_reads_facts(env):
    """The finalizer builds the rounding and the range from the facts model (``tsql_facts``: final, convert,
    source_value, grid_bounds, text_final, UUID_TEXT), and the guards that it calls read the plan instead of their
    own constants (INT_RANGES, MONEY_TRY_RANGE, the 10^(p-s) limit, TEXT_TOO_LONG)."""
    for function, needle in FACT_READS:
        node = source_index.function(function)
        env.check("tsql_casts.%s reads tsql_facts.%s" % (function, needle), node is not None and needle in
                  _names(node))
    for function, *constants in OLD_CONSTANTS:
        node = source_index.function(function)
        found = sorted(_names(node) & set(constants)) if node is not None else ["missing"]
        env.check("tsql_casts.%s reads no constant %s" % (function, constants[0]), not found, found)
    for function, fields in PLAN_READS:
        node = source_index.function(function)
        env.check("tsql_casts.%s reads the plan (%s)" % (function, ", ".join(fields)),
                  node is not None and set(fields) <= _names(node))
    env.check("TEXT_TOO_LONG went (the text plan is tsql_facts.text_final)", absent("TEXT_TOO_LONG"))


def _days_text(days, small):
    units = 1440 if small else 25920000
    day, rest = divmod(int(days * units), units)
    date = (DAY_ZERO + datetime.timedelta(days=day)).strftime("%Y-%m-%d")
    if small:
        return "%s %02d:%02d:00.000" % (date, rest // 60, rest % 60)
    seconds, millis = divmod((rest * 1000 + 150) // 300, 1000)
    return "%s %02d:%02d:%02d.%03d" % (date, seconds // 3600, seconds // 60 % 60, seconds % 60, millis)


def model_measurements(env):
    """The model gives the SQL Server result of the facts that the finalizer uses: the ties of a day number on the
    datetime tick and the smalldatetime minute (``DAY_TIES``, measured), the bounds of ``grid_bounds`` (Msg 8115 one
    tick or minute outside), a real literal is its binary32 value, and the text plan of the measured TRY_CAST and
    padding results."""
    facts, _ = _modules(env)
    bad = []
    for sql, want in DAY_TIES:
        found = TIE_FORM.match(sql)
        if found is None:
            bad.append("unread: %s" % sql)
            continue
        target = found.group("tgt")
        if found.group("lit"):
            text, family, precision, scale = found.group("lit"), "float", None, None
        else:
            family, precision, scale = facts.target_parts(found.group("src"))
            text = found.group("inner")
        got = facts.convert(target, family, facts.source_value(family, text, precision, scale))
        if isinstance(got, facts.Raise) or _days_text(got, target == "smalldatetime") != want:
            bad.append("%s gives %s, the model %s" % (sql, want, got))
    env.check("the model gives the measured ties of a day number (half away from zero)", not bad, bad[:3])
    for target, low, high in (("datetime", -53690, 2958463), ("smalldatetime", 0, 65535)):
        units, first, last = facts.grid_bounds(target)
        env.check("grid_bounds(%s) are the first and the last unit of the range" % target,
                  (first, last) == (low * units, (high + 1) * units - 1), (units, first, last))
        step = Fraction(1, units)
        inside = [facts.convert(target, "decimal", Fraction(low)),
                  facts.convert(target, "decimal", Fraction(high + 1) - step)]
        outside = [facts.convert(target, "decimal", Fraction(low) - step),
                   facts.convert(target, "decimal", Fraction(high + 1))]
        env.check("%s: one unit outside the range is Msg 8115, the last units inside are values" % target,
                  all(not isinstance(v, facts.Raise) for v in inside)
                  and all(v == facts.Raise(8115) for v in outside), (inside, outside))
    value = facts.source_value("real", "1.00105")
    env.check("a real literal is its binary32 value", float(value) == 1.0010499954223633, float(value))
    plans = {(t, f): facts.text_final(t, f) for t, f in (("char(3)", "money"), ("varchar(3)", "smallmoney"),
                                                         ("nchar(3)", "money"), ("char(3)", "int"), ("nchar(3)", "int"),
                                                         ("char(10)", "uniqueidentifier"), ("char(3)", "float"),
                                                         ("char(3)", "decimal"), ("char(8)", "money"),
                                                         ("char(4)", "int"), ("varchar(3)", "text"))}
    want = {("char(3)", "money"): (True, "error"), ("varchar(3)", "smallmoney"): (True, "error"),
            ("nchar(3)", "money"): (True, "error"), ("char(3)", "int"): (False, "star"),
            ("nchar(3)", "int"): (True, "error"), ("char(10)", "uniqueidentifier"): (True, "error"),
            ("char(3)", "float"): (True, "error"), ("char(3)", "decimal"): (True, "error"),
            ("char(8)", "money"): (True, "error"), ("char(4)", "int"): (False, "star"),
            ("varchar(3)", "text"): (False, "cut")}
    wrong = [(k, p) for k, p in plans.items() if p is None or (p.try_null, p.too_long) != want[k]]
    env.check("the text plan gives the measured TRY_CAST results (NULL, '*') and the cut of a text", not wrong,
              wrong[:3])
    env.check("money in char(n) is right-justified, int left (measured)",
              plans[("char(8)", "money")].right and not plans[("char(4)", "int")].right
              and plans[("char(4)", "int")].pad and not facts.text_final("varchar(8)", "money").pad)
    env.check("a uniqueidentifier text has 36 characters", facts.UUID_TEXT == 36)


def _seeded(env, cases):
    """{(text, target): (ok, flat SQL or refusal message)} of ``cases`` translated with the seed table of
    ``tsql_convert`` (restored after)."""
    _, tsql_convert = _modules(env)
    seed = {c.key: c for c in tsql_convert.seed_conversions()}
    before = tsql_convert.install(seed)
    out = {}
    try:
        for text in cases:
            for target in env.targets:
                result = env.translate(text, target)
                out[(text, target)] = (result.ok, sql_of(result) if result.ok else
                                       "%s %s" % (result.refusal.id, result.refusal.message))
    finally:
        tsql_convert.install(before)
    return out


RECIPE_CASES = (
    # (label, T-SQL, oracle needle or None, postgres needle or None, refused)
    ("a float literal into smallmoney is its binary64 value rounded (1.0010)",
     "SELECT CAST(1.00105E0 AS smallmoney) AS v", "CAST(1.001 AS NUMBER(10, 4))", "CAST(1.001 AS DECIMAL(10, 4))",
     False),
    ("a decimal literal into money rounds its digits (1.0011)", "SELECT CAST(1.00105 AS money) AS v",
     "CAST(1.00105 AS NUMBER(19, 4))", "CAST(1.00105 AS DECIMAL(19, 4))", False),
    ("a money literal over the range is refused with Msg 8115", "SELECT CAST(950000000000000 AS money) AS v", None,
     None, True),
    ("TRY_CAST of a float literal over money is NULL", "SELECT TRY_CAST(1E20 AS money) AS v",
     "CAST(NULL AS NUMBER(19, 4))", "CAST(NULL AS DECIMAL(19, 4))", False),
    ("a float literal over tinyint raises at run time", "SELECT CAST(255.99999999999999E0 AS tinyint) AS v",
     "+ 10 AS NUMBER(1))", "+ 10 + 0 * PG_BACKEND_PID()", False),
    ("a subnormal float literal is 0", "SELECT CAST(1E-310 AS float) AS v", "0E0", "0E0", False),
    ("a float literal over real raises at run time", "SELECT CAST(1E39 AS real) AS v", "+ 10 AS NUMBER(1))",
     "AS REAL)", False),
    ("a float into real raises Msg 232 from the midpoint above the largest real",
     "SELECT CAST(e_flt AS real) AS v FROM w_edge",
     "WHEN ABS(E_FLT) < 3.4028235677973366E38 THEN TO_BINARY_FLOAT(E_FLT)",
     "WHEN ABS(e_flt) < 3.4028235677973366E38 THEN CAST(e_flt AS REAL)", False),
    ("a float into real is 0 at or below 2^-150 on PostgreSQL (its underflow)",
     "SELECT CAST(e_flt AS real) AS v FROM w_edge", None,
     "WHEN ABS(e_flt) <= 7.006492321624085E-46 THEN CAST(e_flt * 0", False),
    ("a float into money rounds the binary value, then checks the money range",
     "SELECT CAST(e_flt AS money) AS v FROM w_edge", "BETWEEN -922337203685477.5808 AND 922337203685477.5807",
     "BETWEEN -922337203685477.5808 AND 922337203685477.5807", False),
    ("a float column into datetime: whole ticks of the exact binary value, then the range",
     "SELECT CAST(e_flt AS datetime) AS v FROM w_edge", "BETWEEN -1391644800000 AND 76683386879999",
     "BETWEEN -1391644800000 AND 76683386879999", False),
    ("a decimal column into smalldatetime: whole minutes, then the range",
     "SELECT CAST(e_dec AS smalldatetime) AS v FROM w_edge",
     "ROUND(CAST(E_DEC AS NUMBER) * 1440) BETWEEN 0 AND 94371839", "BETWEEN 0 AND 94371839", False),
    ("an int below the datetime range raises",
     "SELECT CAST(v AS datetime) AS d FROM (VALUES (CAST(-53691 AS int))) t(v)",
     "BETWEEN -1391644800000 AND 76683386879999", "BETWEEN -1391644800000 AND 76683386879999", False),
    ("TRY_CAST of a number into smalldatetime is NULL outside the range",
     "SELECT TRY_CAST(e_flt AS smalldatetime) AS v FROM w_edge", "BETWEEN 0 AND 94371839", "BETWEEN 0 AND 94371839",
     False),
    ("a negative decimal half tick rounds away from zero (measured .863)",
     "SELECT CAST(-0.0000015625 AS datetime) AS v", "1899-12-31 23:59:59.863", "1899-12-31 23:59:59.863", False),
    ("a float half tick rounds away from zero (measured .377)", "SELECT CAST(0.0009765625E0 AS datetime) AS v",
     "1900-01-01 00:01:24.377", "1900-01-01 00:01:24.377", False),
    ("a day number literal past smalldatetime is Msg 8115", "SELECT CAST(65535.9999 AS smalldatetime) AS v", None,
     None, True),
    ("a uniqueidentifier in char(40) is padded", "SELECT CAST(e_uid AS char(40)) AS v FROM w_edge",
     "CAST(UPPER(E_UID) AS CHAR(40 CHAR))", "CAST(UPPER(CAST(e_uid AS VARCHAR(36))) AS CHAR(40))", False),
    ("TRY_CAST of a uniqueidentifier into char(10) is NULL", "SELECT TRY_CAST(e_uid AS char(10)) AS v FROM w_edge",
     "WHEN LENGTH(UPPER(E_UID)) <= 10", "<= 10", False),
    ("TRY_CAST of a decimal that does not fit char(3) is NULL",
     "SELECT TRY_CAST(CAST(1.25 AS decimal(3,2)) AS char(3)) AS v", ") <= 3 THEN", ") <= 3 THEN", False),
    ("a max text into char(5) on Oracle is its first 5 characters, padded",
     "SELECT CAST(CAST('17' AS varchar(max)) AS char(5)) AS v", "CAST(DBMS_LOB.SUBSTR(", None, False),
    ("datetime2 into datetime: the half tick below 1753 raises, past .997 is .997",
     "SELECT CAST(e_dt2 AS datetime) AS v FROM w_edge", "< TIMESTAMP '1752-12-31 23:59:59.998333334'",
     "< TIMESTAMP '1752-12-31 23:59:59.998334'", False),
    ("datetime2 into datetime is .997 from the last half tick (clamped)",
     "SELECT CAST(e_dt2 AS datetime) AS v FROM w_edge", "THEN TIMESTAMP '9999-12-31 23:59:59.997'",
     "THEN TIMESTAMP '9999-12-31 23:59:59.997'", False),
    ("a date below 1753 into datetime raises", "SELECT CAST(e_date AS datetime) AS v FROM w_edge",
     "< DATE '1753-01-01'", "< DATE '1753-01-01'", False),
    ("a text into smalldatetime rounds up from 23:59:29.999 before its range (2079-06-06 23:59:29.999 raises)",
     "SELECT CAST(s AS smalldatetime) AS v FROM (VALUES (CAST('2079-06-06 23:59:29' AS varchar(30)))) t(s)",
     "AND TIMESTAMP '2079-06-06 23:59:29.998999999'", "< TIMESTAMP '2079-06-06 23:59:29.999'", False),
)


def recipe_forms(env):
    """The translations of the recipes (with the seed table): the literal path folds through
    the model (float literals are binary64 values; a tie of a day number rounds away from zero), D21 at run time
    (whole ticks or minutes in exact integers, the range of ``grid_bounds``, TRY NULL), float and real into money,
    smallmoney and real, char(n) and nchar(n) from the text plan (uuid padding, TRY NULL), CLOB into char(n), the
    datetime range of a date value (round, then check) and of a text into smalldatetime."""
    found = _seeded(env, sorted({case[1] for case in RECIPE_CASES}))
    for label, text, oracle, postgres, refused in RECIPE_CASES:
        for target, needle in (("oracle", oracle), ("postgres", postgres)):
            ok, sql = found[(text, target)]
            if refused:
                env.check("%s: %s" % (target, label), not ok and ("8115" in sql or "R50" in sql), sql[:300])
            elif needle is not None:
                env.check("%s: %s" % (target, label), ok and needle in sql, sql[:400])


def finalizer_negative(env):
    """The finalizer reads the facts model at run time: a patched range of tinyint (``tsql_facts.INTS``) and a
    patched tick of the datetime grid (``tsql_facts.GRID_DAYS``) change the guards of X05 and D21 (restored after)."""
    facts, _ = _modules(env)
    saved_ints, saved_days = dict(facts.INTS), dict(facts.GRID_DAYS)
    try:
        facts.INTS["tinyint"] = (0, 100)
        facts.GRID_DAYS["smalldatetime"] = (0, 1000)
        found = _seeded(env, ("SELECT CAST(e_flt AS tinyint) AS v FROM w_edge",
                              "SELECT CAST(e_dec AS smalldatetime) AS v FROM w_edge"))
    finally:
        facts.INTS.clear()
        facts.INTS.update(saved_ints)
        facts.GRID_DAYS.clear()
        facts.GRID_DAYS.update(saved_days)
    for target in env.targets:
        ok, sql = found[("SELECT CAST(e_flt AS tinyint) AS v FROM w_edge", target)]
        env.check("%s: a patched tinyint range of the model is the range of X05" % target,
                  ok and ">= 0 AND" in sql and "< 101" in sql, sql[:300])
        ok, sql = found[("SELECT CAST(e_dec AS smalldatetime) AS v FROM w_edge", target)]
        env.check("%s: a patched smalldatetime range of the model is the range of D21" % target,
                  ok and "BETWEEN 0 AND %d" % (1001 * 1440 - 1) in sql, sql[:300])


SOURCE_RANGES = (
    ("SELECT CAST(CAST(2147483648 AS int) AS bigint)", "int", "2147483648", 8115),
    ("SELECT CAST(CAST(300 AS tinyint) AS money)", "tinyint", "300", 220),
    ("SELECT CAST(CAST(922337203685477.5808 AS money) AS bit)", "money", "922337203685477.5808", 8115),
)
FLOAT24 = ("SELECT CONVERT(varchar(40), CAST(16777217 AS float(24)), 3), SQL_VARIANT_PROPERTY(CAST(1 AS float(24)), "
           "'BaseType')", "'1.6777216000000000e+007', real")


def _fact(data, fact_id):
    for families in data["targets"].values():
        for fields in families.values():
            for value in fields.values():
                if not isinstance(value, dict):
                    continue
                evidence = value.get("evidence")
                for item in ([evidence] if isinstance(evidence, dict) else evidence or []):
                    if item.get("id") == fact_id:
                        return item
    return None


def review_1g(env):
    """A real source is its binary32 value (fact c0537), a value outside its source type raises the error of
    that conversion, float(1) to float(24) are real (binary32; measured:
    ``FLOAT24``) in the model and in the X05 recipe, and real from float carries the Msg 232 of its part_1e row."""
    import json
    facts, _ = _modules(env)
    data = json.loads((env.tool_dir / "tools" / "tsql_target_facts.json").read_text(encoding="utf-8"))
    item = _fact(data, "c0537")
    got = facts.convert("decimal(38,30)", "real", facts.source_value("real", "0.1E0"))
    env.check("c0537: CAST(CAST(0.1E0 AS real) AS decimal(38,30)) is the binary32 value of the model",
              item is not None and item.get("result") == "0.100000001490116119384765625000"
              and got == Fraction("0.100000001490116119384765625000"), (item and item.get("result"), got))
    for sql, family, text, msg in SOURCE_RANGES:
        got = facts.source_value(family, text)
        env.check("%s raises Msg %d in the model" % (sql, msg), got == facts.Raise(msg), got)
    env.check("float(24) is real in the model: CAST(16777217 AS float(24)) is 16777216",
              facts.final("float(24)", "int").rounding == "binary32"
              and facts.convert("float(24)", "int", Fraction(16777217)) == 16777216
              and facts.final("float(25)", "int").rounding == "binary64", FLOAT24)
    plan = facts.final("real", "float")
    env.check("real from float raises Msg 232 (its part_1e row)", plan.msg_low == 232 and plan.msg_high == 232,
              (plan.msg_low, plan.msg_high))
    found = _seeded(env, ("SELECT CAST(e_int AS float(24)) AS v FROM w_edge",
                          "SELECT CAST(e_flt AS float(24)) AS v FROM w_edge"))
    for target, needle in (("oracle", "TO_BINARY_FLOAT("), ("postgres", "AS REAL)")):
        for text in ("SELECT CAST(e_int AS float(24)) AS v FROM w_edge",
                     "SELECT CAST(e_flt AS float(24)) AS v FROM w_edge"):
            ok, sql = found[(text, target)]
            env.check("%s: %s gives a binary32 value" % (target, text), ok and needle in sql, sql[:300])


CHECKS = [owners_call_finalizer, finalizer_reads_facts, model_measurements, recipe_forms, finalizer_negative,
          review_1g]
