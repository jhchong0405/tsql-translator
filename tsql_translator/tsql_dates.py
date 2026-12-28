"""Date and time rules of the T-SQL translator: L01 and D01-D23.

Steps:

* P2 (``PREPASS_RULES``): two text rules keep what SQLGlot's T-SQL parser loses. ``DATEPART(w, ..)``: SQLGlot reads
  ``w`` as week, T-SQL means weekday (D07), so the token becomes ``weekday``. ``FORMAT(x, '<date pattern>' ..)``:
  SQLGlot rewrites a date pattern to a strftime text and loses the .NET pattern ('d' and 'MM/dd/yyyy' give the same
  text), so the call is renamed ``TSQLX_FORMAT`` and keeps its pattern (D18).
* P8 (``LITERAL_RULES``, first in the P8 walk): D19 PARSE/TRY_PARSE -> CONVERT/TRY_CONVERT of a date type, the value
  of a .NET number parse of a text literal (``net_number``) for a number type; D18 gives a renamed
  FORMAT of a number back to SQLGlot's node (S16 translates it); L01, the string literal in a date context; D16
  protects ``CONVERT(varchar, <date>, style)`` from the X rules of P9 with a ``DateStyle`` node; D23 does the same
  for a date or time value converted to text without a style (CAST, CONVERT, TRY_CAST, TRY_CONVERT, an argument of
  CONCAT / CONCAT_WS / STRING_AGG, the text of LEN / LEFT / RIGHT) with a ``DateText`` node. D04 refuses the + and -
  pairs of a date or time value that SQL Server rejects or that no rule translates.
* P9 (``EXPR_RULES``, after the X and S rules of the same walk): the D rules.

``parse_literal(text, tsql_type, rc)`` is the L01 parser for other modules: it returns the target literal of the value
converted to ``tsql_type`` (SQL Server
rounding), or None for a type that it does not type, and refuses R50 for a text that SQL Server cannot convert.

How the rules write SQL: a rule returns a ``DateSql`` node, a target SQL text with holes. A hole is a child node of
the ``DateSql`` (the user's own nodes stay in the tree, so the rename pass, P13, and the later rules still reach
them); the generator transform writes each child once and puts it in every hole that names it, in parentheses when
it is not atomic. Later rules never see inside the text, so for example T02 cannot rewrite a generated comparison.
Every rule sets the T-SQL type of its result (``set_type``), so that the later rules (X10 to_text, T02, D rules
higher in the tree) reason with SQL Server types. ``meta["tsql_ora"]`` tells the Oracle storage of a value ("DATE",
"TIMESTAMP", "TSTZ") where it is known: D04 keeps ``DATE + n`` unchanged, D16 and D18 cast a DATE before a fraction
format. A datetimeoffset value on PostgreSQL keeps two more texts over the same children in ``meta["tsql_forms"]``:
``wall`` (the local date and time) and ``delta`` (the offset as an interval), because a timestamptz shows the session
time zone and not the offset of the value (D22).

Design choices recorded in this module:

* Comparisons keep the literal value. A literal compared with a T-SQL ``date`` value is converted to a date (SQL Server
  converts the text to the type of the column), so ``cal_date >= '2024-02-28 12:00'`` keeps 2024-02-28.
* A PostgreSQL ``timestamp`` column keeps microseconds (an Odoo write_date) but the catalogue types it datetime:
  the value rules read it as the datetime2 of its stored digits (``stored_digits``: comparisons, CAST to datetime2,
  time and datetimeoffset, a text next to it, an INSERT or UPDATE SET text), and the type rules keep datetime
  (datetime + n, datetime - datetime, the DATEADD and ISDATE limits). A text next to it is read with the parse rules
  of datetime (``text_mode``: SET DATEFORMAT dmy, ydm and dym read yyyy-n-n as year, day, month; the datetime range),
  with up to 9 fraction digits. A datetime compared with a datetime2 value is its exact value
  (k/300 s); on PostgreSQL the microsecond below or above it, by operator.
* A text literal compared with, written into or next to a date value (also the text of a varchar variable, V01, and
  an INSERT .. SELECT value) is read now with the SQL Server parse rules (DATEFORMAT, range) of the declared type of
  the other value; a text that the declared type cannot read or hold is R50 (Msg 241 or 242).
* PARSE / TRY_PARSE to a number type: a text literal is parsed now with .NET number parsing and the value
  converted to the type (decimal and money round half away from zero); a text column is R25 (the targets cannot
  parse a text per row as .NET does); a NULL or non-text argument (Msg 8116) and a type that PARSE does not take
  (Msg 10761) are R25.
* An INSERT value and an UPDATE SET value are converted exactly to the column type (date: no time; datetime: 1/300 s
  grid; smalldatetime: minute; datetime2(n): n digits), because a write must store the value that SQL Server stores.
* Oracle: a datetime literal without a fraction is written ``DATE '..'`` or ``TO_DATE('..', ..)`` (the catalogue maps
  Oracle DATE to T-SQL datetime), so that a comparison with a DATE column keeps its index (a TIMESTAMP literal makes
  Oracle convert the column).
* A TIME value on Oracle is the text hh:mi:ss[.f] (D15): DATEPART of its hour to nanosecond and CONVERT with the
  time styles read that text; a date part of a time is R25 (SQL Server Msg 9810).
* DATEADD of a TIME, and DATEDIFF of a TIME beside another type or by the day and the larger parts, are refused on
  both targets (R41); DATEDIFF of two TIME values by the hour and the smaller parts reads them on 1900-01-01 (SQL
  Server 2022 measured: 23:30 to 00:10 is -1400 minutes). SWITCHOFFSET is refused on both targets (R42; no Oracle
  form was proved).
* PostgreSQL clock functions read the clock of the session time zone: warning W08 with the PostgreSQL text, or the
  session-UTC text when ``Options.session_utc`` says that the session runs in UTC.
* CAST (not TRY_CAST) of a text column to a date type raises on the target where SQL Server raises (the parse
  branches convert without the error default, and an ELSE branch raises for a text that matches no branch).
* A date or time value converted to text without a style (D23) gives the SQL Server text on both targets, measured
  on SQL Server 2022 (``date_text``): date yyyy-mm-dd, datetime and smalldatetime style 0, datetime2(n) and time(n)
  with n fraction digits (7 by default; PostgreSQL W09 for the 7th), datetimeoffset(n) with its offset. The text is
  cut to the length of the text type without an error (as SQL Server does, also in a write), char and nchar pad
  it, no length is 30. The type of a CASE / IIF / COALESCE of date values is the SQL Server result type
  (``text_kind``). R25: CAST to text or ntext (Msg 529), and a CASE of datetime with more than 3 digits (the exact
  fraction of the datetime value); R42: a PostgreSQL datetimeoffset value without its offset (a timestamptz).
  The implicit text conversions of the other string functions (X10 ``to_text`` of ``tsql_expr.py``) have their
  own date text; ``date_text`` is the one to call there.

Steps P2 to P15: see ``tsql.py``.
"""

