"""Odoo column-kind rules of the T-SQL translator on PostgreSQL (the optional Odoo profile): O. Kept out of
``tsql_expr.py`` in a module of their own.

Step: P9 (``EXPR_RULES``, PostgreSQL only, after the X, S and D rules of the same walk). A column's Odoo kind is
``rc.column(node).jsonb_kind`` ("translate", "company", "json" or None) with ``ttype``; the language and the
company are ``rc.options.lang`` and ``rc.options.company``. N08 in
``tsql_names.py`` expands ``SELECT *`` over a table with jsonb columns before this step, so the expanded columns
reach these rules.

* O01 a read of a translatable jsonb column (``product_template.name``): ``(col->>'en_US')`` with parentheses
  (``->>`` and ``||`` have the same precedence); a bare select item keeps the column name as alias; another
  language: ``COALESCE(col->>'<lang>', col->>'en_US')`` (as Odoo reads it). W13.
* O02 a read of a company-dependent jsonb column (``product_product.standard_price``): ``CAST(col->>'<company>' AS
  NUMERIC | INTEGER | BOOLEAN | DATE | TIMESTAMP | TEXT)`` by ``ttype``. W12 (NULL where Odoo uses ir_default).
* O03 a write into such a column: UPDATE / MERGE SET ``jsonb_set(COALESCE(col, '{}'::jsonb), '{<key>}',
  COALESCE(to_jsonb(..), 'null'::jsonb))`` (``col`` has the name of the target before it when the statement reads
  another table; a value that can be NULL becomes JSON null in its one key, because jsonb_set with a NULL value clears
  the whole column; a NOT NULL column keeps the strict form, so a NULL fails its constraint as on SQL Server); INSERT
  ``jsonb_build_object('<key>', v)`` (strict too for a NOT NULL column and a value that can be NULL); DEFAULT stays in
  an INSERT and is refused in SET; W13 / W12 name the language or the company that the write changes. A write into a
  json/properties jsonb column is refused (R46): change it in Odoo.

A read of a json/properties jsonb column (``analytic_distribution``) is left as written: psql shows the JSON text,
and an operator that needs text (LIKE, ``||``) fails loudly on jsonb instead of comparing a changed value. N08 casts
it to text only where it expands ``SELECT *``.

A column reference is rewritten only when it reads the catalogue table itself (the nearest FROM / JOIN source
with that name or alias, or the target of the write, also as ``inserted`` and ``deleted`` in OUTPUT); a column of a
CTE or a derived table that reads the jsonb column is already the extracted text.

Rule interface: ``tsql_base.Rule``.

Steps P2 to P15: see ``tsql.py``.
"""

from sqlglot import exp

from . import tsql_binding
from .tsql_assign import BOUNDARY, _merges_or_limits, _order_position
from .tsql_base import (BIT_TYPES, NUMERIC_TYPES, Rule, build_type, insert_columns, is_default, is_star, keep_slot,
                        set_type, str_literal, table_info, unwrap_query)
from .tsql_names import catalogue_ident, holder_of, output_sources, sources_of
from .tsql_nodes import _bare, null_class
from .tsql_outputs import _output_branches

DEFAULT_LANG = "en_US"
# O02: the PostgreSQL type of a company-dependent value by its Odoo field type (the T-SQL type of the schema is
# tsql_schema.COMPANY_TTYPE; any other field type reads as text).
COMPANY_CAST = {"float": "NUMERIC", "monetary": "NUMERIC", "integer": "INT", "many2one": "INT", "boolean": "BOOLEAN",
                "date": "DATE", "datetime": "TIMESTAMP"}


# -- which table a column reads ------------------------------------------------------------------------------------

def _reads(source, table_key):
    """True for a source that shows the table ``table_key``, not for a PIVOT or UNPIVOT of it: Q18 and Q19 build their
    result on PostgreSQL from reads of the table columns (``read_form``), so O01 / O02 leave its columns alone."""
    return isinstance(source.node, exp.Table) and source.node.meta_get("tsql_table") == table_key \
        and source.pivot is None


