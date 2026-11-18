"""Names of the T-SQL translator: N rules and the final rename pass.

T-SQL compares identifiers without case (bracketed ``[x]`` and quoted ``"x"`` too); Oracle folds unquoted names to
upper case and PostgreSQL to lower case, and both compare quoted names exactly. The rename pass writes every name
so that the target finds the object that SQL Server would find:

* N01 tables and columns of the catalogue: the catalogue spelling, unquoted when it is a plain name in the folded
  case of the target (Oracle ``CUSTOMER_ID``, PostgreSQL ``customer_id``), else quoted (``"Widgets"``, ``"UNIT
  PRICE"``). A name without a catalogue entry: unquoted when plain (``[A-Za-z_][A-Za-z0-9_]*``, not reserved; an
  Oracle name cannot start with ``_``), else quoted as typed. A CTE name or an alias is never a catalogue object.
* N02 aliases: every reference to an output alias, a derived-table column or a CTE column uses the defining
  spelling. An explicit output alias of the statement keeps its T-SQL spelling (quoted unless it is already in the
  folded case: ``AS "CustCode"``); an unaliased catalogue column shows the catalogue spelling.
* N03 reserved words of the target (the word lists of ``results/select_src/reserved_words.json``) are quoted.
* N04 ``"`` inside an Oracle name becomes ``'`` (Oracle cannot store it) and a PostgreSQL name over 63 bytes is cut
  by PostgreSQL: warning W20 for both.
* N05 ``'alias' = expr`` in a select list becomes ``expr AS "alias"`` (``n05_string_alias``, run by the pipeline
  right after the batch reduction, before any typing).
* N06 ``dbo``: Oracle drops it (Oracle resolves current schema, private synonym, public synonym); a bare or
  ``dbo`` name that does not resolve and exists under several owners of the home database is refused (R13).
  PostgreSQL writes ``public``.
* N07 three-part names: the home database is dropped; an Oracle link database becomes ``OWNER.T@LINK`` (with the
  table name as alias, so ``T.col`` still resolves); more than 4 distinct links in one statement, also links that a
  synonym of the catalogue reaches, are refused (R25: OPEN_LINKS = 4 by default, ORA-02020); a PostgreSQL
  name of another database is refused (R12);
  four-part names are refused (R11).
* N08 ``SELECT *`` over a PostgreSQL table with jsonb columns is expanded from the schema (``n08_expand_star``, run
  after typing, before the expression rules): the O rules then rewrite the Odoo columns, and a json/properties
  jsonb column is written ``CAST(col AS TEXT)``.

The rename pass changes only names that come from the user's statement (nodes with ``meta["nid"]``, set by the
pipeline before the rules run, and their copies). A name that a rule creates (``ROWID``, ``dual``, ``rid_``,
``NEXTVAL``) is written as the rule made it; a rule can also protect a copied node with ``meta["tsql_raw"]``.

An unquoted SYSTIMESTAMP, LOCALTIMESTAMP, CURRENT_DATE,
CURRENT_TIMESTAMP, DBTIMEZONE, SESSIONTIMEZONE or ORA_ROWSCN is the Oracle function or pseudo-column, also where the
source has a column of that name (``SELECT systimestamp FROM (SELECT 1 AS systimestamp) AS x`` is 1 on SQL Server and
the Oracle time with the name unquoted), so a column or an alias of that name is quoted on Oracle
(``ORACLE_NILADIC_WORDS``), as LEVEL is.
"""

import re

from sqlglot import exp

from .tsql_base import WARNING_VARIANTS

