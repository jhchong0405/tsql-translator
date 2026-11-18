"""Static checks of group i1 (no engine, no database).
"""

import re


def _flat(sql):
    return " ".join((sql or "").split())


PIVOT_SOURCE = "SELECT * FROM (SELECT parent_id, %s FROM products) AS s PIVOT (%s(%s) FOR parent_id IN ([1],[2])) AS p"
STDEV_FORMS = (("STDEV", "STDDEV_SAMP"), ("STDEVP", "STDDEV_POP"), ("VAR", "VAR_SAMP"), ("VARP", "VAR_POP"))


def pivot_stdev_cells(env):
    """Sibling of MX-03 (measured on SQL Server 2022): STDEV, STDEVP, VAR and VARP inside PIVOT. X25 rewrote the
    PIVOT aggregate before Q18: on PostgreSQL the formula of a float kept the rows of every value in all but one of
    its aggregates (wrong cells), and an Oracle PIVOT takes no STDDEV_SAMP, STDDEV_POP, VAR_SAMP or VAR_POP
    (ORA-56902). Q18 applies X25 to each cell of its CASE form: every aggregate of a cell reads the CASE of its
    value, and Oracle takes the CASE form."""
    for name, oracle_name in STDEV_FORMS:
        for column in ("rating", "product_id"):
            text = PIVOT_SOURCE % (column, name, column)
            result = env.translate(text, "postgres")
            flat = _flat(result.sql if result.ok else "")
            env.check("postgres: %s(%s) of PIVOT reads the CASE of its value in each aggregate" % (name, column),
                      result.ok and not re.search(r"(SUM|COUNT|STDDEV_SAMP|STDDEV_POP|VAR_SAMP|VAR_POP)\(\s*%s"
                                                  % column, flat)
                      and "CASE WHEN parent_id = 2 THEN %s END" % column in flat,
                      result.refusal or flat[:400])
            result = env.translate(text, "oracle")
            flat = _flat(result.sql if result.ok else "")
            env.check("oracle: %s(%s) of PIVOT takes the CASE form with %s" % (name, column, oracle_name),
                      result.ok and "PIVOT(" not in flat
                      and "%s(%sCASE WHEN parent_id = 1 THEN %s END)" % (
                          oracle_name, "TO_BINARY_DOUBLE(" if column == "product_id" else "", column) in flat,
                      result.refusal or flat[:400])


def pivot_float_exit(env):
    """Sibling MX-03 (measured on SQL Server 2022): SUM and AVG of a float inside PIVOT raise Msg 8115 past the float
    range, where the BINARY_DOUBLE cell of Oracle was Infinity. Oracle takes the CASE form for a float aggregate and
    guards each cell; MAX keeps the PIVOT clause (no arithmetic)."""
    for name in ("SUM", "AVG", "STDEV"):
        result = env.translate(PIVOT_SOURCE % ("rating", name, "rating"), "oracle")
        flat = _flat(result.sql if result.ok else "")
        env.check("oracle: %s(rating) of PIVOT guards each cell" % name,
                  result.ok and "PIVOT(" not in flat and flat.count("IS INFINITE") == 2,
                  result.refusal or flat[:400])
    result = env.translate(PIVOT_SOURCE % ("rating", "MAX", "rating"), "oracle")
    env.check("oracle: MAX(rating) of PIVOT keeps the PIVOT clause",
              result.ok and "PIVOT(MAX(rating)" in _flat(result.sql), result.refusal or result.sql)


GROUP_FORMS = (
    ("SELECT rating / 1E-300 AS v, SUM(rating) OVER () AS s FROM products", False),
    ("SELECT rating / 1E-300 AS v, (SELECT COUNT(*) FROM products) AS c FROM products", False),
    ("SELECT rating / 1E-300 AS v FROM products WHERE EXISTS (SELECT COUNT(*) FROM products)", False),
    ("SELECT parent_id, SUM(rating / 1E-300) AS v FROM products GROUP BY parent_id", False),
    ("SELECT parent_id, MAX(rating) / 1E-300 AS v FROM products GROUP BY parent_id", False),
    ("SELECT parent_id FROM products WHERE rating / 1E-300 > 0 GROUP BY parent_id", False),
    ("SELECT parent_id, SUM(rating) / product_id AS v FROM products GROUP BY parent_id, product_id", True),
)


