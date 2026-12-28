"""The type owner, the set-operation types and the implicit conversions: the T-SQL type of an expression, and the SQL
that each target gets for it."""

import functools
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import sqlglot
from sqlglot import exp

from tsql_translator import (tsql, tsql_base, tsql_convert, tsql_date_casts, tsql_dialects, tsql_edges, tsql_schema,
                             tsql_types)

CORPUS = Path(__file__).resolve().parent / "tsql_corpus"
CATALOGUES = json.loads((CORPUS / "schema_fixture.json").read_text(encoding="utf-8"))["catalogues"]
COLUMNS = {
    "b": "bit", "ti": "tinyint", "si": "smallint", "i": "int", "bi": "bigint", "d": "decimal(10,2)",
    "e": "decimal(12,3)", "m": "money", "sm": "smallmoney", "r": "real", "f": "float", "s": "varchar(20)",
    "n": "nvarchar(20)", "c": "char(5)", "x": "varchar(max)", "dt": "datetime", "day": "date"}
OVERFLOW = {"oracle": "+ 10 AS NUMBER(1))", "postgres": "+ 10 + 0 * PG_BACKEND_PID() AS DECIMAL(1, 0))"}


@functools.lru_cache(maxsize=None)
def schema(category, target):
    return tsql_schema.build(CATALOGUES[category][target])


def translate(text, target, category="funcs", mode="read"):
    return tsql.translate(text, tsql.Context(target, mode, schema(category, target) if category else None))


def sql_of(text, target, category="funcs", mode="read"):
    result = translate(text, target, category, mode)
    assert result.ok, (target, text, result.refusal)
    return re.sub(r"\s+\)", ")", re.sub(r"\(\s+", "(", " ".join(result.sql.split())))


def type_of(expression):
    node = sqlglot.parse_one("SELECT " + expression, read=tsql_dialects.TsqlX).expressions[0].unalias()
    for column in list(node.find_all(exp.Column)):
        tsql_base.set_type(column, COLUMNS[column.name])
    return tsql_convert.type_key(tsql_types.sql_type(node))


def check(text, needles, category="funcs", mode="read"):
    for target, needle in zip(("oracle", "postgres"), needles):
        found = sql_of(text, target, category, mode)
        for part in (needle,) if isinstance(needle, str) else needle:
            assert part in found, (target, part, found)


@pytest.mark.parametrize("expression, name", [
    ("LAG(i) OVER (ORDER BY i)", "int"), ("LAG(AVG(i)) OVER (ORDER BY i)", "int"),
    ("LEAD(POWER(i, 2)) OVER (ORDER BY i)", "int"), ("FIRST_VALUE(d / 3) OVER (ORDER BY i)", "decimal(14,6)"),
    ("LAST_VALUE(ROUND(d, 1)) OVER (ORDER BY i)", "decimal(10,2)"), ("LAG(i * 1.0) OVER (ORDER BY i)", "decimal(13,1)"),
    ("LAG(ROUND(i, -1)) IGNORE NULLS OVER (ORDER BY i)", "int"),
    ("FIRST_VALUE(ROUND(i, -1)) RESPECT NULLS OVER (ORDER BY i)", "int"),
    ("PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY d / 3) OVER ()", "decimal(14,6)"),
    ("GREATEST(7, 2.5)", "decimal(2,1)"), ("LEAST(i, 0.5)", "decimal(11,1)"), ("GREATEST(d, e)", "decimal(12,3)"),
    ("LEAST(e, d)", "decimal(12,3)"), ("GREATEST(m, d)", "decimal(19,4)"), ("GREATEST(m, 2)", "money"),
    ("GREATEST(d, f)", "float"),
    ("GREATEST('5', 3)", "int"), ("LEAST(ti, ti)", "tinyint"), ("GREATEST(ti, si)", "smallint"),
    ("GREATEST(day, dt)", "datetime")])
def test_window_and_greatest_types(expression, name):
    assert type_of(expression) == name


@pytest.mark.parametrize("text, needles", [
    ("SELECT parent_id, LAG(AVG(qty_on_hand)) OVER (ORDER BY parent_id) / 3 AS v FROM products GROUP BY parent_id",
     ("TRUNC(LAG(", "OVER (ORDER BY parent_id NULLS FIRST) / 3 AS v")),
    ("SELECT ROUND(LAG(unit_price / 3) OVER (ORDER BY product_id), 2) AS v FROM products",
     ("AS NUMBER(16, 6))", "AS DECIMAL(16, 6))")),
    ("SELECT ISNULL(LAG(AVG(n)) OVER (ORDER BY id), 0.6) AS v FROM fs GROUP BY id", (", 0) AS \"v\"", ", 0) AS v")),
    ("SELECT GREATEST(7, 2.5) / 3 AS v", ("/ 3, 6)", "DIV(GREATEST(7.0, 2.5) * 1000000, 3) * 0.000001")),
    ("SELECT GREATEST($5, 2) / 3 AS v", ("/ 3, 4)", "* 10000, 3) * 0.0001")),
    ("SELECT CAST(GREATEST(1, 2.50) AS varchar(10)) AS v",
     ("'FM0.00')", "CAST(CAST(GREATEST(1.00, 2.50) AS DECIMAL(3, 2)) AS TEXT)")),
    ("SELECT ROUND(PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY x / 3) OVER (), 2) AS v "
     "FROM (VALUES (CAST(5 AS decimal(10,2)))) t(x)", ("AS NUMBER(14, 6))", "AS DECIMAL(14, 6))"))])
def test_window_and_greatest_sql(text, needles):
    check(text, needles)


def test_greatest_of_a_decimal_truncates_into_an_int_column():
    check("UPDATE t_kv SET n = LEAST(n + 100, 7.9) WHERE k = 'a'",
          ("TRUNC(LEAST(", "n = CAST(TRUNC(LEAST(CAST(n + 100 AS DECIMAL(11, 1)), 7.9)) AS INT)"), "dml", "write")


@pytest.mark.parametrize("expression, name", [
    ("COALESCE(r, f)", "float"), ("COALESCE(f, r)", "float"), ("CASE WHEN 1 = 1 THEN r ELSE f END", "float"),
    ("IIF(1 = 1, r, f)", "float"), ("COALESCE(r, r)", "real"), ("COALESCE(r, d)", "real")])
def test_union_of_real_and_float(expression, name):
    assert type_of(expression) == name


@pytest.mark.parametrize("text", [
    "SELECT COALESCE(CAST(rating AS real), rating) + unit_price AS v FROM products",
    "SELECT COALESCE(rating, CAST(rating AS real)) + unit_price AS v FROM products",
    "SELECT CASE WHEN product_id = 1 THEN CAST(rating AS real) ELSE rating END + unit_price AS v FROM products",
    "SELECT v + unit_price AS w FROM products CROSS JOIN (SELECT CAST(1 AS real) AS v UNION ALL "
    "SELECT CAST(2 AS float)) t"])
def test_real_and_float_do_not_round_the_other_operand(text):
    assert "CAST(unit_price AS REAL)" not in sql_of(text, "postgres")


@pytest.mark.parametrize("expression, name", [
    ("SUM(sm)", "money"), ("AVG(sm)", "money"), ("SUM(m)", "money"), ("MAX(sm)", "smallmoney"),
    ("b + ti", "tinyint"), ("ti - b", "tinyint"), ("si * b", "smallint"), ("b * bi", "bigint"), ("b + i", "int"),
    ("ABS(s)", "float"), ("ROUND(n, 1)", "float"), ("SIGN(c)", "float"), ("CEILING(s)", "float"),
    ("FLOOR(s)", "float"), ("POWER(s, 2)", "float"), ("ABS(ti)", "int")])
def test_aggregate_bit_and_number_function_types(expression, name):
    assert type_of(expression) == name


@pytest.mark.parametrize("text, needles", [
    ("SELECT CAST(SUM(x) AS smallmoney) AS v FROM (VALUES (CAST(200000 AS smallmoney))) t(x)",
     ("AS NUMBER(10, 4)) BETWEEN -214748.3648 AND 214748.3647",
      "AS DECIMAL(10, 4)) BETWEEN -214748.3648 AND 214748.3647")),
    ("SELECT ISNULL(SUM(x), 300000) AS v FROM (VALUES (CAST(NULL AS smallmoney))) t(x)",
     (("COALESCE(CASE WHEN SUM(x) BETWEEN -922337203685477.5808 AND 922337203685477.5807", "END, 300000)"),
      ("COALESCE(CASE WHEN SUM(x) BETWEEN -922337203685477.5808 AND 922337203685477.5807", "END, 300000.0000)"))),
    ("SELECT 1.0 / AVG(x) AS v FROM (VALUES (CAST(3 AS smallmoney))) t(x)",
     ("END, 21)", "* 0.000000000000000000001")),
    ("SELECT CAST(1 AS bit) + CAST(255 AS tinyint) AS v", ("NOT 1 + CAST(255 AS NUMBER(3)) BETWEEN 0 AND 255",
                                                           "BETWEEN 0 AND 255"))])
def test_smallmoney_aggregates_and_bit_arithmetic_sql(text, needles):
    check(text, needles)


