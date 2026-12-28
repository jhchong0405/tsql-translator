"""Static checks of the text of a datetimeoffset result, of the offset inside a date text, and of the date parts of a
time. No engine: the engine proof is the corpus cases (measured on SQL Server 2022, Oracle XE 18c and PostgreSQL 16).

* ``dto_result_text``: a text result of COALESCE, ISNULL, CASE, IIF or CHOOSE with a datetimeoffset result type
  converts to that type in SQL Server (measured: ``CHOOSE(2, @o, '2024-01-01 00:00:00.4 +00:00') = @o`` of a
  datetimeoffset(0) @o is true, and the same for COALESCE, ISNULL, CASE, a simple CASE and IIF, in WHERE, IN, BETWEEN,
  DATEDIFF, ORDER BY, GROUP BY, COUNT(DISTINCT ..) and an INSERT value). ``tsql_date_casts.l01_literal`` left the text
  bare for the datetimeoffset kind, so PostgreSQL kept .4 (SILENT) and Oracle raised ORA-00932 (LOUD); an earlier
  change gave CHOOSE to L01 too (it had the CAST of the conversion table before). The text is now the ``_dto_literal``
  of the result type: the most fraction digits of the date and time values (measured: a CASE of a datetimeoffset(0)
  and a datetimeoffset(3) is datetimeoffset(3), of a datetime and a datetimeoffset(0) datetimeoffset(3)), lazy as the
  other result texts (``CHOOSE(1, @o, 'N/A')`` is @o, ``CHOOSE(2, ..)`` Msg 241, an offset of +14:01 Msg 241, a UTC
  time past 9999-12-31 Msg 8114, each only where SQL Server reads it). The second argument of NULLIF is the
  datetimeoffset(7) that SQL Server compares (measured: NULLIF of a datetimeoffset(2) and '.. 00:00:00.004 +00:00' is
  the value, and '.. 00:00:00.00000001 +00:00' NULL); 'N/A' there stays R50. Now every such text result is R25 now
  (``tsql_date_offsets.d22_result``, check q1.dto_result_refused), in every context and in the output column; the
  conversion of the NULLIF second argument stays.
* ``lazy_offset_local`` (a sibling in ``tsql_date_text._parse``): a text with an offset in a date, time or datetime2
  result is read by its local part (``offset_stripped``), and the second read did not get ``lazy``, so a local part
  that SQL Server cannot convert was R50 at translation time (measured: ``COALESCE(CAST('2024-01-01' AS datetime2(0)),
  '2024-02-31 00:00:00 +08:00') = ..`` is true, ``CHOOSE(2, CAST('2024-01-01' AS date), '2024-02-31 00:00:00
  +08:00')`` Msg 241 where it is read). It is the run-time error of ``lazy_raise`` now; NULLIF stays R50.
* ``mixed_dto_result`` (a sibling of the P1 in ``tsql_date_casts._literal_context``): the result type of COALESCE,
  CASE, IIF or CHOOSE of a date, datetime, smalldatetime or datetime2 value and a datetimeoffset value is
  datetimeoffset (measured: a CASE of a NULL datetime and a NULL datetimeoffset(0) converts '2024-01-01 00:00:00.1236
  +00:00' to 2024-01-01 00:00:00.124 +00:00). the kinds of a result had no datetimeoffset, so L01 took the first date
  value (the datetime) and made the offset text a run-time error on both targets (LOUD). Such a result is R25 now
  (``d22_result``); ``DATE_TIME_KINDS`` holds datetimeoffset, so L01 leaves the text to that refusal.
* ``date_time_part`` (found by the function argument context of the case set): DATEPART and DATENAME of hour, minute,
  second, millisecond, microsecond or nanosecond of a date value raise Msg 9810 in SQL Server 2022 (measured: a CAST,
  a date column, a date variable, a CASE of date values; NULL for a NULL value). Oracle gave 0 (SILENT) and PostgreSQL
  raised "unit not supported for type date" (another error class). ``tsql_date_math.datepart_sql`` refuses them now
  (R25 with the SQL Server message), as it refuses a date part of a time value; a text argument (DATEPART(hour,
  '2024-01-01') is 0) and the date parts of a date value stay.
"""

from .helpers import sql_of

