import datetime as dt
import re

from sqlglot import exp

from . import tsql_binding
from . import tsql_facts
from .tsql_base import NUMERIC_TYPES, T, TEXT_TYPES, str_literal, unparen, written_size
from .tsql_date_nodes import FRACTION_PARTS, P_BOUND, T0, DateSql, _node, _q, o_raise, o_round, p_round
from .tsql_date_text import (DATE_TIME_KINDS, Moment, _int_value, _number, _target_kind,
                             _time_value_text, _unwrap, kind_of, part_of)
from .tsql_facts import TICKS_PER_DAY
from .tsql_nodes import cast_parts, is_choose, null_constant, own_aggregates, own_parts
from .tsql_numbers import raise_overflow
from .tsql_outputs import _source_output_items

# A target column type that keeps more fraction digits than the 3 of the datetime grid display: PostgreSQL
# ``timestamp`` / ``timestamp(n)`` (without time zone; no n: 6 digits), Oracle ``TIMESTAMP(n)``.
STORED_TIMESTAMP = re.compile(r"(?i)^\s*timestamp\s*(?:\(\s*(\d)\s*\))?(?:\s+without\s+time\s+zone)?\s*$")
# Nodes that pass the value of one of their arguments through (the arguments that can be the value).
PASS_THROUGH = {exp.Paren: ("this",), exp.Alias: ("this",), exp.Coalesce: ("this", "expressions"),
                exp.Max: ("this",), exp.Min: ("this",), exp.AnyValue: ("this",), exp.Nullif: ("this",),
                exp.If: ("true", "false"), exp.Case: ("ifs", "default"), exp.Window: ("this",),
                exp.FirstValue: ("this",), exp.LastValue: ("this",), exp.Lag: ("this",), exp.Lead: ("this",),
                exp.Subquery: ("this",)}


def _column_storage(info):
    """Fraction digits of a catalogue column of T-SQL type datetime whose target type keeps more than 3, else None."""
    if info is None or not info.tsql or info.tsql.split("(")[0].strip().lower() != "datetime":
        return None
    found = STORED_TIMESTAMP.match(info.target_type or "")
    if not found:
        return None
    digits = int(found.group(1)) if found.group(1) else 6
    return digits if digits > 3 else None


def _derived_sources(column, rc):
    """The items that a column of a derived table, a VALUES table or a CTE reads, in every branch and row, from the
    one resolver of names, else None."""
    binding = tsql_binding.binding_of(column, rc)
    return _source_output_items(binding.origin) if binding is not None else None


def stored_digits(node, rc, depth=0, read=None):
    """Fraction digits that the target stores for a value of T-SQL kind datetime when they are more than the 3 digits
    of the datetime display, else None. A PostgreSQL ``timestamp`` column keeps microseconds (an Odoo write_date), but the
    catalogue types it datetime: its stored value is its exact value, never a 1/300 s grid value shown with
    3 digits. So is a value that keeps it: a derived-table or CTE column, MAX, MIN, CASE, COALESCE, a
    scalar subquery, a DATEADD of whole units, datetime + n (``meta["tsql_stored"]`` of a rule result, and the same
    T-SQL nodes before the D rules, so that the edge pass and D14 classify one pair alike). None: a
    datetime value on the grid (a literal, a variable, a clock, a CAST to datetime, a column stored with at most 3
    digits). ``read``: the derived columns that this search read."""
    read = {} if read is None else read
    if depth > 12 or not isinstance(node, exp.Expr):
        return None
    node = _unwrap(node)
    known = node.meta_get("tsql_stored")
    if known:
        return known
    if isinstance(node, DateSql):
        return None
    if isinstance(node, exp.Column):
        info = rc.column(node)
        if info is not None:
            return _column_storage(info)
        if id(node) in read:
            return None
        read[id(node)] = node
        found = None
        for source in _derived_sources(node, rc) or ():
            digits = stored_digits(source, rc, depth + 1, read)
            if digits and (found is None or digits > found):
                found = digits
        return found
    if isinstance(node, exp.Select):
        return stored_digits(node.expressions[0], rc, depth + 1, read) if len(node.expressions) == 1 else None
    if isinstance(node, exp.DateAdd) and not node.meta_get("tsql_made"):
        if part_of(node.args.get("unit")) in FRACTION_PARTS:
            return None
        return stored_digits(node.this, rc, depth + 1, read)
    if isinstance(node, (exp.Add, exp.Sub)) and not node.meta_get("tsql_made"):
        found = None
        for side in (node.this, node.expression):
            digits = stored_digits(side, rc, depth + 1, read) if side is not None else None
            if digits and (found is None or digits > found):
                found = digits
        return found
    found = None
    for key in PASS_THROUGH.get(type(node), ()):
        value = node.args.get(key)
        for item in (value if isinstance(value, list) else [value]):
            if isinstance(item, exp.If) and isinstance(node, exp.Case):
                item = item.args.get("true")
            digits = stored_digits(item, rc, depth + 1, read) if item is not None else None
            if digits and (found is None or digits > found):
                found = digits
    return found


