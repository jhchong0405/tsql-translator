"""Static checks of real variables, of the fraction of PERCENTILE_CONT and its star columns, of the reads of a
datetimeoffset text, of POWER of a decimal, and of the stored form of a bit column. No engine, no database.
"""

import decimal
import math
import sys
from fractions import Fraction

from . import source_index
from .helpers import absent, refused, sql_of


def _table_refusal(result):
    """True for a refusal of the conversion table of a source to real."""
    return refused(result, "to float(24)") and refused(result, "no tested translation")


def _facts(env):
    path = str(env.tool_dir)
    if path not in sys.path:
        sys.path.insert(0, path)
    from tsql_translator import tsql_facts
    return tsql_facts


def real_variable_target(env):
    """A real variable whose value V01 does not fold is the binary32 of
    its value at every V01 cast site (``_v01_target_type``: the T-SQL real, REAL on PostgreSQL, TO_BINARY_FLOAT on
    Oracle), also a NULL real variable and a value that the table keeps; the earlier interim refusal is gone. A
    source that the conversion table does not certify for real is refused by the table, never written as a double."""
    forms = {"oracle": "TO_BINARY_FLOAT(", "postgres": "AS REAL)"}
    for target in env.targets:
        for text, refusing in (
                ("DECLARE @v real = (SELECT AVG(unit_price) FROM products); SELECT @v AS v", "oracle"),
                ("DECLARE @v real; SET @v = (SELECT MAX(product_id) FROM products); SELECT @v AS v", None),
                ("DECLARE @v real; SELECT @v = unit_price FROM products WHERE product_id = 3; SELECT @v AS v",
                 "oracle"),
                ("DECLARE @v real = 2; SET @v = (SELECT COUNT(*) FROM products) * @v; SELECT @v AS v", None)):
            result = env.translate(text, target)
            sql = sql_of(result) if result.ok else ""
            env.check("%s: %s is a binary32 value, or refused by the conversion table" % (target, text[:60]),
                      _table_refusal(result) if target == refusing else
                      sql.startswith("SELECT TO_BINARY_FLOAT(") if target == "oracle" else
                      sql.endswith("AS REAL) AS v"), result.refusal or sql)
        result = env.translate("DECLARE @v real; SELECT @v AS v", target)
        sql = sql_of(result) if result.ok else ""
        env.check("%s: a NULL real variable is a binary32 NULL" % target, result.ok and (
            "TO_BINARY_FLOAT(NULL)" in sql if target == "oracle" else "CAST(NULL AS REAL)" in sql),
            result.refusal or sql)
        result = env.translate("DECLARE @v real = (SELECT MAX(rating) FROM products); SELECT @v AS v", target)
        sql = sql_of(result) if result.ok else ""
        env.check("%s: a float value of a real variable is refused by the table or written as binary32" % target,
                  forms[target] in sql,
                  result.refusal or sql)
        result = env.translate("DECLARE @v float = (SELECT AVG(unit_price) FROM products); SELECT @v AS v", target)
        sql = sql_of(result) if result.ok else ""
        env.check("%s: a float(53) variable stays a double" % target, result.ok and "REAL" not in sql
                  and "BINARY_FLOAT" not in sql, result.refusal or sql)
    found = [name for name in source_index.modules() if "the target would keep a double" in source_index.text_of(name)]
    env.check("the interim refusal of a real variable is gone", not found, found)


PERCENTILE = "SELECT %s(%s) WITHIN GROUP (ORDER BY x) OVER () AS p FROM (VALUES (10),(20)) t(x)"
FRACTIONS_KEPT = ("CAST(1.1 AS decimal(2,0))", "3 / 2", "1 / 2", "0.5E0", "CAST(0.25 AS real)",
                  "CONVERT(decimal(3,2), 0.555)", "CAST(1.5 AS int)", "CAST(-0.5 AS int)", "CAST(1.004 AS decimal(3,2))",
                  "1 - 0.75E0", "CAST(1 AS decimal(5,2)) / 4")
