"""SQLGlot dialects of the T-SQL translator.

``TsqlX`` reads the T-SQL text. Its tokenizer adds ``!<`` and ``!>`` (B07). Its parser keeps the SQL Server
function names that plain SQLGlot maps to a lossy node (GETDATE and SYSDATETIME both become CURRENT_TIMESTAMP,
DATENAME becomes a format string, PARSE does not parse) as ``exp.Anonymous`` nodes with ``meta["tsql"]`` set to
the upper-case name, so that the rule modules see the exact function (``tsql_base.tsql_name(node)``). A node that
no rule rewrites is generated as written and the target engine rejects it: never a silent change. Every function
node that the user wrote without a schema keeps the written name space and name in ``meta[WRITTEN]``: the parser reads
NVL as COALESCE and LENGTH as LEN, and the refuse scan P5 refuses each written name that SQL Server does not have
(``SQLSERVER_FUNCTIONS`` and the other measured names, ``sqlserver_refusal``).

The names that SQL Server 2022 CU26 has were measured on the engine. A
call ``NAME(..)`` of a name outside ``SQLSERVER_FUNCTIONS`` raises on SQL Server: Msg 195 ("'NVL' is not a recognized
built-in function name"), or the number of ``SQLSERVER_ERRORS`` for a keyword. ``SQLSERVER_ODBC_FUNCTIONS``: the names
of the ODBC escape ``{fn NAME(..)}``; ``SQLSERVER_NILADIC``: the keywords of the niladic function tokens that SQL
Server has (CURRENT_DATE and CURRENT_TIME are keywords that it does not have); ``SQLSERVER_WORDS``: the words of the
no-paren function parsers that are T-SQL (CASE, NEXT VALUE FOR, ``= ANY (..)``). ``PREPASS_FUNCTIONS``: the names
that the pre-pass P2 writes into the text (``tsql_date_parse.FORMAT_NAME`` of D18, ``tsql_strings.XML_VALUE`` of S14), a
rule's names, which P2 refuses when the user wrote them.

The parser also keeps the written argument count of each call:
``SQLSERVER_ARITY`` is the measured count range of each built-in (``tools/tsql_sqlserver_names.py --measure-arity``,
``tools/tsql_sqlserver_arity.json``; group j1 compares it with the measurement: {name: (low, high, the error number
below low, the error number above high)}, high None for no bound), and P5 refuses a call outside it (SUBSTRING(x, 2)
raises Msg 174, COALESCE(1) Msg 102, where the targets gave a value) and the ANSI SUBSTRING(x FROM 2 FOR 3) (Msg 156).
An ODBC escape ``{fn NAME(..)}`` is refused unless an engine test shows its translation equal:
``SQLSERVER_ODBC_EQUAL`` holds the names whose literal and column cases PASS on both targets. {fn CONCAT(x, 'b')} is
SILENT (the ODBC CONCAT of a NULL is NULL), {fn
COS(..)} SILENT in the last bit, {fn CHAR(e_ti)} LOUD on PostgreSQL, and LTRIM, RTRIM, SPACE and SUBSTRING show the
Oracle '' class (KNOWN): these stay refused.

``OracleX`` and ``PostgresX`` write the target text. Their generators start from the SQLGlot generators of 30.23.0
and add:

* ``TRANSFORMS``: a copy of the base dict; ``install_transforms(target, mapping)`` adds the entries that the rule
  modules declare (``GENERATOR_ORACLE`` / ``GENERATOR_POSTGRES``: expression class -> ``fn(generator, node) ->
  str``). ``tsql.py`` installs them once at import.
* method hooks for ``lateral_sql``, ``set_operation``, ``merge_sql``, ``delete_sql`` and ``datatype_sql``: a rule
  module declares ``GENERATOR_METHODS = {("oracle", "merge_sql"): fn}`` with ``fn(generator, node, base) -> str``
  (``base(node)`` is the SQLGlot method); without a hook the SQLGlot method runs.
* Oracle: ``CTE_RECURSIVE_KEYWORD_REQUIRED = False`` (Oracle has no RECURSIVE keyword), ``SUPPORTS_SELECT_INTO =
  False`` and ``VALUES_AS_TABLE = False``. SQLGlot drops the INTO of a SELECT INTO when ``SUPPORTS_SELECT_INTO`` is
  False; here that raises an unsupported error instead (M16 turns SELECT INTO into CREATE TABLE AS before the
  generator runs).

Steps P2 to P15: see ``tsql.py``.
"""

import re

from sqlglot import exp
from sqlglot.dialects.oracle import Oracle
from sqlglot.dialects.postgres import Postgres
from sqlglot.dialects.tsql import TSQL
from sqlglot.tokens import TokenType

# T-SQL functions kept as exp.Anonymous with meta["tsql"].
KEPT_FUNCTIONS = ("GETDATE", "SYSDATETIME", "GETUTCDATE", "SYSUTCDATETIME", "DATALENGTH", "PATINDEX", "QUOTENAME",
                  "STR", "NCHAR", "STDEVP", "VAR", "VARP", "DATETIME2FROMPARTS", "SMALLDATETIMEFROMPARTS",
                  "TIMEFROMPARTS", "ISDATE", "ISNUMERIC", "LOG10")


def kept(name, args):
    """An exp.Anonymous for the T-SQL function ``name`` with its arguments, marked with meta["tsql"]."""
    node = exp.Anonymous(this=name, expressions=list(args))
    node.meta["tsql"] = name
    return node


def _kept_builder(name):
    return lambda args: kept(name, args)


def _build_json_value(args):
    return exp.JSONExtractScalar(this=args[0], expression=args[1]) if len(args) == 2 else kept("JSON_VALUE", args)


def _build_square(args):
    node = TSQL.Parser.FUNCTIONS["SQUARE"](args)
    node.meta["tsql"] = "SQUARE"
    return node


def _parse_datename(self):
    """DATENAME(part, expr) -> Anonymous("DATENAME", [Var(part), expr])."""
    part = self._parse_var(any_token=True, tokens=[TokenType.IDENTIFIER])
    value = self._match(TokenType.COMMA) and self._parse_bitwise()
    return kept("DATENAME", [part, value] if value is not None else [part])


def _parse_parse(name):
    """PARSE / TRY_PARSE(expr AS type [USING culture]) -> Anonymous(name, [expr, DataType[, culture]])."""

    def parse(self):
        value = self._parse_bitwise()
        args = [value]
        if self._match(TokenType.ALIAS):
            args.append(self._parse_types())
        if self._match(TokenType.USING):
            args.append(self._parse_bitwise())
        return kept(name, args)

    return parse


