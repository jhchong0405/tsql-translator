"""Values written into columns, values given to functions, and the forms that SQL Server rejects before it runs."""

import json
import re
from pathlib import Path

import pytest

from tsql_translator import tsql, tsql_checks, tsql_schema

FIXTURE = json.loads((Path(__file__).resolve().parent / "tsql_corpus" / "schema_fixture.json").read_text(
    encoding="utf-8"))["catalogues"]
TARGETS = ("oracle", "postgres")


def translate(text, target, mode="read", category="dml", document=None, **options):
    schema = tsql_schema.build(document or FIXTURE[category][target])
    return tsql.translate(text, tsql.Context(target=target, mode=mode, schema=schema,
                                             options=tsql.Options(**options)))


def sql(text, target, mode="read", category="dml", document=None):
    result = translate(text, target, mode, category, document)
    assert result.ok, result.refusal
    return " ".join(result.sql.split())


def refusal(text, target, mode="read", category="dml", document=None):
    result = translate(text, target, mode, category, document)
    assert not result.ok, result.sql
    return result.refusal


STATEMENTS = ("INSERT INTO orders (order_id) VALUES (1)",
              "INSERT INTO orders (order_id) SELECT customer_id FROM customers",
              "UPDATE orders SET status = 'x'", "DELETE FROM orders",
              "MERGE INTO orders AS t USING customers AS s ON t.order_id = s.customer_id WHEN MATCHED THEN DELETE",
              "CREATE TABLE zz (a int)", "DROP TABLE orders")


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("statement", STATEMENTS, ids=lambda s: s.split(" FROM")[0][:24])
@pytest.mark.parametrize("mode, last", [("read", "SELECT 1 AS a"), ("write", "DELETE FROM orders WHERE order_id = 5")])
def test_a_cte_holds_a_query_only(statement, mode, last, target):
    first = refusal("WITH x AS (%s) %s" % (statement, last), target, mode, "select")
    assert first.id == "R25" and "common table expression x" in first.message and (first.line, first.col) == (1, 6)
    values = refusal("WITH x (a) AS (VALUES (1)) SELECT a FROM x", target, category="select")
    assert values.message == first.message
    second = refusal("WITH x AS (SELECT 1 AS a),\n y AS (%s) %s" % (statement, last), target, mode, "select")
    assert "common table expression y" in second.message and (second.line, second.col) == (2, 2)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("body", ["SELECT 1 AS a", "(SELECT 1 AS a) UNION ALL (SELECT 2)", "((SELECT 1 AS a))",
                                  "WITH y AS (SELECT 1 AS a) SELECT a FROM y", "SELECT a FROM (VALUES (1)) AS v(a)",
                                  "SELECT * FROM (VALUES (1)) AS v(a)"])
def test_a_cte_of_a_query_translates(body, target):
    assert translate("WITH x AS (%s) SELECT a FROM x" % body, target, category="select").ok


MOVING = "ROWS BETWEEN 1 PRECEDING AND CURRENT ROW"
NAMED_FRAMES = [
    "SELECT SUM(rating) OVER w AS v FROM products WINDOW w AS (ORDER BY product_id %s)",
    "SELECT SUM(rating) OVER (w) AS v FROM products WINDOW w AS (ORDER BY product_id %s)",
    "SELECT AVG(rating) OVER W2 AS v FROM products WINDOW w AS (ORDER BY product_id), w2 AS (w %s)",
    "SELECT STDEV(rating) OVER w2 AS v FROM products WINDOW w AS (ORDER BY product_id %s), w2 AS (w)",
    "SELECT product_id FROM products WINDOW w AS (ORDER BY product_id %s) ORDER BY SUM(rating) OVER w"]


@pytest.mark.parametrize("text", NAMED_FRAMES)
def test_a_float_frame_of_a_named_window_is_refused_as_the_inline_frame(text):
    assert "does not start at UNBOUNDED PRECEDING" in refusal(text % MOVING, "oracle", category="query").message
    last = "ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING"
    for target in TARGETS:
        assert "in a window frame" in refusal(text % last, target, category="query").message
        assert translate(text % "ROWS UNBOUNDED PRECEDING", target, category="query").ok
    assert translate(text % MOVING, "postgres", category="query").ok


def test_a_window_name_can_stand_before_the_window_that_it_uses():
    text = "SELECT SUM(rating) OVER w2 AS v FROM products WINDOW w2 AS (w), w AS (ORDER BY product_id %s)" % MOVING
    assert "does not start at UNBOUNDED PRECEDING" in refusal(text, "oracle", category="query").message


@pytest.mark.parametrize("target", TARGETS)
def test_a_window_name_is_read_in_its_own_query(target):
    text = ("SELECT (SELECT SUM(rating) OVER w FROM products WINDOW w AS (ORDER BY product_id)) AS v FROM products "
            "WINDOW w AS (ORDER BY product_id %s)" % MOVING)
    assert translate(text, target, category="query").ok
    exact = "SELECT SUM(qty) OVER w AS v FROM order_lines WINDOW w AS (ORDER BY line_no %s)" % MOVING
    assert translate(exact, target, category="query").ok


SUM_OVER = "SELECT SUM(qty) OVER (%s) AS v FROM order_lines"
FRAMES_REFUSED = [
    (SUM_OVER % "ORDER BY line_no RANGE BETWEEN 1 PRECEDING AND CURRENT ROW", "RANGE with the offset 1"),
    (SUM_OVER % "ORDER BY line_no ROWS BETWEEN 1 + 1 PRECEDING AND CURRENT ROW", "offset 1 + 1"),
    (SUM_OVER % "ORDER BY line_no ROWS BETWEEN qty PRECEDING AND CURRENT ROW", "offset qty"),
    (SUM_OVER % "ORDER BY line_no ROWS -1 PRECEDING", "offset -1"),
    (SUM_OVER % "ORDER BY line_no ROWS BETWEEN 1E0 PRECEDING AND CURRENT ROW", "Msg 102"),
    ("DECLARE @n int = 2; " + SUM_OVER % "ORDER BY line_no ROWS @n PRECEDING", "the value of a variable"),
    ("SELECT ROW_NUMBER() OVER (ORDER BY line_no ROWS UNBOUNDED PRECEDING) AS v FROM order_lines", "of ROW_NUMBER"),
    ("SELECT LAG(qty) IGNORE NULLS OVER (ORDER BY line_no ROWS UNBOUNDED PRECEDING) AS v FROM order_lines", "of LAG"),
    ("SELECT NTILE(2) OVER w AS v FROM order_lines WINDOW w AS (ORDER BY line_no ROWS UNBOUNDED PRECEDING)",
     "of NTILE")]
FRAMES_WITHOUT_ORDER = [
    SUM_OVER % "ROWS BETWEEN 1 PRECEDING AND CURRENT ROW", SUM_OVER % "PARTITION BY order_id ROWS UNBOUNDED PRECEDING",
    "SELECT SUM(qty) OVER w2 AS v FROM order_lines WINDOW w AS (PARTITION BY order_id), w2 AS (w ROWS 1 PRECEDING)"]
