"""Static checks of the datetimeoffset forms that are refused: results, reads, texts and set operations whose offset a
target does not keep. No engine: the engine proof is the corpus cases (measured on SQL Server 2022, Oracle XE 18c and
PostgreSQL 16).

* ``dto_result_refused`` (both targets): a COALESCE, ISNULL, CASE, IIF, CHOOSE or NULLIF whose result type is
  datetimeoffset is R25 in every context when one of its results is a text, a value of another date or time type or a
  nested result function (``tsql_date_offsets.d22_result``). SQL Server converts each result to the datetimeoffset
  type and scale of the result (measured: DATEPART(millisecond, COALESCE(CASE WHEN 1 = 0 THEN CAST(NULL AS
  datetime2(1)) ELSE CAST(NULL AS datetimeoffset(0)) END, '2024-01-01 00:00:00.1 +00:00')) is 100, both targets gave
  0; DATEPART(hour, COALESCE(CAST(NULL AS datetime2(0)), CAST(NULL AS datetimeoffset(0)), '2024-01-01 01:00:00
  +08:00')) is 1, PostgreSQL gave 17). Results of NULL or of datetimeoffset values (a CAST, MIN, MAX, a subquery)
  stay, and so does a text in the second argument of NULLIF (compared, not a result). ISNULL converts its second
  argument to the type of the first (the conversion table casts it before the rule runs), so ISNULL of a
  datetimeoffset value and a nested datetimeoffset CASE stays (measured: PASS on Oracle).
* ``dto_read_refused`` (PostgreSQL): a D rule reads the local date and time of a datetimeoffset value only from its
  wall form; a DateSql that holds the value itself is R42 unless the rule reads the instant (DATEDIFF, DATEPART of the
  second or a fraction, AT TIME ZONE) (``tsql_date_offsets.final_dto_read_check``). So a value of COALESCE, ISNULL,
  CASE, IIF, CHOOSE, NULLIF, MIN, MAX, a window, a derived column or a VALUES column cannot reach DATEPART, DATENAME,
  YEAR, MONTH, DAY, EOMONTH, FORMAT or TODATETIMEOFFSET (measured: DATEPART(hour, COALESCE(CAST(NULL AS
  datetimeoffset(0)), CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0)))) is 1, PostgreSQL gave 17 in the UTC
  session). EOMONTH and TODATETIMEOFFSET of a CAST value read its wall (EOMONTH of '2024-01-01 01:00:00.1234567
  +08:00' is 2024-01-31; the timestamptz gave 2023-12-31). Oracle keeps the offset: the same forms translate there.
* ``dto_text_refused`` (both targets): a datetimeoffset that a derived table, a CTE or a scalar subquery shows as the
  SQL Server text is that text on PostgreSQL too (``_shown`` marks it), and the shown-text check runs on both targets
  and also checks a scalar subquery (``tsql_date_offsets.final_dto_text_check``): a read, a comparison, MAX and GROUP
  BY of it are R25; the output, IS NULL and COUNT stay (measured: DATEPART(hour, c.x) of a CTE datetimeoffset is 1 on
  SQL Server, PostgreSQL raised "function pg_catalog.extract(unknown, text) does not exist"; DATEPART(hour, (SELECT
  CAST(.. AS datetimeoffset(7)))) raised ORA-01843). A datetimeoffset of a VALUES table in an output column is R42 on
  PostgreSQL as on Oracle (PostgreSQL showed 2023-12-31 17:00:00.123456+00:00 for '2024-01-01 01:00:00.123456
  +08:00').
* ``dto_style127`` (both targets): CONVERT(.., datetimeoffset, 127) is the UTC time and Z, the fraction of the scale
  or none when it is zero (measured on SQL Server 2022: '2024-01-01 01:00:00.120 +08:00' of datetimeoffset(3) is
  2023-12-31T17:00:00.120Z, '2024-01-01 01:00:00 +00:00' of datetimeoffset(7) 2024-01-01T01:00:00Z; both targets gave
  the local time and the offset). Oracle reads SYS_EXTRACT_UTC, PostgreSQL the instant AT TIME ZONE 'UTC' (a read of
  the instant, so a COALESCE value translates); style 126 keeps the offset.
* ``dto_datetrunc_refused`` (both targets): DATETRUNC of a datetimeoffset value is R25 (``d12_datetrunc``; measured:
  SQL Server truncates the local time and keeps the offset, DATETRUNC(day, '2024-03-01 01:30:20.123 +08:00') is
  2024-03-01 00:00:00 +08:00; Oracle gave the day 8 hours later, PostgreSQL 16 hours earlier). The form of the refusal
  text (DATETRUNC of the datetime2 value, then TODATETIMEOFFSET) translates.
* ``dto_tzoffset_text`` (both targets): SQL Server reads the text of DATEPART(tzoffset, ..) as datetimeoffset
  (measured: '2024-01-01 01:00:00 +08:00' is 480, '.. -05:30' -330, no offset or Z 0, '+15:00' Msg 241); L01 read it
  as datetime2 and both targets gave 0. L01 now reads it with ``_dto_literal`` (``_literal_context``).
* ``text_datepart_refused`` (both targets): DATEPART, DATENAME, YEAR, MONTH, DAY, DATEDIFF, EOMONTH and DATETRUNC of a
  text value that is not a literal are R25 (``_text_read``; measured: DATEPART(hour, ISNULL(CAST(NULL AS varchar(40)),
  CAST(.. +08:00 AS datetimeoffset(7)))) is 1, PostgreSQL raised "function pg_catalog.extract(unknown, character
  varying) does not exist", Oracle ORA-01843; DATEPART(tzoffset, d.s) of a derived text is 480, both targets gave 0).
  A literal and the text of a varchar variable stay.
* ``dto_set_query_refused``: the shown text reaches a read through every SELECT branch of a value query (a set
  operation as the body of a scalar subquery or of IN and ANY, the bare query of SOME and ALL), so the read is refused
  as for a plain scalar subquery (``_query_items``; measured: CONVERT(varchar(40), (SELECT .. +08:00 UNION ALL SELECT
  NULL WHERE 1=0), 127) is 2023-12-31T17:00:00Z, both targets raised).
* ``dto_set_mix_refused``: a set column with the shown datetimeoffset text in one branch and a date, datetime2 or
  typed NULL value in another is R25 (``_shown_mix``; measured: SQL Server converts the other value to datetimeoffset,
  Oracle raised ORA-01790, PostgreSQL "UNION types text and timestamp .. cannot be matched").
"""

