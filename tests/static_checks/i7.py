"""Static checks of the constants that SQL Server rejects or folds: GROUP BY keys, bit, int and float DEFAULT values,
the third argument of ROUND, the range of a real, and the offset type of LAG. No engine, no database.
"""

from .helpers import refused, sql_of

GROUP_REFUSED = (
    ("DECLARE @a int = 1; SELECT customer_id, COUNT(*) AS n FROM customers GROUP BY customer_id, @a", "Msg 164"),
    ("DECLARE @a varchar(5) = 'x'; SELECT customer_id, COUNT(*) AS n FROM customers GROUP BY customer_id, @a",
     "Msg 164"),
    ("DECLARE @a int; SELECT customer_id, COUNT(*) AS n FROM customers GROUP BY customer_id, @a", "Msg 164"),
    ("DECLARE @a int = 1; SELECT COUNT(*) AS n FROM customers GROUP BY @a", "Msg 164"),
    ("DECLARE @a int = 1; SELECT customer_id, COUNT(*) AS n FROM customers GROUP BY customer_id, @a + 1", "Msg 164"),
    ("SELECT customer_id, COUNT(*) AS n FROM customers GROUP BY customer_id, 1 + 1", "Msg 164"),
    ("SELECT customer_id, COUNT(*) AS n FROM customers GROUP BY customer_id, NULL", "Msg 164"),
    ("SELECT COUNT(*) AS n FROM customers GROUP BY NULL", "Msg 164"),
    ("SELECT customer_id, COUNT(*) AS n FROM customers GROUP BY customer_id, CAST(NULL AS int)", "Msg 164"),
    ("SELECT customer_id, COUNT(*) AS n FROM customers GROUP BY customer_id, GETDATE()", "Msg 164"),
    ("SELECT customer_id, COUNT(*) AS n FROM customers GROUP BY ROLLUP(customer_id, NULL)", "Msg 164"),
    ("SELECT customer_id, COUNT(*) AS n FROM customers GROUP BY customer_id, (SELECT 1)", "Msg 144"),
    ("SELECT c.customer_id, (SELECT COUNT(*) FROM orders o WHERE o.customer_id = c.customer_id "
     "GROUP BY c.customer_id) AS n FROM customers c", "Msg 164"),
    ("SELECT c.customer_id, a.n FROM customers c CROSS APPLY (SELECT COUNT(*) AS n FROM orders o "
     "WHERE o.customer_id = c.customer_id GROUP BY c.customer_id) a", "Msg 164"),
)
GROUP_QUERY_VARIABLE = ("DECLARE @k tinyint = (SELECT MIN(qty) FROM order_lines WHERE order_id = 1007); SELECT "
                        "MIN(order_id) AS o FROM order_lines WHERE order_id < 1008 GROUP BY order_id + @k ORDER BY o")
