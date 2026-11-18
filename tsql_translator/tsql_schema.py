"""Catalogue document -> T-SQL-typed schema for the translator.

``build(document)`` gives the ``TsqlSchema`` of a catalogue document: a plain dict that describes the tables and
columns of one target database (``"kind": "oracle"`` or ``"kind": "postgres"``; docs/schema.md has the format). It
builds:

* ``mapping``: a SQLGlot ``MappingSchema(dialect="tsql")``. Keys are lower case (the T-SQL dialect normalises every
  identifier, also bracketed ones). Values are T-SQL type texts from the declared type mapping (the translator
  reasons with T-SQL types).
* ``side``: a dict keyed by lower-case ``(catalog, schema, table)`` -> ``TableInfo`` and ``(catalog, schema, table,
  column)`` -> ``ColumnInfo`` with the exact names, the target type, nullability, keys, the flags of the optional
  Odoo profile and synonyms.

Levels: Oracle ``catalog`` = database (the home database without a link, plus one per link), ``schema`` = owner.
The session user's own objects, its private synonyms and the PUBLIC synonyms are added as ``<home>.dbo.<name>`` in
that order of precedence, so bare and ``dbo.`` names resolve as Oracle resolves them for the session.
PostgreSQL: ``catalog`` = the database of the target, ``schema`` "dbo" (stands for ``public``; ``public`` is added too).

A column of a document may carry ``tsql_type``: the SQL Server type when the caller knows it (the test fixture
does). A PostgreSQL column may carry ``field`` (``ttype``, ``translate``, ``company_dependent``) and a table
``model``: the Odoo profile reads them (``for_profile``); without the profile they are ignored.
"""

import copy
import hashlib
import json
import re
from dataclasses import dataclass, field

from sqlglot.schema import MappingSchema

ORACLE_LINK = re.compile(r"[A-Za-z][A-Za-z0-9_$#]*(?:\.[A-Za-z][A-Za-z0-9_$#]*)*(?:@[A-Za-z0-9_$#]+)?")
TRANSLATED_TTYPES = ("char", "text", "html")
COMPANY_TTYPE = {"float": "float", "monetary": "float", "integer": "int", "many2one": "int", "boolean": "bit",
                 "date": "date", "datetime": "datetime"}



@dataclass(slots=True)
class ColumnInfo:
    name: str                      # exact catalogue spelling
    tsql: str | None               # T-SQL type text; None: no T-SQL type (SDO_GEOMETRY, R45)
    target_type: str               # Oracle DATA_TYPE / PostgreSQL format_type text
    precision: int | None = None
    scale: int | None = None
    length: int | None = None
    nullable: bool = True
    keys: tuple = ()               # "P" / "U" / "R"
    identity: bool | None = None   # None: the catalogue does not say
    virtual: bool | None = None    # an Oracle virtual column; None: the catalogue does not say
    default: str | None = None
    ttype: str | None = None       # Odoo field type
    translate: bool = False        # Odoo translatable field (jsonb)
    company_dependent: bool = False
    jsonb_kind: str | None = None  # "translate" | "company" | "json" | None
    table: tuple = ()              # side key of the table


@dataclass(slots=True)
class TableInfo:
    catalog: str                   # database (exact)
    schema: str                    # owner / PostgreSQL schema (exact)
    name: str                      # exact catalogue spelling
    kind: str                      # TABLE / VIEW / MATERIALIZED VIEW; table / view / matview
    columns: dict = field(default_factory=dict)   # lower name -> ColumnInfo
    keys: list = field(default_factory=list)      # [{"type": "P"|"U", "columns": [exact names]}]
    synonym: str | None = None     # set on a <home>.dbo entry reached through a synonym (the synonym name)
    link: str | None = None        # Oracle DB link text of a linked database
    own: bool = False              # Oracle: an object of the session user
    model: str | None = None       # Odoo model
    key: tuple = ()                # side key of the table itself


