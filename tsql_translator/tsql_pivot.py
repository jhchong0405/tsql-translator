import re
from dataclasses import dataclass

from sqlglot import exp

from . import tsql_edges
from . import tsql_expr
from . import tsql_odoo
from .tsql_arithmetic import (FLOAT_AGGREGATE_NAMES, float_aggregate_exit, is_float_aggregate, x03_avg_int, x03_sum_int,
                              x04_avg_decimal, x05_pg_float_avg)
from .tsql_base import (BIT_TYPES, NUMERIC_TYPES, TEXT_TYPES, USER_NODE, build_type, is_star, node_depth,
                        set_type)
from .tsql_base import owner_type as tsql_type
from .tsql_collation import _fold, _fold_text, _named, _record, _rules_on, output_collation
from .tsql_date_text import _parse, _target_kind
from .tsql_math import x25_stdev
from .tsql_names import catalogue_ident, free_ident, needs_expansion, shown_item
from .tsql_nodes import PLACE_ARGS, _ident, _swap, _type_copy, keep_place, own, wrap_in_place
from .tsql_outputs import (_base_output, _cte_query, _kind, _leftmost_select, _output_name, _select_sources,
                           _source_name, _star_columns)
from .tsql_rows import user_ref
from .tsql_types import bit_boolean, bit_value, kind


# -- Q18 PIVOT, Q19 UNPIVOT ---------------------------------------------------------------------------------------

@dataclass(frozen=True)
class PivotSpec:
    """One PIVOT clause with one aggregate, as ``_read_pivot`` reads it. ``columns``: the columns of ``source``
    (``_base_output``), or None; ``for_type``: the T-SQL type of the FOR column, or None; ``target``: the aggregate
    function of ``aggregate`` (``_cell_target``)."""
    pivot: exp.Expr
    source: exp.Expr
    columns: list
    for_col: exp.Expr
    for_type: exp.Expr
    values: list
    aggregate: exp.Expr
    target: exp.Expr

    @property
    def argument(self):
        return _cell_argument(self.target) if self.target is not None else None

    @property
    def used(self):
        return {c.name.lower() for c in self.aggregate.find_all(exp.Column)} | {self.for_col.name.lower()}

    @property
    def others(self):
        return [column for column in self.columns or () if column[0].lower() not in self.used]


def _read_pivot(pivot, rc):
    """The ``PivotSpec`` of ``pivot``, or None after a refusal: a form that Q18 does not read (R28, also a source whose
    columns the catalogue does not give), an aggregate with DISTINCT (R25)."""
    for_col, values = _for_column(pivot)
    if for_col is None or len(pivot.expressions) != 1:
        rc.refuse("R28", node=pivot)
        return None
    aggregate = pivot.expressions[0]
    bare = aggregate.unalias()
    if any(isinstance(arg, exp.Distinct) for arg in [bare.args.get("this")] + list(bare.expressions)):
        rc.refuse("R25", node=pivot, detail=PIVOT_DISTINCT_DETAIL)
        return None
    if isinstance(bare, exp.Count) and isinstance(bare.this, exp.Star):
        rc.refuse("R25", node=pivot, detail=PIVOT_COUNT_STAR_DETAIL)
        return None
    source, _ = _pivot_holder(pivot)
    columns = _base_output(source, rc)
    if columns is None and rc.typed:
        rc.refuse("R28", node=pivot)
        return None
    for column in list(aggregate.find_all(exp.Column)):
        _bind_column(column, source, columns, rc)
    for_col = _bind_column(for_col, source, columns, rc)
    return PivotSpec(pivot, source, columns, for_col, tsql_type(for_col), values, aggregate, _cell_target(aggregate))