FRACTIONS_REFUSED = {("oracle", "CAST(0.25 AS real)")}
FRACTIONS_RANGE = ("2 / 1.9999999", "2 / 1.99999999999", "TRY_CAST(300 AS tinyint)", "1.0 + 1", "CAST(5 AS "
                   "decimal(5,2)) / 4")
FRACTIONS_UNFOLDED = ("SQRT(0.25)", "RAND()", "CONVERT(float, '0.5')")


def percentile_fraction(env):
    """The fraction is folded with the SQL Server types before P9 (``percentile_fractions``, ``_typed_fraction``):
    CAST(1.1 AS decimal(2,0)) is 1 and 3 / 2 is 1 (PERCENTILE_CONT 20.0), 1 / 2 is 0 (10.0), CONVERT(decimal(3,2),
    0.555) is 0.56 (15.6), CAST(1.004 AS decimal(3,2)) is 1.00 (20.0); 2 / 1.9999999 is 1.000000050 (Msg 8727). A
    fraction that the fold does not evaluate is refused, not guarded at run time (SQRT(0.25) and CONVERT(float, '0.5')
    give 15.0 on SQL Server: friction, by the decision)."""
    for target in env.targets:
        for text in FRACTIONS_KEPT:
            result = env.translate(PERCENTILE % ("PERCENTILE_CONT", text), target)
            env.check("%s: PERCENTILE_CONT(%s) translates, or the conversion table refuses its real" % (target, text),
                      _table_refusal(result) if (target, text) in FRACTIONS_REFUSED else result.ok, result.refusal)
        for text in FRACTIONS_RANGE:
            result = env.translate(PERCENTILE % ("PERCENTILE_CONT", text), target)
            env.check("%s: PERCENTILE_CONT(%s) is outside [0, 1] (Msg 8727)" % (target, text), not result.ok
                      and "outside of range [0, 1]" in result.refusal.message, result.refusal or result.sql)
        for text in FRACTIONS_UNFOLDED + ("@f",):
            prefix = "DECLARE @f float = (SELECT MAX(rating) FROM products); " if text == "@f" else ""
            result = env.translate(prefix + PERCENTILE % ("PERCENTILE_CONT", text), target)
            env.check("%s: PERCENTILE_CONT(%s) that the fold does not evaluate is refused" % (target, text),
                      not result.ok and "cannot evaluate as a constant" in result.refusal.message,
                      result.refusal or result.sql)
        result = env.translate(PERCENTILE % ("PERCENTILE_CONT", "1 / 0"), target)
        env.check("%s: PERCENTILE_CONT(1 / 0) is refused with the error of SQL Server" % target, not result.ok
                  and "Msg 8134" in result.refusal.message, result.refusal or result.sql)
    env.check("the run-time guard of the fraction is gone", absent("_percentile_guard") and absent("_constant_number"))


STAR_FORMS = (
    ("SELECT *, PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY x) OVER () AS p FROM (VALUES (10,1),(20,2)) t(x,[MiXeD])",
     {"postgres": ('SELECT t.x, t."MiXeD", ( SELECT', 'SELECT t.x, t."MiXeD", ARRAY_AGG(', 't(x, "MiXeD")'),
      "oracle": ("SELECT t.x, t.MiXeD, CASE", "SELECT t.x, t.MiXeD, COUNT(", "1 AS MiXeD")}),
    ("SELECT *, PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY x) OVER () AS p FROM (VALUES (10,1),(20,2)) t(x,[a b])",
     {"postgres": ('SELECT t.x, t."a b", ( SELECT', 'SELECT t.x, t."a b", ARRAY_AGG('),
      "oracle": ('SELECT t.x, t."a b", CASE', 'SELECT t.x, t."a b", COUNT(')}),
    ("SELECT *, PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY x) OVER () AS p FROM (VALUES (10,1),(20,2)) t(x,[select])",
     {"postgres": ('SELECT t.x, t."select", ( SELECT', 'SELECT t.x, t."select", ARRAY_AGG('),
      "oracle": ('SELECT t.x, t."select", CASE', 'SELECT t.x, t."select", COUNT(', '1 AS "select"')}),
    ("SELECT t.*, PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY rating) OVER () AS p FROM products t",
     {"postgres": ("SELECT t.product_id, t.parent_id, ", "t.launched_on, ( SELECT", "t.launched_on, ARRAY_AGG("),
      "oracle": ("SELECT t.PRODUCT_ID, t.PARENT_ID, ", "t.LAUNCHED_ON, CASE", "t.LAUNCHED_ON, COUNT(")}),
)


