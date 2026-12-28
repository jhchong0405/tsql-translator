"""The arithmetic, text +, bit comparison and number function rules: the SQL that translate() writes."""

import json
import re
from decimal import Decimal
from pathlib import Path

import pytest

from tsql_translator import tsql, tsql_schema
from tsql_translator.tsql_variable_folds import _round_half_away

CATALOGUES = json.loads((Path(__file__).resolve().parent / "tsql_corpus" / "schema_fixture.json").read_text(
    encoding="utf-8"))["catalogues"]
SCHEMAS = {}
TARGETS = ("oracle", "postgres")


def schema_of(category, target):
    key = (category, target)
    if key not in SCHEMAS:
        SCHEMAS[key] = tsql_schema.build(CATALOGUES[category][target])
    return SCHEMAS[key]


def translate(text, target, category=None, mode="read"):
    schema = schema_of(category, target) if category else None
    return tsql.translate(text, tsql.Context(target=target, mode=mode, schema=schema, options=tsql.Options()))


def sql_of(text, target, category=None, mode="read"):
    result = translate(text, target, category, mode)
    assert result.ok, result.refusal.message
    flat = " ".join(result.sql.split())
    return re.sub(r"\s+\)", ")", re.sub(r"\(\s+", "(", flat))


def item(expression, target, category="funcs", table="fs"):
    text = sql_of("SELECT %s AS v FROM %s" % (expression, table), target, category)
    found = re.fullmatch(r'SELECT (.*) AS (?:"v"|v) FROM \w+', text)
    assert found, text
    return found.group(1)


def refusal(text, target, category=None, mode="read"):
    result = translate(text, target, category, mode)
    assert not result.ok, result.sql
    return result.refusal


@pytest.mark.parametrize("chain, oracle, postgres", [
    ("('' + 1 + 2.5) / 2", "TRUNC((0 + 1 + 2.5) / 2, 6)", "DIV((0 + 1 + 2.5) * 1000000, 2) * 0.000001"),
    ("('' + n + d) / 3", "TRUNC((0 + N + D) / 3, 6)", "DIV((0 + n + d) * 1000000, 3) * 0.000001"),
    ("(n + '' + d) / 2", "TRUNC((N + 0 + D) / 2, 6)", "DIV((n + 0 + d) * 1000000, 2) * 0.000001"),
    ("('' + n + $1.5) / 7", "TRUNC((0 + N + 1.5) / 7, 4)", "DIV((0 + n + 1.5) * 10000, 7) * 0.0001"),
    ("('' + n) / 2", "TRUNC((0 + N) / 2)", "(0 + n) / 2")])
def test_each_step_of_a_plus_chain_has_its_own_type(chain, oracle, postgres):
    assert item(chain, "oracle") == oracle
    assert item(chain, "postgres") == postgres


def test_a_blank_text_step_before_a_real_step_is_converted():
    assert item("'' + 1 + CAST(1 AS real)", "postgres") == "CAST(0 + 1 AS REAL) + CAST(1 AS REAL)"


@pytest.mark.parametrize("target", TARGETS)
def test_a_text_after_a_decimal_step_has_the_type_of_the_step(target):
    assert "CAST(3.0 AS" in item("1 + 2.5 + '3'", target)
    assert "Msg 8114" in refusal("SELECT 1 + 2.5 + '' AS v", target).message


@pytest.mark.parametrize("expression", ["'abc' + (NULL)", "(NULL) + 'abc'", "'abc' + ((NULL))"])
def test_a_null_in_parentheses_joins_a_text_as_null(expression):
    assert item(expression, "oracle") == "CAST(NULL AS VARCHAR2(3 CHAR))"
    assert item(expression, "postgres") == "CAST(NULL AS VARCHAR(3))"
    assert item("n + (NULL)", "postgres") == "n + (NULL)"


def padded(text, size):
    return "RPAD(CAST(CAST('%s' AS CHAR(%d)) AS TEXT), %d)" % (text, size, size)


@pytest.mark.parametrize("expression, char_value", [
    ("REPLACE('a-b', '-', CAST('x' AS char(3)))", padded("x", 3)),
    ("REPLACE('a-b', CAST('a' AS char(3)), 'x')", padded("a", 3)),
    ("TRANSLATE('a-b', '-b', CAST('x' AS char(2)))", padded("x", 2)),
    ("TRANSLATE('a-b', CAST('-' AS char(2)), 'xy')", padded("-", 2)),
    ("QUOTENAME(CAST('ab' AS char(5)))", padded("ab", 5)),
    ("RTRIM(CAST('ab' AS char(5)), 'b')", padded("ab", 5)),
    ("TRIM('b' FROM CAST('ab' AS char(5)))", padded("ab", 5)),
    ("LTRIM('ab', CAST('a' AS char(2)))", padded("a", 2)),
    ("ASCII(CAST('' AS char(3)))", padded("", 3)),
    ("CONCAT_WS(CAST(',' AS char(3)), 'a', 'b')", padded(",", 3)),
    ("STRING_AGG(name, CAST(',' AS char(2)))", padded(",", 2)),
    ("PATINDEX('%b%', CAST('ab' AS char(5)))", padded("ab", 5)),
    ("PATINDEX('% %', CAST('ab' AS char(5)))", padded("ab", 5)),
    ("PATINDEX('%[^0-9]%', CAST('12' AS char(5)))", padded("12", 5)),
    ("STUFF('abc', 1, 1, CAST('x' AS char(3)))", padded("x", 3))])
def test_a_char_argument_keeps_its_blanks_on_postgres(expression, char_value):
    text = item(expression, "postgres", table="customers")
    assert char_value in text
    assert "CHAR(" not in text.replace(char_value, "")


def test_a_char_text_of_string_split_keeps_its_blanks_on_postgres():
    text = sql_of("SELECT value FROM STRING_SPLIT(CAST('a,b' AS char(5)), CAST(',' AS char(1)))", "postgres")
    assert padded("a,b", 5) in text and padded(",", 1) in text


@pytest.mark.parametrize("expression", ["RTRIM(CAST('ab' AS char(5)))", "TRIM(CAST('ab' AS char(5)))"])
def test_a_function_that_drops_the_blanks_gets_no_padding(expression):
    assert "RPAD(" not in item(expression, "postgres")


def test_len_counts_no_blank_of_a_char_value():
    assert item("LEN(CAST('ab' AS char(5)))", "postgres") == "LENGTH(RTRIM(CAST(%s AS TEXT), ' '))" % padded("ab", 5)


@pytest.mark.parametrize("expression, oracle, postgres", [
    ("COALESCE(CAST(N'\U0001F600' AS nchar(2)), CAST(N'x' AS nchar(4)))",
     "COALESCE('\U0001F600  ', CAST('x' AS CHAR(4 CHAR)))",
     "COALESCE('\U0001F600  ', RPAD(CAST(CAST('x' AS CHAR(4)) AS TEXT), 4))"),
    ("IIF(id = 1, CAST(N'x' AS nchar(2)), CAST(N'\U0001F600' AS nchar(4)))",
     "CASE WHEN ID = 1 THEN CAST(CAST('x' AS CHAR(2 CHAR)) AS CHAR(4 CHAR)) ELSE '\U0001F600  ' END",
     "CASE WHEN id = 1 THEN RPAD(CAST(CAST('x' AS CHAR(2)) AS TEXT), 4) ELSE '\U0001F600  ' END"),
    ("IIF(id = 1, CAST(N'x' AS nchar(2)), N'\U0001F600')",
     "CASE WHEN ID = 1 THEN CAST('x' AS CHAR(2 CHAR)) ELSE '\U0001F600' END",
     "CASE WHEN id = 1 THEN RPAD(CAST(CAST('x' AS CHAR(2)) AS TEXT), 2) ELSE '\U0001F600' END")])
