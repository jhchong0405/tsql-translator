import itertools
from typing import NamedTuple

from sqlglot import exp

from . import tsql_binding
from .tsql_base import (GROWTH_LIMIT, REFUSAL_VARIANTS, TEXT_TYPES, RefuseError, build_type, int_literal, is_star,
                        node_position, unparen)
from .tsql_batch import _statement_position, _variable_name, _variable_position
from .tsql_nodes import keys_cover, own_aggregates, own_parts
from .tsql_structure import TOP_COUNT_DETAIL, apply_rowcount, in_database
from .tsql_types import kind_of
from .tsql_variable_folds import _number, _v01_fold
from .tsql_variable_values import (V01_RANDOM_ROW, V01_RANDOM_WHERE, _v01_bare, _v01_budget, _v01_const_overflow,
                                   _v01_decide, _v01_exact_literal, _v01_is_null, _v01_is_text, _v01_literal_family,
                                   _v01_money_literal, _v01_null, _v01_operator_error, _v01_pending, _v01_put,
                                   _v01_randoms, _v01_reads_setting, _v01_risky, _v01_row_column, _v01_size, _v01_typed)
from .tsql_volatile import volatile_counts


def _declared(var, batch, variables, rc):
    entry = variables.get(var)
    if entry is not None and entry["batch"] == batch:
        return entry
    rc.refuse("R49", message=REFUSAL_VARIANTS["R49_variable"].format(var="@" + var),
              **_variable_position(var, batch, rc))
    return None


def _assign(var, value, batch, variables, rc, node=None, keeps=False):
    """V01 items 2 and 3: store the value of @var converted to its declared type, whatever the source, by the
    V01 decision table (``_v01_decide``). A refusal without a position (R25, R06, R50 of the value) gets the
    position of the assignment."""
    entry = _declared(var, batch, variables, rc)
    if entry is None:
        return
    try:
        _assign_value(var, entry, value, batch, variables, rc, keeps=keeps)
    except RefuseError as exc:
        if exc.line is not None:
            raise
        line, col = node_position(node)
        where = {"line": line + rc.data.get("line_offset", 0), "col": col} if line is not None \
            else _variable_position(var, batch, rc)
        raise rc.refusal_at(exc.id, exc.message, where.get("line"), where.get("col")) from None


def _keep_reads(var, entry, variables):
    for other in variables.values():
        if var in (other.get("deps") or ()) and other is not entry and other["batch"] == entry["batch"]:
            other["deps"] = other["deps"] - {var} | set(entry.get("deps") or ())


def _assign_value(var, entry, value, batch, variables, rc, keeps=False):
    """V01: every value goes through the decision table (``_v01_decide``): NULL and a literal now, any other
    value (a scalar subquery, an expression, another variable) after P7, when the type of its source is known
    (``_v01_pending`` / ``_v01_sources``)."""
    _keep_reads(var, entry, variables)
    entry["deps"] = {n for n in (_variable_name(p) for p in value.find_all(exp.Parameter)) if n}
    if not keeps and var not in entry["deps"] and _v01_risky(entry):
        # the earlier value is replaced and never read: SQL Server computed it, and stops on its error (W30)
        rc.data.setdefault("v01_dead", []).append((var, entry["value"]))
    value = _substitute(value.copy(), batch, variables, rc)
    # each use of a variable copies its value: stop before the copies make the build slow (the size check of P15
    # comes only after the SQL is written), counted on the built form (each pending value becomes its form)
    _v01_budget(value, "the value of @" + var, rc)
    if isinstance(value, exp.Paren) and isinstance(value.this, exp.Query):
        value = exp.Subquery(this=value.this.copy())
    entry["query"] = isinstance(value, exp.Subquery)
    if entry["query"] and rc.write:
        rc.refuse("R06", message=REFUSAL_VARIANTS["R06_write"])
    if _v01_is_null(value):
        _store(entry, _v01_null(entry["type"], rc), rc)
        rc.applied("V01")
        return
    family = None if entry["query"] else _v01_literal_family(value)
    if family in ("int", "decimal") and _v01_money_literal(value, batch, rc):
        family = "money"  # a money literal ($2.5, B08)
    if family in ("int", "decimal", "money"):
        for item in value.find_all(exp.Neg, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod):
            _v01_operator_error(item, rc)  # a constant that SQL Server rejects (-@b with @b bit: Msg 8117)
    _v01_const_overflow(value, rc)  # also the constant parts of a value that the target computes
    if family is not None:
        _store(entry, _v01_exact_literal(
            _v01_fold(_v01_decide(entry["type"], "literal", family, rc), value, entry["type"], rc),
            entry["type"], rc), rc)
        rc.applied("V01")
        return
    if rc.write:
        rc.refuse("R06", message=REFUSAL_VARIANTS["R06_write"])
    _store(entry, _v01_pending(value, entry["type"], var, rc), rc)
    rc.applied("V01")


V01_CONTEXT = ("@{var} holds a value that SQL Server computes under {given}, and the statement that reads it here runs "
               "under {now}: the translation would compute the value with the later setting. Write the SET or the USE "
               "before the value, or give the variable a constant")
V01_SETTINGS = ("dateformat", "datefirst", "language")


def _context(rc):
    return {**{name: rc.session[name] for name in V01_SETTINGS}, "use": rc.data.get("use_link")}


