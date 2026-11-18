"""Static checks of group GL of (levers): the run-time provenance of conversions and type
marks (``tsql_owner``, ``fn``, ``cast_to``, ``final_cast_check``, the type marks of ``sql_type``), the call-site
registry, the final-tree node-class whitelist, the internal-refusal forms, the common-idiom friction list and the
byte-equal check. The controls go through the production code: a synthetic builder is compiled as a function of a
translator module (its frames carry that module's file) and registered as a rule of the pipeline, so the check
sees what the run time sees; the scan controls feed synthetic code to the real scanner (``owner_scan``).

* ``owner_registry``: the call-site scan of every translator module (``owner_scan.scan_dir``) equals the reviewed
  registry ``tsql_owner_sites.BUILDERS`` ({kind: {site: calls}}): a new builder site, a new call in a listed site
  or a stale entry fails with the difference; the builder helpers exist; the scan is not empty.
* ``owner_wiring``: ``lower_cast`` opens the owner scope, ``fn`` and ``cast_to`` mark, ``sql_type`` asks
  ``type_owned``, ``final_cast_check`` runs the provenance and the whitelist, ``exp.Cast`` is watched and the type
  setter records; a CAST(decimal AS int) and a CAST(int AS varchar) are lowered inside the scope of their recipes
  (x05_cast_int, x09_cast_text).
* ``scanner_controls``: each shape of L1.1 (L1a .. A type mark by hand, ``own(.., tsql=)``,
  ``tsql_base.set_type``, ``fn('TO_*')``, a ``_template`` CAST, a new call in a listed function, a builder in
  ``tsql_base``, a module-level lambda, ``exp.cast``, a delegation through ``typed_null``, ``_node`` and
  ``typed_literal``, and the ``meta.update`` / ``setattr`` / conditional-class forms) added to a module text makes
  the real scan differ from the registry at the expected kind and site.
* ``runtime_controls``: the same shapes as a rule of P9 refuse the translation (R25 internal, "no owner made it");
  a builder inside an owner scope and a builder at a reviewed site translate; the base form translates.
* ``date_watch_control``: with the date class watched (``tsql_owner.watch(DateSql, KIND_DATE)``, the switch that
  the merge turns on), the D-rule texts of the reviewed sites translate and a DateSql with a CAST text at a new site
  is refused; without the watch the run time does not see that text (the registry does).
* ``type_mark_rule``: ``sql_type`` honours a ``tsql_type`` mark that a reviewed site wrote, ignores one that a new
  translator function wrote, and honours a mark that code outside the translator wrote.
* ``final_whitelist``: ``FINAL_CLASSES``, ``FINAL_FUNCTIONS`` and ``RULE_FUNCTIONS`` equal a new derivation
  (``owner_scan.classes``); a user form that no rule knows is refused with its reason (not internal): CBRT, TO_CHAR
  and an unknown function name with the SQL Server error of a name that SQL Server does not have, a T-SQL function
  that no rule knows (TYPEPROPERTY, IS_MEMBER) by the whitelist; a schema-qualified user
  function is not; a class or a name taken out of the whitelist refuses.
* ``internal_forms``: the R7 forms (TOP in a branch of a set operation of an INSERT source) translate with no
  internal refusal on both targets.
* ``ledger_controls``: the final obligation check refuses an edge with no decision and a parent obligation that
  no rule discharged (through the pipeline), an ISNULL edge whose decision is
  taken away is refused too (L1.3).
* ``common_idioms``: about 100 common T-SQL idioms (``IDIOMS``) on both targets: no internal refusal, and the
  refusals of each target within ``IDIOM_BUDGET`` (the friction count, printed with the refused idioms).
* ``byte_equal_controls``: the comparison of ``byte_equal`` (equal, different, edged) and its ledger capture
  through the pipeline
"""

import ast
import re

from sqlglot import exp

