# Testing

There are two layers. The unit checks need no database and run with pytest. The engine checks run every corpus
statement on SQL Server 2022, Oracle and PostgreSQL 16 in Docker and compare the results; they are optional.

## Unit checks (no database)

```bash
python -m venv .venv && . .venv/bin/activate
pip install ".[test]"
python -m pytest
```

The tests need a clone: the wheel and the source archive do not hold them. `pip install ".[test,engines]"` adds the
database drivers. No unit check connects to a database, but the static checks that test how psycopg and oracledb read a
number do not run without the drivers.

`python -m pytest` runs `tests/`:

| File | What it checks |
|---|---|
| `tests/test_api.py` | the public API, the docstring examples, the command line, and that no attribute of a SQLGlot class and no setting of the `sqlglot` logger changes |
| `tests/test_embed.py` | the embedding surface (`tsql_translator.embed`, [embedding.md](embedding.md)): every name of `__all__`, the result fields, the end column of a refusal, the same translation through `build_schema` as through the public API, `session_utc` changes only the W08 text, the package version in the translator text, `enable_provenance()` twice, a schema of the other target is a `ValueError`, a document changed after `build_schema` keeps the schema of the build, and the import while SQLGlot is missing, is another version or does not load |
| `tests/test_codes_doc.py` | `docs/codes.md` and `docs/rules.md` are the texts of `tools/gen_codes.py`; every example gives its code, and every function and form of the lists is refused; each rule id of the source is in `docs/rules.md` |
| `tests/test_docs.py` | the documents and the code agree. `docs/known-differences.md`: each statement gives the code or the warnings of its row on the targets that the row names, the form to write instead translates, and the file names every class of the corpus. The two README files: the commands and programs give their output, the SET table is what the translator does, and the sections, code blocks, tables and numbers are equal. `docs/schema.md`: the example documents build with the types that the text names, and the two queries write the keys that the translator reads. This file: the module map names each module, and the table above each test file |
| `tests/test_positions.py` | a refusal names the line, the column and the length of the token in the text as written, also after the edits of the pre-pass (a joined string line, a `+=`, a moved OUTPUT clause, ..); every corpus case that is refused with a position keeps it after three preambles that change the edited text (about 10 minutes) |
| `tests/test_rules_writes.py` | UPDATE, DELETE, INSERT, MERGE and DDL: the parts of the translation that decide the changed rows and values on each target, and the refused forms, each beside a near form that translates |
| `tests/test_schema_documents.py` | a schema document with one place changed (deleted, or `[]`, `{}`, `null`, `1`, `"x"`, `true`) gives a translation, a refusal or a `ValueError`, never another exception |
| `tests/test_threads.py` | two threads: a WARNING of another thread never reaches the caller's handlers; a translation keeps to its end the mode of the run-time owner checks (`tsql_owner.instrumented`, which the checks turn on) that it had at its start; another thread gets the answer of the caller's `isEnabledFor` (also at each line of it while the last translation ends: a trace and barriers); the caller's own walk functions come back |
| `tests/test_growth.py` | the size of a translation is known before its text and its tree exist: a nested, chained or wide form of each rule family that writes its operand more than once, at each depth from 2 to 40, translates or is refused (R51) with a limited number of nodes; the size of a tree is never above the length of its SQL |
| `tests/test_linear.py` | the pre-pass does linear work: each kind of edit, 4 times as many, takes less than 8 times the CPU time of the thread; the same for GO lines and for the column and length of a refusal after many GO lines; a long CASE, COALESCE or `+` chain, 4 times as long, makes less than 8 times the calls of the functions that type a node |
| `tests/test_engine_check.py` | the engine check with a stub in the place of the engines: a changed digest or golden text is a failure, `--accept-golden` replaces it only when the result is right, a run on private databases has the digest of the names of the corpus, and `--error-numbers` compares the Msg number of an expected error |
| `tests/test_go_lines.py` | each form of a GO line (`GO`, `go`, `GO 2`, `GO;`, `GO -- c`, a GO line in a string or a comment, ..) has one outcome in every context (first line, after `;`, after another GO line, last line, ..); a statement that SQLGlot reads as a command (`PRINT`, `FETCH`, `CALL`, ..) before a GO line keeps the refusal position of its own batch |
| `tests/test_rules_types.py` | the type owner, the set operations and the implicit conversions: the T-SQL type of an expression and the SQL that each target gets for it; the seed command of the conversion table; the steps of a long IN list |
| `tests/test_rules_arithmetic.py` | the arithmetic, `+` of texts, the comparison of bits and the number functions: the SQL that each target gets |
| `tests/test_rules_assign.py` | values written into columns, values given to functions, and the forms that SQL Server rejects before it runs |
| `tests/test_rules_batch.py` | GO lines, SET options, USE, transactions, hints, strings and compound assignments: the edits of the batch text |
| `tests/test_rules_casts.py` | the conversions, the forms of a number and a text, and the NULL condition of `+` |
| `tests/test_rules_collation.py` | text comparison, collations, ORDER BY, grouping, blank and binary constants, and the columns that they read |
| `tests/test_rules_date_math.py` | DATEADD, DATEDIFF, DATEPART, the FROMPARTS functions, date arithmetic, offsets and time zones |
| `tests/test_rules_date_text.py` | date texts, CONVERT styles, FORMAT, PARSE and ISDATE |
| `tests/test_rules_names.py` | names, aliases, `*`, CTE names, owners and databases |
| `tests/test_rules_rows.py` | windows and percentiles, PIVOT and UNPIVOT, row counts, set operations, CTEs, derived tables and catalogue views |
| `tests/test_rules_schema.py` | the facts of the schema document, the types of the columns and the steps of a translation |
| `tests/test_rules_strings.py` | text functions, LIKE and PATINDEX patterns, FORMAT and STR of a number, FOR XML lists and Oracle LOB values |
| `tests/test_rules_variables.py` | variables, the SELECT assignment, the constants that the translator computes and the statement checks |
| `tests/test_shared_names.py` | the constants and helper functions that several modules share have one value |
| `tests/test_target_facts.py` | the table of the target types is the output of its generator |
| `tests/test_generators.py` | each generator of `tools/` that needs no engine writes its data byte for byte: the case tools write their cases of `tests/tsql_corpus/`; the generators that need an engine are skipped with the reason; the recorder and the tool that adds cases, with a stub in the place of SQL Server |
| `tests/test_data.py` | the test data uses reserved example e-mail domains (the exact domain or a subdomain) and synthetic server and host names |
| `tests/test_checks.py` | a pytest layer over `tests/check_tsql.py`: every corpus case (`tests/tsql_corpus/*.json`, one test per category) translated for both targets and compared with its expected refusal, its warnings and the digest of its translation (`tests/corpus_digest.json`); each unit check; the corpus structure checks; the static checks of the translator source (`tests/static_checks/`, one test per group). No test needs the result of another one |

