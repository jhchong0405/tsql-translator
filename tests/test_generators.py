"""Each generator of tools/ gives the data of this repository that it writes.

A generator that runs without a database engine runs on a copy of the tree, and its output must equal the files byte
for byte. A generator that needs an engine is skipped with the reason. Every tool of tools/ is in one of these lists.
"""

import ast
import copy
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from static_checks import helpers

corpus_cases = helpers.tool("corpus_cases")

ROOT = Path(__file__).resolve().parents[1]
CORPUS_WRITERS = {"tools/tsql_class_cases.py": "class", "tools/tsql_dates_cases.py": "dates",
                  "tools/tsql_dml_cases.py": "dml", "tools/tsql_funcs_cases.py": "funcs",
                  "tools/tsql_matrix_cases.py": "matrix"}
CHECKERS = [
    ("tools/tsql_target_facts.py", ["--check"]),
    ("tools/gen_codes.py", ["--check"]),
]
ENGINE_ONLY = {
    "tools/tsql_sqlserver_names.py": "it measures the function names on SQL Server 2022",
    "tools/tsql_v01_fuzz.py": "its cases come from fuzzer runs on the three engines",
    "tools/tsql_convert_seed.py": "its table is the start of a certification on the engines; tests/test_rules_types.py "
                                  "runs it",
    "tools/tsql_read_cast_matrix.py": "its allow list comes from measurements on the engines",
    "tools/tsql_write_matrix.py": "its corpus cases come from a measurement on the engines",
}
NOT_GENERATORS = {"tools/corpus_cases.py", "tools/tsql_perf_lanes.py", "tools/tsql_reported_inputs.py"}
MSG_8134 = "Msg 8134: Divide by zero error encountered."
OWNER = corpus_cases.Owner({"query": "gen_"})


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    """A copy of the package, the tools and the corpus (the writers write into the copy, never into this tree)."""
    folder = tmp_path_factory.mktemp("tree")
    for name in ("tools", "tsql_translator", "tests/engines", "tests/tsql_corpus", "tests/tsql_fixture"):
        shutil.copytree(ROOT / name, folder / name, ignore=shutil.ignore_patterns("__pycache__", "env"))
    shutil.copy(ROOT / "tests" / "corpus_digest.py", folder / "tests")
    return folder


def _run(tool, args, cwd):
    env = dict(os.environ, PYTHONPATH=str(cwd))
    return subprocess.run([sys.executable, "-B", tool, *args], cwd=cwd, env=env, capture_output=True, text=True,
                          timeout=900)


@pytest.mark.parametrize("tool", CORPUS_WRITERS)
def test_generator_writes_its_corpus_cases(tree, tool):
    done = _run(tool, ["--write"], tree)
    assert done.returncode == 0, done.stderr[-1500:]
    for category in corpus_cases.OWNERS[CORPUS_WRITERS[tool]].prefixes:
        name = "tests/tsql_corpus/%s.json" % category
        assert (tree / name).read_bytes() == (ROOT / name).read_bytes(), name
    assert "no SQL Server result: " not in done.stdout


@pytest.mark.parametrize("tool, args", CHECKERS, ids=[c[0] for c in CHECKERS])
def test_generator_check_mode(tool, args):
    done = _run(tool, args, ROOT)
    assert done.returncode == 0, done.stdout[-800:] + done.stderr[-800:]


@pytest.mark.parametrize("tool", sorted(ENGINE_ONLY))
def test_generator_that_needs_an_engine(tool):
    pytest.skip(ENGINE_ONLY[tool])


OLD_COUNTER = "\n\ndef emitted_volatile_counts(sql):\n    return 9, 9\n"
STATIC_RUNS = {"tools/tsql_write_matrix.py": ["--internal", "--only", "upd_lit_int_int"],
               "tools/tsql_read_cast_matrix.py": ["--static", "--only", "rcm_col_cast_ti_v1_tinyint"]}


@pytest.mark.parametrize("tool", STATIC_RUNS)
def test_a_matrix_checks_the_translator_of_another_checkout(tmp_path, tool):
    package = tmp_path / "tsql_translator"
    package.mkdir()
    for path in (ROOT / "tsql_translator").glob("*.py"):
        text = path.read_text(encoding="utf-8").replace("tsql_final", "tsql_last")
        (package / path.name.replace("tsql_final", "tsql_last")).write_text(text, encoding="utf-8")
    with open(package / "tsql_expr.py", "a", encoding="utf-8") as handle:
        handle.write(OLD_COUNTER)
    done = _run(tool, [*STATIC_RUNS[tool], "--code", str(tmp_path)], ROOT)
    copied = re.findall(r"(\w+) +OK 0, REFUSED 0, INTERNAL 0, COPIED 1", done.stdout)
    assert copied == ["oracle", "postgres"], done.stdout + done.stderr[-1500:]


