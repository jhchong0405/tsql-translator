"""The casts, the number and text forms and the NULL condition of string +."""

import copy
import json
import re
from decimal import Decimal
from pathlib import Path

import pytest
import sqlglot
from sqlglot import exp

from tsql_translator import Refused, translate, tsql, tsql_base, tsql_casts, tsql_dialects, tsql_nodes, tsql_numbers

HERE = Path(__file__).resolve().parent
FIXTURE = json.loads((HERE / "tsql_corpus" / "schema_fixture.json").read_text(encoding="utf-8"))["catalogues"]
TARGETS = ("oracle", "postgres")
T = tsql_base.T


def run(sql, target, catalogue=None, mode="read"):
    schema = FIXTURE[catalogue][target] if isinstance(catalogue, str) else catalogue
    return " ".join(translate(sql, target, schema=schema, mode=mode).sql.split())


def item(sql, target, catalogue=None):
    text = run("SELECT %s AS v" % sql, target, catalogue)
    head, tail = "SELECT ", ' AS "v" FROM DUAL' if target == "oracle" else " AS v"
    assert text.startswith(head) and text.endswith(tail), text
    return text[len(head):-len(tail)]


def refusal(sql, target, catalogue=None, mode="read"):
    with pytest.raises(Refused) as info:
        run(sql, target, catalogue, mode)
    return info.value


def context(target):
    return tsql_base.RuleContext(target, "read", tsql.Options(), None)


UPDATE_JOIN = ("UPDATE o SET status = c.code + '-1' FROM orders o LEFT JOIN customers c "
               "ON c.customer_id = o.customer_id")


@pytest.mark.parametrize("sql, tested", [
    (UPDATE_JOIN, ["c.CODE"]),
    ("UPDATE o SET status = c.code + '-1' FROM customers c RIGHT JOIN orders o ON c.customer_id = o.customer_id",
     ["c.CODE"]),
    ("DELETE o FROM orders o LEFT JOIN customers c ON c.customer_id = o.customer_id WHERE c.code + 'x' <> 'C001x'",
     ["c.CODE"]),
    ("DELETE o FROM orders o LEFT JOIN customers c ON c.customer_id = o.customer_id WHERE c.code + 'x' IS NULL",
     ["c.CODE"]),
    ("MERGE INTO orders AS t USING (customers c LEFT JOIN products p ON p.product_id = c.customer_id) ON "
     "t.customer_id = c.customer_id WHEN MATCHED THEN UPDATE SET status = p.sku + c.code;", ["s_.v2_"]),
    ("UPDATE o SET status = p.sku + o.order_no FROM orders o LEFT JOIN customers c INNER JOIN products p ON "
     "p.product_id = c.customer_id ON o.customer_id = c.customer_id", ["p.SKU"])])
def test_outer_join_in_a_write(sql, tested):
    text = run(sql, "oracle", "dml", "write")
    names = ("c.CODE", "p.SKU", "o.ORDER_NO", "s_.v2_", "s_.v3_")
    assert [name for name in names if "WHEN %s IS NULL THEN NULL" % name in text] == tested


JOINED = {"o": "o.order_no", "c": "c.code", "p": "p.sku"}


@pytest.mark.parametrize("names, source, tested", [
    ("oc", "(orders o LEFT JOIN customers c ON c.customer_id = o.customer_id)", "c"),
    ("oc", "(orders o FULL JOIN customers c ON c.customer_id = o.customer_id)", "oc"),
    ("ocp", "((orders o INNER JOIN customers c ON c.customer_id = o.customer_id) LEFT JOIN products p ON "
            "p.product_id = o.order_id)", "p"),
    ("ocp", "orders o LEFT JOIN customers c INNER JOIN products p ON p.product_id = c.customer_id ON o.customer_id = "
            "c.customer_id", "cp"),
    ("ocp", "customers c RIGHT JOIN orders o LEFT JOIN products p ON p.product_id = o.order_id ON c.customer_id = "
            "o.customer_id", "cp"),
    ("ocp", "customers c RIGHT JOIN (orders o INNER JOIN products p ON p.product_id = o.order_id) ON c.customer_id = "
            "o.customer_id", "c"),
    ("oc", "orders o CROSS JOIN customers c", "")])
def test_outer_join_names(names, source, tested):
    text = run("SELECT %s FROM %s" % (", ".join("%s + '-' AS v%s" % (JOINED[n], n) for n in names), source), "oracle",
               "select")
    column = {name: "%s.%s" % (name, JOINED[name].split(".")[1].upper()) for name in names}
    assert "".join(n for n in names if "WHEN %s IS NULL THEN NULL" % column[n] in text) == tested


def test_outer_apply_and_bare_column():
    apply = "SELECT %s + 'x' AS v FROM orders o OUTER APPLY (SELECT c.code FROM customers c WHERE c.customer_id = " \
            "o.customer_id) d"
    assert "WHEN d.CODE IS NULL THEN NULL" in run(apply % "d.code", "oracle", "select")
    assert "IS NULL" not in run(apply % "o.order_no", "oracle", "select")
    bare = "SELECT order_no + 'x' AS v FROM orders LEFT JOIN products ON product_id = order_id"
    assert "WHEN ORDER_NO IS NULL THEN NULL" in run(bare, "oracle", "select")


@pytest.mark.parametrize("group", ["ROLLUP(order_id)", "CUBE(order_id)", "GROUPING SETS ((order_id), ())",
                                   "order_id WITH ROLLUP", "ROLLUP((order_id, line_no))"])
