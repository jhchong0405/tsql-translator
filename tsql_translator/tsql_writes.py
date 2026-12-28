import re
from decimal import Decimal, InvalidOperation
from itertools import takewhile

from sqlglot import exp
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.qualify import qualify
from sqlglot.tokens import TokenType

from . import tsql_binding
from . import tsql_names
from . import tsql_query
from .tsql_assign import write_values, written_cte
from .tsql_base import (DATE_TYPES, FLOAT_TYPES, NUMERIC_TYPES, REFUSALS, REFUSAL_VARIANTS, T, TEXT_TYPES, build_type,
                        insert_columns, is_assignment, is_default, is_real, is_star, is_untyped_null, literal_text, raw,
                        str_literal, table_info, text_length, unparen)
from .tsql_base import owner_type as tsql_type
from .tsql_collation import _strip_folds
from .tsql_nodes import _result_branches, cast_to, fn, keys_cover, own, wrap_in_place
from .tsql_rows import one_row


# -- small helpers -----------------------------------------------------------------------------------------------

def _expr(value):
    """``value`` when it is a node, else None (SQLGlot 30.23.0 keeps False in empty args such as ``Delete.this``,
    ``Delete.using`` and ``Returning.into``)."""
    return value if isinstance(value, exp.Expr) else None


def _made(node):
    """A node that a rule made: the rename pass writes it as it is."""
    return raw(node)


def _ident(name):
    return exp.Identifier(this=name, quoted=False)


def _col(name, table=None):
    """A made column reference (``rid_``, ``s_.v1_``, ``o.ROWID``). ``table`` is a made name or an identifier from
    ``_Source.made_qualifier`` (the rename pass does not touch a made column, so its qualifier must already be in
    the spelling that the pass gives the FROM item)."""
    col = exp.Column(this=_ident(name), table=_ident(table) if isinstance(table, str) else table)
    return _made(col)


# PostgreSQL ctid is unique only inside one table: a partitioned table (the catalogue reads relkind 'p' as a table)
# repeats it in each partition. Every PostgreSQL row-locator form compares (tableoid, ctid); Oracle ROWID is unique
# across partitions.

def _locator_items(rc, table=None):
    """[made columns] that locate a row: Oracle [ROWID]; PostgreSQL [tableoid, ctid] (``table``: their qualifier, a
    made name or an identifier of ``_Source.made_qualifier``)."""
    names = ["ROWID"] if rc.oracle else ["tableoid", "ctid"]
    return [_col(n, table.copy() if isinstance(table, exp.Expr) else table) for n in names]


def _locator_aliases(rc, table=None):
    """The locator items as ``rid_`` (and ``tid_`` for tableoid on PostgreSQL)."""
    items = _locator_items(rc, table)
    names = ["rid_"] if rc.oracle else ["tid_", "rid_"]
    return [exp.Alias(this=item, alias=_made(_ident(name))) for item, name in zip(items, names)]


def _locator_in(rc, picker):
    """``ROWID IN (SELECT ..)`` / PostgreSQL ``(tableoid, ctid) IN (SELECT ..)`` over the picker query."""
    left = _locator_items(rc)
    return exp.In(this=left[0] if len(left) == 1 else exp.Tuple(expressions=left), query=exp.Subquery(this=picker))


def _locator_eq(rc, left_table, right_table, right_names=None):
    """``a.ROWID = s_.rid_`` / PostgreSQL ``a.ctid = s_.rid_ AND a.tableoid = s_.tid_`` (``right_names``: the
    names on the right, default the left names)."""
    left = _locator_items(rc, left_table)
    names = right_names or [c.name for c in left]
    right = [_col(n, right_table.copy() if isinstance(right_table, exp.Expr) else right_table) for n in names]
    pairs = [exp.EQ(this=a, expression=b) for a, b in zip(left, right)]
    pairs.reverse()  # ctid first: the TID scan condition
    return _and_all(pairs)


def _qual_col(name, table, rc):
    """A made column ``name`` (ROWID, ctid) qualified with the name that the rename pass gives the FROM item
    ``table`` (its alias, else its catalogue spelling)."""
    return _col(name, _Source(table, None, rc, {}).made_qualifier(rc))


def _alias(name):
    return _made(exp.TableAlias(this=_ident(name)))


def _paren_if_connector(node):
    return exp.Paren(this=node) if isinstance(node, (exp.Connector, exp.Not)) else node


def _and_all(conditions):
    items = [c for c in conditions if c is not None]
    if not items:
        return None
    out = _paren_if_connector(items[0])
    for item in items[1:]:
        out = exp.And(this=out, expression=_paren_if_connector(item))
    return out


def _conjuncts(node):
    """The AND parts of a condition (through parentheses)."""
    if node is None:
        return []
    if isinstance(node, exp.Paren):
        return _conjuncts(node.this)
    if isinstance(node, exp.And):
        return _conjuncts(node.this) + _conjuncts(node.expression)
    return [node]


def _where_of(node):
    where = node.args.get("where")
    return where.this if isinstance(where, exp.Where) else None


def _free_names(root, *wanted):
    used = {name.lower() for node in root.find_all(exp.Table, exp.TableAlias) for name in (node.name,) if name}
    out = {}
    for name in wanted:
        free, number = name, 0
        while free in used:
            number += 1
            free = "%s_%d" % (name.rstrip("_"), number)
        used.add(free)
        out[name] = free
    return out


def _user_columns(node):
    """The column references of ``node``, without the name of a sequence (NEXT VALUE FOR s: SQLGlot reads it as a
    column)."""
    return [column for column in node.find_all(exp.Column) if column.find_ancestor(exp.NextValueFor) is None]


def _ctes(root):
    with_ = root.args.get("with_")
    out = {}
    if isinstance(with_, exp.With):
        for cte in with_.expressions:
            alias = cte.args.get("alias")
            if alias is not None and alias.name:
                out[alias.name.lower()] = cte
    return out


def _table_names(node):
    """Lower names of the unqualified tables that ``node`` reads (CTE references)."""
    return {t.name.lower() for t in node.find_all(exp.Table) if t.name and not t.args.get("db")
            and not t.args.get("catalog")}


def _int_text(value):
    node = exp.Literal.number(abs(value))
    return exp.Neg(this=node) if value < 0 else node


def _number_literal(text):
    value = Decimal(text)
    node = exp.Literal.number(format(abs(value), "f"))
    return exp.Neg(this=node) if value < 0 else node


def _literal_number(node):
    """Decimal of a number literal (also ``-n``, ``(n)`` and ``-(-n)``), else None."""
    if isinstance(node, exp.Paren):
        return _literal_number(node.this)
    if isinstance(node, exp.Neg):
        inner = _literal_number(node.this)
        return -inner if inner is not None else None
    if isinstance(node, exp.Literal) and not node.is_string:
        try:
            return Decimal(node.name)
        except InvalidOperation:
            return None
    return None


def _target_table(node):
    """The exp.Table of an INSERT target (``t`` or ``t (cols)``)."""
    if isinstance(node, exp.Schema):
        node = node.this
    return node if isinstance(node, exp.Table) else None


TEXT_WRAPPER_CALLS = ("TRIM", "RTRIM", "LTRIM", "UPPER", "LOWER", "NLSSORT")


def _strip_one(node):
    """The node under one text-rule wrapper of T02/T03, or None: UPPER, LOWER, RTRIM, LTRIM, TRIM, NLSSORT,
    parentheses, COLLATE, and the Oracle blank guard ``NVL2(x, NVL(RTRIM(x), ' '), NULL)`` of the query rules
    (``meta["tsql_rtrim"]``)."""
    if isinstance(node, (exp.Paren, exp.Upper, exp.Lower, exp.Collate, exp.Trim)):
        return node.this
    if isinstance(node, exp.Anonymous) and node.expressions and (
            (node.name or "").upper() in TEXT_WRAPPER_CALLS or node.meta_get("tsql_rtrim")):
        return node.expressions[0]
    if isinstance(node, exp.Nvl2) and node.meta_get("tsql_rtrim"):
        return node.this
    return None


def _strip_wrappers(node):
    """The operand under the text-rule wrappers of T02 (``_strip_one``)."""
    while True:
        inner = _strip_one(node)
        if inner is None:
            return node
        node = inner


def _operand_kind(node):
    """``_known`` of a comparison operand as the user wrote it: the operand under every T02/T03 wrapper. The type of a
    wrapper itself does not count: the query rules give a wrapper of an operand of unknown type a default text type,
    and M08 must still refuse that comparison (R19)."""
    return _known(_strip_wrappers(node))


# -- sources of UPDATE .. FROM and DELETE .. FROM (M06, M07, M10) -------------------------------------------------

class _Source:
    """One FROM item of a write: the node (Table, Subquery, ..), its Join (None for the first item), the item that its
    join is nested in (``within``: ``a JOIN b JOIN c ON .. ON ..`` nests c in b), the name that qualifies its columns
    (alias, else table name), and the catalogue table or the CTE that it names."""

    def __init__(self, node, join, rc, ctes, within=None):
        self.node = node
        self.join = join
        self.within = within
        self.rc = rc
        self.ctes = ctes
        alias = node.args.get("alias")
        self.aliased = alias is not None and bool(alias.name)
        self.name = (node.alias_or_name or "").lower()
        self.table = isinstance(node, exp.Table) and not isinstance(node.this, exp.Dot)
        self.table_name = node.name.lower() if self.table else None
        self.db = (node.db or "").lower() if self.table else ""
        self.cte = ctes.get(self.table_name) if self.table and not self.db and not node.catalog else None
        self.info = table_info(rc, node) if self.table and self.cte is None else None

    def qualifier(self):
        """A copy of the user's identifier that qualifies this source's columns: for copies of the user's columns
        (the rename pass spells them through its qualifier map)."""
        alias = self.node.args.get("alias")
        if alias is not None and alias.this is not None:
            return alias.this.copy()
        return self.node.this.copy() if isinstance(self.node.this, exp.Identifier) else _ident(self.name)

    def made_qualifier(self, rc):
        """The qualifier of a made column (``a.ROWID``, ``s.*``) in the spelling that the rename pass (P13) gives
        this FROM item: an alias as ``free_ident``, a catalogue table in its catalogue spelling."""
        alias = self.node.args.get("alias")
        if alias is not None and alias.this is not None and alias.name:
            return _made(tsql_names.free_ident(alias.name, rc.target, "table_alias"))
        if self.info is not None:
            name = (self.info.synonym or self.info.name) if rc.oracle else self.info.name
            return _made(tsql_names.catalogue_ident(name, rc.target, "table"))
        return _made(tsql_names.free_ident(self.node.name or self.name, rc.target, "table"))

    def query(self):
        """(kind, source node, column list) of the rows of a FROM item that is no catalogue table
        (``tsql_binding.describe``; the CTE that the statement gives for the name)."""
        if self.cte is None:
            return tsql_binding.describe(self.node, None)[:3]
        alias = self.cte.args.get("alias")
        return "derived", self.cte.this, tuple(c.name.lower() for c in alias.columns) if alias is not None else ()

    def names(self):
        """Lower output column names in their order, or None when unknown (a star, a function)."""
        return list(self.info.columns) if self.info is not None else tsql_binding.outputs(*self.query())

    def columns(self):
        """The set of ``names``, or None when unknown."""
        names = self.names()
        return set(names) if names is not None else None

    def inner(self):
        """True for a FROM item that an inner join (or a comma / CROSS JOIN) adds, also through each join that it is
        nested in."""
        if self.within is not None and not self.within.inner():
            return False
        join = self.join
        if join is None:
            return True
        return not join.side and (join.kind or "").upper() in ("", "INNER", "CROSS") and not join.args.get("using") \
            and not isinstance(self.node, (exp.Lateral, exp.Unnest))


