import collections
import math
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Context, Decimal

from sqlglot import exp
from sqlglot.tokens import TokenType

from . import tsql_binding
from . import tsql_edges
from .tsql_base import (CASTS, FLOAT_TYPES, INT_RANGES, INT_TYPES, MONEY_RANGES, T, build_type, in_int_range,
                        is_assignment, is_real, keep_slot, literal_text, node_depth, text_units, tsql_name)
from .tsql_collation import _same_key
from .tsql_nodes import (INT_RANK, POSTGRES_INT, STDEV_NAMES, TSQL_INT, WRITTEN_AGGREGATES, _bare, _result_branches,
                         case, cast_parts, cast_to, compare, fn, is_aggregate, is_choose, is_null, lit, literal_int,
                         made, not_null, num, number_value, own, own_aggregates, own_parts, paren, unwrap_text_cast,
                         window_function, wrap_in_place)
from .tsql_numbers import (_domain_fault, _pg_late_zero, _smallmoney_guard, exact_float_column, float_literal,
                           int_text_value, overflow_case, raise_overflow)
from .tsql_setops import SEQUENCE_TYPES, _sequence_name
from .tsql_types import (OPS, _agg_arg, _arith_type, _kind_from, _pg_derived_items, _real_typed, avg_scale,
                         decimal_capped, decimal_result, function_name, kind, kind_of, num_ps, ps_of,
                         result_text_width, sequence_type, sql_type)
from .tsql_volatile import _copy_counts, volatile_counts


def zero_divide(rc):
    if rc.oracle:
        return exp.Div(this=num(1), expression=num(0))
    return exp.Cast(this=exp.Div(this=num(1), expression=exp.Paren(this=_pg_late_zero())),
                    to=exp.DataType.build("NUMERIC", dialect="postgres"))


def in_window(aggregate, window):
    if window is None:
        return aggregate
    copy = window.copy()
    copy.set("this", aggregate)
    return copy


def as_operand(new, node):
    """``new``, a product or a quotient that a rule writes for the function call ``node``, in parentheses where
    ``node`` is the right operand of a * / or % (360 / DEGREES(x) is 360 / (x * f))."""
    if isinstance(node.parent, (exp.Mul, exp.Div, exp.Mod)) and node.arg_key == "expression":
        return exp.Paren(this=new)
    return new


# -- X01, X02: division -------------------------------------------------------------------------------------------

def x01_int_division(node, rc):
    """X01 (Oracle): int / int truncates toward zero in T-SQL (7 / 2 = 3, -7 / 2 = -3): ``TRUNC(a / b)``, also with a
    bit operand. PostgreSQL integer division already truncates. A division whose operand kinds are known and not int
    loses the ``typed`` mark: with it SQLGlot truncates by its own types (VALUES (1), (2.5E0) is an INT column for
    it)."""
    kinds = kind_of(node.this), kind_of(node.expression)
    if made(node):
        return None
    if not set(kinds) <= {"int", "bit"}:
        if None not in kinds:
            node.set("typed", False)
        return None
    tsql = _arith_type(node).sql(dialect="tsql")
    inner = exp.Div(this=node.this, expression=node.expression)  # untyped: TRUNC does the truncation
    return own(fn("TRUNC", inner), "X01", tsql, strict=True)


SEQUENCE_ARITH_DETAIL = ("the %s of NEXT VALUE FOR %s: SQL Server types it from the declared type of the sequence "
                         "(an integer or a decimal division, the scale of the result), which the catalogue does not "
                         "hold (write CAST(NEXT VALUE FOR %s AS <its type>))")


def _sequence_operand(operand, rc):
    """(NEXT VALUE FOR, bare) in the arithmetic operand ``operand`` (not under a CAST or CONVERT) whose sequence has
    no declared type in the catalogue (``sequence_type``; a write types it bigint for its range guard only,
    ``tsql_seq_assumed``): bare when the operand is that NEXT VALUE FOR itself; None otherwise."""
    stack = [operand]
    while stack:
        node = stack.pop()
        if isinstance(node, CASTS):
            continue
        if isinstance(node, exp.NextValueFor):
            if sequence_type(node, rc) is None:
                return node, _bare(operand) is node
            continue
        stack.extend(node.iter_expressions())
    return None


SEQUENCE_FLAG = "x02_sequence_values"


def _statement_has_sequence(rc):
    if SEQUENCE_FLAG not in rc.data:
        rc.data[SEQUENCE_FLAG] = rc.root is None or rc.root.find(exp.NextValueFor) is not None
    return rc.data[SEQUENCE_FLAG]


def x02_sequence_scale(node, rc):
    """The arithmetic form of NEXT VALUE FOR of a sequence whose declared type the catalogue does not hold, as an operand of / or of * + - next to a
    decimal or money value. SQL Server types the sequence value with its declared type (tinyint .. bigint,
    decimal(p,0)): ``1.0 / NEXT VALUE FOR s`` has the scale of its precision (a write typed it bigint: 21 decimals
    where an int sequence gives 12), ``NEXT VALUE FOR s / 2`` is an integer division for an integer type (a read left
    both to the target, which has no type for it), and the 38-digit reduction of * + - depends on the precision.
    R25 for a division, and for * + - when the result scale differs over the candidate types of ``SEQUENCE_TYPES``
    ; None
    otherwise (the X01 and X02 rules then decide)."""
    if made(node) or isinstance(node, exp.Mod) or not _statement_has_sequence(rc):
        return None
    operands = (node.this, node.expression)
    for index, operand in enumerate(operands):
        found = _sequence_operand(operand, rc)
        if found is None:
            continue
        sequence, bare = found
        if not isinstance(node, exp.Div):
            other = operands[1 - index]
            other_type = sql_type(other)
            if _kind_from(other, other_type) not in ("decimal", "money"):
                continue
            other_ps = num_ps(other, other_type)
            if bare and other_ps is not None:
                op = OPS[type(node)]
                scales = {decimal_result(op, *((ps_of(build_type(c)), other_ps) if index == 0 else
                                               (other_ps, ps_of(build_type(c)))))[1] for c in SEQUENCE_TYPES}
                if len(scales) == 1:
                    continue
        name = _sequence_name(sequence)
        rc.refuse("R25", node=sequence, detail=SEQUENCE_ARITH_DETAIL % (
            {exp.Add: "sum", exp.Sub: "difference", exp.Mul: "product", exp.Div: "quotient"}[type(node)], name, name))
    return None


EXACT_KINDS = ("int", "decimal", "money", "bit")
def _edge_source(node, slot, rc, index=0):
    ledger = tsql_edges.ledger_of(rc)
    edge = ledger.get(node, slot, index) if ledger is not None else None
    return edge.source if edge is not None else None


def _exact_operand(node, slot, rc):
    operand = node.args[slot]
    dtype = sql_type(operand)
    k = _kind_from(operand, dtype)
    if k in EXACT_KINDS and rc.postgres and kind(_edge_source(node, slot, rc)) == "bit":
        k = "bit"
    if k not in EXACT_KINDS:
        return None
    return k, None if k == "bit" else num_ps(operand, dtype)


def _exact_operands(node, rc):
    """((kind, (p, s)), (kind, (p, s))) of the operands of + - * / with exact numbers of which one is a decimal or
    money, else None. A bit has the type of the other operand (``operand_ps``)."""
    b = _exact_operand(node, "expression", rc)
    a = _exact_operand(node, "this", rc) if b is not None else None
    if a is None or {a[0], b[0]} <= {"int", "bit"}:
        return None
    return (a[0], a[1] or b[1]), (b[0], b[1] or a[1])


def _pg_trunc_div(a, b, scale):
    if scale == 0:
        return fn("DIV", a, b)
    scaled = exp.Mul(this=paren(a), expression=exp.Literal.number("1" + "0" * scale))
    unit = exp.Literal.number("0." + "0" * (scale - 1) + "1")
    return exp.Mul(this=fn("DIV", scaled, b), expression=unit)


def x02_decimal_division(node, rc):
    """X02: decimal division truncates the quotient at the SQL Server result scale s: Oracle
    ``TRUNC(a / b, s)``, PostgreSQL ``DIV(a * 10^s, b) * 10^-s`` (exact). money / int and money / money keep 4
    decimals."""
    if made(node):
        return None
    operands = _exact_operands(node, rc)
    if operands is None:
        return None
    (ka, pa), (kb, pb) = operands
    if "decimal" in (ka, kb):
        p, scale = decimal_result("div", pa, pb)
        tsql = "decimal(%d,%d)" % (p, scale)
    else:
        scale, tsql = 4, _arith_type(node).sql(dialect="tsql")
    a, b = node.this, node.expression
    if rc.oracle:
        quotient = fn("TRUNC", exp.Div(this=a, expression=b), num(scale))
    else:
        if ka == "int":  # also a literal: 3600 * 1000000 overflows int4
            a = exp.Cast(this=a, to=exp.DataType.build("NUMERIC", dialect="postgres"))
        quotient = _pg_trunc_div(a, b, scale)
    return _decimal_cap(node, own(quotient, "X02", tsql, strict=True), rc)


def x02_decimal_scale(node, rc):
    """X02: past 38 digits SQL Server reduces the result scale of decimal * + - (``decimal_result``: 6 decimals when
    the integral part needs 32 digits or more) and rounds the value there; the targets keep every digit (12.3456 *
    12.3456 as numeric(28,10) * numeric(28,10) is 152.413839 on SQL Server): ``ROUND(a op b, s)`` (half away from
    zero on both targets, as SQL Server rounds)."""
    if made(node):
        return None
    types = _decimal_step_types(node, rc)
    if types is None:
        return None
    pa, pb = types
    op = OPS[type(node)]
    p, s = decimal_result(op, pa, pb)
    if s >= (pa[1] + pb[1] if op == "mul" else max(pa[1], pb[1])):
        return None
    value = type(node)(this=node.this, expression=node.expression)
    return _decimal_cap(node, own(fn("ROUND", value, num(s)), "X02", "decimal(%d,%d)" % (p, s), strict=True), rc)


DECIMAL_CAP_STEPS = (exp.Add, exp.Sub, exp.Mul, exp.Div)


def _decimal_step_types(node, rc):
    """((p1, s1), (p2, s2)) of the operands of the decimal step ``node`` (+ - * / with a decimal operand and int, bit,
    decimal or money operands), else None."""
    operands = _exact_operands(node, rc)
    if operands is None or "decimal" not in (operands[0][0], operands[1][0]):
        return None
    types = operands[0][1], operands[1][1]
    return None if None in types else types


def _capped_top(node, rc):
    """(p, s) of the decimal step ``node`` when it is the top of a maximal chain of decimal steps (its parent,
    through parentheses, is no decimal step) and SQL Server caps its result type (``decimal_capped``), else None."""
    parent = node.parent
    while isinstance(parent, exp.Paren):
        parent = parent.parent
    if isinstance(parent, DECIMAL_CAP_STEPS) and _decimal_step_types(parent, rc) is not None:
        return None
    types = _decimal_step_types(node, rc)
    if types is None or not decimal_capped(OPS[type(node)], *types):
        return None
    return decimal_result(OPS[type(node)], *types)


def _decimal_cap(node, out, rc):
    """``out`` (the translation of the decimal step ``node``) in one CAST to the SQL Server result type when
    ``_capped_top`` gives one (``x02_decimal_cap``), else ``out``."""
    capped = _capped_top(node, rc)
    if capped is None:
        return out
    tsql = "decimal(%d,%d)" % capped
    return own(cast_to(out, tsql, rc), "X02", tsql, strict=True)


def x02_decimal_cap(node, rc):
    """X02: SQL Server computes each decimal + - * / step in its result type and
    raises Msg 8115 where the value passes it; past 38 digits that type is capped (``decimal_capped``: decimal(38,37)
    + decimal(38,37) is decimal(38,37), so 9.5 + 0.5 raises, and 9.5 + 1 too, the literal 1 being decimal(1,0);
    99999999999999999999 * 99999999999999999999 of decimal(20,0) and 1E32 / 1 of decimal(38,0) raise too), and the
    targets kept the exact value. One CAST to the SQL Server result type decimal(38, s) at the top of each maximal
    chain of such steps (``_capped_top``): the chain is evaluated once, and the target raises its overflow error
    (numeric field overflow, ORA-01438) where SQL Server raises. ``x02_decimal_division`` and ``x02_decimal_scale``
    put their TRUNC, DIV or ROUND inside that CAST (``_decimal_cap``); this rule wraps a step that they leave as it
    is. A step inside the chain that passes its type while a later step brings the value back is not seen (a known
    difference)."""
    if made(node) or _capped_top(node, rc) is None:
        return None
    return _decimal_cap(node, type(node)(this=node.this, expression=node.expression), rc)


