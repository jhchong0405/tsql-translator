"""Text comparison, collations, ORDER BY, grouping, blank and binary constants, and the columns that they read."""

import json
from pathlib import Path

import pytest

from tsql_translator import Refused, translate, tsql_collation

FIXTURE = json.loads((Path(__file__).resolve().parent / "tsql_corpus" / "schema_fixture.json").read_text(
    encoding="utf-8"))["catalogues"]
BOTH = ("oracle", "postgres")


def sql(text, target, category="query", mode="read", schema=True, **options):
    """The translation on one line."""
    document = FIXTURE[category][target] if schema else None
    return " ".join(translate(text, target, schema=document, mode=mode, **options).sql.split())


def codes(text, target, category="query", mode="read"):
    return [n.code for n in translate(text, target, schema=FIXTURE[category][target], mode=mode).warnings]


def refusal(text, target, category="query", mode="read", schema=True):
    with pytest.raises(Refused) as info:
        sql(text, target, category, mode, schema)
    return info.value


def cases(table):
    """(text, target, fragments) of a table {text: {target or "both": fragment or fragments}}."""
    out = []
    for text, wanted in table.items():
        for key, fragments in wanted.items():
            for target in BOTH if key == "both" else (key,):
                out.append((text, target, (fragments,) if isinstance(fragments, str) else fragments))
    return out


WIDE_PAIR = "(VALUES (N'\uff21'), (N'A')) AS t(v)"


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("source", [
    "(SELECT * FROM %s) AS d", "(SELECT t.* FROM %s) AS d", "(SELECT * FROM (SELECT * FROM %s) AS e) AS d",
    "(SELECT v FROM %s) AS d"])
def test_two_widths_of_a_letter_behind_a_star_are_refused(source, target):
    found = refusal("SELECT DISTINCT v FROM " + source % WIDE_PAIR, target)
    assert found.code == "R25" and "that differ only in the width" in found.message
    assert sql("SELECT DISTINCT v FROM " + source % "(VALUES (N'B'), (N'A')) AS t(v)", target)


BLANK_KEY = "UPPER(NVL(RTRIM(COALESCE(S, '')), ' '))"
BLANK_SORT = "NLSSORT(NVL(RTRIM(COALESCE(S, '')), ' '), 'NLS_SORT=UCA0700_DUCET_CI_VN')"
BLANK_FORMS = {
    "ISNULL(s, '') = 'x'": BLANK_KEY + " = 'X'",
    "ISNULL(s, '') <> 'x'": BLANK_KEY + " <> 'X'",
    "NOT (ISNULL(s, '') = 'x')": "NOT ( " + BLANK_KEY + " = 'X' )",
    "ISNULL(s, '') < 'x'": BLANK_SORT + " < NLSSORT('x', 'NLS_SORT=UCA0700_DUCET_CI_VN')",
    "ISNULL(s, '') IN ('x', 'y')": BLANK_KEY + " IN ('X', 'Y')",
    "ISNULL(s, '') NOT IN ('x', 'y')": "NOT " + BLANK_KEY + " IN ('X', 'Y')",
    "ISNULL(s, '') NOT IN (SELECT 'b')": "NOT " + BLANK_KEY + " IN ( SELECT 'B' FROM DUAL )",
    "ISNULL(s, '') <> ALL (SELECT 'b')": BLANK_KEY + " <> ALL ( SELECT 'B' FROM DUAL )",
    "ISNULL(s, '') BETWEEN 'a' AND 'z'": BLANK_SORT + " BETWEEN NLSSORT('a', ",
    "ISNULL(s, '') NOT BETWEEN 'a' AND 'z'": "NOT " + BLANK_SORT + " BETWEEN NLSSORT('a', ",
    "ISNULL(s, '') BETWEEN '' AND 'a'": "( ( S IS NULL OR S >= RPAD(' ', LENGTH(S)) ) AND " + BLANK_SORT + " <= ",
    "ISNULL(s, '') LIKE 'x%'": "WHERE UPPER(COALESCE(S, '')) LIKE 'X%'",
    "NOT (ISNULL(s, '') LIKE 'x%')": "( NOT COALESCE(S, '') IS NULL AND UPPER(COALESCE(S, '')) LIKE 'X%' )",
    "ISNULL(s, '') NOT LIKE 'x%'": "( COALESCE(S, '') IS NULL OR NOT UPPER(COALESCE(S, '')) LIKE 'X%' )",
    "ISNULL(s, '') LIKE '%'": "WHERE 1 = 1",
    "ISNULL(s, '') NOT LIKE '%'": "WHERE 1 = 0",
    "COALESCE(s, '') <> 'x'": BLANK_KEY + " <> 'X'",
    "ISNULL(s, '') <> ISNULL(n, '')": BLANK_KEY + " <> UPPER(NVL(RTRIM(COALESCE(N, ",
    "ISNULL(s, '') + ISNULL(n, N'') <> 'x'": "UPPER(NVL(RTRIM(COALESCE(S, '') || COALESCE(N, N'')), ' ')) <> 'X'",
    "CONCAT(s, '') <> 'x'": "UPPER(NVL(RTRIM(S || ''), ' ')) <> 'X'",
    "UPPER(LTRIM(ISNULL(s, ''))) <> 'X'": "UPPER(NVL(RTRIM(LTRIM(COALESCE(S, ''))), ' ')) <> 'X'",
    "CASE WHEN id = 3 THEN 'x' ELSE '' END <> 'x'": "UPPER(NVL(RTRIM(CASE WHEN ID = 3 THEN 'x' ELSE '' END), ' '))",
    "IIF(id < 3, s, '') <> 'x'": "NVL2( CASE WHEN ID < 3 THEN S ELSE ' ' END, NVL(RTRIM(",
    "ISNULL(s, 'z') <> 'x'": "UPPER(NVL2(COALESCE(S, 'z'), NVL(RTRIM(COALESCE(S, 'z')), ' '), NULL)) <> 'X'",
    "s <> 'x'": "UPPER(NVL2(S, NVL(RTRIM(S), ' '), NULL)) <> 'X'",
}
BLANK_WITHOUT_W01 = ("ISNULL(s, '') <> 'x'", "ISNULL(s, '') NOT IN ('x', 'y')", "ISNULL(s, '') < 'x'",
                     "ISNULL(s, '') NOT LIKE 'x%'", "ISNULL(s, '') BETWEEN 'a' AND 'z'", "IIF(id < 3, s, '') <> 'x'")
BLANK_WRITES = {
    "UPDATE m_target SET qty = 0 WHERE ISNULL(val, '') <> 'x'":
        "WHERE UPPER(NVL(RTRIM(COALESCE(VAL, '')), ' ')) <> 'X'",
    "DELETE FROM m_target WHERE ISNULL(val, '') <> 'a'": "WHERE UPPER(NVL(RTRIM(COALESCE(VAL, '')), ' ')) <> 'A'",
    "DELETE FROM m_target WHERE COALESCE(val, '') NOT LIKE 'a%'":
        "WHERE ( COALESCE(VAL, '') IS NULL OR NOT UPPER(COALESCE(VAL, '')) LIKE 'A%' )",
    "MERGE m_target AS t USING m_source AS s ON t.id = s.id WHEN MATCHED AND ISNULL(t.val, '') <> ISNULL(s.val, '') "
    "THEN UPDATE SET val = s.val;":
        "CASE WHEN UPPER(NVL(RTRIM(COALESCE(t2.VAL, '')), ' ')) <> UPPER(NVL(RTRIM(COALESCE(s.VAL, '')), ' ')) THEN",
}
BLANK_KEYS = {
    "SELECT COUNT(*) AS n FROM blank_vals GROUP BY ISNULL(s, '')": "GROUP BY " + BLANK_KEY,
    "SELECT COUNT(DISTINCT ISNULL(s, '')) AS n FROM blank_vals": "COUNT(DISTINCT " + BLANK_KEY + ")",
    "SELECT id FROM blank_vals ORDER BY ISNULL(s, ''), id DESC": "ORDER BY " + BLANK_SORT,
    "SELECT ROW_NUMBER() OVER (PARTITION BY ISNULL(s, '') ORDER BY id) AS r FROM blank_vals":
        "PARTITION BY " + BLANK_KEY,
}


@pytest.mark.parametrize("condition", BLANK_FORMS)
def test_blank_values_on_oracle(condition):
    out = sql("SELECT id FROM blank_vals WHERE " + condition, "oracle")
    assert BLANK_FORMS[condition] in out, out


@pytest.mark.parametrize("condition", BLANK_WITHOUT_W01)
def test_an_exact_blank_gives_no_warning(condition):
    assert "W01" not in codes("SELECT id FROM blank_vals WHERE " + condition, "oracle")


def test_a_shown_blank_keeps_the_warning():
    assert "W01" in codes("SELECT ISNULL(s, '') AS s FROM blank_vals WHERE ISNULL(s, '') <> 'x'", "oracle")


