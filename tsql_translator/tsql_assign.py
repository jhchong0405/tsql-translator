import collections
import itertools
import re
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation, localcontext

from sqlglot import exp

from . import tsql_binding
from . import tsql_convert
from . import tsql_edges
from .tsql_base import (ARITHMETIC, INT_RANGES, INT_TYPES, NUMBER_KINDS, T, TEXT_TYPES, build_type, insert_columns,
                        is_star, is_untyped_null, keep_slot, literal_text, set_type, settle_write, str_literal,
                        table_info, tsql_name, unparen, unwrap_query)
from .tsql_casts import _unknown_source
from .tsql_date_text import _target_kind, _typed_null
from .tsql_dialects import source_name
from .tsql_nodes import (_bare, _bare_null_value, bit_literal, case, cast_parts, compare, fn, int_value, is_choose,
                         is_null, lit, made, null_constant, num, number_value, own, paren, result_values, typed_null,
                         wrap_in_place)
from .tsql_numbers import bit_text_flag, uuid_text_value
from .tsql_outputs import (_select_sources, _skip_value, _slot_key, _source_output_items, _star_sources,
                           _table_info)
from .tsql_setops import (SEQUENCE_UNION_DETAIL, _sequence_in, _sequence_name, check_set_operation,
                          sequence_union_problem, union_lossy)
from .tsql_types import (CLOCK_TYPES, OPS, UNION_CAST_KINDS, WRITE_FUNCTION_CLASSES, _branches, _kind_from,
                         _literal_type, _pg_integer_form, _precedence_type, _same_type, _write_function_type,
                         decimal_result, derived_column_type, is_clob, kind, kind_of, ps_of, refuse_money_decimals,
                         set_operation_types, sql_type, text_length, values_type)
from .tsql_volatile import volatile_counts


def _assign_entry(value, vtype, dtype, rc):
    """The "assign" entry of a value of ``vtype`` written into ``dtype`` on the target, looked up with the shape of
    ``value`` (``tsql_edges.write_shape``), as the conversion owner looks up the CAST of the conversion point: the
    generated table certifies the assign entry of a planned pair per shape and refuses its entry with no shape (found with the generated table: ``a int DEFAULT 0`` became ``DEFAULT CAST(0 AS
    NUMBER(10))``)."""
    vtype, dtype = tsql_convert.exact_type(vtype), tsql_convert.exact_type(dtype)
    return tsql_convert.lookup(vtype, dtype, rc.target, "write", "assign", shape=tsql_edges.write_shape(value))


def _stored_apart(value, vtype, dtype):
    """A bit of a derived source written into a bit column: a bit variable there is an INT on PostgreSQL, a column a
    boolean, so the CAST (X17) writes it."""
    return kind(vtype) == "bit" and kind(dtype) == "bit" and isinstance(value, exp.Column) \
        and derived_column_type(value) is not None


def _clock_fraction(value, vtype, dtype):
    """A clock function into a datetime2 column keeps the server's own fraction (the targets keep theirs)."""
    return vtype.this == T.DATETIME2 and dtype.this == T.DATETIME2 and _clock(value)


def write_action(value, vtype, dtype, rc):
    """What a value of the T-SQL type ``vtype`` needs before the assignment to a column of ``dtype`` on the target:
    "cast" (``CAST(value AS <dtype>)`` of the conversion point), "later" (``RECIPE_LATER``: a write rule converts it,
    X15 of P12) or "native". The "assign" entry of the conversion table (falling back to its "cast" entry) decides; a
    pair without an entry is "cast" (``lower_cast`` then refuses it: fail closed). Two storage facts of the value go
    before the entry: a bit of a derived source (``_stored_apart``) and a clock function into datetime2
    (``_clock_fraction``)."""
    entry = _assign_entry(value, vtype, dtype, rc)
    if entry is None or _stored_apart(value, vtype, dtype):
        return "cast"
    if _clock_fraction(value, vtype, dtype) or entry.recipe == tsql_convert.RECIPE_NATIVE:
        return "native"
    return "later" if entry.recipe == tsql_convert.RECIPE_LATER else "cast"


def assign_needs_cast(value, vtype, dtype, rc):
    """True when the conversion point writes ``CAST(value AS <dtype>)`` around the value (``write_action``)."""
    return write_action(value, vtype, dtype, rc) == "cast"


def assign_converts(value, vtype, dtype, rc):
    """True when the conversion point or a write rule changes the written value (``write_action``)."""
    return write_action(value, vtype, dtype, rc) != "native"


def later_literal(value, dtype, in_set):
    """A text literal that a later rule converts (``_later_rule``): any literal into a date or time column (L01, its
    column mark), a literal of VALUES or SET (not ``in_set``) into a number or bit column (M02, X15). A literal that
    V01 typed as another type (an Oracle time value is the text of its typed literal) is no text literal: the
    conversion CAST takes it."""
    if _paren_text(value) is None or kind(sql_type(_bare(value))) not in (None, "text"):
        return False
    column_kind = kind(dtype)
    return column_kind in ("date", "time") or (not in_set and column_kind in NUMBER_OR_BIT_KINDS)


def _source_rows(source):
    """The value rows of an INSERT source, one list per VALUES row or SELECT branch, in their order: VALUES, a row
    Tuple (MERGE INSERT), a SELECT, a UNION of SELECTs, each also in parentheses (``INSERT .. (SELECT ..)``).
    The walk keeps its own stack."""
    out = []
    stack = [source]
    while stack:
        node = unwrap_query(stack.pop())
        if isinstance(node, exp.Values):
            out.extend(row.expressions for row in node.expressions if isinstance(row, exp.Tuple))
        elif isinstance(node, exp.Tuple):
            out.append(node.expressions)
        elif isinstance(node, exp.Select):
            out.append([e.this if isinstance(e, exp.Alias) else e for e in node.expressions])
        elif isinstance(node, exp.SetOperation):
            stack.append(node.expression)
            stack.append(node.this)
    return out


def _insert_target_errors(insert, columns, info, rc):
    """R25 for an INSERT whose values the known table ``info`` cannot take by their positions: a listed name that the
    table does not have (Msg 207), and no list for a table with an Oracle virtual column, which SQL Server skips and
    Oracle counts."""
    target = insert.this
    if isinstance(target, (exp.Schema, exp.Tuple)) and target.expressions:
        unknown = next((c for c, column in zip(target.expressions, columns) if column is None), None)
        if unknown is not None:
            rc.refuse("R25", node=unknown, detail="the table %s has no column %s (Msg 207 on SQL Server, or the schema "
                                                  "document does not list it)" % (info.name, unknown.name))
        return
    virtual = next((column.name for column in columns if column is not None and column.virtual), None)
    if virtual is not None:
        rc.refuse("R25", node=insert, detail="INSERT without a column list into a table with the virtual column %s (SQL "
                                             "Server skips it, Oracle does not): list the columns" % virtual)


def _insert_groups(insert, info, rc):
    """[WriteGroup] of one INSERT (also the INSERT of a MERGE WHEN NOT MATCHED): the values of each column. A ``*``
    that is still in a row (``_expand_write_stars`` writes out every known one) is refused: its values cannot be
    matched to the columns."""
    columns = insert_columns(insert, info)
    if columns is None:
        return []
    if info is not None and not insert.args.get("default"):
        _insert_target_errors(insert, columns, info, rc)
    rows = _source_rows(insert.expression)
    star = next((v for row in rows for v in row if is_star(v)), None)
    if star is not None:
        rc.refuse("R25", node=star, detail="the columns of %s in the source of an INSERT are not known: SQL Server "
                  "converts each of its values to its target column (name the columns instead of *)"
                  % star.sql(dialect="tsql"))
    source = unwrap_query(insert.expression)
    from_values = isinstance(source, (exp.Values, exp.Tuple))
    by_column = collections.OrderedDict()
    for row in rows:
        for index, value in enumerate(row):
            if index < len(columns) and columns[index] is not None:
                by_column.setdefault(index, (columns[index], []))[1].append(value)
    return [WriteGroup(col, values, len(rows) > 1, from_values, not from_values)
            for col, values in by_column.values()]


WriteGroup = collections.namedtuple("WriteGroup", "column values several from_values from_query", defaults=(False,))


def cte_target_column(stmt, column, rc):
    """The catalogue column that the SET column ``column`` of an UPDATE through a CTE writes (M07 writes the base
    table: a CTE of one SELECT over one table, without GROUP BY, HAVING or DISTINCT; the item at the position of the
    name, by the CTE column list when it has one, else by the item's own name; an item that is a column of that
    table, or a * of it), or None. The scoped resolver (``tsql_typing._column_keys``) is its one caller,
    and every other reader takes the binding from ``rc.column``."""
    target, with_ = stmt.this, stmt.args.get("with_")
    if not isinstance(target, exp.Table) or target.args.get("db") or target.args.get("catalog") or with_ is None:
        return None
    cte = next((c for c in with_.expressions if (c.alias_or_name or "").lower() == target.name.lower()), None)
    body = cte.this if cte is not None else None
    if not isinstance(body, exp.Select) or body.args.get("joins") or any(
            body.args.get(key) is not None for key in ("group", "having", "distinct")):
        return None
    from_ = body.args.get("from_")
    base = from_.this if from_ is not None else None
    info = rc.table(base) if isinstance(base, exp.Table) and not base.args.get("joins") else None
    if info is None:
        return None
    name = column.name.lower()
    alias = cte.args.get("alias")
    listed = [c.name.lower() for c in alias.columns] if alias is not None and alias.columns else None
    items = list(body.expressions)
    if listed is not None:
        if any(is_star(i) for i in items) or len(listed) != len(items) or name not in listed:
            return None
        item = items[listed.index(name)]
    else:
        item = next((i for i in items if not is_star(i) and (i.alias_or_name or "").lower() == name), None)
        if item is None:
            return info.columns.get(name) if any(is_star(i) for i in items) else None
    inner = item.unalias()
    return info.columns.get(inner.name.lower()) if isinstance(inner, exp.Column) and not is_star(inner) else None


def write_values(stmt, rc):
    """The one list of the values that the write ``stmt`` assigns to columns: [WriteGroup(column,
    values, several, from_values)] for UPDATE SET, MERGE WHEN MATCHED UPDATE SET, INSERT VALUES (one row and many
    rows), INSERT .. SELECT (every branch of a UNION, a source in parentheses) and MERGE WHEN NOT MATCHED INSERT.
    ``several``: the column gets the union of several VALUES rows or SELECT branches; ``from_values``: VALUES rows;
    ``from_query``: the branches of INSERT .. query.
    ``assign_conversion`` (before P8), X06, X15 and the L01 write context (its ``tsql_write_column`` mark) read only
    this list. ``assign_coverage`` finds the assignment targets of the statement without this
    list and refuses a target that got no decision of the conversion point. The column of a SET
    item is the binding of the scoped resolver (``rc.column``: the target column, through a CTE the base column of
    its item), never a catalogue column found by its name here."""
    out = []
    if isinstance(stmt, exp.Update):
        for eq in stmt.expressions:
            if isinstance(eq, exp.EQ):
                out.append(WriteGroup(rc.column(eq.this), [eq.expression], False, False))
    elif isinstance(stmt, exp.Insert):
        out += _insert_groups(stmt, _table_info(stmt.this, rc), rc)
    elif isinstance(stmt, exp.Merge):
        info = _table_info(stmt.this, rc)
        whens = stmt.args.get("whens")
        for when in (whens.expressions if whens is not None else ()):
            then = when.args.get("then")
            if isinstance(then, exp.Update):
                for eq in then.expressions:
                    if isinstance(eq, exp.EQ) and isinstance(eq.this, exp.Column):
                        out.append(WriteGroup(rc.column(eq.this), [eq.expression], False, False))
            elif isinstance(then, exp.Insert):
                out += _insert_groups(then, info, rc)
    return [g for g in out if g.column is not None and all(v is not None for v in g.values)]


