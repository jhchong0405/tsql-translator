import math
from fractions import Fraction

from sqlglot import exp

from . import tsql_binding
from . import tsql_convert
from . import tsql_facts
from . import tsql_names
from . import tsql_owner
from .tsql_base import CASTS, REFUSAL_VARIANTS, T, _func, is_star, set_type
from .tsql_collation import _mode, _note_off, _resolved_collation, _sort_key, early_collation
from .tsql_nodes import (_ident, _ref, _template, _type_copy, cast_parts, int_value, null_constant, own_aggregates)
from .tsql_outputs import _kind, _star_columns
from .tsql_types import sql_type


# -- Q15, Q16, Q17, Q06 -------------------------------------------------------------------------------------------

WINDOW_PARTS = {"partition_by": "PARTITION BY", "order": "ORDER BY", "spec": "a ROWS or RANGE frame"}
WINDOW_NAME_DETAIL = ("the window name %s: the WINDOW clause of its query does not define it, or defines it through "
                      "itself (SQL Server raises an error)")
WINDOW_TWICE_DETAIL = "%s in a window and also in the named window %s that it uses (SQL Server raises an error)"


def _window_parts(window, named, rc, chain=()):
    """{argument: value} of the PARTITION BY, the ORDER BY and the frame of ``window``: its own parts, then the parts of
    the named window that it uses (``named``: {lower name: definition}; a definition can use a later one). Refused: a
    name without a definition, a cycle and a part that is given twice."""
    parts = {key: window.args[key] for key in WINDOW_PARTS if window.args.get(key)}
    if window.args.get("alias") is None:
        return parts
    name = window.alias.lower()
    base = named.get(name)
    if base is None or name in chain:
        rc.refuse("R25", node=window, detail=WINDOW_NAME_DETAIL % window.alias)
        return parts
    for key, value in _window_parts(base, named, rc, chain + (name,)).items():
        if key in parts:
            rc.refuse("R25", node=window, detail=WINDOW_TWICE_DETAIL % (WINDOW_PARTS[key], window.alias))
        parts.setdefault(key, value)
    return parts


def _pg_window_clause(definitions, used, parts):
    """True when PostgreSQL reads the WINDOW clause and its uses with the same meaning: a window that uses a named one
    adds no PARTITION BY, that window comes first in the clause and has no frame, and a definition is no other name
    alone. An IGNORE NULLS function and a percentile function need the parts in place (Q13, Q14)."""
    before = {}
    for window in definitions:
        base = before.get(window.alias.lower())
        if window.args.get("alias") is not None and (
                base is None or window.args.get("partition_by") or parts[id(base)].get("spec")
                or not any(window.args.get(key) for key in WINDOW_PARTS)):
            return False
        before[window.name.lower()] = window
    for window in used:
        base = before.get(window.alias.lower())
        if isinstance(window.this, exp.IgnoreNulls) or _percentile_window(window):
            return False
        if base is not None and (window.args.get("partition_by") or parts[id(base)].get("spec") and any(
                window.args.get(key) for key in WINDOW_PARTS)):
            return False
    return True


def q15_window_clause(root, rc):
    """Q15: the named windows of a WINDOW clause are written in the place of their names, each with its own copy of the
    parts. Oracle 19c has no WINDOW clause; PostgreSQL keeps one that it reads as SQL Server does
    (``_pg_window_clause``)."""
    for select in list(root.find_all(exp.Select)):
        definitions = select.args.get("windows") or []
        used = [w for w in select.find_all(exp.Window) if w.args.get("alias") is not None and w.arg_key != "windows"
                and w.find_ancestor(exp.Select) is select]
        if not definitions and not used:
            continue
        named = {}
        for window in definitions:
            named.setdefault(window.name.lower(), window)
        parts = {id(window): _window_parts(window, named, rc) for window in definitions + used}
        if rc.postgres and _pg_window_clause(definitions, used, parts):
            continue
        for window in used:
            for key, value in parts[id(window)].items():
                if window.args.get(key) is None or key == "partition_by" and not window.args[key]:
                    window.set(key, [item.copy() for item in value] if isinstance(value, list) else value.copy())
            window.set("alias", None)
        select.set("windows", None)
        rc.applied("Q15")
    return None


GROUP_ALL_DETAIL = ("GROUP BY ALL with a WHERE clause: SQL Server also shows each group whose rows all fail the WHERE "
                    "clause (COUNT 0, the other aggregates NULL)")


def q16_with_rollup(root, rc):
    """Q16: GROUP BY a, b WITH ROLLUP / WITH CUBE -> GROUP BY ROLLUP (a, b) / CUBE (a, b). GROUP BY ALL, which
    PostgreSQL reads as the quantifier of the grouping sets and Oracle does not know: the word goes without a WHERE
    clause (each group has a row then), else R25."""
    for group in list(root.find_all(exp.Group)):
        if group.args.get("all"):
            if not any(group.args.get(key) for key in ("expressions", "rollup", "cube", "grouping_sets")):
                rc.refuse("R49", node=group.parent, detail="GROUP BY ALL without a grouping expression")
            if group.parent.args.get("where") is not None:
                rc.refuse("R25", node=group, detail=GROUP_ALL_DETAIL)
            group.set("all", None)
            rc.applied("Q16")
        for key, cls in (("rollup", exp.Rollup), ("cube", exp.Cube)):
            items = group.args.get(key)
            if items and len(items) == 1 and not items[0].expressions and group.expressions:
                group.set(key, [cls(expressions=[e.copy() for e in group.expressions])])
                group.set("expressions", [])
                rc.applied("Q16")
    return None


