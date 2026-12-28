"""The engine check without an engine: a stub gives the result of each run."""

import json
from types import SimpleNamespace

import pytest
from static_checks import helpers

from tsql_translator import tsql, tsql_schema

cte = helpers.tool("check_tsql_engines")

OLD_TEXT = "SELECT 1 AS a"
MSG_8114 = "Msg 8114: Error converting data type varchar to numeric."
MSG_208 = "Msg 208: Invalid object name 't_extra'."
OK, STOPPED = {"ok": True, "error": None}, {"ok": False, "error": MSG_8114}
ERROR_RUNS = [
    ("the expected number", STOPPED, None, None),
    ("the expected number in the check query", OK, STOPPED, None),
    ("another number", {"ok": False, "error": MSG_208}, None, "raises Msg 208, expected Msg 8114"),
    ("another number in the check query", OK, {"ok": False, "error": MSG_208}, "raises Msg 208, expected Msg 8114"),
    ("a statement timeout", {"ok": False, "error": "TIMEOUT (30 s statement limit): Msg 20003: timed out"}, None,
     "raises Msg 20003, expected Msg 8114"),
    ("a text without a number", {"ok": False, "error": "connection is closed"}, None,
     "raises no Msg number, expected Msg 8114"),
]
CASE = {
    "id": "select/stub", "category": "select", "mode": "read", "schema": None, "db": {}, "rules": [],
    "tsql": "SELECT 1 AS a",
    "expect": {"mssql": {"columns": ["a"], "rows": [["1"]], "row_count": 1, "error": None},
               "oracle": {"sql": OLD_TEXT, "warnings": []}, "postgres": {"sql": None, "warnings": []}}}


def _result(value):
    return {"ok": True, "columns": ["a"], "kinds": ["num"], "rows": [[value]], "row_count": 1, "affected": None,
            "error": None, "notes": [], "result_sets": 1}


@pytest.fixture
def check(tmp_path, monkeypatch):
    corpus, results, runs = tmp_path / "select.json", {}, []

    def save(case):
        corpus.write_text(json.dumps({"cases": [case]}), encoding="utf-8")

    def go(engine, main_sql, check_sql, db, returning=None):
        runs.append(engine)
        return results.get(engine, _result("1")), None

    monkeypatch.setattr(cte, "CORPUS", tmp_path)
    monkeypatch.setattr(cte.corpus_digest, "PATH", tmp_path / "digest.json")
    postgres = tsql.translate(CASE["tsql"], tsql.Context("postgres", "read", None, tsql.Options()))
    cte.corpus_digest.write({("select/stub", "oracle"): ("0" * 16, "proved"),
                             ("select/stub", "postgres"): (cte.corpus_digest.digest(postgres), "unproved")})
    monkeypatch.setattr(cte, "Schemas", lambda module: SimpleNamespace(get=lambda *key: None))
    monkeypatch.setattr(cte, "lock", lambda prefix: open(tmp_path / "lock", "w"))
    monkeypatch.setattr(cte, "go", go)
    monkeypatch.setattr(cte.eng, "missing_settings", list)
    monkeypatch.setattr(cte.eng, "run", lambda engine, sql, db=None: _result("1"))
    monkeypatch.setattr(cte.eng, "verify_fixture", lambda **options: True)

    def run(*options):
        runs.clear()
        code = cte.main(["--category", "select", *options])
        expect = json.loads(corpus.read_text(encoding="utf-8"))["cases"][0]["expect"]
        return code, {target: expect[target].get("sql") for target in cte.TARGETS}, list(runs)

    def part(target):
        return cte.corpus_digest.read()[("select/stub", target)][1]

    save(CASE)
    return SimpleNamespace(run=run, save=save, results=results, part=part)


def test_a_changed_golden_text_is_a_fail_and_does_not_run(check, capsys):
    code, texts, runs = check.run()
    assert code == 1 and texts == {"oracle": OLD_TEXT, "postgres": None}
    assert runs == ["mssql", "postgres"]
    assert "FAIL  select/stub oracle  -- translation differs from the golden text" in capsys.readouterr().out


