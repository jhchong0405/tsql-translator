import re

from sqlglot import exp

from . import tsql_binding
from .tsql_base import TEXT_TYPES, active_context, build_type, is_star, number_literal, str_literal, unwrap_query
from .tsql_base import owner_type as tsql_type
from .tsql_binding import cte_of, first_select, set_leaves
from .tsql_nodes import _ref, null_constant
from .tsql_types import SPLIT_TYPES, _precedence_type, split_output_type, values_type


def _output_name(item):
    """The output column name of a select item (its alias, or the name of a bare column), else None."""
    if isinstance(item, exp.Alias):
        return item.alias or None
    if isinstance(item, exp.Column) and not isinstance(item.this, exp.Star):
        return item.name or None
    return None


_leftmost_select = first_select


# -- text kinds and the case-insensitive fold ---------------------------------------------------------------------

def _kind(node):
    """"text", "other" (a known type that is not text), "null" or "unknown" for one operand."""
    while isinstance(node, (exp.Paren, exp.Collate)) and tsql_type(node) is None:
        node = node.this  # a COLLATE key is text when its value is (T05 runs before T06 drops the COLLATE)
    if isinstance(node, exp.Null):
        return "null"
    if str_literal(node):
        return "text"
    if number_literal(node) or isinstance(node, exp.Boolean):
        return "other"
    dtype = tsql_type(node)
    if dtype is None:
        return "unknown"
    return "text" if dtype.this in TEXT_TYPES else "other"


PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def quoted_names(node):
    """``node`` with quotes around each name in it that is not a plain word: a name of the user in a reference that a
    rule makes never reaches the SQL without quotes, also where the rename pass copies its spelling."""
    for ident in node.find_all(exp.Identifier):
        if not PLAIN_NAME.fullmatch(ident.name):
            ident.set("quoted", True)
    return node


def _select_sources(select):
    return [relation for relation, _ in tsql_binding.joined_relations(select)]


# -- T05: ``*`` of a select that merges rows, and window PARTITION BY ------------------------------------------------

_cte_query = cte_of


def _renamed(columns, alias):
    """Columns of a derived table or CTE with a column list (``x (a, b)``): the list names them in order. None without
    a list when a column has no name."""
    names = [c.name for c in (alias.columns if alias is not None else ()) or ()]
    if not names:
        return None if columns is None or any(name is None for name, _, _ in columns) else columns
    if columns is None or len(names) != len(columns):
        return None
    return [(name, dtype, None) for name, (_, dtype, _) in zip(names, columns)]


def _output_branches(query):
    """The select of every branch of a set operation (the query itself when it is a select), left first, None for a
    branch that is not a select."""
    return [leaf if isinstance(leaf, exp.Select) else None for leaf in set_leaves(query, aliased=True)]


def _query_columns(query, rc, seen=None):
    """[(name or None, T-SQL type or None, catalogue key or None)] of the output columns of a query (its left-most
    select, ``*`` expanded from its sources; a set-operation column has the union type of its branches, also behind a
    ``*``; the branches are walked without recursion: ``_output_branches``), or None when a column is unknown. A reader
    of the names takes them from ``_renamed``, which knows the column list.
    ``seen``: the answer of each query of one pass by its identity; a query that reads itself is unknown."""
    seen = {} if seen is None else seen
    if id(query) not in seen:
        seen[id(query)] = None
        seen[id(query)] = _union_columns(query, rc, seen)
    return seen[id(query)]


def _union_columns(query, rc, seen):
    rows = [_branch_columns(select, rc, seen) if select is not None else None for select in _output_branches(query)]
    first = rows[0]
    if first is None:
        return None
    if len(rows) == 1:
        return [(name, dtype, key) for name, _, dtype, key in first]
    if any(row is None or len(row) != len(first) for row in rows):
        return [(name, None, key) for name, _, _, key in first]
    vtypes = {id(value): dtype for row in rows for _, value, dtype, _ in row}
    return [(name, _precedence_type([row[i][1] for row in rows], True, vtypes), key)
            for i, (name, _, _, key) in enumerate(first)]


def _branch_columns(select, rc, seen):
    """[(output name or None, value, T-SQL type or None, catalogue key or None)] of the select list of one branch,
    with a column for each output of a ``*``, or None when the columns of a ``*`` are unknown."""
    out = []
    for item in select.expressions:
        if not is_star(item):
            out.append((_output_name(item), item.unalias(), tsql_type(item.unalias()), None))
            continue
        columns = _star_columns(item, select, rc, seen)
        if columns is None:
            return None
        out.extend((name, exp.column(name), dtype, key) for _, name, dtype, key in columns)
    return out


