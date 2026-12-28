import json
import re
from pathlib import Path

import pytest

from tsql_translator import tsql, tsql_date_text, tsql_schema, tsql_zones_data

CORPUS = Path(__file__).resolve().parent / "tsql_corpus"
FIXTURE = json.loads((CORPUS / "schema_fixture.json").read_text(encoding="utf-8"))["catalogues"]
SCHEMAS = {target: tsql_schema.build(FIXTURE["dates"][target]) for target in ("oracle", "postgres")}
TARGETS = ("oracle", "postgres")
both = pytest.mark.parametrize("target", TARGETS)
MAX_ORACLE_PATTERN = 512
UTC_ZERO = {"oracle": "'+00:00')", "postgres": "AT TIME ZONE INTERVAL '+00:00'"}


def run(statement, target):
    return tsql.translate(statement, tsql.Context(target, "read", SCHEMAS[target], tsql.Options()))


def sql(statement, target):
    result = run(statement, target)
    assert result.ok, (statement, result.refusal)
    return " ".join(result.sql.split())


def value(expression, target):
    return sql("SELECT %s AS v" % expression, target)


def refused(statement, target, code):
    result = run(statement, target)
    assert not result.ok and result.refusal.id == code, (statement, result.sql, result.refusal)
    return result.refusal


UNREAD_TEST = re.compile(r"REGEXP_REPLACE\(REGEXP_REPLACE\(tsqlx_s\.s, '([^']*)', ''\), '([^']*)', '#', 'i'\) "
                         r"~ '([^']*)'")
BRANCH_TEST = re.compile(r"WHEN tsqlx_s\.s ~ '([^']*)' THEN")


def unread_in_column(expression):
    found = sql("SELECT %s AS v FROM samples" % expression, "postgres")
    unread = UNREAD_TEST.search(found)
    clock, months, test = unread.groups()
    branches = BRANCH_TEST.findall(found[:unread.start()])
    assert len(branches) >= 5

    def raises(text):
        if any(re.search(branch, text) for branch in branches):
            return False
        bare = re.sub(months, "#", re.sub(clock, "", text), count=1, flags=re.IGNORECASE)
        return re.search(test, bare) is not None
    return raises


TWO_DIGIT_YEARS = ("29-Feb-24", "29 Feb 24", "Feb 29, 24", "Feb 29 24", "29-Feb-24 13:45")
MONTHS_WITHOUT_DAY = ("Feb 2024", "February, 2024", "2024 Feb", "Feb,2024", "Feb 2024 1:45PM")
OTHER_ORDERS = ("2024 29 Feb", "29 2024 Feb", "Feb 2024 29", "29Feb2024", "29/Feb/2024")
OLD_TYPE_MONTHS = (("2024-Feb", "2024-02-01"), ("29, Feb 2024", "2024-02-29"), ("2024 Feb, 29", "2024-02-29"))
SIX_DIGITS = ("240229", "000101", "240229 13:45")
MONTH_TEXTS = ("29 24 Feb", "2024-Feb-29", "Feb/29/2024")
MONTH_PREFIXES = ("Sept 3 2024", "3 Sept 2024", "2024 Sept 3", "Febr 3 2024", "Janua 3 2024", "Septem 3 2024",
                  "Marc 3 2024", "Sept. 3 2024", "Se 3 2024", "Sepx 3 2024", "Mayo 3 2024")
MONTH_NULLS = ("Feb-29-24", "30 Feb 24", "Feb. 2024", "Feb-2024", "Feb 24", "24 Feb", "Feb", "Feb292024",
               "2024, Feb 29")
CONTROL_NULLS = ("2024-02-29\n", "2024-02-29\r", "\n2024-02-29", "20240229 13:45\n", "2024-02-29 13:45:10 +08:00\n")
UNREAD = MONTH_TEXTS
JUNK = ("999999", "241301", "240230", "230229", "29-Foo-24", "Foo 2024", "32 Feb 2024", "abc", "Feb", "May 5",
        "24022", "240229 25:00", "2024-02-30", "Feb 29 2024 24PM", "Feb 10 2024 09:30:00.12345678901",
        "2024-02-29T13:45")
READ = ("29 Feb 2024", "Feb 29, 2024", "2024 Feb 29", "20240229", "20240229 13:45", "2024-02-29", "02/29/2024",
        "02/29/24", "2024-02-29T13:45:10", "2024", "13:45") + SIX_DIGITS + TWO_DIGIT_YEARS + MONTHS_WITHOUT_DAY + \
    OTHER_ORDERS


@both
@pytest.mark.parametrize("text", UNREAD)
def test_a_date_text_that_the_parser_does_not_read_is_refused(text, target):
    for expression in ("TRY_CAST('%s' AS date)", "TRY_CONVERT(datetime, '%s')", "CAST('%s' AS smalldatetime)",
                       "TRY_CAST('%s' AS datetime2(3))", "TRY_CAST('%s' AS time(0))",
                       "TRY_CAST('%s' AS datetimeoffset(0))", "TRY_CONVERT(date, '%s', 106)", "DATENAME(month, '%s')",
                       "DATEADD(day, 1, '%s')"):
        found = refused("SELECT %s AS v" % (expression % text), target, "R25")
        assert "the date text '%s'" % text in found.message and found.line == 1 and found.col
    for condition in ("cal_date = '%s'", "dt >= '%s'", "dt2 BETWEEN '%s' AND '20240301'"):
        refused("SELECT cal_date FROM calendar WHERE " + condition % text, target, "R25")


@both
def test_a_local_part_that_the_parser_does_not_read_is_refused(target):
    found = refused("SELECT TRY_CAST('29 24 Feb 13:45 +08:00' AS datetimeoffset(0)) AS v", target, "R25")
    assert "the date text '29 24 Feb 13:45'" in found.message


@both
@pytest.mark.parametrize("text", JUNK)
def test_a_text_that_no_reading_makes_a_date_stays_null(text, target):
    for kind in ("date", "datetime", "datetime2(0)"):
        assert "CAST(NULL AS " in value("TRY_CAST('%s' AS %s)" % (text, kind), target)
    refused("SELECT CAST('%s' AS date) AS v" % text, target, "R50")


@pytest.mark.parametrize("expression", ["TRY_CAST(s AS date)", "TRY_CAST(s AS datetime2(3))", "TRY_CAST(s AS time(0))"])
def test_a_column_raises_for_the_texts_that_a_literal_refuses(expression):
    raises = unread_in_column(expression)
    assert [text for text in UNREAD + TWO_DIGIT_YEARS + MONTHS_WITHOUT_DAY + OTHER_ORDERS + ("2024-02-29Z",)
            if not raises(text)] == []
    assert [text for text in JUNK if raises(text)] == []


@pytest.mark.parametrize("expression", ["CAST(s AS date)", "CAST(s AS datetime2(3))", "CONVERT(time(0), s)"])
def test_a_strict_conversion_of_a_column_raises_for_every_text_without_a_branch(expression):
    found = sql("SELECT %s AS v FROM samples" % expression, "postgres")
    assert UNREAD_TEST.search(found) is None
    assert "ELSE CAST('Conversion failed when converting date and/or time from character string: ' || tsqlx_s.s" in found


@pytest.mark.parametrize("expression", ["TRY_CAST(s AS datetime)", "ISDATE(s)"])
def test_a_datetime_column_raises_for_the_same_texts(expression):
    raises = unread_in_column(expression)
    assert [text for text in UNREAD if not raises(text)] == []
    assert [text for text in JUNK + ("2024-02-29Z",) if raises(text)] == []


@both
def test_the_unread_test_of_a_column_stands_after_the_branches_that_read_a_text(target):
    found = sql("SELECT TRY_CAST(s AS date) AS v FROM samples", target)
    assert found.index("(jan(uary)?|feb(ruary)?") > found.rindex("[0-9]{4} +[A-Za-z]{3,9} +[0-9]{1,2}")


