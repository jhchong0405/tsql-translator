"""Static checks of group GA (types and cost) of.

Its levers: the type owner (``type_owner_check``: no decision reads ``node.type`` or ``tsql_type`` outside the owner,
and ``rc.type_of`` equals ``sql_type`` after P7 and P10 on fixed inputs) and ``function_type_check`` (every function
class has a type rule, or is UNTYPED and refused in a text-rule context).

* ``owner_routing``: ``tsql_base.TYPE_OWNER`` is ``tsql_expr.sql_type``; the name ``tsql_type`` of ``tsql_query`` and
  ``tsql_dml`` is ``tsql_base.owner_type``; ``RuleContext.type_of``, ``owner_type`` and ``sql_type`` give one answer.
* ``type_owner_check``: an AST scan of the translator modules. A function that reads ``node.type`` (also through
  ``getattr``) or calls the pipeline ``tsql_base.tsql_type`` is the owner (``OWNER``), the pipeline typing that makes
  the pipeline type (``PIPELINE``) or a reader carried with its owner group (``CARRIED``); any other reader is a FAIL
  (a second owner came back). Then the agreement probe: on ``AGREE_INPUTS``, after P7 and after the second typing
  pass, ``rc.type_of``, ``sql_type``, ``owner_type`` and the name ``tsql_type`` of ``tsql_query`` give the same type
  for every expression node, and the memo of the owner gives the type that a typing without the memo gives.
* ``memo_validity``: the memo of the owner types a node again when a rule put another operand in its place, lives in
  ``rc.data`` of its translation and is off before P7 typed the statement; the second pass leaves it empty.
* ``fixed_forms``: the translations that show V2, V6, V7 and STRING_ESCAPE fixed (one text per target).
* ``second_pass_check``: the second typing pass that runs only when a made node needs it
(``tsql._second_pass_needed``)
  gives the translation of the full pass on ``PASS_INPUTS`` (the P10 rules that make references or divisions: Q02,
  Q07, Q08, Q09, Q18, Q19, the write boundary, MERGE, UPDATE .. FROM).
* ``typing_cost``: on long chains (80 terms of text +, 40 ISNULL terms, 39 decimal additions) the owner types each
  node a bounded number of times (``tsql_expr._operand_type`` calls per node), not once per reader.
* ``function_type_check``: for every T-SQL function of ``FUNCTIONS`` (name, call, SQL Server result family) on both
  targets: (1) ``sql_type`` of the call after P7 is known, or the name is in ``UNTYPED`` (both ways: a new untyped
  function and a stale entry FAIL); (2) a function of the text family, typed or not, in a text-rule context (``=
  'a'`` in WHERE; DISTINCT unless the call is constant) is refused or gets the text rule (T02 / T05): a rule that
  makes its target form gives it the type, else the guard refuses it; (3) a call that reaches the final tree as the
  user wrote it (with its name in the target SQL) has the same meaning on the target (``NATIVE_SAME``) or is carried
  (``CARRIED_PASSTHROUGH``, with the reason); a new passthrough FAILs.
* ``untyped_guard_check``: the fail-closed guard of the T rules refuses (R25) an untyped user expression in every
  text-rule context, and leaves the controls as they were (a column of the catalogue); a comparison of an untyped
  user function with a number is refused too since the merge stage (decision j: an edge whose
  child type is unknown in a typed statement refuses, design item 3).
* ``sequence_type_check``: NEXT VALUE FOR has no type without a declared sequence type, and the declared type when
  the catalogue holds it (``schema.sequences``).

Static: in-process translations with the fixture catalogues only (no engine, no database, no server). Every patch
is restored in a ``finally``.
"""

import ast
import re

RULE_FILES = ("tsql.py", "tsql_base.py", "tsql_expr.py", "tsql_query.py", "tsql_dml.py", "tsql_dates.py",
              "tsql_literals.py", "tsql_odoo.py", "tsql_names.py", "tsql_schema.py", "tsql_convert.py", "tsql_edges.py",
              "tsql_binding.py", "tsql_owner.py")

OWNER = {
    "tsql_expr.py": {"sql_type", "_plain_type", "_operand_type", "_arith_type", "_power_type", "_text_function_type"},
    "tsql_base.py": {"tsql_type", "owner_type", "RuleContext.type_of"},
}
PIPELINE = {
    "tsql.py": {"type_tree", "_take_type", "_type_proxy", "_untyped_columns"},
}
CARRIED = {
    "tsql.py": {
        "_decimal_ps": "V01: the variable rules read the pipeline type of a typed literal",
        "_int_typed": "V01",
        "_v01_atom": "V01",
        "_v01_bigint": "V01",
        "_v01_build": "V01",
        "_v01_exact": "V01",
        "_v01_number_family": "V01",
        "_v01_once": "V01",
        "_v01_operator_error": "V01",
        "_v01_pg_date": "V01",
        "_v01_pg_int": "V01",
        "_v01_source_range": "V01",
        "_v01_source_type": "V01",
        "_v01_tsql_kind": "V01",
        "_v01_value_family": "V01",
    },
    "tsql_base.py": {"type_in": "is_text .. is_bit read it; no module calls them"},
    "tsql_dates.py": {
        "_TypeOnly.type_of": "the stand-in context of kind_of over a bare data type (not a node of the statement)",
        "_text_value": "D rules: a V01 text literal; request: read tsql_base.owner_type",
    },
    "tsql_literals.py": {
        "l06_simple_case": "L06: copies the pipeline type of the simple CASE to the searched "
                           "CASE that replaces it (no decision; the name _type_of is tsql_base.owner_type)",
    },
}