def test_a_folded_nchar_text_is_a_char_branch(expression, oracle, postgres):
    found = [translate("SELECT %s AS v FROM fs" % expression, target, "funcs").sql for target in TARGETS]
    assert [re.sub(r"\n\s*", " ", text).replace("( ", "(") for text in found] == [
        'SELECT %s AS "v" FROM FS' % oracle, "SELECT %s AS v FROM fs" % postgres]


def test_choose_returns_a_char_value_with_its_blanks():
    mixed = "CHOOSE(id, CAST('ab' AS char(4)), 'y') + '|'"
    assert padded("ab", 4) in item(mixed, "postgres")
    chars = "CHOOSE(id, CAST('ab' AS char(4)), CAST('cd' AS char(6)))"
    assert "THEN CAST(CAST('ab' AS CHAR(4 CHAR)) AS CHAR(6 CHAR))" in item(chars, "oracle")
    assert "RPAD(CAST(CAST('ab' AS CHAR(4)) AS TEXT), 6)" in item(chars, "postgres")


@pytest.mark.parametrize("expression, value, kind", [
    ("SUM(big_qty) / 2", "SUM(big_qty)", "BIGINT"),
    ("SUM(big_qty) / COUNT(*)", "SUM(big_qty)", "BIGINT"),
    ("SUM(big_qty) OVER (PARTITION BY order_id) / 2", "SUM(big_qty) OVER (PARTITION BY order_id)", "BIGINT"),
    ("SUM(COUNT(*)) OVER () / 4", "SUM(COUNT(*)) OVER ()", "INT"),
    ("SUM(qty) * 1000000", "SUM(qty)", "INT"),
    ("SUM(DISTINCT qty) / 2", "SUM(DISTINCT qty)", "INT")])
def test_a_sum_of_integers_has_its_integer_type_on_postgres(expression, value, kind):
    assert "THEN CAST(%s AS %s) WHEN" % (value, kind) in item(expression, "postgres", "query", "order_lines")
    assert "THEN CAST(SUM(" not in item(expression, "oracle", "query", "order_lines")


@pytest.mark.parametrize("target", TARGETS)
def test_a_sum_of_exact_numbers_has_the_range_of_its_type(target):
    money = item("SUM(total_amount)", target, table="orders").lower()
    assert money.startswith("case when sum(total_amount) between -922337203685477.5808 and 922337203685477.5807 then")
    long = item("SUM(CAST(1 AS decimal(38,2)))", target).upper()
    assert re.fullmatch(r"CAST\(SUM\(.*\) AS (NUMBER|DECIMAL)\(38, 2\)\)", long)
    assert item("SUM(d)", target).lower() == "sum(d)"


@pytest.mark.parametrize("expression, postgres", [
    ("COUNT(*) * 1000000000", "CAST(COUNT(*) AS INT) * 1000000000"),
    ("COUNT(*) OVER () + 1", "CAST(COUNT(*) OVER () AS INT) + 1"),
    ("2147483647 + (SELECT COUNT(*) FROM w_edge)", "2147483647 + CAST((SELECT COUNT(*) FROM w_edge) AS INT)"),
    ("NULLIF(COUNT(*), 0) * 5", "CAST(NULLIF(COUNT(*), 0) AS INT) * 5"),
    ("ISNULL(s_si, 0) * s_si", "CAST(COALESCE(s_si, 0) AS SMALLINT) * s_si"),
    ("ABS(s_si) + s_si", "ABS(CAST(s_si AS INT)) + s_si"),
    ("COUNT(*)", "COUNT(*)"),
    ("COUNT(*) / 2", "COUNT(*) / 2"),
    ("COUNT_BIG(*) * 5", "COUNT(*) * 5"),
    ("s_int * s_int", "s_int * s_int")])
def test_an_int_step_has_its_sql_server_type_on_postgres(expression, postgres):
    assert item(expression, "postgres", "dml", "w_matrix") == postgres


def test_a_derived_count_is_an_int_in_a_step_and_in_its_group_key():
    source = "FROM (SELECT id, COUNT(*) AS n FROM w_matrix GROUP BY id) AS d GROUP BY %s"
    text = sql_of("SELECT d.n + 1 AS v " + source % "d.n + 1", "postgres", "dml")
    assert text == "SELECT CAST(d.n AS INT) + 1 AS v " + source % "CAST(d.n AS INT) + 1"


@pytest.mark.parametrize("declare, value", [
    ("DECLARE @i int = -2147483648; SELECT -@i AS v", "-(CAST(-2147483648 AS INT))"),
    ("DECLARE @i int = -2147483647; SELECT -@i AS v", "-(-2147483647)")])
def test_the_minus_of_the_lowest_int_stays_an_int_on_postgres(declare, value):
    assert sql_of(declare, "postgres") == "SELECT %s AS v" % value


@pytest.mark.parametrize("value, guarded", [("-32768", True), ("-32767", False), ("5", False)])
def test_the_minus_of_the_lowest_smallint_raises(value, guarded):
    text = "DECLARE @s smallint = %s; SELECT -@s AS v" % value
    assert (" BETWEEN -32768 AND 32767 THEN CAST(LENGTH(" in sql_of(text, "oracle")) is guarded
    assert sql_of(text, "postgres") == "SELECT -CAST(%s AS SMALLINT) AS v" % value


@pytest.mark.parametrize("use", ["@b", "@b * 2"])
def test_an_int_step_in_a_bigint_variable_has_the_int_range_on_oracle(use):
    text = sql_of("DECLARE @b bigint = (SELECT MAX(qty) FROM order_lines) + 2147483647; SELECT %s AS v" % use, "oracle",
                  "query")
    assert " BETWEEN -2147483648 AND 2147483647 THEN CAST(LENGTH(" in text


@pytest.mark.parametrize("target", TARGETS)
def test_the_range_guard_of_a_money_variable_checks_the_money_step_that_it_gets(target):
    text = sql_of("DECLARE @a money = (SELECT MAX(total_amount) FROM orders); DECLARE @b money = @a - 5; "
                  "SELECT @b AS v", target, "query")
    assert " THEN CAST(LENGTH(" not in text and " THEN CAST(CAST(LENGTH(" not in text and " - 5 AS v01_x" in text