@pytest.mark.parametrize("text", UNREAD + JUNK + READ)
def test_isdate_has_the_refusal_of_a_cast(text):
    class Context:
        def __init__(self):
            self.refusals = []

        def refuse(self, code, **facts):
            self.refusals.append(code)

    rc = Context()
    mode = tsql_date_text.strdt_mode("datetime")
    if tsql_date_text.parse_moment(text, mode) is None:
        assert bool(tsql_date_text._unread_text(text, mode, "datetime", None, rc)) == (text in UNREAD)
        assert rc.refusals == (["R25"] if text in UNREAD else [])
    else:
        assert text in READ


@both
@pytest.mark.parametrize("text", READ)
def test_a_text_that_the_parser_reads_stays_a_literal(text, target):
    assert "NULL" not in value("TRY_CAST('%s' AS datetime)" % text, target)


@both
def test_six_digits_are_year_month_and_day(target):
    for text, day in (("240229", "2024-02-29"), ("491231", "2049-12-31"), ("500101", "1950-01-01")):
        assert "DATE '%s'" % day in value("CAST('%s' AS date)" % text, target)
    found = sql("SELECT TRY_CAST(s AS date) AS v FROM samples", target)
    assert "[0-4][0-9]{5}" in found and "[5-9][0-9]{5}" in found
    assert ("'RRMMDD HH24:MI:SS.FF'" if target == "oracle" else "'^([0-9]{6})', '19\\1'") in found


@both
def test_a_month_name_with_a_two_digit_year_is_read_in_a_literal(target):
    for text, day in (("29-Feb-24", "2024-02-29"), ("Feb 29, 24", "2024-02-29"), ("31 Dec 49", "2049-12-31"),
                      ("1/Jan/50", "1950-01-01"), ("Jan 1 50 13:45", "1950-01-01")):
        assert "DATE '%s'" % day in value("CAST('%s' AS date)" % text, target)
    refused("SELECT CAST('30 Feb 24' AS date) AS v", target, "R50")


@both
def test_a_month_and_a_year_are_the_first_day_of_the_month_in_a_literal(target):
    for text in MONTHS_WITHOUT_DAY:
        assert "DATE '2024-02-01'" in value("CAST('%s' AS date)" % text, target)


@both
def test_a_month_name_gives_the_date_in_any_order_in_a_literal(target):
    for text in OTHER_ORDERS + ("2024Feb29", "Feb29 2024", "29 Feb, 2024"):
        assert "DATE '2024-02-29'" in value("CAST('%s' AS date)" % text, target)


@both
def test_a_month_name_with_a_one_digit_year_is_read_in_a_literal(target):
    for kind in ("date", "datetime", "datetime2(0)"):
        assert "2004-02-29" in value("TRY_CAST('29 Feb 4' AS %s)" % kind, target)
        assert "2029-02-24" in value("TRY_CAST('24 Feb 29' AS %s)" % kind, target)


@both
def test_some_month_texts_are_a_date_of_the_old_types_only(target):
    for text, day in OLD_TYPE_MONTHS:
        for kind in ("datetime", "smalldatetime"):
            assert day in value("TRY_CAST('%s' AS %s)" % (text, kind), target)
        for kind in ("date", "datetime2(0)"):
            assert "CAST(NULL AS " in value("TRY_CAST('%s' AS %s)" % (text, kind), target)


@both
@pytest.mark.parametrize("text", MONTH_PREFIXES + MONTH_NULLS)
def test_a_part_of_a_month_name_is_no_month(text, target):
    for kind in ("date", "datetime", "datetime2(0)"):
        assert "CAST(NULL AS " in value("TRY_CAST('%s' AS %s)" % (text, kind), target)
        refused("SELECT CAST('%s' AS %s) AS v" % (text, kind), target, "R50")
    assert value("ISDATE('%s')" % text, target).startswith("SELECT 0 AS")


def test_postgres_does_not_read_sept_as_a_month_in_a_column():
    guard = "WHEN tsqlx_s.s ~* '(^|[^a-z])sept([^a-z]|$)' THEN "
    for expression, result in (("TRY_CAST(s AS date)", "NULL"), ("TRY_CAST(s AS datetime)", "NULL"),
                               ("ISDATE(s)", "NULL"), ("CAST(s AS date)", "CAST('Conversion failed")):
        found = sql("SELECT %s AS v FROM samples" % expression, "postgres")
        assert found.index(guard + result) < found.index("[A-Za-z]{3,9}")
    pattern = re.compile("(^|[^a-z])sept([^a-z]|$)", re.IGNORECASE)
    assert pattern.search("3 Sept 2024") and pattern.search("Sept. 3 2024")
    assert not pattern.search("3 September 2024") and not pattern.search("3 Sep 2024")


@both
@pytest.mark.parametrize("text", CONTROL_NULLS)
def test_a_line_feed_and_a_carriage_return_are_no_part_of_a_date_text(text, target):
    for kind in ("date", "datetime", "datetime2(0)", "datetimeoffset(0)"):
        assert "CAST(NULL AS " in value("TRY_CAST('%s' AS %s)" % (text, kind), target)
    assert value("ISDATE('%s')" % text, target).startswith("SELECT 0 AS")


@both
def test_a_tab_is_a_blank_for_the_new_types_only(target):
    for text in ("\t2024-02-29", "2024-02-29\t", "2024-02-29\t13:45"):
        assert "DATE '2024-02-29'" in value("TRY_CAST('%s' AS date)" % text, target)
        assert "CAST(NULL AS " in value("TRY_CAST('%s' AS datetime)" % text, target)
        assert value("ISDATE('%s')" % text, target).startswith("SELECT 0 AS")
    for kind in ("date", "datetime2(0)", "time(0)"):
        assert "CHR(9), ' ')" in sql("SELECT TRY_CAST(s AS %s) AS v FROM samples" % kind, target)
    for kind in ("datetime", "smalldatetime"):
        assert "CHR(9)" not in sql("SELECT TRY_CAST(s AS %s) AS v FROM samples" % kind, target)


def test_oracle_tests_a_column_for_a_line_feed_before_the_patterns():
    for expression, result in (("TRY_CAST(s AS date)", "NULL"), ("TRY_CAST(s AS datetime)", "NULL"),
                               ("ISDATE(s)", "NULL"), ("CAST(s AS date)", "TO_TIMESTAMP(TO_CHAR(TO_NUMBER('Conv")):
        found = sql("SELECT %s AS v FROM samples" % expression, "oracle")
        assert found.index("WHEN INSTR(S, CHR(10)) > 0 THEN " + result) < found.index("[0-9]{4}")


@pytest.mark.parametrize("expression,months", [
    ("TRY_CAST(s AS %s)" % kind, True) for kind in ("date", "datetime", "smalldatetime", "datetime2(3)", "time(0)")] + [
    ("TRY_CONVERT(datetime, s, %d)" % style, style != 127) for style in (0, 11, 20, 100, 103, 112, 126, 127)])
def test_an_oracle_pattern_stays_below_the_limit(expression, months):
    texts = re.findall("'([^']*)'", sql("SELECT %s AS v FROM samples" % expression, "oracle"))
    assert ("jan(uary)?" in "".join(texts)) is months and max(len(text) for text in texts) <= MAX_ORACLE_PATTERN


@both
@pytest.mark.parametrize("style", [20, 21, 23, 120, 121, 102, 111, 126])
def test_a_two_digit_year_under_a_four_digit_style_is_no_date(style, target):
    for kind in ("date", "datetime"):
        assert "CAST(NULL AS " in value("TRY_CONVERT(%s, '02-03-04', %d)" % (kind, style), target)


