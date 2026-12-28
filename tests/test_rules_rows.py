"""Windows and percentiles, PIVOT and UNPIVOT, row counts, set operations, CTEs, derived tables and catalogue views."""

import json
import math
import re
from pathlib import Path

import pytest
import sqlglot
from sqlglot.tokens import TokenType

from tsql_translator import Refused, translate

FIXTURE = json.loads((Path(__file__).resolve().parent / "tsql_corpus" / "schema_fixture.json").read_text(
    encoding="utf-8"))["catalogues"]
BOTH = ("oracle", "postgres")


def result(text, target, schema="query", mode="read"):
    """``schema``: the catalogue of the fixture, or None."""
    return translate(text, target, schema=FIXTURE[schema][target] if schema else None, mode=mode)


def sql(text, target, schema="query", mode="read"):
    """The translation on one line."""
    return " ".join(result(text, target, schema, mode).sql.split())


def refusal(text, target, schema="query", mode="read"):
    with pytest.raises(Refused) as info:
        result(text, target, schema, mode)
    return info.value


def cases(table):
    """(text, target, wanted) of a table {text: {target or "both": wanted}}."""
    return [(text, target, wanted) for text, row in table.items() for key, wanted in row.items()
            for target in (BOTH if key == "both" else (key,))]


def check(text, target, wanted, schema="query", mode="read"):
    """``wanted``: a text that the translation holds, a tuple of such texts, or [refusal code, column, part of the
    message]."""
    if isinstance(wanted, list):
        refused = refusal(text, target, schema, mode)
        assert (refused.code, refused.line, refused.column) == (wanted[0], 1, wanted[1])
        assert wanted[2] in refused.message
        return
    out = sql(text, target, schema, mode)
    for part in (wanted,) if isinstance(wanted, str) else wanted:
        assert part in out, out


NAMES = ("it's", "x]y", "a--b", "a/*b*/c", "upper('x')", "1+1", "user", "group", "order", "Cust Id", "a-b", "; DROP x")
NAME_FORMS = {
    "pivot group": "SELECT * FROM (SELECT 7 AS %s, 1 AS k, 5 AS v) AS s PIVOT (MAX(v) FOR k IN ([1])) AS p",
    "pivot text group": "SELECT * FROM (SELECT 'x' AS %s, 1 AS k, 5 AS v) AS s PIVOT (MAX(v) FOR k IN ([1])) AS p",
    "pivot value": "SELECT * FROM (SELECT 7 AS g, 'a' AS k, 5 AS v) AS s PIVOT (MAX(v) FOR k IN (%s)) AS p",
    "pivot for": "SELECT * FROM (SELECT 7 AS g, 1 AS %s, 5 AS v) AS s PIVOT (MAX(v) FOR %s IN ([1])) AS p",
    "unpivot group": "SELECT * FROM (SELECT 7 AS %s, 1 AS c, 2 AS d) s UNPIVOT (val FOR attr IN (c, d)) u",
    "unpivot column": "SELECT attr, val FROM (SELECT 1 AS %s, 2 AS d) s UNPIVOT (val FOR attr IN (%s, d)) u",
    "unpivot value": "SELECT %s FROM (SELECT 1 AS c, 2 AS d) s UNPIVOT (%s FOR attr IN (c, d)) u",
    "union branch": "SELECT TOP 1 1 AS %s UNION ALL SELECT TOP 1 2 ORDER BY 1",
    "second branch": "SELECT 1 AS n UNION ALL SELECT TOP 1 v AS %s FROM (VALUES (2)) AS t(v) ORDER BY 1",
    "recursive cte": "WITH r AS (SELECT 1 AS %s UNION ALL SELECT %s + 1 FROM r WHERE %s < 3) SELECT %s FROM r",
    "two anchors": "WITH r AS (SELECT 1 AS %s UNION ALL SELECT 5 UNION ALL SELECT %s + 1 FROM r WHERE %s < 3) "
                   "SELECT %s FROM r",
    "row limit": "SELECT TOP 1 a.v AS %s, b.v AS %s FROM (VALUES (1)) AS a(v) JOIN (VALUES (1)) AS b(v) ON b.v = a.v",
}


def name_tokens(form, name, target):
    out = sql(NAME_FORMS[form].replace("%s", "[%s]" % name.replace("]", "]]")), target)
    assert len(sqlglot.parse(out, read=target)) == 1, out
    whole = {(TokenType.IDENTIFIER, name), (TokenType.STRING, name), (TokenType.STRING, name.upper())}
    return ["%s" if (token.token_type, token.text) in whole else token.text
            for token in sqlglot.tokenize(out, read=target)]


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("form", NAME_FORMS)
def test_a_name_of_the_user_stays_one_quoted_name(form, name, target):
    plain = name_tokens(form, "a name", target)
    assert plain.count("%s") >= NAME_FORMS[form].count("%s") and "name" not in plain, plain
    assert name_tokens(form, name, target) == plain


CATALOGUE_NAMES = {
    "SELECT * FROM (SELECT WidgetId, [Unit Price] FROM dbo.Widgets) s PIVOT (MAX([Unit Price]) FOR WidgetId IN "
    "([1], [3])) p": {
        "postgres": 'MAX(CASE WHEN "WidgetId" = 1 THEN "Unit Price" END) AS "1"',
        "oracle": 'PIVOT(MAX("UNIT PRICE") FOR WIDGETID IN (1 AS "1", 3 AS "3"))'},
    "SELECT * FROM (SELECT id, [level] FROM dbo.kw) s PIVOT (COUNT(id) FOR [level] IN ([1], [2])) p": {
        "postgres": 'COUNT(CASE WHEN level = 1 THEN id END) AS "1"',
        "oracle": 'PIVOT(COUNT(ID) FOR "LEVEL" IN (1 AS "1", 2 AS "2"))'},
    "SELECT TOP 1 WidgetId + 1 AS [Unit Price] FROM dbo.Widgets UNION ALL SELECT 2": {
        "oracle": 'SELECT c1_ AS "Unit Price" FROM ( SELECT'},
    "SELECT TOP 1 a.[Unit Price] FROM dbo.Widgets a JOIN dbo.Widgets b ON b.WidgetId = a.WidgetId UNION ALL SELECT 2": {
        "oracle": 'SELECT "UNIT PRICE" FROM ( SELECT a."UNIT PRICE" FROM'},
    "SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY [Unit Price]) OVER () AS m FROM dbo.Widgets": {
        "postgres": 'ARRAY_AGG("Unit Price") OVER () AS arr__ FROM public."Widgets" ) AS "Widgets"',
        "oracle": 'NTH_VALUE( TO_BINARY_DOUBLE("UNIT PRICE")'},
}


@pytest.mark.parametrize("text, target, wanted", cases(CATALOGUE_NAMES))
def test_made_references_have_the_names_of_the_catalogue(text, target, wanted):
    check(text, target, wanted, "select")


NESTED = "SELECT COUNT(*) AS n FROM orders o JOIN %s JOIN order_lines l ON %s ON %s"
NESTED_SOURCES = {
    "sys.tables t": ("l.order_id = t.object_id", "t.object_id = o.order_id"),
    "INFORMATION_SCHEMA.COLUMNS t": ("l.line_no = t.ORDINAL_POSITION", "t.ORDINAL_POSITION = o.order_id"),
    "(VALUES (1), (2)) AS t(k)": ("l.order_id = t.k", "t.k = o.order_id"),
    "(SELECT * FROM (SELECT 1 AS g, 1 AS k, 5 AS v) s PIVOT (MAX(v) FOR k IN ([1])) p) t": (
        "l.order_id = t.g", "t.g = o.order_id"),
    "(SELECT * FROM num_vals) AS t(a, b, c)": ("l.order_id = t.a", "t.a = o.order_id"),
}


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("source", NESTED_SOURCES)
def test_a_rewritten_source_keeps_its_nested_join(source, target):
    out = sql(NESTED % ((source,) + NESTED_SOURCES[source]), target)
    assert out.lower().endswith(("order_lines %sl on %s on %s" % (
        ("as " if target == "postgres" else "",) + NESTED_SOURCES[source])).lower()), out


WINDOWS = {
    "SELECT order_id, LAST_VALUE(discount_pct) IGNORE NULLS OVER w AS v FROM orders WINDOW w AS (ORDER BY order_id)": {
        "postgres": "order_id DESC NULLS LAST RANGE BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING ), NULL ) )[1]",
        "oracle": "LAST_VALUE(DISCOUNT_PCT) IGNORE NULLS OVER (ORDER BY ORDER_ID NULLS FIRST)"},
    "SELECT order_id, LAST_VALUE(discount_pct) IGNORE NULLS OVER (w ROWS UNBOUNDED PRECEDING) AS v FROM orders "
    "WINDOW w AS (ORDER BY order_id)": {
        "postgres": "ORDER BY order_id DESC NULLS LAST ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING ), NULL ) )[1]",
        "oracle": "(ORDER BY ORDER_ID NULLS FIRST ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)"},
    "SELECT SUM(total_amount) OVER (w PARTITION BY customer_id) AS s FROM orders WINDOW w AS (ORDER BY order_id)": {
        "postgres": "SUM(total_amount) OVER (PARTITION BY customer_id ORDER BY order_id NULLS FIRST)",
        "oracle": "SUM(TOTAL_AMOUNT) OVER (PARTITION BY CUSTOMER_ID ORDER BY ORDER_ID NULLS FIRST)"},
    "SELECT SUM(total_amount) OVER w AS s FROM orders WINDOW w AS (w2), w2 AS (PARTITION BY customer_id)": {
        "postgres": "SUM(total_amount) OVER (PARTITION BY customer_id)",
        "oracle": "SUM(TOTAL_AMOUNT) OVER (PARTITION BY CUSTOMER_ID)"},
    "SELECT COUNT(*) OVER w AS n, SUM(credit_limit) OVER w AS s FROM customers WINDOW w AS (PARTITION BY city)": {
        "postgres": ("COUNT(*) OVER w AS n", "SUM(credit_limit) OVER w",
                     "FROM customers WINDOW w AS (PARTITION BY UPPER(RTRIM(city)))"),
        "oracle": "SUM(CREDIT_LIMIT) OVER (PARTITION BY UPPER(NVL2(CITY, NVL(RTRIM(CITY), ' '), NULL)))"},
    "SELECT SUM(total_amount) OVER w1 AS s FROM orders WINDOW w1 AS (w2), w2 AS (w1)": {
        "both": ["R25", 58, "the window name w2"]},
    "SELECT SUM(total_amount) OVER (w ORDER BY order_id DESC) AS s FROM orders WINDOW w AS (ORDER BY order_id)": {
        "both": ["R25", 8, "ORDER BY in a window and also in the named window w"]},
}
BACK = {
    "oracle": "LAST_VALUE(DISCOUNT_PCT) IGNORE NULLS OVER (ORDER BY ORDER_ID NULLS FIRST ROWS BETWEEN UNBOUNDED "
              "PRECEDING AND CURRENT ROW) AS",
    "postgres": "( ARRAY_REMOVE( ARRAY_AGG(discount_pct) OVER ( ORDER BY order_id DESC NULLS LAST ROWS BETWEEN CURRENT "
                "ROW AND UNBOUNDED FOLLOWING ), NULL ) )[1] AS v"}
