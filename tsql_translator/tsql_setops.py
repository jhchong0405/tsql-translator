from sqlglot import exp

from . import tsql_changes
from .tsql_base import CASTS, build_type, is_star
from .tsql_nodes import _bare, null_constant, wrap_in_place
from .tsql_outputs import _expand_set_stars
from .tsql_types import (SetOpTypes, _kind_from, _merges_values, _same_type, _setop_problem, derived_column_type,
                         kind, set_operation_types, sql_type, values_type)

SETOP_DETAIL = ("column %d of a set operation inside another one has the type %s, and the outer set operation "
                "converts it to %s: SQL Server converts the rows at each set operation before it merges, compares or "
                "rounds them, the translation converts each row once to the type of the whole query (CAST the "
                "branches to one type)")
SEQUENCE_SETOP_DETAIL = ("NEXT VALUE FOR %s in a set operation: SQL Server raises Msg 11721 (NEXT VALUE FOR is not "
                         "allowed in a statement with UNION, INTERSECT or EXCEPT)")
SEQUENCE_DERIVED_DETAIL = ("NEXT VALUE FOR %s in the VALUES rows of a derived table: SQL Server raises Msg 11719 "
                           "(NEXT VALUE FOR is not allowed in a derived table)")
SEQUENCE_UNION_DETAIL = ("the type of NEXT VALUE FOR %s is the declared type of the sequence, which the catalogue "
                         "does not hold, and the union type of the rows of column %s depends on it: SQL Server "
                         "converts the other rows to that type (write CAST(NEXT VALUE FOR %s AS <its type>))")


def _sequence_in(rows):
    """The first NEXT VALUE FOR in the values ``rows``, or None."""
    for row in rows:
        for value in row:
            found = value if isinstance(value, exp.NextValueFor) else value.find(exp.NextValueFor)
            if found is not None:
                return found
    return None


def _sequence_name(node):
    return node.this.sql(dialect="tsql") if node.this is not None else "?"


def check_set_operation(typed, rc, written=False, skip=None):
    """Q1 and Q2 for one set-operation tree (``set_operation_types``), in reads and writes: R25 for NEXT
    VALUE FOR in a leaf (SQL Server raises Msg 11721; its type is not known either) and for an edge of
    ``_setop_problem``."""
    if not typed.edges or typed.rows is None:
        return
    found = _sequence_in(typed.rows)
    if found is not None:
        rc.refuse("R25", node=found, detail=SEQUENCE_SETOP_DETAIL % _sequence_name(found))
        return
    problem = _setop_problem(typed, written, skip)
    if problem is not None:
        index, edge, before, after = problem
        rc.refuse("R25", node=edge.node, detail=SETOP_DETAIL % (index + 1, before.sql(dialect="tsql"),
                                                                after.sql(dialect="tsql")))


SEQUENCE_TYPES = ("tinyint", "smallint", "int", "bigint", "decimal(38,0)")


def _assumed_sequence(value):
    """(NEXT VALUE FOR node, bare) of a written value whose type depends on a sequence value of an assumed type
    (``_write_function_type``: the catalogue does not hold the declared type): bare when the value is that NEXT VALUE
    FOR itself; a NEXT VALUE FOR under a CAST or CONVERT of the value does not count. None for any other value."""
    for node in value.walk():
        if not isinstance(node, exp.NextValueFor) or not node.meta_get("tsql_seq_assumed"):
            continue
        holder = node.parent
        while holder is not None and holder is not value.parent and not isinstance(holder, CASTS):
            holder = holder.parent
        if holder is None or holder is value.parent:
            return node, _bare(value) is node
    return None


