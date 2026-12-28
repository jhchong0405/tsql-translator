"""Static checks of the texts of a number and of the empty text: ROUND and STR of a float, a STR of 27 and more
digits, ISNUMERIC, CHAR(0), and the W01 warning of a count that is 0. No engine, no database.
"""

import re

from .helpers import flat, sql_of


def _calls_on_number(sql, name):
    """True when every ``name(`` call of ``sql`` reads a CAST (the NUMBER of the exact recipe), and there is one."""
    calls = re.findall(r"\b%s\(\s*(\S+)" % name, sql)
    return bool(calls) and all(c.startswith("CAST(") for c in calls)


def oracle_float_round(env):
    """SQL Server ROUND(float, n) rounds the binary value half away from zero, and ROUND(float, n, 1) truncates it
    (measured on 100 values: ROUND(4.45E0 * 0.3E0, 2) is 1.33, ROUND(12.97195E0, 5, 1) is 12.97194); Oracle ROUND
    and TRUNC of a BINARY_DOUBLE read its 17-digit decimal (1.34, 12.97195). Oracle writes the exact recipe
    (``exact_round_oracle``: every ROUND or TRUNC reads a NUMBER) for a literal, a variable product, a column, a
    non-literal digit count and flag, and in an INSERT. ROUND of a decimal and the STR ladder (SQL Server STR
    rounds the 17-digit decimal: STR(4.45E0 * 0.3E0, 10, 2) is 1.34) keep the native ROUND."""
    from sqlglot import exp
    from tsql_translator import tsql_numbers
    forms = (("SELECT ROUND(4.45E0 * 0.3E0, 2) AS v", "read", ("ROUND",)),
             ("DECLARE @a float = 4.45, @b float = 0.3; SELECT ROUND(@a * @b, 2) AS v", "read", ("ROUND",)),
             ("SELECT ROUND(rating, 2) AS v FROM products", "read", ("ROUND",)),
             ("DECLARE @n int = 2; SELECT ROUND(e_flt, @n) AS v FROM w_edge", "read", ("ROUND",)),
             ("SELECT ROUND(12.97195E0, 5, 1) AS v", "read", ("TRUNC",)),
             ("SELECT ROUND(e_flt, 1, id) AS v FROM w_edge", "read", ("ROUND", "TRUNC")),
             ("INSERT INTO w_edge (id, e_flt) VALUES (932, ROUND(4.45E0 * 0.3E0, 2))", "write", ("ROUND",)))
    for text, mode, names in forms:
        result = env.translate(text, "oracle", mode=mode)
        sql = sql_of(result, tight=True) if result.ok else ""
        env.check("oracle: %s rounds the binary value (every %s reads a NUMBER)" % (text, "/".join(names)),
                  result.ok and "POWER(2D," in sql and "TO_BINARY_DOUBLE(" in sql
                  and all(_calls_on_number(sql, name) for name in names), result.refusal or sql[:400])
    result = env.translate("SELECT ROUND(1.005, 2) AS v", "oracle")
    sql = sql_of(result, tight=True) if result.ok else ""
    env.check("oracle: ROUND of a decimal stays ROUND(x, n)", result.ok and "ROUND(1.005, 2)" in sql
              and "POWER(2D," not in sql, result.refusal or sql[:300])
    result = env.translate("SELECT STR(4.45E0 * 0.3E0, 10, 2) AS v", "oracle")
    sql = sql_of(result, tight=True) if result.ok else ""
    env.check("oracle: STR keeps ROUND of the BINARY_DOUBLE (the 17-digit decimal of SQL Server STR)",
              result.ok and "ROUND(TO_BINARY_DOUBLE(" in sql and "POWER(2D," not in sql, result.refusal or sql[:300])
    sql = flat(tsql_numbers.exact_round_oracle(exp.column("x"), exp.column("n"), trunc=True).sql(dialect="oracle"),
               tight=True)
    env.check("oracle: exact_round_oracle truncates with an expression scale in each branch",
              sql.count(", n)") == 3 and "ROUND(" not in sql and sql.count("TRUNC(") == 3, sql)
    sql = flat(tsql_numbers.exact_round_oracle(exp.column("x"), 4).sql(dialect="oracle"), tight=True)
    env.check("oracle: exact_round_oracle keeps ROUND with an int scale", sql.count(", 4)") == 3
              and "TRUNC(" not in sql, sql)