The header line of a run names the package under test (`tsql_translator 0.3.0 from ...`): the installed copy, or
this tree when you run without installing. The corpus run, the position check of every refused corpus case and the unit
and static checks take most of the time: about 10, 10 and 15 minutes on one core of the server of the results below.

A time over its limit (the corpus median, the chain-size and R51 time limits, the `300 ms or less` checks and the
ratios of `tests/test_linear.py`) is a warning with the numbers in the default run, so a loaded machine does not
fail it; `tests/time_limits.py` is the one place that decides it. The parts of those checks that do not measure
time (the rule, the size, the refusal code, the span) stay failures. To make a time over its limit a failure, run
`TSQL_TRANSLATOR_TIMING=1 python -m pytest` (or one file, for example `tests/test_linear.py`).

To run the static checks or the whole check script without pytest:

```bash
python -I -B tests/static_checks/run.py [group ...]   # one or more groups, for example gl j1; --list names them
python -B tests/check_tsql.py --part a                # the corpus run and the unit checks
python -B tests/check_tsql.py --part corpus --category query   # one category; also --part units, structure, b
```

## The checks on GitHub

`.github/workflows/tests.yml` runs for each pull request and for each push to `main`, on the runners of GitHub:

- The unit checks on Python 3.11, 3.12, 3.13, 3.14 and 3.15: `pip install ".[test,engines]"` and `python -m pytest`. The
  run is split into parts that run at the same time. The list `PARTS` in the workflow gives the pytest arguments of each
  part. The first job collects the tests of each part and of `python -m pytest`, and fails when a test is in no part or
  in two parts. A new test file is in the part "other tests" until the list names it.