from .helpers import refused

DTO0 = "CAST(NULL AS datetimeoffset(0))"
DTO7 = "CAST('2024-01-01 01:00:00.1234567 +08:00' AS datetimeoffset(7))"
TEXT = "'2024-01-01 01:00:00.1234567 +08:00'"
OTHERS = (
    TEXT,
    "CAST('2024-01-01 01:00:00.1234567' AS datetime2(7))",
    "CAST('2024-01-01 01:00:00.123' AS datetime)",
    "CAST('2024-01-01' AS date)",
    "CAST('01:00:00.1234567' AS time(7))",
    "CASE WHEN 1 = 1 THEN %s END" % DTO7,
    "(COALESCE(CAST(NULL AS datetime2(1)), %s))" % DTO7,
    "IIF(1 = 1, %s, NULL)" % DTO7,
)
FUNCTIONS = (
    "COALESCE({a}, {b})",
    "COALESCE({b}, {a})",
    "ISNULL({a}, {b})",
    "CASE WHEN 1 = 0 THEN {a} ELSE {b} END",
    "CASE 1 WHEN 2 THEN {a} ELSE {b} END",
    "IIF(1 = 0, {a}, {b})",
    "CHOOSE(2, {a}, {b})",
    "NULLIF(COALESCE({a}, {b}), {a})",
)
CONTEXTS = (
    "SELECT {x} AS v",
    "SELECT DATEPART(millisecond, {x}) AS v",
    "SELECT 1 AS v WHERE {x} = %s" % DTO7,
    "SELECT CAST({x} AS datetime2(7)) AS v",
    "SELECT DATEDIFF(microsecond, %s, {x}) AS v" % DTO7,
    "SELECT COUNT(*) AS n FROM (VALUES (1), (2)) AS t(k) WHERE {x} > CAST('2023-01-01 00:00:00 +00:00' AS datetimeoffset(0))",
)
OWN = (TEXT, "CASE WHEN 1 = 1 THEN %s END" % DTO7, "IIF(1 = 1, %s, NULL)" % DTO7)
KEPT = (
    "SELECT 1 AS v WHERE COALESCE(%s, %s) = %s" % (DTO0, DTO7, DTO7),
    "SELECT 1 AS v WHERE CASE WHEN 1 = 0 THEN NULL ELSE %s END = %s" % (DTO7, DTO7),
    "SELECT 1 AS v WHERE IIF(1 = 1, %s, %s) = %s" % (DTO7, DTO0, DTO7),
    "SELECT 1 AS v WHERE CHOOSE(1, %s, CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0))) = %s"
    % (DTO7, DTO7),
    "SELECT 1 AS v WHERE ISNULL(%s, %s) = %s" % (DTO0, DTO7, DTO7),
    "SELECT 1 AS v WHERE NULLIF(%s, %s) = %s" % (DTO7, TEXT, DTO7),
    "SELECT 1 AS v WHERE COALESCE(NULL, %s) = %s" % (DTO7, DTO7),
    "SELECT 1 AS v WHERE COALESCE(CAST(NULL AS datetime2(1)), CAST('2024-01-01' AS datetime2(1))) = "
    "CAST('2024-01-01' AS datetime2(1))",
    "SELECT ISNULL(CAST(NULL AS varchar(40)), 'a') AS v",
)
KEPT_ORACLE = ("SELECT 1 AS v WHERE ISNULL(%s, CASE WHEN 1 = 1 THEN %s END) = %s" % (DTO0, DTO7, DTO7),)