IDIOM_BUDGET = {"oracle": 0, "postgres": 0}
OWNER_NEEDLE = "no owner made it"
WHITELIST_NEEDLE = "has no rule of the translator"
NOT_SQLSERVER_NEEDLE = "SQL Server has no built-in function"
BASE_FORM = "SELECT s_int AS v FROM w_matrix"
SYNTHETIC = "x99_rule"
IDIOMS = (
    ("top n ordered", "read", "select",
     "SELECT TOP 10 order_id, order_date FROM orders ORDER BY order_date DESC, order_id"),
    ("group by having", "read", "select",
     "SELECT customer_id, COUNT(*) AS n FROM orders GROUP BY customer_id HAVING COUNT(*) > 1"),
    ("isnull text", "read", "select", "SELECT ISNULL(remarks, '') AS r FROM orders"),
    ("isnull date getdate", "read", "select", "SELECT ISNULL(due_date, GETDATE()) AS d FROM orders"),
    ("isnull date filter", "read", "select",
     "SELECT order_id FROM orders WHERE ISNULL(due_date, GETDATE()) >= GETDATE()"),
    ("coalesce number", "read", "select", "SELECT COALESCE(discount_pct, 0) AS d FROM orders"),
    ("coalesce three", "read", "select", "SELECT COALESCE(remarks, status, 'none') AS r FROM orders"),
    ("searched case", "read", "select", "SELECT CASE WHEN status = 'OPEN' THEN 1 ELSE 0 END AS o FROM orders"),
    ("simple case", "read", "select",
     "SELECT CASE status WHEN 'OPEN' THEN 'o' WHEN 'CLOSED' THEN 'c' ELSE '?' END AS s FROM orders"),
    ("iif", "read", "select", "SELECT IIF(qty > 10, 'big', 'small') AS s FROM order_lines"),
    ("nullif divisor", "read", "select", "SELECT line_amount / NULLIF(qty, 0) AS p FROM order_lines"),
    ("convert style 120", "read", "dates", "SELECT CONVERT(varchar(10), order_date, 120) AS d FROM orders"),
    ("convert style 103", "read", "dates", "SELECT CONVERT(varchar(10), order_date, 103) AS d FROM orders"),
    ("convert style 121", "read", "dates", "SELECT CONVERT(varchar(23), ordered_at, 121) AS t FROM orders"),
    ("cast datetime to date", "read", "dates", "SELECT CAST(order_date AS date) AS d FROM orders"),
    ("cast getdate to date", "read", "dates", "SELECT CAST(GETDATE() AS date) AS today"),
    ("dateadd day", "read", "dates", "SELECT DATEADD(day, 7, order_date) AS d FROM orders"),
    ("datediff day", "read", "dates", "SELECT DATEDIFF(day, order_date, GETDATE()) AS n FROM orders"),
    ("datediff month", "read", "dates", "SELECT DATEDIFF(month, due_date, order_date) AS m FROM orders"),
    ("year month group", "read", "dates", "SELECT YEAR(order_date) AS y, MONTH(order_date) AS m, COUNT(*) AS n "
                                          "FROM orders GROUP BY YEAR(order_date), MONTH(order_date)"),
    ("datepart weekday", "read", "dates", "SELECT DATEPART(weekday, order_date) AS w FROM orders"),
    ("datename month", "read", "dates", "SELECT DATENAME(month, order_date) AS m FROM orders"),
    ("eomonth", "read", "dates", "SELECT EOMONTH(order_date) AS e FROM orders"),
    ("datefromparts", "read", "dates", "SELECT DATEFROMPARTS(2024, 1, 31) AS d"),
    ("sysdatetime", "read", "dates", "SELECT SYSDATETIME() AS t"),
    ("getdate", "read", "dates", "SELECT GETDATE() AS now"),
    ("date range literal", "read", "dates",
     "SELECT order_id FROM orders WHERE order_date BETWEEN '2024-01-01' AND '2024-12-31'"),
    ("date compact literal", "read", "dates", "SELECT order_id FROM orders WHERE order_date >= '20240101'"),
    ("due after now", "read", "dates", "SELECT order_id FROM orders WHERE due_date >= GETDATE()"),
    ("format number", "read", "funcs", "SELECT FORMAT(total_amount, 'N2') AS t FROM orders"),
    ("cast money decimal", "read", "funcs", "SELECT CAST(total_amount AS decimal(12,2)) AS t FROM orders"),
    ("cast int text plus", "read", "funcs", "SELECT CAST(qty AS varchar(10)) + ' pcs' AS q FROM order_lines"),
    ("text plus column", "read", "funcs", "SELECT 'Order ' + order_no AS t FROM orders"),
    ("concat mixed", "read", "funcs", "SELECT CONCAT(order_no, '-', customer_id) AS t FROM orders"),
    ("left", "read", "funcs", "SELECT LEFT(name, 3) AS n FROM customers"),
    ("len", "read", "funcs", "SELECT LEN(name) AS l FROM customers"),
    ("trim upper", "read", "funcs", "SELECT UPPER(LTRIM(RTRIM(city))) AS c FROM customers"),
    ("replace", "read", "funcs", "SELECT REPLACE(email, '@', ' at ') AS e FROM customers"),
    ("substring", "read", "funcs", "SELECT SUBSTRING(code, 2, 3) AS c FROM customers"),
    ("charindex", "read", "funcs", "SELECT CHARINDEX('@', email) AS p FROM customers"),
    ("like prefix", "read", "select", "SELECT name FROM customers WHERE name LIKE 'A%'"),
    ("in list", "read", "select", "SELECT customer_id FROM customers WHERE customer_id IN (1, 2, 3)"),
    ("join", "read", "select",
     "SELECT o.order_id, c.name FROM orders o JOIN customers c ON c.customer_id = o.customer_id"),
    ("anti join", "read", "select", "SELECT o.order_id FROM orders o LEFT JOIN customers c ON c.customer_id = "
                                    "o.customer_id WHERE c.customer_id IS NULL"),
    ("row_number", "read", "query", "SELECT ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY order_date DESC, "
                                    "order_id) AS rn, order_id FROM orders"),
    ("cte filter", "read", "query", "WITH t AS (SELECT customer_id, SUM(total_amount) AS s FROM orders GROUP BY "
                                    "customer_id) SELECT customer_id, s FROM t WHERE s > 100"),
    ("derived table", "read", "query",
     "SELECT x.order_id FROM (SELECT order_id, total_amount FROM orders) x WHERE x.total_amount > 10"),
    ("sum avg", "read", "funcs", "SELECT SUM(line_amount) AS s, AVG(unit_price) AS a FROM order_lines"),
    ("avg cast float", "read", "funcs", "SELECT AVG(CAST(qty AS float)) AS a FROM order_lines"),
    ("round", "read", "funcs", "SELECT ROUND(unit_price, 2) AS p FROM products"),
    ("ceiling floor", "read", "funcs", "SELECT CEILING(weight_kg) AS w, FLOOR(weight_kg) AS f FROM products"),
    ("abs", "read", "funcs", "SELECT ABS(discount) AS d FROM order_lines"),
    ("product", "read", "funcs", "SELECT qty * unit_price AS v FROM order_lines"),
    ("int division", "read", "funcs", "SELECT qty / 2 AS h FROM order_lines"),
    ("distinct", "read", "select", "SELECT DISTINCT city FROM customers"),
    ("string_agg", "read", "funcs", "SELECT city, STRING_AGG(name, ', ') AS names FROM customers GROUP BY city"),
    ("exists", "read", "select", "SELECT c.customer_id FROM customers c WHERE EXISTS (SELECT 1 FROM orders o WHERE "
                                 "o.customer_id = c.customer_id)"),
    ("not in subquery", "read", "select",
     "SELECT customer_id FROM customers WHERE customer_id NOT IN (SELECT customer_id FROM orders)"),
    ("try_cast text int", "read", "funcs", "SELECT TRY_CAST(order_no AS int) AS n FROM orders"),
    ("isnumeric", "read", "funcs", "SELECT order_no FROM orders WHERE ISNUMERIC(order_no) = 1"),
    ("newid", "read", "funcs", "SELECT NEWID() AS g"),
    ("guid compare", "read", "select",
     "SELECT customer_id FROM customers WHERE customer_guid = '6F9619FF-8B86-D011-B42D-00C04FC964FF'"),
    ("bit filter", "read", "select", "SELECT customer_id FROM customers WHERE is_active = 1"),
    ("count distinct", "read", "select", "SELECT COUNT(DISTINCT customer_id) AS n FROM orders"),
    ("max date", "read", "select", "SELECT MAX(order_date) AS m FROM orders"),
    ("offset fetch", "read", "query",
     "SELECT order_id FROM orders ORDER BY order_id OFFSET 10 ROWS FETCH NEXT 10 ROWS ONLY"),
    ("union", "read", "query", "SELECT customer_id FROM orders UNION SELECT customer_id FROM customers"),
    ("union all", "read", "query", "SELECT customer_id FROM orders UNION ALL SELECT customer_id FROM customers"),
    ("and or", "read", "select",
     "SELECT order_id FROM orders WHERE status <> 'X' AND (total_amount > 100 OR is_priority = 1)"),
    ("cast decimal text", "read", "funcs", "SELECT CAST(unit_price AS varchar(20)) AS p FROM products"),
    ("str", "read", "funcs", "SELECT STR(rating, 10, 2) AS r FROM products"),
    ("zero pad replicate", "read", "funcs", "SELECT REPLICATE('0', 5 - LEN(CAST(product_id AS varchar(5)))) + "
                                            "CAST(product_id AS varchar(5)) AS c FROM products"),
    ("zero pad right", "read", "funcs",
     "SELECT RIGHT('00000' + CAST(product_id AS varchar(5)), 5) AS c FROM products"),
    ("patindex", "read", "funcs", "SELECT PATINDEX('%[0-9]%', sku) AS p FROM products"),
    ("date variable", "read", "dates",
     "DECLARE @d date = '2024-01-01'; SELECT order_id FROM orders WHERE order_date >= @d"),
    ("top variable", "read", "query",
     "DECLARE @n int = 5; SELECT TOP (@n) order_id FROM orders ORDER BY order_id"),
    ("cross apply top", "read", "query",
     "SELECT o.order_id, x.line_no FROM orders o CROSS APPLY (SELECT TOP 1 line_no FROM order_lines l "
     "WHERE l.order_id = o.order_id ORDER BY line_no) x"),
    ("string_split", "read", "funcs", "SELECT value FROM STRING_SPLIT('a,b,c', ',')"),
    ("lag", "read", "query", "SELECT LAG(total_amount) OVER (ORDER BY order_id) AS p FROM orders"),
    ("window sum", "read", "query", "SELECT SUM(total_amount) OVER (PARTITION BY customer_id) AS s FROM orders"),
    ("cast bit int", "read", "funcs", "SELECT CAST(is_priority AS int) AS p FROM orders"),
    ("isnull cast text", "read", "funcs", "SELECT ISNULL(CAST(qty AS varchar(10)), 'n/a') AS q FROM order_lines"),
    ("sum case", "read", "funcs",
     "SELECT SUM(CASE WHEN status = 'OPEN' THEN total_amount ELSE 0 END) AS s FROM orders"),
    ("insert values", "write", "dml", "INSERT INTO m_target (id, val, qty) VALUES (1, 'a', 2)"),
    ("insert rows", "write", "dml", "INSERT INTO m_target (id, val, qty) VALUES (1, 'a', 1), (2, 'b', 2)"),
    ("insert select", "write", "dml", "INSERT INTO m_target (id, val, qty) SELECT id, val, qty FROM m_source"),
    ("insert select top", "write", "dml",
     "INSERT INTO m_target (id, val, qty) SELECT TOP 3 id, val, qty FROM m_source ORDER BY id"),
    ("update plus", "write", "dml", "UPDATE m_target SET qty = qty + 1 WHERE id = 1"),
    ("update from join", "write", "dml",
     "UPDATE t SET t.val = s.val FROM m_target t JOIN m_source s ON s.id = t.id"),
    ("delete where", "write", "dml", "DELETE FROM m_target WHERE id = 1"),
    ("delete not exists", "write", "dml", "DELETE o FROM orders o WHERE NOT EXISTS (SELECT 1 FROM order_lines l "
                                          "WHERE l.order_id = o.order_id)"),
    ("merge", "write", "dml", "MERGE m_target AS t USING m_source AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET "
                              "t.val = s.val WHEN NOT MATCHED THEN INSERT (id, val, qty) VALUES (s.id, s.val, s.qty);"),
    ("insert getdate", "write", "dml", "INSERT INTO w_matrix (id, t_dtm) VALUES (9, GETDATE())"),
    ("insert int into text", "write", "dml", "INSERT INTO w_matrix (id, t_vc40) VALUES (9, 123)"),
    ("insert text into int", "write", "dml", "INSERT INTO w_matrix (id, t_int) VALUES (9, '42')"),
    ("update decimal", "write", "dml", "UPDATE w_matrix SET t_dec = 1.2345 WHERE id = 1"),
    ("insert date text", "write", "dml", "INSERT INTO w_matrix (id, t_date) VALUES (9, '2024-02-29')"),
    ("update bit", "write", "dml", "UPDATE w_matrix SET t_bit = 1 WHERE id = 1"),
    ("insert identity", "write", "dml", "INSERT INTO t_ident (name, qty) VALUES ('x', 1)"),
    ("insert money", "write", "dml", "INSERT INTO w_matrix (id, t_mon) VALUES (9, 12.5)"),
    ("update status by date", "write", "dml", "UPDATE orders SET status = 'CLOSED' WHERE due_date < GETDATE()"),
    ("dateadd getdate filter", "read", "select",
     "SELECT order_id FROM orders WHERE order_date >= DATEADD(day, -30, GETDATE())"),
    ("getdate minus days", "read", "select", "SELECT order_id FROM orders WHERE order_date >= GETDATE() - 7"),
    ("dateadd datediff day start", "read", "select",
     "SELECT order_id FROM orders WHERE order_date >= DATEADD(day, DATEDIFF(day, 0, GETDATE()), 0)"),
    ("update dateadd getdate", "write", "dml",
     "UPDATE orders SET status = 'OLD' WHERE order_date < DATEADD(year, -1, GETDATE())"),
    ("delete dateadd getdate", "write", "dml", "DELETE FROM orders WHERE order_date < DATEADD(year, -5, GETDATE())"),
    ("isnull dateadd getdate", "read", "select",
     "SELECT order_id FROM orders WHERE ISNULL(due_date, DATEADD(day, 1, GETDATE())) > GETDATE()"),
    ("str compare", "read", "select", "SELECT customer_id FROM customers WHERE code = STR(customer_id)"),
    ("format date compare", "read", "select",
     "SELECT customer_id FROM customers WHERE FORMAT(created_at, 'yyyyMMdd') = '20240229'"),
    ("datalength compare", "read", "select", "SELECT customer_id FROM customers WHERE DATALENGTH(name) > 10"),
    ("datename compare", "read", "select",
     "SELECT customer_id FROM customers WHERE DATENAME(month, created_at) = 'February'"),
    ("patindex compare", "read", "select", "SELECT customer_id FROM customers WHERE PATINDEX('%a%', name) > 0"),
)
R7_FORMS = (
    "INSERT INTO m_target (id, val) SELECT TOP 3 id, val FROM m_source UNION ALL SELECT id + 100, val FROM m_source",
    "INSERT INTO m_target (id, val) SELECT TOP 3 id, val FROM m_source UNION SELECT id + 100, val FROM m_source",
    "INSERT INTO t_ident (name, qty) SELECT TOP 2 val, qty FROM m_source UNION ALL SELECT val, qty FROM m_source",
    "INSERT INTO m_target (id, val) SELECT id, val FROM m_source UNION ALL SELECT TOP 3 id + 100, val FROM m_source",
    "INSERT INTO m_target (id, val) SELECT TOP 3 id, val FROM m_source ORDER BY id",
)
RUNTIME_SHAPES = (
    ("a type mark written by hand", "tsql_expr.py",
     "def x99_rule(node, rc):\n    new = exp.Paren(this=node.copy())\n    new.type = build_type('int')\n"
     "    new.meta['tsql_type'] = True\n    return new\n"),
    ("L1b own(.., tsql=..)", "tsql_expr.py",
     "def x99_rule(node, rc):\n    return own(exp.Paren(this=node.copy()), 'X99', tsql='int')\n"),
    ("L1c tsql_base.set_type", "tsql_expr.py",
     "from tsql_translator import tsql_base\n\ndef x99_rule(node, rc):\n    return tsql_base.set_type(exp.Paren(this=node.copy()), "
     "'int')\n"),
    ("L1d fn('TO_NUMBER')", "tsql_expr.py", "def x99_rule(node, rc):\n    return fn('TO_NUMBER', node.copy())\n"),
    ("L1d fn('TO_CHAR') with a mask", "tsql_expr.py",
     "def x99_rule(node, rc):\n    return fn('TO_CHAR', node.copy(), lit('FM9990.00'))\n"),
    ("a _template CAST", "tsql_query.py",
     "def x99_rule(node, rc):\n    return _template('CAST(p__x AS NUMERIC(10, 2))', rc, p__x=node.copy())\n"),
    ("an exp.Cast builder in tsql_base", "tsql_base.py",
     "def x99_rule(node, rc):\n    return exp.Cast(this=node.copy(), to=exp.DataType.build('INT'))\n"),
    ("a module-level lambda", "tsql_expr.py",
     "x99_build = lambda node: exp.Cast(this=node, to=exp.DataType.build('INT'))\n\n"
     "def x99_rule(node, rc):\n    return x99_build(node.copy())\n"),
    ("L1i exp.cast", "tsql_expr.py", "def x99_rule(node, rc):\n    return exp.cast(node.copy(), 'INT')\n"),
    ("a delegation through typed_null", "tsql_expr.py",
     "def x99_rule(node, rc):\n    return typed_null(rc, 'decimal(7,2)')\n"),
    ("a delegation through _node", "tsql_dates.py",
     "def x99_rule(node, rc):\n    return _node(['CAST(', node.copy(), ' AS NUMERIC(7, 2))'], 'decimal(7,2)')\n"),
    ("a delegation through typed_literal", "tsql_expr.py",
     "from tsql_translator import tsql_literals\n\ndef x99_rule(node, rc):\n    return tsql_literals.typed_literal('DATE', '2024-01-01', "
     "'int')\n"),
    ("a class chosen by an expression", "tsql_expr.py",
     "def x99_rule(node, rc):\n    return (exp.TryCast if rc.oracle else exp.Cast)(this=node.copy(), "
     "to=exp.DataType.build('INT'))\n"),
)
SCAN_SHAPES = (
    ("a type mark written by hand", "tsql_expr.py", "def x99_new(n):\n    n.type = build_type('int')\n"
     "    n.meta['tsql_type'] = True\n", "type", "tsql_expr.py:x99_new"),
    ("L1b own(.., tsql=..)", "tsql_expr.py", "def x99_new(n):\n    return own(n, 'X99', tsql='int')\n", "type",
     "tsql_expr.py:x99_new"),
    ("L1c tsql_base.set_type", "tsql_query.py", "def x99_new(n):\n    return tsql_base.set_type(n, 'int')\n", "type",
     "tsql_query.py:x99_new"),
    ("L1d fn('TO_NUMBER')", "tsql_expr.py", "def x99_new(n):\n    return own(fn('TO_NUMBER', n))\n", "fn:TO_NUMBER",
     "tsql_expr.py:x99_new"),
    ("L1d fn('TO_CHAR', .., mask)", "tsql_expr.py", "def x99_new(n):\n    return fn('TO_CHAR', n, lit('FM9990.00'))\n",
     "fn:TO_CHAR", "tsql_expr.py:x99_new"),
    ("L1d fn of a computed name", "tsql_expr.py", "def x99_new(n, k):\n    return fn('TO_' + k, n)\n", "fn:*",
     "tsql_expr.py:x99_new"),
    ("L1e _template('CAST(..)')", "tsql_query.py",
     "def x99_new(n, rc):\n    return _template('CAST(p__x AS NUMERIC(10, 2))', rc, p__x=n)\n", "cast",
     "tsql_query.py:x99_new"),
    ("an exp.Cast builder in tsql_base", "tsql_base.py",
     "def x99_new(n):\n    return exp.Cast(this=n, to=None)\n", "cast", "tsql_base.py:x99_new"),
    ("a module-level lambda", "tsql_expr.py", "x99_new = lambda n: exp.Cast(this=n, to=None)\n", "cast",
     "tsql_expr.py:<module>"),
    ("a module-level set_type", "tsql_dml.py", "X99 = set_type(exp.Null(), 'int')\n", "type",
     "tsql_dml.py:<module>"),
    ("L1i exp.cast", "tsql_expr.py", "def x99_new(n):\n    return exp.cast(n, 'INT')\n", "cast",
     "tsql_expr.py:x99_new"),
    ("L1l typed_null", "tsql_dml.py", "def x99_new(rc):\n    return typed_null(rc, 'decimal(7,2)')\n", "cast",
     "tsql_dml.py:x99_new"),
    ("L1l _node with a CAST text", "tsql_expr.py",
     "def x99_new(x):\n    return tsql_dates._node(['CAST(', x, ' AS NUMERIC(7, 2))'], 'decimal(7,2)')\n", "text",
     "tsql_expr.py:x99_new"),
    ("L1l typed_literal with a type", "tsql_query.py",
     "def x99_new():\n    return tsql_literals.typed_literal('DATE', '2024-01-01', tsql_type='int')\n", "type",
     "tsql_query.py:x99_new"),
    ("meta.update({'tsql_type': ..})", "tsql_expr.py", "def x99_new(n):\n    n.meta.update({'tsql_type': True})\n",
     "type", "tsql_expr.py:x99_new"),
    ("meta.setdefault('tsql_type', ..)", "tsql_expr.py",
     "def x99_new(n):\n    n.meta.setdefault('tsql_type', True)\n", "type", "tsql_expr.py:x99_new"),
    ("setattr(n, 'type', ..)", "tsql_expr.py", "def x99_new(n, t):\n    setattr(n, 'type', t)\n", "type",
     "tsql_expr.py:x99_new"),
    ("a tuple store to .type", "tsql_expr.py", "def x99_new(a, b, t):\n    a.type, b.x = t, 1\n", "type",
     "tsql_expr.py:x99_new"),
    ("a class chosen by an expression", "tsql_expr.py",
     "def x99_new(n, safe):\n    return (exp.TryCast if safe else exp.Cast)(this=n, to=None)\n", "cast",
     "tsql_expr.py:x99_new"),
    ("a method of a new class", "tsql_names.py",
     "class X99:\n    def build(self, n):\n        return exp.Cast(this=n, to=None)\n", "cast", "tsql_names.py:X99"),
    ("a new module", "tsql_x99.py", "def x99_new(n):\n    return cast_to(n, 'int', None)\n", "cast",
     "tsql_x99.py:x99_new"),
)
L1F_SOURCE = "    own(exp.Cast(this=node, to=None), 'X99', 'decimal(7,2)')\n"


