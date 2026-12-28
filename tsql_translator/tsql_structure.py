from sqlglot import exp
from sqlglot.tokens import TokenType

from . import tsql_binding
from . import tsql_dialects
from . import tsql_names
from .tsql_base import REFUSAL_VARIANTS, build_type, str_literal, user_function
from .tsql_batch import _batch_tokens, _command_refusal, _global_name
from .tsql_catalogue import database_functions
from .tsql_nodes import int_value
from .tsql_types import kind_of
from .tsql_variable_folds import _number

REFUSED_FUNCTIONS = {"CHECKSUM": "R34", "BINARY_CHECKSUM": "R34", "CHECKSUM_AGG": "R34",
                     "SCOPE_IDENTITY": "R22", "IDENT_CURRENT": "R22", "IDENTITY": "R24"}
ALLOWED_GLOBALS = {"DATEFIRST", "VERSION", "SERVERNAME"}
XML_METHODS = {"query": 1, "value": 2, "exist": 1, "nodes": 1, "modify": 1}
XML_METHOD_DETAIL = ("the xml method %s() has no translation; read the xml in the program, or write the query in the "
                     "target SQL")
WRITE_METHOD_DETAIL = ("SET column.WRITE(..) has no translation; write the whole new value, for example SET column = "
                       "STUFF(column, ..)")
METHOD_DETAIL = "the method %s() of a value has no translation; write the query in the target SQL"
SYS_SHIMS = {"tables", "views", "objects", "columns", "schemas"}
WRITE_KINDS = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.TruncateTable, exp.Create, exp.Alter, exp.Drop)

DDL_KINDS = {exp.Create: ("TABLE", "VIEW", "INDEX", "CLUSTERED INDEX", "NONCLUSTERED INDEX", "SEQUENCE"),
             exp.Alter: ("TABLE",), exp.Drop: ("TABLE", "VIEW", "SEQUENCE")}
TARGET_DDL_WORDS = {"materialized": "MATERIALIZED", "temporary": "TEMPORARY", "concurrently": "CONCURRENTLY"}


def _reduce_use(statement, rc):
    name = statement.this.name if statement.this is not None else ""
    schema = rc.schema
    if schema is None or schema.failed or not schema.home:
        if rc.postgres:
            rc.refuse("R12")
        rc.refuse("R25", detail="USE needs the schema of the target")
        return
    if name.lower() == schema.home.lower():
        rc.data.pop("use_link", None)
        rc.applied("B03")
        return
    if rc.postgres:
        rc.refuse("R12")
        return
    if schema.link_of(name) is None:
        rc.refuse("R25", detail="database %s is not a database of the catalogue" % name)
        return
    rc.data["use_link"] = name
    rc.applied("B03")


# -- structural B rules, N05, P5 refuse scan, P6 mode check ---------------------------------------------------

def structural(root, rc):
    """B05/B06 hints and OPTION (W04), N05, the B03 link of USE, the SET ROWCOUNT limit of B02."""
    _drop_hints(root, rc)
    _warn_dropped_sets(rc)
    tsql_names.n05_string_alias(root, rc)
    _mark_default_keyword(root)
    _apply_use_link(root, rc)
    root = _select_into_set(root, rc)
    apply_rowcount(root, rc)
    return _without_parentheses(root) if rc.oracle else root


def _without_parentheses(root):
    while isinstance(root, exp.Subquery) and not any(value for key, value in root.args.items() if key != "this"):
        comments, root = root.comments, root.this.pop()
        root.add_comments(comments)
    return root


def _drop_hints(root, rc):
    hints = list(rc.data.get("hints", []))
    if rc.enabled("B05"):
        for table in root.find_all(exp.Table):
            if table.args.get("hints"):
                hints.append(", ".join(h.sql(dialect="tsql") for h in table.args["hints"]))
                table.set("hints", None)
                rc.applied("B05")
        for join in root.find_all(exp.Join):
            if join.args.get("hint"):
                hints.append("%s JOIN" % join.args["hint"])
                join.set("hint", None)
                rc.applied("B05")
    if rc.enabled("B06"):
        for node in [root] + list(root.find_all(exp.Select, exp.SetOperation)):
            if node.args.get("options"):
                hints.append("OPTION (%s)" % ", ".join(o.sql(dialect="tsql") for o in node.args["options"]))
                rc.data.update({"max_recursion": int_value(option.args.get("expression")) for option in
                                node.args["options"] if option.name.upper() == "MAXRECURSION"})
                node.set("options", None)
                rc.applied("B06")
    if hints:
        rc.warn("W04", rule="B05" if "B05" in rc.rules else "B06", hints="; ".join(dict.fromkeys(hints)))


