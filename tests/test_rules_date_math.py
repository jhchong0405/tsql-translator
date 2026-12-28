import json
import re
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest

from tsql_translator import tsql, tsql_schema

CORPUS = Path(__file__).resolve().parent / "tsql_corpus"
FIXTURE = json.loads((CORPUS / "schema_fixture.json").read_text(encoding="utf-8"))["catalogues"]
SCHEMAS = {target: tsql_schema.build(FIXTURE["dates"][target]) for target in ("oracle", "postgres")}
both = pytest.mark.parametrize("target", ["oracle", "postgres"])


def run(statement, target, mode="read", schema=True):
    context = tsql.Context(target, mode, SCHEMAS[target] if schema else None, tsql.Options())
    return tsql.translate(statement, context)


def sql(statement, target, **options):
    result = run(statement, target, **options)
    assert result.ok, result.refusal
    return " ".join(result.sql.split())


def refusal(statement, target, **options):
    result = run(statement, target, **options)
    assert not result.ok, result.sql
    return result.refusal


def value(expression, target, **options):
    return sql("SELECT %s AS v" % expression, target, **options)


@both
@pytest.mark.parametrize("expression", [
    "DATEADD(month, 1, CAST('2079-06-01' AS smalldatetime))", "DATEADD(day, 30, CAST('2079-06-01' AS smalldatetime))",
    "DATEADD(second, 30, CAST('2079-06-06 23:59' AS smalldatetime))", "CAST('2079-06-01' AS smalldatetime) + 30"])
def test_a_smalldatetime_sum_has_the_exact_range(expression, target):
    found = value(expression, target)
    assert "< TIMESTAMP '1900-01-01 00:00:00'" in found and "> TIMESTAMP '2079-06-06 23:59:00'" in found


@both
def test_the_other_types_have_the_range_of_their_years(target):
    assert "- 5876) - 4123, 0)" in value("DATEADD(day, 1, CAST('2024-01-01' AS datetime))", target)
    assert "- 5000) - 4999, 0)" in value("DATEADD(day, 1, CAST('2024-01-01' AS date))", target)


GRID = ("datetime", "smalldatetime")
FINE = ("date", "datetime2(3)", "time(0)", "datetimeoffset(0)")
SAMPLES = {"datetime": "2024-01-31", "smalldatetime": "2024-01-31", "date": "2024-01-31",
           "datetime2(3)": "2024-01-31", "time(0)": "08:30", "datetimeoffset(0)": "2024-01-31 10:00:00 +08:00",
           "int": "1", "varchar(20)": "2024-01-31"}
PAIRS = [(left, sign, right) for left in SAMPLES for right in SAMPLES for sign in "+-"
         if left in GRID + FINE or right in GRID + FINE]


def outcome(left, sign, right, literal=True):
    if left in FINE or right in FINE:
        return "R43"
    if left in GRID and right in GRID:
        return "D21" if sign == "-" else "D04" if "datetime" in (left, right) else "R25"
    if "int" in (left, right) and (left in GRID or sign == "+"):
        return "D04"
    if "datetime" in (left, right) and (literal or "int" in (left, right)):
        return "D21" if sign == "-" else "D04"
    return "R25"


def written(kind):
    return "'%s'" % SAMPLES[kind] if kind.startswith("varchar") else "CAST('%s' AS %s)" % (SAMPLES[kind], kind)


def forms(left, sign, right):
    yield "SELECT %s %s %s AS v" % (written(left), sign, written(right))
    if "datetimeoffset(0)" not in (left, right):
        yield "DECLARE @a %s = '%s', @b %s = '%s'; SELECT @a %s @b AS v" % (left, SAMPLES[left], right, SAMPLES[right],
                                                                           sign)
    yield "SELECT x.a %s x.b AS v FROM (SELECT CAST('%s' AS %s) AS a, CAST('%s' AS %s) AS b) AS x" % (
        sign, SAMPLES[left], left, SAMPLES[right], right)


@both
@pytest.mark.parametrize("left, sign, right", PAIRS)
def test_every_pair_with_a_date_side_has_one_owner(left, sign, right, target):
    for statement in forms(left, sign, right):
        expected = outcome(left, sign, right, literal=" FROM " not in statement)
        result = run(statement, target)
        if expected.startswith("R"):
            assert not result.ok and result.refusal.id == expected, statement
        else:
            assert result.ok and expected in result.rules, statement


@both
@pytest.mark.parametrize("expression, expected", [
    ("dt - '1'", "R50"), ("dt + label", "R25"), ("CAST(dt AS smalldatetime) + '01:30'", "R25"),
    ("day_offset - CAST(dt AS smalldatetime)", "R25"), ("cal_date + dt", "R43"), ("cal_date - '2024-01-01'", "R43"),
    ("dt2 + '1'", "R43"), ("1 - cal_date", "R43"), ("cal_date + CAST('08:30' AS time)", "R43")])
def test_a_column_pair_is_refused(expression, expected, target):
    assert refusal("SELECT %s AS v FROM calendar" % expression, target).id == expected


@both
def test_a_null_and_an_unknown_type_keep_their_path(target):
    assert "NULL" in value("CAST('2024-01-31' AS datetime) + NULL", target)
    assert "customer_id" in sql("SELECT GETDATE() - customer_id AS v FROM orders", target, schema=False)


@both
def test_text_with_a_converted_date_is_a_text(target):
    assert "|| ' ' || '10:30'" in sql("SELECT CONVERT(varchar(10), dt, 120) + ' ' + '10:30' AS v FROM calendar", target)


STEP = "* 300) / 300"
YEARS = "- 5876) - 4123, 0)"
SMALL_YEARS = "> TIMESTAMP '2079-06-06 23:59:00'"


@both
def test_a_difference_is_on_the_datetime_grid_and_in_the_range(target):
    found = value("CAST('2024-01-02 00:00:00.997' AS datetime) - CAST('2024-01-01 00:00:00.003' AS datetime)", target)
    assert STEP in found and YEARS in found
    found = sql("SELECT v.a - v.b AS d FROM (VALUES (CAST('2024-01-02 00:00:00.997' AS datetime), CAST('2024-01-01' AS "
                "datetime))) AS v(a, b)", target)
    assert STEP in found and YEARS in found and "NUMTODSINTERVAL(v.a" not in found