def assignments(stmt, rc):
    """[(ColumnInfo, value)] of ``write_values``, one pair per value."""
    return [(g.column, value) for g in write_values(stmt, rc) for value in g.values]


def _write_root(node, rc):
    """True for the statement of a write (an INSERT / UPDATE inside MERGE is handled with the MERGE)."""
    return node is rc.root and isinstance(node, (exp.Insert, exp.Update, exp.Merge))


def x06_into_int(node, rc):
    """X06: a decimal or float value written to an integer column truncates in SQL Server: ``TRUNC(value)``
    (money rounds on all three: no change). It decides each value of an int column (``settle_write``: the literal
    VALUES rows that the conversion point left to it)."""
    if not _write_root(node, rc):
        return None
    for info, value in assignments(node, rc):
        dtype = build_type(info.tsql) if info.tsql else None
        if dtype is None or dtype.this not in INT_TYPES or _skip_value(value) or made(value):
            continue
        settle_write(value, "X06", rc)
        if kind_of(value) in ("decimal", "float"):
            wrap_in_place(value, lambda v: own(fn("TRUNC", v), "X06", info.tsql, strict=True))
            rc.applied("X06")
    return None


INTO_TEXT_KINDS = ("int", "decimal", "money", "float", "bit", "date", "time", "uuid")


def _type_write_functions(value):
    """Type the clock functions, NEWID and DATEADD of a written value (deepest first: DATEADD(day, 1, GETDATE())).
    Only the nodes of those classes are typed (``sql_type`` of every node of the value was a walk of each
    subtree)."""
    for node in reversed(list(value.dfs())):
        if isinstance(node, WRITE_FUNCTION_CLASSES) and sql_type(node) is None:
            dtype = _write_function_type(node)
            if dtype is not None:
                set_type(node, dtype)


def _value_type(value, vtypes=None):
    """``sql_type`` of a written value, from ``vtypes`` ({id(value): type}) when the conversion point has it (each
    written value is typed once there)."""
    if vtypes is not None and id(value) in vtypes:
        return vtypes[id(value)]
    return sql_type(value)


def written_kind(value, vtypes=None):
    """``kind_of`` of a written value, with the type of a text literal that V01 or a rule typed: an Oracle time value
    is its text (Oracle has no TIME type; ``DECLARE @v time = '13:45:10'`` puts the typed literal '13:45:10'), so
    ``kind_of`` alone reads it as text and the time text of D23 never comes."""
    return _kind_from(value, _value_type(value, vtypes), True)


def typed_value(value, vtypes=None):
    """``value`` with its T-SQL type (``sql_type``) as the meta type, for the CAST that the conversion point puts
    around it: the CAST rules of P3 read the meta type (``rc.type_of``), and only the expression rules know the type
    of a derived column (SQLGlot types ``s.v`` of ``(SELECT '13:45:10' AS v)`` as VARCHAR on Oracle, where the source
    is a time value), a CASE or a scalar subquery. A literal keeps its own type rules (M02, L01)."""
    if isinstance(value, (exp.Literal, exp.National, exp.Null, exp.Var)) or value.meta_get("tsql_type"):
        return value
    dtype = _value_type(value, vtypes)
    if dtype is not None:
        set_type(value, dtype.copy())
    return value


def _no_union_part(value):
    """A value without a type of its own, which takes no part in the union type of several rows or branches: NULL,
    DEFAULT, an untyped Var (a typed literal that V01 or a rule made has its type). ``CAST(NULL AS t)`` has the type t
    and takes part in it, as on SQL Server."""
    return sql_type(value) is None if isinstance(value, exp.Var) else _bare_null_value(value)


def _into_text_skip(value):
    """A value that needs no cast to the column type when it stands alone: ``_no_union_part`` and a typed NULL."""
    return _no_union_part(value) or null_constant(value)


def _written_values(group):
    """The values of the write group ``group`` that its conversion reads: beside another row or branch a typed NULL is
    one of them (it takes part in the union type, and the targets need one type in every row)."""
    values = [v for v in group.values if not (_no_union_part if group.several else _into_text_skip)(v)]
    return [] if all(null_constant(v) for v in values) else values


def _group_union(group, values, vtypes):
    """The union type of the rows or branches of the write group ``group`` (``values``: ``_written_values``):
    for a set-operation source the root type of the column from the one owner of the set-operation
    types, for the rows of a VALUES list their union (``values_type``: SQL Server types the rows of a VALUES list at
    once, an integer literal as int)."""
    if group.from_query and values:
        found = _setop_column_type(values[0])
        if found is not None:
            return found[0]
        return _precedence_type(values, written=True, vtypes=vtypes)
    return values_type(values, written=True, vtypes=vtypes)


def _setop_column_type(value):
    """(root type,) of the column of the set-operation source of an INSERT that ``value`` is a select-list item of
    (``set_operation_types`` of that column only), or None when ``value`` is no item of such a source."""
    item = value.parent if isinstance(value.parent, exp.Alias) else value
    select = item.parent
    if not isinstance(select, exp.Select):
        return None
    index = next((i for i, e in enumerate(select.expressions) if e is item), None)
    insert = select.find_ancestor(exp.Insert)
    query = _query_source(insert) if insert is not None else None
    if index is None or not isinstance(query, exp.SetOperation):
        return None
    typed = set_operation_types(query, written=True, prepare=_type_write_functions, skip=_no_union_part,
                                columns=[index], inner=False)
    if typed.rows is None or index >= len(typed.types):
        return None
    return (typed.types[index],)


def _edge_cast(value, union):
    """``CAST(value AS <union type>)`` of a set-operation operand or a VALUES row that the conversion point writes,
    typed and marked ``tsql_cast_src`` "edge": the conversion owner lowers it (``lower_cast``) and the cast check of
    the final tree covers it (``final_cast_check``)."""
    return _marked_cast(value, union, "edge")


def _marked_cast(value, dtype, source):
    value = exp.Null() if null_constant(value) else value
    cast = set_type(exp.Cast(this=value, to=dtype.copy()), dtype.copy())
    cast.meta["tsql_cast_src"] = source
    return cast


def _assign_cast(value, dtype, union=None, vtypes=None):
    value = typed_value(value, vtypes)
    if union is not None and not _same_type(sql_type(value), union):
        value = _edge_cast(value, union)
    return _marked_cast(value, dtype, "assign")


def _convert_written(value, build, how, column):
    _decide(wrap_in_place(value, build), how, column)
    _decide(value, how, column)


def _into_text(group, dtype, rc, vtypes=None):
    """X09 (an implicit conversion): a number, money, bit, date, time or uniqueidentifier value written into a text
    column gets the SQL Server text of its type, as ``CAST(value AS <column type>)`` does (measured on SQL Server
    2022: 0.50 is '0.50', money 1234.5678 is '1234.57', datetime 'Jan 31 2024 10:00AM', 100 into varchar(2) '*', 2.5
    into varchar(2) Msg 8115); the targets store their own text (Oracle '.5', PostgreSQL 'true'). Several VALUES rows
    or SELECT branches (also literals in a UNION) first get their union type (data type precedence: VALUES
    (1.5), (2) is decimal(2,1)), then the column type: ``CAST(CAST(v AS <union type>) AS <column type>)``; literal
    VALUES rows stay with M02, which types the column over the rows. True when a value changed. The two casts are
    marked ``tsql_cast_src`` "edge" and "assign": the conversion owner lowers
    them and ``final_cast_check`` covers them."""
    values = _written_values(group)
    kinds = {id(v): written_kind(v, vtypes) for v in values}
    texts = [v for v in values if kinds[id(v)] == "text" and not made(v)
             and assign_needs_cast(v, _value_type(v, vtypes), dtype, rc)]
    if not texts and not any(kinds[id(v)] in INTO_TEXT_KINDS and not made(v) for v in values):
        return False
    union = None
    if group.several:
        if group.from_values and all(_plain_literal(v) for v in values):
            return False
        union = _group_union(group, values, vtypes)
        if union is None:
            rc.refuse("R25", node=values[0], detail="the rows of column %s have values of different types; SQL "
                      "Server converts their union type to text (CAST each value to one type)" % group.column.name)
            return False
        if kind(union) == "text":
            return _text_into_text(group, texts, union, dtype, rc, vtypes)
        if kind(union) not in INTO_TEXT_KINDS:
            return False
    elif texts:
        return _text_into_text(group, texts, None, dtype, rc, vtypes)
    for value in values:
        if made(value) or (union is None and kinds[id(value)] not in INTO_TEXT_KINDS):
            continue
        _convert_written(value, lambda v: _assign_cast(v, dtype, union, vtypes), "cast", group.column)
    return True


BLANK_CUT_NODES = 32


def _needs_blank_cut(value, vtype, dtype, rc):
    """True when Oracle can get more characters from ``value`` than the text column ``dtype`` holds and the last ones
    can be blanks. SQL Server drops the blanks over the length of the column and raises Msg 2628 for any other
    character there; Oracle raises ORA-12899 for the blanks too. The form of ``_blank_cut`` names the value three
    times, so a random value, a subquery and an expression of more than ``BLANK_CUT_NODES`` nodes keep the ORA-12899,
    and so does a CLOB. A char(n) value is ``tsql_text._oracle_char_assigned``'s."""
    length = text_length(dtype)
    if not rc.oracle or not isinstance(length, int) or kind(vtype) != "text" or made(value) or null_constant(value):
        return False
    text = _paren_text(value)
    if text is not None:
        return len(text) > length and not text[length:].strip(" ")
    width = text_length(vtype)
    if vtype.this in (T.CHAR, T.NCHAR) or not isinstance(width, int) or width <= length or is_clob(unparen(value), rc):
        return False
    nodes = list(itertools.islice(value.walk(), BLANK_CUT_NODES + 1))
    return len(nodes) <= BLANK_CUT_NODES and not any(isinstance(n, exp.Query) for n in nodes) \
        and not any(volatile_counts(value, rc))


def _blank_cut(value, vtype, dtype):
    """``value`` without its blanks over the length of the text column ``dtype`` (``_needs_blank_cut``)."""
    text, length = _paren_text(value), text_length(dtype)
    if text is not None:
        cut = unparen(value).copy()
        cut.set("this", text[:length])
        return set_type(cut, vtype.copy())
    rest = fn("RTRIM", fn("SUBSTR", value.copy(), num(length + 1)))
    return own(case([(is_null(rest), fn("SUBSTR", value.copy(), num(1), num(length)))], value.copy()), "X09",
               dtype.sql(dialect="tsql"), strict=True)


def _cut_blanks(group, dtype, rc, vtypes):
    """``_blank_cut`` for each value of a text column that no conversion took, when every row or branch is a text (a
    number beside a text converts the text). True when a value changed."""
    values = _written_values(group)
    if not rc.oracle or any(written_kind(v, vtypes) != "text" for v in values if v.parent is not None):
        return False
    changed = False
    for value in values:
        vtype = vtypes[id(value)]
        if value.meta_get("tsql_assign") is None and _needs_blank_cut(value, vtype, dtype, rc):
            _decide(value.replace(_blank_cut(value, vtype, dtype)), "cast", group.column)
            changed = True
    return changed


