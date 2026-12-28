import itertools

from sqlglot import exp
from sqlglot.optimizer.annotate_types import TypeAnnotator, annotate_types
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope
from sqlglot.schema import ensure_schema

from . import tsql_binding, tsql_schema
from .tsql_assign import cte_target_column
from .tsql_base import (ARITHMETIC, CASTS, COMPARISONS, REFUSAL_VARIANTS, WARNING_VARIANTS, balanced, build_type,
                        insert_columns, is_assignment, is_parser_text_cast, is_star, node_position, set_type,
                        table_info, tsql_name, unparen)
from .tsql_batch import _detail
from .tsql_names import is_plain
from .tsql_structure import _resolve_tables, _write_targets, alias_targets
from .tsql_types import CLOCK_TYPES, TYPE_MEMO, TYPING_ENDED, derived_column_type, sql_type


def _number_nodes(root, start):
    n = start
    for node in root.walk():
        if node.meta_get("nid") is None:
            node.meta["nid"] = n
            n += 1
    return n


def _twins(nodes):
    """{nid: the first node of ``nodes`` with that nid}: the nodes of an annotated typing copy, by the number that
    ``_number_nodes`` gave the user's node before the copy."""
    by_nid = {}
    for node in nodes:
        nid = node.meta_get("nid")
        if nid is not None and nid not in by_nid:
            by_nid[nid] = node
    return by_nid


def _take_type(node, twin):
    """``node`` takes the type of ``twin``, its node in an annotated typing copy, unless a rule wrote the T-SQL
    type of ``node`` (its ``tsql_type`` mark: the declared type of a V01 value, where SQLGlot's annotate pass gives
    the literal the type of its text). ``type_tree`` and the branch of ``p7_types`` with no catalogue take the
    types here."""
    if twin is not None and twin.type is not None and not node.meta_get("tsql_type"):
        node.type = twin.type.copy()


def _fill_catalogue_types(root, rc):
    for column in root.find_all(exp.Column):
        info = rc.column(column)
        if info is not None and info.tsql and (column.type is None or column.type.this in (
                exp.DataType.Type.UNKNOWN, exp.DataType.Type.TEXT)):
            column.type = build_type(info.tsql)


def _qualified(copy, rc):
    copy = qualify(copy, schema=rc.schema.mapping, dialect="tsql", catalog=rc.schema.home, db="dbo",
                   validate_qualify_columns=False, quote_identifiers=False, identify=False)
    for pivot in copy.find_all(exp.Pivot):
        name = tsql_binding.relation_name(pivot.parent) or UNBOUND
        for column in pivot.find_all(exp.Column):
            if column.table.lower() != name:
                column.set("table", exp.to_identifier(name, quoted=True))
    return copy


def _dateadd_text_types(copy):
    """In the typing copy: DATEADD of a text is datetime in SQL Server (the return type of a string literal date
    argument), where SQLGlot types DATEADD(day, 1, '2024-02-28') as DATE. The CAST makes the copy type the call and
    every derived column that reads it (``s.v`` of ``(SELECT DATEADD(day, 1, '2024-02-28') AS v) s``: style 0 text
    'Feb 29 2024 12:00AM'; write matrix)."""
    for node in list(copy.find_all(exp.DateAdd)):
        date = node.this
        if isinstance(date, exp.National) or (isinstance(date, exp.Literal) and date.is_string):
            node.set("this", exp.Cast(this=date.copy(), to=exp.DataType.build("DATETIME")))


def type_tree(root, rc, only_missing=False):
    """Types and catalogue keys of the user's nodes from a qualified, annotated copy (P7). The second pass
    (``only_missing``, after P10) also types the nodes that the rules made; it marks them ``tsql_rule_made`` so
    that the rename pass writes them as the rule made them (their nid only maps the types). It copies, qualifies
    and annotates the statement only when a made node needs it, and it empties the memo of the type owner
    (``tsql_types.TYPE_MEMO``: the types change here)."""
    schema = rc.schema
    if only_missing:
        made = []
        for node in root.walk():
            if node.meta_get("nid") is None:
                node.meta["tsql_rule_made"] = True
                made.append(node)
        rc.data.pop(TYPE_MEMO, None)
        if not _second_pass_needed(root, made):
            rc.data["nid"] = _number_nodes(root, rc.data.get("nid", 1))
            _fill_catalogue_types(root, rc)
            return True
    rc.data["nid"] = _number_nodes(root, rc.data.get("nid", 1))
    mirrors = _order_mirrors(root)
    copy = root.copy()
    _qualify_order_names(copy, rc)
    _unnamed_projections(copy)
    side, loose = _typing_chain(copy)
    qualified = True
    try:
        copy = _qualified(copy, rc)
    except RecursionError:
        raise
    except Exception as exc:  # noqa: BLE001 - qualify raises AssertionError and others
        qualified = False
        rc.data["qualify_error"] = _detail(exc)
        copy = root.copy()
        side, loose = None, []
    _dateadd_text_types(copy)
    try:
        copy = annotate_types(copy, schema=schema.mapping, dialect="tsql")
        if side is not None:
            _dateadd_text_types(side)
            side = TypeAnnotator(schema=ensure_schema(schema.mapping, dialect="tsql")).annotate(
                side, annotate_scope=False)
    except RecursionError:
        raise
    except Exception as exc:  # noqa: BLE001
        rc.data["annotate_error"] = _detail(exc)
        return False
    for link in loose:
        link.type = exp.DataType.Type.UNKNOWN
    keys = _column_keys(copy, rc, scopes=qualified)
    by_nid = _twins(itertools.chain(copy.walk(), side.walk() if side is not None else (), loose))
    for node in root.walk():
        twin = by_nid.get(node.meta_get("nid"))
        if twin is None:
            twin = by_nid.get(mirrors.get(node.meta_get("nid")))
        if twin is None:
            continue
        if isinstance(node, exp.Column):
            key = keys.get(id(twin))
            if key is not None and (not only_missing or node.meta_get("tsql_col") is None):
                node.meta["tsql_col"] = key
        if only_missing and node.type is not None and node.type.this != exp.DataType.Type.UNKNOWN:
            continue
        _take_type(node, twin)
    if isinstance(root, PROXY_TYPED) and (not qualified or _untyped_columns(root, False)):
        _type_proxy(root, rc)
    _fill_catalogue_types(root, rc)
    if only_missing:
        rc.data.pop(TYPE_MEMO, None)
    return qualified


