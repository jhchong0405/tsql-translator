import datetime as dt
import re
from decimal import Decimal

from sqlglot import exp

from . import tsql_edges
from . import tsql_types
from .tsql_base import (FLIPPED, FROM_PARTS, INT_TYPES, NUMERIC_TYPES, REFUSAL_VARIANTS, T, TEXT_TYPES,
                        WARNING_VARIANTS, build_type, dtype_text, in_int_range, is_assignment, is_untyped_null,
                        literal_text, str_literal, tsql_name, unparen)
from .tsql_date_nodes import (DATEADD_FINEST, DATETRUNC_FINEST, DAY_PARTS, FRACTION_ORDER, FRACTION_PARTS,
                              FRACTION_WIDTH, MONTH_PARTS, NL, SECOND_PARTS, TIME_OF_DAY_PARTS, DateSql, _finer_than,
                              _form, _node, _o_smalldatetime, _p_smalldatetime, _q, _refuse_9810, _ts, o_raise)
from .tsql_date_offsets import PG_INSTANT_PARTS, _instant, _offset_text, _pg_wall
from .tsql_date_parse import FORMAT_NAME, _text_null
from .tsql_date_text import (CLOCKS, WRAPPERS, Moment, _int_value, _number, _parse, _typed_null, _unwrap, fit, kind_of,
                             literal_for, moment_of_days, part_of, text_kind, type_text)
from .tsql_date_values import (_count, _exact_cmp, _fine_value, _grid_value, _time_1900, _times, _value, d14_sides,
                               exact_side, ora_storage, stored_digits, ts_round)
from .tsql_nodes import made, null_constant, wrap_in_place
from .tsql_volatile import volatile_counts

# -- D01: clock functions --------------------------------------------------------------------------------------------

# name -> (Oracle SQL, PostgreSQL SQL, Oracle storage)
CLOCK_SQL = {
    "GETDATE": ("CAST(SYSTIMESTAMP AS TIMESTAMP(3))", "LOCALTIMESTAMP(3)", "TIMESTAMP"),
    "SYSDATETIME": ("CAST(SYSTIMESTAMP AS TIMESTAMP(7))", "LOCALTIMESTAMP", "TIMESTAMP"),
    "GETUTCDATE": ("CAST(SYS_EXTRACT_UTC(SYSTIMESTAMP) AS TIMESTAMP(3))",
                   "CAST(CURRENT_TIMESTAMP AT TIME ZONE 'UTC' AS TIMESTAMP(3))", "TIMESTAMP"),
    "SYSUTCDATETIME": ("SYS_EXTRACT_UTC(SYSTIMESTAMP)", "(CURRENT_TIMESTAMP AT TIME ZONE 'UTC')", "TIMESTAMP"),
    "SYSDATETIMEOFFSET": ("SYSTIMESTAMP", "CURRENT_TIMESTAMP", "TSTZ"),
}


def d01_clock(node, rc):
    """D01: GETDATE(), CURRENT_TIMESTAMP, SYSDATETIME(), GETUTCDATE(), SYSUTCDATETIME(), SYSDATETIMEOFFSET() ->
    the database host clock (Oracle SYSTIMESTAMP) / the session clock (PostgreSQL LOCALTIMESTAMP); W08."""
    if isinstance(node, exp.CurrentTimestamp):
        name = "GETDATE"
    elif isinstance(node, exp.CurrentTimestampLTZ):
        name = "SYSDATETIMEOFFSET"
    else:
        name = tsql_name(node)
        if name not in CLOCK_SQL or node.expressions:
            return None
    ora_sql, pg_sql, storage = CLOCK_SQL[name]
    kind, digits = CLOCKS.get(name, ("datetimeoffset", 7))
    if rc.oracle:
        rc.warn("W08", rule="D01")
    elif rc.options.session_utc:
        rc.warn("W08", rule="D01", text=WARNING_VARIANTS["W08_session_utc"])
    else:
        rc.warn("W08", rule="D01", text=WARNING_VARIANTS["W08_postgres"])
    forms = None
    if kind == "datetimeoffset" and rc.postgres:
        # the wall time and the offset of the session time zone (D22 forms: the text of D16 and D23 shows the offset)
        forms = {"wall": ["LOCALTIMESTAMP"], "delta": ["(LOCALTIMESTAMP - (CURRENT_TIMESTAMP AT TIME ZONE 'UTC'))"]}
    return _node([ora_sql if rc.oracle else pg_sql], type_text(kind, digits), atomic=True, ora=storage, forms=forms)


# -- D02, D03: DATEADD ------------------------------------------------------------------------------------------------

PG_UNIT = {"year": "1 year", "quarter": "3 month", "month": "1 month", "dayofyear": "1 day", "day": "1 day",
           "weekday": "1 day", "week": "7 day", "hour": "1 hour", "minute": "1 minute", "second": "1 second",
           "millisecond": "1 millisecond", "microsecond": "1 microsecond"}


def o_add_months(x, m):
    """Oracle DATEADD(month): ADD_MONTHS moves month ends (04-30 + 1 = 05-31, T-SQL 05-30), so the day is the
    smaller of the day of x and the last day of the target month; keeps the time, DATE stays DATE."""
    d = ["TRUNC(", x, ")"]
    am = ["ADD_MONTHS(", d, ", ", m, ")"]
    return [x, " + NUMTODSINTERVAL(", am, " - (EXTRACT(DAY FROM ", am, ") - LEAST(EXTRACT(DAY FROM ", x,
            "), EXTRACT(DAY FROM LAST_DAY(", am, ")))) - ", d, ", 'DAY')"]


def _pair(op, a, b, rc, copy=False):
    """``a <op> b`` with the grid datetime side converted exactly when the other side is fine, else None (the sides
    are classified where they stand in the tree; ``copy`` builds the result from copies)."""
    sides = d14_sides(a, b, rc)
    if sides is None:
        return None
    grid, fine = (side.copy() for side in sides) if copy else sides
    return _exact_cmp(FLIPPED[op] if sides[0] is a else op, fine, grid, rc)


def _d14_pairs(node, rc):
    """True when the comparison or BETWEEN ``node`` compares a grid datetime with a fine value (``d14_sides``)."""
    others = (node.args.get("low"), node.args.get("high")) if isinstance(node, exp.Between) else (node.expression,)
    return node.this is not None and any(other is not None and d14_sides(node.this, other, rc) is not None
                                         for other in others)


def d14_compare(node, rc):
    """D14 in a comparison: a datetime compared with a datetime2, time or datetimeoffset value (or a PostgreSQL timestamp
    value, ``stored_digits``) is converted to that type exactly (SQL Server 2022 measured: ordered_at <=
    CAST('2024-01-31 23:59:59.997' AS datetime) leaves out the datetime2 value .997, because the datetime is
    .9966667). Two grid datetime values compare as they are. BETWEEN is the two comparisons ``>=`` and
    ``<=``; it stays one BETWEEN when its tested value keeps one form. A SET item of UPDATE is not a comparison.

    D14 is the parent recipe of the edge pass for these pairs (``tsql_edges``): the pass records the
    datetime side of a comparison or a BETWEEN as an obligation of D14 (an IN list, a simple CASE and NULLIF become
    comparisons there first), and this rule discharges it when it decides the node (``_d14_pairs``), also where the
    exact value needs no conversion (an Oracle DATE has no fraction)."""
    if is_assignment(node):
        return None
    if _d14_pairs(node, rc):
        tsql_edges.discharge(node, "D14", rc)
    if isinstance(node, exp.Between):
        v, low, high = node.this, node.args.get("low"), node.args.get("high")
        if v is None or low is None or high is None:
            return None
        if rc.oracle:
            # one exact TIMESTAMP(9) per grid side: the exact values keep the order of the grid values
            sides = [v, low, high]
            if not any(_fine_value(x, rc) for x in sides):
                return None
            changed = False
            instant = any(kind_of(side, rc)[0] == "datetimeoffset" for side in sides)
            for side in sides:
                exact = exact_side(side.copy(), rc, instant) if _grid_value(side, rc) else None
                if exact is not None:
                    side.replace(exact)
                    changed = True
            if changed:
                rc.applied("D14")
            return node if changed else None
        first = _pair(exp.GTE, v, low, rc, copy=True)
        second = _pair(exp.LTE, v, high, rc, copy=True)
        if first is None and second is None:
            return None
        rc.applied("D14")
        if not _grid_value(v, rc):
            for bound, made in ((low, first), (high, second)):
                if made is not None:
                    bound.replace(made.expression)
            return node
        return exp.Paren(this=exp.And(this=first or exp.GTE(this=v.copy(), expression=low.copy()),
                                      expression=second or exp.LTE(this=v.copy(), expression=high.copy())))
    made = _pair(type(node), node.this, node.expression, rc)
    if made is None:
        return None
    rc.applied("D14")
    return made


def o_dt_round(x):
    """Oracle: a TIMESTAMP on the T-SQL datetime grid (1/300 s), shown with 3 digits (D14)."""
    return ["CAST(CAST(TRUNC(", x, ", 'MI') AS TIMESTAMP(9)) + NUMTODSINTERVAL(ROUND(EXTRACT(SECOND FROM CAST(", x,
            " AS TIMESTAMP(9))) * 300) / 300, 'SECOND') AS TIMESTAMP(3))"]


def p_dt_round(x):
    """PostgreSQL: a timestamp on the T-SQL datetime grid (1/300 s) (D14)."""
    return ["CAST(DATE_TRUNC('minute', ", x, ") + ROUND(EXTRACT(SECOND FROM ", x,
            ") * 300) / 300 * INTERVAL '1 second' AS TIMESTAMP(3))"]


def dt_round(x, rc):
    return o_dt_round(x) if rc.oracle else p_dt_round(x)