@pytest.mark.parametrize("expression, oracle, postgres", [
    ("2 * -2147483648 / 3", "2 * -(TRUNC(2147483648 / 3, 6))",
     "2 * -(DIV(CAST(2147483648 AS NUMERIC) * 1000000, 3) * 0.000001)"),
    ("100.0 / -100.0 * 10.0", "TRUNC(100.0 / -(100.0 * 10.0), 10)",
     "DIV(100.0 * 10000000000, -(100.0 * 10.0)) * 0.0000000001"),
    ("n * -n / 2", "N * -(TRUNC(N / 2))", "n * -(n / 2)"), ("7 / -2 * 3", "TRUNC(7 / -(2 * 3))", "7 / -(2 * 3)"),
    ("7 / - -2 * 3", "TRUNC(7 / -(-(2 * 3)))", "7 / - -(2 * 3)"),
    ("2 * -n % 5 * -4 / 3", "2 * -(MOD(N, 5) * -(TRUNC(4 / 3)))", "2 * -(n % 5 * -(4 / 3))"),
    ("7 * (-2) / 3", "TRUNC(7 * (-2) / 3)", "7 * (-2) / 3"), ("1 + 7 * -2 - 3", "1 + 7 * -2 - 3", "1 + 7 * -2 - 3"),
    ("7 / -(n + 1) * 2", "TRUNC(7 / -((N + 1) * 2))", "7 / -((n + 1) * 2)"),
    ("7 / /* a */ -\n2 -- b\n* 3", "TRUNC(7 / -(2 /* b */ * 3))", "7 / /* a */ -(2 /* b */ * 3)"),
    ("7 / -2 / -3 * 4", "TRUNC(7 / -(TRUNC(2 / -(3 * 4))))", "7 / -(2 / -(3 * 4))"),
    ("-7 / 2 * 3", "TRUNC(-7 / 2) * 3", "-7 / 2 * 3"),
    ("7 / +2 * 3", "TRUNC(7 / (2 * 3))", "7 / (2 * 3)"), ("7 / + -2 * 3", "TRUNC(7 / -(2 * 3))", "7 / -(2 * 3)"),
    ("7 / - +2 * 3", "TRUNC(7 / -(2 * 3))", "7 / -(2 * 3)"), ("7 / +2", "TRUNC(7 / 2)", "7 / 2"),
    ("1 + +2 * 3", "1 + 2 * 3", "1 + 2 * 3"),
    ("9 / +5 / -2 * +3 % 4", "TRUNC(9 / (TRUNC(5 / -(2 * (MOD(3, 4))))))", "9 / (5 / -(2 * (3 % 4)))")])
def test_the_factors_after_a_sign_go_before_the_sign(expression, oracle, postgres):
    found = [re.sub(r"CASE WHEN NOT .* ELSE (.*) END", r"\1", item(expression, target)) for target in TARGETS]
    assert found == [oracle, postgres]


@pytest.mark.parametrize("expression, oracle, postgres", [
    ("10 / $-4 * 2", "TRUNC(10 / (-4), 4) * 2", "DIV(CAST(10 AS DECIMAL) * 10000, (-4)) * 0.0001 * 2"),
    ("10 / $ -4 * 2", "TRUNC(10 / (-4), 4) * 2", "DIV(CAST(10 AS DECIMAL) * 10000, (-4)) * 0.0001 * 2"),
    ("10 / $+4 * 2", "TRUNC(10 / (4), 4) * 2", "DIV(CAST(10 AS DECIMAL) * 10000, (4)) * 0.0001 * 2"),
    ("2 * $-2147483648 / 3", "TRUNC(2 * (-2147483648) / 3, 4)", "DIV((2 * (-2147483648.0)) * 10000, 3) * 0.0001"),
    ("7 / $-.3 / 2", "TRUNC(TRUNC(7 / (-0.3), 4) / 2, 4)",
     "DIV((DIV(CAST(7 AS DECIMAL) * 10000, (-0.3)) * 0.0001) * 10000, 2) * 0.0001"),
    ("10 / -$4 * 2", "TRUNC(10 / -(4 * 2), 4)", "DIV(CAST(10 AS DECIMAL) * 10000, -(4.0 * 2)) * 0.0001"),
    ("10 / $-4", "TRUNC(10 / -4, 4)", "DIV(CAST(10 AS DECIMAL) * 10000, -4) * 0.0001"),
    ("1 / $-.3", "TRUNC(1 / -0.3, 4)", "DIV(CAST(1 AS DECIMAL) * 10000, -0.3) * 0.0001")])
def test_the_sign_after_a_currency_sign_belongs_to_the_constant(expression, oracle, postgres):
    found = [re.sub(r"CASE WHEN NOT .* ELSE (.*) END", r"\1", item(expression, target)) for target in TARGETS]
    assert found == [oracle, postgres]


@pytest.mark.parametrize("expression, written", [
    ("- -3", "-(-3)"), ("2 * - -3", "2 * -(-3)"), ("3 - -2", "3 - -2"), ("- - -n", "-(-(-N))"), ("-(-3)", "-(-3)"),
    ("3 - - -2", "3 - -(-2)")])
def test_two_signs_are_no_comment_on_oracle(expression, written):
    found = item(expression, "oracle")
    assert found.endswith(written if "n" not in expression else "ELSE %s END" % written)


@pytest.mark.parametrize("expression, written", [
    ("2 * $-2147483648", "2 * -2147483648.0"), ("$2147483647 * 2", "2147483647.0 * 2"),
    ("1 + $2147483647", "1 + 2147483647.0"),
    ("1 - ($5)", "1 - (5.0)"), ("$5", "5"), ("$5.5 * 2", "5.5 * 2"),
    ("n / $5", "DIV(CAST(n AS DECIMAL) * 10000, 5) * 0.0001")])
def test_a_money_constant_is_no_int_operand_on_postgres(expression, written):
    assert written in item(expression, "postgres")


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", [
    "DECLARE @i bit = $99999999999999999999; SELECT @i AS v", "DECLARE @d decimal(38,4); SET @d = -$1E20; SELECT @d AS v",
    "DECLARE @d float = $922337203685477.58075; SELECT @d AS v", "SELECT -$922337203685477.5808 AS v",
    "SELECT 5 + $%s AS v" % ("9" * 401), "DECLARE @i int = $%s; SELECT @i AS v" % ("9" * 401)])
def test_a_money_constant_past_the_money_range_is_refused(text, target):
    found = refusal(text.replace("1E20", "1" + "0" * 20), target)
    assert (found.id, found.line) == ("R25", 1) and "Msg 151" in found.message


@pytest.mark.parametrize("value, scale, rounded", [
    ("9" * 401 + ".5", 0, "1" + "0" * 401), ("-" + "9" * 401, 4, "-" + "9" * 401 + ".0000"), ("-0.5", 0, "-1"),
    ("0.00004", 4, "0.0000"), ("9" * 29, 10, "9" * 29 + "." + "0" * 10)])
def test_a_number_of_each_length_is_rounded(value, scale, rounded):
    assert str(_round_half_away(Decimal(value), scale)) == rounded


@pytest.mark.parametrize("target", TARGETS)
def test_a_long_product_of_money_values_gets_its_range_check(target):
    text = sql_of("SELECT %s AS v FROM orders" % " * ".join(["CAST(total_amount AS money)"] * 40), target, "query")
    assert text.count("BETWEEN -922337203685477.5808 AND 922337203685477.5807") >= 1


@pytest.mark.parametrize("target", TARGETS)
def test_a_tilde_before_a_sign_and_a_later_factor_is_refused(target):
    for text in ("~-1 * 2", "3 * ~-n / 2", "7 / -~-1 % 2", "~+n * 2", "~-(1) / 2"):
        assert "~(-1) * 2" in refusal("SELECT %s AS v FROM fs" % text, target, category="funcs").message
    for text in ("3 * ~-1", "~-1 + 2 * 3", "~(-1) * 2", "~n * 2", "~-1 & 3"):
        assert item(text, target)