def dto_result_refused(env):
    for other in OTHERS:
        for function in FUNCTIONS:
            if function.startswith("ISNULL") and other in OWN[1:]:
                continue
            x = function.format(a=DTO0, b=other)
            for context in CONTEXTS:
                text = context.format(x=x)
                for target in env.targets:
                    result = env.translate(text, target)
                    own = other in OWN and not context.startswith("SELECT {x} AS v")
                    env.check("%s: %s is refused%s" % (target, text, " (R25 of d22_result)" if own else ""),
                              not result.ok and (not own or result.refusal.id == "R25"
                                                 and "datetimeoffset result" in result.refusal.message),
                              result.refusal or " ".join((result.sql or "").split())[-300:])
    for text in KEPT + KEPT_ORACLE:
        for target in env.targets if text not in KEPT_ORACLE else ("oracle",):
            result = env.translate(text, target)
            env.check("%s: %s translates (datetimeoffset or NULL results only)" % (target, text), result.ok,
                      result.refusal)


ONE = "CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0))"
NO_WALL = (
    ("COALESCE(%s, %s)" % (DTO0, ONE), ""),
    ("ISNULL(%s, %s)" % (DTO0, ONE), ""),
    ("CASE WHEN 1 = 1 THEN %s END" % ONE, ""),
    ("IIF(1 = 1, %s, NULL)" % ONE, ""),
    ("CHOOSE(1, %s)" % ONE, ""),
    ("NULLIF(%s, %s)" % (ONE, DTO0), ""),
    ("MAX(w.x)", " FROM (VALUES (%s)) AS w(x)" % ONE),
    ("MAX(%s) OVER ()" % ONE, ""),
    ("w.x", " FROM (VALUES (%s)) AS w(x)" % ONE),
    ("d.x", " FROM (SELECT COALESCE(NULL, %s) AS x) AS d" % ONE),
)
LOCAL_READS = ("DATEPART(year, {y})", "DATEPART(quarter, {y})", "DATEPART(month, {y})", "DATEPART(dayofyear, {y})",
               "DATEPART(day, {y})", "DATEPART(week, {y})", "DATEPART(weekday, {y})", "DATEPART(hour, {y})",
               "DATEPART(minute, {y})", "DATEPART(iso_week, {y})", "DATENAME(month, {y})", "DATENAME(weekday, {y})",
               "DATENAME(day, {y})", "DATENAME(hour, {y})", "YEAR({y})", "MONTH({y})", "DAY({y})", "EOMONTH({y})",
               "FORMAT({y}, 'yyyy-MM-dd HH:mm')",
               "DATEDIFF(minute, %s, TODATETIMEOFFSET({y}, '+05:00'))" % ONE)
