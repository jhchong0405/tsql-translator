"""Static checks of group gk (no engine, no database).
"""

import importlib
import json
import sys
from decimal import Decimal


def _flat(sql):
    return " ".join((sql or "").split())


def _engine_module(env):
    path = str(env.tool_dir / "tests")
    if path not in sys.path:
        sys.path.insert(0, path)
    return importlib.import_module("tsql_engine")


def judge_scale(env):
    """The strict judge reads an Oracle value of a column described with scale
    0 at its own scale when the value has a fraction (Oracle describes CASE WHEN 1 = 1 THEN 12.35 ELSE e_dec END as
    NUMBER(38,0) and returns 12.35); every other column keeps its rule."""
    eng = _engine_module(env)
    info = (["DB_TYPE_NUMBER", "DB_TYPE_NUMBER"], [0, 0])
    rows = [[Decimal("12.35"), Decimal("12")]]
    types, scales = eng.own_scales("oracle", info, rows)
    env.check("oracle: a scale 0 column with 12.35 reads the value at its own scale", scales == [None, 0], scales)
    env.check("oracle: the text of 12.35 in that column is 12.35",
              [eng.exact_text(v, s) for v, s in zip(rows[0], scales)] == ["12.35", "12"], scales)
    env.check("postgres: the scales stay", eng.own_scales("postgres", (["numeric"], ["value"]),
                                                          [[Decimal("12.35")]])[1] == ["value"])
    env.check("oracle: a scale 2 column stays", eng.own_scales("oracle", (["n"], [2]), [[Decimal("1.5")]])[1] == [2])
    env.check("oracle: NULL and integral values keep scale 0",
              eng.own_scales("oracle", (["n"], [0]), [[None], [Decimal("7")]])[1] == [0])
    source = env.source("tests/engines/tsql_engine.py")
    env.check("the run result applies own_scales", "own_scales(self.engine, column_info(" in source)


DERIVED_DTO = (
    ("WITH c AS (SELECT CAST('2024-02-29 13:45:10.123 +08:00' AS datetimeoffset(3)) AS x) SELECT CAST(c.x AS date) AS v "
     "FROM c", "TRUNC(TO_TIMESTAMP(REGEXP_REPLACE(c.x, '.{6}$'), 'YYYY-MM-DD HH24:MI:SS.FF9'))"),
    ("WITH c AS (SELECT CAST('2024-02-29 13:45:10.123 +08:00' AS datetimeoffset(3)) AS x) SELECT CAST(c.x AS datetime) "
     "AS v FROM c", "TO_TIMESTAMP(REGEXP_REPLACE(c.x, '.{6}$'), 'YYYY-MM-DD HH24:MI:SS.FF9')"),
    ("SELECT CAST((SELECT CAST('2024-02-29 13:45:10.123 +08:00' AS datetimeoffset(3))) AS date) AS v",
     "TO_TIMESTAMP(REGEXP_REPLACE(( SELECT"),
)


def derived_dto(env):
    """On Oracle a datetimeoffset that a CTE, a derived table or a scalar subquery projects is
    its SQL Server text (``_shown``); its conversion to a date type reads the wall time from that text (CAST of the
    text AS TIMESTAMP(9) raised ORA-01843). A datetimeoffset expression converts to date and datetime (the measured
    cells certify the pair)."""
    for text, needle in DERIVED_DTO:
        result = env.translate(text, "oracle")
        sql = _flat(result.sql) if result.ok else ""
        env.check("oracle: %s reads the shown text" % text[:70], result.ok and needle in sql
                  and "CAST(c.x AS TIMESTAMP(9))" not in sql, result.refusal or sql)
    for target_type in ("date", "datetime"):
        result = env.translate("SELECT CAST(TODATETIMEOFFSET(s_dt2, '+05:00') AS %s) AS v FROM w_matrix" % target_type,
                               "oracle")
        env.check("oracle: CAST(TODATETIMEOFFSET(s_dt2, '+05:00') AS %s) translates" % target_type, result.ok,
                  result.refusal)


BIT_COMPARES = (
    ("SELECT customer_id FROM customers WHERE is_active > 0", "CAST(is_active AS INT) > 0"),
    ("SELECT customer_id FROM customers WHERE 0 < is_active", "0 < CAST(is_active AS INT)"),
    ("SELECT customer_id FROM customers WHERE is_active BETWEEN 0 AND 1", "CAST(is_active AS INT) BETWEEN 0 AND 1"),
    ("SELECT customer_id FROM customers WHERE is_active IN (0, 1, 2)", "CAST(is_active AS INT) IN (0, 1, 2)"),
    ("SELECT NULLIF(is_active, 0) AS v FROM customers", "NULLIF(is_active, FALSE)"),
    ("SELECT NULLIF(is_active, 2) AS v FROM customers", "NULLIF(CAST(is_active AS INT), 2)"),
    ("SELECT CASE is_active WHEN 1 THEN 'y' ELSE 'n' END AS v FROM customers", "CASE is_active WHEN TRUE THEN"),
    ("SELECT CASE is_active WHEN 2 THEN 'y' ELSE 'n' END AS v FROM customers", "CASE CAST(is_active AS INT) WHEN 2"),
    ("SELECT customer_id FROM customers WHERE is_active > credit_limit", "CAST(is_active AS INT) > credit_limit"),
)
BIT_KEPT = (
    ("SELECT customer_id FROM customers WHERE is_active = 1", "is_active = TRUE"),
    ("SELECT customer_id FROM customers WHERE is_active <> 0", "is_active <> FALSE"),
    ("SELECT customer_id FROM customers WHERE is_active IN (0, 1)", "is_active IN (FALSE, TRUE)"),
)


