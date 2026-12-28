import operator
import re
from dataclasses import dataclass
from fractions import Fraction

from sqlglot import exp

from .tsql_base import (INT_RANGES, NULL_COLUMN, REFUSAL_VARIANTS, T, WARNING_VARIANTS, int_literal, is_star,
                        is_untyped_null, node_depth, precision_scale, refuse_long, set_type, text_length, written_size)
from .tsql_base import owner_type as tsql_type
from .tsql_binding import Binding, cte_of, item_at, order_alias, output, output_names, resolve, set_leaves
from .tsql_collation import (MADE_MARKS, ORDER_SOURCE_DETAIL, SOURCE, _in_tree, _named, bound_item, private_name,
                             used_names)
from .tsql_date_values import ora_storage
from .tsql_dialects import WINDOW_WRAPPERS
from .tsql_names import USER_REF, catalogue_ident, free_ident, header_select, is_plain
from .tsql_nodes import (PLACE_ARGS, WRITTEN_AGGREGATES, _dual, _has_modifiers, _ident, _ref, _shim, _swap, int_value,
                         is_null, keep_place, number_value, own_aggregates, own_parts, paren, target_type,
                         window_function)
from .tsql_outputs import (_leftmost_select, _output_name, _select_sources, _source_name, _source_output,
                           _star_columns)
from .tsql_types import kind
from .tsql_volatile import volatile_counts
from .tsql_windows import _aggregates_rows, _source_ident


def user_ref(name, rc, table=None, dtype=None, key=None):
    """A ``_ref`` to a name of the user in a P10 rule. The name and its qualifier are quoted when they are not plain
    names (``key``: the catalogue key of the column, whose catalogue spelling it takes), so the text of a name is never
    SQL of its own. The mark ``USER_REF`` makes the rename pass write them with the spelling of the definition that
    they read."""
    column = _ref(name, table, dtype)
    info = rc.schema.side.get(key) if key and rc.schema is not None else None
    if info is not None:
        column.set("this", catalogue_ident(info.name, rc.target, "column"))
        column.meta["tsql_col"] = tuple(key)
    else:
        column.set("this", free_ident(name, rc.target, "column"))
    if table:
        column.set("table", free_ident(table, rc.target, "table_alias"))
    for node in column.walk():
        node.meta[USER_REF] = True
    return column


def _expand_stars(select, rc):
    """Write out each ``*`` of ``select`` with the columns of its sources; False when the columns of a source are
    unknown (the select stays as it is)."""
    if not any(is_star(item) for item in select.expressions):
        return True
    qualify, items = len(_select_sources(select)) > 1, []
    for item in select.expressions:
        if not is_star(item):
            items.append(item)
            continue
        columns = _star_columns(item, select, rc)
        if columns is None:
            return False
        items += [user_ref(name, rc, source if qualify or isinstance(item, exp.Column) else None, dtype, key)
                  for source, name, dtype, key in columns]
    select.set("expressions", items)
    return True


def _column_key(item):
    """The catalogue key of a select item that is a column of a catalogue table, else None."""
    return item.meta.get("tsql_col") if isinstance(item, exp.Column) else None


def _private_names(select, rc):
    """For each item of ``select`` the private name ``c<n>_`` (``private_name``) when the item has no output name, its
    name repeats, or the name needs quotes and no catalogue column gives its spelling; else None."""
    names, used = [(_output_name(item) or "").lower() for item in select.expressions], used_names(select)
    return [_ident(private_name("c", index, used)) if names.count(name) > 1 or not is_plain(
        name, rc.target, "column") and _column_key(item) is None else None
            for index, (name, item) in enumerate(zip(names, select.expressions))]


def _wrap_named(query, rc, header=False):
    """``SELECT <names> FROM (<query>)`` with the output names of ``query``. An item can have a private name inside
    (``_private_names``: Oracle raises ORA-00918 for a repeated name) and shows its own name outside. A ``*`` whose
    columns are unknown stays a ``*`` in both. ``header``: the names are those of the result of the statement, so the
    outer select keeps each alias of the T-SQL text."""
    select = _leftmost_select(query)
    if not _expand_stars(select, rc):
        wrapper = exp.Select(expressions=[exp.Star()])
        return wrapper.from_(exp.Subquery(this=query.copy()), copy=False)
    items = [item.copy() for item in select.expressions]
    private = _private_names(select, rc)
    body = query.copy()
    _push_names(body, private, rc)
    shown = []
    for made, item in zip(private, items):
        value = user_ref(_output_name(item), rc, key=_column_key(item)) if made is None \
            else _ref(made.name, None, tsql_type(item.unalias()))
        shown.append(value if made is None and not (header and isinstance(item, exp.Alias))
                     else _named(value, item, rc))
    return exp.Select(expressions=shown).from_(exp.Subquery(this=body), copy=False)


# -- Q10 recursive CTE ---------------------------------------------------------------------------------------------

def _union_all_branches(query):
    if isinstance(query, exp.Union) and query.args.get("distinct") is False and not _has_modifiers(query):
        return _union_all_branches(query.this) + _union_all_branches(query.expression)
    return [query]


def _references(query, name):
    return any(t.name.lower() == name and not t.args.get("db") and not t.args.get("catalog")
               for t in query.find_all(exp.Table))


def _name_ident(item):
    if isinstance(item, exp.Alias):
        return item.args["alias"].copy()
    if isinstance(item, exp.Column) and not is_star(item):
        return item.this.copy()
    return None


MEMBER_FORM_DETAIL = "%s in the recursive member of the CTE %s (SQL Server raises Msg %s)"
MEMBER_WINDOW_DETAIL = ("a window function in the recursive member of the CTE %s: SQL Server gives it one row of the "
                        "level before at a time, the target the whole level")
MEMBER_PLACE_DETAIL = ("the recursive reference of the CTE %s in a derived table or an APPLY of the recursive member: "
                       "Oracle takes it only as a FROM or JOIN source of the member (ORA-32042)")


def _member_forms(select):
    """[(construct, SQL Server message)] of the clauses of ``select`` that a recursive member must not have."""
    joins = [join for join in select.find_all(exp.Join) if join.find_ancestor(exp.Select) is select]
    return [(text, message) for found, text, message in (
        (select.args.get("distinct"), "DISTINCT", 460),
        (select.args.get("limit") or select.args.get("offset"), "TOP or OFFSET", 461),
        (any(join.side in ("LEFT", "RIGHT", "FULL") for join in joins), "an outer join", 462),
        (select.args.get("group") or select.args.get("having") or _aggregate_calls(select),
         "GROUP BY, HAVING or an aggregate", 467)) if found]


def one_row(select):
    """True when ``select`` gives one row at most: no FROM, a TOP or FETCH of one row without PERCENT and WITH TIES, or
    an aggregate or a HAVING without GROUP BY."""
    limit = select.args.get("limit")
    if limit is not None:
        options = limit.args.get("limit_options")
        several = options is not None and (options.args.get("percent") or options.args.get("with_ties"))
        if not several and int_value(limit.args.get("expression") or limit.args.get("count")) in (0, 1):
            return True
    return select.args.get("from_") is None or select.args.get("group") is None and (
        select.args.get("having") is not None or _aggregates_rows(select))


def _first_row_only(select):
    """True when ``select`` reads one derived table and keeps its row with ROW_NUMBER() OVER (ORDER BY ..) = 1."""
    (source,), where = _select_sources(select), select.args.get("where")
    if not isinstance(source, exp.Subquery) or not isinstance(source.this, exp.Select) or where is None:
        return False
    windows = {(_output_name(item) or "").lower(): item.unalias() for item in source.this.expressions
               if isinstance(item.unalias(), exp.Window)}
    numbers = {name for name, window in windows.items() if isinstance(window.this, exp.RowNumber)
               and not window.args.get("partition_by")}
    tests = where.this.flatten() if isinstance(where.this, exp.And) else [where.this]
    return any(isinstance(test, exp.EQ) and isinstance(test.this, exp.Column) and test.this.name.lower() in numbers
               and int_value(test.expression) == 1 for test in tests)


def _derived_selects(select):
    found = []
    for source in _select_sources(select):
        for leaf in set_leaves(source.this if isinstance(source, exp.Lateral) else source, aliased=True):
            if isinstance(leaf, exp.Select):
                found += [leaf] + _derived_selects(leaf)
    return found


