from typing import NamedTuple

from sqlglot import exp

from . import tsql_owner
from . import tsql_types
from .tsql_base import (REFUSAL_VARIANTS, T, TEXT_TYPES, build_type, format_culture, is_parser_text_cast, literal_text,
                        set_type, text_length, tsql_name, unparen)
from .tsql_casts import finalize
from .tsql_date_math import NUMBER_DATE_KINDS
from .tsql_date_nodes import NL, _form, _node, _q, _ts
from .tsql_date_offsets import _instant, _offset_text, _pg_wall
from .tsql_date_parse import FORMAT_NAME, MONEY_STYLES, TEXT_TARGET_DETAIL
from .tsql_date_text import (DATE_TYPE_NAMES, FORMS, DateText, _inexact, _style_value, _unread_text, fit, kind_of,
                             parse_moment, strdt_mode, strdt_node, text_kind, text_size, type_text,
                             unmeasured_dateformat, window_text_refused)
from .tsql_date_values import _ts_if_date, _value
from .tsql_nodes import cast_parts, fn, lit, num, own
from .tsql_text import signed_money, to_text

# -- D16: CONVERT(varchar, date, style) --------------------------------------------------------------------------------

class Style(NamedTuple):
    date: str | None = None
    clock: str | None = None
    fraction: str | None = None
    ampm: str | None = None
    iso: bool = False


STYLES = {
    0: Style("Mon DD YYYY", "HH12:MI", ampm=""), 1: Style("MM/DD/YY"), 2: Style("YY.MM.DD"), 3: Style("DD/MM/YY"),
    4: Style("DD.MM.YY"), 5: Style("DD-MM-YY"), 6: Style("DD Mon YY"), 7: Style("Mon DD, YY"),
    8: Style(clock="HH24:MI:SS"), 9: Style("Mon DD YYYY", "HH12:MI:SS", ":", ""), 10: Style("MM-DD-YY"),
    11: Style("YY/MM/DD"), 12: Style("YYMMDD"), 13: Style("DD Mon YYYY", "HH24:MI:SS", ":"),
    14: Style(None, "HH24:MI:SS", ":"), 20: Style("YYYY-MM-DD", "HH24:MI:SS"),
    21: Style("YYYY-MM-DD", "HH24:MI:SS", "."), 22: Style("MM/DD/YY", "HH12:MI:SS", ampm=" "),
    23: Style("YYYY-MM-DD"), 101: Style("MM/DD/YYYY"), 102: Style("YYYY.MM.DD"), 103: Style("DD/MM/YYYY"),
    104: Style("DD.MM.YYYY"), 105: Style("DD-MM-YYYY"), 106: Style("DD Mon YYYY"), 107: Style("Mon DD, YYYY"),
    110: Style("MM-DD-YYYY"), 111: Style("YYYY/MM/DD"), 112: Style("YYYYMMDD"),
    126: Style("YYYY-MM-DD", "HH24:MI:SS", ".", iso=True), 127: Style("YYYY-MM-DD", "HH24:MI:SS", ".", iso=True),
}
STYLES.update({100: STYLES[0], 108: STYLES[8], 24: STYLES[8], 109: STYLES[9], 113: STYLES[13], 114: STYLES[14],
               120: STYLES[20], 121: STYLES[21], 25: STYLES[21]})
DATE_STYLES = {style: row.date for style, row in STYLES.items() if row.clock is None}
# The other styles of the D16 table: a time of day only, and a date with a time of day.
TIME_STYLES = frozenset(style for style, row in STYLES.items() if row.date is None)
CLOCK_STYLES = frozenset(style for style, row in STYLES.items() if row.date and row.clock)
# Styles that SQL Server refuses for a date value (Msg 8114 for 8, 108 and 24, Msg 281 for 14 and 114; measured on
# SQL Server 2022).
NO_DATE_STYLES = TIME_STYLES
DEFAULT_TEXT_STYLES = (21, 25, 121)


def _lost_digit(x):
    pieces = x if isinstance(x, (list, tuple)) else (x,)
    parts = [part for part in pieces if not isinstance(part, str) or part.strip()]
    if len(parts) != 1 or not isinstance(parts[0], exp.Expression):
        return 0
    constant = unparen(parts[0])
    moment = constant.meta_get("tsql_moment") or constant.meta_get("tsql_clock")
    return moment.ticks % 10 if moment is not None else 0


