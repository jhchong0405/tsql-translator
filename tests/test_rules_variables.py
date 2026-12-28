"""Variables, the SELECT assignment, the constant folds and the statement checks: the SQL that the user gets.

Each row of a table is one input with the text that its translation must hold, or the refusal that it must give. The
text is the SQL with one blank between the words. A row with None for a target is not checked on that target.
"""

import json
from pathlib import Path

import pytest

from tsql_translator import Refused, translate, tsql_variable_values
from tsql_translator._contract import MAX_BYTES

HERE = Path(__file__).resolve().parent
FIXTURE = json.loads((HERE / "tsql_corpus" / "schema_fixture.json").read_text(encoding="utf-8"))["catalogues"]
TARGETS = ("oracle", "postgres")


def _sql(category, mode, tsql, target):
    schema = FIXTURE[category][target] if category else None
    return " ".join(translate(tsql, target, schema=schema, mode=mode).sql.split())


def _refusal(category, mode, tsql, target):
    schema = FIXTURE[category][target] if category else None
    with pytest.raises(Refused) as info:
        translate(tsql, target, schema=schema, mode=mode)
    return info.value


def _rows(table):
    return [pytest.param(*row[1:], id=row[0]) for row in table]


VALUES = [
    ("same setting set again", "dates", "read",
     "SET DATEFIRST 7; DECLARE @w int = DATEPART(weekday, '20240107'); SET DATEFIRST 7; SELECT @w AS w",
     "+ 1, 7) + 1) AS \"w\" FROM DUAL", "EXTRACT(DOW FROM TIMESTAMP '2024-01-07 00:00:00') + 1"),
    ("a folded date keeps its own date order", "dates", "read",
     "SET DATEFORMAT dmy; DECLARE @d datetime = '01/02/2024'; SET DATEFORMAT mdy; SELECT @d AS d",
     "SELECT DATE '2024-02-01' AS \"d\" FROM DUAL", "SELECT TIMESTAMP '2024-02-01 00:00:00' AS d"),
    ("a count with number conditions after SET DATEFORMAT", "select", "read",
     "DECLARE @n int = (SELECT COUNT(*) FROM orders WHERE order_id > 5 AND customer_id = 1); SET DATEFORMAT dmy; "
     "SELECT @n AS n", "( SELECT COUNT(*) FROM ORDERS WHERE ORDER_ID > 5 AND CUSTOMER_ID = 1 ) AS \"n\"",
     "( SELECT COUNT(*) FROM orders WHERE order_id > 5 AND customer_id = 1 ) AS INT) AS n"),
    ("a clock value as text after SET DATEFORMAT", "dates", "read",
     "DECLARE @s varchar(10) = CONVERT(varchar(10), GETDATE(), 120); SET DATEFORMAT dmy; SELECT @s AS s",
     "'YYYY-MM-DD HH24:MI:SS'", "'YYYY-MM-DD HH24:MI:SS'"),
    ("the month of a clock value after SET LANGUAGE", "dates", "read",
     "DECLARE @m int = MONTH(GETDATE()), @d int = DATEDIFF(day, 0, GETDATE()); SET LANGUAGE British; "
     "SELECT @m AS m, @d AS d", "EXTRACT(MONTH FROM", "EXTRACT(MONTH FROM"),
    ("a value without a table after USE", "select", "read",
     "SET NOCOUNT ON; DECLARE @w int = DATEPART(weekday, '20240107'); USE probe_fixture; SELECT @w AS w",
     "AS \"w\" FROM DUAL", None),
    ("a query of the home database after USE is 3", "select", "read",
     "SET NOCOUNT ON; DECLARE @n int = (SELECT COUNT(*) FROM Widgets); USE probe_fixture; SELECT @n AS n",
     "SELECT ( SELECT COUNT(*) FROM WIDGETS ) AS \"n\" FROM DUAL", None),
    ("a SELECT assignment of the home database after USE is 3", "select", "read",
     "SET NOCOUNT ON; DECLARE @n int; SELECT @n = COUNT(*) FROM Widgets; USE probe_fixture; SELECT code, @n AS n "
     "FROM customers WHERE customer_id = 2",
     "SELECT CODE, ( SELECT COUNT(*) FROM WIDGETS ) AS \"n\" FROM PROBE_FIXTURE.CUSTOMERS@PROBE_FIXTURE "
     "CUSTOMERS", None),
    ("a query of the linked database after USE of the home database", "select", "read",
     "USE probe_fixture; DECLARE @n int = (SELECT COUNT(*) FROM customers); USE probe_select; SELECT @n AS n, COUNT(*) "
     "AS m FROM customers", "SELECT ( SELECT COUNT(*) FROM PROBE_FIXTURE.CUSTOMERS@PROBE_FIXTURE CUSTOMERS ) AS \"n\", "
     "a1_ AS \"m\" FROM ( SELECT COUNT(*) AS a1_ FROM CUSTOMERS )", None),
    ("a home query beside a CTE of the name of its table", "select", "read",
     "DECLARE @n int = (SELECT COUNT(*) FROM customers); USE probe_fixture; WITH customers AS (SELECT 1 AS a) SELECT "
     "@n AS n, COUNT(*) AS m FROM customers",
     "SELECT ( SELECT COUNT(*) FROM CUSTOMERS ) AS \"n\", a1_ AS \"m\" FROM ( SELECT COUNT(*) AS a1_ FROM customers_cte "
     "customers )", None),
    ("a table of the linked database that no database of the catalogue has", "select", "read",
     "USE probe_fixture; SELECT COUNT(*) AS n FROM nosuch", "FROM nosuch@PROBE_FIXTURE nosuch", None),
    ("USE of the home database ends the link", "select", "read",
     "USE probe_fixture; USE probe_select; SELECT COUNT(*) AS n FROM Widgets",
     "SELECT COUNT(*) AS \"n\" FROM WIDGETS", None),
    ("USE of the home database ends the link of a write", "select", "write",
     "USE probe_fixture; USE probe_select; DELETE FROM order_lines WHERE order_id = 1001",
     "DELETE FROM ORDER_LINES WHERE ORDER_ID = 1001", None),
    ("USE of the home database ends the link in a later batch", "select", "read",
     "USE probe_fixture\nGO\nUSE probe_select\nGO\nSELECT COUNT(*) AS n FROM Widgets",
     "SELECT COUNT(*) AS \"n\" FROM WIDGETS", None),
    ("dbo.name is a table beside a CTE of that name", "select", "read",
     "SET NOCOUNT ON; USE probe_fixture; WITH orders AS (SELECT customer_id FROM customers WHERE customer_id = 1) "
     "SELECT COUNT(*) AS n FROM dbo.orders",
     "SELECT COUNT(*) AS \"n\" FROM PROBE_FIXTURE.ORDERS@PROBE_FIXTURE ORDERS", None),
    ("a name of a CTE after USE", "select", "read",
     "SET NOCOUNT ON; USE probe_fixture; WITH orders AS (SELECT customer_id FROM customers WHERE customer_id = 1) "
     "SELECT COUNT(*) AS n FROM orders",
     "SELECT COUNT(*) AS \"n\" FROM orders", None),
    ("ROWCOUNT 1 and a SELECT assignment", "select", "read",
     "DECLARE @a int; SET ROWCOUNT 1; SELECT @a = order_id FROM orders ORDER BY order_id; SET ROWCOUNT 0; "
     "SELECT @a AS a",
     "ORDER BY ORDER_ID NULLS FIRST FETCH FIRST 1 ROWS ONLY", "ORDER BY order_id NULLS FIRST LIMIT 1"),
    ("ROWCOUNT 3 and two statements", "select", "read",
     "SET ROWCOUNT 3; DECLARE @n int; SELECT @n = customer_id FROM customers ORDER BY customer_id; "
     "SELECT customer_id, @n AS n FROM customers ORDER BY customer_id",
     "NULLS FIRST FETCH FIRST 3 ROWS ONLY ) v01_t ORDER BY v01_t.v01_k1 DESC", "LIMIT 3 ) AS v01_t"),
    ("ROWCOUNT 1 and an assignment from VALUES", "select", "read",
     "DECLARE @x int; SET ROWCOUNT 1; SELECT @x = v FROM (VALUES (1),(2),(3)) AS t(v) ORDER BY v; SET ROWCOUNT 0; "
     "SELECT @x AS x",
     "ORDER BY v NULLS FIRST FETCH FIRST 1 ROWS ONLY", "ORDER BY v NULLS FIRST LIMIT 1"),
    ("ROWCOUNT 2 below TOP 5", "select", "read",
     "DECLARE @n int; SET ROWCOUNT 2; SELECT TOP 5 @n = product_id FROM products ORDER BY product_id; "
     "SET ROWCOUNT 0; SELECT @n AS n", "FETCH FIRST 2 ROWS ONLY", "LIMIT 2"),
    ("TOP 2 below ROWCOUNT 5", "select", "read",
     "DECLARE @n int; SET ROWCOUNT 5; SELECT TOP 2 @n = product_id FROM products ORDER BY product_id; "
     "SET ROWCOUNT 0; SELECT @n AS n", "FETCH FIRST 2 ROWS ONLY", "LIMIT 2"),
    ("ROWCOUNT and an aggregate assignment", "select", "read",
     "DECLARE @n int; SET ROWCOUNT 1; SELECT @n = COUNT(*) FROM orders; SET ROWCOUNT 0; SELECT @n AS n",
     "SELECT ( SELECT COUNT(*) FROM ORDERS ) AS \"n\" FROM DUAL",
     "SELECT CAST(( SELECT COUNT(*) FROM orders ) AS INT) AS n"),
    ("ROWCOUNT and the query of a SET", "select", "read",
     "DECLARE @n int; SET ROWCOUNT 1; SET @n = (SELECT MAX(d.order_id) FROM (SELECT DISTINCT order_id FROM "
     "order_lines) AS d); SET ROWCOUNT 0; SELECT @n AS n",
     "( SELECT DISTINCT ORDER_ID FROM ORDER_LINES ) d", "( SELECT DISTINCT order_id FROM order_lines ) AS d"),
    ("ROWCOUNT paging", "select", "read",
     "DECLARE @first int; SET ROWCOUNT 3; SELECT @first = product_id FROM products ORDER BY product_id; "
     "SET ROWCOUNT 2; SELECT product_id FROM products WHERE product_id >= @first ORDER BY product_id",
     "FETCH FIRST 3 ROWS ONLY", "LIMIT 3"),
    ("ROWCOUNT 0 before the assignment", "select", "read",
     "DECLARE @n int; SET ROWCOUNT 2; SET ROWCOUNT 0; SELECT @n = product_id FROM products ORDER BY product_id; "
     "SELECT @n AS n",
     "ORDER BY PRODUCT_ID DESC NULLS LAST FETCH FIRST 1 ROWS ONLY", "ORDER BY product_id DESC NULLS LAST LIMIT 1"),
    ("ROWCOUNT and a TOP count of int constants", "select", "read",
     "SET ROWCOUNT 5; SELECT TOP (7 / 2) product_id FROM products ORDER BY product_id",
     "FETCH FIRST 3 ROWS ONLY", "LIMIT 3"),
    ("ROWCOUNT and a TOP count of a bit and an int", "select", "read",
     "DECLARE @b bit = 1; SET ROWCOUNT 5; SELECT TOP (@b + 1) product_id FROM products ORDER BY product_id",
     "FETCH FIRST 2 ROWS ONLY", "LIMIT 2"),
    ("ROWCOUNT and a TOP count of a bigint", "select", "read",
     "DECLARE @n bigint = 4; SET ROWCOUNT 5; SELECT TOP (@n) product_id FROM products ORDER BY product_id",
     "FETCH FIRST 4 ROWS ONLY", "LIMIT 4"),
    ("ROWCOUNT and a union in parentheses", None, "read",
     "SET ROWCOUNT 1; (SELECT 1 AS v UNION ALL SELECT 1)", "FETCH FIRST 1 ROWS ONLY", "LIMIT 1 )"),
    ("ROWCOUNT and an ORDER BY after the parentheses", "select", "read",
     "SET ROWCOUNT 2; (SELECT customer_id FROM customers) ORDER BY customer_id",
     "ORDER BY CUSTOMER_ID NULLS FIRST FETCH FIRST 2 ROWS ONLY", "ORDER BY customer_id NULLS FIRST LIMIT 2"),
    ("ROWCOUNT and two pairs of parentheses", None, "read",
     "SET ROWCOUNT 1; ((SELECT 1 AS v UNION ALL SELECT 1))", "FETCH FIRST 1 ROWS ONLY", "LIMIT 1 ) )"),
    ("ROWCOUNT and a union", None, "read",
     "SET ROWCOUNT 1; SELECT 1 AS v UNION ALL SELECT 1", "FETCH FIRST 1 ROWS ONLY", "LIMIT 1"),
    ("an aggregate beside a query gives one row", "select", "read",
     "DECLARE @a int = 7, @b int; SELECT @a = COUNT(*), @b = (SELECT MAX(customer_id) FROM customers) FROM orders "
     "WHERE order_id = -1; SELECT @a AS a, @b AS b",
     "SELECT ( SELECT COUNT(*) FROM ORDERS WHERE ORDER_ID = -1 ) AS \"a\", ( SELECT MAX(CUSTOMER_ID) FROM CUSTOMERS ) "
     "AS \"b\" FROM DUAL",
     "SELECT CAST(( SELECT COUNT(*) FROM orders WHERE order_id = -1 ) AS INT) AS a, "),
    ("VAR over no rows is NULL, not the earlier value", "select", "read",
     "DECLARE @v float = 7; SELECT @v = VAR(qty) FROM order_lines WHERE order_id = 1 AND line_no = 99; "
     "SELECT @v AS v",
     "SELECT ( SELECT VAR_SAMP(TO_BINARY_DOUBLE(QTY)) FROM ORDER_LINES WHERE", "SELECT ( SELECT CASE WHEN COUNT("),
    ("VARP and STDEVP are aggregates", "select", "read",
     "DECLARE @v float, @s float; SELECT @v = VARP(qty), @s = STDEVP(line_no) FROM order_lines WHERE "
     "order_id = 1007; SELECT @v AS v, @s AS s", "VAR_POP(", "SELECT ( SELECT CASE WHEN COUNT("),
    ("a variable beside an aggregate", "select", "read",
     "DECLARE @c int; SET @c = (SELECT MAX(customer_id) FROM customers); DECLARE @a int, @b int; "
     "SELECT @a = COUNT(*), @b = @c FROM orders; SELECT @a AS a, @b AS b",
     "( SELECT MAX(CUSTOMER_ID) FROM CUSTOMERS ) AS \"b\"", "( SELECT MAX(customer_id) FROM customers ) AS b"),
    ("a false HAVING keeps a variable without a value NULL", "select", "read",
     "DECLARE @a int, @b int; SELECT @a = COUNT(*), @b = 5 FROM orders HAVING COUNT(*) > 100000; "
     "SELECT @a AS a, @b AS b",
     "CASE WHEN EXISTS( SELECT 1 FROM ORDERS HAVING COUNT(*) > 100000 ) THEN 5 ELSE CAST(NULL AS INT) END AS \"b\"",
     "CASE WHEN EXISTS( SELECT 1 FROM orders HAVING COUNT(*) > 100000 ) THEN CAST(5 AS INT) ELSE CAST(NULL AS INT) "
     "END AS b"),
    ("TOP of a variable that can be 0", "select", "read",
     "DECLARE @n int = (SELECT COUNT(*) FROM customers WHERE customer_id = -1), @a int = 7; "
     "SELECT TOP (@n) @a = customer_id FROM orders WHERE order_id = 1001; SELECT @a AS a",
     "CASE WHEN EXISTS( SELECT 1 FROM ORDERS WHERE ORDER_ID = 1001 FETCH FIRST (",
     "CASE WHEN EXISTS( SELECT 1 FROM orders WHERE order_id = 1001 LIMIT ("),
    ("TOP of a constant expression that is 0", "select", "read",
     "DECLARE @a int = 7; SELECT TOP (1-1) @a = COUNT(*) FROM orders; SELECT @a AS a",
     "SELECT 7 AS \"a\" FROM DUAL", "SELECT 7 AS a"),
    ("TOP 0 PERCENT", "select", "read",
     "DECLARE @a int = 7; SELECT TOP (0) PERCENT @a = COUNT(*) FROM orders; SELECT @a AS a",
     "SELECT 7 AS \"a\" FROM DUAL", "SELECT 7 AS a"),
    ("TOP 1 of an aggregate over no rows", "select", "read",
     "DECLARE @a int = 7; SELECT TOP (1) @a = COUNT(*) FROM orders WHERE order_id = -1; SELECT @a AS a",
     "SELECT ( SELECT COUNT(*) FROM ORDERS WHERE ORDER_ID = -1 FETCH FIRST 1 ROWS ONLY ) AS \"a\" FROM DUAL",
     "SELECT CAST(( SELECT COUNT(*) FROM orders WHERE order_id = -1 LIMIT 1 ) AS INT) AS a"),
    ("a true HAVING gives the constant", "select", "read",
     "DECLARE @a int, @b int; SELECT @a = COUNT(*), @b = 5 FROM orders HAVING COUNT(*) > 1; SELECT @a AS a, @b AS b",
     "HAVING COUNT(*) > 1 ) THEN 5 ELSE", "HAVING COUNT(*) > 1 ) THEN CAST(5 AS INT) ELSE"),
    ("a variable in an ORDER BY expression", "select", "read",
     "DECLARE @n int = -1, @a int; SELECT TOP 1 @a = order_id FROM orders ORDER BY order_id * @n; SELECT @a AS a",
     "ORDER BY CASE WHEN NOT ORDER_ID * -1 BETWEEN", "ORDER BY order_id * -1 NULLS FIRST LIMIT 1"),
    ("a position in the ORDER BY of a query value", "select", "read",
     "DECLARE @a int; SET @a = (SELECT TOP 1 order_id FROM orders ORDER BY 1); SELECT @a AS a",
     "ORDER BY 1 NULLS FIRST FETCH FIRST 1 ROWS ONLY", "ORDER BY 1 NULLS FIRST LIMIT 1"),
    ("a constant from no row keeps the earlier value", "select", "read",
     "DECLARE @e int = 0; SELECT @e = 1 FROM orders WHERE customer_id = 5; SELECT @e AS e",
     "SELECT CASE WHEN EXISTS( SELECT 1 FROM ORDERS WHERE CUSTOMER_ID = 5 ) THEN 1 ELSE 0 END AS \"e\" FROM DUAL",
     "SELECT CASE WHEN EXISTS( SELECT 1 FROM orders WHERE customer_id = 5 ) THEN CAST(1 AS INT) ELSE 0 END AS e"),
    ("constants from many rows", "select", "read",
     "DECLARE @e int = 0, @f int = 9; SELECT @e = 1, @f = 2 + 3 FROM orders WHERE customer_id = 1; "
     "SELECT @e AS e, @f AS f", "THEN ( 2 + 3 ) ELSE 9 END AS \"f\"", "THEN CAST(2 + 3 AS INT) ELSE 9 END AS f"),
    ("a constant without an earlier value", "select", "read",
     "DECLARE @e varchar(5); SELECT @e = 'yes' FROM orders WHERE customer_id = 5; SELECT @e AS e",
     "ELSE CAST(NULL AS VARCHAR2(5 CHAR)) END AS \"e\"", "ELSE CAST(NULL AS VARCHAR(5)) END AS e"),
    ("a constant from groups", "select", "read",
     "DECLARE @e int = 0; SELECT @e = 1 FROM orders GROUP BY customer_id HAVING COUNT(*) > 2; SELECT @e AS e",
     "EXISTS( SELECT 1 FROM ORDERS GROUP BY CUSTOMER_ID HAVING COUNT(*) > 2 ) THEN 1 ELSE 0",
     "EXISTS( SELECT 1 FROM orders GROUP BY customer_id HAVING COUNT(*) > 2 ) THEN CAST(1 AS INT) ELSE 0"),
    ("a constant with a pinned key", "select", "read",
     "DECLARE @e int = 0; SELECT @e = 1 FROM orders WHERE order_id = 1001; SELECT @e AS e",
     "ELSE 0 END AS \"e\"", "ELSE 0 END AS e"),
    ("TOP 1 WITH TIES gives one row", "select", "read",
     "DECLARE @a int; SELECT TOP 1 WITH TIES @a = customer_id FROM orders ORDER BY status; SELECT @a AS a",
     "FETCH FIRST 1 ROWS ONLY ) AS \"a\"", "LIMIT 1 ) AS a"),
    ("TOP 1 WITH TIES over two tied rows", "select", "read",
     "DECLARE @a int; SELECT TOP 1 WITH TIES @a = LEN(order_no) FROM orders WHERE status = 'CANCEL' ORDER BY "
     "status; SELECT @a AS a", "FETCH FIRST 1 ROWS ONLY", "LIMIT 1"),
    ("TOP 2 WITH TIES over a unique order", "select", "read",
     "DECLARE @a int; SELECT TOP 2 WITH TIES @a = order_id FROM orders ORDER BY order_id; SELECT @a AS a",
     "FETCH FIRST 2 ROWS WITH TIES", "FETCH FIRST 2 ROWS WITH TIES"),
    ("GROUP BY a column with a pinned key", "select", "read",
     "DECLARE @a int; SELECT @a = customer_id FROM orders WHERE order_id = 1001 GROUP BY customer_id; SELECT @a AS a",
     "SELECT ( SELECT CUSTOMER_ID FROM ORDERS WHERE ORDER_ID = 1001 GROUP BY CUSTOMER_ID ) AS \"a\" FROM DUAL",
     "SELECT ( SELECT customer_id FROM orders WHERE order_id = 1001 GROUP BY customer_id ) AS a"),
    ("an OR beside a pinned key", "select", "read",
     "DECLARE @a int; SELECT @a = customer_id FROM orders WHERE order_id = 1001 AND (status = 'PAID' OR "
     "status = 'NEW'); SELECT @a AS a",
     "SELECT ( SELECT CUSTOMER_ID FROM ORDERS WHERE ORDER_ID = 1001 AND",
     "SELECT ( SELECT customer_id FROM orders WHERE order_id = 1001 AND"),
    ("an OR beside a pinned key keeps the earlier value", "select", "read",
     "DECLARE @a int = 7; SELECT @a = customer_id FROM orders WHERE order_id = 1001 AND (status = 'NEW' OR "
     "status = 'SHIPPED'); SELECT @a AS a", "ELSE 7 END AS \"a\"", "ELSE 7 END AS a"),
    ("TOP 1 over a qualified key", "select", "read",
     "DECLARE @a tinyint; SELECT TOP 1 @a = POWER(p.qty_on_hand, 2) FROM products AS p WHERE p.product_id BETWEEN 9 "
     "AND 13 ORDER BY p.product_id; SELECT @a AS a", "ORDER BY p.PRODUCT_ID NULLS FIRST",
     "ORDER BY p.product_id NULLS FIRST LIMIT 1"),
    ("TOP 1 over a key", "select", "read",
     "DECLARE @a tinyint; SELECT TOP 1 @a = POWER(qty_on_hand, 2) FROM products WHERE product_id BETWEEN 9 AND 13 "
     "ORDER BY product_id; SELECT @a AS a", "ORDER BY PRODUCT_ID NULLS FIRST",
     "ORDER BY product_id NULLS FIRST LIMIT 1"),
]