class TsqlSchema:
    """The typed catalogue of one target (read-only once built)."""

    def __init__(self, kind, home, links=None, session_user=None, signature="", version=None, failed=None):
        self.kind = kind
        self.home = home
        self.links = dict(links or {})
        self.session_user = session_user
        self.signature = signature
        self.version = version
        self.failed = failed
        self.side = {}
        self.tables = {}
        self.owners = {}           # lower table name -> sorted owners of the home database (R13)
        self.sequences = {}
        self.mapping = MappingSchema({}, dialect="tsql")
        self.document = None       # build(): a copy of a document with Odoo flags (for_profile), else None
        self.plain = None          # the same document built without its Odoo flags (for_profile)

    @property
    def short_signature(self):
        return (self.signature or "")[:12] or None

    def table(self, catalog, schema, name):
        """TableInfo of (catalog or home, schema or dbo, name), case-insensitive, or None."""
        if not name:
            return None
        key = ((catalog or self.home or "").lower(), (schema or "dbo").lower(), name.lower())
        return self.side.get(key)

    def link_of(self, catalog):
        """The DB link text of a linked Oracle database (catalog), or None for the home database."""
        if not catalog or catalog.lower() == (self.home or "").lower():
            return None
        for db, link in self.links.items():
            if db.lower() == catalog.lower():
                return link
        return None


# -- type mapping -------------------------------------------------------------------------------------