def _precise(node, rc):
    """(kind, digits) of a date/time value, with a PostgreSQL timestamp value of T-SQL kind datetime read as the datetime2
    of its stored digits (``stored_digits``)."""
    return precise_parse(node, rc)[:2]


def precise_parse(node, rc):
    """(kind, digits, parse_kind) of a date/time value: ``_precise`` and the declared T-SQL kind whose SQL Server parse
    rules read a text next to it (a PostgreSQL timestamp value: datetime2 of its stored digits, parse kind datetime)."""
    kind, digits = kind_of(node, rc)
    if kind == "datetime":
        stored = stored_digits(node, rc)
        if stored:
            return "datetime2", stored, "datetime"
    return kind, digits, kind


def ora_storage(node, rc, kind=None, only_known=False):
    """Oracle storage of a date/time value: "DATE", "TIMESTAMP" or "TSTZ" (from the rule that made it, the catalogue
    column, the typed literal, else from the T-SQL kind). ``only_known``: None instead of the guess from the T-SQL kind
    (a datetime value of a derived column, a CASE or a variable copy can be a DATE or a TIMESTAMP on Oracle)."""
    node = _unwrap(node)
    known = node.meta_get("tsql_ora") if isinstance(node, exp.Expr) else None
    if known:
        return known
    info = rc.column(node) if isinstance(node, exp.Column) else None
    if info is not None:
        target = (info.target_type or "").upper()
        if target.startswith("TIMESTAMP"):
            return "TSTZ" if "TIME ZONE" in target else "TIMESTAMP"
        if target.startswith("DATE"):
            return "DATE"
    literal = node.meta_get("tsql_typed_literal") if isinstance(node, exp.Expr) else None
    if literal in ("DATE", "TIMESTAMP"):
        return literal
    if only_known:
        return None
    kind = kind or kind_of(node, rc)[0]
    if kind in ("datetime2", "time"):
        return "TIMESTAMP"
    if kind == "datetimeoffset":
        return "TSTZ"
    return "DATE"


def _value(node, rc):
    """The node to put in a hole for a date value: a NULL literal becomes a typed NULL (Oracle EXTRACT and TRUNC
    need a date type)."""
    node = _unwrap(node)
    if isinstance(node, exp.Null):
        return _node(["CAST(NULL AS ", "DATE" if rc.oracle else "TIMESTAMP", ")"], "datetime", atomic=True,
                     ora="DATE")
    return node


def _count(node, rc):
    """A DATEADD / EOMONTH count: T-SQL truncates a fraction (``TRUNC(n)`` unless an integer)."""
    if _int_value(node) is not None or isinstance(node, exp.Null) or rc.type_of(node) is not None \
            and rc.type_of(node).this in (T.INT, T.BIGINT, T.SMALLINT, T.TINYINT, T.UTINYINT):
        return node
    return ["TRUNC(", node, ")"]


def _times(k, n):
    return n if k == 1 else [str(k), " * ", n]