@both
def test_the_styles_2_and_11_read_the_two_digit_year_first(target):
    for text, style, day in (("02/03/04", 11, "2002-03-04"), ("24/02/29", 11, "2024-02-29"),
                             ("04.02.03", 2, "2004-02-03"), ("50.01.01", 2, "1950-01-01")):
        for kind in ("date", "datetime", "smalldatetime", "datetime2(0)"):
            assert day in value("CONVERT(%s, '%s', %d)" % (kind, text, style), target)
    for style in (2, 11):
        found = sql("SELECT TRY_CONVERT(date, s, %d) AS v FROM samples" % style, target)
        assert "[0-4][0-9][-/.][0-9]{1,2}[-/.][0-9]{1,2}" in found


STYLE_11_TEXTS = (("24/02/29", "2024-02-29"), ("02/03/04", "2002-03-04"), ("49/12/31", "2049-12-31"),
                  ("50/01/01", "1950-01-01"), ("2/3/4", "2002-03-04"), ("24-02-29", "2024-02-29"),
                  ("29/02/24", "2029-02-24"), ("240229", "2024-02-29"), ("02/29/24", None), ("02/03/2004", None),
                  ("2004/02/03", None))


@both
@pytest.mark.parametrize("style", [2, 11])
def test_the_styles_2_and_11_have_no_four_digit_year(style, target):
    for text, day in STYLE_11_TEXTS:
        for kind in ("date", "datetime"):
            assert (day or "CAST(NULL AS ") in value("TRY_CONVERT(%s, '%s', %d)" % (kind, text, style), target)
    for text in ("2024/02/29", "2024.02.29"):
        refused("SELECT CONVERT(date, '%s', %d) AS v" % (text, style), target, "R50")


@pytest.mark.parametrize("style", [2, 11])
def test_a_column_under_the_styles_2_and_11_reads_the_same_texts(style):
    found = sql("SELECT TRY_CONVERT(date, s, %d) AS v FROM samples" % style, "postgres")
    branches = BRANCH_TEST.findall(found)
    for text, day in STYLE_11_TEXTS:
        assert any(re.search(branch, text) for branch in branches) == (day is not None or text == "02/29/24")
    assert "'^([0-9]{1})[-/.]([0-9]{1,2})[-/.]([0-9]{1,2})', '200\\1-\\2-\\3'" in found


@both
def test_a_numeric_date_with_a_one_digit_year_is_refused_without_a_year_first_style(target):
    for expression in ("TRY_CAST('2/3/4' AS date)", "TRY_CAST('2.3.4' AS datetime)", "TRY_CONVERT(date, '2/3/4', 1)",
                       "ISDATE('2-3-4')"):
        found = refused("SELECT %s AS v" % expression, target, "R25")
        assert "a numeric date with a year of one digit" in found.message
    assert "CAST(NULL AS " in value("TRY_CONVERT(date, '2/3/4', 101)", target)


@both
def test_a_year_first_style_reads_a_four_digit_year(target):
    assert "DATE '2024-02-29'" in value("CONVERT(date, '2024-02-29', 23)", target)


@both
@pytest.mark.parametrize("style", [6, 7, 8, 9, 12, 13, 14, 100, 106, 107, 108, 109, 112, 113, 114])
def test_a_numeric_date_under_a_style_without_one_is_no_date(style, target):
    for text in ("02/29/2024", "2024-02-29"):
        for kind in ("date", "datetime"):
            assert "CAST(NULL AS " in value("TRY_CONVERT(%s, '%s', %d)" % (kind, text, style), target)
            refused("SELECT CONVERT(%s, '%s', %d) AS v" % (kind, text, style), target, "R50")
    assert "NULL" not in value("TRY_CONVERT(datetime, 'Feb 29 2024 1:45PM', %d)" % style, target)
    assert "CAST(NULL AS " in value("TRY_CONVERT(datetime, 'abc', %d)" % style, target)


@both
@pytest.mark.parametrize("style", [6, 7, 8, 9, 12, 13, 14, 107, 108, 113, 114])
def test_a_numeric_date_that_can_have_the_day_first_is_refused(style, target):
    for text in ("01/02/2024", "29/02/2024", "01.02.24", "2024-02-01"):
        for kind in ("date", "datetime"):
            found = refused("SELECT TRY_CONVERT(%s, '%s', %d) AS v" % (kind, text, style), target, "R25")
            assert "a numeric date that can have the day first under this CONVERT style" in found.message


@both
@pytest.mark.parametrize("style", [100, 109])
def test_the_styles_100_and_109_have_no_numeric_date_with_the_day_first(style, target):
    for text in ("01/02/2024", "2024-01-02"):
        found = sql("SET DATEFORMAT dmy; SELECT TRY_CONVERT(datetime, '%s', %d) AS v" % (text, style), target)
        assert "CAST(NULL AS " in found


@both
@pytest.mark.parametrize("style", [6, 100, 101, 103, 111, 112])
def test_the_iso_form_with_a_t_does_not_depend_on_the_style_of_a_new_type(style, target):
    assert "DATE '2024-02-29'" in value("TRY_CONVERT(date, '2024-02-29T13:45:10', %d)" % style, target)
    assert "TIMESTAMP '2024-02-29 13:45:10'" in value("TRY_CONVERT(datetime2(0), '2024-02-29T13:45:10', %d)" % style,
                                                     target)


@pytest.mark.parametrize("style", [6, 13])
def test_a_column_under_such_a_style_raises_for_a_numeric_date(style):
    raises = unread_in_column("TRY_CONVERT(datetime, s, %d)" % style)
    assert raises("01/02/2024") and raises("2024-01-02 13:45:10") and raises("2024-02-29T13:45:10")
    assert not raises("Feb 29 2024 1:45PM") and not raises("abc") and not raises("02/29/2024")


@both
def test_the_style_0_is_the_conversion_without_a_style(target):
    for kind in ("date", "datetime", "datetime2(3)"):
        for text in ("'01/02/2024'", "'2024-02-29 13:45'", "'01.02.24'", "'abc'"):
            assert value("TRY_CONVERT(%s, %s, 0)" % (kind, text), target) \
                == value("TRY_CONVERT(%s, %s)" % (kind, text), target)
        assert "'2024-02-01" in sql("SET DATEFORMAT dmy; SELECT CONVERT(%s, '01/02/2024', 0) AS v" % kind, target)
    refused("SET DATEFORMAT ymd; SELECT CONVERT(datetime, '01/02/2024', 0) AS v", target, "R25")


def test_the_year_0000_of_a_column_gives_null_under_try_on_postgres():
    guard = "CASE WHEN tsqlx_s.s <> '0000' THEN MAKE_TIMESTAMP("
    for expression in ("TRY_CAST(s AS date)", "TRY_CONVERT(datetime, s, 103)", "ISDATE(s)"):
        assert guard in sql("SELECT %s AS v FROM samples" % expression, "postgres")
    assert guard not in sql("SELECT CAST(s AS date) AS v FROM samples", "postgres")


@pytest.mark.parametrize("statement,oracle,postgres", [
    ("SELECT CASE '13:45' WHEN CAST('13:45:00' AS time(0)) THEN 1 ELSE 0 END AS v",
     "CASE '13:45:00' WHEN '13:45:00'", "CASE TIME '13:45:00' WHEN TIME '13:45:00'"),
    ("DECLARE @s varchar(20) = '13:45'; SELECT CASE @s WHEN CAST('13:45:00' AS time(0)) THEN 1 ELSE 0 END AS v",
     "CASE '13:45:00' WHEN '13:45:00'", "CASE TIME '13:45:00' WHEN TIME '13:45:00'"),
    ("SELECT CASE ('02/29/2024') WHEN cal_date THEN 1 ELSE 0 END AS v FROM calendar",
     "CASE DATE '2024-02-29' WHEN CAL_DATE", "CASE DATE '2024-02-29' WHEN cal_date"),
    ("SELECT CASE '20240229' WHEN dt THEN 1 ELSE 0 END AS v FROM calendar",
     "CASE DATE '2024-02-29' WHEN DT", "CASE TIMESTAMP '2024-02-29 00:00:00' WHEN dt"),
    ("SELECT CASE '20240229' WHEN NULL THEN 0 WHEN cal_date THEN 1 END AS v FROM calendar",
     "WHEN DATE '2024-02-29' = CAL_DATE", "WHEN DATE '2024-02-29' = cal_date")])
