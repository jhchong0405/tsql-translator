#!/usr/bin/env python3
"""Generate the dml finish cases of the write and DDL rules.

usage: python tools/tsql_dml_cases.py [--list] [--write --group G [--group G2] --db NAME [--env-dir DIR]]

Each reported defect is one class of inputs. The class tables below make one case per row, on the dml fixture
(``tsql_fixture/extras/dml.*.sql``) or on a table that the
case itself creates. Every case expects, per target, what its row says: equal rows with SQL Server 2022 (the case
runs), a declared refusal (a row that the rules cannot translate exactly), or a known difference with the warning
that names it.

``--write`` runs the cases of each ``--group`` (``writes``: the classes of the write and DDL rules; ``inputs``: the
classes of blank, parenthesis, sign, computed and smallmoney inputs and the reported cases) on SQL Server in a
rolled-back transaction (``check_tsql_engines.go``,
the run of the engine checks) in the dml database NAME (a private copy that ``check_tsql_engines.py --db-prefix P
--keep-dbs --category dml`` builds as ``P_dml``) and records the result as ``expect.mssql``; the cases of the other
group keep the SQL Server result that dml.json holds. The class cases (ids ``dml/class_*``) go to the end of
``tests/tsql_corpus/dml.json`` in the order of ``GENERATORS`` (the earlier class cases are replaced; the other
cases stay). Then ``check_tsql_engines.py --only <ids>`` runs them on Oracle and PostgreSQL. Run it with the engine
Python (pymssql, psycopg, oracledb, sqlglot 30.23.0). The fixture is synthetic: no real data.

The ALTER cases (K02) come last in the file: Oracle commits DDL, so an ALTER that Oracle runs stays for the cases
after it in one engine run (each K02 case changes a column that no later case reads).
"""
import argparse
import json
import sys
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent.parent
CORPUS = TOOL_DIR / "tests" / "tsql_corpus" / "dml.json"
PREFIXES = {"writes": "dml/class_", "inputs": "dml/class_"}
DB = {"mssql": "probe_dml", "oracle": "PROBE_DML", "postgres": "probe_dml"}

RUNS = {"refuse": None, "warnings": [], "known": None}


def runs(**extra):
    out = dict(RUNS)
    out.update(extra)
    return out


def refused(rid):
    return {"refuse": rid, "warnings": [], "known": None}


def case(slug, rules, why, tsql, check=None, oracle=None, postgres=None, proof_check=None, ordered=False,
         options=None):
    return {"slug": slug, "rules": rules, "why": why, "tsql": tsql, "check": check,
            "oracle": oracle or runs(), "postgres": postgres or runs(), "proof_check": proof_check,
            "ordered": ordered, "options": options or {}}


M_TARGET = "SELECT id, val, qty FROM m_target"
ORDERS = "SELECT order_id, status, total_amount FROM orders"


# -- B4: UPDATE .. FROM with more than one source besides the target (M06) ------------------------------------------
# Class: the PostgreSQL inner-join form writes ``UPDATE t AS a SET .. FROM <every other source> WHERE <ON> AND
# <WHERE>``; each source after the first must stay in FROM (a source that only filters, an unreferenced CROSS JOIN
# and an empty source change which rows SQL Server updates). Rows: number of sources, join syntax, target position,
# constant or joined SET value, derived table, empty source. Oracle runs the EXISTS form (constant SET) or the MERGE
# form (a value from another source).

def m06_cases():
    rows = [
        ("three_tables_filter", "a third table that only filters (JOIN .. ON)",
         "UPDATE a SET qty = 0 FROM m_target a JOIN m_source s ON s.id = a.id JOIN t_kv k ON k.n = s.id - 2 "
         "WHERE k.v = 'z'", M_TARGET, None),
        ("three_tables_dup_source", "a third source with two rows per target row: each target row once",
         "UPDATE a SET qty = 0 FROM m_target a JOIN m_source s ON s.id = a.id JOIN m_source_dup d ON d.id = s.id",
         M_TARGET, None),
        ("three_tables_value", "the SET value from the third table (unique join)",
         "UPDATE a SET val = c.code FROM m_target a JOIN m_source s ON s.id = a.id JOIN customers c "
         "ON c.customer_id = s.id", M_TARGET, None),
        ("four_tables", "four tables, the WHERE reads the fourth",
         "UPDATE o SET status = 'Z' FROM orders o JOIN customers c ON c.customer_id = o.customer_id JOIN "
         "order_lines l ON l.order_id = o.order_id JOIN products p ON p.product_id = l.product_id "
         "WHERE p.unit_price > 10", ORDERS, None),
        ("cross_join_empty", "an empty CROSS JOIN source: SQL Server changes no row",
         "UPDATE a SET qty = 0 FROM m_target a CROSS JOIN (SELECT id FROM m_source WHERE id > 100) e "
         "JOIN m_source s ON s.id = a.id", M_TARGET, None),
        ("cross_join_empty_last", "an empty CROSS JOIN source after the joins: SQL Server changes no row",
         "UPDATE a SET qty = 0 FROM m_target a JOIN m_source s ON s.id = a.id CROSS JOIN (SELECT id FROM m_source "
         "WHERE id > 100) e", M_TARGET, None),
        ("cross_join_unreferenced", "an unreferenced CROSS JOIN source that has rows",
         "UPDATE a SET qty = 1 FROM m_target a CROSS JOIN m_source_dup d JOIN m_source s ON s.id = a.id",
         M_TARGET, None),
        ("comma_target_middle", "comma joins, the target between two sources",
         "UPDATE a SET qty = 2 FROM m_source s, m_target a, t_kv k WHERE s.id = a.id AND k.n = a.id - 2",
         M_TARGET, None),
        ("unaliased_target_last", "an unaliased target named last in FROM",
         "UPDATE m_target SET qty = 3 FROM m_source JOIN t_kv ON t_kv.n = m_source.id - 2 JOIN m_target "
         "ON m_target.id = m_source.id", M_TARGET, None),
        ("derived_first", "a derived table first, then two tables",
         "UPDATE m_target SET qty = 4 FROM (SELECT id FROM m_source WHERE qty > 0) d JOIN t_kv k "
         "ON k.n = d.id - 2 JOIN m_target ON m_target.id = d.id", M_TARGET, None),
        ("derived_value_not_unique", "a SET value from a derived table that is not proved unique",
         "UPDATE m_target SET val = d.val FROM (SELECT id, val FROM m_source) d JOIN t_kv k ON k.n = d.id - 2 "
         "JOIN m_target ON m_target.id = d.id", M_TARGET, {"postgres": refused("R18")}),
        ("left_join_three", "LEFT JOINs over three tables (the ctid form)",
         "UPDATE a SET qty = 9 FROM m_target a LEFT JOIN m_source s ON s.id = a.id LEFT JOIN t_kv k "
         "ON k.n = s.id WHERE k.k IS NULL", M_TARGET, None),
    ]
    out = []
    for slug, why, tsql, check, expect in rows:
        expect = expect or {}
        out.append(case("m06_" + slug, ["M06"], "" + why, tsql, check, oracle=expect.get("oracle"),
                        postgres=expect.get("postgres")))
    return out



