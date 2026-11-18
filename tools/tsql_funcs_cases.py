#!/usr/bin/env python3
"""Generate the class cases of the X and S rules of tsql_expr.py for the funcs corpus.

usage: python tools/tsql_funcs_cases.py [--record] [--corpus] [--list] [--prefix NAME] [--env-dir DIR]

Each reported defect names one input; the fix covers the class of inputs that it belongs to. The tables
below hold one class each and give every case
its T-SQL on the probe fixture (the funcs category database: the base tables and ``fs`` / ``ff``; synthetic data, no
real data), its rules and what each target must do: equal rows with SQL Server 2022 (the default), a refusal
(``refuse``), an accepted difference (``known`` with its warning) or a skip that names the owner of the missing part.
A case that reads the column ``s`` of ``fs`` skips row 4: its '' is NULL on
Oracle (the empty_vs_null difference of W01), and the class cases prove the rule, not that difference.

* ``--record`` runs every case on SQL Server 2022 (``tests/engines/tsql_engine.py``; the settings of ``dbs-mssql.env``
  in ``--env-dir``, default ``TSQL_ENV_DIR``) in a private database ``<prefix>_funcs`` (the fixture and the funcs
  extras; built at the start, dropped at the end) and keeps the result (the harness normalisation) in
  ``tools/tsql_funcs_cases.json``. A case keeps its recorded result while its T-SQL and mode do not change.
* ``--corpus`` writes the cases into ``tests/tsql_corpus/funcs.json`` (ids ``funcs/<class>_<case>``, after the probe
  cases; the earlier cases of this tool, ``probe.file`` ``tsql_funcs_cases.json``, are replaced): ``expect.mssql`` is the recorded result, the goldens are null.
  ``check_tsql_engines.py --category funcs --only <ids>`` then proves the rows on Oracle XE 18c and PostgreSQL 16.

Run it with a Python that has sqlglot 30.23.0 (and pymssql for ``--record``). It prints no password.
"""
import argparse
import json
import os
import sys
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent.parent
CASES_FILE = TOOL_DIR / "tools" / "tsql_funcs_cases.json"
ABOUT = "Class cases of the X and S rules of tsql_expr.py for the funcs corpus."
FUNCS = TOOL_DIR / "tests" / "tsql_corpus" / "funcs.json"
TARGETS = ("oracle", "postgres")
NOT_ROW4 = "id <> 4"  # fs row 4: s = '' (NULL on Oracle)

# -- the classes -------------------------------------------------------------------------------------------------
# (case suffix, rules, why, T-SQL[, {target: {"refuse": id} | {"known": kind, "warnings": [..]}}])

X11_NULL = [
    ("coalesce_blank", ["X11", "X12"], "ISNULL(s, '') is never NULL: Oracle must not test it (its '' is NULL)",
     "SELECT id, 'a' + ISNULL(s, '') AS x FROM fs WHERE id <> 4 ORDER BY id"),
    ("coalesce_inner_plus", ["X11", "X12"], "ISNULL(ns + ' ', '') inside a chain",
     "SELECT id, s + '|' + ISNULL(ns + ' ', '') + 'z' AS x FROM fs WHERE id <> 4 ORDER BY id"),
    ("coalesce_all_nullable", ["X11"], "COALESCE of two nullable columns is NULL only when both are NULL",
     "SELECT o.order_id, 'a' + COALESCE(o.status, c.state) AS x FROM orders o LEFT JOIN customers c "
     "ON c.customer_id = o.customer_id ORDER BY o.order_id"),
    ("coalesce_null_first", ["X11"], "ISNULL(NULL, s): the NULL argument does not make it NULL",
     "SELECT id, 'a' + ISNULL(NULL, s) AS x FROM fs WHERE id <> 4 ORDER BY id"),
    ("coalesce_three", ["X11"], "COALESCE(s, ns, 'none') is never NULL",
     "SELECT id, '<' + COALESCE(s, ns, 'none') + '>' AS x FROM fs WHERE id <> 4 ORDER BY id"),
    ("iif_blank", ["X11"], "IIF(n > 0, s, ''): NULL only when n > 0 and s is NULL (the '' branch is not NULL)",
     "SELECT id, 'a' + IIF(n > 0, s, '') AS x FROM fs WHERE id <> 4 ORDER BY id"),
    ("case_blank_else", ["X11"], "CASE .. ELSE '' END: NULL only through the column branch",
     "SELECT id, 'a' + CASE WHEN n > 0 THEN s ELSE '' END + 'b' AS x FROM fs WHERE id <> 4 ORDER BY id"),
    ("case_simple_null_branch", ["X11"], "a simple CASE with a NULL branch and a literal ELSE",
     "SELECT id, 'a' + CASE n WHEN 7 THEN s WHEN 0 THEN NULL ELSE 'q' END AS x FROM fs WHERE id <> 4 ORDER BY id"),
    ("case_no_else", ["X11"], "a CASE without ELSE is NULL when no branch matches",
     "SELECT id, 'a' + CASE WHEN n > 0 THEN 'p' END AS x FROM fs ORDER BY id"),
    ("case_all_blank", ["X11"], "a CASE whose branches are all '' is never NULL",
     "SELECT id, 'a' + CASE WHEN n > 0 THEN '' ELSE '' END + 'b' AS x FROM fs ORDER BY id"),
    ("replicate_count_zero", ["X11", "S09", "S01"], "REPLICATE with a count that can be 0 ('' in SQL "
     "Server, NULL from Oracle RPAD) or negative (NULL)",
     "SELECT id, REPLICATE('0', 5 - LEN(s)) + s AS code FROM fs WHERE id <> 4 ORDER BY id"),
    ("space_count", ["X11", "S09"], "SPACE(n) with n = 0 ('') and n < 0 (NULL) inside a chain",
     "SELECT id, 'a' + SPACE(n) + 'b' AS x FROM fs ORDER BY id"),
    ("replicate_column_text", ["X11", "S09", "S01"], "REPLICATE(s, n) with a column text and a computed count",
     "SELECT id, '[' + REPLICATE(s, 2 - LEN(s) + 1) + ']' AS x FROM fs WHERE id <> 4 ORDER BY id"),
    ("null_variable", ["X11", "V01"], "a declared variable without a value is NULL: the chain is NULL",
     "DECLARE @v varchar(10); SELECT id, s + @v AS x FROM fs ORDER BY id"),
    ("null_in_function", ["X11"], "UPPER(NULL) is NULL: the chain is NULL",
     "SELECT id, 'a' + UPPER(NULL) AS x FROM fs ORDER BY id"),
    ("null_cast", ["X11", "X09"], "CAST(NULL AS varchar(5)) is NULL: the chain is NULL",
     "SELECT id, 'a' + CAST(NULL AS varchar(5)) + s AS x FROM fs ORDER BY id"),
    ("null_substring_length", ["X11", "S05"], "SUBSTRING(s, 1, NULL) is NULL",
     "SELECT id, s + SUBSTRING(s, 1, NULL) AS x FROM fs ORDER BY id"),
    ("concat_never_null", ["X11", "S12"], "CONCAT reads NULL as '': never NULL",
     "SELECT id, 'a' + CONCAT(s, '') AS x FROM fs WHERE id <> 4 ORDER BY id"),
    ("concat_ws_never_null", ["X11", "S13"], "CONCAT_WS skips NULL: never NULL",
     "SELECT id, 'a' + CONCAT_WS(',', s, ns) AS x FROM fs WHERE id <> 4 ORDER BY id"),
    ("reverse_subquery", ["X11", "S10"], "REVERSE on Oracle is a subquery: its own NULL test in parentheses",
     "SELECT id, 'a' + REVERSE(s) AS x FROM fs WHERE id <> 4 ORDER BY id"),
    ("ltrim_blank", ["X11"], "LTRIM('   ') is '' (Oracle NULL, which || ignores): the column is the test",
     "SELECT id, 'a' + LTRIM(s) + 'b' AS x FROM fs WHERE id <> 4 ORDER BY id"),
]