def _money_operand(node):
    """True for a money value: its T-SQL type, or a money literal of the text ($2.5: B08 marks it tsql_money)."""
    bare = node
    while isinstance(bare, (exp.Paren, exp.Neg)):
        bare = bare.this
    return kind_of(node) == "money" or (isinstance(bare, exp.Literal) and bool(bare.meta_get("tsql_money")))


def x02_money_product(node, rc):
    """X02: money * money is money in T-SQL, rounded half away from zero to 4 decimals ($1.0001 * $1.5555 is 1.5557,
    measured on SQL Server 2022; each * of a chain rounds); the targets keep every digit (1.55565555): ``ROUND(a * b,
    4)``. money * int needs no rounding; money * decimal is decimal (X02 scale) and money * float is float."""
    if made(node) or not (_money_operand(node.this) and _money_operand(node.expression)):
        return None
    small = all(sql_type(n) is not None and sql_type(n).this == T.SMALLMONEY for n in (node.this, node.expression))
    tsql = "smallmoney" if small else "money"
    return own(fn("ROUND", exp.Mul(this=node.this, expression=node.expression), num(4)), "X02", tsql, strict=True)


# -- X30: GREATEST, LEAST -----------------------------------------------------------------------------------------

def x30_greatest_least(node, rc):
    """X30:
    SQL Server 2022 ignores a NULL argument (the result is NULL only when every argument is NULL), compares text
    arguments by their collation (case-insensitive, trailing blanks ignored) and converts every argument to the type
    of highest precedence. Oracle gives NULL when one argument is NULL and converts a date or time argument to the
    type of the first one; neither target compares text as SQL Server does. A text argument is refused on both
    targets (R25), and so are date or time arguments of different types on Oracle. On Oracle each argument then
    becomes ``COALESCE(it, the other arguments)``, so a NULL takes the value of another argument and the result is
    NULL only when all are NULL."""
    if made(node):
        return None
    args = [node.this] + list(node.expressions or ())
    types = [sql_type(a) for a in args]
    kinds = [_kind_from(a, t) for a, t in zip(args, types)]
    name = "GREATEST" if isinstance(node, exp.Greatest) else "LEAST"
    if "text" in kinds:
        rc.refuse("R25", node=node, detail="%s of a text value: SQL Server compares text by its collation "
                  "(case-insensitive, trailing blanks ignored), the targets compare it as stored (CAST the "
                  "arguments to a number or a date type, or use CASE)" % name)
    if not rc.oracle or len(args) < 2:
        return None
    dated = {t.sql(dialect="tsql") for t, k in zip(types, kinds) if k in ("date", "time") and t is not None}
    if len(dated) > 1:
        rc.refuse("R25", node=node, detail="%s of date or time values of the types %s: Oracle converts every "
                  "argument to the type of the first one, SQL Server to the type of highest precedence (CAST the "
                  "arguments to one type)" % (name, ", ".join(sorted(dated))))
    parts = [exp.Coalesce(this=arg.copy(), expressions=[o.copy() for j, o in enumerate(args) if j != i])
             for i, arg in enumerate(args)]
    new = type(node)(this=parts[0], expressions=parts[1:])
    return own(new, "X30", sql_type(node), strict=False)


# -- X03, X04: AVG ------------------------------------------------------------------------------------------------

def under_trunc(node):
    """True when ``node`` is the argument of a TRUNC that another rule wrote around it (the core's V01 truncates AVG
    and POWER of an integer in a variable value): no CAST AS INT on PostgreSQL there, because TRUNC of an integer is
    double precision on PostgreSQL (ROUND(double precision, n) does not exist)."""
    parent = node.parent
    return isinstance(parent, exp.Anonymous) and (parent.name or "").upper() == "TRUNC"


def _avg_target(node):
    """The AVG node that ``node`` stands for (an AVG, or a window over AVG), or None."""
    if isinstance(node, exp.Window):
        avg = node.this
        return avg if isinstance(avg, exp.Avg) and not made(avg) else None
    if isinstance(node.parent, exp.Window) and node.arg_key == "this":
        return None  # the window is rewritten as a whole: TRUNC(AVG(x) OVER (..))
    return node


def _avg_rule(rule_id, kinds):
    def avg_truncates(node, rc):
        """X03 AVG(int) returns int truncated (TRUNC(AVG(x)), also DISTINCT and OVER); X04 AVG(decimal(p,s)) is
        decimal(38, max(s,6)) truncated, AVG(money) 4 decimals truncated; PostgreSQL: ``_pg_average``. An AVG inside
        PIVOT is left to Q18."""
        if made(node):
            return None
        avg = _avg_target(node)
        if avg is None or avg.find_ancestor(exp.Pivot) is not None:
            return None
        arg_type = sql_type(_agg_arg(avg))
        if kind(arg_type) not in kinds:
            return None
        scale = avg_scale(arg_type)
        tsql = sql_type(avg).sql(dialect="tsql")
        if rc.oracle or under_trunc(node) or any(_copy_counts(volatile_counts(node, rc), rc)):
            trunc = fn("TRUNC", node.copy(), num(scale) if scale else None)
        else:
            trunc = _pg_average(node, avg, scale)
        if rc.postgres and kind(arg_type) == "int" and not under_trunc(node):
            trunc = cast_to(trunc, tsql, rc)  # the quotient is numeric there: an int / 2 divides as int
        trunc = own(trunc, rule_id, tsql, strict=True)
        return as_operand(trunc, node) if isinstance(trunc, exp.Mul) else trunc
    return avg_truncates


def _pg_average(node, avg, scale):
    """PostgreSQL: the average as the exact truncated quotient of SUM and COUNT (each with the DISTINCT and the OVER of
    ``node``): its AVG rounds to about 16 significant digits (4000000000000.01 / 3 is 1333333333333.3367), so TRUNC of
    it is too high."""
    window = node if isinstance(node, exp.Window) else None
    return _pg_trunc_div(in_window(exp.Sum(this=avg.this.copy()), window),
                         in_window(exp.Count(this=avg.this.copy()), window), scale)


x03_avg_int_base = _avg_rule("X03", ("int",))
# SUM and AVG of these add in int (8115 over 2^31), of bigint in bigint (8115 over 2^63)


def _int_sum_guard(value, total, rc, arg_type=None):
    """``CASE WHEN SUM(x) BETWEEN -2^31 AND 2^31 - 1 THEN value WHEN SUM(x) IS NOT NULL THEN <error> END``: SQL Server
    adds an int, smallint or tinyint SUM and AVG in int and raises 8115 over its range (the targets add in NUMBER /
    bigint); a bigint SUM and AVG (``arg_type`` BIGINT) in bigint, with its range (the targets add in NUMBER /
    numeric)."""
    big = arg_type == T.BIGINT
    low, high = INT_RANGES[T.BIGINT if big else T.INT]
    return overflow_case(total, low, high, rc, value, "BIGINT" if big else "INTEGER")


def _int_sum_of(avg_or_sum):
    """The SUM node (a copy, also with DISTINCT and OVER) that SQL Server adds for SUM / AVG(x)."""
    node = avg_or_sum
    agg = node.this if isinstance(node, exp.Window) else node
    return in_window(exp.Sum(this=agg.this.copy()), node if isinstance(node, exp.Window) else None)


def x03_sum_int(node, rc):
    """X03 (overflow): SUM(int | smallint | tinyint) [OVER (..)] raises 8115 over the int range, SUM(bigint) over the
    bigint range (_int_sum_guard). PostgreSQL adds an int in bigint and a bigint in numeric, so the value is CAST to
    its SQL Server type there (SUM(big) / 2 kept its fraction). A SUM inside PIVOT is left to Q18."""
    if made(node):
        return None
    agg = node.this if isinstance(node, exp.Window) else node
    if not isinstance(agg, exp.Sum) or made(agg) or (isinstance(node.parent, exp.Window) and node.arg_key == "this"):
        return None
    if agg.find_ancestor(exp.Pivot) is not None:
        return None  # PIVOT needs a bare aggregate (Oracle ORA-56902): Q18 owns the cells (as for AVG)
    arg_type = sql_type(_agg_arg(agg))
    if kind(arg_type) in ("money", "decimal"):
        return _exact_sum(node, arg_type, rc)
    if kind(arg_type) != "int" or arg_type.this not in INT_TYPES:
        return None
    tsql = "bigint" if arg_type.this == T.BIGINT else "int"
    value = cast_to(node.copy(), tsql, rc) if rc.postgres else node.copy()
    return own(_int_sum_guard(value, _int_sum_of(node), rc, arg_type.this), "X03", tsql, strict=True)


PG_NTILE_MAX = INT_RANGES[T.INT][1]


def x05_ntile(node, rc):
    """X05 (PostgreSQL): NTILE(n) is a bigint on SQL Server and takes an int or a bigint n; PostgreSQL has only
    ntile(integer), whose result is an integer: ``CAST(NTILE(n) OVER (..) AS BIGINT)``, and a bigint n is held at
    2147483647 (a count of buckets past the rows gives each row its own bucket)."""
    if made(node) or not isinstance(node.this, exp.Ntile):
        return None
    count = node.this.this
    if count is not None and _pg_int_width(count, PgWidths(), rc) == T.BIGINT:
        constant = literal_int(count.this if isinstance(count, exp.Cast) else count)
        if constant is None:
            held = case([(compare(exp.GT, count.copy(), num(PG_NTILE_MAX)), num(PG_NTILE_MAX))], count.copy())
            held = own(exp.Cast(this=held, to=exp.DataType.build("INT", dialect="postgres")), "X05", "int", strict=True)
        else:
            held = num(min(constant, PG_NTILE_MAX))
        count.replace(held)
    return own(exp.Cast(this=node.copy(), to=exp.DataType.build("BIGINT", dialect="postgres")), "X05", "bigint",
               strict=True)


ONE_GROUP = "tsql_one_group"


def _outputs_aggregate(select):
    order = select.args.get("order")
    return any(own_aggregates(item) or any((part.name or "").upper() in WRITTEN_AGGREGATES
                                           for part in own_parts(item, exp.Anonymous))
               for item in [*select.expressions, *(order.expressions if order is not None else ())])


def x03_mark_one_group(root, rc):
    """X03 (P8, whole statement): the mark of each SELECT without GROUP BY that has an aggregate in
    its select list or ORDER BY: SQL Server returns one row for it (``x03_keep_one_group``)."""
    for select in root.find_all(exp.Select):
        if select.args.get("group") is None and _outputs_aggregate(select):
            select.meta[ONE_GROUP] = True
    return None


def x03_keep_one_group(node, rc):
    """X03: a SELECT with one group (``x03_mark_one_group``) whose last aggregate a rule replaced by its value (a NULL
    operand of string ``+``, a NULL argument or style) reads the rows and returns one row for each of them on both
    targets: ``HAVING COUNT(*) >= 0`` keeps the one row, also over no rows."""
    if not node.meta_get(ONE_GROUP) or node.args.get("group") is not None or node.args.get("having") is not None \
            or _outputs_aggregate(node):
        return None
    count = own(exp.Count(this=exp.Star()), "X03", "int")
    node.set("having", exp.Having(this=compare(exp.GTE, count, num(0))))
    rc.applied("X03")
    return None


SUM_DECIMAL_DIGITS = 29


def _exact_sum(node, arg_type, rc):
    """SUM of a money or smallmoney is money and SUM of a decimal(p,s) decimal(38,s): Msg 8115 past that type, where the
    targets add on. The money range guard, or a CAST to decimal(38,s) from p = ``SUM_DECIMAL_DIGITS`` (a shorter decimal
    needs more than 10^9 rows)."""
    if kind(arg_type) == "money":
        if any(_copy_counts(volatile_counts(node, rc), rc)):
            return None
        return own(_smallmoney_guard(node, rc, T.MONEY), "X03", "money", strict=True)
    p, scale = ps_of(arg_type)
    if p < SUM_DECIMAL_DIGITS:
        return None
    tsql = "decimal(38,%d)" % scale
    return own(cast_to(node.copy(), tsql, rc), "X03", tsql, strict=True)