# -- B1: a SET value of an UPDATE through a CTE that reads the CTE row (M07) -----------------------------------------
# Class: the columns of a SET value of ``WITH x AS (..) UPDATE x SET c = <value>`` (the table above
# tsql_dml._m07_value_column): x.c and a bare name inside a subquery read the CTE row of the target, unless a source of
# the subquery has that name. Rows: qualified and bare, a renamed and a swapped CTE column, a subquery that reads the
# base table itself (aliased and not), an inner source called x, two levels, EXISTS, the outer WHERE, DELETE; the
# refused rows (inner columns unknown, a computed CTE column, the CTE read again).

def m07_cases():
    r25 = {"oracle": refused("R25"), "postgres": refused("R25")}
    rows = [
        ("subq_qualified", "x.order_id in a SET subquery is the target row (TOP .. ORDER BY CTE)",
         "WITH x AS (SELECT TOP 3 * FROM orders ORDER BY order_id) UPDATE x SET total_amount = (SELECT "
         "SUM(l.line_amount) FROM order_lines l WHERE l.order_id = x.order_id)", ORDERS, None),
        ("subq_base_aliased", "the subquery reads the base table under another alias",
         "WITH x AS (SELECT id, val, qty FROM m_target WHERE qty > 0) UPDATE x SET qty = (SELECT COUNT(*) FROM "
         "m_target g2 WHERE g2.qty > x.qty)", M_TARGET, None),
        ("subq_bare_renamed", "a bare CTE alias (q = qty) that the subquery source does not have",
         "WITH x AS (SELECT id, qty AS q FROM m_target WHERE qty > 0) UPDATE x SET q = (SELECT COUNT(*) FROM "
         "m_source s WHERE s.id * 10 > q)", M_TARGET, None),
        ("subq_bare_swapped", "a bare CTE name that is another base column (qty = id)",
         "WITH x AS (SELECT id AS k, qty AS v, id AS qty FROM m_target) UPDATE x SET v = (SELECT COUNT(*) FROM "
         "m_source_dup d WHERE d.id = qty)", M_TARGET, None),
        ("subq_bare_inner", "a bare name that the subquery source has binds there",
         "WITH x AS (SELECT id, qty FROM m_target) UPDATE x SET qty = (SELECT MAX(qty) FROM m_source WHERE "
         "m_source.id = x.id)", M_TARGET, None),
        ("subq_inner_named_x", "a subquery source called x: x.qty reads it",
         "WITH x AS (SELECT id, qty FROM m_target) UPDATE x SET qty = (SELECT COUNT(*) FROM m_source x WHERE "
         "x.qty > 10)", M_TARGET, None),
        ("subq_base_unaliased", "the subquery reads the base table without an alias",
         "WITH x AS (SELECT id, qty FROM m_target) UPDATE x SET qty = (SELECT MAX(qty) FROM m_target WHERE "
         "m_target.id < x.id)", M_TARGET, None),
        ("subq_two_levels", "x.id two subqueries deep",
         "WITH x AS (SELECT id, qty FROM m_target WHERE id > 1) UPDATE x SET qty = (SELECT COUNT(*) FROM m_source s "
         "WHERE s.id IN (SELECT d.id FROM m_source_dup d WHERE d.id <= x.id))", M_TARGET, None),
        ("subq_with_outer_where", "a SET subquery and an outer WHERE on x",
         "WITH x AS (SELECT id, val, qty FROM m_target) UPDATE x SET qty = (SELECT s.qty FROM m_source s WHERE "
         "s.id = x.id) WHERE x.id IN (3, 4)", M_TARGET, None),
        ("subq_exists_case", "CASE WHEN EXISTS (.. x.id ..)",
         "WITH x AS (SELECT id, qty FROM m_target) UPDATE x SET qty = CASE WHEN EXISTS (SELECT 1 FROM m_source s "
         "WHERE s.id = x.id) THEN 1 ELSE 0 END", M_TARGET, None),
        ("delete_where_subq", "DELETE through a TOP CTE with x.id in a WHERE subquery",
         "WITH x AS (SELECT TOP 2 id, qty FROM m_target ORDER BY id DESC) DELETE FROM x WHERE EXISTS (SELECT 1 "
         "FROM m_source s WHERE s.id = x.id AND s.qty > 45)", M_TARGET, None),
        ("subq_unknown_columns", "a bare CTE alias next to a derived table of unknown columns: R25",
         "WITH x AS (SELECT id, qty AS q FROM m_target) UPDATE x SET q = (SELECT COUNT(*) FROM (SELECT * FROM "
         "m_source) d WHERE d.id > q)", M_TARGET, r25),
        ("subq_computed", "a computed CTE column in a SET subquery: R25",
         "WITH x AS (SELECT id, qty, qty * 2 AS q2 FROM m_target) UPDATE x SET qty = (SELECT COUNT(*) FROM "
         "m_source s WHERE s.qty > x.q2)", M_TARGET, r25),
        ("reads_cte_again", "a SET subquery that reads the CTE itself: R25",
         "WITH x AS (SELECT id, qty FROM m_target WHERE id < 4) UPDATE x SET qty = (SELECT MAX(qty) FROM x)",
         M_TARGET, r25),
    ]
    out = []
    for slug, why, tsql, check, expect in rows:
        expect = expect or {}
        out.append(case("m07_" + slug, ["M07"], "" + why, tsql, check, oracle=expect.get("oracle"),
                        postgres=expect.get("postgres")))
    return out


# -- B3: an INSERT without a column list on PostgreSQL (M08) ---------------------------------------------------------
# Class: the table above tsql_dml._insert_value_count. SQL Server skips an identity column and needs one value per other
# column (Msg 213); PostgreSQL fills the first N columns and defaults the rest. Rows: MERGE INSERT and top-level
# INSERT VALUES / SELECT, fewer and equal values, a star of a known and of an unknown source, a CTE star, an identity
# table without and with a column list. Oracle raises ORA-00947 for fewer values (an error on both sides); its
# catalogue has no identity flag, so an identity table without a column list stops with ORA-00947 there (known).

IDENT = "SELECT name, qty FROM t_ident"
# known_error: the error class of the strict engine harness of P1 (check_tsql_engines.error_class: ORA-00947 is in the
# ORA-009xx "syntax" class); the harness of this branch reads only "known"
ORACLE_NO_IDENTITY_FLAG = {"refuse": None, "warnings": [], "known": "by_design", "known_error": "syntax"}


