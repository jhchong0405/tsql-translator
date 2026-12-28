from sqlglot import exp

from . import tsql_edges
from .tsql_base import NUMBER_KINDS, is_assignment, literal_text
from .tsql_nodes import bit_literal, is_literal, made, number_value, own, wrap_in_place
from .tsql_numbers import bit_text_flag
from .tsql_types import bit_boolean, bit_value, kind_of, set_operation_types


def _bit_compare_literal(other, rc):
    """X15 in a comparison with a bit column: the literal as a bit constant, or None to leave it."""
    number = number_value(other)
    if number is not None:
        if rc.oracle or number not in (0, 1):
            return None
        return bit_literal(number == 1, rc)
    text = literal_text(other)
    if text is not None:
        flag = bit_text_flag(text)
        return bit_literal(flag, rc) if flag is not None else None
    return None


def _pg_int_bit(col):
    wrap_in_place(col, lambda c: own(exp.Cast(this=c, to=exp.DataType.build("INTEGER", dialect="postgres")), "X16",
                                     "int", strict=True))


def _bit_number(node):
    return not isinstance(node, exp.Null) and (number_value(node) is not None or kind_of(node) in NUMBER_KINDS)


def _bit_flag_literal(node):
    number = number_value(node)
    return number in (0, 1) if number is not None and is_literal(node) else False


def _pg_number(node, rc):
    """True for a number on PostgreSQL that is no boolean bit (a bit variable value is an integer there)."""
    return _bit_number(node) and not bit_boolean(node, rc)


def _pg_boolean_bit(node, rc):
    return bit_value(node) and bit_boolean(node, rc)


def _pg_compared_bits(values, rc):
    """The value of a bit variable is a number on PostgreSQL, a TRUE or FALSE that the edge pass wrote a boolean."""
    booleans = [v for v in values if isinstance(v, exp.Boolean) or _pg_boolean_bit(v, rc)]
    numbers = [v for v in values if not isinstance(v, exp.Boolean) and (
        _pg_number(v, rc) or bit_value(v) and not bit_boolean(v, rc))]
    return booleans, numbers


def _query_values(query):
    """The output values of the one column of the subquery ``query``: the item of a SELECT, the item of each branch
    of a set operation; None for another shape (a ``*``, more columns)."""
    while isinstance(query, (exp.Subquery, exp.Paren)):
        query = query.this
    if isinstance(query, exp.Select):
        item = tsql_edges.subquery_output(query)
        return [item] if item is not None else None
    if isinstance(query, exp.SetOperation):
        rows = set_operation_types(query, inner=False).rows
        if rows and all(len(row) == 1 for row in rows):
            return [row[0] for row in rows]
    return None


def _pg_bit_query_compare(subject, query, rc):
    """IN (subquery), ANY and ALL on PostgreSQL: a
    boolean bit subject compared with a subquery of numbers, or a number subject compared with a subquery of boolean
    bits, compares the boolean as an integer (SQL Server converts the bit to the number type)."""
    values = _query_values(query)
    if subject is None or not values:
        return False
    if _pg_boolean_bit(subject, rc) and any(_pg_number(v, rc) for v in values):
        _pg_int_bit(subject)
        rc.applied("X16")
        return True
    if _pg_number(subject, rc) and any(_pg_boolean_bit(v, rc) for v in values):
        for value in values:
            if _pg_boolean_bit(value, rc):
                _pg_int_bit(value)
        rc.applied("X16")
        return True
    return False