def _int(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except ValueError:
        return None


def oracle_tsql_type(data_type, precision=None, scale=None, length=None):
    """T-SQL type text of an Oracle column, or None (SDO_GEOMETRY: R45)."""
    t = (data_type or "").upper()
    p, s, n = _int(precision), _int(scale), _int(length)
    if t == "NUMBER":
        if p is None and s is None:
            return "float"
        if p is None:
            return "decimal(38,%d)" % (s or 0)
        if not s:
            if p <= 9:
                return "int"
            if p <= 18:
                return "bigint"
            return "decimal(%d,0)" % min(p, 38)
        if s < 0 or s > p:
            return "float"
        return "decimal(%d,%d)" % (min(p, 38), s)
    if t in ("FLOAT", "BINARY_DOUBLE"):
        return "float"
    if t == "BINARY_FLOAT":
        return "real"
    if t == "DATE":
        return "datetime"
    if t.startswith("TIMESTAMP"):
        if "TIME ZONE" in t:
            return "datetimeoffset"
        found = re.search(r"\((\d)\)", t)
        return "datetime2(%s)" % (found.group(1) if found else "6")
    if t == "VARCHAR2":
        return "varchar(%s)" % (n if n and n <= 8000 else "max")
    if t == "NVARCHAR2":
        return "nvarchar(%s)" % (n if n and n <= 4000 else "max")
    if t == "CHAR":
        return "char(%d)" % (n or 1)
    if t == "NCHAR":
        return "nchar(%d)" % (n or 1)
    if t in ("CLOB", "LONG"):
        return "varchar(max)"
    if t == "NCLOB":
        return "nvarchar(max)"
    if t == "RAW":
        return "varbinary(%d)" % (n or 1)
    if t in ("BLOB", "LONG RAW"):
        return "varbinary(max)"
    if t in ("ROWID", "UROWID"):
        return "varchar(18)"
    if t == "SDO_GEOMETRY":
        return None
    return "nvarchar(max)"


PG_TYPE = re.compile(r"^\s*([a-z ]+?)\s*(?:\(([\d, ]+)\))?\s*(without time zone|with time zone)?\s*(\[\])?\s*$")


def pg_tsql_type(type_text, field=None):
    """T-SQL type text of a PostgreSQL column from its format_type text (and the Odoo field of a jsonb column)."""
    text = (type_text or "").strip().lower()
    found = PG_TYPE.match(text)
    if not found or found.group(4):
        return "nvarchar(max)"
    base, params, zone = found.group(1), found.group(2), found.group(3)
    args = [a.strip() for a in params.split(",")] if params else []
    if base in ("integer", "int", "int4", "serial"):
        return "int"
    if base in ("bigint", "int8", "bigserial", "oid"):
        return "bigint"
    if base in ("smallint", "int2"):
        return "smallint"
    if base in ("boolean", "bool"):
        return "bit"
    if base == "date":
        return "date"
    if base in ("numeric", "decimal"):
        if len(args) == 2:
            return "decimal(%s,%s)" % (args[0], args[1])
        if len(args) == 1:
            return "decimal(%s,0)" % args[0]
        return "float"
    if base in ("double precision", "float8"):
        return "float"
    if base in ("real", "float4"):
        return "real"
    if base in ("timestamp", "timestamp without time zone"):
        return "datetimeoffset" if zone == "with time zone" else "datetime"
    if base in ("timestamptz", "timestamp with time zone"):
        return "datetimeoffset"
    if base in ("time", "time without time zone"):
        return "time"
    if base in ("character varying", "varchar"):
        return "nvarchar(%s)" % args[0] if args else "nvarchar(4000)"
    if base in ("character", "char", "bpchar"):
        return "nchar(%s)" % (args[0] if args else "1")
    if base == "text":
        return "nvarchar(max)"
    if base == "bytea":
        return "varbinary(max)"
    if base == "uuid":
        return "uniqueidentifier"
    if base == "jsonb":
        kind = jsonb_kind(field)
        if kind == "translate":
            return "nvarchar(4000)"
        if kind == "company":
            return COMPANY_TTYPE.get((field or {}).get("ttype"), "nvarchar(4000)")
        return "nvarchar(max)"
    return "nvarchar(max)"


def _truthy(value):
    if isinstance(value, str):
        return value.strip().lower() not in ("", "false", "0", "none", "f")
    return bool(value)


def jsonb_kind(field):
    """'translate', 'company' or 'json' for the Odoo field of a jsonb column."""
    field = field or {}
    if _truthy(field.get("translate")) and field.get("ttype") in TRANSLATED_TTYPES:
        return "translate"
    if _truthy(field.get("company_dependent")):
        return "company"
    return "json"


# -- catalogue documents ------------------------------------------------------------------------------------------

def signature(doc):
    """sha256 hex of the shape of a catalogue document (no version, no counts)."""
    shape = {k: v for k, v in doc.items() if k != "version"}
    data = json.dumps(shape, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


# -- structure check ----------------------------------------------------------------------------------------------

class _Doc:
    """The structure check of one catalogue document: each problem is a ValueError that names the part."""

    def __init__(self):
        self.where = []

    def fail(self, text):
        raise ValueError("schema: %s %s (docs/schema.md)" % ("".join(self.where).lstrip(".") or "the document", text))

    def at(self, part):
        self.where.append(part)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.where.pop()
        return False

    def items(self, parent, key, what):
        """The list ``parent[key]`` (missing or null: empty), each item a dict."""
        value = parent.get(key)
        if value is None:
            return []
        with self.at("." + key):
            if not isinstance(value, list):
                self.fail("must be a list of %s objects" % what)
            for index, item in enumerate(value):
                if not isinstance(item, dict):
                    with self.at("[%d]" % index):
                        self.fail("must be an object (a %s)" % what)
        return value

    def text(self, parent, key, required=False):
        value = parent.get(key)
        if value is None:
            if required:
                self.fail('has no "%s"' % key)
            return
        if not isinstance(value, str) or (required and not value.strip()):
            with self.at("." + key):
                self.fail("must be a non-empty string" if required else "must be a string")

    def number(self, parent, key):
        value = parent.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, str))):
            with self.at("." + key):
                self.fail("must be an integer")

    def flag(self, parent, key, text=False):
        """``parent[key]`` is true, false or missing (``text``: also a string, as ``_truthy`` reads it)."""
        value = parent.get(key)
        if value is not None and not isinstance(value, (bool, str) if text else bool):
            with self.at("." + key):
                self.fail("must be true or false" + (" (or a string)" if text else ""))

    def mapping(self, parent, key, what):
        value = parent.get(key)
        if value is None:
            return
        with self.at("." + key):
            if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                      for k, v in value.items()):
                self.fail("must be an object {%s}" % what)

    def keys(self, table):
        for index, key in enumerate(self.items(table, "keys", "key")):
            with self.at(".keys[%d]" % index):
                self.text(key, "type")
                columns = key.get("columns")
                if columns is not None and (not isinstance(columns, list)
                                            or not all(isinstance(c, str) for c in columns)):
                    with self.at(".columns"):
                        self.fail("must be a list of column names")

    def columns(self, table, numbers=(), flags=()):
        columns = self.items(table, "columns", "column")
        if not columns:
            with self.at(".columns"):
                self.fail("must list the columns of the table (at least one)")
        for index, column in enumerate(columns):
            with self.at(".columns[%d]" % index):
                self.text(column, "name", required=True)
                for key in ("type", "data_type", "tsql_type", "default"):
                    self.text(column, key)
                for key in numbers:
                    self.number(column, key)
                for key in flags:
                    self.flag(column, key)
                field = column.get("field")
                if field is not None:
                    with self.at(".field"):
                        if not isinstance(field, dict):
                            self.fail("must be an object")
                        self.text(field, "ttype")
                        for key in ("translate", "company_dependent"):
                            self.flag(field, key, text=True)