def _sources(from_node, rc, ctes):
    """[_Source] of a FROM clause in the written order (the joins may sit on the first table, as the T-SQL parser puts
    them; the joins of a joined table directly after it)."""
    if from_node is None:
        return []
    first = from_node.this if isinstance(from_node, exp.From) else from_node
    out = [_Source(first, None, rc, ctes)]
    joins = list(first.args.get("joins") or ()) + list(
        (from_node.args.get("joins") if isinstance(from_node, exp.From) else None) or ())
    stack = [(join, None) for join in reversed(joins)]
    while stack:
        join, within = stack.pop()
        source = _Source(join.this, join, rc, ctes, within)
        out.append(source)
        stack.extend((inner, source) for inner in reversed(join.this.args.get("joins") or ()))
    return out


def _bind_target(target, sources, rc):
    """The FROM item that ``UPDATE <target>`` / ``DELETE <target>`` changes, by the SQL Server binding rule (an
    alias first; else the one reference to that table of the catalogue, the unaliased one when there are several);
    None when the target is not in FROM, also when an aliased FROM table of another owner has the same name. Refuses an
    ambiguous target, and a FROM table without an alias that has the same name under another owner when one of the two
    names has no owner (which table SQL Server changes there is not proved)."""
    name = target.name.lower()
    unqualified = not target.args.get("db") and not target.args.get("catalog")
    if unqualified:
        by_alias = [s for s in sources if s.aliased and s.name == name]
        if len(by_alias) == 1:
            return by_alias[0]
        if len(by_alias) > 1:
            rc.refuse("R25", node=target, detail="the target %s names several FROM items" % target.name)
            return None
    info = table_info(rc, target)
    same = [s for s in sources if s.info is not None and info is not None and s.info.key == info.key]
    unaliased = [s for s in same if not s.aliased]
    if len(unaliased) == 1:
        return unaliased[0]
    if len(same) == 1:
        return same[0]
    if same:
        rc.refuse("R25", node=target, detail="the target %s appears several times in FROM" % target.name)
        return None
    other = next((s for s in sources if s.table and not s.aliased and s.table_name == name
                  and (unqualified or not s.db)), None)
    if other is not None:
        written = exp.table_(other.node.this.copy(), db=other.node.args.get("db"),
                             catalog=other.node.args.get("catalog"))
        rc.refuse("R25", node=target, detail="the target %s and the FROM table %s have one name and are not one table: "
                  "write the owner of both, or give the FROM table that you change an alias and name the alias"
                  % (target.sql(dialect="tsql"), written.sql(dialect="tsql")))
    return None


def _bind_write_target(root, target, from_node, verb, rc):
    ctes = _ctes(root)
    sources = _sources(from_node, rc, ctes)
    bound = _bind_target(target, sources, rc)
    source = bound if bound is not None else _Source(target, None, rc, ctes)
    if not source.table or source.cte is not None or source.info is None:
        rc.refuse("R25", node=target, detail="the target of %s .. FROM must be a table of the catalogue" % verb)
        return None
    table = source.node.copy()
    table.set("joins", None)
    return sources, source, bound is not None, [s for s in sources if s is not source], table


def _owner(column, sources):
    """The source that a column of the write belongs to (its qualifier, else the one source with that column
    name), or None (unknown: the callers treat it as another source)."""
    qualifier = (column.table or "").lower()
    if qualifier:
        found = [s for s in sources if s.name == qualifier]
        return found[0] if len(found) == 1 else None
    name = column.name.lower()
    found = [s for s in sources if (s.columns() or set()) and name in s.columns()]
    return found[0] if len(found) == 1 else None


def _uses_others(eq, target, sources, rc, ctes):
    """True when the value of the SET item ``eq`` reads a FROM item other than the target. A column that a subquery of
    the value finds in its own FROM reads no item of the write; an unknown one counts as another item."""
    for column in _user_columns(eq.expression):
        qualifier = (column.table or "").lower()
        if qualifier and _bound_inside(column, eq, qualifier):
            continue
        if isinstance(column.this, exp.Star):
            return True
        inside = False if qualifier else _m07_inner_has(column, eq, rc, ctes)
        if inside:
            continue
        if inside is None or _owner(column, sources) is not target:
            return True
    return False


def _same_column(a, b):
    """True when two column references of one SELECT read one column (a name without a qualifier is in one FROM item
    only, else SQL Server refuses it)."""
    if not isinstance(a, exp.Column) or not isinstance(b, exp.Column) or is_star(a) or is_star(b):
        return False
    return a.name.lower() == b.name.lower() and (not a.table or not b.table or a.table.lower() == b.table.lower())


def _one_row(source):
    kind, body, _ = source.query()
    if kind == "values":
        return len(body.expressions) == 1
    return isinstance(body, exp.Select) and one_row(body)


def _literal_columns(rows, columns):
    for i, name in enumerate(columns):
        cells = [unparen(row.expressions[i]) for row in rows if len(row.expressions) > i]
        numbers = [_literal_number(cell) for cell in cells]
        texts = [cell.name.rstrip(" ").upper() if isinstance(cell, exp.Literal) and cell.is_string
                 and cell.name.isascii() else None for cell in cells]
        if any(len(cells) == len(rows) == len(set(values)) and None not in values for values in (numbers, texts)):
            yield name


def _unique_key_source(source):
    """The unique keys of a FROM item (``[{columns}]`` as the keys of a TableInfo): the P/U keys of a table, also when
    a query over this one table shows them; the GROUP BY columns, every column of a DISTINCT, and the PARTITION BY
    columns with their ROW_NUMBER, of a derived table or CTE; a column of different literals of a VALUES list. A key
    column is the output name (the column list of the alias or of the CTE, else the name of the item) at the position
    of the item that shows it. The keys of a query have the type "Q": it compares its texts as SQL Server does, a
    P/U key of the target database does not (W15)."""
    if source.info is not None:
        return source.info.keys
    kind, body, columns = source.query()
    if kind == "values":
        return [{"type": "Q", "columns": [name]} for name in _literal_columns(body.expressions, columns)]
    names = tsql_binding.outputs(kind, body, columns)
    if names is None or not isinstance(body, exp.Select):
        return []
    relations = [relation for relation, _ in tsql_binding.joined_relations(body)]
    inside = {"", *((relation.alias_or_name or "").lower() for relation in relations)}
    shown = []
    for name, item in zip(names, body.expressions):
        value = _key_operand(item.unalias())
        if isinstance(value, (exp.Min, exp.Max)) and body.args.get("group") is not None:
            value = value.this
        if isinstance(value, exp.Column) and value.table.lower() in inside:
            shown.append((name, value))

    def names_of(values):
        return [next((name for name, item in shown if _same_column(item, _key_operand(value))), None)
                for value in values]

    group = body.args.get("group")
    keys = [("Q", [name] + names_of(item.unalias().args.get("partition_by") or ()))
            for name, item in zip(names, body.expressions)
            if isinstance(item.unalias(), exp.Window) and isinstance(item.unalias().this, exp.RowNumber)]
    if group is not None:
        items = tsql_binding.group_items(group)
        if not any(total for _, total in items):
            keys.append(("Q", names_of([item for item, _ in items])))
    elif body.args.get("distinct") is not None:
        keys.append(("Q", names))
    elif len(relations) == 1 and not relations[0].args.get("pivots"):
        before = source.ctes
        if source.cte is not None:
            before = dict(takewhile(lambda item: item[0] != source.table_name, before.items()))
        inner = _Source(relations[0], None, source.rc, before)
        keys += [(key["type"], names_of([exp.column(name, table=inner.name) for name in key["columns"]]))
                 for key in _unique_key_source(inner)]
    return [{"type": kind, "columns": key} for kind, key in keys
            if key and all(name and names.count(name) == 1 for name in key)]


def _unique_join(target, others, sources, where, rc):
    """M06/R18: True when every other FROM item matches at most one row per target row: it has one row by its form, or
    its equality conditions pin a unique key of it to expressions of the target (or of items already proved unique) and
    literals. W15: a text key of the target database, which can hold two keys that SQL Server compares as equal."""
    inner_conds = [c for s in sources if s.inner() and s.join is not None for c in _conjuncts(s.join.args.get("on"))]
    inner_conds += _conjuncts(where)
    proven = [target]
    changed = True
    while changed:
        changed = False
        for source in others:
            if source in proven:
                continue
            conds = inner_conds if source.inner() else _conjuncts(source.join.args.get("on"))
            pinned, texts = set(), set()
            for cond in conds:
                if not isinstance(cond, exp.EQ):
                    continue
                for side, b in ((cond.this, cond.expression), (cond.expression, cond.this)):
                    a = _key_operand(side)
                    if isinstance(a, exp.Column) and _owner(a, sources) is source and _only_from(b, proven, sources):
                        pinned.add(a.name.lower())
                        if a is not side:
                            texts.add(a.name.lower())
            covered = [key for key in _unique_key_source(source) if keys_cover([key], pinned)]
            if covered or _one_row(source):
                if covered and all(key["type"] != "Q" and texts.intersection(map(str.lower, key["columns"]))
                                   for key in covered):
                    rc.warn("W15", rule="M06")
                proven.append(source)
                changed = True
    return all(s in proven for s in others)


def _only_from(node, proven, sources):
    if node.find(exp.Subquery, exp.Select) is not None:
        return False
    for column in _user_columns(node):
        if _owner(column, sources) not in proven:
            return False
    return True


def _from_without(sources, keep):
    """([nodes of the FROM items in ``keep``], [the ON conditions of every join]) for the comma-join forms (inner
    joins only: an ON condition is then the same as a WHERE condition; the ON of the target's own join is kept)."""
    nodes = [s.node.copy() for s in keep]
    for node in nodes:
        node.set("joins", None)
    conditions = [s.join.args["on"].copy() for s in sources if s.join is not None and s.join.args.get("on")]
    return nodes, conditions


def _comma_from(nodes):
    """``FROM n1, n2, ..`` of an UPDATE or DELETE: SQLGlot 30.23.0 writes the comma joins of a FROM clause only from
    its first item (``Table.joins`` / ``Subquery.joins``), never from the statement node (``Update.joins`` is not
    written: a three-table UPDATE .. FROM lost every item after the first)."""
    first = nodes[0]
    if len(nodes) > 1:
        first.set("joins", [exp.Join(this=n) for n in nodes[1:]])
    return exp.From(this=first)


