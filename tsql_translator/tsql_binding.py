"""Column bindings of the T-SQL translator.

A ``Binding`` is the source of one column reference. Its kinds:

* "catalogue": a catalogue column (``key``, the catalogue key of the column: the ``meta["tsql_col"]`` that
  ``tsql_typing._column_keys`` decides at P7);
* "derived": an output of a derived table, a CTE or an APPLY query (``source``, the query node: a SELECT or a set
  operation; ``index``, the output position, None for an output that a ``*`` of the first branch shows);
* "outer": a column of an enclosing query (a correlated reference, also from inside an APPLY); ``source`` is the
  binding in that scope and ``scope`` the enclosing query that holds the relation;
* "values": a cell column of a VALUES table, a lateral (CROSS / OUTER APPLY) VALUES or a derived VALUES (``source``,
  the VALUES node, and ``index``);
* "function": an output of a table function (``source``, the call): STRING_SPLIT ``value`` (index 0) and
  ``ordinal`` (index 1).

Every relation binding carries ``scope``, the FROM, JOIN or APPLY relation node (its alias names it), ``name``, the
output name in lower case, and ``columns``, the column list of the relation alias (or of the CTE) when it has one.
``Binding.origin`` follows the "outer" chain; ``Binding.identity`` is the scoped output identity: (``Relation``,
name), where a ``Relation`` is the alias text of the relation that compares by the relation node, so two relations
of one alias in two scopes are two outputs (no global alias keys).

The resolver (``resolve``) is the one search of the derived sources of a name: from the innermost SELECT, UPDATE,
DELETE, MERGE or INSERT that holds the column outwards (a CTE body sees only its own queries), the relations of each
query (``relations``: FROM, JOIN, APPLY, the UPDATE and DELETE FROM tables, the MERGE target and USING source), a
qualified name by the alias of its relation, a bare name by the one relation that holds it (``describe``: a
catalogue table by its catalogue columns, a CTE, a derived table, VALUES and STRING_SPLIT by their outputs). A bare
name that an unknown relation (a table that the catalogue does not hold, another table function, a PIVOT) may hold,
or that two relations hold, has no binding: it is unknown, and ``tsql_expr`` refuses a conversion of a value of
unknown type that reads it. A bare ORDER BY name of a select-list alias (N02) has no binding either: it names the
item, not a relation.

``binding_of`` gives the binding of a column: the catalogue binding of its ``tsql_col``, else the binding that the
resolver found at the first read (kept in ``meta[MEMO]``; a copy of the column keeps the same binding object, see
``Binding.__deepcopy__``), else the resolver's answer on the tree that holds the column now (a column that a rule
made). The readers: ``tsql_types.derived_column_type`` (the T-SQL type of a derived column), the volatile lineage of
``tsql_expr`` (a random output, transitive over the bindings of its items), the coverage check of the assignment
targets (``tsql_outputs._derived_source`` asks ``locate`` on the final tree), ``tsql_typing._relations`` (the outputs of
the derived relations, ``output_names``) and ``tsql_outputs._source_output`` (the STRING_SPLIT outputs, ``FUNCTIONS``).

A leaf module: it imports SQLGlot only, so tsql.py, tsql_query.py and tsql_expr.py can all import it. The catalogue
comes from ``rc.table`` (the table key of P7, ``meta["tsql_table"]``).

Steps P2 to P15: see ``tsql.py``.
"""

from dataclasses import dataclass

from sqlglot import exp

from .tsql_base import is_star, unparen, unwrap_query

RELATION_KINDS = ("derived", "values", "function")
HOLDERS = (exp.Select, exp.Update, exp.Delete, exp.Insert, exp.Merge)
FUNCTIONS = {"STRING_SPLIT": ("value", "ordinal")}
MEMO = "tsql_binding"
MISSING = "missing"
SET_WRAPPER = "tsql_set_wrapper"
STAR_DEPTH = 8


class Relation(str):
    """The alias text of a relation (lower case, "" without an alias) that compares and hashes by the relation node:
    the first part of ``Binding.identity``. It prints as its alias (the refusal texts)."""

    def __new__(cls, name, node):
        text = str.__new__(cls, name)
        text.node = node
        return text

    def __eq__(self, other):
        return isinstance(other, Relation) and other.node is self.node and str.__eq__(self, other)

    def __ne__(self, other):
        return not self.__eq__(other)

    def __hash__(self):
        return id(self.node)


