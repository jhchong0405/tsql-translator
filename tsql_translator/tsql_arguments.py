from decimal import ROUND_DOWN

from sqlglot import exp

from . import tsql_edges
from . import tsql_facts
from .tsql_assign import derived_items
from .tsql_base import FROM_PARTS, T, build_type, in_int_range, user_function
from .tsql_casts import _final_source, final_family
from .tsql_nodes import (_bare, case, compare, fn, is_choose, is_null, made, null_constant, null_literal, num,
                         number_value, own, paren, wrap_in_place)
from .tsql_numbers import _pg_late_zero, raise_overflow
from .tsql_types import _precedence_type, bit_boolean, is_square, kind, kind_of, max_input, sql_type
from .tsql_volatile import volatile_counts

INT_PARAMETERS = {
    exp.Left: ("expression",), exp.Right: ("expression",), exp.Space: ("this",), exp.Repeat: ("times",),
    exp.Round: ("decimals", "truncate"),
    exp.Stuff: ("start", "length"), exp.StrPosition: ("position",), exp.DateAdd: ("expression",),
    exp.Substring: ("start", "length"),
    **{call: parts.fields for call, parts in FROM_PARTS.items() if not isinstance(call, str)},
}
ANONYMOUS_FLOAT_PARAMETERS = {"LOG10": (0,)}
ANONYMOUS_INT_PARAMETERS = {"NCHAR": (0,), "CHOOSE": (0,),
                            **{call: tuple(range(len(parts.fields))) for call, parts in FROM_PARTS.items()
                               if isinstance(call, str)}}
INT_PARAMETER_KINDS = ("bit", "float", "decimal", "money")
NUMBER_FUNCTIONS = (exp.Round, exp.Ceil, exp.Floor, exp.Abs, exp.Sign)
TSQL_FUNCTION_NAMES = {exp.Repeat: "REPLICATE", exp.StrPosition: "CHARINDEX", exp.Chr: "CHAR", exp.Ceil: "CEILING",
                       exp.Pow: "POWER", exp.DateFromParts: "DATEFROMPARTS",
                       exp.TimestampFromParts: "DATETIMEFROMPARTS"}


TEXT_INT_FUNCTIONS = frozenset({"LEFT", "RIGHT", "SPACE", "REPLICATE", "CHAR", "NCHAR", "CHOOSE", "LAG", "LEAD",
                                "DATEFROMPARTS", "DATETIMEFROMPARTS", "TIMEFROMPARTS", "DATETIME2FROMPARTS",
                                "SMALLDATETIMEFROMPARTS", "DATETIMEOFFSETFROMPARTS"})


def _function_name(node):
    if isinstance(node, exp.Anonymous):
        return (node.name or "").upper()
    return TSQL_FUNCTION_NAMES.get(type(node), type(node).__name__.upper())


def _text_argument_error(arg, name, rc):
    """Msg 8116: an int parameter outside ``TEXT_INT_FUNCTIONS`` takes no text (measured for the start of SUBSTRING,
    STUFF and CHARINDEX and the digits of ROUND; DATEADD: ``tsql_dates``). The targets convert the text."""
    rc.refuse("R25", node=arg, detail="a text argument of %s, where SQL Server takes a number only (Msg 8116): CAST it "
                                      "to %s" % (_function_name(arg.parent), name))


def _int_parameter_args(root, rc):
    """(argument, "int" | "bigint") of each int parameter and of the bigint offset of LAG and LEAD, in one walk; the
    constant offset is settled first (``_lag_constant_offset``), and one that it wrote or refused is left out."""
    for node in root.find_all(*INT_PARAMETERS, *BIGINT_PARAMETERS, exp.Chr, exp.Anonymous):
        if made(node) or user_function(node):
            continue
        if isinstance(node, exp.Chr):
            if node.expressions:
                yield node.expressions[0], "int"
        elif isinstance(node, exp.Anonymous):
            for position in ANONYMOUS_INT_PARAMETERS.get((node.name or "").upper(), ()):
                if position < len(node.expressions):
                    yield node.expressions[position], "int"
        elif type(node) in BIGINT_PARAMETERS:
            offset = _lag_constant_offset(node, rc)
            if offset is not None:
                yield offset, "bigint"
        else:
            name = "bigint" if max_input(node) else "int"
            for slot in INT_PARAMETERS[type(node)]:
                arg = node.args.get(slot)
                if isinstance(arg, exp.Expression) and not (isinstance(node, exp.DateAdd) and _outside_int(arg)):
                    yield arg, name


