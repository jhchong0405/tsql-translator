import re

from sqlglot import exp

from .tsql_base import REFUSAL_VARIANTS, is_star, keep_slot, literal_text, set_type, tsql_name, unwrap_query
from .tsql_binding import order_alias
from .tsql_names import regclass_part
from .tsql_nodes import PLACE_ARGS, _ident, _shim, _swap, _template, keep_place
from .tsql_outputs import _leftmost_select, _select_sources, _source_name

# == Q rules ======================================================================================================

# -- Q20 / Q21: catalogue views -----------------------------------------------------------------------------------

OWN = "SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA')"
OWN_ID = "TO_NUMBER(SYS_CONTEXT('USERENV', 'CURRENT_SCHEMAID'))"


def _lower_name(column):
    """Plain (all upper-case) Oracle names show in lower case, so ``WHERE TABLE_NAME = 'orders'`` works."""
    return "CASE WHEN %s = UPPER(%s) THEN LOWER(%s) ELSE %s END" % (column, column, column, column)


ORACLE_SHIMS = {
    ("information_schema", "tables"):
        "SELECT SYS_CONTEXT('USERENV', 'DB_NAME') AS table_catalog, %s AS table_schema, %s AS table_name, "
        "'BASE TABLE' AS table_type FROM all_tables WHERE owner = %s UNION ALL SELECT SYS_CONTEXT('USERENV', "
        "'DB_NAME'), %s, %s, 'VIEW' FROM all_views WHERE owner = %s"
        % (_lower_name("owner"), _lower_name("table_name"), OWN, _lower_name("owner"), _lower_name("view_name"), OWN),
    ("information_schema", "views"):
        "SELECT SYS_CONTEXT('USERENV', 'DB_NAME') AS table_catalog, %s AS table_schema, %s AS table_name, text_vc AS "
        "view_definition FROM all_views WHERE owner = %s" % (_lower_name("owner"), _lower_name("view_name"), OWN),
    ("information_schema", "columns"):
        "SELECT SYS_CONTEXT('USERENV', 'DB_NAME') AS table_catalog, %s AS table_schema, %s AS table_name, %s AS "
        "column_name, column_id AS ordinal_position, CASE nullable WHEN 'Y' THEN 'YES' ELSE 'NO' END AS is_nullable, "
        "LOWER(data_type) AS data_type, CASE WHEN char_length > 0 THEN char_length END AS "
        "character_maximum_length, data_precision AS "
        "numeric_precision, data_scale AS numeric_scale FROM all_tab_columns WHERE owner = %s"
        % (_lower_name("owner"), _lower_name("table_name"), _lower_name("column_name"), OWN),
    ("information_schema", "routines"):
        "SELECT %s AS routine_schema, %s AS routine_name, object_type AS routine_type FROM all_procedures WHERE owner "
        "= %s AND object_type IN ('PROCEDURE', 'FUNCTION')" % (_lower_name("owner"), _lower_name("object_name"), OWN),
    ("sys", "objects"):
        "SELECT object_id, %s AS name, %s AS schema_id, CASE object_type WHEN 'TABLE' THEN 'U' WHEN 'VIEW' THEN 'V' "
        "WHEN 'PROCEDURE' THEN 'P' WHEN 'FUNCTION' THEN 'FN' WHEN 'SEQUENCE' THEN 'SO' WHEN 'TRIGGER' THEN 'TR' ELSE "
        "'X' END AS type, created AS create_date, last_ddl_time AS modify_date FROM all_objects WHERE owner = %s"
        % (_lower_name("object_name"), OWN_ID, OWN),
    ("sys", "tables"):
        "SELECT object_id, %s AS name, %s AS schema_id, created AS create_date, last_ddl_time AS modify_date FROM "
        "all_objects WHERE owner = %s AND object_type = 'TABLE'" % (_lower_name("object_name"), OWN_ID, OWN),
    ("sys", "views"):
        "SELECT object_id, %s AS name, %s AS schema_id, created AS create_date, last_ddl_time AS modify_date FROM "
        "all_objects WHERE owner = %s AND object_type = 'VIEW'" % (_lower_name("object_name"), OWN_ID, OWN),
    ("sys", "columns"):
        "SELECT o.object_id, %s AS name, tc.column_id, CASE tc.nullable WHEN 'Y' THEN 1 ELSE 0 END AS is_nullable "
        "FROM all_tab_columns tc JOIN all_objects o ON o.owner = tc.owner AND o.object_name = tc.table_name AND "
        "o.object_type IN ('TABLE', 'VIEW') WHERE tc.owner = %s" % (_lower_name("tc.column_name"), OWN),
    ("sys", "schemas"):
        "SELECT user_id AS schema_id, %s AS name FROM all_users" % _lower_name("username"),
}
PG_NOT_SYSTEM = "NOT IN ('pg_catalog', 'information_schema')"
# The INFORMATION_SCHEMA constraint views are built from pg_constraint with the SQL Server rows: the information_schema
# views of PostgreSQL show a constraint only to the table owner (CONSTRAINT_COLUMN_USAGE) or to a role with a write
# privilege (TABLE_CONSTRAINTS, REFERENTIAL_CONSTRAINTS), and CONSTRAINT_COLUMN_USAGE lists the referenced columns
# of a FOREIGN KEY under the referenced table. SQL Server shows the constraints of every table on which the user has a
# permission (also SELECT only, as the PostgreSQL role) and lists the referencing columns. NOT NULL is no constraint on SQL
# Server (PostgreSQL 18 keeps it in pg_constraint as contype 'n'), an EXCLUDE (contype 'x') has no SQL Server
# equivalent: both are left out.
PG_CONSTRAINT_ROWS = (
    "c.oid = k.conrelid AND n.oid = c.relnamespace AND c.relkind IN ('r', 'p') AND n.nspname <> "
    "'information_schema' AND n.nspname NOT LIKE 'pg\\_%' AND (pg_has_role(c.relowner, 'USAGE') OR "
    "has_table_privilege(c.oid, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER') OR "
    "has_any_column_privilege(c.oid, 'SELECT, INSERT, UPDATE, REFERENCES'))")