GROUP_KEPT = (
    "DECLARE @a int = 1; SELECT customer_id, COUNT(*) AS n FROM customers GROUP BY customer_id, customer_id + @a",
    "SELECT customer_id, COUNT(*) AS n FROM customers GROUP BY GROUPING SETS ((customer_id), ())",
    "SELECT customer_id, COUNT(*) AS n FROM customers GROUP BY customer_id, (customer_id)",
    "SELECT c.customer_id, (SELECT COUNT(*) FROM orders o WHERE o.customer_id = c.customer_id "
    "GROUP BY o.customer_id) AS n FROM customers c",
    "SELECT x.customer_id, COUNT(*) AS n FROM (SELECT customer_id FROM customers) x GROUP BY x.customer_id",
)
ORDER_REFUSED = (
    ("SELECT customer_id, ROW_NUMBER() OVER (ORDER BY NULL) AS n FROM customers", "Msg 5308 or 5309"),
    ("SELECT customer_id, ROW_NUMBER() OVER (ORDER BY CAST(NULL AS int)) AS n FROM customers", "Msg 5308 or 5309"),
    ("SELECT customer_id, ROW_NUMBER() OVER (ORDER BY 1 + 1) AS n FROM customers", "Msg 5308 or 5309"),
    ("SELECT customer_id, ROW_NUMBER() OVER (ORDER BY -1) AS n FROM customers", "Msg 5308 or 5309"),
    ("SELECT customer_id, ROW_NUMBER() OVER (ORDER BY 'a' + 'b') AS n FROM customers", "Msg 5308 or 5309"),
    ("SELECT customer_id, ROW_NUMBER() OVER (ORDER BY ABS(1)) AS n FROM customers", "Msg 5308 or 5309"),
    ("SELECT customer_id, ROW_NUMBER() OVER (ORDER BY COALESCE(NULL, 1)) AS n FROM customers", "Msg 5308 or 5309"),
    ("SELECT customer_id, ROW_NUMBER() OVER (ORDER BY 0x01) AS n FROM customers", "Msg 5308 or 5309"),
    ("SELECT customer_id, ROW_NUMBER() OVER (ORDER BY CASE WHEN 1 = 1 THEN 1 END) AS n FROM customers",
     "Msg 5308 or 5309"),
    ("SELECT STRING_AGG(name, ',') WITHIN GROUP (ORDER BY 1) AS s FROM customers", "Msg 5308"),
    ("SELECT STRING_AGG(name, ',') WITHIN GROUP (ORDER BY NULL) AS s FROM customers", "Msg 5308 or 5309"),
    ("SELECT customer_id FROM customers ORDER BY NULL", "Msg 408"),
    ("SELECT customer_id FROM customers ORDER BY CAST(NULL AS int)", "Msg 408"),
    ("SELECT customer_id FROM customers ORDER BY 1 + 1", "Msg 408"),
    ("SELECT customer_id FROM customers ORDER BY 'a' + 'b'", "Msg 408"),
    ("SELECT customer_id FROM customers ORDER BY IIF(1 = 1, 1, 0)", "Msg 408"),
    ("SELECT customer_id FROM customers ORDER BY -1", "Msg 108"),
    ("SELECT customer_id FROM customers UNION SELECT customer_id FROM customers ORDER BY NULL", "Msg 408"),
)
ORDER_KEPT = (
    "DECLARE @a int = 1; SELECT customer_id, COUNT(*) OVER (ORDER BY @a) AS n FROM customers",
    "DECLARE @a int; SELECT customer_id, ROW_NUMBER() OVER (ORDER BY @a) AS n FROM customers",
    "DECLARE @a int = 1; SELECT customer_id, ROW_NUMBER() OVER (ORDER BY @a + 1) AS n FROM customers",
    "DECLARE @a int = 1; SELECT customer_id FROM customers ORDER BY @a + 1",
    "SELECT customer_id, ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) AS n FROM customers",
    "SELECT customer_id, ROW_NUMBER() OVER (ORDER BY ISNULL(NULL, 1)) AS n FROM customers",
    "SELECT customer_id, ROW_NUMBER() OVER (ORDER BY GETDATE()) AS n FROM customers",
    "SELECT customer_id, COUNT(*) OVER (PARTITION BY NULL) AS n FROM customers",
    "SELECT customer_id, COUNT(*) OVER (PARTITION BY 1) AS n FROM customers",
    "SELECT customer_id FROM customers ORDER BY (SELECT NULL)",
    "SELECT customer_id FROM customers ORDER BY ISNULL(NULL, 1)",
    "SELECT customer_id FROM customers ORDER BY 1",
    "SELECT customer_id FROM customers ORDER BY (1)",
    "SELECT STRING_AGG(name, ',') WITHIN GROUP (ORDER BY name) AS s FROM customers",
)