def bit_compares(env):
    """On PostgreSQL a boolean bit compared with a number outside the X15 literal path (an
    order compare, BETWEEN, IN with another number, NULLIF and a simple CASE with another number, a decimal column)
    is the integer form CAST(bit AS INTEGER); it raised "operator does not exist: boolean > integer". EQ, NEQ and IN
    with 0 and 1 keep the X15 boolean literals; Oracle (NUMBER(1)) keeps the compare as it is."""
    for text, needle in BIT_COMPARES + BIT_KEPT:
        result = env.translate(text, "postgres")
        env.check("postgres: %s has %s" % (text[:70], needle), result.ok and needle in _flat(result.sql),
                  result.refusal or _flat(result.sql))
    for text, _ in BIT_COMPARES:
        result = env.translate(text, "oracle")
        env.check("oracle: %s has no integer form" % text[:70], result.ok and "CAST(IS_ACTIVE" not in
                  _flat(result.sql).upper(), result.refusal or _flat(result.sql))


UUID_WRITES = (
    "UPDATE customers SET customer_guid = '6f9619ff-8b86-d011-b42d-00c04fc964ff' WHERE customer_id = 1",
    "INSERT INTO customers (customer_id, code, name, is_active, customer_guid) VALUES (901, 'k', 'k', 1, "
    "'6f9619ff-8b86-d011-b42d-00c04fc964ff')",
    "MERGE customers AS t USING (SELECT 1 AS id) s ON t.customer_id = s.id WHEN MATCHED THEN UPDATE SET customer_guid = "
    "'6f9619ff-8b86-d011-b42d-00c04fc964ff';",
)


def uuid_writes(env):
    """On Oracle a text written into a column that the catalogue knows as uniqueidentifier is
    the upper-case text that SQL Server shows (VARCHAR2(36) keeps the case of the text). The k08 proof check writes
    that form; a column that no catalogue types stays as it is (a known difference)."""
    for text in UUID_WRITES:
        result = env.translate(text, "oracle", mode="write")
        sql = _flat(result.sql) if result.ok else ""
        env.check("oracle: %s writes the upper-case text" % text[:60], result.ok
                  and "'6F9619FF-8B86-D011-B42D-00C04FC964FF'" in sql and "6f9619ff" not in sql, result.refusal or sql)
    cases = json.loads((env.corpus / "dml.json").read_text(encoding="utf-8"))["cases"]
    case = [c for c in cases if c["id"] == "dml/k08_create_table_type_map"]
    env.check("dml/k08 proof check writes the upper-case uniqueidentifier text on Oracle", bool(case)
              and "'6F9619FF-8B86-D011-B42D-00C04FC964FF'" in case[0]["proof_check"]["oracle"][0])


MEASURED_RESULTS = (
    ("ROUND", "tinyint", "int"), ("ROUND", "smallint", "int"), ("ROUND", "bigint", "bigint"),
    ("ROUND", "decimal(5,2)", "decimal(5,2)"), ("ROUND", "smallmoney", "money"), ("ROUND", "real", "float"),
    ("ROUND", "bit", "float"), ("CEILING", "decimal(5,2)", "decimal(5,0)"), ("FLOOR", "tinyint", "int"),
    ("SIGN", "smallint", "int"), ("ABS", "tinyint", "int"), ("DEGREES", "smallmoney", "money"),
    ("DEGREES", "decimal(5,2)", "decimal(38,18)"), ("RADIANS", "numeric(9,0)", "decimal(38,18)"),
    ("POWER", "decimal(5,2)", "decimal(38,2)"), ("POWER", "tinyint", "int"), ("RADIANS", "real", "float"),
)
RESULT_FORMS = (
    ("SELECT TRY_CAST(ROUND(CAST(255 AS tinyint), -1) AS tinyint) AS v", "postgres", "CAST(ROUND(CAST(255 AS SMALLINT), -1) AS INT)"),
    ("SELECT TRY_CAST(ROUND(CAST(255 AS tinyint), -1) AS tinyint) AS v", "oracle", "BETWEEN -2147483648 AND 2147483647"),
    ("SELECT TRY_CAST(DEGREES(CAST(10000 AS smallmoney)) AS smallmoney) AS v", "postgres", "BETWEEN -214748.3648 AND 214748.3647"),
    ("SELECT TRY_CAST(DEGREES(CAST(10000 AS smallmoney)) AS smallmoney) AS v", "oracle", "BETWEEN -214748.3648 AND 214748.3647"),
    ("SELECT DEGREES(CAST(200 AS tinyint)) AS v", "postgres", "AS INT)"),
)