def _order_mirrors(root):
    """{nid of a node of an ORDER BY expression: nid of the node at its place in the select-list expression that
    it repeats}. SQLGlot's qualify writes such an ORDER BY expression as the alias of the select item (``ORDER BY
    _col_0``), so the copy has no twin of its nodes, and a column of it had no type:
    ``SELECT COALESCE(state, UPPER(city)) .. GROUP BY COALESCE(..) ORDER BY COALESCE(..)``
    refused "the type of state is not known". The nodes take the types and keys of the select item."""
    out = {}
    for select in root.find_all(exp.Select):
        order = select.args.get("order")
        values = [ordered.this for ordered in order.expressions
                  if ordered.this is not None and not isinstance(ordered.this, (exp.Column, exp.Literal))] \
            if order is not None else ()
        if not values:
            continue
        items = {}
        for item in select.expressions:
            value = item.this if isinstance(item, exp.Alias) else item
            items.setdefault(value.sql(dialect="tsql"), value)
        for value in values:
            twin = items.get(value.sql(dialect="tsql"))
            if twin is None:
                continue
            for a, b in zip(value.walk(), twin.walk()):
                if type(a) is type(b) and a.meta_get("nid") is not None and b.meta_get("nid") is not None:
                    out[a.meta_get("nid")] = b.meta_get("nid")
    return out


PROXY_TYPED = (exp.Insert, exp.Update, exp.Delete, exp.Merge)
GENERATOR_TYPED = (exp.Div, exp.Round, exp.Concat, exp.Day, exp.Month, exp.Year)


def _second_pass_needed(root, made):
    """Cost: the second typing pass copies, qualifies and annotates the whole statement
    again. With one type owner (``tsql_types.sql_type``: a made node carries its T-SQL type or the owner computes
    it from its operands) it is needed only for a column reference that a rule of P8 to P10 made without a
    catalogue key (``tsql_nodes._ref``: the pass binds it to its catalogue column, for its type and its spelling
    in the rename pass; a reference to a derived table that a rule made, such as ``wb_.w1_`` of the write
    boundary, has the type of its source item from the owner), for a made node that the SQLGlot generator writes
    from the types of its operands, or an operand of one (``GENERATOR_TYPED``: Div, the PostgreSQL CAST AS DOUBLE
    PRECISION of an untyped division and the Oracle truncated integer division, as Q02 TOP PERCENT divides its
    count by 100.0; Round, the PostgreSQL CAST of a double; Concat, the COALESCE of a part that is not text; Day,
    Month and Year of an integer) and for a write whose columns have no type yet
    (``_type_proxy``)."""
    for node in made:
        if isinstance(node, exp.Column) and not isinstance(node.this, exp.Star) \
                and node.meta_get("tsql_col") is None and not node.meta_get("tsql_raw") \
                and not node.meta_get("tsql_shim") and derived_column_type(node) is None:
            return True
        if isinstance(node, GENERATOR_TYPED) or isinstance(node.parent, GENERATOR_TYPED):
            return True
    return isinstance(root, PROXY_TYPED) and bool(_untyped_columns(root))


SET_CHAIN_ARGS = ("this", "expression", "distinct")


def _set_chain_link(node, kind, distinct):
    return type(node) is kind and node.args.get("distinct") == distinct and not any(
        value for key, value in node.args.items() if key not in SET_CHAIN_ARGS)


CONSTANT_STOPS = (exp.Column, exp.Table, exp.Star, exp.Dot, exp.Query, exp.Subquery)


def _constant_select(node):
    """A select of values only: qualify has
    nothing to bind in it, and its types do not depend on the statement around it."""
    return isinstance(node, exp.Select) and not any(
        value for key, value in node.args.items() if key != "expressions") and not any(
        item.find(*CONSTANT_STOPS) for item in node.expressions)


def _typing_chain(copy):
    """The typing copy of a long chain of one set operator (``A UNION
    ALL B UNION ALL C ..``: the same class and the same ALL) that is the statement or the source of an INSERT.

    SQLGlot's qualify walks, for each scope of a left-deep chain, the left spine to its first branch
    (``named_selects``) and, for each branch, the scopes above it (``_expand_alias_refs``): n * n steps for n
    branches (1,000 branches: about 200 ms). The chain of the copy becomes a balanced tree of its operands in their
    order (about n steps). A select of values only after the second operand (``_constant_select``: the 1,000-row
    INSERT .. SELECT .. UNION ALL of a data load) leaves the copy for a second balanced tree that is annotated
    without qualify and without scopes (it has nothing to bind, and annotate types a value without a column the
    same way in a scope and outside one: SQLGlot's ``annotate_scope=False``, the partial type inference of
    non-column expressions; the copy keeps the first two operands, so the names of the chain and its shape
    stay). The chain is not a derived table, a CTE or a subquery, so no reader takes its column types
    from the shape (``_get_setop_column_types`` coerces the branches of a source only); each branch keeps its
    scope and its own types, and each link keeps its node id (a link that the two trees do not need is typed
    UNKNOWN, as annotate types a link), so the translation reads the same types and catalogue keys. The tree of
    the translation keeps its chain. Returns (the second tree or None, the links outside both trees)."""
    top = copy.args.get("expression") if isinstance(copy, exp.Insert) else copy
    if not isinstance(top, exp.SetOperation):
        return None, []
    kind, distinct = type(top), top.args.get("distinct")
    links, operands, node = [top], [top.expression], top.this
    while _set_chain_link(node, kind, distinct):
        links.append(node)
        operands.append(node.expression)
        node = node.this
    if len(operands) < 3:
        return None, []
    operands.append(node)
    operands.reverse()
    spare = links[1:]
    side = [o for o in operands[2:] if _constant_select(o)]
    if len(side) < 2:
        side = []
    kept = operands[:2] + [o for o in operands[2:] if not side or not _constant_select(o)]
    mid = (len(kept) + 1) // 2
    left, right = balanced(kept[:mid], spare), balanced(kept[mid:], spare)
    top.set("this", left)
    top.set("expression", right)
    tree = balanced(side, spare) if side else None
    return tree, spare


