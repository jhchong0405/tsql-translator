"""Static checks of the ranges of a number literal and of the float underflow and overflow on PostgreSQL
(multiplication, EXP, POWER, AVG). No engine, no database.
"""

import math
from decimal import Decimal, getcontext

from .helpers import sql_of


OVERFLOW_LITERALS = (
    "SELECT 1E309 AS v",
    "SELECT -1E309 AS v",
    "SELECT 1.8E308 AS v",
    "SELECT 100E307 AS v",
    "SELECT 1.7976931348623159E308 AS v",
    "SELECT 1.797693134862315808E308 AS v",
    "SELECT 1 AS v WHERE 1 = 0 AND 1E309 > 1",
    "SELECT TRY_CAST(1E309 AS float) AS v",
    "DECLARE @f float = 1E309; SELECT @f AS v",
    "SELECT IIF(1E309 > 1, 1, 0) AS v",
)
UNDERFLOW_LITERALS = (
    ("SELECT 1E-400 AS v", "1E-400"),
    ("SELECT -1E-400 AS v", "1E-400"),
    ("SELECT 2E-324 AS v", "2E-324"),
    ("SELECT 1E-99999 AS v", "1E-99999"),
    ("SELECT CAST(1E-400 AS float) AS v", "1E-400"),
    ("SELECT product_id, CASE WHEN product_id > 0 THEN 1E-400 ELSE 1 END AS v FROM products", "1E-400"),
)


def literal_range(env):
    """Measured on SQL Server 2022: a float literal above the binary64 range is Msg 168 when SQL Server compiles the
    batch (1E309, -1E309, 1.8E308, 100E307, 1E99999, 1.7976931348623159E308, also in a predicate that no row reaches,
    in TRY_CAST and in a variable value); 1.797693134862315807E308 is the maximum. A literal below the range is 0
    (1E-400, 2E-324, 1E-99999; -1E-400 is -0). Oracle raised ORA-01426 and PostgreSQL 'out of range' for both."""
    for text in OVERFLOW_LITERALS:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is refused (Msg 168)" % (target, text[:50]), not result.ok and result.refusal.id ==
                      "R25" and "Msg 168" in result.refusal.message, result.refusal or result.sql)
    for target in env.targets:
        result = env.translate("SELECT 1.797693134862315807E308 AS v", target)
        env.check("%s: 1.797693134862315807E308 is the maximum" % target, result.ok and "1.797693134862315807E308"
                  in sql_of(result), result.refusal or result.sql)
    for text, gone in UNDERFLOW_LITERALS:
        for target in env.targets:
            result = env.translate(text, target)
            sql = sql_of(result) if result.ok else ""
            env.check("%s: %s reads the literal as 0" % (target, text[:50]), result.ok and gone not in sql
                      and "0E0" in sql, result.refusal or sql)


PRECISION_REFUSED = (
    "SELECT 123456789012345678901234567890123456789 AS v",
    "SELECT 0.123456789012345678901234567890123456789 AS v",
    "SELECT 1.00000000000000000000000000000000000000 AS v",
    "SELECT 12345678901234567890123456789012345678.5 AS v",
    "SELECT .000000000000000000000000000000000000001 AS v",
    "SELECT 1 AS v WHERE 1 = 0 AND 123456789012345678901234567890123456789 > 1",
    "SELECT TRY_CAST(123456789012345678901234567890123456789 AS float) AS v",
)
PRECISION_KEPT = (
    ("SELECT 12345678901234567890123456789012345678 AS v", "12345678901234567890123456789012345678"),
    ("SELECT 000000000000000000000000000000000000000001 AS v", "000000000000000000000000000000000000000001"),
    ("SELECT 0.0000000000000000000000000000000000001 AS v", "0.0000000000000000000000000000000000001"),
    ("SELECT 0.12345678901234567890123456789012345678 AS v", "0.12345678901234567890123456789012345678"),
)


def literal_precision(env):
    """Measured on SQL Server 2022: a number literal without an exponent whose precision (integer digits after the
    leading zeros and all fraction digits) passes 38 is Msg 1007 when SQL Server compiles the batch, also in a
    predicate that no row reaches and in TRY_CAST; both targets returned the number. 38 digits, 0. and 38 fraction
    digits and 42 characters of leading zeros and 1 are read."""
    for text in PRECISION_REFUSED:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is refused (Msg 1007)" % (target, text[:50]), not result.ok and result.refusal.id ==
                      "R25" and "Msg 1007" in result.refusal.message, result.refusal or result.sql)
    for text, needle in PRECISION_KEPT:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s translates" % (target, text[:50]), result.ok and needle in sql_of(result),
                      result.refusal or result.sql)