@pytest.mark.parametrize("text", BLANK_WRITES)
def test_blank_values_in_a_write(text):
    out = sql(text, "oracle", "dml", "write")
    assert BLANK_WRITES[text] in out, out


@pytest.mark.parametrize("text", BLANK_KEYS)
def test_blank_values_as_a_key(text):
    out = sql(text, "oracle")
    assert BLANK_KEYS[text] in out, out


WRAPPED = ("('')", "((''))", "CAST('' AS varchar(10))", "LTRIM('')", "UPPER((''))", "CONVERT(varchar(5), '')")
WRAPPED_FORMS = {
    "s <> %s": "WHERE NOT ( LENGTH(S) > 0 AND RTRIM(S) IS NULL )",
    "s NOT IN (%s, 'x')": "NOT ( ( LENGTH(S) > 0 AND RTRIM(S) IS NULL ) OR ",
    "NULLIF(s, %s) IS NULL": "CASE WHEN ( LENGTH(S) > 0 AND RTRIM(S) IS NULL ) THEN NULL ELSE S END IS NULL",
    "CASE s WHEN %s THEN 1 ELSE 0 END = 1": "CASE WHEN ( LENGTH(S) > 0 AND RTRIM(S) IS NULL ) THEN 1",
}


@pytest.mark.parametrize("form", WRAPPED_FORMS)
@pytest.mark.parametrize("blank", WRAPPED)
def test_a_wrapped_blank_is_the_blank(form, blank):
    out = sql("SELECT id FROM blank_vals WHERE " + form % blank, "oracle")
    assert WRAPPED_FORMS[form] in out, out


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("blank", ["('')", "(('  '))", "CAST('' AS varchar(10))"])
def test_a_wrapped_blank_against_a_number(blank, target):
    out = sql("SELECT id FROM blank_vals WHERE id = " + blank, target)
    assert "id = 0" in out.lower(), out


def test_a_wrapped_blank_of_a_variable():
    out = sql("DECLARE @f varchar(10) = ''; DELETE FROM orders WHERE status <> (@f)", "oracle", "dml", "write")
    assert "WHERE NOT ( LENGTH(STATUS) > 0 AND RTRIM(STATUS) IS NULL )" in out, out


def test_a_blank_in_an_assignment_stays():
    assert "SET STATUS = ( '' )" in sql("UPDATE orders SET status = ('') WHERE order_id = 1", "oracle", "dml", "write")


def test_a_char_pattern_keeps_its_blanks():
    assert "'^      *$'" in translate("SELECT 1 AS a FROM blank_vals WHERE s LIKE CAST('' AS char(5))", "postgres",
                                      schema=FIXTURE["query"]["postgres"]).sql


REPLACED_BLANKS = ("COALESCE(CASE WHEN id = 1 THEN '' ELSE 'c' END, s) = 'a'",
                   "COALESCE(CASE WHEN id = 1 THEN '' ELSE 'c' END, s) LIKE 'a%'",
                   "id IN (SELECT id FROM blank_vals ORDER BY COALESCE(CASE WHEN id = 1 THEN '' ELSE 'c' END, s) "
                   "OFFSET 0 ROWS)")
DROPPED_ARGUMENTS = {
    "COALESCE(CAST('' AS varchar(2)), s) = 'a'": "UPPER(NVL(RTRIM(CAST('' AS VARCHAR2(2 CHAR))), ' ')) = 'A'",
    "ISNULL(ISNULL(s, ''), n) = 'a'": BLANK_KEY + " = 'A'",
    "ISNULL(ISNULL(s, ''), n) LIKE 'a%'": "UPPER(COALESCE(S, '')) LIKE 'A%'",
    "COALESCE(COALESCE(s, ''), n, 'z') = 'a'": BLANK_KEY + " = 'A'",
}


@pytest.mark.parametrize("condition", REPLACED_BLANKS)
def test_a_blank_that_a_later_argument_replaces_on_oracle_keeps_the_warning(condition):
    assert "W01" in codes("SELECT id FROM blank_vals WHERE " + condition, "oracle")


def test_a_blank_before_a_column_without_a_type_keeps_the_warning():
    result = translate("SELECT 1 AS v FROM t WHERE COALESCE(x, '', y) = 'a'", "oracle")
    assert "W01" in {note.code for note in result.warnings}


@pytest.mark.parametrize("condition", DROPPED_ARGUMENTS)
def test_an_argument_after_a_blank_goes_on_oracle(condition):
    text = "SELECT id FROM blank_vals WHERE " + condition
    out = sql(text, "oracle")
    assert DROPPED_ARGUMENTS[condition] in out and "W01" not in codes(text, "oracle"), out


NULLIF_TYPES = {
    "NULLIF(CAST(N'' AS nvarchar(10)), N'')": ("VARCHAR2(10 CHAR)", "VARCHAR(10)"),
    "NULLIF(CAST('' AS char(20)), '')": ("CHAR(20 CHAR)", "CHAR(20)"),
    "NULLIF(@p, N'')": ("VARCHAR2(12 CHAR)", "VARCHAR(12)"),
    "NULLIF(LTRIM(@p), N'')": ("VARCHAR2(12 CHAR)", "VARCHAR(12)"),
    "NULLIF(@m, N'')": ("VARCHAR2(4000 CHAR)", "TEXT"),
    "NULLIF('', '')": ("VARCHAR2(1 CHAR)", "VARCHAR(1)"),
}


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("value", NULLIF_TYPES)
def test_nullif_of_a_blank_has_the_type_of_its_first_argument(value, target):
    text = "DECLARE @p nvarchar(12) = N'', @m nvarchar(max) = N''; SELECT %s AS v INTO newt" % value
    out = sql(text, target, "dml", "write")
    assert "SELECT CAST(NULL AS %s) AS v" % NULLIF_TYPES[value][BOTH.index(target)] in out, out


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("value", ["CAST(N'' AS nvarchar(10))", "@p"])
def test_the_default_of_nullif_counts_two_bytes_for_an_nvarchar(value, target):
    text = "DECLARE @p nvarchar(10) = N''; SELECT DATALENGTH(ISNULL(NULLIF(%s, N''), N'hello')) AS v" % value
    assert "2 * " in sql(text, target, schema=False)


BLANK_IN = "DECLARE @p varchar(10) = ''; SELECT id FROM blank_vals WHERE "
BLANK_IN_COLUMNS = {
    "@p IN (s, n)": ("'' IN (UPPER(RTRIM(s)), UPPER(RTRIM(n)))",
                     "( ( LENGTH(S) > 0 AND RTRIM(S) IS NULL ) OR ( LENGTH(N) > 0 AND RTRIM(N) IS NULL ) )"),
    "TRIM(@p) IN (s, n)": ("'' IN (UPPER(RTRIM(s)), UPPER(RTRIM(n)))", "( ( LENGTH(S) > 0 AND RTRIM(S) IS NULL ) OR "),
    "LTRIM(RTRIM(@p)) IN (s)": ("'' IN (UPPER(RTRIM(s)))", "( ( LENGTH(S) > 0 AND RTRIM(S) IS NULL ) )"),
    "CAST(@p AS varchar(5)) NOT IN (s, 'x')": ("NOT '' IN (UPPER(RTRIM(s)), 'X')",
                                              "NOT ( ( LENGTH(S) > 0 AND RTRIM(S) IS NULL ) )"),
    "@p IN (s, NULL)": ("'' IN (UPPER(RTRIM(s)), NULL)", "( ( LENGTH(S) > 0 AND RTRIM(S) IS NULL ) OR ' ' = "),
    "@p IN (s, ' ')": ("WHERE 1 = 1", "WHERE 1 = 1"),
}


@pytest.mark.parametrize("condition", BLANK_IN_COLUMNS)
def test_a_blank_in_a_list_of_columns(condition):
    for target, wanted in zip(("postgres", "oracle"), BLANK_IN_COLUMNS[condition]):
        out = sql(BLANK_IN + condition, target)
        assert wanted in out, out


BLANK_QUANTIFIED = {
    "@p = ANY (SELECT s FROM blank_vals)": ("'' = ANY ( SELECT UPPER(RTRIM(s))", "' ' = ANY ( SELECT UPPER(NVL2(S, "),
    "LTRIM(@p) = ANY (SELECT '0')": ("'' = ANY ( SELECT '0' )", "' ' = ANY ( SELECT '0' FROM DUAL )"),
    "UPPER(@p) <> ALL (SELECT s FROM blank_vals)": ("'' <> ALL ( SELECT UPPER(RTRIM(s))",
                                                    "' ' <> ALL ( SELECT UPPER(NVL2(S, "),
    "@p = ANY (SELECT id FROM blank_vals)": ("0 = ANY ( SELECT id", "0 = ANY ( SELECT ID"),
}


@pytest.mark.parametrize("condition", BLANK_QUANTIFIED)
def test_a_blank_beside_a_quantified_subquery(condition):
    for target, wanted in zip(("postgres", "oracle"), BLANK_QUANTIFIED[condition]):
        out = sql(BLANK_IN + condition, target)
        assert wanted in out, out


