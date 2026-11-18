"""Static checks of group i3 (no engine, no database).
"""

def _flat(sql):
    return " ".join((sql or "").split())


def _converted(result, needle):
    """The conversion owner took the number: R25 while the table does not certify the key, else the D21 plan of the
    finalizer (``needle``: the ticks of a run-time value, or the datetime of a folded literal)."""
    if not result.ok:
        return _refused(result, " to datetime")
    return _has(result.sql, needle)


def _has(sql, needle):
    return any(n in _flat(sql) for n in ((needle,) if isinstance(needle, str) else needle))


def _refused(result, needle="", rule="R25"):
    return not result.ok and result.refusal.id == rule and needle in result.refusal.message \
        and "internal" not in result.refusal.message


INT_FOLDS = (
    ("SELECT DATEPART(year, 40000) AS v", "2009-07-08"),
    ("SELECT YEAR(1) AS v", "1900-01-02"),
    ("SELECT DATEDIFF(day, 0, 1) AS v", "1900-01-02"),
    ("SELECT DATENAME(month, 40000) AS v", "2009-07-08"),
    ("SELECT DATEPART(iso_week, 40000) AS v", "2009-07-08"),
    ("SELECT DATEPART(year, -1) AS v", "1899-12-31"),
)
CAST_FORMS = (
    ("SELECT DATEPART(year, 40000E0) AS v", "2009-07-08"),
    ("SELECT DAY(1E0) AS v", "1900-01-02"),
    ("SELECT DATEDIFF(day, 0, 1E0) AS v", "1900-01-02"),
    ("SELECT DATEDIFF_BIG(day, 0.5, 2.25) AS v", "1900-01-03 06:00:00"),
    ("SELECT MONTH(40000.5) AS v", "2009-07-08 12:00:00"),
    ("SELECT DATEPART(year, rating) AS v FROM products", "25920000"),
    ("SELECT YEAR(unit_price) AS v FROM products", "25920000"),
    ("SELECT DATEPART(year, CAST(1 AS bit)) AS v", "25920000"),
    ("SELECT DATEPART(year, CAST(40000 AS money)) AS v", "25920000"),
    ("SELECT DATENAME(weekday, 1E0) AS v", "1900-01-02"),
    ("DECLARE @f float = 40000.25; SELECT DATEPART(hour, @f) AS v", ("25920000", "2009-07-08 06:00:00")),
)
ERROR_FORMS = (
    ("SELECT EOMONTH(40000) AS v", "Msg 8116"),
    ("SELECT EOMONTH(40000E0, 1) AS v", "Msg 8116"),
    ("SELECT DATETRUNC(month, 40000) AS v", "Msg 8116"),
    ("SELECT TODATETIMEOFFSET(40000, '+01:00') AS v", "Msg 206"),
)
DATE_FORMS = (
    "SELECT DATEPART(year, order_date) AS v FROM orders",
    "SELECT DATEDIFF(day, '2020-01-01', order_date) AS v FROM orders",
    "SELECT EOMONTH(order_date, 1) AS v FROM orders",
    "SELECT DATENAME(month, order_date) AS v FROM orders",
    "SELECT order_id, DATEADD(day, DATEDIFF(day, 0, order_date), 0) AS v FROM orders",
)


