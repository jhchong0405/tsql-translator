import json
from pathlib import Path

import pytest

from tsql_translator import Refused, translate, tsql_names

FIXTURE = json.loads((Path(__file__).resolve().parent / "tsql_corpus" / "schema_fixture.json").read_text(
    encoding="utf-8"))["catalogues"]
BOTH = ("oracle", "postgres")


def sql(text, target, category="query", schema=True, mode="read", **options):
    document = FIXTURE[category][target] if schema else None
    return " ".join(translate(text, target, schema=document, mode=mode, **options).sql.split())


def refusal(text, target, category="query", schema=True, mode="read", **options):
    with pytest.raises(Refused) as info:
        sql(text, target, category, schema, mode, **options)
    return info.value


MADE_REFERENCES = [
    ("SELECT * FROM (SELECT customer_id AS [%s], status, order_id FROM orders) AS s PIVOT (COUNT(order_id) FOR status "
     "IN ([NEW])) AS p", "postgres"),
    ("SELECT TOP 1 5 AS [%s] FROM orders UNION ALL SELECT 6", "oracle"),
    ("SELECT u.[%s] FROM (SELECT 1 AS [%s], 2 AS a, 3 AS b) AS s UNPIVOT (val FOR col IN (a, b)) AS u", "postgres"),
]


@pytest.mark.parametrize("name", ["pg_sleep(9)", "upper('x')", "(SELECT 1)", "1+1", "a--b", "full name", "user"])
@pytest.mark.parametrize("text, target", MADE_REFERENCES, ids=["pivot", "union branch with TOP", "unpivot"])
def test_a_name_keeps_its_quotes_or_is_refused(text, target, name):
    try:
        out = sql(text.replace("%s", name), target)
    except Refused as refused:
        assert refused.code == "R25" and "would lose its quotes" in refused.message
        return
    assert name not in out.replace('"%s"' % name, "")


@pytest.mark.parametrize("target", BOTH)
def test_a_quoted_name_of_any_text_is_a_name(target):
    out = sql("SELECT x.[upper('x')], x.[1+1] FROM (SELECT 5 AS [upper('x')], 6 AS [1+1]) AS x", target)
    assert out.count("\"upper('x')\"") == 2 and out.count('"1+1"') == 2


def test_a_link_name_is_no_user_text():
    out = sql("SELECT customer_id FROM probe_fixture.dbo.customers", "oracle", "select")
    assert "FROM PROBE_FIXTURE.CUSTOMERS@PROBE_FIXTURE CUSTOMERS" in out


def test_every_niladic_word_is_quoted_as_a_column_and_as_an_alias():
    for kind in ("column", "alias", "table_alias"):
        assert tsql_names.PG_NILADIC_WORDS <= tsql_names.WORDS[("postgres", kind)], kind
    for kind in ("column", "alias"):
        assert tsql_names.ORACLE_NILADIC_WORDS <= tsql_names.WORDS[("oracle", kind)], kind


@pytest.mark.parametrize("word", sorted(w.lower() for w in tsql_names.PG_NILADIC_WORDS))
def test_a_column_with_the_name_of_a_function_is_the_column(word):
    out = sql("SELECT [%s] AS v FROM (SELECT 1 AS [%s]) AS x WHERE [%s] = 1" % (word, word, word), "postgres",
              schema=False)
    assert out == 'SELECT "%s" AS v FROM ( SELECT 1 AS "%s" ) AS x WHERE "%s" = 1' % (word, word, word)


def test_a_filter_on_a_column_called_system_user():
    out = sql("DELETE t FROM m_target AS t JOIN (SELECT 3 AS sid, 'bob' AS [system_user]) AS s ON s.sid = t.id WHERE "
              "[system_user] = 'bob'", "postgres", "dml", mode="write")
    assert 'RTRIM("system_user")' in out and "system_user" not in out.replace('"system_user"', "")


def test_the_function_system_user_stays_a_function():
    assert "SESSION_USER" in sql("SELECT CASE WHEN SYSTEM_USER IS NULL THEN 0 ELSE 1 END AS v", "postgres")


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("word", ["left", "right", "full", "inner", "outer", "cross", "natural", "join", "using"])
def test_a_table_alias_is_no_join_word(target, word):
    out = sql("SELECT COUNT(*) AS n FROM products AS [%s] JOIN orders o ON o.customer_id = product_id" % word, target)
    assert ' "%s" JOIN ' % word in out
    out = sql("SELECT [%s].code FROM customers AS [%s] JOIN orders o ON o.customer_id = [%s].customer_id"
              % (word, word, word), target)
    assert out.count('"%s"' % word) == 3


@pytest.mark.parametrize("word", ["partition", "sample", "subpartition"])
def test_a_table_alias_is_no_clause_of_the_oracle_from(word):
    assert '"%s"' % word in sql("SELECT [%s].code FROM customers AS [%s]" % (word, word), "oracle")


SCOPES = {
    "one alias in two branches": (
        "SELECT x.[order no] FROM (SELECT order_no AS [Order No] FROM orders) AS x UNION ALL SELECT x.[order no] FROM "
        "(SELECT code AS [ORDER NO] FROM customers) AS x", ['SELECT x."Order No"', 'SELECT x."ORDER NO"'], []),
    "one alias in two CTE bodies": (
        "WITH a AS (SELECT s.[qty no] AS x FROM (SELECT 1 AS [Qty No]) AS s), b AS (SELECT s.[qty no] AS y FROM (SELECT "
        "2 AS [QTY NO]) AS s) SELECT a.x, b.y FROM a CROSS JOIN b", ['SELECT s."Qty No" AS x', 'SELECT s."QTY NO" AS y'],
        []),
    "an inner alias of the same name": (
        "SELECT t.[total qty] FROM (SELECT 1 AS [Total Qty]) AS t WHERE EXISTS (SELECT 1 FROM (SELECT 2 AS [TOTAL QTY]) "
        "AS t WHERE t.[total qty] = 2)", ['SELECT t."Total Qty"', 'WHERE t."TOTAL QTY" = 2'], []),
    "a table alias that differs in case": (
        "SELECT [c 1].code FROM customers AS [c 1] WHERE EXISTS (SELECT 1 FROM orders AS [C 1] WHERE [C 1].order_id = 1)",
        ['WHERE "C 1".'], ['SELECT "C 1"']),
    "a name without a qualifier": (
        "SELECT [total qty] FROM (SELECT 1 AS [Total Qty]) AS t WHERE EXISTS (SELECT 1 FROM (SELECT 2 AS [Other]) AS u "
        "WHERE [TOTAL QTY] = other)", ['SELECT "Total Qty"', 'WHERE "Total Qty" = '], []),
    "the ORDER BY of a set operation": (
        "SELECT t.[Total Qty] FROM (SELECT 1 AS [Total Qty]) AS t UNION ALL SELECT 2 ORDER BY [total qty]",
        ['ORDER BY "Total Qty"'], []),
    "a recursive CTE": (
        "WITH r AS (SELECT 1 AS [N 1] UNION ALL SELECT [n 1] + 1 FROM r WHERE r.[n 1] < 3) SELECT [n 1] FROM r",
        ['WHERE r."N 1" < 3', 'SELECT "N 1" FROM r'], ['"n 1"']),
    "a name through a star": (
        "SELECT c.[total qty], [ORDER NO] FROM (SELECT * FROM (SELECT 1 AS [Total Qty]) AS a CROSS JOIN (SELECT 2 AS "
        "[Order No]) AS b) AS c", ['SELECT c."Total Qty", "Order No"'], []),
    "a name through the second star": (
        "SELECT c.[total qty] FROM (SELECT b.*, a.* FROM (SELECT 1 AS [Total Qty]) AS a CROSS JOIN (SELECT 2 AS [Order "
        "No]) AS b) AS c", ['SELECT c."Total Qty"'], []),
}


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("name", SCOPES)
def test_a_reference_copies_the_definition_that_it_reads(target, name):
    text, present, absent = SCOPES[name]
    out = sql(text, target)
    assert [part for part in present if part not in out] == [] == [part for part in absent if part in out], out