def _bind_column(column, source, columns, rc):
    """A column of a PIVOT or UNPIVOT clause becomes a reference to the output ``columns`` of ``source``: with the T-SQL
    type of that column and with the name as the source writes it in the target text."""
    name = column.name.lower()
    dtype, key = next(((t, k) for n, t, k in columns or () if n.lower() == name), (None, None))
    if key is None and isinstance(source, exp.Subquery) and not (source.args.get("alias") or exp.TableAlias()).columns:
        select = _leftmost_select(source.this)
        item = next((i for i in (select.expressions if select is not None else ()) if isinstance(i, exp.Column)
                     and (_output_name(i) or "").lower() == name), None)
        key = item.meta_get("tsql_col") if item is not None else None
    new = user_ref(column.name, rc, column.table or None, dtype if dtype is not None else tsql_type(column), key)
    for mark in (USER_NODE, "line", "col"):
        new.this.meta[mark] = column.this.meta_get(mark)
    column.replace(new)
    return new


def _pivot_value(column_node, spec, rc):
    """The literal of one PIVOT IN value: a number when the FOR column is numeric (or untyped and the value looks
    like a number), a boolean for a PostgreSQL boolean column, the date literal of L01 for a date or time column
    (``_pivot_moment``), else a string."""
    name, dtype = column_node.name, spec.for_type
    if _date_type(spec.for_type):
        return _pivot_moment(column_node, dtype, rc)
    numeric_text = re.fullmatch(r"-?\d+(\.\d+)?", name) is not None
    if rc.postgres and dtype is not None and dtype.this in BIT_TYPES and name in ("0", "1"):
        return exp.Boolean(this=name == "1")
    if dtype is not None:
        if dtype.this in NUMERIC_TYPES or dtype.this in BIT_TYPES:
            return exp.Literal.number(name) if numeric_text else exp.Literal.string(name)
        return exp.Literal.string(name)
    return exp.Literal.number(name) if numeric_text else exp.Literal.string(name)


def _date_type(dtype):
    """True for a FOR column of a T-SQL date or time type that a text literal is converted to (L01)."""
    return dtype is not None and _target_kind(dtype)[0] not in (None, "datetimeoffset")


def _pivot_moment(column_node, dtype, rc):
    """The target literal of the IN value ``column_node`` converted to the date or time type ``dtype`` as L01 converts a
    text, with the date format of the session (R50 when SQL Server cannot)."""
    return _parse(column_node.name, *_target_kind(dtype), None, rc.session.get("dateformat", "mdy"), rc, safe=False,
                  node=column_node)


def _for_column(pivot):
    fields = pivot.args.get("fields") or []
    if len(fields) != 1 or not isinstance(fields[0], exp.In):
        return None, []
    return fields[0].this, list(fields[0].expressions)


def _pivot_holder(pivot):
    """(source node that carries the pivot, the pivot alias identifier)."""
    holder = pivot.parent
    alias = pivot.args.get("alias")
    return holder, (alias.this if alias is not None and alias.this is not None else None)


def _write_result_alias(pivot, rc):
    """The alias of a PIVOT / UNPIVOT result that Oracle keeps on its source, as the rename pass writes the qualifier of
    a reference to it."""
    alias = pivot.args.get("alias")
    if alias is not None and isinstance(alias.this, exp.Identifier):
        alias.set("this", free_ident(alias.this.name, rc.target, "table_alias"))


def _bare_source(source):
    """A copy of a pivot source without its PIVOT / UNPIVOT and without the joins that are nested on it."""
    new = source.copy()
    for key in PLACE_ARGS + ("pivots",):
        new.set(key, None)
    return new


def _table_as_derived(table, rc):
    """A table source with known catalogue columns as ``(SELECT c1, c2, .. FROM table [alias]) alias`` carrying
    the table's pivots, so that a column can be rewritten (Q18 on Oracle, ``_shown_source``); None when the columns are
    unknown."""
    info = rc.table(table)
    if info is None or not info.columns:
        return None
    inner_table = _bare_source(table)
    items = []
    for col in info.columns.values():
        ref = user_ref(col.name, rc, dtype=build_type(col.tsql) if col.tsql else None,
                       key=info.key + (col.name.lower(),))
        value = tsql_odoo.read_form(ref, col, rc)
        items.append(shown_item(ref, col) if value is ref else exp.Alias(
            this=value, alias=catalogue_ident(col.name, rc.target, "alias")))
    select = exp.Select(expressions=items)
    select.set("from_", exp.From(this=inner_table))
    alias = table.args.get("alias")
    name = alias.this.copy() if alias is not None and alias.this is not None \
        else free_ident(table.name, rc.target, "table_alias")
    new = keep_place(table, exp.Subquery(this=select, alias=exp.TableAlias(this=name)))
    new.set("pivots", [p.copy() for p in table.args.get("pivots") or ()])
    return new