def _refuse_time(rc, node):
    """R41: arithmetic on TIME values (refused on both targets; the R41 text names Oracle)."""
    rc.refuse("R41", node=node, message=None if rc.oracle else REFUSAL_VARIANTS["R41_postgres"])


def _number_as_datetime(node, rc):
    """An integer literal as a T-SQL datetime: 1900-01-01 plus n whole days (the DATEADD(day, DATEDIFF(day, 0, x), 0)
    idiom), converted now; Msg 8115 outside the range (R50). Another number is the CAST of ``date_parameter_casts``."""
    moment = fit(moment_of_days(Decimal(_int_value(node))), "datetime", 3)
    if moment is None:
        rc.refuse("R50", node=node, message=REFUSAL_VARIANTS["R50_overflow"].format(type="datetime"))
        return None
    return literal_for(moment, "datetime", 3, rc)


FORMAT_KINDS = ("int", "float", "decimal", "money", "date")
NUMBER_DATE_KINDS = ("bit", "int", "float", "decimal", "money")
NUMBER_DATE_ERRORS = {"eomonth": ("8116", "argument 1 of eomonth"), "datetrunc": ("8116", "argument 2 of datetrunc"),
                      "todatetimeoffset": ("206", "argument 1 of todatetimeoffset (operand type clash with datetime2)")}


def _date_arguments(root):
    """(function name, call, slot holder, slot key, index) of each datetime argument of a date function of the
    user's text: DATEPART (also weekday, week, iso_week), YEAR, MONTH, DAY, DATEDIFF, DATEDIFF_BIG, DATENAME, the
    functions that SQL Server rejects a number in (EOMONTH, DATETRUNC, TODATETIMEOFFSET), and the value of FORMAT.
    The holder is the parser
    wrapper (TsOrDsToDate, TimeStrToTime) when there is one, else the call. The date of DATEADD is one too (not the
    DATEADD that SQLGlot makes inside EOMONTH(x, n))."""
    def slot(name, call, holder, key, index=None):
        value = holder.args.get(key) if index is None else holder.expressions[index]
        if isinstance(value, WRAPPERS):
            return name, call, value, "this", None
        return name, call, holder, key, index

    for node in list(root.find_all(exp.Extract, exp.Year, exp.Month, exp.Day, exp.DateDiff, exp.DateAdd,
                                   exp.Anonymous, exp.LastDay, exp.TimestampTrunc, exp.NumberToStr)):
        if isinstance(node, exp.Extract):
            yield slot("datepart", node, node, "expression")
        elif isinstance(node, (exp.Year, exp.Month, exp.Day)):
            yield slot(type(node).__name__.lower(), node, node, "this")
        elif isinstance(node, exp.DateDiff):
            for key in ("expression", "this"):
                yield slot("datediff", node, node, key)
        elif isinstance(node, exp.DateAdd):
            if not (isinstance(node.parent, exp.LastDay) and isinstance(node.this, WRAPPERS)):
                yield slot("dateadd", node, node, "this")
        elif isinstance(node, exp.LastDay):
            inner = node.this
            if isinstance(inner, exp.DateAdd) and isinstance(inner.this, WRAPPERS):
                yield slot("eomonth", node, inner, "this")
            else:
                yield slot("eomonth", node, node, "this")
        elif isinstance(node, exp.TimestampTrunc):
            yield slot("datetrunc", node, node, "this")
        elif tsql_name(node) == "DATENAME" and len(node.expressions) == 2:
            yield slot("datename", node, node, "expressions", 1)
        elif tsql_name(node) == "TODATETIMEOFFSET" and node.expressions:
            yield slot("todatetimeoffset", node, node, "expressions", 0)
        elif tsql_name(node) == FORMAT_NAME and node.expressions:
            yield slot("format", node, node, "expressions", 0)
        elif isinstance(node, exp.NumberToStr):
            yield slot("format", node, node, "this")


def _format_value_refused(value, call, rc):
    """True after the refusal of a FORMAT value: a time (R36: .NET reads its pattern as a TimeSpan format, where hh is
    00 to 23 and a bare ':' gives NULL) and a value of another type than a number, a date or a datetime (Msg 8116)."""
    if text_kind(value, rc)[0] == "time":
        rc.refuse("R36", node=call, message=REFUSAL_VARIANTS["R36_time"])
        return True
    dtype = rc.type_of(value)
    if is_untyped_null(value) or not str_literal(value) and (
            dtype is None or tsql_types.kind_of(value) in FORMAT_KINDS):
        return False
    rc.refuse("R25", node=call, detail="SQL Server raises Msg 8116 for a %s value of argument 1 of format" % (
        "varchar" if str_literal(value) else dtype_text(dtype).split("(")[0]))
    return True


def _days_from_zero(value):
    new = exp.DateAdd(this=exp.Literal.number(0), expression=value, unit=exp.Var(this="DAY"))
    new.type = build_type("datetime")
    return new


def _as_datetime2(value):
    new = exp.Cast(this=value, to=build_type("datetime2(7)"))
    new.type = build_type("datetime2(7)")
    return new


def date_parameter_casts(root, rc):
    """SQL Server converts a bit, int, float, decimal or
    money value of a datetime argument to datetime, as ``CAST(x AS datetime)`` does (DATEPART(year, 40000E0) is 2009,
    DAY(1E0) is 2, DATEDIFF(day, 0, 1E0) is 1, DATEPART(year, rating) of 4.5 is 1900, DATENAME(month, 40000) is
    July, measured); the targets read the number itself (ORA-30076, ORA-00932; PostgreSQL extract(unknown, double
    precision) does not exist). An integer literal is the datetime of its whole days now (``_number_as_datetime``, as
    DATEADD and SQLGlot's DATEDIFF start date do; Msg 8115 outside the range: R50). Another integer value is
    DATEADD(day, x, 0), the same whole days (``_days_from_zero``). A bit, float, decimal or money value gets the CAST of
    the edge pass (context "argument"), which the conversion owner lowers through the D21 plan of the target
    finalizer where the conversion table certifies its key, and refuses (R25) where it does not. EOMONTH and
    DATETRUNC raise Msg 8116 for a number, TODATETIMEOFFSET Msg 206 (measured): R25. The date of DATEADD keeps the
    fold of an integer literal in ``_dateadd``; its other numbers take the CAST too (the day number of
    T0 + n * INTERVAL '1 day' kept neither the 1/300 s grid nor the range: DATEADD(day, 0, @f) of 0.1234567 was
    02:57:46.65888 on PostgreSQL, 02:57:46.660 on SQL Server; a decimal literal rounded its ticks half to even). The
    value of FORMAT has its own types (``_format_value_refused``); it is read here because P8 makes a datetime2 of a
    text literal."""
    changed = False
    target = build_type("datetime")
    for name, call, holder, key, index in list(_date_arguments(root)):
        value = holder.args.get(key) if index is None else holder.expressions[index]
        if not isinstance(value, exp.Expression) or value.parent is None or made(call):
            continue
        bare = value
        while isinstance(bare, exp.Paren):
            bare = bare.this
        if name == "format":
            if _format_value_refused(bare, call, rc):
                return changed
            continue
        number = tsql_types.kind_of(bare)
        if name == "todatetimeoffset" and number == "text" and literal_text(bare) is None \
                and rc.type_of(bare).this != T.TEXT:
            wrap_in_place(value, _as_datetime2)
            changed = True
        if number not in NUMBER_DATE_KINDS:
            continue
        if name in NUMBER_DATE_ERRORS:
            msg, where = NUMBER_DATE_ERRORS[name]
            rc.refuse("R25", node=call, detail="SQL Server raises Msg %s for a %s value of %s" % (msg, number, where))
            return changed
        if _int_value(bare) is not None and name == "dateadd":
            continue
        if _int_value(bare) is not None:
            folded = _number_as_datetime(bare, rc)
            if folded is None:
                return changed
            value.replace(folded)
        elif number == "int":
            wrap_in_place(value, _days_from_zero)
        else:
            wrap_in_place(value, lambda v: tsql_edges.implicit_cast(v, target, "argument"))
        changed = True
    return changed


def _int_count(node, n, rc, function="dateadd"):
    """True (after R25) when the number ``n`` of DATEADD or EOMONTH is a literal that SQL Server cannot convert to its
    int argument (Msg 8115 past the int range after the truncation of a fraction, Msg 232 for a float literal) or a
    text (Msg 8116)."""
    if str_literal(n) or rc.type_of(n) is not None and rc.type_of(n).this in TEXT_TYPES:
        rc.refuse("R25", node=node, detail="SQL Server raises an error here (Msg 8116: argument data type varchar is "
                                           "invalid for the number of %s)" % function)
        return True
    value = _number(n)
    if value is not None and not in_int_range(value):
        rc.refuse("R25", node=node, detail="SQL Server raises an error here (Msg 8115: arithmetic overflow error "
                                           "converting the number %s of %s to data type int)" % (n.sql()[:40], function))
        return True
    return False


def _text_typed(node, rc):
    """True for a value of a T-SQL text type (the type owner)."""
    dtype = rc.type_of(node)
    return dtype is not None and dtype.this in TEXT_TYPES