- The packages: `pip install build==1.6.1` and `python -m build`. The wheel must hold each file of `tsql_translator/`,
  the source archive must not hold `tests/`, and the examples of both README files must give their output with the
  installed wheel.

A time over its limit is a warning there too: the workflow does not set `TSQL_TRANSLATOR_TIMING`.

## Engine checks (Docker)

The corpus (`tests/tsql_corpus/`) holds 12,559 T-SQL statements with the SQL Server 2022 result of each one.
The engine check translates each statement for both targets, runs it on Oracle and PostgreSQL in a private database
with a shared fixture (made-up rows: `tests/tsql_fixture/`), runs it again on SQL Server, and compares the rows,
the column names, the affected row counts and the error class. A result line is `PASS`, `KNOWN` (a documented
difference, [known-differences.md](known-differences.md)), `SKIP` (the case does not prove that target) or
`FAIL`.

```bash
pip install -e ".[engines]"            # pymssql, psycopg and python-oracledb
tests/engines/run_engines.sh all       # start the three engines, build the fixture, run the checks, remove all
```

`run_engines.sh all` starts `postgres:16`, `gvenzl/oracle-xe:18.4.0-slim` and SQL Server 2022 CU26 with
`tests/engines/docker-compose.yml`, on 127.0.0.1 only. It makes a random password for each engine at run time
and keeps it in `tests/engines/env/` (mode 700; git ignores it; never printed). Oracle XE needs about 2 GB of memory
and several minutes for its first start. The SQL Server and Oracle images are `linux/amd64`; on an ARM computer
Docker runs them in emulation, which is slower.

Step by step:

```bash
tests/engines/run_engines.sh up postgres            # start one engine (or all three: up)
tests/engines/run_engines.sh check --build-shared-fixture --category select
tests/engines/run_engines.sh down                   # remove the containers, their volumes and env/
```

Engines that already run elsewhere: write `dbs.env` (`PG_HOST`, `PG_PORT`, `PG_USER`, `PG_PASSWORD`, `ORA_HOST`,
`ORA_PORT`, `ORA_SYSTEM_PASSWORD`, `ORA_SERVICE`) and `dbs-mssql.env` (`MSSQL_HOST`, `MSSQL_PORT`, `MSSQL_USER`,
`MSSQL_PASSWORD`) into a folder and run `python tests/engines/check_tsql_engines.py --env-dir FOLDER` (or set
`TSQL_ENV_DIR`). `--db-prefix NAME` names the private databases; they are dropped at the end unless `--keep-dbs`.
`--category`, `--only` and `--rule` select cases; `--help` lists every option.

After a deliberate change of the emitted SQL, `--accept-golden` runs a translation whose digest differs and writes the
new digest as proved when the result is right; one line names each replaced digest. `--error-numbers` makes a case a
`FAIL` when SQL Server raises another Msg number than the recorded one (off by default).

Some lines always fail on a new engine set, because their SQL Server reference holds a value of the recording run:
the clock (`GETDATE()` and the session time zone cases of `dates`) and the server and host names (`@@SERVERNAME`,
`HOST_NAME()`, recorded as the synthetic values `test-server` and `test-host`). They are listed in the results below.

