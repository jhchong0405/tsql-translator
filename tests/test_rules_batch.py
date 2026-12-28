import json
import re
from pathlib import Path

import pytest
from test_linear import _linear, _prepass, _within_eight_times

from tsql_translator import Refused, translate, tsql_batch
from tsql_translator._statement_checks import first_words, open_token

FIXTURE = json.loads((Path(__file__).resolve().parent / "tsql_corpus" / "schema_fixture.json")
                     .read_text(encoding="utf-8"))["catalogues"]
TARGETS = ("postgres", "oracle")

COMPOUND = [
    ("R25", "SELECT COUNT(*) AS n FROM customers c, orders o WHERE c.customer_id <<*>>= o.customer_id", "outer join"),
    ("R25", "SELECT COUNT(*) AS n FROM orders o JOIN customers c ON o.customer_id <<+>>= c.customer_id", "+="),
    ("R25", "SELECT customer_id <<+>>= 1 FROM customers WHERE customer_id = 1", "only in SET"),
    ("R25", "SELECT city, COUNT(*) AS n FROM customers GROUP BY city HAVING COUNT(*) <<+>>= 1", "only in SET"),
    ("R25", "SELECT CASE WHEN customer_id <<+>>= 1 THEN 1 END AS a FROM customers", "only in SET"),
]
MONEY = [
    ("R25", "SELECT CEILING(<<$>>-1e2) AS v", "money"),
    ("R25", "SELECT customer_id <<$>>-5 AS a FROM customers", "money"),
    ("R25", "SELECT 1<<$>> AS c", "money"),
    ("R25", "SELECT <<$1e3>>", "money"),
    ("R25", "SELECT 1<<$>>.5 AS a", "money"),
    ("R25", "SELECT 2 * <<$>> - 5 AS a", "money"),
    ("R25", "SELECT 2 * <<$>>\n-5 AS a", "money"),
    ("R25", "SELECT 2 * <<$>>/*c*/-5 AS a", "money"),
    ("R25", "SELECT <<1E>>+customer_id AS a FROM customers", "exponent"),
]
CONTROL_WORDS = [
    ("R49", "SELECT 'try' AS a FROM <<WHERE>>", ""),
    ("R49", "SELECT [try].a FROM (SELECT 1 AS a) AS [try] <<WHERE>>", ""),
    ("R49", "SELECT CASE WHEN customer_id = 1 THEN 'x' ELSE 'open' END AS s FROM customers WHERE (customer_id = <<1>>",
     ""),
    ("R03", "IF <<1>> = 1 SELECT 1 AS a ELSE SELECT 2 AS a", "Control flow"),
    ("R03", "<<OPEN>> c", "Control flow"),
    ("R03", "<<CLOSE>> c", "Control flow"),
    ("R03", "<<DEALLOCATE>> c", "Control flow"),
    ("R24", "<<DBCC>> USEROPTIONS", "DBCC"),
    ("R24", "<<KILL>> 5", "KILL"),
    ("R24", "<<GRANT>> SELECT ON t_kv TO public", "GRANT"),
    ("R24", "<<DENY>> SELECT ON t_kv TO public", "DENY"),
    ("R24", "<<REVOKE>> SELECT ON t_kv FROM public", "REVOKE"),
    ("R24", "<<BULK>> INSERT t_kv FROM 'x'", "BULK"),
    ("R24", "SELECT 1 AS a; <<GRANT>> SELECT ON t_kv TO public", "GRANT"),
    ("R04", "<<CREATE>> PROCEDURE p AS SELECT 1 AS a", "CREATE PROCEDURE"),
    ("R04", "<<CREATE>> OR ALTER PROC p AS SELECT 1 AS a", "CREATE PROC"),
    ("R04", "<<ALTER>> PROCEDURE p AS SELECT 1 AS a", "ALTER PROCEDURE"),
    ("R04", "<<DROP>> PROCEDURE p", "DROP PROCEDURE"),
    ("R24", "<<CREATE>> FUNCTION f () RETURNS int AS BEGIN RETURN 1 END", "CREATE FUNCTION"),
    ("R24", "<<CREATE>> TRIGGER tr ON t_kv AFTER INSERT AS SELECT 1 AS a", "CREATE TRIGGER"),
    ("R04", "SELECT 1 AS a\n<<CREATE>> PROCEDURE p AS SELECT 1 AS a", "CREATE PROCEDURE"),
]
STRINGS = [
    ("R49", "SELECT customer_id FROM customers WHERE code = 'C0' <<'01'>> ORDER BY customer_id", ""),
    ("R49", "SELECT customer_id FROM customers WHERE code IN ('A' <<'B'>>)", ""),
    ("R49", "SELECT CASE WHEN 1 = 1 THEN <<'a'>> 'b' END AS x", "END"),
    ("R49", "SELECT CONCAT('a' <<'b'>>, 'c') AS x", ""),
    ("R49", "SELECT ('a' <<'b'>>) AS x", "alias"),
    ("R49", "SELECT x.a FROM (VALUES ('a' <<'b'>>)) AS x (a)", "alias"),
    ("R49", "SELECT 'a' 'b' <<'c'>>", ""),
    ("R49", "DECLARE @a varchar(5) = 'a' <<'b'>>; SELECT 1 AS x", ""),
    ("R49", "SELECT 'a' N'b' <<N'c'>>", ""),
    ("R49", "SELECT code FROM customers <<N'c'>>", "[c]"),
    ("R49", "SELECT <<1>> = customer_id FROM customers", "condition"),
]
FOREIGN = [
    ("R49", "SELECT customer_id FROM customers ORDER BY customer_id <<LIMIT>> 2", "TOP"),
    ("R49", "SELECT code <<||>> name AS x FROM customers", "CONCAT"),
    ("R49", "DECLARE @a varchar(10) = 'x' <<||>> 'y'; SELECT 1 AS v", "CONCAT"),
    ("R49", "SELECT customer_id<<::>>varchar AS x FROM customers", "CAST"),
    ("R49", "SELECT '5'<<::>>int AS x", "CAST"),
    ("R49", "SELECT customer_id FROM customers WHERE code <<ILIKE>> 'c%'", "LIKE"),
    ("R49", "SELECT customer_id FROM customers WHERE code <<REGEXP>> '^C'", "PATINDEX"),
    ("R49", "SELECT customer_id FROM customers WHERE code NOT <<RLIKE>> '^C'", "PATINDEX"),
    ("R49", "SELECT customer_id FROM customers WHERE code <<~*>> 'a'", "LIKE"),
    ("R49", "SELECT code FROM customers WHERE customer_id <<==>> 1", "write ="),
    ("R49", "SELECT customer_id FROM customers WHERE name <<<=>>> NULL", "IS NOT DISTINCT FROM"),
    ("R49", "SELECT customer_id FROM customers WHERE name <<ISNULL>> ORDER BY customer_id", "IS NULL"),
    ("R49", "SELECT customer_id FROM customers WHERE name <<NOTNULL>>", "IS NOT NULL"),
    ("R49", "SELECT customer_id FROM customers WHERE name <<NOT>> NULL", "IS NOT NULL"),
    ("R49", "SELECT customer_id FROM customers WHERE customer_id <<BETWEEN>> SYMMETRIC 3 AND 1", "AND"),
    ("R49", "SELECT customer_id FROM customers WHERE customer_id <<IN>> 5", "parentheses"),
    ("R49", "SELECT customer_id FROM customers WHERE customer_id <<IN>> ()", "parentheses"),
    ("R49", "SELECT <<DISTINCT>> ON (state) code FROM customers", "ROW_NUMBER"),
    ("R49", "SELECT customer_id FROM customers <<EXCEPT>> ALL SELECT customer_id FROM orders", "EXCEPT"),
    ("R49", "SELECT customer_id FROM customers ORDER BY state <<NULLS>> LAST", "NULLS"),
    ("R49", "SELECT ROW_NUMBER() OVER (ORDER BY state <<NULLS>> FIRST) AS rn FROM customers", "NULLS"),
    ("R49", "SELECT SUM(qty) <<FILTER>> (WHERE qty > 1) AS s FROM order_lines", "CASE"),
    ("R49", "SELECT a.code FROM customers a JOIN orders b <<USING>> (customer_id)", "ON"),
    ("R49", "WITH <<RECURSIVE>> c AS (SELECT 1 AS a) SELECT a FROM c", "RECURSIVE"),
    ("R49", "SELECT DATE '2024-01-01' <<AS>> d", ""),
    ("R49", "SELECT STRING_AGG(code, ',' <<ORDER BY>> code) AS a FROM customers", "WITHIN GROUP"),
    ("R49", "SELECT code FROM customers WHERE code IS <<'a'>>", "IS needs"),
    ("R49", "<<FROM>> customers", "SELECT"),
    ("R49", "SELECT code<<,>> FROM customers", "missing"),
    ("R49", "SELECT code FROM customers WHERE customer_id IN (1, 2<<,>>)", "missing"),
    ("R49", "SELECT <<*>> EXCEPT (code) FROM customers", "columns"),
    ("R49", "SELECT 1 AS a\nGO\nSELECT code FROM customers\nWHERE code <<ILIKE>> 'x'", "LIKE"),
]
TREES = [
    ("R49", "SELECT customer_id, <<ROW_NUMBER>>() OVER () AS rn FROM customers", "ORDER BY"),
    ("R49", "SELECT customer_id, <<LAG>>(customer_id) OVER (PARTITION BY state) AS p FROM customers", "ORDER BY"),
    ("R49", "SELECT <<FIRST_VALUE>>(customer_id) OVER (PARTITION BY state) AS f FROM customers", "ORDER BY"),
    ("R49", "SELECT <<RANK>>() OVER w AS r FROM customers WINDOW w AS (PARTITION BY city)", "ORDER BY"),
    ("R49", "SELECT <<ROW_NUMBER>>() AS rn FROM customers", "OVER"),
    ("R49", "SELECT customer_id FROM customers OFFSET <<1>> ROWS", "ORDER BY"),
    ("R49", "SELECT code FROM customers ORDER BY code OFFSET <<3>>", "ROWS"),
    ("R49", "SELECT TOP <<3>> customer_id FROM customers ORDER BY customer_id OFFSET 1 ROWS", "TOP and OFFSET"),
    ("R49", "SELECT customer_id FROM customers ORDER BY customer_id FETCH FIRST <<2>> ROWS ONLY", "OFFSET"),
    ("R49", "SELECT customer_id FROM customers WHERE (<<customer_id>>, city) IN (SELECT customer_id, city FROM "
            "customers)", "row value"),
    ("R49", "SELECT customer_id FROM customers WHERE customer_id = ANY (<<1>>, 2)", "subquery"),
    ("R49", "SELECT <<code>> FROM customers GROUP BY ALL", "without a grouping expression"),
    ("R25", "SELECT code FROM customers WHERE customer_id = 1 GROUP BY ALL <<code>>", "GROUP BY ALL with a WHERE"),
    ("R25", "SELECT customer_id, <<code>> FROM customers GROUP BY customer_id", "GROUP BY"),
    ("R25", "SELECT customer_id FROM customers GROUP BY customer_id ORDER BY <<code>>", "GROUP BY"),
    ("R25", "SELECT UPPER(city) AS u, COUNT(*) AS n FROM customers GROUP BY <<u>>", "alias"),
    ("R25", "SELECT 'u' = UPPER(city), COUNT(*) AS n FROM customers GROUP BY <<u>>", "alias"),
    ("R25", "SELECT 'c' = <<code>> FROM customers GROUP BY customer_id", "GROUP BY"),
    ("R25", "SELECT customer_id, 'n' = COUNT(*) FROM orders GROUP BY customer_id ORDER BY <<k>>", "GROUP BY"),
]
GROUPS = [
    ("R25", "SELECT <<code>> FROM customers GROUP BY ROLLUP(state)", "GROUP BY"),
    ("R25", "SELECT state, <<code>> FROM customers GROUP BY state WITH CUBE", "GROUP BY"),
    ("R25", "SELECT state FROM customers GROUP BY GROUPING SETS ((state, city), ()) ORDER BY <<code>>", "GROUP BY"),
    ("R49", "SELECT FROM <<customers>>", "select list"),
    ("R49", "SELECT code FROM customers WHERE EXISTS (SELECT FROM <<orders>>)", "select list"),
]
TYPES = [
    ("R25", "SELECT CAST(1 AS decimal(<<39>>, 10)) AS a", "1 to 38"),
    ("R25", "SELECT CAST(1 AS numeric(<<10>>, 11)) AS a", "0 to the precision"),
    ("R25", "SELECT CONVERT(datetime2(<<8>>), code) AS a FROM customers", "0 to 7 digits"),
    ("R25", "DECLARE @a time(<<8>>); SELECT @a AS a", "0 to 7 digits"),
    ("R25", "SELECT CAST(code AS datetimeoffset(<<8>>)) AS a FROM customers", "0 to 7 digits"),
    ("R25", "SELECT CAST(1 AS float(<<54>>)) AS a", "1 to 53"),
    ("R25", "SELECT TRY_CAST('a' AS varchar(<<8001>>)) AS a", "1 to 8000 or max"),
    ("R25", "SELECT CAST('a' AS nchar(<<4001>>)) AS a", "1 to 4000"),
    ("R25", "SELECT CAST(<<'a'>> AS char(max)) AS a", "1 to 8000"),
    ("R25", "DECLARE @a varchar(<<0>>) = 'a'; SELECT @a AS a", "1 to 8000"),
    ("R25", "SELECT CAST(1 AS int(<<5>>)) AS a", "takes no size"),
    ("R25", "SELECT CAST('a' AS text(<<5>>)) AS a", "takes no size"),
    ("R25", "SELECT CASE WHEN customer_id = <<1>> THEN NULL END AS a FROM customers", "Msg 8133"),
    ("R25", "SELECT CASE <<state>> WHEN 'a' THEN NULL ELSE NULL END AS a FROM customers", "Msg 8133"),
    ("R25", "SELECT CASE WHEN customer_id = <<1>> THEN (NULL) END AS a FROM customers", "Msg 8133"),
    ("R25", "SELECT <<IIF>>(1 = 1, NULL, NULL) AS a", "Msg 8133"),
    ("R25", "SELECT CASE WHEN 1 = 1 THEN 1 ELSE <<IIF>>(1 = 1, NULL, NULL) END AS a", "Msg 8133"),
    ("R25", "SELECT <<COALESCE>>(NULL, NULL) AS a", "Msg 4127"),
    ("R25", "SELECT <<NULLIF>>(NULL, 1) AS a", "Msg 4151"),
    ("R25", "SELECT <<NULLIF>>((NULL), 1) AS a", "Msg 4151"),
]
JOINS = [
    ("R49", "SELECT COUNT(*) AS n FROM orders o <<JOIN>> customers c WHERE o.order_id = 1001", "ON"),
    ("R49", "SELECT COUNT(*) AS n FROM orders o LEFT <<JOIN>> customers c", "ON"),
    ("R49", "SELECT COUNT(*) AS n FROM orders o <<JOIN>> order_lines l JOIN products p ON p.product_id = l.product_id",
     "ON"),
    ("R49", "SELECT COUNT(*) AS n FROM orders o CROSS JOIN customers c <<ON>> c.customer_id = o.customer_id",
     "CROSS JOIN"),
    ("R49", "SELECT o.order_id FROM orders o CROSS APPLY (SELECT 1 AS k) x <<ON>> 1 = 1", "APPLY"),
    ("R49", "SELECT COUNT(*) AS n FROM orders o OUTER <<JOIN>> customers c ON 1 = 1", "LEFT, RIGHT or FULL"),
    ("R49", "SELECT o.order_id FROM orders o <<NATURAL>> JOIN customers c", "ON"),
    ("R49", "SELECT c.customer_id FROM customers c LEFT <<SEMI>> JOIN orders o ON o.customer_id = c.customer_id",
     "EXISTS"),
    ("R49", "SELECT o.order_id FROM orders o, <<LATERAL>> (SELECT 1 AS k) x", "APPLY"),
]
NAMES = [
    ("R49", "SELECT 1 AS <<[]>>", "empty"),
    ("R49", "SELECT 1 AS <<''>>", "empty"),
    ("R49", "SELECT 1 <<''>>", "empty"),
    ("R49", "SELECT <<''>> = 1", "empty"),
    ("R25", "SELECT 1 AS <<[a\0b]>>", "NUL"),
    ("R49", "SELECT CAST(1 AS <<[1+1]>>) AS a", "type name"),
    ("R49", "SELECT CAST(1 AS <<[int;int]>>) AS a", "type name"),
    ("R49", "SELECT CAST(1 AS <<[int) + (1]>>) AS a", "type name"),
    ("R49", "SELECT CAST(1 AS <<[int); DROP TABLE x --]>>) AS a", "type name"),
    ("R49", "DECLARE @a <<[int;int]>> = 1; SELECT @a AS a", "type name"),
]
STRING_NAMES = [
    ("R49", "SELECT code FROM <<'customers'>>", "[customers]"),
    ("R49", "SELECT code FROM customers <<'c'>>", "[c]"),
    ("R49", "SELECT code FROM customers AS <<N'c'>>", "[c]"),
    ("R49", "SELECT customers.<<'code'>> FROM customers", "[code]"),
    ("R49", "WITH c (<<'a'>>) AS (SELECT 1) SELECT a FROM c", "[a]"),
    ("R49", "SET QUOTED_IDENTIFIER OFF; SELECT code FROM <<\"customers\">>", "[customers]"),
]
OPTIONS = [
    ("R24", "SET TEXTSIZE <<5>>; SELECT CAST('abcdefgh' AS varchar(max)) AS v", "cuts"),
    ("R24", "SET TEXTSIZE <<0>>; SELECT CAST('abcdefgh' AS varchar(max)) AS v", "cuts"),
    ("R24", "SET TEXTSIZE <<5>>; SELECT * FROM orders", "cuts"),
    ("R24", "SET TEXTSIZE <<5>>; SELECT UPPER(remarks) AS r FROM orders", "cuts"),
    ("R24", "SET TEXTSIZE <<5>>; SELECT status FROM orders UNION ALL SELECT remarks FROM orders", "cuts"),
    ("R24", "SET TEXTSIZE <<5>>; SELECT q.r FROM (SELECT remarks AS r FROM orders) q", "cuts"),
    ("R24", "SET TEXTSIZE <<5>>; DECLARE @a varchar(max) = 'abcdefgh'; SELECT @a AS a", "cuts"),
    ("R24", "SET TEXTSIZE <<5>>; SELECT STUFF((SELECT ',' + status FROM orders FOR XML PATH('')), 1, 1, '') AS s", "cuts"),
    ("R24", "SET TEXTSIZE <<5>>; SELECT a FROM t_unknown", "cuts"),
    ("R24", "SET TEXTSIZE <<5>>; SELECT CONCAT(a, '!') AS s FROM t_unknown", "cuts"),
    ("R24", "SET TEXTSIZE <<5>>; SELECT CONCAT(STRING_AGG(remarks, ','), '!') AS s FROM orders", "cuts"),
    ("R24", "SET TEXTSIZE <<5>>; SELECT UPPER(CONCAT_WS('-', dbo.f(1), status)) AS s FROM orders", "cuts"),
    ("R24", "SET TEXTSIZE <<5>>; SELECT STRING_AGG(CONCAT(dbo.f(1), status), ',') AS s FROM orders", "cuts"),
    ("R24", "SET TEXTSIZE <<5>>; SELECT q.s FROM (SELECT CONCAT(dbo.f(1), '!') AS s FROM orders) q", "cuts"),
    ("R24", "SET TEXTSIZE <<5>>; SELECT * FROM (SELECT CONCAT(dbo.f(1), '!') AS s) q", "cuts"),
    ("R24", "SET TEXTSIZE <<5>>; SELECT CONCAT(CHOOSE(1, CONCAT(dbo.f(1), '!'), 'b'), 'c') AS s", "cuts"),
    ("R24", "GO\nSET NOCOUNT ON;\n  SET TEXTSIZE <<5>>; SELECT remarks FROM orders", "cuts"),
    ("R24", "SET TEXTSIZE <<3000000000>>; SELECT 1 AS v", "SET TEXTSIZE 3000000000"),
    ("R24", "SET TEXTSIZE <<2147483648>>; SELECT 1 AS v", "SET TEXTSIZE 2147483648"),
    ("R24", "SET TEXTSIZE <<2147483646>>; SELECT remarks FROM orders", "cuts"),
    ("R07", "SET ARITHABORT, <<CONCAT_NULL_YIELDS_NULL>> OFF; SELECT 'a' + CAST(NULL AS varchar(5)) AS v",
     "CONCAT_NULL_YIELDS_NULL OFF"),
    ("R24", "SET\n  NOCOUNT,\n  <<FOO>>\n ON; SELECT 1 AS v", "SET FOO ON"),
    ("R49", "SET NOCOUNT ON<<,>> ARITHABORT ON; SELECT 1 AS v", "one value"),
    ("R49", "SET NOCOUNT ON;\nSET DATEFIRST 1<<,>> NOCOUNT ON\nSELECT 1 AS v", "one value"),
    ("R49", "SET QUOTED_IDENTIFIER, NOCOUNT ON<<,>> ARITHABORT ON; SELECT 1 AS v", "one value"),
    ("R49", "SET NOCOUNT, ARITHABORT ON<<,>> ROWCOUNT 5; SELECT 1 AS v", "one value"),
    ("R49", "DECLARE @a int, @b int; SET @a = 1<<,>> @b = 2; SELECT @a AS a", "one value"),
]
ASSIGNMENTS = [
    ("R25", "DECLARE @a int = 1; SELECT @a = <<5>>, order_id FROM orders", "assigns a value"),
    ("R25", "DECLARE @a int = 1; SELECT @a += <<1>>, order_id FROM orders", "assigns a value"),
    ("R25", "DECLARE @n int = 7; SELECT TOP 5 WITH TIES order_id, @n = <<customer_id>> FROM orders ORDER BY 1",
     "assigns a value"),
    ("R25", "DECLARE @a int = 1; SELECT x.b FROM (SELECT @a = <<1>>, 2 AS b) AS x", "assigns a value"),
]
ODBC = [
    ("R50", "SELECT {ts <<'1700-01-01 00:00:00'>>} AS b", ""),
    ("R50", "SELECT {d <<'1700-01-01'>>} AS b", ""),
    ("R50", "SELECT {d <<'2024-02-30'>>} AS b", ""),
    ("R25", "SELECT {d <<'x'>>} AS b", "yyyy-mm-dd"),
    ("R25", "SELECT {ts <<'2024-01-01 10:00'>>} AS v", "{ts 'yyyy-mm-dd hh:mi:ss[.fff]'}"),
    ("R25", "SELECT {ts <<'2024-01-01T10:00:00'>>} AS v", "{ts 'yyyy-mm-dd hh:mi:ss[.fff]'}"),
]
WRITES = [
    ("R25", "DELETE FROM m_target WHERE qty <<+>>= 0", "only in SET"),
    ("R49", "DELETE FROM <<'t_kv'>>", "[t_kv]"),
    ("R49", "UPDATE t_kv SET <<'v'>> = 1", "[v]"),
    ("R49", "INSERT INTO t_kv (<<'k'>>) VALUES ('k')", "[k]"),
    ("R49", "CREATE TABLE t_x (<<'a'>> int)", "[a]"),
    ("R49", "CREATE INDEX i ON t_kv (<<'k'>>)", "[k]"),
    ("R49", "ALTER TABLE t_alt DROP COLUMN <<'v'>>", "[v]"),
    ("R49", "MERGE INTO m_target t USING m_source s ON t.id = s.id WHEN NOT MATCHED THEN INSERT (<<'id'>>) VALUES (1);",
     "[id]"),
    ("R04", "EXEC (<<'DELETE FROM t_kv'>>)", "EXEC"),
    ("R49", "DELETE FROM t_kv WHERE k IN ('a' <<'2'>>, 'b')", ""),
    ("R49", "INSERT INTO t_kv (k, v, n) VALUES ('q' <<'r'>>, 'c', 9)", "alias"),
    ("R49", "INSERT INTO t_kv (k, v, n) VALUES (N'q' <<'r'>>, 'c', 9)", "alias"),
    ("R49", "UPDATE t_kv SET v = 'a' <<'b'>> WHERE k = 'x'", ""),
    ("R49", "DELETE FROM t_kv <<LIMIT>> 1", "TOP"),
    ("R49", "DELETE FROM m_target WHERE val NOT <<IN>> 'b'", "parentheses"),
    ("R49", "DELETE FROM t_kv WHERE k = 'a' <<RETURNING>> k", "OUTPUT"),
    ("R49", "DELETE t FROM m_target t <<JOIN>> m_source s", "ON"),
    ("R49", "UPDATE t SET t.val = 'x' FROM m_target t INNER <<JOIN>> m_source s", "ON"),
    ("R49", "DELETE FROM <<t_kv>> USING orders WHERE k = 'a'", "USING"),
    ("R49", "UPDATE <<t_kv>> JOIN orders ON 1 = 1 SET v = 'x'", "one table"),
    ("R49", "DROP TABLE <<t_kv>> CASCADE", "CASCADE"),
    ("R49", "TRUNCATE TABLE t_kv, <<orders>>", "one table"),
    ("R49", "CREATE OR <<REPLACE>> VIEW v_x AS SELECT k FROM t_kv", "CREATE OR ALTER"),
    ("R49", "CREATE TABLE <<IF>> NOT EXISTS t_x (a int)", "IF NOT EXISTS"),
    ("R01", "CREATE TABLE t_x (a int)\n<<SELECT>> 1 AS a", "one statement"),
    ("R49", "CREATE TABLE t_x AS <<SELECT>> 1 AS a", "INTO"),
    ("R49", "CREATE TABLE t_x (a int) AS <<SELECT>> 1 AS a", "INTO"),
    ("R49", "CREATE TABLE <<[]>> (a int)", "empty"),
    ("R49", "CREATE TABLE t_x (<<[]>> int)", "empty"),
    ("R24", "SET TEXTSIZE <<2>>; UPDATE orders SET remarks = N'!' OUTPUT inserted.remarks WHERE order_id = 1", "cuts"),
    ("R24", "SET TEXTSIZE <<2>>; UPDATE orders SET remarks = N'!' OUTPUT inserted.* WHERE order_id = 1", "cuts"),
    ("R25", "INSERT INTO t_kv WITH (<<NOLOCK>>) (k, v, n) VALUES ('t4', 'x', 9)", "NOLOCK"),
    ("R25", "INSERT INTO t_kv WITH (TABLOCK, <<IGNORE_CONSTRAINTS>>) (k) VALUES ('t5')", "IGNORE_CONSTRAINTS"),
    ("R04", "<<CREATE>> PROCEDURE p AS SELECT 1 AS a", "CREATE PROCEDURE"),
    ("R24", "<<KILL>> 5", "KILL"),
    ("R25", "CREATE TABLE t_x (a varchar(<<8001>>))", "1 to 8000 or max"),
    ("R25", "ALTER TABLE t_kv ALTER COLUMN v bit(<<1>>)", "takes no size"),
    ("R25", "UPDATE t_kv SET n = CASE WHEN k = <<'a'>> THEN NULL ELSE NULL END", "Msg 8133"),
    ("R25", "CREATE TABLE t_x (a int <<SPARSE>> NULL)", "the column property SPARSE has no translation"),
    ("R25", "CREATE TABLE t_x (a uniqueidentifier NOT NULL <<ROWGUIDCOL>>)", "the column property ROWGUIDCOL"),
    ("R25", "CREATE TABLE t_x (a int <<MASKED>> WITH (FUNCTION = 'default()'))", "the column property MASKED"),
    ("R25", "DELETE FROM t_kv WHERE <<CURRENT>> OF c", "WHERE CURRENT OF needs a cursor"),
    ("R25", "UPDATE t_kv SET n = 1 WHERE <<CURRENT>> OF c", "WHERE CURRENT OF needs a cursor"),
    ("R25", "UPDATE t_kv SET <<v>>.WRITE('x', 0, 1) WHERE k = 'a'", "SET column.WRITE(..) has no translation"),
    ("R25", "UPDATE t_kv SET <<v>>.modify('delete /a'), n = 1", "the xml method modify()"),
    ("R25", "UPDATE t_kv SET <<v>>.Reduce(1)", "the method Reduce() of a value"),
    ("R49", "UPDATE t_kv SET <<n>>", "a SET item is <column> = <value>"),
]
PARSER_TEXT = "T-SQL syntax error, or a form that the translator does not read: "
UNREAD = [
    ("R25", "<<WITH>> XMLNAMESPACES ('u' AS n) SELECT 1 AS a", "WITH XMLNAMESPACES has no translation"),
    ("R25", "<<WITH>> XMLNAMESPACES (DEFAULT 'u') SELECT 1 AS a", "WITH XMLNAMESPACES has no translation"),
    ("R25", "SELECT x.BulkColumn FROM <<OPENROWSET>>(BULK 'f.txt', SINGLE_CLOB) AS x", "OPENROWSET(BULK ..)"),
    ("R25", "DECLARE @x xml = '<a/>'; <<SET>> @x.modify('delete /a'); SELECT 1 AS a", "SET @variable.modify(..)"),
    ("R49", "SELECT c.a FROM CHANGETABLE(CHANGES <<orders>>, 0) AS c", PARSER_TEXT),
    ("R49", "SELECT sparse FROM (SELECT 1 AS sparse) x <<LIMIT>> 5", "SQL Server has no LIMIT here"),
]
READS = {"compound": COMPOUND, "unread": UNREAD, "money": MONEY, "control words": CONTROL_WORDS, "strings": STRINGS, "foreign": FOREIGN,
         "trees": TREES, "groups": GROUPS, "types": TYPES, "joins": JOINS, "names": NAMES, "string names": STRING_NAMES,
         "options": OPTIONS, "assignments": ASSIGNMENTS, "odbc": ODBC}
