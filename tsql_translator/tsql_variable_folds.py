import datetime
import re
import struct
from decimal import ROUND_HALF_UP, Context, Decimal, InvalidOperation
from fractions import Fraction

from sqlglot import exp

from . import tsql_facts
from . import tsql_literals
from .tsql_base import (FLOAT_TYPES, INT_RANGES, MONEY_RANGES, T, UNICODE_TYPES, in_int_range, is_real, literal_text,
                        precision_scale, text_length)
from .tsql_date_text import (TICKS, Moment, _date_text, _pg_cut, _target_kind, _timestamp_text, datetime_grid, fit,
                             parse_literal, parse_moment, strdt_mode)
from .tsql_date_values import GRID_GUARDS
from .tsql_types import INT_MIN_DIGITS, decimal_result, ps_of


def _v01_shown(dtype):
    return dtype.sql(dialect="tsql").lower() if isinstance(dtype, exp.DataType) else "?"


# -- V01 constants (section 1.5 item 2) -----------------------------------------------------------------------

def _number(node):
    """Decimal value of a numeric literal expression (literals, unary minus, + - * / %), or None. A zero has no
    sign."""
    value = _signed_number(node)
    return value if value or value is None else abs(value)


def _signed_number(node):
    if isinstance(node, exp.Paren) or (isinstance(node, exp.Cast) and node.meta_get("tsql_v01_cast")):
        return _number(node.this)
    if isinstance(node, exp.Literal) and not node.is_string:
        try:
            return Decimal(node.name)
        except InvalidOperation:
            return None
    if isinstance(node, exp.Neg):
        value = _number(node.this)
        return -value if value is not None else None
    if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
        a, b = _number(node.this), _number(node.expression)
        if a is None or b is None:
            return None
        if isinstance(node, (exp.Add, exp.Sub, exp.Mul)):
            value = a + b if isinstance(node, exp.Add) else a - b if isinstance(node, exp.Sub) else a * b
            scale = _decimal_scale(node)
            return _round_half_away(value, scale) if scale is not None else value
        if b == 0:
            return None
        if isinstance(node, exp.Mod):
            return a - b * Decimal(int(a / b))
        if a == a.to_integral_value() and b == b.to_integral_value() and _int_typed(node.this) \
                and _int_typed(node.expression):
            return Decimal(int(a / b))
        return None  # decimal division: keep the expression (X02 decides its scale)
    return None


def _decimal_ps(node):
    """T-SQL (precision, scale) of a constant operand: a typed value (a decimal or an integer variable), a CAST to
    decimal, a number literal; None when it is not known."""
    while isinstance(node, exp.Paren) or (isinstance(node, exp.Cast) and node.meta_get("tsql_v01_cast")):
        node = node.this
    dtype = node.type if node.meta_get("tsql_type") and isinstance(getattr(node, "type", None), exp.DataType) \
        else node.to if isinstance(node, exp.Cast) else None
    if dtype is not None:
        if dtype.this == exp.DataType.Type.DECIMAL and len(dtype.expressions) == 2:
            return tuple(int(e.this.name) for e in dtype.expressions)
        return ps_of(dtype) if dtype.this in INT_RANGES else None
    if isinstance(node, exp.Neg):
        return _decimal_ps(node.this)
    if isinstance(node, exp.Literal) and not node.is_string and re.fullmatch(r"\d+(\.\d*)?", node.name):
        whole, _, frac = node.name.partition(".")
        return max(len(whole.lstrip("0")) + len(frac), 1), len(frac)
    return None


def _decimal_scale(node):
    """The scale that SQL Server rounds a constant decimal + - * to when its result passes 38 digits (12.3456 *
    12.3456 of numeric(28,10) values is 152.413839: tsql_types.decimal_result), 4 for money * money, or None."""
    if isinstance(node, exp.Mul) and _money_type(node.this) and _money_type(node.expression):
        return 4
    pa, pb = _decimal_ps(node.this), _decimal_ps(node.expression)
    if pa is None or pb is None:
        return None
    op = "mul" if isinstance(node, exp.Mul) else "add"
    _, scale = decimal_result(op, pa, pb)
    return scale if scale < (pa[1] + pb[1] if op == "mul" else max(pa[1], pb[1])) else None


