import datetime as dt
import re

from sqlglot import exp

from . import tsql_binding
from .tsql_base import REFUSAL_VARIANTS, is_star, literal_text, str_literal, tsql_name, unparen
from .tsql_date_nodes import FRACTION_ORDER, DateSql, _form, _node
from .tsql_date_text import (OFFSET_DIGITS, _int_value, _parse, _style_value, _typed_null, kind_of, offset_literal,
                             offset_match, plain_blanks, type_text)
from .tsql_date_values import _case_branch, _derived_sources, _projected, _result_values, _value
from .tsql_nodes import is_choose
from .tsql_outputs import _source_output_items
from .tsql_setops import _setop_inner
from .tsql_types import _branches
from .tsql_zones_data import OLD_NAMES, WINDOWS_ZONES


def _pg_wall(x):
    """PostgreSQL: the local date and time of a datetimeoffset value (its ``wall`` form), else the value
    (``final_dto_read_check`` refuses a datetimeoffset value that a rule reads directly)."""
    return _form(x, "wall") or x


DTO_INSTANT = "tsql_dto_instant"
PG_INSTANT_PARTS = ("second",) + FRACTION_ORDER


def _instant(node):
    """``node`` (a DateSql) marked as a read of the instant of the datetimeoffset values that it holds: DATEDIFF
    (SQL Server counts the boundaries in UTC), DATEPART of the second or a fraction (an offset is whole minutes), the
    conversion to a time zone (``final_dto_read_check``)."""
    node.meta[DTO_INSTANT] = True
    return node


# -- D22: time zones and datetimeoffset ---------------------------------------------------------------------------------

OFFSET_TEXT = re.compile(r"([+-])([0-9]{2}):([0-9]{2})")


def _iana_zone(name, rc):
    """The IANA name of a Windows time zone name (T-SQL AT TIME ZONE) that the target knows, else None. The zone file of
    Oracle 19c is older than the newest IANA names (``OLD_NAMES``)."""
    zone = WINDOWS_ZONES.get(name.strip().lower())
    return OLD_NAMES.get(zone, zone) if rc.oracle else zone


def _offset_argument(node):
    """The offset of TODATETIMEOFFSET as ``+hh:mm``: of a text literal in that form or of a whole number of minutes,
    else None."""
    node = unparen(node)
    minutes = _int_value(node)
    if minutes is not None:
        return offset_literal("-" if minutes < 0 else "+", *divmod(abs(minutes), 60))
    found = OFFSET_TEXT.fullmatch(literal_text(node) or "")
    return offset_literal(found.group(1), int(found.group(2)), int(found.group(3))) if found else None


def _offset_text(delta):
    """PostgreSQL text '+hh:mm' of an offset interval."""
    return ["CASE WHEN ", delta, " < INTERVAL '0' THEN '-' || TO_CHAR(-(", delta, "), 'HH24:MI') ELSE '+' || "
            "TO_CHAR(", delta, ", 'HH24:MI') END"]


def _dto(x, rc, zone=None, offset=None, convert=False):
    """A datetimeoffset value: ``x`` attached to a zone or a fixed offset, or (``convert``) the datetimeoffset ``x``
    moved to a zone. Oracle TIMESTAMP WITH TIME ZONE; PostgreSQL timestamptz with the wall and delta forms (W26)."""
    kind, digits = kind_of(x, rc)
    # the digits of the value (SQL Server 2022 measured: TODATETIMEOFFSET and AT TIME ZONE of a smalldatetime are
    # datetimeoffset(0), of a date datetimeoffset(7))
    tsql_type = type_text("datetimeoffset", OFFSET_DIGITS.get(kind, digits) if kind is not None else 7)
    if rc.oracle:
        if convert:
            return _node([x, " AT TIME ZONE '%s'" % zone], tsql_type, ora="TSTZ")
        # CAST AS TIMESTAMP keeps 6 digits: a value of 7 digits (datetime2(7), the exact fraction of a datetime)
        # keeps them in TIMESTAMP(9)
        precise = "(9)" if kind in ("datetime2", "datetimeoffset") and digits is not None and digits > 6 else ""
        return _node(["FROM_TZ(CAST(", x, " AS TIMESTAMP%s), '%s')" % (precise, zone or offset)], tsql_type,
                     atomic=True, ora="TSTZ")
    rc.warn("W26", rule="D22")
    if convert:
        wall = _instant(_node(["(", x, ") AT TIME ZONE '%s'" % zone], "datetime2(6)", atomic=True, ora="TIMESTAMP"))
        utc = _instant(_node(["(", x, ") AT TIME ZONE 'UTC'"], "datetime2(6)", atomic=True, ora="TIMESTAMP"))
        return _instant(_node([x], tsql_type, atomic=True, ora="TSTZ",
                              forms={"wall": [wall], "delta": ["(", wall, ") - (", utc, ")"]}))
    if offset is not None:
        return _node([x, " AT TIME ZONE INTERVAL '%s'" % offset], tsql_type, ora="TSTZ",
                     forms={"wall": [x], "delta": ["INTERVAL '%s'" % offset]})
    return _node([x, " AT TIME ZONE '%s'" % zone], tsql_type, ora="TSTZ",
                 forms={"wall": [x], "delta": [x, " - ((", x, " AT TIME ZONE '%s') AT TIME ZONE 'UTC')" % zone]})