INSTANT_READS = ("DATEPART(second, {y})", "DATEPART(millisecond, {y})", "DATEPART(microsecond, {y})",
                 "DATEPART(nanosecond, {y})", "DATENAME(second, {y})", "DATEDIFF(day, {y}, %s)" % ONE,
                 "DATEDIFF(hour, {y}, %s)" % ONE, "DATEDIFF(month, {y}, %s)" % ONE,
                 "DATEDIFF(week, {y}, %s)" % ONE, "DATEPART(hour, {y} AT TIME ZONE 'Tokyo Standard Time')")


def dto_read_refused(env):
    for value, source in NO_WALL:
        for read in LOCAL_READS:
            if read.startswith("DATEDIFF") and value.startswith("MAX(w.x)"):
                continue
            text = "SELECT %s AS v%s" % (read.format(y=value), source)
            for target in env.targets:
                result = env.translate(text, target)
                if target == "postgres":
                    env.check("postgres: %s is R42 (final_dto_read_check)" % text,
                              not result.ok and result.refusal.id == "R42"
                              and "has no offset on PostgreSQL" in result.refusal.message,
                              result.refusal or " ".join((result.sql or "").split())[-300:])
                elif not read.startswith("FORMAT") and not read.startswith("EOMONTH") \
                        and not value.startswith("w.x") and not value.startswith("MAX(w.x)"):
                    env.check("oracle: %s translates (the offset is kept)" % text, result.ok, result.refusal)
        for read in INSTANT_READS:
            text = "SELECT %s AS v%s" % (read.format(y=value), source)
            if "OVER ()" in value and "AT TIME ZONE" in read:
                continue
            result = env.translate(text, "postgres")
            env.check("postgres: %s translates (a read of the instant)" % text, result.ok, result.refusal)
    for read in LOCAL_READS:
        text = "SELECT %s AS v" % read.format(y=ONE)
        result = env.translate(text, "postgres")
        env.check("postgres: %s translates (the wall form of a CAST)" % text, result.ok, result.refusal)
    for text, wall in (("SELECT EOMONTH(%s) AS v" % ONE, "DATE_TRUNC('month', TIMESTAMP '2024-01-01 01:00:00')"),
                       ("SELECT DATEDIFF(minute, %s, TODATETIMEOFFSET(%s, '+05:00')) AS v" % (ONE, ONE),
                        "(TIMESTAMP '2024-01-01 01:00:00') AT TIME ZONE INTERVAL '+05:00'")):
        result = env.translate(text, "postgres")
        sql = " ".join((result.sql or "").split())
        env.check("postgres: %s reads the local time of the value (%s)" % (text, wall), result.ok and wall in sql,
                  result.refusal or sql[-300:])


