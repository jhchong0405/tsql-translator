"""Names of the T-SQL translator: N rules and the final rename pass.

T-SQL compares identifiers without case (bracketed ``[x]`` and quoted ``"x"`` too); Oracle folds unquoted names to
upper case and PostgreSQL to lower case, and both compare quoted names exactly. The rename pass writes every name
so that the target finds the object that SQL Server would find:

* N01 tables and columns of the catalogue: the catalogue spelling, unquoted when it is a plain name in the folded
  case of the target (Oracle ``CUSTOMER_ID``, PostgreSQL ``customer_id``), else quoted (``"Widgets"``, ``"UNIT
  PRICE"``). A name without a catalogue entry: unquoted when plain (``[A-Za-z_][A-Za-z0-9_]*``, not reserved; an
  Oracle name cannot start with ``_``), else quoted as typed. A CTE name or an alias is never a catalogue object. On
  Oracle a CTE gets another name when Oracle would read it for a table of the statement (``_rename_hiding_ctes``).
* N02 aliases: every reference to an output alias, a derived-table column or a CTE column uses the defining
  spelling, found in the query that the reference stands in, then in the queries around it (``Names``). An explicit
  output alias of the statement keeps its T-SQL spelling (quoted unless it is already in the folded case: ``AS
  "CustCode"``); an unaliased catalogue column shows the catalogue spelling.
* N03 reserved words of the target (the measured lists ``ORACLE_ALIAS_WORDS``, ``PG_ALIAS_WORDS`` and the others) are
  quoted.
* N04 (``_fit_names``, every name of the statement, also a constraint, an index or a sequence) ``"`` inside an Oracle
  name becomes ``'`` (Oracle cannot store it) and a PostgreSQL name over 63 bytes is cut by PostgreSQL: warning W20
  for both. Two Oracle names that become equal are refused.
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
* N08 (``n08_expand_star``, run after typing, before the expression rules) ``SELECT *`` over a PostgreSQL table with
  jsonb columns is expanded from the schema: the O rules then rewrite the Odoo columns, and a json/properties jsonb
  column is written ``CAST(col AS TEXT)``. On Oracle a ``*`` beside another select item is one ``t.*`` for each source.

The rename pass changes only names that come from the user's statement (nodes with ``meta["nid"]``, set by the
pipeline before the rules run, and their copies). A name that a rule creates (``ROWID``, ``dual``, ``rid_``,
``NEXTVAL``) is written as the rule made it; a rule can also protect a copied node with ``meta["tsql_raw"]``.

An unquoted SYSTIMESTAMP, LOCALTIMESTAMP, CURRENT_DATE,
CURRENT_TIMESTAMP, DBTIMEZONE, SESSIONTIMEZONE or ORA_ROWSCN is the Oracle function or pseudo-column, also where the
source has a column of that name (``SELECT systimestamp FROM (SELECT 1 AS systimestamp) AS x`` is 1 on SQL Server and
the Oracle time with the name unquoted), so a column or an alias of that name is quoted on Oracle
(``ORACLE_NILADIC_WORDS``), as LEVEL is. A table alias that can start or end a join (``ORACLE_JOIN_WORDS``) is quoted:
``FROM customers left JOIN orders`` is an outer join.

Steps P2 to P15: see ``tsql.py``.
"""

import re

from dataclasses import dataclass

from sqlglot import exp

from . import tsql_binding
from .tsql_base import REFUSAL_VARIANTS, WARNING_VARIANTS, build_type, is_star

# Words that fail as bare names (measured on the engines).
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
ORACLE_JOIN_WORDS = frozenset({"CROSS", "FULL", "INNER", "JOIN", "LEFT", "NATURAL", "OUTER", "PARTITION", "RIGHT",
                               "SAMPLE", "SUBPARTITION", "USING"})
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
PG_NILADIC_WORDS = frozenset({"USER", "CURRENT_USER", "SESSION_USER", "SYSTEM_USER", "CURRENT_DATE", "CURRENT_TIME",
                              "CURRENT_TIMESTAMP", "LOCALTIME", "LOCALTIMESTAMP", "CURRENT_ROLE", "CURRENT_CATALOG",
                              "CURRENT_SCHEMA"})