def _store(entry, value, rc):
    for table in value.find_all(exp.Table) if value is not None else ():
        if tsql_binding.cte_of(table) is None:
            table.meta["tsql_no_cte"] = True
    entry["value"] = value
    entry["context"] = _context(rc)


def _shown_setting(name, value):
    return "USE %s" % value if name == "use" and value else "the home database" if name == "use" \
        else "SET %s %s" % (name.upper(), value)


def _read_value(var, entry, rc):
    given, node = entry.get("context"), _value_node(entry, rc)
    if given is not None and _v01_risky(entry):
        now = _context(rc)
        for name in (n for n in given if given[n] != now[n]):
            refusal = {"detail": V01_CONTEXT.format(var=var, given=_shown_setting(name, given[name]),
                                                    now=_shown_setting(name, now[name])),
                       **_variable_position(var, entry["batch"], rc)}
            if name == "dateformat":
                node.meta["tsql_v01_format"] = (given[name], refusal)
                rc.data["v01_formats"] = True
            elif not in_database(node, given[name] or rc.schema.home) if name == "use" \
                    else _v01_reads_setting(entry["value"], name):
                rc.refuse("R25", **refusal)
    return node


def _in_ctes(node, select, condition=False):
    with_ = select.args.get("with_")
    names = {cte.alias_or_name.lower() for cte in with_.expressions} if with_ is not None else ()
    if not any(table.name.lower() in names and not table.args.get("db") and not table.meta_get("tsql_no_cte")
               and tsql_binding.cte_of(table) is None for table in node.find_all(exp.Table)):
        return node
    kinds = (exp.Select, exp.SetOperation)
    queries = [part for part in node.walk(prune=lambda part: isinstance(part, kinds)) if isinstance(part, kinds)]
    if len(queries) == 1:
        queries[0].set("with_", with_.copy())
        return node
    query = exp.Select(expressions=[exp.Literal.number(1) if condition else node], with_=with_.copy())
    if not condition:
        return exp.Subquery(this=query)
    query.set("where", exp.Where(this=node))
    return exp.Exists(this=query)


def _own_reads(expr, index, names, new_values, entries, rc):
    """One rule of a SELECT assignment, with and without FROM (SQL Server assigns left to right within a row): in
    the source of target ``index``, a target that is assigned earlier in the list reads the new value of its
    latest assignment to the left (``new_values``; the same target can be assigned twice), the target itself
    and a later target read the value from before the statement. Each value goes in through _v01_put, so it keeps
    its parentheses under a stronger operator."""
    expr = expr.copy()
    for param in list(expr.find_all(exp.Parameter)):
        var = _variable_name(param)
        if var not in names or (param.parent is None and param is not expr):
            continue
        # the latest assignment of the variable to the left of this source (the same target can be assigned
        # twice); none: the value from before the statement
        left = [k for k in range(index) if names[k] == var and new_values[k] is not None]
        value = new_values[left[-1]].copy() if left else _read_value(var, entries[names.index(var)], rc)
        if param is expr:
            return value
        _put_copy(param, value, rc)
    return expr


def _reduce_select_assign(statement, batch, variables, rc):
    """V01 item 4: SELECT @a = e1, @b = e2 FROM .. WHERE .. (Read only). Without FROM: the assignment, or with a
    WHERE (Read) ``CASE WHEN <where> THEN e ELSE <earlier value> END`` (SQL Server assigns only when the WHERE is
    true); GROUP BY, HAVING or TOP without FROM is refused. Both forms read their own targets by one rule
    (``_own_reads``); with FROM, a statement that reads one of its own targets, in a source or in a clause (WHERE,
    ORDER BY, TOP, ..), needs at most one row (an aggregate without GROUP BY, TOP 1 over a unique order, a
    unique-key filter), else R06: a clause reads the value from before the statement, and over more rows SQL
    Server can read it again after each row (Microsoft documents such a form as undefined), so the cursor walk
    ``WHERE order_id > @id`` translates only with TOP 1 over a unique order.
    TOP (0) assigns nothing; TOP (NULL) and a negative TOP are refused (Msg 1014, 127); ORDER BY a position orders by
    that item."""
    def refuse(rid, **fmt):
        rc.refuse(rid, **fmt, **_statement_position(statement, batch, rc))

    if statement.args.get("offset") and statement.args.get("distinct"):
        refuse("R25", detail="SELECT DISTINCT @variable = .. with OFFSET (the OFFSET counts the different rows of all "
                             "the values); read the row in a derived table")
        return
    if statement.args.get("from_") is None:
        _assign_without_from(statement, batch, variables, rc, refuse)
        return
    if rc.write:
        refuse("R06", message=REFUSAL_VARIANTS["R06_write"])
        return
    names = [_variable_name(eq.this) for eq in statement.expressions]
    entries = [_declared(var, batch, variables, rc) for var in names]
    if None in entries:
        return
    base = statement.copy()
    own_read = _bind_clauses(base, names, batch, variables, rc)
    if len(names) > 1 and _v01_randoms(base):
        # SQL Server assigns every variable from the one row of the statement; each variable becomes its own
        # scalar subquery here, and a random order can give each one another row
        refuse("R25", detail=V01_RANDOM_ROW)
        return
    plan = _row_plan(base, names, own_read, batch, statement, rc, refuse)
    if plan is None:
        return
    if plan.top == 0:
        # TOP (0) assigns nothing: every target keeps its value from before the statement; SQL Server still
        # compiles the sources, so their operator errors (-@a with @a bit: Msg 8117) are refused
        for i, eq in enumerate(base.expressions):
            source = _own_reads(eq.expression, i, names, [None] * len(names), entries, rc)
            for item in source.find_all(exp.Neg, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod):
                _v01_operator_error(item, rc)
        rc.applied("V01")
        return
    deps = _source_reads(statement, names, entries)
    kept = _kept_reads(statement)
    new_values = [None] * len(names)
    for i, (eq, var, entry) in enumerate(zip(base.expressions, names, entries)):
        source = _own_reads(eq.expression, i, names, new_values, entries, rc)
        if own_read is not None:
            new_values[i] = _v01_pending(source.copy(), entry["type"], var, rc)
        if plan.always_one_row and var not in kept[i] and _v01_risky(entry):
            rc.data.setdefault("v01_dead", []).append((var, entry["value"]))  # replaced, never read (W30)
        value = _assigned_value(base, plan, source, var, entry, rc, refuse)
        _v01_budget(value, "the value of @" + var, rc)
        _keep_reads(var, entry, variables)
        _store(entry, value, rc)
        entry["query"] = True
        entry["deps"] = deps[i] - {var}
    rc.applied("V01")