ORDER_FORMS = {
    "SELECT state + ' / ' + city AS city, COUNT(*) AS n FROM customers GROUP BY state, city ORDER BY city":
        {"postgres": "ORDER BY LOWER(RTRIM(MIN(state) || ' / ' || MIN(city))) COLLATE \"und-x-icu\""},
    "SELECT status AS s, COUNT(*) AS status FROM orders GROUP BY status ORDER BY status":
        {"postgres": "ORDER BY status NULLS FIRST", "oracle": 'ORDER BY "status" NULLS FIRST'},
    "SELECT DISTINCT state AS city, city AS state, COUNT(*) OVER () AS w FROM customers ORDER BY customers.city":
        {"postgres": "ORDER BY LOWER(RTRIM(MIN(u_.state))) COLLATE \"und-x-icu\"",
         "oracle": "ORDER BY NLSSORT( NVL2(MIN(u_.state), "},
    "SELECT DISTINCT UPPER(c.state) AS u, COUNT(*) OVER () AS w FROM customers c ORDER BY UPPER(c.state)":
        {"postgres": "ORDER BY LOWER(RTRIM(MIN(u_.u))) COLLATE \"und-x-icu\""},
    "SELECT a.city, b.city AS other FROM customers a JOIN customers b ON b.customer_id = a.customer_id ORDER BY city":
        {"postgres": "ORDER BY LOWER(RTRIM(a.city)) COLLATE \"und-x-icu\"", "oracle": "ORDER BY NLSSORT(NVL2(a.CITY, "},
    "SELECT order_id, CASE WHEN status = 'paid' THEN 'zz' ELSE status END AS s FROM orders ORDER BY s":
        {"postgres": "ORDER BY LOWER(RTRIM(CASE WHEN UPPER(RTRIM(status)) = 'PAID' THEN 'zz' ELSE status END))"},
    "SELECT customer_id, MAX(status) AS m FROM orders GROUP BY customer_id ORDER BY 2":
        {"postgres": "ORDER BY LOWER( RTRIM( ( ARRAY_AGG( status ORDER BY "},
    "SELECT city COLLATE DATABASE_DEFAULT AS w FROM customers ORDER BY w":
        {"postgres": "ORDER BY LOWER(RTRIM(city)) COLLATE \"und-x-icu\""},
    "SELECT city COLLATE Latin1_General_BIN2 AS c FROM customers ORDER BY 1":
        {"postgres": "ORDER BY RTRIM(city) COLLATE \"C\"", "oracle": "'NLS_SORT=BINARY'"},
    "SELECT * FROM products ORDER BY 4": {"postgres": "ORDER BY LOWER(RTRIM(name)) COLLATE \"und-x-icu\"",
                                          "oracle": "ORDER BY NLSSORT(NVL2(NAME, "},
    "SELECT * FROM products ORDER BY 1 DESC": {"both": "ORDER BY 1 DESC NULLS LAST"},
    "SELECT product_id + 100 AS x, p.* FROM products AS p ORDER BY 5":
        {"postgres": "ORDER BY LOWER(RTRIM(p.name)) COLLATE \"und-x-icu\""},
    "WITH c AS (SELECT product_id, name FROM products) SELECT * FROM c ORDER BY 2 OFFSET 1 ROWS":
        {"postgres": "ORDER BY LOWER(RTRIM(name)) COLLATE \"und-x-icu\" NULLS FIRST OFFSET 1"},
    "(SELECT city FROM customers) ORDER BY 1":
        {"postgres": "SELECT city FROM customers ORDER BY LOWER(RTRIM(city)) COLLATE \"und-x-icu\""},
    "(SELECT 'a' AS v UNION ALL SELECT 'B') ORDER BY v":
        {"both": "u_.v", "postgres": "ORDER BY LOWER(RTRIM(u_.v)) COLLATE \"und-x-icu\""},
    "(SELECT TOP 2 city FROM customers ORDER BY credit_limit) ORDER BY city OFFSET 1 ROWS":
        {"postgres": "ORDER BY credit_limit NULLS FIRST LIMIT 2 ) AS u_ ORDER BY LOWER(RTRIM(u_.city)) COLLATE"},
    "SELECT 'a' AS v UNION ALL SELECT 'B' COLLATE Latin1_General_BIN ORDER BY v":
        {"postgres": "ORDER BY RTRIM(u_.v) COLLATE \"C\"", "oracle": "'NLS_SORT=BINARY'"},
    "SELECT TOP (1) a.x FROM (VALUES ('a'), ('B')) AS a(x) CROSS JOIN (VALUES (1)) AS b(i) ORDER BY x COLLATE "
    "Latin1_General_BIN2": {"postgres": "ORDER BY RTRIM(a.x) COLLATE \"C\"",
                            "oracle": "ORDER BY NLSSORT(NVL2(a.x, NVL(RTRIM(a.x), ' '), NULL), 'NLS_SORT=BINARY')"},
    "SELECT city AS c FROM customers ORDER BY c COLLATE Latin1_General_BIN2":
        {"postgres": "ORDER BY RTRIM(city) COLLATE \"C\"", "oracle": "'NLS_SORT=BINARY'"},
    "SELECT e.k FROM (SELECT city COLLATE Latin1_General_BIN2 AS k FROM customers) AS e CROSS JOIN orders o ORDER BY k "
    "COLLATE Latin1_General_CI_AS": {"postgres": "ORDER BY LOWER(RTRIM(e.k)) COLLATE \"und-x-icu\"",
                                     "oracle": "'NLS_SORT=UCA0700_DUCET_CI_VN'"},
    "SELECT city FROM customers ORDER BY CASE state COLLATE Latin1_General_BIN2 WHEN 'x' THEN city ELSE 'b' END":
        {"postgres": "ORDER BY LOWER(RTRIM(CASE RTRIM(state) WHEN 'x' THEN city ELSE 'b' END)) COLLATE \"und-x-icu\""},
}
ORDER_REFUSALS = {
    "SELECT c.city FROM customers c JOIN orders o ON o.customer_id = c.customer_id ORDER BY city COLLATE "
    "Latin1_General_CS_AS": "R30",
    "SELECT DISTINCT LEFT(city, 1) AS x, COUNT(*) OVER () AS w FROM customers ORDER BY city": "R25",
    "SELECT * FROM (SELECT customer_id, customer_guid FROM customers) AS d ORDER BY 2": "R25",
    "(SELECT customer_guid FROM customers) ORDER BY 1": "R25",
    "SELECT 'a' AS v UNION ALL SELECT 'B' COLLATE Latin1_General_CS_AS ORDER BY v": "R30",
}


@pytest.mark.parametrize("text, target, fragments", cases(ORDER_FORMS))
def test_order_by(text, target, fragments):
    out = sql(text, target)
    assert all(f in out for f in fragments), out


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text", ORDER_REFUSALS)
def test_order_by_refusals(text, target):
    assert refusal(text, target).code == ORDER_REFUSALS[text]


def test_a_reference_keeps_the_quotes_of_a_name():
    text = 'SELECT * FROM (SELECT city AS [n"; --] FROM customers) AS d UNION SELECT state FROM customers ORDER BY 1'
    for target in BOTH:
        out = sql(text, target)
        assert 'u_."n' in out and "u_.n" not in out, out


PRIVATE_NAMES = {
    "SELECT DISTINCT v AS c2_, MAX(n) FROM (VALUES ('x', 1, 7)) AS t(v, n, g) GROUP BY v, g":
        ("MAX(n) AS c2__ FROM", "u_.c2__ FROM", ", u_.c2__"),
    "SELECT city AS c2_, state + '' FROM customers UNION SELECT status, 'q' FROM orders":
        ("AS c2__ FROM", "MIN(u_.c2_)", "MIN(u_.c2__)"),
    "SELECT city AS c2_, state + '' FROM customers EXCEPT SELECT status, 'q' FROM orders":
        ("AS c2__ FROM", "MIN(u_.c2_)", "MIN(u_.c2__)"),
    "SELECT city AS c2_, state + '' FROM customers INTERSECT SELECT status, 'q' FROM orders":
        ("AS c2__ FROM", "MIN(u_.c2_)", "MIN(u_.c2__)"),
    "SELECT city AS c2_, state + '' FROM customers UNION ALL SELECT status, 'q' FROM orders ORDER BY 1":
        ("AS c2__ FROM", "u_.c2__ FROM", "RTRIM(u_.c2_)"),
    "(SELECT TOP 2 city, state + '' FROM (SELECT city, state, name AS c2_ FROM customers) AS d ORDER BY c2_) ORDER BY "
    "1": ("AS c2__ FROM", "RTRIM(c2_)", "RTRIM(u_.city)"),
    "SELECT DISTINCT city, MAX(customer_id) FROM customers GROUP BY city, state": ("AS c2_ FROM", "u_.c2_ FROM"),
}


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text", PRIVATE_NAMES)
def test_a_private_name_is_no_name_of_the_statement(text, target):
    out = sql(text, target)
    assert all(f.lower() in out.lower() for f in PRIVATE_NAMES[text]), out