Each statement runs in a transaction that is rolled back. Oracle commits ALTER, DROP and TRUNCATE TABLE, so the cases
with one of them run after the other cases of their category.

An Oracle translation must be ready for the driver: the check runs `Translation.sql` as it is and fails a
translation with a SQL*Plus `/` line or a last `;` outside PL/SQL.

Engines whose shared `probe_fixture` holds another version of the fixture (for example engines that another project
shares): `--private-fixture` builds the fixture as the private database `<prefix>_fixture` and runs the cases there.
After a change of `tests/tsql_fixture/fixture.py`, `--private-fixture --write-fixture-digest` writes the digest file,
and `--only ID,.. --accept-reference` writes the new SQL Server result of each listed case whose reference changed.

## Results of version 0.3.0

Measured on 2026-12-29 with Python 3.12.3 and sqlglot 30.23.0 on one server (Linux, x86-64, Intel Xeon Platinum 8352V)
that also ran other programs. The engines ran without Docker: SQL Server 2022 CU26 (16.0.4265.3), Oracle XE 18c
(18.4.0) and PostgreSQL 16.15. The databases are synthetic: the made-up rows of `tests/tsql_fixture/`.

| Check | Command | Result | Time |
|---|---|---|---|
| Unit checks | the tests of `python -m pytest` in 16 parts, 7 at a time, with the packages of `.[test,engines]` | 8,815 passed, 37 skipped (5 generators that need an engine, 32 rows of a test table that are for the other target) | 838 s |
| Engine corpus | `python tests/engines/check_tsql_engines.py --env-dir DIR --db-prefix probe --error-numbers --quiet` | 25,128 result lines: 24,118 PASS, 376 KNOWN, 614 SKIP, 20 FAIL | 984 s |
| Fuzzer | `python tools/tsql_v01_fuzz.py --env-dir DIR --seed 1229 --count 2400` | 2,400 scripts: 1,280 equal, 1,034 refused, 85 owned by a documented class (W30, W01 and others), 1 loud (`loud_error`), 0 silent | 154 s |

The SKIP lines: 490 are the `schemas` category, whose databases no tool of this repository builds. The other 124 are
cases that do not prove a target. The unit checks translate each of them.

The FAIL lines: ten are SQL Server reference lines that hold a value of the recording run (seven clock cases,
`@@SERVERNAME` and `HOST_NAME()`, and two calls of a stored procedure that the recording database had); ten are the five
word-sort cases of [known-differences.md](known-differences.md).

`tests/corpus_digest.json` marks 20,756 translations as proved by this run. The other 266 are 240 of the `schemas`
category and the 26 of the 13 cases with a FAIL line.

889 cases of the corpus are new in this version. They come from a larger set: 2,931 statements that were written to test
suspected faults of 0.2.0 and of the changes after it, each with a SQL Server 2022 result. Both versions ran them on the
same engines. The numbers say what happened to these faults, not how often a usual statement has one:

| Version | Target | Equal | Refused | Another result without an error | Another error, or an error on the target only |
|---|---|---|---|---|---|
| 0.2.0 | Oracle | 934 | 438 | 972 | 586 |
| 0.2.0 | PostgreSQL | 1,104 | 417 | 876 | 533 |
| 0.3.0 | Oracle | 2,172 | 719 | 19 | 19 |
| 0.3.0 | PostgreSQL | 2,235 | 677 | 8 | 9 |

An error on both sides is equal when the two errors have one class. The lines that are not in the table (one for each
target with 0.2.0, two with 0.3.0) have a check query that the translator refuses. The 27 lines of 0.3.0 with another
result are 20 statements: each one has a warning, a row in [known-differences.md](known-differences.md), or a datetime
column of the fixture that Oracle holds as a DATE without the fraction of the second.

## Results of version 0.2.0