AGREE_INPUTS = (
    ("SELECT CAST(v AS varchar(30)) AS a FROM (SELECT s_dtm AS v FROM w_matrix UNION ALL SELECT CAST(s_dt2 AS "
     "datetime2(0)) FROM w_matrix) d", "read", "dml"),
    ("SELECT LEFT(city, 3), COUNT(*) FROM customers GROUP BY LEFT(city, 3)", "read", "dml"),
    ("SELECT city FROM customers WHERE RIGHT(city, 3) = RIGHT(state, 3) ORDER BY REVERSE(city)", "read", "dml"),
    ("SELECT v + 1 AS a FROM (SELECT 1.5 AS v UNION SELECT 2) d WHERE v + 1 > 2", "read", "dml"),
    ("SELECT CASE WHEN product_id > 1 THEN sku ELSE IIF(product_id = 1, CAST(name AS char(5)), CAST(name AS "
     "char(10))) END + '|' AS a FROM products", "read", "funcs"),
    ("SELECT ISNULL(s_vc, '') + ',' + ISNULL(s_vc, '') + ',' + ISNULL(s_vc, '') AS a FROM w_matrix", "read", "dml"),
    ("UPDATE w_matrix SET t_vc40 = s_dec * 1.01 + s_int / 7.0 WHERE id = 1", "write", "dml"),
    ("INSERT INTO w_bag (t_vc40) SELECT v FROM (SELECT s_dtm AS v FROM w_matrix UNION ALL SELECT CAST(s_dt2 AS "
     "datetime2(0)) FROM w_matrix) d", "write", "dml"),
    ("SELECT TOP 25 PERCENT order_id FROM orders ORDER BY order_id", "read", "query"),
    ("WITH m_source AS (SELECT id, qty * 1.5 AS qty FROM dbo.m_source) MERGE m_target AS t USING m_source AS s ON "
     "t.id = s.id WHEN MATCHED THEN UPDATE SET t.qty = s.qty;", "write", "dml"),
    ("WITH m_target AS (SELECT id, t_vc5 AS qty FROM w_matrix) DELETE FROM m_target WHERE qty = 'a'", "write", "dml"),
    ("WITH x AS (SELECT id, t_vc5 AS t_int FROM w_matrix) DELETE FROM x WHERE t_int = 'a'", "write", "dml"),
    ("WITH w_key AS (SELECT 0.50 AS id) INSERT INTO w_bag (t_vc40) SELECT id FROM w_key", "write", "dml"),
    ("WITH w_bag AS (SELECT id, t_vc40 AS t_int FROM w_matrix WHERE id = 1) UPDATE w_bag SET t_int = 0.50", "write",
     "dml"),
    ("WITH m_source AS (SELECT id, 7.0 AS qty FROM m_target) SELECT s.qty / 2 FROM m_source s", "read", "dml"),
    ("WITH w_key AS (SELECT 0.50 AS id) SELECT CAST(id AS varchar(10)) FROM w_key", "read", "dml"),
)

PASS_INPUTS = (
    ("SELECT TOP 25 PERCENT order_id FROM orders ORDER BY order_id", "read", "query"),
    ("SELECT TOP 10 PERCENT WITH TIES order_id, total_amount FROM orders ORDER BY total_amount DESC", "read", "query"),
    ("SELECT c.customer_id, x.order_id FROM customers c CROSS APPLY (SELECT TOP 1 o.order_id FROM orders o WHERE "
     "o.customer_id = c.customer_id ORDER BY o.order_id) x", "read", "query"),
    ("SELECT v.id, v.name FROM (VALUES (1, 'one'), (2, 'two'), (3, NULL)) AS v(id, name) ORDER BY v.id", "read",
     "query"),
    ("SELECT d.a, d.b FROM (SELECT customer_id, code FROM customers WHERE customer_id < 3) AS d(a, b) ORDER BY d.a",
     "read", "query"),
    ("SELECT customer_id, [2023], [2024] FROM (SELECT customer_id, YEAR(order_date) AS y, total_amount FROM orders) s "
     "PIVOT (SUM(total_amount) FOR y IN ([2023], [2024])) p", "read", "query"),
    ("SELECT product_id, attr, val FROM (SELECT product_id, CAST(unit_price AS decimal(18,3)) AS price, "
     "CAST(weight_kg AS decimal(18,3)) AS weight FROM products) s UNPIVOT (val FOR attr IN (price, weight)) u", "read",
     "query"),
    ("SELECT customer_id FROM customers WHERE customer_id IN (1, 2) UNION SELECT customer_id FROM customers WHERE "
     "customer_id IN (3, 4) INTERSECT SELECT customer_id FROM orders", "read", "query"),
    ("INSERT INTO w_bag (t_int, t_vc40) SELECT s_dec, s_vc FROM w_matrix UNION SELECT s_dec, s_vc FROM w_matrix",
     "write", "dml"),
    ("INSERT INTO w_bag (t_vc40) SELECT TOP 2 s_dec FROM w_matrix ORDER BY s_dec", "write", "dml"),
    ("MERGE INTO w_matrix AS t USING (SELECT 9 AS id, s_int, s_vc FROM w_matrix WHERE id = 1) AS s ON t.id = s.id "
     "WHEN MATCHED THEN UPDATE SET t.t_vc40 = s.s_int WHEN NOT MATCHED THEN INSERT (id, t_int) VALUES (s.id, "
     "s.s_int);", "write", "dml"),
    ("UPDATE t SET t.t_vc40 = s.s_dec FROM w_matrix AS t JOIN w_matrix AS s ON s.id = t.id WHERE t.id = 1", "write",
     "dml"),
    ("SELECT customer_id, ROUND(credit_limit / 3, 2) AS r, credit_limit / 7 AS d FROM customers", "read", "dml"),
)