def test_every_tool_is_listed():
    tools = {path.relative_to(ROOT).as_posix() for path in (ROOT / "tools").glob("*.py")}
    listed = set(CORPUS_WRITERS) | {c[0] for c in CHECKERS} | set(ENGINE_ONLY) | NOT_GENERATORS
    assert tools == listed, sorted(tools ^ listed)


TEXTS = [path.relative_to(ROOT).as_posix() for folder in ("tools", "tests/engines", "tests/tsql_fixture")
         for path in sorted((ROOT / folder).glob("*.py"))]


@pytest.mark.parametrize("name", TEXTS)
def test_the_text_of_a_tool_names_only_files_that_exist(name):
    text = ast.get_docstring(ast.parse((ROOT / name).read_text(encoding="utf-8"))) or ""
    folders = ("", "tools", "tests", "tests/engines", "tests/tsql_fixture", "tests/static_checks", "tsql_translator")
    named = set(re.findall(r"[\w./-]*\w\.(?:py|sh)\b", text))
    assert not {file for file in named if not any((ROOT / folder / file).is_file() for folder in folders)}


def test_every_expectation_mark_equals_the_corpus():
    assert corpus_cases.mark_problems() == []


def test_a_corpus_case_has_one_generator_at_most():
    owners = corpus_cases.OWNERS.values()
    shared = [case["id"] for category in corpus_cases.CATEGORIES for case in corpus_cases.load(category)["cases"]
              if sum(owner.owns(case) for owner in owners) > 1]
    assert not shared


def _item(name, **more):
    return dict({"category": "query", "id": "gen_" + name, "rules": ["Q01"], "why": "a case", "tsql": "SELECT 1 AS a",
                 "ordered": False}, **more)


def _answer(rows=(("1",),), **more):
    return dict({"ok": True, "columns": ["a"], "rows": [list(row) for row in rows], "row_count": len(rows),
                 "affected": None, "error": None}, **more)


def _stopped(text):
    return {"ok": False, "columns": [], "rows": [], "row_count": 0, "affected": None, "error": text}


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    monkeypatch.setattr(corpus_cases, "CORPUS", tmp_path)
    result = corpus_cases.reference(_answer(), None, False)
    by_hand = [corpus_cases.corpus_case(corpus_cases.Owner({"query": ""}), dict(_item("x"), id=name), result)
               for name in ("first", "last")]
    kept = corpus_cases.corpus_case(OWNER, _item("kept", expect={"oracle": {"known": "by_design"}}), result)
    kept["expect"]["postgres"]["sql"] = "SELECT 1 AS a"
    corpus_cases.save("query", {"format": 1, "cases": [by_hand[0], kept, by_hand[1]]})
    return lambda: corpus_cases.load("query")["cases"]


@pytest.fixture
def server(monkeypatch):
    calls, answers = [], {}

    def go(engine, main_sql, check_sql, db):
        calls.append((db, main_sql, check_sql))
        return copy.deepcopy(answers.get(main_sql, (_answer(), None)))

    monkeypatch.setattr(corpus_cases.engines, "go", go)
    monkeypatch.setattr(corpus_cases.engines, "clock_today", lambda db: "2026-01-02")
    for name in ("create_db", "load_fixture", "load_extras", "drop_db", "reset_counters"):
        monkeypatch.setattr(corpus_cases.eng, name, lambda *args, _name=name, **more: calls.append((_name, *args[1:])))
    monkeypatch.setattr(corpus_cases.eng, "counter_objects", lambda engine, db: {"seq_a"})
    monkeypatch.setattr(corpus_cases.eng, "exists_db", lambda engine, db: db == "tsqlt_query")
    monkeypatch.setattr(corpus_cases.eng, "close_all", lambda: None)
    return calls, answers