def _check_member(cte, anchors, member, rc):
    """Refuse (R25) the forms of the recursive ``member`` that SQL Server rejects, a window function, which SQL Server
    computes for each row of the level before (a level that is surely one row gives the same), and on Oracle a recursive
    reference that is no direct source. Read are the selects from the recursive reference up to the member. A derived
    table that does not read the CTE cannot group or aggregate either (Msg 467, measured); its other clauses stay."""
    name = cte.alias_or_name
    for table in [t for t in member.find_all(exp.Table) if t.name.lower() == name.lower() and not t.args.get("db")]:
        path, select, subquery = [], table.find_ancestor(exp.Select), False
        while select is not None:
            path.append(select)
            holder = select.parent
            while isinstance(holder, (exp.Subquery, exp.Paren, exp.SetOperation)):
                holder = holder.parent
            if holder is cte:
                break
            subquery = subquery or not isinstance(holder, (exp.From, exp.Join, exp.Lateral))
            select = select.find_ancestor(exp.Select)
        forms = [("the recursive reference in a subquery", 465)] if subquery else []
        for text, message in forms + [form for select in path for form in _member_forms(select)]:
            rc.refuse("R25", node=path[-1], detail=MEMBER_FORM_DETAIL % (text, name, message))
        outer = path[-1]
        alone = len(_select_sources(outer)) == 1 and not outer.args.get("laterals")
        single = len(anchors) == 1 and isinstance(anchors[0], exp.Select) and one_row(anchors[0]) and alone and (
            len(path) == 1 or _first_row_only(outer))
        window = next((w for select in path for w in select.find_all(exp.Window)
                       if w.find_ancestor(exp.Select) is select), None)
        if window is not None and not single:
            rc.refuse("R25", node=window, detail=MEMBER_WINDOW_DETAIL % name)
        if rc.oracle and len(path) > 1:
            rc.refuse("R25", node=table, detail=MEMBER_PLACE_DETAIL % name)
    for select in _derived_selects(member) if isinstance(member, exp.Select) else ():
        for text, message in _member_forms(select):
            if message == 467:
                rc.refuse("R25", node=select, detail=MEMBER_FORM_DETAIL % (text, name, message))


def _qualify_items(items, lateral, select, rc):
    sources = _select_sources(select)
    before = sources[:next(index for index, source in enumerate(sources) if source is lateral)]
    for column in [column for item in items for column in item.find_all(exp.Column) if not column.table]:
        holders = [source for source in before if isinstance(output(source, column.name.lower(), rc), Binding)]
        if len(holders) == 1:
            column.set("table", _source_ident(holders[0], rc))
            column.args["table"].meta[USER_REF] = True


def _inline_applies(select, rc):
    """Oracle: ``r CROSS APPLY (SELECT r.n + 1 AS n) AS x`` in a recursive member raises ORA-32044 (a cycle). An APPLY
    of a select without FROM and WHERE gives one row, so each ``x.n`` is the expression itself. An APPLY that a subquery
    reads stays: the names of the expression can mean other columns there. A bare name of the expression is a column of
    a source before the APPLY, and it gets the name of that source (``_qualify_items``)."""
    if any(is_star(item) for item in select.expressions):
        return
    for join in reversed(list(select.args.get("joins") or ())):
        lateral = join.this
        applied = isinstance(lateral, exp.Lateral) and lateral.args.get("cross_apply") is not None
        body = lateral.this.this if applied and isinstance(lateral.this, exp.Subquery) else None
        if not _has_only(body):
            continue
        items = [item.unalias() for item in body.expressions]
        if any(is_star(item) or item.find(exp.Query, exp.Window) or own_aggregates(item)
               or any(volatile_counts(item, rc)) for item in items):
            continue
        names, inside = output_names(lateral, rc), {id(node) for node in join.walk()}
        read = [(column, resolve(column, rc, keys=False)) for column in select.find_all(exp.Column)
                if id(column) not in inside]
        if any(column.name.lower() in names if binding is None
               else binding.kind == "outer" and binding.origin.scope is lateral for column, binding in read):
            continue
        _qualify_items(items, lateral, select, rc)
        sizes = [written_size(item) for item in items]
        refuse_long(sum(sizes[binding.index] for _, binding in read
                        if binding is not None and binding.scope is lateral))
        for column, binding in read:
            if binding is not None and binding.scope is lateral:
                value = items[binding.index].copy()
                column.replace(value if isinstance(column.parent, (exp.Select, exp.Alias)) else paren(value))
        join.pop()
        rc.applied("Q10")


def _comma_joins(select, name, rc):
    """Oracle: a recursive member raises ORA-32044 (a cycle) when the join that joins the CTE ``name`` to another source
    is a CROSS JOIN or has an ON that reads no column of the CTE; ``r, t`` reads the same rows. A comma hides its
    sources from a later ON, so the ON conditions of the member go into its WHERE."""
    joins = select.args.get("joins") or []
    sources = [select.args["from_"].this] + [join.this for join in joins]
    at = next((index for index, source in enumerate(sources)
               if isinstance(source, exp.Table) and not source.db and source.name.lower() == name), None)
    if not joins or at is None or any(join.side or join.kind not in ("CROSS", "INNER", "")
                                      or isinstance(join.this, exp.Lateral) for join in joins):
        return
    condition = joins[max(at, 1) - 1].args.get("on")
    read = [resolve(column, rc, keys=False) for column in condition.find_all(exp.Column)] if condition else []
    if any(binding is not None and binding.recursive for binding in read):
        return
    where = select.args.get("where")
    conditions = [join.args["on"] for join in joins if join.args.get("on")] + ([where.this] if where else [])
    for join in joins:
        join.set("on", None)
        join.set("kind", None)
    if conditions:
        select.set("where", exp.Where(this=exp.and_(*conditions, copy=False)))
    rc.applied("Q10")


NO_COLUMN_NAME = "column %d of the recursive CTE %s has no name (SQL Server raises Msg 8155)"
UNKNOWN_STAR_NAMES = ("the * in the anchor of the recursive CTE %s: Oracle needs the names of its columns in the WITH "
                      "clause, and they are not known here (list the columns, or load the catalogue)")


def _oracle_column_list(cte, anchor, rc):
    """The column list of a recursive CTE from the names of its anchor (Oracle: ORA-32039 without one)."""
    alias = cte.args.get("alias")
    if alias is None or alias.columns:
        return
    if any(is_star(item) for item in anchor.expressions):
        rc.refuse("R25", node=cte, detail=UNKNOWN_STAR_NAMES % cte.alias_or_name)
    idents = [_name_ident(item) for item in anchor.expressions]
    if None in idents:
        rc.refuse("R25", node=cte, detail=NO_COLUMN_NAME % (idents.index(None) + 1, cte.alias_or_name))
        return
    alias.set("columns", idents)


def q10_recursive_cte(root, rc):
    """Q10: a CTE that references its own name (a table of that name has its owner: ``tsql_names``). PostgreSQL: WITH
    RECURSIVE. Oracle: the column list from the anchor projections (``_oracle_column_list``); two or more anchor members
    are wrapped (``SELECT cols FROM (a1 UNION ALL a2) UNION ALL recursive``, ORA-32041, ``_wrap_named``). Both: an
    untyped NULL column is an int (``null_columns``); the recursive member is checked (``_check_member``) and keeps the
    anchor types (``_recursive_types``). More than one recursive member is refused (R26). W04: the target has no limit of
    100 levels (the note of a removed hint stays)."""
    for with_ in list(root.find_all(exp.With)):
        recursive = False
        for cte in with_.expressions:
            name = cte.alias_or_name.lower()
            if not _references(cte.this, name):
                continue
            recursive = True
            branches = _union_all_branches(cte.this)
            anchors = [b for b in branches if not _references(b, name)]
            members = [b for b in branches if _references(b, name)]
            if len(members) > 1 or not anchors:
                rc.refuse("R26", node=cte)
                return None
            _check_member(cte, anchors, members[0], rc)
            anchor = _leftmost_select(anchors[0])
            for select in [_leftmost_select(branch) for branch in branches] if rc.oracle else ():
                if select is not None:
                    _expand_stars(select, rc)
            if rc.oracle and isinstance(members[0], exp.Select):
                _inline_applies(members[0], rc)
                _comma_joins(members[0], name, rc)
            if anchor is not None:
                _recursive_types(cte, anchor, members[0], rc)
            if rc.oracle and anchor is not None:
                _oracle_column_list(cte, anchor, rc)
                if len(anchors) > 1:
                    inner = anchors[0].copy()
                    for other in anchors[1:]:
                        inner = exp.Union(this=inner, expression=other.copy(), distinct=False)
                    cte.set("this", exp.Union(this=_wrap_named(inner, rc), expression=members[0].copy(),
                                              distinct=False))
        if recursive:
            rc.warn("W04", rule="Q10", text=WARNING_VARIANTS[
                "W04_recursion_postgres" if rc.postgres else "W04_recursion"])
            if rc.postgres:
                with_.set("recursive", True)
            rc.applied("Q10")
    return None


def _reads_null_item(value, rc):
    while isinstance(value, exp.Paren):
        value = value.this
    binding = resolve(value, rc) if isinstance(value, exp.Column) else None
    origin = binding.origin if binding is not None else None
    if origin is None or origin.kind != "derived" or origin.index is None \
            or not isinstance(origin.source, exp.Select) \
            or any(origin.source.args.get(key) for key in ("distinct", "limit", "offset", "group", "having")):
        return False
    items = origin.source.expressions
    item = item_at(items, origin.index, origin.columns or items)
    return item is not None and is_untyped_null(item.unalias())