def _shown_source(pivot, rc):
    """The PIVOT over a derived table when its source is a table with an Odoo jsonb column: the PIVOT reads and groups
    by the values that a query of the table shows (O01, O02), not by the JSON objects."""
    source = pivot.parent
    info = rc.table(source) if isinstance(source, exp.Table) else None
    if info is None or not any(needs_expansion(column, rc.target) for column in info.columns.values()):
        return pivot
    derived = _table_as_derived(source, rc)
    source.replace(derived)
    return derived.args["pivots"][0]


def _fold_item(source, for_name):
    """The select item of a derived table that is the text FOR column ``for_name``, when a fold of the item is the fold
    of the column: one SELECT (a branch of a set operation merges or adds rows by the text itself) that names the
    column, with no column list on the alias. Else None."""
    alias = source.args.get("alias")
    if not isinstance(source, exp.Subquery) or not isinstance(source.this, exp.Select) \
            or alias is not None and alias.columns:
        return None
    return next((item for item in source.this.expressions if (_output_name(item) or "").lower() == for_name.lower()
                 and _kind(item.unalias()) == "text"), None)


def _fold_pivot_source(pivot, source, for_name, rc):
    """Oracle PIVOT under T02: the FOR column of the source becomes UPPER(RTRIM(..)) AS <name>; a catalogue
    table becomes a derived table first. Returns the pivot that now holds the folded source, or None when the source
    has no such item (``_fold_item``)."""
    if isinstance(source, exp.Table):
        derived = _table_as_derived(source, rc) if _cte_query(source) is None else None
        if derived is None:
            return None
        source.replace(derived)
        source = derived
        pivot = derived.args["pivots"][0]
    item = _fold_item(source, for_name)
    if item is None:
        return None
    item.replace(_named(_fold(item.unalias(), "ci", rc), item, rc))
    return pivot


def _fold_in_case(spec, rc):
    """True when T02 folds the FOR column and the source of a native PIVOT has no item for the fold: a CTE, a ``*``, a
    set operation, a column list. The test of the CASE form folds the column itself."""
    if not _pivot_needs_fold(spec.for_type, spec.values, rc):
        return False
    source = spec.source
    if isinstance(source, exp.Table):
        return _cte_query(source) is not None
    return _fold_item(source, spec.for_col.name) is None


def _exact_values(spec, rc):
    """True when T02 applies to the FOR column and its collation tells the case (``COLLATE .._BIN2``, also behind a
    derived table or a CTE): the values match as in ``=``, which the test of the CASE form writes, and never by the fold
    of the native clause."""
    return _pivot_needs_fold(spec.for_type, spec.values, rc) and output_collation(
        spec.source, spec.for_col.name, rc) not in ("default", "ci", "ci_language")


def _pivot_needs_fold(dtype, values, rc):
    """True when T02 applies to the FOR column: it is text, or its type is unknown and a value holds a letter."""
    if not _rules_on(rc):
        return False
    if dtype is not None:
        return dtype.this in TEXT_TYPES
    return any(re.search(r"[^\W\d_]", v.name or "") for v in values)


def _groups_text(spec, rc):
    """True when the PIVOT groups its rows by a text column of the source (a column that is neither the FOR column
    nor an aggregate argument) under T02: Oracle's native PIVOT groups it in binary, SQL Server without case and
    trailing blanks. Q18 then writes the GROUP BY form on Oracle too, and T05 merges its text keys."""
    return _rules_on(rc) and any(dtype is not None and dtype.this in TEXT_TYPES for _, dtype, _ in spec.others)


