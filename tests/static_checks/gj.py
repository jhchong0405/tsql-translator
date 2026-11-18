"""Static checks of group gj (no engine, no database).
"""


def _flat(sql):
    return " ".join((sql or "").split())


def _refused(result, needle=""):
    return not result.ok and result.refusal.id == "R25" and needle in result.refusal.message \
        and "internal" not in result.refusal.message


STATIC_REFUSALS = (
    ("SELECT customer_id FROM customers WHERE is_active", "Msg 4145"),
    ("SELECT CASE WHEN is_active THEN 'y' ELSE 'n' END AS v FROM customers", "Msg 4145"),
    ("SELECT customer_id FROM customers WHERE NOT is_active", "Msg 4145"),
    ("DECLARE @b bit = 1; SELECT customer_id FROM customers WHERE @b", "Msg 4145"),
    ("SELECT customer_id FROM customers WHERE credit_limit", "Msg 4145"),
    ("SELECT MAX(is_active) AS v FROM customers", "Msg 8117"),
    ("SELECT SUM(DISTINCT is_active) AS v FROM customers", "Msg 8117"),
    ("SELECT MAX(is_active) OVER () AS v FROM customers", "Msg 8117"),
    ("DECLARE @b bit = 1; SELECT AVG(@b) AS v FROM customers", "Msg 8117"),
    ("SELECT MAX(CAST(1 AS bit)) AS v", "Msg 8117"),
    ("SELECT customer_id FROM customers WHERE is_active = TRUE", "Msg 207"),
    ("SELECT TRUE AS v", "Msg 207"),
    ("SELECT (customer_id > 1) AS v FROM customers", "Msg 102"),
    ("SELECT CAST(customer_id > 1 AS bit) AS v FROM customers", "Msg 102"),
    ("SELECT customer_id FROM customers WHERE is_active = (customer_id > 1)", "Msg 102"),
    ("SELECT SUBSTRING(15, 1, 1) AS v", "Msg 8116"),
    ("SELECT SUBSTRING(1.5E0, 1, 2) AS v", "Msg 8116"),
    ("SELECT TRIM(15) AS v", "Msg 8116"),
    ("SELECT TOP (-1E0) customer_id FROM customers ORDER BY customer_id", "Msg 1060"),
    ("SELECT TOP (2.5) customer_id FROM customers ORDER BY customer_id", "Msg 1060"),
)
STATIC_KEPT = (
    "SELECT CASE is_active WHEN 1 THEN 'y' ELSE 'n' END AS v FROM customers",
    "SELECT customer_id FROM customers WHERE name LIKE 'a!%' ESCAPE '!'",
    "SELECT customer_id FROM customers WHERE customer_id = ANY (SELECT customer_id FROM customers)",
    "SELECT customer_id FROM customers WHERE EXISTS (SELECT 1 FROM customers)",
    "SELECT IIF(is_active = 1, 'y', 'n') AS v FROM customers",
    "SELECT COUNT(is_active) AS a, COUNT(DISTINCT is_active) AS b FROM customers",
    "SELECT 'id' = customer_id FROM customers",
    "SELECT LTRIM(15) AS v",
    "SELECT TOP (2) customer_id FROM customers ORDER BY customer_id",
    "SELECT TOP (2.5E0) PERCENT customer_id FROM customers ORDER BY customer_id",
)


def static_errors(env):
    """SQL Server rejects these forms for every value (measured on SQL Server 2022), where a target returned or
    changed rows: a value in a condition slot (Msg 4145), an aggregate of a bit (Msg 8117), TRUE and FALSE (Msg 207),
    a condition in a value position (Msg 102), a non-text argument 1 of SUBSTRING and TRIM (Msg 8116), a TOP count
    that is no integer (Msg 1060). Each is R25; the valid neighbours translate."""
    for text, msg in STATIC_REFUSALS:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R25 (%s)" % (target, text, msg), _refused(result, msg),
                      result.refusal or result.sql)
    for text in STATIC_KEPT:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s translates" % (target, text), result.ok, result.refusal)
    result = env.translate("DELETE FROM customers WHERE is_active", "postgres", mode="write")
    env.check("postgres: DELETE .. WHERE <bit column> is R25 (Msg 4145)", _refused(result, "Msg 4145"),
              result.refusal or result.sql)