def constant_keys(env):
    """Every GROUP BY
    expression without a column of the query raises Msg 164 (the value of a variable alone or in @a + 1, NULL,
    CAST(NULL AS int), 1 + 1, GETDATE(), an item of ROLLUP, only columns of an enclosing query, also inside APPLY),
    a subquery Msg 144; PostgreSQL read GROUP BY customer_id, 1 (the value of @a) as a column number. A constant
    expression in the ORDER BY of a window or of WITHIN GROUP raises Msg 5308 or 5309 (NULL, CAST(NULL AS int), 1 +
    1, -1, 'a' + 'b', ABS(1), COALESCE(NULL, 1), 0x01, CASE WHEN 1 = 1 THEN 1 END; WITHIN GROUP (ORDER BY 1) Msg
    5308), and in the ORDER BY of a query Msg 408 (-1: Msg 108); both targets returned rows. The value of a variable
    (OVER (ORDER BY @a), ORDER BY @a + 1), customer_id + @a, (SELECT NULL), ISNULL(NULL, 1), GETDATE(), PARTITION BY
    NULL and the ordinal ORDER BY 1 or (1) are accepted on SQL Server and translate."""
    for text, needle in GROUP_REFUSED + ORDER_REFUSED:
        for target in env.targets:
            result = env.translate(text, target)
            message = result.refusal.message if not result.ok else ""
            env.check("%s: %s is refused (%s)" % (target, text[-70:], needle),
                      not result.ok and result.refusal.id == "R25" and needle in message,
                      message or sql_of(result)[:200])
    for text in GROUP_KEPT + ORDER_KEPT:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s translates" % (target, text[-70:]), result.ok,
                      result.refusal.message[:200] if not result.ok else "")
    result = env.translate(GROUP_QUERY_VARIABLE, "postgres")
    env.check("postgres: GROUP BY order_id + @k with @k from a query translates (the subquery is the value of @k)",
              result.ok, result.refusal.message[:200] if not result.ok else "")
    result = env.translate(GROUP_QUERY_VARIABLE.replace("GROUP BY order_id + @k", "GROUP BY @k"), "postgres")
    env.check("postgres: GROUP BY @k with @k from a query is refused (Msg 164)",
              not result.ok and "Msg 164" in result.refusal.message,
              result.refusal.message[:200] if not result.ok else sql_of(result)[-120:])
    result = env.translate("DECLARE @a int = 2; SELECT customer_id, name FROM customers GROUP BY customer_id, name, "
                           "@a", "postgres")
    env.check("postgres: GROUP BY .., @a (2) is refused, never GROUP BY .., 2 (a column number)",
              refused(result), result.refusal or sql_of(result)[-120:])


BIT_DEFAULTS = (
    ("CREATE TABLE t_g7b1 (id int, a bit DEFAULT 0.4)", "A NUMBER(1) DEFAULT 1 ", "a boolean DEFAULT TRUE"),
    ("CREATE TABLE t_g7b2 (id int, a bit DEFAULT 'true')", "A NUMBER(1) DEFAULT 1 ", "a boolean DEFAULT TRUE"),
    ("CREATE TABLE t_g7b4 (id int, a bit DEFAULT 'false')", "A NUMBER(1) DEFAULT 0 ", "a boolean DEFAULT FALSE"),
    ("CREATE TABLE t_g7b3 (id int, a bit DEFAULT 2)", "A NUMBER(1) DEFAULT 1 ", "a boolean DEFAULT TRUE"),
    ("CREATE TABLE t_g7b5 (id int, a bit DEFAULT -1)", "A NUMBER(1) DEFAULT 1 ", "a boolean DEFAULT TRUE"),
    ("CREATE TABLE t_g7b9 (id int, a bit DEFAULT (1 + 1))", "<> 0 THEN 1 ELSE 0 END", "a boolean DEFAULT TRUE"),
    ("CREATE TABLE t_g7b15 (id int, a bit DEFAULT (0.1 * 3))", "<> 0 THEN 1 ELSE 0 END",
     "a boolean DEFAULT TRUE"),
    ("CREATE TABLE t_g7b12 (id int, a bit DEFAULT ' TRUE ')", "A NUMBER(1) DEFAULT 1 ", "a boolean DEFAULT TRUE"),
    ("CREATE TABLE t_g7b13 (id int, a bit DEFAULT 1)", "A NUMBER(1) DEFAULT 1 ", "a boolean DEFAULT TRUE"),
    ("CREATE TABLE t_g7b14 (id int, a bit DEFAULT 0)", "A NUMBER(1) DEFAULT 0 ", "a boolean DEFAULT FALSE"),
    ("ALTER TABLE w_edge ADD CONSTRAINT df_g7a1 DEFAULT 2 FOR e_bit", "MODIFY (E_BIT DEFAULT 1)",
     "e_bit SET DEFAULT TRUE"),
    ("ALTER TABLE w_edge ADD CONSTRAINT df_g7a2 DEFAULT 'true' FOR e_bit", "MODIFY (E_BIT DEFAULT 1)",
     "e_bit SET DEFAULT TRUE"),
    ("ALTER TABLE w_edge ADD CONSTRAINT df_g7a3 DEFAULT 0.4 FOR e_bit", "MODIFY (E_BIT DEFAULT 1)",
     "e_bit SET DEFAULT TRUE"),
    ("ALTER TABLE t_g7a4 ADD e_nb bit NOT NULL CONSTRAINT df_g7a4 DEFAULT 0.4", "ADD E_NB NUMBER(1) DEFAULT 1 NOT NULL",
     "e_nb boolean DEFAULT TRUE NOT NULL"),
    ("CREATE TABLE t_g7n1 (id int, a int CONSTRAINT df_g7n1 DEFAULT 0)", "A NUMBER(10) DEFAULT 0",
     "a integer CONSTRAINT df_g7n1 DEFAULT 0"),
)


