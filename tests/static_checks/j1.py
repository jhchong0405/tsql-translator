"""Static checks of group j1 (no engine, no database).

* ``unknown_column_class``: G10-2: SQL Server Msg 207 (an unknown column: a bare LOCALTIMESTAMP, SYSDATE,
  CURRENT_SCHEMA ..) is in the class unknown_column with the Oracle ORA-00904 and the PostgreSQL UndefinedColumn
  that the targets raise for the same name; the corpus judge and the matrix judge pass such a cell, and an error of
  another class or a value of the target stays ERR_CLASS or SILENT.
* ``arity_measured``: G10-1: ``tsql_dialects.SQLSERVER_ARITY`` equals the measured argument counts of
  tools/tsql_sqlserver_arity.json (``tools/tsql_sqlserver_names.py --arity-constants``), and the measurement holds
  every built-in of ``SQLSERVER_FUNCTIONS`` but the special forms (CAST .. AS, PARSE, IDENTITY, JSON_OBJECT).
* ``arity_refused``: G10-1: a written call with an argument count that SQL Server rejects is refused on both targets
  (measured: SUBSTRING('abcdef', 2), ROUND(1.5), CONCAT('a'), LEN('a', 'b'), DATEADD(day, 1), REPLACE('a', 'b'),
  CHARINDEX('a', 'b', 1, 1) Msg 174 or 189; COALESCE(1), IIF(1 > 0, 1) Msg 102, ISNULL(1, 2, 3) Msg 174; ROW_NUMBER(1)
  Msg 4114; the ANSI SUBSTRING(x FROM 2 FOR 3) Msg 156), and every optional-argument form that SQL Server takes keeps
  its translation (ROUND(x, d[, f]), LOG(x[, b]), CHARINDEX(a, b[, s]), STR(x[, l[, d]]), LAG(x[, n[, d]]), TRIM('a'
  FROM x), CONVERT(t, x[, s]), COUNT(*), CONCAT of 3).
* ``odbc_refused``: G10-3: an ODBC escape ``{fn ..}`` is refused (R25) on both targets, except the names whose
  engine cases PASS on both targets: {fn CONCAT(x, 'b')} (SILENT: the ODBC CONCAT of a
  NULL is NULL), {fn COS(..)}, {fn CHAR(e_ti)}, LTRIM, SUBSTRING and the clock names stay refused.
* ``constant_function_keys``: G9-1: a constant call of a function that SQL Server folds in the ORDER BY of a query
  (Msg 408) or of a window (Msg 5308 or 5309) is refused on both targets (measured: SQRT(4), LOG(10), POWER(2, 3),
  LEN('a'), ROUND(1.5, 0), SIGN(-1), LTRIM(' a'), LEFT('abc', 2), DATEADD(day, 1, '2024-01-01'), CONVERT(int,
  '1'), NULLIF(1, 2), GREATEST(1, 2), DATALENGTH('ab') and @@DATEFIRST, which V02 writes as a literal); a key that SQL
  Server accepts keeps its translation (UPPER('a'), LOWER('A'), FORMAT(1.5, 'N2'), CHOOSE(2, 'a', 'b'), ISNULL(NULL,
  1), GETDATE(), LEN(@@VERSION), LEN(name)).
* ``decimal_cap``: G9-2: SQL Server computes each decimal + - * / step in its result type, capped at precision 38,
  and raises Msg 8115 where the value passes it (measured: decimal(38,37) 9.5 + 0.5, 9.5 + 1 and 9.5 - (-0.5),
  decimal(20,0) 99999999999999999999 squared, decimal(38,0) 1E32 / 1; 4.5 + 0.5 is 5.0 of decimal(38,37)). The top of
  each maximal chain of capped decimal steps gets one CAST to that type on both targets (the target raises its
  overflow error), inside it the ROUND, TRUNC or DIV of the scale rules; a chain below 38 digits keeps its form.
* ``pg_dto_tick``: X2-1: a PostgreSQL datetimeoffset(7) literal with a 7th fraction digit converted to datetime takes
  the 1/300 s tick of its full local value, as the datetime2 rule does (measured on SQL Server 2022: .9983334
  +05:30 and -08:00 give 13:45:11, .9983333 gives 13:45:10.997, .0016667 gives .003, .0016666 gives .000,
  23:59:59.9983334 +14:00 gives the next day); a literal of 6 digits and the Oracle form keep their recipe.
* ``dto_utc_range``: a sibling of X2-1: a datetimeoffset text whose UTC time is outside 0001-01-01 to 9999-12-31
  raises Msg 8114 on SQL Server ('9999-12-31 16:00:00 -08:00', '0001-01-01 04:59:59.9999999 +05:00'; TRY_CAST
  gives NULL) and is refused (R50 with that message) on both targets; the values at the edges keep their translation.
* ``day_constant_message``: X2-6: the ten required cells whose refusal had no SQL Server message (a
  decimal(38,38) day number to smalldatetime on Oracle, below the range: SQL Server Msg 8115) are refused with the
  SQL Server message of their constant (R50 "Arithmetic overflow error converting expression to data type
  smalldatetime."), also through a derived table and in a write, with the seed table of the measurement; a value of
  the range keeps the R25 of the Oracle product.
"""