@dataclass(frozen=True, eq=False)
class Binding:
    """The source of one column reference (see the module text). ``scope`` is the relation node of a relation
    binding (the enclosing query of an "outer" binding)."""
    kind: str
    key: tuple = None
    source: object = None
    index: int = None
    scope: object = None
    name: str = None
    columns: tuple = ()
    recursive: bool = False

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self

    @property
    def origin(self):
        """The binding at the end of the "outer" chain (the relation or catalogue binding)."""
        binding = self
        while binding.kind == "outer" and isinstance(binding.source, Binding):
            binding = binding.source
        return binding

    @property
    def identity(self):
        """The scoped output identity: the catalogue key, or (``Relation`` of the relation, output name)."""
        origin = self.origin
        if origin.kind == "catalogue":
            return origin.key
        return (Relation(relation_name(origin.scope), origin.scope), origin.name)


def record(column, binding):
    """Record ``binding`` for the column reference ``column`` (``meta[MEMO]``; the copies of the column share it)."""
    if binding is not None:
        column.meta[MEMO] = binding
    return binding


def binding_of(column, rc):
    """The ``Binding`` of the column reference ``column``, or None when it is unknown (see the module text)."""
    if not isinstance(column, exp.Column):
        return None
    key = column.meta_get("tsql_col")
    if key is not None:
        return Binding("catalogue", key=tuple(key), name=(column.name or "").lower())
    known = column.meta_get(MEMO)
    if known is not None:
        return known
    return record(column, resolve(column, rc))


def resolve(column, rc, keys=True):
    """The binding of ``column`` on the tree that holds it now, or None (unknown). ``keys`` False: the scope search
    also for a column with a catalogue key (the coverage check reads the relation of the final tree)."""
    return locate(column, rc, keys)[1]


def locate(column, rc, keys=True):
    """(found, binding) of ``resolve``: ``found`` is True when a query of the scope chain has a relation of the
    qualifier of ``column`` (or holds its bare name, or stops the search), False when the search ran out; the
    binding is None when ``column`` is unknown."""
    if not isinstance(column, exp.Column) or isinstance(column.this, exp.Star) or not column.name:
        return False, None
    if keys and column.meta_get("tsql_col") is not None:
        return True, Binding("catalogue", key=tuple(column.meta_get("tsql_col")), name=column.name.lower())
    if order_item(column) is not None or pivot_of(column) is not None:
        return True, None
    name = column.name.lower()
    qualifier = (column.table or "").lower()
    own = None
    node = column.parent
    while node is not None:
        if is_holder(node):
            if own is None:
                own = node
            found = lookup(node, qualifier, name, rc)
            if found is not MISSING:
                if found is None or node is own:
                    return True, found
                return True, Binding("outer", source=found, scope=node, name=name)
        if isinstance(node, exp.CTE):
            return False, None
        node = node.parent
    return False, None


def is_holder(node):
    """A query that holds relations: a SELECT, UPDATE, DELETE, INSERT or MERGE (not the UPDATE or INSERT action of a
    MERGE WHEN, whose relations are the MERGE's)."""
    return isinstance(node, HOLDERS) and not isinstance(node.parent, exp.When)


def pivot_of(column):
    found = column.find_ancestor(exp.Pivot, exp.Query)
    return found if isinstance(found, exp.Pivot) else None


def order_query(column):
    ordered = column.parent
    order = ordered.parent if isinstance(ordered, exp.Ordered) and ordered.this is column else None
    return order.parent if isinstance(order, exp.Order) else None


def order_item(column):
    """The select item that the bare ORDER BY name ``column`` names by its alias (N02: SQL Server binds the name to
    the item; the ORDER BY of a set operation reads the names of its first SELECT), or None."""
    query = order_query(column) if not column.table else None
    first = first_select(query) if query is not None else None
    if first is None:
        return None
    name = column.name.lower()
    return next((item for item in first.expressions if isinstance(item, exp.Alias) and item.alias.lower() == name),
                None)


def order_alias(column, query, name):
    """True for a bare ORDER BY name of ``query`` that names one of its select-list aliases (``order_item``)."""
    return order_query(column) is query and column.name.lower() == name and order_item(column) is not None