@pytest.mark.parametrize("value, size", [
    ("$-.5", "8"), ("$ -2147483648", "8"), ("-$2147483648", "8"), ("$ -2147483647", "8"), ("-2147483648", "4")])
def test_the_lowest_int_with_a_currency_sign_is_a_money(value, size):
    assert [item("DATALENGTH(%s)" % value, target) for target in TARGETS] == [size, size]


MONEY = "-922337203685477.5808 AND 922337203685477.5807"
SMALLMONEY = "-214748.3648 AND 214748.3647"


@pytest.mark.parametrize("expression, ranges", [
    ("e_mon + e_mon", [MONEY]), ("CAST(900000000000000 AS money) * 2", [MONEY]), ("e_mon * e_int", [MONEY]),
    ("e_mon / e_mon", [MONEY]), ("e_mon - 5 + e_int", [MONEY]), ("CAST(200000 AS smallmoney) * 2", [SMALLMONEY]),
    ("CAST(200000 AS smallmoney) + CAST(200000 AS smallmoney)", [SMALLMONEY]),
    ("CAST(-200000 AS smallmoney) - 20000", [SMALLMONEY]),
    ("CAST(200000 AS smallmoney) * 2 + e_mon", [MONEY, SMALLMONEY]), ("e_mon * 2 * 1.5", [MONEY]),
    ("CAST(100000 AS smallmoney) + CAST(100000 AS smallmoney)", []), ("CAST(400000000000000 AS money) * 2", []),
    ("CAST(1.2345 AS smallmoney) * CAST(1.2345 AS smallmoney)", []), ("e_mon / 3", []), ("e_mon / e_int", []),
    ("e_mon * 0", []), ("e_mon * 1.5", []), ("e_mon * 1E0", []), ("e_mon % 7", []), ("-e_mon", []),
    ("$2.5 * 2 + $7", []), ("$0.0001 * $0.5 * 10000 + $922337203685477", [MONEY]),
    ("$0.0001 * $0.6 * 10000 + $922337203685476.9", [MONEY]), ("$0.0001 * $0.5 * 10000 + $922337203685476", [])])
@pytest.mark.parametrize("target", TARGETS)
def test_a_money_expression_has_the_range_of_its_type(expression, ranges, target):
    text = item(expression, target, "dml", "w_edge")
    assert re.findall(r"BETWEEN (-[0-9.]+ AND [0-9.]+) THEN CAST\(", text) == ranges


@pytest.mark.parametrize("target", TARGETS)
def test_a_written_money_expression_has_the_range_of_its_type(target):
    text = sql_of("UPDATE w_edge SET e_mon = e_mon + 5 WHERE id = 1", target, "dml", "write").lower()
    assert " set e_mon = case when not e_mon + 5 between %s then cast(" % MONEY.lower() in text
    assert " else e_mon + 5 end where " in text


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("key, guarded", [
    ("ROUND(total_amount + 1, 0)", False), ("total_amount * 2 * 1.5", False), ("total_amount + 1", True),
    ("CASE WHEN total_amount + 1 > 5 THEN 1 ELSE 0 END", False)])
def test_a_money_step_inside_a_group_key_is_written_as_the_key(key, guarded, target):
    text = sql_of("SELECT %s AS v, COUNT(*) AS n FROM orders GROUP BY %s" % (key, key), target, "funcs")
    shown, _, grouped = re.fullmatch(r'SELECT (.*) AS "?v"?, (COUNT.*) GROUP BY (.*)', text).groups()
    assert (shown != grouped) is guarded and grouped in shown


@pytest.mark.parametrize("key, guarded", [
    ("ROUND(s_int + 1, -1)", False), ("CASE WHEN s_int + 1 > 5 THEN 'a' ELSE 'b' END", False), ("s_int + 1", True)])
def test_an_int_step_inside_a_group_key_is_written_as_the_key_on_oracle(key, guarded):
    text = sql_of("SELECT %s AS v, COUNT(*) AS n FROM w_matrix GROUP BY %s" % (key, key), "oracle", "dml")
    assert ("NOT S_INT + 1 BETWEEN" in text) is guarded


@pytest.mark.parametrize("expression, dtype", [
    ("s * 2", "smallmoney"), ("s + s", "smallmoney"), ("s / 2", "smallmoney"), ("s * m", "money"), ("s + $1", "money")])
def test_smallmoney_arithmetic_is_a_smallmoney(expression, dtype):
    source = "(SELECT CAST(1 AS smallmoney) AS s, CAST(1 AS money) AS m) AS t"
    text = sql_of("SELECT (%s) * 300000 AS v FROM %s" % (expression, source), "oracle")
    assert ("300000 BETWEEN %s THEN 300000" % SMALLMONEY in text) is (dtype == "smallmoney")


def test_the_guard_of_a_bit_and_a_tinyint_has_the_tinyint_range():
    text = item("CAST(1 AS bit) + s_ti", "oracle", "dml", "w_matrix")
    assert "NOT 1 + S_TI BETWEEN 0 AND 255" in text


@pytest.mark.parametrize("target", ["oracle", "postgres"])
@pytest.mark.parametrize("function", ["GREATEST", "LEAST"])
def test_the_guard_of_the_largest_tinyint_has_the_tinyint_range(function, target):
    assert " BETWEEN 0 AND 255 THEN" in item("%s(s_ti, t_ti) + s_ti" % function, target, "dml", "w_matrix")
    assert " BETWEEN 0 AND 255 THEN" not in item("%s(s_ti, 5) + s_ti" % function, target, "dml", "w_matrix")


@pytest.mark.parametrize("expression, postgres", [
    ("AVG(d)", "DIV(SUM(d) * 1000000, COUNT(d)) * 0.000001"),
    ("7.5 / AVG(DISTINCT d)", "(DIV(SUM(DISTINCT d) * 1000000, COUNT(DISTINCT d)) * 0.000001)"),
    ("AVG(CAST(n AS bigint)) / 2", "THEN CAST(DIV(SUM(CAST(n AS BIGINT)), COUNT(CAST(n AS BIGINT))) AS BIGINT) WHEN"),
    ("AVG(n) OVER (PARTITION BY id)",
     "THEN CAST(DIV(SUM(n) OVER (PARTITION BY id), COUNT(n) OVER (PARTITION BY id)) AS INT) WHEN")])
def test_an_average_is_an_exact_truncated_quotient_on_postgres(expression, postgres):
    assert postgres in item(expression, "postgres")
    assert "TRUNC(AVG(" in item(expression, "oracle")


@pytest.mark.parametrize("expression, guarded", [
    ("LEN(REPLICATE(state, 120)) * 1000000", True),
    ("LEN(REPLACE(code, '0', name)) * 1000000", True),
    ("LEN(code) * 1000", False),
    ("CAST(customer_id AS bigint) * 2000000000", False),
    ("CONVERT(bigint, customer_id) * 2000000000", False)])
def test_the_range_of_an_int_operand(expression, guarded):
    assert (" BETWEEN " in item(expression, "oracle", table="customers")) is guarded