def _shown(node, rc):
    """The text that SQL Server shows for a datetimeoffset output column (yyyy-mm-dd hh:mi:ss[.f]+hh:mm)."""
    if rc.oracle:
        text = _node(["TO_CHAR(", node, ", 'YYYY-MM-DD HH24:MI:SS') || RTRIM(RTRIM(TO_CHAR(", node,
                      ", '.FF7'), '0'), '.') || TO_CHAR(", node, ", 'TZH:TZM')"], "nvarchar(40)", atomic=True)
        text.meta["tsql_dto_text"] = True
        return text
    wall, delta = _form(node, "wall"), _form(node, "delta")
    text = _node(["TO_CHAR(", wall, ", 'YYYY-MM-DD HH24:MI:SS') || RTRIM(RTRIM(TO_CHAR(", wall,
                  ", '.US'), '0'), '.') || ", _offset_text(delta)], "nvarchar(40)", atomic=True)
    text.meta["tsql_dto_text"] = True
    return text


def _output_query(node):
    query = _dto_projection(node)[0]
    while query is not None and (isinstance(query.parent, (exp.SetOperation, exp.Paren))
                                 or isinstance(query.parent, exp.Subquery) and not query.parent.alias):
        query = query.parent
    return query


def _inserted(node):
    query = _output_query(node)
    return query is not None and (isinstance(query.parent, exp.Insert)
                                  or isinstance(query, exp.Subquery) and _inserted(query))


def _makes_table(node):
    query = _output_query(node)
    if query is None:
        return False
    return isinstance(query.parent, exp.Create) or isinstance(query, exp.Subquery) and _makes_table(query) \
        or query.parent is None and any(select.args.get("into") for select in _branches(query, False) or ())


def _finish_dto(node, new, rc):
    if not _projected(node) or _inserted(node) and not _deduplicated(_dto_projection(node)[0]):
        return new
    return _shown(new, rc)


DTO_OUTPUTS = (exp.Paren, exp.Case, exp.If, exp.Coalesce, exp.Nullif, exp.Max, exp.Min, exp.AnyValue, exp.Window)


def _result_column(node):
    """True when ``node`` is an output column of the result of the statement (``_projected`` in the SELECT of the
    statement or of a branch of its set operation; not a derived table, a CTE, a subquery or an INSERT source)."""
    if not _projected(node):
        return False
    query = node.parent.parent if isinstance(node.parent, exp.Alias) else node.parent
    while isinstance(query.parent, (exp.SetOperation, exp.Paren)):
        query = query.parent
    return query.parent is None


def _unshown_dto(value, rc):
    """True when ``value`` (an output column, or an item that an output column reads) is a datetimeoffset value that no
    D22 rule showed and that has no wall and delta forms on PostgreSQL (a CASE, IIF, COALESCE, ISNULL, NULLIF, MIN,
    MAX or window value of datetimeoffset values); on Oracle every such value of ``DTO_OUTPUTS`` (fail closed: a
    client shows no offset), and on both targets a D22 value that no SELECT showed (a VALUES table holds its TIMESTAMP WITH TIME ZONE, and SELECT x FROM (VALUES (..)) t(x) showed it
    without the offset; a derived table and a CTE show it, ``_finish_dto``, measured: PostgreSQL
    showed the VALUES value '2024-01-01 01:00:00.123456 +08:00' as 2023-12-31 17:00:00.123456+00:00)."""
    if kind_of(value, rc)[0] != "datetimeoffset":
        return False
    inner = unparen(value)
    if isinstance(inner, DateSql):
        return not inner.meta.get("tsql_dto_text")
    if rc.oracle:
        return isinstance(inner, DTO_OUTPUTS)
    return _form(inner, "wall") is None or _form(inner, "delta") is None