def insert_cases():
    pg25 = {"postgres": refused("R25")}
    rows = [
        ("merge_fewer_values", "MERGE INSERT VALUES with fewer values than columns (SQL Server Msg 213)",
         "MERGE m_target AS t USING m_source AS s ON t.id = s.id WHEN NOT MATCHED THEN INSERT VALUES (s.id, s.val);",
         M_TARGET, pg25),
        ("merge_all_values", "MERGE INSERT VALUES with one value per column",
         "MERGE m_target AS t USING m_source AS s ON t.id = s.id WHEN NOT MATCHED THEN INSERT VALUES (s.id, s.val, "
         "s.qty);", M_TARGET, None),
        ("merge_identity_no_list", "MERGE INSERT without a column list into an identity table",
         "MERGE t_ident AS t USING m_source AS s ON t.qty = s.qty WHEN NOT MATCHED THEN INSERT VALUES (s.val, "
         "s.qty);", IDENT, {"postgres": refused("R25"), "oracle": ORACLE_NO_IDENTITY_FLAG}),
        ("merge_identity_list", "MERGE INSERT with a column list into an identity table",
         "MERGE t_ident AS t USING m_source AS s ON t.qty = s.qty WHEN NOT MATCHED THEN INSERT (name, qty) VALUES "
         "(s.val, s.qty);", IDENT, None),
        ("values_fewer", "INSERT VALUES with fewer values than columns",
         "INSERT INTO m_target VALUES (9, 'x')", M_TARGET, pg25),
        ("select_fewer", "INSERT SELECT with fewer items than columns",
         "INSERT INTO m_target SELECT id, val FROM m_source WHERE id = 6", M_TARGET, pg25),
        ("select_star_equal", "INSERT SELECT * of a table with the same columns",
         "INSERT INTO m_target SELECT * FROM m_source WHERE id > 5", M_TARGET, None),
        ("cte_star_fewer", "INSERT SELECT * of a CTE with fewer columns",
         "WITH c AS (SELECT id, val FROM m_source) INSERT INTO m_target SELECT * FROM c WHERE id = 7", M_TARGET,
         pg25),
        ("derived_star_unknown", "INSERT SELECT * of a derived table whose columns are not known: R25",
         "INSERT INTO m_target SELECT * FROM (SELECT * FROM m_source WHERE id = 7) d", M_TARGET, None),
        ("identity_values_no_list", "INSERT VALUES without a column list into an identity table",
         "INSERT INTO t_ident VALUES ('z', 9)", IDENT, {"postgres": refused("R25"),
                                                       "oracle": ORACLE_NO_IDENTITY_FLAG}),
    ]
    out = []
    for slug, why, tsql, check, expect in rows:
        expect = expect or {}
        out.append(case("ins_" + slug, ["M08"], "" + why, tsql, check, oracle=expect.get("oracle"),
                        postgres=expect.get("postgres")))
    return out


# -- B2: the stored type of a computed column (K05) ------------------------------------------------------------------
# Class: the table above tsql_dml.computed_result_type (SQL Server type precedence, decimal precision and scale of
# + - *, money, int types, literals). Each row creates a table with a computed column, inserts rows and reads them
# back (the T-SQL check on SQL Server, the same statements as the native check on the targets: the T-SQL check of a DDL
# case holds several statements). Rows: decimal * / + / - with different scales, int and money mixes, money * money
# (rounded to 4 places half away from zero), literals, int types, float, a nested expression; the refused rows.

def k05_cases():
    rows = [
        # slug, columns, expression, rows of (a, b), refused
        ("dec_mul", "a decimal(10,3), b decimal(10,2)", "a * b", [("1.255", "1.99"), ("-12345.678", "99.99")], None),
        ("dec_add_scales", "a decimal(10,1), b decimal(5,3)", "a + b",
         [("1.0", "1.234"), ("-999999999.9", "99.999")], None),
        ("dec_sub", "a decimal(12,4), b decimal(6,2)", "a - b", [("1.0001", "2.5"), ("0", "-9999.99")], None),
        ("int_minus_money", "a int, b money", "a - b", [("10", "2.5"), ("-3", "1234.5678")], None),
        ("money_mul_money", "a money, b money", "a * b",
         [("1.2345", "1.5"), ("-1.2345", "1.5"), ("0.0003", "0.5")], None),
        ("money_mul_int", "a money, b int", "a * b", [("2.5", "3"), ("-1.2345", "7")], None),
        ("money_mul_dec", "a money, b decimal(10,2)", "a * b", [("1.2345", "1.99"), ("-0.0001", "0.5")], None),
        ("money_plus_money", "a money, b money", "a + b", [("1.2345", "2.0001")], None),
        ("int_dec_literal", "a int, b int", "a * 1.5 + b", [("3", "1"), ("-7", "0")], None),
        ("dec_int_literal", "a decimal(5,2), b int", "a * 100 - b", [("1.25", "2"), ("-999.99", "0")], None),
        ("int_mul_int", "a int, b int", "a * b", [("3", "4"), ("-46340", "46340")], None),
        ("bigint_mul_int", "a bigint, b int", "a * b", [("3000000000", "3")], None),
        ("smallint_neg_mul", "a smallint, b smallint", "-a * b", [("100", "300"), ("-5", "7")], None),
        ("tinyint_plus_int", "a tinyint, b int", "a + b", [("200", "100000")], None),
        ("neg_tinyint", "a tinyint, b int", "-a", [("200", "0")], None),
        ("float_mul_int", "a float, b int", "a * b", [("2.5", "3"), ("0.1", "3")], None),
        ("float_mul_dec", "a float, b decimal(5,2)", "a * b", [("0.1", "1.25")], None),
        ("nested_dec", "a decimal(6,2), b decimal(6,3)", "a * b - a", [("1.25", "2.125"), ("-9999.99", "999.999")],
         None),
        ("money_mul_money_nested", "a money, b money", "(a * b) + 1", [("1.2345", "1.5")], "R25"),
        ("real_mul_int", "a real, b int", "a * b", [("2.5", "3")], "R25"),
        ("tinyint_plus_tinyint", "a tinyint, b tinyint", "a + b", [("200", "50")], "R25"),
        ("precision_over_38", "a decimal(38,10), b decimal(10,5)", "a * b", [("1.5", "2.5")], "R25"),
        ("smallmoney_add", "a smallmoney, b smallmoney", "a + b", [("1.5", "2.5")], "R25"),
        ("bit_operand", "a bit, b int", "a + b", [("1", "2")], "R25"),
    ]
    out = []
    for n, (slug, columns, expr, values, refusal) in enumerate(rows, start=1):
        table = "cc_a%02d" % n
        inserts = ["INSERT INTO %s (a, b) VALUES (%s, %s)" % (table, a, b) for a, b in values]
        select = "SELECT a, b, c FROM %s" % table
        check = "INSERT INTO %s (a, b) VALUES %s; %s" % (table, ", ".join("(%s, %s)" % v for v in values), select)
        expect = refused(refusal) if refusal else runs()
        oracle = refused(refusal) if refusal else runs(warnings=["W14"])
        out.append(case("k05_" + slug, ["K05"], "computed column %s over %s" % (expr, columns),
                        "CREATE TABLE %s (%s, c AS (%s))" % (table, columns, expr), check, oracle=oracle,
                        postgres=expect, proof_check={"oracle": inserts + [select], "postgres": inserts + [select]}))
    return out