def test_a_named_item_comes_before_a_star():
    text = ("SELECT c.[a b] FROM (SELECT t.*, 3 AS [A b] FROM (SELECT 1 AS k) AS t) AS c JOIN (SELECT * FROM (SELECT 2 "
            "AS [A B]) AS u) AS d ON d.[a b] = c.k")
    for target in BOTH:
        out = sql(text, target)
        assert 'SELECT c."A b"' in out and 'ON d."A B" = c.k' in out, out


PIVOTS = [
    ("SELECT c.[Paid] FROM (SELECT * FROM (SELECT customer_id, status, total_amount FROM orders) AS s PIVOT "
     "(MAX(total_amount) FOR status IN ([Paid], [New])) AS p) AS c", "SELECT c."),
    ("WITH c AS (SELECT * FROM (SELECT customer_id, status, total_amount FROM orders) AS s PIVOT (MAX(total_amount) FOR "
     "status IN ([Paid], [New])) AS p) SELECT [Paid] FROM c WHERE [Paid] > 0", ") SELECT "),
    ("SELECT [Paid] AS n FROM (SELECT status, order_id FROM orders) AS s PIVOT (COUNT(order_id) FOR status IN ([Paid])) "
     "AS p UNION ALL SELECT [New] FROM (SELECT status, order_id FROM orders) AS s PIVOT (COUNT(order_id) FOR status IN "
     "([New])) AS p", "SELECT "),
    ("SELECT c.customer_id, p.[Paid] FROM customers AS c CROSS APPLY (SELECT q.[Paid] FROM (SELECT o.status, o.order_id "
     "FROM orders AS o WHERE o.customer_id = c.customer_id) AS s PIVOT (COUNT(order_id) FOR status IN ([Paid])) AS q) "
     "AS p", ", p."),
]


@pytest.mark.parametrize("text, before", PIVOTS, ids=["derived star", "CTE star", "union of two pivots", "APPLY"])
def test_a_pivot_column_has_one_spelling_on_postgres(text, before):
    out = sql(text, "postgres")
    assert 'AS "Paid"' in out and before + '"Paid"' in out and "Paid" not in out.replace('"Paid"', ""), out


GROUPED = {
    "derived table": "SELECT city, COUNT(*) AS n FROM (SELECT city FROM customers) AS d GROUP BY ROLLUP(city) ORDER BY city",
    "CTE": "WITH d AS (SELECT city FROM customers) SELECT city, COUNT(*) AS n FROM d GROUP BY ROLLUP(city) ORDER BY city",
    "set operation": "SELECT city, COUNT(*) AS n FROM (SELECT o.city FROM customers AS o UNION ALL SELECT o.city FROM "
                     "customers AS o) AS d GROUP BY ROLLUP(city) ORDER BY city",
    "expression": "SELECT city FROM (SELECT city FROM customers) AS d GROUP BY city ORDER BY LEN(city)",
    "VALUES": "SELECT city, COUNT(*) AS n FROM (VALUES ('a', 1), ('A ', 2)) AS d(city, k) GROUP BY ROLLUP(city) ORDER "
              "BY city",
}


@pytest.mark.parametrize("name", GROUPED)
def test_an_oracle_order_by_reads_the_source_of_its_own_query(name):
    order = sql(GROUPED[name], "oracle", schema=name != "VALUES").rpartition(" ORDER BY ")[2].lower()
    assert "min(d.city)" in order and "customers." not in order, order


def test_an_oracle_order_by_name_of_two_sources_is_refused():
    refused = refusal("SELECT c.name AS [NAME] FROM customers c JOIN products p ON p.product_id = c.customer_id ORDER BY "
                      "name + 'x'", "oracle")
    assert refused.code == "R25" and "write the table name before it" in refused.message


WRITES = [
    ("MERGE m_target AS t USING (SELECT [Id], [Qty] FROM m_source) AS s ON t.id = s.[Id] WHEN MATCHED THEN UPDATE SET "
     "qty = s.[Qty];", BOTH, ["s.id", "s.qty"]),
    ("MERGE m_target AS t USING (SELECT [id], [qty] FROM m_source) AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET "
     "qty = s.qty;", BOTH, ["s.id", "s.qty"]),
    ("WITH s AS (SELECT [Id], [Qty] FROM m_source) MERGE m_target AS t USING s ON t.id = s.[Id] WHEN MATCHED THEN "
     "UPDATE SET qty = s.[Qty];", ("postgres",), ["s.id", "s.qty"]),
    ("DELETE [t] FROM [m_target] AS [t] JOIN (SELECT [Id], [Qty] FROM [m_source]) AS [Src] ON [Src].[Id] = [t].[Id] "
     "WHERE [Src].[Qty] > 1", BOTH, ["src.id", "src.qty"]),
]


@pytest.mark.parametrize("text, targets, references", WRITES, ids=["MERGE", "MERGE lower case", "MERGE from a CTE",
                                                                 "DELETE"])
def test_a_write_reads_the_columns_of_a_derived_table(text, targets, references):
    for target in targets:
        out = sql(text, target, "dml", mode="write")
        assert '"' not in out and all(reference in out.lower() for reference in references), out


ALIASES = [
    ("SELECT c.code, [LastOrder].n FROM customers AS c CROSS APPLY (SELECT MAX(o.order_id) AS n FROM orders AS o WHERE "
     "o.customer_id = c.customer_id) AS [LastOrder]", BOTH, "LastOrder", 2),
    ("SELECT c.code, newest.n FROM customers AS c OUTER APPLY (SELECT MAX(o.order_id) AS n FROM orders AS o WHERE "
     "o.customer_id = c.customer_id) AS [NEWEST]", BOTH, "NEWEST", 2),
    ("SELECT c.code, [Last Order].n FROM customers AS c CROSS APPLY (SELECT MAX(o.order_id) AS n FROM orders AS o WHERE "
     "o.customer_id = c.customer_id) AS [last order]", BOTH, '"last order"', 2),
    ("SELECT [Part].value FROM STRING_SPLIT('b,a,c', ',') AS [Part]", BOTH, "Part", 2),
    ("SELECT v.k, [Part].value FROM (VALUES (1, 'x,y')) AS v(k, t) CROSS APPLY STRING_SPLIT(v.t, ',') AS [Part]", BOTH,
     "Part", 2),
    ("SELECT [only].id FROM (VALUES (1)) AS [only](id)", ("postgres",), '"only"', 2),
    ("SELECT v.id, v.limit, offset FROM (VALUES (1, 100, 5)) AS v(id, limit, offset)", ("postgres",), '"limit"', 2),
    ("SELECT x.limit FROM (VALUES (1), (2)) AS b(k) CROSS APPLY (SELECT b.k + 10) AS x(limit)", ("postgres",), '"limit"',
     2),
    ("SELECT v.price FROM (VALUES (1, 2)) AS v([Price], qty)", ("postgres",), '"Price"', 2),
    ("SELECT v.[date], v.size FROM (VALUES (1, 2)) AS v([date], size)", ("oracle",), '"date"', 2),
]


@pytest.mark.parametrize("text, targets, name, count", ALIASES)
def test_an_alias_and_its_references_have_one_spelling(text, targets, name, count):
    for target in targets:
        out = sql(text, target)
        assert out.count(name) == count and out.count(name.strip('"')) == count, out