def _dateadd(node, part, rc):
    if _int_count(node, node.expression, rc):
        return None
    x = _value(node.this, rc)
    if _is_number(x, rc):
        if _int_value(x) is None:
            rc.refuse("R25", node=node, detail="DATEADD of a number date that no conversion took (SQL Server converts "
                                               "it to datetime as CAST does)")
            return None
        x = _number_as_datetime(x, rc)
        if x is None:
            return None
    n = node.expression
    kind, digits = kind_of(x, rc)
    if kind is None and not str_literal(x) and _text_typed(x, rc):
        rc.refuse("R25", node=node, detail="DATEADD of a text value that is no literal (SQL Server converts the text "
                                           "to datetime with its own parse on every row)")
        return None
    if kind == "time":
        _refuse_time(rc, node)
        return None
    if kind == "datetimeoffset":
        rc.refuse("R25", node=node, detail="DATEADD on a datetimeoffset value")
        return None
    if kind is None:
        kind, digits = "datetime", 3
    if kind == "date" and part not in MONTH_PARTS and part not in DAY_PARTS:
        rc.refuse("R25", node=node, detail="DATEADD(%s) on a date value (SQL Server Msg 9810)" % part)
        return None
    if kind in DATEADD_FINEST and _finer_than(part, DATEADD_FINEST[kind], kind, digits):
        _refuse_9810(rc, node, part, "dateadd", kind)
        return None
    out = _dateadd_sql(x, part, kind, digits, n, rc)
    if out is None:
        return None
    if part in ("second",) + FRACTION_ORDER and kind == "smalldatetime":
        # smalldatetime + seconds or milliseconds is rounded to the minute (SQL Server 2022 measured)
        out = _node(_o_smalldatetime(out) if rc.oracle else _p_smalldatetime(out), "smalldatetime", atomic=True,
                    ora="DATE")
    finer = part in FRACTION_WIDTH and FRACTION_WIDTH[part] > digits
    if kind == "datetime2" and finer and not (rc.postgres and part == "nanosecond"):
        # a part finer than the precision: the sum is rounded half up to the precision
        out = _node(ts_round(out, digits, rc), type_text(kind, digits), atomic=True, ora="TIMESTAMP")
    out = _range_guard(out, kind, digits, rc)
    stored = stored_digits(x, rc) if kind == "datetime" else None
    if stored and part not in FRACTION_PARTS:
        out.meta["tsql_stored"] = stored  # a PostgreSQL timestamp plus whole units keeps its microseconds
    return out


# the years of a type (SQL Server Msg 517 outside them in DATEADD)
YEAR_RANGE = {"date": (1, 9999), "datetime2": (1, 9999), "datetime": (1753, 9999)}


def _range_guard(out, kind, digits, rc):
    """A date value past the range of its type raises an error of the overflow class where SQL Server raises Msg 517
    (DATEADD) or Msg 8115 (datetime + n): the value plus 0, where a value outside the range makes the 0 an out-of-range
    integer (PostgreSQL integer out of range, Oracle ORA-01438). Every type on both targets: PostgreSQL keeps any year,
    and Oracle returned a DATE or TIMESTAMP of the year 10741, -171 or 0 for a date or datetime2. The test reads the
    year; for a smalldatetime the two exact bounds, because its range ends within the year 2079."""
    outside = _outside(out, kind)
    if outside is None:
        return out
    return _node(_guarded(out, outside, kind, rc), type_text(kind, digits), ora=out.meta_get("tsql_ora"))


def _outside(out, kind):
    if kind == "smalldatetime":
        return ["CASE WHEN ", out, " < TIMESTAMP '1900-01-01 00:00:00' OR ", out,
                " > TIMESTAMP '2079-06-06 23:59:00' THEN 1 ELSE 0 END"]
    if kind not in YEAR_RANGE:
        return None
    low, high = YEAR_RANGE[kind]
    centre, half = (low + high) / 2, (high - low) / 2
    fmt = lambda v: ("%d" % v) if v == int(v) else ("%.1f" % v)  # noqa: E731
    return ["GREATEST(ABS(EXTRACT(YEAR FROM ", out, ") - ", fmt(centre), ") - ", fmt(half), ", 0)"]


def _guarded(out, outside, kind, rc):
    if rc.oracle:
        return [out, " + NUMTODSINTERVAL(CAST(", outside, " * 10000000000 AS NUMBER(10)), 'SECOND')"]
    if kind == "date":
        return [out, " + CAST(", outside, " * 3000000000 AS INT)"]
    return [out, " + CAST(", outside, " * 3000000000 AS INT) * INTERVAL '0 second'"]


def _on_ticks(x, rc):
    return _grid_value(x, rc) and not (rc.oracle and ora_storage(x, rc, "datetime", only_known=True) == "DATE")


def _tick_step(count):
    if isinstance(count, list):
        count = ["CAST(", count, " AS NUMERIC)"]
    return ["ROUND(", count, " * 0.3) / 300"]


def _dateadd_sql(x, part, kind, digits, n, rc):
    count = _count(n, rc)
    ticks = _tick_step(count) if part == "millisecond" and _grid_value(x, rc) else None
    tsql_type = type_text(kind, digits)
    storage = ora_storage(x, rc, kind)
    if rc.oracle:
        if part in MONTH_PARTS:
            return _node(o_add_months(x, _times(MONTH_PARTS[part], count)), tsql_type, ora=storage)
        if part in DAY_PARTS:
            return _node([x, " + NUMTODSINTERVAL(", _times(DAY_PARTS[part], count), ", 'DAY')"], tsql_type,
                         ora=storage)
        if part in SECOND_PARTS:
            return _node([x, " + NUMTODSINTERVAL(", count, ", '%s')" % SECOND_PARTS[part]], tsql_type, ora=storage)
        if part == "nanosecond":
            # SQL Server rounds the nanoseconds half away from zero to 100 ns ticks first (49 ns adds 0, 50 ns 1)
            step = ["ROUND(", count, " / 100) / 10000000"]
        else:
            step = ticks or [count, " / %d" % FRACTION_PARTS[part]]
        added = ["CAST(", x, " AS TIMESTAMP(9)) + NUMTODSINTERVAL(", step, ", 'SECOND')"]
        if kind == "datetime":
            return _node(o_dt_round(_node(added)), tsql_type, atomic=True, ora="TIMESTAMP")
        return _node(added, tsql_type, ora="TIMESTAMP")
    if part == "nanosecond":
        # 100 ns ticks (rounded half away from zero), then the precision (at most 6 digits; 7 is cut, W09)
        seconds = ["EXTRACT(SECOND FROM ", x, ") + ROUND(", n, " / 100.0) / 10000000"]
        if digits >= 7:
            rc.warn("W09", rule="D03")
            seconds = ["TRUNC(", seconds, ", 6)"]
        else:
            seconds = ["ROUND(", seconds, ", %d)" % digits]
        return _node(["(DATE_TRUNC('minute', ", x, ") + ", seconds, " * INTERVAL '1 second')"], tsql_type,
                     atomic=True)
    else:
        added = [x, " + ", ticks or count, " * INTERVAL '%s'" % PG_UNIT["second" if ticks else part]]
    if kind == "date":
        return _node(["CAST(", _node(added), " AS DATE)"], tsql_type, atomic=True)
    if kind == "datetime" and part in FRACTION_PARTS:
        return _node(p_dt_round(_node(added)), tsql_type, atomic=True)
    return _node(added, tsql_type)


def d02_dateadd(node, rc):
    """D02: DATEADD(year | quarter | month, n, x) (month ends as T-SQL)."""
    part = part_of(node.args.get("unit"))
    if part not in MONTH_PARTS or isinstance(node.parent, exp.LastDay):
        return None
    return _dateadd(node, part, rc)


def d03_dateadd(node, rc):
    """D03: DATEADD(day | dayofyear | weekday | week | hour | minute | second | ms | us | ns, n, x)."""
    part = part_of(node.args.get("unit"))
    if part in MONTH_PARTS:
        return None
    if part not in DAY_PARTS and part not in SECOND_PARTS and part not in FRACTION_PARTS:
        rc.refuse("R25", node=node, detail="DATEADD with the date part %s" % (part or node.args.get("unit")))
        return None
    return _dateadd(node, part, rc)


# -- D04, D21: date arithmetic ------------------------------------------------------------------------------------------

def _is_number(node, rc, bit=False):
    dtype = rc.type_of(node)
    return _number(node) is not None or (dtype is not None and (dtype.this in NUMERIC_TYPES
                                                                 or (bit and dtype.this == T.BIT)))


GRID_KINDS = ("datetime", "smalldatetime")
DAY_KINDS = GRID_KINDS + ("date", "datetime2", "time", "datetimeoffset")


def _operand(node, rc):
    node = unparen(node)
    kind, digits = kind_of(node, rc)
    if kind is not None:
        return kind, digits
    if is_untyped_null(node):
        return None, None
    if _is_number(node, rc, bit=True):
        return "number", None
    if str_literal(node) or _text_typed(node, rc):
        return "varchar", None
    dtype = rc.type_of(node)
    return (dtype_text(dtype) if dtype is not None else None), None


def _date_arithmetic(node, rc):
    """The rule id of ``a + b`` and ``a - b`` with a date or time side, the one owner of these pairs: "D04" for a
    datetime or smalldatetime and a number of days, and for the sum of a datetime and a second datetime or
    smalldatetime, "D21" for datetime - datetime, and None after a refusal, for a NULL, for an operand of unknown type
    and for a node without a date side. SQL Server has no + and - for a date, datetime2, time or datetimeoffset value
    (R43). It converts a text and a number to datetime beside a datetime value (``_datetime_operands``); the targets
    read '1' as one second or one day, and '2024-01-01' as an interval or a number (R25)."""
    (left, left_digits), (right, right_digits) = _operand(node.this, rc), _operand(node.expression, rc)
    sides = (left, right)
    if made(node) or None in sides or not any(side in DAY_KINDS for side in sides):
        return None
    plus = isinstance(node, exp.Add)
    if right == "number" and left in GRID_KINDS or plus and left == "number" and right in GRID_KINDS:
        return "D04"
    if left in GRID_KINDS and right in GRID_KINDS and (not plus or "datetime" in sides):
        return "D04" if plus else "D21"
    if "number" in sides and not any(side in GRID_KINDS for side in sides):
        rc.refuse("R43", node=node, message=REFUSAL_VARIANTS["R43_number"].format(
            type=type_text(right, right_digits) if left == "number" else type_text(left, left_digits)))
    elif any(side in DAY_KINDS and side not in GRID_KINDS for side in sides):
        rc.refuse("R43", node=node, message=REFUSAL_VARIANTS["R43_dates"].format(
            left=left, right=right, operator="add" if plus else "subtract", function="DATEADD" if plus else "DATEDIFF"))
    else:
        rc.refuse("R25", node=node, detail="%s %s %s: SQL Server converts the two operands to datetime and counts from "
                                           "1900-01-01. Use DATEADD%s" % (
                                               left, "+" if plus else "-", right, "" if plus else
                                               " or DATEDIFF, or CAST each operand to datetime"))
    return None


