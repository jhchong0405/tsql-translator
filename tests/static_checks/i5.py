"""Static checks of group i5 (no engine, no database).
"""


def _flat(sql):
    return " ".join((sql or "").split())


def _forms(env, cases, target, mode="read"):
    for text, needle in cases:
        result = env.translate(text, target, mode=mode)
        sql = _flat(result.sql) if result.ok else ""
        env.check("%s: %s has %s" % (target, text[:90], needle[:60]), result.ok and needle in sql,
                  result.refusal or sql)


COMPARE_CASES = (
    ("SELECT NULLIF(0, is_active) AS v FROM customers", "NULLIF(0, CAST(is_active AS INT))"),
    ("SELECT customer_id FROM customers WHERE is_active > ALL (SELECT 0)", "WHERE CAST(is_active AS INT) > ALL"),
    ("DECLARE @b bit = 1; SELECT customer_id FROM customers WHERE is_active BETWEEN @b AND 1",
     "CAST(is_active AS INT) BETWEEN CAST(TRUE AS INT) AND 1"),
    ("DECLARE @b bit = 1; SELECT customer_id FROM customers WHERE @b BETWEEN is_active AND 1",
     "CAST(TRUE AS INT) BETWEEN CAST(is_active AS INT) AND 1"),
    ("SELECT c.customer_id FROM customers c WHERE c.is_active IN (SELECT 1 UNION SELECT 0)",
     "WHERE CAST(c.is_active AS INT) IN"),
    ("SELECT customer_id FROM customers WHERE is_active = ANY (SELECT 1)", "WHERE CAST(is_active AS INT) = ANY"),
    ("DECLARE @b bit = 1; SELECT customer_id FROM customers WHERE is_active = COALESCE(NULL, @b)",
     "is_active = CAST(COALESCE(NULL, 1) AS BOOLEAN)"),
    ("SELECT customer_id FROM customers WHERE 0 < ALL (SELECT c2.is_active FROM customers c2)",
     "SELECT CAST(c2.is_active AS INT)"),
    ("SELECT CASE 0 WHEN is_active THEN 'a' ELSE 'b' END AS v FROM customers", "CASE 0 WHEN CAST(is_active AS INT)"),
    ("SELECT customer_id FROM customers WHERE is_active IS DISTINCT FROM 1", "is_active IS DISTINCT FROM TRUE"),
    ("SELECT customer_id FROM customers WHERE is_active IS NOT DISTINCT FROM 0", "is_active IS NOT DISTINCT FROM FALSE"),
    ("SELECT customer_id FROM customers WHERE is_active IS DISTINCT FROM 2",
     "CAST(is_active AS INT) IS DISTINCT FROM 2"),
)
COMPARE_KEPT = (
    ("SELECT customer_id FROM customers WHERE is_active > ALL (SELECT c2.is_active FROM customers c2)",
     "WHERE is_active > ALL ( SELECT c2.is_active"),
    ("SELECT customer_id FROM customers WHERE is_active = 1", "WHERE is_active = TRUE"),
)


def compare_forms(env):
    """Rows bitform-10, -11, -12, -13, -16 and -17 on PostgreSQL (SQL Server converts the bit to the number type of
    the other value, measured: ``NULLIF(0, is_active)`` is NULL for a 0 row, ``is_active > ALL (SELECT 0)`` and
    ``= ANY (SELECT 1)`` select the rows of 1, ``is_active BETWEEN @b AND 1`` the rows of 1, ``is_active IS DISTINCT
    FROM 1`` the rows of 0): the boolean bit of NULLIF and a simple CASE whose number comes first, of ANY, ALL and IN
    (subquery), of every place of BETWEEN, and of IS [NOT] DISTINCT FROM compares as an integer; COALESCE(NULL, @b)
    is the integer form of @b. A boolean bit against a boolean bit keeps its form."""
    _forms(env, COMPARE_CASES + COMPARE_KEPT, "postgres")
    for text, _ in COMPARE_CASES:
        result = env.translate(text, "oracle")
        env.check("oracle: %s translates" % text[:90], result.ok, result.refusal)
NULL_SAFE_CASES = (
    ("SELECT customer_id FROM customers WHERE is_active IS DISTINCT FROM 1", "WHERE DECODE(IS_ACTIVE, 1, 1, 0) = 0"),
    ("DECLARE @b bit = 1; SELECT customer_id FROM customers WHERE is_active IS NOT DISTINCT FROM @b",
     "WHERE DECODE(IS_ACTIVE, 1, 1, 0) = 1"),
    ("SELECT customer_id FROM customers WHERE customer_id IS DISTINCT FROM 3",
     "WHERE DECODE(CUSTOMER_ID, 3, 1, 0) = 0"),
    ("SELECT id FROM w_edge WHERE e_flt IS NOT DISTINCT FROM e_int", "WHERE DECODE(E_FLT, E_INT, 1, 0) = 1"),
    ("SELECT customer_id FROM customers WHERE name IS DISTINCT FROM 'x'", "WHERE DECODE(UPPER("),
)