def q17_grouping_id(root, rc):
    """Q17: GROUPING_ID(a, b) -> GROUPING(a, b) on PostgreSQL (the multi-argument GROUPING gives the same bit mask)."""
    for node in list(root.find_all(exp.GroupingId)):
        node.replace(exp.Grouping(expressions=[e.copy() for e in node.expressions]))
        rc.applied("Q17")
    return None


def _select_null(node):
    return isinstance(node, exp.Subquery) and isinstance(node.this, exp.Select) \
        and node.this.args.get("from_") is None and len(node.this.expressions) == 1 \
        and isinstance(node.this.expressions[0], (exp.Null, exp.Literal))


def q06_order_by_select_null(root, rc):
    """Q06: ORDER BY (SELECT NULL) and OVER (ORDER BY (SELECT NULL)) -> ORDER BY NULL on Oracle."""
    for ordered in list(root.find_all(exp.Ordered)):
        if _select_null(ordered.this):
            ordered.set("this", exp.Null())
            rc.applied("Q06")
    return None


# -- Q13, Q14 (PostgreSQL windows) --------------------------------------------------------------------------------

def _percentile_window(node):
    return isinstance(node, exp.Window) and isinstance(node.this, exp.WithinGroup) \
        and isinstance(node.this.this, (exp.PercentileCont, exp.PercentileDisc))


PG_PERCENTILE_CONT = (
    "(SELECT CASE WHEN FLOOR(q.rn) = CEIL(q.rn) THEN q.s[CAST(FLOOR(q.rn) AS INT)] ELSE (CEIL(q.rn) - q.rn) * "
    "q.s[CAST(FLOOR(q.rn) AS INT)] + (q.rn - FLOOR(q.rn)) * q.s[CAST(CEIL(q.rn) AS INT)] END FROM (SELECT "
    "CAST(p__frac AS DOUBLE PRECISION) * (COUNT(u.v) - 1) + 1 AS rn, ARRAY_AGG(CAST(u.v AS DOUBLE PRECISION) ORDER BY "
    "u.v%s) FILTER (WHERE NOT u.v IS NULL) AS s FROM unnest(p__arr) AS u(v)) AS q)")
PG_PERCENTILE_DISC = "(SELECT percentile_disc(p__frac) WITHIN GROUP (ORDER BY u.v%s) FROM unnest(p__arr) AS u(v))"
PG_PERCENTILE_TEXT = "(SELECT p__pick FROM unnest(p__arr) AS u(v))"
PG_SORTED_TEXTS = "(array_agg(u.v ORDER BY p__key%s, u.v COLLATE \"C\") FILTER (WHERE NOT u.v IS NULL))"
PG_TEXT_POSITION = "CAST(GREATEST(CEIL(CAST(p__frac AS DOUBLE PRECISION) * COUNT(u.v)), 1) AS INT)"
ORACLE_PERCENTILE_CONT = ("CASE WHEN FLOOR(r__rn) = CEIL(r__rn) THEN w__a ELSE (CEIL(r__rn) - r__rn) * w__a + "
                          "(r__rn - FLOOR(r__rn)) * w__b END")


def _oracle_nth(window, ordered, position, own_value=False, text=False):
    """``NTH_VALUE(TO_BINARY_DOUBLE(x), GREATEST(position, 1)) OVER (PARTITION BY .. ORDER BY x [DESC] NULLS LAST
    ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)``: the value at a 1-based position of the sorted
    values of the partition that are not NULL (they sort first). The partition keys and the sorted value are copies of
    the user's nodes without a mark, so the text rules and the rename pass read them. ``own_value``: the value itself.
    ``text``: of equal texts the binary-smallest one first."""
    value = ordered.this.copy() if own_value else tsql_owner.mark(_func("TO_BINARY_DOUBLE", ordered.this.copy()))
    nth = _func("NTH_VALUE", value, _func("GREATEST", position, exp.Literal.number(1)))
    order = exp.Order(expressions=[exp.Ordered(this=ordered.this.copy(), desc=bool(ordered.args.get("desc")),
                                               nulls_first=False)])
    if text:
        order.append("expressions", exp.Ordered(this=ordered.this.copy(), nulls_first=False))
        order.expressions[1].meta["tsql_shim"] = True
    spec = exp.WindowSpec(kind="ROWS", start="UNBOUNDED", start_side="PRECEDING", end="UNBOUNDED",
                          end_side="FOLLOWING")
    return exp.Window(this=nth, partition_by=[p.copy() for p in window.args.get("partition_by") or ()], order=order,
                      spec=spec)


PERCENTILE_UNFOLDED = ("a %s fraction that the translator cannot evaluate as a constant number (write a number "
                       "literal, a variable of a constant, or + - * / of these)")


def _source_ident(source, rc):
    """The identifier that names ``source`` in the target text (its alias, else its table name), as the rename pass
    writes it."""
    if source.alias:
        return tsql_names.free_ident(source.alias, rc.target, "table_alias")
    info = rc.table(source)
    if info is not None:
        return tsql_names.catalogue_ident(rc.oracle and info.synonym or info.name, rc.target, "table")
    return tsql_names.free_ident(source.alias_or_name, rc.target, "table")


