import collections
import re
from decimal import Decimal

from sqlglot import exp
from sqlglot.dialects.tsql import TSQL

from .tsql_base import (NUMBER_KINDS, REFUSAL_VARIANTS, T, build_type, format_culture, is_real, literal_text,
                        precision_scale, tsql_name)
from .tsql_nodes import (case, compare, dpipe, fn, is_null, lit, literal_int, made, null_literal, num, number_value,
                         own, typed_null, w01)
from .tsql_numbers import exact_float, raise_overflow
from .tsql_types import kind_of, sql_type

INTEGER_DIGITS = {True: 18, False: 19}
MASK_DIGITS = 63
DECIMAL_DIGITS = 38
DOUBLE_DIGITS = 309
NET_DECIMAL_MAX = Decimal(79228162514264337593543950335)
HEX_WIDTH = {T.TINYINT: 8, T.UTINYINT: 8, T.BIT: 8, T.SMALLINT: 16, T.INT: 32, T.BIGINT: 64}  # S16 FORMAT(x, 'X')
STANDARD_DIGITS = {"N": 2, "F": 2, "D": 1, "C": 2, "P": 2, "X": 0}
NumberFormat = collections.namedtuple("NumberFormat", "letter lower grouped zeros required optional thousands",
                                      defaults=(0,))


def parse_net_number_format(pattern):
    """S16: the ``NumberFormat`` of a .NET numeric format, or None when it is not supported. ``letter``: the standard
    format N, F, D, C, P or X (None: a custom pattern), ``lower`` its case; ``grouped``: groups of three digits;
    ``zeros``: the integer digits that always show; ``required`` and ``optional``: the decimals that always show and
    those that show when they are not 0; ``thousands``: how many times the value is divided by 1000. A comma groups
    the digits only between two digit places: each one at the end of the integer part divides the value by 1000, at
    its start it has no meaning. The last 0 of the
    decimals makes each place before it required, so a 0 after a # is not supported. A blank is copied to the text
    (not supported)."""
    match = re.fullmatch(r"([NFDCPXnfdcpx])(\d{0,2})", pattern)
    if match:
        letter = match.group(1).upper()
        digits = int(match.group(2)) if match.group(2) else STANDARD_DIGITS[letter]
        if letter in ("D", "X"):
            return NumberFormat(letter, pattern[0].islower(), False, digits, 0, 0)
        return NumberFormat(letter, pattern[0].islower(), letter != "F", 1, digits, 0)
    whole, _, fraction = pattern.partition(".")
    if not re.fullmatch(r"[#0]+(,[#0]+)*,*", whole) or not re.fullmatch(r"0*#*", fraction):
        return None
    thousands = len(whole) - len(whole.rstrip(","))
    whole = whole.rstrip(",")
    grouped = "," in whole
    zeros = whole.replace(",", "").count("0")
    if "#" in whole.replace(",", "").split("0", 1)[-1] and zeros:
        return None  # a # after a 0 in the integer part: not a .NET form this rule knows
    if grouped and zeros > 1:
        return None
    return NumberFormat(None, False, grouped, zeros, fraction.count("0"), fraction.count("#"), thousands)


def _type_digits(spec, dtype):
    """The integer digits that a value of the T-SQL type ``dtype`` can have in the text of ``spec``: one more for a
    decimal that the rounding can carry, two more for the ``* 100`` of P. 0 for a type that has no exact size here."""
    k = getattr(dtype, "this", None)
    if k == T.BIGINT:
        digits = 19
    elif k == T.DECIMAL:
        precision, scale = precision_scale(dtype)
        digits = precision - scale + (1 if scale else 0)
    else:
        return 0
    return digits + (2 if spec.letter == "P" else 0)


def number_mask(spec, dtype=None):
    """The TO_CHAR mask of ``spec`` with at least the integer digits of ``dtype`` (TO_CHAR writes ``#`` characters for
    a value with more digits than the mask)."""
    if spec.letter == "X":
        return "FM" + "X" * 16
    count = max(INTEGER_DIGITS[spec.grouped] + (spec.zeros if spec.letter == "D" else 0), _type_digits(spec, dtype))
    if spec.grouped:
        count += -count % 3
    whole = "9" * (count - spec.zeros) + "0" * spec.zeros
    if spec.grouped:
        whole = ",".join(whole[i:i + 3] for i in range(0, count, 3))
    fraction = "0" * spec.required + "9" * spec.optional
    return "FM" + whole + ("." + fraction if fraction else "")