def x03_avg_int(node, rc):
    """X03: AVG(int) truncates (x03_avg_int_base) and raises 8115 when its int SUM overflows."""
    new = x03_avg_int_base(node, rc)
    if new is None:
        return None
    avg = _avg_target(node)
    arg_type = sql_type(_agg_arg(avg))
    if arg_type is None or arg_type.this not in INT_TYPES:
        return new
    return own(_int_sum_guard(new, _int_sum_of(node), rc, arg_type.this), "X03", sql_type(avg).sql(dialect="tsql"),
               strict=True)


x04_avg_decimal_base = _avg_rule("X04", ("decimal", "money"))


def x04_avg_decimal(node, rc):
    """X04: AVG of a decimal or money (x04_avg_decimal_base) raises 8115 when its SUM passes money or decimal(38,s), as
    AVG(int) does past int (``_exact_sum``)."""
    new = x04_avg_decimal_base(node, rc)
    if new is None or any(_copy_counts(volatile_counts(node, rc), rc)):
        return new
    avg = _avg_target(node)
    arg_type, tsql = sql_type(_agg_arg(avg)), sql_type(avg).sql(dialect="tsql")
    if kind(arg_type) == "money":
        guard = overflow_case(_int_sum_of(node), *MONEY_RANGES[T.MONEY], rc, new, "NUMERIC")
        return own(guard, "X04", tsql, strict=True)
    p, scale = ps_of(arg_type)
    if p < SUM_DECIMAL_DIGITS:
        return new
    total = cast_to(_int_sum_of(node), "decimal(38,%d)" % scale, rc)
    return own(case([(not_null(total), new)]), "X04", tsql, strict=True)


def x05_smallmoney_arith(node, rc):
    """X05 (an implicit conversion): +, -, * and / of a smallmoney value and an int or bit value give smallmoney
    (data type precedence), so SQL Server converts the other value to smallmoney and raises Msg 220 / 8115 outside
    -214748.3648 .. 214748.3647 (the targets compute in NUMBER and give a value). The int operand (not a literal in
    the range) gets the range guard. A decimal, money or float operand wins the precedence: no smallmoney range then.
    The range of the result: ``x05_money_arith``."""
    if made(node):
        return None
    operands = [node.this, node.expression]
    small = [False, False]
    for index in (1, 0):
        dtype = sql_type(operands[index])
        small[index] = dtype is not None and dtype.this == T.SMALLMONEY
        if not small[index] and _kind_from(operands[index], dtype) not in ("int", "bit", "null"):
            return None
    if not any(small):
        return None
    low, high = MONEY_RANGES[T.SMALLMONEY]
    changed = False
    for operand, is_small in zip(operands, small):
        value = number_value(operand)
        if is_small or isinstance(operand, exp.Null) or (value is not None and low <= value <= high):
            continue
        wrap_in_place(operand, lambda v: own(_smallmoney_guard(v, rc), "X05", "smallmoney", strict=True))
        changed = True
    if changed:
        rc.applied("X05")
    return None


INT_ARITH_CLASSES = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Neg, exp.Abs)


def _user_step(node, classes):
    return isinstance(node, classes) and node.meta_get("nid") is not None and not made(node) \
        and not node.meta_get("tsql_rule_made") and node.meta_get("tsql_assign_pending") is None


def _int_arith_type(node, rc):
    """The int type (``INT_RANGES`` key) of ``node`` when it is an int ``+ - * / %``, unary minus or ABS of the user
    (``_user_step``), else None."""
    dtype = sql_type(node, rc) if _user_step(node, INT_ARITH_CLASSES) else None
    return dtype.this if dtype is not None and dtype.this in INT_RANGES else None


INT_FUNCTION_RANGES = ((exp.Year, (1, 9999)), (exp.Month, (1, 12)), (exp.Day, (1, 31)), (exp.Sign, (-1, 1)),
                       (exp.Ascii, (0, 255)), (exp.Unicode, (0, 1114111)))
DATEPART_RANGES = {"YEAR": (1, 9999), "QUARTER": (1, 4), "MONTH": (1, 12), "DAYOFYEAR": (1, 366), "DAY": (1, 31),
                   "WEEK": (1, 54), "DAYOFWEEK": (1, 7), "WEEKISO": (1, 53), "HOUR": (0, 23), "MINUTE": (0, 59),
                   "SECOND": (0, 59), "MILLISECOND": (0, 999), "MICROSECOND": (0, 999999),
                   "NANOSECOND": (0, 999999900), "TIMEZONE_MINUTE": (-840, 840)}
RANK_FUNCTIONS = (exp.RowNumber, exp.Rank, exp.DenseRank, exp.Ntile)
NARROW_SOURCES = (exp.Column, exp.Cast, exp.TryCast, exp.Convert, exp.Literal, exp.Subquery, exp.Min, exp.Max,
                  exp.Coalesce, exp.Case, exp.If, exp.Nullif, exp.Greatest, exp.Least, exp.Lag, exp.Lead,
                  exp.FirstValue, exp.LastValue)


def _int_leaf_type(node, rc):
    """The int type of an operand of an int step that is not a step itself, for the range of the steps above it: the
    type of the owner (``sql_type``), but a function whose result the owner types tinyint or smallint is an int (SQL
    Server gives int for YEAR, MONTH, DAY, POWER, ROUND and SIGN of a narrow value) unless it keeps the type of its
    argument (``NARROW_SOURCES``: a column, a CAST, a literal, a subquery, MIN, MAX, ISNULL, COALESCE, CASE, IIF,
    NULLIF, GREATEST, LEAST, LAG, LEAD, FIRST_VALUE, LAST_VALUE) or a rule wrote its type (the ``tsql_type`` mark: a
    V01 value, a ``~ & | ^`` step); None for a bit, a NULL and a value that is not an int."""
    while isinstance(node, exp.Paren):
        node = node.this
    dtype = sql_type(node, rc)
    if dtype is None or dtype.this not in INT_RANGES:
        return None
    source = node.this if isinstance(node, exp.Window) else node
    if INT_RANK[dtype.this] < INT_RANK[T.INT] and not isinstance(source, NARROW_SOURCES) \
            and not node.meta_get("tsql_type"):
        return T.INT
    return dtype.this


def _int_leaf_range(node, rc):
    """The (low, high) values of an operand of an int step that is not a step itself: an integer literal its value,
    NULL 0 (the step is NULL), YEAR, MONTH, DAY and DATEPART their calendar range (``DATEPART_RANGES``: weekday 1 to
    7, hour 0 to 23), SIGN -1 to 1, ASCII 0 to 255, UNICODE 0 to 1114111, ROW_NUMBER, RANK, DENSE_RANK and NTILE 1 and
    up, LEN and CHARINDEX of a text of at most n characters 0 to n (a literal: its own; ``result_text_width``: REPLACE,
    REPLICATE, STUFF and TRANSLATE can be longer than their argument), a CAST or CONVERT of an int value to a wider int
    type the range of the value, another int value the range of its type (``_int_leaf_type``), a bit 0 to 1; None when
    it is not known."""
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Null):
        return 0, 0
    if isinstance(node, exp.Literal):
        if node.is_string:
            value = int_text_value(node.name, T.BIGINT)
            return (value, value) if value is not None else None
        value = number_value(node)
        return (int(value), int(value)) if value is not None and value == value.to_integral_value() else None
    for cls, bounds in INT_FUNCTION_RANGES:
        if isinstance(node, cls):
            return bounds
    if isinstance(node, exp.Extract) and isinstance(node.this, exp.Var) \
            and (node.this.name or "").upper() in DATEPART_RANGES:
        return DATEPART_RANGES[node.this.name.upper()]
    if isinstance(node, exp.Window) and isinstance(node.this, RANK_FUNCTIONS):
        return 1, INT_RANGES[T.BIGINT][1]
    if isinstance(node, (exp.Length, exp.StrPosition)):
        text = literal_text(unwrap_text_cast(node.this))
        length = result_text_width(node.this) if text is None else text_units(text)
        if isinstance(length, int):
            return 0, length
    itype = _int_leaf_type(node, rc)
    value = cast_parts(node)[0]
    if itype is not None and value is not None:
        low, high = INT_RANGES[itype]
        bounds = _int_leaf_range(value, rc) if isinstance(value, exp.Literal) else None
        if bounds is not None and low <= bounds[0] <= bounds[1] <= high:
            return bounds
        source = _int_leaf_type(value, rc)
        if source is not None and INT_RANK[source] <= INT_RANK[itype]:
            return INT_RANGES[source]
    if itype is not None:
        return INT_RANGES[itype]
    return (0, 1) if kind(sql_type(node, rc)) == "bit" else None


def _int_operands(node):
    operands = [node.this] if isinstance(node, (exp.Neg, exp.Abs)) else [node.this, node.expression]
    out = []
    for child in operands:
        while isinstance(child, exp.Paren):
            child = child.this
        out.append(child)
    return out


def _int_step_type(node, types, rc):
    """The int type of the step ``node`` for its range: the higher type of its operands (a step operand from
    ``types``, else ``_int_leaf_type``; a bit is below each int type), int for ABS of a type below bigint, and smallint
    for the minus of a tinyint (SQL Server promotes it); the owner's type (``_int_arith_type``) when an operand type is
    not known. A constant value of a variable (V01 writes a negative one as ``-n``) keeps the declared type."""
    if node.meta_get("tsql_v01_value") and number_value(node) is not None:
        return _int_leaf_type(node, rc)
    operands = [types[id(child)] if id(child) in types else _int_leaf_type(child, rc) for child in _int_operands(node)
                if id(child) in types or kind(sql_type(child, rc)) != "bit"]
    if None in operands or not operands:
        return _int_arith_type(node, rc)
    if isinstance(node, exp.Neg):
        return T.SMALLINT if operands[0] in (T.TINYINT, T.UTINYINT) else operands[0]
    if isinstance(node, exp.Abs):
        return T.BIGINT if operands[0] == T.BIGINT else T.INT
    return max(operands, key=lambda t: INT_RANK[t])


def _v01_guard_range(node):
    """The (low, high) bounds of the V01 range guard whose value is ``node`` (``tsql_variable_values._v01_guard``: a
    CASE marked ``tsql_v01_guard``, ``CASE WHEN v BETWEEN low AND high THEN v ELSE CAST(v * 1000 AS DECIMAL(2)) END``,
    also with the value in the inline view ``v01_x`` of ``_v01_once`` and a CAST of the kept value), else None."""
    child, parent = node, node.parent
    while isinstance(parent, exp.Paren) or (isinstance(parent, exp.Cast) and parent.meta_get("tsql_range_checked")):
        child, parent = parent, parent.parent
    guard = None
    if isinstance(parent, exp.Alias) and parent.alias == "v01_x" and isinstance(parent.parent, exp.Select):
        view = parent.parent.parent
        outer = view.parent.parent if isinstance(view, exp.Subquery) and isinstance(view.parent, exp.From) else None
        if isinstance(outer, exp.Select) and len(outer.expressions) == 1:
            guard = outer.expressions[0]
    elif isinstance(parent, exp.Between) and child is parent.this and isinstance(parent.parent, exp.If):
        guard = parent.parent.parent
    elif isinstance(parent, exp.If) and child is parent.args.get("true"):
        guard = parent.parent
    elif isinstance(parent, exp.Mul) and child is parent.this and isinstance(parent.parent, exp.Cast):
        guard = parent.parent.parent
    if not isinstance(guard, exp.Case) or not guard.meta_get("tsql_v01_guard") or len(guard.args.get("ifs") or ()) != 1:
        return None
    inside = guard.args["ifs"][0].this
    if not isinstance(inside, exp.Between):
        return None
    low, high = number_value(inside.args.get("low")), number_value(inside.args.get("high"))
    return (low, high) if low is not None and high is not None else None