PG_CONSTRAINT_NAME = ("current_database()::text AS constraint_catalog, n.nspname::text AS constraint_schema, "
                      "k.conname::text AS constraint_name")
PG_TABLE_NAME = ("current_database()::text AS table_catalog, n.nspname::text AS table_schema, c.relname::text AS "
                 "table_name")
PG_KEY_COLUMNS = (
    "SELECT %s FROM pg_catalog.pg_constraint AS k, pg_catalog.pg_class AS c, pg_catalog.pg_namespace AS n, "
    "pg_catalog.pg_attribute AS a WHERE a.attrelid = k.conrelid AND a.attnum = ANY(k.conkey) AND %s AND ")
PG_FK_RULE = ("CASE %s WHEN 'c' THEN 'CASCADE' WHEN 'n' THEN 'SET NULL' WHEN 'd' THEN 'SET DEFAULT' ELSE 'NO ACTION' "
              "END AS %s")
PG_SHIMS = {
    ("information_schema", "tables"):
        "SELECT table_catalog, table_schema, table_name, table_type FROM information_schema.tables WHERE table_schema "
        + PG_NOT_SYSTEM,
    ("information_schema", "views"):
        "SELECT table_catalog, table_schema, table_name, view_definition, check_option, is_updatable FROM "
        "information_schema.views WHERE table_schema " + PG_NOT_SYSTEM,
    ("information_schema", "columns"):
        "SELECT table_catalog, table_schema, table_name, column_name, ordinal_position, column_default, is_nullable, "
        "data_type, character_maximum_length, character_octet_length, numeric_precision, numeric_precision_radix, "
        "numeric_scale, datetime_precision, character_set_catalog, character_set_schema, character_set_name, "
        "collation_catalog, collation_schema, collation_name, domain_catalog, domain_schema, domain_name FROM "
        "information_schema.columns WHERE table_schema " + PG_NOT_SYSTEM,
    ("information_schema", "routines"):
        "SELECT specific_catalog, specific_schema, specific_name, routine_catalog, routine_schema, routine_name, "
        "routine_type, module_catalog, module_schema, module_name, udt_catalog, udt_schema, udt_name, data_type, "
        "character_maximum_length, character_octet_length, collation_catalog, collation_schema, collation_name, "
        "character_set_catalog, character_set_schema, character_set_name, numeric_precision, "
        "numeric_precision_radix, numeric_scale, datetime_precision, interval_type, interval_precision, "
        "type_udt_catalog, type_udt_schema, type_udt_name, scope_catalog, scope_schema, scope_name, "
        "maximum_cardinality, dtd_identifier, routine_body, routine_definition, external_name, external_language, "
        "parameter_style, is_deterministic, sql_data_access, is_null_call, sql_path, schema_level_routine, "
        "max_dynamic_result_sets, is_user_defined_cast, is_implicitly_invocable, created, last_altered FROM "
        "information_schema.routines WHERE routine_schema " + PG_NOT_SYSTEM,
    ("information_schema", "key_column_usage"): PG_KEY_COLUMNS % (
        PG_CONSTRAINT_NAME + ", " + PG_TABLE_NAME + ", a.attname::text AS column_name, array_position(k.conkey, "
        "a.attnum) AS ordinal_position", "k.contype IN ('p', 'u', 'f')") + PG_CONSTRAINT_ROWS,
    ("information_schema", "table_constraints"):
        "SELECT " + PG_CONSTRAINT_NAME + ", " + PG_TABLE_NAME + ", CASE k.contype WHEN 'p' THEN 'PRIMARY KEY' WHEN "
        "'u' THEN 'UNIQUE' WHEN 'f' THEN 'FOREIGN KEY' ELSE 'CHECK' END AS constraint_type, CASE WHEN k.condeferrable "
        "THEN 'YES' ELSE 'NO' END AS is_deferrable, CASE WHEN k.condeferred THEN 'YES' ELSE 'NO' END AS "
        "initially_deferred FROM "
        "pg_catalog.pg_constraint AS k, pg_catalog.pg_class AS c, pg_catalog.pg_namespace AS n WHERE k.contype IN "
        "('p', 'u', 'f', 'c') AND " + PG_CONSTRAINT_ROWS,
    ("information_schema", "referential_constraints"):
        "SELECT " + PG_CONSTRAINT_NAME + ", current_database()::text AS unique_constraint_catalog, un.nspname::text AS "
        "unique_constraint_schema, COALESCE(u.conname, ui.relname)::text AS unique_constraint_name, CASE "
        "k.confmatchtype WHEN 'f' THEN 'FULL' WHEN 'p' THEN 'PARTIAL' ELSE 'SIMPLE' END AS match_option, "
        + PG_FK_RULE % ("k.confupdtype", "update_rule") + ", " + PG_FK_RULE % ("k.confdeltype", "delete_rule") + " "
        "FROM pg_catalog.pg_constraint AS k JOIN pg_catalog.pg_class AS c ON c.oid = k.conrelid JOIN "
        "pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace JOIN pg_catalog.pg_class AS ui ON ui.oid = k.conindid "
        "JOIN pg_catalog.pg_namespace AS un ON un.oid = ui.relnamespace LEFT JOIN pg_catalog.pg_constraint AS u ON "
        "u.conindid = k.conindid AND u.conrelid = k.confrelid AND u.contype IN ('p', 'u') WHERE k.contype = 'f' AND "
        + PG_CONSTRAINT_ROWS,
    ("information_schema", "constraint_column_usage"): PG_KEY_COLUMNS % (
        PG_TABLE_NAME + ", a.attname::text AS column_name, " + PG_CONSTRAINT_NAME,
        "k.contype IN ('p', 'u', 'f', 'c')") + PG_CONSTRAINT_ROWS,
    ("sys", "objects"):
        "SELECT c.oid::bigint AS object_id, c.relname::text AS name, CASE c.relkind WHEN 'r' THEN 'U' WHEN 'p' THEN "
        "'U' WHEN 'v' THEN 'V' WHEN 'm' THEN 'V' WHEN 'S' THEN 'SO' ELSE 'X' END AS type, n.oid::bigint AS schema_id "
        "FROM pg_catalog.pg_class AS c JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace WHERE c.relkind "
        "IN ('r', 'p', 'v', 'm', 'S') AND n.nspname " + PG_NOT_SYSTEM + " AND n.nspname NOT LIKE 'pg\\_toast%'",
    ("sys", "tables"):
        "SELECT c.oid::bigint AS object_id, c.relname::text AS name, n.oid::bigint AS schema_id FROM "
        "pg_catalog.pg_class AS c JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace WHERE c.relkind IN "
        "('r', 'p') AND n.nspname " + PG_NOT_SYSTEM + " AND n.nspname NOT LIKE 'pg\\_toast%'",
    ("sys", "views"):
        "SELECT c.oid::bigint AS object_id, c.relname::text AS name, n.oid::bigint AS schema_id FROM "
        "pg_catalog.pg_class AS c JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace WHERE c.relkind IN "
        "('v', 'm') AND n.nspname " + PG_NOT_SYSTEM,
    ("sys", "columns"):
        "SELECT a.attrelid::bigint AS object_id, a.attname::text AS name, a.attnum AS column_id, CASE WHEN "
        "a.attnotnull THEN 0 ELSE 1 END AS is_nullable FROM pg_catalog.pg_attribute AS a JOIN pg_catalog.pg_class AS "
        "c ON c.oid = a.attrelid JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace WHERE a.attnum > 0 AND "
        "NOT a.attisdropped AND c.relkind IN ('r', 'p', 'v', 'm', 'f') AND n.nspname " + PG_NOT_SYSTEM + " AND "
        "n.nspname NOT LIKE 'pg\\_toast%'",
    ("sys", "schemas"):
        "SELECT n.oid::bigint AS schema_id, n.nspname::text AS name FROM pg_catalog.pg_namespace AS n WHERE "
        "n.nspname " + PG_NOT_SYSTEM + " AND n.nspname NOT LIKE 'pg\\_%'",
}