def test_group_item_of_a_subtotal(group):
    sql = "SELECT ISNULL('Order ' + CAST(l.order_id AS varchar(10)), 'Total') AS k FROM order_lines l GROUP BY " + group
    assert "CASE WHEN l.ORDER_ID IS NULL THEN NULL ELSE 'Order ' ||" in run(sql, "oracle", "select")


def test_group_item_without_a_subtotal():
    sql = "SELECT 'n' + CAST(order_id AS varchar(10)) AS k FROM order_lines GROUP BY order_id"
    assert "IS NULL" not in run(sql, "oracle", "select")
    total = "SELECT MAX(sku + '-') AS k, COUNT(*) AS n FROM products GROUP BY ROLLUP(sku)"
    assert "SKU IS NULL" not in run(total, "oracle", "select")


@pytest.mark.parametrize("group", ["ROLLUP(YEAR(order_date))", "YEAR(order_date)"])
def test_group_item_that_is_an_expression(group):
    sql = "SELECT 'y' + CAST(YEAR(o.order_date) AS varchar(4)) AS v FROM orders o GROUP BY " + group
    text = run(sql, "oracle", "select")
    assert ("CASE WHEN ( EXTRACT(YEAR FROM o.ORDER_DATE) ) IS NULL THEN NULL" in text) == group.startswith("ROLLUP")


def test_group_item_with_a_nullable_column():
    sql = "SELECT 'n' + CAST(parent_id + 1 AS varchar(10)) AS v FROM products GROUP BY parent_id + 1"
    text = run(sql, "oracle", "select")
    assert text.startswith("SELECT CASE WHEN ( CASE") and "WHEN PARENT_ID IS NULL" not in text


@pytest.mark.parametrize("value", ["SUM(qty)", "AVG(qty)", "SUM(qty) * 2", "SUM(DISTINCT qty)", "SUM(LEN(status))",
                                   "SUM(qty) OVER (PARTITION BY l.order_id)"])
def test_aggregate_in_string_plus(value):
    sql = "SELECT 'T' + CAST(%s AS varchar(10)) AS a FROM order_lines l JOIN orders o ON o.order_id = l.order_id"
    text = run(sql % value, "oracle", "select")
    condition = text[len("SELECT CASE WHEN "):text.index(" THEN NULL ELSE 'T' ||")]
    assert all(part.startswith(("SUM(", "AVG(")) and part.endswith(" IS NULL") for part in condition.split(" OR "))


@pytest.mark.parametrize("sql, tail", [
    ("REPLICATE('a', 5000) + REPLICATE('b', 5000)", "LEFT(REPEAT('a', 5000) || REPEAT('b', 5000), 8000)"),
    ("REPLICATE('a', 5000) + N'b'", "LEFT(REPEAT('a', 5000) || 'b', 4000)"),
    ("REPLICATE('a', 5000) + REPLICATE('b', 5000) + CAST('c' AS varchar(max))",
     "LEFT(REPEAT('a', 5000) || REPEAT('b', 5000), 8000) || CAST('c' AS TEXT)"),
    ("CAST('c' AS varchar(max)) + REPLICATE('b', 5000)", "CAST('c' AS TEXT) || REPEAT('b', 5000)"),
    ("REPLICATE('a', 8000) + LEFT(CAST('bc' AS varchar(max)), 2)",
     "REPEAT('a', 8000) || LEFT(CAST(CAST('bc' AS TEXT) AS TEXT), 2)"),
    ("REPLICATE('a', 8000) + LEFT('bc', 2)", "LEFT(REPEAT('a', 8000) || LEFT('bc', 2), 8000)"),
    ("'a' + 'b'", "'a' || 'b'")])
def test_string_plus_over_the_limit(sql, tail):
    assert item(sql, "postgres") == tail


@pytest.mark.parametrize("value, cut", [
    ("CAST(ref AS nvarchar(4000))", True), ("CONVERT(nvarchar(4000), ref)", True), ("LEFT(ref, 4000)", True),
    ("SUBSTRING(ref, 1, 4000)", True), ("UPPER(CAST(ref AS nvarchar(4000)))", True), ("ref", False),
    ("LEFT(ref, id)", False), ("ISNULL(ref, CAST(ref AS nvarchar(4000)))", False)])
def test_string_plus_of_a_column_with_a_written_length(value, cut):
    tables = json.loads((HERE / "tsql_corpus" / "schema_pg_subset.json").read_text(encoding="utf-8"))
    text = run("SELECT %s + N' x' AS k FROM res_partner" % value, "postgres", tables)
    assert (" || ' x', '(" in text and ", 4000 )" in text) is cut and "|| ' x'" in text


def test_string_plus_of_a_column_without_a_length():
    tables = json.loads((HERE / "tsql_corpus" / "schema_pg_subset.json").read_text(encoding="utf-8"))
    text = run("SELECT ref + '-' + vat AS k FROM res_partner", "postgres", tables)
    assert text == "SELECT ref || '-' || vat AS k FROM res_partner"
    for source in ("res_partner", "(SELECT ref FROM res_partner) AS d",
                   "(SELECT UPPER(ref) AS ref FROM res_partner) AS d"):
        text = run("SELECT ref + '-' + CAST('a' AS nvarchar(4000)) AS k FROM " + source, "postgres", tables)
        assert text.startswith("SELECT ref || '-' || CAST('a' AS VARCHAR(4000)) AS k FROM ")


def refused_binary(sql, target):
    found = refusal("SELECT %s AS v" % sql, target)
    assert found.code == "R25" and "a binary value as an argument of" in found.message and found.line == 1