Measured on 2026-11-18 with Python 3.12.15 and sqlglot 30.23.0 on one computer (Apple silicon):

| Check | Command | Result | Time |
|---|---|---|---|
| Unit checks | `python -m pytest` in a new venv (`pip install ".[test]"`) | 363 passed, 6 skipped (generators that need an engine); 1 known check reported as a warning (V01) | about 12 minutes |

The engine checks, the fuzzer and the Docker start were not run again for 0.2.0; their results below are those of
0.1.0.

## Results of version 0.1.0

Measured on 2026-11-13 with Python 3.12.15 and sqlglot 30.23.0 on one computer (Apple silicon; SQL Server and Oracle
in emulation):

| Check | Command | Result | Time |
|---|---|---|---|
| Unit checks | `python -m pytest` in a new venv (`pip install ".[test]"`) | 331 passed, 6 skipped (generators that need an engine); 1 known check reported as a warning (V01) | 601 s |
| Engine corpus | `python tests/engines/check_tsql_engines.py --env-dir DIR --db-prefix NAME --private-fixture --quiet` | 23,350 result lines: 22,316 PASS, 400 KNOWN, 614 SKIP, 20 FAIL. Measured before the last changes of 0.1.0, which change no translation (every corpus case gives the same text; only the position of some refusals moved); the `select` category ran again after them with the same 479 statuses | 313 s |
| Fuzzer | `python tools/tsql_v01_fuzz.py --env-dir DIR --seed 1115 --count 2400` | 2,400 scripts: 1,193 equal, 1,128 refused, 75 owned by a documented class (W30, W01 and others), 4 loud (`loud_error`, `loud_invalid_sql`), 0 silent | 58 s |
| Docker start | `tests/engines/run_engines.sh up postgres`, two statements, `down` (measured with the first version of these docs, not again) | ready after 5 s; both statements gave the SQL Server rows; container, volume and passwords removed | 9 s |
| Command line | the examples of the README and one example for each option | the outputs of the README; exit codes 0, 0 and 2; a bad schema exits with 1 | under 1 s each |

The engines of this measurement are shared with another project, so the run used `--private-fixture`. With it the
PostgreSQL `current_database()` of `query/m11_db_name` and `query/m22_db_name_arg` is the private name, so these two
lines are KNOWN (`by_design`) where a run on the shared fixture has PASS.

The 614 SKIP lines: 490 are the `schemas` category, which needs databases that hold the made-up catalogues of
`tests/tsql_corpus/schema_oracle_subset.json` and `schema_pg_subset.json` (owners, links and synonyms); there is no
builder for them yet, so the engine check skips them and says so. The unit checks translate every `schemas` case and
compare its digest, which `tests/corpus_digest.json` marks as not proved on an engine. The other 124 are cases that do
not prove a target (for example a PostgreSQL-only shape).

The 20 FAIL lines: ten are SQL Server reference lines that hold a value of the recording run (six clock cases of
`dates`, the ODBC time literal of `select`, `@@SERVERNAME` and `HOST_NAME()`, and two calls of a stored procedure
that the recording database had); ten are the five word-sort cases of
[known-differences.md](known-differences.md).

## The fuzzer

`tools/tsql_v01_fuzz.py` generates scripts of variable assignments (DECLARE, SET, SELECT @v = ..) from a grammar
with a seed, runs each one on the three engines and classes each target result (`equal`, `refused`, `loud_*`,
`silent`). A `silent` result (other rows with no refusal) is a defect. It uses the same settings as the engine
checks:

```bash
python tools/tsql_v01_fuzz.py --env-dir tests/engines/env --seed 1112 --count 2400
```

## When you change the translator

- Run `python -m pytest` and the engine checks of the categories that the change touches.
- A changed translation or a new corpus case: run `python -B tests/corpus_digest.py --write` and read the difference of
  `tests/corpus_digest.json`. The file holds a digest of the SQL text, the keyword and the warning ids of each
  translation, and marks each digest that no engine run proved; `--engine-results FILE` reads the results of an engine
  run (`check_tsql_engines.py --out FILE`).