def format_operand(x, rc):
    """The number that TO_CHAR reads: a float is first rounded to 15 significant digits."""
    if kind_of(x) != "float":
        return x
    if rc.oracle:
        return fn("TO_NUMBER", fn("TO_CHAR", x, lit("9.99999999999999EEEE")))
    return exp.Cast(this=x, to=exp.DataType.build("NUMERIC", dialect="postgres"))


def _to_char(value, spec, dtype=None):
    return fn("TO_CHAR", value, lit(number_mask(spec, dtype)))


def _rounded(x, spec, dtype):
    """``ROUND(x, <the decimals of spec>)`` when the type of ``x`` has more decimals than the format shows: a negative
    value that rounds to 0 has no sign in .NET (0.00, $0.00)."""
    exact = precision_scale(dtype)
    if exact is not None and exact[1] <= spec.required + (2 if spec.letter == "P" else 0):
        return x
    return fn("ROUND", x, num(spec.required))


def _format_value(x, spec, dtype, rc):
    """The value that a standard format shows: ``_rounded`` on Oracle, whose TO_CHAR writes -0.00; PostgreSQL drops
    that sign itself."""
    return x if rc.postgres else _rounded(x, spec, dtype)


def _format_plain(x, spec, dtype, rc):
    return _to_char(_format_value(x, spec, dtype, rc), spec, dtype)


def _format_currency(x, spec, dtype, rc):
    rounded = _rounded(x.copy(), spec, dtype)
    negative = dpipe([lit("($"), _to_char(fn("ABS", x.copy()), spec, dtype), lit(")")])
    return case([(is_null(x.copy()), exp.Null()), (compare(exp.LT, rounded, num(0)), negative)],
                dpipe([lit("$"), _to_char(_format_value(x.copy(), spec, dtype, rc), spec, dtype)]))


def _format_percent(x, spec, dtype, rc):
    value = exp.Mul(this=exp.Paren(this=x.copy()), expression=num(100))
    return case([(is_null(x.copy()), exp.Null())],
                dpipe([_to_char(_format_value(value, spec, dtype, rc), spec, dtype), lit("%")]))


def _format_hex(x, spec, dtype, rc):
    """X: a negative integer is its two's complement in the width of its type (.NET), at least ``spec.zeros``
    digits."""
    width = HEX_WIDTH.get(dtype.this if dtype is not None else None, 32)
    if rc.oracle:
        unsigned = case([(compare(exp.LT, x.copy(), num(0)), exp.Add(this=x.copy(), expression=num(2 ** width)))],
                        x.copy())
        new = _to_char(unsigned, spec, dtype)
    elif width == 16:
        as_int = exp.Cast(this=x, to=exp.DataType.build("INTEGER", dialect="postgres"))
        new = fn("UPPER", fn("TO_HEX", exp.Paren(this=exp.BitwiseAnd(this=as_int, expression=num(65535)))))
    elif width == 8:
        new = fn("UPPER", fn("TO_HEX", exp.Cast(this=x, to=exp.DataType.build("INTEGER", dialect="postgres"))))
    else:
        new = fn("UPPER", fn("TO_HEX", x))
    if spec.lower:
        new = fn("LOWER", new)
    if spec.zeros:
        new = case([(compare(exp.LT, fn("LENGTH", new.copy()), num(spec.zeros)),
                     fn("LPAD", new.copy(), num(spec.zeros), lit("0")))], new)
    return new


def _format_custom(x, spec, dtype, rc):
    """A custom pattern. A value that rounds to 0 gives '' without a 0 placeholder ('#', '#.##'), else the 0 text
    without a sign (FORMAT(-0.04, '0.#') = '0'). A comma at the end of the integer part multiplies by 0.001, which is
    exact on both targets."""
    if spec.thousands:
        x = exp.Mul(this=exp.Paren(this=x), expression=num("0." + "0" * (3 * spec.thousands - 1) + "1"))
    def text(value):
        shown = _to_char(value, spec, dtype)
        return fn("RTRIM", shown, lit(".")) if spec.optional and not spec.required else shown
    if spec.zeros or spec.required:
        zero = text(num(0))
    else:
        zero = lit("")
        w01(rc, "S16")
    rounded = fn("ROUND", x.copy(), num(spec.required + spec.optional))
    return case([(compare(exp.EQ, rounded, num(0)), zero)], text(x))


NUMBER_FORMS = {"N": _format_plain, "F": _format_plain, "D": _format_plain, "C": _format_currency,
                "P": _format_percent, "X": _format_hex, None: _format_custom}