def _unnamed_projections(copy):
    """An unaliased projection that is not a column has no name on SQL Server, so a bare ORDER BY name of its
    query is a column of the sources. SQLGlot names CAST(col ..) and CASE .. ELSE col END after col and binds the
    ORDER BY name to it (T03 then typed an int key as text); in the typing copy such a projection gets a name that
    no ORDER BY holds."""
    for select in copy.find_all(exp.Select):
        if select.args.get("order") is None:
            continue
        for i, item in enumerate(select.expressions):
            if not isinstance(item, (exp.Alias, exp.Column, exp.Star)):
                select.expressions[i] = exp.Alias(this=item, alias=exp.to_identifier("tsql_unnamed_%d" % i))
                select.expressions[i].parent = select


UNBOUND = "tsql_unbound"


def _qualify_order_names(copy, rc):
    """SQL Server binds only a bare ORDER BY name to a select-list alias; a name inside an ORDER BY expression is a
    column of the sources. SQLGlot binds both to the alias (ABS(qty) under CAST(qty AS varchar(10)) AS qty was
    typed as text); in the typing copy such a name gets the name of the one source that shows it, or, when no
    source is clear, a name that no source has (its type is then unknown)."""
    for select in copy.find_all(exp.Select):
        order = select.args.get("order")
        if order is None or all(isinstance(ordered.this, (exp.Column, exp.Literal)) for ordered in order.expressions):
            continue
        aliases = {item.alias.lower() for item in select.expressions if isinstance(item, exp.Alias)}
        for column in order.find_all(exp.Column):
            if column.table or tsql_binding.order_query(column) is select \
                    or tsql_binding.order_item(column) is not None:
                continue
            binding = tsql_binding.resolve(column, rc, keys=False)
            origin = binding.origin if binding is not None else None
            name = tsql_binding.relation_name(origin.scope) if origin is not None else ""
            if name or column.name.lower() in aliases:
                column.set("table", exp.to_identifier(name or UNBOUND, quoted=True))


def _pg_order_names(root):
    """PostgreSQL binds a bare ORDER BY name to an output column first, and it names an output without an alias after
    its function, its type, its CASE or the column of a scalar subquery; SQL Server gives an unaliased projection
    no name. In a query that sorts by a bare name such a projection gets the alias "?column?" (the PostgreSQL
    name of an unnamed value), so the name is the column of the sources there too."""
    for select in root.find_all(exp.Select):
        order = select.args.get("order")
        names = {ordered.this.name for ordered in order.expressions
                 if isinstance(ordered.this, exp.Column) and not ordered.this.table} if order is not None else ()
        if not names:
            continue
        alias = "?column?"
        while alias in names:
            alias += "_"
        for i, item in enumerate(select.expressions):
            if not isinstance(item, (exp.Alias, exp.Column, exp.Star)):
                select.expressions[i] = exp.Alias(this=item, alias=exp.to_identifier(alias, quoted=True))
                select.expressions[i].parent = select


def _values_proxy(root):
    values = root.expression
    rows = values.expressions if isinstance(values, exp.Values) else ()
    items = [item.copy() for row in rows for item in (row.expressions if isinstance(row, exp.Tuple) else [row])
             if item.find(exp.Query) is not None]
    if not items:
        return None
    proxy = exp.Select(expressions=items)
    if root.args.get("with_") is not None:
        proxy.set("with_", root.args["with_"].copy())
    return proxy


def _dml_proxy(root):
    """A SELECT with the same sources, WITH and WHERE as an UPDATE or DELETE, holding copies of its expressions
    (same nids), so that qualify can type a write that it cannot qualify itself (UPDATE .. FROM .. JOIN,
    UPDATE through a CTE, DELETE a FROM t a JOIN ..). For an INSERT .. VALUES the items that hold a query, with
    the WITH and no source: the target is not in their scope."""
    if isinstance(root, exp.Insert):
        return _values_proxy(root)
    if isinstance(root, exp.Update):
        items = []
        for eq in root.expressions:
            if isinstance(eq, exp.EQ):
                items += [eq.this.copy(), eq.expression.copy()]
        source = root.args.get("from_")
        target = root.this
    elif isinstance(root, exp.Delete):
        items = [exp.Literal.number(1)]
        source = None
        # DELETE a FROM t a ..: this is the FROM; DELETE t WHERE ..: this is False and the target is in tables
        target = root.this if isinstance(root.this, exp.Table) else next(iter(_write_targets(root)), None)
    elif isinstance(root, exp.Merge):
        items = [c.copy() for c in root.args["whens"].find_all(exp.Column)] if root.args.get("whens") else []
        using = root.args.get("using")
        if not isinstance(root.this, exp.Table) or using is None:
            return None
        proxy = exp.Select(expressions=items or [exp.Literal.number(1)])
        proxy.set("from_", exp.From(this=root.this.copy()))
        proxy.set("joins", [exp.Join(this=using.copy(), on=root.args["on"].copy() if root.args.get("on")
                                     else exp.true())])
        if root.args.get("with_") is not None:
            proxy.set("with_", root.args["with_"].copy())
        return proxy
    else:
        return None
    proxy = exp.Select(expressions=items or [exp.Literal.number(1)])
    joins = []
    if source is not None:
        first = source.this.copy()
    elif isinstance(target, exp.Table):
        first = target.copy()
    else:
        return None
    if isinstance(first, exp.Table) and first.args.get("joins"):
        joins = list(first.args["joins"])
        first.set("joins", None)
    names = {(first.alias_or_name or "").lower()} | {(j.this.alias_or_name or "").lower() for j in joins}
    if source is not None and isinstance(target, exp.Table) and target.name.lower() not in names:
        joins.append(exp.Join(this=target.copy()))
    proxy.set("from_", exp.From(this=first))
    if joins:
        proxy.set("joins", [j.copy() for j in joins])
    for key in ("where", "with_"):
        if root.args.get(key) is not None:
            proxy.set(key, root.args[key].copy())
    return proxy