def _values_output(values, alias):
    """[(name, T-SQL type or None, None)] of a VALUES list whose column names ``alias`` gives (``(VALUES ..) v (a,
    b)``), the type of each column over its rows from the one owner of the VALUES type, or None."""
    names = [c.name for c in (alias.columns if alias is not None else ()) or ()]
    rows = values.expressions
    if not names or not rows or any(not isinstance(r, exp.Tuple) or len(r.expressions) != len(names) for r in rows):
        return None
    out = []
    for i, name in enumerate(names):
        dtype = values_type([r.expressions[i] for r in rows], written=True)
        out.append((name, dtype.copy() if dtype is not None else None, None))
    return out


def _values_columns(values):
    return _values_output(values, values.args.get("alias"))


SPLIT_FUNCTIONS = frozenset({"STRING_SPLIT", "REGEXP_SPLIT_TO_TABLE"})


def _function_call(source):
    """The table function call of a FROM or APPLY source (``STRING_SPLIT(..) s``, ``CROSS APPLY STRING_SPLIT(..)
    s``), else None."""
    inner = source.this if isinstance(source, (exp.Table, exp.Lateral)) else None
    return inner if isinstance(inner, exp.Func) else None


def _split_columns(call, alias):
    """The columns of STRING_SPLIT (also S22's PostgreSQL REGEXP_SPLIT_TO_TABLE .. AS t(value [, ordinal])) with the
    types of the one owner of the STRING_SPLIT outputs;
    S22 keeps them on the REGEXP_SPLIT_TO_TABLE that it writes (``tsql_types.SPLIT_TYPES``). An output whose type the
    owner does not know (a string of no declared length) has no type; None for another function (its columns are
    unknown)."""
    name = (call.name or "").upper() if isinstance(call, exp.Anonymous) else ""
    if name not in SPLIT_FUNCTIONS or not call.expressions:
        return None
    names = [c.name for c in (alias.columns if alias is not None else ()) or ()]
    if not names:
        names = list(tsql_binding.function_outputs(call)) or ["value"]
    if name == "STRING_SPLIT":
        types = [split_output_type(call, names, n) for n in names]
    else:
        kept = list(call.meta_get(SPLIT_TYPES) or ())
        types = [exp.DataType.build(kept[i], dialect="tsql") if i < len(kept) and kept[i] else None
                 for i in range(len(names))]
    return [(n, t.copy() if t is not None else None, None) for n, t in zip(names, types)]


UNPIVOT_NAME_TYPE = "nvarchar(128)"  # the name column of an UNPIVOT result is sysname on SQL Server


def _pivot_output(pivot, base):
    """[(name, T-SQL type or None, catalogue key or None)] of a PIVOT / UNPIVOT result over the source columns
    ``base``, in the order of SQL Server's ``*``: UNPIVOT the source columns that the IN list does not name, then the
    value column, then the name column; PIVOT the source columns that are neither the FOR column nor an argument of the
    aggregate, then one column per IN value. None when it is not known. Also after Q18 / Q19 (``IN ('PAID' AS PAID)``,
    ``IN (price AS 'price')``)."""
    fields = pivot.args.get("fields") or []
    if base is None or len(fields) != 1 or not isinstance(fields[0], exp.In) or len(pivot.expressions) != 1:
        return None
    in_ = fields[0]
    entries = list(in_.expressions)
    if pivot.args.get("unpivot"):
        listed = {(e.this if isinstance(e, exp.PivotAlias) else e).name.lower() for e in entries}
        value_type = next((t for n, t, _ in base if n.lower() in listed and t is not None), None)
        others = [c for c in base if c[0].lower() not in listed]
        value = pivot.expressions[0]
        return others + [(value.name, value_type.copy() if value_type is not None else None, None),
                         (in_.this.name, exp.DataType.build(UNPIVOT_NAME_TYPE, dialect="tsql"), None)]
    aggregate = pivot.expressions[0]
    used = {c.name.lower() for c in aggregate.find_all(exp.Column)} | {in_.this.name.lower()}
    others = [c for c in base if c[0].lower() not in used]
    cell = tsql_type(aggregate)
    if cell is None and isinstance(aggregate, (exp.Min, exp.Max)) and isinstance(aggregate.this, exp.Column):
        cell = next((t for n, t, _ in base if n.lower() == aggregate.this.name.lower()), None)
    if cell is None and isinstance(aggregate, exp.Count):
        cell = exp.DataType.build("int", dialect="tsql")
    names = []
    for entry in entries:
        alias = entry.args.get("alias") if isinstance(entry, exp.PivotAlias) else None
        name = alias.name if alias is not None else entry.name
        if not name:
            return None
        names.append(name)
    return others + [(n, cell.copy() if cell is not None else None, None) for n in names]


