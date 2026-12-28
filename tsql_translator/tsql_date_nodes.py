from sqlglot import exp

from . import tsql_owner
from ._contract import MAX_BYTES
from .tsql_base import refuse_long, set_type, written_size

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
    evaluates a child as often as its multiplicity (the volatile counts of ``tsql_volatile.volatile_counts`` multiply by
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

    def holes(self):
        uses = self.hole_uses()
        marks = sum(times * len("%s%d%s" % (HOLE, index, HOLE)) for index, times in enumerate(uses))
        return len(self.args.get("this") or "") - marks, zip(self.args.get("expressions") or (), uses)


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
    refuse_long(written_size(node))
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
    """The SQL text of a DateSql. R51 as soon as it is longer than a translation may be: the text of a node is in the
    text of its parent, and a nested date function that reads its value six times multiplies it at each level."""
    children = node.expressions
    done = {}
    out = []
    size = 0
    for i, part in enumerate((node.this or "").split(HOLE)):
        if i % 2:
            index = int(part)
            if index not in done:
                child = children[index]
                sql = gen.sql(child)
                done[index] = sql if _atomic(child) else "(%s)" % sql
            part = done[index]
        size += len(part)
        refuse_long(size, MAX_BYTES)
        out.append(part)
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
        return FRACTION_WIDTH[part] > digits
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
FRACTION_WIDTH = {part: len(str(scale)) - 1 for part, scale in FRACTION_PARTS.items()}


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


# PostgreSQL: the bound of the exact datetime value e in ``v <op> e`` (v a microsecond value, ``p_dt_exact``)
P_BOUND = {exp.GT: "floor", exp.GTE: "ceil", exp.LT: "ceil", exp.LTE: "floor"}


# -- D17: SQL Server text -> date/time on a column (o_strdt / p_strdt) ---------------------------------------------------

T0 = "TIMESTAMP '1900-01-01 00:00:00'"
RAISE_TEXT = "'Conversion failed when converting date and/or time from character string: '"


def o_raise(text, date=False):
    """Oracle: an error of the conversion class (ORA-01722, as SQL Server Msg 241) where SQL Server raises, typed
    TIMESTAMP (``date``: DATE) for a CASE branch; ``text`` holds a column value, so the branch is never folded."""
    return ["TO_DATE(" if date else "TO_TIMESTAMP(", "TO_CHAR(TO_NUMBER(", text, ")), 'YYYY')"]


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