def oracle_null_safe(env):
    """Row bitform-17 on Oracle: Oracle 18c and 19c have no IS [NOT] DISTINCT FROM (ORA-00908). Every operand type
    gets ``DECODE(a, b, 1, 0) = 1`` / ``= 0`` (DECODE treats two NULLs as equal), not only text (T02 folds the text
    first). Measured on SQL Server 2022: ``is_active IS DISTINCT FROM 1`` selects the rows of 0, ``e_flt IS NOT
    DISTINCT FROM e_int`` compares as float."""
    _forms(env, NULL_SAFE_CASES, "oracle")
    for text, _ in NULL_SAFE_CASES:
        result = env.translate(text, "oracle")
        env.check("oracle: %s has no IS DISTINCT FROM" % text[:90], result.ok and "DISTINCT FROM" not in
                  _flat(result.sql), result.refusal or result.sql)
    result = env.translate(NULL_SAFE_CASES[0][0].replace("SELECT customer_id FROM customers WHERE",
                                                         "UPDATE customers SET is_active = 0 WHERE"), "oracle",
                           mode="write")
    env.check("oracle: UPDATE .. WHERE is_active IS DISTINCT FROM 1 has DECODE", result.ok and
              "DECODE(IS_ACTIVE, 1, 1, 0) = 0" in _flat(result.sql), result.refusal or result.sql)
WRITE_CASES = (
    ("UPDATE customers SET is_active = ~is_active",
     "SET is_active = CAST(( 1 - CAST(CAST(is_active AS INT) AS INT) ) AS BOOLEAN)"),
    ("UPDATE customers SET is_active = is_active & is_active", "SET is_active = CAST(( CAST(CAST(is_active AS INT)"),
    ("DECLARE @b bit = 0; UPDATE customers SET is_active = is_active | @b", "| 0 ) AS BOOLEAN)"),
    ("MERGE customers AS t USING customers AS s ON t.customer_id = s.customer_id WHEN MATCHED THEN UPDATE SET "
     "t.is_active = ~s.is_active;", "UPDATE SET is_active = CAST(( 1 - CAST(CAST(s.is_active AS INT) AS INT) ) AS "
                                    "BOOLEAN)"),
    ("INSERT INTO w_bag (t_bit) SELECT ~is_active FROM customers", "SELECT CAST(( 1 - CAST(CAST(is_active AS INT)"),
    ("DECLARE @b bit = 1; INSERT INTO w_bag (t_bit) VALUES (@b), (~@b)", "VALUES (TRUE), (CAST(( 1 - 1 ) AS BOOLEAN))"),
    ("DECLARE @b bit = NULL; UPDATE w_edge SET e_bit = @b WHERE id = 58", "SET e_bit = CAST(CAST(NULL AS INT) AS "
                                                                          "BOOLEAN)"),
)


def bit_writes(env):
    """Rows bitform-18 and missed-03 on PostgreSQL: a bit value in its integer form there (``~b`` is ``1 - b``, ``b &
    c``, ``b | @v``, a bit variable, also NULL) written to a bit column (a boolean) takes ``CAST(v AS BOOLEAN)``
    (SQL Server stores the bit: ``SET is_active = ~is_active`` flips each row, measured); a boolean value and
    Oracle (NUMBER(1)) keep their form."""
    _forms(env, WRITE_CASES, "postgres", mode="write")
    for text, target in (("UPDATE customers SET is_active = is_active", "postgres"),
                         ("UPDATE customers SET is_active = ~is_active", "oracle")):
        result = env.translate(text, target, mode="write")
        env.check("%s: %s writes no BOOLEAN cast" % (target, text), result.ok and "BOOLEAN" not in result.sql,
                  result.refusal or result.sql)