# Words that fail as bare names (probe select SELECT-09; reserved_words.json "oracle_fail" / "pg_fail").
ORACLE_ALIAS_WORDS = frozenset("""
ACCESS ADD ALL ALTER AND ANY AS ASC AUDIT BETWEEN BY CHAR CHECK CLUSTER COLUMN COMMENT COMPRESS CONNECT CREATE CURRENT
DATE DECIMAL DEFAULT DELETE DESC DISTINCT DROP ELSE EXCLUSIVE EXISTS FILE FLOAT FOR FROM GRANT GROUP HAVING IDENTIFIED
IMMEDIATE IN INCREMENT INDEX INITIAL INSERT INTEGER INTERSECT INTO IS LEVEL LIKE LOCK LONG MAXEXTENTS MINUS MLSLABEL
MODE MODIFY NOAUDIT NOCOMPRESS NOT NOWAIT NULL NUMBER OF OFFLINE ON ONLINE OPTION OR ORDER PCTFREE PRIOR PUBLIC RAW
RENAME RESOURCE REVOKE ROW ROWID ROWNUM ROWS SELECT SESSION SET SHARE SIZE SMALLINT START SUCCESSFUL SYNONYM SYSDATE
TABLE THEN TO TRIGGER UID UNION UNIQUE UPDATE USER VALIDATE VALUES VARCHAR VARCHAR2 VIEW WHENEVER WHERE WITH
""".split())
ORACLE_TABLE_ALIAS_WORDS = ORACLE_ALIAS_WORDS | frozenset("""
BINARY_DOUBLE_INFINITY BINARY_DOUBLE_NAN BINARY_FLOAT_INFINITY BINARY_FLOAT_NAN CONNECT_BY_ISCYCLE CONNECT_BY_ISLEAF
CONNECT_BY_ROOT CURRENT_DATE CURRENT_TIMESTAMP DBTIMEZONE JSONTOXML JSON_EQUAL JSON_EXISTS JSON_TEXTCONTAINS
LOCALTIMESTAMP ORA_INVOKING_USER ORA_INVOKING_USERID ORA_INVOKING_XS_USER ORA_INVOKING_XS_USER_GUID SESSIONTIMEZONE
SYSTIMESTAMP SYS_OP_PART_ID SYS_OP_ZONE_ID VALIDATE_CONVERSION XML2OBJECT XMLCAST XMLCOLATTVAL XMLFOREST XMLROOT
XMLSERIALIZE XMLTOJSON
""".split())
ORACLE_COLUMN_WORDS = (ORACLE_ALIAS_WORDS - {"NULL", "ROWID", "ROWNUM", "SYSDATE", "UID", "USER"}) | frozenset("""
CONNECT_BY_ISCYCLE CONNECT_BY_ISLEAF CONNECT_BY_ROOT JSONTOXML JSON_EQUAL JSON_EXISTS JSON_TEXTCONTAINS SYS_OP_PART_ID
SYS_OP_ZONE_ID VALIDATE_CONVERSION XML2OBJECT XMLCAST XMLCOLATTVAL XMLFOREST XMLROOT XMLSERIALIZE XMLTOJSON
""".split())
# ROWID, ROWNUM, SYSDATE, UID, USER, LEVEL as a column name: Oracle reads the pseudo-column, so quote them too.
ORACLE_COLUMN_WORDS = ORACLE_COLUMN_WORDS | {"ROWID", "ROWNUM", "SYSDATE", "UID", "USER", "LEVEL"}
ORACLE_NILADIC_WORDS = frozenset({"SYSTIMESTAMP", "LOCALTIMESTAMP", "CURRENT_DATE", "CURRENT_TIMESTAMP", "DBTIMEZONE",
                                  "SESSIONTIMEZONE", "ORA_ROWSCN"})
ORACLE_COLUMN_WORDS = ORACLE_COLUMN_WORDS | ORACLE_NILADIC_WORDS
PG_ALIAS_WORDS = frozenset("""
ARRAY AS CHAR CHARACTER CREATE DAY EXCEPT FETCH FILTER FOR FROM GRANT GROUP HAVING HOUR INTERSECT INTO LIMIT MINUTE
MONTH OFFSET ON ORDER OVER OVERLAPS PRECISION RETURNING SECOND TO UNION VARYING WHERE WINDOW WITH WITHIN WITHOUT YEAR
""".split())
PG_TABLE_ALIAS_WORDS = frozenset("""
ALL ANALYSE ANALYZE AND ANY ARRAY AS ASC ASYMMETRIC AUTHORIZATION BINARY BOTH CASE CAST CHECK COLLATE COLLATION COLUMN
CONCURRENTLY CONSTRAINT CREATE CROSS CURRENT_CATALOG CURRENT_DATE CURRENT_ROLE CURRENT_SCHEMA CURRENT_TIME
CURRENT_TIMESTAMP CURRENT_USER DEFAULT DEFERRABLE DESC DISTINCT DO ELSE END EXCEPT FALSE FETCH FOR FOREIGN FREEZE FROM
FULL GRANT GROUP HAVING ILIKE IN INITIALLY INNER INTERSECT INTO IS ISNULL JOIN LATERAL LEADING LEFT LIKE LIMIT
LOCALTIME LOCALTIMESTAMP NATURAL NOT NOTNULL NULL OFFSET ON ONLY OR ORDER OUTER OVERLAPS PLACING PRIMARY REFERENCES
RETURNING RIGHT SELECT SESSION_USER SIMILAR SOME SYMMETRIC SYSTEM_USER TABLE TABLESAMPLE THEN TO TRAILING TRUE UNION
UNIQUE USER USING VARIADIC VERBOSE WHEN WHERE WINDOW WITH
""".split())
PG_COLUMN_WORDS = frozenset("""
ANALYSE ANALYZE AND ANY ARRAY AS ASC ASYMMETRIC AUTHORIZATION BINARY BOTH CASE CAST CHECK COLLATE COLLATION COLUMN
CONCURRENTLY CONSTRAINT CREATE CROSS DEFAULT DEFERRABLE DESC DISTINCT DO ELSE END EXCEPT FETCH FOR FOREIGN FREEZE FROM
FULL GRANT GROUP HAVING ILIKE IN INITIALLY INNER INTERSECT INTO IS ISNULL JOIN LATERAL LEADING LEFT LIKE LIMIT NATURAL
NOT NOTNULL OFFSET ON ONLY OR ORDER OUTER OVERLAPS PLACING PRIMARY REFERENCES RETURNING RIGHT SELECT SIMILAR SOME
SYMMETRIC TABLE TABLESAMPLE THEN TO TRAILING UNION UNIQUE USING VARIADIC VERBOSE WHEN WHERE WINDOW WITH
""".split()) | {"USER", "CURRENT_USER", "SESSION_USER", "CURRENT_DATE", "CURRENT_TIME", "CURRENT_TIMESTAMP",
                 "LOCALTIME", "LOCALTIMESTAMP", "CURRENT_ROLE", "CURRENT_CATALOG", "CURRENT_SCHEMA", "TRUE", "FALSE",
                 "NULL", "ALL"}