FRAMES_KEPT = [
    SUM_OVER % "ORDER BY line_no ROWS BETWEEN 0 PRECEDING AND 1 FOLLOWING",
    SUM_OVER % "ORDER BY line_no RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW",
    SUM_OVER % "ORDER BY line_no RANGE BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING",
    "SELECT FIRST_VALUE(qty) OVER (ORDER BY line_no ROWS UNBOUNDED PRECEDING) AS v FROM order_lines",
    "SELECT ROW_NUMBER() OVER (ORDER BY line_no) AS v FROM order_lines",
    "SELECT SUM(qty) OVER (w ROWS 1 PRECEDING) AS v FROM order_lines WINDOW w AS (ORDER BY line_no)"]


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text, words", FRAMES_REFUSED)
def test_a_frame_that_sql_server_rejects_is_refused(text, words, target):
    found = refusal(text, target, category="query")
    assert found.id == "R25" and words in found.message and found.line == 1


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", FRAMES_WITHOUT_ORDER)
def test_a_frame_without_an_order_by_is_a_syntax_error(text, target):
    found = refusal(text, target, category="query")
    assert found.id == "R49" and "frame needs ORDER BY" in found.message and found.line == 1


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", FRAMES_KEPT)
def test_a_valid_frame_translates(text, target):
    assert translate(text, target, category="query").ok


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", [
    "SELECT order_id FROM orders WHERE NULL", "SELECT order_id FROM orders WHERE (NULL)",
    "SELECT order_id FROM orders WHERE order_id = 1 OR NOT (NULL)", "SELECT IIF(NULL, 1, 2) AS v",
    "SELECT CASE WHEN NULL THEN 1 ELSE 2 END AS v"])
def test_null_is_no_condition(text, target):
    assert "NULL as a condition" in refusal(text, target, category="query").message


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", [
    "SELECT order_id FROM orders WHERE status IS NOT NULL", "SELECT CASE NULL WHEN NULL THEN 1 ELSE 2 END AS v",
    "DECLARE @a int = NULL; SELECT order_id FROM orders WHERE order_id = @a"])
def test_a_null_operand_translates(text, target):
    assert translate(text, target, category="query").ok


NULL_ROWS_OF = "SELECT %s AS s FROM (VALUES (1, NULL), (2, NULL)) v(id, a)"


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", [
    NULL_ROWS_OF % "SUM(v.a)", NULL_ROWS_OF % "AVG(DISTINCT v.a)", NULL_ROWS_OF % "MAX(a) OVER ()",
    NULL_ROWS_OF % "COUNT(v.a)", "SELECT COUNT(a) AS s FROM (SELECT NULL AS a) t",
    "SELECT SUM(u.a) AS s FROM (SELECT NULL AS a UNION ALL SELECT NULL) u",
    "SELECT SUM(a) AS s FROM (SELECT NULL AS a) t", "SELECT SUM(a) AS s FROM (SELECT a FROM (VALUES (NULL)) v(a)) t",
    "SELECT SUM(u.a) AS s FROM (SELECT * FROM (SELECT NULL AS a) d) u",
    "SELECT MAX(u.a) AS s FROM (SELECT * FROM (SELECT NULL AS a) d UNION ALL SELECT * FROM (SELECT NULL AS b) e) u",
    "SELECT SUM(u.a) AS s FROM (SELECT t.*, NULL AS a FROM t_unknown t) u"])
def test_an_aggregate_of_a_column_of_untyped_nulls_is_refused(text, target):
    assert "raises Msg 8117" in refusal(text, target, category="query").message


@pytest.mark.parametrize("target", TARGETS)
def test_a_column_of_nulls_behind_many_unions_is_read_one_time(target, monkeypatch):
    reads, original = [], tsql_checks._binding_values
    monkeypatch.setattr(tsql_checks, "_binding_values", lambda *source: reads.append(source) or original(*source))
    layers = "".join(", c%d AS (SELECT a FROM c%d UNION ALL SELECT a FROM c%d)" % (n + 1, n, n) for n in range(8))
    refused = refusal("WITH c0 AS (SELECT NULL AS a)%s SELECT SUM(a) AS s FROM c8" % layers, target, category="query")
    assert "raises Msg 8117" in refused.message and len(reads) <= 2 * 8 + 1


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", [
    NULL_ROWS_OF % "COUNT(v.id)", "SELECT SUM(a) AS s FROM (VALUES (NULL), (3)) v(a)",
    "SELECT COUNT(a) AS s FROM (VALUES (NULL), (3)) v(a)", "SELECT COUNT(DISTINCT is_active) AS s FROM products",
    "DECLARE @a int; SELECT COUNT(@a) AS s, MAX(@a) AS m, COUNT(*) AS n FROM orders",
    "SELECT SUM(a) AS s FROM (SELECT CAST(NULL AS int) AS a) t",
    "SELECT SUM(u.a) AS s FROM (SELECT * FROM (SELECT NULL AS a) d UNION ALL SELECT 7) u",
    "SELECT MAX(u.a) AS s FROM (SELECT * FROM (SELECT NULL AS a) d UNION ALL SELECT * FROM (SELECT 1 AS b) e) u",
    "WITH t AS (SELECT 1 AS id, NULL AS p UNION ALL SELECT id + 1, id FROM t WHERE id < 4) SELECT SUM(p) AS s FROM t"])
def test_an_aggregate_of_a_column_with_a_type_translates(text, target):
    assert translate(text, target, category="query").ok


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("operation, name", [
    ("'5' * NULL", "multiply"), ("NULL * (status)", "multiply"), ("status - NULL", "subtract"),
    ("N'5' / NULL", "divide"), ("(NULL) % '5'", "modulo")])
def test_a_text_and_null_in_one_operator_are_refused(operation, name, target):
    found = refusal("SELECT %s AS v FROM orders" % operation, target, category="query")
    assert "in one %s operator raise Msg 402" % name in found.message


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("operation", ["status + NULL", "order_id * NULL", "'5' * CAST(NULL AS int)"])
def test_a_joined_or_typed_null_translates(operation, target):
    assert translate("SELECT %s AS v FROM orders" % operation, target, category="query").ok


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text, category, words", [
    ("SELECT STDEV(s) AS v FROM fs", "funcs", "STDEV of a varchar(40)"),
    ("SELECT VARP(s) AS v FROM fs", "funcs", "VARP of a varchar(40)"),
    ("SELECT SUM(s) AS v FROM fs", "funcs", "SUM of a varchar(40)"),
    ("SELECT AVG(DISTINCT s) AS v FROM fs", "funcs", "AVG of a varchar(40)"),
    ("SELECT SUM(s) OVER (ORDER BY id) AS v FROM fs", "funcs", "SUM of a varchar(40)"),
    ("DECLARE @t varchar(5) = '3'; SELECT SUM(@t) AS v", "funcs", "SUM of a varchar(5)"),
    ("SELECT SUM(due_date) AS v FROM orders", "query", "SUM of a date"),
    ("SELECT AVG(customer_guid) AS v FROM customers", "query", "AVG of a uniqueidentifier")])
def test_a_number_aggregate_of_another_type_is_refused(text, category, words, target):
    assert words in refusal(text, target, category=category).message


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", [
    "SELECT MAX(order_no) AS a, MIN(due_date) AS b, COUNT(status) AS c FROM orders",
    "SELECT SUM(CASE WHEN status = 'x' THEN 1 ELSE '0' END) AS v FROM orders",
    "SELECT SUM(total_amount) AS a, AVG(CAST('5' AS int)) AS b FROM orders"])
def test_other_aggregates_translate(text, target):
    assert translate(text, target, category="query").ok


USER_FUNCTIONS = ["VAR", "VARP", "STDEVP", "STDDEV", "ISDATE", "GETDATE", "STR", "CHOOSE", "NCHAR", "LOG10",
                  "QUOTENAME", "PATINDEX", "DATALENGTH", "DB_NAME", "TIMEFROMPARTS", "CHECKSUM", "CRYPT_GEN_RANDOM"]


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("name", USER_FUNCTIONS)
def test_a_user_function_with_the_name_of_a_built_in_one_is_not_that_function(name, target):
    for text, mode in (("SELECT dbo.%s(CAST('5' AS varchar(9)), 1.5) AS v", "read"),
                       ("SELECT sales.%s(id, s_vc) AS v, COUNT(id) AS n FROM w_matrix GROUP BY id, s_vc", "read"),
                       ("SELECT DATEADD(day, 1, dbo.%s(s_bit)) AS v FROM w_matrix", "read"),
                       ("UPDATE w_matrix SET t_int = dbo.%s(1)", "write")):
        found, other = translate(text % name, target, mode), translate(text % "fnOther", target, mode)
        assert found.ok == other.ok and found.warnings == other.warnings, found.refusal
        assert (found.sql or found.refusal.message) == (other.sql or other.refusal.message).replace("fnOther", name)