def _reads_table(column, info):
    """True when ``column`` reads the catalogue table of ``info``: the nearest source of its qualifier (``inserted`` and
    ``deleted`` of an OUTPUT clause are the target of the write), or without a qualifier the nearest query that has the
    table as a source."""
    qualifier = (column.table or "").lower()
    returning = column.find_ancestor(exp.Returning)
    if returning is not None:
        for source in output_sources(returning):
            if source.name == qualifier:
                return _reads(source, info.table)
    holder = holder_of(column)
    while holder is not None:
        for source in sources_of(holder) if not isinstance(holder, exp.Pivot) else ():
            if source.name == qualifier if qualifier else source.node.meta_get("tsql_table") == info.table:
                return _reads(source, info.table)
        holder = holder_of(holder)
    return False


def _write_target(column):
    """True for the column that a write assigns: UPDATE / MERGE SET target, MERGE INSERT column list."""
    parent = column.parent
    if isinstance(parent, exp.EQ) and parent.this is column and isinstance(parent.parent, exp.Update) \
            and parent.arg_key == "expressions":
        return True
    return isinstance(parent, exp.Tuple) and isinstance(parent.parent, exp.Insert) and parent.arg_key == "this"


def _odoo_column(node, rc):
    """ColumnInfo of a column node that reads an Odoo jsonb column of the catalogue table, else None."""
    if not isinstance(node, exp.Column) or isinstance(node.this, exp.Star):
        return None
    info = rc.column(node)
    if info is None or info.jsonb_kind is None or not info.table:
        return None
    return info if _reads_table(node, info) else None


# -- O01 / O02 reads -----------------------------------------------------------------------------------------------

def _extract(column, key):
    return exp.JSONExtractScalar(this=column.copy(), expression=exp.Literal.string(key))


def _company_key(rc):
    return str(rc.options.company)


def _read_value(node, info, rc):
    if info.jsonb_kind == "translate":
        lang = rc.options.lang
        value = _extract(node, lang)
        if lang != DEFAULT_LANG:
            value = exp.Coalesce(this=value, expressions=[_extract(node, DEFAULT_LANG)])
        # the value inside the parentheses has the type too: the write rules read an operand under its wrappers
        set_type(value, info.tsql or "nvarchar(4000)")
        return set_type(exp.Paren(this=value), info.tsql or "nvarchar(4000)")
    cast = COMPANY_CAST.get(info.ttype, "TEXT")
    value = exp.Cast(this=_extract(node, _company_key(rc)), to=exp.DataType.build(cast))
    return set_type(value, info.tsql or "nvarchar(4000)")


def _read(node, rc, kind, rule, warning, **fmt):
    """The read form of an Odoo jsonb column of ``kind``; a bare item of a select list or of an OUTPUT clause keeps the
    column name as alias."""
    info = _odoo_column(node, rc)
    if info is None or info.jsonb_kind != kind or _write_target(node):
        return None
    rc.warn(warning, rule=rule, **fmt)
    value = _read_value(node, info, rc)
    if isinstance(node.parent, (exp.Select, exp.Returning)) and node.arg_key == "expressions":
        alias = catalogue_ident(info.name, "postgres", "alias")
        alias.meta["tsql_raw"] = True
        return exp.Alias(this=value, alias=alias)
    return value


def read_form(node, info, rc):
    """The O01 / O02 read of ``node``, a reference to the Odoo jsonb column ``info`` that a query rule writes itself
    (Q18 and Q19 build a PIVOT or UNPIVOT of a table on PostgreSQL from references to its columns), with the warning;
    ``node`` itself for a column that is not translated or company-dependent."""
    if info is None or info.jsonb_kind not in ("translate", "company"):
        return node
    if info.jsonb_kind == "translate":
        rc.warn("W13", rule="O01", lang=rc.options.lang)
        rc.applied("O01")
    else:
        rc.warn("W12", rule="O02", company=_company_key(rc))
        rc.applied("O02")
    return _read_value(node, info, rc)