WORDS = {
    ("oracle", "column"): ORACLE_COLUMN_WORDS, ("oracle", "table"): ORACLE_TABLE_ALIAS_WORDS,
    ("oracle", "alias"): ORACLE_ALIAS_WORDS | ORACLE_NILADIC_WORDS,
    ("oracle", "table_alias"): ORACLE_TABLE_ALIAS_WORDS,
    ("postgres", "column"): PG_COLUMN_WORDS, ("postgres", "table"): PG_TABLE_ALIAS_WORDS,
    ("postgres", "alias"): PG_ALIAS_WORDS | PG_COLUMN_WORDS, ("postgres", "table_alias"): PG_TABLE_ALIAS_WORDS,
}
ORACLE_PLAIN = re.compile(r"[A-Za-z][A-Za-z0-9_$#]*")
ORACLE_FOLDED = re.compile(r"[A-Z][A-Z0-9_$#]*")
PG_PLAIN = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
PG_FOLDED = re.compile(r"[a-z_][a-z0-9_$]*")
PG_MAX_NAME = 63
# OPEN_LINKS of Oracle 19c (the default 4: a fifth database link in one session gives ORA-02020)
MAX_LINKS = 4


# -- name policy --------------------------------------------------------------------------------------------------

def reserved(name, target, kind):
    return name.upper() in WORDS[(target, kind)]


def is_plain(name, target, kind):
    """True when ``name`` may be written unquoted (it then compares without case, as in T-SQL)."""
    pattern = ORACLE_PLAIN if target == "oracle" else PG_PLAIN
    return bool(name) and bool(pattern.fullmatch(name)) and not reserved(name, target, kind)


def catalogue_ident(exact, target, kind):
    """Identifier of a catalogue name: unquoted only when it is plain and in the folded case."""
    pattern = ORACLE_FOLDED if target == "oracle" else PG_FOLDED
    quoted = not (pattern.fullmatch(exact) and not reserved(exact, target, kind))
    return exp.Identifier(this=exact, quoted=quoted)


def free_ident(name, target, kind):
    """Identifier of a name without a catalogue entry: unquoted when plain, else quoted as typed."""
    return exp.Identifier(this=name, quoted=not is_plain(name, target, kind))


def header_ident(name, target):
    """Identifier of an output alias of the statement: the exact T-SQL spelling reaches the result header."""
    folded = name.upper() if target == "oracle" else name.lower()
    quoted = not (name == folded and is_plain(name, target, "alias"))
    return exp.Identifier(this=name, quoted=quoted)


def statement_links(root, rc):
    """The link texts of the Oracle databases that a statement reads (after P7): a table of a linked database, a
    synonym of the home database that reaches one (catalogue), and the database of USE (B03 wrote it on the tables).
    A view that reads over a link is not seen (the catalogue does not hold view texts)."""
    out = set()
    if rc.schema is None or rc.schema.failed:
        return out
    for table in root.find_all(exp.Table):
        info = rc.table(table)
        if info is not None and info.link:
            out.add(info.link.upper())
            continue
        catalog = table.catalog
        link = rc.schema.link_of(catalog) if catalog else None
        if link:
            out.add(link.upper())
    return out