def o_timestamp(x, digits, kind, sdigits, rc):
    """Oracle TIMESTAMP(``digits``) of a date/time value of T-SQL kind ``kind`` (``sdigits`` fraction digits): a
    CAST when no digit can be lost (Oracle DATE storage, or ``sdigits`` <= ``digits``), else ``ts_round``."""
    date = ora_storage(x, rc, kind) == "DATE"
    known = date and (kind is None or ora_storage(x, rc, kind, only_known=True) == "DATE")
    if known or (kind is not None and sdigits is not None and sdigits <= digits):
        return ["CAST(", x, " AS TIMESTAMP(%d))" % digits]
    return ts_round(_node(["CAST(", x, " AS TIMESTAMP(9))"], atomic=True) if date else x, digits, rc)


LONG_VALUE = 1000


def _groups_by_expression(node):
    select = node.find_ancestor(exp.Select)
    group = select.args.get("group") if select is not None else None
    if group is None:
        return False
    keys = group.args.get("expressions") or []
    return any(not isinstance(unparen(key), exp.Column) for key in keys) or any(
        value for name, value in group.args.items() if name != "expressions")


def read_once(x, node, build):
    if written_size(x) <= LONG_VALUE or own_parts(x, exp.Window) or own_aggregates(x) or _groups_by_expression(node):
        return build(x)
    return ["(SELECT ", build("tsqlx_o.v"), " FROM (SELECT ", x, " AS v) AS tsqlx_o)"]


def ts_round(x, digits, rc):
    """datetime2(n) of a TIMESTAMP value: rounded half up to n digits (Oracle ``o_round``, PostgreSQL CAST, at most
    6 digits); a value that would round past 9999-12-31 23:59:59 stays at the largest datetime2(n) value, as on SQL
    Server (the targets raise there)."""
    m = digits if rc.oracle else min(digits, 6)
    if rc.oracle:
        # LEAST keeps NULL on Oracle; a value from the largest datetime2(n) value up rounds to it (one reading)
        return o_round(["LEAST(", x, ", TIMESTAMP '9999-12-31 ", _time_max(m), "')"], m)
    rounded = p_round(x, m)
    if m == 6:
        return rounded
    edge = "9999-12-31 23:59:59." + "9" * m + "5"
    return ["CASE WHEN ", x, " >= TIMESTAMP '", edge, "' THEN TIMESTAMP '9999-12-31 ", _time_max(m), "' ELSE ", rounded,
            " END"]


def _ts_if_date(x, rc):
    """Oracle: a DATE value cast to TIMESTAMP before a fraction format (TO_CHAR(DATE, 'FF3') raises ORA-01821)."""
    if rc.oracle and ora_storage(x, rc) == "DATE":
        return ["CAST(", x, " AS TIMESTAMP)"]
    return x


def _projected(node):
    """True when ``node`` is an output column of a SELECT (the value that the grid shows)."""
    parent = node.parent
    if isinstance(parent, exp.Alias):
        node, parent = parent, parent.parent
    return isinstance(parent, exp.Select) and any(value is node for value in parent.expressions)


def _result_values(node):
    """The arguments of a COALESCE / ISNULL / NULLIF / IIF / CASE / CHOOSE that can be its result."""
    if is_choose(node):
        return list(node.expressions[1:])
    if isinstance(node, exp.Coalesce):
        return [node.this] + list(node.expressions)
    if isinstance(node, exp.Nullif):
        return [node.this]
    if isinstance(node, exp.Case):
        return [i.args.get("true") for i in node.args.get("ifs") or ()] + [node.args.get("default")]
    if isinstance(node, exp.If):
        if _case_branch(node):
            return _result_values(node.parent)
        return [node.args.get("true"), node.args.get("false")]
    return []


def _case_branch(node):
    """True for a WHEN .. THEN branch of a CASE (an IIF in its ELSE is a function of its own)."""
    return isinstance(node, exp.If) and isinstance(node.parent, exp.Case) and node.arg_key == "ifs"


