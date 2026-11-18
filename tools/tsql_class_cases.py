#!/usr/bin/env python3
"""Generate the class cases of the query and schemas corpus, with a SQL Server 2022 reference.

usage: python tools/tsql_class_cases.py [--write [--query-db NAME]] [--list] [--class NAME]...

Every defect class of the reports is a table below (``CLASSES``): the forms of one class (joins, operators,
sources, functions) times the operations that the class reaches. Each generated case is a corpus case of spec 6.1 on
the shared
``probe_fixture`` (query), the private query database (``probe_query``: the fixture plus
``tsql_fixture/extras/query.<engine>.sql``, which holds the constraint table ``order_notes``) or the schemas probe
databases (schemas, PostgreSQL only). ``--write`` runs every case on SQL Server 2022 (one rolled-back transaction, the
harness normalisation of ``tests/engines/tsql_engine.py``) and writes the result as ``expect.mssql``; a case whose
T-SQL, check query and database did not change keeps its recorded reference. ``--query-db`` names the SQL Server
database with the query extras for a new reference of a ``probe_query`` case (the private ``<prefix>_query`` that
``run_tsql_engines.sh --db-prefix <prefix> --keep-dbs`` builds). The expected warnings of a target are the ones a
case states; a case that states none records the warnings that the translator shows now (they are part of the
reviewed diff of the corpus). A case marked ``golden`` also records its translation as ``expect.<target>.sql``, so
that check_tsql.py Part A sees a change of the emitted text: the O03 writes, whose damage (the other languages and
companies of a jsonb column) the SQL Server reference cannot show. Then ``tests/engines/run_engines.sh --only
<ids>`` proves equal rows, or the declared refusal, on Oracle XE 18c and PostgreSQL 16.

``--write`` replaces the ``class_*`` cases of query.json and schemas.json and keeps every other case as it is (it never rebuilds the corpus from the probe:
``tools/tsql_corpus_from_probe.py`` would drop the hand-made cases). Run it with the probe venv (pymssql, sqlglot
30.23.0); the engine settings come from ``TSQL_ENV_DIR`` as in the engine checks. The fixture is synthetic: no
real data.
"""
import argparse
import json
import sys
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent.parent
CORPUS = TOOL_DIR / "tests" / "tsql_corpus"
PREFIX = "class_"
PREFIXES = ("class_",)
FIXTURE_DB = {"mssql": "probe_fixture", "oracle": "PROBE_FIXTURE", "postgres": "probe_fixture"}
QUERY_DB = {"mssql": "probe_query", "oracle": "PROBE_QUERY", "postgres": "probe_query"}
SCHEMAS_DB = {"mssql": "probe_schemas", "oracle": "PROBE_SCHEMAS", "postgres": "probe_pg"}
PG_ONLY = "the case reads the PostgreSQL shape (Odoo jsonb columns): PostgreSQL only"
TARGETS = ("oracle", "postgres")


def case(cid, tsql, rules, note, mode="read", check=None, category="query", ordered=None, warnings=None,
         refuse=None, known=None, skip=None, golden=False, options=None, prefix=PREFIX, db="fixture", known_rows=None):
    return {"id": "%s/%s%s" % (category, prefix, cid), "tsql": tsql, "rules": rules, "note": note, "mode": mode,
            "check": check, "category": category, "ordered": ordered, "warnings": warnings or {},
            "refuse": refuse or {}, "known": known or {}, "skip": skip or {}, "golden": golden,
            "options": options or {}, "db": db, "known_rows": known_rows or {}}


def case2(cid, tsql, rules, note, **kw):
    """A case (id ``<category>/class_<cid>``)."""
    return case(cid, tsql, rules, note, prefix="class_", **kw)


# -- B1: a text value on the NULL side of an outer join (Oracle blank guard) ------------------------------------------
# customers.code is NOT NULL in the catalogue, yet NULL on the NULL side of the join (order 1016 has no customer,
# order 1019 a customer id that does not exist). SQL Server compares that NULL as UNKNOWN.

OUTER_JOINS = {
    "left": "FROM orders o LEFT JOIN customers c ON c.customer_id = o.customer_id",
    "right": "FROM customers c RIGHT JOIN orders o ON c.customer_id = o.customer_id",
    "full": "FROM orders o FULL JOIN customers c ON c.customer_id = o.customer_id",
    "apply": "FROM orders o OUTER APPLY (SELECT c1.code, c1.name FROM customers c1 WHERE c1.customer_id = "
             "o.customer_id) c",
}
OUTER_OPS = {
    # name: (select, where or "", tail, rules, ordered)
    "neq": ("o.order_id", "c.code <> 'C001'", "ORDER BY o.order_id", ["T02"], True),
    "not_in": ("o.order_id", "c.code NOT IN ('C001', 'c002')", "ORDER BY o.order_id", ["T02"], True),
    "not_eq": ("o.order_id", "NOT (c.code = 'C001')", "ORDER BY o.order_id", ["T02"], True),
    "not_like": ("o.order_id", "c.code NOT LIKE 'C001'", "ORDER BY o.order_id", ["T01", "T02"], True),
    "in_blank": ("o.order_id", "c.code IN ('', 'C001')", "ORDER BY o.order_id", ["T02"], True),
    "eq_blank": ("o.order_id", "c.code = ''", "ORDER BY o.order_id", ["T02"], True),
    "neq_blank": ("o.order_id", "c.code <> ''", "ORDER BY o.order_id", ["T02"], True),
    "between": ("o.order_id", "c.code BETWEEN 'C002' AND 'C009'", "ORDER BY o.order_id", ["T02"], True),
    "count_distinct": ("COUNT(DISTINCT c.code) AS n", "", "", ["T02"], None),
    "min_max": ("MIN(c.code) AS lo, MAX(c.code) AS hi", "", "", ["T04"], None),
    "simple_case": ("o.order_id, CASE c.code WHEN 'C001' THEN 'one' WHEN '' THEN 'blank' ELSE 'other' END AS k", "",
                    "ORDER BY o.order_id", ["T02"], True),
    "nullif": ("o.order_id, NULLIF(c.code, 'C001') AS v", "", "ORDER BY o.order_id", ["T02"], True),
    "group": ("c.code, COUNT(*) AS n", "", "GROUP BY c.code", ["T05"], False),
    "distinct": ("DISTINCT c.code", "", "", ["T05"], False),
}


def outer_join_cases():
    out = []
    for join_name, join in OUTER_JOINS.items():
        for op_name, (items, where, tail, rules, ordered) in OUTER_OPS.items():
            if join_name == "full" and op_name not in ("neq", "count_distinct", "min_max", "group"):
                continue
            tsql = "SELECT %s %s%s%s" % (items, join, " WHERE " + where if where else "", " " + tail if tail else "")
            if join_name == "full" and tail.startswith("ORDER BY"):
                tsql = tsql.replace("ORDER BY o.order_id", "ORDER BY o.order_id, c.customer_id")
            out.append(case("oj_%s_%s" % (join_name, op_name), tsql, rules,
                            "A NOT NULL text column on the NULL side of an outer join (Oracle)",
                            ordered=ordered))
    sub = ("SELECT order_id FROM orders WHERE order_no NOT IN (SELECT c.code FROM orders o LEFT JOIN customers c ON "
           "c.customer_id = o.customer_id WHERE o.order_id IN (1016, 1001)) ORDER BY order_id")
    out.append(case("oj_left_not_in_subquery", sub, ["T02"],
                    "A subquery projection from the NULL side (SQL Server: NOT IN with a NULL)"))
    sub = ("SELECT order_id FROM orders WHERE order_no IN (SELECT ISNULL(c.code, 'SO-1016') FROM orders o LEFT JOIN "
           "customers c ON c.customer_id = o.customer_id WHERE o.order_id = 1016) ORDER BY order_id")
    out.append(case("oj_left_in_isnull", sub, ["T02"], "Control, ISNULL over the NULL side"))
    return out


# -- B3: a lookup by an id from the user's query (OBJECT_NAME, SCHEMA_NAME) ------------------------------------------
# The id is an unqualified column with the name of a dictionary column (ALL_OBJECTS.OBJECT_ID), or a qualified one
# whose qualifier is the alias of the dictionary table in the shim.

def id_lookup_cases():
    rows = [
        ("on_objects", "SELECT OBJECT_NAME(object_id) AS n FROM sys.objects WHERE type = 'U' ORDER BY n"),
        ("on_tables", "SELECT OBJECT_NAME(object_id) AS n FROM sys.tables ORDER BY n"),
        ("on_columns", "SELECT DISTINCT OBJECT_NAME(object_id) AS n FROM sys.columns WHERE name = 'order_no'"),
        ("on_columns_alias_c", "SELECT OBJECT_NAME(c.object_id) AS n FROM sys.columns c WHERE c.name = 'line_no'"),
        ("on_columns_alias_o", "SELECT OBJECT_NAME(o.object_id) AS n, o.name FROM sys.columns o WHERE o.name = "
                               "'line_no'"),
        ("on_where", "SELECT name FROM sys.tables WHERE OBJECT_NAME(object_id) = 'calendar'"),
        ("on_object_id", "SELECT OBJECT_NAME(OBJECT_ID('dbo.orders')) AS n"),
        ("on_count", "SELECT COUNT(*) AS n FROM sys.columns WHERE OBJECT_NAME(object_id) = 'orders'"),
        ("oid_plain", "SELECT COUNT(*) AS n FROM sys.columns WHERE object_id = OBJECT_ID('dbo.orders')"),
        ("oid_typed", "SELECT COUNT(*) AS n FROM sys.columns WHERE object_id = OBJECT_ID('customers', 'U')"),
        ("sn_exists", "SELECT CASE WHEN EXISTS (SELECT 1 FROM sys.schemas WHERE SCHEMA_NAME(schema_id) = name) "
                      "THEN 1 ELSE 0 END AS ok"),
        ("sn_alias", "SELECT CASE WHEN EXISTS (SELECT 1 FROM sys.schemas n WHERE SCHEMA_NAME(n.schema_id) = n.name) "
                     "THEN 1 ELSE 0 END AS ok"),
    ]
    return [case(cid, tsql, ["Q21", "Q22"], "A name lookup by an id of the user's query")
            for cid, tsql in rows]


# -- B2: an O03 write whose value can be NULL (jsonb_set is strict) ---------------------------------------------------

def odoo_write_cases():
    price = "SELECT id, standard_price FROM product_product ORDER BY id"
    sale = "SELECT id, description_sale FROM product_template ORDER BY id"
    rows = [
        ("o03_price_arith", "UPDATE product_product SET standard_price = standard_price * 1.1 WHERE id IN (12, 16)",
         price, ["O02", "O03"]),
        ("o03_price_subquery", "UPDATE product_product SET standard_price = (SELECT MAX(p.standard_price) FROM "
                               "product_product p WHERE p.id = 99) WHERE id = 12", price, ["O02", "O03"]),
        ("o03_price_case", "UPDATE product_product SET standard_price = CASE WHEN id = 16 THEN NULL ELSE 2 END "
                           "WHERE id IN (11, 16)", price, ["O02", "O03"]),
        ("o03_price_literal", "UPDATE product_product SET standard_price = 7 WHERE id = 16", price, ["O02", "O03"]),
        ("o03_price_null", "UPDATE product_product SET standard_price = NULL WHERE id = 12", price, ["O02", "O03"]),
        ("o03_sale_nullif", "UPDATE product_template SET description_sale = NULLIF(description_sale, N'Oil') WHERE "
                            "id = 5", sale, ["O01", "O03"]),
        ("o03_sale_column", "UPDATE product_template SET description_sale = description_purchase WHERE id IN (1, 5)",
         sale, ["O01", "O03"]),
        ("o03_name_nullif", "UPDATE product_template SET name = NULLIF(name, N'Brake Pad') WHERE id = 1",
         "SELECT id, name FROM product_template WHERE id IN (1, 2) ORDER BY id", ["O01", "O03"]),
    ]
    return [case(cid, tsql, rules, "An O03 value that can be NULL keeps the other jsonb keys",
                 mode="write", check=check, category="schemas", skip={"oracle": PG_ONLY}, golden=True)
            for cid, tsql, check, rules in rows]


# -- F1: a window PARTITION BY key of text (SQL Server partitions as it groups) -------------------------------------
# customers.city holds 'Kuala Lumpur' and 'kuala lumpur', name 'ZULKIFLI ENTERPRISE' and 'Zulkifli Enterprise '.
# Customer 4 (name '') is left out: '' is NULL on Oracle (W01, the empty_vs_null class of other cases).