def null_columns(root, rc):
    """Before the types: an untyped NULL output column of a CTE or a derived table is an int column on SQL Server,
    ``CAST(NULL AS int)`` in the anchor of a recursive CTE and in a body of one SELECT. PostgreSQL reads it as text, so
    the recursive member or an arithmetic use of the column fails; Oracle reads it as VARCHAR2. In another set
    operation the other branches give the type. ISNULL of such a column has the type and the value of its second
    argument, as ISNULL(NULL, x) has."""
    for call in list(root.find_all(exp.Coalesce)):
        if call.args.get("is_null") and len(call.expressions) == 1 and not (
                int_literal(call.expressions[0]) and int(call.expressions[0].name) <= INT_HIGH) \
                and _reads_null_item(call.this, rc):
            call.replace(exp.Case(ifs=[exp.If(this=is_null(call.this), true=call.expressions[0])]))
    for holder in list(root.find_all(exp.CTE, exp.Subquery)):
        if isinstance(holder, exp.Subquery) and not isinstance(holder.parent,
                                                               (exp.From, exp.Join, exp.Lateral, exp.Merge)):
            continue
        first = _union_all_branches(holder.this)[0]
        if not isinstance(first, exp.Select) or first is not holder.this and not (
                isinstance(holder, exp.CTE) and _references(holder.this, holder.alias_or_name.lower())):
            continue
        for item in first.expressions:
            value = item.unalias()
            if isinstance(value, exp.Null):
                typed = exp.Cast(this=exp.Null(), to=exp.DataType.build("int", dialect="tsql"))
                if first is holder.this:
                    typed.meta[NULL_COLUMN] = True
                value.replace(typed)


RECURSION_LIMIT = 100
COUNTED_LEVELS = 1000
RECURSION_LIMIT_DETAIL = ("the recursive CTE %s, which needs more than %d levels: SQL Server raises Msg 530 (the "
                          "maximum recursion %d is exhausted). OPTION (MAXRECURSION n) sets the limit, and 0 is no "
                          "limit")
INT_LOW, INT_HIGH = INT_RANGES[T.INT]
COUNT_TESTS = {exp.LT: operator.lt, exp.LTE: operator.le, exp.GT: operator.gt, exp.GTE: operator.ge,
               exp.EQ: operator.eq, exp.NEQ: operator.ne}


def _counted_value(node, row):
    if isinstance(node, exp.Column):
        return row.get(node.name.lower())
    if isinstance(node, exp.Paren) or type(node) is exp.Cast and node.args["to"].this == T.INT:
        return _counted_value(node.this, row)
    value = None
    if int_literal(node):
        value = int(node.name)
    elif isinstance(node, exp.Neg):
        inner = _counted_value(node.this, row)
        value = -inner if inner is not None else None
    elif type(node) in COUNT_ARITHMETIC:
        sides = [_counted_value(side, row) for side in (node.this, node.expression)]
        value = COUNT_ARITHMETIC[type(node)](*sides) if None not in sides else None
    return value if value is not None and INT_LOW <= value <= INT_HIGH else None


def _counted_test(node, row):
    if isinstance(node, exp.Paren):
        return _counted_test(node.this, row)
    if isinstance(node, exp.Connector):
        sides, settled = [_counted_test(side, row) for side in (node.this, node.expression)], isinstance(node, exp.Or)
        return settled if settled in sides else None if None in sides else not settled
    if type(node) not in COUNT_TESTS:
        return None
    sides = [_counted_value(side, row) for side in (node.this, node.expression)]
    return None if None in sides else COUNT_TESTS[type(node)](*sides)


def _has_only(select, *keys):
    return isinstance(select, exp.Select) and not any(
        value for key, value in select.args.items() if key not in ("expressions",) + keys)


def _reads_some_rows(select):
    limit = select.args.get("limit")
    if limit is None and select.args.get("offset") is None:
        return False
    rows = int_value(limit.args.get("expression") or limit.args.get("count")) if limit is not None else 1
    return not rows or select.args.get("group") is not None or not _aggregates_rows(select)


def recursion_limit(root, rc):
    """Before the types: a statement that reads all rows of a recursive CTE, whose anchor is one row of constants and
    whose member reads the CTE only, has a number of levels that its text gives. More levels than the limit (100, or the
    MAXRECURSION hint) raise Msg 530 on SQL Server, and the targets have no limit: R25."""
    limit = rc.data.get("max_recursion", RECURSION_LIMIT)
    select = root.expression if isinstance(root, exp.Insert) else root
    if not isinstance(select, exp.Select) or limit is None or not 0 < limit <= COUNTED_LEVELS \
            or _reads_some_rows(select):
        return
    sources, where = _select_sources(select), select.args.get("where")
    cte = cte_of(sources[0]) if len(sources) == 1 and isinstance(sources[0], exp.Table) else None
    if cte is None or where is not None and where.find(exp.Column) is None:
        return
    anchor, *members = _union_all_branches(cte.this)
    if len(members) != 1 or not _has_only(anchor) or not _has_only(members[0], "from_", "where"):
        return
    source = members[0].args.get("from_")
    if source is None or not isinstance(source.this, exp.Table) or cte_of(source.this) is not cte:
        return
    names = [column.name.lower() for column in cte.args["alias"].columns] \
        or [(_output_name(item) or "").lower() for item in anchor.expressions]
    where, row = members[0].args.get("where"), {}
    for branch in [anchor] + members * (limit + 1):
        if branch is not anchor and where is not None and not _counted_test(where.this, row):
            return
        row = dict(zip(names, [_counted_value(item.unalias(), row) for item in branch.expressions]))
    rc.refuse("R25", node=cte, detail=RECURSION_LIMIT_DETAIL % (cte.alias_or_name, limit, limit))


RECURSIVE_DATE_TYPES = frozenset({T.DATE, T.DATETIME, T.SMALLDATETIME, T.DATETIME2})


PG_DATE_CASTS = {T.DATETIME: "TIMESTAMP(3)", T.SMALLDATETIME: "TIMESTAMP(0)"}


def _anchor_target_type(a_type, anchor, member, rc):
    """(CAST type, True when the anchor takes the CAST too) that keeps a recursive date column in one target type. It is
    the T-SQL type of the anchor as the target generator writes it, except a datetime or smalldatetime: PostgreSQL also
    checks the precision of a recursive column, which is that of the values (3 digits, 0 digits); on Oracle the anchor
    can be a DATE or a TIMESTAMP, and the column is a DATE only when the values of both are (``ora_storage``)."""
    if a_type.this not in PG_DATE_CASTS:
        return a_type.copy(), False
    if rc.postgres:
        return exp.DataType.build(PG_DATE_CASTS[a_type.this], dialect="postgres"), False
    stored = ora_storage(anchor, rc)
    if a_type.this == T.SMALLDATETIME or stored == ora_storage(member, rc, only_known=True) == "DATE":
        return exp.DataType.build("DATE", dialect="oracle"), stored != "DATE"
    return exp.DataType.build("TIMESTAMP(3)", dialect="oracle"), True


def _anchor_columns(cte, anchor):
    """[(lower column name, T-SQL type or None)] of a recursive CTE, from its column list or the anchor projections."""
    alias = cte.args.get("alias")
    names = [c.name for c in alias.columns] if alias is not None and alias.columns else \
        [_output_name(item) for item in anchor.expressions]
    types = [tsql_type(item.unalias()) for item in anchor.expressions]
    return [((n or "").lower(), t) for n, t in zip(names, types)]


def _recursive_types(cte, anchor, member, rc):
    """Q10, "keep the anchor types": (1) the columns of the recursive member that read the CTE itself get the anchor
    types (annotate_types cannot type a self-reference), so that the T rules see a date or a number where the anchor
    has one and never fold it as text; (2) a member projection that is an expression of the anchor type is cast to the
    target type of the anchor: PostgreSQL date + interval is a timestamp, a text function gives text and a range guard
    loses the precision, Oracle TIMESTAMP + n is a DATE, and a recursive CTE needs the anchor type; (3) another type in
    the member is refused (``_other_type``: SQL Server raises Msg 240)."""
    name = cte.alias_or_name.lower()
    columns = _anchor_columns(cte, anchor)
    by_name = {n: t for n, t in columns if n and t is not None}
    member_select = _leftmost_select(member)
    if member_select is None:
        return
    sources = _select_sources(member_select)
    self_names = {(s.alias_or_name or "").lower() for s in sources
                  if isinstance(s, exp.Table) and s.name.lower() == name and not s.args.get("db")}
    only_self = len(sources) == 1 and bool(self_names)
    for column in member_select.find_all(exp.Column):
        if column.find_ancestor(exp.Select) is not member_select or tsql_type(column) is not None:
            continue
        qualifier = (column.table or "").lower()
        if (qualifier in self_names or (not qualifier and only_self)) and column.name.lower() in by_name:
            set_type(column, by_name[column.name.lower()].copy())
    for index, ((_, a_type), a_item, m_item) in enumerate(zip(columns, anchor.expressions, member_select.expressions)):
        expr, m_type = m_item.unalias(), tsql_type(m_item.unalias())
        if a_type is None or isinstance(expr, exp.Null):
            continue
        if m_type is not None and _other_type(a_type, m_type, expr):
            rc.refuse("R25", node=expr, detail=OTHER_TYPE_DETAIL % (
                index + 1, name, a_type.sql(dialect="tsql"), m_type.sql(dialect="tsql")))
        if isinstance(expr, (exp.Column, exp.Literal, exp.Cast)):
            continue
        if a_type.this in RECURSIVE_DATE_TYPES:
            target, both = _anchor_target_type(a_type, a_item.unalias(), expr, rc)
        elif rc.postgres and a_type.this in PG_RECURSIVE_CASTS and m_type is not None and _same_type(a_type, m_type):
            target, both = target_type(a_type, rc), False
        else:
            continue
        for item in (a_item, m_item) if both else (m_item,):
            value = item.unalias()
            cast = set_type(exp.Cast(this=value.copy(), to=target.copy()), a_type.copy())
            if isinstance(item, exp.Alias):
                item.set("this", cast)
            else:
                item.replace(cast if item is m_item or _output_name(item) is None else _named(cast, item, rc))