def nest_clause_chains(root, rc):
    chained = [holder for holder in root.find_all(exp.Table, exp.Subquery) if len(holder.args.get("pivots") or ()) > 1]
    for holder in sorted(chained, key=node_depth, reverse=True):
        *first, last = holder.args["pivots"]
        source = _bare_source(holder)
        for pivot in first:
            if not pivot.alias:
                rc.refuse("R28", node=pivot)
                return
            source.set("pivots", [pivot.copy()])
            source = exp.Subquery(this=exp.Select(expressions=[exp.Star()]).from_(source, copy=False),
                                  alias=exp.TableAlias(this=pivot.args["alias"].this.copy()))
        source.set("pivots", [last.copy()])
        holder.replace(keep_place(holder, source))


PIVOT_DISTINCT_DETAIL = ("an aggregate of PIVOT with DISTINCT: SQL Server raises Msg 156 (incorrect syntax near "
                         "the keyword 'DISTINCT')")
PIVOT_COUNT_STAR_DETAIL = "COUNT(*) as the aggregate of PIVOT (SQL Server does not allow it there); count a column"


def q18_pivot(root, rc):
    """Q18 PIVOT. Oracle: ``IN (2023 AS "2023", 'PAID' AS PAID)`` (a number literal when the FOR column is numeric,
    else a string). Under T02 a text FOR column is folded in the source (a table source becomes a derived table with
    the catalogue columns) and the values with it; a source without known columns is then refused (R28). The alias of a
    value is spelled as the rename pass spells a reference to that column (quoted when it is not a plain name), so
    an outer ``SELECT [Paid]`` finds it. PostgreSQL (no PIVOT), and Oracle when the rows are grouped by a text column
    under T02 (``_groups_text``): the source becomes ``(SELECT <other source columns>, AGG(CASE WHEN col =
    value THEN v END) AS "value", .. FROM (source) s GROUP BY <other source columns>) p`` (T02 and T05 then fold
    the test and the text keys); without known source columns R28. Oracle takes that form too when the FOR column
    cannot be folded in the source (``_fold_in_case``) or must not be (``_exact_values``). Each cell of that form gets
    the X rule of P2 for its aggregate (X03 / X04: AVG and SUM of an integer, AVG of a decimal or money; X25: STDEV,
    STDEVP, VAR, VARP), and Oracle takes the form too when a cell needs one (``_cells_change``: a PIVOT clause takes
    only a bare aggregate) or the aggregate is a float aggregate (``_float_cells``: the float exit of X05 on each cell).
    A chain of clauses on one source is nested before the types (``nest_clause_chains``)."""
    for pivot in sorted(root.find_all(exp.Pivot), key=node_depth, reverse=True):
        if pivot.args.get("unpivot"):
            continue
        spec = _read_pivot(_shown_source(pivot, rc), rc)
        if spec is None:
            return None
        if _needs_case_form(spec, rc):
            root = _write_case_pivot(spec, rc, root)
            if root is None:
                return None
        elif not _write_native_pivot(spec, rc):
            return None
    return None


def _needs_case_form(spec, rc):
    """True when Q18 writes the GROUP BY form: PostgreSQL has no PIVOT; Oracle groups a text column in binary
    (``_groups_text``), takes only a bare aggregate (``_cells_change``, ``_float_cells``) and constant values (a date or
    time literal can be a TO_DATE call), and compares the FOR column in binary (``_fold_in_case``, ``_exact_values``).
    """
    return rc.postgres or _date_type(spec.for_type) or _exact_values(spec, rc) or spec.columns is not None and any(
        needs(spec, rc) for needs in (_groups_text, _cells_change, _float_cells, _fold_in_case))


