"""Static checks of group gs (no engine, no database).
"""

import sys


def _flat(sql):
    return " ".join((sql or "").split())


DEFAULT_CASES = (
    ("CREATE TABLE t_d1 (id int, a int DEFAULT 2.7)", "TRUNC(2.7)", "TRUNC(2.7)"),
    ("CREATE TABLE t_d5 (id int, a int DEFAULT -2.7)", "TRUNC(-2.7)", "TRUNC(-2.7)"),
    ("CREATE TABLE t_d22 (id int, a int DEFAULT (1 + 1.5))", "TRUNC(( 1 + 1.5 ))", "TRUNC(( 1 + 1.5 ))"),
    ("ALTER TABLE w_edge ADD CONSTRAINT df_x DEFAULT 2.7 FOR e_int", "TRUNC(2.7)", "TRUNC(2.7)"),
    ("CREATE TABLE t_d12 (id int, a datetime DEFAULT '2024-01-02')", "DATE '2024-01-02'",
     "TIMESTAMP '2024-01-02 00:00:00'"),
)
DEFAULT_KEPT = (
    ("CREATE TABLE t_d6 (id int, a int DEFAULT 0)", "DEFAULT 0"),
    ("CREATE TABLE t_d9 (id int, a varchar(10) DEFAULT 'abc')", "DEFAULT 'abc'"),
    ("CREATE TABLE t_d13 (id int, a bit DEFAULT 1)", "DEFAULT"),
    ("ALTER TABLE t_alt ADD CONSTRAINT df_alt_v DEFAULT 'x' FOR v", "DEFAULT 'x'"),
)
DEFAULT_REFUSED = (
    ("CREATE TABLE t_x3 (id int, f float DEFAULT (1E308 * 10))", "oracle", "Msg 8115"),
    ("CREATE TABLE t_x9 (id int, f float DEFAULT (1E0 / 0))", "oracle", "Msg 8134"),
    ("CREATE TABLE t_x8 (id int, f float DEFAULT (SQRT(-1E0)))", "oracle", "Msg 3623"),
    ("CREATE TABLE t_d24 (id int, a int DEFAULT 2147483648)", "oracle", "Msg 8115"),
    ("CREATE TABLE t_d16 (id int, a tinyint DEFAULT 300)", "oracle", "Msg 220"),
    ("CREATE TABLE t_s1 (id int, a smallint DEFAULT 40000)", "oracle", "Msg 220"),
)


def default_conversion(env):
    """SQL Server converts a DEFAULT value to the column type at each INSERT that
    uses it (measured: ``int DEFAULT 2.7`` stores 2 and ``-2.7`` stores -2, through an INSERT that leaves the column
    out, ``DEFAULT VALUES`` and ``ADD CONSTRAINT .. DEFAULT .. FOR``; ``datetime DEFAULT '2024-01-02'`` stores the
    date; ``smallint DEFAULT 40000`` and ``tinyint DEFAULT 300`` raise Msg 220, ``int DEFAULT 2147483648`` Msg 8115).
    Each DEFAULT gets the conversion of the conversion point (``default_conversion``); a DEFAULT that needs no
    conversion keeps its text; a constant DEFAULT that raises in SQL Server is refused on Oracle, which evaluates it
    when it makes the table (SQL Server raises only at an INSERT that uses it); a DEFAULT of a column whose type the
    catalogue does not give is refused."""
    for text, ora, pg in DEFAULT_CASES:
        for target, needle in (("oracle", ora), ("postgres", pg)):
            result = env.translate(text, target, mode="write")
            sql = _flat(result.sql) if result.ok else ""
            env.check("%s: %s converts the DEFAULT to the column type" % (target, text[:60]),
                      result.ok and needle in sql, result.refusal or sql)
    for text, needle in DEFAULT_KEPT:
        for target in ("oracle", "postgres"):
            result = env.translate(text, target, mode="write")
            sql = _flat(result.sql) if result.ok else ""
            env.check("%s: %s keeps its DEFAULT" % (target, text[:60]), result.ok and needle in sql
                      and "CAST(" not in sql.split("DEFAULT", 1)[-1], result.refusal or sql)
    for text, target, needle in DEFAULT_REFUSED:
        result = env.translate(text, target, mode="write")
        env.check("%s: %s is refused (%s)" % (target, text[:60], needle), not result.ok and needle in "%s %s" % (
            result.refusal.id, result.refusal.message), result.refusal or result.sql)
    result = env.translate("CREATE TABLE t_x14 (id int, f float DEFAULT (1E0 / 3))", "oracle", mode="write")
    env.check("oracle: a constant float DEFAULT that raises nothing translates", result.ok, result.refusal)