PG_RECURSIVE_CASTS = frozenset({T.VARCHAR, T.NVARCHAR, T.CHAR, T.NCHAR, T.MONEY, T.SMALLMONEY, T.DECIMAL, T.TINYINT,
                                T.UTINYINT, T.SMALLINT})
OTHER_TYPE_DETAIL = ("column %d of the recursive CTE %s is %s in the anchor and %s in the recursive member (SQL Server "
                     "raises Msg 240: cast both to one type)")


def _same_type(a_type, m_type):
    """True when the two T-SQL types are one type, also in their length, precision and scale. A concatenation at the
    limit of the type (nvarchar(4000) + N'x') keeps the limit, where the typing says max."""
    if a_type.this != m_type.this or precision_scale(a_type) != precision_scale(m_type):
        return False
    a_length, m_length = text_length(a_type), text_length(m_type)
    limit = 4000 if a_type.this in (T.NVARCHAR, T.NCHAR) else 8000
    return a_length == m_length or m_length == "max" and a_length == limit


def _other_type(a_type, m_type, expr):
    """True when the member value ``expr`` surely has another type than the anchor: another kind (an int against a
    decimal, a text or a date), or a concatenation that is longer than the text column of the anchor."""
    if kind(a_type) != kind(m_type):
        return kind(a_type) is not None and kind(m_type) is not None
    a_length, m_length = text_length(a_type), text_length(m_type)
    return expr.find(exp.DPipe) is not None and isinstance(a_length, int) and isinstance(m_length, int) \
        and m_length > a_length


# -- Q12 set-operation precedence, Q11 EXCEPT ---------------------------------------------------------------------

def _flatten_set_chain(node):
    """([(class, distinct, right operand)], left-most operand) of a left-associative set-operation chain, with no
    recursion (a chain of 1,000 branches)."""
    ops = []
    while isinstance(node, exp.SetOperation) and not _has_modifiers(node):
        ops.append((type(node), node.args.get("distinct"), node.expression))
        node = node.this
    ops.reverse()
    return ops, node


def _chain_kinds(node):
    """The set-operation classes of the chain that ``_intersect_first`` flattens: the class of ``node`` and of each
    link of its left spine without ORDER BY, TOP or OFFSET."""
    kinds = {type(node)}
    node = node.this
    while isinstance(node, exp.SetOperation) and not _has_modifiers(node):
        kinds.add(type(node))
        node = node.this
    return kinds


def _intersect_first(node):
    """The chain with INTERSECT evaluated first and a set-operation right operand in parentheses (T-SQL precedence);
    None when the chain needs no change (decided before the chain is copied: a chain of 1,000 branches without
    INTERSECT costs no copy)."""
    kinds = _chain_kinds(node)
    if exp.Intersect not in kinds or kinds == {exp.Intersect}:
        return None
    modifiers = {key: node.args.get(key) for key in ("order", "limit", "offset", "with_", "options")}
    base = node.copy()
    for key in modifiers:
        base.set(key, None)
    ops, first = _flatten_set_chain(base)
    terms, pending, current = [], [], first
    for op, distinct, right in ops:
        if op is exp.Intersect:
            current = exp.Intersect(this=current, expression=right, distinct=distinct)
        else:
            terms.append(current)
            pending.append((op, distinct))
            current = right
    terms.append(current)
    out = terms[0]
    for (op, distinct), right in zip(pending, terms[1:]):
        if isinstance(right, exp.SetOperation):
            right = exp.Subquery(this=right)
        out = op(this=out, expression=right, distinct=distinct)
    for key, value in modifiers.items():
        if value is not None:
            out.set(key, value.copy())
    return out


def q12_set_precedence(root, rc):
    """Q12: ``A UNION B INTERSECT C`` -> ``A UNION (B INTERSECT C)`` (SQLGlot parses set operators
    left-associative; T-SQL evaluates INTERSECT first). The deepest chain goes first: an outer chain is rebuilt from
    a copy, so a chain inside its operands (in parentheses) must already be in T-SQL order when it is copied."""
    chains = [n for n in root.find_all(exp.SetOperation)
              if not isinstance(n.parent, exp.SetOperation) or _has_modifiers(n)]
    for chain in sorted(chains, key=node_depth, reverse=True):
        if not _in_tree(chain, root):
            continue
        new = _intersect_first(chain)
        if new is not None:
            root = _swap(chain, new, root)
            rc.applied("Q12")
    return root


def q11_except(root, rc):
    """Q11: EXCEPT -> MINUS on Oracle 19c (same distinct and NULL semantics); the generator hook writes it."""
    for node in root.find_all(exp.Except):
        node.meta["tsql_minus"] = True
        rc.applied("Q11")
    return None


def _oracle_set_operation(gen, node, base):
    text = base(node)
    if isinstance(node, exp.Except) and node.meta_get("tsql_minus"):
        return text.replace("EXCEPT", "MINUS", 1)
    return text


# -- Q02, Q03, Q04, Q05 TOP / OFFSET / FETCH -----------------------------------------------------------------------

def _limit_options(select):
    limit = select.args.get("limit")
    if not isinstance(limit, exp.Limit):
        return None, False, False
    options = limit.args.get("limit_options")
    return limit, bool(options and options.args.get("percent")), bool(options and options.args.get("with_ties"))


def _fetch(count, percent=False, ties=False):
    return exp.Fetch(direction="FIRST", count=count,
                     limit_options=exp.LimitOptions(percent=percent, rows=True, with_ties=ties))


def q02_top_percent(root, rc):
    """Q02: TOP n PERCENT [WITH TIES]. Oracle: ``FETCH FIRST n PERCENT ROWS ONLY / WITH TIES`` (rounds up, as
    T-SQL). PostgreSQL: ``FETCH FIRST (SELECT CAST(CEIL(COUNT(*) * n / 100.0) AS bigint) FROM (<the query without
    ORDER BY, TOP and INTO>) AS q_) ROWS ONLY / WITH TIES``. The deepest select goes first: the count reads a copy of
    the query."""
    for select in reversed(list(root.find_all(exp.Select))):
        limit, percent, ties = _limit_options(select)
        if not percent:
            continue
        count = limit.expression.copy()
        if rc.postgres:
            body = select.copy()
            for key in ("order", "limit", "offset", "with_", "into"):
                body.set(key, None)  # the count body never writes (SELECT .. INTO stays on the outer select)
            rows = exp.Div(this=exp.Mul(this=exp.Count(this=exp.Star()), expression=exp.Paren(this=count)),
                           expression=exp.Literal.number("100.0"))
            total = exp.Cast(this=exp.Ceil(this=rows), to=exp.DataType.build("BIGINT"))
            counter = exp.Select(expressions=[total])
            counter.set("from_", exp.From(this=exp.Subquery(this=body, alias=exp.TableAlias(this=_ident("q_")))))
            count = exp.Subquery(this=counter)
        select.set("limit", _fetch(count, percent=rc.oracle, ties=ties))
        rc.applied("Q02")
    return None


def q03_top_ties(root, rc):
    """Q03: TOP n WITH TIES -> FETCH FIRST n ROWS WITH TIES (Oracle and PostgreSQL; never LIMIT). Without ORDER BY
    tsql.py refuses it (R15)."""
    for select in list(root.find_all(exp.Select)):
        limit, percent, ties = _limit_options(select)
        if ties and not percent:
            select.set("limit", _fetch(limit.expression.copy(), ties=True))
            rc.applied("Q03")
    return None


@dataclass(frozen=True)
class RowCount:
    """One kind of row count: its T-SQL ``form`` (with ``%s``), the lowest and the highest value that SQL Server takes
    (``high`` None: no limit), ``whole``: converted to a whole number, and the SQL Server message of a NULL (None: not
    named here) and of a value outside the range."""
    form: str
    low: int
    high: int
    whole: bool
    null_message: str
    message: str


TOP_ROWS = RowCount("TOP (%s)", 0, None, True, "1014", "127")
TOP_PERCENT = RowCount("TOP (%s) PERCENT", 0, 100, False, None, "1031")
OFFSET_ROWS = RowCount("OFFSET %s ROWS", 0, None, True, None, "10742")
FETCH_ROWS = RowCount("FETCH NEXT %s ROWS ONLY", 0, None, True, "1014", "127")
WRITTEN_FETCH_ROWS = RowCount("FETCH NEXT %s ROWS ONLY", 1, None, True, "1014", "10744")
COUNT_ARITHMETIC = {exp.Add: operator.add, exp.Sub: operator.sub, exp.Mul: operator.mul}


