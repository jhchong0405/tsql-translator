import datetime as dt
import re
import struct
from decimal import ROUND_HALF_UP, Decimal, localcontext

from sqlglot import exp
from sqlglot.parsers.tsql import DATE_FMT_RE, TRANSPILE_SAFE_NUMBER_FMT
from sqlglot.tokens import TokenType

from .tsql_base import (FLOAT_TYPES, INT_RANGES, MONEY_RANGES, NUMERIC_TYPES, REFUSAL_VARIANTS, T, TEXT_TYPES,
                        dtype_text, is_real, is_untyped_null, literal_text, str_literal, tsql_name, type_params,
                        unparen)
from .tsql_date_nodes import DateStyle, _node
from .tsql_date_text import (MONTHS, TICKS, Moment, _number, _plus_seconds, _target_kind, _style_value, _typed_null,
                             fit, kind_of, literal_for, text_kind)
from .tsql_date_values import _number_literal_kind
from .tsql_nodes import null_constant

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
        moment = Moment(day.replace(hour=hour, minute=minute, second=second), ticks % TICKS)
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
NET_TYPE_NAMES = {T.INT: "int", T.BIGINT: "bigint", T.SMALLINT: "smallint", T.TINYINT: "tinyint", T.UTINYINT: "tinyint",
                  T.DECIMAL: "numeric", T.FLOAT: "float", T.DOUBLE: "float", T.MONEY: "money",
                  T.SMALLMONEY: "smallmoney"}
# Oracle writes a float as a NUMBER literal in TO_BINARY_DOUBLE (X rules), which holds only this range
ORA_FLOAT_LITERAL = (1e-129, 1e125)


def _net_style(dtype):
    """The .NET NumberStyles of PARSE to the number type ``dtype``: "number", "float" or "currency", else None."""
    if dtype.this in INT_RANGES or dtype.this == T.DECIMAL:
        return "number"
    if dtype.this in (T.FLOAT, T.DOUBLE):
        return "float"
    if dtype.this in MONEY_RANGES:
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


def _round_half_up(value, scale):
    with localcontext() as context:
        context.prec = len(value.as_tuple().digits) + max(value.adjusted(), 0) + scale + 2
        return value.quantize(Decimal(1).scaleb(-scale), rounding=ROUND_HALF_UP)


def net_number_value(text, dtype, order):
    """The value of PARSE(text AS dtype) under the culture day order ``order`` ("mdy" en-US, "dmy" en-GB): an int,
    a Decimal (decimal, money) or a float, or None (TRY_PARSE NULL, PARSE Msg 9819)."""
    value = net_number(text, _net_style(dtype), NET_CURRENCY[order])
    if value is None:
        return None
    if dtype.this in INT_RANGES:
        low, high = INT_RANGES[dtype.this]
        if value != value.to_integral_value() or not low <= value <= high:
            return None
        return int(value)
    if dtype.this == T.DECIMAL:
        precision, scale = _decimal_params(dtype)
        if value.adjusted() >= precision - scale and value:
            return None
        rounded = _round_half_up(value, scale)
        return rounded if abs(rounded) < Decimal(10) ** (precision - scale) else None
    if dtype.this in MONEY_RANGES:
        low, high = MONEY_RANGES[dtype.this]
        if not low - 1 <= value <= high + 1:
            return None
        rounded = _round_half_up(value, 4)
        return rounded if low <= rounded <= high else None
    number = float(value)
    if number in (float("inf"), float("-inf")):
        return None
    if is_real(dtype):
        try:
            number = struct.unpack("<f", struct.pack("<f", number))[0]
        except OverflowError:
            return None
    return number + 0.0


def _decimal_params(dtype):
    """(precision, scale) of a T-SQL decimal type; decimal without them is decimal(18,0)."""
    params = [p for p in type_params(dtype) if isinstance(p, int)]
    return (params[0] if params else 18), (params[1] if len(params) > 1 else 0)


def _net_number_node(value, dtype, rc, node):
    """CAST(<value> AS <dtype>) of a PARSE result (the X rules write it per target); decimal without a precision is
    decimal(18,0). A real value is a float literal (it has an exponent), because X05 reads the digits of a decimal
    literal as a decimal and refuses its conversion to real on Oracle."""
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
            text += "E0" if is_real(dtype) and "e" not in text else ""
        else:
            text = format(abs(value), "f") if isinstance(value, Decimal) else str(abs(value))
        literal = exp.Literal.number(text)
        new = exp.Cast(this=exp.Neg(this=literal) if value < 0 else literal, to=dtype.copy())
    new.type = dtype.copy()
    return new


def _parse_argument_type(value, rc):
    """The T-SQL type name of a PARSE argument that SQL Server rejects (Msg 8116: NULL or not a text), else None."""
    if isinstance(value, exp.Null):
        return "NULL"
    dtype = rc.type_of(value)
    if dtype is None or dtype.this in TEXT_TYPES:
        return None
    return NET_TYPE_NAMES.get(dtype.this) or dtype_text(dtype).split("(")[0]


