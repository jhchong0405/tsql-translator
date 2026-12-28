"""pytest layer over the checks of tests/check_tsql.py (the corpus, the unit checks and the static checks).

Each test runs one part of check_tsql.py as it is and fails with the names of the checks that failed. No test needs the
result of another one, so any choice of them runs in a process of its own.
"""

import dataclasses
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import check_tsql as ct  # noqa: E402
import corpus_digest  # noqa: E402
import static_checks  # noqa: E402

from tsql_translator import tsql, tsql_base, tsql_owner, tsql_schema  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def provenance():
    """The checks run with the run-time provenance on (``tsql_owner.instrumented``; a program never turns it on) and
    with the fast walks of a translation (``tsql_base.walks``) for the checks that call the rules outside one."""
    with tsql_owner.instrumented(), tsql_base.walks():
        yield


def _failed(run, *arguments):
    start = len(ct.failures)
    run(*arguments)
    return ct.failures[start:]


def _corpus(category, only=None):
    selection = SimpleNamespace(category=[category], only=only, rule=None, disable_rule=None)
    return _failed(ct.part_a_corpus, tsql, tsql_schema, selection)


@pytest.mark.parametrize("category", ct.CATEGORIES)
def test_corpus(category):
    assert tsql.AVAILABLE, tsql.PROBLEM
    failed = _corpus(category)
    assert not failed, failed[:20]


CHANGES = [{"sql": "SELECT 42 AS garbage"}, {"keyword": "WITH"}, {"warnings": [tsql.Note("W99", "a text")]}]


@pytest.mark.parametrize("change", CHANGES, ids=lambda change: next(iter(change)))
def test_a_changed_translation_fails_and_names_the_case(monkeypatch, change):
    translate = ct.translate_case
    monkeypatch.setattr(ct, "translate_case", lambda *arguments: dataclasses.replace(translate(*arguments), **change))
    assert _corpus("funcs", "funcs/len_col") == ["A funcs/len_col oracle", "A funcs/len_col postgres"]


def test_a_case_without_a_digest_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(corpus_digest, "PATH", tmp_path / "none.json")
    assert _corpus("funcs", "funcs/len_col") == ["A funcs/len_col oracle", "A funcs/len_col postgres"]


def test_the_digest_file_keeps_what_an_engine_run_proved(monkeypatch, tmp_path):
    monkeypatch.setattr(corpus_digest, "PATH", tmp_path / "digest.json")
    same, changed, gone = ("a/1", "oracle"), ("a/1", "postgres"), ("a/2", "oracle")
    case = {"id": "a/1", "expect": {"oracle": {}, "postgres": {}}}
    result = SimpleNamespace(sql="SELECT 1", keyword="SELECT", warnings=[])
    now = corpus_digest.digest(result)
    corpus_digest.write({same: (now, "unproved"), gone: ("0" * 16, "unproved")})
    assert corpus_digest.accept({same: now, changed: "1" * 16}) == [changed]
    assert corpus_digest.read() == {same: (now, "proved"), changed: ("1" * 16, "proved"), gone: ("0" * 16, "unproved")}
    assert corpus_digest.stale([case]) == [gone]
    rows = corpus_digest.updated({same: result, changed: result}, [case], [case])
    assert rows == {same: (now, "proved"), changed: (now, "unproved")}


def test_a_worker_that_raises_fails_the_thread_check(monkeypatch):
    schemas, translate, calls = ct.load_schemas(tsql_schema), ct.translate_case, []
    monkeypatch.setattr(ct, "SAMPLE_SIZE", 1)
    pairs = len(ct.sample_pairs())

    def broken(*arguments):
        calls.append(1)
        if len(calls) == pairs + 2:
            raise KeyError("a worker")
        return translate(*arguments)
    monkeypatch.setattr(ct, "translate_case", broken)
    assert len(_failed(ct.thread_check, tsql, schemas)) == 1


@pytest.mark.parametrize("unit", ct.UNIT_CHECKS, ids=lambda unit: unit.__name__)
def test_unit_checks(unit):
    failed = _failed(ct.run_unit, unit)
    assert not failed, failed[:20]


def test_version_guard():
    failed = _failed(ct.version_guard, tsql)
    assert not failed, failed


@pytest.mark.parametrize("check", ct.STRUCTURE_CHECKS, ids=lambda check: check.__name__)
def test_static(check):
    failed = _failed(check)
    assert not failed, failed[:20]


@pytest.mark.parametrize("group", static_checks.GROUPS)
def test_static_group(group):
    failed = _failed(static_checks.run, ct.check, (group,))
    assert not failed, failed[:20]
