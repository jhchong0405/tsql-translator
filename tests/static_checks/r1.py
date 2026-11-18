"""Static checks of group r1 (no engine, no database).

* ``set_value_refused`` (decision A, both targets): a scalar subquery whose body is a set operation (UNION, UNION
  ALL, EXCEPT, INTERSECT, nested or in parentheses) is R25 wherever it is used as one value
  (``tsql_query.value_queries``; measured: ``(SELECT NULL WHERE 1 = 0 UNION ALL SELECT 7) / 2`` is 3, both targets
  gave 3.5; ``DECLARE @t tinyint = (SELECT YEAR(order_date) FROM orders WHERE order_id = 1001 UNION ALL SELECT NULL
  WHERE 1 = 0)`` is Msg 220, both targets gave 2024). The query of IN, EXISTS, ANY, SOME and ALL, a derived table, a
  CTE, a set operation and the rows of INSERT keep their rules.
* ``paren_value_unwrapped`` (decision B, both targets): ``((SELECT v))`` and ``(((SELECT v)))`` translate as
  ``(SELECT v)``, the same SQL or the same refusal, in each form of the case set h1 (``value_queries``;
  measured: each form gives the value of its one-SELECT body on SQL Server; ``DECLARE @b bit = 1; SELECT CASE WHEN
  ((SELECT @b)) = 1 THEN 'y' ELSE 'n' END`` is y, PostgreSQL raised "operator does not exist: integer = boolean").
* ``money_subquery_rounds`` (decision C, both targets): a money literal ($2.5) is money in the number family of a V01
  value (``tsql._v01_number_family``), so an integer variable rounds it, also as the value of a scalar subquery and
  of a last-row SELECT assignment (measured: ``DECLARE @v int = (SELECT $2.5)`` is 3, ``-$2.5`` -3, ``$3.5`` 4,
  ``$2.4`` 2, ``(SELECT $5 / 2)`` 3, ``SELECT @v = $2.5 FROM orders ..`` 3, into tinyint, smallint and bigint 3; both
  targets truncated, Oracle gave 2.5 for ``$5 / 2``). A money value times a decimal is decimal (``(SELECT $2.5 *
  1.0)`` is 2): it truncates.
* ``star_dto_refused`` (decision D, both targets): a column behind the ``*`` of a derived table or a CTE that can be
  the shown text of a datetimeoffset is read as that text (``tsql_dates._star_text``, ``_column_sources``): DATEPART,
  CONVERT, DATEDIFF, a comparison, IN, MAX, ORDER BY, GROUP BY, DISTINCT and a window ORDER BY are R25 or R42, as
  without the ``*``; the output, IS NOT NULL, COUNT and the other columns stay (measured: DATEPART(hour, x) is 1,
  Oracle raised ORA-01843; ORDER BY x gave rows 2, 1 for 1, 2 on both targets). A datetimeoffset of a VALUES table
  behind an intermediate column or a ``*`` of the result is R42 (``d22_output``; measured: SELECT x FROM (SELECT x
  FROM (VALUES (..)) AS a(x, k)) AS t is 2024-01-01 01:00:00 +08:00, Oracle showed 2024-01-01 01:00:00).
* ``order_twice_refused`` (decision E, both targets): the ORDER BY of a query that names one column twice is R25
  with Msg 169 (``tsql_query.order_duplicates``; measured: a name, a position, an alias, a qualified name, a name in
  another case, one expression or function twice, also in a derived table, a CTE, a subquery, a set operation and
  with OFFSET; both targets returned rows). Two aliases or positions of one column, an expression and its column,
  ``order_id + 1, 1 + order_id``, two subqueries, two tables of one column and the ORDER BY of a window or WITHIN
  GROUP pass there and translate. Two positions over a ``*`` that the binding resolver cannot list translate (the
  corpus statement schemas/A13 ``SELECT [Products].* FROM [Products] ORDER BY 1, 2``); a position and a name there
  are refused (fail closed).
"""