def _whole_view(key, rc):
    """True when the shim of the view ``key`` has every column of the SQL Server view."""
    return key[0] == "information_schema" and (rc.postgres or key[1] == "tables")


def _check_view_columns(table, key, names, rc):
    """Refuse (R32) a column that the query reads from the view ``table`` and that its shim does not have (``names``:
    the shim's), and a ``*`` over a shim with fewer columns than the SQL Server view, except under EXISTS. A name
    without a qualifier belongs to the view only in a query that reads nothing else and sees no outer query."""
    select, alias = table.find_ancestor(exp.Select), table.alias_or_name.lower()
    if select is None:
        return
    view, shown = "%s.%s" % key, ", ".join(names)
    if key[0] == "information_schema":
        view = view.upper()
    holder = select.parent
    while isinstance(holder, (exp.Subquery, exp.SetOperation, exp.Paren)):
        holder = holder.parent
    alone = len(_select_sources(select)) == 1 and not select.args.get("laterals") and not table.args.get("joins") \
        and isinstance(holder, (exp.From, exp.Join, exp.CTE, exp.With, type(None)))
    if not isinstance(select.parent, exp.Exists) and not _whole_view(key, rc) and any(
            is_star(item) and (not isinstance(item, exp.Column) or item.table.lower() == alias)
            for item in select.expressions):
        rc.refuse("R32", node=select, message=REFUSAL_VARIANTS["R32_view_star"].format(view=view, columns=shown))
    for column in select.find_all(exp.Column):
        name, scope = column.name.lower(), column.find_ancestor(exp.Select)
        if is_star(column) or name in names or not (column.table or alone and scope is select and not order_alias(
                column, select, name)):
            continue
        while column.table and scope is not select and alias not in {
                (_source_name(source) or "").lower() for source in _select_sources(scope)}:
            scope = scope.find_ancestor(exp.Select)
        if scope is select and column.table.lower() in ("", alias):
            rc.refuse("R32", node=column, message=REFUSAL_VARIANTS["R32_view_column"].format(
                view=view, column=column.name, columns=shown))