@pytest.mark.parametrize("target", TARGETS)
def test_an_aggregate_without_a_schema_name_takes_a_number(target):
    assert "VAR of a varchar(3)" in refusal("SELECT VAR('abc') AS v", target).message


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", [
    "SELECT '10' * '2' AS v", "SELECT N'10' - '2' AS v", "SELECT '10' / ('2') AS v", "SELECT '10' % '3' AS v",
    "DECLARE @a varchar(5) = '10', @b varchar(5) = '2'; SELECT @a - @b AS v", "SELECT s * s AS v FROM fs",
    "SELECT -s AS v FROM fs", "SELECT '10' * '2' * 3 AS v"])
def test_an_operator_without_a_number_operand_is_refused(text, target):
    assert re.search("of two texts|minus of a text", refusal(text, target, category="funcs").message)


def test_a_text_beside_a_number_converts():
    text = "SELECT '10' + '2' AS a, '10' * 2 AS b, 10 - '2' AS c"
    assert sql(text, "postgres", category="funcs") == "SELECT '10' || '2' AS a, 10 * 2 AS b, 10 - 2 AS c"
    assert "10 * 2 AS \"b\", 10 - 2 AS \"c\"" in sql(text, "oracle", category="funcs")


INSERT = "INSERT INTO w_matrix (id, %s) "
TYPED_NULL_ROWS = [
    ("t_vc40", "SELECT 9, s_mon FROM w_matrix UNION ALL SELECT 10, CAST(NULL AS decimal(10,2))",
     {"oracle": "TO_CHAR(CAST(S_MON AS NUMBER(19, 4)), 'FM999999999999990.0000')",
      "postgres": "CAST(CAST(CAST(s_mon AS DECIMAL(19, 4)) AS DECIMAL(19, 4)) AS TEXT)"}),
    ("t_vc40", "VALUES (9, 1.5), (10, CAST(NULL AS decimal(10,4)))",
     {"oracle": "TO_CHAR(CAST(1.5 AS NUMBER(10, 4)), 'FM999990.0000')",
      "postgres": "CAST(CAST(CAST(1.5 AS DECIMAL(10, 4)) AS DECIMAL(10, 4)) AS TEXT)"}),
    ("t_int", "SELECT 9, CAST(2.5 AS money) UNION ALL SELECT 10, CAST(NULL AS decimal(10,2))",
     {"oracle": "TRUNC(CAST(CAST(2.5 AS NUMBER(19, 4)) AS NUMBER(19, 4)))",
      "postgres": "CAST(TRUNC(CAST(CAST(2.5 AS DECIMAL(19, 4)) AS DECIMAL(19, 4))) AS INT)"}),
    ("t_int", "VALUES (9, $2.5), (10, CAST(NULL AS decimal(10,2)))",
     {"oracle": "TRUNC(CAST(2.5 AS NUMBER(19, 4)))",
      "postgres": "CAST(TRUNC(CAST(2.5 AS DECIMAL(19, 4))) AS INT)"}),
    ("t_int", "SELECT 9, CAST(2.5 AS money) UNION SELECT 10, CAST(NULL AS decimal(10,2))",
     {"oracle": "TRUNC(wb_.w2_)", "postgres": "CAST(TRUNC(wb_.w2_) AS INT)"})]


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("column, source, expected", TYPED_NULL_ROWS)
def test_a_typed_null_takes_part_in_the_type_of_the_rows(column, source, expected, target):
    assert expected[target] in sql(INSERT % column + source, target, "write")


@pytest.mark.parametrize("target, cast", [("oracle", "CAST(NULL AS NUMBER(10))"), ("postgres", "CAST(NULL AS INT)")])
@pytest.mark.parametrize("source", ["VALUES (9, 7), (10, CAST(NULL AS varchar(5)))",
                                    "SELECT 9, 7 UNION ALL SELECT 10, CAST(NULL AS varchar(5))"])
def test_a_typed_null_beside_other_rows_has_the_column_type(source, target, cast):
    assert cast in sql(INSERT % "t_int" + source, target, "write")


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", [
    INSERT % "t_vc40" + "VALUES (9, CAST(NULL AS decimal(5,2)))",
    INSERT % "t_vc40" + "SELECT 9, CAST(NULL AS decimal(5,2))",
    "UPDATE w_matrix SET t_vc40 = CAST(NULL AS decimal(5,2)) WHERE id = 1",
    "MERGE INTO w_matrix AS t USING w_key AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET t_vc40 = "
    "CAST(NULL AS decimal(5,2)) WHEN NOT MATCHED THEN INSERT (id, t_vc40) VALUES (s.id, CAST(NULL AS decimal(5,2)));"])
def test_a_typed_null_alone_keeps_its_own_type(text, target):
    kept = {"oracle": "CAST(NULL AS NUMBER(5, 2))", "postgres": "CAST(NULL AS DECIMAL(5, 2))"}[target]
    found = sql(text, target, "write")
    assert found.count(kept) == text.count("CAST(NULL") and "VARCHAR" not in found.upper()


@pytest.mark.parametrize("target", TARGETS)
def test_an_untyped_null_takes_no_part_in_the_type_of_the_rows(target):
    text = INSERT % "t_int" + "SELECT 9, CAST(2.5 AS money) UNION ALL SELECT 10, NULL"
    assert "TRUNC" not in sql(text, target, "write")


@pytest.mark.parametrize("target, raises", [("oracle", "TO_NUMBER('x' || '%s')"),
                                            ("postgres", "CAST('x' || '%s' || SUBSTR(")])
@pytest.mark.parametrize("source, text", [
    ("VALUES (9, 'true'), (10, 1)", "true"),
    ("VALUES (9, 'false'), (10, CAST(1 AS int))", "false"),
    ("SELECT 9, 'true' UNION ALL SELECT 10, 1", "true"),
    ("SELECT 9, 'true' UNION SELECT 10, 1", "true")])
def test_true_beside_a_number_raises_into_a_bit_column(source, text, target, raises):
    assert raises % text in sql(INSERT % "t_bit" + source, target, "write")


@pytest.mark.parametrize("target", TARGETS)
def test_a_text_that_is_no_number_beside_a_decimal_is_refused_for_a_bit_column(target):
    assert "CAST('true' AS decimal(2,1))" in refusal(INSERT % "t_bit" + "VALUES (9, 'true'), (10, 1.5)", target,
                                                    "write").message


@pytest.mark.parametrize("target, one, zero", [("oracle", "1", "0"), ("postgres", "TRUE", "FALSE")])
@pytest.mark.parametrize("rows, bits", [
    (("'true'", "'0'"), (1, 0)), (("'true'", "CAST(1 AS bit)"), (1, 1)), (("'1'", "2", "''"), (1, 1, 0)),
    (("1", "2.5", "0"), (1, 1, 0))])
def test_the_other_rows_of_a_bit_column_convert_one_by_one(rows, bits, target, one, zero):
    text = INSERT % "t_bit" + "VALUES " + ", ".join("(%d, %s)" % (9 + i, v) for i, v in enumerate(rows))
    found = sql(text, target, "write")
    for index, bit in enumerate(bits):
        assert "%d, %s" % (9 + index, one if bit else zero) in found