def _constant_count(node):
    """The value of a constant row count: a ``Fraction``, "null" for NULL (also CAST(NULL AS t) and arithmetic with it),
    None for a value that is not constant. It folds number literals, a sign, parentheses, a cast and + - *, as the
    page arithmetic of a variable value makes them (``(0 - 1) * 10``)."""
    while isinstance(node, (exp.Paren, exp.Cast)) and not isinstance(node, exp.TryCast):
        node = node.this
    if isinstance(node, exp.Null):
        return "null"
    if isinstance(node, exp.Neg):
        value = _constant_count(node.this)
        return -value if isinstance(value, Fraction) else value
    if type(node) in COUNT_ARITHMETIC:
        left, right = _constant_count(node.this), _constant_count(node.expression)
        if left is None or right is None:
            return None
        return "null" if "null" in (left, right) else COUNT_ARITHMETIC[type(node)](left, right)
    value = number_value(node)
    return Fraction(value) if value is not None and value.is_finite() else None


def _guard_row_count(node, slot, kind, rc):
    """Q04, the one owner of the row counts: the count in ``slot`` of ``node`` (TOP, PERCENT, OFFSET or FETCH, ``kind``)
    against the range that SQL Server takes. The targets take other values without an error (Oracle reads a negative
    OFFSET as 0, a NULL count is no limit on PostgreSQL). A constant that is NULL or out of range is refused; a value
    known at run time is written ``CASE WHEN c >= low THEN c ELSE <error> END``, whose error is LN of zero (the
    invalid-argument class of the engine checks), also for a NULL c."""
    count = node.args.get(slot)
    if count is None or node.meta_get("tsql_top_guard"):
        return
    value = _constant_count(count)
    if value == "null" or value is not None and not (
            kind.low <= (int(value) if kind.whole else value) <= (kind.high if kind.high is not None else value + 1)):
        message = kind.null_message if value == "null" else kind.message
        rc.refuse("R25", node=node.parent, detail="%s raises an error on SQL Server%s" % (
            kind.form % ("NULL" if value == "null" else count.sql(dialect="tsql")),
            " (Msg %s)" % message if message else ""))
    if value is not None:
        if isinstance(node, exp.Limit) and type(count) in COUNT_ARITHMETIC:
            node.set(slot, exp.Paren(this=count.copy()))
            rc.applied("Q04")
        return
    if isinstance(count, exp.Query):
        count = exp.Subquery(this=count.copy())
    error = exp.Ln(this=exp.Mul(this=exp.Literal.number(0), expression=exp.Coalesce(
        this=exp.Paren(this=count.copy()), expressions=[exp.Literal.number(0)])))
    if rc.postgres:
        error = exp.Cast(this=error, to=exp.DataType.build("BIGINT"))
    inside = exp.GTE(this=exp.Paren(this=count.copy()), expression=exp.Literal.number(kind.low))
    if kind.high is not None:
        inside = exp.And(this=inside, expression=exp.LTE(this=exp.Paren(this=count.copy()),
                                                         expression=exp.Literal.number(kind.high)))
    guard = exp.Case(ifs=[exp.If(this=inside, true=count.copy())], default=error)
    node.set(slot, exp.Paren(this=guard))
    node.meta["tsql_top_guard"] = True
    rc.applied("Q04")


def _written_count(count):
    return count is not None and _constant_count(count) is not None \
        and not any(node.meta_get("tsql_v01_value") for node in count.walk())


def q04_row_counts(root, rc):
    """Q04, before Q02 and Q03 rewrite the TOP: each TOP, OFFSET and FETCH count of the T-SQL text is one that SQL
    Server takes (``_guard_row_count``). FETCH NEXT 0 raises Msg 10744; a variable or a subquery of 0 gives no row."""
    for node in list(root.find_all(exp.Limit, exp.Offset, exp.Fetch)):
        if not isinstance(node.parent, exp.Query):
            continue
        if isinstance(node, exp.Limit):
            _guard_row_count(node, "expression", TOP_PERCENT if _limit_options(node.parent)[1] else TOP_ROWS, rc)
        elif isinstance(node, exp.Offset):
            _guard_row_count(node, "expression", OFFSET_ROWS, rc)
        else:
            written = _written_count(node.args.get("count"))
            _guard_row_count(node, "count", WRITTEN_FETCH_ROWS if written else FETCH_ROWS, rc)
    return None


def q04_top_expression(root, rc):
    """Q04: ``TOP (subquery)`` keeps its parentheses (SQLGlot keeps the bare query and writes ``LIMIT SELECT ..`` /
    ``FETCH FIRST SELECT .. ROWS ONLY``): Oracle ``FETCH FIRST (subquery) ROWS ONLY``, PostgreSQL ``LIMIT
    (subquery)``. PostgreSQL: a non-literal OFFSET / FETCH count is written in parentheses (``OFFSET ((expr))
    ROWS``, ``FETCH NEXT ((expr)) ROWS ONLY``)."""
    for node in list(root.find_all(exp.Limit, exp.Offset, exp.Fetch)):
        key = "count" if isinstance(node, exp.Fetch) else "expression"
        value = node.args.get(key)
        if value is None or isinstance(value, (exp.Literal, exp.Paren, exp.Subquery)):
            continue
        if isinstance(value, exp.Query):
            node.set(key, exp.Subquery(this=value.copy()))
        elif isinstance(node, exp.Limit) or rc.oracle:
            continue
        else:
            node.set(key, exp.Paren(this=value.copy()))
        rc.applied("Q04")
    return None


BRANCH_ORDER_DETAIL = ("ORDER BY inside a branch of UNION, EXCEPT or INTERSECT that has no parentheses: SQL Server "
                       "raises Msg 156 (incorrect syntax near the set operator), where both targets ran it; put the "
                       "branch in parentheses with its TOP, or move the ORDER BY after the last branch")


def q05_branch_order(root, rc):
    """An ORDER BY of a branch
    of a set operation that is not the last one and has no parentheses (``SELECT TOP 3 id FROM a ORDER BY id UNION ALL
    SELECT ..``; SQLGlot keeps it on that branch, and the ORDER BY of the last branch is the set operation's) is Msg
    156 on SQL Server: R25 in reads and writes on both targets. A parenthesized branch (a subquery) and a select that
    a rule made are not read."""
    for setop in root.find_all(exp.SetOperation):
        for branch in (setop.this, setop.expression):
            if isinstance(branch, exp.Select) and branch.args.get("order") is not None \
                    and branch.meta_get("nid") is not None and not any(branch.meta_get(m) for m in MADE_MARKS):
                rc.refuse("R25", node=branch, detail=BRANCH_ORDER_DETAIL)
                return None
    node = nested_setop_limit(root)
    if node is not None:
        rc.refuse("R25", node=node, detail=NESTED_SETOP_LIMIT_DETAIL)
    return None


NESTED_SETOP_LIMIT_DETAIL = ("ORDER BY with a row limit (OFFSET or FETCH) after a set operation inside a subquery, a "
                             "derived table, a CTE, EXISTS, ALL, ANY or SOME: SQL Server applies them to the last "
                             "branch there, not to the rows of the set operation (measured: SELECT COUNT(*) FROM "
                             "(SELECT 10 AS n UNION ALL SELECT 9 ORDER BY 1 OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY) AS d "
                             "is 2), and raises Msg 156 for a set operation in parentheses before them; put the set "
                             "operation in a derived table and the ORDER BY with its row limit on the outer SELECT")
STATEMENT_SETOP_PARENTS = (exp.Insert,)


def nested_setop_limit(root):
    """The first set operation inside a subquery, a derived table, a CTE, EXISTS, ALL, ANY or SOME that has ORDER BY
    with a row limit (OFFSET, FETCH), or a nested parenthesized set operation with them, else None. The set operation
    of a statement and of INSERT .. SELECT keeps them for its rows
    (measured): every other parent refuses."""
    for node in root.find_all(exp.SetOperation, exp.Subquery):
        if node.args.get("order") is None or not (node.args.get("limit") or node.args.get("offset")):
            continue
        if node.meta_get("nid") is None or any(node.meta_get(m) for m in MADE_MARKS):
            continue
        if isinstance(node, exp.Subquery):
            inner = node.this
            while isinstance(inner, (exp.Subquery, exp.Paren)):
                inner = inner.this
            if isinstance(inner, exp.SetOperation) and _source_node(node.parent) \
                    and not isinstance(node.parent, exp.Insert):
                return node
            continue
        parent = node.parent
        while isinstance(parent, exp.Paren):
            parent = parent.parent
        if parent is not None and not isinstance(parent, STATEMENT_SETOP_PARENTS) and _source_node(parent):
            return node
    return None


def _source_node(node):
    """True for a node of the T-SQL text (it has a node id and no mark of a rule), not one that a rule made (the
    write conversion point puts the set operation of INSERT .. SELECT in a derived table of its own)."""
    return node is not None and node.meta_get("nid") is not None and not any(node.meta_get(m) for m in MADE_MARKS)