def _step_bounds(node, a, b):
    if isinstance(node, exp.Add):
        return a[0] + b[0], a[1] + b[1]
    if isinstance(node, exp.Sub):
        return a[0] - b[1], a[1] - b[0]
    products = [x * y for x in a for y in b]
    return min(products), max(products)


def _int_step_range(node, ranges, rc):
    """The (low, high) values of the step ``node`` from the ranges of its operands (a step operand from ``ranges``),
    or None when an operand range is not known. ``a / b`` is at most the size of ``a`` divided by the smallest size of
    ``b`` (1 when the range of ``b`` holds -1, 0 or 1), ``a % b`` at most the size of ``a`` and below the size of
    ``b``."""
    operands = []
    for child in _int_operands(node):
        bounds = ranges[id(child)] if id(child) in ranges else _int_leaf_range(child, rc)
        if bounds is None:
            return None
        operands.append(bounds)
    (a0, a1) = operands[0]
    if isinstance(node, exp.Neg):
        return -a1, -a0
    if isinstance(node, exp.Abs):
        return (a0, a1) if a0 >= 0 else ((-a1, -a0) if a1 <= 0 else (0, max(-a0, a1)))
    (b0, b1) = operands[1]
    if isinstance(node, (exp.Add, exp.Sub, exp.Mul)):
        return _step_bounds(node, *operands)
    size = max(abs(a0), abs(a1))
    if isinstance(node, exp.Div):
        size //= 1 if b0 <= 1 and b1 >= -1 else min(abs(b0), abs(b1))
    else:
        size = min(size, max(abs(b0), abs(b1)))
    return -size, size


PG_INT_WIDTHS = {T.TINYINT: T.SMALLINT, T.UTINYINT: T.SMALLINT, T.SMALLINT: T.SMALLINT, T.INT: T.INT,
                 T.BIGINT: T.BIGINT}
FIRST_ARGUMENT_TYPED = (exp.Min, exp.Max, exp.Nullif, exp.FirstValue, exp.LastValue)


def _pg_int_width(node, widths, rc):
    """The integer type in which PostgreSQL has the int value ``node``: bigint for a COUNT, the widest type of the
    results of a CASE, COALESCE, ISNULL, IIF or CHOOSE (an int literal is an integer: ISNULL(smallint, 0) is
    COALESCE(smallint, integer)), integer for the value of a bit variable, the type of the value that a MIN, MAX,
    NULLIF, LAG, a scalar subquery or a column of a derived table reads, else the type of its SQL Server type.
    ``widths`` (``PgWidths``): the types of the steps and of each value that this function read (by id)."""
    while isinstance(node, exp.Paren):
        node = node.this
    if id(node) not in widths:
        width = _pg_value_width(node, widths, rc)
        widths.reads.setdefault(id(node), width)
    return widths[id(node)]


class PgWidths(collections.ChainMap):
    def __init__(self):
        super().__init__({}, {})

    @property
    def reads(self):
        return self.maps[1]

    def set_step(self, node, width):
        if self.get(id(node), width) != width:
            self.reads.clear()
        self[id(node)] = width


def _pg_value_width(node, widths, rc):
    if isinstance(node, exp.Count) or isinstance(node, exp.Window) and isinstance(node.this, exp.Count):
        return T.BIGINT
    if isinstance(node, exp.Literal):
        return T.INT
    if isinstance(node, exp.Window):
        return _pg_int_width(node.this, widths, rc)
    if isinstance(node, FIRST_ARGUMENT_TYPED):
        values = [node.this]
    elif isinstance(node, (exp.Lag, exp.Lead)):
        values = [node.this, node.args.get("default")]
    elif isinstance(node, exp.Subquery):
        values = [tsql_edges.subquery_output(node)]
    elif isinstance(node, exp.Column):
        values = _pg_derived_items(node) if node.meta_get("tsql_col") is None else None
    elif is_choose(node):
        values = node.expressions[1:]
    else:
        values = _result_branches(node)
    itype = _int_leaf_type(node, rc)
    if itype is None and kind(sql_type(node, rc)) == "bit":
        return T.INT
    found = [PG_INT_WIDTHS[itype]] if itype is not None else []
    found += [_pg_int_width(v, widths, rc) for v in values or () if v is not None and not isinstance(v, exp.Null)]
    return max(found, key=INT_RANK.get, default=T.SMALLINT)


def _pg_int_casts(steps, widths, rc):
    """PostgreSQL computes an int step in the widest type of its operands. A step whose operands are not in its SQL
    Server type there and whose value can leave a type gets them in that type (``CAST(COUNT(*) AS INT) * 1000000000``),
    so that the operator of PostgreSQL raises where SQL Server raises Msg 8115 and not before. A step of a tinyint type
    has its guard at the top."""
    types, changed = {}, False
    for node, itype, bounds in steps:
        types[id(node)] = itype
        target = PG_INT_WIDTHS[itype]
        operands = [(child, _pg_int_width(child, widths, rc)) for child in _int_operands(node)]
        if isinstance(node, exp.Neg):
            value = number_value(operands[0][0])
            if value is not None and not in_int_range(-value):
                operands = [(operands[0][0], T.BIGINT)]
        width = max((w for _, w in operands), key=INT_RANK.get)
        low, high = INT_RANGES[min(width, target, key=INT_RANK.get)]
        if width != target and itype not in (T.TINYINT, T.UTINYINT) \
                and (bounds is None or not low <= bounds[0] <= bounds[1] <= high):
            wider = [child for child, w in operands if INT_RANK[w] > INT_RANK[target]]
            for child in wider or [operands[0][0]]:
                ctype = (types.get(id(child)) or _int_leaf_type(child, rc) or itype) if wider else itype
                tsql = TSQL_INT[ctype]
                wrap_in_place(child, lambda v: own(cast_to(v, tsql, rc), "X05", tsql, strict=True))
            width, changed = target, True
        widths.set_step(node, width)
    return changed


def _int_arith_steps(top, rc):
    """The steps of the int expression ``top`` (its nodes of ``INT_ARITH_CLASSES`` that ``_int_arith_type`` types,
    through parentheses), deepest first, each with its int type (``_int_step_type``) and the range of its values
    (``_int_step_range``; one pass, no recursion: a chain of 1,000 steps)."""
    steps, types, ranges, stack = [], {}, {}, [(top, False)]
    while stack:
        node, done = stack.pop()
        if done:
            itype = types[id(node)] = _int_step_type(node, types, rc)
            bounds = _int_step_range(node, ranges, rc)
            if bounds is not None:
                ranges[id(node)] = bounds
            steps.append((node, itype, bounds))
            continue
        stack.append((node, True))
        for child in node.iter_expressions():
            while isinstance(child, exp.Paren):
                child = child.this
            if _int_arith_type(child, rc) is not None:
                stack.append((child, False))
    return steps


FLOAT_STEPS = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Neg, exp.Pow, exp.Sqrt, exp.Ln, exp.Log, exp.Exp,
               exp.Degrees, exp.Radians, exp.Cot, exp.Asin, exp.Acos)
FLOAT_DOMAIN_STEPS = (exp.Sqrt, exp.Ln, exp.Log, exp.Cot, exp.Asin, exp.Acos)
RANK_FRACTIONS = (exp.CumeDist, exp.PercentRank)
DOUBLE_FUNCTIONS = (exp.Pi, exp.Cot, exp.Degrees, exp.Radians) + RANK_FRACTIONS
DOUBLE_CONVERSIONS = ("TO_BINARY_DOUBLE", "TO_BINARY_FLOAT")


def _float_step(node, rc):
    return isinstance(node, FLOAT_STEPS) and not made(node) and kind(sql_type(node, rc)) == "float"


def _binary_double(top, rc):
    """True when the float expression ``top`` reads a BINARY_DOUBLE or BINARY_FLOAT value on Oracle (a float literal
    or float variable value, a float column that is no exact NUMBER or FLOAT column, ``exact_float_column``, a CAST or
    CONVERT to float, and under ``top`` a STDEV, STDEVP, VAR or VARP, whose argument ``x25_stdev`` makes a
    BINARY_DOUBLE, and a number function of a bit, ``x20_bit_function``): a NUMBER computation raises its own errors and
    has no Infinity or NaN (SQRT(15) needs no guard)."""
    for node in _value_paths(top):
        if float_literal(node):
            return True
        if isinstance(node, DOUBLE_FUNCTIONS) and kind(sql_type(node, rc)) == "float":
            return True
        if isinstance(node, exp.Column) and kind(sql_type(node, rc)) == "float" and not exact_float_column(node, rc):
            return True
        to = cast_parts(node)[1]
        if to is not None and to.this in FLOAT_TYPES:
            return True
        if isinstance(node, exp.Anonymous) and (node.name or "").upper() in DOUBLE_CONVERSIONS:
            return True
        if function_name(node) is not None and node is not top and kind(sql_type(node.this, rc)) == "bit":
            return True
        if _variance_aggregate(node) and node is not top and not (node.parent is top and isinstance(top, exp.Window)):
            return True
    return False


def _variance_aggregate(node):
    return isinstance(node, VARIANCE_AGGREGATES) or isinstance(node, exp.Anonymous) \
        and (node.name or "").upper() in FLOAT_AGGREGATE_NAMES


def _value_paths(top):
    """The nodes of ``top`` that can give its value: not a condition (a CASE WHEN or IIF test, a predicate, a WHERE
    or FILTER of a subquery), whose float operands never reach the result."""
    stack = [top]
    while stack:
        node = stack.pop()
        yield node
        for child in node.iter_expressions():
            if isinstance(child, (exp.Predicate, exp.Connector, exp.Not, exp.Where, exp.Having, exp.Filter)) \
                    or isinstance(node, exp.If) and child.arg_key == "this":
                continue
            stack.append(child)


def x05_rank_fraction(node, rc):
    """X05 (Oracle): CUME_DIST and PERCENT_RANK are float on SQL Server and NUMBER on Oracle, where 1 / 3 * 3 is
    0.99.. and FLOOR of it 0: ``TO_BINARY_DOUBLE(CUME_DIST() OVER (..))``."""
    if made(node) or not isinstance(node.this, RANK_FRACTIONS):
        return None
    return own(fn("TO_BINARY_DOUBLE", node.copy()), "X05", "float", strict=True)


def _float_operand(value):
    """``value`` as a float: itself when it is a float, else ``value * 1E0`` (a float literal: the BINARY_DOUBLE or
    DOUBLE PRECISION of the target, so the target converts the number as SQL Server converts a function argument to
    float)."""
    if kind(sql_type(value)) == "float":
        return value
    return own(exp.Mul(this=paren(value), expression=own(num("1E0"), "X05", "float")), "X05", "float")