def _type_of_wide_constant_float(x, spec, dtype):
    value = x.this if isinstance(x, exp.Cast) else x
    if isinstance(value, exp.Anonymous) and value.name.upper() == "TO_BINARY_DOUBLE":
        value = value.expressions[0]
    value = number_value(value)
    if value is None or kind_of(x) != "float" or is_real(dtype) or spec.letter not in (None, "N", "F") \
            or abs(value) < Decimal(10) ** INTEGER_DIGITS[spec.grouped]:
        return None
    digits = Decimal("%.14E" % value).adjusted() + 1
    return build_type("decimal(%d, 0)" % digits) if digits <= DECIMAL_DIGITS else None


def s16_format(node, rc):
    """S16: FORMAT(number, fmt [, culture]) with the en-US culture (SQLGlot writes NUMBER_TO_STR): ``TO_CHAR(x, mask)``
    for N, F, D and the ``#,##0.00`` / ``0.##`` patterns, the C and P CASE forms, X ``TO_CHAR(x, 'FMXX..')``
    (PostgreSQL ``UPPER(TO_HEX(x))``); a float is first rounded to 15 significant digits. The culture is the argument
    or the session language (``format_culture``): en-US or en-GB (C and P: en-US only), another one is R36; E, G, R
    and other patterns are R36 (pattern). The mask has the digits of the type (``number_mask``); a float above the
    mask raises (``raise_overflow``), it does not give ``#`` characters; the mask of a constant float has its digits
    (``_type_of_wide_constant_float``). A date value is the D rules' FORMAT."""
    if made(node):
        return None
    x, fmt, culture = node.this, node.args.get("format"), node.args.get("culture")
    if kind_of(x) in ("date", "time"):
        format_culture(node, culture, rc)
        return None
    pattern = literal_text(fmt)
    if isinstance(node, exp.TimeToStr):
        # SQLGlot reads a format with d, m, y, h or s as a date format (FORMAT(qty, 'D5')); a number value keeps the
        # .NET number format: 'D' alone was mapped to a date pattern and is mapped back here
        if kind_of(x) not in NUMBER_KINDS or pattern is None:
            return None
        pattern = SINGLE_DATE_FORMATS.get(pattern, pattern)
    style = format_culture(node, culture, rc)
    if style is None:
        return None
    spec = parse_net_number_format(pattern) if pattern is not None else None
    if spec is None:
        rc.refuse("R36", node=node, message=REFUSAL_VARIANTS["R36_pattern"])
        return None
    if spec.letter in ("C", "P") and style != "us":
        rc.refuse("R36", node=node, culture="en-GB")
        return None
    if null_literal(x):
        return typed_null(rc, "nvarchar(4000)")
    if spec.letter in ("D", "X") and kind_of(x) in NUMBER_KINDS and kind_of(x) != "int":
        return typed_null(rc, "nvarchar(4000)")  # .NET D and X take integer types only: SQL Server gives NULL
    if kind_of(x) == "text":
        return None  # .NET FORMAT of a string: SQL Server returns the text unchanged only for some types; not modelled
    dtype = sql_type(x)
    value = number_value(x.this if isinstance(x, exp.Cast) else x)
    if value is not None and abs(value) > NET_DECIMAL_MAX and kind_of(x) != "float":
        rc.refuse("R25", node=node, detail="FORMAT of a number above the largest .NET decimal (7.9E28)")
        return None
    wide = _type_of_wide_constant_float(x, spec, dtype)
    dtype = dtype if wide is None else wide
    if rc.oracle and len(number_mask(spec, dtype)) - len("FM") > MASK_DIGITS:
        rc.refuse("R25", node=node, detail="a FORMAT pattern of this width: an Oracle TO_CHAR mask holds at most %d "
                                           "characters" % MASK_DIGITS)
        return None
    operand = format_operand(x, rc)
    new = NUMBER_FORMS[spec.letter](operand, spec, dtype, rc)
    if kind_of(x) == "float" and wide is None and spec.letter not in ("D", "X"):
        limit = Decimal(10) ** (INTEGER_DIGITS[spec.grouped] - (2 if spec.letter == "P" else 0))
        if value is not None and abs(value) >= limit:
            rc.refuse("R25", node=node, detail="FORMAT of a float with more integer digits than the number mask")
            return None
        if value is None:
            new = case([(compare(exp.GTE, fn("ABS", operand.copy()), num(limit)),
                         raise_overflow(operand.copy(), rc, "TEXT"))], new)
    return own(new, "S16", "nvarchar(4000)", strict=spec.letter not in ("C", "P"))


# S16: the single-letter .NET formats that SQLGlot's T-SQL parser rewrote as date patterns (date value -> letter)
SINGLE_DATE_FORMATS = {pattern: letter for letter, pattern in TSQL.FORMAT_TIME_MAPPING.items()}
STR_DIGITS = "9.9999999999999999EEEE"