def _assign_without_from(statement, batch, variables, rc, refuse):
    if statement.args.get("order"):
        refuse("R25", detail="an ORDER BY in a SELECT @variable = .. without FROM raises Msg 156 on SQL Server")
        return
    if statement.args.get("group") or statement.args.get("having") or statement.args.get("limit"):
        refuse("R25", detail="SELECT @variable = .. without FROM but with GROUP BY, HAVING or TOP (the assignment can "
                             "be skipped); write a SET or a query with FROM")
        return
    if any(own_aggregates(eq.expression) or own_parts(eq.expression, exp.Window) for eq in statement.expressions):
        # SQL Server aggregates the one row of the select (filtered by its WHERE): SELECT @v = COUNT(*) is 1,
        # with WHERE 1 = 0 it is 0 (measured); inlined into the main query it would aggregate other rows
        refuse("R25", detail="SELECT @variable = <aggregate or window function> without FROM (SQL Server aggregates "
                             "the one row of that SELECT); write the value, or a query with FROM")
        return
    where = statement.args.get("where")
    if where is not None and rc.write:
        refuse("R06", message=REFUSAL_VARIANTS["R06_write"])
        return
    condition = _in_ctes(where.this.copy(), statement, condition=True) if where is not None else None
    if condition is not None and _v01_randoms(condition):
        # SQL Server tests the WHERE once for all the variables; the target would test a random WHERE again
        # in each variable and at each use
        refuse("R25", detail=V01_RANDOM_WHERE)
        return
    condition = _substitute(condition, batch, variables, rc) if condition is not None else None
    names = [_variable_name(eq.this) for eq in statement.expressions]
    entries = [_declared(var, batch, variables, rc) for var in names]
    if None in entries:
        return
    deps = _source_reads(statement, names, entries)
    new_values = [None] * len(names)
    for i, (eq, var, entry) in enumerate(zip(statement.expressions, names, entries)):
        earlier = _read_value(var, entry, rc) if condition is not None else None
        kept = set(entry.get("deps") or ()) if condition is not None else set()
        source = _in_ctes(eq.expression.copy(), statement)
        keeps = condition is not None or var in {_variable_name(p) for p in source.find_all(
            exp.Parameter)}  # the old value stays in the new one (an own read, or the CASE of a WHERE)
        source = _own_reads(source, i, names, new_values, entries, rc)
        _assign(var, source, batch, variables, rc, node=eq, keeps=keeps)
        entry["deps"] = (deps[i] | kept) - {var}
        if condition is not None:
            case = exp.Case(ifs=[exp.If(this=condition.copy(), true=_value_node(entry, rc))], default=earlier)
            case.meta["tsql_v01_var"] = var
            _v01_budget(case, "the value of @" + var, rc)
            _store(entry, _v01_typed(case, entry["type"]), rc)
            entry["query"] = True
        new_values[i] = _value_node(entry, rc)


def _bind_clauses(base, names, batch, variables, rc):
    """Every @v of every clause (the select expressions, WHERE, JOIN ON, GROUP BY, HAVING, ORDER BY, TOP) gets its
    value. A target of this statement read in a clause (WHERE, ORDER BY, ..) reads its value from before the
    statement (the clause is evaluated before the row is assigned); in a source it follows ``_own_reads``. Returns
    the first target that the statement reads, or None."""
    own_read = None
    targets = {id(eq.this) for eq in base.expressions}
    sources = {id(eq.expression) for eq in base.expressions}
    for param in list(base.find_all(exp.Parameter)):
        var = _variable_name(param)
        if id(param) in targets or var is None or param.parent is None:
            continue
        if var in names:
            own_read = own_read or var
            if any(id(up) in sources for up in _ancestors(param)):
                continue
        _put_variable(param, batch, variables, rc)
    return own_read