@pytest.mark.parametrize("sql, oracle, postgres", [
    ("REPLACE(CAST('13:45:10' AS time(3)), ':', '')", "RPAD(NVL(SUBSTR('13:45:10', 10), '0'), 3, '0')",
     "REPLACE(TO_CHAR(TIME '13:45:10', 'HH24:MI:SS.MS'), ':', '')"),
    ("CHARINDEX('.', CAST('13:45:10' AS time))", "RPAD(NVL(SUBSTR('13:45:10', 10), '0'), 7, '0')",
     "UPPER(TO_CHAR(TIME '13:45:10', 'HH24:MI:SS.US\"0\"'))"),
    ("REPLACE(CAST('13:45:10' AS time(0)), ':', '')", "REPLACE('13:45:10', ':', '')",
     "REPLACE(TO_CHAR(TIME '13:45:10', 'HH24:MI:SS'), ':', '')"),
    ("REPLACE(CAST('2024-02-29 13:45:10 +08:00' AS datetimeoffset(3)), ':', '')", "'YYYY-MM-DD HH24:MI:SS.FF3 TZH:TZM'",
     "'YYYY-MM-DD HH24:MI:SS.MS') || ' ' ||")])
def test_time_as_a_text_argument(sql, oracle, postgres):
    assert oracle in item(sql, "oracle") and postgres in item(sql, "postgres")


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("sql, text", [
    ("REPLACE(0x414243, 'B', 'x')", "REGEXP_REPLACE('ABC', 'B', 'x', "),
    ("STUFF(0x414243, 1, 1, 'z')", "WHEN 1 > LENGTH('ABC') THEN NULL"), ("CHARINDEX('B', 0x414243)", "UPPER('ABC')"),
    ("REPLACE(0x80, 'B', 'x')", "REGEXP_REPLACE('\u20ac', 'B', 'x', "), ("UNICODE(0x4100)", "65"),
    ("REPLACE('ABC', 'B', 0x4142)", "REGEXP_REPLACE('ABC', 'B', 'AB', "), ("REVERSE(0x4142)", "'AB'"),
    ("CONCAT('id: ', 0x41)", "'A'"), ("CONCAT_WS('-', 0x41, 'b')", "'A'")])
def test_binary_as_a_text_argument(sql, text, target):
    assert text in item(sql, target)


@pytest.mark.parametrize("target", TARGETS)
def test_binary_text_that_is_not_made(target):
    refused_binary("REPLACE(0x4100, 'B', 'x')", target)
    refused_binary("REPLACE(CAST(NULL AS varbinary(3)), 'B', 'x')", target)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("sql", ["UPPER(0x61)", "STRING_AGG(0x41, ',')"])
def test_binary_in_upper_and_string_agg(sql, target):
    refused_binary(sql, target)


def test_text_argument_with_a_text_form():
    assert item("REPLACE(CAST('10:11:12' AS time(0)), ':', '')", "oracle") == "REPLACE('10:11:12', ':', '')"
    assert item("REVERSE(CAST('10:11:12' AS time(3)))", "postgres") == "REVERSE(TO_CHAR(TIME '10:11:12', 'HH24:MI:SS.MS'))"
    assert item("REVERSE(12345)", "postgres") == "REVERSE(CAST(12345 AS TEXT))"
    schema = copy.deepcopy(FIXTURE["select"]["oracle"])
    for table in schema["objects"]:
        for column in table.get("columns", ()):
            if column["name"] == "ORDERED_AT":
                column["data_type"] = "DATE"
    sql = "SELECT REPLACE(ordered_at, ':', '') AS v FROM orders"
    assert "TO_CHAR(CAST(ORDERED_AT AS TIMESTAMP), 'YYYY-MM-DD HH24:MI:SS.FF6')" in run(sql, "oracle", schema)
    assert "TO_CHAR(ORDERED_AT, 'YYYY-MM-DD HH24:MI:SS.FF6')" in run(sql, "oracle", "select")


@pytest.mark.parametrize("sql", ["TRY_CAST('5\n' AS float)", "TRY_CAST('5\r' AS float)", "TRY_CAST('5\t' AS float)",
                                 "TRY_CAST('5\n' AS real)", "TRY_CAST('\tTRUE' AS bit)", "TRY_CAST('TRUE\t' AS bit)",
                                 "TRY_CAST('5\t' AS int)", "TRY_CAST('\t5' AS decimal(5, 2))"])
def test_white_space_that_no_number_text_has(sql):
    assert all(item(sql, target).startswith("CAST(NULL AS ") for target in TARGETS)


@pytest.mark.parametrize("sql, oracle, postgres", [
    ("TRY_CAST('\n5 ' AS float)", "TO_BINARY_DOUBLE('5')", "CAST('5' AS DOUBLE PRECISION)"),
    ("CAST(' TRUE ' AS bit)", "1", "TRUE"), ("CAST(' - 7 ' AS int)", "-7", "-7"),
    ("CAST('1d2' AS float)", "TO_BINARY_DOUBLE('1e2')", "CAST('1e2' AS DOUBLE PRECISION)"),
    ("CAST(' $1,234.56785 ' AS money)", "1234.5679", "1234.5679"), ("CAST('-0.00001' AS money)", "0.0000", "0.0000"),
    ("CAST('2.345' AS decimal(5, 2))", "CAST(2.35 AS NUMBER(5, 2))", "CAST(2.35 AS DECIMAL(5, 2))"),
    ("CAST('' AS int)", "0", "0"), ("TRY_CAST('300' AS tinyint)", "CAST(NULL AS NUMBER(3))",
                                     "CAST(NULL AS SMALLINT)")])
def test_constant_number_text(sql, oracle, postgres):
    assert (item(sql, "oracle"), item(sql, "postgres")) == (oracle, postgres)


