"""Static checks of a real compared with a subquery, of binary to int, of the assign shapes and of the money texts,
each by its translation needle or refusal. No engine: the engine proof is the corpus cases.
"""
import re

from .helpers import sql_of

QUANTIFIED_FORMS = (
    ("SELECT CASE WHEN e.e_real >= ALL (SELECT CAST('17' AS smallint)) THEN 'ge' ELSE 'lt' END AS v FROM w_edge AS e",
     r">= ALL \( SELECT CAST\(CAST\(17 AS SMALLINT\) AS REAL\) \)"),
    ("SELECT CASE WHEN e.e_vc >= ALL (SELECT CAST('1.5' AS float(24))) THEN 'ge' ELSE 'lt' END AS v FROM w_edge AS e",
     r">= ALL \( SELECT CAST\('1\.5' AS REAL\) \)"),
    ("SELECT CASE WHEN CAST(16777216 AS real) IN (SELECT 16777217) THEN 1 ELSE 0 END AS v",
     r"IN \( SELECT CAST\(16777217 AS REAL\) \)"),
    ("SELECT CASE WHEN CAST(16777216 AS real) = ANY (SELECT e_int FROM w_edge) THEN 1 ELSE 0 END AS v",
     r"= ANY ?\( SELECT CAST\(e_int AS REAL\) FROM w_edge \)"),
    ("SELECT CASE WHEN CAST(16777216 AS real) >= ALL (SELECT 16777217) THEN 1 ELSE 0 END AS v",
     r">= ALL \( SELECT CAST\(16777217 AS REAL\) \)"),
)


def quantified_real(env):
    """The measurement (cells rci_all_*, 16 ERR_CLASS and 107 LOUD on PostgreSQL; measured on SQL Server
    2022): X05 wrapped the ANY or ALL node itself in CAST(.. AS REAL) when the other side of the
    compare was real, and the bit hook wrote CAST(CAST(ALL (..) AS INT) AS REAL), a syntax error; an IN subquery
    kept its int output, which PostgreSQL compares with the real in double precision (CAST(16777216 AS real) IN
    (SELECT 16777217) is 1 on SQL Server, 0 on PostgreSQL). The output value of the subquery is the operand; a
    subquery with no one output value is R25."""
    for text, needle in QUANTIFIED_FORMS:
        result = env.translate(text, "postgres")
        flat = sql_of(result) if result.ok else ""
        env.check("postgres: %s converts the output of the subquery to real" % text,
                  result.ok and re.search(needle, flat) is not None and "CAST(ALL" not in flat
                  and "CAST(CAST(ALL" not in flat, result.refusal or flat[-300:])
    text = ("SELECT CASE WHEN CAST(16777216 AS real) IN (SELECT CAST(16777217 AS real) UNION ALL SELECT CAST(5 AS "
            "real)) THEN 1 ELSE 0 END AS v")
    result = env.translate(text, "postgres")
    env.check("postgres: %s is R25 (no one output value)" % text,
              not result.ok and result.refusal.id == "R25" and "no one output value" in result.refusal.message,
              result.refusal or sql_of(result)[-300:])


BINARY_INT_FORMS = (
    ("oracle", "SELECT CAST(e_real AS int) AS v FROM w_edge",
     ("CAST(TO_BINARY_DOUBLE(TRUNC(E_REAL)) AS NUMBER(10))", "TRUNC(E_REAL) < 2147483648"), ("BETWEEN",)),
    ("oracle", "SELECT CAST(e_flt AS bigint) AS v FROM w_edge",
     ("CAST(TRUNC(TRUNC(E_FLT) / 4294967296) AS NUMBER(10)) * 4294967296", "TRUNC(E_FLT) < 9223372036854775808"),
     ("BETWEEN",)),
    ("oracle", "SELECT TRY_CAST(e_real AS bigint) AS v FROM w_edge",
     ("TO_BINARY_DOUBLE(TRUNC(E_REAL)) / 4294967296", "TRUNC(E_REAL) < 9223372036854775808"), ("BETWEEN",)),
    ("postgres", "SELECT TRY_CAST(e_flt AS bigint) AS v FROM w_edge",
     ("TRUNC(e_flt) >= -9223372036854775808 AND TRUNC(e_flt) < 9223372036854775808",), ("BETWEEN",)),
    ("oracle", "SELECT CAST(9223372036854774784E0 AS bigint) AS v", ("CAST(9223372036854774784 AS NUMBER(19))",),
     ("E0D",)),
    ("postgres", "SELECT CAST(9223372036854774784E0 AS bigint) AS v", ("CAST(9223372036854774784 AS BIGINT)",), ()),
    ("oracle", "SELECT CAST(e_int AS smallint) AS v FROM w_edge", ("BETWEEN -32768 AND 32767",), ("4294967296",)),
)


def binary_int(env):
    """The required cells (measured on SQL Server 2022 and the engines): Oracle converts
    a BINARY_FLOAT to NUMBER at 9 significant digits and a BINARY_DOUBLE at 17, so CAST(CAST(-2147483648 AS real) AS
    int) gave -2147483650 and CAST(9223372036854774784E0 AS bigint) 9223372036854774800 (SILENT); the range test
    BETWEEN -2147483648 AND 2147483647 of a real compares in binary, where 2147483647 is 2^31, so 2^31 passed (SQL
    Server Msg 232); PostgreSQL TRY_CAST of 2^63 to bigint raised (SQL Server NULL). A real is read as its
    BINARY_DOUBLE, a bigint takes two exact halves, a binary source has the test >= low AND < high + 1, and a float
    literal folds to the integer of the plan."""
    for target, text, needles, absent in BINARY_INT_FORMS:
        result = env.translate(text, target)
        flat = sql_of(result) if result.ok else ""
        env.check("%s: %s has %s" % (target, text, "; ".join(needles)),
                  result.ok and all(n in flat for n in needles) and not any(a in flat for a in absent),
                  result.refusal or flat[:400])