def bit_defaults(env):
    """SQL Server
    stores 1 for ``bit DEFAULT 0.4``, ``2``, ``-1``, ``(1 + 1)``, ``(0.1 * 3)``, ``'true'`` and ``' TRUE '`` and 0
    for ``'false'``, also through ``ADD CONSTRAINT .. DEFAULT .. FOR`` and for the existing rows of ``ADD e_nb bit NOT
    NULL CONSTRAINT df DEFAULT 0.4``; Oracle NUMBER(1) stored 0, raised ORA-02290 (the bit CHECK) or ORA-01722. A
    bit DEFAULT on Oracle gets the X15 value of an INSERT; a text that SQL Server cannot convert is refused (``'abc'``:
    Msg 245 at the INSERT that uses it, ORA-01722 at the CREATE). Oracle has no named DEFAULT (``CONSTRAINT df DEFAULT
    v`` raised ORA-02253): the name goes; PostgreSQL keeps it. PostgreSQL keeps its K01 / K06 booleans."""
    for text, ora, pg in BIT_DEFAULTS:
        for target, needle in (("oracle", ora), ("postgres", pg)):
            result = env.translate(text, target, mode="write")
            sql = sql_of(result).upper() if result.ok and target == "oracle" else sql_of(result)
            env.check("%s: %s gives %s" % (target, text[-60:], needle), result.ok and (
                needle.upper() if target == "oracle" else needle) in sql,
                result.refusal.message[:200] if not result.ok else sql[-200:])
    for target in env.targets:
        result = env.translate("CREATE TABLE t_g7b8 (id int, a bit DEFAULT 'abc')", target, mode="write")
        env.check("%s: the bit DEFAULT 'abc' is refused" % target, not result.ok
                  and "of the bit column a" in result.refusal.message, result.refusal or result.sql)
    result = env.translate("CREATE TABLE t_g7n1 (id int, a int CONSTRAINT df_g7n1 DEFAULT 0)", "oracle", mode="write")
    env.check("oracle: a named DEFAULT loses its name (ORA-02253)", result.ok and "DF_G7N1" not in
              sql_of(result).upper(), sql_of(result) if result.ok else result.refusal.message[:200])


INT_DEFAULT_REFUSED = (
    ("int", "(2147483647 + 1)", "Msg 8115"), ("int", "(2 * 1500000000)", "Msg 8115"),
    ("smallint", "(32767 + 1)", "Msg 220"), ("bigint", "(9223372036854775807 + 1)", "Msg 8115"),
    ("int", "(10 / 0)", "Msg 8134"), ("int", "(7 % 0)", "Msg 8134"), ("int", "(2147483647 + 1 - 1)", "Msg 8115"),
    ("smallint", "(30000 + 30000)", "Msg 220"), ("tinyint", "(200 + 100)", "Msg 220"),
    ("int", "(3000000000 * 1.0)", "Msg 8115"), ("int", "(1.5 / 0)", "Msg 8134"),
    ("bigint", "(2147483647 + 1)", "Msg 8115"), ("bigint", "(2147483647 * 2)", "Msg 8115"),
    ("decimal(5,2)", "(999 + 1)", "Msg 8115"), ("int", "(1000000 * 1000000)", "Msg 8115"),
    ("float", "(2147483647 + 1)", "Msg 8115"), ("int", "((2147483647 + 1) * 0)", "Msg 8115"),
    ("tinyint", "(-1 + 0)", "Msg 220"), ("int", "(-2147483648 / -1)", "Msg 8115"),
    ("float", "((2147483647 + 1) * 1E0)", "Msg 8115"),
)
INT_DEFAULT_KEPT = (
    ("int", "(7 / 2)"), ("int", "(-7 / 2)"), ("int", "(-7 % 3)"), ("int", "(2147483648 - 1)"),
    ("bigint", "(2147483648 * 2)"), ("int", "(-2147483647 - 1)"), ("int", "(- 2147483648)"),
    ("decimal(5,2)", "(1 + 2)"), ("int", "(5 - 7)"), ("bigint", "(9223372036854775807 - 1)"),
    ("int", "(2147483647.5 + 0)"),
)