def _select_from(nodes):
    """A SELECT shell with ``FROM n1, n2, ..`` (comma joins)."""
    select = exp.Select()
    select.set("from_", exp.From(this=nodes[0]))
    if len(nodes) > 1:
        select.set("joins", [exp.Join(this=n) for n in nodes[1:]])
    return select


def _select_from_written(from_node, extra=None):
    """A SELECT shell with a copy of the FROM clause as the user wrote it (joins and their kinds kept); ``extra`` is
    a table added as one more comma join (an UPDATE target that the FROM does not name)."""
    first = (from_node.this if isinstance(from_node, exp.From) else from_node).copy()
    joins = list(first.args.get("joins") or ())
    first.set("joins", None)
    if isinstance(from_node, exp.From) and from_node.args.get("joins"):
        joins += [j.copy() for j in from_node.args["joins"]]
    if extra is not None:
        joins.append(exp.Join(this=extra))
    select = exp.Select()
    select.set("from_", exp.From(this=first))
    if joins:
        select.set("joins", joins)
    return select


def _is_view(info):
    return info is not None and (info.kind or "").upper() not in ("TABLE", "")


# -- M08: text comparisons of a write; W15 ------------------------------------------------------------------------

WRITE_COMPARISONS = (exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE, exp.Like, exp.ILike, exp.In, exp.Between,
                     exp.NullSafeEQ, exp.NullSafeNEQ)


def _known(node):
    """"null", "text", "other" (a known non-text operand) or None (type unknown) of one comparison operand. A scalar
    subquery has the kind of its one select item."""
    if node is None:
        return "other"
    if isinstance(node, exp.Null):
        return "null"
    if str_literal(node):
        return "text"
    if isinstance(node, (exp.Literal, exp.Boolean)) or (isinstance(node, exp.Neg)
                                                        and isinstance(node.this, exp.Literal)):
        return "other"
    if isinstance(node, (exp.Subquery, exp.Select)):
        query = node.unnest() if isinstance(node, exp.Subquery) else node
        if isinstance(query, exp.Select) and len(query.expressions) == 1:
            item = query.expressions[0]
            return _operand_kind(item.this if isinstance(item, exp.Alias) else item)
        return "other"
    if isinstance(node, exp.Tuple):
        return "other"
    dtype = tsql_type(node)
    if dtype is None:
        return None
    return "text" if dtype.this in TEXT_TYPES else "other"


def _operands(node):
    if isinstance(node, exp.In):
        operands = [node.this] + list(node.expressions or [])
        if _expr(node.args.get("query")) is not None:
            operands.append(node.args["query"])
        return operands
    if isinstance(node, exp.Between):
        return [node.this, node.args.get("low"), node.args.get("high")]
    return [node.this, node.expression]


def _text_rules_switched_off(rc):
    """True when T02 (SQL Server text rules, ``tsql_query.TEXT_RULES``) is registered but disabled (a negative-control
    run): the text comparisons of the write would then not follow SQL Server. A build without the text rules is
    refused by a caller (``tsql.write_problem``: every T-SQL Write gets R25 there), so a missing T02 is not
    refused here; the checks then measure the write rules alone."""
    return not rc.enabled("T02") and any(rule.id == "T02" for rule in getattr(tsql_query, "TEXT_RULES", ()))


def m08_write_text(root, rc):
    """M08: the text comparisons in WHERE, ON and the subqueries of
    a write follow the SQL Server text rules (case-insensitive, trailing spaces ignored: u15 changes 8 rows on SQL
    Server and 1 row without them). T02 (P11) makes them; ``RuleContext.text_rules`` is always True in Write.

    * A comparison whose operand types are unknown cannot be matched as SQL Server matches it: R19.
    * T02 is registered but disabled: R19 (the rows of a text comparison, grouping or sort would differ).
    * Every SET item is still ``column = value`` (an earlier rule that turned it into a predicate: R25).
    * A write of a column that the catalogue marks as identity (an identity column or, on PostgreSQL, a serial
      ``nextval`` default): R25 (SQL Server refuses an explicit value, Msg 544 / 8102; the targets can store it). An
      INSERT without a column list (also the INSERT of a MERGE) into such a table gets its column list, or R25 when
      the number of its values is not the number of the other columns; on PostgreSQL R25 also for fewer or an unknown
      number of values for a table without an identity column (the table above ``_insert_value_count``).
    * PostgreSQL: a write into an Odoo jsonb column (R46; translatable and company-dependent columns need O03).
    * W15: a write of a text column of a P/U key (the targets compare keys with case and trailing spaces)."""
    if isinstance(root, (exp.Create, exp.Alter, exp.Drop, exp.TruncateTable)):
        return None
    _check_set_items(root, rc)
    for node in root.find_all(*WRITE_COMPARISONS):
        if node.find_ancestor(exp.Returning) is not None or is_assignment(node):
            continue
        kinds = [k for k in (_operand_kind(o) for o in _operands(node)) if k != "null"]
        if None in kinds and ("text" in kinds or all(k is None for k in kinds)):
            rc.refuse("R19", node=node)
            return None
    if _text_rules_switched_off(rc):
        rc.refuse("R19", node=root, message=REFUSAL_VARIANTS["R19_text_rules"])
        return None
    written = _written_columns(root, rc)
    if _check_identity_writes(root, written, rc):
        return None
    if not root.args.get("default"):
        _check_jsonb_writes(written, rc)
    _w15_text_keys(written, rc)
    return None


def _check_set_items(root, rc):
    """Spec 3: a write runs exactly what SQL Server runs. Each SET item of an UPDATE (and of the UPDATE of a MERGE)
    must still be ``column = value`` when P12 starts; an expression rule that rewrote it as a comparison (for
    example the Oracle ``col = ''`` fold of L06) would make the statement invalid or change its meaning: R25."""
    for update in root.find_all(exp.Update):
        for item in update.expressions or ():
            if not (isinstance(item, exp.EQ) and isinstance(item.this, exp.Column)):
                rc.refuse("R25", node=item, detail="the SET item %s is no longer column = value after its "
                                                   "translation" % item.sql(dialect="tsql")[:80])
                return


def _written_columns(root, rc):
    """[(ColumnInfo or None, node)] of the columns that a write sets: every target column of an INSERT (also of
    DEFAULT VALUES), and the columns of ``write_values`` of an UPDATE or a MERGE. ``node`` gives the position: the
    INSERT, the SET item, or the name in the column list of the INSERT of a MERGE."""
    if isinstance(root, exp.Insert):
        info = table_info(rc, _target_table(root.this))
        return [(column, root) for column in insert_columns(root, info) or ()]
    written = []
    for group in write_values(root, rc):
        value = group.values[0]
        node = value.parent
        if not isinstance(node, exp.EQ):
            node = value.find_ancestor(exp.Insert)
            named = node.this.expressions if isinstance(node.this, exp.Tuple) else ()
            node = next((i for i in named if i.name.lower() == group.column.name.lower()), node)
        written.append((group.column, node))
    return written


# An INSERT without a column list (a top-level INSERT .. VALUES / SELECT and the INSERT of a MERGE). SQL Server fills
# the columns that are not identity columns, in order, and needs one value for each; PostgreSQL fills the first N
# columns in order and gives the rest their defaults; Oracle fills every column.
#   table (catalogue)        values for the columns           SQL Server            the targets          rule
#   has an identity column   as many as the other columns     skips the identity    write or need it     the column list
#   has an identity column   another or an unknown number     Msg 213 / 8101        write or need it     R25
#   no identity column       as many as the columns           runs                  run                  runs
#   no identity column       fewer than the columns           Msg 213               PostgreSQL: the      R25 on
#                                                                                   rest DEFAULT         PostgreSQL
#   no identity column       unknown (a star of an unknown    -                     -                    R25 on
#                            source, a function)                                                         PostgreSQL
# More values than columns: both raise. Oracle raises ORA-00947 for fewer values.

def _insert_value_count(source, rc, ctes):
    """The number of values of an INSERT source (a VALUES row, a Tuple, a SELECT), or None when unknown. ``ctes``:
    the CTEs of the statement (a WITH of the source itself is added)."""
    if isinstance(source, exp.Tuple):
        return len(source.expressions)
    if isinstance(source, exp.Values):
        widths = {len(row.expressions) if isinstance(row, exp.Tuple) else 1 for row in source.expressions}
        return widths.pop() if len(widths) == 1 else None
    query = source
    while isinstance(query, exp.Subquery):
        query = query.this
    while isinstance(query, exp.SetOperation):
        query = query.this
    if not isinstance(query, exp.Select):
        return None
    ctes = dict(ctes, **_ctes(source if isinstance(source, exp.Query) else query))
    sources = [_Source(relation, join, rc, ctes) for relation, join in tsql_binding.joined_relations(query)]
    count = 0
    for item in query.expressions:
        if not is_star(item):
            count += 1
            continue
        qualifier = (item.table or "").lower() if isinstance(item, exp.Column) else ""
        chosen = [s for s in sources if not qualifier or s.name == qualifier]
        if not chosen:
            return None
        for src in chosen:
            names = src.names()
            if names is None:
                return None
            count += len(names)
    return count


def _write_column_list(insert, columns, rc):
    idents = [_made(tsql_names.catalogue_ident(c.name, rc.target, "column")) for c in columns]
    if insert.this is None:
        insert.set("this", exp.Tuple(expressions=[_made(exp.Column(this=ident)) for ident in idents]))
    else:
        insert.set("this", exp.Schema(this=insert.this, expressions=idents))
    rc.applied("M08")


def _check_identity_writes(root, written, rc):
    """An INSERT without a column list (the table above) into a table with an identity column (``ColumnInfo.identity``
    True: the PostgreSQL catalogue marks a ``nextval`` default too) gets its column list; True after an R25 refusal
    for another list-less INSERT or for a write of an identity column. None (the catalogue does not say) is not
    checked."""
    if isinstance(root, exp.Insert) and root.args.get("default"):
        return False  # DEFAULT VALUES writes no column value (both fill the identity column themselves)
    inserts = []
    if isinstance(root, exp.Insert) and not (isinstance(root.this, exp.Schema) and root.this.expressions):
        inserts.append((root, table_info(rc, _target_table(root.this)), root.args.get("expression")))
    if isinstance(root, exp.Merge):
        merge_info = table_info(rc, root.this)
        for insert in root.find_all(exp.Insert):
            if insert.this is None and isinstance(insert.args.get("expression"), exp.Tuple):
                inserts.append((insert, merge_info, insert.args["expression"]))
    for node, info, source in inserts:
        if info is None:
            continue  # the core refuses an unknown target (R19)
        columns = insert_columns(node, info)
        identity = next((c.name for c in info.columns.values() if c.identity), None)
        if identity is None and not rc.postgres:
            continue
        count = _insert_value_count(source, rc, _ctes(root))
        if identity is not None:
            if count != len(columns):
                rc.refuse("R25", node=node, detail="INSERT without a column list with %s values for the %d columns of "
                          "%s without its identity column %s (SQL Server raises an error): list the columns"
                          % ("an unknown number of" if count is None else count, len(columns), info.name, identity))
                return True
            _write_column_list(node, columns, rc)
            continue
        if count is None or count < len(columns):
            rc.refuse("R25", node=node, detail="INSERT without a column list with %s values for the %d columns of %s "
                                               "(SQL Server skips a computed column and raises Msg 213 when another "
                                               "value is missing, PostgreSQL fills the rest with defaults): list the "
                                               "columns" % ("an unknown number of" if count is None
                                                            else "only %d" % count, len(columns), info.name))
            return True
    for col, node in written:
        if col is not None and col.identity:
            rc.refuse("R25", node=node, detail="a value for the identity column %s (SQL Server refuses it: Msg 544 "
                                               "/ 8102)" % col.name)
            return True
    return False


