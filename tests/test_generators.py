"""Each generator of tools/ gives the data file of this repository that it writes.

A generator that runs without a database engine runs on a copy of the tree, and its output must equal the file byte
for byte. A generator that needs an engine or the probe folder is compared on the part that needs none, or skipped
with the reason. Every tool of tools/ is in one of these lists.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# (tool, arguments, the files that it writes)
WRITERS = [
    ("tools/tsql_dates_cases.py", ["--write"], ["tools/tsql_dates_cases.json"]),
    ("tools/tsql_matrix_cases.py", ["--write"], ["tools/tsql_finish_cases.json"]),
    ("tools/tsql_funcs_cases.py", [], ["tools/tsql_funcs_cases.json"]),
]
# (tool, arguments): the tool compares its own output with the file (exit 0 when they are equal)
CHECKERS = [
    ("tools/tsql_target_facts.py", ["--check"]),
    ("tools/gen_codes.py", ["--check"]),
]
PARTLY = ["tools/tsql_dml_cases.py"]
ENGINE_ONLY = {
    "tools/tsql_class_cases.py": "its --write records SQL Server results, and the corpus cases that it wrote were "
                                 "edited later (the note texts, the odoo profile of the O03 cases, the warnings of "
                                 "22 cases), so a rebuild differs from tests/tsql_corpus",
    "tools/tsql_corpus_from_probe.py": "it reads the results of the probe runs, which are not in the repository",
    "tools/tsql_sqlserver_names.py": "it measures the function names on SQL Server 2022",
    "tools/tsql_v01_fuzz.py": "its cases come from fuzzer runs on the three engines",
    "tools/tsql_read_cast_matrix.py": "its allow list comes from measurements on the engines",
    "tools/tsql_write_matrix.py": "its corpus cases come from a measurement on the engines",
}
NOT_GENERATORS = {"tools/tsql_reported_inputs.py", "tools/tsql_perf_lanes.py"}


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    """A copy of the package and the tools (the writers write into the copy, never into this tree)."""
    copy = tmp_path_factory.mktemp("tree")
    for name in ("tools", "tsql_translator"):
        shutil.copytree(ROOT / name, copy / name, ignore=shutil.ignore_patterns("__pycache__"))
    return copy


def _run(tool, args, cwd):
    env = dict(os.environ, PYTHONPATH=str(cwd))
    return subprocess.run([sys.executable, "-B", tool, *args], cwd=cwd, env=env, capture_output=True, text=True,
                          timeout=900)


@pytest.mark.parametrize("tool, args, outputs", WRITERS, ids=[w[0] for w in WRITERS])
def test_generator_writes_its_data(tree, tool, args, outputs):
    done = _run(tool, args, tree)
    assert done.returncode == 0, done.stderr[-1500:]
    for output in outputs:
        assert (tree / output).read_bytes() == (ROOT / output).read_bytes(), output


@pytest.mark.parametrize("tool, args", CHECKERS, ids=[c[0] for c in CHECKERS])
def test_generator_check_mode(tool, args):
    done = _run(tool, args, ROOT)
    assert done.returncode == 0, done.stdout[-800:] + done.stderr[-800:]


def test_dml_generator_rebuilds_its_corpus_cases():
    """``tools/tsql_dml_cases.py --write`` records the SQL Server results on an engine; the rest needs none. Each case
    that it writes, with the recorded SQL Server result and the expectation marks that
    ``tools/tsql_corpus_from_probe.py`` applies, equals the case of tests/tsql_corpus/dml.json, in the same order."""
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        import tsql_corpus_from_probe
        import tsql_dml_cases
    finally:
        sys.path.remove(str(ROOT / "tools"))
    doc = json.loads(tsql_dml_cases.CORPUS.read_text(encoding="utf-8"))
    old = {case["id"]: case for case in doc["cases"]}
    mine = [case for case in doc["cases"] if case["id"].startswith(tuple(tsql_dml_cases.PREFIXES.values()))]
    built = {"cases": [tsql_dml_cases.corpus_case(item, old[item["id"]]["expect"]["mssql"])
                       for item in tsql_dml_cases.all_cases()]}
    tsql_corpus_from_probe.apply_expect_marks(built, tsql_corpus_from_probe.expect_marks())
    assert [case["id"] for case in built["cases"]] == [case["id"] for case in mine]
    wrong = [case["id"] for case, kept in zip(built["cases"], mine) if case != kept]
    assert not wrong, wrong


@pytest.mark.parametrize("tool", sorted(ENGINE_ONLY))
def test_generator_that_needs_an_engine(tool):
    pytest.skip(ENGINE_ONLY[tool])


def test_every_tool_is_listed():
    tools = {path.relative_to(ROOT).as_posix() for path in (ROOT / "tools").glob("*.py")}
    listed = {w[0] for w in WRITERS} | {c[0] for c in CHECKERS} | set(PARTLY) | set(ENGINE_ONLY) | NOT_GENERATORS
    assert tools == listed, sorted(tools ^ listed)