def _warn_dropped_sets(rc):
    if rc.data.get("dropped_sets"):
        rc.warn("W29", rule="B02", options="; ".join(dict.fromkeys(rc.data["dropped_sets"])))


def _mark_default_keyword(root):
    for column in list(root.find_all(exp.Column)):
        # DEFAULT is a keyword in T-SQL (a column named default must be bracketed): SET c = DEFAULT, VALUES
        if column.name.upper() == "DEFAULT" and not column.table and isinstance(column.this, exp.Identifier) \
                and not column.this.args.get("quoted"):
            keyword = exp.Var(this="DEFAULT")
            keyword.meta["tsql_raw"] = True
            column.replace(keyword)


CATALOGUE_SCHEMAS = {"sys", "information_schema"}


def alias_targets(root):
    return {id(target) for write in root.find_all(exp.Update, exp.Delete) for target in _write_targets(write)
            if not target.alias and not target.args.get("db") and not target.args.get("catalog")
            and target.name.lower() in {t.alias.lower() for t in _own_from_tables(write)}}


def linked_tables(root):
    aliases = alias_targets(root)
    return [table for table in root.find_all(exp.Table) if table.name and not table.args.get("catalog")
            and (table.args.get("db") is not None or not (id(table) in aliases or tsql_binding.cte_of(table)))]


def in_database(node, database):
    tables = linked_tables(node)
    if database_functions(node) or any(table.db.lower() in CATALOGUE_SCHEMAS for table in tables):
        return False
    for table in tables:
        _name_database(table, database)
    return True


def _name_database(table, database):
    table.set("catalog", exp.to_identifier(database))
    if table.args.get("db") is None:
        table.set("db", exp.to_identifier("dbo"))


def _apply_use_link(root, rc):
    link = rc.data.get("use_link")
    if not link:
        return
    for node, name in database_functions(root):
        rc.refuse("R25", node=node, detail="%s after USE %s: the translation reads the home database" % (name, link))
    for table in linked_tables(root):
        if table.db.lower() in CATALOGUE_SCHEMAS:
            rc.refuse("R25", node=table, detail="the catalogue view %s.%s after USE %s: the translation reads the "
                                                "views of the home database" % (table.db, table.name, link))
        _name_database(table, link)


TOP_COUNT_DETAIL = "a TOP count of a %s value raises Msg 1060 on SQL Server (the count must be an integer)"


def apply_rowcount(query, rc, **where):
    rowcount = rc.session.get("rowcount")
    if not rowcount or not isinstance(query, (exp.Select, exp.SetOperation, exp.Subquery)):
        return
    while isinstance(query, exp.Subquery) and not any(query.args.get(k) for k in ("order", "limit", "offset")):
        query = query.this
    limit = query.args.get("limit")
    if limit is None:
        query.set("limit", exp.Limit(expression=exp.Literal.number(rowcount)))
        rc.applied("B02")
        return
    count = _number(limit.expression) if isinstance(limit, exp.Limit) and not limit.args.get("limit_options") else None
    counted = kind_of(limit.expression) if count is not None else None
    if count is not None and counted != "int":
        rc.refuse("R25", detail=TOP_COUNT_DETAIL % counted, **(where or {"node": limit}))
    elif count is None or count < 0 or count != int(count):
        rc.refuse("R25", detail="SET ROWCOUNT with TOP PERCENT, WITH TIES or an expression", **where)
    else:
        limit.set("expression", exp.Literal.number(min(rowcount, int(count))))
    rc.applied("B02")