def int_defaults(env):
    """SQL Server
    computes a constant DEFAULT with its int rules at each INSERT that uses it: an int step outside the int range
    raises Msg 8115 (also into a bigint or float column, also when a later step returns into the range), a
    division or modulo by zero Msg 8134, an integer literal outside the int range is decimal (2147483648 - 1 is
    2147483647; -2147483648 with its sign is int), and the value into the column raises Msg 220 (tinyint,
    smallint) or Msg 8115 (int, bigint, decimal). Oracle stored 2147483648 or raised when it made the table, so the
    DEFAULT is refused there; PostgreSQL raises at the INSERT and keeps it. ALTER TABLE ..
    ADD CONSTRAINT .. DEFAULT .. FOR and ADD of a NOT NULL column with such a DEFAULT are refused too."""
    for column, value, needle in INT_DEFAULT_REFUSED:
        text = "CREATE TABLE t_g7e (id int, a %s DEFAULT %s)" % (column, value)
        result = env.translate(text, "oracle", mode="write")
        env.check("oracle: %s DEFAULT %s is refused (%s)" % (column, value, needle),
                  not result.ok and result.refusal.id == "R25" and needle in result.refusal.message,
                  result.refusal.message[:200] if not result.ok else sql_of(result)[-160:])
        result = env.translate(text, "postgres", mode="write")
        env.check("postgres: %s DEFAULT %s translates (raises at the INSERT)" % (column, value), result.ok,
                  result.refusal.message[:200] if not result.ok else "")
    for column, value in INT_DEFAULT_KEPT:
        text = "CREATE TABLE t_g7e (id int, a %s DEFAULT %s)" % (column, value)
        for target in env.targets:
            result = env.translate(text, target, mode="write")
            env.check("%s: %s DEFAULT %s translates" % (target, column, value), result.ok,
                      result.refusal.message[:200] if not result.ok else "")
    for text in ("ALTER TABLE w_edge ADD CONSTRAINT df_g7a7 DEFAULT (2147483647 + 1) FOR e_int",
                 "ALTER TABLE t_g7a6 ADD e_n int NOT NULL CONSTRAINT df_g7a6 DEFAULT (2147483647 + 1)"):
        result = env.translate(text, "oracle", mode="write")
        env.check("oracle: %s is refused (Msg 8115)" % text[:70], not result.ok and "Msg 8115" in
                  result.refusal.message, result.refusal.message[:200] if not result.ok else sql_of(result))


ROUND_KINDS = (
    ("SELECT ROUND(1.25, 0, CAST(1 AS bit)) AS v", False), ("SELECT ROUND(1.25, 0, CAST(0 AS bit)) AS v", False),
    ("SELECT ROUND(1.25E0, 0, CAST(1 AS bit)) AS v", False), ("SELECT ROUND(1.25, 0, 1.5) AS v", True),
    ("SELECT ROUND(1.25, 0, 1E0) AS v", True), ("SELECT ROUND(1.25, 0, CAST(1 AS money)) AS v", True),
    ("SELECT ROUND(1.25, 0, CAST(1 AS bigint)) AS v", True), ("SELECT ROUND(1.25, 0, CAST(1 AS tinyint)) AS v", True),
    ("SELECT NCHAR(CAST(65 AS bit)) AS v", True), ("SELECT CHOOSE(CAST(1 AS bit), 'a', 'b') AS v", True),
    ("SELECT TIMEFROMPARTS(CAST(1 AS bit), 2, 3, 0, 0) AS v", True),
    ("SELECT DATETIME2FROMPARTS(2020, CAST(1 AS bit), 1, 0, 0, 0, 0, 0) AS v", True),
)


def round_function_kind(env):
    """Argument 3 of ROUND (the
    function) of a bit value raises Msg 8116 (both targets gave 1); a decimal, float, money, bigint or tinyint value
    there is accepted, and so is a bit value of NCHAR, CHOOSE and the FROMPARTS functions. The kind check runs
    before ``int_parameter_casts`` converts the argument."""
    for text, accepted in ROUND_KINDS:
        for target in env.targets:
            result = env.translate(text, target)
            ok = result.ok if accepted else (not result.ok and "Msg 8116" in result.refusal.message)
            env.check("%s: %s %s" % (target, text, "translates" if accepted else "is refused (Msg 8116)"), ok,
                      result.refusal.message[:200] if not result.ok else sql_of(result)[:160])