def o01_translated_read(node, rc):
    """O01: a read of a translatable jsonb column (``product_template.name``) -> ``(col->>'<lang>')``, another
    language ``(COALESCE(col->>'<lang>', col->>'en_US'))``. W13."""
    return _read(node, rc, "translate", "O01", "W13", lang=rc.options.lang)


def o02_company_read(node, rc):
    """O02: a read of a company-dependent jsonb column (``product_product.standard_price``) -> ``CAST(col->>'<company>'
    AS NUMERIC | INT | BOOLEAN | DATE | TIMESTAMP | TEXT)`` by ``ttype``. W12."""
    return _read(node, rc, "company", "O02", "W12", company=_company_key(rc))


# -- O03 writes ----------------------------------------------------------------------------------------------------

def _jsonb_key(info, rc):
    return rc.options.lang if info.jsonb_kind == "translate" else _company_key(rc)


def _json_null():
    return exp.Cast(this=exp.Literal.string("null"), to=exp.DataType.build("JSONB"))


def _empty_json():
    return exp.Cast(this=exp.Literal.string("{}"), to=exp.DataType.build("JSONB"))


def _json_path(info, rc):
    key = _jsonb_key(info, rc)
    return exp.Literal.string('{"%s"}' % key if key.lower() == "null" else "{%s}" % key)


def _never_null(value):
    bare = _bare(value)
    return isinstance(bare, exp.Boolean) or null_class(bare) == "never"


def _as_jsonb(value, info):
    """The jsonb value of one written value: text for a translated field, the value itself otherwise.

    jsonb_set is strict: a NULL value makes the whole column NULL, and the values of every other language or
    company are lost. A value that can be NULL at run time (any value that is not a constant: a column, arithmetic,
    NULLIF, CASE, a subquery) is ``COALESCE(to_jsonb(v), 'null'::jsonb)``, and a NULL literal is JSON null: only the
    one key becomes null, as W13 / W12 say. A NOT NULL column keeps the strict form (a NULL literal is a NULL jsonb):
    the NULL then fails the NOT NULL constraint, as SQL Server fails it. A text literal for a number or bit column
    stays bare: M02 writes its number there."""
    strict = info.nullable is False
    if isinstance(value, exp.Null):
        return exp.Cast(this=exp.Null(), to=exp.DataType.build("JSONB")) if strict else _json_null()
    number = bool(info.tsql) and build_type(info.tsql).this in NUMERIC_TYPES | BIT_TYPES
    if info.jsonb_kind == "translate" or str_literal(value) and not number:
        item = exp.Cast(this=value.copy(), to=exp.DataType.build("TEXT"))
    else:
        item = value.copy()
    new = exp.Anonymous(this="to_jsonb", expressions=[item])
    if strict or _never_null(value):
        return new
    return exp.Coalesce(this=new, expressions=[_json_null()])


def _target_name(write, rc):
    target = write.this
    if isinstance(write, exp.Update):
        relations = [relation for relation, _ in tsql_binding.joined_relations(write)]
        if not relations:
            return None
        info, qualified = rc.table(target), target.args.get("db") or target.args.get("catalog")
        if info is not None and (qualified or all(
                tsql_binding.relation_name(r) != target.name.lower() for r in relations)):
            same = [r for r in relations if getattr(rc.table(r), "key", None) == info.key]
            target = next((r for r in same if not r.alias), same[0] if same else target)
    alias = target.args.get("alias")
    return alias.this if alias is not None else target.this


