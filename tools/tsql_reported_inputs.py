"""Inputs that earlier versions of the translator got wrong, as users and test runs reported them, kept as permanent
finish cases.

* ``FIXTURE_INPUTS``: the texts that ran on the probe fixture, as they were reported.
* ``ADAPTED_INPUTS``: the texts that ran on other tables, written on the fixture tables with the same shape
  (fr_orders.id and code -> blank_vals.id and s, 'X' -> 'x'; fr_orders.d -> orders.order_date; res_partner.name ->
  blank_vals.s), and the blocking inputs as complete texts on the fixture.
* ``SCHEMAS_INPUTS``: the L04 inputs that read a link of the Oracle catalogue (LEMIM2 is WE8ISO8859P1).

Each entry is a tuple ``(name, tsql)`` or ``(name, tsql, expect)``, read by position by
``tools/tsql_matrix_cases.py`` (``reported_input_cases``):

* ``name``: the case name; the case id is ``query/matrix_vin_<name>`` (``schemas/matrix_vin_<name>`` for
  ``SCHEMAS_INPUTS``);
* ``tsql``: the T-SQL text of the case;
* ``expect`` (optional): the expectation of the case. A ``FIXTURE_INPUTS`` entry without it takes
  ``FIXTURE_EXPECT[name]`` (none: equal rows on both targets).

An expectation is per target: {} (equal rows with SQL Server 2022), {"refuse": id}, {"skip": reason}, or a KNOWN
difference with pinned rows; "options" and "schema" go to the case. The SQL Server 2022 reference of every case is
recorded by check_tsql_engines.py --record-reference. The fixture is synthetic: no real data.
"""

R25 = {"oracle": {"refuse": "R25"}, "postgres": {"refuse": "R25"}}
P2_AVG = ("P2: AVG of an integer value is an integer on SQL Server (it truncates); the target keeps the fraction in a "
          "plain AVG, also into a decimal, money or float variable (the X rules of rule group P2)")
P2_NEWID = "P2: NEWID() is UUID() on Oracle (ORA-00904); the X rules of rule group P2 write SYS_GUID()"
SKIP_P2_AVG = {"oracle": {"skip": P2_AVG}, "postgres": {"skip": P2_AVG}}
P2_MONEY = "P2: SQL Server keeps 4 decimals in money arithmetic (AVG of money); the target keeps all (the X rules of P2)"
P2_INT_OVERFLOW = "P2: SQL Server raises an overflow for int arithmetic past the int range; Oracle NUMBER does not"
# the owners named above are merged
INT_OPERATOR_OVERFLOW = ("decision: an int operator past the int range (qty_on_hand * 10 with 2147483647) raises Msg "
                         "8115 on SQL Server and integer out of range on PostgreSQL, but Oracle NUMBER gives the value: no "
                         "rule guards every int operator on Oracle (the guard copies each operand)")
CI_TIES = ("undefined: 'Kuala Lumpur' and 'kuala lumpur' tie in the case-insensitive ORDER BY; SQL Server returns tied "
           "rows in any order")
P2_AGG_OVERFLOW = ("P2: SQL Server sums AVG and SUM of bigint in bigint and raises Msg 8115 past its range; the target "
                   "sums in NUMBER or numeric (the X rules of P2)")
P2_LEN = "P2: LEN is LENGTH(CAST(x AS CLOB)) on Oracle, which MAX and AVG cannot read (ORA-00932; the X rules of P2)"
P3_DATEDIFF = "P3: DATEDIFF on Oracle needs the D rules of rule group P3"
T02 = "T02 (P4): PostgreSQL compares trailing blanks; the L06 text cell keeps the comparison"
T04 = "T04 (P4): SQL Server compares text without case and trailing blanks (also in ORDER BY, MAX and CASE)"