BODIES = (
    "(SELECT {v} UNION ALL SELECT NULL WHERE 1 = 0)",
    "(SELECT NULL WHERE 1 = 0 UNION ALL SELECT {v})",
    "(SELECT {v} UNION SELECT {v})",
    "(SELECT {v} EXCEPT SELECT NULL)",
    "(SELECT {v} INTERSECT SELECT {v})",
    "(SELECT NULL WHERE 1 = 0 UNION ALL (SELECT {v} UNION ALL SELECT NULL WHERE 1 = 0))",
    "((SELECT {v}) UNION ALL (SELECT NULL WHERE 1 = 0))",
    "((SELECT {v} UNION ALL SELECT NULL WHERE 1 = 0))",
    "(SELECT {v} UNION ALL SELECT {v})",
)
VALUE_FORMS = (
    ("read", "SELECT {q} AS v", "7"),
    ("read", "SELECT {q} / 2 AS v", "7"),
    ("read", "SELECT -{q} / 2 AS v", "CAST(7 AS bigint)"),
    ("read", "SELECT 10 / {q} AS v", "4"),
    ("read", "SELECT {q} + 1 AS v", "'5'"),
    ("read", "SELECT {q} / 3 AS v", "$2.50"),
    ("read", "SELECT COALESCE({q}, 0) AS v", "7"),
    ("read", "DECLARE @v int = {q}; SELECT @v AS v", "2.7"),
    ("read", "DECLARE @v int = {q}; SELECT @v AS v", "NULL"),
    ("read", "DECLARE @t tinyint = {q}; SELECT @t AS v",
     "YEAR(order_date) FROM orders WHERE order_id = 1001"),
    ("read", "DECLARE @d date = {q}; SELECT DATEADD(month, 1, @d) AS v", "'2024-01-31'"),
    ("read", "DECLARE @v int; SET @v = {q}; SELECT @v AS v", "7.9"),
    ("read", "DECLARE @v int; SELECT @v = {q}; SELECT @v AS v", "7"),
    ("read", "SELECT order_id FROM orders WHERE order_id = {q}", "1001"),
    ("read", "SELECT order_id FROM orders WHERE order_id IN ({q}, 1002)", "1001"),
    ("read", "SELECT order_id FROM orders WHERE EXISTS (SELECT 1 WHERE 1001 = {q})", "1001"),
    ("read", "SELECT TOP 2 order_id AS v FROM orders ORDER BY {q}, order_id", "NULL"),
    ("read", "SELECT ROW_NUMBER() OVER (ORDER BY {q}, order_id) AS v FROM orders", "1"),
    ("read", "DECLARE @b bit = 1; SELECT CASE WHEN {q} = 1 THEN 'y' ELSE 'n' END AS v", "@b"),
    ("write", "DECLARE @b bit = 0; UPDATE orders SET is_priority = {q} WHERE order_id = 1001", "@b"),
    ("write", "INSERT INTO w_edge(id, e_int) VALUES (901, {q})", "7"),
)
KEPT = (
    ("read", "SELECT order_id FROM orders WHERE order_id IN (SELECT 1001 UNION SELECT 1002)"),
    ("read", "SELECT order_id FROM orders WHERE order_id NOT IN (SELECT 1001 EXCEPT SELECT 1002)"),
    ("read", "SELECT order_id FROM orders WHERE order_id IN ((SELECT 1001) UNION ALL (SELECT 1002))"),
    ("read", "SELECT order_id FROM orders WHERE EXISTS (SELECT 1 UNION ALL SELECT 2)"),
    ("read", "SELECT order_id FROM orders WHERE order_id = ANY (SELECT 1001 UNION ALL SELECT 1002)"),
    ("read", "SELECT order_id FROM orders WHERE order_id >= ALL (SELECT 1001 INTERSECT SELECT 1001)"),
    ("read", "SELECT x AS v FROM (SELECT 1 AS x UNION ALL SELECT 2) AS t"),
    ("read", "WITH c AS (SELECT 1 AS x UNION SELECT 2) SELECT x AS v FROM c"),
    ("read", "SELECT 1 AS v UNION SELECT 2"),
    ("read", "(SELECT 1 AS v) UNION ALL (SELECT 2)"),
    ("read", "SELECT (SELECT 7) / 2 AS v"),
    ("read", "SELECT (SELECT TOP 1 order_id FROM orders ORDER BY order_id) AS v"),
    ("write", "INSERT INTO w_edge(id, e_int) SELECT 901, 7 UNION ALL SELECT 902, 8"),
)