def _select_into_set(root, rc):
    if not rc.write or not isinstance(root, exp.SetOperation):
        return root
    first = root
    while isinstance(first, exp.SetOperation):
        first = first.this
    into = first.args.get("into") if isinstance(first, exp.Select) else None
    for query in root.find_all(exp.Select):
        if query.args.get("into") is not None and query is not first:
            rc.refuse("R25", node=query, detail="INTO after the first query of a set operation (SQL Server Msg 196)")
    if into is None:
        return root
    for item in first.expressions:
        if not isinstance(item, (exp.Alias, exp.Column, exp.Star)):
            rc.refuse("R25", node=item, detail="a column without a name in a SELECT INTO (SQL Server Msg 1038)")
    for ordered in root.args["order"].expressions if root.args.get("order") is not None else ():
        if not isinstance(ordered.this, (exp.Column, exp.Literal)):
            rc.refuse("R25", node=ordered, detail="an expression in the ORDER BY of a set operation (SQL Server Msg "
                                                  "104: the items must be in the select list)")
    first.set("into", None)
    outer = exp.Select(expressions=[exp.Star()], into=into)
    outer.meta[tsql_binding.SET_WRAPPER] = True
    for key in ("with_", "order", "limit", "offset"):
        value = root.args.get(key)
        root.set(key, None)
        outer.set(key, value)
    alias = exp.TableAlias(this=exp.to_identifier("u_"))
    outer.set("from_", exp.From(this=exp.Subquery(this=root, alias=alias)))
    return outer


def _is_for_xml_idiom(select):
    """S14: STUFF((SELECT ',' + col .. FOR XML PATH('')), 1, 1, '')."""
    for_ = select.args.get("for_") or select.args.get("for")
    items = for_ if isinstance(for_, list) else [for_]
    text = " ".join(i.sql(dialect="tsql").upper() for i in items if isinstance(i, exp.Expr))
    if "JSON" in text or "PATH('')" not in text.replace(" ", "") or any(
            w in text for w in ("ROOT", "ELEMENTS", "RAW", "AUTO", "EXPLICIT")):
        return False
    if len(select.expressions) != 1 or isinstance(select.expressions[0], exp.Alias):
        return False
    node = select.parent
    for _ in range(4):  # Subquery, then .value('.', ..) of the TYPE form, then STUFF
        if node is None or isinstance(node, exp.Stuff):
            break
        node = node.parent
    return isinstance(node, exp.Stuff)


def written_check(node, rc):
    """P5, A function name that the user wrote without a schema and that
    SQL Server does not have (NVL, LENGTH, SUBSTR, CEIL, CURRENT_TIMESTAMP() ..: the parser mark
    ``tsql_dialects.WRITTEN``) raises on SQL Server (Msg 195 or the measured syntax error), while the target has
    a function of that name: R25 with the SQL Server error. A table source (a table-valued function in FROM or
    APPLY) keeps its present handling. The names that the pre-pass writes (``tsql_dialects.PREPASS_FUNCTIONS``:
    FORMAT renamed TSQLX_FORMAT by D18, the XML .value of S14) are a rule's; ``_prepass_batch`` refuses them when
    the user wrote them. A call with an argument count that SQL Server rejects (``tsql_dialects.arity_refusal``)
    and an ODBC escape whose translation is not measured (``tsql_dialects.odbc_refusal``) are R25 too."""
    if isinstance(node.parent, (exp.Table, exp.Lateral)):
        return
    for space, name in tsql_dialects.written_names(node):
        if not tsql_dialects.sqlserver_has(space, name) and name not in tsql_dialects.PREPASS_FUNCTIONS:
            rc.refuse("R25", node=node, detail=tsql_dialects.sqlserver_refusal(space, name))
            return
        if space == "odbc" and name not in tsql_dialects.SQLSERVER_ODBC_EQUAL:
            rc.refuse("R25", node=node, detail=tsql_dialects.odbc_refusal(name))
            return
        refusal = tsql_dialects.arity_refusal(name, tsql_dialects.written_arguments(node, space, name)) \
            if space == "call" else None
        if refusal is not None:
            rc.refuse("R25", node=node, detail=refusal)
            return