A6 = "CAST('2024-01-01 01:00:00.123456 +08:00' AS datetimeoffset(7))"
CTE = "WITH c AS (SELECT %s AS x) " % A6
TEXT_READS = (
    (CTE + "SELECT DATEPART(hour, c.x) AS v FROM c", "postgres"),
    (CTE + "SELECT 1 AS v FROM c WHERE c.x = %s" % A6, "postgres"),
    (CTE + "SELECT DATEDIFF(day, c.x, %s) AS v FROM c" % A6, "postgres"),
    (CTE + "SELECT DATEDIFF(day, MAX(c.x), %s) AS v FROM c" % A6, "postgres"),
    (CTE + "SELECT COUNT(*) AS n FROM c GROUP BY c.x", "postgres"),
    ("SELECT DATEPART(hour, d.x) AS v FROM (SELECT %s AS x) AS d" % A6, "postgres"),
    ("SELECT DATEPART(hour, (SELECT %s)) AS v" % A6, "oracle"),
    ("SELECT DATEPART(hour, (SELECT %s)) AS v" % A6, "postgres"),
    ("SELECT 1 AS v WHERE (SELECT %s) = %s" % (A6, A6), "oracle"),
    ("SELECT 1 AS v WHERE (SELECT %s) = %s" % (A6, A6), "postgres"),
    ("SELECT DATEDIFF(day, (SELECT %s), %s) AS v" % (A6, A6), "oracle"),
    ("SELECT DATEDIFF(day, (SELECT %s), %s) AS v" % (A6, A6), "postgres"),
    ("SELECT DATEPART(hour, COALESCE(%s, (SELECT MAX(x) FROM (SELECT %s AS x) AS t))) AS v" % (DTO0, A6), "postgres"),
)
TEXT_KEPT = (CTE + "SELECT c.x AS v FROM c", CTE + "SELECT COUNT(c.x) AS n FROM c WHERE c.x IS NOT NULL",
             "SELECT (SELECT %s) AS v" % A6,
             "SELECT 1 AS v WHERE EXISTS (SELECT %s)" % A6)


def dto_text_refused(env):
    for text, target in TEXT_READS:
        result = env.translate(text, target)
        env.check("%s: %s is R25 (final_dto_text_check, the shown text)" % (target, text),
                  not result.ok and result.refusal.id == "R25" and "on Oracle and PostgreSQL" in result.refusal.message,
                  result.refusal or " ".join((result.sql or "").split())[-300:])
    for text in TEXT_KEPT:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s translates (the output, IS NULL, COUNT)" % (target, text), result.ok, result.refusal)
    text = "SELECT w.x AS v FROM (VALUES (%s)) AS w(x)" % A6
    result = env.translate(text, "postgres")
    env.check("postgres: %s is R42 (a VALUES value that no SELECT showed)" % text,
              not result.ok and result.refusal.id == "R42", result.refusal or result.sql)


STYLE127 = (
    ("SELECT CONVERT(varchar(40), CAST('2024-01-01 01:00:00.120 +08:00' AS datetimeoffset(3)), 127) AS v",
     ("SYS_EXTRACT_UTC(", '.FF3"Z"'), ("AT TIME ZONE 'UTC'", '.MS"Z"')),
    ("SELECT CONVERT(varchar(40), CAST('2024-01-01 01:00:00 +00:00' AS datetimeoffset(0)), 127) AS v",
     ("SYS_EXTRACT_UTC(", 'HH24:MI:SS"Z"'), ("AT TIME ZONE 'UTC'", 'HH24:MI:SS"Z"')),
    ("SELECT CONVERT(varchar(40), COALESCE(%s, %s), 127) AS v" % (DTO0, ONE),
     ("SYS_EXTRACT_UTC(COALESCE(", '"Z"'), ("AT TIME ZONE 'UTC'", '"Z"')),
)


def dto_style127(env):
    for text, oracle, postgres in STYLE127:
        for target, parts in (("oracle", oracle), ("postgres", postgres)):
            result = env.translate(text, target)
            sql = " ".join((result.sql or "").split())
            env.check("%s: %s is the UTC time and Z (%s)" % (target, text, ", ".join(parts)),
                      result.ok and all(part in sql for part in parts) and "TZH" not in sql,
                      result.refusal or sql[-300:])
    text = "SELECT CONVERT(varchar(40), CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0)), 126) AS v"
    for target in env.targets:
        result = env.translate(text, target)
        sql = " ".join((result.sql or "").split())
        env.check("%s: %s keeps the offset (style 126)" % (target, text),
                  result.ok and '"Z"' not in sql and "UTC" not in sql, result.refusal or sql[-300:])


TRUNC_VALUES = ("CAST('2024-03-01 01:30:20.123 +08:00' AS datetimeoffset(3))", "COALESCE(%s, %s)" % (DTO0, ONE),
                "TODATETIMEOFFSET(CAST('2024-03-01 01:30:20' AS datetime2(0)), '+00:00')")