FIXED_FORMS = (
    ("V2", "SELECT CAST(v AS varchar(30)) AS a FROM (SELECT s_dtm AS v FROM w_matrix UNION ALL SELECT CAST(s_dt2 AS "
     "datetime2(0)) FROM w_matrix) d", "read", "dml",
     {"postgres": "TO_CHAR(v, 'YYYY-MM-DD HH24:MI:SS.MS')", "oracle": "TO_CHAR(v, 'YYYY-MM-DD HH24:MI:SS.FF3')"}),
    ("V6", "SELECT CASE WHEN product_id > 1 THEN sku ELSE IIF(product_id = 1, CAST(name AS char(5)), CAST(name AS "
     "char(10))) END + '|' AS a FROM products WHERE product_id = 1", "read", "funcs",
     {"postgres": "RPAD(CAST(CAST(name AS CHAR(5)) AS TEXT), 10)", "oracle": "CAST(CAST(NAME AS CHAR(5 CHAR)) AS "
      "CHAR(10 CHAR))"}),
    ("V6", "UPDATE w_matrix SET t_vc40 = CASE WHEN id > 1 THEN s_vc ELSE IIF(id = 1, CAST(s_vc AS char(5)), CAST(s_vc "
     "AS char(10))) END WHERE id = 1", "write", "dml",
     {"postgres": "RPAD(CAST(CAST(s_vc AS CHAR(5)) AS TEXT), 10)", "oracle": "CAST(CAST(S_VC AS CHAR(5 CHAR)) AS "
      "CHAR(10 CHAR))"}),
    ("V7", "SELECT LEFT(city, 3), COUNT(*) FROM customers GROUP BY LEFT(city, 3)", "read", "dml",
     {"postgres": "GROUP BY UPPER(RTRIM(LEFT(CAST(city AS TEXT), 3)))"}),
    ("V7", "SELECT DISTINCT REVERSE(city) FROM customers", "read", "dml",
     {"postgres": "GROUP BY UPPER(RTRIM(REVERSE(city)))"}),
    ("V7", "SELECT city FROM customers WHERE LEFT(city, 3) = LEFT(state, 3) ORDER BY RIGHT(city, 2)", "read", "dml",
     {"postgres": "UPPER(RTRIM(LEFT(CAST(city AS TEXT), 3))) = UPPER(RTRIM(LEFT(CAST(state AS TEXT), 3)))"}),
    ("V7", "INSERT INTO t_kv (k, v) SELECT DISTINCT LEFT(code, 10), UPPER(city) FROM customers", "write", "dml",
     {"postgres": "GROUP BY UPPER(RTRIM(LEFT(CAST(code AS TEXT), 10)))"}),
    ("char union", "SELECT v + '|' AS a FROM (SELECT CAST(sku AS char(5)) AS v FROM products UNION ALL SELECT "
     "CAST(name AS char(10)) FROM products) d", "read", "funcs", {"postgres": "RPAD(CAST(v AS TEXT), 10) || '|'"}),
)

