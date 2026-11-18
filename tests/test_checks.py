"""pytest layer over the checks of tests/check_tsql.py (the corpus, the unit checks and the static checks).

Each test runs the check functions of check_tsql.py as they are and fails with the names of the checks that failed.
"""

import sys
import warnings
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import check_tsql as ct  # noqa: E402
import static_checks  # noqa: E402

from tsql_translator import tsql, tsql_base, tsql_owner, tsql_schema  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def provenance():
    """The checks run with the run-time provenance on (``tsql_owner.instrumented``; a program never turns it on) and
    with the fast walks of a translation (``tsql_base.walks``) for the checks that call the rules outside one."""
    with tsql_owner.instrumented(), tsql_base.walks():
        yield


# Checks that fail on the source of this package too (known before the copy). A test passes with them and warns;
# docs/testing.md lists them. A time over its limit is a warning of tests/time_limits.py, not a failure.
KNOWN = {
    "V01: a float variable 7 is CAST(7 AS DOUBLE PRECISION) on PostgreSQL":
        "a unit check older than the float rules: the corpus checks the value on the engines",
}


def _known(name):
    return any(name.startswith(prefix) for prefix in KNOWN)


def _assert_failed(failed):
    known = [name for name in failed if _known(name)]
    for name in known:
        warnings.warn("known check failure: %s" % name[:200])
    rest = [name for name in failed if not _known(name)]
    assert not rest, rest[:20]


class Args:
    category = None
    only = None
    rule = None
    disable_rule = None
    gate = False


def _failed(run):
    start = len(ct.failures)
    run()
    return ct.failures[start:]


@pytest.fixture(scope="module")
def corpus():
    """The corpus run (part a): every case and target once; the unit checks reuse its results."""
    assert tsql.AVAILABLE, tsql.PROBLEM
    out = {}

    def run():
        out["cases"], out["schemas"], out["serial"] = ct.part_a_corpus(tsql, tsql_schema, Args())
    out["failed"] = _failed(run)
    return out


@pytest.mark.parametrize("category", ct.CATEGORIES)
def test_corpus(corpus, category):
    failed = [name for name in corpus["failed"] if name.startswith("A %s/" % category)]
    assert not failed, failed[:20]


def test_corpus_gates(corpus):
    failed = [name for name in corpus["failed"] if not name.startswith(tuple("A %s/" % c for c in ct.CATEGORIES))]
    _assert_failed(failed)


def test_unit_checks(corpus):
    failed = _failed(lambda: ct.unit_checks(tsql, tsql_schema, corpus["schemas"], corpus["cases"], corpus["serial"]))
    _assert_failed(failed)


def test_version_guard():
    failed = _failed(lambda: ct.version_guard(tsql))
    assert not failed, failed


@pytest.mark.parametrize("check", ["static_substitution_check", "write_conversion_check", "corpus_structure_checks"])
def test_static(check):
    failed = _failed(getattr(ct, check))
    _assert_failed(failed)


@pytest.mark.parametrize("group", static_checks.GROUPS)
def test_static_group(group):
    failed = _failed(lambda: static_checks.run(ct.check, (group,)))
    _assert_failed(failed)