REFUSALS = [("read", *row) for rows in READS.values() for row in rows] + [("write", *row) for row in WRITES]

TRANSLATED = [
    ("read", "SELECT 'Total' 'Label'", "'Total' AS \"Label\"", "'Total' AS \"Label\""),
    ("read", "SELECT 'a' N'b', N'c' N'd'", "'a' AS b, 'c' AS d", "'a' AS \"b\", 'c' AS \"d\""),
    ("read", "SELECT N'Code' = code FROM customers", "code AS \"Code\"", "CODE AS \"Code\""),
    ("read", "SELECT (SELECT 1) 'Label'", "( SELECT 1 ) AS \"Label\"", "FROM DUAL ) AS \"Label\""),
    ("read", "SELECT code + 'x' 'Label' FROM customers", "code || 'x' AS \"Label\"", "CODE || 'x' AS \"Label\""),
    ("read", "SELECT 'a'\n'b', code\nFROM customers", "'a' AS b, code", "'a' AS \"b\", CODE"),
    ("read", "SELECT customer_id ISNULL, code NOTNULL, city LIMIT FROM customers", "city AS \"LIMIT\"",
     "CITY AS LIMIT"),
    ("read", "SELECT NATURAL.order_id FROM orders NATURAL JOIN customers c ON c.customer_id = NATURAL.customer_id",
     "FROM orders AS \"NATURAL\" JOIN customers AS c ON", "FROM ORDERS \"NATURAL\" JOIN CUSTOMERS c ON"),
    ("read", "WITH recursive AS (SELECT 1 AS a) SELECT a FROM recursive", "WITH recursive AS", "WITH recursive AS"),
    ("read", "WITH send AS (SELECT 1 AS receive) SELECT receive FROM send", "WITH send AS", "WITH send AS"),
    ("read", "SELECT date '2024-01-01' FROM kw", "date AS \"2024-01-01\"", "\"DATE\" AS \"2024-01-01\""),
    ("read", "SELECT customer_id FROM customers WHERE ISNULL(name, 'x') = 'x'", "COALESCE(name, 'x')",
     "COALESCE(NAME, 'x')"),
    ("read", "SELECT customer_id FROM customers WHERE customer_id NOT BETWEEN 1 AND 5", "BETWEEN 1 AND 5",
     "BETWEEN 1 AND 5"),
    ("read", "SELECT customer_id FROM customers ORDER BY customer_id OFFSET 0 ROWS FETCH NEXT 2 ROWS ONLY",
     "FETCH NEXT 2 ROWS ONLY", "FETCH NEXT 2 ROWS ONLY"),
    ("read", "SELECT ROW_NUMBER() OVER (w ORDER BY customer_id) AS s FROM customers WINDOW w AS (PARTITION BY state)",
     "ROW_NUMBER() OVER (w ORDER BY customer_id", "ROW_NUMBER() OVER ( PARTITION BY"),
    ("read", "SELECT SUM(customer_id) OVER (PARTITION BY city) AS s FROM customers", "SUM(customer_id) OVER (PARTITION",
     "SUM(CUSTOMER_ID) OVER (PARTITION"),
    ("read", "SELECT COUNT(*) AS n FROM customers GROUP BY GROUPING SETS ((city, state), (city), ())",
     "GROUPING SETS", "GROUPING SETS"),
    ("read", "SELECT o.order_id, (SELECT o.order_id FROM customers c GROUP BY c.customer_id HAVING c.customer_id = 1) "
             "AS a FROM orders o", "SELECT o.order_id FROM customers", "SELECT o.ORDER_ID FROM CUSTOMERS"),
    ("read", "SELECT UPPER(city) AS city, COUNT(*) AS n FROM customers GROUP BY city", "GROUP BY", "GROUP BY"),
    ("read", "SELECT customer_id FROM customers WHERE customer_id = ANY (SELECT customer_id FROM orders)", "= ANY (",
     "= ANY ("),
    ("read", "SELECT p.sku FROM orders o JOIN order_lines l JOIN products p ON p.product_id = l.product_id ON "
             "l.order_id = o.order_id", "ON p.product_id = l.product_id ON l.order_id = o.order_id",
     "ON p.PRODUCT_ID = l.PRODUCT_ID ON l.ORDER_ID = o.ORDER_ID"),
    ("read", "SELECT p.sku FROM orders o LEFT JOIN order_lines l CROSS JOIN products p ON l.order_id = o.order_id",
     "CROSS JOIN products AS p ON l.order_id = o.order_id", "CROSS JOIN PRODUCTS p ON l.ORDER_ID = o.ORDER_ID"),
    ("read", "SELECT COUNT(*) AS n FROM orders o CROSS JOIN customers c, products p", "customers AS c, products AS p",
     "CUSTOMERS c, PRODUCTS p"),
    ("read", "SELECT 'open' AS [return], CASE WHEN 1 = 1 THEN 'try' ELSE 'close' END AS [catch]", "'open' AS return",
     "'open' AS \"return\""),
    ("read", "SELECT 1 AS [a b], 2 AS [ ]", "2 AS \" \"", "2 AS \" \""),
    ("read", "SELECT CAST(code AS [varchar](5)) AS a FROM customers", "AS a", "AS \"a\""),
    ("read", "SELECT 1 /* a /* b */ c */ AS a", "SELECT 1 AS a", "SELECT 1 AS \"a\""),
    ("read", "SELECT $.5 AS a, $5. AS b, \u20ac5.5 AS c", "0.5 AS a, 5. AS b, 5.5 AS c",
     "0.5 AS \"a\", 5. AS \"b\", 5.5 AS \"c\""),
    ("read", "SELECT $ AS a, 1 / (3 + $) AS b", "0 AS a", "0 AS \"a\""),
    ("read", "SELECT 2 * $-5 AS a, $+5 AS b, $-.5 AS c", "2 * -5.0 AS a, 5 AS b, -0.5 AS c",
     "2 * -5 AS \"a\", 5 AS \"b\", -0.5 AS \"c\""),
    ("read", "SELECT 2 * $ -5 AS a, $ +5 AS b, $   -.5 AS c", "2 * -5.0 AS a, 5 AS b, -0.5 AS c",
     "2 * -5 AS \"a\", 5 AS \"b\", -0.5 AS \"c\""),
    ("read", "SELECT ($) AS a, $ * 5 AS b, 1 + $ /* c */ AS c", "( 0 ) AS a, 0.0 * 5 AS b", "( 0 ) AS \"a\", 0 * 5 AS \"b\""),
    ("read", "SELECT CAST(\u00a32.5 AS int) AS m", "CAST(2.5 AS INT)", "2.5"),
    ("read", "SELECT 1e1-7/2 AS v", "- 7 / 2 AS v", "1e1D - TRUNC(7 / 2)"),
    ("read", "SELECT 1e2+1e1 AS v", "CAST(1e2 AS DOUBLE PRECISION) + CAST(1e1 AS DOUBLE PRECISION)", "1e2D + 1e1D"),
    ("read", "SELECT 1e1-7e1-3e1-5 AS v", "- 5 AS v", "1e1D - 7e1D - 3e1D - 5"),
    ("read", "SELECT 1e-7 AS v", "CAST(1e-7 AS DOUBLE PRECISION)", "1e-7D"),
    ("read", "SELECT 1E AS a, 2.5E AS b, 1E + 1 AS c",
     "CAST(1E0 AS DOUBLE PRECISION) AS a, CAST(2.5E0 AS DOUBLE PRECISION) AS b, CAST(1E0 AS DOUBLE PRECISION) + 1 AS c",
     "1E0D AS \"a\", 2.5E0D AS \"b\", CASE WHEN ( 1E0D + 1 )"),
    ("read", "SELECT 1E/3 AS v, 5E-1 AS w", "CAST(1E0 AS DOUBLE PRECISION) / 3 AS v, CAST(5E-1 AS DOUBLE PRECISION) AS w",
     "ELSE 1E0D / 3 END AS \"v\", 5E-1D AS \"w\""),
    ("read", "SELECT .5E AS a, 1.e AS b, 1e1-7E AS c",
     "CAST(0.5E0 AS DOUBLE PRECISION) AS a, CAST(1.e0 AS DOUBLE PRECISION) AS b, CAST(1e1 AS DOUBLE PRECISION) - "
     "CAST(7E0 AS DOUBLE PRECISION) AS c", "0.5E0D AS \"a\", 1.e0D AS \"b\", CASE WHEN ( 1e1D - 7E0D )"),
    ("read", "SELECT 1E+ AS v", "CAST(1E+0 AS DOUBLE PRECISION) AS v", "1E+0D AS \"v\""),
    ("read", "SELECT 0x1E AS a, '1E' AS b, 1 E", "'1E' AS b, 1 AS \"E\"", "'1E' AS \"b\", 1 AS E"),
    ("read", "SET TEXTSIZE -1; SET TEXTSIZE 2147483647; SELECT 1 AS v", "SELECT 1 AS v", "SELECT 1 AS \"v\""),
    ("read", "SET TEXTSIZE 5; SET TEXTSIZE -1; SELECT remarks FROM orders", "SELECT remarks", "SELECT REMARKS"),
    ("read", "SET TEXTSIZE 5; SELECT CAST('abcdefgh' AS varchar(20)) AS a, LEN(CAST('abcdefgh' AS varchar(max))) AS n",
     "CAST('abcdefgh' AS VARCHAR(20)) AS a", "CAST('abcdefgh' AS VARCHAR2(20 CHAR)) AS \"a\""),
    ("read", "SET TEXTSIZE 0; SELECT 'a' AS a, N'b' AS b, UPPER(status) AS c, CONCAT(status, 'x') AS d, CAST(1 AS varchar) "
             "AS e, order_date, NULL AS f FROM orders", "UPPER(status) AS c", "UPPER(STATUS) AS \"c\""),
    ("read", "SET TEXTSIZE 5; SELECT q.s FROM (SELECT status AS s, remarks AS r FROM orders) q", "SELECT q.s", "SELECT q.s"),
    ("read", "SET TEXTSIZE 1; SELECT CHAR(65) AS a, SPACE(3) AS b, 0x4142 AS c, SUSER_SNAME() AS d", "SELECT CHR(65) AS a",
     "SELECT CHR(65) AS \"a\""),
    ("read", "SET TEXTSIZE 1; SELECT CONCAT(status, NULL, order_id, '!') AS a, CONCAT(CHOOSE(order_id, 'b', 'c'), "
             "@@VERSION, SOUNDEX(status), OBJECT_NAME(order_id), DB_ID()) AS b FROM orders",
     "CONCAT(status, NULL, order_id, '!') AS a", "STATUS || NULL || TO_CHAR(ORDER_ID) || '!' AS \"a\""),
    ("read", "SET TEXTSIZE 1; SELECT CHOOSE(order_id, 'b', 'c') AS a, SOUNDEX(status) AS b, OBJECT_NAME(order_id) "
             "AS c, (SELECT STRING_AGG(city, ',') FROM customers) AS d, @@VERSION AS e FROM orders",
     "WHEN 2 THEN 'c' END AS a", "WHEN 2 THEN 'c' END AS \"a\""),
    ("read", "SET TEXTSIZE 1; SELECT LEN(CONCAT(dbo.f(1), 'a')) AS a, CAST(CONCAT(dbo.f(1), 'b') AS varchar(9)) AS b, "
             "CASE WHEN CONCAT(dbo.f(1), 'c') = 'c' THEN 'd' END AS c", "THEN 'd' END AS c", "THEN 'd' END AS \"c\""),
    ("read", "SET TEXTSIZE 1; SELECT CONCAT(value, '!') AS a FROM STRING_SPLIT('a,b', ',')", "CONCAT(value, '!') AS a",
     "value || '!' AS \"a\""),
    ("read", "SET TEXTSIZE 5; SELECT c.* FROM customers c WHERE EXISTS (SELECT remarks FROM orders)", "c.*", "c.*"),
    ("write", "SET TEXTSIZE 2; UPDATE orders SET remarks = remarks + N'!' WHERE order_id = 1001",
     "SET remarks = remarks || '!'", "REMARKS || '!'"),
    ("write", "SET TEXTSIZE 2; UPDATE orders SET remarks = N'!' OUTPUT inserted.order_id WHERE order_id = 1001",
     "RETURNING order_id", "RETURNING ORDER_ID"),
    ("write", "SET TEXTSIZE 2; INSERT INTO m_target (id, val, qty) OUTPUT inserted.* VALUES (1, 'x', 2)", "RETURNING",
     "RETURNING"),
    ("write", "SET TEXTSIZE 2; SELECT order_id, remarks INTO t_new FROM orders", "SELECT order_id, remarks INTO",
     "SELECT ORDER_ID, REMARKS FROM"),
    ("read", "SET ANSI_NULLS, ANSI_PADDING, ANSI_WARNINGS, ARITHABORT, CONCAT_NULL_YIELDS_NULL, QUOTED_IDENTIFIER ON; "
             "SELECT 1 AS a", "SELECT 1 AS a", "SELECT 1 AS \"a\""),
    ("read", "SET ANSI_NULLS, QUOTED_IDENTIFIER ON\nGO\nSET NOCOUNT, XACT_ABORT ON\nSELECT 1 AS v", "SELECT 1 AS v",
     "SELECT 1 AS \"v\""),
    ("read", "SET NOCOUNT, QUOTED_IDENTIFIER OFF; SELECT \"abc\" AS s", "'abc' AS s", "'abc' AS \"s\""),
    ("read", "SET QUOTED_IDENTIFIER OFF; SELECT \"a\\\nb\" AS s, LEN(\"a\\\r\nb\") AS n", "'ab' AS s, 2 AS n",
     "'ab' AS \"s\", 2 AS \"n\""),
    ("read", "SET QUOTED_IDENTIFIER, NOCOUNT OFF; SELECT \"abc\" AS s", "'abc' AS s", "'abc' AS \"s\""),
    ("read", "SET STATISTICS IO, TIME ON; SELECT 1 AS v", "SELECT 1 AS v", "SELECT 1 AS \"v\""),
    ("read", "DECLARE @a int, @b int; SELECT @a = 1, @b = 2; SELECT @a AS a, @b AS b", "1 AS a, 2 AS b",
     "1 AS \"a\", 2 AS \"b\""),
    ("read", "SELECT {ts '2024-01-01 23:59:59.999'} AS a", "TIMESTAMP '2024-01-02 00:00:00'", "DATE '2024-01-02'"),
    ("read", "SELECT order_id FROM orders WHERE order_date >= {ts '2024-12-31 23:59:59.998'}",
     "TIMESTAMP '2024-12-31 23:59:59.997'", "TIMESTAMP '2024-12-31 23:59:59.997'"),
    ("read", "SET DATEFORMAT dmy; SELECT {d '2024-02-03'} AS d", "TIMESTAMP '2024-02-03 00:00:00'",
     "DATE '2024-02-03'"),
    ("read", "SELECT customer_id, 'n' = COUNT(*) FROM orders GROUP BY customer_id ORDER BY n",
     "GROUP BY customer_id ORDER BY n NULLS FIRST", 'GROUP BY CUSTOMER_ID ORDER BY "n" NULLS FIRST'),
    ("read", "SELECT N'c' = customer_id, COUNT(*) AS n FROM orders GROUP BY customer_id ORDER BY c",
     "GROUP BY customer_id ORDER BY c NULLS FIRST", 'GROUP BY CUSTOMER_ID ORDER BY "c" NULLS FIRST'),
    ("read", "SELECT * FROM (SELECT TOP 3 customer_id, 'n' = COUNT(*) FROM orders GROUP BY customer_id ORDER BY n) q",
     "ORDER BY n NULLS FIRST LIMIT 3", "ORDER BY n NULLS FIRST FETCH FIRST 3 ROWS ONLY"),
    ("read", "SET QUOTED_IDENTIFIER OFF; SELECT customer_id, \"n\" = COUNT(*) FROM orders GROUP BY customer_id "
             "ORDER BY n",
     "GROUP BY customer_id ORDER BY n NULLS FIRST", 'GROUP BY CUSTOMER_ID ORDER BY "n" NULLS FIRST'),
    ("read", "SELECT util.value(customer_id) AS v FROM customers", "util.value(customer_id)",
     "util.value(CUSTOMER_ID)"),
    ("read", "SELECT [util].[value](1, 2) AS v, util.query(1) AS w, util.exist(1, 2) AS x, util.value('a') AS y",
     "\"util\".\"value\"(1, 2) AS v, util.query(1) AS w, util.exist(1, 2) AS x, util.value('a') AS y",
     "\"util\".\"value\"(1, 2) AS \"v\", util.query(1) AS \"w\", util.exist(1, 2) AS \"x\", util.value('a') AS \"y\""),
    ("write", "INSERT INTO t_kv (k, v, n) SELECT 'q', 'b' 'v', 9", "SELECT 'q', 'b' AS v, 9",
     "SELECT 'q', 'b' AS v, 9"),
    ("write", "DELETE FROM m_target WHERE val NOT IN ('B')", "IN ('B')", "IN ('B')"),
    ("write", "CREATE OR ALTER VIEW v_x AS SELECT k FROM t_kv", "CREATE OR REPLACE VIEW v_x",
     "CREATE OR REPLACE VIEW v_x"),
    ("write", "CREATE TABLE t_x (a int, )", "a integer", "a NUMBER(10)"),
    ("write", "SELECT k, n INTO t_x FROM t_kv", "INTO t_x", "CREATE TABLE t_x AS"),
    ("write", "INSERT INTO t_kv WITH (TABLOCK) (k, v, n) VALUES ('t1', 'x', 9)", "INSERT INTO t_kv (",
     "INSERT INTO T_KV ("),
    ("write", "INSERT t_kv WITH (TABLOCKX, HOLDLOCK) (k) VALUES ('t3')", "INSERT INTO t_kv (", "INSERT INTO T_KV ("),
    ("write", "CREATE TABLE t_x (sparse int, masked int)", "sparse integer, masked integer",
     "sparse NUMBER(10), masked NUMBER(10)"),
]
SAME = [
    ("read", "DECLARE @a int = 10; SET @a -= 3 - 1; SELECT @a AS a", "DECLARE @a int = 10; SET @a = @a - (3 - 1); "
                                                                     "SELECT @a AS a"),
    ("read", "DECLARE @s varchar(9) = 'x'; SET @s += 'a\\\nb'; SELECT @s AS s",
     "DECLARE @s varchar(9) = 'x'; SET @s = @s + ('ab'); SELECT @s AS s"),
    ("write", "UPDATE m_target SET val += 'a\\\nb' WHERE id = 1",
     "UPDATE m_target SET val = val + ('ab') WHERE id = 1"),
    ("write", "SET QUOTED_IDENTIFIER OFF; UPDATE customers SET name += \"code\" WHERE customer_id = 1",
     "UPDATE customers SET name = name + ('code') WHERE customer_id = 1"),
    ("write", "UPDATE products SET rating += CAST(1 AS real), qty_on_hand += DATEPART(w, '20240102') WHERE "
              "product_id = 5", "UPDATE products SET rating = rating + (CAST(1 AS real)), qty_on_hand = qty_on_hand + "
                                "(DATEPART(w, '20240102')) WHERE product_id = 5"),
    ("write", "UPDATE products SET qty_on_hand += (SELECT COUNT(*) FROM orders WITH (INDEX = 1)) WHERE product_id = 5",
     "UPDATE products SET qty_on_hand = qty_on_hand + ((SELECT COUNT(*) FROM orders)) WHERE product_id = 5"),
    ("write", "UPDATE a SET qty += s.qty, val += '!' FROM m_target a JOIN m_source s ON s.id = a.id",
     "UPDATE a SET qty = a.qty + (s.qty), val = a.val + ('!') FROM m_target a JOIN m_source s ON s.id = a.id"),
    ("write", "UPDATE m_target SET qty += 1 FROM m_target JOIN m_source ON m_source.id = m_target.id",
     "UPDATE m_target SET qty = m_target.qty + (1) FROM m_target JOIN m_source ON m_source.id = m_target.id"),
    ("write", "MERGE INTO m_target AS t USING m_source AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET qty += s.qty;",
     "MERGE INTO m_target AS t USING m_source AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET qty = t.qty + (s.qty);"),
    ("write", "MERGE INTO m_target AS t USING m_source AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET t.qty += CASE "
              "WHEN s.qty > 40 THEN 1 ELSE 2 END, t.val += s.val WHEN NOT MATCHED THEN INSERT (id, val) VALUES (s.id, "
              "s.val);",
     "MERGE INTO m_target AS t USING m_source AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET t.qty = t.qty + (CASE "
     "WHEN s.qty > 40 THEN 1 ELSE 2 END), t.val = t.val + (s.val) WHEN NOT MATCHED THEN INSERT (id, val) VALUES (s.id, "
     "s.val);"),
    ("write", "SET QUOTED_IDENTIFIER OFF; ALTER TABLE t_alt ADD CONSTRAINT df_q DEFAULT \"abc\" FOR v",
     "ALTER TABLE t_alt ADD CONSTRAINT df_q DEFAULT 'abc' FOR v"),
]
OPEN_TOKENS = [
    ("SELECT 'abc", 1, 8, "string"),
    ("SELECT 1 AS a,\n  'abc\ndef", 2, 3, "string"),
    ("SELECT 'it''s", 1, 8, "string"),
    ("SELECT [abc", 1, 8, "name"),
    ("SELECT [a]]", 1, 8, "name"),
    ("SELECT 1 /* abc", 1, 10, "comment"),
    ("SELECT 1 /* a /* b */ AS a", 1, 10, "comment"),
    ("SELECT 1 -- 'abc\n, 'x", 2, 3, "string"),
    ("SELECT 1 AS a\nGO\nSELECT 'x", 3, 8, "string"),
    ("SELECT \"abc", 1, 8, "text in double quotes"),
    ("SET QUOTED_IDENTIFIER OFF; SELECT \"abc", 1, 35, "text in double quotes"),
    ("SET QUOTED_IDENTIFIER OFF\nGO\nSELECT \"abc", 3, 8, "text in double quotes"),
    ("SELECT 1 AS a -- c\r, 'b\n , [c", 2, 3, "string"),
    ("SELECT 1 AS a -- it's\r, 'abc", 2, 3, "string"),
]