def check_document(doc):
    """Check the structure of a catalogue document (docs/schema.md); raise ValueError that names the first bad part
    (for example ``schema: tables[0].columns[0] has no "name"``). Optional keys may be missing; a key that is there
    must have the documented type, down to every value that ``build`` reads (``field.ttype`` is a string, the flags
    are true or false), and a table lists at least one column."""
    check = _Doc()
    if not isinstance(doc, dict):
        check.fail("must be an object")
    check.mapping(doc, "sequences", "name: T-SQL type")
    if doc.get("kind") == "oracle":
        for key in ("home", "account"):
            check.text(doc, key)
        check.mapping(doc, "links", "database: link")
        for index, obj in enumerate(check.items(doc, "objects", "table or view")):
            with check.at(".objects[%d]" % index):
                for key in ("owner", "name"):
                    check.text(obj, key, required=True)
                for key in ("db", "type"):
                    check.text(obj, key)
                check.keys(obj)
                check.columns(obj, numbers=("precision", "scale", "length"), flags=("nullable", "identity", "virtual"))
        for index, synonym in enumerate(check.items(doc, "synonyms", "synonym")):
            with check.at(".synonyms[%d]" % index):
                for key in ("owner", "name", "target"):
                    check.text(synonym, key, required=True)
                check.text(synonym, "db")
        return
    check.text(doc, "database")
    for index, table in enumerate(check.items(doc, "tables", "table")):
        with check.at(".tables[%d]" % index):
            check.text(table, "name", required=True)
            for key in ("kind", "model"):
                check.text(table, key)
            check.keys(table)
            check.columns(table, flags=("not_null", "identity"))


# -- build --------------------------------------------------------------------------------------------------------

def build(doc, sig=None, odoo=True):
    """TsqlSchema of a catalogue document. The ``sequences`` of a document ({"schema.name": T-SQL type text}; a name
    without a schema is dbo) give NEXT VALUE FOR the declared type of its sequence (``TsqlSchema.sequences``, read by
    ``tsql_expr.sequence_type``); a sequence without an entry has no type (fail closed). ``odoo`` False ignores the
    Odoo flags of the document (``for_profile``). The caller can change ``doc`` after the build: the schema keeps a
    copy of what it reads later (``document``)."""
    sig = sig or signature(doc)
    schema = _build_oracle(doc, sig) if doc.get("kind") == "oracle" else _build_postgres(doc, sig, odoo)
    schema.sequences = _sequences(doc)
    if odoo and has_odoo_flags(doc):
        schema.document = copy.deepcopy(doc)  # the plain build of for_profile must read the document of ``sig``
    return schema