@pytest.mark.parametrize("dtype", ["int", "decimal(5, 2)", "float", "money", "bit"])
@pytest.mark.parametrize("target", TARGETS)
def test_digits_that_are_not_ascii(dtype, target):
    for text in ("\u0665", " \uff15 ", "\u7b2c\uff15"):
        assert item("TRY_CAST(N'%s' AS %s)" % (text, dtype), target).startswith("CAST(NULL AS ")


@pytest.mark.parametrize("sql, postgres", [
    ("CAST('20000' AS smallint) + CAST('20000' AS smallint)",
     "CAST(20000 AS SMALLINT) + CAST(20000 AS SMALLINT)"),
    ("CAST('3' AS bigint) * 2000000000", "CAST(3 AS BIGINT) * 2000000000"),
    ("CAST(32767 AS smallint) + '1'", "CAST(32767 AS SMALLINT) + CAST(1 AS SMALLINT)"),
    ("CAST('-5' AS int) + CAST('6' AS tinyint)", "-5 + 6")])
def test_type_of_a_folded_integer(sql, postgres):
    assert item(sql, "postgres") == postgres


@pytest.mark.parametrize("cast", ["CAST", "TRY_CAST"])
def test_type_of_a_smallint_text_column(cast):
    text = run("SELECT %s(s AS smallint) AS v FROM samples" % cast, "postgres", "dates")
    assert "THEN CAST(0 AS SMALLINT)" in text and " AS INT)" not in text


@pytest.mark.parametrize("sql, oracle, postgres", [
    ("CAST(NULL AS uniqueidentifier)", "CAST(NULL AS VARCHAR2(36))", "CAST(NULL AS UUID)"),
    ("CONVERT(uniqueidentifier, NULL, 0)", "CAST(NULL AS VARCHAR2(36))", "CAST(NULL AS UUID)"),
    ("TRY_CAST((NULL) AS uniqueidentifier)", "CAST(NULL AS VARCHAR2(36))", "CAST(NULL AS UUID)"),
    ("CAST(NULL AS varbinary(10))", "CAST(NULL AS RAW(10))", "CAST(NULL AS BYTEA)"),
    ("CONVERT(varbinary(max), NULL, 1)", "TO_BLOB(HEXTORAW(NULL))", "CAST(NULL AS BYTEA)"),
    ("TRY_CAST(NULL AS binary(4))", "CAST(NULL AS RAW(4))", "CAST(NULL AS BYTEA)"),
    ("CAST(NULL AS binary)", "CAST(NULL AS RAW(30))", "CAST(NULL AS BYTEA)"),
    ("CAST(NULL AS varbinary(4000))", "TO_BLOB(HEXTORAW(NULL))", "CAST(NULL AS BYTEA)"),
    ("CAST(NULL AS rowversion)", "CAST(NULL AS RAW(8))", "CAST(NULL AS BYTEA)"),
    ("TRY_CAST(NULL AS decimal(5, 2))", "CAST(NULL AS NUMBER(5, 2))", "CAST(NULL AS DECIMAL(5, 2))"),
    ("TRY_CONVERT(decimal, NULL)", "CAST(NULL AS NUMBER(18, 0))", "CAST(NULL AS DECIMAL(18, 0))"),
    ("TRY_CAST((NULL) AS bit)", "CAST(NULL AS NUMBER(1))", "CAST(NULL AS BOOLEAN)"),
    ("CONVERT(bit, NULL, 0)", "CAST(NULL AS NUMBER(1))", "CAST(NULL AS BOOLEAN)"),
    ("CONVERT(int, NULL, 1)", "CAST(NULL AS NUMBER(10))", "CAST(NULL AS INT)"),
    ("TRY_CONVERT(money, NULL, 1)", "CAST(NULL AS NUMBER(19, 4))", "CAST(NULL AS DECIMAL(19, 4))"),
    ("TRY_CAST('abc' AS real)", "CAST(NULL AS BINARY_FLOAT)", "CAST(NULL AS REAL)")])
def test_null_of_each_type(sql, oracle, postgres):
    assert (item(sql, "oracle"), item(sql, "postgres")) == (oracle, postgres)


def test_null_of_a_type_without_a_target_type():
    for sql in ("CAST(NULL AS image)", "CAST(NULL AS sql_variant)"):
        assert all(refusal("SELECT %s AS v" % sql, target).line == 1 for target in TARGETS)
    assert "Oracle has no type for it" in refusal("SELECT CAST(NULL AS xml) AS v", "oracle").message
    assert item("CAST(NULL AS xml)", "postgres") == "CAST(NULL AS XML)"


@pytest.mark.parametrize("sql", ["SELECT REPLACE(CAST('a' AS nvarchar(max)) + N'b', NULL, 'x') AS v",
                                 "SELECT REPLACE(CAST('a' AS nvarchar(max)), NULL, 'x') AS v"])
def test_null_of_nvarchar_max(sql):
    assert run(sql, "oracle") == 'SELECT TO_NCLOB(NULL) AS "v" FROM DUAL'
    variable = "DECLARE @n nvarchar(max); SELECT N'a' + @n AS v"
    assert run(variable, "oracle") == 'SELECT CAST(NULL AS VARCHAR2(4000 CHAR)) AS "v" FROM DUAL'


@pytest.mark.parametrize("value, dtype, null", [
    ("CAST(name AS %s) + NULL", "nvarchar", "TO_NCLOB(NULL)"), ("REPLICATE(CAST(name AS %s), -1)", "nvarchar",
                                                                "TO_NCLOB(NULL)"),
    ("STUFF(CAST(name AS %s), 0, 1, 'x')", "nvarchar", "TO_NCLOB(NULL)"),
    ("REPLACE(CAST(name AS %s), NULL, 'x')", "varchar", "TO_CLOB(NULL)"),
    ("REPLICATE(CAST(name AS %s), -1)", "varchar", "TO_CLOB(NULL)")])