def _percentile_fraction(window, select, rc):
    """The fraction of PERCENTILE_CONT / PERCENTILE_DISC: a fraction below 0, above 1 or NULL raises Msg 8727 (a literal
    2, -0.1, NULL, the expression 1.0 + 1 and a variable of 2; 0 and 1 are valid), a fraction that reads a column raises
    Msg 8726 (it must be a constant). The rewrite of Q13 computes the rank from the fraction and gave NULL or a value.
    The fraction is the value of ``percentile_fractions``, folded with the SQL Server types before P9: outside the
    range, NULL or a column it is refused with the SQL Server message, and a fraction that the typed fold does not
    evaluate (SQRT(0.25), RAND(), a variable of a query value) is refused too."""
    function = window.this.this
    fraction = function.this
    name = function.sql_name()
    if fraction is None or _reads_row(fraction):
        rc.refuse("R25", node=select, message=REFUSAL_VARIANTS["R25_percentile_constant"].format(function=name))
        return
    if isinstance(fraction, exp.Null) or null_constant(fraction):
        rc.refuse("R25", node=select, message=REFUSAL_VARIANTS["R25_percentile_range"])
        return
    value = function.meta_get(FRACTION_KEY)
    if value == FRACTION_NULL or isinstance(value, Fraction) and not 0 <= value <= 1:
        rc.refuse("R25", node=select, message=REFUSAL_VARIANTS["R25_percentile_range"])
    elif isinstance(value, tsql_facts.Raise):
        rc.refuse("R25", node=select, detail=PERCENTILE_RAISES % (name, "Msg %s" % value.msg if value.msg else
                                                                   "an error"))
    elif not isinstance(value, Fraction):
        rc.refuse("R25", node=select, detail=PERCENTILE_UNFOLDED % name)


def _reads_row(fraction):
    """True when ``fraction`` reads a column of the row (not one inside a subquery of it, such as the value of a
    variable that a query assigns)."""
    for column in fraction.find_all(exp.Column):
        node = column.parent
        while node is not None and node is not fraction and not isinstance(node, (exp.Subquery, exp.Query)):
            node = node.parent
        if node is None or node is fraction:
            return True
    return False


VALUE_QUERY_HOLDERS = (exp.Exists, exp.Any, exp.All, exp.From, exp.Join, exp.Lateral, exp.SetOperation,
                       exp.Subquery, exp.CTE)
SET_VALUE_DETAIL = ("a scalar subquery whose body is a set operation (UNION, UNION ALL, EXCEPT, INTERSECT), used as "
                    "one value: SQL Server types that value by the data type precedence of every branch, and the "
                    "translator reads the type of one branch only, so the target value or its error can differ. "
                    "Write the value as one SELECT")


def value_query(node):
    """True when the Subquery ``node`` is a scalar subquery: a subquery used as one value (an item, an operand, an
    argument, a DECLARE or SET value, a VALUES item, an IN list item). Not the query of IN, EXISTS, ANY, SOME and
    ALL, a derived table, an APPLY, a CTE, a branch of a set operation, the rows of INSERT or a statement."""
    parent = node.parent
    if parent is None or node.alias or isinstance(parent, VALUE_QUERY_HOLDERS):
        return False
    if isinstance(parent, exp.In) and node.arg_key == "query":
        return False
    return not (isinstance(parent, exp.Insert) and node.arg_key == "expression")


def value_queries(root, rc):
    """P3, on each statement that the parser read (before P4 reduces the batch and V01 reads the variable values):
    the one owner of a scalar subquery. A set operation (UNION, UNION ALL, EXCEPT, INTERSECT, nested
    or in parentheses) as the body is R25 (``SET_VALUE_DETAIL``): SQL Server types the value by the precedence of
    every branch, and the type rules of the translator read one branch (P7 the first; measured on SQL Server 2022:
    ``(SELECT NULL WHERE 1 = 0 UNION ALL SELECT 7) / 2`` is 3, both targets gave 3.5; ``DECLARE @t tinyint = (SELECT
    YEAR(order_date) .. UNION ALL ..)`` is Msg 220, both targets gave 2024; ``DECLARE @v int = (SELECT NULL ..
    UNION ALL ..)`` is NULL, PostgreSQL raised "function trunc(text) does not exist"). The query of IN, EXISTS, ANY,
    SOME and ALL, a derived table and a CTE keep their rules.

    Decision B: extra parentheses, ``((SELECT v))``, are ``(SELECT v)`` on SQL Server (measured: each form of the
    case set h1 gives the value of its one-SELECT body), so the outer Subquery goes here and every rule reads the
    one-SELECT body (``_pg_integer_form`` read ``((SELECT @b))`` as no integer form: PostgreSQL raised "operator does
    not exist: integer = boolean"; ``_v01_value_family`` gave "unknown": ORA-00932 for DATEADD of a date variable)."""
    for node in list(root.find_all(exp.Subquery)):
        if not value_query(node):
            continue
        while isinstance(node.this, exp.Subquery) and not node.this.alias \
                and not any(value is not None and value != [] for key, value in node.args.items() if key != "this"):
            inner = node.this
            node.replace(inner)
            node = inner
        body = node.this
        while isinstance(body, exp.Subquery) and not body.alias:
            body = body.this
        if isinstance(body, exp.SetOperation):
            rc.refuse("R25", node=node, detail=SET_VALUE_DETAIL)


ORDER_TWICE_DETAIL = ("SQL Server raises an error here (Msg 169: a column has been specified more than once in the "
                      "order by list; columns in the order by list must be unique)")
ORDER_STAR_DETAIL = ("an ORDER BY position over a * whose columns the translator cannot list, with an ORDER BY name or "
                     "expression: SQL Server raises Msg 169 when the two name one column")
ORDER_UNKNOWN = "unknown"
ORDER_SOURCE = "tsql_order_source"


def order_sources(statement):
    """Before V01: each ORDER BY of a
    query with two or more keys keeps a copy of its source keys and of the source items of its first SELECT in
    ``meta[ORDER_SOURCE]``. ``order_duplicates`` compares these: V01 writes the value of a variable in its place
    (``order_id + @a, order_id + @b`` with equal values gave two equal keys; SQL Server 2022 returns rows) and the
    item of an assignment SELECT in the place of a position (``ORDER BY 1, 2`` of ``@x = order_id, @y = order_id``
    gave two equal keys; SQL Server returns rows)."""
    for order in statement.find_all(exp.Order):
        query = order.parent
        if not isinstance(query, (exp.Select, exp.SetOperation)) or order.arg_key != "order" \
                or len(order.expressions) < 2:
            continue
        first = tsql_binding.first_select(query)
        if first is not None:
            order.meta[ORDER_SOURCE] = ([ordered.this.copy() for ordered in order.expressions],
                                        [item.copy() for item in first.expressions])


