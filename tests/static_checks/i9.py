"""Static checks of group i9 (no engine, no database).
"""
import importlib
import sys
from decimal import Decimal
from fractions import Fraction


def _flat(sql):
    return " ".join((sql or "").split())


def _module(env, folder, name):
    path = str(env.tool_dir / folder)
    if path not in sys.path:
        sys.path.insert(0, path)
    return importlib.import_module(name)


LAG_TRANSLATED = (
    ("SELECT LAG(1, 0.99999999999999999E0, 7) OVER (ORDER BY (SELECT NULL)) AS v", "LAG(1, 1, 7)"),
    ("SELECT LEAD(1, 0.99999999999999999E0, 7) OVER (ORDER BY (SELECT NULL)) AS v", "LEAD(1, 1, 7)"),
    ("SELECT LAG(1, (0.99999999999999999E0), 7) OVER (ORDER BY (SELECT NULL)) AS v", "LAG(1, 1, 7)"),
    ("SELECT LAG(1, 2.9999999999999999E0, 7) OVER (ORDER BY customer_id) AS v FROM customers", "LAG(1, 3, 7)"),
    ("SELECT LAG(1, $2.5, 7) OVER (ORDER BY customer_id) AS v FROM customers", "LAG(1, 3, 7)"),
    ("SELECT LEAD(1, 1.5, 7) OVER (ORDER BY customer_id) AS v FROM customers", "LEAD(1, 1, 7)"),
    ("SELECT LAG(1, 9223372036854775295E0, 7) OVER (ORDER BY (SELECT NULL)) AS v", "LAG(1, 2147483647, 7)"),
)
LAG_REFUSED = (
    ("SELECT LAG(1, 9223372036854775807E0, 7) OVER (ORDER BY (SELECT NULL)) AS v", "Msg 8115"),
    ("SELECT LAG(1, -0.99999999999999999E0, 7) OVER (ORDER BY (SELECT NULL)) AS v", "Msg 8730"),
    ("INSERT INTO w_edge (id, e_int) SELECT 101, LAG(1, 9223372036854775807E0, 7) OVER (ORDER BY (SELECT NULL))",
     "Msg 8115"),
)


def lag_offset_source(env):
    """The constant offset of LAG and LEAD folds through its source type (measured on SQL Server 2022:
    LAG(1, 0.99999999999999999E0, 7) reads the binary64 value 1 and gives 7, 9223372036854775807E0 is 2^63 and raises
    Msg 8115, -0.99999999999999999E0 is -1 and raises Msg 8730, $2.5 rounds to 3, 1.5 truncates to 1)."""
    for text, needle in LAG_TRANSLATED:
        result = env.translate(text, "postgres")
        sql = _flat(result.sql) if result.ok else ""
        env.check("postgres: %s has %s" % (text[:64], needle), result.ok and needle in sql,
                  result.refusal.message[:200] if not result.ok else sql[:300])
    result = env.translate(LAG_TRANSLATED[0][0], "oracle")
    env.check("oracle: LAG(1, 0.99999999999999999E0, 7) translates (the bigint conversion of the float literal "
              "folds to the integer 1 of the plan)",
              result.ok and "LAG(1, CAST(1 AS NUMBER(19)), 7)" in _flat(result.sql),
              result.refusal.message[:200] if not result.ok else _flat(result.sql)[:300])
    for text, needle in LAG_REFUSED:
        for target in env.targets:
            result = env.translate(text, target, mode="write" if text.startswith("INSERT") else "read")
            env.check("%s: %s is refused (%s)" % (target, text[:70], needle),
                      not result.ok and needle in result.refusal.message,
                      result.refusal.message[:200] if not result.ok else _flat(result.sql)[:200])


OVERFLOW_MSSQL = "Msg 8115: Arithmetic overflow error converting expression to data type bigint."
STAGE_CASES = (
    ("a statement error against a check error", OVERFLOW_MSSQL, "check: NumericValueOutOfRange: integer out of "
     "range", "postgres", "SILENT"),
    ("an Oracle statement error against a check error", OVERFLOW_MSSQL, "check: ORA-01438: value larger than "
     "specified precision allowed for this column", "oracle", "SILENT"),
    ("a check error against a statement error", "check: " + OVERFLOW_MSSQL, "NumericValueOutOfRange: integer out "
     "of range", "postgres", "LOUD"),
    ("two statement errors of one class", OVERFLOW_MSSQL, "NumericValueOutOfRange: integer out of range", "postgres",
     "PASS"),
    ("two check errors of one class", "check: " + OVERFLOW_MSSQL, "check: NumericValueOutOfRange: integer out of "
     "range", "postgres", "PASS"),
)


