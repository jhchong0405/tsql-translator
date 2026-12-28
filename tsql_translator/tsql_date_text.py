import datetime as dt
import functools
import itertools
import re
from decimal import Decimal, InvalidOperation
from typing import Callable, NamedTuple

from sqlglot import exp

from .tsql_base import (FROM_PARTS, T, TEXT_TYPES, fraction_digits, int_literal, set_type, str_literal, tsql_name,
                        unparen)
from .tsql_date_nodes import NL, PART_NAMES, RAISE_TEXT, T0, _node, _q, o_raise, o_round
from .tsql_facts import one_space
from .tsql_literals import typed_literal
from .tsql_nodes import folded_number, own_parts


def part_of(node):
    """The canonical T-SQL datepart of a unit node (Var, Column, Identifier, Literal) or text, or None."""
    if node is None:
        return None
    name = node if isinstance(node, str) else node.name
    return PART_NAMES.get((name or "").strip("[]").lower())


# -- L01: the SQL Server string -> date/time parser ----------------------------------------------------------------

def strdt_mode(target="datetime", style=None, dateformat="mdy"):
    """Parse mode of a T-SQL string -> date/time conversion, measured on SQL Server 2022 (CU26).

    order: day/month order of n/n/yy[yy] forms (None = rejected); ymd: reading of yyyy-n-n forms ('ymd', 'ydm',
    None = rejected); t: ISO yyyy-mm-ddThh:mi:ss accepted; z: trailing Z accepted; frac: maximum fraction digits;
    yy4: n/n/yyyy needs a 4-digit year; strict: yyyy-mm-dd only (no other separators, no time); basic: yyyymmdd;
    alpha: month names; yy: yy/mm/dd (styles 2 and 11). The fraction limits are ``FRACTION_DIGITS``. unread: the names
    in ``UNREAD_FORMS`` of the date forms that SQL Server documents and no branch of the mode reads."""
    if style == 0:
        style = None
    mode = _measured_mode(target, style, dateformat)
    unread = ["month"] if mode["alpha"] else []
    if target not in ("datetime", "smalldatetime"):
        unread.append("zulu")
    mode["yy"] = style in (2, 11)
    if mode["yy"]:
        mode.update(order=None, ymd=None)
    if style in FOUR_DIGIT_STYLES:
        mode["yy4"] = True
    if mode["order"] and not mode["yy4"]:
        unread.append("short_year")
    if style is not None and style not in MEASURED_STYLES:
        unread.append("numeric")
    mode["unread"] = tuple(unread)
    return mode


def _measured_mode(target, style, dateformat):
    new_type = target in ("date", "datetime2", "datetimeoffset", "time")
    mdy = {1, 101, 10, 110}
    dmy = {3, 103, 4, 104, 5, 105}
    ymd = {111, 11, 120, 20, 121, 21, 126, 127, 102, 2, 23}
    m = dict(order=None, ymd=None, t=True, z=True, frac=FRACTION_DIGITS["new" if new_type else "old"],
             yy4=style is not None and style >= 100, strict=False, basic=True, alpha=True, old=not new_type)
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


# CONVERT styles of a text -> date/time conversion (D17: every style goes through ``strdt_mode``). The modes of
# ``MEASURED_STYLES`` were measured (the "String -> date/time parse modes" table, 106 by dates/convert_string_style);
# the other text styles take the generic mode of ``strdt_mode`` (as 112: month names, yyyymmdd, year, time), which reads
# no numeric date. Style 0 is the
# conversion without a style. Styles 22 and 25 were not run and are refused (R25); 130 and 131 (Hijri) are
# R39.
PARSE_STYLES = frozenset(set(range(0, 15)) | {20, 21, 23} | set(range(100, 115)) | {120, 121, 126, 127})
MEASURED_STYLES = PARSE_STYLES - {6, 7, 8, 9, 12, 13, 14, 107, 108, 113, 114}
FOUR_DIGIT_STYLES = (20, 21, 23)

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
    """POSIX regex of a time of day as the literal grammar reads it (``_parse_time``): h:mi[:ss[fraction]] on the
    24-hour clock, or h[:mi[:ss[fraction]]] with AM or PM. SQL Server 2022 measured: a minute and a second of one
    or two digits ('13:5', '1:45:5PM'); the hour alone with the mark ('Feb 29 2024 1PM' is 13:00, '12AM' 00:00); with
    AM the hour 0 to 12, with PM the hour 1 to 23 ('13PM' and '13:45PM' are 13:00 and 13:45; '0PM', '0:45PM' and
    '13AM' are Msg 241)."""
    clock = "(:%s(:%s%s?)?)?" % (_M1, _M1, _frac_re(frac))
    return "(%s:%s(:%s%s?)?|(%s%s *[Aa]|%s%s *[Pp])[Mm])" % (_HH, _M1, _M1, _frac_re(frac), _H12, clock, _HPM, clock)


def _no_tail(mode):
    return ""


def _iso_tail(mode):
    return "T%s:%s:%s([.][0-9]{1,%d})?%s" % (_HH2, _MS, _MS, mode["frac"], "Z?" if mode["z"] else "")


def _time_tail(mode):
    return "( +%s)?" % _clock_re(mode["frac"])


def _time_only(mode):
    return _clock_re(mode["frac"])