def _global_position(name, rc):
    offset, offsets = rc.data.get("line_offset", 0), rc.data.get("batch_offsets") or []
    tokens = _batch_tokens(offsets.index(offset), rc) if offset in offsets else []
    for first, second, word in zip(tokens, tokens[1:], tokens[2:]):
        if first.token_type == second.token_type == TokenType.PARAMETER and (word.text or "").upper() == name:
            return {"line": word.line + offset, "col": word.col}
    return {}


def _method_refusal(dot):
    name, owner = dot.expression.name, dot.this
    if isinstance(owner, exp.Dot):
        owner = owner.expression
    assigned = isinstance(dot.parent, exp.Update)
    if assigned and name.upper() == "WRITE":
        return WRITE_METHOD_DETAIL
    arguments = dot.expression.expressions
    if len(arguments) == XML_METHODS.get(name.lower()) and all(map(str_literal, arguments)) \
            and owner.name.lower() != "dbo":
        return XML_METHOD_DETAIL % name
    return METHOD_DETAIL % name if assigned or not isinstance(owner, exp.Identifier) else None


def _refuse_for(node, rc):
    clause = node.args.get("for_")
    variant = "R31_%s" % str(clause.args.get("kind") or "").lower() if isinstance(clause, exp.ForClause) else None
    rc.refuse("R31", message=REFUSAL_VARIANTS[variant] if variant in REFUSAL_VARIANTS else None, node=node)


def refuse_scan(root, rc):
    """P5: the refusals that read the tree (and V02). A four-part name is R11 here, before the edge pass
    refuses the unknown types of its columns (R25). Each function node first goes through
    ``written_check``."""
    for node in list(root.walk()):
        written_check(node, rc)
        if isinstance(node, exp.Command):
            rc.refuse(_command_refusal(node), detail="a part of this statement has no translation")
        elif isinstance(node, exp.Execute):
            rc.refuse("R04")
        elif isinstance(node, exp.Table):
            name = node.name or ""
            ident = node.this
            if isinstance(ident, exp.Dot):
                rc.refuse("R11", node=node)
            if name.startswith("#") or (isinstance(ident, exp.Identifier)
                                        and (ident.args.get("temporary") or ident.args.get("global_"))):
                rc.refuse("R05", node=node)
            if isinstance(ident, exp.Anonymous) and ident.name.upper() not in tsql_binding.FUNCTIONS:
                rc.refuse("R25", node=node, detail="the table function %s has no translation; read a table or a view, "
                                                   "or write the query in the target SQL" % ident.name)
            if (node.db or "").lower() == "sys" and name.lower() not in SYS_SHIMS:
                rc.refuse("R32", node=node)
        elif isinstance(node, exp.Lateral) and isinstance(node.this, exp.Dot) and node.this.this.name.lower() == "sys":
            rc.refuse("R32", node=node)
        elif isinstance(node, exp.Parameter) and _global_name(node) is not None:
            name = _global_name(node)
            if name == "DATEFIRST" and rc.enabled("V02"):
                value = exp.Literal.number(rc.session["datefirst"])
                value.type = build_type("int")
                value.meta["tsql_type"] = True
                value.meta["tsql_v02_value"] = True
                node.replace(value)
                rc.applied("V02")
            elif name == "IDENTITY":
                rc.refuse("R22", **_global_position(name, rc))
            elif name not in ALLOWED_GLOBALS:
                rc.refuse("R23", **_global_position(name, rc))
        elif isinstance(node, exp.Dot) and isinstance(node.expression, exp.Func):
            detail = _method_refusal(node)
            if detail is not None:
                rc.refuse("R25", node=node, detail=detail)
        elif isinstance(node, exp.Anonymous) and not user_function(node):
            rid = REFUSED_FUNCTIONS.get((node.name or "").upper())
            if rid:
                rc.refuse(rid, node=node)
        elif isinstance(node, exp.Rand) and node.this is not None:
            rc.refuse("R35", node=node)
        elif isinstance(node, exp.Select):
            if (node.args.get("for_") or node.args.get("for")) and not _is_for_xml_idiom(node):
                _refuse_for(node, rc)
            into = node.args.get("into")
            if into is not None and (into.find(exp.Table) is not None
                                     and (into.find(exp.Table).name or "").startswith("#")):
                rc.refuse("R05", node=node)
            limit = node.args.get("limit")
            options = limit.args.get("limit_options") if isinstance(limit, exp.Limit) else None
            if options is not None and options.args.get("with_ties") and not node.args.get("order"):
                rc.refuse("R15", node=node)
        elif isinstance(node, (exp.SetOperation, exp.Subquery)) and node.args.get("for_"):
            _refuse_for(node, rc)
        elif isinstance(node, (exp.Update, exp.Delete)) and node.args.get("limit") is not None:
            rc.refuse("R16", node=node)
        elif isinstance(node, exp.NextValueFor) and node.args.get("order"):
            rc.refuse("R21", node=node)
        elif isinstance(node, (exp.BitwiseLeftShift, exp.BitwiseRightShift)):
            # SQL Server 2022 shifts within the bit width of the left operand (1 << 32 is 0, 255 of a tinyint
            # << 1 is 254) and shifts a negative value as unsigned (-8 >> 1 is 2147483644); Oracle has no shift
            # operator and PostgreSQL shifts by the count modulo the width, with the sign
            rc.refuse("R25", node=node, detail="the operator %s has no translation (SQL Server shifts within the "
                                               "bit width of the left operand)"
                      % ("<<" if isinstance(node, exp.BitwiseLeftShift) else ">>"))