PA_FORMS = (
    ('read', 'DECLARE @v int = {q}; SELECT @v AS v, @v / 2 AS w', '2.7'),
    ('read', 'DECLARE @v int = {q}; SELECT @v AS v', '-2.7'),
    ('read', 'DECLARE @v int = {q}; SELECT @v AS v', '$2.5'),
    ('read', 'DECLARE @v int = {q}; SELECT @v / 2 AS v', 'CAST(7 AS bigint)'),
    ('read', 'DECLARE @v smallint = {q}; SELECT @v / 2 AS v',
     'qty FROM order_lines WHERE order_id = 1001 AND line_no = 1'),
    ('read', 'DECLARE @b bit = {q}; SELECT @b AS v, @b + 1 AS w', '5'),
    ('read', 'DECLARE @v int = {q}; SELECT @v AS v', '2.7e0'),
    ('read', 'DECLARE @v int; SET @v = {q}; SELECT @v AS v, @v / 2 AS w', '7.9'),
    ('read', 'DECLARE @v int = {q}; SELECT @v AS v', 'NULL'),
    ('read', 'DECLARE @v bigint = {q}; SELECT @v + 1 AS v', 'CAST(2147483647 AS int)'),
    ('read', 'DECLARE @d date = {q}; SELECT @d AS v, DATEADD(day, 1, @d) AS w',
     "DATEADD(day, 1, CAST('2024-01-01' AS date))"),
    ('read', "DECLARE @d date = {q}; SELECT @d AS v, DATEDIFF(hour, @d, '2024-01-03') AS w",
     "CAST('2024-01-01 13:45:00' AS datetime)"),
    ('read', 'DECLARE @d date = {q}; SELECT DATEADD(month, 1, @d) AS v', "'2024-01-31'"),
    ('read', 'DECLARE @d date = {q}; SELECT @d AS v', 'order_date FROM orders WHERE order_id = 1001'),
    ('read', 'DECLARE @d date = {q}; SELECT @d AS v', 'NULL'),
    ('read', 'DECLARE @d date = {q}; SELECT DATEADD(hour, 5, @d) AS v',
     "DATEADD(hour, 13, CAST('2024-01-01' AS datetime2(0)))"),
    ('read', 'DECLARE @m money = {q}; SELECT @m AS v', 'MAX(unit_price) FROM products'),
    ('read', 'DECLARE @x decimal(5,2) = {q}; SELECT @x AS v', '1234.5'),
    ('read', 'DECLARE @x decimal(5,2) = {q}; SELECT @x AS v', 'CAST(123.456 AS decimal(6,3))'),
    ('read', 'DECLARE @m smallmoney = {q}; SELECT @m AS v', 'CAST(300000 AS decimal(10,2))'),
    ('read', 'DECLARE @v int = {q}; SELECT @v AS v', 'CAST(2.5 AS decimal(3,1))'),
    ('read', 'DECLARE @v tinyint = {q}; SELECT @v AS v', 'CAST(255.9 AS decimal(4,1))'),
    ('read', 'DECLARE @v tinyint = {q}; SELECT @v AS v', 'CAST(256.5 AS decimal(4,1))'),
    ('read', 'DECLARE @m money; SELECT @m = {q} FROM orders; SELECT @m AS v', 'MAX(line_amount) FROM order_lines'),
    ('read', 'DECLARE @v smallint = {q}; SELECT @v AS v', 'CAST(-32768.4 AS decimal(7,1))'),
    ('read', 'DECLARE @m smallmoney = {q}; SELECT @m AS v', 'CAST(214748.36 AS decimal(8,2))'),
    ('read', 'DECLARE @t tinyint = {q}; SELECT @t AS v', 'YEAR(order_date) FROM orders WHERE order_id = 1001'),
    ('read', 'DECLARE @v int = {q}; SELECT @v AS v', 'CAST(3000000000 AS bigint)'),
    ('read', 'DECLARE @s smallint = {q}; SELECT @s AS v', "DATEDIFF(day, '1900-01-01', '2024-01-01')"),
    ('read', 'DECLARE @v int = {q}; SELECT @v AS v', '2.7'),
    ('read', 'DECLARE @t tinyint = {q}; SELECT @t AS v', 'MONTH(order_date) FROM orders WHERE order_id = 1001'),
    ('read', 'DECLARE @t tinyint = {q}; SELECT @t AS v', "DATEPART(year, '2024-05-01')"),
    ('read', 'DECLARE @t tinyint = {q}; SELECT @t AS v', '300'),
    ('read', 'DECLARE @v int = {q}; SELECT @v AS v', '2147483648'),
    ('read', 'DECLARE @s smallint = {q}; SELECT @s AS v', "YEAR('2024-05-01') * 20"),
    ('read', 'SELECT {q} / 2 AS v', '7'),
    ('read', 'SELECT {q} / 2.0 AS v', '7'),
    ('read', 'SELECT {q} + 1 AS v', '2147483647'),
    ('read', 'SELECT {q} + 1 AS v', "'5'"),
    ('read', "SELECT {q} + '1' AS v", "'5'"),
    ('read', 'SELECT {q} / 3 AS v', '$2.50'),
    ('read', 'SELECT {q} / 3 AS v', 'CAST(7 AS decimal(5,2))'),
    ('read', 'SELECT {q} / 2 AS v', 'qty FROM order_lines WHERE order_id = 1001 AND line_no = 1'),
    ('read', 'SELECT {q} % 3 AS v', '7'),
    ('read', 'SELECT {q} * 2 AS v', '1.5e0'),
    ('read', 'SELECT {q} + 1 AS v', 'CAST(1 AS bit)'),
    ('read', 'SELECT -{q} / 2 AS v', '7'),
    ('read', 'SELECT {q} + 1 AS v', 'CAST(255 AS tinyint)'),
    ('read', 'SELECT {q} * 1000 AS v', 'CAST(100 AS smallint)'),
    ('read', 'SELECT 10 / {q} AS v', '4'),
    ('read', 'SELECT {q} / 2 AS v', 'CAST(7 AS bigint)'),
    ('read', 'DECLARE @b bit = 1; SELECT {q} AS v', '@b'),
    ('read', "DECLARE @b bit = 1; SELECT CASE WHEN {q} = 1 THEN 'y' ELSE 'n' END AS v", '@b'),
    ('write', 'DECLARE @b bit = 1; INSERT INTO w_edge(id, e_bit) VALUES (901, {q})', '@b'),
    ('read', 'DECLARE @b bit = 0; SELECT COUNT(*) AS v FROM customers WHERE is_active = {q}', '@b'),
    ('read', 'DECLARE @b bit = 1; SELECT COALESCE({q}, 0) AS v', '@b'),
    ('write', 'DECLARE @b bit = 0; UPDATE orders SET is_priority = {q} WHERE order_id = 1001', '@b'),
    ('read', 'SELECT {q} AS v', 'CAST(1 AS bit)'),
    ('read', 'DECLARE @b bit = 1; SELECT {q} + 1 AS v', '@b'),
    ('read', 'DECLARE @b bit = 1; SELECT COUNT(*) AS v FROM customers WHERE is_active = {q}', '@b'),
    ('read', "DECLARE @b bit = 0; SELECT CASE WHEN {q} = '' THEN 'y' ELSE 'n' END AS v", '@b'),
    ('read', "DECLARE @b bit = 1; SELECT CASE WHEN {q} <> '' THEN 'y' ELSE 'n' END AS v", '@b'),
    ('read', "DECLARE @b bit = 0; SELECT NULLIF({q}, '') AS v", '@b'),
    ('read', "DECLARE @b bit = 0; SELECT CASE WHEN {q} IN ('', 1) THEN 'y' ELSE 'n' END AS v", '@b'),
    ('read', "SELECT CASE WHEN {q} = '' THEN 'y' ELSE 'n' END AS v", 'CAST(0 AS bit)'),
    ('read', "DECLARE @b bit = 0; SELECT CASE {q} WHEN '' THEN 'y' ELSE 'n' END AS v", '@b'),
    ('read', 'SELECT TOP 3 order_id AS v FROM orders ORDER BY {q}, order_id', 'NULL'),
    ('read', 'SELECT order_id AS v, ROW_NUMBER() OVER (ORDER BY {q}, order_id) AS rn FROM orders WHERE order_id < 1004',
     'NULL'),
    ('read', 'SELECT TOP 3 order_id AS v FROM orders ORDER BY {q}, order_id', '1'),
    ('read', 'SELECT order_id AS v FROM orders WHERE order_id < 1004 ORDER BY {q}, order_id DESC', 'NULL'),
    ('read', 'SELECT order_id AS v, ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY {q}, order_id) AS rn '
             'FROM orders WHERE order_id < 1006',
     "'x'"),
)