def test_the_text_subject_of_a_simple_case_takes_the_type_of_its_when_values(statement, oracle, postgres):
    assert oracle in sql(statement, "oracle") and postgres in sql(statement, "postgres")


@both
def test_a_case_subject_that_does_not_convert_is_refused(target):
    refused("SELECT CASE 'abc' WHEN cal_date THEN 1 ELSE 0 END AS v FROM calendar", target, "R50")


@both
@pytest.mark.parametrize("condition", [
    "cal_date IN (SELECT '02/29/2024')", "cal_date NOT IN (SELECT '20240229' AS x)",
    "cal_date = ANY (SELECT '02/29/2024')", "cal_date = SOME (SELECT '02/29/2024')",
    "cal_date >= ALL (SELECT '02/29/2024')", "cal_date IN (SELECT DISTINCT '20240229' FROM orders)",
    "'20240229' IN (SELECT cal_date FROM calendar)", "'20240229' = ANY (SELECT cal_date FROM calendar)",
    "'20240229' IN (SELECT * FROM (SELECT cal_date FROM calendar) AS x)",
    "'20240229' IN (SELECT cal_date FROM calendar UNION SELECT cal_date FROM calendar)"])
def test_a_text_next_to_a_subquery_takes_the_type_of_the_other_side(condition, target):
    result = run("SELECT cal_date FROM calendar WHERE " + condition, target)
    assert result.ok and "DATE '2024-02-29'" in result.sql and not result.warnings


def test_a_time_text_next_to_a_subquery_is_the_time_of_the_target():
    statement = ("SELECT CASE WHEN CAST('13:45:00' AS time(0)) IN (SELECT '13:45') THEN 1 ELSE 0 END AS a, "
                 "CASE WHEN '13:45' = ANY (SELECT CAST('13:45:00' AS time(0))) THEN 1 ELSE 0 END AS b")
    assert "'13:45'" not in sql(statement, "oracle") and "'13:45'" not in sql(statement, "postgres")


@both
def test_a_text_of_a_subquery_that_does_not_convert_is_refused(target):
    refused("SELECT cal_date FROM calendar WHERE cal_date IN (SELECT 'abc')", target, "R50")
    assert "'20240229'" in sql("SELECT cal_date FROM calendar WHERE EXISTS (SELECT '20240229')", target)


def test_a_datetime_to_float_divides_its_ticks_once():
    literal = "CAST(CAST('2020-01-01 00:00:00.003' AS datetime) AS float)"
    assert value(literal, "postgres") == (
        "SELECT (CAST(ROUND(EXTRACT(EPOCH FROM TIMESTAMP '2020-01-01 00:00:00.003' - TIMESTAMP '1900-01-01 00:00:00') "
        "* 300) AS DOUBLE PRECISION) / 25920000) AS v")
    assert value(literal, "oracle") == (
        "SELECT CAST((ROUND((TRUNC(TIMESTAMP '2020-01-01 00:00:00.003', 'MI') - DATE '1900-01-01') * 25920000) + "
        "ROUND(EXTRACT(SECOND FROM CAST(TIMESTAMP '2020-01-01 00:00:00.003' AS TIMESTAMP(9))) * 300)) / 25920000 "
        "AS BINARY_DOUBLE) AS \"v\" FROM DUAL")
    assert "CAST(DT - DATE '1900-01-01' AS BINARY_DOUBLE)" in sql("SELECT CAST(dt AS float) AS v FROM calendar",
                                                                  "oracle")
    assert "/ 86400 AS DOUBLE PRECISION" in sql("SELECT CAST(write_date AS float) AS v FROM pg_stamps", "postgres")


def test_a_datetime_rounds_half_up_into_few_digits_on_postgres():
    for kind in ("datetime2(0)", "datetime2(1)", "datetimeoffset(0)"):
        found = value("CONVERT(varchar(40), CAST(CAST('1999-12-31 10:00:00.500' AS datetime) AS %s), 126)" % kind,
                      "postgres")
        assert "DATE_TRUNC('minute', TIMESTAMP '1999-12-31 10:00:00.5') + ROUND(" in found
    assert "CAST(dt AS TIMESTAMP(3))" in sql("SELECT CAST(dt AS datetime2(3)) AS v FROM calendar", "postgres")


@both
@pytest.mark.parametrize("condition", [
    "TODATETIMEOFFSET(dt2, '+08:00') > dt", "TODATETIMEOFFSET(dt2, '+08:00') = dt", "dt <> SYSDATETIMEOFFSET()",
    "dt IN (TODATETIMEOFFSET(dt2, '+08:00'), SYSDATETIMEOFFSET())", "dt AT TIME ZONE 'UTC' >= dt"])
def test_a_datetime_next_to_a_datetimeoffset_is_at_utc(condition, target):
    assert UTC_ZERO[target] in sql("SELECT cal_date FROM calendar WHERE " + condition, target)


@both
def test_a_datetime_bound_of_a_datetimeoffset_is_at_utc(target):
    for condition in ("TODATETIMEOFFSET(dt2, '+08:00') BETWEEN dt AND SYSDATETIMEOFFSET()",
                      "dt BETWEEN TODATETIMEOFFSET(dt2, '+08:00') AND SYSDATETIMEOFFSET()"):
        assert UTC_ZERO[target] in sql("SELECT cal_date FROM calendar WHERE " + condition, target)


@both
@pytest.mark.parametrize("bounds", ["dt AND dt2", "dt2 AND dt", "dt AND cal_date", "dt2 AND dt2"])
def test_a_datetimeoffset_between_values_without_a_zone_is_refused(bounds, target):
    for value in ("SYSDATETIMEOFFSET()", "TODATETIMEOFFSET(dt2, '+08:00')"):
        found = refused("SELECT cal_date FROM calendar WHERE %s BETWEEN %s" % (value, bounds), target, "R25")
        assert "to datetimeoffset" in found.message


def test_a_datetime2_bound_beside_a_datetimeoffset_bound_has_no_zone_on_oracle():
    found = sql("SELECT cal_date FROM calendar WHERE dt BETWEEN SYSDATETIMEOFFSET() AND dt2", "oracle")
    assert "SYSTIMESTAMP <= FROM_TZ(CAST(DT AS TIMESTAMP(9)), '+00:00') AND DT <= DT2" in found


@both
def test_a_date_text_next_to_a_smalldatetime_has_no_rounding_warning(target):
    statement = "SELECT dt FROM calendar WHERE CAST(dt AS smalldatetime) = '%s'"
    assert "W06" not in [note.id for note in run(statement % "2024-02-29", target).warnings]
    assert "W06" in [note.id for note in run(statement % "2024-02-29 00:00:20", target).warnings]


@both
@pytest.mark.parametrize("plain,wrapped", [
    ("CONVERT(date, '29/02/2024', 103)", "CONVERT(date, ('29/02/2024'), ((103)))"),
    ("CAST('20240229' AS date)", "CAST(('20240229') AS date)"),
    ("CAST('2024-02-29 13:45:10.997' AS datetime)", "CAST((('2024-02-29 13:45:10.997')) AS datetime)"),
    ("CAST('2024-02-29 13:45 +08:00' AS datetimeoffset(0))", "CAST(('2024-02-29 13:45 +08:00') AS datetimeoffset(0))")])
