from sqlglot import exp

from .tsql_base import (INT_RANGES, NUMBER_KINDS, T, UNICODE_TYPES, fraction_digits, literal_text, str_literal,
                        text_length, text_units)
from .tsql_nodes import INT_RANK, MONEY_TRY_RANGE, null_constant, number_value
from .tsql_types import _same_type, kind, ps_of

DATE_KINDS = ("date", "time")
LIKE_LENGTH = 60
GRID_TYPES = (T.DATETIME, T.SMALLDATETIME)
FINE_DATE_TYPES = (T.DATETIME2, T.TIMESTAMPTZ)


def _is_null(node):
    return node is None or isinstance(node, exp.Null) or null_constant(node)


def _int_fits(value, dtype):
    if value != value.to_integral_value():
        return False
    low, high = INT_RANGES.get(dtype.this, INT_RANGES[T.INT])
    return low <= value <= high


def _decimal_fits(value, dtype):
    """True when the number literal ``value`` keeps its value in the decimal or money type ``dtype``."""
    ps = ps_of(dtype)
    if ps is None:
        return False
    p, s = ps
    if -value.as_tuple().exponent > s:
        return False
    if dtype.this in (T.MONEY, T.SMALLMONEY):
        low, high = MONEY_TRY_RANGE[dtype.this][1:]
        return low <= value <= high
    return value.copy_abs() < 10 ** (p - s)


def _fraction(dtype):
    return fraction_digits(dtype)


def _short_scale(value, vtype, union, rc):
    """True on PostgreSQL for an exact number ``value`` (a literal: its decimals; else its type ``vtype``) that has
    fewer decimals than the decimal or money type ``union`` of a result, set-operation or VALUES edge: PostgreSQL
    keeps the scale of each numeric value (``CASE .. THEN 1 ELSE 2.50 END`` shows 1 and 2.50, ``SELECT 1 UNION ALL
    SELECT 2.5`` shows 1), SQL Server converts every value to the union type (1.00; 1.0)."""
    if not rc.postgres or union is None or kind(union) not in ("decimal", "money"):
        return False
    target = ps_of(union)
    if target is None or target[1] == 0:
        return False
    number = number_value(value) if value is not None else None
    if number is not None:
        return max(-number.as_tuple().exponent, 0) < target[1]
    own = ps_of(vtype) if vtype is not None and kind(vtype) in ("int", "decimal", "money") else None
    return own is not None and own[1] < target[1]


def _text_changes(child, source, required, context):
    """A text value of ``source`` into the text type ``required``: only the first-type rule (ISNULL, the LAG
    default) changes it (a shorter length cuts it, a char type pads it, a Unicode value into a non-Unicode type is
    converted); a result of CASE, COALESCE, IIF has the longest length (X11 pads the char branches)."""
    if context != "first":
        return False
    if required.this in (T.CHAR, T.NCHAR) and not _same_type(source, required):
        return True
    if source.this in UNICODE_TYPES and required.this not in UNICODE_TYPES:
        return True
    length, size = text_length(required), text_length(source)
    if str_literal(child):
        size = text_units(literal_text(child))
    if not isinstance(length, int):
        return False
    return not isinstance(size, int) or size > length


def _date_changes(source, required):
    """A date value of ``source`` into the date type ``required`` changes: a range (date into datetime or
    smalldatetime; datetime2 into datetime), the 1/300 s grid (datetime into datetime2: .997 is .9966667), the
    minute (into smalldatetime), the day (into date) or the fraction digits."""
    s, r = source.this, required.this
    if s == r:
        return r in FINE_DATE_TYPES and _fraction(source) > _fraction(required)
    if r == T.DATE:
        return True
    if r == T.SMALLDATETIME:
        return True
    if r == T.DATETIME:
        return s != T.SMALLDATETIME
    if r in FINE_DATE_TYPES:
        return s in GRID_TYPES or r == T.TIMESTAMPTZ or (s in FINE_DATE_TYPES and _fraction(source) > _fraction(required))
    return True