SET_CASES = (
    ("DECLARE @b bit = 1; WITH r AS (SELECT @b AS b, 1 AS n UNION ALL SELECT c.is_active, r.n + 1 FROM customers c "
     "JOIN r ON c.customer_id = r.n + 3 WHERE r.n < 3) SELECT b, n FROM r", "SELECT TRUE AS b, 1 AS n UNION ALL"),
    ("DECLARE @b bit = 1; WITH r AS (SELECT is_active AS b, customer_id AS n FROM customers WHERE customer_id = 1 "
     "UNION ALL SELECT @b, r.n + 1 FROM r WHERE r.n < 3) SELECT b, n FROM r", "UNION ALL SELECT TRUE, r.n + 1"),
    ("DECLARE @b bit = 1; WITH r AS (SELECT @b AS b, 1 AS n UNION ALL SELECT r.b, r.n + 1 FROM r WHERE r.n < 3) "
     "SELECT b, n FROM r", "SELECT 1 AS b, 1 AS n UNION ALL SELECT r.b"),
    ("DECLARE @b bit = 1; SELECT u.customer_id, u.c, u.v FROM (SELECT customer_id, is_active, @b AS f FROM customers) "
     "s UNPIVOT (v FOR c IN (is_active, f)) u", "('is_active', s.is_active), ('f', CAST(s.f AS BOOLEAN))"),
    ("DECLARE @b bit = 1; DECLARE @c bit = 0; SELECT u.c, u.v FROM (SELECT @c AS g, @b AS f) s UNPIVOT (v FOR c IN "
     "(g, f)) u", "VALUES ('g', s.g), ('f', s.f)"),
)


def set_operation_bits(env):
    """Rows bitform-06 and bitform-07 on PostgreSQL: the body of a recursive CTE and the VALUES rows of an UNPIVOT
    hold values of one type in SQL Server (both forms are bit there; measured rows (1, 1), (1, 2), (0, 3) and
    ('is_active', 1), ('f', 1)), but a bit variable value is an integer and a bit column a boolean on PostgreSQL:
    when both forms meet, the integer ones take TRUE / FALSE or ``CAST(v AS BOOLEAN)``; a column of integer forms
    only keeps them."""
    _forms(env, SET_CASES, "postgres")
FLOAT_BIT_WRITES = (
    "INSERT INTO w_edge (id, e_bit) VALUES (901, -1.5E0)",
    "UPDATE w_edge SET e_bit = -0.5E0 WHERE id = 72",
    "INSERT INTO w_edge (id, e_bit) VALUES (902, 1E0 - 2E0)",
    "INSERT INTO w_edge (id, e_bit) VALUES (903, SQRT(4E0))",
    "UPDATE w_edge SET e_bit = e_flt * 2E0 WHERE id = 58",
    "MERGE INTO w_edge AS t USING (SELECT 72 AS id) AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET e_bit = -1.5E0;",
    "INSERT INTO w_edge (id, e_bit) SELECT 904, -1.5E0",
    "UPDATE w_edge SET e_bit = -e_flt WHERE id = 58",
    "UPDATE w_edge SET e_bit = e_flt / 2 WHERE id = 58",
)


def float_guard_bit_write(env):
    """Rows FN-08 and verifier SIB-07 on Oracle: the float exit guard of X05 (``CASE WHEN v IS NAN OR v IS INFINITE
    THEN <error> ELSE v END``) takes the place of a float value written to a bit column; it keeps the pending mark
    of the written value (``wrap_in_place``, as the node walk does), so X15 decides the guard (a float n <> 0 is 1,
    measured: -1.5E0, -0.5E0, SQRT(4E0) and e_flt * 2E0 store 1). The guard stays."""
    for text in FLOAT_BIT_WRITES:
        result = env.translate(text, "oracle", mode="write")
        sql = _flat(result.sql) if result.ok else ""
        env.check("oracle: %s translates with the float guard and the bit value" % text[:90],
                  result.ok and "IS NAN" in sql and ("<> 0 THEN 1 ELSE 0" in sql or "ELSE 1 END" in sql),
                  result.refusal or sql)
VALUES_MIX = (
    ("DECLARE @b bit = 1; INSERT INTO w_bag (t_bit) VALUES (@b), (~@b)", "SELECT 1 FROM dual UNION ALL SELECT ( 1 - 1 )"),
    ("DECLARE @b bit = 1; INSERT INTO w_bag (t_bit) VALUES (~@b), (1)", "SELECT ( 1 - 1 ) FROM dual UNION ALL SELECT 1"),
    ("DECLARE @b bit = 1; INSERT INTO w_bag (t_int) VALUES (@b), (~@b)", "SELECT CAST(1 AS NUMBER(10))"),
)


def values_bit_mix(env):
    """Row missed-03 on Oracle: ``VALUES (@b), (~@b)`` holds two bit values (SQL Server stores 1 and 0, measured); a
    bit variable value is a number literal of the type bit, and a number literal of a bit column is a bit value
    (X15 decides it: ``VALUES (~@b), (1)`` stores 0 and 1, measured), so M02 sees one class. A text in a bit
    column is still refused (Msg 245)."""
    _forms(env, VALUES_MIX, "oracle", mode="write")
    result = env.translate("DECLARE @b bit = 1; INSERT INTO w_bag (t_bit) VALUES (~@b), ('x')", "oracle",
                           mode="write")
    env.check("oracle: VALUES (~@b), ('x') into a bit column is refused (Msg 245)", not result.ok and "245" in
              str(result.refusal), result.refusal or result.sql)