def judge_stages(env):
    """Two errors pass only in one stage. The write-matrix judge (also of the write set of required cells
    and of the sibling helper sib.py, which call it) and the corpus judge: SQL Server raised Msg 8115 in the INSERT
    of LAG(1, 9223372036854775807E0, 7), PostgreSQL stored 7 and its check query raised an overflow (PASS before)."""
    matrix = _module(env, "tools", "tsql_write_matrix")
    engines = _module(env, "tests/engines", "check_tsql_engines")
    got = []
    for name, ref_error, got_error, target, want in STAGE_CASES:
        status, _ = matrix.judge({"ok": False, "error": ref_error}, {"ok": False, "error": got_error}, None, None,
                                 engines, False, target)
        got.append((name, status, want))
    env.check("write-matrix judge: a statement error against a check-query error is SILENT, the other way LOUD, one "
              "stage compares the classes", all(s == w for _, s, w in got), [(n, s) for n, s, w in got if s != w])
    ok_run = {"ok": True, "error": None, "result_sets": [], "affected": 1}
    bad_check = {"ok": False, "error": "NumericValueOutOfRange: integer out of range"}
    bad_main = {"ok": False, "error": OVERFLOW_MSSQL}
    args = ({"id": "g9"}, True)
    write_then_check = engines.compare_target(*args, bad_main, None, ok_run, bad_check, False, False, {}, "postgres")
    check_then_write = engines.compare_target(*args, ok_run, {"ok": False, "error": OVERFLOW_MSSQL}, bad_check, None,
                                              False, False, {}, "postgres")
    same_stage = engines.compare_target(*args, bad_main, None, bad_check, None, False, False, {}, "postgres")
    env.check("corpus judge: a statement error against a check-query error is a difference (both ways); two "
              "statement errors of one class agree", write_then_check is not None and check_then_write is not None
              and same_stage is None, [write_then_check, check_then_write, same_stage])


FAR_ROUND = (
    ("SELECT ROUND(1E0, -120) AS v", "0D"),
    ("SELECT ROUND(1E200, -300) AS v", "0D"),
    ("SELECT ROUND(1E0, -400) AS v", "0D"),
    ("SELECT ROUND(5E307, -308) AS v", "1E+308D"),
    ("SELECT ROUND(-5E307, -308) AS v", "-1E+308D"),
    ("SELECT ROUND(1.5E200, -200) AS v", "1E+200D"),
    ("SELECT ROUND(2.5E200, -200) AS v", "3E+200D"),
    ("SELECT ROUND(1.25E200, -199) AS v", "1.3E+200D"),
    ("SELECT ROUND(5E125, -126) AS v", "0D"),
    ("SELECT ROUND(1.7E308, -308, 1) AS v", "1E+308D"),
    ("SELECT ROUND(5E307, -308, 1) AS v", "0D"),
    ("SELECT ROUND(1.7E308, -308) AS v", "+ 10 AS NUMBER(1)"),
    ("SELECT ROUND(e_flt, -300) AS v FROM w_edge", "WHEN ABS(E_FLT) < 5E+299D THEN 0D"),
    ("SELECT ROUND(e_flt, -120) AS v FROM w_edge", "WHEN ABS(E_FLT) >= 3.602879701896397E+136D THEN E_FLT WHEN "
                                                   "ABS(E_FLT) < 5.0000000000000006E+119D THEN 0D"),
    ("SELECT ROUND(e_flt, -120, 1) AS v FROM w_edge", "WHEN ABS(E_FLT) < 1.0000000000000001E+120D THEN 0D"),
    ("SELECT ROUND(e_flt, -400) AS v FROM w_edge", "WHEN ABS(E_FLT) <= 1.7976931348623157E+308D THEN 0D"),
)