def _run(sql, target, mode):
    catalogue = FIXTURE["dml" if mode == "write" else "select"][target]
    result = translate(sql, target, schema=catalogue, mode=mode)
    return result, " ".join(result.sql.split())


def _refusal(sql, target, mode):
    with pytest.raises(Refused) as info:
        _run(sql, target, mode)
    return info.value


def _marked(text):
    found = re.search(r"<<(.*?)>>(?!>)", text, re.S)
    sql = text[:found.start()] + found.group(1) + text[found.end():]
    at = found.start()
    return sql, sql.count("\n", 0, at) + 1, at - sql.rfind("\n", 0, at), len(found.group(1))


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("mode, code, text, part", REFUSALS, ids=[row[2] for row in REFUSALS])
def test_a_refusal_names_its_token(mode, code, text, part, target):
    sql, line, column, length = _marked(text)
    refusal = _refusal(sql, target, mode)
    assert refusal.code == code, str(refusal)
    assert (refusal.line, refusal.column, refusal.length) == (line, column, length), str(refusal)
    assert part in refusal.message, refusal.message


@pytest.mark.parametrize("mode, sql, postgres, oracle", TRANSLATED, ids=[row[1] for row in TRANSLATED])
def test_a_valid_form_translates(mode, sql, postgres, oracle):
    for target, part in (("postgres", postgres), ("oracle", oracle)):
        _, text = _run(sql, target, mode)
        assert part in text, (target, text)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("mode, sql, spelled_out", SAME, ids=[row[1] for row in SAME])