def x05_log(root, rc):
    """X05: LOG(x, b) and LOG10(x) as SQL Server 2022 computes them: LOG(x, b) is
    LN(x) / LN(b) in float, LOG10(x) the correctly rounded common logarithm; an argument that is no float is converted
    to float first; x <= 0, b <= 0 and b = 1 raise Msg 3623. PostgreSQL: ``LN(x) / LN(CASE WHEN b = 1 THEN 0 ELSE b
    END)`` (its LOG(b, x) takes NUMERIC only, and NUMERIC rounds otherwise: LOG(1000E0, 10) is 2.9999999999999996 on
    SQL Server), LOG10 its LOG of a DOUBLE PRECISION; Oracle: LOG(b, x) of BINARY_DOUBLE values with a base 0 as NaN
    (``x05_float_exit`` raises for its NaN and Infinity; LOG of a base 0 was 0), LOG10 ``TO_BINARY_DOUBLE(LOG(10,
    TO_NUMBER(x)))`` (LOG(10, x) of a BINARY_DOUBLE differs in the last bit for 14 of 24 values; a value outside the
    NUMBER range raises). sqlglot reads LOG10(x) as LOG(x, 10), so the dialect keeps LOG10 (``KEPT_FUNCTIONS``). A
    base with a value that is new at each evaluation is refused on PostgreSQL (it is read twice)."""
    checks = [] if isinstance(root, exp.Query) else list(root.find_all(exp.CheckColumnConstraint))
    scopes = _value_roots(root) + checks
    nodes = [n for scope in scopes for n in scope.find_all(exp.Log, exp.Anonymous)
             if not made(n) and (isinstance(n, exp.Log) or tsql_name(n) == "LOG10")]
    nodes.sort(key=lambda n: -node_depth(n))
    for node in nodes:
        if isinstance(node, exp.Log):
            base, value = node.this, node.expression
            if base is None or value is None:
                continue
            if rc.postgres:
                if any(_copy_counts(volatile_counts(base, rc), rc)):
                    rc.refuse("R25", node=node, detail="LOG(x, b) with a base that is new at each evaluation")
                    return None
                b = _float_operand(base.copy())
                x = _float_operand(value.copy())
                safe = case([(is_null(paren(x.copy())), exp.Null()),
                             (compare(exp.EQ, paren(b), num(1)), num(0))], b.copy())
                kept = case([(is_null(paren(b.copy())), exp.Null())], x)
                new = exp.Div(this=fn("LN", kept), expression=fn("LN", safe))
                node.replace(keep_slot(node, as_operand(own(new, "X05", "float"), node)))
            else:
                b = _float_operand(base.copy())
                node.set("this", case([(compare(exp.EQ, paren(b), num(0)), exp.Var(this="BINARY_DOUBLE_NAN"))],
                                      b.copy()))
                node.set("expression", _float_operand(value.copy()))
            rc.applied("X05")
            continue
        if not node.expressions:
            continue
        value = _float_operand(node.expressions[0].copy())
        if rc.postgres:
            new = fn("LOG", value)
        elif any(_copy_counts(volatile_counts(value, rc), rc)):
            rc.refuse("R25", node=node, detail="LOG10 of a value that is new at each evaluation on Oracle")
            return None
        else:
            new = fn("TO_BINARY_DOUBLE", _o_log10(value, rc))
        node.replace(keep_slot(node, own(new, "X05", "float")))
        rc.applied("X05")
    return None


def _o_log10(value, rc):
    """Oracle: the common logarithm of the BINARY_DOUBLE ``value`` x in NUMBER, so that its BINARY_DOUBLE is the
    correctly rounded value of SQL Server (TO_NUMBER of a BINARY_DOUBLE is its shortest decimal, which moved LOG10 of
    1.0005 by 2E-17): x = m * 2^(e - 52) with e = FLOOR(LOG(2, |x|)) and m = |x| * 2^(52 - e) (two exact power-of-2
    steps; m has at most 17 digits, so TO_NUMBER(m) is exact), then ``LOG(10, m) + (e - 52) * LOG(10, 2)`` in NUMBER.
    A value of 0 or below raises (ORA-01428, as Msg 3623). The value 1 is 0 (the
    NUMBER sum left -6E-38 there, which TO_BINARY_DOUBLE keeps; SQL Server gives 0, so SIGN(LOG10(1)) was -1); for
    every other value the residue is far below half a unit in the last place of the result."""
    size = fn("ABS", value.copy())
    exponent = fn("FLOOR", fn("LOG", exp.Literal.number("2D"), size.copy()))
    shift = exp.Sub(this=num(52), expression=exponent.copy())
    half = fn("FLOOR", exp.Div(this=paren(shift.copy()), expression=num(2)))
    rest = exp.Sub(this=paren(shift.copy()), expression=half.copy())
    mantissa = own(exp.Mul(this=own(exp.Mul(this=size.copy(), expression=fn("POWER", exp.Literal.number("2D"), half)),
                                    "X05", "float"),
                           expression=fn("POWER", exp.Literal.number("2D"), rest)), "X05", "float")
    log = exp.Add(this=fn("LOG", num(10), fn("TO_NUMBER", mantissa)),
                  expression=exp.Mul(this=paren(exp.Sub(this=fn("TO_NUMBER", exponent), expression=num(52))),
                                     expression=fn("LOG", num(10), num(2))))
    return case([(compare(exp.LTE, paren(value.copy()), num(0)), _domain_fault(rc)),
                 (compare(exp.EQ, paren(value.copy()), num(1)), num(0))], log)


FLOAT_AGGREGATES = (exp.Sum, exp.Avg, exp.Stddev, exp.StddevPop, exp.StddevSamp, exp.Variance, exp.VariancePop)
FLOAT_AGGREGATE_NAMES = ("STDEVP", "VAR", "VARP")


def is_float_aggregate(node):
    """True for SUM, AVG, STDEV, STDEVP, VAR and VARP."""
    return isinstance(node, FLOAT_AGGREGATES) or isinstance(node, exp.Anonymous) \
        and tsql_name(node) in FLOAT_AGGREGATE_NAMES


def _float_aggregate_top(node, rc):
    """The exit of a float aggregate (SUM, AVG, STDEV, STDEVP, VAR, VARP, also DISTINCT, and its OVER form) that
    reads a BINARY_DOUBLE value on Oracle (``_binary_double``) and is not an operand of a float step (the exit of
    that step guards it), else None. An aggregate of PIVOT is no exit: Oracle takes only a bare aggregate there
    ; Q18 writes a PIVOT of a
    float aggregate in the CASE form on Oracle and guards each cell (``float_aggregate_exit``)."""
    if not is_float_aggregate(node):
        return None
    if node.find_ancestor(exp.Pivot) is not None:
        return None
    top = node.parent if isinstance(node.parent, exp.Window) and node.parent.this is node else node
    parent = top.parent
    while isinstance(parent, exp.Paren):
        parent = parent.parent
    if parent is not None and _float_step(parent, rc) or not isinstance(node, exp.Anonymous) \
            and kind(sql_type(node, rc)) != "float":
        return None
    return top if _binary_double(node, rc) else None


def x05_float_exit(root, rc):
    """X05 on Oracle: a float value is a BINARY_DOUBLE there (a float literal or float variable value is a BINARY_DOUBLE
    literal, ``oracle_literal_sql``), whose IEEE arithmetic gives Infinity or NaN with no error where SQL Server
    raises. Each float expression of the user where it leaves the arithmetic (a top step of ``FLOAT_STEPS``, whose
    parent is no float step: an assignment, a projected column, a compare operand, a function argument, an ORDER BY
    key) that reads a BINARY_DOUBLE value (``_binary_double``: a NUMBER computation raises its own errors) gets
    ``CASE WHEN top IS NAN OR top IS INFINITE THEN <error> ELSE top END``, with the error of SQL Server
    (measured on SQL Server 2022): a top division or modulo by zero divides by zero (Msg 8134, ORA-01476; every top
    division in a select with a GROUP BY whose divisor names a column outside an aggregate, since that column alone
    is no GROUP BY expression: ORA-00979, ``_group_column``), another top division and every other step overflow
    (Msg 8115: ``1E308 * 10``, EXP(1000E0), POWER(10E0, 400); ORA-01438), SQRT, LOG and LOG10 an invalid floating
    point operation (Msg 3623: SQRT(-1E0), LOG(0E0); ORA-01428). POWER raises Msg 3623 for its NaN (POWER(-8E0,
    0.5E0)), Msg 8134 for a base 0 (POWER(0E0, -1E0)) and
    else Msg 8115, and is a top of its own also under another step, as a domain step is.
    The result of a float aggregate is an exit too: it gets the overflow guard, and its input keeps its own. An
    Infinity that leaves the value before an
    exit (``1 / (1E308 * 10)``), a running sum that overflows and comes back in range (the order of the rows decides
    on both engines) and a GROUP BY key (ORA-00979, as for the int guard) are known differences; an expression with a
    value that is new at each evaluation is not guarded (its copies would differ).

    The siblings (measured on SQL Server 2022): DEGREES, RADIANS, COT, ASIN and ACOS are steps too (DEGREES(1E308),
    COT(0E0) and ACOS(2E0) gave Infinity or NaN on Oracle), PI(), COT, DEGREES and RADIANS read a BINARY_DOUBLE there
    (``DOUBLE_FUNCTIONS``: EXP(PI() * 300) was not guarded), a domain step (SQRT, LN, LOG, COT, ASIN, ACOS) is a top of
    its own also under another step, and the tops are guarded inner first, so that ``SQRT(-1E0) * 2`` raises Msg 3623 as
    SQL Server does (it raised the overflow error), build stage 2 (FX-05): the select of ALTER VIEW and a DEFAULT value
    of CREATE TABLE, ALTER TABLE .. ADD and ALTER COLUMN .. SET DEFAULT are guarded too (``_value_roots``: SQL Server
    raises Msg 8115 when it evaluates the default of an inserted row; Oracle stored Infinity); a computed column is
    guarded by K01, which knows the types of its columns (``tsql_ddl._computed_column``, ``float_exit_guard``)."""
    tops = []
    for scope in _value_roots(root):
        for node in scope.find_all(*FLOAT_STEPS):
            if not _float_step(node, rc):
                continue
            parent = node.parent
            while isinstance(parent, exp.Paren):
                parent = parent.parent
            if (parent is None or not _float_step(parent, rc) or isinstance(node, FLOAT_DOMAIN_STEPS + (exp.Pow,))) \
                    and node.find_ancestor(exp.Group) is None:
                tops.append(node)
        for node in scope.find_all(exp.AggFunc, exp.Anonymous):
            top = _float_aggregate_top(node, rc)
            if top is not None:
                tops.append(top)
    tops.sort(key=lambda t: -node_depth(t))
    changed = False
    for top in tops:
        if any(_copy_counts(volatile_counts(top, rc), rc)) or not _binary_double(top, rc):
            continue
        tsql = sql_type(top, rc)
        float_exit_guard(top, _float_fault(top, rc), tsql.sql(dialect="tsql") if kind(tsql) == "float" else "float")
        changed = True
    if changed:
        rc.applied("X05")
    return None


def _float_fault(top, rc):
    if isinstance(top, FLOAT_DOMAIN_STEPS):
        return _domain_fault(rc)
    overflow = raise_overflow(lit("x"), rc)
    if not isinstance(top, (exp.Div, exp.Mod, exp.Pow)):
        return overflow
    zero = own(zero_divide(rc), "X05", "int")
    if isinstance(top, exp.Pow):
        whens = [(exp.Is(this=paren(top.copy()), expression=exp.Var(this="NAN")), _domain_fault(rc))]
        if not _group_column(top, top.this):
            whens.append((compare(exp.EQ, paren(top.this.copy()), num(0)), zero))
        return case(whens, overflow)
    if _group_column(top, top.expression):
        return zero
    return case([(compare(exp.EQ, paren(top.expression.copy()), num(0)), zero)], overflow)


def _group_column(top, operand):
    """True when ``operand`` of the float step ``top`` names a column outside an aggregate and ``top`` is a value of
    the groups of a select with a GROUP BY (not in its WHERE, a join condition or the argument of an aggregate, where
    it is a value of a row): Oracle takes no such column alone there (ORA-00979). A window aggregate or an aggregate
    of a subquery makes no select grouped."""
    select = top.find_ancestor(exp.Select)
    if select is None or select.args.get("group") is None:
        return False
    node = top.parent
    while node is not None and node is not select:
        if _row_aggregate(node) or isinstance(node, (exp.Where, exp.Join)):
            return False
        node = node.parent
    for column in operand.find_all(exp.Column):
        node = column
        while node is not operand and not _row_aggregate(node):
            node = node.parent
        if not _row_aggregate(node):
            return True
    return False


def _row_aggregate(node):
    """True for an aggregate that reads the rows of its group: an aggregate function that is no window function."""
    return is_aggregate(node) and not window_function(node)


def float_aggregate_exit(node, rc):
    """The overflow guard of X05 on ``node``, a float aggregate of a float value that a later pass made (a cell of the
    CASE form of Q18, also in its X25 form) and that reads a BINARY_DOUBLE value: True when it guarded it."""
    if any(_copy_counts(volatile_counts(node, rc), rc)) or not _binary_double(node, rc):
        return False
    float_exit_guard(node, raise_overflow(lit("x"), rc), "float")
    rc.applied("X05")
    return True