def order_duplicates(root, rc):
    """After P7 (the binding resolver reads the catalogue tables): the ORDER BY of a query (a SELECT or a set
    operation, also of a derived table, a CTE and a subquery; not of a window and not WITHIN GROUP) that names one
    column twice is R25 with Msg 169: a name, a position, an alias, a qualified name and one expression
    twice (``ORDER BY 1, order_id``, ``order_id ASC, order_id DESC``, ``v, o.order_id``, ``NEWID(), NEWID()``,
    ``(order_id), order_id``). An item of the ORDER BY is the select item that it names (a position, an alias, a
    name, an expression equal to the item; the first such item) or its own expression (``_order_identity``): two
    aliases of one column (``ORDER BY v, w``), an expression and the column (``order_id + 0, order_id``), ``order_id
    + 1, 1 + order_id`` and two subqueries pass there and stay."""
    for order in list(root.find_all(exp.Order)):
        query = order.parent
        if not isinstance(query, (exp.Select, exp.SetOperation)) or order.arg_key != "order" \
                or len(order.expressions) < 2:
            continue
        first = tsql_binding.first_select(query)
        if first is None:
            continue
        source = order.meta_get(ORDER_SOURCE)
        sources, source_items = source if source is not None and len(source[0]) == len(order.expressions) \
            else ([ordered.this for ordered in order.expressions], first.expressions)
        items = _order_items(first, source_items, rc)
        keys = [_order_identity(key, first, items, rc) for key in sources]
        if any(key is not None and key[0] == "position" for key in keys) \
                and any(key is not None and key[0] == "expr" for key in keys):
            rc.refuse("R25", node=order, detail=ORDER_STAR_DETAIL)
        seen = set()
        for ordered, key in zip(order.expressions, keys):
            if key is None:
                continue
            if key in seen:
                rc.refuse("R25", node=ordered, detail=ORDER_TWICE_DETAIL)
            seen.add(key)


def _order_items(select, source_items, rc):
    """[(output name, canonical text)] of the source items of ``select`` with each ``*`` listed by the binding
    resolver (a catalogue table in its column order, a derived table, a CTE or a VALUES table by its output names);
    the list stops with ``ORDER_UNKNOWN`` at a ``*`` that it cannot list. The item of an assignment (``@x =
    order_id``) is its source (SQL Server 2022: ``ORDER BY 1, order_id`` is Msg 169 there). The output name of an
    item is its alias (also the string form ``'v' = expr``, ``tsql_names.string_alias``, whose source is its
    expression) or the name of a column reference; an item that is not a column and has no alias (a literal, a
    variable, an expression, a function call) has none."""
    out = []
    for item in source_items:
        if isinstance(item, exp.EQ) and isinstance(item.this, exp.Parameter):
            out.append(("", _order_canon(item.expression, select, rc)))
            continue
        named = tsql_names.string_alias(item)
        if named is not None:
            out.append((named[0].lower(), _order_canon(named[1], select, rc)))
            continue
        if not is_star(item):
            name = item.alias if isinstance(item, exp.Alias) else item.name if isinstance(item, exp.Column) else ""
            out.append(((name or "").lower(), _order_canon(item.unalias(), select, rc)))
            continue
        qualifier = (item.table or "").lower() if isinstance(item, exp.Column) else ""
        for relation in tsql_binding.relations(select):
            name = tsql_binding.relation_name(relation)
            if qualifier and name != qualifier:
                continue
            kind, source, columns, _, info = tsql_binding.describe(relation, rc)
            names = list(info.columns) if kind == "catalogue" else tsql_binding.outputs(kind, source, columns)
            if names is None:
                out.append(ORDER_UNKNOWN)
                return out
            out.extend((column, "%s.%s" % (name, column)) for column in names)
    return out


def _order_canon(node, select, rc):
    """The text of the expression ``node`` with each column as relation.name (the binding resolver of ``select``),
    each variable as its lower-case name, and the grouping of the parse tree: the parentheses of the source go, and
    each operator that is an operand of an operator gets its own (measured on SQL Server 2022: ``(order_id + 1) *
    customer_id, order_id + 1 * customer_id`` and ``order_id + (customer_id + 1), order_id + customer_id + 1``
    return rows; ``order_id + (1 * customer_id), order_id + 1 * customer_id``, ``-(order_id), -order_id`` and
    ``order_id + @a, order_id + @A`` are Msg 169)."""
    copy = node.copy()
    while isinstance(copy, exp.Paren):
        copy = copy.this
    for paren in list(copy.find_all(exp.Paren)):
        paren.replace(paren.this)
    if isinstance(copy, exp.Column):
        return _order_column(copy, select, rc)
    for column in list(copy.find_all(exp.Column)):
        column.replace(exp.column(_order_column(column, select, rc)))
    for param in list(copy.find_all(exp.Parameter)):
        param.replace(exp.Var(this="@" + param.name.lower()))
    operators = (exp.Binary, exp.Neg, exp.Not, exp.BitwiseNot)
    operands = [n for n in copy.find_all(*operators) if n is not copy and isinstance(n.parent, operators)]
    for operand in reversed(operands):
        operand.replace(exp.Paren(this=operand.copy()))
    return copy.sql(dialect="tsql")


