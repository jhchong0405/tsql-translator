"""Static checks of group i10 (no engine, no database).

* ``measured_names``: the constants of ``tsql_dialects`` (``SQLSERVER_FUNCTIONS``, ``SQLSERVER_ODBC_FUNCTIONS``,
  ``SQLSERVER_NILADIC``, ``SQLSERVER_WORDS``, ``SQLSERVER_ERRORS``) equal the measurement, and the measurement holds
  every name that the TsqlX parser reads as a function in each of its name spaces (a SQLGlot upgrade with a new
  function name fails here until the name is measured).
* ``written_marks``: the parser keeps the name that the user wrote on the function node (NVL is a COALESCE node,
  LENGTH a LEN node, a window keeps the mark on its function), with its name space (a call, a delimited name, the
  ODBC escape ``{fn ..}``, a niladic keyword, a no-paren word); a schema-qualified call, a ``::`` method, a method
  of a column and the subquery predicates EXISTS and ANY carry no mark.
* ``not_sqlserver_refused``: a call that SQL Server does not have is refused on both targets (R25 with the SQL Server
  error, not internal): the names of a function scan (SUBSTR, NVL, LENGTH, INSTR, STRPOS, CEIL,
  INITCAP, REPEAT, MOD, CHR, GEN_RANDOM_UUID, BITAND, LISTAGG, REGEXP_LIKE, UNISTR) and the siblings of the same root
  (POSITION, EXTRACT, DATE(..), INSERT(..), a scalar STRING_SPLIT, CURRENT_TIMESTAMP(), [LEN](..), ``{fn NVL(..)}``,
  CURRENT_DATE, CONTAINS); measured on SQL Server 2022 (Msg 195, 156 or 102), the targets gave a value.
  The names that the pre-pass writes (TSQLX_FORMAT of D18, TSQL_XML_VALUE of S14) are refused when the user wrote
  them (Msg 195 on SQL Server; before, TSQLX_FORMAT translated as FORMAT).
* ``strict_whitelist``: the pass-through names of each target (``tsql_owner.FINAL_FUNCTIONS``) are T-SQL names; the
  names that the rules write are the separate list ``RULE_FUNCTIONS``, which the final check reads only for a user
  call that a rule renamed; with the P5 name check switched off, the final check still refuses BITAND, LISTAGG and
  UNISTR (the second layer; a name that the parser types, as INSTR, needs the P5 check).
* ``oracle_niladic_columns``: a column or an alias named SYSTIMESTAMP, LOCALTIMESTAMP, CURRENT_DATE,
  CURRENT_TIMESTAMP, DBTIMEZONE, SESSIONTIMEZONE or ORA_ROWSCN is quoted on Oracle (measured on Oracle: unquoted, the
  name is the Oracle function even where the source has such a column; SQL Server reads the column or raises Msg 207).
* ``sqlserver_kept``: no call of the GA function catalogue and no common T-SQL form (a table-valued function in FROM
  and APPLY, ``{fn LCASE(..)}``, CURRENT_TIMESTAMP, EXISTS, ANY, CASE, a schema-qualified user function, a FORMAT
  date pattern, the FOR XML PATH .value idiom) is refused with the new reason.
"""

import importlib
import json
import sys

from sqlglot import exp

NEEDLES = ("SQL Server has no ", "SQL Server reads the delimited name", "is the full-text predicate of SQL Server")


def _module(env, folder, name):
    path = str(env.tool_dir / folder)
    if path not in sys.path:
        sys.path.insert(0, path)
    return importlib.import_module(name)


def _new_refusal(result):
    return result is not None and not result.ok and result.refusal.id == "R25" and any(
        n in result.refusal.message for n in NEEDLES)