PARTITION_KEYS = {"city": "city", "name": "name", "city_state": "city, state", "code_city": "code, city"}
PARTITION_FUNCS = {
    "count": "COUNT(*) OVER (PARTITION BY {k})",
    "row_number": "ROW_NUMBER() OVER (PARTITION BY {k} ORDER BY customer_id)",
    "rank": "RANK() OVER (PARTITION BY {k} ORDER BY customer_id)",
    "sum": "SUM(credit_limit) OVER (PARTITION BY {k})",
    "min_id": "MIN(customer_id) OVER (PARTITION BY {k})",
}


def partition_cases():
    out = []
    for key_name, key in PARTITION_KEYS.items():
        for func_name, func in PARTITION_FUNCS.items():
            tsql = "SELECT customer_id, %s AS w FROM customers WHERE customer_id <> 4 ORDER BY customer_id" % (
                func.format(k=key))
            out.append(case("pb_%s_%s" % (key_name, func_name), tsql, ["T05"],
                            "A text PARTITION BY key"))
    more = [
        ("pb_status_count", "SELECT order_id, COUNT(*) OVER (PARTITION BY status) AS n FROM orders ORDER BY order_id"),
        ("pb_dedupe_idiom", "SELECT customer_id FROM (SELECT customer_id, ROW_NUMBER() OVER (PARTITION BY name ORDER "
                            "BY customer_id) AS rn FROM customers WHERE customer_id <> 4) d WHERE rn = 1 ORDER BY "
                            "customer_id"),
        ("pb_join", "SELECT o.order_id, COUNT(*) OVER (PARTITION BY c.city) AS n FROM orders o JOIN customers c ON "
                    "c.customer_id = o.customer_id ORDER BY o.order_id"),
        ("pb_upper_control", "SELECT customer_id, COUNT(*) OVER (PARTITION BY UPPER(city)) AS n FROM customers ORDER "
                             "BY customer_id"),
        ("pb_int_control", "SELECT order_id, COUNT(*) OVER (PARTITION BY customer_id) AS n FROM orders ORDER BY "
                           "order_id"),
    ]
    out.extend(case(cid, tsql, ["T05"], "A text PARTITION BY key") for cid, tsql in more)
    return out


# -- F2: ``*`` of a select that merges rows, and DISTINCT with a window or a subquery item -----------------------------
# The cases count the merged rows: which member of a merged group SQL Server shows depends on its plan.

def star_cases():
    two_cities = "(SELECT city FROM customers WHERE customer_id = %d) %s"
    rows = [
        ("ds_star_derived", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT * FROM (SELECT city, state FROM customers) d) "
                            "x"),
        ("ds_star_cte", "WITH s AS (SELECT status FROM orders) SELECT COUNT(*) AS n FROM (SELECT DISTINCT * FROM s) x"),
        ("ds_star_cte_columns", "WITH s (st) AS (SELECT status FROM orders) SELECT COUNT(*) AS n FROM (SELECT "
                                "DISTINCT * FROM s) x"),
        ("ds_star_table", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT * FROM customers WHERE customer_id IN (1, 2, 13, "
                          "14)) x"),
        ("ds_star_qualified", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT c.* FROM (SELECT city FROM customers) c JOIN "
                              "orders o ON o.order_id = 1001) x"),
        ("ds_star_values", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT * FROM (VALUES ('a'), ('A'), ('a ')) v(x)) y"),
        ("ds_star_int_control", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT * FROM (SELECT customer_id FROM orders) "
                                "d) x"),
        ("un_star", "SELECT COUNT(*) AS n FROM (SELECT * FROM %s UNION SELECT * FROM %s) u" % (
            two_cities % (1, "a"), two_cities % (2, "b"))),
        ("ex_star", "SELECT COUNT(*) AS n FROM (SELECT * FROM %s EXCEPT SELECT * FROM %s) u" % (
            two_cities % (1, "a"), two_cities % (2, "b"))),
        ("in_star", "SELECT COUNT(*) AS n FROM (SELECT * FROM %s INTERSECT SELECT * FROM %s) u" % (
            two_cities % (1, "a"), two_cities % (2, "b"))),
        ("in_subquery_star", "SELECT customer_id FROM customers WHERE city IN (SELECT * FROM %s) ORDER BY "
                             "customer_id" % (two_cities % (2, "v"))),
        ("ds_window", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT city, COUNT(*) OVER () AS w FROM customers WHERE "
                      "customer_id IN (1, 2)) x"),
        ("ds_subquery", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT city, (SELECT COUNT(*) FROM orders) AS w FROM "
                        "customers WHERE customer_id IN (1, 2)) x"),
        ("ds_window_top_order", "SELECT DISTINCT TOP 3 city, COUNT(*) OVER () AS w FROM customers ORDER BY city"),
        ("ds_window_rows", "SELECT DISTINCT state, COUNT(*) OVER (PARTITION BY state) AS w FROM customers WHERE "
                           "customer_id IN (3, 4, 13, 14) ORDER BY state"),
        ("ds_aggregate_control", "SELECT DISTINCT COUNT(*) AS n FROM customers"),
        ("ds_star_order", "SELECT DISTINCT * FROM (SELECT name FROM customers WHERE customer_id IN (8, 9, 10, 15, "
                          "16)) d ORDER BY name"),
    ]
    return [case(cid, tsql, ["T05"], "Rows merged with * or with a window or subquery item")
            for cid, tsql in rows]


# -- F3: a text order (<, >, <=, >=, BETWEEN, ALL / ANY) compares as SQL Server orders --------------------------------
# name (nvarchar) holds 'Ébène Café', '[Bracket] Motors', '100% Pure Oil', "O'Brien Parts", '  Siti Nurhaliza  ';
# city (varchar) 'Kuala Lumpur' / 'kuala lumpur'. Customer 4 (name '') is left out (W01 on Oracle).

RANGE_COLUMNS = ("name", "city")
RANGE_OPS = (">", ">=", "<", "<=")
RANGE_LITERALS = {"m": "'M'", "e_lower": "'e'", "bracket": "'['", "kl": "'kuala lumpur'", "e_acute": "N'É'",
                  "digit": "'2'", "blank": "' '"}


def range_cases():
    out = []
    names = {">": "gt", ">=": "ge", "<": "lt", "<=": "le"}
    for column in RANGE_COLUMNS:
        for op in RANGE_OPS:
            for lit_name, literal in RANGE_LITERALS.items():
                tsql = "SELECT customer_id FROM customers WHERE %s %s %s AND customer_id <> 4 ORDER BY customer_id" % (
                    column, op, literal)
                out.append(case("rg_%s_%s_%s" % (column, names[op], lit_name), tsql, ["T02"],
                                "A text order compares by the T03 key"))
    more = [
        ("rg_between_d_f", "SELECT customer_id FROM customers WHERE name BETWEEN 'D' AND 'F' ORDER BY customer_id"),
        ("rg_not_between", "SELECT customer_id FROM customers WHERE name NOT BETWEEN 'b' AND 'P' AND customer_id <> 4 "
                           "ORDER BY customer_id"),
        ("rg_between_city", "SELECT customer_id FROM customers WHERE city BETWEEN 'KUALA' AND 'kuala lumpur' ORDER BY "
                            "customer_id"),
        ("rg_status_eq_range", "SELECT order_id FROM orders WHERE status >= 'PAID' AND status <= 'paid' ORDER BY "
                               "order_id"),
        ("rg_all", "SELECT customer_id FROM customers WHERE name > ALL (SELECT name FROM customers WHERE customer_id "
                   "IN (13, 15)) ORDER BY customer_id"),
        ("rg_any", "SELECT customer_id FROM customers WHERE name < ANY (SELECT name FROM customers WHERE customer_id "
                   "IN (8, 15)) AND customer_id <> 4 ORDER BY customer_id"),
        ("rg_column_column", "SELECT c.customer_id FROM customers c JOIN customers d ON d.customer_id = 15 WHERE "
                             "c.name < d.name AND c.customer_id <> 4 ORDER BY c.customer_id"),
        ("rg_filter_and_order", "SELECT TOP 3 customer_id FROM customers WHERE name >= 'D' ORDER BY name"),
        ("rg_case", "SELECT customer_id, CASE WHEN name < 'F' THEN 'a-e' ELSE 'f-z' END AS band FROM customers WHERE "
                    "customer_id <> 4 ORDER BY customer_id"),
        ("rg_int_control", "SELECT order_id FROM orders WHERE customer_id > 10 ORDER BY order_id"),
    ]
    out.extend(case(cid, tsql, ["T02"], "A text order compares by the T03 key") for cid, tsql in more)
    # a PostgreSQL database without und-x-icu keeps the code-point order of the lower-case text: W25 says so
    no_icu = {"icu_collations": []}
    known = {"postgres": "by_design: no und-x-icu collation: the code-point order (W25)"}
    out.append(case("rg_no_icu_filter", "SELECT customer_id FROM customers WHERE name > 'M' AND customer_id <> 4 "
                    "ORDER BY customer_id", ["T02", "T03"], "No ICU collation, W25",
                    options=no_icu, warnings={"postgres": ["W25"]}, known=known))
    out.append(case("rg_no_icu_order", "SELECT customer_id FROM customers WHERE customer_id IN (8, 10, 15, 16) "
                    "ORDER BY name", ["T03"], "No ICU collation, W25", options=no_icu,
                    warnings={"postgres": ["W25"]}, known=known))
    return out


# -- F4: set-operation precedence inside parentheses (Q12, Oracle) -----------------------------------------------------

def _one(n):
    return "SELECT customer_id FROM customers WHERE customer_id = %d" % n


def set_chain_cases():
    rows = [
        ("q12_nested_inner", "%s UNION %s INTERSECT (%s UNION %s INTERSECT %s)" % (_one(1), _one(3), _one(3), _one(4),
                                                                                _one(2))),
        ("q12_nested_left", "(%s UNION %s INTERSECT %s) UNION %s" % (_one(1), _one(2), _one(3), _one(4))),
        ("q12_nested_except", "%s EXCEPT (%s UNION %s INTERSECT %s)" % (_one(1), _one(2), _one(1), _one(5))),
        ("q12_nested_two", "(%s UNION %s INTERSECT %s) INTERSECT (%s UNION %s INTERSECT %s)" % (
            _one(1), _one(2), _one(1), _one(1), _one(3), _one(4))),
        ("q12_flat_control", "%s UNION %s INTERSECT %s" % (_one(1), _one(2), _one(3))),
    ]
    return [case(cid, tsql, ["Q12"], "A set-operation chain inside parentheses", ordered=False)
            for cid, tsql in rows]


# -- F6: IS [NOT] DISTINCT FROM of text (SQL Server 2022) --------------------------------------------------------------

def null_safe_cases():
    rows = [
        ("idf_eq_literal", "SELECT order_id FROM orders WHERE status IS NOT DISTINCT FROM 'paid' ORDER BY order_id"),
        ("idf_ne_literal", "SELECT order_id FROM orders WHERE status IS DISTINCT FROM 'PAID' ORDER BY order_id"),
        ("idf_eq_null", "SELECT order_id FROM orders WHERE status IS NOT DISTINCT FROM NULL ORDER BY order_id"),
        ("idf_ne_null", "SELECT order_id FROM orders WHERE status IS DISTINCT FROM NULL ORDER BY order_id"),
        ("idf_eq_column", "SELECT a.order_id FROM orders a JOIN orders b ON b.order_id = 1001 WHERE a.status IS NOT "
                          "DISTINCT FROM b.status ORDER BY a.order_id"),
        ("idf_ne_column_null", "SELECT a.order_id FROM orders a JOIN orders b ON b.order_id = 1011 WHERE a.status IS "
                               "DISTINCT FROM b.status ORDER BY a.order_id"),
        ("idf_trailing", "SELECT order_id FROM orders WHERE status IS NOT DISTINCT FROM 'PAID   ' ORDER BY order_id"),
    ]
    return [case(cid, tsql, ["T02"], "IS [NOT] DISTINCT FROM of text") for cid, tsql in rows]


# -- F7: an empty LIKE pattern on a varchar / char value (T01) ---------------------------------------------------------
# SQL Server ignores the trailing blanks of a varchar / char match expression, also before an empty pattern; an
# nvarchar value keeps them. Row 2 holds '' (NULL on Oracle: W01, empty_vs_null).