BITS = [
    ("~ of a negated and of an absolute tinyint", "funcs", "read",
     "DECLARE @t tinyint = 5; SELECT ~(-@t) AS a, ~ABS(@t) AS b",
     "SELECT ( -1 - ( -5 ) ) AS \"a\", ( -1 - ABS(5) ) AS \"b\" FROM DUAL",
     "SELECT ( -1 - ( -CAST(5 AS SMALLINT) ) ) AS a, ( -1 - ABS(CAST(5 AS SMALLINT)) ) AS b"),
    ("~ of a negated tinyint CAST", None, "read", "SELECT ~(-CAST(5 AS tinyint)) AS a",
     "SELECT ( -1 - ( -CAST(5 AS NUMBER(3)) ) ) AS \"a\" FROM DUAL", "SELECT ( -1 - ( -CAST(5 AS SMALLINT) ) ) AS a"),
    ("~ of a negated tinyint column", "dml", "read", "SELECT ~(-s_ti) AS v, ~s_ti AS w FROM w_matrix WHERE id = 1",
     "SELECT ( -1 - ( -S_TI ) ) AS \"v\", ( 255 - S_TI ) AS \"w\" FROM W_MATRIX",
     "SELECT ( -1 - ( -s_ti ) ) AS v, ( 255 - s_ti ) AS w FROM w_matrix"),
    ("-tinyint - tinyint is smallint", "funcs", "read", "DECLARE @t tinyint = 5; SELECT -@t - @t AS v",
     "-5 - 5 BETWEEN -32768 AND 32767", "BETWEEN -32768 AND 32767"),
    ("~ of a tinyint and of a tinyint & int", "funcs", "read",
     "DECLARE @t tinyint = 5; SELECT ~@t AS v, ~(@t & 4) AS w",
     "SELECT ( 255 - 5 ) AS \"v\", ( -1 - ( BITAND(5, 4) ) ) AS \"w\" FROM DUAL",
     "SELECT ( 255 - CAST(5 AS SMALLINT) ) AS v"),
    ("tinyint + bit is tinyint", "funcs", "read", "DECLARE @t tinyint = 200, @b bit = 1; SELECT ~(@t + @b) AS v",
     "SELECT ( 255 - ( CASE WHEN 200 + 1 BETWEEN 0 AND 255", "BETWEEN 0 AND 255"),
    ("the smallest int is int", None, "read", "SELECT -2147483648 & 2147483647 AS v",
     "BITAND(-2147483648, 2147483647)", "( -2147483648 & 2147483647 )"),
    ("& of ISNULL of a column", "select", "read",
     "SELECT order_id, order_id & ISNULL(customer_id, 0) AS v FROM orders ORDER BY order_id",
     "BITAND(ORDER_ID, COALESCE(CUSTOMER_ID, 0))", "( order_id & COALESCE(customer_id, 0) )"),
    ("& of ISNULL in a WHERE", "select", "read",
     "SELECT product_id FROM products WHERE ISNULL(qty_on_hand, 0) & 1 = 1 ORDER BY product_id",
     "WHERE BITAND(COALESCE(QTY_ON_HAND, 0), 1) = 1", "WHERE ( COALESCE(qty_on_hand, 0) & 1 ) = 1"),
    ("& of IIF, NULLIF, ROUND, SIGN, DATALENGTH and POWER", "funcs", "read",
     "DECLARE @a int = 5; SELECT @a & IIF(1 = 1, 3, 4) AS a, @a & NULLIF(3, 0) AS b, @a & ROUND(3, 0) AS c, "
     "SIGN(-3) & 1 AS d, @a & DATALENGTH('abc') AS e, 12 & POWER(2, 3) AS f, @a | COALESCE(NULL, 2) AS g",
     "BITAND(5, NULLIF(3, 0)) AS \"b\"", "( 5 & 3 ) AS e, ( 12 & CAST(TRUNC(POWER(2, 3)) AS INT) ) AS f"),
    ("& of ISNULL of a bit column", "select", "read",
     "SELECT order_id, ISNULL(is_priority, 0) & 1 AS v FROM orders WHERE order_id < 1005 ORDER BY order_id",
     "BITAND(COALESCE(IS_PRIORITY, 0), 1)", "COALESCE(is_priority, FALSE) AS INT) AS INT) & 1 )"),
    ("& of a CASE", "funcs", "read", "SELECT CASE WHEN 1 = 1 THEN 6 ELSE 0 END & 4 AS v",
     "BITAND(CASE WHEN 1 = 1 THEN 6 ELSE 0 END, 4)", "( CASE WHEN 1 = 1 THEN 6 ELSE 0 END & 4 )"),
    ("& of ISNULL of a CAST", None, "read", "SELECT ISNULL(CAST(6 AS int), 0) & 4 AS a",
     "BITAND(COALESCE(CAST(6 AS NUMBER(10)), 0), 4)", "( COALESCE(CAST(6 AS INT), 0) & 4 )"),
    ("& of a column declared integer", "dml", "read", "SELECT id FROM m_target WHERE qty & 4 = 4 ORDER BY id",
     "WHERE BITAND(QTY, 4) = 4", "WHERE ( qty & 4 ) = 4"),
    ("& of ROW_NUMBER", "select", "read",
     "SELECT order_id, ROW_NUMBER() OVER (ORDER BY order_id) & 1 AS v FROM orders WHERE order_id < 1005 "
     "ORDER BY order_id", "BITAND(ROW_NUMBER() OVER (ORDER BY ORDER_ID NULLS FIRST), 1)",
     "( ROW_NUMBER() OVER (ORDER BY order_id NULLS FIRST) & 1 )"),
    ("% of the average of an int in a derived table", "query", "read",
     "SELECT s.v % 2 AS a FROM (SELECT AVG(qty) AS v FROM order_lines) AS s", "MOD(s.v, 2)", "SELECT s.v % 2 AS a"),
    ("| names each operand one time", "funcs", "read",
     "DECLARE @a int = 5, @b int = -8, @n int = NULL; SELECT @a | 2 AS a, @b | -3 AS c, @n | 1 AS e",
     "SELECT ( -1 - BITAND(-1 - 5, -1 - 2) ) AS \"a\", ( -1 - BITAND(-1 - -8, -1 - -3) ) AS \"c\", "
     "( -1 - BITAND(-1 - CAST(NULL AS INT), -1 - 1) ) AS \"e\" FROM DUAL",
     "SELECT ( 5 | 2 ) AS a, ( -8 | -3 ) AS c, ( CAST(NULL AS INT) | 1 ) AS e"),
    ("| and ^ of a column", "select", "read",
     "SELECT product_id, qty_on_hand | 8 AS o, qty_on_hand ^ 5 AS x FROM products ORDER BY product_id",
     "( -1 - BITAND(-1 - QTY_ON_HAND, -1 - 8) ) AS \"o\", ( QTY_ON_HAND + 5 - 2 * BITAND(QTY_ON_HAND, 5) ) AS \"x\"",
     "( qty_on_hand | 8 ) AS o, ( qty_on_hand # 5 ) AS x"),
    ("| and ^ of a bigint column", "select", "read",
     "SELECT order_id, line_no, big_qty | 1 AS o, big_qty ^ -1 AS x FROM order_lines WHERE big_qty IS NOT NULL "
     "ORDER BY order_id, line_no", "( -1 - BITAND(-1 - BIG_QTY, -1 - 1) ) AS \"o\"", "( big_qty | 1 ) AS o"),
    ("| of a random value", "funcs", "read",
     "SELECT CASE WHEN (CAST(RAND() * 100 AS int) | 1) & 1 = 1 THEN 1 ELSE 0 END AS v", None,
     "( SELECT RANDOM() ) * 100) AS INT) | 1 )"),
    ("& of a 0x mask", "select", "read",
     "SELECT line_no, qty & 0x04 AS a, 0x06 & qty AS b, qty ^ 0xFFFFFFFF AS c FROM order_lines WHERE order_id = 1006",
     "SELECT LINE_NO, BITAND(QTY, 4) AS \"a\", BITAND(6, QTY) AS \"b\", ( QTY + -1 - 2 * BITAND(QTY, -1) ) AS \"c\"",
     "SELECT line_no, ( qty & 4 ) AS a, ( 6 & qty ) AS b, ( qty # -1 ) AS c"),
    ("SUM of an int into varchar(11)", "select", "read",
     "DECLARE @s varchar(11) = (SELECT SUM(qty) FROM order_lines WHERE order_id = 1006); SELECT @s AS s",
     "BETWEEN -2147483648 AND 2147483647 THEN v01_g1.v01_x", "BETWEEN -2147483648 AND 2147483647 THEN v01_g1.v01_x"),
]