def test_a_division_of_a_mixed_values_column_keeps_its_fraction_on_oracle():
    text = sql_of("SELECT x / 2 AS v FROM (VALUES (1), (2.5E0)) AS t(x)", "oracle")
    assert "TRUNC(" not in text and "ELSE x / 2 END" in text


@pytest.mark.parametrize("expression, oracle", [("CAST(1 AS bit) / 2", "TRUNC(1 / 2)"), ("n / 2", "TRUNC(N / 2)"),
                                                ("n / 2 / 2", "TRUNC(TRUNC(N / 2) / 2)"), ("d / f", None)])
def test_only_a_division_of_integers_is_truncated_on_oracle(expression, oracle):
    text = item(expression, "oracle")
    assert text == oracle if oracle else "TRUNC(" not in text


@pytest.mark.parametrize("expression, oracle, postgres", [
    ("is_active / 3.0", "TRUNC(IS_ACTIVE / 3.0, 6)",
     "DIV(CAST(CAST(is_active AS INT) AS DECIMAL(2, 1)) * 1000000, 3.0) * 0.000001"),
    ("2.0 / is_active / 3", "TRUNC(TRUNC(2.0 / IS_ACTIVE, 6) / 3, 8)",
     "DIV((DIV(2.0 * 1000000, CAST(CAST(is_active AS INT) AS DECIMAL(2, 1))) * 0.000001) * 100000000, 3) * 0.00000001"),
    ("is_active * unit_price", "IS_ACTIVE * UNIT_PRICE", "CAST(CAST(is_active AS INT) AS DECIMAL(12, 2)) * unit_price")])
def test_a_bit_is_an_exact_operand_of_decimal_arithmetic(expression, oracle, postgres):
    assert item(expression, "oracle", table="products") == oracle
    assert item(expression, "postgres", table="products") == postgres


def test_a_bit_and_a_money_divide_with_four_decimals_on_oracle():
    assert item("is_active / $3", "oracle", table="products") == "TRUNC(IS_ACTIVE / 3, 4)"
    assert item("CAST(2 AS money) / is_active / 3", "oracle", table="products").endswith(" / IS_ACTIVE, 4) / 3, 4)")


def test_a_bit_and_a_decimal_that_pass_38_digits_have_the_cap():
    assert item("is_active + CAST(9.5 AS decimal(38,37))", "oracle", table="products") == \
        "CAST(IS_ACTIVE + CAST(9.5 AS NUMBER(38, 37)) AS NUMBER(38, 37))"


@pytest.mark.parametrize("expression, scale", [("is_active / unit_price", 15), ("unit_price / is_active", 15),
                                               ("is_active / CAST(3 AS decimal(5,2))", 8), ("is_active / 3.0", 6)])
def test_a_quotient_with_a_bit_has_the_scale_of_two_values_of_the_other_type(expression, scale):
    assert item(expression, "oracle", table="products").endswith(", %d)" % scale)
    assert item(expression, "postgres", table="products").endswith(" * 0.%s1" % ("0" * (scale - 1)))


@pytest.mark.parametrize("expression, oracle, postgres", [
    ("is_active * 1.5", "'FM990.00'", "DECIMAL(5, 2)"), ("is_active + 1.25", "'FM90.00'", "DECIMAL(4, 2)"),
    ("is_active / CAST(3 AS decimal(5,2))", "'FM99990.00000000'", "DECIMAL(13, 8)")])
def test_the_text_of_bit_arithmetic_has_the_scale_of_the_other_type(expression, oracle, postgres):
    text = "CAST(%s AS varchar(30))" % expression
    assert item(text, "oracle", table="products").endswith("%s)" % oracle)
    assert item(text, "postgres", table="products").endswith("AS %s) AS TEXT)" % postgres)


@pytest.mark.parametrize("expression, fault", [
    ("CONVERT(float, n) / 0", "CASE WHEN 0 = 0 THEN 1 / 0"), ("TRY_CONVERT(float, n) / 0", "CASE WHEN 0 = 0 THEN 1 / 0"),
    ("SQRT(CONVERT(float, n))", "THEN LN(LENGTH('x') * 0)"), ("STDEV(n) / 0", "CASE WHEN 0 = 0 THEN 1 / 0"),
    ("AVG(CONVERT(float, n))", "THEN CAST(LENGTH('x') + 10 AS NUMBER(1))"), ("SQRT(4)", "THEN LN(LENGTH('x') * 0)")])
def test_a_float_step_of_a_binary_double_is_guarded_on_oracle(expression, fault):
    text = item(expression, "oracle")
    assert " IS NAN OR " in text and " IS INFINITE THEN " in text and fault in text


@pytest.mark.parametrize("expression", ["STDEV(n)", "VAR(n)", "n / d"])
def test_a_number_step_has_no_float_guard_on_oracle(expression):
    assert "INFINITE" not in item(expression, "oracle")


@pytest.mark.parametrize("value", ["CAST(0 AS float)", "CONVERT(float, n)", "STDEV(n)"])
def test_sign_of_a_binary_double_is_no_sign_bit_on_oracle(value):
    text = item("SIGN(%s)" % value, "oracle")
    assert text.startswith("CASE WHEN ") and text.endswith(" = 0 THEN 0D END")


@pytest.mark.parametrize("name", ["CUME_DIST", "PERCENT_RANK"])
def test_a_rank_fraction_is_a_binary_double_on_oracle(name):
    expression = name + "() OVER (ORDER BY n)"
    double = "TO_BINARY_DOUBLE(%s() OVER (ORDER BY N NULLS FIRST))" % name
    assert item(expression, "oracle") == double
    assert "ELSE %s * 3 END" % double in item("FLOOR(%s * 3)" % expression, "oracle")
    assert item(expression, "postgres") == name + "() OVER (ORDER BY n NULLS FIRST)"


def ddl_of(text, target):
    return sql_of(text, target, "dml", "write")


def test_the_select_of_a_view_has_the_arithmetic_rules():
    head = "CREATE VIEW v_a AS SELECT %s AS v FROM w_matrix"
    assert "S_INT + 5 BETWEEN -2147483648 AND 2147483647" in ddl_of(head % "s_int + 5", "oracle")
    assert "LOG10(" not in ddl_of(head % "LOG10(t_flt)", "oracle")
    assert ddl_of(head % "LOG10(t_flt)", "postgres") == head % "LOG(t_flt)"
    assert ddl_of(head % "COUNT(*) + 1", "postgres") == head % "CAST(COUNT(*) AS INT) + 1"


@pytest.mark.parametrize("column", ["f float DEFAULT (LOG10(100))", "f float CHECK (LOG10(f) > 0)"])
def test_log10_in_a_table_definition(column):
    text = "CREATE TABLE t_log (id int, %s)" % column
    assert "LOG10(" not in ddl_of(text, "oracle") and "LOG10(" not in ddl_of(text, "postgres")


def test_a_default_of_plain_int_arithmetic_stays_as_it_is():
    text = "CREATE TABLE t_sum (id int, a int DEFAULT (1 + 2))"
    assert ddl_of(text, "postgres") == "CREATE TABLE t_sum (id integer, a integer DEFAULT (1 + 2))"


