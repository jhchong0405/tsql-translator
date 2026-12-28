"""Measure which function names SQL Server has, and how many arguments each one takes, for the T-SQL translator.

usage: python tools/tsql_sqlserver_names.py --measure --db NAME [--env-dir DIR] [--out FILE]
       python tools/tsql_sqlserver_names.py --constants [--json FILE]
       python tools/tsql_sqlserver_names.py --measure-arity --db NAME [--env-dir DIR] [--out FILE]
       python tools/tsql_sqlserver_names.py --arity-constants [--json FILE]

A user can write a function name that SQL Server does not have (NVL, LENGTH, SUBSTR ..). SQL Server raises Msg 195
("'NVL' is not a recognized built-in function name"), but the SQLGlot parser reads the name as a function that the
targets have, so the translation gave a value: a silent difference. The TsqlX parser marks the name that the user
wrote (``tsql_dialects.WRITTEN``), and the refuse scan (P5) refuses each written name that SQL Server does not have
(``tsql_dialects.sqlserver_refusal``). The names that SQL Server has are the constants of ``tsql_dialects``
(``SQLSERVER_FUNCTIONS``, ``SQLSERVER_ODBC_FUNCTIONS``, ``SQLSERVER_NILADIC``, ``SQLSERVER_WORDS``,
``SQLSERVER_ERRORS``). ``constants`` gives them from the measurement (``tools/tsql_sqlserver_names.json``). A static
check compares them with that file and fails when the parser knows a name that the measurement does not hold.

The candidates (``candidates``): every name that the TsqlX parser reads as a function (``FUNCTIONS``,
``FUNCTION_PARSERS``, ``NO_PAREN_FUNCTION_PARSERS``, the keywords of its function tokens), the names of the final
whitelist and of the rule tables, and the documented T-SQL functions (``DOC_NAMES``). Each one runs on SQL Server in
these name spaces, each statement in a rolled-back transaction of ``check_tsql_engines.go``:

* "call": ``SELECT NAME(args) AS v`` with the argument forms of ``FORMS``, until a form gives a value or an error that
  is not a syntax error. Msg 195 is "not built-in"; any other result (a value, Msg 174 for the argument count ..) is
  "built-in"; a syntax error for every form is "syntax" (a keyword). ``SELECT ALL(1)`` is the ALL quantifier of a
  select list, so ALL is "syntax".
* "odbc": the same inside the ODBC escape ``{fn NAME(args)}``.
* "niladic": ``SELECT NAME AS v`` for the keywords of the niladic function tokens of the parser.
* "word": the statements of ``WORDS`` for the keywords of ``NO_PAREN_FUNCTION_PARSERS``.

The argument counts (``tools/tsql_sqlserver_arity.json``): each name of ``SQLSERVER_FUNCTIONS`` but the forms of
``ARITY_SPECIAL`` runs with 0 to ``ARITY_MAX`` arguments (``arity_sql``). SQL Server checks the count before the types (APPLOCK_MODE(1, 1) raises Msg 8116, APPLOCK_MODE(1) Msg 189), so each
count without a count error is a count that it takes. ``arity_constants`` gives ``tsql_dialects.SQLSERVER_ARITY``, and
the refuse scan P5 refuses a written call with another count (SUBSTRING(x, 2), ROUND(1.5), CONCAT('a'), COALESCE(1)).
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent.parent
JSON_PATH = TOOL_DIR / "tools" / "tsql_sqlserver_names.json"
IDENT = re.compile(r"^[A-Z_][A-Z0-9_]*$")
SYNTAX = frozenset({102, 156, 170, 319, 1018})
FORMS = ("%s()", "%s(1)", "%s(1, 1)", "%s('a')", "%s('a', 'b')", "%s(1, 1, 1)", "%s(1 AS int)", "%s(int, 1)",
         "%s(1, 'a', 'b')", "%s(day, 1, GETDATE())", "%s(int, 1, 1)", "%s(YEAR FROM GETDATE())", "%s('a' IN 'abc')",
         "%s(SQL_TSI_DAY, 1, GETDATE())", "%s(1, SQL_VARCHAR)")
NOT_CALLS = {"ALL": "SELECT ALL(1) is the ALL quantifier of a select list, not a call"}
WORDS = {
    "ANY": "SELECT 1 AS v WHERE 1 = ANY (SELECT 1)",
    "CASE": "SELECT CASE WHEN 1 = 1 THEN 1 END AS v",
    "NEXT": "SELECT NEXT VALUE FOR tsql_names_no_sequence AS v",
    "IF": "SELECT IF(1 > 0, 1, 2) AS v",
    "CONNECT_BY_ROOT": "SELECT CONNECT_BY_ROOT v AS w FROM (SELECT 1 AS v) AS t",
}
DOC_NAMES = """
ASCII CHAR CHARINDEX CONCAT CONCAT_WS DIFFERENCE FORMAT LEFT LEN LOWER LTRIM NCHAR PATINDEX QUOTENAME REPLACE REPLICATE
REVERSE RIGHT RTRIM SOUNDEX SPACE STR STRING_AGG STRING_ESCAPE STRING_SPLIT STUFF SUBSTRING TRANSLATE TRIM UNICODE UPPER
ABS ACOS ASIN ATAN ATN2 CEILING COS COT DEGREES EXP FLOOR LOG LOG10 PI POWER RADIANS RAND ROUND SIGN SIN SQRT SQUARE TAN
GREATEST LEAST CURRENT_TIMESTAMP CURRENT_TIMEZONE CURRENT_TIMEZONE_ID DATE_BUCKET DATEADD DATEDIFF DATEDIFF_BIG
DATEFROMPARTS DATENAME DATEPART DATETIME2FROMPARTS DATETIMEFROMPARTS DATETIMEOFFSETFROMPARTS DATETRUNC DAY EOMONTH
GETDATE GETUTCDATE ISDATE MONTH SMALLDATETIMEFROMPARTS SWITCHOFFSET SYSDATETIME SYSDATETIMEOFFSET SYSUTCDATETIME
TIMEFROMPARTS TODATETIMEOFFSET YEAR CAST CONVERT PARSE TRY_CAST TRY_CONVERT TRY_PARSE CHOOSE IIF COALESCE NULLIF ISNULL
APPROX_COUNT_DISTINCT APPROX_PERCENTILE_CONT APPROX_PERCENTILE_DISC AVG CHECKSUM_AGG COUNT COUNT_BIG GROUPING GROUPING_ID
MAX MIN STDEV STDEVP SUM VAR VARP RANK DENSE_RANK NTILE ROW_NUMBER CUME_DIST FIRST_VALUE LAG LAST_VALUE LEAD
PERCENTILE_CONT PERCENTILE_DISC PERCENT_RANK ISJSON JSON_ARRAY JSON_MODIFY JSON_OBJECT JSON_PATH_EXISTS JSON_QUERY
JSON_VALUE OPENJSON BIT_COUNT GET_BIT LEFT_SHIFT RIGHT_SHIFT SET_BIT APP_NAME BINARY_CHECKSUM CHECKSUM COMPRESS
CONNECTIONPROPERTY CONTEXT_INFO CURRENT_REQUEST_ID CURRENT_TRANSACTION_ID DECOMPRESS ERROR_LINE ERROR_MESSAGE
ERROR_NUMBER ERROR_PROCEDURE ERROR_SEVERITY ERROR_STATE FORMATMESSAGE GET_FILESTREAM_TRANSACTION_CONTEXT GETANSINULL
HOST_ID HOST_NAME ISNUMERIC MIN_ACTIVE_ROWVERSION NEWID NEWSEQUENTIALID ROWCOUNT_BIG SESSION_CONTEXT XACT_STATE
APPLOCK_MODE APPLOCK_TEST ASSEMBLYPROPERTY COL_LENGTH COL_NAME COLUMNPROPERTY DATABASE_PRINCIPAL_ID DATABASEPROPERTYEX
DB_ID DB_NAME FILE_ID FILE_IDEX FILE_NAME FILEGROUP_ID FILEGROUP_NAME FILEGROUPPROPERTY FILEPROPERTY FILEPROPERTYEX
FULLTEXTCATALOGPROPERTY FULLTEXTSERVICEPROPERTY INDEX_COL INDEXKEY_PROPERTY INDEXPROPERTY OBJECT_DEFINITION OBJECT_ID
OBJECT_NAME OBJECT_SCHEMA_NAME OBJECTPROPERTY OBJECTPROPERTYEX ORIGINAL_DB_NAME PARSENAME SCHEMA_ID SCHEMA_NAME
SCOPE_IDENTITY SERVERPROPERTY STATS_DATE TYPE_ID TYPE_NAME TYPEPROPERTY COLLATIONPROPERTY SQL_VARIANT_PROPERTY
CURSOR_STATUS DATABASEPROPERTY CERTENCODED CERTPRIVATEKEY CURRENT_USER HAS_DBACCESS HAS_PERMS_BY_NAME IS_MEMBER
IS_ROLEMEMBER IS_SRVROLEMEMBER LOGINPROPERTY ORIGINAL_LOGIN PERMISSIONS PWDENCRYPT PWDCOMPARE SESSION_USER
SESSIONPROPERTY SUSER_ID SUSER_NAME SUSER_SID SUSER_SNAME SYSTEM_USER USER USER_ID USER_NAME ASYMKEY_ID ASYMKEYPROPERTY
CERT_ID CERTPROPERTY CRYPT_GEN_RANDOM DECRYPTBYASYMKEY DECRYPTBYCERT DECRYPTBYKEY DECRYPTBYKEYAUTOASYMKEY
DECRYPTBYKEYAUTOCERT DECRYPTBYPASSPHRASE ENCRYPTBYASYMKEY ENCRYPTBYCERT ENCRYPTBYKEY ENCRYPTBYPASSPHRASE HASHBYTES
IS_OBJECTSIGNED KEY_GUID KEY_ID KEY_NAME SIGNBYASYMKEY SIGNBYCERT SYMKEYPROPERTY VERIFYSIGNEDBYCERT
VERIFYSIGNEDBYASYMKEY COLUMNS_UPDATED EVENTDATA TRIGGER_NESTLEVEL UPDATE TEXTPTR TEXTVALID OPENDATASOURCE OPENQUERY
OPENROWSET OPENXML GENERATE_SERIES CHANGETABLE CONTAINSTABLE FREETEXTTABLE PREDICT CONTAINS FREETEXT DATALENGTH
IDENT_CURRENT IDENT_INCR IDENT_SEED IDENTITY PUBLISHINGSERVERNAME TERTIARY_WEIGHTS GRAPH_ID_FROM_NODE_ID
GRAPH_ID_FROM_EDGE_ID NODE_ID_FROM_PARTS EDGE_ID_FROM_PARTS OBJECT_ID_FROM_NODE_ID OBJECT_ID_FROM_EDGE_ID
FILETABLEROOTPATH GETFILENAMESPACEPATH GETPATHLOCATOR PATHNAME LAST_NODE SHORTEST_PATH GET_TRANSMISSION_STATUS
EDIT_DISTANCE EDIT_DISTANCE_SIMILARITY JARO_WINKLER_DISTANCE JARO_WINKLER_SIMILARITY REGEXP_LIKE REGEXP_REPLACE
REGEXP_SUBSTR REGEXP_INSTR REGEXP_COUNT REGEXP_MATCHES REGEXP_SPLIT_TO_TABLE JSON_CONTAINS JSON_ARRAYAGG JSON_OBJECTAGG
UNISTR PRODUCT BASE64_ENCODE BASE64_DECODE CURRENT_DATE VECTOR_DISTANCE VECTOR_NORM VECTOR_NORMALIZE VECTORPROPERTY
BIT_LENGTH CHAR_LENGTH CHARACTER_LENGTH OCTET_LENGTH LCASE UCASE LOCATE POSITION INSERT REPEAT CURDATE CURTIME
DAYNAME DAYOFMONTH DAYOFWEEK DAYOFYEAR HOUR MINUTE SECOND MONTHNAME QUARTER WEEK NOW TIMESTAMPADD TIMESTAMPDIFF
EXTRACT IFNULL DATABASE TRUNCATE MOD ATAN2 LENGTH
"""


def _on_path():
    for path in (TOOL_DIR, TOOL_DIR / "tests" / "static_checks"):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))


def parser_names():
    """{name: kinds}: the names that the TsqlX parser reads as a function ("call": FUNCTIONS, FUNCTION_PARSERS and
    the keywords of its function tokens; "niladic": the keywords of NO_PAREN_FUNCTIONS; "word":
    NO_PAREN_FUNCTION_PARSERS)."""
    _on_path()
    from tsql_translator import tsql_dialects
    parser, tokenizer = tsql_dialects.TsqlX.Parser, tsql_dialects.TsqlX.Tokenizer
    out = {}

    def add(names, kind):
        for name in names:
            name = (name or "").upper()
            if IDENT.match(name):
                out.setdefault(name, set()).add(kind)
    add(parser.FUNCTIONS, "call")
    add(parser.FUNCTION_PARSERS, "call")
    add([k for k, v in tokenizer.KEYWORDS.items() if v in parser.FUNC_TOKENS], "call")
    add([k for k, v in tokenizer.KEYWORDS.items() if v in parser.NO_PAREN_FUNCTIONS], "niladic")
    add(parser.NO_PAREN_FUNCTION_PARSERS, "word")
    return out


def candidates():
    """The sorted candidate names (see the module text)."""
    _on_path()
    import owner_scan
    from tsql_translator import tsql_dialects
    from tsql_translator import tsql_owner_sites
    from tsql_translator import tsql_strings
    names = set(parser_names())
    for table in (tsql_owner_sites.FINAL_FUNCTIONS, getattr(tsql_owner_sites, "RULE_FUNCTIONS", {})):
        for values in table.values():
            names.update(values)
    names.update(tsql_dialects.KEPT_FUNCTIONS)
    names.update(tsql_strings.NO_TARGET_FUNCTIONS)
    names.update(tsql_strings.TEXT_ANONYMOUS)
    names.update(owner_scan._code_classes(owner_scan.TOOL_DIR)[1])
    names.update(DOC_NAMES.split())
    return sorted(n for n in {n.upper() for n in names} if IDENT.match(n))


def _run(engines, db, sql):
    result = engines.go("mssql", sql, None, db)[0]
    if result["ok"]:
        return None, " ".join(str(result.get("exact") or result.get("rows")).split())[:120]
    match = re.match(r"Msg (\d+): (.*)", result["error"] or "", re.S)
    if match is None:
        return -1, " ".join((result["error"] or "").split())[:200]
    return int(match.group(1)), " ".join(match.group(2).split())[:200]


def _probe(engines, db, name, wrap):
    """[class, msg, text, sql] of the first decisive argument form of ``name``."""
    last = None
    for form in FORMS:
        sql = "SELECT %s AS v" % (wrap % (form % name))
        msg, text = _run(engines, db, sql)
        last = [msg, text, sql]
        if msg == 195:
            return ["not_builtin"] + last
        if msg not in SYNTAX:
            return ["builtin"] + last
    return ["syntax"] + last


def measure(db, env_dir):
    sys.path.insert(0, str(TOOL_DIR / "tests" / "engines"))
    _on_path()
    import tsql_engine as eng
    if env_dir:
        os.environ["TSQL_ENV_DIR"] = env_dir
        eng.set_env_dir(env_dir)
    import check_tsql_engines as engines
    names = candidates()
    kinds = parser_names()
    started = time.time()
    out = {"meta": {}, "call": {}, "odbc": {}, "niladic": {}, "word": {}}
    for name in names:
        row = _probe(engines, db, name, "%s")
        if name in NOT_CALLS:
            row = ["syntax"] + row[1:] + [NOT_CALLS[name]]
        out["call"][name] = row
        out["odbc"][name] = _probe(engines, db, name, "{fn %s}")
    for name in sorted(n for n, k in kinds.items() if "niladic" in k):
        sql = "SELECT %s AS v" % name
        msg, text = _run(engines, db, sql)
        out["niladic"][name] = [("builtin" if msg is None else "not_builtin"), msg, text, sql]
    for name in sorted(n for n, k in kinds.items() if "word" in k):
        sql = WORDS.get(name)
        if sql is None:
            out["word"][name] = ["unmeasured", None, "no statement in WORDS", None]
            continue
        msg, text = _run(engines, db, sql)
        out["word"][name] = [("not_builtin" if msg in SYNTAX else "builtin"), msg, text, sql]
    version = _run(engines, db, "SELECT CAST(SERVERPROPERTY('ProductVersion') AS varchar(40)) + ' ' + "
                                "CAST(SERVERPROPERTY('ProductLevel') AS varchar(40)) AS v")[1]
    out["meta"] = {"server": "SQL Server " + re.sub(r"[\[\]']", "", version), "db": db, "candidates": len(names),
                   "seconds": round(time.time() - started, 1), "tool": "tools/tsql_sqlserver_names.py --measure",
                   "date": time.strftime("%Y-%m-%d %H:%M %z")}
    return out


ARITY_PATH = TOOL_DIR / "tools" / "tsql_sqlserver_arity.json"
ARITY_MAX = 7
ARITY_SPECIAL = {
    "CAST": "CAST(x AS type)", "TRY_CAST": "TRY_CAST(x AS type)", "PARSE": "PARSE(x AS type [USING culture])",
    "TRY_PARSE": "TRY_PARSE(x AS type [USING culture])", "IDENTITY": "IDENTITY(type[, seed, increment]) of SELECT INTO",
    "JSON_OBJECT": "JSON_OBJECT(key: value, ..)",
}
ARITY_COUNT_ERRORS = frozenset({102, 174, 189, 1076, 4114, 10755})
ARITY_WINDOW = ("CUME_DIST", "DENSE_RANK", "FIRST_VALUE", "LAG", "LAST_VALUE", "LEAD", "NTILE", "PERCENT_RANK", "RANK",
                "ROW_NUMBER")
ARITY_WITHIN = ("APPROX_PERCENTILE_CONT", "APPROX_PERCENTILE_DISC", "PERCENTILE_CONT", "PERCENTILE_DISC")
ARITY_FIRST = {"IIF": "1 = 1", "CONVERT": "int", "TRY_CONVERT": "int"}
ARITY_TEXT = re.compile(r"requires (at least )?(\d+)( to (\d+))? argument|takes between (\d+) and (\d+) argument")


def arity_sql(name, count):
    """The measured statement of ``name`` with ``count`` arguments (each 1; the first one of ``ARITY_FIRST``; a window
    function over one row, an ordered-set function WITHIN GROUP)."""
    args = ["1"] * count
    if count and name in ARITY_FIRST:
        args[0] = ARITY_FIRST[name]
    call = "%s(%s)" % (name, ", ".join(args))
    if name in ARITY_WINDOW:
        return "SELECT %s OVER (ORDER BY t.v) AS w FROM (SELECT 1 AS v) AS t" % call
    if name in ARITY_WITHIN:
        return "SELECT %s WITHIN GROUP (ORDER BY t.v)%s AS w FROM (SELECT 1 AS v) AS t" % (
            call, " OVER ()" if name.startswith("PERCENTILE") else "")
    return "SELECT %s AS v" % call


def measure_arity(db, env_dir):
    """{"meta": .., "functions": {name: [[count, error number or None, text], ..]}} of each name of
    ``tsql_dialects.SQLSERVER_FUNCTIONS`` (but ``ARITY_SPECIAL``) with 0 to ``ARITY_MAX`` arguments."""
    sys.path.insert(0, str(TOOL_DIR / "tests" / "engines"))
    _on_path()
    import tsql_engine as eng
    if env_dir:
        os.environ["TSQL_ENV_DIR"] = env_dir
        eng.set_env_dir(env_dir)
    import check_tsql_engines as engines
    from tsql_translator import tsql_dialects
    started = time.time()
    out = {"meta": {}, "functions": {}}
    for name in sorted(tsql_dialects.SQLSERVER_FUNCTIONS - set(ARITY_SPECIAL)):
        rows = []
        for count in range(ARITY_MAX + 1):
            msg, text = _run(engines, db, arity_sql(name, count))
            rows.append([count, msg, text])
        out["functions"][name] = rows
    version = _run(engines, db, "SELECT CAST(SERVERPROPERTY('ProductVersion') AS varchar(40)) AS v")[1]
    out["meta"] = {"server": "SQL Server " + re.sub(r"[\[\]']", "", version), "db": db, "max": ARITY_MAX,
                   "special": ARITY_SPECIAL, "seconds": round(time.time() - started, 1),
                   "tool": "tools/tsql_sqlserver_names.py --measure-arity", "date": time.strftime("%Y-%m-%d %H:%M %z")}
    return out


def arity_constants(doc):
    """``tsql_dialects.SQLSERVER_ARITY`` that the arity measurement ``doc`` gives: {name: (low, high, below,
    above)}. The counts that SQL Server takes are the measured counts without an argument-count error
    (``ARITY_COUNT_ERRORS``: Msg 174, 189, 1076, 4114, 10755, or the syntax error 102 of COALESCE(1) and NULLIF(1,
    1, 1)); a call without arguments has no value that can raise, so the count 0 is taken only without an error
    (IIF() raises Msg 4145, LEFT() Msg 102). The counts must be one run low..high. ``high`` is None when the largest measured count is taken and the count message
    gives no bound ("at least"), else the bound of the message. ``below`` and ``above``: the error number of the count
    low - 1 and high + 1 (None when not measured). A function that takes no measured count (DATETIME2FROMPARTS needs
    8 arguments, NEWSEQUENTIALID only a DEFAULT) has the count of its one count message."""
    out = {}
    for name, rows in sorted(doc["functions"].items()):
        taken = [count for count, msg, _ in rows if msg is None or count and msg not in ARITY_COUNT_ERRORS]
        if not taken:
            bounds = {(int(f.group(2) or f.group(5)), int(f.group(4) or f.group(6) or f.group(2)))
                      for _, msg, text in rows if msg in ARITY_COUNT_ERRORS
                      for f in [ARITY_TEXT.search(text or "")] if f and not f.group(1)}
            if len(bounds) == 1:
                low, high = bounds.pop()
                out[name] = (low, high, 174, 174)
            continue
        low, high = min(taken), max(taken)
        if taken != list(range(low, high + 1)):
            raise ValueError("%s takes the counts %s: not one run" % (name, taken))
        numbers = {count: msg for count, msg, _ in rows}
        if high == doc["meta"]["max"]:
            bound = None
            for _, msg, text in rows:
                found = ARITY_TEXT.search(text or "")
                if msg in ARITY_COUNT_ERRORS and found and not found.group(1):
                    bound = int(found.group(4) or found.group(6) or found.group(2))
            high = bound
        out[name] = (low, high, numbers.get(low - 1), numbers.get(high + 1) if high is not None else None)
    return out


def constants(doc):
    """The constants of ``tsql_dialects`` that the measurement ``doc`` gives: (SQLSERVER_FUNCTIONS,
    SQLSERVER_ODBC_FUNCTIONS, SQLSERVER_NILADIC, SQLSERVER_WORDS, SQLSERVER_ERRORS). SQLSERVER_ERRORS: {(name
    space, name): the SQL Server error number} of each name that the parser reads in that name space and that SQL
    Server does not have, when the number is not 195."""
    kinds = parser_names()
    callable_names = {n for n, k in kinds.items() if "call" in k}

    def has(space):
        return frozenset(n for n, row in doc[space].items() if row[0] == "builtin")
    errors = {}
    for space, names in (("call", callable_names), ("odbc", callable_names),
                         ("niladic", set(doc["niladic"])), ("word", set(doc["word"]))):
        for name in sorted(names):
            row = doc[space].get(name)
            if row is not None and row[0] != "builtin" and row[1] not in (None, 195):
                errors[(space, name)] = row[1]
    return has("call"), has("odbc"), has("niladic"), has("word"), errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--measure", action="store_true")
    parser.add_argument("--constants", action="store_true")
    parser.add_argument("--measure-arity", action="store_true")
    parser.add_argument("--arity-constants", action="store_true")
    parser.add_argument("--db")
    parser.add_argument("--env-dir")
    parser.add_argument("--out")
    parser.add_argument("--json")
    args = parser.parse_args(argv)
    if args.measure:
        if not args.db:
            parser.error("--measure needs --db")
        doc, out = measure(args.db, args.env_dir), Path(args.out or JSON_PATH)
        out.write_text(json.dumps(doc, indent=0, sort_keys=True) + "\n", encoding="utf-8")
        counts = {space: sum(1 for row in doc[space].values() if row[0] == "builtin") for space in doc if space != "meta"}
        print("wrote %s: %d candidates, built-in %s, %s s" % (out, doc["meta"]["candidates"], counts,
                                                              doc["meta"]["seconds"]))
        return 0
    if args.measure_arity:
        if not args.db:
            parser.error("--measure-arity needs --db")
        doc, out = measure_arity(args.db, args.env_dir), Path(args.out or ARITY_PATH)
        out.write_text(json.dumps(doc, indent=0, sort_keys=True) + "\n", encoding="utf-8")
        print("wrote %s: %d functions, %s s" % (out, len(doc["functions"]), doc["meta"]["seconds"]))
        return 0
    if args.arity_constants:
        doc = json.loads(Path(args.json or ARITY_PATH).read_text(encoding="utf-8"))
        for name, value in sorted(arity_constants(doc).items()):
            print(name, value)
        return 0
    if args.constants:
        doc = json.loads(Path(args.json or JSON_PATH).read_text(encoding="utf-8"))
        for value in constants(doc):
            print(sorted(value.items()) if isinstance(value, dict) else sorted(value))
        return 0
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