def _fraction(kind, digits, sep, rc, x=None):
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
        return sep + 'US"%d"' % _lost_digit(x)
    return "%sFF%d" % (sep, n)


def time_style_sql(x, style, digits, rc):
    """D16 of a TIME value (styles 8, 108 and 24 give hh:mi:ss; 14 and 114 hh:mi:ss and, for
    time(n) with n > 0, '.' and n digits (SQL Server 2022 measured: time(3) '23:59:59.999', time(7)
    '10:30:15.1234567'). Oracle: the D15 text of the value (trailing zeros cut), padded again."""
    fraction = STYLES[style].fraction and digits > 0
    if rc.oracle:
        if not fraction:
            return ["SUBSTR(", x, ", 1, 8)"]
        return ["CASE WHEN ", x, " IS NOT NULL THEN SUBSTR(", x, ", 1, 8) || '.' || RPAD(NVL(SUBSTR(", x,
                ", 10), '0'), %d, '0') END" % digits]
    if not fraction:
        return ["TO_CHAR(", x, ", 'HH24:MI:SS')"]
    return ["TO_CHAR(", x, ", 'HH24:MI:SS", _fraction("datetime2", digits, ".", rc, x), "')"]


def _fraction_size(kind, digits):
    if kind in ("datetime", "smalldatetime"):
        digits = 3
    return digits + 1 if digits else 0


def style_sql(x, style, kind, digits, rc):
    """D16 pieces of CONVERT(varchar, x, style) (the "CONVERT(varchar, x, style)" table), or None."""
    row = STYLES.get(style)
    if row is None or kind == "datetimeoffset" and not row.iso:
        return None
    if row.iso:
        return _iso_style_sql(x, style, row, kind, digits, rc)
    if row.ampm is not None:
        return _ampm_style_sql(x, row, kind, digits, rc)
    clock = row.clock if row.date is None or kind != "date" else None
    fraction = _fraction(kind, digits, row.fraction, rc, x) if row.fraction and kind != "date" else ""
    mask = " ".join(part for part in (row.date, clock) if part) + fraction
    source = _ts_if_date(x, rc) if "FF" in fraction else x
    return ["TO_CHAR(", source, ", '", mask, "'", ", " + NL if rc.oracle and "Mon" in mask else "", ")"]


def _style_size(style, kind, digits):
    row = STYLES[style]
    if kind == "date":
        return len(row.date), False
    date = row.date if kind != "time" else None
    fraction = _fraction_size(kind, digits) if row.fraction else 0
    size = (len(date) + 1 if date and row.clock else len(date or "")) + (len(row.clock) - 2 if row.clock else 0) \
        + fraction + (len(row.ampm) + 2 if row.ampm is not None else 0)
    if kind == "datetimeoffset":
        size += 1 if style == 127 else 6
    return size, bool(row.iso and fraction)


def _ampm_style_sql(x, row, kind, digits, rc):
    nl = (", " + NL) if rc.oracle else ""
    named = row.date.startswith("Mon")
    if named:
        out = ["TO_CHAR(", x, ", 'Mon'", nl, ") || ' ' || LPAD(TO_CHAR(", x, ", 'FMDD'), 2) || ' ' || TO_CHAR(", x,
               ", 'YYYY')"]
    else:
        out = ["TO_CHAR(", x, ", '", row.date, "')"]
    if kind != "date":
        fraction = _fraction(kind, digits, row.fraction, rc, x) if row.fraction else ""
        clock = "FM" + (row.clock.replace(":MI", ":FMMI") if rc.oracle else row.clock) + fraction
        width = len(row.clock) - 2 + (_fraction_size(kind, digits) if row.fraction else 0)
        source = _ts_if_date(x, rc) if fraction else x
        out += [" || ' ' || LPAD(TO_CHAR(", source, ", '", clock, "'), %d) || " % width,
                "' ' || " if row.ampm else "", "TO_CHAR(", x, ", 'AM'", nl, ")"]
    if rc.oracle and (named or kind != "date"):
        # Oracle || ignores NULL: without the guard a NULL date gives the separators ('   '), not NULL
        return ["CASE WHEN ", x, " IS NOT NULL THEN ", out, " END"]
    return out