def _text_into_text(group, texts, union, dtype, rc, vtypes):
    """A text value whose assignment to the text column ``dtype`` the conversion table does not keep native. One value, or
    rows whose union type is char(m):
    ``CAST(v AS <column type>)`` of the conversion point (after the cast to the char union type), which X09 lowers to
    the padded text. Rows whose union type is another text type: the cast to that union type, as SQL Server converts
    each row before the set operation (X11 pads its char argument), and the union type needs no conversion."""
    edge = union is not None and union.this not in (T.CHAR, T.NCHAR)
    changed = False
    for value in texts:
        if edge:
            if _same_type(_value_type(value, vtypes), union):
                continue
            _convert_written(value, lambda v: _edge_cast(typed_value(v, vtypes), union), "union", group.column)
        else:
            _convert_written(value, lambda v: _assign_cast(v, dtype, union, vtypes), "cast", group.column)
        changed = True
    return changed


def _cte_write_target(root):
    """The INSERT or MERGE target of ``root`` that is the name of a CTE of the statement, or None."""
    targets = []
    if isinstance(root, exp.Insert):
        targets.append(root.this.this if isinstance(root.this, exp.Schema) else root.this)
    elif isinstance(root, exp.Merge):
        targets.append(root.this)
    names = _cte_names(root)
    for target in targets:
        if isinstance(target, exp.Table) and not target.args.get("db") and not target.args.get("catalog") \
                and target.name.lower() in names:
            return target
    return None


def _cte_names(root):
    with_ = root.args.get("with_")
    return {(cte.alias_or_name or "").lower(): cte for cte in with_.expressions} if with_ is not None else {}


CTE_FROM_DETAIL = "UPDATE/DELETE through a CTE with a FROM clause"
CTE_FORM_DETAIL = "the CTE of an UPDATE/DELETE must be one SELECT over one table"


def written_cte(root):
    """(CTE, base table, None) of an UPDATE or DELETE whose target is a CTE that M07 can write through, (None, None,
    the reason of the refusal) for another CTE, or None when the target is no CTE. ``assign_conversion`` asks before it
    looks for the columns of the SET items, which only the base table gives."""
    target, listed = root.this, False
    if isinstance(root, exp.Delete) and root.args.get("tables"):
        target, listed = root.args["tables"][0], isinstance(root.this, exp.Expr)
    ctes = _cte_names(root)
    if not isinstance(target, exp.Table) or target.args.get("db") or target.args.get("catalog") \
            or target.name.lower() not in ctes:
        return None
    if listed or isinstance(root.args.get("from_"), exp.Expr):
        return None, None, CTE_FROM_DETAIL
    cte = ctes[target.name.lower()]
    body, alias = cte.this, cte.args.get("alias")
    from_ = body.args.get("from_")
    base = from_.this if isinstance(from_, exp.From) else None
    reads = {t.name.lower() for t in body.find_all(exp.Table) if not t.args.get("db") and not t.args.get("catalog")}
    if not isinstance(body, exp.Select) or alias is not None and alias.columns \
            or root.args["with_"].args.get("recursive") or not isinstance(base, exp.Table) \
            or base.args.get("joins") or any(body.args.get(key) for key in ("joins", "group", "having", "distinct")) \
            or any(a.find_ancestor(exp.Window) is None for a in body.find_all(exp.AggFunc)) \
            or base.name.lower() in ctes or reads & set(ctes):
        return None, None, CTE_FORM_DETAIL
    return cte, base, None


def _query_source(insert):
    """The query of ``INSERT .. query`` without its unaliased parentheses, or None (VALUES, EXEC, DEFAULT)."""
    source = unwrap_query(insert.expression)
    return source if isinstance(source, (exp.Select, exp.SetOperation)) else None


def _merges_or_limits(query):
    """(dedup, limited, orders) of a query: a UNION without ALL, an INTERSECT, an EXCEPT or a DISTINCT anywhere in its
    set operation tree (SQL Server compares the values of the union type there); a TOP, OFFSET or FETCH on it or on a
    branch; [(ORDER BY, its first SELECT)] of the query and of each branch in parentheses (SQL Server orders, and
    picks with TOP, by those values)."""
    dedup = limited = False
    orders, stack = [], [query]
    while stack:
        node = stack.pop()
        if isinstance(node, exp.Subquery) and not node.alias:
            stack.append(node.this)
            continue
        if any(node.args.get(k) is not None for k in ("limit", "offset", "fetch")):
            limited = True
        if node.args.get("order") is not None:
            first = _branches(node, False)
            if first:
                orders.append((node.args["order"], first[0]))
        if isinstance(node, exp.SetOperation):
            dedup = dedup or isinstance(node, (exp.Intersect, exp.Except)) or bool(node.args.get("distinct"))
            stack += [node.this, node.expression]
        elif isinstance(node, exp.Select) and node.args.get("distinct") is not None:
            dedup = True
    return dedup, limited, orders


def _may_convert(value, dtype, rc, vtypes=None):
    """True when the conversion point or a write rule of P9 (X06, X15, L01) changes ``value`` written into a
    column of the T-SQL type ``dtype`` (a superset: a source boundary that converts nothing changes no result). A
    value that a rule made before the conversion point is left by every conversion function. ``vtypes``: the types of
    the values (each value is typed once). The conversion table decides
    (``assign_converts``: its "assign" entry is not ``RECIPE_NATIVE``); this function holds no type pair. A text that
    Oracle stores without its last blanks (``_needs_blank_cut``) changes too."""
    if _no_union_part(value) or made(value):
        return False
    vtype = _value_type(value, vtypes)
    return vtype is not None and (assign_converts(value, vtype, dtype, rc)
                                  or _needs_blank_cut(value, vtype, dtype, rc))


def _order_position(expr, first, names):
    """The 0-based select-list position that an ORDER BY item names (an ordinal, the name of an item, or the item
    itself), or None."""
    ordinal = int_value(expr) if isinstance(expr, exp.Literal) else None
    if ordinal is not None:
        return ordinal - 1 if 1 <= ordinal <= len(first.expressions) else None
    if isinstance(expr, exp.Column) and not expr.table:
        for index, name in enumerate(names):
            if name and name == expr.name.lower():
                return index
    text = expr.sql(dialect="tsql")
    for index, item in enumerate(first.expressions):
        if item.unalias().sql(dialect="tsql") == text:
            return index
    return None


def _expand_write_stars(insert, rc):
    """``*`` / ``t.*`` in a row of ``INSERT .. query`` (every branch, also in parentheses) is
    written out from the catalogue, the derived table, the CTE or the VALUES list that it reads, before the values
    are matched to the target columns: each value then gets the conversion of its own column (SET DATEFORMAT dmy;
    INSERT t(i, d) SELECT s.*, '2030-05-01' FROM s writes 2030-01-05 into the datetime d). A ``*`` whose columns are
    unknown is refused (R25): its values cannot be matched to the columns. The references are numbered like the
    user's names (the rename pass writes them in the spelling of their source). V5: PostgreSQL
    keeps a VALUES list and its column list as written (``AS v("Price")``), so a reference to a VALUES column has no
    qualifier when one source of the select shows that name (it binds there as in SQL Server, and
    ``tsql_names.Names`` spells it as the list does); a name that two sources show keeps its qualifier,
    which the rename pass spells as the list does. True when a row changed."""
    query = _query_source(insert)
    branches = _branches(query, False) if query is not None else None
    changed = False
    for select in branches or ():
        if not any(is_star(i) for i in select.expressions):
            continue
        several = len(_select_sources(select)) > 1
        shown = None
        if rc.postgres and several:
            every = _star_sources(exp.Star(), select, rc)
            shown = collections.Counter(n.lower() for _, n, _, _, _ in every) if every is not None else None
        items = []
        for item in select.expressions:
            if not is_star(item):
                items.append(item)
                continue
            columns = _star_sources(item, select, rc)
            if columns is None:
                rc.refuse("R25", node=item, detail="the columns of %s in the source of an INSERT are not known: SQL "
                          "Server converts each of its values to its target column (name the columns instead of *)"
                          % item.sql(dialect="tsql"))
            for qualifier, name, dtype, key, source in columns:
                qualified = several or isinstance(item, exp.Column)
                if qualified and rc.postgres and isinstance(source, exp.Values) and (
                        not several or (shown is not None and shown[name.lower()] == 1)):
                    qualified = False
                ref = exp.column(name, table=qualifier if qualified else None)
                for node in ref.walk():
                    number = rc.data.get("nid")
                    node.meta["nid"] = number or -1
                    if number:
                        rc.data["nid"] = number + 1
                if key:
                    ref.meta["tsql_col"] = key
                if dtype is not None:
                    ref.type = dtype.copy()
                items.append(ref)
        select.set("expressions", items)
        changed = True
    return changed


BOUNDARY = "wb_"


def _union_cast_needed(value, vtype, union):
    """True when a row or branch value gets ``CAST(v AS <union type>)`` before the
    set operation or the multi-row write, as SQL Server converts it: a value of another family, or ``union_lossy``."""
    if union is None or _no_union_part(value):
        return False
    return _kind_from(value, vtype, True) != kind(union) or union_lossy(vtype, union)


def _packed(column, rc):
    """True for a PostgreSQL column that O03 packs into Odoo jsonb (``jsonb_kind``: a translated, company or
    json field), a conversion of every value written into it."""
    return rc.postgres and column is not None and getattr(column, "jsonb_kind", None) is not None


def _values_sequence_check(insert, values, rc):
    """R25 for a column of the rows of ``INSERT .. VALUES`` whose union type depends on the declared
    type of a sequence (``sequence_union_problem``). The clock functions, NEWID and NEXT VALUE FOR of the rows are
    typed first (``_type_write_functions``)."""
    rows = [r.expressions for r in values.expressions if isinstance(r, exp.Tuple)]
    if len(rows) < 2 or values.find(exp.NextValueFor) is None:
        return
    columns = insert_columns(insert, _table_info(insert.this, rc)) or []
    for row in rows:
        for value in row:
            _type_write_functions(value)
    for index in range(max(len(row) for row in rows)):
        column = [row[index] for row in rows if index < len(row)]
        if _sequence_in([column]) is None:
            continue
        found = sequence_union_problem(column, {id(v): sql_type(v) for v in column})
        if found is not None:
            name = _sequence_name(found)
            target = columns[index].name if index < len(columns) and columns[index] is not None else index + 1
            rc.refuse("R25", node=found, detail=SEQUENCE_UNION_DETAIL % (name, target, name))