def _order_column(column, select, rc):
    qualifier, name = (column.table or "").lower(), (column.name or "").lower()
    found = tsql_binding.lookup(select, qualifier, name, rc)
    if isinstance(found, tsql_binding.Binding) and found.scope is not None:
        qualifier = tsql_binding.relation_name(found.scope)
    return "%s.%s" % (qualifier, name)


def _order_identity(key, select, items, rc):
    """("item", index) for an ORDER BY item that names a select item, ("expr", text) for another expression, None
    for an item that SQL Server does not compare (a subquery, a position out of range, a V01 value), or ("position",
    index) for a position over a ``*`` that ``_order_items`` cannot list (two positions are two columns)."""
    while isinstance(key, exp.Paren):
        key = key.this
    if key.find(exp.Subquery) is not None:
        return None
    if isinstance(key, exp.Literal) and not key.is_string:
        if key.meta_get("tsql_v01_value") or key.meta_get("tsql_type") or not key.name.isdigit():
            return None
        index = int(key.name) - 1
        known = items[:items.index(ORDER_UNKNOWN)] if ORDER_UNKNOWN in items else items
        if 0 <= index < len(known):
            return ("item", index)
        return ("position", index) if ORDER_UNKNOWN in items else None
    known = [item for item in items if item != ORDER_UNKNOWN]
    if isinstance(key, exp.Column) and not key.table:
        name = (key.name or "").lower()
        for index, (output, _) in enumerate(known):
            if output == name:
                return ("item", index)
    canon = _order_canon(key, select, rc)
    for index, (_, text) in enumerate(known):
        if text == canon:
            return ("item", index)
    return ("expr", canon)


FRACTION_KEY = "tsql_fraction"
FRACTION_NULL = "null"
FRACTION_FAMILIES = {"tinyint": "int", "smallint": "int", "int": "int", "bigint": "bigint", "decimal": "decimal",
                     "numeric": "decimal", "float": "float", "real": "real", "money": "money",
                     "smallmoney": "smallmoney", "bit": "bit"}
PERCENTILE_RAISES = "a %s fraction that SQL Server cannot compute (%s)"


def percentile_fractions(root, rc):
    """The fraction of each PERCENTILE_CONT / PERCENTILE_DISC .. OVER of ``root``, folded with the SQL Server types
    while the tree is T-SQL (after V01 and P7, before P9 lowers the casts):
    ``meta[FRACTION_KEY]`` of the function is the exact value (``Fraction``), ``FRACTION_NULL``, a
    ``tsql_facts.Raise`` or None (no constant). ``_percentile_fraction`` reads it in Q13."""
    for window in root.find_all(exp.Window):
        if _percentile_window(window):
            function = window.this.this
            function.meta[FRACTION_KEY] = _typed_fraction(function.this) if function.this is not None else None


def _typed_fraction(node):
    """The value of the T-SQL constant number expression ``node`` as SQL Server computes it (measured on SQL Server
    2022, build stage 2: CAST(1.1 AS decimal(2,0)) is 1, 3 / 2 is 1, CONVERT(decimal(3,2), 0.555)
    is 0.56, 2 / 3.0 is 0.666666): a literal is the value of its type (``tsql_facts.source_value``: a float literal
    its binary64 value), a CAST or CONVERT to a number type converts it (``tsql_facts.convert``: the rounding and the
    range of the target), an int division truncates, a decimal division truncates at the scale of its type, a float
    operation rounds to binary64, + - * are exact in their decimal type. ``FRACTION_NULL`` for a TRY_ conversion that
    fails, a ``tsql_facts.Raise`` where SQL Server raises, None for any other expression."""
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Neg):
        value = _typed_fraction(node.this)
        return -value if isinstance(value, Fraction) else value
    dtype = sql_type(node)
    key = tsql_convert.type_key(dtype)
    family = FRACTION_FAMILIES.get(tsql_convert.type_family(key))
    if family is None:
        return None
    if isinstance(node, exp.Literal) and not node.is_string:
        _, precision, scale = tsql_facts.target_parts(key)
        value = tsql_facts.source_value(family, node.name, precision, scale)
        return value if isinstance(value, (Fraction, tsql_facts.Raise)) else None
    if isinstance(node, CASTS):
        value, to, safe, style = cast_parts(node)
        inner = _typed_fraction(value) if value is not None and style is None else None
        source = FRACTION_FAMILIES.get(tsql_convert.type_family(tsql_convert.type_key(sql_type(value)))) \
            if value is not None else None
        if not isinstance(inner, Fraction) or source is None or to is None:
            return inner if not isinstance(inner, Fraction) else None
        out = tsql_facts.convert(tsql_convert.type_key(to), source, inner)
        if isinstance(out, tsql_facts.Raise):
            return FRACTION_NULL if safe else out
        return out if isinstance(out, Fraction) else None
    if not isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div)):
        return None
    left, right = _typed_fraction(node.this), _typed_fraction(node.expression)
    if not isinstance(left, Fraction):
        return left
    if not isinstance(right, Fraction):
        return right
    if family in ("float", "real"):
        left, right = tsql_facts.binary64(left), tsql_facts.binary64(right)
    if isinstance(node, exp.Div):
        if right == 0:
            return tsql_facts.Raise(8134)
        exact = left / right
        if family in ("int", "bigint"):
            exact = Fraction(math.trunc(exact))
        elif family == "decimal":
            step = Fraction(1, 10 ** (tsql_facts.target_parts(key)[2] or 0))
            exact = math.trunc(exact / step) * step
        elif family not in ("float", "real"):
            return None
    elif isinstance(node, exp.Mul):
        if family in ("money", "smallmoney"):
            return None
        exact = left * right
    else:
        exact = left + right if isinstance(node, exp.Add) else left - right
    out = tsql_facts.convert(key, family, exact)
    return out if isinstance(out, (Fraction, tsql_facts.Raise)) else None