P_NULL = "FROM products p CROSS JOIN %s WHERE p.product_id = 1"  # product 1: every number column is NULL
X12_TYPE = [
    ("int_decimal", ["X12"], "ISNULL(int, decimal) truncates the decimal (a reported no-op: COALESCE kept 12.3456)",
     "SELECT l.order_id, l.line_no, ISNULL(p.qty_on_hand, l.unit_price) AS x " + P_NULL % "order_lines l" +
     " ORDER BY 1, 2"),
    ("int_float", ["X12"], "ISNULL(int, float) truncates the float",
     "SELECT f.id, ISNULL(p.qty_on_hand, f.f) AS x " + P_NULL % "ff f" + " ORDER BY 1"),
    ("int_money", ["X12"], "ISNULL(int, money) rounds the money (as CAST(money AS int))",
     "SELECT o.order_id, ISNULL(p.qty_on_hand, o.total_amount) AS x " + P_NULL % "orders o" + " ORDER BY 1"),
    ("int_bigint", ["X12"], "ISNULL(int, bigint) keeps a bigint in the int range",
     "SELECT l.order_id, l.line_no, ISNULL(o.customer_id, l.big_qty) AS x FROM orders o CROSS JOIN order_lines l "
     "WHERE o.order_id = 1016 AND l.order_id < 1010 ORDER BY 1, 2"),
    ("int_bigint_overflow", ["X12"], "ISNULL(int, bigint) over the int range raises (8115) on SQL Server",
     "SELECT ISNULL(o.customer_id, l.big_qty) AS x FROM orders o CROSS JOIN order_lines l "
     "WHERE o.order_id = 1016 AND l.order_id = 1010"),
    ("int_bit", ["X12"], "ISNULL(int, bit) is 1 / 0",
     "SELECT o.order_id, ISNULL(p.qty_on_hand, o.is_priority) AS x " + P_NULL % "orders o" + " ORDER BY 1"),
    ("int_text", ["X12", "X11", "S06"], "ISNULL(int, text) converts the text as CAST(text AS int) (spaces ignored)",
     "SELECT o.order_id, ISNULL(p.qty_on_hand, RIGHT(o.order_no, 4)) AS a, "
     "ISNULL(p.qty_on_hand, ' ' + RIGHT(o.order_no, 3) + ' ') AS b " + P_NULL % "orders o" + " ORDER BY 1"),
    ("int_text_error", ["X12"], "ISNULL(int, 'PAID') raises (245) on SQL Server",
     "SELECT ISNULL(p.qty_on_hand, o.status) AS x " + P_NULL % "orders o" + " AND o.order_id = 1001"),
    ("decimal_decimal", ["X12"], "ISNULL(decimal(12,2), decimal(12,4)) rounds to 2 decimals (2.555 -> 2.56)",
     "SELECT l.order_id, l.line_no, ISNULL(p.unit_price, l.unit_price) AS x " + P_NULL % "order_lines l" +
     " ORDER BY 1, 2"),
    ("decimal_decimal_overflow", ["X12"], "ISNULL(decimal(5,2), 1250000.0000) raises (8115) on SQL Server",
     "SELECT ISNULL(o.discount_pct, l.unit_price) AS x FROM orders o CROSS JOIN order_lines l "
     "WHERE o.order_id = 1002"),
    ("decimal_int", ["X12"], "ISNULL(decimal(5,2), int) keeps an int that fits",
     "SELECT l.order_id, l.line_no, ISNULL(o.discount_pct, l.qty) AS x FROM orders o CROSS JOIN order_lines l "
     "WHERE o.order_id = 1002 AND l.qty < 1000 ORDER BY 1, 2"),
    ("decimal_int_overflow", ["X12"], "ISNULL(decimal(5,2), 2147483647) raises (8115) on SQL Server",
     "SELECT ISNULL(o.discount_pct, l.qty) AS x FROM orders o CROSS JOIN order_lines l WHERE o.order_id = 1002"),
    ("decimal_money", ["X12"], "ISNULL(decimal(12,2), money) rounds to 2 decimals (44.445 -> 44.45)",
     "SELECT o.order_id, ISNULL(p.unit_price, o.total_amount) AS x " + P_NULL % "orders o" + " ORDER BY 1"),
    ("decimal_float", ["X12", "X05"], "ISNULL(decimal, float) rounds the binary value of the float",
     "SELECT f.id, ISNULL(p.unit_price, f.f) AS a, ISNULL(p.weight_kg, f.f) AS b " + P_NULL % "ff f" +
     " ORDER BY 1"),
    ("decimal_float_computed", ["X12", "X05"], "ISNULL(decimal(10,3), float expression): 625 computed floats",
     "SELECT a.id, b.id, ISNULL(p.weight_kg, a.f + b.f / 7) AS x FROM products p CROSS JOIN ff a CROSS JOIN ff b "
     "WHERE p.product_id = 1 AND a.f < 1000 AND b.f < 1000 ORDER BY 1, 2"),
    ("money_decimal", ["X12"], "ISNULL(money, decimal(19,7)) rounds to 4 decimals",
     "SELECT p.product_id, ISNULL(c.credit_limit, p.unit_price * 1.00001) AS x FROM customers c CROSS JOIN products p "
     "WHERE c.customer_id = 5 ORDER BY 1"),
    ("bit_number", ["X12"], "ISNULL(bit, number) is 1 for a value <> 0",
     "SELECT l.order_id, l.line_no, ISNULL(o.is_priority, l.unit_price) AS a, ISNULL(o.is_priority, l.qty) AS b "
     "FROM orders o CROSS JOIN order_lines l WHERE o.order_id = 1003 ORDER BY 1, 2"),
    ("bit_text", ["X12", "X17"], "ISNULL(bit, text) converts 'TRUE' / ' 0 ' as CAST(text AS bit)",
     "SELECT o2.order_id, ISNULL(o.is_priority, IIF(o2.order_id % 2 = 0, 'true', ' 0 ')) AS x FROM orders o "
     "CROSS JOIN orders o2 WHERE o.order_id = 1003 ORDER BY 1"),
    ("text_text", ["X12"], "ISNULL(varchar(10), varchar(50)) cuts to 10 characters",
     "SELECT c.customer_id, ISNULL(o.status, c.city) AS x FROM orders o CROSS JOIN customers c "
     "WHERE o.order_id = 1011 ORDER BY 1"),
    ("text_int", ["X12", "X09"], "ISNULL(varchar(n), int): the int text, '*' when it is longer than n",
     "SELECT c.customer_id, ISNULL(o.status, c.customer_id) AS a, ISNULL(CAST(o.status AS varchar(1)), "
     "c.customer_id) AS b FROM orders o CROSS JOIN customers c WHERE o.order_id = 1011 ORDER BY 1"),
    ("text_decimal", ["X12", "X10"], "ISNULL(varchar(30), decimal(12,4)): the decimal text keeps the scale",
     "SELECT l.order_id, l.line_no, ISNULL(c.state, l.unit_price) AS x FROM customers c CROSS JOIN order_lines l "
     "WHERE c.customer_id = 15 ORDER BY 1, 2"),
    ("text_decimal_error", ["X12", "X10"], "ISNULL(varchar(10), 1250000.0000) raises (8115) on SQL Server",
     "SELECT ISNULL(o.status, l.unit_price) AS x FROM orders o CROSS JOIN order_lines l "
     "WHERE o.order_id = 1011 AND l.order_id = 1004"),
    ("text_float", ["X12", "X10"], "ISNULL(varchar(10), float): the float text when it fits",
     "SELECT f.id, ISNULL(o.status, f.f) AS x FROM orders o CROSS JOIN ff f WHERE o.order_id = 1011 "
     "AND f.id IN (11, 15, 17) ORDER BY 1"),
    ("text_float_error", ["X12", "X10"], "ISNULL(varchar(10), 1234567.891e0) raises (232) on SQL Server",
     "SELECT f.id, ISNULL(o.status, f.f) AS x FROM orders o CROSS JOIN ff f WHERE o.order_id = 1011 "
     "AND f.id IN (17, 18, 25) ORDER BY 1"),
    ("text_date", ["X12", "X10"], "ISNULL(varchar(10), datetime) cuts the date text",
     "SELECT o2.order_id, ISNULL(o.status, o2.order_date) AS x FROM orders o CROSS JOIN orders o2 "
     "WHERE o.order_id = 1011 ORDER BY 1"),
    ("lag_default", ["X13"], "the LAG default takes the type of x: decimal(12,2) rounds, int truncates",
     "SELECT p.product_id, LAG(p.unit_price, 1, l.unit_price) OVER (ORDER BY p.product_id) AS a, "
     "LAG(p.qty_on_hand, 1, l.unit_price) OVER (ORDER BY p.product_id) AS b FROM products p "
     "CROSS JOIN order_lines l WHERE l.order_id = 1012 AND l.line_no = 2 ORDER BY 1"),
    ("lag_default_text", ["X13"], "the LAG default into varchar(10) is cut",
     "SELECT o.order_id, LAG(o.status, 1, c.city) OVER (ORDER BY o.order_id) AS x FROM orders o "
     "CROSS JOIN customers c WHERE c.customer_id = 1 ORDER BY 1"),
]
X05_FLOAT_DECIMAL = [
    ("ff", ["X05"], "CAST(float AS decimal(p,s)) rounds the binary value (PostgreSQL CAST gave 1.01 for 1.005)",
     "SELECT id, CAST(f AS decimal(10,2)) AS x, CONVERT(decimal(12,1), f) AS y, CAST(f AS decimal(12,4)) AS z "
     "FROM ff ORDER BY id"),
    ("products", ["X05"], "625 products and quotients of floats (Oracle ROUND gave 1.34 for 4.45 * 0.3)",
     "SELECT a.id, b.id, CAST(a.f * b.f AS decimal(18,2)) AS x, CAST(a.f / (b.id + 6) AS decimal(12,3)) AS y "
     "FROM ff a CROSS JOIN ff b ORDER BY 1, 2"),
    ("sums", ["X05"], "625 sums of floats at scale 1 and 6",
     "SELECT a.id, b.id, CAST(a.f + b.f / 7 AS decimal(12,1)) AS x, CAST(a.f * b.f / 1000 AS decimal(18,6)) AS y "
     "FROM ff a CROSS JOIN ff b ORDER BY 1, 2"),
    ("overflow", ["X05"], "CAST(1234567.891e0 AS decimal(5,2)) raises (8115) on SQL Server",
     "SELECT id, CAST(f AS decimal(5,2)) AS x FROM ff ORDER BY id"),
]
WRITE_CASES = [
    ("x12_type_update_int", ["X12", "X06"], "UPDATE int = ISNULL(int, decimal) stores the truncated value (Oracle "
     "NUMBER(10) and PostgreSQL integer round 15.75 to 16 without the X12 TRUNC)",
     "UPDATE order_lines SET qty = ISNULL(NULLIF(qty, 10), unit_price + 0.25) WHERE order_id IN (1001, 1006, 1012)",
     "SELECT order_id, line_no, qty FROM order_lines WHERE order_id IN (1001, 1006, 1012) ORDER BY order_id, "
     "line_no"),
]

X10_DECIMAL_TEXT = [
    ("case_int_half", ["X10", "X09"], "CASE of an int and 0.5 is decimal(11,1): '25.0' (Oracle "
     "gave '####', PostgreSQL '25')",
     "SELECT id, CAST(CASE WHEN n > 0 THEN n ELSE 0.5 END AS varchar(20)) AS x FROM fs ORDER BY id"),
    ("coalesce_null_first", ["X10", "S12"], "COALESCE(decimal(5,2) NULL, decimal(12,3)) is decimal(12,3)",
     "SELECT id, CONCAT('v', COALESCE(CAST(NULL AS decimal(5,2)), d)) AS x FROM fs ORDER BY id"),
    ("coalesce_two", ["X10", "S12"], "COALESCE(decimal(5,2), decimal(12,3)) keeps 3 decimals: 'v2.680'",
     "SELECT id, CONCAT('v', COALESCE(CAST(d AS decimal(5,2)), d)) AS x FROM fs WHERE ABS(d) < 999 OR d IS NULL "
     "ORDER BY id"),
    ("iif_int_half", ["X10", "S12"], "IIF(n > 0, n, 0.5) in CONCAT is decimal(11,1)",
     "SELECT id, CONCAT('v', IIF(n > 0, n, 0.5)) AS x FROM fs ORDER BY id"),
    ("string_agg_case", ["X10", "S14"], "STRING_AGG of a CASE of decimal(5,2) and decimal(12,3)",
     "SELECT STRING_AGG(CASE WHEN id > 6 THEN CAST(d AS decimal(5,2)) ELSE d END, ',') WITHIN GROUP (ORDER BY id) "
     "AS x FROM fs WHERE ABS(d) < 999"),
    ("round_isnull", ["X10", "S12", "X09"], "ROUND(d, 2) keeps decimal(12,3) ('x1.230'); ISNULL(d, 0) is '0.000'",
     "SELECT id, CONCAT('x', ROUND(d, 2)) AS a, CAST(ISNULL(d, 0) AS varchar(20)) AS b FROM fs ORDER BY id"),
    ("case_literals", ["X10", "S12"], "CASE of 2.50, 12345 and 0.125 is decimal(8,3)",
     "SELECT id, CONCAT('<', CASE WHEN n > 5 THEN 2.50 WHEN n > 0 THEN 12345 ELSE 0.125 END, '>') AS x FROM fs "
     "ORDER BY id"),
    ("case_money_decimal", ["X10", "S12"], "CASE of money and decimal(5,2) is decimal(19,4)",
     "SELECT order_id, CONCAT('m', CASE WHEN order_id > 1010 THEN total_amount ELSE discount_pct END) AS x "
     "FROM orders ORDER BY 1"),
    ("case_times_two", ["X10", "X09"], "decimal arithmetic on a CASE: (11,1) * 2 is decimal(13,1)",
     "SELECT id, CAST(CASE WHEN n > 0 THEN n ELSE 0.5 END * 2 AS varchar(30)) AS x FROM fs ORDER BY id"),
    ("avg_sum", ["X10", "S12", "X04"], "AVG(decimal(12,3)) is decimal(38,6), SUM decimal(38,3)",
     "SELECT CONCAT('a', AVG(d), '|', SUM(d)) AS x FROM fs"),
]
X09_NUMBER_TEXT = [
    ("int_varchar_star", ["X09"], "CAST(int AS varchar(2) | char(2)): '*' when the text is longer (PostgreSQL cut "
     "it to '10')", "SELECT id, CAST(n AS varchar(2)) AS a, CAST(n AS char(2)) AS b FROM fs ORDER BY id"),
    ("int_nvarchar_error", ["X09"], "CAST(int AS nvarchar(2)) of 100 raises (8115) on SQL Server",
     "SELECT id, CAST(n AS nvarchar(2)) AS a FROM fs ORDER BY id"),
    ("int_nvarchar_fit", ["X09"], "CAST(int AS nvarchar(3)) when every value fits",
     "SELECT id, CAST(n AS nvarchar(3)) AS a FROM fs ORDER BY id"),
    ("convert_int_star", ["X09"], "CONVERT(varchar(1), int): '*' for -7, 10 and 100",
     "SELECT id, CONVERT(varchar(1), n) AS a FROM fs ORDER BY id"),
    ("bigint_star", ["X09"], "CAST(bigint AS varchar(7)): '*' for 9007199254740993",
     "SELECT order_id, line_no, CAST(big_qty AS varchar(7)) AS a FROM order_lines ORDER BY 1, 2"),
    ("decimal_error", ["X09", "X10"], "CAST(decimal(12,3) AS varchar(5)) of -2.675 raises (8115) on SQL Server",
     "SELECT id, CAST(d AS varchar(5)) AS a FROM fs ORDER BY id"),
    ("decimal_fit", ["X09", "X10"], "CAST(decimal(12,3) AS varchar(6)) when every value fits",
     "SELECT id, CAST(d AS varchar(6)) AS a FROM fs WHERE id <> 6 ORDER BY id"),
    ("float_fit", ["X09", "X10"], "CAST(float AS varchar(6)) when every value fits",
     "SELECT id, CAST(f AS varchar(6)) AS a FROM ff WHERE id IN (11, 15, 19) ORDER BY id"),
    ("float_error", ["X09", "X10"], "CAST(float AS varchar(6)) of 123.456 raises (232) on SQL Server",
     "SELECT id, CAST(f AS varchar(6)) AS a FROM ff ORDER BY id"),
    ("money_fit", ["X09", "X10"], "CAST(money AS varchar(10)): 2 decimals, 1250000.00 fits",
     "SELECT order_id, CAST(total_amount AS varchar(10)) AS a FROM orders WHERE order_id <> 1015 ORDER BY 1"),
    ("money_error", ["X09", "X10"], "CAST(money AS varchar(10)) of 100000000.00 raises (234) on SQL Server",
     "SELECT order_id, CAST(total_amount AS varchar(10)) AS a FROM orders ORDER BY 1"),
]

# X08: the texts of TRY_CAST(text AS number): blank, signs, spaces after the sign, points, exponent, currency,
# separators, tab / LF / CR, hex, leading zeros, overflow, rounding at the scale, garbage
TRY_TEXTS = ["''", "' '", "'   '", "'-'", "'+'", "' - '", "'1'", "' 1 '", "'- 1'", "'+1'", "'1.'", "'.5'", "'.'",
             "'1.5'", "'1e5'", "'1E5'", "'$1'", "'1,000'", "CHAR(9) + '1'", "'1' + CHAR(9)", "CHAR(10) + '1'",
             "'1' + CHAR(13)", "'0x1'", "'00012'", "'-0'", "'2147483648'", "'1.005'", "'-1.005'", "'999.995'",
             "'  +  1.5 '", "'1 2'", "'+-1'", "'1.2.3'", "'-.5'", "'5.'", "'0.0000001'",
             "'123456789012345678901234567890'", "'1d2'", "'1-'", "' .5'", "'+ .5'", "'- 1.5'"]


def try_cast_case(target_type, texts):
    rows = " UNION ALL ".join("SELECT %d, CAST(%s AS varchar(40)) FROM orders WHERE order_id = 1001" % (i + 1, t)
                              for i, t in enumerate(texts))
    return "WITH t(k, v) AS (%s) SELECT k, TRY_CAST(v AS %s) AS x FROM t ORDER BY k" % (rows, target_type)