def _refused_set(result):
    return not result.ok and result.refusal.id == "R25" and "whose body is a set operation" in result.refusal.message


def set_value_refused(env):
    from tsql_translator import tsql_query
    for mode, form, value in VALUE_FORMS:
        for body in BODIES:
            text = form.format(q=body.format(v=value))
            for target in env.targets:
                result = env.translate(text, target, mode=mode)
                env.check("%s: %s is R25 (a set operation as the body of a scalar subquery)" % (target, text),
                          _refused_set(result), result.refusal if not result.ok else result.sql[:200])
    for mode, text in KEPT:
        for target in env.targets:
            result = env.translate(text, target, mode=mode)
            env.check("%s: %s keeps its rules (not a scalar subquery)" % (target, text),
                      result.ok and not _refused_set(result), result.refusal)
    env.check("the refusal text names no conversion", "CAST(" not in tsql_query.SET_VALUE_DETAIL.upper())


def _outcome(result):
    return ("ok", result.sql) if result.ok else ("refused", result.refusal.id)


def paren_value_unwrapped(env):
    for mode, form, value in PA_FORMS:
        plain = form.format(q="(SELECT %s)" % value)
        for extra in ("((SELECT %s))", "(((SELECT %s)))"):
            text = form.format(q=extra % value)
            for target in env.targets:
                want = _outcome(env.translate(plain, target, mode=mode))
                got = _outcome(env.translate(text, target, mode=mode))
                env.check("%s: %s translates as %s" % (target, text, plain), got == want,
                          "%s against %s" % (str(got)[:160], str(want)[:160]))