def test_a_short_form_gives_the_text_of_the_long_form(mode, sql, spelled_out, target):
    assert _run(sql, target, mode)[1] == _run(spelled_out, target, mode)[1]


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("sql, line, column, kind", OPEN_TOKENS, ids=[row[0] for row in OPEN_TOKENS])
def test_an_open_token_is_named_at_its_start(sql, line, column, kind, target):
    refusal = _refusal(sql, target, "read")
    assert (refusal.code, refusal.line, refusal.column) == ("R49", line, column), str(refusal)
    assert "the %s that starts here does not end" % kind in refusal.message


@pytest.mark.parametrize("target", TARGETS)
def test_half_of_a_surrogate_pair_is_refused_at_its_position(target):
    refusal = _refusal("SELECT 1 AS a,\n  N'a\ud800b' AS b", target, "read")
    assert (refusal.code, refusal.line, refusal.column) == ("R49", 2, 6), str(refusal)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text, column, length", [
    ("SELECT 'a\0b' AS a", 8, 5), ("SELECT N'a\0b' AS a", 8, 6), ("SELECT 1 AS [a\0b]", 13, 5)])
def test_a_nul_in_a_statement_is_refused(text, column, length, target):
    refusal = _refusal(text, target, "read")
    assert (refusal.code, refusal.line, refusal.column, refusal.length) == ("R25", 1, column, length), str(refusal)
    assert "Msg 105" in refusal.message and "CHAR(0)" in refusal.message