def d22_output(node, rc):
    """D22: an output column of the result whose value is a datetimeoffset that no D22 rule showed. A D22 value in
    parentheses gets the SQL Server text (``_shown``), as
    without them. On PostgreSQL a CASE, IIF, COALESCE, ISNULL, NULLIF, MIN, MAX or window value of datetimeoffset
    values has no wall and delta forms: the grid would show the instant in the session time zone, not the offset of
    the value (R42, as D16 and D23 refuse its text). On Oracle such a value is refused too: its local time is right,
    but a client shows it without
    the offset. An output column that reads a derived table, a VALUES table or a CTE (``exp.Column``) is refused when
    an item that it reads is such a value (``_derived_sources``: the binding), also through an
    intermediate column and a ``*`` (``_column_sources``: SELECT x FROM (SELECT x FROM
    (VALUES (CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0)), 1)) AS a(x, k)) AS t showed 2024-01-01 01:00:00
    on Oracle). A ``*`` of the result over a statement whose VALUES table holds such a value is refused too (fail
    closed: SELECT * FROM (VALUES (..)) AS a(x, k) lost the offset on both targets)."""
    if not _result_column(node):
        return None
    if is_star(node):
        if any(_unshown_dto(item, rc) for values in node.root().find_all(exp.Values) for row in values.expressions
               for item in (row.expressions if isinstance(row, exp.Tuple) else [row])):
            rc.refuse("R42", node=node, message=None if rc.postgres else REFUSAL_VARIANTS["R42_output"])
        return None
    if isinstance(node, exp.Column):
        items = (_derived_sources(node, rc) or []) + (_column_sources(node, rc)[0] or [])
        if any(_unshown_dto(item, rc) for item in items):
            rc.refuse("R42", node=node, message=None if rc.postgres else REFUSAL_VARIANTS["R42_output"])
        return None
    if kind_of(node, rc)[0] != "datetimeoffset":
        return None
    inner = unparen(node)
    if isinstance(inner, DateSql) and inner is not node and (rc.oracle or _form(inner, "wall") is not None):
        return _shown(inner, rc)
    if _unshown_dto(node, rc):
        rc.refuse("R42", node=node, message=None if rc.postgres else REFUSAL_VARIANTS["R42_output"])
    return None


def _result_function(node):
    """True for a COALESCE, ISNULL, CASE, IIF, CHOOSE or NULLIF node (``_result_values`` names its results; a WHEN
    branch of a CASE is the CASE)."""
    if _case_branch(node):
        return False
    return isinstance(node, (exp.Coalesce, exp.Case, exp.If, exp.Nullif)) or is_choose(node)


def _dto_result(node, rc):
    """True when the result type of the result function ``node`` is datetimeoffset: SQL Server takes the type of
    highest precedence of its results (datetimeoffset is above every other date, time and text type), ISNULL and
    NULLIF the type of the first argument."""
    first = isinstance(node, exp.Nullif) or isinstance(node, exp.Coalesce) and node.args.get("is_null")
    for value in [node.this] if first else _result_values(node):
        value = unparen(value)
        if value is None:
            continue
        if _dto_result(value, rc) if _result_function(value) else kind_of(value, rc)[0] == "datetimeoffset":
            return True
    return False


DTO_RESULT_DETAIL = ("a COALESCE, ISNULL, CASE, IIF, CHOOSE or NULLIF with a datetimeoffset result and a text, a value "
                     "of another date or time type or a nested COALESCE, ISNULL, CASE, IIF, CHOOSE or NULLIF among "
                     "its results: SQL Server converts each result to the datetimeoffset type and scale of the "
                     "result. Convert each result to datetimeoffset(n) with CAST first")


def d22_result(node, rc):
    """D22, the owner of the results of a datetimeoffset COALESCE, ISNULL, CASE, IIF, CHOOSE or NULLIF on both targets
    : every result is NULL or a datetimeoffset value of its own scale (a CAST, a column, a variable, a
    function, MIN, MAX, a subquery). A text, a value of another date or time type or a nested result function is
    refused in every context (R25), because SQL Server converts it to the type and scale of the result: three
    earlier conversions each left a silent form (measured on SQL Server 2022:
    DATEPART(millisecond, COALESCE(CASE WHEN 1 = 0 THEN CAST(NULL AS datetime2(1)) ELSE CAST(NULL AS
    datetimeoffset(0)) END, '2024-01-01 00:00:00.1 +00:00')) is 100, both targets gave 0). The rule runs with the
    literal rules, before an expression rule can type a result."""
    if not _result_function(node) or not _dto_result(node, rc):
        return None
    for value in _result_values(node):
        value = unparen(value)
        if value is None or isinstance(value, exp.Null):
            continue
        if _result_function(value) or kind_of(value, rc)[0] != "datetimeoffset":
            rc.refuse("R25", node=node, detail=DTO_RESULT_DETAIL)
            return None
    return None


ZONED_KINDS = ("datetime", "smalldatetime", "datetime2", "datetimeoffset")
OPERAND_DETAIL = {
    "AT TIME ZONE": "AT TIME ZONE of a %s value (SQL Server Msg 8116: its argument is a datetime, smalldatetime, "
                    "datetime2 or datetimeoffset value). Convert it to datetime2 first",
    "TODATETIMEOFFSET": "TODATETIMEOFFSET of a %s value (the target does not read it as SQL Server does). Convert it "
                        "to datetime2 first",
}