def _ours(node):
    """True for a node of the user's statement (or a copy of it) that the rename pass may change: it has a nid of the
    first numbering, and no rule made it (``tsql_rule_made``, set by the second numbering) or marked it raw."""
    return node is not None and node.meta_get("nid") is not None and not node.meta_get("tsql_raw") \
        and not node.meta_get("tsql_rule_made")


def _set(identifier, new):
    """Give ``identifier`` the text and quoting of ``new``; True when that changed it."""
    changed = identifier.name != new.this or bool(identifier.args.get("quoted")) != bool(new.args.get("quoted"))
    identifier.set("this", new.this)
    identifier.set("quoted", new.args.get("quoted"))
    return changed


def _fix_name(name, target, rc):
    """N04: the text of a name that the target can hold."""
    if target == "oracle" and '"' in name:
        rc.warn("W20", rule="N04", text=WARNING_VARIANTS["W20_quote"])
        rc.applied("N04")
        return name.replace('"', "'")
    if target == "postgres" and len(name.encode("utf-8")) > PG_MAX_NAME:
        rc.warn("W20", rule="N04")
    return name


# -- N05 and N08 (structural, before the expression rules) --------------------------------------------------------

def string_alias(item):
    """(alias, expression) of a select item ``'alias' = expr`` (the T-SQL string form of a column alias), else None.
    N05 rewrites it; rule E of ``tsql_query`` reads it in the select items that it saved before N05."""
    if isinstance(item, exp.EQ) and isinstance(item.this, exp.Literal) and item.this.is_string:
        return item.this.name, item.expression
    return None


def n05_string_alias(root, rc):
    """N05: ``'alias' = expr`` in a select list -> ``expr AS "alias"``. Returns True when it changed the tree."""
    changed = False
    if not rc.enabled("N05"):
        return False
    for select in root.find_all(exp.Select):
        items = list(select.expressions)
        for item in items:
            named = string_alias(item)
            if named is not None and not isinstance(named[1], exp.Parameter):
                alias = exp.Alias(this=named[1].copy(), alias=exp.Identifier(this=named[0], quoted=True))
                item.replace(alias)
                changed = True
    if changed:
        rc.applied("N05")
    return changed


def needs_expansion(info, target):
    """True when a column of a ``SELECT *`` needs a per-column rule (N08)."""
    return target == "postgres" and info.jsonb_kind is not None


def n08_expand_star(root, rc):
    """N08: expand ``*`` / ``t.*`` of a PostgreSQL select when a source column needs a per-column rule."""
    if rc.schema is None or not rc.enabled("N08") or rc.target != "postgres":
        return
    for select in list(root.find_all(exp.Select)):
        sources = _select_sources(select, rc)
        if not sources:
            continue
        new_items, changed = [], False
        for item in select.expressions:
            star_of = None
            qualified = isinstance(item, exp.Column) and isinstance(item.this, exp.Star) and bool(item.table)
            if isinstance(item, exp.Star):
                star_of = list(sources)
            elif qualified:
                star_of = [s for s in sources if s[0].lower() == item.table.lower()]
            if star_of is None or any(info is None for _, info in star_of) \
                    or not any(needs_expansion(c, rc.target) for _, info in star_of for c in info.columns.values()):
                new_items.append(item)
                continue
            for qualifier, info in star_of:
                for col in info.columns.values():
                    ref = exp.column(col.name, table=qualifier if len(sources) > 1 or qualified else None)
                    ref.meta["nid"] = -1
                    ref.meta["tsql_col"] = info.key + (col.name.lower(),)
                    if col.tsql:
                        ref.type = exp.DataType.build(col.tsql, dialect="tsql")
                    for ident in ref.find_all(exp.Identifier):
                        ident.meta["nid"] = -1
                    if col.jsonb_kind == "json":
                        cast = exp.Cast(this=ref, to=exp.DataType.build("TEXT"))
                        new_items.append(exp.Alias(this=cast, alias=catalogue_ident(col.name, "postgres", "alias")))
                    else:
                        new_items.append(ref)
            changed = True
        if changed:
            select.set("expressions", new_items)
            rc.applied("N08")