MONEY_ROUNDS = (
    "DECLARE @v int = (SELECT $2.5); SELECT @v AS v",
    "DECLARE @v int = (SELECT -$2.5); SELECT @v AS v",
    "DECLARE @v int; SET @v = (SELECT $2.5); SELECT @v AS v",
    "DECLARE @v int; SELECT @v = (SELECT $2.5); SELECT @v AS v",
    "DECLARE @v int; SELECT @v = $2.5 FROM orders WHERE order_id = 1001; SELECT @v AS v",
    "DECLARE @v int = (SELECT $1.5 + 1); SELECT @v AS v",
    "DECLARE @v int = (SELECT $1.25 * 2); SELECT @v AS v",
    "DECLARE @v int = (SELECT $5 / 2); SELECT @v AS v",
    "DECLARE @t tinyint = (SELECT $2.5); SELECT @t AS v",
    "DECLARE @t smallint = (SELECT $2.5); SELECT @t AS v",
    "DECLARE @t bigint = (SELECT $2.5); SELECT @t AS v",
    "DECLARE @v int = (SELECT ISNULL($2.5, 0)); SELECT @v AS v",
    "DECLARE @v int = (SELECT COALESCE($2.5, 1)); SELECT @v AS v",
    "DECLARE @v int = (SELECT CASE WHEN 1 = 1 THEN $2.5 END); SELECT @v AS v",
    "DECLARE @v int = (SELECT MAX($2.5) FROM orders); SELECT @v AS v",
    "DECLARE @v int = (SELECT TOP 1 $2.5 FROM orders ORDER BY order_id); SELECT @v AS v",
    "DECLARE @v int = ((SELECT $2.5)); SELECT @v AS v",
)
MONEY_TRUNCATES = (
    "DECLARE @v int = (SELECT $2.5 * 1.0); SELECT @v AS v",
    "DECLARE @v int = (SELECT 2.5); SELECT @v AS v",
)


def money_subquery_rounds(env):
    for text in MONEY_ROUNDS:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s rounds the money value (ROUND)" % (target, text),
                      result.ok and "ROUND(" in result.sql.upper(), result.sql[:300] if result.ok else result.refusal)
    for text in MONEY_TRUNCATES:
        for target in env.targets:
            result = env.translate(text, target)
            sql = result.sql.upper() if result.ok else ""
            env.check("%s: %s truncates the decimal value (TRUNC)" % (target, text),
                      "TRUNC(" in sql and "ROUND(" not in sql, sql[:300] if result.ok else result.refusal)


