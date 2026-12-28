import re

from sqlglot import exp

from . import tsql_edges
from . import tsql_owner
from .tsql_base import (COMPARISONS, FLIPPED, REFUSAL_VARIANTS, build_type, literal_text, settle_write, str_literal,
                        tsql_name, unparen)
from .tsql_casts import finalize
from .tsql_date_math import UNROUNDED, dt_round
from .tsql_date_nodes import (P_BOUND, RAISE_TEXT, T0, _form, _node, _o_smalldatetime, _o_time_text,
                              _p_smalldatetime, _pieces, _q, _ts, o_raise, o_round)
from .tsql_date_offsets import _dto, _dto_literal, _dto_wall, _finish_dto, _wall_moment
from .tsql_date_text import (DATE_TIME_KINDS, OFFSET_KINDS, OUT_OF_RANGE, PARSE_STYLES, P_PARSED, REJECTED, _largest,
                             _offset_local, _outer, _parse, _plus_seconds, _style_value, _target_kind, _text_value,
                             _time_value_text, _typed_null, _unread_text, _unwrap, kind_of, literal_for, part_of,
                             read_text, round_digits, strdt_mode, strdt_node, text_mode, type_text,
                             unmeasured_dateformat, window_text_refused)
from .tsql_date_values import (_case_branch, _column_storage, _is_value_arg, _null_value, _precise, _result_value,
                               _result_values, _time_1900, _time_max, _ts_if_date, _value, classify_cast, dt_exact,
                               o_timestamp, ora_storage, precise_parse, read_once, stored_digits, ts_round)
from .tsql_facts import TICKS_PER_DAY
from .tsql_nodes import cast_parts
from .tsql_types import sql_type

# Function contexts of a string literal (L01): DATEADD converts the text to datetime; DATEPART, DATENAME,
# DATEDIFF, DATETRUNC, EOMONTH, YEAR, MONTH, DAY and FORMAT to datetime2 ("implicitly casts string literals as a
# datetime2 type", SQL Server documentation of DATEPART and DATEDIFF).
FUNCTION_CONTEXTS = (exp.DateDiff, exp.Extract, exp.Year, exp.Month, exp.Day, exp.TimestampTrunc, exp.LastDay,
                     exp.TimeToStr)


def _compared(node):
    """(child, parent) of the text ``node`` in the comparison that converts it: ``_outer``, and for the one output of
    the subquery of IN, ANY or ALL that subquery and its IN or comparison."""
    child, parent = _outer(node)
    item, select = (parent, parent.parent) if isinstance(parent, exp.Alias) else (child, parent)
    if isinstance(select, exp.Select) and len(select.expressions) == 1 and select.expressions[0] is item:
        query, holder = select, select.parent
        while isinstance(holder, (exp.Subquery, exp.Paren)):
            query, holder = holder, holder.parent
        if isinstance(holder, (exp.Any, exp.All)):
            return holder, holder.parent
        if isinstance(holder, exp.In) and holder.args.get("query") is query:
            return query, holder
    return child, parent


def _user_literal(node):
    return isinstance(node, exp.Literal) and not node.meta_get("tsql_type")


def _output_partner(query, rc):
    """The date or time value that a text subject of IN, ANY or ALL is compared with: the output of the subquery
    ``query``, also of each branch of a set operation or of a ``*`` of one known column (``_date_partner``)."""
    values = tsql_edges.setop_outputs(query, rc)
    if values is None:
        values = [tsql_edges.subquery_output(query) or tsql_edges.star_output(query, rc)]
    return _date_partner(values, rc)