@both
def test_a_difference_without_a_fraction_needs_no_rounding(target):
    found = value("CAST('2024-01-02' AS smalldatetime) - CAST('2024-01-01' AS smalldatetime)", target)
    assert STEP not in found and SMALL_YEARS in found and YEARS not in found
    if target == "oracle":
        found = sql("SELECT dt - CAST('2024-01-01' AS datetime) AS v FROM calendar", target)
        assert "NUMTODSINTERVAL(DT - DATE '2024-01-01', 'DAY')" in found and STEP not in found and YEARS in found
    else:
        found = sql("SELECT write_date - CAST('2024-01-01' AS datetime) AS v FROM pg_stamps", target)
        assert STEP not in found and YEARS in found


@both
@pytest.mark.parametrize("expression", [
    "TIMEFROMPARTS(1, 2, 3, 10, 1)", "TIMEFROMPARTS(1, 2, 3, 12345, 3)", "TIMEFROMPARTS(1, 2, 3, 5, 0)",
    "TIMEFROMPARTS(1, 2, 3, -5, 1)", "DATETIME2FROMPARTS(2024, 1, 1, 1, 2, 3, 5, 0)",
    "SMALLDATETIMEFROMPARTS(2079, 6, 7, 0, 0)", "DATETIMEFROMPARTS(1752, 12, 31, 0, 0, 0, 0)",
    "DATEFROMPARTS(2023, 2, 29)"])
def test_wrong_literal_parts_are_refused(expression, target):
    found = refusal("SELECT %s AS v" % expression, target)
    assert found.id == "R50" and "some of the arguments have values which are not valid" in found.message


@both
def test_a_wrong_literal_beside_a_runtime_part_is_refused(target):
    assert refusal("SELECT TIMEFROMPARTS(day_offset, 99, 0, 0, 0) AS v FROM calendar", target).id == "R50"
    statement = "SELECT DATETIME2FROMPARTS(2024, 2, 30, day_offset, 0, 0, 0, 0) AS v FROM calendar"
    assert refusal(statement, target).id == "R50"


@both
def test_the_border_values_of_the_fraction(target):
    assert "01:02:03.9'" in value("TIMEFROMPARTS(1, 2, 3, 9, 1)", target)
    assert "01:02:03.005'" in value("TIMEFROMPARTS(1, 2, 3, 5, 3)", target)
    assert "01:02:03'" in value("TIMEFROMPARTS(1, 2, 3, 0, 0)", target)


@both
@pytest.mark.parametrize("call, checks", [
    ("TIMEFROMPARTS(day_offset, 0, 0, 0, 0)", ["BETWEEN 0 AND 23"]),
    ("TIMEFROMPARTS(1, day_offset, day_offset, 0, 0)", ["BETWEEN 0 AND 59 AND"]),
    ("TIMEFROMPARTS(1, 2, 3, day_offset, 0)", ["IS NULL THEN NULL", "BETWEEN 0 AND 0"]),
    ("DATEFROMPARTS(YEAR(cal_date) + 1, 1, 1)", ["BETWEEN 1 AND 9999"]),
    ("DATETIMEFROMPARTS(YEAR(cal_date), 1, 1, 0, 0, 0, 0)", ["BETWEEN 1753 AND 9999"]),
    ("DATETIMEFROMPARTS(2024, 1, 1, 0, 0, 0, day_offset)", ["BETWEEN 0 AND 999"]),
    ("DATETIME2FROMPARTS(2024, 1, 1, 0, 0, 0, day_offset, 6)", ["BETWEEN 0 AND 999999"]),
    ("SMALLDATETIMEFROMPARTS(day_offset, 1, 1, 0, 0)", ["BETWEEN 1900 AND 2079", "* 10000 + 1 * 100 + 1 <= 20790606"])])
def test_a_runtime_part_has_its_range(call, checks, target):
    found = sql("SELECT %s AS v FROM calendar" % call, target)
    assert "Cannot construct data type" in found and all(check in found for check in checks)


@both
def test_a_part_that_is_always_valid_needs_no_check(target):
    found = sql("SELECT DATEFROMPARTS(YEAR(dt), MONTH(dt), 1) AS v FROM calendar", target)
    assert "BETWEEN" not in found and "Cannot construct" not in found


def test_postgres_cuts_the_seventh_digit_of_a_runtime_call():
    statement = "SELECT DATETIME2FROMPARTS(YEAR(cal_date), 12, 31, 23, 59, 59, %d, 7) AS v FROM calendar"
    found = run(statement % 9999999, "postgres")
    assert "59 + TRUNC(9999999 / 10.0) / 1000000" in found.sql and [n.id for n in found.warnings] == ["W09"]
    assert not run(statement % 1234560, "postgres").warnings
    assert "59 + 999 / 1000.0" in sql("SELECT TIMEFROMPARTS(DATEPART(hour, dt), 59, 59, 999, 3) AS v FROM calendar",
                                      "postgres")


def test_postgres_reads_a_random_part_once():
    found = value("DATEFROMPARTS(2024, CAST(RAND() * 12 AS int) + 1, 1)", "postgres")
    assert found.count("RANDOM()") == 1 and "tsqlx_p.month BETWEEN 1 AND 12" in found


@both
@pytest.mark.parametrize("text,moment", [("013:45", "13:45:00"), ("13:45Z", "13:45:00"), ("1:045PM", "13:45:00"),
                                         ("009PM", "21:00:00"), ("2024-02-29 13:45Z", None)])
def test_a_wide_clock_field_or_a_z_after_a_time_is_a_datetime(text, moment, target):
    assert value("ISDATE('%s')" % text, target).startswith("SELECT %d AS" % (moment is not None))
    found = value("TRY_CAST('%s' AS datetime)" % text, target)
    assert ("1900-01-01 " + moment if moment else "CAST(NULL AS TIMESTAMP)") in found


@both
def test_isdate_of_a_column_reads_the_same_clock_texts(target):
    found = sql("SELECT ISDATE(s) AS v FROM samples", target)
    pattern = re.search(r"WHEN (?:REGEXP_LIKE\(TRIM\(S\), '([^']*)'\) AND INSTR\(S, CHR\(10\)\) = 0|TRIM\(s\) ~ '([^']*)')"
                        r" THEN 1 ", found)
    pattern = pattern.group(1) or pattern.group(2)
    for text, read in (("013:45", True), ("13:45Z", True), ("1:045PM", True), ("009PM", True), ("13:45", True),
                       ("2024-02-29 13:45Z", False), ("25:00", False), ("13:60", False), ("2024", False)):
        assert bool(re.search(pattern, text)) == read


