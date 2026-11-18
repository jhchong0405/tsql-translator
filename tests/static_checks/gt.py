"""Static checks of group GT of (dates text): the datetimeoffset texts and the scope cut of
the datetimeoffset conversions (``tsql_dates``). No engine: the facts are the emitted SQL, the refusals and the
module's own grammars.

* ``offset_range``: ``OFFSET_FORM`` reads the local part of a text with an offset in the SQL Server
  range only (every sign, hour 0 to 99 and minute 0 to 99 against the rule: hour 0 to 13 with any minute 0 to 59,
  or 14:00); a literal with an offset outside it is R50 for CAST and a typed NULL for TRY_CAST into date, time and
  datetime2; an offset in it gives the local value; the run-time read of D17 carries the bounded form. A control:
  the unbounded form of the G0 head would read +15:00.
* ``two_offsets``: a text with two offsets is Msg 241: TRY_CAST and TRY_CONVERT to datetimeoffset and
  TRY_CAST to datetime2 give the typed NULL, CAST is R50; the one-offset text keeps its value and offset.
* ``dto_scope_cut``: a text column or expression to datetimeoffset is refused (R25) on both targets, also in the
  nested PostgreSQL form; the kept set (a text literal, NULL, a date, datetime2 or time value, a datetimeoffset
  value) translates; ``dto_scope`` has one caller, ``classify_cast``.
* ``dto_values`` (C2 and the datetimeoffset display): datetimeoffset to time reads the wall time (no CAST of the
  timestamptz to TIME on PostgreSQL, no TIME type on Oracle); to datetime has the range guard (raise for CAST, NULL
  for TRY_CAST); time to datetimeoffset is the time on 1900-01-01 (no FROM_TZ of the Oracle time text); to
  datetime2(n) rounds by arithmetic; CAST to datetimeoffset(n) of an output column is the SQL Server text; a CASE of
  datetimeoffset values has no wall on PostgreSQL (R42); a CONVERT style of a datetimeoffset text is read.
* ``dto_output``: an output column of a MIN, MAX or COALESCE of datetimeoffset values is R42 on both targets, also
read through a derived table or a CTE; an output
  column that reads a D22 value of a derived table translates; a D22 value in parentheses is the SQL Server text.
* ``ampm_column`` (the D17 AM/PM gap): the column grammar reads an AM/PM time as the literal grammar does (an
  emulation of the branch table with Python ``re`` against ``parse_moment`` over texts of every branch, the hour
  alone with AM/PM raising), and the D17 SQL of TRY_CAST to datetime, datetime2, date and time carries the AM/PM
  branch and the hour shift; the PARSE column parse (.NET mode) does not.
"""

import datetime as dt
import re

OFFSET_TEXT = "2024-02-29 13:45:10 %s"
LOCAL_TEXT = "2024-02-29 13:45:10"
TWO_OFFSETS = ("+08:00 +00:00", "+08:00 -05:00", "+08:00Z", "+15:00 +00:00")
OUT_OF_RANGE = ("+15:00", "+14:01", "+08:60", "-14:30", "-99:99")
IN_RANGE = ("+14:00", "-14:00", "+13:59", "+8:00", "+08:00", "-00:30")
TYPED_NULL = {"date": "CAST(NULL AS DATE)", "datetime2": "CAST(NULL AS TIMESTAMP)", "time": None}
LOCAL_LITERAL = {"date": "DATE '2024-02-29'", "datetime2": "TIMESTAMP '2024-02-29 13:45:10'", "time": "13:45:10'"}


def _sql(result):
    return " ".join(result.sql.split()) if result.ok else ""


def _refused(result, rid):
    return not result.ok and result.refusal is not None and result.refusal.id == rid


def _sql_server_offset(sign, hours, minutes):
    return hours <= 13 and minutes <= 59 or (hours, minutes) == (14, 0)