SQLSERVER_FUNCTIONS = frozenset({
    "ABS", "ACOS", "APPLOCK_MODE", "APPLOCK_TEST", "APPROX_COUNT_DISTINCT", "APPROX_PERCENTILE_CONT",
    "APPROX_PERCENTILE_DISC", "APP_NAME", "ASCII", "ASIN", "ASSEMBLYPROPERTY", "ASYMKEYPROPERTY", "ASYMKEY_ID",
    "ATAN", "ATN2", "AVG", "BINARY_CHECKSUM", "BIT_COUNT", "CAST", "CEILING", "CERTENCODED", "CERTPRIVATEKEY",
    "CERTPROPERTY", "CERT_ID", "CHAR", "CHARINDEX", "CHECKSUM", "CHECKSUM_AGG", "CHOOSE", "COALESCE",
    "COLLATIONPROPERTY", "COLUMNPROPERTY", "COLUMNS_UPDATED", "COL_LENGTH", "COL_NAME", "COMPRESS", "CONCAT",
    "CONCAT_WS", "CONNECTIONPROPERTY", "CONTEXT_INFO", "CONVERT", "COS", "COT", "COUNT", "COUNT_BIG",
    "CRYPT_GEN_RANDOM", "CUME_DIST", "CURRENT_REQUEST_ID", "CURRENT_TIMEZONE", "CURRENT_TIMEZONE_ID",
    "CURRENT_TRANSACTION_ID", "CURSOR_STATUS", "DATABASEPROPERTY", "DATABASEPROPERTYEX", "DATABASE_PRINCIPAL_ID",
    "DATALENGTH", "DATEADD", "DATEDIFF", "DATEDIFF_BIG", "DATEFROMPARTS", "DATENAME", "DATEPART",
    "DATETIME2FROMPARTS", "DATETIMEFROMPARTS", "DATETIMEOFFSETFROMPARTS", "DATETRUNC", "DATE_BUCKET", "DAY", "DB_ID",
    "DB_NAME", "DECOMPRESS", "DECRYPTBYASYMKEY", "DECRYPTBYCERT", "DECRYPTBYKEY", "DECRYPTBYKEYAUTOASYMKEY",
    "DECRYPTBYKEYAUTOCERT", "DECRYPTBYPASSPHRASE", "DEGREES", "DENSE_RANK", "DIFFERENCE", "EDGE_ID_FROM_PARTS",
    "ENCRYPTBYASYMKEY", "ENCRYPTBYCERT", "ENCRYPTBYKEY", "ENCRYPTBYPASSPHRASE", "EOMONTH", "ERROR_LINE",
    "ERROR_MESSAGE", "ERROR_NUMBER", "ERROR_PROCEDURE", "ERROR_SEVERITY", "ERROR_STATE", "EVENTDATA", "EXP",
    "FILEGROUPPROPERTY", "FILEGROUP_ID", "FILEGROUP_NAME", "FILEPROPERTY", "FILEPROPERTYEX", "FILETABLEROOTPATH",
    "FILE_ID", "FILE_IDEX", "FILE_NAME", "FIRST_VALUE", "FLOOR", "FORMAT", "FORMATMESSAGE",
    "FULLTEXTCATALOGPROPERTY", "FULLTEXTSERVICEPROPERTY", "GETANSINULL", "GETDATE", "GETPATHLOCATOR", "GETUTCDATE",
    "GET_BIT", "GET_FILESTREAM_TRANSACTION_CONTEXT", "GET_TRANSMISSION_STATUS", "GRAPH_ID_FROM_EDGE_ID",
    "GRAPH_ID_FROM_NODE_ID", "GREATEST", "GROUPING", "GROUPING_ID", "HASHBYTES", "HAS_DBACCESS", "HAS_PERMS_BY_NAME",
    "HOST_ID", "HOST_NAME", "IDENTITY", "IDENT_CURRENT", "IDENT_INCR", "IDENT_SEED", "IIF", "INDEXKEY_PROPERTY",
    "INDEXPROPERTY", "INDEX_COL", "ISDATE", "ISJSON", "ISNULL", "ISNUMERIC", "IS_MEMBER", "IS_OBJECTSIGNED",
    "IS_ROLEMEMBER", "IS_SRVROLEMEMBER", "JSON_ARRAY", "JSON_MODIFY", "JSON_OBJECT", "JSON_PATH_EXISTS",
    "JSON_QUERY", "JSON_VALUE", "KEY_GUID", "KEY_ID", "KEY_NAME", "LAG", "LAST_VALUE", "LEAD", "LEAST", "LEFT",
    "LEFT_SHIFT", "LEN", "LOG", "LOG10", "LOGINPROPERTY", "LOWER", "LTRIM", "MAX", "MIN", "MIN_ACTIVE_ROWVERSION",
    "MONTH", "NCHAR", "NEWID", "NEWSEQUENTIALID", "NODE_ID_FROM_PARTS", "NTILE", "NULLIF", "OBJECTPROPERTY",
    "OBJECTPROPERTYEX", "OBJECT_DEFINITION", "OBJECT_ID", "OBJECT_ID_FROM_EDGE_ID", "OBJECT_ID_FROM_NODE_ID",
    "OBJECT_NAME", "OBJECT_SCHEMA_NAME", "ORIGINAL_DB_NAME", "ORIGINAL_LOGIN", "PARSE", "PARSENAME", "PATINDEX",
    "PERCENTILE_CONT", "PERCENTILE_DISC", "PERCENT_RANK", "PERMISSIONS", "PI", "POWER", "PUBLISHINGSERVERNAME",
    "PWDCOMPARE", "PWDENCRYPT", "QUOTENAME", "RADIANS", "RAND", "RANK", "REPLACE", "REPLICATE", "REVERSE", "RIGHT",
    "RIGHT_SHIFT", "ROUND", "ROWCOUNT_BIG", "ROW_NUMBER", "RTRIM", "SCHEMA_ID", "SCHEMA_NAME", "SCOPE_IDENTITY",
    "SERVERPROPERTY", "SESSIONPROPERTY", "SESSION_CONTEXT", "SET_BIT", "SIGN", "SIGNBYASYMKEY", "SIGNBYCERT", "SIN",
    "SMALLDATETIMEFROMPARTS", "SOUNDEX", "SPACE", "SQL_VARIANT_PROPERTY", "SQRT", "SQUARE", "STATS_DATE", "STDEV",
    "STDEVP", "STR", "STRING_AGG", "STRING_ESCAPE", "STUFF", "SUBSTRING", "SUM", "SUSER_ID", "SUSER_NAME",
    "SUSER_SID", "SUSER_SNAME", "SWITCHOFFSET", "SYMKEYPROPERTY", "SYSDATETIME", "SYSDATETIMEOFFSET",
    "SYSUTCDATETIME", "TAN", "TERTIARY_WEIGHTS", "TEXTPTR", "TEXTVALID", "TIMEFROMPARTS", "TODATETIMEOFFSET",
    "TRANSLATE", "TRIGGER_NESTLEVEL", "TRIM", "TRY_CAST", "TRY_CONVERT", "TRY_PARSE", "TYPEPROPERTY", "TYPE_ID",
    "TYPE_NAME", "UNICODE", "UPPER", "USER_ID", "USER_NAME", "VAR", "VARP", "VERIFYSIGNEDBYASYMKEY",
    "VERIFYSIGNEDBYCERT", "XACT_STATE", "YEAR"
})
SQLSERVER_ODBC_FUNCTIONS = frozenset({
    "ABS", "ACOS", "ASCII", "ASIN", "ATAN", "ATAN2", "BIT_LENGTH", "CEILING", "CHAR", "CONCAT", "CONVERT", "COS",
    "COT", "CURDATE", "CURRENT_DATE", "CURRENT_TIME", "CURRENT_TIMESTAMP", "CURTIME", "DATABASE", "DAYNAME",
    "DAYOFMONTH", "DAYOFWEEK", "DAYOFYEAR", "DEGREES", "DIFFERENCE", "EXP", "FLOOR", "HOUR", "IFNULL", "INSERT",
    "LCASE", "LEFT", "LENGTH", "LOCATE", "LOG", "LOG10", "LTRIM", "MINUTE", "MOD", "MONTH", "MONTHNAME", "NOW",
    "OCTET_LENGTH", "PI", "POWER", "QUARTER", "RADIANS", "RAND", "REPEAT", "REPLACE", "RIGHT", "ROUND",
    "ROWCOUNT_BIG", "RTRIM", "SECOND", "SIGN", "SIN", "SOUNDEX", "SPACE", "SQRT", "SUBSTRING", "TAN", "TIMESTAMPADD",
    "TIMESTAMPDIFF", "TRUNCATE", "UCASE", "USER", "WEEK", "YEAR"
})
SQLSERVER_NILADIC = frozenset({
    "CURRENT_TIMESTAMP", "CURRENT_USER", "SESSION_USER", "SYSTEM_USER"
})
SQLSERVER_WORDS = frozenset({
    "ANY", "CASE", "NEXT"
})
SQLSERVER_ERRORS = {
    ("call", "AND"): 156, ("call", "ANY"): 156, ("call", "CASE"): 102, ("call", "COLLATE"): 156,
    ("call", "CONTAINS"): 156, ("call", "CURRENT_DATE"): 156, ("call", "CURRENT_TIME"): 156,
    ("call", "CURRENT_TIMESTAMP"): 102, ("call", "CURRENT_USER"): 102, ("call", "DECLARE"): 156,
    ("call", "DOUBLE"): 156, ("call", "EXISTS"): 156, ("call", "IF"): 156, ("call", "INDEX"): 1018,
    ("call", "INSERT"): 156, ("call", "LIKE"): 156, ("call", "MERGE"): 156, ("call", "NULL"): 102,
    ("call", "OR"): 156, ("call", "PRINT"): 156, ("call", "SESSION_USER"): 102, ("call", "SOME"): 156,
    ("call", "SYSTEM_USER"): 102, ("call", "TABLE"): 156, ("call", "TRUNCATE"): 156, ("call", "UNION"): 156,
    ("niladic", "CURRENT_DATE"): 156, ("niladic", "CURRENT_TIME"): 156, ("odbc", "ALL"): 156, ("odbc", "AND"): 156,
    ("odbc", "ANY"): 156, ("odbc", "CASE"): 156, ("odbc", "COALESCE"): 156, ("odbc", "COLLATE"): 156,
    ("odbc", "CONTAINS"): 156, ("odbc", "CURRENT_USER"): 156, ("odbc", "DECLARE"): 156, ("odbc", "DOUBLE"): 156,
    ("odbc", "EXISTS"): 156, ("odbc", "IF"): 156, ("odbc", "INDEX"): 1018, ("odbc", "LIKE"): 156,
    ("odbc", "MERGE"): 156, ("odbc", "NULL"): 156, ("odbc", "NULLIF"): 156, ("odbc", "OR"): 156,
    ("odbc", "PRINT"): 156, ("odbc", "SESSION_USER"): 156, ("odbc", "SOME"): 156, ("odbc", "SYSTEM_USER"): 156,
    ("odbc", "TABLE"): 156, ("odbc", "TRY_CONVERT"): 156, ("odbc", "UNION"): 156, ("word", "CONNECT_BY_ROOT"): 156,
    ("word", "IF"): 156
}
SQLSERVER_TEXTS = {195: "'%s' is not a recognized built-in function name", 156: "incorrect syntax near the keyword '%s'",
                   102: "incorrect syntax", 1018: "incorrect syntax near '%s'"}