def _result_value(parent, child):
    """True when the text ``child`` is a result argument of ``parent`` that SQL Server converts to the type of the
    other arguments (not the first argument of ISNULL or NULLIF, whose type is the result type)."""
    if is_choose(parent):
        return any(child is value for value in parent.expressions[1:])
    if isinstance(parent, exp.Coalesce):
        return not (parent.args.get("is_null") and parent.this is child)
    if isinstance(parent, exp.Nullif):
        return parent.expression is child
    if isinstance(parent, exp.Case):
        return parent.args.get("default") is child
    if isinstance(parent, exp.If):
        return child is parent.args.get("true") or child is parent.args.get("false")
    return False


def _is_value_arg(parent, child):
    """True when ``child`` is the date value argument of a date function (not its unit or format)."""
    if isinstance(parent, exp.DateDiff):
        return child is parent.this or child is parent.expression
    if isinstance(parent, exp.Extract):
        return child is parent.expression
    return child is parent.this


def o_dt_exact(x):
    """Oracle: the exact value of a T-SQL datetime (TIMESTAMP(9)): .997 is 299/300 s = .996666667. SQL Server 2016
    and later converts a datetime to datetime2 / time / datetimeoffset exactly, also in a comparison."""
    return ["(CAST(TRUNC(", x, ", 'MI') AS TIMESTAMP(9)) + NUMTODSINTERVAL(ROUND(EXTRACT(SECOND FROM CAST(", x,
            " AS TIMESTAMP(9))) * 300) / 300, 'SECOND'))"]


def p_dt_exact(x, digits=None, bound="floor"):
    """PostgreSQL: the exact value of a T-SQL datetime (.997 is 299/300 s) at microseconds: rounded to ``digits``
    (a CAST to datetime2(n) / time(n), n <= 6), rounded to 7 digits and cut at 6 (n = 7, W09), or, for a comparison
    with a microsecond value (``digits`` None), the microsecond below (``bound`` "floor") or above ("ceil") the exact
    value: k/300 s is a microsecond only when k is a multiple of 3, and a microsecond value v is greater than the
    exact value exactly when v > floor, not less exactly when v >= ceil."""
    exact = ["ROUND(EXTRACT(SECOND FROM ", x, ") * 300) / 300"]
    if digits is None:
        exact = ["TRUNC(", exact, ", 6)"] if bound == "floor" else ["CEIL(", exact, " * 1000000) / 1000000"]
    elif digits >= 7:
        exact = ["TRUNC(ROUND(", exact, ", 7), 6)"]
    else:
        exact = ["ROUND(", exact, ", %d)" % digits]
    return ["(DATE_TRUNC('minute', ", x, ") + ", exact, " * INTERVAL '1 second')"]


def dt_exact(x, rc, digits=None, bound="floor"):
    """The exact value of the T-SQL datetime ``x`` (a DateSql), or None when it has no fraction (Oracle DATE) or its
    stored value is its exact value (``stored_digits``). An Oracle value of unknown storage (a derived column of
    ``(SELECT CAST('.. 13:45:10.123' AS datetime) AS v)`` is a TIMESTAMP there) gets the exact value too: for a DATE
    it is the same value."""
    if rc.oracle and ora_storage(x, rc, "datetime", only_known=True) == "DATE":
        return None
    if stored_digits(x, rc):
        return None
    return _node(o_dt_exact(x) if rc.oracle else p_dt_exact(x, digits, bound), "datetime2(7)", atomic=True,
                 ora="TIMESTAMP")


def _grid_value(node, rc):
    """True for a datetime value on the 1/300 s grid (not a PostgreSQL timestamp value)."""
    return kind_of(node, rc)[0] == "datetime" and not stored_digits(node, rc)


def _fine_value(node, rc):
    """True for a datetime2, time or datetimeoffset value, or a PostgreSQL timestamp value of T-SQL kind datetime."""
    return _precise(node, rc)[0] in ("datetime2", "time", "datetimeoffset")


