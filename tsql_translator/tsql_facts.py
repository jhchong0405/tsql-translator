"""Target-type facts of the T-SQL translator.

One owner of what SQL Server 2022 does with a value that it converts to a target type: the range of the target for
each source family, the grid and the rounding, the order of the rounding and the range check, and the SQL Server
error of each bound. The measured facts are the data module ``tsql_facts_data`` (written by
``tools/tsql_target_facts.py`` from ``tools/tsql_target_facts.json``: 1,861 facts of SQL Server 2022 CU26). This
module reads them and gives:

* ``source_value(family, text, params)``: the exact value (a ``Fraction``) that SQL Server holds for a literal of a
  source family: a float literal is its binary64 value (0 below ``DBL_MIN``: SQL Server flushes a subnormal float
  literal), a real its binary32 value, decimal(p,s) the literal rounded half away from zero at s, money and
  smallmoney at 4 decimals, bit 0 or 1. Literals and run-time values then take one plan.
* ``final(target, family)``: the ``Final`` plan of a conversion of a number family to a number, datetime or
  smalldatetime target: the rounding, its step, the least and the greatest rounded value inside the range and the
  error number of each side. The order is always "round, then check" for these families (the facts of every
  number target and of datetime and smalldatetime from a number).
* ``convert(target, family, value)``: the SQL Server result of an exact source value under ``final``: a
  ``Fraction`` (days since 1900-01-01 for datetime and smalldatetime), or ``Raise(msg)``. The static check group gp
  replays every measured fact of these pairs through it.
* ``read_number_text(text, target)``: the exact value of a text converted to a number target, or ``Raise(msg)``.
* ``bounds_facts(target, family)``: the facts rows of a pair (the evidence of its bounds).

The target finalizer (``tsql_casts.finalize``) reads these:

* ``grid_bounds(target)``: the whole units of a day of datetime (ticks of 1/300 s) and smalldatetime (minutes) and
  the least and the greatest unit count inside the range, for the run-time form of a number converted to them.
* ``text_final(target, family)``: the ``TextFinal`` plan of a value of a family converted to char(n), nchar(n),
  varchar(n) or nvarchar(n): what a text longer than n gives (cut, '*', or the SQL Server error), the padding of
  char(n) and nchar(n) and its side, and the NULL of TRY_CAST.
* ``UUID_TEXT``: the length of the uniqueidentifier text that SQL Server reads and writes (36 characters; the
  characters after it are ignored).

The other target types (date, time, datetime2, datetimeoffset) and the date source families of the number targets are
facts rows only: their rules are in ``tsql_facts_data.FACTS`` and no plan reads them yet.
"""

import math
import re
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from . import tsql_facts_data

INTS = {"tinyint": (0, 255), "smallint": (-32768, 32767), "int": (-2147483648, 2147483647),
        "bigint": (-9223372036854775808, 9223372036854775807)}
MONEYS = {"money": (Fraction(-9223372036854775808, 10000), Fraction(9223372036854775807, 10000)),
          "smallmoney": (Fraction(-2147483648, 10000), Fraction(2147483647, 10000))}
REAL_MAX = Fraction((1 << 24) - 1) * Fraction(2) ** 104
FLOAT_MAX = Fraction((1 << 53) - 1) * Fraction(2) ** 971
DBL_MIN = Fraction(2) ** -1022
TICKS_PER_DAY = 25920000
MINUTES_PER_DAY = 1440
DATETIME_DAYS = (-53690, 2958463)
SMALLDATETIME_DAYS = (0, 65535)
NUMBER_FAMILIES = ("int", "bigint", "decimal", "float", "real", "money", "smallmoney", "bit")
NUMBER_TARGETS = tuple(INTS) + ("decimal", "money", "smallmoney", "bit", "real", "float", "datetime", "smalldatetime")
FAMILY_NAMES = {"tinyint": "int", "smallint": "int", "int": "int", "bigint": "bigint", "numeric": "decimal",
                "decimal": "decimal", "float": "float", "real": "real", "money": "money", "smallmoney": "smallmoney",
                "bit": "bit"}