@both
def test_isdate_ends_at_the_last_datetime(target):
    for text, valid in (("9999-12-31 23:59:59.999", 0), ("9999-12-31 23:59:59.998", 1), ("9999-12-31 23:59:59.997", 1),
                        ("1752-12-31", 0), ("1753-01-01", 1)):
        assert value("ISDATE('%s')" % text, target).startswith("SELECT %d AS" % valid)
    assert "BETWEEN TIMESTAMP '1753-01-01 00:00:00' AND TIMESTAMP '9999-12-31 23:59:59.998' THEN 1 ELSE 0 END" \
        in sql("SELECT ISDATE(s) AS v FROM samples", target)


@both
@pytest.mark.parametrize("text, expected", [("13:45", 1), ("1:45PM", 1), ("2024-02-29T13:45:10Z", 1), ("25:00", 0),
                                            ("", 0), ("  ", 0), ("abc", 0), ("2024-02-30", 0)])
def test_isdate_of_a_literal(text, expected, target):
    assert "SELECT %d AS" % expected in value("ISDATE('%s')" % text, target)


@both
def test_parse_to_a_real_converts_a_float(target):
    found = value("PARSE('16777217' AS float(24))", target)
    assert ("TO_BINARY_FLOAT(16777216.0E0)" if target == "oracle" else "CAST(16777216.0E0 AS REAL)") in found
    assert "NULL" in value("TRY_PARSE('1e39' AS float(24))", target)


@both
@pytest.mark.parametrize("dtype", ["decimal(18,2)", "decimal(38,10)", "money", "smallmoney", "int"])
def test_parse_of_a_long_number_text(dtype, target):
    digits = "9" * 200
    assert "NULL" in value("TRY_PARSE('%s' AS %s)" % (digits, dtype), target)
    assert refusal("SELECT PARSE('%s' AS %s) AS v" % (digits, dtype), target).id == "R50"


@both
def test_parse_rounds_a_long_fraction(target):
    assert "CAST(1.00 AS" in value("PARSE('0.%s' AS decimal(18,2))" % ("9" * 200), target)


@both
def test_parse_refuses_a_number_text_far_below_its_type(target):
    for name, dtype in (("TRY_PARSE", "decimal(10,2)"), ("PARSE", "decimal(38,30)"), ("TRY_PARSE", "money")):
        found = refusal("SELECT %s('0.%s1' AS %s) AS v" % (name, "0" * 110, dtype), target)
        assert found.id == "R25" and "28 or more zeros after the point" in found.message
    assert "1.00" in value("TRY_PARSE('%s1' AS decimal(10,2))" % ("0" * 110), target)
    assert "0.0000" in value("TRY_PARSE('%s' AS money)" % ("0" * 110), target)
    assert "0.00" in value("TRY_PARSE('0.%s1' AS decimal(10,2))" % ("0" * 20), target)
    assert value("TRY_PARSE('0.%s1' AS float)" % ("0" * 110), target)


TIME = "CAST('13:45:10' AS time(0))"


@both
@pytest.mark.parametrize("style", [8, 24, 108, 14, 114])
def test_a_styled_time_text_has_the_length_of_its_type(style, target):
    for dtype in ("varchar(5)", "char(5)", "nvarchar(5)"):
        assert ", 1, 5)" in value("CONVERT(%s, %s, %d)" % (dtype, TIME, style), target)
    assert ", 1, 5)" not in value("CONVERT(varchar(8), %s, %d)" % (TIME, style), target)
    assert ", 1, 12)" in value("CONVERT(varchar(12), CAST('13:45:10.1234567' AS time), 114)", target)


@both
@pytest.mark.parametrize("expression, size", [
    ("CONVERT(char(12), dt, 112)", 12), ("CONVERT(char(12), cal_date, 103)", 12), ("CONVERT(char(30), dt, 120)", 30),
    ("CONVERT(char(9), CAST(dt AS time(0)), 108)", 9), ("CONVERT(char, dt, 109)", 30),
    ("CONVERT(char(23), dt, 126)", 23), ("CONVERT(char(19), dt, 126)", 19)])
def test_a_styled_char_text_is_padded(expression, size, target):
    unit = " CHAR" if target == "oracle" else ""
    assert " AS CHAR(%d%s))" % (size, unit) in sql("SELECT %s AS v FROM calendar" % expression, target)


@both
def test_a_styled_text_that_fits_is_not_cut(target):
    found = sql("SELECT CONVERT(varchar(10), cal_date, 23) AS a, CONVERT(char(8), dt, 112) AS b, CONVERT(varchar, dt2, "
                "109) AS c, CONVERT(varchar(max), dt, 126) AS d FROM calendar", target)
    assert "SUBSTR(" not in found and "AS CHAR(" not in found
    assert ", 1, 30)" in value("CONVERT(varchar, CAST('2024-02-29 13:45:10.1234567 +08:00' AS datetimeoffset(7)), 126)",
                               target)


@both
@pytest.mark.parametrize("dtype", ["text", "ntext"])
def test_a_date_does_not_convert_to_text_or_ntext(dtype, target):
    assert "Msg 529" in refusal("SELECT CONVERT(%s, dt, 112) AS v FROM calendar" % dtype, target).message


@both
@pytest.mark.parametrize("style", [21, 25, 121])
def test_style_121_is_the_text_without_a_style(style, target):
    for x, size in (("CAST(dt2 AS time)", 16), ("CAST(dt2 AS time(0))", 8), ("TODATETIMEOFFSET(dt2, '+08:00')", 40)):
        styled = sql("SELECT CONVERT(varchar(%d), %s, %d) AS v FROM calendar" % (size, x, style), target)
        assert styled == sql("SELECT CAST(%s AS varchar(%d)) AS v FROM calendar" % (x, size), target)


@both
@pytest.mark.parametrize("pattern", ["hh:mm", r"hh\:mm", "HH:mm", "c", "N2"])
def test_format_of_a_time_is_refused(pattern, target):
    for statement in ("SELECT FORMAT(CAST('17:35' AS time), '%s') AS v",
                      "SELECT FORMAT(x.t, '%s') AS v FROM (SELECT CAST(dt2 AS time) AS t FROM calendar) AS x",
                      "SELECT FORMAT(TIMEFROMPARTS(1, 2, 3, 0, 0), '%s') AS v"):
        found = refusal(statement % pattern, target)
        assert found.id == "R36" and "108" in found.message