def dto_datetrunc_refused(env):
    for value in TRUNC_VALUES:
        for unit in ("year", "month", "day", "hour", "minute", "second"):
            text = "SELECT DATEDIFF(second, %s, DATETRUNC(%s, %s)) AS v" % (ONE, unit, value)
            for target in env.targets:
                result = env.translate(text, target)
                env.check("%s: %s is R25 (DATETRUNC of a datetimeoffset value)" % (target, text),
                          not result.ok and result.refusal.id == "R25" and "DATETRUNC of a datetimeoffset" in
                          result.refusal.message, result.refusal or " ".join((result.sql or "").split())[-300:])
    text = ("SELECT DATEDIFF(second, %s, TODATETIMEOFFSET(DATETRUNC(day, CAST(%s AS datetime2(3))), '+08:00')) AS v"
            % (ONE, TRUNC_VALUES[0]))
    for target in env.targets:
        result = env.translate(text, target)
        env.check("%s: %s translates (DATETRUNC of the datetime2 value)" % (target, text), result.ok, result.refusal)


TZ_TEXTS = (("'2024-01-01 01:00:00 +08:00'", ("'+08:00'", "INTERVAL '+08:00'")),
            ("'2024-01-01 01:00:00.1234567 -05:30'", ("'-05:30'", "INTERVAL '-05:30'")),
            ("'2024-01-01 01:00:00'", ("'+00:00'", "INTERVAL '+00:00'")))


def dto_tzoffset_text(env):
    for text, (oracle, postgres) in TZ_TEXTS:
        query = "SELECT DATEPART(tzoffset, %s) AS v" % text
        for target, part in (("oracle", oracle), ("postgres", postgres)):
            result = env.translate(query, target)
            sql = " ".join((result.sql or "").split())
            env.check("%s: %s reads the offset of the text (%s)" % (target, query, part),
                      result.ok and part in sql and "ELSE 0 END" not in sql, result.refusal or sql[-300:])
    query = "SELECT DATEPART(tzoffset, '2024-01-01 01:00:00 +15:00') AS v"
    for target in env.targets:
        result = env.translate(query, target)
        env.check("%s: %s is R50 (Msg 241)" % (target, query), not result.ok and result.refusal.id == "R50",
                  result.refusal or result.sql)


DERIVED_TEXT = " FROM (SELECT '2024-01-01 01:00:00 +08:00' AS s) AS d"
TEXT_READS_REFUSED = ("DATEPART(hour, d.s)", "DATEPART(tzoffset, d.s)", "DATEPART(weekday, d.s)", "YEAR(d.s)",
                      "MONTH(d.s)", "DAY(d.s)", "DATENAME(month, d.s)", "DATENAME(weekday, d.s)", "DATENAME(day, d.s)",
                      "DATEPART(hour, ISNULL(CAST(NULL AS varchar(40)), %s))" % DTO7,
                      "DATEPART(tzoffset, CONVERT(varchar(40), %s, 126))" % DTO7,
                      "DATEDIFF(hour, d.s, %s)" % ONE, "DATEDIFF(day, %s, d.s)" % ONE, "EOMONTH(d.s)",
                      "DATETRUNC(day, d.s)",
                      "DATEDIFF(microsecond, %s, ISNULL(CAST(NULL AS varchar(40)), %s))" % (ONE, DTO7))
TEXT_READS_KEPT = ("SELECT DATEPART(hour, '2024-01-01 01:00:00 +08:00') AS v",
                   "DECLARE @s varchar(40) = '2024-01-01 01:00:00 +08:00'; SELECT DATEPART(hour, @s) AS v",
                   "SELECT DATEPART(hour, CAST(d.s AS datetime2(0)))" + DERIVED_TEXT)


