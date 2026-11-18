"""Static checks of group i8 (no engine, no database).

* ``lag_offset_class``: G7-1: SQL Server Msg 8730 (a negative LAG or LEAD offset that is known only at run time) is
  in the class invalid_argument, as the Oracle ORA-01428 and the PostgreSQL LN(0) guard of X13 that the targets raise
  for it; the judge of the matrices then passes the six cells of f7all (LAG(id, e_int), LAG(id, e_bi), LAG(x, 1 - 2)).
* ``substring_int_parameters``: G7-2: SQL Server converts the start and the length of SUBSTRING to int, as CAST(x AS
  int) does (measured: 3000000000, 3000000000.0, CAST(3000000000 AS bigint), a bigint column or variable past the int
  range and 2147483648 raise Msg 8115; 2.7 is 2, -2.7 is -2, -0.5 is the length 0, 2147483647.9 is 2147483647;
  CAST(2 AS bigint) is 2; NULL gives NULL; a float, money, bit or text argument raises Msg 8116). Each bigint or
  decimal start and length gets the int conversion on both targets (the range raise of the CAST entry); an int,
  smallint or tinyint argument keeps its form; the Msg 8116 kinds stay refused.
* ``no_target_functions``: G7-4: a T-SQL function that reached a target as it was written although the target does
  not have it (an in-process translation of one call of each known T-SQL function, then the engines: LOUD) is
  refused (R25): DATETIMEOFFSETFROMPARTS and CONTEXT_INFO() on both targets (ORA-00904, UndefinedFunction), the
  niladic USER on both (a quoted column there), SESSION_USER, JSON_VALUE and JSON_QUERY on Oracle (ORA-00904; SQLGlot
  writes JSON_EXTRACT_SCALAR and JSON_EXTRACT). The forms that the targets run stay translated: SESSION_USER,
  JSON_VALUE and JSON_QUERY on PostgreSQL, CURRENT_USER, USER_NAME(), a quoted column [user] and a qualified u.user.
"""

import importlib
import sys


def _module(env, folder, name):
    path = str(env.tool_dir / folder)
    if path not in sys.path:
        sys.path.insert(0, path)
    return importlib.import_module(name)


MSG_8730 = "Msg 8730: Offset parameter for Lag and Lead functions cannot be a negative value."
LAG_TARGET_ERRORS = (
    ("oracle", "DatabaseError: ORA-01428: argument '-1' is out of range"),
    ("oracle", "DatabaseError: ORA-01428: argument '-9223372036854775808' is out of range"),
    ("postgres", "InvalidArgumentForLogarithm: cannot take logarithm of zero"),
)
LAG_OTHER_ERRORS = (
    ("oracle", "DatabaseError: ORA-01476: divisor is equal to zero"),
    ("postgres", "NumericValueOutOfRange: integer out of range"),
    ("postgres", "SyntaxError: syntax error at or near \"-\""),
)


def lag_offset_class(env):
    engines = _module(env, "tests/engines", "check_tsql_engines")
    matrix = _module(env, "tools", "tsql_write_matrix")
    ms = engines.error_classes("mssql", MSG_8730)
    env.check("Msg 8730 is in the class invalid_argument", "invalid_argument" in ms, sorted(ms))
    got = []
    for target, error in LAG_TARGET_ERRORS:
        for ref, mine in ((MSG_8730, error), (matrix.CHECK_ERROR + MSG_8730, matrix.CHECK_ERROR + error)):
            status, _ = matrix.judge({"ok": False, "error": ref}, {"ok": False, "error": mine}, None, None, engines,
                                     False, target)
            got.append((target, error[:40], ref[:8], status))
    env.check("the judge passes Msg 8730 against the ORA-01428 of Oracle and the LN(0) guard of PostgreSQL in "
              "the same stage", all(s == "PASS" for *_, s in got), [g for g in got if g[-1] != "PASS"])
    stages = [matrix.judge({"ok": False, "error": matrix.CHECK_ERROR + MSG_8730}, {"ok": False, "error": error}, None,
                           None, engines, False, target)[0] for target, error in LAG_TARGET_ERRORS]
    env.check("Msg 8730 of the check query against an error of the target statement is LOUD (the stage rule)", all(s == "LOUD" for s in stages), stages)
    other = []
    for target, error in LAG_OTHER_ERRORS:
        status, _ = matrix.judge({"ok": False, "error": MSG_8730}, {"ok": False, "error": error}, None, None, engines,
                                 False, target)
        other.append((target, error[:40], status))
    env.check("Msg 8730 against an error of another class stays ERR_CLASS",
              all(s == "ERR_CLASS" for *_, s in other), [o for o in other if o[-1] != "ERR_CLASS"])
    value = matrix.judge({"ok": False, "error": MSG_8730}, {"ok": True, "rows": [["1"]]}, None, None, engines, False,
                         "postgres")[0]
    env.check("Msg 8730 against a value of the target stays SILENT", value == "SILENT", value)