from sqlglot import exp

from .tsql_base import CASTS, COMPARISONS, Rule
from .tsql_date_casts import _cast_rule, l01_cast, l01_literal
from .tsql_date_format import d16_style, d18_format, d20_isdate, d23_cast, d23_mark, d23_text
from .tsql_date_math import (d01_clock, d02_dateadd, d03_dateadd, d04_add, d04_pairs, d05_datediff, d06_datepart,
                             d07_datepart, d08_datepart, d09_datename, d10_eomonth, d11_fromparts, d12_datetrunc,
                             d14_compare, d15_text_time_compare, d15_timefromparts, d21_sub)
from .tsql_date_nodes import DateSql, DateStyle, _generate
from .tsql_date_offsets import DTO_OUTPUTS, d22_output, d22_result, d22_zone
from .tsql_date_parse import d07_prepass, d16_mark, d18_prepass, d18_restore, d19_parse
from .tsql_date_text import DateText


# -- registration ---------------------------------------------------------------------------------------------------------

PREPASS_RULES = [
    Rule("D07", d07_prepass, name="DATEPART weekday and week"),
    Rule("D18", d18_prepass, name="FORMAT dates"),
]

LITERAL_RULES = [
    Rule("D19", d19_parse, nodes=(exp.Anonymous,), name="PARSE / TRY_PARSE"),
    Rule("D18", d18_restore, nodes=(exp.Anonymous,), name="FORMAT dates"),
    Rule("L01", l01_cast, nodes=CASTS, name="date literals"),
    Rule("L01", l01_literal, nodes=(exp.Literal, exp.National), name="date literals"),
    Rule("D04", d04_pairs, nodes=(exp.Add, exp.Sub), name="datetime + n"),
    Rule("D16", d16_mark, nodes=(exp.Convert,), name="CONVERT date styles"),
    Rule("D23", d23_mark, nodes=CASTS + (exp.Concat, exp.ConcatWs, exp.GroupConcat), name="date and time to text"),
    Rule("D22", d22_result, nodes=(exp.Coalesce, exp.Case, exp.If, exp.Nullif, exp.Anonymous), name="time zones"),
]