@pytest.mark.parametrize("target", TARGETS)
def test_a_removed_insert_hint_is_named_in_the_warning(target):
    result, _ = _run("INSERT INTO t_kv WITH (TABLOCK) (k, v, n) VALUES ('t1', 'x', 9)", target, "write")
    assert any(note.code == "W04" and "WITH (TABLOCK)" in note.text for note in result.warnings), result.warnings


@pytest.mark.parametrize("option, value, code", [
    ("NUMERIC_ROUNDABORT", "OFF", "R24"), ("XACT_ABORT", "ON", "R09"), ("ROWCOUNT", "5", "R09"),
    ("ANSI_WARNINGS", "OFF", "R24"), ("ANSI_NULLS", "OFF", "R07"), ("NOEXEC", "ON", "R24"),
    ("LANGUAGE", "french", "R08"), ("DATEFIRST", "8", "R24"), ("TEXTSIZE", "-5", "R24")])
def test_a_set_option_that_write_refuses(option, value, code):
    for target in TARGETS:
        assert _refusal("SET %s %s; DELETE FROM t_kv" % (option, value), target, "write").code == code


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("option, value", [
    ("LOCK_TIMEOUT", "ON"), ("LOCK_TIMEOUT", "OFF"), ("LOCK_TIMEOUT", "5.5"), ("NOCOUNT", "5"),
    ("ARITHABORT", "BANANA"), ("QUOTED_IDENTIFIER", "7"), ("XACT_ABORT", "5")])