def _money_type(node):
    while isinstance(node, (exp.Paren, exp.Neg)) or (isinstance(node, exp.Cast) and node.meta_get("tsql_v01_cast")):
        node = node.this
    if node.meta_get("tsql_type") and isinstance(getattr(node, "type", None), exp.DataType):
        return node.type.this if node.type.this in MONEY_RANGES else None
    if isinstance(node, exp.Literal):
        return T.MONEY if node.meta_get("tsql_money") or node.meta_get("tsql_v01_money") else None
    if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
        sides = (node.this, node.expression)
        types = [_money_type(side) for side in sides]
        if any(types) and all(found or _int_typed(side) for found, side in zip(types, sides)):
            return T.MONEY if T.MONEY in types else T.SMALLMONEY
    return None


def _decimal_overflow(node):
    if not isinstance(node, (exp.Add, exp.Sub, exp.Mul)):
        return False
    money = _money_type(node)
    if money is not None:
        value = _number(node)
        return value is not None and not MONEY_RANGES[money][0] <= value <= MONEY_RANGES[money][1]
    pa, pb, value = _decimal_ps(node.this), _decimal_ps(node.expression), _number(node)
    if pa is None or pb is None or value is None:
        return False
    precision, scale = decimal_result("mul" if isinstance(node, exp.Mul) else "add", pa, pb)
    return abs(value) >= Decimal(10) ** (precision - scale)


def _int_min(node):
    return isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal) and node.this.name == INT_MIN_DIGITS \
        and not node.this.meta_get("tsql_type") and not node.this.meta_get("tsql_money")


def _int_typed(node):
    """True when SQL Server computes the constant ``node`` as an integer: an integer literal of the int range (a larger
    one is numeric: 3000000000 / 7 is 428571428.571428), -2147483648, a value of an integer type and their
    arithmetic, not the value of a float, decimal or money variable (DECLARE @v float = 3: @v / 2 is 1.5, not 1)."""
    if node.meta_get("tsql_type") and isinstance(getattr(node, "type", None), exp.DataType):
        return node.type.this in INT_RANGES
    if isinstance(node, exp.Cast):
        return node.to.this in INT_RANGES
    if _int_min(node):
        return True
    if isinstance(node, (exp.Paren, exp.Neg)):
        return _int_typed(node.this)
    if isinstance(node, exp.Literal):
        return not node.is_string and node.name.isdigit() and in_int_range(int(node.name))
    if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
        return _int_typed(node.this) and _int_typed(node.expression)
    return False


def _float_number(node):
    """The IEEE double value of a constant number expression as SQL Server computes it in float (a literal,
    unary minus, + - * /), or None (overflow, division by zero, a decimal division, not a constant). A part
    without a float literal has the type of its own operands first (7 / 2 is the integer 3 before + 1E0 makes
    it float, as on SQL Server); only then does it join the float arithmetic. A part whose float literals are all
    the value of a real variable (``tsql_v01_real``) computes in real (``_float_typed``)."""
    found = _float_typed(node)
    return float(found[0]) if found is not None else None


def _float_typed(node):
    """(value, kind) of a constant number expression: kind "exact" (int or decimal: the Decimal value), "real" or
    "float" (the value as a float), or None. SQL Server types real op int, real op decimal and real op real as
    real: the other operand converts to real and the result rounds to real (binary32); with a float operand the
    operation is float."""
    if not re.search(r"[eE]", _literal_digits(node)):
        exact = _number(node)
        return (exact, "exact") if exact is not None else None
    if isinstance(node, exp.Paren) or (isinstance(node, exp.Cast) and node.meta_get("tsql_v01_cast")):
        return _float_typed(node.this)
    if isinstance(node, exp.Literal) and not node.is_string:
        try:
            value = float(node.name)
        except ValueError:
            return None
        if value in (float("inf"), float("-inf")):
            return None
        return value, "real" if node.meta_get("tsql_v01_real") else "float"
    if isinstance(node, exp.Neg):
        found = _float_typed(node.this)
        return (-found[0], found[1]) if found is not None else None
    if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div)):
        a, b = _float_typed(node.this), _float_typed(node.expression)
        if a is None or b is None:
            return None
        kind = "float" if "float" in (a[1], b[1]) else "real"
        x, y = (_real_value(a[0]), _real_value(b[0])) if kind == "real" else (float(a[0]), float(b[0]))
        if x is None or y is None or (isinstance(node, exp.Div) and y == 0):
            return None
        value = x + y if isinstance(node, exp.Add) else x - y if isinstance(node, exp.Sub) else \
            x * y if isinstance(node, exp.Mul) else x / y
        if kind == "real":
            value = _real_value(value) if abs(value) != float("inf") else None
        return (value, kind) if value is not None and abs(value) != float("inf") else None
    return None