GROUP_FORMS = {
    "SELECT DISTINCT MIN(city) AS m FROM customers GROUP BY customer_id":
        {"both": "SELECT MIN(u_.m) AS ",
         "postgres": "GROUP BY customer_id ) AS u_ GROUP BY UPPER(RTRIM(u_.m))"},
    "SELECT DISTINCT TOP 2 name, COUNT(*) AS n FROM products GROUP BY name, parent_id ORDER BY name":
        {"postgres": ("GROUP BY UPPER(RTRIM(u_.name)), u_.n",
                      "ORDER BY LOWER(RTRIM(MIN(u_.name))) COLLATE \"und-x-icu\" NULLS FIRST LIMIT 2")},
    "SELECT DISTINCT city, COUNT(*) AS n FROM customers GROUP BY city ORDER BY city":
        {"postgres": "SELECT MIN(city) AS city, COUNT(*) AS n FROM customers GROUP BY UPPER(RTRIM(city)) ORDER BY "
                     "LOWER(RTRIM(MIN(city)))"},
    "SELECT DISTINCT city, PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY credit_limit) OVER (PARTITION BY city) AS m "
    "FROM customers": {"oracle": "SELECT MIN(u_.CITY) AS CITY, u_.m AS \"m\" FROM ( SELECT CITY, PERCENTILE_DISC"},
    "SELECT DISTINCT city, FIRST_VALUE(credit_limit) IGNORE NULLS OVER (ORDER BY customer_id) AS f FROM customers":
        {"oracle": "GROUP BY UPPER(NVL2(u_.CITY, NVL(RTRIM(u_.city), ' '), NULL)), u_.f"},
    "SELECT v, COUNT(*) AS n FROM (VALUES ('a'), ('b')) AS t(v) GROUP BY GROUPING SETS ((v), ())":
        {"postgres": ("CASE WHEN GROUPING(UPPER(RTRIM(v))) = 1 THEN NULL ELSE MIN(v) END AS v",
                      "GROUPING SETS ( ( UPPER(RTRIM(v)) ), () )")},
    "SELECT status, COUNT(*) AS n FROM orders GROUP BY (status)":
        {"postgres": "SELECT MIN(status) AS status, COUNT(*) AS n FROM orders GROUP BY ( UPPER(RTRIM(status)) )"},
    "SELECT status, LAG(status) OVER (ORDER BY status) AS p FROM orders GROUP BY status":
        {"both": "LAG(MIN(status)) OVER"},
    "SELECT status, MAX(status) OVER () AS m, COUNT(status) OVER () AS c FROM orders GROUP BY status":
        {"postgres": ("MAX(MIN(status) COLLATE \"en-US-x-icu\") OVER ()", "COUNT(MIN(status)) OVER ()")},
    "SELECT c.city, (SELECT MAX(c2.customer_id) FROM customers c2 WHERE c2.city = c.city) AS m FROM customers c "
    "GROUP BY c.city": {"postgres": "WHERE UPPER(RTRIM(c2.city)) = UPPER(RTRIM(MIN(c.city)))"},
    "SELECT c.city, (SELECT COUNT(*) FROM customers c2 WHERE c2.city = c.city) AS n FROM customers c GROUP BY c.city":
        {"oracle": "= UPPER(NVL2(c.CITY, NVL(RTRIM(c.CITY), ' '), NULL)) )"},
}
GROUP_ORACLE_REFUSALS = (
    "SELECT c.city, (SELECT COUNT(*) FROM customers c2 WHERE c2.city > c.city) AS m FROM customers c GROUP BY c.city",
    "SELECT o.status, (SELECT o.status + '!') AS b FROM orders o GROUP BY o.status",
    "SELECT status, (SELECT status + '!') AS b FROM orders GROUP BY status",
    "SELECT o.status, (SELECT status) AS b FROM orders o GROUP BY o.status",
    "SELECT status, (SELECT b.x FROM (SELECT status AS x) b) AS b FROM orders GROUP BY status",
    "WITH q AS (SELECT status FROM orders) SELECT status, (SELECT status + '!') AS b FROM q GROUP BY status",
    "SELECT city, (SELECT COUNT(*) FROM customers c2 WHERE c2.city > customers.city) AS m FROM customers GROUP BY city",
    "SELECT (SELECT COUNT(o.order_id) FROM customers c WHERE c.customer_id = 1) AS v FROM orders o",
    "SELECT o.customer_id, (SELECT COUNT(*) FROM orders x WHERE x.total_amount > MAX(o.total_amount)) AS n FROM orders "
    "o GROUP BY o.customer_id",
)


@pytest.mark.parametrize("text, target, fragments", cases(GROUP_FORMS))
def test_group_by(text, target, fragments):
    out = sql(text, target)
    assert all(f.lower() in out.lower() for f in fragments), out


@pytest.mark.parametrize("text", GROUP_ORACLE_REFUSALS)
def test_group_by_refusals_on_oracle(text):
    assert refusal(text, "oracle").code == "R25"
    sql(text, "postgres")


TWO_COLUMN_AGGREGATES = (
    "SELECT (SELECT SUM(a.x + b.y) FROM (SELECT 10 AS y) AS b) AS v FROM (VALUES (1), (2)) AS a(x)",
    "SELECT o.status, (SELECT MAX(o.status + '-' + c.code) FROM customers c) AS n FROM orders o GROUP BY o.status",
    "SELECT c.city, (SELECT MAX(CASE WHEN c2.city = c.city THEN 1 ELSE 0 END) FROM customers c2) AS m FROM customers c "
    "GROUP BY c.city",
    "SELECT o.order_id, (SELECT COUNT(DISTINCT c.customer_id + order_id) FROM customers c) AS n FROM orders o",
)


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text", TWO_COLUMN_AGGREGATES)
def test_an_aggregate_of_an_outer_and_another_column_is_refused(text, target):
    refused = refusal(text, target)
    assert refused.code == "R25" and "Msg 8124" in refused.message


@pytest.mark.parametrize("text", [
    "SELECT a.x, (SELECT SUM(b.y * b.z) FROM (SELECT 5 AS y, 2 AS z) AS b WHERE b.y > a.x) AS v FROM (VALUES (1)) AS a(x)",
    "SELECT SUM(o.order_id * c.customer_id) AS v FROM orders o JOIN customers c ON c.customer_id = o.customer_id",
    "SELECT o.order_id, (SELECT SUM(c.credit_limit) OVER (PARTITION BY o.order_id) FROM customers c WHERE c.customer_id = "
    "1) AS v FROM orders o"])
def test_an_aggregate_of_columns_of_one_query_translates(text):
    assert "SUM(" in sql(text, "postgres") and "SUM(" in sql(text, "oracle")


OUTER_SUM = "SELECT o.customer_id FROM orders o GROUP BY o.customer_id HAVING %s c.credit_limit < SUM(o.total_amount))"


def test_an_outer_aggregate_in_exists_of_having_translates_on_oracle():
    exists = "%sEXISTS (SELECT 1 FROM customers c WHERE c.customer_id = o.customer_id AND"
    for text in (exists % "", exists % "NOT "):
        assert "< CASE WHEN SUM(o.TOTAL_AMOUNT) BETWEEN" in sql(OUTER_SUM % text, "oracle")
    other = "1 = (SELECT COUNT(*) FROM customers c WHERE"
    assert "reads columns of its outer query only" in refusal(OUTER_SUM % other, "oracle").message


def test_an_aggregate_of_a_bare_outer_column_is_refused_on_oracle():
    text = "SELECT (SELECT MAX(status)) AS b FROM orders"
    assert "an aggregate in a subquery that reads columns of its outer query only" in refusal(text, "oracle").message


@pytest.mark.parametrize("target", BOTH)
def test_grouping_tests_the_key_of_its_table(target):
    text = ("SELECT LEFT(a.v, 1) AS x, LEFT(b.v, 1) AS y, COUNT(*) AS n FROM (VALUES ('p')) AS a(v) CROSS JOIN (VALUES "
            "('q')) AS b(v) GROUP BY CUBE (LEFT(a.v, 1), LEFT(b.v, 1))")
    out = sql(text, target, schema=False)
    first, second = out.split("END AS ")[:2]
    assert "a.v" in first and "b.v" not in first
    assert "b.v" in second and "a.v" not in second


CITY_KEY = "NVL2(CITY, NVL(RTRIM(CITY), ' '), NULL)"


@pytest.mark.parametrize("collate, oracle, postgres", [
    ("", "UPPER(%s)" % CITY_KEY, "CASE WHEN RTRIM(city) = '' THEN LEFT(city, 1) ELSE UPPER(RTRIM(city)) END"),
    (" COLLATE Latin1_General_CI_AS", "UPPER(%s)" % CITY_KEY,
     "CASE WHEN RTRIM(city) = '' THEN LEFT(city, 1) ELSE UPPER(RTRIM(city)) END"),
    (" COLLATE Latin1_General_BIN2", CITY_KEY, "RTRIM(city)")])