def test_a_value_that_a_set_option_does_not_take_is_refused(option, value, target):
    refusal = _refusal("SET %s %s; SELECT 1 AS a" % (option, value), target, "read")
    assert refusal.code == "R24" and "SET %s %s" % (option, value) in refusal.message
    code = "R09" if option == "XACT_ABORT" else "R24"
    assert _refusal("SET %s %s; DELETE FROM t_kv" % (option, value), target, "write").code == code


@pytest.mark.parametrize("target", TARGETS)
def test_a_set_list_takes_the_values_of_each_option(target):
    assert _refusal("SET NOCOUNT, LOCK_TIMEOUT ON; DELETE FROM t_kv", target, "write").code == "R24"
    assert "2 AS" in _run("SET NOCOUNT, ARITHABORT ON\nSELECT 1 AS a, 2 AS b", target, "read")[1]
    for settings in ("SET NOCOUNT, ARITHABORT OFF", "SET NOCOUNT, QUOTED_IDENTIFIER ON", "SET LOCK_TIMEOUT 5000",
                     "SET LOCK_TIMEOUT -1", "DECLARE @w int = 5; SET LOCK_TIMEOUT @w", "SET nocount on"):
        assert _run(settings + "; DELETE FROM t_kv", target, "write")[1].upper() == "DELETE FROM T_KV"