def _source_name(source):
    """The name that qualifies the columns of a FROM, JOIN or APPLY source: the alias of its PIVOT / UNPIVOT when it
    has one (SQL Server does not bind ``t.col`` to the source under the clause: Msg 4104; Oracle: ORA-00904), else its
    own alias or name. None when it has none."""
    pivots = source.args.get("pivots") if isinstance(source, (exp.Table, exp.Subquery)) else None
    if pivots:
        alias = pivots[-1].args.get("alias")
        return (alias.name or None) if alias is not None else None
    return source.alias_or_name or None


def _base_output(source, rc, seen=None):
    """[(name, T-SQL type or None, catalogue key or None)] of a source without its PIVOT / UNPIVOT, or None."""
    if isinstance(source, exp.Table):
        call = _function_call(source)
        if call is not None:
            return _split_columns(call, source.args.get("alias"))
        cte = cte_of(source)
        if cte is not None:
            return _renamed(_query_columns(cte.this, rc, seen), cte.args.get("alias"))
        info = rc.table(source)
        if info is None or not info.columns:
            return None
        return [(c.name, build_type(c.tsql) if c.tsql else None, info.key + (c.name.lower(),))
                for c in info.columns.values()]
    if isinstance(source, exp.Subquery):
        if isinstance(source.this, exp.Values):
            return _values_output(source.this, source.args.get("alias"))
        return _renamed(_query_columns(source.this, rc, seen), source.args.get("alias"))
    if isinstance(source, exp.Lateral):
        call = _function_call(source)
        if call is not None:
            return _split_columns(call, source.args.get("alias"))
        query = source.this.this if isinstance(source.this, exp.Subquery) else source.this
        if isinstance(query, exp.Values):
            return _values_output(query, source.args.get("alias"))
        if isinstance(query, exp.Query):
            # CROSS / OUTER APPLY (SELECT ..) x [(a, ..)]: the columns of the applied query
            return _renamed(_query_columns(query, rc, seen), source.args.get("alias"))
        return None
    if isinstance(source, exp.Values):
        return _values_columns(source)
    return None


def _source_output(source, rc, seen=None):
    """[(name, T-SQL type or None, catalogue key or None)] of the columns that a FROM, JOIN or APPLY source shows to
    its select, in the order of ``*`` (a catalogue table, a CTE, a derived table, an APPLY query, a VALUES list,
    STRING_SPLIT; a PIVOT / UNPIVOT that Oracle keeps on its source shows the columns of its result:
    ``_pivot_output``), or None when they are unknown (no catalogue, another table function)."""
    pivots = source.args.get("pivots") if isinstance(source, (exp.Table, exp.Subquery)) else None
    base = _base_output(source, rc, seen)
    if not pivots:
        return base
    if len(pivots) != 1:
        return None
    return _pivot_output(pivots[0], base)


def _star_columns(item, select, rc, seen=None):
    """``_star_sources`` without the sources."""
    columns = _star_sources(item, select, rc, seen)
    return None if columns is None else [column[:4] for column in columns]


def _star_sources(item, select, rc, seen=None):
    """[(qualifier, name, T-SQL type, catalogue key, source)] that ``*`` / ``t.*`` of ``select`` stands for, in the
    order SQL Server shows them (FROM, then each JOIN; the catalogue column order; ``_source_output``), with the FROM or
    JOIN source of each, or None when the columns of a source are unknown (no catalogue, a table function other than
    STRING_SPLIT)."""
    qualifier = item.table if isinstance(item, exp.Column) else None
    out = []
    for source in _select_sources(select):
        name = _source_name(source)
        if qualifier and (name or "").lower() != qualifier.lower():
            continue
        columns = _source_output(source, rc, seen)
        if columns is None:
            return None
        out.extend((name, n, t, k, source) for n, t, k in columns)
    return out or None


