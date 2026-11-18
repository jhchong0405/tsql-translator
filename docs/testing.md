# Testing

There are two layers. The unit checks need no database and run with pytest. The engine checks run every corpus
statement on SQL Server 2022, Oracle and PostgreSQL 16 in Docker and compare the results; they are optional.

## Unit checks (no database)

```bash
python -m venv .venv && . .venv/bin/activate
pip install ".[test]"
python -m pytest
```

`python -m pytest` runs `tests/`:

| File | What it checks |
|---|---|
| `tests/test_api.py` | the public API, the docstring examples, the command line, and that no attribute of a SQLGlot class and no setting of the `sqlglot` logger changes |
| `tests/test_embed.py` | the embedding surface (`tsql_translator.embed`, [embedding.md](embedding.md)): every name of `__all__`, the result fields, the end column of a refusal, the same translation through `build_schema` as through the public API, `session_utc` changes only the W08 text, the package version in the translator text, `enable_provenance()` twice, a schema of the other target is a `ValueError`, a document changed after `build_schema` keeps the schema of the build, and the import while SQLGlot is missing, is another version or does not load |
| `tests/test_codes_doc.py` | `docs/codes.md` is the text of `tools/gen_codes.py`, and every example gives its code |
| `tests/test_docs.py` | the catalogue examples of `docs/schema.md` build with the types that the text names and translate; `docs/known-differences.md` names every class of the corpus expectations |
| `tests/test_positions.py` | a refusal names the line, the column and the length of the token in the text as written, also after the edits of the pre-pass (a joined string line, a `+=`, a moved OUTPUT clause, ..); every corpus case that is refused with a position keeps it after three preambles that change the edited text (about 2 minutes) |
| `tests/test_schema_documents.py` | a schema document with one place changed (deleted, or `[]`, `{}`, `null`, `1`, `"x"`, `true`) gives a translation, a refusal or a `ValueError`, never another exception |
| `tests/test_threads.py` | two threads: a WARNING of another thread never reaches the caller's handlers; a translation keeps to its end the mode of the run-time owner checks (`tsql_owner.instrumented`, which the checks turn on) that it had at its start; another thread gets the answer of the caller's `isEnabledFor` (also at each line of it while the last translation ends: a trace and barriers); the caller's own walk functions come back |
| `tests/test_linear.py` | the pre-pass does linear work: each kind of edit, 4 times as many, takes less than 8 times the CPU time of the thread; the same for GO lines and for the column and length of a refusal after many GO lines |
| `tests/test_go_lines.py` | each form of a GO line (`GO`, `go`, `GO 2`, `GO;`, `GO -- c`, a GO line in a string or a comment, ..) has one outcome in every context (first line, after `;`, after another GO line, last line, ..); a statement that SQLGlot reads as a command (`PRINT`, `FETCH`, `CALL`, ..) before a GO line keeps the refusal position of its own batch |
| `tests/test_generators.py` | each generator of `tools/` that needs no engine writes its data file byte for byte; the generators that need an engine are skipped with the reason |
| `tests/test_data.py` | the test data uses reserved example e-mail domains (the exact domain or a subdomain) and synthetic server and host names |
| `tests/test_checks.py` | a pytest layer over `tests/check_tsql.py`: every corpus case translated for both targets and compared with its expected form or refusal (`tests/tsql_corpus/*.json`), the unit checks, the corpus structure checks and the static checks of the translator source (`tests/static_checks/`, one test per group) |

The header line of a run names the package under test (`tsql_translator 0.2.0 from ...`): the installed copy, or
this tree when you run without installing. The corpus run and the position check of every refused corpus case take
most of the time: about 7 and 2 minutes on one core.

One check is known to fail and is reported as a warning, not as a failure (`KNOWN` in `tests/test_checks.py`): the
unit check `V01: a float variable 7 is CAST(7 AS DOUBLE PRECISION) on PostgreSQL` (older than the float rules; the
engine corpus proves the value).

A time over its limit (the corpus median, the chain-size and R51 time limits, the `300 ms or less` checks and the
ratios of `tests/test_linear.py`) is a warning with the numbers in the default run, so a loaded machine does not
fail it; `tests/time_limits.py` is the one place that decides it. The parts of those checks that do not measure
time (the rule, the size, the refusal code, the span) stay failures. To make a time over its limit a failure, run
`TSQL_TRANSLATOR_TIMING=1 python -m pytest` (or one file, for example `tests/test_linear.py`).

To run the static checks or the whole check script without pytest:

```bash
python -I -B tests/static_checks/run.py [group ...]   # one or more groups, for example gl j1
python -B tests/check_tsql.py --part a                # the corpus run and the unit checks
```

## Engine checks (Docker)

The corpus (`tests/tsql_corpus/`) holds 11,670 T-SQL statements with the SQL Server 2022 result of each one.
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

Some lines always fail on a new engine set, because their SQL Server reference holds a value of the recording run:
the clock (`GETDATE()` and the session time zone cases of `dates`) and the server and host names (`@@SERVERNAME`,
`HOST_NAME()`, recorded as the synthetic values `test-server` and `test-host`). They are listed in the results below.

An Oracle translation must be ready for the driver: the check runs `Translation.sql` as it is and fails a
translation with a SQL*Plus `/` line or a last `;` outside PL/SQL.

Engines whose shared `probe_fixture` holds another version of the fixture (for example engines that another project
shares): `--private-fixture` builds the fixture as the private database `<prefix>_fixture` and runs the cases there.
After a change of `tests/tsql_fixture/fixture.py`, `--private-fixture --write-fixture-digest` writes the digest file,
and `--only ID,.. --accept-reference` writes the new SQL Server result of each listed case whose reference changed.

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
compare the text. The other 124 are cases that do not prove a target (for example a PostgreSQL-only shape).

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
- A new refusal or warning code: add it to `tsql_translator/tsql_base.py` and run `python tools/gen_codes.py`.
- A generator of `tools/` (dates, matrix and funcs cases): change the generator, run it, and run
  `python -m pytest tests/test_generators.py`; never edit its data file by hand.
- The target facts table (`tsql_translator/tsql_facts_data.py`) is generated: change
  `tools/tsql_target_facts.json` and run `python -I -B tools/tsql_target_facts.py --write`.
- A new SQLGlot version: change the pin in `pyproject.toml` and `SQLGLOT_VERSION` in `tsql_translator/tsql.py`,
  then run the whole corpus on the engines.