NOT_BLANK = [t for t in TRY_TEXTS if t != "''"]  # '' is NULL on Oracle (CAST('' AS VARCHAR2)): W01's difference
X08_TRY_CAST = [
    ("decimal_5_2", ["X08"], "TRY_CAST(text AS decimal(5,2)) of 42 texts ('' and blank are "
     "NULL, not 0; tab is NULL; '- 1' is -1)", try_cast_case("decimal(5,2)", TRY_TEXTS)),
    ("decimal_12_4", ["X08"], "TRY_CAST(text AS decimal(12,4)) of the same texts",
     try_cast_case("decimal(12,4)", TRY_TEXTS)),
    ("int", ["X08"], "TRY_CAST(text AS int): blank and a lone sign are 0 (the int control of the decimal fix)",
     try_cast_case("int", NOT_BLANK)),
    ("tinyint", ["X08"], "TRY_CAST(text AS tinyint): -1 and 2147483648 are NULL", try_cast_case("tinyint", NOT_BLANK)),
    ("bigint", ["X08"], "TRY_CAST(text AS bigint)", try_cast_case("bigint", NOT_BLANK)),
    ("literals", ["X08"], "literal folds: TRY_CAST('' | '   ' AS decimal) is NULL, ' - 1.5 ' is -1.5, '1.' is 1",
     "SELECT TRY_CAST('' AS decimal(10,2)) AS a, TRY_CONVERT(decimal(10,2), '   ') AS b, "
     "TRY_CAST(' - 1.5 ' AS decimal(5,1)) AS c, TRY_CAST('1.' AS decimal(5,1)) AS d FROM fs WHERE id = 1"),
    ("columns", ["X08"], "TRY_CAST of the fs text columns (row 9 '   ' is NULL)",
     "SELECT id, TRY_CAST(s AS decimal(10,2)) AS a, TRY_CONVERT(decimal(10,2), ns) AS b FROM fs WHERE id <> 4 "
     "ORDER BY id"),
]

# X28: ISNUMERIC texts; W11 declares the currency symbols other than $ and the tab characters (by design)
ISNUMERIC_TEXTS = ["''", "' '", "'   '", "'$'", "'.'", "'+'", "'-'", "','", "'$.'", "'$,'", "'1'", "' 1 '", "'1,000'",
                   "'$1'", "'1e5'", "'1d2'", "'.5'", "'5.'", "'+-1'", "'- 1'", "'$ 1'", "'1 $'", "'1.2.3'", "',,,'",
                   "'+$1'", "'$+1'", "'1-'", "'e5'", "'1e'", "'0x1'", "'1,'", "',1'", "'1.,2'", "'$-'", "'-$'",
                   "' $ '", "'-+1'", "'$$1'", "'1$'", "'+ $ - 1.5'"]
ISNUMERIC_W11 = ["CHAR(9) + '1'", "'1' + CHAR(9)", "'£1'", "'€1'", "'¥1'"]


def isnumeric_case(texts):
    rows = " UNION ALL ".join("SELECT %d, CAST(%s AS nvarchar(40)) FROM orders WHERE order_id = 1001" % (i + 1, t)
                              for i, t in enumerate(texts))
    return "WITH t(k, v) AS (%s) SELECT k, ISNUMERIC(v) AS x FROM t ORDER BY k" % rows


BY_DESIGN_W11 = {t: {"known": "by_design", "warnings": ["W11"]} for t in TARGETS}
EXTRA_CASES = [
    ("x28_isnumeric_texts", ["X28"], "ISNUMERIC of 40 texts: '' and blank are 0 (the money form matched them), "
     "'+-1' is 0, '1.,2' is 1", isnumeric_case(ISNUMERIC_TEXTS)),
    ("x28_isnumeric_w11", ["X28"], "ISNUMERIC of tab and currency texts: W11 declares them (by design)",
     isnumeric_case(ISNUMERIC_W11), BY_DESIGN_W11),
    ("s14_for_xml_bare_column", ["S14"], "a bare column in the FOR XML idiom is a named column (<s>..</s>): R31",
     "SELECT STUFF((SELECT s FROM fs WHERE id < 4 ORDER BY id FOR XML PATH('')), 1, 0, '') AS x FROM fs "
     "WHERE id = 1", {t: {"refuse": "R31"} for t in TARGETS}),
    ("s14_for_xml_bare_column_value", ["S14"], "the .value('.') form of a bare column reads the text without tags",
     "SELECT STUFF((SELECT s FROM fs WHERE id < 4 ORDER BY id FOR XML PATH(''), TYPE).value('.', 'varchar(max)'), "
     "1, 0, '') AS x FROM fs WHERE id = 1"),
    ("s22_split_null", ["S22"], "STRING_SPLIT(NULL, ',') has no rows (Oracle CONNECT BY gave one NULL row)",
     "SELECT x.value FROM STRING_SPLIT(NULL, ',') x"),
    ("s16_format_no_zero", ["S16"], "a custom pattern without a 0 placeholder gives '' for a value that rounds to 0",
     "SELECT id, FORMAT(n, '#') AS a, FORMAT(n, '#.##') AS b, FORMAT(n, '#,###') AS c, FORMAT(d, '#.#') AS e "
     "FROM fs ORDER BY id", {"oracle": {"known": "empty_vs_null", "warnings": ["W01"]}}),
    ("s16_format_zero", ["S16"], "a custom pattern with a 0 placeholder: the 0 text without a sign",
     "SELECT id, FORMAT(d, '0.#') AS a, FORMAT(d - 0.505, '0.0') AS b, FORMAT(d, '#,##0.00') AS c FROM fs "
     "ORDER BY id"),
    ("s16_format_hex_negative", ["S16"], "FORMAT(int, 'X') of a negative value is the 32-bit two's complement; X4 "
     "and X10 pad, never cut", "SELECT id, FORMAT(n, 'X') AS a, FORMAT(n, 'X4') AS b, FORMAT(n, 'x') AS c, "
     "FORMAT(n, 'X10') AS d FROM fs ORDER BY id"),
    ("s16_format_hex_types", ["S16"], "FORMAT(x, 'X'): smallint 16 bits, bigint 64 bits, tinyint",
     "SELECT id, FORMAT(CAST(n AS smallint), 'X') AS a, FORMAT(CAST(n AS bigint), 'X') AS b, "
     "FORMAT(CAST(ABS(n) AS tinyint), 'X') AS c FROM fs ORDER BY id"),
    ("s16_format_d_x_decimal", ["S16"], "FORMAT(decimal | float | money, 'D3' | 'X') is NULL on SQL Server",
     "SELECT id, FORMAT(d, 'D3') AS a, FORMAT(f, 'X') AS b, FORMAT(d, 'X') AS c, FORMAT(CAST(d AS money), 'D') "
     "AS e FROM fs ORDER BY id"),
    ("s21_translate_unequal_literal", ["S21"], "TRANSLATE with literal arguments of different lengths: SQL Server "
     "raises 9828, the translator refuses (R25)",
     "SELECT TRANSLATE(s, 'ab', 'x') AS t FROM fs", {t: {"refuse": "R25"} for t in TARGETS}),
    ("s21_translate_unequal_column", ["S21"], "TRANSLATE with a computed argument of another length raises 9828",
     "SELECT id, TRANSLATE(s, LEFT('abc', n), 'xyz') AS t FROM fs WHERE n BETWEEN 0 AND 3 AND id <> 4 ORDER BY id"),
    ("s21_translate_equal_column", ["S21"], "TRANSLATE with a computed argument of the same length",
     "SELECT id, TRANSLATE(s, LEFT('abc', 2), 'xy') AS t FROM fs WHERE id <> 4 ORDER BY id"),
    ("x03_sum_int_overflow", ["X03"], "SUM(int) over 2^31 raises 8115 on SQL Server (the targets gave the sum)",
     "SELECT SUM(qty) AS s FROM order_lines"),
    ("x03_avg_int_overflow", ["X03"], "AVG(int) adds in int: 8115 when the sum overflows",
     "SELECT AVG(qty) AS a FROM order_lines"),
    ("x03_sum_int_window_overflow", ["X03"], "SUM(int) OVER () over 2^31 raises 8115",
     "SELECT SUM(qty) OVER () AS s FROM order_lines"),
    ("x03_sum_avg_int_fit", ["X03"], "SUM and AVG of int (also OVER) inside the int range",
     "SELECT order_id, line_no, SUM(qty) OVER (PARTITION BY order_id) AS s, AVG(qty) OVER (PARTITION BY order_id) "
     "AS a FROM order_lines WHERE order_id <> 1010 ORDER BY order_id, line_no"),
    ("x11_char_padding", ["X11", "X09"], "PostgreSQL || dropped the trailing spaces of char(n) / nchar(n)",
     "SELECT id, CAST(n AS char(5)) + '|' AS a, CAST(s AS char(5)) + '|' AS b, '[' + CAST(ns AS nchar(4)) + ']' AS c "
     "FROM fs WHERE id <> 4 ORDER BY id"),
    ("x03_sum_smallint_group", ["X03"], "SUM of a smallint per group (int result)",
     "SELECT order_id, SUM(CAST(line_no AS smallint)) AS s, SUM(DISTINCT qty) AS d FROM order_lines "
     "WHERE order_id <> 1010 GROUP BY order_id ORDER BY order_id"),
]

# -- ---------------------------------------------------------------------------------------

# a column of a derived table, a CTE or VALUES has the T-SQL type of its source expression (SQLGlot types AVG and
# ROUND as float there, and the X rules trusted that type: the float templates of X05 and X10, no X01 division)
DERIVED = [
    ("avg_cast_decimal", ["X04", "X05"], "CAST(x.a AS decimal(10,2)) of a derived AVG(decimal) "
     "column rounds the decimal(38,6) value (the float template gave 2.67 for 2.675)",
     "SELECT x.id, CAST(x.a AS decimal(10,2)) AS v FROM (SELECT id, AVG(d) AS a FROM fs GROUP BY id) x ORDER BY x.id"),
    ("cte_round_cast_decimal", ["X05"], "a CTE column over ROUND(decimal, 3) is decimal(12,3), not float",
     "WITH x AS (SELECT id, ROUND(d, 3) AS q FROM fs) SELECT id, CAST(q AS decimal(10,2)) AS v FROM x ORDER BY id"),
    ("round_sum_text", ["X10", "S12", "X09"], "CONCAT / CAST AS varchar of a derived "
     "ROUND(SUM(d), 2) column is the decimal(38,3) text ('x1234567.890', not the float text 'x1.23457e+006')",
     "SELECT v.id, CONCAT('x', v.q) AS a, CAST(v.q AS varchar(20)) AS b FROM (SELECT id, ROUND(SUM(d), 2) AS q "
     "FROM fs GROUP BY id) v ORDER BY v.id"),
    ("money_int_round_text", ["X10", "S12"], "derived ROUND(money, 2) is money (2 decimals in text), ROUND(int, -1) "
     "is int", "SELECT v.order_id, CONCAT('m', v.r, '|', v.k) AS x FROM (SELECT order_id, ROUND(total_amount, 2) "
     "AS r, ROUND(customer_id, -1) AS k FROM orders) v ORDER BY v.order_id"),
    ("avg_int_division", ["X01", "X03"], "a derived AVG(int) column is int: v.a / 2 is an integer division",
     "SELECT v.order_id, v.a / 2 AS h, v.a * 1.5 AS m FROM (SELECT order_id, AVG(qty) AS a FROM order_lines "
     "WHERE order_id <> 1010 GROUP BY order_id) v ORDER BY v.order_id"),
    ("union_text", ["X10", "S12"], "a derived UNION column has the union type of its branches: decimal(12,3) and int "
     "is decimal(13,3) ('7.000')",
     "SELECT v.k, CONCAT('u', v.x) AS x FROM (SELECT id AS k, d AS x FROM fs UNION ALL SELECT id + 100, n FROM fs) v "
     "ORDER BY v.k"),
    ("nested_alias_list", ["X10", "S12"], "a column of a derived table of a derived table with a column list",
     "SELECT b.id, CONCAT('n', b.q) AS x FROM (SELECT a.id, a.q FROM (SELECT id, ROUND(d, 1) FROM fs) a(id, q)) b "
     "ORDER BY b.id"),  # Oracle: Q09 of P4 (the composed batch has it)
    ("unqualified_join", ["X10", "S12"], "an unqualified column of a derived table next to a base table",
     "SELECT fs.id, CONCAT('j', q) AS x FROM fs JOIN (SELECT id AS k, ROUND(d * 2, 2) AS q FROM fs) v ON v.k = fs.id "
     "ORDER BY fs.id"),
    ("star", ["X10", "S12"], "a column that a derived SELECT * passes on from an inner AVG",
     "SELECT b.id, CONCAT('s', b.q) AS x FROM (SELECT * FROM (SELECT id, AVG(d) AS q FROM fs GROUP BY id) a) b "
     "ORDER BY b.id"),
    ("values", ["X10", "S12"], "a VALUES column has the union type of its rows: 2.5 and 10 are decimal(3,1)",
     "SELECT v.k, CONCAT('v', v.x) AS x FROM (VALUES (1, 2.5), (2, 10), (3, NULL)) v(k, x) ORDER BY v.k"),
    # Oracle: Q08 of P4 (the composed batch has it)
    ("cte_column_list_text", ["X10", "X09", "X04"], "a CTE column list over AVG(decimal): decimal(38,6) text",
     "WITH c(id, q) AS (SELECT id, AVG(d) FROM fs GROUP BY id) SELECT id, CAST(q AS varchar(20)) AS x FROM c "
     "ORDER BY id"),
    ("float_control", ["X05"], "a derived float column keeps the float rule: CAST(1.005e0 AS decimal(10,2)) is 1.00",
     "SELECT v.id, CAST(v.g AS decimal(10,2)) AS x FROM (SELECT id, f * 1 AS g FROM ff) v ORDER BY v.id"),
    ("power_text", ["X20", "X10", "S12"], "POWER(decimal(12,3), 2) is decimal(38,3) (PostgreSQL "
     "raised numeric field overflow for decimal(12,3))",
     "SELECT id, CONCAT('p', POWER(d, 2)) AS x FROM fs ORDER BY id"),
]