def measured_names(env):
    from tsql_translator import tsql_dialects
    names = _module(env, "tools", "tsql_sqlserver_names")
    doc = json.loads((env.tool_dir / "tools" / "tsql_sqlserver_names.json").read_text(encoding="utf-8"))
    env.check("the measurement is of SQL Server 2022 (16.x)", doc["meta"].get("server", "").startswith("SQL Server 16."),
              doc["meta"])
    functions, odbc, niladic, words, errors = names.constants(doc)
    for label, now, measured in (("SQLSERVER_FUNCTIONS", tsql_dialects.SQLSERVER_FUNCTIONS, functions),
                                 ("SQLSERVER_ODBC_FUNCTIONS", tsql_dialects.SQLSERVER_ODBC_FUNCTIONS, odbc),
                                 ("SQLSERVER_NILADIC", tsql_dialects.SQLSERVER_NILADIC, niladic),
                                 ("SQLSERVER_WORDS", tsql_dialects.SQLSERVER_WORDS, words)):
        env.check("tsql_dialects.%s equals the measurement (tools/tsql_sqlserver_names.json)" % label,
                  set(now) == set(measured), (sorted(set(now) - set(measured)), sorted(set(measured) - set(now))))
    env.check("tsql_dialects.SQLSERVER_ERRORS equals the measured errors of the parser names",
              dict(tsql_dialects.SQLSERVER_ERRORS) == errors,
              sorted(set(tsql_dialects.SQLSERVER_ERRORS.items()) ^ set(errors.items()))[:20])
    missing = []
    for name, kinds in sorted(names.parser_names().items()):
        spaces = {"call": ("call", "odbc"), "niladic": ("niladic",), "word": ("word",)}
        for kind in kinds:
            missing.extend((space, name) for space in spaces[kind] if name not in doc[space])
    env.check("the measurement holds every name that the TsqlX parser reads as a function (else measure again: "
              "tools/tsql_sqlserver_names.py --measure)", not missing, missing[:30])
    env.check("the functions of the X1 scan that SQL Server does not have are not in SQLSERVER_FUNCTIONS",
              not (set(X1_NAMES) & tsql_dialects.SQLSERVER_FUNCTIONS), sorted(set(X1_NAMES)
                                                                            & tsql_dialects.SQLSERVER_FUNCTIONS))


X1_NAMES = ("SUBSTR", "NVL", "LENGTH", "INSTR", "STRPOS", "CEIL", "INITCAP", "REPEAT", "MOD", "CHR", "GEN_RANDOM_UUID",
            "BITAND", "LISTAGG", "REGEXP_LIKE", "UNISTR")
MARKS = (
    ("SELECT NVL(a, 1) AS v FROM t", exp.Coalesce, ("call", "NVL")),
    ("SELECT LENGTH(a) AS v FROM t", exp.Length, ("call", "LENGTH")),
    ("SELECT LEN(a) AS v FROM t", exp.Length, ("call", "LEN")),
    ("SELECT NVL(a, 1) OVER (ORDER BY a) AS v FROM t", exp.Coalesce, ("call", "NVL")),
    ("SELECT STRING_AGG(a, ',') WITHIN GROUP (ORDER BY a) AS v FROM t", exp.GroupConcat, ("call", "STRING_AGG")),
    ("SELECT {fn LCASE(a)} AS v FROM t", exp.Lower, ("odbc", "LCASE")),
    ("SELECT [LEN](a) AS v FROM t", exp.Length, ("quoted", "LEN")),
    ("SELECT CURRENT_DATE AS v", exp.CurrentDate, ("niladic", "CURRENT_DATE")),
    ("SELECT CURRENT_TIMESTAMP() AS v", exp.CurrentTimestamp, ("call", "CURRENT_TIMESTAMP")),
    ("SELECT 1 AS v FROM t WHERE a = ANY (SELECT 1)", exp.Any, ("word", "ANY")),
)
UNMARKED = ("SELECT dbo.NVL(a, 1) AS v FROM t", "SELECT geography::Point(1, 2, 4326) AS v",
            "SELECT x.query('a') AS v FROM t", "SELECT 1 AS v FROM t WHERE EXISTS (SELECT 1)")