@pytest.mark.parametrize("target", TARGETS)
def test_a_decimal_text_beside_a_decimal_is_its_bit(target):
    found = sql(INSERT % "t_bit" + "VALUES (9, '1.5'), (10, 2.5)", target, "write")
    assert "CAST(1.5 AS %s(2, 1)) <> 0" % {"oracle": "NUMBER", "postgres": "DECIMAL"}[target] in found


@pytest.mark.parametrize("target, number", [("oracle", "NUMBER"), ("postgres", "DECIMAL")])
@pytest.mark.parametrize("rows, value", [
    (("CAST(0 AS decimal(38,0))", "0.1", "'1.0'"), "0.1"), (("CAST(0 AS decimal(38,0))", "0.1"), "0.1"),
    (("CAST(0 AS decimal(38,0))", "0.1", "'1'"), "0.1"), (("1" + "0" * 37, "0.1"), "0.1"),
    (("CAST(0 AS decimal(38,0))", "CAST(0.1 AS decimal(5,1))"), "CAST(0.1 AS %s(5, 1))")])
def test_a_number_that_the_union_type_rounds_is_rounded_before_its_bit(rows, value, target, number):
    text = INSERT % "t_bit" + "VALUES " + ", ".join("(%d, %s)" % (9 + i, v) for i, v in enumerate(rows))
    value = value % number if "%" in value else value
    assert "CAST(%s AS %s(38, 0)) <> 0" % (value, number) in sql(text, target, "write")


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", [
    "INSERT INTO t_kv (n) VALUES (dbo.f(1))", "INSERT INTO t_kv (v) SELECT dbo.f(1) + 1",
    "UPDATE t_kv SET n = dbo.f(1)", "UPDATE t_kv SET n = dbo.f(1) * 1.5", "UPDATE t_kv SET v = dbo.f(1)",
    "MERGE INTO t_kv AS t USING w_key AS s ON t.n = s.id WHEN MATCHED THEN UPDATE SET n = dbo.f(s.id);",
    "MERGE INTO t_kv AS t USING w_key AS s ON t.n = s.id WHEN NOT MATCHED THEN INSERT (k, n) "
    "VALUES ('a', dbo.f(s.id));",
    "CREATE TABLE zz (id int DEFAULT dbo.f(1))"])
def test_a_written_value_of_an_unknown_type_is_refused(text, target):
    found = refusal(text, target, "write")
    assert found.id == "R25" and "is not known here" in found.message and "dbo.f(" in found.message


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", [
    "UPDATE t_kv SET n = NULL", "UPDATE t_kv SET n = DEFAULT", "INSERT INTO t_kv (k, n) SELECT 'a', NEXT VALUE FOR sq",
    "INSERT INTO t_kv (k) SELECT value FROM STRING_SPLIT('a,b', ',')", "UPDATE t_kv SET n = LEN(k) + 1",
    "CREATE TABLE zz (id varchar(20) DEFAULT SUSER_SNAME())"])
def test_a_written_value_of_a_known_type_translates(text, target):
    assert translate(text, target, "write").ok


def raw_guid_document():
    document = json.loads(json.dumps(FIXTURE["dml"]["oracle"]))
    for table in document["objects"]:
        for column in table["columns"]:
            if column["name"] == "T_UID":
                column["data_type"] = "RAW(16)"
    return document


RAW_GUID = raw_guid_document()
GUID = "'6F9619FF-8B86-D011-B42D-00C04FC964FF'"


@pytest.mark.parametrize("order", ["NEWID()", "(NEWID())", "((NEWID()))"])
def test_a_random_order_on_oracle(order):
    assert "DBMS_RANDOM.VALUE" in sql("SELECT id FROM w_matrix ORDER BY " + order, "oracle")


@pytest.mark.parametrize("text, count", [
    ("UPDATE w_matrix SET t_uid = NEWID()", 1), ("UPDATE w_matrix SET t_uid = (NEWID())", 1),
    (INSERT % "t_uid" + "VALUES (1, NEWID()), (2, ((NEWID())))", 2), (INSERT % "t_uid" + "SELECT 1, (NEWID())", 1),
    ("MERGE INTO w_matrix AS t USING w_key AS s ON t.id = s.id WHEN NOT MATCHED THEN INSERT (id, t_uid) "
     "VALUES (s.id, NEWID());", 1)])
def test_a_new_guid_into_a_raw_column(text, count):
    found = sql(text, "oracle", "write", document=RAW_GUID)
    assert found.count("SYS_GUID()") == count and "RAWTOHEX" not in found


def test_a_new_guid_into_a_text_column_or_a_function_keeps_the_text():
    for text in ("UPDATE w_matrix SET s_uid = (NEWID())", "UPDATE w_matrix SET s_vc = REPLACE(NEWID(), '-', '')"):
        assert "RAWTOHEX(SYS_GUID())" in sql(text, "oracle", "write", document=RAW_GUID)


@pytest.mark.parametrize("text", [
    "INSERT INTO w_matrix (id, t_uid) VALUES (1, %s)" % GUID,
    "INSERT INTO w_matrix (id, t_uid) SELECT id, s_uid FROM w_matrix",
    "INSERT INTO w_matrix (id, s_uid) SELECT id, t_uid FROM w_matrix", "UPDATE w_matrix SET t_uid = s_vc",
    "UPDATE w_matrix SET t_uid = CASE WHEN id = 1 THEN NEWID() END", "UPDATE w_matrix SET s_uid = t_uid",
    "UPDATE w_matrix SET t_vc40 = t_uid",
    "MERGE INTO w_matrix AS t USING w_matrix AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET s_uid = s.t_uid;",
    "MERGE INTO w_matrix AS t USING w_matrix AS s ON t.id = s.id WHEN NOT MATCHED THEN INSERT (id, t_uid) "
    "VALUES (s.id, s.s_uid);", "ALTER TABLE w_matrix ADD CONSTRAINT d1 DEFAULT %s FOR t_uid" % GUID])
def test_a_guid_between_raw_and_text_storage_is_not_written(text):
    assert "RAW(16)" in refusal(text, "oracle", "write", document=RAW_GUID).message


@pytest.mark.parametrize("text", [
    "SELECT CAST(t_uid AS varchar(36)) AS v FROM w_matrix", "SELECT CONCAT('a', t_uid) AS v FROM w_matrix",
    "SELECT LEN(t_uid) AS v FROM w_matrix", "SELECT id FROM w_matrix WHERE t_uid = %s" % GUID,
    "SELECT id FROM w_matrix WHERE t_uid IN (%s)" % GUID,
    "SELECT id FROM w_matrix WHERE t_uid IN (SELECT s_uid FROM w_matrix)",
    "SELECT a.id FROM w_matrix a JOIN w_matrix b ON a.t_uid = b.s_uid",
    "SELECT ISNULL(t_uid, NEWID()) AS v FROM w_matrix",
    "SELECT CASE WHEN id = 1 THEN t_uid ELSE s_uid END AS v FROM w_matrix",
    "SELECT t_uid FROM w_matrix UNION ALL SELECT s_uid FROM w_matrix",
    "WITH c AS (SELECT t_uid AS u FROM w_matrix) SELECT CAST(u AS varchar(36)) AS v FROM c",
    "SELECT x.t_uid FROM (SELECT * FROM w_matrix) x WHERE x.t_uid = %s" % GUID])
def test_a_guid_in_raw_storage_does_not_meet_text(text):
    assert "RAW(16)" in refusal(text, "oracle", document=RAW_GUID).message


@pytest.mark.parametrize("text", [
    "SELECT t_uid AS v FROM w_matrix WHERE t_uid IS NOT NULL", "SELECT COUNT(DISTINCT t_uid) AS n FROM w_matrix",
    "SELECT a.id FROM w_matrix a JOIN w_matrix b ON a.t_uid = b.t_uid",
    "SELECT id FROM w_matrix WHERE t_uid IN (SELECT t_uid FROM w_matrix)",
    "SELECT t_uid FROM w_matrix UNION ALL SELECT NULL", "SELECT COALESCE(t_uid, NULL) AS v FROM w_matrix",
    "SELECT LAG(t_uid) OVER (ORDER BY id) AS v FROM w_matrix"])