def _wide_time(mode):
    clock = _clock_re(mode["frac"]).replace(_M1, "0?" + _M1)
    for hour in (_HH, _H12, _HPM):
        clock = clock.replace(hour, "0?" + hour)
    return "(%s|%s:%s(:%s%s?)?Z)" % (clock, _HH, _M1, _M1, _frac_re(mode["frac"]))


class TextForm(NamedTuple):
    kind: str
    mode: dict
    date: str = ""
    tail: Callable = _time_tail
    fields: tuple = ()
    century: str = ""
    oracle: str = ""
    postgres: tuple = ()
    literal: bool = False


YEAR_MONTH_DAY = ("year", "month", "day")
YEAR_DAY_MONTH = ("year", "day", "month")
MONTH_DAY_YEAR = ("month", "day", "year")
DAY_MONTH_YEAR = ("day", "month", "year")
ISO_DATE = "[0-9]{4}-[0-9]{2}-[0-9]{2}"
DAY, WORD, YEAR = "[0-9]{1,2}", "[A-Za-z]{3,9}", "[0-9]{4}"
COMMA = " *(, *)?"
DAY_MONTH = "%s( *%s%s|-%s-|/%s/|[.]%s[.])" % (DAY, WORD, COMMA, WORD, WORD, WORD)
MONTH_DAY = "%s *%s( +| *, *)" % (WORD, DAY)


def _numeric_form(kind, mode, fields, century="", decade=""):
    year, digits = (decade + "[0-9]", "[0-9]{%d}" % (4 - len(century))) if century else (YEAR, YEAR)
    groups = "[-/.]".join("(%s)" % (digits if field == "year" else DAY) for field in fields)
    places = tuple(fields.index(field) + 1 for field in YEAR_MONTH_DAY)
    letters = {"year": "RR" if century else "YYYY", "month": "MM", "day": "DD"}
    return TextForm(kind, mode, "[-/.]".join(year if field == "year" else DAY for field in fields),
                    _time_tail, fields, century, "-".join(letters[field] for field in fields),
                    ("^" + groups, century + "\\%d-\\%d-\\%d" % places))


TEXT_FORMS = (
    TextForm("iso_t", {"t": True}, ISO_DATE, _iso_tail, YEAR_MONTH_DAY),
    TextForm("basic", {"basic": True}, "[0-9]{8}", fields=YEAR_MONTH_DAY, oracle="YYYYMMDD"),
    TextForm("basic20", {"basic": True}, "[0-4][0-9]{5}", _time_tail, YEAR_MONTH_DAY, "20", "RRMMDD",
             ("^([0-9]{6})", "20\\1")),
    TextForm("basic19", {"basic": True}, "[5-9][0-9]{5}", _time_tail, YEAR_MONTH_DAY, "19", "RRMMDD",
             ("^([0-9]{6})", "19\\1")),
    _numeric_form("ymd", {"ymd": "ymd", "strict": True}, YEAR_MONTH_DAY)._replace(date=ISO_DATE, tail=_no_tail),
    _numeric_form("ymd", {"ymd": "ymd", "strict": False}, YEAR_MONTH_DAY),
    _numeric_form("ydm", {"ymd": "ydm"}, YEAR_DAY_MONTH),
    _numeric_form("ymd20", {"yy": True}, YEAR_MONTH_DAY, "20", "[0-4]"),
    _numeric_form("ymd19", {"yy": True}, YEAR_MONTH_DAY, "19", "[5-9]"),
    _numeric_form("ymd200", {"yy": True}, YEAR_MONTH_DAY, "200"),
    _numeric_form("mdy4", {"order": "mdy"}, MONTH_DAY_YEAR),
    _numeric_form("mdy20", {"order": "mdy", "yy4": False}, MONTH_DAY_YEAR, "20", "[0-4]"),
    _numeric_form("mdy19", {"order": "mdy", "yy4": False}, MONTH_DAY_YEAR, "19", "[5-9]"),
    _numeric_form("dmy4", {"order": "dmy"}, DAY_MONTH_YEAR),
    _numeric_form("dmy20", {"order": "dmy", "yy4": False}, DAY_MONTH_YEAR, "20", "[0-4]"),
    _numeric_form("dmy19", {"order": "dmy", "yy4": False}, DAY_MONTH_YEAR, "19", "[5-9]"),
    TextForm("mon", {"alpha": True}, "[A-Za-z]{3,9} +[0-9]{1,2},? +[0-9]{4}", fields=MONTH_DAY_YEAR,
             oracle="Mon DD YYYY"),
    # PostgreSQL reads '3 Feb 2024' and '03-Feb-2024', not '3-Feb 2024' (one separator form for the day month year)
    TextForm("dmon", {"alpha": True}, "[0-9]{1,2}[ -][A-Za-z]{3,9}[ ,-]+[0-9]{4}", fields=DAY_MONTH_YEAR,
             oracle="DD Mon YYYY", postgres=("^([0-9]{1,2})[ -]+([A-Za-z]{3,9})[ ,-]+", "\\1 \\2 ")),
    TextForm("ymon", {"alpha": True}, "[0-9]{4} +[A-Za-z]{3,9} +[0-9]{1,2}", fields=YEAR_MONTH_DAY,
             oracle="YYYY Mon DD"),
    TextForm("mon20", {"alpha": True}, MONTH_DAY + "[0-4][0-9]", _time_tail, MONTH_DAY_YEAR, "20", literal=True),
    TextForm("mon19", {"alpha": True}, MONTH_DAY + "[5-9][0-9]", _time_tail, MONTH_DAY_YEAR, "19", literal=True),
    TextForm("dmon20", {"alpha": True}, DAY_MONTH + "[0-4][0-9]", _time_tail, DAY_MONTH_YEAR, "20", literal=True),
    TextForm("dmon19", {"alpha": True}, DAY_MONTH + "[5-9][0-9]", _time_tail, DAY_MONTH_YEAR, "19", literal=True),
    TextForm("dmon200", {"alpha": True}, DAY_MONTH + "[0-9]", _time_tail, DAY_MONTH_YEAR, "200", literal=True),
    TextForm("month_year", {"alpha": True}, WORD + COMMA + YEAR, fields=("month", "year"), literal=True),
    TextForm("year_month", {"alpha": True}, YEAR + " *" + WORD, fields=("year", "month"), literal=True),
    TextForm("day_month_year", {"alpha": True}, DAY_MONTH + YEAR, fields=DAY_MONTH_YEAR, literal=True),
    TextForm("month_day_year", {"alpha": True}, MONTH_DAY + YEAR, fields=MONTH_DAY_YEAR, literal=True),
    TextForm("month_year_day", {"alpha": True}, "%s +%s +%s" % (WORD, YEAR, DAY), fields=("month", "year", "day"),
             literal=True),
    TextForm("year_month_day", {"alpha": True}, "%s *%s *%s" % (YEAR, WORD, DAY), fields=YEAR_MONTH_DAY, literal=True),
    TextForm("year_day_month", {"alpha": True}, "%s +%s +%s" % (YEAR, DAY, WORD), fields=YEAR_DAY_MONTH, literal=True),
    TextForm("day_year_month", {"alpha": True}, "%s +%s +%s" % (DAY, YEAR, WORD), fields=("day", "year", "month"),
             literal=True),
    TextForm("year_month", {"alpha": True, "old": True}, "%s-%s" % (YEAR, WORD), fields=("year", "month"),
             literal=True),
    TextForm("day_month_year", {"alpha": True, "old": True}, "%s, +%s +%s" % (DAY, WORD, YEAR), fields=DAY_MONTH_YEAR,
             literal=True),
    TextForm("year_month_day", {"alpha": True, "old": True}, "%s +%s, +%s" % (YEAR, WORD, DAY), fields=YEAR_MONTH_DAY,
             literal=True),
    TextForm("year", {}, "[0-9]{4}", _no_tail, ("year",)),
    TextForm("time", {}, tail=_time_only),
    TextForm("wide_time", {"old": True}, tail=_wide_time, literal=True),
)
FORMS = {form.kind: form for form in TEXT_FORMS}