FORWARD = {
    "oracle": "FIRST_VALUE(DISCOUNT_PCT) IGNORE NULLS OVER (ORDER BY ORDER_ID NULLS FIRST ROWS BETWEEN CURRENT ROW AND "
              "UNBOUNDED FOLLOWING) AS",
    "postgres": "( ARRAY_REMOVE( ARRAY_AGG(discount_pct) OVER (ORDER BY order_id NULLS FIRST ROWS BETWEEN CURRENT ROW "
                "AND UNBOUNDED FOLLOWING), NULL ) )[1] AS v"}
OFFSETS = {
    "SELECT order_id, discount_pct, LAG(discount_pct, 0) IGNORE NULLS OVER (ORDER BY order_id) AS v FROM orders": BACK,
    "SELECT order_id, LAG(discount_pct, 0.5) IGNORE NULLS OVER (ORDER BY order_id) AS v FROM orders": BACK,
    "DECLARE @k int = 0; SELECT order_id, LEAD(discount_pct, @k) IGNORE NULLS OVER (ORDER BY order_id) AS v FROM "
    "orders": FORWARD,
    "SELECT order_id, discount_pct, LAG(discount_pct, 0, -1) IGNORE NULLS OVER (ORDER BY order_id) AS v FROM orders": {
        "both": ["R25", 32, "LAG .. IGNORE NULLS with the offset 0 and a default"]},
    "SELECT order_id, LAG(discount_pct, order_id - 1001) IGNORE NULLS OVER (ORDER BY order_id) AS v FROM orders": {
        "both": ["R25", 18, "LAG .. IGNORE NULLS with an offset that is no constant"]},
    "SELECT LEAD(discount_pct, 2) IGNORE NULLS OVER (ORDER BY order_id) AS p FROM orders": {
        "both": ["R25", 8, "LEAD .. IGNORE NULLS with the offset 2"]},
    "SELECT LAG(discount_pct, 0) OVER (ORDER BY order_id) AS z, LAG(discount_pct, 1.5) IGNORE NULLS OVER (ORDER BY "
    "order_id) AS p FROM orders": {
        "postgres": ("LAG(discount_pct, 0) OVER (ORDER BY order_id NULLS FIRST) AS z", "ROWS BETWEEN 1 FOLLOWING AND "
                     "UNBOUNDED FOLLOWING ), NULL ) )[1] AS p"),
        "oracle": "LAG(DISCOUNT_PCT, 1) IGNORE NULLS OVER (ORDER BY ORDER_ID NULLS FIRST) AS"},
}


@pytest.mark.parametrize("text, target, wanted", cases(WINDOWS))
def test_named_window(text, target, wanted):
    check(text, target, wanted)


@pytest.mark.parametrize("text, target, wanted", cases(OFFSETS))
def test_offset_of_ignore_nulls(text, target, wanted):
    check(text, target, wanted)


MEDIAN = "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY o.total_amount) OVER () AS m"
PERCENTILES = {
    "SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY credit_limit) OVER (PARTITION BY city) AS q FROM customers": {
        "postgres": "OVER (PARTITION BY UPPER(RTRIM(city))) AS arr__ FROM customers ) AS customers",
        "oracle": "COUNT(CREDIT_LIMIT) OVER (PARTITION BY UPPER(NVL2(CITY, NVL(RTRIM(CITY), ' '), NULL))) AS n__"},
    "SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY dbo.orders.total_amount) OVER () AS m FROM dbo.orders": {
        "postgres": "ARRAY_AGG(orders.total_amount) OVER ()", "oracle": "TO_BINARY_DOUBLE(ORDERS.TOTAL_AMOUNT)"},
    "SELECT (SELECT c.code FROM customers c WHERE c.customer_id = o.customer_id) AS code, " + MEDIAN +
    " FROM orders o": {
        "postgres": ("WHERE c.customer_id = o.customer_id", "FROM orders AS o ) AS o"),
        "oracle": ("WHERE c.CUSTOMER_ID = o.CUSTOMER_ID", "FROM ORDERS o ) o")},
    "SELECT " + MEDIAN + ", LAG(order_id) OVER (ORDER BY order_id) AS p, SUM(o.total_amount) OVER () AS s FROM "
    "orders o": {
        "postgres": ("LAG(order_id) OVER (ORDER BY order_id NULLS FIRST) AS p", "SUM(o.total_amount) OVER ()"),
        "oracle": ("LAG(ORDER_ID) OVER (ORDER BY ORDER_ID NULLS FIRST)", "SUM(o.TOTAL_AMOUNT) OVER ()")},
    "SELECT " + MEDIAN + ", SUM(o.total_amount) AS s FROM orders o": {"both": ["R25", 79, "an aggregate"]},
    "SELECT PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY city) OVER () AS m FROM customers WHERE customer_id <> 2": {
        "postgres": "SELECT ( SELECT ( ARRAY_AGG(u.v ORDER BY LOWER(RTRIM(u.v)) COLLATE \"und-x-icu\", u.v COLLATE "
                    "\"C\") FILTER(WHERE NOT u.v IS NULL) )[CAST(GREATEST(CEIL(CAST(0.5 AS DOUBLE PRECISION) * "
                    "COUNT(u.v)), 1) AS INT)] FROM UNNEST(customers.arr__) AS u(v) ) AS m FROM ( SELECT *, "
                    "ARRAY_AGG(city) OVER () AS arr__",
        "oracle": "SELECT NTH_VALUE(CITY, GREATEST(CEIL(0.5D * CUSTOMERS.n__), 1)) OVER ( ORDER BY NLSSORT(NVL2(CITY, "
                  "NVL(RTRIM(CITY), ' '), NULL), 'NLS_SORT=UCA0700_DUCET_CI_VN') ASC, CITY ROWS BETWEEN UNBOUNDED "
                  "PRECEDING AND UNBOUNDED FOLLOWING ) AS \"m\" FROM ( SELECT CUSTOMERS.*, COUNT(CITY) OVER () AS n__"},
    "SELECT PERCENTILE_DISC(7E-2) WITHIN GROUP (ORDER BY n DESC) OVER () AS v FROM (VALUES ('cherry'), (NULL)) AS "
    "t(n)": {
        "postgres": ("COLLATE \"und-x-icu\" DESC, u.v COLLATE \"C\") FILTER",
                     "CEIL(CAST(0.07 AS DOUBLE PRECISION) * COUNT(u.v))"),
        "oracle": ("CEIL(0.07D * t.n__)", "DESC NULLS LAST, n ROWS")},
    "SELECT PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY city COLLATE Latin1_General_BIN2) OVER () AS m FROM "
    "customers": {"both": ["R25", 8, "PERCENTILE_DISC over a text (with this collation) value"]},
    "SELECT PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY k) OVER () AS m FROM (SELECT x COLLATE Latin1_General_BIN2 AS "
    "k FROM (VALUES ('Z'), ('a')) t(x)) d": {
        "both": ["R25", 8, "PERCENTILE_DISC over a text (with this collation) value"]},
    "WITH d AS (SELECT city COLLATE Latin1_General_CS_AS AS k FROM customers) SELECT PERCENTILE_DISC(0.5) WITHIN GROUP "
    "(ORDER BY k) OVER () AS m FROM d": {
        "both": ["R25", 81, "PERCENTILE_DISC over a text (with this collation) value"]},
    "SELECT PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY k) OVER () AS m FROM (SELECT x COLLATE Latin1_General_CI_AS AS "
    "k FROM (VALUES ('Z'), ('a')) t(x)) d": {
        "postgres": "ARRAY_AGG(u.v ORDER BY LOWER(RTRIM(u.v)) COLLATE \"und-x-icu\"",
        "oracle": "ORDER BY NLSSORT(NVL2(k, NVL(RTRIM(k), ' '), NULL), 'NLS_SORT=UCA0700_DUCET_CI_VN') ASC"},
    "SELECT PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY customer_guid) OVER () AS m FROM customers": {
        "both": ["R25", 8, "PERCENTILE_DISC over a uniqueidentifier value"]},
    "SELECT PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY due_date) OVER () AS m FROM orders": {
        "postgres": "PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY u.v) FROM UNNEST(orders.arr__) AS u(v)",
        "oracle": "PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY DUE_DATE NULLS FIRST) OVER ()"},
    "SELECT *, PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY x) OVER () AS p FROM (VALUES (10, 1)) AS t(x, [MiXeD])": {
        "postgres": ('SELECT t.x, t."MiXeD", ( SELECT', 'SELECT t.x, t."MiXeD", ARRAY_AGG(x) OVER ()')},
    "SELECT [MiXeD], PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY x) OVER () AS p FROM (VALUES (10, 1)) AS t(x, "
    "[MiXeD])": {"postgres": ('SELECT "MiXeD", ( SELECT', 'SELECT t.x, t."MiXeD", ARRAY_AGG(x) OVER ()')},
    "SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY arr__) OVER () AS p, PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER "
    "BY [N__]) OVER () AS q FROM (VALUES (1, 2, 3)) AS t(arr__, [N__], arr__2)": {
        "postgres": ("ARRAY_AGG(arr__) OVER () AS arr___, ARRAY_AGG(\"N__\") OVER () AS arr__2_ FROM",
                     "FROM UNNEST(t.arr___) AS u(v)", "FROM UNNEST(t.arr__2_) AS u(v)"),
        "oracle": ("COUNT(arr__) OVER () AS n___, COUNT(N__) OVER () AS n__2 FROM",
                   "TO_BINARY_DOUBLE(0.5) * ( t.n___ - 1 )")},
    "SELECT PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY v) OVER () / 2 AS h FROM (VALUES (1), (5)) AS t(v)": {
        "oracle": "TRUNC(PERCENTILE_DISC(0.5)"},
}


@pytest.mark.parametrize("text, target, wanted", cases(PERCENTILES))
def test_percentile(text, target, wanted):
    check(text, target, wanted)


POSITIONS = [("8.333333333333334E-1", 6, 5), ("5e0 / 6", 6, 5), ("1e0 / 3", 3, 1), ("0.55", 100, 56), ("0.07", 200, 15),
             ("0.28", 100, 29), ("0.1", 10, 1), ("0.9", 10, 9), ("3e-1", 1000, 300)]


@pytest.mark.parametrize("fraction, rows, position", POSITIONS)
@pytest.mark.parametrize("value, target, form", [
    ("s", "postgres", r"CEIL\(CAST\((\S+) AS DOUBLE PRECISION\) \* COUNT\(u\.v\)\)"),
    ("s", "oracle", r"CEIL\((\S+)D \* t\.n__\)"), ("n", "oracle", r"CEIL\((\S+)D \* t\.n__\)")])
def test_the_position_of_a_percentile_is_a_float_product(value, target, form, fraction, rows, position):
    out = sql("SELECT PERCENTILE_DISC(%s) WITHIN GROUP (ORDER BY %s) OVER () AS p FROM (VALUES ('a', 1), ('b', 2)) "
              "t(s, n)" % (fraction, value), target)
    assert math.ceil(float(re.search(form, out).group(1)) * rows) == position


def test_the_percentile_of_a_number_that_stays_the_oracle_function():
    call = "PERCENTILE_DISC(%s) WITHIN GROUP (ORDER BY c.credit_limit) OVER () AS p"
    for item, source in ((call % "0.5", "customers c"), (call % "0.625", "customers c"),
                         ("*, " + call % "0.9", "customers c"),
                         (call % "0.9", "customers c JOIN orders o ON o.customer_id = c.customer_id")):
        check("SELECT %s FROM %s" % (item, source), "oracle", "PERCENTILE_DISC(0.")


@pytest.mark.parametrize("outer", ["PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY s)",
                                   "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY m)"])