def test_a_guid_in_raw_storage_beside_raw_storage_translates(text):
    assert translate(text, "oracle", document=RAW_GUID).ok


RAW_STAR = "SELECT id FROM w_matrix WHERE t_uid IN (%s)"


@pytest.mark.parametrize("form", [
    "WITH c AS (SELECT %(raw)s FROM w_matrix) " + RAW_STAR % "SELECT * FROM c",
    RAW_STAR % "SELECT c.* FROM (SELECT %(raw)s FROM w_matrix) c",
    RAW_STAR % "SELECT * FROM (SELECT * FROM (SELECT %(raw)s FROM w_matrix) a) b",
    "WITH c (x) AS (SELECT * FROM (SELECT %(raw)s FROM w_matrix) a) " + RAW_STAR % "SELECT x FROM c",
    "SELECT id FROM w_matrix WHERE t_uid = (SELECT * FROM (SELECT TOP 1 %(raw)s FROM w_matrix ORDER BY id) c)",
    "SELECT t_uid FROM w_matrix UNION SELECT * FROM (SELECT %(raw)s FROM w_matrix) c",
    "SELECT t_uid FROM w_matrix EXCEPT SELECT * FROM (SELECT %(raw)s FROM w_matrix) c",
    "SELECT id, t_uid FROM w_matrix UNION ALL SELECT * FROM (SELECT id, %(raw)s FROM w_matrix) c",
    "SELECT id, t_uid FROM w_matrix UNION ALL SELECT c.* FROM (SELECT id, %(raw)s FROM w_matrix) c",
    "SELECT t_uid, id FROM w_matrix UNION ALL SELECT * FROM (SELECT %(raw)s, id FROM w_matrix) c"])
def test_a_star_shows_the_storage_of_its_columns(form):
    assert translate(form % {"raw": "t_uid"}, "oracle", document=RAW_GUID).ok
    assert "RAW(16)" in refusal(form % {"raw": "s_uid"}, "oracle", document=RAW_GUID).message


def test_the_storage_of_a_deep_output_is_read():
    for column, ok in (("t_uid", True), ("s_uid", False)):
        source = "(SELECT %s AS u FROM w_matrix) d0" % column
        for depth in range(1, 12):
            source = "(SELECT u FROM %s) d%d" % (source, depth)
        found = translate(RAW_STAR % ("SELECT u FROM " + source), "oracle", document=RAW_GUID)
        assert found.ok == ok and (ok or "RAW(16)" in found.refusal.message)


def test_the_writes_of_raw_guids_that_need_no_text():
    for text in ("UPDATE w_matrix SET t_uid = NULL", "INSERT INTO w_matrix (id, t_uid) SELECT id, t_uid FROM w_matrix",
                 "UPDATE w_matrix SET t_uid = CASE WHEN id = 1 THEN t_uid END"):
        assert translate(text, "oracle", "write", document=RAW_GUID).ok
    text = "ALTER TABLE w_matrix ADD CONSTRAINT d1 DEFAULT NEWID() FOR t_uid"
    assert "DEFAULT SYS_GUID()" in sql(text, "oracle", "write", document=RAW_GUID)


@pytest.mark.parametrize("target, square", [("oracle", "POWER(TO_BINARY_DOUBLE(%s), 2)"),
                                            ("postgres", "POWER(CAST(%s AS DOUBLE PRECISION), 2)")])
@pytest.mark.parametrize("value", ["0.1", "3", "S_DEC", "S_MON"])
def test_the_square_of_a_number_is_a_float(value, target, square):
    found = sql("SELECT SQUARE(%s) AS v FROM w_matrix" % value, target)
    assert square % (value if target == "oracle" else value.lower()) in found


@pytest.mark.parametrize("target", TARGETS)
def test_the_square_of_a_float_and_the_power_of_a_decimal_keep_their_forms(target):
    assert "TO_BINARY_DOUBLE" not in sql("SELECT SQUARE(1.5E0) AS v FROM w_matrix", target)
    assert "38" in sql("SELECT POWER(s_dec, 2) AS v FROM w_matrix", target)


@pytest.mark.parametrize("text", [
    "SQRT(s_vc)", "EXP(s_vc)", "LOG(s_vc)", "LOG10(s_vc)", "SIN(s_vc)", "ASIN(s_vc)", "ATN2(s_vc, 1)", "COT(s_vc)",
    "POWER(s_vc, 2)", "SQUARE(s_vc)"])
def test_a_text_argument_of_a_float_function_is_a_float(text):
    statement = "SELECT %s AS v FROM w_matrix" % text
    assert "s_vc ~ '^ *$' THEN 0" in sql(statement, "postgres")
    assert r"REGEXP_LIKE(S_VC, '^ *\z') THEN 0" in sql(statement, "oracle")


@pytest.mark.parametrize("target, value", [("oracle", "SQRT(TO_BINARY_DOUBLE('16'))"),
                                           ("postgres", "SQRT(CAST('16' AS DOUBLE PRECISION))")])
def test_a_text_literal_of_a_float_function(target, value):
    for argument in ("'16'", "CAST('16' AS varchar(5))"):
        assert value in sql("SELECT SQRT(%s) AS v" % argument, target)
    assert "8114" in refusal("SELECT SQRT('x') AS v", target).message


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("call", ["SUM(NULL)", "AVG((NULL))", "STDEV(NULL)", "SUM(NULL) OVER (ORDER BY id)",
                                  "COUNT(NULL)", "COUNT_BIG(NULL)", "COUNT(DISTINCT NULL)", "MAX(NULL)", "MIN((NULL))"])
def test_an_aggregate_of_an_untyped_null_is_refused(call, target):
    found = refusal("SELECT %s AS v FROM w_matrix" % call, target)
    assert found.id == "R25" and "of NULL raises Msg 8117" in found.message
    assert translate("SELECT %s AS v FROM w_matrix" % call.replace("NULL", "CAST(NULL AS int)"), target).ok


TEXT_INT_ARGUMENTS = [
    ("LEFT('abc', s_vc)", "LEFT"), ("RIGHT('abc', '2')", "RIGHT"), ("SPACE(s_vc)", "SPACE"),
    ("REPLICATE('a', s_vc)", "REPLICATE"), ("CHAR(s_vc)", "CHAR"), ("NCHAR(s_vc)", "NCHAR"),
    ("CHOOSE(s_vc, 'a', 'b')", "CHOOSE"), ("LAG(id, s_vc) OVER (ORDER BY id)", "LAG"),
    ("DATEFROMPARTS(LEFT(s_vc, 4), 1, 1)", "DATEFROMPARTS"),
    ("DATETIMEFROMPARTS(2024, 1, 1, s_vc, 1, 1, 0)", "DATETIMEFROMPARTS"),
    ("DATETIME2FROMPARTS(2024, 1, 1, s_vc, 1, 1, 0, 0)", "DATETIME2FROMPARTS"),
    ("TIMEFROMPARTS(s_vc, 1, 1, 0, 0)", "TIMEFROMPARTS"),
    ("SMALLDATETIMEFROMPARTS(2024, 1, 1, s_vc, 1)", "SMALLDATETIMEFROMPARTS")]