def test_an_approximate_count_of_text_ignores_the_case(collate, oracle, postgres):
    text = ("SELECT APPROX_COUNT_DISTINCT(city%s) AS n, APPROX_COUNT_DISTINCT(customer_id) AS m, COUNT(DISTINCT state) "
            "AS s FROM customers" % collate)
    out = sql(text, "oracle")
    assert "APPROX_COUNT_DISTINCT(%s)" % oracle in out, out
    assert "APPROX_COUNT_DISTINCT(CUSTOMER_ID)" in out and "COUNT(DISTINCT UPPER(" in out, out
    out = sql(text, "postgres")
    assert "DISTINCT %s" % postgres in out and "COUNT(DISTINCT customer_id) AS m, " in out, out
    assert "COUNT(DISTINCT UPPER(RTRIM(state))) AS s" in out, out


COLLATION_KINDS = {
    "Latin1_General_CI_AS": "ci", "Latin1_General_100_CI_AS": "ci", "SQL_Latin1_General_CP1_CI_AS": "ci",
    "French_CI_AS": "ci_language", "Chinese_PRC_CI_AS": "ci_language", "Finnish_Swedish_CI_AS": "ci_language",
    "Latin1_General_CS_AS": "cs", "Turkish_CS_AS": "cs", "Latin1_General_BIN2": "bin", "Turkish_BIN": "bin",
    "DATABASE_DEFAULT": "default", "Turkish_CI_AS": None, "Azeri_Latin_100_CI_AS": None, "Latin1_General_CI_AI": None,
    "Nonsense": None, "Nonexistent_CI_AS": None, "Nonexistent_BIN2": None, "Latin1_General_CI": None,
    "Latin1_General_CI_AS_CS": None, "SQL_Latin1_General_CI_AS": None, "German_PhoneBook_CI_AS": None,
    "German_PhoneBook_100_CS_AS": None, "German_PhoneBook_BIN2": "bin", "Danish_Norwegian_CI_AS": "ci_language",
    "SQL_Latin1_General_CP850_BIN": "bin", "Latin1_General_100_CI_AS_KS_WS_SC_UTF8": "ci",
    "Latin1_General_100_BIN2_UTF8": "bin", "Japanese_Bushu_Kakusu_140_CS_AS_KS_WS_VSS": "cs",
    "SQL_EBCDIC277_2_CP1_CS_AS": "cs", "SQL_Scandinavian_Pref_CP850_CI_AS": "ci_language",
    "SQL_Latin1_General_CP1_BIN2_UTF8": None, "SQL_Latin1_General_CP1_CI_AS_UTF8": None,
    "Latin1_General_BIN2_UTF8": None, "Latin1_General_CI_AS_UTF8": None, "Latin1_General_100_CI_AS_UTF8": None,
    "Latin1_General_100_BIN_UTF8": None, "Japanese_90_CI_AS_SC_UTF8": "ci_language",
    "Japanese_XJIS_140_CS_AS_UTF8": "cs", "Japanese_XJIS_140_BIN2_UTF8": "bin",
    "Japanese_Bushu_Kakusu_140_CI_AS_KS_WS_VSS_UTF8": "ci_language",
}
BINARY_KEY = "(SELECT customer_id, name, city, state COLLATE Latin1_General_BIN2 AS k FROM customers) AS d"
HIERARCHY = ("WITH r AS (SELECT d.customer_id, d.k FROM " + BINARY_KEY + " WHERE d.customer_id = 1 UNION ALL SELECT "
             "c.customer_id, r.k FROM customers c JOIN r ON c.customer_id = r.customer_id + 1) ")
COLLATION_FORMS = {
    "SELECT 1 AS n FROM " + BINARY_KEY + " WHERE (CASE d.k WHEN 'x' THEN 'a' ELSE 'b' END) = 'A'":
        {"postgres": "UPPER(RTRIM(( CASE RTRIM(d.k) WHEN 'x' THEN 'a' ELSE 'b' END ))) = 'A'",
         "oracle": "UPPER( NVL2( ( CASE NVL2(d.k, NVL(RTRIM(d.k), ' '), NULL) WHEN 'x' THEN 'a'"},
    "SELECT 1 AS n FROM " + BINARY_KEY + " WHERE CASE d.k WHEN 'x' THEN d.name ELSE 'b' END = 'A'":
        {"postgres": "UPPER(RTRIM(CASE RTRIM(d.k) WHEN 'x' THEN d.name ELSE 'b' END)) = 'A'"},
    "SELECT 1 AS n FROM " + BINARY_KEY + " WHERE CASE d.name WHEN 'x' THEN d.k ELSE 'b' END = 'A'":
        {"postgres": "WHERE RTRIM(CASE UPPER(RTRIM(d.name)) WHEN 'X' THEN d.k ELSE 'b' END) = 'A'"},
    "SELECT 1 AS n FROM customers WHERE CASE city COLLATE Latin1_General_BIN2 WHEN 'x' THEN 'a' ELSE 'b' END = 'A'":
        {"postgres": "UPPER(RTRIM(CASE RTRIM(city) WHEN 'x' THEN 'a' ELSE 'b' END)) = 'A'"},
    "SELECT 1 AS n FROM " + BINARY_KEY + " WHERE LEFT('abc', LEN(d.k)) = 'A'": {"postgres": "UPPER( RTRIM( LEFT("},
    "SELECT 1 AS n FROM customers WHERE LEFT(name, LEN(city COLLATE Latin1_General_BIN2)) = 'A'":
        {"postgres": "UPPER( RTRIM( LEFT("},
    "SELECT 1 AS n FROM " + BINARY_KEY + " WHERE LEFT(d.k, 1) = 'A'": {"postgres": "WHERE RTRIM(LEFT("},
    "SELECT 1 AS n FROM " + BINARY_KEY + " WHERE CHOOSE(CHARINDEX('x', d.k), 'a', 'b') = 'A'":
        {"postgres": "UPPER(RTRIM(CASE POSITION('x' IN d.k) WHEN 1"},
    "SELECT 1 AS n FROM " + BINARY_KEY + " WHERE SUBSTRING(d.name, CHARINDEX('x', d.k), 1) = 'A'":
        {"postgres": "UPPER(RTRIM(SUBSTRING(d.name FROM POSITION('x' IN d.k) FOR 1))) = 'A'"},
    "SELECT DISTINCT CASE d.k WHEN 'x' THEN d.name ELSE 'b' END AS c FROM " + BINARY_KEY:
        {"postgres": "GROUP BY UPPER(RTRIM(CASE RTRIM(d.k) WHEN 'x' THEN d.name ELSE 'b' END))"},
    "SELECT x.m FROM (SELECT MAX(d.name) OVER (PARTITION BY d.k) AS m FROM " + BINARY_KEY + ") AS x WHERE x.m = 'A'":
        {"postgres": ("OVER (PARTITION BY RTRIM(d.k))", "WHERE UPPER(RTRIM(x.m)) = 'A'")},
    "SELECT x.m FROM (SELECT LAG(d.name) OVER (ORDER BY d.k) AS m FROM " + BINARY_KEY + ") AS x WHERE x.m = 'A'":
        {"postgres": ("OVER (ORDER BY RTRIM(d.k) COLLATE \"C\"", "WHERE UPPER(RTRIM(x.m)) = 'A'")},
    "SELECT d.city FROM " + BINARY_KEY + " GROUP BY d.city HAVING STRING_AGG(d.name, ',') WITHIN GROUP (ORDER BY d.k) "
    "= 'A'": {"postgres": "UPPER(RTRIM(STRING_AGG(d.name, ',' ORDER BY RTRIM(d.k) COLLATE \"C\" NULLS FIRST))) =",
              "oracle": "HAVING UPPER( NVL2( LISTAGG(d.NAME, ',') WITHIN GROUP (ORDER BY NLSSORT("},
    HIERARCHY + "SELECT customer_id FROM r WHERE k = 'A'": {"postgres": "WHERE RTRIM(k) = 'A'",
                                                            "oracle": "WHERE NVL2(k, NVL(RTRIM(k), ' '), NULL) = 'A'"},
    HIERARCHY + "SELECT customer_id FROM r ORDER BY k": {"postgres": "ORDER BY RTRIM(k) COLLATE \"C\"",
                                                         "oracle": "'NLS_SORT=BINARY'"},
    "SELECT COUNT(*) AS n FROM (SELECT city COLLATE Latin1_General_BIN2 AS c FROM customers) AS d WHERE d.c = 'klang'":
        {"postgres": "WHERE RTRIM(d.c) = 'klang'"},
    "WITH d AS (SELECT city COLLATE Latin1_General_BIN2 AS c FROM customers) SELECT c, COUNT(*) AS n FROM d GROUP BY c "
    "ORDER BY c": {"postgres": ("GROUP BY RTRIM(c)", "ORDER BY RTRIM(MIN(c)) COLLATE \"C\"")},
    "SELECT COUNT(*) AS n FROM (SELECT DISTINCT * FROM (SELECT * FROM (SELECT city COLLATE Latin1_General_BIN2 AS v "
    "FROM customers) AS t) AS u) AS y": {"postgres": "GROUP BY RTRIM(v)"},
    "SELECT v FROM (SELECT 'a' COLLATE Latin1_General_BIN AS v UNION ALL SELECT 'A') AS t WHERE v = 'a'":
        {"postgres": "WHERE RTRIM(v) = 'a'"},
    "SELECT d.c FROM (SELECT city COLLATE Latin1_General_BIN2 AS c FROM customers) d WHERE d.c COLLATE "
    "DATABASE_DEFAULT = 'klang'": {"postgres": "WHERE UPPER(RTRIM(d.c)) = 'KLANG'"},
    "SELECT MIN(city COLLATE Latin1_General_BIN2) AS a FROM customers": {"postgres": "MIN(city COLLATE \"C\")"},
    "SELECT MAX(city COLLATE Latin1_General_BIN2) OVER (PARTITION BY state) AS b FROM customers":
        {"postgres": "MAX(city COLLATE \"C\") OVER (PARTITION BY UPPER(RTRIM(state)))"},
    "SELECT CASE WHEN 'a' > 'B' COLLATE Latin1_General_BIN THEN 1 ELSE 0 END AS a":
        {"postgres": "'a' COLLATE \"C\" > 'B'"},
    "SELECT CASE WHEN 'z' < 'zz' THEN 1 ELSE 0 END AS a": {"postgres": "'z' COLLATE \"und-x-icu\" < 'zz'"},
    "SELECT CASE WHEN 'a' > ALL (SELECT 'B') THEN 1 ELSE 0 END AS a":
        {"postgres": "'a' COLLATE \"und-x-icu\" > ALL ( SELECT 'b' )"},
    "SELECT COUNT(*) AS n FROM customers WHERE city COLLATE French_CI_AS = 'klang' COLLATE French_CI_AS":
        {"postgres": "UPPER(RTRIM(city)) = 'KLANG'"},
}
COLLATION_REFUSALS = (
    "SELECT city FROM customers ORDER BY city COLLATE Chinese_PRC_CI_AS",
    "SELECT city FROM customers WHERE city COLLATE Finnish_Swedish_CI_AS < 'z'",
    "SELECT city FROM customers WHERE city = 'i' COLLATE Turkish_CI_AS",
    "SELECT MAX(d.c) AS m FROM (SELECT city COLLATE Latin1_General_CS_AS AS c FROM customers) AS d",
    "SELECT COUNT(*) AS n FROM customers c JOIN (SELECT city COLLATE Latin1_General_BIN2 AS v FROM customers) AS d ON "
    "d.v = c.city",
    "SELECT 1 AS n FROM " + BINARY_KEY + " WHERE CASE d.customer_id WHEN 1 THEN d.name ELSE d.k END = 'A'",
    "SELECT CASE WHEN N'ae' = N'\u00e4' COLLATE German_PhoneBook_CI_AS THEN 1 ELSE 0 END AS c",
    "SELECT COUNT(*) AS n FROM customers WHERE city > ALL (SELECT 'B' COLLATE Latin1_General_CS_AS)",
)
COLLATION_OF_A_SUBQUERY = {
    "SELECT COUNT(*) AS n FROM customers WHERE city IN (SELECT 'KLANG' COLLATE Latin1_General_BIN2)":
        "RTRIM(city) IN ( SELECT 'KLANG' )",
    "SELECT CASE WHEN 'a' = (SELECT 'A' COLLATE Latin1_General_CS_AS) THEN 1 ELSE 0 END AS a":
        "'a' = RTRIM(( SELECT 'A' ))",
    "SELECT CASE WHEN 'a' > ALL (SELECT 'B' COLLATE Latin1_General_BIN2) THEN 1 ELSE 0 END AS v":
        "'a' COLLATE \"C\" > ALL ( SELECT 'B' )",
    "SELECT CASE WHEN 'a' = ANY (SELECT 'A' COLLATE Latin1_General_BIN2) THEN 1 ELSE 0 END AS v":
        "'a' = ANY ( SELECT 'A' )",
}