def _literal_context(node, rc):
    """(purpose, kind, digits, other, parse_kind) of a string literal in a date context, or None.

    purpose "arg" (a function argument), "cmp" (compared with a date/time value ``other``), "value" (a COALESCE /
    ISNULL / NULLIF / IIF / CASE result next to a date value) or "write" (an INSERT VALUES or INSERT .. SELECT value
    or an UPDATE SET value of a date/time column). ``kind`` and ``digits`` give the value of the literal (a PostgreSQL
    timestamp: the datetime2 of its stored digits); ``parse_kind`` is the declared T-SQL kind whose SQL Server
    parse rules read the text. A text result of COALESCE, CASE, IIF or
    CHOOSE takes the type of the result, the date type of highest precedence of its values, a datetimeoffset result
    too. A text compared with a
    time(n), datetime2(n)
    or datetimeoffset(n) value (a comparison, IN, BETWEEN, a simple CASE, the second argument of NULLIF, either side
    of IN, ANY and ALL with a subquery: ``_compared``) converts to
    that type with 7 fraction digits, not with n; a datetime, smalldatetime or
    date value keeps its own rules."""
    child, parent = _compared(node)
    if isinstance(parent, exp.DateAdd) and parent.this is child:
        if isinstance(parent.parent, exp.LastDay):
            return "arg", "datetime2", 7, None, "datetime2"
        return "arg", "datetime", 3, None, "datetime"
    if isinstance(parent, exp.Extract) and parent.expression is child and part_of(parent.this) == "tzoffset":
        return "arg", "datetimeoffset", 7, None, "datetimeoffset"
    if isinstance(parent, FUNCTION_CONTEXTS) and _is_value_arg(parent, child):
        return "arg", "datetime2", 7, None, "datetime2"
    if isinstance(parent, exp.Anonymous) and tsql_name(parent) in ("DATENAME", "TSQLX_FORMAT") \
            and parent.expressions and child is parent.expressions[-1 if tsql_name(parent) == "DATENAME" else 0]:
        return "arg", "datetime2", 7, None, "datetime2"
    other = None
    purpose = "cmp"
    if isinstance(parent, COMPARISONS):
        other = parent.expression if parent.this is child else parent.this
        query = tsql_edges._quantified(other)
        if query is not None:
            other = _output_partner(query, rc)
        if isinstance(parent, exp.EQ) and isinstance(parent.parent, exp.Update) and parent.expression is child:
            purpose = "write"
    elif isinstance(parent, exp.Between) and child is not parent.this:
        other = parent.this
    elif isinstance(parent, exp.Between):
        other = _date_partner([parent.args.get("low"), parent.args.get("high")], rc)
    elif isinstance(parent, exp.In) and child is not parent.this:
        other = parent.this
    elif isinstance(parent, exp.In):
        query = parent.args.get("query")
        other = _date_partner(parent.expressions, rc) if query is None else _output_partner(query, rc)
    elif isinstance(parent, exp.Case) and parent.this is child:
        other = _date_partner([branch.this for branch in parent.args.get("ifs") or ()], rc)
    elif _case_branch(parent) and parent.this is child \
            and parent.parent.this is not None:
        other = parent.parent.this
    elif _result_value(parent, child):
        # a text next to a date value in COALESCE / ISNULL / NULLIF / IIF / CASE results takes the date type
        # (data type precedence; ISNULL and NULLIF: the type of the first argument)
        other = next((v for v in _result_values(parent) if v is not child and not _user_literal(v)
                      and kind_of(v, rc)[0] is not None), None)
        purpose = "value"
        result = parent.parent if _case_branch(parent) else parent
        if other is not None and not isinstance(parent, exp.Nullif) and kind_of(result, rc)[0] in DATE_TIME_KINDS:
            other = result
    elif child.meta_get("tsql_write_column") is not None:
        # an INSERT value (VALUES, SELECT, a UNION branch, a source in parentheses, MERGE INSERT): SQL Server converts
        # the text to the type of the target column; tsql_assign.write_values gives the column
        return _write_context(child.meta_get("tsql_write_column"))
    if other is None:
        return None
    # a PostgreSQL timestamp value: the datetime2 of its stored digits (AO10), read with the datetime rules
    kind, digits, parse_kind = precise_parse(other, rc)
    if kind is None:
        return None
    if kind in COMPARED_DIGITS and parse_kind == kind and (purpose == "cmp" or isinstance(parent, exp.Nullif)):
        digits = COMPARED_DIGITS[kind]
    return purpose, kind, digits, other, parse_kind


COMPARED_DIGITS = {"time": 7, "datetime2": 7, "datetimeoffset": 7}


def _date_partner(values, rc):
    """The date or time value that a text subject of IN, BETWEEN or a simple CASE is compared with: the first of
    ``values`` (the IN list, the two BETWEEN bounds, the WHEN values) when every value that is not NULL has one date or
    time type (``precise_parse``), else None (a text bound, IN item or WHEN value compares as text in SQL Server, and
    two types convert the text in two ways). SQL Server converts the text to that type."""
    found, kinds = None, set()
    for value in values:
        if value is None or isinstance(_unwrap(value), exp.Null):
            continue
        kind, digits, parse_kind = precise_parse(value, rc)
        if kind is None:
            return None
        kinds.add((kind, COMPARED_DIGITS.get(kind, digits) if parse_kind == kind else digits, parse_kind))
        found = found or value
    return found if len(kinds) == 1 else None


_WRITE_KINDS = {}
WRITE_KINDS_MAX = 4096


def _write_context(info):
    """The "write" context of a text written into the catalogue column ``info``, or None (not a date/time column).
    The kind of each type text is read once."""
    if info is None or not info.tsql:
        return None
    found = _WRITE_KINDS.get(info.tsql)
    if found is None:
        found = _target_kind(exp.DataType.build(info.tsql, dialect="tsql"))
        if len(_WRITE_KINDS) < WRITE_KINDS_MAX:
            _WRITE_KINDS[info.tsql] = found
    kind, digits = found
    parse_kind = kind
    if kind == "datetime" and _column_storage(info):
        kind, digits = "datetime2", _column_storage(info)  # a PostgreSQL timestamp stores the value itself
    return ("write", kind, digits, None, parse_kind) if kind in DATE_TIME_KINDS else None


def _zero_offset(text):
    return re.search("[+-]0?0:00 *$", text) is not None


