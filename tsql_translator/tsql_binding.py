"""Column bindings of the T-SQL translator.

A ``Binding`` is the source of one column reference. Its kinds (``KINDS``):

* "catalogue": a catalogue column (``key``, the catalogue key of the column: the ``meta["tsql_col"]`` that
  ``tsql._column_keys`` decides at P7);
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
made). The readers: ``tsql_expr.derived_column_type`` (the T-SQL type of a derived column), the volatile lineage of
``tsql_expr`` (a random output, transitive over the bindings of its items), the coverage check of the assignment
targets (``tsql_expr._derived_source`` asks ``locate`` on the final tree), ``tsql._relations`` (the outputs of the
derived relations, ``output_names``) and ``tsql_query._source_output`` (the STRING_SPLIT outputs, ``FUNCTIONS``).

A leaf module: it imports SQLGlot only, so tsql.py, tsql_query.py and tsql_expr.py can all import it. The catalogue
comes from ``rc.table`` (the table key of P7, ``meta["tsql_table"]``).
"""

from dataclasses import dataclass

from sqlglot import exp

KINDS = ("catalogue", "derived", "outer", "values", "function")
RELATION_KINDS = ("derived", "values", "function")
HOLDERS = (exp.Select, exp.Update, exp.Delete, exp.Insert, exp.Merge)
FUNCTIONS = {"STRING_SPLIT": ("value", "ordinal")}
MEMO = "tsql_binding"
MISSING = "missing"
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
    binding (the enclosing query of an "outer" binding); ``type`` is reserved for a source whose type the resolver
    knows (none yet: ``tsql_expr`` types the outputs)."""
    kind: str
    key: tuple = None
    source: object = None
    index: int = None
    scope: object = None
    type: object = None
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


def record(column, binding, rc):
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
    return record(column, resolve(column, rc), rc)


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
    name = column.name.lower()
    qualifier = (column.table or "").lower()
    own = None
    node = column.parent
    while node is not None:
        if is_holder(node):
            if own is None:
                own = node
                if not qualifier and order_alias(column, node, name):
                    return True, None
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


def order_alias(column, select, name):
    """True for a bare ORDER BY name of ``select`` that names one of its select-list aliases (N02): SQL Server binds
    it to the item."""
    ordered = column.parent
    if not isinstance(ordered, exp.Ordered) or ordered.this is not column or not isinstance(select, exp.Select):
        return False
    order = ordered.parent
    if not isinstance(order, exp.Order) or order.parent is not select:
        return False
    return any(isinstance(item, exp.Alias) and item.alias.lower() == name for item in select.expressions)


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


def relations(holder):
    """The relations of one query: the FROM relation and every JOIN / APPLY relation (of an UPDATE and a DELETE also
    the joins that hang on its FROM table), the target of an UPDATE or DELETE when its FROM does not name it, the
    target and the USING source of a MERGE."""
    if isinstance(holder, exp.Merge):
        return [src for src in (holder.this, holder.args.get("using")) if src is not None]
    out = []
    first = holder.args.get("from_")
    first = first.this if first is not None else None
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
            if relation_name(relation) == qualifier or (
                    isinstance(relation, exp.Table) and (relation.name or "").lower() == qualifier
                    and not isinstance(relation.this, exp.Func)):
                found = output(relation, name, rc, depth)
                return None if found is MISSING else found
        return MISSING
    held, unknown = [], False
    for relation in relations(holder):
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
    names = outputs(kind, source, columns)
    if names is not None and name in names:
        return Binding(kind, source=source, index=names.index(name), scope=relation, name=name, columns=columns,
                       recursive=recursive)
    if kind != "derived" or columns:
        return MISSING if names is not None else None
    first = first_select(source)
    if first is None:
        return None
    star = next((item for item in first.expressions if is_star(item)), None)
    if star is None:
        return MISSING if names is not None else None
    if depth >= STAR_DEPTH:
        return None
    inner = lookup(first, (star.table or "").lower() if isinstance(star, exp.Column) else "", name, rc, depth + 1)
    if inner is None or inner is MISSING:
        return inner
    return Binding(kind, source=source, index=None, scope=relation, name=name, columns=columns, recursive=recursive)


def through_star(binding, rc):
    """The binding of the output of ``binding`` (a derived binding without an index) in the relation that the ``*``
    of the first branch shows, or None."""
    first = first_select(binding.source) if binding.kind == "derived" else None
    star = next((item for item in first.expressions if is_star(item)), None) if first is not None else None
    if star is None:
        return None
    found = lookup(first, (star.table or "").lower() if isinstance(star, exp.Column) else "", binding.name, rc, 1)
    return None if found is MISSING else found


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
    """The CTE that a table reference without a database or owner part names (the nearest WITH of an enclosing
    query that defines that name: SQL Server reads the CTE there, not a catalogue table of that name), or None."""
    if table.args.get("db") or table.args.get("catalog") or not table.name:
        return None
    name = table.name.lower()
    node = table.parent
    while node is not None:
        with_ = node.args.get("with_") if isinstance(node, exp.Expr) else None
        if with_ is not None:
            for cte in with_.expressions:
                if (cte.alias_or_name or "").lower() == name:
                    return cte
        node = node.parent
    return None


def outputs(kind, source, columns):
    """The output names (lower case) of a relation source in order, or None when a ``*`` of the first branch hides
    them: the column list; the item names of the first SELECT branch of a query; STRING_SPLIT ``value`` and, with
    an enable_ordinal 1, ``ordinal``."""
    if columns:
        return list(columns)
    if kind == "function":
        return list(function_outputs(source))
    if kind != "derived":
        return None
    first = first_select(source)
    if first is None or any(is_star(item) for item in first.expressions):
        return None
    return [(item.alias_or_name or "").lower() for item in first.expressions]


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
    literal 1."""
    names = FUNCTIONS.get((call.name or "").upper(), ())
    if not names:
        return ()
    flag = call.expressions[2] if len(call.expressions) > 2 else None
    ordinal = isinstance(flag, exp.Literal) and not flag.is_string and flag.name not in ("0", "")
    return names if ordinal else names[:1]


def first_select(query):
    """The first (left-most) SELECT branch of a query, or None."""
    while isinstance(query, (exp.Subquery, exp.Paren)) or isinstance(query, exp.SetOperation):
        query = query.this
    return query if isinstance(query, exp.Select) else None


def is_star(item):
    return isinstance(item, exp.Star) or (isinstance(item, exp.Column) and isinstance(item.this, exp.Star))