@pytest.mark.parametrize("target, number", [("oracle", "TO_NUMBER(REPLACE("), ("postgres", "CAST(REPLACE(")])
@pytest.mark.parametrize("text, name", TEXT_INT_ARGUMENTS)
def test_a_text_argument_of_an_int_parameter_converts(text, name, target, number):
    found = sql("SELECT %s AS v FROM w_matrix" % text, target)
    assert number in found if "s_vc" in text else "2" in found and "'2'" not in found


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text, name", [
    ("SUBSTRING('abcdef', %s, 2)", "SUBSTRING"), ("SUBSTRING('abcdef', 1, %s)", "SUBSTRING"),
    ("STUFF('abcdef', %s, 2, 'X')", "STUFF"), ("STUFF('abcdef', 1, %s, 'X')", "STUFF"),
    ("CHARINDEX('a', 'abcabc', %s)", "CHARINDEX"), ("ROUND(2.71828, %s)", "ROUND")])
def test_a_text_argument_that_sql_server_rejects(text, name, target):
    for value in ("n", "'2'", "CAST('2' AS nvarchar(5))"):
        found = refusal("SELECT %s AS v FROM (VALUES ('2')) AS t(n)" % (text % value), target)
        assert found.id == "R25" and "a text argument of %s," % name in found.message and "Msg 8116" in found.message
    assert translate("SELECT %s AS v FROM (VALUES ('2')) AS t(n)" % (text % "CAST(n AS int)"), target).ok


@pytest.mark.parametrize("target", TARGETS)
def test_the_parts_of_a_date_text(target):
    assert "DATE '2024-02-10'" in sql("SELECT DATEFROMPARTS('2024', '02', '10') AS v", target)
    assert "'x' || '2024.0'" in sql("SELECT DATEFROMPARTS('2024.0', 2, 10) AS v", target)


@pytest.mark.parametrize("target, value", [("oracle", "TO_BINARY_DOUBLE('2.675')"),
                                           ("postgres", "CAST('2.675' AS DOUBLE PRECISION)")])
@pytest.mark.parametrize("call", ["ROUND(%s, 2)", "CEILING(%s)", "FLOOR(%s)", "ABS(%s)", "SIGN(%s)"])
def test_a_text_argument_of_a_number_function_is_a_float(call, target, value):
    assert value in sql("SELECT %s AS v" % (call % "'2.675'"), target)
    assert "8114" in refusal("SELECT %s AS v" % (call % "'x'"), target).message
    assert "THEN 0" in sql("SELECT %s AS v FROM w_matrix" % (call % "s_vc"), target)


@pytest.mark.parametrize("target", TARGETS)
def test_a_number_function_of_an_exact_number_keeps_its_type(target):
    found = sql("SELECT ROUND(s_dec, 1) AS a, ABS(s_int) AS b, FLOOR(s_mon) AS c FROM w_matrix", target)
    assert "DOUBLE" not in found


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", ["POWER(2, %s)", "POWER(s_dec, %s)", "POWER(s_flt, %s)"])
def test_a_text_exponent_is_a_float(text, target):
    for value in ("s_vc", "'3'"):
        found = sql("SELECT %s AS v FROM w_matrix" % (text % value), target)
        assert found == sql("SELECT %s AS v FROM w_matrix" % (text % ("CAST(%s AS float)" % value)), target)
    assert "8114" in refusal("SELECT %s AS v FROM w_matrix" % (text % "'x'"), target).message


@pytest.mark.parametrize("target, value", [
    ("oracle", "TRUNC(POWER(2, TO_BINARY_DOUBLE('3')))"),
    ("postgres", "CAST(TRUNC(POWER(2, CAST('3' AS DOUBLE PRECISION))) AS INT)")])
def test_the_power_of_an_int_and_a_text_exponent_is_an_int(target, value):
    assert value in sql("SELECT POWER(2, '3') AS v", target)
    assert "TRUNC(" in sql("SELECT POWER(2, s) AS v FROM (VALUES ('3')) AS t(s)", target)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", [
    "LEFT('abc', CAST(s_vc AS int))", "DATEFROMPARTS(CAST(LEFT(s_vc, 4) AS int), 1, 1)",
    "ROUND(CAST(s_vc AS float), 2)",
    "ABS(NULL)", "LEFT('abc', NULL)", "CHOOSE(2, 'a', 'b')", "SUBSTRING('abc', 1, LEN('ab'))"])
def test_a_number_argument_translates(text, target):
    assert translate("SELECT %s AS v FROM w_matrix" % text, target).ok


@pytest.mark.parametrize("call", [
    "LEFT('abc', %s)", "RIGHT('abc', %s)", "REPLICATE('*', %s)", "SPACE(%s)", "SUBSTRING('abc', 1, %s)",
    "CHARINDEX('a', 'abca', %s)", "STUFF('abc', %s, 1, 'x')", "ROUND(2.55, %s)", "DATEFROMPARTS(2024, %s, 1)",
    "TIMEFROMPARTS(%s, 1, 1, 0, 0)"])
@pytest.mark.parametrize("count", ["COUNT(*)", "SUM(id)"])
def test_postgres_gets_an_int_for_a_count_argument(call, count):
    found = sql("SELECT %s AS v FROM w_matrix" % (call % count), "postgres")
    assert ("CAST(COUNT(*) AS INT)" if count == "COUNT(*)" else "CAST(CASE WHEN SUM(id) BETWEEN") in found


def test_postgres_gets_an_int_for_a_count_of_a_subquery_or_a_derived_table():
    for text, cast in (
            ("SELECT LEFT('abc', (SELECT COUNT(*) FROM w_matrix)) AS v",
             "CAST(( SELECT COUNT(*) FROM w_matrix ) AS INT)"),
            ("SELECT REPLICATE('*', x.n) AS v FROM (SELECT COUNT(*) AS n FROM w_matrix GROUP BY s_int) x",
             "CAST(x.n AS INT)"),
            ("WITH c AS (SELECT COUNT(*) AS n FROM w_matrix) SELECT LEFT('abc', n) AS v FROM c", "CAST(n AS INT)"),
            ("SELECT CHAR(64 + COUNT(*)) AS v FROM w_matrix", "CAST(64 + CAST(COUNT(*) AS INT) AS INT)")):
        assert cast in sql(text, "postgres")


@pytest.mark.parametrize("text", [
    "SELECT REPLICATE('*', id) AS v FROM w_matrix", "SELECT DATEADD(day, COUNT(*), '2024-01-01') AS v FROM w_matrix",
    "SELECT CHOOSE(COUNT(*), 'a', 'b') AS v FROM w_matrix"])
def test_postgres_keeps_an_int_and_a_count_that_the_function_takes(text):
    assert "(COUNT(*) AS INT)" not in sql(text, "postgres") and "(id AS INT)" not in sql(text, "postgres")


CUT = "CASE WHEN RTRIM(SUBSTR(%(v)s, 6)) IS NULL THEN SUBSTR(%(v)s, 1, 5) ELSE %(v)s END"


@pytest.mark.parametrize("text, value", [
    ("UPDATE w_matrix SET t_vc5 = s_vc WHERE id = 1", "S_VC"),
    ("INSERT INTO w_bag (t_vc5) SELECT s_vc FROM w_matrix", "S_VC"),
    ("INSERT INTO w_bag (t_vc5) SELECT s_vc FROM w_matrix UNION SELECT 'a'", "wb_.w1_"),
    ("INSERT INTO w_bag (t_vc5) SELECT TOP 2 s_vc FROM w_matrix ORDER BY s_vc", "wb_.w1_"),
    ("MERGE INTO w_matrix AS t USING w_matrix AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET t_vc5 = s.s_vc;",
     "s.S_VC"),
    ("MERGE INTO w_matrix AS t USING w_matrix AS s ON t.id = s.id WHEN NOT MATCHED THEN INSERT (id, t_vc5) "
     "VALUES (s.id, s.s_vc);", "s.S_VC")])
def test_oracle_drops_the_blanks_over_the_length_of_a_column(text, value):
    assert CUT % {"v": value} in sql(text, "oracle", "write")
    assert "SUBSTR" not in sql(text, "postgres", "write")