@pytest.mark.parametrize("text, needles", [
    ("DECLARE @n int = 3; SELECT 10.0 / @n AS v", ("TRUNC(10.0 / 3, 12)", "* 0.000000000001")),
    ("DECLARE @t tinyint = 3; SELECT 10.0 / @t AS v", ("TRUNC(10.0 / 3, 6)", "* 0.000001")),
    ("SELECT 1.0 / LEN('abc') AS v", ("TRUNC(1.0 / 3, 12)", "* 0.000000000001")),
    ("SELECT 1.0 / CAST('3' AS int) AS v", ("TRUNC(1.0 / 3, 12)", "* 0.000000000001")),
    ("SELECT 10.0 / 3 AS v", ("TRUNC(10.0 / 3, 6)", "* 0.000001")),
    ("SELECT $10 / 3.0 AS v", ("TRUNC(10 / 3.0, 7)", "* 0.0000001")),
    ("SELECT 10.0 / $3 AS v", ("TRUNC(10.0 / 3, 21)", "* 0.000000000000000000001")),
    ("SELECT CAST(-$10 * 1.5 AS varchar(30)) AS v", ("0.00000')", "AS DECIMAL(22, 5))")),
    ("SELECT CAST(v AS varchar(30)) AS t FROM (VALUES ($1), (1.5)) x(v)", ("0.0000", "CAST(v AS DECIMAL(19, 4))"))])
def test_a_folded_value_has_the_precision_of_its_type(text, needles):
    check(text, needles)


PIVOT = "(SELECT order_id, line_no, qty FROM order_lines) s PIVOT (AVG(qty) FOR line_no IN ([1], [2])) p"
TOTALS = ("(SELECT customer_id, status, total_amount FROM orders) s "
          "PIVOT (SUM(total_amount) FOR status IN ([Paid], [Open])) p")


@pytest.mark.parametrize("text, needles", [
    ("SELECT p.[1] / 2 AS v FROM " + PIVOT, ('TRUNC(p."1" / 2) AS "v"', 'SELECT p."1" / 2 AS v')),
    ("SELECT [1] / 2 AS v FROM " + PIVOT, ('/ 2) AS "v"', 'SELECT "1" / 2 AS v')),
    ("SELECT ISNULL(p.[1], 1.5) AS v FROM " + PIVOT, ('COALESCE(p."1", 1)', 'COALESCE(p."1", 1)')),
    ("SELECT p.order_id FROM " + PIVOT + " WHERE p.[1] > 5 ORDER BY p.[2] / 2",
     (('p."1" > 5', 'ORDER BY TRUNC(p."2" / 2)'), ('p."1" > 5', 'ORDER BY p."2" / 2'))),
    ("SELECT ROUND(p.[1], 2) AS v FROM (SELECT 1 AS k, CAST(10 AS decimal(10,2)) / 3 AS u) s "
     "PIVOT (SUM(u) FOR k IN ([1])) p", ("AS NUMBER(38, 6))", "AS DECIMAL(38, 6))"))])
def test_a_pivot_column_has_the_type_of_its_aggregate(text, needles):
    check(text, needles)


@pytest.mark.parametrize("text, needles", [
    ("SELECT customer_id FROM " + TOTALS + " WHERE [Paid] > 0", ('WHERE "Paid" > 0', 'WHERE "Paid" > 0')),
    ("SELECT customer_id FROM " + TOTALS + " WHERE p.[Paid] = p.[Open]", ('p."Paid" = p."Open"', 'p."Paid" = p."Open"')),
    ("SELECT o.order_id FROM orders o JOIN " + TOTALS + " ON p.customer_id = o.customer_id "
     "AND o.total_amount > p.[Paid]", ('o.TOTAL_AMOUNT > p."Paid"', 'o.total_amount > p."Paid"'))])
def test_a_filter_on_a_pivot_column(text, needles):
    check(text, needles, "select")


PIVOT_SOURCES = ["(SELECT order_id, line_no, {0} AS q FROM order_lines) s",
                 "(SELECT * FROM (SELECT order_id, line_no, {0} AS q FROM order_lines) r) s"]


@pytest.mark.parametrize("target", ["oracle", "postgres"])
@pytest.mark.parametrize("source", PIVOT_SOURCES)
@pytest.mark.parametrize("own, other, half", [
    ("line_no", "1.5", {"oracle": 'TRUNC(p."1" / 2) AS', "postgres": 'p."1" / 2 AS'}),
    ("1.5", "line_no", {"oracle": 'TRUNC(p."1" / 2, 6) AS', "postgres": 'DIV(p."1" * 1000000, 2) * 0.000001 AS'})])
def test_a_pivot_aggregate_reads_the_relation_that_the_pivot_turns(own, other, half, source, target):
    found = sql_of("SELECT p.[1] / 2 AS v FROM %s PIVOT (MAX(q) FOR line_no IN ([1])) p JOIN (SELECT order_id, %s AS q "
                   "FROM order_lines) x ON x.order_id = p.order_id" % (source.format(own), other), target)
    assert half[target] in found, found


@pytest.mark.parametrize("target", ["oracle", "postgres"])
@pytest.mark.parametrize("source", ["{0} o", "(SELECT cust, mon, qty FROM {0}) s", "(SELECT * FROM {0}) s"])
def test_a_pivot_aggregate_does_not_read_a_joined_table(source, target):
    sizes = {"oracle": ("NUMBER(9)", "NUMBER(8,2)"), "postgres": ("integer", "numeric(8,2)")}[target]
    tables = [{"name": name, "owner": "APP", "columns": [
        {"name": column.upper() if target == "oracle" else column, "data_type": size, "type": size}
        for column, size in (("cust", sizes[0]), ("mon", sizes[0]), ("qty", quantity))]}
        for name, quantity in (("SALES", sizes[0]), ("PRICES", sizes[1]))]
    for one in tables:
        one["name"] = one["name"] if target == "oracle" else one["name"].lower()
    document = {"kind": "oracle", "home": "HOME", "account": "APP", "objects": tables} if target == "oracle" \
        else {"kind": "postgres", "tables": tables}
    halves = {"oracle": ('TRUNC(p."1" / 2) AS', 'TRUNC(p."1" / 2, 6) AS'),
              "postgres": ('p."1" / 2 AS', 'DIV(p."1" * 1000000, 2) * 0.000001 AS')}[target]
    for pair, half in ((("sales", "prices"), halves[0]), (("prices", "sales"), halves[1])):
        text = "SELECT p.[1] / 2 AS v FROM %s PIVOT (MAX(qty) FOR mon IN ([1])) p JOIN %s x ON x.cust = p.cust" % (
            source.format(pair[0]), pair[1])
        result = tsql.translate(text, tsql.Context(target, "read", tsql_schema.build(document)))
        assert result.ok and half in " ".join(result.sql.split()), (pair, result.sql, result.refusal)


@pytest.mark.parametrize("target", ["oracle", "postgres"])
def test_a_select_alias_wins_over_a_pivot_column_in_order_by(target):
    found = sql_of("SELECT p.[1] AS [2] FROM " + PIVOT + " ORDER BY [2]", target)
    assert found.split("ORDER BY")[-1].split()[0].strip('"') == "2"


@pytest.mark.parametrize("text, default", [
    ("SELECT ISNULL(REPLACE(CAST(NULL AS varchar(3)), 'a', 'b'), 'unknown') AS v", "'unknown'"),
    ("SELECT ISNULL(UPPER(REPLACE(CAST(NULL AS varchar(3)), 'a', 'b')), 'unknown') AS v", "'unknown'"),
    ("SELECT ISNULL(REPLACE(CAST(NULL AS varchar(3)), 'a', 'b'), 1234567) AS v", "'1234567'"),
    ("SELECT ISNULL(REPLICATE('x', 5 - LEN(sku)), 'Unknown') AS v FROM products", "'Unknown'"),
    ("SELECT LAG(REPLACE(sku, 'a', 'b'), 1, 'a default text that is longer than thirty') OVER (ORDER BY product_id) "
     "AS v FROM products", "'a default text that is longer than thirty'"),
    ("SELECT ISNULL(STUFF(CAST(NULL AS varchar(3)), 1, 1, 'zz'), 'out of range') AS v", "'out '"),
    ("SELECT ISNULL(STUFF(status, 1, 1, 'zz'), '1234567890123') AS v FROM orders", "'12345678901'"),
    ("SELECT ISNULL(UPPER(STUFF(CAST(NULL AS varchar(3)), 1, 1, 'zz')), 'out of range') AS v", "'out '"),
    ("SELECT ISNULL(STUFF((SELECT ',' + sku FROM products FOR XML PATH('')), 1, 1, ''), 'a long default text of 33 "
     "characters') AS v", "'a long default text of 33 characters'"),
    ("SELECT ISNULL(TRANSLATE(CAST(NULL AS varchar(3)), 'a', 'b'), 'unknown') AS v", "'unknown'"),
    ("SELECT ISNULL(REPLICATE(CAST(NULL AS varchar(3)), 2), 'abcdefgh') AS v", "'abcdef'"),
    ("DECLARE @n int = 2; SELECT ISNULL(REPLICATE(CAST(NULL AS varchar(3)), @n), 'abcdefgh') AS v", "'abcdefgh'"),
    ("DECLARE @n int = 2; SELECT ISNULL(LEFT(CAST(NULL AS varchar(10)), @n), 'none') AS v", "'none'"),
    ("SELECT ISNULL(STUFF(REPLACE(status, 'a', 'b'), 1, 1, ''), 'a text of 17 char') AS v FROM orders",
     "'a text of 17 char'"),
    ("SELECT ISNULL(STUFF(status, 1, 1, REPLACE(status, 'a', 'b')), 'a long text of 24 chars.') AS v FROM orders",
     "'a long text of 24 chars.'"),
    ("SELECT ISNULL(REPLICATE(UPPER(REPLACE(status, 'a', 'b')), 2), 'a long text of 24 chars.') AS v FROM orders",
     "'a long text of 24 chars.'"),
    ("SELECT ISNULL(NULLIF(REPLACE(status, ' ', ''), ''), 'a text of 17 char') AS v FROM orders",
     "'a text of 17 char'"),
    ("SELECT ISNULL(NULLIF(status, ''), 'a text of 17 char') AS v FROM orders", "'a text of '"),
    ("SELECT ISNULL(MAX(REPLACE(status, 'a', 'b')), 'a text of 17 char') AS v FROM orders", "'a text of 17 char'"),
    ("SELECT ISNULL((SELECT TOP 1 REPLACE(status, 'a', 'b') FROM orders ORDER BY order_id), 'a text of 17 char') AS v",
     "'a text of 17 char'"),
    ("SELECT ISNULL((SELECT TOP 1 status FROM orders ORDER BY order_id), 'a text of 17 char') AS v", "'a text of '"),
    ("SELECT ISNULL(SUBSTRING(REPLACE(status, 'a', 'b'), 1, 12), 'a text of 17 char') AS v FROM orders",
     "'a text of 17'"),
    ("SELECT ISNULL(LEFT(REPLACE(status, 'a', 'b'), order_id), 'a text of 17 char') AS v FROM orders",
     "'a text of 17 char'"),
    ("SELECT ISNULL(CAST(NULL AS varchar(3)), 'unknown') AS v", "'unk'"),
    ("SELECT ISNULL(UPPER(CAST(NULL AS varchar(3))), 'unknown') AS v", "'unk'")])