FOLDS = [
    ("the largest datetime2 into datetime and datetime2(0)", "dates", "read",
     "DECLARE @a datetime2 = '9999-12-31T23:59:59.9999999'; DECLARE @b datetime = @a; DECLARE @c datetime2(0) = @a; "
     "SELECT @b AS b, @c AS c",
     "SELECT TIMESTAMP '9999-12-31 23:59:59.997' AS \"b\", TIMESTAMP '9999-12-31 23:59:59' AS \"c\" FROM DUAL",
     "SELECT TIMESTAMP '9999-12-31 23:59:59.997' AS b, TIMESTAMP '9999-12-31 23:59:59' AS c"),
    ("the borders of datetime and smalldatetime", "dates", "read",
     "DECLARE @a datetime2 = '2079-06-06 23:59:29.998'; DECLARE @b datetime = @a; DECLARE @c smalldatetime = @b; "
     "DECLARE @d datetime2 = '1752-12-31 23:59:59.999'; DECLARE @e datetime = @d; SELECT @b AS b, @c AS c, @e AS e",
     "TIMESTAMP '2079-06-06 23:59:29.997' AS \"b\", TIMESTAMP '2079-06-06 23:59:00' AS \"c\", "
     "TIMESTAMP '1753-01-01 00:00:00' AS \"e\"",
     "TIMESTAMP '2079-06-06 23:59:29.997' AS b, TIMESTAMP '2079-06-06 23:59:00' AS c, "
     "TIMESTAMP '1753-01-01 00:00:00' AS e"),
    ("a datetime2 below 30 seconds goes down to the minute", "dates", "read",
     "DECLARE @a datetime2 = '2024-01-31 10:00:29.999'; DECLARE @b smalldatetime = @a; SELECT @b AS b",
     "SELECT TIMESTAMP '2024-01-31 10:00:00' AS \"b\" FROM DUAL", "SELECT TIMESTAMP '2024-01-31 10:00:00' AS b"),
    ("a datetime into datetime2 has its exact value", "dates", "read",
     "DECLARE @a datetime = '2024-01-31 10:00:00.003'; DECLARE @b datetime2 = @a; SELECT @b AS b",
     "TIMESTAMP '2024-01-31 10:00:00.0033333'", "TIMESTAMP '2024-01-31 10:00:00.003333'"),
    ("a literal above int divides as numeric", "funcs", "read",
     "DECLARE @v decimal(20,4) = 3000000000 / 7; SELECT @v AS v",
     "SELECT CAST(TRUNC(3000000000 / 7, 6) AS NUMBER(20, 4)) AS \"v\" FROM DUAL",
     "SELECT CAST(DIV(CAST(3000000000 AS NUMERIC) * 1000000, 7) * 0.000001 AS DECIMAL(20, 4)) AS v"),
    ("a literal above int into money, float, int and bigint", "funcs", "read",
     "DECLARE @m money = 5000000000 / 3; DECLARE @d decimal(18,2) = 10000000000 / 3 * 2; DECLARE @f float = "
     "3000000000 / 7; DECLARE @i int = 3000000000 / 7; DECLARE @b bigint = 3000000000 / 7; "
     "SELECT @m AS m, @d AS d, @f AS f, @i AS i, @b AS b",
     "CAST(TRUNC(10000000000 / 3, 6) * 2 AS NUMBER(18, 2))", "DIV(CAST(10000000000 AS NUMERIC) * 1000000, 3)"),
    ("the largest int divides as int", "funcs", "read",
     "DECLARE @a decimal(20,4) = 2147483647 / 2; DECLARE @b decimal(20,4) = 2147483648 / 3; SELECT @a AS a, @b AS b",
     "SELECT 1073741823.0000 AS \"a\", CAST(TRUNC(2147483648 / 3, 6)", "SELECT 1073741823.0000 AS a, CAST(DIV("),
    ("the minus of 2147483648 / 3 is -715827882.6667", "funcs", "read",
     "DECLARE @c decimal(20,4) = -2147483648 / 3; SELECT @c AS c",
     "SELECT CAST(-( TRUNC(2147483648 / 3, 6) ) AS NUMBER(20, 4)) AS \"c\" FROM DUAL",
     "SELECT CAST(-( DIV(CAST(2147483648 AS NUMERIC) * 1000000, 3) * 0.000001 ) AS DECIMAL(20, 4)) AS c"),
    ("a bigint variable divides as an integer", "funcs", "read",
     "DECLARE @v bigint = 3000000000; DECLARE @w decimal(20,4) = @v / 7; DECLARE @n decimal(20,4) = -@v / 7; "
     "SELECT @w AS w, @n AS n", "SELECT 428571428.0000 AS \"w\", -428571428.0000 AS \"n\" FROM DUAL",
     "SELECT 428571428.0000 AS w, -428571428.0000 AS n"),
    ("a zero has no sign", "funcs", "read",
     "DECLARE @z varchar(30) = 0 * -1; DECLARE @y varchar(30) = -1 * 0.0; SELECT @z AS z, @y AS y",
     "SELECT '0' AS \"z\", '0.0' AS \"y\" FROM DUAL", "SELECT '0' AS z, '0.0' AS y"),
    ("money times money has four decimals", "funcs", "read",
     "DECLARE @m money = 1.2345; DECLARE @p decimal(10,8) = @m * @m; SELECT @p AS p",
     "SELECT 1.52400000 AS \"p\" FROM DUAL", "SELECT 1.52400000 AS p"),
    ("a tab around a float and a money text", "funcs", "read",
     "DECLARE @f float = '\t5'; DECLARE @m money = '5\t'; SELECT @f AS f, @m AS m",
     "SELECT 5.0E0D AS \"f\", 5.0000 AS \"m\" FROM DUAL", "5.0000 AS m"),
    ("a money text with a sign and commas", "funcs", "read",
     "DECLARE @x money = '$5.5'; DECLARE @y money = '1,234.5'; DECLARE @z smallmoney = '-$5'; "
     "SELECT @x AS x, @y AS y, @z AS z", "SELECT 5.5000 AS \"x\", 1234.5000 AS \"y\", -5.0000 AS \"z\" FROM DUAL",
     "SELECT 5.5000 AS x, 1234.5000 AS y, -5.0000 AS z"),
    ("a money text with blanks, an empty one and the rounding", "funcs", "read",
     "DECLARE @a money = ' - $ 1.5 '; DECLARE @b money = ''; DECLARE @c money = '1.23455'; "
     "SELECT @a AS a, @b AS b, @c AS c", "SELECT -1.5000 AS \"a\", 0.0000 AS \"b\", 1.2346 AS \"c\" FROM DUAL",
     "SELECT -1.5000 AS a, 0.0000 AS b, 1.2346 AS c"),
    ("a money text into a column", "dml", "write",
     "DECLARE @m money = '$1,234.565'; UPDATE orders SET total_amount = @m WHERE order_id = 1001",
     "SET TOTAL_AMOUNT = 1234.5650", "SET total_amount = 1234.5650"),
    ("a plain money text", "funcs", "read", "DECLARE @m money = '1234.5'; SELECT @m AS m",
     "SELECT 1234.5000 AS \"m\" FROM DUAL", "SELECT 1234.5000 AS m"),
    ("38 digits are in range", "funcs", "read",
     "DECLARE @s varchar(60) = 99999999999999999999999999999999999998 + 1; SELECT @s AS v",
     "SELECT '99999999999999999999999999999999999999' AS \"v\" FROM DUAL",
     "SELECT '99999999999999999999999999999999999999' AS v"),
    ("38 digits and a float", "funcs", "read",
     "DECLARE @f float = 99999999999999999999999999999999999999 + 1E0; SELECT @f AS v", "1e+38", "1e+38"),
    ("GETDATE into datetime", "select", "read",
     "DECLARE @d datetime = GETDATE(); SELECT order_id FROM orders WHERE order_date < @d AND order_id < 1004",
     "ORDER_DATE < CAST(SYSTIMESTAMP AS TIMESTAMP(3))", "order_date < LOCALTIMESTAMP(3)"),
    ("CURRENT_TIMESTAMP into datetime", "select", "read",
     "DECLARE @d datetime = CURRENT_TIMESTAMP; SELECT order_id FROM orders WHERE order_date < @d",
     "ORDER_DATE < CAST(SYSTIMESTAMP AS TIMESTAMP(3))", "order_date < LOCALTIMESTAMP(3)"),
    ("DATEADD of a datetime variable", "dates", "read",
     "DECLARE @s datetime = '2024-01-31 10:00:00'; DECLARE @e datetime = DATEADD(month, 1, @s); SELECT @e AS e",
     "ADD_MONTHS(", "TIMESTAMP '2024-01-31 10:00:00' + 1 * INTERVAL '1 month'"),
    ("DATEADD of a datetime2 variable and of a text", "dates", "read",
     "DECLARE @s datetime2(3) = '2024-01-01'; DECLARE @e datetime2(3) = DATEADD(millisecond, 1, @s); "
     "DECLARE @f datetime2(3) = DATEADD(millisecond, 1, '2024-01-01'); SELECT @e AS e, @f AS f",
     "NUMTODSINTERVAL(1 / 1000, 'SECOND')", "1 * INTERVAL '1 millisecond'"),
    ("GETDATE minus a day", "dates", "read",
     "DECLARE @a datetime = DATEADD(day, -7, GETDATE()), @b datetime; SET @b = GETDATE() - 1; "
     "SELECT CASE WHEN @a < @b THEN 1 ELSE 0 END AS v", "NUMTODSINTERVAL(-7, 'DAY')",
     "LOCALTIMESTAMP(3) + -7 * INTERVAL '1 day'"),
    ("SYSDATETIME into datetime2", "dates", "read",
     "DECLARE @d datetime2 = SYSDATETIME(); SELECT CASE WHEN @d > '2024-01-01' THEN 1 ELSE 0 END AS v",
     "CAST(SYSTIMESTAMP AS TIMESTAMP(7))", "CAST(LOCALTIMESTAMP AS TIMESTAMP(6))"),
    ("CONVERT with a style into datetime", "dates", "read",
     "DECLARE @d datetime = CONVERT(datetime, '31/01/2024', 103); SELECT @d AS d", "DATE '2024-01-31'",
     "TIMESTAMP '2024-01-31 00:00:00'"),
    ("CONVERT of a date to a text variable", "dates", "read",
     "DECLARE @s varchar(10) = CONVERT(varchar(10), GETDATE(), 120); SELECT @s AS s", "'YYYY-MM-DD HH24:MI:SS'",
     "'YYYY-MM-DD HH24:MI:SS'"),
    ("GETDATE into date without a catalogue", None, "read",
     "DECLARE @d date = GETDATE(); SELECT CASE WHEN @d > '2024-01-01' THEN 1 ELSE 0 END AS v",
     "TRUNC(CAST(SYSTIMESTAMP AS TIMESTAMP(3))) > DATE '2024-01-01'",
     "CAST(LOCALTIMESTAMP(3) AS DATE) > DATE '2024-01-01'"),
    ("a text beside a number", None, "read", "SELECT '5' + '2' AS a, '5' * 2 AS b, 7 - '2' AS c",
     "SELECT '5' || '2' AS \"a\", 5 * 2 AS \"b\", 7 - 2 AS \"c\" FROM DUAL",
     "SELECT '5' || '2' AS a, 5 * 2 AS b, 7 - 2 AS c"),
]

STATEMENTS = [
    ("STRING_SPLIT keeps its rule", "select", "read", "SELECT value FROM STRING_SPLIT('a,b', ',')",
     "REGEXP_SUBSTR('a,b'", "REGEXP_SPLIT_TO_TABLE('a,b', ',')"),
    ("DROP VIEW IF EXISTS", "dml", "write", "DROP VIEW IF EXISTS v_none", "EXECUTE IMMEDIATE 'DROP VIEW v_none'",
     "DROP VIEW IF EXISTS v_none"),
    ("DROP SEQUENCE IF EXISTS", "dml", "write", "DROP SEQUENCE IF EXISTS seq_none", None,
     "DROP SEQUENCE IF EXISTS seq_none"),
    ("DROP of two tables", "dml", "write", "DROP TABLE t_kv, m_target", None, "DROP TABLE t_kv, m_target"),
    ("CREATE OR ALTER VIEW", "dml", "write",
     "CREATE OR ALTER VIEW v_kv_new AS SELECT k, n FROM t_kv WHERE n > 1", "CREATE OR REPLACE VIEW v_kv_new AS",
     "CREATE OR REPLACE VIEW v_kv_new AS"),
    ("DROP TABLE has the spelling of the catalogue", "select", "write", "DROP TABLE IF EXISTS widgets",
     "EXECUTE IMMEDIATE 'DROP TABLE WIDGETS'", "DROP TABLE IF EXISTS \"Widgets\""),
    ("ALTER TABLE has the spelling of the catalogue", "select", "write",
     "ALTER TABLE Widgets ALTER COLUMN [Unit Price] decimal(10,2) NULL", "ALTER TABLE WIDGETS MODIFY",
     "ALTER TABLE \"Widgets\" ALTER COLUMN \"Unit Price\" TYPE numeric(10,2)"),
    ("ALTER TABLE in another spelling", "select", "write",
     "ALTER TABLE widgets ALTER COLUMN [unit price] decimal(10,2) NULL", "ALTER TABLE WIDGETS MODIFY",
     "ALTER TABLE \"Widgets\" ALTER COLUMN \"Unit Price\""),
    ("DROP TABLE of an unknown table", "select", "write", "DROP TABLE IF EXISTS NoSuchWidget",
     "DROP TABLE NoSuchWidget", "DROP TABLE IF EXISTS NoSuchWidget"),
    ("UPDATE has the spelling of the catalogue", "select", "write",
     "UPDATE Widgets SET [Name] = N'Delta' WHERE WidgetId = 1", "UPDATE WIDGETS SET NAME",
     "UPDATE \"Widgets\" SET \"Name\""),
    ("SELECT INTO of a UNION ALL", "dml", "write",
     "SELECT customer_id INTO s2_new1 FROM customers UNION ALL SELECT product_id FROM products",
     "CREATE TABLE s2_new1 AS SELECT * FROM ( SELECT CUSTOMER_ID FROM CUSTOMERS UNION ALL SELECT PRODUCT_ID FROM "
     "PRODUCTS )",
     "SELECT * INTO s2_new1 FROM ( SELECT customer_id FROM customers UNION ALL SELECT product_id FROM products )"),
    ("SELECT INTO of a UNION of texts", "dml", "write",
     "SELECT k AS c INTO s2_new2 FROM t_kv UNION SELECT val FROM m_target WHERE id < 3",
     "CREATE TABLE s2_new2 AS SELECT * FROM ( SELECT MIN(", "SELECT * INTO s2_new2 FROM ( SELECT MIN("),
    ("SELECT INTO of a UNION ALL with an ORDER BY", "dml", "write",
     "SELECT customer_id INTO n1 FROM customers UNION ALL SELECT product_id FROM products ORDER BY customer_id",
     ") u_ ORDER BY CUSTOMER_ID NULLS FIRST", ") AS u_ ORDER BY customer_id NULLS FIRST"),
    ("SELECT INTO of a WITH and a UNION", "dml", "write",
     "WITH c AS (SELECT customer_id FROM customers) SELECT customer_id INTO n1 FROM c UNION SELECT product_id FROM "
     "products", "CREATE TABLE n1 AS WITH c AS (", ") SELECT * INTO n1 FROM ( SELECT customer_id FROM c UNION"),
    ("SELECT INTO with the name of a CTE", "select", "write",
     "WITH snap AS (SELECT 1 AS x) SELECT x INTO snap FROM snap",
     "CREATE TABLE snap AS WITH snap AS ( SELECT 1 AS x FROM DUAL ) SELECT x FROM snap",
     "WITH snap AS ( SELECT 1 AS x ) SELECT x INTO snap FROM snap"),
    ("SELECT INTO with the name of a CTE in another spelling", "select", "write",
     "WITH [My Snap] AS (SELECT 1 AS x) SELECT x INTO [my snap] FROM [My Snap]",
     "CREATE TABLE \"my snap\" AS WITH \"My Snap\" AS (", "SELECT x INTO \"my snap\" FROM \"My Snap\""),
    ("SELECT INTO of a derived UNION", "dml", "write",
     "SELECT * INTO s2_new4 FROM (SELECT customer_id FROM customers UNION ALL SELECT product_id FROM products) AS t",
     "CREATE TABLE s2_new4 AS SELECT * FROM (", "SELECT * INTO s2_new4 FROM ("),
    ("VALUES in a WITH", "dml", "read",
     "WITH x (id) AS (SELECT v FROM (VALUES (1), (2)) AS t(v)) SELECT id FROM x ORDER BY id", "SELECT id FROM x",
     "SELECT id FROM x"),
]