FUNCTIONS = (
    ("ASCII", "ASCII(s_vc)", "number"), ("CHAR", "CHAR(s_int)", "text"), ("CHARINDEX", "CHARINDEX('a', s_vc)",
                                                                          "number"),
    ("CONCAT", "CONCAT(s_vc, s_int)", "text"), ("CONCAT_WS", "CONCAT_WS('-', s_vc, s_vc)", "text"),
    ("DIFFERENCE", "DIFFERENCE(s_vc, t_vc40)", "number"), ("FORMAT", "FORMAT(s_int, 'N0')", "text"),
    ("LEFT", "LEFT(s_vc, 2)", "text"), ("LEN", "LEN(s_vc)", "number"), ("LOWER", "LOWER(s_vc)", "text"),
    ("LTRIM", "LTRIM(s_vc)", "text"), ("NCHAR", "NCHAR(s_int)", "text"), ("PATINDEX", "PATINDEX('%a%', s_vc)",
                                                                           "number"),
    ("QUOTENAME", "QUOTENAME(s_vc)", "text"), ("REPLACE", "REPLACE(s_vc, 'a', 'b')", "text"),
    ("REPLICATE", "REPLICATE(s_vc, 2)", "text"), ("REVERSE", "REVERSE(s_vc)", "text"),
    ("RIGHT", "RIGHT(s_vc, 2)", "text"), ("RTRIM", "RTRIM(s_vc)", "text"), ("SOUNDEX", "SOUNDEX(s_vc)", "text"),
    ("SPACE", "SPACE(s_int)", "text"), ("STR", "STR(s_flt)", "text"),
    ("STRING_ESCAPE", "STRING_ESCAPE(s_vc, 'json')", "text"), ("STUFF", "STUFF(s_vc, 1, 1, 'x')", "text"),
    ("SUBSTRING", "SUBSTRING(s_vc, 1, 2)", "text"), ("TRANSLATE", "TRANSLATE(s_vc, 'ab', 'cd')", "text"),
    ("TRIM", "TRIM(s_vc)", "text"), ("UNICODE", "UNICODE(s_vc)", "number"), ("UPPER", "UPPER(s_vc)", "text"),
    ("DATALENGTH", "DATALENGTH(s_vc)", "number"), ("ABS", "ABS(s_dec)", "number"), ("ACOS", "ACOS(s_flt)", "number"),
    ("ASIN", "ASIN(s_flt)", "number"), ("ATAN", "ATAN(s_flt)", "number"), ("ATN2", "ATN2(s_flt, s_flt)", "number"),
    ("CEILING", "CEILING(s_dec)", "number"), ("COS", "COS(s_flt)", "number"), ("COT", "COT(s_flt)", "number"),
    ("DEGREES", "DEGREES(s_flt)", "number"), ("EXP", "EXP(s_flt)", "number"), ("FLOOR", "FLOOR(s_dec)", "number"),
    ("LOG", "LOG(s_flt)", "number"), ("LOG10", "LOG10(s_flt)", "number"), ("PI", "PI()", "number"),
    ("POWER", "POWER(s_dec, 2)", "number"), ("RADIANS", "RADIANS(s_flt)", "number"), ("RAND", "RAND()", "number"),
    ("ROUND", "ROUND(s_dec, 1)", "number"), ("SIGN", "SIGN(s_dec)", "number"), ("SIN", "SIN(s_flt)", "number"),
    ("SQRT", "SQRT(s_flt)", "number"), ("SQUARE", "SQUARE(s_flt)", "number"), ("TAN", "TAN(s_flt)", "number"),
    ("CURRENT_TIMESTAMP", "CURRENT_TIMESTAMP", "date"), ("DATEADD", "DATEADD(day, 1, s_dtm)", "date"),
    ("DATEDIFF", "DATEDIFF(day, s_dtm, s_dt2)", "number"), ("DATEDIFF_BIG", "DATEDIFF_BIG(day, s_dtm, s_dt2)",
                                                            "number"),
    ("DATEFROMPARTS", "DATEFROMPARTS(2024, 1, 2)", "date"), ("DATENAME", "DATENAME(month, s_dtm)", "text"),
    ("DATEPART", "DATEPART(month, s_dtm)", "number"),
    ("DATETIME2FROMPARTS", "DATETIME2FROMPARTS(2024, 1, 2, 3, 4, 5, 0, 0)", "date"),
    ("DATETIMEFROMPARTS", "DATETIMEFROMPARTS(2024, 1, 2, 3, 4, 5, 0)", "date"), ("DAY", "DAY(s_dtm)", "number"),
    ("EOMONTH", "EOMONTH(s_date)", "date"), ("GETDATE", "GETDATE()", "date"), ("GETUTCDATE", "GETUTCDATE()", "date"),
    ("ISDATE", "ISDATE(s_vc)", "number"), ("MONTH", "MONTH(s_dtm)", "number"),
    ("SMALLDATETIMEFROMPARTS", "SMALLDATETIMEFROMPARTS(2024, 1, 2, 3, 4)", "date"),
    ("SYSDATETIME", "SYSDATETIME()", "date"), ("SYSDATETIMEOFFSET", "SYSDATETIMEOFFSET()", "date"),
    ("SYSUTCDATETIME", "SYSUTCDATETIME()", "date"), ("TIMEFROMPARTS", "TIMEFROMPARTS(1, 2, 3, 0, 0)", "date"),
    ("TODATETIMEOFFSET", "TODATETIMEOFFSET(s_dt2, '+08:00')", "date"), ("YEAR", "YEAR(s_dtm)", "number"),
    ("DATETRUNC", "DATETRUNC(month, s_dtm)", "date"), ("CAST", "CAST(s_int AS varchar(10))", "text"),
    ("CONVERT", "CONVERT(varchar(10), s_int)", "text"), ("TRY_CAST", "TRY_CAST(s_vc AS int)", "number"),
    ("TRY_CONVERT", "TRY_CONVERT(int, s_vc)", "number"), ("CHOOSE", "CHOOSE(s_int, 'a', 'b')", "text"),
    ("IIF", "IIF(s_int > 1, 'a', 'b')", "text"), ("COALESCE", "COALESCE(s_vc, 'x')", "text"),
    ("ISNULL", "ISNULL(s_vc, 'x')", "text"), ("NULLIF", "NULLIF(s_vc, 'x')", "text"),
    ("ISNUMERIC", "ISNUMERIC(s_vc)", "number"), ("NEWID", "NEWID()", "other"), ("GREATEST", "GREATEST(s_int, 2)",
                                                                                "number"),
    ("LEAST", "LEAST(s_int, 2)", "number"), ("JSON_VALUE", "JSON_VALUE(s_vc, '$.a')", "text"),
    ("JSON_QUERY", "JSON_QUERY(s_vc, '$.a')", "text"), ("ISJSON", "ISJSON(s_vc)", "number"),
    ("CRYPT_GEN_RANDOM", "CRYPT_GEN_RANDOM(4)", "other"), ("FORMATMESSAGE", "FORMATMESSAGE('%s', s_vc)", "text"),
    ("COMPRESS", "COMPRESS(s_vc)", "other"), ("SESSION_USER", "SESSION_USER", "text"),
    ("SUSER_SNAME", "SUSER_SNAME()", "text"), ("DB_NAME", "DB_NAME()", "text"), ("USER_NAME", "USER_NAME()", "text"),
    ("HOST_NAME", "HOST_NAME()", "text"), ("ERROR_MESSAGE", "ERROR_MESSAGE()", "text"),
    ("OBJECT_ID", "OBJECT_ID('w_matrix')", "number"), ("COL_LENGTH", "COL_LENGTH('w_matrix', 's_vc')", "number"),
    ("SCHEMA_NAME", "SCHEMA_NAME()", "text"),
)
UNTYPED = frozenset({
    "DIFFERENCE", "STRING_ESCAPE", "CHOOSE", "JSON_VALUE", "JSON_QUERY", "ISJSON", "CRYPT_GEN_RANDOM", "FORMATMESSAGE",
    "COMPRESS", "ERROR_MESSAGE", "OBJECT_ID", "COL_LENGTH"})
