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
  CONCAT / CONCAT_WS, the text of LEN / LEFT / RIGHT) with a ``DateText`` node.
* P9 (``EXPR_RULES``, after the X and S rules of the same walk): the D rules.

``parse_literal(text, tsql_type, rc)`` is the L01 parser for other modules: it returns the target literal of the value
converted to ``tsql_type`` (SQL Server
rounding), or None for a type that it does not type, and refuses R50 for a text that SQL Server cannot convert.

Sources (research code of the dates probe, ported here as production code; the probe ids are in brackets):

* L01 literal parser (``results/dates_src/pyparse.py``, DATES-02: 767 of 767 values equal SQL Server over 14
  target/style modes). The parse modes (``strdt_mode``) and the branch table (``_branches``) are the measured tables
  of ``gen.py``. The literal grammar adds what the probe parser did not cover but SQL Server accepts in a literal:
  AM/PM times (``'2024-02-29 01:45 PM'``, DATES-02 datetime_literal_ampm_compare) and a fraction after a month name.
* D rules (``results/dates_src/gen.py``: ``o_dateadd``, ``o_datediff``, ``o_datepart``, ``o_datename``,
  ``o_eomonth``, ``o_datetrunc``, ``o_strdt``, ``o_dt_round`` and the ``p_`` twins), the style table of
  ``results/dates.md`` (D16), its FORMAT token map (D18) and the rule texts of ``results/dates_src/rules.py``.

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
  (Msg 10761) are R25. A bare real parses as float, as everywhere in the type rules.
* An INSERT value and an UPDATE SET value are converted exactly to the column type (date: no time; datetime: 1/300 s
  grid; smalldatetime: minute; datetime2(n): n digits), because a write must store the value that SQL Server stores .
* Oracle: a datetime literal without a fraction is written ``DATE '..'`` or ``TO_DATE('..', ..)`` (the catalogue maps
  Oracle DATE to T-SQL datetime), so that a comparison with a DATE column keeps its index (a TIMESTAMP literal makes
  Oracle convert the column).
* A TIME value on Oracle is the text hh:mi:ss[.f] (D15): DATEPART of its hour to nanosecond and CONVERT with the
  time styles read that text; a date part of a time is R25 (SQL Server Msg 9810).
* TIME arithmetic (DATEADD, DATEDIFF on TIME) is refused on both targets (R41; the corpus expects it on both, and
  no PostgreSQL form was proved). SWITCHOFFSET is refused on both targets (R42; no Oracle form was proved).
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
"""

import datetime as dt
import re
import struct
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from typing import NamedTuple

from sqlglot import exp
from sqlglot.parsers.tsql import DATE_FMT_RE, TRANSPILE_SAFE_NUMBER_FMT
from sqlglot.tokens import TokenType

from . import tsql_binding
from . import tsql_facts
from . import tsql_owner
from .tsql_base import (INT_TYPES, NUMERIC_TYPES, TEXT_TYPES, WARNING_VARIANTS, Rule, int_literal, literal_text,
                       set_type, settle_write, str_literal, text_length, tsql_name, type_params)
from .tsql_literals import typed_literal

T = exp.DataType.Type

# -- DateSql: target SQL text with holes -------------------------------------------------------------------------

HOLE = "\x00"


class DateSql(exp.Expression, exp.Func):
    """Target SQL text with holes, made by the D rules.

    ``this`` is the text; a hole is ``HOLE + index + HOLE`` and names the child ``expressions[index]``. One child can
    fill several holes (``x`` in ``x + NUMTODSINTERVAL(ADD_MONTHS(TRUNC(x), 1) ..)``) and is still one node of the
    tree. ``meta["tsql_forms"]`` may hold other texts over the same children (D22: the wall time and the offset of a
    datetimeoffset value on PostgreSQL).

    ``hole_uses`` gives the multiplicity of each child, the number of holes of
    ``this`` that it fills. ``_generate`` writes the SQL of a child once for each of its holes, so the target
    evaluates a child as often as its multiplicity (the volatile counts of ``tsql_expr.volatile_counts`` multiply by
    it: a random value in a child of two holes is computed twice)."""

    arg_types = {"this": True, "expressions": False}
    is_var_len_args = True

    def hole_uses(self):
        """[the number of holes of ``this`` that child i fills, for each child i of ``expressions``]. The other forms
        (``meta["tsql_forms"]``) are not counted: the generator writes ``this`` only, and a rule that takes a form
        makes it the ``this`` of a new DateSql."""
        children = self.args.get("expressions") or []
        uses = [0] * len(children)
        for part in (self.args.get("this") or "").split(HOLE)[1::2]:
            if part.isdigit() and int(part) < len(uses):
                uses[int(part)] += 1
        return uses


tsql_owner.watch_when_instrumented(DateSql, tsql_owner.KIND_DATE)


class DateStyle(exp.Expression, exp.Func):
    """``CONVERT(<text type>, value, style)`` of a date value, kept from P8 to P9 (D16) so that the X rules of P9 do
    not read it as a plain conversion to text. ``to`` is the text type, ``style`` the style literal."""

    arg_types = {"this": True, "to": True, "style": True}


ATOMIC = (exp.Column, exp.Literal, exp.Var, exp.Null, exp.Boolean, exp.Paren, exp.Func, exp.Subquery, exp.Parameter,
          exp.Placeholder, exp.Star, exp.Dot, exp.Identifier)


def _atomic(node):
    if isinstance(node, exp.Neg):
        return isinstance(node.this, exp.Literal)
    return isinstance(node, ATOMIC)


def _flatten(pieces, out):
    for piece in pieces:
        if isinstance(piece, (list, tuple)):
            _flatten(piece, out)
        elif piece is not None:
            out.append(piece)
    return out


def _encode(pieces, children):
    text = []
    for piece in _flatten(pieces, []):
        if isinstance(piece, str):
            text.append(piece.replace(HOLE, ""))
            continue
        for index, child in enumerate(children):
            if child is piece:
                break
        else:
            children.append(piece)
            index = len(children) - 1
        text.append("%s%d%s" % (HOLE, index, HOLE))
    return "".join(text)


def _node(pieces, dtype=None, atomic=False, ora=None, forms=None):
    """A DateSql of ``pieces`` (SQL text and hole nodes; nested lists are flattened) with the T-SQL type ``dtype``.
    ``atomic`` False puts the text in parentheses (a text that is an operator expression must be atomic where a
    parent writes it next to an operator)."""
    children = []
    text = _encode(pieces if atomic else ["(", pieces, ")"], children)
    encoded = {name: _encode(value, children) for name, value in (forms or {}).items()}
    node = DateSql(this=text, expressions=children)
    if dtype is not None:
        set_type(node, dtype)
    if ora:
        node.meta["tsql_ora"] = ora
    if encoded:
        node.meta["tsql_forms"] = encoded
    return node


def _pieces(node, form=None):
    """The piece list of a DateSql (or of one of its other forms), with its current children."""
    text = node.this if form is None else node.meta["tsql_forms"][form]
    children = node.expressions
    return [part if i % 2 == 0 else children[int(part)] for i, part in enumerate(text.split(HOLE))]


def _form(node, name):
    """The pieces of form ``name`` of a DateSql, or None."""
    if isinstance(node, DateSql) and name in (node.meta_get("tsql_forms") or {}):
        return _pieces(node, name)
    return None


def _generate(gen, node):
    children = node.expressions
    done = {}
    out = []
    for i, part in enumerate((node.this or "").split(HOLE)):
        if i % 2 == 0:
            out.append(part)
            continue
        index = int(part)
        if index not in done:
            child = children[index]
            sql = gen.sql(child)
            done[index] = sql if _atomic(child) else "(%s)" % sql
        out.append(done[index])
    return "".join(out)


def _q(text):
    """A SQL string literal of ``text``."""
    return "'%s'" % text.replace("'", "''")


NL = "'NLS_DATE_LANGUAGE=AMERICAN'"

# -- date parts ---------------------------------------------------------------------------------------------------

# T-SQL datepart names and abbreviations, and the names that SQLGlot's T-SQL parser writes for them.
PART_NAMES = {}
for _canon, _names in (
        ("year", ("year", "yy", "yyyy")),
        ("quarter", ("quarter", "qq", "q")),
        ("month", ("month", "mm", "m")),
        ("dayofyear", ("dayofyear", "dy", "y")),
        ("day", ("day", "dd", "d")),
        ("week", ("week", "wk", "ww")),
        ("weekday", ("weekday", "dw", "w", "dayofweek")),
        ("hour", ("hour", "hh")),
        ("minute", ("minute", "mi", "n")),
        ("second", ("second", "ss", "s")),
        ("millisecond", ("millisecond", "ms")),
        ("microsecond", ("microsecond", "mcs")),
        ("nanosecond", ("nanosecond", "ns")),
        ("tzoffset", ("tzoffset", "tz", "timezone_minute")),
        ("iso_week", ("iso_week", "isowk", "isoww", "weekiso"))):
    for _name in _names:
        PART_NAMES[_name] = _canon

# The finest date part that DATEADD and DATETRUNC take for a value of each type (SQL Server 2022 measured: a finer
# part raises Msg 9810, "The datepart .. is not supported by date function .. for data type .."): None for any part.
FRACTION_ORDER = ("millisecond", "microsecond", "nanosecond")
DATEADD_FINEST = {"datetime": "millisecond", "smalldatetime": "millisecond"}
DATETRUNC_FINEST = {"date": "day", "datetime": "millisecond", "smalldatetime": "second"}
TIME_OF_DAY_PARTS = ("hour", "minute", "second") + FRACTION_ORDER


def _finer_than(part, finest, kind, digits):
    """True when the date part ``part`` is finer than what SQL Server takes for the type (Msg 9810)."""
    if kind == "datetime2" and part in FRACTION_ORDER:
        return {"millisecond": 3, "microsecond": 6, "nanosecond": 9}[part] > digits
    if finest is None:
        return False
    if finest == "day":
        return part in TIME_OF_DAY_PARTS
    order = ("second",) + FRACTION_ORDER
    return part in order and finest in order and order.index(part) > order.index(finest)


def _refuse_9810(rc, node, part, function, kind):
    rc.refuse("R25", node=node, detail="%s(%s) of a %s value (SQL Server Msg 9810: the datepart %s is not supported "
                                       "by date function %s for data type %s)" % (function.upper(), part, kind, part,
                                                                                 function, kind))


MONTH_PARTS = {"year": 12, "quarter": 3, "month": 1}
DAY_PARTS = {"dayofyear": 1, "day": 1, "weekday": 1, "week": 7}
SECOND_PARTS = {"hour": "HOUR", "minute": "MINUTE", "second": "SECOND"}
FRACTION_PARTS = {"millisecond": 1000, "microsecond": 1000000, "nanosecond": 1000000000}


def part_of(node):
    """The canonical T-SQL datepart of a unit node (Var, Column, Identifier, Literal) or text, or None."""
    if node is None:
        return None
    name = node if isinstance(node, str) else node.name
    return PART_NAMES.get((name or "").strip("[]").lower())


# -- L01: the SQL Server string -> date/time parser ----------------------------------------------------------------

def strdt_mode(target="datetime", style=None, dateformat="mdy"):
    """Parse mode of a T-SQL string -> date/time conversion, measured on SQL Server 2022 (CU26) (probe gen.py).

    order: day/month order of n/n/yy[yy] forms (None = rejected); ymd: reading of yyyy-n-n forms ('ymd', 'ydm',
    None = rejected); t: ISO yyyy-mm-ddThh:mi:ss accepted; z: trailing Z accepted; frac: maximum fraction digits;
    yy4: n/n/yyyy needs a 4-digit year; strict: yyyy-mm-dd only (no other separators, no time); basic: yyyymmdd;
    alpha: month names. The fraction limits are ``FRACTION_DIGITS``."""
    new_type = target in ("date", "datetime2", "datetimeoffset", "time")
    mdy = {1, 101, 10, 110}
    dmy = {3, 103, 4, 104, 5, 105}
    ymd = {111, 11, 120, 20, 121, 21, 126, 127, 102, 2, 23}
    m = dict(order=None, ymd=None, t=True, z=True, frac=FRACTION_DIGITS["new" if new_type else "old"],
             yy4=style is not None and style >= 100, strict=False, basic=True, alpha=True)
    if new_type:
        if style is None:
            m.update(order=dateformat if dateformat in ("mdy", "dmy") else None, ymd="ymd")
        elif style in mdy:
            m.update(order="mdy")
        elif style in dmy:
            m.update(order="dmy")
        elif style in ymd:
            m.update(ymd="ymd")
        return m
    if style is None:
        # yyyy-n-n of datetime/smalldatetime: year, day, month when the day comes before the month in the DATEFORMAT
        # (dmy, ydm, dym; SQL Server 2022 measured for all six DATEFORMATs)
        m.update(order=dateformat if dateformat in ("mdy", "dmy") else None,
                 ymd="ydm" if dateformat in ("dmy", "ydm", "dym") else "ymd")
    elif style in (126, 127):
        m.update(ymd="ymd", z=style == 127, strict=True, basic=style == 126, alpha=style == 126)
    elif style in mdy or style in ymd:
        m.update(order="mdy", ymd="ymd", t=False, z=False)
    elif style in dmy:
        m.update(order="dmy", ymd="ydm", t=False, z=False)
    else:
        m.update(t=False, z=False)
    return m


# CONVERT styles of a text -> date/time conversion (spec D17: every style goes through ``strdt_mode``). The modes of
# 1-5, 10, 11, 20, 21, 23, 101-105, 110-112, 120, 121, 126 and 127 were measured (the "String -> date/time parse
# modes" table); the other text styles (0, 6-9, 12-14, 100, 106-109, 113, 114) take the generic mode of ``strdt_mode`` (as
# 112: month names, yyyymmdd, year, time), proved for 106 (dates/convert_string_style). Styles 22 and 25 were not run
# (U22) and are refused (R25); 130 and 131 (Hijri) are R39.
PARSE_STYLES = frozenset(set(range(0, 15)) | {20, 21, 23} | set(range(100, 115)) | {120, 121, 126, 127})

# The fraction of seconds in a date/time text (SQL Server 2022 measured, every text form x every type): after '.' at
# most 9 digits for date, datetime2, time and datetimeoffset (10 or more: Msg 241) and 3 for datetime and
# smalldatetime (4 or more: Msg 241), rounded half up once from all the digits to the precision of the type (no
# rounding to 7 digits first); after ':' (hh:mi:ss:mmm) 1 to 3 digits of milliseconds for every type (':5' is .005),
# but not in the ISO yyyy-mm-ddThh:mi:ss form.
FRACTION_DIGITS = {"new": 9, "old": 3}
MILLI_DIGITS = 3


# Clock fields of the column grammar: hour 0-23, minute and second 0-59 (PostgreSQL reads 24:00 as the next day and
# 23:59:60 as the next minute; SQL Server and .NET reject both).
_HH = "([01]?[0-9]|2[0-3])"
_HH2 = "([01][0-9]|2[0-3])"
_H12 = "(0?[0-9]|1[0-2])"
_HPM = "(0?[1-9]|1[0-9]|2[0-3])"
_MS = "[0-5][0-9]"
_M1 = "[0-5]?[0-9]"


def _frac_re(frac):
    """POSIX regex of a fraction after the seconds: '.' and up to ``frac`` digits, or ':' and 1 to 3 digits."""
    return "([.][0-9]{1,%d}|:[0-9]{1,%d})" % (frac, MILLI_DIGITS)


def _clock_re(frac):
    """POSIX regex of a time of day as the literal grammar reads it (``_LIT_TIME``): h:mi[:ss[fraction]] on the
    24-hour clock, or h[:mi[:ss[fraction]]] with AM or PM. SQL Server 2022 measured: a minute and a second of one
    or two digits ('13:5', '1:45:5PM'); the hour alone with the mark ('Feb 29 2024 1PM' is 13:00, '12AM' 00:00); with
    AM the hour 0 to 12, with PM the hour 1 to 23 ('13PM' and '13:45PM' are 13:00 and 13:45; '0PM', '0:45PM' and
    '13AM' are Msg 241)."""
    clock = "(:%s(:%s%s?)?)?" % (_M1, _M1, _frac_re(frac))
    return "(%s:%s(:%s%s?)?|(%s%s *[Aa]|%s%s *[Pp])[Mm])" % (_HH, _M1, _M1, _frac_re(frac), _H12, clock, _HPM, clock)


def _time_re(frac):
    return "( +%s)?" % _clock_re(frac)


def _t_re(z, frac):
    return "^[0-9]{4}-[0-9]{2}-[0-9]{2}T%s:%s:%s([.][0-9]{1,%d})?%s$" % (_HH2, _MS, _MS, frac, "Z?" if z else "")


def _branches(order, ymd, t, z, frac, yy4, strict, basic=True, alpha=True):
    """The branch table of a parse mode: (POSIX regex, kind) pairs, in the order SQL Server tries them (probe
    gen.py; o_strdt and p_strdt write one CASE branch per item)."""
    tr = _time_re(frac)
    br = []
    if t:
        br.append((_t_re(z, frac), "iso_t"))
    if basic:
        br.append(("^[0-9]{8}%s$" % tr, "basic"))
    if ymd:
        br.append(("^[0-9]{4}-[0-9]{2}-[0-9]{2}$" if strict else "^[0-9]{4}[-/.][0-9]{1,2}[-/.][0-9]{1,2}%s$" % tr,
                   ymd))
    if order:
        br.append(("^[0-9]{1,2}[-/.][0-9]{1,2}[-/.][0-9]{4}%s$" % tr, order + "4"))
        if not yy4:
            br.append(("^[0-9]{1,2}[-/.][0-9]{1,2}[-/.][0-4][0-9]%s$" % tr, order + "20"))
            br.append(("^[0-9]{1,2}[-/.][0-9]{1,2}[-/.][5-9][0-9]%s$" % tr, order + "19"))
    if alpha:
        br.append(("^[A-Za-z]{3,9}[.]? +[0-9]{1,2},? +[0-9]{4}%s$" % tr, "mon"))
        br.append(("^[0-9]{1,2}[ -][A-Za-z]{3,9}[ ,-]+[0-9]{4}%s$" % tr, "dmon"))
        br.append(("^[0-9]{4} +[A-Za-z]{3,9} +[0-9]{1,2}%s$" % tr, "ymon"))
    br.append(("^[0-9]{4}$", "year"))
    br.append(("^%s$" % _clock_re(frac), "time"))
    return br


# SET DATEFORMAT values whose numeric n/n/y parse modes were measured (probe gen.py strdt_mode). Under ymd, ydm, myd
# and dym SQL Server reads the n/n/y forms in other ways (SQL Server 2022: '03/02/24' is 2003-02-24 under ymd and
# 2002-03-24 under myd; date '03/02/2024' fails under ydm): those texts are refused, not guessed.
MEASURED_DATEFORMATS = ("mdy", "dmy")
_DF_NUMERIC = re.compile(r"[0-9]{1,2}[-/.][0-9]{1,2}[-/.][0-9]{2,4}(?![0-9])")


def unmeasured_dateformat(dateformat, style, kind, rc, node, text=None):
    """True (after R25) when the reading of a text depends on a SET DATEFORMAT whose n/n/y forms were not measured:
    a numeric n/n/y text, or a text column (``text`` None)."""
    if style is not None or dateformat in MEASURED_DATEFORMATS:
        return False
    if text is not None:
        if not _DF_NUMERIC.match(text.strip(" ")):
            return False
        detail = "the date text '%s' under SET DATEFORMAT %s cannot be read here yet; write it as 'yyyymmdd'" \
            % (text[:40], dateformat)
    else:
        detail = "a text value converted to a date type under SET DATEFORMAT %s (only mdy and dmy are supported)" \
            % dateformat
    rc.refuse("R25", node=node, detail=detail)
    return True


def _mode_branches(mode):
    if mode.get("net"):
        return _net_branches(mode["order"], mode["kind"])
    return _branches(mode["order"], mode["ymd"], mode["t"], mode["z"], mode["frac"], mode["yy4"], mode["strict"],
                     mode["basic"], mode["alpha"])


# PARSE / TRY_PARSE of a text column (D19): the subset of .NET DateTime.Parse that the column parse reproduces. The
# tests run on UPPER(text). "null" branches are texts that .NET rejects (SQL Server 2022 measured: blank, no digit,
# digits only, an hh:mi:ss:mmm fraction); a text that matches no branch raises on the target, also for TRY_PARSE,
# because .NET reads many more forms (fail closed: an error, never a silent NULL).
_NET_MONTHS = "(%s)" % "|".join(m.upper() for m in ("january", "february", "march", "april", "may", "june", "july",
                                                    "august", "september", "october", "november", "december",
                                                    "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "oct",
                                                    "nov", "dec"))
_NET_CLOCK = "( +%s:%s(:%s([.][0-9]{1,9})?)?)?" % (_HH, _MS, _MS)


def _net_branches(order, kind):
    br = [("^[^0-9]*$", "null"), ("^[0-9]+$", "null"), (":[0-9]{1,2}:[0-9]{1,2}:[0-9]{1,3}$", "null"),
          ("^[0-9]{4}-[0-9]{2}-[0-9]{2}T%s:%s:%s([.][0-9]{1,9})?$" % (_HH2, _MS, _MS), "iso_t"),
          ("^[0-9]{4}[-/.][0-9]{1,2}[-/.][0-9]{1,2}%s$" % _NET_CLOCK, "ymd"),
          ("^[0-9]{1,2}[-/.][0-9]{1,2}[-/.][0-9]{4}%s$" % _NET_CLOCK, order + "4"),
          ("^%s +[0-9]{1,2},? +[0-9]{4}%s$" % (_NET_MONTHS, _NET_CLOCK), "mon"),
          ("^[0-9]{1,2}[ -]%s[ -][0-9]{4}%s$" % (_NET_MONTHS, _NET_CLOCK), "dmon"),
          ("^[0-9]{4} +%s +[0-9]{1,2}%s$" % (_NET_MONTHS, _NET_CLOCK), "ymon")]
    if kind == "time":
        br.append(("^%s:%s(:%s([.][0-9]{1,9})?)?$" % (_HH, _MS, _MS), "time"))
    return br


class Moment(NamedTuple):
    """A parsed date/time value: ``when`` in whole seconds, ``ticks`` the fraction in 100 ns units (SQL Server
    datetime2(7) precision), ``has_time`` (the text had a time part) and ``nanos`` the nanoseconds after the ticks
    (the 8th and 9th fraction digits of a text: 0 to 99), kept until the value is rounded to its type."""
    when: dt.datetime
    ticks: int = 0
    has_time: bool = False
    nanos: int = 0


TICKS = 10_000_000
MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december")
# A literal time: h:mi[:ss[.f | :mmm]] with an optional AM/PM, or h AM/PM (fraction limits: FRACTION_DIGITS); a
# minute and a second of one or two digits (``_clock_re``).
_LIT_TIME = (r"[0-9]{1,2}:[0-9]{1,2}(?::[0-9]{1,2}(?:[.][0-9]{1,%(frac)d}|:[0-9]{1,3})?)?(?: *[AaPp][Mm])?"
             r"|[0-9]{1,2} *[AaPp][Mm]")
_TIME_PARTS = re.compile(r"([0-9]{1,2})(?::([0-9]{1,2})(?::([0-9]{1,2})(?:([.:])([0-9]+))?)?)? *([AaPp][Mm])?")


def _month(word):
    word = word.lower()
    for number, name in enumerate(MONTHS, 1):
        if len(word) >= 3 and name.startswith(word):
            return number
    raise ValueError("month name %r" % word)


def _fraction_ticks(digits):
    """(ticks, nanos) of the fraction digits after '.' (at most 9: 100 ns ticks and the nanoseconds after them)."""
    if not digits:
        return 0, 0
    whole = int((digits + "000000000")[:9])
    return whole // 100, whole % 100


def _parse_time(text):
    """(hour, minute, second, ticks, nanos) of a literal time part; raises ValueError."""
    found = _TIME_PARTS.fullmatch((text or "").strip())
    if not found:
        raise ValueError("time %r" % text)
    hour, minute, second, sep, frac, ampm = found.groups()
    hour = int(hour)
    minute = int(minute or 0)
    second = int(second or 0)
    nanos = 0
    if sep == ":":
        if len(frac) > MILLI_DIGITS:
            raise ValueError("milliseconds %r" % frac)
        ticks = int(frac) * 10000
    else:
        ticks, nanos = _fraction_ticks(frac)
    if ampm:
        if (hour > 12) if ampm.upper() == "AM" else (hour == 0 or hour > 23):
            raise ValueError("hour %d with %s" % (hour, ampm))
        if ampm.upper() == "AM":
            hour = 0 if hour == 12 else hour
        elif hour < 12:
            hour += 12
    return hour, minute, second, ticks, nanos


def _literal_branches(mode):
    """The branch table of ``_branches`` for the Python parser: the same kinds in the same order, with capture
    groups and the literal time grammar."""
    frac = mode["frac"]
    time = r"(?: +(?P<time>%s))?" % (_LIT_TIME % {"frac": frac})
    out = []
    if mode["t"]:
        out.append(("iso_t", r"^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.([0-9]{1,%d}))?%s$"
                    % (frac, "Z?" if mode["z"] else "")))
    if mode["basic"]:
        out.append(("basic", r"^([0-9]{4})([0-9]{2})([0-9]{2})%s$" % time))
    if mode["ymd"]:
        rx = r"^([0-9]{4})-([0-9]{2})-([0-9]{2})$" if mode["strict"] else \
            r"^([0-9]{4})[-/.]([0-9]{1,2})[-/.]([0-9]{1,2})%s$" % time
        out.append((mode["ymd"], rx))
    if mode["order"]:
        out.append((mode["order"] + "4", r"^([0-9]{1,2})[-/.]([0-9]{1,2})[-/.]([0-9]{4})%s$" % time))
        if not mode["yy4"]:
            out.append((mode["order"] + "20", r"^([0-9]{1,2})[-/.]([0-9]{1,2})[-/.]([0-4][0-9])%s$" % time))
            out.append((mode["order"] + "19", r"^([0-9]{1,2})[-/.]([0-9]{1,2})[-/.]([5-9][0-9])%s$" % time))
    if mode["alpha"]:
        out.append(("mon", r"^([A-Za-z]{3,9})\.? +([0-9]{1,2}),? +([0-9]{4})%s$" % time))
        out.append(("dmon", r"^([0-9]{1,2})[ -]([A-Za-z]{3,9})[ ,-]+([0-9]{4})%s$" % time))
        out.append(("ymon", r"^([0-9]{4}) +([A-Za-z]{3,9}) +([0-9]{1,2})%s$" % time))
    out.append(("year", r"^([0-9]{4})$"))
    out.append(("time", r"^(?P<time>%s)$" % (_LIT_TIME % {"frac": frac})))
    return [(kind, re.compile(rx)) for kind, rx in out]


def _moment_of(kind, found):
    groups = found.groups()
    time_text = found.groupdict().get("time")
    if kind == "iso_t":
        y, mo, d, h, mi, se = (int(g) for g in groups[:6])
        ticks, nanos = _fraction_ticks(groups[6])
        return Moment(dt.datetime(y, mo, d, h, mi, se), ticks, True, nanos)
    if kind == "year":
        return Moment(dt.datetime(int(groups[0]), 1, 1))
    if kind == "time":
        h, mi, se, ticks, nanos = _parse_time(time_text)
        return Moment(dt.datetime(1900, 1, 1, h, mi, se), ticks, True, nanos)
    if kind in ("basic", "ymd"):
        y, mo, d = int(groups[0]), int(groups[1]), int(groups[2])
    elif kind == "ydm":
        y, d, mo = int(groups[0]), int(groups[1]), int(groups[2])
    elif kind[:3] in ("mdy", "dmy"):
        a, b, year = int(groups[0]), int(groups[1]), groups[2]
        y = int(year) if len(year) == 4 else (2000 + int(year) if int(year) <= 49 else 1900 + int(year))
        mo, d = (a, b) if kind.startswith("mdy") else (b, a)
    elif kind == "mon":
        mo, d, y = _month(groups[0]), int(groups[1]), int(groups[2])
    elif kind == "dmon":
        d, mo, y = int(groups[0]), _month(groups[1]), int(groups[2])
    elif kind == "ymon":
        y, mo, d = int(groups[0]), _month(groups[1]), int(groups[2])
    else:
        raise ValueError(kind)
    if time_text:
        h, mi, se, ticks, nanos = _parse_time(time_text)
        return Moment(dt.datetime(y, mo, d, h, mi, se), ticks, True, nanos)
    return Moment(dt.datetime(y, mo, d))


def parse_moment(text, mode):
    """L01: the Moment of a T-SQL date/time text under ``mode`` (``strdt_mode``), or None where SQL Server raises
    Msg 241 (or TRY_ returns NULL). The first branch whose regex matches decides, as in SQL Server."""
    if text is None:
        return None
    s = text.strip(" ")
    if s == "":
        return Moment(dt.datetime(1900, 1, 1))
    for kind, rx in _literal_branches(mode):
        found = rx.match(s)
        if not found:
            continue
        try:
            return _moment_of(kind, found)
        except (ValueError, OverflowError):
            return None
    return None


# -- rounding to a T-SQL type and the target literal texts --------------------------------------------------------

def _plus_seconds(moment, seconds):
    try:
        return moment._replace(when=moment.when + dt.timedelta(seconds=seconds))
    except OverflowError:
        return None


def round_digits(moment, digits):
    """``moment`` rounded half up once, from all its digits (ticks and nanos), to ``digits`` fraction digits
    (datetime2(n), datetimeoffset(n))."""
    unit = 10 ** (9 - digits)
    total = (moment.ticks * 100 + moment.nanos + unit // 2) // unit * unit
    if total >= TICKS * 100:
        moved = _plus_seconds(moment, 1)
        return moved._replace(ticks=(total - TICKS * 100) // 100, nanos=0) if moved is not None else None
    return moment._replace(ticks=total // 100, nanos=0)


def datetime_grid(moment):
    """SQL Server datetime: 1/300 s, shown with 3 digits (.000, .003, .007)."""
    n300 = ((moment.ticks * 100 + moment.nanos) * 300 + TICKS * 50) // (TICKS * 100)
    millis = (n300 * 1000 + 150) // 300
    if millis >= 1000:
        moved = _plus_seconds(moment, 1)
        return moved._replace(ticks=(millis - 1000) * 10000, nanos=0) if moved is not None else None
    return moment._replace(ticks=millis * 10000, nanos=0)


def time_round(moment, digits):
    """SQL Server time(n): rounded half up from all the digits; a value that would round past midnight stays at
    the largest time(n) value (23:59:59.5 is 23:59:59 in time(0); SQL Server 2022 measured)."""
    clock = moment.when
    start = moment._replace(when=dt.datetime(1900, 1, 1, clock.hour, clock.minute, clock.second))
    rounded = round_digits(start, digits)
    if rounded is None or rounded.when.day != 1:
        return Moment(dt.datetime(1900, 1, 1, 23, 59, 59), TICKS - 10 ** (7 - digits), True)
    return rounded._replace(has_time=True)


def _largest(digits):
    """The largest datetime2(n) value."""
    return Moment(dt.datetime(9999, 12, 31, 23, 59, 59), TICKS - 10 ** (7 - digits), True)


def fit(moment, kind, digits):
    """``moment`` converted to the T-SQL type ``kind`` (rounding and range of SQL Server), or None (out of range)."""
    if moment is None:
        return None
    when = moment.when
    if kind == "date":
        return Moment(dt.datetime(when.year, when.month, when.day))
    if kind == "datetime":
        if when.year < 1753:
            return None
        return datetime_grid(moment)
    if kind == "smalldatetime":
        grid = datetime_grid(moment)
        if grid is None:
            return None
        whole = grid.when.replace(second=0)
        try:
            if grid.when.second >= 30:
                whole += dt.timedelta(minutes=1)
        except OverflowError:
            return None
        if not dt.datetime(1900, 1, 1) <= whole <= dt.datetime(2079, 6, 6, 23, 59):
            return None
        return Moment(whole, 0, True)
    if kind in ("datetime2", "datetimeoffset"):
        # a value that would round past 9999-12-31 23:59:59 stays at the largest value (SQL Server 2022 measured)
        return round_digits(moment, digits) or _largest(digits)
    if kind == "time":
        return time_round(moment, digits)
    return None


def _date_text(moment):
    w = moment.when
    return "%04d-%02d-%02d" % (w.year, w.month, w.day)


def _fraction_text(ticks, digits=7):
    if not ticks:
        return ""
    return ("." + ("%07d" % ticks)[:digits]).rstrip("0").rstrip(".")


def _clock_text(moment, digits=7):
    w = moment.when
    return "%02d:%02d:%02d%s" % (w.hour, w.minute, w.second, _fraction_text(moment.ticks, digits))


def _timestamp_text(moment, digits=7):
    return "%s %s" % (_date_text(moment), _clock_text(moment, digits))


def _pg_cut(moment, rc, bound=None):
    """PostgreSQL keeps microseconds: the 7th digit is cut (spec L01), with W09 when it was not zero. ``bound``: the
    literal is compared with a microsecond value by <, <=, >, >= or BETWEEN, where the microsecond below ("floor")
    or above ("ceil") gives the SQL Server result exactly (v < .1234567 is v < .123457; no W09)."""
    if moment.ticks % 10:
        if bound == "floor":
            return moment._replace(ticks=moment.ticks // 10 * 10)
        if bound == "ceil":
            up = moment.ticks // 10 * 10 + 10
            moved = moment._replace(ticks=up) if up < TICKS else _plus_seconds(moment._replace(ticks=0), 1)
            if moved is not None:
                return moved
        rc.warn("W09", rule="L01")
    return moment._replace(ticks=moment.ticks // 10 * 10)


def moment_of_days(days):
    """SQL Server number -> datetime: 1900-01-01 plus ``days`` (a Decimal; the fraction is a part of a day); None
    outside the datetime range (also for a number too large for the Decimal context)."""
    if abs(days) > 10 ** 7:
        return None
    whole = int(days // 1)
    rest = days - whole
    try:
        base = dt.datetime(1900, 1, 1) + dt.timedelta(days=whole)
    except OverflowError:
        return None
    ticks = int((rest * 86400 * TICKS).to_integral_value())
    seconds, ticks = divmod(ticks, TICKS)
    moved = _plus_seconds(Moment(base, 0, True), seconds)
    return moved._replace(ticks=ticks) if moved is not None else None


LARGEST = _largest(7)


# -- value kinds: T-SQL type and Oracle storage of a date/time node ------------------------------------------------

CLOCKS = {"GETDATE": ("datetime", 3), "SYSDATETIME": ("datetime2", 7), "GETUTCDATE": ("datetime", 3),
          "SYSUTCDATETIME": ("datetime2", 7)}
DATE_KINDS = ("date", "datetime", "smalldatetime", "datetime2", "datetimeoffset")
WRAPPERS = (exp.TsOrDsToDate, exp.TimeStrToTime)


def _unwrap(node):
    """The value inside the conversions that SQLGlot's T-SQL parser adds (YEAR, EOMONTH, DATEDIFF arguments)."""
    while isinstance(node, WRAPPERS):
        node = node.this
    return node


def kind_of(node, rc):
    """(kind, digits) of a date/time value: kind "date", "datetime", "smalldatetime", "datetime2", "time" or
    "datetimeoffset"; (None, None) when the node is not known as a date/time value."""
    node = _unwrap(node)
    name = tsql_name(node)
    if name in CLOCKS:
        return CLOCKS[name]
    if isinstance(node, exp.CurrentTimestamp):
        return "datetime", 3
    if isinstance(node, exp.CurrentTimestampLTZ):
        return "datetimeoffset", 7
    if isinstance(node, (exp.Cast, exp.TryCast, exp.Convert)):
        # the conversion is the type of its target (a Convert has no type yet at P8)
        target = node.this if isinstance(node, exp.Convert) else node.args.get("to")
        if isinstance(target, exp.DataType):
            found = _target_kind(target)
            if found[0] is not None:
                return found
    dtype = rc.type_of(node)
    if dtype is None:
        return None, None
    params = [p for p in type_params(dtype) if isinstance(p, int)]
    kind = dtype.this
    if kind == T.DATE:
        return "date", 0
    if kind == T.DATETIME:
        return "datetime", 3
    if kind == T.SMALLDATETIME:
        return "smalldatetime", 0
    if kind in (T.DATETIME2, T.TIMESTAMP, T.TIMESTAMPNTZ):
        return "datetime2", params[0] if params else 7
    if kind == T.TIME:
        return "time", params[0] if params else 7
    if kind in (T.TIMESTAMPTZ, T.TIMESTAMPLTZ):
        return "datetimeoffset", params[0] if params else 7
    return None, None