def _zone_operand(node, value, function, rc):
    """The value of ``function`` (AT TIME ZONE or TODATETIMEOFFSET) that gets the zone, or None (R25): a datetime,
    smalldatetime, datetime2 or datetimeoffset value, a value of unknown type, and for TODATETIMEOFFSET a date
    or a text literal, read as datetime2(7). A
    PostgreSQL date becomes a timestamp: AT TIME ZONE of a date reads it as a timestamptz."""
    x = _value(value, rc)
    kind = kind_of(x, rc)[0]
    text = literal_text(unparen(x)) if kind is None and function == "TODATETIMEOFFSET" else None
    if text is not None:
        dateformat = rc.session.get("dateformat", "mdy")
        return _parse(text, "datetime2", 7, None, dateformat, rc, safe=False, node=node)
    if kind == "date" and function == "TODATETIMEOFFSET":
        return x if rc.oracle else _node(["CAST(", x, " AS TIMESTAMP(6))"], "datetime2(7)", atomic=True,
                                         ora="TIMESTAMP")
    dtype = rc.type_of(x) if kind is None else None
    if kind in ZONED_KINDS or kind is None and dtype is None and not str_literal(unparen(x)):
        return x
    name = kind or (dtype.sql(dialect="tsql").lower() if dtype is not None else "varchar")
    rc.refuse("R25", node=node, detail=OPERAND_DETAIL[function] % name)
    return None


def d22_zone(node, rc):
    """D22: ``x AT TIME ZONE 'Windows zone'``, TODATETIMEOFFSET, SWITCHOFFSET (R42)."""
    name = tsql_name(node)
    if name == "SWITCHOFFSET":
        rc.refuse("R42", node=node, message=None if rc.postgres else REFUSAL_VARIANTS["R42_switchoffset"])
        return None
    if name == "TODATETIMEOFFSET" and len(node.expressions) == 2:
        offset = _offset_argument(node.expressions[1])
        if offset is None:
            rc.refuse("R25", node=node, detail="TODATETIMEOFFSET needs an offset literal such as '+08:00', or a whole "
                                               "number of minutes such as 480, from -14:00 to +14:00")
            return None
        x = _zone_operand(node, node.expressions[0], name, rc)
        if x is None:
            return None
        kind, digits = kind_of(x, rc)
        if rc.postgres and kind == "datetimeoffset" and _form(x, "wall") is not None:
            x = _node(_form(x, "wall"), type_text("datetime2", digits), ora="TIMESTAMP")
        return _finish_dto(node, _dto(x, rc, offset=offset), rc)
    if not isinstance(node, exp.AtTimeZone):
        return None
    zone_text = literal_text(unparen(node.args.get("zone")))
    zone = _iana_zone(zone_text or "", rc)
    if zone is None:
        rc.refuse("R25", node=node, detail="time zone %s (not in the Windows zone list)" % (zone_text or "?"))
        return None
    x = _zone_operand(node, node.this, "AT TIME ZONE", rc)
    if x is None:
        return None
    convert = kind_of(x, rc)[0] == "datetimeoffset"
    return _finish_dto(node, _dto(x, rc, zone=zone, convert=convert), rc)


def _dto_literal(node, rc, text, digits, safe, style=None):
    """D22: a text converted to datetimeoffset(n) (SQL Server 2022 measured): the date and time read as datetime2(n)
    with the L01 parse rules (the CONVERT style, else DATEFORMAT for the numeric forms), then the offset of the
    text: +hh:mm or +h:mm up to +-14:00, Z, or none (+00:00). Another offset (+14:01, +0530, GMT, +08:00:00) is Msg
    241: R50, TRY_ NULL. The local part is read with no offset of its own: a second offset ('.. +08:00 +00:00',
    '.. +08:00Z') is Msg 241 too."""
    style_value = _style_value(style)
    if style is not None and style_value is None:
        rc.refuse("R25", node=node, detail="CONVERT style %s of a text to datetimeoffset" % style.sql())
        return None
    text = plain_blanks(text, False)
    found = offset_match(text)
    body, offset = text, "+00:00"
    if found:
        body = found.group("dt")
        if found.group("z") is None:
            given = offset_literal(found.group("sign"), int(found.group("h")), int(found.group("m")))
            if given is None:
                if not safe:
                    rc.refuse("R50", node=node, text=text)
                    return None
                return _finish_dto(node, _dto(_typed_null("datetime2", digits, rc), rc, offset=offset), rc)
            offset = given
    dateformat = rc.session.get("dateformat", "mdy")
    x = _parse(body, "datetime2", digits, style_value, dateformat, rc, safe=safe, node=node, local=True)
    if x is None:
        return None
    if _dto_utc_outside(x.meta_get("tsql_moment") if isinstance(x, exp.Expression) else None, offset):
        if safe:
            return _finish_dto(node, _dto(_typed_null("datetime2", digits, rc), rc, offset=offset), rc)
        rc.refuse("R50", node=node, message=REFUSAL_VARIANTS["R50_utc"].format(text=text))
        return None
    return _finish_dto(node, _dto(x, rc, offset=offset), rc)


def _dto_utc_outside(moment, offset):
    """True when the UTC time of the local ``moment`` at ``offset`` (+hh:mm) is outside 0001-01-01 00:00:00 ..
    9999-12-31 23:59:59.9999999; the targets gave the local time."""
    if moment is None:
        return False
    sign = -1 if offset.startswith("-") else 1
    hours, minutes = (int(part) for part in offset[1:].split(":"))
    try:
        moment.when - sign * dt.timedelta(hours=hours, minutes=minutes)
    except OverflowError:
        return True
    return False