@pytest.mark.parametrize("expression, oracle, postgres", [
    ("ROUND(n, 0, 1) / 2", "TRUNC(TRUNC(N, 0) / 2)", "CAST(TRUNC(n, 0) AS INT) / 2"),
    ("ROUND(CAST(n AS bigint), 0, 1) / 2", "TRUNC(TRUNC(CAST(N AS NUMBER(19)), 0) / 2)",
     "CAST(TRUNC(CAST(n AS BIGINT), 0) AS BIGINT) / 2"),
    ("ROUND(d, 1, 1)", "TRUNC(D, 1)", "CAST(TRUNC(d, 1) AS DECIMAL(12, 3))")])
def test_a_truncating_round_has_the_type_of_its_argument(expression, oracle, postgres):
    assert item(expression, "oracle") == oracle
    assert item(expression, "postgres") == postgres


def test_a_round_with_a_zero_flag_has_the_int_range():
    assert "ROUND(N, -1) BETWEEN -2147483648 AND 2147483647" in item("ROUND(n, -1, 0)", "oracle")
    assert item("ROUND(n, -1, 0) / 2", "postgres") == "CAST(ROUND(n, -1) AS INT) / 2"


def test_a_round_of_a_bit_is_a_float_for_each_flag():
    expression = "ROUND(is_active, 0, customer_id) / 2"
    assert item(expression, "postgres", table="customers") == \
        "CAST(ROUND(CAST(is_active AS INT), 0) AS DOUBLE PRECISION) / 2"
    quotient = "TO_BINARY_DOUBLE(ROUND(IS_ACTIVE, 0)) / 2"
    text = item(expression, "oracle", table="customers")
    assert text.startswith("CASE WHEN (%s) IS NAN OR " % quotient) and text.endswith(" ELSE %s END" % quotient)
    for flag in ("n", "NULL", "CAST(NULL AS int)"):
        assert item("ROUND(CAST(1 AS bit), 0, %s)" % flag, "oracle") == "TO_BINARY_DOUBLE(ROUND(1, 0))"
        assert item("ROUND(CAST(1 AS bit), 0, %s)" % flag, "postgres") == \
            "CAST(ROUND(CAST(TRUE AS INT), 0) AS DOUBLE PRECISION)"


@pytest.mark.parametrize("flag", ["NULL", "CAST(NULL AS int)"])
def test_a_round_with_a_null_flag_rounds(flag):
    assert item("ROUND(2.567, 1, %s)" % flag, "oracle") == "CAST(ROUND(2.567, 1) AS NUMBER(4, 3))"
    assert item("ROUND(2.567, 1, %s)" % flag, "postgres") == \
        "CAST(ROUND(CAST(2.567 AS DECIMAL), 1) AS DECIMAL(4, 3))"
    assert item("ROUND(15, -1, %s)" % flag, "postgres") == "CAST(ROUND(15, -1) AS INT)"
    assert item("ROUND(1E200, -300, %s)" % flag, "oracle") == "0.0D"


@pytest.mark.parametrize("target", TARGETS)
def test_a_round_with_a_flag_that_can_be_null_truncates_for_a_number_other_than_zero_only(target):
    text = item("ROUND(d, 1, n)", target).lower()
    assert text.startswith("cast(case when n <> 0 then trunc(d, 1) else round(d, 1) end")
    assert "<> 0 then case" in item("ROUND(f, 1, n)", target).lower()


def test_the_null_test_of_a_text_plus_reads_the_round_and_not_its_flag():
    text = item("'x' + CAST(ROUND(d, 1, n) AS varchar(20))", "oracle")
    assert "N IS NULL" not in text and "ELSE ROUND(D, 1) END AS NUMBER(12, 3)) IS NULL THEN NULL" in text


@pytest.mark.parametrize("target", TARGETS)
def test_a_truncating_round_of_a_smallmoney_is_a_money(target):
    text = item("ROUND(CAST(200000 AS smallmoney), 0, 1) * 300000", target)
    assert text.endswith(" * 300000 END") and " * 300000 BETWEEN -922337203685477.5808 AND " in text


@pytest.mark.parametrize("expression, target, operand", [
    ("100 / DEGREES(f)", "postgres", "100 / (f * CAST(57.29577951308232 AS DOUBLE PRECISION))"),
    ("100 / DEGREES(f)", "oracle", "100 / (TO_BINARY_DOUBLE(F) * 57.29577951308232D)"),
    ("1 / RADIANS(f)", "oracle", "1 / (TO_BINARY_DOUBLE(F) * 0.017453292519943295D)"),
    ("6 / LOG(8, 2)", "postgres", "6 / (CAST(LN("),
    ("DEGREES(f)", "postgres", "f * CAST(57.29577951308232 AS DOUBLE PRECISION)")])
def test_a_function_written_as_a_product_stays_one_operand(expression, target, operand):
    assert operand in item(expression, target)


def test_a_step_on_a_number_function_of_a_bit_is_guarded_on_oracle():
    text = item("ABS(CAST(1 AS bit)) / 0", "oracle")
    assert " IS INFINITE THEN CASE WHEN 0 = 0 THEN 1 / 0" in text and text.endswith("ELSE TO_BINARY_DOUBLE(ABS(1)) / 0 END")
    assert item("ABS(CAST(1 AS bit))", "oracle") == "TO_BINARY_DOUBLE(ABS(1))"


@pytest.mark.parametrize("expression, oracle, postgres", [
    ("GREATEST(CAST(1.2345 AS money), CAST(0.5 AS decimal(5,2)))",
     "GREATEST(COALESCE(CAST(1.2345 AS NUMBER(19, 4)), CAST(0.5 AS NUMBER(5, 2))), COALESCE(CAST(0.5 AS NUMBER(5, 2)), "
     "CAST(1.2345 AS NUMBER(19, 4))))",
     "GREATEST(CAST(1.2345 AS DECIMAL(19, 4)), CAST(CAST(0.5 AS DECIMAL(5, 2)) AS DECIMAL(19, 4)))"),
    ("LEAST(CAST(1.2345 AS money), CAST(7 AS decimal(5,2)))",
     "LEAST(COALESCE(CAST(1.2345 AS NUMBER(19, 4)), CAST(7 AS NUMBER(5, 2))), COALESCE(CAST(7 AS NUMBER(5, 2)), "
     "CAST(1.2345 AS NUMBER(19, 4))))",
     "LEAST(CAST(1.2345 AS DECIMAL(19, 4)), CAST(CAST(7 AS DECIMAL(5, 2)) AS DECIMAL(19, 4)))"),
    ("GREATEST(CAST(7 AS money), CAST(1.25 AS decimal(5,2))) / 3", ")) / 3, 6)", "* 1000000, 3) * 0.000001")])
def test_greatest_of_a_money_and_a_short_decimal_keeps_four_decimals(expression, oracle, postgres):
    assert oracle in item(expression, "oracle") and postgres in item(expression, "postgres")


@pytest.mark.parametrize("target", TARGETS)
def test_an_average_raises_the_overflow_of_its_sum(target):
    assert " BETWEEN -922337203685477.5808 AND " in item("AVG(total_amount)", target, table="orders")
    long = item("AVG(CAST(1 AS decimal(38,2)))", target)
    assert long.startswith("CASE WHEN NOT CAST(SUM(") and long.endswith(" END")