def _percentile_source_columns(select, source, rc):
    """The columns of the source of a select that Q13 rewrites, as references of its derived table. The rename pass
    writes each one like its definition, and the outer references copy that spelling. None when they are unknown."""
    columns = _star_columns(exp.Star(), select, rc)
    if columns is None:
        return None
    return [_source_ref(name, dtype, source, rc) for _, name, dtype, _ in columns]


def _percentile_stars(select, rc):
    """Expand ``*`` and ``t.*`` of a select that Q13 rewrites into the columns of its source;
    a star whose columns the catalogue or the derived table does not give is refused. False when refused."""
    items = []
    for item in select.expressions:
        if not is_star(item):
            items.append(item)
            continue
        columns = _star_columns(item, select, rc)
        if columns is None:
            rc.refuse("R25", node=select, detail="* next to PERCENTILE_CONT/PERCENTILE_DISC .. OVER over a source "
                                                 "whose columns are unknown: name the columns")
            return False
        source = select.args["from_"].this
        for _, name, dtype, _ in columns:
            items.append(_source_ref(name, dtype, source, rc))
    select.set("expressions", items)
    return True


def _source_ref(name, dtype, source, rc):
    """A reference of a column that ``*`` stands for (Q13), which the rename pass writes like the user's names: a node
    number of its own (as a node of the user's statement: the rename pass copies the spelling of the definition that it
    reads, a VALUES column list as written, a derived alias, the column of a catalogue table) and the T-SQL type of the
    column. The derived table of Q13 has the name of its source, so on PostgreSQL, which keeps a VALUES column list as
    written, the reference has the quotes of that list from the start."""
    ident = exp.to_identifier(name)
    if rc.postgres and isinstance(source, exp.Values):
        ident = next((exp.Identifier(this=listed.name, quoted=listed.args.get("quoted"))
                      for listed in source.args["alias"].columns if listed.name.lower() == name.lower()), ident)
    column = exp.Column(this=ident, table=_source_ident(source, rc))
    number = rc.data.get("nid", 1)
    for node in column.walk():
        node.meta["nid"] = number
        number += 1
    rc.data["nid"] = number
    if dtype is not None:
        set_type(column, dtype.copy())
    return column


def _bind_order_names(select, source, rc):
    """The catalogue key of each bare ORDER BY name of ``select`` that is a column of the catalogue table ``source`` and
    no select-list alias: after Q13 the select reads a derived table, and its ``*`` does not show the names."""
    info, order = rc.table(source), select.args.get("order")
    if info is None or order is None:
        return
    aliases = {item.alias.lower() for item in select.expressions if isinstance(item, exp.Alias)}
    for column in order.find_all(exp.Column):
        name = column.name.lower()
        if not column.table and name in info.columns and column.find_ancestor(exp.Select) is select \
                and not (isinstance(column.parent, exp.Ordered) and name in aliases):
            column.meta.setdefault("tsql_col", info.key + (name,))


def _aggregates_rows(select):
    """True when the select list or the ORDER BY of ``select`` holds an aggregate over its rows."""
    order = select.args.get("order")
    return any(map(own_aggregates, select.expressions + ([order] if order is not None else [])))


PERCENTILE_DISC_DETAIL = ("PERCENTILE_DISC over a %s value: SQL Server returns the value itself and sorts it by its "
                          "own rules, and PERCENTILE_DISC of the target returns or sorts another value")


def _percentile_disc_text(window, rc):
    """True for a PERCENTILE_DISC of a text that the text rules sort: Q13 takes the text at its position, because the
    function of the target returns the sort key (Oracle) or sorts in its own order. R25: a text of another collation
    than the general case-insensitive one, and a uniqueidentifier, which neither target sorts as SQL Server does."""
    value = window.this.expression.expressions[0].this
    dtype = _type_copy(value)
    if dtype is not None and dtype.this == T.UUID:
        rc.refuse("R25", node=window, detail=PERCENTILE_DISC_DETAIL % "uniqueidentifier")
    elif _kind(value) == "text":
        early_collation([value], rc)
        if _mode([value], rc) is None:
            _note_off(rc, "T03")
        elif _resolved_collation([value], rc) in ("cs", "bin", "ci_language"):
            rc.refuse("R25", node=window, detail=PERCENTILE_DISC_DETAIL % "text (with this collation)")
        else:
            return True
    return False


BINARY_FRACTIONS = frozenset(2 ** power for power in range(11))


def _rounded_position(window):
    value = window.this.this.meta_get(FRACTION_KEY)
    return isinstance(value, Fraction) and value.denominator not in BINARY_FRACTIONS


def _binary_fraction(window):
    return repr(float(window.this.this.meta_get(FRACTION_KEY)))


def _one_source(select):
    return select.args.get("from_") is not None and not any(
        select.args.get(key) for key in ("joins", "group", "having")) and not _aggregates_rows(select)