def _dto_wall(x, rc, node):
    """The local date and time of the datetimeoffset value ``x`` (a TIMESTAMP): Oracle CAST(x AS TIMESTAMP(9)) (the
    fields of its own zone), PostgreSQL the wall form of D22; a PostgreSQL value without it (a CASE of
    datetimeoffset values, a derived column) is R42: CAST(timestamptz AS TIMESTAMP) is the wall of the session time
    zone, not of the offset of the value."""
    if rc.oracle:
        lineage = _dto_lineage(x, rc)
        if lineage == "text":
            wall = _node(["TO_TIMESTAMP(REGEXP_REPLACE(", x, ", '.{6}$'), 'YYYY-MM-DD HH24:MI:SS.FF9')"],
                         "datetime2(7)", atomic=True, ora="TIMESTAMP")
            wall.meta[DTO_TEXT_WALL] = True
            return wall
        if lineage != "value":
            rc.refuse("R25", node=node, detail=DTO_LINEAGE_DETAIL)
            return None
        return _node(["CAST(", x, " AS TIMESTAMP(9))"], "datetime2(7)", atomic=True, ora="TIMESTAMP")
    wall = _form(x, "wall")
    if wall is None or _form(x, "delta") is None:
        rc.refuse("R42", node=node)
        return None
    return _node(wall, "datetime2(6)", ora="TIMESTAMP")


def _wall_moment(x):
    """The full moment (``literal_for`` meta ``tsql_moment``, every digit) of the local date and time of the
    PostgreSQL datetimeoffset value ``x`` when its wall form is one datetime2 literal (a datetimeoffset literal, D22),
    else None. The PostgreSQL literal keeps 6 digits, so a 7th digit near a 1/300 s tick midpoint moved the datetime
    to the other tick (CAST(CAST('2024-02-29 13:45:10.9983334 +05:30' AS
    datetimeoffset(7)) AS datetime) is 13:45:11 on SQL Server, the local time rounded as for datetime2; the
    cut .998333 gave 13:45:10.997); the conversion to datetime takes the tick of the full value
    (``_pg_tick_moment``)."""
    pieces = [piece for piece in _form(x, "wall") or () if not (isinstance(piece, str) and not piece.strip())]
    if len(pieces) != 1 or not isinstance(pieces[0], exp.Expression):
        return None
    return pieces[0].meta_get("tsql_moment")


DTO_LINEAGE_DETAIL = ("a datetimeoffset value of a derived table, CTE or subquery whose source the translator cannot "
                      "follow to its text (an output behind *, a branch that is no SELECT or VALUES, or a mix of "
                      "texts and values): Oracle holds such a value as the SQL Server text, and its conversion "
                      "needs the source")
DTO_LINEAGE_DEPTH = 32


def _dto_lineage(x, rc, depth=0):
    """The source of the datetimeoffset value ``x`` on Oracle: "text" when every value that it reads is the SQL
    Server text that an inner SELECT showed (``_shown``: a derived table, a CTE, a VALUES table or a scalar subquery
    projects it as yyyy-mm-dd hh:mi:ss[.f]+hh:mm
    CAST(c.x AS TIMESTAMP(9)) of the text raised ORA-01843), through every intermediate column of the binding
    resolver, and through every branch of the set operation of a value query
    (``_query_items``); "value" when it is a datetimeoffset value of the target (an expression, a catalogue column);
    None when a derived source is unknown (an output behind ``*``) or mixes texts and values."""
    inner = unparen(x)
    if depth > DTO_LINEAGE_DEPTH:
        return None
    if isinstance(inner, exp.Column):
        binding = tsql_binding.binding_of(inner, rc)
        if binding is not None and binding.kind == "catalogue":
            return "value"
        items = _derived_sources(inner, rc)
        if items is None:
            return None
    elif isinstance(inner, (exp.Subquery, exp.Select, exp.SetOperation)):
        items = _query_items(inner)
        if items is None:
            return None
    elif isinstance(inner, DateSql) and inner.meta.get("tsql_dto_text"):
        return "text"
    else:
        return "value"
    found = set()
    for item in items:
        item = item.this if isinstance(item, exp.Alias) else item
        if isinstance(item, exp.Null):
            continue
        found.add(_dto_lineage(item, rc, depth + 1))
    if len(found) != 1:
        return None
    return found.pop()


