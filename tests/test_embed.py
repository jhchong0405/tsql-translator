"""The embedding surface ``tsql_translator.embed`` (docs/embedding.md)."""

import copy
import dataclasses
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import tsql_translator
from tsql_translator import Refused, embed, translate, tsql, tsql_base, tsql_schema

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / "tests" / "tsql_corpus" / "schema_fixture.json").read_text(encoding="utf-8"))["catalogues"]
NAMES = ["Context", "Options", "translate", "status", "write_problem", "problem", "VERSION", "PACKAGE_VERSION",
         "AVAILABLE", "Unavailable", "build_schema", "schema_signature", "TsqlSchema", "PROFILES", "enable_provenance"]
RESULT_FIELDS = ["ok", "sql", "keyword", "source_keyword", "rules", "warnings", "refusal", "returning", "schema_state",
                 "translator", "elapsed_ms", "schema_signature"]
W08_SESSION_UTC = ("The session runs in UTC, so GETDATE() and the other clock functions read the clock in UTC: the "
                   "times are UTC.")
CUSTOMER = "SELECT code FROM customers WHERE customer_id = 1"
PACKAGE_ROOT = str(Path(tsql_translator.__file__).resolve().parents[1])


def run(sql, target="postgres", mode="read", schema=None, **options):
    return embed.translate(sql, embed.Context(target, mode, schema, embed.Options(**options)))


def run_python(code, **variables):
    """Run ``code`` in a new interpreter that imports this same package (not another copy), with the environment
    ``variables`` added."""
    env = dict(os.environ, PYTHONPATH=PACKAGE_ROOT, **variables)
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300, env=env,
                          cwd=PACKAGE_ROOT)


def test_every_name_of_all_exists():
    assert sorted(embed.__all__) == sorted(NAMES) and len(set(embed.__all__)) == len(embed.__all__)
    assert [name for name in embed.__all__ if not hasattr(embed, name)] == []


def test_names_are_the_engine_objects():
    assert embed.translate is tsql.translate and embed.Context is tsql_base.Context
    assert embed.Options is tsql_base.Options and embed.Unavailable is tsql.Unavailable
    assert embed.status is tsql.status and embed.problem is tsql.problem and embed.write_problem is tsql.write_problem
    assert embed.build_schema is tsql_schema.build and embed.schema_signature is tsql_schema.signature
    assert embed.TsqlSchema is tsql_schema.TsqlSchema
    assert embed.AVAILABLE is True and embed.problem() is None and embed.VERSION == "1"
    assert embed.PROFILES == (None, "odoo") == tsql_translator.PROFILES


def test_package_version():
    declared = re.search(r'(?m)^version = "([^"]+)"$', (ROOT / "pyproject.toml").read_text(encoding="utf-8")).group(1)
    assert embed.PACKAGE_VERSION == tsql.PACKAGE_VERSION == tsql_translator.__version__ == declared == "0.2.0"


def test_result_fields_of_a_translation():
    document = FIXTURE["select"]["postgres"]
    result = run(CUSTOMER, schema=embed.build_schema(document))
    assert [f.name for f in dataclasses.fields(result)] == RESULT_FIELDS
    assert result.ok is True and isinstance(result.sql, str) and result.refusal is None and result.returning is None
    assert result.keyword == "SELECT" and result.source_keyword == "SELECT"
    assert isinstance(result.rules, list) and all(isinstance(rule, str) for rule in result.rules)
    assert isinstance(result.warnings, list)
    for note in result.warnings:
        assert [f.name for f in dataclasses.fields(note)] == ["id", "text", "rule"] and note.id.startswith("W")
    assert result.schema_state == "loaded" and result.schema_signature == embed.schema_signature(document)[:12]
    assert isinstance(result.elapsed_ms, int) and result.elapsed_ms >= 0