# A char(n) value keeps its trailing blanks on SQL Server; a string function returns varchar(n) (measured on
# SQL Server 2022: RTRIM, LTRIM, TRIM, SUBSTRING, LEFT, RIGHT, REVERSE, UPPER, LOWER, REPLACE, STUFF, REPLICATE,
# TRANSLATE and CONCAT are varchar; ISNULL keeps char(n)); PostgreSQL drops the blanks when bpchar becomes text
CHAR_SRC = "(SELECT id, CAST(s AS char(6)) AS c FROM fs WHERE id <> 4) x"
CHAR = [
    ("rtrim_convert", ["X11", "X09"], "RTRIM(CONVERT(char(10), n)) + '|' is '123|' (PostgreSQL "
     "padded the RTRIM result again)", "SELECT id, RTRIM(CONVERT(char(10), n)) + '|' AS a FROM fs ORDER BY id"),
    ("trim_functions", ["X11"], "RTRIM, LTRIM, TRIM, SUBSTRING and REVERSE of char(6) are varchar: no padding of "
     "the result; LTRIM and SUBSTRING read the blanks of the char value",
     "SELECT id, RTRIM(c) + '|' AS a, LTRIM(c) + '|' AS b, TRIM(c) + '|' AS t, SUBSTRING(c, 1, 3) + '|' AS u, "
     "REVERSE(c) + '|' AS r FROM " + CHAR_SRC + " ORDER BY id"),
    ("case_functions", ["X11", "X09"], "UPPER, LEFT, RIGHT, REPLACE, STUFF and CAST AS varchar read the blanks of "
     "char(6)", "SELECT id, UPPER(c) + '|' AS a, LEFT(c, 5) + '|' AS b, RIGHT(c, 2) + '|' AS r, "
     "REPLACE(c, 'b', 'x') + '|' AS e, STUFF(c, 1, 1, 'z') + '|' AS f, CAST(c AS varchar(10)) + '|' AS g FROM "
     + CHAR_SRC + " ORDER BY id"),
    ("concat", ["S12", "S13"], "CONCAT and CONCAT_WS keep the blanks of char(6)",
     "SELECT id, CONCAT(c, '|') AS a, CONCAT_WS(',', c, 'z') AS b FROM " + CHAR_SRC + " ORDER BY id"),
    ("string_agg", ["S14"], "STRING_AGG keeps the blanks of char(4)",
     "SELECT STRING_AGG(CAST(s AS char(4)), ',') WITHIN GROUP (ORDER BY id) AS x FROM fs WHERE id IN (1, 2, 3, 9)"),
    ("charindex", ["S03"], "CHARINDEX(' ', char(6)) finds the first blank of the padding",
     "SELECT id, CHARINDEX(' ', c) AS a, CHARINDEX('c ', c) AS b FROM " + CHAR_SRC + " ORDER BY id"),
    ("isnull_plus", ["X12", "X11"], "ISNULL(char(6), 'none') is char(6): 'none  |'",
     "SELECT id, ISNULL(CAST(s AS char(6)), 'none') + '|' AS a FROM fs WHERE id <> 4 ORDER BY id"),
    ("column_functions", ["X11"], "the same functions over the char(6) column of a derived table, inside CONCAT",
     "SELECT id, CONCAT('[', LTRIM(c), ']', SUBSTRING(c, 2, 5), '|', LOWER(c)) AS a FROM " + CHAR_SRC +
     " ORDER BY id"),
]

# X11 inside X11 (a string + inside a function that is an operand of another string +): the NULL test of the inner
# chain is its own SQL Server condition, never a test of a predicate of the user
X11_NESTED = [
    ("iif_right", ["X11", "X09"], "'Code: ' + RIGHT('000' + CAST(IIF(n > 0, n, 0) AS "
     "varchar(3)), 3) (Oracle: N > 0 IS NULL, a syntax error)",
     "SELECT id, 'Code: ' + RIGHT('000' + CAST(IIF(n > 0, n, 0) AS varchar(3)), 3) AS x FROM fs ORDER BY id"),
    ("case_ltrim", ["X11"], "'x' + LTRIM(s + CASE WHEN n > 0 THEN 'a' END)",
     "SELECT id, 'x' + LTRIM(s + CASE WHEN n > 0 THEN 'a' END) AS x FROM fs WHERE id <> 4 ORDER BY id"),
    ("coalesce_upper", ["X11"], "an ISNULL of a chain inside UPPER inside a chain",
     "SELECT id, '[' + UPPER(ISNULL(s + '-', '') + ns) + ']' AS x FROM fs WHERE id <> 4 ORDER BY id"),
    ("replicate_left", ["X11", "S09"], "REPLICATE with a computed count and an IIF inside LEFT inside a chain",
     "SELECT id, 'p' + LEFT(REPLICATE('0', 3 - LEN(s)) + s + IIF(n > 5, '+', ''), 6) AS x FROM fs WHERE id <> 4 "
     "ORDER BY id"),
    ("iif_null_substring", ["X11"], "an IIF with a NULL branch inside SUBSTRING inside a chain",
     "SELECT id, 'a' + SUBSTRING(s + IIF(n > 0, ns, NULL), 1, 4) + 'b' AS x FROM fs WHERE id <> 4 ORDER BY id"),
    ("case_predicate_reverse", ["X11", "S10"], "a CASE whose WHEN tests the column (s IS NULL) inside REVERSE",
     "SELECT id, 'k' + REVERSE('z' + CASE WHEN s IS NULL THEN 'none' WHEN n < 0 THEN s END) AS x FROM fs "
     "WHERE id <> 4 ORDER BY id"),
    ("three_levels", ["X11"], "three chains inside each other",
     "SELECT id, '<' + UPPER('(' + LOWER(s + IIF(n > 0, '+', '-')) + ')') + '>' AS x FROM fs WHERE id <> 4 "
     "ORDER BY id"),
]

# an aggregate inside PIVOT is left to Q18 (P4): X03 puts no guard inside the PIVOT clause (Oracle PIVOT needs a
# bare aggregate, ORA-56902); Q18 applies X03 / X04 to each cell of its CASE form.
PIVOT_SRC = "(SELECT order_id, line_no, qty FROM order_lines WHERE order_id %s) s "
PIVOT = [
    ("sum_int", ["X03", "Q18"], "SUM(int) inside PIVOT is a bare aggregate",
     "SELECT order_id, [1], [2], [3], [4] FROM " + PIVOT_SRC % "<> 1010" + "PIVOT (SUM(qty) FOR line_no IN ([1], [2], "
     "[3], [4])) pv ORDER BY order_id"),
    ("avg_int", ["X03", "Q18"], "AVG(int) inside PIVOT truncates (Q18 must apply avg_scale per cell)",
     "SELECT order_id, [1], [2] FROM " + PIVOT_SRC % "<> 1010" + "PIVOT (AVG(qty) FOR line_no IN ([1], [2])) pv "
     "ORDER BY order_id"),
    ("avg_int_cells", ["X03", "Q18"], "AVG(int) of several rows in one PIVOT cell is an int (truncated)",
     "SELECT [1004], [1007], [1012], [1013] FROM (SELECT order_id, qty FROM order_lines) s PIVOT (AVG(qty) FOR "
     "order_id IN ([1004], [1007], [1012], [1013])) pv"),
    ("sum_int_overflow", ["X03", "Q18"], "SUM(int) inside PIVOT over 2^31 raises 8115 on SQL Server",
     "SELECT [1010] FROM (SELECT order_id, qty FROM order_lines WHERE order_id = 1010) s PIVOT (SUM(qty) FOR "
     "order_id IN ([1010])) pv"),
]

# the earlier report inputs that left open (loud refusals and a 19c-only difference)
OPEN_ITEMS = [
    ("for_xml_distinct", ["S14"], "DISTINCT in the FOR XML idiom stays R31 (not translated)",
     "SELECT STUFF((SELECT DISTINCT ',' + s FROM fs WHERE id < 4 FOR XML PATH('')), 1, 1, '') AS x FROM fs "
     "WHERE id = 1", {t: {"refuse": "R31"} for t in TARGETS}),
    ("for_xml_text_alias", ["S14"], "the [text()] alias in the FOR XML idiom stays R31",
     "SELECT STUFF((SELECT ',' + s AS [text()] FROM fs WHERE id < 4 ORDER BY id FOR XML PATH('')), 1, 1, '') AS x "
     "FROM fs WHERE id = 1", {t: {"refuse": "R31"} for t in TARGETS}),
    ("national_replicate", ["S09", "S07"], "output 6: REPLICATE and REPLACE of N'..' text (XE is AL32UTF8: equal "
     "rows here; WE8MSWIN1252 on 19c is the open owner item)",
     "SELECT id, REPLICATE(N'陈', 3) AS a, REPLACE(ns, N'a', N'陈') AS b FROM fs WHERE id <> 4 ORDER BY id"),
]

CLASSES_B = {"derived": DERIVED, "char": CHAR, "x11_nested": X11_NESTED, "pivot": PIVOT, "open": OPEN_ITEMS}

# -- refused forms (group expr) ------------------------------------------------------
REFUSED = {t: {"refuse": "R25"} for t in TARGETS}

# SQL Server converts a blank text ('' or blanks) to 0 for an int, float or money value and raises Msg 8114 for a
# decimal, Msg 402 for bit (measured on SQL Server 2022); Oracle TO_NUMBER('') is NULL (a wrong write), PostgreSQL
# raises for ''.
BLANK = [
    ("int_plus", ["X11"], "an int + a blank text is the int (Oracle TO_NUMBER('') gave NULL)",
     "SELECT order_id, line_no, qty + '' AS a, '' + qty AS b, qty + '   ' AS c, '' + '' + qty AS d, "
     "qty + CAST('' AS varchar(5)) AS e, qty + N'' AS f FROM order_lines WHERE order_id < 1004 "
     "ORDER BY order_id, line_no"),
    ("float_plus", ["X11"], "a float + a blank text is the float", "SELECT product_id, rating + '' AS a, '  ' + rating "
     "AS b FROM products ORDER BY product_id"),
    ("money_plus", ["X11"], "a money + a blank text is the money", "SELECT order_id, total_amount + '' AS a, "
     "'' + total_amount AS b FROM orders ORDER BY order_id"),
    ("variable", ["X11", "V01"], "qty + @adj with @adj = ''",
     "DECLARE @adj varchar(10) = ''; SELECT line_no, qty + @adj AS q FROM order_lines WHERE order_id = 1006 "
     "ORDER BY line_no"),
    ("compound", ["X11", "V01"], "the fuzzer case fz889431998_00935: SET @v += '' keeps 7 (Oracle gave 0 rows)",
     "DECLARE @v int = 7; SET @v += ''; SELECT order_id FROM orders WHERE order_id - 1000 >= @v / 2 + 1 "
     "ORDER BY order_id"),
    ("compound_value", ["X11", "V01"], "SET @v += '' is 7 (an int)", "DECLARE @v int = 7; SET @v += ''; SELECT @v AS v"),
    ("sum", ["X11", "X03"], "SUM(qty + '') adds the int values", "SELECT order_id, SUM(qty + '') AS s FROM order_lines "
     "WHERE order_id < 1005 GROUP BY order_id ORDER BY order_id"),
    ("case_iif", ["X14"], "an IIF or CASE '' result next to an int or float result is 0 when it is taken "
     "(Oracle '' is NULL, PostgreSQL raised)", "SELECT ol.order_id, ol.line_no, IIF(ol.qty > 5, ol.qty, '') AS a, "
     "CASE WHEN ol.qty > 5 THEN ol.qty ELSE '' END AS b, CASE WHEN ol.qty > 5 THEN p.rating ELSE '  ' END AS c "
     "FROM order_lines ol JOIN products p ON p.product_id = ol.product_id WHERE ol.order_id < 1004 "
     "ORDER BY ol.order_id, ol.line_no"),
    ("mul_sub", ["X14"], "- and * of an int and a blank text (the control)",
     "SELECT order_id, line_no, qty - '' AS a, qty * '  ' AS b FROM order_lines WHERE order_id < 1004 "
     "ORDER BY order_id, line_no"),
    ("decimal_refused", ["X11"], "decimal + '' raises Msg 8114 on SQL Server (Oracle gave NULL): R25",
     "SELECT product_id, unit_price + '' AS a FROM products ORDER BY product_id", REFUSED),
    ("decimal_sub_refused", ["X14"], "decimal - '' raises Msg 8114 on SQL Server (Oracle gave NULL): R25",
     "SELECT product_id, unit_price - '' AS a FROM products ORDER BY product_id", REFUSED),
    ("decimal_case_refused", ["X14"], "a '' result next to a decimal result raises Msg 8114 when it is taken: R25",
     "SELECT product_id, CASE WHEN unit_price > 5 THEN unit_price ELSE '' END AS a FROM products "
     "ORDER BY product_id", REFUSED),
    ("bit_refused", ["X11"], "bit + a text raises Msg 402 on SQL Server (Oracle gave NULL): R25",
     "SELECT order_id, is_priority + '' AS a FROM orders ORDER BY order_id", REFUSED),
    ("subquery_parens", ["X11"], "text + ((SELECT ..)) concatenates (Oracle added the digit texts "
     "'1' and '1001' as numbers: '1002')", "DECLARE @v varchar(12) = '1'; SET @v += (SELECT CAST(order_id AS "
     "varchar(10)) FROM orders WHERE order_id = 1001); SELECT @v AS v"),
]