SQLSERVER_FULL_TEXT = ("CONTAINS", "FREETEXT")
SQLSERVER_ARITY = {
    "ABS": (1, 1, 174, 174), "ACOS": (1, 1, 174, 174), "APPLOCK_MODE": (2, 3, 189, 189),
    "APPLOCK_TEST": (3, 4, 189, 189), "APPROX_COUNT_DISTINCT": (1, 1, 174, 174),
    "APPROX_PERCENTILE_CONT": (1, 1, 174, 174), "APPROX_PERCENTILE_DISC": (1, 1, 174, 174),
    "APP_NAME": (0, 0, None, 174), "ASCII": (1, 1, 174, 174), "ASIN": (1, 1, 174, 174),
    "ASSEMBLYPROPERTY": (2, 2, 174, 174), "ASYMKEYPROPERTY": (2, 2, 174, 174), "ASYMKEY_ID": (1, 1, 174, 174),
    "ATAN": (1, 1, 174, 174), "ATN2": (2, 2, 174, 174), "AVG": (1, 1, 174, 174),
    "BINARY_CHECKSUM": (1, None, 1076, None), "BIT_COUNT": (1, 1, 174, 174), "CEILING": (1, 1, 174, 174),
    "CERTENCODED": (1, 1, 174, 174), "CERTPRIVATEKEY": (2, 3, 189, 189), "CERTPROPERTY": (2, 2, 174, 174),
    "CERT_ID": (1, 1, 174, 174), "CHAR": (1, 1, 174, 174), "CHARINDEX": (2, 3, 189, 189),
    "CHECKSUM": (1, None, 1076, None), "CHECKSUM_AGG": (1, 1, 174, 174), "CHOOSE": (2, None, 1076, None),
    "COALESCE": (2, None, 102, None), "COLLATIONPROPERTY": (2, 2, 174, 174), "COLUMNPROPERTY": (3, 3, 174, 174),
    "COLUMNS_UPDATED": (0, 0, None, 174), "COL_LENGTH": (2, 2, 174, 174), "COL_NAME": (2, 2, 174, 174),
    "COMPRESS": (1, 1, 174, 174), "CONCAT": (2, 254, 189, None), "CONCAT_WS": (3, 254, 189, None),
    "CONNECTIONPROPERTY": (1, 1, 174, 174), "CONTEXT_INFO": (0, 0, None, 174), "CONVERT": (2, 3, 102, 102),
    "COS": (1, 1, 174, 174), "COT": (1, 1, 174, 174), "COUNT": (1, 1, 174, 174), "COUNT_BIG": (1, 1, 174, 174),
    "CRYPT_GEN_RANDOM": (1, 2, 189, 189), "CUME_DIST": (0, 0, None, 4114), "CURRENT_REQUEST_ID": (0, 0, None, 174),
    "CURRENT_TIMEZONE": (0, 0, None, 174), "CURRENT_TIMEZONE_ID": (0, 0, None, 174),
    "CURRENT_TRANSACTION_ID": (0, 0, None, 174), "CURSOR_STATUS": (2, 2, 174, 174),
    "DATABASEPROPERTY": (2, 2, 174, 174), "DATABASEPROPERTYEX": (2, 2, 174, 174),
    "DATABASE_PRINCIPAL_ID": (0, 1, None, 189), "DATALENGTH": (1, 1, 174, 174), "DATEADD": (3, 3, 174, 174),
    "DATEDIFF": (3, 3, 174, 174), "DATEDIFF_BIG": (3, 3, 174, 174), "DATEFROMPARTS": (3, 3, 174, 174),
    "DATENAME": (2, 2, 174, 174), "DATEPART": (2, 2, 174, 174), "DATETIME2FROMPARTS": (8, 8, 174, 174),
    "DATETIMEFROMPARTS": (7, 7, 174, None), "DATETIMEOFFSETFROMPARTS": (10, 10, 174, 174),
    "DATETRUNC": (2, 2, 174, 174), "DATE_BUCKET": (3, 4, 189, 189), "DAY": (1, 1, 174, 174),
    "DB_ID": (0, 1, None, 189), "DB_NAME": (0, 1, None, 189), "DECOMPRESS": (1, 1, 174, 174),
    "DECRYPTBYASYMKEY": (2, 3, 189, 189), "DECRYPTBYCERT": (2, 3, 189, 189), "DECRYPTBYKEY": (1, 3, 189, 189),
    "DECRYPTBYKEYAUTOASYMKEY": (3, 5, 189, 189), "DECRYPTBYKEYAUTOCERT": (3, 5, 189, 189),
    "DECRYPTBYPASSPHRASE": (2, 4, 189, 189), "DEGREES": (1, 1, 174, 174), "DENSE_RANK": (0, 0, None, 4114),
    "DIFFERENCE": (2, 2, 174, 174), "EDGE_ID_FROM_PARTS": (2, 2, 174, 174), "ENCRYPTBYASYMKEY": (2, 2, 174, 174),
    "ENCRYPTBYCERT": (2, 2, 174, 174), "ENCRYPTBYKEY": (2, 4, 189, 189), "ENCRYPTBYPASSPHRASE": (2, 4, 189, 189),
    "EOMONTH": (1, 2, 189, 189), "ERROR_LINE": (0, 0, None, 174), "ERROR_MESSAGE": (0, 0, None, 174),
    "ERROR_NUMBER": (0, 0, None, 174), "ERROR_PROCEDURE": (0, 0, None, 174), "ERROR_SEVERITY": (0, 0, None, 174),
    "ERROR_STATE": (0, 0, None, 174), "EVENTDATA": (0, 0, None, 174), "EXP": (1, 1, 174, 174),
    "FILEGROUPPROPERTY": (2, 2, 174, 174), "FILEGROUP_ID": (1, 1, 174, 174), "FILEGROUP_NAME": (1, 1, 174, 174),
    "FILEPROPERTY": (2, 2, 174, 174), "FILEPROPERTYEX": (2, 2, 174, 174), "FILETABLEROOTPATH": (1, 2, 5592, 189),
    "FILE_ID": (1, 1, 174, 174), "FILE_IDEX": (1, 1, 174, 174), "FILE_NAME": (1, 1, 174, 174),
    "FIRST_VALUE": (1, 1, 174, 174), "FLOOR": (1, 1, 174, 174), "FORMAT": (2, 3, 189, 189),
    "FORMATMESSAGE": (1, 21, 189, None), "FULLTEXTCATALOGPROPERTY": (2, 2, 174, 174),
    "FULLTEXTSERVICEPROPERTY": (1, 1, 174, 174), "GETANSINULL": (0, 1, None, 189), "GETDATE": (0, 0, None, 174),
    "GETPATHLOCATOR": (1, 1, 174, 174), "GETUTCDATE": (0, 0, None, 174), "GET_BIT": (2, 2, 174, 174),
    "GET_FILESTREAM_TRANSACTION_CONTEXT": (0, 0, 174, 174), "GET_TRANSMISSION_STATUS": (1, 1, 174, 174),
    "GRAPH_ID_FROM_EDGE_ID": (1, 1, 174, 174), "GRAPH_ID_FROM_NODE_ID": (1, 1, 174, 174),
    "GREATEST": (1, 254, 189, None), "GROUPING": (1, 1, 174, 174), "GROUPING_ID": (0, None, None, None),
    "HASHBYTES": (2, 2, 174, 174), "HAS_DBACCESS": (1, 1, 174, 174), "HAS_PERMS_BY_NAME": (3, 5, 189, 189),
    "HOST_ID": (0, 0, None, 174), "HOST_NAME": (0, 0, None, 174), "IDENT_CURRENT": (1, 1, 174, 174),
    "IDENT_INCR": (1, 1, 174, 174), "IDENT_SEED": (1, 1, 174, 174), "IIF": (3, 3, 102, 102),
    "INDEXKEY_PROPERTY": (4, 4, 174, 174), "INDEXPROPERTY": (3, 3, 174, 174), "INDEX_COL": (3, 3, 174, 174),
    "ISDATE": (1, 1, 174, 174), "ISJSON": (1, 2, 189, 189), "ISNULL": (2, 2, 174, 174), "ISNUMERIC": (1, 1, 174, 174),
    "IS_MEMBER": (1, 1, 174, 174), "IS_OBJECTSIGNED": (4, 4, 174, 174), "IS_ROLEMEMBER": (1, 2, 189, 189),
    "IS_SRVROLEMEMBER": (1, 2, 189, 189), "JSON_ARRAY": (0, None, None, None), "JSON_MODIFY": (3, 3, 174, 174),
    "JSON_PATH_EXISTS": (2, 2, 174, 174), "JSON_QUERY": (1, 2, 189, 189), "JSON_VALUE": (2, 2, 174, 174),
    "KEY_GUID": (1, 1, 174, 174), "KEY_ID": (1, 1, 174, 174), "KEY_NAME": (1, 1, 174, 174),
    "LAG": (1, 3, 10755, 10755), "LAST_VALUE": (1, 1, 174, 174), "LEAD": (1, 3, 10755, 10755),
    "LEAST": (1, 254, 189, None), "LEFT": (2, 2, 174, 174), "LEFT_SHIFT": (2, 2, 174, 174), "LEN": (1, 1, 174, 174),
    "LOG": (1, 2, 189, 189), "LOG10": (1, 1, 174, 174), "LOGINPROPERTY": (2, 2, 174, 174), "LOWER": (1, 1, 174, 174),
    "LTRIM": (1, 2, 189, 189), "MAX": (1, 1, 174, 174), "MIN": (1, 1, 174, 174),
    "MIN_ACTIVE_ROWVERSION": (0, 0, None, 174), "MONTH": (1, 1, 174, 174), "NCHAR": (1, 1, 174, 174),
    "NEWID": (0, 0, None, 174), "NEWSEQUENTIALID": (0, 0, 174, 174), "NODE_ID_FROM_PARTS": (2, 2, 174, 174),
    "NTILE": (1, 1, 4114, 4114), "NULLIF": (2, 2, 102, 102), "OBJECTPROPERTY": (2, 2, 174, 174),
    "OBJECTPROPERTYEX": (2, 2, 174, 174), "OBJECT_DEFINITION": (1, 2, 189, 174), "OBJECT_ID": (1, 2, 189, 189),
    "OBJECT_ID_FROM_EDGE_ID": (1, 1, 174, 174), "OBJECT_ID_FROM_NODE_ID": (1, 1, 174, 174),
    "OBJECT_NAME": (1, 2, 189, 189), "OBJECT_SCHEMA_NAME": (1, 2, 189, 189), "ORIGINAL_DB_NAME": (0, 0, None, 174),
    "ORIGINAL_LOGIN": (0, 0, None, 174), "PARSENAME": (2, 2, 174, 174), "PATINDEX": (2, 2, 174, 174),
    "PERCENTILE_CONT": (1, 1, 174, 174), "PERCENTILE_DISC": (1, 1, 174, 174), "PERCENT_RANK": (0, 0, None, 4114),
    "PERMISSIONS": (0, 2, None, 189), "PI": (0, 0, None, 174), "POWER": (2, 2, 174, 174),
    "PUBLISHINGSERVERNAME": (0, 0, None, 174), "PWDCOMPARE": (2, 3, 189, 189), "PWDENCRYPT": (1, 1, 174, 174),
    "QUOTENAME": (1, 2, 189, 189), "RADIANS": (1, 1, 174, 174), "RAND": (0, 1, None, 189), "RANK": (0, 0, None, 4114),
    "REPLACE": (3, 3, 174, 174), "REPLICATE": (2, 2, 174, 174), "REVERSE": (1, 1, 174, 174), "RIGHT": (2, 2, 174, 174),
    "RIGHT_SHIFT": (2, 2, 174, 174), "ROUND": (2, 3, 189, 189), "ROWCOUNT_BIG": (0, 0, None, 174),
    "ROW_NUMBER": (0, 0, None, 4114), "RTRIM": (1, 2, 189, 189), "SCHEMA_ID": (0, 1, None, 189),
    "SCHEMA_NAME": (0, 1, None, 189), "SCOPE_IDENTITY": (0, 0, None, 174), "SERVERPROPERTY": (1, 1, 174, 174),
    "SESSIONPROPERTY": (1, 1, 174, 174), "SESSION_CONTEXT": (1, 1, 174, 174), "SET_BIT": (2, 3, 189, 189),
    "SIGN": (1, 1, 174, 174), "SIGNBYASYMKEY": (2, 3, 189, 189), "SIGNBYCERT": (2, 3, 189, 189),
    "SIN": (1, 1, 174, 174), "SMALLDATETIMEFROMPARTS": (5, 5, 174, 174), "SOUNDEX": (1, 1, 174, 174),
    "SPACE": (1, 1, 174, 174), "SQL_VARIANT_PROPERTY": (2, 2, 174, 174), "SQRT": (1, 1, 174, 174),
    "SQUARE": (1, 1, 174, 174), "STATS_DATE": (2, 2, 174, 174), "STDEV": (1, 1, 174, 174), "STDEVP": (1, 1, 174, 174),
    "STR": (1, 3, 189, 189), "STRING_AGG": (2, 2, 174, 174), "STRING_ESCAPE": (2, 2, 174, 174),
    "STUFF": (4, 4, 174, 174), "SUBSTRING": (3, 3, 174, 174), "SUM": (1, 1, 174, 174), "SUSER_ID": (0, 1, None, 189),
    "SUSER_NAME": (0, 1, None, 189), "SUSER_SID": (0, 2, None, 189), "SUSER_SNAME": (0, 1, None, 189),
    "SWITCHOFFSET": (2, 2, 174, 174), "SYMKEYPROPERTY": (2, 2, 174, 174), "SYSDATETIME": (0, 0, None, 174),
    "SYSDATETIMEOFFSET": (0, 0, None, 174), "SYSUTCDATETIME": (0, 0, None, 174), "TAN": (1, 1, 174, 174),
    "TERTIARY_WEIGHTS": (1, 1, 174, 174), "TEXTPTR": (1, 1, 174, 174), "TEXTVALID": (2, 2, 174, 174),
    "TIMEFROMPARTS": (5, 5, 174, 174), "TODATETIMEOFFSET": (2, 2, 174, 174), "TRANSLATE": (3, 3, 174, 174),
    "TRIGGER_NESTLEVEL": (0, 3, None, 189), "TRIM": (1, 1, 189, 174), "TRY_CONVERT": (2, 3, 102, 102),
    "TYPEPROPERTY": (2, 2, 174, 174), "TYPE_ID": (1, 1, 174, 174), "TYPE_NAME": (1, 1, 174, 174),
    "UNICODE": (1, 1, 174, 174), "UPPER": (1, 1, 174, 174), "USER_ID": (0, 1, None, 189),
    "USER_NAME": (0, 1, None, 189), "VAR": (1, 1, 174, 174), "VARP": (1, 1, 174, 174),
    "VERIFYSIGNEDBYASYMKEY": (3, 3, 174, 174), "VERIFYSIGNEDBYCERT": (3, 3, 174, 174), "XACT_STATE": (0, 0, None, 174),
    "YEAR": (1, 1, 174, 174)
}
SQLSERVER_ODBC_EQUAL = frozenset({
    "ABS", "ACOS", "ASCII", "ASIN", "ATAN", "ATAN2", "CEILING", "DEGREES", "EXP", "FLOOR", "IFNULL", "LCASE", "LEFT",
    "LENGTH", "LOCATE", "LOG", "LOG10", "MOD", "MONTH", "PI", "POWER", "RADIANS", "REPEAT", "REPLACE", "RIGHT", "ROUND",
    "SIGN", "SIN", "SOUNDEX", "SQRT", "TAN", "UCASE", "YEAR"
})
PREPASS_FUNCTIONS = frozenset({"TSQLX_FORMAT", "TSQL_XML_VALUE"})
MONEY_SIGNS = "\u00a2\u00a3\u00a4\u00a5\u09f2\u09f3\u0e3f\u17db%s\ufdfc\ufe69\uff04\uffe0\uffe1\uffe5\uffe6" % "".join(
    map(chr, range(0x20A0, 0x20B2)))