def _text_null(value, rc):
    """True for a NULL of a text type (CAST(NULL AS varchar(n)))."""
    return isinstance(value, (exp.Cast, exp.TryCast)) and isinstance(value.this, exp.Null) \
        and rc.type_of(value) is not None and rc.type_of(value).this in TEXT_TYPES


SMALL_FRACTION = re.compile("[^1-9]*[.]0{28}")


def d19_number(node, rc, name, value, dtype, order, culture):
    """D19 for a number type: a literal text is parsed now with .NET number parsing (``net_number_value``); a
    typed NULL text is NULL; another text value is refused (R25), because .NET reads group separators, a trailing
    sign and a zero fraction of an integer, which CAST / TRY_CAST (the CONVERT rules) do not, row by row."""
    safe = name == "TRY_PARSE"
    text = literal_text(value)
    if text is not None:
        number = net_number_value(text, dtype, order)
        if number is not None and _net_style(dtype) != "float" and dtype.this not in INT_RANGES \
                and SMALL_FRACTION.match(text) and re.search("[1-9]", text):
            rc.refuse("R25", node=node, detail="%s AS %s of a number text with 28 or more zeros after the point before "
                                               "its first digit: SQL Server gives NULL for such a text (measured: 110 "
                                               "zeros), and its limit was not measured" % (name, dtype_text(dtype)))
            return None
        if number is None and not safe:
            rc.refuse("R50", node=node, message=REFUSAL_VARIANTS["R50_parse"].format(
                text=text, type=NET_TYPE_NAMES.get(dtype.this, "numeric"), culture=culture))
            return None
        return _net_number_node(number, dtype, rc, node)
    if _text_null(value, rc):
        return _net_number_node(None, dtype, rc, node)
    rc.refuse("R25", node=node, detail="%s of a text value AS %s: SQL Server reads it with .NET number parsing (group "
                                       "separators, a trailing sign, the zero fraction of an integer, a blank text "
                                       "is no number), which the target cannot do row by row; use TRY_CAST or "
                                       "TRY_CONVERT, or a text literal" % (name, dtype_text(dtype)))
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
                                               "function %s)" % (dtype_text(dtype).split("(")[0], name))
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
            rc.refuse("R50", node=node, message=REFUSAL_VARIANTS["R50_smalldatetime"].format(text=text))
            return None
        if fitted is None:
            if safe:
                return _typed_null(kind, digits, rc)
            rc.refuse("R50", node=node, message=REFUSAL_VARIANTS["R50_parse"].format(text=text, type=kind,
                                                                                    culture=culture))
            return None
        return literal_for(fitted, kind, digits, rc)
    new = exp.Convert(this=dtype, expression=value, safe=safe or None)
    new.meta["tsql_net_order"] = order
    new.type = dtype.copy()
    return new


# -- D18 (P2 and P8): FORMAT keeps its .NET pattern -------------------------------------------------------------------

FORMAT_NAME = "TSQLX_FORMAT"
STANDARD_NUMBER_FORMAT = re.compile(r"[A-Za-z][0-9]{1,2}")


def _number_pattern(pattern):
    return pattern in TRANSPILE_SAFE_NUMBER_FMT or not DATE_FMT_RE.search(pattern)


def d18_prepass(text, tokens, rc):
    """P2 for D18: ``FORMAT(x, <pattern> ..)`` whose pattern SQLGlot would turn into a strftime text (of a pattern that
    is no literal it reads the name) -> the name ``TSQLX_FORMAT`` (an Anonymous call that keeps the pattern). Number
    patterns stay ``FORMAT`` (S16)."""
    edits = []
    for i, tok in enumerate(tokens):
        if (tok.text or "").upper() != "FORMAT" or tok.token_type == TokenType.IDENTIFIER or i + 1 >= len(tokens) \
                or tokens[i + 1].token_type != TokenType.L_PAREN \
                or (i > 0 and tokens[i - 1].token_type == TokenType.DOT):
            continue
        depth, j, commas = 0, i + 1, []
        while j < len(tokens):
            kind = tokens[j].token_type
            if kind == TokenType.L_PAREN:
                depth += 1
            elif kind == TokenType.R_PAREN:
                depth -= 1
                if depth == 0:
                    break
            elif kind == TokenType.COMMA and depth == 1:
                commas.append(j)
            j += 1
        comma = commas[0] if len(commas) in (1, 2) else len(tokens)
        if comma + 2 >= len(tokens):
            continue
        literal = tokens[comma + 1].token_type in (TokenType.STRING, TokenType.NATIONAL_STRING) \
            and tokens[comma + 2].token_type in (TokenType.COMMA, TokenType.R_PAREN)
        if literal and _number_pattern(tokens[comma + 1].text or ""):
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
    """P8 for D18: a renamed FORMAT of a known number, or with a number pattern (the value of a variable) -> the node
    that SQLGlot makes for FORMAT (S16 reads it). A value of unknown type with a standard number format of a letter
    and digits ('D5') is a number too: as a date pattern it is only text."""
    if tsql_name(node) != FORMAT_NAME or not node.expressions:
        return None
    value, dtype = node.expressions[0], rc.type_of(node.expressions[0])
    shape = unparen(node.expressions[1]) if len(node.expressions) > 1 else None
    pattern = literal_text(shape)
    if not (pattern is not None and _number_pattern(pattern)) and _number(value) is None \
            and not (dtype is not None and dtype.this in NUMERIC_TYPES) and not (
            dtype is None and not is_untyped_null(value) and kind_of(value, rc)[0] is None
            and STANDARD_NUMBER_FORMAT.fullmatch(pattern or "")):
        return None
    # a pattern that looks like a date pattern ('D5') would make _build_format write a TimeToStr (a silent TO_CHAR(n,
    # 'D5')); a number always goes to NumberToStr, the node that S16 translates
    args = list(node.expressions)
    return exp.NumberToStr(this=args[0], format=shape, culture=args[2] if len(args) > 2 else None)