def _time_1900(x, rc):
    """The TIMESTAMP of the time value ``x`` on 1900-01-01, as SQL Server converts a time to datetime, smalldatetime
    and datetime2 (SQL Server 2022 measured by the write matrix: CAST('13:45:10' AS time) into datetime is 1900-01-01
    13:45:10). Oracle: from the D15 text hh:mi:ss[.fraction] (no TIME type); PostgreSQL: DATE + TIME."""
    if rc.oracle:
        return _node(["CASE WHEN ", x, " IS NOT NULL THEN TO_TIMESTAMP('1900-01-01 ' || SUBSTR(", x,
                      ", 1, 8) || '.' || RPAD(NVL(SUBSTR(", x, ", 10), '0'), 9, '0'), 'YYYY-MM-DD HH24:MI:SS.FF9') END"],
                     "datetime2(7)", atomic=True, ora="TIMESTAMP")
    return _node(["(DATE '1900-01-01' + ", x, ")"], "datetime2(6)", atomic=True, ora="TIMESTAMP")


def d14_sides(a, b, rc):
    if _grid_value(a, rc) and _fine_value(b, rc):
        return a, b
    if _grid_value(b, rc) and _fine_value(a, rc):
        return b, a
    return None


def exact_side(e, rc, instant, bound="floor"):
    """The value of the grid datetime ``e`` next to a fine value: ``dt_exact``, or None when ``e`` itself is that value.
    ``instant``: the other value is a datetimeoffset; SQL Server converts ``e`` to a datetimeoffset at +00:00, and the
    targets would read a value without a zone in the time zone of the session."""
    exact = dt_exact(e, rc, bound=bound)
    if not instant:
        return exact
    value = e if exact is None else exact
    if rc.oracle:
        return _node(["FROM_TZ(CAST(", value, " AS TIMESTAMP(9)), '+00:00')"], "datetimeoffset(7)", atomic=True,
                     ora="TSTZ")
    return _node([value, " AT TIME ZONE INTERVAL '+00:00'"], "datetimeoffset(6)", ora="TSTZ",
                 forms={"wall": [value], "delta": ["INTERVAL '+00:00'"]})


def _exact_cmp(op, v, e, rc):
    """The comparison ``v <op> e`` of a fine value v with the exact value of the grid datetime e (D14, at +00:00 for a
    datetimeoffset v: ``exact_side``), or None when e has no fraction (Oracle DATE). Oracle: one exact TIMESTAMP(9).
    PostgreSQL: ``P_BOUND``; ``=`` is ``v >= ceil AND v <= floor`` and ``<>`` is ``v < ceil OR v > floor`` (false and
    true when e is not a microsecond)."""
    instant = kind_of(v, rc)[0] == "datetimeoffset"
    if rc.oracle:
        exact = exact_side(e, rc, instant)
        return op(this=v, expression=exact) if exact is not None else None
    if stored_digits(e, rc):
        return None
    if op in P_BOUND:
        return op(this=v, expression=exact_side(e, rc, instant, P_BOUND[op]))
    ceil, floor = exact_side(e.copy(), rc, instant, "ceil"), exact_side(e, rc, instant, "floor")
    if op is exp.EQ:
        return exp.Paren(this=exp.And(this=exp.GTE(this=v, expression=ceil),
                                      expression=exp.LTE(this=v.copy(), expression=floor)))
    return exp.Paren(this=exp.Or(this=exp.LT(this=v, expression=ceil), expression=exp.GT(this=v.copy(),
                                                                                       expression=floor)))


def _number_literal_kind(node):
    """"money", "float" or "decimal" (also an integer) of a number literal of the user's text (also -n), else None
    (not a number literal, or a literal that a rule typed: a variable folded to its value)."""
    if _money_literal(node):
        return "money"
    while isinstance(node, (exp.Neg, exp.Paren)):
        node = node.this
    if isinstance(node, exp.Literal) and not node.is_string and not node.meta_get("tsql_type"):
        return "float" if "e" in node.name.lower() else "decimal"
    return None