def l01_literal(node, rc):
    """L01: a string literal in a function argument, a comparison with a date value, an INSERT value or an UPDATE
    SET value of a date column -> the target typed literal (parsed now with the SQL Server rules). A written value
    is decided here (``settle_write``: the date texts that the conversion point left to L01). A text compared with a
    datetimeoffset value is the datetimeoffset(7) of ``_dto_literal``, and so are the
    second argument of NULLIF of a datetimeoffset value and a text written into a datetimeoffset column. A text result
    of COALESCE, ISNULL, CASE, IIF or CHOOSE with a datetimeoffset result stays a text: ``d22_result`` refuses that
    result. The text of DATEPART(tzoffset, ..) and a DATEDIFF text with an offset are the datetimeoffset(7) of
    ``_dto_literal``. A text in the datetimeoffset form compared with a date, time or datetime2 value is read by its local part (``offset_stripped``,
    as ``_parse`` reads it; measured on SQL Server 2022: ``e_date = '2024-02-29 13:45:10 +08:00'`` of 2024-02-29 is
    true, where L01 refused R50 with the SQL Server message), and a text that SQL Server reads and the parser does not
    is R25 (``_unread_text``), not R50."""
    text = literal_text(node)
    if text is None or node.meta_get("tsql_type") and not _text_value(node):
        # not a string, or a literal that a rule already made (Oracle TIME text of l01_cast); the text of a varchar
        # variable (V01) is a text that SQL Server converts at run time under the DATEFORMAT, as a literal
        return None
    context = _literal_context(node, rc)
    if context is None:
        return None
    purpose, kind, digits, other, parse_kind = context
    if purpose == "write":
        settle_write(node, "L01", rc)
    if kind == "datetimeoffset":
        if purpose != "value" or isinstance(_outer(node)[1], exp.Nullif):
            return _dto_literal(node, rc, text, digits, False)
        return None
    dateformat = rc.session.get("dateformat", "mdy")
    if purpose in ("write", "value"):
        lazy = purpose == "value" and not isinstance(_outer(node)[1], exp.Nullif)
        return _parse(text, kind, digits, None, dateformat, rc, safe=False, node=node, parse_kind=parse_kind,
                      lazy=(ora_storage(other, rc, kind) if rc.oracle else "") if lazy else None)
    if unmeasured_dateformat(dateformat, None, kind, rc, node, text):
        return None
    mode = text_mode(kind, None, dateformat, parse_kind)
    status, part, moment, fitted = read_text(text, kind, digits, mode, parse_kind)
    if status == REJECTED:
        if not _unread_text(part, mode, kind, node, rc, part != text):
            rc.refuse("R50", node=node, text=text)
        return None
    if status == OUT_OF_RANGE:
        # SQL Server converts the text to the declared type of the other value or to the type of the function
        # (DATEADD: datetime): out of its range is Msg 242
        rc.refuse("R50", node=node, message=REFUSAL_VARIANTS["R50_range"].format(type=parse_kind))
        return None
    if purpose == "arg" and part != text and isinstance(_outer(node)[1], exp.DateDiff) and not _zero_offset(text):
        return _dto_literal(node, rc, text, 7, False)
    if purpose == "arg":
        # the function converts the text to its type: DATEADD to datetime (1/300 s grid, from 1753), the others to
        # datetime2(7)
        return literal_for(fitted, kind, digits, rc)
    bound = _cmp_bound(node) if rc.postgres and purpose == "cmp" else None
    if kind in ("date", "time"):
        return literal_for(fitted, kind, digits, rc, bound=bound)
    if kind in ("datetime", "smalldatetime") and fitted != moment:
        rc.warn("W06", rule="L01")
    hint = ora_storage(other, rc, kind) if rc.oracle else None
    return literal_for(moment, kind, digits, rc, ora_hint=hint, bound=bound)


def _cmp_bound(node):
    """The ``_pg_cut`` bound of a comparison literal: "floor" or "ceil" for <, <=, >, >= and the BETWEEN bounds
    (``P_BOUND``, the literal on either side), else None (=, <>, IN: cut with W09)."""
    child, parent = _compared(node)
    if isinstance(parent, exp.Between):
        if parent.args.get("low") is child:
            return "ceil"
        return "floor" if parent.args.get("high") is child else None
    op = type(parent)
    if op not in P_BOUND:
        return None
    return P_BOUND[op] if parent.expression is child else P_BOUND[FLIPPED[op]]


def l01_cast(node, rc):
    """L01: CAST / CONVERT / TRY_CAST / TRY_CONVERT of a string literal to a date/time type -> the literal of the
    converted value (style and DATEFORMAT parse modes; datetime 1/300 s and smalldatetime minute rounding). The Oracle
    text of a time value cast to datetime, smalldatetime or datetime2 is D14's (a time value, not a text: SQL Server
    rounds time(3) 13:45:29.999 to the smalldatetime 13:45, a text of that time to 13:46; a time with 4 fraction
    digits converts to datetime, its text raises Msg 241); to date it is the conversion owner's (SQL Server Msg 529).
    A text in the datetimeoffset form is read by its local part into date, time and datetime2, as SQL Server reads it
    (``offset_stripped``; D17 reads a text column so at run time); another text with an offset is refused there."""
    value, dtype, safe, style = cast_parts(node)
    value = unparen(value)
    text = literal_text(value)
    if text is None:
        return None
    kind, digits = _target_kind(dtype)
    if kind is None or kind == "datetimeoffset":
        return None
    if kind in ("datetime", "smalldatetime", "datetime2", "date") and _time_value_text(_unwrap(value), rc):
        return None
    style_value = _style_value(style)
    if style is not None and style_value is None:
        return None
    dateformat = rc.session.get("dateformat", "mdy")
    return _parse(text, kind, digits, style_value, dateformat, rc, safe=safe, node=node)