def _refused(result, needle=None):
    return result is not None and not result.ok and result.refusal.id == "R25" and (
        needle is None or needle in result.refusal.message)


def _internal(result):
    import check_tsql
    return check_tsql.internal_refusal(result) is not None


def _scan():
    from static_checks import owner_scan
    return owner_scan


def owner_registry(env):
    from tsql_translator import tsql_owner
    from tsql_translator import tsql_owner_sites
    owner_scan = _scan()
    found = owner_scan.scan_dir(env.tool_dir)
    changes = owner_scan.difference(found, tsql_owner_sites.BUILDERS)
    env.check("the call-site scan of the translator modules equals the reviewed registry tsql_owner_sites.BUILDERS "
              "(%d sites; a new site, a new call in a listed site or a stale entry: review it and run owner_scan.py "
              "--write)" % sum(len(v) for v in found.values()), not changes,
              ["%s %s %d->%d" % c for c in changes[:12]])
    env.check("the registry is the one that the run time reads (tsql_owner.BUILDERS is tsql_owner_sites.BUILDERS)",
              tsql_owner.BUILDERS is tsql_owner_sites.BUILDERS)
    sizes = {kind: len(found.get(kind, ())) for kind in ("cast", "type", "date", "text")}
    env.check("the scan finds the builders of today (cast, type, date and text sites; an empty scan is no proof): %s"
              % sizes, all(sizes[k] >= 10 for k in sizes) and any(k.startswith("fn:") for k in found), sizes)
    missing = sorted("%s:%s" % helper for helper in tsql_owner.HELPERS
                     if env.function(helper[0], helper[1]) is None)
    env.check("each builder helper of tsql_owner.HELPERS exists (a renamed helper would hide its callers)",
              not missing, missing)
    modules = set(owner_scan.module_files(env.tool_dir))
    env.check("the scan reads the modules and module-level code (tsql_edges.py, tsql_binding.py)",
              {"tsql_edges.py", "tsql_binding.py"} <= modules and "tsql_owner.py" not in modules, sorted(modules))