def mode_check(root, rc):
    """P6: Read runs a query only; Write runs a change or DDL (R48). W14 for Oracle DDL / TRUNCATE / SELECT INTO."""
    select_into = isinstance(root, exp.Select) and root.args.get("into") is not None
    if not rc.write:
        # a SELECT .. INTO anywhere in the tree (the first branch of a UNION too) makes a table
        if not isinstance(root, exp.Query) or select_into \
                or any(s.args.get("into") is not None for s in root.find_all(exp.Select)):
            rc.refuse("R48", node=root)
        return
    if not (isinstance(root, WRITE_KINDS) or select_into):
        rc.refuse("R48", message=REFUSAL_VARIANTS["R48_write"])
    if isinstance(root, tuple(DDL_KINDS)):
        _ddl_check(root, rc)
    if rc.oracle and (select_into or isinstance(root, (exp.TruncateTable, exp.Create, exp.Alter, exp.Drop))):
        for table in root.find_all(exp.Table):
            if rc.schema is not None and rc.schema.link_of(table.catalog) is not None and (
                    _made_or_dropped(table) or isinstance(table.parent, (exp.Index, exp.TruncateTable))):
                rc.refuse("R25", node=table, detail="DDL, TRUNCATE or SELECT INTO on the linked database %s (Oracle "
                                                    "ORA-02021); connect to that database" % table.catalog)
        rc.warn("W14")


def _ddl_check(root, rc):
    verb, kind = type(root).__name__.upper(), str(root.args.get("kind") or "").upper()
    if (verb, kind) == ("ALTER", "VIEW"):
        rc.refuse("R25", node=root, detail="ALTER VIEW (the targets have no such statement); write CREATE OR ALTER "
                                           "VIEW")
    if kind not in DDL_KINDS[type(root)]:
        rc.refuse("R25", node=root, detail="%s %s has no translation; write the statement in the target SQL"
                                           % (verb, kind))
    if root.args.get("clustered") is not None:
        rc.refuse("R25", node=root, detail="CREATE COLUMNSTORE INDEX has no translation; the targets have no such "
                                           "index")
    words = [word for key, word in TARGET_DDL_WORDS.items() if root.args.get(key)]
    if isinstance(root, exp.Create) and kind != "VIEW" and root.args.get("replace"):
        words.append("OR ALTER")
    if words:
        rc.refuse("R25", node=root, detail="%s %s with %s (SQL Server raises a syntax error, Msg 102 or 156)"
                                           % (verb, kind, " ".join(words)))
    if rc.oracle and isinstance(root, exp.Drop) and len(root.args.get("tables") or ()) > 1:
        rc.refuse("R25", node=root, detail="DROP %s of more than one object (Oracle drops one); write one statement "
                                           "for each" % kind)