DTO = "CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0))"
DTO_UTC = "CAST('2024-01-01 00:00:00 +00:00' AS datetimeoffset(0))"
TWO = "SELECT %s AS x, 1 AS k UNION ALL SELECT %s, 2" % (DTO, DTO_UTC)
STAR_SOURCES = (
    "FROM (SELECT * FROM (%s) AS a) AS t" % TWO,
    "FROM (SELECT a.* FROM (%s) AS a) AS t" % TWO,
    "FROM (SELECT * FROM (SELECT * FROM (%s) AS b) AS a) AS t" % TWO,
    "FROM (SELECT x, k FROM (SELECT * FROM (%s) AS b) AS a) AS t" % TWO,
    "FROM (SELECT * FROM c) AS t",
)
STAR_READS = (
    "SELECT DATEPART(hour, x) AS v {f} ORDER BY k",
    "SELECT CONVERT(varchar(40), x, 127) AS v {f} ORDER BY k",
    "SELECT DATEDIFF(minute, x, %s) AS v {f} ORDER BY k" % DTO_UTC,
    "SELECT COUNT(*) AS v {f} WHERE x = %s" % DTO_UTC,
    "SELECT COUNT(*) AS v {f} WHERE x > '2024-01-01 00:30:00 +00:00'",
    "SELECT COUNT(*) AS v {f} WHERE x IN ('2023-12-31 17:00:00 +00:00')",
    "SELECT MAX(x) AS v {f}",
    "SELECT k AS v {f} ORDER BY x",
    "SELECT TOP 1 k AS v {f} ORDER BY x DESC",
    "SELECT COUNT(*) AS v {f} GROUP BY x",
    "SELECT COUNT(DISTINCT x) AS v {f}",
    "SELECT DISTINCT x AS v {f}",
    "SELECT k AS v, ROW_NUMBER() OVER (ORDER BY x) AS rn {f} ORDER BY k",
)
STAR_KEPT = (
    "SELECT x AS v {f} ORDER BY k",
    "SELECT COUNT(*) AS v {f} WHERE x IS NOT NULL",
    "SELECT COUNT(x) AS v {f}",
    "SELECT k AS v {f} WHERE k = 2",
    "SELECT * {f} ORDER BY k",
)
VALUES_ROWS = "(VALUES (%s, 1), (%s, 2)) AS a(x, k)" % (DTO, DTO_UTC)
VALUES_REFUSED = (
    "SELECT x AS v FROM (SELECT x FROM %s) AS t" % VALUES_ROWS,
    "SELECT t.x AS v FROM (SELECT a.x, a.k FROM %s) AS t" % VALUES_ROWS,
    "SELECT x AS v FROM (SELECT * FROM %s) AS t" % VALUES_ROWS,
    "SELECT * FROM %s" % VALUES_ROWS,
    "SELECT * FROM (SELECT * FROM %s) AS t ORDER BY k" % VALUES_ROWS,
    "SELECT t.* FROM (SELECT x, k FROM %s) AS t ORDER BY k" % VALUES_ROWS,
)
VALUES_KEPT = (
    "SELECT k AS v FROM (SELECT * FROM %s) AS t ORDER BY x" % VALUES_ROWS,
    "SELECT COUNT(*) AS v FROM (SELECT x FROM %s) AS t WHERE x = %s" % (VALUES_ROWS, DTO_UTC),
    "SELECT k AS v FROM %s ORDER BY k" % VALUES_ROWS,
)


def _star_text(read, source):
    text = read.format(f=source)
    return "WITH c AS (%s) %s" % (TWO, text) if "FROM c" in source else text


def star_dto_refused(env):
    for source in STAR_SOURCES:
        for read in STAR_READS:
            text = _star_text(read, source)
            for target in env.targets:
                result = env.translate(text, target)
                env.check("%s: %s is refused (a datetimeoffset text behind *)" % (target, text),
                          not result.ok and result.refusal.id in ("R25", "R42"),
                          result.refusal or " ".join((result.sql or "").split())[-300:])
        for read in STAR_KEPT:
            text = _star_text(read, source)
            for target in env.targets:
                if target == "postgres" and read.startswith("SELECT x") and "SELECT x, k" in source:
                    continue
                result = env.translate(text, target)
                env.check("%s: %s translates (the output, IS NOT NULL, COUNT, another column)" % (target, text),
                          result.ok, result.refusal)
    for text in VALUES_REFUSED:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R42 (a VALUES datetimeoffset in an output column loses its offset)" % (target, text),
                      not result.ok and result.refusal.id == "R42",
                      result.refusal or " ".join((result.sql or "").split())[-300:])
    for text in VALUES_KEPT:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s translates (no VALUES datetimeoffset in an output)" % (target, text), result.ok,
                      result.refusal)