def _calls_attr(function, module, name):
    return function is not None and any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == name
        and isinstance(n.func.value, ast.Name) and n.func.value.id == module for n in ast.walk(function))


def owner_wiring(env):
    from tsql_translator import tsql_expr
    from tsql_translator import tsql_owner
    lower = env.function("tsql_expr.py", "lower_cast")
    scoped = lower is not None and any(
        isinstance(n, ast.With) and any(_calls_attr(item.context_expr, "tsql_owner", "owner_scope")
                                        or (isinstance(item.context_expr, ast.Call)
                                            and isinstance(item.context_expr.func, ast.Attribute)
                                            and item.context_expr.func.attr == "owner_scope")
                                        for item in n.items) for n in ast.walk(lower))
    env.check("lower_cast runs the lowering of the conversion table inside tsql_owner.owner_scope", scoped)
    env.check("fn and cast_to mark their builds (tsql_owner.mark)", _calls_attr(env.function(
        "tsql_expr.py", "fn"), "tsql_owner", "mark") and _calls_attr(env.function("tsql_expr.py", "cast_to"),
                                                                     "tsql_owner", "mark"))
    env.check("sql_type asks tsql_owner.type_owned before it honours a tsql_type mark, and records an unowned one",
              _calls_attr(env.function("tsql_expr.py", "sql_type"), "tsql_owner", "type_owned")
              and _calls_attr(env.function("tsql_expr.py", "sql_type"), "tsql_owner", "unowned"))
    check = env.function("tsql_expr.py", "final_cast_check")
    names = {n.func.id for n in ast.walk(check) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)} \
        if check is not None else set()
    env.check("final_cast_check runs the provenance and the whitelist on every node of the final tree",
              {"_final_owner", "_final_class", "_user_node"} <= names, sorted(names))
    env.check("exp.Cast is watched (its subclass exp.TryCast too) and the setter of Expression.type records the site",
              tsql_owner.watched(exp.TryCast(this=exp.Null(), to=exp.DataType.build("INT"))) == tsql_owner.KIND_CAST
              and getattr(exp.Expression.__dict__["type"].fset, "tsql_owner_property", None) is not None)
    held = {}
    original = tsql_expr.final_cast_check

    def capture(root, rc):
        held["root"] = root
        return original(root, rc)
    try:
        tsql_expr.final_cast_check = capture
        for text, recipe in (("SELECT CAST(s_dec AS int) AS v FROM w_matrix", "x05_cast_int"),
                             ("SELECT CAST(s_int AS varchar(10)) AS v FROM w_matrix", "x09_cast_text")):
            for target in env.targets:
                held.clear()
                result = env.translate(text, target)
                scopes = {tsql_owner.provenance(n)[0] for n in held["root"].walk()
                          if tsql_owner.provenance(n) is not None} if "root" in held else set()
                env.check("a lowering of the conversion owner builds inside its scope on %s (%s: the marks of the "
                          "recipe %s)" % (target, text, recipe), result.ok and recipe in scopes,
                          (result.refusal, sorted(map(str, scopes))))
    finally:
        tsql_expr.final_cast_check = original