def has_odoo_flags(doc):
    """True when a PostgreSQL catalogue document holds an Odoo flag (a column ``field`` or a table ``model``)."""
    if doc.get("kind") == "oracle":
        return False
    for table in doc.get("tables") or ():
        if table.get("model"):
            return True
        for column in table.get("columns") or ():
            if column.get("field"):
                return True
    return False


def for_profile(schema, profile):
    """The schema that a translation with ``profile`` uses: ``schema`` itself for the profile "odoo" or for a
    schema without Odoo flags; else the same document built without its Odoo flags (built once per schema, from the
    copy of the document that ``build`` keeps)."""
    if schema is None or profile == "odoo" or getattr(schema, "failed", None):
        return schema
    doc = getattr(schema, "document", None)
    if doc is None:
        return schema
    plain = getattr(schema, "plain", None)
    if plain is None:
        plain = build(doc, schema.signature, odoo=False)
        schema.plain = plain
    return plain


def _sequences(doc):
    out = {}
    for name, text in (doc.get("sequences") or {}).items():
        if not isinstance(name, str) or not isinstance(text, str) or not name.strip() or not text.strip():
            continue
        key = name.strip().lower()
        out[key if "." in key else "dbo." + key] = text.strip()
    return out


def _add(schema, mapping, catalog, owner, info):
    key = (catalog.lower(), owner.lower(), info.name.lower())
    if key in schema.side:
        return schema.side[key]
    info.key = key
    schema.side[key] = info
    schema.tables[key] = info
    cols = {}
    for lower, col in info.columns.items():
        schema.side[key + (lower,)] = col
        cols[col.name] = col.tsql or "varbinary(max)"
    mapping.setdefault(catalog, {}).setdefault(owner, {})[info.name] = cols
    return info


def _alias(schema, mapping, catalog, owner, name, info, **extra):
    """Add ``info`` again under (catalog, owner, name): a synonym or a dbo name."""
    key = (catalog.lower(), owner.lower(), name.lower())
    if key in schema.side:
        return
    alias = TableInfo(catalog=info.catalog, schema=info.schema, name=info.name, kind=info.kind,
                      columns=info.columns, keys=info.keys, link=info.link, own=info.own, model=info.model,
                      key=info.key, **extra)
    schema.side[key] = alias
    schema.tables[key] = alias
    mapping.setdefault(catalog, {}).setdefault(owner, {})[name] = {
        c.name: c.tsql or "varbinary(max)" for c in info.columns.values()}