def _check_jsonb_writes(written, rc):
    """R46: a write into a PostgreSQL jsonb column is refused (with the Odoo profile: a json/properties column); a
    write into a translatable or company-dependent jsonb column of the Odoo profile needs O03 (else a text value is
    stored as a JSON scalar: silent damage)."""
    if not rc.postgres:
        return
    for col, node in written:
        if col is None or col.jsonb_kind is None:
            continue
        if col.jsonb_kind == "json" or not rc.enabled("O03"):
            odoo = rc.options.profile == "odoo"
            rc.refuse("R46", message=REFUSAL_VARIANTS["R46_odoo"].format(column=col.name) if odoo else None,
                      node=node, column=col.name)
            return


def _w15_text_keys(written, rc):
    """W15: an INSERT or UPDATE SET (also in MERGE) of a text column of a P/U key."""
    for col, _ in written:
        if col is not None and col.keys and any(k in ("P", "U") for k in col.keys) and col.tsql \
                and build_type(col.tsql).this in TEXT_TYPES:
            rc.warn("W15", rule="M08")
            return


# -- M04: OUTPUT -------------------------------------------------------------------------------------------------

ORACLE_CHAR_TYPES = ("VARCHAR2", "NVARCHAR2", "CHAR", "NCHAR", "RAW", "VARCHAR")
ORACLE_PLAIN_TYPES = ("NUMBER", "FLOAT", "DATE", "CLOB", "NCLOB", "BLOB", "BINARY_DOUBLE", "BINARY_FLOAT", "ROWID",
                      "UROWID", "INTEGER")
ORACLE_ANSI_TYPES = {"DOUBLE PRECISION": "BINARY_DOUBLE", "REAL": "BINARY_DOUBLE", "INT": "INTEGER",
                     "SMALLINT": "INTEGER", "DECIMAL": "NUMBER", "DEC": "NUMBER", "NUMERIC": "NUMBER"}


def oracle_out_type(info=None, dtype=None):
    """The Oracle type text of an out bind (``Translation.returning[*].type``): from the catalogue column, else from
    its T-SQL type or that of the expression. None for a type that RETURNING INTO cannot return (LONG, LONG RAW). A
    float is a BINARY_DOUBLE: a NUMBER bind holds no value below 1E-130 (measured: 1E-300 came back as 0)."""
    if info is not None and info.target_type:
        text = info.target_type.upper().strip()
        base = re.match(r"[A-Z_0-9 ]+?(?=\(|$| WITH)", text)
        base = (base.group(0) if base else text).strip()
        if base in ("LONG", "LONG RAW"):
            return None
        if base.startswith("TIMESTAMP"):
            return "TIMESTAMP"
        if base in ORACLE_CHAR_TYPES:
            size = info.length or (re.search(r"\((\d+)", text) and int(re.search(r"\((\d+)", text).group(1)))
            return "%s(%d)" % ("VARCHAR2" if base == "VARCHAR" else base, size) if size else base
        if base in ORACLE_PLAIN_TYPES or base in ORACLE_ANSI_TYPES:
            return ORACLE_ANSI_TYPES.get(base, base)
        dtype = build_type(info.tsql) if info.tsql else None
    if dtype is None:
        return "VARCHAR2(4000)"
    kind = dtype.this
    if kind in FLOAT_TYPES:
        return "BINARY_FLOAT" if is_real(dtype) else "BINARY_DOUBLE"
    if kind in NUMERIC_TYPES or kind in (T.BIT, T.BOOLEAN):
        return "NUMBER"
    if kind == T.DATE:
        return "DATE"
    if kind in DATE_TYPES:
        return "TIMESTAMP"
    if kind in TEXT_TYPES:
        length = text_length(dtype)
        if length == "max" or kind == T.TEXT:
            return "CLOB"
        return "VARCHAR2(%d)" % min(32767, 4 * length) if isinstance(length, int) else "VARCHAR2(4000)"
    if kind in (T.VARBINARY, T.BINARY):
        return "RAW(2000)"
    return "VARCHAR2(4000)"


def _pseudo(column):
    """"inserted" / "deleted" for an OUTPUT column reference, else None."""
    if isinstance(column, exp.Column):
        q = (column.table or "").lower()
        if q in ("inserted", "deleted") and not column.args.get("db"):
            return q
    return None


def m04_output(root, rc):
    """M04: ``OUTPUT inserted.* / deleted.*``.

    Oracle: ``RETURNING <cols> INTO :o1, ..`` for a single-row INSERT VALUES, an UPDATE (new values only) and a
    DELETE, without FROM joins and without a CTE target; ``inserted.*`` from the catalogue; ``rc.returning`` gets the
    out-bind columns. Other forms, OUTPUT INTO and MERGE .. OUTPUT: R20.
    PostgreSQL: ``RETURNING <cols without the prefix>`` (``inserted.*`` -> ``*``); ``UPDATE .. OUTPUT deleted.x``:
    ``UPDATE t AS n_ SET .. FROM t AS o_ WHERE o_.ctid = n_.ctid AND o_.tableoid = n_.tableoid AND <where on n_>
    RETURNING o_.x, n_.y``."""
    returning = root.args.get("returning")
    if not isinstance(returning, exp.Returning):
        return None
    if isinstance(root, exp.Merge):
        rc.refuse("R20", node=returning, message=REFUSAL_VARIANTS["R20_merge"])
        return None
    if _expr(returning.args.get("into")) is not None:
        if rc.oracle:
            rc.refuse("R20", node=returning)
        else:
            rc.refuse("R25", node=returning, detail="OUTPUT .. INTO (run a SELECT after the change)")
        return None
    pseudo = {_pseudo(c) for c in returning.find_all(exp.Column)} - {None}
    if returning.find(exp.Subquery, exp.Select, exp.AggFunc) is not None:
        _refuse_output(rc, returning, "a subquery or an aggregate in OUTPUT")
        return None
    if isinstance(root, exp.Insert):
        if "deleted" in pseudo:
            _refuse_output(rc, returning, "deleted in an INSERT")
            return None
        table = _target_table(root.this)
    elif isinstance(root, exp.Update):
        if _expr(root.args.get("from_")) is not None or _expr(root.args.get("with_")) is not None:
            _refuse_output(rc, returning, "OUTPUT with UPDATE .. FROM or a CTE")
            return None
        table = root.this
        if rc.oracle and "deleted" in pseudo:
            rc.refuse("R20", node=returning)
            return None
    elif isinstance(root, exp.Delete):
        source = _expr(root.this)
        tables = root.args.get("tables") or []
        if (tables and source is not None) or _expr(root.args.get("with_")) is not None \
                or (isinstance(source, exp.Table) and source.args.get("joins")):
            _refuse_output(rc, returning, "OUTPUT with DELETE .. FROM or a CTE")
            return None
        if "inserted" in pseudo:
            _refuse_output(rc, returning, "inserted in a DELETE")
            return None
        table = source if source is not None else (tables[0] if tables else None)
    else:
        return None
    info = table_info(rc, table)
    if info is None:
        rc.refuse("R19", node=returning)
        return None
    if rc.oracle:
        return _m04_oracle(root, rc, returning, table, info)
    return _m04_postgres(root, rc, returning, table, info, pseudo)


def _refuse_output(rc, node, detail):
    if rc.oracle:
        rc.refuse("R20", node=node)
    else:
        rc.refuse("R25", node=node, detail=detail)


def _unprefix(node):
    """Copy of an OUTPUT expression without the inserted./deleted. qualifiers."""
    node = node.copy()
    for column in _user_columns(node):
        if _pseudo(column):
            column.set("table", None)
    return node


def _output_type(expr, table, rc):
    """The T-SQL type of an OUTPUT expression (``inserted.n * 2``): its own type, else the type of the expression
    over the target table (P7 cannot type the ``inserted`` / ``deleted`` qualifiers inside an expression), else None."""
    dtype = tsql_type(expr)
    if dtype is not None or rc.schema is None or rc.schema.failed:
        return dtype
    source = table.copy()
    source.set("alias", None)
    probe = exp.Select(expressions=[_unprefix(expr)])
    probe.set("from_", exp.From(this=source))
    try:
        probe = qualify(probe, schema=rc.schema.mapping, dialect="tsql", catalog=rc.schema.home, db="dbo",
                        validate_qualify_columns=False, quote_identifiers=False, identify=False)
        probe = annotate_types(probe, schema=rc.schema.mapping, dialect="tsql")
    except Exception:  # noqa: BLE001 - an expression that SQLGlot cannot type gets the text out bind
        return None
    item = probe.expressions[0]
    return tsql_type(item.this if isinstance(item, exp.Alias) else item)


def _m04_oracle(root, rc, returning, table, info):
    """M04 on Oracle: ``RETURNING <cols> INTO :o1, ..``; proved for a single-row INSERT VALUES,
    UPDATE with new values and DELETE. Other INSERT forms (SELECT, several VALUES
    rows, DEFAULT VALUES) and a target over a database link (ORA-22816): R20. The name of an out bind is the alias or
    the column name; an expression without an alias has the name "", as SQL Server gives it none."""
    if isinstance(root, exp.Insert):
        source = root.args.get("expression")
        if not (isinstance(source, exp.Values) and len(source.expressions) == 1):
            rc.refuse("R20", node=returning)
            return None
    if info.link is not None:
        rc.refuse("R20", node=returning)  # ORA-22816: RETURNING over a database link
        return None
    items, out = [], []
    for item in returning.expressions:
        expr = item.this if isinstance(item, exp.Alias) else item
        alias = item.alias if isinstance(item, exp.Alias) else None
        if isinstance(expr, exp.Column) and isinstance(expr.this, exp.Star):
            for col in info.columns.values():
                kind = oracle_out_type(col)
                if kind is None:
                    rc.refuse("R20", node=returning)
                    return None
                ref = _made(exp.Column(this=tsql_names.catalogue_ident(col.name, "oracle", "column")))
                items.append(ref)
                out.append({"name": col.name, "type": kind})
            continue
        value = _unprefix(expr)
        col = rc.column(expr) if isinstance(expr, exp.Column) else None
        kind = oracle_out_type(col, None if col is not None else _output_type(expr, table, rc))
        if kind is None:
            rc.refuse("R20", node=returning)
            return None
        name = alias or (col.name if col is not None else expr.name if isinstance(expr, exp.Column) else "")
        items.append(value)
        out.append({"name": name, "type": kind})
    new = exp.Returning(expressions=items)
    new.meta["tsql_into"] = len(items)
    returning.replace(new)
    rc.returning = out
    rc.applied("M04")
    return None