MONEY_START = re.compile(r"\$(?![^\W\d])|[%s]" % MONEY_SIGNS)
MONEY_DIGITS = re.compile("[$%s][0-9]*" % MONEY_SIGNS)
MONEY_SIGN_AFTER = frozenset({
    TokenType.L_PAREN, TokenType.COMMA, TokenType.EQ, TokenType.NEQ, TokenType.LT, TokenType.GT, TokenType.LTE,
    TokenType.GTE, TokenType.PLUS, TokenType.DASH, TokenType.STAR, TokenType.SLASH, TokenType.MOD, TokenType.AMP,
    TokenType.PIPE, TokenType.CARET, TokenType.TILDE, TokenType.SELECT, TokenType.DISTINCT, TokenType.ALL,
    TokenType.CASE, TokenType.WHEN, TokenType.THEN, TokenType.ELSE, TokenType.AND, TokenType.OR, TokenType.NOT,
    TokenType.BETWEEN, TokenType.DEFAULT})
TYPE_WORD = re.compile(r"\w+")
WRITTEN = "tsql_written"
WRITTEN_ARGS = "tsql_written_args"
QUERY_START = "tsql_query_start"
ODBC_LITERAL = "tsql_odbc_literal"
WINDOW_WRAPPERS = (exp.WithinGroup, exp.Filter, exp.IgnoreNulls, exp.RespectNulls)
CALL_WRAPPERS = (exp.Window,) + WINDOW_WRAPPERS