def test_the_null_of_a_function_of_a_max_text(value, dtype, null):
    text = run("SELECT %s AS v FROM customers" % (value % (dtype + "(max)")), "oracle", "select")
    assert text == 'SELECT %s AS "v" FROM CUSTOMERS' % null


def test_a_text_beside_the_null_of_a_max_text_is_a_clob():
    text = run("SELECT ISNULL(REPLICATE(CAST('a' AS varchar(max)), -1), 'none') AS v", "oracle")
    assert text == """SELECT COALESCE(TO_CLOB(NULL), TO_CLOB('none')) AS "v" FROM DUAL"""


def test_a_binary_null_beside_a_binary_literal():
    text = run("SELECT CAST(NULL AS varbinary(4)) AS v UNION ALL SELECT 0x01", "oracle")
    assert text == """SELECT CAST(NULL AS RAW(4)) AS "v" FROM DUAL UNION ALL SELECT HEXTORAW('01') FROM DUAL"""


@pytest.mark.parametrize("dtype, pattern", [
    ("int", r"'^ *[+-]? *[0-9]* *\z'"), ("bit", r"'^ *[+-]? *[0-9]* *\z'"),
    ("decimal(9, 2)", r"'^ *[+-]? *([0-9]+\.?[0-9]*|\.[0-9]+) *\z'"),
    ("float", r"([0-9]+\.?[0-9]*|\.[0-9]+)([eEdD][+-]?[0-9]+)? *\z'"), ("real", r"REGEXP_LIKE(S, '^ *\z') THEN 0")])
@pytest.mark.parametrize("cast", ["CAST", "TRY_CAST"])
def test_a_number_text_with_a_line_feed_at_its_end_is_no_number(cast, dtype, pattern):
    sql = "SELECT %s(s AS %s) AS v FROM samples" % (cast, dtype)
    text = run(sql, "oracle", "dates")
    assert pattern in text and " *$'" not in text
    assert "\\z" not in run(sql, "postgres", "dates")


def test_a_money_text_can_end_with_white_space():
    assert "\\3000' ) || ']*$'" in run("SELECT TRY_CAST(s AS money) AS v FROM samples", "oracle", "dates")


@pytest.mark.parametrize("dtype", ["int", "bit", "float", "money", "decimal(5, 2)"])
@pytest.mark.parametrize("value, blank", [
    ("CASE id WHEN 1 THEN '5' ELSE '' END", "ELSE ' ' END"), ("IIF(id = 1, '5', '')", "ELSE ' ' END"),
    ("ISNULL(s, '')", "COALESCE(S, ' ')"), ("CASE WHEN id = 1 THEN ISNULL(s, N'') ELSE s END", "COALESCE(S, ' ')")])
def test_a_blank_result_that_converts_to_a_number(value, blank, dtype):
    text = run("SELECT CAST(%s AS %s) AS v FROM samples" % (value, dtype), "oracle", "dates")
    assert blank in text and ", '')" not in text.replace("']+', '')", "").replace("[^0-9.-]', '')", "").replace(
        "' ', '')", "") and "ELSE ''" not in text


@pytest.mark.parametrize("sql", [
    "SELECT CAST(remarks AS int) AS v FROM orders", "SELECT CAST(remarks AS tinyint) AS v FROM orders",
    "SELECT CAST(remarks AS decimal(10, 2)) AS v FROM orders", "SELECT CAST(remarks AS money) AS v FROM orders",
    "SELECT CAST(remarks AS float) AS v FROM orders", "SELECT CAST(remarks AS real) AS v FROM orders",
    "SELECT TRY_CAST(remarks AS bigint) AS v FROM orders", "SELECT order_id FROM orders WHERE remarks = 5",
    "SELECT remarks + 1 AS v FROM orders", "SELECT SUM(CAST(remarks AS int)) AS v FROM orders",
    "SELECT CASE WHEN order_id = 1 THEN TRY_CAST(remarks AS date) ELSE order_date END AS v FROM orders",
    "SELECT CASE WHEN order_id = 1 THEN UNICODE(remarks) ELSE 0 END AS v FROM orders"])
def test_a_number_of_a_clob_stands_beside_numbers(sql):
    assert "TO_CLOB(" not in run(sql, "oracle", "select")


@pytest.mark.parametrize("value", ["remarks", "CAST(remarks AS int)"])
def test_a_written_number_of_a_clob_stands_beside_numbers(value):
    assert "TO_CLOB(" not in run("UPDATE orders SET customer_id = %s" % value, "oracle", "select", "write")


def test_a_text_beside_a_clob_is_a_clob():
    text = run("SELECT COALESCE(remarks, '5') AS v FROM orders", "oracle", "select")
    assert "COALESCE(REMARKS, TO_CLOB('5'))" in text
    text = run("DECLARE @a int; SELECT COALESCE(@a, CAST('5' AS varchar(max))) AS v", "oracle")
    assert "TO_CLOB(0)" not in text and "TO_CLOB(CAST(" not in text


ORACLE_TYPES = {"bit": "NUMBER(1)", "tinyint": "NUMBER(3)", "smallint": "NUMBER(5)", "int": "NUMBER(10)",
                "bigint": "NUMBER(19)", "decimal": "NUMBER(18, 0)", "decimal(5)": "NUMBER(5, 0)",
                "decimal(9, 2)": "NUMBER(9, 2)", "money": "NUMBER(19, 4)", "smallmoney": "NUMBER(10, 4)",
                "float": "BINARY_DOUBLE", "real": "BINARY_FLOAT", "float(24)": "BINARY_FLOAT",
                "char(5)": "CHAR(5 CHAR)", "varchar(5)": "VARCHAR2(5 CHAR)", "varchar(max)": "CLOB",
                "nvarchar(max)": "NCLOB", "uniqueidentifier": "VARCHAR2(36)", "varbinary(8)": "RAW(8)",
                "varbinary(max)": "BLOB"}