def _seeded(env):
    path = str(env.tool_dir)
    if path not in sys.path:
        sys.path.insert(0, path)
    from tsql_translator import tsql_convert
    return tsql_convert, tsql_convert.install({c.key: c for c in tsql_convert.seed_conversions()})


TRY_RANGE_CASES = (
    ("SELECT TRY_CAST(e_flt AS decimal(10,2)) AS v FROM w_edge", "99999999.99999999"),
    ("SELECT TRY_CAST(e_flt AS money) AS v FROM w_edge", "9999999999999998"),
    ("SELECT TRY_CAST(e_flt AS smallmoney) AS v FROM w_edge", "9999999999999998"),
    ("SELECT TRY_CAST(e_flt AS decimal(38,0)) AS v FROM w_edge", "1E+38"),
)


def try_range_first(env):
    """With the seed table (the committed table refuses these keys until step 5),
    TRY_CAST of a float to decimal, money or smallmoney tests the range on the binary source before it builds the
    exact decimal (``_binary_range_first``). Measured on SQL Server: TRY_CAST of 1E40, 1.7976931348623157E308,
    3.4028234663852886E38 and 1E130 to decimal(10,2), money, smallmoney, decimal(38,0) and decimal(38,20) is NULL;
    the exact decimal in NUMERIC(38, s) raised a numeric field overflow on PostgreSQL and ORA-01438 or ORA-01426
    (POWER(2, n) past the NUMBER range) on Oracle before the range test."""
    tsql_convert, before = _seeded(env)
    try:
        for text, bound in TRY_RANGE_CASES:
            for target in ("oracle", "postgres"):
                result = env.translate(text, target)
                sql = _flat(result.sql) if result.ok else ""
                head = sql.split("THEN", 1)[0]
                env.check("%s: %s tests ABS(value) <= %s first" % (target, text[:50], bound), result.ok
                          and "<= %s" % bound in head and "POWER" not in head, result.refusal or sql[:300])
    finally:
        tsql_convert.install(before)


REAL_LITERALS = (
    ("SELECT CAST(1E-50 AS real) AS v", "0"),
    ("SELECT TRY_CAST(-1E-50 AS real) AS v", "0"),
    ("SELECT CAST(7E-46 AS real) AS v", "0"),
)


def real_literal_underflow(env):
    """With the seed table: a float literal whose real is 0 although it is not
    0 folds to 0 (measured on SQL Server: CAST(1E-50 AS real), TRY_CAST(-1E-50 AS real) and CAST(7E-46 AS real) are
    0; the PostgreSQL CAST of the double raised its underflow). A literal whose real is a subnormal keeps the CAST
    (CAST(1E-45 AS real) is 1.401298464324817E-45 on SQL Server and both targets)."""
    tsql_convert, before = _seeded(env)
    try:
        for text, folded in REAL_LITERALS:
            result = env.translate(text, "postgres")
            sql = _flat(result.sql) if result.ok else ""
            env.check("postgres: %s folds to %s" % (text, folded), result.ok and "1E-50" not in sql and "7E-46" not in
                      sql and "UNDERFLOW" not in sql.upper(), result.refusal or sql)
        result = env.translate("SELECT CAST(1E-45 AS real) AS v", "postgres")
        env.check("postgres: CAST(1E-45 AS real) keeps the CAST of its subnormal", result.ok and "1E-45" in
                  _flat(result.sql), result.refusal or result.sql)
    finally:
        tsql_convert.install(before)