import importlib
import json
import sys


def _module(env, folder, name):
    path = str(env.tool_dir / folder)
    if path not in sys.path:
        sys.path.insert(0, path)
    return importlib.import_module(name)


MSG_207 = "Msg 207: Invalid column name 'LOCALTIMESTAMP'."
UNKNOWN_COLUMN_ERRORS = (
    ("oracle", 'DatabaseError: ORA-00904: "LOCALTIMESTAMP": invalid identifier'),
    ("oracle", 'DatabaseError: ORA-00904: "SYSDATE": invalid identifier'),
    ("postgres", 'UndefinedColumn: column "LOCALTIMESTAMP" does not exist'),
    ("postgres", 'UndefinedColumn: column "sysdate" does not exist'),
)
UNKNOWN_COLUMN_OTHER = (
    ("oracle", "DatabaseError: ORA-01476: divisor is equal to zero"),
    ("oracle", "DatabaseError: ORA-00933: SQL command not properly ended"),
    ("postgres", "UndefinedFunction: function localtimestamp() does not exist"),
    ("postgres", "SyntaxError: syntax error at or near \"(\""),
)


def unknown_column_class(env):
    engines = _module(env, "tests/engines", "check_tsql_engines")
    matrix = _module(env, "tools", "tsql_write_matrix")
    ms = engines.error_classes("mssql", MSG_207)
    env.check("G10-2: Msg 207 is in the class unknown_column", "unknown_column" in ms, sorted(ms))
    targets = [(t, sorted(engines.error_classes(t, e))) for t, e in UNKNOWN_COLUMN_ERRORS]
    env.check("G10-2: ORA-00904 and the PostgreSQL UndefinedColumn are in the class unknown_column",
              all("unknown_column" in c for _, c in targets), targets)
    got = []
    for target, error in UNKNOWN_COLUMN_ERRORS:
        for ref, mine in ((MSG_207, error), (matrix.CHECK_ERROR + MSG_207, matrix.CHECK_ERROR + error)):
            status, _ = matrix.judge({"ok": False, "error": ref}, {"ok": False, "error": mine}, None, None, engines,
                                     False, target)
            got.append((target, error[:40], ref[:8], status))
    env.check("G10-2: the matrix judge passes Msg 207 against ORA-00904 and UndefinedColumn in the same stage",
              all(s == "PASS" for *_, s in got), [g for g in got if g[-1] != "PASS"])
    other = []
    for target, error in UNKNOWN_COLUMN_OTHER:
        status, _ = matrix.judge({"ok": False, "error": MSG_207}, {"ok": False, "error": error}, None, None, engines,
                                 False, target)
        other.append((target, error[:40], status))
    env.check("G10-2: Msg 207 against an error of another class (or a syntax error) stays ERR_CLASS",
              all(s == "ERR_CLASS" for *_, s in other), [o for o in other if o[-1] != "ERR_CLASS"])
    value = matrix.judge({"ok": False, "error": MSG_207}, {"ok": True, "rows": [["1"]]}, None, None, engines, False,
                         "oracle")[0]
    env.check("G10-2: Msg 207 against a value of the target stays SILENT", value == "SILENT", value)