CTES = [
    ("a constant assignment reads the CTE of its statement", "select", "read",
     "DECLARE @n int; WITH c AS (SELECT 1 AS x) SELECT @n = (SELECT COUNT(*) FROM c) FROM c; "
     "WITH c AS (SELECT 1 AS x UNION ALL SELECT 2) SELECT @n AS n FROM c",
     "THEN ( WITH c AS ( SELECT 1 AS x FROM DUAL ) SELECT COUNT(*) FROM c ) ELSE CAST(NULL AS INT) END AS \"n\" FROM c",
     "THEN CAST(( WITH c AS ( SELECT 1 AS x ) SELECT COUNT(*) FROM c ) AS INT) ELSE CAST(NULL AS INT) END AS n FROM c"),
    ("a CTE with the name of a table in a constant assignment", "select", "read",
     "DECLARE @n int; WITH orders AS (SELECT 1 AS x) SELECT @n = (SELECT COUNT(*) FROM orders) FROM orders; "
     "SELECT @n AS n", "THEN ( WITH orders AS ( SELECT 1 AS x FROM DUAL ) SELECT COUNT(*) FROM orders )",
     "THEN CAST(( WITH orders AS ( SELECT 1 AS x ) SELECT COUNT(*) FROM orders ) AS INT)"),
    ("an assignment without FROM reads the CTE", "select", "read",
     "DECLARE @n int; WITH orders AS (SELECT 1 AS x) SELECT @n = (SELECT COUNT(*) FROM orders); SELECT @n AS n",
     "SELECT ( WITH orders AS ( SELECT 1 AS x FROM DUAL ) SELECT COUNT(*) FROM orders ) AS \"n\" FROM DUAL",
     "SELECT CAST(( WITH orders AS ( SELECT 1 AS x ) SELECT COUNT(*) FROM orders ) AS INT) AS n"),
    ("the WHERE of an assignment without FROM reads the CTE", "select", "read",
     "DECLARE @n int = 0; WITH orders AS (SELECT 1 AS x WHERE 1 = 0) SELECT @n = 1 WHERE EXISTS (SELECT 1 FROM "
     "orders); SELECT @n AS n",
     "CASE WHEN EXISTS( WITH orders AS ( SELECT 1 AS x FROM DUAL WHERE 1 = 0 ) SELECT 1 FROM orders ) THEN 1 ELSE 0",
     "CASE WHEN EXISTS( WITH orders AS ( SELECT 1 AS x WHERE 1 = 0 ) SELECT 1 FROM orders ) THEN 1 ELSE 0 END"),
    ("a query of the CTE beside an aggregate", "select", "read",
     "DECLARE @n int, @m int; WITH c AS (SELECT 1 AS x) SELECT @n = COUNT(*), @m = (SELECT COUNT(*) FROM c) FROM c; "
     "WITH c AS (SELECT 1 AS x UNION ALL SELECT 2) SELECT @n AS n, @m AS m FROM c",
     "( WITH c AS ( SELECT 1 AS x FROM DUAL ) SELECT COUNT(*) FROM c ) AS \"m\" FROM c",
     "CAST(( WITH c AS ( SELECT 1 AS x ) SELECT COUNT(*) FROM c ) AS INT) AS m FROM c"),
    ("two queries of a CTE share one WITH", "select", "read",
     "DECLARE @n int; WITH c AS (SELECT 1 AS x) SELECT @n = (SELECT COUNT(*) FROM c) + (SELECT MAX(x) FROM c); "
     "SELECT @n AS n",
     "SELECT ( WITH c AS ( SELECT 1 AS x FROM DUAL ) SELECT CASE WHEN NOT ( SELECT COUNT(*) FROM c ) + ( SELECT MAX(x) "
     "FROM c ) BETWEEN",
     "( WITH c AS ( SELECT 1 AS x ) SELECT CAST(( SELECT COUNT(*) FROM c ) AS INT) + ( SELECT MAX(x) FROM c ) )"),
    ("two queries of a CTE in a WHERE share one WITH", "select", "read",
     "DECLARE @n int = 0; WITH c AS (SELECT 1 AS x) SELECT @n = 1 WHERE EXISTS (SELECT 1 FROM c) AND 1 = (SELECT "
     "COUNT(*) FROM c); SELECT @n AS n",
     "CASE WHEN EXISTS( WITH c AS ( SELECT 1 AS x FROM DUAL ) SELECT 1 FROM DUAL WHERE EXISTS( SELECT 1 FROM c ) AND 1 "
     "= ( SELECT COUNT(*) FROM c ) ) THEN 1 ELSE 0 END",
     "CASE WHEN EXISTS( WITH c AS ( SELECT 1 AS x ) SELECT 1 WHERE EXISTS( SELECT 1 FROM c ) AND 1 = ( SELECT "
     "COUNT(*) FROM c ) ) THEN 1 ELSE 0 END"),
    ("a variable inside the CTE of a WHERE", "select", "read",
     "DECLARE @k int = 1, @n int = 0; WITH c AS (SELECT 1 AS x WHERE @k = 1) SELECT @n = 1 WHERE EXISTS (SELECT 1 "
     "FROM c); SELECT @n AS n",
     "EXISTS( WITH c AS ( SELECT 1 AS x FROM DUAL WHERE 1 = 1 ) SELECT 1 FROM c )",
     "EXISTS( WITH c AS ( SELECT 1 AS x WHERE 1 = 1 ) SELECT 1 FROM c )"),
    ("a CTE reads the value from before the assignment", "select", "read",
     "DECLARE @a int = 4; WITH c AS (SELECT @a AS x) SELECT @a = (SELECT x FROM c); SELECT @a AS a",
     "( WITH c AS ( SELECT 4 AS x FROM DUAL ) SELECT x FROM c )", "( WITH c AS ( SELECT 4 AS x ) SELECT x FROM c )"),
    ("a later CTE does not take the table of a value", "select", "read",
     "DECLARE @k int = (SELECT COUNT(*) FROM orders); WITH orders AS (SELECT 1 AS x) SELECT @k AS k FROM orders",
     "SELECT ( SELECT COUNT(*) FROM ORDERS ) AS \"k\" FROM orders_cte orders",
     "SELECT CAST(( SELECT COUNT(*) FROM public.orders ) AS INT) AS k FROM orders"),
    ("a later CTE does not take the table of an assignment", "select", "read",
     "DECLARE @k int; SELECT @k = COUNT(*) FROM orders; WITH orders AS (SELECT 1 AS x) SELECT @k AS k FROM orders",
     "SELECT ( SELECT COUNT(*) FROM ORDERS ) AS \"k\" FROM orders_cte orders",
     "SELECT CAST(( SELECT COUNT(*) FROM public.orders ) AS INT) AS k FROM orders"),
]

GUARD = "WHEN {bounds} THEN {value} ELSE CAST(( {value} ) * 1000 AS DECIMAL(2)) END AS SMALLINT) )"
TWO = GUARD.format(bounds="CAST(2 AS SMALLINT) + 1 BETWEEN 0 AND 255", value="CAST(2 AS SMALLINT) + 1")
SMALL_INTS = [
    ("tinyint + bit divides as an integer", "select", "read", "DECLARE @t tinyint = 2, @b bit = 1; SELECT (@t + @b) / "
     "2 AS v", "SELECT TRUNC( ( CASE WHEN 2 + 1 BETWEEN 0 AND 255", TWO + " / 2 AS v"),
    ("tinyint + bit is an integer operand of &", "select", "read",
     "DECLARE @t tinyint = 2, @b bit = 1; SELECT (@t + @b) & 1 AS v", "BITAND( ( CASE WHEN 2 + 1 BETWEEN 0 AND 255",
     TWO + " & 1 ) AS v"),
    ("a column divided by tinyint + bit", "select", "read",
     "DECLARE @t tinyint = 2, @b bit = 1; SELECT order_id / (@t + @b) AS v FROM orders", None,
     "SELECT order_id / ( CAST(CASE " + TWO + " AS v FROM orders"),
    ("tinyint + tinyint divides as an integer", "select", "read", "DECLARE @t tinyint = 3; SELECT (@t + @t) / 4 AS v",
     "SELECT TRUNC( ( CASE WHEN 3 + 3 BETWEEN 0 AND 255", "* 1000 AS DECIMAL(2)) END AS SMALLINT) ) / 4 AS v"),
    ("tinyint * smallint divides as an integer", "select", "read",
     "DECLARE @t tinyint = 3, @s smallint = 5; SELECT (@t * @s) / 4 AS v", "BETWEEN -32768 AND 32767",
     "* 1000 AS DECIMAL(2)) END AS SMALLINT) ) / 4 AS v"),
    ("a tinyint column + a tinyint variable divides as an integer", "dml", "read",
     "DECLARE @t tinyint = 3; SELECT (t_ti + @t) / 4 AS v FROM w_matrix", "SELECT TRUNC( ( CASE WHEN T_TI + 3 BETWEEN",
     "* 1000 AS DECIMAL(2)) END AS SMALLINT) ) / 4 AS v FROM w_matrix"),
]

INT_MIN = "DECLARE @d decimal(10,0) = 2147483648; "
INT_MINS = [
    ("minus a decimal of 2147483648 minus 1 is decimal", "select", "read",
     INT_MIN + "DECLARE @c decimal(12,0) = -@d - 1; SELECT @c AS v", "SELECT -2147483649 AS \"v\" FROM DUAL",
     "SELECT -2147483649 AS v"),
    ("minus a bigint of 2147483648 times 2 is bigint", "select", "read",
     "DECLARE @b bigint = 2147483648; DECLARE @c bigint = -@b * 2; SELECT @c AS v",
     "SELECT -4294967296 AS \"v\" FROM DUAL", "SELECT CAST(-4294967296 AS BIGINT) AS v"),
    ("minus a decimal of 2147483648 divides as decimal", "select", "read", INT_MIN + "SELECT -@d / 5 AS v",
     "SELECT TRUNC(-2147483648 / 5, 6) AS \"v\" FROM DUAL",
     "SELECT DIV(( -CAST(2147483648 AS NUMERIC) ) * 1000000, 5) * 0.000001 AS v"),
    ("the quotient of minus a decimal of 2147483648 in a variable", "select", "read",
     INT_MIN + "DECLARE @v decimal(12,2) = -@d / 5; SELECT @v AS v",
     "SELECT CAST(TRUNC(-2147483648 / 5, 6) AS NUMBER(12, 2)) AS \"v\" FROM DUAL",
     "SELECT CAST(DIV(( -CAST(2147483648 AS NUMERIC) ) * 1000000, 5) * 0.000001 AS DECIMAL(12, 2)) AS v"),
    ("the literal -2147483648 divides as decimal", None, "read", "SELECT -2147483648 / 5 AS v",
     "SELECT -( TRUNC(2147483648 / 5, 6) ) AS \"v\" FROM DUAL",
     "SELECT -( DIV(CAST(2147483648 AS NUMERIC) * 1000000, 5) * 0.000001 ) AS v"),
    ("the minus stands before a chain of factors", None, "read", "SELECT 1 - -2147483648 / 5 * 2 % 7 AS v",
     "SELECT 1 - -( MOD(TRUNC(2147483648 / 5, 6) * 2, 7) ) AS \"v\" FROM DUAL",
     "SELECT 1 - -( DIV(CAST(2147483648 AS NUMERIC) * 1000000, 5) * 0.000001 * 2 % 7 ) AS v"),
    ("two signs before 2147483648 / 5", None, "read", "SELECT - -2147483648 / 5 AS v",
     "SELECT -( -( TRUNC(2147483648 / 5, 6) ) ) AS \"v\" FROM DUAL",
     "SELECT -( -( DIV(CAST(2147483648 AS NUMERIC) * 1000000, 5) * 0.000001 ) ) AS v"),
    ("the literal (-2147483648) is int", None, "read", "SELECT (-2147483648) / 5 AS v",
     "SELECT TRUNC(( -2147483648 ) / 5) AS \"v\" FROM DUAL", "SELECT ( -2147483648 ) / 5 AS v"),
    ("an int variable of -2147483648 divides as int", "select", "read",
     "DECLARE @i int = -2147483648; SELECT @i / 5 AS v", "SELECT TRUNC(-2147483648 / 5) AS \"v\" FROM DUAL",
     "SELECT -2147483648 / 5 AS v"),
]

BEFORE_1753, BEFORE_1900 = "< DATE '1753-01-01' THEN", "< DATE '1900-01-01' THEN"
LATE = ">= DATE '2079-06-07' THEN"
DATES = [
    ("DATETRUNC of a date into datetime", "dates", "read",
     "DECLARE @d date = '16000101'; DECLARE @e datetime = DATETRUNC(month, @d); SELECT @e AS e", BEFORE_1753,
     BEFORE_1753),
    ("DATEADD of a date into datetime", "dates", "read",
     "DECLARE @d date = '16000101'; DECLARE @e datetime = DATEADD(day, 1, @d); SELECT @e AS e", BEFORE_1753,
     BEFORE_1753),
    ("DATEADD of a date into smalldatetime", "dates", "read",
     "DECLARE @d date = '18000101'; DECLARE @e smalldatetime = DATEADD(day, 1, @d); SELECT @e AS e", BEFORE_1900,
     BEFORE_1900),
    ("CAST to date into datetime", "select", "read",
     "DECLARE @e datetime = CAST('16000101' AS date); SELECT @e AS e", BEFORE_1753, BEFORE_1753),
    ("a date column into datetime", "select", "read",
     "DECLARE @e datetime = (SELECT MIN(launched_on) FROM products); SELECT @e AS e",
     "CASE WHEN v01_g1.v01_x " + BEFORE_1753, "CASE WHEN v01_g1.v01_x " + BEFORE_1753),
    ("a date column into smalldatetime", "select", "read",
     "DECLARE @e smalldatetime = (SELECT MIN(launched_on) FROM products); SELECT @e AS e",
     "WHEN v01_g1.v01_x " + LATE, "WHEN v01_g1.v01_x " + LATE),
    ("the last row of a date column into datetime", "select", "read",
     "DECLARE @e datetime; SELECT TOP 1 @e = launched_on FROM products ORDER BY product_id; SELECT @e AS e",
     BEFORE_1753, BEFORE_1753),
    ("EOMONTH into datetime", "select", "read",
     "DECLARE @d date = '16000101'; DECLARE @e datetime = EOMONTH(@d); SELECT @e AS e", BEFORE_1753, BEFORE_1753),
    ("DATEFROMPARTS into datetime", "select", "read",
     "DECLARE @e datetime = DATEFROMPARTS(1600, 1, 1); SELECT @e AS e", BEFORE_1753, BEFORE_1753),
    ("a date column into datetime2 has no range", "select", "read",
     "DECLARE @e datetime2(3) = (SELECT MIN(launched_on) FROM products); SELECT @e AS e",
     "SELECT CAST(( SELECT MIN(LAUNCHED_ON) FROM PRODUCTS ) AS TIMESTAMP(3)) AS \"e\" FROM DUAL",
     "SELECT CAST(( SELECT MIN(launched_on) FROM products ) AS TIMESTAMP(3)) AS e"),
]