def _select_sources(select, rc):
    """[(qualifier, TableInfo)] of the FROM and JOIN tables of one select, or [] when one is not a table."""
    out = []
    from_ = select.args.get("from_") or select.args.get("from")
    tables = []
    if from_ is not None:
        tables.append(from_.this)
    for join in select.args.get("joins") or ():
        tables.append(join.this)
    for table in tables:
        if not isinstance(table, exp.Table):
            return []
        info = rc.table(table)
        out.append((table.alias_or_name, info))
    return out


# -- the rename pass (P13) ----------------------------------------------------------------------------------------

def rename(root, rc):
    """N01-N04, N06, N07: write every name of the statement for the target (refuses R11, R12, R13). A VALUES source
    with an alias is a derived qualifier too: PostgreSQL keeps its column
    list as written (``AS v("Price")``), and a qualified reference ``v.Price`` takes that spelling."""
    target = rc.target
    cte_names = {}
    for cte in root.find_all(exp.CTE):
        alias = cte.args.get("alias")
        if alias is not None and alias.this is not None:
            cte_names[alias.name.lower()] = cte
    # lower alias or table name -> ("table", TableInfo | None, Identifier) or ("derived", {lower: Identifier}, Identifier)
    qualifiers = {}
    derived = {}

    for lower, cte in cte_names.items():
        alias = cte.args["alias"]
        ident = alias.this
        if _ours(ident) and _set(ident, free_ident(_fix_name(ident.name, target, rc), target, "table")):
            rc.applied("N01")
        derived[lower] = _output_columns(cte.this, alias)
        for col in alias.columns or ():
            if _ours(col) and _set(col, free_ident(_fix_name(col.name, target, rc), target, "alias")):
                rc.applied("N02")

    for table in list(root.find_all(exp.Table)):
        if not _ours(table) and not _ours(table.this):
            continue
        if isinstance(table.this, exp.Dot):
            rc.refuse("R11", node=table)
            continue
        name = table.name
        if not table.args.get("db") and not table.args.get("catalog") and name.lower() in cte_names:
            cte_ident = cte_names[name.lower()].args["alias"].this
            if isinstance(table.this, exp.Identifier):
                _set(table.this, exp.Identifier(this=cte_ident.name, quoted=cte_ident.args.get("quoted")))
            alias_ident = _rename_table_alias(table, target, rc)
            qualifier = alias_ident or exp.Identifier(this=cte_ident.name, quoted=cte_ident.args.get("quoted"))
            qualifiers[qualifier.name.lower()] = ("derived", derived.get(name.lower(), {}), qualifier)
            continue
        written = _rename_table(table, rc.table(table), rc)
        alias_ident = _rename_table_alias(table, target, rc)
        entry = ("table", rc.table(table), alias_ident if alias_ident is not None else written)
        if alias_ident is not None:
            qualifiers[alias_ident.name.lower()] = entry
        else:
            qualifiers[name.lower()] = entry
            qualifiers[written.name.lower()] = entry

    links = sorted(rc.data.get("links") or ())
    if len(links) > MAX_LINKS:
        rc.refuse("R25", node=root, detail="the statement reads %d databases over database links (%s), but Oracle "
                                          "opens at most %d links in one session (OPEN_LINKS, ORA-02020); split it "
                                          "into statements that read at most %d of them"
                  % (len(links), ", ".join(links), MAX_LINKS, MAX_LINKS))

    for sub in root.find_all(exp.Subquery):
        alias = sub.args.get("alias")
        if alias is None or alias.this is None:
            continue
        ident = alias.this
        if _ours(ident) and _set(ident, free_ident(_fix_name(ident.name, target, rc), target, "table_alias")):
            rc.applied("N01")
        columns = _output_columns(sub.this, alias)
        for col in alias.columns or ():
            if _ours(col) and _set(col, free_ident(_fix_name(col.name, target, rc), target, "alias")):
                rc.applied("N02")
        qualifiers[ident.name.lower()] = ("derived", columns, ident)

    for values in root.find_all(exp.Values):
        alias = values.args.get("alias")
        if not isinstance(alias, exp.TableAlias) or not isinstance(alias.this, exp.Identifier):
            continue
        listed = {c.name.lower(): c for c in alias.columns or () if isinstance(c, exp.Identifier)}
        qualifiers.setdefault(alias.name.lower(), ("derived", listed, alias.this))

    header = header_select(root)
    for alias in list(root.find_all(exp.Alias)):
        ident = alias.args.get("alias")
        if not isinstance(ident, exp.Identifier) or not _ours(ident):
            continue
        name = _fix_name(ident.name, target, rc)
        if header is not None and alias.parent is header:
            new = header_ident(name, target)
        else:
            new = free_ident(name, target, "alias")
        if _set(ident, new):
            rc.applied("N03" if reserved(name, target, "alias") else "N02")

    order_aliases = _order_aliases(root, rc)
    # deepest first: a reference to a derived-table or CTE column copies the spelling that its definition got
    for column in reversed(list(root.find_all(exp.Column))):
        if _ours(column) and _column_name(column, rc, qualifiers, order_aliases):
            rc.applied("N01")
    if target == "oracle":
        _qualify_order_expressions(root, rc, qualifiers, order_aliases)

    for schema_node in root.find_all(exp.Schema):
        table = schema_node.this
        if not isinstance(table, exp.Table):
            continue
        info = rc.table(table)
        for ident in schema_node.expressions:
            if not isinstance(ident, exp.Identifier) or not _ours(ident):
                continue
            col = info.columns.get(ident.name.lower()) if info is not None else None
            new = catalogue_ident(col.name, target, "column") if col is not None else \
                free_ident(_fix_name(ident.name, target, rc), target, "column")
            if _set(ident, new):
                rc.applied("N01")
    return root