def _text_forms(mode):
    """The branch table of a parse mode: (POSIX regex, form) pairs, in the order SQL Server tries them
    (o_strdt and p_strdt write one CASE branch per item, except a ``literal`` form, which only the literal
    parser reads: a text column raises for it, ``UNREAD_FORMS``)."""
    return _forms_of(tuple(mode.items()))


def _column_forms(mode):
    return [(rx, form) for rx, form in _text_forms(mode) if not form.literal]


@functools.lru_cache(maxsize=256)
def _forms_of(items):
    mode = dict(items)
    return tuple(("^%s%s$" % (form.date, form.tail(mode)), form) for form in TEXT_FORMS
                 if all(mode[key] == value for key, value in form.mode.items()))


def _oracle_branches(mode):
    if mode.get("net"):
        return _mode_branches(mode)
    out = []
    for _, group in itertools.groupby([form for _, form in _column_forms(mode)], lambda form: form.oracle or form.kind):
        forms = list(group)
        dates = forms[0].date if len(forms) == 1 else "(%s)" % "|".join(form.date for form in forms)
        out.append(("^%s%s$" % (dates, forms[0].tail(mode)), forms[0].kind))
    return out


# SET DATEFORMAT values whose numeric n/n/y parse modes were measured. Under ymd, ydm, myd
# and dym SQL Server reads the n/n/y forms in other ways (SQL Server 2022: '03/02/24' is 2003-02-24 under ymd and
# 2002-03-24 under myd; date '03/02/2024' fails under ydm): those texts are refused, not guessed.
MEASURED_DATEFORMATS = ("mdy", "dmy")
_DF_NUMERIC = re.compile(r"[0-9]{1,2}[-/.][0-9]{1,2}[-/.][0-9]{2,4}(?![0-9])")