FETCH_COUNT = "a %s value as an argument of FETCH raises Msg 1060 on SQL Server (CAST it to int)"


class _RowPlan(NamedTuple):
    aggregate: bool = False
    top: int | None = None
    keeps_a_row: bool = True
    always_one_row: bool = False
    same_values: bool = False
    takes_last_row: bool = False
    converts_more_rows: bool = False


def _row_plan(base, names, own_read, batch, statement, rc, refuse):
    sources = [eq.expression for eq in base.expressions]
    # an aggregate select without GROUP BY: every source is an aggregate or reads no column of the row (a variable, a
    # literal or a nested query is one value of the statement: SELECT @a = MAX(qty), @b = @a + 1 is one row)
    aggregate = not base.args.get("group") and any(map(own_aggregates, sources))
    if aggregate and any(_reads_outer(e, base, rc) or own_parts(e, exp.Column) and not own_aggregates(e)
                         for e in sources):
        return refuse("R06", message=REFUSAL_VARIANTS["R06_aggregate"])
    if not aggregate:
        apply_rowcount(base, rc, **_statement_position(statement, batch, rc))
    order = base.args.get("order")
    limit = base.args.get("limit")
    options = limit.args.get("limit_options") if isinstance(limit, exp.Limit) else None
    percent = options is not None and options.args.get("percent")
    top, keeps_a_row = None, limit is None
    skips_rows, fetches = base.args.get("offset") is not None, isinstance(limit, exp.Fetch)
    if order is None and options is not None and options.args.get("with_ties"):
        return refuse("R15")
    if isinstance(limit, exp.Limit):
        count = _number(limit.expression)
        null = _v01_is_null(_v01_bare(unparen(limit.expression)))
        counted = kind_of(limit.expression) if count is not None and not percent else "int"
        if null or (count is not None and (count < 0 or (count > 100 if percent else count != int(count)))):
            # SQL Server Msg 1014 (TOP (NULL)), Msg 127 (a negative TOP) and Msg 1060 (a TOP with a fraction)
            return refuse("R25", detail="TOP (%s)%s of a SELECT assignment raises an error on SQL Server (Msg %s)" % (
                "NULL" if null else count, " PERCENT" if percent else "",
                "1014" if null else "1031" if percent else "127" if count < 0 else "1060"))
        if counted != "int":
            return refuse("R25", detail=TOP_COUNT_DETAIL % counted)
        if count is not None:
            keeps_a_row = count > 0
            top = int(count) if not percent or count == 0 else None
    fetched = _number(limit.args.get("count")) if fetches else None
    counted = kind_of(unparen(limit.args["count"])) if fetched is not None else "int"
    if counted != "int":
        return refuse("R25", detail=FETCH_COUNT % counted)
    if fetched is not None and fetched >= 1:
        top, keeps_a_row = int(fetched), True
    if top == 0:
        return _RowPlan(aggregate, top, keeps_a_row)
    if order is not None and not _order_positions(base, order, names, refuse):
        return None
    if aggregate and order is not None and any(
            own_parts(o.this, exp.Column) and not own_aggregates(o.this) for o in order.expressions):
        # SQL Server Msg 8127: a column in the ORDER BY of an aggregate select
        return refuse("R25", detail="the ORDER BY of an aggregate SELECT assignment orders by a column that is not "
                                    "in an aggregate (SQL Server Msg 8127)")
    unique_order = order is not None and _unique_order(base, rc)
    pinned = _unique_where(base, rc)
    at_most_one = aggregate or (top == 1 and unique_order) or (pinned and not base.args.get("group"))
    if own_read is not None and not at_most_one:
        return refuse("R06", message=REFUSAL_VARIANTS["R06_own_read"].format(var="@" + own_read))
    takes_last_row = same_values = False
    if not at_most_one:
        same_row = own_read is None and all(_same_for_each_row(e, base, rc) for e in sources)
        if top == 1 and len(names) == 1:
            # one variable from one row of an order with ties: SQL Server also takes any of the tied rows
            limit.set("limit_options", None)
        elif order is not None and (limit is None or top is not None or fetches):
            takes_last_row = len(names) == 1 or unique_order
            same_values = not takes_last_row and same_row
            if not takes_last_row and not same_values:
                return refuse("R06", message=REFUSAL_VARIANTS["R06_ties"].format(var="@" + names[0]))
        elif _grouping_sets(base) or not pinned:
            same_values = same_row
            if not same_values:
                return refuse("R06", var="@" + names[0])
    # An aggregate without GROUP BY and HAVING gives exactly one row, also over no rows (COUNT 0, SUM NULL): the
    # assignment always happens, so the earlier value is never kept.
    always_one_row = aggregate and not base.args.get("having") and keeps_a_row and not skips_rows
    # TOP n of more rows: SQL Server can convert every row before it takes the first n (it does when it sorts)
    top_rows = limit is not None and not (aggregate or same_values or _v01_key_order(base, rc)) \
        and bool(base.args.get("group") or not pinned)
    return _RowPlan(aggregate, top, keeps_a_row, always_one_row, same_values, takes_last_row,
                    converts_more_rows=takes_last_row or top_rows)


