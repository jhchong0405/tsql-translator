"""Static checks of exact numbers and real arithmetic: the rounding of a large float, real beside int, decimal and
float, the number functions of money and bit, PERCENTILE_CONT in binary64, the Oracle NUMBER fetch, and the source of
a derived datetimeoffset. No engine, no database.
"""

import re

from . import source_index
from .helpers import flat, refused, sql_of, tool
from .source_index import calls_of


def exact_big(env):
    """A float of 2^52 and up is an integer, which the exact round of a target cut to 15 (PostgreSQL CAST AS NUMERIC)
    or 17 (Oracle CAST AS NUMBER) digits: ROUND(4503599627370497E0, 0) gave 4503599627370500 on PostgreSQL. The
    integer is ``x / 2^j`` (below 2^55, exact in a BIGINT or a NUMBER) times the exact 2^j; STR rounds the value to
    17 significant digits as SQL Server writes it (STR(POWER(2E0, 57), 25) is 144115188075855870
    TO_CHAR EEEE digits of every STR value on PostgreSQL)."""
    from sqlglot import exp
    from tsql_translator import tsql_numbers
    oracle = flat(tsql_numbers.exact_round_oracle(exp.column("x"), 4).sql(dialect="oracle"))
    env.check("oracle: the exact round of |x| >= 2^52 reads the exact integer",
              "WHEN ABS(x) >= 4503599627370496 THEN ROUND(CAST(x / POWER(2D, FLOOR(LOG(2, ABS(x))) - 53) AS NUMBER) * "
              "POWER(2, CAST(FLOOR(LOG(2, ABS(x))) - 53 AS NUMBER)), 4)" in oracle, oracle)
    env.check("oracle: 0 and the tiny values round as they are",
              "WHEN x = 0 OR ABS(x) < 1E-100 THEN ROUND(CAST(x AS NUMBER), 4)" in oracle, oracle)
    result = env.translate("SELECT ROUND(CAST(4503599627370497 AS float), 0) AS v", "postgres")
    sql = sql_of(result) if result.ok else ""
    env.check("postgres: ROUND(float of 2^52 and up, n) reads the exact integer", result.ok
              and ">= 4503599627370496 THEN ROUND( CAST(CAST(CAST(4503599627370497 AS DOUBLE PRECISION) / POWER("
              in sql and "- 53 AS INT) ) AS BIGINT) AS DECIMAL) * POWER( CAST(2 AS DECIMAL)," in sql
              and "OR ABS(CAST(4503599627370497 AS DOUBLE PRECISION)) >= 4503599627370496 THEN ROUND(CAST(" not in sql,
              result.refusal or sql)
    result = env.translate("SELECT STR(POWER(CAST(2 AS float), 57), 25) AS v", "postgres")
    sql = sql_of(result) if result.ok else ""
    env.check("postgres: STR rounds the integer to 17 significant digits", result.ok
              and "ROUND( CAST(TO_CHAR(POWER(CAST(2 AS DOUBLE PRECISION), 57), '9.9999999999999999EEEE') AS DECIMAL), "
              "0 )" in sql, result.refusal or sql)
    result = env.translate("SELECT STR(1.5E17 + 8, 25) AS v", "postgres")
    sql = sql_of(result) if result.ok else ""
    env.check("postgres: STR reads the whole value of a sum (the TO_CHAR argument)", result.ok
              and "CAST(TO_CHAR(CAST(1.5E17 AS DOUBLE PRECISION) + 8, '9.9999999999999999EEEE') AS DECIMAL)" in sql,
              result.refusal or sql)


REAL_WIDENED = (
    "DECLARE @r real = 16777217; SELECT 1 AS v WHERE CAST(@r AS float) = 16777217",
    "DECLARE @r real = 16777217; SELECT 1 AS v WHERE CONVERT(float, @r) = 16777217",
    "DECLARE @r real = 16777217; SELECT 1 AS v WHERE CAST(@r AS float(53)) = 16777217",
    "DECLARE @r real = 16777217; SELECT 1 AS v WHERE -CAST(@r AS float) = -16777217",
    "DECLARE @r real = 16777217; SELECT 1 AS v WHERE (CAST((@r) AS float)) = 16777217",
)