SETTINGS = [
    ("a text condition after SET DATEFORMAT", "select", "read",
     "DECLARE @n int = (SELECT COUNT(*) FROM orders WHERE status = 'CANCEL'); SET DATEFORMAT dmy; SELECT @n AS n",
     "( SELECT COUNT(*) FROM ORDERS WHERE", "( SELECT COUNT(*) FROM orders WHERE"),
    ("a text condition with a digit after SET LANGUAGE", "select", "read",
     "DECLARE @n int; SELECT @n = MAX(order_id) FROM orders WHERE status <> 'A1' AND order_id > 5; SET LANGUAGE "
     "british; SELECT @n AS n", "AND ORDER_ID > 5 ) AS \"n\"", "AND order_id > 5 ) AS n"),
    ("a join after SET DATEFORMAT", "select", "read",
     "DECLARE @n int = (SELECT COUNT(*) FROM orders o JOIN customers c ON c.customer_id = o.customer_id); "
     "SET DATEFORMAT dmy; SELECT @n AS n", "JOIN CUSTOMERS c ON", "JOIN customers AS c ON"),
    ("BETWEEN of numbers after SET DATEFORMAT", "select", "read",
     "DECLARE @n int = (SELECT COUNT(*) FROM orders WHERE order_id BETWEEN 1 AND 5); SET DATEFORMAT dmy; "
     "SELECT @n AS n",
     "WHERE ORDER_ID BETWEEN 1 AND 5", "WHERE order_id BETWEEN 1 AND 5"),
    ("LIKE after SET DATEFORMAT", "select", "read",
     "DECLARE @n int = (SELECT COUNT(*) FROM orders WHERE status LIKE 'C%'); SET DATEFORMAT dmy; SELECT @n AS n",
     "LIKE 'C%'", "LIKE 'C%'"),
    ("ISNULL and ABS of a number after SET DATEFORMAT", "select", "read",
     "DECLARE @n int = (SELECT ISNULL(ABS(MAX(order_id)), 0) + 1 FROM orders); SET DATEFORMAT dmy; SELECT @n AS n",
     "COALESCE(ABS(MAX(ORDER_ID)), 0) + 1", "COALESCE(ABS(MAX(order_id)), 0) + 1"),
    ("a CASE of texts after SET LANGUAGE", "select", "read",
     "DECLARE @n int = (SELECT SUM(CASE WHEN status = 'PAID' THEN 1 ELSE 0 END) FROM orders); SET LANGUAGE british; "
     "SELECT @n AS n", "THEN 1 ELSE 0 END ) ) ) + 10 AS NUMBER(1)) END FROM ORDERS )", "SUM(CASE WHEN"),
    ("a date text that every DATEFORMAT reads in one way", "select", "read",
     "DECLARE @n int = (SELECT COUNT(*) FROM orders WHERE order_date >= '20240102' AND order_date < "
     "'2024-02-01T00:00:00'); SET DATEFORMAT dmy; SELECT @n AS n",
     "'2024-01-02", "order_date >= TIMESTAMP '2024-01-02 00:00:00' AND order_date < TIMESTAMP '2024-02-01 00:00:00'"),
    ("an ISO text with an offset after SET DATEFORMAT", "dates", "read",
     "DECLARE @m int = DATEPART(month, CAST('2024-01-02 13:05 +08:00' AS datetimeoffset)); SET DATEFORMAT dmy; "
     "SELECT @m AS m", "'2024-01-02 13:05:00'", "TIMESTAMP '2024-01-02 13:05:00'"),
    ("a NULL and a text in one set after SET DATEFORMAT", "select", "read",
     "DECLARE @n int = CASE WHEN '01/02/2024' IN (SELECT NULL UNION ALL SELECT 'a') THEN 1 ELSE 0 END; SET DATEFORMAT "
     "dmy; SELECT @n AS n", "CASE WHEN '01/02/2024' IN (", "CASE WHEN '01/02/2024' IN ("),
    ("a text with a style that names its order", "select", "read",
     "DECLARE @n int = (SELECT COUNT(*) FROM orders WHERE order_date > CONVERT(datetime, '03/04/2024', 103)); "
     "SET DATEFORMAT dmy; SELECT @n AS n", "'2024-04-03", "'2024-04-03"),
    ("a value goes back to its DATEFORMAT", "select", "read",
     "SET DATEFORMAT dmy; DECLARE @a int = (SELECT COUNT(*) FROM orders WHERE order_date > '01/02/2024'); "
     "SET DATEFORMAT mdy; DECLARE @b int = @a + 1; SET DATEFORMAT dmy; SELECT @b AS n", "'2024-02-01", "'2024-02-01"),
    ("the month of a date after SET DATEFIRST", "select", "read",
     "DECLARE @m int = (SELECT MAX(DATEPART(month, order_date)) FROM orders); SET DATEFIRST 1; SELECT @m AS m",
     "EXTRACT(MONTH FROM", "EXTRACT(MONTH FROM"),
    ("the ISO week of a date after SET DATEFIRST", "select", "read",
     "DECLARE @m int = (SELECT MAX(DATEPART(iso_week, order_date)) FROM orders); SET DATEFIRST 1; SELECT @m AS m",
     "'IW'", "EXTRACT(WEEK FROM"),
    ("FORMAT with a culture after SET LANGUAGE", "select", "read",
     "DECLARE @s varchar(20) = (SELECT FORMAT(MAX(order_date), 'd', 'en-US') FROM orders); SET LANGUAGE british; "
     "SELECT @s AS s", "TO_CHAR(MAX(ORDER_DATE), 'FMMM/", "TO_CHAR(MAX(order_date), 'FMMM/FMDD/YYYY')"),
]

ROWS = [
    ("a random order below TOP decides no row", "select", "read",
     "DECLARE @n int = 0; SELECT TOP 1 @n = order_id FROM (SELECT TOP 5 order_id FROM orders WHERE order_id > 5 ORDER "
     "BY NEWID()) AS t ORDER BY order_id; SELECT @n AS a", "CASE WHEN EXISTS(", "CASE WHEN EXISTS("),
    ("a random order of the assignment decides no row", "select", "read",
     "DECLARE @n int = 0; SELECT TOP 1 @n = order_id FROM orders ORDER BY NEWID(); SELECT @n AS a",
     "CASE WHEN EXISTS( SELECT 1 FROM ORDERS )", "CASE WHEN EXISTS( SELECT 1 FROM orders )"),
    ("a random column that no condition reads", "select", "read",
     "DECLARE @n int = 0; SELECT TOP 1 @n = order_id FROM (SELECT order_id, g FROM (SELECT order_id, RAND() AS g FROM "
     "orders) AS s) AS t WHERE order_id > 5 ORDER BY order_id; SELECT @n AS a", "CASE WHEN EXISTS(",
     "CASE WHEN EXISTS("),
    ("a random column of a union that no condition reads", "select", "read",
     "DECLARE @n int = 0; SELECT TOP 1 @n = x FROM (SELECT order_id AS x, RAND() AS g FROM orders UNION ALL SELECT 5, "
     "RAND()) AS t WHERE x > 1 ORDER BY x; SELECT @n AS a", "CASE WHEN EXISTS(", "CASE WHEN EXISTS("),
    ("a random column of the name of a source column", "select", "read",
     "DECLARE @n bigint = 0; SELECT TOP 1 @n = q.z FROM (SELECT RAND() AS a, s.a AS z FROM (VALUES (2)) s(a)) q WHERE q.z "
     "= 2; SELECT @n AS n", "CASE WHEN EXISTS(", "CASE WHEN EXISTS("),
    ("a random column of the name of a column that its own query reads", "select", "read",
     "DECLARE @n int = 0; SELECT TOP 1 @n = q.src_id FROM (SELECT NEWID() AS order_id, order_id AS src_id FROM orders "
     "WHERE order_id > 5) q ORDER BY q.src_id; SELECT @n AS n", "CASE WHEN EXISTS(", "CASE WHEN EXISTS("),
    ("a star beside a random column that no condition reads", "select", "read",
     "DECLARE @n int = 0; SELECT TOP 1 @n = q.order_id FROM (SELECT s.* FROM (SELECT RAND() AS a, order_id FROM orders) s) "
     "q WHERE q.order_id > 5 ORDER BY q.order_id; SELECT @n AS n", "CASE WHEN EXISTS(", "CASE WHEN EXISTS("),
    ("a random row of a union that TOP takes", None, "read",
     "DECLARE @n bigint = 7; SELECT TOP 1 @n = k FROM (SELECT 1 AS k UNION SELECT CASE WHEN RAND() < 0.5 THEN 1 ELSE 2 "
     "END) t ORDER BY k; SELECT @n AS n", None, "CASE WHEN EXISTS("),
    ("a random row of a union of all rows after an OFFSET", None, "read",
     "DECLARE @n bigint = 7; SELECT @n = k FROM (SELECT 1 AS k UNION ALL SELECT CASE WHEN RAND() < 0.5 THEN 1 ELSE 2 "
     "END) t ORDER BY k OFFSET 1 ROWS; SELECT @n AS n", None, "CASE WHEN EXISTS("),
    ("a text key beside a text", "dml", "read",
     "DECLARE @n int; SELECT @n = n FROM t_kv WHERE k = '1' AND (n = 7 OR n = 8); SELECT @n AS n",
     "SELECT ( SELECT N FROM T_KV WHERE", "SELECT ( SELECT n FROM t_kv WHERE"),
    ("a text key beside a text variable", "dml", "read",
     "DECLARE @k varchar(10) = '1', @n int; SELECT @n = n FROM t_kv WHERE k = @k; SELECT @n AS n",
     "SELECT ( SELECT N FROM T_KV WHERE", "SELECT ( SELECT n FROM t_kv WHERE"),
    ("a number key beside a text", "select", "read",
     "DECLARE @n int; SELECT @n = customer_id FROM orders WHERE order_id = '1001'; SELECT @n AS n",
     "WHERE ORDER_ID = 1001", "WHERE order_id = 1001"),
    ("TOP 100 PERCENT of a constant", "select", "read",
     "DECLARE @n int = 0; SELECT TOP (100) PERCENT @n = 1 FROM orders ORDER BY order_id; SELECT @n AS n",
     "CASE WHEN EXISTS( SELECT 1 FROM ORDERS )", "CASE WHEN EXISTS( SELECT 1 FROM orders )"),
]
LAST_KEY = {"oracle": "v01_t ORDER BY v01_t.v01_k1 DESC NULLS LAST FETCH FIRST 1 ROWS ONLY )",
            "postgres": "AS v01_t ORDER BY v01_t.v01_k1 DESC NULLS LAST LIMIT 1 )"}
SKIPPED_ROWS = [
    ("the last row after an OFFSET is 1020", "select", "read",
     "DECLARE @a int; SELECT @a = order_id FROM orders ORDER BY order_id OFFSET 5 ROWS; SELECT @a AS a",
     "ORDER BY ORDER_ID NULLS FIRST OFFSET 5 ROWS ) " + LAST_KEY["oracle"] + " AS",
     "ORDER BY order_id NULLS FIRST OFFSET 5 ) " + LAST_KEY["postgres"] + " AS INT) AS a"),
    ("the last row after OFFSET and FETCH is 1005", "select", "read",
     "DECLARE @a int; SELECT @a = order_id FROM orders ORDER BY order_id OFFSET 2 ROWS FETCH NEXT 3 ROWS ONLY; "
     "SELECT @a AS a", "NULLS FIRST OFFSET 2 ROWS FETCH NEXT 3 ROWS ONLY ) " + LAST_KEY["oracle"],
     "NULLS FIRST OFFSET 2 FETCH NEXT 3 ROWS ONLY ) " + LAST_KEY["postgres"]),
    ("the last row after OFFSET and ROWCOUNT is 1007", "select", "read",
     "DECLARE @a int; SET ROWCOUNT 2; SELECT @a = order_id FROM orders ORDER BY order_id OFFSET 5 ROWS; "
     "SET ROWCOUNT 0; SELECT @a AS a", "NULLS FIRST OFFSET 5 ROWS FETCH FIRST 2 ROWS ONLY ) " + LAST_KEY["oracle"],
     "NULLS FIRST LIMIT 2 OFFSET 5 ) " + LAST_KEY["postgres"]),
    ("an OFFSET past the last row keeps the 7", "select", "read",
     "DECLARE @a int = 7; SELECT @a = order_id FROM orders ORDER BY order_id OFFSET 100 ROWS; SELECT @a AS a",
     "SELECT CASE WHEN EXISTS( SELECT 1 FROM ORDERS OFFSET 100 ROWS ) THEN (",
     "SELECT CASE WHEN EXISTS( SELECT 1 FROM orders OFFSET 100 ) THEN CAST(("),
    ("an earlier value after an OFFSET", "select", "read",
     "DECLARE @a int = 7; SELECT @a = order_id FROM orders ORDER BY order_id OFFSET 100 ROWS; SELECT @a AS a",
     LAST_KEY["oracle"] + " ELSE 7 END AS", LAST_KEY["postgres"] + " AS INT) ELSE 7 END AS a"),
    ("an OFFSET past the row of an aggregate keeps the 7", "select", "read",
     "DECLARE @a int = 7; SELECT @a = COUNT(*) FROM orders ORDER BY (SELECT NULL) OFFSET 1 ROWS; SELECT @a AS a",
     "SELECT CASE WHEN EXISTS( SELECT COUNT(*) FROM ORDERS OFFSET 1 ROWS ) THEN (",
     "SELECT CASE WHEN EXISTS( SELECT COUNT(*) FROM orders OFFSET 1 ) THEN CAST(("),
    ("a time variable beside a text key", "dml", "read",
     "DECLARE @t time(0) = '12:00', @n int; SELECT @n = n FROM t_kv WHERE k = @t ORDER BY n OFFSET 0 ROWS; "
     "SELECT @n AS n", LAST_KEY["oracle"], LAST_KEY["postgres"]),
    ("a column of the name of the value", None, "read",
     "DECLARE @x int; SELECT @x = n FROM (VALUES (1, 2), (2, 1)) t(n, v01_v) ORDER BY v01_v OFFSET 1 ROWS; SELECT @x AS x",
     None, "SELECT v01_t.v01_v_ FROM ( SELECT n AS v01_v_, v01_v AS v01_k1 FROM"),
    ("a column of the name of a key", None, "read",
     "DECLARE @x int; SELECT @x = n FROM (VALUES (1, 2, 9), (2, 1, 8)) t(n, v01_k2, z) ORDER BY v01_k2, z OFFSET 1 ROWS; "
     "SELECT @x AS x", None, "v01_k2 AS v01_k1, z AS v01_k2_ FROM"),
    ("a column of the name of the value of one row", None, "read",
     "DECLARE @x int; SELECT TOP 1 @x = n + 1 FROM (VALUES (1, 2), (2, 1)) t(n, v01_v) ORDER BY v01_v; SELECT @x AS x",
     None, "SELECT n + 1 AS v01_v_ FROM"),
    ("two variables of one row after an OFFSET", "select", "read",
     "DECLARE @a int, @b int; SELECT @a = order_id, @b = customer_id FROM orders ORDER BY order_id OFFSET 3 ROWS; "
     "SELECT @a AS a, @b AS b", "SELECT CUSTOMER_ID AS v01_v, ORDER_ID AS v01_k1 FROM ORDERS ORDER BY ORDER_ID NULLS "
     "FIRST OFFSET 3 ROWS ) " + LAST_KEY["oracle"], "SELECT customer_id AS v01_v, order_id AS v01_k1 FROM orders ORDER "
     "BY order_id NULLS FIRST OFFSET 3 ) " + LAST_KEY["postgres"]),
]


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("category, mode, tsql, oracle, postgres", _rows(
    VALUES + BITS + FOLDS + STATEMENTS + CTES + SMALL_INTS + INT_MINS + DATES + SETTINGS + ROWS + SKIPPED_ROWS))