def q13_percentile_over(root, rc):
    """Q13: PERCENTILE_CONT / PERCENTILE_DISC .. WITHIN GROUP .. OVER (PARTITION BY ..). PostgreSQL has no OVER for
    ordered-set aggregates: the FROM / WHERE become a derived table that adds ``array_agg(x) OVER (PARTITION BY ..)
    AS arr__``, and the item reads that array. PERCENTILE_CONT computes the SQL Server formula in binary64 on both
    targets: RN = 1 + P * (N - 1), FRN = FLOOR(RN), CRN =
    CEILING(RN), the value at FRN when FRN = CRN, else (CRN - RN) * a + (RN - FRN) * b of the values a at FRN and b
    at CRN of the sorted values that are not NULL (PostgreSQL percentile_cont interpolates a + f * (b - a): 34 of
    the 72 cells differed in the last bits, and (-1.7E308, 1.7E308) gave Infinity; Oracle 11). PostgreSQL: a subquery
    over the array; Oracle: the derived table adds ``COUNT(x) OVER (PARTITION BY ..) AS n__`` and the item takes a
    and b with NTH_VALUE (``_oracle_nth``). PERCENTILE_DISC stays PostgreSQL percentile_disc and the Oracle function;
    a text (``_percentile_disc_text``) is the value at the position CEILING(P * N), at least 1, of the values in the
    T03 order. SQL Server computes P * N in binary64 (0.55 of 100 rows is the position 56), and Oracle's function in
    NUMBER, so a P that is no short binary fraction takes the value at that position on Oracle too, where the select
    has one source (``_rounded_position``). The derived table has the name of the source, so
    each reference of the user, also in a correlated subquery, reads it. The deepest select goes first: the derived
    table holds a copy of the source."""
    for select in reversed(list(root.find_all(exp.Select))):
        windows = [w for w in select.find_all(exp.Window) if _percentile_window(w)
                   and w.find_ancestor(exp.Select) is select]
        texts = {id(w) for w in windows if isinstance(w.this.this, exp.PercentileDisc) and _percentile_disc_text(w, rc)}
        if rc.oracle:
            moves = _one_source(select) and not any(is_star(item) for item in select.expressions)
            windows = [w for w in windows if isinstance(w.this.this, exp.PercentileCont) or id(w) in texts
                       or moves and _rounded_position(w)]
        if not windows:
            continue
        from_ = select.args.get("from_")
        if not _one_source(select):
            rc.refuse("R25", node=select, detail="PERCENTILE_CONT/PERCENTILE_DISC .. OVER with a join, GROUP BY or "
                                                 "an aggregate")
            return None
        source = from_.this
        if not isinstance(source, (exp.Table, exp.Subquery, exp.Values)) or not source.alias_or_name:
            rc.refuse("R25", node=select, detail="PERCENTILE_CONT/PERCENTILE_DISC .. OVER over a source without a name")
            return None
        for window in windows:
            _percentile_fraction(window, select, rc)
        named = rc.postgres and isinstance(source, exp.Values) or any(is_star(item) for item in select.expressions)
        if not _percentile_stars(select, rc):
            return None
        star = exp.Star() if rc.postgres else exp.Column(this=exp.Star(), table=_source_ident(source, rc))
        inner = exp.Select(expressions=(_percentile_source_columns(select, source, rc) if named else None) or [star])
        inner.set("from_", from_.copy())
        if select.args.get("where") is not None:
            inner.set("where", select.args["where"].copy())
        shown = {column[1].lower() for column in _star_columns(exp.Star(), select, rc) or ()}
        for index, window in enumerate(windows):
            ordered = window.this.expression.expressions[0]
            fraction = window.this.this.this
            partition = [p.copy() for p in window.args.get("partition_by") or ()]
            name = ("arr__" if rc.postgres else "n__") + ("%d" % (index + 1) if index else "")
            while name in shown:
                name += "_"
            made = _source_ref(name, None, source, rc)
            collected = (exp.ArrayAgg if rc.postgres else exp.Count)(this=ordered.this.copy())
            inner.append("expressions", exp.Alias(this=exp.Window(this=collected, partition_by=partition),
                                                  alias=_ident(name)))
            descending = " DESC" if ordered.args.get("desc") else ""
            if id(window) in texts and rc.postgres:
                key = _sort_key(_ref("v", "u", _type_copy(ordered.this)), "ci", rc)
                pick = exp.Bracket(this=_template(PG_SORTED_TEXTS % descending, rc, p__key=key), offset=1, expressions=[
                    _template(PG_TEXT_POSITION, rc, p__frac=exp.Literal.number(_binary_fraction(window)))])
                new = _template(PG_PERCENTILE_TEXT, rc, p__pick=pick, p__arr=made)
                rc.applied("T03")
                rc.warn("W03", rule="T03")
            elif rc.oracle and isinstance(window.this.this, exp.PercentileDisc):
                fraction = exp.Var(this=_binary_fraction(window) + "D")
                position = _func("CEIL", exp.Mul(this=fraction, expression=made.copy()))
                new = _oracle_nth(window, ordered, position, own_value=True, text=id(window) in texts)
            elif rc.postgres:
                sql = PG_PERCENTILE_CONT if isinstance(window.this.this, exp.PercentileCont) else PG_PERCENTILE_DISC
                new = _template(sql % descending, rc, p__frac=fraction, p__arr=made)
            else:
                with tsql_owner.owner_scope("q13_percentile_over"):
                    rn = _template("(p__frac * (p__n - 1) + 1)", rc, p__n=made,
                                   p__frac=tsql_owner.mark(_func("TO_BINARY_DOUBLE", fraction.copy())))
                    new = _template(ORACLE_PERCENTILE_CONT, rc, r__rn=rn,
                                    w__a=_oracle_nth(window, ordered, _func("FLOOR", rn.copy())),
                                    w__b=_oracle_nth(window, ordered, _func("CEIL", rn.copy())))
            set_type(new, "float" if isinstance(window.this.this, exp.PercentileCont)
                     else _type_copy(ordered.this, "float"))
            window.replace(new)
        _bind_order_names(select, source, rc)
        select.set("from_", exp.From(this=exp.Subquery(this=inner, alias=exp.TableAlias(
            this=_source_ident(source, rc)))))
        select.set("where", None)
        rc.applied("Q13")
    return None