def real_widening(env):
    """An
    explicit CAST or CONVERT of a real value to float(53) widens it, and the int partner of the compare stays an int
    (CAST(@r AS float) = 16777217 is false for DECLARE @r real = 16777217); a CAST to real keeps the real value (its
    type mark is real), and so does the lowered PostgreSQL CAST of the folded value (the walker keeps its mark)."""
    for target in env.targets:
        for text in REAL_WIDENED:
            result = env.translate(text, target)
            sql = sql_of(result) if result.ok else ""
            env.check("%s: %s keeps the int partner" % (target, text[30:]), result.ok and "16777217" in sql,
                      result.refusal or sql)
        for text in ("DECLARE @r real = 16777217; SELECT 1 AS v WHERE CAST(@r AS real) = 16777217",
                     "DECLARE @r real = 16777217; SELECT 1 AS v WHERE @r = 16777217"):
            if target == "oracle" and "AS real" in text:
                result = env.translate(text, target)
                env.check("oracle: CAST(@r AS real) is a BINARY_FLOAT (Oracle compares the NUMBER partner as one)",
                          result.ok and "TO_BINARY_FLOAT(16777216.0E0F) = 16777217" in sql_of(result),
                          result.refusal or result.sql)
                continue
            result = env.translate(text, target)
            sql = sql_of(result) if result.ok else ""
            env.check("%s: %s compares binary32 values" % (target, text[30:]), result.ok
                      and ("AS REAL) = CAST(16777217 AS REAL)" in sql if target == "postgres"
                           else "16777216.0E0F = 16777217" in sql), result.refusal or sql)
        result = env.translate("DECLARE @r real = 0.1; SELECT 1 AS v WHERE CAST(@r AS float) IN (0.1, 2)", target)
        sql = sql_of(result) if result.ok else ""
        env.check("%s: IN of a widened real keeps its decimal items" % target, result.ok and "IN (0.1, 2)" in sql,
                  result.refusal or sql)
    from sqlglot import exp

    from tsql_translator import tsql
    from tsql_translator import tsql_base
    marks = {"tsql_assign_pending": "pending", "tsql_slot": "slot", "tsql_v01_real": True}
    root = exp.Select(expressions=[exp.Literal.number(1)])
    root.expressions[0].meta.update(marks)
    rule = tsql_base.Rule("ZZ9", lambda node, rc: exp.Literal.number(2), nodes=(exp.Literal,))
    new = tsql_base.walk(root, [rule], tsql_base.RuleContext("postgres", "read", tsql.Options(), None)).expressions[0]
    kept = {key: new.meta_get(key) for key in marks}
    env.check("the walker keeps the real mark of a replaced value", new.name == "2" and kept == marks, (new, kept))


def console_fetch(env):
    """The judge reads every Oracle NUMBER value as a Decimal (``oracle_binds.oracle_number_var``), for every
    precision and scale, also NUMBER(38,0), which Oracle gives a CASE of decimals (the default fetch gave the float of
    12345678901234567.89 as 12345678901234568, measured)."""
    import decimal
    try:
        import oracledb
    except ImportError:
        env.not_run("the Oracle NUMBER fetch rule", "the driver oracledb is not installed")
        return
    binds = tool("oracle_binds")

    class Meta:
        def __init__(self, code, precision, scale):
            self.type_code, self.precision, self.scale = code, precision, scale

    class Cursor:
        arraysize = 7

        def var(self, kind, arraysize=None):
            return (kind, arraysize)
    for precision, scale in ((38, 0), (10, 0), (19, 0), (0, -127), (5, -2), (12, 2), (None, None)):
        got = binds.oracle_number_var(Cursor(), Meta(oracledb.DB_TYPE_NUMBER, precision, scale))
        env.check("NUMBER(%s,%s) is fetched as a Decimal" % (precision, scale), got == (decimal.Decimal, 7), got)
    env.check("BINARY_DOUBLE keeps the default fetch",
              binds.oracle_number_var(Cursor(), Meta(oracledb.DB_TYPE_BINARY_DOUBLE, None, None)) is None)
    source = env.source("tests/engines/tsql_engine.py")
    env.check("the judge connection fetches with the rule",
              "self.raw.outputtypehandler = console_number_rule()" in source and "fetch_decimals" not in source)
    engine = tool("tsql_engine")
    rule = engine.console_number_rule()
    env.check("the judge rule is oracle_number_var of tests/engines/oracle_binds.py",
              rule.__name__ == "oracle_number_var" and rule.__code__.co_filename == str(
                  env.tool_dir / "tests" / "engines" / "oracle_binds.py"), rule.__code__.co_filename)