WRITE_SHAPE_FORMS = (
    ("DECLARE @b bit = 1; INSERT INTO w_bag (t_bit) VALUES (@b)", {"oracle": "VALUES (1)", "postgres": "VALUES (TRUE)"}),
    ("DECLARE @i int = 5; UPDATE w_edge SET e_int = @i WHERE id = 1", {"oracle": "SET E_INT = 5", "postgres":
                                                                       "SET e_int = 5"}),
    ("CREATE TABLE t_ix1 (id int, a int DEFAULT 0)", {"oracle": "DEFAULT 0 )", "postgres": "DEFAULT 0 )"}),
    ("INSERT INTO w_bag (t_int) VALUES (7)", {"oracle": "VALUES (7)", "postgres": "VALUES (7)"}),
)


def write_shape(env):
    """The generated table certifies the "assign" entry of a planned pair per shape and refuses its entry
    with no shape. The conversion point asked the table with no shape (``_assign_entry``), so every write
    of a planned pair got a CAST (``a int DEFAULT 0`` was ``DEFAULT CAST(0 AS NUMBER(10))``), and a variable that V01
    wrote as a literal looked up the literal shape (``VALUES (@b)`` of a bit, which no T-SQL literal has, was R25).
    The conversion point and the conversion owner read the shape of the written value (``tsql_edges.write_shape``: a
    variable value is an expression, as the write set and the read-CAST matrix measure it)."""
    for text, needles in WRITE_SHAPE_FORMS:
        for target in env.targets:
            result = env.translate(text, target, mode="write")
            flat = sql_of(result) if result.ok else ""
            env.check("%s: %s writes the value with no CAST (%s)" % (target, text, needles[target]),
                      result.ok and needles[target] in flat and "CAST(" not in flat.split("VALUES")[-1][:40],
                      result.refusal or flat[:300])


TICK_FORMS = (
    ("SELECT CAST(CAST('2024-02-29 13:45:10.9983334' AS datetime2(7)) AS datetime) AS v",
     "TIMESTAMP '2024-02-29 13:45:11'"),
    ("SELECT CAST(CAST('2024-02-29 13:45:10.0016667' AS datetime2(7)) AS datetime) AS v",
     "TIMESTAMP '2024-02-29 13:45:10.003333'"),
    ("SELECT CAST(CAST('2024-02-29 13:45:10.0016666' AS datetime2(7)) AS datetime) AS v",
     "TIMESTAMP '2024-02-29 13:45:10'"),
)


def pg_tick(env):
    """The cells outside the required set (measured on SQL Server 2022 and the engines): the PostgreSQL literal of a
    datetime2(7) text keeps 6 digits, so a 7th digit near a 1/300 s tick midpoint moved the datetime to the other tick
    (CAST(CAST('..10.9983334' AS datetime2(7)) AS datetime) is 13:45:11 on SQL Server, 13:45:10.997 on PostgreSQL).
    D14 writes the literal of the tick of the full value."""
    for text, needle in TICK_FORMS:
        result = env.translate(text, "postgres")
        flat = sql_of(result) if result.ok else ""
        env.check("postgres: %s reads %s" % (text, needle), result.ok and needle in flat
                  and "10.998333'" not in flat and "10.001667'" not in flat, result.refusal or flat[:300])


MONEY_SPACE_CASES = (
    ("decimal(38,24)", "money", (9223372036854775807, 10000), 234), ("decimal(38,38)", "money", (1, 1), 234),
    ("decimal(28,28)", "money", (-9223372036854775808, 10000), 234), ("decimal(38,33)", "smallmoney", (100000, 1), 292),
    ("decimal(5,2)", "money", (999995, 1000), 8115), ("decimal(29,29)", "money", (1, 1), 8115),
    ("tinyint", "money", (9223372036854775807, 10000), 237), ("smallint", "money", (-9223372036854775808, 10000), 237),
    ("tinyint", "money", (256, 1), 232), ("smallint", "money", (32768, 1), 220),
)


def money_space(env):
    """The required cells (with the money and smallmoney sources to decimal(38,24), (38,38),
    (28,28) and (38,33)): SQL Server 2022 raises Msg 234 (money) or 292 (smallmoney), "There is insufficient result
    space to convert a money value to numeric", where the integer digits of the value and the scale of the decimal
    need more than 38 digits, and Msg 237 for a money value past the int range into tinyint or smallint; the facts
    model gave Msg 8115, 232 and 220, so 320 required cells had a model problem and the keys (money to decimal(19,4)
    included, class p19_28s1) were refused."""
    from tsql_translator import tsql_facts
    from fractions import Fraction
    got = [(t, f, v, getattr(tsql_facts.convert(t, f, Fraction(*v)), "msg", None), m) for t, f, v, m in
           MONEY_SPACE_CASES]
    env.check("facts: the message of a money overflow is the measured SQL Server message",
              all(g[3] == g[4] for g in got), [g for g in got if g[3] != g[4]])


CHECKS = [quantified_real, binary_int, write_shape, pg_tick, money_space]