BLANK_ROWS = ("WITH v AS (SELECT 1 AS id, CAST('  ' AS {t}) AS s UNION ALL SELECT 2, CAST('' AS {t}) UNION ALL "
              "SELECT 3, CAST('a' AS {t}) UNION ALL SELECT 4, CAST(NULL AS {t}) UNION ALL SELECT 5, CAST(' a' AS {t}))")
EMPTY_NULL = "empty_vs_null: '' is NULL on Oracle (W01)"


def like_empty_cases():
    out = []
    for type_name, dtype in (("varchar", "varchar(5)"), ("char", "char(4)"), ("nvarchar", "nvarchar(5)")):
        for op_name, op in (("like", "LIKE"), ("not_like", "NOT LIKE")):
            tsql = BLANK_ROWS.format(t=dtype) + " SELECT id FROM v WHERE s %s '' ORDER BY id" % op
            known = {"oracle": EMPTY_NULL} if op_name == "like" else {}
            out.append(case("lk_empty_%s_%s" % (type_name, op_name), tsql, ["T01"],
                            "An empty LIKE pattern", known=known))
    out.append(case("lk_empty_status", "SELECT order_id FROM orders WHERE status LIKE '' ORDER BY order_id", ["T01"],
                    "An empty LIKE pattern on a catalogue varchar column"))
    out.append(case("lk_empty_status_not", "SELECT COUNT(*) AS n FROM orders WHERE status NOT LIKE ''", ["T01"],
                    "An empty LIKE pattern on a catalogue varchar column"))
    return out


# -- F8 / F10: PIVOT that groups by a text column (Oracle) and MIN / MAX of text in a PIVOT (PostgreSQL) --------------

PIVOT_SOURCE = ("(SELECT c.city, o.status, o.order_no, o.total_amount, o.order_id FROM orders o JOIN customers c ON "
                "c.customer_id = o.customer_id WHERE o.customer_id IN (1, 2, 7, 11, 13, 14)) s")


def pivot_cases():
    rows = [
        ("pv_city_count", "SELECT * FROM (SELECT c.city, o.status, o.order_id FROM orders o JOIN customers c ON "
                          "c.customer_id = o.customer_id WHERE o.customer_id IN (1, 2, 7)) s PIVOT (COUNT(order_id) "
                          "FOR status IN ([PAID], [NEW])) p ORDER BY city"),
        ("pv_city_rows", "SELECT COUNT(*) AS n FROM (SELECT city, status, order_id FROM %s) x PIVOT (COUNT(order_id) "
                         "FOR status IN ([PAID], [NEW])) p" % PIVOT_SOURCE),
        ("pv_city_sum", "SELECT COUNT(*) AS n, SUM([PAID]) AS paid FROM (SELECT city, status, total_amount FROM %s) x "
                        "PIVOT (SUM(total_amount) FOR status IN ([PAID], [NEW])) p" % PIVOT_SOURCE),
        ("pv_max_text", "SELECT * FROM (SELECT customer_id, status, order_no FROM orders WHERE customer_id IN (1, 2)) "
                        "s "
                        "PIVOT (MAX(order_no) FOR status IN ([PAID], [NEW])) p ORDER BY customer_id"),
        ("pv_min_text_city", "SELECT COUNT(*) AS n FROM (SELECT city, status, order_no FROM %s) x PIVOT (MIN(order_no) "
                             "FOR status IN ([PAID], [NEW], [SHIPPED])) p" % PIVOT_SOURCE),
        ("pv_sum_int_key", "SELECT * FROM (SELECT customer_id, status, total_amount FROM orders WHERE customer_id IN "
                           "(1, 2, 6)) s PIVOT (SUM(total_amount) FOR status IN ([PAID], [NEW], [CANCEL])) p ORDER BY "
                           "customer_id"),
        ("pv_count_int_key", "SELECT * FROM (SELECT order_id, status, customer_id FROM orders WHERE order_id < 1005) s "
                             "PIVOT (COUNT(customer_id) FOR status IN ([PAID], [NEW])) p ORDER BY order_id"),
    ]
    return [case(cid, tsql, ["Q18", "T05"], "F8/F10: PIVOT grouped by text, MIN/MAX of text")
            for cid, tsql in rows]


# -- F11: an all-blank literal compared on Oracle stays three-valued (NOT keeps a NULL out) ----------------------------
# order 1011 has status NULL; SQL Server: NULL = '   ' is UNKNOWN, and NOT UNKNOWN is UNKNOWN. ('' itself is the L06
# rule.)

def blank_literal_cases():
    rows = [
        ("bl_not_eq", "SELECT order_id FROM orders WHERE NOT (status = '   ') ORDER BY order_id"),
        ("bl_not_neq", "SELECT order_id FROM orders WHERE NOT (status <> '  ') ORDER BY order_id"),
        ("bl_eq", "SELECT order_id FROM orders WHERE status = '  ' ORDER BY order_id"),
        ("bl_neq", "SELECT order_id FROM orders WHERE status <> ' ' ORDER BY order_id"),
        ("bl_case_not", "SELECT order_id, CASE WHEN NOT (status = ' ') THEN 1 ELSE 0 END AS k FROM orders ORDER BY "
                        "order_id"),
        ("bl_outer_not", "SELECT o.order_id FROM orders o LEFT JOIN customers c ON c.customer_id = o.customer_id "
                         "WHERE NOT (c.code = '  ') ORDER BY o.order_id"),
        ("bl_not_in", "SELECT order_id FROM orders WHERE status NOT IN ('  ', 'NEW') ORDER BY order_id"),
    ]
    return [case(cid, tsql, ["T02"], "F11: an all-blank literal on Oracle under NOT") for cid, tsql in rows]


# -- M6: a correlated subquery that reads a merged GROUP BY key (PostgreSQL: "subquery uses ungrouped column") --------

def outer_key_cases():
    sub = "(SELECT COUNT(*) FROM customers c2 WHERE c2.city = c.city)"
    rows = [
        ("gk_subquery", "SELECT c.city, %s AS n FROM customers c GROUP BY c.city ORDER BY c.city" % sub),
        ("gk_subquery_count", "SELECT COUNT(*) AS g, SUM(x.n) AS s FROM (SELECT c.city, %s AS n FROM customers c "
                              "GROUP BY c.city) x" % sub),
        ("gk_having_exists", "SELECT COUNT(*) AS g FROM (SELECT c.city FROM customers c GROUP BY c.city HAVING EXISTS "
                             "(SELECT 1 FROM orders o JOIN customers c3 ON c3.customer_id = o.customer_id WHERE "
                             "c3.city "
                             "= c.city AND o.status = 'NEW')) x"),
        ("gk_distinct", "SELECT COUNT(*) AS g FROM (SELECT DISTINCT c.city, %s AS n FROM customers c) x" % sub),
    ]
    return [case(cid, tsql, ["T05", "T02"], "A subquery reads a merged GROUP BY key")
            for cid, tsql in rows]


# -- M7: the INFORMATION_SCHEMA constraint views (PostgreSQL has them; Oracle refuses them, R32) -----------------------

def info_schema_cases():
    rows = [
        ("is_key_column_usage", "SELECT TABLE_NAME, COLUMN_NAME, ORDINAL_POSITION FROM INFORMATION_SCHEMA."
                                "KEY_COLUMN_USAGE ORDER BY TABLE_NAME, ORDINAL_POSITION"),
        ("is_table_constraints", "SELECT TABLE_NAME, CONSTRAINT_TYPE FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS ORDER "
                                 "BY TABLE_NAME, CONSTRAINT_TYPE"),
        ("is_primary_key_columns", "SELECT k.COLUMN_NAME FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS t JOIN "
                                   "INFORMATION_SCHEMA.KEY_COLUMN_USAGE k ON k.CONSTRAINT_NAME = t.CONSTRAINT_NAME "
                                   "WHERE t.CONSTRAINT_TYPE = 'PRIMARY KEY' AND t.TABLE_NAME = 'order_lines' ORDER BY "
                                   "k.ORDINAL_POSITION"),
        ("is_referential", "SELECT COUNT(*) AS n FROM INFORMATION_SCHEMA.REFERENTIAL_CONSTRAINTS"),
        ("is_constraint_columns", "SELECT COUNT(*) AS n FROM INFORMATION_SCHEMA.CONSTRAINT_COLUMN_USAGE WHERE "
                                  "TABLE_NAME = 'order_lines'"),
    ]
    return [case(cid, tsql, ["Q20"], "INFORMATION_SCHEMA constraint views on PostgreSQL",
                 refuse={"oracle": "R32"}) for cid, tsql in rows]


# == ====================================================

# -- N1: the selects nested in a DISTINCT select that T05 wraps (derived table u_) ------------------------------------
# A DISTINCT select with a window or a subquery item becomes ``SELECT .. FROM (<the select>) u_ GROUP BY ..``. Every
# select nested in it (an IN / EXISTS / scalar subquery, a derived table, a CTE body, the Q02 count body) still merges
# text rows as SQL Server merges them. The cases count rows and sum numbers: which member of a merged group SQL Server
# shows depends on its plan.

WRAP_NESTED = {
    # name: (WITH prefix, source, WHERE, select items, a number column to sum)
    "in_group": ("", "customers", "WHERE city IN (SELECT city FROM customers GROUP BY city HAVING COUNT(*) > 1)",
                 "city", None),
    "exists_group": ("", "customers c", "WHERE EXISTS (SELECT 1 FROM customers c2 WHERE c2.city = c.city GROUP BY "
                     "c2.city HAVING COUNT(*) > 1)", "c.city", None),
    "derived_group": ("", "(SELECT city, COUNT(*) AS k FROM customers GROUP BY city) g", "", "g.city, g.k", "k"),
    "cte_group": ("WITH s AS (SELECT city, COUNT(*) AS k FROM customers GROUP BY city) ", "s", "", "city, k", "k"),
    "derived_distinct": ("", "(SELECT DISTINCT status FROM orders) d", "", "d.status", None),
    "scalar_distinct": ("", "customers c", "", "c.city, (SELECT COUNT(*) FROM (SELECT DISTINCT status FROM orders) z) "
                        "AS k", "k"),
    "derived_union": ("", "(SELECT city FROM customers WHERE customer_id = 1 UNION SELECT city FROM customers WHERE "
                      "customer_id = 2) u", "", "u.city", None),
    "derived_wrap": ("", "(SELECT DISTINCT city, COUNT(*) OVER () AS k FROM customers) d", "", "d.city, d.k", "k"),
    "derived_partition": ("", "(SELECT city, COUNT(*) OVER (PARTITION BY city) AS k FROM customers) p", "",
                          "p.city, p.k", "k"),
}
WRAP_OUTER = {
    "window": "SELECT DISTINCT {cols}, COUNT(*) OVER () AS w FROM {src}{where}",
    "subquery": "SELECT DISTINCT {cols}, (SELECT COUNT(*) FROM orders) AS w FROM {src}{where}",
    "top_pct": "SELECT DISTINCT TOP 50 PERCENT {cols}, COUNT(*) OVER () AS w FROM {src}{where} ORDER BY {first}",
}


def wrap_nested_cases():
    out = []
    for nest_name, (with_, src, where, cols, number) in WRAP_NESTED.items():
        for outer_name, outer in WRAP_OUTER.items():
            first = cols.split(",")[0].strip()
            inner = outer.format(cols=cols, src=src, where=" " + where if where else "", first=first)
            tsql = "%sSELECT COUNT(*) AS n, SUM(w) AS sw%s FROM (%s) x" % (
                with_, ", SUM(%s) AS sk" % number if number else "", inner)
            out.append(case2("wn_%s_%s" % (nest_name, outer_name), tsql, ["T05"],
                             "A select nested in a DISTINCT select that T05 wraps"))
    return out


# -- N2: the INFORMATION_SCHEMA constraint views (PostgreSQL) ---------------------------------------------------------
# The private query database has order_notes: a PRIMARY KEY, a UNIQUE, a two-column FOREIGN KEY to order_lines, a
# FOREIGN KEY to customers (ON DELETE SET NULL) and a CHECK. SQL Server lists the referencing columns of a FOREIGN KEY
# in CONSTRAINT_COLUMN_USAGE and shows a constraint to every user with a permission on its table; the PostgreSQL views
# list the referenced columns, and only to the table owner (CONSTRAINT_COLUMN_USAGE) or to a user with a write
# privilege (TABLE_CONSTRAINTS, REFERENTIAL_CONSTRAINTS). Oracle refuses these views (R32).