def relation_name(relation):
    """The name that qualifies the columns of a relation (lower case): its alias, else a table's own name, else ""."""
    if relation is None:
        return ""
    if isinstance(relation, exp.Table) and not isinstance(relation.this, exp.Func):
        return (relation.alias_or_name or "").lower()
    alias = relation.args.get("alias") if isinstance(relation, exp.Expr) else None
    return (alias.name or "").lower() if isinstance(alias, exp.TableAlias) else ""


def delete_target(node):
    """The target table of a DELETE: ``this``, or the first of ``tables`` when the T-SQL has no FROM keyword
    (``DELETE order_lines WHERE ..``: SQLGlot keeps the table there and sets ``this`` to False)."""
    target = node.this
    if isinstance(target, exp.Expression):
        return target
    tables = node.args.get("tables") or []
    return tables[0] if tables and isinstance(tables[0], exp.Expression) else None


def made_dual(relation):
    return isinstance(relation, exp.Table) and bool(relation.meta_get("tsql_raw")) and relation.name.upper() == "DUAL"


def relations(holder):
    """The relations of one query: the FROM relation and every JOIN / APPLY relation (of an UPDATE and a DELETE also
    the joins that hang on its FROM table), the target of an UPDATE or DELETE when its FROM does not name it, the
    target and the USING source of a MERGE. DUAL (``made_dual``) is none of them."""
    if isinstance(holder, exp.Merge):
        return [src for src in (holder.this, holder.args.get("using")) if src is not None]
    out = []
    first = holder.args.get("from_")
    first = first.this if first is not None else None
    if made_dual(first):
        first = None
    if isinstance(holder, exp.Delete):
        first = delete_target(holder)
    if first is not None:
        out.append(first)
        if not isinstance(holder, exp.Select):
            out += [j.this for j in first.args.get("joins") or () if j.this is not None]
    out += [j.this for j in holder.args.get("joins") or () if j.this is not None]
    if isinstance(holder, exp.Update) and isinstance(holder.this, exp.Table) \
            and not holder.this.meta_get("tsql_target_alias"):
        target = relation_name(holder.this)
        if not any(relation_name(r) == target for r in out):
            out.append(holder.this)
    return out


def lookup(holder, qualifier, name, rc, depth=0):
    """The binding of ``qualifier.name`` (or the bare ``name``) among the relations of one query: a Binding, None
    (unknown: the relation of the qualifier does not show the name or its outputs are unknown; a bare name that an
    unknown relation may hold or that two relations hold), or ``MISSING`` (no relation of this query has it)."""
    if qualifier:
        for relation in relations(holder):
            if _has_name(relation, qualifier):
                found = output(relation, name, rc, depth)
                return None if found is MISSING else found
        return MISSING
    return _shown_by(relations(holder), name, rc, depth)


def _has_name(relation, qualifier):
    return relation_name(relation) == qualifier or (
        isinstance(relation, exp.Table) and (relation.name or "").lower() == qualifier
        and not isinstance(relation.this, exp.Func))


def _shown_by(shown, name, rc, depth):
    held, unknown = [], False
    for relation in shown:
        found = output(relation, name, rc, depth)
        if found is None:
            unknown = True
        elif found is not MISSING:
            held.append(found)
    if len(held) == 1:
        return held[0]
    if held or unknown:
        return None
    return MISSING


def output(relation, name, rc, depth=0):
    """The binding of the output ``name`` of one relation: a Binding, ``MISSING`` (the relation does not show the
    name) or None (its outputs are unknown)."""
    kind, source, columns, recursive, info = describe(relation, rc)
    if kind == "catalogue":
        return Binding("catalogue", key=tuple(info.key) + (name,), scope=relation, name=name) \
            if name in info.columns else MISSING
    if kind not in RELATION_KINDS:
        return None
    names = item_names(kind, source, columns)
    if names is None:
        return None
    if name in names:
        return Binding(kind, source=source, index=names.index(name), scope=relation, name=name, columns=columns,
                       recursive=recursive)
    if None not in names:
        return MISSING
    if depth >= STAR_DEPTH:
        return None
    inner = behind_stars(first_select(source), name, rc, depth + 1)
    if inner is None or inner is MISSING:
        return inner
    return Binding(kind, source=source, index=None, scope=relation, name=name, columns=columns, recursive=recursive)