O0 = "CAST('2024-01-01 00:00:00 +00:00' AS datetimeoffset(0))"
TEXT = "'2024-01-01 00:00:00.4 +00:00'"
RESULT_FORMS = (
    "CHOOSE(2, %s, %s)" % (O0, TEXT),
    "COALESCE(CAST(NULL AS datetimeoffset(0)), %s)" % TEXT,
    "COALESCE(%s, %s)" % (TEXT, O0),
    "ISNULL(CAST(NULL AS datetimeoffset(0)), %s)" % TEXT,
    "CASE WHEN 1 = 0 THEN %s ELSE %s END" % (O0, TEXT),
    "CASE WHEN 1 = 1 THEN %s ELSE %s END" % (TEXT, O0),
    "CASE 1 WHEN 2 THEN %s ELSE %s END" % (O0, TEXT),
    "IIF(1 = 0, %s, %s)" % (O0, TEXT),
)
ROW_FORMS = (
    "CHOOSE(k, %s, %s)" % (O0, TEXT),
    "COALESCE(CASE WHEN k = 1 THEN %s END, %s)" % (O0, TEXT),
    "CASE k WHEN 1 THEN %s ELSE %s END" % (O0, TEXT),
    "IIF(k = 1, %s, %s)" % (O0, TEXT),
)
CONTEXTS = (
    "SELECT 1 AS v WHERE %%s = %s" % O0,
    "SELECT 1 AS v WHERE %%s IN (%s)" % O0,
    "SELECT 1 AS v WHERE %s IN (%%s)" % O0,
    "SELECT 1 AS v WHERE %%s BETWEEN %s AND %s" % (O0, O0),
    "SELECT DATEDIFF(millisecond, %s, %%s) AS v" % O0,
    "SELECT DATEPART(millisecond, %s) AS v",
)
ROW_CONTEXTS = (
    "SELECT TOP 1 k FROM (VALUES (1), (2)) AS t(k) ORDER BY %s DESC, k",
    "SELECT COUNT(*) AS n FROM (VALUES (1), (2)) AS t(k) GROUP BY %s",
    "SELECT COUNT(DISTINCT %s) AS n FROM (VALUES (1), (2)) AS t(k)",
)
DIGITS = (
    ("SELECT 1 AS v WHERE CASE WHEN 1 = 0 THEN %s WHEN 1 = 0 THEN CAST(NULL AS datetimeoffset(3)) ELSE "
     "'2024-01-01 00:00:00.1236 +05:30' END = %s" % (O0, O0), "TIMESTAMP '2024-01-01 00:00:00.124'"),
    ("SELECT 1 AS v WHERE COALESCE(CAST(NULL AS datetimeoffset(0)), CAST(NULL AS datetime2(5)), "
     "'2024-01-01 00:00:00.123456 +00:00') = %s" % O0, "TIMESTAMP '2024-01-01 00:00:00.12346'"),
    ("SELECT 1 AS v WHERE ISNULL(CAST(NULL AS datetimeoffset(2)), '2024-01-01 00:00:00.126 +00:00') = %s" % O0,
     "TIMESTAMP '2024-01-01 00:00:00.13'"),
)
MIXED = (
    ("SELECT 1 AS v WHERE CASE WHEN 1 = 0 THEN CAST(NULL AS datetime) WHEN 1 = 0 THEN CAST(NULL AS datetimeoffset(0)) "
     "ELSE '2024-01-01 00:00:00.1236 +00:00' END = %s" % O0, "TIMESTAMP '2024-01-01 00:00:00.124'"),
    ("SELECT 1 AS v WHERE COALESCE(CAST(NULL AS date), CAST(NULL AS datetimeoffset(2)), "
     "'2024-01-01 00:00:00.1236 +05:00') = %s" % O0, "TIMESTAMP '2024-01-01 00:00:00.12'"),
    ("SELECT 1 AS v WHERE CHOOSE(3, CAST(NULL AS datetime2(5)), CAST(NULL AS datetimeoffset(2)), "
     "'2024-01-01 00:00:00.123456 +00:00') = %s" % O0, "TIMESTAMP '2024-01-01 00:00:00.12346'"),
)
NULLIF_SEVEN = ("SELECT 1 AS v WHERE NULLIF(%s, %s) = %s" % (O0, TEXT, O0), "TIMESTAMP '2024-01-01 00:00:00.4'")
LAZY = (
    "SELECT 1 AS v WHERE CHOOSE(1, %s, 'N/A') = %s" % (O0, O0),
    "SELECT 1 AS v WHERE COALESCE(%s, '2024-01-01 00:00:00 +14:01') = %s" % (O0, O0),
    "SELECT 1 AS v WHERE IIF(1 = 1, %s, '9999-12-31 16:00:00 -08:00') = %s" % (O0, O0),
    "SELECT DATEDIFF(millisecond, %s, CASE WHEN 1 = 1 THEN %s ELSE 'N/A' END) AS v" % (O0, O0),
)
LAZY_ERROR = "'Conversion failed when converting date and/or time from character string: ' || '"
VARIABLE = ("DECLARE @s varchar(40) = %s; SELECT 1 AS v WHERE CHOOSE(2, %s, @s) = %s" % (TEXT, O0, O0))
WRITE = "INSERT INTO w_edge (id, e_dt2) VALUES (900, CHOOSE(2, %s, %s))" % (O0, TEXT)
OUTPUT = ("SELECT CHOOSE(2, %s, %s) AS v" % (O0, TEXT), "SELECT COALESCE(CAST(NULL AS datetimeoffset(0)), %s) AS v"
          % TEXT)


def _converted(env, text, target, mode="read"):
    result = env.translate(text, target, mode=mode)
    env.check("%s: %s is R25" % (target, text),
              not result.ok and result.refusal.id == "R25" and "datetimeoffset result" in result.refusal.message,
              result.refusal or sql_of(result)[-300:])