def _real_value(value):
    """The real (binary32) nearest to an exact or float value, or None past the real range (SQL Server Msg 232)."""
    rounded = tsql_facts.binary32(Fraction(value))
    return float(rounded) if abs(rounded) <= tsql_facts.REAL_MAX else None


def _literal_digits(node):
    return "".join(n.name for n in node.find_all(exp.Literal) if not n.is_string)


def _text(node):
    """Text of a string expression of literals (+ concatenation), or None."""
    if isinstance(node, exp.Paren) or (isinstance(node, exp.Cast) and node.meta_get("tsql_v01_cast")):
        return _text(node.this)
    text = literal_text(node)
    if text is not None:
        return text
    if isinstance(node, (exp.Add, exp.DPipe)):
        a, b = _text(node.this), _text(node.expression)
        if a is not None and b is not None:
            return a + b
    return None


def _round_half_away(value, scale):
    exact = Context(prec=max(value.adjusted(), 0) + scale + 2)
    rounded = value.copy_abs().quantize(Decimal(1).scaleb(-scale), ROUND_HALF_UP, exact)
    return rounded.copy_negate() if value < 0 else rounded


MONEY_LIMITS = {kind: high for kind, (_, high) in MONEY_RANGES.items()}
def _text_number(value, dtype, rc):
    kind, text = dtype.this, _text(value)
    for literal in value.find_all(exp.Literal):
        if literal.is_string:
            tsql_literals.refuse_code_page(literal.name, literal, rc)
    target = "real" if is_real(dtype) else "float" if kind in FLOAT_TYPES else "tinyint" if kind == T.UTINYINT else (
        "decimal(%d,%d)" % (precision_scale(dtype) or (18, 0)) if kind == T.DECIMAL else kind.value.lower())
    number = tsql_facts.read_number_text(text, target)
    if isinstance(number, tsql_facts.Raise):
        rc.refuse("R25", detail="SQL Server raises an error here (Msg %d: conversion failed when converting the "
                                "varchar value '%s' to data type %s)" % (number.msg, text[:40], _v01_shown(dtype)))
    return Decimal(number.numerator) / number.denominator


BASIC_DATE = re.compile(r"(\d{4})(\d{2})(\d{2})")
SEPARATED_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
ISO_DATETIME = re.compile(r"(\d{4})-(\d{2})-(\d{2})([ T])(\d{2}):(\d{2})(?::(\d{2})(\.\d+)?)?")
DATE_BOUND = re.compile(r"(?:DATE |TIMESTAMP )?'?([^']+)'?")


def _moment(text):
    return parse_moment(DATE_BOUND.fullmatch(text).group(1), strdt_mode("datetime2"))