def written_marks(env):
    import sqlglot
    from tsql_translator import tsql_dialects
    bad = []
    for text, cls, mark in MARKS:
        tree = sqlglot.parse_one(text, read=tsql_dialects.TsqlX)
        found = [(type(n).__name__, tsql_dialects.written_names(n)) for n in tree.walk() if isinstance(n, cls)]
        if not found or mark not in found[0][1]:
            bad.append((text, found))
    env.check("the parser keeps the name that the user wrote on the function node, with its name space", not bad, bad)
    marked = []
    for text in UNMARKED:
        tree = sqlglot.parse_one(text, read=tsql_dialects.TsqlX)
        marked.extend((text, type(n).__name__, tsql_dialects.written_names(n)) for n in tree.walk()
                      if tsql_dialects.written_names(n))
    env.check("a schema-qualified call, a :: method, a column method and EXISTS (..) carry no written mark",
              not marked, marked)


NOT_SQLSERVER = (
    ("SELECT SUBSTR(name, 2, 3) AS v FROM customers", 195), ("SELECT NVL(name, 'x') AS v FROM customers", 195),
    ("SELECT LENGTH(name) AS v FROM customers", 195), ("SELECT INSTR(name, 'a') AS v FROM customers", 195),
    ("SELECT STRPOS(name, 'a') AS v FROM customers", 195), ("SELECT CEIL(credit_limit) AS v FROM customers", 195),
    ("SELECT INITCAP(name) AS v FROM customers", 195), ("SELECT REPEAT('ab', 2) AS v", 195),
    ("SELECT MOD(7, 3) AS v", 195), ("SELECT CHR(65) AS v", 195), ("SELECT GEN_RANDOM_UUID() AS v", 195),
    ("SELECT BITAND(6, 3) AS v", 195), ("SELECT LISTAGG(name, ',') AS v FROM customers", 195),
    ("SELECT customer_id FROM customers WHERE REGEXP_LIKE(name, 'a')", 195), ("SELECT UNISTR('a') AS v", 195),
    ("SELECT EXTRACT(year FROM CAST('2020-01-01' AS date)) AS v", 195),
    ("SELECT POSITION('b' IN 'abc') AS v", 195), ("SELECT DATE('2020-01-01') AS v", 195),
    ("SELECT TIME('10:00') AS v", 195), ("SELECT STRING_SPLIT('a,b', ',') AS v", 195),
    ("SELECT INSERT('abc', 1, 1, 'x') AS v", 156), ("SELECT CURRENT_TIMESTAMP() AS v", 102),
    ("SELECT SYSTEM_USER() AS v", 102), ("SELECT [LEN]('a') AS v", 102), ("SELECT {fn NVL(NULL, 1)} AS v", 195),
    ("SELECT {fn LEN('a')} AS v", 195), ("SELECT CURRENT_DATE AS v", 156),
    ("SELECT customer_id FROM customers WHERE CONTAINS(name, 'a')", 7601), ("SELECT FOO_BAR(1) AS v", 195),
    ("SELECT TSQLX_FORMAT(CAST('2020-01-02' AS date), 'dd/MM/yyyy') AS v", 195),
    ("SELECT TSQL_XML_VALUE(1, 2) AS v", 195),
)


def not_sqlserver_refused(env):
    bad = []
    for text, number in NOT_SQLSERVER:
        for target in env.targets:
            result = env.translate(text, target)
            if not _new_refusal(result) or ("Msg %d" % number) not in result.refusal.message:
                bad.append((target, text[7:60], number, " ".join(result.sql.split())[:100] if result.ok
                            else result.refusal.message[:120]))
    env.check("a function name that SQL Server does not have is refused on both targets with the SQL Server error "
              "(%d forms; measured on SQL Server 2022, the targets gave a value)" % len(NOT_SQLSERVER), not bad, bad)