def scanner_controls(env):
    from tsql_translator import tsql_owner_sites
    owner_scan = _scan()
    base = {name: env.source(name) for name in owner_scan.module_files(env.tool_dir)}
    for label, file_name, source, kind, site in SCAN_SHAPES:
        sources = dict(base)
        sources[file_name] = sources.get(file_name, "") + "\n\n" + source
        changes = owner_scan.difference(owner_scan.scan(sources), tsql_owner_sites.BUILDERS)
        env.check("scan control %s: the real scan finds a new %s site %s" % (label, kind, site),
                  any(c[0] == kind and c[1] == site and c[3] > c[2] for c in changes), changes[:4])
    sources = dict(base)
    text = sources["tsql_expr.py"]
    anchor = re.search(r"\ndef to_number\(node, num_kind, num_type, rc\):\n(    \"\"\".*?\"\"\"\n)", text, re.S)
    if anchor is not None:
        sources["tsql_expr.py"] = text[:anchor.end()] + L1F_SOURCE + text[anchor.end():]
    changes = owner_scan.difference(owner_scan.scan(sources), tsql_owner_sites.BUILDERS)
    env.check("scan control L1f: a new own(exp.Cast(..)) inside the listed to_number raises its counts (cast and "
              "type of tsql_expr.py:to_number)", anchor is not None and {c[0] for c in changes
                                                                       if c[1] == "tsql_expr.py:to_number"
                                                                       and c[3] > c[2]} >= {"cast", "type"},
              changes[:4])
    helper = [c for c in owner_scan.difference(owner_scan.scan({"tsql_expr.py": "def own(n):\n    set_type(n, 1)\n"
                                                                                  "\n\ndef x99(n):\n    own(n)\n"}),
                                               {}) if c[0] == "type"]
    env.check("scan control: a call inside a builder helper counts at its caller, as the run time does (own with no "
              "type is no type write)", helper == [], helper)