def _outside_int(node):
    """True for a number literal outside the int range after the truncation of its fraction: the D rules refuse such
    a DATEADD or EOMONTH count (``tsql_date_math._int_count``, Msg 8115 or 232)."""
    value = number_value(node)
    return value is not None and not in_int_range(value)


FLOAT_PARAMETERS = (exp.Sqrt, exp.Exp, exp.Ln, exp.Sin, exp.Cos, exp.Tan, exp.Asin, exp.Acos, exp.Atan, exp.Atan2,
                    exp.Cot)
FLOAT_PARAMETER_KINDS = ("bit", "int", "decimal", "money", "text")
SQUARE_PARAMETER_KINDS = ("int", "decimal", "money", "text")
POWER_PARAMETER_KINDS = ("text",)


def _float_parameter_args(root):
    """(argument, the kinds that convert to float) of each float parameter. SQUARE takes a float (a bit of it is
    ``x20_bit_function``'s); POWER computes a number x in the type of x (``x20_power``), and so do
    ``NUMBER_FUNCTIONS``, so only a text x converts. The exponent of POWER keeps a number type too, and a text exponent
    is a float (POWER(2, '3') is 8, measured)."""
    for node in root.find_all(*FLOAT_PARAMETERS, *NUMBER_FUNCTIONS, exp.Log, exp.Pow, exp.Anonymous):
        if made(node) or user_function(node):
            continue
        if isinstance(node, exp.Anonymous):
            for position in ANONYMOUS_FLOAT_PARAMETERS.get((node.name or "").upper(), ()):
                if position < len(node.expressions):
                    yield node.expressions[position], FLOAT_PARAMETER_KINDS
            continue
        if isinstance(node, (exp.Pow,) + NUMBER_FUNCTIONS):
            yield node.this, SQUARE_PARAMETER_KINDS if isinstance(node, exp.Pow) and is_square(node) \
                else POWER_PARAMETER_KINDS
            if isinstance(node, exp.Pow):
                yield node.expression, POWER_PARAMETER_KINDS
            continue
        for slot in ("this", "expression"):
            arg = node.args.get(slot)
            if isinstance(arg, exp.Expression):
                yield arg, FLOAT_PARAMETER_KINDS


BIGINT_PARAMETERS = {exp.Lag: ("offset",), exp.Lead: ("offset",)}
BIGINT_MAX = 9223372036854775807
PG_LAG_OFFSET_MAX = 2147483647


def _lag_constant_offset(node, rc):
    """The constant offset of LAG and LEAD: SQL Server converts it to bigint (LAG(x, 3000000000), 3000000000.0 and 3E9 give
    NULL on every row; 2.7 and 2.7E0 are 2, -0.5 is 0), raises Msg 8730 for a negative offset (-1, -2.5), Msg 8115
    past the bigint range (1E19, 9223372036854775808) and Msg 8115 for LEAD when the row position plus the offset
    passes the bigint range (LEAD(x, 9223372036854775800) on 16 rows; 9223372036854775790 gives NULL), and gives
    the default for a NULL offset (LAG(x, NULL, 5) is 5). A negative or too large constant, and a LEAD offset within
    2147483647 of the bigint maximum, is refused (R25; Oracle raised ORA-01428, PostgreSQL read LAG(x, -1) as LEAD(x,
    1)). PostgreSQL has only lag(x, integer) and gives NULL for a NULL offset: an offset past 2147483647 rows gives
    the same NULL or default, so PostgreSQL gets the int literal of the truncated offset, at most 2147483647, and
    2147483647 for a NULL offset. IGNORE NULLS gets that literal on both targets. Returns the offset that the bigint
    conversion reads, or None (written, refused or NULL)."""
    offset = node.args.get("offset")
    if not isinstance(offset, exp.Expression):
        return None
    if null_constant(offset):
        if rc.postgres:
            node.set("offset", own(num(PG_LAG_OFFSET_MAX), "X13"))
        return None
    number = number_value(offset)
    if number is None:
        return offset
    whole = _bigint_constant(offset)
    name = type(node).__name__.upper()
    if whole is None:
        rc.refuse("R25", node=node, detail="the offset %s of %s raises Msg 8115 on SQL Server (the conversion of "
                  "the offset to bigint)" % (offset.sql(dialect="tsql"), name))
        return None
    if whole < 0:
        rc.refuse("R25", node=node, detail="the offset %s of %s raises Msg 8730 on SQL Server (an offset cannot be "
                  "negative)" % (offset.sql(dialect="tsql"), name))
        return None
    if whole > BIGINT_MAX or (isinstance(node, exp.Lead) and whole > BIGINT_MAX - PG_LAG_OFFSET_MAX):
        rc.refuse("R25", node=node, detail="the offset %s of %s raises Msg 8115 on SQL Server (the offset and the "
                  "row position are bigint values)" % (offset.sql(dialect="tsql"), name))
        return None
    if (rc.postgres or isinstance(node.parent, exp.IgnoreNulls)) and (
            whole > PG_LAG_OFFSET_MAX or kind_of(_bare(offset)) != "int" or number != whole):
        node.set("offset", own(num(min(whole, PG_LAG_OFFSET_MAX)), "X13"))
        return None
    return offset