PG_GUARDED = (
    ("SELECT 1E-300 * 1E-300 AS v", "< -CAST(745.1332191019417E0 AS DOUBLE PRECISION)"),
    ("SELECT 1E-300 / 1E300 AS v", "< -CAST(745.1332191019417E0 AS DOUBLE PRECISION)"),
    ("SELECT e_flt * e_flt AS v FROM w_edge", "LN(NULLIF(ABS(e_flt), 0)) + LN(NULLIF(ABS(e_flt), 0))"),
    ("SELECT e_flt / 1E300 AS v FROM w_edge", "LN(NULLIF(ABS(e_flt), 0)) - LN("),
    ("SELECT EXP(-1000E0) AS v", "<= -CAST(745.1332191019411E0 AS DOUBLE PRECISION) THEN CAST(0E0 AS DOUBLE"),
    ("SELECT EXP(e_flt) AS v FROM w_edge", "<= -CAST(745.1332191019411E0 AS DOUBLE PRECISION)"),
    ("SELECT POWER(10E0, -400) AS v", "THEN POWER(SIGN(CAST(10E0 AS DOUBLE PRECISION)), -400) * CAST(0E0"),
    ("SELECT SQUARE(1E-200) AS v", "POWER(SIGN("),
    ("DECLARE @f float = 1E-200; DECLARE @g float = @f * @f; SELECT @g AS v", "LN(NULLIF(ABS("),
    ("INSERT INTO w_edge (id, e_flt) VALUES (930, 1E-300 * 1E-300)", "LN(NULLIF(ABS("),
    ("UPDATE w_edge SET e_flt = e_flt * 1E-300 WHERE id = 66", "LN(NULLIF(ABS(e_flt), 0))"),
    ("SELECT STDEV(e_flt) AS v FROM w_edge", "SUM( ( e_flt * CASE WHEN LN(NULLIF(ABS(e_flt), 0))"),
)
PG_PLAIN = (
    ("SELECT e_flt * 2 AS v FROM w_edge", "e_flt * 2 AS v"),
    ("SELECT e_flt / 1.5 AS v FROM w_edge", "e_flt / 1.5 AS v"),
    ("SELECT e_int * e_flt AS v FROM w_edge", "e_int * e_flt AS v"),
    ("SELECT 1E0 / e_flt AS v FROM w_edge", "/ e_flt AS v"),
    ("SELECT POWER(e_flt, 0.5) AS v FROM w_edge", "POWER(e_flt, 0.5) AS v"),
    ("SELECT EXP(1E0) AS v", "SELECT EXP(CAST(1E0 AS DOUBLE PRECISION)) AS v"),
    ("SELECT e_real * e_real AS v FROM w_edge", "e_real * e_real AS v"),
    ("SELECT e_flt + 1E-300 AS v FROM w_edge", "e_flt + CAST(1E-300 AS DOUBLE PRECISION) AS v"),
)