POSTGRES_TYPES = {"bit": "BOOLEAN", "tinyint": "SMALLINT", "smallint": "SMALLINT", "int": "INT", "bigint": "BIGINT",
                  "decimal": "DECIMAL(18, 0)", "decimal(5)": "DECIMAL(5, 0)", "decimal(9, 2)": "DECIMAL(9, 2)",
                  "money": "DECIMAL(19, 4)", "smallmoney": "DECIMAL(10, 4)", "float": "DOUBLE PRECISION",
                  "real": "REAL", "float(24)": "REAL", "char(5)": "CHAR(5)", "varchar(5)": "VARCHAR(5)",
                  "varchar(max)": "TEXT", "nvarchar(max)": "TEXT", "uniqueidentifier": "UUID",
                  "varbinary(8)": "BYTEA", "varbinary(max)": "BYTEA"}


@pytest.mark.parametrize("target, types", [("oracle", ORACLE_TYPES), ("postgres", POSTGRES_TYPES)])
def test_target_type(target, types):
    dialect = tsql_dialects.target_dialect(target)
    found = {name: tsql_nodes.target_type(name, context(target)).sql(dialect) for name in types}
    assert found == types


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("sql", ["CONVERT(bit, 1, line_no)", "CONVERT(int, '5', line_no)",
                                 "CONVERT(varchar(20), 5, line_no)"])
def test_style_that_can_be_null(sql, target):
    found = refusal("SELECT %s AS v FROM order_lines" % sql, target, "select")
    assert "NULL for a NULL style" in found.message and found.line == 1


@pytest.mark.parametrize("sql, oracle, postgres", [
    ("CONVERT(int, '5', NULL)", "CAST(NULL AS NUMBER(10))", "CAST(NULL AS INT)"),
    ("CONVERT(bit, 1, NULL)", "CAST(NULL AS NUMBER(1))", "CAST(NULL AS BOOLEAN)"),
    ("CONVERT(varchar(20), N'a', NULL)", "CAST(NULL AS VARCHAR2(20 CHAR))", "CAST(NULL AS VARCHAR(20))"),
    ("CONVERT(varchar(20), 5, NULL)", "CAST(NULL AS VARCHAR2(20 CHAR))", "CAST(NULL AS VARCHAR(20))"),
    ("CONVERT(varchar(20), CAST('2024-01-31' AS date), NULL)", "CAST(NULL AS VARCHAR2(20 CHAR))",
     "CAST(NULL AS VARCHAR(20))")])
def test_null_style(sql, oracle, postgres):
    assert (item(sql, "oracle"), item(sql, "postgres")) == (oracle, postgres)


@pytest.mark.parametrize("sql, oracle, postgres", [
    ("CONVERT(nvarchar(2), N'\U0001F600x', NULL)", "CAST(NULL AS VARCHAR2(2 CHAR))", "CAST(NULL AS VARCHAR(2))"),
    ("TRY_CONVERT(nchar(4), N'\U0001F600x', NULL)", "CAST(NULL AS CHAR(4 CHAR))", "CAST(NULL AS CHAR(4))"),
    ("CONVERT(nvarchar(2), N'\U0001F600x', 0)", "'\U0001F600'", "'\U0001F600'"),
    ("CONVERT(nvarchar(2), N'\U0001F600x')", "'\U0001F600'", "'\U0001F600'")])
def test_null_style_of_a_text_past_the_basic_plane(sql, oracle, postgres):
    assert (item(sql, "oracle"), item(sql, "postgres")) == (oracle, postgres)


@pytest.mark.parametrize("target", TARGETS)
def test_style_of_a_text_past_the_basic_plane_that_can_be_null(target):
    sql = "SELECT CONVERT(nvarchar(2), N'\U0001F600x', line_no) AS v FROM order_lines"
    assert "NULL for a NULL style" in refusal(sql, target, "select").message
    assert "CAST(NULL AS" in run("DECLARE @s int; SELECT CONVERT(nvarchar(2), N'\U0001F600x', @s) AS v", target)


def test_style_that_is_a_constant():
    assert item("CONVERT(int, '5', 1 + 1)", "postgres") == "5" and item("CONVERT(bit, 1, -1)", "oracle") == "1"
    assert run("DECLARE @s int = 1; SELECT CONVERT(int, '5', @s) AS v", "postgres") == "SELECT 5 AS v"


@pytest.mark.parametrize("sql, oracle, postgres", [
    ("CAST(CONVERT(varchar(5), '42') AS int)", "42", "42"),
    ("CAST(TRY_CONVERT(varchar(2), '1234') AS float)", "TO_BINARY_DOUBLE('12')", "CAST('12' AS DOUBLE PRECISION)"),
    ("CAST(CONVERT(varchar(5), ' ') AS money)", "0.0000", "0.0000"),
    ("CAST(CAST('0000000000000000000000000000012345' AS varchar) AS int)", "1", "1")])
def test_constant_text_in_a_convert(sql, oracle, postgres):
    assert (item(sql, "oracle"), item(sql, "postgres")) == (oracle, postgres)


def test_constant_text_in_a_convert_that_does_not_convert():
    sql = "SELECT CAST(CONVERT(varchar(5), 'x42') AS float) AS v"
    assert all("Msg 8114" in refusal(sql, target).message for target in TARGETS)