def _query_items(query):
    """The one item of each SELECT branch of the value query ``query`` (a scalar subquery, the query of IN, or the
    bare query of a quantified comparison: sqlglot gives = SOME (SELECT ..) and >= ALL (SELECT ..) no Subquery node),
    through every set operation (UNION, UNION ALL, EXCEPT, INTERSECT, nested or in parentheses), or None when a branch
    is no SELECT or has another number of items, or an item is ``*``
    (measured on SQL Server 2022: CONVERT(varchar(40), (SELECT CAST('2024-01-01 01:00:00
    +08:00' AS datetimeoffset(0)) UNION ALL SELECT NULL WHERE 1=0), 127) is 2023-12-31T17:00:00Z; the branches show
    the SQL Server text, and a read of the UNION body as a native value raised ORA-30175 and "function
    pg_catalog.timezone(unknown, text) does not exist")."""
    while isinstance(query, exp.Subquery) and isinstance(query.this, exp.Subquery):
        query = query.this
    branches = _branches(query, False)
    if not branches:
        return None
    items = []
    for branch in branches:
        if len(branch.expressions) != 1 or is_star(branch.expressions[0]):
            return None
        items.append(branch.expressions[0])
    return items


def _query_star(query):
    """True when a SELECT branch of the value query ``query`` reads ``*``: in a statement that shows a datetimeoffset
    text, its value can be that text, which ``_dto_lineage`` cannot follow (measured on SQL Server 2022:
    CONVERT(varchar(40), (SELECT * FROM (SELECT CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0)) AS x) AS
    t), 127) is 2023-12-31T17:00:00Z, both targets raised)."""
    while isinstance(query, exp.Subquery) and isinstance(query.this, exp.Subquery):
        query = query.this
    return any(is_star(item) for branch in _branches(query, False) or ()
               for item in branch.expressions)


def _column_sources(column, rc, depth=0):
    """(items, starred) of the column reference ``column``: the items that it reads in every branch and row, through
    each intermediate column of a derived table, a VALUES table or a CTE and through the ``*`` of a derived table or a
    CTE (the binding resolver, ``tsql_binding.through_star``); starred is True when the chain passes a ``*``. A
    column of the catalogue is an item (behind a ``*``: no item). Items None when a source is unknown."""
    binding = tsql_binding.binding_of(column, rc)
    if binding is None or binding.origin.kind == "catalogue":
        return ([column] if binding is not None else None), False
    origin, starred = binding.origin, False
    while origin.kind == "derived" and origin.index is None:
        inner = tsql_binding.through_star(origin, rc) if depth <= DTO_LINEAGE_DEPTH else None
        if inner is None:
            return None, True
        origin, starred, depth = inner.origin, True, depth + 1
        if origin.kind == "catalogue":
            return [], True
    items = _source_output_items(origin)
    if items is None:
        return None, starred
    out = []
    for item in items:
        bare = unparen(item)
        if not isinstance(bare, exp.Column):
            out.append(item)
            continue
        found, star = _column_sources(bare, rc, depth + 1) if depth < DTO_LINEAGE_DEPTH else (None, False)
        starred = starred or star
        if found is None:
            return None, starred
        out.extend(found)
    return out, starred


def _star_text(column, rc):
    """True when the column reference ``column`` reads an output behind the ``*`` of a derived table or a CTE that can
    be the shown text of a datetimeoffset (``_dto_lineage`` "text", or a source that is unknown: fail closed)
    (measured on SQL Server 2022: DATEPART(hour, t.x) of SELECT * FROM
    (SELECT CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0)) AS x) AS a is 1, Oracle raised ORA-01843 and
    PostgreSQL "operator does not exist: text = timestamp with time zone" for a comparison; ORDER BY x sorted the
    text on both targets: rows 2, 1 for 1, 2)."""
    items, starred = _column_sources(column, rc)
    if not starred:
        return False
    return items is None or any(_dto_lineage(item, rc) != "value" for item in items
                                if not isinstance(item.unalias(), exp.Null))


DTO_TEXT_DETAIL = ("a datetimeoffset value of a derived table, a CTE, a scalar subquery or the result that %s on Oracle "
                   "and PostgreSQL: the target holds it as the SQL Server text there, which compares, sorts, groups "
                   "and removes duplicates as a text, not as the instant that SQL Server compares (13:00 +08:00 and "
                   "05:00 +00:00 are one value there)")
DTO_TEXT_READ_DETAIL = ("a datetimeoffset value of a derived table, a CTE, a scalar subquery or the result that "
                        "DATEPART, DATENAME, YEAR, MONTH, DAY, DATEDIFF, EOMONTH, FORMAT, TODATETIMEOFFSET or a "
                        "conversion to text reads on Oracle and PostgreSQL: the target holds it as the SQL Server "
                        "text there, which these forms read as a timestamp (ORA-01843, ORA-01722; PostgreSQL: no "
                        "function of a text); only the Oracle conversion to a date or time type reads that text")
DTO_TEXT_WRITE_DETAIL = ("a datetimeoffset value that a statement writes from a derived table or a CTE, or into the "
                         "new table of SELECT INTO: Oracle and PostgreSQL hold it as the SQL Server text there. Write "
                         "the value in the SELECT list of an INSERT into a table with a datetimeoffset column")
DTO_TEXT_WALL = "tsql_dto_text_wall"