def money_start(tokens, i):
    tok = tokens[i]
    return tok.token_type == TokenType.VAR and MONEY_START.match(tok.text) is not None and not (
        i and tokens[i - 1].token_type == TokenType.PARAMETER and tokens[i - 1].end + 1 == tok.start)


def _joined(tokens, i, kind):
    return i < len(tokens) and tokens[i].token_type == kind and tokens[i].start == tokens[i - 1].end + 1


def money_end(tokens, i, text):
    digits = len(tokens[i].text) > 1
    if not MONEY_DIGITS.fullmatch(tokens[i].text):
        return None
    if not digits and (not i or tokens[i - 1].token_type not in MONEY_SIGN_AFTER):
        return None
    if not digits and i + 1 < len(tokens) and tokens[i + 1].token_type in (TokenType.DASH, TokenType.PLUS):
        if text[tokens[i].end + 1:tokens[i + 1].start].strip(" \t"):
            return None
        if _joined(tokens, i + 2, TokenType.NUMBER) and re.fullmatch(r"[0-9]+(\.[0-9]*)?", tokens[i + 2].text):
            return i + 2
        return i + 3 if _joined(tokens, i + 2, TokenType.DOT) and _joined(tokens, i + 3, TokenType.NUMBER) \
            and re.fullmatch("[0-9]+", tokens[i + 3].text) else None
    if not digits and (i + 1 == len(tokens) or tokens[i + 1].start > tokens[i].end + 1
                       or tokens[i + 1].token_type in (TokenType.R_PAREN, TokenType.COMMA, TokenType.SEMICOLON)):
        return i
    if not _joined(tokens, i + 1, TokenType.DOT):
        return i if digits else None
    if _joined(tokens, i + 2, TokenType.NUMBER):
        return i + 2 if re.fullmatch("[0-9]+", tokens[i + 2].text) else None
    return i + 1 if digits else None


def matching_paren(tokens, at):
    """Index of the R_PAREN that closes the L_PAREN at ``at``, or -1."""
    depth = 0
    for i in range(at, len(tokens)):
        if tokens[i].token_type == TokenType.L_PAREN:
            depth += 1
        elif tokens[i].token_type == TokenType.R_PAREN:
            depth -= 1
            if depth == 0:
                return i
    return -1


def clause_end(tokens, at, stops):
    depth = 0
    for i in range(at, len(tokens)):
        kind = tokens[i].token_type
        if kind == TokenType.L_PAREN:
            depth += 1
        elif kind == TokenType.R_PAREN:
            depth -= 1
        elif depth == 0 and kind in stops:
            return i
    return len(tokens)


def _written_kind(parser, optional_parens):
    """The name space of the name at the parser position when the user wrote it as an unqualified function: "call"
    (a name before "("), "quoted" (a delimited name before "("), "odbc" (inside ``{fn ..}``), "niladic" (a niladic
    function keyword), "word" (a no-paren function parser), or None (after a dot or ``::``, a subquery predicate
    EXISTS / ANY / ALL / SOME, not a function)."""
    current, previous, following = parser._curr, parser._prev, parser._next
    if current is None:
        return None
    if previous is not None and previous.token_type in (TokenType.DOT, TokenType.DCOLON):
        return None
    upper = current.text.upper()
    if optional_parens and upper in parser.NO_PAREN_FUNCTION_PARSERS \
            and current.token_type not in parser.INVALID_FUNC_NAME_TOKENS:
        return "word"
    if following is None or following.token_type != TokenType.L_PAREN:
        return "niladic" if optional_parens and current.token_type in parser.NO_PAREN_FUNCTIONS else None
    if current.token_type in parser.SUBQUERY_PREDICATES:
        return None
    if previous is not None and previous.text.upper() == "FN" and parser._index >= 2 \
            and parser._tokens[parser._index - 2].token_type == TokenType.L_BRACE:
        return "odbc"
    return "quoted" if current.token_type == TokenType.IDENTIFIER else "call"


def _written_arguments(parser):
    """(count, words) of the call whose name is at the parser position: the number of its top-level arguments (0 for
    ``NAME()``; CAST(x AS t) and TRIM('a' FROM x) have one) and the set of the words FROM and FOR at its top level
    (the ANSI form SUBSTRING(x FROM 2 FOR 3), which SQL Server rejects with Msg 156)."""
    depth, commas, filled, words = 0, 0, False, set()
    for token in parser._tokens[parser._index + 1:]:
        kind = token.token_type
        if kind == TokenType.L_PAREN:
            depth += 1
            filled = filled or depth > 1
            continue
        if kind == TokenType.R_PAREN:
            depth -= 1
            if depth <= 0:
                break
            continue
        filled = True
        if depth == 1 and kind == TokenType.COMMA:
            commas += 1
        elif depth == 1 and kind in (TokenType.FROM, TokenType.FOR):
            words.add(token.text.upper())
    return (commas + 1 if filled else 0), frozenset(words)


def written_arguments(node, space, name):
    """(count, words) of ``_written_arguments`` that the parser kept for the written name ``name`` of ``node``, or
    None."""
    return (node.meta.get(WRITTEN_ARGS) or {}).get((space, name)) if node is not None and node.meta else None


def arity_refusal(name, counted):
    """The refusal text of a written call of the built-in ``name`` whose argument count ``counted`` (``written_
    arguments``) SQL Server rejects, else None.
    SUBSTRING(x FROM 2 FOR 3) is the ANSI form: Msg 156."""
    if counted is None:
        return None
    count, words = counted
    if name == "SUBSTRING" and words:
        return ("SQL Server has no ANSI form SUBSTRING(x FROM start FOR length): it raises Msg 156 there (incorrect "
                "syntax near the keyword '%s'); write SUBSTRING(x, start, length)" % sorted(words)[-1])
    arity = SQLSERVER_ARITY.get(name)
    if arity is None:
        return None
    low, high, below, above = arity
    if low <= count and (high is None or count <= high):
        return None
    number = below if count < low else above
    takes = ("%d" % low if low == high else "%d to %d" % (low, high) if high is not None else "at least %d" % low)
    return ("SQL Server takes %s argument(s) for %s and raises Msg %s for a call with %d (the argument count)" % (
        takes, name, number or 174, count))