def far_round_oracle(env):
    """Oracle ROUND(x, -d) of a float with d > 108 (measured on SQL Server 2022: ROUND(1E0, -120),
    ROUND(1E200, -300) and ROUND(1E0, -400) are 0, ROUND(5E307, -308) 1E308, ROUND(1.5E200, -200) 1E200 (the exact
    binary value is below 1.5 * 10^200), ROUND(2.5E200, -200) 3E200, ROUND(1.25E200, -199) 1.3E200, ROUND(5E125,
    -126) 0, ROUND(1.7E308, -308, 1) 1E308, ROUND(5E307, -308, 1) 0; ROUND(1.7E308, -308) raises Msg 8115): no NUMBER
    literal past 1E126 (ORA-01426 for every x), a float literal folds, a column gets BINARY_DOUBLE bounds. The bound
    of a scale from -1 to -108 stays the NUMBER literal; PostgreSQL CASTs the NUMERIC result to DOUBLE PRECISION."""
    expr = _module(env, "", "tsql_translator.tsql_expr")
    for text, needle in FAR_ROUND:
        result = env.translate(text, "oracle")
        sql = _flat(result.sql) if result.ok else ""
        env.check("oracle: %s has %s" % (text[:50], needle[:60]), result.ok and needle in sql and not any(
            len(word) > 120 and word.isdigit() for word in sql.replace("(", " ").replace(")", " ").split()),
            result.refusal.message[:200] if not result.ok else sql[:400])
    result = env.translate("SELECT ROUND(1E200, -2) AS v", "oracle")
    env.check("oracle: ROUND(1E200, -2) keeps the NUMBER bound", result.ok and ">= 3602879701896396800 THEN 1E200D"
              in _flat(result.sql), _flat(result.sql)[:300] if result.ok else result.refusal.message[:200])
    for text in ("SELECT ROUND(1.7E308, -308) AS v", "SELECT ROUND(5E307, -308, 1) AS v", "SELECT ROUND(1E0, -1) AS v",
                 "SELECT ROUND(1E300, -291) AS v"):
        result = env.translate(text, "postgres")
        sql = _flat(result.sql) if result.ok else ""
        env.check("postgres: %s is CAST AS DOUBLE PRECISION" % text,
                  result.ok and sql.rstrip().endswith("AS DOUBLE PRECISION) AS v"), sql[-200:])
    env.check("_double_at_least: the least binary64 at or above 10^300 / 2, 10^120 * 2^55 and none past the range",
              expr._double_at_least(Fraction(10) ** 300 / 2) == "5E+299D"
              and float(expr._double_at_least(Fraction(10) ** 120 * 2 ** 55)[:-1]) >= 10 ** 120 * 2 ** 55
              and expr._double_at_least(Fraction(10) ** 309) is None, "")


DECIMAL_TYPES = (
    (("sub", (38, 37), (38, 37)), (38, 37)), (("add", (30, 10), (30, 20)), (38, 18)),
    (("sub", (38, 10), (38, 30)), (38, 10)), (("add", (38, 30), (38, 2)), (38, 2)),
    (("add", (38, 35), (1, 0)), (38, 35)), (("add", (38, 32), (38, 32)), (38, 32)),
    (("add", (38, 20), (10, 0)), (38, 20)), (("add", (38, 6), (38, 6)), (38, 6)), (("sub", (38, 5), (38, 5)), (38, 5)),
    (("add", (20, 10), (30, 25)), (36, 25)), (("mul", (38, 37), (2, 1)), (38, 35)),
    (("mul", (38, 10), (38, 10)), (38, 6)), (("mul", (20, 10), (20, 10)), (38, 17)),
    (("mod", (38, 37), (38, 37)), (38, 37)), (("mod", (30, 10), (30, 20)), (30, 20)),
)
A37 = "1.0000000000000000000000000000000000000"
B37 = "1.0000000000000000000000000000000000001"
DEFAULTS = (
    ("v float DEFAULT (SQRT(%s - %s) * 1E0)" % (A37, B37), "Msg 3623"),
    ("v float DEFAULT ((9.5000000000000000000000000000000000000 + 0.5000000000000000000000000000000000000) * 1E0)",
     "Msg 8115"),
    ("v float DEFAULT (SQRT(1.00000000000000000000000000000000000 - 1.000000000000000000000000000000000004 * 1.0) "
     "* 1E0)", None),
    ("v decimal(38,35) DEFAULT (1.000000000000000000000000000000000005 * 1.0)", None),
    ("v bigint DEFAULT (-(-2147483648))", None),
    ("v int DEFAULT (-(-2147483648))", "Msg 8115"),
)