FLOAT_NEEDLES = (
    ("SELECT DEGREES(0.1E0) AS v", "oracle", ("57.29577951308232D", "IS INFINITE")),
    ("SELECT DEGREES(0.1E0) AS v", "postgres", ("* CAST(57.29577951308232 AS DOUBLE PRECISION)",)),
    ("SELECT RADIANS(rating) AS v FROM products", "oracle", ("0.017453292519943295D", "IS INFINITE")),
    ("SELECT COT(0E0) AS v", "oracle", ("IS NAN", "LN(LENGTH('x') * 0)")),
    ("SELECT COT(0E0) AS v", "postgres", ("= 0 THEN CAST(LN(0 * PG_BACKEND_PID())", "/ SIN(")),
    ("SELECT EXP(PI() * 300) AS v", "oracle", ("IS INFINITE", "ACOS(-1D)")),
    ("SELECT ACOS(2E0) AS v", "oracle", ("IS NAN", "LN(LENGTH('x') * 0)")),
    ("SELECT ACOS(2E0) AS v", "postgres", ("< -1 OR", "> 1 THEN CAST(LN(0 * PG_BACKEND_PID())")),
    ("SELECT ATN2(0E0, 0E0) AS v", "oracle", ("= 0 AND", "ATAN2(")),
    ("SELECT ATN2(0, 0) AS v", "postgres", ("= 0 AND", "ATAN2(")),
    ("SELECT SIGN(0E0) AS v", "oracle", ("THEN 1D", "THEN -1D", "THEN 0D")),
    ("SELECT DEGREES(180) / 7 AS v", "postgres", ("AS INT)",)),
    ("SELECT DEGREES(2147483647) AS v", "oracle", ("BETWEEN -2147483648 AND 2147483647",)),
    ("SELECT DEGREES(CAST(1 AS money)) AS v", "oracle", ("AS NUMBER(19, 4))",)),
    ("SELECT DEGREES(CAST(1 AS money)) AS v", "postgres", ("AS DECIMAL(19, 4))", "BETWEEN -922337203685477.5808")),
)


def float_functions(env):
    """DEGREES and RADIANS multiply by one double as SQL Server does (DEGREES(0.1E0) is 5.729577951308233, x *
    57.29577951308232); an integer argument keeps its integer type and range, money keeps 4 decimals; DEGREES,
    RADIANS, COT, ASIN, ACOS and PI() are guarded on Oracle (Infinity, NaN); COT(0), ATN2(0, 0), ASIN and ACOS out of
    range raise Msg 3623; SIGN of a BINARY_DOUBLE 0 is 0; a domain step under another step raises its own error;
    the select of CREATE VIEW is guarded."""
    for text, target, needles in FLOAT_NEEDLES:
        result = env.translate(text, target)
        sql = _flat(result.sql) if result.ok else ""
        env.check("%s: %s has %s" % (target, text, " and ".join(needles)), result.ok and all(n in sql for n in needles),
                  result.refusal or sql[:400])
    result = env.translate("SELECT SQRT(-1E0) * 2 AS v", "oracle")
    sql = _flat(result.sql) if result.ok else ""
    env.check("oracle: SQRT(-1E0) * 2 guards the SQRT inside the guard of the product (Msg 3623 first)",
              result.ok and sql.count("IS NAN") >= 2 and sql.index("LN(LENGTH('x') * 0)") < sql.index("NUMBER(1)"),
              result.refusal or sql[:400])
    result = env.translate("CREATE VIEW v_r AS SELECT rating * 1E308 AS r FROM products", "oracle", mode="write")
    env.check("oracle: the select of CREATE VIEW is guarded", result.ok and "IS INFINITE" in _flat(result.sql),
              result.refusal or result.sql)
    result = env.translate("SELECT COT(RAND()) AS v", "postgres")
    env.check("postgres: COT of a value that is new at each evaluation is R25", _refused(result, "COT"),
              result.refusal or result.sql)