def arity_measured(env):
    from tsql_translator import tsql_dialects
    names = _module(env, "tools", "tsql_sqlserver_names")
    doc = json.loads((env.tool_dir / "tools" / "tsql_sqlserver_arity.json").read_text(encoding="utf-8"))
    env.check("G10-1: the arity measurement is of SQL Server 2022 (16.x)",
              doc["meta"].get("server", "").startswith("SQL Server 16."), doc["meta"].get("server"))
    measured = names.arity_constants(doc)
    now = dict(tsql_dialects.SQLSERVER_ARITY)
    env.check("G10-1: tsql_dialects.SQLSERVER_ARITY equals the measurement (tools/tsql_sqlserver_arity.json)",
              now == measured, sorted(set(now.items()) ^ set(measured.items()))[:20])
    missing = sorted(set(tsql_dialects.SQLSERVER_FUNCTIONS) - set(names.ARITY_SPECIAL) - set(doc["functions"]))
    env.check("G10-1: the arity measurement holds every built-in of SQLSERVER_FUNCTIONS (else measure again: "
              "tools/tsql_sqlserver_names.py --measure-arity)", not missing, missing)


ARITY_REFUSED = (
    ("SELECT SUBSTRING('abcdef', 2) AS v", "174"), ("SELECT ROUND(1.5) AS v", "189"),
    ("SELECT CONCAT('a') AS v", "189"), ("SELECT LEN('a', 'b') AS v", "174"), ("SELECT DATEADD(day, 1) AS v", "174"),
    ("SELECT REPLACE('a', 'b') AS v", "174"), ("SELECT CHARINDEX('a', 'b', 1, 1) AS v", "189"),
    ("SELECT COALESCE(1) AS v", "102"), ("SELECT ISNULL(1, 2, 3) AS v", "174"), ("SELECT IIF(1 > 0, 1) AS v", "102"),
    ("SELECT ROW_NUMBER(1) OVER (ORDER BY customer_id) AS v FROM customers", "4114"),
    ("SELECT name FROM customers ORDER BY LEN(name, 1)", "174"),
    ("SELECT SUBSTRING('abcdef' FROM 2 FOR 3) AS v", "156"), ("SELECT SUBSTRING('abcdef' FROM 2) AS v", "156"),
)
ARITY_KEPT = (
    "SELECT ROUND(1.55, 1) AS v", "SELECT ROUND(1.55, 1, 1) AS v", "SELECT LOG(8.0) AS v", "SELECT LOG(8.0, 2) AS v",
    "SELECT CHARINDEX('b', 'abc') AS v", "SELECT CHARINDEX('b', 'abcb', 3) AS v", "SELECT STR(1.5) AS v",
    "SELECT STR(1.5, 5) AS v", "SELECT STR(1.5, 5, 1) AS v", "SELECT CONCAT('a', 'b', 'c') AS v",
    "SELECT COALESCE(NULL, 1, 2) AS v", "SELECT IIF(1 > 0, 1, 2) AS v",
    "SELECT LAG(customer_id) OVER (ORDER BY customer_id) AS v FROM customers",
    "SELECT LAG(customer_id, 2, 0) OVER (ORDER BY customer_id) AS v FROM customers",
    "SELECT TRIM('a' FROM 'aba') AS v", "SELECT TRIM(' a ') AS v", "SELECT CONVERT(varchar(10), 12) AS v",
    "SELECT CONVERT(varchar(10), 12, 1) AS v", "SELECT COUNT(*) AS v FROM customers",
    "SELECT COUNT(DISTINCT name) AS v FROM customers", "SELECT CAST(1 AS decimal(10, 2)) AS v",
    "SELECT SUBSTRING('abcdef', 2, 3) AS v", "SELECT DATEADD(day, 1, CAST('2024-01-01' AS date)) AS v",
    "SELECT ROW_NUMBER() OVER (ORDER BY customer_id) AS v FROM customers", "SELECT GETDATE() AS v",
    "SELECT STRING_AGG(name, ',') WITHIN GROUP (ORDER BY name) AS v FROM customers",
)
ARITY_NEEDLES = ("(the argument count)", "no ANSI form SUBSTRING")


def arity_refused(env):
    got = []
    for text, number in ARITY_REFUSED:
        for target in env.targets:
            result = env.translate(text, target)
            ok = not result.ok and result.refusal.id == "R25" and "Msg %s" % number in result.refusal.message and any(
                n in result.refusal.message for n in ARITY_NEEDLES)
            if not ok:
                got.append((target, text[:60], result.refusal.message[:120] if not result.ok else result.sql[:80]))
    env.check("G10-1: a call with an argument count that SQL Server rejects is refused on both targets with the "
              "measured error (%d forms)" % len(ARITY_REFUSED), not got, got)
    kept = []
    for text in ARITY_KEPT:
        for target in env.targets:
            result = env.translate(text, target)
            if not result.ok and any(n in result.refusal.message for n in ARITY_NEEDLES):
                kept.append((target, text[:60], result.refusal.message[:120]))
    env.check("G10-1: every argument count that SQL Server takes keeps its translation (%d forms)" % len(ARITY_KEPT),
              not kept, kept)