def test_result_returning_of_an_oracle_output():
    result = run("UPDATE orders SET status = 'X' OUTPUT inserted.order_id WHERE order_id = 1", "oracle", "write",
                 embed.build_schema(FIXTURE["dml"]["oracle"]))
    assert result.ok, result.refusal
    assert [column["name"] for column in result.returning] == ["ORDER_ID"]


def test_refusal_is_a_result_with_the_end_column():
    result = run("sp_help 'x'")
    assert result.ok is False and result.sql is None and result.keyword is None and result.returning is None
    assert [f.name for f in dataclasses.fields(result.refusal)] == ["id", "message", "line", "col"]
    assert (result.refusal.id, result.refusal.line, result.refusal.col) == ("R04", 1, 7)
    with pytest.raises(Refused) as info:
        translate("sp_help 'x'", "postgres")
    assert (info.value.code, info.value.line, info.value.column, info.value.length) == ("R04", 1, 1, 7)
    assert info.value.message == result.refusal.message


@pytest.mark.parametrize("sql", ["sp_help 'x'", "SELECT 1 AS a;\nsp_who 'x'",
                                 "SELECT name\nFROM customers\nWHERE PATINDEX(city, name) > 0"])
def test_refusal_col_is_the_last_column_of_the_token(sql):
    result = run(sql)
    with pytest.raises(Refused) as info:
        translate(sql, "postgres")
    refused = info.value
    assert not result.ok and result.refusal.id == refused.code and refused.length is not None
    assert result.refusal.line == refused.line
    assert result.refusal.col == refused.column + refused.length - 1


SAME_AS_PUBLIC = [
    ("select", "postgres", "read", CUSTOMER),
    ("select", "oracle", "read", CUSTOMER),
    ("dml", "postgres", "write", "UPDATE orders SET status = 'X' WHERE order_id = 1001"),
    ("dml", "oracle", "write", "UPDATE orders SET status = 'X' OUTPUT inserted.order_id WHERE order_id = 1"),
]


@pytest.mark.parametrize("category, target, mode, sql", SAME_AS_PUBLIC,
                         ids=["%s-%s-%s" % case[:3] for case in SAME_AS_PUBLIC])
def test_build_schema_gives_the_public_translation(category, target, mode, sql):
    document = FIXTURE[category][target]
    signature = embed.schema_signature(document)
    result = run(sql, target, mode, embed.build_schema(document, signature))
    public = translate(sql, target, schema=document, mode=mode)
    assert result.ok, result.refusal
    assert result.sql == public.sql and tuple(result.rules) == public.rules
    assert [(n.id, n.text, n.rule) for n in result.warnings] == [(n.code, n.text, n.rule) for n in public.warnings]
    assert result.schema_state == public.schema_state == "loaded"
    assert (tuple(dict(c) for c in result.returning) if result.returning else None) == public.returning
    assert result.schema_signature == signature[:12]


CHANGED_AFTER_BUILD = [("read", "SELECT order_no, status FROM orders WHERE order_id = 1"),
                       ("write", "UPDATE orders SET status = 'X' WHERE order_id = 1001")]


@pytest.mark.parametrize("mode, sql", CHANGED_AFTER_BUILD, ids=[case[0] for case in CHANGED_AFTER_BUILD])
def test_document_changed_after_the_build(mode, sql):
    """A program that changes its catalogue document in place after ``build_schema`` keeps the schema of the
    signature: the schema without the Odoo flags, which the first translation without the profile builds, reads the
    document of the build, not the changed one (here only the tables with Odoo flags stay in it)."""
    document = copy.deepcopy(FIXTURE["dml"]["postgres"])
    signature = embed.schema_signature(document)
    want = run(sql, "postgres", mode, embed.build_schema(copy.deepcopy(document), signature))
    schema = embed.build_schema(document, signature)
    document["tables"][:] = [table for table in document["tables"]
                             if table.get("model") or any(column.get("field") for column in table["columns"])]
    assert tsql_schema.has_odoo_flags(document) and "orders" not in [table["name"] for table in document["tables"]]
    got = run(sql, "postgres", mode, schema)
    assert want.ok and got.ok, (want.refusal, got.refusal)
    assert (got.sql, got.rules, got.schema_state, got.schema_signature) == (want.sql, want.rules, "loaded",
                                                                            signature[:12])
    assert [(n.id, n.text) for n in got.warnings] == [(n.id, n.text) for n in want.warnings]
    odoo = run(sql, "postgres", mode, schema, profile="odoo")
    assert odoo.ok and odoo.schema_state == "loaded", odoo.refusal