TEXT_ARGUMENTS = ("SELECT UPPER(1.5E0) AS v", "SELECT LOWER(rating) AS v FROM products", "SELECT LTRIM(1E15) AS v",
                  "SELECT RTRIM(credit_limit) AS v FROM customers", "SELECT UPPER(created_at) AS v FROM customers",
                  "SELECT LOWER(is_active) AS v FROM customers")


def text_arguments(env):
    """UPPER, LOWER, LTRIM and RTRIM convert a non-text argument to its SQL Server text (X10: UPPER(1.5E0) is '1.5',
    LTRIM(1E15) '1e+015'; Oracle read '1.5E+000', PostgreSQL had no function for the type); a time or
    datetimeoffset argument is R25."""
    for text in TEXT_ARGUMENTS:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s converts the argument with X10" % (target, text),
                      result.ok and "X10" in result.rules, result.refusal or result.sql)
    result = env.translate("SELECT UPPER(1.5E0) AS v", "oracle")
    env.check("oracle: UPPER(1.5E0) reads the style 0 text (9.99999EEEE), not the BINARY_DOUBLE text",
              result.ok and "9.99999EEEE" in result.sql, result.refusal or result.sql)
    for text in ("SELECT LTRIM(CAST('13:45' AS time)) AS v", "SELECT UPPER(SYSDATETIMEOFFSET()) AS v"):
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R25" % (target, text), _refused(result, "varchar text"), result.refusal or result.sql)


def float_int_edges(env):
    """A float literal converts to an int type by its binary64 value (255.99999999999999E0 is 256.0: CAST AS tinyint
    raises Msg 232, TRY_CAST is NULL; 9223372036854775807E0 is 2^63, past bigint), not by the decimal of its text
    (siblings FN-04, SIB-04)."""
    from tsql_translator import tsql_expr
    env.check("_binary_number reads 255.99999999999999E0 as 256",
              tsql_expr._binary_number(tsql_expr.exp.Literal.number("255.99999999999999E0"),
                                       tsql_expr.build_type("float")) == 256)
    for text, needle in (("SELECT TRY_CAST(255.99999999999999E0 AS TINYINT) AS v", "NULL"),
                         ("SELECT CAST(255.99999999999999E0 AS TINYINT) AS v", "LENGTH("),
                         ("SELECT CAST(9223372036854775807E0 AS BIGINT) AS v", None)):
        for target in env.targets:
            result = env.translate(text, target)
            sql = _flat(result.sql) if result.ok else ""
            ok = result.ok and (needle is None and ("LENGTH(" in sql or target == "postgres")
                                or needle is not None and needle in sql)
            env.check("%s: %s reads the binary value" % (target, text), ok, result.refusal or sql[:300])