def group_divisions(env):
    """Sibling MX-07 (measured on SQL Server 2022: ``rating / 1E-300`` raises Msg 8115 also next to ``SUM(rating) OVER
    ()`` or a scalar subquery COUNT): the float exit divides by zero without its divisor test only where Oracle takes
    no column of the divisor alone (ORA-00979): a select with a GROUP BY whose divisor names a column outside an
    aggregate. A window aggregate or an aggregate of a subquery makes no select grouped; a division in the argument
    of an aggregate or in WHERE is a value of a row."""
    for text, grouped in GROUP_FORMS:
        result = env.translate(text, "oracle")
        flat = _flat(result.sql if result.ok else "")
        tested = re.search(r"WHEN \S+ = 0 THEN 1 / 0 ELSE CAST\(LENGTH\('x'\) \+ 10", flat) is not None
        env.check("oracle: %s %s" % (text, "divides by zero without the divisor test" if grouped
                                     else "tests its divisor"),
                  result.ok and "IS INFINITE" in flat and tested != grouped, result.refusal or flat[:400])


def power_faults(env):
    """Sibling MX-09 (measured on SQL Server 2022): POWER of a float raises Msg 3623 for its NaN (POWER(-8E0, 0.5E0),
    Oracle gave ORA-01438, the overflow), Msg 8134 for a base 0 and a negative exponent (POWER(0E0, -1E0)), Msg 8115
    past the range; a POWER is a top of its own under another step (POWER(-8E0, 0.5E0) * 2 is Msg 3623)."""
    result = env.translate("SELECT POWER(-8E0, 0.5E0) AS v", "oracle")
    flat = _flat(result.sql if result.ok else "")
    env.check("oracle: POWER(-8E0, 0.5E0) raises Msg 3623 for NaN and Msg 8134 for a base 0",
              result.ok and "IS NAN THEN LN(LENGTH('x') * 0) WHEN ( -8E0D ) = 0 THEN 1 / 0 ELSE CAST(LENGTH('x') + 10"
              in flat, result.refusal or flat[:400])
    result = env.translate("SELECT POWER(rating, 0.5E0) * 2 AS v FROM products", "oracle")
    flat = _flat(result.sql if result.ok else "")
    env.check("oracle: POWER under a step is guarded itself", result.ok and "IS NAN THEN LN(LENGTH('x') * 0)" in flat,
              result.refusal or flat[:400])
    for text, tested in (("SELECT parent_id, POWER(rating, 0.5E0) AS v FROM products GROUP BY parent_id, rating", False),
                         ("SELECT parent_id, POWER(MIN(rating), -1E0) AS v FROM products GROUP BY parent_id", True)):
        result = env.translate(text, "oracle")
        flat = _flat(result.sql if result.ok else "")
        env.check("oracle: %s %s" % (text, "tests its base" if tested else "has no base test (ORA-00979)"),
                  result.ok and "IS NAN THEN LN(LENGTH('x') * 0)" in flat and ("= 0 THEN 1 / 0" in flat) == tested,
                  result.refusal or flat[:400])


ROUND_FORMS = (
    ("SELECT ROUND(rating, 2) AS v FROM products",
     "CASE WHEN ABS(RATING) >= 4503599627370496 THEN RATING ELSE TO_BINARY_DOUBLE( CASE WHEN RATING IS NULL"),
    ("SELECT ROUND(rating, 2, 1) AS v FROM products",
     "CASE WHEN ABS(RATING) >= 4503599627370496 THEN RATING ELSE TO_BINARY_DOUBLE( CASE WHEN RATING IS NULL"),
    ("SELECT ROUND(1E200, -2) AS v", "CASE WHEN ABS(1E200D) >= 3602879701896396800 THEN 1E200D ELSE"),
    ("SELECT ROUND(rating, product_id - 3) AS v FROM products", " IS NULL THEN NULL WHEN ABS(RATING) >= "
                                                                 "4503599627370496 AND ("),
)