# SQL Server converts a decimal or float count of LEFT, RIGHT, SUBSTRING, REPLICATE and SPACE to int by
# truncation (LEFT(s, 2.7) is 2 characters, -0.5 is 0) and a money count by rounding; PostgreSQL CAST rounded every
# one, Oracle RIGHT computed with the fraction, the length guard raised for -0.5, and LN(0D) is -Infinity on Oracle.
COUNT = [
    ("literal", ["S05", "S06", "S09"], "LEFT, RIGHT, SUBSTRING, REPLICATE and SPACE of 2.7 / 2.5 "
     "/ 1.9", "SELECT product_id, LEFT(sku, 2.7) AS a, RIGHT(sku, 2.7) AS b, SUBSTRING(sku, 1.9, 3) AS c, "
     "REPLICATE('ab', 2.5) AS d, '[' + SPACE(2.7) + ']' AS e, SUBSTRING(sku, 2, 2.9) AS f FROM products "
     "ORDER BY product_id"),
    ("start_fraction", ["S05"], "a SUBSTRING start below 1 with a fraction (-0.5 and 0.9 are 0, -1.5 is -1)",
     "SELECT product_id, SUBSTRING(sku, -0.5, 3) AS a, SUBSTRING(sku, 0.9, 3) AS b, SUBSTRING(sku, -1.5, 4) AS c "
     "FROM products ORDER BY product_id"),
    ("negative_fraction", ["S06", "S09"], "a count between -1 and 0 is 0 (the guard "
     "raised LN(0))", "SELECT id, '[' + LEFT(s, d) + ']' AS a, '[' + REPLICATE('x', d) + ']' AS b FROM fs "
     "WHERE id IN (1, 3, 7, 10) ORDER BY id"),
    ("columns", ["S05", "S06", "S09"], "decimal and float columns as counts",
     "SELECT id, '[' + LEFT(s, d) + ']' AS a, '[' + LEFT(s, f) + ']' AS b, '[' + RIGHT(s, f) + ']' AS c, "
     "'[' + REPLICATE('x', f) + ']' AS e, '[' + SUBSTRING(s, d, d) + ']' AS g FROM fs WHERE id IN (1, 3, 8, 9, 11, "
     "12) ORDER BY id"),
    ("variables", ["S06", "V01"], "a decimal(5,2) and a float variable as the count",
     "DECLARE @n decimal(5,2) = 2.7; DECLARE @f float = 2.7; SELECT product_id, LEFT(sku, @n) AS a, "
     "LEFT(sku, @f) AS b FROM products ORDER BY product_id"),
    ("substring_float_refused", ["S05", "V01"], "a float length of SUBSTRING raises Msg 8116 on SQL "
     "Server (the targets gave a text): R25", "DECLARE @f float = 2.7; SELECT product_id, SUBSTRING(sku, 1, @f) AS b "
     "FROM products ORDER BY product_id", REFUSED),
    ("substring_money_refused", ["S05"], "a money start of SUBSTRING raises Msg 8116: R25",
     "SELECT product_id, SUBSTRING(sku, CAST(2.5 AS money), 2) AS a FROM products ORDER BY product_id", REFUSED),
    ("money", ["S06", "S09"], "a money count rounds on SQL Server ($2.5 is 3, $2.4 is 2; Oracle SUBSTR truncated)",
     "SELECT product_id, LEFT(sku, CAST(2.5 AS money)) AS a, LEFT(sku, CAST(2.4 AS money)) AS b, "
     "RIGHT(sku, CAST(2.5 AS money)) AS c, REPLICATE('x', CAST(2.5 AS money)) AS d FROM products "
     "ORDER BY product_id"),
    ("float_negative_error", ["S06"], "a negative float count raises Msg 537 (Oracle LN(0D) was -Infinity)",
     "SELECT id, LEFT(s, f) AS a FROM fs WHERE id = 2"),
]

# decimal / numeric without a precision is decimal(18,0) (rounds half away from zero); the targets kept the
# fraction, and a CONVERT gave the Oracle TRY_CAST.
DECIMAL_DEFAULT = [
    ("columns", ["X05"], "CAST / CONVERT to decimal or numeric without a precision (12.50 is 13)",
     "SELECT product_id, CAST(unit_price AS decimal) AS a, CAST(unit_price AS numeric) AS b, CONVERT(numeric, "
     "unit_price) AS c, CONVERT(decimal, unit_price) AS d, CONVERT(decimal(10,1), unit_price) AS e FROM products "
     "ORDER BY product_id"),
    ("literals", ["X05"], "literal, text, float, money and int values; decimal(5) is (5,0)",
     "SELECT CAST(2.5 AS numeric) AS a, CAST(-2.5 AS dec) AS b, CAST('2.5' AS decimal) AS c, CAST(2.5E0 AS decimal) "
     "AS d, CAST(CAST(2.5 AS money) AS decimal) AS e, CAST(7 AS decimal) AS f, CAST(0.5 AS decimal(5)) AS g, "
     "CAST(999999999999999999.4 AS decimal) AS h"),
    ("fs_columns", ["X05"], "decimal, float and int columns", "SELECT id, CAST(d AS decimal) AS a, CAST(f AS decimal) "
     "AS b, CAST(n AS numeric) AS c, CAST(d * 2 AS numeric) AS e FROM fs ORDER BY id"),
    ("text", ["X05", "X09"], "'x' + CAST(CAST(unit_price AS decimal) AS varchar(20))",
     "SELECT product_id, 'x' + CAST(CAST(unit_price AS decimal) AS varchar(20)) AS a FROM products "
     "WHERE unit_price IS NOT NULL ORDER BY product_id"),
    ("overflow", ["X05"], "decimal(18,0) of 1e18 raises Msg 8115", "SELECT CAST(1e18 AS decimal) AS a"),
    ("try_cast", ["X05"], "TRY_CAST(number AS decimal) is (18,0) too",
     "SELECT product_id, TRY_CAST(unit_price AS decimal) AS a FROM products ORDER BY product_id",
     {"oracle": {"skip": "F2 of the expression audit: SQLGlot writes the Oracle TRY_CAST for a number (ORA-00904, "
                         "loud)"}}),
]


def text_rows(texts):
    """A CTE t(k, v) of varchar(40) texts, one row each (the TRY_CAST form)."""
    return "WITH t(k, v) AS (%s) " % " UNION ALL ".join(
        "SELECT %d, CAST(%s AS varchar(40)) FROM orders WHERE order_id = 1001" % (i + 1, t) for i, t in enumerate(texts))


NUMBER_TEXTS = ["'1.23456789'", "'123456789'", "' -0.5 '", "'1e-3'", "'2.675'", "'1.23455'", "'-1.23455'", "'0.1'"]
MONEY_TEXTS = [t for t in NUMBER_TEXTS if "e" not in t]  # '1e-3' is not a money text (Msg 235)

# CAST / CONVERT(text AS float | real | money) kept SQLGlot's types: PostgreSQL REAL (4 bytes) and MONEY (locale
# text), Oracle FLOAT (a decimal NUMBER) and MONEY (ORA-00902); real (float(24)) is 4 bytes on SQL Server.
TEXT_NUMBER = [
    ("float", ["X05"], "CAST / CONVERT(text AS float) is 8 bytes (PostgreSQL REAL gave "
     "1.2345679)", text_rows(NUMBER_TEXTS) + "SELECT k, CAST(v AS float) AS a, CONVERT(float, v) AS b, CAST(v AS "
     "float(53)) AS c FROM t ORDER BY k"),
    ("money", ["X05"], "CAST / CONVERT(text AS money | smallmoney) rounds to 4 decimals (Oracle ORA-00902, "
     "PostgreSQL MONEY)", text_rows(MONEY_TEXTS) + "SELECT k, CAST(v AS money) AS a, CONVERT(money, v) AS b "
     "FROM t ORDER BY k"),
    ("real", ["X05"], "CAST(text AS real) is 4 bytes (Oracle FLOAT kept 1.23456789), read back as float",
     text_rows(NUMBER_TEXTS) + "SELECT k, CAST(CAST(v AS real) AS float) AS a, CAST(CONVERT(real, v) AS float) AS b "
     "FROM t ORDER BY k"),
    ("literals", ["X05", "V01"], "literal and variable texts; a blank text is 0",
     "DECLARE @v varchar(20) = '1.23456789'; SELECT CAST(@v AS float) AS a, CAST('123456789' AS float) AS b, "
     "CAST('1.23456' AS money) AS c, CAST(' 1.5 ' AS float) AS d, CAST('1e3' AS float) AS e, CAST('' AS float) "
     "AS f, CAST('   ' AS money) AS g, CAST(CAST('' AS real) AS float) AS h, CAST('1.23455' AS smallmoney) AS i"),
    ("number_real", ["X05"], "CAST(number AS real) is 4 bytes too (X05 wrote TO_BINARY_DOUBLE / DOUBLE PRECISION)",
     "SELECT product_id, CAST(CAST(rating AS real) AS float) AS a, CAST(CAST(unit_price AS real) AS float) AS b "
     "FROM products ORDER BY product_id"),
]

# money * money is money, rounded half away from zero to 4 decimals at each *; the targets kept every digit.
MONEY_PRODUCT = [
    ("literals", ["X02"], "$12.3456 * $12.3456 is 152.4138; half away from zero at 4 decimals",
     "SELECT $12.3456 * $12.3456 AS a, $1.0001 * $1.5555 AS b, -$1.0001 * $1.5555 AS c, $1.0001 * $1.5555 * "
     "$1.0001 AS d, $0.0001 * $0.5 AS e, $0.0003 * $0.5 AS f, -$0.0003 * $0.5 AS g"),
    ("variables", ["X02", "V01"], "money variables: @a * @a", "DECLARE @a money = 12.3456; DECLARE @b money = 1.5555; "
     "SELECT @a * @a AS a, @a * @b AS b"),
    ("columns", ["X02"], "money columns; money * int and money * decimal are the controls (order 1015: "
     "99999999.9999 squared is past the money range, Msg 8115 on SQL Server: the INT_OPERATOR_OVERFLOW class)",
     "SELECT order_id, total_amount * total_amount AS a, total_amount * CAST(1.00005 AS money) AS b, "
     "total_amount * 3 AS c, total_amount * 1.5 AS d FROM orders WHERE order_id <> 1015 ORDER BY order_id"),
    ("smallmoney", ["X02"], "smallmoney * smallmoney and smallmoney * money",
     "SELECT CAST(1.0001 AS smallmoney) * CAST(1.5555 AS smallmoney) AS a, CAST(1.0001 AS smallmoney) * $1.5555 AS b"),
    ("sum", ["X02", "X04"], "each money product rounds before SUM", "SELECT SUM(total_amount * CAST(1.00005 AS money)) "
     "AS s FROM orders"),
]

# PostgreSQL: a char(n) value that COALESCE, ISNULL, CASE or IIF returns as varchar keeps its trailing blanks.
CHAR_BRANCH_SRC = "(SELECT id, CAST(s AS char(6)) AS c, CAST(LEFT(s, 2) AS char(3)) AS c2, CAST(NULL AS varchar(10)) " \
                  "AS v FROM fs WHERE id NOT IN (4, 5)) x"
CHAR_BRANCH = [
    ("coalesce_plus", ["X11"], "COALESCE(CAST(sku AS char(10)), '') + '|' keeps the blanks",
     "SELECT product_id, COALESCE(CAST(sku AS char(10)), '') + '|' AS a FROM products ORDER BY product_id"),
    ("functions", ["X11", "S07", "S03"], "REPLACE and CHARINDEX of a COALESCE of char values",
     "SELECT id, REPLACE(COALESCE(c, ''), ' ', '_') AS a, CHARINDEX(' ', COALESCE(c, c2)) AS b, CHARINDEX(' ', "
     "COALESCE(c2, c)) AS e FROM " + CHAR_BRANCH_SRC + " ORDER BY id"),
    ("isnull_iif_case", ["X11", "X12"], "ISNULL(varchar, char), IIF and CASE keep the blanks of the char branch; "
     "ISNULL(char, ..) is char", "SELECT id, ISNULL(v, c) + 'x' AS a, IIF(id > 3, c, v) + '|' AS b, CASE WHEN id > 5 "
     "THEN c ELSE v END + '|' AS e, ISNULL(c, 'none') + '|' AS f, ISNULL(c2, c) + '|' AS g FROM " + CHAR_BRANCH_SRC +
     " ORDER BY id"),
    ("output", ["X11"], "a COALESCE or CASE of varchar and char is varchar with the blanks",
     "SELECT id, COALESCE(v, c) AS a, CASE WHEN id > 5 THEN c ELSE v END AS e FROM " + CHAR_BRANCH_SRC + " ORDER BY id"),
]