- Before you move code: `python -I -B tests/static_checks/byte_equal.py` translates the corpus with the merge base of
  the main branch (or `--base REV`) and with this tree, and prints each statement that differs. `--category` and
  `--limit` make it shorter.
- A new refusal or warning code: add it to `tsql_translator/tsql_codes.py` and run `python tools/gen_codes.py`. The text
  of a refusal or a warning belongs in the tables there too.
- A new rule, a new text of a code, a function or a form that translates now, or a changed corpus: run that command
  too. It writes `docs/codes.md` and `docs/rules.md`, and stops when a form of its lists translates: remove the form
  there.
- A result that can still differ, or a form that is refused for some types: change its row in
  [known-differences.md](known-differences.md).
- A case tool of `tools/` (`tsql_class_cases.py`, `tsql_dates_cases.py`, `tsql_dml_cases.py`, `tsql_funcs_cases.py`,
  `tsql_matrix_cases.py`): change the tool and run it with `--write`, and never edit its corpus cases by hand. A case
  whose T-SQL did not change keeps its SQL Server result. A new or changed case needs a result:
  `--record --make-dbs --env-dir tests/engines/env` runs it on SQL Server 2022, records the answer and writes the case.
- A corpus case that no tool makes: write it into a JSON file and add it with the result file of an engine run,
  `python tools/corpus_cases.py CASES.json --results RESULTS.json --write`; `--help` gives the form of the two files.
- The target facts table (`tsql_translator/tsql_facts_data.py`) is generated: change
  `tools/tsql_target_facts.json` and run `python -I -B tools/tsql_target_facts.py --write`.
- A new SQLGlot version: change the pin in `pyproject.toml` and `SQLGLOT_VERSION` in `tsql_translator/tsql.py`,
  then run the whole corpus on the engines.

### The modules

One module holds one subject. All of them are internal but `tsql_translator` and `tsql_translator.embed`.