def test_a_percentile_over_a_query_with_a_percentile(outer):
    text = "SELECT m, " + outer + (" OVER () AS p FROM (SELECT s, PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY i) OVER "
                                   "() AS m FROM (VALUES ('a', 1), ('b', 2)) t(s, i)) d")
    out = sql(text, "postgres")
    assert "PERCENTILE_CONT" not in out and "ARRAY_AGG(i) OVER () AS arr__ FROM (VALUES" in out
    out = sql(text, "oracle")
    assert "PERCENTILE_CONT" not in out and "COUNT(i) OVER () AS n__ FROM (" in out


GROUP_ALL = {
    "SELECT customer_id, COUNT(*) AS n FROM orders GROUP BY ALL customer_id": {
        "postgres": "GROUP BY customer_id", "oracle": "GROUP BY CUSTOMER_ID"},
    "SELECT customer_id FROM orders GROUP BY ALL": {"both": ["R49", 8, "without a grouping expression"]},
    "SELECT customer_id, COUNT(*) AS n FROM orders WHERE order_id > 5 GROUP BY ALL customer_id": {
        "both": ["R25", 79, "GROUP BY ALL with a WHERE clause"]},
}


@pytest.mark.parametrize("text, target, wanted", cases(GROUP_ALL))
def test_group_by_all(text, target, wanted):
    check(text, target, wanted)
    if not isinstance(wanted, list):
        assert " ALL " not in sql(text, target)


CLAUSE_CHAINS = {
    "SELECT q, a FROM (SELECT 1 AS q1, 2 AS q2, 3 AS a1, 4 AS a2) AS s UNPIVOT (q FOR qn IN (q1, q2)) AS u1 UNPIVOT (a "
    "FOR an IN (a1, a2)) AS u2 ORDER BY q, a": {
        "oracle": "FROM ( SELECT a1, a2, q, qn FROM ( SELECT 1 AS q1, 2 AS q2, 3 AS a1, 4 AS a2 FROM DUAL ) s UNPIVOT("
                  "q FOR qn IN (q1 AS 'q1', q2 AS 'q2')) u1 ) u1 UNPIVOT(a FOR an IN (a1 AS 'a1', a2 AS 'a2')) u2",
        "postgres": ("SELECT u1.q, u1.qn, u__.a, u__.an FROM (", "VALUES ('q1', s.q1), ('q2', s.q2) ) AS u__(qn, q)",
                     "VALUES ('a1', u1.a1), ('a2', u1.a2) ) AS u__(an, a)")},
    "SELECT * FROM (SELECT 1 AS g, 'a' AS k1, 'b' AS k2, 1 AS v1, 2 AS v2) AS s PIVOT (MAX(v1) FOR k1 IN ([a])) AS "
    "p1 PIVOT (MAX(v2) FOR k2 IN ([b])) AS p2": {
        "both": ("SELECT g, \"a\", MAX(CASE WHEN UPPER(", "= 'B' THEN v2 END) AS \"b\" FROM (",
                 "SELECT g, MIN(k2) AS k2, v2, MAX(CASE WHEN UPPER(")},
    "SELECT * FROM (SELECT 1 AS g, 1 AS k, 2 AS j, 3 AS q, 4 AS w) s PIVOT (SUM(q) FOR k IN ([1], [2])) p UNPIVOT (v "
    "FOR n IN ([1], [2])) u": {
        "oracle": ("SELECT g, j, w, v, n FROM (", "UNPIVOT(v FOR n IN (\"1\" AS '1', \"2\" AS '2')) u"),
        "postgres": "SELECT p.g, p.j, p.w, u__.v, u__.n FROM ("},
    "SELECT * FROM (SELECT 1 AS g, 1 AS k, 2 AS j, 3 AS q, 4 AS w) s UNPIVOT (v FOR n IN (q, w)) u PIVOT (MAX(v) FOR n "
    "IN ([q], [w])) p": {"both": ("SELECT g, k, j, MAX(CASE WHEN UPPER(", "= 'Q' THEN v END) AS \"q\"")},
    "SELECT y FROM (SELECT 1 AS a, 2 AS b) s UNPIVOT (x FOR k IN (a)) u__ UNPIVOT (y FOR j IN (b)) w": {
        "oracle": "UNPIVOT(x FOR k IN (a AS 'a')) u__ ) u__ UNPIVOT(y FOR j IN (b AS 'b')) w",
        "postgres": ("SELECT u__.x, u__.k, u___.y, u___.j FROM (", "SELECT s.b, u__.x, u__.k FROM (",
                     ") AS u__ CROSS JOIN LATERAL ( VALUES ('b', u__.b) ) AS u___(j, y) WHERE NOT u___.y IS NULL")},
    "SELECT * FROM a PIVOT (SUM(q) FOR k IN ([1])) p PIVOT (MAX(w) FOR j IN ([2])) p2": {
        "both": ["R28", 24, "explicit column list"]},
}


@pytest.mark.parametrize("text, target, wanted", cases(CLAUSE_CHAINS))
def test_the_pivot_clauses_of_one_source_run_from_left_to_right(text, target, wanted):
    check(text, target, wanted)


BINARY_CELL = {"postgres": "MAX(CASE WHEN RTRIM(k) = 'A' THEN v END)",
               "oracle": "MAX(CASE WHEN NVL2(k, NVL(RTRIM(k), ' '), NULL) = 'A' THEN v END)"}
PIVOTS = {
    "WITH s AS (SELECT customer_id, status, total_amount FROM orders) SELECT * FROM s PIVOT (SUM(total_amount) FOR "
    "status IN ([Paid])) p": {
        "postgres": ("SUM(CASE WHEN UPPER(RTRIM(status)) = 'PAID' THEN total_amount END)", 'END AS "Paid" FROM s'),
        "oracle": 'END AS "Paid" FROM s'},
    "SELECT * FROM (SELECT 1 AS g, 'a' AS k, 5 AS v UNION ALL SELECT 1, 'B', 7) AS s PIVOT (MAX(v) FOR k IN "
    "([b])) AS p": {
        "postgres": "SELECT g, MAX(CASE WHEN UPPER(RTRIM(k)) = 'B' THEN v END) AS \"b\"",
        "oracle": "SELECT g, MAX(CASE WHEN UPPER(NVL2(k, NVL(RTRIM(k), ' '), NULL)) = 'B' THEN v END) AS \"b\""},
    "SELECT * FROM (SELECT * FROM num_vals) s PIVOT (MAX(amt) FOR id IN ([1])) p": {
        "postgres": 'SELECT qty, MAX(CASE WHEN id = 1 THEN amt END) AS "1"'},
    "SELECT * FROM (SELECT customer_id, status, total_amount FROM orders) AS s(c, st, amt) PIVOT (SUM(amt) FOR st IN "
    "([Paid])) p": {
        "postgres": ("SELECT c, CASE WHEN", "SUM(CASE WHEN UPPER(RTRIM(st)) = 'PAID' THEN amt END)"),
        "oracle": ("SELECT c, CASE WHEN", "SUM(CASE WHEN")},
    "WITH s AS (SELECT is_active, product_id FROM products) SELECT * FROM s PIVOT (COUNT(product_id) FOR is_active IN "
    "([0], [1])) p": {
        "postgres": 'COUNT(CASE WHEN is_active = FALSE THEN product_id END) AS "0"',
        "oracle": 'IN (0 AS "0", 1 AS "1"))'},
    "SELECT * FROM orders PIVOT (COUNT(*) FOR status IN ([Paid])) p": {
        "both": ["R25", 29, "COUNT(*) as the aggregate of PIVOT"]},
    "SELECT [A] FROM (SELECT t.*, 'a' COLLATE Latin1_General_BIN2 AS k FROM (SELECT 1 AS g, 5 AS v) AS t) AS s PIVOT "
    "(MAX(v) FOR k IN ([A])) AS p": BINARY_CELL,
    "SELECT [A] FROM (SELECT 5 AS v, 'a' COLLATE Latin1_General_BIN2 AS k) AS s PIVOT (MAX(v) FOR k IN ([A])) AS p":
        BINARY_CELL,
    "SELECT [A] FROM (SELECT 5 AS v, 'a' COLLATE Latin1_General_CS_AS AS k) AS s PIVOT (MAX(v) FOR k IN ([A])) AS p":
        BINARY_CELL,
    "SELECT [A] FROM (SELECT x.v, x.k FROM (SELECT 5 AS v, 'a' COLLATE Latin1_General_BIN2 AS k) AS x) AS s PIVOT "
    "(MAX(v) FOR k IN ([A])) AS p": BINARY_CELL,
    "WITH c AS (SELECT 5 AS v, 'a' COLLATE Latin1_General_BIN2 AS k) SELECT [A] FROM (SELECT * FROM c) AS s PIVOT "
    "(MAX(v) FOR k IN ([A])) AS p": BINARY_CELL,
    "WITH c AS (SELECT 5 AS v, 'a' COLLATE Latin1_General_BIN2 AS k) SELECT [A] FROM (SELECT v, k FROM c) AS s PIVOT "
    "(MAX(v) FOR k IN ([A])) AS p": BINARY_CELL,
    "SELECT [A] FROM (SELECT 5 AS v, 'a' COLLATE Latin1_General_CI_AS AS k) AS s PIVOT (MAX(v) FOR k IN ([A])) AS p": {
        "oracle": "PIVOT(MAX(v) FOR k IN ('A' AS A)) p"},
    "SELECT [A] FROM (SELECT order_id AS v, status AS k FROM orders WHERE order_no COLLATE Latin1_General_BIN2 = 'x') "
    "AS s PIVOT (MAX(v) FOR k IN ([A])) AS p": {"oracle": "PIVOT(MAX(v) FOR k IN ('A' AS A)) p"},
    "WITH s(k, v) AS (SELECT 1, 5) SELECT [1] FROM s PIVOT (MAX(v) FOR k IN ([1])) AS p": {
        "postgres": "MAX(CASE WHEN k = 1 THEN v END) AS \"1\" FROM s", "oracle": 'PIVOT(MAX(v) FOR k IN (1 AS "1")) p'},
    "SELECT [1] FROM (SELECT order_id % 3, order_id * 2 FROM orders) AS s(k, v) PIVOT (MAX(v) FOR k IN ([1])) AS p": {
        "postgres": "MAX(CASE WHEN k = 1 THEN v END) AS \"1\"", "oracle": 'PIVOT(MAX(v) FOR k IN (1 AS "1")) p'},
    "SELECT * FROM (SELECT order_id % 3, order_id * 2 AS v FROM orders) AS s PIVOT (MAX(v) FOR v IN ([1])) AS p": {
        "both": ["R28", 80, "explicit column list"]},
}
DATE_SOURCE = ("SELECT * FROM (SELECT CAST(order_date AS date) AS d, order_id AS v FROM orders) s PIVOT (COUNT(v) FOR "
               "d IN (%s)) p")
