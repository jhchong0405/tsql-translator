"""Catalogue document -> T-SQL-typed schema for the translator.

``build(document)`` gives the ``TsqlSchema`` of a catalogue document: a plain dict that describes the tables and
columns of one target database (``"kind": "oracle"`` or ``"kind": "postgres"``; docs/schema.md has the format). It
builds:

* ``mapping``: a SQLGlot ``MappingSchema(dialect="tsql")``. Keys are lower case (the T-SQL dialect normalises every
  identifier, also bracketed ones). Values are T-SQL type texts from the declared type mapping (the translator
  reasons with T-SQL types), "unknown" for a type without one.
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
import functools
import hashlib
import json
import re
from dataclasses import dataclass, field, replace

from sqlglot import exp
from sqlglot.schema import MappingSchema

ORACLE_LINK = re.compile(r"[A-Za-z][A-Za-z0-9_$#]*(?:\.[A-Za-z][A-Za-z0-9_$#]*)*(?:@[A-Za-z0-9_$#]+)?")
TRANSLATED_TTYPES = ("char", "text", "html")
COMPANY_TTYPE = {"float": "float", "monetary": "float", "integer": "int", "many2one": "int", "boolean": "bit",
                 "date": "date", "datetime": "datetime"}


@dataclass(slots=True)
class ColumnInfo:
    name: str                      # exact catalogue spelling
    tsql: str | None               # T-SQL type text; None: SDO_GEOMETRY (R45); "": not known (``known`` False)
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
    known: bool = True
    declared: str = ""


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
    twin_columns: dict = field(default_factory=dict)

    @property
    def shown_name(self):
        return self.synonym or self.name

    @property
    def identity(self):
        return self.key, self.name, self.schema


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
        self.twins = {}
        self.sequences = {}
        self.mapping = MappingSchema({}, dialect="tsql")
        self.document = None       # build(): a copy of a document with Odoo flags (for_profile), else None
        self.plain = None          # the same document built without its Odoo flags (for_profile)

    @property
    def short_signature(self):
        return (self.signature or "")[:12] or None

    def key(self, catalog, schema, name):
        return (catalog or self.home or "").lower(), (schema or "dbo").lower(), name.lower()

    def table(self, catalog, schema, name):
        """TableInfo of (catalog or home, schema or dbo, name), case-insensitive, or None."""
        return self.side.get(self.key(catalog, schema, name)) if name else None

    def with_tables(self, chosen):
        view = copy.copy(self)
        view.side, view.tables, view.mapping = dict(self.side), dict(self.tables), self.mapping.copy()
        for key, info in chosen.items():
            for lower in view.side[info.key].columns:
                view.side.pop(info.key + (lower,), None)
            view.side[info.key] = view.tables[info.key] = replace(info, synonym=None)
            view.side[key] = view.tables[key] = info
            view.side.update({info.key + (lower,): column for lower, column in info.columns.items()})
            for catalog, owner, name in {key, info.key}:
                table = exp.Table(this=exp.to_identifier(name, quoted=True), db=exp.to_identifier(owner, quoted=True),
                                  catalog=exp.to_identifier(catalog, quoted=True))
                view.mapping.add_table(table, {c.name: _mapped_type(c) for c in info.columns.values()})
        return view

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


MAX_SIZES = {"varchar": ("varchar", 8000), "char": ("varchar", 8000), "nvarchar": ("nvarchar", 4000),
             "nchar": ("nvarchar", 4000), "varbinary": ("varbinary", 8000), "binary": ("varbinary", 8000)}
MAX_PRECISION = 38
FRACTION_TYPES = ("time", "datetime2", "datetimeoffset")
MAX_FRACTION = 7
MAX_MANTISSA = 53


def limited_type(name, *params):
    """The type text ``name(params)`` within the limits of SQL Server: a longer text or binary type is the max type,
    a fraction has at most 7 digits, and a decimal whose digits decimal(38, s) cannot hold is a float, as a number
    without a precision."""
    if name in ("decimal", "numeric") and params:
        scale = params[1] if len(params) > 1 else 0
        if params[0] > MAX_PRECISION or not 0 <= scale <= params[0]:
            return "float"
    elif name == "float" and params and params[0] > MAX_MANTISSA:
        return "float"
    elif name in FRACTION_TYPES and params:
        params = (min(params[0], MAX_FRACTION),)
    elif name in MAX_SIZES and params and params[0] != "max" and params[0] > MAX_SIZES[name][1]:
        return "%s(max)" % MAX_SIZES[name][0]
    return "%s(%s)" % (name, ",".join(map(str, params))) if params else name


SIZE = re.compile(r"(-?\d{1,9}|max|\*)(?: (?:char|byte))?")


def split_type(text):
    head, bracket, rest = " ".join((text or "").split()).lower().partition("(")
    inner, closed, tail = rest.partition(")")
    sizes = []
    if bracket:
        if not closed or "(" in rest or ")" in tail:
            return "", []
        for item in inner.split(","):
            found = SIZE.fullmatch(item.strip())
            if found is None:
                return "", []
            size = found.group(1)
            sizes.append(None if size == "*" else size if size == "max" else int(size))
    return " ".join((head + " " + tail).split()), sizes


def _below_zero(sizes):
    return bool(sizes) and isinstance(sizes[0], int) and sizes[0] < 0


TSQL_TYPES = dict(
    dict.fromkeys(("bit", "tinyint", "smallint", "int", "integer", "bigint", "smallmoney", "money", "real", "date",
                   "datetime", "smalldatetime", "uniqueidentifier", "text", "ntext", "image"), 0),
    **dict.fromkeys(("float", "time", "datetime2", "datetimeoffset", "char", "varchar", "nchar", "nvarchar", "binary",
                     "varbinary"), 1), decimal=2, numeric=2)
TSQL_SYNONYMS = {"dec": "decimal", "double precision": "float", "character": "char", "char varying": "varchar",
                 "character varying": "varchar", "national char": "nchar", "national character": "nchar",
                 "national char varying": "nvarchar", "national character varying": "nvarchar",
                 "national text": "ntext", "binary varying": "varbinary"}
TSQL_ALIASES = {"sysname": "nvarchar(128)", "rowversion": "binary(8)", "timestamp": "binary(8)"}


def sqlserver_type(text):
    """The declared SQL Server type ``text`` within the limits of SQL Server: a system type as it is written, a
    synonym, sysname and rowversion as the type that they stand for, and "" for every other text (an alias type, a
    CLR type, xml, sql_variant, a spelling error), because its rules are not known."""
    name, sizes = split_type(text)
    if name in TSQL_ALIASES and not sizes:
        return TSQL_ALIASES[name]
    kind = TSQL_SYNONYMS.get(name, name)
    if len(sizes) > TSQL_TYPES.get(kind, -1) or None in sizes or not all(
            size == "max" and kind in ("varchar", "nvarchar", "varbinary") or size != "max" and size >= 0
            for size in sizes) or (sizes and sizes[0] == 0 and kind not in FRACTION_TYPES):
        return ""
    limited = limited_type(kind, *sizes)
    written = "%s(%s)" % (kind, ",".join(map(str, sizes))) if sizes else kind
    return " ".join(text.split()) if kind == name and limited == written else limited


ORACLE_TYPES = dict(
    dict.fromkeys(("float", "real", "double precision", "binary_double"), "float"),
    **dict.fromkeys(("clob", "long"), "varchar(max)"), **dict.fromkeys(("blob", "long raw"), "varbinary(max)"),
    **dict.fromkeys(("rowid", "urowid"), "varchar(18)"), binary_float="real", date="datetime", nclob="nvarchar(max)")
ORACLE_SIZED = {"varchar2": ("varchar", "max"), "varchar": ("varchar", "max"), "char varying": ("varchar", "max"),
                "character varying": ("varchar", "max"), "nvarchar2": ("nvarchar", "max"),
                "nchar varying": ("nvarchar", "max"), "national char varying": ("nvarchar", "max"),
                "national character varying": ("nvarchar", "max"), "char": ("char", 1), "character": ("char", 1),
                "nchar": ("nchar", 1), "national char": ("nchar", 1), "national character": ("nchar", 1),
                "raw": ("varbinary", 1)}


def oracle_tsql_type(data_type, precision=None, scale=None, length=None):
    """T-SQL type text of an Oracle column (the sizes in ``data_type`` win over the three numbers), None for
    SDO_GEOMETRY (R45) and "" for a type without a T-SQL type."""
    name, sizes = split_type(data_type)
    p, s, n = _int(precision), _int(scale), _int(length)
    if _below_zero(sizes) or "max" in sizes and name not in ORACLE_SIZED or name == "timestamp" and None in sizes:
        return ""
    if sizes:
        p, s, n = sizes[0], sizes[1] if len(sizes) > 1 else None, sizes[0]
    if name in ("integer", "int", "smallint"):
        p, s = None, 0
    elif name in ("decimal", "dec", "numeric"):
        p, s = p or MAX_PRECISION, s or 0
    elif name in ORACLE_TYPES:
        return ORACLE_TYPES[name]
    elif name in ORACLE_SIZED:
        kind, default = ORACLE_SIZED[name]
        return limited_type(kind, n or default)
    elif name == "timestamp":
        return limited_type("datetime2", sizes[0] if sizes else 6)
    elif name in ("timestamp with time zone", "timestamp with local time zone"):
        return "datetimeoffset"
    elif name in ("sdo_geometry", "mdsys.sdo_geometry"):
        return None
    elif name != "number":
        return ""
    if p is None:
        return "float" if s is None else limited_type("decimal", MAX_PRECISION, s)
    if not s and p <= 18:
        return "int" if p <= 9 else "bigint"
    return limited_type("decimal", p, s or 0)


PG_TYPES = dict(
    dict.fromkeys(("integer", "int", "int4", "serial", "serial4"), "int"),
    **dict.fromkeys(("bigint", "int8", "bigserial", "serial8", "oid"), "bigint"),
    **dict.fromkeys(("smallint", "int2", "smallserial", "serial2"), "smallint"),
    **dict.fromkeys(("boolean", "bool"), "bit"), **dict.fromkeys(("double precision", "float8"), "float"),
    **dict.fromkeys(("real", "float4"), "real"),
    **dict.fromkeys(("timestamp", "timestamp without time zone"), "datetime"),
    **dict.fromkeys(("timestamptz", "timestamp with time zone"), "datetimeoffset"),
    **dict.fromkeys(("time", "time without time zone"), "time"),
    **dict.fromkeys(("text", "citext", "name", "jsonb"), "nvarchar(max)"),
    date="date", money="money", bytea="varbinary(max)", uuid="uniqueidentifier")
PG_SIZED = {"character varying": ("nvarchar", 4000), "varchar": ("nvarchar", 4000),
            "national character varying": ("nvarchar", 4000), "national char varying": ("nvarchar", 4000),
            "character": ("nchar", 1), "char": ("nchar", 1), "national character": ("nchar", 1),
            "national char": ("nchar", 1), "nchar": ("nchar", 1), "bpchar": ("nchar", "max")}


def is_pg_money(type_text):
    return split_type(type_text)[0] in ("money", "pg_catalog.money")


@functools.lru_cache(maxsize=4096)
def _pg_type(type_text):
    name, sizes = split_type(type_text)
    schema, _, own = name.rpartition(".")
    if schema and (schema == "pg_catalog" or own == "citext"):
        name = own
    if "max" in sizes or None in sizes or _below_zero(sizes):
        return "", None, None, None
    if name in ("numeric", "decimal", "dec"):
        p, s = (sizes + [0])[:2] if sizes else (None, None)
        return limited_type("decimal", p, s) if sizes else "float", p, s, None
    if name in PG_SIZED:
        kind, default = PG_SIZED[name]
        length = sizes[0] if sizes else None
        return limited_type(kind, length) if length else "nvarchar(max)" if default == "max" else \
            limited_type(kind, default), None, None, length
    if name == "float":
        return "real" if sizes and sizes[0] <= 24 else "float", None, None, None
    return PG_TYPES.get(name, ""), None, None, None


def pg_tsql_type(type_text, field=None):
    """T-SQL type text of a PostgreSQL column from its format_type text (and the Odoo field of a jsonb column), or ""
    for a type without a T-SQL type."""
    if (type_text or "").strip().lower() == "jsonb":
        kind = jsonb_kind(field)
        if kind == "translate":
            return "nvarchar(4000)"
        if kind == "company":
            return COMPANY_TTYPE.get((field or {}).get("ttype"), "nvarchar(4000)")
    return _pg_type(type_text or "")[0]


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


def _public(table):
    return (table.get("schema") or "public") in ("public", "dbo")


def check_names(doc):
    check = _Doc()
    check.mapping(doc, "sequences", "name: T-SQL type")
    if doc.get("kind") == "oracle":
        check.mapping(doc, "links", "database: link")


def check_document(doc):
    """Check the structure of a catalogue document (docs/schema.md); raise ValueError that names the first bad part
    (for example ``schema: tables[0].columns[0] has no "name"``). Optional keys may be missing; a key that is there
    must have the documented type, down to every value that ``build`` reads (``field.ttype`` is a string, the flags
    are true or false), and a table lists at least one column."""
    check = _Doc()
    if not isinstance(doc, dict):
        check.fail("must be an object")
    check_names(doc)
    if doc.get("kind") == "oracle":
        for key in ("home", "account"):
            check.text(doc, key)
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
            for key in ("kind", "model", "schema"):
                check.text(table, key)
            if not _public(table):
                with check.at(".schema"):
                    check.fail('must be "public": the tables of another schema are not read')
            check.keys(table)
            check.columns(table, flags=("not_null", "identity"))


# -- build --------------------------------------------------------------------------------------------------------

def build(doc, sig=None, odoo=True):
    """TsqlSchema of a catalogue document (``build_owned``). The caller can change ``doc`` after the build: the schema
    keeps a copy of what it reads later (``document``)."""
    schema = build_owned(doc, sig or signature(doc), odoo)
    if odoo and has_odoo_flags(doc):
        schema.document = copy.deepcopy(doc)  # the plain build of for_profile must read the document of ``sig``
    return schema


def build_owned(doc, sig, odoo):
    """TsqlSchema of a document for the translations of one profile. The ``sequences`` of a document ({"schema.name":
    T-SQL type text}; a name without a schema is dbo) give NEXT VALUE FOR the declared type of its sequence
    (``TsqlSchema.sequences``, read by ``tsql_types.sequence_type``); a sequence without an entry has no type (fail
    closed). ``odoo`` False ignores the Odoo flags of the document (``for_profile``)."""
    schema = _build_oracle(doc, sig) if doc.get("kind") == "oracle" else _build_postgres(doc, sig, odoo)
    schema.sequences = _sequences(doc)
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
        plain = build_owned(doc, schema.signature, odoo=False)
        schema.plain = plain
    return plain


def _sequences(doc):
    out = {}
    for name, text in (doc.get("sequences") or {}).items():
        if not isinstance(name, str) or not isinstance(text, str) or not name.strip() or not text.strip():
            continue
        key = name.strip().lower()
        dtype = sqlserver_type(text)
        if dtype:
            out[key if "." in key else "dbo." + key] = dtype
    return out


def _mapped_type(column):
    if (column.tsql or "").lower() == "real":
        return "float(24)"
    return column.tsql or ("varbinary(max)" if column.known else "unknown")


def _fill_columns(info, columns):
    for column in columns:
        lower = column.name.lower()
        other = info.columns.get(lower)
        if other is not None and other.name != column.name:
            info.twin_columns.setdefault(lower, [other.name]).append(column.name)
        info.columns[lower] = column


def _twin(schema, key, info):
    group = schema.twins.get(key, [schema.side[key]])
    if all((other.shown_name, other.identity) != (info.shown_name, info.identity) for other in group):
        schema.twins[key] = group + [info]


def _add(schema, mapping, catalog, owner, info):
    key = (catalog.lower(), owner.lower(), info.name.lower())
    info.key = key
    if key in schema.side:
        _twin(schema, key, info)
        return next(other for other in schema.twins.get(key, [schema.side[key]])
                    if (other.name, other.schema) == (info.name, info.schema))
    schema.side[key] = info
    schema.tables[key] = info
    cols = {}
    for lower, col in info.columns.items():
        schema.side[key + (lower,)] = col
        cols[col.name] = _mapped_type(col)
    mapping.setdefault(catalog, {}).setdefault(owner, {})[info.name] = cols
    return info


def _alias(schema, mapping, catalog, owner, name, info, **extra):
    """Add ``info`` again under (catalog, owner, name): a synonym or a dbo name. The first name of that spelling wins;
    a name that differs from it in case only is its twin."""
    key = (catalog.lower(), owner.lower(), name.lower())
    alias = replace(info, **dict({"synonym": None}, **extra))
    if key in schema.side:
        if all(other.shown_name != name for other in schema.twins.get(key, [schema.side[key]])):
            _twin(schema, key, alias)
        return
    schema.side[key] = alias
    schema.tables[key] = alias
    mapping.setdefault(catalog, {}).setdefault(owner, {})[name] = {
        c.name: _mapped_type(c) for c in info.columns.values()}


def _objects(schema):
    out = []
    for key, info in list(schema.tables.items()):
        if info.synonym is None and info.key == key:
            out += schema.twins.get(key, [info])
    return out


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
        columns = []
        for c in obj.get("columns") or ():
            tsql = sqlserver_type(c["tsql_type"]) if c.get("tsql_type") else oracle_tsql_type(
                c.get("data_type"), c.get("precision"), c.get("scale"), c.get("length"))
            columns.append(ColumnInfo(
                name=c["name"], tsql=tsql, target_type=c.get("data_type") or "", precision=_int(c.get("precision")),
                scale=_int(c.get("scale")), length=_int(c.get("length")), nullable=c.get("nullable", True) is not False,
                keys=tuple(sorted(key_cols.get(c["name"], ()))), identity=c.get("identity"),
                virtual=c.get("virtual"), default=c.get("default"), table=(db.lower(), owner.lower(), name.lower()),
                known=tsql != "", declared=c.get("tsql_type") or c.get("data_type") or ""))
        _fill_columns(info, columns)
        added = _add(schema, mapping, db, owner, info)
        by_id["%s:%s.%s" % (db, owner, name)] = added
        if db == home:
            owners.setdefault(name.lower(), set()).add(owner)
    # bare and dbo names: own objects, then private synonyms, then PUBLIC synonyms
    for info in _objects(schema):
        if info.own:
            _alias(schema, mapping, home, "dbo", info.name, info)
    synonyms = [s for s in doc.get("synonyms") or () if (s.get("db") or home) == home]
    for wanted in ([account] if account else []) + ["PUBLIC"]:
        for syn in synonyms:
            if syn.get("owner") != wanted:
                continue
            target = by_id.get(syn.get("target")) or by_id.get("%s:%s" % (home, syn.get("target")))
            if target is not None:
                _alias(schema, mapping, home, "dbo", syn["name"], target, synonym=syn["name"])
    # LINK.dbo.T and LINK..T: the remote session resolves T; type it when one owner of that database has T
    remote = {}
    for info in _objects(schema):
        if info.link is not None:
            remote.setdefault((info.catalog, info.name.lower()), []).append(info)
    for (db, _), found in remote.items():
        if len({info.schema for info in found}) == 1:
            for info in found:
                _alias(schema, mapping, db, "dbo", info.name, info)
    schema.owners = {name: sorted(found) for name, found in owners.items()}
    schema.mapping = MappingSchema(mapping, dialect="tsql")
    return schema


def _build_postgres(doc, sig, odoo=True):
    database = doc.get("database") or "postgres"
    schema = TsqlSchema("postgres", database, {}, None, sig, doc.get("version"))
    mapping = {}
    for table in doc.get("tables") or ():
        name = table.get("name")
        if not name or not _public(table):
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
        columns = []
        for c in table.get("columns") or ():
            field = (c.get("field") or {}) if odoo else {}
            type_text = c.get("type") or ""
            is_jsonb = type_text.strip().lower() == "jsonb"
            kind = jsonb_kind(field) if is_jsonb else None
            default = c.get("default")
            _, precision, scale, length = _pg_type(type_text)
            tsql = sqlserver_type(c["tsql_type"]) if c.get("tsql_type") else pg_tsql_type(type_text, field)
            columns.append(ColumnInfo(
                name=c["name"], tsql=tsql, target_type=type_text,
                precision=precision, scale=scale, length=length, nullable=not c.get("not_null"),
                keys=tuple(sorted(key_cols.get(c["name"], ()))),
                identity=bool(default and str(default).startswith("nextval(")) or c.get("identity") or None,
                default=default, ttype=field.get("ttype"), translate=_truthy(field.get("translate")),
                company_dependent=_truthy(field.get("company_dependent")), jsonb_kind=kind,
                table=(database.lower(), "dbo", name.lower()), known=tsql != "",
                declared=c.get("tsql_type") or type_text))
        _fill_columns(info, columns)
        added = _add(schema, mapping, database, "dbo", info)
        _alias(schema, mapping, database, "public", name, added)
    schema.mapping = MappingSchema(mapping, dialect="tsql")
    return schema