def _m04_postgres(root, rc, returning, table, info, pseudo):
    if isinstance(root, exp.Update) and "deleted" in pseudo:
        return _m04_pg_old_values(root, rc, returning, table, info)
    items = []
    for item in returning.expressions:
        expr = item.this if isinstance(item, exp.Alias) else item
        if isinstance(expr, exp.Column) and isinstance(expr.this, exp.Star) and _pseudo(expr):
            items.append(exp.Star())
            continue
        items.append(_unprefix(item))
    returning.set("expressions", items)
    rc.applied("M04")
    return None


def _m04_pg_old_values(root, rc, returning, table, info):
    """UPDATE .. OUTPUT deleted.x on PostgreSQL: the old row comes from a second reference to the table. A name without
    a qualifier inside a subquery is a column of the changed row when no source of the subquery has it."""
    if table.alias:
        rc.refuse("R25", node=returning, detail="OUTPUT deleted with an aliased UPDATE target")
        return None
    name = table.name.lower()
    made = _free_names(root, "n_", "o_")
    n_, o_ = _ident(made["n_"]), _ident(made["o_"])
    ctes = _ctes(root)
    of_target = []
    for column in _user_columns(root):
        if column.find_ancestor(exp.Returning) is not None:
            continue
        if _is_set_target(root, column):
            column.set("table", None)  # PostgreSQL SET names a column of the target without a qualifier
            continue
        q = (column.table or "").lower()
        if q:
            # qualified with the name of the target, not inside a subquery that reads a source of that name
            if q == name and not _bound_inside(column, root, q):
                of_target.append(column)
            continue
        if column.find_ancestor(exp.Select) is None:
            of_target.append(column)
        elif column.name.lower() in info.columns:
            inner = _m07_inner_has(column, root, rc, ctes)
            if inner is None:
                rc.refuse("R25", node=column, detail="cannot tell whether %s in the subquery reads the subquery or the "
                          "changed row; qualify it" % column.name)
                return None
            if not inner:
                of_target.append(column)
    for column in of_target:
        column.set("table", _made(n_.copy()))
    items = []
    for item in returning.expressions:
        new = item.copy()
        for column in _user_columns(new):
            kind = _pseudo(column)
            if kind:
                column.set("table", _made((o_ if kind == "deleted" else n_).copy()))
        items.append(new)
    returning.set("expressions", items)
    target = table.copy()
    target.set("alias", _alias(n_.name))
    root.set("this", target)
    old = table.copy()
    old.set("alias", _alias(o_.name))
    root.set("from_", exp.From(this=old))
    link = _locator_eq(rc, o_.name, n_.name)
    where = _where_of(root)
    root.set("where", exp.Where(this=_and_all([link, where.copy() if where is not None else None])))
    rc.applied("M04")
    return None


def _is_set_target(root, column):
    return isinstance(root, exp.Update) and any(isinstance(eq, exp.EQ) and eq.this is column
                                                for eq in root.expressions or ())


def _bound_inside(column, top, name):
    """True when a query between ``column`` and ``top`` reads a source called ``name`` (its alias, else its table
    name): the column qualified with ``name`` then reads that inner source (SQL Server binds a qualifier to the
    nearest query that has it), not the outer table of the same name."""
    node = column.parent
    while node is not None and node is not top:
        if isinstance(node, exp.Select):
            if any((relation.alias_or_name or "").lower() == name
                   for relation, _ in tsql_binding.joined_relations(node)):
                return True
        node = node.parent
    return False


# -- M16: SELECT .. INTO new table; M15: TRUNCATE ------------------------------------------------------------------

def _type_empty_items(select, rc):
    rows = [leaf.expressions for leaf in tsql_binding.set_leaves(tsql_binding.wrapped_set(select))]
    for column in zip(*rows) if len(set(map(len, rows))) == 1 else ():
        values = [item.unalias() for item in column]
        parts = []
        for inner in map(unparen, values):
            conditional = isinstance(inner, (exp.Case, exp.If))
            parts += [unparen(b) for b in _result_branches(inner) if b is not None] if conditional else [inner]
        nulls = [is_untyped_null(part) for part in parts]
        if not all(null or literal_text(part) == "" for part, null in zip(parts, nulls)):
            continue
        if not all(nulls) and rc.postgres:
            continue
        sizes = [text_length(dtype) for dtype in map(tsql_type, parts) if dtype is not None]
        size = "max" if "max" in sizes else max(sizes + [1])
        for value in values:
            if all(nulls):
                wrap_in_place(value, lambda v: cast_to(v, "int", rc))
            else:
                wrap_in_place(value, lambda v: own(fn("TO_CLOB", v), "X00", "varchar(max)") if size == "max" else
                              cast_to(v, "varchar(%d)" % size, rc))
        rc.applied("M16")


def m16_select_into(root, rc):
    """M16: Oracle ``SELECT .. INTO t FROM ..`` -> ``CREATE TABLE t AS SELECT ..`` (DDL: W14 from the core).
    PostgreSQL SELECT INTO creates the table itself. ``#temp`` is refused by the core (R05). An item without a type
    of its own gets the column type of SQL Server: an untyped NULL is int (PostgreSQL makes a text column of it), an
    empty text has one character (Oracle: ORA-01723 for both)."""
    if not isinstance(root, exp.Select) or root.args.get("into") is None:
        return None
    _type_empty_items(root, rc)
    if rc.postgres:
        return None
    into = root.args["into"]
    table = into.this if isinstance(into, exp.Into) else None
    if not isinstance(table, exp.Table) or into.args.get("temporary") or into.args.get("unlogged"):
        rc.refuse("R05", node=root)
        return None
    query = root.copy()
    query.set("into", None)
    return exp.Create(this=table.copy(), kind="TABLE", expression=query)


def _identity_known_absent(info):
    """True only when the catalogue says that no column of the table is an identity column (``ColumnInfo.identity``
    False for every column). None (the catalogue does not say) counts as "may have one"."""
    return info is not None and bool(info.columns) and all(c.identity is False for c in info.columns.values())


def m15_truncate(root, rc):
    """M15: SQL Server resets the identity seed. PostgreSQL: ``TRUNCATE TABLE t RESTART IDENTITY``.
    Oracle: a table with an identity column cannot be reset in one statement: R47. That refusal
    covers also a table whose identity columns the catalogue does not know (``ColumnInfo.identity`` None); only a
    table that the catalogue proves free of identity columns is truncated as it is (W14)."""
    if not isinstance(root, exp.TruncateTable):
        return None
    if rc.oracle:
        for table in root.expressions:
            if not _identity_known_absent(table_info(rc, table)):
                rc.refuse("R47", node=table)
                return None
        return None
    if root.args.get("identity"):
        return None
    root.set("identity", "RESTART")
    rc.applied("M15")
    return None


# -- M07: UPDATE / DELETE through a CTE ----------------------------------------------------------------------------

def _dml_target(root):
    if isinstance(root, exp.Update):
        return root.this
    if isinstance(root, exp.Delete):
        tables = root.args.get("tables") or []
        return tables[0] if tables else _expr(root.this)
    return None


def m07_cte_target(root, rc):
    """M07: ``WITH x AS (SELECT [TOP n] .. FROM t ..) UPDATE x SET ..`` / ``DELETE FROM x``: a CTE over one
    base table (no join, GROUP BY, DISTINCT, UNION or aggregate) -> ``UPDATE t x SET .. WHERE ROWID IN (SELECT rid_
    FROM (SELECT <cte items>, ROWID AS rid_ FROM t ..) x_ WHERE <outer where>)`` (PostgreSQL: ``(tableoid, ctid) IN
    (SELECT tid_, rid_ ..)``; DELETE without the alias x). The locators stand after the CTE items, because ORDER BY 2
    names a position. The ORDER BY of TOP must end with a unique key (R17). The columns of a SET value follow the
    table above ``_m07_value_column`` (a SET subquery reads the CTE row as x.<base column>). A statement that reads
    the CTE again (``FROM x`` in a subquery): R25. A ROW_NUMBER with tied rows that the outer WHERE reads: W31. A SET
    value that reads a computed column of the CTE: ``_m07_set_from_body``."""
    if not isinstance(root, (exp.Update, exp.Delete)):
        return None
    through = written_cte(root)
    if through is None:
        return None
    cte, base, problem = through
    if problem is not None:
        rc.refuse("R25", node=root, detail=problem)
        return None
    ctes, target, body, alias = _ctes(root), _dml_target(root), cte.this, cte.args["alias"]
    info = table_info(rc, base)
    if info is None or _is_view(info):
        rc.refuse("R19", node=base)
        return None
    if body.args.get("limit") is not None or body.args.get("offset") is not None:
        outside = _outside_position(body, info)
        if outside is not None:
            rc.refuse("R25", node=outside, detail="the ORDER BY position %s is out of the range of the select list "
                      "(Msg 108 on SQL Server)" % outside.name)
            return None
        if not _m07_order_unique(body, info, rc):
            rc.refuse("R17", node=body)
            return None
    columns = {}  # CTE output name -> base column name (None: computed)
    star = False
    for item in body.expressions:
        if is_star(item):
            star = True
            continue
        inner = item.this if isinstance(item, exp.Alias) else item
        columns[item.alias_or_name.lower()] = inner.name if isinstance(inner, exp.Column) else None
    clash = next((name for name in (item.alias for item in _locator_aliases(rc))
                  if name in columns or star and name in info.columns), None)
    if clash is not None:
        rc.refuse("R25", node=body, detail="the column %s of the CTE has the name of the row locator that the "
                  "translation adds to it: give it another alias" % clash)
        return None

    def base_name(column):
        name = column.name.lower()
        if name in columns:
            return columns[name]
        if star and name in info.columns:
            return column.name
        return None

    cte_name = target.name.lower()
    outer_where = _where_of(root)
    for table in root.find_all(exp.Table):
        if table is not target and table.name.lower() == cte_name and not table.args.get("db") \
                and table.find_ancestor(exp.CTE) is None:
            rc.refuse("R25", node=table, detail="the statement reads the CTE %s again" % target.name)
            return None
    x_name = _free_names(root, "x_")["x_"]
    if outer_where is not None and _m07_tied_window(body, outer_where, info):
        rc.warn("W31", rule="M07")
    inner = body.copy()
    inner.set("with_", None)
    items = []
    base_q = _Source(base, None, rc, {}).made_qualifier(rc)
    for item in inner.expressions:
        if isinstance(item, exp.Star):
            items.append(_made(exp.Column(this=exp.Star(), table=base_q.copy())))
        else:
            items.append(item)
    inner.set("expressions", items + _locator_aliases(rc))
    # the picker reads the CTE body as the derived table x_ (the outer WHERE reads x there); the name x itself goes
    # to the UPDATE target below
    sub = exp.Subquery(this=inner, alias=_alias(x_name))
    picker = exp.Select(expressions=[_col(a.alias) for a in _locator_aliases(rc)])
    picker.set("from_", exp.From(this=sub))
    if outer_where is not None:
        picker.set("where", exp.Where(this=_requalify(outer_where, {cte_name: _made(_ident(x_name))})))
    condition = _locator_in(rc, picker)
    new_target = base.copy()
    new_target.set("alias", None)
    if isinstance(root, exp.Update):
        sets = []
        computed = _m07_computed_values(root, cte_name, columns)
        if computed and any(_m07_tied_window(body, value, info) for value in computed):
            rc.refuse("R25", node=computed[0], detail="a SET value from a window function of the CTE whose order has "
                      "tied rows: each server numbers them in its own order (end the ORDER BY with a unique key)")
            return None
        for eq in root.expressions:
            if not isinstance(eq, exp.EQ) or not isinstance(eq.this, exp.Column):
                rc.refuse("R25", node=eq, detail="an UPDATE through a CTE sets plain columns only")
                return None
            q = (eq.this.table or "").lower()
            name = base_name(eq.this)
            if (q and q != cte_name) or name is None:
                rc.refuse("R25", node=eq, detail="column %s of the CTE is not a column of %s" % (eq.this.name,
                                                                                              base.name))
                return None
            value = eq.expression.copy()
            for column in _user_columns(value) if not computed else ():
                action = _m07_value_column(column, value, cte_name, base_name, columns, rc, ctes)
                if action == "refuse":
                    return None
                if action == "keep":
                    continue
                mapped = base_name(column)
                # outside a subquery the bare base column binds to the UPDATE target; inside one it keeps the CTE
                # name, which is now the alias of the target (a bare name would bind to the subquery's own table)
                column.set("table", alias.this.copy() if action == "outer" else None)
                if mapped.lower() != column.name.lower():
                    column.set("this", _ident(mapped))
                column.meta["tsql_col"] = info.key + (mapped.lower(),)  # the rename pass spells the base column
            lhs = eq.this.copy()
            lhs.set("table", None)
            if name.lower() != lhs.name.lower():
                lhs.set("this", _ident(name))
            lhs.meta["tsql_col"] = info.key + (name.lower(),)
            sets.append(exp.EQ(this=lhs, expression=value))
        if computed:
            new = _m07_set_from_body(root, rc, alias, inner, sets, outer_where, new_target)
            if new is None:
                return None
            return _with_the_rest(new, root, cte)
        # the base table takes the CTE name as its alias: a SET subquery reads x.col of the target row as SQL Server
        # does (the ROWID / ctid picker below reads its own derived table x)
        new_target.set("alias", exp.TableAlias(this=alias.this.copy()))
        new = exp.Update(this=new_target, expressions=sets, where=exp.Where(this=condition))
    else:
        new = exp.Delete(this=new_target, where=exp.Where(this=condition))
    return _with_the_rest(new, root, cte)