def s17_str(node, rc):
    """S17: STR(x [, len [, dec]]): SQL Server rounds the 17-significant-digit decimal of the float value half away
    from zero, drops decimals until the text fits len, fills with ``*`` when the integer part does not fit and writes
    ``-0`` for a negative value that rounds to 0. Oracle: the ladder ``CASE WHEN x IS NULL THEN NULL WHEN LENGTH(t_dec)
    <= len THEN LPAD(t_dec, len) .. ELSE RPAD('*', len, '*') END`` on ``ROUND(TO_BINARY_DOUBLE(x), k)``, which rounds
    that decimal; PostgreSQL the same ladder on ``ROUND(CAST(TO_CHAR(x, STR_DIGITS) AS NUMERIC), k)``: the float8
    TO_CHAR of an EEEE pattern with 16 decimals writes the correctly rounded 17 digits. len and dec must be literals.
    The TO_CHAR mask of rung k has the m integer digits of its bound, at most the 309 digits of the largest float. A
    length over 8000 is R25. An Oracle mask holds at most 63 digits (ORA-01481), so STR longer than 63 is R25 there,
    and |x| >= 10^len is the stars before the ROUND of the BINARY_DOUBLE, whose NUMBER overflowed above 1E126
    (ORA-01426: STR(1E200, 10) is ********** on SQL Server)."""
    if made(node) or tsql_name(node) != "STR" or not 1 <= len(node.expressions) <= 3:
        return None
    x = node.expressions[0]
    length = literal_int(node.expressions[1]) if len(node.expressions) > 1 else 10
    decimals = literal_int(node.expressions[2]) if len(node.expressions) > 2 else 0
    if length is None or decimals is None:
        rc.refuse("R25", node=node, detail="STR with a length or a number of decimals that is not a literal")
        return None
    decimals = max(min(decimals, 16), 0)
    tsql = "varchar(%d)" % max(length, 1)
    if null_literal(x) or length <= 0:
        return typed_null(rc, tsql)
    if length > 8000:
        rc.refuse("R25", node=node, detail="STR with a length over 8000")
        return None
    if rc.oracle and length > MASK_DIGITS:
        rc.refuse("R25", node=node, detail="STR with a length over %d: an Oracle TO_CHAR mask holds at most %d digits"
                  % (MASK_DIGITS, MASK_DIGITS))
        return None

    def value():
        if rc.oracle:
            return fn("TO_BINARY_DOUBLE", x.copy())
        if kind_of(x) == "float" and not exact_float(x, rc):
            return x.copy()  # double precision already
        return exp.Cast(this=x.copy(), to=exp.DataType.build("DOUBLE PRECISION", dialect="postgres"))

    def rounded(k):
        if rc.oracle:
            return exp.Round(this=value(), decimals=num(k))
        digits17 = exp.Cast(this=fn("TO_CHAR", value(), lit(STR_DIGITS)),
                            to=exp.DataType.build("NUMERIC", dialect="postgres"))
        return fn("ROUND", digits17, num(k))

    # the text of rung k is the sign of x and the digits of |round(x, k)| (one rounding, also for -0.00); it fits
    # len when |round(x, k)| < 10^m, m = len - (k decimals and the point) - (1 for the sign): one more rounding, not a
    # second text (STR wrote 40-51 KB on PostgreSQL)
    negative = compare(exp.LT, value(), num(0))
    sign = case([(negative, lit("-"))], lit(""))
    stars = fn("RPAD", lit("*"), num(length), lit("*")) if rc.oracle else fn("REPEAT", lit("*"), num(length))
    whens = [(is_null(x.copy()), exp.Null())]
    if rc.oracle:
        whens.append((compare(exp.GTE, fn("ABS", value()), exp.Literal.number("1E%d" % length)), stars.copy()))
    for k in range(decimals, -1, -1):
        room = length - (k + 1 if k else 0)
        digits = min(room, DOUBLE_DIGITS)
        mask = "FM" + "9" * max(digits - 1, 0) + "0" + ("." + "0" * k if k else "")
        text = dpipe([sign.copy(), fn("TO_CHAR", fn("ABS", rounded(k)), lit(mask))])
        bounds = [Decimal(10) ** d if d >= 1 else Decimal(0) for d in (min(room - 1, digits), digits)]
        limit = case([(negative.copy(), num(bounds[0]))], num(bounds[1]))
        whens.append((compare(exp.LT, fn("ABS", rounded(k)), limit), fn("LPAD", text, num(length))))
    return own(case(whens, stars), "S17", tsql)