def float_exit_guard(top, fault, tsql):
    """The float exit guard of X05 in the place of ``top``: ``CASE WHEN top IS NAN OR top IS INFINITE THEN <fault>
    ELSE top END``, typed ``tsql``; a STDEV, STDEVP, VAR or VARP also tests its sums (``_variance_overflow``)."""
    bad = exp.Or(this=exp.Is(this=paren(top.copy()), expression=exp.Var(this="NAN")),
                 expression=exp.Is(this=paren(top.copy()), expression=exp.Var(this="INFINITE")))
    sums = _variance_overflow(top)
    if sums is not None:
        bad = exp.Or(this=bad, expression=sums)
    return wrap_in_place(top, lambda value: own(case([(bad, fault)], value), "X05", tsql, strict=True))


VARIANCE_AGGREGATES = (exp.Stddev, exp.StddevPop, exp.StddevSamp, exp.Variance, exp.VariancePop)


def _variance_overflow(top):
    """``SUM(x * x) IS INFINITE OR SUM(x) * SUM(x) IS INFINITE`` (in the OVER clause of ``top`` when it has one) for
    ``top``, a STDEV, STDEVP, VAR or VARP of one value x without DISTINCT, else None. SQL Server computes the variance
    of a float from SUM(x * x) and SUM(x) * SUM(x) and raises Msg 8115 when one of
    them passes the float range, also for one row, where Oracle STDDEV_SAMP, STDDEV_POP, VAR_SAMP and VAR_POP of a
    BINARY_DOUBLE return NULL, 0 or a finite value. The sums read ``TO_BINARY_DOUBLE(x)``: SQL Server computes the
    variance of a
    real in float (STDEV of a real near 1.96E38 is 1.9629908876152633E38), where the BINARY_FLOAT product x * x of
    Oracle overflows."""
    window = top if isinstance(top, exp.Window) else None
    node = top.this if window is not None else top
    if not (isinstance(node, VARIANCE_AGGREGATES) or isinstance(node, exp.Anonymous)
            and (node.name or "").upper() in FLOAT_AGGREGATE_NAMES + tuple(STDEV_NAMES.values())):
        return None
    args = list(node.expressions) if isinstance(node, exp.Anonymous) else [node.this]
    if len(args) != 1 or args[0] is None or isinstance(args[0], exp.Distinct):
        return None
    value = own(fn("TO_BINARY_DOUBLE", args[0].copy()), "X05", "float", strict=True)
    squares = in_window(exp.Sum(this=exp.Mul(this=paren(value.copy()), expression=paren(value.copy()))), window)
    total = in_window(exp.Sum(this=value.copy()), window)
    return exp.Or(this=exp.Is(this=paren(squares), expression=exp.Var(this="INFINITE")),
                  expression=exp.Is(this=paren(exp.Mul(this=total, expression=total.copy())),
                                    expression=exp.Var(this="INFINITE")))


def _value_roots(root):
    """The parts of the statement ``root`` that SQL Server evaluates as values, which the range guards of X05 read:
    the statement itself; the select of CREATE VIEW and of ALTER VIEW; each DEFAULT value of another CREATE or ALTER (a
    column of CREATE TABLE or ALTER TABLE .. ADD, ALTER COLUMN .. SET DEFAULT); nothing of DROP."""
    if not isinstance(root, (exp.Create, exp.Alter, exp.Drop)):
        return [root]
    query = tsql_edges.view_query(root)
    if query is not None:
        return [query]
    out = [c.this for c in root.find_all(exp.DefaultColumnConstraint) if isinstance(c.this, exp.Expression)]
    return out + [a.args["default"] for a in root.find_all(exp.AlterColumn)
                  if isinstance(a.args.get("default"), exp.Expression)]


PG_UNDERFLOW_STEPS = (exp.Mul, exp.Div, exp.Pow, exp.Exp)
PG_UNDERFLOW_LN = "745.1332191019417E0"
PG_EXP_ZERO = "745.1332191019411E0"
PG_POWER_CLAMP = "1E305"
PG_UNDERFLOW_LEVELS = 4
PG_TWO_537 = "4.4989137945431964E161"
PG_TWO_538 = "8.997827589086393E161"


def _pg_float(text, negative=False):
    value = own(exp.Literal.number(text), "X05", "float")
    return exp.Neg(this=value) if negative else value


def _ln_abs(value):
    """``LN(NULLIF(ABS(value), 0))``: NULL for 0 and NULL, else the logarithm of the size (never an error)."""
    return fn("LN", exp.Nullif(this=fn("ABS", value), expression=num(0)))


def _pg_underflow_level(node):
    return max([n.meta_get("tsql_pg_uf") or 0 for n in node.walk()] or [0])


def _pg_source(node):
    """The node under the parentheses and the CASTs to a float type of ``node`` (the value that the target converts
    to its double)."""
    while isinstance(node, exp.Paren) or isinstance(node, exp.Cast) and node.to is not None \
            and node.to.this in FLOAT_TYPES:
        node = node.this
    return node


def _pg_whole(node, kinds=("int", "bit")):
    """True when the value of the operand ``node`` is of one of ``kinds`` before the target makes it a double: an int
    or a bit is 0 or at least 1 in size, a money value 0 or at least 0.0001; also POWER of such a value to a literal
    integer of 0 or more (SQUARE of a bit)."""
    source = _pg_source(node)
    if isinstance(source, exp.Pow):
        power = number_value(source.expression)
        return power is not None and power >= 0 and power == power.to_integral_value() \
            and _pg_whole(source.this, kinds)
    return kind(sql_type(source)) in kinds


def _pg_constant_zero(step, values):
    """For literal operands: True when the IEEE result of ``step`` is 0 from operands that are not 0."""
    try:
        x, y = (float(v) for v in values)
        if x == 0 or isinstance(step, (exp.Mul, exp.Div)) and y == 0:
            return False
        result = x * y if isinstance(step, exp.Mul) else x / y if isinstance(step, exp.Div) else math.pow(x, y)
    except (OverflowError, ValueError, ZeroDivisionError):
        return False
    return result == 0


def _pg_skips(step):
    """True when the step ``step`` cannot give 0 from operands that are not 0, or a literal operand makes the result 0
    by itself: ``x * c`` with ``|c| > 0.5``, ``x / c`` with ``|c| < 2``, ``c / x`` with ``|c| >= 2^-51`` (the result
    is at least 4.9E-324 / 0.5, 4.9E-324 / 2 and 2^-51 / 1.8E308 in size), ``POWER(x, c)`` with ``|c| <= 1``, POWER(0,
    y) and POWER(1, y), ``EXP(c)`` above ``-PG_EXP_ZERO``; a literal 0 or NULL operand; two literal operands whose
    IEEE result is not 0 (``_pg_constant_zero``); a factor that is an int or bit value, a dividend that is an int,
    bit, money or smallmoney value, a divisor or a POWER exponent that is a bit value (``_pg_whole``)."""
    if isinstance(step, exp.Exp):
        value = number_value(_pg_source(step.this))
        return value is not None and value > -Decimal(PG_EXP_ZERO)
    a, b = step.this, step.expression
    if isinstance(a, exp.Null) or isinstance(b, exp.Null):
        return True
    values = [number_value(_pg_source(a)), number_value(_pg_source(b))]
    if None not in values:
        return not _pg_constant_zero(step, values)
    sizes = [None if v is None else abs(float(v)) for v in values]
    if isinstance(step, exp.Mul):
        return any(s is not None and (s == 0 or s > 0.5) for s in sizes) or _pg_whole(a) or _pg_whole(b)
    if isinstance(step, exp.Div):
        return sizes[1] is not None and sizes[1] < 2 or sizes[0] is not None and (
            sizes[0] == 0 or sizes[0] >= 2.0 ** -51) or _pg_whole(a, ("int", "bit", "money")) or _pg_whole(b, ("bit",))
    return sizes[1] is not None and sizes[1] <= 1 or sizes[0] is not None and sizes[0] in (0, 1) \
        or _pg_whole(b, ("bit",))


def pg_underflow_guard(step, rc):
    """The X05 underflow guard of the float step ``step`` on PostgreSQL (``x05_pg_underflow``), or None (no guard: a
    literal operand that keeps the result away from 0, ``_pg_skips``; more than ``PG_UNDERFLOW_LEVELS`` guards
    inside each other, each of which names its operands twice). ``step`` is the node that the guard holds (a copy
    of the user's node)."""
    if _pg_skips(step):
        return None
    level = 1 + max(_pg_underflow_level(step.this), _pg_underflow_level(step.args.get("expression") or exp.Null()))
    if level > PG_UNDERFLOW_LEVELS:
        return None
    a, b = step.this, step.args.get("expression")
    zero, one = _pg_float("0E0"), _pg_float("1E0")
    if isinstance(step, exp.Exp):
        guard = case([(compare(exp.LTE, paren(a.copy()), _pg_float(PG_EXP_ZERO, True)), zero)], step)
    elif isinstance(step, exp.Pow):
        size = fn("GREATEST", fn("LEAST", fn("ABS", b.copy()), _pg_float(PG_POWER_CLAMP)), one)
        times = exp.Mul(this=_ln_abs(a.copy()), expression=exp.Paren(this=exp.Mul(this=fn("SIGN", b.copy()),
                                                                                    expression=size)))
        signed = exp.Mul(this=exp.Pow(this=fn("SIGN", a.copy()), expression=b.copy()), expression=zero)
        guard = case([(compare(exp.LT, times, _pg_float(PG_UNDERFLOW_LN, True)), signed)], step)
    else:
        sizes = (exp.Add if isinstance(step, exp.Mul) else exp.Sub)(this=_ln_abs(a.copy()),
                                                                     expression=_ln_abs(b.copy()))
        factor = case([(compare(exp.LT, sizes, _pg_float(PG_UNDERFLOW_LN, True)), zero)], one)
        guard = type(step)(this=exp.Paren(this=exp.Mul(this=paren(a), expression=factor)), expression=paren(b))
    guard = own(guard, "X05", "float", strict=True)
    guard.meta["tsql_pg_uf"] = level
    return guard


def x05_pg_underflow(node, rc):
    """X05 on PostgreSQL: float8 ``*``, ``/``, POWER and EXP raise 'value out of range: underflow' when the IEEE result
    is 0 although no operand is 0, where SQL Server gives that 0 (1E-300 * 1E-300, 1E-300 / 1E300, EXP(-1000E0),
    POWER(10E0, -400), SQUARE(1E-200), -1E-300 * 1E-300 is -0); a subnormal result is kept on all three. Each such
    float step (not a real one) gets a guard that gives the IEEE zero, else the step itself:

    * ``a * b``, ``a / b``: ``(a * CASE WHEN LN(|a|) +/- LN(|b|) < -745.1332191019417 THEN 0E0 ELSE 1E0 END) * b``
      (``_ln_abs``; the sum of two logarithms is within 2E-13 of the exact value, so the bound is below ln(2^-1075)
      by more than that: the product is then below 2^-1075 and rounds to the zero of its sign; a product within
      5E-13 of 2^-1075 runs as the step, and PostgreSQL raises where it rounds to 0).
    * ``EXP(x)``: 0 for x <= -745.1332191019411 (SQL Server gives 0 there and 4.9E-324 for the next double above
      it, measured; PostgreSQL gave 4.9E-324 for that x and raised for the next one below it).
    * ``POWER(x, y)``: ``POWER(SIGN(x), y) * 0E0`` (the zero of the sign of the result; a negative x with a y that
      is no integer still raises) when ``LN(|x|) * y`` is below the same bound; y is first limited to the sizes 1 to
      1E305, which keeps the product in range and decides nothing else. SQL Server gives 4.9E-324 for 2^-1075 itself
      (POWER(2E0, -1075E0)), PostgreSQL raises: a known difference.

    A step with a literal operand that keeps its result away from 0 has no guard (``_pg_skips``), nor a step whose
    value is new at each evaluation (the guard names each operand twice, as the Oracle exit of ``x05_float_exit``
    does). PostgreSQL plans a constant CASE by its first true condition, so a constant step that underflows is the
    zero of its guard. The new nodes of AVG (``x05_pg_float_avg``) and of the STDEV formula (``_stdev_sums``) get the
    guard where they are made."""
    if not isinstance(node, PG_UNDERFLOW_STEPS) or not _float_step(node, rc) or _real_typed(node):
        return None
    if any(_copy_counts(volatile_counts(node, rc), rc)):
        return None
    return pg_underflow_guard(node.copy(), rc)