def _money_literal(node):
    """True for a money literal of the T-SQL text ($2.5, -$2; the pre-pass B08 marks it ``tsql_money``)."""
    while isinstance(node, (exp.Neg, exp.Paren)):
        node = node.this
    return isinstance(node, exp.Literal) and bool(node.meta_get("tsql_money"))


def _time_max(digits):
    """The largest time(n) value as a text: 23:59:59.9.. (``digits`` nines)."""
    return "23:59:59" + ("." + "9" * digits if digits else "")


# -- D13, D14, D15, D21, D22: conversions between types --------------------------------------------------------------

def classify_cast(node, rc):
    """The rule id that owns a Cast / TryCast / Convert, with (value, kind, digits, style, safe), or None. A
    datetimeoffset conversion outside the scope of D22 (``dto_scope``: a text column or expression to
    datetimeoffset) is refused here (R25), before any rule lowers it."""
    value, dtype, safe, style = cast_parts(node)
    if not isinstance(dtype, exp.DataType) or value is None:
        return None
    kind, digits = _target_kind(dtype)
    src = unparen(_unwrap(value))
    skind = kind_of(src, rc)[0]
    stype = rc.type_of(src)
    facts = (value, kind, digits, style, safe)
    if kind is None:
        if dtype.this in (T.FLOAT, T.DOUBLE) and skind in ("datetime", "smalldatetime"):
            return "D21", facts
        return None
    if kind == "datetimeoffset" or skind == "datetimeoffset":
        cut = dto_scope(src, kind, skind, rc)
        if cut is not None:
            rc.refuse("R25", node=node, detail=cut)
            return None
        return "D22", facts
    if str_literal(src) and not (kind in ("datetime", "smalldatetime", "datetime2") and _time_value_text(src, rc)):
        return None
    if stype is not None and stype.this in TEXT_TYPES:
        return "D17", facts
    if _number(src) is not None or (stype is not None and stype.this in NUMERIC_TYPES):
        return ("D21", facts) if kind in ("datetime", "smalldatetime") else None
    if skind == "time" and kind != "time":
        # time to datetime, smalldatetime and datetime2: 1900-01-01 and the time (D14); time to date raises Msg 529
        return ("D14", facts) if kind in ("datetime", "smalldatetime", "datetime2") else None
    return {"date": "D13", "time": "D15"}.get(kind, "D14"), facts