def test_the_default_of_a_replaced_text_keeps_its_length(text, default):
    check(text, (default, default))


@pytest.mark.parametrize("expression, name", [
    ("SUBSTRING(s, 1, 3)", "varchar(3)"), ("SUBSTRING(s, 5, 50)", "varchar(20)"), ("SUBSTRING(c, 1, 2)", "varchar(2)"),
    ("SUBSTRING(n, 1, 2)", "nvarchar(2)"), ("SUBSTRING(x, 1, 2)", "varchar(max)"),
    ("SUBSTRING(s, 1, i)", "varchar(20)")])
def test_substring_with_a_constant_count_has_its_length(expression, name):
    assert type_of(expression) == name


def test_the_default_of_a_substring_is_cut_at_its_constant_count():
    check("SELECT ISNULL(SUBSTRING(sku, 1, 3), 'none') AS v FROM products", ("'non')", "'non')"))
    check("SELECT ISNULL(SUBSTRING(sku, 1, 3), 'n/a') AS v FROM products", ("'n/a')", "'n/a')"))


@pytest.mark.parametrize("first, default, longer", [
    ("REPLICATE('x', -1)", "'U'", "'Un'"), ("REPLICATE(sku, 0)", "'U'", "'Un'"),
    ("STUFF('abc', 9, 1, 'x')", "'o'", "'out of range'"), ("STUFF('abc', 0, 1, 'x')", "'o'", "'out'"),
    ("STUFF('abc', 2, 9, 'xy')", "'out'", "'out '"), ("STUFF('abc', LEN(sku), 1, 'xy')", "'none'", "'none '"),
    ("STUFF('abc', 1, LEN(sku), 'xy')", "'12345'", "'123456'"), ("STUFF('abc', 1, 1, '')", "'no'", "'non'"),
    ("REPLICATE(STUFF('abc', LEN(sku), 1, 'x'), 2)", "'123456'", "'1234567'"),
    ("CASE WHEN product_id > 5 THEN STUFF('abc', 1, 1, '') END", "'no'", "'non'"),
    ("STUFF('abc', 1, 1, '') + 'xy'", "'none'", "'none '")])
def test_a_first_text_of_unmeasured_length_refuses_a_longer_default(first, default, longer):
    for target in ("oracle", "postgres"):
        assert default in sql_of("SELECT ISNULL(%s, %s) AS v FROM products" % (first, default), target)
        found = translate("SELECT ISNULL(%s, %s) AS v FROM products" % (first, longer), target)
        assert not found.ok and "is not measured" in found.refusal.message


@pytest.mark.parametrize("expression, name", [
    ("REPLICATE(s, 3)", "varchar(60)"), ("REPLICATE(n, 3)", "nvarchar(60)"), ("REPLICATE('x', 3)", "varchar(3)"),
    ("REPLICATE(s, 500)", "varchar(8000)"), ("STUFF(s, 1, 1, 'zz')", "varchar(21)"),
    ("STUFF(s, 2, 0, 'zz')", "varchar(22)"), ("STUFF(s, 1, 1, N'z')", "nvarchar(20)"),
    ("STUFF(s, 1, 20, '')", "varchar(1)"), ("STUFF(x, 1, 1, 'z')", "varchar(max)"), ("LEFT(s, i)", "varchar(20)")])
def test_replicate_and_stuff_with_literal_numbers_have_their_length(expression, name):
    assert type_of(expression) == name


@pytest.mark.parametrize("text, default", [
    ("DECLARE @s varchar(5) = 'a'; SELECT ISNULL(NULLIF(REPLICATE(@s, 2), 'aa'), 'hello') AS v", "'hello'"),
    ("DECLARE @s nvarchar(5) = N'a'; SELECT ISNULL(NULLIF(REPLICATE(@s, 2), N'aa'), N'hello') AS v", "'hello'"),
    ("DECLARE @s varchar(2) = 'a'; SELECT ISNULL(NULLIF(REPLICATE(@s, 2), 'aa'), 'hello') AS v", "'hell'"),
    ("DECLARE @t varchar(100) = ''; SELECT ISNULL(STUFF(@t, 1, 1, ''), 'None') AS v", "'None'"),
    ("DECLARE @t varchar(3) = ''; SELECT ISNULL(STUFF(sku, 1, 30, @t), 'None') AS v FROM products", "'Non'"),
    ("DECLARE @s varchar(5) = 'a'; SELECT LAG(REPLICATE(@s, 2), 1, 'first') OVER (ORDER BY product_id) AS v "
     "FROM products", "'first'"),
    ("DECLARE @s varchar(5) = 'a'; SELECT ISNULL(NULLIF(SUBSTRING(@s, 1, 5), 'a'), 'hello') AS v", "'hello'"),
    ("DECLARE @t varchar(100) = ',a,b'; SELECT ISNULL(CASE WHEN product_id = 1 THEN STUFF(@t, 1, 1, '') END, "
     "'(none)') AS v FROM products", "'(none)'"),
    ("DECLARE @s varchar(5) = 'a'; SELECT ISNULL(CASE WHEN product_id = 1 THEN @s END, 'hello you') AS v FROM products",
     "'hello'"),
    ("DECLARE @s varchar(5) = 'a'; SELECT ISNULL(u.v, 'hello you') AS v FROM (SELECT @s AS v UNION ALL SELECT NULL) u",
     "'hello'"),
    ("DECLARE @d varchar(100) = 'no'; SELECT ISNULL(STUFF('abc', 1, 1, ''), @d) AS v", "'no'")])
def test_the_text_of_a_variable_has_its_declared_length(text, default):
    check(text, (default + ")", default + ")") if " OVER " not in text else (default, default))


@pytest.mark.parametrize("first, default", [
    ("CASE WHEN 1 = 0 THEN 'x' ELSE CAST(NULL AS varchar(10)) END", "'hello'"),
    ("CASE WHEN 1 = 0 THEN 'x' ELSE CAST(NULL AS varchar(3)) END", "'hel'"),
    ("CASE WHEN 1 = 0 THEN 'x' ELSE NULL END", "'h'"), ("COALESCE(@n, 'x')", "'hello'"),
    ("IIF(1 = 0, 'x', CAST(NULL AS varchar(10)))", "'hello'"),
    ("(SELECT MAX(u.v) FROM (SELECT 'x' AS v UNION ALL SELECT CAST(NULL AS varchar(10))) u)", "'hello'")])
def test_a_typed_null_counts_in_the_length_of_the_first_text(first, default):
    text = "DECLARE @n varchar(10); SELECT ISNULL(%s, 'hello') AS v" % first
    for target in ("oracle", "postgres"):
        assert re.search(r", %s\) AS \"?v" % default, sql_of(text, target))


def test_the_bytes_of_a_replaced_text_count_a_unicode_argument():
    for function in ("REPLACE('abc', 'b', N'x')", "REPLACE('abc', N'b', 'x')", "STUFF('abc', 2, 1, N'x')",
                     "TRANSLATE('abc', 'b', N'x')"):
        check("SELECT DATALENGTH(%s) AS a" % function, ("(2 * LENGTH2(", "(2 * (LENGTH("))
    check("SELECT DATALENGTH(STUFF('abc', 2, 1, 'x')) AS a, DATALENGTH(TRANSLATE('abc', 'b', 'x')) AS b",
          ("LENGTH(TRANSLATE('abc', 'bB', 'xx')) AS \"b\"", "LENGTH(TRANSLATE('abc', 'bB', 'xx')) AS b"))
    for target in ("oracle", "postgres"):
        found = translate("SELECT DATALENGTH(TRANSLATE('abc', N'b', 'x')) AS a", target)
        assert not found.ok and "is not measured" in found.refusal.message