def test_parentheses_do_not_change_a_text_or_a_style(plain, wrapped, target):
    assert value(wrapped, target) == value(plain, target)


@both
def test_parentheses_keep_the_refusal_of_a_text(target):
    refused("SELECT CAST(('2024-02-30') AS date) AS v", target, "R50")
    assert "W10" in [note.id for note in run("SELECT CONVERT(date, s, (103)) AS v FROM samples", target).warnings]


def test_a_nested_date_function_stops_at_the_size_limit(monkeypatch):
    from tsql_translator import tsql_date_nodes

    built = []
    original = tsql_date_nodes._atomic
    monkeypatch.setattr(tsql_date_nodes, "_atomic", lambda node: built.append(node) or original(node))
    statement = "dt"
    for _ in range(12):
        statement = "DATEADD(month, 1, %s)" % statement
    refused("SELECT %s AS v FROM calendar" % statement, "oracle", "R51")
    assert len(built) < 500


@both
@pytest.mark.parametrize("operand,kind", [("cal_date", "date"), ("CAST('10:00' AS time(0))", "time"),
                                          ("label", "nvarchar"), ("day_offset", "int"), ("'2024-01-01'", "varchar")])
def test_at_time_zone_refuses_a_value_that_sql_server_rejects(operand, kind, target):
    found = refused("SELECT %s AT TIME ZONE 'UTC' AS v FROM calendar" % operand, target, "R25")
    assert "AT TIME ZONE of a %s" % kind in found.message and "8116" in found.message


@both
@pytest.mark.parametrize("operand", ["dt", "dt2", "CAST(dt AS smalldatetime)", "SYSDATETIMEOFFSET()", "NULL",
                                     "MAX(dt)"])
def test_at_time_zone_takes_the_values_that_sql_server_takes(operand, target):
    statement = "SELECT CONVERT(varchar(40), %s AT TIME ZONE 'UTC', 127) AS v FROM calendar" % operand
    assert "'UTC'" in sql(statement, target)


@both
def test_todatetimeoffset_refuses_a_time(target):
    found = refused("SELECT TODATETIMEOFFSET(CAST('10:00' AS time(0)), '+08:00') AS v FROM calendar", target, "R25")
    assert "TODATETIMEOFFSET of a " in found.message


@both
def test_todatetimeoffset_reads_a_text_column_as_datetime2(target):
    text = sql("SELECT TODATETIMEOFFSET(s, '+08:00') AS v FROM samples", target)
    assert text == sql("SELECT TODATETIMEOFFSET(CAST(s AS datetime2(7)), '+08:00') AS v FROM samples", target)
    result = run("SELECT TODATETIMEOFFSET(s, '+08:00') AS v FROM samples", target)
    assert "W10" in [warning.id for warning in result.warnings]


@both
def test_todatetimeoffset_reads_a_text_literal_as_datetime2(target):
    for text in ("'2024-01-01 10:00'", "('20240101 10:00')", "'2024-01-01T10:00:00'"):
        found = sql("SELECT CONVERT(varchar(40), TODATETIMEOFFSET(%s, '+08:00'), 127) AS v" % text, target)
        assert "TIMESTAMP '2024-01-01 10:00:00'" in found and "+08:00" in found
    refused("SELECT TODATETIMEOFFSET('abc', '+08:00') AS v", target, "R50")


def test_todatetimeoffset_of_a_date_is_its_midnight_on_postgres():
    for expression in ("CONVERT(varchar(40), TODATETIMEOFFSET(cal_date, '+08:00'), 127)",
                       "DATEPART(hour, TODATETIMEOFFSET(cal_date, '+08:00'))",
                       "DATEDIFF(hour, TODATETIMEOFFSET(cal_date, '+08:00'), dt2)"):
        found = sql("SELECT %s AS v FROM calendar" % expression, "postgres")
        assert "CAST(cal_date AS TIMESTAMP(6))" in found
        assert "cal_date AT TIME ZONE" not in found and "FROM cal_date)" not in found


@both
def test_the_offset_of_todatetimeoffset_has_the_sql_server_range(target):
    for offset in ("'+14:30'", "'-14:01'", "'+08:60'", "'+8:00'", "' +08:00 '", "'+08:00 '", "841", "-841",
                   "day_offset", "NULL"):
        found = refused("SELECT TODATETIMEOFFSET(dt2, %s) AS v FROM calendar" % offset, target, "R25")
        assert "needs an offset literal" in found.message
    for offset, text in (("'+14:00'", "+14:00"), ("'-14:00'", "-14:00"), ("480", "+08:00"), ("-90", "-01:30"),
                         ("0", "+00:00"), ("(840)", "+14:00")):
        assert "'%s'" % text in sql("SELECT TODATETIMEOFFSET(dt2, %s) AS v FROM calendar" % offset, target)


@both
def test_the_offset_of_a_text_has_the_same_range(target):
    refused("SELECT CAST('2024-01-01 10:00 +14:01' AS datetimeoffset(0)) AS v", target, "R50")
    refused("SELECT CAST('2024-01-01 10:00 +08:60' AS datetimeoffset(0)) AS v", target, "R50")
    assert "'-14:00'" in value("CAST('2024-01-01 10:00 -14:00' AS datetimeoffset(0))", target)
    assert "'+08:00'" in value("CAST('2024-01-01 10:00 +8:00' AS datetimeoffset(0))", target)


@both
def test_datediff_reads_the_offset_of_a_text(target):
    for text in ("2024-01-01 01:00:00 +08:00", "2024-01-01T01:00:00-08:00"):
        assert sql("SELECT DATEDIFF(hour, '%s', dt2) AS v FROM calendar" % text, target) == \
            sql("SELECT DATEDIFF(hour, CAST('%s' AS datetimeoffset(7)), dt2) AS v FROM calendar" % text, target)
    for text in ("2024-01-01 01:00:00 +00:00", "2024-01-01T01:00:00Z", "2024-01-01 01:00:00"):
        assert "2024-01-01 01:00:00" in sql("SELECT DATEDIFF(hour, '%s', dt2) AS v FROM calendar" % text, target)
    assert "2024-01-01 01:00:00" in value("DATEPART(hour, '2024-01-01 01:00:00 +08:00')", target)


ZONES = {"Central European Standard Time": ("Europe/Warsaw",) * 2, "India Standard Time": ("Asia/Kolkata",) * 2,
         "FLE Standard Time": ("Europe/Kiev", "Europe/Kyiv"), "UTC+12": ("Etc/GMT-12",) * 2, "UTC": ("UTC",) * 2,
         "greenland standard time": ("America/Godthab", "America/Nuuk")}


@pytest.mark.parametrize("name", sorted(ZONES))
def test_a_windows_time_zone_has_its_iana_name(name):
    for target, zone in zip(TARGETS, ZONES[name]):
        found = sql("SELECT CONVERT(varchar(40), dt2 AT TIME ZONE '%s', 127) AS v FROM calendar" % name, target)
        assert "'%s'" % zone in found


@both
def test_another_time_zone_name_is_refused(target):
    for name in ("Mars Standard Time", "Asia/Singapore", "", "Europe/Kyiv", "Malay Peninsula Standard Time",
                 "Coordinated Universal Time"):
        assert "Windows zone list" in refused("SELECT dt2 AT TIME ZONE '%s' AS v FROM calendar" % name, target,
                                              "R25").message


def test_the_zone_table_is_whole():
    zones = tsql_zones_data.WINDOWS_ZONES
    assert len(zones) == 139 and all(name == name.lower().strip() for name in zones)
    assert all(zone == "UTC" or re.fullmatch("[A-Z][A-Za-z]+(/[A-Za-z_+0-9-]+){1,2}", zone) for zone in zones.values())
    assert set(tsql_zones_data.OLD_NAMES) <= set(zones.values())