def _iso_style_sql(x, style, row, kind, digits, rc):
    if kind == "date":
        return ["TO_CHAR(", x, ", '", row.date, "')"]
    tz = "TZH:TZM" if kind == "datetimeoffset" and rc.oracle else ""
    base = '%s"T"%s' % (row.date, row.clock)
    fraction = _fraction(kind, digits, row.fraction, rc, x)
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
    if _lost_digit(x):
        return ["TO_CHAR(", x, ", '", base, fraction, tz, "')"]
    return ["CASE WHEN EXTRACT(MICROSECONDS FROM ", x, ") % 1000000 = 0 THEN TO_CHAR(", x, ", '", base, tz,
            "') ELSE TO_CHAR(", x, ", '", base, fraction, tz, "') END"]


def _money_style(x, dtype, style, rc):
    """CONVERT(varchar(n), money value, style) of ``MONEY_STYLES``: the text of the mask, and the error of SQL Server
    for a text longer than n (Msg 234, as the conversion without a style)."""
    scale, mask = MONEY_STYLES[style]
    text = own(signed_money(x, fn("TO_CHAR", fn("ROUND", x, num(scale)), lit(mask)), scale, rc), "D16", "varchar(23)")
    target = build_type("varchar(30)") if text_length(dtype) is None else dtype
    return own(finalize(x, target, rc, text=text, kind_text="money"), "D16", dtype.copy())


def d16_style(node, rc):
    """D16: CONVERT(varchar[(n)], date value, style) -> TO_CHAR with the style table in the text type
    (``_fit_text``); styles 21, 25 and 121 of a time or datetimeoffset value are its text without a style; styles
    130/131 (Hijri) R39; untested styles R25. A money value has its own styles (``_money_style``)."""
    x, dtype, style = node.this, node.args["to"], _style_value(node.args.get("style"))
    if tsql_types.kind_of(x) == "money" and style in MONEY_STYLES:
        return _money_style(x, dtype, style, rc)
    kind, digits = kind_of(x, rc)
    if kind is None:
        kind, digits = "datetime", 3
    if style in (130, 131):
        rc.refuse("R39", node=node)
        return None
    if kind == "time" and style in TIME_STYLES:
        return _fit_text(time_style_sql(x, style, digits, rc), _style_size(style, kind, digits), dtype, rc)
    if kind in ("time", "datetimeoffset") and style in DEFAULT_TEXT_STYLES:
        pieces = date_text(x, kind, digits, rc, node=node)
        return None if pieces is None else _fit_text(pieces, (text_size(kind, digits), False), dtype, rc)
    if kind not in DATE_TYPE_NAMES or style is None:
        rc.refuse("R25", node=node, detail="CONVERT style %s of a %s value" % (style, kind or "non-date"))
        return None
    if kind == "date" and style in NO_DATE_STYLES:
        rc.refuse("R25", node=node, detail="CONVERT style %d of a date value (SQL Server Msg %s)" % (
            style, 8114 if style in (8, 108) else 281))
        return None
    if kind == "datetimeoffset" and rc.postgres and style != 127:
        wall, delta = _form(x, "wall"), _form(x, "delta")
        if wall is None or style != 126:
            rc.refuse("R42", node=node)
            return None
        pieces = [style_sql(wall, style, "datetime2", digits, rc), " || ", _offset_text(delta)]
    else:
        pieces = style_sql(x, style, kind, digits, rc)
    if pieces is None:
        rc.refuse("R25", node=node, detail="CONVERT style %d of a %s value is not supported" % (style, kind))
        return None
    return _fit_text(pieces, _style_size(style, kind, digits), dtype, rc)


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
    wall, delta = _form(x, "wall"), _form(x, "delta")
    fraction = _fraction("datetimeoffset", digits, ".", rc, wall)
    if rc.oracle:
        return ["TO_CHAR(", x, ", 'YYYY-MM-DD HH24:MI:SS", fraction, " TZH:TZM')"]
    if wall is None or delta is None:
        rc.refuse("R42", node=node if node is not None else x)
        return None
    return ["TO_CHAR(", wall, ", 'YYYY-MM-DD HH24:MI:SS", fraction, "') || ' ' || ", _offset_text(["(", delta, ")"])]


TEXT_NAMES = {T.VARCHAR: "varchar", T.NVARCHAR: "nvarchar", T.CHAR: "char", T.NCHAR: "nchar"}


def _text_mark(value, dtype, kind, digits):
    new = DateText(this=value, to=dtype)
    new.meta["tsql_text_kind"] = (kind, digits)
    new.type = dtype.copy() if dtype is not None else exp.DataType.build("varchar(%d)" % text_size(kind, digits),
                                                                         dialect="tsql")
    return new


def _aggregated(node):
    return node.this.this if isinstance(node.this, exp.Order) else node.this