def decimal_steps(env):
    """+ and - keep the scale 38 - max(p1 - s1, p2 -
    s2) past 38 digits (SQL_VARIANT_PROPERTY of 10 pairs; the translation rounded (38,37) - (38,37) to 36 places and
    gave 0 on both targets); the DEFAULT fold types each step and rounds there (1.000000000000000000000000000000000005
    * 1.0 is 1.00000000000000000000000000000000001; SQRT(1.0 - 1.000000000000000000000000000000000004 * 1.0) * 1E0 is
    0; -(-2147483648) is the numeric 2147483648)."""
    expr = _module(env, "", "tsql_translator.tsql_expr")
    wrong = [(args, expr.decimal_result(*args), want) for args, want in DECIMAL_TYPES
             if expr.decimal_result(*args) != want]
    env.check("decimal_result: the measured SQL Server precision and scale of 15 pairs", not wrong, wrong)
    import sqlglot
    product = expr._fold_exact(sqlglot.parse_one("1.000000000000000000000000000000000005 * 1.0", read="tsql"))
    env.check("_fold_exact: a product of scale 38 rounds half away from zero to the scale 35 of its type",
              product == (Decimal("1.00000000000000000000000000000000001"), "decimal"), product)
    for column, needle in DEFAULTS:
        text = "CREATE TABLE t_g9 (id int, %s)" % column
        result = env.translate(text, "oracle", mode="write")
        if needle is None:
            env.check("oracle: %s translates" % column[:80], result.ok,
                      result.refusal.message[:200] if not result.ok else "")
        else:
            env.check("oracle: %s is refused (%s)" % (column[:80], needle),
                      not result.ok and needle in result.refusal.message,
                      result.refusal.message[:200] if not result.ok else _flat(result.sql)[:200])
    for target in env.targets:
        result = env.translate("SELECT %s - %s AS v" % (A37, B37), target)
        env.check("%s: decimal(38,37) - decimal(38,37) keeps 37 places (no ROUND)" % target,
                  result.ok and "ROUND" not in result.sql.upper(), _flat(result.sql)[:200] if result.ok else "")


WINDOW_KEPT = (
    "SELECT ROW_NUMBER() OVER (ORDER BY 1 / 0) AS n FROM customers",
    "SELECT ROW_NUMBER() OVER (ORDER BY 1 % 0) AS n FROM customers",
    "SELECT ROW_NUMBER() OVER (ORDER BY 2147483647 + 1) AS n FROM customers",
    "SELECT ROW_NUMBER() OVER (ORDER BY 1E308 * 10) AS n FROM customers",
    "SELECT ROW_NUMBER() OVER (ORDER BY 0 * (1 / 0)) AS n FROM customers",
    "SELECT ROW_NUMBER() OVER (ORDER BY CAST(1 / 0 AS int)) AS n FROM customers",
    "SELECT ROW_NUMBER() OVER (ORDER BY 1 / 0.0) AS n FROM customers",
    "SELECT ROW_NUMBER() OVER (ORDER BY 1E0 / 0) AS n FROM customers",
    "SELECT RANK() OVER (ORDER BY 1 / 0 DESC) AS n FROM customers",
    "SELECT SUM(customer_id) OVER (ORDER BY 1 / 0) AS n FROM customers",
    "SELECT ROW_NUMBER() OVER (ORDER BY 99999999999999999999999999999999999999 + 1) AS n FROM customers",
    "SELECT ROW_NUMBER() OVER (ORDER BY SQRT(-1)) AS n FROM customers",
    "SELECT ROW_NUMBER() OVER (ORDER BY LOG(0)) AS n FROM customers",
)
KEY_REFUSED = (
    ("SELECT ROW_NUMBER() OVER (ORDER BY 1 / 1) AS n FROM customers", "Msg 5308 or 5309"),
    ("SELECT ROW_NUMBER() OVER (ORDER BY CASE WHEN 1 = 0 THEN 1 / 0 ELSE 2 END) AS n FROM customers",
     "Msg 5308 or 5309"),
    ("SELECT ROW_NUMBER() OVER (ORDER BY COALESCE(1, 1 / 0)) AS n FROM customers", "Msg 5308 or 5309"),
    ("SELECT ROW_NUMBER() OVER (ORDER BY NULL / 0) AS n FROM customers", "Msg 5308 or 5309"),
    ("SELECT ROW_NUMBER() OVER (ORDER BY 9223372036854775807 + 1) AS n FROM customers", "Msg 5308 or 5309"),
    ("SELECT ROW_NUMBER() OVER (ORDER BY -(-2147483648)) AS n FROM customers", "Msg 5308 or 5309"),
    ("SELECT customer_id FROM customers ORDER BY 1 / 0", "Msg 8134 on SQL Server for each row"),
    ("SELECT customer_id FROM customers ORDER BY 1 / 0 OFFSET 0 ROWS", "Msg 8134"),
    ("SELECT customer_id FROM customers ORDER BY 2147483647 + 1", "Msg 8115"),
    ("SELECT customer_id FROM customers ORDER BY 1E308 * 10", "Msg 8115"),
    ("SELECT customer_id FROM customers ORDER BY SQRT(-1)", "Msg 3623"),
    ("SELECT STRING_AGG(code, ',') WITHIN GROUP (ORDER BY 1 / 0) AS s FROM customers", "Msg 8134"),
    ("SELECT customer_id FROM customers ORDER BY 1 + 1", "Msg 408"),
)