@both
@pytest.mark.parametrize("value_sql", ["'2024-01-01'", "N'5'", "label", "CAST(1 AS bit)", "NEWID()"])
def test_format_takes_a_number_or_a_date(value_sql, target):
    for pattern in ("yyyy-MM-dd", "N2"):
        found = refusal("SELECT FORMAT(%s, '%s') AS v FROM calendar" % (value_sql, pattern), target)
        assert found.id == "R25" and "Msg 8116" in found.message


@both
def test_format_of_a_date_and_of_a_number(target):
    found = sql("SELECT FORMAT(cal_date, 'yyyy-MM-dd') AS a, FORMAT(day_offset, 'D5') AS b, FORMAT(NULL, 'yyyy') AS c "
                "FROM calendar", target)
    assert "'YYYY-MM-DD')" in found and "00000')" in found


@both
def test_a_standard_number_format_of_an_unknown_type_is_a_number(target):
    statement = "SELECT FORMAT(order_id, '%s') AS v FROM orders"
    for pattern in ("D5", "d5"):
        assert "00000')" in sql(statement % pattern, target, schema=False)
    assert "'YYYY-MM')" in sql(statement % "yyyy-MM", target, schema=False)
    assert refusal(statement % "H1", target, schema=False).id == "R36"


def formatted(pattern):
    return "SELECT FORMAT(dt2, N'%s') AS v FROM calendar" % pattern.replace("'", "''")


@both
@pytest.mark.parametrize("pattern", ["yyyyy-MM", "%dd", "%fff", "%%d", "yyyy%", "%'", "yyyy\\", "yyyy 'x", "yyyy 'x\\'",
                                     "dd''ddd"])
def test_a_pattern_that_no_mask_reproduces_is_refused(pattern, target):
    assert refusal(formatted(pattern), target).id == "R36"


@both
@pytest.mark.parametrize("pattern, mask", [("%d", "FMDD"), ("%M", "FMMM"), ("dd%-MM", "DD-MM"),
                                           ("dd 'o\\f'", 'DD "of"'), ("\\yyyy", '"y"YYYY'), ("yyyy''MM", "YYYYMM"), ("yyy", "YYYY")])
def test_the_escapes_of_a_pattern(pattern, mask, target):
    assert "'%s')" % mask in sql(formatted(pattern), target)


@both
@pytest.mark.parametrize("pattern, mask", [("yyyy\u5e74MM\u6708dd\u65e5", 'YYYY"\u5e74"MM"\u6708"DD"\u65e5"'),
                                           ("dd MMM yyyy '\u00e0' HH", 'DD Mon YYYY "\u00e0" HH24'),
                                           ("yyyy_MM", 'YYYY"_"MM'),
                                           ("yyyy-MM/dd HH:mm.ss,yy;", "YYYY-MM/DD HH24:MI.SS,YY;")])
def test_the_text_of_a_pattern_is_quoted(pattern, mask, target):
    assert "'%s'" % mask in sql(formatted(pattern), target)


def test_a_backslash_in_the_text_of_a_pattern():
    assert """'YYYY"\\"MM'""" in sql(formatted("yyyy\\\\MM"), "oracle")
    assert """'YYYY"\\\\"MM'""" in sql(formatted("yyyy\\\\MM"), "postgres")


def test_postgres_counts_the_boundaries_of_an_offset_value_in_utc():
    for part in ("year", "quarter", "month", "day", "week", "hour", "minute", "second"):
        found = sql("SELECT DATEDIFF(%s, TODATETIMEOFFSET(dt2, '+08:00'), dt2) AS v FROM calendar" % part, "postgres")
        assert found.count("(dt2 AT TIME ZONE INTERVAL '+08:00')") == found.count("AT TIME ZONE 'UTC'") > 0
    assert "AT TIME ZONE" not in sql("SELECT DATEDIFF(day, dt, dt2) AS v FROM calendar", "postgres")


@pytest.mark.parametrize("part", ["year", "quarter", "month", "week", "day", "hour"])
def test_postgres_gives_datediff_its_type(part):
    found = sql("SELECT DATEDIFF_BIG(%s, dt, dt2) AS v FROM calendar" % part, "postgres")
    assert " AS BIGINT) AS v" in found
    found = sql("SELECT DATEDIFF(%s, dt, dt2) AS v FROM calendar" % part, "postgres")
    assert "BIGINT" not in found


@both
@pytest.mark.parametrize("part", ["hour", "minute", "second", "millisecond", "microsecond", "nanosecond"])
def test_datediff_of_two_times_reads_them_on_one_day(part, target):
    found = value("DATEDIFF(%s, CAST('10:00' AS time), CAST('12:30' AS time))" % part, target)
    assert "1900-01-01" in found and "12:30:00" in found and "10:00:00" in found


@both
@pytest.mark.parametrize("call", ["DATEDIFF(day, CAST('10:00' AS time), CAST('12:30' AS time))",
                                  "DATEDIFF(minute, CAST('10:00' AS time), dt)",
                                  "DATEDIFF(minute, CAST('10:00' AS time), '12:30')",
                                  "DATEADD(hour, 1, CAST('10:00' AS time))"])
def test_the_other_time_arithmetic_is_refused(call, target):
    assert refusal("SELECT %s AS v FROM calendar" % call, target).id == "R41"


@both
@pytest.mark.parametrize("call", [
    "DATETRUNC(year, {})", "DATETRUNC(day, {})", "DATETRUNC(week, {})", "DATENAME(month, {})", "DATENAME(weekday, {})",
    "DATENAME(year, {})", "DATEPART(month, {})", "EOMONTH({})", "EOMONTH({}, 1)"])
def test_a_time_has_no_date_part(call, target):
    for x in ("CAST('13:45:10' AS time(0))", "CAST(dt2 AS time)"):
        assert refusal("SELECT %s AS v FROM calendar" % call.format(x), target).id == "R25"