def test_the_cases_of_a_generator_replace_its_cases_in_their_place(corpus):
    built, waiting = corpus_cases.build(OWNER, [_item("kept"), _item("new", mssql=dict(corpus_cases.NO_RESULT))])
    corpus_cases.write(OWNER, built, waiting)
    assert [case["id"] for case in corpus()] == ["query/first", "query/gen_kept", "query/gen_new", "query/last"]
    assert corpus()[1]["expect"]["mssql"]["rows"] == [["1"]]
    assert corpus()[1]["expect"]["postgres"]["sql"] == "SELECT 1 AS a"
    assert corpus()[1]["expect"]["oracle"]["known"] is None


def test_a_changed_case_without_a_result_is_not_written(corpus):
    before = corpus()
    built, waiting = corpus_cases.build(OWNER, [_item("kept", tsql="SELECT 2 AS a")])
    assert [case["id"] for case in waiting] == ["query/gen_kept"]
    with pytest.raises(SystemExit, match="1 changed case.*query/gen_kept"):
        corpus_cases.write(OWNER, built, waiting)
    assert corpus() == before


@pytest.mark.parametrize("name", ["first", "gen_other_file"])
def test_a_generator_writes_only_its_own_ids(corpus, name):
    before = corpus()
    foreign = dict(copy.deepcopy(before[0]), id="query/" + name, probe={"file": "other.json"})
    with pytest.raises(SystemExit, match="not a case of this generator"):
        corpus_cases.replace_cases("query", OWNER, [foreign])
    assert corpus() == before


def test_a_missing_database_stops_the_recorder_before_the_first_case(corpus, server):
    calls, _ = server
    cases = corpus_cases.build(OWNER, [_item("a", tsql="SELECT 2 AS a")])[1]
    with pytest.raises(SystemExit, match="the SQL Server database other_query does not exist"):
        corpus_cases.record(cases, (), "other")
    assert calls == []


@pytest.mark.parametrize("text", ["Msg 18456: Login failed for user 'sa'.", "Msg 20003: Adaptive Server connection "
                                  "timed out", "Msg 4060: Cannot open database", "connection is closed", ""])
def test_only_an_answer_of_sql_server_is_recorded(corpus, server, text):
    calls, answers = server
    answers.update({"SELECT 2 AS a": (_stopped(text), None), "SELECT 1 / 0 AS a": (_stopped(MSG_8134), None)})
    cases = corpus_cases.build(OWNER, [_item("a", tsql="SELECT 2 AS a"), _item("b", tsql="SELECT 1 / 0 AS a")])[1]
    found, failed = corpus_cases.record(cases, (), "tsqlt")
    assert list(failed) == ["query/gen_a"]
    assert found == {"query/gen_b": dict(corpus_cases.NO_RESULT, error=MSG_8134)}


def test_a_recorded_write_holds_its_check_rows_or_the_error_of_the_check(corpus, server):
    calls, answers = server
    done = _answer(rows=(), columns=[], affected=3)
    answers.update({"UPDATE a": (done, _answer(rows=[("%d" % n,) for n in range(101)])),
                    "UPDATE b": (done, _stopped(MSG_8134))})
    cases = corpus_cases.build(OWNER, [_item("a", tsql="UPDATE a", check="SELECT a"),
                                       _item("b", tsql="UPDATE b", check="SELECT b")])[1]
    found, failed = corpus_cases.record(cases, {"query/gen_a"}, "tsqlt")
    assert not failed and [call[0] for call in calls] == ["reset_counters", "tsqlt_query"] * 2
    assert found["query/gen_a"] == dict(
        corpus_cases.NO_RESULT, affected=3, check_columns=["a"], check_rows=[["%d" % n] for n in range(100)],
        check_row_count=101, truncated=True, clock_date="2026-01-02")
    assert found["query/gen_b"] == dict(corpus_cases.NO_RESULT, error=MSG_8134)


@pytest.mark.parametrize("text, reset", [("SELECT NEXT VALUE FOR dbo.Seq_A AS a", True),
                                         ("SELECT 'seq_ab' AS a", False)])
def test_a_recorded_read_that_names_a_counter_starts_from_its_first_value(corpus, server, text, reset):
    calls, _ = server
    corpus_cases.record(corpus_cases.build(OWNER, [_item("a", tsql=text)])[1], (), "tsqlt")
    assert [call[0] for call in calls] == ["reset_counters"] * reset + ["tsqlt_query"]