def _datetime_operands(node, rc):
    """The operands that SQL Server converts to datetime beside a datetime value, converted in the tree: a text literal,
    the NULL of a text type, and the number of number - datetime (whole days, or the CAST of another number)."""
    kinds = {key: _operand(node.args[key], rc)[0] for key in ("this", "expression")}
    for key, other in (("this", "expression"), ("expression", "this")):
        value = unparen(node.args[key])
        if made(node) or kinds[other] != "datetime":
            continue
        if kinds[key] == "varchar" and _text_null(value, rc):
            node.set(key, _typed_null("datetime", 3, rc))
        elif kinds[key] == "varchar" and literal_text(value) is not None:
            literal = _parse(literal_text(value), "datetime", 3, None, rc.session.get("dateformat", "mdy"), rc,
                             safe=False, node=node)
            if literal is None:
                return False
            node.set(key, literal)
        elif kinds[key] == "number" and key == "this" and isinstance(node, exp.Sub):
            whole = _number_as_datetime(value, rc) if _int_value(value) is not None else \
                _days_from_zero(value) if tsql_types.kind_of(value) == "int" else \
                exp.Cast(this=value, to=build_type("datetime"))
            if whole is None:
                return False
            node.set(key, whole)
    return True


def d04_pairs(node, rc):
    """D04 in P8: the converted operands (``_datetime_operands``) and the refusals of ``_date_arithmetic``, before X11
    reads the Oracle text of a time value as a text."""
    if _datetime_operands(node, rc):
        _date_arithmetic(node, rc)
    return None


UNROUNDED = "unrounded"


def _on_grid(moved, exact, stored, rc, kind="datetime"):
    """A sum or difference of datetime values: on the grid of 1/300 s when ``exact`` is False and no side has
    ``stored`` digits, in the range of ``kind``, with the stored digits of a PostgreSQL timestamp."""
    if exact or stored:
        moved = ["CAST(", moved, " AS TIMESTAMP(3))"] if rc.oracle else ["(", moved, ")"]
        out, forms = moved, None
    else:
        moved = ["(", moved, ")"]
        out, forms = dt_round(moved, rc), {UNROUNDED: _guarded(moved, _outside(moved, kind), kind, rc)}
    out = _node(_guarded(out, _outside(moved, kind), kind, rc), kind, ora="TIMESTAMP" if rc.oracle else None,
                forms=forms)
    if stored:
        out.meta["tsql_stored"] = stored  # the difference of PostgreSQL timestamps keeps its microseconds
    return out


def _datetime_sum(a, b, rc):
    stored = max(stored_digits(a, rc) or 0, stored_digits(b, rc) or 0)
    exact = rc.oracle and all(ora_storage(unparen(side), rc, only_known=True) == "DATE" for side in (a, b))
    left, right = (_ts(a), _ts(b)) if rc.oracle else (a, b)
    return _on_grid([left, " + (", right, " - TIMESTAMP '1900-01-01 00:00:00')"], exact, stored, rc)


def d04_add(node, rc):
    """D04: datetime +/- n days (fractions allowed). SQL Server converts n to the type of the datetime value (the
    datetime grid of 1/300 s, or the minute of a smalldatetime) and adds it, and raises Msg 8115 when the sum leaves
    the range of the type; a fraction of a day is its nearest number of steps of 1/300 s. Oracle DATE + an integer n
    is the T-SQL meaning; another n adds
    NUMTODSINTERVAL to the TIMESTAMP(9) of the value, rounded to the grid of the type (a DATE kept only whole
    seconds); PostgreSQL ``x + n * INTERVAL '1 day'`` (a bit n is its integer), rounded the same way. The range: a
    smalldatetime outside 1900-01-01 .. 2079-06-06 23:59 and a datetime outside the years 1753 .. 9999 raise an
    error of the overflow class (``_range_guard``). ``_date_arithmetic`` gives the pairs."""
    if _date_arithmetic(node, rc) != "D04":
        return None
    x, n = node.this, node.expression
    kind, digits = _operand(x, rc)
    if kind == "number":
        x, n = n, x
        kind, digits = _operand(x, rc)
    elif _operand(n, rc)[0] in GRID_KINDS:
        return _datetime_sum(x, n, rc)
    op = " + " if isinstance(node, exp.Add) else " - "
    stored = stored_digits(x, rc)
    dtype = rc.type_of(n)
    whole = _int_value(n) is not None or (dtype is not None and (dtype.this in INT_TYPES or dtype.this == T.BIT))
    if rc.postgres and dtype is not None and dtype.this == T.BIT:
        n = _node(["CAST(", n, " AS INT)"], "int", atomic=True)
    count, unit = n, "day"
    if not whole and kind == "datetime":
        count, unit = ["ROUND(", n, " * 25920000) / 300"], "second"
    if rc.oracle:
        storage = ora_storage(x, rc, kind)
        if storage == "DATE" and whole:
            out = _node([x, op, n], type_text(kind, digits), ora="DATE")
        else:
            out = _node(["CAST(", x, " AS TIMESTAMP(9))", op, "NUMTODSINTERVAL(", count, ", '%s')" % unit.upper()],
                        type_text(kind, digits), ora="TIMESTAMP")
    else:
        out = _node([x, op, count, " * INTERVAL '1 %s'" % unit], type_text(kind, digits))
    if not whole:
        grid = _node(dt_round(out, rc), "datetime", atomic=True, ora="TIMESTAMP")
        if kind == "smalldatetime":
            out = _node(_o_smalldatetime(grid) if rc.oracle else _p_smalldatetime(grid), "smalldatetime",
                        atomic=True, ora="DATE")
        else:
            out = grid
    out = _range_guard(out, kind, digits, rc)
    if stored:
        out.meta["tsql_stored"] = stored  # a PostgreSQL timestamp plus days keeps its microseconds
    return out


def d21_sub(node, rc):
    """D21: datetime - datetime is a datetime (1900-01-01 plus the difference). ``_date_arithmetic`` gives the pairs.
    The shown milliseconds of a value are less than half a step of 1/300 s from the value, so the difference rounded to
    the grid is the exact number of steps; stored digits and whole seconds need no rounding. A result outside the years
    of datetime raises (``_range_guard``). An Oracle value of unknown storage can be a TIMESTAMP, whose difference is an
    interval: only two known DATE values are subtracted as days."""
    if _date_arithmetic(node, rc) != "D21":
        return None
    a, b = node.this, node.expression
    kinds = [_operand(side, rc)[0] for side in (a, b)]
    stored = max(stored_digits(a, rc) or 0, stored_digits(b, rc) or 0)
    whole = kinds == ["smalldatetime", "smalldatetime"]
    kind = "smalldatetime" if whole else "datetime"
    if rc.oracle:
        if all(ora_storage(unparen(side), rc, only_known=True) == "DATE" for side in (a, b)):
            whole, difference = True, ["NUMTODSINTERVAL(", a, " - ", b, ", 'DAY')"]
        else:
            difference = ["(", _ts(a), " - ", _ts(b), ")"]
    else:
        difference = ["(", a, " - ", b, ")"]
    return _on_grid(["TIMESTAMP '1900-01-01 00:00:00' + ", difference], whole, stored, rc, kind)


# -- D05: DATEDIFF ------------------------------------------------------------------------------------------------------

OVERFLOW_PARTS = ("minute", "second", "millisecond", "microsecond", "nanosecond")


def d05_datediff(node, rc):
    """D05: DATEDIFF / DATEDIFF_BIG(part, a, b) counts the boundaries between a and b. DATEDIFF of a part
    that can pass the int range raises where SQL Server raises Msg 535. SQL Server counts the boundaries of
    a datetimeoffset value in UTC, so both targets read its UTC time. Two time values are read on 1900-01-01
    for the hour and the smaller parts; a time beside another type, and the parts from the day, are R41."""
    out = _datediff(node, rc)
    part = part_of(node.args.get("unit"))
    if out is None or node.args.get("big_int") or part not in OVERFLOW_PARTS:
        return out
    # an error of the overflow class (as Msg 535): PostgreSQL integer out of range of the int cast itself; Oracle
    # ORA-01438 of a one-digit number
    if rc.postgres:
        return _node(["CAST(", out, " AS INT)"], "int", atomic=True)
    return _node(["CASE WHEN ", out, " NOT BETWEEN -2147483648 AND 2147483647 THEN CAST(", out, " AS NUMBER(1)) "
                  "ELSE ", out, " END"], "int", atomic=True)


def _o_fraction(x, scale, rc):
    if scale > 1 and _on_ticks(x, rc):
        return ["FLOOR(ROUND(EXTRACT(SECOND FROM ", _ts(x), ") * 300) * %d / 300)" % scale]
    return ["FLOOR(EXTRACT(SECOND FROM ", _ts(x), ")", " * %d" % scale if scale > 1 else "", ")"]