def offset_range(env):
    from tsql_translator import tsql_dates
    wrong = []
    for sign in "+-":
        for hours in range(100):
            for minutes in range(100):
                for width in (1, 2):
                    if width == 1 and hours > 9:
                        continue
                    offset = "%s%0*d:%02d" % (sign, width, hours, minutes)
                    got = tsql_dates.offset_stripped(OFFSET_TEXT % offset) is not None
                    if got != _sql_server_offset(sign, hours, minutes):
                        wrong.append(offset)
    env.check("OFFSET_FORM reads an offset of the SQL Server range only (+-h:mm or +-hh:mm up to 13:59, or 14:00; "
              "every hour and minute 0 to 99)", not wrong, wrong[:10])
    old = r"^( *[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{1,2}:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?) *[+-][0-9]{2}:[0-9]{2} *$"
    env.check("control: the unbounded OFFSET_FORM of the G0 head reads +15:00 (the check above sees it)",
              re.match(old, OFFSET_TEXT % "+15:00") is not None and re.match(tsql_dates.OFFSET_FORM,
                                                                            OFFSET_TEXT % "+15:00") is None)
    for target in env.targets:
        for kind in ("date", "time", "datetime2"):
            for offset in OUT_OF_RANGE:
                text = OFFSET_TEXT % offset
                cast = env.translate("SELECT CAST('%s' AS %s) AS v" % (text, kind), target)
                env.check("%s: CAST('%s' AS %s) is R50 (Msg 241)" % (target, text, kind), _refused(cast, "R50"),
                          cast.refusal or cast.sql)
                tried = env.translate("SELECT TRY_CAST('%s' AS %s) AS v" % (text, kind), target)
                want = TYPED_NULL[kind] or ("CAST(NULL AS VARCHAR2(16))" if target == "oracle" else "CAST(NULL AS TIME)")
                env.check("%s: TRY_CAST('%s' AS %s) is the typed NULL" % (target, text, kind),
                          tried.ok and want in _sql(tried) and "13:45:10" not in _sql(tried), tried.refusal or tried.sql)
            for offset in IN_RANGE:
                text = OFFSET_TEXT % offset
                result = env.translate("SELECT CAST('%s' AS %s) AS v" % (text, kind), target)
                env.check("%s: CAST('%s' AS %s) is the local value" % (target, text, kind),
                          result.ok and LOCAL_LITERAL[kind] in _sql(result), result.refusal or result.sql)
        result = env.translate("SELECT TRY_CAST(s_vc AS datetime2) AS v FROM w_matrix", target)
        env.check("%s: D17 reads a text column with the bounded OFFSET_FORM" % target,
                  result.ok and tsql_dates.OFFSET_FORM in result.sql and "[+-][0-9]{2}:[0-9]{2} *$" not in result.sql,
                  result.refusal or result.sql[:300])


def two_offsets(env):
    for target in env.targets:
        for offsets in TWO_OFFSETS:
            text = OFFSET_TEXT % offsets
            for form in ("TRY_CAST('%s' AS datetimeoffset(7))", "TRY_CONVERT(datetimeoffset, '%s')"):
                expr = form % text
                result = env.translate("SELECT 1 AS n WHERE %s IS NOT NULL" % expr, target)
                env.check("%s: %s is NULL (SQL Server: 0 rows)" % (target, expr),
                          result.ok and "CAST(NULL AS TIMESTAMP)" in _sql(result) and "13:45:10" not in _sql(result),
                          result.refusal or result.sql)
            cast = env.translate("SELECT CAST('%s' AS datetimeoffset) AS v" % text, target)
            env.check("%s: CAST('%s' AS datetimeoffset) is R50 (Msg 241)" % (target, text), _refused(cast, "R50"),
                      cast.refusal or cast.sql)
            tried = env.translate("SELECT TRY_CAST('%s' AS datetime2) AS v" % text, target)
            env.check("%s: TRY_CAST('%s' AS datetime2) is NULL, not R25" % (target, text),
                      tried.ok and "CAST(NULL AS TIMESTAMP)" in _sql(tried), tried.refusal or tried.sql)
        one = env.translate("SELECT CAST('%s' AS datetimeoffset) AS v" % (OFFSET_TEXT % "+08:00"), target)
        env.check("%s: the one-offset text keeps its value and offset" % target,
                  one.ok and LOCAL_TEXT in _sql(one) and "+08:00" in _sql(one), one.refusal or one.sql)


CUT = ["CAST(s_vc AS datetimeoffset)", "TRY_CAST(s_vc AS datetimeoffset)", "CONVERT(datetimeoffset, s_vc)",
       "TRY_CAST(t_nvc40 AS datetimeoffset(0))", "CAST(t_ch10 AS datetimeoffset(2))", "CAST(t_vc5 AS datetimeoffset)",
       "TRY_CAST(CAST(s_vc AS varchar(100)) AS datetimeoffset(3))", "CONVERT(datetimeoffset, s_vc, 127)",
       "CAST(TRY_CAST(s_vc AS datetimeoffset) AS date)", "CAST(CAST(s_vc AS datetimeoffset) AS datetime2)",
       "YEAR(CAST(s_vc AS datetimeoffset))"]