| Module | What it holds |
|---|---|
| `__init__` | the public API: `translate`, `Translation`, `Note`, `Refused` |
| `__main__` | the command line |
| `embed` | the surface for a program that keeps its own schema cache ([embedding.md](embedding.md)) |
| `_contract` | the options, the targets, the modes and the largest size: one check for `translate` and `embed` |
| `_statement_checks` | the last check of the output: one statement, and a query in Read |
| `tsql` | the order of the steps of a translation, the version guard and the SQLGlot log |
| `tsql_base` | the context of a rule, `Rule`, refusals and warnings, the tree walks and the helpers that every module uses |
| `tsql_codes` | the texts of the refusals (R) and the warnings (W) |
| `tsql_rules` | the rule lists of all modules in their order |
| `tsql_dialects` | the SQLGlot dialects: how T-SQL is parsed and the target SQL is written; the SQL Server functions and their argument counts |
| `tsql_batch` | the batch text before the parse: GO, SET, hints, strings, compound assignments, positions |
| `tsql_session` | DECLARE, SET, USE and BEGIN TRAN .. COMMIT: from a batch to one statement |
| `tsql_variables` | the values of variables and the SELECT assignment |
| `tsql_variable_values` | the expression that takes the place of a variable |
| `tsql_variable_folds` | the constant value that a variable stores in its type |
| `tsql_structure` | the statements and forms that are refused by their kind, and the tables behind a link |
| `tsql_checks` | the forms that SQL Server rejects before it runs them |
| `tsql_schema` | the catalogue document: its check, its types and the built schema |
| `tsql_binding` | the source column of each name |
| `tsql_names` | the names of the target: quotes, aliases, owners, databases and `*` |
| `tsql_outputs` | the output columns of a query and of its sources |
| `tsql_types` | the SQL Server type of an expression |
| `tsql_typing` | the step that types the tree with the schema |
| `tsql_nodes` | small builders and tests of SQLGlot nodes |
| `tsql_literals` | text, number, money and binary literals, and the comparison with `''` |
| `tsql_convert` | the owner of each conversion and the lookup in the conversion table |
| `tsql_convert_allow` | the conversion table (generated) |
| `tsql_edges` | the implicit conversions: which value converts to which type, and its range guard |
| `tsql_changes` | the conversions that change a value |
| `tsql_facts` | the values that each type of a target can hold |
| `tsql_facts_data` | the measured facts of the target types (generated) |
| `tsql_casts` | CAST, CONVERT and TRY_CAST to numbers, texts, bit and uniqueidentifier |
| `tsql_numbers` | number texts, float literals and exact rounding |
| `tsql_arithmetic` | `+ - * / %`, SUM and AVG: the type, the scale and the overflow |
| `tsql_math` | ROUND, POWER, SQRT, the trigonometric functions, RAND, STDEV, ISNUMERIC |
| `tsql_bits` | the comparison of bit values |
| `tsql_arguments` | the types of function arguments, ISNULL, CHOOSE, LAG and LEAD |
| `tsql_concat` | `+` of texts and of a text and a number |
| `tsql_text` | the text form of a value, and NULL and blank text on Oracle |
| `tsql_strings` | the text functions, STRING_AGG and FOR XML PATH |
| `tsql_like` | LIKE and PATINDEX patterns |
| `tsql_number_format` | FORMAT and STR of a number |
| `tsql_volatile` | NEWID and RAND: one value where SQL Server has one |
| `tsql_expr` | the rule list of the number and text rules |
| `tsql_dates` | the rule list of the date rules |
| `tsql_date_nodes` | the SQL pieces of the date rules, and the rounding to 1/300 second |
| `tsql_date_text` | the parse of a date text, in a literal and at run time |
| `tsql_date_values` | the stored value of each date type and its comparison |
| `tsql_date_casts` | CAST and CONVERT to a date or time type |
| `tsql_date_format` | CONVERT styles, FORMAT of a date and ISDATE |
| `tsql_date_math` | the clock, DATEADD, DATEDIFF, DATEPART, EOMONTH, DATETRUNC and the FROMPARTS functions |
| `tsql_date_offsets` | datetimeoffset values and AT TIME ZONE |
| `tsql_date_parse` | PARSE and TRY_PARSE |
| `tsql_zones_data` | the IANA zone of each Windows time zone name (generated) |
| `tsql_query` | the rule lists of the query and text comparison rules |
| `tsql_rows` | TOP, OFFSET, CTEs, set operations, APPLY, VALUES and derived tables |
| `tsql_setops` | the column types of UNION, EXCEPT and INTERSECT |
| `tsql_windows` | windows, percentiles, ROLLUP and the ORDER BY of a query |
| `tsql_pivot` | PIVOT and UNPIVOT |
| `tsql_collation` | text comparison, COLLATE, ORDER BY, DISTINCT and GROUP BY of text |
| `tsql_catalogue` | INFORMATION_SCHEMA, the sys views and OBJECT_ID |
| `tsql_dml` | the rule list of the write rules |
| `tsql_writes` | INSERT, UPDATE, DELETE, OUTPUT, TRUNCATE TABLE and SELECT .. INTO |
| `tsql_write_values` | VALUES, DEFAULT VALUES and NEXT VALUE FOR of a write |
| `tsql_assign` | the conversion of a written value to the type of its column |
| `tsql_merge` | MERGE |
| `tsql_ddl` | CREATE, ALTER and DROP |
| `tsql_odoo` | the optional Odoo profile ([odoo.md](odoo.md)) |
| `tsql_final` | the checks of the finished tree |
| `tsql_owner` | the run-time record of which function made a conversion |
| `tsql_owner_sites` | the reviewed list of these functions (generated) |