CLASSES_C = {"x11_blank": BLANK, "count": COUNT, "decimal_default": DECIMAL_DEFAULT, "text_number": TEXT_NUMBER,
              "money_product": MONEY_PRODUCT, "char_branch": CHAR_BRANCH}

# X1, X2, X3 and X4 writes (rolled back by the engine checks): (suffix, rules, why, T-SQL, check)
WRITE_CASES_C = [
    ("x11_blank_update_int", ["X11", "V01"], "UPDATE qty = qty + @adj with @adj = '' keeps qty "
     "(Oracle wrote NULL)", "DECLARE @adj varchar(10) = ''; UPDATE order_lines SET qty = qty + @adj WHERE "
     "order_id = 1006", "SELECT line_no, qty FROM order_lines WHERE order_id = 1006 ORDER BY line_no"),
    ("x11_blank_update_money", ["X11"], "UPDATE total_amount = total_amount + '' keeps the money",
     "UPDATE orders SET total_amount = total_amount + '' WHERE order_id IN (1001, 1005)",
     "SELECT order_id, total_amount FROM orders WHERE order_id IN (1001, 1005) ORDER BY order_id"),
    ("count_update_left", ["S06"], "UPDATE sku = LEFT(sku, 2.7) keeps 2 characters",
     "UPDATE products SET sku = LEFT(sku, 2.7) WHERE product_id IN (5, 7)",
     "SELECT product_id, sku FROM products WHERE product_id IN (5, 7) ORDER BY product_id"),
    ("decimal_default_update", ["X05"], "UPDATE weight_kg = CAST(unit_price AS decimal) stores the rounded value",
     "UPDATE products SET weight_kg = CAST(unit_price AS decimal) WHERE product_id IN (5, 7, 8)",
     "SELECT product_id, weight_kg FROM products WHERE product_id IN (5, 7, 8) ORDER BY product_id"),
    ("into_text_update_decimal", ["X09"], "decimal(5,2) into varchar(10) is '0.50' (Oracle "
     "stored '.5')", "UPDATE orders SET status = discount_pct WHERE order_id IN (1001, 1003, 1007)",
     "SELECT order_id, status FROM orders WHERE order_id IN (1001, 1003, 1007) ORDER BY order_id"),
    ("into_text_update_money", ["X09", "X10"], "money into nvarchar(200) is the style 0 text, 2 decimals",
     "UPDATE customers SET note = credit_limit WHERE customer_id IN (1, 3, 7, 12)",
     "SELECT customer_id, note FROM customers WHERE customer_id IN (1, 3, 7, 12) ORDER BY customer_id"),
    ("into_text_update_datetime", ["X09"], "datetime into nvarchar(200) is 'Mon dd yyyy hh:miAM' (the targets wrote "
     "their session format)", "UPDATE customers SET note = created_at WHERE customer_id IN (1, 2, 3)",
     "SELECT customer_id, note FROM customers WHERE customer_id IN (1, 2, 3) ORDER BY customer_id"),
    ("into_text_update_bit_uuid", ["X09", "X16", "X24"], "bit into nvarchar is '1' / '0' (PostgreSQL 'true'); "
     "uniqueidentifier is upper case", "UPDATE customers SET note = is_active, email = customer_guid "
     "WHERE customer_id IN (1, 5)", "SELECT customer_id, note, email FROM customers WHERE customer_id IN (1, 5) "
     "ORDER BY customer_id"),
    ("into_text_update_date_short", ["X09"], "datetime2(6) into varchar(20) and datetime into varchar(10) are cut, as "
     "CAST cuts", "UPDATE orders SET order_no = ordered_at, status = order_date WHERE order_id IN (1001, 1005)",
     "SELECT order_id, order_no, status FROM orders WHERE order_id IN (1001, 1005) ORDER BY order_id"),
    ("into_text_insert_values", ["X09"], "one INSERT VALUES row: 0.5 and a float into text columns",
     "INSERT INTO customers (customer_id, code, is_active, note, city) VALUES (99, 'C99', 1, 0.5, 1.5E0)",
     "SELECT customer_id, note, city FROM customers WHERE customer_id = 99"),
    ("into_text_insert_rows", ["X09", "M02"], "VALUES rows of one decimal(5,2) type into a text column",
     "INSERT INTO customers (customer_id, code, is_active, note) VALUES (97, 'C97', 1, CAST(0.5 AS decimal(5,2))), "
     "(98, 'C98', 1, CAST(12.25 AS decimal(5,2)))",
     "SELECT customer_id, note FROM customers WHERE customer_id IN (97, 98) ORDER BY customer_id"),
    ("into_text_insert_select", ["X09"], "INSERT .. SELECT of a decimal column into a text column",
     "INSERT INTO customers (customer_id, code, is_active, note) SELECT 100 + product_id, 'P' + CAST(product_id AS "
     "varchar(5)), 1, unit_price FROM products WHERE product_id IN (5, 7, 10)",
     "SELECT customer_id, note FROM customers WHERE customer_id > 100 ORDER BY customer_id"),
    ("into_text_update_variable", ["X09", "V01"], "a decimal(5,2) variable into a text column",
     "DECLARE @p decimal(5,2) = 0.5; UPDATE orders SET status = @p WHERE order_id = 1001",
     "SELECT order_id, status FROM orders WHERE order_id = 1001"),
    ("into_text_merge", ["X09"], "MERGE UPDATE SET of an int into a text column",
     "MERGE INTO orders AS t USING (SELECT order_id, customer_id FROM orders WHERE order_id IN (1001, 1002)) AS s "
     "ON t.order_id = s.order_id WHEN MATCHED THEN UPDATE SET status = s.customer_id * 1000;",
     "SELECT order_id, status FROM orders WHERE order_id IN (1001, 1002) ORDER BY order_id"),
    ("into_text_update_money_error", ["X09"], "money too long for varchar(10) raises Msg 234",
     "UPDATE orders SET status = total_amount * 1000 WHERE order_id = 1004",
     "SELECT order_id, status FROM orders WHERE order_id = 1004"),
    ("into_text_update_bigint_long", ["X09"], "a bigint too long for varchar(10)",
     "UPDATE orders SET status = CAST(order_id AS bigint) * 100000000 WHERE order_id = 1001",
     "SELECT order_id, status FROM orders WHERE order_id = 1001"),
]

# -- group expr -------------------------------------------------------------------

def ntext_rows(texts):
    """A CTE t(k, v) of nvarchar(40) texts, one row each."""
    return "WITH t(k, v) AS (%s) " % " UNION ALL ".join(
        "SELECT %d, CAST(%s AS nvarchar(40)) FROM orders WHERE order_id = 1001" % (i + 1, t) for i, t in enumerate(texts))


# TRY_CAST / TRY_CONVERT(text AS float | real | money | smallmoney) kept SQLGlot's PostgreSQL REAL and MONEY and
# the Oracle TRY_CAST. The texts are the SQL Server 2022 grammar, measured: float reads white space before the number
# (not after it), an exponent e/E/d/D, '' and blanks as 0, a lone sign or point as NULL, an overflow as NULL and a
# result below 2.2250738585072014e-308 as 0; money reads one sign and one currency symbol before the number, spaces
# after the sign, commas anywhere in the digits, white space after the number (not before it), no exponent, and rounds
# half away from zero to 4 decimals.
FLOAT_TRY_TEXTS = ["' '", "'   '", "'-'", "'+'", "'.'", "'1'", "' 1 '", "'- 1'", "'+ 1'", "' +1'", "'1.'", "'.5'",
                   "'+.5'", "'-.5e1'", "'1e5'", "'1E+5'", "'1e-3'", "'1d2'", "'1.5D-1'", "'1.e2'", "'1.5e'", "'e5'",
                   "'.e1'", "'1e'", "'INF'", "'NaN'", "'-0'", "'1e309'", "'-1e309'", "'1e-400'", "'2e-308'",
                   "'-2e-308'", "'2.2250738585072014e-308'", "'2.225073858507201e-308'", "'1.7976931348623158e308'",
                   "'1.7976931348623159e308'", "'$1'", "'1,000'", "CHAR(9) + '1'", "CHAR(10) + '1'",
                   "CHAR(13) + '1'", "CHAR(11) + '1'", "CHAR(12) + '1'", "' ' + CHAR(9) + ' 1'", "'1' + CHAR(9)",
                   "'1' + CHAR(13)", "'1 ' + CHAR(9)", "CHAR(9)", "CHAR(9) + ' '", "CHAR(9) + '-1'", "'0x1A'",
                   "'1.2.3'", "'  +  1.5 '", "'1 2'", "'+-1'", "'1-'", "'1e 5'", "'1e+ 5'", "'1.5f'", "'00012'",
                   "'1.23456789'", "'123456789'", "'1.234567890123456789'", "'0.000000000000000000001'",
                   "'99999999999999999999'", "'1E-0'", "'+0.e0'", "CHAR(13) + CHAR(10) + '0'"]
REAL_TRY_TEXTS = ["'1.23456789'", "'3.4e38'", "'3.4028235e38'", "'3.40282357e38'", "'-3.5e38'", "'1e39'", "'1e-38'",
                  "'1.17549435e-38'", "'1e-40'", "'1e-45'", "'1e-50'", "'1e-400'", "'1e309'", "' 2.5 '", "'x'",
                  "' '", "'1d2'", "CHAR(9) + '0.1'"]
MONEY_TRY_TEXTS = ["' '", "'-'", "'+'", "'.'", "'$'", "'$.'", "',,'", "'.,'", "'-,'", "'$ '", "' - '", "'$+'",
                   "'+$'", "'1'", "' 1 '", "'- 1'", "'+ 1'", "'  +  1.5 '", "'1.'", "'.5'", "'1e5'", "'1d2'",
                   "'$1'", "'$ 1'", "'-$1'", "'$-1'", "'+$1'", "'$+1'", "'- $ 1'", "'$ - 1'", "' - $ 1 '",
                   "'-$.5'", "'$-.5'", "'1,000'", "'1,'", "',1'", "'1,2.5'", "'1.2,5'", "'1.,2'", "'1..2'",
                   "'$1,234.56'", "'1,000,000.12345'", "'1,2,3.4,5'", "'(1)'", "'1-'", "'1+'", "'1.5$'", "'1$'",
                   "'$$1'", "'$ $1'", "'+-$1'", "'- - 1'", "'1 2'", "'1 000'", "'1 .5'", "'1. 5'", "'1 ,5'",
                   "'1.5.'", "'1.23455'", "'-1.23455'", "'1.0000499999'", "'0.99995'", "'0.00005'", "'-0.00005'",
                   "'0.00004999'", "'1.234567890123456789'", "'922337203685477.5807'", "'922337203685477.58074'",
                   "'922337203685477.58075'", "'922337203685477.5808'", "'-922337203685477.5808'",
                   "'-922337203685477.58085'", "'99999999999999999999'", "CHAR(9) + '1'", "'1' + CHAR(9)",
                   "'1' + CHAR(13) + CHAR(10)", "'1.5 ' + CHAR(13) + CHAR(10)", "'1,' + CHAR(9)",
                   "'$' + CHAR(9) + '1'", "'-' + CHAR(9) + '1'", "'$' + CHAR(9)", "'-' + CHAR(9)", "CHAR(9)",
                   "' ' + CHAR(9) + '1'", "'1' + CHAR(9) + '2'", "'0x1A'", "'00012'", "'0001.50000'"]
SMALLMONEY_TRY_TEXTS = ["'214748.3647'", "'214748.36474'", "'214748.36475'", "'214748.3648'", "'-214748.3648'",
                        "'-214748.36485'", "'123456789'", "'$1,234.56'", "' - 1.5 '", "'1e2'", "'x'", "' '"]
# nvarchar: the Unicode white space (U+0085, U+00A0, U+1680, U+180E, U+2000-U+200A, U+2028, U+2029, U+202F, U+205F,
# U+3000; not U+200B, U+FEFF) and the 34 currency symbols of money (not U+20B9, U+20BD)
UNICODE_TRY_TEXTS = (["NCHAR(%d) + N'1'" % c for c in (133, 160, 5760, 6158, 8192, 8195, 8200, 8202, 8203, 8232, 8233,
                                                        8239, 8287, 12288, 65279)]
                     + ["N'1' + NCHAR(%d)" % c for c in (133, 160, 6158, 8195, 8203, 12288, 65279)]
                     + ["NCHAR(160)", "NCHAR(12288) + N'-1.5e1'"]
                     + ["N'%s1'" % s for s in "$¢£¤¥৲৳฿៛₠₡₢₣₤₥₦₧₨₩₪₫€₭₮₯₰₱﷼﹩＄￠￡￥￦₹₽"]
                     + ["N'¥ -1'", "N'-€1'", "N'$€1'", "N'1€'", "N'１'", "N'- ₩ 1,000.5 '"])