def test_translation_holds(category, mode, tsql, oracle, postgres, target):
    expected = oracle if target == "oracle" else postgres
    if expected is None:
        pytest.skip("the row has no text for this target")
    assert expected in _sql(category, mode, tsql, target)


@pytest.mark.parametrize("tsql, plain", [
    ("SET ROWCOUNT 1; (SELECT 1 AS v UNION ALL SELECT 1)", "SET ROWCOUNT 1; SELECT 1 AS v UNION ALL SELECT 1"),
    ("SET ROWCOUNT 1; ((SELECT 1 AS v UNION ALL SELECT 1))", "SET ROWCOUNT 1; SELECT 1 AS v UNION ALL SELECT 1"),
    ("(SELECT TOP 1 customer_id FROM customers ORDER BY customer_id)",
     "SELECT TOP 1 customer_id FROM customers ORDER BY customer_id"),
    ("(SELECT TOP 1 o.order_id, l.order_id FROM orders o JOIN order_lines l ON l.order_id = o.order_id)",
     "SELECT TOP 1 o.order_id, l.order_id FROM orders o JOIN order_lines l ON l.order_id = o.order_id")])
def test_a_statement_in_parentheses_has_none_on_oracle(tsql, plain):
    assert _sql("select", "read", tsql, "oracle") == _sql("select", "read", plain, "oracle")


ALL = "both"
SETTING = "holds a value that SQL Server computes under"
NO_FROM = "without FROM raises Msg 156"
LAST_ROW = "would come from an undefined row"
RANDOM_ROW = "decides whether SELECT @a = .. finds a row"
NO_ORDER = "WITH TIES needs ORDER BY"
VARIABLE_KEY = "is a key of the ORDER BY on its own"
TOP_COUNT = "a TOP count of a %s value raises Msg 1060"