def _function_source(item, select):
    """The table function (``STRING_SPLIT(..)``, ``OPENJSON(..)``, ``CROSS APPLY fn(x)``) among the sources that
    ``*`` / ``t.*`` of ``select`` covers, else None: its columns are not in the catalogue."""
    qualifier = item.table if isinstance(item, exp.Column) else None
    for source in _select_sources(select):
        if qualifier and (source.alias_or_name or "").lower() != qualifier.lower():
            continue
        inner = source.this if isinstance(source, exp.Lateral) else source
        if isinstance(inner, exp.Table) and isinstance(inner.this, exp.Func):
            return source
        if isinstance(inner, exp.Func):
            return source
    return None


STAR_FUNCTION = ("* of a table function in a DISTINCT, UNION, EXCEPT, INTERSECT or IN select (SQL Server merges "
                 "text values that differ only in case or trailing blanks there, and the columns of the function are "
                 "unknown): name the columns instead of *")
STAR_UNKNOWN = ("* of a source without known output columns in a DISTINCT, UNION, EXCEPT, INTERSECT or IN select (SQL "
                "Server merges text values that differ only in case or trailing blanks there): name the columns "
                "instead of *")


def _merges_rows(select):
    """True when the rows of ``select`` are merged as SQL Server merges text: DISTINCT, a branch of a UNION, EXCEPT
    or INTERSECT, or the projection of an IN / ANY / ALL subquery (T02 folds it there)."""
    if select.args.get("distinct") is not None and select.args.get("group") is None:
        return True
    node = select
    while isinstance(node.parent, (exp.SetOperation, exp.Subquery)):
        parent = node.parent
        if isinstance(parent, exp.Subquery) and parent.alias:
            break
        if isinstance(parent, (exp.Except, exp.Intersect)) or (isinstance(parent, exp.Union)
                                                                and parent.args.get("distinct")):
            return True
        node = parent
    if isinstance(node.parent, exp.Subquery):
        node = node.parent
    return isinstance(node.parent, (exp.In, exp.Any, exp.All))


def expand_star(item, select, rc, late, seen=None):
    columns = _star_columns(item, select, rc, seen)
    if columns is None:
        return None
    qualify = len(_select_sources(select)) > 1 or isinstance(item, exp.Column)
    out = []
    for qualifier, name, dtype, key in columns:
        ref = quoted_names(_ref(name, qualifier if qualify else None, dtype, late=late))
        if key:
            ref.meta["tsql_col"] = key
        out.append(ref)
    return out


# -- T03 ORDER BY --------------------------------------------------------------------------------------------------

def _expand_set_stars(setop, rc):
    """The ``*`` / ``t.*`` items of every branch of a set operation with ORDER BY are written out
    (``_star_columns``), when the columns of every such branch are known: Oracle binds an ORDER BY name of a set
    operation to the select list of its first branch and does not see the columns of ``*`` there (ORA-00904, also as
    native SQL), and the T03 wrapper below needs the column names."""
    leaves = [first_select(leaf) for leaf in set_leaves(setop)]
    if any(leaf is None for leaf in leaves) or not any(is_star(i) for leaf in leaves for i in leaf.expressions):
        return
    plans = []
    for leaf in leaves:
        items = []
        for item in leaf.expressions:
            if not is_star(item):
                items.append(item)
                continue
            refs = expand_star(item, leaf, rc, late=True)
            if refs is None:
                return
            items.extend(refs)
        plans.append((leaf, items))
    for leaf, items in plans:
        leaf.set("expressions", items)


def _source_output_items(binding):
    """The items of the output of a relation binding in every branch and row (``derived_outputs``), or None when they
    are unknown (an output behind a ``*``, a branch that is no SELECT or VALUES, a STRING_SPLIT output)."""
    if binding.kind not in ("derived", "values") or binding.index is None:
        return None
    holder = binding.source.parent if isinstance(binding.source.parent, exp.CTE) else binding.scope
    if holder is None:
        return None
    _, rows, complete = derived_outputs(holder)
    return _items_at(rows, binding.index, binding.columns) if rows and complete else None


# -- X06, X15, X24: values written to columns ---------------------------------------------------------------------

def _table_info(table, rc):
    if isinstance(table, exp.Schema):
        table = table.this
    return rc.table(table) if isinstance(table, exp.Table) else None


def _skip_value(value):
    return isinstance(value, (exp.Null, exp.Var))


def _slot_key(column):
    """The identity of an assignment target column (``ColumnInfo``) in the slot marks: its table key and its name."""
    return tuple(column.table or ()) + (column.name.lower(),)