def round_big(env):
    """Sibling MX-08 (measured on SQL Server 2022: ROUND(1E200, 2), ROUND(1E200, 2, 1) and ROUND(1E200, -2) are 1E200
    bit for bit; ROUND(1E200, NULL) is NULL): Oracle ROUND and TRUNC of a BINARY_DOUBLE with a scale return a NUMBER
    (ORA-01426 past about 1E126). A float of 2^52 or more keeps its value at a scale of 0 or more, and at a negative
    scale n when 10^-n * 2^55 <= |x|; inside the guard the exact binary recipe of ``exact_round_oracle`` (no Oracle
    ROUND or TRUNC of the BINARY_DOUBLE). A value that is new at each evaluation is R25: the exact recipe reads it again
   ."""
    for text, needle in ROUND_FORMS:
        result = env.translate(text, "oracle")
        flat = _flat(result.sql if result.ok else "").upper()
        env.check("oracle: %s keeps a float past 2^52" % text, result.ok and needle.upper() in flat
                  and "TO_BINARY_DOUBLE(ROUND(RATING" not in flat and "TO_BINARY_DOUBLE(TRUNC(RATING" not in flat,
                  result.refusal or flat[:400])
    result = env.translate("SELECT ROUND(RAND() * 100, 0) AS v", "oracle")
    env.check("oracle: ROUND of a random value is R25 (the exact recipe reads the value again)",
              not result.ok and result.refusal.id == "R25" and "random" in result.refusal.message,
              result.refusal or result.sql)


STDEV_FLOAT_FORMS = (
    ("SELECT STDEV(unit_price) AS v FROM products", "STDDEV_SAMP(TO_BINARY_DOUBLE(UNIT_PRICE))",
     "COUNT(CAST(unit_price AS DOUBLE PRECISION))"),
    ("SELECT VARP(qty_on_hand) OVER () AS v FROM products", "VAR_POP(TO_BINARY_DOUBLE(QTY_ON_HAND)) OVER ()",
     "CASE WHEN COUNT(CAST(qty_on_hand AS DOUBLE PRECISION)) OVER () > 0 THEN"),
    ("SELECT * FROM (SELECT parent_id, unit_price FROM products) AS s PIVOT (STDEV(unit_price) FOR parent_id IN "
     "([1],[3])) AS p", "STDDEV_SAMP(TO_BINARY_DOUBLE(CASE WHEN parent_id = 1 THEN unit_price END))",
     "COUNT(CAST(CASE WHEN parent_id = 3 THEN unit_price END AS DOUBLE PRECISION))"),
)


def stdev_float(env):
    """Sibling of MX-03 (measured on SQL Server 2022): STDEV, STDEVP, VAR and VARP of an integer, decimal or money
    value give the bits of the same aggregate of CAST(x AS float) (6 value sets); Oracle and PostgreSQL computed them
    in decimal (STDEV of unit_price 7.534421012924616 for 7.534421012924615, VAR of three decimal(18,2) values near
    1E10 0.0001 for 32768). X25 reads the argument as float; DISTINCT is R25."""
    for text, ora, pg in STDEV_FLOAT_FORMS:
        for target, needle in (("oracle", ora), ("postgres", pg)):
            result = env.translate(text, target)
            flat = _flat(result.sql if result.ok else "")
            env.check("%s: %s reads the float of its argument" % (target, text), result.ok and needle in flat,
                      result.refusal or flat[:400])


CHECKS = [pivot_stdev_cells, pivot_float_exit, group_divisions, power_faults, round_big, stdev_float]