def odbc_refusal(name):
    """The refusal text of an ODBC escape ``{fn NAME(..)}`` that SQL Server has but whose translation no engine test
    shows equal."""
    return ("the ODBC escape {fn %s(..)} has no translation that the engines show equal (SQL Server gives its own "
            "ODBC result, for example {fn CONCAT(NULL, 'b')} is NULL); write the T-SQL function" % name)


def written_names(node):
    """[(name space, name)] that the user wrote for the function node ``node`` (``WRITTEN``), empty when none."""
    return list(node.meta.get(WRITTEN) or ()) if node is not None and node.meta else []


SQLSERVER_SIGNS = {exp.EQ: "=", exp.NEQ: "<>", exp.GT: ">", exp.GTE: ">=", exp.LT: "<", exp.LTE: "<=", exp.Add: "+",
                   exp.Sub: "-", exp.Mul: "*", exp.Div: "/", exp.Mod: "%", exp.BitwiseAnd: "&", exp.BitwiseOr: "|",
                   exp.BitwiseXor: "^"}
SQLSERVER_FORMS = {exp.Between: "BETWEEN", exp.Case: "CASE", exp.Except: "EXCEPT", exp.If: "IIF", exp.In: "IN",
                   exp.Intersect: "INTERSECT", exp.Like: "LIKE", exp.NullSafeEQ: "IS NOT DISTINCT FROM",
                   exp.NullSafeNEQ: "IS DISTINCT FROM", exp.Select: "SELECT", exp.Union: "UNION",
                   exp.Values: "VALUES"}


def source_name(node):
    written = written_names(node)
    if written:
        return written[0][1]
    if type(node) in SQLSERVER_SIGNS:
        return "the operator " + SQLSERVER_SIGNS[type(node)]
    if type(node) in SQLSERVER_FORMS:
        merged = isinstance(node, exp.SetOperation) and not node.args.get("distinct")
        return SQLSERVER_FORMS[type(node)] + (" ALL" if merged else "")
    if isinstance(node, exp.Anonymous):
        return (node.meta.get("tsql") or node.name or "").upper()
    if isinstance(node, exp.Func):
        return node.sql_name()
    try:
        text = " ".join(node.sql(dialect="tsql").split())
    except ValueError:
        text = ""
    return (text.split("(")[0].strip() or text or node.key.upper())[:60]


def sqlserver_has(space, name):
    """True when SQL Server has the written function ``name`` in the name space ``space`` (``_written_kind``)."""
    if space == "call":
        return name in SQLSERVER_FUNCTIONS
    if space == "odbc":
        return name in SQLSERVER_ODBC_FUNCTIONS
    if space == "niladic":
        return name in SQLSERVER_NILADIC
    if space == "word":
        return name in SQLSERVER_WORDS
    return False


def sqlserver_refusal(space, name):
    """The refusal text of a written function ``name`` that SQL Server does not have (``sqlserver_has`` is False),
    with the error that SQL Server raises for it (measured: ``SQLSERVER_ERRORS``, else Msg 195)."""
    if space == "quoted":
        return ("SQL Server reads the delimited name [%s] before ( as a column, not as a function: the call raises Msg "
                "102 there (incorrect syntax); write the function name without delimiters" % name)
    if name in SQLSERVER_FULL_TEXT:
        return ("%s is the full-text predicate of SQL Server (Msg 7601 on a table without a full-text index): the "
                "targets have no full-text search with its rules" % name)
    number = SQLSERVER_ERRORS.get((space, name), 195)
    text = SQLSERVER_TEXTS.get(number, "an error")
    text = text % name if "%s" in text else text
    what = {"call": "built-in function %s" % name, "odbc": "ODBC function {fn %s(..)}" % name,
            "niladic": "niladic function %s" % name, "word": "expression %s" % name}[space]
    hint = ""
    if space == "call" and name in SQLSERVER_NILADIC:
        hint = "; write %s without parentheses" % name
    elif space == "call" and number == 195:
        hint = "; write the T-SQL function (a user function needs its schema, for example dbo.%s)" % name
    return "SQL Server has no %s: it raises Msg %d there (%s)%s" % (what, number, text, hint)


# SQL Server operator precedence, level 3: binary + and -, & ^ | and the shifts << >> of SQL Server 2022 have one
# level and group left to right (``12 & 7 + 2`` is 6, ``1 << 2 + 1`` is 5). The SQLGlot parser binds + - tighter
# (``12 & (7 + 2)``), and the targets bind + - tighter too, so the TsqlX parser reads the whole level in one loop and
# writes the SQL Server grouping out as parentheses: a + or - whose left operand is a bitwise or shift node gets that
# operand in an exp.Paren, the tree of ``(12 & 7) + 2``. Every rule then sees the tree of the explicit text, in
# every context.
LEVEL3_BITWISE = (exp.BitwiseAnd, exp.BitwiseOr, exp.BitwiseXor, exp.BitwiseLeftShift, exp.BitwiseRightShift)
FOREIGN_OPERATORS = {
    "==": "write =", "<=>": "write IS NOT DISTINCT FROM", "||": "write + or CONCAT", "&&": "write AND",
    "??": "write ISNULL or COALESCE", ":=": "write =", "=>": "write =", "->": "write JSON_QUERY",
    "->>": "write JSON_VALUE", "#>": "write JSON_QUERY", "#>>": "write JSON_VALUE", "~~": "write LIKE",
    "~~~": "write LIKE", "~~*": "write LIKE", "~*": "write LIKE", "<->": "write the arithmetic",
    "<<->>": "write the arithmetic", "-|-": "write the comparisons", "&<": "write the comparisons",
    "&>": "write the comparisons", "|>": "write a derived table", "?::": "write TRY_CAST"}
FOREIGN_WORDS = {
    "LIMIT": "write SELECT TOP (n), or ORDER BY .. OFFSET n ROWS FETCH NEXT n ROWS ONLY", "ILIKE": "write LIKE",
    "RLIKE": "write LIKE or PATINDEX", "REGEXP": "write LIKE or PATINDEX", "GLOB": "write LIKE",
    "SIMILAR TO": "write LIKE", "OVERLAPS": "write the comparisons", "ISNULL": "write IS NULL",
    "NOTNULL": "write IS NOT NULL", "DIV": "write / between two integers", "XOR": "write ^",
    "NATURAL": "write JOIN .. ON", "SEMI": "write WHERE EXISTS (..)", "ANTI": "write WHERE NOT EXISTS (..)",
    "ASOF": "write OUTER APPLY (SELECT TOP (1) ..)", "STRAIGHT_JOIN": "write INNER JOIN",
    "FILTER": "write the aggregate of CASE WHEN .. THEN .. END", "QUALIFY": "write a derived table and WHERE",
    "RETURNING": "write OUTPUT inserted.<column> or deleted.<column>", "RECURSIVE": "write WITH <name> AS",
    "OVERWRITE": "write DELETE and INSERT", "LATERAL": "write CROSS APPLY or OUTER APPLY",
    "INTERVAL": "write DATEADD"}
