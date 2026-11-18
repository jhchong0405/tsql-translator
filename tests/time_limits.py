"""One rule for every time measurement of the tests.

A time over its limit is a warning (with the numbers) in the default run, so that a loaded machine never fails it.
With the environment variable ``TSQL_TRANSLATOR_TIMING=1`` a time over its limit is a failure. The parts of a test
that do not measure time (the rule that ran, a size, a refusal code) stay hard assertions in both runs.
"""

import os
import warnings

VARIABLE = "TSQL_TRANSLATOR_TIMING"


def strict():
    """True when a time over its limit is a failure (``TSQL_TRANSLATOR_TIMING=1``)."""
    return os.environ.get(VARIABLE) == "1"


def within(name, spent_ms, limit_ms):
    """True when ``spent_ms`` is at most ``limit_ms``. Over the limit: False in a strict run, else a warning that
    gives the numbers and True."""
    if spent_ms <= limit_ms:
        return True
    if strict():
        return False
    warnings.warn("time over its limit (a failure with %s=1): %s: %.1f ms, limit %.1f ms"
                  % (VARIABLE, name, spent_ms, limit_ms))
    return True