def behind_stars(select, name, rc, depth=1):
    """The binding of the output ``name`` among the relations that the ``*`` items of ``select`` show (``lookup``)."""
    names = [(item.table or "").lower() if isinstance(item, exp.Column) else "" for item in select.expressions
             if is_star(item)]
    return _shown_by([relation for relation in relations(select) if any(
        not qualifier or _has_name(relation, qualifier) for qualifier in names)], name, rc, depth)


def through_star(binding, rc):
    """The binding of the output of ``binding`` (a derived binding without an index) in the relation that a ``*`` of
    the first branch shows, or None."""
    first = first_select(binding.source) if binding.kind == "derived" else None
    found = behind_stars(first, binding.name, rc) if first is not None else None
    return None if found is MISSING else found


def origin_behind_stars(binding, rc):
    for _ in range(STAR_DEPTH):
        origin = binding.origin if binding is not None else None
        if origin is None or origin.kind != "derived" or origin.index is not None:
            return origin
        binding = through_star(origin, rc)
    return None


def item_at(row, index, head):
    """The item of the select list ``row`` for the output at ``index`` of ``head`` (the first select list of the same
    query, or its column list): counted from the end when a ``*`` stands before it, None when it cannot be told."""
    if row is head:
        return row[index]
    if not any(is_star(item) for item in [*head[:index], *row[:index + 1]]):
        return row[index] if index < len(row) else None
    back = index - len(head)
    if -back <= len(row) and not any(is_star(item) for item in [*head[back:], *row[back:]]):
        return row[back]
    return None


def items_at(row, index, head):
    """The items of the select list ``row`` that can give the output at ``index`` of ``head`` (``item_at``): the one
    item, or the items from the first ``*`` of the row to its last one when a ``*`` hides the place."""
    item = item_at(row, index, head)
    if item is not None:
        return [item]
    stars = [at for at, item in enumerate(row) if is_star(item)]
    if any(is_star(item) for item in head):
        return row
    return row[stars[0]:stars[-1] + 1] if stars else []


def _output_items(binding, rc):
    if binding.kind == "values":
        rows = [row.expressions for row in binding.source.expressions if isinstance(row, exp.Tuple)]
    elif binding.kind != "derived":
        return []
    elif binding.index is None:
        return [found for found in (through_star(binding, rc),) if found is not None]
    else:
        rows = [leaf.expressions for leaf in set_leaves(binding.source) if isinstance(leaf, exp.Select)]
    head = binding.columns or rows[0]
    return [item for item in (item_at(row, binding.index, head) for row in rows) if item is not None]


def _star_items(star, rc):
    qualifier = (star.table or "").lower() if isinstance(star, exp.Column) else ""
    out = []
    for relation in relations(star.parent):
        if qualifier and relation_name(relation) != qualifier:
            continue
        kind, source, _, _, info = describe(relation, rc)
        if kind == "catalogue":
            out += [Binding("catalogue", key=tuple(info.key) + (name,), name=name) for name in info.columns]
        elif kind == "derived":
            out += [item for leaf in set_leaves(source) if isinstance(leaf, exp.Select) for item in leaf.expressions]
        elif kind == "values":
            out += [cell for row in source.expressions if isinstance(row, exp.Tuple) for cell in row.expressions]
    return out


def shown_columns(node, rc):
    """The catalogue keys of the columns whose unchanged value ``node`` (a column reference or a ``*`` item) shows:
    a catalogue column, also through the items of derived tables, CTEs, APPLY queries and VALUES that are bare columns
    (every branch of a set operation), and through the item that a bare ORDER BY name names."""
    out, seen, stack = [], set(), [node]
    while stack:
        found = stack.pop()
        while isinstance(found, (exp.Alias, exp.Paren)):
            found = found.this
        if isinstance(found, exp.Column) and not is_star(found):
            item = order_item(found)
            if item is not None:
                stack.append(item)
                continue
            found = resolve(found, rc)
            found = found.origin if found is not None else None
        mark = (id(found.source), found.index, found.name, found.key) if isinstance(found, Binding) else id(found)
        if found is None or mark in seen:
            continue
        seen.add(mark)
        if isinstance(found, Binding):
            if found.kind == "catalogue":
                out.append(tuple(found.key))
            else:
                stack.extend(_output_items(found, rc))
        elif is_star(found) and isinstance(found.parent, exp.Select):
            stack.extend(_star_items(found, rc))
    return out