PIVOT_DATES = {
    DATE_SOURCE % "[2024-02-29], [20240301]": {
        "both": ("d = DATE '2024-02-29' THEN", "d = DATE '2024-03-01' THEN", 'AS "20240301"')},
    DATE_SOURCE % "[2024-02-30]": {"both": ["R50", 109, "Conversion failed when converting date"]},
    DATE_SOURCE % "[01/31/2024]": {"both": "d = DATE '2024-01-31' THEN"},
    "SET DATEFORMAT dmy; " + DATE_SOURCE % "[02/01/2024]": {"both": "d = DATE '2024-01-02' THEN"},
    "SELECT * FROM (SELECT order_date, order_id FROM orders) s PIVOT (COUNT(order_id) FOR order_date IN "
    "([2024-02-29T13:45:00])) p": {
        "postgres": "order_date = TIMESTAMP '2024-02-29 13:45:00'",
        "oracle": "ORDER_DATE = TO_DATE('2024-02-29 13:45:00', 'YYYY-MM-DD HH24:MI:SS')"},
    "SELECT * FROM (SELECT YEAR(order_date) AS y, order_id FROM orders) s PIVOT (COUNT(order_id) FOR y IN "
    "([2024])) p": {
        "postgres": "y = 2024", "oracle": 'FOR y IN (2024 AS "2024")'},
}


@pytest.mark.parametrize("text, target, wanted", cases(PIVOTS))
def test_pivot_reads_the_columns_of_its_source(text, target, wanted):
    check(text, target, wanted)


@pytest.mark.parametrize("text, target, wanted", cases(PIVOT_DATES))
def test_pivot_values_of_a_date_column(text, target, wanted):
    check(text, target, wanted)


COUNTS = {
    "SELECT TOP (-3) order_id FROM orders ORDER BY order_id": [
        "R25", "TOP (-3) raises an error on SQL Server (Msg 127)"],
    "DECLARE @n int = -3; SELECT TOP (@n) WITH TIES order_id FROM orders ORDER BY order_id": ["R25", "TOP (-3) raises"],
    "DECLARE @n int; SELECT TOP (@n) order_id FROM orders ORDER BY order_id": ["R25", "TOP (NULL) raises"],
    "SELECT TOP (150) PERCENT order_id FROM orders ORDER BY order_id": ["R25", "TOP (150) PERCENT raises"],
    "DECLARE @p int = -5; SELECT TOP (@p) PERCENT order_id FROM orders ORDER BY order_id": ["R25", "TOP (-5) PERCENT"],
    "SELECT order_id FROM orders ORDER BY order_id OFFSET -10 ROWS": ["R25", "OFFSET -10 ROWS raises"],
    "DECLARE @p int = 0; SELECT order_id FROM orders ORDER BY order_id OFFSET (@p - 1) * 10 ROWS": [
        "R25", "OFFSET (0 - 1) * 10 ROWS raises"],
    "DECLARE @n int; SELECT order_id FROM orders ORDER BY order_id OFFSET @n ROWS": ["R25", "OFFSET NULL ROWS raises"],
    "SELECT order_id FROM orders ORDER BY order_id OFFSET 0 ROWS FETCH NEXT 0 ROWS ONLY": [
        "R25", "FETCH NEXT 0 ROWS ONLY raises an error on SQL Server (Msg 10744)"],
    "DECLARE @n int = -1; SELECT order_id FROM orders ORDER BY order_id OFFSET 0 ROWS FETCH NEXT @n ROWS ONLY": [
        "R25", "FETCH NEXT -1 ROWS ONLY raises an error on SQL Server (Msg 127)"],
}
GOOD_COUNTS = {
    "SELECT TOP (0) order_id FROM orders ORDER BY order_id": {
        "postgres": "LIMIT 0", "oracle": "FETCH FIRST 0 ROWS ONLY"},
    "SELECT TOP (1 + 2) order_id FROM orders ORDER BY order_id": {
        "postgres": "LIMIT ( 1 + 2 )", "oracle": "FETCH FIRST ( 1 + 2 ) ROWS ONLY"},
    "SELECT TOP (100) PERCENT order_id FROM orders ORDER BY order_id": {"oracle": "FETCH FIRST 100 PERCENT ROWS ONLY"},
    "DECLARE @o int = 0, @n int = 1; SELECT order_id FROM orders ORDER BY order_id OFFSET @o ROWS FETCH NEXT @n ROWS "
    "ONLY": {"postgres": "OFFSET 0 FETCH NEXT 1 ROWS ONLY", "oracle": "OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY"},
    "DECLARE @size int = 0; SELECT customer_id FROM customers ORDER BY customer_id OFFSET 0 ROWS FETCH NEXT @size ROWS "
    "ONLY": {"postgres": "OFFSET 0 FETCH NEXT 0 ROWS ONLY", "oracle": "OFFSET 0 ROWS FETCH NEXT 0 ROWS ONLY"},
    "SELECT order_id FROM orders ORDER BY order_id OFFSET 0 ROWS FETCH NEXT (SELECT COUNT(*) FROM customers WHERE "
    "customer_id < 0) ROWS ONLY": {
        "both": (">= 0 THEN", "LN(")},
}


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text", COUNTS)
def test_a_row_count_that_sql_server_refuses(text, target):
    refused = refusal(text, target)
    assert refused.code == COUNTS[text][0] and COUNTS[text][1] in refused.message


@pytest.mark.parametrize("text, target, wanted", cases(GOOD_COUNTS))
def test_a_row_count_that_sql_server_takes(text, target, wanted):
    check(text, target, wanted)


def test_a_percentage_in_a_percentage_counts_the_limited_rows():
    out = sql("SELECT TOP 50 PERCENT v FROM (SELECT TOP 50 PERCENT v FROM (VALUES (1), (2), (3), (4)) AS t(v) ORDER BY "
              "v) AS x ORDER BY v DESC", "postgres")
    assert out.count("CEIL(COUNT(*) * ( 50 ) / 100.0)") == 3


TWO_VALUES = "(VALUES (1), (2)) AS a(v) JOIN (VALUES (1), (2)) AS b(v) ON b.v = a.v"
REPEATED_NAMES = {
    "SELECT TOP 1 a.v, b.v FROM " + TWO_VALUES + " ORDER BY a.v DESC":
        ("SELECT c1_ AS v, c2_ AS v FROM ( SELECT a.v AS c1_, b.v AS c2_ FROM",
         "ORDER BY a.v DESC NULLS LAST FETCH FIRST 1 ROWS ONLY ) ORDER BY c1_ DESC NULLS LAST"),
    "SELECT a.v, b.v FROM " + TWO_VALUES + " ORDER BY a.v OFFSET 1 ROWS":
        ("SELECT c1_ AS v, c2_ AS v FROM (", "OFFSET 1 ROWS ) ORDER BY c1_ NULLS FIRST"),
    "SELECT TOP 3 * FROM num_vals a JOIN num_vals b ON b.id = a.id ORDER BY a.qty + 1":
        ("SELECT c1_ AS ID, c2_ AS AMT, c3_ AS QTY, c4_ AS ID, c5_ AS AMT, c6_ AS QTY FROM ( SELECT a.ID AS c1_",
         "AS o1_ FROM NUM_VALS a", ") ORDER BY o1_ NULLS FIRST"),
    "SELECT TOP 2 n.*, n.id FROM num_vals n ORDER BY 4 DESC":
        ("SELECT c1_ AS ID, c2_ AS AMT, c3_ AS QTY, c4_ AS ID FROM (", ") ORDER BY c4_ DESC NULLS LAST"),
    "WITH x AS (SELECT 1 AS k) SELECT TOP 2 x.k AS a, o.order_id AS a FROM x JOIN orders o ON o.order_id > x.k":
        "WITH x AS ( SELECT 1 AS k FROM DUAL ) SELECT c1_ AS \"a\", c2_ AS \"a\" FROM ( SELECT x.k AS c1_",
    "SELECT TOP 2 o.order_id, c.customer_id, o.customer_id FROM orders o CROSS JOIN customers c ORDER BY NEWID()":
        "ORDER BY DBMS_RANDOM.VALUE NULLS FIRST FETCH FIRST 2 ROWS ONLY )",
    "SELECT code FROM customers c WHERE EXISTS (SELECT TOP 1 * FROM orders o JOIN order_lines l ON l.order_id = "
    "o.order_id WHERE o.customer_id = c.customer_id)": "EXISTS( SELECT 1 FROM ORDERS o JOIN ORDER_LINES l",
    "SELECT x.p FROM (SELECT TOP 1 a.v, b.v FROM " + TWO_VALUES + " ORDER BY a.v) AS x(p, q)":
        "SELECT x.p FROM ( SELECT a.v AS p, b.v AS q FROM",
    "WITH w(p, q) AS (SELECT TOP 1 a.v, b.v FROM " + TWO_VALUES + " ORDER BY a.v) SELECT p FROM w":
        "WITH w(p, q) AS ( SELECT a.v AS c1_, b.v AS c2_ FROM",
    "SELECT TOP (2) b AS z, a AS b, 1 AS k, 2 AS k FROM (VALUES (1, 20), (2, 10)) AS t(a, b) ORDER BY b":
        ("SELECT b AS c1_, a AS c2_,", "ORDER BY a NULLS FIRST FETCH FIRST 2 ROWS ONLY ) ORDER BY c2_ NULLS FIRST"),
    "SELECT TOP (2) b AS z, a AS b, c AS C2_, 0 AS z FROM (VALUES (1, 10, 2), (2, 20, 1)) AS t(a, b, c) ORDER BY b":
        ("SELECT c1_ AS \"z\", c2__ AS \"b\", c3_ AS C2_, c4_ AS \"z\" FROM ( SELECT b AS c1_, a AS c2__, c AS c3_,",
         ") ORDER BY c2__ NULLS FIRST"),
    "SELECT b AS z, a AS b, 1 AS k, 2 AS k FROM (VALUES (1, 20)) AS t(a, b) UNION ALL SELECT 10, 2, 1, 2 ORDER BY b "
    "OFFSET 0 ROWS FETCH NEXT 2 ROWS ONLY":
        ("ORDER BY c2_ NULLS FIRST OFFSET 0 ROWS FETCH NEXT 2 ROWS ONLY ) ORDER BY c2_ NULLS FIRST",),
    "SELECT TOP 2 qty AS o1_, id AS o1_ FROM num_vals ORDER BY amt":
        ("AMT AS o1__ FROM", ") ORDER BY o1__ NULLS FIRST"),
    "SELECT TOP 2 o.customer_id, c.customer_id, c.city AS x FROM orders o JOIN customers c ON c.customer_id = "
    "o.customer_id ORDER BY x COLLATE Latin1_General_BIN2":
        ("c.CITY AS c3_ FROM", "ORDER BY NLSSORT(NVL2(c.CITY, NVL(RTRIM(c.CITY), ' '), NULL), 'NLS_SORT=BINARY')",
         "ORDER BY NLSSORT(NVL2(c3_, NVL(RTRIM(c3_), ' '), NULL), 'NLS_SORT=BINARY')"),
}
REPEATED_NAME_REFUSALS = {
    "SELECT TOP 2 id AS b, qty AS b FROM num_vals ORDER BY b": ["R49", 55, "Ambiguous column name 'b'."],
    "SELECT 1 AS k, 2 AS k UNION ALL SELECT 3, 4 ORDER BY k OFFSET 0 ROWS": ["R49", 54, "Ambiguous column name 'k'."],
    "SELECT code FROM customers WHERE EXISTS (SELECT TOP 2 id AS b, qty AS b FROM num_vals ORDER BY b)": [
        "R49", 96, "Ambiguous column name 'b'."],
    "SELECT * FROM (SELECT TOP 2 id AS b, qty AS b FROM num_vals ORDER BY b) AS q(x, y)": [
        "R49", 70, "Ambiguous column name 'b'."],
    "SELECT TOP 2 id AS k, qty AS k FROM num_vals ORDER BY 3": ["R25", 55, "the ORDER BY position 3"],
    "SELECT TOP 2 id AS k, qty AS k FROM num_vals ORDER BY 0": ["R25", 55, "the ORDER BY position 0"],
    "SELECT 1 AS k, 2 AS k UNION ALL SELECT 3, 4 ORDER BY z OFFSET 0 ROWS": ["R25", 54, "the ORDER BY expression z"],
}


