# tsql-translator

Translate one T-SQL (Microsoft SQL Server) statement to **PostgreSQL 16** or **Oracle 19c**.

The promise: the translated statement gives **the same result as SQL Server, or the translator refuses it loudly**,
with a code, a message and the position of the token. The few known exceptions are listed in
[docs/known-differences.md](docs/known-differences.md).

[中文说明](README.zh-CN.md)

## Install

```bash
pip install .            # from a clone of this repository; Python 3.10 or later (tested on 3.12)
```

The one dependency is `sqlglot==30.23.0`, pinned exactly: the translator subclasses the SQLGlot T-SQL, Oracle and
PostgreSQL dialects and parsers, so another SQLGlot version can change the parse.

## Examples

```console
$ echo "SELECT TOP 5 ISNULL(nickname, name) AS who, CONVERT(varchar(10), created_at, 120) AS day
FROM customers ORDER BY customer_id" | python -m tsql_translator --to postgres
warning W19: Column types are unknown: type rules are off for all tables.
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
$ printf "SELECT name\nFROM customers\nWHERE PATINDEX(city, name) > 0" | python -m tsql_translator --to postgres
refused R37 at line 3, column 7: PATINDEX needs a literal pattern here. Write the pattern as a string literal.
  WHERE PATINDEX(city, name) > 0
        ^^^^^^^^
```

With a literal pattern, `PATINDEX('%an%', name)`, the statement translates.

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
`mode`, `warnings`, `rules`, `returning`, `schema_state`) or raises `Refused`. A bad argument raises `ValueError`.
`mode="write"` translates INSERT, UPDATE, DELETE, MERGE, TRUNCATE, SELECT INTO and DDL. A schema document with a wrong
structure raises `ValueError` that names the bad part. With another SQLGlot version installed, `translate` raises
`tsql_translator.tsql.Unavailable` before it does any work. `Translation.sql` is ready for a driver (an Oracle PL/SQL
block ends with `END;`; SQL*Plus needs a `/` line after it).

The translator leaves the setup of the caller as it was. While a translation runs, the `sqlglot` logger object has a
filter and an `isEnabledFor` of the translator, which keep the SQLGlot warnings of the translating thread for
`warnings` (other threads log as before, at the level that the caller set), and `bfs`, `dfs`, `walk` and `find_all` of SQLGlot's `Expression` are faster
functions that give the same nodes in the same order. When the last running translation ends, both go and what was
there before comes back (also an `isEnabledFor` or a walk function that the caller set); no other SQLGlot class or
setting changes. Translations can run in several threads at the same time.

The command line gives every argument of `translate`:

```text
python -m tsql_translator --to postgres|oracle [--schema FILE] [--mode read|write] [--profile odoo]
       [--no-text-rules] [--nchar-keep] [--charset NAME] [--icu-collations LIST] [--lang LANG] [--company N]
       [FILE | -]
```

`--nchar-keep` and `--charset` describe an Oracle database, `--icu-collations` (a comma list; empty for none) a
PostgreSQL database, `--lang` and `--company` the Odoo profile. Exit codes: 0 translated, 1 bad input (an argument,
a file, a schema document or another SQLGlot version; one `error:` line), 2 refused.

## Embedding in a program

A program that keeps its own cache of built schemas and needs the whole result of the engine (the refusal as a
value with its line and end column, the first keyword, the translator text, the time) uses `tsql_translator.embed`.
It also gives the option `session_utc` (the W08 text for a session that runs in UTC) and `enable_provenance()` (the
run-time owner check for the whole process). The names, the result fields and the schema cache pattern:
[docs/embedding.md](docs/embedding.md).

## The optional schema

`schema` is a catalogue document of the target: its tables, columns, types and keys as a plain dict
([docs/schema.md](docs/schema.md)). With it the rules know the column types: implicit conversions, the result type of
an expression, text comparison rules and the rows that a write changes are exact. Without it the type rules are off
(warning W19), more statements are refused, and every write is refused (R19), because the rows to change cannot be
matched as SQL Server matches them.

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
- `SET` options: `NOCOUNT`, `ARITHABORT`, `LOCK_TIMEOUT`, `TEXTSIZE`, `XACT_ABORT` (Read) and the default `ON` of
  `ANSI_NULLS`, `ANSI_PADDING`, `ANSI_WARNINGS`, `ANSI_NULL_DFLT_ON` and `CONCAT_NULL_YIELDS_NULL` are removed;
  `DATEFORMAT`, `DATEFIRST`, `LANGUAGE` (us_english or british) and `QUOTED_IDENTIFIER` change how the statement is
  read; in Read `ROWCOUNT n` limits the rows, and `STATISTICS` and the other options that change no row are removed
  (W29). Other options and values are refused (R07, R09, R24).

A second statement is refused (R01).

## What is not supported

Stored procedures, EXEC and dynamic SQL, control flow (IF, WHILE, TRY/CATCH), temporary tables and table variables,
cursors, and ROLLBACK. Each one is a refusal with a code: [docs/codes.md](docs/codes.md). The known differences from
SQL Server are listed in [docs/known-differences.md](docs/known-differences.md).

## How it was verified

Numbers measured in this repository on 2026-11-13 (commands and details: [docs/testing.md](docs/testing.md)):

- Unit checks, no database (version 0.2.0, measured again on 2026-11-18): `python -m pytest` in a new virtual
  environment made with `pip install ".[test]"`: 363 passed and 6 skipped in about 12 minutes (one known check is
  reported as a warning; the skipped tests are generators that need a database engine).
- Engine corpus: 11,670 statements (22,971 translations) run on SQL Server 2022, Oracle XE 18c and PostgreSQL 16;
  each target result is compared with the SQL Server result. 23,350 result lines: 22,316 PASS, 400 KNOWN
  (documented differences), 614 SKIP and 20 FAIL. Ten FAIL lines are SQL Server reference lines that hold the
  clock, the server name or a stored procedure of the recording run; ten are five word-sort cases
  ([docs/known-differences.md](docs/known-differences.md)).
- A differential fuzzer of variable values, new seed 1115: 2,400 scripts, 0 silent differences (1,193 equal,
  1,128 refused, 75 with a documented warning, 4 where a target raised an error and SQL Server gave rows or
  another error).

## Relation to SQLGlot

SQLGlot parses the T-SQL text and writes the target SQL. This package adds the rules that make the result equal:
SQL Server types, implicit conversions, NULL and empty-text rules, date and time rules, text comparison rules,
rounding and overflow, and the refusals. It is not a part of SQLGlot and is not endorsed by its authors.

## Status

Version 0.2.0, alpha. The API (`translate`, `Translation`, `Note`, `Refused`) and the embedding surface
(`tsql_translator.embed`) are small on purpose; they can still change before 1.0. Changes are in
[CHANGELOG.md](CHANGELOG.md).

## Licence

MIT, see [LICENSE](LICENSE). SQLGlot is MIT too: [THIRD-PARTY.md](THIRD-PARTY.md).