def failed_fold_keys(env):
    """Measured on SQL Server 2022: a constant ORDER BY key whose fold raises is no constant there. A
    window takes it without evaluating it (ROW_NUMBER() OVER (ORDER BY 1 / 0) numbers the rows; RANK() gives 1 and
    SUM() the sum of the partition; PARTITION BY 1 / 0 is one partition), where both targets refused it or raised:
    the key becomes (SELECT NULL) (NULL on Oracle, Q06). The ORDER BY of a query and WITHIN GROUP evaluate it for each
    row: R25 with that error (Msg 8134, 8115, 3623). A fold that does not raise keeps Msg 5308 or 5309 (1 / 1,
    CASE WHEN 1 = 0 THEN 1 / 0 ELSE 2 END, COALESCE(1, 1 / 0), NULL / 0, -(-2147483648)) and Msg 408."""
    for text in WINDOW_KEPT:
        for target, needle in (("oracle", "ORDER BY NULL"), ("postgres", "ORDER BY (SELECT NULL)")):
            result = env.translate(text, target)
            sql = _flat(result.sql) if result.ok else ""
            env.check("%s: %s takes %s" % (target, text[:72], needle), result.ok and needle in sql.replace(
                "( SELECT NULL )", "(SELECT NULL)"), result.refusal.message[:200] if not result.ok else sql[:300])
    for text, needle in KEY_REFUSED:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is refused (%s)" % (target, text[:72], needle),
                      not result.ok and needle in result.refusal.message,
                      result.refusal.message[:200] if not result.ok else _flat(result.sql)[:200])
    for target in env.targets:
        result = env.translate("SELECT customer_id, ROW_NUMBER() OVER (PARTITION BY 1 / 0 ORDER BY customer_id) AS n "
                               "FROM customers", target)
        sql = _flat(result.sql) if result.ok else ""
        env.check("%s: PARTITION BY 1 / 0 becomes PARTITION BY NULL" % target,
                  result.ok and "PARTITION BY NULL" in sql and "/ 0" not in sql,
                  result.refusal.message[:200] if not result.ok else sql[:300])
        result = env.translate("SELECT ROW_NUMBER() OVER (ORDER BY 1 / 0 * customer_id) AS n FROM customers", target)
        sql = _flat(result.sql) if result.ok else ""
        env.check("%s: a key with a column keeps its division (SQL Server raises Msg 8134 for each row)" % target,
                  result.ok and "/ 0" in sql, result.refusal.message[:200] if not result.ok else sql[:300])


CHECKS = [lag_offset_source, judge_stages, far_round_oracle, decimal_steps, failed_fold_keys]