@pytest.mark.parametrize("name", COLLATION_KINDS)
def test_collation_kind(name):
    assert tsql_collation._collation_kind(name) == COLLATION_KINDS[name]


@pytest.mark.parametrize("text, target, fragments", cases(COLLATION_FORMS))
def test_collation_of_a_source_column(text, target, fragments):
    out = sql(text, target)
    assert all(f in out for f in fragments), out


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text", COLLATION_REFUSALS)
def test_collation_refusals(text, target):
    assert refusal(text, target).code == "R30"


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("name", ["Nonexistent_CI_AS", "Nonexistent_BIN2", "Latin1_General_CI"])
def test_a_name_that_is_no_collation_is_refused_by_its_name(name, target):
    refused = refusal("SELECT CASE WHEN 'a' = 'A' COLLATE %s THEN 1 ELSE 0 END AS v" % name, target)
    assert refused.code == "R30" and refused.message.startswith(name + " is not the name of")


@pytest.mark.parametrize("text", COLLATION_OF_A_SUBQUERY)
def test_an_explicit_collation_of_a_subquery(text):
    out = sql(text, "postgres")
    assert COLLATION_OF_A_SUBQUERY[text] in out, out


CLOB_KEY = "UPPER(NVL2(TO_CHAR(REMARKS), NVL(RTRIM(TO_CHAR(REMARKS)), ' '), NULL))"
CLOB_FORMS = {
    "SELECT MAX(remarks) AS a FROM orders": "MIN(TO_CHAR(REMARKS)) KEEP (",
    "SELECT COUNT(DISTINCT remarks) AS n FROM orders": "COUNT(DISTINCT " + CLOB_KEY + ")",
    "SELECT order_id FROM orders WHERE remarks IN (N'a', N'x')": "WHERE " + CLOB_KEY + " IN ('A', 'X')",
    "SELECT order_id FROM orders WHERE remarks BETWEEN N'p' AND N'r'": "NVL2(TO_CHAR(REMARKS), ",
    "SELECT order_id FROM orders WHERE LEFT(remarks, 5) = 'order'": "TO_CHAR(SUBSTR(REMARKS, 1, 5))",
    "SELECT ROW_NUMBER() OVER (PARTITION BY remarks ORDER BY order_id) AS r FROM orders": "PARTITION BY " + CLOB_KEY,
    "SELECT remarks, COUNT(*) AS n FROM orders GROUP BY ROLLUP (remarks)": "ELSE MIN(TO_CHAR(REMARKS)) END AS REMARKS",
    "SELECT remarks AS v FROM orders UNION SELECT status FROM orders":
        "SELECT TO_CHAR(REMARKS) AS v FROM ORDERS UNION ALL SELECT STATUS FROM ORDERS",
    "SELECT remarks AS v FROM orders EXCEPT SELECT N'x'": "SELECT TO_CHAR(REMARKS) AS v FROM ORDERS )",
    "SELECT remarks AS v FROM orders UNION ALL SELECT note FROM customers":
        "SELECT REMARKS AS \"v\" FROM ORDERS UNION ALL SELECT TO_CLOB(NOTE) AS NOTE FROM CUSTOMERS",
    "SELECT order_id, remarks AS r FROM orders ORDER BY r": "ORDER BY NLSSORT( NVL2(TO_CHAR(REMARKS), ",
}


@pytest.mark.parametrize("text", CLOB_FORMS)
def test_clob_values(text):
    out = sql(text, "oracle")
    assert CLOB_FORMS[text] in out, out


RECURSIVE_CLOBS = {
    "WITH r(n, s) AS (SELECT 1, CAST('x' AS varchar(max)) UNION ALL SELECT n + 1, s FROM r WHERE n < 2) SELECT n FROM "
    "r ORDER BY n": "SELECT 1, TO_CLOB('x') FROM DUAL UNION ALL",
    "WITH r AS (SELECT order_id, remarks FROM orders WHERE order_id = 1 UNION ALL SELECT o.order_id, r.remarks + '/' + "
    "o.status FROM orders o JOIN r ON o.order_id = r.order_id + 1) SELECT order_id FROM r WHERE remarks = 'a'":
        "UPPER(NVL2(TO_CHAR(remarks), NVL(RTRIM(TO_CHAR(remarks)), ' '), NULL)) = 'A'",
}


@pytest.fixture
def output_reads(monkeypatch):
    """The outputs that the search for a CLOB reads, at most 1,000 of them."""
    reads, read = [], tsql_collation._source_output_items

    def counted(binding):
        reads.append(binding)
        assert len(reads) < 1000
        return read(binding)

    monkeypatch.setattr(tsql_collation, "_source_output_items", counted)
    return reads