def time_of(x, digits, rc, text=None, net=False):
    """time(n) of a TIMESTAMP value ``x`` as SQL Server converts it: rounded half up to n digits, and a value that
    would round past midnight stays at the largest time(n) value (``time_round``). The clock is moved to 1900-01-01
    first, so that the rounding never passes 9999-12-31. Oracle: the text of D15 (no TIME type); PostgreSQL: a
    TIME. ``text`` (PostgreSQL, the D17 parse of a text column to time(6) or time(7), which rounds the fraction
    itself): the source text; a clock of 23:59:59 with a fraction that rounded to 00:00:00 passed midnight, unless
    (``net``, PARSE) .NET itself carried the text into the next day."""
    if rc.oracle:
        # the clock on 1900-01-01 (TO_CHAR keeps NULL), rounded, and LEAST keeps a value that rounded past midnight
        # at the largest time(n) value (the value is read twice, not eight times)
        clock = _node(["TO_TIMESTAMP(TO_CHAR(", _ts(x), ", '\"1900-01-01 \"HH24:MI:SS.FF9'), "
                       "'YYYY-MM-DD HH24:MI:SS.FF9')"], atomic=True)
        rounded = _node(["LEAST(", o_round(clock, digits), ", TIMESTAMP '1900-01-01 ", _time_max(digits), "')"],
                        atomic=True)
        return _o_time_text(rounded, digits)
    m = min(digits, 6)
    if text is not None:
        value = ["CAST(", x, " AS TIME(%d))" % m]
        carry = [" AND NOT ", text.copy() if isinstance(text, exp.Expr) else text, " ~ '23:59:59[.]9{7}[5-9]'"] \
            if net else []
        return ["CASE WHEN ", text, " ~ '23:59:59[.:][0-9]' AND ", value, " < TIME '00:00:01'", carry, " THEN TIME '",
                _time_max(m), "' ELSE ", value, " END"]
    # TIME(n) rounds half up (TIMESTAMP(n) rounds a tie before 2000-01-01 down) and gives 24:00:00 past midnight;
    # CASE, not LEAST: LEAST ignores a NULL
    value = ["CAST(CAST(", x, " AS TIME) AS TIME(%d))" % m]
    return ["CASE WHEN ", value, " > TIME '", _time_max(m), "' THEN TIME '", _time_max(m), "' ELSE ", value, " END"]


def _column_mode(node, rc, kind, style):
    net = node.meta_get("tsql_net_order")
    if net:
        return {"net": True, "order": net, "kind": kind}
    dateformat = rc.session.get("dateformat", "mdy")
    if unmeasured_dateformat(dateformat, style, kind, rc, node):
        return None
    return strdt_mode("datetime" if kind == "smalldatetime" else kind, style, dateformat)


def _column_digits(kind, digits, net):
    if kind == "time" and digits <= 5:
        return "cut"  # time_of rounds the clock (exact to 5 digits) and keeps a value before midnight
    if net:
        # PARSE: .NET rounds to 7 digits first (pre7); a date keeps the carry of that rounding into the next day,
        # datetime and smalldatetime go to the 1/300 s grid once from it
        return {"date": 7, "datetime": "grid", "smalldatetime": "grid"}.get(kind, digits)
    return {"date": None, "datetime": 3, "smalldatetime": 3}.get(kind, digits)


def _free_parse_name(value):
    used = {column.name.lower() for column in value.find_all(exp.Column) if not column.table}
    name = "v"
    while name in used:
        name += "_"
    return name