def type_text(kind, digits):
    """The T-SQL type text of a kind ("datetime2(6)")."""
    if kind in ("datetime2", "time", "datetimeoffset"):
        return "%s(%d)" % (kind, digits)
    return kind


# A target column type that keeps more fraction digits than the 3 of the datetime grid display: PostgreSQL
# ``timestamp`` / ``timestamp(n)`` (without time zone; no n: 6 digits), Oracle ``TIMESTAMP(n)``.
STORED_TIMESTAMP = re.compile(r"(?i)^\s*timestamp\s*(?:\(\s*(\d)\s*\))?(?:\s+without\s+time\s+zone)?\s*$")
# Nodes that pass the value of one of their arguments through (the arguments that can be the value).
PASS_THROUGH = {exp.Paren: ("this",), exp.Alias: ("this",), exp.Coalesce: ("this", "expressions"),
                exp.Max: ("this",), exp.Min: ("this",), exp.AnyValue: ("this",), exp.Nullif: ("this",),
                exp.If: ("true", "false"), exp.Case: ("ifs", "default"), exp.Window: ("this",),
                exp.FirstValue: ("this",), exp.LastValue: ("this",), exp.Lag: ("this",), exp.Lead: ("this",),
                exp.Subquery: ("this",)}


def _column_storage(info):
    """Fraction digits of a catalogue column of T-SQL type datetime whose target type keeps more than 3, else None."""
    if info is None or not info.tsql or info.tsql.split("(")[0].strip().lower() != "datetime":
        return None
    found = STORED_TIMESTAMP.match(info.target_type or "")
    if not found:
        return None
    digits = int(found.group(1)) if found.group(1) else 6
    return digits if digits > 3 else None


def _derived_sources(column, rc):
    """The items that a column of a derived table, a VALUES table or a CTE reads, in every branch and row, from the
    one resolver of names, else None."""
    from . import tsql_expr
    binding = tsql_binding.binding_of(column, rc)
    return tsql_expr._source_output_items(binding.origin) if binding is not None else None


def stored_digits(node, rc, depth=0):
    """Fraction digits that the target stores for a value of T-SQL kind datetime when they are more than the 3 digits
    of the datetime display, else None. A PostgreSQL ``timestamp`` column keeps microseconds (an Odoo write_date), but the
    catalogue types it datetime: its stored value is its exact value, never a 1/300 s grid value shown with
    3 digits. So is a value that keeps it: a derived-table or CTE column, MAX, MIN, CASE, COALESCE, a
    scalar subquery, a DATEADD of whole units, datetime + n (``meta["tsql_stored"]`` of a rule result, and the same
    T-SQL nodes before the D rules, so that the edge pass and D14 classify one pair alike). None: a
    datetime value on the grid (a literal, a variable, a clock, a CAST to datetime, a column stored with at most 3
    digits)."""
    if depth > 12 or not isinstance(node, exp.Expr):
        return None
    node = _unwrap(node)
    known = node.meta_get("tsql_stored")
    if known:
        return known
    if isinstance(node, DateSql):
        return None
    if isinstance(node, exp.Column):
        info = rc.column(node)
        if info is not None:
            return _column_storage(info)
        found = None
        for source in _derived_sources(node, rc) or ():
            digits = stored_digits(source, rc, depth + 1)
            if digits and (found is None or digits > found):
                found = digits
        return found
    if isinstance(node, exp.Select):
        return stored_digits(node.expressions[0], rc, depth + 1) if len(node.expressions) == 1 else None
    if isinstance(node, exp.DateAdd) and not node.meta_get("tsql_made"):
        if part_of(node.args.get("unit")) in FRACTION_PARTS:
            return None
        return stored_digits(node.this, rc, depth + 1)
    if isinstance(node, (exp.Add, exp.Sub)) and not node.meta_get("tsql_made"):
        found = None
        for side in (node.this, node.expression):
            digits = stored_digits(side, rc, depth + 1) if side is not None else None
            if digits and (found is None or digits > found):
                found = digits
        return found
    found = None
    for key in PASS_THROUGH.get(type(node), ()):
        value = node.args.get(key)
        for item in (value if isinstance(value, list) else [value]):
            if isinstance(item, exp.If) and isinstance(node, exp.Case):
                item = item.args.get("true")
            digits = stored_digits(item, rc, depth + 1) if item is not None else None
            if digits and (found is None or digits > found):
                found = digits
    return found


def _precise(node, rc):
    """(kind, digits) of a date/time value, with a PostgreSQL timestamp value of T-SQL kind datetime read as the datetime2
    of its stored digits (``stored_digits``)."""
    return precise_parse(node, rc)[:2]


def precise_parse(node, rc):
    """(kind, digits, parse_kind) of a date/time value: ``_precise`` and the declared T-SQL kind whose SQL Server parse
    rules read a text next to it (a PostgreSQL timestamp value: datetime2 of its stored digits, parse kind datetime)."""
    kind, digits = kind_of(node, rc)
    if kind == "datetime":
        stored = stored_digits(node, rc)
        if stored:
            return "datetime2", stored, "datetime"
    return kind, digits, kind


def ora_storage(node, rc, kind=None, only_known=False):
    """Oracle storage of a date/time value: "DATE", "TIMESTAMP" or "TSTZ" (from the rule that made it, the catalogue
    column, the typed literal, else from the T-SQL kind). ``only_known``: None instead of the guess from the T-SQL kind
    (a datetime value of a derived column, a CASE or a variable copy can be a DATE or a TIMESTAMP on Oracle)."""
    node = _unwrap(node)
    known = node.meta_get("tsql_ora") if isinstance(node, exp.Expr) else None
    if known:
        return known
    info = rc.column(node) if isinstance(node, exp.Column) else None
    if info is not None:
        target = (info.target_type or "").upper()
        if target.startswith("TIMESTAMP"):
            return "TSTZ" if "TIME ZONE" in target else "TIMESTAMP"
        if target.startswith("DATE"):
            return "DATE"
    literal = node.meta_get("tsql_typed_literal") if isinstance(node, exp.Expr) else None
    if literal in ("DATE", "TIMESTAMP"):
        return literal
    if only_known:
        return None
    kind = kind or kind_of(node, rc)[0]
    if kind in ("datetime2", "time"):
        return "TIMESTAMP"
    if kind == "datetimeoffset":
        return "TSTZ"
    return "DATE"


def _value(node, rc):
    """The node to put in a hole for a date value: a NULL literal becomes a typed NULL (Oracle EXTRACT and TRUNC
    need a date type)."""
    node = _unwrap(node)
    if isinstance(node, exp.Null):
        return _node(["CAST(NULL AS ", "DATE" if rc.oracle else "TIMESTAMP", ")"], "datetime", atomic=True,
                     ora="DATE")
    return node


def _int_value(node):
    """The value of an integer literal (also ``-n``), else None."""
    sign = 1
    if isinstance(node, exp.Neg):
        node, sign = node.this, -1
    if int_literal(node):
        return sign * int(node.name)
    return None


def _number(node):
    """Decimal of a number literal (also ``-n``), else None."""
    sign = 1
    if isinstance(node, exp.Neg):
        node, sign = node.this, -1
    if isinstance(node, exp.Literal) and not node.is_string:
        try:
            return sign * Decimal(node.name)
        except InvalidOperation:
            return None
    return None


def _count(node, rc):
    """A DATEADD / EOMONTH count: T-SQL truncates a fraction (``TRUNC(n)`` unless an integer)."""
    if _int_value(node) is not None or isinstance(node, exp.Null) or rc.type_of(node) is not None \
            and rc.type_of(node).this in (T.INT, T.BIGINT, T.SMALLINT, T.TINYINT, T.UTINYINT):
        return node
    return ["TRUNC(", node, ")"]


def _times(k, n):
    return n if k == 1 else [str(k), " * ", n]


def _ts(x):
    """Oracle ``CAST(x AS TIMESTAMP(9))``: EXTRACT(HOUR ..) and fractions of a DATE need a TIMESTAMP."""
    return ["CAST(", x, " AS TIMESTAMP(9))"]


def o_round(x, digits):
    """Oracle: the TIMESTAMP value ``x`` rounded half up to ``digits`` fraction digits by arithmetic (a TIMESTAMP(9)).
    Oracle 18c gives every CAST(<one expression> AS TIMESTAMP(n)) of a statement the precision of one of them
    (XE 18c measured: CAST(c AS TIMESTAMP(0)) next to CAST(c AS TIMESTAMP(3)) gives .123 for both, and next to
    CAST(c AS TIMESTAMP(9)) the EXTRACT(SECOND ..) of the second loses its fraction), so a rule never shortens the
    fraction of a value with CAST: a CAST only keeps every digit (``o_timestamp``)."""
    t = _ts(x)
    return ["(CAST(TRUNC(", t, ", 'MI') AS TIMESTAMP(9)) + NUMTODSINTERVAL(ROUND(EXTRACT(SECOND FROM ", t,
            "), %d), 'SECOND'))" % digits]


def p_round(x, digits):
    """PostgreSQL: the timestamp ``x`` rounded half up to ``digits`` fraction digits by arithmetic. CAST(x AS
    TIMESTAMP(n)) rounds a tie of a value before 2000-01-01 down (PostgreSQL 16 measured: 1900-01-01 10:00:00.5 is
    10:00:00 in TIMESTAMP(0), 2024-01-01 10:00:00.5 is 10:00:01)."""
    return ["(DATE_TRUNC('minute', ", x, ") + ROUND(EXTRACT(SECOND FROM ", x, "), %d) * INTERVAL '1 second')" % digits]


def o_timestamp(x, digits, kind, sdigits, rc):
    """Oracle TIMESTAMP(``digits``) of a date/time value of T-SQL kind ``kind`` (``sdigits`` fraction digits): a
    CAST when no digit can be lost (Oracle DATE storage, or ``sdigits`` <= ``digits``), else ``ts_round``."""
    if ora_storage(x, rc, kind) == "DATE" or (kind is not None and sdigits is not None and sdigits <= digits):
        return ["CAST(", x, " AS TIMESTAMP(%d))" % digits]
    return ts_round(x, digits, rc)


def ts_round(x, digits, rc):
    """datetime2(n) of a TIMESTAMP value: rounded half up to n digits (Oracle ``o_round``, PostgreSQL CAST, at most
    6 digits); a value that would round past 9999-12-31 23:59:59 stays at the largest datetime2(n) value, as on SQL
    Server (the targets raise there)."""
    m = digits if rc.oracle else min(digits, 6)
    if rc.oracle:
        # LEAST keeps NULL on Oracle; a value from the largest datetime2(n) value up rounds to it (one reading)
        return o_round(["LEAST(", x, ", TIMESTAMP '9999-12-31 ", _time_max(m), "')"], m)
    rounded = p_round(x, m)
    if m == 6:
        return rounded
    edge = "9999-12-31 23:59:59." + "9" * m + "5"
    return ["CASE WHEN ", x, " >= TIMESTAMP '", edge, "' THEN TIMESTAMP '9999-12-31 ", _time_max(m), "' ELSE ", rounded,
            " END"]


def _ts_if_date(x, rc):
    """Oracle: a DATE value cast to TIMESTAMP before a fraction format (TO_CHAR(DATE, 'FF3') raises ORA-01821)."""
    if rc.oracle and ora_storage(x, rc) == "DATE":
        return ["CAST(", x, " AS TIMESTAMP)"]
    return x


def _projected(node):
    """True when ``node`` is an output column of a SELECT (the value that the grid shows)."""
    parent = node.parent
    if isinstance(parent, exp.Alias):
        node, parent = parent, parent.parent
    return isinstance(parent, exp.Select) and any(value is node for value in parent.expressions)


# -- L01: target literals ------------------------------------------------------------------------------------------

def _to_date_node(moment):
    """Oracle DATE value of a moment without a fraction: ``DATE '..'`` at midnight, else ``TO_DATE('..', ..)``."""
    w = moment.when
    if (w.hour, w.minute, w.second) == (0, 0, 0):
        return typed_literal("DATE", _date_text(moment))
    return _node(["TO_DATE(", _q(_timestamp_text(moment, 0)), ", 'YYYY-MM-DD HH24:MI:SS')"], atomic=True)


def literal_for(moment, kind, digits, rc, ora_hint=None, bound=None):
    """The target literal of a T-SQL date/time value, typed with the T-SQL type (L01).

    date: ``DATE '..'``. time: Oracle text (no TIME type, D15), PostgreSQL ``TIME '..'``. Other kinds: Oracle DATE
    storage for a value without a fraction of a datetime/smalldatetime (or of a value compared with an Oracle DATE
    column), else ``TIMESTAMP '..'``; PostgreSQL ``TIMESTAMP '..'`` with at most 6 fraction digits (W09). A datetime2
    literal keeps its value with every digit (meta ``tsql_moment``): D14 rounds it to fewer digits from there."""
    tsql_type = type_text(kind, digits)
    if moment.nanos:
        # a value that would round past 9999-12-31 23:59:59.9999999 stays at that value (SQL Server 2022 measured)
        moment = round_digits(moment, 7) or LARGEST
    if kind == "date":
        node = typed_literal("DATE", _date_text(moment))
        node.meta["tsql_ora"] = "DATE"
        return set_type(node, tsql_type)
    if kind == "time":
        if rc.oracle:
            return set_type(exp.Literal.string(_clock_text(moment)), tsql_type)
        cut = _pg_cut(moment, rc, bound)
        clock = "24:00:00" if cut.when.date() != moment.when.date() else _clock_text(cut)
        return set_type(typed_literal("TIME", clock), tsql_type)
    if rc.oracle:
        if moment.ticks == 0 and (kind in ("datetime", "smalldatetime") or ora_hint == "DATE"):
            node = _to_date_node(moment)
            node.meta["tsql_ora"] = "DATE"
        else:
            node = typed_literal("TIMESTAMP", _timestamp_text(moment))
            node.meta["tsql_ora"] = "TIMESTAMP"
        if kind == "datetime2":
            node.meta["tsql_moment"] = moment
        return set_type(node, tsql_type)
    full = moment
    moment = _pg_cut(moment, rc, bound)
    node = typed_literal("TIMESTAMP", _timestamp_text(moment))
    if kind == "datetime2":
        node.meta["tsql_moment"] = full
    return set_type(node, tsql_type)


def _typed_null(kind, digits, rc):
    if kind == "date":
        target = "DATE"
    elif kind == "time":
        target = "VARCHAR2(16)" if rc.oracle else "TIME"
    else:
        target = "TIMESTAMP"
    return _node(["CAST(NULL AS ", target, ")"], type_text(kind, digits), atomic=True,
                 ora="DATE" if target == "DATE" else "TIMESTAMP")


def _target_kind(dtype):
    """(kind, digits) of a T-SQL date/time DataType, else (None, None)."""
    if dtype is None:
        return None, None
    probe = exp.Literal.string("")
    probe.type = dtype
    return kind_of(probe, _TypeOnly)


class _TypeOnly:
    """A rule context stand-in for ``kind_of`` on a bare data type."""

    @staticmethod
    def type_of(node):
        return node.type


def _style_value(node):
    """The integer of a CONVERT style literal, else None."""
    return _int_value(node) if node is not None else None


def text_mode(kind, style, dateformat, parse_kind=None):
    """``strdt_mode`` of a text converted for a value of kind ``kind``, with the parse rules of ``parse_kind`` (the
    declared T-SQL kind; default ``kind``). A PostgreSQL timestamp value has kind datetime2 (its stored digits) and
    parse
    kind datetime: SQL Server converts a text next to it to the declared type datetime, so SET DATEFORMAT dmy, ydm
    and dym read yyyy-n-n as year, day, month; the text keeps the fraction digits of the stored type
    (AO10: up to 9 digits, rounded to the stored digits)."""
    parse_kind = parse_kind or kind
    mode = strdt_mode("datetime" if parse_kind == "smalldatetime" else parse_kind, style, dateformat)
    if parse_kind != kind:
        mode["frac"] = FRACTION_DIGITS["new"]
    return mode


def _outside_parse_kind(moment, kind, parse_kind):
    """True when the declared kind ``parse_kind`` (datetime or smalldatetime) of a value of another kind cannot hold
    ``moment`` (SQL Server Msg 242: the conversion of the text to the declared type is out of range)."""
    return parse_kind not in (None, kind) and parse_kind in ("datetime", "smalldatetime") and moment is not None \
        and fit(moment, parse_kind, 3) is None


OFFSET_SUFFIX = re.compile(r"(?:[+-][0-9]{1,2}:[0-9]{2}|Z) *$")
# the offset at the end of a datetimeoffset text: +hh:mm or h:mm (up to 14:00), or Z
DTO_OFFSET = re.compile(r"^(?P<dt>.*?)\s*(?:(?P<sign>[+-])(?P<h>[0-9]{1,2}):(?P<m>[0-9]{2})|(?P<z>[Zz]))\s*$")
OFFSET_LOCAL = r" *[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{1,2}:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?"
OFFSET_FORM = r"^(%s) *[+-]((0?[0-9]|1[0-3]):[0-5][0-9]|14:00) *$" % OFFSET_LOCAL
OFFSET_SHAPE = re.compile(r"^(%s) *[+-][0-9]{1,2}:[0-9]{2} *$" % OFFSET_LOCAL)
OFFSET_KINDS = ("date", "time", "datetime2")


def offset_stripped(text):
    """The local part of a text in the datetimeoffset form (an ISO date and time, then an offset +h:mm or +hh:mm in
    the SQL Server range: up to 13:59, or 14:00), as SQL Server reads it into date, time and datetime2 (measured:
    '2024-02-29 13:45:10 +08:00' is 2024-02-29, 13:45:10 and 2024-02-29 13:45:10; +14:00, -14:00, +13:59 and +8:00
    are read); None for another text."""
    found = re.match(OFFSET_FORM, text or "")
    return found.group(1) if found else None


def odd_literal(text, mode, kind):
    """True for a literal text that SQL Server reads and ``parse_moment`` does not (``odd_clock_tests``; the offset
    forms of date, time and datetime2 have their own refusal in ``_parse``)."""
    tests = [t for t in odd_clock_tests(mode) if t != ODD_OFFSET]
    return any(re.search(t, (text or "").strip(" ")) for t in tests)


def offset_error(text):
    """True for a text that SQL Server rejects for its offset: two offsets ('2024-02-29 13:45:10 +08:00 +00:00', '..
+08:00Z'), or an ISO date and time
    with an offset outside the range of ``offset_stripped``."""
    found = DTO_OFFSET.match(text or "")
    if found and DTO_OFFSET.match(found.group("dt")):
        return True
    return bool(OFFSET_SHAPE.match(text or "")) and offset_stripped(text) is None


def _offset_local(value):
    """``REGEXP_REPLACE(value, OFFSET_FORM, '\\1')``: a text column read with ``offset_stripped`` at run time."""
    node = exp.Anonymous(this="REGEXP_REPLACE", expressions=[value, exp.Literal.string(OFFSET_FORM),
                                                             exp.Literal.string("\\1")])
    node.meta["tsql_raw"] = True
    return node


def _parse(text, kind, digits, style, dateformat, rc, safe, node=None, exact=True, parse_kind=None, local=False,
           lazy=None):
    """L01: the literal node of ``text`` converted to ``kind`` (SQL Server parse ``text_mode`` with the rules of
    ``parse_kind``, and when ``exact`` SQL Server rounding to the type); a TRY_ conversion gives a typed NULL, else
    R50 (Msg 241). ``local``: ``text`` is the local part of a datetimeoffset text, read with no offset of its own.
    ``lazy`` (not None: a result of COALESCE, ISNULL, CASE, IIF or CHOOSE;
    on Oracle the storage of the other value): a text that SQL Server cannot convert is the run-time error of
    ``lazy_raise``, which raises only where the target reads that result."""
    if style in (130, 131):
        rc.refuse("R39", node=node)
        return None
    if style is not None and style not in PARSE_STYLES:
        rc.refuse("R25", node=node, detail="CONVERT style %d of a text to a date type" % style)
        return None
    if unmeasured_dateformat(dateformat, style, kind, rc, node, text):
        return None
    mode = text_mode(kind, style, dateformat, parse_kind)
    moment = None if local and DTO_OFFSET.match(text or "") else parse_moment(text, mode)
    fitted = fit(moment, kind, digits) if exact else moment
    stripped = offset_stripped(text) if moment is None and kind in OFFSET_KINDS and not local else None
    if stripped is not None:
        return _parse(stripped, kind, digits, style, dateformat, rc, safe, node=node, exact=exact,
                      parse_kind=parse_kind, local=True, lazy=lazy)
    if moment is None and not local and _unread_text(text, mode, kind, node, rc):
        return None
    if fitted is None or (kind == "datetime" and moment is not None and moment.when.year < 1753) \
            or _outside_parse_kind(moment, kind, parse_kind):
        if safe:
            return _typed_null(kind, digits, rc)
        if lazy is not None:
            return lazy_raise(text, kind, digits, rc, lazy)
        rc.refuse("R50", node=node, text=text)
        return None
    return literal_for(fitted, kind, digits, rc)


def _unread_text(text, mode, kind, node, rc):
    """Refuse (R25) and give True for a text that SQL Server reads into ``kind`` and ``parse_moment`` does not: an odd
    time form (``odd_literal``), or a time zone offset that ``offset_stripped`` does not take."""
    if odd_literal(text, mode, kind):
        rc.refuse("R25", node=node, detail="the text '%s' has a time form that SQL Server reads into %s (a field of "
                  "three digits, or a Z after the time), which this parser does not" % (text[:40], kind))
        return True
    if kind in OFFSET_KINDS and not offset_error(text) and OFFSET_SUFFIX.search(text or ""):
        rc.refuse("R25", node=node, detail="the text '%s' has a time zone offset: SQL Server reads its local date and "
                  "time into %s (measured: TRY_CAST('2024-02-29 13:45:10 +08:00' AS date) is 2024-02-29), which this "
                  "parser does not" % (text[:40], kind))
        return True
    return False


def lazy_raise(text, kind, digits, rc, ora=""):
    """The run-time error of a date or time text that SQL Server cannot convert in a result of COALESCE, ISNULL,
    CASE, IIF or CHOOSE: an error of the conversion class (Oracle
    ORA-01722 of ``o_raise``, PostgreSQL an invalid input of the type) typed as the value (Oracle: a time is a text,
    a datetime the storage ``ora`` of the other value). The PostgreSQL text gets a late zero (``0 *
    PG_BACKEND_PID()``), so that the error waits for the run time."""
    message = [RAISE_TEXT, " || ", _q(text)]
    tsql_type = type_text(kind, digits)
    if rc.oracle:
        if kind == "time":
            return _node(["TO_CHAR(TO_NUMBER(", message, "))"], tsql_type, atomic=True)
        date = kind == "date" or ora == "DATE"
        return _node(o_raise(message, date), tsql_type, atomic=True, ora="DATE" if date else "TIMESTAMP")
    target = {"time": "TIME", "date": "DATE"}.get(kind, "TIMESTAMP")
    return _node(["CAST(", message, " || SUBSTR('x', 1, 0 * PG_BACKEND_PID()) AS %s)" % target], tsql_type,
                 atomic=True)


def _context_parent(node):
    """The parent of the literal ``node`` through its wrappers and parentheses."""
    parent = node.parent
    while isinstance(parent, WRAPPERS + (exp.Paren,)):
        parent = parent.parent
    return parent


def parse_literal(text, tsql_type, rc):
    """L01 for V01: the target literal of the T-SQL date/time text ``text`` converted to ``tsql_type`` ("date",
    "datetime", "datetime2(6)", "smalldatetime", "time(7)") under ``rc.session["dateformat"]``; None for a type that
    is not a date/time type; refuses R50 for a text that SQL Server cannot convert."""
    try:
        kind, digits = _target_kind(exp.DataType.build(tsql_type, dialect="tsql"))
    except Exception:  # noqa: BLE001 - an unknown type text is not typed here
        return None
    if kind is None or kind == "datetimeoffset":
        return None
    return _parse(text, kind, digits, None, rc.session.get("dateformat", "mdy"), rc, safe=False)


# Function contexts of a string literal (spec L01): DATEADD converts the text to datetime; DATEPART, DATENAME,
# DATEDIFF, DATETRUNC, EOMONTH, YEAR, MONTH, DAY and FORMAT to datetime2 ("implicitly casts string literals as a
# datetime2 type", SQL Server documentation of DATEPART and DATEDIFF).
FUNCTION_CONTEXTS = (exp.DateDiff, exp.Extract, exp.Year, exp.Month, exp.Day, exp.TimestampTrunc, exp.LastDay,
                     exp.TimeToStr)
COMPARISONS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)


def _literal_context(node, rc):
    """(purpose, kind, digits, other, parse_kind) of a string literal in a date context, or None.

    purpose "arg" (a function argument), "cmp" (compared with a date/time value ``other``), "value" (a COALESCE /
    ISNULL / NULLIF / IIF / CASE result next to a date value) or "write" (an INSERT VALUES or INSERT .. SELECT value
    or an UPDATE SET value of a date/time column). ``kind`` and ``digits`` give the value of the literal (a PostgreSQL
    timestamp: the datetime2 of its stored digits); ``parse_kind`` is the declared T-SQL kind whose SQL Server
    parse rules read the text. A text result of COALESCE, CASE, IIF or
    CHOOSE takes the type of the result, the date type of highest precedence of its values, a datetimeoffset result
    too. A text compared with a
    time(n), datetime2(n)
    or datetimeoffset(n) value (a comparison, IN, BETWEEN, a simple CASE, the second argument of NULLIF) converts to
    that type with 7 fraction digits, not with n; a datetime, smalldatetime or
    date value keeps its own rules."""
    child, parent = node, node.parent
    while isinstance(parent, WRAPPERS + (exp.Paren,)):
        child, parent = parent, parent.parent
    if isinstance(parent, exp.DateAdd) and parent.this is child:
        if isinstance(parent.parent, exp.LastDay):
            return "arg", "datetime2", 7, None, "datetime2"
        return "arg", "datetime", 3, None, "datetime"
    if isinstance(parent, exp.Extract) and parent.expression is child and part_of(parent.this) == "tzoffset":
        return "arg", "datetimeoffset", 7, None, "datetimeoffset"
    if isinstance(parent, FUNCTION_CONTEXTS) and _is_value_arg(parent, child):
        return "arg", "datetime2", 7, None, "datetime2"
    if isinstance(parent, exp.Anonymous) and tsql_name(parent) in ("DATENAME", "TSQLX_FORMAT") \
            and parent.expressions and child is parent.expressions[-1 if tsql_name(parent) == "DATENAME" else 0]:
        return "arg", "datetime2", 7, None, "datetime2"
    other = None
    purpose = "cmp"
    if isinstance(parent, COMPARISONS):
        other = parent.expression if parent.this is child else parent.this
        if isinstance(parent, exp.EQ) and isinstance(parent.parent, exp.Update) and parent.expression is child:
            purpose = "write"
    elif isinstance(parent, exp.Between) and child is not parent.this:
        other = parent.this
    elif isinstance(parent, exp.Between):
        other = _date_partner([parent.args.get("low"), parent.args.get("high")], rc)
    elif isinstance(parent, exp.In) and child is not parent.this:
        other = parent.this
    elif isinstance(parent, exp.In) and not parent.args.get("query"):
        other = _date_partner(parent.expressions, rc)
    elif _case_branch(parent) and parent.this is child \
            and parent.parent.this is not None:
        other = parent.parent.this
    elif _result_value(parent, child):
        # a text next to a date value in COALESCE / ISNULL / NULLIF / IIF / CASE results takes the date type
        # (data type precedence; ISNULL and NULLIF: the type of the first argument)
        other = next((v for v in _result_values(parent) if v is not child and kind_of(v, rc)[0] is not None), None)
        purpose = "value"
        result = parent.parent if _case_branch(parent) else parent
        if other is not None and not isinstance(parent, exp.Nullif) and kind_of(result, rc)[0] in RESULT_KINDS:
            other = result
    elif child.meta_get("tsql_write_column") is not None:
        # an INSERT value (VALUES, SELECT, a UNION branch, a source in parentheses, MERGE INSERT): SQL Server converts
        # the text to the type of the target column; tsql_expr.write_values gives the column
        return _write_context(child.meta_get("tsql_write_column"))
    if other is None:
        return None
    # a PostgreSQL timestamp value: the datetime2 of its stored digits (AO10), read with the datetime rules
    kind, digits, parse_kind = precise_parse(other, rc)
    if kind is None:
        return None
    if kind in COMPARED_DIGITS and parse_kind == kind and (purpose == "cmp" or isinstance(parent, exp.Nullif)):
        digits = COMPARED_DIGITS[kind]
    return purpose, kind, digits, other, parse_kind


COMPARED_DIGITS = {"time": 7, "datetime2": 7, "datetimeoffset": 7}
RESULT_KINDS = ("date", "datetime", "smalldatetime", "datetime2", "time", "datetimeoffset")


def _date_partner(values, rc):
    """The date or time value that a text subject of IN or BETWEEN is compared with: the first of ``values`` (the IN
    list, the two BETWEEN bounds) when every value that is not NULL has one date or time type (``precise_parse``),
    else None (a text bound or IN item compares as text in SQL Server, and two types convert the text in two ways).
    SQL Server converts the text to that type."""
    found, kinds = None, set()
    for value in values:
        if value is None or isinstance(_unwrap(value), exp.Null):
            continue
        parsed = precise_parse(value, rc)
        if parsed[0] is None:
            return None
        kinds.add(parsed)
        found = found or value
    return found if len(kinds) == 1 else None


_WRITE_KINDS = {}
WRITE_KINDS_MAX = 4096


def _write_context(info):
    """The "write" context of a text written into the catalogue column ``info``, or None (not a date/time column).
    The kind of each type text is read once."""
    if info is None or not info.tsql:
        return None
    found = _WRITE_KINDS.get(info.tsql)
    if found is None:
        found = _target_kind(exp.DataType.build(info.tsql, dialect="tsql"))
        if len(_WRITE_KINDS) < WRITE_KINDS_MAX:
            _WRITE_KINDS[info.tsql] = found
    kind, digits = found
    parse_kind = kind
    if kind == "datetime" and _column_storage(info):
        kind, digits = "datetime2", _column_storage(info)  # a PostgreSQL timestamp stores the value itself
    return ("write", kind, digits, None, parse_kind) if kind in DATE_KINDS + ("time",) else None


def _result_values(node):
    """The arguments of a COALESCE / ISNULL / NULLIF / IIF / CASE / CHOOSE that can be its result."""
    if _choose(node):
        return list(node.expressions[1:])
    if isinstance(node, exp.Coalesce):
        return [node.this] + list(node.expressions)
    if isinstance(node, exp.Nullif):
        return [node.this]
    if isinstance(node, exp.Case):
        return [i.args.get("true") for i in node.args.get("ifs") or ()] + [node.args.get("default")]
    if isinstance(node, exp.If):
        if _case_branch(node):
            return _result_values(node.parent)
        return [node.args.get("true"), node.args.get("false")]
    return []


def _case_branch(node):
    """True for a WHEN .. THEN branch of a CASE (an IIF in its ELSE is a function of its own)."""
    return isinstance(node, exp.If) and isinstance(node.parent, exp.Case) \
        and any(node is branch for branch in node.parent.args.get("ifs") or ())


def _result_value(parent, child):
    """True when the text ``child`` is a result argument of ``parent`` that SQL Server converts to the type of the
    other arguments (not the first argument of ISNULL or NULLIF, whose type is the result type)."""
    if _choose(parent):
        return any(child is value for value in parent.expressions[1:])
    if isinstance(parent, exp.Coalesce):
        return not (parent.args.get("is_null") and parent.this is child)
    if isinstance(parent, exp.Nullif):
        return parent.expression is child
    if isinstance(parent, exp.Case):
        return parent.args.get("default") is child
    if isinstance(parent, exp.If):
        return child is parent.args.get("true") or child is parent.args.get("false")
    return False


def _choose(node):
    """True for CHOOSE(i, a, b, ..) before X27 writes its CASE: a, b, .. are its results."""
    return isinstance(node, exp.Anonymous) and tsql_name(node) == "CHOOSE" and len(node.expressions) >= 2


def _is_value_arg(parent, child):
    """True when ``child`` is the date value argument of a date function (not its unit or format)."""
    if isinstance(parent, exp.DateDiff):
        return child is parent.this or child is parent.expression
    if isinstance(parent, exp.Extract):
        return child is parent.expression
    return child is parent.this


def l01_literal(node, rc):
    """L01: a string literal in a function argument, a comparison with a date value, an INSERT value or an UPDATE
    SET value of a date column -> the target typed literal (parsed now with the SQL Server rules). A written value
    is decided here (``settle_write``: the date texts that the conversion point left to L01). A text compared with a
    datetimeoffset value is the datetimeoffset(7) of ``_dto_literal``, and so is the
    second argument of NULLIF of a datetimeoffset value. A text result of COALESCE, ISNULL, CASE, IIF or
    CHOOSE with a datetimeoffset result stays a text: ``d22_result`` refuses that result. The text
    of DATEPART(tzoffset, ..) is the datetimeoffset(7) of ``_dto_literal``. A text in the
    datetimeoffset form compared with a date, time or datetime2 value is read by its local part (``offset_stripped``,
    as ``_parse`` reads it; measured on SQL Server 2022: ``e_date = '2024-02-29 13:45:10 +08:00'`` of 2024-02-29 is
    true, where L01 refused R50 with the SQL Server message), and a text that SQL Server reads and the parser does not
    is R25 (``_unread_text``), not R50."""
    text = literal_text(node)
    if text is None or node.meta_get("tsql_type") and not _text_value(node):
        # not a string, or a literal that a rule already made (Oracle TIME text of l01_cast); the text of a varchar
        # variable (V01) is a text that SQL Server converts at run time under the DATEFORMAT, as a literal
        return None
    context = _literal_context(node, rc)
    if context is None:
        return None
    purpose, kind, digits, other, parse_kind = context
    if purpose == "write":
        settle_write(node, "L01", rc)
    if kind == "datetimeoffset":
        if purpose in ("cmp", "arg") or isinstance(_context_parent(node), exp.Nullif):
            return _dto_literal(node, rc, text, digits, False)
        return None
    dateformat = rc.session.get("dateformat", "mdy")
    if purpose in ("write", "value"):
        lazy = purpose == "value" and not isinstance(_context_parent(node), exp.Nullif)
        return _parse(text, kind, digits, None, dateformat, rc, safe=False, node=node, parse_kind=parse_kind,
                      lazy=(ora_storage(other, rc, kind) if rc.oracle else "") if lazy else None)
    if unmeasured_dateformat(dateformat, None, kind, rc, node, text):
        return None
    mode = text_mode(kind, None, dateformat, parse_kind)
    moment = parse_moment(text, mode)
    stripped = offset_stripped(text) if moment is None and kind in OFFSET_KINDS else None
    if stripped is not None:
        moment = parse_moment(stripped, mode)
    if moment is None:
        if not _unread_text(text, mode, kind, node, rc):
            rc.refuse("R50", node=node, text=text)
        return None
    if purpose == "cmp" and (_outside_parse_kind(moment, kind, parse_kind)
                             or kind in ("datetime", "smalldatetime") and fit(moment, kind, digits) is None):
        # SQL Server converts the text to the declared type of the other value: out of its range is Msg 242
        rc.refuse("R50", node=node, message="The conversion of a varchar data type to a %s data type resulted in an "
                                            "out-of-range value." % parse_kind)
        return None
    if purpose == "arg":
        # the function converts the text to its type: DATEADD to datetime (1/300 s grid, from 1753), the others to
        # datetime2(7)
        fitted = fit(moment, kind, digits)
        if fitted is None:
            rc.refuse("R50", node=node, message="The conversion of a varchar data type to a %s data type resulted in "
                                                "an out-of-range value." % kind)
            return None
        return literal_for(fitted, kind, digits, rc)
    bound = _cmp_bound(node) if rc.postgres and purpose == "cmp" else None
    if kind in ("date", "time"):
        return literal_for(fit(moment, kind, digits), kind, digits, rc, bound=bound)
    if kind in ("datetime", "smalldatetime") and fit(moment, kind, digits) != moment:
        rc.warn("W06", rule="L01")
    hint = ora_storage(other, rc, kind) if rc.oracle else None
    return literal_for(moment, kind, digits, rc, ora_hint=hint, bound=bound)