@both
@pytest.mark.parametrize("part, name", [("hour", "HOUR"), ("minute", "MINUTE")])
def test_datename_of_the_hour_of_a_time(part, name, target):
    found = value("DATENAME(%s, CAST('13:45:10' AS time(0)))" % part, target)
    assert ("SUBSTR('13:45:10'" if target == "oracle" else "EXTRACT(%s FROM TIME '13:45:10')" % name) in found


def test_postgres_gives_no_offset_for_a_null_value():
    found = sql("SELECT DATEPART(tzoffset, TODATETIMEOFFSET(dt2, '+08:00')) AS v FROM calendar", "postgres")
    assert "CASE WHEN dt2 IS NOT NULL THEN CAST(EXTRACT(EPOCH FROM INTERVAL '+08:00') / 60 AS INT) END" in found
    assert "CASE" not in value("DATEPART(tzoffset, SYSDATETIMEOFFSET())", "postgres")


def test_datename_of_the_offset():
    statement = "SELECT DATENAME(tzoffset, TODATETIMEOFFSET(dt2, '-05:30')) AS v FROM calendar"
    assert "TO_CHAR(FROM_TZ(CAST(DT2 AS TIMESTAMP), '-05:30'), 'TZH:TZM')" in sql(statement, "oracle")
    found = sql(statement, "postgres")
    assert "CASE WHEN dt2 IS NOT NULL THEN" in found and "'HH24:MI')" in found


@both
@pytest.mark.parametrize("x", ["cal_date", "dt", "CAST(dt AS smalldatetime)", "dt2", "'2024-01-01 01:00 +08:00'"])
def test_datename_of_the_offset_of_another_type_is_refused(x, target):
    assert refusal("SELECT DATENAME(tzoffset, %s) AS v FROM calendar" % x, target).id == "R25"


@both
@pytest.mark.parametrize("call", ["EOMONTH(cal_date, 1)", "EOMONTH(cal_date, -1)"])
def test_a_moved_date_stays_in_the_years_of_its_type(call, target):
    assert "- 5000) - 4999, 0)" in sql("SELECT %s AS v FROM calendar" % call, target)


@both
@pytest.mark.parametrize("datefirst, moved", [(2, 1), (3, 2), (7, 6)])
@pytest.mark.parametrize("x, column, first", [
    ("cal_date", "cal_date", "0001-01"), ("dt2", "dt2", "0001-01"), ("dt", "dt", "1753-01"),
    ("CAST(dt AS smalldatetime)", "", "1900-01")])
def test_a_week_that_starts_before_its_type_raises(x, column, first, datefirst, moved, target):
    found = sql("SET DATEFIRST %d; SELECT DATETRUNC(week, %s) AS v FROM calendar" % (datefirst, x), target)
    assert " < DATE '%s-%02d' THEN 1 ELSE 0 END * " % (first, 1 + moved) in found
    assert (") - %d, 'IW') + %d)" if target == "oracle" else "- INTERVAL '%d day') + INTERVAL '%d day'") % (
        moved, moved) in found
    if column:
        assert found.lower().count(column + " ") + found.lower().count(column + ")") == 2


@both
def test_a_date_that_cannot_leave_its_type_has_no_check(target):
    found = sql("SELECT EOMONTH(cal_date) AS a, DATETRUNC(iso_week, cal_date) AS b, DATETRUNC(month, dt) AS c FROM "
                "calendar", target)
    assert "GREATEST(" not in found
    assert "GREATEST(" not in sql("SET DATEFIRST 1; SELECT DATETRUNC(week, cal_date) AS v FROM calendar", target)


@both
@pytest.mark.parametrize("call, moved", [
    ("DATEADD(dd, 0, DATEDIFF(dd, 0, dt))", "DATEADD(dd, 0, DATEADD(dd, DATEDIFF(dd, 0, dt), 0))"),
    ("DATEADD(hour, 6, day_offset)", "DATEADD(hour, 6, DATEADD(day, day_offset, 0))"),
    ("DATEPART(year, day_offset)", "DATEPART(year, DATEADD(day, day_offset, 0))"),
    ("DATEDIFF(day, day_offset, dt)", "DATEDIFF(day, DATEADD(day, day_offset, 0), dt)")])
def test_an_integer_date_is_whole_days_from_1900(call, moved, target):
    statement = "SELECT %s AS v FROM calendar"
    assert sql(statement % call, target).replace(" ", "") == sql(statement % moved, target).replace(" ", "")


@both
def test_eomonth_of_an_integer_is_refused(target):
    assert "Msg 8116" in refusal("SELECT EOMONTH(day_offset) AS v FROM calendar", target).message


@both
@pytest.mark.parametrize("style", [0, 103, 120, 126])
def test_a_null_with_a_style_has_a_type(style, target):
    found = value("CONVERT(varchar(10), NULL, %d)" % style, target)
    assert found.startswith("SELECT CAST(NULL AS VARCHAR") and "TO_CHAR" not in found


@both
@pytest.mark.parametrize("style, mask", [(1, "999,990.00"), (3, "999,990.00"), (21, "999,990.00"), (120, "999,990.00"),
                                         (128, "999,990.00"), (2, "9990.0000"), (126, "9990.0000")])
def test_a_money_value_with_a_style(style, mask, target):
    found = sql("SELECT CONVERT(varchar(40), CAST(dt2 AS date), 23) AS a, CONVERT(varchar(40), $1234.5678, %d) AS b, "
                "CONVERT(varchar(8), CAST(1234.5 AS money), %d) AS c FROM calendar" % (style, style), target)
    assert found.count(mask + "')") == 4 and found.count("> 8 THEN") == 1


@both
def test_style_0_of_a_money_value_is_its_text(target):
    for dtype in ("varchar(40)", "char(10)"):
        assert value("CONVERT(%s, $1234.5678, 0)" % dtype, target) == value("CAST($1234.5678 AS %s)" % dtype, target)


@both
@pytest.mark.parametrize("call", ["CONVERT(char(20), $1, 1)", "TRY_CONVERT(varchar(20), $1, 1)",
                                  "CONVERT(varchar(20), $1, 4)", "CONVERT(varchar(20), 1.5E0, 1)", "CONVERT(varchar(20), 1.5E0, 0)"])
def test_the_other_number_styles_are_refused(call, target):
    assert refusal("SELECT %s AS v" % call, target).id == "R25"