def _order_positions(base, order, names, refuse):
    """ORDER BY a position orders by that item of the select list (the source of that target); False after a
    refusal."""
    for ordered in order.expressions:
        if not (isinstance(ordered.this, exp.Literal) and int_literal(ordered.this)):
            continue
        k = int(ordered.this.name)
        if not 1 <= k <= len(base.expressions):
            refuse("R25", detail="the ORDER BY position number %d is out of range of the select list "
                                 "(SQL Server Msg 108)" % k)
            return False
        item = base.expressions[k - 1].expression
        if any(_variable_name(p) in names for p in item.find_all(exp.Parameter)):
            refuse("R25", detail="ORDER BY %d orders by an item that reads a target of the same "
                                 "SELECT; write the order expression" % k)
            return False
        ordered.set("this", item.copy())
    return True


def _kept_reads(statement):
    """A target depends on the variables of its own source and of the clauses (WHERE, ORDER BY, TOP, ..), not on
    the other targets: an unread target then gets W30 also when the statement reads another one."""
    in_items = {id(n) for eq in statement.expressions for n in eq.walk()}
    clauses = {_variable_name(p) for p in statement.find_all(exp.Parameter) if id(p) not in in_items} - {None}
    return [clauses | {_variable_name(p) for p in eq.expression.find_all(exp.Parameter)}
            for eq in statement.expressions]


def _source_reads(statement, names, entries):
    """The variables that each assignment reads (W30 of the variables that the next statements do not read): a target
    of an earlier assignment of this SELECT is its new value, a later one its old value (with the reads of that
    old value), a variable of FROM / WHERE .. its value (fuzzer seed 1108: @a = @b + x, @b = .. reads the old @b,
    so the new @b is not read and its error is W30)."""
    old = {name: set(entry.get("deps") or ()) for name, entry in zip(names, entries)}
    inside = {id(p) for eq in statement.expressions for p in eq.find_all(exp.Parameter)}
    outside = set()
    for p in statement.find_all(exp.Parameter):
        name = _variable_name(p)
        if name and id(p) not in inside:
            outside |= old.get(name, {name})
    reads = []
    for i, eq in enumerate(statement.expressions):
        found = set(outside)
        for name in {_variable_name(p) for p in eq.expression.find_all(exp.Parameter)} - {None}:
            found |= {name} if name in names[:i] else old.get(name, {name})
        reads.append(found)
    return reads


def _assigned_value(base, plan, source, var, entry, rc, refuse):
    dtype, earlier = entry["type"], entry["value"]
    constant = plan.same_values or (plan.aggregate and not own_aggregates(source) and not own_parts(source, exp.Column))
    if constant:
        # a source of variables and literals in an aggregate select (SELECT @a = @a * 2, @b = COUNT(*)): one
        # value, not a query over the rows of the table (that query would return each row)
        value = _v01_pending(_in_ctes(source.copy(), base), dtype, var, rc)
    else:
        sub = base.copy()
        item = source.copy()
        if sub.args.get("order") is not None and not isinstance(item, exp.Column):
            # PostgreSQL binds a bare ORDER BY name to an output column first, and it names CASE .. ELSE col
            # END and CAST(col ..) after col: ORDER BY col then sorted by the value (fuzzer seed 1169623462)
            item = exp.Alias(this=item, alias=_free_alias("v01_v", _bare_names(sub.args["order"])))
        sub.set("expressions", [item])
        row = _last_row(sub) if plan.takes_last_row else sub
        value = _v01_pending(exp.Subquery(this=row), dtype, var, rc)
    if plan.converts_more_rows:
        value.meta["tsql_v01_rows"] = True
    if plan.always_one_row or not (constant or not (earlier is None or _v01_is_null(earlier))):
        return value
    probe = _row_probe(base, plan)
    if _random_rows(probe):
        refuse("R25", detail=V01_RANDOM_WHERE)
    # the CASE and its earlier value hold values of the declared type, which the X rules read: a bit
    # @a = .. FROM t (no row: the earlier 0) is bit, so ISNULL(@a, -1) is 1 on SQL Server; X16 typed
    # the CASE int by its THEN bit and ELSE 0 and PostgreSQL kept -1 (fuzzer gate seed 1937275471,
    # script 01169)
    return _v01_typed(exp.Case(ifs=[exp.If(this=exp.Exists(this=probe), true=value)],
                               default=_read_value(var, entry, rc)), dtype)


def _row_probe(base, plan):
    probe = base.copy()
    probe.set("expressions", [exp.Count(this=exp.Star()) if plan.aggregate and not base.args.get("having")
                              else exp.Literal.number(1)])
    probe.set("order", None)
    limit = probe.args.get("limit")
    options = limit.args.get("limit_options") if isinstance(limit, exp.Limit) else None
    if plan.keeps_a_row:
        probe.set("limit", None)
    elif options is not None and not options.args.get("percent"):
        limit.set("limit_options", None)
    return probe


def _random_rows(probe):
    if not _v01_randoms(probe):
        return False
    columns = list(probe.find_all(exp.Column)) + [star for star in probe.find_all(exp.Star)
                                                  if isinstance(star.parent, exp.Select)]
    read, found = None, {}
    while read is None or read.keys() != found.keys():
        read, names = found, {}
        found = {id(column): column for column in columns if _decides_a_row(column, read, names)}
    return any(_decides_a_row(node, read, names) for node in probe.find_all(exp.Rand, exp.Uuid, exp.Anonymous)
               if _v01_randoms(node))