TRY_NUMBER = [
    ("float_texts", ["X08"], "TRY_CAST / TRY_CONVERT(text AS float) of 68 texts (PostgreSQL "
     "REAL 1.2345679, Oracle TRY_CAST)", text_rows(FLOAT_TRY_TEXTS) + "SELECT k, TRY_CAST(v AS float) AS a, "
     "TRY_CONVERT(float, v) AS b FROM t ORDER BY k"),
    ("real_texts", ["X08"], "TRY_CAST(text AS real) is 4 bytes: NULL past 3.4028235e38, subnormal values stay (read "
     "back as float)", text_rows(REAL_TRY_TEXTS) + "SELECT k, CAST(TRY_CAST(v AS real) AS float) AS a, "
     "CAST(TRY_CONVERT(float(24), v) AS float) AS b FROM t ORDER BY k"),
    ("money_texts", ["X08"], "TRY_CAST / TRY_CONVERT(text AS money) of 85 texts (PostgreSQL MONEY gave $1.23)",
     text_rows(MONEY_TRY_TEXTS) + "SELECT k, TRY_CAST(v AS money) AS a, TRY_CONVERT(money, v) AS b FROM t ORDER BY k"),
    ("smallmoney_texts", ["X08"], "TRY_CAST(text AS smallmoney): NULL outside -214748.3648 .. 214748.3647 after the "
     "rounding", text_rows(SMALLMONEY_TRY_TEXTS) + "SELECT k, TRY_CAST(v AS smallmoney) AS a FROM t ORDER BY k"),
    ("unicode_texts", ["X08"], "nvarchar texts: Unicode white space and currency symbols",
     ntext_rows(UNICODE_TRY_TEXTS) + "SELECT k, TRY_CAST(v AS float) AS a, TRY_CAST(v AS money) AS b FROM t ORDER BY k"),
    ("literals", ["X08", "V01"], "literal and variable texts fold (PostgreSQL: CAST('1e309' AS DOUBLE PRECISION) of a "
     "constant raises at plan time)", "DECLARE @v varchar(20) = ' 1.23456789 '; DECLARE @m varchar(20) = "
     "'$1,234.565'; SELECT TRY_CAST(@v AS float) AS a, TRY_CONVERT(float, '1d2') AS b, TRY_CAST('abc' AS float) AS c, "
     "TRY_CAST('1e309' AS float) AS d, TRY_CAST('2e-308' AS float) AS e, TRY_CAST('   ' AS float) AS f, "
     "TRY_CAST(@m AS money) AS g, TRY_CAST('1e5' AS money) AS h, TRY_CONVERT(smallmoney, '214748.3648') AS i, "
     "CAST(TRY_CAST('1e-50' AS real) AS float) AS j, CAST(TRY_CAST('3.5e38' AS real) AS float) AS l, "
     "TRY_CAST(' - $ 1.5 ' AS money) AS m, TRY_CAST('' AS money) AS n, TRY_CAST('' AS float) AS o, "
     "CAST(TRY_CAST('1.23456789' AS real) AS float) AS p, TRY_CAST(N'₩1' AS money) AS q"),
    ("valid_texts", ["X08"], "texts that every engine reads: the silent form (PostgreSQL REAL "
     "1.2345679, MONEY $1.23)", text_rows(["'1.23456'", "' 2.5 '", "'-0.00005'", "'123456.78901'", "'1.23456789'"]) +
     "SELECT k, TRY_CAST(v AS float) AS a, TRY_CAST(v AS money) AS b FROM t ORDER BY k"),
    ("columns", ["X08"], "the fs columns and arithmetic of a TRY result",
     "SELECT id, TRY_CAST(s AS float) AS a, TRY_CONVERT(float, s) AS b, TRY_CAST(s AS money) AS c, "
     "CAST(TRY_CAST(ns AS real) AS float) AS e, TRY_CAST(CAST(d AS varchar(20)) AS float) / 3 AS f, "
     "TRY_CAST(CAST(d AS varchar(20)) AS money) * 2 AS g FROM fs WHERE id <> 4 ORDER BY id"),
]

# PostgreSQL: a CASE whose branches are all char(n) is char of the longest length; the rule padded each WHEN
# (an exp.If inside the CASE) to its own length first.
CHAR_CASE_SRC = "(SELECT id, n, CAST(s AS char(6)) AS c6, CAST(LEFT(s, 2) AS char(3)) AS c3, CAST(LEFT(s, 1) AS " \
                "char(9)) AS c9, CAST(s AS nchar(4)) AS n4, CAST(ns AS nchar(8)) AS n8 FROM fs WHERE id NOT IN (4, 5)) x"
CHAR_CASE = [
    ("searched", ["X11"], "a searched CASE of char(3), char(6) and char(9) branches",
     "SELECT id, CASE WHEN n > 2 THEN c3 ELSE c6 END + '|' AS a, CASE WHEN n > 2 THEN c6 WHEN n < 0 THEN c3 ELSE c9 "
     "END + '|' AS b, CASE WHEN n > 2 THEN n4 ELSE n8 END + N'|' AS e FROM " + CHAR_CASE_SRC + " ORDER BY id"),
    ("audit_input", ["X11"], "CAST(sku AS char(10)) and CAST(sku AS char(20)) branches",
     "SELECT product_id, CASE WHEN product_id > 1 THEN CAST(sku AS char(10)) ELSE CAST(sku AS char(20)) END + '|' AS a "
     "FROM products ORDER BY product_id"),
    ("simple", ["X11"], "a simple CASE of char branches", "SELECT id, CASE n WHEN 7 THEN c3 WHEN 0 THEN c9 ELSE c6 END "
     "+ '|' AS a FROM " + CHAR_CASE_SRC + " ORDER BY id"),
    ("null_branches", ["X11"], "a CASE without ELSE and a CASE with a NULL branch are char of the longest length",
     "SELECT id, CASE WHEN n > 2 THEN c3 WHEN n < 0 THEN c6 END + '|' AS a, CASE WHEN n > 2 THEN c3 WHEN n = 3 THEN "
     "NULL ELSE c9 END + '|' AS b FROM " + CHAR_CASE_SRC + " ORDER BY id"),
    ("output", ["X11"], "the CASE value itself and its length", "SELECT id, CASE WHEN n > 2 THEN c3 ELSE c6 END AS a, "
     "DATALENGTH(CASE WHEN n > 2 THEN c3 ELSE c9 END) AS b FROM " + CHAR_CASE_SRC + " ORDER BY id"),
    ("nested", ["X11"], "a char CASE inside COALESCE or IIF, and an IIF inside a CASE: the outer value is char of the "
     "longest length", "SELECT id, COALESCE(CASE WHEN n > 2 THEN c3 ELSE c6 END, c9) + '|' AS a, IIF(n > 0, CASE WHEN "
     "n > 5 THEN c3 ELSE c6 END, c9) + '|' AS b, CASE WHEN n > 0 THEN IIF(n > 5, c3, c6) ELSE c9 END + '|' AS e FROM "
     + CHAR_CASE_SRC + " ORDER BY id"),
    ("functions", ["X11", "S07", "S03"], "string functions of a char CASE read the padding",
     "SELECT id, UPPER(CASE WHEN n > 2 THEN c3 ELSE c6 END) + '|' AS a, REPLACE(CASE WHEN n > 2 THEN c3 ELSE c6 END, "
     "' ', '_') AS b, CHARINDEX(' ', CASE WHEN n > 2 THEN c3 ELSE c9 END) AS e FROM " + CHAR_CASE_SRC + " ORDER BY id"),
]

# a money literal ($n; B08 marks it tsql_money) is money, not a decimal of its digits: '1.25' * $1.1 is money
# 1.3750 (the text becomes money), LEFT(sku, $2.5) is 3 characters (a money count rounds), $2.5 + '' is 2.5.
MONEY_LITERAL = [
    ("text_operand", ["X14", "X02"], "a text times, plus or minus a money literal is money",
     text_rows(["'1.25'", "' 2.5 '", "'3'", "'-0.33335'"]) + "SELECT k, v * $1.1 AS a, $2 * v AS b, v + $0.5 AS c, "
     "v - $1 AS d, v / $2 AS e FROM t ORDER BY k"),
    ("counts", ["S05", "S06", "S09"], "a money count of LEFT, RIGHT, REPLICATE and SPACE rounds",
     "SELECT product_id, LEFT(sku, $2.5) AS a, RIGHT(sku, $2.5) AS b, REPLICATE('x', $2.5) + '|' AS c, SPACE($1.5) + "
     "'|' AS d, LEFT(sku, $2.4999) AS e FROM products ORDER BY product_id"),
    ("blank", ["X11"], "a blank text with a money literal is money 0, not Msg 8114",
     "SELECT $2.5 + '' AS a, '' + $1 AS b, $1.5 * '' AS c"),
    ("substring", ["S05"], "a money argument of SUBSTRING raises Msg 8116 on SQL Server",
     "SELECT product_id, SUBSTRING(sku, $2.5, 2) AS a FROM products ORDER BY product_id",
     {t: {"refuse": "R25"} for t in TARGETS}),
    ("arith", ["X02", "X09"], "money arithmetic with int, decimal and text conversion of a money literal",
     "SELECT $1.1 * 2.5 AS a, $10 / 4 AS b, $1 / 3 AS c, 7 / $2 AS d, $2.5 * 2 AS e, $1.5 + 1.25 AS f, "
     "CAST($1.5 AS varchar(10)) AS g, $1.23456 AS h, -$1.5 / 4 AS i, $5 / 2.0 AS j, $1.1 * $1.1 AS l"),
    ("rounding", ["X05"], "a money literal rounds half away from zero to 4 decimals",
     "SELECT $1.23455 AS a, -$1.23455 AS b, $0.00005 AS c, $1.00004999 AS d, $2.99995 AS e, $1.23456789 * 2 AS f, "
     "CAST($0.00005 AS varchar(20)) AS g, $922337203685477.58074 AS h"),
    ("range", ["X05"], "a money literal past the range raises Msg 151", "SELECT -$922337203685477.5808 AS a",
     {t: {"refuse": "R25"} for t in TARGETS}),
]

# runs of blank texts
BLANK_RUNS = [
    ("blank_run_parens", ["X14", "X11", "V01"], "a + run of blank texts in parentheses as an operand of * - + % "
     "is 0 (Oracle wrote QTY * ('' || ''), NULL)", "DECLARE @a varchar(5) = '', @b varchar(5) = ''; SELECT line_no, "
     "qty, qty * (@a + @b) AS a, qty - ('' + '') AS b, qty + (@a + @b) AS c, (@a + ' ') * 2 AS d, 2.5E0 * ('' + @b) "
     "AS e, (@a + @b) % 3 AS f FROM order_lines WHERE order_id = 1006 ORDER BY line_no"),
    ("decimal_style", ["X05"], "CONVERT(decimal, number, style) ignores the style: decimal(18,0) rounds",
     "SELECT order_id, CONVERT(decimal, total_amount, 0) AS a, CONVERT(decimal(10,1), total_amount, 1) AS b, "
     "CONVERT(numeric, discount_pct, 2) AS c, CONVERT(decimal, CAST(2.5 AS float), 0) AS d FROM orders "
     "ORDER BY order_id"),
]