DTO_CHAINS = (
    "WITH c AS (SELECT CAST('2024-01-01 00:00:00+08:00' AS datetimeoffset(0)) x), d AS (SELECT x FROM c) "
    "SELECT CAST(x AS date) v FROM d",
    "WITH c AS (SELECT CAST('2024-02-29 13:45:10.123 +08:00' AS datetimeoffset(3)) x), d AS (SELECT x FROM c), "
    "e AS (SELECT d.x AS y FROM d) SELECT CAST(y AS datetime) v FROM e",
    "SELECT CAST(o.x AS date) v FROM (SELECT i.x FROM (SELECT CAST('2024-01-01 23:30:00 -05:00' AS "
    "datetimeoffset(0)) AS x) i) o",
    "WITH c AS (SELECT CAST('2024-01-01 00:00:00+08:00' AS datetimeoffset(0)) x), d AS (SELECT x FROM c) "
    "SELECT CAST((SELECT x FROM d) AS date) v",
    "WITH c AS (SELECT CAST('2024-01-01 13:45:10.1234567 +08:00' AS datetimeoffset(7)) x), d AS (SELECT x AS z FROM "
    "c) SELECT CAST(z AS time(3)) v FROM d",
)


def dto_lineage(env):
    """On Oracle the conversion of a derived
    datetimeoffset to a date type follows the binding resolver through every intermediate column (a CTE chain,
    nested derived tables, a scalar subquery of a CTE) to the text that an inner SELECT showed, and reads its wall
    time from that text; a source behind * (no lineage) is refused, not the native CAST of the text (ORA-01843)."""
    for text in DTO_CHAINS:
        result = env.translate(text, "oracle")
        sql = sql_of(result) if result.ok else ""
        env.check("oracle: %s reads the shown text" % text[-60:], result.ok
                  and "TO_TIMESTAMP(REGEXP_REPLACE(" in sql
                  and not re.search(r"CAST\((\w+\.)?[xyz] AS TIMESTAMP\(9\)\)", sql), result.refusal or sql)
    result = env.translate("WITH c AS (SELECT CAST('2024-01-01 00:00:00+08:00' AS datetimeoffset(0)) x), d AS "
                           "(SELECT * FROM c) SELECT CAST(x AS date) v FROM d", "oracle")
    env.check("oracle: a datetimeoffset behind * is refused", not result.ok and result.refusal.id == "R25"
              and "cannot follow" in result.refusal.message, result.refusal or result.sql)
    result = env.translate("SELECT CAST(TODATETIMEOFFSET(s_dt2, '+05:00') AS date) AS v FROM w_matrix", "oracle")
    env.check("oracle: a datetimeoffset expression keeps the native conversion", result.ok
              and "AS TIMESTAMP(9))" in sql_of(result), result.refusal or result.sql)


DTO_C = ("WITH c AS (SELECT CAST('2024-01-01 13:00:00+08:00' AS datetimeoffset(0)) x UNION ALL SELECT "
         "CAST('2024-01-01 05:00:00+00:00' AS datetimeoffset(0))) ")