def _write_native_pivot(spec, rc):
    """The Oracle PIVOT clause with typed IN values, in place; False after a refusal."""
    pivot, fold = spec.pivot, False
    if _pivot_needs_fold(spec.for_type, spec.values, rc):
        folded = _fold_pivot_source(pivot, spec.source, spec.for_col.name, rc)
        if folded is None:
            rc.refuse("R28", node=pivot)  # SQL Server matches the values without case: fold the source
            return False
        pivot, fold = folded, True
    items = []
    for value in spec.values:
        literal = _pivot_value(value, spec, rc)
        if fold and literal.is_string:
            literal = exp.Literal.string(_fold_text(literal.name, "ci"))
        alias = free_ident(value.name, rc.target, "column")
        alias.meta["tsql_raw"] = True
        items.append(exp.PivotAlias(this=literal, alias=alias))
    pivot.args["fields"][0].set("expressions", items)
    _write_result_alias(pivot, rc)
    if fold:
        _record(rc)
    rc.applied("Q18")
    return True


# The X rules of AVG and SUM (tsql_expr X03, X04) leave an aggregate inside PIVOT to Q18 (an Oracle
# PIVOT takes only a bare aggregate: ORA-56902), so Q18 applies them to each cell of the CASE form: AVG of an integer
# truncates and raises Msg 8115 when its int SUM overflows, AVG of a decimal or money keeps its scale (avg_scale),
# SUM of an int, smallint or tinyint raises Msg 8115 past the int range, AVG of a float is SUM / COUNT
# on PostgreSQL (x05_pg_float_avg). A PIVOT whose cells need a rule takes the CASE form on Oracle too.
PIVOT_CELL_FUNCTIONS = frozenset({x03_avg_int, x03_sum_int, x04_avg_decimal, x05_pg_float_avg, x25_stdev})


def _pivot_cell(cell, rc):
    """(rule id, new node) of the X rule of P2 that applies to the pivot cell aggregate ``cell`` (typed; the rules as
    tsql_expr registers them, for the node classes they want), or (None, ``cell``): no rule applies, the rule is off,
    or the build has no X rules."""
    for rule in getattr(tsql_expr, "EXPR_RULES", ()):
        if rule.fn not in PIVOT_CELL_FUNCTIONS or not isinstance(cell, rule.nodes) or not rule.wants(rc):
            continue
        new = rule.fn(cell, rc)
        if new is not None:
            return rule.id, new
    return None, cell


def _cells_change(spec, rc):
    """True when an X rule of P2 changes the cells of the pivot (then Oracle takes the CASE form too)."""
    return spec.argument is not None and _pivot_cell(_cell_target(spec.aggregate.copy()), rc)[0] is not None


def _cell_target(agg):
    """The aggregate of the pivot aggregate ``agg``: an aggregate function, or STDEVP, VAR and VARP (SQLGlot reads
    them as a function call); None without one."""
    if isinstance(agg, exp.Anonymous) and (agg.name or "").upper() in FLOAT_AGGREGATE_NAMES:
        return agg
    return agg if isinstance(agg, exp.AggFunc) else agg.find(exp.AggFunc)


def _cell_argument(target):
    if isinstance(target, exp.Anonymous):
        return (target.expressions or [None])[0]
    return target.this


def _set_cell_argument(target, value):
    if isinstance(target, exp.Anonymous):
        target.set("expressions", [value] + list(target.expressions[1:]))
    else:
        target.set("this", value)


def _float_cells(spec, rc):
    """True when the aggregate of the pivot is a float aggregate (SUM, AVG, STDEV, STDEVP, VAR, VARP) of a float
    value: an Oracle PIVOT takes only a bare aggregate (ORA-56902), so the float exit of X05 guards the cells of the
    CASE form (SQL Server raises Msg 8115 where the BINARY_DOUBLE sum is Infinity)."""
    agg = spec.aggregate
    if not is_float_aggregate(agg):
        return False
    argument = _cell_argument(agg)
    return argument is not None and kind(_type_copy(argument)) == "float"