def _write_boundary(insert, rc):
    """A source query whose rows SQL Server merges or orders by their source values (a UNION
    without ALL, INTERSECT, EXCEPT, DISTINCT, or an ORDER BY, with or without TOP / OFFSET / FETCH, of a value that the
    write converts) gets a boundary: ``SELECT wb_.w1_, .. FROM (<query>) AS wb_ (w1_, ..)``. SQL Server converts the
    values to the column types on assignment, after the query, so the conversion point then converts the wb_ columns
    and the query compares the source values: ``SELECT 10 UNION SELECT 20`` into varchar(1) is two rows of '*' (the
    targets merged the two '*' texts into one row). Each wb_ column has the T-SQL type of its values. The branches
    keep the cast to the union type that SQL Server
    makes before the set operation. A TOP whose ORDER BY
    names no converted value keeps the conversion of each value. An ORDER BY without TOP moves to the outer select (the
    order of the rows of an identity column). A position that is NULL in every row is a bare NULL in the outer
    select. True when the source changed.

    The rows and union types come from ``set_operation_types``, and a source whose set-operation edges SQL Server
    converts apart or that holds NEXT VALUE FOR in a set operation is refused here, at the conversion point, before
    any value gets the cast to the union type; multi-row VALUES rows
    whose union type depends on the declared type of a sequence are refused too (``sequence_union_problem``). A
    column that O03 packs into Odoo jsonb (PostgreSQL) counts as a converted column, so a source that merges or orders its
    rows by that value gets the boundary, T03 to T05 work on the text inside it, and O03 packs only the wb_ column of
    the completed source."""
    source = unwrap_query(insert.expression)
    if isinstance(source, exp.Values):
        _values_sequence_check(insert, source, rc)
        return False
    query = _query_source(insert)
    if query is None:
        return False
    typed = set_operation_types(query, written=True, prepare=_type_write_functions, skip=_no_union_part)
    if typed.rows is None:
        return False
    check_set_operation(typed, rc, written=True, skip=_no_union_part)
    rows, vtypes = typed.rows, typed.vtypes
    first = typed.leaves[0][0]
    width = len(rows[0])
    columns = insert_columns(insert, _table_info(insert.this, rc)) or []
    if width > len(columns):
        return False
    dtypes = [build_type(c.tsql) if c is not None and c.tsql else None for c in columns[:width]]
    nulls = [all(null_constant(row[i]) for row in rows) for i in range(width)]
    converts = [d is not None and not nulls[i] and any(_may_convert(row[i], d, rc, vtypes) for row in rows)
                for i, d in enumerate(dtypes)]
    converts = [c or _packed(columns[i], rc) for i, c in enumerate(converts)]
    if not any(converts):
        return False
    dedup, limited, orders = _merges_or_limits(query)
    ordered = set()
    for order_by, first in orders:
        names = [(item.alias_or_name or "").lower() if not is_star(item) else "" for item in first.expressions]
        ordered.update(p for p in (_order_position(o.this, first, names) for o in order_by.expressions)
                       if p is not None and p < width)
    if not dedup and not any(converts[p] for p in ordered):
        return False
    unions = typed.types
    for i in range(width):
        values = [row[i] for row in rows if not _no_union_part(row[i])]
        if len(rows) == 1 or not values:
            continue
        union = unions[i]
        if union is None:
            if converts[i]:
                rc.refuse("R25", node=values[0], detail="the rows of column %s have values of different types; SQL "
                          "Server converts their union type (CAST each value to one type)" % columns[i].name)
            continue
        for value in values:
            if _union_cast_needed(value, vtypes[id(value)], union):
                wrap_in_place(value, lambda v, union=union: _edge_cast(typed_value(v, vtypes), union))
    labels = ["w%d_" % (i + 1) for i in range(width)]

    def outer_column(i):
        column = exp.column(labels[i], table=BOUNDARY)
        return set_type(column, unions[i].copy()) if unions[i] is not None else column
    outer = exp.Select(expressions=[exp.Null() if nulls[i] else outer_column(i) for i in range(width)])
    order = query.args.get("order")
    names = [(item.alias_or_name or "").lower() if not is_star(item) else "" for item in first.expressions]
    positions = [_order_position(o.this, first, names) for o in (order.expressions if order else ())]
    if order is not None and not limited and all(p is not None and p < width for p in positions):
        query.set("order", None)
        moved = [exp.Ordered(this=outer_column(p), desc=o.args.get("desc"), nulls_first=o.args.get("nulls_first"))
                 for o, p in zip(order.expressions, positions)]
        for ordered in moved:
            ordered.meta["tsql_boundary_order"] = True
        outer.set("order", exp.Order(expressions=moved))
    holder = exp.Null()
    insert.expression.replace(holder)
    view = exp.Subquery(this=query, alias=exp.TableAlias(this=exp.to_identifier(BOUNDARY),
                                                         columns=[exp.to_identifier(label) for label in labels]))
    outer.set("from_", exp.From(this=view))
    holder.replace(outer)
    return True


RAW_UUID_DETAIL = ("a uniqueidentifier that Oracle holds in RAW(16) %s: the schema does not give the order of its bytes, "
                   "so the 36 characters of SQL Server are not known (write the statement in the target SQL)")


def _raw_column(column):
    return "RAW" in (getattr(column, "target_type", None) or "").upper()


def _raw_uuid_column(column):
    return _raw_column(column) and bool(column.tsql) and kind(build_type(column.tsql)) == "uuid"


def holds_raw_uuid(root, rc):
    """True for an Oracle statement that names a table with a uniqueidentifier column of RAW(16)."""
    infos = [rc.table(table) for table in root.find_all(exp.Table)] if rc.oracle else ()
    return any(_raw_uuid_column(column) for info in infos if info is not None for column in info.columns.values())


def _uuid_parts(node, rc):
    """The values that the value of ``node`` is one of (``result_values``, the values of CHOOSE, the value of
    NULLIF, LAG, LEAD, FIRST_VALUE, LAST_VALUE, of a window and of a scalar subquery), or None for another
    expression."""
    results = result_values(node)
    if results:
        return results
    if is_choose(node):
        return node.expressions[1:]
    if isinstance(node, (exp.Lag, exp.Lead)):
        return [node.this, node.args.get("default")]
    if isinstance(node, (exp.Nullif, exp.FirstValue, exp.LastValue, exp.Window, exp.IgnoreNulls, exp.RespectNulls,
                         exp.Any, exp.All, exp.Alias)):
        return [node.this]
    if isinstance(node, (exp.Subquery, exp.Select, exp.SetOperation)):
        return [outputs[0] for outputs in (shown_outputs(b, rc) for b in _branches(unwrap_query(node), False) or ())
                if outputs]
    return None


StarColumn = collections.namedtuple("StarColumn", "relation name")


def shown_outputs(select, rc):
    out = []
    for item in select.expressions:
        if not is_star(item):
            out.append(item)
            continue
        columns = _star_sources(item, select, rc)
        if columns is None:
            break
        out.extend(StarColumn(relation, name.lower()) for _, name, _, _, relation in columns)
    return out


def _output_label(output):
    return output.name if isinstance(output, StarColumn) else (output.alias_or_name or "").lower()


def _binding_values(binding, rc):
    if binding.kind == "values":
        rows = [row.expressions for row in binding.source.expressions if isinstance(row, exp.Tuple)]
    elif binding.kind == "derived":
        rows = [shown_outputs(leaf, rc) for leaf in tsql_binding.set_leaves(binding.source)
                if isinstance(leaf, exp.Select)]
    else:
        rows = []
    names = list(binding.columns) or [_output_label(output) for output in rows[0]] if rows else []
    if binding.name not in names:
        return []
    place = names.index(binding.name)
    return [row[place] for row in rows if place < len(row)]


def _column_origin(column, rc):
    """The binding of ``column`` at the relation that gives it, also behind the ``*`` of a derived table, or None."""
    binding = tsql_binding.binding_of(column, rc)
    origin = binding.origin if binding is not None else None
    if origin is not None and origin.kind == "derived" and origin.index is None:
        inner = tsql_binding.through_star(origin, rc)
        origin = inner.origin if inner is not None else None
    return origin


def derived_items(column, rc):
    """The select items of a derived table, a CTE or a VALUES list that ``column`` reads, none for a catalogue column
    and for an unknown one."""
    origin = _column_origin(column, rc)
    return () if origin is None or origin.kind == "catalogue" else _source_output_items(origin) or ()


def _output_origin(column, rc):
    binding = tsql_binding.output(column.relation, column.name, rc) if isinstance(column, StarColumn) \
        else tsql_binding.binding_of(column, rc)
    return binding.origin if isinstance(binding, tsql_binding.Binding) else None


def uuid_storages(node, rc):
    """Where Oracle holds the value of ``node`` (or of the ``StarColumn``): {"raw"} for a uniqueidentifier of a RAW(16)
    column, also through a derived table, a CTE, a ``*`` and the expressions of ``_uuid_parts``, {"text"} for another
    value, both when the branches differ, nothing for NULL and for an unknown column. An output of a derived source is
    read one time, however many branches name it."""
    found, seen, pending = set(), set(), [node]
    while pending:
        value = unparen(pending.pop())
        if value is None or isinstance(value, exp.Null) or null_constant(value):
            continue
        if not isinstance(value, (exp.Column, StarColumn)) or is_star(value):
            parts = _uuid_parts(value, rc)
            if parts is None:
                found.add("text")
            else:
                pending.extend(parts)
            continue
        origin = _output_origin(value, rc)
        if origin is None:
            continue
        if origin.kind == "catalogue":
            info = rc.schema.side.get(origin.key)
            found.add("raw" if info is not None and _raw_uuid_column(info) else "text")
            continue
        key = (id(origin.source), origin.columns, origin.name)
        if key not in seen:
            seen.add(key)
            pending.extend(_binding_values(origin, rc))
    return found


def _raw_uuid_write(value, column, dtype, rc):
    """R25 for a uniqueidentifier that the write would move between RAW(16) and text on Oracle (a hyphenated text is
    no hex text there, and a RAW value becomes 32 digits without hyphens). NEWID() and a RAW value go into a RAW
    column, and nothing else. True when it is refused."""
    if _into_text_skip(value) or made(value):
        return False
    storages = uuid_storages(value, rc)
    into_raw = _raw_column(column) and kind(dtype) == "uuid"
    if storages == {"raw"} if into_raw else "raw" not in storages:
        return False
    if into_raw and isinstance(unparen(value), exp.Uuid):
        return False
    rc.refuse("R25", node=value, detail=RAW_UUID_DETAIL % (
        "gets a value of another form in column %s" % column.name if into_raw else
        "is written into column %s of another form" % column.name))
    return True


def _unknown_written_type(value, column, vtype, rc):
    """R25 for a written value of an unknown type (``_unknown_source``: the call of a function without a type rule, a
    column without a known source): SQL Server converts the value from its own type (a decimal 2.70 is 2 in an int
    column), the target from another one. True when it is refused."""
    if vtype is not None or _into_text_skip(value) or _skip_value(value) or made(value) \
            or not _unknown_source(value, rc):
        return False
    rc.refuse("R25", node=value, detail="the type of %s, which SQL Server converts to %s (column %s), is not known here "
              "(write the statement in the target SQL)" % (value.sql(dialect="tsql")[:60], column.tsql, column.name))
    return True


def _typed_nulls(insert, rc):
    """PostgreSQL: a position of an INSERT source that is NULL in every row of a set operation or of a DISTINCT
    select gets ``CAST(NULL AS <column type>)``. True when a value changed."""
    query = _query_source(insert)
    if not rc.postgres or query is None:
        return False
    dedup = _merges_or_limits(query)[0]
    if not isinstance(query, exp.SetOperation) and not dedup:
        return False
    branches = _branches(query, False)
    if not branches or any(any(is_star(i) for i in b.expressions) for b in branches):
        return False
    columns = insert_columns(insert, _table_info(insert.this, rc)) or []
    changed = False
    for index, column in enumerate(columns):
        values = [b.expressions[index].unalias() if index < len(b.expressions) else None for b in branches]
        if column is None or not column.tsql or not values or not all(isinstance(v, exp.Null) for v in values):
            continue
        for value in values:
            dtype = build_type(column.tsql)
            value.replace(set_type(exp.Cast(this=exp.Null(), to=dtype.copy()), dtype.copy()))
        changed = True
    return changed


