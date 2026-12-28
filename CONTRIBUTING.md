# Contributing

The promise of this package is one sentence: the translation gives the result of SQL Server 2022, or the translator
refuses the statement. The most useful report is a statement that breaks it.

## Report a wrong result

Use the form [Wrong result](https://github.com/jhchong0405/tsql-translator/issues/new?template=wrong-result.yml). Issues
are public: replace private table, column and server names, and real data, before you send them. Report a security
problem in private: [SECURITY.md](SECURITY.md).

## Set up

You need Python 3.11 or later and a clone; the source archive holds no tests.

```bash
git clone https://github.com/jhchong0405/tsql-translator.git
cd tsql-translator
python -m venv .venv && . .venv/bin/activate
pip install ".[test]"
python -m pytest
```

The unit checks need no database. [docs/testing.md](docs/testing.md) describes them, the engine checks in Docker and
the parts that GitHub runs for a pull request.

## A translation needs evidence

- A translation of a new form needs the recorded result of SQL Server 2022: a corpus case. The engine checks then
  compare the result of each target with it.
- A refusal needs no engine. When the result is not known, refuse the form with a code and a reason.
- No SQL Server at hand? Open the pull request with the refusal, and give the statement and the result that you expect.

## Add a function rule

SOUNDEX is a complete example to read first: `s20_soundex` in `tsql_translator/tsql_strings.py`, its line `S20` in
`tsql_translator/tsql_expr.py`, and the cases `funcs/soundex_col` and `funcs/soundex_lit` of the corpus.

1. **Enter the facts of the function.** A rule reads them from these tables, so that each fact stands in one place:

   | Fact | Table |
   |---|---|
   | its name and its argument count | `SQLSERVER_FUNCTIONS` and `SQLSERVER_ARITY` in `tsql_dialects.py`. They hold every built-in function that `tools/tsql_sqlserver_names.py` measured on SQL Server 2022: normally there is nothing to add |
   | its result type | `FIXED_FUNCTION_TYPES`, `LENGTH_FUNCTIONS`, `INT_PREDICATES`, `FUNCTION_RESULTS` or `TEXT_RESULT_CLASSES` in `tsql_types.py` |
   | its int and float parameters | `INT_PARAMETERS`, `ANONYMOUS_INT_PARAMETERS`, `FLOAT_PARAMETERS` or `ANONYMOUS_FLOAT_PARAMETERS` in `tsql_arguments.py` |
   | it reads a text, or can return `''` | `TEXT_FUNCTIONS`, `TEXT_ANONYMOUS` and `EMPTY_RESULTS` in `tsql_strings.py` |
   | it had no translation until now | remove it from `NO_TARGET_FUNCTIONS`, `JSON_FUNCTIONS` or `ONE_TARGET_FUNCTIONS` in `tsql_strings.py` |
   | one example call for the checks | a row of `FUNCTIONS` in `tests/static_checks/ga.py` |

2. **Write the rule** in the module of its subject: `tsql_strings.py` for text, `tsql_math.py` for numbers,
   `tsql_date_math.py` or `tsql_date_format.py` for dates, `tsql_windows.py` for window functions. A rule is a function
   `fn(node, rc)` that returns the new node, or None for no change; the text of `Rule` in `tsql_base.py` is its
   contract. Give the new node its SQL Server type with `own(node, "S20", "varchar(4)")`. Refuse a form without a proved
   result with `rc.refuse(..)`.
3. **Register it** with one `Rule(..)` line: in `EXPR_RULES` of `tsql_expr.py` or, for a date function, of
   `tsql_dates.py`; a window function goes into `QUERY_RULES` of `tsql_query.py`. The rules of a list run in its order
   for one node, so the place of the line counts.
4. **Add one corpus case** for each form that translates. For a text or number function, add a row to a table of
   `tools/tsql_funcs_cases.py`. Then record the SQL Server result and write the case into
   `tests/tsql_corpus/funcs.json`:

   ```bash
   pip install -e ".[engines]"
   tests/engines/run_engines.sh up mssql
   python tools/tsql_funcs_cases.py --record --make-dbs --env-dir tests/engines/env
   ```

5. **Add a unit test** to the `tests/test_rules_*.py` file of the subject: the part of the SQL that decides the result,
   on each target, beside a near form that is refused.
6. **Write the generated files** again and never edit them by hand. The first command writes
   `tsql_translator/tsql_owner_sites.py`: read the difference that it prints. The second one writes `docs/codes.md` and
   `docs/rules.md`. The third one writes `tests/corpus_digest.json`, the digest of each corpus translation: the lines of
   your cases must be the only new ones.

   ```bash
   python -I -B tests/static_checks/owner_scan.py --write
   python tools/gen_codes.py
   python -B tests/corpus_digest.py --write
   ```

7. **Tell the user.** Add a line under "Unreleased" in [CHANGELOG.md](CHANGELOG.md), and a row in
   [docs/known-differences.md](docs/known-differences.md) when a result can still differ.
8. **Run the checks**: `python -m pytest`, and with Docker the engine checks of the category:

   ```bash
   tests/engines/run_engines.sh up
   tests/engines/run_engines.sh check --build-shared-fixture --category funcs
   tests/engines/run_engines.sh down
   ```

For a new code, a changed fact table or a new SQLGlot version, see
[When you change the translator](docs/testing.md#when-you-change-the-translator).

## Pull requests

- Keep one subject in one pull request, and keep a change of structure apart from a change of behaviour.
- Use made-up names and data in code, tests and texts. The test e-mail addresses use the example domains.
- GitHub runs the unit checks on each supported Python version. A pull request needs all of them.