def text_datepart_refused(env):
    for read in TEXT_READS_REFUSED:
        text = "SELECT %s AS v%s" % (read, DERIVED_TEXT if "d.s" in read else "")
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R25 (a text that is not a literal)" % (target, text),
                      not result.ok and result.refusal.id == "R25" and "of a text value that is not a literal"
                      in result.refusal.message, result.refusal or " ".join((result.sql or "").split())[-300:])
    for text in TEXT_READS_KEPT:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s translates" % (target, text), result.ok, result.refusal)


SQ = "CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0))"
SQ_UTC = "CAST('2023-12-31 17:00:00 +00:00' AS datetimeoffset(0))"
SQ_NONE = "SELECT NULL WHERE 1=0"
SET_BODIES = (
    "SELECT %s UNION ALL %s" % (SQ, SQ_NONE),
    "%s UNION ALL SELECT %s" % (SQ_NONE, SQ),
    "SELECT %s UNION ALL (%s UNION ALL %s)" % (SQ, SQ_NONE, SQ_NONE),
    "(SELECT %s) UNION ALL (%s)" % (SQ, SQ_NONE),
    "SELECT (SELECT %s) UNION ALL %s" % (SQ, SQ_NONE),
    "SELECT t.x FROM (SELECT %s AS x) AS t UNION ALL %s" % (SQ, SQ_NONE),
)
SET_READS = (
    "SELECT CONVERT(varchar(40), ({q}), 127) AS v",
    "SELECT CONVERT(varchar(40), ({q})) AS v",
    "SELECT DATEDIFF(hour, ({q}), %s) AS v" % SQ_UTC,
    "SELECT DATEPART(second, ({q})) AS v",
    "SELECT CONVERT(varchar(40), ({q}) AT TIME ZONE 'UTC', 127) AS v",
    "SELECT 1 AS v WHERE ({q}) = %s" % SQ_UTC,
    "SELECT 1 AS v WHERE %s IN ({q})" % SQ_UTC,
    "SELECT 1 AS v WHERE %s = ANY ({q})" % SQ_UTC,
    "SELECT 1 AS v WHERE %s = SOME ({q})" % SQ_UTC,
    "SELECT 1 AS v WHERE %s >= ALL ({q})" % SQ_UTC,
)
SET_PLAIN = ("SELECT 1 AS v WHERE %s = SOME (SELECT %s)" % (SQ_UTC, SQ),
             "SELECT 1 AS v WHERE %s >= ALL (SELECT %s)" % (SQ_UTC, SQ))
SET_STAR = ("SELECT CONVERT(varchar(40), (SELECT * FROM (SELECT %s AS x) AS t), 127) AS v" % SQ,
            "SELECT CONVERT(varchar(40), (SELECT t.* FROM (SELECT %s AS x) AS t UNION ALL %s), 127) AS v"
            % (SQ, SQ_NONE))
SET_KEPT = ("SELECT 1 AS v WHERE EXISTS ({q})",)
SET_SCALAR = ("SELECT ({q}) AS v", "SELECT 1 AS v WHERE ({q}) IS NOT NULL")


def dto_set_query_refused(env):
    """The shown text of a datetimeoffset
    reaches a read through every SELECT branch of a value query (a scalar subquery, IN, ANY, and the bare query of SOME
    and ALL), so ``final_dto_text_check`` refuses it there as for a plain scalar subquery (``_query_items``). Measured
    on SQL Server 2022: CONVERT(varchar(40), (SELECT CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0)) UNION
    ALL SELECT NULL WHERE 1=0), 127) is 2023-12-31T17:00:00Z, DATEDIFF(hour, .., '2024-01-01 00:00:00 +00:00') 7,
    the = SOME and >= ALL forms 1; Oracle raised ORA-30175 or ORA-01843, PostgreSQL "function
    pg_catalog.timezone(unknown, text) does not exist" or "operator does not exist: timestamp with time zone = text";
    the form with the NULL branch first gave '2024-01-01 01:00:00+08:00' for '2024-01-01 01:00:00 +08:00' (SILENT).
    Some forms meet an earlier owner first (R42 of PostgreSQL, the R25 of an unknown type in an implicit edge); each
    is refused. A ``*`` that the lineage cannot follow is R25 too. EXISTS stays. The
    output and IS NOT NULL of a scalar subquery with a set-operation body are R25 of ``tsql_windows.value_queries``."""
    texts = [read.format(q=body) for body in SET_BODIES for read in SET_READS] + list(SET_PLAIN)
    for text in texts:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is refused (the shown text through a set operation or a quantified query)"
                      % (target, text), refused(result) or refused(result, rule="R42"),
                      result.refusal or " ".join((result.sql or "").split())[-300:])
    for text in SET_STAR:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R25 (a * that the lineage cannot follow)" % (target, text),
                      refused(result), result.refusal or " ".join((result.sql or "").split())[-300:])
    for text in [kept.format(q=SET_BODIES[0]) for kept in SET_KEPT]:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s translates (EXISTS)" % (target, text), result.ok, result.refusal)
    for text in [scalar.format(q=SET_BODIES[0]) for scalar in SET_SCALAR]:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R25 (a set operation as the body of a scalar subquery)" % (target, text),
                      not result.ok and result.refusal.id == "R25"
                      and "whose body is a set operation" in result.refusal.message, result.refusal)