# -- F6: ALTER COLUMN to another type (K02) --------------------------------------------------------------------------
# Class: the table above tsql_dml.k02_change_problem (the catalogue type and the new type). Rows: same type with NOT
# NULL, text wider / narrower (fits, cuts) / to nvarchar / from nvarchar, int wider and narrower, int to decimal,
# decimal wider and with less scale (rounding), money to int and to decimal, decimal to money; the refused rows
# (decimal to int, float, datetime to datetime2, text <-> number, date to datetime). Oracle raises ORA-01440 for a
# smaller precision or scale of a column that holds data (known: a safe error, declared as its error class for the
# strict harness). Each row changes another column (the Oracle DDL stays for the later cases of the run).

ORACLE_KEEPS_DATA = {"refuse": None, "warnings": ["W14"], "known": "by_design", "known_error": "overflow"}


def k02_cases():
    ora_runs = runs(warnings=["W14"])
    both25 = {"oracle": refused("R25"), "postgres": refused("R25")}
    rows = [
        ("same_type_not_null", "t_kv", "v varchar(20) NOT NULL", "SELECT k, v, n FROM t_kv", None),
        ("text_wider", "customers", "city varchar(80)", "SELECT customer_id, city FROM customers", None),
        ("text_narrower_fits", "customers", "email varchar(19)", "SELECT customer_id, email FROM customers", None),
        ("text_narrower_cuts", "customers", "state varchar(5)", "SELECT customer_id, state FROM customers", None),
        ("varchar_to_nvarchar", "m_source", "val nvarchar(30)", "SELECT id, val FROM m_source", None),
        ("nvarchar_to_varchar", "customers", "note varchar(200)", "SELECT customer_id, note FROM customers", both25),
        ("int_to_bigint", "order_lines", "qty bigint", "SELECT order_id, line_no, qty FROM order_lines", None),
        ("int_to_smallint", "m_source", "qty smallint", "SELECT id, qty FROM m_source", {"oracle": ORACLE_KEEPS_DATA}),
        ("int_to_smallint_overflow", "calendar", "day_offset smallint", "SELECT cal_date, day_offset FROM calendar",
         None),
        ("int_to_decimal", "t_kv", "n decimal(12,2)", "SELECT k, n FROM t_kv", None),
        ("decimal_wider", "products", "weight_kg decimal(12,4)", "SELECT product_id, weight_kg FROM products", None),
        ("decimal_less_scale", "order_lines", "unit_price decimal(12,2)",
         "SELECT order_id, line_no, unit_price FROM order_lines", {"oracle": ORACLE_KEEPS_DATA}),
        ("money_to_int", "orders", "total_amount int", "SELECT order_id, total_amount FROM orders",
         {"oracle": ORACLE_KEEPS_DATA}),
        ("money_to_decimal", "customers", "credit_limit decimal(19,1)",
         "SELECT customer_id, credit_limit FROM customers", {"oracle": ORACLE_KEEPS_DATA}),
        ("decimal_to_money", "orders", "discount_pct money", "SELECT order_id, discount_pct FROM orders", None),
        ("datetime2_more_digits", "orders", "ordered_at datetime2(7)", "SELECT order_id, ordered_at FROM orders",
         None),
        ("decimal_to_int", "products", "unit_price int", "SELECT product_id, unit_price FROM products", both25),
        ("float_to_int", "products", "rating int", "SELECT product_id, rating FROM products", both25),
        ("datetime_to_datetime2", "calendar", "dt datetime2(3)", "SELECT cal_date, dt FROM calendar", both25),
        ("int_to_varchar", "m_target", "qty varchar(10)", "SELECT id, qty FROM m_target", both25),
        ("varchar_to_int", "m_source_dup", "val int", "SELECT id, val FROM m_source_dup", both25),
        ("date_to_datetime", "orders", "due_date datetime", "SELECT order_id, due_date FROM orders", both25),
    ]
    out = []
    for slug, table, change, check, expect in rows:
        expect = expect or {}
        out.append(case("k02_" + slug, ["K02"], "ALTER COLUMN %s of %s" % (change, table),
                        "ALTER TABLE %s ALTER COLUMN %s" % (table, change), check,
                        oracle=expect.get("oracle") or ora_runs, postgres=expect.get("postgres")))
    return out


# -- F9: a text literal written into a column of another type (M02) --------------------------------------------------
# Class: the table above tsql_dml._text_value (the column type and the text). Rows: '' and signed integers into int
# (UPDATE, INSERT, multi-row VALUES, MERGE, UPDATE .. FROM), a number text and '' into decimal, '' and a currency text
# into money, an exponent, '' and '-' into float, bit words and numbers, '' into date and
# uniqueidentifier, the refused integer texts; '' into a text column stays the accepted Oracle difference (W01).

def text_value_cases():
    both25 = {"oracle": refused("R25"), "postgres": refused("R25")}
    pri = "SELECT order_id, total_amount, discount_pct, is_priority, due_date FROM orders"
    rows = [
        ("int_blank_update", "UPDATE m_target SET qty = '' WHERE id = 1", M_TARGET, None),
        ("int_signed_insert", "INSERT INTO m_target (id, val, qty) VALUES (9, 'x', ' - 5 ')", M_TARGET, None),
        ("int_multi_row_texts", "INSERT INTO m_target (id, val, qty) VALUES (9, 'a', ''), (10, 'b', '+')", M_TARGET,
         None),
        ("int_decimal_text", "UPDATE m_target SET qty = '12.5' WHERE id = 1", M_TARGET, both25),
        ("int_out_of_range", "UPDATE m_target SET qty = '3000000000' WHERE id = 1", M_TARGET, both25),
        ("decimal_text", "UPDATE orders SET discount_pct = ' 2.345 ' WHERE order_id = 1001", pri, None),
        ("decimal_blank", "UPDATE orders SET discount_pct = '' WHERE order_id = 1001", pri, both25),
        ("money_blank", "UPDATE orders SET total_amount = '' WHERE order_id = 1002", pri, None),
        ("money_currency", "UPDATE orders SET total_amount = '$12' WHERE order_id = 1002", pri, both25),
        ("float_exponent", "UPDATE products SET rating = ' 1e2 ' WHERE product_id = 1",
         "SELECT product_id, rating FROM products", None),
        ("float_blank", "UPDATE products SET rating = '' WHERE product_id = 2",
         "SELECT product_id, rating FROM products", None),
        ("float_dash", "UPDATE products SET rating = '-' WHERE product_id = 2",
         "SELECT product_id, rating FROM products", both25),
        ("bit_true", "UPDATE orders SET is_priority = ' True ' WHERE order_id = 1002", pri, None),
        ("bit_blank", "UPDATE orders SET is_priority = '' WHERE order_id = 1001", pri, None),
        ("bit_number", "UPDATE orders SET is_priority = '2' WHERE order_id = 1002", pri, None),
        ("bit_word_bad", "UPDATE orders SET is_priority = 'yes' WHERE order_id = 1002", pri, both25),
        ("date_blank", "UPDATE orders SET due_date = '' WHERE order_id = 1001", pri, None),
        ("guid_blank", "UPDATE customers SET customer_guid = '' WHERE customer_id = 1",
         "SELECT customer_id, customer_guid FROM customers", both25),
        ("merge_texts", "MERGE m_target AS t USING m_source AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET qty = '' "
                        "WHEN NOT MATCHED THEN INSERT (id, val, qty) VALUES (s.id, s.val, '+');", M_TARGET, None),
        ("update_from_blank", "UPDATE a SET qty = '' FROM m_target a JOIN m_source s ON s.id = a.id", M_TARGET, None),
        ("cte_renamed_blank", "WITH x AS (SELECT id, qty AS q FROM m_target WHERE id < 3) UPDATE x SET q = ''",
         M_TARGET, None),
        ("cte_name_of_text_column", "WITH x AS (SELECT id, val AS qty FROM m_target WHERE id < 3) UPDATE x SET "
                                    "qty = 'Z'", M_TARGET, None),
        ("text_column_blank", "UPDATE orders SET status = '' WHERE order_id = 1001", ORDERS,
         {"oracle": {"refuse": None, "warnings": ["W01"], "known": "empty_vs_null"}}),
    ]
    out = []
    for slug, tsql, check, expect in rows:
        expect = expect or {}
        out.append(case("txt_" + slug, ["M02"], "%s" % tsql, tsql, check, oracle=expect.get("oracle"),
                        postgres=expect.get("postgres")))
    return out