KEPT = (
    "SELECT LEN(name) AS v FROM customers", "SELECT SUBSTRING(name, 2, 3) AS v FROM customers",
    "SELECT ISNULL(name, 'x') AS v FROM customers", "SELECT CEILING(credit_limit) AS v FROM customers",
    "SELECT CHARINDEX('a', name) AS v FROM customers", "SELECT DATEADD(day, 1, created_at) AS v FROM customers",
    "SELECT ROW_NUMBER() OVER (ORDER BY customer_id) AS v FROM customers", "SELECT COUNT(*) AS v FROM customers",
    "SELECT IIF(customer_id > 1, 1, 0) AS v FROM customers", "SELECT CURRENT_TIMESTAMP AS v",
    "SELECT SYSTEM_USER AS v", "SELECT {fn LCASE('AB')} AS v", "SELECT value AS v FROM STRING_SPLIT('a,b', ',')",
    "SELECT c.customer_id, s.value FROM customers c CROSS APPLY STRING_SPLIT('a,b', ',') s",
    "SELECT 1 AS v FROM customers WHERE EXISTS (SELECT 1)", "SELECT 1 AS v WHERE 1 = ANY (SELECT 1)",
    "SELECT CASE WHEN customer_id = 1 THEN 1 END AS v FROM customers", "SELECT dbo.FOO_BAR(1) AS v",
    "SELECT STRING_AGG(name, ',') WITHIN GROUP (ORDER BY name) AS v FROM customers",
    "SELECT FORMAT(CAST('2020-01-02' AS date), 'dd/MM/yyyy') AS v",
    "SELECT STUFF((SELECT ',' + name FROM customers FOR XML PATH(''), TYPE).value('.', 'nvarchar(max)'), 1, 1, '') AS v",
)


def sqlserver_kept(env):
    from tsql_translator import tsql_dates
    from tsql_translator import tsql_dialects
    from tsql_translator import tsql_expr
    env.check("the names that the pre-pass writes (D18 FORMAT, S14 XML .value) are PREPASS_FUNCTIONS",
              {tsql_dates.FORMAT_NAME, tsql_expr.XML_VALUE} <= tsql_dialects.PREPASS_FUNCTIONS,
              sorted(tsql_dialects.PREPASS_FUNCTIONS))
    owner_scan = importlib.import_module("static_checks.owner_scan")
    calls, _ = owner_scan._ga_lists(env.tool_dir)
    refused = []
    for call in calls:
        for target in env.targets:
            result = env.translate("SELECT %s AS k FROM w_matrix" % call, target)
            if _new_refusal(result):
                refused.append((target, call, result.refusal.message[:100]))
    env.check("no call of the GA function catalogue is refused as a name that SQL Server does not have (%d calls)"
              % len(calls), not refused, refused)
    refused = []
    for text in KEPT:
        for target in env.targets:
            result = env.translate(text, target)
            if _new_refusal(result):
                refused.append((target, text[7:60], result.refusal.message[:100]))
    env.check("the common T-SQL forms are not refused as names that SQL Server does not have", not refused, refused)


WHITELIST_NEEDLE = "has no rule of the translator"
LAYER_TWO = ("SELECT BITAND(6, 3) AS v", "SELECT LISTAGG(name, ',') AS v FROM customers", "SELECT UNISTR('a') AS v")


class _Context:
    def __init__(self, target):
        self.target = target
        self.refused = []

    def refuse(self, rid, node=None, detail=None, **_):
        self.refused.append((rid, detail))