@pytest.mark.parametrize("target, other", [("postgres", "oracle"), ("oracle", "postgres")])
def test_schema_of_the_other_target_is_a_value_error(target, other):
    """A schema of the other target (built, or failed), or a catalogue document in place of a built schema, is a bad
    context: ``translate`` raises ValueError and does not translate with the names of the other target."""
    message = re.escape("ctx.schema is a %r schema, the target is %r" % (other, target))
    with pytest.raises(ValueError, match=message):
        run(CUSTOMER, target, "read", embed.build_schema(FIXTURE["select"][other]))
    with pytest.raises(ValueError, match=message):
        run(CUSTOMER, target, "read", embed.TsqlSchema(other, None, failed="ValueError: the catalogue"))
    with pytest.raises(ValueError, match=re.escape("ctx.schema is a None schema, the target is %r" % target)):
        run(CUSTOMER, target, "read", FIXTURE["select"][target])
    assert run(CUSTOMER, target, "read", embed.build_schema(FIXTURE["select"][target])).ok


@pytest.mark.parametrize("target", ["postgres", "oracle"])
def test_failed_schema(target):
    """A catalogue that the program could not build (``TsqlSchema(kind, None, failed=reason)``) gives schema_state
    "failed" and no signature; the translation has no column types, as without a schema: W19 for all tables in Read,
    the R19 of the public path without a schema in Write."""
    failed = embed.TsqlSchema(target, None, failed="ValueError: the catalogue")
    read = run(CUSTOMER, target, "read", failed)
    plain = run(CUSTOMER, target, "read")
    assert read.ok, read.refusal
    assert read.schema_state == "failed" and plain.schema_state == "missing" and read.schema_signature is None
    assert read.translator == "tsql-translator %s; sqlglot 30.23.0; schema -" % embed.PACKAGE_VERSION
    assert {n.id: n.text for n in read.warnings}["W19"] == tsql_base.WARNINGS["W19"].format(tables="all tables")
    assert (read.sql, read.rules) == (plain.sql, plain.rules)
    write = run("UPDATE orders SET status = 'X' WHERE order_id = 1001", target, "write", failed)
    with pytest.raises(Refused) as info:
        translate("UPDATE orders SET status = 'X' WHERE order_id = 1001", target, mode="write")
    assert not write.ok and write.schema_state == "failed" and write.refusal.id == info.value.code == "R19"
    assert write.refusal.message == info.value.message == tsql_base.REFUSALS["R19"]


CLOCK_CASES = [("dates", "read", "SELECT CAST(GETDATE() AS DATE) AS d FROM calendar WHERE day_offset = 0"),
               ("dml", "write", "INSERT INTO t_def (a, c) VALUES (7, GETDATE())")]