TYPES = {"postgres": {"id": "integer", "s": "varchar(40)", "ns": "varchar(40)", "price": "numeric(10,2)",
                      "d_dt": "timestamp(3)", "dt2": "timestamp(6)", "dto": "timestamp with time zone"},
         "oracle": {"id": "NUMBER(10)", "s": "VARCHAR2(40)", "ns": "NVARCHAR2(40)", "price": "NUMBER(10,2)",
                    "d_dt": "DATE", "dt2": "TIMESTAMP(6)", "dto": "TIMESTAMP(7) WITH TIME ZONE"}}
DECLARED = {"d_dt": {"tsql_type": "datetime"}}


def catalogue(target):
    columns = [(name, dtype, DECLARED.get(name, {})) for name, dtype in TYPES[target].items()]
    if target == "postgres":
        return {"kind": "postgres", "tables": [
            {"name": table, "columns": [dict(name=name, type=dtype, **more) for name, dtype, more in columns]}
            for table in ("moments", "loads", "format")]}
    return {"kind": "oracle", "home": "ORCL", "account": "APP", "objects": [
        {"db": "ORCL", "owner": "APP", "name": table, "type": "TABLE",
         "columns": [dict(name=name.upper(), data_type=dtype, **more) for name, dtype, more in columns]}
        for table in ("MOMENTS", "LOADS", "FORMAT")]}


MOMENTS = {target: tsql_schema.build(catalogue(target)) for target in TARGETS}


def translated(statement, target, mode="read", schema=True):
    return tsql.translate(statement, tsql.Context(target, mode, MOMENTS[target] if schema else None, tsql.Options()))


def found_in(statement, target, mode="read", schema=True):
    result = translated(statement, target, mode, schema)
    assert result.ok, (statement, result.refusal)
    return " ".join(result.sql.split())


OFFSET_TEXT = "'2024-02-29 13:45 +08:00'"
MOMENT = {"oracle": "FROM_TZ(CAST(TIMESTAMP '2024-02-29 13:45:00' AS TIMESTAMP(9)), '+08:00')",
          "postgres": "(TIMESTAMP '2024-02-29 13:45:00' AT TIME ZONE INTERVAL '+08:00')"}


@both
@pytest.mark.parametrize("statement", [
    "INSERT INTO moments (id, dto) VALUES (1, %s)", "INSERT INTO moments (id, dto) SELECT 1, %s",
    "UPDATE moments SET dto = %s", "UPDATE moments SET dto = (%s)",
    "DECLARE @v varchar(40) = %s; INSERT INTO moments (id, dto) VALUES (1, @v)",
    "MERGE INTO moments USING loads ON moments.id = loads.id WHEN MATCHED THEN UPDATE SET dto = %s;"])
def test_a_text_written_to_a_datetimeoffset_column_is_its_value(statement, target):
    found = found_in(statement % OFFSET_TEXT, target, "write")
    assert MOMENT[target] in found and "2024-02-29 13:45 +08:00" not in found
    assert MOMENT[target].replace("+08:00", "+00:00") in found_in(statement % "'2024-02-29 13:45'", target, "write")


@both
@pytest.mark.parametrize("text", ["2024-02-29T13:45:10Z\n", "2024-02-29 13:45:10\nZ", "2024-02-29 13:45:10 +08:00\r"])
def test_a_line_feed_beside_an_offset_is_no_part_of_a_text(text, target):
    assert "CAST(NULL AS TIMESTAMP)" in found_in("SELECT TRY_CAST('%s' AS datetimeoffset(0)) AS v" % text, target)
    assert translated("SELECT CAST('%s' AS datetimeoffset(0)) AS v" % text, target).refusal.id == "R50"
    assert translated("INSERT INTO moments (id, dto) VALUES (1, '%s')" % text, target, "write").refusal.id == "R50"


DTO_READS = {
    "2024-02-29T13:45:10Z": 1, "2024-02-29T13:45:10+08:00": 1, "2024-02-29T13:45:10Z ": 1, "2024-02-29T13:45:10\t": 1,
    "2024-02-29T13:45:10+08:00\t": 1, "2024-02-29 13:45:10\tZ": 1, "2024-02-29 13:45:10\t+08:00": 1,
    "2024-02-29 13:45:10-5:30": 1, "\t2024-02-29 13:45:10+08:00": 1, " 2024-02-29 13:45:10Z": 1,
    "2024-02-29 13:45:10Z\t": 1, "2024-02-29T13:45:10\tZ": 0, "2024-02-29T13:45:10 Z": 0,
    "2024-02-29T13:45:10 +08:00": 0, "2024-02-29T13:45:10\t+08:00": 0,
    "2024-02-29T13:45:10-5:30": 0, " 2024-02-29T13:45:10Z": 0,
    "\t2024-02-29T13:45:10": 0, " 2024-02-29T13:45:10+08:00": 0, "2024-02-29 13:45:10z": 0, "2024-02-29T13:45:10z": 0}


@both
@pytest.mark.parametrize("text", DTO_READS)
def test_a_text_with_a_t_has_no_white_space_before_its_offset(text, target):
    found = found_in("SELECT TRY_CAST('%s' AS datetimeoffset(0)) AS v" % text, target)
    assert ("CAST(NULL AS TIMESTAMP)" not in found) == DTO_READS[text], found
    cast = translated("SELECT CAST('%s' AS datetimeoffset(0)) AS v" % text, target)
    assert cast.ok == DTO_READS[text] and (cast.ok or cast.refusal.id == "R50")


@both
@pytest.mark.parametrize("kind", ["datetime", "smalldatetime"])
def test_a_datetime_text_with_a_t_has_blanks_before_its_date_and_its_z(kind, target):
    for text, read in ((" 2024-02-29T13:45:10", 1), ("2024-02-29T13:45:10  Z", 1), ("2024-02-29T13:45:10\tZ", 0),
                       ("2024-02-29T13:45:10 +08:00", 0), ("\t2024-02-29T13:45:10", 0)):
        found = found_in("SELECT TRY_CAST('%s' AS %s) AS v" % (text, kind), target)
        assert ("CAST(NULL AS" not in found) == read, found


@both
def test_a_wrong_text_for_a_datetimeoffset_column_is_refused(target):
    for statement in ("INSERT INTO moments (id, dto) VALUES (1, 'abc')", "UPDATE moments SET dto = '2024-02-30'"):
        assert translated(statement, target, "write").refusal.id == "R50"


STORED = ["CAST(%s AS datetimeoffset)" % OFFSET_TEXT, "TODATETIMEOFFSET(dt2, '+08:00')", "CAST(dt2 AS datetimeoffset)",
          "(CAST(dt2 AS datetimeoffset))", "(SELECT CAST(%s AS datetimeoffset))" % OFFSET_TEXT, "dt2", "dto"]


@both
@pytest.mark.parametrize("item", STORED)
def test_an_insert_of_a_select_writes_the_datetimeoffset_value(item, target):
    one = "SELECT id, %s FROM loads" % item
    for source in (one, "(%s)" % one, "%s UNION ALL %s" % (one, one), "SELECT TOP 1 id, %s AS v FROM loads" % item):
        assert "TO_CHAR(" not in found_in("INSERT INTO moments (id, dto) " + source, target, "write")


@both
@pytest.mark.parametrize("statement", [
    "INSERT INTO moments (id, dto) SELECT 1, q.x FROM (SELECT {0} AS x) AS q",
    "INSERT INTO moments (id, dto) SELECT 1, (q.x) FROM (SELECT {0} AS x) AS q",
    "INSERT INTO moments (id, dto) SELECT * FROM (SELECT 1 AS a, {0} AS x) AS q",
    "WITH c AS (SELECT {0} AS x) INSERT INTO moments (id, dto) SELECT 1, c.x FROM c",
    "INSERT INTO moments (id, dto) SELECT DISTINCT 1, {0}",
    "INSERT INTO moments (id, dto) SELECT 1, {0} UNION SELECT 2, {0}",
    "SELECT id, {0} AS x INTO kept FROM loads", "SELECT q.x INTO kept FROM (SELECT {0} AS x) AS q",
    "SELECT (SELECT {0}) AS x INTO kept FROM loads"])