def _rename_table(table, info, rc):
    """Write the parts of one table reference; returns the Identifier that names it in the target text."""
    target = rc.target
    schema = rc.schema
    catalog_ident = table.args.get("catalog")
    db_ident = table.args.get("db")
    catalog = catalog_ident.name if isinstance(catalog_ident, exp.Identifier) and catalog_ident.name else None
    db = db_ident.name if isinstance(db_ident, exp.Identifier) and db_ident.name else None
    dbo = db is None or db.lower() == "dbo"
    home = schema.home if schema is not None and schema.home else None
    link = None
    if catalog is not None:
        if target == "postgres":
            if home is None or catalog.lower() != home.lower():
                rc.refuse("R12", node=table)
        elif home is None or catalog.lower() != home.lower():
            # only a database of the catalogue becomes @LINK (the link text of the catalogue); the name that the user
            # wrote never goes into the text unchecked
            link = schema.link_of(catalog) if schema is not None else None
            if link is None:
                rc.refuse("R25", node=table, detail="database %s is not a database of the catalogue"
                          % " ".join(catalog.split())[:60])
    before = table.sql(dialect="tsql")
    if info is not None:
        if target == "oracle":
            if info.synonym is not None or (dbo and info.own and info.link is None):
                owner_text = None
            else:
                owner_text = info.schema
            name_ident = catalogue_ident(info.synonym or info.name, target, "table")
        else:
            owner_text = "public" if db is not None else None
            name_ident = catalogue_ident(info.name, target, "table")
        owner_ident = catalogue_ident(owner_text, target, "table") if owner_text else None
    else:
        if target == "oracle" and dbo and catalog is None and schema is not None and not schema.failed:
            owners = schema.owners.get(table.name.lower(), [])
            if len(owners) > 1:
                rc.refuse("R13", node=table, table=table.name.upper(), owners=", ".join(owners[:6]))
        name_ident = free_ident(_fix_name(table.name, target, rc), target, "table")
        if target == "postgres" and db is not None and db.lower() == "dbo":
            owner_ident = exp.Identifier(this="public", quoted=False)
        else:
            owner_ident = free_ident(db, target, "table") if not dbo else None
    if db is not None and db.lower() == "dbo" and catalog is None and not rc.enabled("N06"):
        # negative control (_disabled N06): the dbo of the T-SQL stays in the text
        owner_ident = exp.Identifier(this=db, quoted=False)
    table.set("catalog", None)
    table.set("db", owner_ident)
    if target == "oracle" and info is not None and info.link:
        rc.data.setdefault("links", set()).add(info.link.upper())  # also a synonym that reaches a linked object
    if target == "oracle" and link:
        rc.data.setdefault("links", set()).add(link.upper())
        text = '"%s"' % name_ident.name if name_ident.args.get("quoted") else name_ident.name
        table.set("this", exp.Identifier(this="%s@%s" % (text, link.upper()), quoted=False))
        if not table.alias:
            alias_ident = exp.Identifier(this=name_ident.name, quoted=name_ident.args.get("quoted"))
            table.set("alias", exp.TableAlias(this=alias_ident))
        rc.applied("N07")
        return exp.Identifier(this=name_ident.name, quoted=name_ident.args.get("quoted"))
    table.set("this", name_ident)
    if catalog is not None:
        rc.applied("N07")
    elif db is not None and db.lower() == "dbo" and rc.enabled("N06"):
        rc.applied("N06")
    elif table.sql(dialect="tsql") != before:
        rc.applied("N01")
    return name_ident