NOT_NULL = "SQL Server has no operator NOT NULL: write IS NOT NULL"
IN_LIST = "IN needs a list of values or a subquery in parentheses"
BETWEEN_AND = "BETWEEN needs two values with AND between them"
COLON_CAST = "SQL Server has no :: cast: write CAST .. AS <type>"
NULLS_ORDER = "SQL Server has no NULLS FIRST and no NULLS LAST: order by a CASE WHEN .. IS NULL first"
ORDERED_ARGUMENT = "a function takes no ORDER BY in its arguments: write WITHIN GROUP (ORDER BY ..)"
OFFSET_ROWS = "OFFSET needs the word ROWS"
USING_LIST = "SQL Server has no JOIN .. USING: write ON"
IF_NOT_EXISTS = "SQL Server has no IF NOT EXISTS in this statement: write the statement without it"
OR_REPLACE = "SQL Server has no OR REPLACE: write CREATE OR ALTER"
MISSING_ITEM = ("R49", "a value is missing next to the comma")
REFUSED_PAIRS = {
    (TokenType.DISTINCT, TokenType.ON): (
        "R49", "SQL Server has no DISTINCT ON: write ROW_NUMBER() OVER (PARTITION BY .. ORDER BY ..) = 1"),
    (TokenType.UNION, TokenType.DISTINCT): ("R49", "SQL Server has no UNION DISTINCT: write UNION"),
    (TokenType.EXCEPT, TokenType.DISTINCT): ("R49", "SQL Server has no EXCEPT DISTINCT: write EXCEPT"),
    (TokenType.INTERSECT, TokenType.DISTINCT): ("R49", "SQL Server has no INTERSECT DISTINCT: write INTERSECT"),
    (TokenType.EXCEPT, TokenType.ALL): ("R49", "SQL Server has no EXCEPT ALL: EXCEPT removes the equal rows"),
    (TokenType.INTERSECT, TokenType.ALL): ("R49", "SQL Server has no INTERSECT ALL: INTERSECT removes the equal rows"),
    (TokenType.L_PAREN, TokenType.FROM): ("R49", "a query starts with SELECT"),
    (TokenType.SELECT, TokenType.COMMA): MISSING_ITEM,
    (TokenType.L_PAREN, TokenType.COMMA): MISSING_ITEM,
    **{(TokenType.COMMA, kind): MISSING_ITEM
       for kind in (TokenType.COMMA, TokenType.FROM, TokenType.WHERE, TokenType.GROUP_BY, TokenType.HAVING,
                    TokenType.ORDER_BY, TokenType.SEMICOLON, TokenType.R_PAREN, None)}}
FOREIGN_ARGS = {
    exp.Star: (("except_", "* EXCEPT (..): list the columns"), ("replace", "* REPLACE (..): list the columns"),
               ("rename", "* RENAME (..): list the columns"), ("ilike", "* ILIKE ..: list the columns")),
    exp.Select: (("kind", "SELECT AS VALUE and no SELECT AS STRUCT"),
                 ("connect", "CONNECT BY: write a recursive WITH")),
    exp.Cast: (("format", "CAST .. FORMAT: write CONVERT with a style"),),
    exp.TryCast: (("format", "TRY_CAST .. FORMAT: write TRY_CONVERT with a style"),),
    exp.Insert: (("alternative", "INSERT OR ..: write MERGE"), ("by_name", "INSERT .. BY NAME: list the columns")),
    exp.Update: (("order", "UPDATE .. ORDER BY"),),
    exp.Delete: (("using", "DELETE .. USING: write DELETE <alias> FROM <tables>"),
                 ("order", "DELETE .. ORDER BY")),
    exp.Drop: (("cascade", "DROP .. CASCADE"), ("restrict", "DROP .. RESTRICT"), ("purge", "DROP .. PURGE"),
               ("sync", "DROP .. SYNC"), ("force", "DROP .. FORCE")),
    exp.TruncateTable: (("option", "TRUNCATE TABLE .. CASCADE and no TRUNCATE TABLE .. RESTRICT"),
                        ("identity", "TRUNCATE TABLE .. RESTART IDENTITY: TRUNCATE TABLE does it")),
    exp.Alter: (("exists", "ALTER TABLE IF EXISTS"),),
    exp.WindowSpec: (("exclude", "EXCLUDE in a window frame"),),
    exp.Group: (("totals", "GROUP BY .. WITH TOTALS: write GROUP BY ROLLUP (..)"),)}
OPEN_JOINS = {(TokenType.CROSS, TokenType.JOIN), (TokenType.CROSS, TokenType.APPLY), (TokenType.OUTER, TokenType.APPLY)}
UNEXPECTED_ON = "this ON belongs to no JOIN (CROSS JOIN, CROSS APPLY and OUTER APPLY take none)"


def join_refusal(join):
    side, kind = join.side, join.kind
    if join.args.get("directed"):
        return "SQL Server has no DIRECTED JOIN: write JOIN"
    if kind == "CROSS":
        return "SQL Server has no %s CROSS JOIN: write CROSS JOIN" % side
    if kind == "OUTER" and not side:
        return "OUTER JOIN needs LEFT, RIGHT or FULL before it"
    if kind == "INNER" and side:
        return "SQL Server has no %s INNER JOIN: write %s JOIN or INNER JOIN" % (side, side)
    if join.args.get("on") is None:
        return "JOIN needs ON <condition>: only CROSS JOIN and the comma have none"
    return None


PLUS_SIGN = "tsql_plus"


def _parse_plus(parser):
    operand = parser._parse_unary()
    if isinstance(operand, exp.Expr):
        operand.meta[PLUS_SIGN] = True
    return operand