@pytest.mark.parametrize("expression, name", [
    ("REPLACE(s, 'a', N'x')", "nvarchar(20)"), ("REPLACE(s, N'a', 'x')", "nvarchar(20)"),
    ("REPLACE(s, 'a', n)", "nvarchar(20)"), ("REPLACE(x, 'a', N'x')", "nvarchar(max)"),
    ("REPLACE(s, 'a', 'x')", "varchar(20)"), ("STUFF(s, 1, i, N'x')", "nvarchar(20)"),
    ("TRANSLATE(s, 'a', N'x')", "nvarchar(20)")])
def test_replace_stuff_and_translate_are_unicode_when_one_argument_is(expression, name):
    assert type_of(expression) == name


@pytest.mark.parametrize("expression, name", [
    ("CAST(s AS varchar)", "varchar(30)"), ("TRY_CAST(i AS nvarchar)", "nvarchar(30)"),
    ("CONVERT(char, i)", "char(30)"), ("TRY_CONVERT(nchar, i)", "nchar(30)"), ("CAST(s AS varchar(5))", "varchar(5)")])
def test_a_character_cast_without_a_length_has_30(expression, name):
    assert type_of(expression) == name


@pytest.mark.parametrize("text, needles", [
    ("SELECT ISNULL(CAST(NULL AS varchar), 'abcdefghijklmnopqrstuvwxyz1234567890') AS v",
     ("'abcdefghijklmnopqrstuvwxyz1234'", "'abcdefghijklmnopqrstuvwxyz1234'")),
    ("SELECT t.c + '|' AS v FROM (SELECT CAST('ab' AS char) AS c) t", ("t.c || '|'", "RPAD(CAST(t.c AS TEXT), 30)"))])
def test_a_character_cast_without_a_length_cuts_and_pads_at_30(text, needles):
    check(text, needles)


@pytest.mark.parametrize("comparison, needles", [
    ("credit_limit = '$1,500.25'", ("CREDIT_LIMIT = 1500.2500", "credit_limit = 1500.2500")),
    ("credit_limit = ' + 5 '", ("CREDIT_LIMIT = 5.0000", "credit_limit = 5.0000")),
    ("credit_limit = ''", ("CREDIT_LIMIT = 0.0000", "credit_limit = 0.0000"))])
def test_a_text_reads_as_a_number_with_the_sql_server_grammar(comparison, needles):
    check("SELECT customer_id FROM customers WHERE " + comparison, needles, "select")


@pytest.mark.parametrize("text", ["N'\uff11'", "N'\u30001'", "N'\u0663'", "'\t1.5'", "'1e3'", "'(5)'"])
@pytest.mark.parametrize("target", ["oracle", "postgres"])
def test_a_text_that_sql_server_does_not_read_as_a_number_is_refused(text, target):
    for expression in ("CAST(x.v AS money) = %s", "CAST(x.v AS decimal(12,2)) = %s"):
        found = translate("SELECT 1 AS a FROM (SELECT 1 AS v) x WHERE " + expression % text, target)
        assert not found.ok


@pytest.mark.parametrize("text, star", [
    ("SELECT ISNULL(status, 30000000000) AS v FROM orders", False),
    ("SELECT LAG(status, 1, 30000000000) OVER (ORDER BY order_id) AS v FROM orders", False),
    ("DECLARE @b bigint = 30000; SELECT ISNULL(CAST(NULL AS varchar(3)), @b) AS v", False),
    ("SELECT ISNULL(CAST(NULL AS nvarchar(3)), 30000) AS v", False),
    ("SELECT ISNULL(CAST(NULL AS varchar(3)), 30000) AS v", True),
    ("DECLARE @n int = 30000; SELECT ISNULL(CAST(NULL AS varchar(3)), @n) AS v", True)])
@pytest.mark.parametrize("target", ["oracle", "postgres"])
def test_only_an_int_that_is_too_long_for_a_varchar_gives_a_star(text, star, target):
    found = sql_of(text, target, "select")
    assert ("'*'" in found, OVERFLOW[target] in found) == (star, not star)


def test_an_int_row_of_a_money_union_has_the_range_of_money():
    check("SELECT CAST(1 AS smallmoney) AS v UNION ALL SELECT 300000", (OVERFLOW["oracle"], OVERFLOW["postgres"]))
    check("SELECT CAST(1 AS money) AS v UNION ALL SELECT CAST(9223372036854775807 AS bigint)",
          ("BETWEEN -922337203685477.5808 AND 922337203685477.5807",) * 2)
    check("SELECT CAST(1 AS smallmoney) AS v UNION ALL SELECT 5",
          ("UNION ALL SELECT 5 FROM DUAL", "UNION ALL SELECT CAST(5 AS DECIMAL(10, 4))"))
    found = translate("SELECT CAST(1 AS smallmoney) AS v UNION ALL SELECT product_id FROM products", "oracle")
    assert not found.ok and "int to smallmoney" in found.refusal.message


def test_the_shorter_char_rows_of_a_set_operation_get_the_union_length():
    check("SELECT CAST('a' AS char(3)) AS v UNION ALL SELECT CAST('b' AS char(5))",
          ("CAST(CAST('a' AS CHAR(3 CHAR)) AS CHAR(5 CHAR))", "CAST(CAST('a' AS CHAR(3)) AS CHAR(5))"))
    check("SELECT v FROM (VALUES (CAST('a' AS char(3))), (CAST('b' AS char(5)))) t(v)",
          ("CAST(CAST('a' AS CHAR(3 CHAR)) AS CHAR(5 CHAR))", "CAST(CAST('a' AS CHAR(3)) AS CHAR(5))"))
    check("SELECT CAST('a' AS char(3)) AS v UNION ALL SELECT CAST('b' AS char(3))",
          ("SELECT CAST('a' AS CHAR(3 CHAR))", "SELECT CAST('a' AS CHAR(3)) AS v"))


@pytest.mark.parametrize("text, needles", [
    ("SELECT NULLIF(7, 2.0) / 2 AS v", ("TRUNC(NULLIF(7, 2.0) / 2)", "CASE WHEN 7 = 2.0 THEN NULL ELSE 7 END / 2")),
    ("SELECT 100 / NULLIF(qty_on_hand, 0.0) AS v FROM products",
     ("TRUNC(100 / NULLIF(QTY_ON_HAND, 0.0))", "100 / CASE WHEN qty_on_hand = 0.0 THEN NULL ELSE qty_on_hand END")),
    ("SELECT NULLIF(unit_price, 0e0) / 3 AS v FROM products",
     ("TRUNC(NULLIF(UNIT_PRICE, 0e0D) / 3, 6)", "THEN NULL ELSE unit_price END * 1000000, 3)")),
    ("SELECT NULLIF(qty_on_hand, 0) AS v FROM products", ("NULLIF(QTY_ON_HAND, 0)", "NULLIF(qty_on_hand, 0)")),
    ("SELECT NULLIF(unit_price, 0) AS v FROM products", ("NULLIF(UNIT_PRICE, 0)", "NULLIF(unit_price, 0)"))])
def test_nullif_keeps_the_type_of_its_first_value(text, needles):
    check(text, needles)


NULL_VARIABLES = "DECLARE @s varchar(10), @n int, @b bit; "


@pytest.mark.parametrize("text, needles", [
    ("SELECT order_id FROM orders WHERE @s IS NULL OR order_id = @s",
     ("ORDER_ID = CAST(NULL AS NUMBER(10))", "order_id = CAST(NULL AS INT)")),
    ("SELECT order_id FROM orders WHERE order_date >= @s",
     ("ORDER_DATE >= CAST(CAST(NULL AS DATE) AS TIMESTAMP(3))",
      "order_date >= CAST(CAST(NULL AS TIMESTAMP) AS TIMESTAMP(3))")),
    ("SELECT order_id FROM orders WHERE order_id IN (@s, 5)",
     ("IN (CAST(NULL AS NUMBER(10)), 5)", "IN (CAST(NULL AS INT), 5)")),
    ("SELECT order_id FROM orders WHERE order_id BETWEEN @s AND 5",
     ("BETWEEN CAST(NULL AS NUMBER(10)) AND 5", "BETWEEN CAST(NULL AS INT) AND 5")),
    ("SELECT COALESCE(@s, order_id) AS v FROM orders",
     ("COALESCE(CAST(NULL AS NUMBER(10)), ORDER_ID)", "COALESCE(CAST(NULL AS INT), order_id)")),
    ("SELECT ISNULL(order_id, @s) AS v FROM orders",
     ("COALESCE(ORDER_ID, CAST(NULL AS NUMBER(10)))", "COALESCE(order_id, CAST(NULL AS INT))")),
    ("SELECT IIF(1 = 1, @s, 5) AS v", ("THEN CAST(NULL AS NUMBER(10)) ELSE 5", "THEN CAST(NULL AS INT) ELSE 5")),
    ("SELECT CASE WHEN order_id = 1 THEN @n ELSE order_date END AS v FROM orders",
     ("THEN CAST(CAST(NULL AS DATE) AS TIMESTAMP(3))", "THEN CAST(CAST(NULL AS TIMESTAMP) AS TIMESTAMP(3))")),
    ("SELECT is_active AS v FROM customers UNION ALL SELECT @s",
     ("UNION ALL SELECT CAST(NULL AS NUMBER(1))", "UNION ALL SELECT CAST(NULL AS BOOLEAN)")),
    ("SELECT v FROM (VALUES (@s), (5)) t(v)",
     ("SELECT CAST(NULL AS NUMBER(10)) AS v", "VALUES (CAST(NULL AS INT)), (5)")),
    ("SELECT CASE WHEN order_id = 1 THEN @n ELSE 1.5 END AS v FROM orders",
     ("THEN CAST(NULL AS INT) ELSE 1.5", "THEN CAST(NULL AS INT) ELSE 1.5"))])
