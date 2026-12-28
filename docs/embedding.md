# Embedding the translator

`tsql_translator.translate` is the API for most programs: it returns a `Translation` or raises `Refused`, and it
keeps the built schemas of the last 32 catalogue documents. A program that embeds the translator in a larger
application (a SQL console, a server) can need more: the whole result of the engine, the refusal as a value, the
time that the translation took, and a schema cache of its own (one built schema per target database, built again
only when the catalogue changes). `tsql_translator.embed` is that surface (`document` is a catalogue document of
the target, [schema.md](schema.md)):

```python
from tsql_translator import embed

if not embed.AVAILABLE:
    print(embed.problem())                        # for example another sqlglot version is installed
else:
    schema = embed.build_schema(document, embed.schema_signature(document))
    context = embed.Context(target="postgres", mode="read", schema=schema,
                            options=embed.Options(profile="odoo", session_utc=True))
    result = embed.translate("SELECT TOP 3 name FROM orders ORDER BY id", context)
    if result.ok:
        print(result.sql, [(n.id, n.text) for n in result.warnings], result.translator, result.elapsed_ms)
    else:
        print(result.refusal.id, result.refusal.line, result.refusal.col, result.refusal.message)
```

The names of `embed.__all__` and the fields below are the supported surface. The modules behind them (`tsql`,
`tsql_base`, `tsql_schema`, ..) are internal: a release can rename them or move a name to another one.

## The names