DTO_TEXT_REFUSED = (
    DTO_C + "SELECT COUNT(*) AS n FROM c GROUP BY x",
    DTO_C + "SELECT COUNT(DISTINCT x) AS n FROM c",
    DTO_C + "SELECT COUNT(*) AS n FROM c a JOIN c b ON a.x = b.x",
    DTO_C + "SELECT x, ROW_NUMBER() OVER (ORDER BY x) AS r FROM c",
    DTO_C + "SELECT TOP 1 x FROM c ORDER BY x",
    DTO_C + "SELECT DISTINCT x FROM c",
    "SELECT CAST('2024-01-01 13:00:00+08:00' AS datetimeoffset(0)) AS x UNION SELECT "
    "CAST('2024-01-01 05:00:00+00:00' AS datetimeoffset(0))",
    "SELECT CAST('2024-01-01 13:00:00+08:00' AS datetimeoffset(0)) AS x UNION ALL SELECT "
    "CAST('2024-01-01 06:00:00+00:00' AS datetimeoffset(0)) ORDER BY x",
    "SELECT CAST('2024-01-01 13:00:00+08:00' AS datetimeoffset(0)) AS x UNION ALL SELECT "
    "CAST('2024-01-01 06:00:00+00:00' AS datetimeoffset(0)) ORDER BY 1",
)
DTO_TEXT_KEPT = (
    DTO_C + "SELECT x FROM c",
    DTO_C + "SELECT COUNT(x) AS n FROM c WHERE x IS NOT NULL",
    DTO_C + "SELECT CAST(x AS date) AS v FROM c",
    "SELECT CAST('2024-01-01 13:00:00+08:00' AS datetimeoffset(0)) AS x UNION ALL SELECT "
    "CAST('2024-01-01 06:00:00+00:00' AS datetimeoffset(0))",
)


def dto_text_uses(env):
    """Measured on SQL Server 2022 and Oracle XE: on Oracle a
    datetimeoffset that a derived table, a CTE or the result shows is the SQL Server text, which compares, sorts,
    groups and removes duplicates as a text (GROUP BY, COUNT(DISTINCT), a join, ROW_NUMBER() OVER (ORDER BY ..),
    UNION, DISTINCT and ORDER BY gave other rows than SQL Server, which compares the instant): R25. The text stays as
    an output, under IS NULL and COUNT and in the conversion to a date type. A datetimeoffset of a VALUES table in an
    output column is R42 (Oracle showed it without the offset)."""
    for text in DTO_TEXT_REFUSED:
        result = env.translate(text, "oracle")
        env.check("oracle: %s is refused" % text[-70:], not result.ok and result.refusal.id == "R25"
                  and "instant" in result.refusal.message, result.refusal or result.sql)
    for text in DTO_TEXT_KEPT:
        result = env.translate(text, "oracle")
        env.check("oracle: %s translates" % text[-70:], result.ok, result.refusal)
    for text in ("SELECT x FROM (VALUES (CAST('2024-01-01 13:00:00+08:00' AS datetimeoffset(0)))) t(x)",
                 "SELECT DISTINCT x FROM (VALUES (CAST('2024-01-01 13:00:00+08:00' AS datetimeoffset(0)))) t(x)"):
        result = env.translate(text, "oracle")
        env.check("oracle: %s is R42" % text[:40], not result.ok and result.refusal.id == "R42",
                  result.refusal or result.sql)


def function_typer(env):
    """The typer reads ``function_result_type`` for SIGN, DEGREES and RADIANS too."""
    from tsql_translator import tsql_types
    from sqlglot import exp
    for cls in (exp.Sign, exp.Degrees, exp.Radians, exp.Round, exp.Ceil, exp.Floor, exp.Abs, exp.Pow):
        env.check("%s is typed through function_result_type" % cls.__name__, issubclass(cls, tsql_types.TYPE_MEMO_CLASSES))
    result = env.translate("SELECT DEGREES(e_bit) / 7 AS w FROM w_edge", "postgres")
    sql = sql_of(result) if result.ok else ""
    env.check("postgres: DEGREES of a bit is no int", result.ok and "TRUNC(" not in sql and "AS INT) / 7" not in sql,
              result.refusal or sql)