# -- F7 / F8: the PostgreSQL row-locator forms (M04, M06, M07, M10, M12) --------------------------------------------
# Class: every PostgreSQL form that finds the target rows again by ctid. ctid is unique only inside one table; on a
# partitioned table (loc_part: PostgreSQL range partitions, a plain table on SQL Server and Oracle; the catalogue
# reads relkind 'p' as a table) the same ctid stands in each partition, so the forms compare (tableoid, ctid). Rows:
# UPDATE .. FROM with a LEFT JOIN, UPDATE and DELETE through a CTE, DELETE .. FROM with a LEFT JOIN, UPDATE .. OUTPUT
# deleted, MERGE .. BY SOURCE with two clauses; F8: OUTPUT deleted with a qualified SET column.

PART = "SELECT id, grp, qty FROM loc_part"


def locator_cases():
    pg_only = {"oracle": refused("R20")}
    rows = [
        ("part_update_left_join", "UPDATE .. FROM .. LEFT JOIN (the ctid form)",
         "UPDATE p SET qty = 0 FROM loc_part p LEFT JOIN m_source s ON s.id = p.id WHERE s.id IS NULL AND p.grp = 1",
         PART, None),
        ("part_cte_update", "UPDATE through a TOP CTE",
         "WITH x AS (SELECT TOP 2 * FROM loc_part ORDER BY id) UPDATE x SET qty = qty + 1", PART, None),
        ("part_cte_delete", "DELETE through a TOP CTE",
         "WITH x AS (SELECT TOP 1 * FROM loc_part ORDER BY id DESC) DELETE FROM x", PART, None),
        ("part_delete_left_join", "DELETE .. FROM .. LEFT JOIN",
         "DELETE p FROM loc_part p LEFT JOIN m_source s ON s.id = p.id WHERE s.id IS NULL AND p.grp = 2", PART,
         None),
        ("part_output_deleted", "UPDATE .. OUTPUT deleted (the old row joined by ctid)",
         "UPDATE loc_part SET qty = qty + 1 OUTPUT deleted.qty, inserted.qty WHERE id = 1", None, pg_only),
        ("part_merge_by_source", "MERGE .. BY SOURCE with two clauses (the FULL JOIN form)",
         "MERGE loc_part AS t USING (SELECT id FROM m_source) AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET "
         "qty = 1 WHEN NOT MATCHED BY SOURCE AND t.grp = 1 THEN DELETE;", PART, None),
        ("output_deleted_qualified_set", "UPDATE .. OUTPUT deleted with a qualified SET column",
         "UPDATE m_target SET m_target.qty = 1 OUTPUT deleted.qty WHERE id = 1", None, pg_only),
    ]
    out = []
    for slug, why, tsql, check, expect in rows:
        expect = expect or {}
        out.append(case("loc_" + slug, ["M04" if "OUTPUT" in tsql else "M06"], why, tsql, check,
                        oracle=expect.get("oracle"), postgres=expect.get("postgres")))
    return out


# == ==

CUST = "SELECT customer_id, credit_limit FROM customers"
ORACLE_BLANK_NULL = {"refuse": None, "warnings": ["W01"], "known": "empty_vs_null"}


def _rows(prefix, rows, rules):
    out = []
    for slug, tsql, check, expect in rows:
        expect = expect or {}
        out.append(case(prefix + slug, rules, tsql, tsql, check, oracle=expect.get("oracle"),
                        postgres=expect.get("postgres")))
    return out


# -- N1: a W01 that another rule raised stays after M02 ---------------------------------------------------------------
# Class: every write in which M02 rewrites a text literal while a W01 of another source stands: the column form of
# ``col = ''`` (L06, Oracle stores the '' rows as NULL), LEN of a text column, a '' that M02 itself
# turns into 0. Customer 4 has note '' (NULL on Oracle), so Oracle changes one row less: the difference is known, and
# W01 must name it. The last row is the control without M02.

def n1_cases():
    rows = [
        ("text_set_blank_where", "UPDATE customers SET credit_limit = '5' WHERE note = ''", CUST,
         {"oracle": ORACLE_BLANK_NULL}),
        ("blank_set_blank_where", "UPDATE customers SET credit_limit = '' WHERE note = ''", CUST,
         {"oracle": ORACLE_BLANK_NULL}),
        ("text_set_len_where", "UPDATE customers SET credit_limit = '5' WHERE LEN(note) = 0", CUST,
         {"oracle": ORACLE_BLANK_NULL}),
        ("merge_text_blank_on", "MERGE customers AS t USING (SELECT 4 AS id) AS s ON t.customer_id = s.id AND t.note "
                                "= '' WHEN MATCHED THEN UPDATE SET credit_limit = '5';", CUST,
         {"oracle": ORACLE_BLANK_NULL}),
        ("number_set_blank_where", "UPDATE customers SET credit_limit = 7 WHERE note = ''", CUST,
         {"oracle": ORACLE_BLANK_NULL}),
    ]
    return _rows("n1_", rows, ["M02", "L06"])