def _decides_a_row(node, read, names):
    while node.parent is not None:
        child, node = node, node.parent
        if isinstance(node, (exp.Except, exp.Intersect)):
            return True
        if isinstance(node, exp.Values):
            return bool(read)
        if not isinstance(node, exp.Select):
            continue
        relation = _relation(node)
        if child.arg_key == "expressions" and relation is not None:
            if id(relation) not in names:
                names[id(relation)] = {column.name.lower() for column in read.values() if _can_read(column, relation)}
            return _is_read(child, relation, names[id(relation)]) or _merges_rows(node, relation) \
                and node.root().find(exp.Offset) is not None
        if child.arg_key == "order" and relation is not None:
            return any(select.args.get(key) for select in node.root().find_all(exp.Select)
                       for key in ("where", "having", "joins") if all(up is not node for up in _ancestors(select)))
        if child.arg_key not in ("expressions", "order") and (relation is not None or node.parent is None):
            return True
    return False


def _relation(query):
    while isinstance(query.parent, (exp.SetOperation, exp.Subquery, exp.Paren)):
        query = query.parent
    if isinstance(query.parent, (exp.CTE, exp.Lateral)):
        return query.parent
    return query if isinstance(query.parent, (exp.From, exp.Join)) else None


def _merges_rows(select, relation):
    return any(up.args.get("distinct") for up in itertools.takewhile(lambda up: up is not relation, _ancestors(select)))


def _can_read(column, relation):
    if isinstance(relation, exp.CTE):
        return True
    if any(up is relation for up in _ancestors(column)):
        return False
    holder = relation.find_ancestor(exp.Select)
    return column.text("table").lower() in ("", relation.alias.lower()) or bool(relation.args.get("pivots")) \
        or holder is not None and any(map(is_star, holder.expressions))


def _is_read(item, relation, read):
    first, names = tsql_binding.first_select(relation.this) or item.parent, relation.alias_column_names
    if "*" in read or any(map(is_star, (*first.expressions, *item.parent.expressions))):
        own = item.parent is first and not names and "*" not in read
        return item.alias_or_name.lower() in read if own else bool(read)
    names = names or [other.alias_or_name for other in first.expressions]
    return item.index >= len(names) or names[item.index].lower() in read


def _ancestors(node):
    while node is not None:
        yield node
        node = node.parent


def _bare_names(order):
    return {column.name.lower() for column in order.find_all(exp.Column) if not column.table}


def _free_alias(name, used):
    while name in used:
        name += "_"
    return exp.to_identifier(name)


def _last_row(sub):
    """The select of the last row that SQL Server assigns from: ORDER BY reversed and LIMIT 1; with TOP n (n > 1),
    OFFSET or FETCH the last of the rows that they leave, ``SELECT v FROM (SELECT v, k1, .. ORDER BY .. LIMIT n) ORDER
    BY k1 DESC .. LIMIT 1``."""
    order = sub.args["order"]
    if sub.args.get("limit") is None and sub.args.get("offset") is None:
        for ordered in order.expressions:
            ordered.set("desc", not bool(ordered.args.get("desc")))
            if ordered.args.get("nulls_first") is not None:
                ordered.set("nulls_first", not ordered.args.get("nulls_first"))
        sub.set("limit", exp.Limit(expression=exp.Literal.number(1)))
        return sub
    inner = sub.copy()
    keys = []
    used = _bare_names(order)
    value = _free_alias("v01_v", used)
    columns = [exp.Alias(this=inner.expressions[0].unalias().copy(), alias=value)]
    for k, ordered in enumerate(order.expressions):
        key = _free_alias("v01_k%d" % (k + 1), used)
        columns.append(exp.Alias(this=ordered.this.copy(), alias=key))
        flipped = ordered.copy()
        flipped.set("this", exp.column(key.copy(), table="v01_t"))
        flipped.set("desc", not bool(ordered.args.get("desc")))
        if ordered.args.get("nulls_first") is not None:
            flipped.set("nulls_first", not ordered.args.get("nulls_first"))
        keys.append(flipped)
    inner.set("expressions", columns)
    outer = exp.Select(expressions=[exp.column(value.copy(), table="v01_t")])
    outer.set("from_", exp.From(this=exp.Subquery(this=inner, alias=exp.TableAlias(
        this=exp.to_identifier("v01_t")))))
    outer.set("order", exp.Order(expressions=keys))
    outer.set("limit", exp.Limit(expression=exp.Literal.number(1)))
    return outer


def _single_table(select, rc):
    from_ = select.args.get("from_")
    if rc.schema is None or from_ is None or select.args.get("joins") or not isinstance(from_.this, exp.Table):
        return None
    return _catalogue_table(from_.this, select, rc)


def _catalogue_table(table, select, rc):
    if rc.schema is None or tsql_binding.cte_of(table) is not None:
        return None
    return rc.schema.table(table.catalog or rc.data.get("use_link"), table.db or None, table.name)


def _compares_the_key_itself(column, constant, info, rc):
    known = info.columns.get(column.name.lower())
    if known is None or not known.tsql or build_type(known.tsql).this not in TEXT_TYPES:
        return True
    value = unparen(constant)
    declared = rc.type_of(value) if value.meta_get("tsql_v01_value") else None
    if declared is not None and declared.this not in TEXT_TYPES:
        return _v01_is_null(value)
    return _v01_is_null(constant) or _v01_is_text(constant, rc)