NUMBER_RESULTS = (
    ("SELECT ROUND(CAST(922337203685477.5807 AS money), -1) AS v", "both",
     "BETWEEN -922337203685477.5808 AND 922337203685477.5807"),
    ("SELECT CEILING(e_mon) AS v FROM w_edge", "both", "BETWEEN -922337203685477.5808 AND 922337203685477.5807"),
    ("SELECT FLOOR(e_mon) AS v FROM w_edge", "both", "BETWEEN -922337203685477.5808 AND 922337203685477.5807"),
    ("SELECT ABS(e_mon) AS v FROM w_edge", "both", "BETWEEN -922337203685477.5808 AND 922337203685477.5807"),
    ("SELECT ROUND(e_smon, -1) AS v FROM w_edge", "postgres", "END AS DECIMAL(19, 4)) AS v"),
    ("SELECT SIGN(CAST(-2.5 AS decimal(5,2))) AS v", "postgres", "CAST(SIGN(CAST(-2.5 AS DECIMAL(5, 2))) AS DECIMAL(5, 2))"),
    ("SELECT SIGN(e_mon) AS v FROM w_edge", "postgres", "CAST(SIGN(e_mon) AS DECIMAL(19, 4))"),
    ("SELECT ROUND(e_dec, -1) AS v FROM w_edge", "oracle", "CAST(ROUND(E_DEC, -1) AS NUMBER(7, 2))"),
    ("SELECT ROUND(e_dec, -1) AS v FROM w_edge", "postgres", "CAST(ROUND(e_dec, -1) AS DECIMAL(7, 2))"),
    ("SELECT ROUND(CAST(123.4567 AS money), 2, 1) AS v", "postgres", "AS DECIMAL(19, 4)) AS v"),
    ("SELECT DEGREES(e_dec) AS v FROM w_edge", "oracle", "AS NUMBER(38, 18)) AS \"v\""),
    ("SELECT RADIANS(e_dec) / 7 AS v FROM w_edge", "postgres", "AS DECIMAL(38, 18))"),
    ("SELECT RADIANS(e_mon) AS v FROM w_edge", "both", "BETWEEN -922337203685477.5808 AND 922337203685477.5807"),
    ("SELECT RADIANS(e_bi) / 7 AS v FROM w_edge", "oracle", ") / POWER(2D, FLOOR(LOG(2, ABS(TRUNC(TO_BINARY_DOUBLE(E_BI)"),
)


def number_results(env):
    """The function grid (measured on SQL Server 2022): ROUND, CEILING, FLOOR and ABS of money raise Msg 8115
    past the money range (ROUND(CAST(922337203685477.5807 AS money), -1); both targets gave 922337203685480), ROUND of
    a decimal(p,s) past its precision, and PostgreSQL showed the scale of its own result (ROUND(214748.3647 of
    smallmoney, -1) 214750, SIGN(-2.5 of decimal(5,2)) -1): ``number_result`` (also for ROUND(x, n, 1), X19).
    DEGREES and RADIANS of a decimal are decimal(38,18) and of money money, the float product rounded as SQL Server
    rounds a float to a decimal (``float_to_decimal``: Oracle and PostgreSQL CAST a 15-17 digit text; RADIANS of the
    largest money was 16097821017949.1620 and .2000 for .1621); of a bigint the exact integer on Oracle (CAST AS NUMBER
    keeps 17 digits)."""
    for text, where, needle in NUMBER_RESULTS:
        for target in env.targets if where == "both" else (where,):
            result = env.translate(text, target)
            sql = sql_of(result) if result.ok else ""
            env.check("%s: %s has %s" % (target, text[:60], needle[:50]), result.ok and needle in sql,
                      result.refusal or sql)
    from sqlglot import exp
    from tsql_translator import tsql_numbers
    text = flat(tsql_numbers.exact_round(exp.column("x"), exp.Literal.number(4)).sql(dialect="postgres"), tight=True)
    env.check("the exact round multiplies by 10^-n (a NUMERIC division keeps about 16 digits)",
              "* POWER(CAST(10 AS DECIMAL), -4)" in text and "/ POWER(CAST(10 AS DECIMAL)" not in text, text)
    missing = [name for name in ("x20_number_result", "x19_round_truncate")
               if "number_result" not in calls_of(source_index.function(name))]
    env.check("number_result is the form of X20 and X19", not missing, missing)


BIT_FUNCTIONS = ("ROUND(%s, -1)", "CEILING(%s)", "FLOOR(%s)", "SIGN(%s)", "ABS(%s)", "POWER(%s, 2)", "SQUARE(%s)",
                 "ROUND(%s, 0, 1)")