KEPT = ["CAST('2024-02-29 13:45:10 +08:00' AS datetimeoffset)", "CAST(NULL AS datetimeoffset)",
        "CAST(CAST(NULL AS varchar(10)) AS datetimeoffset)", "CAST(s_dt2 AS datetimeoffset)",
        "CAST(CAST(s_dt2 AS time) AS datetimeoffset)", "CAST(TODATETIMEOFFSET(s_dt2, '+05:00') AS date)",
        "CAST(TODATETIMEOFFSET(s_dt2, '+05:00') AS datetime)", "CAST(TODATETIMEOFFSET(s_dt2, '+05:00') AS time(3))",
        "CAST(TODATETIMEOFFSET(s_dt2, '+05:00') AS datetime2(0))",
        "CAST(TODATETIMEOFFSET(s_dt2, '+05:00') AS datetimeoffset(0))",
        "CAST(s_dt2 AT TIME ZONE 'Singapore Standard Time' AS time)"]


def dto_scope_cut(env):
    for target in env.targets:
        for expr in CUT:
            result = env.translate("SELECT %s AS v FROM w_matrix" % expr, target)
            env.check("%s: %s is refused" % (target, expr),
                      _refused(result, "R25") and "not a literal to datetimeoffset" in result.refusal.message,
                      result.refusal or result.sql[:200])
        for expr in KEPT:
            result = env.translate("SELECT %s AS v FROM w_matrix" % expr, target)
            env.check("%s: %s translates (the kept set of D22)" % (target, expr), result.ok, result.refusal)
    import ast
    callers = sorted({f.name for f in ast.walk(env.tree("tsql_dates.py")) if isinstance(f, ast.FunctionDef) and any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "dto_scope" for n in ast.walk(f))})
    env.check("dto_scope has one caller, classify_cast (the one place of the cut)", callers == ["classify_cast"],
              callers)


def dto_values(env):
    lit = "CAST('2024-02-29 13:45:10 +05:00' AS datetimeoffset)"
    for target in env.targets:
        result = env.translate("SELECT CAST(%s AS time) AS v" % lit, target)
        sql = _sql(result)
        wall = "AT TIME ZONE" not in sql if target == "postgres" else "AS TIME)" not in sql
        env.check("%s: datetimeoffset to time reads the wall time (C2.dto-time)" % target, result.ok and wall,
                  result.refusal or sql)
        result = env.translate("SELECT CAST(s_dt2 AT TIME ZONE 'UTC' AT TIME ZONE 'Singapore Standard Time' AS time) "
                               "AS v FROM w_matrix", target)
        sql = _sql(result)
        env.check("%s: AT TIME ZONE to time reads the wall of the zone" % target,
                  result.ok and "Asia/Singapore" in sql and ("AT TIME ZONE 'Asia/Singapore') AS TIME" in sql
                                                              if target == "postgres" else "AS TIME)" not in sql),
                  result.refusal or sql)
        for syntax, want in (("CAST", "out-of-range value"), ("TRY_CAST", "CAST(NULL AS TIMESTAMP)")):
            result = env.translate("SELECT %s(%s AS datetime) AS v" % (syntax, lit), target)
            sql = _sql(result)
            env.check("%s: %s of datetimeoffset to datetime has the range guard (C2.dto-datetime)" % (target, syntax),
                      result.ok and "TIMESTAMP '1752-12-31 23:59:59.99833" in sql and want in sql,
                      result.refusal or sql)
        result = env.translate("SELECT CAST(CAST(s_dt2 AS time) AS datetimeoffset) AS v FROM w_matrix", target)
        sql = _sql(result)
        want = "DATE '1900-01-01' +" if target == "postgres" else "TO_TIMESTAMP('1900-01-01 ' ||"
        env.check("%s: time to datetimeoffset is the time on 1900-01-01 (C2.time-dto, Oracle ORA-01843)" % target,
                  result.ok and want in sql, result.refusal or sql)
        result = env.translate("SELECT CAST(CAST('1999-12-31 23:59:59.125 +00:00' AS datetimeoffset) AS "
                               "datetime2(2)) AS v", target)
        sql = _sql(result)
        env.check("%s: datetimeoffset to datetime2(2) rounds by arithmetic (no CAST AS TIMESTAMP(2))" % target,
                  result.ok and "ROUND(EXTRACT(SECOND FROM" in sql and "AS TIMESTAMP(2))" not in sql,
                  result.refusal or sql)
        result = env.translate("SELECT CAST(TODATETIMEOFFSET(s_dt2, '+08:00') AS datetimeoffset(0)) AS v "
                               "FROM w_matrix", target)
        sql = _sql(result)
        shown = "TZH:TZM" in sql if target == "oracle" else "'HH24:MI'" in sql
        env.check("%s: an output column of CAST to datetimeoffset(0) is the SQL Server text, rounded" % target,
                  result.ok and sql.startswith("SELECT TO_CHAR(") and shown and "WITH TIME ZONE" not in sql
                  and "TIMESTAMPTZ" not in sql and "ROUND(EXTRACT(SECOND FROM" in sql, result.refusal or sql)
        result = env.translate("SELECT CONVERT(datetimeoffset, '01/02/2024 13:45 +08:00', 103) AS v", target)
        env.check("%s: CONVERT(datetimeoffset, text, 103) reads the style (2024-02-01)" % target,
                  result.ok and "2024-02-01 13:45:00" in _sql(result), result.refusal or result.sql)
    result = env.translate("SELECT CAST(CASE WHEN t_int = 1 THEN TODATETIMEOFFSET(s_dt2, '+05:00') ELSE "
                           "TODATETIMEOFFSET(s_dt2, '+08:00') END AS date) AS v FROM w_matrix", "postgres")
    env.check("postgres: a CASE of datetimeoffset values to date is R42 (no wall form)", _refused(result, "R42"),
              result.refusal or result.sql)