def _text_value(node):
    """True for a string literal typed with a T-SQL text type (the value of a varchar or nvarchar variable, V01)."""
    dtype = getattr(node, "type", None)
    return isinstance(dtype, exp.DataType) and dtype.this in TEXT_TYPES


def _cmp_bound(node):
    """The ``_pg_cut`` bound of a comparison literal: "floor" or "ceil" for <, <=, >, >= and the BETWEEN bounds
    (``P_BOUND``, the literal on either side), else None (=, <>, IN: cut with W09)."""
    child, parent = node, node.parent
    while isinstance(parent, WRAPPERS + (exp.Paren,)):
        child, parent = parent, parent.parent
    if isinstance(parent, exp.Between):
        if parent.args.get("low") is child:
            return "ceil"
        return "floor" if parent.args.get("high") is child else None
    op = type(parent)
    if op not in P_BOUND:
        return None
    return P_BOUND[op] if parent.expression is child else P_BOUND[FLIPPED[op]]


def _cast_parts(node):
    """(value, target DataType, style, safe) of a Cast, TryCast or Convert."""
    if isinstance(node, exp.Convert):
        return node.expression, node.this, node.args.get("style"), bool(node.args.get("safe"))
    return node.this, node.args.get("to"), None, isinstance(node, exp.TryCast) or bool(node.args.get("safe"))


def _time_value_text(node, rc):
    """True for the Oracle text of a time value (no TIME type there: the inner CAST to time, or a time variable,
    is the typed text literal '13:45:29.999'): a time value, not a text that SQL Server would parse."""
    return rc.oracle and isinstance(node, exp.Literal) and node.is_string and bool(node.meta_get("tsql_type")) \
        and not _text_value(node) and kind_of(node, rc)[0] == "time"


def l01_cast(node, rc):
    """L01: CAST / CONVERT / TRY_CAST / TRY_CONVERT of a string literal to a date/time type -> the literal of the
    converted value (style and DATEFORMAT parse modes; datetime 1/300 s and smalldatetime minute rounding). The Oracle
    text of a time value cast to datetime, smalldatetime or datetime2 is D14's (a time value, not a text: SQL Server
    rounds time(3) 13:45:29.999 to the smalldatetime 13:45, a text of that time to 13:46; a time with 4 fraction
    digits converts to datetime, its text raises Msg 241); to date it is the conversion owner's (SQL Server Msg 529).
    A text in the datetimeoffset form is read by its local part into date, time and datetime2, as SQL Server reads it
    (``offset_stripped``; D17 reads a text column so at run time); another text with an offset is refused there."""
    value, dtype, style, safe = _cast_parts(node)
    text = literal_text(value)
    if text is None:
        return None
    kind, digits = _target_kind(dtype)
    if kind is None or kind == "datetimeoffset":
        return None
    if kind in ("datetime", "smalldatetime", "datetime2", "date") and _time_value_text(_unwrap(value), rc):
        return None
    style_value = _style_value(style)
    if style is not None and style_value is None:
        return None
    dateformat = node.meta_get("tsql_dateformat") or rc.session.get("dateformat", "mdy")
    return _parse(text, kind, digits, style_value, dateformat, rc, safe=safe, node=node)


# -- D19: PARSE / TRY_PARSE ------------------------------------------------------------------------------------------

CULTURE_DATEFORMAT = {"en-us": "mdy", "en-gb": "dmy"}
# PARSE uses .NET DateTime.Parse with the culture (SQL Server 2022 measured, tools/tsql_dates_cases.py class D19):
# yyyy-m-d is year, month, day in every culture; n/n/yyyy follows the culture (en-US month first, en-GB day first);
# a two-digit year is 2000-2029 for 00-29 and 1930-1999 for 30-99 (.NET, not the 2049 of CONVERT); yyyymmdd, a year
# alone, a blank text, a text without a digit and an hh:mi:ss:mmm fraction are rejected (NULL); any number of
# fraction digits is read and rounded to 7 digits before the value goes to its type (so datetime2(3) of '.12349999'
# is .124); datetime and smalldatetime get that 7-digit value through SqlDateTime (the 1/300 s grid, once), and a
# smalldatetime outside 1900-01-01 .. 2079-06-06 23:59 after the rounding raises Msg 6521, also in TRY_PARSE. Forms
# whose value depends on the server clock or time zone (a time alone, a date without a year, a Z or an offset) and
# the forms outside this table are refused, not guessed.
NET_TWO_DIGIT_MAX = 2029
_NET_TIME = (r"(?:(?P<h>[0-9]{1,2}):(?P<mi>[0-9]{1,2})(?::(?P<se>[0-9]{1,2})(?:\.(?P<f>[0-9]*))?)?"
             r"(?: *(?P<ap>[AaPp][Mm]))?|(?P<hh>[0-9]{1,2}) *(?P<ap2>[AaPp][Mm]))")
_NET_MON = r"(?P<mon>[A-Za-z]{3,9})(?P<dot>\.)?"
_NET_YEAR = r"(?P<y>[0-9]{4}|[0-9]{2})"
NET_FORMS = [(kind, re.compile("^" + rx.replace("TIME", _NET_TIME).replace("MON", _NET_MON).replace("YEAR", _NET_YEAR)
                               + "$")) for kind, rx in (
    ("ymd", r"(?P<y>[0-9]{4})[-/.](?P<m>[0-9]{1,2})[-/.](?P<d>[0-9]{1,2})(?:(?: +|T)TIME)?"),
    ("nny", r"(?P<a>[0-9]{1,2})(?P<sep>[-/.])(?P<b>[0-9]{1,2})(?P=sep)YEAR(?: +TIME)?"),
    ("mon", r"MON +(?P<d>[0-9]{1,2}),? +YEAR(?: +TIME)?"),
    ("dmon", r"(?P<d>[0-9]{1,2})[ -]MON[ -]YEAR(?: +TIME)?"),
    ("ymon", r"(?P<y>[0-9]{4}) +MON +(?P<d>[0-9]{1,2})(?: +TIME)?"),
    ("mony", r"MON +(?P<y>[0-9]{4})"),
    ("ym", r"(?P<y>[0-9]{4})-(?P<m>[0-9]{1,2})"),
    ("my", r"(?P<m>[0-9]{1,2})/(?P<y>[0-9]{4})"),
    ("time", r"TIME"))]


SMALL_RANGE_TEXT = ("A .NET Framework error occurred during statement execution: System.InvalidCastException: the "
                    "text '%s' is outside the smalldatetime range 1900-01-01 .. 2079-06-06 23:59 (SQL Server Msg "
                    "6521, also in TRY_PARSE).")


class NetRefused(Exception):
    """A PARSE text form outside NET_FORMS (or one that depends on the server clock): refused, not guessed."""


def _net_month(word, dot):
    word = word.lower()
    for number, name in enumerate(MONTHS, 1):
        if word == name[:3] or (word == name and not dot):
            return number
    raise NetRefused("the month name '%s'" % word)


def _net_clock(found):
    """(hour, minute, second, ticks) of the time groups (.NET: AM/PM, 1 or 2 digit fields, any fraction digits
    rounded half up to 100 ns ticks); raises ValueError for a value .NET rejects."""
    if found.group("hh") is not None:
        hour, minute, second, frac, ampm = int(found.group("hh")), 0, 0, None, found.group("ap2")
    else:
        hour, minute = int(found.group("h")), int(found.group("mi"))
        second, frac, ampm = int(found.group("se") or 0), found.group("f"), found.group("ap")
    if ampm:
        if hour > 12:
            raise NetRefused("an hour above 12 with AM/PM")
        hour = (0 if hour == 12 else hour) + (12 if ampm.upper() == "PM" else 0)
    if hour > 23 or minute > 59 or second > 59:
        raise ValueError("clock")
    ticks = int((Decimal("0." + frac) * TICKS).quantize(Decimal(1), rounding="ROUND_HALF_UP")) if frac else 0
    return hour, minute, second, ticks


def net_parse(text, order, kind):
    """D19 for a literal: the Moment of .NET DateTime.Parse(text) with the culture day order ``order`` ("mdy" or
    "dmy"), in 100 ns ticks; None where .NET rejects the text (TRY_PARSE NULL); raises NetRefused for a form that this
    table does not hold or whose value depends on the server clock."""
    s = (text or "").strip(" ")
    if s == "" or not re.search("[0-9]", s) or s.isdigit():
        return None
    for form, rx in NET_FORMS:
        found = rx.match(s)
        if not found:
            continue
        names = found.groupdict()
        if form == "time" and kind != "time":
            raise NetRefused("a time without a date (SQL Server gives today's date)")
        try:
            if form == "time":
                y, mo, d = 1900, 1, 1
            elif form == "nny":
                a, b = int(names["a"]), int(names["b"])
                mo, d = (a, b) if order == "mdy" else (b, a)
                y = int(names["y"])
            elif form in ("mon", "dmon", "ymon", "mony"):
                mo, d, y = _net_month(names["mon"], names["dot"]), int(names.get("d") or 1), int(names["y"])
            else:
                y, mo, d = int(names["y"]), int(names["m"]), int(names.get("d") or 1)
            if names.get("y") is not None and len(names["y"]) == 2:
                y += 2000 if y <= NET_TWO_DIGIT_MAX - 2000 else 1900
            day = dt.datetime(y, mo, d)
            has_time = form not in ("mony", "ym", "my") and (names.get("h") or names.get("hh")) is not None
            hour, minute, second, ticks = _net_clock(found) if has_time else (0, 0, 0, 0)
        except (ValueError, OverflowError):
            return None
        moment = Moment(day.replace(hour=hour, minute=minute, second=second), ticks % TICKS, has_time)
        if ticks >= TICKS:
            moment = _plus_seconds(moment, 1)
            if moment is None:
                raise NetRefused("a value after 9999-12-31 23:59:59.9999999 (SQL Server Msg 6521)")
        return moment
    raise NetRefused("this text form")


# -- D19 numbers: .NET number parsing -----------------------------------------------------------------

# PARSE / TRY_PARSE to a number type reads the text with .NET Number.ParseNumber (SQL Server 2022 measured, tools/
# tsql_dates_cases.py class d2): int, bigint, smallint, tinyint, decimal and numeric take NumberStyles.Number
# (white space, a leading or a trailing sign, group separators after the first digit, a decimal point; an integer type
# needs a zero fraction), float and real NumberStyles.Float (an exponent; no group separator, no trailing sign), money
# and smallmoney NumberStyles.Currency (Number, parentheses and the currency symbol of the culture). en-US and en-GB
# have the signs + -, the decimal point '.', the group separator ',' and the currency symbols $ and the pound sign; no
# white space after a sign unless a currency symbol came first (NumberNegativePattern 1). Then SQL Server converts
# the value to the type: decimal and money round half away from zero to the scale; a value outside the type (also
# after the rounding) is NULL in TRY_PARSE and Msg 9819 in PARSE, as a text that .NET rejects.
NET_WHITE = " \t\n\x0b\x0c\r"
NET_CURRENCY = {"mdy": "$", "dmy": "\u00a3"}
NET_INT_RANGES = {T.INT: (-2 ** 31, 2 ** 31 - 1), T.BIGINT: (-2 ** 63, 2 ** 63 - 1), T.SMALLINT: (-2 ** 15, 2 ** 15 - 1),
                  T.TINYINT: (0, 255), T.UTINYINT: (0, 255)}
NET_MONEY_RANGES = {T.MONEY: (Decimal("-922337203685477.5808"), Decimal("922337203685477.5807")),
                    T.SMALLMONEY: (Decimal("-214748.3648"), Decimal("214748.3647"))}
NET_TYPE_NAMES = {T.INT: "int", T.BIGINT: "bigint", T.SMALLINT: "smallint", T.TINYINT: "tinyint", T.UTINYINT: "tinyint",
                  T.DECIMAL: "numeric", T.FLOAT: "float", T.DOUBLE: "float", T.MONEY: "money",
                  T.SMALLMONEY: "smallmoney"}
# Oracle writes a float as a NUMBER literal in TO_BINARY_DOUBLE (X rules), which holds only this range
ORA_FLOAT_LITERAL = (1e-129, 1e125)


def _net_style(dtype):
    """The .NET NumberStyles of PARSE to the number type ``dtype``: "number", "float" or "currency", else None."""
    if dtype.this in NET_INT_RANGES or dtype.this == T.DECIMAL:
        return "number"
    if dtype.this in (T.FLOAT, T.DOUBLE):
        return "float"
    if dtype.this in NET_MONEY_RANGES:
        return "currency"
    return None


def net_number(text, style, currency):
    """.NET Number.ParseNumber of ``text`` with the NumberStyles ``style`` ("number", "float", "currency") and the
    en-US / en-GB number format (currency symbol ``currency``): the exact Decimal value, or None where .NET rejects
    the text."""
    s, i, n = text, 0, len(text)
    trailing_sign = thousands = style in ("number", "currency")
    parens_ok, exponent_ok = style == "currency", style == "float"
    symbol = currency if style == "currency" else None
    signed = parens = has_currency = negative = False
    while i < n:
        ch = s[i]
        if ch not in NET_WHITE or signed and not has_currency:
            if not signed and ch in "+-":
                signed, negative = True, ch == "-"
            elif ch == "(" and parens_ok and not signed:
                signed = parens = negative = True
            elif symbol is not None and s.startswith(symbol, i):
                has_currency, symbol = True, None
            else:
                break
        i += 1
    whole, fraction, point, digit = [], [], False, False
    while i < n:
        ch = s[i]
        if "0" <= ch <= "9":
            digit = True
            (fraction if point else whole).append(ch)
        elif ch == "." and not point:
            point = True
        elif ch == "," and thousands and digit and not point:
            pass
        else:
            break
        i += 1
    if not digit:
        return None
    exponent = 0
    if exponent_ok and i < n and s[i] in "eE":
        j = i + 1
        minus = j < n and s[j] == "-"
        if j < n and s[j] in "+-":
            j += 1
        k = j
        while k < n and "0" <= s[k] <= "9":
            k += 1
        if k > j:
            exponent = min(int(s[j:k]), 9999) * (-1 if minus else 1)
            i = k
    while i < n:
        ch = s[i]
        if ch not in NET_WHITE:
            if trailing_sign and not signed and ch in "+-":
                signed, negative = True, ch == "-"
            elif ch == ")" and parens:
                parens = False
            elif symbol is not None and s.startswith(symbol, i):
                symbol = None
            else:
                break
        i += 1
    if parens or s[i:].strip("\0"):
        return None
    value = Decimal("%s%s.%s" % ("-" if negative else "", "".join(whole) or "0", "".join(fraction) or "0"))
    with localcontext() as context:
        context.prec = 100
        value = value.scaleb(exponent)
    return value if value else Decimal(0)


def net_number_value(text, dtype, order):
    """The value of PARSE(text AS dtype) under the culture day order ``order`` ("mdy" en-US, "dmy" en-GB): an int,
    a Decimal (decimal, money) or a float, or None (TRY_PARSE NULL, PARSE Msg 9819)."""
    value = net_number(text, _net_style(dtype), NET_CURRENCY[order])
    if value is None:
        return None
    if dtype.this in NET_INT_RANGES:
        low, high = NET_INT_RANGES[dtype.this]
        if value != value.to_integral_value() or not low <= value <= high:
            return None
        return int(value)
    if dtype.this == T.DECIMAL:
        precision, scale = _decimal_params(dtype)
        with localcontext() as context:
            context.prec = 100
            rounded = value.quantize(Decimal(1).scaleb(-scale), rounding=ROUND_HALF_UP)
            return rounded if abs(rounded) < Decimal(10) ** (precision - scale) else None
    if dtype.this in NET_MONEY_RANGES:
        low, high = NET_MONEY_RANGES[dtype.this]
        with localcontext() as context:
            context.prec = 100
            rounded = value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        return rounded if low <= rounded <= high else None
    number = float(value)
    if number in (float("inf"), float("-inf")):
        return None
    if _real(dtype):
        try:
            number = struct.unpack("<f", struct.pack("<f", number))[0]
        except OverflowError:
            return None
    return number + 0.0


def _decimal_params(dtype):
    """(precision, scale) of a T-SQL decimal type; decimal without them is decimal(18,0)."""
    params = [p for p in type_params(dtype) if isinstance(p, int)]
    return (params[0] if params else 18), (params[1] if len(params) > 1 else 0)


def _real(dtype):
    """True for float(1) .. float(24) (real). A bare real parses as FLOAT like float (the type rules of the core read
    every real as float)."""
    params = [p for p in type_params(dtype) if isinstance(p, int)]
    return bool(params) and params[0] <= 24


def _net_number_node(value, dtype, rc, node):
    """CAST(<value> AS <dtype>) of a PARSE result (the X rules write it per target); decimal without a precision is
    decimal(18,0)."""
    if dtype.this == T.DECIMAL and not type_params(dtype):
        dtype = exp.DataType.build("decimal(18,0)", dialect="tsql")
    if value is None:
        new = exp.Cast(this=exp.Null(), to=dtype.copy())
    else:
        if isinstance(value, float):
            if rc.oracle and value and not ORA_FLOAT_LITERAL[0] < abs(value) < ORA_FLOAT_LITERAL[1]:
                # outside the NUMBER literal range: an Oracle BINARY_DOUBLE literal (XE 18c measured: 1e+300d, 5e-324d)
                return _node([repr(value) + "d"], dtype.copy(), atomic=value > 0)
            text = repr(abs(value))
        else:
            text = format(abs(value), "f") if isinstance(value, Decimal) else str(abs(value))
        literal = exp.Literal.number(text)
        new = exp.Cast(this=exp.Neg(this=literal) if value < 0 else literal, to=dtype.copy())
    new.type = dtype.copy()
    return new


PARSE_TYPE_KINDS = ("date", "datetime", "datetime2", "smalldatetime", "time", "datetimeoffset")


def _parse_argument_type(value, rc):
    """The T-SQL type name of a PARSE argument that SQL Server rejects (Msg 8116: NULL or not a text), else None."""
    if isinstance(value, exp.Null):
        return "NULL"
    dtype = rc.type_of(value)
    if dtype is None or dtype.this in TEXT_TYPES:
        return None
    return NET_TYPE_NAMES.get(dtype.this) or _type_text(dtype).split("(")[0]


def _type_text(dtype):
    """The T-SQL text of a type for a message (int, decimal(10,2), varchar(10))."""
    return re.sub(r"\binteger\b", "int", dtype.sql(dialect="tsql").lower())


def _text_null(value, rc):
    """True for a NULL of a text type (CAST(NULL AS varchar(n)))."""
    return isinstance(value, (exp.Cast, exp.TryCast)) and isinstance(value.this, exp.Null) \
        and rc.type_of(value) is not None and rc.type_of(value).this in TEXT_TYPES


def d19_number(node, rc, name, value, dtype, order, culture):
    """D19 for a number type: a literal text is parsed now with .NET number parsing (``net_number_value``); a
    typed NULL text is NULL; another text value is refused (R25), because .NET reads group separators, a trailing
    sign and a zero fraction of an integer, which CAST / TRY_CAST (the CONVERT rules) do not, row by row."""
    safe = name == "TRY_PARSE"
    text = literal_text(value)
    if text is not None:
        number = net_number_value(text, dtype, order)
        if number is None and not safe:
            rc.refuse("R50", node=node, message="Error converting string value '%s' into data type %s using culture "
                                                "'%s'." % (text, NET_TYPE_NAMES.get(dtype.this, "numeric"), culture))
            return None
        return _net_number_node(number, dtype, rc, node)
    if _text_null(value, rc):
        return _net_number_node(None, dtype, rc, node)
    rc.refuse("R25", node=node, detail="%s of a text value AS %s: SQL Server reads it with .NET number parsing (group "
                                       "separators, a trailing sign, the zero fraction of an integer, a blank text "
                                       "is no number), which the target cannot do row by row; use TRY_CAST or "
                                       "TRY_CONVERT, or a text literal" % (name, _type_text(dtype)))
    return None


def d19_parse(node, rc):
    """D19: ``PARSE(x AS type [USING culture])`` and ``TRY_PARSE``: a date/time type reads the text as .NET
    DateTime.Parse with the culture (en-US, en-GB; without USING the language of the session; other cultures R40):
    a literal is parsed now (``net_parse``), a text column gets the PARSE mode of the column parse (D17). A number
    type reads it as .NET number parsing. A NULL or non-text argument (Msg 8116) and
    another type (Msg 10761) are R25."""
    name = tsql_name(node)
    if name not in ("PARSE", "TRY_PARSE") or len(node.expressions) < 2 \
            or not isinstance(node.expressions[1], exp.DataType):
        return None
    value, dtype = node.expressions[0], node.expressions[1]
    order = "dmy" if rc.session.get("language") == "british" else "mdy"
    culture = ""
    if len(node.expressions) > 2:
        culture = literal_text(node.expressions[2])
        if culture is None or culture.lower() not in CULTURE_DATEFORMAT:
            rc.refuse("R40", node=node, culture=culture if culture is not None else node.expressions[2].sql())
            return None
        order = CULTURE_DATEFORMAT[culture.lower()]
    safe = name == "TRY_PARSE"
    rejected = _parse_argument_type(value, rc)
    if rejected is not None:
        rc.refuse("R25", node=node, detail="SQL Server raises an error here (Msg 8116: argument data type %s is "
                                           "invalid for argument 1 of parse function)" % rejected)
        return None
    kind, digits = _target_kind(dtype)
    if kind is None:
        if _net_style(dtype) is None:
            rc.refuse("R25", node=node, detail="SQL Server raises an error here (Msg 10761: invalid data type %s in "
                                               "function %s)" % (_type_text(dtype).split("(")[0], name))
            return None
        return d19_number(node, rc, name, value, dtype, order, culture)
    if kind == "datetimeoffset":
        rc.refuse("R25", node=node, detail="%s to datetimeoffset (not measured)" % name)
        return None
    text = literal_text(value)
    if text is not None:
        try:
            moment = net_parse(text, order, kind)
        except NetRefused as e:
            rc.refuse("R25", node=node, detail="%s of the text '%s' to %s: %s; use CONVERT with a style" % (
                name, text[:40], kind, e))
            return None
        fitted = fit(moment, kind, digits) if moment is not None else None
        if fitted is None and moment is not None and kind == "smalldatetime":
            rc.refuse("R50", node=node, message=SMALL_RANGE_TEXT % text)  # Msg 6521 also in TRY_PARSE
            return None
        if fitted is None:
            if safe:
                return _typed_null(kind, digits, rc)
            rc.refuse("R50", node=node, message="Error converting string value '%s' into data type %s using "
                                                "culture '%s'." % (text, kind, culture))
            return None
        return literal_for(fitted, kind, digits, rc)
    new = exp.Convert(this=dtype, expression=value, safe=safe or None)
    new.meta["tsql_net_order"] = order
    new.type = dtype.copy()
    return new


# -- D18 (P2 and P8): FORMAT keeps its .NET pattern -------------------------------------------------------------------

FORMAT_NAME = "TSQLX_FORMAT"


def d18_prepass(text, tokens, rc):
    """P2 for D18: ``FORMAT(x, '<pattern>' ..)`` whose pattern SQLGlot would turn into a strftime text -> the name
    ``TSQLX_FORMAT`` (an Anonymous call that keeps the pattern). Number patterns stay ``FORMAT`` (S16)."""
    edits = []
    for i, tok in enumerate(tokens):
        if (tok.text or "").upper() != "FORMAT" or i + 1 >= len(tokens) \
                or tokens[i + 1].token_type != TokenType.L_PAREN \
                or (i > 0 and tokens[i - 1].token_type == TokenType.DOT):
            continue
        depth, j, comma = 0, i + 1, None
        while j < len(tokens):
            kind = tokens[j].token_type
            if kind == TokenType.L_PAREN:
                depth += 1
            elif kind == TokenType.R_PAREN:
                depth -= 1
                if depth == 0:
                    break
            elif kind == TokenType.COMMA and depth == 1 and comma is None:
                comma = j
            j += 1
        if comma is None or comma + 1 >= len(tokens) \
                or tokens[comma + 1].token_type not in (TokenType.STRING, TokenType.NATIONAL_STRING):
            continue
        pattern = tokens[comma + 1].text or ""
        if pattern in TRANSPILE_SAFE_NUMBER_FMT or not DATE_FMT_RE.search(pattern):
            continue
        edits.append((tok.start, tok.end + 1, FORMAT_NAME))
    return edits


def d07_prepass(text, tokens, rc):
    """P2 for D07: ``DATEPART(w, ..)`` -> ``DATEPART(weekday, ..)`` (SQLGlot reads w as week)."""
    edits = []
    for i, tok in enumerate(tokens):
        if (tok.text or "").upper() == "DATEPART" and i + 3 < len(tokens) \
                and tokens[i + 1].token_type == TokenType.L_PAREN \
                and (tokens[i + 2].text or "").lower() == "w" and tokens[i + 3].token_type == TokenType.COMMA:
            edits.append((tokens[i + 2].start, tokens[i + 2].end + 1, "weekday"))
    return edits


def d18_restore(node, rc):
    """P8 for D18: a renamed FORMAT of a known number -> the node that SQLGlot makes for FORMAT (S16 reads it)."""
    if tsql_name(node) != FORMAT_NAME or not node.expressions:
        return None
    value = node.expressions[0]
    if _number(value) is None and not (rc.type_of(value) is not None and rc.type_of(value).this in NUMERIC_TYPES):
        return None
    # a pattern that looks like a date pattern ('D5') would make _build_format write a TimeToStr (a silent TO_CHAR(n,
    # 'D5')); a number always goes to NumberToStr, the node that S16 translates
    args = list(node.expressions)
    return exp.NumberToStr(this=args[0], format=args[1], culture=args[2] if len(args) > 2 else None)


# -- D16 (P8): protect CONVERT(text, date, style) ----------------------------------------------------------------------

# CONVERT(varchar, <number>, style), SQL Server 2022 measured (f1): an integer, decimal or bit value ignores the
# style; money and float values have number styles of their own (money 1: group separators, 2 and 126: 4 digits,
# others: 1; float 1, 2, 3, 126: scientific notation, 128 and 129: other digits), which no rule translates.
STYLE_FREE_TYPES = frozenset({T.INT, T.BIGINT, T.SMALLINT, T.TINYINT, T.UTINYINT, T.DECIMAL, T.BIT, T.BOOLEAN})
NUMBER_STYLE_TYPES = frozenset({T.MONEY, T.SMALLMONEY, T.FLOAT, T.DOUBLE})


def d16_mark(node, rc):
    """P8 for D16: ``CONVERT(varchar[(n)], x, style)`` of a date value (or of a value of unknown type) -> DateStyle
    (resolved by D16 in P9, after the value itself is translated). Of a number: an integer, decimal or bit value
    drops the style (SQL Server ignores it); a money or float value is R25 (its number styles are not translated)."""
    style = node.args.get("style")
    dtype = node.this
    if style is None or not isinstance(dtype, exp.DataType) or dtype.this not in TEXT_TYPES:
        return None
    value = node.expression
    kind, _ = kind_of(value, rc)
    vtype = rc.type_of(value)
    # a number literal of the user's text is typed by its text (an exponent is float, $ money), not by P7
    literal = _number_literal_kind(value)
    if kind is None and (literal == "decimal" or literal is None and vtype is not None
                         and vtype.this in STYLE_FREE_TYPES):
        new = exp.Convert(this=dtype, expression=value, safe=node.args.get("safe"))
        new.type = dtype.copy()
        return new
    if kind is None and (literal in ("money", "float") or literal is None and vtype is not None
                         and vtype.this in NUMBER_STYLE_TYPES):
        rc.refuse("R25", node=node, detail="CONVERT of a %s value with a style (the money and float styles of SQL "
                                           "Server are not translated); use CONVERT without a style, or FORMAT"
                                           % (literal or _type_text(vtype)))
        return None
    if kind is None and (vtype is not None or str_literal(value) or _number(value) is not None):
        return None
    new = DateStyle(this=value, to=dtype, style=style)
    new.type = dtype.copy()
    return new


# -- D01: clock functions --------------------------------------------------------------------------------------------

# name -> (Oracle SQL, PostgreSQL SQL, T-SQL kind, digits, Oracle storage)
CLOCK_SQL = {
    "GETDATE": ("CAST(SYSTIMESTAMP AS TIMESTAMP(3))", "LOCALTIMESTAMP(3)", "datetime", 3, "TIMESTAMP"),
    "SYSDATETIME": ("CAST(SYSTIMESTAMP AS TIMESTAMP(7))", "LOCALTIMESTAMP", "datetime2", 7, "TIMESTAMP"),
    "GETUTCDATE": ("CAST(SYS_EXTRACT_UTC(SYSTIMESTAMP) AS TIMESTAMP(3))",
                   "CAST(CURRENT_TIMESTAMP AT TIME ZONE 'UTC' AS TIMESTAMP(3))", "datetime", 3, "TIMESTAMP"),
    "SYSUTCDATETIME": ("SYS_EXTRACT_UTC(SYSTIMESTAMP)", "(CURRENT_TIMESTAMP AT TIME ZONE 'UTC')", "datetime2", 7,
                       "TIMESTAMP"),
    "SYSDATETIMEOFFSET": ("SYSTIMESTAMP", "CURRENT_TIMESTAMP", "datetimeoffset", 7, "TSTZ"),
}


def d01_clock(node, rc):
    """D01: GETDATE(), CURRENT_TIMESTAMP, SYSDATETIME(), GETUTCDATE(), SYSUTCDATETIME(), SYSDATETIMEOFFSET() ->
    the database host clock (Oracle SYSTIMESTAMP) / the session clock (PostgreSQL LOCALTIMESTAMP); W08."""
    if isinstance(node, exp.CurrentTimestamp):
        name = "GETDATE"
    elif isinstance(node, exp.CurrentTimestampLTZ):
        name = "SYSDATETIMEOFFSET"
    else:
        name = tsql_name(node)
        if name not in CLOCK_SQL or node.expressions:
            return None
    ora_sql, pg_sql, kind, digits, storage = CLOCK_SQL[name]
    if rc.oracle:
        rc.warn("W08", rule="D01")
    elif rc.options.session_utc:
        rc.warn("W08", rule="D01", text=WARNING_VARIANTS["W08_session_utc"])
    else:
        rc.warn("W08", rule="D01", text=WARNING_VARIANTS["W08_postgres"])
    forms = None
    if kind == "datetimeoffset" and rc.postgres:
        # the wall time and the offset of the session time zone (D22 forms: the text of D16 and D23 shows the offset)
        forms = {"wall": ["LOCALTIMESTAMP"], "delta": ["(LOCALTIMESTAMP - (CURRENT_TIMESTAMP AT TIME ZONE 'UTC'))"]}
    return _node([ora_sql if rc.oracle else pg_sql], type_text(kind, digits), atomic=True, ora=storage, forms=forms)


# -- D02, D03: DATEADD ------------------------------------------------------------------------------------------------

PG_UNIT = {"year": "1 year", "quarter": "3 month", "month": "1 month", "dayofyear": "1 day", "day": "1 day",
           "weekday": "1 day", "week": "7 day", "hour": "1 hour", "minute": "1 minute", "second": "1 second",
           "millisecond": "1 millisecond", "microsecond": "1 microsecond"}


def o_add_months(x, m):
    """Oracle DATEADD(month): ADD_MONTHS moves month ends (04-30 + 1 = 05-31, T-SQL 05-30), so the day is the
    smaller of the day of x and the last day of the target month; keeps the time, DATE stays DATE (DATES-04)."""
    d = ["TRUNC(", x, ")"]
    am = ["ADD_MONTHS(", d, ", ", m, ")"]
    return [x, " + NUMTODSINTERVAL(", am, " - (EXTRACT(DAY FROM ", am, ") - LEAST(EXTRACT(DAY FROM ", x,
            "), EXTRACT(DAY FROM LAST_DAY(", am, ")))) - ", d, ", 'DAY')"]


def o_dt_exact(x):
    """Oracle: the exact value of a T-SQL datetime (TIMESTAMP(9)): .997 is 299/300 s = .996666667. SQL Server 2016
    and later converts a datetime to datetime2 / time / datetimeoffset exactly, also in a comparison."""
    return ["(CAST(TRUNC(", x, ", 'MI') AS TIMESTAMP(9)) + NUMTODSINTERVAL(ROUND(EXTRACT(SECOND FROM CAST(", x,
            " AS TIMESTAMP(9))) * 300) / 300, 'SECOND'))"]


def p_dt_exact(x, digits=None, bound="floor"):
    """PostgreSQL: the exact value of a T-SQL datetime (.997 is 299/300 s) at microseconds: rounded to ``digits``
    (a CAST to datetime2(n) / time(n), n <= 6), rounded to 7 digits and cut at 6 (n = 7, W09), or, for a comparison
    with a microsecond value (``digits`` None), the microsecond below (``bound`` "floor") or above ("ceil") the exact
    value: k/300 s is a microsecond only when k is a multiple of 3, and a microsecond value v is greater than the
    exact value exactly when v > floor, not less exactly when v >= ceil."""
    exact = ["ROUND(EXTRACT(SECOND FROM ", x, ") * 300) / 300"]
    if digits is None:
        exact = ["TRUNC(", exact, ", 6)"] if bound == "floor" else ["CEIL(", exact, " * 1000000) / 1000000"]
    elif digits >= 7:
        exact = ["TRUNC(ROUND(", exact, ", 7), 6)"]
    else:
        exact = ["ROUND(", exact, ", %d)" % digits]
    return ["(DATE_TRUNC('minute', ", x, ") + ", exact, " * INTERVAL '1 second')"]


def dt_exact(x, rc, digits=None, bound="floor"):
    """The exact value of the T-SQL datetime ``x`` (a DateSql), or None when it has no fraction (Oracle DATE) or its
    stored value is its exact value (``stored_digits``). An Oracle value of unknown storage (a derived column of
    ``(SELECT CAST('.. 13:45:10.123' AS datetime) AS v)`` is a TIMESTAMP there) gets the exact value too: for a DATE
    it is the same value."""
    if rc.oracle and ora_storage(x, rc, "datetime", only_known=True) == "DATE":
        return None
    if stored_digits(x, rc):
        return None
    return _node(o_dt_exact(x) if rc.oracle else p_dt_exact(x, digits, bound), "datetime2(7)", atomic=True,
                 ora="TIMESTAMP")


FLIPPED = {exp.GT: exp.LT, exp.GTE: exp.LTE, exp.LT: exp.GT, exp.LTE: exp.GTE, exp.EQ: exp.EQ, exp.NEQ: exp.NEQ}
# PostgreSQL: the bound of the exact datetime value e in ``v <op> e`` (v a microsecond value, ``p_dt_exact``)
P_BOUND = {exp.GT: "floor", exp.GTE: "ceil", exp.LT: "ceil", exp.LTE: "floor"}


def _grid_value(node, rc):
    """True for a datetime value on the 1/300 s grid (not a PostgreSQL timestamp value)."""
    return kind_of(node, rc)[0] == "datetime" and not stored_digits(node, rc)


def _fine_value(node, rc):
    """True for a datetime2, time or datetimeoffset value, or a PostgreSQL timestamp value of T-SQL kind datetime."""
    return _precise(node, rc)[0] in ("datetime2", "time", "datetimeoffset")