def _type_null_subqueries(group, rc):
    """PostgreSQL: ``(SELECT NULL)`` written into a number, a bit, a datetime or a smalldatetime column (the types that
    take the int NULL of SQL Server) gets the NULL of the column type: the output of a subquery without a type is a text
    there. Beside a text without a date it is the int NULL itself, which the text converts to. True when a value
    changed."""
    dtype = build_type(group.column.tsql) if rc.postgres and group.column.tsql else None
    if dtype is None or kind(dtype) not in NUMBER_KINDS + ("bit",) and dtype.this not in (T.DATETIME, T.SMALLDATETIME):
        return False
    outputs = {id(value): tsql_edges.subquery_output(value) for value in group.values
               if isinstance(unparen(value), exp.Subquery)}
    nulls = {key: output for key, output in outputs.items() if output is not None and is_untyped_null(output)}
    others = {written_kind(value) for value in group.values if id(value) not in nulls} if nulls else ()
    beside_text = "text" in others and "date" not in others
    for output in nulls.values():
        if kind(dtype) == "date" and not beside_text:
            output.replace(_typed_null(*_target_kind(dtype), rc))
        else:
            output.replace(typed_null(rc, "int" if beside_text else group.column.tsql))
    return bool(nulls)


def assign_conversion(root, rc):
    """The one conversion point of written values, before the rule walks (P8): every value of
    ``write_values`` gets the mark ``tsql_write_column`` (its catalogue column: the L01 write context reads it), the
    type of its clock functions, NEWID and DATEADD, and a value written into a text column the T-SQL
    ``CAST(value AS <column type>)`` of X09 (``_into_text``), which the CAST rules of P2 (X09, X10, X16, X24) and P3
    translate. X06 (int columns) and X15 (bit columns) read the same list at the end of the walk. An INSERT or a
    MERGE into a CTE writes the base table of the CTE in SQL Server, the targets would write a table of that name:
    R25."""
    if not rc.write or not isinstance(root, (exp.Insert, exp.Update, exp.Merge)):
        return False
    rc.data["write_volatile"] = volatile_counts(root)
    target = _cte_write_target(root)
    if target is not None:
        rc.refuse("R25", node=target, detail="INSERT or MERGE into the CTE %s: SQL Server writes the base table of "
                  "the CTE (write the base table itself)" % target.name)
        return False
    through = written_cte(root) if isinstance(root, exp.Update) else None
    if through is not None and through[2] is not None:
        rc.refuse("R25", node=root, detail=through[2])
        return False
    changed = isinstance(root, exp.Insert) and _expand_write_stars(root, rc)
    changed = (isinstance(root, exp.Insert) and _write_boundary(root, rc)) or changed
    changed = (isinstance(root, exp.Insert) and _typed_nulls(root, rc)) or changed
    raw_uuid = holds_raw_uuid(root, rc)
    for group in write_values(root, rc):
        changed = _type_null_subqueries(group, rc) or changed
        for value in group.values:
            value.meta["tsql_write_column"] = group.column
            _type_write_functions(value)
        dtype = build_type(group.column.tsql) if group.column.tsql else None
        if dtype is None:
            for value in group.values:
                _decide(value, "untyped", group.column)
            continue
        vtypes = {id(value): sql_type(value) for value in group.values}
        for value in group.values:
            vtype = vtypes[id(value)]
            _unknown_written_type(value, group.column, vtype, rc)
            if raw_uuid:
                _raw_uuid_write(value, group.column, dtype, rc)
            if vtype is not None and _type_clash(kind(vtype), dtype):
                rc.refuse("R25", node=value, detail="SQL Server raises Msg 206 (operand type clash): %s is "
                          "incompatible with %s (column %s)" % (vtype.sql(dialect="tsql"), group.column.tsql,
                                                                group.column.name))
            refuse_money_decimals(value, group.column, rc)
        if dtype.this in TEXT_TYPES:
            converted = _into_text(group, dtype, rc, vtypes)
            if _cut_blanks(group, dtype, rc, vtypes) or converted:
                changed = True
                rc.applied("X09")
        elif dtype.this == T.UUID:
            changed = _into_uuid(group, rc, vtypes) or changed
        elif _into_typed(group, dtype, rc, vtypes):
            changed = True
        for value in group.values:
            if value.meta_get("tsql_assign") is not None or value.parent is None:
                continue
            if _into_text_skip(value) or _skip_value(value):
                _decide(value, "skip", group.column)
            elif not _may_convert(value, dtype, rc, vtypes):
                _decide(value, "kept", group.column)
            else:
                rule = _later_rule(group, value, dtype)
                if rule is not None:
                    _pending(value, rule, group.column, rc)
    return changed


DefaultColumn = collections.namedtuple("DefaultColumn", "name tsql target_type")
DEFAULT_FAULTS = {"overflow": "Msg 8115", "zero": "Msg 8134", "invalid": "Msg 3623"}


def _default_values(root, rc):
    """The DEFAULT values of a CREATE TABLE or ALTER TABLE statement with the column that each one fills: (value,
    column, T-SQL type or None). A column definition names its type; ``ADD CONSTRAINT .. DEFAULT v FOR c`` (an
    ALTER COLUMN .. SET DEFAULT of the parser) takes the type of the catalogue column. A computed column has no
    DEFAULT."""
    if not isinstance(root, (exp.Create, exp.Alter)):
        return []
    out = []
    for coldef in root.find_all(exp.ColumnDef):
        constraints = list(coldef.args.get("constraints") or ())
        if any(isinstance(c.kind, exp.ComputedColumnConstraint) for c in constraints):
            continue
        dtype = coldef.args.get("kind") if isinstance(coldef.args.get("kind"), exp.DataType) else None
        column = DefaultColumn(coldef.name, dtype.sql(dialect="tsql") if dtype is not None else None, None)
        for constraint in constraints:
            if isinstance(constraint.kind, exp.DefaultColumnConstraint) and \
                    isinstance(constraint.kind.this, exp.Expression):
                out.append((constraint.kind.this, column, dtype))
    if isinstance(root, exp.Alter):
        info = table_info(rc, root.this)
        for action in root.args.get("actions") or ():
            default = action.args.get("default") if isinstance(action, exp.AlterColumn) else None
            if not isinstance(default, exp.Expression) or action.args.get("dtype") is not None:
                continue
            col = info.columns.get(action.name.lower()) if info is not None else None
            dtype = build_type(col.tsql) if col is not None and col.tsql else None
            out.append((default, col or DefaultColumn(action.name, None, None), dtype))
    return out


def _logarithm_argument(node):
    if isinstance(node, exp.Ln):
        return node.this
    if isinstance(node, exp.Log):
        return node.expression or node.this
    is_log10 = isinstance(node, exp.Anonymous) and tsql_name(node) == "LOG10" and len(node.expressions) == 1
    return node.expressions[0] if is_log10 else None


def _fold_float(node):
    """The binary64 value of a constant float expression of literals, + - * /, unary minus and SQRT (Python float
    arithmetic is the IEEE arithmetic of SQL Server for these), or the SQL Server fault it raises ("overflow",
    "zero", "invalid": also LOG and LOG10 of a value that is not above 0). A part without a float keeps its T-SQL type
    until it meets one: ``_fold_exact`` computes it, and a part that it cannot compute (a decimal division) stops the
    fold. None when the expression holds another node or no float."""

    def is_float(n):
        return isinstance(n, exp.Sqrt) or _logarithm_argument(n) is not None or (
            isinstance(n, exp.Literal) and not n.is_string and kind(sql_type(n)) == "float")

    if not any(is_float(n) for n in node.walk()):
        return None

    def value(n):
        while isinstance(n, exp.Paren):
            n = n.this
        if isinstance(n, exp.Sqrt):
            v = value(n.this)
            if v < 0:
                raise ArithmeticError("invalid")
            return v ** 0.5
        logarithm = _logarithm_argument(n)
        if logarithm is not None:
            if value(logarithm) <= 0:
                raise ArithmeticError("invalid")
            raise LookupError
        if not any(is_float(item) for item in n.walk()):
            exact = _fold_exact(n)
            if exact is None:
                raise LookupError
            if isinstance(exact, str):
                raise ArithmeticError(exact)
            return float(exact[0])
        if isinstance(n, exp.Literal) and not n.is_string:
            return float(n.this)
        if isinstance(n, exp.Neg):
            return -value(n.this)
        if isinstance(n, (exp.Add, exp.Sub, exp.Mul, exp.Div)):
            a, b = value(n.this), value(n.expression)
            if isinstance(n, exp.Div) and b == 0:
                raise ArithmeticError("zero")
            v = {exp.Add: a + b, exp.Sub: a - b, exp.Mul: a * b}[type(n)] if not isinstance(n, exp.Div) else a / b
            if v != v or v in (float("inf"), float("-inf")):
                raise ArithmeticError("overflow")
            return v
        raise LookupError
    try:
        return value(node)
    except ArithmeticError as fault:
        return str(fault)
    except (LookupError, ValueError, OverflowError):
        return None


class _ConstantFault(Exception):
    pass


EXACT_INT_TEXT = re.compile(r"\d+")
EXACT_DECIMAL_TEXT = re.compile(r"\d+\.\d*|\.\d+")


def _fold_exact(node):
    """The SQL Server value of a constant expression of integer and decimal literals, + - * / % and unary minus:
    (value, "int" | "decimal"), the fault it raises ("overflow": Msg 8115, "zero": Msg 8134), or None when the
    expression holds another node (a float literal, a function, a column). An integer literal is int inside the int
    range and decimal outside it; ``-2147483648`` written with its sign is int, but not before ``* / %``
    (``tsql_batch._minus_after_factors``). int with int is int arithmetic (Msg 8115 outside the int range at each step,
    / truncates toward zero, % takes the sign of the dividend), int with decimal is decimal arithmetic in the type of
    each step (``decimal_result``; an integer literal is decimal(digits, 0), another int decimal(10,0)): the value
    rounds half away from zero to the scale of the step (/ truncates to it), and passes the precision with Msg 8115."""
    low, high = INT_RANGES[T.INT]

    def literal(n, sign=1):
        text = n.name or ""
        if n.is_string or n.meta_get("tsql_money") or n.meta_get("tsql_v01_value"):
            raise LookupError
        if EXACT_INT_TEXT.fullmatch(text):
            number = sign * Decimal(text)
            digits = max(len(text.lstrip("0")), 1)
            return number, "int" if low <= number <= high else "decimal", (min(digits, 38), 0)
        if EXACT_DECIMAL_TEXT.fullmatch(text):
            return sign * Decimal(text), "decimal", ps_of(_literal_type(n))
        raise LookupError

    def value(n):
        while isinstance(n, exp.Paren):
            n = n.this
        if isinstance(n, exp.Literal):
            return literal(n)
        if isinstance(n, exp.Neg):
            if isinstance(n.this, exp.Literal):
                return literal(n.this, -1)
            number, k, ps = value(n.this)
            if k == "int" and not low <= -number <= high:
                return -number, "decimal", (10, 0)
            return -number, k, ps
        if not isinstance(n, ARITHMETIC):
            raise LookupError
        (a, ka, pa), (b, kb, pb) = value(n.this), value(n.expression)
        k = "int" if ka == kb == "int" else "decimal"
        if isinstance(n, (exp.Div, exp.Mod)):
            if b == 0:
                raise _ConstantFault("zero")
            quotient = (a / b).to_integral_value(rounding=ROUND_DOWN)
            number = quotient if isinstance(n, exp.Div) else a - b * quotient
            if k != "int" and isinstance(n, exp.Div):
                number = a / b
        else:
            number = a + b if isinstance(n, exp.Add) else a - b if isinstance(n, exp.Sub) else a * b
        if k == "int":
            if not low <= number <= high:
                raise _ConstantFault("overflow")
            return number, k, (10, 0)
        p, scale = decimal_result(OPS[type(n)], pa, pb)
        number = number.quantize(Decimal(1).scaleb(-scale), rounding=ROUND_DOWN if isinstance(n, exp.Div) else
                                 ROUND_HALF_UP)
        if abs(number) >= Decimal(10) ** (p - scale):
            raise _ConstantFault("overflow")
        return number, k, (p, scale)

    with localcontext() as context:
        context.prec = 100
        try:
            number, k, _ = value(node)
            return number, k
        except _ConstantFault as fault:
            return str(fault)
        except (LookupError, InvalidOperation):
            return None