def _with_the_rest(new, root, cte):
    rest = [c.copy() for c in root.args["with_"].expressions if c is not cte]
    if rest:
        new.set("with_", exp.With(expressions=rest))
    return new


def _m07_computed_values(root, cte_name, columns):
    return [eq.expression for eq in root.expressions if isinstance(eq, exp.EQ) and any(
        column.find_ancestor(exp.Select) is None and (column.table or "").lower() in ("", cte_name)
        and column.name.lower() in columns and columns[column.name.lower()] is None
        for column in _user_columns(eq.expression))]


def _m07_set_from_body(root, rc, alias, body, sets, outer_where, target):
    """M07: an UPDATE whose SET reads a computed column of the CTE (a row number, a running total): the CTE body with
    the row locators, as a derived table of the same name, gives the values (``_update_by_locator``). It holds each
    row of the base table at most one time."""
    sequence = next((eq for eq in sets if eq.expression.find(exp.NextValueFor) is not None), None)
    if sequence is not None and rc.oracle:
        rc.refuse("R25", node=sequence, detail=SEQUENCE_IN_JOIN)
        return None
    rows = exp.Subquery(this=body, alias=exp.TableAlias(this=alias.this.copy()))
    qualifier = _Source(rows, None, rc, {}).made_qualifier(rc)
    select = exp.Select(expressions=[_col(a.alias, qualifier.copy()) for a in _locator_aliases(rc)])
    select.set("from_", exp.From(this=rows))
    target.set("alias", exp.TableAlias(this=alias.this.copy()))
    return _update_by_locator(root, rc, select, sets, outer_where, None, _Source(target, None, rc, {}), target)


# M07: a column of a SET value of ``WITH x AS (..) UPDATE x SET c = <value>``. SQL Server binds a column to the
# nearest query that has it: inside a subquery of the value, a bare name reads the subquery's own tables first, then
# the CTE row; ``x.c`` reads the CTE row unless a subquery source is itself called x. The translation is ``UPDATE
# <base> x SET ..``: the outer row is the base row under the alias x.
#   place            qualifier      binds on SQL Server               translation
#   not in subquery  none or x      the CTE column                    "map": the base column, bare
#   not in subquery  other          nothing (error)                   "keep"
#   in a subquery    x, no inner x  the CTE column of the target row  "outer": x.<base column>
#   in a subquery    x, inner x     the inner source x                "keep"
#   in a subquery    other          that source                       "keep"
#   in a subquery    none           an inner source with the column   "keep"
#                                   no inner source has it            "outer"
#                                   inner columns unknown             "keep" when x.c is the base column c of the
#                                                                     same name (both bindings agree), else R25
# A CTE column that is computed, or a name that the CTE does not give, cannot be the outer column: R25.

def _m07_value_column(column, top, cte_name, base_name, cte_columns, rc, ctes):
    """The action of one column of an M07 SET value: "map", "outer", "keep" or "refuse" (after the refusal)."""
    q = (column.table or "").lower()
    inside = column.find_ancestor(exp.Select) is not None
    if not inside:
        if q and q != cte_name:
            return "keep"
        place = "map"
    elif q == cte_name:
        if _bound_inside(column, top, cte_name):
            return "keep"
        place = "outer"
    elif q:
        return "keep"
    else:
        found = _m07_inner_has(column, top, rc, ctes)
        if found:
            return "keep"
        if found is None:
            mapped = base_name(column)
            if mapped is not None and mapped.lower() == column.name.lower():
                return "keep"
            rc.refuse("R25", node=column, detail="cannot tell whether %s in the SET subquery reads the subquery or the "
                                                 "CTE row; qualify it" % column.name)
            return "refuse"
        place = "outer"
    if base_name(column) is None:
        what = "computed" if column.name.lower() in cte_columns else "not a column of the CTE"
        rc.refuse("R25", node=column, detail="column %s of the CTE is %s" % (column.name, what))
        return "refuse"
    return place


def _m07_inner_has(column, top, rc, ctes):
    """True when a query between ``column`` and ``top`` reads a source that has a column of that name (the nearest
    scope first; a bare ORDER BY name of a select-list alias reads the item), False when every source of those queries
    is known and has none, None when a source is unknown."""
    name = column.name.lower()
    node = column.parent
    while node is not None and node is not top:
        if isinstance(node, exp.Select):
            if tsql_binding.order_alias(column, node, name):
                return True
            unknown = False
            for source, _ in tsql_binding.joined_relations(node):
                names = _Source(source, None, rc, ctes).columns()
                if names is None:
                    unknown = True
                elif name in names:
                    return True
            if unknown:
                return None
        node = node.parent
    return False


def _m07_order_unique(body, info, rc):
    """R17: the ORDER BY of TOP / OFFSET must hold a unique key of the table (no ties)."""
    order = body.args.get("order")
    limit = body.args.get("limit")
    if order is None:
        return False
    options = limit.args.get("limit_options") if isinstance(limit, exp.Limit) else None
    if options is not None and (options.args.get("percent") or options.args.get("with_ties")):
        return False
    # SQL Server binds an unqualified ORDER BY name to a select-list alias first, and an integer to the item at that
    # position: the order is then that expression (a key column only when it is the plain column)
    aliases = {item.alias.lower(): item.this for item in body.expressions
               if isinstance(item, exp.Alias) and item.alias}
    items = []
    for ordered in order.expressions:
        node = ordered.this
        position = _position_item(node, body.expressions)
        if position is not None:
            node = position
        elif isinstance(node, exp.Column) and not node.table and node.name.lower() in aliases:
            node = aliases[node.name.lower()]
        items.append(node)
    return _covers_key(items, info)


def _is_position(node):
    return isinstance(node, exp.Literal) and not node.is_string and node.name.isdigit()


def _outside_position(body, info):
    order = body.args.get("order")
    width = sum(len(info.columns) if is_star(item) else 1 for item in body.expressions)
    return next((ordered.this for ordered in (order.expressions if order is not None else ())
                 if _is_position(ordered.this) and not 1 <= int(ordered.this.name) <= width), None)


def _position_item(node, items):
    if not _is_position(node):
        return None
    before = items[:int(node.name)]
    if not 1 <= int(node.name) <= len(items) or any(is_star(item) for item in before):
        return None
    return before[-1].unalias()


TIED_WINDOWS = (exp.RowNumber, exp.Ntile, exp.Lag, exp.Lead, exp.FirstValue, exp.LastValue)


def _m07_tied_window(body, reader, info):
    """True when ``reader`` (the outer WHERE of a CTE target) reads a window function whose value depends on the order
    of tied rows (``TIED_WINDOWS``, and an aggregate over a ROWS frame; RANK, DENSE_RANK and the aggregates over a
    RANGE frame, the default, give tied rows one value) and the PARTITION BY and ORDER BY columns hold no unique key:
    each server numbers the tied rows in its own order (W31)."""
    read = {column.name.lower() for column in reader.find_all(exp.Column)}
    for item in body.expressions:
        if (item.alias_or_name or "").lower() not in read:
            continue
        for window in item.find_all(exp.Window):
            order = window.args.get("order")
            keys = list(window.args.get("partition_by") or ()) + [o.this for o in (order.expressions if order else ())]
            spec = window.args.get("spec")
            rows = spec is not None and (spec.args.get("kind") or "").upper() == "ROWS"
            if (rows or isinstance(window.this, TIED_WINDOWS)) \
                    and not _covers_key([_key_operand(k) for k in keys], info):
                return True
    return False


def _key_operand(node):
    """The value under the text key that the text rules made of it for a comparison, a group or a sort (UPPER, LOWER,
    RTRIM, the sort collation). They change no equality of a SQL Server key; LTRIM and TRIM of the user do, so they
    stay."""
    if isinstance(node, exp.Collate):
        node = node.this
    elif isinstance(node, exp.Anonymous) and node.name.upper() == "NLSSORT" and node.expressions:
        node = node.expressions[0]
    return _strip_folds(node, True)


def _covers_key(items, info):
    return keys_cover(info.keys, {item.name.lower() for item in items if isinstance(item, exp.Column)
                                   and not is_star(item)})