def d23_mark(node, rc):
    """P8 for D23: a conversion of a date or time value to a text type without a style -> DateText (resolved by D23
    in P9, after the value itself is translated); the date and time arguments of CONCAT and CONCAT_WS and the values of
    STRING_AGG, LEN, LEFT and RIGHT (SQL Server converts them the same way) -> DateText of the whole text. CAST to text
    or ntext is R25 (SQL Server Msg 529)."""
    if isinstance(node, (exp.Concat, exp.ConcatWs, exp.GroupConcat)):
        changed = False
        for arg in list(node.expressions) if not isinstance(node, exp.GroupConcat) else [_aggregated(node)]:
            kind, digits = text_kind(arg, rc)
            if kind is not None and not isinstance(arg, DateText):
                holder = exp.Null()
                arg.replace(holder)
                holder.replace(_text_mark(arg, None, kind, digits))
                changed = True
        return node if changed else None
    value, dtype, safe, style = cast_parts(node)
    if style is not None or not isinstance(dtype, exp.DataType) or dtype.this not in TEXT_TYPES or value is None:
        return None
    kind, digits = text_kind(value, rc)
    if kind is None:
        return None
    if is_parser_text_cast(node):
        return _text_mark(value, None, kind, digits)
    if dtype.this == T.TEXT:
        rc.refuse("R25", node=node, detail=TEXT_TARGET_DETAIL % kind)
        return None
    return _text_mark(value, dtype, kind, digits)


def _fit_text(pieces, size, dtype, rc):
    """The text in the text type ``dtype``: cut to its length (SQL Server cuts a date text without an error, also in
    a write), char and nchar padded with blanks, no length 30; max (and None, the whole text) keep the text. ``size``
    is (length, varies): the length of the longest text, and True when a text can be shorter."""
    size, varies = size
    if dtype is None:
        return _node(pieces, "varchar(%d)" % size, atomic=True)
    name = TEXT_NAMES.get(dtype.this)
    if name is None:
        return _node(pieces, dtype.copy(), atomic=True)
    length = text_length(dtype)
    if length == "max":
        return _node(pieces, "%s(%d)" % (name, size), atomic=True)
    length = 30 if length is None else length
    if size > length:
        pieces, size = ["SUBSTR(", _node(pieces, atomic=True), ", 1, %d)" % length], length
    if name in ("char", "nchar") and (size < length or varies):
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
    return _fit_text(pieces, (text_size(kind, digits), False), dtype, rc)


def d23_text(node, rc):
    """D23: a DateText of P8 -> the SQL Server text of its value (``date_text``) in its text type (``_fit_text``)."""
    return _d23(node, rc, node.this, node.args.get("to"))


def d23_cast(node, rc):
    """D23 in P9: a conversion to text without a style of a value whose date or time type P9 tells (the result of a
    D rule: TODATETIMEOFFSET, AT TIME ZONE, TIMEFROMPARTS) and that X09 left (time, datetimeoffset)."""
    if node.meta_get("tsql_made") is not None or is_parser_text_cast(node):
        return None
    value, dtype, safe, style = cast_parts(node)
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
# (.NET letter, count) -> (format element, padding "pad" | "nopad" | "any", names)
NET_ELEMENTS = {("y", 1): ("YY", "nopad", False), ("y", 2): ("YY", "pad", False), ("M", 1): ("MM", "nopad", False),
                ("M", 2): ("MM", "pad", False), ("M", 3): ("Mon", "any", True), ("M", 4): ("Month", "nopad", True),
                ("d", 1): ("DD", "nopad", False), ("d", 2): ("DD", "pad", False), ("d", 3): ("Dy", "any", True),
                ("d", 4): ("Day", "nopad", True), ("H", 1): ("HH24", "nopad", False), ("H", 2): ("HH24", "pad", False),
                ("h", 1): ("HH12", "nopad", False), ("h", 2): ("HH12", "pad", False), ("m", 1): ("MI", "nopad", False),
                ("m", 2): ("MI", "pad", False), ("s", 1): ("SS", "nopad", False), ("s", 2): ("SS", "pad", False),
                ("t", 2): ("AM", "any", True)}
NET_LETTERS = "dMyHhmsftFzgK"
BARE_MASK_TEXT = frozenset(" -/,.;:'")