BESIDE = {
    "one table": ("SELECT *, 1 AS a FROM orders", "SELECT ORDERS.*, 1 AS"),
    "the star last": ("SELECT 1 AS a, * FROM orders AS o", 'SELECT 1 AS "a", o.* FROM'),
    "one item for each source": (
        "SELECT *, 1 AS a FROM orders AS o JOIN customers AS c ON c.customer_id = o.customer_id CROSS APPLY (SELECT 1 AS "
        "b) AS x", "SELECT o.*, c.*, x.*, 1 AS"),
    "a join in parentheses": (
        "SELECT *, 1 AS a FROM (orders AS o JOIN customers AS c ON c.customer_id = o.customer_id)",
        "SELECT o.*, c.*, 1 AS"),
    "an alias with a blank": ("SELECT *, 1 AS a FROM orders AS [order x]", 'SELECT "order x".*, 1 AS'),
    "ROW_NUMBER in a derived table": (
        "SELECT t.order_id FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY order_id DESC) AS rn FROM "
        "orders) AS t WHERE t.rn = 1", "SELECT ORDERS.*, ROW_NUMBER() OVER"),
    "a CTE": ("WITH c AS (SELECT *, 1 AS a FROM orders) SELECT * FROM c", "SELECT ORDERS.*, 1 AS a FROM ORDERS ) SELECT * "
              "FROM c"),
    "EXISTS": ("SELECT o.order_id FROM orders AS o WHERE NOT EXISTS (SELECT *, 1 AS x FROM order_lines AS l WHERE "
               "l.order_id = o.order_id)", "SELECT l.*, 1 AS x FROM"),
}


@pytest.mark.parametrize("schema", [True, False], ids=["schema", "no schema"])
@pytest.mark.parametrize("name", BESIDE)
def test_oracle_has_a_qualified_star_beside_another_item(name, schema):
    text, part = BESIDE[name]
    out = sql(text, "oracle", schema=schema)
    assert (part if schema else part.replace("ORDERS", "orders")) in out, out


@pytest.mark.parametrize("text", ["SELECT * FROM orders", "SELECT COUNT(*) AS n, 1 AS a FROM orders",
                                  "SELECT o.* FROM orders AS o JOIN customers AS c ON c.customer_id = o.customer_id"])
def test_oracle_keeps_a_star_alone(text):
    assert ".*" not in sql(text, "oracle").replace("o.*", "")


def test_oracle_writes_a_star_beside_an_item_in_each_statement_form():
    assert "SELECT M_SOURCE.*, 1 AS" in sql("SELECT *, 1 AS flag INTO new_t FROM m_source", "oracle", "dml", mode="write")
    out = sql("INSERT INTO m_target (id, val, qty) SELECT *, 5 AS q FROM (SELECT id, val FROM m_source) AS s", "oracle",
              "dml", mode="write")
    assert "SELECT s.ID, s.VAL, 5 AS q FROM" in out, out


def test_a_star_over_a_source_without_a_name_is_refused():
    refused = refusal("SELECT *, 1 AS a FROM STRING_SPLIT('a,b', ',')", "oracle")
    assert refused.code == "R25" and "give each table an alias" in refused.message and refused.column == 8
    assert "SELECT *, 1 AS a FROM" in sql("SELECT *, 1 AS a FROM STRING_SPLIT('a,b', ',')", "postgres")


@pytest.mark.parametrize("target", BOTH)
def test_a_star_of_a_table_with_its_owner_has_the_name_of_the_table(target):
    out = sql("SELECT dbo.customers.*, dbo.orders.order_id FROM dbo.customers INNER JOIN dbo.orders ON "
              "dbo.customers.customer_id = dbo.orders.customer_id", target).lower()
    assert out.startswith("select customers.*, orders.order_id from ") and "dbo" not in out, out


def _odoo_column(name, dtype, nullable=True, **field):
    column = {"name": name, "type": dtype, "not_null": not nullable}
    return dict(column, field=field) if field else column


ODOO = {"target": "postgres", "home": "public", "tables": [
    {"name": "product_template", "columns": [
        _odoo_column("id", "integer", False), _odoo_column("name", "jsonb", False, ttype="char", translate=True),
        _odoo_column("descr", "jsonb", ttype="text", translate=True),
        _odoo_column("price", "jsonb", ttype="float", company_dependent=True), _odoo_column("props", "jsonb", ttype="json")]},
    {"name": "src", "columns": [
        _odoo_column("id", "integer", False), _odoo_column("name", "character varying(80)"),
        _odoo_column("p", "numeric(12,2)")]}]}


def odoo(text, mode="read", document=ODOO, **options):
    return translate(text, "postgres", schema=document, mode=mode, profile="odoo", **options)


def odoo_sql(text, mode="read", **options):
    return " ".join(odoo(text, mode, **options).sql.split())


def shown(qualifier):
    return ("{0}.id, ( {0}.name ->> 'en_US' ) AS name, ( {0}.descr ->> 'en_US' ) AS descr, CAST({0}.price ->> '1' AS "
            "DECIMAL) AS price, CAST({0}.props AS TEXT) AS props").format(qualifier)


STARS = {
    "a derived table": ("SELECT p.*, x.id AS xid FROM product_template AS p JOIN (SELECT id FROM src) AS x ON x.id = p.id",
                        shown("p") + ", x.id AS xid FROM"),
    "APPLY": ("SELECT p.* FROM product_template AS p CROSS APPLY (SELECT 1 AS k) AS a", shown("p") + " FROM"),
    "VALUES": ("SELECT * FROM product_template AS p JOIN (VALUES (1), (2)) AS v(k) ON v.k = p.id",
               shown("p") + ", v.* FROM"),
    "a derived table first": ("SELECT * FROM (SELECT 1 AS k) AS x, product_template AS p", "x.*, " + shown("p") + " FROM"),
    "a CTE": ("WITH c AS (SELECT id AS cid FROM src) SELECT * FROM product_template AS p JOIN c ON c.cid = p.id",
              shown("p") + ", c.* FROM"),
    "a table that the schema does not hold": (
        "SELECT * FROM product_template AS p JOIN other_t AS u ON u.id = p.id", shown("p") + ", u.* FROM"),
    "a PIVOT": ("SELECT * FROM src PIVOT (MAX(p) FOR id IN ([1], [2])) AS q CROSS JOIN product_template AS t",
                "q.*, " + shown("t") + " FROM"),
    "an alias that is a word of the target": (
        "SELECT * FROM product_template AS [left] CROSS JOIN (SELECT 1 AS k) AS x", shown('"left"') + ", x.* FROM"),
}


@pytest.mark.parametrize("name", STARS)
def test_a_star_shows_the_odoo_values_beside_any_source(name):
    text, part = STARS[name]
    done = odoo(text)
    assert "SELECT " + part in " ".join(done.sql.split()), done.sql
    assert {"W12", "W13"} <= {warning.code for warning in done.warnings}


@pytest.mark.parametrize("clause, cell", [
    ("SUM(price) FOR name IN ([a])", "SUM(CASE WHEN UPPER(RTRIM(name)) = 'A' THEN price END) AS \"a\""),
    ("COUNT(props) FOR id IN ([1])", "COUNT(CASE WHEN id = 1 THEN props END) AS \"1\"")])
def test_a_pivot_over_an_odoo_table_reads_its_values(clause, cell):
    out = odoo_sql("SELECT q.* FROM product_template PIVOT (%s) AS q" % clause)
    assert "FROM ( SELECT %s FROM product_template )" % shown("product_template").replace("product_template.", "") in out
    assert cell in out and "GROUP BY" in out


def test_a_star_over_odoo_values_and_a_source_without_a_name_is_refused():
    with pytest.raises(Refused) as info:
        odoo("SELECT * FROM product_template AS p CROSS JOIN STRING_SPLIT('a,b', ',')")
    assert info.value.code == "R25" and "give each table an alias" in info.value.message
    assert "SELECT * FROM src AS s CROSS JOIN" in odoo_sql("SELECT * FROM src AS s CROSS JOIN STRING_SPLIT('a,b', ',')")


def test_a_cte_with_the_name_of_an_odoo_table_keeps_its_star():
    assert odoo_sql("WITH product_template AS (SELECT 1 AS id) SELECT * FROM product_template").endswith(
        "SELECT * FROM product_template")