def _slot_value(node, key, root, depth):
    if any(key in (n.meta_get("tsql_slot") or ()) for n in node.walk()):
        return True
    if node.meta_get("tsql_slot") is not None:
        return False
    while isinstance(node, exp.Paren):
        node = node.this
    if null_constant(node) or _skip_value(node):
        return True
    if depth > 4:
        return False
    if isinstance(node, exp.Column) and not isinstance(node.this, exp.Star):
        if node.name.lower() == key[-1] and not isinstance(root, exp.Insert) \
                and node.find_ancestor(exp.Select) is None and _target_column(node, root):
            return True
        items = _derived_items(node, root)
        return bool(items) and all(_slot_value(i, key, root, depth + 1) for i in items)
    if isinstance(node, (exp.Min, exp.Max)):
        arg = node.this
        while isinstance(arg, (exp.Paren, exp.Collate)):
            arg = arg.this
        if not isinstance(arg, exp.Column) or isinstance(arg.this, exp.Star) or not arg.table:
            return False
        items = _derived_items(arg, root)
        return bool(items) and all(_slot_value(i, key, root, depth + 1) for i in items)
    if isinstance(node, exp.Case):
        ifs = node.args.get("ifs") or []
        default = node.args.get("default")
        return bool(ifs) and all(_slot_value(i.args.get("true"), key, root, depth + 1) for i in ifs) and (
            default is None or _slot_value(default, key, root, depth + 1))
    return False


def _target_column(column, root):
    """True when ``column`` names the write target itself (no table, or the target's name or alias)."""
    if not column.table:
        return True
    target = root.this.this if isinstance(root.this, exp.Schema) else root.this
    return isinstance(target, exp.Table) and column.table.lower() in {
        (target.alias_or_name or "").lower(), (target.name or "").lower()}


def _derived_source(column, root):
    """The derived relation that ``column`` reads on the tree ``root``, else, for a qualified name that no
    query of its scope chain has a relation of, the first derived table of that alias in the statement (a value that
    a rule moved out of its query), or None."""
    found, binding = tsql_binding.locate(column, active_context(), keys=False)
    origin = binding.origin if binding is not None else None
    if origin is not None and origin.kind in ("derived", "values"):
        return origin.scope
    if found or not column.table:
        return None
    name = column.table.lower()
    return next((s for s in root.find_all(exp.Subquery) if (s.alias_or_name or "").lower() == name), None)


def derived_outputs(table):
    """The output of the derived source ``table`` (a derived table, a VALUES table or a CTE): (names, rows, complete).
    ``names``: the output names in lower case (the alias column list, else the item names of the left-most branch);
    ``rows``: the select-list items of every SELECT branch and the values of every VALUES row, from left to right
    (with an explicit stack: a chain of 1,000 branches); ``complete``: False when a branch is neither. The one reader
    of the output names and items of a derived source for the coverage check (``_derived_items``) and the volatile
    owner."""
    alias = table.args.get("alias")
    rows, complete = [], True
    stack = [table if isinstance(table, exp.Values) else table.this]
    while stack:
        node = unwrap_query(stack.pop())
        if isinstance(node, exp.SetOperation):
            stack.extend((node.expression, node.this))
        elif isinstance(node, exp.Values):
            rows.extend(list(row.expressions) for row in node.expressions if isinstance(row, exp.Tuple))
        elif isinstance(node, exp.Select):
            rows.append(list(node.expressions))
        else:
            complete = False
    if alias is not None and alias.columns:
        names = [c.name.lower() for c in alias.columns]
    else:
        names = [(item.alias_or_name or "").lower() for item in rows[0]] if rows else []
    return names, rows, complete


def _derived_items(column, root):
    """The items of every branch of the derived table that ``column`` reads (by its output name in the left-most
    branch, or by its position in the alias column list), or None (a base table, an unknown source).
    GD: the derived table is the source that the column sees (``_derived_source``), not the first subquery of that
    alias in the statement. The names and items come from ``derived_outputs``. A bare name
    reads the derived table that the resolver binds it to (the output slots of the unaliased wrapper of Q05 lead to
    the decided items of the branch); the same-name rule of the column itself stays out of an INSERT source."""
    sub = _derived_source(column, root)
    if not isinstance(sub, exp.Subquery):
        return None
    names, rows, complete = derived_outputs(sub)
    if not rows or not complete or column.name.lower() not in names:
        return None
    alias = sub.args.get("alias")
    return _items_at(rows, names.index(column.name.lower()), alias.columns if alias is not None else ())


def _items_at(rows, index, columns):
    items = [tsql_binding.item_at(row, index, columns or rows[0]) for row in rows]
    return None if None in items else [item.unalias() for item in items]
