# Third-party software

tsql-translator uses one package besides the Python standard library.

| Package | Version | Licence | Source | Licence text |
|---|---|---|---|---|
| sqlglot | 30.23.0 (the pure Python wheel `sqlglot-30.23.0-py3-none-any.whl`; not the extras `[c]` or `[rs]`) | MIT, "Copyright (c) 2026 Toby Mao" | https://github.com/tobymao/sqlglot | `licenses/sqlglot-30.23.0-LICENSE.txt` |

The translator subclasses the SQLGlot dialects, parser and generator and reads its parse trees, so it pins the exact
version (`sqlglot==30.23.0` in `pyproject.toml`). With another version installed, `translate()` raises
`tsql_translator.tsql.Unavailable`. A change of the version changes `pyproject.toml`, the version guard of
`tsql_translator/tsql.py` (`SQLGLOT_VERSION`), this file and the licence file, and runs the whole corpus on the
engines (docs/testing.md).

The engine checks (optional, `pip install ".[engines]"`) also use pymssql, psycopg and python-oracledb. They are
not part of the package.