def pg_underflow_tree(tree, rc):
    """``tree`` with the guard of ``pg_underflow_guard`` on each float step of PostgreSQL that a rule made in it
    (deepest first)."""
    for node in reversed(list(tree.dfs())):
        if isinstance(node, PG_UNDERFLOW_STEPS) and node.meta_get("tsql_pg_uf") is None \
                and kind(sql_type(node, rc)) == "float" and not _real_typed(node):
            guard = pg_underflow_guard(node.copy(), rc)
            if guard is not None:
                if node is tree:
                    return guard
                node.replace(guard)
    return tree


def x05_pg_float_avg(node, rc):
    """X05 on PostgreSQL:
    PostgreSQL avg(float8) also sums the squares of the values (float8_accum), which overflows for values near 1E200
    although the average is finite: AVG of (1E200, 2E200) raised, SQL Server gives 1.5E200 (and 0 for (1E200,
    -1E200)). SQL Server AVG of a float is SUM / COUNT bit for bit (measured on 6 value sets, also DISTINCT and a
    window ROWS frame; Msg 8115 where the SUM overflows), and so is the PostgreSQL avg (the same sum, divided in C).
    AVG(x) [OVER (..)] of a float is ``CASE WHEN LEAST(ABS(SUM(x)), 1E-300) * 2^538 * 2^537 <= COUNT(x) THEN SUM(x)
    * 0E0 ELSE SUM(x) / COUNT(x) END`` (each with the OVER clause, DISTINCT kept): the float8 division raised its
    underflow where the IEEE quotient is 0 (SQL Server and the native avg give that 0 for an AVG of subnormal
    values). The test is exact: a sum below 1E-300 is k * 2^-1074, the quotient rounds to 0 when 2k <= n, and the
    scaled sum stays below 5E23 (PostgreSQL computes every aggregate of a CASE, so the native avg cannot be a
    branch). Not for a value that is new at each evaluation, nor for a value of a real, int, bit, decimal or money
    source (its squares stay in range). Q18 applies it to each cell of a PostgreSQL PIVOT (``tsql_pivot._pivot_cell``:
    AVG of (1E200, 2E200) in a PIVOT raised the same overflow)."""
    if made(node):
        return None
    avg = _avg_target(node)
    if avg is None or made(avg) or avg.find_ancestor(exp.Pivot) is not None:
        return None
    value = _agg_arg(avg)
    if kind(sql_type(value)) != "float" or _real_typed(_pg_source(value)) \
            or _pg_whole(value, ("int", "bit", "decimal", "money")) or any(_copy_counts(volatile_counts(avg, rc), rc)):
        return None
    window = node if isinstance(node, exp.Window) else None

    def total():
        return in_window(exp.Sum(this=avg.this.copy()), window)

    def count():
        return in_window(exp.Count(this=avg.this.copy()), window)

    scaled = exp.Mul(this=exp.Mul(this=fn("LEAST", fn("ABS", total()), _pg_float("1E-300")),
                                  expression=_pg_float(PG_TWO_538)), expression=_pg_float(PG_TWO_537))
    zero = exp.Mul(this=total(), expression=_pg_float("0E0"))
    return own(case([(compare(exp.LTE, scaled, count()), zero)], exp.Div(this=total(), expression=count())), "X05",
               "float", strict=True)


def x05_int_arith(root, rc):
    """X05: SQL Server
    computes ``+ - *``, unary minus and ABS of int values in their int type (the higher of the two,
    ``_int_step_type``: the minus of a tinyint is a smallint, DAY(d) is an int) and raises Msg 8115 when a step
    leaves its range (``s_int * s_int``, ``2147483647 + 1``, ``-s_int`` and ``ABS(s_int)`` of -2147483648, ``s_si +
    s_si`` past smallint, ``s_ti + s_ti`` past 255, ``s_bi * s_bi``), also in INSERT, UPDATE and VALUES. Oracle
    NUMBER never overflows there and PostgreSQL computes a tinyint in SMALLINT and a COUNT in BIGINT, so both stored or
    showed the value.

    The guard checks the range where an int value leaves the arithmetic: each int expression of the user (a top
    step, whose parent is no int step: an assignment, a projected column, a compare operand, a function argument)
    gets ``CASE WHEN top NOT BETWEEN low AND high THEN <overflow of top> ELSE top END`` in the int type
    of the top, on Oracle for every int type and on PostgreSQL for tinyint (its SMALLINT, INT and BIGINT raise their
    own overflow when the operands have the SQL Server type: ``_pg_int_casts``); the overflow of a NULL is NULL and
    NOT BETWEEN of NULL is unknown, so a NULL operand gives NULL as on SQL Server. The top is named twice, so the SQL
    grows linearly with the steps. An inner step that leaves its
    range while the top comes back into it (``s_int * s_int - s_int * s_int``) is a known difference: SQL Server
    raises Msg 8115 and the target gives the value. A top whose values stay in its type (``_int_step_range`` from
    the ranges of its operands: a constant of integer literals and V01 values, ``YEAR(d) * 100 + MONTH(d)``,
    ``ROW_NUMBER() OVER (..) - 1``, ``LEN(s) + 1`` of a varchar(n)) gets no guard; a constant top outside it gets its
    overflow.

    A top ``/`` or ``%`` is guarded too. Not guarded: a GROUP BY key (Oracle
    needs the select items built from the bare key: a guarded key gives ORA-00979 for ``SELECT s_si + s_si + 1 ..
    GROUP BY s_si + s_si``, measured on XE), a step inside a select item that is such a key (``_inside_group_key``), a
    part of DDL that is no value (``_value_roots``), an expression that holds a value that is new at each evaluation
    (RAND, NEWID; NEXT VALUE FOR on PostgreSQL), whose copies would differ, and a top that the V01 range guard of a
    variable already checks in its type (``_v01_guard_range``)."""
    tops, keys = [], []
    grouped = {id(n) for group in root.find_all(exp.Group) for n in group.walk()}
    for node in [n for scope in _value_roots(root) for n in scope.find_all(*INT_ARITH_CLASSES)]:
        if _int_arith_type(node, rc) is None:
            continue
        parent = node.parent
        while isinstance(parent, exp.Paren):
            parent = parent.parent
        if parent is None or _int_arith_type(parent, rc) is None:
            (keys if id(node) in grouped else tops).append(node)
    changed, widths = False, PgWidths()
    if rc.postgres:
        for top in sorted(tops + keys, key=node_depth, reverse=True):
            changed = _pg_int_casts(_int_arith_steps(top, rc), widths, rc) or changed
    for top in tops:
        steps = _int_arith_steps(top, rc)
        _, itype, bounds = steps[-1]
        if rc.postgres and itype not in (T.TINYINT, T.UTINYINT):
            continue
        low, high = INT_RANGES[itype]
        guarded = _v01_guard_range(top)
        if (bounds is not None and low <= bounds[0] <= bounds[1] <= high) \
                or (guarded is not None and low <= guarded[0] <= guarded[1] <= high) or _inside_group_key(top):
            continue
        if any(_copy_counts(volatile_counts(top, rc), rc)):
            continue
        _guard_step(top, low, high, rc, POSTGRES_INT[itype])
        changed = True
    if changed:
        rc.applied("X05")
    return None


def _inside_group_key(top):
    """True when ``top`` is a part of a GROUP BY key of its SELECT, or of an expression of the SELECT that is such a
    key: the targets take that expression only when it is written as the key is."""
    select, path = top, []
    while select is not None and not isinstance(select, exp.Select):
        path.append(select)
        select = select.parent
    group = select.args.get("group") if select is not None else None
    keys = [key for key, _ in tsql_binding.group_items(group)] if group is not None else []
    return bool(keys) and (path[-1] is group or any(_same_key(part, keys) is not None for part in path[1:]))


def _guard_step(top, low, high, rc, pg_type):
    whens = [(exp.Not(this=exp.Between(this=top.copy(), low=num(low), high=num(high))),
              raise_overflow(top.copy(), rc, pg_type))]
    tsql = sql_type(top, rc).sql(dialect="tsql")
    wrap_in_place(top, lambda value: own(case(whens, value), "X05", tsql, strict=True))


MONEY_STEPS = (exp.Add, exp.Sub, exp.Mul, exp.Div)
MONEY_UNIT = Decimal("0.0001")


def _money_step_type(node, rc):
    dtype = sql_type(node, rc) if _user_step(node, MONEY_STEPS) else None
    return dtype.this if dtype is not None and dtype.this in MONEY_RANGES else None


def _money_leaf_range(node, step_type, rc):
    if isinstance(node, exp.Null):
        return Decimal(0), Decimal(0)
    low, high = MONEY_RANGES[step_type]
    dtype = sql_type(node, rc)
    inner, to = cast_parts(node)[:2]
    value = number_value(inner if to is not None and kind(to) == "money" else node)
    if value is not None:
        return value.quantize(MONEY_UNIT, ROUND_HALF_UP), value.quantize(MONEY_UNIT, ROUND_HALF_UP)
    bounds = MONEY_RANGES[dtype.this] if kind(dtype) == "money" else _int_leaf_range(node, rc)
    return (low, high) if bounds is None else (max(low, Decimal(bounds[0])), min(high, Decimal(bounds[1])))


def _money_quotient_bounds(a, b, unit):
    a = max(a[0], -MONEY_RANGES[T.MONEY][1]), a[1]
    parts = [part for part in ((max(b[0], unit), b[1]), (b[0], min(b[1], -unit))) if part[0] <= part[1]]
    quotients = [x / y for x in a for part in parts for y in part] or [Decimal(0)]
    return min(quotients), max(quotients)


def _whole_money_units(low, high):
    exact = Context(prec=max(low.adjusted(), high.adjusted(), 0) + 6)
    return low.quantize(MONEY_UNIT, ROUND_FLOOR, exact), high.quantize(MONEY_UNIT, ROUND_CEILING, exact)


def _money_range(top, step_type, rc):
    ranges, stack = {}, [(top, False)]
    while stack:
        node, done = stack.pop()
        operands = _int_operands(node)
        if not done:
            stack.append((node, True))
            stack += [(child, False) for child in operands if _money_step_type(child, rc) == step_type]
            continue
        a, b = (ranges.get(id(child)) or _money_leaf_range(child, step_type, rc) for child in operands)
        if isinstance(node, exp.Div):
            whole = kind(sql_type(operands[1], rc)) in ("int", "bit")
            low, high = _money_quotient_bounds(a, b, Decimal(1) if whole else MONEY_UNIT)
        else:
            low, high = _step_bounds(node, a, b)
        ranges[id(node)] = _whole_money_units(low, high)
    return ranges[id(top)]


def x05_money_arith(root, rc):
    """X05: SQL Server computes + - * / of money and int values in money, of smallmoney and int values in smallmoney,
    and raises Msg 8115 past the range of that type (measured on SQL Server 2022: money + money, money * 2,
    smallmoney + smallmoney, smallmoney * 2). The targets compute in NUMBER and NUMERIC and gave the value. The top of
    each chain of steps of one type gets the range guard of ``x05_int_arith``, when the ranges of the operands
    (``_money_range``) can leave the type and no range guard of a variable (``_v01_guard_range``) checks it. Known
    differences: an inner step that leaves the range while the top comes back into it, a GROUP BY key, and the lowest
    value of the type under a minus or divided by -1."""
    changed = False
    tops = [node for scope in _value_roots(root) for node in scope.find_all(*MONEY_STEPS)
            if _money_step_type(node, rc) is not None]
    for top in tops:
        step_type, parent = _money_step_type(top, rc), top.parent
        while isinstance(parent, exp.Paren):
            parent = parent.parent
        if _money_step_type(parent, rc) == step_type:
            continue
        low, high = MONEY_RANGES[step_type]
        bounds, guarded = _money_range(top, step_type, rc), _v01_guard_range(top)
        if low <= bounds[0] <= bounds[1] <= high or _inside_group_key(top) \
                or (guarded is not None and low - MONEY_UNIT < guarded[0] <= guarded[1] < high + MONEY_UNIT) \
                or any(_copy_counts(volatile_counts(top, rc), rc)):
            continue
        _guard_step(top, low, high, rc, "NUMERIC")
        changed = True
    if changed:
        rc.applied("X05")
    return None