def describe(relation, rc):
    """(kind, source, columns, recursive, info) of one relation: kind "catalogue" (``info``, its TableInfo),
    "derived" (``source`` the query), "values" (the VALUES node), "function" (the STRING_SPLIT call) or "unknown"
    (a table that the catalogue does not hold, another table function, a PIVOT / UNPIVOT, a relation of another
    class); ``columns`` the alias column list (lower case), else the column list of the CTE."""
    alias = relation.args.get("alias") if isinstance(relation, exp.Expr) else None
    columns = tuple(c.name.lower() for c in alias.columns) if isinstance(alias, exp.TableAlias) and alias.columns \
        else ()
    unknown = ("unknown", None, columns, False, None)
    if not isinstance(relation, exp.Expr) or relation.args.get("pivots"):
        return unknown
    inner = relation.this if isinstance(relation, (exp.Lateral, exp.Subquery)) else relation
    while isinstance(inner, (exp.Subquery, exp.Paren)) and not inner.alias:
        inner = inner.this
    if isinstance(inner, exp.Values):
        return ("values", inner, columns, False, None)
    if isinstance(inner, (exp.Select, exp.SetOperation)):
        return ("derived", inner, columns, False, None)
    call = inner.this if isinstance(inner, exp.Table) and isinstance(inner.this, exp.Func) else inner
    if isinstance(call, exp.Anonymous) and (call.name or "").upper() in FUNCTIONS:
        return ("function", call, columns, False, None)
    if not isinstance(relation, exp.Table) or isinstance(relation.this, (exp.Func, exp.Dot)):
        return unknown
    cte = cte_of(relation)
    if cte is not None:
        cte_alias = cte.args.get("alias")
        cte_columns = tuple(c.name.lower() for c in cte_alias.columns) if isinstance(cte_alias, exp.TableAlias) \
            and cte_alias.columns else ()
        recursive = any(node is relation for node in cte.this.find_all(exp.Table))
        return ("derived", cte.this, columns or cte_columns, recursive, None)
    info = rc.table(relation) if rc is not None else None
    if info is None:
        return unknown
    return ("catalogue", None, columns, False, info)


def cte_of(table):
    """The CTE that a table reference without a database or owner part names, or None: of the nearest WITH of an
    enclosing query that shows a CTE of that name to the reference. SQL Server shows a CTE to its own body, to the
    CTEs after it and to the query; a name before its CTE is a catalogue table (``hidden_cte_names``)."""
    if table.args.get("db") or table.args.get("catalog") or not table.name:
        return None
    if isinstance(table.parent, exp.Into):
        return None
    name = table.name.lower()
    inside, node = None, table.parent
    while node is not None:
        if isinstance(node, exp.CTE):
            inside = node
        with_ = node.args.get("with_") if isinstance(node, exp.Expr) else None
        if with_ is not None:
            for cte in with_.expressions:
                if (cte.alias_or_name or "").lower() == name:
                    return None if table.meta_get("tsql_no_cte") else cte
                if cte is inside:
                    break
        node = node.parent
    return None


def hidden_cte_names(root):
    """The table references of ``root`` that have the name of a CTE that they do not see (``cte_of``): SQL Server
    reads the catalogue table of that name there."""
    names = {(cte.alias_or_name or "").lower() for cte in root.find_all(exp.CTE)}
    if not names:
        return []
    return [table for table in root.find_all(exp.Table)
            if isinstance(table.this, exp.Identifier) and not table.args.get("db") and not table.args.get("catalog")
            and not isinstance(table.parent, exp.Into) and table.name.lower() in names and cte_of(table) is None]


def item_names(kind, source, columns):
    """The output names (lower case) of a relation source in order: the column list; the items of the first SELECT
    branch of a query, None for a ``*``; STRING_SPLIT ``value`` and, with an enable_ordinal 1, ``ordinal``. None for a
    source without a list."""
    if columns:
        return list(columns)
    if kind == "function":
        return list(function_outputs(source))
    first = first_select(source) if kind == "derived" else None
    if first is None:
        return None
    return [None if is_star(item) else (item.alias_or_name or "").lower() for item in first.expressions]