def unmeasured_dateformat(dateformat, style, kind, rc, node, text=None):
    """True (after R25) when the reading of a text depends on a SET DATEFORMAT whose n/n/y forms were not measured:
    a numeric n/n/y text, or a text column (``text`` None)."""
    if style not in (None, 0) or dateformat in MEASURED_DATEFORMATS:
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
    return [(rx, form.kind) for rx, form in _column_forms(mode)]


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
    datetime2(7) precision) and ``nanos`` the nanoseconds after the ticks (the 8th and 9th fraction digits of a text:
    0 to 99), kept until the value is rounded to its type."""
    when: dt.datetime
    ticks: int = 0
    nanos: int = 0


TICKS = 10_000_000
MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december")
_TIME_PARTS = re.compile(r"([0-9]{1,3})(?::([0-9]{1,3})(?::([0-9]{1,3})(?:([.:])([0-9]+))?)?)? *([AaPp][Mm])?")


def _month(word):
    word = word.lower()
    for number, name in enumerate(MONTHS, 1):
        if word in (name, name[:3]):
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


def _date_values(form, date):
    runs = re.findall("[0-9]+|[A-Za-z]+", date)
    if len(runs) < len(form.fields):
        runs = [date[:-4], date[-4:-2], date[-2:]]
    found = dict(zip(form.fields, runs))
    month = found.get("month", "1")
    return (int(form.century + found.get("year", "1900")), _month(month) if month.isalpha() else int(month),
            int(found.get("day", "1")))


def _moment_of(form, text):
    date = re.match(form.date, text).group()
    clock = text[len(date):].strip(" TZ")
    hour, minute, second, ticks, nanos = _parse_time(clock) if clock else (0, 0, 0, 0, 0)
    return Moment(dt.datetime(*_date_values(form, date), hour, minute, second), ticks, nanos)


CONTROL = re.compile("[\x00-\x1f]")


def plain_blanks(text, old):
    return text if old else text.replace("\t", " ")


def parse_moment(text, mode):
    """L01: the Moment of a T-SQL date/time text under ``mode`` (``strdt_mode``), or None where SQL Server raises
    Msg 241 (or TRY_ returns NULL). The first branch whose regex matches decides, as in SQL Server."""
    if text is None:
        return None
    s = plain_blanks(text, mode["old"])
    if not mode["old"] and REJECTED_T.match(s):
        return None
    s = BLANK_BEFORE_Z.sub("Z", s.strip(" "))
    if s == "":
        return Moment(dt.datetime(1900, 1, 1))
    for rx, form in _text_forms(mode):
        if re.fullmatch(rx, s):
            try:
                return _moment_of(form, s)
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
        return Moment(dt.datetime(1900, 1, 1, 23, 59, 59), TICKS - 10 ** (7 - digits))
    return rounded


def _largest(digits):
    """The largest datetime2(n) value."""
    return Moment(dt.datetime(9999, 12, 31, 23, 59, 59), TICKS - 10 ** (7 - digits))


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
        return Moment(whole)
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
    """PostgreSQL keeps microseconds: the 7th digit is cut (L01), with W09 when it was not zero. ``bound``: the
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
    moved = _plus_seconds(Moment(base), seconds)
    return moved._replace(ticks=ticks) if moved is not None else None


LARGEST = _largest(7)


# -- value kinds: T-SQL type and Oracle storage of a date/time node ------------------------------------------------

CLOCKS = {"GETDATE": ("datetime", 3), "SYSDATETIME": ("datetime2", 7), "GETUTCDATE": ("datetime", 3),
          "SYSUTCDATETIME": ("datetime2", 7)}
DATE_TYPE_NAMES = ("date", "datetime", "smalldatetime", "datetime2", "datetimeoffset")
DATE_TIME_KINDS = DATE_TYPE_NAMES + ("time",)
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
    kind = dtype.this
    if kind == T.DATE:
        return "date", 0
    if kind == T.DATETIME:
        return "datetime", 3
    if kind == T.SMALLDATETIME:
        return "smalldatetime", 0
    if kind in (T.DATETIME2, T.TIMESTAMP, T.TIMESTAMPNTZ):
        return "datetime2", fraction_digits(dtype)
    if kind == T.TIME:
        return "time", fraction_digits(dtype)
    if kind in (T.TIMESTAMPTZ, T.TIMESTAMPLTZ):
        return "datetimeoffset", fraction_digits(dtype)
    return None, None


def type_text(kind, digits):
    """The T-SQL type text of a kind ("datetime2(6)")."""
    if kind in ("datetime2", "time", "datetimeoffset"):
        return "%s(%d)" % (kind, digits)
    return kind


def _int_value(node):
    """The value of an integer literal (also ``-n``, and the number of a constant text), else None."""
    node, sign = folded_number(node), 1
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
        node = typed_literal("TIME", clock)
        node.meta["tsql_clock"] = moment
        return set_type(node, tsql_type)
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
    """The integer of a CONVERT style literal (also in parentheses), else None."""
    return _int_value(unparen(node)) if node is not None else None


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
DTO_OFFSET = re.compile(r"^(?P<dt>.*?)\s*(?:(?P<sign>[+-])(?P<h>[0-9]{1,2}):(?P<m>[0-9]{2})|(?P<z>Z))\s*$")
OFFSET_DATE = "[0-9]{4}-[0-9]{2}-[0-9]{2}"
BLANK_BEFORE_Z = re.compile("(?<=[0-9]) +Z$")
REJECTED_T = re.compile("(?: +%sT| *%sT[0-9:.]*(?: +[Z+-]|[+-][0-9]:))" % (OFFSET_DATE, OFFSET_DATE))
OFFSET_CLOCK = "[0-9]{1,2}:[0-9]{2}(:[0-9]{2}([.][0-9]+)?)?"
OFFSET_FORM = "^( *(%s[ T])?%s) *[+-]((0?[0-9]|1[0-3]):[0-5][0-9]|14:00) *$" % (OFFSET_DATE, OFFSET_CLOCK)
ODD_OFFSET_SHAPE = "^ *%s([ T]%s *| +)[+-][0-9]{1,2}:[0-9]{2} *$" % (OFFSET_DATE, OFFSET_CLOCK)
OFFSET_END = "[+-][0-9:]+ *$"
OFFSET_KINDS = ("date", "time", "datetime2")
OFFSET_MINUTES = 14 * 60


def offset_match(text):
    return None if CONTROL.search(text) or REJECTED_T.match(text) else DTO_OFFSET.match(one_space(text))