def test_a_shown_datetimeoffset_text_is_not_written(statement, target):
    result = translated(statement.format("CAST(dt2 AS datetimeoffset)" if "loads" in statement else STORED[0]), target,
                        "write")
    assert not result.ok and result.refusal.id == "R25", result.sql


@both
def test_an_output_column_of_a_datetimeoffset_stays_the_shown_text(target):
    assert "TO_CHAR(" in found_in("SELECT CAST(dt2 AS datetimeoffset) AS v FROM loads", target)


SEVENTH_DIGIT = [
    ("CONVERT(varchar(40), CAST('2024-01-01 10:00:00.1234567' AS datetime2(7)), 121)",
     "TO_CHAR(TIMESTAMP '2024-01-01 10:00:00.123456', 'YYYY-MM-DD HH24:MI:SS.US\"7\"')"),
    ("CAST(CAST('2024-01-01 10:00:00.1234567' AS datetime2(7)) AS varchar(40))", "SS.US\"7\"')"),
    ("CONVERT(varchar(40), CAST('2024-01-01 10:00:00.0000001' AS datetime2(7)), 126)",
     "TO_CHAR(TIMESTAMP '2024-01-01 10:00:00', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"1\"')"),
    ("CAST(CAST('13:45:10.1234567' AS time(7)) AS varchar(20))", "TO_CHAR(TIME '13:45:10.123456', 'HH24:MI:SS.US\"7\"')"),
    ("CAST(CAST('2024-01-02 13:05:00.1234567 -05:00' AS datetimeoffset) AS varchar(40))", "SS.US\"7\"') || ' '"),
    ("CONVERT(varchar(40), (CAST('2024-01-01 10:00:00.1234567' AS datetime2(7))), 121)", "SS.US\"7\"')"),
    ("CONVERT(varchar(40), ((CAST('13:45:10.1234567' AS time(7)))), 114)", "SS.US\"7\"')"),
    ("CONVERT(varchar(40), CAST('2024-01-01' AS datetime2(7)), 121)", "SS.US\"0\"')"),
    ("CONVERT(varchar(40), SYSDATETIME(), 121)", "TO_CHAR(LOCALTIMESTAMP, 'YYYY-MM-DD HH24:MI:SS.US\"0\"')")]


@pytest.mark.parametrize("expression, part", SEVENTH_DIGIT)
def test_postgres_shows_the_seventh_digit_of_a_constant(expression, part):
    result = translated("SELECT %s AS v FROM loads" % expression, "postgres")
    assert part in " ".join(result.sql.split()) and "W09" in [note.id for note in result.warnings], result.sql


LOCAL_PARTS = {"13:45 +08:00": "13:45", "13:45:10.5-14:00": "13:45:10.5", "2024-02-29 13:45:10 +08:00": "2024-02-29 13:45:10",
               "2024-02-29T13:45+8:00": "2024-02-29T13:45"}
NO_LOCAL_PART = ("2024-02-29 +08:00", "2024-02-29  -8:00", "2024-02-29 13:45:10 +14:01")
UNREAD_OFFSETS = ("2024-02-29+08:00", "13:45 +14:01", "02/29/2024 13:45 +08:00")


@both
@pytest.mark.parametrize("dtype, shown", [("date", "1900-01-01"), ("time(0)", "13:45:00"),
                                          ("datetime2(0)", "1900-01-01 13:45:00")])
def test_a_time_with_an_offset_is_its_local_time(dtype, shown, target):
    assert "'%s'" % shown in value("TRY_CAST('13:45 +08:00' AS %s)" % dtype, target)
    assert "'%s'" % shown in value("CAST('13:45 +08:00' AS %s)" % dtype, target)
    assert "NULL" in value("TRY_CAST('13:45 +08:00' AS smalldatetime)", target)


@both
@pytest.mark.parametrize("dtype", ["date", "datetime2(0)"])
def test_a_date_with_an_offset_and_no_time_does_not_convert(dtype, target):
    for text in NO_LOCAL_PART:
        assert "CAST(NULL AS" in value("TRY_CAST('%s' AS %s)" % (text, dtype), target)
        refused("SELECT CAST('%s' AS %s) AS v" % (text, dtype), target, "R50")
    for text in UNREAD_OFFSETS:
        refused("SELECT TRY_CAST('%s' AS %s) AS v" % (text, dtype), target, "R25")


@both
@pytest.mark.parametrize("dtype", ["date", "time(0)", "datetime2(0)"])
def test_a_column_reads_an_offset_as_a_literal_does(dtype, target):
    found = found_in("SELECT TRY_CAST(s AS %s) AS v FROM loads" % dtype, target)
    form, shape = tsql_date_text.OFFSET_FORM, tsql_date_text.ODD_OFFSET_SHAPE
    assert "'%s'" % form in found and "'%s'" % shape in found and max(map(len, (form, shape))) <= MAX_ORACLE_PATTERN
    for text, local in LOCAL_PARTS.items():
        assert re.sub(form, r"\1", text) == local
        assert re.sub(tsql_date_text.OFFSET_END, "", text).strip(" ") == local.strip(" ")
    for text in NO_LOCAL_PART:
        assert re.sub(form, r"\1", text) == text and re.search(shape, text)
    for text in UNREAD_OFFSETS:
        assert re.sub(form, r"\1", text) == text and not re.search(shape, text)
        assert re.search(tsql_date_text.ODD_OFFSET, text)
    if target == "oracle":
        local = found.split("') THEN CASE ", 1)[1].split(" END ELSE ", 1)[0]
        assert "'^[0-9]{1,2}:') THEN TO_TIMESTAMP('1900-01-01 ' || TRIM(REGEXP_REPLACE(" in local
        assert form not in local and "'%s'" % tsql_date_text.OFFSET_END in local
        assert "AaPpMm" not in local and "AaPpMm" in found


WIDE = [("oracle", "TRY_CAST(s AS time(0))", 6), ("oracle", "TRY_CAST(s AS datetime2(0))", 4),
        ("oracle", "TRY_CAST(s AS datetime)", 9), ("oracle", "CAST(s AS datetime)", 7),
        ("oracle", "TRY_CONVERT(datetime, s, 120)", 10), ("oracle", "TRY_CAST(s AS smalldatetime)", 13),
        ("oracle", "CAST(s AS smalldatetime)", 9), ("oracle", "DATETRUNC(week, CAST(s AS datetime))", 2),
        ("oracle", "EOMONTH(CAST(s AS datetime), 1)", 3),
        ("postgres", "TRY_CAST(s AS datetime)", 13), ("postgres", "TRY_CAST(s AS date)", 18),
        ("postgres", "CAST(TRY_CAST(s AS datetime) AS datetime2(0))", 10),
        ("postgres", "CAST(DATEADD(day, 1, TRY_CAST(s AS datetime)) AS datetime2(0))", 6)]


@pytest.mark.parametrize("target, expression, count", WIDE)
def test_a_statement_with_many_conversions_of_a_text_column_translates(target, expression, count):
    found_in("SELECT %s FROM loads" % ", ".join("%s AS c%d" % (expression, n) for n in range(count)), target)


@pytest.mark.parametrize("expression", ["TRY_CAST(s AS datetime)", "CAST(s AS date)", "ISDATE(s)",
                                        "CAST(s AS time(3))"])
def test_postgres_cleans_the_text_of_a_conversion_once(expression):
    found = found_in("SELECT %s AS v FROM loads" % expression, "postgres")
    assert found.count("REGEXP_REPLACE(RTRIM(") == (2 if " AS n FROM" in found else 1)
    assert (" AS n FROM" in found) == ("tsqlx_s.n" in found) and "tsqlx_s.b" in found