VIEW_ARGS = PLACE_ARGS + ("pivots",)
VIEW_OPTION_DETAIL = "a table option (%s) on the catalogue view %s"


def _catalogue_views(root, rc, schema_name):
    shims = ORACLE_SHIMS if rc.oracle else PG_SHIMS
    changed = False
    for table in list(root.find_all(exp.Table)):
        if (table.db or "").lower() != schema_name or _shim(table):
            continue
        key = (schema_name, table.name.lower())
        if key not in shims:
            if schema_name == "information_schema":
                rc.refuse("R32", node=table, message=REFUSAL_VARIANTS[
                    "R32_information_schema_postgres" if rc.postgres else "R32_information_schema"].format(
                        view=table.name.upper()))
            continue  # sys.*: tsql.py refused it already (R32)
        alias = table.args.get("alias")
        alias_ident = alias.this.copy() if alias is not None and alias.this is not None \
            else _ident(table.name.lower())
        body = _template(shims[key], rc)
        _check_view_columns(table, key, [item.alias_or_name.lower() for item in _leftmost_select(body).expressions], rc)
        new = keep_place(table, exp.Subquery(this=body, alias=exp.TableAlias(this=alias_ident)), VIEW_ARGS)
        left = [arg for arg, value in table.args.items() if value and arg not in ("this", "db", "catalog", "alias")]
        if left:
            rc.refuse("R25", node=table, detail=VIEW_OPTION_DETAIL % (", ".join(left), "%s.%s" % key))
        root = _swap(table, new, root)
        changed = True
    if changed:
        rc.warn("W07", rule="Q20" if schema_name == "information_schema" else "Q21")
    return root, changed