def dto_output(env):
    for expr in ("MAX(TODATETIMEOFFSET(s_dt2, '+05:00'))", "COALESCE(TODATETIMEOFFSET(s_dt2, '+05:00'), "
                 "SYSDATETIMEOFFSET())"):
        text = "SELECT %s AS m FROM w_matrix" % expr
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: an output column of %s is R42"
                      % (target, expr), _refused(result, "R42"), result.refusal or result.sql)
            result = env.translate("SELECT x.m FROM (%s) x" % text, target)
            env.check("%s: an output column that reads %s of a derived table is R42 (the binding, GT request)"
                      % (target, expr), _refused(result, "R42"), result.refusal or result.sql)
            result = env.translate("WITH c AS (%s) SELECT m FROM c" % text, target)
            env.check("%s: an output column that reads %s of a CTE is R42" % (target, expr),
                      _refused(result, "R42"), result.refusal or result.sql)
    for target in env.targets:
        result = env.translate("SELECT x.m FROM (SELECT TODATETIMEOFFSET(s_dt2, '+05:00') AS m FROM w_matrix) x",
                               target)
        env.check("%s: an output column that reads a D22 value of a derived table (shown as text there) translates"
                  % target, result.ok, result.refusal)
    result = env.translate("SELECT CONVERT(varchar(40), MAX(TODATETIMEOFFSET(s_dt2, '+05:00')), 127) AS m FROM "
                           "w_matrix", "oracle")
    env.check("oracle: CONVERT(varchar(40), MAX(datetimeoffset), 127), the form that the R42 text names, translates",
              result.ok, result.refusal)
    for target in env.targets:
        result = env.translate("SELECT (TODATETIMEOFFSET(s_dt2, '+05:00')) AS m FROM w_matrix", target)
        env.check("%s: a D22 value in parentheses is the SQL Server text" % target,
                  result.ok and _sql(result).startswith("SELECT TO_CHAR("), result.refusal or result.sql)