def d17_column(node, rc, value, kind, digits, style, safe):
    """D17: CAST/TRY_CAST/CONVERT/TRY_CONVERT of a text value to a date/time type (W10). A time of day with AM or
    PM is read as the literal grammar reads it; on PostgreSQL the carry check of time(6) and time(7) reads 11:59:59 PM
    as 23:59:59. Oracle tests the range of datetime and smalldatetime with one BETWEEN (the same bounds at the 9
    digits of the parse), so that the parse, which Oracle writes at each reading, is read once less. The window of
    datetime and smalldatetime is the one of the target finalizer."""
    style_value = _style_value(style)
    if style_value in (130, 131):
        rc.refuse("R39", node=node)
        return None
    if style is not None and (style_value is None or style_value not in PARSE_STYLES):
        rc.refuse("R25", node=node, detail="CONVERT style %s of a text to a date type" % (style_value or style.sql()))
        return None
    if window_text_refused(value, node, rc):
        return None
    mode = _column_mode(node, rc, kind, style_value)
    if mode is None:
        return None
    net = mode.get("net")
    rc.warn("W10", rule="D17")
    strict = not safe
    offset = not net and kind in OFFSET_KINDS and style_value is None
    if offset and rc.postgres:
        value = _offset_local(value)
    p_digits = _column_digits(kind, digits, net)
    if rc.postgres and p_digits == 7 and kind != "date":
        rc.warn("W09", rule="D17")
    parsed = strdt_node(value, mode, rc, strict, p_digits, offset=offset and rc.oracle)
    tsql_type = type_text(kind, digits)
    if rc.oracle and kind == "date":
        return _node(["TRUNC(", parsed, ")"], tsql_type, atomic=True, ora="DATE")
    if rc.oracle and kind == "datetime2":
        return _node(ts_round(parsed, digits, rc), tsql_type, atomic=True, ora="TIMESTAMP")
    if rc.postgres and kind == "date" and not net:
        return _node(["CAST(", parsed, " AS DATE)"], tsql_type, atomic=True)
    # the forms below read the parse more than once: PostgreSQL reads it once per row in a scalar subquery
    name = _free_parse_name(value)
    p = "%s.%s" % (P_PARSED, name) if rc.postgres else parsed
    in_range = p if rc.postgres or net or value.find(exp.Column) is None else \
        strdt_node(value, mode, rc, strict, p_digits, known_valid=True)
    raised = [RAISE_TEXT, " || TRIM(", value.copy(), ")"]
    raise_ = ([" WHEN ", p, " IS NOT NULL THEN "] + (o_raise(raised, kind == "smalldatetime") if rc.oracle else
                                                     ["CAST(", raised, " AS TIMESTAMP)"])) if strict else []
    if kind == "date":
        out = ["CAST(", p, " AS DATE)"]
    elif kind == "datetime2":
        # PostgreSQL keeps year 10000: a value that rounded past 9999-12-31 23:59:59 stays at the largest value, as
        # SQL Server keeps it
        out = ["CASE WHEN ", p, " > TIMESTAMP '9999-12-31 23:59:59.999999' THEN TIMESTAMP '9999-12-31 ",
               _time_max(min(digits, 6)), "' ELSE CAST(", p, " AS TIMESTAMP(%d)) END" % min(digits, 6)]
    elif kind == "datetime":
        # a value whose grid step passes 9999-12-31 23:59:59 is out of the datetime range (Msg 242): NULL / raise
        grid = dt_round(in_range, rc)
        within = finalize(p, build_type(kind), rc, safe=safe, family="text")
        out = ["CASE WHEN ", within, " THEN ", grid, raise_, " END"]
    elif kind == "smalldatetime" and net:
        # SqlDateTime (the grid) then the minute; outside the range after the rounding: Msg 6521, also TRY_PARSE
        grid = _node(dt_round(p, rc), "datetime", atomic=True, ora="TIMESTAMP")
        rounded = _node(_o_smalldatetime(grid) if rc.oracle else _p_smalldatetime(grid), tsql_type, atomic=True,
                        ora="DATE")
        text = _q(REFUSAL_VARIANTS["R50_smalldatetime"].split("'{text}'")[0] + "'")
        raised = [text, " || TRIM(", value.copy(), ") || ", _q("'")]
        out_of_range = o_raise(raised, date=True) if rc.oracle else ["CAST(", raised, " AS TIMESTAMP)"]
        # the range is tested on the parse before the rounding (the grid step reaches 30.000 s from 29.9983333.. s),
        # so that the rounding never passes 9999-12-31 (Oracle would raise ORA-01841 there, not a conversion error)
        up = "29.998333334" if rc.oracle else "29.998334"
        out = ["CASE WHEN ", p, " IS NULL THEN NULL WHEN ", p, " >= TIMESTAMP '1899-12-31 23:59:%s' AND " % up, p,
               " < TIMESTAMP '2079-06-06 23:59:%s' THEN " % up, rounded, " ELSE ", out_of_range, " END"]
    elif kind == "smalldatetime":
        # the text goes to the datetime grid (3 digits here), then to the minute, then the range is checked: from
        # 23:59:29.999 it rounds up (the facts of tsql_facts; 2079-06-06 23:59:29.999 raised Msg 242 and passed here)
        rounded = _o_smalldatetime(in_range) if rc.oracle else _p_smalldatetime(in_range)
        within = finalize(p, build_type(kind), rc, safe=safe, family="text")
        out = ["CASE WHEN ", within, " THEN ", rounded, raise_, " END"]
    else:
        text = None
        if rc.postgres and digits >= 6:
            text = ["TRIM(", value.copy(), ")"] if net else \
                ["REGEXP_REPLACE(TRIM(", value.copy(), "), '11(:59:59[.:][0-9]+) *[Pp][Mm]$', '23\\1')"]
        out = time_of(p, digits, rc, text, net=bool(net))
    ora = {"datetime": "TIMESTAMP", "smalldatetime": "DATE", "datetime2": "TIMESTAMP", "date": "DATE"}.get(kind)
    if rc.postgres:
        if net:
            # .NET raises (Msg 6521) for a text that rounds past 9999-12-31 23:59:59.9999999; PostgreSQL would keep
            # year 10000 an error of the overflow class (the .NET ArgumentOutOfRangeException of Msg 6521, as Oracle
            # ORA-01841 there): an int cast of a number above the int range, typed as the other branch
            big = ["CAST(LENGTH(TRIM(", value.copy(), ")) * 3000000000 AS INT)"]
            if kind == "date":
                past = ["CAST(", p, " AS DATE) + ", big]
            elif kind == "time":
                past = ["CAST(", p, " AS TIME) + ", big, " * INTERVAL '0 second'"]
            else:
                past = [p, " + ", big, " * INTERVAL '0 second'"]
            out = ["CASE WHEN ", p, " >= TIMESTAMP '10000-01-01 00:00:00' THEN ", past, " ELSE ", out, " END"]
        out = ["(SELECT ", out, " FROM (SELECT ", parsed, " AS %s) AS %s)" % (name, P_PARSED)]
    return _node(out, tsql_type, atomic=True, ora=ora)


def _cast_rule(rid):
    """The P9 rule of the D rule ``rid`` for the casts that ``classify_cast`` gives it: the date lowering of a cast
    that the conversion owner left to the D rules (``tsql_convert.RECIPE_DATE``), built inside the owner scope
    "date"."""
    def rule(node, rc):
        found = classify_cast(node, rc)
        if found is None or found[0] != rid:
            return None
        with tsql_owner.owner_scope("date"):
            return CAST_BUILDERS[rid](node, rc, *found[1])

    rule.__name__ = "%s_cast" % rid.lower()
    return rule