def offset_literal(sign, hours, minutes):
    """The offset ``+hh:mm`` of a datetimeoffset, or None outside the SQL Server range of -14:00 to +14:00."""
    return "%s%02d:%02d" % (sign, hours, minutes) if minutes < 60 and hours * 60 + minutes <= OFFSET_MINUTES else None


def offset_stripped(text):
    """The local part of a text in the datetimeoffset form (an ISO date and time or a time, then an offset +h:mm or
    +hh:mm in the SQL Server range: up to 13:59, or 14:00), as SQL Server reads it into date, time and datetime2
    (measured: '2024-02-29 13:45:10 +08:00' is 2024-02-29, 13:45:10 and 2024-02-29 13:45:10, '13:45 +08:00' is
    1900-01-01 and 13:45:00; +14:00, -14:00, +13:59 and +8:00 are read); None for another text, also for one with a
    T and a blank before it or before the offset, or an hour of one digit in the offset (``REJECTED_T``)."""
    found = re.fullmatch(OFFSET_FORM, text or "")
    return found.group(1) if found and not REJECTED_T.match(text) else None


def odd_literal(text, mode, kind):
    """True for a literal text that SQL Server reads and ``parse_moment`` does not (``odd_clock_tests``; the offset
    forms of date, time and datetime2 have their own refusal in ``_parse``)."""
    s = (text or "").strip(" ")
    if mode["old"] and re.fullmatch(ZULU_AFTER_DATE, s):
        return False
    tests = [t for t in odd_clock_tests(mode) if t != ODD_OFFSET]
    return any(re.search(t, s) for t in tests) or _unread_form(text, mode) is not None


def _unread_form(text, mode):
    s = (text or "").strip(" ")
    if any(re.fullmatch(rx, s) for rx, _ in _text_forms(mode)):
        return None
    date = re.sub(_clock_end(mode), "", one_space(s))
    bare = re.sub(MONTH_NAMES, MONTH_MARK, date, count=1, flags=re.IGNORECASE)
    if re.fullmatch(REJECTED_MONTHS if mode["old"] else REJECTED_NEW_MONTHS, bare):
        return None
    return next((name for name in mode["unread"] if re.fullmatch(UNREAD_FORMS[name].date, bare)), None)


def offset_error(text):
    """True for a text that SQL Server rejects for its offset: two offsets ('2024-02-29 13:45:10 +08:00 +00:00', '..
    +08:00Z'), an ISO date and time with an offset outside the range of ``offset_stripped``, or an ISO date, blanks and
    an offset without a time ('2024-02-29 +08:00')."""
    found = DTO_OFFSET.match(one_space(text or ""))
    if found and DTO_OFFSET.match(found.group("dt")):
        return True
    return bool(re.fullmatch(ODD_OFFSET_SHAPE, text or "")) and offset_stripped(text) is None


def _offset_local(value):
    """``REGEXP_REPLACE(value, OFFSET_FORM, '\\1')``: a text column read with ``offset_stripped`` at run time."""
    node = exp.Anonymous(this="REGEXP_REPLACE", expressions=[value, exp.Literal.string(OFFSET_FORM),
                                                             exp.Literal.string("\\1")])
    node.meta["tsql_raw"] = True
    return node


class Reading(NamedTuple):
    status: str
    text: str
    moment: Moment = None
    fitted: Moment = None


VALUE, REJECTED, OUT_OF_RANGE = "value", "rejected", "out of range"


def read_text(text, kind, digits, mode, parse_kind=None, local=False):
    """L01: what SQL Server makes of ``text`` converted to ``kind`` (``mode``: ``text_mode`` with the rules of
    ``parse_kind``). VALUE with the parsed moment and the moment rounded to the type, REJECTED (Msg 241;
    ``_unread_text`` tells the texts that SQL Server reads and this parser does not) or OUT_OF_RANGE (Msg 242). A text
    in the datetimeoffset form is read by its local part (``offset_stripped``, the ``text`` of the reading).
    ``local``: ``text`` is the local part of a datetimeoffset text, read with no offset of its own."""
    moment = None if local and DTO_OFFSET.match(one_space(text or "")) else parse_moment(text, mode)
    if moment is None and kind in OFFSET_KINDS and not local:
        stripped = offset_stripped(text)
        if stripped is not None:
            return read_text(stripped, kind, digits, mode, parse_kind, True)
    if moment is None:
        return Reading(REJECTED, text)
    fitted = fit(moment, kind, digits)
    if fitted is None or _outside_parse_kind(moment, kind, parse_kind):
        return Reading(OUT_OF_RANGE, text, moment)
    return Reading(VALUE, text, moment, fitted)