ODBC_REFUSED = ("SELECT {fn CONCAT(e_vc, 'b')} AS v FROM w_edge", "SELECT {fn NOW()} AS v",
                "SELECT {fn CURDATE()} AS v", "SELECT {fn COS(1E0)} AS v", "SELECT {fn CHAR(e_ti)} AS v FROM w_edge",
                "SELECT {fn DAYNAME(GETDATE())} AS v", "SELECT {fn LTRIM(' a')} AS v",
                "SELECT {fn SUBSTRING('abcdef', 2, 3)} AS v")
ODBC_KEPT = (("SELECT {fn UCASE(code)} AS u FROM customers WHERE customer_id = 1", "UPPER("),
             ("SELECT {fn LCASE('AB')} AS v", "LOWER("), ("SELECT id, {fn LENGTH(e_vc)} AS v FROM w_edge", "LENGTH("),
             ("SELECT id, {fn MOD(e_int, 7)} AS v FROM w_edge", " 7"),
             ("SELECT id, {fn ROUND(e_dec, 1)} AS v FROM w_edge", "ROUND("))


def odbc_refused(env):
    got = []
    for text in ODBC_REFUSED:
        for target in env.targets:
            result = env.translate(text, target)
            if result.ok or result.refusal.id != "R25" or "ODBC escape" not in result.refusal.message:
                got.append((target, text[:50], result.refusal.message[:100] if not result.ok else result.sql[:80]))
    env.check("G10-3: an ODBC escape {fn ..} without an engine test is refused on both targets (R25)", not got, got)
    kept = []
    for text, needle in ODBC_KEPT:
        for target in env.targets:
            result = env.translate(text, target)
            if not result.ok or needle not in result.sql:
                kept.append((target, text[:50], result.refusal.message[:100] if not result.ok else result.sql[:80]))
    env.check("G10-3: the ODBC escapes that the engine cases show equal keep their translation (UCASE, LCASE, LENGTH, "
              "MOD, ROUND)", not kept, kept)


CONSTANT_FOLDED = ("SQRT(4)", "LOG(10)", "POWER(2, 3)", "LEN('a')", "ROUND(1.5, 0)", "SIGN(-1)", "LTRIM(' a')",
                   "LEFT('abc', 2)", "DATEADD(day, 1, '2024-01-01')", "CONVERT(int, '1')", "NULLIF(1, 2)",
                   "GREATEST(1, 2)", "DATALENGTH('ab')", "@@DATEFIRST")
CONSTANT_ACCEPTED = ("UPPER('a')", "LOWER('A')", "FORMAT(1.5, 'N2')", "CHOOSE(2, 'a', 'b')", "ISNULL(NULL, 1)",
                     "GETDATE()", "LEN(@@VERSION)", "LEN(name)", "SQRT(customer_id)")
CONSTANT_FORMS = (("query", "SELECT customer_id FROM customers ORDER BY %s", "Msg 408"),
                  ("window", "SELECT ROW_NUMBER() OVER (ORDER BY %s) AS r FROM customers", "Msg 530"))


def constant_function_keys(env):
    got, kept = [], []
    for key in CONSTANT_FOLDED:
        for kind, text, number in CONSTANT_FORMS:
            for target in env.targets:
                result = env.translate(text % key, target)
                if result.ok or result.refusal.id != "R25" or number not in result.refusal.message:
                    got.append((target, kind, key, result.refusal.message[:100] if not result.ok else result.sql[:80]))
    env.check("G9-1: a constant key of a function that SQL Server folds is refused in a query ORDER BY (Msg 408) and "
              "in a window (Msg 5308 or 5309) on both targets", not got, got)
    for key in CONSTANT_ACCEPTED:
        for kind, text, _ in CONSTANT_FORMS:
            for target in env.targets:
                result = env.translate(text % key, target)
                if not result.ok and "constant" in result.refusal.message and "ORDER BY" in result.refusal.message:
                    kept.append((target, kind, key, result.refusal.message[:100]))
    env.check("G9-1: a key that SQL Server accepts (UPPER, FORMAT, CHOOSE, ISNULL, GETDATE, @@VERSION, a column) "
              "gets no constant-key refusal", not kept, kept)