# the read forms of the classes that the write matrix found
MERGE_CASES = [
    ("dateadd_text_derived", ["D03", "D23"], "a derived column of DATEADD of a text is datetime (P7 typed it DATE): "
     "style 0 text", "SELECT CAST(v AS varchar(40)) AS a, CONCAT('', v) AS b, CAST(w AS varchar(40)) AS c FROM (SELECT "
     "DATEADD(day, 1, '2024-02-28') AS v, DATEADD(hour, 2, '2024-02-28') AS w FROM orders WHERE order_id = 1001) s"),
    ("datetime_derived_exact", ["D14"], "a derived datetime column (a TIMESTAMP on Oracle) to datetime2(n): the exact "
     "value .123333", "SELECT CAST(v AS datetime2(6)) AS a, CAST(v AS datetime2(4)) AS b FROM (SELECT "
     "CAST('2024-02-29 13:45:10.123' AS datetime) AS v FROM orders WHERE order_id = 1001) s"),
    ("time_to_datetime", ["D14"], "CAST of a time value to datetime, datetime2(n) and smalldatetime is the time on "
     "1900-01-01", "SELECT CAST(CAST('13:45:10.5' AS time) AS datetime) AS a, CAST(CAST('13:45:10.1234567' AS time) AS "
     "datetime2(3)) AS b, CAST(CAST('13:45:29.999' AS time(3)) AS smalldatetime) AS c FROM orders WHERE order_id = 1001"),
    ("time_to_datetime_derived", ["D14"], "the same for a derived time column (PostgreSQL CannotCoerce, Oracle "
     "ORA-00902 before)", "SELECT CAST(t AS datetime) AS a, CAST(t AS datetime2(2)) AS b, CAST(t AS smalldatetime) AS c "
     "FROM (SELECT CAST('13:45:10.125' AS time(3)) AS t FROM orders WHERE order_id = 1001) s"),
    ("v01_declared_bitnot", ["V01"], "fuzzer seed 1181863710 script 01265: ~ of a bigint variable whose value came from "
     "a tinyint ~ is the bigint ~ (-256, Oracle gave 0)", "DECLARE @h0 tinyint = (SELECT COUNT(line_no) FROM "
     "order_lines WHERE order_id = 1); DECLARE @v bigint; SET @v = ~@h0; SELECT ~@v AS u, @v AS v FROM orders WHERE "
     "order_id = 1001"),
    ("v01_declared_int_ops", ["V01"], "the declared type of an int variable whose value is a tinyint ~, in ~ and &, and "
     "~ of a CAST", "DECLARE @t tinyint = 5; DECLARE @i int; SET @i = ~@t; SELECT ~@i AS a, @i & 7 AS b, ~CAST(@t AS "
     "int) AS c, @i AS i FROM orders WHERE order_id = 1001"),
    ("v01_declared_narrow", ["V01"], "a tinyint variable set from a smallint value: ~ of the tinyint (252)",
     "DECLARE @s smallint = 3; DECLARE @b tinyint; SET @b = @s; SELECT ~@b AS a, ~@s AS b FROM orders WHERE "
     "order_id = 1001"),
    ("v01_guard_sum_raises", ["V01"], "fuzzer gate seed 4198551527 script 01816: the range guard of a tinyint sum "
     "raises (Msg 220); the guard wrote CASE .. END + 0 * 1000 and raised nothing",
     "DECLARE @a int = 0; DECLARE @b tinyint = 0; DECLARE @c smallint = 5; SELECT @a = -1, @b = @a + @b, @c = @b + "
     "2.5 WHERE @a >= 0; SELECT -@a AS u, @a AS a, @b AS b, @c AS c FROM orders WHERE order_id = 1001"),
    ("v01_guard_sum_fits", ["V01"], "the same guard for a tinyint sum in the range",
     "DECLARE @a int = 1; DECLARE @b tinyint = 2; SELECT @a = 7, @b = @a + @b; SELECT @a AS a, @b AS b FROM orders "
     "WHERE order_id = 1001"),
    ("v01_rows_decimal_overflow", ["V01"], "fuzzer gate seed 4198551529 script 00272: TOP (2) @a = an int value with "
     "@a decimal(6,3): SQL Server converts every row (Msg 8115), the target only the assigned row: R25",
     "DECLARE @a decimal(6,3); DECLARE @k int = 2; SELECT TOP (@k) @a = CONVERT(int, unit_price) FROM products WHERE "
     "parent_id = 2 ORDER BY product_id; SELECT @a / 2.0 AS u, @a AS a FROM orders WHERE order_id = 1001",
     {t: {"refuse": "R25"} for t in TARGETS}),
    ("v01_rows_decimal_fits", ["V01"], "TOP (2) @a = a decimal(10,2) column with @a decimal(12,2): every value fits",
     "DECLARE @a decimal(12,2); SELECT TOP (2) @a = unit_price FROM products WHERE parent_id = 2 ORDER BY product_id; "
     "SELECT @a AS a FROM orders WHERE order_id = 1001"),
    ("v01_rows_isnull_bit", ["V01", "X12"], "fuzzer gate seed 1937275471 script 01169: a bit @a of a SELECT assignment "
     "with FROM is bit also when no row comes (the earlier value): ISNULL(@a, -1) is 1 (PostgreSQL gave -1)",
     "DECLARE @h0 float = 32767; DECLARE @a bit = 0; DECLARE @b decimal(10,2); SELECT @a = @b % 3, @b = 10 - line_no "
     "^ 1 FROM order_lines WHERE order_id = 1006 AND line_no = 1; SELECT ISNULL(@a, -1) AS u, @a AS a, @b AS b FROM "
     "orders WHERE order_id = 1001"),
    ("v01_rows_isnull_bit_norow", ["V01", "X12"], "the same with no row (the earlier value 0 stays, bit)",
     "DECLARE @a bit = 0; SELECT @a = qty FROM order_lines WHERE order_id = 1006 AND line_no = 99; SELECT ISNULL(@a, -1) "
     "AS u, @a + 5 AS v FROM orders WHERE order_id = 1001"),
]

CLASSES_D = {"try_number": TRY_NUMBER, "char_case_expr": CHAR_CASE, "money_literal": MONEY_LITERAL, "extra": BLANK_RUNS,
              "merge": MERGE_CASES}

WRITE_CASES_D = [
    ("try_number_update_float", ["X08"], "SET rating = TRY_CAST(text AS float) is 8 bytes",
     "UPDATE products SET rating = CASE WHEN product_id = 1 THEN TRY_CAST('1.23456789' AS float) ELSE "
     "TRY_CAST(sku AS float) END WHERE product_id IN (1, 2)",
     "SELECT product_id, rating FROM products WHERE product_id IN (1, 2) ORDER BY product_id"),
    ("try_number_update_money", ["X08"], "SET total_amount = TRY_CAST(text AS money) keeps 4 "
     "decimals", "UPDATE orders SET total_amount = TRY_CAST(CASE WHEN order_id = 1001 THEN '$1,234.56789' ELSE "
     "order_no END AS money) WHERE order_id IN (1001, 1002)",
     "SELECT order_id, total_amount FROM orders WHERE order_id IN (1001, 1002) ORDER BY order_id"),
    ("money_literal_update_text", ["X09"], "a money literal into a text column has 2 decimals",
     "UPDATE customers SET code = $1.5, note = -$2 WHERE customer_id = 1",
     "SELECT customer_id, code, note FROM customers WHERE customer_id = 1"),
    ("money_literal_insert_rows", ["X09", "M02"], "VALUES rows of money literals into a text column ('1.50', '2.00')",
     "INSERT INTO customers (customer_id, code, is_active) VALUES (98, $1.5, 1), (99, $2, 1)",
     "SELECT customer_id, code FROM customers WHERE customer_id IN (98, 99) ORDER BY customer_id"),
    ("money_literal_update_count", ["S06"], "UPDATE sku = LEFT(sku, $2.5) keeps 3 characters",
     "UPDATE products SET sku = LEFT(sku, $2.5) WHERE product_id IN (5, 7)",
     "SELECT product_id, sku FROM products WHERE product_id IN (5, 7) ORDER BY product_id"),
    ("extra_blank_run_update", ["X14", "V01"], "UPDATE qty = qty * (@a + @b) with two blank texts writes 0 "
     "(Oracle wrote NULL)", "DECLARE @a varchar(5) = '', @b varchar(5) = ''; UPDATE order_lines SET qty = qty * "
     "(@a + @b) WHERE order_id = 1006", "SELECT line_no, qty FROM order_lines WHERE order_id = 1006 ORDER BY line_no"),
]

CLASSES = {"x11_null": X11_NULL, "x12_type": X12_TYPE, "x05_float_decimal": X05_FLOAT_DECIMAL,
           "x10_decimal_text": X10_DECIMAL_TEXT, "x09_number_text": X09_NUMBER_TEXT, "x08_try_cast": X08_TRY_CAST,
           "extra": EXTRA_CASES}


def build_cases():
    out = []
    for classes in (CLASSES, CLASSES_B, CLASSES_C, CLASSES_D):
        for cls, rows in classes.items():
            for row in rows:
                suffix, rules, why, tsql = row[:4]
                overrides = row[4] if len(row) > 4 else {}
                expect = {}
                for target in TARGETS:
                    o = overrides.get(target) or {}
                    expect[target] = {"sql": None, "refuse": o.get("refuse"),
                                      "warnings": list(o.get("warnings") or ()), "known": o.get("known")}
                    if o.get("skip"):
                        expect[target]["skip"] = o["skip"]
                out.append({"category": "funcs", "id": cls + "_" + suffix, "class": cls, "rules": rules,
                            "why": why, "tsql": tsql, "mode": "read", "check": None, "expect": expect})
    for writes in (WRITE_CASES, WRITE_CASES_C, WRITE_CASES_D):
        for row in writes:
            suffix, rules, why, tsql, check = row[:5]
            overrides = row[5] if len(row) > 5 else {}
            expect = {t: {"sql": None, "refuse": None, "warnings": [], "known": None} for t in TARGETS}
            for target in TARGETS:
                if (overrides.get(target) or {}).get("skip"):
                    expect[target]["skip"] = overrides[target]["skip"]
            out.append({"category": "funcs", "id": suffix, "class": suffix.rsplit("_", 2)[0], "rules": rules,
                        "why": why, "tsql": tsql, "mode": "write", "check": check, "expect": expect})
    ids = [c["id"] for c in out]
    if len(ids) != len(set(ids)):
        raise SystemExit("duplicate case ids")
    return out


def load_recorded():
    if not CASES_FILE.exists():
        return {}
    with open(CASES_FILE, encoding="utf-8") as handle:
        return {c["id"]: c for c in json.load(handle)["cases"]}


def record(cases, prefix, env_dir):
    sys.path.insert(0, str(TOOL_DIR / "tests" / "engines"))
    if env_dir:
        os.environ["TSQL_ENV_DIR"] = env_dir
    import tsql_engine as eng
    if env_dir:
        eng.set_env_dir(env_dir)
    name = "%s_funcs" % prefix.lower().rstrip("_")
    eng.create_db("mssql", name, drop_first=True)
    try:
        eng.load_fixture("mssql", name)
        eng.load_extras("mssql", name, "funcs")
        for case in cases:
            with eng.session("mssql", name) as s:
                r = s.execute(case["tsql"])
                rc = s.execute(case["check"]) if case.get("check") and r["ok"] else None
            case["mssql_result"] = {"columns": r["columns"], "rows": r["rows"], "row_count": r["row_count"],
                                    "affected": r.get("affected"), "error": None if r["ok"] else r["error"]}
            if rc is not None:
                case["mssql_result"].update({"check_columns": rc["columns"], "check_rows": rc["rows"],
                                             "check_row_count": rc["row_count"]})
            print("recorded %-60s %s" % (case["id"], "error: " + r["error"][:80] if not r["ok"] else
                                         "%d rows" % r["row_count"]))
    finally:
        eng.drop_db("mssql", name)
        eng.close_all()


def corpus_case(case):
    res = case.get("mssql_result") or {}
    mssql = {"columns": res.get("columns"), "rows": res.get("rows"), "row_count": res.get("row_count"),
             "affected": res.get("affected"), "check_columns": res.get("check_columns"),
             "check_rows": res.get("check_rows"), "check_row_count": res.get("check_row_count"),
             "error": res.get("error"), "truncated": False}
    if mssql["error"]:
        mssql["rows"] = mssql["row_count"] = mssql["columns"] = None
    out = {"id": "funcs/" + case["id"], "category": "funcs", "rules": case["rules"],
           "probe": {"file": CASES_FILE.name, "id": case["id"], "rule": None}, "tsql": case["tsql"],
           "mode": case["mode"], "options": {}, "schema": "fixture",
           "db": {"mssql": "probe_funcs", "oracle": "PROBE_FUNCS", "postgres": "probe_funcs"},
           "check": case.get("check"), "ordered": None, "note": case["why"],
           "expect": {"mssql": mssql}, "proof": {t: None for t in TARGETS}, "proof_check": {t: None for t in TARGETS}}
    for target in TARGETS:
        out["expect"][target] = dict(case["expect"][target])
    return out


def write_corpus(cases):
    with open(FUNCS, encoding="utf-8") as handle:
        doc = json.load(handle)
    kept = [c for c in doc["cases"] if (c.get("probe") or {}).get("file") != CASES_FILE.name]
    doc["cases"] = kept + [corpus_case(c) for c in cases]
    with open(FUNCS, "w", encoding="utf-8") as handle:
        json.dump(doc, handle, ensure_ascii=False, indent=1)
        handle.write("\n")
    print("funcs.json: %d probe cases kept, %d class cases written" % (len(kept), len(cases)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--record", action="store_true", help="record the SQL Server results of new or changed cases")
    parser.add_argument("--corpus", action="store_true", help="write the cases into tsql_corpus/funcs.json")
    parser.add_argument("--list", action="store_true", help="print the case ids")
    parser.add_argument("--prefix", default="tsqlt_rec", help="the private database prefix of --record")
    parser.add_argument("--env-dir", default=os.environ.get("TSQL_ENV_DIR"))
    args = parser.parse_args(argv)
    cases = build_cases()
    recorded = load_recorded()
    for case in cases:
        old = recorded.get(case["id"])
        if old and old["tsql"] == case["tsql"] and old["mode"] == case["mode"] and old.get("check") == case.get(
                "check") and old.get("mssql_result") is not None:
            case["mssql_result"] = old["mssql_result"]
    if args.list:
        print("\n".join("funcs/" + c["id"] for c in cases))
    if args.record:
        todo = [c for c in cases if c.get("mssql_result") is None]
        if todo:
            record(todo, args.prefix, args.env_dir)
    missing = [c["id"] for c in cases if c.get("mssql_result") is None]
    with open(CASES_FILE, "w", encoding="utf-8") as handle:
        json.dump({"format": 1, "about": ABOUT, "cases": cases}, handle, ensure_ascii=False,
                  indent=1)
        handle.write("\n")
    if args.corpus:
        if missing:
            raise SystemExit("no SQL Server result for %d cases (run --record first): %s" % (len(missing),
                                                                                           ", ".join(missing[:5])))
        write_corpus(cases)
    return 0


if __name__ == "__main__":
    sys.exit(main())