def review_1c(env):
    """(1) the float exit guards an aggregate only when its
    result is a float, and a float in a condition is no float value (SUM(CASE WHEN 1E0 = 1 THEN 1.0 ELSE 0.0 END) / 3
    keeps the decimal division of X02); (2) a subnormal literal of the user is 0, a value that V01 computes keeps
    it (DECLARE @f float = 1E-300 * 1E-10 is 1E-310); (7) nested LOG10 and LOG are rewritten inner first (Oracle has
    no LOG10); (8) LOG(NULL, b) and LOG(x, NULL) are NULL on PostgreSQL before a domain check reads the other
    argument."""
    result = env.translate("SELECT SUM(CASE WHEN 1E0 = 1 THEN 1.0 ELSE 0.0 END) / 3 AS v", "oracle")
    sql = _flat(result.sql) if result.ok else ""
    env.check("oracle: a decimal SUM with a float in its condition has no float guard",
              result.ok and "IS NAN" not in sql and "TRUNC(" in sql, result.refusal or sql)
    result = env.translate("SELECT SUM(rating) / 3 AS v FROM products", "oracle")
    env.check("oracle: a float SUM keeps its guard", result.ok and "IS INFINITE" in _flat(result.sql),
              result.refusal or result.sql)
    for target, needle in (("oracle", "1e-310D"), ("postgres", "1e-310 AS DOUBLE PRECISION")):
        result = env.translate("DECLARE @f float = 1E-300 * 1E-10; SELECT @f AS v", target)
        sql = _flat(result.sql) if result.ok else ""
        env.check("%s: a computed subnormal value is kept" % target,
                  result.ok and (needle in sql or "0." + "0" * 300 in sql) and "0E0" not in sql,
                  result.refusal or sql[:200])
        result = env.translate("DECLARE @f float = 1E-310; SELECT @f AS v", target)
        sql = _flat(result.sql) if result.ok else ""
        env.check("%s: a subnormal literal of a DECLARE is 0" % target,
                  result.ok and "1e-310" not in sql.lower() and "0001" not in sql, result.refusal or sql[:200])
    result = env.translate("SELECT LOG10(LOG10(100E0)) AS v", "oracle")
    env.check("oracle: nested LOG10 leaves no LOG10 call", result.ok and "LOG10(" not in result.sql.upper(),
              result.refusal or result.sql)
    result = env.translate("SELECT LOG(LOG(100E0, 10), 10) AS v", "postgres")
    env.check("postgres: nested LOG(x, b) leaves no LOG of two arguments", result.ok and "LOG(" not in result.sql,
              result.refusal or result.sql)
    result = env.translate("SELECT LOG(rating, 1) AS v FROM products", "postgres")
    sql = _flat(result.sql) if result.ok else ""
    env.check("postgres: LOG(x, b) tests x and b for NULL before the base 1 fault",
              result.ok and sql.count("IS NULL THEN NULL") >= 2, result.refusal or sql)


DERIVED_BITS = (
    "DECLARE @b bit = 1; SELECT COALESCE(d.b, @b) AS v FROM (SELECT @b AS b) AS d",
    "DECLARE @b bit = 0; SELECT COALESCE(d.b, @b) AS v FROM (VALUES (@b)) AS d(b)",
    "DECLARE @b bit = 1; WITH c AS (SELECT @b AS b) SELECT CASE WHEN 1 = 1 THEN c.b ELSE @b END AS v FROM c",
)


def derived_bit_form(env):
    """A column of a derived table, a CTE or VALUES whose items are integer
    bit values on PostgreSQL (a bit variable) is an integer there too (``_pg_integer_form`` reads the items through
    the binding resolver), so its group with a bit variable stays integer (it was made TRUE: COALESCE types integer
    and boolean); a derived bit column stays boolean."""
    for text in DERIVED_BITS:
        result = env.translate(text, "postgres")
        sql = _flat(result.sql) if result.ok else ""
        env.check("postgres: %s keeps the integer form" % text,
                  result.ok and "TRUE" not in sql and "BOOLEAN" not in sql, result.refusal or sql)
    result = env.translate("DECLARE @b bit = 1; SELECT COALESCE(d.b, @b) AS v FROM (SELECT is_active AS b FROM "
                           "customers) AS d", "postgres")
    sql = _flat(result.sql) if result.ok else ""
    env.check("postgres: a derived bit column with a bit variable takes the boolean form",
              result.ok and "TRUE" in sql, result.refusal or sql)


V01_FLOATS = (
    ("DECLARE @f float = 0.1; SET @f = @f + 0.2; SELECT @f AS v", "0.30000000000000004E0", ("oracle",)),
    ("DECLARE @f float = 1.1E0 * 1.1E0; SELECT @f AS v", "1.2100000000000002E0", ("oracle", "postgres")),
    ("DECLARE @r real = 16777217; SELECT @r AS v", "16777216.0E0", ("oracle", "postgres")),
    ("DECLARE @r AS real = 0.1; SELECT @r AS v", "0.10000000149011612E0", ("oracle", "postgres")),
)