def _rename_table_alias(table, target, rc):
    alias = table.args.get("alias")
    if alias is None or alias.this is None:
        return None
    ident = alias.this
    if _ours(ident):
        new = free_ident(_fix_name(ident.name, target, rc), target, "table_alias")
        if new.args.get("quoted") and reserved(ident.name, target, "table_alias"):
            rc.applied("N03")
        _set(ident, new)
    return ident


def _output_columns(query, alias):
    """lower column name -> Identifier spelling of a derived table or CTE (its column list, else its select list)."""
    out = {}
    if alias is not None and alias.columns:
        for col in alias.columns:
            out.setdefault(col.name.lower(), col)
        return out
    select = query
    while isinstance(select, exp.SetOperation):
        select = select.this
    if isinstance(select, exp.Subquery):
        select = select.unnest()
    if not isinstance(select, exp.Select):
        return out
    for item in select.expressions:
        if isinstance(item, exp.Alias):
            ident = item.args.get("alias")
            if isinstance(ident, exp.Identifier):
                out.setdefault(ident.name.lower(), ident)
        elif isinstance(item, exp.Column) and isinstance(item.this, exp.Identifier):
            out.setdefault(item.name.lower(), item.this)
    return out


def header_select(root):
    """The select whose output aliases are the result header (None for a write)."""
    node = root
    while isinstance(node, exp.SetOperation):
        node = node.this
    if isinstance(node, exp.Subquery):
        node = node.unnest()
    return node if isinstance(node, exp.Select) else None


def _output_names(select):
    """[(lower name, alias Identifier or None)] of the select list: an alias, or the name of a bare column."""
    out = []
    for item in select.expressions:
        if isinstance(item, exp.Alias) and isinstance(item.args.get("alias"), exp.Identifier):
            out.append((item.alias.lower(), item.args["alias"]))
        elif isinstance(item, exp.Column) and isinstance(item.this, exp.Identifier):
            out.append((item.name.lower(), None))
    return out


def _order_aliases(root, rc):
    """{id(column): alias Identifier} of the bare ORDER BY names that name a select-list alias. T-SQL binds a bare
    ORDER BY name to the select-list alias before a column of the FROM tables (an expression or a qualified name
    reads the column); the ORDER BY of a UNION reads the names of its first select. A name that two outputs carry,
    one of them an alias, is SQL Server Msg 209 (refused)."""
    out = {}
    for holder in [root] + list(root.find_all(exp.Select, exp.SetOperation)):
        order = holder.args.get("order")
        if order is None:
            continue
        source = header_select(holder)
        if source is None:
            continue
        names = _output_names(source)
        for ordered in order.expressions:
            column = ordered.this
            if not isinstance(column, exp.Column) or column.table or not isinstance(column.this, exp.Identifier):
                continue
            found = [ident for lower, ident in names if lower == column.name.lower()]
            if len(found) > 1 and any(ident is not None for ident in found):
                rc.refuse("R49", node=column, message="Ambiguous column name '%s'." % column.name)
            if len(found) == 1 and found[0] is not None:
                out[id(column)] = found[0]
    return out


def _oracle_key(ident):
    return ident.name if ident.args.get("quoted") else ident.name.upper()


def _qualify_order_expressions(root, rc, qualifiers, order_aliases):
    """Oracle reads a select-list alias also inside an ORDER BY expression, where T-SQL reads the column of the FROM
    table (``.. AS CREDIT_LIMIT .. ORDER BY credit_limit + 0``). An unqualified column of an ORDER BY expression that
    has the written spelling of an output alias gets the qualifier of its table; refused when that is not known."""
    for holder in list(root.find_all(exp.Select)):
        order = holder.args.get("order")
        if order is None:
            continue
        keys = {_oracle_key(item.args["alias"]) for item in holder.expressions
                if isinstance(item, exp.Alias) and isinstance(item.args.get("alias"), exp.Identifier)}
        if not keys:
            continue
        for ordered in order.expressions:
            for column in ordered.find_all(exp.Column):
                if id(column) in order_aliases or column.table or not isinstance(column.this, exp.Identifier) \
                        or column.find_ancestor(exp.Select) is not holder or _oracle_key(column.this) not in keys:
                    continue
                key = column.meta_get("tsql_col")
                found = {id(entry[2]): entry[2] for entry in qualifiers.values()
                         if entry[0] == "table" and entry[1] is not None
                         and (entry[1].key == tuple(key[:-1]) if key else column.name.lower() in entry[1].columns)}
                if len(found) != 1:
                    rc.refuse("R25", node=column, detail="the ORDER BY expression reads %s, which is also an output "
                                                         "alias; write the table name before it" % column.name)
                    continue
                q_ident = next(iter(found.values()))
                column.set("table", exp.Identifier(this=q_ident.name, quoted=q_ident.args.get("quoted")))
                rc.applied("N02")