def percentile_star_names(env):
    """The columns that ``*`` stands for next to PERCENTILE .. OVER are written
    like their definition (``_source_ref``: the rename pass copies the spelling of a VALUES column list, a derived
    alias or a catalogue column), in the derived table of the rewrite (its select lists them, so the outer
    references read their spelling) and in the outer select: a quoted mixed-case name, a name with a blank and a
    reserved word (PostgreSQL wrote ``t.MiXeD`` for ``"MiXeD"``, Oracle ``t.select`` for ``"select"``)."""
    for text, needles in STAR_FORMS:
        for target in env.targets:
            result = env.translate(text, target)
            sql = sql_of(result) if result.ok else ""
            for needle in needles[target]:
                env.check("%s: %s has %s" % (target, text[-40:], needle), result.ok and needle in sql,
                          result.refusal or sql[:400])


DTO_C = "WITH c AS (SELECT CAST('2024-01-01 13:00:00+08:00' AS datetimeoffset(0)) x) "
DTO_READS = ("SELECT DATEPART(hour, x) AS v FROM c", "SELECT CAST(x AS varchar(40)) AS v FROM c",
             "SELECT CONVERT(varchar(40), x) AS v FROM c", "SELECT CAST(x AS nvarchar(40)) AS v FROM c",
             "SELECT DATENAME(hour, x) AS v FROM c", "SELECT YEAR(x) AS v FROM c", "SELECT DAY(x) AS v FROM c",
             "SELECT DATEDIFF(hour, x, x) AS v FROM c", "SELECT FORMAT(x, 'yyyy') AS v FROM c",
             "SELECT EOMONTH(x) AS v FROM c", "SELECT TODATETIMEOFFSET(x, '+01:00') AS v FROM c",
             "SELECT DATEPART(tz, x) AS v FROM c")
DTO_KEPT = ("SELECT x AS v FROM c", "SELECT CAST(x AS date) AS v FROM c", "SELECT CAST(x AS datetime2(3)) AS v FROM c",
            "SELECT CAST(x AS datetime) AS v FROM c", "SELECT CAST(x AS time) AS v FROM c",
            "SELECT COUNT(x) AS v FROM c WHERE x IS NOT NULL")


def dto_text_reads(env):
    """On Oracle a datetimeoffset that a derived table or CTE shows is the
    SQL Server text; DATEPART read it as a timestamp (ORA-01843) and CAST to varchar as a TO_CHAR argument (ORA-01722).
    Every D rule that reads that text is refused (``final_dto_text_check``: only the text wall form of ``_dto_wall``,
    the conversion to a date or time type, reads it); the output, IS NULL, COUNT and the conversions to a date or
    time type stay. On PostgreSQL the derived value is the shown text too: refused."""
    for text in DTO_READS:
        result = env.translate(DTO_C + text, "oracle")
        env.check("oracle: %s of a derived datetimeoffset text is refused" % text[7:40], not result.ok
                  and result.refusal.id == "R25" and "reads that text" in result.refusal.message,
                  result.refusal or result.sql)
    for text in DTO_KEPT:
        result = env.translate(DTO_C + text, "oracle")
        env.check("oracle: %s of a derived datetimeoffset text translates" % text[7:40], result.ok, result.refusal)
    result = env.translate(DTO_C + "SELECT DATEPART(hour, x) AS v FROM c", "postgres")
    env.check("postgres: DATEPART of a derived datetimeoffset is refused (the shown text)", refused(result),
              result.refusal or result.sql)
    result = env.translate("SELECT DATEPART(hour, CAST('2024-01-01 13:00:00+08:00' AS datetimeoffset(0))) AS v",
                           "oracle")
    env.check("oracle: DATEPART of a datetimeoffset value translates", result.ok, result.refusal)