def _module_namespace(file_name):
    import importlib
    module = importlib.import_module("tsql_translator." + file_name[:-3])
    return dict(module.__dict__), module.__file__


def _synthetic(file_name, source):
    namespace, path = _module_namespace(file_name)
    exec(compile(source, path, "exec"), namespace)
    return namespace[SYNTHETIC]


def _with_rule(env, builder, text=BASE_FORM, target="oracle", mode="read", category="dml"):
    from tsql_translator import tsql
    from tsql_translator.tsql_base import Rule

    def rule(node, rc):
        if node.name != "s_int" or node.meta_get("tsql_raw") or node.meta_get("nid") is None:
            return None
        return builder(node, rc)
    entry = Rule("X99", rule, nodes=(exp.Column,))
    tsql.P9_RULES.append(entry)
    try:
        return env.translate(text, target, mode=mode, category=category)
    finally:
        tsql.P9_RULES.remove(entry)


def runtime_controls(env):
    from tsql_translator import tsql_owner
    for target in env.targets:
        result = env.translate(BASE_FORM, target)
        env.check("runtime control base: %s translates on %s" % (BASE_FORM, target), result.ok, result.refusal)
    for label, file_name, source in RUNTIME_SHAPES:
        builder = _synthetic(file_name, source)
        for target in env.targets:
            result = _with_rule(env, builder, target=target)
            env.check("runtime control %s (%s:%s) is refused on %s (R25 internal: %s)" % (
                label, file_name, SYNTHETIC, target, OWNER_NEEDLE),
                _refused(result, OWNER_NEEDLE) and _internal(result), result.refusal or result.sql)
    source = ("from tsql_translator import tsql_owner\n\ndef x99_rule(node, rc):\n    with tsql_owner.owner_scope('x05_cast_int'):\n"
              "        return own(fn('TO_NUMBER', exp.Cast(this=node.copy(), to=exp.DataType.build('INT'))), 'X99', "
              "'int')\n")
    builder = _synthetic("tsql_expr.py", source)
    for target in env.targets:
        result = _with_rule(env, builder, target=target)
        env.check("runtime control: the same builders inside an owner scope translate on %s" % target, result.ok,
                  result.refusal)
    builder = _synthetic("tsql_expr.py", "def x99_rule(node, rc):\n    return exp.Cast(this=node.copy(), "
                                         "to=exp.DataType.build('INT'))\n")
    saved = tsql_owner.BUILDERS
    try:
        reviewed = dict(saved)
        reviewed["cast"] = dict(saved.get("cast", {}), **{"tsql_expr.py:%s" % SYNTHETIC: 1})
        tsql_owner.BUILDERS = reviewed
        for target in env.targets:
            result = _with_rule(env, builder, target=target)
            env.check("runtime control: a CAST at a reviewed site (listed in BUILDERS) translates on %s" % target,
                      result.ok, result.refusal)
    finally:
        tsql_owner.BUILDERS = saved
    for target in env.targets:
        result = _with_rule(env, builder, target=target)
        env.check("runtime control: the same CAST at an unlisted site is refused on %s (the patch was restored)"
                  % target, _refused(result, OWNER_NEEDLE), result.refusal or result.sql)


DATE_FORMS = ("SELECT CONVERT(varchar(10), order_date, 120) AS d FROM orders",
              "SELECT DATEADD(day, 7, order_date) AS d FROM orders",
              "SELECT DATEDIFF(day, order_date, GETDATE()) AS n FROM orders",
              "SELECT CAST(ordered_at AS time) AS t FROM orders")