def bit_finalizer(env):
    """A bit source of CAST and TRY_CAST to decimal goes through the finalizer
    (measured on SQL Server: TRY_CAST(CAST(1 AS bit) AS decimal(1,1)) is NULL, TRY_CAST(is_active AS
    decimal(1,1)) is NULL for 1, TRY_CAST(CAST(0 AS bit) AS decimal(1,1)) is 0.0, CAST(CAST(1 AS bit) AS
    decimal(1,1)) raises Msg 8115; the PostgreSQL CAST raised a numeric field overflow). No TRY_CAST or TRY_CONVERT
    reaches the Oracle generator (Oracle 19c has neither): with the seed table the Oracle translation of the bit form
    has none, and the final cast check refuses one (``final_cast_check``)."""
    result = env.translate("SELECT TRY_CAST(is_active AS decimal(1,1)) AS v FROM customers", "postgres")
    sql = _flat(result.sql) if result.ok else ""
    env.check("postgres: TRY_CAST(is_active AS decimal(1,1)) reads the range of the plan", result.ok and
              sql.startswith("SELECT CASE WHEN ABS("), result.refusal or sql)
    tsql_convert, before = _seeded(env)
    try:
        for text in ("SELECT TRY_CAST(is_active AS decimal(1,1)) AS v FROM customers",
                     "SELECT TRY_CAST(is_active AS decimal(5,2)) AS v FROM customers",
                     "SELECT TRY_CONVERT(decimal(5,2), is_active) AS v FROM customers"):
            result = env.translate(text, "oracle")
            sql = _flat(result.sql) if result.ok else ""
            env.check("oracle (seed table): %s has no TRY_CAST" % text[:60], result.ok and "TRY_" not in sql.upper(),
                      result.refusal or sql)
    finally:
        tsql_convert.install(before)
    from tsql_translator import tsql
    from tsql_translator import tsql_expr
    from sqlglot import exp
    rc = tsql.Context(target="oracle", mode="read", schema=None, options=tsql.Options())
    seen = []
    state = type("RC", (), {"oracle": True, "postgres": False, "data": {},
                            "refuse": lambda self, rid, node=None, detail=None, **kw: seen.append((rid, detail))})()
    tree = exp.select(exp.TryCast(this=exp.column("x"), to=exp.DataType.build("NUMBER(5, 2)", dialect="oracle")))
    tsql_expr.final_cast_check(tree, state)
    env.check("final_cast_check refuses a TRY_CAST on Oracle", any(r == "R25" and "TRY_CAST or TRY_CONVERT reached the Oracle generator" in (d or "")
                                                                for r, d in seen), seen or rc)


def real_write_entry(env):
    """The PostgreSQL "assign" entry of float to real was native with no evidence
    (``UPDATE w_edge SET e_real = e_flt * 1E-300``: SQL Server stores 0, PostgreSQL raised its underflow). Float to
    real is a pair of the bounds cut (``_bounds_pair``): with the required cells its CAST and TRY_CAST entries are
    certified by them, and each entry of another syntax class is refused until its own evidence is complete; the
    committed table refuses the write entry on both targets."""
    path = str(env.tool_dir / "tools")
    if path not in sys.path:
        sys.path.insert(0, path)
    from tsql_translator import tsql_convert
    import tsql_read_cast_matrix as matrix
    env.check("generator: float to real is a pair of the bounds cut", matrix._bounds_pair("float", "real", tsql_convert)
              and not matrix._bounds_pair("real", "real", tsql_convert))
    entry = tsql_convert.lookup("float", "real", "postgres", "write", "assign", shape="expression")
    env.check("table: the PostgreSQL write entry of float to real is certified from the write set", entry is not None
              and entry.recipe == "x00_float_cast" and matrix.required_mark(entry)[0] == "certified", entry)
    for target in ("oracle", "postgres"):
        result = env.translate("UPDATE w_edge SET e_real = e_flt * 2", target, mode="write")
        env.check("%s: a float written into a real column has the Msg 232 range guard of the finalizer" % target,
                  result.ok and "3.4028235677973366E38" in _flat(result.sql), result.refusal or result.sql)