@pytest.mark.parametrize("text", RECURSIVE_CLOBS)
def test_clob_column_of_a_recursive_cte(text, output_reads):
    out = sql(text, "oracle")
    assert RECURSIVE_CLOBS[text] in out and output_reads, out


def test_each_level_of_a_clob_column_adds_a_limited_number_of_reads(output_reads):
    text = "WITH t0(id, s) AS (SELECT 1, CAST('x' AS varchar(max)) UNION ALL SELECT id + 1, s FROM t0 WHERE id < 9)"
    level = ", t%d AS (SELECT a.id, CASE a.id WHEN 1 THEN a.s ELSE b.s END AS s FROM t%d a JOIN t%d b ON b.id = a.id)"
    counts = []
    for depth in range(1, 7):
        text += level % (depth, depth - 1, depth - 1)
        output_reads.clear()
        sql(text + " SELECT id FROM t%d WHERE s = 'a'" % depth, "oracle", schema=False)
        counts.append(len(output_reads))
    growth = [after - before for before, after in zip(counts, counts[1:])]
    assert max(after - before for before, after in zip(growth, growth[1:])) < 5, counts


STAR_FORMS = {
    "WITH s(k, v) AS (SELECT customer_id % 3, UPPER(city) FROM customers) SELECT DISTINCT * FROM s":
        ("SELECT k, MIN(v) AS v FROM s GROUP BY k, UPPER(RTRIM(v))",),
    "SELECT DISTINCT * FROM (SELECT customer_id % 3, UPPER(city) FROM customers) AS s(k, v)":
        ("SELECT k, MIN(v) AS v FROM", "GROUP BY k, UPPER(RTRIM(v))"),
    "SELECT DISTINCT * FROM (SELECT * FROM (SELECT * FROM (SELECT * FROM (SELECT city FROM customers) a) b) c) d":
        ("SELECT MIN(city) AS city", "GROUP BY UPPER(RTRIM(city))"),
    "SELECT DISTINCT * FROM (customers c JOIN orders o ON o.customer_id = c.customer_id)":
        ("MIN(c.city) AS city", "MIN(o.status) AS status", "UPPER(RTRIM(o.status))"),
    "SELECT 2.5 AS v WHERE 2.5 IN (SELECT * FROM (SELECT 1 AS a UNION ALL SELECT 2.5) AS t)": ("2.5 IN (",),
}
STAR_WRITES = {
    "WITH c AS (SELECT city FROM customers) INSERT INTO w_bag (t_vc40) SELECT DISTINCT * FROM c":
        "GROUP BY UPPER(RTRIM(city))",
    "WITH c AS (SELECT city FROM customers) DELETE FROM customers WHERE city IN (SELECT * FROM c)":
        "IN ( SELECT UPPER(RTRIM(city))",
}


@pytest.mark.parametrize("text", STAR_FORMS)
def test_the_columns_of_a_star(text):
    out = sql(text, "postgres")
    assert all(f in out for f in STAR_FORMS[text]), out


@pytest.mark.parametrize("text", STAR_WRITES)
def test_the_columns_of_a_star_in_a_write(text):
    out = sql(text, "postgres", "dml", "write")
    assert STAR_WRITES[text] in out, out


@pytest.mark.parametrize("target, null", [("oracle", "CAST(NULL AS NUMBER(10))"), ("postgres", "CAST(NULL AS INT)")])
@pytest.mark.parametrize("operator", ["EXCEPT", "INTERSECT"])
def test_a_null_column_of_a_set_operation_has_a_type(operator, target, null):
    out = sql("SELECT 'a' AS v, NULL AS w %s SELECT 'b', 1" % operator, target, schema=False)
    assert null + " AS w" in out, out


INTEGERS = {"CAST(0xFF AS int)": "255", "CAST(0xFFFF AS int)": "65535", "CAST(0xFFFFFFFF AS bigint)": "4294967295",
            "CONVERT(int, 0x80)": "128", "CAST(0xFF AS smallint)": "255", "CAST(0xFFFFFFFF AS int)": "-1",
            "CAST(0x80000000 AS int)": "-2147483648", "CAST(0xFFFF AS smallint)": "-1", "CAST(0xFF AS tinyint)": "255"}
HEX_REFUSALS = ("SELECT 0x0A + 1.5 AS a", "SELECT 0x41 + 0x42 AS a",
                "SELECT CASE WHEN 0x1F = 0x1F00 THEN 1 ELSE 0 END AS a",
                "SELECT CASE WHEN 0x01 IN (0x0100, 0x02) THEN 1 ELSE 0 END AS a",
                "SELECT 0x01 AS b UNION SELECT 0x0100",
                "SELECT COUNT(DISTINCT b) AS n FROM (VALUES (0x01), (0x0100)) AS t(b)",
                "SELECT b FROM (VALUES (0x01), (0x0100)) AS t(b) GROUP BY b",
                "SELECT DISTINCT * FROM (VALUES (0x01), (0x0100)) AS t(b)",
                "SELECT DISTINCT 1 AS a, t.* FROM (SELECT 0x01 AS b UNION ALL SELECT 0x0100) AS t")


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text", INTEGERS)
def test_a_binary_literal_as_an_integer(text, target):
    assert sql("SELECT %s AS a" % text, target, schema=False).startswith("SELECT %s AS " % INTEGERS[text])


@pytest.mark.parametrize("target", BOTH)
def test_a_binary_literal_next_to_an_integer(target):
    out = sql("SELECT 0xFF + 1 AS a, 100 / 0x10 AS b, 5 - (0x01) AS c", target, schema=False)
    assert "255 + 1" in out and "100 / 16" in out and "5 - (" in out, out


def test_a_binary_literal_with_an_odd_digit_count():
    assert "DECODE('0ABC', 'hex')" in sql("SELECT 0xABC AS a", "postgres")
    assert "HEXTORAW('0ABC')" in sql("SELECT 0xABC AS a", "oracle")


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text", HEX_REFUSALS)
def test_binary_refusals(text, target):
    found = refusal(text, target, schema=False)
    assert found.code == "R25" and found.line == 1


@pytest.mark.parametrize("target", BOTH)
def test_binary_values_of_equal_length_compare(target):
    sql("SELECT CASE WHEN 0x1F = 0x2F OR 0x1F00 = 0x1F01 THEN 1 ELSE 0 END AS a", target, schema=False)


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text", [
    "N'\uff21' = N'A'", "N'\u3042' = N'\u30a2'", "N'\u00df' = N'ss'", "N'x\u00b2' = N'x2'", "N'\uff21' IN (N'b', N'a')",
    "N'x\uff21' LIKE N'%A'"])
def test_unicode_constants_that_differ_in_width_or_kana(text, target):
    found = refusal("SELECT CASE WHEN %s THEN 1 ELSE 0 END AS a" % text, target)
    assert found.code == "R25" and found.line == 1


@pytest.mark.parametrize("target", BOTH)
def test_a_unicode_constant_against_a_column(target):
    assert "W25" in codes("SELECT product_id FROM products WHERE name = N'\uff21'", target)
    assert "W25" not in codes("SELECT product_id FROM products WHERE name = N'\u540e\u89c6\u955c'", target)
    assert "W25" not in codes("SELECT product_id FROM products WHERE name = N'\u00c9b\u00e8ne'", target)


LOOSE_ROWS = "(VALUES (N'\uff21'), (N'A'), (N'b')) AS t(v)"


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text", [
    "SELECT COUNT(DISTINCT v) AS n FROM " + LOOSE_ROWS,
    "SELECT COUNT(DISTINCT v) AS n FROM (VALUES (N'Stra\u00dfe'), (N'STRASSE'), (N'x')) AS t(v)",
    "SELECT DISTINCT * FROM " + LOOSE_ROWS,
    "SELECT DISTINCT t.* FROM (SELECT N'\uff21' AS v UNION ALL SELECT N'A') AS t",
    "SELECT DISTINCT v FROM " + LOOSE_ROWS, "SELECT v, COUNT(*) AS n FROM %s GROUP BY v" % LOOSE_ROWS,
    "SELECT N'\uff21' AS v UNION SELECT N'a'", "SELECT v FROM %s WHERE v = N'a'" % LOOSE_ROWS,
    "WITH c AS (SELECT v FROM %s) SELECT COUNT(DISTINCT v) AS n FROM c" % LOOSE_ROWS])
def test_unicode_constants_of_one_column_that_differ_in_width(text, target):
    refused = refusal(text, target)
    assert refused.code == "R25" and "differ only in the width" in refused.message


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text", [
    "SELECT COUNT(DISTINCT v) AS n FROM (VALUES (N'\uff21'), (N'\uff41'), (N'b')) AS t(v)",
    "SELECT COUNT(DISTINCT v COLLATE Latin1_General_BIN2) AS n FROM " + LOOSE_ROWS, "SELECT v FROM " + LOOSE_ROWS,
    "SELECT DISTINCT * FROM (SELECT v COLLATE Latin1_General_BIN2 AS v FROM %s) AS d" % LOOSE_ROWS,
    "SELECT DISTINCT * FROM (VALUES (N'\uff21', N'A')) AS t(v, w)",
    "SELECT N'\uff21' AS v UNION ALL SELECT N'A'"])