# -- N7: a text literal in parentheses written into a typed column (M02) ---------------------------------------------
# Class: the value of a write is a text literal inside one or more parentheses: SQL Server converts it as the bare
# literal. Rows: '' and a number text into int (UPDATE, nested, INSERT VALUES), '' into decimal (Msg 8114: R25),
# '' into a text column (the known Oracle difference).

def paren_cases():
    both25 = {"oracle": refused("R25"), "postgres": refused("R25")}
    pri = "SELECT order_id, total_amount, discount_pct, is_priority, due_date FROM orders"
    rows = [
        ("int_blank", "UPDATE m_target SET qty = ('') WHERE id = 1", M_TARGET, None),
        ("int_text_nested", "UPDATE m_target SET qty = (('7')) WHERE id = 2", M_TARGET, None),
        ("insert_values", "INSERT INTO m_target (id, val, qty) VALUES (9, 'x', (' 5 '))", M_TARGET, None),
        ("merge_insert", "MERGE m_target AS t USING m_source AS s ON t.id = s.id WHEN NOT MATCHED THEN INSERT (id, "
                         "val, qty) VALUES (s.id, s.val, (''));", M_TARGET, None),
        ("decimal_blank", "UPDATE orders SET discount_pct = ('') WHERE order_id = 1001", pri, both25),
        ("text_column_blank", "UPDATE orders SET status = ('') WHERE order_id = 1001", ORDERS,
         {"oracle": ORACLE_BLANK_NULL}),
    ]
    return _rows("paren_", rows, ["M02"])


# -- N5: a sign followed by blanks in a text written into a number column (M02) ---------------------------------------
# Class: the table above tsql_dml._text_value, by column type, for '- 5', '+ 5', ' -5 ' and an exponent: SQL Server
# 2022 accepts blanks after the sign for int types, decimal, money and bit, and raises Msg 8114 for float.

def sign_cases():
    both25 = {"oracle": refused("R25"), "postgres": refused("R25")}
    pri = "SELECT order_id, total_amount, discount_pct, is_priority FROM orders"
    rating = "SELECT product_id, rating FROM products"
    rows = [
        ("float_blank_minus", "UPDATE products SET rating = '- 5' WHERE product_id = 1", rating, both25),
        ("float_blank_plus", "UPDATE products SET rating = '+ 5' WHERE product_id = 1", rating, both25),
        ("float_blank_exponent", "UPDATE products SET rating = '- 5e1' WHERE product_id = 1", rating, both25),
        ("float_padded", "UPDATE products SET rating = ' -5 ' WHERE product_id = 1", rating, None),
        ("float_point", "UPDATE products SET rating = '-.5' WHERE product_id = 1", rating, None),
        ("decimal_blank_minus", "UPDATE orders SET discount_pct = '- 5' WHERE order_id = 1001", pri, None),
        ("decimal_blank_point", "UPDATE orders SET discount_pct = '- .5' WHERE order_id = 1001", pri, None),
        ("money_blank_minus", "UPDATE orders SET total_amount = '- 5' WHERE order_id = 1002", pri, None),
        ("bigint_blank_plus", "UPDATE order_lines SET big_qty = '+ 7' WHERE order_id = 1001 AND line_no = 1",
         "SELECT order_id, line_no, big_qty FROM order_lines", None),
        ("int_two_blanks", "UPDATE m_target SET qty = '-  5' WHERE id = 1", M_TARGET, None),
        ("bit_blank_minus", "UPDATE orders SET is_priority = '- 1' WHERE order_id = 1001", pri, None),
        ("bit_blank_zero", "UPDATE orders SET is_priority = '+ 0' WHERE order_id = 1002", pri, None),
    ]
    return _rows("sign_", rows, ["M02"])


# -- N2 / N3 / N4: the clauses and the literal types of a computed column (K05) ---------------------------------------
# Class: the modifiers of ``c AS (expr)``: PERSISTED (Oracle has no such word: its virtual column already gives the
# value), PERSISTED NOT NULL (both targets must keep NOT NULL: SQL Server raises Msg 515 for a NULL result), another
# column constraint after it (UNIQUE: Msg 2627); and the decisive literal rows of K05: an int literal counts as
# decimal(its digits, 0), so decimal(28,10) * 3 is decimal(30,10) (as an int, decimal(10,0), the precision would pass
# 38 and SQL Server would cut the scale to 9).

def computed_cases():
    rows = [
        # slug, columns and expression, rows of values (one tuple per INSERT), refusal
        ("persisted", "a int, b int, c AS (a - b) PERSISTED", ("a", "b"), [("5", "3"), ("NULL", "1")], None),
        ("persisted_not_null", "a int, b int, c AS (a * b) PERSISTED NOT NULL", ("a", "b"), [("2", "3"), ("-4", "5")],
         None),
        ("persisted_not_null_violation", "a int, b int, c AS (a * b) PERSISTED NOT NULL", ("a", "b"),
         [("2", "3"), ("NULL", "1")], None),
        ("persisted_unique", "a int, b int, c AS (a + b) PERSISTED CONSTRAINT cc_b04_uq UNIQUE", ("a", "b"),
         [("1", "2"), ("2", "1")], None),
        ("dec28_mul_literal", "a decimal(28,10), b int, c AS (a * 3)", ("a", "b"),
         [("1.1234567891", "0"), ("123456789012345678.1234567891", "0")], None),
        ("dec28_mul_negative_literal", "a decimal(28,10), b int, c AS (a * -3)", ("a", "b"),
         [("1.1234567891", "0")], None),
        ("dec28_add_literal", "a decimal(28,10), b int, c AS (a + 3)", ("a", "b"), [("-1.1234567891", "0")], None),
        ("dec28_mul_big_literal", "a decimal(28,10), b int, c AS (a * 3000000000)", ("a", "b"),
         [("1.1234567891", "0")], "R25"),
    ]
    out = []
    for n, (slug, columns, names, values, refusal) in enumerate(rows, start=1):
        table = "cc_b%02d" % n
        cols = ", ".join(names)
        inserts = ["INSERT INTO %s (%s) VALUES (%s)" % (table, cols, ", ".join(v)) for v in values]
        select = "SELECT %s, c FROM %s" % (cols, table)
        check = "INSERT INTO %s (%s) VALUES %s; %s" % (table, cols, ", ".join("(%s)" % ", ".join(v) for v in values),
                                                       select)
        expect = refused(refusal) if refusal else runs()
        oracle = refused(refusal) if refusal else runs(warnings=["W14"])
        out.append(case("k05_" + slug, ["K05"], "computed column (%s)" % columns,
                        "CREATE TABLE %s (%s)" % (table, columns), check, oracle=oracle, postgres=expect,
                        proof_check={"oracle": inserts + [select], "postgres": inserts + [select]}))
    return out


