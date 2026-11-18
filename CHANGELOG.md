# Changelog

## 0.2.0 (2026-11-18)

The first tagged release.

- `tsql_translator.embed`: the supported surface for a program that embeds the engine with its own cache of built
  schemas: `Context`, `Options`, `translate` (the whole result: `ok`, `sql`, `keyword`, `source_keyword`, `rules`,
  `warnings`, `refusal` with `line` and the end column `col`, `returning`, `schema_state`, `schema_signature`,
  `translator`, `elapsed_ms`), `status`, `write_problem`, `problem`, `VERSION`, `PACKAGE_VERSION`, `AVAILABLE`,
  `Unavailable`, `build_schema`, `schema_signature`, `TsqlSchema` (also the schema of a catalogue that could not be
  built: `schema_state` "failed"), `PROFILES` and `enable_provenance()`: [docs/embedding.md](docs/embedding.md).
  Importing it never fails for a missing or other SQLGlot version.
- `translate(text, context)` of the engine raises `ValueError` for a schema whose `kind` is not the target of the
  context (a schema of the other target, or a catalogue document in place of a built schema), as the public
  `translate` does for a catalogue document of the other target.
- A built schema does not read the catalogue document after the build: for a document with Odoo flags it keeps a
  copy, and the schema without the flags (a translation with `profile=None`) is built from that copy. A program
  that changes its document after the build no longer gets a schema of the changed document under the old
  signature.
- A SQLGlot that is installed but does not load (its import raises an ImportError other than SQLGlot not found) is no
  longer reported as not installed: `problem()` says `sqlglot does not load (<class>: <text>)`.
- `enable_provenance()` turns the run-time provenance on for the process, the same as
  `TSQL_TRANSLATOR_PROVENANCE=1`; a second call changes nothing.
- `Options.session_utc` (default False): on PostgreSQL, W08 says that the session runs in UTC instead of the advice
  to set the session time zone. It changes no SQL.
- The translator text of a result and of `status()` names the package version: `tsql-translator 0.2.0; sqlglot
  30.23.0; schema <12 hex>` (0.1.0 wrote `tsql 1; ..`). `tsql.VERSION` stays "1"; `tsql.PACKAGE_VERSION` is the
  version of the package.
- `tools/tsql_corpus_from_probe.py` no longer copies the synthetic rows of the schemas probe into
  `tests/tsql_fixture/`: no check reads them.

## 0.1.0 (2026-11-12)

0.1.0 was never tagged; 0.2.0 is the first tagged release. The changes below were made up to 2026-11-13 under the
version number 0.1.0.

- `translate(sql, target, ...)` translates one T-SQL statement (with GO lines, DECLARE, SET, USE or BEGIN TRAN ..
  COMMIT around it) to PostgreSQL 16 or Oracle 19c, in Read or Write mode, and returns a `Translation`; a statement
  without a proved equal result raises `Refused` with a code, a message and the position of the token.
- Command line: `python -m tsql_translator --to postgres|oracle [--schema FILE] [FILE | -]` (also installed as
  `tsql-translate`); exit 2 for a refusal.
- An optional schema (catalogue document) of the target gives the column types: [docs/schema.md](docs/schema.md).
- The optional Odoo profile (`profile="odoo"`), off by default: [docs/odoo.md](docs/odoo.md).
- 51 refusal codes and 28 warning codes: [docs/codes.md](docs/codes.md).
- Checks: the unit checks with pytest, and the engine checks of the corpus on SQL Server 2022, Oracle XE 18c and
  PostgreSQL 16 with Docker: [docs/testing.md](docs/testing.md).
- One runtime dependency: `sqlglot==30.23.0`.
- `translate` raises `tsql_translator.tsql.Unavailable` before any other work when another SQLGlot version is
  installed, and `ValueError` (naming the bad part) for a schema document with a wrong structure.
- The translator leaves the logging configuration of the caller and the SQLGlot classes as they are.
- An Oracle `DROP .. IF EXISTS` is a PL/SQL block that a driver runs as it is (no SQL*Plus `/` line); a quoted name
  keeps its spaces.
- A refusal names the line and column of the text as written, also after the edits of the pre-pass.
- The command line gives every argument of `translate` (`--nchar-keep`, `--charset`, `--icu-collations`, `--lang`,
  `--company`); exit 1 for bad input.
- A schema document with a wrong nested value (a `field.ttype` that is not a string, a flag that is not true or
  false, a table without columns) raises `ValueError` that names the bad part, not another exception.
- Refusal positions: right in a later GO batch and for a refused DECLARE value after a joined string line; a
  refusal never names a position in a text that the translator wrote itself (it has no position then).
- GO lines after a statement that ends with `;` end their batches (`DECLARE @x int = 1;`, `GO`, `SELECT ..`, `GO`).
- The column and length of a refusal are found in the batch of the refusal only: a statement that SQLGlot reads
  as a command (`PRINT`, `FETCH`, `CALL`, ..) never takes the text of the next batch, and blanks at the end of a
  batch do not move the position.
- A time measurement of the tests is a warning with the numbers in the default run and a failure only with
  `TSQL_TRANSLATOR_TIMING=1` (`tests/time_limits.py`); `tests/test_linear.py` measures the CPU time of the thread.
- A `real` column of CREATE TABLE is `float(24)` also after a DECLARE (a computed column of real arithmetic is
  refused there as everywhere).
- Threads: a WARNING of another thread never reaches the caller's handlers while translations start and end (the
  level of the `sqlglot` logger never changes), and a translation keeps the provenance mode of its start.
- The pre-pass does linear work for many joined string lines, money literals, `+=` assignments and
  `CAST(.. AS real)`.
- The fast tree walks replace SQLGlot's `Expression` walks only while a translation runs, and the dialect names of
  the translator do not stay in SQLGlot's dialect registry.
- A `GO` line ends a batch only when it holds `GO` alone (a comment may follow it), wherever the line is; `GO 2`
  is refused (R02) and other text after `GO` too (R49). One pass over the text finds the GO lines.
- While translations run, another thread gets the answer of the `isEnabledFor` that was in force before (a
  method of a Logger subclass, or a function on the logger object), also while the last translation ends.
- After the last translation, the logger and the walks of `Expression` are as they were before the first one,
  also when the caller had put its own function there.
- The generators of `tools/` write the data files that the repository holds; `tests/test_generators.py` compares
  them. Comments, docstrings and corpus notes describe the behaviour in plain words.