def q20_information_schema(root, rc):
    """Q20: INFORMATION_SCHEMA.TABLES / COLUMNS / VIEWS / ROUTINES -> a derived table over the target dictionary
    (Oracle ALL_* views of the current schema with the INFORMATION_SCHEMA column names; the columns of SQL Server from
    the PostgreSQL information_schema without the system schemas; PostgreSQL also KEY_COLUMN_USAGE, TABLE_CONSTRAINTS
    without the NOT NULL checks, REFERENTIAL_CONSTRAINTS and CONSTRAINT_COLUMN_USAGE). Other INFORMATION_SCHEMA views
    are refused (R32), and so is a column that the derived table does not have (``_check_view_columns``). W07."""
    new, changed = _catalogue_views(root, rc, "information_schema")
    if changed and new is root:
        rc.applied("Q20")
    return new if new is not root else None


def q21_sys_views(root, rc):
    """Q21: sys.tables / views / objects / columns / schemas -> shims over ALL_OBJECTS / ALL_TAB_COLUMNS / ALL_USERS
    or pg_class / pg_namespace / pg_attribute (other sys.* views are refused by tsql.py, R32). W07."""
    new, changed = _catalogue_views(root, rc, "sys")
    if changed and new is root:
        rc.applied("Q21")
    return new if new is not root else None


# -- Q22: metadata functions --------------------------------------------------------------------------------------

OBJECT_TYPES = {"U": ("TABLE",), "V": ("VIEW",), "P": ("PROCEDURE",), "FN": ("FUNCTION",), "IF": ("FUNCTION",),
                "TF": ("FUNCTION",), "TR": ("TRIGGER",), "SO": ("SEQUENCE",)}
PG_RELKINDS = {"U": "('r', 'p')", "V": "('v', 'm')", "SO": "('S')"}
PG_ROUTINES = {"P": "p.prokind = 'p'", "FN": "p.prokind = 'f' AND NOT p.proretset",
               "IF": "p.prokind = 'f' AND p.proretset", "TF": "p.prokind = 'f' AND p.proretset"}
NOT_SYS_OBJECTS = ("INDEX", "LOB", "PACKAGE BODY", "TYPE BODY")
TABLE_NAMESPACE = ("TABLE", "VIEW", "SEQUENCE", "PROCEDURE", "FUNCTION", "PACKAGE", "TYPE", "SYNONYM")


NAME_PART = re.compile(r'\s*(?:\[((?:[^\]]|\]\])*)\]|"((?:[^"]|"")*)"|([^.\[\]"]*))\s*(\.|$)')
OTHER_DATABASE_DETAIL = "OBJECT_ID of a name in the database %s: the lookup reads the current database"
OBJECT_TYPE_DETAIL = "OBJECT_ID of the object type %s: this database has no lookup for it (it has %s)"