def _exact_cmp(op, v, e, rc):
    """The comparison ``v <op> e`` of a fine value v with the exact value of the grid datetime e (D14), or None when
    e has no fraction (Oracle DATE). Oracle: one exact TIMESTAMP(9). PostgreSQL: ``P_BOUND``; ``=`` is ``v >= ceil AND
    v <= floor`` and ``<>`` is ``v < ceil OR v > floor`` (false and true when e is not a microsecond)."""
    if rc.oracle:
        exact = dt_exact(e, rc)
        return op(this=v, expression=exact) if exact is not None else None
    if stored_digits(e, rc):
        return None
    if op in P_BOUND:
        return op(this=v, expression=dt_exact(e, rc, bound=P_BOUND[op]))
    ceil, floor = dt_exact(e.copy(), rc, bound="ceil"), dt_exact(e, rc, bound="floor")
    if op is exp.EQ:
        return exp.Paren(this=exp.And(this=exp.GTE(this=v, expression=ceil),
                                      expression=exp.LTE(this=v.copy(), expression=floor)))
    return exp.Paren(this=exp.Or(this=exp.LT(this=v, expression=ceil), expression=exp.GT(this=v.copy(),
                                                                                       expression=floor)))


def _pair(op, a, b, rc, copy=False):
    """``a <op> b`` with the grid datetime side converted exactly when the other side is fine, else None (the sides
    are classified where they stand in the tree; ``copy`` builds the result from copies)."""
    if _grid_value(a, rc) and _fine_value(b, rc):
        return _exact_cmp(FLIPPED[op], b.copy() if copy else b, a.copy() if copy else a, rc)
    if _grid_value(b, rc) and _fine_value(a, rc):
        return _exact_cmp(op, a.copy() if copy else a, b.copy() if copy else b, rc)
    return None


def _d14_pairs(node, rc):
    """True when the comparison or BETWEEN ``node`` compares a grid datetime with a fine value (``_pair``'s
    classification: ``_grid_value`` against ``_fine_value``, either side)."""
    if isinstance(node, exp.Between):
        v = node.this
        sides = [node.args.get("low"), node.args.get("high")]
        return v is not None and any(s is not None and (_grid_value(v, rc) and _fine_value(s, rc) or
                                                        _grid_value(s, rc) and _fine_value(v, rc)) for s in sides)
    a, b = node.this, node.expression
    return a is not None and b is not None and (_grid_value(a, rc) and _fine_value(b, rc) or
                                                _grid_value(b, rc) and _fine_value(a, rc))


def _assignment(node):
    """True for a SET item ``column = value`` of UPDATE (also the UPDATE of a MERGE): an assignment, not a
    comparison."""
    return isinstance(node, exp.EQ) and node.arg_key == "expressions" and isinstance(node.parent, exp.Update)


def d14_compare(node, rc):
    """D14 in a comparison: a datetime compared with a datetime2, time or datetimeoffset value (or a PostgreSQL timestamp
    value, ``stored_digits``) is converted to that type exactly (SQL Server 2022 measured: ordered_at <=
    CAST('2024-01-31 23:59:59.997' AS datetime) leaves out the datetime2 value .997, because the datetime is
    .9966667). Two grid datetime values compare as they are. BETWEEN is the two comparisons ``>=`` and
    ``<=``; it stays one BETWEEN when its tested value keeps one form. A SET item of UPDATE is not a comparison .

    D14 is the parent recipe of the edge pass for these pairs (``tsql_edges``): the pass records the
    datetime side of a comparison or a BETWEEN as an obligation of D14 (an IN list, a simple CASE and NULLIF become
    comparisons there first), and this rule discharges it when it decides the node (``_d14_pairs``), also where the
    exact value needs no conversion (an Oracle DATE has no fraction)."""
    if _assignment(node):
        return None
    if _d14_pairs(node, rc):
        from . import tsql_edges
        tsql_edges.discharge(node, "D14", rc)
    if isinstance(node, exp.Between):
        v, low, high = node.this, node.args.get("low"), node.args.get("high")
        if v is None or low is None or high is None:
            return None
        if rc.oracle:
            # one exact TIMESTAMP(9) per grid side: the exact values keep the order of the grid values
            sides = [v, low, high]
            if not any(_fine_value(x, rc) for x in sides):
                return None
            changed = False
            for side in sides:
                exact = dt_exact(side.copy(), rc) if _grid_value(side, rc) else None
                if exact is not None:
                    side.replace(exact)
                    changed = True
            if changed:
                rc.applied("D14")
            return node if changed else None
        first = _pair(exp.GTE, v, low, rc, copy=True)
        second = _pair(exp.LTE, v, high, rc, copy=True)
        if first is None and second is None:
            return None
        rc.applied("D14")
        if not _grid_value(v, rc):
            for bound, made in ((low, first), (high, second)):
                if made is not None:
                    bound.replace(made.expression)
            return node
        return exp.Paren(this=exp.And(this=first or exp.GTE(this=v.copy(), expression=low.copy()),
                                      expression=second or exp.LTE(this=v.copy(), expression=high.copy())))
    made = _pair(type(node), node.this, node.expression, rc)
    if made is None:
        return None
    rc.applied("D14")
    return made


def o_dt_round(x):
    """Oracle: a TIMESTAMP on the T-SQL datetime grid (1/300 s), shown with 3 digits (D14)."""
    return ["CAST(CAST(TRUNC(", x, ", 'MI') AS TIMESTAMP(9)) + NUMTODSINTERVAL(ROUND(EXTRACT(SECOND FROM CAST(", x,
            " AS TIMESTAMP(9))) * 300) / 300, 'SECOND') AS TIMESTAMP(3))"]


def p_dt_round(x):
    """PostgreSQL: a timestamp on the T-SQL datetime grid (1/300 s) (D14)."""
    return ["CAST(DATE_TRUNC('minute', ", x, ") + ROUND(EXTRACT(SECOND FROM ", x,
            ") * 300) / 300 * INTERVAL '1 second' AS TIMESTAMP(3))"]


def _refuse_time(rc, node):
    """R41: arithmetic on TIME values (refused on both targets; the R41 text names Oracle)."""
    rc.refuse("R41", node=node, message=None if rc.oracle else
              "TIME arithmetic is not supported here; convert to datetime2 first.")


def _number_as_datetime(node, rc):
    """An integer literal as a T-SQL datetime: 1900-01-01 plus n whole days (the DATEADD(day, DATEDIFF(day, 0, x), 0)
    idiom), converted now; Msg 8115 outside the range (R50). Another number is the CAST of ``date_parameter_casts``."""
    moment = fit(moment_of_days(Decimal(_int_value(node))), "datetime", 3)
    if moment is None:
        rc.refuse("R50", node=node, message="Arithmetic overflow error converting expression to data type datetime.")
        return None
    return literal_for(moment, "datetime", 3, rc)


NUMBER_DATE_KINDS = ("bit", "int", "float", "decimal", "money")
NUMBER_DATE_ERRORS = {"eomonth": ("8116", "argument 1 of eomonth"), "datetrunc": ("8116", "argument 2 of datetrunc"),
                      "todatetimeoffset": ("206", "argument 1 of todatetimeoffset (operand type clash with datetime2)")}


def _date_arguments(root):
    """(function name, call, slot holder, slot key, index) of each datetime argument of a date function of the
    user's text: DATEPART (also weekday, week, iso_week), YEAR, MONTH, DAY, DATEDIFF, DATEDIFF_BIG, DATENAME, and the
    functions that SQL Server rejects a number in (EOMONTH, DATETRUNC, TODATETIMEOFFSET). The holder is the parser
    wrapper (TsOrDsToDate, TimeStrToTime) when there is one, else the call. The date of DATEADD is one too (not the
    DATEADD that SQLGlot makes inside EOMONTH(x, n))."""
    def slot(name, call, holder, key, index=None):
        value = holder.args.get(key) if index is None else holder.expressions[index]
        if isinstance(value, WRAPPERS):
            return name, call, value, "this", None
        return name, call, holder, key, index

    for node in list(root.find_all(exp.Extract, exp.Year, exp.Month, exp.Day, exp.DateDiff, exp.DateAdd,
                                   exp.Anonymous, exp.LastDay, exp.TimestampTrunc)):
        if isinstance(node, exp.Extract):
            yield slot("datepart", node, node, "expression")
        elif isinstance(node, (exp.Year, exp.Month, exp.Day)):
            yield slot(type(node).__name__.lower(), node, node, "this")
        elif isinstance(node, exp.DateDiff):
            for key in ("expression", "this"):
                yield slot("datediff", node, node, key)
        elif isinstance(node, exp.DateAdd):
            if not (isinstance(node.parent, exp.LastDay) and isinstance(node.this, WRAPPERS)):
                yield slot("dateadd", node, node, "this")
        elif isinstance(node, exp.LastDay):
            inner = node.this
            if isinstance(inner, exp.DateAdd) and isinstance(inner.this, WRAPPERS):
                yield slot("eomonth", node, inner, "this")
            else:
                yield slot("eomonth", node, node, "this")
        elif isinstance(node, exp.TimestampTrunc):
            yield slot("datetrunc", node, node, "this")
        elif tsql_name(node) == "DATENAME" and len(node.expressions) == 2:
            yield slot("datename", node, node, "expressions", 1)
        elif tsql_name(node) == "TODATETIMEOFFSET" and node.expressions:
            yield slot("todatetimeoffset", node, node, "expressions", 0)


def date_parameter_casts(root, rc):
    """SQL Server converts a bit, int, float, decimal or
    money value of a datetime argument to datetime, as ``CAST(x AS datetime)`` does (DATEPART(year, 40000E0) is 2009,
    DAY(1E0) is 2, DATEDIFF(day, 0, 1E0) is 1, DATEPART(year, rating) of 4.5 is 1900, DATENAME(month, 40000) is
    July, measured); the targets read the number itself (ORA-30076, ORA-00932; PostgreSQL extract(unknown, double
    precision) does not exist). An integer literal is the datetime of its whole days now (``_number_as_datetime``, as
    DATEADD and SQLGlot's DATEDIFF start date do; Msg 8115 outside the range: R50). Another number gets the CAST of
    the edge pass (context "argument"), which the conversion owner lowers through the D21 plan of the target
    finalizer where the conversion table certifies its key, and refuses (R25) where it does not. EOMONTH and
    DATETRUNC raise Msg 8116 for a number, TODATETIMEOFFSET Msg 206 (measured): R25. The date of DATEADD keeps the
    fold of an integer literal in ``_dateadd``; its other numbers take the CAST too (the day number of
    T0 + n * INTERVAL '1 day' kept neither the 1/300 s grid nor the range: DATEADD(day, 0, @f) of 0.1234567 was
    02:57:46.65888 on PostgreSQL, 02:57:46.660 on SQL Server; a decimal literal rounded its ticks half to even)."""
    from . import tsql_edges
    from . import tsql_expr
    changed = False
    target = tsql_expr.build_type("datetime")
    for name, call, holder, key, index in list(_date_arguments(root)):
        value = holder.args.get(key) if index is None else holder.expressions[index]
        if not isinstance(value, exp.Expression) or value.parent is None or tsql_expr.made(call):
            continue
        bare = value
        while isinstance(bare, exp.Paren):
            bare = bare.this
        number = tsql_expr.kind_of(bare)
        if number not in NUMBER_DATE_KINDS:
            continue
        if name in NUMBER_DATE_ERRORS:
            msg, where = NUMBER_DATE_ERRORS[name]
            rc.refuse("R25", node=call, detail="SQL Server raises Msg %s for a %s value of %s" % (msg, number, where))
            return changed
        if _int_value(bare) is not None and name == "dateadd":
            continue
        if _int_value(bare) is not None:
            folded = _number_as_datetime(bare, rc)
            if folded is None:
                return changed
            value.replace(folded)
        else:
            tsql_expr.wrap_in_place(value, lambda v: tsql_edges.implicit_cast(v, target, "argument"))
        changed = True
    return changed


def _int_count(node, n, rc, function="dateadd"):
    """True (after R25) when the number ``n`` of DATEADD or EOMONTH is a literal that SQL Server cannot convert to its
    int argument (Msg 8115 past the int range after the truncation of a fraction, Msg 232 for a float literal) or a
    text (Msg 8116)."""
    if str_literal(n) or rc.type_of(n) is not None and rc.type_of(n).this in TEXT_TYPES:
        rc.refuse("R25", node=node, detail="SQL Server raises an error here (Msg 8116: argument data type varchar is "
                                           "invalid for the number of %s)" % function)
        return True
    value = _number(n)
    if value is not None and not -2 ** 31 <= int(value) <= 2 ** 31 - 1:
        rc.refuse("R25", node=node, detail="SQL Server raises an error here (Msg 8115: arithmetic overflow error "
                                           "converting the number %s of %s to data type int)" % (n.sql()[:40], function))
        return True
    return False


def _number_literal_kind(node):
    """"money", "float" or "decimal" (also an integer) of a number literal of the user's text (also -n), else None
    (not a number literal, or a literal that a rule typed: a variable folded to its value)."""
    if _money_literal(node):
        return "money"
    while isinstance(node, (exp.Neg, exp.Paren)):
        node = node.this
    if isinstance(node, exp.Literal) and not node.is_string and not node.meta_get("tsql_type"):
        return "float" if "e" in node.name.lower() else "decimal"
    return None


def _money_literal(node):
    """True for a money literal of the T-SQL text ($2.5, -$2; the pre-pass B08 marks it ``tsql_money``)."""
    while isinstance(node, (exp.Neg, exp.Paren)):
        node = node.this
    return isinstance(node, exp.Literal) and bool(node.meta_get("tsql_money"))


def _text_typed(node, rc):
    """True for a value of a T-SQL text type (the type owner)."""
    dtype = rc.type_of(node)
    return dtype is not None and dtype.this in TEXT_TYPES


def _dateadd(node, part, rc):
    if _int_count(node, node.expression, rc):
        return None
    x = _value(node.this, rc)
    if _is_number(x, rc):
        if _int_value(x) is None:
            rc.refuse("R25", node=node, detail="DATEADD of a number date that no conversion took (SQL Server converts "
                                               "it to datetime as CAST does)")
            return None
        x = _number_as_datetime(x, rc)
        if x is None:
            return None
    n = node.expression
    kind, digits = kind_of(x, rc)
    if kind is None and not str_literal(x) and _text_typed(x, rc):
        rc.refuse("R25", node=node, detail="DATEADD of a text value that is no literal (SQL Server converts the text "
                                           "to datetime with its own parse on every row)")
        return None
    if kind == "time":
        _refuse_time(rc, node)
        return None
    if kind == "datetimeoffset":
        rc.refuse("R25", node=node, detail="DATEADD on a datetimeoffset value")
        return None
    if kind is None:
        kind, digits = "datetime", 3
    if kind == "date" and part not in MONTH_PARTS and part not in DAY_PARTS:
        rc.refuse("R25", node=node, detail="DATEADD(%s) on a date value (SQL Server Msg 9810)" % part)
        return None
    if kind in DATEADD_FINEST and _finer_than(part, DATEADD_FINEST[kind], kind, digits):
        _refuse_9810(rc, node, part, "dateadd", kind)
        return None
    out = _dateadd_sql(x, part, kind, digits, n, rc)
    if out is None:
        return None
    if part in ("second",) + FRACTION_ORDER and kind == "smalldatetime":
        # smalldatetime + seconds or milliseconds is rounded to the minute (SQL Server 2022 measured)
        out = _node(_o_smalldatetime(out) if rc.oracle else _p_smalldatetime(out), "smalldatetime", atomic=True,
                    ora="DATE")
    finer = part in FRACTION_PARTS and {"millisecond": 3, "microsecond": 6, "nanosecond": 9}[part] > digits
    if kind == "datetime2" and finer and not (rc.postgres and part == "nanosecond"):
        # a part finer than the precision: the sum is rounded half up to the precision
        out = _node(ts_round(out, digits, rc), type_text(kind, digits), atomic=True, ora="TIMESTAMP")
    out = _range_guard(out, kind, digits, rc)
    stored = stored_digits(x, rc) if kind == "datetime" else None
    if stored and part not in FRACTION_PARTS:
        out.meta["tsql_stored"] = stored  # a PostgreSQL timestamp plus whole units keeps its microseconds
    return out


# the years of a type (SQL Server Msg 517 outside them in DATEADD); smalldatetime ends on 2079-06-06 23:59
YEAR_RANGE = {"date": (1, 9999), "datetime2": (1, 9999), "datetime": (1753, 9999), "smalldatetime": (1900, 2079)}


def _range_guard(out, kind, digits, rc):
    """DATEADD past the years of the type raises an error of the overflow class where SQL Server raises Msg 517: the
    value plus 0, where a year outside the range makes the 0 an out-of-range integer (PostgreSQL
    integer out of range, Oracle ORA-01438). Every type on both targets: PostgreSQL keeps any year, and Oracle
    returned a DATE or TIMESTAMP of the year 10741, -171 or 0 for a date or datetime2. Within 2079 a smalldatetime
    after June 6 is not
    caught."""
    if kind not in YEAR_RANGE:
        return out
    low, high = YEAR_RANGE[kind]
    centre, half = (low + high) / 2, (high - low) / 2
    fmt = lambda v: ("%d" % v) if v == int(v) else ("%.1f" % v)  # noqa: E731
    outside = ["GREATEST(ABS(EXTRACT(YEAR FROM ", out, ") - ", fmt(centre), ") - ", fmt(half), ", 0)"]
    if rc.oracle:
        guard = [out, " + NUMTODSINTERVAL(CAST(", outside, " * 10000000000 AS NUMBER(10)), 'SECOND')"]
    elif kind == "date":
        guard = [out, " + CAST(", outside, " * 3000000000 AS INT)"]
    else:
        guard = [out, " + CAST(", outside, " * 3000000000 AS INT) * INTERVAL '0 second'"]
    return _node(guard, type_text(kind, digits), ora=out.meta_get("tsql_ora"))


def _dateadd_sql(x, part, kind, digits, n, rc):
    count = _count(n, rc)
    tsql_type = type_text(kind, digits)
    storage = ora_storage(x, rc, kind)
    if rc.oracle:
        if part in MONTH_PARTS:
            return _node(o_add_months(x, _times(MONTH_PARTS[part], count)), tsql_type, ora=storage)
        if part in DAY_PARTS:
            return _node([x, " + NUMTODSINTERVAL(", _times(DAY_PARTS[part], count), ", 'DAY')"], tsql_type,
                         ora=storage)
        if part in SECOND_PARTS:
            return _node([x, " + NUMTODSINTERVAL(", count, ", '%s')" % SECOND_PARTS[part]], tsql_type, ora=storage)
        if part == "nanosecond":
            # SQL Server rounds the nanoseconds half away from zero to 100 ns ticks first (49 ns adds 0, 50 ns 1)
            step = ["ROUND(", count, " / 100) / 10000000"]
        else:
            step = [count, " / %d" % FRACTION_PARTS[part]]
        added = ["CAST(", x, " AS TIMESTAMP(9)) + NUMTODSINTERVAL(", step, ", 'SECOND')"]
        if kind == "datetime":
            return _node(o_dt_round(_node(added)), tsql_type, atomic=True, ora="TIMESTAMP")
        return _node(added, tsql_type, ora="TIMESTAMP")
    if part == "nanosecond":
        # 100 ns ticks (rounded half away from zero), then the precision (at most 6 digits; 7 is cut, W09)
        seconds = ["EXTRACT(SECOND FROM ", x, ") + ROUND(", n, " / 100.0) / 10000000"]
        if digits >= 7:
            rc.warn("W09", rule="D03")
            seconds = ["TRUNC(", seconds, ", 6)"]
        else:
            seconds = ["ROUND(", seconds, ", %d)" % digits]
        return _node(["(DATE_TRUNC('minute', ", x, ") + ", seconds, " * INTERVAL '1 second')"], tsql_type,
                     atomic=True)
    else:
        added = [x, " + ", count, " * INTERVAL '%s'" % PG_UNIT[part]]
    if kind == "date":
        return _node(["CAST(", _node(added), " AS DATE)"], tsql_type, atomic=True)
    if kind == "datetime" and part in FRACTION_PARTS:
        return _node(p_dt_round(_node(added)), tsql_type, atomic=True)
    return _node(added, tsql_type)


def d02_dateadd(node, rc):
    """D02: DATEADD(year | quarter | month, n, x) (month ends as T-SQL)."""
    part = part_of(node.args.get("unit"))
    if part not in MONTH_PARTS or isinstance(node.parent, exp.LastDay):
        return None
    return _dateadd(node, part, rc)


def d03_dateadd(node, rc):
    """D03: DATEADD(day | dayofyear | weekday | week | hour | minute | second | ms | us | ns, n, x)."""
    part = part_of(node.args.get("unit"))
    if part in MONTH_PARTS:
        return None
    if part not in DAY_PARTS and part not in SECOND_PARTS and part not in FRACTION_PARTS:
        rc.refuse("R25", node=node, detail="DATEADD with the date part %s" % (part or node.args.get("unit")))
        return None
    return _dateadd(node, part, rc)


# -- D04, D21: date arithmetic ------------------------------------------------------------------------------------------

def _is_number(node, rc, bit=False):
    dtype = rc.type_of(node)
    return _number(node) is not None or (dtype is not None and (dtype.this in NUMERIC_TYPES
                                                                 or (bit and dtype.this == T.BIT)))


def d04_add(node, rc):
    """D04: datetime +/- n days (fractions allowed). SQL Server converts n to the type of the datetime value (the
    datetime grid of 1/300 s, or the minute of a smalldatetime) and adds it, and raises Msg 8115 when the sum leaves
    the range of the type. Oracle DATE + an integer n is the T-SQL meaning; another n adds
    NUMTODSINTERVAL to the TIMESTAMP(9) of the value, rounded to the grid of the type (a DATE kept only whole
    seconds); PostgreSQL ``x + n * INTERVAL '1 day'`` (a bit n is its integer), rounded the same way. The range: a
    smalldatetime outside 1900-01-01 .. 2079-06-06 23:59 and a datetime outside the years 1753 .. 9999 raise an
    error of the overflow class (``_range_guard``, ``_small_guard``). A datetime2, date or time value +/- a number is
    a T-SQL error: R43."""
    left, right = node.this, node.expression
    if kind_of(left, rc)[0] is not None and _is_number(right, rc, bit=True):
        x, n = left, right
    elif isinstance(node, exp.Add) and kind_of(right, rc)[0] is not None and _is_number(left, rc, bit=True):
        x, n = right, left
    else:
        return None
    kind, digits = kind_of(x, rc)
    if kind not in ("datetime", "smalldatetime"):
        rc.refuse("R43", node=node, message="Operand type clash: %s is incompatible with int. Use DATEADD(day, n, "
                                            "column)." % type_text(kind, digits))
        return None
    op = " + " if isinstance(node, exp.Add) else " - "
    stored = stored_digits(x, rc)
    dtype = rc.type_of(n)
    whole = _int_value(n) is not None or (dtype is not None and (dtype.this in INT_TYPES or dtype.this == T.BIT))
    if rc.postgres and dtype is not None and dtype.this == T.BIT:
        n = _node(["CAST(", n, " AS INT)"], "int", atomic=True)
    if rc.oracle:
        storage = ora_storage(x, rc, kind)
        if storage == "DATE" and whole:
            out = _node([x, op, n], type_text(kind, digits), ora="DATE")
        else:
            out = _node(["CAST(", x, " AS TIMESTAMP(9))", op, "NUMTODSINTERVAL(", n, ", 'DAY')"],
                        type_text(kind, digits), ora="TIMESTAMP")
    else:
        out = _node([x, op, n, " * INTERVAL '1 day'"], type_text(kind, digits))
    if not whole:
        grid = _node(o_dt_round(out) if rc.oracle else p_dt_round(out), "datetime", atomic=True, ora="TIMESTAMP")
        if kind == "smalldatetime":
            out = _node(_o_smalldatetime(grid) if rc.oracle else _p_smalldatetime(grid), "smalldatetime",
                        atomic=True, ora="DATE")
        else:
            out = grid
    out = _small_guard(out, rc) if kind == "smalldatetime" else _range_guard(out, kind, digits, rc)
    if stored:
        out.meta["tsql_stored"] = stored  # a PostgreSQL timestamp plus days keeps its microseconds
    return out


def _small_guard(out, rc):
    """A smalldatetime sum outside 1900-01-01 .. 2079-06-06 23:59 raises an error of the overflow class where SQL
    Server raises Msg 8115 (the year test of ``_range_guard`` misses 2079-06-07 .. 2079-12-31): the value plus 0,
    where the 0 is an out-of-range integer outside the range (Oracle ORA-01438, PostgreSQL integer out of range)."""
    outside = ["CASE WHEN ", out, " < TIMESTAMP '1900-01-01 00:00:00' OR ", out,
               " > TIMESTAMP '2079-06-06 23:59:00' THEN 1 ELSE 0 END"]
    if rc.oracle:
        guard = [out, " + NUMTODSINTERVAL(CAST(", outside, " * 10000000000 AS NUMBER(10)), 'SECOND')"]
    else:
        guard = [out, " + CAST(", outside, " * 3000000000 AS INT) * INTERVAL '0 second'"]
    return _node(guard, "smalldatetime", ora=out.meta_get("tsql_ora"))


def d21_sub(node, rc):
    """D21: datetime - datetime is a datetime (1900-01-01 plus the difference)."""
    a, b = node.this, node.expression
    ka, kb = kind_of(a, rc)[0], kind_of(b, rc)[0]
    if ka is None or kb is None:
        return None
    if ka not in ("datetime", "smalldatetime") or kb not in ("datetime", "smalldatetime"):
        rc.refuse("R43", node=node, message="Operand type clash: %s and %s are incompatible in the subtract "
                                            "operator. Use DATEDIFF." % (ka, kb))
        return None
    if rc.oracle:
        if ora_storage(a, rc, ka) == "DATE" and ora_storage(b, rc, kb) == "DATE":
            diff = ["NUMTODSINTERVAL(", a, " - ", b, ", 'DAY')"]
        else:
            diff = ["(", _ts(a), " - ", _ts(b), ")"]
        return _node(["CAST(TIMESTAMP '1900-01-01 00:00:00' + ", diff, " AS TIMESTAMP(3))"], "datetime", atomic=True,
                     ora="TIMESTAMP")
    out = _node(["TIMESTAMP '1900-01-01 00:00:00' + (", a, " - ", b, ")"], "datetime")
    stored = max(stored_digits(a, rc) or 0, stored_digits(b, rc) or 0)
    if stored:
        out.meta["tsql_stored"] = stored  # the difference of PostgreSQL timestamps keeps its microseconds
    return out


# -- D05: DATEDIFF ------------------------------------------------------------------------------------------------------

OVERFLOW_PARTS = ("minute", "second", "millisecond", "microsecond", "nanosecond")


def d05_datediff(node, rc):
    """D05: DATEDIFF / DATEDIFF_BIG(part, a, b) counts the boundaries between a and b (DATES-06). DATEDIFF of a part
    that can pass the int range raises where SQL Server raises Msg 535. SQL Server counts the boundaries of
    a datetimeoffset value in UTC, and the PostgreSQL session is UTC: the PostgreSQL text reads the instant
    (``_instant``)."""
    out = _datediff(node, rc)
    if out is not None and rc.postgres:
        _instant(out)
    part = part_of(node.args.get("unit"))
    if out is None or node.args.get("big_int") or part not in OVERFLOW_PARTS:
        return out
    # an error of the overflow class (as Msg 535): PostgreSQL integer out of range of the int cast itself; Oracle
    # ORA-01438 of a one-digit number
    if rc.postgres:
        return _node(["CAST(", out, " AS INT)"], "int", atomic=True)
    return _node(["CASE WHEN ", out, " NOT BETWEEN -2147483648 AND 2147483647 THEN CAST(", out, " AS NUMBER(1)) "
                  "ELSE ", out, " END"], "int", atomic=True)


def _datediff(node, rc):
    part = part_of(node.args.get("unit"))
    a, b = _value(node.expression, rc), _value(node.this, rc)
    if _text_read(a, rc, node, "DATEDIFF") or _text_read(b, rc, node, "DATEDIFF"):
        return None
    if "time" in (kind_of(a, rc)[0], kind_of(b, rc)[0]):
        _refuse_time(rc, node)
        return None
    part = "day" if part in ("dayofyear", "weekday") else part
    tsql_type = "bigint" if node.args.get("big_int") else "int"
    if part not in ("year", "quarter", "month", "day", "week", "hour", "minute", "second", "millisecond",
                    "microsecond", "nanosecond"):
        rc.refuse("R25", node=node, detail="DATEDIFF with the date part %s" % (part or node.args.get("unit")))
        return None
    if rc.oracle:
        # SQL Server counts the boundaries of a datetimeoffset value in UTC (a datetime2 next to it is +00:00);
        # Oracle TRUNC reads the local fields of a TIMESTAMP WITH TIME ZONE
        if "TSTZ" in (ora_storage(a, rc), ora_storage(b, rc)):
            a, b = (_node(["SYS_EXTRACT_UTC(", v, ")"], "datetime2(7)", atomic=True, ora="TIMESTAMP")
                    if ora_storage(v, rc) == "TSTZ" else v for v in (a, b))
        if part == "year":
            return _node(["EXTRACT(YEAR FROM ", b, ") - EXTRACT(YEAR FROM ", a, ")"], tsql_type)
        if part == "quarter":
            return _node(["MONTHS_BETWEEN(TRUNC(", b, ", 'Q'), TRUNC(", a, ", 'Q')) / 3"], tsql_type)
        if part == "month":
            return _node(["MONTHS_BETWEEN(TRUNC(", b, ", 'MM'), TRUNC(", a, ", 'MM'))"], tsql_type, atomic=True)
        if part == "day":
            return _node(["TRUNC(", b, ") - TRUNC(", a, ")"], tsql_type)
        if part == "week":
            return _node(["(TRUNC(", b, " + 1, 'IW') - TRUNC(", a, " + 1, 'IW')) / 7"], tsql_type)
        if part == "hour":
            return _node(["ROUND((TRUNC(", b, ", 'HH24') - TRUNC(", a, ", 'HH24')) * 24)"], tsql_type, atomic=True)
        if part == "minute":
            return _node(["ROUND((TRUNC(", b, ", 'MI') - TRUNC(", a, ", 'MI')) * 1440)"], tsql_type, atomic=True)
        k = {"second": 1, "millisecond": 1000, "microsecond": 1000000, "nanosecond": 1000000000}[part]
        mul = "" if k == 1 else " * %d" % k
        return _node(["ROUND((TRUNC(", b, ", 'MI') - TRUNC(", a, ", 'MI')) * %d) + FLOOR(EXTRACT(SECOND FROM "
                      % (86400 * k), _ts(b), ")", mul, ") - FLOOR(EXTRACT(SECOND FROM ", _ts(a), ")", mul, ")"],
                     tsql_type)
    if part == "year":
        return _node(["CAST(EXTRACT(YEAR FROM ", b, ") - EXTRACT(YEAR FROM ", a, ") AS INT)"], tsql_type, atomic=True)
    if part in ("quarter", "month"):
        unit, k = ("QUARTER", 4) if part == "quarter" else ("MONTH", 12)
        return _node(["CAST((EXTRACT(YEAR FROM ", b, ") * %d + EXTRACT(%s FROM " % (k, unit), b,
                      ")) - (EXTRACT(YEAR FROM ", a, ") * %d + EXTRACT(%s FROM " % (k, unit), a, ")) AS INT)"],
                     tsql_type, atomic=True)
    if part == "day":
        return _node(["CAST(", b, " AS DATE) - CAST(", a, " AS DATE)"], tsql_type)
    if part == "week":
        return _node(["((CAST(", b, " AS DATE) - CAST(EXTRACT(DOW FROM ", b, ") AS INT)) - (CAST(", a,
                      " AS DATE) - CAST(EXTRACT(DOW FROM ", a, ") AS INT))) / 7"], tsql_type)
    if part == "nanosecond":
        rc.warn("W09", rule="D05")
    unit, k = {"hour": ("hour", " / 3600"), "minute": ("minute", " / 60"), "second": ("second", ""),
               "millisecond": ("milliseconds", " * 1000"), "microsecond": ("microseconds", " * 1000000"),
               "nanosecond": ("microseconds", " * 1000000000")}[part]
    return _node(["CAST((EXTRACT(EPOCH FROM DATE_TRUNC('%s', " % unit, b, ")) - EXTRACT(EPOCH FROM DATE_TRUNC('%s', "
                  % unit, a, ")))", k, " AS BIGINT)"], tsql_type, atomic=True)


# -- D06, D07, D08: DATEPART, YEAR, MONTH, DAY ---------------------------------------------------------------------------

def o_weekday(x, datefirst):
    """Oracle weekday under DATEFIRST (independent of NLS_TERRITORY, unlike TO_CHAR(x, 'D'))."""
    return ["(MOD(TRUNC(", x, ") - TRUNC(", x, ", 'IW') + %d, 7) + 1)" % (8 - datefirst)]


def p_weekday(x, datefirst):
    if datefirst == 7:
        return ["CAST(EXTRACT(DOW FROM ", x, ") + 1 AS INT)"]
    return ["(MOD(CAST(EXTRACT(DOW FROM ", x, ") AS INT) + %d, 7) + 1)" % (7 - datefirst)]


def _pg_wall(x):
    """PostgreSQL: the local date and time of a datetimeoffset value (its ``wall`` form), else the value
    (``final_dto_read_check`` refuses a datetimeoffset value that a rule reads directly)."""
    return _form(x, "wall") or x


DTO_INSTANT = "tsql_dto_instant"
PG_INSTANT_PARTS = ("second",) + FRACTION_ORDER


def _instant(node):
    """``node`` (a DateSql) marked as a read of the instant of the datetimeoffset values that it holds: DATEDIFF
    (SQL Server counts the boundaries in UTC), DATEPART of the second or a fraction (an offset is whole minutes), the
    conversion to a time zone (``final_dto_read_check``)."""
    node.meta[DTO_INSTANT] = True
    return node


def o_time_part(part, x):
    """Oracle DATEPART of a TIME value, read from its D15 text hh:mi:ss[.fraction]."""
    if part in ("hour", "minute", "second"):
        return ["TO_NUMBER(SUBSTR(", x, ", %d, 2))" % {"hour": 1, "minute": 4, "second": 7}[part]]
    width = {"millisecond": 3, "microsecond": 6, "nanosecond": 9}[part]
    return ["CASE WHEN ", x, " IS NOT NULL THEN TO_NUMBER(RPAD(NVL(SUBSTR(", x, ", 10), '0'), %d, '0')) END" % width]


TZOFFSET_ERROR_KINDS = ("date", "datetime", "smalldatetime")
TEXT_READ_DETAIL = ("%s of a text value that is not a literal: SQL Server reads the text with its own parse rules (as "
                    "datetimeoffset, with its offset), PostgreSQL has no such function of a text and Oracle reads it "
                    "with the session format. Convert the text to datetime2 or datetimeoffset with CAST first")


def _text_read(x, rc, node, what):
    """R25 and True when a D rule reads the value ``x`` of a text type that is not a literal as a date (DATEPART,
    DATENAME, YEAR, MONTH, DAY, DATEDIFF, EOMONTH, DATETRUNC; DATEADD has its own text). Measured on SQL Server
    2022: DATEPART(hour, ISNULL(CAST(NULL AS varchar(40)), CAST('2024-01-01
    01:00:00.123456 +08:00' AS datetimeoffset(7)))) is 1, PostgreSQL raised "function pg_catalog.extract(unknown,
    character varying) does not exist" and Oracle ORA-01843; DATEPART(tzoffset, ..) of such a text is 480, both
    targets gave 0; DATEDIFF(hour, d.s, ..) of the text '2024-01-01 01:00:00 +08:00' is 19, PostgreSQL raised and
    Oracle ORA-00932; DATEDIFF(day, ..) of '02/03/2024' under SET DATEFORMAT dmy is 1, PostgreSQL gave 29."""
    if kind_of(x, rc)[0] is None and not str_literal(x) and _text_typed(x, rc):
        rc.refuse("R25", node=node, detail=TEXT_READ_DETAIL % what)
        return True
    return False