HIDDEN = [
    ("select", "WITH orders AS (SELECT 1 AS order_id) SELECT COUNT(*) AS n FROM dbo.orders",
     'WITH orders_cte AS ( SELECT 1 AS order_id FROM DUAL ) SELECT COUNT(*) AS "n" FROM ORDERS'),
    ("select", "WITH orders AS (SELECT 1002 AS order_id) SELECT d.order_id, d.status FROM dbo.orders AS d JOIN orders AS c "
               "ON c.order_id = d.order_id",
     "SELECT d.ORDER_ID, d.STATUS FROM ORDERS d JOIN orders_cte c ON c.order_id = d.ORDER_ID"),
    ("select", "WITH customers AS (SELECT 1 AS customer_id) SELECT COUNT(*) AS n FROM probe_select.dbo.customers",
     'WITH customers_cte AS ( SELECT 1 AS customer_id FROM DUAL ) SELECT COUNT(*) AS "n" FROM CUSTOMERS'),
    ("select", "WITH customers AS (SELECT 1 AS customer_id) SELECT COUNT(*) AS n FROM probe_select..customers",
     'WITH customers_cte AS ( SELECT 1 AS customer_id FROM DUAL ) SELECT COUNT(*) AS "n" FROM CUSTOMERS'),
    ("select", "WITH orders AS (SELECT order_id FROM dbo.orders WHERE order_id < 1004) SELECT COUNT(*) AS n FROM orders",
     'WITH orders_cte AS ( SELECT ORDER_ID FROM ORDERS WHERE ORDER_ID < 1004 ) SELECT COUNT(*) AS "n" FROM orders_cte '
     'orders'),
    ("query", "WITH a AS (SELECT COUNT(*) AS k FROM dbo.orders), orders AS (SELECT 1 AS order_id) SELECT a.k FROM a CROSS "
              "JOIN orders",
     "WITH a AS ( SELECT COUNT(*) AS k FROM ORDERS ), orders_cte AS ( SELECT 1 AS order_id FROM DUAL ) SELECT a.k FROM a "
     "CROSS JOIN orders_cte orders"),
    ("select", "WITH a AS (SELECT WidgetId FROM Widgets), widgets AS (SELECT 1 AS x) SELECT WidgetId FROM a ORDER BY WidgetId",
     "WITH a AS ( SELECT WIDGETID FROM WIDGETS ), widgets_cte AS ( SELECT 1 AS x FROM DUAL ) SELECT WIDGETID FROM a"),
    ("query", "WITH a AS (SELECT order_id FROM orders), orders AS (SELECT 1 AS x) SELECT TOP 1 order_id FROM a ORDER BY "
              "order_id", "WITH a AS ( SELECT ORDER_ID FROM ORDERS ), orders_cte AS ( SELECT 1 AS x FROM DUAL )"),
    ("query", "WITH c AS (SELECT 1 AS k), orders AS (SELECT 1 AS order_id) SELECT (SELECT COUNT(*) FROM dbo.orders) AS n",
     "FROM DUAL ), orders_cte AS ( SELECT 1 AS order_id FROM DUAL ) SELECT ( SELECT COUNT(*) FROM ORDERS )"),
    ("query", "WITH orders AS (SELECT 1 AS order_id), orders_cte AS (SELECT 2 AS order_id) SELECT orders.order_id, "
              "orders_cte.order_id FROM orders CROSS JOIN orders_cte CROSS JOIN dbo.orders AS o",
     "SELECT orders.order_id, orders_cte.order_id FROM orders_cte_ orders CROSS JOIN orders_cte CROSS JOIN ORDERS o"),
    ("query", "WITH customers AS (SELECT customer_id FROM dbo.customers WHERE customer_id = 1 UNION ALL SELECT "
              "customers.customer_id FROM customers WHERE customers.customer_id > 5) SELECT customers.customer_id FROM "
              "customers", "UNION ALL SELECT customers.customer_id FROM customers_cte customers WHERE customers.customer_id "
                           "> 5 ) SELECT customers.customer_id FROM customers_cte customers"),
    ("query", "WITH dual AS (SELECT code FROM customers) SELECT 5 AS v, (SELECT COUNT(*) FROM dual) AS n",
     'WITH dual_cte AS ( SELECT CODE FROM CUSTOMERS ) SELECT 5 AS "v", ( SELECT COUNT(*) FROM dual_cte dual ) AS "n" FROM '
     'DUAL'),
]


@pytest.mark.parametrize("category, text, part", HIDDEN)
def test_oracle_gives_a_cte_that_hides_a_table_another_name(category, text, part):
    out = sql(text, "oracle", category)
    assert part.lower() in out.lower() and "PROBE_" not in out, out


@pytest.mark.parametrize("category, text", [(category, text) for category, text, _ in HIDDEN if "dual" not in text])
def test_postgres_reads_a_table_behind_a_cte_by_its_owner(category, text):
    out = sql(text, "postgres", category)
    assert "FROM public." in out or "JOIN public." in out, out
    assert "_cte" in text or "_cte" not in out, out


@pytest.mark.parametrize("text", [
    "WITH c AS (SELECT 1 AS k) SELECT COUNT(*) AS n FROM dbo.orders CROSS JOIN c",
    "WITH m_target AS (SELECT 1 AS k) SELECT COUNT(*) AS n FROM m_target",
    "SELECT COUNT(*) AS n FROM dbo.orders"])
def test_a_cte_that_hides_no_table_keeps_its_name(text):
    out = sql(text, "oracle")
    assert "_cte" not in out and "PROBE_QUERY" not in out


@pytest.mark.parametrize("target", ["oracle", "postgres"])
@pytest.mark.parametrize("text", [
    "SELECT dbo.order_lines.* FROM dbo.order_lines AS l WHERE l.order_id = 1003 ORDER BY l.line_no",
    "SELECT order_lines.* FROM order_lines l CROSS JOIN orders o",
    "SELECT o.order_id FROM orders o WHERE EXISTS (SELECT z.* FROM order_lines l)"])
def test_a_star_of_a_name_that_the_query_does_not_have_is_refused(text, target):
    with pytest.raises(Refused, match="Msg 107") as info:
        sql(text, target)
    assert info.value.code == "R25"


@pytest.mark.parametrize("text, part", [
    ("SELECT dbo.order_lines.* FROM dbo.order_lines WHERE order_id = 1003", "SELECT ORDER_LINES.* FROM"),
    ("SELECT L.*, orders.* FROM dbo.order_lines AS l CROSS JOIN orders", "SELECT l.*, ORDERS.* FROM"),
    ("SELECT q.* FROM (SELECT o.* FROM orders o) q", "SELECT q.* FROM ( SELECT o.* FROM"),
    ("SELECT o.order_id FROM orders o WHERE EXISTS (SELECT o.* FROM order_lines l)", "SELECT o.* FROM ORDER_LINES"),
    ("SELECT p.* FROM (SELECT city, customer_id FROM customers) s PIVOT (COUNT(customer_id) FOR city IN ([A])) p",
     "SELECT p.* FROM")])
def test_a_star_of_a_name_of_the_query_translates(text, part):
    assert part.lower() in sql(text, "oracle").lower() and part.lower() in sql(text, "postgres").lower().replace(
        "public.", ""), text


@pytest.mark.parametrize("name, short", [("t" * 128, "t" * 110), ("[%s]" % ("\u00e9" * 63), '"%s' % ("\u00e9" * 55))])
def test_the_new_name_of_a_cte_keeps_to_the_length_of_an_oracle_name(name, short):
    out = sql("WITH {0} AS (SELECT 1 AS id) SELECT COUNT(*) AS n FROM dbo.{0}".format(name), "oracle", schema=False)
    assert "WITH %s_cte" % short in out and 'FROM %s' % name.replace("[", '"').replace("]", '"') in out


def test_a_cte_hides_a_table_also_without_a_schema():
    text = "WITH orders AS (SELECT id FROM dbo.orders) SELECT orders.id FROM orders"
    assert sql(text, "oracle", schema=False) == \
        "WITH orders_cte AS ( SELECT id FROM orders ) SELECT orders.id FROM orders_cte orders"
    assert "FROM public.orders" in sql(text, "postgres", schema=False)