def test_a_changed_digest_is_a_fail_and_does_not_run(check, capsys):
    check.save(dict(CASE, expect=dict(CASE["expect"], oracle={"sql": None, "warnings": []})))
    code, _, runs = check.run()
    assert code == 1 and runs == ["mssql", "postgres"]
    assert "FAIL  select/stub oracle  -- the digest is" in capsys.readouterr().out


def test_accept_golden_replaces_a_changed_translation_and_names_it(check, capsys):
    code, texts, runs = check.run("--accept-golden")
    replaced = [line for line in capsys.readouterr().out.splitlines() if " replaced: " in line]
    assert code == 0 and runs == ["mssql", "oracle", "postgres"]
    assert "FROM DUAL" in texts["oracle"] and texts["postgres"] is None
    assert check.part("oracle") == check.part("postgres") == "proved"
    assert replaced == ["accept-golden: select/stub oracle replaced: %s" % " ".join(texts["oracle"].split())]
    assert check.run() == (0, texts, ["mssql", "oracle", "postgres"])
    check.run("--accept-golden")
    assert " replaced: " not in capsys.readouterr().out


def test_accept_golden_keeps_the_text_of_a_wrong_result(check, capsys):
    check.results["oracle"] = _result("2")
    code, texts, _ = check.run("--accept-golden")
    assert code == 1 and texts["oracle"] == OLD_TEXT and check.part("postgres") == "proved"
    assert cte.corpus_digest.read()[("select/stub", "oracle")] == ("0" * 16, "proved")
    assert " replaced: " not in capsys.readouterr().out


@pytest.mark.parametrize("name, ref, ref_check, want", ERROR_RUNS, ids=[run[0] for run in ERROR_RUNS])
def test_the_number_of_an_expected_error(name, ref, ref_check, want):
    expected = {"error": MSG_8114}
    problem = cte.expected_problem(expected, ref, ref_check, False, False, error_numbers=True)
    assert problem is None if want is None else want in problem
    assert cte.expected_problem(expected, ref, ref_check, False, False) is None


@pytest.mark.parametrize("options, code", [((), 0), (("--error-numbers",), 1)])
def test_the_error_number_option_reaches_the_case(check, capsys, options, code):
    refused = {"refuse": "R25", "warnings": []}
    check.save(dict(CASE, tsql="SELECT 1.5 / NEXT VALUE FOR q AS a",
                    expect={"mssql": {"error": MSG_8114}, "oracle": refused, "postgres": refused}))
    check.results["mssql"] = {**_result("1"), "ok": False, "error": MSG_208}
    assert check.run(*options)[0] == code
    failed = "FAIL  select/stub mssql  -- reference changed: SQL Server raises Msg 208, expected Msg 8114"
    assert (failed in capsys.readouterr().out) == bool(code)


@pytest.mark.parametrize("target, text", [
    ("oracle", "DatabaseError: ORA-01452: cannot CREATE UNIQUE INDEX; duplicate keys found"),
    ("postgres", 'UniqueViolation: could not create unique index "ix"')])
def test_a_unique_index_over_equal_keys_is_one_error_class(target, text):
    raised = {"ok": False, "error": "Msg 1505: The CREATE UNIQUE INDEX statement terminated because a duplicate key "
                                    "was found for the object name 'dbo.t' and the index name 'ix'."}
    stopped = {"ok": False, "error": text}
    assert cte.compare_target({}, True, raised, None, stopped, None, False, False, [], target) is None


PRIVATE_NAMES = [("SELECT COUNT(*) AS a FROM probe_query.orders", "TSQLT_QUERY.ORDERS"),
                 ("SELECT COUNT(*) AS a FROM probe_query.dbo.orders", "ORDERS")]