FIXTURE_INPUTS = [
    ('d1_sub_sub_where_fixed', 'DECLARE @min int = (SELECT MIN(qty_on_hand) FROM products); DECLARE @total int = (SELECT SUM(qty_on_hand) FROM products WHERE qty_on_hand > @min AND qty_on_hand < 2000); SELECT product_id FROM products WHERE qty_on_hand < @total / 100 ORDER BY product_id'),
    ('x_avg_int_into_decimal', 'DECLARE @a decimal(10,2) = (SELECT AVG(qty_on_hand) FROM products WHERE qty_on_hand BETWEEN 0 AND 10); SELECT @a AS a FROM orders WHERE order_id = 1001'),
    ('x_avg_int_plain', 'SELECT AVG(qty_on_hand) AS a FROM products WHERE qty_on_hand BETWEEN 0 AND 10'),
    ('x_avg_int_into_int_where', 'DECLARE @i int = (SELECT AVG(qty_on_hand) FROM products WHERE qty_on_hand BETWEEN 0 AND 10); SELECT product_id FROM products WHERE qty_on_hand = @i ORDER BY product_id'),
    ('x_avg_money_into_int', 'DECLARE @i int = (SELECT AVG(total_amount) FROM orders); SELECT @i AS i FROM orders WHERE order_id = 1001'),
    ('x_smallmoney_over', 'DECLARE @m smallmoney = (SELECT MAX(unit_price) FROM products); SELECT @m AS m FROM orders WHERE order_id = 1001'),
    ('x_money_from_query', 'DECLARE @m money = (SELECT MAX(total_amount) FROM orders); SELECT order_id FROM orders WHERE total_amount = @m ORDER BY order_id'),
    ('d5_newid_once_oracle', 'DECLARE @s int = (SELECT TOP 1 qty_on_hand FROM products WHERE qty_on_hand = 7 ORDER BY NEWID()); SELECT @s AS s FROM orders WHERE order_id = 1001'),
    ('d2_float_var0_nullif', "DECLARE @f float = 0; SELECT product_id FROM products WHERE NULLIF(@f, '') IS NULL AND product_id < 4 ORDER BY product_id"),
    ('d2_money_null_isnull', "DECLARE @m money; SELECT product_id FROM products WHERE ISNULL(@m, '') = '' AND product_id < 4 ORDER BY product_id"),
    ('d2_datetime_null_isnull', "DECLARE @d datetime; SELECT product_id FROM products WHERE ISNULL(@d, '') = '' AND product_id < 4 ORDER BY product_id"),
    ('d2_int_lit_in', "SELECT product_id FROM products WHERE 0 IN ('', 5) AND product_id < 4 ORDER BY product_id"),
    ('d2_dec_lit_eq', "SELECT product_id FROM products WHERE 0.0 = '' AND product_id < 4 ORDER BY product_id"),
    ('d2_copy_chain_nullif', "DECLARE @n int = 0; DECLARE @m int = @n; SELECT product_id FROM products WHERE NULLIF(@m, '') IS NULL AND product_id < 4 ORDER BY product_id"),
    ('d2_query_null_isnull', "DECLARE @n int = (SELECT MAX(qty_on_hand) FROM products WHERE 1 = 0); SELECT product_id FROM products WHERE ISNULL(@n, '') = '' AND product_id < 4 ORDER BY product_id"),
    ('d2_query_zero_nullif', "DECLARE @n int = (SELECT MIN(qty_on_hand) FROM products WHERE qty_on_hand >= 0); SELECT product_id FROM products WHERE NULLIF(@n, '') IS NULL AND product_id < 4 ORDER BY product_id"),
    ('d2_int_col_expr_blank', "SELECT product_id FROM products WHERE qty_on_hand + 0 = '' ORDER BY product_id"),
    ('d2_float_col_blank', "SELECT product_id FROM products WHERE rating = '' OR rating IS NULL ORDER BY product_id"),
    ('d2_case_int_var_null', "DECLARE @n int; SELECT product_id, CASE @n WHEN '' THEN 'z' ELSE 'o' END AS x FROM products WHERE product_id < 3 ORDER BY product_id"),
    ('d4_nvar_ascii_eq', "DECLARE @n nvarchar(20) = N'Oil Filter A'; SELECT product_id FROM products WHERE name = @n ORDER BY product_id"),
    ('d4_nvar_cjk_like', "DECLARE @n nvarchar(20) = N'%后视镜%'; SELECT product_id FROM products WHERE name LIKE @n ORDER BY product_id"),
    ('avg_int_into_int_value', 'DECLARE @i int = (SELECT AVG(qty_on_hand) FROM products WHERE qty_on_hand BETWEEN 0 AND 10); SELECT @i AS i FROM orders WHERE order_id = 1001'),
    ('avg_int_into_bigint_value', 'DECLARE @i bigint = (SELECT AVG(qty_on_hand) FROM products WHERE qty_on_hand BETWEEN 0 AND 10); SELECT @i AS i FROM orders WHERE order_id = 1001'),
    ('avg_int_into_tinyint_value', 'DECLARE @i tinyint = (SELECT AVG(qty_on_hand) FROM products WHERE qty_on_hand BETWEEN 0 AND 10); SELECT @i AS i FROM orders WHERE order_id = 1001'),
    ('avg_int_into_smallint_where', 'DECLARE @i smallint = (SELECT AVG(qty) FROM order_lines WHERE order_id = 1003); SELECT line_no FROM order_lines WHERE qty >= @i AND order_id = 1003 ORDER BY line_no'),
    ('avg_int_select_assign_where', 'DECLARE @i int; SELECT @i = AVG(qty_on_hand) FROM products WHERE qty_on_hand BETWEEN 0 AND 10; SELECT product_id FROM products WHERE qty_on_hand = @i ORDER BY product_id'),
    ('avg_int_set_where', 'DECLARE @i int; SET @i = (SELECT AVG(qty_on_hand) FROM products WHERE qty_on_hand BETWEEN 0 AND 10); SELECT product_id FROM products WHERE qty_on_hand = @i ORDER BY product_id'),
    ('avg_int_into_tinyint_over', 'DECLARE @i tinyint = (SELECT AVG(qty_on_hand) FROM products WHERE qty_on_hand BETWEEN 100 AND 2000); SELECT @i AS i FROM orders WHERE order_id = 1001'),
    ('avg_int_into_money_value', 'DECLARE @m money = (SELECT AVG(qty_on_hand) FROM products WHERE qty_on_hand BETWEEN 0 AND 10); SELECT @m AS m FROM orders WHERE order_id = 1001'),
    ('money_calc_3', 'DECLARE @total money = (SELECT SUM(total_amount) FROM orders WHERE order_id < 1004); DECLARE @tax money = @total * 0.06; DECLARE @net money = @total - @tax; SELECT @net AS net FROM orders WHERE order_id = 1001'),
    ('money_calc_4', 'DECLARE @total money = (SELECT SUM(total_amount) FROM orders WHERE order_id < 1004); DECLARE @tax money = @total * 0.06; DECLARE @net money = @total - @tax; DECLARE @disc money = @net * 0.1; SELECT @disc AS disc FROM orders WHERE order_id = 1001'),
    ('money_calc_5', 'DECLARE @total money = (SELECT SUM(total_amount) FROM orders WHERE order_id < 1004); DECLARE @tax money = @total * 0.06; DECLARE @net money = @total - @tax; DECLARE @disc money = @net * 0.1; DECLARE @final money = @net - @disc; SELECT @final AS final FROM orders WHERE order_id = 1001'),
    ('int_calc_5_oracle', 'DECLARE @q int = (SELECT SUM(qty) FROM order_lines WHERE order_id = 1001); DECLARE @h int = @q / 2.0; DECLARE @t int = @h * 1.5; DECLARE @u int = @t / 3.0; DECLARE @v int = @u * 2.5; SELECT @v AS v FROM orders WHERE order_id = 1001'),
    ('money_calc_6', 'DECLARE @total money = (SELECT SUM(total_amount) FROM orders WHERE order_id < 1004); DECLARE @tax money = @total * 0.06; DECLARE @net money = @total - @tax; DECLARE @disc money = @net * 0.1; DECLARE @final money = @net - @disc; DECLARE @round money = @final * 1.0; SELECT @round AS r FROM orders WHERE order_id = 1001'),
    ('n1_int_null_or', 'DECLARE @n int = NULL; SELECT product_id FROM products WHERE (@n IS NULL OR qty_on_hand = @n) ORDER BY product_id'),
    ('n1_int_set_null', 'DECLARE @n int; SET @n = NULL; SELECT product_id FROM products WHERE (@n IS NULL OR qty_on_hand = @n) ORDER BY product_id'),
    ('n1_int_zero', 'DECLARE @n int = 0; SELECT product_id FROM products WHERE (@n IS NULL OR qty_on_hand = @n) ORDER BY product_id'),
    ('n1_varchar_null', "DECLARE @f varchar(10) = NULL; SELECT order_id FROM orders WHERE (@f IS NULL OR @f = '' OR status = @f) ORDER BY order_id"),
    ('n1_varchar_blank', "DECLARE @f varchar(10) = ''; SELECT order_id FROM orders WHERE (@f IS NULL OR @f = '' OR status = @f) ORDER BY order_id"),
    ('n1_varchar_paid', "DECLARE @f varchar(10) = 'PAID'; SELECT order_id FROM orders WHERE (@f IS NULL OR @f = '' OR status = @f) ORDER BY order_id"),
    ('n1_date_null', 'DECLARE @d date = NULL; SELECT order_id FROM orders WHERE (@d IS NULL OR due_date >= @d) ORDER BY order_id'),
    ('n1_decimal_null', 'DECLARE @p decimal(12,2) = NULL; SELECT product_id FROM products WHERE (@p IS NULL OR unit_price = @p) ORDER BY product_id'),
    ('n1_null_value', 'DECLARE @n int = NULL; SELECT @n AS v FROM orders WHERE order_id = 1001'),
    ('d_avg_where', 'DECLARE @a decimal(10,2) = (SELECT AVG(unit_price) FROM products); SELECT product_id FROM products WHERE unit_price > @a ORDER BY product_id'),
    ('d_avg_value_lt100', 'DECLARE @a decimal(10,2) = (SELECT AVG(unit_price) FROM products WHERE unit_price < 100); SELECT @a AS a FROM orders WHERE order_id = 1001'),
    ('d_avg_half_up', 'DECLARE @a decimal(10,2) = (SELECT AVG(unit_price) FROM order_lines WHERE order_id = 1003); SELECT @a AS a FROM orders WHERE order_id = 1001'),
    ('d_avg_half_where', 'DECLARE @a decimal(10,2) = (SELECT AVG(unit_price) FROM order_lines WHERE order_id = 1003); SELECT line_no FROM order_lines WHERE order_id = 1003 AND unit_price * 0.5 + 0.0050 >= @a / 2 ORDER BY line_no'),
    ('d_select_assign', 'DECLARE @a decimal(10,2); SELECT @a = AVG(unit_price) FROM order_lines WHERE order_id = 1003; SELECT @a AS a FROM orders WHERE order_id = 1001'),
    ('d_money_third', 'DECLARE @m money = (SELECT MIN(order_id) / 3.0 FROM orders); SELECT @m AS m FROM orders WHERE order_id = 1001'),
    ('d_bit_count', "DECLARE @b bit = (SELECT COUNT(*) FROM orders WHERE status = 'PAID'); SELECT order_id FROM orders WHERE @b = 1 AND order_id < 1003 ORDER BY order_id"),
    ('m_varchar_max_eq', 'DECLARE @s varchar(max) = (SELECT MAX(sku) FROM products); SELECT product_id FROM products WHERE sku = @s ORDER BY product_id'),
    ('m_nvarchar_max_eq', 'DECLARE @s nvarchar(max) = (SELECT MAX(name) FROM products WHERE product_id = 7); SELECT product_id FROM products WHERE name = @s'),
    ('m_select_assign', 'DECLARE @s varchar(max); SELECT @s = MAX(status) FROM orders; SELECT order_id FROM orders WHERE status = @s ORDER BY order_id'),
    ('m_value', 'DECLARE @s varchar(max) = (SELECT MAX(sku) FROM products); SELECT @s AS s FROM orders WHERE order_id = 1001'),
    ('c_int_case', "SELECT product_id, CASE qty_on_hand WHEN '' THEN 'zero' ELSE 'other' END AS x FROM products ORDER BY product_id"),
    ('c_int_case_where', "SELECT product_id FROM products WHERE CASE qty_on_hand WHEN '' THEN 1 ELSE 0 END = 1 ORDER BY product_id"),
    ('c_date_case', "SELECT product_id, CASE launched_on WHEN '' THEN 'none' ELSE 'set' END AS x FROM products ORDER BY product_id"),
    ('c_text_case', "SELECT id, CASE s WHEN '' THEN 'blank' ELSE 'other' END AS x FROM blank_vals ORDER BY id"),
    ('c_status_case', "SELECT order_id, CASE status WHEN '' THEN 'blank' WHEN 'PAID' THEN 'p' ELSE 'o' END AS x FROM orders ORDER BY order_id"),
    ('c_decimal_case', "SELECT product_id, CASE unit_price WHEN '' THEN 'zero' ELSE 'other' END AS x FROM products ORDER BY product_id"),
    ('x_money_var_int', 'DECLARE @m money = 2.5; DECLARE @i int = @m; SELECT @i AS i FROM orders WHERE order_id = 1001'),
    ('x_money_col_int', 'DECLARE @i int = (SELECT total_amount FROM orders WHERE order_id = 1005); SELECT @i AS i FROM orders WHERE order_id = 1001'),
    ('x_tinyint_guard', 'DECLARE @t tinyint = (SELECT MIN(qty_on_hand) FROM products); SELECT @t AS t FROM orders WHERE order_id = 1001'),
    ('x_int_overflow', 'DECLARE @i int = (SELECT MAX(big_qty) FROM order_lines); SELECT @i AS i FROM orders WHERE order_id = 1001'),
    ('x_date_from_dt', 'DECLARE @d date = (SELECT MAX(order_date) FROM orders WHERE order_id = 1005); SELECT order_id FROM orders WHERE order_date >= @d ORDER BY order_id'),
    ('x_varchar_from_count', 'DECLARE @s varchar(20) = (SELECT COUNT(*) FROM orders); SELECT @s AS s FROM orders WHERE order_id = 1001'),
    ('x_len_filter', "DECLARE @f varchar(10) = ''; SELECT order_id FROM orders WHERE (LEN(@f) = 0 OR status = @f) ORDER BY order_id"),
    ('x_isnull_filter_blank', "DECLARE @f varchar(10) = ''; SELECT order_id FROM orders WHERE (@f IS NULL OR status = @f) ORDER BY order_id"),
    ('x_trim_filter', "DECLARE @f varchar(10) = ' '; SELECT order_id FROM orders WHERE (LTRIM(RTRIM(@f)) = '' OR status = @f) ORDER BY order_id"),
    ('x_not_in_blank', "SELECT id FROM blank_vals WHERE s NOT IN ('', 'x') ORDER BY id"),
    ('x_nullif_blank', "SELECT id FROM blank_vals WHERE NULLIF(s, '') IS NULL ORDER BY id"),
    ('x_isnull_nchar', "SELECT id FROM blank_vals WHERE ISNULL(n, N'') = N'' ORDER BY id"),
    ('q2_int_from_big_decimal', 'DECLARE @i int = (SELECT MAX(unit_price) * 10000 FROM products); SELECT @i AS i FROM orders WHERE order_id = 1001'),
    ('q2_bigint_from_big_decimal', 'DECLARE @i bigint = (SELECT MAX(unit_price) * 1e15 FROM products); SELECT @i AS i FROM orders WHERE order_id = 1001'),
    ('q1_nvarchar_into_varchar_eq', 'DECLARE @n varchar(100) = (SELECT name FROM products WHERE product_id = 7); SELECT product_id FROM products WHERE name = @n ORDER BY product_id'),
    ('q1_nvarchar_into_varchar_value', 'DECLARE @n varchar(100) = (SELECT name FROM products WHERE product_id = 11); SELECT @n AS n FROM orders WHERE order_id = 1001'),
    ('q1_nliteral_into_varchar', "DECLARE @n varchar(20) = N'后视镜'; SELECT @n AS n FROM orders WHERE order_id = 1001"),
    ('n6_date_from_text_query', 'DECLARE @d date = (SELECT MAX(order_no) FROM orders); SELECT @d AS d FROM orders WHERE order_id = 1001'),
    ('bit_text_true', "DECLARE @b bit = 'TRUE'; SELECT order_id FROM orders WHERE @b = 1 AND order_id < 1003 ORDER BY order_id"),
    ('bit_text_one', "DECLARE @b bit = '1'; SELECT order_id FROM orders WHERE @b = 1 AND order_id < 1003 ORDER BY order_id"),
    ('money_blank', "DECLARE @m money = ''; SELECT @m AS m FROM orders WHERE order_id = 1001"),
    ('real_var', 'DECLARE @r real = (SELECT MAX(rating) / 3 FROM products); SELECT @r AS r FROM orders WHERE order_id = 1001'),
    ('d1_sub_sub_value', 'DECLARE @min int = (SELECT MIN(qty_on_hand) FROM products); DECLARE @total int = (SELECT SUM(qty_on_hand) FROM products WHERE qty_on_hand > @min AND qty_on_hand < 2000); SELECT @total AS t FROM orders WHERE order_id = 1001'),
    ('d1_sub_sub_where', 'DECLARE @min int = (SELECT MIN(qty_on_hand) FROM products); DECLARE @total int = (SELECT SUM(qty_on_hand) FROM products WHERE qty_on_hand > @min AND qty_on_hand < 2000); SELECT product_id FROM products WHERE qty_on_hand * 10 < @total ORDER BY product_id'),
    ('d1_sub_sub_tinyint', 'DECLARE @min int = (SELECT MIN(qty_on_hand) FROM products); DECLARE @t tinyint = (SELECT MAX(qty_on_hand) FROM products WHERE qty_on_hand > @min AND qty_on_hand < 200); SELECT @t AS t FROM orders WHERE order_id = 1001'),
    ('d1_sub_sub_smallint_count', 'DECLARE @min int = (SELECT MIN(qty_on_hand) FROM products); DECLARE @c smallint = (SELECT COUNT(*) FROM products WHERE qty_on_hand > @min); SELECT product_id FROM products WHERE product_id <= @c ORDER BY product_id'),
    ('d1_bit_exists_false', 'DECLARE @min int = (SELECT MIN(qty_on_hand) FROM products); DECLARE @has bit = CASE WHEN EXISTS (SELECT 1 FROM products WHERE qty_on_hand < @min) THEN 1 ELSE 0 END; SELECT @has AS h FROM orders WHERE order_id = 1001'),
    ('d1_bit_exists_where', 'DECLARE @min int = (SELECT MIN(qty_on_hand) FROM products); DECLARE @has bit = CASE WHEN EXISTS (SELECT 1 FROM products WHERE qty_on_hand > @min) THEN 1 ELSE 0 END; SELECT order_id FROM orders WHERE @has = 1 AND order_id < 1004 ORDER BY order_id'),
    ('d1_copy_dec_tiny_small', 'DECLARE @a decimal(10,2) = (SELECT AVG(unit_price) FROM products WHERE unit_price < 20); DECLARE @t tinyint = @a; DECLARE @s smallint = @t; SELECT @a AS a, @t AS t, @s AS s FROM orders WHERE order_id = 1001'),
    ('d1_copy_tiny_small_query', 'DECLARE @t tinyint = (SELECT MAX(qty_on_hand) FROM products WHERE qty_on_hand < 200); DECLARE @s smallint = @t; SELECT @s AS s FROM orders WHERE order_id = 1001'),
    ('d1_copy_tiny_small_where', 'DECLARE @t tinyint = (SELECT MAX(qty_on_hand) FROM products WHERE qty_on_hand < 10); DECLARE @s smallint = @t; SELECT product_id FROM products WHERE qty_on_hand = @s ORDER BY product_id'),
    ('d1_copy_dec_tiny_overflow', 'DECLARE @a decimal(10,2) = (SELECT AVG(unit_price) FROM products WHERE unit_price > 1000); DECLARE @t tinyint = @a; SELECT @t AS t FROM orders WHERE order_id = 1001'),
    ('d1_bit_from_avg', 'DECLARE @avg decimal(10,2) = (SELECT AVG(unit_price) FROM products WHERE unit_price < 20); DECLARE @b bit = @avg; SELECT @b AS b FROM orders WHERE order_id = 1001'),
    ('d1_bit_from_avg_zero', 'DECLARE @avg decimal(10,2) = (SELECT AVG(unit_price) FROM products WHERE unit_price = 0); DECLARE @b bit = @avg; SELECT @b AS b FROM orders WHERE order_id = 1001'),
    ('d1_bit_from_avg_null', 'DECLARE @avg decimal(10,2) = (SELECT AVG(unit_price) FROM products WHERE unit_price > 9000000); DECLARE @b bit = @avg; SELECT @b AS b FROM orders WHERE order_id = 1001'),
    ('d1_three_chain_where', 'DECLARE @min int = (SELECT MIN(qty_on_hand) FROM products WHERE qty_on_hand > 0); DECLARE @next int = (SELECT MIN(qty_on_hand) FROM products WHERE qty_on_hand > @min); DECLARE @t tinyint = @next; SELECT product_id FROM products WHERE qty_on_hand = @t ORDER BY product_id'),
    ('d2_nullif_int0', "DECLARE @n int = 0; SELECT product_id FROM products WHERE NULLIF(@n, '') IS NULL ORDER BY product_id"),
    ('d2_nullif_int5', "DECLARE @n int = 5; SELECT product_id FROM products WHERE NULLIF(@n, '') IS NULL ORDER BY product_id"),
    ('d2_isnull_nullif_int0', "DECLARE @n int = 0; SELECT product_id FROM products WHERE qty_on_hand = ISNULL(NULLIF(@n, ''), qty_on_hand) ORDER BY product_id"),
    ('d2_isnull_nullif_int7', "DECLARE @n int = 7; SELECT product_id FROM products WHERE qty_on_hand = ISNULL(NULLIF(@n, ''), qty_on_hand) ORDER BY product_id"),
    ('d2_isnull_null_int_eq', "DECLARE @n int; SELECT product_id FROM products WHERE (ISNULL(@n, '') = '' OR qty_on_hand = @n) ORDER BY product_id"),
    ('d2_isnull_int3_eq', "DECLARE @n int = 3; SELECT product_id FROM products WHERE (ISNULL(@n, '') = '' OR qty_on_hand = @n) ORDER BY product_id"),
    ('d2_isnull_5', "SELECT product_id, ISNULL(5, '') AS v FROM products WHERE product_id < 3 ORDER BY product_id"),
    ('d2_isnull_cast_null_int', "SELECT product_id, ISNULL(CAST(NULL AS int), '') AS v FROM products WHERE product_id < 3 ORDER BY product_id"),
    ('d2_isnull_cast_null_date', "SELECT product_id, ISNULL(CAST(NULL AS date), '') AS v FROM products WHERE product_id < 3 ORDER BY product_id"),
    ('d2_isnull_null_date_eq', "DECLARE @d date; SELECT product_id FROM products WHERE ISNULL(@d, '') = '' ORDER BY product_id"),
    ('d2_case_null_date', "DECLARE @d date; SELECT product_id, CASE @d WHEN '' THEN 'blank' ELSE 'other' END AS x FROM products WHERE product_id < 3 ORDER BY product_id"),
    ('d2_case_date_1900', "DECLARE @d date = '1900-01-01'; SELECT product_id, CASE @d WHEN '' THEN 'blank' ELSE 'other' END AS x FROM products WHERE product_id < 3 ORDER BY product_id"),
    ('d2_in_cast_null_int', "SELECT product_id FROM products WHERE CAST(NULL AS int) IN ('', 1) ORDER BY product_id"),
    ('d2_not_in_cast_null_int', "SELECT product_id FROM products WHERE NOT (CAST(NULL AS int) IN ('', 1)) ORDER BY product_id"),
    ('d2_between_cast_null_int', "SELECT product_id FROM products WHERE CAST(NULL AS int) BETWEEN '' AND 1 ORDER BY product_id"),
    ('d2_in_int0', "DECLARE @n int = 0; SELECT product_id FROM products WHERE @n IN ('', 1) AND product_id < 4 ORDER BY product_id"),
    ('d2_between_int0', "DECLARE @n int = 0; SELECT product_id FROM products WHERE @n BETWEEN '' AND 1 AND product_id < 4 ORDER BY product_id"),
    ('d2_nullif_cast_null_int', "SELECT product_id FROM products WHERE NULLIF(CAST(NULL AS int), '') IS NULL AND product_id < 4 ORDER BY product_id"),
    ('d2_nullif_money0', "DECLARE @m money = 0; SELECT product_id FROM products WHERE NULLIF(@m, '') IS NULL AND product_id < 4 ORDER BY product_id"),
    ('d2_nullif_bit0', "DECLARE @b bit = 0; SELECT product_id FROM products WHERE NULLIF(@b, '') IS NULL AND product_id < 4 ORDER BY product_id"),
    ('d2_nullif_decimal0', "DECLARE @p decimal(12,2) = 0; SELECT product_id FROM products WHERE ISNULL(NULLIF(@p, ''), 99) = 99 AND product_id < 4 ORDER BY product_id"),
    ('d2_isnull_lit_null_eq', "SELECT product_id FROM products WHERE ISNULL(NULL, '') = '' AND product_id < 4 ORDER BY product_id"),
    ('d2_coalesce_int_null', "DECLARE @n int; SELECT product_id, COALESCE(@n, '') AS v FROM products WHERE product_id < 3 ORDER BY product_id"),
    ('tr_avg_avg_int_into_smallint', 'DECLARE @i smallint = (SELECT AVG(qty_on_hand) FROM products WHERE qty_on_hand BETWEEN 0 AND 10); SELECT @i AS i FROM orders WHERE order_id = 1001'),
    ('tr_avg_avg_bigint_into_bigint', 'DECLARE @i bigint = (SELECT AVG(big_qty) FROM order_lines); SELECT @i AS i FROM orders WHERE order_id = 1001'),
    ('tr_avg_sum_div_into_int', 'DECLARE @i int = (SELECT SUM(qty_on_hand) / COUNT(*) FROM products WHERE qty_on_hand BETWEEN 0 AND 10); SELECT @i AS i FROM orders WHERE order_id = 1001'),
    ('tr_avg_int_div_into_int', 'DECLARE @i int = (SELECT MAX(qty_on_hand) / 2 FROM products WHERE qty_on_hand BETWEEN 0 AND 10); SELECT product_id FROM products WHERE qty_on_hand = @i ORDER BY product_id'),
    ('tr_avg_int_col_div_lit_var', 'DECLARE @a int = 7; DECLARE @i int = @a / 2; SELECT product_id FROM products WHERE qty_on_hand = @i ORDER BY product_id'),
    ('tr_family_money_avg_money', 'DECLARE @m money = (SELECT AVG(total_amount) FROM orders); SELECT @m AS m FROM orders WHERE order_id = 1001'),
    ('tr_family_smallmoney_avg_money', 'DECLARE @m smallmoney = (SELECT AVG(total_amount) FROM orders WHERE total_amount < 1000); SELECT @m AS m FROM orders WHERE order_id = 1001'),
    ('tr_family_decimal_avg_decimal', 'DECLARE @d decimal(12,2) = (SELECT AVG(unit_price) FROM products); SELECT @d AS d FROM orders WHERE order_id = 1001'),
    ('tr_family_float_avg_int', 'DECLARE @f float = (SELECT AVG(qty_on_hand) FROM products WHERE qty_on_hand BETWEEN 0 AND 10); SELECT @f AS f FROM orders WHERE order_id = 1001'),
    ('tr_family_int_avg_case', 'DECLARE @i int = (SELECT AVG(CASE WHEN qty_on_hand > 0 THEN qty_on_hand ELSE 0 END) FROM products WHERE qty_on_hand BETWEEN 0 AND 10); SELECT @i AS i FROM orders WHERE order_id = 1001'),
    ('tr_family_int_avg_plus', 'DECLARE @i int = (SELECT AVG(qty_on_hand) + 1 FROM products WHERE qty_on_hand BETWEEN 0 AND 10); SELECT @i AS i FROM orders WHERE order_id = 1001'),
    ('tr_family_int_avg_mul', 'DECLARE @i int = (SELECT AVG(qty_on_hand) * 2 FROM products WHERE qty_on_hand BETWEEN 0 AND 10); SELECT @i AS i FROM orders WHERE order_id = 1001'),
    ('tr_family_int_from_int_var_avg', 'DECLARE @a int = (SELECT AVG(qty_on_hand) FROM products WHERE qty_on_hand BETWEEN 0 AND 10); DECLARE @b int = @a * 2; SELECT @b AS b FROM orders WHERE order_id = 1001'),
    ('tr_family_bit_avg_int', 'DECLARE @b bit = (SELECT AVG(qty_on_hand) FROM products WHERE qty_on_hand BETWEEN 0 AND 1); SELECT @b AS b FROM orders WHERE order_id = 1001'),
    ('tr_family_varchar_avg_int', 'DECLARE @s varchar(20) = (SELECT AVG(qty_on_hand) FROM products WHERE qty_on_hand BETWEEN 0 AND 10); SELECT @s AS s FROM orders WHERE order_id = 1001'),
    ('tr_family_int_select_avg_where_col', 'DECLARE @i int; SELECT @i = AVG(qty) FROM order_lines WHERE order_id = 1001; SELECT @i AS i FROM orders WHERE order_id = 1001'),
    # the D5 inputs below that return a random value compare it with itself, so that the SQL Server reference is stable;
    # the smallint guard input reads only rows in the smallint range (2147483647 gives Msg 220 when NEWID() picks it)
    ('tr_probe_d5_rand_twice', 'DECLARE @r float = RAND(); SELECT CASE WHEN @r = @r THEN 1 ELSE 0 END AS same FROM orders WHERE order_id = 1001'),
    ('tr_probe_d5_rand_once', 'DECLARE @r float = RAND(); SELECT CASE WHEN @r < 1 THEN 1 ELSE 0 END AS a FROM orders WHERE order_id = 1001'),
    # pinned with a WHERE: SQL Server gives one value whatever row NEWID() picks
    ('tr_probe_d5_newid_sub_once', 'DECLARE @s int = (SELECT TOP 1 qty_on_hand FROM products WHERE qty_on_hand = 3 ORDER BY NEWID()); SELECT @s AS s FROM orders WHERE order_id = 1001'),
    ('tr_probe_d5_newid_sub_twice', 'DECLARE @s int = (SELECT TOP 1 qty_on_hand FROM products ORDER BY NEWID()); SELECT CASE WHEN COALESCE(@s, -1) = COALESCE(@s, -1) THEN 1 ELSE 0 END AS same FROM orders WHERE order_id = 1001'),
    ('tr_probe_d5_newid_sub_guard', 'DECLARE @s smallint = (SELECT TOP 1 qty_on_hand FROM products WHERE qty_on_hand <= 1000 ORDER BY NEWID()); SELECT CASE WHEN @s BETWEEN -5 AND 1000 THEN 1 ELSE 0 END AS ok FROM orders WHERE order_id = 1001'),
    ('tr_probe_d5_rand_copy_twice', 'DECLARE @r float = (SELECT RAND()); DECLARE @q float = @r; SELECT CASE WHEN @q = @r THEN 1 ELSE 0 END AS same FROM orders WHERE order_id = 1001'),
    ('tr_probe_d5_rand_where', 'DECLARE @r float = (SELECT MAX(rating) * RAND() FROM products); SELECT product_id FROM products WHERE rating > @r OR rating <= @r ORDER BY product_id'),
    ('tr_probe_d5_newid_var_twice', 'DECLARE @g uniqueidentifier = NEWID(); SELECT CASE WHEN @g = @g THEN 1 ELSE 0 END AS same FROM orders WHERE order_id = 1001'),
    ('tr_probe_d5_crypt_twice', 'DECLARE @r int = (SELECT CHECKSUM(NEWID())); SELECT CASE WHEN @r = @r THEN 1 ELSE 0 END AS same FROM orders WHERE order_id = 1001'),
    ('tr_probe_d5_rand_seed_twice', 'DECLARE @r float = RAND(7); SELECT @r AS a, @r AS b FROM orders WHERE order_id = 1001'),
    ('tr_probe_d8_bit_text_1', "DECLARE @b bit = '1'; SELECT @b AS b FROM orders WHERE order_id = 1001"),
    ('tr_probe_d8_bit_text_0', "DECLARE @b bit = '0'; SELECT @b AS b FROM orders WHERE order_id = 1001"),
    ('tr_probe_d8_bit_text_2', "DECLARE @b bit = '2'; SELECT @b AS b FROM orders WHERE order_id = 1001"),
    ('tr_probe_d8_bit_text_sp1', "DECLARE @b bit = ' 1 '; SELECT @b AS b FROM orders WHERE order_id = 1001"),
    ('tr_probe_d8_bit_text_m1', "DECLARE @b bit = '-1'; SELECT @b AS b FROM orders WHERE order_id = 1001"),
    ('tr_probe_d8_bit_text_1p5', "DECLARE @b bit = '1.5'; SELECT @b AS b FROM orders WHERE order_id = 1001"),
    ('tr_probe_d8_bit_text_yes', "DECLARE @b bit = 'yes'; SELECT @b AS b FROM orders WHERE order_id = 1001"),
    ('tr_probe_d10_money_lit_blank', "SELECT order_id FROM orders WHERE $2.5 = '' ORDER BY order_id"),
    ('tr_probe_chain_5_guarded', 'DECLARE @a decimal(10,2) = (SELECT AVG(unit_price) FROM products WHERE unit_price < 20); DECLARE @b tinyint = @a; DECLARE @c smallint = @b; DECLARE @d tinyint = @c; DECLARE @e smallint = @d; DECLARE @f tinyint = @e; SELECT @f AS f FROM orders WHERE order_id = 1001'),
    ('tr_probe_chain_4_guarded', 'DECLARE @a decimal(10,2) = (SELECT AVG(unit_price) FROM products WHERE unit_price < 20); DECLARE @b tinyint = @a; DECLARE @c smallint = @b; DECLARE @d tinyint = @c; DECLARE @e smallint = @d; SELECT @e AS e FROM orders WHERE order_id = 1001'),
    ('tr_probe_chain_3_sub', 'DECLARE @a int = (SELECT MIN(qty_on_hand) FROM products); DECLARE @b int = (SELECT MIN(qty_on_hand) FROM products WHERE qty_on_hand > @a); DECLARE @c int = (SELECT MIN(qty_on_hand) FROM products WHERE qty_on_hand > @b); DECLARE @d int = (SELECT MIN(qty_on_hand) FROM products WHERE qty_on_hand > @c); SELECT @d AS d FROM orders WHERE order_id = 1001'),
    ('tr_probe_l06_bigint_lit_blank', "SELECT order_id FROM orders WHERE 3000000000 = '' ORDER BY order_id"),
    ('tr_probe_l06_neg_lit_blank', "SELECT order_id FROM orders WHERE -1 < '' AND order_id < 1003 ORDER BY order_id"),
    ('tr_chain_chain_2_links', 'DECLARE @v0 money = (SELECT MAX(total_amount) FROM orders WHERE total_amount < 100); DECLARE @v1 smallint = @v0; DECLARE @v2 smallmoney = @v1; SELECT @v2 AS v FROM orders WHERE order_id = 1001'),
    ('tr_chain_chain_3_links', 'DECLARE @v0 money = (SELECT MAX(total_amount) FROM orders WHERE total_amount < 100); DECLARE @v1 smallint = @v0; DECLARE @v2 smallmoney = @v1; DECLARE @v3 smallint = @v2; SELECT @v3 AS v FROM orders WHERE order_id = 1001'),
    ('tr_chain_chain_4_links', 'DECLARE @v0 money = (SELECT MAX(total_amount) FROM orders WHERE total_amount < 100); DECLARE @v1 smallint = @v0; DECLARE @v2 smallmoney = @v1; DECLARE @v3 smallint = @v2; DECLARE @v4 smallmoney = @v3; SELECT @v4 AS v FROM orders WHERE order_id = 1001'),
    ('tr_chain_chain_5_links', 'DECLARE @v0 money = (SELECT MAX(total_amount) FROM orders WHERE total_amount < 100); DECLARE @v1 smallint = @v0; DECLARE @v2 smallmoney = @v1; DECLARE @v3 smallint = @v2; DECLARE @v4 smallmoney = @v3; DECLARE @v5 smallint = @v4; SELECT @v5 AS v FROM orders WHERE order_id = 1001'),
    ('tr_chain_chain_6_links', 'DECLARE @v0 money = (SELECT MAX(total_amount) FROM orders WHERE total_amount < 100); DECLARE @v1 smallint = @v0; DECLARE @v2 smallmoney = @v1; DECLARE @v3 smallint = @v2; DECLARE @v4 smallmoney = @v3; DECLARE @v5 smallint = @v4; DECLARE @v6 smallmoney = @v5; SELECT @v6 AS v FROM orders WHERE order_id = 1001'),
    ('tr_chain_chain_7_links', 'DECLARE @v0 money = (SELECT MAX(total_amount) FROM orders WHERE total_amount < 100); DECLARE @v1 smallint = @v0; DECLARE @v2 smallmoney = @v1; DECLARE @v3 smallint = @v2; DECLARE @v4 smallmoney = @v3; DECLARE @v5 smallint = @v4; DECLARE @v6 smallmoney = @v5; DECLARE @v7 smallint = @v6; SELECT @v7 AS v FROM orders WHERE order_id = 1001'),
    ('tr_chain_chain_8_links', 'DECLARE @v0 money = (SELECT MAX(total_amount) FROM orders WHERE total_amount < 100); DECLARE @v1 smallint = @v0; DECLARE @v2 smallmoney = @v1; DECLARE @v3 smallint = @v2; DECLARE @v4 smallmoney = @v3; DECLARE @v5 smallint = @v4; DECLARE @v6 smallmoney = @v5; DECLARE @v7 smallint = @v6; DECLARE @v8 smallmoney = @v7; SELECT @v8 AS v FROM orders WHERE order_id = 1001'),
    ('tr_chain_chain_9_links', 'DECLARE @v0 money = (SELECT MAX(total_amount) FROM orders WHERE total_amount < 100); DECLARE @v1 smallint = @v0; DECLARE @v2 smallmoney = @v1; DECLARE @v3 smallint = @v2; DECLARE @v4 smallmoney = @v3; DECLARE @v5 smallint = @v4; DECLARE @v6 smallmoney = @v5; DECLARE @v7 smallint = @v6; DECLARE @v8 smallmoney = @v7; DECLARE @v9 smallint = @v8; SELECT @v9 AS v FROM orders WHERE order_id = 1001'),
]