def _set_value(column, name, value, info, rc):
    """``jsonb_set(COALESCE(<name>.col, '{}'::jsonb), '{<key>}', <value as jsonb>)``, in the place of the written value
    (its slot mark: a NULL value is JSON null there). The old value is a copy of the SET column, so the rename pass
    writes it as it writes the column."""
    old = column.copy()
    for part, ident in (("catalog", None), ("db", None), ("table", name)):
        old.set(part, ident.copy() if ident is not None else None)
    new = exp.Anonymous(this="jsonb_set", expressions=[exp.Coalesce(this=old, expressions=[_empty_json()]),
                                                       _json_path(info, rc), _as_jsonb(value, info)])
    new.meta["tsql_raw"] = True
    return keep_slot(value, new)


def _build_value(value, info, rc):
    """``jsonb_build_object('<key>', v)`` for an INSERT value (a NULL literal stays NULL). For a NOT NULL column a value
    that can be NULL at run time is ``jsonb_set('{}'::jsonb, '{<key>}', to_jsonb(v))``: jsonb_set with a NULL value is
    NULL, so the constraint fails as on SQL Server, where jsonb_build_object would store ``{"<key>": null}``."""
    if isinstance(value, exp.Null):
        return value.copy()
    if info.nullable is False and not _never_null(value):
        new = exp.Anonymous(this="jsonb_set", expressions=[_empty_json(), _json_path(info, rc), _as_jsonb(value, info)])
    else:
        item = value.copy() if str_literal(value) or info.jsonb_kind != "translate" \
            else exp.Cast(this=value.copy(), to=exp.DataType.build("TEXT"))
        new = exp.Anonymous(this="jsonb_build_object", expressions=[exp.Literal.string(_jsonb_key(info, rc)), item])
    new.meta["tsql_raw"] = True
    return new


def _refuse_json(rc, node, info):
    rc.refuse("R46", node=node, column=info.name)


def _warn_write(info, rc):
    """W13 / W12 for a write: the value goes to one language or one company of the jsonb column."""
    if info.jsonb_kind == "translate":
        rc.warn("W13", rule="O03", lang=rc.options.lang)
    else:
        rc.warn("W12", rule="O03", company=_company_key(rc))


def o03_set(item, name, rc):
    """``SET col = v`` (UPDATE, MERGE .. UPDATE) into a translated or company-dependent jsonb column ->
    ``jsonb_set(COALESCE(col, '{}'::jsonb), '{<lang | company>}', <value as jsonb>)`` (``_as_jsonb``);
    json/properties: R46."""
    column = item.this
    info = rc.column(column) if isinstance(item, exp.EQ) and isinstance(column, exp.Column) else None
    if info is None or info.jsonb_kind is None:
        return
    if info.jsonb_kind == "json":
        _refuse_json(rc, item, info)
        return
    if is_default(item.expression):
        rc.refuse("R25", node=item, detail="SET %s = DEFAULT: the column holds a value for each language or company, "
                                           "and DEFAULT would replace all of them; write the value" % info.name)
        return
    item.set("expression", _set_value(column, name, item.expression, info, rc))
    _warn_write(info, rc)
    rc.applied("O03")


def _target_info(insert, rc):
    write = insert.find_ancestor(exp.Merge) if isinstance(insert.parent, exp.When) else insert
    return table_info(rc, write.this)


def _wrap_row(items, columns, rc):
    for index, item in enumerate(list(items)):
        info = columns[index] if index < len(columns) else None
        if info is None or info.jsonb_kind is None or is_default(item):
            continue
        if info.jsonb_kind == "json":
            if not isinstance(item, exp.Null):
                _refuse_json(rc, item, info)
            continue
        if isinstance(item, exp.Alias):
            item.set("this", _build_value(item.this, info, rc))
        else:
            item.replace(_build_value(item, info, rc))
        _warn_write(info, rc)
        rc.applied("O03")


PACKED_INSIDE = ("internal: the jsonb value of column %s is packed inside a source that merges or orders its rows by "
                 "it (the value was not moved out of the source)")