EXPR_RULES = [
    Rule("D01", d01_clock, nodes=(exp.Anonymous, exp.CurrentTimestamp, exp.CurrentTimestampLTZ), name="clock"),
    Rule("D02", d02_dateadd, nodes=(exp.DateAdd,), name="DATEADD months"),
    Rule("D03", d03_dateadd, nodes=(exp.DateAdd,), name="DATEADD days and times"),
    Rule("D21", d21_sub, nodes=(exp.Sub,), name="datetime as a number"),
    Rule("D04", d04_add, nodes=(exp.Add, exp.Sub), name="datetime + n"),
    Rule("D05", d05_datediff, nodes=(exp.DateDiff,), name="DATEDIFF"),
    Rule("D06", d06_datepart, nodes=(exp.Extract, exp.Year, exp.Month, exp.Day), name="DATEPART"),
    Rule("D07", d07_datepart, nodes=(exp.Extract,), name="DATEPART weekday and week"),
    Rule("D08", d08_datepart, nodes=(exp.Extract,), name="DATEPART iso_week"),
    Rule("D09", d09_datename, nodes=(exp.Anonymous,), name="DATENAME"),
    Rule("D10", d10_eomonth, nodes=(exp.LastDay,), name="EOMONTH"),
    Rule("D11", d11_fromparts, nodes=(exp.DateFromParts, exp.TimestampFromParts, exp.Anonymous),
         name="DATEFROMPARTS"),
    Rule("D15", d15_timefromparts, nodes=(exp.Anonymous,), name="TIME values"),
    Rule("D15", d15_text_time_compare, nodes=COMPARISONS, targets=("oracle",), name="TIME values"),
    Rule("D12", d12_datetrunc, nodes=(exp.TimestampTrunc,), name="DATETRUNC"),
    Rule("D22", d22_zone, nodes=(exp.AtTimeZone, exp.Anonymous), name="time zones"),
    Rule("D22", _cast_rule("D22"), nodes=CASTS, name="time zones"),
    Rule("D22", d22_output, nodes=DTO_OUTPUTS + (exp.Column, exp.Star), name="time zones"),
    Rule("D17", _cast_rule("D17"), nodes=CASTS, name="text to date"),
    Rule("D21", _cast_rule("D21"), nodes=CASTS, name="datetime as a number"),
    Rule("D13", _cast_rule("D13"), nodes=CASTS, name="CAST AS DATE"),
    Rule("D14", _cast_rule("D14"), nodes=CASTS, name="CAST AS DATETIME"),
    Rule("D14", d14_compare, nodes=COMPARISONS + (exp.Between,), name="CAST AS DATETIME"),
    Rule("D15", _cast_rule("D15"), nodes=CASTS, name="TIME values"),
    Rule("D16", d16_style, nodes=(DateStyle,), name="CONVERT date styles"),
    Rule("D23", d23_text, nodes=(DateText,), name="date and time to text"),
    Rule("D23", d23_cast, nodes=CASTS, name="date and time to text"),
    Rule("D18", d18_format, nodes=(exp.Anonymous, exp.NumberToStr), name="FORMAT dates"),
    Rule("D20", d20_isdate, nodes=(exp.Anonymous,), name="ISDATE"),
]

GENERATOR_ORACLE = {DateSql: _generate}
GENERATOR_POSTGRES = {DateSql: _generate}
GENERATOR_METHODS = {}