def bit_functions(env):
    """The function grid (measured on SQL Server 2022): ROUND, CEILING, FLOOR, SIGN, ABS, POWER and SQUARE
    of a bit return float (ABS(CAST(1 AS bit)) / 7 is 0.14285714285714285): the function of the integer value of the
    bit in the double type of the target (PostgreSQL has no function of a boolean, round(boolean, integer) does not
    exist; the Oracle NUMBER divided as an integer, ABS(1) / 7 was 0); DEGREES and RADIANS of a PostgreSQL boolean go
    through INT. CEILING and FLOOR of an integer are the integer on PostgreSQL (CEIL(9223372036854775807) resolved to
    double precision: bigint out of range)."""
    for template in BIT_FUNCTIONS:
        text = "SELECT %s / 7 AS w FROM w_edge" % (template % "e_bit")
        result = env.translate(text, "oracle")
        sql = sql_of(result) if result.ok else ""
        env.check("oracle: %s is a BINARY_DOUBLE" % text[7:40], result.ok and "TO_BINARY_DOUBLE(" in sql
                  and "TRUNC(" not in sql, result.refusal or sql)
        result = env.translate(text, "postgres")
        sql = sql_of(result) if result.ok else ""
        env.check("postgres: %s reads the integer of the bit" % text[7:40], result.ok and "CAST(e_bit AS INT)" in sql
                  and "AS DOUBLE PRECISION) / 7" in sql, result.refusal or sql)
    for text in ("SELECT DEGREES(e_bit) / 7 AS w FROM w_edge", "SELECT RADIANS(e_bit) / 7 AS w FROM w_edge"):
        result = env.translate(text, "postgres")
        sql = sql_of(result) if result.ok else ""
        env.check("postgres: %s reads the integer of the bit" % text[7:30], result.ok and
                  "CAST(CAST(e_bit AS INT) AS DOUBLE PRECISION) * CAST(" in sql, result.refusal or sql)
    for text, needle in (("SELECT CEILING(e_bi) AS v FROM w_edge", "SELECT CAST(e_bi AS BIGINT) AS v"),
                         ("SELECT FLOOR(e_si) AS v FROM w_edge", "SELECT CAST(e_si AS INT) AS v")):
        result = env.translate(text, "postgres")
        sql = sql_of(result) if result.ok else ""
        env.check("postgres: %s is the integer" % text[7:20], result.ok and needle in sql, result.refusal or sql)


REAL_FORMS = (
    ("SELECT e_real + 1 AS v FROM w_edge", "postgres", "e_real + CAST(1 AS REAL)"),
    ("SELECT e_real * 1.5 AS v FROM w_edge", "postgres", "e_real * CAST(1.5 AS REAL)"),
    ("SELECT id FROM w_edge WHERE e_real = 0.1", "postgres", "e_real = CAST(0.1 AS REAL)"),
    ("SELECT id FROM w_edge WHERE e_real IN (0.1, 0.2)", "postgres", "IN (CAST(0.1 AS REAL), CAST(0.2 AS REAL))"),
    ("SELECT e_real + e_mon AS v FROM w_edge", "postgres", "e_real + CAST(e_mon AS REAL)"),
    ("SELECT e_real + 0.1E0 AS v FROM w_edge", "postgres", "e_real + CAST(0.1E0 AS DOUBLE PRECISION)"),
    ("SELECT SUM(e_real) AS v FROM w_edge", "postgres", "SUM(CAST(e_real AS DOUBLE PRECISION))"),
    ("SELECT AVG(e_real) OVER () AS v FROM w_edge", "postgres", "AVG(CAST(e_real AS DOUBLE PRECISION)) OVER ()"),
    ("SELECT SUM(e_real) AS v FROM w_edge", "oracle", "SUM(TO_BINARY_DOUBLE(E_REAL))"),
    ("SELECT STDEV(e_real) AS v FROM w_edge", "oracle", "STDDEV_SAMP(TO_BINARY_DOUBLE(E_REAL))"),
    ("SELECT VARP(e_real) AS v FROM w_edge", "oracle", "VAR_POP(TO_BINARY_DOUBLE(E_REAL))"),
    ("DECLARE @r real = 0.1; SELECT @r * 1.5 AS v", "oracle", "0.10000000149011612E0F * 1.5"),
    ("DECLARE @r real = 0.1; SELECT @r * 1.5 AS v", "postgres", "AS REAL) * CAST(1.5 AS REAL)"),
    ("DECLARE @r real = 3E38; SELECT @r * 10 AS v", "oracle", "IS INFINITE"),
)