ADAPTED_INPUTS = [
    # an optional filter, IN / NOT IN, a date variable from a query
    ("optional_blank", "DECLARE @f varchar(10) = ''; SELECT id FROM blank_vals WHERE (@f = '' OR s = @f) "
                                      "ORDER BY id"),
    ("optional_x", "DECLARE @f varchar(10) = 'x'; SELECT id FROM blank_vals WHERE (@f = '' OR s = @f) "
                                  "ORDER BY id"),
    ("optional_spaces", "DECLARE @f varchar(10) = '   '; SELECT id FROM blank_vals WHERE (@f = '' OR s = "
                                       "@f) ORDER BY id"),
    ("optional_null_default", "DECLARE @f varchar(10); SELECT id FROM blank_vals WHERE (@f IS NULL OR @f "
                                             "= '' OR s = @f) ORDER BY id"),
    ("optional_neq", "DECLARE @f varchar(10) = 'x'; SELECT id FROM blank_vals WHERE (@f <> '' AND s = @f) "
                                    "OR @f = '' ORDER BY id"),
    ("in_blank", "SELECT id FROM blank_vals WHERE s IN ('', 'x') ORDER BY id", {"postgres": {"skip": T02}}),
    ("declare_date", "DECLARE @d date = (SELECT MAX(order_date) FROM orders WHERE order_id < 1004); "
                                    "SELECT order_id FROM orders WHERE order_date >= @d ORDER BY order_id"),
    ("set_date", "DECLARE @d date; SET @d = (SELECT MAX(order_date) FROM orders WHERE order_id < 1004); "
                                "SELECT order_id FROM orders WHERE order_date >= @d ORDER BY order_id"),
    ("select_date", "DECLARE @d date; SELECT @d = MAX(order_date) FROM orders WHERE order_id < 1004; "
                                   "SELECT order_id FROM orders WHERE order_date >= @d ORDER BY order_id"),
    # an SSMS preamble without semicolons: the options are set back at the end (the SQL Server connection is shared)
    ("ssms_preamble", "SET NOCOUNT ON\nSET STATISTICS IO ON\nSET ANSI_WARNINGS OFF\nSELECT id, s FROM "
                                     "blank_vals WHERE id <= 3 ORDER BY id\nSET STATISTICS IO OFF\nSET ANSI_WARNINGS ON"),
    ("ssms_preamble_time", "SET NOCOUNT ON\nSET STATISTICS IO ON\nSET STATISTICS TIME ON\nSET "
                                          "ANSI_WARNINGS OFF\nSET ARITHABORT ON\nSELECT COUNT(*) AS n FROM blank_vals\n"
                                          "SET STATISTICS IO OFF\nSET STATISTICS TIME OFF\nSET ANSI_WARNINGS ON"),
    # join hints
    ("merge_join", "SELECT a.id, b.s FROM blank_vals a INNER MERGE JOIN blank_vals b ON b.id = a.id "
                                  "WHERE a.id < 4 ORDER BY a.id"),
    ("hash_join", "SELECT a.id, b.id AS bid FROM blank_vals a LEFT HASH JOIN blank_vals b ON b.id = a.id "
                                 "+ 2 ORDER BY a.id"),
    # statements on lines without semicolons
    ("batch", "DECLARE @n int = 2\nDECLARE @c varchar(10) = 'x'\nSET NOCOUNT ON\nSELECT TOP (@n) id FROM "
                             "blank_vals WHERE s = @c ORDER BY id"),
    ("select_lines", "SET NOCOUNT ON\nSELECT id\nFROM blank_vals\nWHERE id = 2"),
    ("set_union", "DECLARE @a int\nSET @a = 1\nSELECT id FROM blank_vals WHERE id = @a\nUNION\nSELECT id "
                                 "FROM blank_vals WHERE id = 4"),
    ("comment_line", "DECLARE @n int = 4\n-- the order\nSELECT s FROM blank_vals WHERE id = @n"),
    ("two_selects", "SELECT id FROM blank_vals WHERE id = 1\nSELECT id FROM blank_vals WHERE id = 2",
     {"oracle": {"refuse": "R01"}, "postgres": {"refuse": "R01"}}),
    ("friction_f1_top_variable", "DECLARE @n int = 3\nSET NOCOUNT ON\nSELECT TOP (@n) s FROM blank_vals "
                                            "WHERE s IS NOT NULL ORDER BY id"),
    ("friction_f1_top_two", "DECLARE @n int = 2\nSET NOCOUNT ON\nSELECT TOP (@n) id, s FROM blank_vals ORDER "
                                       "BY id"),
    ("friction_f1_set_select", "SET NOCOUNT ON\nSELECT s FROM blank_vals WHERE id = 3"),
    ("friction_f1_declare_set", "DECLARE @id int\nSET @id = 2\nSELECT s FROM blank_vals WHERE id = @id"),
    ("friction_f1_union_lines", "SET NOCOUNT ON\nSELECT s FROM blank_vals WHERE id = 3\nUNION\nSELECT s FROM "
                                           "blank_vals WHERE id = 4"),
    ("friction_f1_varchar_variable", "DECLARE @s varchar(20) = 'x'\nSET NOCOUNT ON\nSELECT id FROM blank_vals "
                                                "WHERE s = @s"),
    ("friction_f1_go_line", "SET NOCOUNT ON\nGO\nSELECT s FROM blank_vals WHERE id = 3"),
    # SQL Server needs ';' before WITH (Msg 319); splits a WITH after a complete statement on purpose
    ("friction_f1_with_after_set", "SET NOCOUNT ON\nWITH c AS (SELECT id FROM blank_vals WHERE id < 3)\n"
                                              "SELECT id FROM c ORDER BY id",
     {t: {"known": "by_design", "known_rows": [["1"], ["2"]]} for t in ("oracle", "postgres")}),
    # friction F2 (blank idioms on a text column), friction-pg-catalogued
    ("friction_f2_trim_blank", "SELECT id FROM blank_vals WHERE LTRIM(RTRIM(s)) = '' ORDER BY id"),
    ("friction_f2_isnull_blank", "SELECT id FROM blank_vals WHERE ISNULL(s, '') = '' ORDER BY id",
     {"postgres": {"skip": T02}}),
    ("friction_f2_trim_blank_customers", "SELECT customer_id FROM customers WHERE LTRIM(RTRIM(name)) = '' "
                                                    "ORDER BY customer_id",
     {"oracle": {"warnings": ["W01"], "known": "empty_vs_null", "known_rows": []}, "postgres": {}}),
    ("friction_f2_isnull_blank_customers", "SELECT customer_id FROM customers WHERE ISNULL(name, '') = '' "
                                                      "ORDER BY customer_id"),
    ("friction_pg_gt_blank", "SELECT id FROM blank_vals WHERE s > '' ORDER BY id"),
    ("friction_pg_eq_blank", "SELECT id FROM blank_vals WHERE s = '' ORDER BY id",
     {"oracle": {"warnings": ["W01"]}, "postgres": {"skip": "T02 (P4): PostgreSQL compares trailing blanks; the L06 "
                                                            "text cell keeps the comparison"}}),
    # friction F3 (N'..' in CASE), on the fixture and without a catalogue
    ("friction_f3_nchar_case", "SELECT id, CASE WHEN s IS NULL THEN N'—' WHEN s = N'x' THEN "
                                          "N'Ébène' ELSE s END AS k FROM blank_vals ORDER BY id"),
    ("friction_f3_nchar_case_cjk", "SELECT id, CASE WHEN s IS NULL THEN N'中文' ELSE s END AS k FROM "
                                              "blank_vals ORDER BY id"),
    ("friction_f3_nchar_case_no_catalogue", "SELECT TOP 3 s, CASE WHEN s LIKE N'x%' THEN N'starts with x' "
                                                       "ELSE s END AS k FROM blank_vals ORDER BY s",
     {"oracle": {"warnings": ["W19"]}, "postgres": {"warnings": ["W19"]}, "schema": "none"}),
    # the V01 inputs (fr_orders -> blank_vals and orders)
    ("v01_probe_varchar5_decimal", "DECLARE @s varchar(5) = 3.5; SELECT @s AS v FROM orders WHERE order_id = "
                                              "1001"),
    ("v01_probe_varchar2_decimal", "DECLARE @s varchar(2) = 3.5; SELECT @s AS v FROM orders WHERE order_id = "
                                              "1001", R25),
    ("v01_probe_varchar3_cut", "DECLARE @s varchar(3) = 'ABCDEF'; SELECT @s AS v FROM orders WHERE order_id = "
                                          "1001"),
    ("v01_probe_int_negative", "DECLARE @n int = -7.9; SELECT @n AS v FROM orders WHERE order_id = 1001"),
    ("v01_probe_int_sqrt", "DECLARE @n int = SQRT(15); SELECT @n AS v FROM orders WHERE order_id = 1001"),
    ("v01_probe_int_avg_decimal", "DECLARE @n int = (SELECT AVG(id * 1.5) FROM blank_vals); SELECT @n AS v "
                                             "FROM orders WHERE order_id = 1001"),
    ("v01_probe_int_select_avg_decimal", "DECLARE @n int; SELECT @n = AVG(id * 1.5) FROM blank_vals; SELECT "
                                                    "@n AS v FROM orders WHERE order_id = 1001"),
    ("v01_probe_varchar1_set", "DECLARE @s varchar(1); SET @s = (SELECT MIN(s) FROM blank_vals WHERE id = 3); "
                                          "SELECT id FROM blank_vals WHERE s = @s ORDER BY id"),
    ("v01_probe_date_from_datetime", "DECLARE @e datetime = '2024-02-29 08:00:00'; DECLARE @d date = @e; "
                                                "SELECT order_id FROM orders WHERE order_date >= @d AND order_id < 1004 "
                                                "ORDER BY order_id"),
    ("v01_probe_decimal_half", "DECLARE @m decimal(5,1) = 2.25; SELECT @m AS v FROM orders WHERE order_id = "
                                          "1001"),
    ("v01_probe_decimal_query", "DECLARE @m decimal(5,1) = (SELECT MIN(id) * 2.25 FROM blank_vals); SELECT @m "
                                           "AS v FROM orders WHERE order_id = 1001"),
    ("v01_probe_decimal_select", "DECLARE @m decimal(5,1); SELECT @m = MIN(id) * 2.25 FROM blank_vals; SELECT "
                                            "@m AS v FROM orders WHERE order_id = 1001"),
    ("v01_probe_money_third", "DECLARE @m money = (SELECT MIN(id) / 3.0 FROM blank_vals); SELECT @m AS v FROM "
                                         "orders WHERE order_id = 1001"),
    ("v01_probe_tinyint_300", "DECLARE @t tinyint = 300; SELECT @t AS v FROM orders WHERE order_id = 1001",
     R25),
    ("v01_probe_int_from_text", "DECLARE @n int = (SELECT MIN(s) FROM blank_vals WHERE id = 3); SELECT @n AS v "
                                           "FROM orders WHERE order_id = 1001", R25),
    ("v01_probe_bit_max", "DECLARE @b bit = (SELECT MAX(id) FROM blank_vals); SELECT @b AS v FROM orders "
                                     "WHERE order_id = 1001"),
    ("v01_rows_decimal_where", "DECLARE @m decimal(5,1) = (SELECT MIN(id) * 2.25 FROM blank_vals); SELECT id "
                                          "FROM blank_vals WHERE id * 1.15 > @m ORDER BY id"),
    ("v01_rows_decimal_select_where", "DECLARE @m decimal(5,1); SELECT @m = MIN(id) * 2.25 FROM blank_vals; "
                                                 "SELECT id FROM blank_vals WHERE id * 1.15 > @m ORDER BY id"),
    ("v01_rows_money_where", "DECLARE @m money = (SELECT MIN(id) / 3.0 FROM blank_vals); SELECT id FROM "
                                        "blank_vals WHERE id / 3.0 <= @m ORDER BY id"),
    ("v01_rows_bit_count", "DECLARE @b bit = (SELECT COUNT(*) FROM blank_vals WHERE s = 'x'); SELECT id FROM "
                                      "blank_vals WHERE @b = 1 ORDER BY id"),
    ("v01_rows_decimal_literal_where", "DECLARE @m decimal(5,1) = 2.25; SELECT id FROM blank_vals WHERE id * "
                                                  "1.15 > @m ORDER BY id"),
    ("v01_rows_bit_two", "DECLARE @b bit = 2; SELECT id FROM blank_vals WHERE @b = 1 ORDER BY id"),
    # the V01 lanes on the catalogued PostgreSQL table res_partner
    ("v01_pg_decimal_avg", "DECLARE @a decimal(5,1) = (SELECT AVG(qty_on_hand * 1.0) FROM products WHERE "
                                      "qty_on_hand BETWEEN 0 AND 10); SELECT product_id, @a AS a FROM products WHERE "
                                      "product_id = 5"),
    ("v01_pg_bit_count", "DECLARE @b bit = (SELECT COUNT(*) FROM orders WHERE customer_id = 1); SELECT "
                                    "order_id FROM orders WHERE @b = 1 AND order_id < 1003 ORDER BY order_id"),
    ("v01_pg_smalldatetime_query", "DECLARE @s smalldatetime = (SELECT MAX(order_date) FROM orders WHERE "
                                              "order_id = 1002); SELECT order_id FROM orders WHERE order_date >= @s "
                                              "ORDER BY order_id", R25),
    # the order-by-alias inputs
    ("n02_order_alias_column", "SELECT customer_id AS credit_limit FROM customers WHERE customer_id <= 6 ORDER "
                                          "BY credit_limit"),
    ("n02_order_alias_name", "SELECT city AS [Name] FROM customers WHERE customer_id <= 6 ORDER BY name DESC",
     {t: {"skip": CI_TIES} for t in ("oracle", "postgres")}),
    # blocking inputs as reported (complete texts, on the fixture)
    ("audit_s1_swap_alias", "SELECT code AS name, name AS code FROM customers WHERE customer_id <= 3 ORDER BY "
                                       "name"),
    ("audit_s3_assign_not_exists", "DECLARE @v int = 7; SELECT @v = 5 WHERE NOT EXISTS (SELECT 1 FROM "
                                              "products); SELECT product_id FROM products WHERE qty_on_hand = @v ORDER BY "
                                              "product_id"),
    ("audit_o3_cte_level", "WITH c AS (SELECT order_id AS [Level] FROM orders WHERE order_id < 1004) SELECT "
                                      "level FROM c ORDER BY level"),
    ("audit_o3_derived_space", "SELECT [Unit Price] FROM (SELECT order_id AS [unit price] FROM orders WHERE "
                                          "order_id < 1004) d ORDER BY [Unit Price]"),
    # TOP .. PERCENT and TOP .. WITH TIES: Q02 and Q03 of P4 translate them (the core alone refuses them, R25)
    ("audit_o5_top_percent", "SELECT TOP (2) PERCENT order_id FROM orders ORDER BY order_id"),
    ("audit_n_amount_alias", "SELECT unit_price * qty_on_hand AS amount, name FROM products WHERE "
                                        "qty_on_hand BETWEEN 0 AND 200 ORDER BY amount, product_id"),
    ("audit_n6_count_no_from", "DECLARE @v int = 7; SELECT @v = COUNT(*); SELECT COUNT(*) AS n, @v AS v FROM "
                                          "products", R25),
    ("audit_s9_date_time_text", "DECLARE @d date = '2024-03-31 13:45'; SELECT order_id FROM orders WHERE "
                                           "due_date >= @d AND order_id < 1006 ORDER BY order_id"),
    ("audit_s11_inner_blank", "DECLARE @i int = '12 3'; SELECT @i AS i FROM orders WHERE order_id = 1001", R25),
    ("audit_n5_with_ties", "SELECT TOP 5 WITH TIES qty_on_hand FROM products ORDER BY qty_on_hand"),
    # PostgreSQL keeps 6 fraction digits (carried: pg_precision)
    ("audit_n8_datetime2_nine", "DECLARE @d datetime2 = '2024-01-31 10:00:00.123456789'; SELECT @d AS d FROM "
                                           "orders WHERE order_id = 1001",
     {"postgres": {"known": "pg_precision", "known_rows": [["2024-01-31 10:00:00.123457"]]}}),
    ("audit_n_int_avg_decimal", "DECLARE @n int = (SELECT AVG(unit_price) FROM products); SELECT @n AS n FROM "
                                           "orders WHERE order_id = 1001"),
    # blocking inputs (a variable in SELECT @x = .. FROM .. WHERE .. @y)
    ("audit_b1_top_where_variable", "DECLARE @id int = 1001; DECLARE @cust int; SELECT TOP 1 @cust = "
                                               "customer_id FROM orders WHERE order_id >= @id ORDER BY order_id; SELECT "
                                               "@cust AS c FROM orders WHERE order_id = 1001"),
    # The WHERE keeps the SUM in the int range (all lines overflow it: Msg 8115 was the reference)
    ("audit_b1_select_expr_variable", "DECLARE @k int = 2; DECLARE @t int; SELECT @t = SUM(qty) * @k FROM "
                                                 "order_lines WHERE order_id < 1010; SELECT @t AS t FROM orders WHERE "
                                                 "order_id = 1001"),
    ("audit_b1_unique_key_variable", "DECLARE @id int = 1001; DECLARE @cust int; SELECT @cust = customer_id "
                                                "FROM orders WHERE order_id = @id; SELECT @cust AS c FROM orders WHERE "
                                                "order_id = 1001"),
    # blocking inputs (AVG(int) into an int; the SELECT assignment)
    ("audit_m_b1_avg_lines", "DECLARE @avg int = (SELECT AVG(qty) FROM order_lines WHERE order_id = 1007); "
                                        "SELECT line_no FROM order_lines WHERE order_id = 1007 AND qty >= @avg ORDER BY "
                                        "line_no"),
    ("audit_m_b1_avg_tinyint", "DECLARE @a tinyint = (SELECT AVG(qty_on_hand) FROM products WHERE qty_on_hand "
                                          "BETWEEN 0 AND 200); SELECT @a AS a FROM orders WHERE order_id = 1001"),
    ("audit_m_b1_avg_times_two", "DECLARE @a int = (SELECT AVG(qty_on_hand) * 2 FROM products WHERE "
                                            "qty_on_hand BETWEEN 0 AND 10); SELECT @a AS a FROM orders WHERE order_id = "
                                            "1001"),
    ("audit_m_b1_round_avg", "DECLARE @a int = (SELECT ROUND(AVG(qty), 0) FROM order_lines WHERE order_id = "
                                        "1007); SELECT @a AS a FROM orders WHERE order_id = 1001"),
    ("audit_m_b1_ceiling_avg", "DECLARE @a int = (SELECT CEILING(AVG(qty)) FROM order_lines WHERE order_id = "
                                          "1007); SELECT @a AS a FROM orders WHERE order_id = 1001"),
    ("audit_m_b1_varchar_avg", "DECLARE @a varchar(20) = (SELECT AVG(qty_on_hand) FROM products WHERE "
                                          "qty_on_hand BETWEEN 0 AND 200); SELECT @a AS a FROM orders WHERE order_id = "
                                          "1001"),
    ("audit_m_b2_where_variable", "DECLARE @a int = 5; DECLARE @b int; SELECT @b = COUNT(*) FROM products "
                                             "WHERE qty_on_hand > @a; SELECT @b AS b FROM orders WHERE order_id = 1001"),
    ("audit_m_b2_expr_variable", "DECLARE @a int = 5; DECLARE @b int; SELECT @b = qty_on_hand + @a FROM "
                                            "products WHERE product_id = 7; SELECT @b AS b FROM orders WHERE order_id = "
                                            "1001"),
    ("audit_m_b2_select_chain", "DECLARE @a int; DECLARE @b int; SELECT @a = MIN(qty_on_hand) FROM products; "
                                           "SELECT @b = COUNT(*) FROM products WHERE qty_on_hand > @a; SELECT @a AS a, "
                                           "@b AS b FROM orders WHERE order_id = 1001"),
    ("audit_m_fa_money_int", "DECLARE @m money = (SELECT SUM(total_amount) FROM orders WHERE order_id < 1010); "
                                        "DECLARE @n int = @m / 100; SELECT @n AS n FROM orders WHERE order_id = 1001"),
    ("audit_m_fa_five_links", "DECLARE @m money = (SELECT SUM(total_amount) FROM orders WHERE order_id < "
                                         "1004); DECLARE @i int = @m; DECLARE @s smallint = @i; DECLARE @t tinyint = @s; "
                                         "DECLARE @b bit = @t; SELECT @i AS i, @s AS s, @t AS t, @b AS b FROM orders "
                                         "WHERE order_id = 1001"),
]