REFUSED = [
    ("a weekday under another DATEFIRST", "dates", "read",
     "SET DATEFIRST 1; DECLARE @w int = DATEPART(weekday, '20240107'); SET DATEFIRST 7; SELECT @w AS w",
     ALL, "R25", SETTING),
    ("a weekday before the first SET DATEFIRST", "dates", "read",
     "DECLARE @w int = DATEPART(weekday, '2024-01-07'); SET DATEFIRST 1; SELECT @w AS w", ALL, "R25", SETTING),
    ("@@DATEFIRST in a variable", "dates", "read",
     "SET DATEFIRST 1; DECLARE @w int = @@DATEFIRST; SET DATEFIRST 7; SELECT @w AS w", ALL, "R25", SETTING),
    ("a CAST under another DATEFORMAT", "dates", "read",
     "SET DATEFORMAT dmy; DECLARE @d datetime = CAST('01/02/2024' AS datetime); SET DATEFORMAT mdy; SELECT @d AS d",
     ALL, "R25", SETTING),
    ("a date beside a text column under another DATEFORMAT", "select", "read",
     "DECLARE @n int = (SELECT COUNT(*) FROM orders WHERE order_date = status); SET DATEFORMAT dmy; SELECT @n AS n",
     ALL, "R25", SETTING),
    ("a text of a derived table beside a date under another DATEFORMAT", "select", "read",
     "DECLARE @n int = (SELECT COUNT(*) FROM orders o JOIN (SELECT '01/02/2024' AS d) x ON x.d = o.order_date); "
     "SET DATEFORMAT dmy; SELECT @n AS n", ALL, "R25", SETTING),
    ("a date beside ALL texts of a query under another DATEFORMAT", "select", "read",
     "DECLARE @n int = (SELECT COUNT(*) FROM orders WHERE order_date > ALL (SELECT '01/02/2024')); SET DATEFORMAT dmy; "
     "SELECT @n AS n", ALL, "R25", SETTING),
    ("a text beside ANY date of a query under another DATEFORMAT", "select", "read",
     "DECLARE @n int = (SELECT COUNT(*) FROM customers WHERE '01/02/2024' = ANY (SELECT order_date FROM orders)); "
     "SET DATEFORMAT dmy; SELECT @n AS n", ALL, "R25", SETTING),
    ("a text with an offset under another DATEFORMAT", "dates", "read",
     "DECLARE @m int = DATEPART(month, CAST('01/02/2024 13:05 +08:00' AS datetimeoffset)); SET DATEFORMAT dmy; "
     "SELECT @m AS m", ALL, "R25", SETTING),
    ("a text with a tab before its offset under another DATEFORMAT", "dates", "read",
     "DECLARE @m int = DATEPART(month, CAST('01/02/2024\t13:05\t+08:00' AS datetimeoffset)); SET DATEFORMAT dmy; "
     "SELECT @m AS m", ALL, "R25", SETTING),
    ("a text beside a set of NULL and dates under another DATEFORMAT", "select", "read",
     "DECLARE @n int = CASE WHEN '01/02/2024' IN (SELECT NULL UNION ALL SELECT order_date FROM orders) THEN 1 ELSE 0 "
     "END; SET DATEFORMAT dmy; SELECT @n AS n", ALL, "R25", SETTING),
    ("a text beside a set of NULL, a text and a date under another DATEFORMAT", None, "read",
     "DECLARE @n int = CASE WHEN '01/02/2024' IN (SELECT NULL UNION ALL SELECT '20240103' UNION ALL SELECT "
     "CAST('20240102' AS date)) THEN 1 ELSE 0 END; SET DATEFORMAT dmy; SELECT @n AS n", ALL, "R25", SETTING),
    ("a text into an int variable that an earlier condition read", "select", "read",
     "DECLARE @k int = 1, @v int; SELECT @v = 7 WHERE @k = 1; SET @k = (SELECT 'bad'); SELECT @v AS v", ALL, "R25",
     "raises a conversion error for this value"),
    ("a text into an int variable that an earlier value read", "select", "read",
     "DECLARE @k int = 1, @v int; SET @v = @k + 6; SET @k = (SELECT 'bad'); SELECT @v AS v", ALL, "R25",
     "raises a conversion error for this value"),
    ("a text of a UNION with dates under another DATEFORMAT", "select", "read",
     "DECLARE @n int = (SELECT COUNT(*) FROM (SELECT order_date AS d FROM orders UNION SELECT '01/02/2024') x); "
     "SET DATEFORMAT dmy; SELECT @n AS n", ALL, "R25", SETTING),
    ("a date text of DATEADD, YEAR and ISNULL under another DATEFORMAT", "select", "read",
     "DECLARE @n int = (SELECT MAX(YEAR('01/02/2024')) FROM orders WHERE ISNULL(order_date, '01/02/2024') > "
     "DATEADD(day, 1, '01/02/2024')); SET DATEFORMAT dmy; SELECT @n AS n", ALL, "R25", SETTING),
    ("a date text beside a column without a type", None, "read",
     "DECLARE @n int = (SELECT COUNT(*) FROM zz WHERE a = '01/02/2024'); SET DATEFORMAT dmy; SELECT @n AS n", ALL,
     "R25", SETTING),
    ("a value inside a value under another DATEFORMAT", "select", "read",
     "DECLARE @a int = (SELECT COUNT(*) FROM orders WHERE order_date > '01/02/2024'); SET DATEFORMAT dmy; "
     "DECLARE @b int = @a + 1; SELECT @b AS n", ALL, "R25", SETTING),
    ("FORMAT without a culture under another LANGUAGE", "select", "read",
     "DECLARE @s varchar(20) = (SELECT FORMAT(MAX(order_date), 'd') FROM orders); SET LANGUAGE british; SELECT @s AS s",
     ALL, "R25", SETTING),
    ("a week under another DATEFIRST", "select", "read",
     "DECLARE @w int = (SELECT MAX(DATEPART(week, order_date)) FROM orders); SET DATEFIRST 1; SELECT @w AS w", ALL,
     "R25", SETTING),
    ("a query with a date text under another DATEFORMAT", "select", "read",
     "DECLARE @n int; SET @n = (SELECT COUNT(*) FROM orders WHERE order_date >= '03/04/2024'); SET DATEFORMAT dmy; "
     "SELECT @n AS n", ALL, "R25", SETTING),
    ("an earlier value under another DATEFORMAT", "select", "read",
     "SET DATEFORMAT dmy; DECLARE @a datetime = CAST('03/04/2024' AS datetime); SET DATEFORMAT mdy; "
     "SELECT @a = order_date FROM orders WHERE order_id = -1; SELECT @a AS a", ALL, "R25", SETTING),
    ("a CAST under another LANGUAGE", "dates", "read",
     "SET LANGUAGE British; DECLARE @d datetime = CAST('01/02/2024' AS datetime); SET LANGUAGE us_english; "
     "SELECT @d AS d", ALL, "R25", SETTING),
    ("a catalogue view of the home database after USE", "select", "read",
     "DECLARE @n int = (SELECT COUNT(*) FROM sys.tables); USE probe_fixture; SELECT @n AS n", "oracle", "R25", SETTING),
    ("a table that only the home database has", "select", "read",
     "USE probe_fixture; SELECT COUNT(*) AS n FROM dbo.widgets", "oracle", "R25", "raises Msg 208"),
    ("a table that only the home database has beside a CTE of its name", "select", "read",
     "SET NOCOUNT ON; USE probe_fixture; WITH widgets AS (SELECT customer_id FROM customers WHERE customer_id = 1) "
     "SELECT COUNT(*) AS n FROM dbo.widgets", "oracle", "R25", "raises Msg 208"),
    ("a catalogue view after USE", "select", "read", "USE probe_fixture; SELECT name FROM sys.tables", "oracle", "R25",
     "the catalogue view sys.tables after USE"),
    ("OBJECT_ID after USE", "select", "read", "USE probe_fixture; SELECT OBJECT_ID('orders') AS a", "oracle", "R25",
     "OBJECT_ID after USE probe_fixture"),
    ("DB_NAME() after USE", "select", "read", "USE probe_fixture; SELECT code, DB_NAME() AS a FROM customers", "oracle",
     "R25", "DB_NAME after USE probe_fixture"),
    ("the OBJECT_ID of the home database after USE", "select", "read",
     "DECLARE @id int = OBJECT_ID('orders'); USE probe_fixture; SELECT @id AS a", "oracle", "R25", SETTING),
    ("ROWCOUNT and TOP PERCENT", "select", "read",
     "DECLARE @n int; SET ROWCOUNT 1; SELECT TOP 50 PERCENT @n = product_id FROM products ORDER BY product_id; "
     "SET ROWCOUNT 0; SELECT @n AS n", ALL, "R25", "SET ROWCOUNT with TOP PERCENT"),
    ("ROWCOUNT and a TOP count of a float", None, "read", "SET ROWCOUNT 1; SELECT TOP (2E0) 42 AS v", ALL, "R25",
     TOP_COUNT % "float"),
    ("ROWCOUNT and a TOP count of a decimal", None, "read", "SET ROWCOUNT 1; SELECT TOP (1 + 1.0) 42 AS v", ALL, "R25",
     TOP_COUNT % "decimal"),
    ("ROWCOUNT and a TOP count of money", None, "read", "SET ROWCOUNT 1; SELECT TOP ($2) 42 AS v", ALL, "R25",
     TOP_COUNT % "money"),
    ("ROWCOUNT and a TOP count of a money variable", None, "read",
     "DECLARE @m money = 2; SET ROWCOUNT 5; SELECT TOP (@m) 42 AS v", ALL, "R25", TOP_COUNT % "money"),
    ("ROWCOUNT and a TOP count of a bit variable", None, "read",
     "DECLARE @b bit = 1; SET ROWCOUNT 5; SELECT TOP (@b) 42 AS v", ALL, "R25", TOP_COUNT % "bit"),
    ("ROWCOUNT, a TOP count of a float and a SELECT assignment", "select", "read",
     "DECLARE @n int; SET ROWCOUNT 5; SELECT TOP (2E0) @n = product_id FROM products ORDER BY product_id; "
     "SELECT @n AS n", ALL, "R25", TOP_COUNT % "float"),
    ("SELECT INTO after USE with the name of a CTE", "select", "write",
     "USE probe_fixture; WITH snap AS (SELECT 1 AS x) SELECT x INTO snap FROM snap", "oracle", "R25", "ORA-02021"),
    ("SELECT INTO of a union after USE with the name of a CTE", "select", "write",
     "USE probe_fixture; WITH snap AS (SELECT 1 AS x) SELECT x INTO snap FROM snap UNION ALL SELECT 2", "oracle", "R25",
     "ORA-02021"),
    ("a random WHERE of a constant assignment", "select", "read",
     "DECLARE @n int = 0; SELECT @n = 1 FROM (VALUES (1)) AS t(x) WHERE RAND() < 0.5; SELECT @n AS a, @n AS b", ALL,
     "R25", RANDOM_ROW),
    ("a random CTE in the WHERE of an assignment without FROM", "select", "read",
     "DECLARE @n int = 0; WITH c AS (SELECT RAND() AS r) SELECT @n = 1 WHERE (SELECT r FROM c) < 0.5; SELECT @n AS a",
     ALL, "R25", RANDOM_ROW),
    ("a random HAVING of a constant assignment", "select", "read",
     "DECLARE @n int = 0; SELECT @n = 1 FROM orders GROUP BY status HAVING RAND() < 0.5; SELECT @n AS a", ALL, "R25",
     RANDOM_ROW),
    ("a random WHERE beside a pinned key", "select", "read",
     "DECLARE @n int = 0; SELECT @n = order_id FROM orders WHERE order_id = 1001 AND RAND() < 0.5; SELECT @n AS a", ALL,
     "R25", RANDOM_ROW),
    ("a random WHERE below TOP", "select", "read",
     "DECLARE @n int = 0; SELECT TOP 1 @n = order_id FROM orders WHERE RAND() < 0.5 ORDER BY order_id; SELECT @n AS a",
     ALL, "R25", RANDOM_ROW),
    ("a random HAVING of an aggregate", "select", "read",
     "DECLARE @n int = 0; SELECT @n = MAX(order_id) FROM orders HAVING RAND() < 0.5; SELECT @n AS a", ALL, "R25",
     RANDOM_ROW),
    ("a random join condition", "select", "read",
     "DECLARE @n int = 0; SELECT TOP 1 @n = order_id FROM orders JOIN customers ON RAND() < 0.5 ORDER BY order_id; "
     "SELECT @n AS a", ALL, "R25", RANDOM_ROW),
    ("a condition reads a random column", "select", "read",
     "DECLARE @n int = 0; SELECT TOP 1 @n = order_id FROM (SELECT order_id, g AS h FROM (SELECT order_id, RAND() AS g "
     "FROM orders) AS s) AS t WHERE h > 0.5 ORDER BY order_id; SELECT @n AS a", ALL, "R25", RANDOM_ROW),
    ("a condition reads a random column of a CTE by its column list", "select", "read",
     "DECLARE @n int = 0; WITH c (o, h) AS (SELECT order_id, RAND() FROM orders) SELECT TOP 1 @n = o FROM c WHERE h > "
     "0.5 ORDER BY o; SELECT @n AS a", ALL, "R25", RANDOM_ROW),
    ("a condition reads a random column through a star", None, "read",
     "DECLARE @n bigint = 0; SELECT TOP 1 @n = q.z FROM (SELECT s.* FROM (SELECT RAND() AS a, CAST(5 AS bigint) AS z) s) "
     "q WHERE q.a < 0.5; SELECT @n AS n", ALL, "R25", RANDOM_ROW),
    ("a condition reads a random column of a CTE by another name of the CTE", None, "read",
     "DECLARE @n bigint = 0; WITH c AS (SELECT RAND() AS a, 5 AS z) SELECT TOP 1 @n = q.z FROM c AS q WHERE q.a < 0.5; "
     "SELECT @n AS n", ALL, "R25", RANDOM_ROW),
    ("a random row that a UNION merges before an OFFSET", None, "read",
     "DECLARE @n bigint = 7; SELECT @n = k FROM (SELECT 1 AS k UNION SELECT CASE WHEN RAND() < 0.5 THEN 1 ELSE 2 END) t "
     "ORDER BY k OFFSET 1 ROWS; SELECT @n AS n", ALL, "R25", RANDOM_ROW),
    ("a random row that DISTINCT merges before an OFFSET", "select", "read",
     "DECLARE @n varchar(50) = 'x'; SELECT @n = k FROM (SELECT DISTINCT LEFT(CAST(NEWID() AS varchar(36)), 1) AS k FROM "
     "orders) t ORDER BY k OFFSET 1 ROWS; SELECT @n AS n", ALL, "R25", RANDOM_ROW),
    ("a condition reads the rows of a random order", "select", "read",
     "DECLARE @n int = 0; WITH c AS (SELECT TOP 5 order_id FROM orders ORDER BY NEWID()) SELECT TOP 1 @n = order_id "
     "FROM (SELECT order_id FROM c WHERE order_id > 1005) AS t ORDER BY order_id; SELECT @n AS a", ALL, "R25",
     RANDOM_ROW),
    ("WITH TIES without ORDER BY", "select", "read",
     "DECLARE @a int; SELECT TOP 1 WITH TIES @a = order_id FROM orders; SELECT @a AS a", ALL, "R15", NO_ORDER),
    ("WITH TIES of a constant without ORDER BY", "select", "read",
     "DECLARE @a int; SELECT TOP 3 WITH TIES @a = 5 FROM orders; SELECT @a AS a", ALL, "R15", NO_ORDER),
    ("PERCENT WITH TIES without ORDER BY", "select", "read",
     "DECLARE @a int; SELECT TOP (50) PERCENT WITH TIES @a = 1 FROM orders; SELECT @a AS a", ALL, "R15", NO_ORDER),
    ("TOP 0 WITH TIES without ORDER BY", "select", "read",
     "DECLARE @a int; SELECT TOP 0 WITH TIES @a = order_id FROM orders; SELECT @a AS a", ALL, "R15", NO_ORDER),
    ("TOP 101 PERCENT of a constant", "select", "read",
     "DECLARE @n int = 0; SELECT TOP (101) PERCENT @n = 1 FROM (VALUES (1)) AS t(x); SELECT @n AS n", ALL, "R25",
     "TOP (101) PERCENT of a SELECT assignment raises an error on SQL Server (Msg 1031)"),
    ("TOP of a variable over 100 PERCENT", "select", "read",
     "DECLARE @p int = 101, @n int = 0; SELECT TOP (@p) PERCENT @n = 1 FROM orders ORDER BY order_id; SELECT @n AS n",
     ALL, "R25", "Msg 1031"),
    ("TOP -1 PERCENT", "select", "read",
     "DECLARE @n int; SELECT TOP (-1) PERCENT @n = 1 FROM orders; SELECT @n AS n", ALL, "R25", "Msg 1031"),
    ("a text key beside a number", "dml", "read",
     "DECLARE @n int; SELECT @n = n FROM t_kv WHERE k = 1; SELECT @n AS n", ALL, "R06", LAST_ROW),
    ("a text key beside a number and an OR", "dml", "read",
     "DECLARE @n int; SELECT @n = n FROM t_kv WHERE k = 1 AND (n = 7 OR n = 8); SELECT @n AS n", ALL, "R06", LAST_ROW),
    ("a text key beside an int variable", "dml", "read",
     "DECLARE @c int = 1, @n int; SELECT @n = n FROM t_kv WHERE k = @c; SELECT @n AS n", ALL, "R06", LAST_ROW),
    ("a text key beside a date variable", "dml", "read",
     "DECLARE @x date = '2024-01-01', @n int; SELECT @n = n FROM t_kv WHERE k = @x; SELECT @n AS n", ALL, "R06",
     LAST_ROW),
    ("a text key beside a time variable", "dml", "read",
     "DECLARE @t time(0) = '12:00', @n int; SELECT @n = n FROM t_kv WHERE k = @t; SELECT @n AS n", ALL, "R06",
     LAST_ROW),
    ("a text key beside a time variable in parentheses", "dml", "read",
     "DECLARE @t time(0) = '12:00', @n int; SELECT @n = n FROM t_kv WHERE k = (@t); SELECT @n AS n", ALL, "R06",
     LAST_ROW),
    ("minus a decimal of 2147483648 in Write", "dml", "write",
     INT_MIN + "DECLARE @v decimal(12,2) = -@d / 5; UPDATE orders SET total_amount = @v WHERE order_id = 1001", ALL,
     "R06", "variables take constants only"),
    ("& of minus a decimal of 2147483648", "select", "read", INT_MIN + "SELECT -@d & 1 AS v", ALL, "R25",
     "the operator & needs integer values"),
    ("DISTINCT and OFFSET", "select", "read",
     "DECLARE @a int = 7; SELECT DISTINCT @a = customer_id FROM orders ORDER BY customer_id OFFSET 2 ROWS; "
     "SELECT @a AS a", ALL, "R25", "SELECT DISTINCT @variable = .. with OFFSET"),
    ("ORDER BY and OFFSET without FROM", "select", "read",
     "DECLARE @a int = 7; SELECT @a = 5 ORDER BY (SELECT 1) OFFSET 1 ROWS; SELECT @a AS a", ALL, "R25", NO_FROM),
    ("ORDER BY without FROM", "select", "read",
     "DECLARE @a int = 7; SELECT @a = 5 ORDER BY (SELECT 1); SELECT @a AS a", ALL, "R25", NO_FROM),
    ("FETCH of a decimal count for two constants", None, "read",
     "DECLARE @a int, @b int; SELECT @a = 1, @b = 2 FROM (VALUES (1)) t(x) ORDER BY x OFFSET 0 ROWS FETCH NEXT 2.0 ROWS "
     "ONLY; SELECT @a AS a, @b AS b", ALL, "R25", "a decimal value as an argument of FETCH raises Msg 1060"),
    ("TOP of a decimal count for two constants", None, "read",
     "DECLARE @a int, @b int; SELECT TOP (2.0) @a = 1, @b = 2 FROM (VALUES (1)) t(x) ORDER BY x; SELECT @a AS a, @b AS b",
     ALL, "R25", TOP_COUNT % "decimal"),
    ("FETCH NEXT 0 ROWS of an assignment", "select", "read",
     "DECLARE @a int = 7; SELECT @a = order_id FROM orders ORDER BY order_id OFFSET 2 ROWS FETCH NEXT 0 ROWS ONLY; "
     "SELECT @a AS a", ALL, "R25", "Msg 10744"),
    ("two variables after an OFFSET of an order with ties", "select", "read",
     "DECLARE @a int, @b int; SELECT @a = order_id, @b = customer_id FROM orders ORDER BY status OFFSET 3 ROWS; "
     "SELECT @a AS a, @b AS b", ALL, "R06", "an order that is not unique"),
    ("an aggregate without FROM", "select", "read",
     "DECLARE @v float = 1; SELECT @v = VAR(5); SELECT @v AS v FROM orders WHERE order_id < 1004", ALL, "R25",
     "without FROM"),
    ("an aggregate beside a correlated query", "select", "read",
     "DECLARE @a int, @b int; SELECT @a = COUNT(*), @b = (SELECT MAX(c.customer_id) FROM customers AS c WHERE "
     "c.customer_id = orders.customer_id) FROM orders; SELECT @a AS a, @b AS b", ALL, "R06", "Msg 8120"),
    ("ORDER BY a variable in a SET", "select", "read",
     "DECLARE @n int = 1, @a int; SET @a = (SELECT TOP 1 order_id FROM orders ORDER BY @n); SELECT @a AS a", ALL,
     "R25", VARIABLE_KEY),
    ("ORDER BY a variable in a SELECT assignment", "select", "read",
     "DECLARE @n int = 1, @a int; SELECT TOP 1 @a = order_id FROM orders ORDER BY @n; SELECT @a AS a", ALL, "R25",
     VARIABLE_KEY),
    ("a variable as the first key", "select", "read",
     "DECLARE @n int = 1; DECLARE @a int = (SELECT TOP 1 order_id FROM orders ORDER BY @n, order_id); SELECT @a AS a",
     ALL, "R25", VARIABLE_KEY),
    ("GROUP BY a variable in a SET", "select", "read",
     "DECLARE @n int = 1, @a int; SET @a = (SELECT COUNT(*) FROM orders GROUP BY @n); SELECT @a AS a", ALL, "R25",
     "Msg 164"),
    ("a correlated query from many rows", "select", "read",
     "DECLARE @e int = 0; SELECT @e = (SELECT COUNT(*) FROM order_lines AS l WHERE l.order_id = orders.order_id) "
     "FROM orders; SELECT @e AS e", ALL, "R06", LAST_ROW),
    ("ROLLUP over a pinned key", "select", "read",
     "DECLARE @a int; SELECT @a = COUNT(*) FROM orders WHERE order_id = 1001 GROUP BY ROLLUP(customer_id); "
     "SELECT @a AS a", ALL, "R06", LAST_ROW),
    ("GROUPING SETS over a pinned key", "select", "read",
     "DECLARE @a int; SELECT @a = COUNT(*) FROM orders WHERE order_id = 1001 GROUP BY GROUPING SETS ((customer_id), "
     "()); SELECT @a AS a", ALL, "R06", LAST_ROW),
    ("a key only inside an OR", "select", "read",
     "DECLARE @a int; SELECT @a = customer_id FROM orders WHERE (order_id = 1001 OR order_id = 1017) AND "
     "total_amount > 0; SELECT @a AS a", ALL, "R06", LAST_ROW),
    ("% of ISNULL of a float", "funcs", "read", "SELECT 5 % ISNULL(CAST(2 AS float), 2) AS v", ALL, "R25",
     "% of a float"),
    ("% of ISNULL of a float column", "select", "read",
     "SELECT product_id, qty_on_hand % ISNULL(rating, 2) AS v FROM products", ALL, "R25", "% of a float"),
    ("bit + ISNULL of a bit", "funcs", "read", "DECLARE @b bit = 1; SELECT @b + ISNULL(@b, 0) AS v", ALL, "R25",
     "bit and bit"),
    ("& of a decimal", "funcs", "read", "SELECT ISNULL(CAST(6 AS decimal(5,0)), 0) & 4 AS v", ALL, "R25",
     "the operator & needs integer values"),
    ("& of two binary values", "funcs", "read", "SELECT 0x06 & 0x04 AS v", ALL, "R25",
     "the operator & needs integer values"),
    ("a chain of ^ that is too long", "select", "read", "SELECT order_id " + "^ 1 " * 13 + "AS v FROM orders",
     "oracle", "R51", "too deeply nested or its translation is too long"),
    ("a number of 11 characters into varchar(10)", "select", "read",
     "DECLARE @s varchar(10) = (SELECT SUM(qty) FROM order_lines WHERE order_id = 1006); SELECT @s AS s", ALL, "R25",
     "up to 11 characters"),
    ("a datetime2 before 1753 into datetime", "dates", "read",
     "DECLARE @a datetime2 = '1600-01-01'; DECLARE @b datetime = @a; SELECT @b AS b", ALL, "R25", "Msg 242"),
    ("a date before 1753 into a datetime of a write", "dml", "write",
     "DECLARE @a date = '1700-01-01'; DECLARE @b datetime = @a; UPDATE orders SET order_date = @b WHERE "
     "order_id = 1001", ALL, "R25", "Msg 242"),
    ("a date after 2079 into smalldatetime", "dates", "read",
     "DECLARE @a date = '2100-01-01'; DECLARE @b smalldatetime = @a; SELECT @b AS b", ALL, "R25", "Msg 242"),
    ("the last minute of smalldatetime", "dates", "read",
     "DECLARE @a datetime2 = '2079-06-06 23:59:30'; DECLARE @b smalldatetime = @a; SELECT @b AS b", ALL, "R25",
     "Msg 242"),
    ("a money text with an exponent", "funcs", "read", "DECLARE @m money = '1e2'; SELECT @m AS m", ALL, "R25",
     "Msg 235"),
    ("a smallmoney text out of range", "funcs", "read", "DECLARE @m smallmoney = '214,748.3648'; SELECT @m AS m", ALL,
     "R25", "Msg 294"),
    ("39 digits into float", "funcs", "read",
     "DECLARE @f float = 99999999999999999999999999999999999999 + 1; SELECT @f AS v", ALL, "R25", "Msg 8115"),
    ("39 digits into varchar", "funcs", "read",
     "DECLARE @s varchar(60) = 99999999999999999999999999999999999999 * 10; SELECT @s AS v", ALL, "R25", "Msg 8115"),
    ("a money sum out of range", "funcs", "read",
     "DECLARE @m money = 922337203685477.5807; DECLARE @f float = @m + 1; SELECT @f AS f", ALL, "R25", "Msg 8115"),
    ("text / text", None, "read", "SELECT '7' / '2' AS a", ALL, "R25", "/ of two texts"),
    ("text * text", None, "read", "SELECT '5' * '2' AS v", ALL, "R25", "* of two texts"),
    ("text - text", None, "read", "SELECT '5' - '2' AS v", ALL, "R25", "- of two texts"),
    ("text % text", None, "read", "SELECT '10' % '3' AS v", ALL, "R25", "% of two texts"),
    ("text column * text column", "dml", "read", "SELECT e_vc * e_vc AS v FROM w_edge WHERE id = 105", ALL, "R25",
     "* of two texts"),
    ("text variable / text variable", "funcs", "read",
     "DECLARE @a varchar(5) = '7', @b nvarchar(5) = N'2'; SELECT @a / @b AS v", ALL, "R25", "/ of two texts"),
    ("minus a text column", "dml", "read", "SELECT -e_vc AS v FROM w_edge WHERE id = 105", ALL, "R25",
     "unary minus of a text"),
    ("GETDATE into smalldatetime", "dates", "read",
     "DECLARE @d smalldatetime = GETDATE(); SELECT @d AS d", ALL, "R25", "rounds the value to that type"),
    ("GETDATE into int", "dates", "read", "DECLARE @i int = GETDATE(); SELECT @i AS i", ALL, "R25", "count of days"),
    ("a table function of the user", "select", "read", "SELECT COUNT(*) AS n FROM dbo.fn_lines(5)", ALL, "R25",
     "the table function fn_lines has no translation"),
    ("a table function in FROM", "select", "read", "SELECT MIN(1) AS n FROM fn_helpcollations() AS f", ALL, "R25",
     "the table function fn_helpcollations has no translation"),
    ("a table function in a JOIN", "select", "read",
     "SELECT DISTINCT c.customer_id FROM customers AS c JOIN fn_helpcollations() AS f ON c.customer_id = 1", ALL,
     "R25", "the table function fn_helpcollations has no translation"),
    ("a system table function in APPLY", "select", "read",
     "SELECT DISTINCT c.customer_id FROM customers AS c CROSS APPLY sys.fn_helpcollations() AS f", ALL, "R32",
     "catalog view is not available"),
    ("CREATE SCHEMA", "dml", "write", "CREATE SCHEMA s_new", ALL, "R25", "CREATE SCHEMA has no translation"),
    ("DROP SCHEMA", "dml", "write", "DROP SCHEMA IF EXISTS s_none", ALL, "R25", "DROP SCHEMA has no translation"),
    ("DROP TRIGGER", "dml", "write", "DROP TRIGGER IF EXISTS tr_none", ALL, "R24", "DROP TRIGGER is not supported"),
    ("DROP FUNCTION", "dml", "write", "DROP FUNCTION IF EXISTS f_none", ALL, "R24", "DROP FUNCTION is not supported"),
    ("CREATE PROCEDURE", "dml", "write", "CREATE PROCEDURE p AS SELECT 1", ALL, "R04",
     "CREATE PROCEDURE is not supported"),
    ("ALTER VIEW", "dml", "write",
     "ALTER VIEW v_paid AS SELECT o.order_id, o.customer_id, o.total_amount FROM orders AS o", ALL, "R25",
     "write CREATE OR ALTER VIEW"),
    ("ALTER VIEW of an unknown view", "dml", "write", "ALTER VIEW v_kv AS SELECT k FROM t_kv", ALL, "R25",
     "write CREATE OR ALTER VIEW"),
    ("DROP TEMPORARY TABLE", "dml", "write", "DROP TEMPORARY TABLE t_kv", ALL, "R25", "DROP TABLE with TEMPORARY"),
    ("CREATE OR ALTER TABLE", "dml", "write", "CREATE OR ALTER TABLE t_new (a int)", ALL, "R25",
     "CREATE TABLE with OR ALTER"),
    ("CREATE COLUMNSTORE INDEX", "dml", "write", "CREATE NONCLUSTERED COLUMNSTORE INDEX ix ON orders (customer_id)",
     ALL, "R25", "CREATE COLUMNSTORE INDEX has no translation"),
    ("DROP of two tables on Oracle", "dml", "write", "DROP TABLE t_kv, m_target", "oracle", "R25",
     "DROP TABLE of more than one object"),
    ("DROP TABLE of a linked database", "select", "write", "USE probe_fixture; DROP TABLE orders", "oracle", "R25",
     "on the linked database probe_fixture"),
    ("DROP VIEW of a table", "select", "write", "DROP VIEW IF EXISTS Widgets", ALL, "R25", "DROP VIEW of the table"),
    ("DROP TABLE of a view", "query", "write", "DROP TABLE v_paid", ALL, "R25", "DROP TABLE of the view"),
    ("FOR JSON after a UNION of texts", None, "read",
     "SELECT 'a' AS v UNION SELECT 'b' ORDER BY v FOR JSON PATH", ALL, "R31", "FOR JSON is not supported"),
    ("FOR JSON after an INTERSECT", None, "read",
     "SELECT 1 AS v UNION ALL SELECT 2 INTERSECT SELECT 2 ORDER BY v FOR JSON PATH", ALL, "R31",
     "FOR JSON is not supported"),
    ("FOR XML after an EXCEPT", "select", "read",
     "SELECT code FROM customers WHERE customer_id < 4 EXCEPT SELECT code FROM customers WHERE customer_id = 1 "
     "ORDER BY code FOR XML PATH('')", ALL, "R31", "FOR XML is supported only as"),
    ("FOR JSON after a UNION of numbers", None, "read", "SELECT 1 AS v UNION SELECT 2 ORDER BY v FOR JSON PATH", ALL,
     "R31", "FOR JSON is not supported"),
    ("FOR JSON after parentheses", None, "read", "(SELECT 'a' AS v) FOR JSON PATH", ALL, "R31",
     "FOR JSON is not supported"),
    ("a variable in the SET list of an UPDATE", "dml", "write", "DECLARE @v int; UPDATE t_kv SET @v = 1", ALL, "R25",
     "@v takes a value in the SET list of an UPDATE"),
    ("a variable before a column in the SET list", "dml", "write", "DECLARE @v int; UPDATE t_kv SET @v = n = 1", ALL,
     "R25", "@v takes a value in the SET list of an UPDATE"),
    ("an undeclared variable in the SET list", "dml", "write", "UPDATE t_kv SET @v = 1", ALL, "R49",
     "Must declare the scalar variable @v"),
    ("INTO in the second query", "dml", "write",
     "SELECT customer_id FROM customers UNION ALL SELECT product_id INTO s2_new3 FROM products", ALL, "R25",
     "INTO after the first query of a set operation"),
    ("INTO of a UNION with a column without a name", "dml", "write",
     "SELECT customer_id + 1 INTO n1 FROM customers UNION ALL SELECT product_id FROM products", ALL, "R25",
     "Msg 1038"),
    ("INTO of a UNION in Read", "dml", "read",
     "SELECT customer_id INTO n1 FROM customers UNION ALL SELECT product_id FROM products", ALL, "R48",
     "Read runs a query only"),
    ("INSERT in a WITH in Read", "dml", "read", "WITH x AS (INSERT INTO w_key (id) VALUES (1)) SELECT 1 AS a", ALL,
     "R25", "holds a statement that is not a SELECT"),
    ("INSERT in a WITH of an assignment", "dml", "read",
     "DECLARE @a int; WITH x AS (INSERT INTO w_key (id) VALUES (1)) SELECT @a = 1; SELECT @a AS a", ALL, "R25",
     "holds a statement that is not a SELECT"),
    ("INSERT in a WITH in Write", "dml", "write",
     "WITH x AS (INSERT INTO w_key (id) VALUES (1)) UPDATE orders SET customer_id = 1 WHERE order_id = 1001", ALL,
     "R25", "holds a statement that is not a SELECT"),
    ("DELETE as a table", "dml", "read", "SELECT d.id FROM (DELETE FROM w_key OUTPUT deleted.id) AS d", ALL, "R49",
     "T-SQL syntax error"),
]


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("category, mode, tsql, where, code, text", _rows(REFUSED))
def test_refusal(category, mode, tsql, where, code, text, target):
    if where not in (ALL, target):
        pytest.skip("the row is for the other target")
    refusal = _refusal(category, mode, tsql, target)
    assert refusal.code == code, str(refusal)
    assert text in refusal.message