def number_date_arguments(env):
    """FLOATARG-08: SQL Server converts a number argument of DATEPART, YEAR, MONTH, DAY, DATEDIFF, DATEDIFF_BIG and
    DATENAME to datetime (measured: DATEPART(year, 40000E0) is 2009, DAY(1E0) is 2). An integer literal is the
    datetime of its whole days (Msg 8115 outside the range: R50); another number is the CAST of the edge pass, which
    the conversion owner refuses while the table does not certify its key, else lowers through the D21 plan (no
    number reaches EXTRACT or TRUNC as it is).
    EOMONTH and DATETRUNC raise Msg 8116 and TODATETIMEOFFSET Msg 206 for a number (measured)."""
    for target in env.targets:
        for text, want in INT_FOLDS:
            result = env.translate(text, target)
            env.check("%s: %s reads the datetime %s" % (target, text, want),
                      result.ok and want in _flat(result.sql), result.refusal or result.sql)
        result = env.translate("SELECT DATEPART(year, -53691) AS v", target)
        env.check("%s: DATEPART(year, -53691) is R50 (Msg 8115)" % target,
                  _refused(result, "Arithmetic overflow", "R50"), result.refusal or result.sql)
        for text, needle in CAST_FORMS:
            result = env.translate(text, target)
            env.check("%s: %s is the conversion of its number to datetime (R25 while not certified)"
                      % (target, text), _converted(result, needle), result.refusal or result.sql)
        for text, msg in ERROR_FORMS:
            result = env.translate(text, target)
            env.check("%s: %s is R25 (%s)" % (target, text, msg), _refused(result, msg), result.refusal or result.sql)
        for text in DATE_FORMS:
            result = env.translate(text, target)
            env.check("%s: %s translates" % (target, text), result.ok, result.refusal)
        result = env.translate("INSERT INTO w_edge (id, e_int) VALUES (922, YEAR(40000E0))", target, mode="write")
        env.check("%s: INSERT .. YEAR(40000E0) is the float to datetime conversion" % target,
                  _converted(result, "2009-07-08"), result.refusal or result.sql)
        result = env.translate("INSERT INTO w_edge (id, e_int) VALUES (922, YEAR(40000))", target, mode="write")
        env.check("%s: INSERT .. YEAR(40000) translates" % target, result.ok and "2009-07-08" in _flat(result.sql),
                  result.refusal or result.sql)


DATEADD_CASTS = (
    ("SELECT DATEADD(day, 1, 1.5E0) AS v", "1900-01-02 12:00:00"),
    ("SELECT DATEADD(day, 0, 0.00000005787037037) AS v", "1900-01-01 00:00:00.003"),
    ("DECLARE @f float = 0.1234567; SELECT DATEADD(day, 0, @f) AS v", ("25920000", "1900-01-01 02:57:46.66")),
    ("SELECT DATEADD(day, 0, rating) AS v FROM products", "25920000"),
    ("SELECT DATEADD(day, 1, unit_price) AS v FROM products", "25920000"),
)
DATEADD_FOLDS = (
    ("SELECT DATEADD(day, 1, 0) AS v", "1900-01-01"),
    ("SELECT DATEADD(month, 1, 40000) AS v", "2009-07-08"),
    ("SELECT DATEADD(day, 1, -1) AS v", "1899-12-31"),
)


def dateadd_number_dates(env):
    """The date of DATEADD: an integer literal keeps its fold (the DATEADD(day, DATEDIFF(day, 0, x), 0) idiom); another
    number takes the CAST of the edge pass, not T0 + n days (which kept neither the 1/300 s grid nor the range:
    DATEADD(day, 0, @f) of 0.1234567 was 02:57:46.65888 on PostgreSQL, 02:57:46.660 on SQL Server; DATEADD(day, 0,
    0.00000005787037037) was .007 on both targets, .003 on SQL Server, measured)."""
    for target in env.targets:
        for text, needle in DATEADD_CASTS:
            result = env.translate(text, target)
            env.check("%s: %s is the conversion of its number to datetime" % (target, text),
                      _converted(result, needle), result.refusal or result.sql)
        for text, needle in DATEADD_FOLDS:
            result = env.translate(text, target)
            env.check("%s: %s folds its date %s" % (target, text, needle),
                      result.ok and needle in _flat(result.sql), result.refusal or result.sql)
        result = env.translate("SELECT DATEADD(day, 0, -53691) AS v", target)
        env.check("%s: DATEADD(day, 0, -53691) is R50 (Msg 8115)" % target,
                  _refused(result, "Arithmetic overflow", "R50"), result.refusal or result.sql)