AMPM_TEXTS = ["Feb 29 2024 1:45PM", "Feb 29 2024  1:45PM", "Feb  9 2024 12:00AM", "Feb 29 2024 12:30PM",
              "Feb 29 2024 11:59:59.9999999PM", "2024-02-10 09:30:00:12 PM", "2024-02-29 01:45 PM",
              "02/29/2024 1:45 pm", "29 Feb 2024 10:30:15 AM", "2024 Feb 29 0:30PM", "20240229 1:05:09.123AM",
              "1:45PM", "12:00 AM", "0:30 AM", "12:30 PM", "13:45PM", "2024-02-29 13:45 AM", "2024-02-29pm",
              "2024-02-29T01:45:10PM", "Feb 30 2024 1:45PM", "2024-02-29 1:60PM", "2024-02-29 1:45:10 P M",
              "2024-02-29 13:45:10", "Feb 29 2024 13:45", "2024-02-29T13:45:10Z", "Feb 29 2024 1PM", "1 PM",
              "Feb 29 2024 13PM", "Feb 29 2024 0PM", "Feb 29 2024 12AM", "Feb 29 2024 00AM", "Feb 29 2024 23PM",
              "Feb 29 2024 24PM", "Feb 29 2024 0:45PM", "Feb 29 2024 0:45AM", "1:45:5PM", "13:5", "2024-02-29 13:5:7",
              "Feb 29 2024 009PM", "13:45Z", "2024-02-29 13:45:10 +08:00Z"]


def _column_parse(tsql_dates, text, mode):
    s = re.sub(tsql_dates.AMPM_HOUR_ONLY, r"\1:00\3", text.strip(" "))
    if s == "":
        return "1900"
    for rx, kind in tsql_dates._mode_branches(mode):
        if re.search(rx, s):
            moment = tsql_dates.parse_moment(s if kind == "iso_t" else s.rstrip("AaPpMm "), mode)
            if moment is None:
                return None
            hours = 12 if re.search(tsql_dates.AMPM_PM, s) else -12 if re.search(tsql_dates.AMPM_AM, s) else 0
            return moment._replace(when=moment.when + dt.timedelta(hours=hours))
    return "raise" if any(re.search(t, s) for t in tsql_dates.odd_clock_tests(mode)) else None


def ampm_column(env):
    from tsql_translator import tsql_dates
    wrong = []
    for kind in ("datetime", "datetime2", "date", "time"):
        mode = tsql_dates.strdt_mode(kind, None, "mdy")
        for text in AMPM_TEXTS:
            literal = tsql_dates.parse_moment(text, mode)
            column = _column_parse(tsql_dates, text, mode)
            if not (column == literal or column == "raise" and (literal is not None
                                                               or tsql_dates.odd_literal(text, mode, kind))):
                wrong.append((kind, text, literal, column))
    env.check("the D17 column grammar reads an AM/PM time as the literal grammar (the hour alone with AM/PM too; "
              "a form that SQL Server reads and the grammar does not raises)", not wrong, wrong[:4])
    mode = tsql_dates.strdt_mode("datetime", None, "mdy")
    clock = "(:%s(:%s%s?)?)?" % (tsql_dates._M1, tsql_dates._M1, tsql_dates._frac_re(mode["frac"]))
    marked = "|(%s%s *[Aa]|%s%s *[Pp])[Mm])" % (tsql_dates._H12, clock, tsql_dates._HPM, clock)
    env.check("control: without the AM/PM branch the column grammar has no branch for 'Feb 29 2024 1:45PM'",
              all(marked in rx for rx, kind in tsql_dates._mode_branches(mode) if kind not in ("iso_t", "year"))
              and not any(re.search(rx.replace(marked, ")"), "Feb 29 2024 1:45PM")
                          for rx, _ in tsql_dates._mode_branches(mode)))
    for target in env.targets:
        for kind in ("datetime", "datetime2", "date", "time(6)"):
            result = env.translate("SELECT TRY_CAST(s_vc AS %s) AS v FROM w_matrix" % kind, target)
            sql = result.sql if result.ok else ""
            mode = tsql_dates.strdt_mode(kind.partition("(")[0], None, "mdy")
            env.check("%s: TRY_CAST(s_vc AS %s) carries the AM/PM branch, the hour shift and the raise of the forms "
                      "that SQL Server reads and the grammar does not" % (target, kind),
                      " *[Pp])[Mm])" in sql and tsql_dates.AMPM_PM in sql
                      and all(t in sql for t in tsql_dates.odd_clock_tests(mode))
                      and (target == "oracle" or tsql_dates.AMPM_HOUR_ONLY in sql), result.refusal or sql[:300])
        result = env.translate("SELECT TRY_PARSE(s_vc AS datetime2) AS v FROM w_matrix", target)
        env.check("%s: the PARSE column parse (.NET mode) has no AM/PM shift" % target,
                  result.ok and tsql_dates.AMPM_PM not in result.sql, result.refusal or result.sql[:300])


CHECKS = [offset_range, two_offsets, dto_scope_cut, dto_values, dto_output, ampm_column]