def test_the_made_databases_are_dropped_after_a_failure(corpus, server, monkeypatch):
    calls, _ = server

    def broken(engine, db):
        raise RuntimeError("no fixture")

    monkeypatch.setattr(corpus_cases.eng, "load_fixture", broken)
    cases = corpus_cases.build(OWNER, [_item("a", tsql="SELECT 2 AS a")])[1]
    with pytest.raises(RuntimeError):
        corpus_cases.record(cases, (), "mine", make_databases=True)
    assert calls == [("create_db", "mine_query"), ("drop_db", "mine_query")]


def test_record_writes_the_new_results_and_keeps_the_others(corpus, server, capsys):
    calls, _ = server
    items = [_item("kept"), _item("new", tsql="SELECT 2 AS a")]
    assert corpus_cases.run(OWNER, lambda: items, "", ["--record"]) == 0
    assert [call[1] for call in calls] == ["SELECT 2 AS a"]
    assert [case["id"] for case in corpus()] == ["query/first", "query/gen_kept", "query/gen_new", "query/last"]
    assert "1 results recorded" in capsys.readouterr().out
    assert json.dumps(corpus()[2]["expect"]["mssql"]["rows"]) == '[["1"]]'


def _raw(name="by_hand", tsql="SELECT 3 AS a", oracle=None, **more):
    return dict({"id": "query/" + name, "category": "query", "rules": ["Q01"], "tsql": tsql, "mode": "read",
                 "check": None, "ordered": False, "why": "a new case", "expect": {"oracle": oracle or {}}}, **more)


def _measured(tsql="SELECT 3 AS a", run_id="other/name", mssql=None, clock_date=None, **oracle):
    equal = {"status": "EQUAL", "detail": None, "warnings": []}
    return {"id": run_id, "category": "query", "mode": "read", "tsql": tsql, "check": None, "clock_date": clock_date,
            "mssql": mssql or _answer(), "mssql_check": None, "targets": {"oracle": dict(equal, **oracle),
                                                                          "postgres": equal}}


@pytest.fixture
def add(corpus, tmp_path):
    def run(cases, results, *more):
        for name, value in (("cases", cases), ("results", results)):
            (tmp_path / ("new_%s.json" % name)).write_text(json.dumps(value), encoding="utf-8")
        return corpus_cases.main([str(tmp_path / "new_cases.json"), "--results", str(tmp_path / "new_results.json"),
                                  *more])
    return run


def test_the_result_of_a_clock_case_holds_the_date_of_its_run(corpus, tmp_path, capsys):
    item, path = _item("clock", tsql="SELECT 3 AS a", clock=True), tmp_path / "results.json"
    before = corpus()
    path.write_text(json.dumps([_measured()]), encoding="utf-8")
    assert corpus_cases.run(OWNER, lambda: [_item("kept"), item], "", ["--results", str(path)]) == 1
    assert [case["id"] for case in corpus()] == [case["id"] for case in before]
    assert "query/gen_clock -- its run has no clock_date" in capsys.readouterr().out
    path.write_text(json.dumps([_measured(clock_date="2026-01-02")]), encoding="utf-8")
    assert corpus_cases.run(OWNER, lambda: [_item("kept"), item], "", ["--results", str(path)]) == 0
    assert corpus()[2]["expect"]["mssql"] == dict(before[1]["expect"]["mssql"], clock_date="2026-01-02")
    assert corpus_cases.build(OWNER, [_item("kept"), item])[1] == []


def test_a_case_with_a_proved_result_is_added_at_the_end(corpus, add):
    before = corpus()
    assert add([_raw()], [_measured()]) == 0 and corpus() == before
    assert add([_raw()], [_measured()], "--write") == 0
    assert corpus()[:-1] == before and corpus()[-1]["id"] == "query/by_hand"
    assert corpus()[-1]["expect"]["mssql"] == corpus_cases.reference(_answer(), None, False)
    assert (corpus()[-1]["schema"], corpus()[-1]["note"], corpus()[-1]["probe"]) == ("fixture", "a new case", None)
    after = corpus()
    assert add([_raw()], [_measured()], "--write") == 0 and corpus() == after


def test_a_clock_case_by_hand_keeps_the_date_of_its_run(corpus, add, capsys):
    assert add([_raw(clock=True)], [_measured()], "--write") == 1
    assert "stays out: query/by_hand -- its run has no clock_date" in capsys.readouterr().out
    assert add([_raw(clock=True)], [_measured(clock_date="2026-01-02")], "--write") == 0
    assert corpus()[-1]["expect"]["mssql"]["clock_date"] == "2026-01-02" and "clock" not in corpus()[-1]
    assert add([_raw()], [_measured()], "--write") == 1
    assert corpus()[-1]["expect"]["mssql"]["clock_date"] == "2026-01-02"