def v01_float_fold(env):
    """V01 folds a float constant in binary64 as SQL Server computes it (0.1 + 0.2 is 0.30000000000000004, also when
    0.1 is the value of a float variable; it folded the exact decimal 0.3), and a real variable keeps 24 bits
    (16777217 is 16777216) and raises Msg 232 past the range of real; an overflow of the fold is R25 (Msg 8115)
    (siblings FX-04, MX-02, FX-06, FX-13). PostgreSQL keeps the SET of a variable that reads another as its own
    double precision arithmetic, which SQL Server's is."""
    for text, needle, targets in V01_FLOATS:
        for target in targets:
            result = env.translate(text, target)
            env.check("%s: %s writes %s" % (target, text, needle), result.ok and needle in result.sql,
                      result.refusal or result.sql)
    for text, msg, targets in (("DECLARE @r real = 1E39; SELECT @r AS v", "Msg 232", env.targets),
                               ("DECLARE @f float = 1E308; SET @f = @f * 10; SELECT @f AS v", "Msg 8115",
                                ("oracle",))):
        for target in targets:
            result = env.translate(text, target)
            env.check("%s: %s is R25 (%s)" % (target, text, msg), _refused(result, msg), result.refusal or result.sql)


def int_functions(env):
    """CEILING, FLOOR, SIGN and ROUND of an integer keep its integer type on PostgreSQL (CEILING(7) / 2 is 3; it was
    3.5), and ROUND of an integer raises past its range on Oracle (ROUND(2147483647, -1) is Msg 8115)."""
    for text in ("SELECT CEILING(7) / 2 AS v", "SELECT FLOOR(qty_on_hand) / 2 AS v FROM products",
                 "SELECT SIGN(-7) * 5 / 2 AS v", "SELECT ROUND(7, 0) / 2 AS v"):
        result = env.translate(text, "postgres")
        env.check("postgres: %s keeps the integer type" % text, result.ok and "AS INT)" in _flat(result.sql),
                  result.refusal or result.sql)
    result = env.translate("SELECT ROUND(qty_on_hand, -1) AS v FROM products", "oracle")
    env.check("oracle: ROUND of an int has the int range", result.ok and "BETWEEN -2147483648 AND 2147483647"
              in _flat(result.sql), result.refusal or result.sql)


def pivot_aggregate(env):
    """Oracle takes only a bare aggregate in PIVOT: the float exit leaves a PIVOT aggregate alone. MX-03: a float
aggregate takes the CASE form, whose
    cells the float exit guards
    result that SQL Server 2022 gives."""
    result = env.translate("SELECT * FROM (SELECT parent_id, product_id, rating FROM products) s PIVOT (SUM(rating) "
                           "FOR parent_id IN ([1],[2])) p", "oracle")
    sql = _flat(result.sql) if result.ok else ""
    env.check("oracle: a float PIVOT SUM has no guard inside PIVOT", result.ok and "PIVOT(" not in sql
              and "IS INFINITE" in sql, result.refusal or sql)
    result = env.translate("SELECT [1] AS a FROM (SELECT 1 AS k, x FROM (VALUES (1.7E308),(1.7E308)) AS v(x)) AS s "
                           "PIVOT (SUM(x) FOR k IN ([1])) AS p", "oracle")
    sql = _flat(result.sql) if result.ok else ""
    cell = "SUM(CASE WHEN k = 1 THEN x END)"
    env.check("oracle: the cell of a float PIVOT SUM past the float range raises as SQL Server ("
              "measured on SQL Server 2022: Msg 8115)", result.ok and "PIVOT(" not in sql
              and "WHEN %s IS NAN OR %s IS INFINITE THEN CAST(LENGTH('x') + 10 AS NUMBER(1)) ELSE %s END" % (
                  cell, cell, cell) in sql, result.refusal or sql)


CHECKS = [static_errors, float_functions, text_arguments, float_int_edges, review_1c, derived_bit_form, v01_float_fold,
          int_functions, pivot_aggregate]