FLOAT_DEFAULTS = (
    ("(SQRT(-1 / 2) * 1E0)", None), ("((9007199254740993 - 9007199254740992) * 1E0)", None),
    ("((7 / 2) * 1E0)", None), ("((1.0 / 3) * 1E0)", None), ("(9007199254740993 * 1E0)", None),
    ("((1 / 0) * 1E0)", "Msg 8134"), ("(SQRT(-1) * 1E0)", "Msg 3623"), ("(1E0 / (1 / 2))", "Msg 8134"),
    ("(1E308 * 10)", "Msg 8115"), ("(SQRT(-1E0))", "Msg 3623"), ("(1E0 + (2147483647 + 1))", "Msg 8115"),
)


def float_default_types(env):
    """The fold of
    a float DEFAULT keeps the T-SQL type of each part until it meets a float: ``SQRT(-1 / 2) * 1E0`` stores 0 (-1 / 2
    is the int 0; the fold read -0.5 and Oracle refused Msg 3623), ``(9007199254740993 - 9007199254740992) * 1E0``
    stores 1 (the exact decimal), ``1E0 / (1 / 2)`` raises Msg 8134; a part that the fold cannot compute (a decimal
    division: ``(1.0 / 3) * 1E0``) stops it, so no refusal comes from the fold."""
    for value, needle in FLOAT_DEFAULTS:
        text = "CREATE TABLE t_g7f (id int, a float DEFAULT %s)" % value
        result = env.translate(text, "oracle", mode="write")
        if needle is None:
            env.check("oracle: float DEFAULT %s translates" % value, result.ok,
                      result.refusal.message[:200] if not result.ok else "")
        else:
            env.check("oracle: float DEFAULT %s is refused (%s)" % (value, needle),
                      not result.ok and needle in result.refusal.message,
                      result.refusal.message[:200] if not result.ok else sql_of(result)[-160:])
    result = env.translate("CREATE TABLE t_g7f (id int, a int DEFAULT (2.5E0 + 1 / 2))", "oracle", mode="write")
    env.check("oracle: int DEFAULT (2.5E0 + 1 / 2) translates (2.5, stored as 2)", result.ok,
              result.refusal.message[:200] if not result.ok else "")


UNKNOWN_TABLE_DEFAULTS = (
    ("ALTER TABLE t_nowhere ADD CONSTRAINT df_n DEFAULT 2.7 FOR c", "MODIFY (c DEFAULT 2.7)", "SET DEFAULT 2.7"),
    ("ALTER TABLE no_such ADD CONSTRAINT df DEFAULT 0 FOR a", "MODIFY (a DEFAULT 0)", "SET DEFAULT 0"),
    ("ALTER TABLE no_such ADD CONSTRAINT df DEFAULT 'x' FOR a", "MODIFY (a DEFAULT 'x')", "SET DEFAULT 'x'"),
    ("ALTER TABLE w_edge ADD CONSTRAINT df DEFAULT 2.7 FOR no_col", "MODIFY (no_col DEFAULT 2.7)",
     "SET DEFAULT 2.7"),
)


def unknown_table_default(env):
    """``ALTER TABLE <unknown table> ADD CONSTRAINT ..
    DEFAULT .. FOR`` translated with K06 before the DEFAULT conversion and was then refused (R19). A
    column that the catalogue does not hold keeps its value again (no conversion: the type is unknown); a constant
    whose own arithmetic raises in SQL Server is still refused on Oracle (Msg 8115), and a catalogue column of a
    known type still gets the conversion."""
    for text, ora, pg in UNKNOWN_TABLE_DEFAULTS:
        for target, needle in (("oracle", ora), ("postgres", pg)):
            result = env.translate(text, target, mode="write")
            env.check("%s: %s translates as K06 wrote it" % (target, text[:70]),
                      result.ok and needle in sql_of(result),
                      result.refusal.message[:200] if not result.ok else sql_of(result))
    result = env.translate("ALTER TABLE no_such ADD CONSTRAINT df DEFAULT (2147483647 + 1) FOR a", "oracle",
                           mode="write")
    env.check("oracle: an unknown table DEFAULT (2147483647 + 1) is refused (Msg 8115)",
              not result.ok and "Msg 8115" in result.refusal.message,
              result.refusal.message[:200] if not result.ok else sql_of(result))
    result = env.translate("ALTER TABLE w_edge ADD CONSTRAINT df DEFAULT 2.7 FOR e_int", "oracle", mode="write")
    env.check("oracle: a known int column still converts its DEFAULT (TRUNC)", result.ok and "TRUNC(2.7)" in
              sql_of(result), result.refusal.message[:200] if not result.ok else sql_of(result))