@pytest.mark.parametrize("sql, oracle", [
    ("TRY_CAST(CAST('42' AS varchar(5)) AS int)", "42"),
    ("TRY_CAST(CAST('1234567' AS varchar(3)) AS int)", "123"),
    ("TRY_CAST(CAST('4x' AS varchar(5)) AS int)", "CAST(NULL AS NUMBER(10))"),
    ("TRY_CAST(CAST('4.25' AS varchar(5)) AS decimal(5, 2))", "CAST(4.25 AS NUMBER(5, 2))"),
    ("TRY_CAST(CAST('' AS varchar(5)) AS decimal(5, 2))", "CAST(NULL AS NUMBER(5, 2))")])
def test_try_cast_of_a_constant_varchar_cast(sql, oracle):
    assert item(sql, "oracle") == oracle


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("sql", ["CAST(RAND() * 100 AS int)", "CAST(FLOOR(RAND() * 6) + 1 AS tinyint)",
                                 "CONVERT(smallint, CEILING(RAND() * 10) - 20)", "CAST(-RAND() * 1E2 AS bigint)",
                                 "TRY_CAST(RAND() * 255 AS tinyint)", "CAST(CEILING(RAND() * 255) AS tinyint)",
                                 "CAST(1E15 + RAND() * 100 - 1E15 AS tinyint)", "CAST(RAND() * 9E15 AS bigint)"])
def test_random_value_in_the_range(sql, target):
    text = item(sql, target)
    assert text.startswith("CAST(TRUNC(") and text.count("RANDOM") == 1 and "CASE" not in text


@pytest.mark.parametrize("sql", ["CAST(RAND() * 256 AS tinyint)", "CAST(-RAND() AS tinyint)",
                                 "CAST(RAND() * 1000 AS decimal(9, 2))"])
def test_random_value_outside_the_range(sql):
    assert all("random" in refusal("SELECT %s AS v" % sql, target).message for target in TARGETS)
    assert "random" in refusal("SELECT CAST(RAND() * 1E10 AS int) AS v", "oracle").message


WIDE = "CAST(9223372036854775807 AS NUMERIC)"


@pytest.mark.parametrize("sql, postgres", [
    ("9223372036854775807 + 1", WIDE + " + 1"),
    ("CASE WHEN 1 = 1 THEN 9223372036854775807 END + 1", "CASE WHEN 1 = 1 THEN %s END + 1" % WIDE),
    ("IIF(1 = 1, 0, 9223372036854775807) + 1", "CASE WHEN 1 = 1 THEN 0 ELSE %s END + 1" % WIDE),
    ("ISNULL(9223372036854775807, 1) + 1", "COALESCE(%s, 1) + 1" % WIDE),
    ("NULLIF(9223372036854775807, 1) + 1", "NULLIF(%s, 1) + 1" % WIDE),
    ("(SELECT 9223372036854775807) + 1", "( SELECT %s ) + 1" % WIDE),
    ("9223372036854775807", "9223372036854775807"),
    ("ISNULL(9223372036854775807, 1)", "COALESCE(9223372036854775807, 1)")])
def test_wide_integer_literal(sql, postgres):
    assert item(sql, "postgres") == postgres


@pytest.mark.parametrize("sql, wide", [
    ("SELECT q.x * 3 AS v FROM (SELECT 9223372036854775807 AS x) q", True),
    ("SELECT x * 3 AS v FROM (VALUES (1), (9223372036854775807)) q(x)", True),
    ("WITH c(k) AS (SELECT 9223372036854775807), d AS (SELECT z.k FROM c z) SELECT e.k * 2 AS v FROM d e", True),
    ("SELECT q.x + 1 AS v FROM orders o CROSS APPLY (SELECT 9223372036854775807 AS x) q", True),
    ("WITH r AS (SELECT 9223372036854775807 AS n UNION ALL SELECT n + 1 FROM r WHERE n < 5) SELECT n FROM r", True),
    ("SELECT q.x AS v, q.y + 1 AS w FROM (SELECT 9223372036854775807 AS x, 1 AS y) q", False),
    ("SELECT SUM(q.x) AS v FROM (SELECT 9223372036854775807 AS x) q", False),
    ("SELECT 1 + 1 AS v FROM orders WHERE order_id IN (SELECT 9223372036854775807)", False),
    ("SELECT ISNULL(big_qty, 9223372036854775807) + 1 AS v FROM order_lines", False)])
def test_wide_integer_literal_behind_a_table(sql, wide):
    assert (WIDE in run(sql, "postgres", "select")) == wide


def test_result_values_and_choose():
    def parsed(sql):
        return sqlglot.parse_one("SELECT " + sql, read=tsql_dialects.TsqlX).expressions[0]

    def values(sql):
        return [value if value is None else value.sql() for value in tsql_nodes.result_values(parsed(sql))]
    assert values("CASE WHEN a = 1 THEN 2 WHEN a = 2 THEN 3 END") == ["2", "3", None]
    assert values("IIF(a = 1, 2, 3)") == values("COALESCE(2, 3)") == values("GREATEST(2, 3)") == ["2", "3"]
    assert values("a + 1") == []
    assert tsql_nodes.is_choose(parsed("CHOOSE(1, 2)")) and not tsql_nodes.is_choose(parsed("CHOOSE(1)"))
    assert not tsql_nodes.is_choose(parsed("a"))