POWER_MEASURED = (
    ("0.1", 18, "1", "0.100000000000000006"), ("0.1", 18, "2", "0.010000000000000002"),
    ("10", 0, "38", "99999999999999997748809823456034029568"), ("92233720368547.758", 4, "1", "92233720368547.7656"),
    ("1.9", 1, "0.5", "1.4"), ("-0.5", 2, "3.0", "-0.13"), ("12345.678", 3, "2", "152415765.280"),
    ("1E-30", 38, "0.5", "0.00000000000000100000000000000007770540"), ("2.0", 1, "-2", "0.3"), ("1.15", 2, "3", "1.52"),
    ("2", 0, "-1075", "0"), ("1.5", 1, "-2000", "0.0"), ("2.5", 4, "0.5", "1.5811"))


def _power_model(tsql_facts, x, scale, y):
    """SQL Server POWER of a decimal or money x of scale ``scale``: the binary64 POWER of the binary64 values,
    rounded half away from zero at the scale of the result (the exact binary value)."""
    value = tsql_facts.half_away(Fraction(math.pow(float(decimal.Decimal(x)), float(decimal.Decimal(y)))),
                                 Fraction(1, 10 ** scale))
    with decimal.localcontext() as context:
        context.prec = 80
        exact = decimal.Decimal(value.numerator) / decimal.Decimal(value.denominator)
        return format(exact.quantize(decimal.Decimal(1).scaleb(-scale)), "f")


def power_decimal(env):
    """POWER of a decimal or money x: SQL Server computes it in binary64
    and converts the result to decimal(38,s) or money by its exact binary value, also for an int or decimal
    exponent (the 13 measured values replay through the model), with Msg 3623 for a negative x and an exponent that
    is no integer, Msg 8134 for 0 and a negative exponent and Msg 8115 past the range. PostgreSQL raised
    round(double precision, integer) for a float exponent and both targets computed POWER(0.1 of decimal(20,18), 1)
    as 0.1: ``_power_exact`` with ``_power_faults`` and ``float_to_decimal``."""
    tsql_facts = _facts(env)
    for x, scale, y, want in POWER_MEASURED:
        got = _power_model(tsql_facts, x, scale, y)
        env.check("the binary64 model of POWER(%s, %s) at scale %d is %s" % (x, y, scale, want), got == want, got)
    needles = {"oracle": ("POWER(TO_BINARY_DOUBLE(UNIT_PRICE), TO_BINARY_DOUBLE(0.5E0D)) IS INFINITE",
                          "THEN LN(LENGTH('x') * 0)", "< 0 THEN 1 / 0", "AS NUMBER(38, 2))"),
               "postgres": ("POWER( CAST(unit_price AS DOUBLE PRECISION), CAST(CAST(0.5E0 AS DOUBLE PRECISION) AS "
                            "DOUBLE PRECISION) )", "CAST(LN(0 * PG_BACKEND_PID()) AS DECIMAL)",
                            "< -200 THEN CAST(0 AS DECIMAL(38, 2))", "AS DECIMAL(38, 2))")}
    for target in env.targets:
        result = env.translate("SELECT POWER(unit_price, 0.5E0) AS v FROM products", target)
        sql = sql_of(result) if result.ok else ""
        for needle in needles[target]:
            env.check("%s: POWER(decimal, float) has %s" % (target, needle[:50]), result.ok and needle in sql,
                      result.refusal or sql[:400])
        env.check("%s: POWER(decimal, float) rounds no double" % target, result.ok and "ROUND(POWER(" not in sql,
                  sql[:300])
        result = env.translate("SELECT POWER(CAST(0.1 AS decimal(20,18)), 1) AS v", target)
        sql = sql_of(result) if result.ok else ""
        env.check("%s: POWER(decimal, int) computes in binary64" % target, result.ok and (
            "TO_BINARY_DOUBLE(CAST(0.1 AS NUMBER(20, 18)))" in sql if target == "oracle" else
            "CAST(CAST(0.1 AS DECIMAL(20, 18)) AS DOUBLE PRECISION)" in sql), result.refusal or sql[:300])
        result = env.translate("SELECT POWER(e_mon, 2) AS v FROM w_edge", target)
        sql = sql_of(result) if result.ok else ""
        env.check("%s: POWER(money, int) keeps the money range" % target, result.ok
                  and "BETWEEN -922337203685477.5808 AND 922337203685477.5807" in sql, result.refusal or sql[:300])
        result = env.translate("SELECT POWER(unit_price, CAST(NULL AS float)) AS v FROM products", target)
        sql = sql_of(result) if result.ok else ""
        env.check("%s: POWER(decimal, y) clamps with CASE, which keeps a NULL x or y NULL" % target, result.ok
                  and "GREATEST(" not in sql.upper() and "LEAST(" not in sql.upper(), result.refusal or sql[:400])
        result = env.translate("SELECT CHARINDEX('a', name, product_id) AS v FROM products", target)
        sql = sql_of(result) if result.ok else ""
        env.check("%s: CHARINDEX with a column start keeps a NULL start NULL" % target, result.ok and (
            "GREATEST(PRODUCT_ID, 1)" in sql.upper() if target == "oracle" else
            "GREATEST(" not in sql.upper() and "WHEN product_id < 1 THEN 1 ELSE product_id END" in sql),
            result.refusal or sql[:400])
        result = env.translate("SELECT POWER(product_id, 2) AS v FROM products", target)
        env.check("%s: POWER(int, int) keeps TRUNC(POWER(..))" % target, result.ok
                  and "TRUNC(POWER(" in sql_of(result).upper(), result.refusal or result.sql)
        for text, needle in (("SELECT POWER(unit_price, 'x') AS v FROM products", "Msg 8114"),
                             ("SELECT POWER(unit_price, RAND()) AS v FROM products", "new at each evaluation")):
            result = env.translate(text, target)
            env.check("%s: %s is refused" % (target, text[7:40]), not result.ok and needle in result.refusal.message,
                      result.refusal or result.sql)