NATIVE_SAME = {
    "postgres": frozenset({"ABS", "ACOS", "ASIN", "ATAN", "COALESCE", "CONCAT", "CONCAT_WS", "COS", "COT", "DEGREES",
                           "EXP", "FLOOR", "GREATEST", "LEAST", "LEFT", "LOWER", "LTRIM", "PI", "POWER", "RADIANS",
                           "REVERSE", "RIGHT", "ROUND", "RTRIM", "SIGN", "SIN", "SQRT", "SUBSTRING", "TAN",
                           "TRANSLATE", "TRIM", "UPPER"}),
    "oracle": frozenset({"ABS", "ACOS", "ASIN", "ATAN", "COALESCE", "COS", "EXP", "FLOOR", "LOWER", "LTRIM", "POWER",
                         "ROUND", "RTRIM", "SIGN", "SIN", "SQRT", "TAN", "TRANSLATE", "TRIM", "UPPER"}),
}
CARRIED_PASSTHROUGH = {
    "postgres": {},
    "oracle": {},
}

GUARD_FORMS = (
    "SELECT city FROM customers WHERE dbo.fn(city) = 'a'",
    "SELECT city FROM customers WHERE dbo.fn(city) = dbo.fn(state)",
    "SELECT city FROM customers WHERE dbo.fn(city) IN ('a', 'b')",
    "SELECT city FROM customers WHERE dbo.fn(city) BETWEEN 'a' AND 'b'",
    "SELECT NULLIF(dbo.fn(city), 'a') AS k FROM customers",
    "SELECT COUNT(DISTINCT dbo.fn(city)) AS k FROM customers",
    "SELECT city FROM customers ORDER BY dbo.fn(city)",
    "SELECT MAX(dbo.fn(city)) AS k FROM customers",
    "SELECT DISTINCT dbo.fn(city) AS k FROM customers",
    "SELECT dbo.fn(city) AS k, COUNT(*) AS n FROM customers GROUP BY dbo.fn(city)",
    "SELECT dbo.fn(city) AS k FROM customers UNION SELECT state FROM customers",
    "SELECT city AS k FROM customers UNION ALL SELECT dbo.fn(state) FROM customers ORDER BY 1",
    "SELECT ROW_NUMBER() OVER (PARTITION BY dbo.fn(city) ORDER BY customer_id) AS k FROM customers",
    "SELECT CASE dbo.fn(city) WHEN 'a' THEN 1 ELSE 0 END AS k FROM customers",
)
GUARD_CONTROLS = (
    ("SELECT city FROM customers WHERE dbo.fn(city) = 5", "read", "R25"),
    ("SELECT city FROM customers WHERE city = 'a' ORDER BY state", "read", None),
    ("SELECT city FROM customers WHERE LEFT(city, 2) = 'ab' ORDER BY UPPER(state)", "read", None),
    ("UPDATE w_matrix SET t_int = 1 WHERE dbo.fn(s_int) = dbo.fn(t_int)", "write", "R25"),
)


def _readers(env, file_name):
    """{function name (Class.method for a method; "<module>" for module-level code): the number of reads of ``.type``
    or ``._type`` (also through ``getattr``) or of the pipeline ``tsql_type``} of ``file_name``."""
    return _readers_of(env.tree(file_name), file_name)


