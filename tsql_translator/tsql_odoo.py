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
  COALESCE(to_jsonb(..), 'null'::jsonb))`` (a value that can be NULL becomes JSON null in its one key, because
  jsonb_set with a NULL value clears the whole column; a NOT NULL column keeps the strict form, so a NULL fails its
  constraint as on SQL Server); INSERT ``jsonb_build_object('<key>', v)``; W13 / W12 name the language or the company
  that the write changes. A write into a json/properties jsonb column is refused (R46): change it in Odoo.

A read of a json/properties jsonb column (``analytic_distribution``) is left as written: psql shows the JSON text,
and an operator that needs text (LIKE, ``||``) fails loudly on jsonb instead of comparing a changed value. N08 casts
it to text only where it expands ``SELECT *``.

A column reference is rewritten only when it reads the catalogue table itself (the nearest FROM / JOIN source
with that name or alias, or the target of the write); a column of a CTE or a derived table that reads the jsonb
column is already the extracted text.

Registration interface (the same in every rule module; the full text is in ``tsql_base``):

* ``tsql.py`` imports this module once and reads only the module-level names listed below. An empty list is a
  valid module: the pipeline then skips the step for these rules. Never edit ``tsql.py`` to add a rule.
* A rule is ``tsql_base.Rule(id, fn, nodes=(exp.Div, ...), targets=("oracle", "postgres"), modes=("read",
  "write"), types=False, name="short name")``. The pipeline walks the statement deepest node first
  (``reversed(list(tree.dfs()))``) and calls ``fn(node, rc)`` for each node of a class in ``nodes`` (an empty
  ``nodes`` means: once, with the statement root). Within one step the lists of the modules run in spec order and,
  for one node, the rules run in list order, each on the node that the previous rule returned.
* ``fn(node, rc) -> exp.Expr | None``: return the replacement node (the pipeline puts it in the tree and records
  the rule id in ``Translation.rules``), or None for no change. A rule that changes ``node`` in place calls
  ``rc.applied(rule_id)`` itself.
* Types: ``rc.type_of(node)`` gives the T-SQL type (``exp.DataType``) or None; ``tsql_base.is_text``, ``is_int``,
  ``is_decimal``, ``is_float``, ``is_date``, ``is_bit``, ``precision_scale``, ``text_length`` read it. Catalogue
  facts: ``rc.column(column_node)`` -> ``tsql_schema.ColumnInfo`` (exact name, ``target_type``, precision, scale,
  length, nullable, keys, Odoo ``jsonb_kind`` / ``ttype``), ``rc.table(table_node)`` -> ``tsql_schema.TableInfo``.
  ``types=True`` on a rule: the pipeline calls it only when the statement was typed from the catalogue
  (``rc.typed``); without types the user already sees W19.
* New nodes: type them with ``tsql_base.set_type(node, "decimal(12,2)")`` (the pipeline types untyped nodes again
  after P10 from the catalogue; a set type stays). Names that a rule creates (ROWID, dual, NEXTVAL, rid_) are
  written as made; protect a copied user node from the rename pass with ``tsql_base.raw(node)``. Typed literals:
  ``tsql_literals.typed_literal("DATE", "2024-02-29", "date")``.
* Refuse: ``rc.refuse("R35", node=node)`` raises (message from ``tsql_base.REFUSALS``, placeholders as keyword
  arguments, or ``message=``). It returns without raising when the id is in the negative-control set
  ``_disabled``, so write ``rc.refuse(...); return None``.
* Warn: ``rc.warn("W23", rule="X23")`` (text from ``tsql_base.WARNINGS``; ``text=`` or keyword placeholders).
* ``_disabled``: a rule whose id is in it is not called (nothing to code). ``rc.enabled("R27")`` tells whether a
  refusal id is active.