@pytest.mark.parametrize("dtype, rounding", [("datetime", " THEN CAST(CAST(TRUNC("),
                                             ("smalldatetime", " THEN TRUNC(CAST(")])
def test_oracle_needs_no_default_after_the_range_test(dtype, rounding):
    first, then = found_in("SELECT TRY_CAST(s AS %s) AS v FROM loads" % dtype, "oracle").split(rounding, 1)
    assert "DEFAULT NULL ON CONVERSION ERROR" in first and "DEFAULT NULL ON CONVERSION ERROR" not in then
    assert "DEFAULT NULL" not in found_in("SELECT CAST(s AS %s) AS v FROM loads" % dtype, "oracle")


@pytest.mark.parametrize("expression", [
    "TRY_CAST(LAG(s) OVER (ORDER BY id) AS date)", "CONVERT(datetime, MAX(s) OVER (PARTITION BY id))",
    "CAST(FIRST_VALUE(s) OVER (ORDER BY id) AS datetime2(0))", "ISDATE(LAG(s) OVER (ORDER BY id))",
    "TRY_PARSE(LAG(s) OVER (ORDER BY id) AS date)", "COALESCE(LAG(s) OVER (ORDER BY id), d_dt)"])
def test_postgres_refuses_the_text_of_a_window_value(expression):
    result = translated("SELECT %s AS v FROM loads" % expression, "postgres")
    assert not result.ok and result.refusal.id == "R25" and "derived table" in result.refusal.message
    assert " OVER (" in found_in("SELECT %s AS v FROM loads" % expression, "oracle")


def test_postgres_reads_a_window_value_of_a_derived_table_and_a_window_over_a_conversion():
    found_in("SELECT TRY_CAST(q.p AS date) AS v FROM (SELECT LAG(s) OVER (ORDER BY id) AS p FROM loads) AS q",
             "postgres")
    found_in("SELECT LAG(TRY_CAST(s AS date)) OVER (ORDER BY id) AS v FROM loads", "postgres")
    found_in("SELECT TRY_CAST(MAX(s) AS date) AS v FROM loads", "postgres")


ONCE = "SELECT CAST(%s AS datetime2(0)) AS v FROM loads%s"


@pytest.mark.parametrize("statement, once", [
    (ONCE % ("TRY_CAST(s AS datetime)", ""), True), (ONCE % ("TRY_CAST(s AS datetime)", " GROUP BY s"), True),
    (ONCE % ("TRY_CAST(s AS datetime)", " GROUP BY TRY_CAST(s AS datetime)"), False),
    (ONCE % ("MAX(TRY_CAST(s AS datetime))", ""), False),
    (ONCE % ("LAG(TRY_CAST(s AS datetime)) OVER (ORDER BY id)", ""), False), (ONCE % ("d_dt", ""), False)])
def test_postgres_rounds_a_long_value_that_it_reads_once(statement, once):
    assert ("AS tsqlx_o)" in found_in(statement, "postgres")) == once


@both
@pytest.mark.parametrize("name", ["s", "format", "fmt"])
def test_format_takes_the_pattern_of_a_variable(name, target):
    statement = "DECLARE @%s nvarchar(20) = N'yyyyMMdd'; SELECT FORMAT(d_dt, @%s) AS v FROM loads" % (name, name)
    assert "'YYYYMMDD')" in found_in(statement, target) and "'YYYYMMDD')" in found_in(statement, target, schema=False)
    number = "DECLARE @%s nvarchar(20) = N'N2'; SELECT FORMAT(id, @%s) AS v FROM loads" % (name, name)
    assert re.search(r"'FM[9,]+990\.00'\)", found_in(number, target))


@both
def test_format_keeps_the_number_pattern_of_a_variable_without_a_schema(target):
    for pattern in ("#,##0.00", "0"):
        assert found_in("DECLARE @f nvarchar(20) = N'%s'; SELECT FORMAT(price, @f) AS v FROM loads" % pattern, target,
                        schema=False) == found_in("SELECT FORMAT(price, N'%s') AS v FROM loads" % pattern, target,
                                                  schema=False)


@both
@pytest.mark.parametrize("statement,wanted", [
    ("CREATE TABLE [format] (a int, b int)", "CREATE TABLE format ( a "),
    ("CREATE TABLE Format (a int, b int, c int)", "CREATE TABLE Format ( a "),
    ("CREATE TABLE format (a int, b int, c int, d int)", "CREATE TABLE format ( a "),
    ("CREATE VIEW format (a, b) AS SELECT id, s FROM loads", "CREATE VIEW format ( a, b ) AS"),
    ("CREATE INDEX ix ON format (id, s)", " ON format(id"),
    ("INSERT INTO [format] (id, s) VALUES (1, 'x')", "INSERT INTO format ( id, s ) VALUES"),
    ("INSERT INTO format (id, s) VALUES (1, 'x')", "INSERT INTO format ( id, s ) VALUES")])
def test_a_table_with_the_name_of_a_function_keeps_its_name(statement, wanted, target):
    found = found_in(statement, target, "write")
    assert wanted.lower() in found.lower() and "TSQLX" not in found


@both
def test_a_query_name_with_the_name_of_a_function_keeps_its_name(target):
    items = "SELECT id, FORMAT(d_dt, @p) AS v FROM loads"
    for statement in ("WITH format (a, b) AS (%s) SELECT a, b FROM format", "SELECT format.a FROM (%s) AS format (a, b)",
                      "SELECT format.a FROM (%s) format (a, b)"):
        found = found_in("DECLARE @p nvarchar(20) = N'yyyyMMdd'; " + statement % items, target)
        assert "TSQLX" not in found and "'YYYYMMDD')" in found and len(re.findall(r"\bformat\b", found)) == 2


@both
@pytest.mark.parametrize("call", [
    "FORMAT(42, ('N2'), 'en-US', 0)", "FORMAT(42, @f, 'en-US', 0)", "FORMAT(d_dt, 'yyyy-MM-dd', 'en-US', 0)",
    "[FORMAT](d_dt, @f)"])
def test_format_refuses_a_call_that_sql_server_rejects(call, target):
    result = translated("DECLARE @f nvarchar(20) = N'N2'; SELECT %s AS v FROM loads" % call, target)
    assert not result.ok and result.refusal.id in ("R49", "R25"), result.sql


@both
def test_format_needs_a_literal_pattern(target):
    for pattern in ("s", "LEFT('yyyy-MM-dd', 7)", "'yyyy' + '-MM'", "CONCAT('yy', 'yy')"):
        for schema in (True, False):
            result = translated("SELECT FORMAT(d_dt, %s) AS v FROM loads" % pattern, target, schema=schema)
            assert not result.ok and result.refusal.id == "R36", result.sql
    assert "'YYYY-MM')" in found_in("SELECT FORMAT(d_dt, ('yyyy-MM')) AS v FROM loads", target)
    assert found_in("SELECT FORMAT(price, ('N2')) AS v FROM loads", target) == \
        found_in("SELECT FORMAT(price, 'N2') AS v FROM loads", target)


def test_a_user_column_with_the_name_of_the_parse_is_read_outside_it():
    rows = " FROM (VALUES ('13:45:10'), ('08:00:00')) AS t(%s)"
    for name, helper in (("v", "v_"), ("V", "v_"), ("x", "v")):
        found = found_in("SELECT CAST(%s AS time) AS a" % name + rows % name, "postgres")
        assert " AS %s) AS tsqlx_p)" % helper in found.replace(" )", ")") and "tsqlx_p.%s " % helper in found, found
    assert " AS v) AS tsqlx_p)" in found_in("SELECT CAST(t.v AS time) AS a" + rows % "v", "postgres").replace(" )", ")")