BLANKS = " " * 15


@pytest.mark.parametrize("text", [
    "INSERT INTO t_kv (k) VALUES ('0123456789%s')" % BLANKS, "INSERT INTO t_kv (k) SELECT '0123456789%s'" % BLANKS,
    "INSERT INTO t_kv (k) VALUES ('0123456789%s'), ('b')" % BLANKS, "UPDATE t_kv SET k = '0123456789%s'" % BLANKS,
    "CREATE TABLE zz (k varchar(10) DEFAULT '0123456789%s')" % BLANKS])
def test_oracle_cuts_the_blanks_of_a_long_literal(text):
    result = translate(text, "oracle", "write")
    assert result.ok and "'0123456789'" in result.sql and BLANKS not in result.sql


WIDE = "\u4e2d\u6587\u597d\u4e2d\u6587"
CUT_LITERALS = ["UPDATE w_matrix SET t_nvc5 = %s", "INSERT INTO w_bag (t_nvc5) VALUES (%s)",
                "INSERT INTO w_bag (t_nvc5) VALUES (%s), ('b')", "INSERT INTO w_bag (t_nvc5) SELECT %s",
                "MERGE w_matrix AS t USING w_key AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET t_nvc5 = %s;",
                "UPDATE w_matrix SET t_nvc5 = (%s)", "CREATE TABLE zz (v varchar(5) DEFAULT %s)"]


@pytest.mark.parametrize("text", CUT_LITERALS)
def test_a_cut_literal_stays_the_literal_of_the_user(text):
    assert "outside code page 1252" in refusal(text % ("'%s '" % WIDE), "oracle", "write").message
    result = translate(text % ("N'%s '" % WIDE), "oracle", "write", charset="WE8MSWIN1252")
    assert "N'%s'" % WIDE in result.sql and "W28" in [note.id for note in result.warnings]
    assert "N'abcde'" in translate(text % "N'abcde '", "oracle", "write", nchar_keep=True).sql


CHAR_ROWS = ["SELECT CAST('a' AS char(2)) UNION ALL SELECT CAST('b' AS varchar(9))",
             "SELECT CAST('b' AS varchar(9)) UNION ALL SELECT CAST('a' AS char(2))",
             "SELECT t_ch10 FROM w_matrix UNION ALL SELECT s_vc FROM w_matrix",
             "VALUES (CAST('a' AS char(2))), (CAST('b' AS varchar(9)))"]


@pytest.mark.parametrize("source", CHAR_ROWS)
@pytest.mark.parametrize("column", ["t_vc5", "t_nvc5"])
def test_oracle_writes_a_char_value_beside_a_wider_text(column, source):
    found = sql("INSERT INTO w_bag (%s) %s" % (column, source), "oracle", "write")
    assert found.count("CASE WHEN RTRIM(SUBSTR(") == 1
    assert re.search(r"CAST\((CAST\('a' .*\)|T_CH10) AS VARCHAR2", found)


@pytest.mark.parametrize("text", [
    "UPDATE t_kv SET k = '0123456789 x'", "INSERT INTO w_bag (t_vc40) SELECT s_vc FROM w_matrix",
    "UPDATE w_matrix SET t_vc5 = (SELECT MAX(s_vc) FROM w_matrix) WHERE id = 1"])
def test_oracle_keeps_a_text_that_fits_or_raises(text):
    assert "SUBSTR(" not in sql(text, "oracle", "write")


@pytest.mark.parametrize("target", TARGETS)
def test_a_column_named_default_converts_and_the_keyword_does_not(target):
    column = sql("INSERT INTO t_kv (k, n) SELECT 'a', [default] FROM (SELECT 7.6E0 AS [default]) x", target, "write")
    assert 'TRUNC("default")' in column
    assert "VALUES ('a', DEFAULT)" in sql("INSERT INTO t_kv (k, n) VALUES ('a', DEFAULT)", target, "write")


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("source", ["VALUES (1, 2)", "SELECT 1, 2"])
def test_a_listed_column_that_the_table_does_not_have(source, target):
    found = refusal("INSERT INTO w_matrix (id, nosuch) " + source, target, "write")
    assert "has no column nosuch (Msg 207" in found.message and (found.line, found.col) == (1, 32)


def test_an_insert_without_a_list_into_a_table_with_a_virtual_column():
    document = json.loads(json.dumps(FIXTURE["dml"]["oracle"]))
    table = next(t for t in document["objects"] if t["name"] == "T_KV")
    table["columns"][1]["virtual"] = True
    for text in ("INSERT INTO t_kv VALUES ('a', 1)", "INSERT INTO t_kv SELECT 'a', 1",
                 "MERGE INTO t_kv AS t USING w_key AS s ON t.n = s.id WHEN NOT MATCHED THEN INSERT VALUES ('a', 1);"):
        assert "the virtual column V" in refusal(text, "oracle", "write", document=document).message
    for text in ("INSERT INTO t_kv (k, n) VALUES ('a', 1)", "INSERT INTO t_kv DEFAULT VALUES"):
        assert translate(text, "oracle", "write", document=document).ok


BIT_DEFAULT = "CREATE TABLE zz (id int, a bit DEFAULT %s)"


@pytest.mark.parametrize("value, bit", [
    ("CAST(0 AS bit)", 0), ("(CONVERT([bit],(0)))", 0), ("CONVERT(bit, 1)", 1), ("1 + 0", 1), ("(0.1 * 3)", 1),
    ("((1))", 1), ("-1", 1), ("'true'", 1), ("CAST('false' AS bit)", 0)])
def test_a_constant_default_of_a_bit_column(value, bit):
    assert "a boolean DEFAULT " + ("TRUE" if bit else "FALSE") in sql(BIT_DEFAULT % value, "postgres", "write")
    assert translate(BIT_DEFAULT % value, "oracle", "write").ok


@pytest.mark.parametrize("value", [
    "CONVERT(bit, 1, NULL)", "TRY_CONVERT(bit, 1, NULL)", "(CONVERT(bit, 'true', (NULL)))",
    "CONVERT(bit, 1, CAST(NULL AS int))", "CAST(CONVERT(bit, 1, NULL) AS bit)"])
def test_a_bit_default_with_the_style_null_is_null(value):
    assert "CAST(NULL AS BOOLEAN)" in sql(BIT_DEFAULT % value, "postgres", "write")
    assert "CAST(NULL AS NUMBER(1))" in sql(BIT_DEFAULT % value, "oracle", "write")
    added = "ALTER TABLE w_matrix ADD CONSTRAINT dd DEFAULT %s FOR t_bit" % value
    assert "CAST(NULL AS BOOLEAN)" in sql(added, "postgres", "write")
    assert "DEFAULT TRUE" in sql(BIT_DEFAULT % "CONVERT(bit, 1, 0)", "postgres", "write")


@pytest.mark.parametrize("target", TARGETS)
def test_a_constant_default_of_a_bit_column_in_alter_table(target):
    for text in ("ALTER TABLE t_def ADD zz bit NOT NULL DEFAULT CAST(1 AS bit)",
                 "ALTER TABLE w_matrix ADD CONSTRAINT dd DEFAULT CAST(1 AS bit) FOR t_bit"):
        assert "DEFAULT %s" % {"oracle": "1", "postgres": "TRUE"}[target] in sql(text, target, "write")


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("value", ["'yes'", "'t'", "'on'", "UPPER('true')"])
def test_a_text_default_that_is_no_bit_is_refused(value, target):
    assert "of the bit column a" in refusal(BIT_DEFAULT % value, target, "write").message


@pytest.mark.parametrize("target", TARGETS)
def test_a_date_default_of_a_bit_column_is_a_type_clash(target):
    assert "Msg 206" in refusal(BIT_DEFAULT % "GETDATE()", target, "write").message