def test_a_typed_null_takes_the_type_of_the_other_family(text, needles):
    check(NULL_VARIABLES + text, needles, "select")


@pytest.mark.parametrize("text, message", [
    ("SELECT order_id FROM orders WHERE order_date > CAST(NULL AS time)", "Msg 402"),
    ("SELECT COALESCE(CAST(NULL AS int), CAST(order_date AS date)) AS v FROM orders", "Msg 529")])
@pytest.mark.parametrize("target", ["oracle", "postgres"])
def test_a_typed_null_of_an_incompatible_type_is_refused(text, message, target):
    found = translate(text, target, "select")
    assert not found.ok and message in found.refusal.message


@pytest.mark.parametrize("first, second", [
    ("int", "date"), ("int", "datetime2"), ("int", "time"), ("decimal(5,2)", "date"), ("bit", "date"),
    ("uniqueidentifier", "date"), ("uniqueidentifier", "int")])
@pytest.mark.parametrize("target", ["oracle", "postgres"])
def test_a_typed_null_of_an_incompatible_type_in_a_set_operation_is_refused(first, second, target):
    value = {"date": "'20240229'", "datetime2": "'20240229'", "time": "'12:00'", "int": "'1'"}[second]
    for form in ("SELECT CAST(NULL AS {0}) AS v UNION ALL SELECT CAST({2} AS {1})",
                 "SELECT CAST({2} AS {1}) AS v EXCEPT SELECT CAST(NULL AS {0})",
                 "SELECT v FROM (VALUES (CAST(NULL AS {0})), (CAST({2} AS {1}))) t(v)"):
        found = translate(form.format(first, second, value), target)
        assert not found.ok and "Msg 529" in found.refusal.message, (form, found.sql)


@pytest.mark.parametrize("text", [
    "SELECT ISNULL('a', {}) AS v", "SELECT COALESCE(CAST('20240101' AS datetime), {}) AS v",
    "SELECT LAG('a', 1, {}) OVER (ORDER BY order_id) AS v FROM orders",
    "SELECT CAST('20240101' AS datetime) AS v UNION ALL SELECT {}"])
@pytest.mark.parametrize("value", [
    "CAST(CAST(NULL AS date) AS int)", "CAST(CAST(CAST(NULL AS date) AS int) AS bigint)",
    "CAST((CAST(NULL AS uniqueidentifier)) AS int)", "CAST(@d AS int)"])
@pytest.mark.parametrize("target", ["oracle", "postgres"])
def test_a_typed_null_of_a_cast_that_sql_server_rejects_is_refused(text, value, target):
    found = translate("DECLARE @d date; " + text.format(value), target, "select")
    assert not found.ok and "Msg 529" in found.refusal.message, found.sql


def test_a_typed_null_of_permitted_casts_takes_the_type_of_the_other_family():
    check("SELECT ISNULL('a', CAST(CAST(NULL AS int) AS bigint)) AS v",
          ("CAST(NULL AS VARCHAR2(1 CHAR))", "CAST(NULL AS VARCHAR(1))"))
    check("SELECT CAST(NULL AS int) AS v UNION ALL SELECT CAST('20240229' AS datetime)",
          ("CAST(CAST(NULL AS DATE) AS TIMESTAMP(3))", "CAST(CAST(NULL AS TIMESTAMP) AS TIMESTAMP(3))"))


def test_between_converts_the_bound_beside_a_datetime2_bound():
    text = "SELECT order_id FROM orders WHERE order_date BETWEEN ordered_at AND %s"
    for target in ("oracle", "postgres"):
        name = "ORDER_NO" if target == "oracle" else "order_no"
        found = sql_of(text % "order_no", target, "select")
        assert "<= " + name not in found and "AND " + name not in found and "TRIM(%s)" % name in found
        for bound, message in (("45400", "int to datetime"), ("CAST('10:00' AS time)", "Msg 402")):
            refused = translate(text % bound, target, "select")
            assert not refused.ok and message in refused.refusal.message
    check(text % "'2024-03-31'", ("BETWEEN ORDERED_AT AND DATE '2024-03-31'",
                                 "order_date <= TIMESTAMP '2024-03-31 00:00:00'"), "select")


@pytest.mark.parametrize("target", ["oracle", "postgres"])
def test_a_set_operation_of_binary_and_a_number_is_refused(target):
    for text in ("SELECT 0x01 AS v UNION ALL SELECT 5", "SELECT v FROM (VALUES (0x01), (5)) t(v)"):
        found = translate(text, target)
        assert not found.ok and "of the families int, other" in found.refusal.message
    assert translate("SELECT 0x01 AS v UNION ALL SELECT 0x02", target).ok


@pytest.mark.parametrize("text, needle", [
    ("SELECT NULL AS v UNION ALL SELECT NULL UNION ALL SELECT 1",
     "SELECT CAST(NULL AS INT) AS v UNION ALL SELECT NULL"),
    ("SELECT NULL AS v UNION SELECT NULL UNION SELECT order_date FROM orders",
     "SELECT CAST(CAST(NULL AS TIMESTAMP) AS TIMESTAMP(3)) AS v UNION SELECT NULL"),
    ("SELECT 1 AS v UNION ALL (SELECT NULL UNION ALL SELECT NULL)", "(SELECT CAST(NULL AS INT) UNION ALL SELECT NULL)"),
    ("SELECT NULL AS v UNION ALL SELECT NULL UNION ALL SELECT is_active FROM customers",
     "SELECT CAST(NULL AS BOOLEAN) AS v UNION ALL SELECT NULL"),
    ("SELECT NULL AS v UNION ALL SELECT NULL UNION ALL SELECT 'x'", "SELECT NULL AS v UNION ALL SELECT NULL"),
    ("SELECT NULL AS v UNION ALL SELECT 1 UNION ALL SELECT NULL", "SELECT NULL AS v UNION ALL SELECT 1")])
def test_two_null_branches_have_the_type_of_the_union_on_postgres(text, needle):
    assert needle in sql_of(text, "postgres", "select")
    assert "CAST" not in sql_of(text, "oracle", "select")


@pytest.mark.parametrize("text, inner", [
    ("SELECT 1 AS id, NULL AS v UNION ALL SELECT 2, NULL UNION ALL SELECT 3, is_active FROM customers ORDER BY id",
     "SELECT 1 AS id, NULL AS v FROM DUAL UNION ALL SELECT 2, NULL FROM DUAL UNION ALL SELECT 3, IS_ACTIVE"),
    ("SELECT 1 AS id, NULL AS v UNION ALL SELECT 2, NULL UNION ALL SELECT 3, order_date FROM orders ORDER BY id",
     "SELECT 1 AS id, NULL AS v FROM DUAL UNION ALL SELECT 2, NULL FROM DUAL UNION ALL SELECT 3, ORDER_DATE")])
def test_a_sorted_set_operation_that_begins_with_two_nulls_is_a_derived_table_on_oracle(text, inner):
    found = sql_of(text, "oracle", "select")
    assert found.startswith('SELECT u_.id AS "id", u_.v AS "v" FROM (%s' % inner)
    assert found.endswith(") u_ ORDER BY u_.id NULLS FIRST")
    assert "u_" not in sql_of(text, "postgres", "select")


@pytest.mark.parametrize("text", [
    "SELECT 1 AS id, NULL AS v UNION ALL SELECT 2, NULL UNION ALL SELECT 3, is_active FROM customers",
    "SELECT 1 AS id, NULL AS v UNION ALL SELECT 3, 5 UNION ALL SELECT 2, NULL ORDER BY id",
    "SELECT 1 AS id, NULL AS v UNION ALL SELECT 3, 5 ORDER BY id"])
def test_another_set_operation_with_a_null_keeps_its_form_on_oracle(text):
    assert "u_" not in sql_of(text, "oracle", "select")


@pytest.mark.parametrize("text, needle", [
    ("SELECT 1 AS a WHERE 1 NOT IN (SELECT NULL)", "IN (SELECT CAST(NULL AS INT))"),
    ("SELECT order_id FROM orders WHERE order_date > ANY (SELECT NULL)", "ANY (SELECT CAST(CAST(NULL AS TIMESTAMP)"),
    ("SELECT customer_id FROM customers WHERE is_active IN (SELECT NULL)", "IN (SELECT CAST(NULL AS BOOLEAN))"),
    ("SELECT ISNULL((SELECT NULL), 0) AS v", "COALESCE((SELECT CAST(NULL AS INT)), 0)"),
    ("SELECT (SELECT NULL) + 1 AS v", "(SELECT CAST(NULL AS INT)) + 1"),
    ("SELECT ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) + 1 AS v FROM orders", "ORDER BY (SELECT NULL)")])