def _exact_fault_into(number, dtype):
    """The SQL Server error of the conversion of the exact constant ``number`` into a column of type ``dtype`` at an
    INSERT (measured on SQL Server 2022): Msg 220 for tinyint and smallint and Msg 8115 for int and bigint outside
    their range (a decimal truncates toward zero first: ``int DEFAULT (2147483647.5 + 0)`` stores 2147483647), Msg
    8115 for decimal(p, s) when the value rounded half away from zero to s places has more than p - s integral
    digits (``decimal(5,2) DEFAULT (999 + 1)``); None for another type."""
    if dtype is None:
        return None
    if dtype.this in INT_RANGES:
        low, high = INT_RANGES[dtype.this]
        if low <= number.to_integral_value(rounding=ROUND_DOWN) <= high:
            return None
        return "Msg 220" if dtype.this in (T.TINYINT, T.UTINYINT, T.SMALLINT) else "Msg 8115"
    if dtype.this == T.DECIMAL:
        parts = ps_of(dtype) or (18, 0)
        p, scale = parts
        with localcontext() as context:
            context.prec = 100
            rounded = number.quantize(Decimal(1).scaleb(-scale), rounding=ROUND_HALF_UP)
        return "Msg 8115" if abs(rounded) >= Decimal(10) ** (p - scale) else None
    return None


def _arithmetic_nodes(node):
    """``node`` and every node below it through parentheses, unary minus and + - * / % (the steps that SQL Server
    computes for a constant expression; the branches of CASE and the arguments of a function are left out)."""
    out, pending = [], [node]
    while pending:
        item = pending.pop()
        if isinstance(item, (exp.Paren, exp.Neg) + ARITHMETIC):
            out.append(item)
            pending.extend(c for c in (item.this, item.args.get("expression")) if isinstance(c, exp.Expression))
    return out


def _default_fault(value, dtype):
    """The SQL Server error of a constant DEFAULT value at an INSERT that uses it: a float expression that overflows,
    divides by zero, takes the root of a negative value or the logarithm of a value not above 0 (``_fold_float``), an
    int or decimal step that overflows or divides by zero (``_fold_exact``, measured: ``int DEFAULT
    (2147483647 + 1)``, ``(2 * 1500000000)``, ``(2147483647 + 1 - 1)``, ``((2147483647 + 1) * 0)``, also into a
    bigint or float column, raise Msg 8115; ``(10 / 0)`` and ``(7 % 0)`` Msg 8134; Oracle stored 2147483648 or
    raised when it made the table), an integer literal outside the range of an int column (Msg 220 for tinyint and
    smallint, Msg 8115 for int and bigint), or an exact constant outside the range of the column type
    (``_exact_fault_into``: ``smallint DEFAULT (32767 + 1)`` Msg 220, ``bigint DEFAULT (9223372036854775807 + 1)``
    and ``decimal(5,2) DEFAULT (999 + 1)`` Msg 8115; Oracle raised ORA-01438 when it made the table). None when the
    value raises nothing that the translator can see."""
    folded = _fold_float(value)
    if isinstance(folded, str):
        return DEFAULT_FAULTS[folded]
    for step in _arithmetic_nodes(value):
        exact = _fold_exact(step)
        if isinstance(exact, str):
            return DEFAULT_FAULTS[exact]
    bare = value
    while isinstance(bare, exp.Paren):
        bare = bare.this
    if dtype is not None and dtype.this in INT_RANGES and _out_of_range(bare, dtype):
        return "Msg 220" if dtype.this in (T.TINYINT, T.UTINYINT, T.SMALLINT) else "Msg 8115"
    exact = _fold_exact(value)
    if isinstance(exact, tuple):
        return _exact_fault_into(exact[0], dtype)
    return None


def _constant_bit(value):
    """True or False for a constant DEFAULT value that is the bit 1 or 0 (a number, + - * / % of numbers, a text such
    as 'true', and a CAST of one of them to bit), or None. A CONVERT with the style NULL is NULL."""
    value = unparen(value)
    while isinstance(value, (exp.Cast, exp.Convert)):
        inner, dtype, _, style = cast_parts(value)
        if kind(dtype) != "bit" or style is not None and number_value(style) is None:
            return None
        value = unparen(inner)
    text = literal_text(value)
    if text is not None:
        return bit_text_flag(text)
    folded = _fold_float(value)
    if folded is None:
        folded = _fold_exact(value)
    if folded is None or isinstance(folded, str):
        return None
    return (folded[0] if isinstance(folded, tuple) else folded) != 0


def _bit_default(value, column, rc):
    """The DEFAULT ``value`` of a bit column. Oracle (NUMBER(1)) gets the X15 value of an INSERT; PostgreSQL gets the
    literal 1 or 0 of a constant, which K01 and K06 write as a boolean, else the X15 value. A text without a bit is
    refused on both: SQL Server makes the table and raises at the INSERT that uses it, Oracle raises ORA-01722 when it
    makes the table (measured), and PostgreSQL reads 'yes', 't' and 'on' as true. True when the value changed."""
    bare, flag = unparen(value), _constant_bit(value)
    if number_value(bare) is not None and rc.postgres:
        return False
    if flag is None and kind_of(value) == "text":
        rc.refuse("R25", node=value, detail="the DEFAULT %s of the bit column %s: SQL Server converts the text to bit "
                  "at the INSERT that uses it (Msg 245 for another text than a number, 'true' or 'false')"
                  % (value.sql(dialect="tsql")[:60], column.name))
        return False
    new = _bit_value_for_column(bare, rc) if flag is None or rc.oracle else num(1 if flag else 0)
    if new is None or new is value:
        return False
    value.replace(new)
    return True


def default_conversion(root, rc):
    """SQL Server converts a DEFAULT value to the
    column type at each INSERT that uses it, as it converts a written value (measured: ``int DEFAULT 2.7`` stores 2,
    ``decimal(5,2) DEFAULT 1.005E0`` stores 1.00, ``real DEFAULT 1E-50`` stores 0, through an INSERT that leaves
    the column out, ``DEFAULT VALUES`` and ``ADD CONSTRAINT .. DEFAULT .. FOR``). The targets store the value with
    their own assignment (3, 1.01, an underflow error). Each DEFAULT of a column of a known type gets the conversion
    of the conversion point (``_into_text``, ``_into_uuid``, ``_into_typed``: the "assign" entries of the table and
    the finalizer); a value that a later write rule would convert in an INSERT (a text literal into a date or number
    column) gets that CAST here, as no write rule reads a DEFAULT. A bit column is ``_bit_default``'s. A DEFAULT of a
    catalogue column
    without a type is refused (R19), except NULL; ``ADD CONSTRAINT .. DEFAULT .. FOR`` a column that the catalogue
    does not hold (an unknown table) keeps its value, as K06 wrote it before the conversion. Oracle evaluates a
    constant DEFAULT when it makes the table, so a constant that raises in SQL Server (only at an INSERT that uses it)
    is refused
    there (``_default_fault``)."""
    if not rc.write:
        return False
    changed = False
    raw_uuid = holds_raw_uuid(root, rc)
    for value, column, dtype in _default_values(root, rc):
        bare = _bare(value)
        if isinstance(bare, exp.Null) or null_constant(bare):
            continue
        fault = _default_fault(value, dtype) if rc.oracle else None
        if fault is not None:
            rc.refuse("R25", node=value, detail="the constant DEFAULT of column %s raises %s in SQL Server at an INSERT "
                      "that uses it; Oracle evaluates it when it makes the table" % (column.name, fault))
            continue
        if dtype is None:
            if isinstance(column, DefaultColumn):
                continue
            rc.refuse("R19", node=value, detail="the DEFAULT of column %s, whose type the catalogue does not give: SQL "
                      "Server converts the value to the column type" % column.name)
            continue
        vtype = sql_type(value)
        if _unknown_written_type(value, column, vtype, rc) or (
                raw_uuid and _raw_uuid_write(value, column, dtype, rc)):
            continue
        if vtype is not None and _type_clash(kind(vtype), dtype):
            rc.refuse("R25", node=value, detail="SQL Server raises Msg 206 (operand type clash): %s is incompatible "
                      "with %s (column %s)" % (vtype.sql(dialect="tsql"), column.tsql, column.name))
            continue
        refuse_money_decimals(value, column, rc)
        if kind(dtype) == "bit":
            changed = _bit_default(value, column, rc) or changed
            continue
        if dtype.this == T.UUID:
            value.meta["tsql_write_column"] = column
        group = WriteGroup(column, [value], False, True, False)
        vtypes = {id(value): vtype}
        if dtype.this in TEXT_TYPES:
            changed = _into_text(group, dtype, rc, vtypes) or _cut_blanks(group, dtype, rc, vtypes) or changed
        elif dtype.this == T.UUID:
            changed = _into_uuid(group, rc, vtypes) or changed
        else:
            changed = _into_typed(group, dtype, rc, vtypes) or changed
        if value.meta_get("tsql_assign") is None and value.parent is not None and not _into_text_skip(value) \
                and not _skip_value(value) and _may_convert(value, dtype, rc, vtypes):
            _convert_written(value, lambda v: _assign_cast(v, dtype, None, vtypes), "cast", column)
            changed = True
    return changed


def _decide(node, how, column):
    """The decision of the conversion point for one assignment target: "cast" (the conversion CAST, also on the
    value it holds), "union" (only the cast to the union type of the rows or branches, which SQL Server makes before
    the set operation: the column type needs no conversion, so a merge of the rows may follow), "later" (the rule
    of its entry in ``rc.data["write_pending"]`` decides the value in P8 / P9 / P12 and settles that entry:
    ``_pending``), "kept" (nothing converts the value: ``_may_convert`` is false, or the conversion
    function left it on purpose), "skip" (NULL, DEFAULT) or "untyped" (a column without a T-SQL type). A value that
    the conversion functions leave and no later rule decides gets no decision: the coverage check refuses it."""
    node.meta["tsql_assign"] = how
    node.meta["tsql_assign_column"] = column
    return node


def _later_rule(group, value, dtype):
    """The rule that decides a written value that the conversion functions leave to it:
    X15 for a bit column (n <> 0 and the text flags), L01 for a date or time text literal, M02 for a text literal of
    VALUES or SET into a number column and for literal VALUES rows into a text column (M02 types the rows), X06 for
    literal VALUES rows into an int column; None when no rule decides it (a value that a conversion function missed:
    the coverage check refuses the write)."""
    column_kind = kind(dtype)
    bare = _bare(value)
    if column_kind == "bit":
        return "X15"
    if column_kind in ("date", "time"):
        return "L01" if str_literal(bare) else None
    if column_kind in NUMBER_KINDS and str_literal(bare) and not group.from_query:
        return "M02"
    if group.several and group.from_values and _plain_literal(value):
        return {"int": "X06", "text": "M02"}.get(column_kind)
    return None