def postgres_str_digits(env):
    """SQL Server STR rounds the 17-significant-digit decimal of the float half away from zero (measured on 100
    values: STR(4.45E0 * 0.3E0, 10, 2) is 1.34; the exact binary rounding of ROUND gives 1.33). PostgreSQL reads
    ``ROUND(CAST(TO_CHAR(x, '9.9999999999999999EEEE') AS NUMERIC), k)`` in each rung (the float8 TO_CHAR of an EEEE
    pattern writes the correctly rounded 17 digits; the same TO_CHAR gave the SQL Server text on the 100 values),
    for a literal product, a column, a variable, an int and a decimal value; ROUND of a float keeps the exact binary
    template."""
    from tsql_translator import tsql_number_format
    digits = getattr(tsql_number_format, "STR_DIGITS", None)
    env.check("postgres: STR_DIGITS is the EEEE pattern of 17 significant digits",
              digits == "9.9999999999999999EEEE", digits)
    forms = ("SELECT STR(4.45E0 * 0.3E0, 10, 2) AS v", "SELECT STR(rating, 10, 2) AS v FROM products",
             "DECLARE @f float = 1.335; SELECT STR(@f, 10, 2) AS v", "SELECT STR(customer_id) AS v FROM customers",
             "SELECT STR(1.005, 10, 2) AS v")
    for text in forms:
        result = env.translate(text, "postgres")
        sql = sql_of(result, tight=True) if result.ok else ""
        rungs = re.findall(r"ROUND\(CAST\(TO_CHAR\(.*?'9\.9999999999999999EEEE'\) AS DECIMAL\), (\d+)\)", sql)
        env.check("postgres: %s rounds the 17-digit decimal in each rung" % text,
                  result.ok and rungs and "POWER(" not in sql and "DIV(" not in sql, result.refusal or sql[:400])
    result = env.translate("SELECT ROUND(4.45E0 * 0.3E0, 2) AS v", "postgres")
    sql = sql_of(result, tight=True) if result.ok else ""
    env.check("postgres: ROUND of a float keeps the exact binary template", result.ok and "DIV(" in sql
              and "EEEE" not in sql, result.refusal or sql[:300])


ISNUMERIC_ONE = ("SELECT ISNUMERIC(1.5E0) AS v", "SELECT ISNUMERIC(rating) AS v FROM products",
                 "SELECT ISNUMERIC(15) AS v", "SELECT ISNUMERIC(1.5) AS v",
                 "DECLARE @f float = 1.5; SELECT ISNUMERIC(@f) AS v", "SELECT ISNUMERIC(is_active) AS v FROM customers",
                 "SELECT ISNUMERIC(CAST(0 AS money)) AS v")
ISNUMERIC_ZERO = ("SELECT ISNUMERIC(order_date) AS v FROM orders", "SELECT ISNUMERIC(NEWID()) AS v",
                  "SELECT ISNUMERIC(CAST('2020-01-01' AS smalldatetime)) AS v")
ISNUMERIC_8116 = ("SELECT ISNUMERIC(CAST('2020-01-01' AS date)) AS v", "SELECT ISNUMERIC(CAST('12:00' AS time)) AS v",
                  "DECLARE @t time = '12:00'; SELECT ISNUMERIC(@t) AS v",
                  "SELECT ISNUMERIC(CAST('2020-01-01' AS datetime2)) AS v")