TARGET_KEYS = {"decimal": "decimal(p,s)", "numeric": "decimal(p,s)"}
HALF = Fraction(1, 2)
GRID_UNITS = {"datetime": TICKS_PER_DAY, "smalldatetime": MINUTES_PER_DAY}
GRID_DAYS = {"datetime": DATETIME_DAYS, "smalldatetime": SMALLDATETIME_DAYS}
TEXT_TARGETS = ("char(n)", "nchar(n)", "varchar(n)", "nvarchar(n)")
TEXT_FAMILIES = {"tinyint": "int", "smallint": "int", "int": "int", "bigint": "bigint", "numeric": "decimal",
                 "decimal": "decimal", "float": "float", "real": "real", "money": "money", "smallmoney": "smallmoney",
                 "bit": "bit", "text": "text", "date": "date", "time": "time", "datetime": "datetime",
                 "smalldatetime": "smalldatetime", "datetime2": "datetime2", "datetimeoffset": "datetimeoffset",
                 "uniqueidentifier": "uniqueidentifier", "uuid": "uniqueidentifier"}
RIGHT_JUSTIFIED = ("money", "smallmoney")
UUID_TEXT = 36
INTEGER_TEXT = r"^ *[+-]? *[0-9]* *$"
# X08: the text that TRY_CAST(.. AS decimal) reads (SQL Server 2022: spaces around and after the sign; '' / blank /
# a lone sign / tab, CR, LF / exponent / $ / , give NULL)
DECIMAL_TEXT = r"^ *[+-]? *([0-9]+\.?[0-9]*|\.[0-9]+) *$"
# X08: the texts that TRY_CAST / TRY_CONVERT read as float, real, money or smallmoney (SQL Server
# 2022, measured: funcs/try_number_*). WHITE: the Unicode white space (U+0009-U+000D, U+0020, U+0085, U+00A0,
# U+1680, U+180E, U+2000-U+200A, U+2028, U+2029, U+202F, U+205F, U+3000; not U+200B or U+FEFF). CURRENCY: the
# currency symbols of money. float: white space before the number, spaces after it, one sign, an exponent e, E, d or
# D; '' and spaces are 0. money: spaces, then one sign and one currency symbol in either order (spaces between them),
# spaces, digits and commas on both sides of one point, then white space; no digit is 0.
TRY_WHITE = [0x9, 0xA, 0xB, 0xC, 0xD, 0x20, 0x85, 0xA0, 0x1680, 0x180E] + list(range(0x2000, 0x200B)) + [
    0x2028, 0x2029, 0x202F, 0x205F, 0x3000]
TRY_CURRENCY = [0x24, 0xA2, 0xA3, 0xA4, 0xA5, 0x9F2, 0x9F3, 0xE3F, 0x17DB] + list(range(0x20A0, 0x20B2)) + [
    0xFDFC, 0xFE69, 0xFF04, 0xFFE0, 0xFFE1, 0xFFE5, 0xFFE6]
FLOAT_TRY_TEXT = r"^[W]*[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eEdD][+-]?[0-9]+)? *$"
MONEY_TRY_TEXT = r"^ *([+-] *[C]?|[C] *[+-]?)? *[0-9,]*\.?[0-9,]*[W]*$"


def _try_set(codes, python=False, oracle=False):
    """The characters ``codes`` for a bracket expression: Python text, Oracle UNISTR text, PostgreSQL ARE escapes
    (each character on its own: a range depends on the collation)."""
    if python:
        return "".join(re.escape(chr(c)) for c in codes)
    if oracle:
        return "".join("\\%04X" % c for c in codes)
    return "".join("\\u%04x" % c for c in codes)