@pytest.mark.parametrize("text", REPEATED_NAMES)
def test_oracle_row_limit_over_repeated_names(text):
    check(text, "oracle", REPEATED_NAMES[text])


@pytest.mark.parametrize("text", REPEATED_NAME_REFUSALS)
def test_oracle_row_limit_with_an_order_that_sql_server_refuses(text):
    check(text, "oracle", REPEATED_NAME_REFUSALS[text])


def test_oracle_row_limit_over_a_star_of_unknown_columns():
    text = "SELECT TOP 3 * FROM num_vals a JOIN num_vals b ON b.%s = a.id"
    check(text % "id" + " ORDER BY a.id", "oracle", "SELECT * FROM num_vals a JOIN num_vals b ON b.id = a.id ORDER BY "
          "a.id NULLS FIRST FETCH FIRST 3 ROWS ONLY", schema=None)
    check("SELECT x.p FROM (" + text % "id" + ") AS x(p, q)", "oracle", ["R25", 31, "share the column name id"],
          schema=None)
    check(text % "other_id", "oracle", "SELECT * FROM num_vals a JOIN num_vals b", schema=None)
    check("SELECT code FROM customers c WHERE EXISTS (" + text % "id" + ")", "oracle",
          "EXISTS( SELECT 1 FROM num_vals a", schema=None)


@pytest.mark.parametrize("target", BOTH)
def test_different_names_under_a_row_limit_stay(target):
    out = sql("SELECT TOP 3 a.id, b.qty FROM num_vals a JOIN num_vals b ON b.id = a.id ORDER BY a.id", target)
    assert "c1_" not in out and out.count("SELECT") == 1


BRANCHES = {
    "SELECT TOP 1 o.order_id, l.order_id FROM orders o JOIN order_lines l ON l.order_id = o.order_id UNION ALL SELECT "
    "1, 2": "SELECT c1_ AS ORDER_ID, c2_ AS ORDER_ID FROM ( SELECT o.ORDER_ID AS c1_, l.ORDER_ID AS c2_ FROM",
    "SELECT 1 AS a, 2 AS b UNION ALL SELECT TOP 1 3, 4": "SELECT c1_, c2_ FROM ( SELECT 3 AS c1_, 4 AS c2_ FROM DUAL",
    "SELECT TOP 1 * FROM num_vals a JOIN num_vals b ON b.id = a.id UNION ALL SELECT 2, 3, 4, 5, 6, 7":
        "SELECT c1_ AS ID, c2_ AS AMT, c3_ AS QTY, c4_ AS ID, c5_ AS AMT, c6_ AS QTY FROM ( SELECT a.ID AS c1_",
    "SELECT TOP 1 id, qty FROM num_vals UNION ALL SELECT 1, 2": "SELECT ID, QTY FROM ( SELECT ID, QTY FROM NUM_VALS",
    "SELECT TOP (1) 10 AS [Unit Price], 20 AS c1_ UNION ALL SELECT 30, 40":
        "SELECT c1__ AS \"Unit Price\", c1_ AS \"c1_\" FROM ( SELECT 10 AS c1__, 20 AS c1_ FROM DUAL",
    "(SELECT TOP 2 id AS a, qty AS a, amt AS c1_ FROM num_vals ORDER BY id) UNION ALL SELECT 1, 2, 3":
        ("SELECT c1__ AS \"a\", c2_ AS \"a\", c1_ AS \"c1_\" FROM (",
         "SELECT ID AS c1__, QTY AS c2_, AMT AS c1_ FROM NUM_VALS"),
    "SELECT TOP 1 99 AS [a-b], 10 AS a, 3 AS b UNION ALL SELECT TOP 1 1, 2, 3 ORDER BY 1":
        ("SELECT c1_ AS \"a-b\", a AS \"a\", b AS \"b\" FROM ( SELECT 99 AS c1_, 10 AS a, 3 AS b FROM DUAL",
         "UNION ALL SELECT c1_, c2_, c3_ FROM ( SELECT 1 AS c1_"),
    "SELECT 1 AS a, 2 AS b UNION ALL SELECT TOP 1 id AS x, qty AS y FROM num_vals":
        "UNION ALL SELECT x, y FROM ( SELECT ID AS x, QTY AS y FROM NUM_VALS",
    "(SELECT TOP 2 d.a + 1, d.b FROM (SELECT id AS a, qty AS b, amt AS c1_ FROM num_vals) AS d ORDER BY c1_) UNION ALL "
    "SELECT 1, 2": ("SELECT c1__, b FROM (", "AS c1__, d.b FROM", "ORDER BY c1_ NULLS FIRST FETCH FIRST 2 ROWS ONLY"),
}


@pytest.mark.parametrize("text", BRANCHES)
def test_oracle_union_branch_with_a_row_limit(text):
    check(text, "oracle", BRANCHES[text])


NULL_COLUMN = "WITH c AS (SELECT 1 AS id, NULL AS d) SELECT %s AS x FROM c"
NULL_COLUMNS = {
    NULL_COLUMN % "ISNULL(d, 'abc')": {"both": "CASE WHEN d IS NULL THEN 'abc' END AS"},
    NULL_COLUMN % "ISNULL(c.d, N'abc') + 'd'": {"postgres": "CASE WHEN c.d IS NULL THEN 'abc' END || 'd'"},
    NULL_COLUMN % "ISNULL(d, 0)": {"both": "COALESCE(d, 0) AS"},
    NULL_COLUMN % "ISNULL(d, 0) + 1": {"postgres": "COALESCE(d, 0) + 1 AS x"},
    "SELECT ISNULL(s.b, 'abc') AS x FROM (SELECT 1, NULL) AS s(a, b)": {
        "both": "CASE WHEN s.b IS NULL THEN 'abc' END AS"},
    NULL_COLUMN % "ISNULL(d, 2147483647)": {"both": "COALESCE(d, 2147483647) AS"},
    NULL_COLUMN % "ISNULL(d, 2147483648)": {"both": "CASE WHEN d IS NULL THEN 2147483648 END AS"},
    NULL_COLUMN % "ISNULL((d), 7.5)": {"both": "CASE WHEN ( d ) IS NULL THEN 7.5 END AS"},
    NULL_COLUMN % "ISNULL(((c.d)), 'abc')": {"both": "IS NULL THEN 'abc' END AS"},
    NULL_COLUMN % "ISNULL((d), 0)": {"both": "COALESCE(( d ), 0) AS"},
    "WITH t AS (SELECT NULL AS d, 1 AS i UNION ALL SELECT i, i + 1 FROM t WHERE i < 4) SELECT ISNULL(d, 7.5) AS x FROM "
    "t": {"postgres": "COALESCE(d, "},
}


@pytest.mark.parametrize("text, target, wanted", cases(NULL_COLUMNS))
def test_isnull_of_a_null_column_has_the_type_of_its_second_value(text, target, wanted):
    check(text, target, wanted)


STEP = "WITH t AS (SELECT %s AS d, 1 AS i UNION ALL SELECT %s, i + 1 FROM t WHERE i < 4) SELECT i, d FROM t"
RECURSIVE_TYPES = {
    STEP % ("CAST('2024-01-01T00:00:00.500' AS datetime)", "DATEADD(day, 1, d)"): {
        "oracle": ("CAST(TIMESTAMP '2024-01-01 00:00:00.5' AS TIMESTAMP(3)) AS d", "AS TIMESTAMP(3)), CASE WHEN")},
    STEP % ("CAST('2024-01-30' AS datetime)", "DATEADD(day, 1, d)"): {
        "oracle": ("DATE '2024-01-30' AS d", "AS DATE), CASE WHEN NOT i")},
    STEP % ("CAST('2024-01-31T10:20:00' AS smalldatetime)", "DATEADD(minute, 30, d)"): {
        "postgres": "AS TIMESTAMP(0)), i + 1", "oracle": "AS DATE), CASE WHEN NOT i"},
    STEP % ("CAST(100 AS money)", "d + 1"): {
        "postgres": ("CAST(100 AS DECIMAL(19, 4)) AS d", "SELECT CAST(CASE WHEN NOT d + 1 BETWEEN "
                     "-922337203685477.5808 AND 922337203685477.5807 THEN ",
                     " ELSE d + 1 END AS DECIMAL(19, 4)), i + 1")},
    STEP % ("CAST('abcd' AS varchar(10))", "SUBSTRING(d, 2, 10)"): {
        "postgres": "SELECT CAST(SUBSTRING(d FROM 2 FOR 10) AS VARCHAR(10)), i + 1"},
    STEP % ("CAST('a' AS varchar(10))", "d + 'b'"): {
        "both": ["R25", 78, "VARCHAR(10) in the anchor and VARCHAR(11) in the recursive member"]},
    STEP % ("1", "d + 1.5"): {"both": ["R25", 55, "INTEGER in the anchor and NUMERIC(12, 1)"]},
    STEP % ("NULL", "i"): {"postgres": "CAST(NULL AS INT) AS d", "oracle": "CAST(NULL AS NUMBER(10)) AS d"},
    STEP % ("NULL", "'x'"): {"both": ["R25", 54, "INTEGER in the anchor and VARCHAR(1)"]},
}


@pytest.mark.parametrize("text, target, wanted", cases(RECURSIVE_TYPES))
def test_recursive_cte_types(text, target, wanted):
    check(text, target, wanted)


@pytest.mark.parametrize("target", BOTH)
def test_recursive_datetime_column_keeps_its_precision(target):
    text = ("WITH t AS (SELECT %s AS d, 1 AS i FROM orders WHERE order_id = 1001 UNION ALL SELECT DATEADD(day, 1, d), "
            "i + 1 FROM t WHERE i < 4) SELECT d FROM t")
    check(text % "order_date", target, {"postgres": "AS TIMESTAMP(3)), i + 1", "oracle": "AS DATE), CASE"}[target])
    check(text % "ordered_at", target, "AS TIMESTAMP(6)), ")
    check(text % "due_date", target, "AS DATE), ")


MEMBER = "WITH c AS (SELECT 1 AS n, 1 AS i UNION ALL SELECT %s) SELECT n FROM c"
ROWS = "WITH c AS (SELECT v.n, 1 AS i FROM (VALUES (1), (2)) AS v(n) UNION ALL SELECT %s) SELECT n FROM c"
LIMITED = ("WITH c AS (SELECT %s AS n FROM orders UNION ALL SELECT CAST(ROW_NUMBER() OVER (ORDER BY n) AS int) FROM c "
           "WHERE n < 3) SELECT n FROM c")