def isnumeric_kinds(env):
    """ISNUMERIC (measured on SQL Server 2022): a value of a number type is 1 and NULL 0
    (PostgreSQL raised 'operator does not exist: double precision ~ unknown'): ``CASE WHEN x IS NULL THEN 0 ELSE 1
    END`` with no regular expression and no W11 on both targets; datetime, smalldatetime and uniqueidentifier are 0
    (the CASE still reads x); date, time (also a time variable, a text literal on Oracle) and datetime2 raise Msg 8116
    (R25); a text keeps the regular expressions and W11."""
    for target in env.targets:
        for text in ISNUMERIC_ONE:
            result = env.translate(text, target)
            sql = sql_of(result, tight=True) if result.ok else ""
            env.check("%s: %s is 1 for a number, 0 for NULL" % (target, text), result.ok
                      and "IS NULL THEN 0 ELSE 1 END" in sql and "REGEXP_LIKE" not in sql and " ~ " not in sql
                      and not [w for w in result.warnings if w.id == "W11"], result.refusal or sql[:300])
        for text in ISNUMERIC_ZERO:
            result = env.translate(text, target)
            sql = sql_of(result, tight=True) if result.ok else ""
            env.check("%s: %s is 0 and reads the value" % (target, text), result.ok
                      and "IS NULL THEN 0 ELSE 0 END" in sql and "REGEXP_LIKE" not in sql and " ~ " not in sql,
                      result.refusal or sql[:300])
        for text in ISNUMERIC_8116:
            result = env.translate(text, target)
            env.check("%s: %s is R25 (Msg 8116)" % (target, text), not result.ok and result.refusal.id == "R25"
                      and "Msg 8116" in result.refusal.message, result.refusal or result.sql)
        result = env.translate("SELECT ISNUMERIC(name) AS v FROM customers", target)
        sql = sql_of(result, tight=True) if result.ok else ""
        env.check("%s: ISNUMERIC of a text keeps the regular expressions and W11" % target, result.ok
                  and ("REGEXP_LIKE(" in sql if target == "oracle" else " ~ " in sql)
                  and [w for w in result.warnings if w.id == "W11"], result.refusal or sql[:300])


def char_nul(env):
    """CHAR(0) and NCHAR(0) are the NUL character on SQL Server 2022 (LEN 1, ASCII 0, measured), which PostgreSQL
    text cannot hold (CHR(0) raised 'null character not permitted'): a literal or a folded variable 0 is R25 on
    PostgreSQL; Oracle keeps CHR(0) and NCHR(0); other codes translate."""
    for text in ("SELECT CHAR(0) AS v", "SELECT NCHAR(0) AS v", "DECLARE @n int = 0; SELECT CHAR(@n) AS v",
                 "SELECT 'a' + CHAR(0) + 'b' AS v"):
        result = env.translate(text, "postgres")
        env.check("postgres: %s is R25 (the NUL character)" % text, not result.ok and result.refusal.id == "R25"
                  and "NUL character" in result.refusal.message, result.refusal or result.sql)
        result = env.translate(text, "oracle")
        sql = sql_of(result, tight=True) if result.ok else ""
        env.check("oracle: %s keeps its NUL character" % text, result.ok and ("CHR(0)" in sql or "NCHR(0)" in sql),
                  result.refusal or sql[:300])
    for text in ("SELECT CHAR(10) AS v", "SELECT CHAR(65) AS v", "SELECT NCHAR(65) AS v",
                 "SELECT CHAR(customer_id) AS v FROM customers"):
        result = env.translate(text, "postgres")
        env.check("postgres: %s translates" % text, result.ok, result.refusal)