def datepart_sql(part, x, rc, node=None):
    """D06-D08 pieces of DATEPART(part, x) (gen.py o_datepart / p_datepart; tzoffset added). DATEPART(tzoffset) of a
    date, datetime or smalldatetime value raises Msg 9810 on SQL Server 2022 (measured; datetime2 gives 0, and a text
    literal gives the offset of its text, 0 when it has none): R25. DATEPART and DATENAME of hour, minute, second or a
    fraction of a date value raise Msg 9810 too (part 2, measured: DATEPART(hour,
    CAST('2024-01-01' AS date)), of a date column, a date variable and a CASE of date values; NULL for a NULL value;
    Oracle gave 0, PostgreSQL its own error): R25, as for a time value."""
    datefirst = rc.session.get("datefirst", 7)
    kind = kind_of(x, rc)[0]
    if _text_read(x, rc, node, "DATEPART(%s)" % part):
        return None
    if kind == "time" and part not in ("hour", "minute", "second") + FRACTION_ORDER:
        rc.refuse("R25", node=node, detail="DATEPART(%s) of a time value (SQL Server Msg 9810)" % part)
        return None
    if kind == "date" and part in ("hour", "minute", "second") + FRACTION_ORDER:
        rc.refuse("R25", node=node, detail="DATEPART(%s) of a date value (SQL Server Msg 9810)" % part)
        return None
    if part == "tzoffset" and kind in TZOFFSET_ERROR_KINDS:
        rc.refuse("R25", node=node, detail="DATEPART(tzoffset) of a %s value (SQL Server Msg 9810)" % kind)
        return None
    if rc.oracle:
        if kind == "time":
            return o_time_part(part, x)
        if part in ("year", "month", "day"):
            local = _ts(x) if ora_storage(x, rc, kind) == "TSTZ" else x
            return ["EXTRACT(%s FROM " % part.upper(), local, ")"]
        if part == "quarter":
            return ["TO_NUMBER(TO_CHAR(", x, ", 'Q'))"]
        if part == "dayofyear":
            return ["TO_NUMBER(TO_CHAR(", x, ", 'DDD'))"]
        if part == "weekday":
            return o_weekday(x, datefirst)
        if part == "week":
            jan1 = ["TRUNC(", x, ", 'YYYY')"]
            return ["(FLOOR((TRUNC(", x, ") - ", jan1, " + ", o_weekday(jan1, datefirst), " - 1) / 7) + 1)"]
        if part == "iso_week":
            return ["TO_NUMBER(TO_CHAR(", x, ", 'IW'))"]
        if part in ("hour", "minute"):
            return ["EXTRACT(%s FROM " % part.upper(), _ts(x), ")"]
        if part == "second":
            return ["FLOOR(EXTRACT(SECOND FROM ", _ts(x), "))"]
        if part in FRACTION_PARTS:
            k = FRACTION_PARTS[part]
            return ["MOD(FLOOR(EXTRACT(SECOND FROM ", _ts(x), ") * %d), %d)" % (k, k)]
        if part == "tzoffset":
            if kind == "datetimeoffset" and ora_storage(x, rc, kind) == "TSTZ":
                return ["(EXTRACT(TIMEZONE_HOUR FROM ", x, ") * 60 + EXTRACT(TIMEZONE_MINUTE FROM ", x, "))"]
            return ["CASE WHEN ", x, " IS NULL THEN NULL ELSE 0 END"]
        return None
    if part == "tzoffset":
        if kind != "datetimeoffset":
            return ["CASE WHEN ", x, " IS NULL THEN NULL ELSE 0 END"]
        delta = _form(x, "delta")
        if delta is not None:
            return ["CAST(EXTRACT(EPOCH FROM ", delta, ") / 60 AS INT)"]
        if isinstance(x, DateSql) and ora_storage(x, rc, kind) == "TSTZ":
            return ["CAST(EXTRACT(TIMEZONE FROM ", x, ") / 60 AS INT)"]
        rc.refuse("R42", node=node)
        return None
    x = _pg_wall(x)
    if part in ("year", "month", "day", "quarter", "hour", "minute"):
        return ["CAST(EXTRACT(%s FROM " % part.upper(), x, ") AS INT)"]
    if part == "dayofyear":
        return ["CAST(EXTRACT(DOY FROM ", x, ") AS INT)"]
    if part == "weekday":
        return p_weekday(x, datefirst)
    if part == "week":
        jan1 = ["DATE_TRUNC('year', ", x, ")"]
        return ["CAST(FLOOR((EXTRACT(DOY FROM ", x, ") - 1 + ", p_weekday(jan1, datefirst), " - 1) / 7) + 1 AS INT)"]
    if part == "iso_week":
        return ["CAST(EXTRACT(WEEK FROM ", x, ") AS INT)"]
    if part == "second":
        return ["CAST(FLOOR(EXTRACT(SECOND FROM ", x, ")) AS INT)"]
    if part == "millisecond":
        return ["CAST(MOD(FLOOR(EXTRACT(MICROSECONDS FROM ", x, ") / 1000), 1000) AS INT)"]
    if part == "microsecond":
        return ["CAST(MOD(EXTRACT(MICROSECONDS FROM ", x, "), 1000000) AS INT)"]
    if part == "nanosecond":
        return ["CAST(MOD(EXTRACT(MICROSECONDS FROM ", x, "), 1000000) * 1000 AS INT)"]
    return None


def _datepart_args(node):
    if isinstance(node, exp.Extract):
        return part_of(node.this), node.expression
    return {exp.Year: "year", exp.Month: "month", exp.Day: "day"}[type(node)], node.this


def _datepart_rule(rid):
    """The DATEPART rule of id ``rid``: D07 owns weekday and week, D08 iso_week, D06 the other parts."""

    def rule(node, rc):
        part, x = _datepart_args(node)
        owner = "D07" if part in ("weekday", "week") else "D08" if part == "iso_week" else "D06"
        if owner != rid:
            return None
        pieces = datepart_sql(part, _value(x, rc), rc, node=node)
        if pieces is None:
            rc.refuse("R25", node=node, detail="DATEPART with the date part %s" % (part or "?"))
            return None
        out = _node(pieces, "int", atomic=True)
        return _instant(out) if rc.postgres and part in PG_INSTANT_PARTS else out

    rule.__name__ = "%s_datepart" % rid.lower()
    return rule


d06_datepart = _datepart_rule("D06")   # DATEPART(year .. nanosecond, tzoffset), YEAR(), MONTH(), DAY()
d07_datepart = _datepart_rule("D07")   # DATEPART(weekday | week) under SET DATEFIRST
d08_datepart = _datepart_rule("D08")   # DATEPART(iso_week)


# -- D09: DATENAME --------------------------------------------------------------------------------------------------------

def d09_datename(node, rc):
    """D09: DATENAME(part, x): month and weekday names in English; other parts the text of the DATEPART number."""
    if tsql_name(node) != "DATENAME" or len(node.expressions) != 2:
        return None
    part, x = part_of(node.expressions[0]), _value(node.expressions[1], rc)
    nl = (", " + NL) if rc.oracle else ""
    if part in ("month", "weekday"):
        if _text_read(x, rc, node, "DATENAME(%s)" % part):
            return None
        x = x if rc.oracle else _pg_wall(x)
        return _node(["TO_CHAR(", x, ", '%s'" % ("FMMonth" if part == "month" else "FMDay"), nl, ")"], "nvarchar(30)",
                     atomic=True)
    if part == "tzoffset":
        rc.refuse("R25", node=node, detail="DATENAME(tzoffset)")
        return None
    pieces = datepart_sql(part, x, rc, node=node)
    if pieces is None:
        rc.refuse("R25", node=node, detail="DATENAME with the date part %s" % (part or "?"))
        return None
    if rc.oracle:
        return _node(["TO_CHAR(", pieces, ")"], "nvarchar(30)", atomic=True)
    out = _node(["CAST(", pieces, " AS VARCHAR)"], "nvarchar(30)", atomic=True)
    return _instant(out) if part in PG_INSTANT_PARTS else out


# -- D10: EOMONTH ---------------------------------------------------------------------------------------------------------

def d10_eomonth(node, rc):
    """D10: EOMONTH(x [, n]): Oracle LAST_DAY keeps the time, so TRUNC(LAST_DAY(ADD_MONTHS(x, n))). PostgreSQL reads
    the local date of a datetimeoffset value (``_pg_wall``, measured on SQL
    Server 2022: EOMONTH(CAST('2024-01-01 01:00:00.1234567 +08:00' AS datetimeoffset(7))) is 2024-01-31, the
    timestamptz in the UTC session gave 2023-12-31)."""
    inner, n = node.this, None
    if isinstance(inner, exp.DateAdd) and part_of(inner.args.get("unit")) == "month":
        inner, n = inner.this, inner.expression
        if _int_count(node, n, rc, "eomonth"):
            return None
    x = _value(inner, rc)
    if _text_read(x, rc, node, "EOMONTH"):
        return None
    if rc.oracle:
        moved = x if n is None else ["ADD_MONTHS(", x, ", ", _count(n, rc), ")"]
        return _node(["TRUNC(LAST_DAY(", moved, "))"], "date", atomic=True, ora="DATE")
    x = _pg_wall(x)
    moved = x if n is None else _node([x, " + ", _count(n, rc), " * INTERVAL '1 month'"])
    return _node(["CAST(DATE_TRUNC('month', ", moved, ") + INTERVAL '1 month' - INTERVAL '1 day' AS DATE)"], "date",
                 atomic=True)


# -- D11, D15: DATEFROMPARTS and the other FROMPARTS functions ---------------------------------------------------------

def _null_guard(args):
    """``a IS NULL OR b IS NULL ..`` over the non-literal arguments (Oracle || ignores NULL)."""
    guard = []
    for arg in args:
        if isinstance(arg, exp.Literal):
            continue
        guard += ([" OR "] if guard else []) + [arg, " IS NULL"]
    return guard


def _guarded(args, body):
    guard = _null_guard(args)
    if not guard:
        return body
    return ["CASE WHEN ", guard, " THEN NULL ELSE ", body, " END"]


def _digits_text(args, widths):
    out = []
    for arg, width in zip(args, widths):
        out += ([" || "] if out else []) + ["TO_CHAR(", arg, ", 'FM%s')" % ("0" * width)]
    return out


def _from_parts_literal(fields, kind, rc, node):
    """The datetime of literal FROMPARTS fields (year, month, day[, hour, minute, second]), or R50 (Msg 289)."""
    try:
        return dt.datetime(*fields)
    except (ValueError, OverflowError, TypeError):
        rc.refuse("R50", node=node, message="Cannot construct data type %s, some of the arguments have values which "
                                            "are not valid." % kind)
        return None


def d11_fromparts(node, rc):
    """D11: DATEFROMPARTS, DATETIMEFROMPARTS, DATETIME2FROMPARTS, SMALLDATETIMEFROMPARTS: literals -> a typed literal;
    otherwise Oracle TO_DATE / TO_TIMESTAMP of the digits (NULL guard), PostgreSQL MAKE_DATE / MAKE_TIMESTAMP."""
    name = tsql_name(node)
    if isinstance(node, exp.DateFromParts):
        args, kind, widths = [node.args.get(k) for k in ("year", "month", "day")], "date", (4, 2, 2)
    elif isinstance(node, exp.TimestampFromParts):
        args = [node.args.get(k) for k in ("year", "month", "day", "hour", "min", "sec", "milli")]
        kind, widths = "datetime", (4, 2, 2, 2, 2, 2, 3)
    elif name == "DATETIME2FROMPARTS" and len(node.expressions) == 8:
        args, kind, widths = list(node.expressions), "datetime2", (4, 2, 2, 2, 2, 2)
    elif name == "SMALLDATETIMEFROMPARTS" and len(node.expressions) == 5:
        args, kind, widths = list(node.expressions), "smalldatetime", (4, 2, 2, 2, 2)
    else:
        return None
    if any(a is None for a in args):
        return None
    digits = {"date": 0, "datetime": 3, "smalldatetime": 0}.get(kind, 0)
    if kind == "datetime2":
        digits = _int_value(args[7])
        if digits is None or not 0 <= digits <= 7:
            rc.refuse("R25", node=node, detail="DATETIME2FROMPARTS needs a precision literal from 0 to 7")
            return None
        args = args[:7]
    if any(isinstance(a, exp.Null) for a in args):
        return _typed_null(kind, digits, rc)
    values = [_int_value(a) for a in args]
    if all(v is not None for v in values):
        when = _from_parts_literal(values[:6], kind, rc, node)
        if when is None:
            return None
        ticks = 0
        if kind == "datetime":
            ticks = values[6] * 10000 if 0 <= values[6] <= 999 else None
        elif kind == "datetime2":
            ticks = values[6] * 10 ** (7 - digits) if 0 <= values[6] < 10 ** digits else None
        moment = Moment(when, ticks, kind != "date") if ticks is not None else None
        if moment is not None and kind in ("datetime", "smalldatetime"):
            moment = fit(moment, kind, 3 if kind == "datetime" else 0)
        if moment is None:
            rc.refuse("R50", node=node, message="Cannot construct data type %s, some of the arguments have values "
                                                "which are not valid." % kind)
            return None
        return literal_for(moment, kind, digits, rc)
    tsql_type = type_text(kind, digits)
    y, mo, d = args[0], args[1], args[2]
    if rc.oracle:
        if kind == "date":
            body = ["TO_DATE(", _digits_text(args, widths), ", 'YYYYMMDD')"]
            return _node(_guarded(args, body), tsql_type, atomic=True, ora="DATE")
        if kind == "smalldatetime":
            body = ["TO_DATE(", _digits_text(args, widths), ", 'YYYYMMDDHH24MI')"]
            return _node(_guarded(args, body), tsql_type, atomic=True, ora="DATE")
        if kind == "datetime":
            body = ["TO_TIMESTAMP(", _digits_text(args[:6], widths), " || '.' || TO_CHAR(", args[6],
                    ", 'FM000'), 'YYYYMMDDHH24MISS.FF3')"]
            # the milliseconds go to the 1/300 s grid (.001 is .000), as the literal path does
            return _node(_guarded(args, o_dt_round(_node(body, atomic=True))), tsql_type, atomic=True,
                         ora="TIMESTAMP")
        if digits:
            body = ["TO_TIMESTAMP(", _digits_text(args[:6], widths), " || '.' || TO_CHAR(", args[6],
                    ", 'FM%s'), 'YYYYMMDDHH24MISS.FF%d')" % ("0" * digits, digits)]
        else:
            body = ["TO_TIMESTAMP(", _digits_text(args[:6], widths), ", 'YYYYMMDDHH24MISS')"]
        return _node(_guarded(args, body), tsql_type, atomic=True, ora="TIMESTAMP")
    if kind == "date":
        return _node(["MAKE_DATE(", y, ", ", mo, ", ", d, ")"], tsql_type, atomic=True)
    h, mi = args[3], args[4]
    if kind == "smalldatetime":
        return _node(["MAKE_TIMESTAMP(", y, ", ", mo, ", ", d, ", ", h, ", ", mi, ", 0)"], tsql_type, atomic=True)
    seconds = [args[5], " + ", args[6], " / 1000.0"] if kind == "datetime" else \
        ([args[5], " + ", args[6], " / %d.0" % 10 ** digits] if digits else [args[5]])
    made = _node(["MAKE_TIMESTAMP(", y, ", ", mo, ", ", d, ", ", h, ", ", mi, ", ", seconds, ")"], atomic=True)
    if kind == "datetime":
        return _node(p_dt_round(made), tsql_type, atomic=True)
    return _node([made], tsql_type, atomic=True)


def d15_text_time_compare(node, rc):
    """D15 (Oracle): a text value compared with a TIME value. SQL Server converts the text to time (Msg 241 for a text
    that is no time: fuzzer seed 1108, ``order_no > @t``); a TIME value on Oracle is its text (D15), so the target
    would compare two texts, with the text rules of T02: R25. A text literal is no case: L01 converts it to time."""
    for side, other in ((node.this, node.expression), (node.expression, node.this)):
        if kind_of(side, rc)[0] != "time" or literal_text(_unwrap(other)) is not None:
            continue
        dtype = rc.type_of(_unwrap(other))
        if dtype is not None and dtype.this in TEXT_TYPES:
            rc.refuse("R25", node=node, detail="a text value compared with a time value on Oracle (SQL Server converts "
                                              "the text to time; Oracle keeps a time value as its text, D15): compare "
                                              "CAST(text AS time) only where the text is a time, or write it in the target SQL")
            return None
    return None


def d15_timefromparts(node, rc):
    """D15: TIMEFROMPARTS(h, m, s, fraction, precision): Oracle has no TIME type (text), PostgreSQL MAKE_TIME."""
    if tsql_name(node) != "TIMEFROMPARTS" or len(node.expressions) != 5:
        return None
    h, m, s, frac, precision = node.expressions
    digits = _int_value(precision)
    if digits is None or not 0 <= digits <= 7:
        rc.refuse("R25", node=node, detail="TIMEFROMPARTS needs a precision literal from 0 to 7")
        return None
    tsql_type = type_text("time", digits)
    if any(isinstance(a, exp.Null) for a in (h, m, s, frac)):
        return _typed_null("time", digits, rc)
    values = [_int_value(a) for a in (h, m, s, frac)]
    if all(v is not None for v in values):
        when = _from_parts_literal([1900, 1, 1] + values[:3], "time", rc, node)
        if when is None:
            return None
        return literal_for(Moment(when, values[3] * 10 ** (7 - digits) if digits else 0, True), "time", digits, rc)
    if rc.oracle:
        body = [_digits_text([h], (2,)), " || ':' || ", _digits_text([m], (2,)), " || ':' || ",
                _digits_text([s], (2,))]
        if digits:
            body += [" || RTRIM(RTRIM('.' || TO_CHAR(", frac, ", 'FM%s'), '0'), '.')" % ("0" * digits)]
        return _node(_guarded([h, m, s, frac], body), tsql_type, atomic=True)
    seconds = [s, " + ", frac, " / %d.0" % 10 ** digits] if digits else [s]
    return _node(["MAKE_TIME(", h, ", ", m, ", ", seconds, ")"], tsql_type, atomic=True)


# -- D12: DATETRUNC ---------------------------------------------------------------------------------------------------------

O_TRUNC = {"year": "YYYY", "quarter": "Q", "month": "MM", "dayofyear": "DD", "day": "DD", "hour": "HH24",
           "minute": "MI", "iso_week": "IW"}
P_TRUNC = {"year": "year", "quarter": "quarter", "month": "month", "dayofyear": "day", "day": "day", "hour": "hour",
           "minute": "minute", "second": "second", "millisecond": "milliseconds", "microsecond": "microseconds",
           "iso_week": "week"}


def d12_datetrunc(node, rc):
    """D12: DATETRUNC(part, x) (SQL Server 2022); week starts on the DATEFIRST day. DATETRUNC of a datetimeoffset
    value is R25 on both targets."""
    part = part_of(node.args.get("unit"))
    x = _value(node.this, rc)
    kind, digits = kind_of(x, rc)
    if _text_read(x, rc, node, "DATETRUNC"):
        return None
    if kind == "datetimeoffset":
        rc.refuse("R25", node=node, detail="DATETRUNC of a datetimeoffset value (SQL Server truncates its local time "
                                           "and keeps its offset). Convert the value to datetime2 first, truncate "
                                           "it, and attach the offset with TODATETIMEOFFSET")
        return None
    if kind is None:
        kind, digits = "datetime2", 7
    if _finer_than(part, DATETRUNC_FINEST.get(kind), kind, digits):
        _refuse_9810(rc, node, part, "datetrunc", kind)
        return None
    tsql_type = type_text(kind, digits)
    datefirst = rc.session.get("datefirst", 7)
    if rc.oracle:
        if part in O_TRUNC:
            return _node(["TRUNC(", x, ", '%s')" % O_TRUNC[part]], tsql_type, atomic=True, ora="DATE")
        if part == "week":
            return _node(["TRUNC(", x, ") - (", o_weekday(x, datefirst), " - 1)"], tsql_type, ora="DATE")
        if part in ("second", "millisecond", "microsecond"):
            k = {"second": 1, "millisecond": 1000, "microsecond": 1000000}[part]
            scaled = ["FLOOR(EXTRACT(SECOND FROM ", _ts(x), "))"] if k == 1 else \
                ["FLOOR(EXTRACT(SECOND FROM ", _ts(x), ") * %d) / %d" % (k, k)]
            return _node(["CAST(TRUNC(", x, ", 'MI') AS TIMESTAMP) + NUMTODSINTERVAL(", scaled, ", 'SECOND')"],
                         tsql_type, ora="TIMESTAMP")
    else:
        if part in P_TRUNC:
            out = _node(["DATE_TRUNC('%s', CAST(" % P_TRUNC[part], x, " AS TIMESTAMP))"], tsql_type, atomic=True)
        elif part == "week":
            out = _node(["DATE_TRUNC('day', CAST(", x, " AS TIMESTAMP)) - (", p_weekday(x, datefirst),
                         " - 1) * INTERVAL '1 day'"], tsql_type)
        else:
            out = None
        if out is not None:
            if kind == "date":
                return _node(["CAST(", out, " AS DATE)"], tsql_type, atomic=True)
            return out
    rc.refuse("R25", node=node, detail="DATETRUNC with the date part %s" % (part or node.args.get("unit")))
    return None


# -- D17: SQL Server text -> date/time on a column (o_strdt / p_strdt) ---------------------------------------------------

T0 = "TIMESTAMP '1900-01-01 00:00:00'"
RAISE_TEXT = "'Conversion failed when converting date and/or time from character string: '"


def o_raise(text, date=False):
    """Oracle: an error of the conversion class (ORA-01722, as SQL Server Msg 241) where SQL Server raises, typed
    TIMESTAMP (``date``: DATE) for a CASE branch; ``text`` holds a column value, so the branch is never folded."""
    return ["TO_DATE(" if date else "TO_TIMESTAMP(", "TO_CHAR(TO_NUMBER(", text, ")), 'YYYY')"]
O_FORMATS = {"iso_t": 'YYYY-MM-DD"T"HH24:MI:SS.FF', "basic": "YYYYMMDD HH24:MI:SS.FF", "ymd": "YYYY-MM-DD HH24:MI:SS.FF",
             "ydm": "YYYY-DD-MM HH24:MI:SS.FF", "mdy4": "MM-DD-YYYY HH24:MI:SS.FF", "dmy4": "DD-MM-YYYY HH24:MI:SS.FF",
             "mdy20": "MM-DD-RR HH24:MI:SS.FF", "mdy19": "MM-DD-RR HH24:MI:SS.FF", "dmy20": "DD-MM-RR HH24:MI:SS.FF",
             "dmy19": "DD-MM-RR HH24:MI:SS.FF", "mon": "Mon DD YYYY HH24:MI:SS.FF",
             "dmon": "DD Mon YYYY HH24:MI:SS.FF", "ymon": "YYYY Mon DD HH24:MI:SS.FF"}
P_YMD = "^([0-9]{4})[-/.]([0-9]{1,2})[-/.]([0-9]{1,2})"
P_N4 = "^([0-9]{1,2})[-/.]([0-9]{1,2})[-/.]([0-9]{4})"
P_N2 = "^([0-9]{1,2})[-/.]([0-9]{1,2})[-/.]([0-9]{2})"
P_NORMS = {"ymd": (P_YMD, "\\1-\\2-\\3"), "ydm": (P_YMD, "\\1-\\3-\\2"), "mdy4": (P_N4, "\\3-\\1-\\2"),
           "dmy4": (P_N4, "\\3-\\2-\\1"), "mdy20": (P_N2, "20\\3-\\1-\\2"), "mdy19": (P_N2, "19\\3-\\1-\\2"),
           "dmy20": (P_N2, "20\\3-\\2-\\1"), "dmy19": (P_N2, "19\\3-\\2-\\1")}


AMPM_PM = "^(.* )?(0?[1-9]|1[01])(:[0-9.:]+)? *[Pp][Mm]$"
AMPM_AM = "^(.* )?12(:[0-9.:]+)? *[Aa][Mm]$"
AMPM_HOUR_ONLY = "^((.* )?[0-9]{1,2}) *([AaPp][Mm])$"
ODD_WIDE = ("(^| )([0-9]{3,}(:[0-9]+){0,2}([.:][0-9]*)? *[AaPp][Mm]|[0-9]{3,}(:[0-9]+){1,2}([.:][0-9]*)?|"
            "[0-9]{1,2}:[0-9]{3,}(:[0-9]+)?([.:][0-9]*)?( *[AaPp][Mm])?|"
            "[0-9]{1,2}:[0-9]{1,2}:[0-9]{3,}([.][0-9]*)?( *[AaPp][Mm])?)$")
ODD_ZULU = "(^| )[0-9]{1,2}:[0-9]{1,2}(:[0-9]{1,2}([.:][0-9]*)?)? *[Zz] *$"
ODD_OFFSET = "[0-9] *[+-][0-9]{1,2}:[0-9]{2} *$"
ODD_OFFSET_SHAPE = ("^ *[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{1,2}:[0-9]{2}(:[0-9]{2}([.][0-9]+)?)? *"
                    "[+-][0-9]{1,2}:[0-9]{2} *$")


def odd_clock_tests(mode):
    """The POSIX regexes of the texts that SQL Server reads and the column parse of ``mode`` does not: datetime and
smalldatetime read a field of 3 or more digits
    ('013:45', '1:045PM', '009PM'); every type reads a Z after a time ('13:45Z'; the ISO T form with a Z is read by
    its own branch, iso_t); date, time and datetime2 read an
    offset after every form with a time ('02/29/2024 13:45 +08:00', '13:45 +08:00'). Such a text that no branch
    reads raises, also for TRY_ (fail closed), except the ISO form with an offset out of range (Msg 241: NULL)."""
    if mode.get("net"):
        return []
    tests = [ODD_ZULU]
    if mode.get("frac") == FRACTION_DIGITS["old"]:
        tests.append(ODD_WIDE)
    else:
        tests.append(ODD_OFFSET)
    return tests


def _odd_branch(s, mode, oracle):
    tests = odd_clock_tests(mode)
    if not tests:
        return None
    if oracle:
        found = ["REGEXP_LIKE(", s, ", '", "|".join("(%s)" % t for t in tests), "')"]
        return ["(", found, " AND NOT REGEXP_LIKE(", s, ", '", ODD_OFFSET_SHAPE, "'))"]
    found = [s, " ~ '", "|".join("(%s)" % t for t in tests), "'"]
    return ["(", found, " AND ", s, " !~ '", ODD_OFFSET_SHAPE, "')"]


def _unmarked(s):
    """The text ``s`` without its AM/PM mark ('1:45PM' is '1:45'): the clock of an AM/PM time (``_clock_re``) read
    on the 24-hour clock of its hour, and ``_ampm_hours`` gives the hours to add. RTRIM of the letters of the mark:
    every text of a branch ends with a digit, the mark or the Z of the ISO T form, which the set leaves."""
    return ["RTRIM(", s, ", 'AaPpMm ')"]


def _ampm_hours(s, oracle):
    """The hours that an AM/PM mark adds to the clock of ``_unmarked`` (as ``_parse_time``): 12 for PM before 12:00,
    -12 for 12 AM, else 0; Oracle an INTERVAL DAY TO SECOND, PostgreSQL an interval."""
    if oracle:
        return ["NUMTODSINTERVAL(CASE WHEN REGEXP_LIKE(", s, ", '", AMPM_PM, "') THEN 12 WHEN REGEXP_LIKE(", s,
                ", '", AMPM_AM, "') THEN -12 ELSE 0 END, 'HOUR')"]
    return ["CASE WHEN ", s, " ~ '", AMPM_PM, "' THEN 12 WHEN ", s, " ~ '", AMPM_AM,
            "' THEN -12 ELSE 0 END * INTERVAL '1 hour'"]


def _milli_dot(s):
    """The text with an 'hh:mi:ss:mmm' fraction written as '.mmm' (':5' is .005; FRACTION_DIGITS)."""
    for width in range(1, MILLI_DIGITS + 1):
        s = ["REGEXP_REPLACE(", s, ", '(:[0-9]{1,2}:[0-9]{1,2}):([0-9]{%d})$', '\\1.%s\\2')" % (
            width, "0" * (MILLI_DIGITS - width))]
    return s


def o_strdt(x, mode, strict, only=None):
    """Oracle pieces: parse a T-SQL text as SQL Server does (mode from ``strdt_mode``; two-digit year cutoff 2049),
    NULL where SQL Server fails (TRY_), or an error where it fails (``strict``, CAST/CONVERT). TIMESTAMP(9): every
    fraction digit is kept (FF reads up to 9), so that the conversion to the type rounds once. ``only``: the regexes
    of the branches to write (the local part of a datetimeoffset text: no AM or PM mark, so no AM/PM hours)."""
    s = ["TRIM(", x, ")"]
    net = mode.get("net")
    sn = _milli_dot(s if net else _unmarked(s))
    default = "" if strict else " DEFAULT NULL ON CONVERSION ERROR"

    def tt(src, fmt, nls=False):
        return ["TO_TIMESTAMP(", src, default, ", '", fmt, "'", (", " + NL) if nls else "", ")"]

    tp = tt(sn, "HH24:MI:SS.FF")
    conv = {kind: tt(sn, fmt, kind in ("mon", "dmon", "ymon")) for kind, fmt in O_FORMATS.items()}
    conv["iso_t"] = tt(["RTRIM(", s, ", 'Z')"], O_FORMATS["iso_t"])
    conv["mon"] = tt(["REPLACE(", sn, ", ',', '')"], O_FORMATS["mon"], True)
    conv["year"] = tt([s, " || '0101'"], "YYYYMMDD")
    conv["time"] = [T0, " + (", tp, " - TRUNC(", tp, "))"]
    raise_ = o_raise([RAISE_TEXT, " || ", s])
    conv["null"] = raise_ if strict else "CAST(NULL AS TIMESTAMP(9))"
    out = ["CASE"]
    if strict or net:
        out += [" WHEN ", x, " IS NULL THEN NULL"]
    out += [" WHEN ", x, " IS NOT NULL AND ", s, " IS NULL THEN ", conv["null"] if net else T0]
    test = ["UPPER(", s, ")"] if net else s
    for rx, kind in _mode_branches(mode):
        if only is None or rx in only:
            out += [" WHEN REGEXP_LIKE(", test, ", '", rx, "') THEN ", conv[kind]]
    odd = _odd_branch(s, mode, True) if only is None else None
    if odd is not None:
        out += [" WHEN ", odd, " THEN ", raise_]
    if strict or net:
        out += [" ELSE ", raise_]
    out += [" END"]
    return out if net or only is not None else ["(", out, " + ", _ampm_hours(s, True), ")"]


OFFSET_SAMPLES = tuple("%s%s%s:%s%s" % (day, sep, hour, minute, rest)
                       for day in ("2024-02-29", "2024-13-45", "0000-00-00", "9999-12-31") for sep in (" ", "T")
                       for hour in ("1", "9", "00", "01", "12", "13", "23", "24", "99")
                       for minute in ("00", "07", "59", "60", "99")
                       for rest in ("", ":00", ":07", ":59", ":60", ":99", ":05.1", ":05.123", ":05.1234567",
                                    ":05.123456789", ":05.1234567891", ":05.123456789012"))


def _offset_branches(mode):
    """The regexes of the parse branches of ``mode`` that read a local part of a datetimeoffset text (the trimmed
    first group of ``OFFSET_FORM``, every shape of ``OFFSET_SAMPLES``); a branch that reads none of them never reads
    such a text."""
    return _offset_branch_set(tuple(rx for rx, _ in _mode_branches(mode)))


_OFFSET_BRANCH_CACHE = {}


def _offset_branch_set(regexes):
    found = _OFFSET_BRANCH_CACHE.get(regexes)
    if found is None:
        found = frozenset(rx for rx in regexes if any(re.search(rx, sample) for sample in OFFSET_SAMPLES))
        _OFFSET_BRANCH_CACHE[regexes] = found
    return found


P_FRACTION = ":[0-9]{1,2}([.][0-9]+)$"


def p_strdt(x, mode, strict, digits=None, pre7=False):
    """PostgreSQL pieces of the same parse (regex guard + REGEXP_REPLACE to ISO + pg_input_is_valid + CAST);
    independent of DateStyle (English month names). PostgreSQL text input rounds a fraction to 6 digits, so the
    fraction is cut off the text and added as a NUMERIC rounded once to ``digits`` (at most 6; 7: rounded to 7 and
    the 7th digit cut, W09; "cut": cut at 6, which keeps the rounding of a later step to 5 digits or fewer exact;
    "grid": the 1/300 s step of datetime, from all the digits; None drops the fraction: a date). ``pre7`` (PARSE:
    .NET reads the text into 100 ns ticks before SQL Server converts the value to its type) rounds the fraction to
    7 digits first."""
    net = mode.get("net")
    s = ["TRIM(", x, ")"] if net else P_TEXT
    sn = _milli_dot(["RTRIM(", s if net else _unmarked(s), ", 'Z')"])  # only the ISO T branch accepts a trailing Z
    sb = ["REGEXP_REPLACE(", sn, ", '(:[0-9]{1,2})[.][0-9]+$', '\\1')"]
    if digits is None:
        frac = None
    else:
        text = ["CAST('0' || COALESCE(SUBSTRING(", sn, " FROM '", P_FRACTION, "'), '') AS NUMERIC)"]
        if pre7:
            text = ["ROUND(", text, ", 7)"]
        if digits == "cut":
            frac = ["TRUNC(", text, ", 6)"]
        elif digits == "grid":
            frac = ["ROUND(", text, " * 300) / 300"]
        elif digits >= 7:
            frac = ["TRUNC(ROUND(", text, ", 7), 6)"]
        else:
            frac = ["ROUND(", text, ", %d)" % digits]

    def plus(value):
        return value if frac is None else [value, " + ", frac, " * INTERVAL '1 second'"]

    def safe(e, kind="timestamp"):
        value = plus(["CAST(", e, " AS TIMESTAMP)"] if kind == "timestamp" else [T0, " + CAST(", e, " AS TIME)"])
        if strict:
            return value
        return ["CASE WHEN pg_input_is_valid(", e, ", '", kind, "') THEN ", value, " END"]

    conv = {kind: safe(["REGEXP_REPLACE(", sb, ", '", rx, "', '", rep, "')"]) for kind, (rx, rep) in P_NORMS.items()}
    # PostgreSQL reads '3 Feb 2024' and '03-Feb-2024', not '3-Feb 2024' (one separator form for the day month year)
    dmon = ["REGEXP_REPLACE(", sb, ", '^([0-9]{1,2})[ -]+([A-Za-z]{3,9})[ ,-]+', '\\1 \\2 ')"]
    conv.update({"iso_t": safe(sb), "basic": safe(sb), "mon": safe(sb), "dmon": safe(dmon),
                 "ymon": safe(sb), "year": ["MAKE_TIMESTAMP(CAST(", s, " AS INT), 1, 1, 0, 0, 0)"]})
    conv["time"] = safe(sb, "time")
    raise_ = ["CAST(", RAISE_TEXT, " || ", s, " AS TIMESTAMP)"]
    conv["null"] = raise_ if strict else "CAST(NULL AS TIMESTAMP)"
    out = ["CASE"]
    if strict or net:
        out += [" WHEN ", x if net else s, " IS NULL THEN NULL"]
    out += [" WHEN ", s, " = '' THEN ", conv["null"] if net else T0]
    test = ["UPPER(", s, ")"] if net else s
    for rx, kind in _mode_branches(mode):
        out += [" WHEN ", test, " ~ '", rx, "' THEN ", conv[kind]]
    odd = _odd_branch(s, mode, False)
    if odd is not None:
        out += [" WHEN ", odd, " THEN ", raise_]
    if strict or net:
        out += [" ELSE ", raise_]
    out += [" END"]
    if net:
        return out
    return ["(SELECT ", out, " + ", _ampm_hours(s, False), " FROM (SELECT REGEXP_REPLACE(TRIM(", x, "), '",
            AMPM_HOUR_ONLY, "', '\\1:00\\3') AS s) AS tsqlx_s)"]