def _case_cell(value, spec, rc):
    """``AGG(CASE WHEN <FOR column> = <value> THEN x END)`` with the X rule of the cell: the PIVOT aggregates ignore
    NULLs, and T04 can still rewrite a MIN / MAX of text (a FILTER clause would sit between T04's array form and its
    own FILTER: a syntax error)."""
    agg = spec.aggregate.copy()
    target = _cell_target(agg)
    condition = exp.EQ(this=spec.for_col.copy(), expression=_pivot_value(value, spec, rc))
    argument = _cell_argument(target)
    picked = exp.Case(ifs=[exp.If(this=condition, true=argument.copy())])
    set_type(picked, _type_copy(argument))
    _set_cell_argument(target, picked)
    rule, cell = _pivot_cell(target, rc)
    if rule is None:
        return agg
    rc.applied(rule)
    if target is agg:
        return cell
    target.replace(cell)
    return agg


def _write_case_pivot(spec, rc, root):
    """The pivot as ``(SELECT <other source columns>, <cells> FROM (source) s GROUP BY <other source columns>) p``;
    returns the statement root, None after a refusal."""
    if spec.columns is None or spec.values and spec.argument is None:
        rc.refuse("R28", node=spec.pivot)
        return None
    others = spec.others
    source_alias = spec.source.args.get("alias")
    source_name = source_alias.this.copy() if source_alias is not None and source_alias.this is not None \
        else _ident("s__")
    inner_source = _bare_source(spec.source)
    if inner_source.args.get("alias") is None:
        inner_source.set("alias", exp.TableAlias(this=source_name.copy()))
    items = [user_ref(name, rc, dtype=dtype, key=key) for name, dtype, key in others]
    items += [exp.Alias(this=_case_cell(value, spec, rc), alias=_ident(value.name, quoted=True))
              for value in spec.values]
    inner = exp.Select(expressions=items)
    inner.set("from_", exp.From(this=inner_source))
    if others:
        inner.set("group", exp.Group(expressions=[item.copy() for item in items[:len(others)]]))
    if rc.oracle and _float_cells(spec, rc):
        for item in inner.expressions[len(others):]:
            float_aggregate_exit(item.this, rc)
    _, alias_ident = _pivot_holder(spec.pivot)
    alias = alias_ident.copy() if alias_ident is not None else source_name.copy()
    new = keep_place(spec.source, exp.Subquery(this=inner, alias=exp.TableAlias(this=alias)))
    root = _swap(spec.source, new, root)
    rc.applied("Q18")
    return root


def _unpivot_labels(source, columns, rc):
    """The label of each IN column of an UNPIVOT: SQL Server shows the name of the source column as the source spells
    it (the catalogue name, the alias of a derived-table column, the column list of a CTE), not as the IN list spells
    it (``IN (ORDER_ID, [Customer_Id])`` over orders gives 'order_id' and 'customer_id'); a plain (all upper-case)
    Oracle catalogue name in lower case, as the catalogue views show it. The IN spelling when the source
    columns are unknown."""
    base = _base_output(source, rc) or []
    out = []
    for column in columns:
        hit = next(((n, k) for n, _, k in base if n.lower() == column.name.lower()), None)
        if hit is None:
            out.append(column.name)
            continue
        name, key = hit
        if key is not None and rc.oracle and name == name.upper():
            name = name.lower()
        out.append(name)
    return out


def _unpivot_stars(pivot, rc):
    """Oracle's UNPIVOT shows the name column before the value column, SQL Server's ``*`` the value column first: a
    ``*`` / ``u.*`` of the select that reads the UNPIVOT is written out in SQL Server's order (``_star_columns``).
    Returns False after R28, when the columns are unknown."""
    holder = pivot.parent
    select = holder.parent.parent if isinstance(holder.parent, (exp.From, exp.Join)) else None
    if not isinstance(select, exp.Select) or not any(is_star(i) for i in select.expressions):
        return True
    sources = _select_sources(select)
    items, changed = [], False
    for item in select.expressions:
        qualifier = item.table if is_star(item) and isinstance(item, exp.Column) else None
        if not is_star(item) or (qualifier and qualifier.lower() != (_source_name(holder) or "").lower()):
            items.append(item)
            continue
        columns = _star_columns(item, select, rc)
        if columns is None:
            rc.refuse("R28", node=pivot)
            return False
        for name_of_source, name, dtype, key in columns:
            items.append(user_ref(name, rc, name_of_source if len(sources) > 1 or qualifier else None, dtype, key))
        changed = True
    if changed:
        select.set("expressions", items)
    return True