def _python_try(template):
    sets = {"W": TRY_WHITE, "C": TRY_CURRENCY}
    return re.compile(re.sub(r"\[([WC])\]", lambda m: "[%s]" % _try_set(sets[m.group(1)], python=True), template))


FLOAT_TRY_RE = _python_try(FLOAT_TRY_TEXT)
MONEY_TRY_RE = _python_try(MONEY_TRY_TEXT)
TRY_LEAD_WHITE = "".join(chr(c) for c in TRY_WHITE)


@dataclass(frozen=True)
class Raise:
    """The SQL Server error of a conversion (``msg``: its number; None when the facts name none)."""
    msg: object


@dataclass(frozen=True)
class Final:
    """The plan of a conversion of a number family to a number, datetime or smalldatetime target: ``rounding`` one of
    "exact", "truncate" (toward zero), "half_away" (the nearest multiple of ``step``, a tie away from zero; also the
    datetime tick and the smalldatetime minute of a day number), "binary32" or "binary64" (the nearest
    binary value, a tie to even), "nonzero" (bit); ``low`` and ``high`` the least and the greatest rounded value
    inside the range (None: no range error); ``msg_low`` and ``msg_high`` the SQL Server error numbers below and
    above; ``order`` "round, then check" (every measured pair of these families)."""
    target: str
    family: str
    rounding: str
    step: object
    low: object
    high: object
    msg_low: object
    msg_high: object
    order: str = "round, then check"


def _rows():
    fields = tsql_facts_data.FIELDS
    return [dict(zip(fields, row)) for row in tsql_facts_data.FACTS]


ROWS = _rows()


def bounds_facts(target, family):
    """The facts rows (dicts of ``tsql_facts_data.FIELDS``) of a target key of the facts ("decimal(p,s)",
    "datetime") and a source family."""
    return [row for row in ROWS if row["target"] == target and row["family"] == family]


def _msg(target, family, field):
    for row in bounds_facts(target, family):
        if row["field"] == field and row["msg"] is not None:
            return row["msg"]
    return None


def _errors(target, family):
    """(error below, error above) of a pair: the error rows of its bounds, else the error that its ``part_1e`` row
    measured."""
    below, above = _msg(target, family, "error_below"), _msg(target, family, "error_above")
    if below is None and above is None:
        below = above = _msg(target, family, "part_1e")
    return (below if below is not None else above), (above if above is not None else below)


def target_parts(target):
    """(family, precision, scale) of a target type text ("decimal(10,2)", "int", "datetime"); float(1) to float(24)
    are real (binary32: SQL Server measured, CAST(16777217 AS float(24)) is 16777216), float(25) to float(53) float."""
    name, _, rest = target.replace(" ", "").partition("(")
    name = name.lower()
    if name in ("decimal", "numeric"):
        params = [int(v) for v in rest.rstrip(")").split(",") if v] if rest else [18, 0]
        return "decimal", params[0], params[1] if len(params) > 1 else 0
    if name == "float" and rest and rest.rstrip(")").isdigit():
        return ("real" if int(rest.rstrip(")")) <= 24 else "float"), None, None
    return name, None, None