def _exact_datetime(moment):
    return moment._replace(ticks=(2 * round(Fraction(moment.ticks * 300, TICKS)) * TICKS + 300) // 600)


def _copied_date(value, dtype, rc):
    """The value of a date or datetime variable (a typed literal) converted to ``dtype`` with the measured rules of a
    CAST: a date drops the time, datetime rounds to 1/300 s, smalldatetime to the minute (up from 30 s) and
    datetime2(n) to n digits from the exact value; a value outside the range of the type (``GRID_GUARDS``) is
    SQL Server Msg 242, or the largest value of the type where SQL Server stops there."""
    kind, digits = _target_kind(dtype)
    source, _ = _target_kind(value.type if isinstance(value.type, exp.DataType) else None)
    moment = value.meta_get("tsql_moment") or _moment(value.name)
    key = moment.when, moment.ticks, moment.nanos
    low, high, clamp = (None if bound is None else _moment(bound[0] if isinstance(bound, tuple) else bound)
                        for bound in GRID_GUARDS.get((kind, source), (None, None, None)))
    above = high is not None and key >= (high.when, high.ticks, high.nanos)
    if (low is not None and key < (low.when, low.ticks, low.nanos)) or (above and clamp is None):
        rc.refuse("R25", detail="SQL Server raises an error here (Msg 242: the %s value %s is out of the range of %s)"
                                % (source, _timestamp_text(moment), kind))
    if above:
        moment = clamp
    elif kind == "datetime":
        moment = datetime_grid(moment)
    elif kind == "smalldatetime":
        moment = Moment(moment.when.replace(second=0) + datetime.timedelta(minutes=moment.when.second // 30))
    elif kind == "datetime2":
        moment = fit(_exact_datetime(moment) if source == "datetime" else moment, kind, digits)
    if kind == "date":
        return tsql_literals.typed_literal("DATE", _date_text(moment), "date")
    shown = _pg_cut(moment, rc) if rc.postgres else moment
    text = _timestamp_text(shown._replace(ticks=0))
    if shown.ticks:
        text += ".%03d" % (shown.ticks // 10000) if kind == "datetime" else (".%07d" % shown.ticks).rstrip("0")
    node = tsql_literals.typed_literal("TIMESTAMP", text, "datetime")
    if kind == "datetime2":
        node.meta["tsql_moment"] = moment
    return node


def _exact_number(value, dtype, rc):
    """The value of a constant number for an integer, a decimal or a bit. A float constant has its binary value
    (2.675E0 is 2.67499.. and gives 2.67 as decimal(5,2); 2.9999999999999999E0 is 3.0 and gives 3 as int; measured
    on SQL Server 2022)."""
    if not re.search(r"[eE]", _literal_digits(value)):
        return _number(value)
    binary = _float_number(value)
    if binary is None:
        rc.refuse("R25", detail="the float constant %s is not translated (overflow, division by zero or a "
                                "decimal division); write the value" % value.sql(dialect="tsql")[:40])
    return Decimal(binary)


def _store_int(number, dtype, rc):
    whole = int(number)  # decimal and float truncate toward zero
    low, high = INT_RANGES[dtype.this]
    if not low <= whole <= high:
        rc.refuse("R25", detail="SQL Server raises an error here (arithmetic overflow for data type %s, "
                                "value = %s)" % (_v01_shown(dtype), whole))
    node = exp.Literal.number(abs(whole))
    return exp.Neg(this=node) if whole < 0 else node


def _fold_binary_int(value, dtype, rc):
    return tsql_literals.hex_integer(tsql_literals.hex_text(value), dtype)


def _store_rounded_int(number, dtype, rc):
    return _store_int(_round_half_away(number, 0), dtype, rc)  # money rounds half away from zero


def _store_decimal(number, dtype, rc):
    precision, scale = precision_scale(dtype) or (18, 0)
    rounded = _round_half_away(number, scale)
    limit = MONEY_LIMITS.get(dtype.this)
    if (limit is not None and not -(limit + Decimal("0.0001")) <= rounded <= limit) or (
            limit is None and abs(rounded) >= Decimal(10) ** (precision - scale)):
        rc.refuse("R25", detail="SQL Server raises an error here (Msg 8115: arithmetic overflow "
                                "converting %s to data type %s)" % (format(number, "f")[:40], _v01_shown(dtype)))
    node = exp.Literal.number(format(abs(rounded), "f"))
    if limit is not None:
        node.meta["tsql_v01_money"] = True
    return exp.Neg(this=node) if rounded < 0 else node


def _store_bit(number, dtype, rc):
    return exp.Literal.number(1 if number != 0 else 0)


def _fold_float(value, dtype, rc):
    #, (measured on SQL Server
    # 2022): the value is the binary64 of the constant as SQL Server computes it (0.1 + 0.2E0 is
    # 0.30000000000000004, also when 0.1 is the value of a float variable), written with an exponent so that
    # the next fold reads it as a float; float(24) keeps 24 bits (16777217 is 16777216) and raises Msg 232
    # past its range; an overflow is Msg 8115 (R25)
    binary = _float_number(value) if re.search(r"[eE]", _literal_digits(value)) else float(_number(value))
    if binary is None or abs(binary) == float("inf"):
        rc.refuse("R25", detail="SQL Server raises an error here (Msg 8115: arithmetic overflow of the float "
                                "constant %s)" % value.sql(dialect="tsql")[:40])
    return _store_float(binary, dtype, rc)


def _store_float(number, dtype, rc):
    binary, real = float(number), is_real(dtype)
    if real:
        try:
            binary = struct.unpack("<f", struct.pack("<f", binary))[0]
        except OverflowError:
            rc.refuse("R25", detail="SQL Server raises an error here (Msg 232: arithmetic overflow error for "
                                    "type real, value %s)" % repr(binary)[:40])
    text = repr(abs(binary))
    node = exp.Literal.number(text if re.search(r"[eE]", text) else text + "E0")
    node = exp.Neg(this=node) if binary < 0 or (binary == 0 and number < 0) else node
    if real:
        for part in node.walk():
            part.meta["tsql_v01_real"] = True
    if rc.postgres:
        # float is double precision: an integer literal would divide as an integer on PostgreSQL
        node = exp.Cast(this=node, to=exp.DataType.build("float(24)" if real else "DOUBLE",
                                                         dialect="tsql" if real else None))
        if real:
            node.meta["tsql_v01_real"] = True
    return node


def _fold_date(value, dtype, rc):
    text, name = _text(value), _v01_shown(dtype)
    parsed = parse_literal(text, name, rc)
    if parsed is None:
        rc.refuse("R25", detail="internal: the text '%s' has no %s literal" % (text[:40], name))
    return parsed


def _variable_length(dtype):
    length = text_length(dtype)
    return 1 if length is None else length  # DECLARE @v varchar = 'abc' keeps one character in SQL Server


def _fold_text(value, dtype, rc):
    text = tsql_literals.fit_text(_text(value), dtype, _variable_length(dtype))
    if text is None:
        tsql_literals.refuse_half_pair(_text(value), dtype, value, rc)
    if dtype.this in UNICODE_TYPES and value.find(exp.National) is not None:
        # an nvarchar or nchar value of an N'..' text stays N'..': L04 decides it as it decides the literal
        # (nchar_keep, W28 for a character that the character set cannot store, the link rule, the NCHAR
        # partner rule); a varchar variable holds varchar text (the N goes, as on SQL Server)
        return exp.National(this=text)
    return exp.Literal.string(text)


def _fold_binary_text(value, dtype, rc):
    text = tsql_literals.hex_as_text(value, dtype, 1, rc, value)
    return exp.National(this=text) if dtype.this in UNICODE_TYPES else exp.Literal.string(text)


def _fold_text_of_number(value, dtype, rc):
    length, text = _variable_length(dtype), format(_number(value), "f")
    if isinstance(length, int) and len(text) > length:
        rc.refuse("R25", detail="SQL Server gives '*' or raises Msg 8115 for the number %s in a "
                                "variable of type %s; declare a longer variable" % (text[:40], _v01_shown(dtype)))
    return exp.Literal.string(tsql_literals.fit_text(text, dtype, length))


def _then(read, store):
    return lambda value, dtype, rc: store(read(value, dtype, rc), dtype, rc)


V01_FOLDS = {
    "fold_int": _then(_exact_number, _store_int), "fold_int_round": _then(_exact_number, _store_rounded_int),
    "fold_int_text": _then(_text_number, _store_int), "fold_int_binary": _fold_binary_int,
    "fold_decimal": _then(_exact_number, _store_decimal), "fold_decimal_text": _then(_text_number, _store_decimal),
    "fold_bit": _then(_exact_number, _store_bit), "fold_bit_text": _then(_text_number, _store_bit),
    "fold_float": _fold_float, "fold_float_text": _then(_text_number, _store_float),
    "fold_date": _fold_date, "fold_time": _fold_date, "fold_date_value": _copied_date,
    "fold_text": _fold_text, "fold_number_text": _fold_text_of_number,
    "fold_binary_text": _fold_binary_text}


def _v01_fold(action, value, dtype, rc):
    """The target literal of a "literal" cell of the V01 table, computed with the SQL Server conversion rules
    (measured on SQL Server 2022; tools/tsql_matrix_cases.py)."""
    return V01_FOLDS[action](value, dtype, rc)