def test_a_table_that_is_not_there_stays_a_table_behind_a_later_cte():
    text = "WITH a AS (SELECT b.v FROM b), b AS (SELECT 1 AS v) SELECT v FROM a"
    assert sql(text, "oracle") == "WITH a AS ( SELECT b.v FROM b ), b_cte AS ( SELECT 1 AS v FROM DUAL ) SELECT v FROM a"
    assert "FROM public.b )" in sql(text, "postgres")


def test_a_hidden_synonym_reads_its_table_on_oracle():
    document = {"kind": "oracle", "home": "ORCL", "account": "APP", "objects": [
        {"db": "ORCL", "owner": "STOCK", "name": "PARTS", "columns": [{"name": "ID", "data_type": "NUMBER",
                                                                       "precision": 10, "scale": 0}]}],
        "synonyms": [{"db": "ORCL", "owner": "APP", "name": "ITEMS", "target": "ORCL:STOCK.PARTS"}]}
    text = "WITH items AS (SELECT 1 AS id) SELECT items.id FROM dbo.items WHERE items.id > 1"
    out = " ".join(translate(text, "oracle", schema=document).sql.split())
    assert out == ("WITH items_cte AS ( SELECT 1 AS id FROM DUAL ) SELECT ITEMS.ID FROM ITEMS WHERE ITEMS.ID > 1"), out


def _numbers(owner, name, column, db="ORCL"):
    return {"db": db, "owner": owner, "name": name, "columns": [{"name": column, "data_type": "NUMBER(9)"}]}


STOCK = {"kind": "oracle", "home": "ORCL", "account": "APP", "links": {"ARCHIVE": "ARCHIVE"}, "objects": [
    _numbers("STOCK", "PARTS", "ID"), _numbers("Depot", "BINS", "ID"), _numbers("APP", "ORDERS", "ORDER_ID"),
    *(_numbers("ARCHIVE", name, "ID", "ARCHIVE") for name in ("LEFT", "OUTER", "CROSS", "OLD PARTS", "SHELVES"))],
    "synonyms": [{"db": "ORCL", "owner": "APP", "name": "RIGHT", "target": "ORCL:STOCK.PARTS"},
                 {"db": "ORCL", "owner": "APP", "name": "ITEMS", "target": "ORCL:STOCK.PARTS"},
                 {"db": "ORCL", "owner": "APP", "name": "FAR", "target": "ARCHIVE:ARCHIVE.SHELVES"}]}


def stock(text):
    return " ".join(translate(text, "oracle", schema=STOCK).sql.split())


@pytest.mark.parametrize("text, part", [
    ("WITH [right] AS (SELECT COUNT(*) AS id FROM dbo.[right] JOIN orders o ON o.order_id = 1) SELECT id FROM [right]",
     'SELECT id FROM right_cte "right"'),
    ("SELECT COUNT(*) AS n FROM archive.dbo.[left] JOIN orders o ON o.order_id = 1",
     'FROM ARCHIVE.LEFT@ARCHIVE "LEFT" JOIN ORDERS o ON'),
    ("SELECT [outer].id FROM archive.dbo.[outer] JOIN orders o ON o.order_id = [outer].id",
     'SELECT "OUTER".ID FROM ARCHIVE.OUTER@ARCHIVE "OUTER" JOIN ORDERS o ON o.ORDER_ID = "OUTER".ID'),
    ("SELECT *, 1 AS a FROM archive.dbo.[cross]", 'SELECT "CROSS".*, 1 AS "a" FROM ARCHIVE.CROSS@ARCHIVE "CROSS"'),
    ("SELECT [old parts].id FROM archive.dbo.[old parts]",
     'SELECT "OLD PARTS".ID FROM ARCHIVE."OLD PARTS"@ARCHIVE "OLD PARTS"'),
    ("SELECT shelves.id FROM archive.dbo.shelves", "SELECT SHELVES.ID FROM ARCHIVE.SHELVES@ARCHIVE SHELVES"),
])
def test_an_alias_that_the_rename_adds_is_no_join_word(text, part):
    assert part in stock(text), stock(text)


@pytest.mark.parametrize("name, owner, table", [("items", "STOCK", "PARTS"), ("dbo.items", "STOCK", "PARTS"),
                                                ("stock.parts", "STOCK", "PARTS"), ("depot.bins", "Depot", "BINS"),
                                                ("nowhere.bins", "NOWHERE", "BINS")])
def test_object_id_reads_the_owner_of_the_table(name, owner, table):
    for kind in ("", ", 'U'"):
        out = stock("SELECT OBJECT_ID('%s'%s) AS v" % (name, kind))
        assert "owner = '%s' AND object_name = '%s'" % (owner, table) in out and "CURRENT_SCHEMA" not in out, out
    assert "owner = SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA') AND object_name = 'ORDERS'" in stock(
        "SELECT OBJECT_ID('orders') AS v")


def test_object_id_of_a_synonym_of_a_linked_table_is_refused():
    with pytest.raises(Refused) as info:
        stock("SELECT OBJECT_ID('far') AS v")
    assert info.value.code == "R25" and "in the database ARCHIVE" in info.value.message


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text, part", [
    ("(SELECT 1 AS [Mixed] UNION ALL SELECT 2)", 'AS "Mixed"'),
    ("(SELECT 1 AS [Mixed] UNION ALL SELECT 2) INTERSECT SELECT 1", 'AS "Mixed"'),
    ("((SELECT 1 AS [Mixed] EXCEPT SELECT 2) UNION SELECT 3) UNION ALL SELECT 4 ORDER BY mixed", 'ORDER BY "Mixed"'),
])
def test_the_header_of_a_set_operation_in_parentheses(text, part, target):
    assert part in sql(text, target, schema=False)


@pytest.mark.parametrize("target", BOTH)
def test_an_order_by_name_of_two_columns_is_refused_behind_parentheses(target):
    refused = refusal("(SELECT 1 AS [a], 2 AS [a] UNION ALL SELECT 2, 3) UNION ALL SELECT 3, 4 ORDER BY a", target,
                      schema=False)
    assert refused.code == "R49" and "Ambiguous column name 'a'" in refused.message


DELETES = [
    ("DELETE m_target FROM m_source AS s JOIN (SELECT id, qty AS [Max Qty] FROM m_source) AS [My Join] ON [My Join].id "
     "= s.id WHERE m_target.id = [my join].id AND [my join].[max qty] > 0",
     ['"My Join".id', '"My Join"."Max Qty" > 0']),
    ("DELETE m_target FROM m_source AS s LEFT JOIN m_source AS [My S] ON [my s].id = s.id WHERE m_target.id = "
     "[MY S].id",
     ['ON "My S".id = s.id', 'm_target.id = "My S".id']),
    ("DELETE m_target FROM m_source AS s JOIN (SELECT id AS k, qty AS [Max Qty] FROM m_source) AS x ON x.k = s.id "
     "WHERE m_target.id = s.id AND [max qty] > 0", ['AND "Max Qty" > 0']),
    ("DELETE t FROM m_target AS t JOIN (m_source AS [A A] LEFT JOIN m_source AS [B B] ON [a a].id = [b b].id) ON "
     "[a a].id = t.id WHERE [b b].id > 0", ['"A A".id = "B B".id', '"A A".id = t.id', '"B B".id > 0']),
]


@pytest.mark.parametrize("text, parts", DELETES, ids=["derived table", "table", "bare name", "join in parentheses"])
def test_a_delete_finds_the_names_of_each_joined_source(text, parts):
    for target in BOTH:
        out = sql(text, target, "dml", mode="write")
        assert [part for part in parts if part.lower() not in out.lower()] == [], out
        assert '"my' not in out and '"max' not in out and '"a a' not in out and '"b b' not in out, out