def _pinned_columns(select, info, rc):
    pinned = set()
    where = select.args.get("where")
    for eq in where.find_all(exp.EQ) if where is not None else ():
        parent = eq.parent
        while isinstance(parent, (exp.And, exp.Paren)):
            parent = parent.parent
        if parent is not where:
            continue  # an = under an OR, a NOT or in a nested query of the WHERE pins nothing of this select
        for a, b in ((eq.this, eq.expression), (eq.expression, eq.this)):
            if isinstance(a, exp.Column) and _statement_constant(b) and _compares_the_key_itself(a, b, info, rc):
                pinned.add(a.name.lower())
    return pinned


def _unique_order(select, rc):
    """True when the ORDER BY of a one-table select gives each row its own place: its bare columns, with the
    columns that the WHERE pins with ``col = constant``, hold every column of a P/U key."""
    order = select.args.get("order")
    info = _single_table(select, rc)
    if order is None or info is None or select.args.get("group"):
        return False
    named = {o.this.name.lower() for o in order.expressions if isinstance(o.this, exp.Column)}
    return keys_cover(info.keys, named | _pinned_columns(select, info, rc))


def _v01_key_order(select, rc):
    """True when SQL Server reads the rows of a one-table select in the order of its ORDER BY without a sort: the
    bare columns of the ORDER BY, in one direction, are the columns of the P key in key order, after the key
    columns that the WHERE pins with ``col = constant`` (the P key is the clustered index of the table, the default
    of SQL Server). TOP n then stops after n rows and converts no other row."""
    order = select.args.get("order")
    info = _single_table(select, rc)
    if order is None or info is None or any(select.args.get(k) for k in ("group", "having", "distinct", "qualify")):
        return False
    if any(e.find(exp.Window) is not None for e in select.expressions):
        return False
    key = next((k["columns"] for k in info.keys if k.get("type") == "P"), None)
    if not key or not all(isinstance(o.this, exp.Column) for o in order.expressions):
        return False
    if len({bool(o.args.get("desc")) for o in order.expressions}) > 1:
        return False
    pinned = _pinned_columns(select, info, rc)
    named = [o.this.name.lower() for o in order.expressions if o.this.name.lower() not in pinned]
    rest = [c.lower() for c in key if c.lower() not in pinned]
    return named == rest[:len(named)]


def _reads_outer(source, select, rc):
    for column in source.find_all(exp.Column):
        scope, value = column, False
        while scope is not source and not value:
            scope = scope.parent
            value = bool(scope.meta_get("tsql_v01_value"))
        if value or column is source or _v01_row_column(column, source):
            continue
        scope = column.find_ancestor(exp.Select)
        while scope is not None and scope is not select and not _has_column(scope, column, select, rc):
            scope = scope.find_ancestor(exp.Select)
        if scope is None or scope is select:
            return True
    return False


def _has_column(select, column, statement, rc):
    from_ = select.args.get("from_")
    relations = ([from_.this] if from_ is not None else []) + [j.this for j in select.args.get("joins") or ()]
    if column.table:
        return any(r.alias_or_name.lower() == column.table.lower() for r in relations)
    name = column.name.lower()
    for relation in relations:
        info = _catalogue_table(relation, statement, rc) if isinstance(relation, exp.Table) else None
        named = info.columns if info is not None else relation.alias_column_names or (
            relation.named_selects if isinstance(relation, exp.Subquery) else ())
        if name in {str(n).lower() for n in named}:
            return True
    return False


def _same_for_each_row(source, select, rc):
    return not own_parts(source, exp.Column) and not own_parts(source, exp.Window) and not own_aggregates(source) \
        and not any(volatile_counts(source)) and not _reads_outer(source, select, rc)


def _grouping_sets(select):
    group = select.args.get("group")
    return group is not None and group.find(*tsql_binding.GROUPING_FORMS) is not None


def _unique_where(select, rc):
    """True when the WHERE of a one-table select pins every column of a P/U key with ``col = literal``."""
    info = _single_table(select, rc)
    return info is not None and keys_cover(info.keys, _pinned_columns(select, info, rc))


def _statement_constant(node):
    """True for one value of the whole statement: a literal, the value of a variable (it reads no column of the
    select) or arithmetic of them."""
    if isinstance(node, (exp.Literal, exp.Null)) or node.meta_get("tsql_type"):
        return True
    if isinstance(node, (exp.Neg, exp.Paren)):
        return _statement_constant(node.this)
    if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
        return _statement_constant(node.this) and _statement_constant(node.expression)
    return False


def _substitute(node, batch, variables, rc):
    """Replace the @v references inside ``node`` with their values and return ``node``; when ``node`` is itself a
    Parameter, return its value (the caller puts it in the place of the Parameter)."""
    var = _variable_name(node)
    if var is not None:
        entry = _declared(var, batch, variables, rc)
        return node if entry is None else _read_value(var, entry, rc)
    for param in list(node.find_all(exp.Parameter)):
        if _variable_name(param) is not None and param.parent is not None:
            _put_variable(param, batch, variables, rc)
    return node