def strdt_node(x, mode, rc, strict, digits=7, offset=False):
    """The parse of text ``x`` as a DateSql (T-SQL datetime2(7), Oracle TIMESTAMP(9)); ``digits`` is the precision
    of the type that the value goes to (PostgreSQL rounds the fraction there, once; a PARSE mode rounds to 7 digits
    first, on Oracle with ``o_round``). ``offset`` (Oracle): a text in the datetimeoffset form is read by its local
    part (``offset_stripped``) with the branches that can read that part (``_offset_branches``), every other text
    with the whole parse; the parse reads its text about 60 times, so the local part is not written into every
    reading (6 x TRY_CAST(s AS time(0)) grew past the size limit)."""
    if rc.oracle:
        pieces = o_strdt(x, mode, strict)
        if offset:
            local = _offset_local(x.copy() if isinstance(x, exp.Expr) else x)
            pieces = ["CASE WHEN REGEXP_LIKE(", x, ", '", OFFSET_FORM, "') THEN ",
                      o_strdt(local, mode, strict, only=_offset_branches(mode)), " ELSE ", pieces, " END"]
        node = _node(pieces, "datetime2(7)", atomic=True, ora="TIMESTAMP")
        if mode.get("net"):
            node = _node(o_round(node, 7), "datetime2(7)", atomic=True, ora="TIMESTAMP")
        return node
    return _node(p_strdt(x, mode, strict, digits, pre7=bool(mode.get("net"))), "datetime2(7)", atomic=True,
                 ora="TIMESTAMP")


def _o_smalldatetime(x, fine=False):
    """Oracle smalldatetime rounding (to the minute; 29.999 s rounds up, as the datetime grid gives 30.000). ``fine``:
    a datetime2 or time value, which SQL Server rounds up only from 30 s (SQL Server 2022 measured: datetime2(3)
    13:45:29.999, datetime2(7) 13:45:29.9999999 and time(3) 13:45:29.999 are 13:45; datetime 13:45:29.999 is 13:46)."""
    return ["TRUNC(CAST(", x, " + NUMTODSINTERVAL(%s, 'SECOND') AS DATE), 'MI')" % ("30" if fine else "30.001")]


def _p_smalldatetime(x, fine=False):
    return ["DATE_TRUNC('minute', ", x, " + INTERVAL '%s second')" % ("30" if fine else "30.001")]


def _o_time_text(x, digits):
    """Oracle text of a TIME value (no TIME type): hh:mi:ss[.fraction without trailing zeros] (D15)."""
    if not digits:
        return ["TO_CHAR(", x, ", 'HH24:MI:SS')"]
    return ["RTRIM(RTRIM(TO_CHAR(", x, ", 'HH24:MI:SS.FF%d'), '0'), '.')" % digits]


def _time_max(digits):
    """The largest time(n) value as a text: 23:59:59.9.. (``digits`` nines)."""
    return "23:59:59" + ("." + "9" * digits if digits else "")


def time_of(x, digits, rc, text=None, net=False):
    """time(n) of a TIMESTAMP value ``x`` as SQL Server converts it: rounded half up to n digits, and a value that
    would round past midnight stays at the largest time(n) value (``time_round``). The clock is moved to 1900-01-01
    first, so that the rounding never passes 9999-12-31. Oracle: the text of D15 (no TIME type); PostgreSQL: a
    TIME. ``text`` (PostgreSQL, the D17 parse of a text column to time(6) or time(7), which rounds the fraction
    itself): the source text; a clock of 23:59:59 with a fraction that rounded to 00:00:00 passed midnight, unless
    (``net``, PARSE) .NET itself carried the text into the next day."""
    if rc.oracle:
        # the clock on 1900-01-01 (TO_CHAR keeps NULL), rounded, and LEAST keeps a value that rounded past midnight
        # at the largest time(n) value (the value is read twice, not eight times)
        clock = _node(["TO_TIMESTAMP(TO_CHAR(", _ts(x), ", '\"1900-01-01 \"HH24:MI:SS.FF9'), "
                       "'YYYY-MM-DD HH24:MI:SS.FF9')"], atomic=True)
        rounded = _node(["LEAST(", o_round(clock, digits), ", TIMESTAMP '1900-01-01 ", _time_max(digits), "')"],
                        atomic=True)
        return _o_time_text(rounded, digits)
    m = min(digits, 6)
    if text is not None:
        value = ["CAST(", x, " AS TIME(%d))" % m]
        carry = [" AND NOT ", text.copy() if isinstance(text, exp.Expr) else text, " ~ '23:59:59[.]9{7}[5-9]'"] \
            if net else []
        return ["CASE WHEN ", text, " ~ '23:59:59[.:][0-9]' AND ", value, " < TIME '00:00:01'", carry, " THEN TIME '",
                _time_max(m), "' ELSE ", value, " END"]
    # TIME(n) rounds half up (TIMESTAMP(n) rounds a tie before 2000-01-01 down) and gives 24:00:00 past midnight;
    # CASE, not LEAST: LEAST ignores a NULL
    value = ["CAST(CAST(", x, " AS TIME) AS TIME(%d))" % m]
    return ["CASE WHEN ", value, " > TIME '", _time_max(m), "' THEN TIME '", _time_max(m), "' ELSE ", value, " END"]


# PostgreSQL: the parse of a text column, read once per row (``d17_column``)
P_PARSED = "tsqlx_p.v"
# PostgreSQL: the text that the parse reads about 50 times (``p_strdt``): trimmed, with the hour of an hour-only AM/PM
# time written as hh:00, once per row (a
# query of 11 conversions went past the size limit, R51)
P_TEXT = "tsqlx_s.s"


def d17_column(node, rc, value, kind, digits, style, safe):
    """D17: CAST/TRY_CAST/CONVERT/TRY_CONVERT of a text value to a date/time type (W10). A time of day with AM or
    PM is read as the literal grammar reads it; on PostgreSQL the carry check of time(6) and time(7) reads 11:59:59 PM
    as 23:59:59. Oracle tests the range of datetime and smalldatetime with one BETWEEN (the same bounds at the 9
    digits of the parse), so that the parse, which Oracle writes at each reading, is read once less. The window of
    datetime and smalldatetime is the one of the target finalizer."""
    from . import tsql_expr
    style_value = _style_value(style)
    if style_value in (130, 131):
        rc.refuse("R39", node=node)
        return None
    if style is not None and (style_value is None or style_value not in PARSE_STYLES):
        rc.refuse("R25", node=node, detail="CONVERT style %s of a text to a date type" % (style_value or style.sql()))
        return None
    net = node.meta_get("tsql_net_order")
    dateformat = node.meta_get("tsql_dateformat") or rc.session.get("dateformat", "mdy")
    if net:
        mode = {"net": True, "order": net, "kind": kind}
    elif unmeasured_dateformat(dateformat, style_value, kind, rc, node):
        return None
    else:
        mode = strdt_mode("datetime" if kind == "smalldatetime" else kind, style_value, dateformat)
    rc.warn("W10", rule="D17")
    strict = not safe
    offset = not net and kind in OFFSET_KINDS and style_value is None
    if offset and rc.postgres:
        value = _offset_local(value)
    if net:
        # PARSE: .NET rounds to 7 digits first (pre7); a date keeps the carry of that rounding into the next day,
        # datetime and smalldatetime go to the 1/300 s grid once from it
        p_digits = {"date": 7, "datetime": "grid", "smalldatetime": "grid"}.get(kind, digits)
    else:
        p_digits = {"date": None, "datetime": 3, "smalldatetime": 3}.get(kind, digits)
    if rc.postgres and p_digits == 7 and kind != "date":
        rc.warn("W09", rule="D17")
    if kind == "time" and digits <= 5:
        p_digits = "cut"  # time_of rounds the clock (exact to 5 digits) and keeps a value before midnight
    parsed = strdt_node(value, mode, rc, strict, p_digits, offset=offset and rc.oracle)
    tsql_type = type_text(kind, digits)
    if rc.oracle and kind == "date":
        return _node(["TRUNC(", parsed, ")"], tsql_type, atomic=True, ora="DATE")
    if rc.oracle and kind == "datetime2":
        return _node(ts_round(parsed, digits, rc), tsql_type, atomic=True, ora="TIMESTAMP")
    if rc.postgres and kind == "date" and not net:
        return _node(["CAST(", parsed, " AS DATE)"], tsql_type, atomic=True)
    # the forms below read the parse more than once: PostgreSQL reads it once per row in a scalar subquery
    p = P_PARSED if rc.postgres else parsed
    raised = [RAISE_TEXT, " || TRIM(", value.copy(), ")"]
    raise_ = ([" WHEN ", p, " IS NOT NULL THEN "] + (o_raise(raised, kind == "smalldatetime") if rc.oracle else
                                                     ["CAST(", raised, " AS TIMESTAMP)"])) if strict else []
    if kind == "date":
        out = ["CAST(", p, " AS DATE)"]
    elif kind == "datetime2":
        # PostgreSQL keeps year 10000: a value that rounded past 9999-12-31 23:59:59 stays at the largest value, as
        # SQL Server keeps it
        out = ["CASE WHEN ", p, " > TIMESTAMP '9999-12-31 23:59:59.999999' THEN TIMESTAMP '9999-12-31 ",
               _time_max(min(digits, 6)), "' ELSE CAST(", p, " AS TIMESTAMP(%d)) END" % min(digits, 6)]
    elif kind == "datetime":
        # a value whose grid step passes 9999-12-31 23:59:59 is out of the datetime range (Msg 242): NULL / raise
        grid = o_dt_round(p) if rc.oracle else p_dt_round(p)
        within = tsql_expr.finalize(p, tsql_expr.build_type(kind), rc, safe=safe, family="text")
        out = ["CASE WHEN ", within, " THEN ", grid, raise_, " END"]
    elif kind == "smalldatetime" and net:
        # SqlDateTime (the grid) then the minute; outside the range after the rounding: Msg 6521, also TRY_PARSE
        grid = _node(o_dt_round(p) if rc.oracle else p_dt_round(p), "datetime", atomic=True, ora="TIMESTAMP")
        rounded = _node(_o_smalldatetime(grid) if rc.oracle else _p_smalldatetime(grid), tsql_type, atomic=True,
                        ora="DATE")
        text = _q(SMALL_RANGE_TEXT.split("'%s'")[0] + "'")
        raised = [text, " || TRIM(", value.copy(), ") || ", _q("'")]
        out_of_range = o_raise(raised, date=True) if rc.oracle else ["CAST(", raised, " AS TIMESTAMP)"]
        # the range is tested on the parse before the rounding (the grid step reaches 30.000 s from 29.9983333.. s),
        # so that the rounding never passes 9999-12-31 (Oracle would raise ORA-01841 there, not a conversion error)
        up = "29.998333334" if rc.oracle else "29.998334"
        out = ["CASE WHEN ", p, " IS NULL THEN NULL WHEN ", p, " >= TIMESTAMP '1899-12-31 23:59:%s' AND " % up, p,
               " < TIMESTAMP '2079-06-06 23:59:%s' THEN " % up, rounded, " ELSE ", out_of_range, " END"]
    elif kind == "smalldatetime":
        # the text goes to the datetime grid (3 digits here), then to the minute, then the range is checked: from
        # 23:59:29.999 it rounds up (the facts of tsql_facts; 2079-06-06 23:59:29.999 raised Msg 242 and passed here)
        rounded = _o_smalldatetime(p) if rc.oracle else _p_smalldatetime(p)
        within = tsql_expr.finalize(p, tsql_expr.build_type(kind), rc, safe=safe, family="text")
        out = ["CASE WHEN ", within, " THEN ", rounded, raise_, " END"]
    else:
        text = None
        if rc.postgres and digits >= 6:
            text = ["TRIM(", value.copy(), ")"] if net else \
                ["REGEXP_REPLACE(TRIM(", value.copy(), "), '11(:59:59[.:][0-9]+) *[Pp][Mm]$', '23\\1')"]
        out = time_of(p, digits, rc, text, net=bool(net))
    ora = {"datetime": "TIMESTAMP", "smalldatetime": "DATE", "datetime2": "TIMESTAMP", "date": "DATE"}.get(kind)
    if rc.postgres:
        if net:
            # .NET raises (Msg 6521) for a text that rounds past 9999-12-31 23:59:59.9999999; PostgreSQL would keep
            # year 10000 an error of the overflow class (the .NET ArgumentOutOfRangeException of Msg 6521, as Oracle
            # ORA-01841 there): an int cast of a number above the int range, typed as the other branch
            big = ["CAST(LENGTH(TRIM(", value.copy(), ")) * 3000000000 AS INT)"]
            if kind == "date":
                past = ["CAST(", p, " AS DATE) + ", big]
            elif kind == "time":
                past = ["CAST(", p, " AS TIME) + ", big, " * INTERVAL '0 second'"]
            else:
                past = [p, " + ", big, " * INTERVAL '0 second'"]
            out = ["CASE WHEN ", p, " >= TIMESTAMP '10000-01-01 00:00:00' THEN ", past, " ELSE ", out, " END"]
        out = ["(SELECT ", out, " FROM (SELECT ", parsed, " AS v) AS tsqlx_p)"]
    return _node(out, tsql_type, atomic=True, ora=ora)


# -- D13, D14, D15, D21, D22: conversions between types --------------------------------------------------------------

def classify_cast(node, rc):
    """The rule id that owns a Cast / TryCast / Convert, with (value, kind, digits, style, safe), or None. A
    datetimeoffset conversion outside the scope of D22 (``dto_scope``: a text column or expression to
    datetimeoffset) is refused here (R25), before any rule lowers it."""
    value, dtype, style, safe = _cast_parts(node)
    if not isinstance(dtype, exp.DataType) or value is None:
        return None
    kind, digits = _target_kind(dtype)
    src = _unwrap(value)
    skind = kind_of(src, rc)[0]
    stype = rc.type_of(src)
    facts = (value, kind, digits, style, safe)
    if kind is None:
        if dtype.this in (T.FLOAT, T.DOUBLE) and skind in ("datetime", "smalldatetime"):
            return "D21", facts
        return None
    if kind == "datetimeoffset" or skind == "datetimeoffset":
        cut = dto_scope(src, kind, skind, rc)
        if cut is not None:
            rc.refuse("R25", node=node, detail=cut)
            return None
        return "D22", facts
    if str_literal(src) and not (kind in ("datetime", "smalldatetime", "datetime2") and _time_value_text(src, rc)):
        return None
    if stype is not None and stype.this in TEXT_TYPES:
        return "D17", facts
    if _number(src) is not None or (stype is not None and stype.this in NUMERIC_TYPES):
        return ("D21", facts) if kind in ("datetime", "smalldatetime") else None
    if skind == "time" and kind != "time":
        # time to datetime, smalldatetime and datetime2: 1900-01-01 and the time (D14); time to date raises Msg 529
        return ("D14", facts) if kind in ("datetime", "smalldatetime", "datetime2") else None
    return {"date": "D13", "time": "D15"}.get(kind, "D14"), facts


def _cast_rule(rid):
    """The P9 rule of the D rule ``rid`` for the casts that ``classify_cast`` gives it: the date lowering of a cast
    that the conversion owner left to the D rules (``tsql_convert.RECIPE_DATE``), built inside the owner scope "date"
   ."""
    def rule(node, rc):
        found = classify_cast(node, rc)
        if found is None or found[0] != rid:
            return None
        with tsql_owner.owner_scope("date"):
            return CAST_BUILDERS[rid](node, rc, *found[1])

    rule.__name__ = "%s_cast" % rid.lower()
    return rule


def _d13(node, rc, value, kind, digits, style, safe):
    """D13: CAST(x AS DATE) of a date/time value: Oracle DATE keeps the time, so TRUNC(x)."""
    x = _value(value, rc)
    if rc.oracle:
        return _node(["TRUNC(", x, ")"], "date", atomic=True, ora="DATE")
    return _node(["CAST(", x, " AS DATE)"], "date", atomic=True)


def _time_1900(x, rc):
    """The TIMESTAMP of the time value ``x`` on 1900-01-01, as SQL Server converts a time to datetime, smalldatetime
    and datetime2 (SQL Server 2022 measured by the write matrix: CAST('13:45:10' AS time) into datetime is 1900-01-01
    13:45:10). Oracle: from the D15 text hh:mi:ss[.fraction] (no TIME type); PostgreSQL: DATE + TIME."""
    if rc.oracle:
        return _node(["CASE WHEN ", x, " IS NOT NULL THEN TO_TIMESTAMP('1900-01-01 ' || SUBSTR(", x, ", 1, 8) || '.' || "
                      "RPAD(NVL(SUBSTR(", x, ", 10), '0'), 9, '0'), 'YYYY-MM-DD HH24:MI:SS.FF9') END"], "datetime2(7)",
                     atomic=True, ora="TIMESTAMP")
    return _node(["(DATE '1900-01-01' + ", x, ")"], "datetime2(6)", atomic=True, ora="TIMESTAMP")