def test_unicode_constants_of_one_column_that_the_targets_compare_alike(text, target):
    assert sql(text, target)


def numbers(count):
    return ", ".join(map(str, range(count)))


@pytest.mark.parametrize("count, lists", [(1000, 1), (1001, 2), (2500, 3)])
def test_a_long_in_list_on_oracle(count, lists):
    text = "SELECT customer_id FROM customers WHERE customer_id %s (" + numbers(count) + ")"
    for operator in ("IN", "NOT IN"):
        out = sql(text % operator, "oracle")
        assert out.count("CUSTOMER_ID IN (") == lists
        assert ("NOT ( CUSTOMER_ID IN (" in out) == (operator == "NOT IN" and lists > 1)
        assert sql(text % operator, "postgres").count(" IN (") == 1


def test_a_long_literal_on_oracle():
    for text, category, mode in (
            ("UPDATE orders SET remarks = N'%s' WHERE order_id = 1", "dml", "write"),
            ("INSERT INTO orders (order_id, remarks) VALUES (1, N'%s')", "dml", "write"),
            ("SELECT '%s' AS v", "query", "read")):
        out = sql(text % ("x" * 4001), "oracle", category, mode)
        assert "TO_CLOB(" in out and "|| TO_CLOB('x')" in out and "x" * 4001 not in out
        assert "TO_CLOB" not in sql(text % ("x" * 4000), "oracle", category, mode)
        assert "x" * 4001 in sql(text % ("x" * 4001), "postgres", category, mode)
    assert refusal("SELECT order_id FROM orders WHERE status = '%s'" % ("x" * 4001), "oracle").code == "R25"


WINDOWS = {"charset": "WE8MSWIN1252"}


def test_the_size_of_a_literal_on_oracle_is_that_of_its_character_set():
    accents = "\u00e9" * 2001
    for text in ("SELECT 1 AS v FROM blank_vals WHERE s IN ('%s', 'b')" % accents,
                 "SELECT 1 AS v FROM blank_vals WHERE s IN (SELECT '%s')" % accents):
        assert accents in sql(text, "oracle", **WINDOWS).lower()
        assert "4002 bytes" in refusal(text, "oracle").message
    for order in ("v", "1"):
        out = sql("SELECT CAST(0xE9 AS char(4000)) AS v ORDER BY " + order, "oracle", **WINDOWS)
        assert "TO_CLOB" not in out
    assert "TO_CLOB('\u00e9')" in sql("SELECT '%s' AS v" % ("\u00e9" * 4001), "oracle", **WINDOWS)


@pytest.mark.parametrize("order, sorted_by", [("v", True), ("V DESC", True), ("1", True), ("2", False), ("w", False)])
def test_a_long_literal_that_the_query_sorts_by_is_refused_on_oracle(order, sorted_by):
    text = "SELECT '%s' AS v, id AS w FROM blank_vals ORDER BY %s" % ("x" * 4001, order)
    if sorted_by:
        assert "4001 bytes" in refusal(text, "oracle").message
    else:
        assert "TO_CLOB" in sql(text, "oracle")


NAIRA = "\u20a65"
NAIRA_FORMS = ("SELECT CASE WHEN CAST(5 AS money) = '%s' THEN 1 ELSE 0 END AS v",
               "DECLARE @m money = '%s'; SELECT @m AS v", "DECLARE @m smallmoney = '%s'; SELECT @m AS v",
               "SELECT ISNULL(CAST(NULL AS money), '%s') AS v",
               "SELECT CASE WHEN CAST(5 AS money) IN ('%s', 6) THEN 1 ELSE 0 END AS v",
               "DECLARE @t varchar(5) = '%s', @m money; SET @m = @t; SELECT @m AS v")


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("form", NAIRA_FORMS)
def test_a_currency_sign_outside_the_code_page_is_no_number(form, target):
    assert "outside code page 1252 (U+20A6)" in refusal(form % NAIRA, target, schema=False).message
    assert "5.0000" in sql((form % NAIRA).replace("'\u20a6", "N'\u20a6").replace("varchar", "nvarchar"), target,
                           schema=False)
    assert "5.0000" in sql(form % "\u20ac5", target, schema=False)


@pytest.mark.parametrize("target", BOTH)
def test_a_sign_outside_the_code_page_joined_to_a_unicode_text(target):
    assert "U+20A6" in refusal("DECLARE @m money = '\u20a6' + N'5'; SELECT @m AS v", target, schema=False).message
    assert "5.0000" in sql("DECLARE @m money = N'\u20a6' + '5'; SELECT @m AS v", target, schema=False)


@pytest.mark.parametrize("target", BOTH)
def test_the_default_of_an_nvarchar_reads_a_varchar_literal_in_its_code_page(target):
    text = "SELECT ISNULL(CAST(NULL AS nvarchar(2)), %s) AS v"
    assert "outside code page 1252" in refusal(text % "'\u540e\u89c6\u955c'", target, schema=False).message
    assert "'\u540e\u89c6')" in sql(text % "N'\u540e\u89c6\u955c'", target, schema=False)
    assert "'ab')" in sql(text % "'ab\u540e'", target, schema=False)


EMOJI = "\U0001f600"
CODE_UNITS = {
    "CAST(0x3DD800DE4100 AS nvarchar(2))": EMOJI, "CAST(0x3DD800DE4100 AS nvarchar(3))": EMOJI + "A",
    "CAST(0x3DD800DE AS nchar(3))": EMOJI + " ", "CAST(N'%sA' AS nvarchar(2))" % EMOJI: EMOJI,
    "CONVERT(nvarchar(2), N'%sA')" % EMOJI: EMOJI, "CAST(N'%s' AS nchar(3))" % EMOJI: EMOJI + " ",
    "CAST(N'%s' AS nvarchar)" % (EMOJI * 16): EMOJI * 15,
    "ISNULL(CAST(NULL AS nvarchar(2)), N'%sA')" % EMOJI: EMOJI, "ISNULL(N'%s', N'bcd')" % EMOJI: "bc",
    "ISNULL(COALESCE(N'%s', N'a'), N'bcd')" % EMOJI: "bc",
}
HALVES = ("CAST(0x3DD800DE AS nvarchar(1))", "CAST(N'%s' AS nvarchar(1))" % EMOJI, "CAST(N'a%s' AS nchar(2))" % EMOJI,
          "ISNULL(CAST(NULL AS nvarchar(1)), N'%s')" % EMOJI)


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("value", CODE_UNITS)
def test_a_unicode_length_counts_utf_16_code_units(value, target):
    out = translate("SELECT %s AS v" % value, target).sql
    assert "'%s'" % CODE_UNITS[value] in out, out


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("value", HALVES)
def test_a_unicode_length_that_cuts_a_surrogate_pair_is_refused(value, target):
    found = refusal("SELECT %s AS v" % value, target, schema=False)
    assert found.code == "R25" and "one half of a surrogate pair" in found.message


def test_the_rows_of_a_long_literal_have_one_type():
    text = "INSERT INTO orders (order_id, remarks) VALUES (1, 'a'), (2, '%s')" % ("x" * 4001)
    out = sql(text, "oracle", "dml", "write")
    assert "TO_CLOB" in out.split("UNION ALL")[0]


def test_a_date_and_a_timestamp_compare_as_timestamps():
    text = ("SELECT CASE WHEN CAST('2024-01-01 00:00:00.250' AS datetime2(3)) IS DISTINCT FROM CAST('2024-01-01' AS "
            "date) THEN 1 ELSE 0 END AS v")
    assert "CAST(DATE '2024-01-01' AS TIMESTAMP)" in sql(text, "oracle")


@pytest.mark.parametrize("target", BOTH)
def test_replace_of_nothing_by_null(target):
    assert "CAST(NULL AS " in sql("SELECT REPLACE('abc', '', NULL) AS a", target)
    assert "SELECT 'abc' AS" in sql("SELECT REPLACE('abc', '', 'x') AS a", target)


@pytest.mark.parametrize("target", BOTH)
def test_a_chain_of_1000_branches(target):
    text = " UNION ".join("SELECT 'a%d' AS v" % i for i in range(1000))
    assert sql(text, target, schema=False).count("UNION ALL") == 999


@pytest.mark.parametrize("target", BOTH)
def test_a_deep_chain_of_stars(target):
    text = "SELECT city FROM customers"
    for level in range(60):
        text = "SELECT * FROM (%s) AS t%d" % (text, level)
    out = sql(text.replace("SELECT *", "SELECT DISTINCT *", 1), target)
    assert "GROUP BY UPPER(" in out