def constraint_view_cases():
    rows = [
        ("cv_tc_notes", "SELECT CONSTRAINT_NAME, CONSTRAINT_TYPE FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS WHERE "
                        "TABLE_NAME = 'order_notes' ORDER BY CONSTRAINT_NAME"),
        ("cv_tc_deferrable", "SELECT CONSTRAINT_NAME, IS_DEFERRABLE, INITIALLY_DEFERRED FROM "
                             "INFORMATION_SCHEMA.TABLE_CONSTRAINTS WHERE TABLE_NAME = 'order_notes' ORDER BY "
                             "CONSTRAINT_NAME"),
        ("cv_tc_types", "SELECT CONSTRAINT_TYPE, COUNT(*) AS n FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS WHERE "
                        "TABLE_NAME IN ('order_notes', 'orders', 'order_lines') GROUP BY CONSTRAINT_TYPE ORDER BY "
                        "CONSTRAINT_TYPE"),
        ("cv_kcu_notes", "SELECT CONSTRAINT_NAME, COLUMN_NAME, ORDINAL_POSITION FROM "
                         "INFORMATION_SCHEMA.KEY_COLUMN_USAGE WHERE TABLE_NAME = 'order_notes' ORDER BY "
                         "CONSTRAINT_NAME, ORDINAL_POSITION"),
        ("cv_ccu_notes", "SELECT CONSTRAINT_NAME, COLUMN_NAME FROM INFORMATION_SCHEMA.CONSTRAINT_COLUMN_USAGE WHERE "
                         "TABLE_NAME = 'order_notes' ORDER BY CONSTRAINT_NAME, COLUMN_NAME"),
        ("cv_ccu_fk_join", "SELECT ccu.COLUMN_NAME FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc JOIN "
                           "INFORMATION_SCHEMA.CONSTRAINT_COLUMN_USAGE ccu ON ccu.CONSTRAINT_NAME = tc.CONSTRAINT_NAME "
                           "WHERE tc.CONSTRAINT_TYPE = 'FOREIGN KEY' AND tc.TABLE_NAME = 'order_notes' ORDER BY "
                           "ccu.COLUMN_NAME"),
        ("cv_ccu_referenced", "SELECT TABLE_NAME, COLUMN_NAME, CONSTRAINT_NAME FROM "
                              "INFORMATION_SCHEMA.CONSTRAINT_COLUMN_USAGE WHERE TABLE_NAME IN ('customers', "
                              "'order_lines') ORDER BY TABLE_NAME, COLUMN_NAME"),
        ("cv_rc_notes", "SELECT CONSTRAINT_NAME, UNIQUE_CONSTRAINT_NAME, MATCH_OPTION, UPDATE_RULE, DELETE_RULE FROM "
                        "INFORMATION_SCHEMA.REFERENTIAL_CONSTRAINTS ORDER BY CONSTRAINT_NAME"),
        ("cv_fk_idiom", "SELECT kcu.CONSTRAINT_NAME, kcu.COLUMN_NAME, kcu2.TABLE_NAME AS ref_table, kcu2.COLUMN_NAME "
                        "AS ref_column FROM INFORMATION_SCHEMA.REFERENTIAL_CONSTRAINTS rc JOIN "
                        "INFORMATION_SCHEMA.KEY_COLUMN_USAGE kcu ON kcu.CONSTRAINT_NAME = rc.CONSTRAINT_NAME JOIN "
                        "INFORMATION_SCHEMA.KEY_COLUMN_USAGE kcu2 ON kcu2.CONSTRAINT_NAME = rc.UNIQUE_CONSTRAINT_NAME "
                        "AND kcu2.ORDINAL_POSITION = kcu.ORDINAL_POSITION WHERE kcu.TABLE_NAME = 'order_notes' ORDER "
                        "BY kcu.CONSTRAINT_NAME, kcu.ORDINAL_POSITION"),
        ("cv_pk_idiom", "SELECT k.COLUMN_NAME FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS t JOIN "
                        "INFORMATION_SCHEMA.KEY_COLUMN_USAGE k ON k.CONSTRAINT_NAME = t.CONSTRAINT_NAME AND "
                        "k.TABLE_NAME = t.TABLE_NAME WHERE t.CONSTRAINT_TYPE = 'PRIMARY KEY' AND t.TABLE_NAME = "
                        "'order_lines' ORDER BY k.ORDINAL_POSITION"),
    ]
    return [case2(cid, tsql, ["Q20"], "The INFORMATION_SCHEMA constraint views (SQL Server rows)",
                  refuse={"oracle": "R32"}, db="query") for cid, tsql in rows]


# -- N3: a LIKE that never matches, or an empty pattern, stays three-valued (NOT keeps a NULL row out) ----------------
# Row 4 is NULL; row 2 ('') is left out ('' is NULL on Oracle: W01). SQL Server: NULL LIKE p is UNKNOWN, and NOT
# UNKNOWN is UNKNOWN. 'a[b' has an unclosed set: it never matches on SQL Server.

LIKE3_PATTERNS = {"empty": "''", "open": "'a[b'"}
LIKE3_FORMS = {
    "not_like": "SELECT id FROM v WHERE id <> 2 AND NOT (s LIKE {p}) ORDER BY id",
    "not_not_like": "SELECT id FROM v WHERE id <> 2 AND NOT (s NOT LIKE {p}) ORDER BY id",
    "case_not": "SELECT id, CASE WHEN NOT (s LIKE {p}) THEN 1 ELSE 0 END AS k FROM v WHERE id <> 2 ORDER BY id",
}


def like_three_valued_cases():
    out = []
    for type_name, dtype in (("varchar", "varchar(5)"), ("char", "char(4)"), ("nvarchar", "nvarchar(5)")):
        for pat_name, pattern in LIKE3_PATTERNS.items():
            for form_name, form in LIKE3_FORMS.items():
                tsql = BLANK_ROWS.format(t=dtype) + " " + form.format(p=pattern)
                out.append(case2("l3_%s_%s_%s" % (type_name, pat_name, form_name), tsql, ["T01"],
                                 "A LIKE that the targets rewrite keeps NULL as UNKNOWN under NOT"))
    more = [
        ("l3_status_not_empty", "SELECT order_id FROM orders WHERE NOT (status LIKE '') ORDER BY order_id"),
        ("l3_status_not_not_empty", "SELECT order_id FROM orders WHERE NOT (status NOT LIKE '') ORDER BY order_id"),
        ("l3_status_not_open", "SELECT order_id FROM orders WHERE NOT (status LIKE 'P[AI') ORDER BY order_id"),
        ("l3_name_not_empty", "SELECT customer_id FROM customers WHERE NOT (name LIKE '') AND customer_id <> 4 "
                              "ORDER BY customer_id"),
        ("l3_note_not_open", "SELECT customer_id FROM customers WHERE NOT (note LIKE N'x[y') AND customer_id <> 4 "
                             "ORDER BY customer_id"),
    ]
    out.extend(case2(cid, tsql, ["T01"], "A LIKE that the targets rewrite keeps NULL as UNKNOWN "
                     "under NOT") for cid, tsql in more)
    return out


# -- N4: a correlated subquery that reads a merged GROUP BY key, the key or the reference unqualified -----------------

def outer_key2_cases():
    sub = "(SELECT COUNT(*) FROM customers c2 WHERE c2.city = c.city)"
    rows = [
        ("gk2_key_unqualified", "SELECT COUNT(*) AS g, SUM(x.n) AS s FROM (SELECT city, %s AS n FROM customers c GROUP "
                                "BY city) x" % sub),
        ("gk2_ref_unqualified", "SELECT COUNT(*) AS g, SUM(x.n) AS s FROM (SELECT c.city, (SELECT COUNT(*) FROM orders "
                                "o WHERE o.order_no <> city) AS n FROM customers c GROUP BY c.city) x"),
        ("gk2_both_unqualified", "SELECT COUNT(*) AS g, SUM(x.n) AS s FROM (SELECT city, (SELECT COUNT(*) FROM orders "
                                 "o WHERE o.order_no <> city) AS n FROM customers GROUP BY city) x"),
        ("gk2_having_unqualified", "SELECT COUNT(*) AS g FROM (SELECT city FROM customers c GROUP BY city HAVING "
                                   "EXISTS (SELECT 1 FROM orders o JOIN customers c3 ON c3.customer_id = "
                                   "o.customer_id WHERE c3.city = c.city AND o.status = 'NEW')) x"),
        ("gk2_order_unqualified", "SELECT TOP 3 COUNT(*) AS n FROM customers c GROUP BY city ORDER BY (SELECT COUNT(*) "
                                  "FROM customers c2 WHERE c2.city = c.city) DESC, COUNT(*) DESC"),
        ("gk2_distinct_unqualified", "SELECT COUNT(*) AS g, SUM(x.n) AS s FROM (SELECT DISTINCT city, %s AS n FROM "
                                     "customers c) x" % sub),
    ]
    return [case2(cid, tsql, ["T05", "T02"], "A subquery reads a merged GROUP BY key (unqualified)")
            for cid, tsql in rows]


# -- N5: ``*`` of a select that merges rows over an APPLY source or a table function ----------------------------------

APPLY_CITY = "(SELECT c.city FROM customers c WHERE c.customer_id = k.customer_id) x"