def _type_proxy(root, rc):
    """Types of a write from its proxy SELECT, for the nodes that are still without a type."""
    proxy = _dml_proxy(root)
    if proxy is None:
        return
    try:
        _qualify_order_names(proxy, rc)
        _unnamed_projections(proxy)
        proxy = _qualified(proxy, rc)
        _dateadd_text_types(proxy)
        proxy = annotate_types(proxy, schema=rc.schema.mapping, dialect="tsql")
    except RecursionError:
        raise
    except Exception:  # noqa: BLE001 - the write is then refused (R19) as before
        return
    keys = _column_keys(proxy, rc)
    by_nid = _twins(proxy.walk())
    for node in root.walk():
        twin = by_nid.get(node.meta_get("nid"))
        if twin is None or node.meta_get("tsql_type"):
            continue
        if isinstance(node, exp.Column) and node.meta_get("tsql_col") is None and id(twin) in keys:
            node.meta["tsql_col"] = keys[id(twin)]
        if (node.type is None or node.type.this == exp.DataType.Type.UNKNOWN) and twin.type is not None \
                and twin.type.this != exp.DataType.Type.UNKNOWN:
            node.type = twin.type.copy()


def _relations(copy, rc):
    """{id(select or write): [(lower names, TableInfo or None, cte)]}: the table references of each select or
    write that holds them (its FROM, JOIN, target, USING), each under its name and its alias: a catalogue table
    (TableInfo), a CTE reference (cte True, a derived relation) or an unknown table (None). The target of
    ``UPDATE o .. FROM orders o`` names the FROM table (``tsql_target_alias``): it is not a relation of its own.
    Also the derived relations of each query (a derived table, a VALUES table, an APPLY
    query or VALUES, STRING_SPLIT; ``tsql_binding.relations``), under their alias, with info None and in the
    place of ``cte`` the set of their output names (``tsql_binding.output_names``; True when they are unknown):
    a name that such a relation shows is a derived column, which gets no catalogue key."""
    out = {}
    for table in copy.find_all(exp.Table):
        if isinstance(table.this, (exp.Dot, exp.Func)) or not table.name or table.meta_get("tsql_target_alias"):
            continue
        holder = table.parent
        while holder is not None and not tsql_binding.is_holder(holder):
            holder = holder.parent
        if holder is None:
            holder = copy
        cte = tsql_binding.cte_of(table) is not None
        info = None if cte else rc.schema.table(table.catalog or None, table.db or None, table.name)
        names = {table.name.lower()} | ({table.alias.lower()} if table.alias else set())
        out.setdefault(id(holder), []).append((names, info, cte))
    for holder in filter(tsql_binding.is_holder, copy.find_all(*tsql_binding.HOLDERS)):
        for relation in tsql_binding.relations(holder):
            if isinstance(relation, exp.Table) and not isinstance(relation.this, exp.Func):
                continue
            shown = tsql_binding.output_names(relation, rc)
            name = tsql_binding.relation_name(relation)
            out.setdefault(id(holder), []).append(({name} if name else set(), None,
                                                   True if shown is None else shown))
    return out


def _visible_holders(column, copy):
    """The selects and writes whose relations ``column`` sees, innermost first (correlation reads the enclosing
    ones), then the statement ``copy`` itself (a DDL statement holds its tables); a CTE body sees only its own."""
    out = []
    node = column.parent
    while node is not None:
        if tsql_binding.is_holder(node):
            out.append(node)
        if isinstance(node, exp.CTE):
            return out
        node = node.parent
    if not any(holder is copy for holder in out):
        out.append(copy)
    return out


def _target_column_ids(copy):
    """ids of the columns that name a target column of the write ``copy``: the SET columns of an UPDATE and of a
    MERGE WHEN MATCHED, the column list of a MERGE WHEN NOT MATCHED INSERT."""
    sets = []
    if isinstance(copy, exp.Update):
        sets = [copy]
    elif isinstance(copy, exp.Merge) and copy.args.get("whens") is not None:
        for when in copy.args["whens"].expressions:
            then = when.args.get("then")
            if isinstance(then, exp.Update):
                sets.append(then)
            elif isinstance(then, exp.Insert) and isinstance(then.this, (exp.Tuple, exp.Schema)):
                yield from (id(c) for c in then.this.expressions if isinstance(c, exp.Column))
    for update in sets:
        yield from (id(eq.this) for eq in update.expressions
                    if isinstance(eq, exp.EQ) and isinstance(eq.this, exp.Column))


def _visible_info(column, copy, relations, root_write, target_info):
    """The TableInfo of the relation that ``column`` reads, or None. A qualified name: the nearest visible relation
    of that name (a CTE, a derived relation or an unknown table: None; ``inserted`` / ``deleted`` of OUTPUT: the
    write target). A bare name: the one catalogue table with a column of that name in the nearest query that has
    one; None when two of them have it, or when a CTE, a derived relation or a table that the catalogue does not
    hold may show the name first. The target of an INSERT is not in the scope of its values."""
    holders = _visible_holders(column, copy)
    name = (column.table or column.name).lower()
    for holder in holders:
        rels = () if isinstance(holder, exp.Insert) else relations.get(id(holder), ())
        if column.table:
            found = [info for names, info, _ in rels if name in names][:1]
        elif any(cte is True or (cte and name in cte) for _, _, cte in rels):
            return None
        else:
            found = list({info.key: info for _, info, _ in rels if info is not None and name in info.columns}.values())
            if not found and any(info is None and not cte for _, info, cte in rels):
                return None
        if found:
            return found[0] if len(found) == 1 else None
    return target_info if column.table and name in ("inserted", "deleted") \
        and any(holder is root_write for holder in holders) else None


def _pivot_info(pivot, schema):
    table = pivot.parent
    if not isinstance(table, exp.Table) or table.args["pivots"][0] is not pivot \
            or tsql_binding.cte_of(table) is not None:
        return None
    return schema.table(table.catalog or None, table.db or None, table.name)