TWO_TABLES = [
    "SELECT COUNT(*) AS n FROM dbo.customers WHERE NOT EXISTS (SELECT 1 FROM audit.customers WHERE "
    "audit.customers.customer_id = dbo.customers.customer_id)",
    "SELECT COUNT(*) AS n FROM dbo.customers WHERE NOT EXISTS (SELECT 1 FROM audit.customers WHERE customers.customer_id "
    "= dbo.customers.customer_id)",
    "SELECT audit.customers.customer_id FROM dbo.customers JOIN audit.customers ON audit.customers.customer_id = "
    "dbo.customers.customer_id",
    "SELECT dbo.customers.customer_id FROM dbo.customers WHERE EXISTS (SELECT dbo.customers.* FROM audit.orders AS "
    "customers)",
]


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text", TWO_TABLES)
def test_two_tables_of_one_name_need_an_alias(text, target):
    refused = refusal(text, target, "select")
    assert refused.code == "R25" and "give each of them an alias" in refused.message and refused.column > 1


def test_a_table_of_a_linked_database_needs_an_alias_beside_its_namesake():
    text = ("SELECT COUNT(*) AS n FROM probe_select.dbo.customers WHERE EXISTS (SELECT 1 FROM probe_fixture.dbo.customers "
            "WHERE probe_fixture.dbo.customers.customer_id = probe_select.dbo.customers.customer_id)")
    assert "give each of them an alias" in refusal(text, "oracle", "select").message
    assert refusal(text, "postgres", "select").code == "R12"


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text, part", [
    ("SELECT COUNT(*) AS n FROM dbo.customers WHERE NOT EXISTS (SELECT 1 FROM audit.customers AS a WHERE a.customer_id = "
     "dbo.customers.customer_id)", "a.customer_id = customers.customer_id"),
    ("SELECT COUNT(*) AS n FROM dbo.customers WHERE EXISTS (SELECT 1 FROM dbo.customers WHERE dbo.customers.customer_id "
     "= 1)", "where customers.customer_id = 1"),
    ("SELECT dbo.customers.code FROM dbo.customers", "select customers.code from"),
])
def test_an_owner_before_a_column_goes_when_the_name_is_clear(text, part, target):
    assert part in sql(text, target, "select").lower()


QUOTED = [
    ("CREATE TABLE [a'b\"c] ([c\"d] int NOT NULL, [e] int, CONSTRAINT [p\"k] PRIMARY KEY ([c\"d]))", "write",
     ['"a\'b\'c"', '"c\'d" NUMBER', 'CONSTRAINT "p\'k" PRIMARY KEY ("c\'d")']),
    ("ALTER TABLE products ADD [c\"d] int", "write", ['ADD "c\'d"']),
    ("CREATE INDEX [i\"x] ON t_alt ([v])", "write", ['CREATE INDEX "i\'x" ON']),
    ("SELECT NEXT VALUE FOR dbo.[s\"x] AS v", "read", ['"s\'x".NEXTVAL']),
    ("SELECT dbo.[f\"x](1) AS v", "read", ['"f\'x"(1)']),
    ("SELECT [c\"d] AS [e\"f] FROM (SELECT 1 AS [c\"d]) AS [t\"u]", "read", ['SELECT "c\'d" AS "e\'f"', '"t\'u"']),
    ("SELECT x.[a\"b] FROM customers CROSS APPLY (SELECT 1) AS x([a\"b])", "read", ['x."a\'b"', 'AS "a\'b"']),
]


@pytest.mark.parametrize("text, mode, parts", QUOTED)
def test_an_oracle_name_holds_no_double_quote(text, mode, parts):
    document = FIXTURE["dml"]["oracle"]
    done = translate(text, "oracle", schema=document, mode=mode)
    out = " ".join(done.sql.split())
    assert all(part in out for part in parts) and '""' not in out, out
    assert [warning.code for warning in done.warnings].count("W20") == 1
    assert '""' in translate(text, "postgres", schema=FIXTURE["dml"]["postgres"], mode=mode).sql


@pytest.mark.parametrize("text", ["SELECT x.[a\"b], x.[a'b] FROM (SELECT 1 AS [a\"b], 2 AS [a'b]) AS x",
                                  "SELECT x.[a\"b] FROM (SELECT 1 AS [a\"b], 2 AS [A'B]) AS x"])
def test_two_names_that_oracle_cannot_tell_apart_are_refused(text):
    refused = refusal(text, "oracle", schema=False)
    assert refused.code == "R25" and "give one of them another name" in refused.message
    assert '"a""b"' in sql(text, "postgres", schema=False)


@pytest.mark.parametrize("text", ["CREATE TABLE t9 ([%s] int)", "ALTER TABLE t_alt ADD [%s] int",
                                  "CREATE INDEX [%s] ON t_alt (v)"])
@pytest.mark.parametrize("name, cut", [("n" * 63, False), ("n" * 64, True), ("\u00e9" * 32, True)])
def test_a_long_postgres_name_has_a_warning_in_a_definition(text, name, cut):
    done = translate(text % name, "postgres", schema=FIXTURE["dml"]["postgres"], mode="write")
    assert ("W20" in [warning.code for warning in done.warnings]) is cut


def test_an_odoo_insert_has_no_limit_of_branches():
    text = "INSERT INTO product_template (id, name) SELECT 0, 'a0'" + "".join(
        " UNION ALL SELECT %d, 'a%d'" % (i, i) for i in range(1, 1000))
    out = odoo_sql(text, "write")
    assert out.count("JSONB_BUILD_OBJECT('en_US', 'a") == 1000


def test_an_odoo_insert_without_a_column_list_skips_the_identity():
    columns = [dict(_odoo_column("id", "integer", False), identity=True)] + ODOO["tables"][0]["columns"][1:]
    document = dict(ODOO, tables=[dict(ODOO["tables"][0], columns=columns)])
    with pytest.raises(Refused) as info:
        odoo("INSERT INTO product_template VALUES ('x', 'y', 2, NULL)", "write", document)
    assert info.value.code == "R46" and "Column props " in info.value.message
    document["tables"][0]["columns"].pop()
    with pytest.raises(Refused) as info:
        odoo("INSERT INTO product_template VALUES (1, 'x', 'y', 2)", "write", document)
    assert info.value.code == "R25" and "without its identity column id" in info.value.message
    out = odoo_sql("INSERT INTO product_template VALUES ('x', 'y', 2)", "write", document=document)
    assert out == "INSERT INTO product_template ( name, descr, price ) VALUES ( JSONB_BUILD_OBJECT('en_US', 'x'), " \
                  "JSONB_BUILD_OBJECT('en_US', 'y'), JSONB_BUILD_OBJECT('1', 2) )", out


def test_a_merge_insert_without_a_column_list_packs_each_value():
    document = dict(ODOO, tables=[dict(ODOO["tables"][0], columns=ODOO["tables"][0]["columns"][:4]), ODOO["tables"][1]])
    out = odoo_sql("MERGE product_template AS t USING src AS s ON t.id = s.id WHEN NOT MATCHED THEN INSERT VALUES (s.id, "
                   "'x', s.name, s.p);", "write", document=document)
    assert "VALUES ( s.id, JSONB_BUILD_OBJECT('en_US', 'x'), JSONB_BUILD_OBJECT('en_US', CAST(s.name AS TEXT)), " \
           "JSONB_BUILD_OBJECT('1', s.p) )" in out, out