def _dto_projection(node):
    """(SELECT, item) when ``node`` (through parentheses and an alias) is an item of the projection of a SELECT,
    else (None, None)."""
    child, parent = node, node.parent
    while isinstance(parent, exp.Paren):
        child, parent = parent, parent.parent
    if isinstance(parent, exp.Alias):
        child, parent = parent, parent.parent
    if isinstance(parent, exp.Select) and any(item is child for item in parent.expressions):
        return parent, child
    return None, None


def _deduplicated(select):
    """True when the rows of ``select`` lose their duplicates: SELECT DISTINCT, or a branch of UNION, INTERSECT or
    EXCEPT without ALL."""
    if select.args.get("distinct"):
        return True
    parent = select.parent
    while isinstance(parent, (exp.SetOperation, exp.Paren, exp.Subquery)):
        if isinstance(parent, exp.SetOperation) and parent.args.get("distinct", True) is not False:
            return True
        if isinstance(parent, exp.Subquery):
            break
        parent = parent.parent
    return False


def _shown_order(query):
    """True when an ORDER BY item of ``query`` (a SELECT or a set operation) names a result column whose value is the
    shown text of a datetimeoffset (its alias or its position)."""
    order = query.args.get("order")
    if order is None:
        return False
    first = query
    while isinstance(first, exp.SetOperation):
        first = first.this
    while isinstance(first, (exp.Paren, exp.Subquery)):
        first = first.this
    if not isinstance(first, exp.Select):
        return False
    shown = {}
    for index, item in enumerate(first.expressions, start=1):
        value = unparen(item.this if isinstance(item, exp.Alias) else item)
        if isinstance(value, DateSql) and value.meta.get("tsql_dto_text"):
            shown[index] = True
            shown[(item.alias_or_name or "").lower()] = True
    for ordered in order.expressions:
        key = ordered.this
        if isinstance(key, exp.Column) and not key.table and shown.get((key.name or "").lower()):
            return True
        if isinstance(key, exp.Literal) and not key.is_string and key.name.isdigit() and shown.get(int(key.name)):
            return True
    return False


DTO_SET_DETAIL = ("a set operation (UNION, EXCEPT, INTERSECT) whose column holds a datetimeoffset value in one branch "
                  "and a value of another type (a date, a datetime2, a typed NULL) in another branch on Oracle and "
                  "PostgreSQL: the target holds the datetimeoffset as the SQL Server text there, which does not "
                  "combine with the other value (ORA-01790; PostgreSQL: UNION types text and timestamp cannot be "
                  "matched); SQL Server converts the other value to datetimeoffset. Convert every branch to "
                  "datetimeoffset")


def _shown_mix(query, rc):
    """True when a column of the set operation ``query`` (the outermost of its chain) reads the shown text of a
    datetimeoffset (``_dto_lineage`` "text") in one branch and another value that is not NULL in another branch
    (measured on SQL Server 2022: SELECT CAST('2024-01-01 01:00:00 +08:00' AS
    datetimeoffset(0)) AS v UNION ALL SELECT CAST('2020-01-01' AS datetime2(0)) gives the two datetimeoffset
    values, also as a derived table, a CTE or a scalar subquery and with a date or a typed NULL; Oracle raised
    ORA-01790, PostgreSQL "UNION types text and timestamp without time zone cannot be matched"). The edge pass
    refuses the other value only when it is not yet lowered (``tsql_edges.DTO_DETAIL``)."""
    if _setop_inner(query):
        return False
    branches = _branches(query, False)
    if not branches or any(len(branch.expressions) != len(branches[0].expressions) for branch in branches):
        return False
    for index in range(len(branches[0].expressions)):
        found = set()
        for branch in branches:
            item = branch.expressions[index].unalias()
            if is_star(item) or isinstance(item, exp.Null):
                continue
            found.add(_dto_lineage(item, rc) == "text")
        if found == {True, False}:
            return True
    return False