def final(target, family):
    """The ``Final`` plan of converting a value of ``family`` (a key of ``NUMBER_FAMILIES``, or a type name that
    ``FAMILY_NAMES`` maps) to ``target`` (a type text: "tinyint", "decimal(10,2)", "money", "datetime"); None for a
    pair outside the number families and targets."""
    family = FAMILY_NAMES.get(family, family)
    name, precision, scale = target_parts(target)
    if family not in NUMBER_FAMILIES or name not in NUMBER_TARGETS:
        return None
    key = TARGET_KEYS.get(name, name)
    msg_low, msg_high = _errors(key, family)
    if name in INTS:
        low, high = INTS[name]
        rounding = {"float": "truncate", "real": "truncate", "decimal": "truncate", "money": "half_away",
                    "smallmoney": "half_away"}.get(family, "exact")
        return Final(name, family, rounding, Fraction(1), Fraction(low), Fraction(high), msg_low, msg_high)
    if name == "decimal":
        step = Fraction(1, 10 ** scale)
        top = Fraction(10 ** precision - 1, 10 ** scale)
        return Final("decimal(%d,%d)" % (precision, scale), family, "half_away", step, -top, top, msg_low, msg_high)
    if name in MONEYS:
        low, high = MONEYS[name]
        return Final(name, family, "half_away", Fraction(1, 10000), low, high, msg_low, msg_high)
    if name == "bit":
        return Final(name, family, "nonzero", None, None, None, None, None)
    if name == "real":
        return Final(name, family, "binary32", None, -REAL_MAX, REAL_MAX, msg_low, msg_high)
    if name == "float":
        return Final(name, family, "binary64", None, -FLOAT_MAX, FLOAT_MAX, msg_low, msg_high)
    step = Fraction(1, GRID_UNITS[name])
    low, high = GRID_DAYS[name]
    return Final(name, family, "half_away", step, Fraction(low), high + 1 - step, msg_low, msg_high)


def grid_bounds(target):
    """(units per day, least unit count, greatest unit count) of the run-time form of a day number converted to
    ``target`` ("datetime": ticks of 1/300 s, "smalldatetime": minutes): the day number rounded half away from zero
    to a whole unit is inside the range exactly when its unit count is between the two; None for
    another target."""
    name = target_parts(target)[0]
    if name not in GRID_UNITS:
        return None
    units = GRID_UNITS[name]
    low, high = GRID_DAYS[name]
    return units, low * units, (high + 1) * units - 1


def nearest_binary(value, bits, emin):
    """The binary floating-point value of ``bits`` significant bits (subnormal below 2^``emin``) nearest to the
    exact ``value``, a tie to even; the exponent is not bounded above (the caller checks the range)."""
    value = Fraction(value)
    if value == 0:
        return Fraction(0)
    sign = -1 if value < 0 else 1
    a = abs(value)
    e = a.numerator.bit_length() - a.denominator.bit_length()
    if Fraction(2) ** e > a:
        e -= 1
    ulp = Fraction(2) ** (max(e, emin) - bits + 1)
    m = a / ulp
    n = m.numerator // m.denominator
    rest = m - n
    if rest > HALF or rest == HALF and n % 2 == 1:
        n += 1
    return sign * n * ulp


def binary64(value):
    return nearest_binary(value, 53, -1022)


def binary32(value):
    return nearest_binary(value, 24, -126)