TYPED_CALLS = ("CAST", "TRY_CAST", "PARSE", "TRY_PARSE")
STATEMENT_TOKENS = (TokenType.SEMICOLON, TokenType.SELECT, TokenType.SET, TokenType.INSERT, TokenType.UPDATE,
                    TokenType.DELETE, TokenType.MERGE, TokenType.WITH)


def x05_prepass_real(text, tokens, rc):
    """X05 pre-pass: SQLGlot reads the T-SQL types ``real`` and ``float`` as one type (FLOAT), but ``real`` is
    ``float(24)``, 4 bytes (CAST('1.23456789' AS real) is 1.23456788 on SQL Server 2022): ``CAST(x AS real)``,
    ``TRY_CAST``, ``PARSE`` and ``TRY_PARSE(x AS real)``, ``CONVERT(real, x)`` and ``TRY_CONVERT(real, x)`` are written
    ``float(24)``, which X05 gives TO_BINARY_FLOAT / REAL; so is the type of a variable in a DECLARE (``SELECT @r AS
    real`` names a column)."""
    edits = []
    declared = _declare_tokens(tokens)
    for i, tok in enumerate(tokens):
        if tok.token_type != TokenType.FLOAT or (tok.text or "").upper() != "REAL" or i < 2:
            continue
        before = tokens[i - 1]
        if before.token_type == TokenType.L_PAREN:
            ok = (tokens[i - 2].text or "").upper() in ("CONVERT", "TRY_CONVERT")
        elif i in declared and _variable_before(tokens, i - 2 if before.token_type == TokenType.ALIAS else i - 1):
            ok = True
        elif before.token_type == TokenType.ALIAS:
            depth, ok = 0, False
            for j in range(i - 1, -1, -1):
                if tokens[j].token_type == TokenType.R_PAREN:
                    depth += 1
                elif tokens[j].token_type == TokenType.L_PAREN:
                    if depth == 0:
                        ok = j > 0 and (tokens[j - 1].text or "").upper() in TYPED_CALLS
                        break
                    depth -= 1
        else:
            ok = False
        if not ok:
            continue
        edits.append((tok.start, tok.end + 1, "float(24)"))
    return edits


def _declare_tokens(tokens):
    out, inside, depth = set(), False, 0
    for i, tok in enumerate(tokens):
        if tok.token_type == TokenType.L_PAREN:
            depth += 1
        elif tok.token_type == TokenType.R_PAREN:
            depth -= 1
        elif depth == 0 and tok.token_type in STATEMENT_TOKENS:
            inside = False
        elif depth == 0 and tok.token_type == TokenType.DECLARE:
            inside = True
        if inside and depth == 0:
            out.add(i)
    return out


def _variable_before(tokens, i):
    """True when the token ``i`` ends a variable name (``@`` then a name)."""
    return i >= 1 and tokens[i].token_type == TokenType.VAR and tokens[i - 1].token_type == TokenType.PARAMETER


REAL_NUMBER_KINDS = EXACT_KINDS


def _real_value(node):
    """True for the folded value of a real variable (V01 marks it ``tsql_v01_real``, also its PostgreSQL CAST), through
    parentheses, a minus and a CAST to real. An explicit CAST or CONVERT to float(53) or to a wider type ends it."""
    while isinstance(node, (exp.Paren, exp.Cast, exp.Neg)) and not node.meta_get("tsql_v01_real"):
        if isinstance(node, exp.Cast) and not _real_typed(node):
            return False
        node = node.this
    return bool(node.meta_get("tsql_v01_real"))


def x05_real_operands(node, rc):
    """X05: SQL Server converts the int,
    decimal, money or bit operand of an operator or compare with a real value to real and computes in real
    (CAST(16777216 AS real) + 1 is 16777216, real 0.1 + 1 is 1.100000023841858, e_real = 0.1 holds for the real 0.1).
    PostgreSQL resolved real + integer and real = numeric to the double precision operator (float48pl, float48eq):
    16777217, 1.1000000014901161 and a missing row. The other operand gets ``CAST(x AS REAL)``, so PostgreSQL computes
    in real (float4pl; rounding the binary64 result of + - * / of two binary32 values to binary32 is binary32
    arithmetic). A float(53) operand makes the operator a float one (both targets widen the real). A SET item of
    UPDATE or MERGE is no compare. The operand of a subquery (IN, ANY, SOME, ALL) is its one output value
    (``_subquery_operand``): the quantified node itself is no value (measured: ``e_real >= ALL (SELECT
    CAST('17' AS smallint))`` was written ``CAST(CAST(ALL (..) AS INT) AS REAL)``, a PostgreSQL syntax error). A
    subquery whose DISTINCT comes before a row limit is refused:
    SQL Server converts its output after the row operations. NULLIF and a simple CASE are = compares
    (``_real_nullif``, ``_real_case``)."""
    if made(node) or is_assignment(node):
        return None
    if isinstance(node, exp.Nullif):
        return _real_nullif(node, rc)
    if isinstance(node, exp.Case):
        return _real_case(node, rc)
    query = None
    if isinstance(node, exp.In):
        operands = [node.this] + list(node.expressions)
        if node.args.get("query") is not None:
            query = node.args["query"]
            operands.append(_subquery_operand(query, rc))
    elif isinstance(node, exp.Between):
        operands = [node.this, node.args.get("low"), node.args.get("high")]
    else:
        operands = [node.this, node.expression]
        if isinstance(node.expression, (exp.Any, exp.All)):
            query = tsql_edges._quantified(node.expression)
            operands[1] = _subquery_operand(node.expression, rc)
    types = [sql_type(o) if o is not None and o is not False else None for o in operands]
    if not any(is_real(t) for t in types):
        return None
    if any(kind(t) == "float" and not is_real(t) for t in types):
        return None
    if any(o is False for o in operands):
        rc.refuse("R25", node=node, detail="a real compared with a subquery that has no one output value: SQL Server "
                  "converts the output to real, and this form has no translation")
        return None
    bound = tsql_edges.row_bound(query, order=False) if query is not None else None
    if bound is not None and not is_real(types[-1]) and kind(types[-1]) in REAL_NUMBER_KINDS:
        rc.refuse("R25", node=node, detail=tsql_edges.ROW_BOUND % (tsql_edges.quantifier(node), bound))
        return None
    changed = False
    for operand, dtype in zip(operands, types):
        if operand is None or isinstance(operand, exp.Null) or is_real(dtype):
            continue
        if kind(dtype) not in REAL_NUMBER_KINDS:
            continue
        wrap_in_place(operand, _pg_real)
        changed = True
    if changed:
        rc.applied("X05")
    return None


def _pg_real(value):
    return own(exp.Cast(this=value, to=exp.DataType.build("REAL", dialect="postgres")), "X05", "real", strict=True)


def _exact_and_real(a, b):
    return kind(sql_type(a)) in EXACT_KINDS and is_real(sql_type(b))


def _real_nullif(node, rc):
    """NULLIF(a, b) of a real and an exact number: b as a real, or for an exact a, whose value the result keeps, ``CASE
    WHEN CAST(a AS REAL) = b THEN NULL ELSE a END`` (a value of a that is new at each evaluation is R25)."""
    a, b = node.this, node.expression
    if _exact_and_real(b, a):
        wrap_in_place(b, _pg_real)
        rc.applied("X05")
        return None
    if not _exact_and_real(a, b):
        return None
    if any(_copy_counts(volatile_counts(a, rc), rc)):
        rc.refuse("R25", node=node, detail="NULLIF of a value that is new at each evaluation and a real")
        return None
    new = case([(compare(exp.EQ, _pg_real(a.copy()), b.copy()), exp.Null())], a.copy())
    return own(new, "X05", sql_type(node), strict=False)


def _real_case(node, rc):
    """A simple CASE compares its subject with each WHEN value on its own: an exact WHEN of a real subject as a real; an
    exact subject as a real when every WHEN is a real (R25 beside another WHEN, which compares in another type)."""
    subject = node.this
    if subject is None:
        return None
    whens = [branch.this for branch in node.args.get("ifs") or () if not isinstance(branch.this, exp.Null)]
    exact = [w for w in whens if _exact_and_real(w, subject)]
    for when in exact:
        wrap_in_place(when, _pg_real)
    reals = [w for w in whens if _exact_and_real(subject, w)]
    if reals and len(reals) < len(whens):
        rc.refuse("R25", node=node, detail="a simple CASE that compares a value with a real and with a value of "
                                           "another type (write a searched CASE)")
        return None
    if reals:
        wrap_in_place(subject, _pg_real)
    if exact or reals:
        rc.applied("X05")
    return None


def _subquery_operand(node, rc):
    """The one output value of the subquery of IN, ANY, SOME or ALL (``node``) as an operand of X05, or False when the
    subquery has no one output value (X05 refuses it, R25, when the compare has a real)."""
    query = tsql_edges._quantified(node) if isinstance(node, (exp.Any, exp.All)) else node
    value = tsql_edges.subquery_output(query)
    return False if value is None else value


def _real_double(value, rc):
    """The double of the real ``value`` in its place: Oracle ``TO_BINARY_DOUBLE(x)``, PostgreSQL ``CAST(x AS DOUBLE
    PRECISION)`` (exact: every binary32 value is a binary64 value)."""
    if rc.oracle:
        wrap_in_place(value, lambda v: own(fn("TO_BINARY_DOUBLE", v), "X05", "float", strict=True))
    else:
        wrap_in_place(value, lambda v: own(exp.Cast(this=v, to=exp.DataType.build("DOUBLE PRECISION",
                                                                                     dialect="postgres")),
                                           "X05", "float", strict=True))


def x05_real_aggregate(node, rc):
    """X05: SUM, AVG,
    STDEV, STDEVP, VAR and VARP of real return float on SQL Server 2022 and add the binary64 values (SUM of the
    reals 1.5, 0.1 and 2.5 is 4.100000001490116); Oracle summed BINARY_FLOAT (4.099999904632568) and PostgreSQL
    sum(real) is real. The argument is the double of the real value: Oracle ``TO_BINARY_DOUBLE(x)``, PostgreSQL
    ``CAST(x AS DOUBLE PRECISION)``."""
    if made(node):
        return None
    if isinstance(node, exp.Anonymous):
        if node.meta_get("tsql") not in STDEV_NAMES or not node.expressions:
            return None
        value = node.expressions[0]
    else:
        value = node.this
    if isinstance(value, exp.Distinct):
        if len(value.expressions) != 1:
            return None
        value = value.expressions[0]
    if value is None or not _real_typed(value):
        return None
    _real_double(value, rc)
    rc.applied("X05")
    return None


REAL_FUNCTION_SKIP = CASTS + (exp.AggFunc, exp.Coalesce, exp.Case, exp.If, exp.Nullif, exp.Greatest, exp.Least,
                              exp.Window, exp.Anonymous)


def _function_values(node):
    for value in node.args.values():
        for item in (value if isinstance(value, list) else [value]):
            if isinstance(item, exp.Expression):
                yield item


def x05_real_function(node, rc):
    """X05:
    a scalar function whose T-SQL result type is float takes the double of its real argument. SQL Server returns
    float for ABS, ROUND, CEILING, FLOOR, SIGN, DEGREES, RADIANS and POWER of a real (``function_result_type``) and
    for SQRT, SQUARE, EXP, LOG, LOG10 and the trigonometric functions, and computes them in binary64: DECLARE @r real =
    16777216; SELECT ABS(@r) + CAST(1 AS real) is 16777217, SQRT(@r) of 2 is 1.4142135623730951. Native ABS,
    CEILING, FLOOR, ROUND, SIGN of a REAL or a BINARY_FLOAT keep binary32 (16777216; Oracle SQRT, EXP, LN and the
    trigonometric functions of a BINARY_FLOAT too). The real argument becomes ``_real_double``. Not for a CAST, a
    conditional, an aggregate (``x05_real_aggregate``) or a window."""
    if made(node) or isinstance(node, REAL_FUNCTION_SKIP):
        return None
    result = sql_type(node)
    if kind(result) != "float" or is_real(result):
        return None
    reals = [value for value in _function_values(node) if _real_typed(value)]
    for value in reals:
        _real_double(value, rc)
    if reals:
        rc.applied("X05")
    return None