@pytest.mark.parametrize("category, mode, sql", CLOCK_CASES, ids=[c[0] for c in CLOCK_CASES])
def test_session_utc_changes_only_the_w08_text(category, mode, sql):
    schema = embed.build_schema(FIXTURE[category]["postgres"])
    plain = run(sql, "postgres", mode, schema)
    utc = run(sql, "postgres", mode, schema, session_utc=True)
    assert plain.ok and utc.ok, (plain.refusal, utc.refusal)
    assert (utc.sql, utc.keyword, utc.rules, utc.schema_state) == (plain.sql, plain.keyword, plain.rules,
                                                                   plain.schema_state)
    plain_notes = {n.id: (n.text, n.rule) for n in plain.warnings}
    utc_notes = {n.id: (n.text, n.rule) for n in utc.warnings}
    assert plain_notes["W08"] == (tsql_base.WARNING_VARIANTS["W08_postgres"], "D01")
    assert utc_notes["W08"] == (W08_SESSION_UTC, "D01") == (tsql_base.WARNING_VARIANTS["W08_session_utc"], "D01")
    assert list(plain_notes) == list(utc_notes)
    assert {k: v for k, v in plain_notes.items() if k != "W08"} == {k: v for k, v in utc_notes.items() if k != "W08"}
    oracle = embed.build_schema(FIXTURE[category]["oracle"])
    before, after = run(sql, "oracle", mode, oracle), run(sql, "oracle", mode, oracle, session_utc=True)
    assert before.ok and after.ok, (before.refusal, after.refusal)
    assert before.sql == after.sql and [(n.id, n.text, n.rule) for n in before.warnings] \
        == [(n.id, n.text, n.rule) for n in after.warnings]
    assert {n.id: n.text for n in after.warnings}["W08"] == tsql_base.WARNINGS["W08"]


def test_session_utc_is_off_by_default():
    assert embed.Options().session_utc is False
    assert [f.name for f in dataclasses.fields(embed.Options)][-1] == "session_utc"


def test_translator_text_names_the_package_version():
    document = FIXTURE["select"]["postgres"]
    with_schema = run(CUSTOMER, schema=embed.build_schema(document))
    assert with_schema.translator == "tsql-translator %s; sqlglot 30.23.0; schema %s" % (
        embed.PACKAGE_VERSION, embed.schema_signature(document)[:12])
    without = run("SELECT 1 AS a")
    assert without.translator == "tsql-translator %s; sqlglot 30.23.0; schema -" % embed.PACKAGE_VERSION
    assert run("sp_help 'x'").translator == without.translator
    assert embed.status() == {"available": True, "problem": None, "sqlglot": "30.23.0",
                              "translator": "tsql-translator %s; sqlglot 30.23.0" % embed.PACKAGE_VERSION}


PROVENANCE_PROBE = """
import json
from sqlglot import exp
before = exp.Expression.__dict__["type"]
from tsql_translator import embed, tsql_owner
first = tsql_owner._INSTRUMENTED
earlier = embed.translate("SELECT CAST('7' AS int) AS w", embed.Context("oracle", "read")).ok
embed.enable_provenance()
embed.enable_provenance()
later = [embed.translate(sql, embed.Context(target, "read")).ok for target in ("oracle", "postgres")
         for sql in ("SELECT CAST('7' AS int) AS w", "SELECT CONVERT(varchar(10), GETDATE(), 120) AS d")]
print(json.dumps({"first": first, "open": tsql_owner._INSTRUMENTED, "ok": [earlier] + later,
                  "replaced": exp.Expression.__dict__["type"] is not before}))
"""


@pytest.mark.parametrize("variable, first", [("0", 0), ("1", 1)])
def test_enable_provenance_twice(variable, first):
    """``enable_provenance()`` opens the one process scope of ``TSQL_TRANSLATOR_PROVENANCE=1``: two calls, also after
    the environment switch, leave one open use, and translations (a CAST, a date conversion) run with it, also after
    a translation that ran before the call."""
    done = run_python(PROVENANCE_PROBE, TSQL_TRANSLATOR_PROVENANCE=variable)
    assert done.returncode == 0, done.stderr[-800:]
    assert json.loads(done.stdout) == {"first": first, "open": 1, "ok": [True] * 5, "replaced": True}


EXIT_PROBE = """
from tsql_translator import embed
if %(call)r:
    embed.enable_provenance()
assert embed.translate("SELECT CAST('7' AS int) AS w", embed.Context("postgres", "read")).ok
"""