def half_away(value, step):
    n = abs(Fraction(value)) / step + HALF
    return (1 if value >= 0 else -1) * (n.numerator // n.denominator) * step


def round_value(plan, value):
    """The value ``value`` (exact) rounded as ``plan`` says (before its range check)."""
    value = Fraction(value)
    if plan.rounding == "truncate":
        return Fraction(math.trunc(value))
    if plan.rounding == "half_away":
        return half_away(value, plan.step)
    if plan.rounding == "binary32":
        return binary32(value)
    if plan.rounding == "binary64":
        return binary64(value)
    if plan.rounding == "nonzero":
        return Fraction(0 if value == 0 else 1)
    return value


def convert(target, family, value):
    """The SQL Server result of converting the exact source ``value`` of ``family`` to ``target``: the rounded value
    (a ``Fraction``; days since 1900-01-01 for datetime and smalldatetime) or ``Raise(msg)`` outside the range;
    None for a pair that ``final`` does not plan."""
    plan = final(target, family)
    if plan is None:
        return None
    if isinstance(value, Raise):
        return value
    rounded = round_value(plan, value)
    if plan.low is not None and rounded < plan.low:
        return Raise(_result_space(target, family, rounded, plan.msg_low))
    if plan.high is not None and rounded > plan.high:
        return Raise(_result_space(target, family, rounded, plan.msg_high))
    return rounded


MONEY_SPACE = {"money": 234, "smallmoney": 292}
MONEY_INT_SPACE = 237


def _result_space(target, family, value, msg):
    """The message of an overflow of a money or smallmoney value: into a decimal whose scale and the integer digits of the
    value need more than 38 digits, Msg 234
    (money) or 292 (smallmoney), "There is insufficient result space to convert a money value to numeric" (money
    922337203685477.5807 into decimal(38,24), 1.0000 into decimal(38,38); 999.995 into decimal(5,2) stays Msg 8115);
    a money value past the int range into tinyint or smallint, Msg 237 (256.0000 into tinyint stays Msg 232). Any
    other overflow keeps ``msg``."""
    if family not in MONEY_SPACE:
        return msg
    name, _, scale = target_parts(target)
    whole = abs(value.numerator) // value.denominator
    if name == "decimal" and (len(str(whole)) if whole else 0) + (scale or 0) > 38:
        return MONEY_SPACE[family]
    if name in ("tinyint", "smallint") and family == "money" and whole > 2147483647:
        return MONEY_INT_SPACE
    return msg


def _literal_family(exact):
    """The source family of a number literal of the value ``exact`` (an integer of the int range is an int literal,
    another number a decimal literal), for the error of its conversion to the source type."""
    return "int" if exact.denominator == 1 and INTS["int"][0] <= exact <= INTS["int"][1] else "decimal"


def source_value(family, text, precision=None, scale=None):
    """The exact value that SQL Server holds for the literal ``text`` of a source family (see the module text);
    ``Raise(None)`` when the literal is no value of the family. A value outside the range of its source type raises
    the error of that conversion: ``family`` may name the type
    (tinyint, smallint, int, bigint, money, smallmoney, float(n))."""
    name = target_parts(family)[0] if family not in INTS else family
    family = FAMILY_NAMES.get(name, name)
    text = text.strip().strip("'").strip()
    try:
        exact = Fraction(Decimal(text))
    except ArithmeticError:
        return Raise(None)
    if name in INTS:
        if exact.denominator != 1:
            return Raise(None)
        low, high = INTS[name]
        if not low <= exact <= high:
            return Raise(_msg(name, _literal_family(exact), "error_above") or 8115)
        return exact
    if family == "decimal":
        rounded = half_away(exact, Fraction(1, 10 ** (scale or 0)))
        if precision is not None and abs(rounded) >= 10 ** (precision - (scale or 0)):
            return Raise(8115)
        return rounded
    if family == "float":
        value = binary64(exact)
        if abs(value) > FLOAT_MAX:
            return Raise(None)
        return Fraction(0) if abs(value) < DBL_MIN else value
    if family == "real":
        value = binary32(binary64(exact))
        return value if abs(value) <= REAL_MAX else Raise(232)
    if family in MONEYS:
        value = half_away(exact, Fraction(1, 10000))
        low, high = MONEYS[family]
        if not low <= value <= high:
            return Raise(_msg(family, _literal_family(exact), "error_above") or 8115)
        return value
    if family == "bit":
        return Fraction(0 if exact == 0 else 1)
    return Raise(None)


TEXT_ERRORS = {"tinyint": 245, "smallint": 245, "int": 245, "bigint": 8114, "bit": 245, "decimal": 8114, "float": 8114,
               "real": 8114, "money": 235, "smallmoney": 293}


def one_space(text):
    return re.sub(" +", " ", text)


LONGEST_PART = 400


def _exact(text):
    sign, digits = ("-" if "-" in text else ""), text.lstrip("+-")
    whole, _, fraction = digits.partition(".")
    whole = whole.lstrip("0")
    if len(whole) > LONGEST_PART:
        whole, fraction = "1" + "0" * LONGEST_PART, ""
    return Fraction(Decimal("%s%s.%s" % (sign, whole or "0", fraction[:LONGEST_PART] or "0")))


def _text_number(text, name):
    text = one_space(text)
    if name == "bit" and text.strip(" ").lower() in ("true", "false"):
        return Fraction(text.strip(" ").lower() == "true")
    if name in INTS or name == "bit":
        if not re.fullmatch(INTEGER_TEXT, text):
            return None
        cleaned = text.replace(" ", "")
        return _exact(cleaned) if cleaned.lstrip("+-") else Fraction(0)
    if name == "decimal":
        return _exact(text.replace(" ", "")) if re.fullmatch(DECIMAL_TEXT, text) else None
    if name in MONEYS:
        if not MONEY_TRY_RE.fullmatch(text):
            return None
        cleaned = re.sub(r"[^0-9.-]", "", text)
        return _exact(cleaned) if re.search(r"[0-9]", cleaned) else Fraction(0)
    if not text.strip(" "):
        return Fraction(0)
    if not FLOAT_TRY_RE.fullmatch(text):
        return None
    value = float(text.lstrip(TRY_LEAD_WHITE).rstrip(" ").replace("d", "e").replace("D", "e"))
    if math.isinf(value):
        return Fraction(2 if value > 0 else -2) ** 1025
    return Fraction(0) if name == "float" and abs(value) < DBL_MIN else Fraction(value)


def read_number_text(text, target):
    name = target_parts(target)[0]
    if name not in TEXT_ERRORS:
        return None
    value = _text_number(text, name)
    if value is None:
        return Raise(TEXT_ERRORS[name])
    plan = final(target, "decimal")
    rounded = round_value(plan, value)
    if plan.low is not None and not plan.low <= rounded <= plan.high:
        return Raise(_errors(TARGET_KEYS.get(name, name), "text")[rounded > plan.high])
    return rounded


@dataclass(frozen=True)
class TextFinal:
    """The plan of a value of ``family`` converted to the text target ``target`` ("char(n)", "nchar(n)",
    "varchar(n)", "nvarchar(n)"): ``too_long`` what a SQL Server text longer than n gives: "cut" (the first n
    characters), "star" ('*'), "error" (``msg``, the SQL Server error; TRY_CAST gives NULL there: ``try_null``);
    ``pad`` True for char(n) and nchar(n) (blanks to n characters), ``right`` True when the padding goes before the
    text (money and smallmoney in char(n) and nchar(n): '    5.00')."""
    target: str
    family: str
    too_long: str
    msg: object
    pad: bool
    right: bool
    try_null: bool


def text_final(target, family):
    """The ``TextFinal`` plan of converting a value of ``family`` (a key of ``TEXT_FAMILIES``) to the text type
    ``target`` (a type text: "char(10)", "nvarchar(5)"; or a key of ``TEXT_TARGETS``); None for a pair that the
    facts do not hold. The rule is the ``truncation`` row of the pair: its ``result`` is "star" (int into char(n) and
    varchar(n)), "error" (``msg``: the SQL Server error number) or "cut"; the padding is the ``padding`` row (char(n)
    and nchar(n) pad, varchar(n) and nvarchar(n) keep the value). A text is cut in CAST, TRY_CAST and CONVERT (its
    text names Msg 2628 for an INSERT into a column)."""
    name = target_parts(target)[0]
    key = name + "(n)" if not target.endswith("(n)") else target
    family = TEXT_FAMILIES.get(family, family)
    if key not in TEXT_TARGETS:
        return None
    rows = {row["field"]: row for row in bounds_facts(key, family)}
    rule = rows.get("truncation")
    if rule is None:
        return None
    too_long, msg = rule["result"], rule["msg"]
    pad = key in ("char(n)", "nchar(n)")
    return TextFinal(key, family, too_long, msg, pad, pad and family in RIGHT_JUSTIFIED, too_long == "error")


def facts_counts():
    """(rows, target types, source families) of the facts table."""
    return (len(ROWS), len({row["target"] for row in ROWS}), len({(row["target"], row["family"]) for row in ROWS}))