ORDER_TWICE = (
    "SELECT TOP 3 order_id AS v FROM orders ORDER BY 1, order_id",
    "SELECT TOP 3 order_id AS v FROM orders ORDER BY order_id, 1",
    "SELECT TOP 3 order_id AS v FROM orders ORDER BY order_id ASC, order_id DESC",
    "SELECT TOP 3 order_id AS v FROM orders ORDER BY v, order_id",
    "SELECT TOP 3 order_id AS v FROM orders ORDER BY v, v",
    "SELECT TOP 3 order_id AS v FROM orders ORDER BY 1 DESC, v ASC",
    "SELECT TOP 3 o.order_id AS v FROM orders AS o ORDER BY o.order_id, order_id",
    "SELECT TOP 3 order_id AS v FROM orders AS o ORDER BY v, o.order_id",
    "SELECT TOP 3 order_id AS v FROM orders ORDER BY order_id, orders.order_id",
    "SELECT TOP 3 order_id AS v FROM orders ORDER BY ORDER_ID, order_id",
    "SELECT TOP 3 order_id AS v FROM orders ORDER BY order_id + 1, order_id + 1",
    "SELECT TOP 3 order_id AS v FROM orders ORDER BY (order_id), order_id",
    "SELECT TOP 3 order_id AS v FROM orders ORDER BY ABS(order_id), ABS(order_id)",
    "SELECT TOP 3 order_id AS v FROM orders ORDER BY NEWID(), NEWID()",
    "SELECT TOP 3 order_id AS v FROM orders ORDER BY customer_id, order_id, customer_id",
    "SELECT TOP 3 order_id + 1 AS v FROM orders ORDER BY v, order_id + 1",
    "SELECT TOP 3 customer_id AS order_id FROM orders ORDER BY order_id, customer_id",
    "SELECT TOP 3 * FROM orders ORDER BY 1, order_id",
    "SELECT TOP 3 t.v FROM (SELECT order_id AS v, customer_id AS c FROM orders) AS t ORDER BY t.v, v",
    "SELECT order_id AS v FROM orders ORDER BY order_id, order_id OFFSET 0 ROWS FETCH NEXT 3 ROWS ONLY",
    "SELECT v FROM (SELECT TOP 2 order_id AS v FROM orders ORDER BY order_id, order_id) AS t ORDER BY v",
    "WITH c AS (SELECT TOP 2 order_id AS v FROM orders ORDER BY order_id, order_id) SELECT v FROM c ORDER BY v",
    "SELECT (SELECT TOP 1 order_id FROM orders ORDER BY order_id, order_id) AS v",
    "SELECT order_id AS v FROM orders WHERE order_id < 1003 UNION SELECT 1 ORDER BY 1, v",
    "SELECT TOP 3 order_id FROM orders ORDER BY order_id + (1 * customer_id), order_id + 1 * customer_id",
    "SELECT TOP 3 order_id FROM orders ORDER BY (order_id - customer_id) - 1, order_id - customer_id - 1",
    "SELECT TOP 3 order_id FROM orders ORDER BY -(order_id), -order_id",
    "SELECT TOP 3 order_id FROM orders ORDER BY ABS(order_id), abs(order_id)",
    "SELECT TOP 3 order_id FROM orders ORDER BY CASE WHEN (order_id > 1005 OR customer_id = 1) THEN 1 ELSE 0 END, "
    "CASE WHEN order_id > 1005 OR customer_id = 1 THEN 1 ELSE 0 END",
    "DECLARE @a int = 1; SELECT TOP 3 order_id FROM orders ORDER BY order_id + @a, order_id + @A",
    "DECLARE @a int = 1; SELECT TOP 3 order_id FROM orders ORDER BY order_id + (@a), order_id + @a",
    "DECLARE @a int = (SELECT 1); SELECT TOP 3 order_id FROM orders ORDER BY order_id + @a, order_id + @a",
    "DECLARE @a int = 1; SELECT TOP 3 order_id + @a AS v FROM orders ORDER BY v, order_id + @a",
    "DECLARE @a int = 1; SELECT * FROM (SELECT TOP 3 order_id FROM orders ORDER BY order_id + @a, order_id + @a) d "
    "ORDER BY order_id",
    "DECLARE @x int, @y int; SELECT TOP 1 @x = order_id, @y = customer_id FROM orders ORDER BY 1, order_id; "
    "SELECT @x, @y",
)
ORDER_KEPT = (
    "SELECT TOP 3 order_id AS v, order_id AS w FROM orders ORDER BY v, w",
    "SELECT TOP 3 order_id AS v, order_id AS w FROM orders ORDER BY 1, 2",
    "SELECT TOP 3 order_id AS v, order_id AS w FROM orders ORDER BY w, order_id",
    "SELECT TOP 3 order_id AS v FROM orders ORDER BY order_id + 0, order_id",
    "SELECT TOP 3 order_id AS v FROM orders ORDER BY CAST(order_id AS int), order_id",
    "SELECT TOP 3 order_id AS v FROM orders ORDER BY order_id + 1, 1 + order_id",
    "SELECT TOP 3 order_id AS v FROM orders ORDER BY (SELECT NULL), (SELECT NULL), order_id",
    "SELECT TOP 3 order_id AS v, customer_id AS v FROM orders ORDER BY customer_id, order_id",
    "SELECT TOP 3 a.order_id AS v FROM orders AS a CROSS JOIN orders AS b ORDER BY a.order_id, b.order_id",
    "SELECT TOP 3 * FROM orders ORDER BY 2, order_id",
    "SELECT order_id AS v, ROW_NUMBER() OVER (ORDER BY order_id, order_id) AS rn FROM orders ORDER BY order_id",
    "SELECT STRING_AGG(CAST(order_id AS varchar(10)), ',') WITHIN GROUP (ORDER BY order_id, order_id) AS v "
    "FROM orders",
    "SELECT TOP 3 order_id AS v FROM orders ORDER BY customer_id, order_id",
    "SELECT TOP 3 order_id FROM orders ORDER BY (order_id + 1) * customer_id, order_id + 1 * customer_id",
    "SELECT TOP 3 order_id FROM orders ORDER BY order_id + (customer_id + 1), order_id + customer_id + 1",
    "SELECT TOP 3 order_id FROM orders ORDER BY -(order_id + 1), -order_id + 1",
    "SELECT TOP 3 order_id FROM orders ORDER BY ABS((order_id + 1) * 2), ABS(order_id + 1 * 2)",
    "SELECT TOP 3 order_id FROM orders ORDER BY CASE WHEN (order_id > 1005 OR customer_id = 1) AND status = 'NEW' "
    "THEN 1 ELSE 0 END, CASE WHEN order_id > 1005 OR customer_id = 1 AND status = 'NEW' THEN 1 ELSE 0 END, order_id",
    "SELECT TOP 3 order_id, (SELECT TOP 1 o2.order_id FROM orders o2 ORDER BY (o2.order_id + 1) * o2.customer_id, "
    "o2.order_id + 1 * o2.customer_id) AS x FROM orders ORDER BY order_id",
    "DECLARE @a int = 1, @b int = 1; SELECT TOP 3 order_id FROM orders ORDER BY order_id + @a, order_id + @b",
    "DECLARE @a int = 1; SELECT TOP 3 order_id FROM orders ORDER BY order_id + @a, order_id + 1",
    "DECLARE @a int = 1; SET @a = 2; SELECT TOP 3 order_id FROM orders ORDER BY order_id + @a, order_id + 2",
    "DECLARE @a varchar(5) = 'x', @b varchar(5) = 'x'; SELECT TOP 3 order_id FROM orders "
    "ORDER BY CONCAT(order_id, @a), CONCAT(order_id, @b)",
    "DECLARE @a int = 1, @b int = 1; SELECT TOP 3 order_id + @a AS v FROM orders ORDER BY v, order_id + @b",
    "DECLARE @a int = 1, @b int = 1; SELECT * FROM (SELECT TOP 3 order_id FROM orders ORDER BY order_id + @a, "
    "order_id + @b) d ORDER BY order_id",
    "DECLARE @a int = 1, @b int = 1; WITH c AS (SELECT TOP 3 order_id FROM orders ORDER BY order_id + @a, "
    "order_id + @b) SELECT * FROM c ORDER BY order_id",
    "DECLARE @x int, @y int; SELECT TOP 1 @x = order_id, @y = order_id FROM orders ORDER BY 1, 2; SELECT @x, @y",
)