@pytest.mark.parametrize("call, variable", [(True, "0"), (False, "1"), (True, "1")])
def test_provenance_process_exits_clean(call, variable):
    """A process that turns the provenance on (``enable_provenance()`` or ``TSQL_TRANSLATOR_PROVENANCE=1``) and
    translates once ends with exit code 0 and writes nothing to stderr: the end of the interpreter runs no code of
    the package."""
    done = run_python(EXIT_PROBE % {"call": call}, TSQL_TRANSLATOR_PROVENANCE=variable)
    assert (done.returncode, done.stderr) == (0, "")


OFF_PROBE = """
import json
import sys
if %(missing)r:
    sys.modules["sqlglot"] = None
else:
    import sqlglot
    sqlglot.__version__ = "0.0.0"
from tsql_translator import embed
calls = {"translate": lambda: embed.translate("SELECT 1 AS a", None),
         "Context": lambda: embed.Context("postgres", "read"), "Options": lambda: embed.Options(),
         "build_schema": lambda: embed.build_schema({"kind": "postgres", "tables": []}),
         "schema_signature": lambda: embed.schema_signature({}),
         "TsqlSchema": lambda: embed.TsqlSchema("postgres", None, failed="x"),
         "enable_provenance": embed.enable_provenance}
raised = {}
for name, call in calls.items():
    try:
        call()
    except embed.Unavailable as exc:
        raised[name] = str(exc)
print(json.dumps({"available": embed.AVAILABLE, "status": embed.status()["available"], "problem": embed.problem(),
                  "missing": [name for name in embed.__all__ if not hasattr(embed, name)], "raised": raised}))
"""


@pytest.mark.parametrize("missing, problem", [
    (False, "sqlglot 0.0.0 is installed: the translator needs sqlglot 30.23.0"),
    (True, "sqlglot is not installed: the translator needs sqlglot 30.23.0")], ids=["other version", "missing"])
def test_import_without_the_right_sqlglot(missing, problem):
    done = run_python(OFF_PROBE % {"missing": missing})
    assert done.returncode == 0, done.stderr[-800:]
    out = json.loads(done.stdout)
    assert out["available"] is False and out["status"] is False and out["missing"] == []
    assert out["problem"] == problem
    assert out["raised"] == {name: out["problem"] for name in ("translate", "Context", "Options", "build_schema",
                                                               "schema_signature", "TsqlSchema", "enable_provenance")}


BROKEN_PROBE = """
import json
import sys
sys.path.insert(0, %(fake)r)
from tsql_translator import embed, tsql
try:
    embed.Context("postgres", "read")
    raised = None
except embed.Unavailable as exc:
    raised = str(exc)
print(json.dumps({"available": embed.AVAILABLE, "problem": embed.problem(), "status": embed.status()["problem"],
                  "sqlglot": embed.status()["sqlglot"], "raised": raised}))
"""


@pytest.mark.parametrize("init, error", [
    ("raise ImportError('a part of sqlglot is missing')", "ImportError: a part of sqlglot is missing"),
    ("import tsql_translator_absent_dependency",
     "ModuleNotFoundError: No module named 'tsql_translator_absent_dependency'")], ids=["ImportError", "dependency"])
def test_sqlglot_that_does_not_load(tmp_path, init, error):
    """A sqlglot package that is installed but whose import raises (an ImportError of its own, or a module that it
    imports is missing) is not "not installed": the problem names the error class and text."""
    (tmp_path / "sqlglot").mkdir()
    (tmp_path / "sqlglot" / "__init__.py").write_text('__version__ = "30.23.0"\n%s\n' % init, encoding="utf-8")
    done = run_python(BROKEN_PROBE % {"fake": str(tmp_path)})
    assert done.returncode == 0, done.stderr[-800:]
    problem = "sqlglot does not load (%s): the translator needs sqlglot 30.23.0" % error
    assert json.loads(done.stdout) == {"available": False, "problem": problem, "status": problem, "sqlglot": None,
                                       "raised": problem}