DATEADD_CASES = (
    ("SELECT DATEADD(nanosecond, 250E0, CAST('2020-01-01' AS datetime2(7))) AS v",
     "ROUND(CAST(250 AS NUMBER(10)) / 100)",
     "ROUND(CAST(250 AS INT) / 100.0)"),
    ("SELECT DATEADD(day, CAST(1.5 AS money), CAST('2024-01-31' AS date)) AS v",
     "CAST(CAST(1.5 AS NUMBER(19, 4)) AS NUMBER(10))", "CAST(CAST(1.5 AS DECIMAL(19, 4)) AS INT) * INTERVAL '1 day'"),
    ("SELECT EOMONTH(CAST('2024-01-15' AS date), CAST(1 AS bit)) AS v", "ADD_MONTHS(DATE '2024-01-15', CAST(1 AS "
                                                                      "NUMBER(10)))",
     "CAST(TRUE AS INT) * INTERVAL '1 month'"),
    ("SELECT DATEADD(day, 2, CAST('2024-01-31' AS date)) AS v", "NUMTODSINTERVAL(2, 'DAY')", "+ 2 * INTERVAL '1 day'"),
)


def dateadd_count(env):
    """Verifier row SIB-03: SQL Server converts the count of DATEADD (and the month count of EOMONTH) to int as CAST
    does (measured: DATEADD(nanosecond, 250E0, ..) adds 3 ticks, 1500.7 adds 15, a money 1.5 day count adds 2 days,
    2147483648E0 raises Msg 232, EOMONTH(d, CAST(1 AS bit)) is the end of the next month), so the count gets the
    CAST of the edge pass (``int_parameter_casts``): the nanosecond step of PostgreSQL divides an integer (round of
    a float8 raised 42883, and both targets rounded a float tie to even). DATEADD with a bit count is still refused
    (Msg 8116)."""
    for text, ora, pg in DATEADD_CASES:
        for target, needle in (("oracle", ora), ("postgres", pg)):
            result = env.translate(text, target)
            sql = _flat(result.sql) if result.ok else ""
            env.check("%s: %s has %s" % (target, text[:80], needle[:60]), result.ok and needle in sql,
                      result.refusal or sql)
    for target in ("oracle", "postgres"):
        result = env.translate("SELECT EOMONTH(DATEADD(month, CAST(1 AS bit), CAST('2024-01-15' AS date))) AS v",
                               target)
        env.check("%s: EOMONTH(DATEADD(month, <bit>, d)) is refused (Msg 8116)" % target,
                  not result.ok and "8116" in str(result.refusal), result.refusal or result.sql)
BIGINT_COUNTS = (
    ("SELECT DATEADD(second, CAST(2147483648 AS bigint), CAST('2020-01-01' AS datetime2(7))) AS v",
     "CASE WHEN CAST(CAST(2147483648 AS NUMBER(19)) AS NUMBER(10)) BETWEEN -2147483648 AND 2147483647",
     "CAST(CAST(2147483648 AS BIGINT) AS INT) * INTERVAL '1 second'"),
    ("SELECT EOMONTH(CAST('2024-01-15' AS date), CAST(2 AS bigint)) AS v", "ADD_MONTHS(DATE '2024-01-15', CASE WHEN",
     "CAST(CAST(2 AS BIGINT) AS INT) * INTERVAL '1 month'"),
)


def bigint_count(env):
    """Sibling of verifier row SIB-03: a bigint count of DATEADD or EOMONTH converts to int too (measured on SQL
    Server 2022: DATEADD(second, CAST(2147483648 AS bigint), ..) and EOMONTH(d, CAST(3000000000 AS bigint)) raise
    Msg 8115, EOMONTH(d, CAST(2 AS bigint)) is 2024-03-31; PostgreSQL added 2147483648 seconds, Oracle ADD_MONTHS
    went to year -1731), so it gets the range-checked CAST to int."""
    for text, ora, pg in BIGINT_COUNTS:
        for target, needle in (("oracle", ora), ("postgres", pg)):
            result = env.translate(text, target)
            sql = _flat(result.sql) if result.ok else ""
            env.check("%s: %s has %s" % (target, text[:80], needle[:60]), result.ok and needle in sql,
                      result.refusal or sql)


CHECKS = [compare_forms, oracle_null_safe, bit_writes, set_operation_bits, float_guard_bit_write, values_bit_mix, dateadd_count, bigint_count]
