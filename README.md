# tsql-translator

Translate one T-SQL (Microsoft SQL Server) statement to **PostgreSQL 16** or **Oracle 19c**.

The goal: the translated statement gives **the same result as SQL Server 2022, or the translator refuses it loudly**,
with a code, a message and the position of the token.

This is **alpha software**. Read these limits first:

- One call translates **one statement**, not a script or a stored procedure
  ([what may come with it](#one-statement-and-what-may-come-with-it)).
- Many forms are **refused**, also valid T-SQL ([what is not supported](#what-is-not-supported)). A refusal tells you to
  write that statement by hand.
- The goal holds only for a call with a [schema](#the-optional-schema): the types of the columns decide the result.
  Without a schema, `SELECT order_id / 2 FROM orders` of an int column gives 1.5 on Oracle for 3, and SQL Server gives
  1.
- Some results still differ. [docs/known-differences.md](docs/known-differences.md) lists the differences that we know
  and says what "the same result" compares. A form that nobody tested can have a difference that is not in the list:
  test each translation with your data before you use it.

[中文说明](README.zh-CN.md)

## Install

```bash
pip install .            # from a clone of this repository; Python 3.11 or later
pip install "git+https://github.com/jhchong0405/tsql-translator.git"    # without a clone
```

The package is not on PyPI.

The one dependency is `sqlglot==30.23.0`, pinned exactly: the translator subclasses the SQLGlot T-SQL, Oracle and
PostgreSQL dialects and parsers, so another SQLGlot version can change the parse.

## Examples

The installed command is `tsql-translate`; `python -m tsql_translator` is the same command.

```console
$ echo "SELECT TOP 5 ISNULL(nickname, name) AS who, CONVERT(varchar(10), created_at, 120) AS day
FROM customers ORDER BY customer_id" | tsql-translate --to postgres
warning W19: Column types are unknown: type rules are off for all tables. The result of these forms can differ from SQL Server: ORDER BY.
SELECT
  COALESCE(nickname, name) AS who,
  SUBSTR(TO_CHAR(created_at, 'YYYY-MM-DD HH24:MI:SS'), 1, 10) AS "day"
FROM customers
ORDER BY
  customer_id NULLS FIRST
LIMIT 5
```

The same statement with `--to oracle` ends with `FETCH FIRST 5 ROWS ONLY` and quotes the aliases (`AS "who"`).

A statement without a proved equal result is refused. The command prints the reason and the position to stderr and
exits with 2:

```console
$ printf "SELECT name\nFROM customers\nWHERE PATINDEX(city, name) > 0" | tsql-translate --to postgres
refused R37 at line 3, column 7: PATINDEX needs a literal pattern here. Write the pattern as a string literal.
  WHERE PATINDEX(city, name) > 0
        ^^^^^^^^
```

With a literal pattern, `PATINDEX('%an%', name)`, the statement translates.

A write needs a schema, a JSON file with the tables of the target. [docs/schema.md](docs/schema.md) has a query that
makes it from a database:

```console
$ cat > shop.json <<'JSON'
{"kind": "postgres", "tables": [{"name": "orders",
  "keys": [{"type": "P", "columns": ["order_id"]}],
  "columns": [{"name": "order_id", "type": "integer", "not_null": true}, {"name": "note", "type": "varchar(10)"}]}]}
JSON
echo "UPDATE orders SET note = ISNULL(note, 'x') WHERE order_id = '3'" | tsql-translate --to postgres --mode write --schema shop.json
UPDATE orders SET note = COALESCE(note, 'x')
WHERE
  order_id = 3
```

## API

```python
from tsql_translator import translate, Refused

try:
    result = translate("SELECT TOP 3 name FROM orders ORDER BY id", "postgres")
    print(result.sql)                                   # the statement to run
    for note in result.warnings:                        # Note(code, text, rule)
        print(note.code, note.text)
except Refused as refusal:                              # code, message, line, column, length
    print(refusal.code, refusal.line, refusal.column, refusal.message)
```

`translate(sql, target, *, schema=None, mode="read", profile=None, ...)` returns a `Translation` (`sql`, `target`,
`mode`, `warnings`, `rules`, `returning`, `schema_state`) or raises `Refused`. [docs/codes.md](docs/codes.md) lists the
codes, and [docs/rules.md](docs/rules.md) the ids of `rules` and `Note.rule`. A bad argument raises `ValueError`
(`company` is an int above 0, `lang` holds only letters, digits and `_@.-`, and a flag is True or False).
`mode="write"` translates INSERT, UPDATE, DELETE, MERGE, TRUNCATE, SELECT INTO and this DDL: CREATE TABLE, VIEW, INDEX
and SEQUENCE, CREATE OR ALTER VIEW, ALTER TABLE, and DROP TABLE, VIEW and SEQUENCE. A schema document with a wrong
structure raises `ValueError` that names the bad part. With another SQLGlot version installed, `translate` raises
`tsql_translator.Unavailable` before it does any work. `Translation.sql` is ready for a driver (an Oracle PL/SQL
block ends with `END;`; SQL*Plus needs a `/` line after it).

The translator leaves the setup of the caller as it was. While a translation runs, the `sqlglot` logger object has a
filter and an `isEnabledFor` of the translator, which keep the SQLGlot warnings of the translating thread for
`warnings` (other threads log as before, at the level that the caller set), and `bfs`, `dfs`, `walk` and `find_all` of
SQLGlot's `Expression` are faster functions that give the same nodes in the same order. When the last running
translation ends, both go and what was there before comes back (also an `isEnabledFor` or a walk function that the
caller set); no other SQLGlot class or setting changes. Translations can run in several threads at the same time.

The command line gives every argument of `translate`:

```text
tsql-translate --to postgres|oracle [--schema FILE] [--mode read|write] [--profile odoo]
       [--no-text-rules] [--nchar-keep] [--charset NAME] [--icu-collations LIST] [--lang LANG] [--company N]
       [FILE | -]
```

`--nchar-keep` and `--charset` describe an Oracle database, `--icu-collations` (a comma list; empty for none) a
PostgreSQL database, `--lang` and `--company` the Odoo profile. A file, a schema document and the standard input are
UTF-8 text, or UTF-16 text with a byte order mark; the output is UTF-8 on every system. Exit codes: 0 translated,
1 bad input (an argument, a file, a schema document or another SQLGlot version; one `error:` line), 2 refused.

## Embedding in a program

A program that keeps its own cache of built schemas and needs the whole result of the engine (the refusal as a
value with its line and end column, the first keyword, the translator text, the time) uses `tsql_translator.embed`.
It also gives the option `session_utc` (the W08 text for a session that runs in UTC) and `enable_provenance()` (the
run-time owner check for the whole process). The names, the result fields and the schema cache pattern:
[docs/embedding.md](docs/embedding.md).

## The optional schema

`schema` is a catalogue document of the target: its tables, columns, types and keys as a plain dict
([docs/schema.md](docs/schema.md), with one query for each target that makes it). With it the rules know the column
types: implicit conversions, the result type of an expression, text comparison rules and the rows that a write changes.

Without it the type rules are off (warning W19, which names the forms of the statement whose result can differ). More
conversions are refused, and every write but CREATE TABLE and DROP
TABLE is refused (R19), because the rows to change cannot be matched as SQL Server matches them. But some reads
**translate with a result that can differ**: a division and AVG of int columns, DISTINCT, GROUP BY, MIN, MAX and ORDER
BY of text, and a comparison of two text columns ([the list](docs/known-differences.md#without-a-schema)). Give a schema
when the result must be exact.

## One statement, and what may come with it

A call translates one statement. These forms may come before or around it; the translation is the one statement:

- `GO` lines, semicolons and comments. A `GO` line holds only `GO` (a comment may follow it); `GO 2` is refused
  (R02), and so is other text after `GO` (R49). The forms below can also stand on their own lines without `;`.
- `BEGIN TRAN` (or `BEGIN TRANSACTION`) right before the statement and `COMMIT` right after it. Any other place,
  a second pair, `ROLLBACK` or `SAVE TRAN` is refused (R10).
- `USE db` with a schema: the database of the schema is removed; on Oracle a database that the schema reaches
  through a link makes the statement read through that link. Another name, or `USE` without a schema, is refused
  (R12, R25).
- `DECLARE @v type [= value]` and `SET @v = value`: in Write the values are constants (R06 otherwise); in Read a
  value can also come from a query, and `SELECT @v = expr FROM ..` assigns from a query. The translation writes
  the values into the statement.
- `SET` options, also as a list (`SET ANSI_NULLS, QUOTED_IDENTIFIER ON`). "Removed" means that the translation leaves
  the option out without a warning; a code is the warning (W29) or the refusal:

  | Option | Read | Write |
  |---|---|---|
  | `NOCOUNT ON`, `NOCOUNT OFF`, `ARITHABORT ON`, `ARITHABORT OFF`, `LOCK_TIMEOUT 5000`, `TEXTSIZE -1`, `TEXTSIZE 2147483647` | removed | removed |
  | `TEXTSIZE 100` and each other limit, for a result without a max-type column (else a refusal) | removed | removed |
  | `ANSI_NULLS ON`, `ANSI_PADDING ON`, `ANSI_WARNINGS ON`, `ANSI_NULL_DFLT_ON ON`, `CONCAT_NULL_YIELDS_NULL ON` | removed | removed |
  | `NOEXEC OFF`, `PARSEONLY OFF`, `FMTONLY OFF`, `SHOWPLAN_TEXT OFF`, `SHOWPLAN_ALL OFF`, `SHOWPLAN_XML OFF`, `IMPLICIT_TRANSACTIONS OFF` | removed | removed |
  | `TRANSACTION ISOLATION LEVEL READ UNCOMMITTED` and the other levels: the target keeps its own level | removed | removed |
  | `DATEFORMAT dmy`, `DATEFIRST 1`, `LANGUAGE us_english`, `LANGUAGE british`, `QUOTED_IDENTIFIER OFF` | changes how the statement is read | changes how the statement is read |
  | `XACT_ABORT ON`, `XACT_ABORT OFF` | removed | R09 |
  | `ROWCOUNT 10` | limits the rows | R09 |
  | `STATISTICS IO ON`, `ANSI_WARNINGS OFF`, `NUMERIC_ROUNDABORT OFF`, `ARITHIGNORE ON`, `ARITHIGNORE OFF`, `DEADLOCK_PRIORITY LOW`, `CURSOR_CLOSE_ON_COMMIT OFF`, `FORCEPLAN OFF`, `QUERY_GOVERNOR_COST_LIMIT 0`, `CONTEXT_INFO 0x01` | removed, W29 | R24 |
  | `ANSI_NULLS OFF`, `CONCAT_NULL_YIELDS_NULL OFF` | R07 | R07 |
  | `LANGUAGE French` and each other language | R08 | R08 |
  | `IDENTITY_INSERT t_ident ON` | R09 | R09 |
  | `ANSI_PADDING OFF`, `ANSI_NULL_DFLT_ON OFF`, `ANSI_DEFAULTS ON`, `NOEXEC ON`, `PARSEONLY ON`, `FMTONLY ON`, `SHOWPLAN_ALL ON`, `IMPLICIT_TRANSACTIONS ON`, `NUMERIC_ROUNDABORT ON`, `FORCEPLAN ON` and each option that is not in this table | R24 | R24 |

A second statement is refused (R01).

## What is not supported

Each of these is a refusal with a code:

- programs: stored procedures, functions, triggers, EXEC and dynamic SQL, control flow (IF, WHILE, TRY/CATCH), cursors,
  PRINT, ROLLBACK;
- temporary tables, table variables, OUTPUT .. INTO, and OUTPUT of a MERGE;
- JSON functions and FOR JSON, xml methods, FOR XML (but the text list with `STUFF((SELECT .. FOR XML PATH('')), ..)`), full-text
  search, spatial and hierarchyid types, temporal tables, linked servers;
- DDL: primary, unique, check and foreign keys with ALTER TABLE, foreign keys in CREATE TABLE, filtered, columnstore and
  full-text indexes, ALTER and DROP INDEX, ALTER VIEW, types, synonyms, schemas, rights;
- SQL Server functions without a translation, for example `PARSENAME`, `STRING_ESCAPE` and `JSON_QUERY`.

The complete lists come from the code: [functions](docs/codes.md#functions-without-a-translation) and [statements,
clauses and DDL](docs/codes.md#forms-without-a-translation). A form can also be refused for some types or on one target
only: [the list](docs/known-differences.md#refused-forms-that-sql-server-runs), with the form to write instead.

## How it was verified

The commands, the environment and the older results are in [docs/testing.md](docs/testing.md).

- **Unit checks** (no database): `python -m pytest` translates each statement of the corpus for both targets and
  compares the text or the refusal. GitHub runs them on Python 3.11 to 3.15 for each pull request.
- **Engine corpus**: the statements of the corpus run on SQL Server 2022, on PostgreSQL 16 and on **Oracle XE 18c** (not
  19c), and each target result is compared with the SQL Server result. Result lines: 24,118 PASS, 376 KNOWN
  (documented differences), 614 SKIP and 20 FAIL. 490 of the SKIP lines need databases that this repository does not
  build. Ten FAIL lines are SQL Server results that hold the clock, the server name or a stored procedure of the
  recording run; the other ten are five word-sort cases ([docs/known-differences.md](docs/known-differences.md)).
- **Fuzzer** of variable values: 2,400 scripts, 0 silent differences.

The databases of these runs are synthetic: made-up tables and rows. The corpus holds the forms that we thought of. It is
not a proof for each other statement.

## Report a wrong result

A translation with another result than SQL Server, or with SQL that the target rejects, is a defect. Report it with the
form that [CONTRIBUTING.md](CONTRIBUTING.md#report-a-wrong-result) names. Report a security problem in private:
[SECURITY.md](SECURITY.md).

## Relation to SQLGlot

SQLGlot parses the T-SQL text and writes the target SQL. This package adds the rules for the SQL Server result:
SQL Server types, implicit conversions, NULL and empty-text rules, date and time rules, text comparison rules,
rounding and overflow, and the refusals. It is not a part of SQLGlot and is not endorsed by its authors.

## Status

Version 0.3.0, alpha. The API (`translate`, `Translation`, `Note`, `Refused`) and the embedding surface
(`tsql_translator.embed`) are small on purpose; they can still change before 1.0. Changes are in
[CHANGELOG.md](CHANGELOG.md).

## Licence

MIT, see [LICENSE](LICENSE). SQLGlot is MIT too, and the time zone names are Unicode CLDR data under
the Unicode License V3: [THIRD-PARTY.md](THIRD-PARTY.md).