LEVELS = ("WITH n AS (SELECT 1 AS i UNION ALL SELECT i + 1 FROM n WHERE i < %d) SELECT COUNT(*) AS c FROM n OPTION (%s)")
HINT = "USE HINT('DISABLE_PARAMETER_SNIFFING')"


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("levels, limit, stops", [
    (150, "MAXRECURSION 0", False), (150, "maxrecursion 200", False), (50, "MAXRECURSION 10", True),
    (150, "RECOMPILE", True), (50, "RECOMPILE", False)])
def test_a_use_hint_keeps_the_recursion_limit_beside_it(levels, limit, stops, target):
    for options in (limit, "%s, %s" % (limit, HINT), "%s, %s" % (HINT, limit)):
        if stops:
            assert "Msg 530" in _refusal(LEVELS % (levels, options), target, "read").message
        else:
            result, _ = _run(LEVELS % (levels, options), target, "read")
            assert any(note.code == "W04" and options.upper() in note.text.upper() for note in result.warnings)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("value", ["2000000000", "2147479999", "2147483000", "2147483599", "2147483646", "2147483647"])
def test_a_text_size_up_to_the_largest_int_is_a_limit(value, target):
    assert _run("SET TEXTSIZE %s; SELECT 1 AS v" % value, target, "read")[1].startswith("SELECT 1 AS")