def pg_underflow(env):
    """Measured on SQL Server 2022 and PostgreSQL 16: float8 * and /, EXP and POWER raise 'value out of range:
    underflow' on PostgreSQL where the IEEE result is 0 from operands that are not 0; SQL Server gives that 0
    (1E-300 * 1E-300, 1E-300 / 1E300, EXP(-1000E0), POWER(10E0, -400), SQUARE(1E-200), STDEV of (1E-200, 2E-200)).
    Each such step of PostgreSQL has the X05 guard (``x05_pg_underflow``); a step with a literal or whole operand that
    keeps the result away from 0, a real step and an addition keep their form; Oracle has no such guard (its
    BINARY_DOUBLE gives the 0)."""
    for text, needle in PG_GUARDED:
        mode = "write" if text.split()[0] in ("INSERT", "UPDATE") else "read"
        result = env.translate(text, "postgres", mode=mode)
        sql = sql_of(result) if result.ok else ""
        env.check("postgres: %s has the underflow guard" % text[:50], result.ok and needle in sql,
                  result.refusal or sql)
        result = env.translate(text, "oracle", mode=mode)
        env.check("oracle: %s has no PostgreSQL guard" % text[:50], result.ok and "NULLIF(ABS(" not in
                  sql_of(result).upper(), result.refusal or result.sql)
    for text, needle in PG_PLAIN:
        result = env.translate(text, "postgres")
        sql = sql_of(result) if result.ok else ""
        env.check("postgres: %s keeps its step" % text[:50], result.ok and needle in sql and "LN(" not in sql,
                  result.refusal or sql)
    chain = "SELECT e_flt * 1E-100 * 1E-100 * 1E-100 * 1E-100 * 1E-100 * 1E-100 AS v FROM w_edge"
    result = env.translate(chain, "postgres")
    sql = sql_of(result) if result.ok else ""
    env.check("postgres: a chain of six products has guards four deep (each names its operands twice)", result.ok
              and sql.count("LN(NULLIF(ABS(e_flt), 0))") == 2 ** 3 and sql.count("e_flt") == 2 ** 4
              and len(sql) < 40000, result.refusal or "%d guards, %d bytes" % (sql.count("LN(NULLIF(ABS(e_flt), 0))"),
                                                                             len(sql)))
    result = env.translate("SELECT RAND() * 1E-300 AS v", "postgres")
    env.check("postgres: a step with a value that is new at each evaluation has no guard", result.ok and "LN("
              not in sql_of(result), result.refusal or result.sql)


PG_AVG = (
    ("SELECT AVG(e_flt) AS v FROM w_edge", "CASE WHEN LEAST(ABS(SUM(e_flt)), CAST(1E-300 AS DOUBLE PRECISION)) * "
     "CAST(8.997827589086393E161 AS DOUBLE PRECISION) * CAST(4.4989137945431964E161 AS DOUBLE PRECISION) <= "
     "COUNT(e_flt) THEN SUM(e_flt) * CAST(0E0 AS DOUBLE PRECISION) ELSE SUM(e_flt) / COUNT(e_flt) END"),
    ("SELECT AVG(DISTINCT e_flt) AS v FROM w_edge", "ELSE SUM(DISTINCT e_flt) / COUNT(DISTINCT e_flt) END"),
    ("SELECT AVG(e_flt) OVER (PARTITION BY e_int ORDER BY id) AS v FROM w_edge",
     "ELSE SUM(e_flt) OVER (PARTITION BY e_int ORDER BY id NULLS FIRST) / COUNT(e_flt) OVER (PARTITION BY e_int "
     "ORDER BY id NULLS FIRST) END"),
    ("SELECT AVG(x) AS v FROM (VALUES (1E200), (2E200)) AS t(x)", "ELSE SUM(x) / COUNT(x) END"),
)
PG_AVG_NATIVE = (
    ("SELECT AVG(e_real) AS v FROM w_edge", "AVG(CAST(e_real AS DOUBLE PRECISION))"),
    ("SELECT AVG(CAST(e_int AS float)) AS v FROM w_edge", "AVG(CAST(e_int AS DOUBLE PRECISION))"),
    ("SELECT AVG(RAND()) AS v FROM w_edge", "AVG(( SELECT RANDOM() ))"),
)


def pg_avg(env):
    """Measured on SQL Server 2022 and PostgreSQL 16: PostgreSQL avg(float8) also sums the squares and raised its
    overflow for AVG of (1E200, 2E200) and (1E200, -1E200); SQL Server gives 1.5E200 and 0, and its AVG of a float is
    SUM / COUNT bit for bit. AVG of a float is that quotient on PostgreSQL, with the exact zero test of a sum below
    1E-300 (``x05_pg_float_avg``); an AVG of a real, int, bit, decimal or money source keeps the native avg (its
    squares stay in range), as does a value that is new at each evaluation; Oracle keeps AVG."""
    for text, needle in PG_AVG:
        result = env.translate(text, "postgres")
        sql = sql_of(result) if result.ok else ""
        env.check("postgres: %s is SUM / COUNT" % text[:50], result.ok and needle in sql and "AVG(" not in sql,
                  result.refusal or sql)
        result = env.translate(text, "oracle")
        env.check("oracle: %s keeps AVG" % text[:50], result.ok and "AVG(" in result.sql, result.refusal or result.sql)
    for text, needle in PG_AVG_NATIVE:
        result = env.translate(text, "postgres")
        sql = sql_of(result) if result.ok else ""
        env.check("postgres: %s keeps the native avg" % text[:50], result.ok and needle in sql and "COUNT(" not in sql,
                  result.refusal or sql)