def _n08_item(item, key):
    """True for a select item that N08 wrote for a ``*`` over the catalogue table ``key`` (a column, or the CAST AS
    TEXT of a json column)."""
    if isinstance(item, exp.Alias) and isinstance(item.this, exp.Cast):
        item = item.this.this
    return isinstance(item, exp.Column) and item.meta.get("nid") == -1 \
        and tuple(item.meta.get("tsql_col") or ())[:-1] == tuple(key)


def _unpivot_star_items(pivot, source, others, value_col, name_col, alias_ident, rc):
    """PostgreSQL, before Q19 builds the UNPIVOT of a table: N08 (P7) has written out the ``*`` of the select that
    reads it when a column of the table needs a rule of its own (an Odoo jsonb column), with the columns of the table,
    not of the UNPIVOT result (the IN columns, but no value and name column). That run of items becomes the columns
    of the result in SQL Server's order: the other columns, the value column, the name column. False after R28 when
    the run is not the whole table."""
    table = rc.table(source) if isinstance(source, exp.Table) else None
    holder = source.parent
    select = holder.parent if isinstance(holder, (exp.From, exp.Join)) else None
    if table is None or not table.columns or not isinstance(select, exp.Select):
        return True
    items = list(select.expressions)
    run = [index for index, item in enumerate(items) if _n08_item(item, table.key)]
    if not run:
        return True
    names = [c.name.lower() for c in table.columns.values()]
    if run != list(range(run[0], run[0] + len(names))) or [(items[i].alias_or_name or "").lower() for i in run] \
            != names:
        rc.refuse("R28", node=pivot)
        return False
    first = items[run[0]].this.this if isinstance(items[run[0]], exp.Alias) else items[run[0]]
    qualifier = alias_ident.name if alias_ident is not None and first.table else None
    info = {c.name.lower(): c for c in table.columns.values()}
    new = []
    for name in others:
        new.append(shown_item(user_ref(name, rc, qualifier), info.get(name.lower())))
    new += [user_ref(value_col.name, rc, qualifier), user_ref(name_col.name, rc, qualifier)]
    select.set("expressions", items[:run[0]] + new + items[run[-1] + 1:])
    return True