@pytest.fixture
def private(tmp_path, monkeypatch):
    schemas, ran = cte.Schemas(tsql_schema), {}

    def go(engine, main_sql, check_sql, db, returning=None):
        ran[engine] = (main_sql if isinstance(main_sql, str) else main_sql[-1], db)
        return _result("1"), None

    def run(text, mode="read", accept_golden=False, get=schemas.get):
        case = dict(CASE, id="query/stub", category="query", tsql=text, mode=mode, schema="fixture", ordered=False,
                    db={"mssql": "probe_query", "oracle": "PROBE_QUERY", "postgres": "probe_query"},
                    expect=dict(CASE["expect"], oracle={"warnings": []}))
        public = {target: tsql.translate(text, tsql.Context(target, mode, schemas.get(case, target, {}),
                                                            tsql.Options())) for target in cte.TARGETS}
        cte.corpus_digest.write({(case["id"], target): (cte.corpus_digest.digest(result), "unproved")
                                 for target, result in public.items()})
        context = SimpleNamespace(
            names=cte.Names("tsqlt"), schemas=SimpleNamespace(get=get), disabled=frozenset(), mutate=set(), skip={},
            counters={}, references={}, accept_golden=accept_golden, error_numbers=False, type_lane=False)
        return public, {target: found for target, *found in cte.run_case(tsql, case, context)}, ran

    monkeypatch.setattr(cte.corpus_digest, "PATH", tmp_path / "digest.json")
    monkeypatch.setattr(cte, "go", go)
    return run


@pytest.mark.parametrize("accept_golden", [False, True])
@pytest.mark.parametrize("text, table", PRIVATE_NAMES)
def test_a_run_on_private_databases_has_the_digest_of_the_corpus_names(private, text, table, accept_golden):
    public, found, ran = private(text, accept_golden=accept_golden)
    for target, (status, detail, record) in found.items():
        assert (status, detail, record["accept"]) == ("PASS", "", True), target
        assert record["translation"] == public[target].sql
        assert record["digest"] == cte.corpus_digest.digest(public[target])
    assert table in ran["oracle"][0] and "PROBE_QUERY" not in ran["oracle"][0]
    assert ran["mssql"] == (text.replace("probe_query", "tsqlt_query"), "tsqlt_query")


def test_a_refusal_with_the_private_names_is_a_fail(private):
    public, found, ran = private("UPDATE orders SET status = 'x' WHERE order_id = 1", "write", get=lambda *key: None)
    assert public["oracle"].ok and list(ran) == ["mssql"]
    assert {target: (status, detail[:11]) for target, (status, detail, _) in found.items() if target != "mssql"} \
        == dict.fromkeys(cte.TARGETS, ("FAIL", "refused R19"))


def test_a_case_that_oracle_commits_runs_after_the_other_cases_of_its_category():
    texts = [("dml", "write", "TRUNCATE TABLE m_source"), ("dml", "write", "UPDATE m_source SET qty = 1"),
             ("select", "read", "SELECT 'ALTER TABLE t' AS a"), ("dml", "write", "ALTER TABLE t_kv ADD a int NULL"),
             ("select", "read", "SELECT 1 AS a"), ("dml", "write", "SET NOCOUNT ON; DROP TABLE t_kv"),
             ("dml", "write", "DELETE FROM m_source")]
    cases = [{"id": n, "category": category, "mode": mode, "tsql": text}
             for n, (category, mode, text) in enumerate(texts)]
    assert [case["id"] for case in cte.run_order(cases)] == [2, 4, 1, 6, 0, 3, 5]


def test_a_wrong_reference_proves_no_digest(tmp_path):
    result = tsql.translate(CASE["tsql"], tsql.Context("postgres", "read", None, tsql.Options()))
    record = {"translation": result.sql, "warnings": [], "accept": False}
    lines = [{"id": name, "target": "postgres", "status": "PASS", "record": record} for name in ("a/wrong", "a/right")]
    lines.insert(0, {"id": "a/wrong", "target": "mssql", "status": "FAIL", "record": {}})
    path = tmp_path / "results.json"
    path.write_text(json.dumps({"results": lines}), encoding="utf-8")
    results = {(name, "postgres"): result for name in ("a/wrong", "a/right")}
    assert cte.corpus_digest.right_pairs(path, results) == {("a/right", "postgres")}


@pytest.mark.parametrize("number,name,oracle,postgres", [
    (289, "conversion", "ORA-01722: invalid number", "InvalidTextRepresentation: invalid input syntax"),
    (9837, "overflow", "ORA-01873: the leading precision of the interval is too small",
     "NumericValueOutOfRange: integer out of range")])
def test_the_range_errors_of_a_date_function_have_a_class(number, name, oracle, postgres):
    assert cte.error_classes("mssql", "Msg %d: a text" % number) == {name}
    assert name in cte.error_classes("oracle", oracle) and name in cte.error_classes("postgres", postgres)