def outputs(kind, source, columns):
    """The output names of ``item_names``, or None when a ``*`` of the first branch hides them."""
    names = item_names(kind, source, columns)
    return None if names is None or None in names else names


def output_names(relation, rc):
    """The output names of a derived, VALUES or STRING_SPLIT relation (a set), None when they are unknown, and an
    empty set for a relation that is not one of them."""
    kind, source, columns, _, _ = describe(relation, rc)
    if kind not in RELATION_KINDS:
        return frozenset() if kind == "catalogue" else None
    names = outputs(kind, source, columns)
    return frozenset(names) if names is not None else None


def function_outputs(call):
    """The output names of a STRING_SPLIT call: ``value``, and ``ordinal`` when its enable_ordinal argument is the
    literal 1, also in parentheses."""
    names = FUNCTIONS.get((call.name or "").upper(), ())
    if not names:
        return ()
    flag = unparen(call.expressions[2]) if len(call.expressions) > 2 else None
    ordinal = isinstance(flag, exp.Literal) and not flag.is_string and flag.name.strip("0.") != ""
    return names if ordinal else names[:1]


def joined_relations(holder):
    out = []
    stack = [(join.this, join) for join in reversed(holder.args.get("joins") or ())]
    if isinstance(holder, exp.Delete):
        stack.extend((relation, None) for relation in reversed(holder.args.get("using") or ()))
    first = holder.args.get("from_")
    if first is not None and not made_dual(first.this):
        stack.append((first.this, None))
    while stack:
        relation, join = stack.pop()
        if relation is None:
            continue
        stack.extend((inner.this, inner) for inner in reversed(relation.args.get("joins") or ()))
        if isinstance(relation, (exp.Subquery, exp.Paren)) and not relation.alias and not relation.args.get("pivots") \
                and not isinstance(relation.this, (exp.Select, exp.SetOperation)):
            stack.append((relation.this, join))
        else:
            out.append((relation, join))
    return out


def _set_nodes(query, aliased=False):
    stack = [query]
    while stack:
        node = unwrap_query(stack.pop())
        while aliased and isinstance(node, exp.Subquery) and node.this is not None:
            node = unwrap_query(node.this)
        if isinstance(node, exp.SetOperation):
            stack.append(node.expression)
            stack.append(node.this)
        yield node


def set_leaves(query, aliased=False):
    return [node for node in _set_nodes(query, aliased) if not isinstance(node, exp.SetOperation)]


def merges_rows(query):
    setops = (node for node in _set_nodes(query) if isinstance(node, exp.SetOperation))
    return any(not isinstance(node, exp.Union) or bool(node.args.get("distinct")) for node in setops)


GROUPING_FORMS = (exp.Rollup, exp.Cube, exp.GroupingSets)


def group_items(group):
    """[(expression, True for an item of ROLLUP, CUBE or GROUPING SETS)] of each GROUP BY item in its order, without
    its parentheses. SQLGlot keeps ``ROLLUP (a, b)`` as an expression of the group and ``a, b WITH ROLLUP`` as an
    argument beside the expressions."""
    forms = [form for key in ("rollup", "cube", "grouping_sets") for form in group.args.get(key) or ()]
    out, stack = [], [(node, bool(forms)) for node in reversed([*group.expressions, *forms])]
    while stack:
        node, total = stack.pop()
        if isinstance(node, (exp.Tuple, *GROUPING_FORMS)):
            stack.extend((child, total or not isinstance(node, exp.Tuple)) for child in reversed(node.expressions))
        elif isinstance(node, exp.Paren):
            stack.append((node.this, total))
        elif isinstance(node, exp.Expression):
            out.append((node, total))
    return out


def wrapped_set(query):
    source = query.args.get("from_") if query.meta_get(SET_WRAPPER) else None
    return source.this.this if source is not None and isinstance(source.this, exp.Subquery) else query


def first_select(query):
    """The first (left-most) SELECT branch of a query, or None."""
    while isinstance(query, (exp.Subquery, exp.Paren)) or isinstance(query, exp.SetOperation):
        query = query.this
    return query if isinstance(query, exp.Select) else None