def sequence_union_problem(values, vtypes, written=True):
    """The NEXT VALUE FOR of ``values`` (the rows of one column of a multi-row VALUES
    list: the only union where SQL Server allows it) when the union type of the rows depends on the declared type of
    its sequence; None otherwise. The union is typed with each possible sequence type (``SEQUENCE_TYPES``): when the
    types differ and another row is a text or converts with a loss to one of them, SQL Server's result depends on the
    type. An
    expression of a sequence value that is not an integer depends on it too."""
    found, sequence = None, {}
    for value in values:
        hit = _assumed_sequence(value)
        if hit is None:
            continue
        node, bare = hit
        if found is None:
            found = node
        sequence[id(value)] = node
        if not bare and kind(vtypes.get(id(value))) != "int":
            return node
    if found is None:
        return None
    others = [v for v in values if id(v) not in sequence and not null_constant(v)]
    if not others:
        return None
    unions = []
    for name in SEQUENCE_TYPES:
        candidate = build_type(name)
        local = {id(v): candidate if id(v) in sequence else vtypes.get(id(v)) for v in values}
        unions.append(values_type(values, written, local))
    if any(u is None for u in unions):
        return found
    if all(_same_type(u, unions[0]) for u in unions):
        return None
    for value in others:
        vtype = vtypes.get(id(value))
        vkind = _kind_from(value, vtype, written)
        if vkind == "text" or any(union_lossy(vtype, u) or _merges_values(vtype, vkind, u) for u in unions):
            return found
    return None


def x10_derived_types(root, rc):
    """Whole statement, before the node rules: ``derived_column_type`` of every column, while the tree is whole
    (a rule copies columns into new nodes; the copy keeps the answer). The D rules read the type of such a column
    from the type owner (``rc.type_of`` asks ``sql_type``, which gives ``derived_column_type``: datetime UNION ALL
    datetime2(0) is datetime2(3), time(0) UNION ALL time(3) is time(3))."""
    for column in root.find_all(exp.Column):
        derived_column_type(column)
    return None


def _recursive_body(query):
    """True for the body of a recursive CTE (it names its own CTE): SQL Server requires the same types there."""
    cte = query.parent
    if not isinstance(cte, exp.CTE):
        return False
    name = (cte.alias_or_name or "").lower()
    return any(t.name.lower() == name and not t.args.get("db") for t in query.find_all(exp.Table))


def _setop_outer(query):
    """The set operation that ``query`` is an operand of (also in parentheses), or None: then it is part of that
    tree."""
    parent = query.parent
    while isinstance(parent, (exp.Subquery, exp.Paren)) and not parent.alias:
        parent = parent.parent
    return parent if isinstance(parent, exp.SetOperation) else None


def _setop_inner(query):
    """True for a set operation that is an operand of another one, except an operand in parentheses of the body of
    a recursive CTE (that body is not typed as one union: SQL Server requires the same types there, so its anchor in
    parentheses is a tree of its own)."""
    outer = _setop_outer(query)
    if outer is None:
        return False
    if not isinstance(query.parent, (exp.Subquery, exp.Paren)):
        return True
    top = outer
    while _setop_outer(top) is not None:
        top = _setop_outer(top)
    return not _recursive_body(top)


def _values_types(values):
    """``SetOpTypes`` of a VALUES list of more than one row of one width (no records): its rows, the ``sql_type`` of
    each value and the union type of each column (SQL Server types the rows of a VALUES list at once), or None."""
    rows = [r.expressions for r in values.expressions if isinstance(r, exp.Tuple)]
    if len(rows) != len(values.expressions) or len(rows) < 2 or any(len(row) != len(rows[0]) for row in rows):
        return None
    vtypes = {id(v): sql_type(v) for row in rows for v in row}
    types = [values_type([row[i] for row in rows], vtypes=vtypes) for i in range(len(rows[0]))]
    return SetOpTypes([], [], rows, vtypes, types, ())