def _derived_spelling(column, qualifiers):
    """N02 for an unqualified name: the defining Identifier of the derived-table, CTE or VALUES column that it reads
    (the FROM and JOIN sources of its select, then of the enclosing selects), or None (a catalogue table of that
    select has such a column, or two derived sources do). A VALUES list keeps its column list
    as written on PostgreSQL (``AS v("Price")``), so a name that reads it takes that spelling."""
    name = column.name.lower()
    select = column.find_ancestor(exp.Select)
    while select is not None:
        found = []
        from_ = select.args.get("from_") or select.args.get("from")
        sources = ([from_.this] if from_ is not None else []) + [j.this for j in select.args.get("joins") or ()]
        for source in sources:
            if isinstance(source, exp.Values):
                alias = source.args.get("alias")
                listed = {c.name.lower(): c for c in (alias.columns if alias is not None else None) or ()
                          if isinstance(c, exp.Identifier)}
                if name in listed:
                    found.append(listed[name])
                continue
            if not isinstance(source, (exp.Table, exp.Subquery)) or not source.alias_or_name:
                continue
            entry = qualifiers.get(source.alias_or_name.lower())
            if entry is None:
                continue
            if entry[0] == "table":
                if entry[1] is not None and name in entry[1].columns:
                    return None
            elif name in entry[1]:
                found.append(entry[1][name])
        if found:
            return found[0] if len(found) == 1 else None
        select = select.find_ancestor(exp.Select)
    return None


def _column_name(column, rc, qualifiers, order_aliases):
    """Write one column reference; True when its text changed."""
    target = rc.target
    ident = column.this
    if not isinstance(ident, exp.Identifier):
        return False
    alias = order_aliases.get(id(column))
    if alias is not None:
        # N02: the defining spelling of the alias (the alias loop of rename() wrote it)
        if _set(ident, exp.Identifier(this=alias.name, quoted=alias.args.get("quoted"))):
            rc.applied("N02")
        return False
    changed = False
    for part in ("db", "catalog"):
        if column.args.get(part) is not None:
            column.set(part, None)
            rc.applied("N06")
    table_ident = column.args.get("table")
    qualifier = qualifiers.get(table_ident.name.lower()) if isinstance(table_ident, exp.Identifier) else None
    if isinstance(table_ident, exp.Identifier) and qualifier is not None:
        q_ident = qualifier[2]
        changed |= _set(table_ident, exp.Identifier(this=q_ident.name, quoted=q_ident.args.get("quoted")))
    elif isinstance(table_ident, exp.Identifier):
        changed |= _set(table_ident, free_ident(_fix_name(table_ident.name, target, rc), target, "table_alias"))
    info = rc.column(column)
    if info is not None:
        return _set(ident, catalogue_ident(info.name, target, "column")) or changed
    spelled = None
    if qualifier is not None and qualifier[0] == "derived":
        spelled = qualifier[1].get(ident.name.lower())
    elif table_ident is None:
        spelled = _derived_spelling(column, qualifiers)
    if spelled is not None:
        return _set(ident, exp.Identifier(this=spelled.name, quoted=spelled.args.get("quoted"))) or changed
    if qualifier is not None and qualifier[0] == "table" and qualifier[1] is not None:
        col = qualifier[1].columns.get(ident.name.lower())
        if col is not None:
            return _set(ident, catalogue_ident(col.name, target, "column")) or changed
    if table_ident is None:
        # an unqualified name that qualify did not bind (an ORDER BY of a select-list column, for example): the
        # catalogue spelling when exactly one table of the statement has a column of that name
        found = {id(q[1]): q[1].columns[ident.name.lower()] for q in qualifiers.values()
                 if q[0] == "table" and q[1] is not None and ident.name.lower() in q[1].columns}
        if len(found) == 1:
            return _set(ident, catalogue_ident(next(iter(found.values())).name, target, "column")) or changed
    return _set(ident, free_ident(_fix_name(ident.name, target, rc), target, "column")) or changed


__all__ = ["rename", "n05_string_alias", "n08_expand_star", "catalogue_ident", "free_ident", "header_ident",
           "header_select", "is_plain", "reserved"]
