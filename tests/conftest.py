"""pytest settings of the checks.

SQLGlot turns on a strict check of the node arguments when pytest or unittest is loaded
(``sqlglot.expressions.core.UNITTEST``). A program that uses the translator runs without it, so the checks run
without it too: else a T-SQL call with an argument count that SQL Server rejects (``LEN('a', 'b')``) is refused as
an internal error instead of the measured SQL Server error.
"""

import sqlglot.expressions.core as _sqlglot_core

_sqlglot_core.UNITTEST = False


def pytest_report_header(config):
    """The package under test: its version and the folder it was imported from (an installed copy or this tree)."""
    import tsql_translator

    return "tsql_translator %s from %s" % (tsql_translator.__version__, tsql_translator.__file__)