def _split_name(text):
    """The parts of a T-SQL object name, without their brackets or quotes (a dot in brackets belongs to the part), or
    None for a text that is no name."""
    parts, at = [], 0
    while at <= len(text):
        found = NAME_PART.match(text, at)
        if found is None:
            return None
        bracketed, quoted, plain = found.group(1, 2, 3)
        parts.append(bracketed.replace("]]", "]") if bracketed is not None else
                     quoted.replace('""', '"') if quoted is not None else plain.strip())
        if not found.group(4):
            return parts
        at = found.end()
    return parts


def _object_name_parts(node, rc):
    """(owner or None, name) of an OBJECT_ID literal ('[dbo].[x]', 'db.dbo.x', 'owner.x'); refuses R33, R11 for a name
    with a server, and R25 for a name in another database than the home database or tempdb (whose temporary tables do
    not exist on the target)."""
    text = literal_text(node)
    parts = _split_name(text) if text is not None else None
    if not parts or len(parts) > 3:
        rc.refuse("R11" if parts else "R33", node=node)
        return None
    owner, name = ([None, None] + parts)[-2:]
    database = parts[-3] if len(parts) > 2 else ""
    home = rc.schema.home if rc.schema is not None else None
    if database and database.lower() not in ("tempdb", (home or "").lower()):
        rc.refuse("R25", node=node, detail=OTHER_DATABASE_DETAIL % database)
    return owner if owner and owner.lower() != "dbo" else None, name


def _object_id(node, rc):
    parts = _object_name_parts(node.this, rc)
    if parts is None:
        return None
    owner, name = parts
    kind = None
    if node.expression is not None:
        kind = (literal_text(node.expression) or "").strip().upper()
        types = OBJECT_TYPES if rc.oracle else {**PG_RELKINDS, **PG_ROUTINES}
        if kind not in types:
            rc.refuse("R25", node=node, detail=OBJECT_TYPE_DETAIL % (
                kind or node.expression.sql(dialect="tsql"), ", ".join(sorted(types))))
    info = rc.schema.table(None, owner, name) if rc.schema is not None and not rc.schema.failed else None
    if info is not None and info.link is not None:
        rc.refuse("R25", node=node, detail=OTHER_DATABASE_DETAIL % info.catalog)
    if rc.oracle:
        exact = info.name if info is not None else name.upper()
        if info is not None and (owner or info.synonym is not None):
            owner = info.schema
        elif owner:
            owner = owner.upper()
        owner_sql = "owner = p__owner" if owner else "owner = %s" % OWN
        lookup = "(SELECT MAX(object_id) FROM all_objects WHERE %s AND object_name = p__name AND %%s)" % owner_sql
        if kind:
            sql = lookup % ("object_type IN (%s)" % ", ".join("'%s'" % t for t in OBJECT_TYPES.get(kind, ())))
        else:
            # SQL Server OBJECT_ID finds the one object of sys.objects with the name: never a partition (an Oracle
            # subobject that carries the table name and its own, larger OBJECT_ID), an index, a LOB or a package /
            # type body. An object of the table namespace comes first: an Oracle trigger may carry the name of a
            # table, and a materialized view is a MATERIALIZED VIEW and a TABLE object of one name (the TABLE is
            # the one that sys.columns and sys.tables show)
            others = "subobject_name IS NULL AND object_type NOT IN (%s)" % ", ".join(
                "'%s'" % t for t in NOT_SYS_OBJECTS)
            sql = "COALESCE(%s, %s)" % (lookup % ("subobject_name IS NULL AND object_type IN (%s)" % ", ".join(
                "'%s'" % t for t in TABLE_NAMESPACE)), lookup % others)
        return _template(sql, rc, p__name=exp.Literal.string(exact),
                         p__owner=exp.Literal.string(owner or ""))
    target = regclass_part(info.name if info is not None else name, info is not None)
    if owner:
        target = "%s.%s" % (regclass_part(owner), target)
    if kind in PG_ROUTINES:
        sql = ("(SELECT p.oid::bigint FROM pg_catalog.pg_proc AS p WHERE p.oid = to_regproc(p__name) AND %s)"
               % PG_ROUTINES[kind])
    else:
        kinds = " AND c.relkind IN %s" % PG_RELKINDS.get(kind, "()") if kind else ""
        sql = "(SELECT c.oid::bigint FROM pg_catalog.pg_class AS c WHERE c.oid = to_regclass(p__name)%s)" % kinds
    return _template(sql, rc, p__name=exp.Literal.string(target))