def net_tokens(pattern):
    """The tokens of a .NET custom date pattern: ("elem", letter, count) and ("text", text); None when .NET rejects
    the pattern: an unclosed quote, a last backslash, and a % without a character to read after it. A backslash
    escapes the next character, also in quotes; % reads the one next letter as its own specifier."""
    out, i = [], 0
    while i < len(pattern):
        c, follower = pattern[i], pattern[i + 1:i + 2]
        if c in "'\"":
            text, i = "", i + 1
            while pattern[i:i + 1] not in ("", c):
                i += pattern[i] == "\\"
                text += pattern[i:i + 1]
                i += 1
            if i >= len(pattern):
                return None
            out += [("text", text)] if text else []
            i += 1
        elif c == "\\":
            if not follower:
                return None
            out.append(("text", follower))
            i += 2
        elif c == "%":
            if follower in ("", "%", "'", '"', "\\"):
                return None
            out.append(("elem", follower, 1) if follower in NET_LETTERS else ("text", follower))
            i += 2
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
    if letter == "y" and count in (3, 4):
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
    element only; text is double-quoted, but for the separators that both targets take bare; PostgreSQL reads a
    backslash in the quotes as an escape. Two specifiers of one letter in a row ('%dd') would
    read as another element (DDD), so they give None."""
    tokens = net_tokens(pattern)
    if tokens is None or any(a[0] == b[0] == "elem" and a[1] == b[1] for a, b in zip(tokens, tokens[1:])):
        return None
    mask, names, fraction, padded = [], False, False, True
    for token in tokens:
        if token[0] == "text":
            text = token[1]
            if '"' in text:
                return None
            mask.append(text if set(text) <= BARE_MASK_TEXT else
                        '"%s"' % (text if rc.oracle else text.replace("\\", "\\\\")))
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
        value, culture = node.this, node.args.get("culture")
        pattern = literal_text(unparen(node.args.get("format")))
        if kind_of(value, rc)[0] not in DATE_TYPE_NAMES:
            return None
    elif tsql_name(node) == FORMAT_NAME and len(node.expressions) >= 2:
        value, pattern = node.expressions[0], literal_text(unparen(node.expressions[1]))
        culture = node.expressions[2] if len(node.expressions) > 2 else None
    else:
        return None
    style = format_culture(node, culture, rc)
    if style is None:
        return None
    if pattern is None:
        rc.refuse("R36", node=node, message=REFUSAL_VARIANTS["R36_date_literal"])
        return None
    custom = STANDARD_FORMATS[style].get(pattern) if len(pattern) == 1 else pattern
    built = format_mask(custom, rc) if custom else None
    if built is None:
        rc.refuse("R36", node=node, message=REFUSAL_VARIANTS["R36_date"].format(pattern=pattern))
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
ISDATE_RANGE = "TIMESTAMP '1753-01-01 00:00:00' AND TIMESTAMP '9999-12-31 23:59:59.998'"


def d20_isdate(node, rc):
    """D20: ISDATE(x): a literal is decided now (L01 parser, datetime mode, >= 1753), and a text that SQL Server reads
    and the parser does not is R25 (``_unread_text``, as in CAST); a text column uses the D17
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
    number = tsql_types.kind_of(value)
    if number == "int":
        value = to_text(value, rc)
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
        if moment is None and text.strip(" ") and _unread_text(text, mode, "datetime", node, rc):
            return None
        return set_type(exp.Literal.number(1 if fit(moment, "datetime", 3) is not None else 0), "int")
    if kind in ISDATE_VALUE_KINDS:
        return _node(["CASE WHEN ", value, " IS NULL THEN 0 ELSE 1 END"], "int", atomic=True)
    if unmeasured_dateformat(dateformat, None, "datetime", rc, node) or window_text_refused(value, node, rc):
        return None
    rc.warn("W10", rule="D20")
    p = strdt_node(value, mode, rc, strict=False, digits=3)
    text = ["TRIM(", value.copy(), ")"]
    blank = [text, " IS NULL"] if rc.oracle else [text, " = ''"]
    clock = FORMS["wide_time"].tail(mode)
    time = ["REGEXP_LIKE(", text, ", '^", clock, "$') AND INSTR(", value.copy(), ", CHR(10)) = 0"] if rc.oracle \
        else [text, " ~ '^", clock, "$'"]
    return _node(["CASE WHEN ", blank, " THEN 0 WHEN ", time, " THEN 1 WHEN ", p, " BETWEEN ", ISDATE_RANGE,
                  " THEN 1 ELSE 0 END"], "int", atomic=True)