BIT_STORES = (
    ("DECLARE @b bit = 1; SELECT customer_id, @b AS f, ~is_active AS g INTO w_copy FROM customers",
     {"postgres": ("TRUE AS f", "AS BOOLEAN) AS g"), "oracle": ("CAST(1 AS NUMBER(1)) AS f", "AS NUMBER(1)) AS g")}),
    ("CREATE VIEW v_b AS SELECT customer_id, ~is_active AS flipped FROM customers",
     {"postgres": ("AS BOOLEAN) AS flipped",), "oracle": ("AS NUMBER(1)) AS flipped",)}),
    ("CREATE VIEW v_d AS SELECT t.f FROM (SELECT ~is_active AS f FROM customers) t",
     {"postgres": ("CAST(t.f AS BOOLEAN) AS f",), "oracle": ("CAST(t.f AS NUMBER(1)) AS f",)}),
    ("CREATE VIEW v_u AS SELECT ~is_active AS g FROM customers UNION SELECT is_active FROM customers",
     {"postgres": ("AS BOOLEAN) AS g",), "oracle": ("AS NUMBER(1)) AS g",)}),
)


def bit_storage(env):
    """A bit column that
    SELECT .. INTO or a view stores is the bit column of a created table (``tsql_edges.storage_bits``): PostgreSQL
    boolean (the integer form of a bit made an INTEGER column), Oracle NUMBER(1) (a NUMBER column). A catalogue bit
    column, an int column and a bit that is already a boolean stay as they are."""
    for text, needles in BIT_STORES:
        for target in env.targets:
            result = env.translate(text, target, mode="write")
            sql = sql_of(result) if result.ok else ""
            for needle in needles[target]:
                env.check("%s: %s has %s" % (target, text[:50], needle), result.ok and needle in sql,
                          result.refusal or sql)
    for target in env.targets:
        result = env.translate("SELECT customer_id, is_active, CASE WHEN is_active = 1 THEN 1 ELSE 0 END AS n INTO "
                               "w_n FROM customers", target, mode="write")
        sql = sql_of(result) if result.ok else ""
        env.check("%s: a bit column and an int column are stored as they are" % target, result.ok
                  and "BOOLEAN" not in sql and "NUMBER(1)" not in sql, result.refusal or sql)