def real_range_bound(env):
    """Measured with the seed table on SQL Server 2022 and the engines: TRY_CAST(CAST(1E8 AS real) AS decimal(38,30))
    is NULL on SQL Server; Oracle compared the real value with the
    NUMBER bound 99999999.99999999, which it converted to BINARY_FLOAT 1.0E8, so the inner CAST raised ORA-01438
    (also decimal(38,24), (38,22), (38,18), (38,8), (38,3), (38,28) and TRY_CONVERT). The Oracle bound of the binary
    range test is a BINARY_DOUBLE literal; PostgreSQL compares in float8 and keeps its numeric literal."""
    from tsql_translator import tsql_convert
    before = tsql_convert.install({c.key: c for c in tsql_convert.seed_conversions()})
    try:
        for text, bound in (("SELECT TRY_CAST(CAST(1E8 AS real) AS decimal(38,30)) AS v", "99999999.99999999"),
                            ("SELECT TRY_CAST(CAST(1E16 AS real) AS decimal(38,22)) AS v", "9999999999999998.0"),
                            ("SELECT TRY_CAST(CAST(1E30 AS real) AS decimal(38,8)) AS v", "9.999999999999999E+29"),
                            ("SELECT TRY_CAST(CAST(1E16 AS real) AS money) AS v", "9999999999999998.0")):
            ora = env.translate(text, "oracle")
            pg = env.translate(text, "postgres")
            env.check("oracle: %s compares with %sD" % (text, bound), ora.ok and "<= %sD " % bound in sql_of(ora),
                      ora.refusal.message[:200] if not ora.ok else sql_of(ora)[:200])
            env.check("postgres: %s compares with %s" % (text, bound), pg.ok and "<= %s " % bound in sql_of(pg)
                      and "<= %sD" % bound not in sql_of(pg),
                      pg.refusal.message[:200] if not pg.ok else sql_of(pg)[:200])
    finally:
        tsql_convert.install(before)


LAG_TRANSLATED = (
    ("SELECT customer_id, LAG(customer_id, 3000000000) OVER (ORDER BY customer_id) AS v FROM customers",
     "NUMBER(19)", "LAG(customer_id, 2147483647)"),
    ("SELECT customer_id, LAG(customer_id, 3000000000.0) OVER (ORDER BY customer_id) AS v FROM customers",
     "NUMBER(19)", "LAG(customer_id, 2147483647)"),
    ("SELECT customer_id, LEAD(customer_id, 3000000000, -5) OVER (ORDER BY customer_id) AS v FROM customers",
     "NUMBER(19)", "LEAD(customer_id, 2147483647, -5)"),
    ("SELECT customer_id, LAG(customer_id, 3E9) OVER (ORDER BY customer_id) AS v FROM customers", "NUMBER(19)",
     "LAG(customer_id, 2147483647)"),
    ("SELECT customer_id, LAG(customer_id, 9223372036854775807, 0) OVER (ORDER BY customer_id) AS v FROM customers",
     "NUMBER(19)", "LAG(customer_id, 2147483647, 0)"),
    ("SELECT customer_id, LAG(customer_id, 2.7) OVER (ORDER BY customer_id) AS v FROM customers", "TRUNC(2.7)",
     "LAG(customer_id, 2)"),
    ("SELECT customer_id, LAG(customer_id, -0.5) OVER (ORDER BY customer_id) AS v FROM customers", "TRUNC(-0.5)",
     "LAG(customer_id, 0)"),
    ("SELECT customer_id, LAG(customer_id, NULL, 5) OVER (ORDER BY customer_id) AS v FROM customers",
     "LAG(CUSTOMER_ID, NULL, 5)", "LAG(customer_id, 2147483647, 5)"),
    ("SELECT customer_id, LAG(customer_id, 1) OVER (ORDER BY customer_id) AS v FROM customers",
     "LAG(CUSTOMER_ID, 1)", "LAG(customer_id, 1)"),
    ("SELECT id, LAG(id, e_int, -7) OVER (ORDER BY id) AS v FROM w_edge", "LAG(ID, E_INT, -7)",
     "CAST(CASE WHEN e_int < 0 THEN CAST(LN(0 * PG_BACKEND_PID()) AS INT) WHEN e_int IS NULL OR e_int > "
     "2147483647 THEN 2147483647 ELSE e_int END AS INT)"),
    ("SELECT id, LEAD(id, e_bi) OVER (ORDER BY id) AS v FROM w_edge", "LEAD(ID, E_BI)",
     "WHEN e_bi > 9223372034707292160 THEN CAST(CAST(LENGTH(CAST(e_bi AS TEXT)) + 10"),
)
LAG_REFUSED = (
    ("SELECT customer_id, LAG(customer_id, -1) OVER (ORDER BY customer_id) AS v FROM customers", "Msg 8730"),
    ("SELECT customer_id, LEAD(customer_id, -2.5) OVER (ORDER BY customer_id) AS v FROM customers", "Msg 8730"),
    ("SELECT customer_id, LAG(customer_id, 1E19) OVER (ORDER BY customer_id) AS v FROM customers", "Msg 8115"),
    ("SELECT customer_id, LAG(customer_id, 9223372036854775808) OVER (ORDER BY customer_id) AS v FROM customers",
     "Msg 8115"),
    ("SELECT customer_id, LEAD(customer_id, 9223372036854775800) OVER (ORDER BY customer_id) AS v FROM customers",
     "Msg 8115"),
)
INT_PARAMETER_RAISES = (
    "SELECT LEFT('abc', 3000000000) AS v", "SELECT LEFT('abc', 3000000000.0) AS v",
    "SELECT RIGHT('abc', 3000000000) AS v", "SELECT LEN(REPLICATE('ab', 3000000000)) AS v",
    "SELECT LEN(SPACE(3000000000.0)) AS v", "SELECT STUFF('abc', 3000000000, 1, 'x') AS v",
    "SELECT CHARINDEX('a', 'abc', 3000000000) AS v", "SELECT ROUND(1.5, 3000000000) AS v",
)