@pytest.mark.parametrize("value", ["LOG(0)", "LOG(-2, 10)", "LOG10(0)", "SQRT(-1)", "2 * LOG(1 - 1)", "SQRT(4) / 0"])
def test_oracle_refuses_a_default_whose_function_raises(value):
    text = "CREATE TABLE zz (a float DEFAULT (%s))"
    assert "raises Msg" in refusal(text % value, "oracle", "write").message
    assert translate(text % value, "postgres", "write").ok
    for near in ("LOG(10)", "LOG10(2)", "SQRT(4)", "LOG(2, 10)"):
        assert translate(text % near, "oracle", "write").ok


DEFAULTS = ("CREATE TABLE zz (id int, t_%s %s DEFAULT %s)", "ALTER TABLE t_def ADD t_%s %s NOT NULL DEFAULT %s",
            "ALTER TABLE w_matrix ADD CONSTRAINT dd DEFAULT %(value)s FOR t_%(name)s")


def default_text(form, name, dtype, value):
    return form % {"value": value, "name": name} if "%(" in form else form % (name, dtype, value)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("form", DEFAULTS)
def test_a_random_default_needs_a_subquery(form, target):
    found = refusal(default_text(form, "flt", "float", "RAND()"), target, "write")
    assert "the DEFAULT of column t_flt needs a subquery" in found.message.replace("T_FLT", "t_flt")


@pytest.mark.parametrize("form", DEFAULTS)
def test_a_date_default_of_a_text_needs_a_subquery_on_postgres(form):
    text = default_text(form, "date", "date", "CONVERT(varchar(10), GETDATE(), 120)")
    assert "needs a subquery" in refusal(text, "postgres", "write").message
    assert translate(text, "oracle", "write").ok


def test_a_default_of_an_added_column_that_allows_null_is_refused_on_oracle():
    text = "ALTER TABLE t_def ADD t_flt float DEFAULT %s"
    for value in ("RAND()", "1.5"):
        assert "t_flt that allows NULL with a DEFAULT" in refusal(text % value, "oracle", "write").message
    assert "needs a subquery" in refusal(text % "RAND()", "postgres", "write").message
    assert translate(text % "1.5", "postgres", "write").ok


@pytest.mark.parametrize("target", TARGETS)
def test_a_default_without_a_subquery_translates(target):
    text = ("CREATE TABLE zz (a datetime DEFAULT GETDATE(), b varchar(10) DEFAULT CONVERT(varchar(10), GETDATE(), "
            "120), c date DEFAULT '2024-01-01', d uniqueidentifier DEFAULT NEWID())")
    assert translate(text, target, "write").ok


CTE_FORMS = [
    "WITH y AS (SELECT n, k, n + 1 AS c FROM t_kv), x AS (SELECT n, k, c FROM y) UPDATE x SET n = c",
    "WITH x AS (SELECT t.v, a.v AS av FROM t_kv t JOIN t_alt a ON a.id = t.n) UPDATE x SET v = av",
    "WITH y AS (SELECT id, MAX(v) AS m FROM t_alt GROUP BY id), x AS (SELECT t.v, y.m FROM t_kv t JOIN y ON y.id = t.n) "
    "UPDATE x SET v = ISNULL(m, 'z')",
    "WITH x (a, b) AS (SELECT n, v FROM t_kv) UPDATE x SET b = 'z'",
    "WITH x AS (SELECT t.v FROM t_kv t JOIN t_alt a ON a.id = t.n) DELETE FROM x"]


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", CTE_FORMS)
def test_an_update_through_another_cte_names_the_form_of_the_cte(text, target):
    assert "must be one SELECT over one table" in refusal(text, target, "write").message


@pytest.mark.parametrize("text, part", [
    ("UPDATE t_kv SET n = (SELECT NULL)", "SET n = ( SELECT CAST(NULL AS INT) )"),
    ("UPDATE t_def SET d = (SELECT NULL FROM t_kv WHERE k = 'a')", "SET d = ( SELECT CAST(NULL AS BOOLEAN) FROM t_kv"),
    ("INSERT INTO t_def (a, c) SELECT (SELECT NULL), NULL", "SELECT ( SELECT CAST(NULL AS INT) ), NULL"),
    ("UPDATE t_def SET c = (SELECT NULL)", "SET c = ( SELECT CAST(NULL AS TIMESTAMP) )"),
    ("UPDATE t_kv SET v = (SELECT NULL)", "SET v = ( SELECT NULL )"),
    ("MERGE INTO t_kv t USING (SELECT 'a' AS k, NULL AS n) s ON s.k = t.k WHEN MATCHED THEN UPDATE SET n = s.n;",
     "CAST(NULL AS INT) AS n")])
def test_postgres_types_the_null_of_a_written_subquery(text, part):
    assert part in sql(text, "postgres", "write")


NULL_ROWS = "INSERT INTO w_bag (%s) VALUES ((SELECT NULL)), (%s)"


@pytest.mark.parametrize("column, value, part", [
    ("t_bit", "'true'", "'x' || 'true'"), ("t_dec", "'1.5'", "'x' || '1.5'"), ("t_mon", "'1.5'", "'x' || '1.5'"),
    ("t_flt", "'1.5'", "'x' || '1.5'"), ("t_int", "'5'", "(5)"),
    ("t_dec", "1.5), ('2.5'", "CAST(2.5 AS DECIMAL(11, 1))")])
def test_postgres_converts_a_text_beside_the_null_of_a_subquery_to_int(column, value, part):
    found = sql(NULL_ROWS % (column, value), "postgres", "write")
    assert "SELECT CAST(NULL AS INT)" in found and part in found


@pytest.mark.parametrize("column, value, words", [
    ("t_bi", "'3000000000'", "Msg 244 / 248"), ("t_dtm", "'20240101'", "Arithmetic overflow error")])
def test_a_text_beside_the_null_of_a_subquery_that_is_no_int_is_refused(column, value, words):
    assert words in refusal(NULL_ROWS % (column, value), "postgres", "write").message


@pytest.mark.parametrize("column, value, kind", [
    ("t_bit", "1", "BOOLEAN"), ("t_dec", "1.5", "DECIMAL(10, 3)"), ("t_dtm", "GETDATE()", "TIMESTAMP"),
    ("t_dtm", "GETDATE()), ('2024-01-01'", "TIMESTAMP")])
def test_the_null_of_a_subquery_beside_another_value_has_the_column_type(column, value, kind):
    assert "( SELECT CAST(NULL AS %s) )" % kind in sql(NULL_ROWS % (column, value), "postgres", "write")


SESSION_VALUES = {"SUSER_SNAME()": ("SYS_CONTEXT('USERENV', 'SESSION_USER')", "SESSION_USER"),
                  "SYSTEM_USER": ("SYS_CONTEXT('USERENV', 'SESSION_USER')", "SESSION_USER"),
                  "HOST_NAME()": ("SYS_CONTEXT('USERENV', 'HOST')", "CAST(INET_CLIENT_ADDR() AS TEXT)"),
                  "DB_NAME()": ("SYS_CONTEXT('USERENV', 'DB_NAME')", "CURRENT_DATABASE()"),
                  "USER_NAME()": ("USER", "CURRENT_USER"),
                  "SCHEMA_NAME()": ("SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA')", "CURRENT_SCHEMA"),
                  "@@SERVERNAME": ("SYS_CONTEXT('USERENV', 'SERVER_HOST')", "CAST(INET_SERVER_ADDR() AS TEXT)")}


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("value", SESSION_VALUES)
@pytest.mark.parametrize("statement", ["UPDATE t_kv SET v = %s", "INSERT INTO t_kv (v) VALUES (%s)"])
def test_a_session_value_is_written(statement, value, target):
    assert SESSION_VALUES[value][target == "postgres"] in sql(statement % value, target, "write")