def days_moment(days, kind):
    """The moment of a day number ``days`` (a Fraction on the grid of ``kind``: ``tsql_facts.convert``) for
    ``literal_for``: the day is FLOOR(days) and the time the rest (-0.5 is 1899-12-31 12:00); a datetime tick is shown
    with 3 digits (.000, .003, .007: ``datetime_grid``)."""
    units = tsql_facts.GRID_UNITS[kind]
    day, rest = divmod(int(days * units), units)
    base = dt.datetime(1900, 1, 1) + dt.timedelta(days=day)
    if kind == "smalldatetime":
        return Moment(base + dt.timedelta(minutes=rest))
    seconds, millis = divmod((rest * 1000 + 150) // 300, 1000)
    return Moment(base + dt.timedelta(seconds=seconds), millis * 10000)


def _day_storage(kind, rc):
    return "DATE" if rc.oracle and kind == "smalldatetime" else "TIMESTAMP"


def typed_day_null(kind, rc):
    """The NULL of a datetime or smalldatetime result (TRY_CAST of a day number outside the range)."""
    storage = _day_storage(kind, rc)
    return _node(["CAST(NULL AS ", storage if storage == "DATE" else "TIMESTAMP(3)", ")"], kind, atomic=True,
                 ora=storage)


def units_moment(count, kind, rc):
    """The datetime (``TIMESTAMP(3)`` on the 1/300 s grid, shown as .000, .003, .007) or the smalldatetime of a whole
    ``count`` of ticks or minutes since 1900-01-01 (an exact NUMERIC / NUMBER integer; the target finalizer
    ``tsql_casts.finalize`` of D21 checked its range): the whole days and the rest apart, the rest in whole
    milliseconds (a tick is 10/3 ms, never a tie), so that no CAST rounds a fraction."""
    if kind == "smalldatetime":
        if rc.oracle:
            return _node(["CAST(", T0, " + NUMTODSINTERVAL(", count, ", 'MINUTE') AS DATE)"], kind, atomic=True,
                         ora="DATE")
        return _node(["(", T0, " + ", count, " * INTERVAL '1 minute')"], kind, atomic=True, ora="TIMESTAMP")
    if rc.oracle:
        return _node(["CAST(", T0, " + NUMTODSINTERVAL(TRUNC(", count, " / %d), 'DAY') + NUMTODSINTERVAL("
                      "ROUND(MOD(" % TICKS_PER_DAY, count, ", %d) / 300, 3), 'SECOND') AS TIMESTAMP(3))"
                      % TICKS_PER_DAY], kind, atomic=True,
                     ora="TIMESTAMP")
    return _node(["CAST(", T0, " + DIV(", count, ", %d) * INTERVAL '1 day' + ROUND(MOD(" % TICKS_PER_DAY, count,
                  ", %d) * 10 / 3.0) * INTERVAL '1 millisecond' AS TIMESTAMP(3))" % TICKS_PER_DAY], kind, atomic=True,
                 ora="TIMESTAMP")


def overflow_moment(value, kind, rc):
    """A run-time error of the overflow class (SQL Server Msg 8115) typed as a datetime or smalldatetime of the
    target: 1900-01-01 plus the overflow of ``tsql_numbers.raise_overflow`` days (NULL for a NULL value)."""
    raised = raise_overflow(value, rc)
    if rc.oracle and kind == "smalldatetime":
        return _node(["(DATE '1900-01-01' + ", raised, ")"], kind, atomic=True, ora="DATE")
    if rc.oracle:
        return _node(["CAST(", T0, " + NUMTODSINTERVAL(", raised, ", 'DAY') AS TIMESTAMP(3))"], kind, atomic=True,
                     ora="TIMESTAMP")
    return _node(["(", T0, " + ", raised, " * INTERVAL '1 day')"], kind, atomic=True, ora="TIMESTAMP")


def day_node(value, kind, rc):
    """The datetime or smalldatetime result ``value`` (a CASE of the target finalizer) as a date node of ``kind``."""
    return _node([value], kind, atomic=True, ora=_day_storage(kind, rc))


GRID_GUARDS = {
    ("datetime", "date"): ("DATE '1753-01-01'", None, None),
    ("datetime", "datetime2"): (("1752-12-31 23:59:59.998333334", "1752-12-31 23:59:59.998334"),
                                ("9999-12-31 23:59:59.998333334", "9999-12-31 23:59:59.998334"),
                                "9999-12-31 23:59:59.997"),
    ("datetime", "datetimeoffset"): (("1752-12-31 23:59:59.998333334", "1752-12-31 23:59:59.998334"),
                                     ("9999-12-31 23:59:59.9983334", "9999-12-31 23:59:59.998334"), None),
    ("datetime", "text"): ("1753-01-01 00:00:00", ("9999-12-31 23:59:59.998333299", "9999-12-31 23:59:59.9983333"),
                           None),
    ("smalldatetime", "date"): ("DATE '1900-01-01'", "DATE '2079-06-07'", None),
    ("smalldatetime", "datetime2"): ("1899-12-31 23:59:30", "2079-06-06 23:59:30", None),
    ("smalldatetime", "datetimeoffset"): ("1899-12-31 23:59:30", "2079-06-06 23:59:30", None),
    ("smalldatetime", "datetime"): ("1899-12-31 23:59:29.999", "2079-06-06 23:59:29.999", None),
    ("smalldatetime", "text"): ("1899-12-31 23:59:29.999", ("2079-06-06 23:59:29.998999999",
                                                           "2079-06-06 23:59:29.999"), None),
}


def _grid_bound(bound, rc):
    if isinstance(bound, tuple):
        bound = bound[0] if rc.oracle else bound[1]
    return bound if " '" in bound else "TIMESTAMP '%s'" % bound


def text_window(x, kind, rc):
    """The condition of the window of datetime or smalldatetime for the parse ``x`` of a text (D17): ``x BETWEEN low AND
    high`` (Oracle) or ``x >= low AND x < high``, for the CASE of the caller. SQL Server checks a text before it
    rounds it at the lower bound (the facts)."""
    low, high, _ = GRID_GUARDS[(kind, "text")]
    if rc.oracle:
        return [x, " BETWEEN ", _grid_bound(low, rc), " AND ", _grid_bound(high, rc)]
    return [x, " >= ", _grid_bound(low, rc), " AND ", x, " < ", _grid_bound(high, rc)]


def grid_guard(x, kind, family, rc, safe, rounded=None):
    """The range of datetime and smalldatetime for a value of a date or text family, from the facts of ``tsql_facts`` (the
    "check_order",
    "min", "max" and "error" rows of the pair): SQL Server rounds a datetime2, date, datetime or datetimeoffset value
    to the grid and then checks the range (Msg 242), so each bound (``GRID_GUARDS``) is the least value that rounds
    into the range: '1752-12-31 23:59:59.9983334' is 1753-01-01 00:00:00.000, 23:59:30 rounds up to the next minute
    (datetime: from 29.999, its grid value 30.000); a datetime2 that rounds past 9999-12-31 23:59:59.997 is .997
    (clamped), a datetimeoffset raises. ``rounded`` is the rounding of the D rule (pieces of ``x``): ``CASE WHEN x <
    low THEN <error> WHEN x >= high THEN <.997 or error> ELSE <rounded> END`` (TRY: NULL for the error). A text:
    ``text_window``. None for a pair without a range (time, datetime and smalldatetime into datetime)."""
    if family == "text":
        return text_window(x, kind, rc)
    rule = GRID_GUARDS.get((kind, family))
    if rule is None:
        return None
    low, high, top = rule
    date = kind == "smalldatetime" and rc.oracle
    if safe:
        bad = "CAST(NULL AS %s)" % ("DATE" if date else "TIMESTAMP")
    else:
        text = [_q("The conversion of a %s data type to a %s data type resulted in an out-of-range value: "
                   % (family, kind)), " || TO_CHAR(", x, ", 'YYYY-MM-DD')"]
        bad = o_raise(text, date) if rc.oracle else \
            ["CAST(", text, " || SUBSTR('x', 1, 0 * PG_BACKEND_PID()) AS TIMESTAMP)"]
    pieces = ["CASE WHEN ", x, " < ", _grid_bound(low, rc), " THEN ", bad]
    if high is not None:
        pieces += [" WHEN ", x, " >= ", _grid_bound(high, rc), " THEN ", ("TIMESTAMP '%s'" % top) if top else bad]
    return pieces + [" ELSE ", rounded if rounded is not None else x, " END"]


def _null_value(node):
    return null_constant(_unwrap(node))


def dto_scope(src, kind, skind, rc):
    """The scope cut of the datetimeoffset conversions: None for a conversion that D22
    lowers (a text literal or a NULL to datetimeoffset; a date, datetime, smalldatetime, datetime2, time or
    datetimeoffset value to datetimeoffset; a datetimeoffset value to one of these types), else the R25 detail. A
    text column or expression to datetimeoffset is cut: the targets read it with the session format (Oracle
    NLS_TIMESTAMP_FORMAT reads '10:11:12' as 0010-11-12, PostgreSQL keeps the raw text), not with the SQL Server
    parse and its offset."""
    if kind != "datetimeoffset" or str_literal(src) or _null_value(src) or skind in DATE_TIME_KINDS:
        return None
    stype = rc.type_of(src)
    what = stype.sql(dialect="tsql").lower() if isinstance(stype, exp.DataType) else "untyped"
    return ("the conversion of a %s value that is not a literal to datetimeoffset (the targets would read it with "
            "their session format, not with the SQL Server parse and its offset)" % what)