def _union_rows(root, rc=None):
    """[(node, ``SetOpTypes``)] of the unions of ``root`` that X29 types: each set-operation tree from its root (a set
    operation that is no operand of another one; not the body of a recursive CTE, where SQL Server requires the same
    types), typed by its owner ``set_operation_types``, and each VALUES list of more than one row that is not the
    source of an INSERT (a derived table, a MERGE USING source). With ``rc``
    the ``*`` of the branches is written out first (``tsql_outputs._expand_set_stars``), so that the union types and
    the Q1 check see every column; a typed statement whose ``*`` columns are not known is refused (R25)."""
    out = []
    for query in root.find_all(exp.SetOperation, exp.Values):
        if isinstance(query, exp.Values):
            if isinstance(query.parent, exp.Insert):
                continue
            typed = _values_types(query)
            if typed is not None:
                out.append((query, typed))
            continue
        if _setop_inner(query) or _recursive_body(query):
            continue
        typed = set_operation_types(query)
        if typed.rows is None and rc is not None and any(is_star(i) for leaf, _ in typed.leaves
                                                         if isinstance(leaf, exp.Select) for i in leaf.expressions):
            _expand_set_stars(query, rc)
            typed = set_operation_types(query)
            if typed.rows is None and rc.typed:
                rc.refuse("R25", node=query, detail=STAR_SETOP_DETAIL)
                continue
            if typed.rows is not None and _derived_query(query) and any(
                    not all(_same_type(typed.vtypes.get(id(row[i])), typed.types[i]) for row in typed.rows)
                    for i in range(len(typed.types))):
                rc.refuse("R25", node=query, detail=STAR_SETOP_DETAIL)
                continue
        if typed.rows is not None:
            out.append((query, typed))
    return out


def _derived_query(query):
    """True when the set operation ``query`` is the body of a derived table or a CTE (its output types were read
    before its ``*`` was written out)."""
    parent = query.parent
    while isinstance(parent, exp.Paren) or (isinstance(parent, exp.Subquery) and not parent.alias):
        parent = parent.parent
    return isinstance(parent, (exp.Subquery, exp.CTE))


def _wrap_value(value, build):
    """``wrap_in_place`` of a set-operation or VALUES value; a bare column of a select list keeps its output name
    (``CAST(v AS ..) AS v``), which the outer query and the column header read."""
    name = value.this.copy() if isinstance(value, exp.Column) and isinstance(value.this, exp.Identifier) \
        and isinstance(value.parent, exp.Select) and value.arg_key == "expressions" else None
    new = wrap_in_place(value, build)
    if name is not None:
        alias = exp.Alias(this=exp.Null(), alias=name)
        new.replace(alias)
        alias.set("this", new)
    return new


STAR_SETOP_DETAIL = ("a set operation with * whose columns are not known here: SQL Server converts each branch to "
                     "the union type of its columns, which the translation needs (list the columns)")


def x29_union_types(root, rc):
    """X29 (whole statement, before the node rules): the checks of the set operations and of the VALUES lists of a
    derived table or a MERGE USING source: a tree whose edges SQL Server converts apart or that holds NEXT VALUE
    FOR is refused, in reads and writes, and so is NEXT VALUE
    FOR in the rows of a VALUES list of a derived table (SQL Server Msg 11719).

    Each row value of a set operation or of a VALUES list is an edge
    of the edge pass (``tsql_edges``, contexts "edge" and "values"), which converts it to the union type of its
    column before the rules of P8 (the cast of a decimal scale or of money that the union lowers, of the datetime
    grid in a datetime2 union, of a text literal of a number, date or time union, of a bit on PostgreSQL, of a char
    value of a varchar union on PostgreSQL and of a char or nchar union on Oracle, of a date into a datetime union
    with its range guard, of a value of another family; the uniqueidentifier fold of a text literal),
    so this rule no longer selects edges: the checks here are the backstop of the casts that the edge pass wrote."""
    for query, typed in _union_rows(root, rc):
        if isinstance(query, exp.Values):
            found = _sequence_in(typed.rows)
            if found is not None:
                rc.refuse("R25", node=found, detail=SEQUENCE_DERIVED_DETAIL % _sequence_name(found))
        else:
            check_set_operation(typed, rc)
    return None


def union_lossy(vtype, union):
    """``tsql_changes.union_lossy``, for the union cast of a written row."""
    return tsql_changes.union_lossy(vtype, union)