def _readers_of(tree, file_name):
    """``_readers`` of the ``ast`` module ``tree`` of ``file_name``."""
    pipeline = {"tsql_type"} if file_name == "tsql_base.py" else set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "tsql_base":
            pipeline.update(a.asname or a.name for a in node.names if a.name == "tsql_type")
    out = {}

    def count(fn):
        parts = fn if isinstance(fn, list) else [fn]
        local = {a.arg for part in parts if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef))
                 for a in part.args.args + part.args.kwonlyargs} | {
            n.id for part in parts for n in ast.walk(part) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        found = 0
        for node in (ast.walk(fn) if not isinstance(fn, list) else (n for part in fn for n in ast.walk(part))):
            if isinstance(node, ast.Attribute) and node.attr in ("type", "_type") and isinstance(node.ctx, ast.Load):
                found += 1
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr" \
                    and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) \
                    and node.args[1].value in ("type", "_type"):
                found += 1
            elif isinstance(node, ast.Name) and node.id in pipeline and isinstance(node.ctx, ast.Load) \
                    and node.id not in local:
                found += 1
            elif isinstance(node, ast.Attribute) and node.attr == "tsql_type" and isinstance(node.value, ast.Name) \
                    and node.value.id == "tsql_base":
                found += 1
        return found

    module_level = []

    def visit(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found = count(child)
                if found:
                    out[prefix + child.name] = found
            elif isinstance(child, ast.ClassDef):
                visit(child, prefix + child.name + ".")
            elif isinstance(child, (ast.If, ast.Try, ast.With)):
                visit(child, prefix)
            elif not prefix and isinstance(child, ast.stmt):
                module_level.append(child)
    visit(tree, "")
    found = count(module_level)
    if found:
        out["<module>"] = found
    return out


def owner_routing(env):
    from tsql_translator import tsql
    from tsql_translator import tsql_base
    from tsql_translator import tsql_dml
    from tsql_translator import tsql_expr
    from tsql_translator import tsql_query
    env.check("the type owner is tsql_expr.sql_type (tsql_base.set_type_owner)",
              tsql_base.TYPE_OWNER is tsql_expr.sql_type, tsql_base.TYPE_OWNER)
    env.check("the name tsql_type of tsql_query and tsql_dml is tsql_base.owner_type (one owner for the T, Q and M "
              "rules)", tsql_query.tsql_type is tsql_base.owner_type and tsql_dml.tsql_type is tsql_base.owner_type,
              (tsql_query.tsql_type, tsql_dml.tsql_type))
    import sqlglot

    from tsql_translator import tsql_dialects
    node = sqlglot.parse_one("SELECT LEFT('abcd', 2) AS a", read=tsql_dialects.TsqlX).expressions[0].this
    rc = tsql_base.RuleContext("postgres", "read", tsql.Options(), None)
    answers = [t.sql(dialect="tsql") if t is not None else None
               for t in (rc.type_of(node), tsql_expr.sql_type(node), tsql_base.owner_type(node),
                         tsql_query.tsql_type(node), tsql_expr.sql_type(node, rc, "rule"))]
    env.check("RuleContext.type_of, sql_type, owner_type and the name tsql_type of tsql_query give one answer "
              "(LEFT('abcd', 2): %s)" % answers[0], len(set(answers)) == 1 and answers[0] is not None, answers)


def type_owner_check(env):
    found = {}
    for file_name in RULE_FILES:
        for name, reads in _readers(env, file_name).items():
            found[(file_name, name)] = reads
    allowed = set()
    for table in (OWNER, PIPELINE, CARRIED):
        for file_name, names in table.items():
            allowed.update((file_name, name) for name in names)
    new = sorted("%s:%s (%d)" % (f, n, r) for (f, n), r in found.items() if (f, n) not in allowed)
    env.check("no function outside the type owner reads node.type or the pipeline tsql_type for a decision (a second "
              "owner; the carried readers are listed with their group)", not new, new)
    controls = {"a read of ._type": "def x99(n):\n    return n._type\n",
                "getattr(n, '_type')": "def x99(n):\n    return getattr(n, '_type', None)\n",
                "a module-level read": "X99 = NODE.type\n",
                "a read in a method": "class X99:\n    def m(self, n):\n        return n.type\n"}
    seen = {label: _readers_of(ast.parse(source), "tsql_expr.py") for label, source in controls.items()}
    env.check("control: the reader scan finds a read of ._type, getattr(.., '_type'), a module-level read and a read "
              "in a method", all(seen.values()), seen)
    carried = sorted("%s:%s" % (f, n) for f, names in CARRIED.items() for n in names if (f, n) in found)
    env.check("the carried readers outside the owner (%d, each with its group: V01 of tsql.py, the L06 type copy of "
              "tsql_literals, the D-rule text literal)" % len(carried), True, carried)
    _agreement(env)


def _agreement(env):
    from tsql_translator import tsql
    from tsql_translator import tsql_base
    from tsql_translator import tsql_expr
    from tsql_translator import tsql_query
    from sqlglot import exp
    problems, seen = [], [0]
    original_sources, original_tree = tsql._v01_sources, tsql.type_tree
    original_memo = tsql_expr._type_memo

    def text(dtype):
        return dtype.sql(dialect="tsql") if isinstance(dtype, exp.DataType) else dtype

    def compare(root, rc, where):
        for node in root.walk():
            if not isinstance(node, (exp.Func, exp.Binary, exp.Column, exp.Subquery, exp.Paren)) \
                    or isinstance(node, (exp.Predicate, exp.Connector)):
                continue
            seen[0] += 1
            answers = [text(rc.type_of(node)), text(tsql_expr.sql_type(node)), text(tsql_base.owner_type(node)),
                       text(tsql_query.tsql_type(node))]
            tsql_expr._type_memo = lambda _rc: None
            try:
                fresh = text(tsql_expr.sql_type(node))
            finally:
                tsql_expr._type_memo = original_memo
            if len(set(answers)) != 1 or answers[1] != fresh:
                problems.append((where, node.sql(dialect="tsql")[:60], answers, fresh))

    def sources(root, rc):
        compare(root, rc, "after P7")
        return original_sources(root, rc)

    def tree(root, rc, only_missing=False):
        result = original_tree(root, rc, only_missing)
        if only_missing:
            if tsql_expr.TYPE_MEMO in rc.data:
                problems.append(("after P10", "the second typing pass left the memo of the owner", None, None))
            compare(root, rc, "after P10")
        return result
    tsql._v01_sources, tsql.type_tree = sources, tree
    try:
        for sql, mode, category in AGREE_INPUTS:
            for target in env.targets:
                env.translate(sql, target, mode, category)
    finally:
        tsql._v01_sources, tsql.type_tree = original_sources, original_tree
        tsql_expr._type_memo = original_memo
    env.check("rc.type_of, sql_type, owner_type and tsql_query's tsql_type agree after P7 and after P10, and the memo "
              "gives the type of a typing without it (%d nodes of %d inputs)" % (seen[0], len(AGREE_INPUTS)),
              seen[0] > 100 and not problems, problems[:6])


def memo_validity(env):
    """The memo of the owner follows a rule that puts another operand in place, and it is per translation."""
    import sqlglot
    from sqlglot import exp

    from tsql_translator import tsql
    from tsql_translator import tsql_base
    from tsql_translator import tsql_dialects
    from tsql_translator import tsql_expr
    rc = tsql_base.RuleContext("postgres", "read", tsql.Options(), env.schema("dml", "postgres"))
    rc.typed = True
    node = sqlglot.parse_one("SELECT (1 + 2) * 3 AS a", read=tsql_dialects.TsqlX).expressions[0].this
    first = tsql_expr.sql_type(node, rc)
    node.this.this.set("expression", exp.Literal.number("2.5"))
    inner = tsql_expr.sql_type(node.this, rc)
    node.set("expression", exp.Literal.number("3.25"))
    second = tsql_expr.sql_type(node, rc)
    texts = [t.sql(dialect="tsql") if t is not None else None for t in (first, inner, second)]
    env.check("the memo of the owner types a node again when a rule put another operand in its place ((1 + 2) * 3: "
              "%s, then (1 + 2.5): %s, then * 3.25: %s)" % tuple(texts),
              texts[0] == "INTEGER" and texts[1] == "NUMERIC(3, 1)" and texts[2] == "NUMERIC(7, 3)", texts)
    env.check("the memo of the owner lives in rc.data of its translation (tsql_expr.TYPE_MEMO)",
              isinstance(rc.data.get(tsql_expr.TYPE_MEMO), dict) and len(rc.data[tsql_expr.TYPE_MEMO]) >= 2,
              sorted(rc.data))
    other = tsql_base.RuleContext("postgres", "read", tsql.Options(), None)
    env.check("a statement that P7 did not type (rc.typed False) has no memo", tsql_expr._type_memo(other) is None
              and tsql_base.active_context() is other)


def fixed_forms(env):
    for item, sql, mode, category, want in FIXED_FORMS:
        for target, text in want.items():
            result = env.translate(sql, target, mode, category)
            sql_out = " ".join((result.sql or "").split())
            env.check("%s: %s .. on %s holds %s" % (item, sql[:60], target, text), result.ok and text in sql_out,
                      sql_out[:300] if result.ok else result.refusal)
    for target in env.targets:
        for sql in ("SELECT STRING_ESCAPE(city, 'json') AS k FROM customers",
                    "SELECT city FROM customers WHERE STRING_ESCAPE(city, 'json') = 'a'"):
            result = env.translate(sql, target)
            env.check("STRING_ESCAPE: %s is refused with a reason (R25) on %s" % (sql[:60], target),
                      not result.ok and result.refusal.id == "R25" and "STRING_ESCAPE" in result.refusal.message,
                      result.refusal or result.sql)


def second_pass_check(env):
    from tsql_translator import tsql
    original = tsql._second_pass_needed
    changed, skipped = [], [0, 0]

    def spy(root, made):
        need = original(root, made)
        skipped[0 if need else 1] += 1
        return need
    for sql, mode, category in PASS_INPUTS:
        for target in env.targets:
            tsql._second_pass_needed = lambda root, made: True
            try:
                full = env.translate(sql, target, mode, category)
            finally:
                tsql._second_pass_needed = original
            tsql._second_pass_needed = spy
            try:
                limited = env.translate(sql, target, mode, category)
            finally:
                tsql._second_pass_needed = original
            if (full.ok, full.sql, full.refusal and full.refusal.id) != (limited.ok, limited.sql,
                                                                         limited.refusal and limited.refusal.id):
                changed.append((target, sql[:70], (full.sql or str(full.refusal))[:160],
                                (limited.sql or str(limited.refusal))[:160]))
    env.check("the second typing pass that runs only when a made node needs it gives the translation of the full "
              "pass (%d inputs x %d targets; pass run %d, skipped %d)" % (len(PASS_INPUTS), len(env.targets),
                                                                          skipped[0], skipped[1]),
              not changed, changed[:4])


def typing_cost(env):
    from tsql_translator import tsql_expr
    original = tsql_expr._operand_type
    calls = {}

    def counted(node):
        calls[id(node)] = calls.get(id(node), 0) + 1
        return original(node)
    chains = (("UPDATE w_matrix SET t_vc40 = s_vc" + " + s_vc" * 79 + " WHERE id = 1", "write"),
              ("SELECT " + " + ',' + ".join(["ISNULL(s_vc,'')"] * 40) + " FROM w_matrix", "read"),
              ("UPDATE w_matrix SET t_dec = s_dec" + " + 0.5" * 39 + " WHERE id = 1", "write"))
    for sql, mode in chains:
        for target in env.targets:
            calls.clear()
            tsql_expr._operand_type = counted
            try:
                result = env.translate(sql, target, mode)
            finally:
                tsql_expr._operand_type = original
            worst = max(calls.values()) if calls else 0
            total = sum(calls.values())
            env.check("the owner types each node of %s .. (%s) a bounded number of times on %s (at most 6 per node, "
                      "%d nodes, %d typings, worst %d)" % (sql[:40], mode, target, len(calls), total, worst),
                      result.ok and worst <= 6 and total <= 6 * max(len(calls), 1), (worst, total, result.refusal))


def _p7_type(env, sql, target, mode="read", category="dml"):
    """(translation, sql_type text of the first select item after P7, True when that node reaches the final tree as
    the user wrote it: not made and in no made node)."""
    from tsql_translator import tsql
    from tsql_translator import tsql_expr
    from sqlglot import exp
    original = tsql._v01_sources
    seen = {}

    def hook(root, rc):
        select = root.find(exp.Select)
        item = select.expressions[0] if select is not None and select.expressions else None
        value = item.this if isinstance(item, exp.Alias) else item
        dtype = tsql_expr.sql_type(value) if value is not None else None
        seen["type"] = dtype.sql(dialect="tsql") if dtype is not None else None
        seen["node"] = value
        return original(root, rc)

    def final(root, rc):
        node = seen.get("node")
        if node is not None and any(n is node for n in root.walk()):
            chain = [node]
            while chain[-1].parent is not None:
                chain.append(chain[-1].parent)
            seen["kept"] = not any(n.meta_get("tsql_made") for n in chain)
        return final_original(root, rc)
    final_original = tsql_expr.final_write_check
    tsql._v01_sources, tsql_expr.final_write_check = hook, final
    try:
        result = env.translate(sql, target, mode, category)
    finally:
        tsql._v01_sources, tsql_expr.final_write_check = original, final_original
    return result, seen.get("type"), seen.get("kept", False)


def function_type_check(env):
    untyped_seen, guard_fail, passthrough = set(), [], []
    for name, call, family in FUNCTIONS:
        for target in env.targets:
            result, dtype, kept = _p7_type(env, "SELECT %s AS k FROM w_matrix" % call, target)
            if dtype is None:
                untyped_seen.add(name)
            if kept and result.ok and re.search(r"\b%s\s*\(" % name, result.sql, re.I) \
                    and name not in NATIVE_SAME[target] and name not in CARRIED_PASSTHROUGH[target]:
                passthrough.append((target, name, " ".join(result.sql.split())[:100]))
            if family != "text":
                continue
            forms = ["SELECT 1 AS x FROM w_matrix WHERE %s = 'a'" % call]
            if re.search(r"\bs_|\bt_", call):
                forms.append("SELECT DISTINCT %s AS k FROM w_matrix" % call)
            for form, rule in zip(forms, ("T02", "T05")):
                result = env.translate(form, target)
                if result.ok and rule not in result.rules:
                    guard_fail.append((target, form, result.rules))
    env.check("every function of FUNCTIONS has a type after P7 or is declared UNTYPED (%d functions; new untyped: "
              "the owner needs a type rule)" % len(FUNCTIONS), not (untyped_seen - UNTYPED),
              sorted(untyped_seen - UNTYPED))
    env.check("UNTYPED holds only functions without a type after P7 (a stale entry: the function has a type now)",
              not (UNTYPED - untyped_seen), sorted(UNTYPED - untyped_seen))
    env.check("a text function in a text-rule context (= 'a', DISTINCT) is refused or gets the text rule (T02 / T05) "
              "on both targets", not guard_fail, guard_fail[:6])
    env.check("a call that reaches the target as written is NATIVE_SAME or CARRIED (with its reason) on that target",
              not passthrough, passthrough[:6])


def untyped_guard_check(env):
    for sql in GUARD_FORMS:
        for target in env.targets:
            result = env.translate(sql, target)
            env.check("guard: %s is refused (R25, the type is not known) on %s" % (sql[:70], target),
                      not result.ok and result.refusal.id == "R25" and "is not known" in result.refusal.message,
                      result.refusal or result.sql)
    for sql, mode, refusal in GUARD_CONTROLS:
        for target in env.targets:
            result = env.translate(sql, target, mode)
            ok = (not result.ok and result.refusal.id == refusal) if refusal else result.ok
            env.check("guard control: %s .. on %s %s" % (sql[:70], target, "is refused %s" % refusal if refusal
                                                         else "translates"), ok, result.refusal or result.sql)


def sequence_type_check(env):
    import sqlglot

    from tsql_translator import tsql
    from tsql_translator import tsql_base
    from tsql_translator import tsql_dialects
    from tsql_translator import tsql_expr
    node = sqlglot.parse_one("SELECT NEXT VALUE FOR dbo.seq_dml", read=tsql_dialects.TsqlX).expressions[0]
    schema = env.schema("dml", "postgres")
    rc = tsql_base.RuleContext("postgres", "read", tsql.Options(), schema)
    env.check("NEXT VALUE FOR has no type when the catalogue holds no sequence type (not the bigint guess, Q2)",
              tsql_expr.sql_type(node, rc) is None, tsql_expr.sql_type(node, rc))

    class Declared:
        sequences = {"dbo.seq_dml": "int"}
    stub = tsql_base.RuleContext("postgres", "read", tsql.Options(), Declared())
    dtype = tsql_expr.sql_type(node, stub)
    env.check("NEXT VALUE FOR has the declared type of its sequence when the catalogue holds it (schema.sequences)",
              dtype is not None and dtype.sql(dialect="tsql") == "INTEGER", dtype)


CHECKS = [owner_routing, type_owner_check, memo_validity, fixed_forms, second_pass_check, typing_cost,
          function_type_check, untyped_guard_check, sequence_type_check]