# -- M06: UPDATE .. FROM .. JOIN ------------------------------------------------------------------------------------

def m06_update_from(root, rc):
    """M06: ``UPDATE target SET .. FROM .. JOIN ..``. The target binds to its one FROM reference
    (SQL Server rule). Oracle: SET values that read no other FROM item -> ``UPDATE t a SET .. WHERE EXISTS (SELECT 1
    FROM <others> WHERE <ON> AND <WHERE>)`` for inner joins, ``WHERE ROWID IN (SELECT a.ROWID FROM <FROM> WHERE
    <WHERE>)`` for the other joins; else ``MERGE INTO t a USING (SELECT a.ROWID AS rid_, <SET exprs> AS v1_ ..
    FROM <FROM> WHERE <WHERE>) s_ ON (a.ROWID = s_.rid_) WHEN MATCHED THEN UPDATE SET a.col = s_.v1_`` (a
    non-unique join raises ORA-30926: safe). PostgreSQL: inner joins -> ``UPDATE t AS a SET .. FROM <others> WHERE
    <ON> AND <WHERE>``; LEFT JOIN or other -> the ctid form; a join that is not proved unique for SET values from
    other tables, or for NEXT VALUE FOR (PostgreSQL takes a number for each joined row): R18. PostgreSQL SET columns
    lose their qualifier."""
    if not isinstance(root, exp.Update):
        return None
    if isinstance(root.this, exp.Table) and root.this.alias:
        return None  # T-SQL has no UPDATE t AS a: the PostgreSQL old-values form that M04 made
    from_ = _expr(root.args.get("from_"))
    if from_ is None:
        if rc.postgres:
            _pg_unqualify_set(root, rc)
        return None
    bound = _bind_write_target(root, root.this, from_, "UPDATE", rc)
    if bound is None:
        return None
    sources, target_src, in_from, others, target_table = bound
    if target_src.info.link is not None:
        rc.refuse("R25", node=root.this, detail="UPDATE .. FROM of a table over a database link")
        return None
    all_sources = sources if in_from else sources + [target_src]
    sets = []
    for eq in root.expressions:
        if not isinstance(eq, exp.EQ) or not isinstance(eq.this, exp.Column):
            rc.refuse("R25", node=eq, detail="SET of a plain column only")
            return None
        q = (eq.this.table or "").lower()
        if q and q != target_src.name:
            rc.refuse("R25", node=eq, detail="SET column %s.%s is not a column of the target" % (q, eq.this.name))
            return None
        sets.append(eq)
    where = _where_of(root)
    with_ = root.args.get("with_")
    if in_from and not others:
        # UPDATE x SET .. FROM t AS x WHERE ..: one table, the alias moves to the target
        root.set("this", target_table)
        root.set("from_", None)
        if rc.postgres:
            _pg_unqualify_set(root, rc)
        rc.applied("M06")
        return None
    ctes = _ctes(root)
    constant = not any(_uses_others(eq, target_src, all_sources, rc, ctes) for eq in sets)
    numbered = any(eq.expression.find(exp.NextValueFor) is not None for eq in sets)
    inner = all(s.inner() for s in sources[1:]) and all(isinstance(s.node, (exp.Table, exp.Subquery))
                                                        for s in sources)
    if rc.postgres and (numbered or not constant) and not _unique_join(target_src, others, all_sources, where, rc):
        rc.refuse("R18", node=root)
        return None
    if rc.oracle:
        if constant and (inner or not _is_view(target_src.info)):
            new = exp.Update(this=target_table, expressions=[eq.copy() for eq in sets], where=exp.Where(
                this=_m06_oracle_rows(rc, from_, target_src, in_from, inner, sources, others, where)))
            if with_ is not None:
                new.set("with_", with_.copy())
            return new
        return _m06_oracle_merge(root, rc, from_, target_src, in_from, sets, where, with_, target_table)
    # PostgreSQL
    if inner and in_from:
        nodes, conditions = _from_without(sources, others)
        new = exp.Update(this=target_table, expressions=[_pg_set(eq) for eq in sets])
        new.set("from_", _comma_from(nodes))
        cond = _and_all(conditions + [where.copy() if where is not None else None])
        if cond is not None:
            new.set("where", exp.Where(this=cond))
        if with_ is not None:
            new.set("with_", with_.copy())
        return new
    if not in_from:
        # UPDATE t SET .. FROM <other tables> WHERE ..: PostgreSQL reads it the same way (t joined to the FROM)
        _pg_unqualify_set(root, rc)
        return None
    return _m06_pg_ctid(root, rc, from_, target_src, sets, where, with_, target_table)


def _pg_set(eq):
    new = eq.copy()
    new.this.set("table", None)
    return new


def _pg_unqualify_set(root, rc):
    changed = False
    for eq in root.expressions or ():
        if isinstance(eq, exp.EQ) and isinstance(eq.this, exp.Column) and eq.this.table:
            eq.this.set("table", None)
            changed = True
    if changed:
        rc.applied("M06")


SEQUENCE_IN_JOIN = ("NEXT VALUE FOR in this UPDATE .. FROM: Oracle needs a MERGE with a subquery for it, and NEXTVAL "
                    "is not allowed in a subquery (ORA-02287). Set the sequence value in an UPDATE of its own")


def _m06_oracle_rows(rc, from_, target_src, in_from, inner, sources, others, where):
    """The condition of an Oracle UPDATE whose SET values read no other FROM item: a target row that matches several
    source rows changes once, where a MERGE raises ORA-30926. Inner joins: ``EXISTS`` over the other items; another
    join: ``ROWID IN`` over the FROM clause as written; a target that FROM does not name: ``EXISTS`` over that FROM."""
    if inner:
        nodes, conditions = _from_without(sources, others)
        probe = _select_from(nodes)
        cond = _and_all(conditions + [where.copy() if where is not None else None])
    else:
        probe = _select_from_written(from_)
        cond = where.copy() if where is not None else None
    if cond is not None:
        probe.set("where", exp.Where(this=cond))
    if in_from and not inner:
        probe.set("expressions", _locator_items(rc, target_src.made_qualifier(rc)))
        return _locator_in(rc, probe)
    probe.set("expressions", [exp.Literal.number(1)])
    return exp.Exists(this=probe)


def _m06_values(sets, source, rc):
    """(USING items, SET items) of the ROWID / ctid forms: v1_ .. vn_ of the made query ``source`` hold the SET values.
    DEFAULT and an untyped NULL stay in the SET list: DEFAULT is no expression, and PostgreSQL gives a NULL column of a
    subquery the type text."""
    items, new_sets = [], []
    for n, eq in enumerate(sets, start=1):
        value = eq.expression
        if is_default(value) or is_untyped_null(value):
            new_sets.append((eq.this.copy(), value.copy()))
            continue
        name = "v%d_" % n
        items.append(exp.Alias(this=value.copy(), alias=_made(_ident(name))))
        new_sets.append((eq.this.copy(), _col(name, source)))
    return items, new_sets


def _m06_oracle_merge(root, rc, from_, target_src, in_from, sets, where, with_, target_table):
    if _is_view(target_src.info):
        rc.refuse("R19", node=root.this)
        return None
    sequence = next((eq for eq in sets if eq.expression.find(exp.NextValueFor) is not None), None)
    if sequence is not None:
        rc.refuse("R25", node=sequence, detail=SEQUENCE_IN_JOIN)
        return None
    select = _select_from_written(from_, extra=None if in_from else target_table.copy())
    select.set("expressions", _locator_aliases(rc, target_src.made_qualifier(rc)))
    return _update_by_locator(root, rc, select, sets, where, with_, target_src, target_table)


def _m06_pg_ctid(root, rc, from_, target_src, sets, where, with_, target_table):
    if _is_view(target_src.info):
        rc.refuse("R19", node=root.this)
        return None
    select = _select_from_written(from_)
    select.set("expressions", _locator_aliases(rc, target_src.made_qualifier(rc)))
    return _update_by_locator(root, rc, select, sets, where, with_, target_src, target_table)


def _update_by_locator(root, rc, select, sets, where, with_, target_src, target_table):
    """The write of the SET items ``sets`` by the row locator: ``select`` holds the FROM and the locators (``rid_``,
    ``tid_``) of the target rows; it gets the values and the WHERE. Oracle: ``MERGE INTO <target> USING (<select>) s_
    ON (<target>.ROWID = s_.rid_) WHEN MATCHED THEN UPDATE``; PostgreSQL: ``UPDATE <target> SET .. FROM (<select>) AS
    s_ WHERE <target>.ctid = s_.rid_ AND <target>.tableoid = s_.tid_``."""
    made_q = target_src.made_qualifier(rc)
    source = _free_names(root, "s_")["s_"]
    items, new_sets = _m06_values(sets, source, rc)
    select.set("expressions", select.expressions + items)
    if where is not None:
        select.set("where", exp.Where(this=where.copy()))
    updates = []
    for lhs, value in new_sets:
        lhs.set("table", target_src.qualifier() if rc.oracle and target_src.aliased else None)
        updates.append(exp.EQ(this=lhs, expression=value))
    using = exp.Subquery(this=select, alias=_alias(source))
    if rc.oracle:
        if with_ is not None:
            select.set("with_", with_.copy())
        on = exp.Paren(this=exp.EQ(this=_col("ROWID", made_q), expression=_col("rid_", source)))
        when = exp.When(matched=True, then=exp.Update(expressions=updates))
        return exp.Merge(this=target_table, using=using, on=on, whens=exp.Whens(expressions=[when]))
    new = exp.Update(this=target_table, expressions=updates)
    new.set("from_", exp.From(this=using))
    new.set("where", exp.Where(this=_locator_eq(rc, made_q, source, ["tid_", "rid_"])))
    if with_ is not None:
        new.set("with_", with_.copy())
    return new


# -- M10 / M09: DELETE ----------------------------------------------------------------------------------------------