def test_a_subquery_of_an_untyped_null_has_a_type_on_postgres(text, needle):
    assert needle in sql_of(text, "postgres", "select")


@pytest.mark.parametrize("text, needles", [
    ("SELECT ISNULL((SELECT NULL), 2.9) + 1 AS v",
     ("COALESCE((SELECT CAST(NULL AS NUMBER(10)) FROM DUAL), 2) + 1", "COALESCE((SELECT CAST(NULL AS INT)), 2) + 1")),
    ("SELECT ISNULL((SELECT NULL), 5.0) / 2 AS v",
     ("TRUNC(COALESCE((SELECT CAST(NULL AS NUMBER(10)) FROM DUAL), 5) / 2)",
      "SELECT COALESCE((SELECT CAST(NULL AS INT)), 5) / 2 AS v")),
    ("SELECT ISNULL(ISNULL((SELECT NULL), 5), 7) / 2 AS v",
     ("TRUNC(COALESCE(COALESCE((SELECT CAST(NULL AS NUMBER(10)) FROM DUAL), 5), 7) / 2)",
      "SELECT COALESCE(COALESCE((SELECT CAST(NULL AS INT)), 5), 7) / 2 AS v")),
    ("SELECT -ISNULL((SELECT NULL), 2.9) AS v",
     ("-COALESCE((SELECT CAST(NULL AS NUMBER(10)) FROM DUAL), 2)", "-COALESCE((SELECT CAST(NULL AS INT)), 2)")),
    ("SELECT ISNULL((SELECT NULL), 2.9) + order_id AS v FROM orders",
     ("COALESCE((SELECT CAST(NULL AS NUMBER(10)) FROM DUAL), 2) + ORDER_ID",
      "COALESCE((SELECT CAST(NULL AS INT)), 2) + order_id")),
    ("SELECT SUM(ISNULL((SELECT NULL), total_amount)) AS v FROM orders",
     ("COALESCE((SELECT CAST(NULL AS NUMBER(10)) FROM DUAL), CASE WHEN",
      "COALESCE((SELECT CAST(NULL AS INT)), CAST("))])
def test_isnull_of_a_subquery_of_an_untyped_null_is_an_int_in_an_expression(text, needles):
    check(text, needles, "select")


def test_parentheses_around_the_anchor_of_a_recursive_query_keep_its_type():
    check("WITH r AS (((SELECT 7 AS n)) UNION ALL SELECT n - 1 FROM r WHERE n > 5) SELECT n / 2 AS v FROM r",
          ("TRUNC(n / 2)", "SELECT n / 2 AS v"))


def test_a_values_column_of_only_null_beside_a_number_is_refused_on_postgres():
    found = translate("SELECT ISNULL(v.a, 0) AS r FROM (VALUES (1, NULL), (2, NULL)) v(id, a)", "postgres")
    assert not found.ok and "is not known here" in found.refusal.message
    assert translate("SELECT ISNULL(v.a, 0) AS r FROM (VALUES (1, NULL), (2, 3)) v(id, a)", "postgres").ok


def test_a_derived_column_of_only_null_is_an_int():
    check("SELECT t.a + 1 AS r FROM (SELECT NULL AS a) t", ("CAST(NULL AS NUMBER(10)) AS a", "CAST(NULL AS INT) AS a"))
    check("SELECT ISNULL(t.a, '5') AS r FROM (SELECT NULL AS a) t",
          ("CASE WHEN t.a IS NULL THEN '5' END", "CASE WHEN t.a IS NULL THEN '5' END"))


@pytest.mark.parametrize("expression, name", [
    ("LEN(x)", "bigint"), ("LEN(s)", "int"), ("LEN('abc')", "int"), ("CHARINDEX('a', x)", "bigint"),
    ("CHARINDEX(x, s)", "int"), ("DATALENGTH(x)", "bigint"), ("PATINDEX('%a%', s)", "int")])
def test_the_length_of_a_max_text_is_bigint(expression, name):
    assert type_of(expression) == name


@pytest.mark.parametrize("expression, name", [
    ("REPLICATE(s, 500) + s", "varchar(8000)"), ("CAST(s AS varchar(8000)) + s", "varchar(8000)"),
    ("CAST(s AS varchar(5000)) + CAST(s AS varchar(2000))", "varchar(7000)"),
    ("CAST(s AS nvarchar(4000)) + s", "nvarchar(4000)"), ("CAST(s AS varchar(5000)) + n", "nvarchar(4000)"),
    ("CONCAT(CAST(s AS varchar(8000)), i)", "varchar(8000)"),
    ("CONCAT(CAST(s AS nvarchar(4000)), n, i)", "nvarchar(4000)"),
    ("CONCAT_WS(',', CAST(s AS varchar(8000)), s)", "varchar(8000)"), ("s + x", "varchar(max)"),
    ("s + LEFT(x, 3)", "varchar(max)"), ("RIGHT(x, 3) + n", "nvarchar(max)"), ("LEFT(s, 3) + 'a'", "varchar(4)"),
    ("CONCAT(n, x)", "nvarchar(max)"), ("LEN(CAST(s AS varchar(8000)) + s)", "int"), ("LEN(s + x)", "bigint"),
    ("CHARINDEX('a', CAST(s AS nvarchar(4000)) + n)", "int"), ("DATALENGTH(CAST(s AS varchar(8000)) + s)", "int")])
def test_a_long_concatenation_is_max_only_with_a_max_operand(expression, name):
    assert type_of(expression) == name


LONG = "CAST(sku AS varchar(4000)) + CAST(sku AS varchar(4000)) + sku"


def test_the_length_and_the_repetition_of_a_long_concatenation():
    check("SELECT DATALENGTH(LEN(%s)) AS v FROM products" % LONG, ("ELSE 4 END", "ELSE 4 END"))
    check("SELECT LEN(%s) * 2000000000 AS v FROM products" % LONG,
          ("BETWEEN -2147483648 AND 2147483647", "* 2000000000"))
    text = "SELECT REPLICATE(CAST(sku AS nvarchar(4000)) + sku, 3) AS v FROM products"
    assert re.search(r"LEFT\(REPEAT\(LEFT\(.*, 4000\), 3\), 4000\) AS v", sql_of(text, "postgres"))


@pytest.mark.parametrize("target", ["oracle", "postgres"])
@pytest.mark.parametrize("form", [
    "CAST({0} AS varchar(max))", "CAST({0} AS varchar(10))", "CONVERT(nvarchar(20), {0})", "CAST({0} AS int)",
    "CAST({0} AS date)", "CASE WHEN {0} = 5 THEN 1 END", "ISNULL({0}, product_id)", "ISNULL({0}, N'x')",
    "ISNULL({0}, CAST(sku AS varchar(max)))", "ISNULL(sku, {0})", "LAG({0}, 1, GETDATE()) OVER (ORDER BY product_id)",
    "COALESCE({0}, N'x')", "ISNULL(CONCAT({0}, 5), 1.5)"])
def test_a_long_concatenation_converts_as_a_max_text_does(form, target):
    long = "CONCAT(sku, REPLICATE(sku, 2), sku, " + ", ".join(["CAST(sku AS varchar(4000))"] * 3) + ")"
    found = translate("SELECT %s AS v FROM products" % form.format(long), target)
    assert found.ok, found.refusal


def test_the_second_value_of_isnull_is_cut_at_the_length_of_a_long_concatenation():
    text = "SELECT ISNULL(CONCAT(%s), CAST(sku AS varchar(max))) AS v FROM products" % ", ".join(
        ["CAST(sku AS varchar(4000))"] * 3)
    assert "CAST(CAST(sku AS TEXT) AS VARCHAR(8000))) AS v" in sql_of(text, "postgres")


MAX_TEXT = "CAST(sku AS varchar(max))"


@pytest.mark.parametrize("text, needle", [
    ("SELECT ISNULL(REPLICATE(sku, 300), {1}) AS v FROM products", "SUBSTR(TO_CLOB(SKU), 1, 8000)) AS"),
    ("SELECT ISNULL({0}, {1}) AS v FROM products", "SUBSTR(TO_CLOB(SKU), 1, 8000)) AS"),
    ("SELECT ISNULL(CAST(sku AS varchar(4000)) + 'x', {1}) AS v FROM products", "SUBSTR(TO_CLOB(SKU), 1, 4001)) AS"),
    ("SELECT CAST(ISNULL({0}, {1}) AS varchar(10)) AS v FROM products", "SUBSTR(TO_CLOB(SKU), 1, 8000)), 10, 1) AS"),
    ("SELECT DISTINCT q.v FROM (SELECT ISNULL({0}, {1}) AS v FROM products) q", "SELECT MIN(TO_CHAR(q.v))"),
    ("SELECT COALESCE({0}, {1}) AS v FROM products", "TO_CLOB(SKU)) AS")])
def test_a_long_isnull_with_a_max_value_is_a_lob_on_oracle(text, needle):
    found = sql_of(text.format(LONG, MAX_TEXT), "oracle").replace("( ", "(").replace(" )", ")")
    assert "COALESCE(TO_CLOB(" in found and needle in found, found