SUBSTRING_CONVERTED = (
    "SELECT SUBSTRING('abcdef', 3000000000, 1) AS v",
    "SELECT SUBSTRING('abcdef', 2, 3000000000) AS v",
    "SELECT SUBSTRING('abcdef', -3000000000, 5) AS v",
    "SELECT SUBSTRING('abcdef', 3000000000.0, 1) AS v",
    "SELECT SUBSTRING('abcdef', CAST(3000000000 AS bigint), 1) AS v",
    "SELECT SUBSTRING('abcdef', 2, CAST(3000000000 AS decimal(12,0))) AS v",
    "SELECT SUBSTRING('abcdef', 2147483648, 1) AS v",
    "SELECT SUBSTRING('abcdef', 2.7, 2) AS v",
    "SELECT SUBSTRING('abcdef', 2, -0.5) AS v",
    "SELECT SUBSTRING(N'abcdef', 2.7, 3000000000) AS v",
    "SELECT id, SUBSTRING('abcdef', e_bi, 2) AS v FROM w_edge",
    "SELECT id, SUBSTRING('abcdef', 1, e_bi) AS v FROM w_edge",
    "SELECT id, SUBSTRING('abcdef', e_dec, 2) AS v FROM w_edge",
    "DECLARE @b bigint = 3000000000; SELECT SUBSTRING('abc', @b, 1) AS v",
    "SELECT SUBSTRING('abcdef', 2 + 3000000000, 1) AS v",
)
SUBSTRING_KEPT = (
    ("SELECT SUBSTRING('abcdef', 2, 3) AS v", "SUBSTRING('abcdef' FROM 2 FOR 3)", "SUBSTR('abcdef', 2, 3)"),
    ("SELECT id, SUBSTRING('abcdef', e_int, 2) AS v FROM w_edge", "SUBSTRING('abcdef' FROM e_int FOR 2)",
     "SUBSTR('abcdef', GREATEST(E_INT, 1), 2 + LEAST(E_INT, 1) - 1)"),
    ("SELECT SUBSTRING('abcdef', CAST(2 AS tinyint), CAST(2 AS smallint)) AS v",
     "SUBSTRING('abcdef' FROM CAST(2 AS SMALLINT) FOR CASE WHEN CAST(2 AS SMALLINT) < 0",
     "GREATEST(CAST(2 AS NUMBER(3)), 1)"),
    ("SELECT SUBSTRING('abcdef', NULL, 2) AS v", "SUBSTRING('abcdef' FROM NULL FOR 2)",
     "SUBSTR('abcdef', NULL, 2)"),
)
SUBSTRING_8116 = (
    "SELECT SUBSTRING('abcdef', 2.5E0, 2) AS v",
    "SELECT SUBSTRING('abcdef', 2, 1E10) AS v",
    "SELECT SUBSTRING('abcdef', CAST(2 AS money), 2) AS v",
)
ORACLE_INT_RANGE = ("BETWEEN -2147483648 AND 2147483647", "+ 10 AS NUMBER(1))")


def _int_converted(sql, target):
    sql = " ".join((sql or "").split())
    if target == "oracle":
        return any(mark in sql for mark in ORACLE_INT_RANGE) or "AS NUMBER(10))" in sql
    return "AS INT)" in sql