SCHEMAS_INPUTS = [
    # an N'..' value of a variable over the link LEMIM2 (WE8ISO8859P1)
    ("d4_nchar_variable_link", "DECLARE @n nvarchar(20) = N'€'; SELECT COUNT(*) AS n FROM "
                                          "LEMIM2.ZUTA.TOAD_PLAN_TABLE a WHERE a.STATEMENT_ID = @n"),
    ("d4_nchar_variable_link_ascii", "DECLARE @n nvarchar(20) = N'abc'; SELECT COUNT(*) AS n FROM "
                                                "LEMIM2.ZUTA.TOAD_PLAN_TABLE a WHERE a.STATEMENT_ID = @n"),
    ("d4_nchar_variable_link_keep", "DECLARE @n nvarchar(20) = N'abc'; SELECT COUNT(*) AS n FROM "
                                               "LEMIM2.ZUTA.TOAD_PLAN_TABLE a WHERE a.STATEMENT_ID = @n",
     {"options": {"charset": "WE8MSWIN1252", "nchar_keep": True}}),
    ("d4_varchar_variable_link", "DECLARE @n varchar(20) = N'€'; SELECT COUNT(*) AS n FROM "
                                            "LEMIM2.ZUTA.TOAD_PLAN_TABLE a WHERE a.STATEMENT_ID = @n"),
    ("d4_nchar_variable_link_chain", "DECLARE @a nvarchar(20) = N'€'; DECLARE @b nvarchar(20) = @a; "
                                                "SELECT COUNT(*) AS n FROM LEMIM2.ZUTA.TOAD_PLAN_TABLE a WHERE "
                                                "a.STATEMENT_ID = @b"),
]