@both
@pytest.mark.parametrize("x", ["cal_date", "dt", "dt2", "CAST(dt2 AS time(3))", "TODATETIMEOFFSET(dt2, '+08:00')"])
def test_string_agg_reads_the_text_of_a_date_or_time(x, target):
    text = sql("SELECT CAST(%s AS varchar(40)) AS v FROM calendar" % x, target)
    text = text[len("SELECT "):text.index(" AS \"v\"" if target == "oracle" else " AS v FROM")]
    for order in ("", " WITHIN GROUP (ORDER BY day_offset)"):
        found = sql("SELECT STRING_AGG(%s, ',')%s AS v FROM calendar" % (x, order), target)
        assert "".join(text.split()) in "".join(found.split())


@both
def test_the_last_day_of_a_smalldatetime_from_its_parts(target):
    statement = "SELECT SMALLDATETIMEFROMPARTS(%s, 8, 1, 0, 0) AS v FROM calendar"
    for year in ("YEAR(dt)", "day_offset"):
        assert "* 10000 + 8 * 100 + 1 <= 20790606" in sql(statement % year, target)
    assert refusal(statement % 2079, target).id == "R50"


@both
@pytest.mark.parametrize("expression, moved", [
    ("dt - '2024-01-01'", "dt - CAST('2024-01-01' AS datetime)"), ("dt + (N'01:30')", "dt + CAST('01:30' AS datetime)"),
    ("'01:30' + dt", "CAST('01:30' AS datetime) + dt"), ("dt + ''", "dt + CAST('1900-01-01' AS datetime)"),
    ("45000 - dt", "CAST('2023-03-17' AS datetime) - dt"), ("day_offset - dt", "DATEADD(day, day_offset, 0) - dt"),
    ("day_offset / 2.0 - dt", "CAST(day_offset / 2.0 AS datetime) - dt")])
def test_an_operand_beside_a_datetime_converts_to_datetime(expression, moved, target):
    found = [sql("SELECT %s AS v FROM calendar" % text, target) for text in (expression, moved)]
    assert "".join(found[0].split()) == "".join(found[1].split())


@both
def test_the_sum_of_two_datetimes_counts_from_1900(target):
    found = value("CAST('2024-01-31 00:00:00.003' AS datetime) + CAST('10:30' AS datetime)", target)
    assert "- TIMESTAMP '1900-01-01 00:00:00')" in found and STEP in found and YEARS in found


@both
def test_a_fraction_of_a_day_is_whole_steps_of_the_grid(target):
    assert "ROUND(0.000694 * 25920000) / 300" in value("CAST('2024-01-01 00:00:00.997' AS datetime) + 0.000694", target)
    for expression in ("CAST('2024-01-01' AS datetime) + 2", "CAST('2024-01-01' AS smalldatetime) + 0.5"):
        assert "25920000" not in value(expression, target)


@both
@pytest.mark.parametrize("part, oracle, postgres", [
    ("hour", "SUBSTR('13:45:10.5', 1, 2) || ':00:00' END", "DATE_TRUNC('hour', DATE '1900-01-01' + "),
    ("minute", "SUBSTR('13:45:10.5', 1, 5) || ':00' END", "DATE_TRUNC('minute', DATE '1900-01-01' + "),
    ("second", "SUBSTR('13:45:10.5', 1, 8)", "DATE_TRUNC('second', DATE '1900-01-01' + "),
    ("millisecond", "SUBSTR('13:45:10.5', 9, 4)", "DATE_TRUNC('milliseconds', DATE '1900-01-01' + ")])
def test_datetrunc_of_a_time(part, oracle, postgres, target):
    found = value("DATETRUNC(%s, CAST('13:45:10.5' AS time(3)))" % part, target)
    assert (oracle if target == "oracle" else postgres) in found


@both
@pytest.mark.parametrize("part", ["microsecond", "nanosecond", "day"])
def test_datetrunc_of_a_time_with_a_part_it_does_not_have(part, target):
    assert "Msg 9810" in refusal("SELECT DATETRUNC(%s, CAST('13:45:10.5' AS time(3))) AS v" % part, target).message


TWO_TYPES = {
    "postgres": {"kind": "postgres", "tables": [{"name": "spans", "columns": [
        {"name": "s", "type": "varchar(40)"}, {"name": "ns", "type": "varchar(40)"}, {"name": "n", "type": "integer"},
        {"name": "d_dt", "type": "timestamp(3)", "tsql_type": "datetime"},
        {"name": "d_dtm", "type": "timestamp(3)", "tsql_type": "datetime"}]}]},
    "oracle": {"kind": "oracle", "home": "ORCL", "account": "APP", "objects": [
        {"db": "ORCL", "owner": "APP", "name": "SPANS", "type": "TABLE", "columns": [
            {"name": "S", "data_type": "VARCHAR2(40)"}, {"name": "NS", "data_type": "NVARCHAR2(40)"},
            {"name": "N", "data_type": "NUMBER(10)"}, {"name": "D_DT", "data_type": "DATE", "tsql_type": "datetime"},
            {"name": "D_DTM", "data_type": "TIMESTAMP(3)", "tsql_type": "datetime"}]}]}}
SPANS = {target: tsql_schema.build(document) for target, document in TWO_TYPES.items()}


def span(items, target):
    result = tsql.translate("SELECT %s FROM spans" % items, tsql.Context(target, "read", SPANS[target], tsql.Options()))
    assert result.ok, result.refusal
    return " ".join(result.sql.split())


LAST_DAY = "DATEADD(day, -1, DATEADD(month, 1, DATEFROMPARTS(LEFT(%s, 4), SUBSTRING(%s, 5, 2), 1)))"


@both
@pytest.mark.parametrize("items", [
    "AVG(ROUND(CAST((GETDATE() - d_dt) AS float) * 24, 2)) AS v",
    "ROUND(SUM(CAST((d_dtm - d_dt) AS float) * 24), 2) AS v",
    "CAST(s AS datetime) - CAST(ns AS datetime) AS v",
    "DATETRUNC(week, CAST(s AS datetime)) AS a, DATETRUNC(week, CAST(ns AS datetime)) AS b",
    "%s AS a, %s AS b, DATEADD(month, 1, DATEFROMPARTS(LEFT(s, 4), SUBSTRING(s, 5, 2), 1)) AS c" % (
        LAST_DAY % ("s", "s"), LAST_DAY % ("ns", "ns"))])
def test_a_statement_with_a_repeated_date_operand_translates(items, target):
    span(items, target)