def q05_union_branch_top(root, rc):
    """Q05 (Oracle): a set-operation branch with TOP / FETCH becomes ``SELECT <projection names> FROM (branch)``
    (``_wrap_named``; else a later ORDER BY fails with ORA-00904)."""
    header = header_select(root)
    for setop in list(root.find_all(exp.SetOperation)):
        for key in ("this", "expression"):
            branch = setop.args.get(key)
            inner = branch.this if isinstance(branch, exp.Subquery) and not branch.alias else branch
            if not isinstance(inner, exp.Select) or inner.args.get("limit") is None:
                continue
            setop.set(key, _wrap_named(inner, rc, inner is header))
            rc.applied("Q05")
    return None


def _item_names(select, rc):
    """The names that Oracle gives the items of ``select`` in lower case, an unnamed expression by its text; a ``*``
    whose columns are unknown stands for the columns that the statement names of each of its sources."""
    names, columns = [], [c for c in select.find_all(exp.Column) if c.table and not is_star(c)]
    for item in select.expressions:
        if not is_star(item):
            names.append((_output_name(item) or item.unalias().sql(dialect="oracle")).lower())
            continue
        shown = _star_columns(item, select, rc)
        if shown is not None:
            names += [name.lower() for _, name, _, _ in shown]
            continue
        for source in {(_source_name(s) or "").lower() for s in _select_sources(select)}:
            if not isinstance(item, exp.Column) or item.table.lower() == source:
                names += {c.name.lower() for c in columns if c.table.lower() == source}
    return names


LIMITED_STAR_DETAIL = ("a * with a row limit (TOP, OFFSET or FETCH) over sources that share the column name %s: Oracle "
                       "raises ORA-00918 for a repeated name there, and the columns are not known here (list the "
                       "columns)")


def q04_limited_names(root, rc):
    """Q04 (Oracle): a query with a row limit whose select list holds one name twice raises ORA-00918. The names of the
    statement itself go to an outer select without a limit (``_limit_inside``), and a ``*`` of the statement over
    unknown columns stays; another query shows no names (EXISTS, a derived table or a CTE with a column list) and gets
    private ones. The branches of a set operation are Q05's, the
    source of an INSERT is M17's."""
    if isinstance(root, exp.Insert):
        return None
    for query in reversed(list(root.find_all(exp.Select, exp.SetOperation))):
        select = _leftmost_select(query)
        if not (query.args.get("limit") or query.args.get("offset")) or select is None or query.args.get("into"):
            continue
        names = _item_names(select, rc)
        repeated = next((name for name in names if names.count(name) > 1), None)
        if repeated is None:
            continue
        if isinstance(query.parent, exp.Exists) and any(is_star(item) for item in select.expressions) \
                and not select.args.get("distinct"):
            select.set("expressions", [exp.Literal.number(1)])
            rc.applied("Q04")
            continue
        if not _expand_stars(select, rc):
            if query is not root:
                rc.refuse("R25", node=select, detail=LIMITED_STAR_DETAIL % repeated)
            continue
        if query is root:
            root = _limit_inside(query, rc)
        else:
            _push_names(query, [_ident("c%d_" % (index + 1)) for index in range(len(select.expressions))], rc)
        rc.applied("Q04")
    return root


def _named_key(ordered):
    """The node whose ``this`` is the name that the ORDER BY item ``ordered`` of a SELECT sorts: ``ordered``, or its
    COLLATE."""
    collate = ordered.this
    return collate if isinstance(collate, exp.Collate) and isinstance(collate.this, exp.Column) else ordered


POSITION_DETAIL = "the ORDER BY position %s, which is not in the select list (SQL Server: Msg 108)"


def _limit_inside(query, rc):
    """``SELECT c1_ AS <name>, .. FROM (<query>) ORDER BY ..``: ``query`` keeps its limit and its order with private
    item names; the outer select shows the names of ``query`` and has its order. A key is the item that it names
    (``bound_item``, ``_named_key``), else an equal item; another key is one more item ``o<n>_`` of a SELECT, and
    is refused after a set operation, as a position without an item is. A key with a random or sequence value ends the
    order: it has no order to keep."""
    select = _leftmost_select(query)
    items = [item.copy() for item in select.expressions]
    keys, extra, used = [], [], used_names(query)
    refs = [_ref(private_name("c", index, used), None, tsql_type(item.unalias())) for index, item in enumerate(items)]
    order = query.args.get("order")
    for ordered in order.expressions if order is not None else ():
        key = ordered.this
        if any(volatile_counts(key, rc)):
            break
        holder, position = ordered if isinstance(query, exp.SetOperation) else _named_key(ordered), int_literal(key)
        found = bound_item(holder, items, rc)
        if found is SOURCE and not position:
            found = next((index for index, item in enumerate(items) if item.unalias() == key), SOURCE)
        if not isinstance(found, int):
            if position or isinstance(query, exp.SetOperation):
                rc.refuse("R25", node=ordered, detail=POSITION_DETAIL % key.name if position
                          else ORDER_SOURCE_DETAIL % key.sql(dialect="tsql")[:80])
            extra.append(exp.Alias(this=key.copy(), alias=_ident(private_name("o", len(extra), used))))
            new = _ref(extra[-1].alias, None, tsql_type(key))
        else:
            new = refs[found].copy()
            if holder is not ordered:
                new = exp.Collate(this=new, expression=holder.expression.copy())
        keys.append(exp.Ordered(**{**{name: ordered.args.get(name) for name in ("desc", "nulls_first", "with_fill")},
                                   "this": new}))
    outer = exp.Select(expressions=[_named(ref, item, rc) for ref, item in zip(refs, items)])
    if query.args.get("with_") is not None:
        outer.set("with_", query.args["with_"].copy())
        query.set("with_", None)
    _push_names(query, [_ident(ref.name) for ref in refs], rc)
    select.set("expressions", select.expressions + extra)
    outer.set("from_", exp.From(this=exp.Subquery(this=query.copy())))
    if keys:
        outer.set("order", exp.Order(expressions=keys))
    return outer


# -- Q09 derived-table column lists, Q08 VALUES, Q07 APPLY, Q01 FROM DUAL (Oracle) ---------------------------------

def _push_names(query, names, rc):
    """Q09: put the column-list names on the projections of the left-most select (None in ``names``: the item keeps its
    name); False with SELECT *, or when a bare
    ORDER BY name cannot keep its T-SQL meaning (``_rebind_order``: the caller then makes a CTE with a column list)."""
    select = _leftmost_select(query)
    if select is None or any(is_star(i) for i in select.expressions):
        return False
    old = [(_output_name(item) or "").lower() for item in select.expressions]
    items = [item.unalias().copy() for item in select.expressions]
    holder = query if isinstance(query, exp.SetOperation) else select
    order = holder.args.get("order")
    plan = _rebind_order(order, holder is select, select, old, items, names, rc) if order is not None else []
    if plan is None:
        return False
    for index, item in enumerate(list(select.expressions)):
        if index < len(names) and names[index] is not None:
            select.expressions[index].replace(exp.Alias(this=item.unalias().copy(), alias=names[index].copy()))
    for ordered, value in plan:
        ordered.set("this", value)
    return True


def _rebind_order(order, in_select, select, old, items, names, rc):
    """T-SQL binds a bare ORDER BY name to a select-list output name first (an alias or a bare column), then to a
    column of the FROM sources. After Q09 the projections have the new names, and the targets bind a bare name to
    them: [(holder of the name, new value)] that keeps the T-SQL meaning. A name of item i that the column list renames
    becomes item i (a select: its expression; a set operation: its new name), so ``(SELECT TOP 1 x.w2_, x.w1_ .. ORDER
    BY w1_) AS d(a, b)`` keeps x.w1_. A bare key of a FROM column whose name is now the new name of another item is
    qualified with the one FROM source; None when the select has several sources (the column list cannot go on the
    projections). A name of two different items is refused (``bound_item``). A name under a COLLATE binds as the name
    alone in a select (``_named_key``)."""
    plan, new = [], [n.name.lower() if n is not None else name for n, name in zip(names, old)]
    new += [n.name.lower() for n in names[len(old):] if n is not None]
    for ordered in order.expressions:
        holder = _named_key(ordered) if in_select else ordered
        expr = holder.this
        if not isinstance(expr, exp.Column) or expr.table or isinstance(expr.this, exp.Star):
            continue
        name = expr.name.lower()
        bound_item(holder, select.expressions, rc)
        if name in old:
            index = old.index(name)
            if index < len(new) and new[index] == name:
                continue
            if index >= len(new):
                if name in new:
                    return None
                continue
            value = items[index].copy() if in_select else exp.Column(this=names[index].copy())
            if not in_select:
                value.meta[USER_REF] = True
            plan.append((holder, value))
        elif name in new and in_select:
            plan.append((holder, expr.copy()))
    for _, value in plan if in_select else ():
        if isinstance(value, exp.Column) and not value.table and value.name.lower() in new:
            from_ = select.args.get("from_")
            source = from_.this if from_ is not None and not select.args.get("joins") else None
            qualifier = source.alias_or_name if isinstance(source, (exp.Table, exp.Subquery, exp.Values)) else None
            if not qualifier:
                return None
            value.set("table", _ident(qualifier))
            value.args["table"].meta[USER_REF] = True
    return plan