KIND_REFUSED = (
    ("SELECT SUBSTRING(name, 2E0, 2) FROM customers", "Msg 8116"),
    ("SELECT SUBSTRING(name, 2, CAST(2 AS money)) FROM customers", "Msg 8116"),
    ("SELECT STUFF(name, 2E0, 1, 'X') FROM customers", "Msg 8116"),
    ("SELECT STUFF(name, 2, is_active, 'X') FROM customers", "Msg 8116"),
    ("SELECT CHARINDEX('a', name, 2E0) FROM customers", "Msg 8116"),
    ("SELECT DATEADD(day, is_active, created_at) FROM customers", "Msg 8116"),
    ("SELECT ROUND(credit_limit, is_active) FROM customers", "Msg 8116"),
    ("SELECT STR(credit_limit, 10, 3E0) FROM customers", "Msg 8116"),
    ("SELECT STR(credit_limit, 10.0) FROM customers", "Msg 8116"),
    ("SELECT NTILE(2E0) OVER (ORDER BY customer_id) FROM customers", "Msg 4116"),
    ("SELECT NTILE(2.0) OVER (ORDER BY customer_id) FROM customers", "Msg 4116"),
    ("SELECT TOP (CAST(1 AS bit)) customer_id FROM customers", "Msg 1060"),
    ("SELECT customer_id FROM customers ORDER BY customer_id OFFSET 1E0 ROWS", "Msg 10743"),
    ("SELECT customer_id FROM customers ORDER BY customer_id OFFSET 0 ROWS FETCH NEXT 2.0 ROWS ONLY", "Msg 1060"),
    ("SELECT customer_id FROM customers ORDER BY 1E0", "Msg 408"),
    ("SELECT customer_id FROM customers ORDER BY 'a'", "Msg 408"),
    ("SELECT customer_id, COUNT(*) FROM customers GROUP BY customer_id, 1", "Msg 164"),
    ("SELECT ROW_NUMBER() OVER (ORDER BY 1) FROM customers", "Msg 5308"),
    ("SELECT ROW_NUMBER() OVER (ORDER BY 1E0) FROM customers", "Msg 5309"),
    ("SELECT SUM(customer_id) OVER (ORDER BY customer_id ROWS BETWEEN 1E0 PRECEDING AND CURRENT ROW) FROM customers",
     "Msg 102"),
    ("SELECT is_active % is_active FROM customers", "Msg 402"),
)
KIND_ACCEPTED = (
    "SELECT SUBSTRING(name, 2.0, 2) FROM customers",
    "SELECT STUFF(name, 2.0, 1, 'X') FROM customers",
    "SELECT CHARINDEX('a', name, 2.7) FROM customers",
    "SELECT DATEADD(day, 1.5E0, created_at) FROM customers",
    "SELECT customer_id FROM customers ORDER BY 1",
    "SELECT ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) FROM customers",
    "SELECT SUM(customer_id) OVER (PARTITION BY 1 ORDER BY customer_id) FROM customers",
    "SELECT is_active % 2 FROM customers",
    "SELECT LEFT(name, 2E0) FROM customers",
    "DECLARE @a int = 2; SELECT TOP 2 product_id, COUNT(*) OVER (ORDER BY @a) AS n FROM products ORDER BY product_id",
    "DECLARE @a int = 2; SELECT product_id FROM products ORDER BY @a",
)


def argument_kind_errors(env):
    """Finish, sibling rows bitform-05, bitform-15, FLOATARG-04, FLOATARG-07, FLOATARG-12, MISS-04, FN-07,
    FN-09, SIB-06 and SIB-08 (``_argument_kind_errors``; each refused form raises its message on SQL Server 2022
    with a bit, float, real, money or decimal value as listed, where both targets returned rows; each accepted form
    returns rows on SQL Server)."""
    for text, number in KIND_REFUSED:
        for target in ("oracle", "postgres"):
            result = env.translate(text, target)
            env.check("%s: %s is refused (%s)" % (target, text[:70], number), not result.ok and number in
                      result.refusal.message, result.refusal or result.sql)
    for text in KIND_ACCEPTED:
        for target in ("oracle", "postgres"):
            result = env.translate(text, target)
            env.check("%s: %s is not refused for its argument kind" % (target, text[:70]), result.ok or not any(
                m in result.refusal.message for m in ("Msg 8116", "Msg 4116", "Msg 408", "Msg 164", "Msg 530",
                                                      "Msg 102", "Msg 402")), result.refusal)


PARAMETER_CASES = (
    ("SELECT LEFT('abc', 2E0) AS v", "postgres", "ELSE CAST(2 AS INT) END"),
    ("SELECT DATEFROMPARTS(2020.7E0, 1, 1) AS v", "oracle", "TO_CHAR(CAST(2020 AS NUMBER(10)), 'FM0000')"),
    ("SELECT DATEFROMPARTS(2020.7E0, 1, 1) AS v", "postgres",
     "MAKE_DATE(CAST(2020 AS INT), 1, 1)"),
    ("SELECT CHAR(65.7E0) AS v", "postgres", "CHR( CASE WHEN CAST(65 AS INT) BETWEEN 0 AND 127"),
    ("SELECT customer_id, LAG(customer_id, 1.7E0) OVER (ORDER BY customer_id) AS v FROM customers", "postgres",
     "LAG(customer_id, 1)"),
    ("SELECT ROUND(5.678, 1.7E0) AS v", "postgres", "ROUND(CAST(5.678 AS DECIMAL), CAST(1 AS INT))"),
    ("SELECT CHOOSE(is_active, 'a', 'b') FROM customers", "postgres", "CAST(is_active AS INT)"),
    ("SELECT SQRT(is_active) FROM customers", "postgres", "SQRT(CAST(CAST(is_active AS INT) AS DOUBLE PRECISION))"),
    ("SELECT EXP(unit_price) AS v FROM order_lines", "oracle", "EXP(TO_BINARY_DOUBLE(UNIT_PRICE))"),
    ("SELECT EXP(unit_price) AS v FROM order_lines", "postgres", "EXP(CAST(unit_price AS DOUBLE PRECISION))"),
    ("SELECT EXP(300) AS v", "oracle", "EXP(TO_BINARY_DOUBLE(300))"),
)