def substring_int_parameters(env):
    bad = []
    for text in SUBSTRING_CONVERTED:
        for target in env.targets:
            r = env.translate(text, target)
            if not r.ok or not _int_converted(r.sql, target):
                bad.append((target, text[7:60], r.refusal.message[:80] if not r.ok else " ".join(r.sql.split())[:160]))
    env.check("G7-2: a bigint or decimal start or length of SUBSTRING gets the int conversion on both targets (Msg "
              "8115 past the int range, the truncation of a decimal)", not bad, bad)
    kept = []
    for text, pg, ora in SUBSTRING_KEPT:
        for target, want in (("postgres", pg), ("oracle", ora)):
            r = env.translate(text, target)
            flat = " ".join(r.sql.split()) if r.ok else ""
            if not r.ok or want not in flat or (target == "oracle" and _int_converted(flat, target)):
                kept.append((target, text[7:60], flat[:160] if r.ok else r.refusal.message[:80]))
    env.check("G7-2: an int, smallint, tinyint or NULL start or length of SUBSTRING keeps its form", not kept, kept)
    refused = []
    for text in SUBSTRING_8116:
        for target in env.targets:
            r = env.translate(text, target)
            if r.ok or "8116" not in r.refusal.message:
                refused.append((target, text[7:60]))
    env.check("G7-2: a float or money start or length of SUBSTRING stays refused (Msg 8116)", not refused, refused)


NO_TARGET_REFUSED = (
    ("SELECT DATETIMEOFFSETFROMPARTS(2020, 1, 2, 3, 4, 5, 0, 8, 0, 0) AS v", ("oracle", "postgres"),
     "DATETIMEOFFSETFROMPARTS has no translation"),
    ("SELECT DATETIMEOFFSETFROMPARTS(2020, 1, 1, 0, 0, 0, 0, CAST(1 AS bit), 0, 0) AS v", ("oracle", "postgres"),
     "DATETIMEOFFSETFROMPARTS has no translation"),
    ("SELECT CONTEXT_INFO() AS v", ("oracle", "postgres"), "CONTEXT_INFO has no translation"),
    ("SELECT USER AS v", ("oracle", "postgres"), "USER has no translation"),
    ("SELECT customer_id FROM customers WHERE name <> user", ("oracle", "postgres"), ""),
    ("SELECT SESSION_USER AS v", ("oracle",), "SESSION_USER has no translation on oracle"),
    ("SELECT JSON_VALUE('{\"a\":1}', '$.a') AS v", ("oracle",), "JSON_VALUE has no translation on oracle"),
    ("SELECT JSON_QUERY('{\"a\":[1]}', '$.a') AS v", ("oracle",), "JSON_QUERY has no translation on oracle"),
)
NO_TARGET_KEPT = (
    ("SELECT SESSION_USER AS v", ("postgres",)),
    ("SELECT JSON_VALUE('{\"a\":1}', '$.a') AS v", ("postgres",)),
    ("SELECT JSON_QUERY('{\"a\":[1]}', '$.a') AS v", ("postgres",)),
    ("SELECT CURRENT_USER AS v", ("oracle", "postgres")),
    ("SELECT USER_NAME() AS v", ("oracle", "postgres")),
    ("SELECT DATETIME2FROMPARTS(2020, 1, 2, 3, 4, 5, 6, 1) AS v", ("oracle", "postgres")),
    ("SELECT customer_id AS [user] FROM customers", ("oracle", "postgres")),
)


def no_target_functions(env):
    bad = []
    for text, targets, reason in NO_TARGET_REFUSED:
        for target in targets:
            r = env.translate(text, target)
            if r.ok or r.refusal.id != "R25" or reason not in r.refusal.message:
                bad.append((target, text[7:60], " ".join(r.sql.split())[:120] if r.ok else r.refusal.message[:100]))
    env.check("G7-4: a T-SQL function that a target does not have is refused there (R25 with its reason)", not bad,
              bad)
    kept = []
    for text, targets in NO_TARGET_KEPT:
        for target in targets:
            r = env.translate(text, target)
            if not r.ok:
                kept.append((target, text[7:60], r.refusal.message[:100]))
    env.check("G7-4: the forms that a target runs stay translated", not kept, kept)


CHECKS = [lag_offset_class, substring_int_parameters, no_target_functions]