| Name | What it is |
|---|---|
| `translate(text, context)` | Translates one T-SQL text (with the GO lines, DECLARE, SET, USE and BEGIN TRAN .. COMMIT forms of the [README](../README.md#one-statement-and-what-may-come-with-it)) and returns the result below. It never raises for the text: a refusal is a result with `ok` False. It raises `Unavailable` while the version guard fails and `ValueError` for a bad context (also a schema whose `kind` is not the target: a schema of the other target, or a catalogue document in place of a built schema). |
| `Context(target, mode, schema=None, options=Options())` | `target` "postgres" or "oracle", `mode` "read" or "write", `schema` a built schema of the target (`build_schema` of a document of that `kind`) or None. A frozen dataclass. |
| `Options(...)` | The options of a translation (the table below). A frozen dataclass. |
| `build_schema(document, sig=None, odoo=True)` | The built schema of a catalogue document ([schema.md](schema.md)). `sig` is the signature of the document (`schema_signature` when it is None). |
| `schema_signature(document)` | The sha256 hex of a catalogue document without its `version` key. |
| `TsqlSchema(kind, None, failed=reason)` | The schema of a catalogue that the program could not build (`reason`: the error text): a translation with it has `schema_state` "failed", as without a schema it has no column types (W19 in Read, R19 in Write), and `schema_signature` is None. |
| `status()` | `{"available", "problem", "sqlglot", "translator"}`: the version guard, read again at each call. |
| `problem()` | None when the translator can run, else the reason: it names the sqlglot version found, or says that sqlglot does not load with the class and the text of the import error. |
| `AVAILABLE` | True when the version guard passed at import. |
| `Unavailable` | The exception of a call while the version guard fails (the same class as `tsql_translator.Unavailable`). |
| `write_problem()` | None when the rules that a T-SQL Write needs are installed, else the reason: while it is set, refuse every T-SQL Write in the program (`translate` itself still translates a write). |
| `enable_provenance()` | Turns the run-time provenance on for the process (below). |
| `PROFILES` | `(None, "odoo")`: the values of `Options.profile`. |
| `PACKAGE_VERSION` | The release, for example "0.3.0" (the same as `tsql_translator.__version__`). |
| `VERSION` | "1": the number in the translator text of 0.1.0 (`tsql 1; ..`), kept for programs that read it. |

Importing `embed` never fails for a missing or other sqlglot version, or for a sqlglot whose import raises another
ImportError (a part of it or a module that it needs is missing). While the version guard fails, `translate`,
`Context`, `Options`, `build_schema`, `schema_signature`, `TsqlSchema` and `enable_provenance` raise `Unavailable`;
read `AVAILABLE` or `problem()` first.

## The result

| Field | Value |
|---|---|
| `ok` | True for a translation, False for a refusal. |
| `sql` | The one target statement, exactly the text to run (None for a refusal). |
| `keyword` | The first word of `sql` (None for a refusal). |
| `source_keyword` | The first word of the T-SQL statement after the forms around it are removed (`WITH` for a query with a CTE). |
| `rules` | The ids of the rules that changed the statement, in order ([rules.md](rules.md)). |
| `warnings` | A list of notes: `id` (W01 .. W32, [codes.md](codes.md)), `text`, `rule` (the id of the rule that raised it, [rules.md](rules.md), or None). |
| `refusal` | None for a translation; else `id` (R01 .. R51), `message`, `line` and `col`. |
| `returning` | An Oracle OUTPUT (rule M04): the out-bind columns `[{"name", "type"}]` of `RETURNING .. INTO :o1, ..` (the name of an expression without an alias is ""); else None. |
| `schema_state` | "loaded", "partial" (a table is not in the schema, or a rule needs the type of a column without a SQL Server type), "missing" (no schema) or "failed". |
| `schema_signature` | The first 12 hex digits of the signature of the schema, or None. |
| `translator` | `tsql-translator 0.3.0; sqlglot 30.23.0; schema <12 hex>` (`schema -` without a schema). |
| `elapsed_ms` | The time of the translation in milliseconds. |

`refusal.line` and `refusal.col` are 1-based, and `col` is the column of the **last** character of the token (the
position that the tokenizer gives), not of its first. `sp_help 'x'` is refused (R04) at line 1, col 7: the end of
`sp_help`. `tsql_translator.translate` turns this into the first column and the length of the token
(`Refused.column` 1, `Refused.length` 7): for a token inside the text, `col == column + length - 1`. Both are None
when the refusal has no position in the user's text.

## The schema cache

`build_schema` does the work that a catalogue document needs once: it types every column and builds the name
lookup of the target. A built schema is read-only, so threads can share it. Keep it while the catalogue does not
change, keyed by its signature:

```python
from tsql_translator import embed

_built = {}  # (target database, signature) -> built schema


def schema_for(database, document):
    sig = embed.schema_signature(document)
    schema = _built.get((database, sig))
    if schema is None:
        schema = embed.build_schema(document, sig)
        _built[(database, sig)] = schema
    return schema
```

- The document must carry `"kind": "oracle"` or `"kind": "postgres"` (a document without `kind` is built as a
  PostgreSQL document) and the structure of [schema.md](schema.md). `build_schema` does not run the structure check
  of `tsql_translator.translate`: give it documents that the program made itself.
- The signature leaves out the `version` key: a new version of a catalogue with the same tables and columns keeps
  the built schema.
- The built schema does not read the document after the build, so the program can change or use the document
  again. For a document with Odoo flags it keeps a copy of the document: the first translation with
  `profile=None` builds the schema once more from that copy, without the flags, and keeps it
  ([odoo.md](odoo.md)).
- `result.translator` and `result.schema_signature` name the first 12 hex digits of the signature, so a log line
  says which catalogue typed the translation.

## The options

`Options` and `Context` raise `ValueError` for a bad value, and the text names the field. The ids O01, L04, T03 .. of
the table are rules ([rules.md](rules.md)).

| Field | Default | What it does |
|---|---|---|
| `text_rules` | True | True or False. SQL Server text rules in Read (case-insensitive, trailing blanks ignored); always on in Write. False gives W02. |
| `lang` | "en_US" | The language of the Odoo profile (O01, W13): letters, digits and `_@.-`. |
| `company` | 1 | The company of the Odoo profile (O02, W12): an int above 0, never a text. |
| `nchar_keep` | False | Oracle: keep `N'..'` also for a text that fits the character set (L04). |
| `icu_collations` | `("en-US-x-icu", "und-x-icu")` | PostgreSQL: a list or tuple of the ICU collations of the target database (`()` when it has none or they are not known; T03, T04). |
| `charset` | None | Oracle: the `NLS_CHARACTERSET` of the database ("unknown" when it cannot be read; L04, W28). |
| `profile` | None | None or "odoo" (`PROFILES`): the Odoo rules ([odoo.md](odoo.md)). |
| `session_utc` | False | PostgreSQL: the program runs the statement in a session whose time zone is UTC (below). |

## Profiles

`embed.PROFILES` holds the values of `Options.profile`: None (the default) and "odoo". The embedding path does not
choose a profile from the document: a program whose PostgreSQL target is an Odoo database passes
`Options(profile="odoo")` with a catalogue document that carries the Odoo flags ([odoo.md](odoo.md)). With None the
flags are ignored, a read of a translatable or company-dependent column stays as written, and a write into a
`jsonb` column is refused (R46).

## session_utc

`GETDATE()` and the other clock functions read the clock of the target session (W08). On PostgreSQL the default
text of W08 tells the user to set the session time zone of the SQL Server host. A program that runs every
statement in a session with `TIME ZONE 'UTC'` sets `Options(session_utc=True)`, and W08 says instead:

> The session runs in UTC, so GETDATE() and the other clock functions read the clock in UTC: the times are UTC.

It changes only that text: the SQL, the rules and the other warnings are the same. On Oracle it changes nothing.

## Provenance

The run-time provenance is the owner check of the conversions: every target conversion node and every T-SQL type
mark records who made it, and the final check refuses (R25 internal) a node that no owner of the translator made.
The checks of this repository run with it. The default path does not: it changes no SQLGlot class.

`embed.enable_provenance()` turns it on for the rest of the process, the same as the environment variable
`TSQL_TRANSLATOR_PROVENANCE=1`. From then on the constructor of the watched SQLGlot classes (`exp.Cast` and its
subclasses) and the `type` property of `Expression` are the translator's wrappers until the process ends, also for
other SQLGlot work in the process (a CAST node that other code builds gets a mark in its `meta`). A second call, or
a call in a process that has the environment variable, changes nothing. A translation keeps the mode of its start,
so a translation that runs in another thread during the call is not affected. Call it once when the program loads
the translator, before the first translation.

## Versions

`PACKAGE_VERSION` is the release of the package. `result.translator` and `status()["translator"]` name it with the
sqlglot version: `tsql-translator 0.3.0; sqlglot 30.23.0`. Release 0.1.0 wrote `tsql 1; sqlglot 30.23.0`;
`VERSION` still holds that "1". The same text, target, mode, options, schema signature, package version and sqlglot
version give the same `sql`.