# -- N6: a column type whose target type holds a wider range (K01, K02) -----------------------------------------------
# Class: a T-SQL type that maps to a target type with a wider range: smallmoney (-214748.3648 .. 214748.3647) is
# NUMBER(10,4) / numeric(10,4) (up to 999999.9999); tinyint and the Oracle bit already carry a CHECK. CREATE TABLE
# keeps the SQL Server range with a CHECK (Msg 8115 on SQL Server, a check error on the targets); ALTER COLUMN to such
# a type is R25 (the K02 rows of tinyint and bit). The ALTER rows are in sm_alter_cases (with the K02 cases at the end).

def smallmoney_cases():
    rows = [
        ("create_in_range", ["214748.3647", "-214748.3648", "0.0001"]),
        ("create_over", ["1", "214748.3648"]),
        ("create_under", ["-214748.3649"]),
    ]
    out = []
    for n, (slug, values) in enumerate(rows, start=1):
        table = "sm_t%02d" % n
        inserts = ["INSERT INTO %s (id, a) VALUES (%d, %s)" % (table, i, v) for i, v in enumerate(values, start=1)]
        select = "SELECT id, a FROM %s" % table
        check = "INSERT INTO %s (id, a) VALUES %s; %s" % (
            table, ", ".join("(%d, %s)" % (i, v) for i, v in enumerate(values, start=1)), select)
        out.append(case("sm_" + slug, ["K01"], "smallmoney column, values %s" % ", ".join(values),
                        "CREATE TABLE %s (id int NOT NULL PRIMARY KEY, a smallmoney NULL)" % table, check,
                        oracle=runs(warnings=["W14"]), postgres=runs(),
                        proof_check={"oracle": inserts + [select], "postgres": inserts + [select]}))
    return out


def sm_alter_cases():
    both25 = {"oracle": refused("R25"), "postgres": refused("R25")}
    rows = [
        ("alter_money_to_smallmoney", "ALTER TABLE orders ALTER COLUMN total_amount smallmoney",
         "UPDATE orders SET total_amount = 300000 WHERE order_id = 1001; SELECT order_id, total_amount FROM orders",
         ["UPDATE orders SET total_amount = 300000 WHERE order_id = 1001",
          "SELECT order_id, total_amount FROM orders"]),
        ("alter_decimal_to_smallmoney", "ALTER TABLE order_lines ALTER COLUMN discount smallmoney",
         "UPDATE order_lines SET discount = 300000 WHERE order_id = 1001; SELECT order_id, line_no, discount FROM "
         "order_lines", ["UPDATE order_lines SET discount = 300000 WHERE order_id = 1001",
                         "SELECT order_id, line_no, discount FROM order_lines"]),
        ("alter_datetime_to_varchar", "ALTER TABLE calendar ALTER COLUMN dt2 varchar(30)",
         "SELECT cal_date, dt2 FROM calendar", None),
    ]
    out = []
    for slug, tsql, check, proof in rows:
        out.append(case("k02_" + slug, ["K02"], "%s" % tsql, tsql, check,
                        oracle=both25["oracle"], postgres=both25["postgres"],
                        proof_check={"oracle": proof, "postgres": proof} if proof else None))
    return out


# -- inputs that did not hold --------------------------------------------------------------------------
# (M08: a text expression in a write filter that the rules cannot type: R19; the batch, P1 with the
# query and expression rules of T2-T4, types LEFT, RIGHT and + on Oracle and + on PostgreSQL, so those rows run;
# the expectations follow the batch), (Oracle
# TRUNCATE of a table without identity: R47 while the catalogue has no identity flag), (a UNIQUE
# index on a nullable column: SQL Server allows one NULL, both targets many: known), (M01 with N'..'
# and plain text in one VALUES column; with nchar_keep the N stays, as on a WE8MSWIN1252 database for a character
# outside it: ORA-12704 in UNION ALL), (the M13 DELETE-only MERGE on a table whose first column is an
# identity), K01 text sizes over the Oracle STANDARD limits: R25 with the size that fits.

def review_cases():
    r19 = {"oracle": refused("R19"), "postgres": refused("R19")}
    both25 = {"oracle": refused("R25"), "postgres": refused("R25")}
    ora25 = {"oracle": refused("R25")}
    known_both = {"oracle": {"refuse": None, "warnings": ["W14"], "known": "by_design"},
                  "postgres": {"refuse": None, "warnings": [], "known": "by_design"}}
    rows = [
        ("m08_left", "UPDATE m_target SET qty = 0 WHERE LEFT(val, 1) = 'a'", M_TARGET, {"postgres": refused("R19")}),
        ("m08_right", "UPDATE m_target SET qty = 0 WHERE RIGHT(val, 1) = 'b'", M_TARGET,
         {"postgres": refused("R19")}),
        ("m08_coalesce", "UPDATE m_target SET qty = 0 WHERE COALESCE(val, 'z') = 'z'", M_TARGET, r19),
        ("m08_isnull_blank", "DELETE FROM m_target WHERE ISNULL(val, '') = ''", M_TARGET,
         {"postgres": refused("R19")}),
        ("m08_concat", "UPDATE m_target SET qty = 0 WHERE val + 'x' = 'ax'", M_TARGET, None),
        # the fixture catalogue has the identity flags of a live refresh: Oracle truncates a table
        # that the catalogue proves free of identity columns (W14)
        ("m15_truncate_no_identity", "TRUNCATE TABLE m_source_dup", "SELECT id, val FROM m_source_dup",
         {"oracle": runs(warnings=["W14"])}),
        ("k04_unique_nullable", "CREATE UNIQUE INDEX m_target_ux ON m_target (val)",
         "INSERT INTO m_target (id, val, qty) VALUES (8, NULL, 1); SELECT id, val FROM m_target", known_both),
        ("m01_mixed_national", "INSERT INTO customers (customer_id, code, name, is_active) VALUES (105, 'C105', "
                               "N'新山 Kedai', 1), (106, 'C106', 'Kedai Ali', 1)",
         "SELECT customer_id, code, name, is_active FROM customers WHERE customer_id > 100", None),
        ("m01_mixed_national_keep", "INSERT INTO customers (customer_id, code, name, is_active) VALUES (105, "
                                    "'C105', N'Kedai Ali', 1), (106, 'C106', 'Kedai Abu', 1)",
         "SELECT customer_id, code, name, is_active FROM customers WHERE customer_id > 100", None),
        ("m13_delete_only_identity", "MERGE t_trunc AS t USING (SELECT val AS v FROM m_target WHERE id = 2) AS s ON "
                                     "t.v = s.v WHEN MATCHED THEN DELETE;", "SELECT id, v FROM t_trunc", None),
        ("k01_nvarchar_4000", "CREATE TABLE big_t1 (a nvarchar(4000))", "SELECT a FROM big_t1", ora25),
        ("k01_varchar_8000", "CREATE TABLE big_t2 (a varchar(8000))", "SELECT a FROM big_t2", ora25),
        ("k01_nchar_3000", "CREATE TABLE big_t3 (a nchar(3000))", "SELECT a FROM big_t3", ora25),
        ("k01_char_8000", "CREATE TABLE big_t4 (a char(8000))", "SELECT a FROM big_t4", ora25),
        ("k01_sizes_that_fit", "CREATE TABLE big_t5 (a nvarchar(2000), b varchar(4000), c nchar(1000), "
                               "d char(2000))", "SELECT a, b, c, d FROM big_t5", None),
    ]
    out = []
    for slug, tsql, check, expect in rows:
        expect = dict(expect or {})
        rules = {"m08": ["M08"], "m15": ["M15"], "k04": ["K04"], "m01": ["M01"], "m13": ["M13"],
                 "k01": ["K01"]}[slug.split("_")[0]]
        oracle = expect.get("oracle")
        if oracle is None and tsql.startswith("CREATE"):
            oracle = runs(warnings=["W14"])
        proof = None
        if tsql.startswith("CREATE"):
            proof = {t: ([s.strip() for s in check.split(";")]) for t in ("oracle", "postgres")}
        out.append(case("v_" + slug, rules, "first reports: %s" % tsql, tsql, check, oracle=oracle,
                        postgres=expect.get("postgres"), proof_check=proof,
                        options={"nchar_keep": True} if slug.endswith("_keep") else None))
    return out