# -- P7 types -------------------------------------------------------------------------------------------------

def _write_targets(write):
    """The target tables of an UPDATE (``this``) or a DELETE (``tables`` of ``DELETE a FROM ..``, else ``this``)."""
    if isinstance(write, exp.Delete) and write.args.get("tables"):
        return [t for t in write.args["tables"] if isinstance(t, exp.Table)]
    return [write.this] if isinstance(write.this, exp.Table) else []


def _own_from_tables(write):
    """The tables with an alias of the write's own FROM (``UPDATE .. FROM t a JOIN ..``, ``DELETE a FROM t a``): its
    FROM and JOIN tables, not a table of a subquery, a derived table or a CTE body, whose aliases SQL Server does
    not see from the target."""
    source = write.args.get("from_") if isinstance(write, exp.Update) else (
        write.this if isinstance(write, exp.Delete) and write.args.get("tables") else None)
    if not isinstance(source, exp.Expr):  # DELETE t WHERE ..: tables [t], this False
        return
    for table in source.find_all(exp.Table):
        node = table.parent
        while node is not None and node is not write and not isinstance(
                node, (exp.Select, exp.SetOperation, exp.Subquery, exp.CTE)):
            node = node.parent
        if node is write and table.alias:
            yield table


def _own_from_aliases(write, rc):
    """{lower alias: TableInfo} of the catalogue tables of the write's own FROM."""
    aliases = {}
    for table in _own_from_tables(write):
        info = rc.schema.table(table.catalog or None, table.db or None, table.name)
        if info is not None:
            aliases.setdefault(table.alias.lower(), info)
    return aliases


def _resolve_tables(root, rc):
    """meta["tsql_table"] on every catalogue table of the statement; returns the names not found. The target of
    ``UPDATE o .. FROM orders o`` and ``DELETE a FROM t a`` is an alias of a FROM table of that write; any other
    target is the catalogue table of its name."""
    missing = []
    for write in root.find_all(exp.Update, exp.Delete):
        aliases = _own_from_aliases(write, rc)
        for table in _write_targets(write):
            if not table.args.get("db") and not table.args.get("catalog") and not table.alias \
                    and table.name.lower() in aliases:
                table.meta["tsql_table"] = aliases[table.name.lower()].key
                table.meta["tsql_target_alias"] = True
    for table in root.find_all(exp.Table):
        if isinstance(table.this, exp.Dot) or not table.name or table.meta_get("tsql_target_alias"):
            continue
        if tsql_binding.cte_of(table) is not None:
            continue
        if _made_or_dropped(table):
            # the object that the statement makes, drops or changes (DDL), or SELECT .. INTO
            _name_existing(table, rc)
            continue
        catalog = table.catalog or None
        db = table.db or None
        info = rc.schema.table(catalog, db, table.name)
        if info is not None:
            table.meta["tsql_table"] = info.key if info.synonym is None else (
                (catalog or rc.schema.home).lower(), (db or "dbo").lower(), table.name.lower())
        else:
            missing.append(".".join(p for p in (catalog, db, table.name) if p))
    return missing


def _name_existing(table, rc):
    change = table.find_ancestor(exp.Drop, exp.Alter)
    kind = str(change.args.get("kind") or "").upper() if change is not None else ""
    if kind not in ("TABLE", "VIEW"):
        return
    info = rc.schema.table(table.catalog or None, table.db or None, table.name)
    if info is None or info.synonym is not None:
        return
    found = "TABLE" if (info.kind or "").upper() in ("TABLE", "") else "VIEW"
    if found != kind:
        rc.refuse("R25", node=table, detail="%s %s of the %s %s (SQL Server Msg %s)" % (
            type(change).__name__.upper(), kind, found.lower(), info.name,
            "3705" if isinstance(change, exp.Drop) else "4909"))
    table.meta["tsql_table"] = info.key


def _made_or_dropped(table):
    parent = table.parent
    if isinstance(parent, exp.Schema):
        parent = parent.parent
    if isinstance(parent, exp.Drop):
        return True
    return isinstance(parent, (exp.Into, exp.Create, exp.Alter)) and (parent.this is table
                                                                      or parent.this is table.parent)