def real_values(env):
    """Real op int, decimal, money or bit is real
    (``_arith_type``; real op float(53) is float). PostgreSQL computes it in real with CAST(x AS REAL) of the other
    operand (``x05_real_operands``; real + integer was float48pl), Oracle in BINARY_FLOAT (a real variable is a
    BINARY_FLOAT literal, the float exit guard catches its Infinity). SUM, AVG, STDEV and VAR of real are float and
    add binary64 values (``x05_real_aggregate``)."""
    for text, target, needle in REAL_FORMS:
        result = env.translate(text, target)
        sql = sql_of(result) if result.ok else ""
        env.check("%s: %s has %s" % (target, text[:50], needle[:45]), result.ok and needle in sql,
                  result.refusal or sql)
    from tsql_translator import tsql_base
    real, double = (tsql_base.is_real(tsql_base.build_type(name)) for name in ("real", "float"))
    env.check("real + int is typed real", real and not double)
    for target in env.targets:
        result = env.translate("DECLARE @v real = (SELECT AVG(unit_price) FROM products); SELECT @v AS v", target)
        by_table = refused(result, "to float(24)")
        env.check("%s: a real variable of a query value is the binary32 of the value, or the "
                  "conversion table refuses its real" % target,
                  (result.ok and ("TO_BINARY_FLOAT(" if target == "oracle" else "AS REAL)") in sql_of(result))
                  or by_table, result.refusal or result.sql)


def percentile_cont(env):
    """measured on SQL Server 2022, 72 of 72 cells of six
    value sets and twelve fractions: PERCENTILE_CONT is (CRN - RN) * a + (RN - FRN) * b in binary64 with RN = 1 + P
    * (N - 1) over the sorted values that are not NULL. PostgreSQL interpolated a + f * (b - a) (34 cells differed,
    (-1.7E308, 1.7E308) gave Infinity), Oracle differed in 11: PostgreSQL computes the formula over the array of the
    partition, Oracle over NTH_VALUE of a derived table with COUNT; a join stays refused."""
    text = ("SELECT product_id, PERCENTILE_CONT(0.37) WITHIN GROUP (ORDER BY rating DESC) OVER (PARTITION BY "
            "parent_id) AS v FROM products")
    for target, needles in (("postgres", ("( CEIL(q.rn) - q.rn ) * q.s[", "CAST(0.37 AS DOUBLE PRECISION) * ( COUNT(u.v) - 1 ) + 1",
                                          "FILTER(WHERE NOT u.v IS NULL)", "ORDER BY u.v DESC")),
                            ("oracle", ("NTH_VALUE( TO_BINARY_DOUBLE(RATING), GREATEST(FLOOR(",
                                        "ORDER BY RATING DESC NULLS LAST ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED "
                                        "FOLLOWING", "COUNT(RATING) OVER (PARTITION BY PARENT_ID) AS n__",
                                        "TO_BINARY_DOUBLE(0.37) * ( PRODUCTS.n__ - 1 ) + 1"))):
        result = env.translate(text, target)
        sql = sql_of(result) if result.ok else ""
        for needle in needles:
            env.check("%s: PERCENTILE_CONT has %s" % (target, needle[:50]), result.ok and needle in sql,
                      result.refusal or sql)
        env.check("%s: no native PERCENTILE_CONT" % target, result.ok and "PERCENTILE_CONT(" not in sql.upper(),
                  sql[:300])
    for target in env.targets:
        result = env.translate("SELECT p.product_id, PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY p.rating) OVER () AS "
                               "v FROM products p JOIN products q ON q.product_id = p.product_id", target)
        env.check("%s: PERCENTILE_CONT with a join is refused" % target, refused(result),
                  result.refusal or result.sql)


CHECKS = [exact_big, real_widening, console_fetch, dto_lineage, dto_text_uses, function_typer, number_results,
          bit_functions, real_values, percentile_cont]