READS = [
    ("DELETE FROM product_template OUTPUT deleted.name WHERE id = 1", "write", "RETURNING ( name ->> 'en_US' ) AS name"),
    ("DELETE FROM product_template OUTPUT deleted.name + 'x' AS n, deleted.price WHERE id = 1", "write",
     "RETURNING ( name ->> 'en_US' ) || 'x' AS n, CAST(price ->> '1' AS DECIMAL) AS price"),
    ("DELETE FROM product_template OUTPUT deleted.* WHERE id = 1", "write",
     "RETURNING id, ( name ->> 'en_US' ) AS name, ( descr ->> 'en_US' ) AS descr, CAST(price ->> '1' AS DECIMAL) AS price, "
     "CAST(props AS TEXT) AS props"),
    ("UPDATE product_template SET name = 'b' OUTPUT inserted.name WHERE id = 1", "write",
     "RETURNING ( name ->> 'en_US' ) AS name"),
    ("UPDATE product_template SET name = 'b' OUTPUT deleted.name WHERE id = 1", "write",
     "RETURNING ( o_.name ->> 'en_US' ) AS name"),
    ("UPDATE product_template SET name = 'b' OUTPUT inserted.name, deleted.name AS was WHERE id = 1", "write",
     "RETURNING ( n_.name ->> 'en_US' ) AS name, ( o_.name ->> 'en_US' ) AS was"),
    ("INSERT INTO product_template (id, name) OUTPUT inserted.id, inserted.name VALUES (1, 'x')", "write",
     "RETURNING id, ( name ->> 'en_US' ) AS name"),
    ("SELECT id FROM product_template WHERE EXISTS (SELECT 1 FROM src AS s WHERE s.id = 1 AND descr IS NOT NULL)", "read",
     "NOT ( descr ->> 'en_US' ) IS NULL"),
    ("SELECT id FROM product_template AS t WHERE EXISTS (SELECT 1 FROM src AS s WHERE s.p > price)", "read",
     "s.p > CAST(price ->> '1' AS DECIMAL)"),
    ("SELECT t.id, x.n FROM product_template AS t CROSS APPLY (SELECT descr AS n FROM src) AS x", "read",
     "SELECT ( descr ->> 'en_US' ) AS n FROM src"),
    ("SELECT p.id, p.name FROM (product_template AS p JOIN src AS s ON s.id = p.id)", "read",
     "SELECT p.id, ( p.name ->> 'en_US' ) AS name FROM ("),
    ("SELECT * FROM (product_template AS p JOIN src AS s ON s.id = p.id)", "read",
     "SELECT " + shown("p") + ", s.id, s.name, s.p FROM ("),
]


@pytest.mark.parametrize("text, mode, part", READS)
def test_an_odoo_column_shows_its_value(text, mode, part):
    done = odoo(text, mode)
    assert part in " ".join(done.sql.split()), done.sql
    assert {"W12", "W13"} & {warning.code for warning in done.warnings}


@pytest.mark.parametrize("text", [
    "SELECT id FROM product_template WHERE id IN (SELECT id FROM src WHERE name IS NULL)",
    "WITH c AS (SELECT 'x' AS name) SELECT name FROM c",
    "SELECT s.name FROM src AS s WHERE EXISTS (SELECT 1 FROM product_template WHERE product_template.id = s.id)"])
def test_a_column_of_another_table_stays(text):
    assert "->>" not in odoo_sql(text)


NOT_NULL = "JSONB_SET( CAST('{}' AS JSONB), '{en_US}', TO_JSONB(CAST(%s AS TEXT)) )"


@pytest.mark.parametrize("text, value", [
    ("INSERT INTO product_template (id, name) SELECT id, name FROM src", "name"),
    ("INSERT INTO product_template (id, name) SELECT id, name + 'x' FROM src", "name || 'x'"),
    ("INSERT INTO product_template (id, name) VALUES (1, NULLIF('a', 'a'))", "CASE WHEN 'A' = 'A' THEN NULL ELSE 'a' END"),
    ("MERGE product_template AS t USING src AS s ON t.id = s.id WHEN NOT MATCHED THEN INSERT (id, name) VALUES (s.id, "
     "s.name);", "s.name"),
])
def test_a_null_value_fails_the_not_null_constraint_of_an_odoo_column(text, value):
    out = odoo_sql(text, "write").replace("( ", "(").replace(" )", ")")
    assert (NOT_NULL % value).replace("( ", "(").replace(" )", ")") in out, out


def test_a_literal_and_a_nullable_odoo_column_keep_the_short_form():
    out = odoo_sql("INSERT INTO product_template (id, name, descr, price) SELECT id, 'x', name, p FROM src", "write")
    assert "SELECT id, JSONB_BUILD_OBJECT('en_US', 'x'), JSONB_BUILD_OBJECT('en_US', CAST(name AS TEXT)), " \
           "JSONB_BUILD_OBJECT('1', p) FROM src" in out, out


@pytest.mark.parametrize("text, part", [
    ("INSERT INTO product_template (id, name, descr) VALUES (1, 'x', DEFAULT)", "'x'), DEFAULT)"),
    ("INSERT INTO product_template (id, name, price) VALUES (1, 'x', DEFAULT)", "'x'), DEFAULT)"),
    ("MERGE product_template AS t USING src AS s ON t.id = s.id WHEN NOT MATCHED THEN INSERT (id, name, descr) VALUES "
     "(s.id, 'x', DEFAULT);", "'x'), DEFAULT)"),
])
def test_default_stays_in_an_odoo_insert(text, part):
    assert part in odoo_sql(text, "write")


@pytest.mark.parametrize("column", ["descr", "price"])
def test_set_default_of_an_odoo_column_is_refused(column):
    with pytest.raises(Refused) as info:
        odoo("UPDATE product_template SET %s = DEFAULT WHERE id = 1" % column, "write")
    assert info.value.code == "R25" and "DEFAULT would replace all of them" in info.value.message
    assert info.value.line == 1


def _with_keys(tables):
    return {"tables": [dict(table, keys=[{"type": "P", "columns": ["id"]}]) for table in tables]}


SETS = {
    "MERGE": (
        "MERGE INTO product_template AS t USING src AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET name = s.name;",
        ["COALESCE(t.name, "]),
    "MERGE without an alias": (
        "MERGE INTO product_template USING src ON product_template.id = src.id WHEN MATCHED THEN UPDATE SET descr = "
        "src.name;", ["COALESCE(product_template.descr, "]),
    "UPDATE of an alias": (
        "UPDATE p SET p.name = s.name, descr = 'x' FROM product_template AS p JOIN src AS s ON s.id = p.id",
        ["COALESCE(p.name, ", "COALESCE(p.descr, "]),
    "UPDATE of a table with an alias in FROM": (
        "UPDATE product_template SET name = s.name FROM product_template AS p JOIN src AS s ON s.id = p.id",
        ["UPDATE product_template AS p ", "COALESCE(p.name, "]),
    "UPDATE beside a table": (
        "UPDATE dbo.product_template SET name = 'x' FROM src WHERE src.id = product_template.id",
        ["COALESCE(product_template.name, "]),
    "UPDATE with a LEFT JOIN": (
        "UPDATE p SET name = s.name FROM product_template AS p LEFT JOIN src AS s ON s.id = p.id",
        ["COALESCE(p.name, "]),
    "UPDATE of an alias of another case": (
        "UPDATE [MY T] SET name = s.name FROM product_template AS [my t] JOIN src AS s ON s.id = [My T].id",
        ['UPDATE product_template AS "my t" ', 'COALESCE("my t".name, ']),
    "UPDATE of one table": (
        "UPDATE product_template SET product_template.name = 'x' WHERE id = 1", ["COALESCE(name, "]),
    "UPDATE of a table with its owner beside another table of its name": (
        "UPDATE dbo.product_template SET name = 'new' FROM dbo.product_template AS d JOIN dbo.src AS product_template ON "
        "product_template.id = d.id", ["UPDATE public.product_template AS d ", "COALESCE(d.name, "]),
    "UPDATE of a table with its owner beside a CTE of its name": (
        "WITH product_template AS (SELECT id FROM dbo.src) UPDATE dbo.product_template SET name = 'new' FROM "
        "dbo.product_template AS d JOIN product_template ON product_template.id = d.id",
        ["UPDATE public.product_template AS d ", "COALESCE(d.name, "]),
    "UPDATE of a table with its owner that joins itself": (
        "UPDATE dbo.product_template SET name = 'new' FROM dbo.product_template AS d JOIN dbo.product_template ON "
        "product_template.id = d.id + 1", ["COALESCE(product_template.name, "]),
}


@pytest.mark.parametrize("name", SETS)
def test_the_old_value_of_an_odoo_column_names_its_table(name):
    text, parts = SETS[name]
    out = odoo_sql(text, "write", document=_with_keys(ODOO["tables"]))
    assert [part for part in parts if part not in out] == [], out


WORDS = _with_keys([{"name": "t", "columns": [
    _odoo_column("id", "integer", False), *(_odoo_column(name, "jsonb", ttype="char", translate=True)
                                            for name in ("order", "user", "current_date", "Mixed")),
    _odoo_column("unit price", "jsonb", ttype="float", company_dependent=True)]}, ODOO["tables"][1]])