def _bigint_constant(literal):
    """The bigint that SQL Server converts the number literal ``literal`` to (also -n and (n)): its source value
    first, then the
    conversion of its family (``tsql_facts.convert``: a float or decimal truncates, money rounds); None when the
    conversion raises."""
    family = final_family(sql_type(_bare(literal)))
    exact = _final_source(literal, family)
    if exact is None:
        number = number_value(literal)
        return int(number.to_integral_value(rounding=ROUND_DOWN))
    converted = tsql_facts.convert("bigint", family, exact)
    return None if converted is None or isinstance(converted, tsql_facts.Raise) else int(converted)


def _plain_offset(offset):
    """True for an offset that PostgreSQL takes as it is: an integer literal from 0 to 2147483647."""
    number = number_value(offset)
    return number is not None and number == number.to_integral_value() and 0 <= number <= PG_LAG_OFFSET_MAX


def x13_lag_offset(node, rc):
    """X13 (PostgreSQL): an offset of LAG and LEAD that is no constant (``_lag_constant_offset`` wrote each
    constant) becomes ``CAST(CASE WHEN o < 0 THEN <raise> WHEN o IS NULL OR o > 2147483647 THEN 2147483647 ELSE o
    END AS INT)``: PostgreSQL has only lag(x, integer) (a bigint offset raised UndefinedFunction), SQL Server takes
    a bigint offset, gives the default for a NULL offset (measured: LAG(id, e_int, -7) with a NULL e_int is -7, as
    on Oracle; PostgreSQL gave NULL) and raises Msg 8730 for a negative one, which PostgreSQL read as the other
    direction (LAG(id, e_int) with -1). The raise is ``LN(0)`` (invalid argument, as Oracle's ORA-01428 for a
    negative offset). A LEAD offset within 2147483647 of the bigint maximum raises an overflow, as SQL Server raises
    Msg 8115 when the row position plus the offset passes the bigint range (a table of fewer rows than the rest
    returns the default there: loud, never silent). A random or sequence value in the offset is refused (the CASE
    names it up to five times)."""
    offset = node.args.get("offset")
    if made(node) or not isinstance(offset, exp.Expression) or _plain_offset(offset):
        return None
    if any(volatile_counts(offset, rc)):
        rc.refuse("R25", node=node, detail="the offset of %s holds a random or sequence value, which this translation "
                  "writes up to five times" % type(node).__name__.upper())
        return None
    pg_int = exp.DataType.build("INT", dialect="postgres")
    raised = own(exp.Cast(this=fn("LN", _pg_late_zero()), to=pg_int.copy()), "X13", "int")
    beyond = exp.or_(is_null(paren(offset.copy())), compare(exp.GT, paren(offset.copy()), num(PG_LAG_OFFSET_MAX)))
    whens = [(own(compare(exp.LT, paren(offset.copy()), num(0)), "X13"), raised)]
    if isinstance(node, exp.Lead):
        whens.append((own(compare(exp.GT, paren(offset.copy()), num(BIGINT_MAX - PG_LAG_OFFSET_MAX)), "X13"),
                      raise_overflow(offset.copy(), rc)))
    guarded = case(whens + [(own(beyond, "X13"), num(PG_LAG_OFFSET_MAX))], offset)
    holder = exp.Null()
    node.set("offset", holder)
    holder.replace(own(exp.Cast(this=guarded, to=pg_int), "X13", "int"))
    rc.applied("X13")
    return None


PG_BIGINT_RESULTS = (exp.Count, exp.Sum)