def _build_oracle(doc, sig):
    home = doc.get("home") or "HOME"
    links = {db: link for db, link in (doc.get("links") or {}).items()
             if link and db != home and ORACLE_LINK.fullmatch(str(link))}
    account = doc.get("account")
    schema = TsqlSchema("oracle", home, links, account, sig, doc.get("version"))
    mapping = {}
    by_id = {}
    owners = {}
    for obj in doc.get("objects") or ():
        db, owner, name = obj.get("db") or home, obj.get("owner"), obj.get("name")
        if not owner or not name:
            continue
        key_cols = {}
        keys = []
        for k in obj.get("keys") or ():
            if k.get("type") in ("P", "U"):
                keys.append({"type": k["type"], "columns": list(k.get("columns") or ())})
                for c in k.get("columns") or ():
                    key_cols.setdefault(c, set()).add(k["type"])
        info = TableInfo(catalog=db, schema=owner, name=name, kind=obj.get("type") or "TABLE", keys=keys,
                         link=links.get(db), own=bool(account) and db == home and owner == account)
        for c in obj.get("columns") or ():
            tsql = c.get("tsql_type") or oracle_tsql_type(c.get("data_type"), c.get("precision"), c.get("scale"),
                                                         c.get("length"))
            info.columns[c["name"].lower()] = ColumnInfo(
                name=c["name"], tsql=tsql, target_type=c.get("data_type") or "", precision=_int(c.get("precision")),
                scale=_int(c.get("scale")), length=_int(c.get("length")), nullable=c.get("nullable", True) is not False,
                keys=tuple(sorted(key_cols.get(c["name"], ()))), identity=c.get("identity"),
                virtual=c.get("virtual"), default=c.get("default"), table=(db.lower(), owner.lower(), name.lower()))
        added = _add(schema, mapping, db, owner, info)
        by_id["%s:%s.%s" % (db, owner, name)] = added
        if db == home:
            owners.setdefault(name.lower(), set()).add(owner)
    # bare and dbo names: own objects, then private synonyms, then PUBLIC synonyms
    for info in list(schema.tables.values()):
        if info.own and info.synonym is None:
            _alias(schema, mapping, home, "dbo", info.name, info)
    synonyms = [s for s in doc.get("synonyms") or () if s.get("db") == home]
    for wanted in ([account] if account else []) + ["PUBLIC"]:
        for syn in synonyms:
            if syn.get("owner") != wanted:
                continue
            target = by_id.get(syn.get("target"))
            if target is not None:
                _alias(schema, mapping, home, "dbo", syn["name"], target, synonym=syn["name"])
    # LINK.dbo.T and LINK..T: the remote session resolves T; type it when one owner of that database has T
    remote = {}
    for info in list(schema.tables.values()):
        if info.link is not None and info.synonym is None:
            remote.setdefault((info.catalog, info.name.lower()), []).append(info)
    for (db, _), found in remote.items():
        if len(found) == 1:
            _alias(schema, mapping, db, "dbo", found[0].name, found[0])
    schema.owners = {name: sorted(found) for name, found in owners.items()}
    schema.mapping = MappingSchema(mapping, dialect="tsql")
    return schema


def _build_postgres(doc, sig, odoo=True):
    database = doc.get("database") or "postgres"
    schema = TsqlSchema("postgres", database, {}, None, sig, doc.get("version"))
    mapping = {}
    for table in doc.get("tables") or ():
        name = table.get("name")
        if not name:
            continue
        key_cols = {}
        keys = []
        for k in table.get("keys") or ():
            if k.get("type") in ("P", "U"):
                keys.append({"type": k["type"], "columns": list(k.get("columns") or ())})
                for c in k.get("columns") or ():
                    key_cols.setdefault(c, set()).add(k["type"])
        info = TableInfo(catalog=database, schema="public", name=name, kind=table.get("kind") or "table", keys=keys,
                         model=table.get("model") if odoo else None)
        for c in table.get("columns") or ():
            field = (c.get("field") or {}) if odoo else {}
            type_text = c.get("type") or ""
            is_jsonb = type_text.strip().lower() == "jsonb"
            kind = jsonb_kind(field) if is_jsonb else None
            default = c.get("default")
            info.columns[c["name"].lower()] = ColumnInfo(
                name=c["name"], tsql=c.get("tsql_type") or pg_tsql_type(type_text, field), target_type=type_text,
                nullable=not c.get("not_null"), keys=tuple(sorted(key_cols.get(c["name"], ()))),
                identity=bool(default and str(default).startswith("nextval(")) or c.get("identity") or None,
                default=default, ttype=field.get("ttype"), translate=_truthy(field.get("translate")),
                company_dependent=_truthy(field.get("company_dependent")), jsonb_kind=kind,
                table=(database.lower(), "dbo", name.lower()))
            found = re.search(r"\((\d+)(?:,\s*(\d+))?\)", type_text)
            if found:
                col = info.columns[c["name"].lower()]
                if "numeric" in type_text or "decimal" in type_text:
                    col.precision, col.scale = int(found.group(1)), int(found.group(2) or 0)
                elif "char" in type_text:
                    col.length = int(found.group(1))
        added = _add(schema, mapping, database, "dbo", info)
        _alias(schema, mapping, database, "public", name, added)
    schema.mapping = MappingSchema(mapping, dialect="tsql")
    return schema