MEMBERS = {
    ROWS % "ROW_NUMBER() OVER (ORDER BY n), i + 1 FROM c WHERE i < 3": "a window function in the recursive member",
    ROWS % "SUM(n) OVER (), i + 1 FROM c WHERE i < 3": "a window function in the recursive member",
    LIMITED % "TOP (1) PERCENT order_id": "a window function in the recursive member",
    MEMBER % "DISTINCT n + 1, i + 1 FROM c WHERE i < 3": "DISTINCT in the recursive member of the CTE c (SQL Server "
                                                         "raises Msg 460)",
    MEMBER % "TOP 1 n + 1, i + 1 FROM c WHERE i < 3": "raises Msg 461",
    MEMBER % "MAX(n), i + 1 FROM c WHERE i < 3 GROUP BY i": "raises Msg 467",
    MEMBER % "p.product_id, c.i + 1 FROM c LEFT JOIN products p ON p.parent_id = c.n WHERE c.i < 3": "raises Msg 462",
    MEMBER % "m.k, c.i + 1 FROM c CROSS JOIN (SELECT COUNT(*) AS k FROM num_vals) AS m WHERE c.i < 3":
        "GROUP BY, HAVING or an aggregate in the recursive member of the CTE c (SQL Server raises Msg 467)",
    MEMBER % "m.k, c.i + 1 FROM c CROSS APPLY (SELECT x.k FROM (SELECT id AS k FROM num_vals GROUP BY id) AS x) AS m "
             "WHERE c.i < 3": "raises Msg 467",
    MEMBER % "STDEV(n), CAST(STDEV(i) AS int) FROM c WHERE i < 3": "raises Msg 467",
    MEMBER % "m.i, c.i + 1 FROM c JOIN (SELECT 1 AS i, STDEV(id) AS d FROM num_vals) AS m ON m.d > 0 WHERE c.i < 3":
        "raises Msg 467",
    MEMBER % "m.i, c.i + 1 FROM c JOIN (SELECT 1 AS i, STRING_AGG('a', ',') AS d FROM num_vals) AS m ON m.d > 'a' "
             "WHERE c.i < 3": "raises Msg 467",
}
GOOD_MEMBERS = {
    LIMITED % "TOP (1) order_id": "both",
    LIMITED % "MAX(order_id)": "both",
    MEMBER % "m.id, c.i + 1 FROM c CROSS JOIN (SELECT id FROM num_vals) AS m WHERE c.i < (SELECT COUNT(*) FROM "
             "num_vals)": "both",
    MEMBER % "m.id, c.i + 1 FROM c JOIN (SELECT id, STDEV(id) OVER () AS d FROM num_vals) AS m ON m.d > 0 WHERE c.i < "
             "3": "both",
    MEMBER % "x.n, c.i + 1 FROM c CROSS APPLY (SELECT c.n + 1 AS n) AS x WHERE c.i < 3": "both",
    "WITH c AS (SELECT 1 AS n UNION ALL SELECT x.n FROM (SELECT c.n + 1 AS n FROM c WHERE c.n < 3) AS x) SELECT n FROM "
    "c": "postgres",
    "WITH c AS (SELECT 1 AS n UNION ALL SELECT x.n FROM (VALUES (1)) AS v(k) CROSS APPLY (SELECT c.n + v.k AS n FROM c "
    "WHERE c.n < 3) AS x) SELECT n FROM c": "postgres",
}


APPLIED = ("WITH r AS (SELECT 1 AS n UNION ALL SELECT x.n FROM r CROSS APPLY (SELECT %s) AS x%s WHERE %s) SELECT n "
           "FROM r")
APPLIES = {
    APPLIED % ("r.n + 1 AS n", "", "r.n < 3"): ("UNION ALL SELECT CASE WHEN NOT r.n + 1 BETWEEN",
                                                "ELSE r.n + 1 END FROM r WHERE r.n < 3 )"),
    APPLIED % ("r.n + 1, 7", "(n, k)", "x.k * r.n < 30 AND k > 0"): "ELSE 7 * r.n END < 30 AND 7 > 0 )",
    APPLIED % ("r.n + 1 AS n WHERE r.n < 3", "", "r.n < 3"): "SELECT x.n FROM r CROSS APPLY ( SELECT CASE WHEN",
    APPLIED % ("r.n + 1 AS n", "", "r.n < 3 AND EXISTS (SELECT 1 FROM num_vals AS r WHERE r.id = x.n)"):
        ("SELECT x.n FROM r CROSS APPLY ( SELECT", "FROM NUM_VALS r WHERE r.ID = x.n )"),
    "WITH r AS (SELECT 1 AS n UNION ALL SELECT x.* FROM r CROSS APPLY (SELECT r.n + 1 AS n) AS x WHERE r.n < 3) SELECT "
    "n FROM r": "ELSE r.n + 1 END FROM r WHERE r.n < 3 )",
    "WITH r AS (SELECT 1 AS n UNION ALL SELECT y.m FROM r CROSS APPLY (SELECT r.n + 1 AS n) AS x CROSS APPLY (SELECT "
    "x.n * 2 AS m) AS y WHERE r.n < 30) SELECT n FROM r": "ELSE r.n + 1 END * 2 END FROM r WHERE r.n < 30 )",
    "WITH r AS (SELECT 1 AS i, 7 AS n UNION ALL SELECT r.i + 1, x.y FROM r CROSS APPLY (SELECT n AS y) AS x CROSS JOIN "
    "(SELECT 9 AS n) AS t WHERE r.i < 2) SELECT i, n FROM r":
        "END, r.n FROM r, ( SELECT 9 AS n FROM DUAL ) t WHERE r.i < 2 )",
    "WITH q AS (SELECT 1 AS i, 7 AS n UNION ALL SELECT z.i + 1, y.k FROM q z JOIN orders o ON o.order_id = z.i CROSS "
    "APPLY (SELECT customer_id AS c, n AS m) AS x CROSS APPLY (SELECT m + c AS k) AS y CROSS JOIN customers u CROSS "
    "JOIN (SELECT 9 AS n) AS t WHERE z.i < 2) SELECT i, n FROM q": "z.n + o.CUSTOMER_ID",
    "WITH r AS (SELECT 1 AS i, 7 AS n UNION ALL SELECT r.i + 1, x.y FROM r JOIN nv ON nv.id = r.i CROSS APPLY (SELECT "
    "n AS y) AS x WHERE r.i < 2) SELECT i, n FROM r": "END, r.n FROM r JOIN nv ON nv.id = r.i WHERE r.i < 2",
}


def test_oracle_joins_that_do_not_read_the_recursive_cte_are_commas():
    text = "WITH r AS (SELECT 1 AS i UNION ALL SELECT r.i + 1 FROM %s WHERE r.i < 3) SELECT i FROM r"
    check(text % "r CROSS JOIN customers c", "oracle", "END FROM r, CUSTOMERS c WHERE r.i < 3 )")
    check(text % "customers c CROSS JOIN r CROSS JOIN orders o", "oracle", "END FROM CUSTOMERS c, r, ORDERS o WHERE")
    check(text % "r CROSS JOIN customers c JOIN orders o ON o.order_id = r.i", "oracle",
          "END FROM r, CUSTOMERS c, ORDERS o WHERE o.ORDER_ID = r.i AND r.i < 3 )")
    check(text % "r JOIN customers c ON c.customer_id = 1 OR c.customer_id = 2", "oracle",
          "END FROM r, CUSTOMERS c WHERE ( c.CUSTOMER_ID = 1 OR c.CUSTOMER_ID = 2 ) AND r.i < 3 )")
    check(text % "customers c JOIN r ON c.customer_id = 1 JOIN orders o ON o.order_id = r.i", "oracle",
          "END FROM CUSTOMERS c, r, ORDERS o WHERE c.CUSTOMER_ID = 1 AND o.ORDER_ID = r.i AND r.i < 3 )")
    for source in ("r JOIN orders o ON o.order_id = i CROSS JOIN customers c",
                   "r JOIN orders o ON o.order_id = r.i JOIN customers c ON c.customer_id = o.customer_id"):
        check(text % source, "oracle", "FROM r JOIN ORDERS o ON o.ORDER_ID =")
    check(text % "r CROSS JOIN customers c", "postgres", "FROM r CROSS JOIN customers AS c")


@pytest.mark.parametrize("text", APPLIES)
def test_oracle_apply_without_from_in_a_recursive_member(text):
    check(text, "oracle", APPLIES[text])
    assert "INNER JOIN LATERAL" in sql(text, "postgres")


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text", MEMBERS)
def test_a_recursive_member_that_sql_server_refuses(text, target):
    refused = refusal(text, target)
    assert refused.code == "R25" and MEMBERS[text] in refused.message


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text", GOOD_MEMBERS)
def test_a_recursive_member_that_sql_server_takes(text, target):
    if GOOD_MEMBERS[text] in ("both", target):
        assert "UNION ALL" in sql(text, target)
    else:
        refused = refusal(text, target)
        assert refused.code == "R25" and "(ORA-32042)" in refused.message


COLUMN_LISTS = {
    "WITH c(a, b) AS (SELECT 1, 2 UNION ALL SELECT 3, 4 UNION ALL SELECT a + 1, b FROM c WHERE a < 5) SELECT a FROM c":
        "c(a, b) AS ( SELECT c1_, c2_ FROM ( SELECT 1 AS c1_, 2 AS c2_ FROM DUAL UNION ALL SELECT 3, 4 FROM DUAL )",
    "WITH c(a, b) AS (SELECT 1 AS x, 2 AS x UNION ALL SELECT 3, 4 UNION ALL SELECT a + 1, b FROM c WHERE a < 5) SELECT "
    "a FROM c": "( SELECT c1_ AS x, c2_ AS x FROM ( SELECT 1 AS c1_, 2 AS c2_ FROM DUAL",
    "WITH r AS (SELECT 1 AS [Unit Price], 2 AS c1_ UNION ALL SELECT 3, 4 UNION ALL SELECT [Unit Price] + 1, c1_ FROM r "
    "WHERE [Unit Price] < 5) SELECT * FROM r":
        "( SELECT c1__ AS \"Unit Price\", c1_ FROM ( SELECT 1 AS c1__, 2 AS c1_ FROM DUAL UNION ALL",
    "WITH t AS (SELECT n.*, 0 AS lvl FROM num_vals n UNION ALL SELECT n.*, 1 FROM num_vals n JOIN t ON n.id > 5) "
    "SELECT lvl FROM t": "WITH t(ID, AMT, QTY, lvl) AS ( SELECT n.ID, n.AMT, n.QTY, 0 AS lvl FROM NUM_VALS n",
}


@pytest.mark.parametrize("text", COLUMN_LISTS)
def test_oracle_names_the_columns_of_a_recursive_cte(text):
    check(text, "oracle", COLUMN_LISTS[text])


def test_oracle_recursive_cte_over_unknown_columns():
    text = "WITH t AS (SELECT n.* FROM nv n UNION ALL SELECT n.* FROM nv n JOIN t ON t.id = n.up) SELECT id FROM t"
    check(text, "oracle", ["R25", 6, "the * in the anchor of the recursive CTE t"], schema=None)
    check(text, "postgres", "WITH RECURSIVE t AS ( SELECT n.* FROM nv AS n UNION ALL", schema=None)


COUNTING = ("WITH n AS (SELECT MIN(order_id) AS i FROM orders UNION ALL SELECT i + 1 FROM n WHERE i < 2000) SELECT "
            "COUNT(*) AS c FROM n")


@pytest.mark.parametrize("target", BOTH)
def test_recursion_limit_warning(target):
    def notes(text):
        return [n.text for n in result(text, target).warnings if n.code == "W04"]

    assert "after 100 levels (Msg 530)" in notes(COUNTING)[0]
    assert len(notes(COUNTING + " OPTION (MAXRECURSION 0)")) == 1
    assert "100 levels" not in notes(COUNTING + " OPTION (MAXRECURSION 0)")[0]
    assert notes("WITH n AS (SELECT 1 AS i) SELECT i FROM n") == []