@pytest.mark.parametrize("target", TARGETS)
def test_binary_parts(target):
    oracle = target == "oracle"
    sign, mantissa, power = tsql_numbers.binary_parts(exp.column("x"), oracle)
    dialect = tsql_dialects.target_dialect(target)
    assert mantissa() is not mantissa()
    form = "POWER(2, CAST(%d - FLOOR(LOG(2, ABS(x))) AS NUMBER))" if oracle else \
        "POWER(CAST(2 AS DECIMAL), CAST(%d - FLOOR(CAST(LN(ABS(x)) AS DOUBLE PRECISION) / LN(2)) AS INT))"
    assert power().sql(dialect) == form % 53 and power(1).sql(dialect) == form % 54
    assert sign().sql(dialect) == ("CAST(SIGN(x) AS NUMBER)" if oracle else "CAST(SIGN(x) AS DECIMAL)")


@pytest.mark.parametrize("text, kind, value", [(" 5 ", T.INT, 5), ("", T.INT, 0), ("5\t", T.INT, None),
                                               ("40000", T.SMALLINT, None), ("40000", T.INT, 40000)])
def test_int_text_value(text, kind, value):
    assert tsql_numbers.int_text_value(text, kind) == value


def test_money_and_float_text_values():
    assert tsql_numbers._money_text_value("$1,000.00005", T.MONEY) == Decimal("1000.0001")
    assert tsql_numbers._money_text_value("214748.3648", T.SMALLMONEY) is None
    assert tsql_numbers._float_text_value("1e39", True) == ("null", None)
    assert tsql_numbers._float_text_value("1e-310", False) == ("zero", None)
    assert tsql_casts.TEXT_NUMBERS == ("tinyint", "smallint", "int", "bigint", "decimal", "money", "smallmoney", "real",
                                       "float")


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("sql", [
    "TRY_CONVERT(xml, 4, NULL)", "CONVERT(uniqueidentifier, 4, NULL)", "CONVERT(money, NEWID(), NULL)",
    "CONVERT(int, CAST('2020-01-01' AS date), NULL)", "CONVERT(bit, CAST('2020-01-01' AS date), NULL)",
    "TRY_CAST(CAST(NULL AS int) AS uniqueidentifier)", "CAST(CAST(NULL AS decimal(5, 2)) AS uniqueidentifier)",
    "CAST(CAST(NULL AS money) AS uniqueidentifier)", "CAST(CAST(NULL AS date) AS int)"])
def test_a_null_of_a_type_pair_that_sql_server_rejects(sql, target):
    assert "Msg 529" in refusal("SELECT %s AS v" % sql, target).message


@pytest.mark.parametrize("sql, oracle, postgres", [
    ("CAST(CAST(NULL AS varchar(40)) AS uniqueidentifier)", "CAST(NULL AS VARCHAR2(36))", "CAST(NULL AS UUID)"),
    ("CONVERT(uniqueidentifier, 'x', NULL)", "CAST(NULL AS VARCHAR2(36))", "CAST(NULL AS UUID)"),
    ("CAST(CAST(NULL AS int) AS decimal(5, 2))", "CAST(CAST(NULL AS NUMBER(10)) AS NUMBER(5, 2))",
     "CAST(CAST(NULL AS INT) AS DECIMAL(5, 2))")])
def test_a_null_of_a_type_pair_that_sql_server_converts(sql, oracle, postgres):
    assert (item(sql, "oracle"), item(sql, "postgres")) == (oracle, postgres)


def test_an_exact_step_beside_a_random_value_keeps_its_digits():
    text = "SELECT %%s(%s * %%d + RAND() * 0.5 AS tinyint) AS v" % "(9007199254740993 - 9007199254740992)"
    for target in TARGETS:
        assert "random" in refusal(text % ("TRY_CAST", 256), target).message
        assert "random" in refusal(text % ("CAST", 256), target).message
        assert "TRUNC(" in run(text % ("CAST", 254), target)


def test_a_float_calculation_past_the_exact_integers_keeps_its_range_check():
    text = item("TRY_CAST(1E16 + 255 - 1E16 AS tinyint)", "postgres")
    assert text.startswith("CASE WHEN TRUNC(") and "< 256 THEN CAST(TRUNC(" in text
    for target in TARGETS:
        assert "random" in refusal("SELECT CAST(1E17 + RAND()*255 - 1E17 AS tinyint) AS v", target).message


@pytest.mark.parametrize("sql", ["NCHAR(CAST('0' AS smallint))", "CHAR(CAST('0' AS smallint))"])
def test_the_nul_character_of_a_constant_text_is_refused_on_postgres(sql):
    assert "NUL character" in refusal("SELECT %s AS v" % sql, "postgres").message


@pytest.mark.parametrize("sql", [
    "STR(12.5, CAST('6' AS smallint), 1)", "CONVERT(varchar(10), CAST('2020-01-01' AS date), CAST('112' AS smallint))",
    "SUBSTRING('abc', CAST('2' AS smallint), CAST('1' AS smallint))", "NCHAR(CAST('65' AS smallint))",
    "STUFF('abc', CAST('1' AS smallint), CAST('1' AS smallint), 'x')", "LEFT('abc', CAST('2' AS smallint))"])
def test_a_number_from_a_constant_text_is_a_constant_argument(sql):
    assert item(sql, "postgres") == item(sql.replace("smallint", "int"), "postgres")


@pytest.mark.parametrize("sql", ["4 * CONVERT(varchar(2), ' ', NULL)", "4 - CONVERT(varchar(2), '', NULL)",
                                 "4.5 * CONVERT(varchar(2), ' ', NULL)"])
def test_a_blank_text_with_a_null_style_is_a_null_number(sql):
    for target in TARGETS:
        assert item(sql, target) == item(re.sub(r"' ?'", "'7'", sql), target)
    assert item("4 * CONVERT(varchar(2), ' ', 1)", "postgres") == "4 * 0"