def _pg_bigint(value, rc):
    """True for a value that is int on SQL Server and bigint on PostgreSQL: it holds a COUNT or a SUM, also through a
    column of a derived table or a CTE. An output of a derived source is read one time, however many branches name
    it."""
    pending, seen = [value], {}
    while pending:
        for node in pending.pop().walk(prune=lambda n: isinstance(n, (exp.Cast, exp.Predicate))):
            if isinstance(node, PG_BIGINT_RESULTS):
                return True
            for item in derived_items(node, rc) if isinstance(node, exp.Column) else ():
                if id(item) not in seen:
                    seen[id(item)] = item
                    pending.append(item)
    return False


def _bigint_argument(arg, rc):
    """True for an int-kind argument that the target holds as bigint. DATEADD and CHOOSE take a bigint on
    PostgreSQL."""
    if getattr(sql_type(_bare(arg)), "this", None) == T.BIGINT:
        return True
    node = arg.parent
    takes = isinstance(node, exp.DateAdd) or isinstance(node, exp.Anonymous) and (node.name or "").upper() == "CHOOSE"
    return rc.postgres and not takes and _pg_bigint(arg, rc)


def int_parameter_casts(root, rc):
    """SQL Server converts a bit, float, real, decimal or money value of an int parameter to int, as
    ``CAST(x AS int)`` does (truncation of a float or decimal, rounding of money, Msg 8115 outside the range):
    the count of LEFT, RIGHT, SPACE and REPLICATE, CHAR and NCHAR, the digits and the
    function of ROUND, each part of the FROMPARTS functions (DATEFROMPARTS(2020.7E0, 1, 1) is 2020-01-01, measured;
    Oracle rounded the part in TO_CHAR and gave 2021-01-01), the decimal start and length of STUFF and the decimal
    start of CHARINDEX, the start and length of SUBSTRING, the count of DATEADD and the month count of EOMONTH, also a
    bigint one (DATEADD(nanosecond, 250E0, ..) adds 3 ticks, DATEADD(day, CAST(1.5 AS money), ..) 2 days, a bigint
    count past the int range raises Msg 8115; a literal count past the range keeps the static refusal of the D rules,
    ``_outside_int``) (the kinds that SQL Server rejects there are refused by ``static_type_errors``). PostgreSQL
    has no float or numeric form of these functions (left(text, double precision) does not exist) and no bigint form
    (REPLICATE('*', COUNT(*)): ``_bigint_argument``). Each such argument
    gets ``CAST(x AS int)`` of the edge pass (context "argument", the CAST entry of the table), which the conversion
    owner lowers. The functions of a float argument (SQRT, EXP, LOG, the trigonometric functions, ATN2, COT; rows FX-11,
    MX-01, bitform-04, missed-01) take the float of a bit, int, decimal, money or text value the same way, and so do
    SQUARE, a text x of POWER, ROUND, CEILING, FLOOR, ABS and SIGN and a text exponent of POWER
    (``_float_parameter_args``): SQL Server computes
    them in binary64 (EXP(300) is 1.9424263952412558E130, EXP(CAST(710 AS decimal(12,2))) raises Msg 8115; Oracle NUMBER
    raised ORA-01426, PostgreSQL numeric gave a value and other last digits, and PostgreSQL had no form for a boolean).
    A text argument of the functions of ``TEXT_INT_FUNCTIONS`` converts the same way; SQL Server raises Msg 8116 for a
    text argument of another int parameter (``_text_argument_error``).
    The offset of LAG and LEAD is a bigint parameter:
    it gets ``CAST(x AS bigint)``, and its constants and the PostgreSQL int offset are ``_lag_constant_offset`` and
    ``x13_lag_offset``."""
    changed = False
    targets = {"int": build_type("int"), "bigint": build_type("bigint")}
    for arg, name in list(_int_parameter_args(root, rc)):
        if arg.parent is None or null_literal(arg):
            continue
        bare = _bare(arg)
        k = kind_of(bare)
        converts = k == "text" and _function_name(arg.parent) in TEXT_INT_FUNCTIONS
        if k == "text" and not converts and not isinstance(arg.parent, exp.DateAdd):
            _text_argument_error(arg, name, rc)
        if not converts and k not in INT_PARAMETER_KINDS and not (name == "int" and k == "int" and _bigint_argument(arg, rc)):
            continue
        wrap_in_place(arg, lambda v, t=targets[name]: tsql_edges.implicit_cast(v, t, "argument"))
        changed = True
    target = build_type("float")
    for arg, kinds in list(_float_parameter_args(root)):
        if arg.parent is None or kind_of(_bare(arg)) not in kinds or null_literal(arg):
            continue
        wrap_in_place(arg, lambda v: tsql_edges.implicit_cast(v, target, "argument"))
        changed = True
    return changed