def strict_whitelist(env):
    import sqlglot
    from tsql_translator import tsql_dialects
    from tsql_translator import tsql_expr
    from tsql_translator import tsql_owner
    for target in env.targets:
        final = set(tsql_owner.FINAL_FUNCTIONS.get(target, ()))
        rules = set(tsql_owner.RULE_FUNCTIONS.get(target, ()))
        env.check("the pass-through names of %s are T-SQL names (FINAL_FUNCTIONS within SQLSERVER_FUNCTIONS)" % target,
                  final <= tsql_dialects.SQLSERVER_FUNCTIONS, sorted(final - tsql_dialects.SQLSERVER_FUNCTIONS))
        written = set(X1_NAMES) & rules
        env.check("the names that the rules write for %s (SUBSTR, INSTR, NVL ..) are RULE_FUNCTIONS, not pass-through "
                  "names" % target, {"SUBSTR", "INSTR", "NVL"} <= written and not (written & final),
                  (sorted(written), sorted(written & final)))
    saved = tsql_dialects.sqlserver_has
    try:
        tsql_dialects.sqlserver_has = lambda space, name: True
        passed = []
        for text in LAYER_TWO:
            for target in env.targets:
                result = env.translate(text, target)
                if result.ok or WHITELIST_NEEDLE not in result.refusal.message:
                    passed.append((target, text[7:50], " ".join(result.sql.split())[:80] if result.ok
                                   else result.refusal.message[:100]))
        env.check("without the P5 name check the strict whitelist still refuses a call of a name that only the rules "
                  "write and that SQLGlot keeps as written (BITAND, LISTAGG, UNISTR) on both targets", not passed,
                  passed)
    finally:
        tsql_dialects.sqlserver_has = saved
    cases = []
    for target in env.targets:
        for text, rename, expected in (("SELECT BITAND(6, 3) AS v", None, False),
                                       ("SELECT APP_NAME() AS v", "INSTR", True),
                                       ("SELECT DATALENGTH('a') AS v", None, True),
                                       ("SELECT APP_NAME() AS v", None, False)):
            node = sqlglot.parse_one(text, read=tsql_dialects.TsqlX).find(sqlglot.exp.Anonymous)
            node.meta["nid"] = 1
            if rename:
                node.set("this", rename)
            rc = _Context(target)
            tsql_expr._final_class(node, rc)
            if (not rc.refused) != expected:
                cases.append((target, text[7:40], rename, rc.refused))
    env.check("the final check reads FINAL_FUNCTIONS for a call as the user wrote it and RULE_FUNCTIONS for a call "
              "that a rule renamed", not cases, cases)


NILADIC_COLUMNS = (
    ("SELECT systimestamp AS v FROM (SELECT 1 AS systimestamp) AS x", '"systimestamp" AS "v"'),
    ("SELECT x.localtimestamp AS v FROM (SELECT 1 AS localtimestamp) AS x", 'x."localtimestamp" AS "v"'),
    ("SELECT dbtimezone AS v FROM (SELECT 1 AS dbtimezone) AS x", '"dbtimezone" AS "v"'),
    ("SELECT sessiontimezone AS v FROM (SELECT 1 AS sessiontimezone) AS x", '"sessiontimezone" AS "v"'),
    ("SELECT ora_rowscn AS v FROM (SELECT 1 AS ora_rowscn) AS x", '"ora_rowscn" AS "v"'),
    ("SELECT [current_timestamp] AS v FROM (SELECT 1 AS [current_timestamp]) AS x", '"current_timestamp" AS "v"'),
    ("SELECT LOCALTIMESTAMP AS v", '"LOCALTIMESTAMP" AS "v"'),
    ("SELECT 2 AS systimestamp", '2 AS "systimestamp"'),
)


def oracle_niladic_columns(env):
    bad = []
    for text, expected in NILADIC_COLUMNS:
        result = env.translate(text, "oracle")
        sql = " ".join((result.sql or "").split())
        if not result.ok or expected not in sql:
            bad.append((text[7:60], sql[:100] if result.ok else result.refusal.message[:100]))
    env.check("a column or an alias named like an Oracle niladic function (SYSTIMESTAMP, LOCALTIMESTAMP, DBTIMEZONE, "
              "SESSIONTIMEZONE, ORA_ROWSCN, CURRENT_TIMESTAMP) is quoted on Oracle (unquoted, Oracle reads the "
              "function)", not bad, bad)
    result = env.translate("SELECT SYSDATETIME() AS v, CURRENT_TIMESTAMP AS w", "oracle")
    env.check("the T-SQL clock functions stay functions on Oracle", result.ok and "SYSTIMESTAMP" in (result.sql or ""),
              result.refusal or result.sql)


CHECKS = [measured_names, written_marks, not_sqlserver_refused, sqlserver_kept, strict_whitelist,
          oracle_niladic_columns]