def star_apply_cases():
    rows = [
        ("sa_cross_apply", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT x.* FROM customers k CROSS APPLY %s WHERE "
                           "k.customer_id IN (1, 2)) y" % APPLY_CITY),
        ("sa_outer_apply", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT x.* FROM customers k OUTER APPLY %s WHERE "
                           "k.customer_id IN (1, 2)) y" % APPLY_CITY),
        ("sa_star_all", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT * FROM (SELECT 1 AS one) k CROSS APPLY (SELECT "
                        "city FROM customers WHERE customer_id IN (1, 2)) x) y"),
        ("sa_top1", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT * FROM (SELECT DISTINCT status AS st FROM orders WHERE "
                    "order_id IN (1001, 1002)) o CROSS APPLY (SELECT TOP 1 c.city FROM customers c WHERE "
                    "c.customer_id IN (1, 2) ORDER BY c.city) x) y"),
        ("sa_union", "SELECT COUNT(*) AS n FROM (SELECT x.* FROM customers k CROSS APPLY %s WHERE k.customer_id = 1 "
                     "UNION SELECT x.* FROM customers k CROSS APPLY %s WHERE k.customer_id = 2) u" % (APPLY_CITY,
                                                                                                       APPLY_CITY)),
        ("sa_int_control", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT x.* FROM customers k CROSS APPLY (SELECT "
                           "o.customer_id FROM orders o WHERE o.customer_id = k.customer_id) x) y"),
    ]
    out = [case2(cid, tsql, ["T05", "Q07"], "* of a select that merges rows over APPLY")
           for cid, tsql in rows]
    out.append(case2("sa_string_split", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT * FROM STRING_SPLIT('a,A,a ', "
                     "',')) s", ["T05"], "* of a table function in a DISTINCT select; the columns of "
                     "STRING_SPLIT are known, so * expands "
                     "and the DISTINCT folds on both targets (on Oracle S22 of P2 writes it as a derived table); * of "
                     "another table function is refused (R25)"))
    return out


# -- N6: a text key with COLLATE (GROUP BY, DISTINCT, UNION, PARTITION BY) ---------------------------------------------
# 'Paris', 'Paris ', 'PARIS', 'paris': *_CS_* and *_BIN2 make three groups (trailing blanks still ignored), *_CI_* one.

COLLATE_ROWS = ("WITH v AS (SELECT 1 AS id, CAST('Paris' AS varchar(10)) AS s UNION ALL SELECT 2, CAST('Paris ' AS "
                "varchar(10)) UNION ALL SELECT 3, CAST('PARIS' AS varchar(10)) UNION ALL SELECT 4, CAST('paris' AS "
                "varchar(10)))")
COLLATIONS = {"cs": "Latin1_General_CS_AS", "ci": "Latin1_General_CI_AS", "bin2": "Latin1_General_BIN2"}
COLLATE_FORMS = {
    "partition": "SELECT id, COUNT(*) OVER (PARTITION BY s COLLATE {c}) AS n FROM v ORDER BY id",
    "group": "SELECT COUNT(*) AS g, SUM(n) AS s FROM (SELECT s COLLATE {c} AS k, COUNT(*) AS n FROM v GROUP BY s "
             "COLLATE {c}) x",
    "distinct": "SELECT COUNT(*) AS g FROM (SELECT DISTINCT s COLLATE {c} AS k FROM v) x",
    "union": "SELECT COUNT(*) AS g FROM (SELECT s COLLATE {c} AS k FROM v WHERE id <= 2 UNION SELECT s COLLATE {c} "
             "FROM v WHERE id > 2) x",
    "distinct_window": "SELECT COUNT(*) AS g, MAX(w) AS w FROM (SELECT DISTINCT s COLLATE {c} AS k, COUNT(*) OVER () "
                       "AS w FROM v) x",
    "except": "SELECT COUNT(*) AS g FROM (SELECT s COLLATE {c} AS k FROM v WHERE id <> 3 EXCEPT SELECT s COLLATE {c} "
              "FROM v WHERE id = 4) x",
}


def collate_key_cases():
    out = []
    for coll_name, collation in COLLATIONS.items():
        for form_name, form in COLLATE_FORMS.items():
            tsql = COLLATE_ROWS + " " + form.format(c=collation)
            out.append(case2("ck_%s_%s" % (form_name, coll_name), tsql, ["T05", "T06"],
                             "A text key with COLLATE groups as the collation says"))
    return out


# -- N7: OBJECT_ID of a name that an Oracle trigger or a materialized view shares (private query database) ------------

def object_shadow_cases():
    rows = [
        ("os_trigger_columns", "SELECT COUNT(*) AS n FROM sys.columns WHERE object_id = OBJECT_ID('order_notes')"),
        ("os_trigger_name", "SELECT OBJECT_NAME(OBJECT_ID('order_notes')) AS n"),
        ("os_mview_columns", "SELECT COUNT(*) AS n FROM sys.columns WHERE object_id = OBJECT_ID('mv_notes')"),
        ("os_typed_control", "SELECT COUNT(*) AS n FROM sys.columns WHERE object_id = OBJECT_ID('order_notes', 'U')"),
        ("os_table_columns", "SELECT COUNT(*) AS n FROM sys.columns WHERE object_id = OBJECT_ID('dbo.orders')"),
    ]
    return [case2(cid, tsql, ["Q21", "Q22"], "OBJECT_ID of a name that a trigger or a materialized "
                  "view shares", db="query") for cid, tsql in rows]


# -- N8: a text order of nvarchar values with a hyphen or an apostrophe (SQL Server word sort) -----------------------
# name holds "O'Brien Parts": SQL Server sorts nvarchar text with the hyphen and the apostrophe almost ignored (word
# sort), varchar text of a SQL collation with them as symbols (string sort).

def word_sort_cases():
    rows = [
        ("ws_name_lt_ob", "SELECT customer_id FROM customers WHERE name < 'OB' AND customer_id <> 4 ORDER BY "
                          "customer_id"),
        ("ws_name_gt_o_z", "SELECT customer_id FROM customers WHERE name > 'O-Z' AND customer_id <> 4 ORDER BY "
                           "customer_id"),
        ("ws_name_between", "SELECT customer_id FROM customers WHERE name BETWEEN 'NZ' AND 'OB' ORDER BY customer_id"),
        ("ws_literals", "SELECT CASE WHEN N'O''Brien' < N'OB' THEN 1 ELSE 0 END AS a, CASE WHEN 'O''Brien' < 'OB' THEN "
                        "1 ELSE 0 END AS b, CASE WHEN N'co-op' < N'coop' THEN 1 ELSE 0 END AS c, CASE WHEN N'co-op' < "
                        "N'cop' THEN 1 ELSE 0 END AS d"),
        ("ws_order_values", "SELECT n FROM (VALUES (N'coop'), (N'co-op'), (N'cop'), (N'co op'), (N'cooq')) v(n) ORDER "
                            "BY n"),
        ("ws_order_varchar", "SELECT n FROM (VALUES ('coop'), ('co-op'), ('cop'), ('cooq')) v(n) ORDER BY n"),
    ]
    return [case2(cid, tsql, ["T02", "T03"], "A text order with a hyphen or an apostrophe")
            for cid, tsql in rows]


# -- the inputs of the reports themselves --------------------------
# Each input that no earlier case holds as written. An input whose result shows a member of a merged group (chosen by
# the SQL Server plan) is counted instead.

LEFT_ORDERS = "FROM customers c LEFT JOIN orders o ON o.customer_id = c.customer_id"


def reported_input_cases():
    rows = [
        # reported inputs: meaning
        ("v_m2_partition", "SELECT customer_id, COUNT(*) OVER (PARTITION BY city) AS n FROM customers WHERE "
                           "customer_id IN (1, 2) ORDER BY customer_id", ["T05"], {}),
        ("v_m3_star", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT * FROM (SELECT city, state FROM customers WHERE "
                      "customer_id IN (1, 2)) d) x", ["T05"], {}),
        ("v_m7_kcu", "SELECT column_name FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE WHERE table_name = 'orders'",
         ["Q20"], {"refuse": {"oracle": "R32"}}),
        ("v_m9_columns", "SELECT name FROM sys.columns WHERE object_id = OBJECT_ID('dbo.orders')", ["Q21", "Q22"],
         {}),
        # reported inputs: output
        ("v_o1_count_distinct", "SELECT c.customer_id, COUNT(DISTINCT o.order_no) AS n %s GROUP BY c.customer_id"
         % LEFT_ORDERS, ["T02"], {}),
        ("v_o1_neq", "SELECT c.customer_id %s WHERE o.order_no <> 'X' ORDER BY c.customer_id" % LEFT_ORDERS, ["T02"],
         {}),
        ("v_o1_not_like", "SELECT c.customer_id %s WHERE o.order_no NOT LIKE 'A%%1' ORDER BY c.customer_id"
         % LEFT_ORDERS, ["T01", "T02"], {}),
        ("v_o1_in_blank", "SELECT c.customer_id %s WHERE o.order_no IN ('', 'A1') ORDER BY c.customer_id"
         % LEFT_ORDERS, ["T02"], {}),
        ("v_o1_case_blank", "SELECT c.customer_id, CASE o.order_no WHEN '' THEN 'blank' ELSE 'other' END AS k %s "
                            "ORDER BY c.customer_id, k" % LEFT_ORDERS, ["T02"], {}),
        ("v_o1_right_neq", "SELECT c.customer_id FROM orders o RIGHT JOIN customers c ON o.customer_id = "
                           "c.customer_id WHERE o.order_no <> 'X' ORDER BY c.customer_id", ["T02"], {}),
        ("v_o3_objects", "SELECT OBJECT_NAME(object_id) AS n FROM sys.objects WHERE type = 'U'", ["Q21", "Q22"], {}),
        ("v_o3_views", "SELECT OBJECT_NAME(object_id) AS n FROM sys.views", ["Q21", "Q22"], {"db": "query"}),
        ("v_o5_partition", "SELECT city, COUNT(*) OVER (PARTITION BY city) AS n FROM customers", ["T05"], {}),
        ("v_o7_star_order", "SELECT DISTINCT * FROM (SELECT customer_id, city FROM customers) c ORDER BY city, "
                            "customer_id", ["T05", "T03"], {}),
        # window inputs
        ("v_n1_in", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT city, COUNT(*) OVER () AS w FROM customers WHERE city "
                    "IN (SELECT city FROM customers GROUP BY city HAVING COUNT(*) > 1)) x", ["T05"], {}),
        ("v_n1_derived", "SELECT COUNT(*) AS c, SUM(n) AS sn, MAX(w) AS w FROM (SELECT DISTINCT g.city, g.n, COUNT(*) "
                         "OVER () AS w FROM (SELECT city, COUNT(*) AS n FROM customers GROUP BY city) g) x", ["T05"],
         {}),
        ("v_n1_cte", "WITH s AS (SELECT city, COUNT(*) AS n FROM customers GROUP BY city) SELECT COUNT(*) AS c, "
                     "SUM(n) AS sn, MAX(w) AS w FROM (SELECT DISTINCT city, n, COUNT(*) OVER () AS w FROM s) x",
         ["T05"], {}),
        ("v_n1_scalar", "SELECT COUNT(*) AS c, MAX(n) AS n FROM (SELECT DISTINCT c.city, (SELECT COUNT(*) FROM "
                        "(SELECT DISTINCT status FROM orders) x) AS n FROM customers c) y", ["T05"], {}),
        ("v_n1_top_percent", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT TOP 50 PERCENT city, COUNT(*) OVER () AS w "
                             "FROM customers ORDER BY city) x", ["Q02", "T05"], {}),
        ("v_n3_city", "SELECT customer_id FROM customers WHERE NOT (city LIKE '') ORDER BY customer_id", ["T01"], {}),
        ("v_n3_name", "SELECT customer_id FROM customers WHERE NOT (name LIKE '') ORDER BY customer_id", ["T01"], {}),
        ("v_n4_key", "SELECT COUNT(*) AS g, SUM(n) AS s FROM (SELECT city, (SELECT COUNT(*) FROM customers c2 WHERE "
                     "c2.city = c.city) AS n FROM customers c GROUP BY city) x", ["T05"], {}),
        ("v_n6_partition", "SELECT customer_id, COUNT(*) OVER (PARTITION BY city COLLATE Latin1_General_CS_AS) AS n "
                           "FROM customers ORDER BY customer_id", ["T05", "T06"], {}),
        ("v_n6_partition_ci", "SELECT customer_id, COUNT(*) OVER (PARTITION BY city COLLATE Latin1_General_CI_AS) AS "
                              "n FROM customers ORDER BY customer_id", ["T05", "T06"], {}),
    ]
    return [case2(cid, tsql, rules, "An input of the reports as written", **kw)
            for cid, tsql, rules, kw in rows]


def reported_schema_cases():
    """The PostgreSQL inputs of the reports (schemas category, PostgreSQL only). The SQL Server schemas probe database has
    the PostgreSQL tables without their constraints, so the constraint view case keeps its translation as a golden text and
    states the difference (the order_notes cases of the query category prove the rows)."""
    price = "SELECT id, standard_price FROM product_product ORDER BY id"
    fk = ("SELECT ccu.COLUMN_NAME FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc JOIN "
          "INFORMATION_SCHEMA.CONSTRAINT_COLUMN_USAGE ccu ON ccu.CONSTRAINT_NAME = tc.CONSTRAINT_NAME WHERE "
          "tc.CONSTRAINT_TYPE = 'FOREIGN KEY' AND tc.TABLE_NAME = 'sale_order_line'")
    return [
        case2("v_o2_price_arith", "UPDATE product_product SET standard_price = standard_price * 1.1 WHERE id = 5",
              ["O02", "O03"], "An input of the reports as written (O03 keeps the other keys)",
              mode="write", check=price, category="schemas", skip={"oracle": PG_ONLY}, golden=True),
        case2("v_n2_ccu_fk", fk, ["Q20"], "A reported PostgreSQL input (FOREIGN KEY columns)",
              category="schemas", skip={"oracle": PG_ONLY}, golden=True,
              known={"postgres": "fixture_limit: the SQL Server schemas probe database has no constraints (the "
                                 "query cases class_cv_* prove the rows on order_notes)"}),
    ]


# == =======================================

# -- Q1: a column of a source that the type pass cannot type ---------------------------------------------
# SQLGlot types the columns of a derived table and of a CTE, but not the columns of a CROSS / OUTER APPLY query, of an
# APPLY VALUES list or of STRING_SPLIT. Such a column had no type, so the T rules did not fold it: DISTINCT, GROUP BY,
# COUNT(DISTINCT), PARTITION BY, ORDER BY and MIN / MAX kept 'PAID', 'paid' and 'Paid ' apart. The sources are the
# rows of APPLY_SOURCES, the operations the rows of APPLY_OPS; a merged result is counted (which member of a merged
# group SQL Server shows depends on its plan). ``{c}`` is the column, ``{t}`` a column that orders the ties.

APPLY_CROSS = ("FROM customers c CROSS APPLY (SELECT o.status FROM orders o WHERE o.customer_id = c.customer_id) x")
APPLY_SOURCES = {
    # name: (FROM clause, column, tie column)
    "cross": (APPLY_CROSS, "x.status", "c.customer_id"),
    "outer_top1": ("FROM customers c OUTER APPLY (SELECT TOP 1 o.status FROM orders o WHERE o.customer_id = "
                   "c.customer_id ORDER BY o.order_id) x", "x.status", "c.customer_id"),
    "values": ("FROM orders o CROSS APPLY (VALUES (o.status), (o.order_no)) x (status)", "x.status", "o.order_id"),
    "collist": ("FROM customers c CROSS APPLY (SELECT o.status AS s FROM orders o WHERE o.customer_id = "
                "c.customer_id) x (status)", "x.status", "c.customer_id"),
    "chain": ("FROM customers c CROSS APPLY (SELECT o.status AS st FROM orders o WHERE o.customer_id = "
              "c.customer_id) y CROSS APPLY (SELECT y.st AS status) x", "x.status", "c.customer_id"),
    "union": ("FROM customers c CROSS APPLY (SELECT o.status FROM orders o WHERE o.customer_id = c.customer_id UNION "
              "ALL SELECT c.city) x", "x.status", "c.customer_id"),
    "derived": ("FROM (SELECT c.customer_id, a.status FROM customers c CROSS APPLY (SELECT o.status FROM orders o "
                "WHERE o.customer_id = c.customer_id) a) x", "x.status", "x.customer_id"),
    "split": ("FROM orders o CROSS APPLY STRING_SPLIT(o.status, ',') x", "x.value", "o.order_id"),
    "bare": (APPLY_CROSS, "status", "c.customer_id"),
}
APPLY_OPS = {
    # name: (T-SQL, rules, ordered)
    "distinct": ("SELECT COUNT(*) AS n FROM (SELECT DISTINCT {c} AS k {f}) z", ["T05"], None),
    "group": ("SELECT COUNT(*) AS g, SUM(n) AS s FROM (SELECT {c} AS k, COUNT(*) AS n {f} GROUP BY {c}) z", ["T05"],
              None),
    "count_distinct": ("SELECT COUNT(DISTINCT {c}) AS n {f}", ["T02"], None),
    "partition": ("SELECT COUNT(DISTINCT w) AS dw, SUM(w) AS sw FROM (SELECT COUNT(*) OVER (PARTITION BY {c}) AS w "
                  "{f}) z", ["T05"], None),
    "order": ("SELECT {c} AS k, {t} AS t {f} ORDER BY {c}, {t}", ["T03"], True),
    "min_max": ("SELECT MIN({c}) AS lo, MAX({c}) AS hi {f}", ["T04"], None),
    "group_order": ("SELECT COUNT(*) AS g FROM (SELECT TOP 100 {c} AS k, COUNT(*) AS n {f} GROUP BY {c} ORDER BY {c}) "
                    "z", ["T05", "T03"], None),
    "column_eq": ("SELECT COUNT(*) AS n {f} JOIN orders o2 ON o2.order_id = 1003 WHERE {c} = o2.status", ["T02"],
                  None),
    "union_control": ("SELECT COUNT(*) AS n FROM (SELECT {c} AS k {f} UNION SELECT 'PAID') z", ["T05"], None),
    "literal_control": ("SELECT COUNT(*) AS n {f} WHERE {c} = 'paid'", ["T02"], None),
}


def apply_type_cases():
    out = []
    for src_name, (from_, column, tie) in APPLY_SOURCES.items():
        for op_name, (form, rules, ordered) in APPLY_OPS.items():
            if src_name == "bare" and op_name == "column_eq":
                continue  # o2.status makes the bare name ambiguous (Msg 209)
            tsql = form.format(c=column, t=tie, f=from_)
            out.append(case2("ap_%s_%s" % (src_name, op_name), tsql, rules + ["Q07"],
                               " A text column of an APPLY or STRING_SPLIT source",
                               ordered=ordered))
    # the inputs of the report on the fixture tables, the merged rows counted
    rows = [
        ("ap_b2_distinct_cross", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT x.status FROM customers c CROSS APPLY "
                                 "(SELECT o.status FROM orders o WHERE o.customer_id = c.customer_id) x WHERE x.status "
                                 "IS NOT NULL) z"),
        ("ap_b2_distinct_outer", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT x.status FROM customers c OUTER APPLY "
                                 "(SELECT TOP 1 o.status FROM orders o WHERE o.customer_id = c.customer_id ORDER BY "
                                 "o.order_id) x) z"),
        ("ap_b2_group_cross", "SELECT COUNT(*) AS g, SUM(n) AS s FROM (SELECT x.status, COUNT(*) AS n FROM customers c "
                              "CROSS APPLY (SELECT o.status FROM orders o WHERE o.customer_id = c.customer_id) x WHERE "
                              "x.status IS NOT NULL GROUP BY x.status) z"),
        ("ap_b2_count_distinct", "SELECT COUNT(DISTINCT x.status) AS n FROM customers c CROSS APPLY (SELECT o.status "
                                 "FROM orders o WHERE o.customer_id = c.customer_id) x"),
        ("ap_b2_values_literals", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT v.s FROM orders o CROSS APPLY (VALUES "
                                  "('A'), ('a'), ('a ')) v (s) WHERE o.order_id = 1001) z"),
        ("ap_b2_outer_column_control", "SELECT DISTINCT c.city FROM customers c CROSS APPLY (SELECT TOP 1 o.order_id "
                                       "FROM orders o WHERE o.customer_id = c.customer_id ORDER BY o.order_id) x WHERE "
                                       "c.customer_id IN (1, 3, 6)"),
        ("ap_split_from", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT value FROM STRING_SPLIT('a,A,a ,b', ',')) z"),
        ("ap_split_from_alias", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT s.value FROM STRING_SPLIT('a,A,a ,b', ',') "
                                "s) z"),
        ("ap_int_control", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT x.customer_id FROM customers c CROSS APPLY "
                           "(SELECT o.customer_id FROM orders o WHERE o.customer_id = c.customer_id) x) z"),
        ("ap_union_number_control", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT x.k FROM customers c CROSS APPLY "
                                    "(SELECT o.order_id AS k FROM orders o WHERE o.customer_id = c.customer_id UNION "
                                    "ALL SELECT c.customer_id) x) z"),
        ("ap_correlated_key", "SELECT COUNT(*) AS g, SUM(n) AS s FROM (SELECT x.status, (SELECT COUNT(*) FROM orders "
                              "o3 WHERE o3.status = x.status) AS n FROM customers c CROSS APPLY (SELECT o.status FROM "
                              "orders o WHERE o.customer_id = c.customer_id) x GROUP BY x.status) z"),
        ("ap_cte_over_apply", "WITH s AS (SELECT x.status FROM customers c CROSS APPLY (SELECT o.status FROM orders o "
                              "WHERE o.customer_id = c.customer_id) x) SELECT COUNT(*) AS n FROM (SELECT DISTINCT "
                              "status FROM s) z"),
    ]
    out.extend(case2(cid, tsql, ["T05", "T02", "Q07"], " A text column of an APPLY source "
                       "(report input or control)") for cid, tsql in rows)
    out.append(case2("ap_star_openjson_refused", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT x.* FROM customers c "
                       "CROSS APPLY OPENJSON(N'[\"a\",\"A\"]') x WHERE c.customer_id = 1) s", ["T05", "Q07"],
                       " * of a table function other than STRING_SPLIT in a DISTINCT select "
                       "stays refused (its columns are unknown)", refuse={"oracle": "R25", "postgres": "R25"}))
    return out


# -- Q2: the columns and the name of a PIVOT / UNPIVOT result ---------------------------------------------
# Oracle keeps the PIVOT / UNPIVOT clause on its source: a T rule that qualified a column of the result (the ORDER BY
# MIN of T05) or expanded its * used the table or derived table under the clause (ORA-00904: "QSALES"."QN"). SQL Server
# labels an UNPIVOT row with the name of the source column as the source spells it (the catalogue name, the alias of a
# derived table, the column list of a CTE), not as the IN list spells it, and its * shows the value column before the
# name column.

UNPIVOT_V1_SOURCES = {
    # name: (WITH prefix, FROM clause, a text column of the source or None)
    "table": ("", "FROM orders UNPIVOT (v FOR k IN (order_id, customer_id)) u", "status"),
    "table_case": ("", "FROM orders UNPIVOT (v FOR k IN (ORDER_ID, [Customer_Id])) u", "status"),
    "table_alias": ("", "FROM orders AS t UNPIVOT (v FOR k IN (order_id, customer_id)) u", "status"),
    "derived": ("", "FROM (SELECT order_id AS Oid, customer_id AS CID, status FROM orders) s UNPIVOT (v FOR k IN (oid, "
                "cid)) u", "status"),
    "cte": ("WITH s (Oid, Cid, st) AS (SELECT order_id, customer_id, status FROM orders) ", "FROM s UNPIVOT (v FOR k "
            "IN (OID, cid)) u", "st"),
    "constant": ("", "FROM (SELECT status, 1 AS a, 1 AS b FROM orders) s UNPIVOT (v FOR k IN (a, b)) u", "status"),
}
UNPIVOT_OPS = {
    # name: (T-SQL after the WITH prefix, ordered, needs a text column)
    "group_order": ("SELECT k, COUNT(*) AS n {f} GROUP BY k ORDER BY k", True, False),
    "group_order_qualified": ("SELECT u.k, COUNT(*) AS n {f} GROUP BY u.k ORDER BY u.k", True, False),
    "distinct_order": ("SELECT DISTINCT k {f} ORDER BY k", True, False),
    "order": ("SELECT k, v {f} WHERE v IN (1, 2, 1001, 1002) ORDER BY k, v", True, False),
    "star": ("SELECT * {f} WHERE v IN (13, 1012) ORDER BY v, k", True, False),
    "distinct_star": ("SELECT COUNT(*) AS n FROM (SELECT DISTINCT * {f}) z", None, False),
    "text_group_order": ("SELECT COUNT(*) AS g, SUM(n) AS s FROM (SELECT TOP 100 {s}, COUNT(*) AS n {f} GROUP BY {s} "
                         "ORDER BY {s}) z", None, True),
    "text_distinct": ("SELECT COUNT(*) AS n FROM (SELECT DISTINCT {s}, k {f}) z", None, True),
}
PIVOT_V1_SOURCE = ("FROM (SELECT customer_id, status, order_no FROM orders WHERE customer_id IS NOT NULL) s PIVOT "
                "(MAX(order_no) FOR status IN ([PAID], [NEW])) p")
PIVOT_ROWS = [
    ("pv_text_cell_group_order", "SELECT [PAID], COUNT(*) AS n %s GROUP BY [PAID] ORDER BY [PAID]" % PIVOT_V1_SOURCE),
    ("pv_text_cell_distinct_order", "SELECT DISTINCT [NEW] %s ORDER BY [NEW]" % PIVOT_V1_SOURCE),
    ("pv_distinct_star", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT * %s) z" % PIVOT_V1_SOURCE),
    ("pv_star", "SELECT * %s ORDER BY customer_id" % PIVOT_V1_SOURCE),
    ("pv_qualified_control", "SELECT p.[PAID], COUNT(*) AS n %s GROUP BY p.[PAID] ORDER BY p.[PAID]" % PIVOT_V1_SOURCE),
]


def pivot_shape_cases():
    out = []
    for src_name, (with_, from_, text) in UNPIVOT_V1_SOURCES.items():
        for op_name, (form, ordered, needs_text) in UNPIVOT_OPS.items():
            if (needs_text and text is None) or (src_name == "constant" and op_name in ("star", "order")):
                continue  # every value of the constant source is 1: no row of these filters
            if src_name.startswith("table") and op_name == "distinct_star":
                continue  # orders.remarks is a CLOB on Oracle (a T05 * over a CLOB: not covered here); products below
            tsql = with_ + form.format(f=from_, s=text)
            out.append(case2("up_%s_%s" % (src_name, op_name), tsql, ["Q19", "T05", "T03"],
                               " The columns, the name and the labels of an UNPIVOT result",
                               ordered=ordered))
    products = "FROM products UNPIVOT (amt FOR qn IN (parent_id, qty_on_hand)) u"
    out.append(case2("up_products_distinct_star", "SELECT COUNT(*) AS n FROM (SELECT DISTINCT * %s) z" % products,
                       ["Q19", "T05"], " DISTINCT * of an UNPIVOT of a catalogue table"))
    out.append(case2("up_products_star", "SELECT * %s WHERE product_id IN (3, 5) ORDER BY product_id, qn" % products,
                       ["Q19"], " * of an UNPIVOT of a catalogue table (the value column "
                       "before the name column)", ordered=True))
    # the input of the report on a fixture table
    out.append(case2("up_b3_group_order", "SELECT qn, COUNT(*) AS n FROM products UNPIVOT (amt FOR qn IN "
                       "(parent_id, qty_on_hand)) u GROUP BY qn ORDER BY qn", ["Q19", "T05", "T03"],
                       "The report input (GROUP BY and ORDER BY of the UNPIVOT name column)",
                       ordered=True))
    out.extend(case2(cid, tsql, ["Q18", "T05", "T03"], " The columns and the name of a PIVOT "
                       "result", ordered=True if " ORDER BY " in tsql and not tsql.startswith("SELECT COUNT") else None)
               for cid, tsql in PIVOT_ROWS)
    return out



# -- small forms of the reports: a * of a set operation, SELECT * without FROM, TOP .. PERCENT INTO ----

ORACLE_DDL_SKIP = ("SELECT .. INTO is DDL on Oracle (CREATE TABLE .. AS, M16), which commits: not on the shared "
                   "fixture (dml/s01_select_into_new_table proves M16 on a private database)")


def small_form_cases():
    two = "SELECT * FROM products WHERE product_id < 3 UNION ALL SELECT * FROM products WHERE product_id > 12"
    cities = ("SELECT * FROM (SELECT customer_id, city FROM customers) c WHERE customer_id IN (1, 2) UNION ALL SELECT "
              "* FROM (SELECT customer_id, city FROM customers) d WHERE customer_id IN (7, 11)")
    rows = [
        ("fu_set_star_order", two + " ORDER BY product_id", ["T03"], {}),
        ("fu_set_star_order_desc", two + " ORDER BY qty_on_hand DESC, product_id", ["T03"], {}),
        ("fu_set_star_order_text", cities + " ORDER BY city, customer_id", ["T03"], {}),
        ("fu_set_star_qualified", "SELECT p.* FROM products p WHERE p.product_id < 3 UNION ALL SELECT * FROM products "
                                  "WHERE product_id > 12 ORDER BY product_id", ["T03"], {}),
        ("fu_set_star_except", "SELECT * FROM products WHERE product_id < 5 EXCEPT SELECT * FROM products WHERE "
                               "product_id = 2 ORDER BY product_id", ["T03", "Q11"], {}),
        ("fu_set_star_position_control", two + " ORDER BY 1", ["T03"], {}),
        ("fu_nofrom_star", "SELECT *", ["Q01"], {"refuse": {"oracle": "R25", "postgres": "R25"}}),
        ("fu_nofrom_distinct_star", "SELECT DISTINCT *", ["Q01"], {"refuse": {"oracle": "R25", "postgres": "R25"}}),
        ("fu_nofrom_control", "SELECT 1 AS one", ["Q01"], {}),
        ("fu_top_percent_into", "SELECT TOP 10 PERCENT order_id, status INTO t_top_pct FROM orders ORDER BY order_id",
         ["Q02", "M16"], {"mode": "write", "check": "SELECT order_id, status FROM t_top_pct ORDER BY order_id",
                          "skip": {"oracle": ORACLE_DDL_SKIP}}),
    ]
    out = []
    for cid, tsql, rules, kw in rows:
        ordered = True if " ORDER BY " in tsql and kw.get("mode") != "write" else None
        out.append(case2(cid, tsql, rules, "A small form of the reports",
                         ordered=ordered, **kw))
    return out

def composed_form_cases():
    """The classes that the composed gates found. EXISTS (SELECT *) without FROM runs on SQL Server (two owners of the Msg 263 refusal, one of
    which refused it); a text operand of + - * / % with a number converts to the type of the number (fuzzer seed
    1965408100: '5' / 2 was 2.5 on Oracle); ISNULL / COALESCE of texts stops at a '' literal (seed 3279175616: 'none'
    on Oracle where SQL Server gives '')."""
    blank_known = "empty_vs_null: '' is NULL on Oracle (W01)"
    rows = [
        ("exists_star_no_from", "SELECT 1 AS a WHERE EXISTS (SELECT *)", ["Q01"], {}),
        ("ex_not_star", "SELECT 1 AS a WHERE NOT EXISTS (SELECT *)", ["Q01"], {}),
        ("ex_distinct_star", "SELECT CASE WHEN EXISTS (SELECT DISTINCT *) THEN 1 ELSE 0 END AS e", ["Q01"], {}),
        ("ex_top_star", "SELECT 1 AS a WHERE EXISTS (SELECT TOP 1 *)", ["Q01"], {}),
        ("ex_star_false", "SELECT 1 AS a WHERE EXISTS (SELECT * WHERE 1 = 0)", ["Q01"], {}),
        ("ex_star_rows", "SELECT customer_id FROM customers WHERE EXISTS (SELECT *) AND customer_id < 3 ORDER BY "
                         "customer_id", ["Q01"], {}),
        ("ex_in_star_refused", "SELECT 1 AS a WHERE 1 IN (SELECT *)", ["Q01"],
         {"refuse": {"oracle": "R25", "postgres": "R25"}}),
        ("tx_div_int", "SELECT '5' / 2 AS v, 10 / '3' AS w", ["X14"], {}),
        ("tx_div_int_fraction", "SELECT '5.5' / 2 AS v", ["X14"], {}),
        ("tx_div_blanks_sign", "SELECT ' 5 ' / 2 AS v, '+5' / 2 AS w, '-7' % 3 AS m", ["X14"], {}),
        ("tx_sub_int", "SELECT '5' - 1 AS v, 2 - '7' AS w", ["X14"], {}),
        ("tx_add_int", "SELECT '5' + 2 AS v", ["X14", "X11"], {}),
        ("tx_add_int_fraction", "SELECT '5.5' + 2 AS v", ["X14", "X11"], {}),
        ("tx_mul_decimal", "SELECT '5' * 2.5 AS v, '5.55' * 1.5 AS w, '5.55' + 1.5 AS s", ["X14"], {}),
        ("tx_mul_decimal_overflow", "SELECT '55.5' * 1.5 AS v", ["X14"], {}),
        ("tx_div_decimal", "SELECT '5' / 2.0 AS v", ["X14"], {}),
        ("tx_mul_float", "SELECT '1e2' * 2E0 AS v", ["X14"], {}),
        ("tx_mul_money", "SELECT '5.12345' * CAST(2 AS money) AS v", ["X14"], {}),
        ("tx_mod_decimal_refused", "SELECT '7' % 2.5 AS v", ["X14"], {"refuse": {"oracle": "R25", "postgres": "R25"}}),
        ("tx_column_div", "SELECT order_id, line_no, qty / '2' AS v FROM order_lines WHERE order_id IN (1001, 1002) "
                          "ORDER BY order_id, line_no", ["X14", "X01"], {}),
        ("tx_column_mul_decimal", "SELECT product_id, unit_price * '1.555' AS v FROM products WHERE unit_price IS NOT "
                                  "NULL AND product_id < 9 ORDER BY product_id", ["X14"], {}),
        ("tx_column_text_error", "SELECT order_no * 2 AS v FROM orders WHERE order_id = 1001", ["X14"], {}),
        ("tx_variable_div", "DECLARE @a varchar(30) = '5'; SELECT @a / 2 AS v", ["X14", "V01"], {}),
        ("tx_variable_mul_decimal", "DECLARE @t varchar(10) = '5.55'; SELECT @t * 1.5 AS v", ["X14", "V01"], {}),
        ("tx_variable_set_div", "DECLARE @a varchar(30) = '9'; SET @a = '7'; SELECT @a * 3 AS v, @a / 2 AS w", ["X14",
                                                                                                         "V01"], {}),
        ("bl_isnull", "SELECT ISNULL('', 'none') AS u", ["L06", "X12"],
         {"known": {"oracle": blank_known}, "known_rows": {"oracle": [[None]]}}),
        ("bl_coalesce", "SELECT COALESCE('', 'none') AS u, COALESCE(NULL, '', 'none') AS w", ["L06"],
         {"known": {"oracle": blank_known}, "known_rows": {"oracle": [[None, None]]}}),
        ("bl_isnull_variable", "DECLARE @v varchar(12); SET @v = ''; SELECT ISNULL(@v, 'none') AS u, @v AS v FROM "
                               "orders WHERE order_id = 1001", ["L06", "V01"],
         {"known": {"oracle": blank_known}, "known_rows": {"oracle": [[None, None]]}}),
        ("bl_isnull_null_control", "DECLARE @v varchar(12); SELECT ISNULL(@v, 'none') AS u FROM orders WHERE order_id "
                                   "= 1001", ["L06", "V01"], {}),
        ("bl_blank_control", "SELECT COALESCE(NULL, ' ', 'none') AS u", ["L06"], {}),
    ]
    out = []
    for cid, tsql, rules, kw in rows:
        ordered = True if " ORDER BY " in tsql else None
        out.append(case2(cid, tsql, rules, "A class that the composed gates found", ordered=ordered, **kw))
    return out



# -- Q3: a select item that has no name, under a T05 rewrite ---------------------------------
# SQL Server gives an unaliased expression no name ('(No column name)'). T05 shows MIN(<item>) for a merged text
# key (GROUP BY or DISTINCT of a text) and wrote the alias of a nameless item as AS "" (ORA-01741, PostgreSQL
# "zero-length delimited identifier"). The expressions of UNNAMED_EXPRS (text values of customers whose groups show
# one value: no member of a merged group differs in case) times the operations of UNNAMED_OPS; the extra operations
# take three of the expressions. A derived table or a CTE gets a column list (SQL Server needs a name there: Msg 8155).

UNNAMED_EXPRS = {
    "upper": "UPPER(city)",
    "lower": "LOWER(state)",
    "rtrim": "RTRIM(state)",
    "left": "LEFT(code, 3)",
    "plus": "state + ''",
    "substring": "SUBSTRING(UPPER(city), 1, 4)",
    "cast": "CAST(state AS varchar(40))",
    "isnull": "ISNULL(state, 'none')",
    "coalesce": "COALESCE(state, UPPER(city))",
    "replace": "REPLACE(UPPER(city), ' ', '-')",
    "case": "CASE WHEN state IS NULL THEN 'none' ELSE UPPER(state) END",
    "concat": "CONCAT(UPPER(city), '/')",
    "trim2": "LTRIM(RTRIM(state))",
}
UNNAMED_OPS = {
    # name: (T-SQL form, ordered)
    "group": ("SELECT {e}, COUNT(*) AS n FROM customers GROUP BY {e}", None),
    "distinct": ("SELECT DISTINCT {e} FROM customers", None),
    "group_order": ("SELECT {e}, COUNT(*) AS n FROM customers GROUP BY {e} ORDER BY 2 DESC, 1", True),
    "order_expr": ("SELECT {e} FROM customers GROUP BY {e} ORDER BY {e}", True),
    "top": ("SELECT TOP 3 {e} FROM customers GROUP BY {e} ORDER BY 1", True),
    "derived_list": ("SELECT COUNT(*) AS n FROM (SELECT DISTINCT {e} FROM customers) z (v)", None),
    "in_sub": ("SELECT COUNT(*) AS n FROM customers WHERE {e} IN (SELECT DISTINCT {e} FROM customers WHERE "
               "customer_id < 8)", None),
}
UNNAMED_EXTRA_OPS = {
    "having": ("SELECT {e} FROM customers GROUP BY {e} HAVING COUNT(*) > 1", None),
    "with_column": ("SELECT state, {e}, COUNT(*) AS n FROM customers GROUP BY state, {e}", None),
    "two_items": ("SELECT {e}, LOWER(city) FROM customers GROUP BY {e}, LOWER(city)", None),
    "cte_list": ("WITH c (v) AS (SELECT {e} FROM customers GROUP BY {e}) SELECT COUNT(*) AS n FROM c", None),
    "exists": ("SELECT COUNT(*) AS n FROM customers c WHERE EXISTS (SELECT {e} FROM customers GROUP BY {e} HAVING "
               "COUNT(*) > 3)", None),
    "offset": ("SELECT {e} FROM customers GROUP BY {e} ORDER BY 1 OFFSET 1 ROWS FETCH NEXT 2 ROWS ONLY", True),
    "union": ("SELECT {e} FROM customers GROUP BY {e} UNION ALL SELECT 'zz'", None),
    "scalar": ("SELECT (SELECT TOP 1 {e} FROM customers GROUP BY {e} ORDER BY 1) AS v", None),
    "window": ("SELECT {e}, COUNT(*) OVER () AS n FROM customers GROUP BY {e}", None),
}
UNNAMED_EXTRA_EXPRS = ("upper", "rtrim", "case")


def unnamed_item_cases():
    note = " A text expression without a name under T05 (GROUP BY or DISTINCT)"
    out = []
    for expr_name, expr in UNNAMED_EXPRS.items():
        for op_name, (form, ordered) in UNNAMED_OPS.items():
            if (expr_name, op_name) == ("plus", "order_expr"):
                # not this class: P9 leaves the + of an ORDER BY text expression of a grouped query unconverted, also
                # with an alias and with the T rules off (ORDER BY STATE + '': ORA-00979, PostgreSQL "operator does
                # not exist: character varying + unknown")
                continue
            out.append(case2("nn_%s_%s" % (expr_name, op_name), form.format(e=expr), ["T05", "T02"], note,
                               ordered=ordered))
    for expr_name in UNNAMED_EXTRA_EXPRS:
        for op_name, (form, ordered) in UNNAMED_EXTRA_OPS.items():
            out.append(case2("nn_%s_%s" % (expr_name, op_name), form.format(e=UNNAMED_EXPRS[expr_name]),
                               ["T05", "T02"], note, ordered=ordered))
    pg = [
        ("nn_pg_group", "SELECT UPPER([name]), COUNT(*) AS n FROM [product_category] GROUP BY UPPER([name])"),
        ("nn_pg_distinct_translated", "SELECT DISTINCT UPPER(name) FROM product_template"),
        ("nn_pg_group_translated", "SELECT UPPER(name), COUNT(*) AS n FROM product_template GROUP BY UPPER(name)"),
    ]
    out.extend(case2(cid, tsql, ["T05", "T02", "O01"], note + ", on the PostgreSQL catalogue", category="schemas",
                       skip={"oracle": PG_ONLY}) for cid, tsql in pg)
    return out


# -- the text gate of Q01 and UNPIVOT of translated fields ---------------------------------------------------------
# the text gate of Q01 missed a * select item next to a comment or before OPTION (SQL Server
# Msg 263; Oracle showed the DUMMY row of DUAL). A reported input: an UNPIVOT of a PostgreSQL table
# with translated fields (O01) wrote invalid SQL for a translated IN column, and a translated column that the
# UNPIVOT passes through was its jsonb text.

def text_gate_cases():
    msg263 = {"refuse": {"oracle": "R25", "postgres": "R25"}}
    rows = [
        ("st_nofrom_block_comment", "SELECT /* all */ *", msg263),
        ("st_nofrom_line_comment", "SELECT * -- all", msg263),
        ("st_nofrom_option", "SELECT * OPTION (MAXDOP 1)", msg263),
        ("st_nofrom_distinct_comment", "SELECT DISTINCT /* x */ *", msg263),
        ("st_nofrom_top_comment", "SELECT TOP 1 /* x */ *", msg263),
        ("st_nofrom_list_comment", "SELECT 1 AS a, /* x */ *", msg263),
        ("st_nofrom_comment_after", "SELECT * /* x */", msg263),
        ("st_exists_block_comment", "SELECT 1 AS a WHERE EXISTS (SELECT /*x*/ *)", {}),
        ("st_exists_line_comment", "SELECT 1 AS a WHERE EXISTS (SELECT * -- x\n)", {}),
        ("st_from_comment_control", "SELECT /* all */ * FROM products WHERE product_id = 1", {}),
        ("st_count_star_control", "SELECT COUNT(*) /* x */ AS n FROM products", {}),
    ]
    out = [case2(cid, tsql, ["Q01"], "the Q01 text gate", **kw)
           for cid, tsql, kw in rows]
    pg = [
        ("up_pg_translated_in", "SELECT id, k, v FROM res_country UNPIVOT (v FOR k IN (name, vat_label)) u ORDER BY "
                                "id", True),
        ("up_pg_translated_star", "SELECT * FROM res_country UNPIVOT (v FOR k IN (name, vat_label)) u", None),
        ("up_pg_translated_pass", "SELECT name, k, v FROM res_country UNPIVOT (v FOR k IN (id, phone_code)) u ORDER "
                                  "BY v", True),
        ("up_pg_translated_pass_where", "SELECT k, v FROM res_country UNPIVOT (v FOR k IN (id, phone_code)) u WHERE "
                                        "name = 'Japan'", None),
        ("up_pg_translated_pass_star", "SELECT * FROM res_country UNPIVOT (v FOR k IN (id, phone_code)) u", None),
        ("up_pg_translated_alias", "SELECT u.name AS country, u.k, u.v FROM res_country c UNPIVOT (v FOR k IN (id, "
                                   "phone_code)) u ORDER BY u.v", True),
        ("up_pg_derived_control", "SELECT name, k, v FROM (SELECT name, id, phone_code FROM res_country) s UNPIVOT (v "
                                  "FOR k IN (id, phone_code)) u ORDER BY v", True),
        ("up_pg_plain_control", "SELECT code, k, v FROM res_country UNPIVOT (v FOR k IN (id, phone_code)) u ORDER BY "
                                "v", True),
    ]
    out.extend(case2(cid, tsql, ["Q19", "O01"], ""
                       "(UNPIVOT of a PostgreSQL table with translated fields)", category="schemas",
                       skip={"oracle": PG_ONLY}, ordered=ordered) for cid, tsql, ordered in pg)
    return out


CLASSES = {"info_schema": info_schema_cases, "outer_key": outer_key_cases, "outer_join": outer_join_cases,
           "id_lookup": id_lookup_cases,
           "odoo_write": odoo_write_cases,
           "partition": partition_cases, "star": star_cases, "range": range_cases, "set_chain": set_chain_cases,
           "null_safe": null_safe_cases, "like_empty": like_empty_cases, "pivot": pivot_cases,
           "blank_literal": blank_literal_cases,
           "wrap_nested": wrap_nested_cases, "constraint_view": constraint_view_cases,
           "like_three_valued": like_three_valued_cases, "outer_key2": outer_key2_cases, "star_apply": star_apply_cases,
           "collate_key": collate_key_cases, "object_shadow": object_shadow_cases, "word_sort": word_sort_cases,
           "reported_input": reported_input_cases, "reported_schema": reported_schema_cases,
           "apply_types": apply_type_cases, "pivot_shape": pivot_shape_cases, "small_forms": small_form_cases,
           "composed_forms": composed_form_cases, "unnamed_item": unnamed_item_cases, "text_gate": text_gate_cases}


def all_cases(names=None):
    out = []
    for name, make in CLASSES.items():
        if names and name not in names:
            continue
        for item in make():
            item["class"] = name
            out.append(item)
    ids = [c["id"] for c in out]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise SystemExit("duplicate case ids: %s" % ", ".join(dupes))
    return out


# -- writing ---------------------------------------------------------------------------------------------------------

def _databases(item):
    if item["category"] == "schemas":
        return SCHEMAS_DB
    return QUERY_DB if item["db"] == "query" else FIXTURE_DB


def _reference(item, cte, query_db=None):
    db = _databases(item)["mssql"]
    if item["db"] == "query":
        db = query_db or db
    ref, chk = cte.go("mssql", item["tsql"], item["check"], db)
    rows = ref.get("rows") if ref["ok"] else None
    exp_ms = {"columns": ref.get("columns") if ref["ok"] else None, "rows": rows,
              "row_count": ref.get("row_count") if ref["ok"] else None,
              "affected": ref.get("affected") if ref["ok"] and item["mode"] == "write" else None,
              "check_columns": chk.get("columns") if chk and chk["ok"] else None,
              "check_rows": chk.get("rows") if chk and chk["ok"] else None,
              "check_row_count": chk.get("row_count") if chk and chk["ok"] else None,
              "error": None if ref["ok"] else (ref.get("error") or "error")[:300], "truncated": False}
    if rows is not None and len(rows) > 100:
        exp_ms["rows"], exp_ms["truncated"] = rows[:100], True
    return exp_ms


def _schema(item, target, tsql_schema, cache):
    key = (item["category"], target)
    if key not in cache:
        if item["category"] == "schemas":
            doc = json.loads((CORPUS / "schema_pg_subset.json").read_text(encoding="utf-8"))
            cache[key] = tsql_schema.build(doc) if target == "postgres" else None
        else:
            doc = json.loads((CORPUS / "schema_fixture.json").read_text(encoding="utf-8"))["catalogues"]["query"]
            cache[key] = tsql_schema.build(doc[target])
    return cache[key]


def build_case(item, old, cte, tsql, tsql_schema, cache, query_db=None):
    db = _databases(item)
    same = old is not None and old["tsql"] == item["tsql"] and old.get("check") == item["check"] \
        and old["mode"] == item["mode"] and old.get("db") == db
    expect = {"mssql": old["expect"]["mssql"] if same else _reference(item, cte, query_db)}
    for target in TARGETS:
        entry = {"sql": None, "refuse": item["refuse"].get(target), "warnings": [], "known": item["known"].get(target)}
        if item.get("known_rows", {}).get(target) is not None:
            entry["known_rows"] = item["known_rows"][target]
        if item["skip"].get(target):
            entry["skip"] = item["skip"][target]
            expect[target] = entry
            continue
        result = tsql.translate(item["tsql"], tsql.Context(target, item["mode"], _schema(item, target, tsql_schema,
                                                                                         cache),
                                                           tsql.Options(**item["options"])))
        stated = item["warnings"].get(target)
        entry["warnings"] = stated if stated is not None else sorted({n.id for n in result.warnings})
        if item["golden"] and result.ok:
            entry["sql"] = result.sql
        expect[target] = entry
    return {"id": item["id"], "category": item["category"], "rules": item["rules"], "probe": None,
            "tsql": item["tsql"], "mode": item["mode"], "options": dict(item["options"]),
            "schema": "pg_subset" if item["category"] == "schemas" else "fixture", "db": dict(db),
            "check": item["check"], "ordered": item["ordered"], "expect": expect,
            "proof": {"oracle": None, "postgres": None}, "proof_check": {"oracle": None, "postgres": None},
            "note": "%s (tools/tsql_class_cases.py class %s)" % (item["note"], item["class"])}


def write(items, query_db=None):
    sys.path.insert(0, str(TOOL_DIR))
    sys.path.insert(1, str(TOOL_DIR / "tests" / "engines"))
    import check_tsql_engines as cte
    from tsql_translator import tsql
    from tsql_translator import tsql_schema
    cache = {}
    try:
        for category in ("query", "schemas"):
            path = CORPUS / ("%s.json" % category)
            doc = json.loads(path.read_text(encoding="utf-8"))
            mine = tuple("%s/%s" % (category, prefix) for prefix in PREFIXES)
            old = {c["id"]: c for c in doc["cases"] if c["id"].startswith(mine)}
            kept = [c for c in doc["cases"] if not c["id"].startswith(mine)]
            new = [build_case(item, old.get(item["id"]), cte, tsql, tsql_schema, cache, query_db)
                   for item in items if item["category"] == category]
            # the cases of this tool stay where the first of them stood (a small diff of the corpus file)
            at = next((i for i, c in enumerate(doc["cases"]) if c["id"].startswith(mine)), len(doc["cases"]))
            before = sum(1 for c in doc["cases"][:at] if not c["id"].startswith(mine))
            doc["cases"] = kept[:before] + new + kept[before:]
            path.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            print("%s.json: %d %s cases (%d kept references), %d other cases" % (
                category, len(new), "/".join(p + "*" for p in PREFIXES),
                sum(1 for c in new if c["id"] in old and old[c["id"]]["tsql"] == c["tsql"]), len(kept)))
    finally:
        cte.eng.close_all()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true", help="record the SQL Server references into the corpus")
    parser.add_argument("--list", action="store_true", help="print the case ids and the T-SQL")
    parser.add_argument("--class", dest="classes", action="append", choices=sorted(CLASSES))
    parser.add_argument("--query-db", help="SQL Server database with the query extras for new references (the "
                                           "private <prefix>_query of run_tsql_engines.sh --keep-dbs)")
    args = parser.parse_args(argv)
    if args.write and args.classes:
        parser.error("--write takes every class (it replaces all %s cases)" % "/".join(p + "*" for p in PREFIXES))
    items = all_cases(args.classes)
    if args.list or not args.write:
        for item in items:
            print("%s  %s" % (item["id"], item["tsql"]))
        print("%d cases" % len(items))
    if args.write:
        write(items, args.query_db)
    return 0


if __name__ == "__main__":
    sys.exit(main())