@pytest.mark.parametrize("item, written", [
    ("ISNULL(v, c)", "COALESCE(TO_CLOB(V), SUBSTR(C, 1, 8000))"),
    ("ISNULL(v, n)", "COALESCE(TO_NCLOB(V), SUBSTR(N, 1, 8000))"),
    ("ISNULL(w, v)", "COALESCE(W, SUBSTR(V, 1, 5000))"), ("ISNULL(v, w)", "COALESCE(V, W)"),
    ("ISNULL(s, c)", "COALESCE(S, DBMS_LOB.SUBSTR(C, 20, 1))"), ("COALESCE(v, c)", "COALESCE(TO_CLOB(V), C)"),
    ("CAST(c AS varchar(5000))", "DBMS_LOB.SUBSTR(C, 5000, 1)")])
def test_the_second_value_of_a_long_isnull_is_cut_at_the_first_length_on_oracle(item, written):
    types = {"V": "VARCHAR2(8000)", "W": "VARCHAR2(5000)", "S": "VARCHAR2(20 CHAR)", "C": "CLOB", "N": "NCLOB"}
    columns = [{"name": name, "data_type": dtype} for name, dtype in types.items()]
    found = tsql_schema.build({"kind": "oracle", "home": "HOME", "account": "APP", "objects": [
        {"name": "T", "owner": "APP", "columns": columns}]})
    result = tsql.translate("SELECT %s AS r FROM t" % item, tsql.Context("oracle", "read", found))
    assert " ".join(result.sql.split()) == 'SELECT %s AS "r" FROM T' % written


@pytest.mark.parametrize("call", ["LAG", "LEAD"])
def test_a_long_window_text_with_a_max_default_is_refused(call):
    text = "SELECT %s(%s, 1, %s) OVER (ORDER BY product_id) AS v FROM products"
    long = "CAST(sku AS varchar(4000)) + CAST(sku AS varchar(4000))"
    copies = "REPLICATE(CAST('ab' AS varchar(max)), 3000)"
    for default in (MAX_TEXT, copies):
        found = translate(text % (call, long, default), "oracle").refusal
        assert found.id == "R25" and "default of %s converted to varchar(8000)" % call in found.message
        assert translate(text % (call, "sku", default), "oracle").ok
    assert translate(text % (call, long, "'x'"), "oracle").ok


def test_the_copies_of_a_max_text_are_a_lob_on_oracle():
    copies = "REPLICATE(CAST(%s AS %s(max)), 3000)"
    for value, dtype, clob in (("'ab'", "varchar", "TO_CLOB"), ("N'ab'", "nvarchar", "TO_NCLOB")):
        text = "SELECT ISNULL(CAST(sku AS varchar(4000)) + sku, %s) AS v FROM products"
        found = sql_of(text % (copies % (value, dtype)), "oracle")
        assert "REGEXP_REPLACE(TO_CLOB(RPAD('x', 3000, 'x')), 'x', REPLACE(%s('ab')," % clob in found, found


def test_a_long_text_from_no_lob_is_no_lob_on_oracle():
    found = sql_of("SELECT DISTINCT REVERSE(d.v) AS r, %s AS s FROM (VALUES ('aB'), ('Ab')) AS d(v) CROSS JOIN products"
                   % LONG, "oracle")
    assert "TO_CHAR(" not in found and "TO_CLOB(" not in found


def test_a_cast_to_a_text_over_4000_characters_stays_refused():
    for target in ("oracle", "postgres"):
        found = translate("SELECT CAST(sku AS varchar(8000)) AS v FROM products", target)
        assert not found.ok and "to varchar(8000)" in found.refusal.message


def test_the_product_of_a_max_text_length_has_the_bigint_range_on_oracle():
    text = "SELECT LEN(CAST(sku AS %s)) * 2000000000 AS v FROM products"
    assert "BETWEEN -9223372036854775808 AND 9223372036854775807" in sql_of(text % "varchar(max)", "oracle")
    assert "BETWEEN -2147483648 AND 2147483647" in sql_of(text % "varchar(10)", "oracle")


BIT = "DECLARE @b bit = 1; SELECT %s AS v FROM customers"


@pytest.mark.parametrize("value, needle", [
    ("ISNULL(LAG(@b) OVER (ORDER BY customer_id), 0)", "LAG(1) OVER (ORDER BY customer_id NULLS FIRST), 0)"),
    ("ISNULL(LEAD(@b, 1, 0) OVER (ORDER BY customer_id), 0)",
     "LEAD(1, 1, 0) OVER (ORDER BY customer_id NULLS FIRST), 0)"),
    ("ISNULL(FIRST_VALUE(@b) RESPECT NULLS OVER (ORDER BY customer_id), 0)", "NULLS FIRST), 0)"),
    ("ISNULL(LAST_VALUE(@b) IGNORE NULLS OVER (ORDER BY customer_id), 0)", ", 0) AS v"),
    ("ISNULL(GREATEST(@b, @b), 0)", "COALESCE(GREATEST(1, 1), 0)"),
    ("ISNULL(LEAST(@b, NULL), 0)", "LEAST(1, NULL), 0)"),
    ("CASE WHEN LAG(@b) OVER (ORDER BY customer_id) = 1 THEN 2 END", "NULLS FIRST) = 1 THEN 2"),
    ("CASE WHEN LAG(@b) OVER (ORDER BY customer_id) = is_active THEN 2 END", "NULLS FIRST) AS BOOLEAN) = is_active"),
    ("CASE WHEN customer_id = 1 THEN GREATEST(@b, @b) ELSE is_active END", "THEN CAST(GREATEST(1, 1) AS BOOLEAN) ELSE"),
    ("ISNULL(IIF(customer_id > 1, @b, NULL), 0)", "THEN 1 ELSE NULL END, 0)"),
    ("ISNULL(CASE WHEN customer_id > 1 THEN ISNULL(@b, 0) END, 0)", "THEN COALESCE(1, 0) END, 0)"),
    ("ISNULL(LAG(is_active) OVER (ORDER BY customer_id), 0)", "NULLS FIRST), FALSE)"),
    ("ISNULL(IIF(customer_id > 1, is_active, NULL), 0)", "THEN is_active ELSE NULL END, FALSE)")])
def test_a_function_of_a_bit_variable_is_an_integer_on_postgres(value, needle):
    assert needle in sql_of(BIT % value, "postgres", "select")


@pytest.mark.parametrize("item", ["COALESCE(v, v)", "CASE WHEN v = 0 THEN v ELSE v END"])
def test_a_bit_variable_that_many_references_read_is_read_once_for_each_source(item, monkeypatch):
    reads, read = [], tsql_types._pg_derived_items
    monkeypatch.setattr(tsql_types, "_pg_derived_items", lambda column: reads.append(column) or read(column))

    def count(levels):
        reads.clear()
        steps = ", ".join("c%d AS (SELECT %s AS v FROM c%d)" % (i + 1, item, i) for i in range(levels))
        text = sql_of("DECLARE @b bit = 1; WITH c0 AS (SELECT @b AS v), %s SELECT v FROM c%d WHERE v = 1" % (
            steps, levels), "postgres", None)
        assert text.endswith("WHERE v = 1")
        return len(reads)
    assert count(10) < 5 * count(5)


def test_a_function_of_a_bit_variable_beside_a_bit_column_is_a_boolean_on_postgres():
    text = "DECLARE @b bit = 1; SELECT q.v FROM (SELECT LAG(@b) OVER (ORDER BY customer_id) AS v, is_active " \
           "FROM customers) q WHERE q.v = %s"
    assert sql_of(text % "1", "postgres", "select").endswith("WHERE q.v = 1")
    assert sql_of(text % "q.is_active", "postgres", "select").endswith("WHERE CAST(q.v AS BOOLEAN) = q.is_active")
    for value in ("GREATEST(@b, @b)", "NULLIF(@b, 0)"):
        text = "DECLARE @b bit = 1; UPDATE customers SET is_active = %s" % value
        assert re.search(r"SET is_active = CAST\(.* AS BOOLEAN\)$", sql_of(text, "postgres", "select", "write"))


@pytest.mark.parametrize("function", ["VAR", "VARP", "STDEVP"])
def test_the_variance_functions_are_float(function):
    assert type_of(function + "(i)") == "float"
    for target in ("oracle", "postgres"):
        assert translate("SELECT customer_id FROM customers GROUP BY customer_id HAVING %s(customer_id) > 1"
                         % function, target, "select").ok
    assert "TO_BINARY_DOUBLE('7')" in sql_of("SELECT ISNULL(%s(customer_id), '7') AS v FROM customers" % function,
                                             "oracle", "select")


@pytest.mark.parametrize("target", ["oracle", "postgres"])
def test_a_date_text_beside_a_date_value_is_converted(target):
    found = translate("SELECT CASE '2024-01-01' WHEN order_date THEN 1 END AS v FROM orders", target, "select")
    assert found.ok and "CASE '2024-01-01'" not in found.sql
    assert translate("SELECT order_id FROM orders WHERE order_date = '2024-01-01'", target, "select").ok


DATE_PAIRS = [
    "{} BETWEEN @a AND @b", "{} IN (@a, @b)", "{} BETWEEN COALESCE(CAST(NULL AS varchar(5)), @a) AND @b",
    "{} BETWEEN CAST('20240201' AS datetime2(0)) AND CAST('20240229' AS datetime2(3))",
    "{} BETWEEN @a AND SYSDATETIME()", "CASE {} WHEN @a THEN 1 WHEN @b THEN 2 ELSE 3 END = 3"]