TZOFFSET_ERRORS = (
    ("SELECT DATEPART(tzoffset, order_date) AS v FROM orders", "datetime"),
    ("SELECT DATEPART(tzoffset, due_date) AS v FROM orders", "date"),
    ("SELECT DATEPART(tz, CAST('2024-01-01' AS smalldatetime)) AS v", "smalldatetime"),
    ("SELECT DATEPART(tzoffset, 40000) AS v", "datetime"),
)
TZOFFSET_VALUES = (
    "SELECT DATEPART(tzoffset, ordered_at) AS v FROM orders",
    "SELECT DATEPART(tzoffset, CAST('2024-01-01' AS datetime2)) AS v",
    "SELECT DATEPART(tzoffset, CAST('2024-01-01 10:00 +05:30' AS datetimeoffset)) AS v",
)


def tzoffset_kinds(env):
    """DATEPART(tzoffset) of a date, datetime or smalldatetime value (also of a number, read as datetime) raises Msg
    9810 on SQL Server (measured); both targets returned 0. datetime2 is 0 and datetimeoffset its offset."""
    for target in env.targets:
        for text, kind in TZOFFSET_ERRORS:
            result = env.translate(text, target)
            env.check("%s: %s is R25 (Msg 9810)" % (target, text),
                      _refused(result, "tzoffset) of a %s value (SQL Server Msg 9810" % kind),
                      result.refusal or result.sql)
        for text in TZOFFSET_VALUES:
            result = env.translate(text, target)
            env.check("%s: %s translates" % (target, text), result.ok, result.refusal)


ISDATE_TEXTS = ("SELECT ISDATE(20200101) AS v", "SELECT ISDATE(customer_id) AS v FROM customers",
                "SELECT ISDATE(CAST(20200101 AS bigint)) AS v")
ISDATE_REFUSED = ("SELECT ISDATE(20200101.0) AS v", "SELECT ISDATE(20200101E0) AS v",
                  "SELECT ISDATE(CAST(20200101 AS money)) AS v", "SELECT ISDATE(CAST(1 AS bit)) AS v")


def isdate_numbers(env):
    """ISDATE of a number reads its varchar text on SQL Server (ISDATE(20200101) is 1, ISDATE(20200101.0) and
    ISDATE(CAST(20200101 AS money)) are 0, measured): an int value takes its text (PostgreSQL had no TRIM of an
    integer; Oracle TRIM of a NUMBER dropped the decimal places and gave 1); another number is R25."""
    want = {"oracle": "TRIM(TO_CHAR(", "postgres": "AS TEXT)"}
    for target in env.targets:
        for text in ISDATE_TEXTS:
            result = env.translate(text, target)
            env.check("%s: %s reads the text of the int" % (target, text),
                      result.ok and want[target] in _flat(result.sql), result.refusal or result.sql)
        for text in ISDATE_REFUSED:
            result = env.translate(text, target)
            env.check("%s: %s is R25" % (target, text), _refused(result, "ISDATE of a"), result.refusal or result.sql)


def certified_number_dates(env):
    """FLOATARG-08: where the conversion table certifies the key (the seed table of ``tsql_convert``), a number
    argument goes through the D21 plan of the target finalizer: a float literal folds through the facts model, a
    float column takes the whole ticks of its exact binary value (25920000 ticks a day)."""
    from tsql_translator import tsql_convert
    saved = tsql_convert.install({c.key: c for c in tsql_convert.seed_conversions()})
    try:
        for target in env.targets:
            result = env.translate("SELECT DATEPART(year, 40000E0) AS v", target)
            env.check("%s: certified: DATEPART(year, 40000E0) reads 2009-07-08" % target,
                      result.ok and "2009-07-08" in _flat(result.sql), result.refusal or result.sql)
            for text, needle in CAST_FORMS + DATEADD_CASTS:
                result = env.translate(text, target)
                env.check("%s: certified: %s takes the D21 plan (%s)" % (target, text, needle),
                          result.ok and _has(result.sql, needle), result.refusal or result.sql)
    finally:
        tsql_convert.install(saved)


CHECKS = [number_date_arguments, dateadd_number_dates, tzoffset_kinds, isdate_numbers, certified_number_dates]
