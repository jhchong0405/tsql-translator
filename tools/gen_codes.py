"""Write docs/codes.md (the codes, and the functions and forms that have no translation) and docs/rules.md (the rules).

usage: python tools/gen_codes.py [--check]

The texts come from ``tsql_translator.tsql_codes`` (REFUSALS, REFUSAL_VARIANTS, WARNINGS, WARNING_VARIANTS). The
example of a code is the shortest corpus case that expects it (``tests/tsql_corpus``), or an entry of ``EXTRA``. A
function of SQL Server is in the list of docs/codes.md when a call of it is refused and no corpus case translates it.
docs/rules.md holds the registered rules of ``tsql_translator.tsql_rules`` and ``CORE_RULES``.
``--check`` exits 1 when a file differs from the text that the generator writes (tests/test_codes_doc.py).
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tsql_translator import TARGETS, Refused, translate  # noqa: E402
from tsql_translator import tsql_codes, tsql_dialects, tsql_rules, tsql_structure  # noqa: E402

DOCS = ROOT / "docs"
CORPUS = ROOT / "tests" / "tsql_corpus"
CATEGORIES = ("select", "funcs", "dates", "query", "dml")
MAX_EXAMPLE = 160
# Examples for the codes that no corpus case expects: (target, mode, T-SQL, options).
EXTRA = {
    "R02": ("postgres", "read", "SELECT 1 AS a\nGO 2", {}),
    "R08": ("postgres", "read", "SET LANGUAGE French; SELECT 1 AS a", {}),
    "R13": ("oracle", "read", "SELECT id FROM docs", {}),
    "R17": ("postgres", "write", "WITH t AS (SELECT TOP 2 * FROM customers ORDER BY city) DELETE FROM t", {}),
    "R26": ("postgres", "read", "WITH r (n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 3 UNION ALL "
            "SELECT n + 2 FROM r WHERE n < 3) SELECT n FROM r", {}),
    "R27": ("postgres", "read", "SELECT 1 AS a WHERE 'x' LIKE 'x[]'", {}),
    "R29": ("oracle", "read", "SELECT c.customer_id FROM customers c CROSS APPLY (SELECT * FROM visits v "
            "WHERE v.id = c.customer_id) AS d(x)", {}),
    "R28": ("postgres", "read", "SELECT * FROM (SELECT city, customer_id FROM customers) s PIVOT (COUNT(customer_id), "
            "MAX(customer_id) FOR city IN ([A])) p", {}),
    "R30": ("postgres", "read", "SELECT customer_id FROM customers WHERE name = 'x' COLLATE Latin1_General_CI_AI", {}),
    "R33": ("postgres", "read", "SELECT OBJECT_ID(name) AS i FROM customers", {}),
    "R37": ("postgres", "read", "SELECT PATINDEX(name, 'abc') AS p FROM customers", {}),
    "R38": ("postgres", "read", "SELECT QUOTENAME(name, code) AS q FROM customers", {}),
    "R39": ("postgres", "read", "SELECT CONVERT(varchar(30), GETDATE(), 130) AS d", {}),
    "R40": ("postgres", "read", "SELECT TRY_PARSE('1,5' AS decimal(5,1) USING 'de-DE') AS v", {}),
    "R41": ("postgres", "read", "SELECT DATEADD(hour, 1, CAST('23:30' AS time)) AS t", {}),
    "R42": ("postgres", "read", "SELECT DATEPART(hour, COALESCE(CAST(NULL AS datetimeoffset(0)), "
            "CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0)))) AS h", {}),
    "R43": ("postgres", "read", "DECLARE @d datetime2 = '2024-01-01'; SELECT @d + 1 AS d", {}),
    "R44": ("oracle", "read", "SELECT id FROM sales.docs WHERE note = 'x'", {}),
    "R45": ("oracle", "read", "SELECT id FROM sales.docs WHERE shape IS NULL", {}),
    "R46": ("postgres", "write", "UPDATE product_template SET name = 'x' WHERE id = 1", {}),
    "R51": ("postgres", "read", "SELECT ((((...1...)))) AS v", {}),
    "W02": ("postgres", "read", "SELECT name FROM customers WHERE name = 'x'", {"text_rules": False}),
    "W12": ("postgres", "read", "SELECT standard_price FROM product_product WHERE id = 1", {"profile": "odoo"}),
    "W13": ("postgres", "read", "SELECT name FROM product_template WHERE id = 1", {"profile": "odoo"}),
    "W17": ("oracle", "read", "SELECT id FROM sales.docs ORDER BY body", {}),
    "W31": ("postgres", "write", "WITH t AS (SELECT city, ROW_NUMBER() OVER (ORDER BY city) AS n FROM customers) "
            "DELETE FROM t WHERE n > 1", {}),
    "W32": ("oracle", "write", "ALTER TABLE t_alt ADD a int NULL UNIQUE", {}),
}
NO_EXAMPLE = {"W27"}
# The real text of an example that the file shows short.
BUILT = {"R51": "SELECT " + "(" * 3000 + "1" + ")" * 3000 + " AS v"}
# The catalogue of the examples on the Oracle tables SALES.DOCS and HR.DOCS.
EXTRA_ORACLE = {"kind": "oracle", "home": "APP", "account": "APP", "links": {}, "synonyms": [], "objects": [
    {"db": "APP", "owner": "SALES", "name": "DOCS", "type": "TABLE", "keys": [{"type": "P", "columns": ["ID"]}],
     "columns": [{"name": "ID", "data_type": "NUMBER", "precision": 10, "scale": 0, "nullable": False},
                 {"name": "NOTE", "data_type": "LONG", "nullable": True},
                 {"name": "SHAPE", "data_type": "SDO_GEOMETRY", "nullable": True},
                 {"name": "BODY", "data_type": "CLOB", "nullable": True}]},
    {"db": "APP", "owner": "HR", "name": "DOCS", "type": "TABLE", "keys": [],
     "columns": [{"name": "ID", "data_type": "NUMBER", "precision": 10, "scale": 0, "nullable": False}]}]}
# The catalogue of the EXTRA examples (Odoo-style columns of a PostgreSQL database).
EXTRA_SCHEMA = {"kind": "postgres", "database": "app", "tables": [
    {"name": "product_template", "kind": "table", "model": "product.template",
     "keys": [{"type": "P", "columns": ["id"]}],
     "columns": [{"name": "id", "type": "integer", "not_null": True},
                 {"name": "name", "type": "jsonb", "not_null": True,
                  "field": {"ttype": "char", "translate": True, "company_dependent": False}}]},
    {"name": "product_product", "kind": "table", "model": "product.product",
     "keys": [{"type": "P", "columns": ["id"]}],
     "columns": [{"name": "id", "type": "integer", "not_null": True},
                 {"name": "standard_price", "type": "jsonb", "not_null": False,
                  "field": {"ttype": "float", "translate": False, "company_dependent": True}}]}]}


R25_EXAMPLES = (
    ("read", "DECLARE @n int = 'x'; SELECT @n AS n"),
    ("read", "DECLARE @v varchar(3) = CAST(1 AS bit); SELECT @v AS v"),
    ("read", "DECLARE @n int = 2147483647 + 1; SELECT @n AS n"),
    ("read", "SELECT CAST('' AS decimal(12,2)) AS v"),
    ("read", "SELECT TRY_PARSE('13:45' AS date) AS v"),
    ("read", "SELECT order_id FROM orders WHERE order_id IN (SELECT '10' UNION SELECT '9')"),
    ("read", "SELECT -is_active AS v FROM products"),
    ("read", "SELECT NVL(city, 'x') AS v FROM customers"),
    ("read", "SELECT LEN(city, 1) AS v FROM customers"),
    ("read", "SELECT city FROM customers GROUP BY state"),
    ("write", "UPDATE products SET is_active = 'yes' WHERE product_id = 1"),
    ("write", "INSERT INTO calendar (cal_date) SELECT unit_price FROM products"),
)
FUNCTION_CALLS = {"JSON_OBJECT": "JSON_OBJECT('a': 1)"}
NO_RULE = "the translator has no rule for it"
FORMS = (
    ("Statements", (
        ("EXEC, a system procedure, dynamic SQL, INSERT .. EXEC", "read", ("EXEC sp_who", "sp_help 'orders'",
                                                                           "EXEC ('SELECT 1')",
                                                                           "INSERT INTO t_kv (k) EXEC dbo.p")),
        ("IF, WHILE, RETURN, WAITFOR, RAISERROR, THROW, TRY .. CATCH", "read", (
            "IF 1 = 1 SELECT 1 AS a", "WHILE 1 = 1 SELECT 1 AS a", "RETURN", "WAITFOR DELAY '00:00:01'",
            "RAISERROR('x', 16, 1)", "THROW 50000, 'x', 1",
            "BEGIN TRY SELECT 1 AS a END TRY BEGIN CATCH SELECT 2 AS a END CATCH")),
        ("A cursor", "read", ("DECLARE c CURSOR FOR SELECT 1 AS a", "OPEN c", "FETCH NEXT FROM c")),
        ("CREATE, ALTER and DROP of a procedure", "write", (
            "CREATE PROCEDURE p_new AS SELECT 1 AS a", "ALTER PROCEDURE p_new AS SELECT 1 AS a",
            "DROP PROCEDURE p_new")),
        ("CREATE, ALTER and DROP of a function or a trigger", "write", (
            "DROP FUNCTION f_new", "CREATE FUNCTION f_new (@a int) RETURNS int AS BEGIN RETURN @a END",
            "CREATE TRIGGER tr_new ON orders AFTER INSERT AS SELECT 1", "DROP TRIGGER tr_new")),
        ("A temporary table", "write", ("CREATE TABLE #t (a int)", "SELECT order_id INTO #t FROM orders",
                                        "INSERT INTO #t (a) VALUES (1)")),
        ("A table variable", "read", ("DECLARE @t TABLE (a int); SELECT a FROM @t",)),
        ("PRINT", "read", ("PRINT 'x'",)),
        ("GRANT, DENY and REVOKE", "write", ("GRANT SELECT ON orders TO u", "DENY SELECT ON orders TO u",
                                             "REVOKE SELECT ON orders TO u")),
        ("BULK INSERT", "write", ("BULK INSERT t_kv FROM 'f.txt'",)),
        ("UPDATE STATISTICS", "write", ("UPDATE STATISTICS orders",)),
        ("OUTPUT .. INTO", "write", (
            "INSERT INTO t_kv (k, v, n) OUTPUT inserted.k INTO t_log VALUES ('a', 'b', 1)",)),
        ("OUTPUT of a MERGE", "write", (
            "MERGE m_target AS t USING m_source AS s ON t.id = s.id WHEN MATCHED THEN DELETE OUTPUT $action;",)),
        ("WHERE CURRENT OF", "write", ("DELETE FROM t_kv WHERE CURRENT OF c",
                                       "UPDATE t_kv SET n = 1 WHERE CURRENT OF c")),
        ("SET column.WRITE(..), a method or a variable in the SET list of an UPDATE", "write", (
            "UPDATE t_kv SET v.WRITE('x', 0, 1) WHERE k = 'a'", "UPDATE t_kv SET v.modify('delete /a')",
            "DECLARE @n int; UPDATE t_kv SET @n = n = 1")),
    )),
    ("Clauses, operators and sources of a query", (
        ("FOR JSON, and FOR XML outside STUFF((SELECT .. FOR XML PATH('')), 1, n, '')", "read", (
            "SELECT order_id FROM orders FOR JSON AUTO", "SELECT order_id FROM orders FOR JSON PATH",
            "SELECT order_id FROM orders FOR XML AUTO", "SELECT order_id FROM orders FOR XML PATH('o')")),
        ("OPENJSON and GENERATE_SERIES", "read", ("SELECT value FROM OPENJSON('[1]')",
                                                  "SELECT value FROM GENERATE_SERIES(1, 5)")),
        ("OPENQUERY, and a table function of the user", "read", ("SELECT * FROM dbo.fn_lines(5)",
                                                                 "SELECT * FROM OPENQUERY(srv, 'SELECT 1')")),
        ("OPENROWSET", "read", ("SELECT * FROM OPENROWSET(BULK 'f.txt', SINGLE_CLOB) AS x",)),
        ("CONTAINS and FREETEXT", "read", ("SELECT order_id FROM orders WHERE CONTAINS(remarks, 'x')",
                                           "SELECT order_id FROM orders WHERE FREETEXT(remarks, 'x')")),
        ("TABLESAMPLE", "read", ("SELECT * FROM orders TABLESAMPLE (10 PERCENT)",)),
        ("FOR SYSTEM_TIME", "read", ("SELECT * FROM orders FOR SYSTEM_TIME AS OF '2024-01-01'",)),
        ("WITH XMLNAMESPACES", "read", ("WITH XMLNAMESPACES ('u' AS n) SELECT 1 AS a",)),
        ("A method of an xml value: query, value, exist, nodes, modify", "read", (
            "SELECT remarks.query('/a') AS v FROM orders", "SELECT o.remarks.value('(/a)[1]', 'int') AS v FROM orders o",
            "SELECT order_id FROM orders WHERE remarks.exist('/a') = 1",
            "SELECT t.c.value('.', 'int') AS v FROM orders o CROSS APPLY o.remarks.nodes('/a') AS t(c)",
            "DECLARE @x xml; SET @x.modify('delete /a'); SELECT 1 AS a")),
        ("The shift operators << and >>", "read", ("SELECT 1 << 2 AS v", "SELECT 8 >> 1 AS v")),
        ("A static method of a CLR type", "read", ("SELECT geography::Point(1, 2, 4326) AS v",)),
        ("$PARTITION", "read", ("SELECT $PARTITION.pf(1) AS v",)),
        ("A name with a linked server", "read", ("SELECT * FROM srv.db.dbo.orders",)),
        ("@@IDENTITY", "read", ("SELECT @@IDENTITY AS v",)),
        ("The @@ variables but @@IDENTITY, @@VERSION, @@SERVERNAME and @@DATEFIRST", "read", (
            "SELECT @@TRANCOUNT AS v", "SELECT @@ROWCOUNT AS v", "SELECT @@SPID AS v", "SELECT @@ERROR AS v",
            "SELECT @@LANGUAGE AS v")),
        ("NEXT VALUE FOR .. OVER", "read", ("SELECT NEXT VALUE FOR dbo.sq OVER (ORDER BY order_id) AS v FROM orders",)),
        ("The function IDENTITY of SELECT .. INTO", "write", (
            "SELECT IDENTITY(int, 1, 1) AS n, status INTO t_new FROM orders",)),
    )),
    ("DDL", (
        ("ALTER TABLE .. ADD CONSTRAINT of a PRIMARY KEY, UNIQUE, CHECK or FOREIGN KEY", "write", (
            "ALTER TABLE t_alt ADD CONSTRAINT pk_alt PRIMARY KEY (id)", "ALTER TABLE t_alt ADD CONSTRAINT u UNIQUE (v)",
            "ALTER TABLE t_alt ADD CONSTRAINT c CHECK (id > 0)",
            "ALTER TABLE t_alt ADD CONSTRAINT f FOREIGN KEY (id) REFERENCES orders (order_id)")),
        ("ALTER TABLE .. CHECK or NOCHECK CONSTRAINT, REBUILD, SWITCH, ENABLE or DISABLE TRIGGER", "write", (
            "ALTER TABLE t_alt NOCHECK CONSTRAINT ALL", "ALTER TABLE t_alt CHECK CONSTRAINT ALL",
            "ALTER TABLE t_alt REBUILD", "ALTER TABLE t_alt SWITCH TO t_trunc", "ALTER TABLE t_alt ENABLE TRIGGER ALL",
            "ALTER TABLE t_alt DISABLE TRIGGER ALL")),
        ("FOREIGN KEY and REFERENCES in CREATE TABLE", "write", (
            "CREATE TABLE t_new (a int REFERENCES orders (order_id))",
            "CREATE TABLE t_new (a int, FOREIGN KEY (a) REFERENCES orders (order_id))")),
        ("INDEX inside CREATE TABLE", "write", ("CREATE TABLE t_new (a int, INDEX ix (a))",)),
        ("COLLATE of a column in CREATE TABLE", "write", (
            "CREATE TABLE t_new (a varchar(10) COLLATE Latin1_General_BIN2)",)),
        ("The column properties SPARSE, COLUMN_SET, ROWGUIDCOL, FILESTREAM, MASKED and ENCRYPTED", "write", (
            "CREATE TABLE t_new (a int SPARSE)", "CREATE TABLE t_new (a xml COLUMN_SET FOR ALL_SPARSE_COLUMNS)",
            "CREATE TABLE t_new (a uniqueidentifier ROWGUIDCOL)", "CREATE TABLE t_new (a varbinary(max) FILESTREAM)",
            "CREATE TABLE t_new (a int MASKED WITH (FUNCTION = 'default()'))",
            "CREATE TABLE t_new (a int ENCRYPTED WITH (ENCRYPTION_TYPE = RANDOMIZED))")),
        ("A column of the type xml, sql_variant, rowversion, hierarchyid, geography or geometry", "write", tuple(
            "CREATE TABLE t_new (a %s)" % kind
            for kind in ("xml", "sql_variant", "rowversion", "hierarchyid", "geography", "geometry"))),
        ("A column of the type text, ntext, image or time", "write", tuple(
            "CREATE TABLE t_new (a %s)" % kind for kind in ("ntext", "text", "image", "time(3)"))),
        ("A column of the type datetimeoffset", "write", ("CREATE TABLE t_new (a datetimeoffset(3))",)),
        ("CREATE INDEX with a WHERE clause", "write", ("CREATE INDEX ix_new ON orders (status) WHERE status = 'x'",)),
        ("A columnstore, XML or full-text index", "write", (
            "CREATE COLUMNSTORE INDEX ix_new ON orders (status)", "CREATE XML INDEX ix_new ON orders (remarks)",
            "CREATE FULLTEXT INDEX ON orders (remarks) KEY INDEX pk")),
        ("ALTER INDEX and DROP INDEX", "write", ("DROP INDEX ix_v ON t_alt", "ALTER INDEX ix_v ON t_alt REBUILD")),
        ("WITH SCHEMABINDING and WITH CHECK OPTION of a view", "write", (
            "CREATE VIEW v_new WITH SCHEMABINDING AS SELECT order_id FROM dbo.orders",
            "CREATE VIEW v_new AS SELECT order_id FROM orders WITH CHECK OPTION")),
        ("ALTER VIEW and ALTER SEQUENCE", "write", ("ALTER VIEW v_new AS SELECT order_id FROM orders",
                                                    "ALTER SEQUENCE sq_new RESTART WITH 1")),
        ("CREATE and DROP of a type or a synonym", "write", (
            "CREATE SYNONYM s_new FOR orders", "DROP SYNONYM s_new", "CREATE TYPE phone FROM varchar(20)",
            "DROP TYPE phone")),
        ("CREATE and DROP of a schema or a database", "write", (
            "CREATE SCHEMA app", "DROP SCHEMA app", "CREATE DATABASE d_new", "DROP DATABASE d_new")),
        ("CREATE STATISTICS; CREATE of a login, a user or a role", "write", (
            "CREATE STATISTICS st_new ON orders (status)", "CREATE LOGIN u WITH PASSWORD = 'x'", "CREATE USER u",
            "CREATE ROLE r")),
    )),
)
BOTH, PG, ORACLE = "both", "PostgreSQL", "Oracle"
TARGET_NAMES = {("oracle", "postgres"): BOTH, ("postgres",): PG, ("oracle",): ORACLE}
MODE_NAMES = {("read", "write"): "both", ("read",): "Read", ("write",): "Write"}
CORE_RULES = {
    "B01": ("GO lines", BOTH, "both"),
    "B02": ("SET options", BOTH, "both"),
    "B03": ("USE", BOTH, "both"),
    "B04": ("comments and empty statements", BOTH, "both"),
    "B05": ("table, join and index hints", BOTH, "both"),
    "B06": ("OPTION", BOTH, "both"),
    "B07": ("!< and !>", BOTH, "both"),
    "B08": ("money literals", BOTH, "both"),
    "B09": ("a string over two lines; a string in double quotes", BOTH, "both"),
    "B10": ("BEGIN TRAN .. COMMIT", BOTH, "both"),
    "B11": ("compound assignment (+=)", BOTH, "both"),
    "B12": ("statements without a semicolon", BOTH, "both"),
    "E01": ("implicit conversions", BOTH, "both"),
    "K05": ("computed columns", BOTH, "Write"),
    "K06": ("ADD CONSTRAINT .. DEFAULT", BOTH, "Write"),
    "N01": ("names of tables and columns", BOTH, "both"),
    "N02": ("aliases and the references to them", BOTH, "both"),
    "N03": ("reserved words of the target", BOTH, "both"),
    "N04": ("names that the target cannot hold", BOTH, "both"),
    "N05": ("'alias' = expression", BOTH, "both"),
    "N06": ("dbo", BOTH, "both"),
    "N07": ("names with a database", BOTH, "both"),
    "N08": ("SELECT * written out", BOTH, "both"),
    "V01": ("variables", BOTH, "both"),
    "V02": ("@@DATEFIRST", BOTH, "both"),
    "X16": ("bit values as boolean", PG, "both"),
}
FAMILIES = (
    ("B", "Batch text"), ("L", "Literals"), ("V", "Variables"), ("E", "Implicit conversions"),
    ("X", "Numbers, bits and conversions"), ("S", "Text functions"), ("W", "Empty text"), ("D", "Dates and times"),
    ("Q", "Query structure"), ("T", "Text comparison and order"), ("M", "Writes"), ("K", "DDL"), ("N", "Names"),
    ("O", "The Odoo profile"),
)


def cases(category):
    return json.loads((CORPUS / ("%s.json" % category)).read_text(encoding="utf-8"))["cases"]


def catalogues():
    return json.loads((CORPUS / "schema_fixture.json").read_text(encoding="utf-8"))["catalogues"]


def refusal(sql, target, mode, schema):
    try:
        translate(sql, target, schema=schema, mode=mode)
    except Refused as refused:
        return refused.code, refused.message
    return None


def examples():
    """{code: (target, mode, T-SQL, options, category)} from the corpus (the shortest case per code)."""
    out = {}
    for category in CATEGORIES:
        for case in cases(category):
            text = case["tsql"].strip()
            if "\n" in text or len(text) > MAX_EXAMPLE or "`" in text or "|" in text or "  " in text:
                continue
            for target in ("postgres", "oracle"):
                expect = case["expect"].get(target) or {}
                if expect.get("skip"):
                    continue
                codes = [expect["refuse"]] if expect.get("refuse") else list(expect.get("warnings") or ())
                for code in codes:
                    have = out.get(code)
                    if have is None or len(text) < len(have[2]):
                        out[code] = (target, case["mode"], text, dict(case.get("options") or {}), category)
    return out


def cell(text):
    return text.replace("|", "\\|").replace("\n", "\\n")


def prose(text):
    return cell(text).replace("&", "&amp;").replace("<", "&lt;")


def code_span(sql):
    return "`%s`" % cell(sql)


def unused_codes(table):
    numbers = {int(code[1:]) for code in table}
    letter = next(iter(table))[0]
    return ["%s%02d" % (letter, n) for n in range(1, max(numbers)) if n not in numbers]


def code_tables():
    found = examples()
    lines = []
    for title, table, variants in (("Refusals", tsql_codes.REFUSALS, tsql_codes.REFUSAL_VARIANTS),
                                   ("Warnings", tsql_codes.WARNINGS, tsql_codes.WARNING_VARIANTS)):
        lines += ["## %s" % title, ""]
        if unused_codes(table):
            lines += ["%s are not in use." % " and ".join(unused_codes(table)), ""]
        lines += ["| Code | Text | Example |", "|---|---|---|"]
        for code in sorted(table):
            texts = [table[code]] + [v for k, v in sorted(variants.items()) if k.split("_", 1)[0] == code]
            shown = "<br>".join(map(prose, texts))
            example = found.get(code) or EXTRA.get(code)
            if example is None and code in NO_EXAMPLE:
                lines.append("| %s | %s | (no fixed example) |" % (code, shown))
                continue
            if example is None:
                raise SystemExit("no example for %s: add one to EXTRA" % code)
            target, mode, sql, options = example[:4]
            extra = []
            if mode == "write":
                extra.append("write")
            if options.get("profile"):
                extra.append("profile %s" % options["profile"])
            label = ", ".join([target] + extra)
            lines.append("| %s | %s | %s (%s) |" % (code, shown, code_span(sql), label))
        lines.append("")
    return lines


def refused_twice(sql, mode, schemas):
    results = [refusal(sql, target, mode, schemas[target]) for target in TARGETS]
    if None in results:
        raise SystemExit("this form translates: remove it from tools/gen_codes.py: %s" % sql)
    return results


def form_codes(label, mode, statements, schemas):
    codes = {code_of(refused_twice(sql, mode, schemas)) for sql in statements}
    if len(codes) != 1:
        raise SystemExit("%s: the statements give different codes: %s" % (label, sorted(codes)))
    return codes.pop()


def code_of(results):
    codes = [code for code, _ in results]
    if len(set(codes)) == 1:
        return codes[0]
    return ", ".join("%s (%s)" % pair for pair in zip(codes, TARGETS))


def detail_table():
    schemas = catalogues()["dml"]
    lines = ["## What R25 says", "", "Most refusals are R25. The text names the form, and often the form to write. "
             "Examples (both targets):", "", "| Example | Text |", "|---|---|"]
    before, after = tsql_codes.REFUSALS["R25"].split("{detail}")
    for mode, sql in R25_EXAMPLES:
        code, message = refused_twice(sql, mode, schemas)[0]
        if code != "R25":
            raise SystemExit("%s and not R25: %s" % (code, sql))
        lines.append("| %s | %s |" % (code_span(sql), prose(message[len(before):len(message) - len(after)])))
    return lines + [""]


def translated_functions():
    out = set()
    call = re.compile(r"\b([A-Z][A-Z0-9_]*)\s*\(")
    for category in CATEGORIES:
        for case in cases(category):
            names = tsql_dialects.SQLSERVER_FUNCTIONS.intersection(call.findall(case["tsql"].upper()))
            for target in TARGETS:
                expect = case["expect"].get(target) or {}
                if not expect.get("refuse") and not expect.get("skip"):
                    out.update((name, target) for name in names)
    return out


def function_call(name):
    count = tsql_dialects.SQLSERVER_ARITY.get(name, (1,))[0]
    return FUNCTION_CALLS.get(name) or "%s(%s)" % (name, ", ".join(["s_int"] * count))


def function_statement(name):
    return "SELECT %s AS v FROM w_matrix" % function_call(name)


def refused_functions():
    schemas, translated, out = catalogues()["dml"], translated_functions(), {}
    for name in sorted(tsql_dialects.SQLSERVER_FUNCTIONS):
        results = [None if (name, target) in translated else
                   refusal(function_statement(name), target, "read", schemas[target]) for target in TARGETS]
        if results == [None, None]:
            continue
        if None in results:
            raise SystemExit("%s translates on one target only: name the target in the list" % name)
        out[name] = [(code, reason_of(code, message)) for code, message in results]
    return out


def reason_of(code, message):
    if code != "R25":
        return message
    found = re.search(r"has no translation(?: on \w+)?: (.*)\.$", message)
    return found.group(1) if found else NO_RULE


def function_table():
    groups = {}
    for name, results in refused_functions().items():
        reasons = list(dict.fromkeys(reason for _, reason in results))
        groups.setdefault((code_of(results), "<br>".join(map(prose, reasons))), []).append(name)
    order = sorted(groups.items(), key=lambda item: (NO_RULE in item[0], item[1]))
    lines = ["## Functions without a translation", "",
             "A call of one of these functions of SQL Server 2022 is refused on both targets. Each other built-in",
             "function translates in at least one form; a form that does not translate is a refusal that names it.", "",
             "| Function | Code | Reason |", "|---|---|---|"]
    for (code, reason), names in order:
        lines.append("| %s | %s | %s |" % (", ".join("`%s`" % name for name in names), code, reason))
    return lines + ["",
                    "A function that is not in SQL Server 2022 (`NVL`, `LENGTH`) is R25 with the SQL Server error.",
                    "A scalar function of the user (`dbo.f(x)`) goes to the target as it is written: the target must",
                    "have a function of that name and result.", ""]


def ddl_kinds():
    names = {kind: [] for kind in tsql_structure.DDL_KINDS}
    for kind, words in tsql_structure.DDL_KINDS.items():
        names[kind] = [word for word in words if "CLUSTERED" not in word]
    return ["%s %s" % (kind.__name__.upper(), ", ".join(words)) for kind, words in names.items()]


def form_tables():
    schemas = catalogues()["dml"]
    lines = ["## Forms without a translation", "",
             "These forms are refused on both targets. Write takes INSERT, UPDATE, DELETE, MERGE, TRUNCATE TABLE,",
             "SELECT .. INTO and this DDL: %s." % "; ".join(ddl_kinds()),
             "The parser does not read every other form of T-SQL: a correct statement can be R49 too, and the text of the",
             "refusal says so.", ""]
    for title, forms in FORMS:
        lines += ["### %s" % title, "", "| Form | Code | Example |", "|---|---|---|"]
        for label, mode, statements in forms:
            shown = code_span(statements[0]) + (" (write)" if mode == "write" else "")
            lines.append("| %s | %s | %s |" % (cell(label), form_codes(label, mode, statements, schemas), shown))
        lines.append("")
    return lines


def text():
    lines = ["# Refusal and warning codes", "",
             "This file is generated by `python tools/gen_codes.py` from `tsql_translator/tsql_codes.py`, the corpus",
             "and the translator. Do not edit it by hand: `tests/test_codes_doc.py` compares it with the generator and",
             "translates every example.", "",
             "A refusal raises `Refused` with the code: the statement has no translation with a proved equal result.",
             "A warning is a `Note` of the `Translation`: the statement runs, and the text says what can differ.",
             "`{name}` in a text is filled in for the statement. R01, R03 and R10 name the usual forms around the",
             "statement; the complete list of what may come before or around it is the section \"One statement, and",
             "what may come with it\" of the [README](../README.md#one-statement-and-what-may-come-with-it).", "",
             "The forms that are refused only for some types or on one target are in",
             "[known-differences.md](known-differences.md#refused-forms-that-sql-server-runs).", ""]
    return "\n".join(lines + code_tables() + detail_table() + function_table() + form_tables())


def registered_rules():
    steps = (tsql_rules.P8_RULES, tsql_rules.P9_RULES, tsql_rules.P10_RULES, tsql_rules.P11_RULES,
             tsql_rules.ORDER_RULES, tsql_rules.P12_RULES)
    in_steps = {rule.id for rules in steps for rule in rules}
    out = {}
    for rules in steps + (tsql_rules.PREPASS_RULES,):
        for rule in rules:
            names, targets, modes = out.setdefault(rule.id, ([], set(), set()))
            if rule.name not in names:
                names.append(rule.name)
            if rules is not tsql_rules.PREPASS_RULES or rule.id not in in_steps:
                targets.update(rule.targets)
                modes.update(rule.modes)
    return out


def rule_rows():
    rows = {key: ("; ".join(names), TARGET_NAMES[tuple(sorted(targets))], MODE_NAMES[tuple(sorted(modes))])
            for key, (names, targets, modes) in registered_rules().items()}
    both = sorted(set(rows) & set(CORE_RULES))
    if both:
        raise SystemExit("in CORE_RULES and in a rule list: %s" % ", ".join(both))
    return {**rows, **CORE_RULES}


def rules_text():
    rows = rule_rows()
    lines = ["# Rules", "",
             "This file is generated by `python tools/gen_codes.py` from the rule lists of the translator. Do not edit",
             "it by hand: `tests/test_codes_doc.py` compares it with the generator.", "",
             "`Translation.rules` names the rules that changed the statement, in the order of their first change, and",
             "`Note.rule` the rule that raised a warning. Use the ids to read a log or to report a result. They are not",
             "a part of the stable surface: an id can change in any release.", ""]
    left = set(rows)
    for letter, title in FAMILIES:
        ids = sorted(key for key in rows if key[0] == letter)
        left -= set(ids)
        lines += ["## %s: %s" % (letter, title), "", "| Id | What it translates | Target | Mode |", "|---|---|---|---|"]
        lines += ["| %s | %s | %s | %s |" % ((key, cell(rows[key][0])) + rows[key][1:]) for key in ids]
        lines.append("")
    if left:
        raise SystemExit("no family for the rules %s: add it to FAMILIES" % ", ".join(sorted(left)))
    return "\n".join(lines)


FILES = {"codes.md": text, "rules.md": rules_text}


def all_examples():
    """[(code, target, mode, T-SQL, options, schema)] of the file (the codes of NO_EXAMPLE have none)."""
    found = examples()
    fixture = catalogues()
    out = []
    for code in sorted(tsql_codes.REFUSALS) + sorted(tsql_codes.WARNINGS):
        if code in found:
            target, mode, sql, options, category = found[code]
            out.append((code, target, mode, sql, options, fixture[category][target]))
        elif code in EXTRA:
            target, mode, sql, options = EXTRA[code]
            if target == "oracle" and "docs" in sql:
                schema = EXTRA_ORACLE
            elif "product_" in sql:
                schema = EXTRA_SCHEMA
            else:
                schema = fixture["dml" if mode == "write" else "select"][target]
            out.append((code, target, mode, BUILT.get(code, sql), options, schema))
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    wrong = 0
    for name, build in FILES.items():
        path, new = DOCS / name, build()
        if "--check" not in argv:
            path.write_text(new, encoding="utf-8")
            print("wrote %s" % path)
        elif path.exists() and path.read_text(encoding="utf-8") == new:
            print("docs/%s matches the generator" % name)
        else:
            print("docs/%s differs from the generator: run python tools/gen_codes.py" % name)
            wrong = 1
    return wrong


if __name__ == "__main__":
    sys.exit(main())