def _pg_tick_moment(moment):
    """The moment of the 1/300 s tick nearest to ``moment`` (100 ns ticks), at a whole microsecond, or None past the
    last second (the PostgreSQL literal keeps 6 digits: the cut of a 7th digit moved a value near a tick midpoint to
    the other tick, measured : CAST(CAST('2024-02-29 13:45:10.9983334' AS datetime2(7)) AS datetime) is
    13:45:11 on SQL Server, the cut literal .998333 gave 13:45:10.997). With a 7th digit that is not 0 no value is a
    midpoint."""
    tick = (moment.ticks * 3 + 50000) // 100000
    if tick >= 300:
        return _plus_seconds(moment._replace(ticks=0), 1)
    return moment._replace(ticks=(tick * 10000 + 1) // 3 * 10)


def _d14(node, rc, value, kind, digits, style, safe):
    """D14: CAST to datetime (1/300 s grid), datetime2(n), smalldatetime (minute rounding); a time value is the time
    on 1900-01-01 first (``_time_1900``). A datetime2 literal with more digits than n is the literal of its value
    rounded half up to n digits. datetime and smalldatetime: the grid
    rounding inside the range of the target finalizer. A PostgreSQL
    datetime2 literal with a 7th digit to datetime takes the 1/300 s tick of its full value (``_pg_tick_moment``)."""
    x = _value(value, rc)
    full = x.meta_get("tsql_moment") if isinstance(x, exp.Expression) else None
    if rc.postgres and kind == "datetime" and full is not None and full.ticks % 10:
        ticked = _pg_tick_moment(full)
        if ticked is not None:
            x = literal_for(ticked, "datetime2", 6, rc)
    skind, sdigits = _precise(x, rc)  # a PostgreSQL timestamp value: its stored digits, never the grid
    fine = kind_of(x, rc)[0] in ("datetime2", "time")  # the declared T-SQL kind (a PostgreSQL timestamp is datetime)
    if skind == "time":
        x = _time_1900(x, rc)
    tsql_type = type_text(kind, digits)
    fraction = skind in ("datetime2", "time") and sdigits > 0 or (rc.oracle and skind is None
                                                                  and ora_storage(x, rc) == "TIMESTAMP")
    if kind == "datetime":
        if fraction:
            rounded = o_dt_round(x) if rc.oracle else p_dt_round(x)
        else:
            rounded = ["CAST(", x, " AS TIMESTAMP(3))"]
        return _node(_grid_final(node, value, x, kind, skind, rc, safe, rounded), tsql_type, atomic=True,
                     ora="TIMESTAMP")
    if kind == "smalldatetime":
        rounded = _o_smalldatetime(x, fine) if rc.oracle else _p_smalldatetime(x, fine)
        return _node(_grid_final(node, value, x, kind, skind, rc, safe, rounded), tsql_type, atomic=True,
                     ora="DATE")
    full = x.meta_get("tsql_moment") if isinstance(x, exp.Expression) else None
    if full is not None and kind == "datetime2" and skind == "datetime2" and sdigits is not None and digits < sdigits:
        return literal_for(round_digits(full, digits) or _largest(digits), "datetime2", digits, rc)
    if rc.postgres and digits == 7 and skind == "datetime2" and sdigits == 7:
        rc.warn("W09", rule="D14")
    if skind == "datetime" and digits > 3:
        exact = dt_exact(x, rc, digits)
        if exact is not None:
            if rc.postgres and digits == 7:
                rc.warn("W09", rule="D14")
            x, skind, sdigits = exact, "datetime2", 9
    if rc.oracle:
        return _node(o_timestamp(x, digits, skind, sdigits, rc), tsql_type, atomic=True, ora="TIMESTAMP")
    if skind in ("datetime2", "time", "datetimeoffset") and sdigits is not None and sdigits > digits < 6:
        return _node(ts_round(x, digits, rc), tsql_type, atomic=True, ora="TIMESTAMP")
    return _node(["CAST(", x, " AS TIMESTAMP(%d))" % min(digits, 6)], tsql_type, atomic=True, ora="TIMESTAMP")


def _grid_final(node, value, x, kind, skind, rc, safe, rounded):
    """D14: the grid rounding ``rounded`` of the date value ``x`` (of the D14 kind ``skind``) inside the range of
    datetime or smalldatetime of the target finalizer (``tsql_expr.finalize``, ``grid_guard``: round, then check;
    Msg 242, TRY: NULL); ``rounded`` itself for a source without a range (time, datetime, smalldatetime into
    datetime, a value of unknown kind) and for a value that the edge pass guarded already (policy E3:
    ``tsql_edges.range_guard`` of a result edge or an assignment)."""
    from . import tsql_edges
    from . import tsql_expr
    family = skind if skind in ("date", "datetime2", "datetime", "smalldatetime") else None
    if family is None:
        return rounded
    to = tsql_expr.build_type(kind)
    context = tsql_edges.implicit_context(node) or ("assign" if node.meta_get("tsql_cast_src") == "assign" else None)
    stype = tsql_edges.cast_source_type(node) or tsql_expr.sql_type(value)
    if tsql_edges.needs_guard(stype, to, context):
        return rounded
    guarded = tsql_expr.finalize(x, to, rc, safe=safe, family=family, rounded=rounded)
    return guarded if guarded is not None else rounded


def _d15(node, rc, value, kind, digits, style, safe):
    """D15: CAST(x AS TIME): Oracle has no TIME type (text); PostgreSQL CAST(x AS TIME)."""
    x = _value(value, rc)
    skind = kind_of(x, rc)[0]
    if skind == "time":
        return None
    if skind == "datetime" and digits > 3:
        exact = dt_exact(x, rc, digits)
        if exact is not None and rc.postgres and digits == 7:
            rc.warn("W09", rule="D15")
        x = exact or x
    return _node(time_of(_ts_if_date(x, rc), digits, rc), type_text("time", digits), atomic=True)


def _d21(node, rc, value, kind, digits, style, safe):
    """D21: CAST(datetime AS FLOAT) (days since 1900-01-01) and CAST(number AS DATETIME). On Oracle the day count
    of a DATE is ``x - DATE '1900-01-01'``; a value whose storage is not known to be DATE (a derived column of a union
    of a date and a datetime is a TIMESTAMP(3): ``-`` gives an INTERVAL there, ORA-00932) takes the form that reads
    both storages. A number to datetime or smalldatetime goes through the target finalizer: the day number rounded
    half away from zero to a whole tick of 1/300 s or a whole minute
    (``tsql_facts.DAY_TIES``, measured), the range check of that count (Msg 8115; TRY: NULL), then the datetime of
    the count (``units_moment``); a literal folds through the facts model (``days_moment``)."""
    if kind is None:
        x = _value(value, rc)
        if rc.oracle:
            if ora_storage(x, rc, only_known=True) == "DATE":
                return _node(["CAST(", x, " - DATE '1900-01-01' AS BINARY_DOUBLE)"], "float", atomic=True)
            return _node(["CAST((CAST(", x, " AS DATE) - DATE '1900-01-01') + (EXTRACT(SECOND FROM ", _ts(x),
                          ") - FLOOR(EXTRACT(SECOND FROM ", _ts(x), "))) / 86400 AS BINARY_DOUBLE)"], "float",
                         atomic=True)
        return _node(["CAST(EXTRACT(EPOCH FROM ", x, " - ", T0, ") / 86400 AS DOUBLE PRECISION)"], "float",
                     atomic=True)
    from . import tsql_expr
    final = tsql_expr.finalize(value, tsql_expr.build_type(kind), rc, safe=safe, node=node)
    if final is None:
        rc.refuse("R25", node=node, detail="CAST(%s AS %s): the number type of the day number is unknown here, and "
                  "SQL Server rounds it to the grid of %s by its type" % (value.sql(dialect="tsql")[:60], kind, kind))
    return final


def days_moment(days, kind):
    """The moment of a day number ``days`` (a Fraction on the grid of ``kind``: ``tsql_facts.convert``) for
    ``literal_for``: the day is FLOOR(days) and the time the rest (-0.5 is 1899-12-31 12:00); a datetime tick is shown
    with 3 digits (.000, .003, .007: ``datetime_grid``)."""
    units = tsql_facts.GRID_UNITS[kind]
    day, rest = divmod(int(days * units), units)
    base = dt.datetime(1900, 1, 1) + dt.timedelta(days=day)
    if kind == "smalldatetime":
        return Moment(base + dt.timedelta(minutes=rest), 0, True)
    seconds, millis = divmod((rest * 1000 + 150) // 300, 1000)
    return Moment(base + dt.timedelta(seconds=seconds), millis * 10000, True)


def _day_storage(kind, rc):
    return "DATE" if rc.oracle and kind == "smalldatetime" else "TIMESTAMP"


def typed_day_null(kind, rc):
    """The NULL of a datetime or smalldatetime result (TRY_CAST of a day number outside the range)."""
    storage = _day_storage(kind, rc)
    return _node(["CAST(NULL AS ", storage if storage == "DATE" else "TIMESTAMP(3)", ")"], kind, atomic=True,
                 ora=storage)


def units_moment(count, kind, rc):
    """The datetime (``TIMESTAMP(3)`` on the 1/300 s grid, shown as .000, .003, .007) or the smalldatetime of a whole
    ``count`` of ticks or minutes since 1900-01-01 (an exact NUMERIC / NUMBER integer; the target finalizer
    ``tsql_expr.finalize`` of D21 checked its range): the whole days and the rest apart, the rest in whole
    milliseconds (a tick is 10/3 ms, never a tie), so that no CAST rounds a fraction."""
    if kind == "smalldatetime":
        if rc.oracle:
            return _node(["CAST(", T0, " + NUMTODSINTERVAL(", count, ", 'MINUTE') AS DATE)"], kind, atomic=True,
                         ora="DATE")
        return _node(["(", T0, " + ", count, " * INTERVAL '1 minute')"], kind, atomic=True, ora="TIMESTAMP")
    if rc.oracle:
        return _node(["CAST(", T0, " + NUMTODSINTERVAL(TRUNC(", count, " / 25920000), 'DAY') + NUMTODSINTERVAL("
                      "ROUND(MOD(", count, ", 25920000) / 300, 3), 'SECOND') AS TIMESTAMP(3))"], kind, atomic=True,
                     ora="TIMESTAMP")
    return _node(["CAST(", T0, " + DIV(", count, ", 25920000) * INTERVAL '1 day' + ROUND(MOD(", count,
                  ", 25920000) * 10 / 3.0) * INTERVAL '1 millisecond' AS TIMESTAMP(3))"], kind, atomic=True,
                 ora="TIMESTAMP")


def overflow_moment(value, kind, rc):
    """A run-time error of the overflow class (SQL Server Msg 8115) typed as a datetime or smalldatetime of the
    target: 1900-01-01 plus the overflow of ``tsql_expr.raise_overflow`` days (NULL for a NULL value)."""
    from . import tsql_expr
    raised = tsql_expr.raise_overflow(value, rc)
    if rc.oracle and kind == "smalldatetime":
        return _node(["(DATE '1900-01-01' + ", raised, ")"], kind, atomic=True, ora="DATE")
    if rc.oracle:
        return _node(["CAST(", T0, " + NUMTODSINTERVAL(", raised, ", 'DAY') AS TIMESTAMP(3))"], kind, atomic=True,
                     ora="TIMESTAMP")
    return _node(["(", T0, " + ", raised, " * INTERVAL '1 day')"], kind, atomic=True, ora="TIMESTAMP")


def day_node(value, kind, rc):
    """The datetime or smalldatetime result ``value`` (a CASE of the target finalizer) as a date node of ``kind``."""
    return _node([value], kind, atomic=True, ora=_day_storage(kind, rc))


GRID_GUARDS = {
    ("datetime", "date"): ("DATE '1753-01-01'", None, None),
    ("datetime", "datetime2"): (("1752-12-31 23:59:59.998333334", "1752-12-31 23:59:59.998334"),
                                ("9999-12-31 23:59:59.998333334", "9999-12-31 23:59:59.998334"),
                                "9999-12-31 23:59:59.997"),
    ("datetime", "datetimeoffset"): (("1752-12-31 23:59:59.998333334", "1752-12-31 23:59:59.998334"),
                                     ("9999-12-31 23:59:59.9983334", "9999-12-31 23:59:59.998334"), None),
    ("datetime", "text"): ("1753-01-01 00:00:00", ("9999-12-31 23:59:59.998333299", "9999-12-31 23:59:59.9983333"),
                           None),
    ("smalldatetime", "date"): ("DATE '1900-01-01'", "DATE '2079-06-07'", None),
    ("smalldatetime", "datetime2"): ("1899-12-31 23:59:30", "2079-06-06 23:59:30", None),
    ("smalldatetime", "datetimeoffset"): ("1899-12-31 23:59:30", "2079-06-06 23:59:30", None),
    ("smalldatetime", "datetime"): ("1899-12-31 23:59:29.999", "2079-06-06 23:59:29.999", None),
    ("smalldatetime", "text"): ("1899-12-31 23:59:29.999", ("2079-06-06 23:59:29.998999999",
                                                           "2079-06-06 23:59:29.999"), None),
}


def _grid_bound(bound, rc):
    if isinstance(bound, tuple):
        bound = bound[0] if rc.oracle else bound[1]
    return bound if " '" in bound else "TIMESTAMP '%s'" % bound


def grid_guard(x, kind, family, rc, safe, rounded=None, raised=None):
    """The range of datetime and smalldatetime for a value of a date or text family, from the facts of ``tsql_facts`` (the
"check_order",
    "min", "max" and "error" rows of the pair): SQL Server rounds a datetime2, date, datetime or datetimeoffset value
    to the grid and then checks the range (Msg 242), so each bound (``GRID_GUARDS``) is the least value that rounds
    into the range: '1752-12-31 23:59:59.9983334' is 1753-01-01 00:00:00.000, 23:59:30 rounds up to the next minute
    (datetime: from 29.999, its grid value 30.000); a datetime2 that rounds past 9999-12-31 23:59:59.997 is .997
    (clamped), a datetimeoffset raises. ``rounded`` is the rounding of the D rule (pieces of ``x``): ``CASE WHEN x <
    low THEN <error> WHEN x >= high THEN <.997 or error> ELSE <rounded> END`` (TRY: NULL for the error). A text
    (D17: the parse ``x``) is checked before it is rounded at the lower bound (the facts): the condition of its
    window, ``x BETWEEN low AND high`` (Oracle) or ``x >= low AND x < high``, for the caller's CASE; ``raised`` is
    not used there. None for a pair without a range (time, datetime and smalldatetime into datetime)."""
    rule = GRID_GUARDS.get((kind, family))
    if rule is None:
        return None
    low, high, top = rule
    if family == "text":
        if rc.oracle:
            return [x, " BETWEEN ", _grid_bound(low, rc), " AND ", _grid_bound(high, rc)]
        return [x, " >= ", _grid_bound(low, rc), " AND ", x, " < ", _grid_bound(high, rc)]
    date = kind == "smalldatetime" and rc.oracle
    if safe:
        bad = "CAST(NULL AS %s)" % ("DATE" if date else "TIMESTAMP")
    elif raised is not None:
        bad = raised
    else:
        text = [_q("The conversion of a %s data type to a %s data type resulted in an out-of-range value: "
                   % (family, kind)), " || TO_CHAR(", x, ", 'YYYY-MM-DD')"]
        bad = o_raise(text, date) if rc.oracle else \
            ["CAST(", text, " || SUBSTR('x', 1, 0 * PG_BACKEND_PID()) AS TIMESTAMP)"]
    pieces = ["CASE WHEN ", x, " < ", _grid_bound(low, rc), " THEN ", bad]
    if high is not None:
        pieces += [" WHEN ", x, " >= ", _grid_bound(high, rc), " THEN ", ("TIMESTAMP '%s'" % top) if top else bad]
    return pieces + [" ELSE ", rounded if rounded is not None else x, " END"]


def _d17(node, rc, value, kind, digits, style, safe):
    return d17_column(node, rc, value, kind, digits, style, safe)


# -- D22: time zones and datetimeoffset ---------------------------------------------------------------------------------

# Windows time zone names (T-SQL AT TIME ZONE) -> IANA names (Oracle and PostgreSQL). A fixed list (spec U21).
WINDOWS_ZONES = {
    "utc": "UTC", "coordinated universal time": "UTC", "gmt standard time": "Europe/London",
    "greenwich standard time": "Atlantic/Reykjavik", "w. europe standard time": "Europe/Berlin",
    "romance standard time": "Europe/Paris", "central europe standard time": "Europe/Budapest",
    "singapore standard time": "Asia/Singapore", "malay peninsula standard time": "Asia/Kuala_Lumpur",
    "se asia standard time": "Asia/Bangkok", "china standard time": "Asia/Shanghai",
    "taipei standard time": "Asia/Taipei", "tokyo standard time": "Asia/Tokyo", "korea standard time": "Asia/Seoul",
    "india standard time": "Asia/Kolkata", "arabian standard time": "Asia/Dubai",
    "aus eastern standard time": "Australia/Sydney", "w. australia standard time": "Australia/Perth",
    "new zealand standard time": "Pacific/Auckland", "eastern standard time": "America/New_York",
    "central standard time": "America/Chicago", "mountain standard time": "America/Denver",
    "pacific standard time": "America/Los_Angeles", "hawaiian standard time": "Pacific/Honolulu",
}
OFFSET_TEXT = re.compile(r"[+-](0[0-9]|1[0-4]):[0-5][0-9]")


def _offset_text(delta):
    """PostgreSQL text '+hh:mm' of an offset interval."""
    return ["CASE WHEN ", delta, " < INTERVAL '0' THEN '-' || TO_CHAR(-(", delta, "), 'HH24:MI') ELSE '+' || "
            "TO_CHAR(", delta, ", 'HH24:MI') END"]


def _dto(x, rc, zone=None, offset=None, convert=False):
    """A datetimeoffset value: ``x`` attached to a zone or a fixed offset, or (``convert``) the datetimeoffset ``x``
    moved to a zone. Oracle TIMESTAMP WITH TIME ZONE; PostgreSQL timestamptz with the wall and delta forms (W26)."""
    kind, digits = kind_of(x, rc)
    # the digits of the value (SQL Server 2022 measured: TODATETIMEOFFSET and AT TIME ZONE of a smalldatetime are
    # datetimeoffset(0), of a date datetimeoffset(7))
    tsql_type = type_text("datetimeoffset", OFFSET_DIGITS.get(kind, digits) if kind is not None else 7)
    if rc.oracle:
        if convert:
            return _node([x, " AT TIME ZONE '%s'" % zone], tsql_type, ora="TSTZ")
        # CAST AS TIMESTAMP keeps 6 digits: a value of 7 digits (datetime2(7), the exact fraction of a datetime)
        # keeps them in TIMESTAMP(9)
        precise = "(9)" if kind in ("datetime2", "datetimeoffset") and digits is not None and digits > 6 else ""
        return _node(["FROM_TZ(CAST(", x, " AS TIMESTAMP%s), '%s')" % (precise, zone or offset)], tsql_type,
                     atomic=True, ora="TSTZ")
    rc.warn("W26", rule="D22")
    if convert:
        wall = _instant(_node(["(", x, ") AT TIME ZONE '%s'" % zone], "datetime2(6)", atomic=True, ora="TIMESTAMP"))
        utc = _instant(_node(["(", x, ") AT TIME ZONE 'UTC'"], "datetime2(6)", atomic=True, ora="TIMESTAMP"))
        return _instant(_node([x], tsql_type, atomic=True, ora="TSTZ",
                              forms={"wall": [wall], "delta": ["(", wall, ") - (", utc, ")"]}))
    if offset is not None:
        return _node([x, " AT TIME ZONE INTERVAL '%s'" % offset], tsql_type, ora="TSTZ",
                     forms={"wall": [x], "delta": ["INTERVAL '%s'" % offset]})
    return _node([x, " AT TIME ZONE '%s'" % zone], tsql_type, ora="TSTZ",
                 forms={"wall": [x], "delta": [x, " - ((", x, " AT TIME ZONE '%s') AT TIME ZONE 'UTC')" % zone]})


def _shown(node, rc):
    """The text that SQL Server shows for a datetimeoffset output column (yyyy-mm-dd hh:mi:ss[.f]+hh:mm)."""
    if rc.oracle:
        text = _node(["TO_CHAR(", node, ", 'YYYY-MM-DD HH24:MI:SS') || RTRIM(RTRIM(TO_CHAR(", node,
                      ", '.FF7'), '0'), '.') || TO_CHAR(", node, ", 'TZH:TZM')"], "nvarchar(40)", atomic=True)
        text.meta["tsql_dto_text"] = True
        return text
    wall, delta = _form(node, "wall"), _form(node, "delta")
    text = _node(["TO_CHAR(", wall, ", 'YYYY-MM-DD HH24:MI:SS') || RTRIM(RTRIM(TO_CHAR(", wall,
                  ", '.US'), '0'), '.') || ", _offset_text(delta)], "nvarchar(40)", atomic=True)
    text.meta["tsql_dto_text"] = True
    return text


def _finish_dto(node, new, rc):
    return _shown(new, rc) if _projected(node) else new


DTO_OUTPUTS = (exp.Paren, exp.Case, exp.If, exp.Coalesce, exp.Nullif, exp.Max, exp.Min, exp.AnyValue, exp.Window)


def _result_column(node):
    """True when ``node`` is an output column of the result of the statement (``_projected`` in the SELECT of the
    statement or of a branch of its set operation; not a derived table, a CTE, a subquery or an INSERT source)."""
    if not _projected(node):
        return False
    query = node.parent.parent if isinstance(node.parent, exp.Alias) else node.parent
    while isinstance(query.parent, (exp.SetOperation, exp.Paren)):
        query = query.parent
    return query.parent is None


ORACLE_DTO_OUTPUT = ("a CASE, IIF, COALESCE, ISNULL, NULLIF, MIN, MAX or window value of datetimeoffset values, or a "
                     "datetimeoffset of a VALUES table, in an output column is not supported on Oracle: its "
                     "TIMESTAMP WITH TIME ZONE shows no offset, and "
                     "SQL Server shows the offset of the value. Convert it to a text with CONVERT(varchar(40), .., "
                     "127), or to datetime2.")


def _unshown_dto(value, rc):
    """True when ``value`` (an output column, or an item that an output column reads) is a datetimeoffset value that no
    D22 rule showed and that has no wall and delta forms on PostgreSQL (a CASE, IIF, COALESCE, ISNULL, NULLIF, MIN,
    MAX or window value of datetimeoffset values); on Oracle every such value of ``DTO_OUTPUTS`` (fail closed: a
    client shows no offset), and on both targets a D22 value that no SELECT showed (a VALUES table holds its TIMESTAMP WITH TIME ZONE, and SELECT x FROM (VALUES (..)) t(x) showed it
    without the offset; a derived table and a CTE show it, ``_finish_dto``, measured: PostgreSQL
    showed the VALUES value '2024-01-01 01:00:00.123456 +08:00' as 2023-12-31 17:00:00.123456+00:00)."""
    if kind_of(value, rc)[0] != "datetimeoffset":
        return False
    inner = value
    while isinstance(inner, exp.Paren):
        inner = inner.this
    if isinstance(inner, DateSql):
        return not inner.meta.get("tsql_dto_text")
    if rc.oracle:
        return isinstance(inner, DTO_OUTPUTS)
    return _form(inner, "wall") is None or _form(inner, "delta") is None


def d22_output(node, rc):
    """D22: an output column of the result whose value is a datetimeoffset that no D22 rule showed. A D22 value in
parentheses gets the SQL Server text (``_shown``), as
    without them. On PostgreSQL a CASE, IIF, COALESCE, ISNULL, NULLIF, MIN, MAX or window value of datetimeoffset
    values has no wall and delta forms: the grid would show the instant in the session time zone, not the offset of
    the value (R42, as D16 and D23 refuse its text). On Oracle such a value is refused too: its local time is right,
    but a client shows it without
    the offset. An output column that reads a derived table, a VALUES table or a CTE (``exp.Column``) is refused when
    an item that it reads is such a value (``_derived_sources``: the binding; GT request to GR), also through an
    intermediate column and a ``*`` (``_column_sources``, decision D: SELECT x FROM (SELECT x FROM
    (VALUES (CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0)), 1)) AS a(x, k)) AS t showed 2024-01-01 01:00:00
    on Oracle). A ``*`` of the result over a statement whose VALUES table holds such a value is refused too (fail
    closed: SELECT * FROM (VALUES (..)) AS a(x, k) lost the offset on both targets)."""
    if not _result_column(node):
        return None
    if isinstance(node, exp.Star) or (isinstance(node, exp.Column) and isinstance(node.this, exp.Star)):
        if any(_unshown_dto(item, rc) for values in node.root().find_all(exp.Values) for row in values.expressions
               for item in (row.expressions if isinstance(row, exp.Tuple) else [row])):
            rc.refuse("R42", node=node, message=None if rc.postgres else ORACLE_DTO_OUTPUT)
        return None
    if isinstance(node, exp.Column):
        items = (_derived_sources(node, rc) or []) + (_column_sources(node, rc)[0] or [])
        if any(_unshown_dto(item, rc) for item in items):
            rc.refuse("R42", node=node, message=None if rc.postgres else ORACLE_DTO_OUTPUT)
        return None
    if kind_of(node, rc)[0] != "datetimeoffset":
        return None
    inner = node
    while isinstance(inner, exp.Paren):
        inner = inner.this
    if isinstance(inner, DateSql) and inner is not node and (rc.oracle or _form(inner, "wall") is not None):
        return _shown(inner, rc)
    if _unshown_dto(node, rc):
        rc.refuse("R42", node=node, message=None if rc.postgres else ORACLE_DTO_OUTPUT)
    return None


def _result_function(node):
    """True for a COALESCE, ISNULL, CASE, IIF, CHOOSE or NULLIF node (``_result_values`` names its results; a WHEN
    branch of a CASE is the CASE)."""
    if _case_branch(node):
        return False
    return isinstance(node, (exp.Coalesce, exp.Case, exp.If, exp.Nullif)) or _choose(node)


def _bare(node):
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _dto_result(node, rc):
    """True when the result type of the result function ``node`` is datetimeoffset: SQL Server takes the type of
    highest precedence of its results (datetimeoffset is above every other date, time and text type), ISNULL and
    NULLIF the type of the first argument."""
    first = isinstance(node, exp.Nullif) or isinstance(node, exp.Coalesce) and node.args.get("is_null")
    for value in [node.this] if first else _result_values(node):
        value = _bare(value)
        if value is None:
            continue
        if _dto_result(value, rc) if _result_function(value) else kind_of(value, rc)[0] == "datetimeoffset":
            return True
    return False


DTO_RESULT_DETAIL = ("a COALESCE, ISNULL, CASE, IIF, CHOOSE or NULLIF with a datetimeoffset result and a text, a value "
                     "of another date or time type or a nested COALESCE, ISNULL, CASE, IIF, CHOOSE or NULLIF among "
                     "its results: SQL Server converts each result to the datetimeoffset type and scale of the "
                     "result. Convert each result to datetimeoffset(n) with CAST first")


def d22_result(node, rc):
    """D22, the owner of the results of a datetimeoffset COALESCE, ISNULL, CASE, IIF, CHOOSE or NULLIF on both targets
   : every result is NULL or a datetimeoffset value of its own scale (a CAST, a column, a variable, a
    function, MIN, MAX, a subquery). A text, a value of another date or time type or a nested result function is
    refused in every context (R25), because SQL Server converts it to the type and scale of the result: three
    earlier conversions each left a silent form (measured on SQL Server 2022:
    DATEPART(millisecond, COALESCE(CASE WHEN 1 = 0 THEN CAST(NULL AS datetime2(1)) ELSE CAST(NULL AS
    datetimeoffset(0)) END, '2024-01-01 00:00:00.1 +00:00')) is 100, both targets gave 0). The rule runs with the
    literal rules, before an expression rule can type a result."""
    if not _result_function(node) or not _dto_result(node, rc):
        return None
    for value in _result_values(node):
        value = _bare(value)
        if value is None or isinstance(value, exp.Null):
            continue
        if _result_function(value) or kind_of(value, rc)[0] != "datetimeoffset":
            rc.refuse("R25", node=node, detail=DTO_RESULT_DETAIL)
            return None
    return None


def d22_zone(node, rc):
    """D22: ``x AT TIME ZONE 'Windows zone'``, TODATETIMEOFFSET, SWITCHOFFSET (R42)."""
    name = tsql_name(node)
    if name == "SWITCHOFFSET":
        rc.refuse("R42", node=node, message=None if rc.postgres else
                  "SWITCHOFFSET is not supported: the offset of a datetimeoffset value cannot be changed here.")
        return None
    if name == "TODATETIMEOFFSET" and len(node.expressions) == 2:
        offset = literal_text(node.expressions[1])
        if offset is None or not OFFSET_TEXT.fullmatch(offset.strip()):
            rc.refuse("R25", node=node, detail="TODATETIMEOFFSET needs an offset literal such as '+08:00'")
            return None
        x = _value(node.expressions[0], rc)
        kind, digits = kind_of(x, rc)
        if rc.postgres and kind == "datetimeoffset" and _form(x, "wall") is not None:
            x = _node(_form(x, "wall"), type_text("datetime2", digits), ora="TIMESTAMP")
        return _finish_dto(node, _dto(x, rc, offset=offset.strip()), rc)
    if not isinstance(node, exp.AtTimeZone):
        return None
    zone_text = literal_text(node.args.get("zone"))
    zone = WINDOWS_ZONES.get((zone_text or "").strip().lower())
    if zone is None:
        rc.refuse("R25", node=node, detail="time zone %s (not in the Windows zone list)" % (zone_text or "?"))
        return None
    x = _value(node.this, rc)
    convert = kind_of(x, rc)[0] == "datetimeoffset"
    return _finish_dto(node, _dto(x, rc, zone=zone, convert=convert), rc)


def _dto_literal(node, rc, text, digits, safe, style=None):
    """D22: a text converted to datetimeoffset(n) (SQL Server 2022 measured): the date and time read as datetime2(n)
    with the L01 parse rules (the CONVERT style, else DATEFORMAT for the numeric forms), then the offset of the
    text: +hh:mm or +h:mm up to +-14:00, Z, or none (+00:00). Another offset (+14:01, +0530, GMT, +08:00:00) is Msg
    241: R50, TRY_ NULL. The local part is read with no offset of its own: a second offset ('.. +08:00 +00:00',
    '.. +08:00Z') is Msg 241 too."""
    style_value = _style_value(style)
    if style is not None and style_value is None:
        rc.refuse("R25", node=node, detail="CONVERT style %s of a text to datetimeoffset" % style.sql())
        return None
    found = DTO_OFFSET.match(text)
    body, offset = text, "+00:00"
    if found:
        body = found.group("dt")
        if found.group("z") is None:
            hours, minutes = int(found.group("h")), int(found.group("m"))
            if hours > 14 or minutes > 59 or hours == 14 and minutes:
                if not safe:
                    rc.refuse("R50", node=node, text=text)
                    return None
                return _finish_dto(node, _dto(_typed_null("datetime2", digits, rc), rc, offset=offset), rc)
            offset = "%s%02d:%02d" % (found.group("sign"), hours, minutes)
    dateformat = node.meta_get("tsql_dateformat") or rc.session.get("dateformat", "mdy")
    x = _parse(body, "datetime2", digits, style_value, dateformat, rc, safe=safe, node=node, local=True)
    if x is None:
        return None
    if _dto_utc_outside(x.meta_get("tsql_moment") if isinstance(x, exp.Expression) else None, offset):
        if safe:
            return _finish_dto(node, _dto(_typed_null("datetime2", digits, rc), rc, offset=offset), rc)
        rc.refuse("R50", node=node, message="Msg 8114: Error converting data type varchar to datetimeoffset (the UTC "
                                            "time of '%s' is outside 0001-01-01 to 9999-12-31)" % text)
        return None
    return _finish_dto(node, _dto(x, rc, offset=offset), rc)


def _dto_utc_outside(moment, offset):
    """True when the UTC time of the local ``moment`` at ``offset`` (+hh:mm) is outside 0001-01-01 00:00:00 ..
    9999-12-31 23:59:59.9999999; the targets gave the local time."""
    if moment is None:
        return False
    sign = -1 if offset.startswith("-") else 1
    hours, minutes = (int(part) for part in offset[1:].split(":"))
    try:
        moment.when - sign * dt.timedelta(hours=hours, minutes=minutes)
    except OverflowError:
        return True
    return False


DTO_VALUE_KINDS = ("date", "datetime", "smalldatetime", "datetime2", "time", "datetimeoffset")


def _null_value(node):
    """True for NULL, (NULL) and CAST(NULL AS t)."""
    node = _unwrap(node)
    while isinstance(node, (exp.Paren, exp.Cast)) and not isinstance(node, exp.TryCast):
        node = node.this
    return isinstance(node, exp.Null)


def dto_scope(src, kind, skind, rc):
    """The scope cut of the datetimeoffset conversions: None for a conversion that D22
    lowers (a text literal or a NULL to datetimeoffset; a date, datetime, smalldatetime, datetime2, time or
    datetimeoffset value to datetimeoffset; a datetimeoffset value to one of these types), else the R25 detail. A
    text column or expression to datetimeoffset is cut: the targets read it with the session format (Oracle
    NLS_TIMESTAMP_FORMAT reads '10:11:12' as 0010-11-12, PostgreSQL keeps the raw text), not with the SQL Server
    parse and its offset."""
    if kind != "datetimeoffset" or str_literal(src) or _null_value(src) or skind in DTO_VALUE_KINDS:
        return None
    stype = rc.type_of(src)
    what = stype.sql(dialect="tsql").lower() if isinstance(stype, exp.DataType) else "untyped"
    return ("the conversion of a %s value that is not a literal to datetimeoffset (the targets would read it with "
            "their session format, not with the SQL Server parse and its offset)" % what)


def _dto_wall(x, rc, node):
    """The local date and time of the datetimeoffset value ``x`` (a TIMESTAMP): Oracle CAST(x AS TIMESTAMP(9)) (the
    fields of its own zone), PostgreSQL the wall form of D22; a PostgreSQL value without it (a CASE of
    datetimeoffset values, a derived column) is R42: CAST(timestamptz AS TIMESTAMP) is the wall of the session time
    zone, not of the offset of the value."""
    if rc.oracle:
        lineage = _dto_lineage(x, rc)
        if lineage == "text":
            wall = _node(["TO_TIMESTAMP(REGEXP_REPLACE(", x, ", '.{6}$'), 'YYYY-MM-DD HH24:MI:SS.FF9')"],
                         "datetime2(7)", atomic=True, ora="TIMESTAMP")
            wall.meta[DTO_TEXT_WALL] = True
            return wall
        if lineage != "value":
            rc.refuse("R25", node=node, detail=DTO_LINEAGE_DETAIL)
            return None
        return _node(["CAST(", x, " AS TIMESTAMP(9))"], "datetime2(7)", atomic=True, ora="TIMESTAMP")
    wall = _form(x, "wall")
    if wall is None or _form(x, "delta") is None:
        rc.refuse("R42", node=node)
        return None
    return _node(wall, "datetime2(6)", ora="TIMESTAMP")


def _wall_moment(x):
    """The full moment (``literal_for`` meta ``tsql_moment``, every digit) of the local date and time of the
    PostgreSQL datetimeoffset value ``x`` when its wall form is one datetime2 literal (a datetimeoffset literal, D22),
    else None. The PostgreSQL literal keeps 6 digits, so a 7th digit near a 1/300 s tick midpoint moved the datetime
    to the other tick (CAST(CAST('2024-02-29 13:45:10.9983334 +05:30' AS
    datetimeoffset(7)) AS datetime) is 13:45:11 on SQL Server, the local time rounded as for datetime2; the
    cut .998333 gave 13:45:10.997); the conversion to datetime takes the tick of the full value
    (``_pg_tick_moment``)."""
    pieces = [piece for piece in _form(x, "wall") or () if not (isinstance(piece, str) and not piece.strip())]
    if len(pieces) != 1 or not isinstance(pieces[0], exp.Expression):
        return None
    return pieces[0].meta_get("tsql_moment")


DTO_LINEAGE_DETAIL = ("a datetimeoffset value of a derived table, CTE or subquery whose source the translator cannot "
                      "follow to its text (an output behind *, a branch that is no SELECT or VALUES, or a mix of "
                      "texts and values): Oracle holds such a value as the SQL Server text, and its conversion "
                      "needs the source")
DTO_LINEAGE_DEPTH = 32


def _dto_text(x, rc):
    """True on Oracle when the datetimeoffset value ``x`` reads the SQL Server text of a datetimeoffset that an inner
    SELECT showed (``_dto_lineage`` is "text")."""
    return _dto_lineage(x, rc) == "text"


def _dto_lineage(x, rc, depth=0):
    """The source of the datetimeoffset value ``x`` on Oracle: "text" when every value that it reads is the SQL
    Server text that an inner SELECT showed (``_shown``: a derived table, a CTE, a VALUES table or a scalar subquery
    projects it as yyyy-mm-dd hh:mi:ss[.f]+hh:mm
    CAST(c.x AS TIMESTAMP(9)) of the text raised ORA-01843), through every intermediate column of the binding
    resolver, and through every branch of the set operation of a value query
    (``_query_items``); "value" when it is a datetimeoffset value of the target (an expression, a catalogue column);
    None when a derived source is unknown (an output behind ``*``) or mixes texts and values."""
    inner = x
    while isinstance(inner, exp.Paren):
        inner = inner.this
    if depth > DTO_LINEAGE_DEPTH:
        return None
    if isinstance(inner, exp.Column):
        binding = tsql_binding.binding_of(inner, rc)
        if binding is not None and binding.kind == "catalogue":
            return "value"
        items = _derived_sources(inner, rc)
        if items is None:
            return None
    elif isinstance(inner, (exp.Subquery, exp.Select, exp.SetOperation)):
        items = _query_items(inner)
        if items is None:
            return None
    elif isinstance(inner, DateSql) and inner.meta.get("tsql_dto_text"):
        return "text"
    else:
        return "value"
    found = set()
    for item in items:
        item = item.this if isinstance(item, exp.Alias) else item
        if isinstance(item, exp.Null):
            continue
        found.add(_dto_lineage(item, rc, depth + 1))
    if len(found) != 1:
        return None
    return found.pop()


def _query_items(query):
    """The one item of each SELECT branch of the value query ``query`` (a scalar subquery, the query of IN, or the
    bare query of a quantified comparison: sqlglot gives = SOME (SELECT ..) and >= ALL (SELECT ..) no Subquery node),
    through every set operation (UNION, UNION ALL, EXCEPT, INTERSECT, nested or in parentheses), or None when a branch
    is no SELECT or has another number of items, or an item is ``*``
    (measured on SQL Server 2022: CONVERT(varchar(40), (SELECT CAST('2024-01-01 01:00:00
    +08:00' AS datetimeoffset(0)) UNION ALL SELECT NULL WHERE 1=0), 127) is 2023-12-31T17:00:00Z; the branches show
    the SQL Server text, and a read of the UNION body as a native value raised ORA-30175 and "function
    pg_catalog.timezone(unknown, text) does not exist")."""
    from . import tsql_expr
    while isinstance(query, exp.Subquery) and isinstance(query.this, exp.Subquery):
        query = query.this
    branches = tsql_expr._branches(query, False)
    if not branches:
        return None
    items = []
    for branch in branches:
        if len(branch.expressions) != 1 or tsql_expr._star(branch.expressions[0]):
            return None
        items.append(branch.expressions[0])
    return items


def _query_star(query):
    """True when a SELECT branch of the value query ``query`` reads ``*``: in a statement that shows a datetimeoffset
    text, its value can be that text, which ``_dto_lineage`` cannot follow (measured on SQL Server 2022:
    CONVERT(varchar(40), (SELECT * FROM (SELECT CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0)) AS x) AS
    t), 127) is 2023-12-31T17:00:00Z, both targets raised)."""
    from . import tsql_expr
    while isinstance(query, exp.Subquery) and isinstance(query.this, exp.Subquery):
        query = query.this
    return any(tsql_expr._star(item) for branch in tsql_expr._branches(query, False) or ()
               for item in branch.expressions)


def _column_sources(column, rc, depth=0):
    """(items, starred) of the column reference ``column``: the items that it reads in every branch and row, through
    each intermediate column of a derived table, a VALUES table or a CTE and through the ``*`` of a derived table or a
    CTE (the binding resolver, ``tsql_binding.through_star``); starred is True when the chain passes a ``*``. A
    column of the catalogue is an item (behind a ``*``: no item). Items None when a source is unknown."""
    from . import tsql_expr
    binding = tsql_binding.binding_of(column, rc)
    if binding is None or binding.origin.kind == "catalogue":
        return ([column] if binding is not None else None), False
    origin, starred = binding.origin, False
    while origin.kind == "derived" and origin.index is None:
        inner = tsql_binding.through_star(origin, rc) if depth <= DTO_LINEAGE_DEPTH else None
        if inner is None:
            return None, True
        origin, starred, depth = inner.origin, True, depth + 1
        if origin.kind == "catalogue":
            return [], True
    items = tsql_expr._source_output_items(origin)
    if items is None:
        return None, starred
    out = []
    for item in items:
        bare = item
        while isinstance(bare, exp.Paren):
            bare = bare.this
        if not isinstance(bare, exp.Column):
            out.append(item)
            continue
        found, star = _column_sources(bare, rc, depth + 1) if depth < DTO_LINEAGE_DEPTH else (None, False)
        starred = starred or star
        if found is None:
            return None, starred
        out.extend(found)
    return out, starred


def _star_text(column, rc):
    """True when the column reference ``column`` reads an output behind the ``*`` of a derived table or a CTE that can
    be the shown text of a datetimeoffset (``_dto_lineage`` "text", or a source that is unknown: fail closed) (agent
    I, decision D; measured on SQL Server 2022: DATEPART(hour, t.x) of SELECT * FROM
    (SELECT CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0)) AS x) AS a is 1, Oracle raised ORA-01843 and
    PostgreSQL "operator does not exist: text = timestamp with time zone" for a comparison; ORDER BY x sorted the
    text on both targets: rows 2, 1 for 1, 2)."""
    items, starred = _column_sources(column, rc)
    if not starred:
        return False
    return items is None or any(_dto_lineage(item, rc) != "value" for item in items
                                if not isinstance(item.unalias(), exp.Null))


DTO_TEXT_DETAIL = ("a datetimeoffset value of a derived table, a CTE, a scalar subquery or the result that %s on Oracle "
                   "and PostgreSQL: the target holds it as the SQL Server text there, which compares, sorts, groups "
                   "and removes duplicates as a text, not as the instant that SQL Server compares (13:00 +08:00 and "
                   "05:00 +00:00 are one value there)")
DTO_TEXT_READ_DETAIL = ("a datetimeoffset value of a derived table, a CTE, a scalar subquery or the result that "
                        "DATEPART, DATENAME, YEAR, MONTH, DAY, DATEDIFF, EOMONTH, FORMAT, TODATETIMEOFFSET or a "
                        "conversion to text reads on Oracle and PostgreSQL: the target holds it as the SQL Server "
                        "text there, which these forms read as a timestamp (ORA-01843, ORA-01722; PostgreSQL: no "
                        "function of a text); only the Oracle conversion to a date or time type reads that text")
DTO_TEXT_WALL = "tsql_dto_text_wall"


def _dto_projection(node):
    """(SELECT, item) when ``node`` (through parentheses and an alias) is an item of the projection of a SELECT,
    else (None, None)."""
    child, parent = node, node.parent
    while isinstance(parent, exp.Paren):
        child, parent = parent, parent.parent
    if isinstance(parent, exp.Alias):
        child, parent = parent, parent.parent
    if isinstance(parent, exp.Select) and any(item is child for item in parent.expressions):
        return parent, child
    return None, None


def _deduplicated(select):
    """True when the rows of ``select`` lose their duplicates: SELECT DISTINCT, or a branch of UNION, INTERSECT or
    EXCEPT without ALL."""
    if select.args.get("distinct"):
        return True
    parent = select.parent
    while isinstance(parent, (exp.SetOperation, exp.Paren, exp.Subquery)):
        if isinstance(parent, exp.SetOperation) and parent.args.get("distinct", True) is not False:
            return True
        if isinstance(parent, exp.Subquery):
            break
        parent = parent.parent
    return False


def _shown_order(query):
    """True when an ORDER BY item of ``query`` (a SELECT or a set operation) names a result column whose value is the
    shown text of a datetimeoffset (its alias or its position)."""
    order = query.args.get("order")
    if order is None:
        return False
    first = query
    while isinstance(first, exp.SetOperation):
        first = first.this
    while isinstance(first, (exp.Paren, exp.Subquery)):
        first = first.this
    if not isinstance(first, exp.Select):
        return False
    shown = {}
    for index, item in enumerate(first.expressions, start=1):
        value = item.this if isinstance(item, exp.Alias) else item
        while isinstance(value, exp.Paren):
            value = value.this
        if isinstance(value, DateSql) and value.meta.get("tsql_dto_text"):
            shown[index] = True
            shown[(item.alias_or_name or "").lower()] = True
    for ordered in order.expressions:
        key = ordered.this
        if isinstance(key, exp.Column) and not key.table and shown.get((key.name or "").lower()):
            return True
        if isinstance(key, exp.Literal) and not key.is_string and key.name.isdigit() and shown.get(int(key.name)):
            return True
    return False


DTO_SET_DETAIL = ("a set operation (UNION, EXCEPT, INTERSECT) whose column holds a datetimeoffset value in one branch "
                  "and a value of another type (a date, a datetime2, a typed NULL) in another branch on Oracle and "
                  "PostgreSQL: the target holds the datetimeoffset as the SQL Server text there, which does not "
                  "combine with the other value (ORA-01790; PostgreSQL: UNION types text and timestamp cannot be "
                  "matched); SQL Server converts the other value to datetimeoffset. Convert every branch to "
                  "datetimeoffset")


def _shown_mix(query, rc):
    """True when a column of the set operation ``query`` (the outermost of its chain) reads the shown text of a
    datetimeoffset (``_dto_lineage`` "text") in one branch and another value that is not NULL in another branch
    (measured on SQL Server 2022: SELECT CAST('2024-01-01 01:00:00 +08:00' AS
    datetimeoffset(0)) AS v UNION ALL SELECT CAST('2020-01-01' AS datetime2(0)) gives the two datetimeoffset
    values, also as a derived table, a CTE or a scalar subquery and with a date or a typed NULL; Oracle raised
    ORA-01790, PostgreSQL "UNION types text and timestamp without time zone cannot be matched"). The edge pass
    refuses the other value only when it is not yet lowered (``tsql_edges.DTO_DETAIL``)."""
    from . import tsql_expr
    if tsql_expr._setop_inner(query):
        return False
    branches = tsql_expr._branches(query, False)
    if not branches or any(len(branch.expressions) != len(branches[0].expressions) for branch in branches):
        return False
    for index in range(len(branches[0].expressions)):
        found = set()
        for branch in branches:
            item = branch.expressions[index].unalias()
            if tsql_expr._star(item) or isinstance(item, exp.Null):
                continue
            found.add(_dto_lineage(item, rc) == "text")
        if found == {True, False}:
            return True
    return False


def final_dto_text_check(root, rc):
    """Oracle: a datetimeoffset that a derived table, a CTE or the result shows as the SQL Server text
    (``_shown``) is a text there, and SQL Server compares the instant: GROUP BY, COUNT(DISTINCT), a join on it,
    ROW_NUMBER() OVER (ORDER BY it), UNION, SELECT DISTINCT and ORDER BY of the shown text gave other rows (13:00
    +08:00 and 05:00 +00:00 are one value there). Fail closed (R25): the shown text is read only as an output (a
    projection, also of a derived table), by IS NULL, by COUNT and by the conversion to a date or time type (the text
    wall form of ``_dto_wall``, marked ``DTO_TEXT_WALL``). Any other D rule that reads it (DATEPART, DATENAME, YEAR,
    DATEDIFF, EOMONTH, FORMAT, TODATETIMEOFFSET, CAST or CONVERT to a text type) read the text as a timestamp
    (ORA-01843, ORA-01722): R25.

    PostgreSQL shows the text too (``_shown``) and the check runs on both
    targets (measured on SQL Server 2022: DATEPART(hour, c.x) of WITH c AS (SELECT CAST('2024-01-01 01:00:00.123456
    +08:00' AS datetimeoffset(7)) AS x) is 1, PostgreSQL raised "function pg_catalog.extract(unknown, text) does not
    exist"; WHERE c.x = .. raised; DATEDIFF(day, ..) gave 0 for 1). A scalar subquery that reads the text is checked
    as a column (DATEPART(hour, (SELECT CAST(.. AS datetimeoffset(7)))) raised ORA-01843 on Oracle), also with a set
    operation as its body and as the bare query of = SOME (..) and >= ALL (..). Only the
    Oracle conversion to a date or time type reads the text (PostgreSQL ``_dto_wall`` has no text wall form)."""
    shown = [node for node in root.find_all(DateSql) if node.meta.get("tsql_dto_text")]
    if not shown:
        return
    for node in shown:
        select, _ = _dto_projection(node)
        if select is not None and _deduplicated(select):
            rc.refuse("R25", node=node, detail=DTO_TEXT_DETAIL % "removes duplicates (DISTINCT, UNION)")
            return
    for query in root.find_all(exp.Select, exp.SetOperation):
        if _shown_order(query):
            rc.refuse("R25", node=query, detail=DTO_TEXT_DETAIL % "orders the rows")
            return
    for query in root.find_all(exp.SetOperation):
        if _shown_mix(query, rc):
            rc.refuse("R25", node=query, detail=DTO_SET_DETAIL)
            return
    values = list(root.find_all(exp.Column)) + [query for query in root.find_all(exp.Subquery) if not query.alias
                                                and not isinstance(query.parent, (exp.From, exp.Join, exp.Exists,
                                                                                  exp.SetOperation, exp.Lateral))] + [
        quantified.this for quantified in root.find_all(exp.Any, exp.All)
        if isinstance(quantified.this, (exp.Select, exp.SetOperation))]
    for column in values:
        lineage = _dto_lineage(column, rc)
        if lineage is None and not isinstance(column, exp.Column) and _query_star(column):
            rc.refuse("R25", node=column, detail=DTO_LINEAGE_DETAIL)
            return
        if lineage is None and isinstance(column, exp.Column) and _star_text(column, rc):
            lineage = "text"
        if lineage != "text":
            continue
        select, _ = _dto_projection(column)
        if select is not None:
            if _deduplicated(select):
                rc.refuse("R25", node=column, detail=DTO_TEXT_DETAIL % "removes duplicates (DISTINCT, UNION)")
                return
            continue
        parent = column.parent
        while isinstance(parent, exp.Paren):
            parent = parent.parent
        if isinstance(parent, exp.Is) or (isinstance(parent, DateSql) and parent.meta.get(DTO_TEXT_WALL)) or (
                isinstance(parent, exp.Count) and not isinstance(parent.this, exp.Distinct)):
            continue
        if isinstance(parent, DateSql):
            rc.refuse("R25", node=column, detail=DTO_TEXT_READ_DETAIL)
            return
        rc.refuse("R25", node=column, detail=DTO_TEXT_DETAIL % "compares, sorts or groups")
        return


DTO_READ_MESSAGE = ("A datetimeoffset value that passed through COALESCE, ISNULL, CASE, IIF, CHOOSE, NULLIF, MIN, MAX, a "
                    "window, a subquery, a derived table, a CTE, a VALUES table or a set operation has no offset on "
                    "PostgreSQL (a timestamptz): its local date and time, its text and the functions that read them "
                    "(DATEPART, DATENAME, YEAR, MONTH, DAY, EOMONTH, FORMAT, TODATETIMEOFFSET, CONVERT) would use the "
                    "session time zone, not the offset of the value. Read the local parts of each value before it "
                    "passes through; a comparison and DATEDIFF of the instants translate.")


def final_dto_read_check(root, rc):
    """PostgreSQL, the one owner of the reads of a datetimeoffset value: a timestamptz holds no offset,
    so a D rule reads the local date and time of a datetimeoffset value only from its wall form (``_pg_wall``,
    ``_dto_wall``), whose text holds the local parts and not the value. Every DateSql that holds a datetimeoffset
    value itself (a hole) is refused (R42) unless the rule marked it as a read of the instant (``_instant``: DATEDIFF,
    DATEPART of the second or a fraction, the conversion to a time zone). So a value without the wall form (a
    COALESCE, ISNULL, CASE, IIF, CHOOSE or NULLIF of datetimeoffset values, MIN, MAX, a window, a column of a derived
    table, a CTE, a VALUES table or a set operation) cannot reach a read of its local parts by any rule or context
    (measured on SQL Server 2022: DATEPART(hour, COALESCE(CAST(NULL AS datetimeoffset(0)), CAST('2024-01-01
    01:00:00 +08:00' AS datetimeoffset(0)))) is 1, PostgreSQL gave 17 in the UTC session; DATEPART(minute, ..) of
    an offset +05:30 is 0, PostgreSQL gave 30). A catalogue column (a PostgreSQL timestamptz column, read in the
    UTC session of a client) is the value of the session."""
    if not rc.postgres:
        return
    for node in root.find_all(DateSql):
        if node.meta.get(DTO_INSTANT):
            continue
        for child in node.expressions:
            value = _bare(child)
            if kind_of(value, rc)[0] != "datetimeoffset":
                continue
            if isinstance(value, exp.Column):
                binding = tsql_binding.binding_of(value, rc)
                if binding is not None and binding.kind == "catalogue":
                    continue
            rc.refuse("R42", node=value, message=DTO_READ_MESSAGE)


def _dto_range(wall, out, kind, safe, rc):
    """A datetimeoffset value converted to datetime or smalldatetime (``out``, the rounded wall), in the range of
    the type, by the target finalizer: SQL Server
    raises Msg 242 for a wall time that rounds before 1753-01-01 (datetime; '1752-12-31 23:59:59.9983334' rounds into
    the range, the facts) or outside 1900-01-01 .. 2079-06-06 23:59 (smalldatetime; from 30 s up); TRY_ gives NULL
   . A wall time that rounds past 9999-12-31 23:59:59.997 raises Msg 242 too (TRY_
    gives NULL): SQL Server caps a datetime2 value there, but not a datetimeoffset value. The error is of the
    conversion class (Oracle ORA-01722, PostgreSQL invalid input) and names the wall time, so that the branch waits for
    the run
    time."""
    from . import tsql_expr
    return tsql_expr.finalize(wall, tsql_expr.build_type(kind), rc, safe=safe, family="datetimeoffset", rounded=out)


def _dto_digits(node, x, digits, sdigits, rc):
    """D22: CAST(datetimeoffset AS datetimeoffset(n)): the local date and time rounded half up to n digits (as
    datetime2(n), ``ts_round``) with the offset kept; the identity when n keeps every digit. The value keeps the
    wall and delta forms on PostgreSQL, and an output column shows the SQL Server text."""
    tsql_type = type_text("datetimeoffset", digits)
    rounds = sdigits is None or digits < sdigits
    if rc.oracle:
        if rounds:
            wall = ["CAST(", x, " AS TIMESTAMP(9))"]
            new = _node([x, " + (", ts_round(wall, digits, rc), " - ", wall, ")"], tsql_type, ora="TSTZ")
        else:
            new = _node([x], tsql_type, atomic=True, ora="TSTZ")
        return _finish_dto(node, new, rc)
    wall, delta = _form(x, "wall"), _form(x, "delta")
    if wall is None or delta is None:
        rc.refuse("R42", node=node)
        return None
    if rounds:
        wall = ts_round(_node(wall, "datetime2(6)", ora="TIMESTAMP"), digits, rc)
        main = ["(", wall, ") AT TIME ZONE (", delta, ")"]
    else:
        main = _pieces(x)
    new = _node(main, tsql_type, ora="TSTZ", forms={"wall": wall, "delta": delta})
    return _finish_dto(node, new, rc)


def _d22_cast(node, rc, value, kind, digits, style, safe):
    """D22: CAST(x AS DATETIMEOFFSET) (offset +00:00) and CAST of a datetimeoffset value to another date type
    (its local date and time), in the scope of ``dto_scope``. A text literal is read by ``_dto_literal`` (with the
    CONVERT style); a date, datetime, smalldatetime, datetime2 or time value becomes datetime2(n) first. From a
    datetimeoffset value:
    the wall time (``_dto_wall``) to date, datetime and smalldatetime (in their range, ``_dto_range``), datetime2(n)
    (rounded half up once, D14's ``o_timestamp`` and ``ts_round``: the native CAST AS TIMESTAMP(n) rounds a tie
    before 2000 down on PostgreSQL and takes one precision for a statement on Oracle) and time(n); to
    datetimeoffset(n) ``_dto_digits``. A style of a
    conversion between date types is not read (SQL Server reads a style for a text only, as D13 and D14)."""
    if kind == "datetimeoffset" and str_literal(value):
        return _dto_literal(node, rc, literal_text(value), digits, safe, style)
    if kind == "datetimeoffset" and _null_value(value):
        return _finish_dto(node, _dto(_typed_null("datetime2", digits, rc), rc, offset="+00:00"), rc)
    x = _value(value, rc)
    skind, sdigits = kind_of(x, rc)
    if kind == "datetimeoffset":
        if skind == "datetimeoffset":
            return _dto_digits(node, x, digits, sdigits, rc)
        if skind in ("date", "datetime", "smalldatetime", "datetime2", "time"):
            # the value in the declared digits first (SQL Server 2022: CAST(datetime AS datetimeoffset) is the exact
            # k/300 s value in 7 digits, CAST(datetime2 AS datetimeoffset(3)) rounds to 3 digits)
            x = _d14(node, rc, x, "datetime2", digits, None, safe)
        return _finish_dto(node, _dto(x, rc, offset="+00:00"), rc)
    if kind not in DTO_VALUE_KINDS:
        return None
    wall = _dto_wall(x, rc, node)
    if wall is None:
        return None
    if kind == "date":
        if rc.oracle:
            return _node(["TRUNC(", wall, ")"], "date", atomic=True, ora="DATE")
        return _node(["CAST(", wall, " AS DATE)"], "date", atomic=True)
    if kind == "time":
        return _node(time_of(wall, digits, rc), type_text("time", digits), atomic=True)
    if kind == "datetime":
        full = _wall_moment(x) if rc.postgres else None
        ticked = _pg_tick_moment(full) if full is not None and full.ticks % 10 else None
        if ticked is not None:
            wall = literal_for(ticked, "datetime2", 6, rc)
        out = o_dt_round(wall) if rc.oracle else p_dt_round(wall)
        return _node(_dto_range(wall, out, kind, safe, rc), "datetime", atomic=True, ora="TIMESTAMP")
    if kind == "smalldatetime":
        out = _o_smalldatetime(wall, True) if rc.oracle else _p_smalldatetime(wall, True)
        return _node(_dto_range(wall, out, kind, safe, rc), "smalldatetime", atomic=True,
                     ora="DATE" if rc.oracle else None)
    tsql_type = type_text(kind, digits)
    if rc.oracle:
        return _node(o_timestamp(wall, digits, "datetimeoffset", sdigits, rc), tsql_type, atomic=True,
                     ora="TIMESTAMP")
    if sdigits is not None and sdigits > digits < 6:
        return _node(ts_round(wall, digits, rc), tsql_type, atomic=True, ora="TIMESTAMP")
    return _node(["CAST(", wall, " AS TIMESTAMP(%d))" % min(digits, 6)], tsql_type, atomic=True, ora="TIMESTAMP")


CAST_BUILDERS = {"D13": _d13, "D14": _d14, "D15": _d15, "D17": _d17, "D21": _d21, "D22": _d22_cast}


# -- D16: CONVERT(varchar, date, style) --------------------------------------------------------------------------------

DATE_STYLES = {1: "MM/DD/YY", 101: "MM/DD/YYYY", 2: "YY.MM.DD", 102: "YYYY.MM.DD", 3: "DD/MM/YY", 103: "DD/MM/YYYY",
               4: "DD.MM.YY", 104: "DD.MM.YYYY", 5: "DD-MM-YY", 105: "DD-MM-YYYY", 6: "DD Mon YY", 106: "DD Mon YYYY",
               7: "Mon DD, YY", 107: "Mon DD, YYYY", 10: "MM-DD-YY", 110: "MM-DD-YYYY", 11: "YY/MM/DD",
               111: "YYYY/MM/DD", 12: "YYMMDD", 112: "YYYYMMDD", 23: "YYYY-MM-DD"}
# The other styles of the D16 table: a time of day only, and a date with a time of day.
TIME_STYLES = frozenset({8, 108, 14, 114, 24})
CLOCK_STYLES = frozenset({0, 100, 9, 109, 13, 113, 20, 120, 21, 121, 126, 127, 22, 25})
# Styles that SQL Server refuses for a date value (Msg 8114 for 8, 108 and 24, Msg 281 for 14 and 114; measured on
# SQL Server 2022).
NO_DATE_STYLES = TIME_STYLES
# Styles whose Oracle text joins pieces with || (Oracle || ignores NULL: the text needs a NULL guard).
JOINED_STYLES = frozenset({0, 100, 9, 109, 22})


def _fraction(kind, digits, sep, rc):
    """The fraction element of a style: datetime 3 digits (``sep`` ':' or '.'), datetime2(n) n digits after '.'."""
    if kind in ("datetime2", "datetimeoffset"):
        n, sep = digits, "."
    else:
        n = 3
    if n == 0:
        return ""
    if rc.oracle:
        return "%sFF%d" % (sep, n)
    if n == 3:
        return sep + "MS"
    if n == 6:
        return sep + "US"
    if n == 7:
        rc.warn("W09", rule="D16")
        return sep + 'US"0"'
    return "%sFF%d" % (sep, n)


def time_style_sql(x, style, digits, rc):
    """D16 of a TIME value (styles 8, 108 and 24 give hh:mi:ss; 14 and 114 hh:mi:ss and, for
    time(n) with n > 0, '.' and n digits (SQL Server 2022 measured: time(3) '23:59:59.999', time(7)
    '10:30:15.1234567'). Oracle: the D15 text of the value (trailing zeros cut), padded again."""
    fraction = style in (14, 114) and digits > 0
    if rc.oracle:
        if not fraction:
            return ["SUBSTR(", x, ", 1, 8)"]
        return ["CASE WHEN ", x, " IS NOT NULL THEN SUBSTR(", x, ", 1, 8) || '.' || RPAD(NVL(SUBSTR(", x,
                ", 10), '0'), %d, '0') END" % digits]
    if not fraction:
        return ["TO_CHAR(", x, ", 'HH24:MI:SS')"]
    return ["TO_CHAR(", x, ", 'HH24:MI:SS", _fraction("datetime2", digits, ".", rc), "')"]


def style_sql(x, style, kind, digits, rc):
    """D16 pieces of CONVERT(varchar, x, style) (the "CONVERT(varchar, x, style)" table), or None."""
    is_date = kind == "date"
    nl = (", " + NL) if rc.oracle else ""
    tz = "TZH:TZM" if kind == "datetimeoffset" and rc.oracle else ""
    if kind == "datetimeoffset" and style not in (126, 127):
        return None
    if style in DATE_STYLES or style in (8, 108, 24, 13, 113, 14, 114, 20, 120, 21, 121, 25):
        if style in DATE_STYLES:
            fmt = DATE_STYLES[style]
        elif style in (8, 108, 24):
            fmt = "HH24:MI:SS"
        elif style in (13, 113):
            fmt = "DD Mon YYYY" + ("" if is_date else " HH24:MI:SS" + _fraction(kind, digits, ":", rc))
        elif style in (14, 114):
            fmt = "HH24:MI:SS" + ("" if is_date else _fraction(kind, digits, ":", rc))
        elif style in (20, 120):
            fmt = "YYYY-MM-DD" + ("" if is_date else " HH24:MI:SS")
        else:  # 21, 121, 25
            fmt = "YYYY-MM-DD" + ("" if is_date else " HH24:MI:SS" + _fraction(kind, digits, ".", rc))
        source = _ts_if_date(x, rc) if "FF" in fmt else x
        return ["TO_CHAR(", source, ", '", fmt, "'", nl if "Mon" in fmt else "", ")"]
    if style == 22:
        # mm/dd/yy hh:mi:ss AM, the hour padded with a space (SQL Server 2022: '02/29/24  1:45:10 PM')
        out = ["TO_CHAR(", x, ", 'MM/DD/YY')"]
        if not is_date:
            out += [" || ' ' || LPAD(TO_CHAR(", x, ", '", "FMHH12:FMMI:SS" if rc.oracle else "FMHH12:MI:SS",
                    "'), 8) || ' ' || TO_CHAR(", x, ", 'AM'", nl, ")"]
            if rc.oracle:
                return ["CASE WHEN ", x, " IS NOT NULL THEN ", out, " END"]
        return out
    if style in JOINED_STYLES:
        out = ["TO_CHAR(", x, ", 'Mon'", nl, ") || ' ' || LPAD(TO_CHAR(", x, ", 'FMDD'), 2) || ' ' || TO_CHAR(", x,
               ", 'YYYY')"]
        if not is_date:
            if style in (0, 100):
                clock, width, source = ("FMHH12:FMMI" if rc.oracle else "FMHH12:MI"), 5, x
            else:
                fraction = _fraction(kind, digits, ":", rc)
                clock = ("FMHH12:FMMI:SS" if rc.oracle else "FMHH12:MI:SS") + fraction
                width = 12 if kind in ("datetime", "smalldatetime") else 8 + (digits + 1 if digits else 0)
                source = _ts_if_date(x, rc) if fraction else x
            out += [" || ' ' || LPAD(TO_CHAR(", source, ", '", clock, "'), %d) || TO_CHAR(" % width, x, ", 'AM'",
                    nl, ")"]
        if rc.oracle:
            # Oracle || ignores NULL: without the guard a NULL date gives the separators ('   '), not NULL
            return ["CASE WHEN ", x, " IS NOT NULL THEN ", out, " END"]
        return out
    if style in (126, 127):
        if is_date:
            return ["TO_CHAR(", x, ", 'YYYY-MM-DD')"]
        base = 'YYYY-MM-DD"T"HH24:MI:SS'
        fraction = _fraction(kind, digits, ".", rc)
        if kind == "datetimeoffset" and style == 127:
            # SQL Server 2022 measured: style 127 of a datetimeoffset value is
            # its UTC time and Z ('2024-01-01 01:00:00.120 +08:00' of datetimeoffset(3): 2023-12-31T17:00:00.120Z;
            # a zero fraction is left out: 2024-01-01T01:00:00Z); both targets gave the local time and the offset
            x = _instant(_node(["SYS_EXTRACT_UTC(", x, ")"] if rc.oracle else ["(", x, ") AT TIME ZONE 'UTC'"],
                               type_text("datetime2", digits), atomic=True, ora="TIMESTAMP"))
            tz = '"Z"'
        if not fraction:
            return ["TO_CHAR(", x, ", '", base, tz, "')"]
        if rc.oracle:
            return ["CASE WHEN EXTRACT(SECOND FROM ", _ts(x), ") = TRUNC(EXTRACT(SECOND FROM ", _ts(x),
                    ")) THEN TO_CHAR(", x, ", '", base, tz, "') ELSE TO_CHAR(", _ts_if_date(x, rc), ", '", base,
                    fraction, tz, "') END"]
        return ["CASE WHEN EXTRACT(MICROSECONDS FROM ", x, ") % 1000000 = 0 THEN TO_CHAR(", x, ", '", base, tz,
                "') ELSE TO_CHAR(", x, ", '", base, fraction, tz, "') END"]
    return None


def d16_style(node, rc):
    """D16: CONVERT(varchar[(n)], date value, style) -> TO_CHAR with the style table; SUBSTR for varchar(n);
    styles 130/131 (Hijri) R39; untested styles R25 (U22)."""
    x, dtype, style = node.this, node.args["to"], _style_value(node.args.get("style"))
    kind, digits = kind_of(x, rc)
    if kind is None:
        kind, digits = "datetime", 3
    if style in (130, 131):
        rc.refuse("R39", node=node)
        return None
    if kind == "time" and style in TIME_STYLES:
        pieces = time_style_sql(x, style, digits, rc)
        return _node(pieces, dtype.copy(), atomic=True)
    if kind not in DATE_KINDS or style is None:
        rc.refuse("R25", node=node, detail="CONVERT style %s of a %s value" % (style, kind or "non-date"))
        return None
    if kind == "date" and style in NO_DATE_STYLES:
        rc.refuse("R25", node=node, detail="CONVERT style %d of a date value (SQL Server Msg %s)" % (
            style, 8114 if style in (8, 108) else 281))
        return None
    if kind == "datetimeoffset" and rc.postgres and style != 127:
        wall, delta = _form(x, "wall"), _form(x, "delta")
        if wall is None or style not in (126, 127):
            rc.refuse("R42", node=node)
            return None
        pieces = [style_sql(wall, style, "datetime2", digits, rc), " || ", _offset_text(delta)]
    else:
        pieces = style_sql(x, style, kind, digits, rc)
    if pieces is None:
        rc.refuse("R25", node=node, detail="CONVERT style %d of a %s value is not supported" % (style, kind))
        return None
    params = [p for p in type_params(dtype) if isinstance(p, int)]
    length = params[0] if params else None
    if (length if length is not None else 30) < 31 and not (length is None and style not in (9, 109)):
        pieces = ["SUBSTR(", _node(pieces, atomic=True), ", 1, %d)" % (length if length is not None else 30)]
    return _node(pieces, dtype.copy(), atomic=True)


# -- D23: a date or time value converted to text without a style ------------------------------------------------------

class DateText(exp.Expression, exp.Func):
    """A date or time value converted to text without a style, kept from P8 to P9 (D23) so that the X and S rules of
    P9 read a text: ``CAST`` / ``CONVERT`` / ``TRY_CAST`` / ``TRY_CONVERT`` to a text type (``to``), an argument of
    ``CONCAT`` or ``CONCAT_WS`` and the text of ``LEN`` / ``LEFT`` / ``RIGHT`` (``to`` None: the whole text).
    ``meta["tsql_text_kind"]`` keeps the (kind, digits) that P8 read, for a value whose type P9 does not tell."""

    arg_types = {"this": True, "to": False}


# SQL Server result type of CASE, IIF and COALESCE over date and time values (SQL Server 2022 measured): the type of
# higher precedence; datetime2, datetimeoffset and time keep the most fraction digits of the values (datetime counts
# 3, smalldatetime and date 0); time with date is Msg 206. ISNULL has the type of its first value.
TEXT_PRECEDENCE = ("time", "date", "smalldatetime", "datetime", "datetime2", "datetimeoffset")
TEXT_SCALE = {"date": 0, "smalldatetime": 0, "datetime": 3}
# TODATETIMEOFFSET and AT TIME ZONE: datetimeoffset with the digits of the value (date: 7, smalldatetime: 0)
OFFSET_DIGITS = {"date": 7, "smalldatetime": 0, "datetime": 3}
# the FROMPARTS functions with a precision argument (the last one)
FROM_PARTS_KINDS = {"DATETIME2FROMPARTS": "datetime2", "TIMEFROMPARTS": "time", "DATETIMEOFFSETFROMPARTS":
                    "datetimeoffset"}


def _value_branches(node):
    """The values of a CASE, IIF or COALESCE (None for another node; ISNULL: its first value only)."""
    if isinstance(node, exp.Case):
        return [item.args.get("true") for item in node.args.get("ifs") or []] + [node.args.get("default")]
    if isinstance(node, exp.If):
        return [node.args.get("true"), node.args.get("false")]
    if isinstance(node, exp.Coalesce):
        if node.args.get("is_null"):
            return [node.this]
        return [node.this] + list(node.expressions)
    return None


def _branch_kinds(node, rc):
    """[(kind, digits)] of the date values of a CASE, IIF or COALESCE (NULL and text literals left out: SQL Server
    converts them to the date type), or None when a value is not a known date value."""
    found = []
    for value in _value_branches(node) or []:
        if value is None or isinstance(value, exp.Null) or str_literal(value) and kind_of(value, rc)[0] is None:
            continue  # (an Oracle time value is a typed text literal: it counts)
        kind, digits = text_kind(value, rc)
        if kind is None:
            return None
        found.append((kind, digits))
    return found or None


def _union_kind(found):
    kinds = [kind for kind, _ in found]
    if "time" in kinds and "date" in kinds:
        return None, None
    top = max(kinds, key=TEXT_PRECEDENCE.index)
    if top in ("datetime2", "datetimeoffset", "time"):
        return top, max(TEXT_SCALE.get(kind, digits) for kind, digits in found)
    return top, TEXT_SCALE[top]


def text_kind(node, rc):
    """(kind, digits) of a date or time value for D23 (``kind_of``, also before P9 has typed the value): the result
    type of CASE / IIF / COALESCE / ISNULL over date values, TODATETIMEOFFSET and AT TIME ZONE, and the FROMPARTS
    functions with a precision; (None, None) for a value that is not a date or time value."""
    found = _branch_kinds(node, rc) if _value_branches(node) is not None else None
    if found:
        return _union_kind(found)
    name = tsql_name(node)
    if name in FROM_PARTS_KINDS and node.expressions:
        digits = _int_value(node.expressions[-1])
        if digits is not None and 0 <= digits <= 7:
            return FROM_PARTS_KINDS[name], digits
    if name == "TODATETIMEOFFSET" and node.expressions or isinstance(node, exp.AtTimeZone):
        source = node.expressions[0] if name == "TODATETIMEOFFSET" else node.this
        kind, digits = kind_of(source, rc)
        if kind is not None and kind != "time":
            return "datetimeoffset", OFFSET_DIGITS.get(kind, digits)
    return kind_of(node, rc)


def _inexact(node, rc):
    """True for a CASE / IIF / COALESCE whose result has more than 3 digits and has a datetime value: SQL Server
    converts the datetime value to its exact k/300 s fraction (.997 -> .9966667), which the text here does not."""
    found = _branch_kinds(node, rc) if _value_branches(node) is not None else None
    if not found:
        return False
    kind, digits = _union_kind(found)
    return kind in ("datetime2", "datetimeoffset") and digits > 3 and any(k == "datetime" for k, _ in found)


def text_size(kind, digits):
    """Length of the SQL Server text of a date or time value without a style."""
    fraction = digits + 1 if digits else 0
    return {"date": 10, "datetime": 19, "smalldatetime": 19, "datetime2": 19 + fraction, "time": 8 + fraction,
            "datetimeoffset": 26 + fraction}[kind]


def date_text(x, kind, digits, rc, node=None):
    """D23 pieces of the SQL Server text of a date or time value ``x`` without a style (SQL Server 2022 measured:
    CAST, CONVERT, TRY_CAST, TRY_CONVERT, CONCAT, CONCAT_WS and LEN give the same text):

    * date: yyyy-mm-dd;
    * datetime and smalldatetime: style 0, mon dd yyyy hh:miAM (the day and the hour padded with a blank);
    * datetime2(n): yyyy-mm-dd hh:mi:ss and n fraction digits (style 121; 7 by default, PostgreSQL W09);
    * time(n): hh:mi:ss and n fraction digits (Oracle: from the D15 text of the value);
    * datetimeoffset(n): yyyy-mm-dd hh:mi:ss, n digits, a blank and the offset +hh:mm (PostgreSQL: from the wall
      and delta forms of D22; a value without them is R42, the offset of a timestamptz is not kept).

    Returns None after a refusal."""
    if kind == "date":
        return ["TO_CHAR(", x, ", 'YYYY-MM-DD')"]
    if kind in ("datetime", "smalldatetime"):
        return style_sql(x, 0, kind, digits, rc)
    if kind == "datetime2":
        return style_sql(x, 121, kind, digits, rc)
    if kind == "time":
        return time_style_sql(x, 114, digits, rc)
    if kind != "datetimeoffset":
        return None
    fraction = _fraction("datetimeoffset", digits, ".", rc)
    if rc.oracle:
        return ["TO_CHAR(", x, ", 'YYYY-MM-DD HH24:MI:SS", fraction, " TZH:TZM')"]
    wall, delta = _form(x, "wall"), _form(x, "delta")
    if wall is None or delta is None:
        rc.refuse("R42", node=node if node is not None else x)
        return None
    return ["TO_CHAR(", wall, ", 'YYYY-MM-DD HH24:MI:SS", fraction, "') || ' ' || ", _offset_text(["(", delta, ")"])]


TEXT_NAMES = {T.VARCHAR: "varchar", T.NVARCHAR: "nvarchar", T.CHAR: "char", T.NCHAR: "nchar"}


def _parser_text_cast(node):
    """The CAST(x AS TEXT) that the SQLGlot T-SQL parser puts around the argument of LEN, LEFT and RIGHT (the
    ``parser_text_cast`` of the X rules): the implicit conversion of SQL Server, not a CAST of the user."""
    return isinstance(node, exp.Cast) and node.to.this == T.TEXT and node.arg_key == "this" \
        and isinstance(node.parent, (exp.Length, exp.Left, exp.Right))


def _text_mark(value, dtype, kind, digits):
    new = DateText(this=value, to=dtype)
    new.meta["tsql_text_kind"] = (kind, digits)
    new.type = dtype.copy() if dtype is not None else exp.DataType.build("varchar(%d)" % text_size(kind, digits),
                                                                         dialect="tsql")
    return new


def d23_mark(node, rc):
    """P8 for D23: a conversion of a date or time value to a text type without a style -> DateText (resolved by D23
    in P9, after the value itself is translated); the date and time arguments of CONCAT and CONCAT_WS and the value of
    LEN / LEFT / RIGHT (SQL Server converts them the same way) -> DateText of the whole text. CAST to text or ntext is
    R25 (SQL Server Msg 529)."""
    if isinstance(node, (exp.Concat, exp.ConcatWs)):
        changed = False
        for arg in list(node.expressions):
            kind, digits = text_kind(arg, rc)
            if kind is not None and not isinstance(arg, DateText):
                holder = exp.Null()
                arg.replace(holder)
                holder.replace(_text_mark(arg, None, kind, digits))
                changed = True
        return node if changed else None
    value, dtype, style, safe = _cast_parts(node)
    if style is not None or not isinstance(dtype, exp.DataType) or dtype.this not in TEXT_TYPES or value is None:
        return None
    kind, digits = text_kind(value, rc)
    if kind is None:
        return None
    if _parser_text_cast(node):
        return _text_mark(value, None, kind, digits)
    if dtype.this == T.TEXT:
        rc.refuse("R25", node=node, detail="CAST of a %s value to text or ntext (SQL Server Msg 529: the explicit "
                                           "conversion is not allowed); use varchar(max)" % kind)
        return None
    return _text_mark(value, dtype, kind, digits)


def _fit_text(pieces, kind, digits, dtype, rc):
    """The text in the text type ``dtype``: cut to its length (SQL Server cuts a date text without an error, also in
    a write), char and nchar padded with blanks, no length 30; max (and None, the whole text) keep the text."""
    size = text_size(kind, digits)
    if dtype is None:
        return _node(pieces, "varchar(%d)" % size, atomic=True)
    name = TEXT_NAMES[dtype.this]
    length = text_length(dtype)
    if length == "max":
        return _node(pieces, "%s(%d)" % (name, size), atomic=True)
    length = 30 if length is None else length
    if size > length:
        pieces, size = ["SUBSTR(", _node(pieces, atomic=True), ", 1, %d)" % length], length
    if name in ("char", "nchar") and size < length:
        target = ("CHAR(%d CHAR)" if name == "char" else "NCHAR(%d)") if rc.oracle else "CHAR(%d)"
        pieces = ["CAST(", _node(pieces, atomic=True), " AS %s)" % (target % length)]
    return _node(pieces, "%s(%d)" % (name, length), atomic=True)


def _d23(node, rc, value, dtype):
    kind, digits = text_kind(value, rc)
    if kind is None:
        kind, digits = node.meta_get("tsql_text_kind") or (None, None)
    if kind is None:
        return None
    if _inexact(value, rc):
        rc.refuse("R25", node=node, detail="text of a CASE or COALESCE of datetime and %s(%d) values (SQL Server "
                                           "converts the datetime value to its exact fraction)" % (kind, digits))
        return None
    pieces = date_text(value, kind, digits, rc, node=node)
    if pieces is None:
        return None
    return _fit_text(pieces, kind, digits, dtype, rc)


def d23_text(node, rc):
    """D23: a DateText of P8 -> the SQL Server text of its value (``date_text``) in its text type (``_fit_text``)."""
    return _d23(node, rc, node.this, node.args.get("to"))


def d23_cast(node, rc):
    """D23 in P9: a conversion to text without a style of a value whose date or time type P9 tells (the result of a
    D rule: TODATETIMEOFFSET, AT TIME ZONE, TIMEFROMPARTS) and that X09 left (time, datetimeoffset)."""
    if node.meta_get("tsql_made") is not None or _parser_text_cast(node):
        return None
    value, dtype, style, safe = _cast_parts(node)
    if style is not None or not isinstance(dtype, exp.DataType) or dtype.this not in TEXT_NAMES or value is None:
        return None
    if text_kind(value, rc)[0] is None:
        return None
    with tsql_owner.owner_scope("date"):
        return _d23(node, rc, value, dtype)


# -- D18: FORMAT(date, .NET pattern [, culture]) -----------------------------------------------------------------------

STANDARD_FORMATS = {
    "us": {"d": "M/d/yyyy", "D": "dddd, MMMM d, yyyy", "t": "h:mm tt", "T": "h:mm:ss tt", "g": "M/d/yyyy h:mm tt",
           "G": "M/d/yyyy h:mm:ss tt", "f": "dddd, MMMM d, yyyy h:mm tt", "F": "dddd, MMMM d, yyyy h:mm:ss tt",
           "M": "MMMM d", "m": "MMMM d", "Y": "MMMM yyyy", "y": "MMMM yyyy", "s": "yyyy-MM-dd'T'HH:mm:ss"},
    "gb": {"d": "dd/MM/yyyy", "D": "dd MMMM yyyy", "t": "HH:mm", "T": "HH:mm:ss", "g": "dd/MM/yyyy HH:mm",
           "G": "dd/MM/yyyy HH:mm:ss", "f": "dd MMMM yyyy HH:mm", "F": "dd MMMM yyyy HH:mm:ss", "M": "d MMMM",
           "m": "d MMMM", "Y": "MMMM yyyy", "y": "MMMM yyyy", "s": "yyyy-MM-dd'T'HH:mm:ss"},
}
# FORMAT cultures (SQL Server 2022 measured): en-US and en-GB in any letter case; without a culture the language of
# the session (us_english en-US, british en-GB); '' and 'invariant' raise Msg 9818 (R36).
CULTURES = {"en-us": "us", "en-gb": "gb"}
LANGUAGE_CULTURE = {"british": "gb"}
# (.NET letter, count) -> (format element, padding "pad" | "nopad" | "any", names)
NET_ELEMENTS = {("y", 1): ("YY", "nopad", False), ("y", 2): ("YY", "pad", False), ("M", 1): ("MM", "nopad", False),
                ("M", 2): ("MM", "pad", False), ("M", 3): ("Mon", "any", True), ("M", 4): ("Month", "nopad", True),
                ("d", 1): ("DD", "nopad", False), ("d", 2): ("DD", "pad", False), ("d", 3): ("Dy", "any", True),
                ("d", 4): ("Day", "nopad", True), ("H", 1): ("HH24", "nopad", False), ("H", 2): ("HH24", "pad", False),
                ("h", 1): ("HH12", "nopad", False), ("h", 2): ("HH12", "pad", False), ("m", 1): ("MI", "nopad", False),
                ("m", 2): ("MI", "pad", False), ("s", 1): ("SS", "nopad", False), ("s", 2): ("SS", "pad", False),
                ("t", 2): ("AM", "any", True)}
NET_LETTERS = "dMyHhmsftFzgK"


def net_tokens(pattern):
    """The tokens of a .NET custom date pattern: ("elem", letter, count) and ("text", text); None when the pattern
    has an unclosed quote."""
    out, i = [], 0
    while i < len(pattern):
        c = pattern[i]
        if c in "'\"":
            j = pattern.find(c, i + 1)
            if j < 0:
                return None
            out.append(("text", pattern[i + 1:j]))
            i = j + 1
        elif c == "\\":
            out.append(("text", pattern[i + 1:i + 2]))
            i += 2
        elif c == "%":
            i += 1
        elif c in NET_LETTERS:
            j = i
            while j < len(pattern) and pattern[j] == c:
                j += 1
            out.append(("elem", c, j - i))
            i = j
        else:
            out.append(("text", c))
            i += 1
    return out


def _element(letter, count, rc):
    """(element, padding, names, fraction) of a .NET specifier run, or None."""
    if letter == "y" and count >= 3:
        return "YYYY", "pad", False, False
    if letter in "Md" and count > 4:
        count = 4
    if letter == "f" and 1 <= count <= 7:
        if rc.postgres and count == 7:
            rc.warn("W09", rule="D18")
            return 'FF6"0"', "any", False, True
        return "FF%d" % count, "any", False, True
    found = NET_ELEMENTS.get((letter, count))
    return (found + (False,)) if found else None


def format_mask(pattern, rc):
    """The Oracle or PostgreSQL TO_CHAR mask of a .NET custom pattern: (mask, names, fraction), or None.

    Oracle FM is a toggle (each FM switches padding for the rest of the mask), PostgreSQL FM applies to the next
    element only; text is double-quoted (the FORMAT token map)."""
    tokens = net_tokens(pattern)
    if tokens is None:
        return None
    mask, names, fraction, padded = [], False, False, True
    for token in tokens:
        if token[0] == "text":
            text = token[1]
            if '"' in text:
                return None
            mask.append('"%s"' % text if re.search(r"[A-Za-z0-9]", text) else text)
            continue
        found = _element(token[1], token[2], rc)
        if found is None:
            return None
        element, padding, has_names, has_fraction = found
        names, fraction = names or has_names, fraction or has_fraction
        if rc.oracle:
            if padding != "any" and (padding == "pad") != padded:
                mask.append("FM")
                padded = padding == "pad"
            mask.append(element)
        else:
            mask.append(("FM" if padding == "nopad" else "") + element)
    return "".join(mask), names, fraction


def d18_format(node, rc):
    """D18: FORMAT(date, '.NET pattern' [, culture]) -> TO_CHAR (en-US / en-GB; without a culture the language of
    the session; other cultures R36)."""
    if isinstance(node, exp.NumberToStr):
        value, pattern, culture = node.this, literal_text(node.args.get("format")), node.args.get("culture")
        if kind_of(value, rc)[0] not in DATE_KINDS:
            return None
    elif tsql_name(node) == FORMAT_NAME and len(node.expressions) >= 2:
        value, pattern = node.expressions[0], literal_text(node.expressions[1])
        culture = node.expressions[2] if len(node.expressions) > 2 else None
    else:
        return None
    if culture is None:
        culture_text = ""
        style = LANGUAGE_CULTURE.get(rc.session.get("language"), "us")
    else:
        culture_text = literal_text(culture)
        style = CULTURES.get(culture_text.lower()) if culture_text is not None else None
    if style is None:
        rc.refuse("R36", node=node, culture=culture_text if culture_text is not None else culture.sql())
        return None
    if pattern is None:
        rc.refuse("R36", node=node, message="FORMAT needs a literal date pattern here.")
        return None
    custom = STANDARD_FORMATS[style].get(pattern) if len(pattern) == 1 else pattern
    built = format_mask(custom, rc) if custom else None
    if built is None:
        rc.refuse("R36", node=node, message="This FORMAT date pattern is not supported: '%s'." % pattern)
        return None
    mask, names, fraction = built
    x = _value(value, rc)
    if rc.postgres:
        x = _pg_wall(x)
    source = _ts_if_date(x, rc) if fraction else x
    nl = (", " + NL) if rc.oracle and names else ""
    return _node(["TO_CHAR(", source, ", ", _q(mask), nl, ")"], "nvarchar(4000)", atomic=True)


# -- D20: ISDATE -----------------------------------------------------------------------------------------------------------

# ISDATE takes text, datetime and smalldatetime; a date, datetime2, datetimeoffset or time value raises Msg 8116
# (SQL Server 2022 measured).
ISDATE_VALUE_KINDS = ("datetime", "smalldatetime")


def d20_isdate(node, rc):
    """D20: ISDATE(x): a literal is decided now (L01 parser, datetime mode, >= 1753); a text column uses the D17
    parse; a datetime or smalldatetime value is 1 (0 for NULL); another date/time value is R25 (Msg 8116). A number
    is the text that SQL Server reads (its varchar text: ISDATE(20200101) is 1, ISDATE(20200101.0) and
    ISDATE(CAST(20200101 AS money)) are 0, measured): an int value takes its text (X10 ``to_text``; PostgreSQL had no
    TRIM of an integer, Oracle TRIM of a NUMBER dropped the decimal places), another number is R25."""
    if tsql_name(node) != "ISDATE" or len(node.expressions) != 1:
        return None
    value = node.expressions[0]
    dateformat = rc.session.get("dateformat", "mdy")
    mode = strdt_mode("datetime", None, dateformat)
    if isinstance(value, exp.Null):
        return set_type(exp.Literal.number(0), "int")
    from . import tsql_expr
    number = tsql_expr.kind_of(value)
    if number == "int":
        value = tsql_expr.to_text(value, rc)
    elif number in NUMBER_DATE_KINDS:
        rc.refuse("R25", node=node, detail="ISDATE of a %s value (SQL Server reads the varchar text of the number, "
                                           "which this translation builds for an int value only)" % number)
        return None
    kind = kind_of(value, rc)[0]
    if kind is not None and kind not in ISDATE_VALUE_KINDS:
        # SQL Server 2022: Msg 8116 "Argument data type .. is invalid for argument 1 of isdate function" (an Oracle
        # time value is a text literal here: its T-SQL type decides)
        rc.refuse("R25", node=node, detail="ISDATE of a %s value (SQL Server Msg 8116)" % kind)
        return None
    text = literal_text(value)
    if text is not None and kind is None:
        if unmeasured_dateformat(dateformat, None, "datetime", rc, node, text):
            return None
        moment = parse_moment(text, mode) if text.strip(" ") else None
        return set_type(exp.Literal.number(1 if moment is not None and moment.when.year >= 1753 else 0), "int")
    if kind in ISDATE_VALUE_KINDS:
        return _node(["CASE WHEN ", value, " IS NULL THEN 0 ELSE 1 END"], "int", atomic=True)
    if unmeasured_dateformat(dateformat, None, "datetime", rc, node):
        return None
    rc.warn("W10", rule="D20")
    p = strdt_node(value, mode, rc, strict=False, digits=3)
    blank = ["TRIM(", value.copy(), ") IS NULL"] if rc.oracle else ["TRIM(", value.copy(), ") = ''"]
    return _node(["CASE WHEN ", blank, " THEN 0 WHEN ", p, " >= TIMESTAMP '1753-01-01 00:00:00' THEN 1 ELSE 0 END"],
                 "int", atomic=True)


# -- registration ---------------------------------------------------------------------------------------------------------

CASTS = (exp.Cast, exp.TryCast, exp.Convert)

PREPASS_RULES = [
    Rule("D07", d07_prepass, name="DATEPART weekday and week"),
    Rule("D18", d18_prepass, name="FORMAT dates"),
]

LITERAL_RULES = [
    Rule("D19", d19_parse, nodes=(exp.Anonymous,), name="PARSE / TRY_PARSE"),
    Rule("D18", d18_restore, nodes=(exp.Anonymous,), name="FORMAT dates"),
    Rule("L01", l01_cast, nodes=CASTS, name="date literals"),
    Rule("L01", l01_literal, nodes=(exp.Literal, exp.National), name="date literals"),
    Rule("D16", d16_mark, nodes=(exp.Convert,), name="CONVERT date styles"),
    Rule("D23", d23_mark, nodes=CASTS + (exp.Concat, exp.ConcatWs), name="date and time to text"),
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