def date_watch_control(env):
    from tsql_translator import tsql_dates
    from tsql_translator import tsql_owner
    builder = _synthetic("tsql_dates.py", "def x99_rule(node, rc):\n    return _node(['CAST(', node.copy(), "
                                          "' AS NUMERIC(7, 2))'])\n")
    watched = tsql_owner.watched(tsql_dates.DateSql(this="x")) == tsql_owner.KIND_DATE
    try:
        if not watched:
            tsql_owner.watch(tsql_dates.DateSql, tsql_owner.KIND_DATE)
        for text in DATE_FORMS:
            for target in env.targets:
                result = env.translate(text, target, category="dates")
                env.check("date watch: %s translates on %s with the date class watched (the D rules build at "
                          "reviewed sites)" % (text, target), result.ok, result.refusal)
        for target in env.targets:
            result = _with_rule(env, builder, target=target)
            env.check("date watch: a DateSql with a CAST text at a new site (tsql_dates.py:%s) is refused on %s (R25 "
                      "internal: %s)" % (SYNTHETIC, target, OWNER_NEEDLE),
                      _refused(result, OWNER_NEEDLE) and _internal(result), result.refusal or result.sql)
    finally:
        if not watched:
            tsql_owner.unwatch(tsql_dates.DateSql)
    restored = tsql_owner.watched(tsql_dates.DateSql(this="x")) == (tsql_owner.KIND_DATE if watched else None)
    env.check("date watch: the watch of the date class is as it was (%s)" % ("on" if watched else "off"), restored)
    if not watched:
        for target in env.targets:
            result = _with_rule(env, builder, target=target)
            env.check("date watch off: the run time does not see the DateSql text on %s (the call-site registry does: "
                      "scan control 'L1l _node with a CAST text')" % target, not _refused(result, OWNER_NEEDLE),
                      result.refusal)


def type_mark_rule(env):
    from tsql_translator import tsql_expr
    from tsql_translator import tsql_owner
    from tsql_translator.tsql_base import build_type, set_type
    int_type = build_type("int")
    writer = _synthetic("tsql_expr.py", "def x99_rule(node, rc=None):\n    node.type = build_type('int')\n"
                                        "    node.meta['tsql_type'] = True\n    return node\n")

    def text(dtype):
        return dtype.sql(dialect="tsql").lower() if dtype is not None else None
    node = writer(exp.Paren(this=exp.Literal.string("abc")), None)
    env.check("sql_type ignores a tsql_type mark that a new translator function wrote (the type of '(abc)' stays "
              "varchar(3), not int)", text(tsql_expr.sql_type(node)) == "varchar(3)", text(tsql_expr.sql_type(node)))
    saved = tsql_owner.BUILDERS
    try:
        tsql_owner.BUILDERS = dict(saved, type=dict(saved.get("type", {}), **{"tsql_expr.py:%s" % SYNTHETIC: 1}))
        node = writer(exp.Paren(this=exp.Literal.string("abc")), None)
        env.check("sql_type honours the same mark when its site is reviewed (int)",
                  text(tsql_expr.sql_type(node)) == text(int_type), text(tsql_expr.sql_type(node)))
    finally:
        tsql_owner.BUILDERS = saved
    node = set_type(exp.Paren(this=exp.Literal.string("abc")), "int")
    env.check("sql_type honours a mark that code outside the translator modules wrote (a tool or a check: int)",
              text(tsql_expr.sql_type(node)) == text(int_type) and tsql_owner.type_provenance(node) == (None, None),
              (text(tsql_expr.sql_type(node)), tsql_owner.type_provenance(node)))
    copy = writer(exp.Paren(this=exp.Literal.string("abc")), None).copy()
    env.check("a copy keeps the provenance of the type write (node.copy copies meta)",
              tsql_owner.type_provenance(copy) == (None, "tsql_expr.py:%s" % SYNTHETIC),
              tsql_owner.type_provenance(copy))


def final_whitelist(env):
    from tsql_translator import tsql_owner
    from tsql_translator import tsql_owner_sites
    owner_scan = _scan()
    final_classes, final_functions, rule_functions = owner_scan.classes(env.tool_dir)
    for name, now, frozen in (("FINAL_CLASSES", final_classes, tsql_owner_sites.FINAL_CLASSES),
                              ("FINAL_FUNCTIONS", final_functions, tsql_owner_sites.FINAL_FUNCTIONS),
                              ("RULE_FUNCTIONS", rule_functions, getattr(tsql_owner_sites, "RULE_FUNCTIONS", {}))):
        diff = {t: (sorted(set(now[t]) - set(frozen.get(t, ()))), sorted(set(frozen.get(t, ())) - set(now[t])))
                for t in now if set(now[t]) != set(frozen.get(t, ()))}
        env.check("the whitelist %s equals a new derivation (corpus parse, GA catalogue, translator names; else run "
                  "owner_scan.py --write and review it)" % name, not diff, diff)
    for text in ("SELECT CBRT(f) AS r FROM ff", "SELECT TO_CHAR(n) AS r FROM fs", "SELECT FOO_BAR(n) AS r FROM fs"):
        for target in env.targets:
            result = env.translate(text, target, category="funcs")
            env.check("whitelist: %s is refused on %s with its reason (not internal; a name that "
                      "SQL Server does not have is refused with its SQL Server error)" % (text, target),
                      _refused(result, NOT_SQLSERVER_NEEDLE) and not _internal(result), result.refusal or result.sql)
    for text in ("SELECT TYPEPROPERTY('int', 'Precision') AS r FROM fs", "SELECT IS_MEMBER('db_owner') AS r FROM fs"):
        for target in env.targets:
            result = env.translate(text, target, category="funcs")
            env.check("whitelist: the T-SQL function %s that no rule knows is refused on %s with its reason (not "
                      "internal)" % (text, target), _refused(result, WHITELIST_NEEDLE) and not _internal(result),
                      result.refusal or result.sql)
    for target in env.targets:
        result = env.translate("SELECT dbo.FOO_BAR(n) AS r FROM fs", target, category="funcs")
        env.check("whitelist: a schema-qualified user function is not refused by the whitelist on %s" % target,
                  not _refused(result, WHITELIST_NEEDLE) and not _refused(result, NOT_SQLSERVER_NEEDLE),
                  result.refusal)
    saved = tsql_owner.FINAL_CLASSES
    try:
        tsql_owner.FINAL_CLASSES = {t: frozenset(v - {"Sqrt"}) for t, v in saved.items()}
        for target in env.targets:
            result = env.translate("SELECT SQRT(f) AS r FROM ff", target, category="funcs")
            env.check("whitelist control: with Sqrt out of the class whitelist SQRT is refused on %s" % target,
                      _refused(result, WHITELIST_NEEDLE), result.refusal or result.sql)
    finally:
        tsql_owner.FINAL_CLASSES = saved
    for target in env.targets:
        result = env.translate("SELECT SQRT(f) AS r FROM ff", target, category="funcs")
        env.check("whitelist control: SQRT translates on %s with the reviewed whitelist" % target, result.ok,
                  result.refusal)