def changes(child, source, required, context, rc):
    """True when SQL Server's conversion of ``child`` (a value of ``source``) to ``required`` in a result context
    ("result", "first", "edge", "values") changes the value or its form on the target: the rules of
    ``tsql_setops.union_lossy`` (a decimal scale or integral part that the union type lowers, a decimal or float into
    money, the datetime grid into datetime2, more fraction digits), a number of a narrower type (an int literal keeps
    its value when it fits), a decimal into an integer type (truncation), a number into bit, a bit on PostgreSQL (a
    boolean there), a date range (``_date_changes``), a text of the first-type rule (``_text_changes``) and every
    conversion between two families. On PostgreSQL also an exact number with fewer decimals than the decimal or money
    result (``_short_scale``: PostgreSQL shows each numeric value with its own scale, SQL Server converts it, so
    ``ISNULL(decimal(7,2), 0)`` shows 0.00 there). A decimal, money or float value into an integer type changes also
    when its value fits: its own type would set the type of the target node (COALESCE of a NUMBER(19) and the
    BINARY_DOUBLE 1E0D is a BINARY_DOUBLE on Oracle and loses the digits of a bigint)."""
    ks, kr = kind(source), kind(required)
    value = number_value(child)
    if ks == "bit" and kr in NUMBER_KINDS:
        return rc.postgres
    if kr == "bit":
        return ks != "bit"
    if kr == "int" and ks in NUMBER_KINDS:
        if ks != "int":
            return True
        if value is not None:
            return not _int_fits(value, required)
        return INT_RANK.get(source.this, 3) > INT_RANK.get(required.this, 3)
    if kr in ("decimal", "money") and ks in ("int", "decimal", "money"):
        if _short_scale(child, source, required, rc):
            return True
        if value is not None:
            return not _decimal_fits(value, required)
        sp, ss = ps_of(source)
        p, s = ps_of(required)
        return ss > s or sp - ss > p - s
    if kr in ("decimal", "money") and ks == "float":
        return True
    if kr == "float" and ks in NUMBER_KINDS:
        return False
    if ks == kr == "text":
        return _text_changes(child, source, required, context)
    if ks == kr == "date":
        return _date_changes(source, required)
    if ks == kr == "time":
        return _fraction(source) > _fraction(required)
    if ks == kr:
        return False
    return True


def union_lossy(vtype, union):
    """True when SQL Server's conversion of a value of the type ``vtype`` to the union type ``union`` of a set
    operation (or of several VALUES rows) can change the value inside one family (the edge selection of X29 and the
    union cast of the conversion point, ``tsql_setops.union_lossy``): a decimal with more scale or more integral digits
    than the union decimal (the 38-digit limit lowers the scale: 1.11 of decimal(38,2) is 1.1 in decimal(38,1); a
    money value is decimal(19,4) there), a decimal or float into money with more than 4 decimals, a datetime or
    smalldatetime into datetime2 or datetimeoffset (the 1/300 s tick), a datetime2, datetimeoffset or time with more
    fraction digits."""
    if vtype is None or union is None:
        return False
    vk, uk = kind(vtype), kind(union)
    if uk == "decimal" and vk in ("decimal", "money"):
        pv, pu = ps_of(vtype), ps_of(union)
        return pv is not None and pu is not None and (pv[1] > pu[1] or pv[0] - pv[1] > pu[0] - pu[1])
    if uk == "money" and vk in ("decimal", "float"):
        pv = ps_of(vtype) if vk == "decimal" else None
        return vk == "float" or pv is None or pv[1] > 4
    if uk in DATE_KINDS and vk == uk:
        fine = (T.DATETIME2, T.TIMESTAMPTZ, T.TIME)
        if union.this in fine and vtype.this in GRID_TYPES:
            return True
        return union.this in fine and vtype.this == union.this and _fraction(vtype) > _fraction(union)
    return False