@both
def test_the_range_of_a_difference_is_read_before_its_rounding(target):
    found = span("d_dtm - d_dt AS v", target)
    assert found.count("* 300) / 300") == 1 and found.count("- 5876) - 4123, 0)") == 1
    days = span("CAST(d_dtm - d_dt AS float) AS v", target)
    assert days.count(" * 300)") == 1 and "/ 300" not in days and "- 5876) - 4123, 0)" in days


@both
def test_the_day_number_of_a_difference_before_the_year_1753_raises(target):
    for items in ("CAST(CAST('1753-01-01' AS datetime) - CAST('2024-01-01' AS datetime) AS float) AS v",
                  "CAST((d_dt - d_dtm) AS float) AS v"):
        assert "- 5876) - 4123, 0) * " in span(items, target)


@both
def test_the_checks_of_a_text_part_read_the_text(target):
    text = "SUBSTR(S, 1, 4)" if target == "oracle" else "LEFT(CAST(s AS TEXT), 4)"
    found = span("DATEFROMPARTS(LEFT(s, 4), n, DAY(d_dt)) AS v", target)
    assert found.index(" BETWEEN 1 AND 9999 AND ") < found.index(" WHEN %s IS NULL OR " % text)
    assert found.count(" IS NOT NULL THEN ") == 1 and ("|| TO_CHAR(%s)" if target == "oracle" else
                                                       "|| CAST(%s AS TEXT)") % text in found
    numbers = span("DATEFROMPARTS(n, n, 1) AS v", target)
    assert numbers.index(" IS NULL THEN NULL WHEN ") < numbers.index(" BETWEEN 1 AND 9999 AND ")


MOMENT = r"(?:TIMESTAMP|DATE|TO_DATE\()? ?'2024-01-01(?: 10:00:([0-9.]+))?'(?:, 'YYYY-MM-DD HH24:MI:SS'\))?"


def computed(text):
    expression = text.split("SELECT ", 1)[1].rsplit(" AS ", 1)[0]
    expression = re.sub(r"TRUNC\(%s, 'MI'\)" % MOMENT, "0", expression)
    expression = re.sub(r"CAST\((%s) AS TIMESTAMP\(9\)\)" % MOMENT, r"\1", expression)
    expression = re.sub(r"EXTRACT\((?:SECOND|EPOCH) FROM %s\)" % MOMENT, r"\1", expression)
    expression = re.sub(r"CAST\(|MOD\(", "(", re.sub(r" AS (?:BIGINT|INT)\)", ")", expression))
    expression = re.sub(r"\b[0-9]+(?:\.[0-9]+)?\b", r"D('\g<0>')", expression)
    return int(eval(expression, {"D": Decimal, "FLOOR": lambda x: x.to_integral_value(ROUND_FLOOR),
                                 "ROUND": lambda x: x.to_integral_value(ROUND_HALF_UP)}))


def clock(text):
    return "CAST('2024-01-01 10:00:%s' AS datetime)" % text


@both
@pytest.mark.parametrize("start,end,milli,micro,nano", [
    ("00", "00.003", 3, 3333, 3333333), ("00", "00.007", 6, 6666, 6666666), ("00.003", "00.007", 3, 3333, 3333333),
    ("00.997", "01", 4, 3334, 3333334), ("00", "00.997", 996, 996666, 996666666),
    ("00.007", "00.003", -3, -3333, -3333333)])
def test_a_difference_of_two_datetimes_counts_whole_ticks(start, end, milli, micro, nano, target):
    for part, count in (("millisecond", milli), ("microsecond", micro), ("nanosecond", nano)):
        statement = "SELECT DATEDIFF_BIG(%s, %s, %s) AS v" % (part, clock(start), clock(end))
        assert computed(sql(statement, target)) == count
        assert not run(statement, target).warnings


@both
@pytest.mark.parametrize("text,milli,micro,nano", [("00.003", 3, 3333, 3333333), ("00.007", 6, 6666, 6666666),
                                                   ("00.997", 996, 996666, 996666666)])
def test_the_fraction_of_a_datetime_is_that_of_its_tick(text, milli, micro, nano, target):
    for part, count in (("millisecond", milli), ("microsecond", micro), ("nanosecond", nano)):
        found = value("DATEPART(%s, %s)" % (part, clock(text)), target)
        assert computed(found.replace(", 1000", ") % (1000")) == count
        assert "* 300) * " in value("DATENAME(%s, %s)" % (part, clock(text)), target)


@both
def test_a_datetime2_side_of_a_difference_keeps_its_digits(target):
    fine = "CAST('2024-01-01 10:00:00.007' AS datetime2(3))"
    found = value("DATEDIFF_BIG(microsecond, %s, %s)" % (clock("00.007"), fine), target)
    assert found.count("* 300) * ") == 1 and "* 1000000" in found
    assert "* 300)" not in value("DATEDIFF_BIG(microsecond, %s, %s)" % (fine, fine), target)


def test_a_datetime_column_of_a_target_keeps_the_text_of_its_storage():
    found = sql("SELECT DATEDIFF(millisecond, write_date, write_date) AS v FROM pg_stamps", "postgres")
    assert "* 300)" not in found and "DATE_TRUNC('milliseconds', " in found
    assert "* 300)" not in sql("SELECT DATEDIFF(millisecond, dt, dt) AS v FROM calendar", "oracle")


@both
@pytest.mark.parametrize("start,count,end", [("00.003", 5, "00.010"), ("00", 1, "00.000"), ("00", 2, "00.003"),
                                             ("00.007", 5, "00.013"), ("00.007", -5, "00.000"),
                                             ("00.997", 1, "00.997")])
def test_dateadd_adds_milliseconds_in_whole_ticks(start, count, end, target):
    found = value("DATEADD(millisecond, %d, %s)" % (count, clock(start)), target)
    step = re.search(r"ROUND\((-?[0-9]+) \* 0\.3\) / 300", found)
    assert int(step.group(1)) == count
    half_up = (Decimal(start) * 300).to_integral_value(ROUND_HALF_UP)
    ticks = half_up + (Decimal(count) * Decimal("0.3")).to_integral_value(ROUND_HALF_UP)
    assert (ticks / 300).quantize(Decimal("0.001"), ROUND_HALF_UP) == Decimal(end)
    assert "* 0.3) / 300" in sql("SELECT DATEADD(ms, day_offset, %s) AS v FROM calendar" % clock(start), target)
    assert "* 0.3)" not in value("DATEADD(ms, 5, CAST('2024-01-01' AS datetime2(3)))", target)