def _pending(value, rule, column, rc):
    """Record that ``rule`` must decide the written ``value`` (``rc.data["write_pending"]``; the value and
    the literal in its parentheses carry the number). The rule settles it (``tsql_base.settle_write``) when it decides
    the value, whether it changes it or not; ``final_write_check`` refuses an entry that is left."""
    number = rc.data.get("write_pending_last", 0) + 1
    rc.data["write_pending_last"] = number
    rc.data.setdefault("write_pending", {})[number] = (rule, column.name)
    node = value
    while node is not None:
        node.meta["tsql_assign_pending"] = number
        node = node.this if isinstance(node, (exp.Paren, exp.Neg)) else None
    _decide(value, "later", column)


COVERAGE = "internal: %s (the check of the written values: no conversion was decided for it)"


def _coverage_insert_columns(insert, info):
    target = insert.this
    if isinstance(target, (exp.Schema, exp.Tuple)) and target.expressions and \
            all(isinstance(c, (exp.Column, exp.Identifier)) for c in target.expressions):
        names = [c.name.lower() for c in target.expressions]
    elif info is not None:
        names = [c.name.lower() for c in info.columns.values() if not c.identity]
    else:
        return None
    return [info.columns.get(name) if info is not None else None for name in names]


def _coverage_leaves(query):
    """The SELECT leaves of a query, left first, whether the query merges its rows (a UNION without ALL, INTERSECT, EXCEPT or
    DISTINCT anywhere) and the select-list positions that an ORDER BY of the query or of a branch names. The
    walk keeps its own stack (M01 writes 1,000 VALUES rows as a chain of 1,000 branches)."""
    leaves, merged, named = [], False, set()
    stack = [(query, None)]
    while stack:
        node, start = stack.pop()
        if start is not None:
            first = leaves[start] if len(leaves) > start else None
            if first is not None and node.args.get("order") is not None:
                named.update(_coverage_ordered(node.args["order"], first))
            continue
        while isinstance(node, (exp.Subquery, exp.Paren)) and not node.alias:
            node = node.this
        if isinstance(node, exp.SetOperation):
            merged = merged or isinstance(node, (exp.Intersect, exp.Except)) or bool(node.args.get("distinct"))
            stack.append((node, len(leaves)))
            stack.append((node.expression, None))
            stack.append((node.this, None))
        elif isinstance(node, exp.Select):
            merged = merged or node.args.get("distinct") is not None
            leaves.append(node)
            if node.args.get("order") is not None:
                named.update(_coverage_ordered(node.args["order"], node))
        else:
            leaves.append(None)
    return leaves, merged, named


def _coverage_ordered(order, first):
    """The positions of the select list of ``first`` that the ORDER BY ``order`` names (an ordinal, a name, the same
    item). An ORDER BY that the boundary select moved to its outer select (``tsql_boundary_order``) orders by the wb_
    column, the source value, whatever a later rule makes of the select item, so it names no position."""
    named = set()
    for ordered in order.expressions:
        if ordered.meta_get("tsql_boundary_order"):
            continue
        expr = ordered.this
        number = int_value(expr) if isinstance(expr, exp.Literal) else None
        for index, item in enumerate(first.expressions):
            if number == index + 1 or (isinstance(expr, exp.Column) and not expr.table and isinstance(item, exp.Alias)
                                        and item.alias.lower() == expr.name.lower()) \
                    or item.unalias().sql(dialect="tsql") == expr.sql(dialect="tsql"):
                named.add(index)
    return named


def assignment_slots(root, rc):
    """Every assignment target of the write ``root``, found without ``write_values``: [(column or
    None, node, merged, what)] for each value of INSERT VALUES and INSERT .. query (every SELECT leaf of a set
    operation; ``merged`` when the query merges, picks or orders the rows of that value), of MERGE WHEN NOT MATCHED
    INSERT, of UPDATE SET and of MERGE WHEN MATCHED UPDATE SET, and (column None, node, False, what) for a target that
    cannot get a decision: a * in a written row, an INSERT .. EXEC or another source, a SET item that is not col =
    value, a MERGE action that is not UPDATE, INSERT or DELETE, a variable assignment that V01 left. SELECT INTO
    makes its columns from the source (M16), OUTPUT INTO is refused by M04 (the final check sees what is left)."""
    out = []

    def insert(node, info):
        if node.args.get("default"):
            return
        columns = _coverage_insert_columns(node, info)
        if columns is None:
            out.append((None, node, False, "the target columns of an INSERT are unknown"))
            return
        source = unwrap_query(node.expression)
        rows, merged, named = [], False, set()
        if isinstance(source, exp.Values):
            rows = [r.expressions if isinstance(r, exp.Tuple) else [r] for r in source.expressions]
        elif isinstance(source, exp.Tuple):
            rows = [source.expressions]
        elif isinstance(source, (exp.Select, exp.SetOperation)):
            leaves, merged, named = _coverage_leaves(source)
            if any(leaf is None for leaf in leaves):
                out.append((None, node, False, "a branch of an INSERT source is not a SELECT"))
                return
            rows = [[i.unalias() for i in leaf.expressions] for leaf in leaves]
        else:
            out.append((None, node, False, "an INSERT source that is not VALUES or a query (%s)"
                        % source_name(source)))
            return
        for row in rows:
            for index, value in enumerate(row):
                if is_star(value):
                    out.append((None, value, False, "a * in a written row"))
                elif index < len(columns):
                    out.append((columns[index], value, merged or index in named, "an INSERT value"))

    def update(node, info):
        for eq in node.expressions:
            if not isinstance(eq, exp.EQ) or not isinstance(eq.this, exp.Column):
                out.append((None, eq, False, "a SET item that is not column = value"))
                continue
            column = rc.column(eq.this) or (info.columns.get(eq.this.name.lower()) if info is not None else None)
            out.append((column, eq.expression, False, "a SET value of %s" % eq.this.name))

    if isinstance(root, exp.Insert):
        insert(root, _table_info(root.this, rc))
    elif isinstance(root, exp.Update):
        update(root, _table_info(root.this, rc))
    elif isinstance(root, exp.Merge):
        info = _table_info(root.this, rc)
        whens = root.args.get("whens")
        for when in (whens.expressions if whens is not None else ()):
            then = when.args.get("then")
            if isinstance(then, exp.Update):
                update(then, info)
            elif isinstance(then, exp.Insert):
                insert(then, info)
            elif not (isinstance(then, exp.Var) and (then.name or "").upper() == "DELETE"):
                out.append((None, when, False, "a MERGE action that is not UPDATE, INSERT or DELETE"))
    for node in root.find_all(exp.Anonymous, exp.Declare, exp.Set):
        if node.meta_get("tsql_v01_pending") is not None or isinstance(node, (exp.Declare, exp.Set)):
            out.append((None, node, False, "a variable assignment without a translation"))
    for select in root.find_all(exp.Select):
        if any(isinstance(e, exp.EQ) and isinstance(e.this, exp.Parameter) for e in select.expressions):
            out.append((None, select, False, "SELECT @v = .. without a translation"))
    return out


def assign_coverage(root, rc):
    """The coverage check of a write, called by the pipeline after ``assign_conversion`` (and
    independent of it: ``assignment_slots`` does not read ``write_values``); ``final_write_check`` checks the final
    tree again."""
    if rc.write and isinstance(root, (exp.Insert, exp.Update, exp.Merge)):
        _covered(root, rc)


def _covered(root, rc):
    """Each assignment target of ``assignment_slots`` carries the decision of the conversion point for its own
    column, and a value under a merge (UNION, DISTINCT, TOP ..) is not converted there (the boundary select converts the
    columns of the completed query); otherwise the write is refused (R25: fail closed, as the V01 pending marker).
    The checked write nodes get ``tsql_assign_checked``: the final check refuses a write node without it (a rule
    that builds a write node copies it, ``tsql_dml.keeps_check``). Each checked value gets the slot mark
    ``tsql_slot`` (the identity of its column, ``_slot_key``: through a CTE the base column that the scoped resolver
    bound and M07 writes): a copy keeps it, a node that a rule puts in its place takes it over (``walk``,
    ``wrap_in_place``, ``keep_slot``), and ``final_slots`` finds it on every assignment target of the final tree."""
    for column, node, merged, what in assignment_slots(root, rc):
        if column is None:
            rc.refuse("R25", node=node, detail=COVERAGE % what)
        how = node.meta_get("tsql_assign")
        if how is None or node.meta_get("tsql_assign_column") is not column:
            rc.refuse("R25", node=node, detail=COVERAGE % ("%s for column %s" % (what, column.name)))
        if merged and how in ("cast", "later"):
            rc.refuse("R25", node=node, detail=COVERAGE % ("%s for column %s is converted before the query merges or "
                                                           "orders its rows" % (what, column.name)))
        node.meta["tsql_slot"] = frozenset({_slot_key(column)})
    for node in [root] + [w.args.get("then") for w in (root.args.get("whens").expressions
                                                         if isinstance(root, exp.Merge) and root.args.get("whens")
                                                         else ())]:
        if isinstance(node, (exp.Insert, exp.Update, exp.Merge)):
            node.meta["tsql_assign_checked"] = True


NUMBER_OR_BIT_KINDS = ("int", "decimal", "money", "float", "bit")


def _type_clash(value_kind, column_type):
    """True when SQL Server rejects every value of the kind ``value_kind`` for the column type (Msg 206 / 257 at
    compile time; measured on SQL Server 2022 by the write matrix): a number or bit into date, datetime2 or
    uniqueidentifier, a date or time into a number or bit, a time into date, a uniqueidentifier into a number, bit or
    date type. A text is converted at run time (Msg 241 / 245 / 8169 for a bad text)."""
    column_kind = kind(column_type)
    if column_kind == "uuid":
        return value_kind in NUMBER_OR_BIT_KINDS + ("date", "time")
    if value_kind == "uuid":
        return column_kind in NUMBER_OR_BIT_KINDS + ("date", "time")
    if column_kind == "date":
        if value_kind in NUMBER_OR_BIT_KINDS:
            return column_type.this not in (T.DATETIME, T.SMALLDATETIME)
        return value_kind == "time" and column_type.this == T.DATE
    return value_kind in ("date", "time") and column_kind in NUMBER_OR_BIT_KINDS


def _paren_text(value):
    """The text of a string literal, also in parentheses (``(('7'))``), or None."""
    while isinstance(value, exp.Paren):
        value = value.this
    return literal_text(value)


def _typed_cast_needed(value, dtype, rc, in_set=False, vtypes=None):
    """True when SQL Server converts ``value`` for a column of the non-text type ``dtype`` in a way that the target
    does not by itself, so the conversion point writes ``CAST(value AS <column type>)`` and the conversion owner
    lowers it. The conversion table decides (``assign_needs_cast``: the "assign" entry of
    the pair is not ``RECIPE_NATIVE`` or ``RECIPE_LATER``; the seed holds the pairs of the base, a bit or a text into
    a number, a number into a smaller int type, a date into another date type .., and the pairs that had no
    conversion: a float into decimal or money, a source wider than money or smallmoney); this function holds no
    type pair. A text literal that a later rule converts is left to it (``later_literal``: M02, X15, L01)."""
    vtype = _value_type(value, vtypes)
    if vtype is None or made(value) or later_literal(value, dtype, in_set):
        return False
    return assign_needs_cast(value, vtype, dtype, rc)