def function_results(env):
    """One owner of the measured result
    types of ROUND, CEILING, FLOOR, SIGN, ABS, DEGREES, RADIANS and POWER (SQL Server 2022, SQL_VARIANT_PROPERTY):
    a tinyint argument gives int, smallmoney money, real and bit float. The cast, the range guard and the type mark
    of X20 and X21 read it (ROUND(255 tinyint, -1) is the int 260; DEGREES of a smallmoney is money)."""
    for text, target, needle in RESULT_FORMS:
        result = env.translate(text, target)
        env.check("%s: %s has %s" % (target, text[:60], needle), result.ok and needle in _flat(result.sql),
                  result.refusal or _flat(result.sql))
    from tsql_translator import tsql_base
    from tsql_translator import tsql_expr
    for name, source, want in MEASURED_RESULTS:
        got = tsql_expr.function_result_type(name, tsql_base.build_type(source))
        env.check("%s(%s) is %s" % (name, source, want), got == tsql_base.build_type(want),
                  got.sql(dialect="tsql") if got is not None else None)


REAL_BOUNDS = (
    ("DECLARE @r real = 3.4028235E38; SELECT @r AS v", "3.4028234663852886e+38"),
    ("DECLARE @r real = 3.4028235677973362E38; SELECT @r AS v", "3.4028234663852886e+38"),
    ("DECLARE @r real = -3.4028235677973362E38; SELECT @r AS v", "3.4028234663852886e+38"),
)


def real_bounds(env):
    """A real variable rounds its value to binary32 first and raises Msg 232
    only when the rounded value is past the largest finite real (measured on SQL Server 2022: 3.4028235677973362E38
    is 3.4028234663852886E38, 3.4028235677973366E38, the midpoint, raises)."""
    for text, needle in REAL_BOUNDS:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s keeps %s" % (target, text[:50], needle), result.ok and needle in _flat(result.sql),
                      result.refusal or _flat(result.sql))
    for target in env.targets:
        result = env.translate("DECLARE @r real = 3.4028235677973366E38; SELECT @r AS v", target)
        env.check("%s: the binary32 midpoint past the largest real raises Msg 232" % target, not result.ok
                  and "Msg 232" in result.refusal.message, result.refusal or _flat(result.sql))



def boolean_names(env):
    """TRUE and FALSE name a column when one of
    that name is in scope (the binding resolver); Msg 207 (R25) only when none is."""
    for text in ("SELECT TRUE FROM (SELECT 1 AS TRUE) AS d", "WITH c AS (SELECT 2 AS [true]) SELECT true + 1 AS v FROM c"):
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s translates" % (target, text), result.ok, result.refusal)
    for text in ("SELECT TRUE AS v", "SELECT d.v FROM (SELECT 1 AS v) d WHERE TRUE = 1"):
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is Msg 207" % (target, text), not result.ok and "Msg 207" in result.refusal.message,
                      result.refusal or result.sql)



def real_variables(env):
    """SQL Server converts the int, decimal or money partner of a
    compare or an operator to real (DECLARE @r real = 16777217: @r = 16777217 is true, @r + 1 is 16777216). Oracle:
    a BINARY_FLOAT literal (Oracle converts the NUMBER partner to BINARY_FLOAT); PostgreSQL: REAL, and the partner
    gets CAST AS REAL (``x05_real_operands``). The interim R25 is gone."""
    forms = (("DECLARE @r real = 16777217; SELECT CASE WHEN @r = 16777217 THEN 1 ELSE 0 END AS v",
              "16777216.0E0F = 16777217", "AS REAL) = CAST(16777217 AS REAL)"),
             ("DECLARE @r real = 0.1; SELECT CASE WHEN @r IN (0.1, 2) THEN 1 ELSE 0 END AS v",
              "E0F IN (0.1, 2)", "IN (CAST(0.1 AS REAL), CAST(2 AS REAL))"),
             ("DECLARE @r real = 16777217; SELECT @r + 1 AS v", "16777216.0E0F + 1", "AS REAL) + CAST(1 AS REAL)"),
             ("DECLARE @r real = 2.5; SELECT customer_id FROM customers WHERE customer_id > @r",
              "CUSTOMER_ID > 2.5E0F", "CAST(customer_id AS REAL) > CAST("))
    for text, oracle, postgres in forms:
        for target, needle in (("oracle", oracle), ("postgres", postgres)):
            result = env.translate(text, target)
            sql = _flat(result.sql) if result.ok else ""
            env.check("%s: %s computes in real" % (target, text[:60]), result.ok and needle in sql,
                      result.refusal or sql)
    for target in env.targets:
        result = env.translate("DECLARE @r real = 2.5; SELECT @r * 2.0E0 AS v", target)
        env.check("%s: a real times a float translates" % target, result.ok, result.refusal)


CHECKS = [judge_scale, derived_dto, bit_compares, uuid_writes, function_results, real_bounds,
          boolean_names, real_variables]