def final_dto_text_check(root, rc):
    """Oracle: a datetimeoffset that a derived table, a CTE or the result shows as the SQL Server text
    (``_shown``) is a text there, and SQL Server compares the instant: GROUP BY, COUNT(DISTINCT), a join on it,
    ROW_NUMBER() OVER (ORDER BY it), UNION, SELECT DISTINCT and ORDER BY of the shown text gave other rows (13:00
    +08:00 and 05:00 +00:00 are one value there). Fail closed (R25): the shown text is read only as an output (a
    projection, also of a derived table), by IS NULL, by COUNT and by the conversion to a date or time type (the text
    wall form of ``_dto_wall``, marked ``DTO_TEXT_WALL``). Any other D rule that reads it (DATEPART, DATENAME, YEAR,
    DATEDIFF, EOMONTH, FORMAT, TODATETIMEOFFSET, CAST or CONVERT to a text type) read the text as a timestamp
    (ORA-01843, ORA-01722): R25.

    PostgreSQL shows the text too (``_shown``) and the check runs on both
    targets (measured on SQL Server 2022: DATEPART(hour, c.x) of WITH c AS (SELECT CAST('2024-01-01 01:00:00.123456
    +08:00' AS datetimeoffset(7)) AS x) is 1, PostgreSQL raised "function pg_catalog.extract(unknown, text) does not
    exist"; WHERE c.x = .. raised; DATEDIFF(day, ..) gave 0 for 1). A scalar subquery that reads the text is checked
    as a column (DATEPART(hour, (SELECT CAST(.. AS datetimeoffset(7)))) raised ORA-01843 on Oracle), also with a set
    operation as its body and as the bare query of = SOME (..) and >= ALL (..). Only the
    Oracle conversion to a date or time type reads the text (PostgreSQL ``_dto_wall`` has no text wall form)."""
    shown = [node for node in root.find_all(DateSql) if node.meta.get("tsql_dto_text")]
    if not shown:
        return
    for node in shown:
        select, _ = _dto_projection(node)
        if select is not None and _deduplicated(select):
            rc.refuse("R25", node=node, detail=DTO_TEXT_DETAIL % "removes duplicates (DISTINCT, UNION)")
            return
        if _inserted(node) or _makes_table(node):
            rc.refuse("R25", node=node, detail=DTO_TEXT_WRITE_DETAIL)
            return
    for query in root.find_all(exp.Select, exp.SetOperation):
        if _shown_order(query):
            rc.refuse("R25", node=query, detail=DTO_TEXT_DETAIL % "orders the rows")
            return
    for query in root.find_all(exp.SetOperation):
        if _shown_mix(query, rc):
            rc.refuse("R25", node=query, detail=DTO_SET_DETAIL)
            return
    values = list(root.find_all(exp.Column)) + [query for query in root.find_all(exp.Subquery) if not query.alias
                                                and not isinstance(query.parent, (exp.From, exp.Join, exp.Exists,
                                                                                  exp.SetOperation, exp.Lateral))] + [
        quantified.this for quantified in root.find_all(exp.Any, exp.All)
        if isinstance(quantified.this, (exp.Select, exp.SetOperation))]
    for column in values:
        lineage = _dto_lineage(column, rc)
        if lineage is None and not isinstance(column, exp.Column) and _query_star(column):
            rc.refuse("R25", node=column, detail=DTO_LINEAGE_DETAIL)
            return
        if lineage is None and isinstance(column, exp.Column) and _star_text(column, rc):
            lineage = "text"
        if lineage != "text":
            continue
        select, _ = _dto_projection(column)
        if select is not None:
            if _deduplicated(select):
                rc.refuse("R25", node=column, detail=DTO_TEXT_DETAIL % "removes duplicates (DISTINCT, UNION)")
                return
            if _inserted(column) or _makes_table(column):
                rc.refuse("R25", node=column, detail=DTO_TEXT_WRITE_DETAIL)
                return
            continue
        parent = column.parent
        while isinstance(parent, exp.Paren):
            parent = parent.parent
        if isinstance(parent, exp.Is) or (isinstance(parent, DateSql) and parent.meta.get(DTO_TEXT_WALL)) or (
                isinstance(parent, exp.Count) and not isinstance(parent.this, exp.Distinct)):
            continue
        if isinstance(parent, DateSql):
            rc.refuse("R25", node=column, detail=DTO_TEXT_READ_DETAIL)
            return
        rc.refuse("R25", node=column, detail=DTO_TEXT_DETAIL % "compares, sorts or groups")
        return


def final_dto_read_check(root, rc):
    """PostgreSQL, the one owner of the reads of a datetimeoffset value: a timestamptz holds no offset,
    so a D rule reads the local date and time of a datetimeoffset value only from its wall form (``_pg_wall``,
    ``_dto_wall``), whose text holds the local parts and not the value. Every DateSql that holds a datetimeoffset
    value itself (a hole) is refused (R42) unless the rule marked it as a read of the instant (``_instant``: DATEDIFF,
    DATEPART of the second or a fraction, the conversion to a time zone). So a value without the wall form (a
    COALESCE, ISNULL, CASE, IIF, CHOOSE or NULLIF of datetimeoffset values, MIN, MAX, a window, a column of a derived
    table, a CTE, a VALUES table or a set operation) cannot reach a read of its local parts by any rule or context
    (measured on SQL Server 2022: DATEPART(hour, COALESCE(CAST(NULL AS datetimeoffset(0)), CAST('2024-01-01
    01:00:00 +08:00' AS datetimeoffset(0)))) is 1, PostgreSQL gave 17 in the UTC session; DATEPART(minute, ..) of
    an offset +05:30 is 0, PostgreSQL gave 30). A catalogue column (a PostgreSQL timestamptz column, read in the
    UTC session of a client) is the value of the session."""
    if not rc.postgres:
        return
    for node in root.find_all(DateSql):
        if node.meta.get(DTO_INSTANT):
            continue
        for child in node.expressions:
            value = unparen(child)
            if kind_of(value, rc)[0] != "datetimeoffset":
                continue
            if isinstance(value, exp.Column):
                binding = tsql_binding.binding_of(value, rc)
                if binding is not None and binding.kind == "catalogue":
                    continue
            rc.refuse("R42", node=value, message=REFUSAL_VARIANTS["R42_read"])