# -- D16 (P8): protect CONVERT(text, date, style) ----------------------------------------------------------------------

# CONVERT(varchar, <number>, style), SQL Server 2022 measured (f1): an integer, decimal or bit value ignores the
# style; money and float values have number styles of their own (money 1: group separators, 2 and 126: 4 digits,
# others: 1; float 1, 2, 3, 126: scientific notation, 128 and 129: other digits). The float styles are not translated.
STYLE_FREE_TYPES = frozenset({T.INT, T.BIGINT, T.SMALLINT, T.TINYINT, T.UTINYINT, T.DECIMAL, T.BIT, T.BOOLEAN})
GROUPED_MONEY, FULL_MONEY = (2, "FM999,999,999,999,999,990.00"), (4, "FM99999999999999990.0000")
MONEY_STYLES = {1: GROUPED_MONEY, 3: GROUPED_MONEY, 21: GROUPED_MONEY, 120: GROUPED_MONEY, 128: GROUPED_MONEY,
                2: FULL_MONEY, 126: FULL_MONEY}
MONEY_STYLE_DETAIL = "translated: style 0, and the styles %s of CONVERT to varchar or nvarchar" % ", ".join(
    str(style) for style in sorted(MONEY_STYLES))


TEXT_TARGET_DETAIL = ("CAST of a %s value to text or ntext (SQL Server Msg 529: the explicit conversion is not "
                      "allowed); use varchar(max)")


def _plain_convert(node):
    new = exp.Convert(this=node.this, expression=node.expression, safe=node.args.get("safe"))
    new.type = node.this.copy()
    return new


def _style_node(node):
    new = DateStyle(this=node.expression, to=node.this, style=node.args["style"])
    new.type = node.this.copy()
    return new


def d16_mark(node, rc):
    """P8 for D16: ``CONVERT(varchar[(n)], x, style)`` of a date value (or of a value of unknown type) -> DateStyle
    (resolved by D16 in P9, after the value itself is translated). X11 reads the style of an integer, decimal or bit
    value and a NULL style. An untyped NULL drops the style, and so does style 0 of a money value; the other measured
    money styles (``MONEY_STYLES``) of a varchar or nvarchar target are a DateStyle too. A money value with another
    style or target and a float value are R25 (their number styles are not translated).
    A date or time value to text or ntext is R25 (SQL Server Msg 529)."""
    style = node.args.get("style")
    dtype = node.this
    if style is None or null_constant(style) or not isinstance(dtype, exp.DataType) or dtype.this not in TEXT_TYPES:
        return None
    value = node.expression
    kind, _ = kind_of(value, rc)
    if dtype.this == T.TEXT and text_kind(value, rc)[0] is not None:
        rc.refuse("R25", node=node, detail=TEXT_TARGET_DETAIL % text_kind(value, rc)[0])
        return None
    if is_untyped_null(value):
        return _plain_convert(node)
    vtype = rc.type_of(value)
    # a number literal of the user's text is typed by its text (an exponent is float, $ money), not by P7
    literal = _number_literal_kind(value)
    if kind is None and (literal == "decimal" or literal is None and vtype is not None
                         and vtype.this in STYLE_FREE_TYPES):
        return None
    money = kind is None and (literal == "money" or literal is None and vtype is not None
                              and vtype.this in MONEY_RANGES)
    if money and _style_value(style) == 0:
        return _plain_convert(node)
    if money and _style_value(style) in MONEY_STYLES and dtype.this in (T.VARCHAR, T.NVARCHAR) \
            and not node.args.get("safe"):
        return _style_node(node)
    if money or kind is None and (literal == "float" or literal is None and vtype is not None
                                  and vtype.this in FLOAT_TYPES):
        rc.refuse("R25", node=node, detail="CONVERT of a %s value with a style (%s); use CONVERT without a style, or "
                                           "FORMAT" % (literal or dtype_text(vtype), MONEY_STYLE_DETAIL if money else
                                                       "the float styles of SQL Server are not translated"))
        return None
    if kind is None and (vtype is not None or str_literal(value) or _number(value) is not None):
        return None
    return _style_node(node)