DDL_GUARDED = (
    ("CREATE TABLE t_f (id int, f float, g AS (f * 1E308))",
     "g BINARY_DOUBLE AS ( CASE WHEN ( f * 1E308D ) IS NAN OR ( f * 1E308D ) IS INFINITE THEN CAST(LENGTH('x') + 10 AS "
     "NUMBER(1)) ELSE f * 1E308D END )"),
    ("CREATE TABLE t_f2 (id int, f float DEFAULT (1E300 * 10))",
     "DEFAULT ( CASE WHEN ( 1E300D * 10 ) IS NAN OR ( 1E300D * 10 ) IS INFINITE THEN"),
    ("ALTER TABLE products ADD z float NOT NULL DEFAULT (1E300 * 10)",
     "DEFAULT ( CASE WHEN ( 1E300D * 10 ) IS NAN OR ( 1E300D * 10 ) IS INFINITE THEN"),
    ("ALTER TABLE products ADD CONSTRAINT df_r DEFAULT (1E300 * 10) FOR rating",
     "MODIFY (RATING DEFAULT ( CASE WHEN ( 1E300D * 10 ) IS NAN"),
    ("CREATE TABLE t_f10 (id int, f float DEFAULT (SQRT(2E0)))", "THEN LN(LENGTH('x') * 0) ELSE SQRT(2E0D) END"),
)


def ddl_float_guard(env):
    """On Oracle a computed column and a DEFAULT with float arithmetic get the
    float exit guard of X05 (Oracle stored or showed Infinity where SQL Server raises Msg 8115 when it evaluates them:
    ``_value_roots``, ``float_exit_guard`` from K01); a PERSISTED float computed column is refused (SQL Server
    raises when it writes the row, the Oracle virtual column computes it when it is read). An Oracle virtual column
    has its expression in parentheses. PostgreSQL raises its own overflow (no guard). A constant DEFAULT whose
    guard fires is refused on Oracle, so the DEFAULT inputs here are constants that stay finite."""
    for text, needle in DDL_GUARDED:
        result = env.translate(text, "oracle", mode="write")
        sql = sql_of(result) if result.ok else ""
        env.check("oracle: %s is guarded" % text[:50], result.ok and needle in sql, result.refusal or sql)
        result = env.translate(text, "postgres", mode="write")
        env.check("postgres: %s has no guard" % text[:50], result.ok and "IS NAN" not in sql_of(result),
                  result.refusal or result.sql)
    result = env.translate("CREATE TABLE t_f3 (id int, f float, g AS (f * 2) PERSISTED)", "oracle", mode="write")
    env.check("oracle: a PERSISTED float computed column is refused", not result.ok and "PERSISTED" in
              result.refusal.message, result.refusal or result.sql)
    for text, needle in (("CREATE TABLE t_f7 (id int, f smallint, g AS f * 2)", "g NUMBER(10) AS ( f * 2 )"),
                         ("CREATE TABLE cc_a01 (a decimal(10,3), b decimal(10,2), c AS (a * b))",
                          "c NUMBER(21,5) AS ( a * b )")):
        result = env.translate(text, "oracle", mode="write")
        sql = sql_of(result) if result.ok else ""
        env.check("oracle: %s keeps its expression in parentheses, no guard" % text[:40], result.ok and needle in sql
                  and "IS NAN" not in sql, result.refusal or sql)


CHECKS = [real_variable_target, percentile_fraction, percentile_star_names, dto_text_reads, power_decimal,
          bit_storage, ddl_float_guard]