def q09_derived_columns(root, rc):
    """Q09 (Oracle): ``(SELECT ..) AS d(a, b)`` -> the names go on the projections of the left-most SELECT, whose ``*``
    is written out; when the columns of the ``*`` are unknown, the derived table becomes a CTE with a column list, where
    a CTE has the same meaning (``_list_cte``), and under CROSS / OUTER APPLY R29."""
    for holder in list(root.find_all(exp.Subquery, exp.Lateral)):
        alias = holder.args.get("alias")
        if alias is None or not alias.columns:
            continue
        body = holder.this
        if isinstance(holder, exp.Lateral):
            if not isinstance(body, exp.Subquery) or isinstance(body.this, exp.Values):
                continue
            body = body.this
        elif isinstance(body, exp.Values) or isinstance(holder.parent, exp.Lateral):
            continue
        if not isinstance(body, exp.Query):
            continue
        names = list(alias.columns)
        select = _leftmost_select(body)
        if select is not None:
            _expand_stars(select, rc)
        if _push_names(body, names, rc):
            alias.set("columns", None)
            rc.applied("Q09")
            continue
        if isinstance(holder, exp.Lateral) or isinstance(holder.parent, exp.Lateral):
            rc.refuse("R29", node=holder)
            return None
        if not isinstance(root, exp.Query):
            rc.refuse("R25", node=holder, detail="a derived-table column list over SELECT * in a write")
            return None
        if not _list_cte(holder, body, names, root, rc):
            return None
        rc.applied("Q09")
    return None


def _outer_column(query):
    """The first column of ``query`` whose qualifier names no source of ``query`` (it reads an enclosing query), or
    None."""
    for column in query.find_all(exp.Column):
        select, names = column.find_ancestor(exp.Select), set()
        while column.table and select is not None:
            names |= {(_source_name(source) or "").lower()
                      for source in select.find_all(exp.Table, exp.Subquery, exp.Values, exp.Lateral)
                      if source.find_ancestor(exp.Select) is select}
            select = None if select is query else select.find_ancestor(exp.Select)
        if column.table and column.table.lower() not in names:
            return column
    return None


def _list_cte(holder, body, names, root, rc):
    """Q09: the derived table ``holder`` as a CTE with a column list, before the CTE that reads it. The whole statement
    sees a CTE, so it gets a name of its own when a table or a CTE has the name of the derived table. A CTE sees no
    outer column: False after R29 when ``body`` reads one."""
    ident, with_ = holder.args["alias"].this, root.args.get("with_")
    outer = _outer_column(body)
    if outer is not None:
        rc.refuse("R29", node=outer, message=REFUSAL_VARIANTS["R29_outer"].format(
            name=ident.name, column=outer.sql(dialect="tsql")))
        return False
    used = {t.name.lower() for t in root.find_all(exp.Table)} | {
        c.alias_or_name.lower() for c in root.find_all(exp.CTE)}
    made, number = ident.copy(), 0
    while made.name.lower() in used:
        number += 1
        made = _ident("d%d_" % number)
    cte = exp.CTE(this=body.copy(), alias=exp.TableAlias(this=made, columns=[c.copy() for c in names]))
    ctes, reader = with_.expressions if with_ is not None else [], holder.find_ancestor(exp.CTE)
    while reader is not None and reader.parent is not with_:
        reader = reader.find_ancestor(exp.CTE)
    at = next((index for index, other in enumerate(ctes) if other is reader), len(ctes))
    new = exp.Table(this=made.copy(), alias=exp.TableAlias(this=ident.copy()) if number else None)
    holder.replace(keep_place(holder, new, PLACE_ARGS + ("pivots",)))
    if with_ is None:
        root.set("with_", exp.With(expressions=[cte]))
    else:
        with_.set("expressions", ctes[:at] + [cte] + ctes[at:])
    return True


def _aggregate_calls(select):
    order = select.args.get("order")
    calls = []
    for part in select.expressions + ([order] if order is not None else []):
        written = [call for call in own_parts(part, exp.Anonymous) if call.name.upper() in WRITTEN_AGGREGATES
                   and not window_function(call)]
        for call in own_aggregates(part) + written:
            while isinstance(call.parent, WINDOW_WRAPPERS) and call.arg_key == "this":
                call = call.parent
            calls.append(call)
    return calls


CORRELATED_AGGREGATE_DETAIL = ("an aggregate beside a subquery in the select list of a query without GROUP BY that "
                               "reads the column %s of an outer query: Oracle raises ORA-00937, or gives NULL in a "
                               "CROSS APPLY (move the subquery to the outer query)")


def _lost_column(select, queries, rc):
    lateral = select.parent.parent if isinstance(select.parent, exp.Subquery) else None
    if not isinstance(lateral, exp.Lateral) or not lateral.args.get("cross_apply"):
        return None
    inside = {id(node) for node in select.walk()}
    for column in (column for query in queries for column in query.find_all(exp.Column)):
        binding = resolve(column, rc, keys=False)
        if binding is not None and binding.kind == "outer" and id(binding.scope) not in inside:
            table = rc.table(binding.origin.scope) if binding.origin.kind == "catalogue" else None
            if table is None or table.kind.upper() != "TABLE":
                return column
    return None


def q09_aggregates_beside_subqueries(root, rc):
    """Q09 (Oracle): a select list with an aggregate and, outside of it, a subquery raises ORA-00937 without GROUP BY.
    The rows are aggregated in a derived table, ``SELECT (<subquery>), a1_ FROM (SELECT MAX(x) AS a1_ FROM ..)``, which
    has one row too. A select whose aggregates read an outer column by the name of its table is refused (R25). So is a
    CROSS APPLY whose other subquery reads a column of a derived table, a CTE or a view: Oracle gives NULL for it
    (``_lost_column``)."""
    for select in reversed(list(root.find_all(exp.Select))):
        calls = _aggregate_calls(select) if not select.args.get("group") else []
        inside = {id(node) for call in calls for node in call.walk()}
        beside = [query for item in select.expressions for query in own_parts(item, exp.Query)
                  if id(query) not in inside]
        if not calls or not beside:
            continue
        outer = _lost_column(select, beside, rc)
        moved, used = exp.Select(), used_names(select) | {
            column.name.lower() for item in select.expressions for column in item.find_all(exp.Column)}
        for key in AGGREGATED_PARTS:
            value = select.args.get(key)
            if value:
                moved.set(key, value.copy() if isinstance(value, exp.Expr) else [part.copy() for part in value])
        made = [call for index, call in enumerate(calls) if call not in calls[:index]]
        names = [private_name("a", index, used) for index in range(len(made))]
        moved.set("expressions", [exp.Alias(this=call.copy(), alias=_ident(name)) for call, name in zip(made, names)])
        if outer is None and select.find_ancestor(exp.Select) is not None:
            outer = _outer_column(moved)
        if outer is not None:
            rc.refuse("R25", node=select, detail=CORRELATED_AGGREGATE_DETAIL % outer.sql(dialect="tsql"))
            continue
        for call in calls:
            call.replace(_ref(names[made.index(call)], None, tsql_type(call)))
        for key in AGGREGATED_PARTS:
            select.set(key, None)
        select.set("from_", exp.From(this=exp.Subquery(this=moved)))
        rc.applied("Q09")
    return None


AGGREGATED_PARTS = ("from_", "joins", "laterals", "where", "having")
FULL_JOIN_DETAIL = ("a FULL JOIN whose ON condition has no equality between the two sides: PostgreSQL raises \"FULL "
                    "JOIN is only supported with merge-joinable or hash-joinable join conditions\" (write a LEFT JOIN "
                    "and add the other rows with UNION ALL)")


def q07_full_join(root, rc):
    """Q07 (PostgreSQL, after the date rules, which rewrite an equality of two date types to a range): a FULL JOIN needs
    an AND part of its condition that is an equality between a value of each side, or a condition without columns; else
    R25. A side with a bare column whose source is not known counts as an equality."""
    for join in root.find_all(exp.Join):
        condition = join.args.get("on")
        if join.side != "FULL" or condition is None or condition.find(exp.Column) is None:
            continue
        select = join.find_ancestor(exp.Select)
        right = {(_source_name(source) or "").lower()
                 for source in join.this.find_all(exp.Table, exp.Subquery, exp.Values)
                 if source.find_ancestor(exp.Select) is select}
        parts = condition.unnest().flatten() if isinstance(condition.unnest(), exp.And) else [condition.unnest()]
        if not any(isinstance(part, exp.EQ) and _joins_sides(part, right) for part in parts):
            rc.refuse("R25", node=condition, detail=FULL_JOIN_DETAIL)
    return None