def guard_bounds(env):
    """The bounds of the underflow guard: the logarithm bound below ln(2^-1075) by more than the error of a sum of
    two PostgreSQL LN values (2E-13) and within 1E-12 of it; the EXP bound the first double above ln(2^-1075), the
    last one where SQL Server 2022 EXP gives 0 (measured: EXP(-745.1332191019411E0) is 0, EXP(-745.133219101941E0)
    4.9E-324; the exact result of the first is 4.9E-324, which PostgreSQL gave)."""
    from tsql_translator import tsql_arithmetic
    getcontext().prec = 50
    edge = Decimal(2).ln() * 1075
    gap = Decimal(float(Decimal(tsql_arithmetic.PG_UNDERFLOW_LN))) - edge
    env.check("-PG_UNDERFLOW_LN is ln(2^-1075) less 4E-13 to 1E-12", Decimal("4E-13") < gap < Decimal("1E-12"), gap)
    zero = float(Decimal(tsql_arithmetic.PG_EXP_ZERO))
    env.check("-PG_EXP_ZERO is the first double above ln(2^-1075)", Decimal(zero) < edge
              < Decimal(math.nextafter(zero, math.inf)), (zero, edge))


def avg_bounds(env):
    """The scale of the zero test of AVG: 2^537 and 2^538 as their shortest texts (their product is 2^1075)."""
    from tsql_translator import tsql_arithmetic
    found = (tsql_arithmetic.PG_TWO_537, tsql_arithmetic.PG_TWO_538)
    env.check("PG_TWO_537 and PG_TWO_538 are 2^537 and 2^538", [float(text) for text in found] == [2.0 ** 537, 2.0 ** 538],
              found)


PIVOT_AVG = "SELECT * FROM (SELECT k, x FROM (VALUES (0, 1E200), (0, 2E200)) AS v(k, x)) s PIVOT (AVG(x) FOR k IN " \
            "([0], [1])) p"


def pg_pivot_avg(env):
    """Measured on SQL Server 2022 and PostgreSQL 16: AVG of (1E200, 2E200) in a PIVOT is 1.5E200 on SQL Server, the
    PostgreSQL CASE form of Q18 (``AVG(CASE WHEN k = 0 THEN x END)``) raised the overflow of avg(float8). Q18 applies
    ``x05_pg_float_avg`` to each cell on PostgreSQL; Oracle takes the CASE form with the float exit of each cell, an
    int PIVOT keeps X03."""
    result = env.translate(PIVOT_AVG, "postgres")
    sql = sql_of(result) if result.ok else ""
    env.check("postgres: AVG(float) of a PIVOT is SUM / COUNT", result.ok and "ELSE SUM(CASE WHEN k = 0 THEN x END) / "
              "COUNT(CASE WHEN k = 0 THEN x END) END" in sql and "AVG(" not in sql, result.refusal or sql)
    result = env.translate(PIVOT_AVG, "oracle")
    sql = sql_of(result) if result.ok else ""
    env.check("oracle: AVG(float) of a PIVOT takes the CASE form with the float exit", result.ok and "PIVOT(" not in sql
              and "CASE WHEN AVG(CASE WHEN k = 0 THEN x END) IS NAN OR AVG(CASE WHEN k = 0 THEN x END) IS INFINITE"
              in sql, result.refusal or sql)
    result = env.translate("SELECT * FROM (SELECT e_int % 2 AS k, e_int AS q FROM w_edge) s PIVOT (AVG(q) FOR k IN "
                           "([0], [1])) p", "postgres")
    env.check("postgres: AVG(int) of a PIVOT keeps X03", result.ok and "CAST(DIV(SUM(CASE WHEN k = 0 THEN q END), "
              "COUNT(CASE WHEN k = 0 THEN q END)) AS INT)" in sql_of(result, tight=True), result.refusal or result.sql)


CHECKS = [literal_range, literal_precision, pg_underflow, guard_bounds, pg_avg, avg_bounds, pg_pivot_avg]