def condition(text, target="postgres", category="dml", table="w_matrix"):
    head = "SELECT id FROM %s WHERE " % table
    return sql_of(head + text, target, category)[len(head):]


@pytest.mark.parametrize("text, postgres", [
    ("1 IN (s_bit, t_bit)", "1 IN (CAST(s_bit AS INT), CAST(t_bit AS INT))"),
    ("s_int IN (1, s_bit)", "s_int IN (1, CAST(s_bit AS INT))"),
    ("s_bit IN (2, t_bit)", "CAST(s_bit AS INT) IN (2, CAST(t_bit AS INT))"),
    ("s_bit IN (0, 1, 2)", "CAST(s_bit AS INT) IN (0, 1, 2)"),
    ("s_bit IN (0, 1)", "s_bit IN (FALSE, TRUE)"),
    ("s_bit IN (t_bit, 1)", "s_bit IN (t_bit, TRUE)")])
def test_an_in_list_of_bits_and_numbers_on_postgres(text, postgres):
    assert condition(text) == postgres
    assert "CAST(" not in condition(text, "oracle")


@pytest.mark.parametrize("subject, whens, postgres", [
    ("s_bit", ("'1'", "0"), ("s_bit", "TRUE", "FALSE")),
    ("s_bit", ("1", "s_int", "t_bit"), ("CAST(s_bit AS INT)", "1", "s_int", "CAST(t_bit AS INT)")),
    ("s_int", ("s_bit", "5"), ("s_int", "CAST(s_bit AS INT)", "5"))])
def test_a_simple_case_of_bits_and_numbers_on_postgres(subject, whens, postgres):
    case = "CASE %s " + " ".join("WHEN %s THEN 'x'" for _ in whens) + " END"
    assert item(case % ((subject,) + whens), "postgres", "dml", "w_matrix") == case % postgres


def test_the_column_list_of_an_unpivot_is_no_comparison_of_bits_on_postgres():
    text = sql_of("DECLARE @b bit = 1; SELECT u.c, u.v FROM (SELECT is_active, @b AS f FROM customers) s UNPIVOT "
                  "(v FOR c IN (is_active, f)) u", "postgres", "query")
    assert "('is_active', s.is_active), ('f', CAST(s.f AS BOOLEAN))" in text


@pytest.mark.parametrize("text, postgres", [
    ("DECLARE @r int = 5; SELECT @r AS real", "SELECT 5 AS real"),
    ("DECLARE @r int = 5; SELECT @r real, 1 AS n", "SELECT 5 AS real, 1 AS n"),
    ("DECLARE @a int = 1, @r real; SELECT @r AS v", "SELECT CAST(NULL AS REAL) AS v"),
    ("DECLARE @r AS real; SELECT @r AS v", "SELECT CAST(NULL AS REAL) AS v")])
def test_real_after_a_variable_is_a_type_in_a_declare_only(text, postgres):
    assert sql_of(text, "postgres") == postgres


@pytest.mark.parametrize("call", ["PARSE('16777217' AS real)", "TRY_PARSE('16777217' AS real)",
                                  "PARSE('16777217' AS real USING 'en-US')"])
def test_parse_as_real_rounds_to_four_bytes(call):
    assert item(call, "oracle") == "TO_BINARY_FLOAT(16777216.0E0)"
    assert item(call, "postgres") == item(call.replace("real", "float(24)"), "postgres")
    assert " AS REAL)" in item(call, "postgres") and "16777217" not in item(call, "postgres")


@pytest.mark.parametrize("call", ["PARSE('16777217' AS real)", "TRY_PARSE('16777217' AS real)"])
def test_parse_as_real_never_computes_in_double_on_oracle(call):
    result = translate("SELECT %s AS v" % call, "oracle")
    assert not result.ok or "TO_BINARY_DOUBLE" not in result.sql


@pytest.mark.parametrize("expression, postgres", [
    ("NULLIF(e_real, 0.1)", "NULLIF(e_real, CAST(0.1 AS REAL))"),
    ("NULLIF(e_int, e_real)", "CASE WHEN CAST(e_int AS REAL) = e_real THEN NULL ELSE e_int END"),
    ("NULLIF(e_real, 0.1E0)", "NULLIF(e_real, CAST(0.1E0 AS DOUBLE PRECISION))"),
    ("CASE e_real WHEN 0.1 THEN 1 WHEN 0.1E0 THEN 2 END",
     "CASE e_real WHEN CAST(0.1 AS REAL) THEN 1 WHEN CAST(0.1E0 AS DOUBLE PRECISION) THEN 2 END"),
    ("CASE e_int WHEN e_real THEN 1 END", "CASE CAST(e_int AS REAL) WHEN e_real THEN 1 END")])
def test_nullif_and_a_simple_case_compare_a_real_in_real_on_postgres(expression, postgres):
    assert item(expression, "postgres", "dml", "w_edge") == postgres


def test_a_simple_case_that_compares_in_two_types_is_refused_on_postgres():
    found = refusal("SELECT CASE e_int WHEN e_real THEN 1 WHEN 2 THEN 2 END AS v FROM w_edge", "postgres", "dml")
    assert found.id == "R25" and "simple CASE" in found.message


@pytest.mark.parametrize("expression, postgres", [
    ("POWER(n, -2000)", "CASE WHEN NOT n BETWEEN -1 AND 1 AND (-2000) <= -1 THEN 0 ELSE "
                        "CAST(TRUNC(POWER(n, -2000)) AS INT) END"),
    ("POWER(n, id)", "CASE WHEN NOT n BETWEEN -1 AND 1 AND id <= -1 THEN 0 ELSE CAST(TRUNC(POWER(n, id)) AS INT) END"),
    ("POWER(n, f)", "CASE WHEN NOT n BETWEEN -1 AND 1 AND f <= -1 AND (n > 0 OR f = FLOOR(f)) THEN 0 ELSE "
                    "CAST(TRUNC(POWER(n, f)) AS INT) END"),
    ("POWER(n, -2)", "CAST(TRUNC(POWER(n, -2)) AS INT)"), ("POWER(n, 2)", "CAST(TRUNC(POWER(n, 2)) AS INT)")])
def test_a_power_of_an_integer_below_the_double_range_is_zero_on_postgres(expression, postgres):
    assert item(expression, "postgres") == postgres


def test_a_power_of_a_bigint_is_the_double_from_two_to_the_53_on_oracle():
    text = item("POWER(CAST(n AS bigint), 18)", "oracle")
    number = "TRUNC(POWER(CAST(N AS NUMBER(19)), 18))"
    assert text.startswith("CASE WHEN ABS(%s) < 9007199254740992 THEN %s ELSE CASE WHEN" % (number, number))
    assert "BETWEEN -9223372036854775808 AND 9223372036854775295 THEN CAST(POWER(TO_BINARY_DOUBLE(" in text
    assert "TO_BINARY_DOUBLE" not in item("POWER(n, 3)", "oracle")


@pytest.mark.parametrize("exponent, postgres", [
    ("17.5", "CAST(17.5 AS DOUBLE PRECISION)"), ("$2.5", "CAST(2.5 AS DOUBLE PRECISION)"),
    ("d", "CAST(d AS DOUBLE PRECISION)"), ("17", "17"), ("n", "n"), ("f", "f")])