MIX_OTHERS = ("CAST('2020-01-01' AS datetime2(0))", "CAST('2020-01-01' AS date)", "CAST(NULL AS datetime2(0))")
MIX_FORMS = (
    "SELECT %s AS v UNION ALL SELECT {o}" % SQ,
    "SELECT {o} AS v UNION ALL SELECT %s" % SQ,
    "SELECT t.x AS v FROM (SELECT %s AS x UNION ALL SELECT {o}) AS t" % SQ,
    "WITH c AS (SELECT %s AS x UNION ALL SELECT {o}) SELECT COUNT(*) AS v FROM c" % SQ,
    "SELECT (SELECT %s UNION ALL SELECT {o} WHERE 1=0) AS v" % SQ,
    "SELECT %s AS v UNION ALL SELECT %s UNION ALL (SELECT {o})" % (SQ, SQ_UTC),
)
MIX_KEPT = (
    "SELECT %s AS v UNION ALL SELECT CAST('2024-01-01 02:00:00.123 +05:30' AS datetimeoffset(3))" % SQ,
    "SELECT %s AS v UNION ALL SELECT '2024-01-01 05:00:00 +00:00'" % SQ,
    "SELECT %s AS v UNION ALL SELECT NULL" % SQ,
    "SELECT t.x AS v FROM (SELECT %s AS x UNION ALL SELECT %s) AS t" % (SQ, SQ_UTC),
)


def dto_set_mix_refused(env):
    """A set operation whose column holds the
    shown text of a datetimeoffset in one branch and a date, datetime2 or typed NULL value in another is R25
    (``tsql_date_offsets._shown_mix``). Measured on SQL Server 2022: SELECT CAST('2024-01-01 01:00:00 +08:00' AS
    datetimeoffset(0)) AS v UNION ALL SELECT CAST('2020-01-01' AS datetime2(0)) gives 2024-01-01 01:00:00 +08:00 and
    2020-01-01 00:00:00 +00:00; Oracle raised ORA-01790, PostgreSQL "UNION types text and timestamp without time zone
    cannot be matched", also as a derived table, a CTE and a scalar subquery. Branches of datetimeoffset values of
    other scales, a text literal and NULL stay."""
    for text in [form.format(o=other) for form in MIX_FORMS for other in MIX_OTHERS]:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R25 (a datetimeoffset text and another value in one set column)" % (target, text),
                      not result.ok and result.refusal.id == "R25" and (
                          "a set operation (UNION, EXCEPT, INTERSECT)" in result.refusal.message
                          or "whose body is a set operation" in result.refusal.message),
                      result.refusal or " ".join((result.sql or "").split())[-300:])
    for text in MIX_KEPT:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s translates (datetimeoffset values, a text literal, NULL)" % (target, text), result.ok,
                      result.refusal)


CHECKS = [dto_result_refused, dto_read_refused, dto_text_refused, dto_style127, dto_datetrunc_refused,
          dto_tzoffset_text, text_datepart_refused, dto_set_query_refused, dto_set_mix_refused]