def order_twice_refused(env):
    from tsql_translator import tsql_query
    for text in ORDER_TWICE:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R25 (Msg 169: one column twice in the ORDER BY)" % (target, text),
                      not result.ok and result.refusal.id == "R25" and "Msg 169" in result.refusal.message,
                      result.refusal or " ".join((result.sql or "").split())[-300:])
    for text in ORDER_KEPT:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s translates (no column twice in the ORDER BY of the query)" % (target, text),
                      result.ok, result.refusal)
    subset = env.schema("schemas", "oracle", name="oracle_subset")
    for text, kept in (("SELECT [Products].* FROM [Products] ORDER BY 1, 2", True),
                       ("SELECT [Products].* FROM [Products] ORDER BY 1, Name", False),
                       ("SELECT [Products].* FROM [Products] ORDER BY 1, 1", False)):
        result = env.translate(text, "oracle", category="schemas", schema=subset)
        env.check("oracle (oracle_subset): %s %s (a * that the binding resolver cannot list: two positions are two "
                  "columns; a position and a name are refused)" % (text, "translates" if kept else "is R25"),
                  result.ok if kept else (not result.ok and result.refusal.id == "R25"), result.refusal)
    env.check("the refusal texts name no conversion", "CAST(" not in (tsql_query.ORDER_TWICE_DETAIL
                                                                      + tsql_query.ORDER_STAR_DETAIL).upper())


CHECKS = [set_value_refused, paren_value_unwrapped, money_subquery_rounds, star_dto_refused, order_twice_refused]