PG_COLUMN_WORDS = frozenset("""
ANALYSE ANALYZE AND ANY ARRAY AS ASC ASYMMETRIC AUTHORIZATION BINARY BOTH CASE CAST CHECK COLLATE COLLATION COLUMN
CONCURRENTLY CONSTRAINT CREATE CROSS DEFAULT DEFERRABLE DESC DISTINCT DO ELSE END EXCEPT FETCH FOR FOREIGN FREEZE FROM
FULL GRANT GROUP HAVING ILIKE IN INITIALLY INNER INTERSECT INTO IS ISNULL JOIN LATERAL LEADING LEFT LIKE LIMIT NATURAL
NOT NOTNULL OFFSET ON ONLY OR ORDER OUTER OVERLAPS PLACING PRIMARY REFERENCES RETURNING RIGHT SELECT SIMILAR SOME
SYMMETRIC TABLE TABLESAMPLE THEN TO TRAILING UNION UNIQUE USING VARIADIC VERBOSE WHEN WHERE WINDOW WITH
""".split()) | {"TRUE", "FALSE", "NULL", "ALL"} | PG_NILADIC_WORDS

WORDS = {
    ("oracle", "column"): ORACLE_COLUMN_WORDS, ("oracle", "table"): ORACLE_TABLE_ALIAS_WORDS,
    ("oracle", "alias"): ORACLE_ALIAS_WORDS | ORACLE_NILADIC_WORDS,
    ("oracle", "table_alias"): ORACLE_TABLE_ALIAS_WORDS | ORACLE_JOIN_WORDS,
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


def regclass_part(name, exact=False):
    """One part of a PostgreSQL regclass text (``to_regclass``, ``nextval``): in lower case without quotes when it is a
    plain name (with ``exact``, the spelling of the catalogue: when it is in lower case already), else quoted."""
    if PG_FOLDED.fullmatch(name) or not exact and is_plain(name, "postgres", "table"):
        return name.lower()
    return '"%s"' % name.replace('"', '""')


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


USER_REF = "tsql_user_ref"


def _ours(node):
    """True for a node of the user's statement (or a copy of it) that the rename pass may change: it has a nid of the
    first numbering, and no rule made it (``tsql_rule_made``, set by the second numbering) or marked it raw. A node with
    the mark ``USER_REF`` is a reference that a rule made to a name of the user."""
    if node is None or node.meta_get("tsql_raw"):
        return False
    return bool(node.meta_get(USER_REF)) or node.meta_get("nid") is not None and not node.meta_get("tsql_rule_made")


def _set(identifier, new):
    """Give ``identifier`` the text and quoting of ``new``; True when that changed it."""
    changed = identifier.name != new.this or bool(identifier.args.get("quoted")) != bool(new.args.get("quoted"))
    identifier.set("this", new.this)
    identifier.set("quoted", new.args.get("quoted"))
    return changed


def _fit_names(root, rc):
    if rc.postgres:
        if any(len(ident.name.encode("utf-8")) > PG_MAX_NAME for ident in root.find_all(exp.Identifier)):
            rc.warn("W20", rule="N04")
        return
    names = [(ident, ident.name) for ident in root.find_all(exp.Identifier)]
    if not any('"' in name for _, name in names):
        return
    spelled = {}
    for ident, name in names:
        if spelled.setdefault(name.replace('"', "'").lower(), name.lower()) != name.lower():
            rc.refuse("R25", node=ident, detail="Oracle cannot hold a double quote in a name, and with ' in its place "
                                                "two names of the statement are the same: give one of them another "
                                                "name")
        ident.set("this", name.replace('"', "'"))
    rc.warn("W20", rule="N04", text=WARNING_VARIANTS["W20_quote"])
    rc.applied("N04")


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


def shown_item(ref, info):
    """The select item of the column reference ``ref`` for a ``*``: a json column (``ColumnInfo`` ``info``) as text."""
    if getattr(info, "jsonb_kind", None) != "json":
        return ref
    return exp.Alias(this=exp.Cast(this=ref, to=exp.DataType.build("TEXT")),
                     alias=catalogue_ident(info.name, "postgres", "alias"))


def n08_expand_star(root, rc):
    """N08: write out a ``*`` that the target cannot keep as it is. PostgreSQL: when a source of the ``*`` or ``t.*``
    has a column that needs a per-column rule, each catalogue table shows its columns and each other source stays
    ``t.*``. Oracle: a bare ``*`` beside another select item becomes one ``t.*`` for each source (its grammar has the
    bare ``*`` only alone). Refused when such a source has no name of its own in the query."""
    if not rc.enabled("N08"):
        return
    for select in list(root.find_all(exp.Select, exp.Returning)):
        if not any(is_star(item) for item in select.expressions):
            continue
        found = output_sources(select) if isinstance(select, exp.Returning) else sources_of(select)
        sources = [(source, _star_table(source, rc)) for source in found]
        new_items, changed = [], False
        for item in select.expressions:
            bare = isinstance(item, exp.Star)
            shown = sources if bare else [s for s in sources if is_star(item) and s[0].name == item.table.lower()][:1]
            columns = any(info is not None and any(needs_expansion(c, rc.target) for c in info.columns.values())
                          for _, info in shown)
            if not columns and not (rc.oracle and bare and len(select.expressions) > 1 and shown):
                new_items.append(item)
                continue
            for source, info in shown:
                qualifier = _star_qualifier(source, sources, item, rc) if not bare or not columns or len(sources) > 1 \
                    else None
                for col in info.columns.values() if columns and info is not None else (None,):
                    shown_name = exp.Star() if col is None else catalogue_ident(col.name, rc.target, "column")
                    ref = exp.Column(this=shown_name, table=qualifier)
                    ref = ref.copy()
                    ref.meta["nid"] = -1
                    for ident in ref.find_all(exp.Identifier):
                        ident.meta["nid"] = -1
                    if col is None:
                        new_items.append(ref)
                        continue
                    ref.meta["tsql_col"] = info.key + (col.name.lower(),)
                    if col.tsql:
                        ref.type = build_type(col.tsql)
                    new_items.append(shown_item(ref, col))
            changed = True
        if changed:
            select.set("expressions", new_items)
            rc.applied("N08")


def _star_table(source, rc):
    unpivoted = source.pivot is not None and source.pivot.args.get("unpivot")
    return catalogue_table(Source(source.node) if unpivoted else source, rc)


def _star_qualifier(source, sources, star, rc):
    if source.ident is None or sum(other.name == source.name for other, _ in sources) > 1:
        rc.refuse("R25", node=star, detail="the * must be written as one name.* for each table, and a table of the "
                                           "FROM has no name of its own: give each table an alias")
    return source.ident


@dataclass(frozen=True, eq=False)
class Source:
    node: object
    pivot: object = None
    called: object = None

    @property
    def ident(self):
        if self.called is not None:
            return self.called
        alias = (self.node if self.pivot is None else self.pivot).args.get("alias")
        if isinstance(alias, exp.TableAlias):
            return alias.this if isinstance(alias.this, exp.Identifier) else None
        named = self.pivot is None and isinstance(self.node, exp.Table) and isinstance(self.node.this, exp.Identifier)
        return self.node.this if named else None

    @property
    def name(self):
        return self.ident.name.lower() if self.ident is not None else ""


@dataclass(frozen=True, eq=False)
class Bound:
    source: object = None
    spelled: object = None
    hidden: bool = False


def _target(write):
    table = tsql_binding.delete_target(write) if isinstance(write, exp.Delete) else write.this
    return table.this if isinstance(table, exp.Schema) else table


def output_sources(returning):
    return [Source(_target(returning.parent), called=exp.to_identifier(name)) for name in ("inserted", "deleted")]


def holder_of(node):
    node = node.parent
    while node is not None and not isinstance(node, exp.CTE):
        if isinstance(node, exp.Pivot) or tsql_binding.is_holder(node):
            return node
        node = node.parent
    return None


def sources_of(holder):
    if isinstance(holder, exp.Pivot):
        return [Source(holder.parent)]
    nodes = [node for node, _ in tsql_binding.joined_relations(holder)]
    if not isinstance(holder, exp.Select):
        others = tsql_binding.relations(holder)
        if isinstance(holder, exp.Insert):
            others.append(_target(holder))
        nodes += [node for node in others if isinstance(node, exp.Expr) and not isinstance(node, exp.Tuple)
                  and all(node is not known for known in nodes)]
    return [Source(node, (node.args.get("pivots") or [None])[-1]) for node in nodes]


def catalogue_table(source, rc):
    node = source.node
    if source.pivot is not None or not isinstance(node, exp.Table) or tsql_binding.cte_of(node) is not None:
        return None
    return rc.table(node)


class Names:
    def __init__(self, root, rc):
        self.rc = rc
        self.scopes = {}
        self.outer = {}
        self.shown = {}
        self.order_aliases = _order_aliases(root, rc)
        self.columns = [column for column in root.find_all(exp.Column) if _ours(column)]
        self.bound = {id(column): self._bind(column) for column in self.columns}

    def scope(self, holder):
        found = self.scopes.get(id(holder))
        if found is None:
            found = self.scopes[id(holder)] = {}
            for source in sources_of(holder):
                found.setdefault(source.name, []).append(source)
        return found

    def sources(self, holder):
        return [source for sources in self.scope(holder).values() for source in sources]

    def holders(self, node):
        holder = holder_of(node)
        while holder is not None:
            yield holder
            if id(holder) not in self.outer:
                self.outer[id(holder)] = holder_of(holder)
            holder = self.outer[id(holder)]

    def names_of(self, source):
        key = id(source.node), source.pivot is not None
        if key in self.shown:
            return self.shown[key]
        self.shown[key] = {}
        node = source.node
        alias = node.args.get("alias")
        listed = {c.name.lower(): c for c in (alias.columns if isinstance(alias, exp.TableAlias) else None) or ()
                  if isinstance(c, exp.Identifier)}
        cte = tsql_binding.cte_of(node) if isinstance(node, exp.Table) else None
        if source.pivot is not None:
            out = self._pivot_names(source)
        elif listed:
            out = listed
        elif cte is not None:
            alias = cte.args["alias"]
            out = {c.name.lower(): c for c in alias.columns or ()} or self.items_of(cte.this)
        else:
            out = self.items_of(node.this) if isinstance(node, (exp.Subquery, exp.Lateral)) else {}
        self.shown[key] = out
        return out

    def _pivot_names(self, source):
        out, made = {}, []
        for field in source.pivot.args.get("fields") or ():
            if source.pivot.args.get("unpivot"):
                made += list(source.pivot.expressions) + [field.this]
            else:
                made += [entry.args.get("alias") for entry in field.expressions]
        for item in made:
            ident = item.this if isinstance(item, exp.Column) else item
            if isinstance(ident, exp.Identifier):
                out.setdefault(ident.name.lower(), ident)
        self._add_names(out, Source(source.node))
        return out

    def _add_names(self, out, source):
        info = catalogue_table(source, self.rc)
        names = self.names_of(source) if info is None else {
            lower: catalogue_ident(column.name, self.rc.target, "column") for lower, column in info.columns.items()}
        for lower, ident in names.items():
            out.setdefault(lower, ident)

    def items_of(self, query):
        select = tsql_binding.first_select(query)
        if select is None:
            return {}
        out, stars = {}, []
        for item in select.expressions:
            if is_star(item):
                stars.append(item.table.lower() if isinstance(item, exp.Column) else "")
                continue
            ident = item.args.get("alias") if isinstance(item, exp.Alias) else (
                item.this if isinstance(item, exp.Column) else None)
            if isinstance(ident, exp.Identifier):
                out.setdefault(ident.name.lower(), ident)
        for qualifier in stars:
            for source in self.scope(select).get(qualifier, ()) if qualifier else self.sources(select):
                self._add_names(out, source)
        return out

    def _bind(self, column):
        if id(column) in self.order_aliases:
            return Bound()
        known = isinstance(column.this, exp.Star) or self.rc.column(column) is not None
        if isinstance(column.args.get("table"), exp.Identifier):
            source, hidden = self._qualified(column)
            spelled = None if known or source is None else self._spelled(source, column.name.lower())
            return Bound(source, spelled, hidden)
        return Bound() if known else Bound(None, self._unqualified(column))

    def shows(self, source, name, key=None):
        info = catalogue_table(source, self.rc)
        if info is not None:
            return info.key == tuple(key[:-1]) if key else name in info.columns
        return name in self.names_of(source) or len(self.sources(holder_of(source.node))) == 1

    def _qualified(self, column):
        name = column.table.lower()
        found = (self.scope(holder)[name] for holder in self.holders(column) if name in self.scope(holder))
        nearest = next(found, None)
        if nearest is None:
            return None, False
        parts = column.args.get("db") or column.args.get("catalog")
        clear = not parts or len(nearest) == 1 and (self._is_table(nearest[0], column) or next(found, None) is None)
        return nearest[0], not clear

    def _is_table(self, source, column):
        node = source.node
        if source.pivot is not None or not isinstance(node, exp.Table) or node.alias or tsql_binding.cte_of(node):
            return False
        home = (self.rc.schema.home or "").lower() if self.rc.schema is not None else ""
        return (node.db or "dbo").lower() == (column.db or "dbo").lower() \
            and (node.catalog or home).lower() == (column.catalog or home).lower()

    def _spelled(self, source, name):
        info = catalogue_table(source, self.rc)
        if info is not None:
            column = info.columns.get(name)
            return catalogue_ident(column.name, self.rc.target, "column") if column is not None else None
        ident = self.names_of(source).get(name)
        return ident if ident is not None and (ident.parent is not None or ident.args.get("quoted")) else None

    def _unqualified(self, column):
        name = column.name.lower()
        if isinstance(column.parent, exp.Ordered) and isinstance(column.parent.parent, exp.Order) \
                and isinstance(column.parent.parent.parent, exp.SetOperation):
            found = self.items_of(column.parent.parent.parent).get(name)
            if found is not None:
                return found
        for holder in self.holders(column):
            found = []
            for source in self.sources(holder):
                info = catalogue_table(source, self.rc)
                if info is not None:
                    if name in info.columns:
                        found.append(catalogue_ident(info.columns[name].name, self.rc.target, "column"))
                elif name in self.names_of(source):
                    found.append(self.names_of(source)[name])
            if found:
                return found[0] if len(found) == 1 else None
        return None


# -- the rename pass (P13) ----------------------------------------------------------------------------------------

def rename(root, rc):
    """N01-N04, N06, N07: write every name of the statement for the target (refuses R11, R12, R13). ``Names`` finds
    what each name reads first; then the definitions are written (tables, aliases, column lists, output aliases), and
    each reference copies the spelling of its definition. PostgreSQL keeps the column list of a VALUES table and of an
    APPLY as written (``AS v("Price")``), with quotes where the name needs them."""
    target = rc.target
    _fit_names(root, rc)
    names = Names(root, rc)
    ctes = {}
    for table in root.find_all(exp.Table):
        cte = tsql_binding.cte_of(table) if not tsql_binding.made_dual(table) else None
        if cte is not None:
            ctes[id(table)] = cte

    for alias in root.find_all(exp.TableAlias):
        _rename_alias(alias, rc)

    hiding = {_key(cte.args["alias"].this, target) for cte in root.find_all(exp.CTE)}
    for table in list(root.find_all(exp.Table)):
        if not _ours(table) and not _ours(table.this):
            continue
        if isinstance(table.this, exp.Dot):
            rc.refuse("R11", node=table)
            continue
        if id(table) in ctes:
            if isinstance(table.this, exp.Identifier):
                _set(table.this, ctes[id(table)].args["alias"].this)
        else:
            _rename_table(table, rc.table(table), rc, hiding)
        _rename_table_alias(table, target, rc)
    if target == "oracle" and hiding:
        _rename_hiding_ctes(root, ctes, hiding, rc)

    links = sorted(rc.data.get("links") or ())
    if len(links) > MAX_LINKS:
        rc.refuse("R25", node=root, detail="the statement reads %d databases over database links (%s), but Oracle "
                                          "opens at most %d links in one session (OPEN_LINKS, ORA-02020); split it "
                                          "into statements that read at most %d of them"
                  % (len(links), ", ".join(links), MAX_LINKS, MAX_LINKS))

    header = header_select(root)
    for alias in list(root.find_all(exp.Alias)):
        ident = alias.args.get("alias")
        if not isinstance(ident, exp.Identifier) or not _ours(ident):
            continue
        name = ident.name
        if header is not None and alias.parent is header:
            new = header_ident(name, target)
        else:
            new = free_ident(name, target, "alias")
        if _set(ident, new):
            rc.applied("N03" if reserved(name, target, "alias") else "N02")

    _rename_columns(names, rc)
    if target == "oracle":
        _qualify_order_expressions(root, rc, names)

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
                free_ident(ident.name, target, "column")
            if _set(ident, new):
                rc.applied("N01")
    _plain_names(root, rc)
    return root


def _rename_alias(alias, rc):
    target = rc.target
    holder = alias.parent
    if isinstance(holder, exp.Table) and not isinstance(holder.this, exp.Func):
        return
    kind = "table" if isinstance(holder, exp.CTE) else "table_alias"
    if _ours(alias.this) and _set(alias.this, free_ident(alias.this.name, target, kind)):
        rc.applied("N01")
    folded = isinstance(holder, (exp.CTE, exp.Subquery))
    for column in alias.columns or ():
        if not _ours(column):
            continue
        name = column.name
        new = free_ident(name, target, "alias") if folded else exp.Identifier(
            this=name, quoted=bool(column.args.get("quoted")) or not is_plain(name, target, "column"))
        if _set(column, new):
            rc.applied("N02")


def _plain_names(root, rc):
    pattern = ORACLE_PLAIN if rc.oracle else PG_PLAIN
    for ident in root.find_all(exp.Identifier):
        if ident.args.get("quoted"):
            continue
        read = isinstance(ident.parent, exp.Column) and ident.arg_key == "this" and not ident.meta_get("tsql_raw")
        if not pattern.fullmatch(ident.name) or (read and ident.name != "ROWNUM"
                                                 and reserved(ident.name, rc.target, "column")):
            rc.refuse("R25", node=ident, detail="the name [%s] would lose its quotes in this form: give it a name of "
                                                "letters, digits and _ that is no word of the target"
                                                % " ".join(ident.name.split())[:60])


NOT_IN_LINK = ("the catalogue holds no table {name} in the database {database} (SQL Server raises Msg 208 for a name "
               "that is not there), and the home database holds one, which the name without its owner can reach over "
               "the database link: add the table to the catalogue, or name its owner")


def _rename_table(table, info, rc, hiding=()):
    """Write the parts of one table reference. ``hiding``: the CTE names of the statement as the target reads them."""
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
        if link is not None and dbo and schema.table(None, None, table.name) is not None \
                and any(key[0] == catalog.lower() for key in schema.tables):
            rc.refuse("R25", node=table, detail=NOT_IN_LINK.format(name=" ".join(table.name.split())[:60],
                                                                   database=catalog))
        name_ident = free_ident(table.name, target, "table")
        if target == "postgres" and db is not None and db.lower() == "dbo":
            owner_ident = exp.Identifier(this="public", quoted=False)
        else:
            owner_ident = free_ident(db, target, "table") if not dbo else None
    if db is not None and db.lower() == "dbo" and catalog is None and not rc.enabled("N06"):
        # negative control (_disabled N06): the dbo of the T-SQL stays in the text
        owner_ident = exp.Identifier(this=db, quoted=False)
    if target == "postgres" and owner_ident is None and _key(name_ident, target) in hiding \
            and _hiding_cte(table, _key(name_ident, target), target) is not None:
        owner_ident = exp.Identifier(this="public", quoted=False)
    table.set("catalog", None)
    table.set("db", owner_ident)
    if target == "oracle" and info is not None and info.link:
        rc.data.setdefault("links", set()).add(info.link.upper())  # also a synonym that reaches a linked object
    if target == "oracle" and link:
        rc.data.setdefault("links", set()).add(link.upper())
        text = '"%s"' % name_ident.name if name_ident.args.get("quoted") else name_ident.name
        table.set("this", exp.Var(this="%s@%s" % (text, link.upper())))
        if not table.alias:
            table.set("alias", _own_alias(name_ident, target))
        rc.applied("N07")
        return
    table.set("this", name_ident)
    if catalog is not None:
        rc.applied("N07")
    elif db is not None and db.lower() == "dbo" and rc.enabled("N06"):
        rc.applied("N06")
    elif table.sql(dialect="tsql") != before:
        rc.applied("N01")


def _own_alias(ident, target):
    quoted = bool(ident.args.get("quoted")) or reserved(ident.name, target, "table_alias")
    return exp.TableAlias(this=exp.Identifier(this=ident.name, quoted=quoted))


def _hiding_cte(table, key, target):
    """The CTE that the target would read for the table name ``key``: one of an enclosing WITH before the CTE that
    holds the table, on Oracle also that CTE and those after it (ORA-32039, ORA-32031), or None."""
    child, node = table, table.parent if not isinstance(table.parent, exp.Into) else None
    while node is not None:
        with_ = node if isinstance(node, exp.With) else node.args.get("with_")
        if with_ is not None and (with_ is not child or target == "oracle"):
            for cte in with_.expressions:
                if cte is child and target != "oracle":
                    break
                if _key(cte.args["alias"].this, target) == key:
                    return cte
        child, node = node, node.parent
    return None


def _rename_hiding_ctes(root, ctes, hiding, rc):
    """Oracle reads a CTE for each table of its name, also for ``OWNER.NAME`` and for DUAL (not for ``NAME@LINK``): such
    a CTE gets another name, and a reference to it without an alias gets the old name as its alias."""
    for table in list(root.find_all(exp.Table)):
        if id(table) in ctes or not isinstance(table.this, exp.Identifier) or _key(table.this, rc.target) not in hiding:
            continue
        cte = _hiding_cte(table, _key(table.this, rc.target), rc.target)
        while cte is not None:
            old = cte.args["alias"].this
            used = {_key(ident, rc.target) for ident in root.find_all(exp.Identifier)}
            short = old.name.encode()[:110].decode(errors="ignore")
            new = exp.Identifier(this=short + "_cte", quoted=old.args.get("quoted"))
            while _key(new, rc.target) in used:
                new.set("this", new.name + "_")
            for reference in root.find_all(exp.Table):
                if ctes.get(id(reference)) is cte:
                    if not reference.alias:
                        reference.set("alias", _own_alias(old, rc.target))
                    _set(reference.this, new)
            _set(old, new)
            rc.applied("N01")
            cte = _hiding_cte(table, _key(table.this, rc.target), rc.target)


def _rename_table_alias(table, target, rc):
    alias = table.args.get("alias")
    if alias is None or alias.this is None:
        return None
    ident = alias.this
    if _ours(ident):
        new = free_ident(ident.name, target, "table_alias")
        if new.args.get("quoted") and reserved(ident.name, target, "table_alias"):
            rc.applied("N03")
        _set(ident, new)
    return ident


def header_select(root):
    """The select whose output aliases are the result header (None for a write)."""
    node = tsql_binding.wrapped_set(root)
    while isinstance(node, (exp.SetOperation, exp.Subquery)):
        node = node.this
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
                rc.refuse("R49", node=column, message=REFUSAL_VARIANTS["R49_ambiguous"].format(column=column.name))
            if len(found) == 1 and found[0] is not None:
                out[id(column)] = found[0]
    return out


def _qualify_order_expressions(root, rc, names):
    """Oracle reads a select-list alias also inside an ORDER BY expression, where T-SQL reads the column of the FROM
    table (``.. AS CREDIT_LIMIT .. ORDER BY credit_limit + 0``). An unqualified column of an ORDER BY expression that
    has the written spelling of an output alias gets the qualifier of the one source of its query that shows it;
    refused when that is not known."""
    for holder in list(root.find_all(exp.Select)):
        order = holder.args.get("order")
        if order is None:
            continue
        keys = {_key(item.args["alias"], "oracle") for item in holder.expressions
                if isinstance(item, exp.Alias) and isinstance(item.args.get("alias"), exp.Identifier)}
        if not keys:
            continue
        for ordered in order.expressions:
            for column in ordered.find_all(exp.Column):
                if id(column) in names.order_aliases or column.table or not isinstance(column.this, exp.Identifier) \
                        or column.find_ancestor(exp.Select) is not holder or _key(column.this, "oracle") not in keys:
                    continue
                key = column.meta_get("tsql_col")
                found = [source for source in names.sources(holder) if names.shows(source, column.name.lower(), key)]
                if len(found) != 1 or found[0].ident is None:
                    rc.refuse("R25", node=column, detail="the ORDER BY expression reads %s, which is also an output "
                                                         "alias; write the table name before it" % column.name)
                    continue
                column.set("table", _copy(found[0].ident))
                rc.applied("N02")


def _copy(ident):
    return exp.Identifier(this=ident.name, quoted=ident.args.get("quoted"))


def _rename_columns(names, rc):
    written = set()
    for column in reversed(names.columns):
        chain = []
        while column is not None and id(column) not in written:
            written.add(id(column))
            chain.append(column)
            spelled = names.bound[id(column)].spelled
            defining = spelled.parent if spelled is not None else None
            column = defining if isinstance(defining, exp.Column) and id(defining) in names.bound else None
        for item in reversed(chain):
            if _column_name(item, rc, names):
                rc.applied("N01")


def _column_name(column, rc, names):
    """Write one column reference; True when its text changed."""
    target = rc.target
    ident = column.this
    alias = names.order_aliases.get(id(column))
    if alias is not None:
        # N02: the defining spelling of the alias (the alias loop of rename() wrote it)
        if _set(ident, alias):
            rc.applied("N02")
        return False
    bound = names.bound[id(column)]
    if bound.hidden:
        rc.refuse("R25", node=column, detail="two tables of the statement have the name %s, and the target knows a "
                                             "table in a column name by that name only: give each of them an alias"
                                             % " ".join(column.table.split())[:60])
    changed = False
    for part in ("db", "catalog"):
        if column.args.get(part) is not None:
            column.set(part, None)
            rc.applied("N06")
    table_ident = column.args.get("table")
    if isinstance(table_ident, exp.Identifier):
        source = bound.source.ident if bound.source is not None else None
        new = source if source is not None else free_ident(table_ident.name, target, "table_alias")
        changed |= _set(table_ident, new)
    if not isinstance(ident, exp.Identifier):
        return changed
    info = rc.column(column)
    if info is not None:
        return _set(ident, catalogue_ident(info.name, target, "column")) or changed
    if bound.spelled is not None:
        return _set(ident, bound.spelled) or changed
    return _set(ident, free_ident(ident.name, target, "column")) or changed


def _key(ident, target):
    if ident.args.get("quoted"):
        return ident.name
    return ident.name.upper() if target == "oracle" else ident.name.lower()


__all__ = ["rename", "n05_string_alias", "n08_expand_star", "catalogue_ident", "free_ident", "header_ident",
           "header_select", "is_plain", "reserved"]