def int_float_parameters(env):
    """Finish, sibling rows FLOATARG-07, FN-07, FN-09, FN-12, MISS-04, bitform-04, bitform-15, missed-01,
    FX-11 and MX-01 (``int_parameter_casts``): SQL Server converts a bit, float, decimal or money value of an int
    parameter to int, and a bit, int, decimal or money value of a float
    function to float (EXP(300) is 1.9424263952412558E130, EXP(unit_price) and SIN(unit_price) give the binary64
    bits; PostgreSQL had no form of these functions for a double or a boolean, Oracle rounded a FROMPARTS part and
    computed EXP in NUMBER)."""
    for text, target, needle in PARAMETER_CASES:
        result = env.translate(text, target)
        sql = _flat(result.sql) if result.ok else ""
        env.check("%s: %s has %s" % (target, text[:60], needle), result.ok and needle.upper() in sql.upper(),
                  result.refusal or sql[:300])


def log_forms(env):
    """Finish, FLOATARG-05 and FLOATARG-06: Oracle LOG10 of exactly 1 is 0 (the NUMBER sum left -6E-38;
    SQL Server gives 0, measured for 1E0, a float variable 1, the int 1 and rating / rating), and a LOG10 or a
    LOG(x, b) written into a column keeps its slot mark (``keep_slot``; the coverage check refused 'an INSERT value
    for column e_flt' on both targets). A bit argument of LOG10 is converted to float (PostgreSQL had no boolean
    form)."""
    result = env.translate("SELECT LOG10(e_flt) AS v FROM w_edge", "oracle")
    sql = _flat(result.sql) if result.ok else ""
    env.check("oracle: LOG10(x) is 0 for x = 1", result.ok and "WHEN E_FLT = 1 THEN 0" in sql, result.refusal or sql)
    for text in ("INSERT INTO w_edge (id, e_flt) VALUES (916, LOG10(100E0))",
                 "INSERT INTO w_edge (id, e_flt) SELECT 917, LOG(rating, 2) FROM products",
                 "INSERT INTO w_edge (id, e_flt) VALUES (918, LOG(1000, 10))"):
        for target in ("oracle", "postgres"):
            result = env.translate(text, target, mode="write")
            env.check("%s: %s translates" % (target, text[:60]), result.ok, result.refusal)
    result = env.translate("SELECT LOG10(is_active) FROM customers", "postgres")
    env.check("postgres: LOG10 of a bit takes its float", result.ok and "DOUBLE PRECISION" in _flat(result.sql),
              result.refusal or result.sql)


def stdev_sums(env):
    """One bounded check: STDEV, STDEVP, VAR and VARP of a float on
    PostgreSQL are the SQL Server formula over SUM and COUNT (``_stdev_sums``: 44 aggregates of 11 value sets, also
    one value, a NULL and 1E10 + 1, + 2, + 3, give the SQL Server bits on both targets; the native STDDEV_SAMP and
    VAR_SAMP of PostgreSQL differed for 27 of 36). Oracle keeps STDDEV_SAMP and VAR_SAMP (the SQL Server bits for
    all 44). A value that is new at each evaluation keeps the native aggregate; DISTINCT is R25
   
    (``pg_underflow_tree``)."""
    result = env.translate("SELECT STDEV(rating) AS v FROM products", "postgres")
    sql = _flat(result.sql) if result.ok else ""
    env.check("postgres: STDEV(float) is the SUM and COUNT formula", result.ok and "CASE WHEN COUNT(rating) > 1 THEN "
              "SQRT( CASE WHEN ( SUM( ( rating * CASE WHEN LN(NULLIF(ABS(rating), 0)) + LN(NULLIF(ABS(rating), 0)) <"
              in sql and "/ COUNT(rating) ) < 0 THEN 0" in sql, result.refusal or sql)
    result = env.translate("SELECT VARP(rating) AS v FROM products", "postgres")
    sql = _flat(result.sql) if result.ok else ""
    env.check("postgres: VARP(float) divides by COUNT and is NULL for no row", result.ok and
              "CASE WHEN COUNT(rating) > 0 THEN" in sql and "/ COUNT(rating) END END" in sql, result.refusal or sql)
    result = env.translate("SELECT STDEV(rating) AS v FROM products", "oracle")
    env.check("oracle: STDEV(float) keeps STDDEV_SAMP", result.ok and "STDDEV_SAMP(RATING)" in result.sql,
              result.refusal or result.sql)


CHECKS = [default_conversion, try_range_first, real_literal_underflow, bit_finalizer, real_write_entry,
          argument_kind_errors, int_float_parameters, log_forms, stdev_sums]