def _pg_bit_integer_compare(node, rc):
    """X15/X16 on PostgreSQL: a boolean bit compared
    with a number in a form that has no boolean literal of SQL Server's value: an order compare (> >= < <=), BETWEEN,
    IN with a number other than 0 and 1 or a number expression, NULLIF and a simple CASE with such a value. SQL Server
    converts the bit to the number type; the target compares CAST(bit AS INTEGER) (the boolean raised "operator does
    not exist: boolean > integer"). NULLIF and a simple CASE with only 0 and 1 get the boolean literals (the value
    keeps the bit type). True when the node is decided here.

    A comparison with ANY or ALL and IN (subquery) read the
    output values of the subquery (``_pg_bit_query_compare``); BETWEEN compares every boolean bit of its three values
    as an integer when one of them is a number (a bound that the edge pass made TRUE is one); NULLIF and a simple CASE
    whose number comes first compare the boolean bit of the second place as an integer; IN and a simple CASE compare
    every boolean bit of the subject and the values as an integer when one of them is another number than a literal 0
    or 1, or the subject is a number."""
    if isinstance(node, (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ, exp.NEQ)):
        for subject, side in ((node.this, node.expression), (node.expression, node.this)):
            query = tsql_edges._quantified(side)
            if query is not None:
                return _pg_bit_query_compare(subject, query, rc)
        if isinstance(node, (exp.EQ, exp.NEQ)):
            return False
        for col, other in ((node.this, node.expression), (node.expression, node.this)):
            if bit_boolean(col, rc) and not is_literal(col) and _bit_number(other) and not bit_boolean(other, rc):
                _pg_int_bit(col)
                rc.applied("X16")
                return True
        return False
    if isinstance(node, exp.Between):
        values = [v for v in (node.this, node.args.get("low"), node.args.get("high")) if v is not None]
        booleans = [v for v in values if _pg_boolean_bit(v, rc)]
        if not booleans or not any(_pg_number(v, rc) for v in values):
            return False
        for value in booleans:
            _pg_int_bit(value)
        rc.applied("X16")
        return True
    if isinstance(node, exp.In) and not isinstance(node.parent, exp.Pivot):
        query = node.args.get("query")
        if query is not None:
            return _pg_bit_query_compare(node.this, query, rc)
        booleans, numbers = _pg_compared_bits([node.this] + node.expressions, rc)
        if not booleans or not numbers or booleans[0] is node.this and all(_bit_flag_literal(n) for n in numbers):
            return False
        for value in booleans:
            _pg_int_bit(value)
        rc.applied("X16")
        return True
    if isinstance(node, exp.Nullif):
        other = node.expression
        if other is None:
            return False
        if not bit_boolean(node.this, rc):
            if not _pg_number(node.this, rc) or not _pg_boolean_bit(other, rc):
                return False
            _pg_int_bit(other)
            rc.applied("X16")
            return True
        if not _bit_number(other) or bit_boolean(other, rc):
            return False
        if _bit_flag_literal(other):
            other.replace(bit_literal(number_value(other) == 1, rc))
            rc.applied("X15")
        else:
            _pg_int_bit(node.this)
            rc.applied("X16")
        return True
    if isinstance(node, exp.Case) and node.this is not None:
        whens = [branch.this for branch in node.args.get("ifs") or ()]
        booleans, numbers = _pg_compared_bits([node.this] + whens, rc)
        if not booleans or not numbers:
            return False
        if booleans[0] is node.this and all(_bit_flag_literal(n) for n in numbers):
            for number in numbers:
                number.replace(bit_literal(number_value(number) == 1, rc))
            rc.applied("X15")
        else:
            for value in booleans:
                _pg_int_bit(value)
            rc.applied("X16")
        return True
    return False


def x15_compare_bit(node, rc):
    """X15: a bit / boolean column against a literal: ``= 1`` / ``= 0`` / ``<> 0`` / ``IN (0, 1)`` are TRUE / FALSE
    on PostgreSQL; ``'TRUE'`` / ``'false'`` are 1 / 0 on Oracle. A number other than 0 and 1, or a numeric expression,
    compares the PostgreSQL boolean as an integer (X16), as SQL Server converts bit to int. A bit variable is an
    integer on PostgreSQL (``bit_boolean``): its literals stay numbers there. The other compare forms of a PostgreSQL
    boolean bit against a number (``_pg_bit_integer_compare``) compare it as an integer. IS [NOT] DISTINCT FROM is an
    ``=`` here."""
    if made(node) or is_assignment(node):
        return None
    if rc.postgres and _pg_bit_integer_compare(node, rc):
        return None
    if not isinstance(node, (exp.EQ, exp.NEQ, exp.NullSafeEQ, exp.NullSafeNEQ, exp.In)):
        return None
    if isinstance(node, exp.In):
        if not bit_boolean(node.this, rc) or node.args.get("query") is not None:
            return None
        changed = False
        for item in list(node.expressions):
            new = _bit_compare_literal(item, rc)
            if new is not None:
                item.replace(new)
                changed = True
        if changed:
            rc.applied("X15")
        return None
    for col, other in ((node.this, node.expression), (node.expression, node.this)):
        if not bit_boolean(col, rc) or isinstance(other, exp.Null) or is_literal(col):
            continue
        if bit_value(other) and not is_literal(other):  # a bit variable (V01) is a typed literal 0 / 1
            continue
        new = _bit_compare_literal(other, rc)
        if new is not None:
            other.replace(new)
            rc.applied("X15")
            return None
        if rc.postgres and kind_of(other) in NUMBER_KINDS:
            _pg_int_bit(col)
            rc.applied("X16")
            return None
    return None