def _column_keys(copy, rc, scopes=True):
    """id(column of the copy) -> side key of its catalogue column: the one scoped resolver of names. The scopes of the
    qualified copy bind first. Every other column (the
        SET, WHERE and VALUES columns of a write, a copy that qualify could not qualify) binds to a relation that is
        visible from it (``_visible_info``: its own select or write and the enclosing ones, never across a CTE body),
        and a CTE comes before a catalogue table of its name: a CTE column is a derived column and gets no key
        (``derived_column_type`` types it). The SET column of an UPDATE through a CTE binds to the base column of the
        CTE item at its position (``tsql_assign.cte_target_column``; M07 writes that column), a SET or INSERT column of
        another write to its target table. A bare ORDER BY name of a select-list alias gets no key, nor does a
        column that is read and has no known type (``ColumnInfo.known``): the rules treat it as a column that the
        catalogue lacks.

        The key is the catalogue binding of a column
        (``tsql_binding.binding_of`` gives it from ``meta["tsql_col"]``); a name that a derived relation of a visible
        query shows (a derived table, a VALUES table, an APPLY query or VALUES, STRING_SPLIT: ``_relations``) is a
        derived column and gets no key, and its derived, outer, VALUES or function binding comes from the same
        resolver (``tsql_binding.resolve``) on the statement tree at its first read: this copy is qualified and
        annotated by SQLGlot, and the rules never see its nodes."""
    out = {}
    schema = rc.schema
    turned = {id(column): pivot for pivot in copy.find_all(exp.Pivot) for column in pivot.find_all(exp.Column)}
    try:
        scope_list = list(traverse_scope(copy)) if scopes else []
    except RecursionError:
        raise
    except Exception:  # noqa: BLE001 - DML and DDL trees
        scope_list = []
    for scope in scope_list:
        sources = {}
        for alias, source in scope.sources.items():
            if isinstance(source, exp.Table) and tsql_binding.cte_of(source) is None:
                info = schema.table(source.catalog or None, source.db or None, source.name)
                if info is not None:
                    sources[alias.lower()] = info
        for column in scope.columns:
            if tsql_binding.order_item(column) is not None or id(column) in turned:
                continue
            info = sources.get((column.table or "").lower())
            if info is None and not column.table and len(sources) == 1:
                info = next(iter(sources.values()))
            col = info.columns.get(column.name.lower()) if info is not None else None
            if col is not None and col.known:
                out[id(column)] = info.key + (column.name.lower(),)
    relations = _relations(copy, rc)
    root_write = copy if isinstance(copy, (exp.Update, exp.Delete, exp.Insert, exp.Merge)) else None
    target = copy.this if root_write is not None else None
    if isinstance(target, exp.Schema):
        target = target.this
    target_info = target_cte = None
    if isinstance(target, exp.Table):
        if tsql_binding.cte_of(target) is not None:
            target_cte = target
        else:
            target_info = rc.table(target) if target.meta_get("tsql_target_alias") else schema.table(
                target.catalog or None, target.db or None, target.name)
            if target_info is None and not target.db:
                target_info = next((info for names, info, _ in relations.get(id(copy), ())
                                    if info is not None and target.name.lower() in names), None)
    written = set(_target_column_ids(copy)) if root_write is not None else set()
    for column in copy.find_all(exp.Column):
        if id(column) in out or tsql_binding.order_item(column) is not None:
            continue
        if id(column) in written:
            if target_cte is not None:
                col = cte_target_column(copy, column, rc)
                if col is not None:
                    out[id(column)] = tuple(col.table) + (col.name.lower(),)
            elif target_info is not None and column.name.lower() in target_info.columns:
                out[id(column)] = target_info.key + (column.name.lower(),)
            continue
        info = _pivot_info(turned[id(column)], schema) if id(column) in turned else _visible_info(
            column, copy, relations, root_write, target_info)
        col = info.columns.get(column.name.lower()) if info is not None else None
        if col is not None and col.known:
            out[id(column)] = info.key + (column.name.lower(),)
    return out


def _qualify_hidden_names(root, rc):
    """A table name that stands before the CTE of that name gets the owner ``dbo`` (after USE also the database), so
    that no later pass takes the CTE for it."""
    link = rc.data.get("use_link")
    for table in tsql_binding.hidden_cte_names(root):
        table.set("db", exp.to_identifier("dbo"))
        if link:
            table.set("catalog", exp.to_identifier(link))


NEW_TWIN = ("the {kind} {name} exists already, and SQL Server compares names without case (Msg {msg}); the target "
            "would make a second one whose name differs in case only")


def _new_table(root):
    target = root.args.get("into") if isinstance(root, exp.Select) else root if isinstance(root, exp.Create) \
        and (root.kind or "").upper() == "TABLE" else None
    made = target.this if target is not None else None
    return made.this if isinstance(made, exp.Schema) else made


def _exact_twin(group, table):
    for wanted in (lambda info: info.shown_name == table.name, lambda info: info.schema == table.db):
        group = [info for info in group if wanted(info)]
        if len(group) == 1:
            return group[0]
    return None


def _refuse_twins(rc, table, group):
    names = ", ".join(dict.fromkeys("%s.%s" % (info.schema, info.shown_name) for info in group))
    rc.refuse("R13", node=table, message=REFUSAL_VARIANTS["R13_tables"].format(names=names))