* Session facts of the batch: ``rc.session`` (``dateformat`` "mdy", ``datefirst`` 7, ``language``,
  ``quoted_identifier``, ``rowcount``); options: ``rc.options`` (``text_rules``, ``lang``, ``company``,
  ``nchar_keep``); effective text rules: ``rc.text_rules`` (always True in Write); ``rc.target``, ``rc.mode``,
  ``rc.oracle``, ``rc.postgres``, ``rc.write``; per-rule scratch data: ``rc.data[rule_id]``.
* Generator: ``GENERATOR_ORACLE`` / ``GENERATOR_POSTGRES`` map an expression class to ``fn(generator, node) ->
  str`` (added to the TRANSFORMS of ``tsql_dialects.OracleX`` / ``PostgresX``); ``GENERATOR_METHODS`` maps
  ``(target, method)`` for ``lateral_sql``, ``set_operation``, ``merge_sql``, ``delete_sql``, ``datatype_sql`` to
  ``fn(generator, node, base) -> str`` (``base(node)`` runs the SQLGlot method). Keys must not collide between
  modules (``tsql.py`` raises at import when two modules register the same key).
* Pre-pass (optional, P2): ``PREPASS_RULES = [Rule(id, fn)]`` with ``fn(text, tokens, rc) -> [(start, end,
  new_text)]``: edits on raw character spans of one GO batch (``end`` exclusive), applied after the core rewrites of
  ``tsql.py``. ``tokens`` come from ``tsql_dialects.TsqlX().tokenize(text)`` (inclusive ``start`` / ``end``
  offsets; strings and comments are single tokens or no tokens, so an edit never lands inside them by accident).
  Use it only for a form that SQLGlot cannot parse (for example ``DELETE .. OUTPUT .. WHERE``).