def test_a_case_of_a_generator_is_not_replaced_by_hand(corpus, add, monkeypatch, capsys):
    owner = corpus_cases.Owner({"query": ""}, "made_cases.json")
    monkeypatch.setitem(corpus_cases.OWNERS, "made", owner)
    result = corpus_cases.reference(_answer(), None, False)
    corpus_cases.replace_cases("query", owner, [corpus_cases.corpus_case(owner, _item("made"), result)])
    before = corpus()
    assert add([_raw(name="gen_made", tsql="SELECT 1 AS a")], [_measured(tsql="SELECT 1 AS a")], "--write") == 1
    assert corpus() == before
    assert "query/gen_made -- a generator makes the case with this id" in capsys.readouterr().out


KNOWN_ROWS = {"known": "empty_vs_null", "known_rows": [["2"]]}
TWO_ROWS = {"known": "empty_vs_null", "known_rows": [[None], ["2"]]}


@pytest.mark.parametrize("ordered, code", [(True, 1), (False, 0)])
def test_the_order_of_the_known_rows_counts_in_an_ordered_case(corpus, add, capsys, ordered, code):
    turned = _measured(status="SILENT", result=_answer(rows=[("2",), (None,)]))
    assert add([_raw(oracle=TWO_ROWS, ordered=ordered)], [turned], "--write") == code
    assert ("same rows, different order" in capsys.readouterr().out) == ordered
    right = _measured(status="SILENT", result=_answer(rows=[(None,), ("2",)]))
    assert add([_raw(oracle=TWO_ROWS, ordered=ordered)], [right], "--write") == 0


@pytest.mark.parametrize("oracle, got", [
    ({"refuse": "R25"}, {"status": "REFUSED", "detail": "R25: a reason"}),
    ({"warnings": ["W03"]}, {"warnings": ["W01", "W03"]}),
    (KNOWN_ROWS, {"status": "SILENT", "result": _answer(rows=[("2",)])}),
    ({"known": "by_design", "known_error": "overflow"},
     {"status": "LOUD", "result": _stopped("ORA-01426: numeric overflow")}),
    ({"skip": "another catalogue"}, {"status": "SILENT"})])
def test_a_target_that_does_what_the_case_expects_is_a_proof(corpus, add, oracle, got):
    assert add([_raw(oracle=oracle)], [_measured(**got)], "--write") == 0
    assert corpus()[-1]["id"] == "query/by_hand"


@pytest.mark.parametrize("raw, results, reason", [
    (_raw(), [], "no result"),
    (_raw(), [_measured(tsql="SELECT 4 AS a")], "no result"),
    (_raw(), [_measured(status="SILENT", detail="other rows")], "oracle: SILENT other rows"),
    (_raw(), [_measured(mssql=_stopped("harness"))], "SQL Server gave no answer: harness"),
    (_raw(), [_measured(), _measured(status="LOUD")], "2 different results"),
    (_raw(oracle={"refuse": "R25"}), [_measured()], "oracle: expects R25, gives EQUAL"),
    (_raw(oracle={"refuse": "R25"}), [_measured(status="REFUSED", detail="R19: x")], "expects R25, gives REFUSED R19"),
    (_raw(oracle={"warnings": ["W03"]}), [_measured()], "oracle: does not show W03"),
    (_raw(oracle=KNOWN_ROWS), [_measured(status="SILENT", result=_answer())], "oracle: SILENT"),
    (_raw(name="first"), [_measured()], "the corpus has another case with this id")])
def test_a_case_without_a_proof_stays_out_with_the_reason(corpus, add, capsys, raw, results, reason):
    before = corpus()
    assert add([raw], results, "--write") == 1 and corpus() == before
    assert reason in capsys.readouterr().out


def test_the_result_with_the_id_of_the_case_decides(corpus, add):
    assert add([_raw()], [_measured(status="LOUD"), _measured(run_id="query/by_hand")], "--write") == 0


def test_the_id_prefix_of_a_generator_is_refused(corpus, add):
    with pytest.raises(SystemExit, match="a generator makes the cases"):
        add([_raw(name="class_a")], [_measured()])