LEVELS = "WITH n AS (SELECT 1 AS i UNION ALL SELECT i + 1 FROM n%s) "
OVER_THE_LIMIT = {
    LEVELS % " WHERE i < 150" + "INSERT INTO num_vals (id) SELECT i FROM n": 100,
    LEVELS % " WHERE i < 5" + "SELECT i FROM n ORDER BY i OPTION (MAXRECURSION 2)": 2,
    LEVELS % " WHERE i < 200" + "SELECT COUNT(*) AS c FROM n": 100,
    LEVELS % " WHERE i < 102" + "SELECT COUNT(*) AS c FROM n": 100,
    LEVELS % " WHERE i < 150" + "SELECT TOP (1) COUNT(*) AS c FROM n": 100,
    LEVELS % " WHERE i < 150" + "SELECT MAX(i) AS m FROM n ORDER BY MAX(i) OFFSET 0 ROWS": 100,
    LEVELS % "" + "SELECT i FROM n WHERE i < 5": 100,
    "WITH n AS (SELECT -1 AS i UNION ALL SELECT i + 1 FROM n WHERE i < 100) SELECT COUNT(*) AS c FROM n": 100,
    "WITH n AS (SELECT 1 AS i UNION ALL SELECT -i - 1 FROM n WHERE i < 150) SELECT COUNT(*) AS c FROM n": 100,
    "DECLARE @k int = 300; WITH n(i, d) AS (SELECT CAST(0 AS int), 'x' UNION ALL SELECT n.i + 2, d FROM n WHERE (n.i "
    "<= @k) AND n.i <> 7) SELECT MAX(i) AS m FROM n": 100,
}
WITHIN_THE_LIMIT = [
    LEVELS % " WHERE i < 101" + "SELECT COUNT(*) AS c FROM n",
    "WITH n AS (SELECT -1 AS i UNION ALL SELECT i + 1 FROM n WHERE i < 99) SELECT COUNT(*) AS c FROM n",
    LEVELS % " WHERE i < 150" + "SELECT COUNT(*) AS c FROM n OPTION (MAXRECURSION 200)",
    LEVELS % " WHERE i < 150" + "SELECT COUNT(*) AS c FROM n OPTION (MAXRECURSION 0)",
    LEVELS % " WHERE i < 150" + "SELECT TOP 5 i FROM n",
    LEVELS % " WHERE i < 150" + "SELECT TOP (0) COUNT(*) AS c FROM n",
    LEVELS % " WHERE i < 150" + "SELECT TOP (SELECT COUNT(*) FROM orders) COUNT(*) AS c FROM n",
    LEVELS % " WHERE i < 150" + "SELECT TOP 5 i, COUNT(*) AS c FROM n GROUP BY i",
    LEVELS % " WHERE i < 150" + "SELECT n.i FROM n JOIN orders o ON o.order_id = n.i",
    LEVELS % " WHERE i < 150 AND i / 7 < 3" + "SELECT i FROM n",
    LEVELS % " WHERE i < (SELECT COUNT(*) FROM orders)" + "SELECT i FROM n",
    "WITH n AS (SELECT 1 AS i UNION ALL SELECT 2) SELECT i FROM n",
]


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text", OVER_THE_LIMIT)
def test_a_counted_recursion_over_its_limit_is_refused(text, target):
    refused = refusal(text, target, mode="write" if "INSERT" in text else "read")
    assert refused.code == "R25" and "more than %d levels: SQL Server raises Msg 530" % OVER_THE_LIMIT[text] \
        in refused.message


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text", WITHIN_THE_LIMIT)
def test_a_recursion_within_its_limit_or_with_an_unknown_depth_stays(text, target):
    assert "UNION ALL" in sql(text, target)


LATER = ("WITH a AS (SELECT customer_id FROM %scustomers), customers AS (SELECT 99 AS customer_id)%s SELECT (SELECT "
         "COUNT(*) FROM a) AS a, (SELECT COUNT(*) FROM customers) AS c")


@pytest.mark.parametrize("owner", ["", "dbo."])
def test_a_table_and_a_later_cte_of_its_name(owner):
    recursive = ", n AS (SELECT 1 AS i UNION ALL SELECT i + 1 FROM n WHERE i < 3)"
    check(LATER % (owner, recursive), "postgres", "WITH RECURSIVE a AS ( SELECT customer_id FROM public.customers )")
    for more in ("", recursive):
        check(LATER % (owner, more), "oracle", ("WITH a AS ( SELECT CUSTOMER_ID FROM CUSTOMERS ), customers_cte AS (",
                                                "( SELECT COUNT(*) FROM customers_cte customers )"))
    check("WITH n AS (SELECT customer_id AS i FROM customers WHERE customer_id = 1 UNION ALL SELECT i + 1 FROM n WHERE i "
          "< 3), customers AS (SELECT 99 AS customer_id) SELECT i FROM n ORDER BY i", "oracle",
          ("WITH n(i) AS ( SELECT CUSTOMER_ID AS i FROM CUSTOMERS WHERE",
           "customers_cte AS ( SELECT 99 AS customer_id"))


DERIVED = {
    "WITH c AS (SELECT d.a FROM (SELECT * FROM num_vals) AS d(a, b, c)) SELECT a FROM c":
        "WITH c AS ( SELECT d.a FROM ( SELECT ID AS a, AMT AS b, QTY AS c FROM NUM_VALS ) d ) SELECT a FROM c",
    "SELECT (SELECT COUNT(*) FROM orders) AS n, MAX(orders.a) AS m FROM (SELECT * FROM num_vals) AS orders(a, b, c)": (
        "SELECT ( SELECT COUNT(*) FROM ORDERS ) AS \"n\", a1_ AS \"m\" FROM ( SELECT MAX(orders.a) AS a1_ FROM (",
        "SELECT ID AS a, AMT AS b, QTY AS c FROM NUM_VALS ) orders )"),
    "SELECT o.order_id, x.b FROM orders o OUTER APPLY (SELECT TOP 1 * FROM num_vals n WHERE n.id = o.order_id ORDER BY "
    "n.qty) AS x(a, b, c)": "OUTER APPLY ( SELECT ID AS a, AMT AS b, QTY AS c FROM NUM_VALS n WHERE n.ID = o.ORDER_ID",
    "SELECT t.a, t.b FROM (SELECT TOP 1 a, b FROM (VALUES (1, 20), (2, 10)) AS s(a, b) ORDER BY b) AS t(b, a)":
        ("SELECT a AS b, b AS a FROM", "ORDER BY s.b NULLS FIRST"),
    "SELECT o.order_id, x.amt FROM orders o CROSS APPLY (SELECT TOP 1 qty * 2, qty FROM order_lines l WHERE l.order_id "
    "= o.order_id ORDER BY qty DESC) AS x(qty, amt)": "ORDER BY l.QTY DESC NULLS LAST",
    "SELECT q.a FROM (SELECT TOP 2 city AS n, state FROM customers ORDER BY n COLLATE Latin1_General_BIN2) AS q(a, b)":
        ("SELECT CITY AS a, STATE AS b FROM", "ORDER BY NLSSORT(NVL2(CITY, NVL(RTRIM(CITY), ' '), NULL), 'NLS_SORT=BI"),
}


@pytest.mark.parametrize("text", DERIVED)
def test_oracle_column_list_of_a_derived_table(text):
    check(text, "oracle", DERIVED[text])


def test_oracle_column_list_over_unknown_columns():
    check("SELECT (SELECT COUNT(*) FROM orders) AS n, orders.a FROM (SELECT * FROM nv) AS orders(a, b)", "oracle",
          ("WITH d1_(a, b) AS ( SELECT * FROM nv )", "FROM d1_ orders"), schema=None)
    check("SELECT c.id FROM customers c WHERE EXISTS (SELECT 1 FROM (SELECT * FROM nv v WHERE v.id = c.id) AS d(a, b) "
          "WHERE d.b > 1)", "oracle", ["R29", 93, "reads the column c.id of an outer query"], schema=None)


def test_oracle_column_list_in_a_write():
    check("INSERT INTO num_vals (id, amt, qty) SELECT d.a, d.b, d.c FROM (SELECT * FROM num_vals) AS d(a, b, c)",
          "oracle", "FROM ( SELECT ID AS a, AMT AS b, QTY AS c FROM NUM_VALS ) d", mode="write")


BESIDE_SUBQUERIES = {
    "SELECT COUNT(*) + 1 AS a, COUNT(*) AS b, (SELECT MAX(id) FROM num_vals) AS c, MAX(o.order_no) AS d FROM orders o "
    "JOIN customers c ON c.customer_id = o.customer_id WHERE o.order_id > 1001 HAVING COUNT(*) > 0 ORDER BY "
    "MIN(o.order_id)": (
        "ELSE a1_ + 1 END AS \"a\", a1_ AS \"b\", ( SELECT MAX(ID) FROM NUM_VALS ) AS \"c\", a2_ AS \"d\" FROM ( "
        "SELECT COUNT(*) AS a1_, MIN(o.ORDER_NO) KEEP (",
        "AS a2_, MIN(o.ORDER_ID) AS a3_ FROM ORDERS o JOIN CUSTOMERS c ON c.CUSTOMER_ID = o.CUSTOMER_ID WHERE "
        "o.ORDER_ID > 1001 HAVING COUNT(*) > 0 ) ORDER BY a3_ NULLS FIRST"),
    "SELECT MAX((SELECT 1)) AS m, COUNT(*) AS n FROM orders": "COUNT(*) AS \"n\" FROM ORDERS",
    "SELECT STRING_AGG(code, ',') WITHIN GROUP (ORDER BY customer_id) AS a, STDEV(credit_limit) AS s, STDEV(COUNT(*)) "
    "OVER () AS w, (SELECT COUNT(*) FROM orders) AS b FROM customers": (
        "STDDEV_SAMP(TO_BINARY_DOUBLE(a3_)) OVER () AS \"w\", ( SELECT COUNT(*) FROM ORDERS ) AS \"b\" FROM (",
        "LISTAGG(CODE, ',') WITHIN GROUP (ORDER BY CUSTOMER_ID NULLS FIRST) AS a1_, STDDEV_SAMP(TO_BINARY_DOUBLE("
        "CREDIT_LIMIT)) AS a2_, COUNT(*) AS a3_ FROM CUSTOMERS )"),
    "SELECT MAX(1) AS n, (SELECT 2) AS v": "( SELECT 2 FROM DUAL ) AS \"v\" FROM ( SELECT MAX(1) AS a1_ FROM DUAL )",
    "SELECT MAX(1) AS n, (SELECT 2) AS v WHERE 1 = 0": "FROM ( SELECT MAX(1) AS a1_ FROM DUAL WHERE 1 = 0 )",
    "SELECT x.n, x.k FROM (SELECT 7 AS a1_) o OUTER APPLY (SELECT COUNT(*) AS n, (SELECT a1_) AS k FROM orders) x":
        "( SELECT a1__ AS n, ( SELECT a1_ FROM DUAL ) AS k FROM ( SELECT COUNT(*) AS a1__ FROM ORDERS ) ) x",
    "SELECT order_id, COUNT(*) AS n, (SELECT COUNT(*) FROM customers) AS c FROM orders GROUP BY order_id":
        "SELECT ORDER_ID, COUNT(*) AS \"n\", ( SELECT COUNT(*) FROM CUSTOMERS ) AS \"c\" FROM ORDERS GROUP BY ORDER_ID",
}


@pytest.mark.parametrize("text", BESIDE_SUBQUERIES)
def test_oracle_aggregates_beside_a_subquery(text):
    check(text, "oracle", BESIDE_SUBQUERIES[text])