def _choose_twins(root, rc):
    """Tables of the schema whose names differ in case only: the exact spelling selects one of them for the statement
    (``TsqlSchema.with_tables``), every other reference is refused (R13), because each choice could be the wrong
    table. A table with two such columns is refused too: the types are kept by the name without case."""
    schema, chosen, bases = rc.schema, {}, {}
    made, aliases = _new_table(root), alias_targets(root)
    for table in root.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier) or tsql_binding.cte_of(table) is not None or id(table) in aliases:
            continue
        key = schema.key(table.catalog or None, table.db or None, table.name)
        info, group = schema.side.get(key), schema.twins.get(key)
        if group is not None:
            info = _exact_twin(group, table) if table is not made else None
            if info is None:
                _refuse_twins(rc, table, group)
                continue
        if info is None:
            continue
        if info.twin_columns:
            rc.refuse("R13", node=table, message=REFUSAL_VARIANTS["R13_columns"].format(
                table=info.name, names="; ".join(", ".join(names) for names in info.twin_columns.values())))
        if group is not None or info.key in schema.twins:
            for other in (chosen.setdefault(key, info), bases.setdefault(info.key, info)):
                if other.identity != info.identity:
                    _refuse_twins(rc, table, (other, info))
    if any(schema.side[key].identity != info.identity or schema.side[info.key].identity != info.identity
           for key, info in chosen.items()):
        rc.schema = schema.with_tables(chosen)


def _written_name(name, rc, kind):
    return name if not is_plain(name, rc.target, kind) else name.upper() if rc.oracle else name.lower()


def _changed_tables(root, rc):
    """The table or view of a DROP or an ALTER gets the name of the catalogue when the target would read another one
    from the spelling of the statement: DROP TABLE IF EXISTS would drop nothing."""
    if not isinstance(root, (exp.Drop, exp.Alter)) or (root.args.get("kind") or "").upper() not in ("TABLE", "VIEW"):
        return
    for table in root.find_all(exp.Table):
        info = table_info(rc, table)
        if info is not None and info.synonym is None and info.name != _written_name(table.name, rc, "table"):
            table.meta["tsql_table"] = info.key


def _new_twins(root, rc):
    """CREATE TABLE, SELECT .. INTO and ALTER TABLE .. ADD with a name that differs only in case from one that is there:
    SQL Server raises, and the target, which compares exact names, would make both."""
    made = _new_table(root)
    if isinstance(made, exp.Table) and isinstance(made.this, exp.Identifier):
        info = table_info(rc, made)
        if info is not None and info.synonym is None and info.name != _written_name(made.name, rc, "table"):
            rc.refuse("R25", node=made, detail=NEW_TWIN.format(kind="table", name=info.name, msg=2714))
    if not isinstance(root, (exp.Create, exp.Alter)) or (root.args.get("kind") or "").upper() != "TABLE":
        return
    info = table_info(rc, root.this) if isinstance(root, exp.Alter) else None
    names = {lower: column.name for lower, column in info.columns.items()} if info is not None else {}
    new = set()
    for column in root.find_all(exp.ColumnDef):
        if column.name.lower() in new:
            rc.refuse("R25", node=column, detail="the column %s stands two times in the statement: SQL Server compares "
                                                 "names without case (Msg 2705)" % column.name)
        new.add(column.name.lower())
        name = names.setdefault(column.name.lower(), _written_name(column.name, rc, "column"))
        if name != _written_name(column.name, rc, "column"):
            rc.refuse("R25", node=column, detail=NEW_TWIN.format(kind="column", name=name, msg=2705))


def _reads_no_table(root):
    return isinstance(root, (exp.Create, exp.Drop)) and (root.args.get("kind") or "").upper() == "TABLE" \
        and root.find(exp.Query) is None


def _refuse_missing_table(root, rc, missing):
    node = next((table for table in root.find_all(exp.Table) if table.meta_get("tsql_table") is None
                 and ".".join(part for part in (table.catalog, table.db, table.name) if part) == missing[0]), root)
    rc.refuse("R19", node=node, message=REFUSAL_VARIANTS["R19_table"].format(table=missing[0]))


def _refuse_untyped(root, rc, column):
    name, qualifier, tables, having = column.name.lower(), column.table.lower(), [], []
    known = True
    for holder in _visible_holders(column, root):
        found = [tsql_binding.describe(relation, rc)[-1] for relation in tsql_binding.relations(holder)
                 if not qualifier or tsql_binding.relation_name(relation) == qualifier]
        known = known and None not in found
        tables += [info.name for info in found if info is not None]
        having = [info.name for info in found if info is not None and name in info.columns]
        if having or not known or (qualifier and found):
            break
    variant = "R19_ambiguous" if len(having) > 1 else "R19_column" if known and tables and not having else "R19_type"
    rc.refuse("R19", node=column, message=REFUSAL_VARIANTS[variant].format(
        column=".".join(part.name for part in column.parts) if variant == "R19_type" else column.name,
        tables=", ".join(dict.fromkeys(having or tables))))


def p7_types(root, rc):
    if rc.schema is None and _reads_no_table(root):
        rc.schema = tsql_schema.build({"kind": rc.target})
    _qualify_hidden_names(root, rc)
    schema = rc.schema
    if schema is None or schema.failed:
        if rc.write:
            rc.refuse("R19")
        rc.untyped_tables = ["all tables"]
        _number_nodes(root, 1)
        copy = root.copy()
        try:
            annotate_types(copy, dialect="tsql")
        except RecursionError:
            raise
        except Exception:  # noqa: BLE001
            pass
        twins = _twins(copy.walk())
        for node in root.walk():
            _take_type(node, twins.get(node.meta_get("nid")))
        rc.data[TYPING_ENDED] = True
        columns = _untyped_columns(root, bound=False)
        if schema is not None or root.find(exp.Table) is not None or not all(map(_bound_type, columns)):
            _warn_untyped(root, rc, "all tables", columns if schema is None else ())
        return
    _choose_twins(root, rc)
    _new_twins(root, rc)
    _changed_tables(root, rc)
    missing = rc.untyped_tables = _resolve_tables(root, rc)
    if missing and rc.write:
        _refuse_missing_table(root, rc, missing)
    qualified = type_tree(root, rc)
    _type_declared_columns(root, rc)
    unknown = _columns_of(root, rc, lambda column: not column.known)
    rc.untyped_tables = missing + _unknown_columns(root, rc, unknown)
    columns = _untyped_columns(root)
    if rc.untyped_tables:
        _warn_untyped(root, rc, ", ".join(dict.fromkeys(rc.untyped_tables)), columns)
    untyped = [column for column in columns
               if not unknown or unknown.keys().isdisjoint(tsql_binding.shown_columns(column, rc))]
    if not qualified and untyped:
        _warn_untyped(root, rc, "this statement (%s)" % (
            rc.data.get("annotate_error") or rc.data.get("qualify_error") or "its names were not resolved"), columns)
    rc.typed = qualified or not untyped
    if rc.write:
        for column in untyped:
            _refuse_untyped(root, rc, column)
    _long_and_spatial(root, rc)