def _p_ticks(read, x, scale):
    return ["FLOOR(ROUND(", read, x, ") * 300) * %d / 3.000)" % (scale // 100)]


def _datediff(node, rc):
    part = part_of(node.args.get("unit"))
    a, b = _value(node.expression, rc), _value(node.this, rc)
    if _text_read(a, rc, node, "DATEDIFF") or _text_read(b, rc, node, "DATEDIFF"):
        return None
    kinds = {kind_of(a, rc)[0], kind_of(b, rc)[0]}
    if kinds == {"time"} and (part == "hour" or part in OVERFLOW_PARTS):
        a, b = _time_1900(a, rc), _time_1900(b, rc)
    elif "time" in kinds:
        _refuse_time(rc, node)
        return None
    part = "day" if part in ("dayofyear", "weekday") else part
    tsql_type = "bigint" if node.args.get("big_int") else "int"
    if part not in ("year", "quarter", "month", "day", "week", "hour", "minute", "second", "millisecond",
                    "microsecond", "nanosecond"):
        rc.refuse("R25", node=node, detail="DATEDIFF with the date part %s" % (part or node.args.get("unit")))
        return None
    if rc.postgres:
        a, b = (_instant(_node(["(", v, " AT TIME ZONE 'UTC')"], "datetime2(6)", atomic=True, ora="TIMESTAMP"))
                if kind_of(v, rc)[0] == "datetimeoffset" else v for v in (a, b))
    if rc.oracle:
        # SQL Server counts the boundaries of a datetimeoffset value in UTC (a datetime2 next to it is +00:00);
        # Oracle TRUNC reads the local fields of a TIMESTAMP WITH TIME ZONE
        if "TSTZ" in (ora_storage(a, rc), ora_storage(b, rc)):
            a, b = (_node(["SYS_EXTRACT_UTC(", v, ")"], "datetime2(7)", atomic=True, ora="TIMESTAMP")
                    if ora_storage(v, rc) == "TSTZ" else v for v in (a, b))
        if part == "year":
            return _node(["EXTRACT(YEAR FROM ", b, ") - EXTRACT(YEAR FROM ", a, ")"], tsql_type)
        if part == "quarter":
            return _node(["MONTHS_BETWEEN(TRUNC(", b, ", 'Q'), TRUNC(", a, ", 'Q')) / 3"], tsql_type)
        if part == "month":
            return _node(["MONTHS_BETWEEN(TRUNC(", b, ", 'MM'), TRUNC(", a, ", 'MM'))"], tsql_type, atomic=True)
        if part == "day":
            return _node(["TRUNC(", b, ") - TRUNC(", a, ")"], tsql_type)
        if part == "week":
            return _node(["(TRUNC(", b, " + 1, 'IW') - TRUNC(", a, " + 1, 'IW')) / 7"], tsql_type)
        if part == "hour":
            return _node(["ROUND((TRUNC(", b, ", 'HH24') - TRUNC(", a, ", 'HH24')) * 24)"], tsql_type, atomic=True)
        if part == "minute":
            return _node(["ROUND((TRUNC(", b, ", 'MI') - TRUNC(", a, ", 'MI')) * 1440)"], tsql_type, atomic=True)
        k = FRACTION_PARTS.get(part, 1)
        return _node(["ROUND((TRUNC(", b, ", 'MI') - TRUNC(", a, ", 'MI')) * %d) + " % (86400 * k),
                      _o_fraction(b, k, rc), " - ", _o_fraction(a, k, rc)], tsql_type)
    cast = tsql_type.upper()
    if part == "year":
        return _node(["CAST(EXTRACT(YEAR FROM ", b, ") - EXTRACT(YEAR FROM ", a, ") AS %s)" % cast], tsql_type,
                     atomic=True)
    if part in ("quarter", "month"):
        unit, k = ("QUARTER", 4) if part == "quarter" else ("MONTH", 12)
        return _node(["CAST((EXTRACT(YEAR FROM ", b, ") * %d + EXTRACT(%s FROM " % (k, unit), b,
                      ")) - (EXTRACT(YEAR FROM ", a, ") * %d + EXTRACT(%s FROM " % (k, unit), a, ")) AS %s)" % cast],
                     tsql_type, atomic=True)
    if part in ("day", "week"):
        out = _node(["CAST(", b, " AS DATE) - CAST(", a, " AS DATE)"] if part == "day" else
                    ["((CAST(", b, " AS DATE) - CAST(EXTRACT(DOW FROM ", b, ") AS INT)) - (CAST(", a,
                     " AS DATE) - CAST(EXTRACT(DOW FROM ", a, ") AS INT))) / 7"], tsql_type)
        return _node(["CAST(", out, " AS BIGINT)"], tsql_type, atomic=True) if tsql_type == "bigint" else out
    on_ticks = [part in FRACTION_PARTS and _on_ticks(side, rc) for side in (b, a)]
    if part == "nanosecond" and not all(on_ticks):
        rc.warn("W09", rule="D05")
    if any(on_ticks):
        scale = FRACTION_PARTS[part]
        unit = "microseconds" if part == "nanosecond" else P_TRUNC[part]
        counts = [_p_ticks("EXTRACT(EPOCH FROM ", side, scale) if ticks else
                  ["EXTRACT(EPOCH FROM DATE_TRUNC('%s', " % unit, side, ")) * %d" % scale]
                  for side, ticks in zip((b, a), on_ticks)]
        return _node(["CAST(", counts[0], " - ", counts[1], " AS BIGINT)"], tsql_type, atomic=True)
    unit = P_TRUNC["microsecond" if part == "nanosecond" else part]
    scale = " * %d" % FRACTION_PARTS[part] if part in FRACTION_PARTS else {"hour": " / 3600", "minute": " / 60"}.get(
        part, "")
    return _node(["CAST((EXTRACT(EPOCH FROM DATE_TRUNC('%s', " % unit, b, ")) - EXTRACT(EPOCH FROM DATE_TRUNC('%s', "
                  % unit, a, ")))", scale, " AS %s)" % (cast if part == "hour" else "BIGINT")], tsql_type, atomic=True)


# -- D06, D07, D08: DATEPART, YEAR, MONTH, DAY ---------------------------------------------------------------------------

def o_weekday(x, datefirst):
    """Oracle weekday under DATEFIRST (independent of NLS_TERRITORY, unlike TO_CHAR(x, 'D'))."""
    return ["(MOD(TRUNC(", x, ") - TRUNC(", x, ", 'IW') + %d, 7) + 1)" % (8 - datefirst)]


def p_weekday(x, datefirst):
    if datefirst == 7:
        return ["CAST(EXTRACT(DOW FROM ", x, ") + 1 AS INT)"]
    return ["(MOD(CAST(EXTRACT(DOW FROM ", x, ") AS INT) + %d, 7) + 1)" % (7 - datefirst)]


def o_time_part(part, x):
    """Oracle DATEPART of a TIME value, read from its D15 text hh:mi:ss[.fraction]."""
    if part in ("hour", "minute", "second"):
        return ["TO_NUMBER(SUBSTR(", x, ", %d, 2))" % {"hour": 1, "minute": 4, "second": 7}[part]]
    return ["CASE WHEN ", x, " IS NOT NULL THEN TO_NUMBER(RPAD(NVL(SUBSTR(", x, ", 10), '0'), %d, '0')) END"
            % FRACTION_WIDTH[part]]


TZOFFSET_ERROR_KINDS = ("date", "datetime", "smalldatetime")
TEXT_READ_DETAIL = ("%s of a text value that is not a literal: SQL Server reads the text with its own parse rules (as "
                    "datetimeoffset, with its offset), PostgreSQL has no such function of a text and Oracle reads it "
                    "with the session format. Convert the text to datetime2 or datetimeoffset with CAST first")


def _text_read(x, rc, node, what):
    """R25 and True when a D rule reads the value ``x`` of a text type that is not a literal as a date (DATEPART,
    DATENAME, YEAR, MONTH, DAY, DATEDIFF, EOMONTH, DATETRUNC; DATEADD has its own text). Measured on SQL Server
    2022: DATEPART(hour, ISNULL(CAST(NULL AS varchar(40)), CAST('2024-01-01
    01:00:00.123456 +08:00' AS datetimeoffset(7)))) is 1, PostgreSQL raised "function pg_catalog.extract(unknown,
    character varying) does not exist" and Oracle ORA-01843; DATEPART(tzoffset, ..) of such a text is 480, both
    targets gave 0; DATEDIFF(hour, d.s, ..) of the text '2024-01-01 01:00:00 +08:00' is 19, PostgreSQL raised and
    Oracle ORA-00932; DATEDIFF(day, ..) of '02/03/2024' under SET DATEFORMAT dmy is 1, PostgreSQL gave 29."""
    if kind_of(x, rc)[0] is None and not str_literal(x) and _text_typed(x, rc):
        rc.refuse("R25", node=node, detail=TEXT_READ_DETAIL % what)
        return True
    return False


def _of_value(x, delta, pieces):
    """PostgreSQL: ``pieces``, the offset of the datetimeoffset value ``x`` read from its delta form, or NULL for a NULL
    value: the interval of a fixed offset does not name the value."""
    wall = _form(x, "wall")
    if any(isinstance(piece, exp.Expression) for piece in delta) or not any(
            isinstance(piece, exp.Expression) for piece in wall or ()):
        return pieces
    return ["CASE WHEN ", wall, " IS NOT NULL THEN ", pieces, " END"]


def _part_refused(function, part, kind, rc, node):
    """R25 and True for a date part that the type ``kind`` does not have (SQL Server Msg 9810), in DATEPART, DATENAME
    and DATETRUNC."""
    clock = part in TIME_OF_DAY_PARTS
    if kind == "time" and not clock or kind == "date" and clock \
            or part == "tzoffset" and kind in TZOFFSET_ERROR_KINDS:
        rc.refuse("R25", node=node, detail="%s(%s) of a %s value (SQL Server Msg 9810)" % (function, part, kind))
        return True
    return False


def datepart_sql(part, x, rc, node=None):
    """D06-D08 pieces of DATEPART(part, x) (with tzoffset). DATEPART(tzoffset) of a
    date, datetime or smalldatetime value raises Msg 9810 on SQL Server 2022 (measured; datetime2 gives 0, and a text
    literal gives the offset of its text, 0 when it has none): R25. DATEPART and DATENAME of hour, minute, second or a
    fraction of a date value raise Msg 9810 too (measured: DATEPART(hour,
    CAST('2024-01-01' AS date)), of a date column, a date variable and a CASE of date values; NULL for a NULL value;
    Oracle gave 0, PostgreSQL its own error): R25, as for a time value."""
    datefirst = rc.session.get("datefirst", 7)
    kind = kind_of(x, rc)[0]
    if _text_read(x, rc, node, "DATEPART(%s)" % part):
        return None
    if _part_refused("DATEPART", part, kind, rc, node):
        return None
    if rc.oracle:
        if kind == "time":
            return o_time_part(part, x)
        if part in ("year", "month", "day"):
            local = _ts(x) if ora_storage(x, rc, kind) == "TSTZ" else x
            return ["EXTRACT(%s FROM " % part.upper(), local, ")"]
        if part == "quarter":
            return ["TO_NUMBER(TO_CHAR(", x, ", 'Q'))"]
        if part == "dayofyear":
            return ["TO_NUMBER(TO_CHAR(", x, ", 'DDD'))"]
        if part == "weekday":
            return o_weekday(x, datefirst)
        if part == "week":
            jan1 = ["TRUNC(", x, ", 'YYYY')"]
            return ["(FLOOR((TRUNC(", x, ") - ", jan1, " + ", o_weekday(jan1, datefirst), " - 1) / 7) + 1)"]
        if part == "iso_week":
            return ["TO_NUMBER(TO_CHAR(", x, ", 'IW'))"]
        if part in ("hour", "minute"):
            return ["EXTRACT(%s FROM " % part.upper(), _ts(x), ")"]
        if part == "second":
            return ["FLOOR(EXTRACT(SECOND FROM ", _ts(x), "))"]
        if part in FRACTION_PARTS:
            k = FRACTION_PARTS[part]
            return ["MOD(", _o_fraction(x, k, rc), ", %d)" % k]
        if part == "tzoffset":
            if kind == "datetimeoffset" and ora_storage(x, rc, kind) == "TSTZ":
                return ["(EXTRACT(TIMEZONE_HOUR FROM ", x, ") * 60 + EXTRACT(TIMEZONE_MINUTE FROM ", x, "))"]
            return ["CASE WHEN ", x, " IS NULL THEN NULL ELSE 0 END"]
        return None
    if part == "tzoffset":
        if kind != "datetimeoffset":
            return ["CASE WHEN ", x, " IS NULL THEN NULL ELSE 0 END"]
        delta = _form(x, "delta")
        if delta is not None:
            return _of_value(x, delta, ["CAST(EXTRACT(EPOCH FROM ", delta, ") / 60 AS INT)"])
        if isinstance(x, DateSql) and ora_storage(x, rc, kind) == "TSTZ":
            return ["CAST(EXTRACT(TIMEZONE FROM ", x, ") / 60 AS INT)"]
        rc.refuse("R42", node=node)
        return None
    on_ticks = part in FRACTION_PARTS and _on_ticks(x, rc)
    x = _pg_wall(x)
    if part in ("year", "month", "day", "quarter", "hour", "minute"):
        return ["CAST(EXTRACT(%s FROM " % part.upper(), x, ") AS INT)"]
    if part == "dayofyear":
        return ["CAST(EXTRACT(DOY FROM ", x, ") AS INT)"]
    if part == "weekday":
        return p_weekday(x, datefirst)
    if part == "week":
        jan1 = ["DATE_TRUNC('year', ", x, ")"]
        return ["CAST(FLOOR((EXTRACT(DOY FROM ", x, ") - 1 + ", p_weekday(jan1, datefirst), " - 1) / 7) + 1 AS INT)"]
    if part == "iso_week":
        return ["CAST(EXTRACT(WEEK FROM ", x, ") AS INT)"]
    if part == "second":
        return ["CAST(FLOOR(EXTRACT(SECOND FROM ", x, ")) AS INT)"]
    if on_ticks:
        return ["CAST(MOD(", _p_ticks("EXTRACT(SECOND FROM ", x, FRACTION_PARTS[part]), ", %d) AS INT)" % FRACTION_PARTS[part]]
    if part == "millisecond":
        return ["CAST(MOD(FLOOR(EXTRACT(MICROSECONDS FROM ", x, ") / 1000), 1000) AS INT)"]
    if part == "microsecond":
        return ["CAST(MOD(EXTRACT(MICROSECONDS FROM ", x, "), 1000000) AS INT)"]
    if part == "nanosecond":
        return ["CAST(MOD(EXTRACT(MICROSECONDS FROM ", x, "), 1000000) * 1000 AS INT)"]
    return None


def _datepart_args(node):
    if isinstance(node, exp.Extract):
        return part_of(node.this), node.expression
    return {exp.Year: "year", exp.Month: "month", exp.Day: "day"}[type(node)], node.this


def _datepart_rule(rid):
    """The DATEPART rule of id ``rid``: D07 owns weekday and week, D08 iso_week, D06 the other parts."""

    def rule(node, rc):
        part, x = _datepart_args(node)
        owner = "D07" if part in ("weekday", "week") else "D08" if part == "iso_week" else "D06"
        if owner != rid:
            return None
        pieces = datepart_sql(part, _value(x, rc), rc, node=node)
        if pieces is None:
            rc.refuse("R25", node=node, detail="DATEPART with the date part %s" % (part or "?"))
            return None
        out = _node(pieces, "int", atomic=True)
        out.meta["tsql_part"] = part
        return _instant(out) if rc.postgres and part in PG_INSTANT_PARTS else out

    rule.__name__ = "%s_datepart" % rid.lower()
    return rule


d06_datepart = _datepart_rule("D06")   # DATEPART(year .. nanosecond, tzoffset), YEAR(), MONTH(), DAY()
d07_datepart = _datepart_rule("D07")   # DATEPART(weekday | week) under SET DATEFIRST
d08_datepart = _datepart_rule("D08")   # DATEPART(iso_week)


# -- D09: DATENAME --------------------------------------------------------------------------------------------------------

def _offset_name(x, node, rc):
    """DATENAME(tzoffset, x) of a datetimeoffset value: its offset as +hh:mm; R42 on PostgreSQL for a value whose
    offset is not kept, R25 for a value of another type."""
    kind = kind_of(x, rc)[0]
    if kind == "datetimeoffset" and rc.oracle and ora_storage(x, rc, kind) == "TSTZ":
        return _node(["TO_CHAR(", x, ", 'TZH:TZM')"], "nvarchar(30)", atomic=True)
    if kind != "datetimeoffset" or rc.oracle:
        rc.refuse("R25", node=node, detail="DATENAME(tzoffset)")
        return None
    delta = _form(x, "delta")
    if delta is None:
        rc.refuse("R42", node=node)
        return None
    return _node(_of_value(x, delta, _offset_text(["(", delta, ")"])), "nvarchar(30)", atomic=True)


def d09_datename(node, rc):
    """D09: DATENAME(part, x): month and weekday names in English; other parts the text of the DATEPART number, and
    tzoffset the offset +hh:mm (``_offset_name``)."""
    if tsql_name(node) != "DATENAME" or len(node.expressions) != 2:
        return None
    part, x = part_of(node.expressions[0]), _value(node.expressions[1], rc)
    if _part_refused("DATENAME", part, kind_of(x, rc)[0], rc, node):
        return None
    nl = (", " + NL) if rc.oracle else ""
    if part in ("month", "weekday"):
        if _text_read(x, rc, node, "DATENAME(%s)" % part):
            return None
        x = x if rc.oracle else _pg_wall(x)
        return _node(["TO_CHAR(", x, ", '%s'" % ("FMMonth" if part == "month" else "FMDay"), nl, ")"], "nvarchar(30)",
                     atomic=True)
    if part == "tzoffset":
        return _offset_name(x, node, rc)
    pieces = datepart_sql(part, x, rc, node=node)
    if pieces is None:
        rc.refuse("R25", node=node, detail="DATENAME with the date part %s" % (part or "?"))
        return None
    if rc.oracle:
        return _node(["TO_CHAR(", pieces, ")"], "nvarchar(30)", atomic=True)
    out = _node(["CAST(", pieces, " AS VARCHAR)"], "nvarchar(30)", atomic=True)
    return _instant(out) if part in PG_INSTANT_PARTS else out


# -- D10: EOMONTH ---------------------------------------------------------------------------------------------------------

NULL_SOURCES = (exp.Column, exp.Query, exp.Null, exp.Nullif, exp.Parameter, exp.Dot)


def _can_be_null(n):
    return n.find(*NULL_SOURCES) is not None or any(c.args.get("default") is None for c in n.find_all(exp.Case)) \
        or any("NULL" in date.this for date in n.find_all(DateSql))


def d10_eomonth(node, rc):
    """D10: EOMONTH(x [, n]): Oracle LAST_DAY keeps the time, so TRUNC(LAST_DAY(ADD_MONTHS(x, n))). PostgreSQL reads
    the local date of a datetimeoffset value (``_pg_wall``, measured on SQL
    Server 2022: EOMONTH(CAST('2024-01-01 01:00:00.1234567 +08:00' AS datetimeoffset(7))) is 2024-01-31, the
    timestamptz in the UTC session gave 2023-12-31). With ``n`` a result outside the years 1 to 9999 raises
    (``_range_guard``)."""
    inner, n = node.this, None
    if isinstance(inner, exp.DateAdd) and part_of(inner.args.get("unit")) == "month":
        inner, n = inner.this, inner.expression
        if _int_count(node, n, rc, "eomonth"):
            return None
        n = None if null_constant(n) else ["COALESCE(", _count(n, rc), ", 0)"] if _can_be_null(n) else _count(n, rc)
    x = _value(inner, rc)
    if _text_read(x, rc, node, "EOMONTH"):
        return None
    if kind_of(x, rc)[0] == "time":
        rc.refuse("R25", node=node, detail="EOMONTH of a time value: a time has no month")
        return None
    if rc.oracle:
        moved = x if n is None else ["ADD_MONTHS(", x, ", ", n, ")"]
        out = _node(["TRUNC(LAST_DAY(", moved, "))"], "date", atomic=True, ora="DATE")
    else:
        x = _pg_wall(x)
        moved = x if n is None else _node([x, " + ", n, " * INTERVAL '1 month'"])
        out = _node(["CAST(DATE_TRUNC('month', ", moved, ") + INTERVAL '1 month' - INTERVAL '1 day' AS DATE)"], "date",
                    atomic=True)
    return out if n is None else _range_guard(out, "date", 0, rc)


# -- D11, D15: DATEFROMPARTS and the other FROMPARTS functions ---------------------------------------------------------

PART_RANGES = {"month": (1, 12), "day": (1, 31), "hour": (0, 23), "min": (0, 59), "sec": (0, 59), "milli": (0, 999)}
RESULT_RANGES = {"year": (1, 9999), "quarter": (1, 4), "month": (1, 12), "dayofyear": (1, 366), "day": (1, 31),
                 "week": (1, 54), "weekday": (1, 7), "iso_week": (1, 53), "hour": (0, 23), "minute": (0, 59),
                 "second": (0, 59), "millisecond": (0, 999)}


def _digits_text(args):
    out = []
    for index, arg in enumerate(args):
        out += ([" || "] if out else []) + ["TO_CHAR(", arg, ", 'FM%s')" % ("0" * (2 if index else 4))]
    return out


def _part_ranges(kind, digits):
    years = {"smalldatetime": (1900, 2079)}.get(kind) or YEAR_RANGE.get(kind)
    return dict(PART_RANGES, year=years, fraction=(0, 10 ** digits - 1))


def _known_range(node):
    if isinstance(node, str):
        return None
    node = unparen(node)
    literal = _int_value(node)
    return (literal, literal) if literal is not None else RESULT_RANGES.get(node.meta_get("tsql_part"))


def _parts_moment(values, kind, digits):
    first = {"year": 1900, "month": 1, "day": 1}
    try:
        when = dt.datetime(*(values.get(field, first.get(field, 0))
                             for field in ("year", "month", "day", "hour", "min", "sec")))
    except (ValueError, OverflowError):
        return None
    fraction = values.get("milli", values.get("fraction", 0))
    moment = Moment(when, fraction * 10 ** (7 - digits))
    return fit(moment, kind, digits) if kind in GRID_KINDS else moment


def _parts_checks(parts, kind, digits):
    checks, ranges = [], _part_ranges(kind, digits)
    for field, arg in parts.items():
        (low, high), known = ranges[field], _known_range(arg)
        if known is None or known[0] < low or known[1] > high:
            checks.append((arg, [arg, " BETWEEN %d AND %d" % (low, high)]))
    if kind == "smalldatetime":
        day = [parts[field] for field in ("year", "month", "day")]
        year = _known_range(day[0])
        if (year is None or year[1] >= 2079) and any(_int_value(arg) is None for arg in day):
            checks.append((day[0], [day[0], " * 10000 + ", day[1], " * 100 + ", day[2], " <= 20790606"]))
    return checks


def _parts_raise(value, kind, rc):
    """The run-time error of a wrong FROMPARTS argument (Msg 289), of the conversion class; ``value`` is the argument,
    so that the target does not compute the error before it reads a row."""
    message = [_q(REFUSAL_VARIANTS["R50_parts"].format(type=kind) + " "), " || "]
    if rc.oracle:
        message += ["TO_CHAR(", value, ")"]
        if kind == "time":
            return ["TO_CHAR(TO_NUMBER(", message, "))"]
        return o_raise(message, date=kind in ("date", "smalldatetime"))
    target = {"date": "DATE", "time": "TIME"}.get(kind, "TIMESTAMP")
    return ["CAST(", message, "CAST(", value, " AS TEXT) || SUBSTR('x', 1, 0 * PG_BACKEND_PID()) AS %s)" % target]


def _oracle_parts(parts, kind, digits):
    args = list(parts.values())
    if kind == "time":
        body = ["TO_CHAR(", args[0], ", 'FM00') || ':' || TO_CHAR(", args[1], ", 'FM00') || ':' || TO_CHAR(", args[2],
                ", 'FM00')"]
        if digits:
            body += [" || RTRIM(RTRIM('.' || TO_CHAR(", args[3], ", 'FM%s'), '0'), '.')" % ("0" * digits)]
        return body
    if kind == "date":
        return ["TO_DATE(", _digits_text(args), ", 'YYYYMMDD')"]
    if kind == "smalldatetime":
        return ["TO_DATE(", _digits_text(args), ", 'YYYYMMDDHH24MI')"]
    if not digits:
        return ["TO_TIMESTAMP(", _digits_text(args[:6]), ", 'YYYYMMDDHH24MISS')"]
    body = ["TO_TIMESTAMP(", _digits_text(args[:6]), " || '.' || TO_CHAR(", args[6],
            ", 'FM%s'), 'YYYYMMDDHH24MISS.FF%d')" % ("0" * digits, digits)]
    # the milliseconds go to the 1/300 s grid (.001 is .000), as the literal path does
    return o_dt_round(_node(body, atomic=True)) if kind == "datetime" else body


def _postgres_parts(parts, kind, digits, rule, rc):
    args = list(parts.values())
    if kind == "date":
        return ["MAKE_DATE(", args[0], ", ", args[1], ", ", args[2], ")"]
    if kind == "smalldatetime":
        seconds = ["0"]
    else:
        *args, second, fraction = args
        seconds = [second]
        if digits == 7:
            seconds += [" + TRUNC(", fraction, " / 10.0) / 1000000"]
            if _int_value(fraction) is None or _int_value(fraction) % 10:
                rc.warn("W09", rule=rule)
        elif digits:
            seconds += [" + ", fraction, " / %d.0" % 10 ** digits]
    call = ["MAKE_TIME(" if kind == "time" else "MAKE_TIMESTAMP(", [[arg, ", "] for arg in args], seconds, ")"]
    return p_dt_round(_node(call, atomic=True)) if kind == "datetime" else call


def _converted_text(arg):
    if not isinstance(arg, exp.Case) or arg.args.get("default") is not None or arg.meta_get("tsql_made") != "X07":
        return None
    test = unparen(arg.args["ifs"][-1].this)
    null = unparen(test.this) if isinstance(test, exp.Not) else None
    return null.this if isinstance(null, exp.Is) and isinstance(null.expression, exp.Null) else None


def _runtime_parts(parts, kind, digits, rule, rc):
    checks = _parts_checks(parts, kind, digits)
    body = _oracle_parts(parts, kind, digits) if rc.oracle else _postgres_parts(parts, kind, digits, rule, rc)
    if rc.postgres and not checks:
        return body
    values = [arg for arg in parts.values() if not isinstance(arg, exp.Literal)]
    texts = {id(arg): _converted_text(arg) for arg in values}
    nulls = [[" OR " if index else "", texts[id(arg)] or arg, " IS NULL"] for index, arg in enumerate(values)]
    if not checks:
        return ["CASE WHEN ", nulls, " THEN NULL ELSE ", body, " END"]
    tests = [[" AND " if index else "", test] for index, (_, test) in enumerate(checks)]
    first = checks[0][0]
    raise_ = _parts_raise(texts.get(id(first)) or first, kind, rc)
    if not any(texts.values()):
        return ["CASE WHEN ", nulls, " THEN NULL WHEN ", tests, " THEN ", body, " ELSE ", raise_, " END"]
    checked = {id(arg) for arg, _ in checks}
    tests += [[" AND ", arg, " IS NOT NULL"] for arg in values if id(arg) not in checked]
    return ["CASE WHEN ", tests, " THEN ", body, " WHEN ", nulls, " THEN NULL ELSE ", raise_, " END"]


def _once_per_query(parts):
    """True when an argument holds RAND, which SQL Server computes once per query, and none holds a value of each row
    or group that a scalar subquery would compute in another way."""
    return any(volatile_counts(arg)[0] for arg in parts.values()) and not any(
        arg.find(exp.NextValueFor, exp.Uuid, exp.AggFunc, exp.Window) for arg in parts.values())


def _from_parts(node, rule, rc):
    """The date or time value of a FROMPARTS call: literals give a typed literal or R50 (Msg 289), also one wrong
    literal beside a run-time argument; else ``_runtime_parts``. PostgreSQL reads a RAND argument once, in a scalar
    subquery."""
    call = _parts_call(node, rc)
    if call is None:
        return None
    kind, args, digits = call
    if any(isinstance(arg, exp.Null) for arg in args):
        return _typed_null(kind, digits, rc)
    parts = dict(zip(FROM_PARTS[tsql_name(node) or type(node)].fields, args))
    values = {field: _int_value(arg) for field, arg in parts.items() if _int_value(arg) is not None}
    ranges = _part_ranges(kind, digits)
    days = [field for field in ("year", "month", "day") if field in parts]
    moment = _parts_moment(values, kind, digits) if all(field in values for field in days) else None
    if any(not ranges[field][0] <= number <= ranges[field][1] for field, number in values.items()) \
            or moment is None and all(field in values for field in days):
        rc.refuse("R50", node=node, message=REFUSAL_VARIANTS["R50_parts"].format(type=kind))
        return None
    if len(values) == len(parts):
        return literal_for(moment, kind, digits, rc)
    if rc.postgres and _once_per_query(parts) and _parts_checks(parts, kind, digits):
        named = {field: arg if field in values else "tsqlx_p.%s" % field for field, arg in parts.items()}
        read = [[", " if index else "", parts[field], " AS %s" % field]
                for index, field in enumerate(field for field in parts if field not in values)]
        pieces = ["(SELECT ", _runtime_parts(named, kind, digits, rule, rc), " FROM (SELECT ", read, ") AS tsqlx_p)"]
    else:
        pieces = _runtime_parts(parts, kind, digits, rule, rc)
    storage = None if kind == "time" or rc.postgres else "DATE" if kind in ("date", "smalldatetime") else "TIMESTAMP"
    return _node(pieces, type_text(kind, digits), atomic=True, ora=storage)


def _parts_call(node, rc):
    """(kind, arguments, digits) of a FROMPARTS call (``FROM_PARTS``), or None: another node, or a precision that is
    no literal (R25)."""
    name = tsql_name(node)
    row = FROM_PARTS.get(name if name is not None else type(node))
    if row is None or row.kind == "datetimeoffset":
        return None
    args = [node.args.get(field) for field in row.fields] if name is None else list(node.expressions)
    if len(args) != len(row.fields) + (row.precision is not None) or any(a is None for a in args):
        return None
    if row.precision is None:
        return row.kind, args, 3 if row.kind == "datetime" else 0
    digits = _int_value(args.pop(row.precision))
    if digits is None or not 0 <= digits <= 7:
        rc.refuse("R25", node=node, detail="%s needs a precision literal from 0 to 7" % name)
        return None
    return row.kind, args, digits


def d11_fromparts(node, rc):
    """D11: DATEFROMPARTS, DATETIMEFROMPARTS, DATETIME2FROMPARTS, SMALLDATETIMEFROMPARTS: literals -> a typed literal;
    otherwise Oracle TO_DATE / TO_TIMESTAMP of the digits, PostgreSQL MAKE_DATE / MAKE_TIMESTAMP, with the range of
    each run-time argument."""
    return None if tsql_name(node) == "TIMEFROMPARTS" else _from_parts(node, "D11", rc)


def d15_text_time_compare(node, rc):
    """D15 (Oracle): a text value compared with a TIME value. SQL Server converts the text to time (Msg 241 for a text
    that is no time: fuzzer seed 1108, ``order_no > @t``); a TIME value on Oracle is its text (D15), so the target
    would compare two texts, with the text rules of T02: R25. A text literal is no case: L01 converts it to time."""
    for side, other in ((node.this, node.expression), (node.expression, node.this)):
        if kind_of(side, rc)[0] != "time" or literal_text(_unwrap(other)) is not None:
            continue
        dtype = rc.type_of(_unwrap(other))
        if dtype is not None and dtype.this in TEXT_TYPES:
            rc.refuse("R25", node=node, detail="a text value compared with a time value on Oracle (SQL Server converts "
                                              "the text to time; Oracle keeps a time value as its text): compare "
                                              "CAST(text AS time) only where the text is a time, or write it in the target SQL")
            return None
    return None


def d15_timefromparts(node, rc):
    """D15: TIMEFROMPARTS(h, m, s, fraction, precision): Oracle has no TIME type (text), PostgreSQL MAKE_TIME."""
    return _from_parts(node, "D15", rc) if tsql_name(node) == "TIMEFROMPARTS" else None


# -- D12: DATETRUNC ---------------------------------------------------------------------------------------------------------

O_TRUNC = {"year": "YYYY", "quarter": "Q", "month": "MM", "dayofyear": "DD", "day": "DD", "hour": "HH24",
           "minute": "MI", "iso_week": "IW"}
P_TRUNC = {"year": "year", "quarter": "quarter", "month": "month", "dayofyear": "day", "day": "day", "hour": "hour",
           "minute": "minute", "second": "second", "millisecond": "milliseconds", "microsecond": "microseconds",
           "iso_week": "week"}


def _time_trunc(node, part, x, digits, rc):
    """DATETRUNC of a time(n) value: the same type; a part that is finer than n digits is Msg 9810. Oracle cuts the
    text of the value (D15, no zeros at the end of a fraction)."""
    if _part_refused("DATETRUNC", part, "time", rc, node):
        return None
    if part == "nanosecond" or FRACTION_WIDTH.get(part, 0) > digits:
        _refuse_9810(rc, node, part, "datetrunc", "time(%d)" % digits)
        return None
    if rc.postgres:
        pieces = ["CAST(DATE_TRUNC('%s', DATE '1900-01-01' + " % P_TRUNC[part], x, ") AS TIME)"]
    elif part in ("hour", "minute"):
        size, rest = (2, ":00:00") if part == "hour" else (5, ":00")
        pieces = ["CASE WHEN ", x, " IS NOT NULL THEN SUBSTR(", x, ", 1, %d) || '%s' END" % (size, rest)]
    elif part == "second":
        pieces = ["SUBSTR(", x, ", 1, 8)"]
    else:
        pieces = ["SUBSTR(", x, ", 1, 8) || RTRIM(RTRIM(SUBSTR(", x, ", 9, %d), '0'), '.')" % (FRACTION_WIDTH[part] + 1)]
    return _node(pieces, type_text("time", digits), atomic=rc.postgres or part in TIME_OF_DAY_PARTS[:3])


FIRST_DAY = {"date": "0001-01-01", "datetime2": "0001-01-01", "datetime": "1753-01-01", "smalldatetime": "1900-01-01"}


GREGORIAN_START = dt.date(1582, 10, 15)
DAY_LITERAL = re.compile("(?:DATE|TIMESTAMP) '([0-9]{4}-[0-9]{2}-[0-9]{2})(?: [0-9:.]+)?'")


def _early_week(x, kind, digits, datefirst, rc):
    found = DAY_LITERAL.fullmatch(x.name) if rc.oracle and isinstance(x, exp.Var) else None
    day = dt.date.fromisoformat(found.group(1)) if found is not None else GREGORIAN_START
    first = day.toordinal() - (day.weekday() + 1 - datefirst) % 7
    if day >= GREGORIAN_START or first < dt.date.fromisoformat(FIRST_DAY[kind]).toordinal():
        return None
    return literal_for(Moment(dt.datetime.fromordinal(first)), kind, digits, rc)


def _week_start(x, kind, digits, tsql_type, datefirst, rc):
    moved = datefirst - 1
    early = _early_week(x, kind, digits, datefirst, rc)
    if early is not None:
        return early
    if rc.oracle:
        out = ["TRUNC(TRUNC(", x, ") - %d, 'IW') + %d" % (moved, moved)] if moved else ["TRUNC(", x, ", 'IW')"]
    else:
        days = " %%s INTERVAL '%d day'" % moved if moved else ""
        out = ["DATE_TRUNC('week', CAST(", x, " AS TIMESTAMP)", days and days % "-", ")", days and days % "+"]
        if kind == "date":
            out = ["CAST(", out, " AS DATE)"]
    storage = "DATE" if rc.oracle else None
    if not moved:
        return _node(out, tsql_type, atomic=True, ora=storage)
    first = dt.date.fromisoformat(FIRST_DAY[kind]) + dt.timedelta(days=moved)
    outside = ["CASE WHEN ", x, " < DATE '%s' THEN 1 ELSE 0 END" % first.isoformat()]
    return _node(_guarded(_node(out, tsql_type), outside, kind, rc), tsql_type, ora=storage)


def d12_datetrunc(node, rc):
    """D12: DATETRUNC(part, x) (SQL Server 2022); week starts on the DATEFIRST day, and a week that starts before the
    first day of the type raises (``_week_start``; that day is a Monday in each type). DATETRUNC of a datetimeoffset
    value is R25 on both targets; a time value has its own form (``_time_trunc``)."""
    part = part_of(node.args.get("unit"))
    x = _value(node.this, rc)
    kind, digits = kind_of(x, rc)
    if _text_read(x, rc, node, "DATETRUNC"):
        return None
    if kind == "datetimeoffset":
        rc.refuse("R25", node=node, detail="DATETRUNC of a datetimeoffset value (SQL Server truncates its local time "
                                           "and keeps its offset). Convert the value to datetime2 first, truncate "
                                           "it, and attach the offset with TODATETIMEOFFSET")
        return None
    if kind == "time":
        return _time_trunc(node, part, x, digits, rc)
    if kind is None:
        kind, digits = "datetime2", 7
    if _finer_than(part, DATETRUNC_FINEST.get(kind), kind, digits):
        _refuse_9810(rc, node, part, "datetrunc", kind)
        return None
    tsql_type = type_text(kind, digits)
    if part == "week":
        return _week_start(x, kind, digits, tsql_type, rc.session.get("datefirst", 7), rc)
    if rc.oracle:
        early = _early_week(x, kind, digits, 1, rc) if part == "iso_week" else None
        if early is not None:
            return early
        if part in O_TRUNC:
            return _node(["TRUNC(", x, ", '%s')" % O_TRUNC[part]], tsql_type, atomic=True, ora="DATE")
        if part in ("second", "millisecond", "microsecond"):
            k = FRACTION_PARTS.get(part, 1)
            scaled = ["FLOOR(EXTRACT(SECOND FROM ", _ts(x), "))"] if k == 1 else \
                ["FLOOR(EXTRACT(SECOND FROM ", _ts(x), ") * %d) / %d" % (k, k)]
            return _node(["CAST(TRUNC(", x, ", 'MI') AS TIMESTAMP) + NUMTODSINTERVAL(", scaled, ", 'SECOND')"],
                         tsql_type, ora="TIMESTAMP")
    elif part in P_TRUNC:
        out = _node(["DATE_TRUNC('%s', CAST(" % P_TRUNC[part], x, " AS TIMESTAMP))"], tsql_type, atomic=True)
        return out if kind != "date" else _node(["CAST(", out, " AS DATE)"], tsql_type, atomic=True)
    rc.refuse("R25", node=node, detail="DATETRUNC with the date part %s" % (part or node.args.get("unit")))
    return None