def m10_delete_from(root, rc):
    """M10: ``DELETE t FROM t JOIN u ..``, ``DELETE a FROM t a JOIN ..``, ``DELETE FROM t FROM u WHERE ..``
    (the core pre-pass made ``DELETE FROM t FROM`` readable). Oracle: ``DELETE FROM t WHERE ROWID IN (SELECT
    a.ROWID FROM <FROM> WHERE <WHERE>)``; a target that FROM does not name: ``WHERE EXISTS (SELECT 1 FROM <FROM>
    WHERE ..)``. PostgreSQL: inner joins -> ``DELETE FROM t AS a USING <others> WHERE <ON> AND <WHERE>``; other ->
    ``DELETE FROM t WHERE (tableoid, ctid) IN (SELECT a.tableoid, a.ctid ..)``. A target row that matches several
    rows is deleted once."""
    if not isinstance(root, exp.Delete) or not root.args.get("tables") or _expr(root.this) is None:
        return None
    if len(root.args["tables"]) != 1:
        rc.refuse("R25", node=root, detail="DELETE of several tables")
        return None
    target = root.args["tables"][0]
    from_node = root.this
    bound = _bind_write_target(root, target, from_node, "DELETE", rc)
    if bound is None:
        return None
    sources, target_src, in_from, others, target_table = bound
    where = _where_of(root)
    with_ = root.args.get("with_")
    if in_from and not others:
        new = exp.Delete(this=target_table)
    elif not in_from:
        if rc.oracle:
            probe = _select_from_written(from_node)
            probe.set("expressions", [exp.Literal.number(1)])
            if where is not None:
                probe.set("where", exp.Where(this=where.copy()))
            bare = target_table.copy()
            new = exp.Delete(this=bare, where=exp.Where(this=exp.Exists(this=probe)))
            where = None
        else:
            using = from_node.copy()
            new = exp.Delete(this=target_table, using=[using])
    else:
        inner = all(s.inner() for s in sources[1:]) and all(isinstance(s.node, (exp.Table, exp.Subquery))
                                                            for s in sources)
        if rc.postgres and inner:
            nodes, conditions = _from_without(sources, others)
            new = exp.Delete(this=target_table, using=nodes)
            where_cond = _and_all(conditions + [where.copy() if where is not None else None])
            if where_cond is not None:
                new.set("where", exp.Where(this=where_cond))
            where = None
        else:
            if _is_view(target_src.info) or target_src.info.link is not None:
                rc.refuse("R19" if _is_view(target_src.info) else "R25", node=target,
                          detail="DELETE .. FROM of a table over a database link")
                return None
            picker = _select_from_written(from_node)
            picker.set("expressions", _locator_items(rc, target_src.made_qualifier(rc)))
            if where is not None:
                picker.set("where", exp.Where(this=where.copy()))
            bare = target_table.copy()
            bare.set("alias", None)
            new = exp.Delete(this=bare, where=exp.Where(this=_locator_in(rc, picker)))
            where = None
    if where is not None:
        new.set("where", exp.Where(this=where.copy()))
    if with_ is not None:
        new.set("with_", with_.copy())
    return new


def m09_delete_without_from(root, rc):
    """M09, PostgreSQL: ``DELETE t WHERE ..`` -> ``DELETE FROM t WHERE ..`` (Oracle accepts it as it is)."""
    if not isinstance(root, exp.Delete) or _expr(root.this) is not None or not root.args.get("tables"):
        return None
    tables = root.args["tables"]
    if len(tables) != 1:
        rc.refuse("R25", node=root, detail="DELETE of several tables")
        return None
    root.set("this", tables[0].copy())
    root.set("tables", None)
    rc.applied("M09")
    return None


def _merge_names(root):
    target = root.this
    using = root.args.get("using")
    return (target.alias_or_name or "").lower(), (using.alias_or_name or "").lower() if using is not None else ""


def _requalify(node, mapping, spelled=None):
    """Copy of ``node`` with column qualifiers changed by ``mapping`` (lower old name -> new identifier). A column
    inside a subquery that reads a source of the same name keeps its qualifier (it reads that inner source).
    ``spelled``: {lower old name: {lower column name: Identifier}} of columns that keep that spelling."""
    node = node.copy()
    for column in _user_columns(node):
        q = (column.table or "").lower()
        if q in mapping and not _bound_inside(column, node, q):
            column.set("table", mapping[q].copy())
            ident = (spelled or {}).get(q, {}).get(column.name.lower())
            if ident is not None:
                column.set("this", ident.copy())
                raw(column)
    return node


# -- M05: WITH before INSERT / UPDATE / DELETE / MERGE on Oracle ---------------------------------------------------

def m05_cte_into_queries(root, rc):
    """M05, Oracle: WITH is allowed only inside a query (ORA-00928): ``INSERT INTO t (cols) WITH ..
    SELECT ..``; ``DELETE .. WHERE x IN (WITH .. SELECT ..)``; ``MERGE .. USING (WITH .. SELECT * FROM cte) cte``.
    Each outermost query that reads a CTE gets the CTEs that it needs (in their order). PostgreSQL takes WITH before
    a write, but not WITH RECURSIVE before a MERGE: that form too."""
    if not isinstance(root, (exp.Insert, exp.Update, exp.Delete, exp.Merge)):
        return None
    with_ = root.args.get("with_")
    if not isinstance(with_, exp.With) or rc.postgres and not (isinstance(root, exp.Merge)
                                                               and with_.args.get("recursive")):
        return None
    ctes = _ctes(root)
    order = [c.args["alias"].name.lower() for c in with_.expressions]
    root.set("with_", None)

    def needed(node):
        names = _table_names(node) & set(ctes)
        todo = list(names)
        while todo:
            name = todo.pop()
            for dep in _table_names(ctes[name].this) & set(ctes):
                if dep not in names:
                    names.add(dep)
                    todo.append(dep)
        return [n for n in order if n in names]

    def with_for(names):
        return exp.With(expressions=[ctes[n].copy() for n in names], recursive=with_.args.get("recursive"))

    if isinstance(root, exp.Merge):
        using = root.args.get("using")
        if isinstance(using, exp.Table) and not using.args.get("db") and using.name.lower() in ctes:
            body = exp.Select(expressions=[exp.Star()])
            body.set("from_", exp.From(this=exp.Table(this=using.this.copy())))
            body.set("with_", with_for(needed(body)))
            alias = using.args.get("alias") or exp.TableAlias(this=using.this.copy())
            root.set("using", exp.Subquery(this=body, alias=alias.copy()))
    stack = [root]
    while stack:
        node = stack.pop()
        for child in node.iter_expressions():
            if isinstance(child, exp.Query) and not isinstance(child, exp.Subquery) or (
                    isinstance(child, exp.Subquery) and isinstance(child.this, exp.Query)):
                query = child.this if isinstance(child, exp.Subquery) else child
                if query.args.get("with_") is not None:
                    continue
                names = needed(query)
                if names:
                    query.set("with_", with_for(names))
                continue
            stack.append(child)
    rc.applied("M05")
    return None


# -- P2 pre-pass rules ---------------------------------------------------------------------------------------------

STATEMENT_ENDS = (TokenType.SEMICOLON,)


def _statement_end(tokens, at, text):
    """(index of the token after the statement, text offset just after its last token). The offset is never after a
    trailing comment (a ``-- ..`` comment would swallow text inserted after it)."""
    depth = 0
    end = len(tokens)
    for i in range(at, len(tokens)):
        tt = tokens[i].token_type
        if tt == TokenType.L_PAREN:
            depth += 1
        elif tt == TokenType.R_PAREN:
            depth -= 1
        elif tt in STATEMENT_ENDS and depth == 0:
            end = i
            break
    return end, (tokens[end - 1].end + 1 if end > at else len(text.rstrip()))


def _refuse_at(token, rc, detail):
    if "R25" not in rc.disabled:
        raise rc.refusal_at("R25", REFUSALS["R25"].format(detail=detail), token.line, token.col)


def _list_end(tokens, at):
    depth = 0
    for i in range(at, len(tokens)):
        depth += (tokens[i].token_type == TokenType.L_PAREN) - (tokens[i].token_type == TokenType.R_PAREN)
        if depth == 0:
            return i + 1
    return len(tokens)


def prepass_derived_target(text, tokens, rc):
    """M07: ``UPDATE x SET .. FROM (SELECT ..) x`` / ``DELETE x FROM (SELECT ..) x`` change the table under the derived
    table x. Only the form with a CTE has rules: R25."""
    for i, tok in enumerate(tokens):
        if tok.token_type not in (TokenType.UPDATE, TokenType.DELETE):
            continue
        at = i + 2 if i + 1 < len(tokens) and tokens[i + 1].token_type == TokenType.FROM else i + 1
        end, _ = _statement_end(tokens, i + 1, text)
        if at + 1 >= end or tokens[at + 1].token_type == TokenType.DOT:
            continue
        j, in_from = at + 1, False
        while j < end:
            if tokens[j].token_type != TokenType.L_PAREN:
                if tokens[j].token_type in (TokenType.FROM, TokenType.WHERE):
                    in_from = tokens[j].token_type == TokenType.FROM
                j += 1
                continue
            opened, j = j, _list_end(tokens, j)
            name = j + 1 if j < end and tokens[j].token_type == TokenType.ALIAS else j
            if in_from and name < end and (tokens[opened - 1].text or "").upper() in ("FROM", "JOIN", "APPLY", ",") \
                    and tokens[name].text.lower() == tokens[at].text.lower():
                _refuse_at(tokens[at], rc, "the target %s of the %s is a derived table: write it as a CTE (WITH %s AS "
                           "(..) before the statement, without the FROM)" % (tokens[at].text, tok.text.upper(),
                                                                             tokens[at].text))
    return []


def prepass_delete_output(text, tokens, rc):
    """M04: SQLGlot cannot read ``DELETE [FROM] t OUTPUT deleted.x [FROM ..] [WHERE ..]``; the OUTPUT clause
    moves to the end of the statement, where the parser reads it. ``OUTPUT .. INTO``: R05 (table variable) / R20."""
    edits = []
    for i, tok in enumerate(tokens):
        if tok.token_type != TokenType.DELETE:
            continue
        end_index, end_char = _statement_end(tokens, i + 1, text)
        depth, out_at = 0, None
        for j in range(i + 1, end_index):
            tt = tokens[j].token_type
            if tt == TokenType.L_PAREN:
                depth += 1
            elif tt == TokenType.R_PAREN:
                depth -= 1
            elif tt == TokenType.RETURNING and depth == 0:
                out_at = j
                break
        if out_at is None:
            continue
        depth, clause_end = 0, end_index
        for j in range(out_at + 1, end_index):
            tt = tokens[j].token_type
            if tt == TokenType.L_PAREN:
                depth += 1
            elif tt == TokenType.R_PAREN:
                depth -= 1
            elif depth == 0 and tt == TokenType.INTO:
                after = tokens[j + 1] if j + 1 < end_index else None
                if after is not None and after.token_type == TokenType.PARAMETER:
                    rc.refuse("R05")
                elif rc.oracle:
                    rc.refuse("R20")
                else:
                    rc.refuse("R25", detail="OUTPUT .. INTO (run a SELECT after the change)")
                return []
            elif depth == 0 and tt in (TokenType.FROM, TokenType.WHERE):
                clause_end = j
                break
        if clause_end == end_index:
            continue  # already at the end
        start = tokens[out_at].start
        stop = tokens[clause_end].start
        clause = text[start:stop].rstrip()
        edits.append((start, stop, re.sub(r"[^\n]", " ", text[start:stop])))
        edits.append((end_char, end_char, " " + clause, [(1, start, len(clause))]))  # a copy: its source positions
    return edits


# -- generators ----------------------------------------------------------------------------------------------------

def _oracle_returning(gen, node):
    """M04 Oracle: ``RETURNING a, b INTO :o1, :o2`` (out binds of the caller)."""
    text = gen.returning_sql(node)
    count = node.meta.get("tsql_into") if node.meta else None
    if count:
        text += " INTO " + ", ".join(":o%d" % (n + 1) for n in range(count))
    return text