def lag_offset_type(env):
    """The offset of LAG and LEAD is a bigint parameter (3000000000, 3000000000.0, 3E9 and 9223372036854775807 give
    NULL or the default on every row; the int cast raised on both targets), negative raises Msg 8730 (PostgreSQL read
    LAG(x, -1) as LEAD), past the bigint range Msg 8115, LEAD within the row count of the bigint maximum Msg 8115, a
    NULL offset gives the default (PostgreSQL gave NULL). PostgreSQL has only lag(x, integer): a constant offset is
    its int literal (at most 2147483647), another offset gets the guarded CAST AS INT. LEFT, RIGHT, REPLICATE, SPACE,
    STUFF, CHARINDEX and ROUND keep their int parameter: 3000000000 raises Msg 8115 there, also for a bigint value
    (Oracle gave 'abc' for LEFT('abc', CAST(3000000000 AS bigint)))."""
    for text, ora, pg in LAG_TRANSLATED:
        for target, needle in (("oracle", ora), ("postgres", pg)):
            result = env.translate(text, target)
            sql = sql_of(result) if result.ok else ""
            env.check("%s: %s has %s" % (target, text[:60], needle[:40]), result.ok and needle in sql,
                      result.refusal.message[:200] if not result.ok else sql[:300])
    for text, needle in LAG_REFUSED:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is refused (%s)" % (target, text[:70], needle),
                      not result.ok and needle in result.refusal.message,
                      result.refusal.message[:200] if not result.ok else sql_of(result)[:200])
    for text in INT_PARAMETER_RAISES:
        for target in env.targets:
            result = env.translate(text, target)
            sql = sql_of(result) if result.ok else ""
            env.check("%s: %s keeps the int range guard" % (target, text), result.ok and "+ 10" in sql,
                      result.refusal.message[:200] if not result.ok else sql[:300])
    for target, needle in (("oracle", "BETWEEN -2147483648 AND 2147483647"), ("postgres", "AS BIGINT) AS INT)")):
        result = env.translate("SELECT LEFT('abc', CAST(3000000000 AS bigint)) AS v", target)
        sql = sql_of(result) if result.ok else ""
        env.check("%s: a bigint count of LEFT gets the int conversion (%s)" % (target, needle),
                  result.ok and needle in sql, result.refusal.message[:200] if not result.ok else sql[:300])


CHECKS = [constant_keys, bit_defaults, int_defaults, round_function_kind, float_default_types, unknown_table_default,
          real_range_bound, lag_offset_type]