def test_a_bigint_power_with_a_decimal_exponent_is_computed_in_float_on_postgres(exponent, postgres):
    text = item("POWER(CAST(9 AS bigint), %s)" % exponent, "postgres")
    assert "CAST(TRUNC(POWER(CAST(9 AS BIGINT), %s)) AS BIGINT)" % postgres in text
    assert item("POWER(n, 0.5)", "postgres") == "CAST(TRUNC(POWER(n, 0.5)) AS INT)"


@pytest.mark.parametrize("count, written", [
    ("3", "3"), ("CAST('2' AS bigint)", "2"), ("CAST(4 AS bigint)", "4"), ("CAST(5000000000 AS bigint)", "2147483647"),
    ("CAST(line_no AS smallint)", "CAST(line_no AS SMALLINT)"),
    ("big_qty", "CAST(CASE WHEN big_qty > 2147483647 THEN 2147483647 ELSE big_qty END AS INT)")])
def test_ntile_is_a_bigint_of_an_integer_count_on_postgres(count, written):
    text = item("NTILE(%s) OVER (ORDER BY line_no)" % count, "postgres", table="order_lines")
    assert text.endswith("CAST(NTILE(%s) OVER (ORDER BY line_no NULLS FIRST) AS BIGINT)" % written)
    assert "BIGINT" not in item("NTILE(3) OVER (ORDER BY line_no)", "oracle", table="order_lines")


@pytest.mark.parametrize("text", [
    "SELECT SUM(2147483647) OVER () + NTILE(1) OVER (ORDER BY n) AS v FROM (VALUES (1)) AS t(n)",
    "SELECT b + 2147483647 AS v FROM (SELECT NTILE(1) OVER (ORDER BY n) AS b FROM (VALUES (1)) AS t(n)) AS q",
    "DECLARE @n bigint = 4; SELECT NTILE(@n) OVER (ORDER BY n) * 2147483647 AS v FROM (VALUES (1)) AS t(n)"])
def test_a_step_with_an_ntile_is_a_bigint_on_postgres(text):
    assert re.search(r"CAST\(NTILE\([14]\) OVER \(ORDER BY n NULLS FIRST\) AS BIGINT\)", sql_of(text, "postgres"))


ONE_ROW = " HAVING COUNT(*) >= 0"


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("expression", [
    "MAX(name) + NULL", "'a' + NULL + CAST(MAX(customer_id) AS varchar(10))", "REPLACE(MAX(name), NULL, 'a')",
    "CHARINDEX(NULL, MAX(name))", "REPLICATE(MAX(name), NULL)", "STUFF(MAX(name), 0, 1, 'a')",
    "QUOTENAME(MAX(name), 'x')", "DATEFROMPARTS(NULL, MAX(customer_id), 1)", "CONVERT(int, COUNT(*), NULL)",
    "1 + CONVERT(int, MAX(customer_id), NULL)", "CONVERT(varchar(10), MAX(created_at), NULL)",
    "CONVERT(varchar(10), NULL, MAX(customer_id))", "ROUND(CAST(1 AS bit), 0, COALESCE(MAX(customer_id), 0))"])
def test_a_query_that_loses_its_last_aggregate_keeps_its_one_row(expression, target):
    assert sql_of("SELECT %s AS v FROM customers" % expression, target, "select").endswith(ONE_ROW)


@pytest.mark.parametrize("target", TARGETS)
def test_a_subquery_that_loses_its_last_aggregate_keeps_its_one_row(target):
    text = "SELECT 1 AS v FROM customers WHERE EXISTS (SELECT MAX(name) + NULL FROM customers WHERE 1 = 0)"
    assert sql_of(text, target, "select").endswith(" WHERE 1 = 0%s)" % ONE_ROW)
    sorted_text = "SELECT 1 AS v FROM customers ORDER BY MAX(name) + NULL"
    assert ONE_ROW in sql_of(sorted_text, target, "select")


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", [
    "SELECT COUNT(*) AS n, MAX(name) + NULL AS v FROM customers", "SELECT name + NULL AS v FROM customers",
    "SELECT MAX(name) + NULL AS v FROM customers GROUP BY city", "SELECT STDEV(customer_id) AS v FROM customers",
    "SELECT STRING_AGG(name, ',') AS v FROM customers", "SELECT VARP(customer_id) AS v FROM customers",
    "SELECT MAX(name) OVER () + NULL AS v FROM customers", "SELECT APPROX_COUNT_DISTINCT(city) AS v FROM customers",
    "SELECT (SELECT MAX(sku) FROM products) + NULL AS v FROM customers",
    "SELECT MAX(name) + NULL AS v FROM customers HAVING MAX(customer_id) > 1"])
def test_a_query_that_keeps_an_aggregate_or_never_had_one_has_no_new_condition(text, target):
    assert ONE_ROW not in sql_of(text, target, "select")


LIMIT = "CAST(9999999999 AS NUMERIC)"


@pytest.mark.parametrize("text, uses", [
    ("SELECT {key} + 1 AS v FROM orders GROUP BY {key}", 2),
    ("SELECT {key} AS v FROM orders GROUP BY {key} HAVING {key} + 1 > 0", 3),
    ("SELECT {key} AS v FROM orders GROUP BY {key} ORDER BY {key} * 2", 3),
    ("SELECT o.{key} + 1 AS v FROM orders AS o GROUP BY {key}", 2),
    ("SELECT y + 1 AS v FROM (SELECT {key} AS y FROM orders GROUP BY {key}) d", 2),
    ("SELECT {key} AS v FROM orders GROUP BY {key}", 0)])
@pytest.mark.parametrize("key", ["COALESCE(order_id, 9999999999)",
                                 "CASE WHEN order_id > 5 THEN 9999999999 ELSE order_id END"])
def test_a_wide_integer_has_one_form_in_a_group_key_and_its_uses_on_postgres(key, text, uses):
    text = text.replace("o.{key}", key.replace("order_id", "o.order_id")).replace("{key}", key)
    found = sql_of(text, "postgres", "select")
    assert found.count(LIMIT) == uses and found.count("9999999999") == (uses or 2)


ISNUMERIC_TEXTS = {"5\n": 0, "\n": 1, "5": 1, "\t1": 1, "1\t": 0, " 1 ": 1, "": 0, "   ": 0, "$": 1, "-$": 1, "1$": 0,
                   "1,000": 1, "1e5": 1, "1.,2": 1, "+-1": 0, "$5\t": 1, "5,\t": 1, "- 5\t": 1, "-\t": 1, "\t$5": 0,
                   "-\t5": 0, "\t5,": 0, "- 1e5": 0, "- 5": 1, "\t-5": 1, " 5\n ": 0, "$\t5": 0, "1e5\t": 0}


@pytest.mark.parametrize("target", TARGETS)
def test_isnumeric_takes_a_line_feed_or_a_tab_before_a_number_or_after_a_money(target):
    patterns = re.findall("'([^']+)'", item("ISNUMERIC(s)", target))
    number, money, plain = [re.compile(re.sub(r"(\\z|\$)$", r"\\Z", pattern.replace("[[:space:]]", r"\s")))
                             for pattern in patterns]
    for text, wanted in ISNUMERIC_TEXTS.items():
        assert bool(number.search(text) or money.search(text) and not plain.search(text)) == wanted, text