GLOBALS = [
    ("@@ROWCOUNT on the second line", "SELECT order_id FROM orders\nWHERE order_id = 1001 AND @@ROWCOUNT < 100000",
     "R23", "ROWCOUNT"),
    ("@@TRANCOUNT after GO", "SET NOCOUNT ON\nGO\nSELECT CASE WHEN @@TRANCOUNT >= 0 THEN 1 ELSE 0 END AS v", "R23",
     "TRANCOUNT"),
    ("@@SPID", "SELECT 1 AS a, @@SPID AS s", "R23", "SPID"),
    ("@@IDENTITY", "SELECT COUNT(*) AS n FROM orders WHERE order_id = @@IDENTITY", "R22", "IDENTITY"),
    ("SCOPE_IDENTITY", "SELECT COUNT(*) AS n FROM orders WHERE order_id = SCOPE_IDENTITY()", "R22", "SCOPE_IDENTITY"),
]


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("tsql, code, name", _rows(GLOBALS))
def test_refusal_of_a_global_names_its_place(tsql, code, name, target):
    refusal = _refusal("select", "read", tsql, target)
    at = tsql.index(name)
    assert refusal.code == code
    assert refusal.line == tsql[:at].count("\n") + 1
    assert refusal.column == at - tsql.rfind("\n", 0, at)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("assignment", [
    "SELECT @n = 1 WHERE @k > 2", "WITH c AS (SELECT 1 AS x WHERE @k > 2) SELECT @n = (SELECT COUNT(*) FROM c)"])
def test_a_variable_in_a_condition_of_an_assignment_is_read(assignment, target):
    tsql = "DECLARE @k int = (SELECT COUNT(*) FROM orders), @n int = 0; %s; SELECT @n AS n" % assignment
    result = translate(tsql, target, schema=FIXTURE["select"][target])
    assert "W30" not in {warning.code for warning in result.warnings}
    assert "W30" in {warning.code for warning in translate(tsql.replace("@k > 2", "1 > 2"), target).warnings}


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("statements, warned", [
    ("DECLARE @k int = 1, @v int; SELECT @v = 7 WHERE @k = 1; SET @k = (SELECT order_id FROM orders); SELECT @v AS v",
     True),
    ("DECLARE @k int = 1, @v int; SET @v = @k + 6; SET @k = (SELECT order_id FROM orders); SELECT @v AS v", True),
    ("DECLARE @k int = 1, @v int; SET @v = @k + 6; SELECT @k = MAX(order_id) FROM orders; SELECT @v AS v", True),
    ("DECLARE @k int = 1, @v int, @w int; SET @v = @k; SET @w = @v; SELECT @k = (SELECT order_id FROM orders), @v = 2; "
     "SELECT @w AS v", True),
    ("DECLARE @k int = 1, @v int; SET @v = @k + 6; SET @k = (SELECT 5); SELECT @v AS v, @k AS k", False),
    ("DECLARE @k int = (SELECT MAX(order_id) FROM orders), @v int; SELECT @v = 7 WHERE @k = 1; SELECT @v AS v", False),
    ("DECLARE @a int = (SELECT MAX(order_id) FROM orders), @k int, @v int; SET @k = @a; SET @v = @k; SET @k = 1; SELECT "
     "@v + @k AS v", False)])
def test_a_later_value_of_a_variable_that_the_statement_does_not_read_has_a_warning(statements, warned, target):
    result = translate(statements, target, schema=FIXTURE["select"][target])
    assert any(note.code == "W30" and "@k: " in note.text for note in result.warnings) == warned, result.warnings


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("dtype, assignment, warned", [
    ("datetime", "SELECT @d = launched_on FROM products ORDER BY product_id", True),
    ("smalldatetime", "SELECT TOP 1 @d = launched_on FROM products ORDER BY launched_on DESC", True),
    ("datetime", "SELECT TOP 1 @d = launched_on FROM products ORDER BY product_id", False),
    ("datetime", "SELECT @d = MAX(launched_on) FROM products", False),
    ("datetime2", "SELECT @d = launched_on FROM products ORDER BY product_id", False)])
def test_a_date_of_a_row_that_the_assignment_does_not_take_has_a_warning(dtype, assignment, warned, target):
    result = translate("DECLARE @d %s; %s; SELECT @d AS d" % (dtype, assignment), target, schema=FIXTURE["select"][target])
    notes = [note.text for note in result.warnings if note.code == "W30"]
    assert bool(notes) == warned and all("@d (the rows that the assignment does not take)" in note for note in notes)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("step, count", [("SELECT @a = @a + @a FROM orders WHERE order_id = 1001; ", 8),
                                         ("SELECT @a = 1 WHERE @a = @a; ", 10)])
def test_the_copies_of_a_chain_stop_at_the_size_limit(step, count, target, monkeypatch):
    sizes, measured = [], tsql_variable_values._v01_size

    def measure(node, rc):
        sizes.append(measured(node, rc))
        return sizes[-1]
    monkeypatch.setattr(tsql_variable_values, "_v01_size", measure)
    found = _refusal("select", "read", "DECLARE @a int = 1; " + step * count + "SELECT @a AS a", target)
    assert found.code == "R51" and "copies of the value of @a" in found.message
    assert max(size for size, _ in sizes) < 6 * MAX_BYTES


@pytest.mark.parametrize("target", TARGETS)
def test_the_range_checks_of_a_long_tinyint_sum_stop_at_the_size_limit(target, monkeypatch):
    nodes, guard = [], tsql_variable_values._v01_guard

    def counted(value, *arguments):
        nodes.append(sum(1 for _ in value.walk()))
        return guard(value, *arguments)
    monkeypatch.setattr(tsql_variable_values, "_v01_guard", counted)
    found = _refusal("funcs", "read", "DECLARE @t tinyint = 1; SELECT %s AS a" % " + ".join(["@t"] * 10), target)
    assert found.code == "R51" and max(nodes) < MAX_BYTES // 4


def test_the_date_texts_of_a_chain_are_read_one_time(monkeypatch):
    read, side = [], tsql_variable_values._v01_side

    def counted(*arguments):
        read.append(1)
        return side(*arguments)

    def reads(links):
        text = "DECLARE @d0 int = (SELECT COUNT(*) FROM orders WHERE order_date > '20240102'); " + "".join(
            "SET DATEFORMAT %s; DECLARE @d%d int = @d%d + 1; " % (("dmy", "mdy")[n % 2], n, n - 1)
            for n in range(1, links + 1))
        read.clear()
        _sql("select", "read", text + "SELECT @d%d AS a" % links, "postgres")
        return len(read)
    monkeypatch.setattr(tsql_variable_values, "_v01_side", counted)
    assert 0 < reads(20) < 8 * reads(5)


def test_a_chain_of_dates_grows_with_its_length_only():
    def size(links):
        link = "DECLARE @e{0} datetime = @d{1}; DECLARE @d{0} date = @e{0}; "
        text = "DECLARE @d0 date = (SELECT MIN(launched_on) FROM products); " + "".join(
            link.format(n, n - 1) for n in range(1, links + 1))
        return len(_sql("select", "read", text + "SELECT @d%d AS a" % links, "postgres"))
    assert size(6) < 3 * size(3)


def test_a_chain_of_or_grows_with_its_length_only():
    short, long = (len(_sql("select", "read", "SELECT order_id" + " | 1" * n + " AS v FROM orders", "oracle"))
                   for n in (4, 8))
    assert long < 3 * short


def test_the_reads_of_a_setting_are_kept_for_each_assignment():
    tsql = ("SET DATEFORMAT dmy; DECLARE @a date = '01/02/2024', @b date; SET DATEFORMAT mdy; SET @b = '01/02/2024'; "
            "SELECT @a AS a, @b AS b")
    for target in TARGETS:
        sql = _sql("dates", "read", tsql, target)
        assert "DATE '2024-02-01'" in sql and "DATE '2024-01-02'" in sql


BINARY_VALUES = {"int = 0xFF": "255", "int = 0x": "0", "int = 0xFFFFFFFF": "-1", "tinyint = 0x01FF": "255",
                 "smallint = 0xFFFF": "-1", "bigint = 0x0100000000": "4294967296", "varchar(3) = 0x41": "'A'",
                 "varchar(2) = 0x414243": "'AB'", "varchar = 0x4142": "'A'", "char(3) = 0x41": "'A '",
                 "nvarchar(3) = 0x4100": "'A'"}


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", BINARY_VALUES)
def test_a_variable_reads_a_binary_literal_as_a_cast_does(text, target):
    declared, value = text.split(" = ")
    for given in ("DECLARE @v %s" % text, "DECLARE @v %s; SET @v = %s" % (declared, value)):
        assert BINARY_VALUES[text] in _sql(None, "read", given + "; SELECT @v AS a", target)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text, part", [("decimal(5,1) = 0x41", "gets a binary literal"),
                                        ("varchar(5) = 0x4101", "holds a control character")])
def test_a_binary_literal_without_a_value_is_refused(text, part, target):
    assert part in _refusal("select", "read", "DECLARE @v %s; SELECT @v AS a" % text, target).message


EMOJI = "\U0001f600"
CODE_UNITS = {"nvarchar(2) = 0x3DD800DE4100": (EMOJI, 4), "nchar(3) = 0x3DD800DE": (EMOJI + " ", 6),
              "nvarchar(2) = N'%sA'" % EMOJI: (EMOJI, 4), "nchar(3) = N'%s'" % EMOJI: (EMOJI + " ", 6),
              "nvarchar(3) = N'%sA'" % EMOJI: (EMOJI + "A", 6)}


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", CODE_UNITS)
def test_the_length_of_an_nvarchar_variable_counts_utf_16_code_units(text, target):
    value, size = CODE_UNITS[text]
    assert "'%s'" % value in translate("DECLARE @v %s; SELECT @v AS a" % text, target).sql
    assert "SELECT %d AS" % size in _sql(None, "read", "DECLARE @v %s; SELECT DATALENGTH(@v) AS a" % text, target)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", ["nvarchar(1) = 0x3DD800DE", "nvarchar(1) = N'%s'" % EMOJI,
                                  "nchar(2) = N'a%s'" % EMOJI])
def test_a_variable_that_cuts_a_surrogate_pair_is_refused(text, target):
    found = _refusal(None, "read", "DECLARE @v %s; SELECT @v AS a" % text, target)
    assert "one half of a surrogate pair" in found.message


def test_a_long_date_function_of_a_variable_names_the_variable():
    value = "order_date"
    for _ in range(9):
        value = "DATEADD(month, {n}, %s)" % value
    text = "SELECT %s AS a FROM orders" % value
    counted = "DECLARE @n int = (SELECT COUNT(*) FROM orders); " + text.format(n="@n")
    assert "copies of the value of @n" in _refusal("select", "read", counted, "oracle").message
    assert "too deeply nested" in _refusal("select", "read", text.format(n="order_id"), "oracle").message