def test_oracle_aggregates_beside_a_subquery_that_read_an_outer_column():
    text = ("SELECT c.code, x.n, x.m FROM customers c CROSS APPLY (SELECT COUNT(*) AS n, %s AS m FROM orders o WHERE "
            "o.customer_id = c.customer_id) x")
    check(text % "(SELECT MAX(id) FROM num_vals)", "oracle", [
        "R25", 62, "an aggregate beside a subquery in the select list of a query without GROUP BY that reads the "
        "column c.customer_id of an outer query: Oracle raises ORA-00937"])
    check(text % "(SELECT MAX(id) FROM num_vals)", "postgres", "COUNT(*) AS n, ( SELECT MAX(id) FROM num_vals ) AS m")
    check(text % "MAX(o.order_id)", "oracle", "CROSS APPLY ( SELECT COUNT(*) AS n, MAX(o.ORDER_ID) AS m FROM ORDERS o")


SEVEN = "SELECT x.n, x.k FROM (SELECT 7 AS a) d CROSS APPLY (SELECT %s FROM %s) x"
ORDER_COUNT = ("SELECT x.n, x.m FROM %s CROSS APPLY (SELECT COUNT(*) AS n, (SELECT MAX(o.order_id) FROM orders o WHERE "
               "o.customer_id = c.customer_id) AS m FROM orders) x")


@pytest.mark.parametrize("text, column", [
    (SEVEN % ("COUNT(*) AS n, (SELECT a) AS k", "orders"), "a"),
    (SEVEN % ("COUNT(*) AS n, 1 + (SELECT MAX(order_id) FROM orders WHERE customer_id = a) AS k", "orders"), "a"),
    ("WITH c AS (SELECT customer_id FROM customers) " + ORDER_COUNT % "c", "c.customer_id"),
    (ORDER_COUNT % "(SELECT customer_id FROM customers) c", "c.customer_id")])
def test_oracle_aggregates_beside_a_subquery_that_reads_a_derived_table(text, column):
    refused = refusal(text, "oracle")
    assert refused.code == "R25" and "reads the column %s of an outer query" % column in refused.message
    assert "JOIN LATERAL" in sql(text, "postgres")


def test_oracle_aggregates_beside_a_subquery_that_reads_an_outer_table():
    check(ORDER_COUNT % "customers c", "oracle", "WHERE o.CUSTOMER_ID = c.CUSTOMER_ID ) AS m FROM ( SELECT COUNT(*) AS")
    check(SEVEN % ("COUNT(*) AS n, (SELECT 5) AS k", "orders"), "oracle",
          "SELECT a1_ AS n, ( SELECT 5 FROM DUAL ) AS k")
    check(SEVEN % ("COUNT(*) AS n, (SELECT 5) AS k", "orders WHERE customer_id = a"), "oracle",
          "FROM ( SELECT COUNT(*) AS a1_ FROM ORDERS WHERE CUSTOMER_ID = a )")


def test_oracle_aggregates_beside_a_subquery_over_unknown_columns():
    check("SELECT (SELECT COUNT(*) FROM orders) AS n, MAX(orders.a) AS m FROM (SELECT * FROM num_vals) AS orders(a, b, "
          "c)", "oracle", "SELECT ( SELECT COUNT(*) FROM orders ) AS \"n\", a1_ AS \"m\" FROM ( SELECT MAX(orders.a) "
          "AS a1_ FROM d1_ orders )", schema=None)


FULL_JOIN = "SELECT a.x, b.y FROM (VALUES (1), (3)) AS a(x) FULL JOIN (VALUES (1), (4)) AS b(y) ON "


@pytest.mark.parametrize("condition, column", [
    ("a.x > b.y", 89), ("a.x = b.y OR (a.x IS NULL AND b.y IS NULL)", 89), ("a.x + b.y = 4", 99),
    ("a.x IS NOT DISTINCT FROM b.y", 89), ("a.x = 1", 93)])
def test_full_join_without_an_equality(condition, column):
    check(FULL_JOIN + condition, "postgres", ["R25", column, "a FULL JOIN whose ON condition has no equality"])
    assert "FULL JOIN" in sql(FULL_JOIN + condition, "oracle")


@pytest.mark.parametrize("condition", ["a.x = b.y", "b.y = a.x AND a.x > 0", "(a.x = b.y + 1)", "1 = 0", "x = y"])
def test_full_join_with_an_equality(condition):
    assert "FULL JOIN" in sql(FULL_JOIN + condition, "postgres")


def test_full_join_on_two_date_types():
    check("SELECT o.order_id FROM orders o FULL JOIN calendar c ON o.order_date = c.dt2", "postgres",
          ["R25", 74, "a FULL JOIN whose ON condition has no equality"])


VIEWS = {
    "SELECT name, max_length FROM sys.columns": {"both": ["R32", 14, "sys.columns has no column max_length"]},
    "SELECT o.type_desc FROM sys.objects o": {"both": ["R32", 10, "sys.objects has no column type_desc"]},
    "SELECT name, create_date FROM sys.tables": {
        "postgres": ["R32", 14, "Its columns here are object_id, name, schema_id."],
        "oracle": "SELECT name, create_date"},
    "SELECT COLUMN_DEFAULT FROM INFORMATION_SCHEMA.COLUMNS": {
        "oracle": ["R32", 8, "INFORMATION_SCHEMA.COLUMNS has no column COLUMN_DEFAULT"],
        "postgres": "SELECT column_default FROM"},
    "SELECT * FROM sys.tables": {"both": ["R32", 8, "SELECT * over the catalogue view sys.tables"]},
    "SELECT * FROM INFORMATION_SCHEMA.TABLES": {
        "postgres": "SELECT table_catalog, table_schema, table_name, table_type FROM information_schema.tables",
        "oracle": "AS table_catalog, "},
    "SELECT 1 AS a WHERE EXISTS (SELECT * FROM sys.tables WHERE name = 'x')": {"both": "EXISTS( SELECT * FROM ("},
    "SELECT t.name, order_no FROM sys.tables t JOIN orders ON t.name = 'orders'": {
        "postgres": "SELECT t.name, order_no FROM", "oracle": "SELECT t.name, ORDER_NO FROM"},
    "SELECT name AS nm FROM sys.tables ORDER BY nm": {"both": "SELECT name AS"},
    "SELECT s.name FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id": {
        "oracle": "TO_NUMBER(SYS_CONTEXT('USERENV', 'CURRENT_SCHEMAID')) AS schema_id"},
    "SELECT CHARACTER_MAXIMUM_LENGTH FROM INFORMATION_SCHEMA.COLUMNS": {
        "oracle": "CASE WHEN char_length > 0 THEN char_length END AS character_maximum_length"},
}
OBJECTS = {
    "SELECT OBJECT_ID('[dbo.orders]') AS a": {
        "postgres": "TO_REGCLASS('\"dbo.orders\"')", "oracle": "object_name = 'DBO.ORDERS'"},
    "SELECT OBJECT_ID('[a]]b].[c\"d]') AS a": {
        "postgres": "TO_REGCLASS('\"a]b\".\"c\"\"d\"')", "oracle": "owner = 'A]B' AND object_name = 'C\"D'"},
    "SELECT OBJECT_ID('[dbo].[orders]', 'U') AS a": {
        "postgres": "TO_REGCLASS('orders') AND c.relkind IN ('r', 'p')",
        "oracle": "object_name = 'ORDERS' AND object_type IN ('TABLE')"},
    "SELECT OBJECT_ID('tempdb..#t') AS a": {"postgres": "TO_REGCLASS('\"#t\"')"},
    "SELECT OBJECT_ID('master.dbo.orders') AS a": {"both": ["R25", 18, "in the database master"]},
    "SELECT OBJECT_ID('srv.probe_query.dbo.orders') AS a": {"both": ["R11", 18, "Four-part names"]},
    "SELECT OBJECT_ID('srv...orders') AS a": {"both": ["R11", 18, "Four-part names"]},
    "SELECT OBJECT_ID('pk_orders', 'PK') AS a": {"both": ["R25", 8, "OBJECT_ID of the object type PK"]},
    "SELECT OBJECT_ID('dbo.no_such_routine', 'FN') AS a": {
        "postgres": "FROM pg_catalog.pg_proc AS p WHERE p.oid = TO_REGPROC('no_such_routine') AND p.prokind = 'f' AND "
                    "NOT p.proretset )",
        "oracle": "object_type IN ('FUNCTION')"},
    "SELECT OBJECT_ID('dbo.f', 'IF') AS a": {
        "postgres": "TO_REGPROC('f') AND p.prokind = 'f' AND p.proretset )", "oracle": "object_type IN ('FUNCTION')"},
    "SELECT OBJECT_ID('dbo.f', 'TF') AS a": {
        "postgres": "TO_REGPROC('f') AND p.prokind = 'f' AND p.proretset )", "oracle": "object_type IN ('FUNCTION')"},
    "SELECT OBJECT_NAME(OBJECT_ID('dbo.p', 'P')) AS a": {
        "postgres": "CAST(p.proname AS TEXT) AS n__ FROM pg_catalog.pg_proc AS p ) AS k__ WHERE k__.i__ = ( SELECT",
        "oracle": "FROM all_objects ) k__ WHERE k__.i__ = ( SELECT MAX(object_id)"},
    "SELECT OBJECT_NAME((OBJECT_ID('dbo.f', 'FN'))) AS a": {"postgres": "AS n__ FROM pg_catalog.pg_proc AS p ) AS k__"},
    "SELECT OBJECT_NAME(OBJECT_ID('dbo.orders', 'U')) AS a": {
        "postgres": "AS n__ FROM pg_catalog.pg_class AS c ) AS k__"},
    "SELECT dbo.DB_NAME(DB_ID()) AS a": {
        "postgres": "SELECT dbo.DB_NAME( ( SELECT CAST(oid AS BIGINT) FROM pg_catalog.pg_database WHERE",
        "oracle": "SELECT dbo.DB_NAME(TO_NUMBER(SYS_CONTEXT('USERENV', 'CON_ID')))"},
    "SELECT DB_NAME(DB_ID()) AS a": {
        "postgres": "SELECT CURRENT_DATABASE() AS a", "oracle": "SELECT SYS_CONTEXT('USERENV', 'DB_NAME') AS"},
    "SELECT OBJECT_ID('dbo.orders', 'P') AS a": {
        "postgres": "p.oid = TO_REGPROC('orders') AND p.prokind = 'p'", "oracle": "object_type IN ('PROCEDURE')"},
    "SELECT OBJECT_ID('dbo.t', 'TR') AS a": {
        "postgres": ["R25", 8, "OBJECT_ID of the object type TR: this database has no lookup for it (it has FN, IF, P, "
                               "SO, TF, U, V)"]},
    "SELECT DB_ID('master') AS a": {"both": ["R25", 8, "DB_ID with an argument"]},
}


@pytest.mark.parametrize("text, target, wanted", cases(VIEWS))
def test_catalogue_view(text, target, wanted):
    check(text, target, wanted)


@pytest.mark.parametrize("text, target, wanted", cases(OBJECTS))
def test_object_id(text, target, wanted):
    check(text, target, wanted)


def test_object_id_of_an_unknown_name_folds_as_the_table_does():
    text = "SELECT OBJECT_ID('dbo.Orders') AS a FROM dbo.Orders"
    check(text, "postgres", ("TO_REGCLASS('orders')", "FROM public.Orders"), schema=None)