def _mirror_bound(value, side):
    if value == "CURRENT ROW":
        return value, None
    return value, {"PRECEDING": "FOLLOWING", "FOLLOWING": "PRECEDING"}.get(side, side)


def _reverse_window(window):
    """The window with its ORDER BY reversed and its frame mirrored."""
    new = window.copy()
    order = new.args.get("order")
    if order is not None:
        for ordered in order.expressions:
            ordered.set("desc", not ordered.args.get("desc"))
            if ordered.args.get("nulls_first") is not None:
                ordered.set("nulls_first", not ordered.args.get("nulls_first"))
    spec = new.args.get("spec")
    if spec is not None:
        start, start_side = spec.args.get("start"), spec.args.get("start_side")
        end, end_side = spec.args.get("end"), spec.args.get("end_side")
        if end is None:  # ROWS UNBOUNDED PRECEDING = ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
            end, end_side = "CURRENT ROW", None
        new_start, new_start_side = _mirror_bound(end, end_side)
        new_end, new_end_side = _mirror_bound(start, start_side)
        spec.set("start", new_start)
        spec.set("start_side", new_start_side)
        spec.set("end", new_end)
        spec.set("end_side", new_end_side)
    elif order is not None:
        new.set("spec", exp.WindowSpec(kind="RANGE", start="CURRENT ROW", end="UNBOUNDED", end_side="FOLLOWING"))
    return new


def _array_pick(window, value, index):
    """``(array_remove(array_agg(value) OVER (window), NULL))[index]``."""
    agg = window.copy()
    agg.set("this", exp.ArrayAgg(this=value.copy()))
    remove = _func("array_remove", agg, exp.Null())
    return exp.Bracket(this=exp.Paren(this=remove), expressions=[index.copy()], offset=1)


IGNORE_NULLS_OFFSET_DETAIL = ("%s .. IGNORE NULLS with %s: SQL Server does not return the value that many values that "
                              "are not NULL away, and its rule is not known here (the offset 1, and the offset 0 "
                              "without a default, are translated)")


def q14_ignore_nulls_offset(root, rc):
    """Q14 (both targets): LAG(x, 0) IGNORE NULLS is the last value up to the current row that is not NULL, LEAD(x, 0)
    IGNORE NULLS the first one from it: LAST_VALUE and FIRST_VALUE .. IGNORE NULLS with that frame."""
    for window in list(root.find_all(exp.Window)):
        func = window.this.this if isinstance(window.this, exp.IgnoreNulls) else None
        if not isinstance(func, (exp.Lag, exp.Lead)):
            continue
        offset, default = func.args.get("offset"), func.args.get("default")
        steps = 1 if offset is None else int_value(offset)
        if steps == 1:
            continue
        if steps != 0 or default is not None:
            what = "an offset that is no constant" if steps is None else "the offset %d%s" % (
                steps, " and a default" if steps == 0 else "")
            rc.refuse("R25", node=window, detail=IGNORE_NULLS_OFFSET_DETAIL % (func.key.upper(), what))
            continue
        if window.args.get("order") is None:
            continue
        back = isinstance(func, exp.Lag)
        window.this.set("this", set_type((exp.LastValue if back else exp.FirstValue)(this=func.this),
                                         _type_copy(func.this, "float")))
        window.set("spec", exp.WindowSpec(kind="ROWS", start="UNBOUNDED", start_side="PRECEDING", end="CURRENT ROW")
                   if back else exp.WindowSpec(kind="ROWS", start="CURRENT ROW", end="UNBOUNDED",
                                               end_side="FOLLOWING"))
        rc.applied("Q14")
    return None


def q14_ignore_nulls(root, rc):
    """Q14: FIRST_VALUE / LAST_VALUE / LAG / LEAD .. IGNORE NULLS on PostgreSQL (SQLGlot drops IGNORE NULLS):
    ``(array_remove(array_agg(x) OVER (w), NULL))[1]``; LAST_VALUE and LAG reverse the window (ORDER BY reversed,
    frame mirrored); LAG / LEAD take the frame 1 FOLLOWING .. UNBOUNDED FOLLOWING (``q14_ignore_nulls_offset`` leaves
    the offset 1 only); a default becomes ``COALESCE(.., default)``. RESPECT NULLS (the default) is dropped."""
    for node in list(root.find_all(exp.RespectNulls)):
        node.replace(node.this.copy())
        rc.applied("Q14")
    for window in list(root.find_all(exp.Window)):
        ignore = window.this
        if not isinstance(ignore, exp.IgnoreNulls):
            continue
        func = ignore.this
        base = window.copy()
        base.set("this", None)
        one = exp.Literal.number(1)
        default = None
        if isinstance(func, exp.FirstValue):
            new = _array_pick(base, func.this, one)
        elif isinstance(func, exp.LastValue):
            new = _array_pick(_reverse_window(base), func.this, one)
        elif isinstance(func, (exp.Lag, exp.Lead)):
            default = func.args.get("default")
            frame = base.copy() if isinstance(func, exp.Lead) else _reverse_window(base)
            if frame.args.get("order") is None:
                rc.refuse("R25", node=window, detail="LAG/LEAD .. IGNORE NULLS without ORDER BY")
                return None
            frame.set("spec", exp.WindowSpec(kind="ROWS", start=exp.Literal.number(1), start_side="FOLLOWING",
                                             end="UNBOUNDED", end_side="FOLLOWING"))
            new = _array_pick(frame, func.this, one)
        else:
            rc.refuse("R25", node=window, detail="%s .. IGNORE NULLS on PostgreSQL" % func.key.upper())
            return None
        if default is not None:
            new = exp.Coalesce(this=new, expressions=[default.copy()])
        set_type(new, _type_copy(func.this, "float"))
        window.replace(new)
        rc.applied("Q14")
    return None