def _joins_sides(equality, right):
    """True when one side of ``equality`` reads the sources ``right`` only and the other side reads other sources only,
    as far as the qualifiers of the columns say."""
    sides = []
    for value in (equality.this, equality.expression):
        columns = list(value.find_all(exp.Column))
        if not columns:
            return False
        sides.append({column.table.lower() in right if column.table else None for column in columns})
    return all(len(side - {None}) <= 1 for side in sides) and (None in sides[0] | sides[1] or sides[0] != sides[1])


def _values_union(values, names):
    """``SELECT v1 AS c1"""
    union = None
    for index, row in enumerate(values.expressions):
        items = row.expressions if isinstance(row, exp.Tuple) else [row]
        projections = []
        for position, item in enumerate(items):
            if index == 0 and position < len(names):
                projections.append(exp.Alias(this=item.copy(), alias=names[position].copy()))
            else:
                projections.append(item.copy())
        select = exp.Select(expressions=projections)
        select.set("from_", _dual())
        union = select if union is None else exp.Union(this=union, expression=select, distinct=False)
    return union


def q08_values_table(root, rc):
    """Q08 (Oracle 19c has no multi-row VALUES): a VALUES table constructor in FROM, JOIN, APPLY or MERGE USING ->
    `` alias`` with the alias column names on the
    first branch. INSERT .. VALUES is M01 (tsql_dml). PostgreSQL keeps VALUES; a list that holds a nested join gets a
    derived table, because the generator writes the joins of a VALUES node before its alias."""
    for values in list(root.find_all(exp.Values)):
        parent = values.parent
        if isinstance(parent, exp.Insert) or not values.expressions:
            continue
        if rc.postgres:
            if values.args.get("joins") and values.args.get("alias") is not None:
                rows = exp.Values(expressions=[row.copy() for row in values.expressions])
                new = keep_place(values, exp.Subquery(this=rows, alias=values.args["alias"].copy()))
                root = _swap(values, new, root)
                rc.applied("Q08")
            continue
        if values.args.get("alias") is not None:
            alias = values.args["alias"]
            union = _values_union(values, list(alias.columns or ()))
            new = exp.Subquery(this=union, alias=exp.TableAlias(this=alias.this.copy()) if alias.this else None)
            root = _swap(values, keep_place(values, new), root)
        elif isinstance(parent, exp.Subquery):
            holder = parent.parent if isinstance(parent.parent, exp.Lateral) else parent
            alias = holder.args.get("alias")
            union = _values_union(values, list(alias.columns or ()) if alias is not None else [])
            values.replace(union)
            if alias is not None:
                alias.set("columns", None)
        else:
            continue
        rc.applied("Q08")
    return root


def _bound_type(column, rc, cache):
    """The T-SQL type of the source column that ``column`` names (the nearest select whose sources have it; T-SQL
    binds a name to the nearest scope), or None when the source, or the column there, is not known or not clear."""
    name = column.name.lower()
    qualifier = (column.table or "").lower()
    node = column.parent
    while node is not None:
        if isinstance(node, exp.Select):
            if order_alias(column, node, name):
                return None
            found, unknown = [], False
            for source in _select_sources(node):
                if qualifier and (_source_name(source) or "").lower() != qualifier:
                    continue
                if id(source) not in cache:
                    cache[id(source)] = _source_output(source, rc)
                columns = cache[id(source)]
                if columns is None:
                    unknown = True
                    continue
                found += [t for n, t, _ in columns if n.lower() == name]
            if found or unknown or qualifier and any((_source_name(s) or "").lower() == qualifier
                                                     for s in _select_sources(node)):
                return found[0] if len(found) == 1 and not unknown else None
        node = node.parent
    return None


APPLY_TEXT = re.compile(r"(?i)\bAPPLY\b|\bSTRING_SPLIT\b")


def _batch_text(rc):
    return "\n".join(rc.data.get("batch_texts") or ())


def q07_source_types(root, rc):
    """Q07 (both targets, first of P10): a column of a CROSS / OUTER APPLY query, of an APPLY VALUES list or of
    STRING_SPLIT gets the type of the source column it names. SQLGlot types the columns of a derived table and a CTE
    from their select lists, but not these (it does not read a LATERAL query): such a column had no type, so the T
    rules did not fold it (DISTINCT, GROUP BY, COUNT(DISTINCT), PARTITION BY, ORDER BY, MIN / MAX kept 'PAID' and
    'paid' apart). Only a column without a type and without a catalogue column is typed, from ``_source_output``; a
    derived table, a CTE or a later APPLY over such a column is typed in the next pass (at most four)."""
    if not APPLY_TEXT.search(_batch_text(rc)):
        return None  # every source of this kind comes from CROSS / OUTER APPLY or STRING_SPLIT in the T-SQL text
    columns = [c for c in root.find_all(exp.Column)
               if not is_star(c) and tsql_type(c) is None and c.meta_get("tsql_col") is None
               and c.find_ancestor(exp.Pivot) is None]
    for _ in range(4):
        cache, typed = {}, []
        for column in columns:
            dtype = _bound_type(column, rc, cache)
            if dtype is not None:
                set_type(column, dtype.copy())
                typed.append(column)
        if not typed:
            break
        columns = [c for c in columns if tsql_type(c) is None]
    return None


def q07_apply(root, rc):
    """Q07 (Oracle): CROSS APPLY / OUTER APPLY are written natively (``CROSS APPLY (subquery) x``: alias without AS,
    no column list) by the ``lateral_sql`` hook; SQLGlot writes ``INNER/LEFT JOIN LATERAL`` without ON (ORA-00905).
    PostgreSQL keeps SQLGlot's ``JOIN LATERAL (..) AS x ON TRUE``."""
    for lateral in root.find_all(exp.Lateral):
        if lateral.args.get("cross_apply") is not None:
            lateral.meta["tsql_apply"] = True
            rc.applied("Q07")
    return None


def _oracle_lateral(gen, node, base):
    cross = node.args.get("cross_apply")
    if cross is None or not node.meta_get("tsql_apply"):
        return base(node)
    alias = node.args.get("alias")
    name = gen.sql(alias, "this") if alias is not None and alias.this is not None else ""
    return "%s %s%s" % ("CROSS APPLY" if cross else "OUTER APPLY", gen.sql(node, "this"), " " + name if name else "")


NO_FROM_STAR = "SELECT * without FROM (SQL Server: Msg 263, Must specify table to select from)"
# a * select item in the T-SQL text (``SELECT *``, ``DISTINCT *``, ``TOP (n) *``, ``t.*``, ``, *``), not COUNT(*) or a
# multiplication. The gate only saves the walk of the tree, so it matches every * item (a superset): blanks and
# comments may stand around the * (``SELECT /* all */ *``, ``SELECT * -- all``), and after a word, a comma or a dot
# a * is always an item, whatever follows (``SELECT * OPTION (MAXDOP 1)``); only after a number or a ``)`` (``TOP 5
# *``, ``TOP (5) *`` against ``5 * qty``) must a list end, a clause or a comment follow it.
_STAR_GAP = r"(?:\s|/\*.*?\*/|--[^\n]*(?:\n|$))*"
STAR_ITEM_TEXT = re.compile(r"(?is)(?:\bSELECT|\bDISTINCT|\bALL|\bTIES|\bPERCENT|,|\.)" + _STAR_GAP + r"\*"
                            r"|(?:\d|\))" + _STAR_GAP + r"\*" + _STAR_GAP
                            + r"(?:,|\bFROM\b|\bINTO\b|\bWHERE\b|\bUNION\b|\bEXCEPT\b|\bINTERSECT\b|\bORDER\b"
                              r"|\bGROUP\b|\bHAVING\b|\bOPTION\b|\bFOR\b|\)|;|/\*|--|$)")


def q01_star_without_from(root, rc):
    """Q01 (both targets, before FROM DUAL): ``SELECT *`` without FROM is an error on SQL Server (Msg 263); Oracle's
    FROM DUAL would show its DUMMY row. R25. Directly under EXISTS SQL Server runs it (``EXISTS (SELECT *)`` is TRUE,
    ``EXISTS (SELECT * WHERE 1 = 0)`` FALSE; measured on SQL Server 2022), so the * items there are the literal 1:
    PostgreSQL raises "SELECT * with no tables specified is not valid" for the *."""
    if not STAR_ITEM_TEXT.search(_batch_text(rc)):
        return None
    for select in list(root.find_all(exp.Select)):
        if select.args.get("from_") is None and any(is_star(i) for i in select.expressions) and not _shim(select):
            if isinstance(select.parent, exp.Exists):
                select.set("expressions", [exp.Literal.number(1) if is_star(i) else i for i in select.expressions])
                rc.applied("Q01")
                continue
            rc.refuse("R25", node=select, detail=NO_FROM_STAR)
            return None
    return None


def q01_from_dual(root, rc):
    """Q01 (Oracle): every query block without FROM gets FROM DUAL (top level, UNION branch, CTE body, recursive
    anchor, derived table, scalar or EXISTS subquery, APPLY, INSERT .. SELECT, SELECT 1 WHERE cond)."""
    for select in root.find_all(exp.Select):
        if select.args.get("from_") is None and select.expressions and not _shim(select):
            select.set("from_", _dual())
            rc.applied("Q01")
    return None