def _clock(value):
    """True for a clock function (its fraction is the server's own: the targets keep theirs)."""
    bare = _bare(value)
    return isinstance(bare, exp.CurrentTimestamp) or (
        isinstance(bare, exp.Anonymous) and (bare.name or "").upper() in CLOCK_TYPES and not bare.expressions)


UUID_TEXT = re.compile(r"(?i)^(\{)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?(1)\})$")


def _into_uuid(group, rc, vtypes=None):
    """A text written into a uniqueidentifier column: SQL Server checks it (Msg 8169) and stores the value. Oracle
    keeps it in VARCHAR2(36) as it is: a literal must be a uniqueidentifier text (R25 otherwise) and is written in
    upper case (the SQL Server text); another text gets R25. PostgreSQL: another text gets ``CAST(v AS
    uniqueidentifier)`` (no assignment cast from varchar), which the conversion owner lowers; a literal is checked
    here as on Oracle (R25 outside UUID_TEXT; the blanks after it go, as SQL Server reads 36 characters). A blank before
    the text is not taken on either target (not measured). The literal that PostgreSQL then reads gets the decision
    "kept" here; a text into an Oracle RAW column is refused before (``_raw_uuid_write``). True when a value
    changed."""
    changed = False
    for value in group.values:
        if _no_union_part(value) or _kind_from(value, _value_type(value, vtypes)) != "text" or made(value) \
                or null_constant(value) and not (rc.postgres and group.several):
            continue
        text = _paren_text(value)
        if text is not None and uuid_text_value(text) is None:
            rc.refuse("R25", node=value, detail="a text into the uniqueidentifier column %s: SQL Server checks it "
                      "(Msg 8169: '%s' is not a uniqueidentifier text)" % (group.column.name, text[:40]))
            continue
        if rc.oracle:
            if text is None:
                rc.refuse("R25", node=value, detail="a text into the uniqueidentifier column %s: SQL Server checks "
                          "it (Msg 8169), Oracle VARCHAR2(36) stores any text (write a uniqueidentifier literal)"
                          % group.column.name)
                continue
            _decide(value.replace(set_type(lit(uuid_text_value(text).upper()), "uniqueidentifier")), "cast",
                    group.column)
            changed = True
        elif text is None or group.several:
            dtype = build_type("uniqueidentifier")
            _convert_written(value, lambda v: _marked_cast(v, dtype, "assign"), "cast", group.column)
            changed = True
        elif text != uuid_text_value(text):
            _decide(value.replace(set_type(lit(uuid_text_value(text)), "uniqueidentifier")), "cast", group.column)
            changed = True
        else:
            _decide(value, "kept", group.column)
    return changed


def _bit_rows_union(group, values, vtypes):
    """The number type that the rows or branches of a bit column convert to before they convert to bit, when it changes
    the bit of one of them, or None. SQL Server types the rows at once: 'true' beside 1 is Msg 245, '1.5' beside 2.5 is
    1 and 0.1 beside a decimal(38,0) is 0, where text rows alone, and a text beside a bit, convert to bit one by
    one."""
    union = _group_union(group, values, vtypes) if group.several else None
    if union is None or kind(union) not in NUMBER_KINDS:
        return None
    return union if any(_bit_needs_union(v, union, vtypes) for v in values) else None


def _bit_needs_union(value, union, vtypes):
    return written_kind(value, vtypes) == "text" or union_lossy(_value_type(value, vtypes), union)


def _into_typed(group, dtype, rc, vtypes=None):
    """``CAST(value AS <column type>)`` for each value that ``_typed_cast_needed`` names (the CAST rules X05, X07,
    X17 and D21 of P2 and P3 translate it); literal VALUES rows stay with M02, X06 and X15. A text literal of an
    INSERT .. query (one branch too) gets the CAST: M02 converts only the literals of VALUES and SET. Several rows or
    branches first get their union type where SQL Server converts the value. True when one changed. Every CAST that this
    writes is lowered by the conversion owner (``lower_cast``), marked ``tsql_cast_src`` "assign" (the column) or "edge"
    (the union type); the bit of a value into a number column is ``source_form``'s there (no CAST AS int here), and the
    range of an int column is X05's in every mode (no ``tsql_int_guard`` mark). A bit column takes the union type only
    where it can change the bit (``_bit_rows_union``)."""
    values = _written_values(group)
    union = _bit_rows_union(group, values, vtypes) if kind(dtype) == "bit" else None
    if group.several and group.from_values and kind(dtype) != "date" and all(_plain_literal(v) for v in values) \
            and union is None \
            and not (kind(dtype) == "int" and any(_out_of_range(v, dtype) for v in values)) \
            and (kind(dtype) in ("int", "bit") or not any(_typed_cast_needed(v, dtype, rc, False, vtypes)
                                                          for v in values)):
        return False
    changed = False
    in_set = (group.several and not group.from_values) or (group.from_query and kind(dtype) != "bit")
    if group.several and kind(dtype) in UNION_CAST_KINDS and len(values) > 1:
        union = _group_union(group, values, vtypes)
    for value in values:
        to_union = _union_cast_needed(value, _value_type(value, vtypes), union) and (
            kind(dtype) != "bit" or _bit_needs_union(value, union, vtypes))
        if to_union:
            probe = set_type(exp.Cast(this=exp.Null(), to=union.copy()), union.copy())
            column_cast = _typed_cast_needed(probe, dtype, rc, in_set)
        else:
            column_cast = _typed_cast_needed(value, dtype, rc, in_set, vtypes)
        if not column_cast and not to_union:
            continue

        def build(v, to_union=to_union, column_cast=column_cast):
            v = typed_value(v, vtypes)
            if to_union:
                v.meta.pop("tsql_write_column", None)
                v = _edge_cast(v, union)
            return _marked_cast(v, dtype, "assign") if column_cast else v
        _convert_written(value, build, "cast" if column_cast else "union", group.column)
        changed = True
    return changed


def _out_of_range(value, dtype):
    """True for a number literal outside the range of the int type ``dtype`` (SQL Server raises Msg 8115 / 220)."""
    number = number_value(value)
    low, high = INT_RANGES.get(dtype.this, (None, None))
    return number is not None and low is not None and not low <= int(number) <= high


def _plain_literal(value):
    """A literal of the T-SQL text (not a variable value that V01 typed, not a money literal): M02 types a VALUES
    column of them by their digits. A money literal ($12.5, B08 marks it ``tsql_money``) is money, so its rows
    go through the conversion point: VALUES (9, $12.5), (10, $12.5) into a text column is '12.50'."""
    bare = _bare(value)
    return isinstance(bare, (exp.Literal, exp.National)) and not bare.meta_get("tsql_type") \
        and not bare.meta_get("tsql_money")


def _bit_value_for_column(value, rc):
    """X15: a value written to a bit column (Oracle NUMBER(1): n <> 0 is 1; PostgreSQL boolean), or None. A text
    literal that SQL Server cannot convert to bit is R25, as in VALUES. A bit value that a rule
    made is a NUMBER(1) on Oracle; on PostgreSQL its integer form (``~b`` is ``1 - b``, ``b & c``, a bit variable)
    takes ``CAST(v AS BOOLEAN)``."""
    if made(value) and kind(sql_type(value)) == "bit":
        return _pg_boolean_write(value, rc)
    number = number_value(value)
    if number is not None:
        if rc.oracle and number in (0, 1):
            return None
        return bit_literal(number != 0, rc)
    text = literal_text(value)
    if text is not None:
        flag = bit_text_flag(text)
        if flag is None:
            rc.refuse("R25", node=value, detail="SQL Server cannot convert '%s' to bit (Msg 245)" % text[:40])
            return None
        return bit_literal(flag, rc)
    if isinstance(value, (exp.Case, exp.If)):
        changed = False
        branches = [i.args.get("true") for i in value.args.get("ifs") or ()] if isinstance(value, exp.Case) else \
            [value.args.get("true")]
        branches.append(value.args.get("default") if isinstance(value, exp.Case) else value.args.get("false"))
        for branch in branches:
            if branch is None or isinstance(branch, exp.Null):
                continue
            new = _bit_value_for_column(branch, rc)
            if new is not None:
                branch.replace(new)
                changed = True
        if changed:
            set_type(value, "bit")
        return value if changed else None
    k = kind_of(value)
    if k == "bit":
        return _pg_boolean_write(value, rc)
    if k not in NUMBER_KINDS:
        return None
    nonzero = compare(exp.NEQ, paren(value.copy()), num(0))
    if rc.oracle:
        return own(case([(is_null(value.copy()), exp.Null()), (nonzero, num(1))], num(0)), "X15", "bit", strict=True)
    return own(exp.Paren(this=nonzero), "X15", "bit", strict=True)


def _pg_boolean_write(value, rc):
    """The bit value ``value`` written to a PostgreSQL boolean column: ``CAST(v AS BOOLEAN)`` for its integer form,
    else None (``_bit_value_for_column``)."""
    if rc.postgres and _pg_integer_form(value):
        return own(tsql_edges._pg_boolean_of(value.copy()), "X15", "bit", strict=True)
    return None


def x15_into_bit(node, rc):
    """X15: a value written to a bit / boolean column (INSERT VALUES and SELECT, UPDATE SET, MERGE): Oracle
    NUMBER(1) stores 1 for n <> 0 (VALUES (2) would store 2), PostgreSQL booleans TRUE / FALSE, an expression
    ``(e <> 0)``. It decides each value of a bit column (``settle_write``)."""
    if not _write_root(node, rc):
        return None
    for info, value in assignments(node, rc):
        dtype = build_type(info.tsql) if info.tsql else None
        if dtype is None or dtype.this != T.BIT or _skip_value(value):
            continue
        settle_write(value, "X15", rc)
        new = _bit_value_for_column(value, rc)
        if new is not None and new is not value:
            value.replace(keep_slot(value, new))
        if new is not None:
            rc.applied("X15")
    return None


def x24_newid(node, rc):
    """X24 (Oracle): NEWID(). As the whole value of a RAW(16) column (the ``tsql_write_column`` mark of the conversion
    point) it is ``SYS_GUID()``; elsewhere the VARCHAR2(36) text form
    ``UPPER(REGEXP_REPLACE(RAWTOHEX(SYS_GUID()), ..))``; ``ORDER BY NEWID()`` is ``ORDER BY DBMS_RANDOM.VALUE``. The
    parentheses around NEWID() count for neither.
    PostgreSQL ``GEN_RANDOM_UUID()`` is SQLGlot's output. Upper case,
    the SQL Server text that ``_uuid_literal`` and the assignment path write and compare (a lower-case NEWID row
    missed every literal compare, UPDATE and JOIN on Oracle)."""
    if made(node):
        return None
    value, column = node, node.meta_get("tsql_write_column")
    while isinstance(value.parent, exp.Paren):
        value = value.parent
        column = column or value.meta_get("tsql_write_column")
    if isinstance(value.parent, exp.Ordered):
        return own(exp.Var(this="DBMS_RANDOM.VALUE"), "X24", "float")
    if column is not None and _raw_column(column):
        return own(fn("SYS_GUID"), "X24", "uniqueidentifier")
    text = fn("REGEXP_REPLACE", fn("RAWTOHEX", fn("SYS_GUID")), lit("^(.{8})(.{4})(.{4})(.{4})(.{12})$"),
              lit("\\1-\\2-\\3-\\4-\\5"))
    return own(fn("UPPER", text), "X24", "uniqueidentifier")