def dto_result_text(env):
    for form in RESULT_FORMS:
        for context in CONTEXTS:
            for target in env.targets:
                _converted(env, context % form, target)
    for form in ROW_FORMS:
        for context in ROW_CONTEXTS:
            for target in env.targets:
                _converted(env, context % form, target)
    for target in env.targets:
        _converted(env, VARIABLE, target)
    _converted(env, WRITE, "oracle", mode="write")
    for text, expected in DIGITS:
        for target in env.targets:
            _converted(env, text, target)
    for text, expected in (NULLIF_SEVEN,):
        for target in env.targets:
            result = env.translate(text, target)
            flat = sql_of(result) if result.ok else ""
            env.check("%s: %s converts the text with the digits of SQL Server (%s)" % (target, text, expected),
                      result.ok and expected in flat, result.refusal or flat[-400:])
    for text in LAZY:
        for target in env.targets:
            _converted(env, text, target)
    for target in env.targets:
        text = "SELECT 1 AS v WHERE NULLIF(%s, 'N/A') = %s" % (O0, O0)
        result = env.translate(text, target)
        env.check("%s: %s is R50 (NULLIF compares the text always: Msg 241)" % (target, text),
                  not result.ok and result.refusal.id == "R50", result.refusal or sql_of(result)[-300:])
        for text in OUTPUT:
            _converted(env, text, target)


LOCAL_LAZY = (
    "SELECT 1 AS v WHERE COALESCE(CAST('2024-01-01' AS datetime2(0)), '2024-02-31 00:00:00 +08:00') = "
    "CAST('2024-01-01' AS datetime2(0))",
    "SELECT 1 AS v WHERE CHOOSE(1, CAST('2024-01-01' AS date), '2024-02-31 00:00:00 +08:00') = CAST('2024-01-01' AS date)",
    "SELECT 1 AS v WHERE ISNULL(CAST('2024-01-01' AS datetime2(3)), '2024-01-32 00:00:00 +01:00') = "
    "CAST('2024-01-01' AS datetime2(3))",
    "SELECT DATEDIFF(day, CAST('2024-01-01' AS date), COALESCE(CAST('2024-01-03' AS date), '2024-01-55 10:00:00 +08:00'))"
    " AS v",
)
LOCAL_R50 = ("SELECT 1 AS v WHERE NULLIF(CAST('2024-01-01' AS datetime2(3)), '2024-01-32 00:00:00 +01:00') = "
             "CAST('2024-01-01' AS datetime2(3))")


def mixed_dto_result(env):
    for text, expected in MIXED:
        for target in env.targets:
            _converted(env, text, target)


def lazy_offset_local(env):
    for text in LOCAL_LAZY:
        for target in env.targets:
            result = env.translate(text, target)
            flat = sql_of(result) if result.ok else ""
            late = "TO_NUMBER(" + LAZY_ERROR if target == "oracle" else "PG_BACKEND_PID()"
            env.check("%s: %s makes the local part a run-time error where the target reads it" % (target, text),
                      result.ok and LAZY_ERROR in flat and late in flat, result.refusal or flat[-400:])
    for target in env.targets:
        result = env.translate(LOCAL_R50, target)
        env.check("%s: %s is R50 (NULLIF compares the text always: Msg 241)" % (target, LOCAL_R50),
                  not result.ok and result.refusal.id == "R50", result.refusal or sql_of(result)[-300:])


DATE_TIME_PARTS = (
    "SELECT DATEPART(hour, CAST('2024-01-01' AS date)) AS v",
    "SELECT TOP 1 DATEPART(minute, cal_date) AS v FROM calendar ORDER BY cal_date",
    "DECLARE @d date = '2024-01-01'; SELECT DATEPART(second, @d) AS v",
    "SELECT COUNT(*) AS n FROM calendar WHERE DATEPART(millisecond, cal_date) = 0",
    "SELECT DATEPART(microsecond, CASE WHEN 1 = 0 THEN CAST('2024-01-01' AS date) ELSE '2024-01-01 13:45:10' END) AS v",
    "SELECT DATENAME(nanosecond, CAST('2024-01-01' AS date)) AS v",
    "SELECT DATENAME(hour, e_date) AS v FROM w_edge WHERE id = 1",
)
DATE_PARTS_KEPT = (
    "SELECT DATEPART(hour, '2024-01-01') AS v",
    "SELECT DATEPART(day, CAST('2024-01-01' AS date)) AS v",
    "SELECT DATENAME(month, CAST('2024-01-01' AS date)) AS v",
    "SELECT DATEPART(hour, CAST('2024-01-01' AS datetime2(0))) AS v",
)


def date_time_part(env):
    for text in DATE_TIME_PARTS:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R25 (SQL Server Msg 9810)" % (target, text), not result.ok
                      and result.refusal.id == "R25" and "Msg 9810" in result.refusal.message,
                      result.refusal or sql_of(result)[-300:])
    for text in DATE_PARTS_KEPT:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s translates" % (target, text), result.ok, result.refusal)


CHECKS = [dto_result_text, lazy_offset_local, mixed_dto_result, date_time_part]