@both
def test_eomonth_of_a_null_offset_moves_no_month(target):
    alone = value("EOMONTH(CAST('2024-01-31' AS date))", target)
    for offset in ("CAST(NULL AS int)", "NULL"):
        assert value("EOMONTH(CAST('2024-01-31' AS date), %s)" % offset, target) == alone
    offset = "COALESCE(DAY_OFFSET, 0)" if target == "oracle" else "COALESCE(day_offset, 0)"
    assert offset in sql("SELECT EOMONTH(cal_date, day_offset) AS v FROM calendar", target)
    for count in ("1", "-1", "CAST(2 AS bigint)", "CAST(1 AS bit)"):
        assert "COALESCE" not in sql("SELECT EOMONTH(cal_date, %s) AS v FROM calendar" % count, target)
    for count in ("NULLIF(1, 1)", "(SELECT MAX(day_offset) FROM calendar)", "CASE WHEN 1 = 0 THEN 2 END"):
        assert "COALESCE(" in sql("SELECT EOMONTH(cal_date, %s) AS v FROM calendar" % count, target)


@both
def test_the_difference_of_two_smalldatetimes_has_the_range_of_smalldatetime(target):
    found = value("CAST('2024-01-01' AS smalldatetime) - CAST('2024-01-02' AS smalldatetime)", target)
    assert "< TIMESTAMP '1900-01-01 00:00:00'" in found and SMALL_YEARS in found
    mixed = value("CAST('2024-01-01' AS datetime) - CAST('2024-01-02' AS smalldatetime)", target)
    assert SMALL_YEARS not in mixed and YEARS in mixed


@both
def test_a_small_negative_money_value_keeps_its_sign(target):
    column = "CREDIT_LIMIT" if target == "oracle" else "credit_limit"
    sign = "CASE WHEN %s < 0 AND %s > -0.005 THEN '-0.00' ELSE " % (column, column)
    for expression in ("CONVERT(varchar(40), credit_limit, 0)", "CONVERT(varchar(40), credit_limit, 1)",
                       "CONCAT(credit_limit, 'x')"):
        assert sign in sql("SELECT %s AS v FROM customers" % expression, target)
    assert "-0.005" not in sql("SELECT CONVERT(varchar(40), credit_limit, 2) AS v FROM customers", target)
    assert "-0.005" not in value("CONVERT(varchar(40), $1.50, 1)", target)


def test_oracle_rounds_a_derived_datetime_that_can_have_a_fraction():
    found = sql("SELECT CAST(t.d AS datetime2(0)) AS v FROM (VALUES (CAST('1999-12-31 10:00:00.500' AS datetime))) "
                "AS t(d)", "oracle")
    assert "CAST(t.d AS TIMESTAMP(0))" not in found and "ROUND(EXTRACT(SECOND FROM " in found
    assert "CAST(DT AS TIMESTAMP(0))" in sql("SELECT CAST(dt AS datetime2(0)) AS v FROM calendar", "oracle")


def test_oracle_folds_the_week_of_a_literal_date_before_its_gregorian_calendar():
    for part, day, first in (("week", "0001-01-07", "0001-01-07"), ("iso_week", "0001-01-01", "0001-01-01"),
                             ("iso_week", "1500-03-01", "1500-02-26"), ("week", "1500-03-01", "1500-02-25")):
        assert "SELECT DATE '%s' AS" % first in value("DATETRUNC(%s, CAST('%s' AS date))" % (part, day), "oracle")
    assert "SELECT TIMESTAMP '1500-02-26 00:00:00' AS" \
        in value("DATETRUNC(iso_week, CAST('1500-03-01 13:45' AS datetime2(0)))", "oracle")
    assert "TRUNC(DATE '1582-10-15', 'IW')" in value("DATETRUNC(iso_week, CAST('1582-10-15' AS date))", "oracle")
    assert "'IW'" in value("DATETRUNC(week, CAST('0001-01-01' AS date))", "oracle")
    assert "DATE_TRUNC('week'" in value("DATETRUNC(iso_week, CAST('0001-01-01' AS date))", "postgres")


OFFSET_VALUES = ("CAST('2024-01-01 12:00:00.123 +08:00' AS datetimeoffset(3))", "SYSDATETIMEOFFSET()",
                 "TODATETIMEOFFSET(dt2, '+08:00')", "(dt2 AT TIME ZONE 'UTC')")


@both
@pytest.mark.parametrize("part,digits", [("millisecond", "1000"), ("microsecond", "1000000"),
                                         ("nanosecond", "1000000")])
def test_a_datetimeoffset_value_has_a_fraction(part, digits, target):
    for x in OFFSET_VALUES:
        for call in ("DATEPART", "DATENAME"):
            found = sql("SELECT %s(%s, %s) AS v FROM calendar" % (call, part, x), target)
            assert ("EXTRACT(SECOND FROM " if target == "oracle" else "EXTRACT(MICROSECONDS FROM ") in found
            assert target == "oracle" or ", %s)" % digits in found


@both
def test_a_case_of_the_user_is_a_part_and_not_its_text(target):
    call = "DATEFROMPARTS(CASE WHEN t.a IS NOT NULL THEN t.b END, 1, 1)"
    found = sql("SELECT %s AS v FROM (VALUES (1, CAST(NULL AS int))) AS t(a, b)" % call, target)
    part = "CASE WHEN NOT t.a IS NULL THEN t.b END"
    assert "SELECT CASE WHEN %s IS NULL THEN NULL WHEN %s BETWEEN 1 AND 9999 THEN " % (part, part) in found


@both
def test_eomonth_of_a_part_of_a_null_date_moves_no_month(target):
    for offset in ("MONTH(TRY_CAST('bad' AS date))", "MONTH(@d)", "DATEDIFF(month, @d, '20240101')"):
        found = sql("DECLARE @d date; SELECT EOMONTH(CAST('20240201' AS date), %s) AS v" % offset, target)
        assert "COALESCE(" in found and ", 0)" in found[found.index("COALESCE("):]
    assert "COALESCE" not in value("EOMONTH(CAST('20240201' AS date), MONTH(CAST('20240201' AS date)))", target)