"""

from sqlglot import exp

from .tsql_base import Rule, keep_slot, number_literal, set_type, str_literal
from .tsql_names import catalogue_ident

DEFAULT_LANG = "en_US"
# O02: the PostgreSQL type of a company-dependent value by its Odoo field type (the T-SQL type of the schema is
# tsql_schema.COMPANY_TTYPE; any other field type reads as text).
COMPANY_CAST = {"float": "NUMERIC", "monetary": "NUMERIC", "integer": "INT", "many2one": "INT", "boolean": "BOOLEAN",
                "date": "DATE", "datetime": "TIMESTAMP"}
SOURCE_HOLDERS = (exp.Select, exp.Update, exp.Delete, exp.Merge, exp.Insert)


# -- which table a column reads ------------------------------------------------------------------------------------

def _sources(statement):
    """The direct table sources of one statement node: FROM / JOIN of a select, the target (and FROM / USING) of
    a write."""
    out = []
    if isinstance(statement, exp.Select):
        from_ = statement.args.get("from_")
        if from_ is not None:
            out.append(from_.this)
        out.extend(j.this for j in statement.args.get("joins") or ())
    elif isinstance(statement, (exp.Update, exp.Delete, exp.Merge, exp.Insert)):
        target = statement.this
        if isinstance(target, exp.Schema):
            target = target.this
        out.append(target)
        for key in ("from_", "using"):
            value = statement.args.get(key)
            if isinstance(value, exp.From):
                out.append(value.this)
            elif isinstance(value, list):
                out.extend(value)
            elif isinstance(value, exp.Expr):
                out.append(value)
        out.extend(j.this for j in statement.args.get("joins") or ())
        from_ = statement.args.get("from_")
        if isinstance(from_, exp.From):
            out.extend(j.this for j in from_.this.args.get("joins") or ()) if isinstance(from_.this, exp.Table) \
                else None
    return [s for s in out if isinstance(s, exp.Expr)]


def _unpivoted(source):
    """True for a table that an UNPIVOT reads: its columns are the UNPIVOT result, which Q19 builds on PostgreSQL
    from reads of the table columns (``read_form``), so O01 / O02 leave them alone."""
    return any(p.args.get("unpivot") for p in source.args.get("pivots") or ())


def _reads_table(column, info, rc):
    """True when ``column`` reads the catalogue table of ``info`` (the nearest statement that has a source of that
    name or alias; an unqualified column: a catalogue source of the nearest statement), not through an UNPIVOT
    (``_unpivoted``)."""
    table_key = info.table
    qualifier = (column.table or "").lower()
    statement = column.find_ancestor(*SOURCE_HOLDERS)
    while statement is not None:
        for source in _sources(statement):
            if qualifier:
                if (source.alias_or_name or "").lower() != qualifier:
                    continue
                return isinstance(source, exp.Table) and source.meta_get("tsql_table") == table_key \
                    and not _unpivoted(source)
            if isinstance(source, exp.Table) and source.meta_get("tsql_table") == table_key:
                return not _unpivoted(source)
        if not qualifier:
            return False
        statement = statement.find_ancestor(*SOURCE_HOLDERS)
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
    return info if _reads_table(node, info, rc) else None


# -- O01 / O02 reads -----------------------------------------------------------------------------------------------

def _extract(column, key):
    return exp.JSONExtractScalar(this=column.copy(), expression=exp.Literal.string(key))


def _company_key(rc):
    try:
        return str(int(rc.options.company))
    except (TypeError, ValueError):
        return "1"


def _read_value(node, info, rc):
    if info.jsonb_kind == "translate":
        lang = rc.options.lang or DEFAULT_LANG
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
    """The read form of an Odoo jsonb column of ``kind``; a bare select item keeps the column name as alias."""
    info = _odoo_column(node, rc)
    if info is None or info.jsonb_kind != kind or _write_target(node):
        return None
    rc.warn(warning, rule=rule, **fmt)
    value = _read_value(node, info, rc)
    if isinstance(node.parent, exp.Select) and node.arg_key == "expressions":
        alias = catalogue_ident(info.name, "postgres", "alias")
        alias.meta["tsql_raw"] = True
        return exp.Alias(this=value, alias=alias)
    return value


def read_form(node, info, rc):
    """The O01 / O02 read of ``node``, a reference to the Odoo jsonb column ``info`` that a query rule writes itself
    (Q19 builds the UNPIVOT of a table on PostgreSQL from references to its columns), with the warning of the rule;
    ``node`` itself for a column that is not translated or company-dependent."""
    if info is None or info.jsonb_kind not in ("translate", "company"):
        return node
    if info.jsonb_kind == "translate":
        rc.warn("W13", rule="O01", lang=rc.options.lang or DEFAULT_LANG)
        rc.applied("O01")
    else:
        rc.warn("W12", rule="O02", company=_company_key(rc))
        rc.applied("O02")
    return _read_value(node, info, rc)


def o01_translated_read(node, rc):
    """O01: a read of a translatable jsonb column (``product_template.name``) -> ``(col->>'<lang>')``, another
    language ``(COALESCE(col->>'<lang>', col->>'en_US'))``. W13."""
    return _read(node, rc, "translate", "O01", "W13", lang=rc.options.lang or DEFAULT_LANG)


def o02_company_read(node, rc):
    """O02: a read of a company-dependent jsonb column (``product_product.standard_price``) -> ``CAST(col->>'<company>'
    AS NUMERIC | INT | BOOLEAN | DATE | TIMESTAMP | TEXT)`` by ``ttype``. W12."""
    return _read(node, rc, "company", "O02", "W12", company=_company_key(rc))


# -- O03 writes ----------------------------------------------------------------------------------------------------

def _jsonb_key(info, rc):
    return (rc.options.lang or DEFAULT_LANG) if info.jsonb_kind == "translate" else _company_key(rc)


def _json_null():
    return exp.Cast(this=exp.Literal.string("null"), to=exp.DataType.build("JSONB"))


def _as_jsonb(value, info):
    """The jsonb value of one written value: text for a translated field, the value itself otherwise.

    jsonb_set is strict: a NULL value makes the whole column NULL, and the values of every other language or
    company are lost. A value that can be NULL at run time (any value that is not a string or number literal: a
    column, arithmetic, NULLIF, CASE, a subquery) is ``COALESCE(to_jsonb(v), 'null'::jsonb)``, and a NULL literal is
    JSON null: only the one key becomes null, as W13 / W12 say. A NOT NULL column keeps the strict form (a NULL
    literal is a NULL jsonb): the NULL then fails the NOT NULL constraint, as SQL Server fails it."""
    strict = info.nullable is False
    if isinstance(value, exp.Null):
        return exp.Cast(this=exp.Null(), to=exp.DataType.build("JSONB")) if strict else _json_null()
    literal = str_literal(value) or number_literal(value)
    if info.jsonb_kind == "translate" or str_literal(value):
        value = exp.Cast(this=value.copy(), to=exp.DataType.build("TEXT"))
    else:
        value = value.copy()
    new = exp.Anonymous(this="to_jsonb", expressions=[value])
    if literal or strict:
        return new
    return exp.Coalesce(this=new, expressions=[_json_null()])


def _set_value(column, value, info, rc):
    """``jsonb_set(COALESCE(col, '{}'::jsonb), '{<key>}', <value as jsonb>)``, in the place of the written value (its
    slot mark: a NULL value is JSON null there)."""
    target = exp.Column(this=exp.Identifier(this=info.name, quoted=info.name != info.name.lower()))
    target.meta["tsql_raw"] = True
    target.this.meta["tsql_raw"] = True
    empty = exp.Cast(this=exp.Literal.string("{}"), to=exp.DataType.build("JSONB"))
    path = exp.Literal.string("{%s}" % _jsonb_key(info, rc))
    new = exp.Anonymous(this="jsonb_set", expressions=[exp.Coalesce(this=target, expressions=[empty]), path,
                                                       _as_jsonb(value, info)])
    new.meta["tsql_raw"] = True
    return keep_slot(value, new)


def _build_value(value, info, rc):
    """``jsonb_build_object('<key>', v)`` for an INSERT value (NULL stays NULL)."""
    if isinstance(value, exp.Null):
        return value.copy()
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
        rc.warn("W13", rule="O03", lang=rc.options.lang or DEFAULT_LANG)
    else:
        rc.warn("W12", rule="O03", company=_company_key(rc))


def o03_set(node, rc):
    """O03: ``SET col = v`` (UPDATE, MERGE .. UPDATE) into a translated or company-dependent jsonb column ->
    ``jsonb_set(COALESCE(col, '{}'::jsonb), '{<lang | company>}', <value as jsonb>)`` (``_as_jsonb``);
    json/properties: R46."""
    if not (isinstance(node.parent, exp.Update) and node.arg_key == "expressions"):
        return None
    column = node.this
    info = rc.column(column) if isinstance(column, exp.Column) else None
    if info is None or info.jsonb_kind is None:
        return None
    if info.jsonb_kind == "json":
        _refuse_json(rc, node, info)
        return None
    node.set("expression", _set_value(column, node.expression, info, rc))
    _warn_write(info, rc)
    rc.applied("O03")
    return None


def _insert_columns(insert, rc):
    """[ColumnInfo | None] of the target columns of an INSERT (its column list, else the catalogue order)."""
    target = insert.this
    if isinstance(target, exp.Schema):
        table = target.this
        info = rc.table(table) if isinstance(table, exp.Table) else None
        if info is None:
            return None
        return [info.columns.get(ident.name.lower()) for ident in target.expressions]
    if isinstance(target, exp.Tuple):
        return [rc.column(c) if isinstance(c, exp.Column) else None for c in target.expressions]
    info = rc.table(target) if isinstance(target, exp.Table) else None
    return list(info.columns.values()) if info is not None else None


def _wrap_row(items, columns, rc):
    for index, item in enumerate(list(items)):
        info = columns[index] if index < len(columns) else None
        if info is None or info.jsonb_kind is None:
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


def _select_branches(query):
    if isinstance(query, exp.SetOperation):
        return _select_branches(query.this) + _select_branches(query.expression)
    if isinstance(query, exp.Subquery):
        return _select_branches(query.this)
    return [query] if isinstance(query, exp.Select) else []


PACKED_INSIDE = ("internal: the jsonb value of column %s is packed inside a source that merges or orders its rows by "
                 "it (the conversion point gave the source no boundary)")


def _packed_inside(source, columns):
    """The first jsonb column (``ColumnInfo``) whose value ``source`` merges or
    orders by before O03 would pack it (a UNION without ALL, INTERSECT, EXCEPT or DISTINCT, an ORDER BY that names
    its position), or None. The conversion point puts such a source inside the boundary
    (``tsql_expr._write_boundary``), so the only rows that O03 packs are the wb_ columns of the completed source; the
    ORDER BY of the boundary itself names those wb_ columns (the text), not the packed select item."""
    from . import tsql_expr
    query = tsql_expr._setop_operand(source)
    packed = [i for i, c in enumerate(columns) if c is not None and c.jsonb_kind is not None]
    if not packed:
        return None
    dedup, _, orders = tsql_expr._merges_or_limits(query)
    if dedup:
        return columns[packed[0]]
    from_ = query.args.get("from_") if isinstance(query, exp.Select) else None
    view = from_.this if from_ is not None else None
    if isinstance(view, exp.Subquery) and view.alias == tsql_expr.BOUNDARY and not query.args.get("joins"):
        return None
    for order_by, first in orders:
        names = [(i.alias_or_name or "").lower() for i in first.expressions]
        for ordered in order_by.expressions:
            position = tsql_expr._order_position(ordered.this, first, names)
            if position in packed:
                return columns[position]
    return None


def o03_insert(node, rc):
    """O03: INSERT (also MERGE .. INSERT) into a translated or company-dependent jsonb column ->
    ``jsonb_build_object('<lang | company>', v)`` per row of VALUES or per select branch; json/properties: R46.
    the packing belongs to the completed source query, after T03 to T05. The
    conversion point decides it: a source that merges or orders its rows by a jsonb value gets the C1 boundary
    there, and this rule packs only the select of that boundary. A jsonb value still inside such a source is
    refused (R25 internal): there DISTINCT, UNION and ORDER BY would compare jsonb, not the case-insensitive text."""
    columns = _insert_columns(node, rc)
    if not columns or not any(c is not None and c.jsonb_kind is not None for c in columns):
        return None
    source = node.expression
    if isinstance(source, exp.Values):
        for row in source.expressions:
            _wrap_row(row.expressions if isinstance(row, exp.Tuple) else [row], columns, rc)
    elif isinstance(source, exp.Tuple):
        _wrap_row(source.expressions, columns, rc)
    elif isinstance(source, exp.Query):
        branches = _select_branches(source)
        if not branches or any(any(isinstance(i, exp.Star) for i in b.expressions) for b in branches):
            rc.refuse("R25", node=node, detail="INSERT .. SELECT * into a table with Odoo JSON columns")
            return None
        inside = _packed_inside(source, columns)
        if inside is not None:
            rc.refuse("R25", node=node, detail=PACKED_INSIDE % inside.name)
            return None
        for branch in branches:
            _wrap_row(branch.expressions, columns, rc)
    else:
        rc.refuse("R25", node=node, detail="this INSERT form into a table with Odoo JSON columns")
    return None


EXPR_RULES = [
    Rule("O01", o01_translated_read, nodes=(exp.Column,), targets=("postgres",), name="Odoo translated values"),
    Rule("O02", o02_company_read, nodes=(exp.Column,), targets=("postgres",), name="Odoo company values"),
    Rule("O03", o03_set, nodes=(exp.EQ,), targets=("postgres",), modes=("write",), name="Odoo JSON writes"),
    Rule("O03", o03_insert, nodes=(exp.Insert,), targets=("postgres",), modes=("write",), name="Odoo JSON writes"),
]

GENERATOR_ORACLE = {}
GENERATOR_POSTGRES = {}
GENERATOR_METHODS = {}