class TsqlX(TSQL):
    """T-SQL as the translator reads it."""

    class Tokenizer(TSQL.Tokenizer):
        KEYWORDS = {**{word: kind for word, kind in TSQL.Tokenizer.KEYWORDS.items()
                       if word not in FOREIGN_WORDS or kind in (TokenType.LATERAL, TokenType.INTERVAL)},
                    "!<": TokenType.GTE, "!>": TokenType.LTE}

    class Parser(TSQL.Parser):
        FUNCTIONS = {**TSQL.Parser.FUNCTIONS, **{name: _kept_builder(name) for name in KEPT_FUNCTIONS},
                     "SQUARE": _build_square, "JSON_VALUE": _build_json_value}
        FUNCTION_PARSERS = {
            **TSQL.Parser.FUNCTION_PARSERS,
            "DATENAME": _parse_datename,
            "PARSE": _parse_parse("PARSE"),
            "TRY_PARSE": _parse_parse("TRY_PARSE"),
        }
        UNARY_PARSERS = {**TSQL.Parser.UNARY_PARSERS, TokenType.PLUS: _parse_plus}
        # & ^ | are read by _parse_term with + and - (level 3); _parse_bitwise keeps the operators of other dialects
        LEVEL3 = {**TSQL.Parser.TERM, **TSQL.Parser.BITWISE}
        BITWISE = {}

        def _parse_function_call(self, functions=None, anonymous=False, optional_parens=True, any_token=False):
            space = _written_kind(self, optional_parens)
            name = self._curr.text.upper() if space else None
            counted = _written_arguments(self) if space in ("call", "odbc") else None
            node = super()._parse_function_call(functions=functions, anonymous=anonymous,
                                                optional_parens=optional_parens, any_token=any_token)
            if space and isinstance(node, exp.Expr):
                inner = node
                while isinstance(inner, CALL_WRAPPERS) and isinstance(inner.this, exp.Expr):
                    inner = inner.this
                inner.meta[WRITTEN] = tuple(inner.meta.get(WRITTEN) or ()) + ((space, name),)
                if counted is not None:
                    inner.meta[WRITTEN_ARGS] = {**(inner.meta.get(WRITTEN_ARGS) or {}), (space, name): counted}
            return node

        def _parse_types(self, check_func=False, schema=False, allow_identifiers=True, with_collation=False):
            name = self._curr
            if allow_identifiers and name.token_type == TokenType.IDENTIFIER and not TYPE_WORD.fullmatch(name.text):
                self.raise_error("the delimited type name is not one word", name)
                return exp.DataType(this=exp.DType.UNKNOWN)
            found = super()._parse_types(check_func=check_func, schema=schema, allow_identifiers=allow_identifiers,
                                         with_collation=with_collation)
            if isinstance(found, exp.DataType) and found.this == exp.DType.TEXT and name.text.upper() == "NTEXT":
                found.meta["tsql_national"] = True
            return found

        def _parse_primary(self):
            if self._curr.token_type != TokenType.STRING:
                return super()._parse_primary()
            self._advance()
            return self.PRIMARY_PARSERS[TokenType.STRING](self, self._prev)

        def _parse_string_as_identifier(self):
            if self._curr.token_type != TokenType.NATIONAL_STRING:
                return super()._parse_string_as_identifier()
            self._advance()
            name = exp.to_identifier(self._prev.text, quoted=True)
            name.update_positions(self._prev)
            return name

        def _parse_type(self, parse_interval=True, fallback_to_identifier=False):
            if fallback_to_identifier:
                return super()._parse_type(parse_interval, fallback_to_identifier)
            atom = self._parse_atom()
            return self._parse_column() if atom is None else atom

        def _parse_declare(self):
            if self._curr.token_type != TokenType.PARAMETER:
                return super()._parse_declare()
            return self.expression(exp.Declare(expressions=self._parse_csv(self._parse_declareitem)))

        def _parse_range(self, this=None):
            this = super()._parse_range(this)
            if self._prev.token_type == TokenType.NULL and self._index > 2 \
                    and self._tokens[self._index - 2].token_type == TokenType.NOT \
                    and self._tokens[self._index - 3].token_type != TokenType.IS:
                self.raise_error(NOT_NULL, self._tokens[self._index - 2])
            return this

        def _parse_in(self, this, alias=False):
            if self._curr.token_type != TokenType.L_PAREN or self._next.token_type == TokenType.R_PAREN:
                self.raise_error(IN_LIST, self._prev)
            return super()._parse_in(this, alias=alias)

        def _parse_between(self, this):
            word = self._prev
            low = self._parse_bitwise()
            if not self._match(TokenType.AND):
                self.raise_error(BETWEEN_AND, word)
            return self.expression(exp.Between(this=this, low=low, high=self._parse_bitwise()))

        def _parse_dcolon(self):
            word = self._prev
            node = super()._parse_dcolon()
            if isinstance(node, exp.DataType) and node.this != exp.DType.USERDEFINED:
                self.raise_error(COLON_CAST, word)
            return node

        def _parse_ordered(self, parse_method=None):
            node = super()._parse_ordered(parse_method)
            if self._index > 1 and self._prev.text.upper() in ("FIRST", "LAST") \
                    and self._tokens[self._index - 2].text.upper() == "NULLS":
                self.raise_error(NULLS_ORDER, self._tokens[self._index - 2])
            return node

        def _parse_order(self, this=None, skip_order_token=False):
            if this is not None and self._curr.token_type == TokenType.ORDER_BY \
                    and self._prev.token_type != TokenType.L_PAREN:
                self.raise_error(ORDERED_ARGUMENT, self._curr)
            return super()._parse_order(this, skip_order_token)

        def _parse_offset(self, this=None):
            node = super()._parse_offset(this)
            if node is not this and self._prev.text.upper() not in ("ROW", "ROWS"):
                self.raise_error(OFFSET_ROWS)
            return node

        def _parse_join(self, skip_join_token=False, parse_bracket=False, alias_tokens=None):
            first, start = self._curr, self._index
            pair = (first.token_type, self._next.token_type)
            if pair in OPEN_JOINS:
                kind, comments = None, list(first.comments)
                if pair[1] == TokenType.JOIN:
                    kind, comments = "CROSS", self._next.comments + comments
                    self._advance(2)
                table = self._parse_table(parse_bracket=parse_bracket, alias_tokens=alias_tokens)
                return self.expression(exp.Join(this=table, kind=kind, pivots=self._parse_pivots()), comments=comments)
            join = super()._parse_join(skip_join_token=skip_join_token, parse_bracket=parse_bracket,
                                       alias_tokens=alias_tokens)
            if join is not None and first.token_type != TokenType.COMMA and not join.args.get("using"):
                refusal = join_refusal(join)
                if refusal is not None:
                    self.raise_error(refusal, next((tok for tok in self._tokens[start:start + 5]
                                                    if tok.token_type == TokenType.JOIN), first))
            return join

        def _parse_lateral(self):
            if self._curr.token_type == TokenType.LATERAL:
                self.raise_error("SQL Server has no LATERAL here: " + FOREIGN_WORDS["LATERAL"], self._curr)
            return super()._parse_lateral()

        def _parse_ddl_select(self):
            joined, first = self._prev.token_type == TokenType.ALIAS, self._curr
            query = super()._parse_ddl_select()
            if query is not None:
                query.meta[QUERY_START] = (joined, first.line, first.col)
            return query

        def _parse_odbc_datetime_literal(self):
            node = super()._parse_odbc_datetime_literal()
            node.meta[ODBC_LITERAL] = True
            return node

        def _parse_using_identifiers(self):
            self.raise_error(USING_LIST, self._prev)
            return super()._parse_using_identifiers()

        def _parse_exists(self, not_=False):
            word = self._curr
            found = super()._parse_exists(not_)
            if found and not_:
                self.raise_error(IF_NOT_EXISTS, word)
            return found

        def _parse_create(self):
            if self._curr.token_type == TokenType.OR and self._next.token_type == TokenType.REPLACE:
                self.raise_error(OR_REPLACE, self._next)
            return super()._parse_create()

        def _parse_term(self, parse_mod=True):
            this = self._parse_factor(parse_mod=parse_mod)
            while True:
                if self._match_set(self.LEVEL3):
                    klass = self.LEVEL3[self._prev.token_type]
                elif self._match_pair(TokenType.LT, TokenType.LT):
                    klass = exp.BitwiseLeftShift
                elif self._match_pair(TokenType.GT, TokenType.GT):
                    klass = exp.BitwiseRightShift
                else:
                    return this
                comments = self._prev_comments
                expression = self._parse_factor(parse_mod=parse_mod)
                if klass in (exp.Add, exp.Sub) and isinstance(this, LEVEL3_BITWISE):
                    this = exp.Paren(this=this)
                this = self.expression(klass(this=this, expression=expression), comments=comments)
                if isinstance(this, exp.Collate):
                    self._normalize_collate(this)


# -- generator hooks ---------------------------------------------------------------------------------------------

HOOKED_METHODS = ("lateral_sql", "set_operation", "merge_sql", "delete_sql", "datatype_sql")
METHOD_HOOKS = {"oracle": {}, "postgres": {}}


def install_transforms(target, mapping):
    """Add generator TRANSFORMS (expression class -> fn(generator, node) -> str) for one target."""
    generator = OracleX.Generator if target == "oracle" else PostgresX.Generator
    for cls, fn in (mapping or {}).items():
        generator.TRANSFORMS[cls] = fn


def install_methods(mapping):
    """Add method hooks: {(target, method name): fn(generator, node, base) -> str}."""
    for (target, name), fn in (mapping or {}).items():
        if target not in METHOD_HOOKS or name not in HOOKED_METHODS:
            raise ValueError("no generator hook %s for %s" % (name, target))
        METHOD_HOOKS[target][name] = fn


def _hooked(generator, target, name, node, base):
    hook = METHOD_HOOKS[target].get(name)
    if hook is None:
        return base(node)
    return hook(generator, node, base)


class OracleX(Oracle):
    """Oracle 19c as the translator writes it."""

    class Generator(Oracle.Generator):
        CTE_RECURSIVE_KEYWORD_REQUIRED = False
        SUPPORTS_SELECT_INTO = False
        VALUES_AS_TABLE = False
        TRANSFORMS = {**Oracle.Generator.TRANSFORMS}

        def select_sql(self, expression):
            if expression.args.get("into") is not None:
                self.unsupported("SELECT .. INTO")
            return super().select_sql(expression)

        def lateral_sql(self, expression):
            return _hooked(self, "oracle", "lateral_sql", expression, super().lateral_sql)

        def set_operation(self, expression):
            return _hooked(self, "oracle", "set_operation", expression, super().set_operation)

        def merge_sql(self, expression):
            return _hooked(self, "oracle", "merge_sql", expression, super().merge_sql)

        def delete_sql(self, expression):
            return _hooked(self, "oracle", "delete_sql", expression, super().delete_sql)

        def datatype_sql(self, expression):
            return _hooked(self, "oracle", "datatype_sql", expression, super().datatype_sql)


class PostgresX(Postgres):
    """PostgreSQL 16 as the translator writes it."""

    class Generator(Postgres.Generator):
        TRANSFORMS = {**Postgres.Generator.TRANSFORMS}

        def lateral_sql(self, expression):
            return _hooked(self, "postgres", "lateral_sql", expression, super().lateral_sql)

        def set_operation(self, expression):
            return _hooked(self, "postgres", "set_operation", expression, super().set_operation)

        def merge_sql(self, expression):
            return _hooked(self, "postgres", "merge_sql", expression, super().merge_sql)

        def delete_sql(self, expression):
            return _hooked(self, "postgres", "delete_sql", expression, super().delete_sql)

        def datatype_sql(self, expression):
            return _hooked(self, "postgres", "datatype_sql", expression, super().datatype_sql)


def target_dialect(target):
    return OracleX if target == "oracle" else PostgresX


# A Dialect subclass puts its name into the dialect registry of SQLGlot when it is made. The translator passes its
# classes, never their names: the names are taken out again, so a program that embeds it sees the registry of SQLGlot.
for _dialect in (TsqlX, OracleX, PostgresX):
    if type(_dialect)._classes.get(_dialect.__name__.lower()) is _dialect:
        del type(_dialect)._classes[_dialect.__name__.lower()]
del _dialect