def _packed_inside(source, columns):
    """The first jsonb column (``ColumnInfo``) whose value ``source`` merges or
    orders by before O03 would pack it (a UNION without ALL, INTERSECT, EXCEPT or DISTINCT, an ORDER BY that names
    its position), or None. The conversion point puts such a source inside the boundary
    (``tsql_assign._write_boundary``), so the only rows that O03 packs are the wb_ columns of the completed source; the
    ORDER BY of the boundary itself names those wb_ columns (the text), not the packed select item."""
    query = unwrap_query(source)
    packed = [i for i, c in enumerate(columns) if c is not None and c.jsonb_kind is not None]
    if not packed:
        return None
    dedup, _, orders = _merges_or_limits(query)
    if dedup:
        return columns[packed[0]]
    from_ = query.args.get("from_") if isinstance(query, exp.Select) else None
    view = from_.this if from_ is not None else None
    if isinstance(view, exp.Subquery) and view.alias == BOUNDARY and not query.args.get("joins"):
        return None
    for order_by, first in orders:
        names = [(i.alias_or_name or "").lower() for i in first.expressions]
        for ordered in order_by.expressions:
            position = _order_position(ordered.this, first, names)
            if position in packed:
                return columns[position]
    return None


def o03_insert(node, rc):
    """INSERT (also MERGE .. INSERT) into a translated or company-dependent jsonb column ->
    ``jsonb_build_object('<lang | company>', v)`` per row of VALUES or per select branch; json/properties: R46.
    the packing belongs to the completed source query, after T03 to T05. The
    conversion point decides it: a source that merges or orders its rows by a jsonb value gets the boundary select
    there, and this rule packs only the select of that boundary. A jsonb value still inside such a source is
    refused (R25 internal): there DISTINCT, UNION and ORDER BY would compare jsonb, not the case-insensitive text."""
    columns = insert_columns(node, _target_info(node, rc))
    source = node.expression
    if source is None or not columns or not any(c is not None and c.jsonb_kind is not None for c in columns):
        return
    if isinstance(source, exp.Values):
        for row in source.expressions:
            _wrap_row(row.expressions if isinstance(row, exp.Tuple) else [row], columns, rc)
    elif isinstance(source, exp.Tuple):
        _wrap_row(source.expressions, columns, rc)
    elif isinstance(source, exp.Query):
        branches = _output_branches(source)
        if None in branches or any(is_star(i) for b in branches for i in b.expressions):
            rc.refuse("R25", node=node, detail="INSERT .. SELECT * into a table with Odoo JSON columns")
            return
        inside = _packed_inside(source, columns)
        if inside is not None:
            rc.refuse("R25", node=node, detail=PACKED_INSIDE % inside.name)
            return
        for branch in branches:
            _wrap_row(branch.expressions, columns, rc)
    else:
        rc.refuse("R25", node=node, detail="this INSERT form into a table with Odoo JSON columns")


def o03_write(node, rc):
    """O03: the values that a write gives to the jsonb columns (``o03_set``, ``o03_insert``). It runs at the write
    itself, after the rules that decide its values (X06, X15); the MERGE decides the values of its clauses."""
    if isinstance(node.parent, exp.When):
        return None
    whens = node.args.get("whens")
    for action in [when.args.get("then") for when in whens.expressions] if whens is not None else [node]:
        if isinstance(action, exp.Update):
            name = _target_name(node, rc)
            for item in action.expressions:
                o03_set(item, name, rc)
        elif isinstance(action, exp.Insert):
            o03_insert(action, rc)
    return None


EXPR_RULES = [
    Rule("O01", o01_translated_read, nodes=(exp.Column,), targets=("postgres",), name="Odoo translated values"),
    Rule("O02", o02_company_read, nodes=(exp.Column,), targets=("postgres",), name="Odoo company values"),
    Rule("O03", o03_write, nodes=(exp.Insert, exp.Update, exp.Merge), targets=("postgres",), modes=("write",),
         name="Odoo JSON writes"),
]

GENERATOR_ORACLE = {}
GENERATOR_POSTGRES = {}
GENERATOR_METHODS = {}