@pytest.mark.parametrize("rule, mode, make", [
    ("B05", "write", lambda n: "INSERT INTO t WITH (TABLOCK) (a) VALUES (1);\n" * n),
    ("B02", "read", lambda n: "SET NOCOUNT, NUMERIC_ROUNDABORT OFF;\n" * n + "SELECT 1 AS a"),
    ("B08", "read", lambda n: "SELECT " + ", ".join("$1 + 1e1-%d" % i for i in range(n)))],
    ids=["INSERT hints", "SET lists", "signs after a float"])
def test_the_edits_are_linear_work(rule, mode, make):
    n, once, four, rules = _linear(make, lambda text: _prepass(text, mode))
    assert rule in rules, rules
    _within_eight_times(rule, n, once, four)


@pytest.mark.parametrize("sql", [
    "UPDATE a SET qty += qty FROM m_target a JOIN m_source s ON s.id = a.id",
    "UPDATE a SET qty = qty + s.qty FROM m_target a JOIN m_source s ON s.id = a.id"])
def test_an_ambiguous_read_stays_refused(sql):
    for target in TARGETS:
        assert _refusal(sql, target, "write").code == "R19"


def test_equal_edits_are_one_and_other_overlaps_are_refused():
    edits = tsql_batch._Edits("abcdef")
    edits.replace(1, 3, "X")
    edits.replace(1, 3, "X")
    assert edits.apply() == "aXdef"
    edits = tsql_batch._Edits("abcdef")
    edits.blank(1, 5)
    edits.replace(2, 3, "X")
    assert edits.apply() == "a    f"
    edits = tsql_batch._Edits("abcdef")
    edits.replace(1, 4, "X")
    edits.replace(2, 5, "Y")
    with pytest.raises(tsql_batch.EditOverlap):
        edits.apply()


def test_open_token_and_first_words_read_the_same_quotes_and_comments():
    assert open_token("SELECT 'a''b', [c]]d], \"e\"\"f\" /* /* */ */ -- '") is None
    assert open_token("SELECT \"abc") == ("text in double quotes", 7)
    assert tsql_batch._first_word("/* a /* b */ c */ -- d\n ( SELECT 1") == first_words("select", 1)[0] == "SELECT"
    assert tsql_batch._first_word("") is None