def str_wide(env):
    """STR wrote '#' for a value of 27 and more integer digits on both targets (a TO_CHAR mask of 26 digits; SQL
    Server STR(1E30, 40) is 1000000000000000000000000000000): the mask of each rung has the integer digits of its
    bound. Oracle: a mask holds at most 63 digits (ORA-01481), so STR longer than 63 is R25, and |x| >= 10^len is the
    stars before the ROUND of the BINARY_DOUBLE (its NUMBER overflowed above 1E126: STR(1E200, 10) raised
    ORA-01426, SQL Server **********); PostgreSQL has no such limit."""
    wide = "'FM" + "9" * 39 + "0'"
    for target in env.targets:
        result = env.translate("SELECT STR(1E30, 40) AS v", target)
        sql = sql_of(result, tight=True) if result.ok else ""
        env.check("%s: STR(1E30, 40) writes 40 integer digits" % target, result.ok and wide in sql
                  and "'FM" + "9" * 40 not in sql, result.refusal or sql[:300])
        result = env.translate("SELECT STR(1.5E0, 10, 2) AS v", target)
        sql = sql_of(result, tight=True) if result.ok else ""
        env.check("%s: STR(x, 10, 2) masks 7 integer digits with 2 decimals, 8 with 1 and 10 with 0" % target,
                  result.ok and "'FM9999990.00'" in sql and "'FM99999990.0'" in sql and "'FM9999999990'" in sql,
                  result.refusal or sql[:300])
    result = env.translate("SELECT STR(1E200, 10) AS v", "oracle")
    sql = sql_of(result, tight=True) if result.ok else ""
    guard = "WHEN ABS(TO_BINARY_DOUBLE(1E200D)) >= 1E10 THEN RPAD('*', 10, '*')"
    env.check("oracle: |x| >= 10^len is the stars before any ROUND", result.ok and guard in sql
              and sql.index(guard) < sql.index("ROUND("), result.refusal or sql[:300])
    for text in ("SELECT STR(1.5E0, 64) AS v", "SELECT STR(rating, 100, 2) AS v FROM products"):
        result = env.translate(text, "oracle")
        env.check("oracle: %s is R25 (a mask of 63 digits at most)" % text, not result.ok
                  and result.refusal.id == "R25" and "63" in result.refusal.message, result.refusal or result.sql)
        result = env.translate(text, "postgres")
        env.check("postgres: %s translates" % text, result.ok, result.refusal)


W01_COUNT_ZERO = (("SELECT LEFT('abc', is_active) AS v FROM customers", "read"),
                  ("SELECT RIGHT('abc', is_active) AS v FROM customers", "read"),
                  ("SELECT REPLICATE('a', is_active) AS v FROM customers", "read"),
                  ("SELECT SPACE(is_active) AS v FROM customers", "read"),
                  ("SELECT LEFT('abc', customer_id - 1) AS v FROM customers", "read"),
                  ("DECLARE @n int = 0; SELECT RIGHT('abc', @n) AS v", "read"),
                  ("SELECT REPLICATE('a', 0) AS v", "read"), ("SELECT SPACE(0) AS v", "read"),
                  ("SELECT COALESCE(LEFT('abc', is_active), 'x') AS v FROM customers", "read"),
                  ("INSERT INTO w_edge (id, e_vc) SELECT customer_id, SPACE(is_active) FROM customers", "write"),
                  ("UPDATE customers SET name = LEFT(name, is_active)", "write"))


def w01_count_zero(env):
    """Oracle LEFT, RIGHT, REPLICATE and SPACE of a count that is 0 give
    NULL where SQL Server gives '' (an empty text is NULL on Oracle): they are producers of the W01 class. The
    translation shows W01 for a bit or int column count, a variable and a literal 0, inside COALESCE and in a write;
    PostgreSQL shows no W01 (it keeps '')."""
    for text, mode in W01_COUNT_ZERO:
        result = env.translate(text, "oracle", mode=mode)
        env.check("oracle: %s shows W01" % text, result.ok and [w for w in result.warnings if w.id == "W01"],
                  result.refusal or [w.id for w in result.warnings])
        result = env.translate(text, "postgres", mode=mode)
        env.check("postgres: %s shows no W01" % text, result.ok and not [w for w in result.warnings
                                                                         if w.id == "W01"],
                  result.refusal or [w.id for w in result.warnings])


CHECKS = [oracle_float_round, postgres_str_digits, isnumeric_kinds, char_nul, w01_count_zero, str_wide]