@pytest.mark.parametrize("name", ["order", "user", "current_date", "Mixed", "unit price"])
def test_an_odoo_column_keeps_its_quotes_in_its_old_value(name):
    out = odoo_sql("UPDATE t SET [%s] = '2' WHERE id = 1" % name.lower(), "write", document=WORDS)
    assert '"%s" = JSONB_SET(COALESCE("%s", ' % (name, name) in out.replace("( ", "("), out
    text = "UPDATE a SET a.[%s] = s.id FROM t AS a JOIN src AS s ON s.id = a.id" % name
    out = odoo_sql(text, "write", document=WORDS)
    assert 'COALESCE(a."%s", ' % name in out, out


def test_a_star_quotes_the_odoo_columns_that_are_words_of_the_target():
    out = odoo_sql("SELECT * FROM t", document=WORDS)
    assert "( \"user\" ->> 'en_US' ) AS \"user\", ( \"current_date\" ->> 'en_US' ) AS \"current_date\"" in out, out


@pytest.mark.parametrize("lang, key", [("null", '{"null"}'), ("NULL", '{"NULL"}'), ("nullable", "{nullable}"),
                                       ("en_US", "{en_US}")])
def test_the_path_of_a_language_is_never_null(lang, key):
    out = odoo_sql("UPDATE product_template SET descr = 'x' WHERE id = 1", "write", lang=lang)
    assert ", '%s', " % key in out, out
    out = odoo_sql("INSERT INTO product_template (id, name) SELECT id, name FROM src", "write", lang=lang)
    assert ", '%s', " % key in out, out


COMPANY = _with_keys([{"name": "t", "columns": [
    _odoo_column("id", "integer", False), *(
        _odoo_column(prefix + name, "jsonb", prefix != "n_", ttype=ttype, company_dependent=True)
        for prefix in ("", "n_") for name, ttype in (("flag", "boolean"), ("price", "float"), ("qty", "integer"),
                                                     ("day", "date"), ("code", "char")))]}, ODOO["tables"][1]])
DECIDED = [
    ("flag = 1", "TRUE"), ("flag = 'true'", "TRUE"), ("flag = 0", "FALSE"), ("price = '12.5'", "12.5"),
    ("qty = ' -5 '", "-5"), ("qty = '12'", "12"), ("day = ''", "DATE '1900-01-01'"),
    ("day = '2024-02-01'", "DATE '2024-02-01'"), ("price = -7", "-7"), ("code = 'a'", "CAST('a' AS TEXT)")]


@pytest.mark.parametrize("item, value", DECIDED)
def test_a_written_literal_is_decided_before_the_odoo_value(item, value):
    column, _, literal = item.partition(" = ")
    want = "TO_JSONB(%s)" % value
    assert want in odoo_sql("UPDATE t SET %s WHERE id = 1" % item, "write", document=COMPANY)
    merged = ("MERGE INTO t USING src AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET %s WHEN NOT MATCHED THEN INSERT "
              "(id, %s) VALUES (s.id, %s);" % (item, column, literal))
    out = odoo_sql(merged, "write", document=COMPANY)
    packed = "JSONB_BUILD_OBJECT('1', %s)" % (literal if column == "code" else value)
    assert want in out and packed in out and out.count("JSONB_") == 2, out
    for name in (column, "n_" + column):
        out = odoo_sql("INSERT INTO t (id, %s) VALUES (1, %s)" % (name, literal), "write", document=COMPANY)
        assert packed in out, out


def test_a_bit_from_a_column_is_decided_before_the_odoo_value():
    out = odoo_sql("UPDATE a SET flag = s.id FROM t AS a JOIN src AS s ON s.id = a.id", "write", document=COMPANY)
    assert "COALESCE(TO_JSONB(( s.id <> 0 )), CAST('null' AS JSONB))" in out, out


@pytest.mark.parametrize("text", ["UPDATE t SET price = 'abc'", "INSERT INTO t (id, price) VALUES (1, 'abc')"])
def test_a_text_that_is_no_number_is_named_for_an_odoo_column(text):
    with pytest.raises(Refused) as info:
        odoo(text, "write", COMPANY)
    assert info.value.code == "R25" and "cannot convert 'abc' to float" in info.value.message and info.value.line == 1


STRICT = "JSONB_SET(CAST('{}' AS JSONB), '{%s}', TO_JSONB(%s))"


@pytest.mark.parametrize("column, first, second, packed", [
    ("n_price", "-1", "3", ["JSONB_BUILD_OBJECT('1', -1)", "JSONB_BUILD_OBJECT('1', 3)"]),
    ("n_price", "(2)", "3", ["JSONB_BUILD_OBJECT('1', (2))", "JSONB_BUILD_OBJECT('1', 3)"]),
    ("n_price", "1 + 1", "3", [STRICT % (1, "1 + 1"), "JSONB_BUILD_OBJECT('1', 3)"]),
    ("n_price", "$1.5", "3", ["JSONB_BUILD_OBJECT('1', 1.5)", STRICT % (1, "CAST(3 AS DECIMAL(19, 4))")]),
    ("n_day", "'2024-01-01'", "'2024-01-02'", ["JSONB_BUILD_OBJECT('1', DATE '2024-01-01')",
                                              "JSONB_BUILD_OBJECT('1', DATE '2024-01-02')"]),
    ("n_day", "GETDATE()", "'2024-01-02'", [STRICT % (1, "CAST(LOCALTIMESTAMP(3) AS DATE)")]),
    ("n_flag", "1", "0", ["JSONB_BUILD_OBJECT('1', TRUE)", "JSONB_BUILD_OBJECT('1', FALSE)"]),
    ("n_code", "'a' + 'b'", "'c'", [STRICT % (1, "'a' || 'b'"), "JSONB_BUILD_OBJECT('1', 'c')"]),
    ("n_code", "UPPER('a')", "'c'", [STRICT % (1, "UPPER('a')"), "JSONB_BUILD_OBJECT('1', 'c')"]),
])
def test_rows_of_values_into_an_odoo_column_that_is_not_null(column, first, second, packed):
    text = "INSERT INTO t (id, %s) VALUES (1, %s), (2, %s)" % (column, first, second)
    out = odoo_sql(text, "write", document=COMPANY).replace("( ", "(").replace(" )", ")")
    assert [part for part in packed if part not in out] == [], out


def test_rows_of_values_into_a_translated_column_that_is_not_null():
    out = odoo_sql("INSERT INTO product_template (id, name) VALUES (1, CAST('a' AS varchar(5))), (2, 'c')", "write")
    out = out.replace("( ", "(").replace(" )", ")")
    assert STRICT % ("en_US", "CAST(CAST('a' AS VARCHAR(5)) AS TEXT)") in out, out
    assert "JSONB_BUILD_OBJECT('en_US', 'c')" in out, out


def test_a_text_for_a_column_of_another_type_has_a_type():
    column = dict(_odoo_column("code", "jsonb", ttype="other", company_dependent=True), tsql_type="uniqueidentifier")
    document = {"tables": [{"name": "t", "columns": [_odoo_column("id", "integer", False), column]}]}
    text = "6F9619FF-8B86-D011-B42D-00C04FC964FF"
    out = odoo_sql("UPDATE t SET code = '%s'" % text, "write", document=document)
    assert "TO_JSONB(CAST('%s' AS TEXT))" % text in out, out


@pytest.mark.parametrize("profile", [None, "odoo"])
def test_default_values_writes_no_jsonb_value(profile):
    columns = [dict(_odoo_column("id", "integer", False), identity=True), *ODOO["tables"][0]["columns"][1:]]
    document = {"tables": [{"name": "t", "columns": columns}]}
    done = translate("INSERT INTO t DEFAULT VALUES", "postgres", schema=document, mode="write", profile=profile)
    assert done.sql.split() == ["INSERT", "INTO", "t", "DEFAULT", "VALUES"] and not done.warnings