# (group, generator) in file order; the ALTER cases (k02_cases, sm_alter_cases) stay last (the module docstring)
GENERATORS = [("writes", m06_cases), ("writes", m07_cases), ("writes", insert_cases), ("writes", k05_cases),
              ("writes", text_value_cases), ("writes", locator_cases),
              ("inputs", n1_cases), ("inputs", paren_cases), ("inputs", sign_cases), ("inputs", computed_cases),
              ("inputs", smallmoney_cases), ("inputs", review_cases),
              ("writes", k02_cases), ("inputs", sm_alter_cases)]


def all_cases():
    out = []
    for group, gen in GENERATORS:
        for item in gen():
            item["group"] = group
            item["id"] = PREFIXES[group] + item["slug"]
            out.append(item)
    ids = [c["id"] for c in out]
    if len(ids) != len(set(ids)):
        raise SystemExit("duplicate case ids")
    return out


# -- recording -----------------------------------------------------------------------------------------------------

def reference(item, db):
    """expect.mssql of one case: the SQL Server run of its T-SQL and check in one rolled-back transaction."""
    import check_tsql_engines as cte
    ref, ref_chk = cte.go("mssql", item["tsql"], item.get("check"), db)
    out = {"columns": None, "rows": None, "row_count": None, "affected": None, "check_columns": None,
           "check_rows": None, "check_row_count": None, "error": None, "truncated": False}
    if not ref["ok"]:
        out["error"] = ref["error"]
        return out
    if ref_chk is not None and not ref_chk["ok"]:
        out["error"] = ref_chk["error"]
        return out
    out["affected"] = ref.get("affected")
    if ref.get("result_sets"):
        out["columns"], out["rows"], out["row_count"] = ref["columns"], ref["rows"], ref["row_count"]
    if ref_chk is not None:
        out["check_columns"], out["check_rows"] = ref_chk["columns"], ref_chk["rows"]
        out["check_row_count"] = ref_chk["row_count"]
    return out


def corpus_case(item, mssql):
    target = {t: dict(item[t], sql=None) for t in ("oracle", "postgres")}
    for t in target:
        extra = {k: target[t][k] for k in ("known_error", "known_rows") if target[t].get(k) is not None}
        target[t] = {"sql": None, "refuse": target[t].get("refuse"), "warnings": list(target[t].get("warnings") or []),
                     "known": target[t].get("known"), **extra}
    return {
        "id": item["id"], "category": "dml", "rules": item["rules"], "probe": None, "why": item["why"],
        "tsql": item["tsql"], "mode": "write", "options": dict(item.get("options") or {}), "schema": "fixture",
        "db": dict(DB),
        "check": item.get("check"), "ordered": item.get("ordered", False),
        "expect": {"mssql": mssql, "oracle": target["oracle"], "postgres": target["postgres"]},
        "proof": {"oracle": None, "postgres": None},
        "proof_check": item.get("proof_check") or {"oracle": None, "postgres": None},
    }


def _same_input(item, old):
    """True when a recorded case ran the same SQL Server statements as the generated one."""
    return old is not None and old.get("tsql") == item["tsql"] and old.get("check") == item.get("check")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list", action="store_true", help="print the case ids and expectations")
    parser.add_argument("--write", action="store_true", help="record the SQL Server results and write dml.json")
    parser.add_argument("--group", action="append", choices=sorted(PREFIXES),
                        help="the groups whose SQL Server results --write records (the others keep theirs)")
    parser.add_argument("--db", help="the private dml database of the SQL Server run (for example tsqlt_dml)")
    parser.add_argument("--env-dir", help="folder of dbs.env and dbs-mssql.env")
    args = parser.parse_args(argv)
    items = all_cases()
    if args.list or not args.write:
        for item in items:
            print("%-60s oracle=%s postgres=%s" % (item["id"], item["oracle"].get("refuse") or "runs",
                                                   item["postgres"].get("refuse") or "runs"))
        print("%d cases" % len(items))
        return 0
    if not args.db or not args.group:
        parser.error("--write needs --db and --group")
    with open(CORPUS, encoding="utf-8") as handle:
        doc = json.load(handle)
    old = {c["id"]: c for c in doc["cases"]}
    for item in items:
        if item["group"] not in args.group and not _same_input(item, old.get(item["id"])):
            raise SystemExit("%s: no recorded SQL Server result for this input (add --group %s)" % (
                item["id"], item["group"]))
    sys.path.insert(0, str(TOOL_DIR / "tests" / "engines"))
    import check_tsql_engines as cte
    if args.env_dir:
        cte.eng.set_env_dir(args.env_dir)
    if not cte.eng.exists_db("mssql", args.db):
        # a missing database gives a login error for every case, which would be recorded as the SQL Server result
        raise SystemExit("the SQL Server database %s does not exist (build it with check_tsql_engines.py --db-prefix "
                         "P --keep-dbs --category dml)" % args.db)
    new = []
    for item in items:
        if item["group"] not in args.group:
            new.append(corpus_case(item, old[item["id"]]["expect"]["mssql"]))
            continue
        mssql = reference(item, args.db)
        new.append(corpus_case(item, mssql))
        print("%-60s %s" % (item["id"], ("error: " + mssql["error"][:90]) if mssql["error"] else
                            "affected %s, %s check rows" % (mssql["affected"], mssql["check_row_count"])))
    cte.eng.close_all()
    prefixes = tuple(PREFIXES.values())
    doc["cases"] = [c for c in doc["cases"] if not c["id"].startswith(prefixes)] + new
    with open(CORPUS, "w", encoding="utf-8") as handle:
        json.dump(doc, handle, ensure_ascii=False, indent=1)
        handle.write("\n")
    print("wrote %d cases into %s" % (len(new), CORPUS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