DECIMAL_CAPPED = (
    ("SELECT CAST(9.5 AS decimal(38,37)) + CAST(0.5 AS decimal(38,37)) AS v", "38, 37", 1),
    ("SELECT CAST(9.5 AS decimal(38,37)) + 1 AS v", "38, 37", 1),
    ("SELECT CAST(9.5 AS decimal(38,37)) + CAST(0.5 AS decimal(38,37)) - CAST(1 AS decimal(38,37)) AS v", "38, 37", 1),
    ("SELECT (CAST(9.5 AS decimal(38,37)) + 0.5) - 1 AS v", "38, 37", 1),
    ("SELECT CAST(99999999999999999999 AS decimal(20,0)) * CAST(99999999999999999999 AS decimal(20,0)) AS v", "38, 0",
     1),
    ("SELECT CAST(1E32 AS decimal(38,0)) / CAST(1 AS decimal(1,0)) AS v", "38, 6", 1),
    ("SELECT e_d38 + e_d38 AS v FROM w_edge", "38, 4", 1),
    ("SELECT e_d38 * e_d38 AS v FROM w_edge", "38, 6", 1),
    ("SELECT ABS(e_d38 + 1) + 1 AS v FROM w_edge", "38, 4", 2),
)
DECIMAL_UNCAPPED = ("SELECT e_dec + e_dec AS v FROM w_edge", "SELECT e_dec * 2 AS v FROM w_edge",
                    "SELECT CAST(1.5 AS decimal(10,2)) + CAST(2.25 AS decimal(12,3)) AS v",
                    "SELECT e_int + 1 AS v FROM w_edge")


def decimal_cap(env):
    got, kept = [], []
    for text, ps, count in DECIMAL_CAPPED:
        for target in env.targets:
            result = env.translate(text, target)
            sql = " ".join(result.sql.split()) if result.ok else ""
            top = ("AS NUMBER(%s))" if target == "oracle" else "AS DECIMAL(%s))") % ps
            if not result.ok or sql.count(top) < count or not sql.split(" AS ")[0].startswith("SELECT CAST("):
                got.append((target, text[:70], sql[:160] if result.ok else result.refusal.message[:100]))
    env.check("G9-2: the top of a chain of decimal steps whose SQL Server type is capped at 38 digits gets one CAST to "
              "that type on both targets", not got, got)
    for text in DECIMAL_UNCAPPED:
        for target in env.targets:
            result = env.translate(text, target)
            sql = " ".join(result.sql.split()) if result.ok else ""
            if not result.ok or "38," in sql:
                kept.append((target, text[:60], sql[:120] if result.ok else result.refusal.message[:100]))
    env.check("G9-2: a decimal step below 38 digits keeps its form (no CAST)", not kept, kept)


DTO_TICKS = (
    ("2024-02-29 13:45:10.9983334 +05:30", "TIMESTAMP '2024-02-29 13:45:11'"),
    ("2024-02-29 13:45:10.9983334 -08:00", "TIMESTAMP '2024-02-29 13:45:11'"),
    ("2024-02-29 13:45:10.9983333 +05:30", "TIMESTAMP '2024-02-29 13:45:10.996667'"),
    ("2024-02-29 13:45:10.0016667 +05:30", "TIMESTAMP '2024-02-29 13:45:10.003333'"),
    ("2024-02-29 13:45:10.0016666 +05:30", "TIMESTAMP '2024-02-29 13:45:10'"),
    ("2024-02-29 23:59:59.9983334 +14:00", "TIMESTAMP '2024-03-01 00:00:00'"),
)


def pg_dto_tick(env):
    got = []
    for text, needle in DTO_TICKS:
        result = env.translate("SELECT CAST(CAST('%s' AS datetimeoffset(7)) AS datetime) AS v" % text, "postgres")
        sql = " ".join(result.sql.split()) if result.ok else ""
        if not result.ok or needle not in sql or "10.998333'" in sql:
            got.append((text, needle, sql[:160] if result.ok else result.refusal.message[:100]))
    env.check("X2-1: a PostgreSQL datetimeoffset(7) literal to datetime takes the tick of its full local value", not got,
              got)
    six = env.translate("SELECT CAST(CAST('2024-02-29 13:45:10.998333 +05:30' AS datetimeoffset(6)) AS datetime) AS v",
                        "postgres")
    env.check("X2-1: a datetimeoffset literal of 6 digits keeps its wall literal",
              six.ok and "TIMESTAMP '2024-02-29 13:45:10.998333'" in six.sql, six.sql[:200] if six.ok else six.refusal)