@pytest.mark.parametrize("condition", DATE_PAIRS)
@pytest.mark.parametrize("text", ["'03/02/2024'", "N'03/02/2024'"])
@pytest.mark.parametrize("target", ["oracle", "postgres"])
def test_a_date_text_beside_two_lengths_of_one_date_type_is_converted(condition, text, target):
    found = sql_of("SET DATEFORMAT dmy; DECLARE @a datetime2(0) = '20240201', @b datetime2(3) = '20240229'; "
                   "SELECT 1 AS v WHERE " + condition.format(text), target)
    assert "03/02/2024" not in found and "TIMESTAMP '2024-02-03 00:00:00'" in found, found


@pytest.mark.parametrize("text", ["'03/02/2024'", "N'03/02/2024'"])
@pytest.mark.parametrize("target", ["oracle", "postgres"])
def test_a_date_text_that_the_date_literal_rule_leaves_is_refused(monkeypatch, text, target):
    monkeypatch.setattr(tsql_date_casts, "_date_partner", lambda values, rc: None)
    found = translate("SELECT 1 AS v WHERE %s IN (CAST('20240203' AS datetime2(0)))" % text, target)
    assert not found.ok and "stands beside a date or time value" in found.refusal.message


def test_the_steps_of_the_edge_pass_grow_with_the_length_of_an_in_list():
    def steps(count):
        calls = []
        text = "SELECT 1 AS a WHERE 1 IN (%s)" % ", ".join(map(str, range(count)))
        sys.setprofile(lambda frame, event, arg: calls.append(event) if event == "call"
                       and frame.f_code.co_filename == tsql_edges.__file__ else None)
        try:
            assert translate(text, "postgres", None).ok
        finally:
            sys.setprofile(None)
        return len(calls)

    assert steps(800) <= 4 * steps(200)


STARS = ["SELECT p.*, {} AS v FROM products p", "SELECT {} AS v, * FROM products", "SELECT p.*, {} AS v, o.* FROM products p "
         "CROSS JOIN (SELECT order_id FROM orders) o",
         "SELECT o.*, y.* FROM (SELECT order_id FROM orders) o CROSS JOIN (SELECT product_id, {} AS v FROM products) y"]


@pytest.mark.parametrize("target", ["oracle", "postgres"])
@pytest.mark.parametrize("star", STARS)
def test_an_item_beside_a_star_has_its_own_type(star, target):
    def value(expression, item):
        return sql_of("SELECT %s AS a FROM (%s) x" % (expression, star.format(item)), target, "query")
    assert {"oracle": "SELECT TRUNC(x.v / 2) AS", "postgres": "SELECT x.v / 2 AS"}[target] in value(
        "x.v / 2", "AVG(product_id) OVER ()")
    assert {"oracle": "TO_CHAR(x.v, 'FM9999990.000')", "postgres": "CAST(x.v AS DECIMAL(10, 3))"}[target] in value(
        "CAST(x.v AS varchar(20))", "ROUND(weight_kg, 1)")
    assert "UPPER(" in value("CASE WHEN x.v = 'AB' THEN 1 END", "LEFT(sku, 3)")


@pytest.mark.parametrize("target", ["oracle", "postgres"])
def test_an_item_beside_a_star_of_a_union_has_the_type_of_its_place(target):
    text = ("SELECT CASE WHEN x.v = '7' THEN 1 END AS a, x.v / 2 AS b FROM (SELECT *, 7 AS v FROM (SELECT sku, name "
            "FROM products) z UNION ALL SELECT sku, name, 2 FROM products) x")
    found = sql_of(text, target, "query")
    assert "WHEN x.v = 7" in found and {"oracle": "TRUNC(x.v / 2)", "postgres": " x.v / 2 AS b"}[target] in found


def test_a_random_item_beside_a_star_is_evaluated_once_on_oracle():
    for items in ("*", "product_id"):
        result = translate("SELECT CAST(x.r AS int) AS a FROM (SELECT %s, RAND() * 100 AS r FROM products) x" % items,
                           "oracle", "query")
        assert not result.ok and "random" in result.refusal.message


RANDOM_COLUMNS = "WITH x (a, b, c) AS (SELECT %s) SELECT %s AS v FROM x"
RANDOM_SOURCES = [
    ("*, RAND() * 100 FROM (SELECT product_id, sku FROM products) p", "c"),
    ("* FROM (SELECT product_id, RAND() * 100 AS r, sku FROM products) p", "b"),
    ("o.*, p.* FROM (SELECT order_id FROM orders) o CROSS JOIN (SELECT RAND() * 100 AS r, sku FROM products) p", "b"),
    ("* FROM (SELECT product_id, sku, RAND() * 100 AS r FROM products) p UNION ALL SELECT product_id, sku, 2.5E0 FROM products",
     "c")]


@pytest.mark.parametrize("source, random", RANDOM_SOURCES)
def test_the_random_column_of_a_star_is_found_by_its_place(source, random):
    for name in "abc":
        result = translate(RANDOM_COLUMNS % (source, "NULLIF(CAST(%s AS varchar(9)), 'q')" % name), "oracle", "query")
        assert result.ok == (name != random), (name, result.refusal)


@pytest.mark.parametrize("target", ["oracle", "postgres"])
@pytest.mark.parametrize("text", [
    "WITH t AS (SELECT p.*, 1 AS lvl FROM products p WHERE p.product_id = 1 UNION ALL SELECT p.*, t.lvl + 1 FROM "
    "products p JOIN t ON p.product_id = t.product_id + 1) SELECT t.product_id + 1 AS a FROM t",
    "WITH t AS (SELECT * FROM products WHERE product_id = 1 UNION ALL SELECT p.* FROM products p JOIN t ON "
    "p.product_id = t.product_id + 1) SELECT * FROM t"])
def test_a_member_of_a_recursive_cte_reads_the_star_of_its_anchor(text, target):
    assert "t.product_id + 1" in sql_of(text, target, "query").replace("PRODUCT_ID", "product_id")


def test_the_loader_and_the_import_give_the_same_conversion_table():
    assert tsql_convert.ALLOW_PROBLEM is None
    assert tsql_convert.load_allow() == tsql_convert.CONVERSIONS


def test_the_seed_command_needs_a_file_and_writes_a_table_that_the_loader_reads(tmp_path):
    tool = Path(__file__).resolve().parents[1] / "tools" / "tsql_convert_seed.py"
    assert subprocess.run([sys.executable, "-B", str(tool)], capture_output=True).returncode == 2
    out = tmp_path / "seed.py"
    assert subprocess.run([sys.executable, "-B", str(tool), "--out", str(out)], capture_output=True).returncode == 0
    assert set(tsql_convert.load_allow(out).values()) == set(tsql_convert.seed_conversions())


@pytest.mark.parametrize("text, message", [
    ("SELECT PARSENAME('a.b', 1) AS v", "PARSENAME has values of the types int, text, and its implicit conversions "
                                        "have no tested translation"),
    ("SELECT COALESCE((SELECT NULL), 'a') AS v", "converts it by its type in COALESCE (CAST"),
    ("SELECT id FROM w_matrix WHERE s_int = dbo.f(1)", "converts it by its type in the operator = (CAST"),
    ("SELECT id FROM w_matrix WHERE s_int BETWEEN dbo.f(1) AND 2", "converts it by its type in BETWEEN (CAST"),
    ("SELECT ISNULL(s_dtm, 1.5) AS v FROM w_matrix", "of numeric(2, 1) to datetime in ISNULL: this conversion has no "
                                                     "tested"),
    ("SELECT CASE WHEN s_int = 1 THEN s_int ELSE s_dtm END AS v FROM w_matrix", "of int to datetime in CASE: this "),
    ("SELECT IIF(s_int = 1, s_int, s_dtm) AS v FROM w_matrix", "of int to datetime in IIF: this conversion has no "),
    ("SELECT s_int FROM w_matrix UNION ALL SELECT s_dtm FROM w_matrix", "of int to datetime in UNION ALL: this "),
    ("SELECT s_int FROM w_matrix EXCEPT SELECT s_dtm FROM w_matrix", "of int to datetime in EXCEPT: this "),
    ("SELECT id FROM w_matrix WHERE s_dtm = CAST('10:00' AS time)", "are incompatible in the operator =: a time value"),
    ("SELECT id FROM w_matrix TABLESAMPLE (10 PERCENT)", ": TABLESAMPLE has no rule of the translator for "),
    ("SELECT value FROM GENERATE_SERIES(1, 5)", ": GENERATE_SERIES has no rule of the translator for "),
    ("SELECT 1 << 2 AS v", "the operator << has no translation ("),
    ("ALTER TABLE t_kv ADD CONSTRAINT pk PRIMARY KEY (k)", ": ADD CONSTRAINT pk PRIMARY KEY has no rule of the "),
    ("ALTER TABLE t_kv NOCHECK CONSTRAINT ALL", ": this statement has no translation.")])
def test_a_refusal_names_the_form_that_the_user_wrote(text, message):
    for target in ("oracle", "postgres"):
        result = translate(text, target, "dml", "write" if text.startswith("ALTER") else "read")
        assert not result.ok and result.refusal.id == "R25" and message in result.refusal.message, result.refusal