def _put_variable(param, batch, variables, rc):
    var = _variable_name(param)
    entry = _declared(var, batch, variables, rc)
    if entry is None:
        return
    value = _read_value(var, entry, rc)
    _v01_group_check(param, value, var, rc)
    _v01_order_check(param, var, rc)
    _v01_set_item_check(param, var, rc)
    _put_copy(param, _v01_limit_value(param, value), rc)


def _put_copy(param, value, rc):
    size, copies = _v01_size(value, rc)
    place = _v01_put(param, value)
    rc.data["v01_copied_size"] = rc.data.get("v01_copied_size", 0) + (size if copies else 0)
    if rc.data["v01_copied_size"] > GROWTH_LIMIT:
        rc.data["v01_copied_size"] = 0
        _v01_budget(place.root(), "the statement", rc)


def _value_node(entry, rc):
    value = entry["value"]
    if value is None:
        node = _v01_null(entry["type"], rc)  # a DECLARE without a value: NULL of the declared type (V01 table)
    else:
        node = value.copy()
    node.meta["tsql_type"] = True
    # the value of a variable (the expression rules read it: a bit variable is INT on PostgreSQL, _v01_exact,
    # while a bit column is boolean there)
    node.meta["tsql_v01_value"] = True
    node.type = entry["type"].copy()
    return node


def _inline_variables(statement, batch, variables, rc):
    """V01 item 5/7: every @v of the statement gets its value; an undeclared @v is R49. A value that the target
    would compute (a query or a pending V01 value) and that the statement does not read, also through another
    variable (a target of a SELECT assignment depends only on the variables of its own source and of the
    clauses), gets W30, and so does such a value that a later assignment replaces: SQL Server computes it at the
    assignment and stops on its error there, the target never computes it. _v01_dead_values refuses such a value
    when its V01 table cell is a conversion error of SQL Server."""
    read = {n for n in (_variable_name(p) for p in statement.find_all(exp.Parameter)) if n}
    todo = list(read)
    while todo:
        entry = variables.get(todo.pop())
        for dep in (entry or {}).get("deps") or ():
            if dep not in read:
                read.add(dep)
                todo.append(dep)
    unread = sorted("@" + name for name, entry in variables.items()
                    if entry["batch"] == batch and _v01_risky(entry) and name not in read)
    for name, entry in variables.items():
        if entry["batch"] == batch and _v01_risky(entry) and name not in read:
            rc.data.setdefault("v01_dead", []).append((name, entry["value"]))
    replaced = sorted({"@%s (a value that a later assignment replaces)" % name
                       for name, _ in rc.data.get("v01_dead", ()) if "@" + name not in unread})
    if unread or replaced:
        rc.warn("W30", rule="V01", names=", ".join(unread + replaced))
    for param in list(statement.find_all(exp.Parameter)):
        if _variable_name(param) is not None:
            _put_variable(param, batch, variables, rc)
            rc.applied("V01")


def _v01_limit_value(param, value):
    """A value of TOP, OFFSET or FETCH that is not a constant is written in parentheses there (FETCH FIRST (..)
    ROWS): also a CASE or a subquery."""
    if not isinstance(value, (exp.Literal, exp.Null, exp.Var, exp.Neg, exp.Paren)) \
            and isinstance(param.parent, (exp.Limit, exp.Offset, exp.Fetch)):
        return exp.Paren(this=value)
    return value


V01_GROUP_ORACLE = ("@{var} takes its value from a query, and Oracle does not allow a subquery in GROUP BY "
                    "(ORA-22818); group by the column, and use the variable in the select list, WHERE or HAVING")
V01_ORDER_VARIABLE = ("@{var} is a key of the ORDER BY on its own: SQL Server raises Msg 1008 (a variable cannot "
                      "name a column position); order by the column itself")


def _v01_order_check(param, var, rc):
    """A variable alone as a key of the ORDER BY of a query (also in parentheses) is SQL Server Msg 1008; after
    V01 the target would read its value as a column position (ORDER BY 2) or as a constant. A window ORDER BY may
    hold a variable."""
    node = param
    while isinstance(node.parent, exp.Paren):
        node = node.parent
    ordered = node.parent
    if isinstance(ordered, exp.Ordered) and ordered.this is node and isinstance(ordered.parent, exp.Order) \
            and not isinstance(ordered.parent.parent, exp.Window):
        rc.refuse("R25", node=param, detail=V01_ORDER_VARIABLE.format(var=var))


V01_SET_ITEM = ("@{var} takes a value in the SET list of an UPDATE, and an UPDATE of the target sets columns only; write "
                "the UPDATE without the variable")


def _v01_set_item_check(param, var, rc):
    node = param
    while isinstance(node.parent, exp.EQ) and node.arg_key == "this":
        node = node.parent
    if node is not param and isinstance(node.parent, exp.Update) and node.arg_key == "expressions":
        rc.refuse("R25", node=node, detail=V01_SET_ITEM.format(var=var))


def _v01_group_check(param, value, var, rc):
    """A variable whose value holds a query is refused in a GROUP BY on Oracle (ORA-22818)."""
    if rc.oracle and value.find(exp.Query, exp.Subquery) is not None \
            and any(isinstance(up, exp.Group) for up in _ancestors(param)):
        rc.refuse("R25", detail=V01_GROUP_ORACLE.format(var=var))