ORACLE_CHECK_CLOCK = ("a clock function in a CHECK constraint: Oracle does not permit it (ORA-02436); check the value "
                      "in the program or in a trigger")


def _type_declared_columns(root, rc):
    """A CHECK of CREATE TABLE and of ALTER TABLE .. ADD reads columns that the same statement declares: the
    catalogue does not hold them, and their type is the declared one."""
    if not isinstance(root, (exp.Create, exp.Alter)) or (root.args.get("kind") or "").upper() != "TABLE":
        return
    declared = {definition.name.lower(): definition.args.get("kind") for definition in root.find_all(exp.ColumnDef)}
    for check in root.find_all(exp.CheckColumnConstraint):
        clock = next((node for node in check.walk() if isinstance(node, (exp.CurrentTimestamp, exp.CurrentTimestampLTZ))
                      or tsql_name(node) in CLOCK_TYPES), None) if rc.oracle else None
        if clock is not None:
            rc.refuse("R25", node=clock if node_position(clock)[0] is not None else check, detail=ORACLE_CHECK_CLOCK)
        for column in check.find_all(exp.Column):
            dtype = declared.get(column.name.lower())
            if isinstance(dtype, exp.DataType) and dtype.this != exp.DataType.Type.USERDEFINED \
                    and column.meta_get("tsql_col") is None:
                set_type(column, dtype.copy())


def _untyped_columns(root, bound=True):
    """The column references without a type and without a catalogue column (Write refuses them, R19). A
    column of an OUTPUT clause (M04 decides) and the ``$action`` pseudo-column of MERGE are not counted, nor
    (``bound``) a column that the type owner types through its binding. ``type_tree`` asks with ``bound`` False
    before the catalogue types reach the columns, so its proxy
    decision is the one of the SQLGlot types."""
    out = []
    for column in root.find_all(exp.Column):
        if isinstance(column.this, exp.Star) or (column.name or "").lower() == "$action" \
                or column.find_ancestor(exp.Returning, exp.NextValueFor) is not None:
            continue
        create = column.find_ancestor(exp.Create)
        if create is not None and (create.kind or "").upper() == "TABLE":
            continue  # the columns of the table that the statement makes
        if (column.type is None or column.type.this == exp.DataType.Type.UNKNOWN) \
                and column.meta_get("tsql_col") is None and (not bound or _bound_type(column) is None):
            out.append(column)
    return out


SQLSERVER_TYPED_FORMS = ("/", "+", "AVG", "MIN", "MAX", "DISTINCT", "GROUP BY", "UNION", "EXCEPT", "INTERSECT",
                         "ORDER BY", "a comparison of two columns")
KEY_LISTS = (exp.Tuple, exp.Cube, exp.Rollup, exp.GroupingSets)


def _forms_of(column, untyped, rc):
    node, found = column, set()
    while isinstance(node.parent, (exp.Paren, exp.Neg) + ARITHMETIC):
        node = node.parent
        if isinstance(node, exp.Div) and rc.oracle:
            found.add("/")
        elif isinstance(node, exp.Add) and all(id(unparen(side)) in untyped for side in (node.this, node.expression)):
            found.add("+")
    parent = node.parent
    if isinstance(parent, exp.Distinct):
        found.add("DISTINCT")
        parent = parent.parent
    if isinstance(parent, (exp.Avg, exp.Min, exp.Max)):
        found.add(type(parent).__name__.upper())
    elif isinstance(parent, exp.Ordered):
        found.add("ORDER BY")
    elif isinstance(parent, COMPARISONS) and all(
            id(unparen(side)) in untyped for side in (parent.this, parent.expression)):
        found.add("a comparison of two columns")
    elif isinstance(parent, (exp.Group,) + KEY_LISTS) and isinstance(
            node.find_ancestor(exp.Group, exp.Query), exp.Group):
        found.add("GROUP BY")
    item = parent if isinstance(parent, exp.Alias) else node
    if isinstance(item.parent, exp.Select) and item.arg_key == "expressions":
        found |= _merges_of(item.parent)
    return found


def _merges_of(query):
    found = {"DISTINCT"} if query.args.get("distinct") else set()
    while isinstance(query.parent, (exp.SetOperation, exp.Subquery, exp.Paren)) and not query.alias:
        query = query.parent
        if isinstance(query, exp.SetOperation) and (query.args.get("distinct") or not isinstance(query, exp.Union)):
            found.add(type(query).__name__.upper())
    return found


def _warn_untyped(root, rc, tables, columns):
    untyped, found = {id(column) for column in columns}, set()
    for column in columns:
        forms = _forms_of(column, untyped, rc) - found
        if forms and _bound_type(column) is None:
            found |= forms
    if rc.schema is None:
        for query in root.find_all(exp.Select):
            if any(map(is_star, query.expressions)):
                found |= _merges_of(query)
    if found:
        rc.warn("W19", text=WARNING_VARIANTS["W19_forms"].format(
            tables=tables, forms=", ".join(form for form in SQLSERVER_TYPED_FORMS if form in found)))
    else:
        rc.warn("W19", tables=tables)


def _bound_type(column):
    """The type of ``column`` through its binding (``tsql_types.derived_column_type``) with no memo left behind:
    P7 asks before the rules of P8 to P10 type the items of its source, and the memos of the type and of the
    binding belong to the readers after them."""
    had = {key: key in column.meta for key in ("tsql_derived_type", tsql_binding.MEMO)}
    try:
        return derived_column_type(column)
    finally:
        for key, present in had.items():
            if not present:
                column.meta.pop(key, None)