def q19_unpivot(root, rc):
    """Q19 UNPIVOT. The label of a row is the name of its source column as the source spells it
    (``_unpivot_labels``). Oracle: ``IN (price AS 'price', weight AS 'weight')``, and a ``*`` of the UNPIVOT result
    is written out with the value column before the name column, as SQL Server shows it (``_unpivot_stars``).
    PostgreSQL: ``(SELECT s.<other columns>, u__.val, u__.attr FROM (source) s CROSS JOIN LATERAL (VALUES ('price',
    s.price), ('weight', s.weight)) AS u__(attr, val) WHERE u__.val IS NOT NULL) u`` (T-SQL drops NULLs); the source
    is a table, a derived table or a CTE (``_base_output``). An Odoo translated or company-dependent column of a table
    source is read there with its O01 / O02 form (``tsql_odoo.read_form``: the IN values and the columns that the
    UNPIVOT passes through), and a ``*`` that N08 wrote out shows the columns of the result
    (``_unpivot_star_items``)."""
    for pivot in sorted(root.find_all(exp.Pivot), key=node_depth, reverse=True):
        if not pivot.args.get("unpivot"):
            continue
        fields = pivot.args.get("fields") or []
        if len(fields) != 1 or not isinstance(fields[0], exp.In) or len(pivot.expressions) != 1:
            rc.refuse("R28", node=pivot)
            return None
        name_col = fields[0].this
        value_col = pivot.expressions[0]
        columns = list(fields[0].expressions)
        source, alias_ident = _pivot_holder(pivot)
        labels = _unpivot_labels(source, columns, rc)
        if rc.oracle:
            if not _unpivot_stars(pivot, rc):
                return None
            output = _base_output(source, rc)
            fields[0].set("expressions", [exp.PivotAlias(this=_bind_column(c, source, output, rc),
                                                         alias=exp.Literal.string(label))
                                          for c, label in zip(columns, labels)])
            for made in (name_col, value_col):
                made.replace(user_ref(made.name, rc))
            _write_result_alias(pivot, rc)
            rc.applied("Q19")
            continue
        source_columns = _base_output(source, rc)
        if source_columns is None:
            rc.refuse("R28", node=pivot)
            return None
        unpivoted = {c.name.lower() for c in columns}
        others = [name for name, _, _ in source_columns if name.lower() not in unpivoted]
        if not _unpivot_star_items(pivot, source, others, value_col, name_col, alias_ident, rc):
            return None
        source_alias = source.args.get("alias")
        s_name = source_alias.this.name if source_alias is not None and source_alias.this is not None else "s__"
        made_name = "u___" if s_name.lower() == "u__" else "u__"
        inner_source = _bare_source(source)
        if inner_source.args.get("alias") is None:
            inner_source.set("alias", exp.TableAlias(this=_ident(s_name)))
        table = rc.table(source) if isinstance(source, exp.Table) else None
        odoo = {c.name.lower(): c for c in table.columns.values()} if table is not None and table.columns else {}

        def read(name):
            # an Odoo translated or company-dependent column of a table source: its O01 / O02 read (the UNPIVOT
            # result is not the table to O01 / O02, tsql_odoo._reads)
            return tsql_odoo.read_form(user_ref(name, rc, s_name), odoo.get(name.lower()), rc)

        rows = [exp.Tuple(expressions=[exp.Literal.string(label), read(c.name)]) for c, label in zip(columns, labels)]
        _unpivot_bits(columns, rows, source_columns, rc)
        lateral_alias = exp.TableAlias(this=_ident(made_name), columns=[
            free_ident(column.name, rc.target, "column") for column in (name_col, value_col)])
        lateral = exp.Lateral(this=exp.Subquery(this=exp.Values(expressions=rows)), alias=lateral_alias)
        passed = [(n, read(n)) for n in others]
        inner = exp.Select(expressions=[v if isinstance(v, exp.Column) else
                                        exp.Alias(this=v, alias=free_ident(n, rc.target, "alias")) for n, v in passed]
                           + [user_ref(value_col.name, rc, made_name), user_ref(name_col.name, rc, made_name)])
        inner.set("from_", exp.From(this=inner_source))
        inner.set("joins", [exp.Join(this=lateral, kind="CROSS")])
        inner.set("where", exp.Where(this=exp.Not(this=exp.Is(this=user_ref(value_col.name, rc, made_name),
                                                                expression=exp.Null()))))
        alias = alias_ident.copy() if alias_ident is not None else free_ident(s_name, rc.target, "table_alias")
        root = _swap(source, keep_place(source, exp.Subquery(this=inner, alias=exp.TableAlias(this=alias))), root)
        rc.applied("Q19")
    return None


def _unpivot_bits(columns, rows, source_columns, rc):
    """The bit form of the value column of the VALUES rows of a PostgreSQL UNPIVOT: SQL Server requires one type of the
    unpivoted columns, but a bit column of the source is a
    boolean there and a bit variable value an integer ("VALUES types boolean and integer cannot be matched"); when
    both forms meet, the integer ones take ``CAST(v AS BOOLEAN)``, as in a set operation (``tsql_edges.pg_bit_form``).
    """
    types = {name.lower(): dtype for name, dtype, _ in source_columns}
    bits = [i for i, c in enumerate(columns) if kind(types.get(c.name.lower())) == "bit"]
    booleans = [i for i in bits if bit_value(columns[i]) and bit_boolean(columns[i], rc)]
    if not booleans or len(booleans) == len(bits):
        return
    for i in bits:
        if i not in booleans:
            wrap_in_place(rows[i].expressions[1], lambda v: own(
                tsql_edges._pg_boolean_of(v), "Q19", "bit", strict=True))
    rc.applied("Q19")