def internal_forms(env):
    for text in R7_FORMS:
        for target in env.targets:
            result = env.translate(text, target, mode="write")
            env.check("internal-refusal check: %s .. translates on %s with no internal refusal" % (text[:70], target),
                      result.ok and not _internal(result), result.refusal or "ok")


def ledger_controls(env):
    from tsql_translator import tsql_edges
    original = tsql_edges.elaborate

    def open_edge(root, rc):
        original(root, rc)
        ledger = tsql_edges.ledger_of(rc)
        ledger.record(tsql_edges.Edge(parent=root, slot="expressions", index=0, child=root, context="result"))

    def undischarged(root, rc):
        original(root, rc)
        ledger = tsql_edges.ledger_of(rc)
        edge = ledger.record(tsql_edges.Edge(parent=root, slot="expressions", index=0, child=root, context="compare"))
        ledger.decide(edge, "parent", obligation="D14")

    for label, patch, needle in (("an edge with no decision", open_edge, "has no decision"),
                                 ("a parent obligation that no rule discharged", undischarged, "needs rule D14")):
        try:
            tsql_edges.elaborate = patch
            for target in env.targets:
                result = env.translate(BASE_FORM, target)
                env.check("ledger control: %s is refused on %s (R25 internal)" % (label, target),
                          _refused(result, needle) and _internal(result), result.refusal or result.sql)
        finally:
            tsql_edges.elaborate = original
    text = "SELECT ISNULL(s_date, s_dtm) AS v FROM w_matrix"
    if not tsql_edges.SIGNATURES:
        env.check("ledger control L1.3: the edge pass has no signature yet (G0 state); the X12 control waits for GH",
                  True)
        return
    decide = tsql_edges.Ledger.decide
    try:
        tsql_edges.Ledger.decide = lambda self, edge, decision, **kw: edge
        for target in env.targets:
            result = env.translate(text, target)
            env.check("ledger control L1.3: with the edge decisions taken away, %s is refused on %s" % (text, target),
                      _refused(result, "has no decision") and _internal(result), result.refusal or result.sql)
    finally:
        tsql_edges.Ledger.decide = decide


def common_idioms(env):
    refused = {target: [] for target in env.targets}
    internal = []
    for label, mode, category, text in IDIOMS:
        for target in env.targets:
            result = env.translate(text, target, mode=mode, category=category)
            if not result.ok:
                refused[target].append("%s (%s)" % (label, result.refusal.id))
            if _internal(result):
                internal.append((target, label, result.refusal.message[:120]))
    env.check("common idioms: no internal refusal (%d idioms, both targets)" % len(IDIOMS), not internal, internal[:6])
    for target in env.targets:
        env.check("common idioms on %s: %d of %d refused (budget %d)" % (target, len(refused[target]), len(IDIOMS),
                                                                          IDIOM_BUDGET[target]),
                  len(refused[target]) <= IDIOM_BUDGET[target], refused[target][:12])
    env.check("the idiom list holds about 100 distinct idioms", len({i[0] for i in IDIOMS}) == len(IDIOMS) >= 95,
              len(IDIOMS))


def byte_equal_controls(env):
    from static_checks import byte_equal
    records = [["a", "oracle", True, "SELECT 1", None], ["b", "oracle", True, "SELECT 2", 0],
               ["c", "oracle", True, "SELECT 3", 2], ["d", "oracle", False, "R25", 0]]
    base = [["a", "oracle", True, "SELECT 1", None], ["b", "oracle", True, "SELECT 9", None],
            ["c", "oracle", True, "SELECT 4", None], ["d", "oracle", False, "R25", None]]
    result = byte_equal.compare(records, base)
    env.check("byte-equal compare: equal, a different statement and an edged statement are counted apart",
              result["equal"] == 2 and result["edged"] == 1 and [d[0] for d in result["differ"]] == ["b"]
              and not result["missing"], result)
    cases = byte_equal.load_cases(("funcs",), 3)
    head = byte_equal.translate_all(cases, capture=True)
    again = byte_equal.translate_all(cases)
    result = byte_equal.compare(head, again)
    env.check("byte-equal: the head against itself is equal on %d translations and the ledger capture ran for each "
              "translated statement" % len(head), result["equal"] == len(head) and any(r[2] for r in head)
              and all(r[4] is not None for r in head if r[2]), result)
    changed = byte_equal.translate_all(cases, disabled=frozenset({"S01"}))
    result = byte_equal.compare(head, changed)
    env.check("byte-equal control: a disabled rule (S01) makes the comparison differ", result["differ"],
              result["equal"])
    from tsql_translator import tsql_edges
    original = tsql_edges.elaborate

    def edged(root, rc):
        original(root, rc)
        ledger = tsql_edges.ledger_of(rc)
        edge = ledger.record(tsql_edges.Edge(parent=root, slot="expressions", index=0, child=root, context="result"))
        ledger.decide(edge, "child")
    try:
        tsql_edges.elaborate = edged
        marked = byte_equal.translate_all(cases, capture=True)
    finally:
        tsql_edges.elaborate = original
    result = byte_equal.compare(marked, changed)
    env.check("byte-equal control: a statement with a non-identity edge is edged (not compared) through the ledger "
              "capture", result["edged"] == len(marked) and not result["differ"], result)


CHECKS = [owner_registry, owner_wiring, scanner_controls, runtime_controls, date_watch_control, type_mark_rule,
          final_whitelist, internal_forms, ledger_controls, common_idioms, byte_equal_controls]