def _parse(text, kind, digits, style, dateformat, rc, safe, node=None, parse_kind=None, local=False, lazy=None):
    """L01: the literal node of ``text`` converted to ``kind`` (``read_text``, with SQL Server rounding to the type); a
    TRY_ conversion gives a typed NULL, else R50 (Msg 241).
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
    text = plain_blanks(text, mode["old"])
    reading = read_text(text, kind, digits, mode, parse_kind, local)
    if reading.status == VALUE:
        return literal_for(reading.fitted, kind, digits, rc)
    if reading.status == REJECTED and _unread_text(reading.text, mode, kind, node, rc, local or reading.text != text):
        return None
    if safe:
        return _typed_null(kind, digits, rc)
    if lazy is not None:
        return lazy_raise(reading.text, kind, digits, rc, lazy)
    rc.refuse("R50", node=node, text=reading.text)
    return None


def _unread_text(text, mode, kind, node, rc, local=False):
    """Refuse (R25) and give True for a text that SQL Server reads into ``kind`` and ``parse_moment`` does not: a date
    form of ``UNREAD_FORMS``, an odd time form (``odd_literal``), or a time zone offset that ``offset_stripped`` does
    not take. ``local``: the local part of a datetimeoffset text, where only the date forms count."""
    if CONTROL.search(plain_blanks(text or "", mode["old"])):
        return False
    form = _unread_form(text, mode)
    if form is not None:
        rc.refuse("R25", node=node, detail="the date text '%s' (%s) cannot be read here yet; write it as 'yyyymmdd' "
                  "or 'yyyymmdd hh:mi:ss'" % (text[:40], UNREAD_FORMS[form].meaning))
        return True
    if local:
        return False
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


def _outer(node):
    """(child, parent) of the literal ``node`` through its wrappers and parentheses: ``child`` is ``node`` or the
    outermost of them, ``parent`` the node that holds it."""
    child, parent = node, node.parent
    while isinstance(parent, WRAPPERS + (exp.Paren,)):
        child, parent = parent, parent.parent
    return child, parent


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


def _text_value(node):
    """True for a string literal typed with a T-SQL text type (the value of a varchar or nvarchar variable, V01)."""
    dtype = getattr(node, "type", None)
    return isinstance(dtype, exp.DataType) and dtype.this in TEXT_TYPES


def _time_value_text(node, rc):
    """True for the Oracle text of a time value (no TIME type there: the inner CAST to time, or a time variable,
    is the typed text literal '13:45:29.999'): a time value, not a text that SQL Server would parse."""
    return rc.oracle and isinstance(node, exp.Literal) and node.is_string and bool(node.meta_get("tsql_type")) \
        and not _text_value(node) and kind_of(node, rc)[0] == "time"


AMPM_PM = "^(.* )?(0?[1-9]|1[01])(:[0-9.:]+)? *[Pp][Mm]$"
AMPM_AM = "^(.* )?12(:[0-9.:]+)? *[Aa][Mm]$"
AMPM_HOUR_ONLY = "^((.* )?[0-9]{1,2}) *([AaPp][Mm])$"
ODD_WIDE = ("(^| )([0-9]{3,}(:[0-9]+){0,2}([.:][0-9]*)? *[AaPp][Mm]|[0-9]{3,}(:[0-9]+){1,2}([.:][0-9]*)?|"
            "[0-9]{1,2}:[0-9]{3,}(:[0-9]+)?([.:][0-9]*)?( *[AaPp][Mm])?|"
            "[0-9]{1,2}:[0-9]{1,2}:[0-9]{3,}([.][0-9]*)?( *[AaPp][Mm])?)$")
ODD_ZULU = "(^| )[0-9]{1,2}:[0-9]{1,2}(:[0-9]{1,2}([.:][0-9]*)?)? *[Zz] *$"
ODD_OFFSET = "[0-9] *[+-][0-9]{1,2}:[0-9]{2} *$"
ZULU_AFTER_DATE = "^[0-9]{4}-[0-9]{2}-[0-9]{2} +[0-9:.]+Z$"


MONTH_NAMES = ("(jan(uary)?|feb(ruary)?|mar(ch)?|apr(il)?|may|june?|july?|aug(ust)?|sep(tember)?|oct(ober)?|"
               "nov(ember)?|dec(ember)?)")
MONTH_MARK = "#"


class UnreadForm(NamedTuple):
    date: str
    meaning: str


REJECTED_MONTHS = "#-[0-9]{1,2}-([0-9]{2}){1,2}|#(-|[.] *)[0-9]{4}|#[0-9]{6}|[0-9]{4}, *# *[0-9]{1,2}"
REJECTED_NEW_MONTHS = REJECTED_MONTHS + "|[0-9]{4}-#|[0-9]{1,2}, *# *[0-9]{4}|[0-9]{4} *#, *[0-9]{1,2}"


def _month_form():
    parts = {"d": "[0-3]?[0-9]", "y": "([0-9]{1,2}|[0-9]{4})", "Y": "[0-9]{4}", "_": "[ ,./-]*", "+": "[ ,./-]+"}
    return "".join(parts.get(sign, sign) for sign in "(d(_#_y|+y_#)|#_(d+y|Y(+d)?)|Y(_#(_d)?|+d_#))")


def _day_first_form():
    parts = {"d": "[0-9]{1,2}", "m": "(0?[1-9]|1[0-2])", "Y": "[0-9]{4}", "y": "[0-9]{1,2}", "/": "[-/.]"}
    return "".join(parts.get(sign, sign) for sign in "(d/m/(Y|y)|d/d/m|Y/d/m|Y/d/dT[0-9:.]+Z?)")


UNREAD_FORMS = {
    "month": UnreadForm(_month_form(), "a month name with a short year, without a day, or in an order or with a "
                                       "separator that this parser does not know"),
    "zulu": UnreadForm("[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])Z", "a date with a Z"),
    "short_year": UnreadForm("[0-9]{1,2}([-/.][0-9]{1,2})[-/.][0-9]", "a numeric date with a year of one digit"),
    "numeric": UnreadForm(_day_first_form(), "a numeric date that can have the day first under this CONVERT style"),
}


def _clock_end(mode):
    return " +%s$" % _clock_re(mode["frac"])


def odd_clock_tests(mode):
    """The POSIX regexes of the texts that SQL Server reads and the column parse of ``mode`` does not: datetime and
    smalldatetime read a field of 3 or more digits
    ('013:45', '1:045PM', '009PM'); every type reads a Z after a time ('13:45Z'; the ISO T form with a Z is read by
    its own branch, iso_t); date, time and datetime2 read an
    offset after every form with a time ('02/29/2024 13:45 +08:00'). Such a text that no branch reads raises, also for
    TRY_ (fail closed), except the ISO form with an offset out of range or without a time (Msg 241: NULL)."""
    if mode.get("net"):
        return []
    tests = [ODD_ZULU]
    if mode.get("frac") == FRACTION_DIGITS["old"]:
        tests.append(ODD_WIDE)
    else:
        tests.append(ODD_OFFSET)
    return tests


def _unread_branch(s, mode, oracle):
    bare = ["REGEXP_REPLACE(REGEXP_REPLACE(", s, ", '", _clock_end(mode), "'" if oracle else "', ''", "), '",
            MONTH_NAMES, "', '", MONTH_MARK, "', 1, 1, 'i')" if oracle else "', 'i')"]
    test = "^(%s)$" % "|".join(UNREAD_FORMS[name].date for name in mode["unread"])
    return ["REGEXP_LIKE(", bare, ", '", test, "')"] if oracle else [bare, " ~ '", test, "'"]


def _odd_branch(s, mode, oracle):
    tests = odd_clock_tests(mode)
    if not tests:
        return None
    unread = [_unread_branch(s, mode, oracle), " OR "] if mode["unread"] else []
    rejected = ZULU_AFTER_DATE if mode["old"] else ODD_OFFSET_SHAPE
    if oracle:
        found = ["REGEXP_LIKE(", s, ", '", "|".join("(%s)" % t for t in tests), "')"]
        return ["(", unread, found, " AND NOT REGEXP_LIKE(", s, ", '", rejected, "'))"]
    found = [s, " ~ '", "|".join("(%s)" % t for t in tests), "'"]
    return ["(", unread, found, " AND ", s, " !~ '", rejected, "')"]


def _trimmed(x, mode):
    if mode.get("net") or mode["old"]:
        return ["TRIM(", x, ")"]
    return ["TRIM(REPLACE(", x, ", CHR(9), ' '))"]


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


OFFSET_BRANCHES = {"iso_t": None, "ymd": None, "ydm": None, "time": "^[0-9]{1,2}:"}


def o_strdt(x, mode, strict, kinds=None, known_valid=False):
    """Oracle pieces: parse a T-SQL text as SQL Server does (mode from ``strdt_mode``; two-digit year cutoff 2049),
    NULL where SQL Server fails (TRY_), or an error where it fails (``strict``, CAST/CONVERT). TIMESTAMP(9): every
    fraction digit is kept (FF reads up to 9), so that the conversion to the type rounds once. ``kinds``: the kinds
    of the branches to write and their shorter patterns (the local part of a datetimeoffset text: no AM or PM mark, so
    no AM/PM hours, and no 'hh:mi:ss:mmm' fraction)."""
    net = mode.get("net")
    s = _trimmed(x, mode) if kinds is None else ["TRIM(", x, ")"]
    sn = s if kinds is not None else _milli_dot(s if net else _unmarked(s))
    default = "" if strict or known_valid else " DEFAULT NULL ON CONVERSION ERROR"

    def tt(src, fmt, nls=False):
        return ["TO_TIMESTAMP(", src, default, ", '", fmt, "'", (", " + NL) if nls else "", ")"]

    tp = tt(sn, "HH24:MI:SS.FF")
    conv = {kind: tt(sn, form.oracle + " HH24:MI:SS.FF", "Mon" in form.oracle) for kind, form in FORMS.items()}
    conv["iso_t"] = tt(["RTRIM(", s, ", 'Z')"], 'YYYY-MM-DD"T"HH24:MI:SS.FF')
    conv["mon"] = tt(["REPLACE(", sn, ", ',', '')"], FORMS["mon"].oracle + " HH24:MI:SS.FF", True)
    conv["year"] = tt([s, " || '0101'"], "YYYYMMDD")
    conv["time"] = [T0, " + (", tp, " - TRUNC(", tp, "))"] if kinds is None else \
        tt(["'1900-01-01 ' || ", s], FORMS["ymd"].oracle + " HH24:MI:SS.FF")
    raise_ = o_raise([RAISE_TEXT, " || ", s])
    conv["null"] = raise_ if strict else "CAST(NULL AS TIMESTAMP(9))"
    out = ["CASE"]
    if kinds is None:
        if strict or net:
            out += [" WHEN ", x, " IS NULL THEN NULL"]
        out += [" WHEN ", x, " IS NOT NULL AND ", s, " IS NULL THEN ", conv["null"] if net else T0]
    test = ["UPPER(", s, ")"] if net else s
    for rx, kind in _oracle_branches(mode):
        if kinds is None or kind in kinds:
            out += [" WHEN REGEXP_LIKE(", test, ", '", kinds and kinds[kind] or rx, "') THEN ", conv[kind]]
    unread = None if strict or known_valid or kinds is not None else _odd_branch(s, mode, True)
    if unread is not None:
        out += [" WHEN ", unread, " THEN ", raise_]
    if strict or net:
        out += [" ELSE ", raise_]
    out += [" END"]
    return out if net or kinds is not None else ["(", out, " + ", _ampm_hours(s, True), ")"]


P_FRACTION = ":[0-9]{1,2}([.][0-9]+)$"
P_ONLY_MONTH = "(^|[^a-z])sept([^a-z]|$)"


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
    clock = _milli_dot(["RTRIM(", s if net else _unmarked(P_TRIMMED), ", 'Z')"])  # only the ISO T branch takes a Z
    cut = ["REGEXP_REPLACE(", clock, ", '(:[0-9]{1,2})[.][0-9]+$', '\\1')"]
    sn, sb = (clock, cut) if net else (P_CLOCK, P_CUT)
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

    conv = {kind: safe(["REGEXP_REPLACE(", sb, ", '%s', '%s')" % form.postgres] if form.postgres else sb)
            for kind, form in FORMS.items()}
    year = ["MAKE_TIMESTAMP(CAST(", s, " AS INT), 1, 1, 0, 0, 0)"]
    conv["year"] = year if strict else ["CASE WHEN ", s, " <> '0000' THEN ", year, " END"]
    conv["time"] = safe(sb, "time")
    raise_ = ["CAST(", RAISE_TEXT, " || ", s, " AS TIMESTAMP)"]
    conv["null"] = raise_ if strict else "CAST(NULL AS TIMESTAMP)"
    out = ["CASE"]
    if strict or net:
        out += [" WHEN ", x if net else s, " IS NULL THEN NULL"]
    out += [" WHEN ", s, " = '' THEN ", conv["null"] if net else T0]
    if not net and mode["alpha"]:
        out += [" WHEN ", s, " ~* '", P_ONLY_MONTH, "' THEN ", raise_ if strict else "NULL"]
    test = ["UPPER(", s, ")"] if net else s
    for rx, kind in _mode_branches(mode):
        out += [" WHEN ", test, " ~ '", rx, "' THEN ", conv[kind]]
    odd = None if strict else _odd_branch(s, mode, False)
    if odd is not None:
        out += [" WHEN ", odd, " THEN ", raise_]
    if strict or net:
        out += [" ELSE ", raise_]
    out += [" END"]
    if net:
        return out
    fraction = [", ", clock, " AS n"] if frac is not None else []
    return ["(SELECT ", out, " + ", _ampm_hours(s, False), " FROM (SELECT ", P_TRIMMED, ", ", cut, " AS b", fraction,
            " FROM (SELECT REGEXP_REPLACE(", _trimmed(x, mode), ", '", AMPM_HOUR_ONLY,
            "', '\\1:00\\3') AS s) AS tsqlx_r) AS tsqlx_s)"]


def window_text_refused(value, node, rc):
    if not rc.postgres or not own_parts(value, exp.Window):
        return False
    rc.refuse("R25", node=node, detail="a window value read as the text of a date or time (PostgreSQL would compute "
                                       "the window over one row): compute the window in a derived table and convert "
                                       "its column")
    return True


def strdt_node(x, mode, rc, strict, digits=7, offset=False, known_valid=False):
    """The parse of text ``x`` as a DateSql (T-SQL datetime2(7), Oracle TIMESTAMP(9)); ``digits`` is the precision
    of the type that the value goes to (PostgreSQL rounds the fraction there, once; a PARSE mode rounds to 7 digits
    first, on Oracle with ``o_round``). ``offset`` (Oracle): a text in the datetimeoffset form is read by its local
    part (``offset_stripped``) with the branches that can read that part (``OFFSET_BRANCHES``), every other text
    with the whole parse; the parse reads its text about 60 times, so the local part is not written into every
    reading (6 x TRY_CAST(s AS time(0)) grew past the size limit)."""
    if rc.oracle:
        pieces, first = o_strdt(x, mode, strict, known_valid=known_valid), []
        if not known_valid and not mode.get("net"):
            first = [" WHEN INSTR(", x, ", CHR(10)) > 0 THEN ",
                     o_raise([RAISE_TEXT, " || TRIM(", x, ")"]) if strict else "NULL"]
        if offset:
            local = ["REGEXP_REPLACE(", x, ", '", OFFSET_END, "')"]
            first += [" WHEN REGEXP_LIKE(", x, ", '", OFFSET_FORM, "') THEN ",
                      o_strdt(local, mode, strict, kinds=OFFSET_BRANCHES)]
        if first:
            pieces = ["CASE", first, " ELSE ", pieces, " END"]
        node = _node(pieces, "datetime2(7)", atomic=True, ora="TIMESTAMP")
        if mode.get("net"):
            node = _node(o_round(node, 7), "datetime2(7)", atomic=True, ora="TIMESTAMP")
        return node
    return _node(p_strdt(x, mode, strict, digits, pre7=bool(mode.get("net"))), "datetime2(7)", atomic=True,
                 ora="TIMESTAMP")


# PostgreSQL: the parse of a text column, read once per row (``d17_column``)
P_PARSED = "tsqlx_p"
# PostgreSQL: the text that the parse reads about 50 times (``p_strdt``): trimmed, with the hour of an hour-only AM/PM
# time written as hh:00, once per row (a
# query of 11 conversions went past the size limit, R51)
P_TEXT = "tsqlx_s.s"
P_CUT = "tsqlx_s.b"
P_CLOCK = "tsqlx_s.n"
P_TRIMMED = "tsqlx_r.s"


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
FROM_PARTS_KINDS = {name: parts.kind for name, parts in FROM_PARTS.items() if parts.precision is not None}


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