def _only_shown(node, root, into=False, distinct=False):
    """True for a column or a ``*`` whose value the query only shows: a select item, with or without an alias, of the
    statement itself, of a derived table or of a CTE (the readers of their outputs are columns of their own), or of
    an EXISTS (which reads no value). False under DISTINCT and INTO (``into``: true there), in a branch of a set
    operation, in IN, in a scalar subquery and in INSERT .. SELECT."""
    item = node.parent if isinstance(node.parent, exp.Alias) else node
    query = item.parent
    if not isinstance(query, exp.Select) or item.arg_key != "expressions" \
            or (query.args.get("distinct") is not None and not distinct) \
            or (query.args.get("into") is not None and not into):
        return False
    while query is not root and isinstance(query.parent, (exp.Subquery, exp.Paren)):
        query = query.parent
        if query.alias:
            return True
    return query is root or isinstance(query.parent, (exp.CTE, exp.Exists))


def _columns_of(root, rc, wanted):
    return {info.key + (name,): column for info in map(rc.table, root.find_all(exp.Table)) if info is not None
            for name, column in info.columns.items() if wanted(column)}


def _readers(root, rc, columns, allowed=_only_shown):
    if not columns:
        return
    for node in root.find_all(exp.Column, exp.Star):
        if (isinstance(node, exp.Star) and not isinstance(node.parent, exp.Select)) or allowed(node, root):
            continue
        for key in tsql_binding.shown_columns(node, rc):
            if key in columns:
                yield node, columns[key]


def _type_free(node, root):
    """True where the result does not depend on the type of the column: the output of the statement (also SELECT ..
    INTO and OUTPUT), IS NULL, COUNT and SET column = NULL."""
    parent = node.parent
    item = parent if isinstance(parent, exp.Alias) else node
    return _only_shown(node, root, into=True) or isinstance(parent, exp.Count) or isinstance(
        item.parent, exp.Returning) or (
        isinstance(parent, exp.Is) and isinstance(parent.expression, exp.Null)) or (
        is_assignment(parent) and parent.this is node and isinstance(parent.expression, exp.Null))


UNKNOWN_CONVERSION = ('column {column} of {table} has {type}, which has no SQL Server type here, and the conversion of '
                      'SQL Server depends on it: give the column a "tsql_type" in the schema document')


def _unknown_text(column, rc):
    table = rc.schema.side.get(tuple(column.table))
    return {"column": column.name, "table": table.name if table is not None else column.table[-1],
            "type": "the type %s" % column.declared if column.declared else "no declared type",
            "label": "type %s" % column.declared if column.declared else "no type"}


def _unknown_columns(root, rc, columns):
    """The references to ``columns``, whose declared type has no SQL Server type, in a place where the result depends on
    the type (``_type_free``): Write refuses them (R19), Read refuses a conversion of one (R25) and goes on without
    a type for the others. Returns their names for W19."""
    names = []
    for node, column in _readers(root, rc, columns, _type_free):
        text = _unknown_text(column, rc)
        if rc.write:
            rc.refuse("R19", message=REFUSAL_VARIANTS["R19_declared_type"].format(**text), node=node)
        cast = node.find_ancestor(exp.Query, *CASTS)
        if isinstance(cast, CASTS) and not is_parser_text_cast(cast) and sql_type(
                cast.expression if isinstance(cast, exp.Convert) else cast.this) is None:
            rc.refuse("R25", node=node, detail=UNKNOWN_CONVERSION.format(**text))
        names.append("column {column} of {table} ({label})".format(**text))
    for insert in root.find_all(exp.Insert) if columns and rc.write else ():
        target = insert.this if insert.parent is None else root.this
        for column in insert_columns(insert, table_info(rc, target)) or () if insert.expression is not None else ():
            if column is not None and not column.known:
                rc.refuse("R19", node=target,
                          message=REFUSAL_VARIANTS["R19_declared_type"].format(**_unknown_text(column, rc)))
    return list(dict.fromkeys(names))


def _money_shown(node, root):
    while isinstance(node.parent, exp.Paren):
        node = node.parent
    return _type_free(node, root) or _only_shown(node, root, into=True, distinct=True)


def _money_key(column, root):
    holder = column.parent
    while isinstance(holder, (exp.Paren,) + KEY_LISTS):
        holder = holder.parent
    if isinstance(holder, (exp.Group, exp.Grouping, exp.GroupingId)):
        return True
    select = holder.parent.parent if isinstance(holder, exp.Ordered) else None
    return isinstance(select, exp.Select) and (
        select.args.get("distinct") is None or any(map(is_star, select.expressions))
        or _money_shown(select.expressions[0], root))


def _pg_money_values(root, rc):
    """The money type of PostgreSQL has two digits after the point and few operators (money * 1.5 rounds to a cent,
    money + 1.5 and money = 5 do not exist): every reader of a money column but the output, IS NULL, COUNT, GROUP
    BY and the target of a write reads it as a number."""
    columns = _columns_of(root, rc, lambda column: tsql_schema.is_pg_money(column.target_type))
    if not columns:
        return
    written = set(_target_column_ids(root))
    for column, _ in list(_readers(root, rc, columns, _money_shown)):
        if isinstance(column, exp.Column) and not isinstance(column.this, exp.Star) and id(column) not in written \
                and not _money_key(column, root) and tsql_binding.order_item(column) is None:
            column.replace(exp.Cast(this=column.copy(), to=exp.DataType(this=exp.DataType.Type.DECIMAL)))


LONG_TYPES = ("LONG", "LONG RAW")


def _long_and_spatial(root, rc):
    """R44 (Oracle LONG / LONG RAW outside the output of a query) and R45 (SDO_GEOMETRY in an expression)."""
    if not rc.oracle:
        return
    for node, column in _readers(root, rc, _columns_of(root, rc, lambda c: c.target_type.upper() in LONG_TYPES)):
        rc.refuse("R44", node=node, column=column.name)
    for column in root.find_all(exp.Column):
        info = rc.column(column)
        parent = column.parent
        bare = isinstance(parent, exp.Select) or (isinstance(parent, exp.Alias) and isinstance(parent.parent,
                                                                                               exp.Select))
        if info is not None and info.tsql is None and not bare:
            rc.refuse("R45", node=column, column=info.name)