def _db_id_call(node):
    """True for ``DB_ID()`` without an argument (the current database)."""
    return isinstance(node, exp.Anonymous) and (node.name or "").upper() == "DB_ID" and not node.expressions


METADATA_NAMES = frozenset({"DB_NAME", "DB_ID", "USER_NAME", "SUSER_NAME", "SUSER_SNAME", "HOST_NAME",
                            "OBJECT_NAME"})


def database_functions(root):
    """[(node, name)] of the functions of ``root`` that read the current database, not an OBJECT_ID that names one."""
    out = []
    for node in root.find_all(exp.ObjectId, exp.CurrentSchema, exp.Anonymous):
        name = "OBJECT_ID" if isinstance(node, exp.ObjectId) else "SCHEMA_NAME" if isinstance(
            node, exp.CurrentSchema) else (node.name or "").upper()
        parts = _split_name(literal_text(node.this) or "") if name == "OBJECT_ID" else None
        if name in ("OBJECT_ID", "SCHEMA_NAME", "OBJECT_NAME", "DB_NAME", "DB_ID", "USER_NAME") \
                and not (parts and len(parts) > 2 and parts[-3]):
            out.append((node, name))
    return out


def _metadata_call(node):
    """True for a node that Q22 reads (also when the target keeps it as written: W07 still applies)."""
    if isinstance(node, (exp.ObjectId, exp.CurrentSchema, exp.CurrentUser)):
        return True
    if isinstance(node, exp.Parameter) and isinstance(node.this, exp.Parameter):
        return node.this.name.upper() in ("VERSION", "SERVERNAME")
    return isinstance(node, exp.Anonymous) and tsql_name(node) in METADATA_NAMES


# Lookups of a name by an id that the user's query gives (SCHEMA_NAME(id), OBJECT_NAME(id)): (Oracle, PostgreSQL)
# derived tables that show only the two private columns i__ (the id) and n__ (the name). The user's argument is
# placed outside them, so an unqualified ``object_id`` or a qualifier such as ``c.`` binds to the user's query
# and never to a dictionary column of the same name (ALL_OBJECTS.OBJECT_ID: ORA-01427).
ID_LOOKUPS = {
    "schema": ("SELECT user_id AS i__, %s AS n__ FROM all_users" % _lower_name("username"),
               "SELECT n.oid::bigint AS i__, n.nspname::text AS n__ FROM pg_catalog.pg_namespace AS n"),
    "object": ("SELECT object_id AS i__, %s AS n__ FROM all_objects" % _lower_name("object_name"),
               "SELECT c.oid::bigint AS i__, c.relname::text AS n__ FROM pg_catalog.pg_class AS c"),
    "routine": (None, "SELECT p.oid::bigint AS i__, p.proname::text AS n__ FROM pg_catalog.pg_proc AS p"),
}


def _name_by_id(kind, value, rc):
    """``(SELECT k__.n__ FROM (<lookup>) k__ WHERE k__.i__ = <value>)`` (``ID_LOOKUPS``)."""
    lookup = ID_LOOKUPS[kind][0 if rc.oracle else 1]
    return _template("(SELECT k__.n__ FROM (%s) k__ WHERE k__.i__ = p__id)" % lookup, rc, p__id=value)


def _is_routine_id(value):
    query = unwrap_query(value)
    source = query.args.get("from_") if isinstance(query, exp.Select) else None
    return source is not None and source.this.name == "pg_proc"


def _schema_name(schema_id, rc):
    """``SCHEMA_NAME(id)``: the name of the schema whose id the sys.schemas shim of Q21 shows (Oracle ALL_USERS.USER_ID,
    a plain upper-case name in lower case; PostgreSQL pg_namespace.oid)."""
    return _name_by_id("schema", schema_id, rc)