# the expectation of a fixture input that is not "equal rows on both targets" (decided from the tables of tsql.py and
# tsql_literals.py and the SQL Server 2022 reference; see the why of each case)
FIXTURE_EXPECT = {
    # a random value used twice, a bare RAND, the guard or a copy that the target would compute again
    "tr_probe_d5_rand_twice": R25, "tr_probe_d5_rand_once": R25, "tr_probe_d5_newid_sub_twice": R25,
    "tr_probe_d5_newid_sub_guard": R25, "tr_probe_d5_rand_copy_twice": R25, "tr_probe_d5_rand_where": R25,
    "tr_probe_d5_newid_var_twice": R25,  # a uniqueidentifier variable is not translated
    "tr_probe_d5_crypt_twice": {"oracle": {"refuse": "R34"}, "postgres": {"refuse": "R34"}},
    "tr_probe_d5_rand_seed_twice": {"oracle": {"refuse": "R35"}, "postgres": {"refuse": "R35"}},
    # SQL Server raises Msg 245 for these bit texts
    "tr_probe_d8_bit_text_1p5": R25, "tr_probe_d8_bit_text_yes": R25,
    # '' against a decimal (also a number literal out of the int range, which is numeric): SQL Server Msg 8114
    "tr_probe_l06_bigint_lit_blank": R25, "d2_dec_lit_eq": R25, "c_decimal_case": R25,
    "d2_nullif_decimal0": R25,
    # a date variable from a text value: SQL Server reads the text with its DATEFORMAT (NEW-6)
    "n6_date_from_text_query": R25,
    # an AVG of an integer value into a decimal, money or float variable, a plain AVG, an AVG of money (P2)
    "x_avg_int_into_decimal": SKIP_P2_AVG, "x_avg_int_plain": SKIP_P2_AVG,
    "avg_int_into_money_value": SKIP_P2_AVG, "tr_family_float_avg_int": SKIP_P2_AVG,
    "tr_family_money_avg_money": {t: {"skip": P2_MONEY} for t in ("oracle", "postgres")},
    "tr_family_smallmoney_avg_money": {t: {"skip": P2_MONEY} for t in ("oracle", "postgres")},
    # SQL Server raises an int overflow for qty_on_hand * 10 (2147483647 * 10); Oracle NUMBER does not (P2)
    "d1_sub_sub_where": {"oracle": {"skip": INT_OPERATOR_OVERFLOW}},
    # SQL Server sums AVG(big_qty) in bigint and raises Msg 8115; the target sums in NUMBER / numeric (P2)
    "tr_avg_avg_bigint_into_bigint": {t: {"skip": P2_AGG_OVERFLOW} for t in ("oracle", "postgres")},
    # NEWID() is UUID() on Oracle until P2
    "d5_newid_once_oracle": {"oracle": {"skip": P2_NEWID}}, "tr_probe_d5_newid_sub_once": {"oracle": {"skip": P2_NEWID}},
    # PostgreSQL compares trailing blanks and case
    "c_text_case": {"postgres": {"skip": T02}}, "x_isnull_nchar": {"postgres": {"skip": T02}},
    "x_not_in_blank": {"postgres": {"skip": T02}}, "x_nullif_blank": {"postgres": {"skip": T02}},
    "c_status_case": {t: {"skip": T04} for t in ("oracle", "postgres")},
    "m_select_assign": {t: {"skip": T04} for t in ("oracle", "postgres")},
    "n1_varchar_paid": {t: {"skip": T04} for t in ("oracle", "postgres")},
    # design decision: an nvarchar value in a varchar variable keeps its characters here;
    # SQL Server writes '?' for the characters outside code page 1252 (the README of P7 states it)
    "q1_nliteral_into_varchar": {t: {"known": "nvarchar_in_varchar", "known_rows": [["\u540e\u89c6\u955c"]]}
                                     for t in ("oracle", "postgres")},
    "q1_nvarchar_into_varchar_eq": {t: {"known": "nvarchar_in_varchar", "known_rows": [["7"]]}
                                        for t in ("oracle", "postgres")},
    "q1_nvarchar_into_varchar_value": {t: {"known": "nvarchar_in_varchar",
                                               "known_rows": [["Side Mirror \u540e\u89c6\u955c"]]}
                                           for t in ("oracle", "postgres")},
    # carried: a real variable is double precision here (sqlglot reads real as float)
    "real_var": {t: {"known": "real_as_double", "known_rows": [["1.66666667"]]} for t in ("oracle", "postgres")},
}