def _d13(node, rc, value, kind, digits, style, safe):
    """D13: CAST(x AS DATE) of a date/time value: Oracle DATE keeps the time, so TRUNC(x)."""
    x = _value(value, rc)
    if rc.oracle:
        return _node(["TRUNC(", x, ")"], "date", atomic=True, ora="DATE")
    return _node(["CAST(", x, " AS DATE)"], "date", atomic=True)


def _pg_tick_moment(moment):
    """The moment of the 1/300 s tick nearest to ``moment`` (100 ns ticks), at a whole microsecond, or None past the
    last second (the PostgreSQL literal keeps 6 digits: the cut of a 7th digit moved a value near a tick midpoint to
    the other tick, measured : CAST(CAST('2024-02-29 13:45:10.9983334' AS datetime2(7)) AS datetime) is
    13:45:11 on SQL Server, the cut literal .998333 gave 13:45:10.997). With a 7th digit that is not 0 no value is a
    midpoint."""
    tick = (moment.ticks * 3 + 50000) // 100000
    if tick >= 300:
        return _plus_seconds(moment._replace(ticks=0), 1)
    return moment._replace(ticks=(tick * 10000 + 1) // 3 * 10)


def _d14(node, rc, value, kind, digits, style, safe):
    """D14: CAST to datetime (1/300 s grid), datetime2(n), smalldatetime (minute rounding); a time value is the time
    on 1900-01-01 first (``_time_1900``). A datetime2 literal with more digits than n is the literal of its value
    rounded half up to n digits. datetime and smalldatetime: the grid
    rounding inside the range of the target finalizer. A PostgreSQL
    datetime2 literal with a 7th digit to datetime takes the 1/300 s tick of its full value (``_pg_tick_moment``)."""
    x = _value(value, rc)
    full = x.meta_get("tsql_moment") if isinstance(x, exp.Expression) else None
    if rc.postgres and kind == "datetime" and full is not None and full.ticks % 10:
        ticked = _pg_tick_moment(full)
        if ticked is not None:
            x = literal_for(ticked, "datetime2", 6, rc)
    skind, sdigits = _precise(x, rc)  # a PostgreSQL timestamp value: its stored digits, never the grid
    fine = kind_of(x, rc)[0] in ("datetime2", "time")  # the declared T-SQL kind (a PostgreSQL timestamp is datetime)
    if skind == "time":
        x = _time_1900(x, rc)
    tsql_type = type_text(kind, digits)
    fraction = skind in ("datetime2", "time") and sdigits > 0 or (rc.oracle and skind is None
                                                                  and ora_storage(x, rc) == "TIMESTAMP")
    if kind == "datetime":
        if fraction:
            rounded = dt_round(x, rc)
        else:
            rounded = ["CAST(", x, " AS TIMESTAMP(3))"]
        return _node(_grid_final(node, value, x, kind, skind, rc, safe, rounded), tsql_type, atomic=True,
                     ora="TIMESTAMP")
    if kind == "smalldatetime":
        rounded = _o_smalldatetime(x, fine) if rc.oracle else _p_smalldatetime(x, fine)
        return _node(_grid_final(node, value, x, kind, skind, rc, safe, rounded), tsql_type, atomic=True,
                     ora="DATE")
    full = x.meta_get("tsql_moment") if isinstance(x, exp.Expression) else None
    if full is not None and kind == "datetime2" and skind == "datetime2" and sdigits is not None and digits < sdigits:
        return literal_for(round_digits(full, digits) or _largest(digits), "datetime2", digits, rc)
    if rc.postgres and digits == 7 and skind == "datetime2" and sdigits == 7:
        rc.warn("W09", rule="D14")
    if skind == "datetime" and digits > 3:
        exact = dt_exact(x, rc, digits)
        if exact is not None:
            if rc.postgres and digits == 7:
                rc.warn("W09", rule="D14")
            x, skind, sdigits = exact, "datetime2", 9
    if rc.oracle:
        return _node(o_timestamp(x, digits, skind, sdigits, rc), tsql_type, atomic=True, ora="TIMESTAMP")
    rounds = skind in ("datetime2", "time", "datetimeoffset") or skind == "datetime" and not _null_value(value)
    if rounds and sdigits is not None and sdigits > digits < 6:
        return _node(read_once(x, node, lambda read: ts_round(read, digits, rc)), tsql_type, atomic=True,
                     ora="TIMESTAMP")
    return _node(["CAST(", x, " AS TIMESTAMP(%d))" % min(digits, 6)], tsql_type, atomic=True, ora="TIMESTAMP")


def _grid_final(node, value, x, kind, skind, rc, safe, rounded):
    """D14: the grid rounding ``rounded`` of the date value ``x`` (of the D14 kind ``skind``) inside the range of
    datetime or smalldatetime of the target finalizer (``tsql_casts.finalize``, ``grid_guard``: round, then check;
    Msg 242, TRY: NULL); ``rounded`` itself for a source without a range (time, datetime, smalldatetime into
    datetime, a value of unknown kind) and for a value that the edge pass guarded already
    (``tsql_edges.range_guard`` of a result edge or an assignment)."""
    family = skind if skind in ("date", "datetime2", "datetime", "smalldatetime") else None
    if family is None:
        return rounded
    to = build_type(kind)
    context = tsql_edges.implicit_context(node) or ("assign" if node.meta_get("tsql_cast_src") == "assign" else None)
    stype = tsql_edges.cast_source_type(node) or sql_type(value)
    if tsql_edges.needs_guard(stype, to, context):
        return rounded
    guarded = finalize(x, to, rc, safe=safe, family=family, rounded=rounded)
    return guarded if guarded is not None else rounded


def _d15(node, rc, value, kind, digits, style, safe):
    """D15: CAST(x AS TIME): Oracle has no TIME type (text); PostgreSQL CAST(x AS TIME)."""
    x = _value(value, rc)
    skind = kind_of(x, rc)[0]
    if skind == "time":
        return None
    if skind == "datetime" and digits > 3:
        exact = dt_exact(x, rc, digits)
        if exact is not None and rc.postgres and digits == 7:
            rc.warn("W09", rule="D15")
        x = exact or x
    return _node(time_of(_ts_if_date(x, rc), digits, rc), type_text("time", digits), atomic=True)


def _tick_days(x, rc):
    """The float day number of a datetime on the 1/300 s grid: its whole ticks since 1900-01-01, divided once by the
    ticks of a day (.003 is 1/300 s: measured, '2020-01-01 00:00:00.003' is 4.3829000000038577E4). PostgreSQL divides
    two doubles: a numeric quotient keeps too few digits."""
    unrounded = _form(unparen(x), UNROUNDED)
    if unrounded is not None:
        x = _node(unrounded, "datetime", ora="TIMESTAMP")
    if rc.oracle:
        return _node(["CAST((ROUND((TRUNC(", x, ", 'MI') - DATE '1900-01-01') * %d) + ROUND(EXTRACT(SECOND FROM "
                      % TICKS_PER_DAY, _ts(x), ") * 300)) / %d AS BINARY_DOUBLE)" % TICKS_PER_DAY], "float", atomic=True)
    return _node(["CAST(ROUND(EXTRACT(EPOCH FROM ", x, " - ", T0, ") * 300) AS DOUBLE PRECISION) / %d"
                  % TICKS_PER_DAY], "float")


def _d21(node, rc, value, kind, digits, style, safe):
    """D21: CAST(datetime AS FLOAT) (days since 1900-01-01) and CAST(number AS DATETIME). On Oracle the day count
    of a DATE is ``x - DATE '1900-01-01'``; a value whose storage is not known to be DATE (a derived column of a union
    of a date and a datetime is a TIMESTAMP(3): ``-`` gives an INTERVAL there, ORA-00932) takes the form that reads
    both storages. A datetime on the grid counts ticks (``_tick_days``), a PostgreSQL timestamp or an Oracle
    TIMESTAMP(n) of more digits its stored value. A number to datetime or smalldatetime goes through the target
    finalizer: the day number rounded half away from zero to a whole tick of 1/300 s or a whole minute
    (measured), the range check of that count (Msg 8115; TRY: NULL), then the datetime of
    the count (``units_moment``); a literal folds through the facts model (``days_moment``)."""
    if kind is None:
        x = _value(value, rc)
        if rc.oracle and ora_storage(x, rc, only_known=True) == "DATE":
            return _node(["CAST(", x, " - DATE '1900-01-01' AS BINARY_DOUBLE)"], "float", atomic=True)
        if not stored_digits(x, rc):
            return _tick_days(x, rc)
        if rc.oracle:
            return _node(["CAST((CAST(", x, " AS DATE) - DATE '1900-01-01') + (EXTRACT(SECOND FROM ", _ts(x),
                          ") - FLOOR(EXTRACT(SECOND FROM ", _ts(x), "))) / 86400 AS BINARY_DOUBLE)"], "float",
                         atomic=True)
        return _node(["CAST(EXTRACT(EPOCH FROM ", x, " - ", T0, ") / 86400 AS DOUBLE PRECISION)"], "float",
                     atomic=True)
    final = finalize(value, build_type(kind), rc, safe=safe, node=node)
    if final is None:
        rc.refuse("R25", node=node, detail="CAST(%s AS %s): the number type of the day number is unknown here, and "
                  "SQL Server rounds it to the grid of %s by its type" % (value.sql(dialect="tsql")[:60], kind, kind))
    return final


def _d17(node, rc, value, kind, digits, style, safe):
    return d17_column(node, rc, value, kind, digits, style, safe)


def _dto_range(wall, out, kind, safe, rc):
    """A datetimeoffset value converted to datetime or smalldatetime (``out``, the rounded wall), in the range of
    the type, by the target finalizer: SQL Server
    raises Msg 242 for a wall time that rounds before 1753-01-01 (datetime; '1752-12-31 23:59:59.9983334' rounds into
    the range, the facts) or outside 1900-01-01 .. 2079-06-06 23:59 (smalldatetime; from 30 s up); TRY_ gives
    NULL. A wall time that rounds past 9999-12-31 23:59:59.997 raises Msg 242 too (TRY_ gives NULL): SQL Server caps a
    datetime2 value there, but not a datetimeoffset value. The error is of the conversion class (Oracle ORA-01722,
    PostgreSQL invalid input) and names the wall time, so that the branch waits for the run
    time."""
    return finalize(wall, build_type(kind), rc, safe=safe, family="datetimeoffset", rounded=out)


def _dto_digits(node, x, digits, sdigits, rc):
    """D22: CAST(datetimeoffset AS datetimeoffset(n)): the local date and time rounded half up to n digits (as
    datetime2(n), ``ts_round``) with the offset kept; the identity when n keeps every digit. The value keeps the
    wall and delta forms on PostgreSQL, and an output column shows the SQL Server text."""
    tsql_type = type_text("datetimeoffset", digits)
    rounds = sdigits is None or digits < sdigits
    if rc.oracle:
        if rounds:
            wall = ["CAST(", x, " AS TIMESTAMP(9))"]
            new = _node([x, " + (", ts_round(wall, digits, rc), " - ", wall, ")"], tsql_type, ora="TSTZ")
        else:
            new = _node([x], tsql_type, atomic=True, ora="TSTZ")
        return _finish_dto(node, new, rc)
    wall, delta = _form(x, "wall"), _form(x, "delta")
    if wall is None or delta is None:
        rc.refuse("R42", node=node)
        return None
    if rounds:
        wall = ts_round(_node(wall, "datetime2(6)", ora="TIMESTAMP"), digits, rc)
        main = ["(", wall, ") AT TIME ZONE (", delta, ")"]
    else:
        main = _pieces(x)
    new = _node(main, tsql_type, ora="TSTZ", forms={"wall": wall, "delta": delta})
    return _finish_dto(node, new, rc)


def _d22_cast(node, rc, value, kind, digits, style, safe):
    """D22: CAST(x AS DATETIMEOFFSET) (offset +00:00) and CAST of a datetimeoffset value to another date type
    (its local date and time), in the scope of ``dto_scope``. A text literal is read by ``_dto_literal`` (with the
    CONVERT style); a date, datetime, smalldatetime, datetime2 or time value becomes datetime2(n) first. From a
    datetimeoffset value:
    the wall time (``_dto_wall``) to date, datetime and smalldatetime (in their range, ``_dto_range``), datetime2(n)
    (rounded half up once, D14's ``o_timestamp`` and ``ts_round``: the native CAST AS TIMESTAMP(n) rounds a tie
    before 2000 down on PostgreSQL and takes one precision for a statement on Oracle) and time(n); to
    datetimeoffset(n) ``_dto_digits``. A style of a
    conversion between date types is not read (SQL Server reads a style for a text only, as D13 and D14)."""
    if kind == "datetimeoffset" and str_literal(unparen(value)):
        return _dto_literal(node, rc, literal_text(unparen(value)), digits, safe, style)
    if kind == "datetimeoffset" and _null_value(value):
        return _finish_dto(node, _dto(_typed_null("datetime2", digits, rc), rc, offset="+00:00"), rc)
    x = _value(value, rc)
    skind, sdigits = kind_of(x, rc)
    if kind == "datetimeoffset":
        if skind == "datetimeoffset":
            return _dto_digits(node, x, digits, sdigits, rc)
        if skind in ("date", "datetime", "smalldatetime", "datetime2", "time"):
            # the value in the declared digits first (SQL Server 2022: CAST(datetime AS datetimeoffset) is the exact
            # k/300 s value in 7 digits, CAST(datetime2 AS datetimeoffset(3)) rounds to 3 digits)
            x = _d14(node, rc, x, "datetime2", digits, None, safe)
        return _finish_dto(node, _dto(x, rc, offset="+00:00"), rc)
    if kind not in DATE_TIME_KINDS:
        return None
    wall = _dto_wall(x, rc, node)
    if wall is None:
        return None
    if kind == "date":
        if rc.oracle:
            return _node(["TRUNC(", wall, ")"], "date", atomic=True, ora="DATE")
        return _node(["CAST(", wall, " AS DATE)"], "date", atomic=True)
    if kind == "time":
        return _node(time_of(wall, digits, rc), type_text("time", digits), atomic=True)
    if kind == "datetime":
        full = _wall_moment(x) if rc.postgres else None
        ticked = _pg_tick_moment(full) if full is not None and full.ticks % 10 else None
        if ticked is not None:
            wall = literal_for(ticked, "datetime2", 6, rc)
        out = dt_round(wall, rc)
        return _node(_dto_range(wall, out, kind, safe, rc), "datetime", atomic=True, ora="TIMESTAMP")
    if kind == "smalldatetime":
        out = _o_smalldatetime(wall, True) if rc.oracle else _p_smalldatetime(wall, True)
        return _node(_dto_range(wall, out, kind, safe, rc), "smalldatetime", atomic=True,
                     ora="DATE" if rc.oracle else None)
    tsql_type = type_text(kind, digits)
    if rc.oracle:
        return _node(o_timestamp(wall, digits, "datetimeoffset", sdigits, rc), tsql_type, atomic=True,
                     ora="TIMESTAMP")
    if sdigits is not None and sdigits > digits < 6:
        return _node(ts_round(wall, digits, rc), tsql_type, atomic=True, ora="TIMESTAMP")
    return _node(["CAST(", wall, " AS TIMESTAMP(%d))" % min(digits, 6)], tsql_type, atomic=True, ora="TIMESTAMP")


CAST_BUILDERS = {"D13": _d13, "D14": _d14, "D15": _d15, "D17": _d17, "D21": _d21, "D22": _d22_cast}