def _metadata_node(node, rc):
    """The target form of one metadata function node, or None."""
    name = (node.name or "").upper() if isinstance(node, exp.Anonymous) else None
    args = node.expressions if isinstance(node, exp.Anonymous) else []
    if isinstance(node, exp.ObjectId):
        return _object_id(node, rc)
    if isinstance(node, exp.Parameter) and isinstance(node.this, exp.Parameter):
        var = node.this.name.upper()
        if var == "VERSION":
            return _template("(SELECT banner FROM v$version WHERE ROWNUM = 1)" if rc.oracle else "version()", rc)
        if var == "SERVERNAME":
            return _template("SYS_CONTEXT('USERENV', 'SERVER_HOST')" if rc.oracle
                             else "CAST(inet_server_addr() AS TEXT)", rc)
        return None
    if isinstance(node, exp.CurrentSchema):
        if node.this is not None:
            return _schema_name(node.this, rc)
        return _template(OWN, rc) if rc.oracle else None
    if isinstance(node, exp.CurrentUser):
        if node.this is not None:  # SUSER_NAME(id), SUSER_SNAME(sid): another login than the current one
            rc.refuse("R25", node=node, detail="SUSER_NAME/SUSER_SNAME with an argument")
            return None
        return _template("SYS_CONTEXT('USERENV', 'SESSION_USER')" if rc.oracle else "SESSION_USER", rc)
    if name == "DB_NAME":
        if args and not _db_id_call(args[0]):
            rc.refuse("R25", node=node, detail="DB_NAME with an argument other than DB_ID()")
            return None
        return _template("SYS_CONTEXT('USERENV', 'DB_NAME')" if rc.oracle else "current_database()", rc)
    if name == "DB_ID" and not args and isinstance(node.parent, exp.Anonymous) \
            and tsql_name(node.parent) == "DB_NAME":
        return None  # DB_NAME(DB_ID()) is the current database: the parent call is written whole
    if name == "DB_ID" and args:
        rc.refuse("R25", node=node, detail="DB_ID with an argument")
        return None
    if name == "DB_ID":
        return _template("TO_NUMBER(SYS_CONTEXT('USERENV', 'CON_ID'))" if rc.oracle
                         else "(SELECT oid::bigint FROM pg_catalog.pg_database WHERE datname = current_database())",
                         rc)
    if name == "USER_NAME":
        if args:
            rc.refuse("R25", node=node, detail="USER_NAME with an argument")
            return None
        return _template("USER" if rc.oracle else "CURRENT_USER", rc)
    if name in ("SUSER_NAME", "SUSER_SNAME"):
        return _template("SYS_CONTEXT('USERENV', 'SESSION_USER')" if rc.oracle else "SESSION_USER", rc)
    if name == "HOST_NAME" and not args:
        return _template("SYS_CONTEXT('USERENV', 'HOST')" if rc.oracle else "CAST(inet_client_addr() AS TEXT)", rc)
    if name == "OBJECT_NAME":
        if len(args) != 1:
            rc.refuse("R25", node=node, detail="OBJECT_NAME with a database id")
            return None
        return _name_by_id("routine" if _is_routine_id(args[0]) else "object", args[0], rc)
    return None


def q22_metadata_functions(root, rc):
    """Q22: OBJECT_ID, OBJECT_NAME, DB_NAME, DB_ID, SCHEMA_NAME, USER_NAME, SUSER_SNAME, HOST_NAME, @@VERSION,
    @@SERVERNAME (children first: OBJECT_NAME(OBJECT_ID(..))). A non-literal OBJECT_ID name is refused (R33). W07."""
    changed = seen = False
    for node in reversed(list(root.walk())):
        if _shim(node) or (node is not root and node.parent is None) or not _metadata_call(node):
            continue
        seen = True
        new = _metadata_node(node, rc)
        if new is None:
            continue
        set_type(new, "int" if isinstance(node, exp.ObjectId) or (node.name or "").upper() == "DB_ID"
                 else "nvarchar(128)")
        node.replace(keep_slot(node, new))
        changed = True
    if changed:
        rc.applied("Q22")
    if seen:
        rc.warn("W07", rule="Q22")
    return None