def x12_isnull(node, rc):
    """X12: ISNULL(a, b) returns the type of a (SQLGlot writes COALESCE, the wider type). The edge pass
    converts b to the type of a; ``TO_FIRST`` and ``_value_for_type``, a second owner, went. On PostgreSQL a bit a
    that is an
    INT there (a bit variable, not a boolean: ``bit_boolean``) takes a boolean b as 1 / 0 (X16)."""
    if made(node) or not node.args.get("is_null") or len(node.expressions) != 1 or not rc.postgres:
        return None
    first, second = node.this, node.expressions[0]
    if kind(sql_type(first)) != "bit" or bit_boolean(first, rc):
        return None
    if isinstance(second, exp.Boolean) or (kind(sql_type(second)) == "bit" and bit_boolean(second, rc)):
        _bit_as_int(second)
        rc.applied("X16")
    return None


def _bit_as_int(value):
    """The PostgreSQL boolean ``value`` (a bit conversion of X12 / X16) as the integer 1 / 0 in its place."""
    if isinstance(value, exp.Boolean):
        value.replace(own(num(1 if value.this else 0), "X16", "bit"))
    else:
        wrap_in_place(value, lambda v: own(exp.Cast(this=v, to=exp.DataType.build("INTEGER", dialect="postgres")),
                                           "X16", "bit", strict=True))


PLAIN_DEFAULTS = (exp.Literal, exp.Null, exp.Boolean, exp.Column, exp.Parameter, exp.Var, exp.National)


def _plain_default(value):
    """True for a default of LAG / LEAD that cannot raise: a literal, NULL, a column or a variable (also negative,
    in parentheses, or a typed NULL)."""
    while isinstance(value, (exp.Paren, exp.Neg)):
        value = value.this
    return isinstance(value, PLAIN_DEFAULTS) or null_constant(value)


def x13_lag_default(node, rc):
    """X13: the default of LAG/LEAD(x, k, default) takes the type of x: the edge pass converts it (``tsql_edges``,
    context "first", the child recipe of the conversion owner; ``TO_FIRST`` went). SQL Server evaluates the default,
    with its conversion, on every row;
    the targets evaluate it only on a row without an offset row. A default that can raise (an expression that is not
    ``_plain_default``, or a value whose conversion of the edge pass can fail: its entry has a failure) is evaluated
    on every row: ``CASE WHEN <default> IS NULL THEN <window> ELSE
    <window> END``, whose WHEN evaluates it (both branches are the window function itself). A random or sequence
    value in such a default is refused (the CASE names it three times)."""
    if made(node):
        return None
    default = node.args.get("default")
    window = node.parent
    if default is None or not isinstance(window, exp.Window) or window.this is not node:
        return None
    ledger = tsql_edges.ledger_of(rc)
    edge = ledger.get(node, "default") if ledger is not None else None
    if edge is not None and edge.decision == "child":
        if _plain_default(edge.child) and edge.entry is not None and edge.entry.failure == "none":
            return None
    elif _plain_default(default):
        return None
    if any(volatile_counts(default, rc)):
        rc.refuse("R25", node=node, detail="the default of %s holds a random or sequence value that SQL Server "
                  "evaluates on every row, which this translation writes three times" % type(node).__name__.upper())
        return None
    holder = exp.Null()
    window.replace(holder)
    new = own(case([(is_null(default.copy()), window.copy())], window), "X13", strict=False)
    holder.replace(new)
    slot = window.meta_get("tsql_slot")
    if slot is not None:
        new.meta["tsql_slot"] = slot
    rc.applied("X13")
    return None


def x27_choose(node, rc):
    """X27: CHOOSE(i, a, b, ..) is ``CASE i WHEN 1 THEN a WHEN 2 THEN b .. END`` (no ELSE: NULL out of range); the
    index is an int here (``int_parameter_casts``), a NULL literal index is ``CAST(NULL AS INTEGER)``."""
    if made(node) or not is_choose(node):
        return None
    index, values = node.expressions[0], node.expressions[1:]
    if isinstance(index, exp.Null):
        subject = exp.Cast(this=exp.Null(), to=exp.DataType.build("INTEGER", dialect="postgres"))
    else:
        subject = index
    dtype = _precedence_type(values)
    new = case([(num(position), value) for position, value in enumerate(values, 1)], subject=subject)
    return own(new, "X27", dtype.sql(dialect="tsql") if dtype is not None else None)