DTO_UTC_RAISE = ("CAST('9999-12-31 16:00:00 -08:00' AS datetimeoffset)",
                 "CAST('0001-01-01 04:59:59.9999999 +05:00' AS datetimeoffset(7))",
                 "CAST(CAST('9999-12-31 23:59:59.9983334 -08:00' AS datetimeoffset(7)) AS datetime)")
DTO_UTC_VALUE = ("CAST('9999-12-31 15:59:59.9999999 -08:00' AS datetimeoffset(7))",
                 "CAST('0001-01-01 05:00:00 +05:00' AS datetimeoffset)", "CAST('9999-12-31 23:59:59 +14:00' AS datetimeoffset)",
                 "TRY_CAST('9999-12-31 16:00:00 -08:00' AS datetimeoffset)")


def dto_utc_range(env):
    got = []
    for text in DTO_UTC_RAISE + DTO_UTC_VALUE:
        for target in env.targets:
            result = env.translate("SELECT %s AS v" % text, target)
            refused = not result.ok and result.refusal.id == "R50" and "Msg 8114" in result.refusal.message
            if refused != (text in DTO_UTC_RAISE):
                got.append((target, text[:60], result.refusal.message[:80] if not result.ok else result.sql[:60]))
    env.check("a datetimeoffset text whose UTC time is outside 0001-01-01 .. 9999-12-31 is refused with Msg 8114 on both "
              "targets; the edge values and TRY_CAST translate", not got, got)


DAY_CONSTANT_RAISE = (
    ("read", "SELECT CAST(d.x AS smalldatetime) AS v FROM (SELECT CAST(-0.00034722222222222222222222222222222223 AS "
             "decimal(38,38)) AS x) AS d"),
    ("read", "SELECT CAST(CAST(-0.99999999999999999999999999999999999999 AS decimal(38,38)) AS smalldatetime) AS v"),
    ("write", "INSERT INTO w_req (id, c_smalldatetime) VALUES (1, CAST(-0.00034722222222222222222222222222222223 AS "
              "decimal(38,38)))"),
    ("write", "UPDATE w_req SET c_smalldatetime = CAST(-0.99999999999999999999999999999999999999 AS decimal(38,38))"),
    ("write", "INSERT INTO w_req (id, c_smalldatetime) SELECT 1, d.x FROM (SELECT CAST(-0.00034722222222222222222222222"
              "222222223 AS decimal(38,38)) AS x) AS d"),
)
DAY_CONSTANT_VALUE = "SELECT CAST(CAST(0.5 AS decimal(38,38)) AS smalldatetime) AS v"


def day_constant_message(env):
    from tsql_translator import tsql
    from tsql_translator import tsql_convert
    from tsql_translator import tsql_schema
    matrix = _module(env, "tools", "tsql_read_cast_matrix")
    contexts = {mode: matrix.static_contexts(tsql, tsql_schema, mode)["oracle"] for mode in ("read", "write")}
    before = tsql_convert.install({c.key: c for c in tsql_convert.seed_conversions()})
    try:
        got = []
        for mode, text in DAY_CONSTANT_RAISE:
            result = tsql.translate(text, contexts[mode])
            if result.ok or "Arithmetic overflow error converting expression to data type smalldatetime" not in \
                    result.refusal.message:
                got.append((mode, text[:60], result.refusal.message[:100] if not result.ok else result.sql[:60]))
        value = tsql.translate(DAY_CONSTANT_VALUE, contexts["read"])
    finally:
        tsql_convert.install(before)
    env.check("X2-6: a decimal(38,38) constant day number below the smalldatetime range is refused on Oracle with the "
              "SQL Server message (Msg 8115 text), also through a derived table and in a write", not got, got)
    env.check("X2-6: a decimal(38,38) day number of the range keeps the R25 of the Oracle product",
              not value.ok and value.refusal.id == "R25" and "day number on Oracle" in value.refusal.message,
              value.refusal.message[:120] if not value.ok else value.sql[:80])


CHECKS = [unknown_column_class, arity_measured, arity_refused, odbc_refused, constant_function_keys, decimal_cap, pg_dto_tick, dto_utc_range, day_constant_message]
