"""The public API and the command line."""

import doctest
import json
import subprocess
import sys
from pathlib import Path

import pytest

import tsql_translator
from tsql_translator import Note, Refused, Translation, translate

HERE = Path(__file__).resolve().parent
FIXTURE = json.loads((HERE / "tsql_corpus" / "schema_fixture.json").read_text(encoding="utf-8"))["catalogues"]


def test_version():
    assert tsql_translator.__version__ == "0.2.0"


def test_docstring_examples():
    result = doctest.testmod(tsql_translator, verbose=False)
    assert result.failed == 0 and result.attempted >= 5


def test_postgres():
    result = translate("SELECT TOP 3 name FROM orders ORDER BY id", "postgres")
    assert isinstance(result, Translation)
    assert result.sql == "SELECT\n  name\nFROM orders\nORDER BY\n  id NULLS FIRST\nLIMIT 3"
    assert result.target == "postgres" and result.mode == "read"
    assert [n.code for n in result.warnings] == ["W19"] and isinstance(result.warnings[0], Note)
    assert result.schema_state == "missing"


def test_oracle():
    result = translate("SELECT ISNULL(NULL, 'x') AS v", "oracle")
    assert result.sql == "SELECT\n  COALESCE(NULL, 'x') AS \"v\"\nFROM DUAL"


def test_refusal_position():
    with pytest.raises(Refused) as info:
        translate("SELECT 1 AS a;\nEXEC sp_who", "postgres")
    refusal = info.value
    assert (refusal.code, refusal.line, refusal.column, refusal.length) == ("R04", 2, 6, 6)
    assert "stored procedure" in refusal.message and str(refusal).startswith("R04 at line 2, column 6: ")


def test_refusal_without_position():
    with pytest.raises(Refused) as info:
        translate("   ", "oracle")
    assert info.value.code == "R25" and info.value.line is None


def test_schema_types_and_write():
    schema = FIXTURE["dml"]["postgres"]
    result = translate("UPDATE orders SET status = 'X' WHERE order_id = 1001", "postgres", schema=schema,
                       mode="write")
    assert result.schema_state == "loaded" and result.sql.startswith("UPDATE orders")
    with pytest.raises(Refused) as info:
        translate("UPDATE orders SET status = 'X' WHERE order_id = 1001", "postgres", mode="write")
    assert info.value.code == "R19"


def test_schema_kind_must_match_target():
    with pytest.raises(ValueError):
        translate("SELECT 1 AS a", "oracle", schema=FIXTURE["dml"]["postgres"])


@pytest.mark.parametrize("kwargs", [{"target": "mysql"}, {"target": "postgres", "mode": "delete"},
                                    {"target": "postgres", "profile": "django"}])
def test_bad_arguments(kwargs):
    with pytest.raises(ValueError):
        translate("SELECT 1 AS a", **kwargs)


ODOO_SCHEMA = {"kind": "postgres", "database": "app", "tables": [
    {"name": "product_template", "kind": "table", "model": "product.template",
     "keys": [{"type": "P", "columns": ["id"]}],
     "columns": [{"name": "id", "type": "integer", "not_null": True},
                 {"name": "name", "type": "jsonb", "not_null": True,
                  "field": {"ttype": "char", "translate": True, "company_dependent": False}}]}]}


def test_odoo_profile_is_off_by_default():
    plain = translate("SELECT name FROM product_template WHERE id = 1", "postgres", schema=ODOO_SCHEMA)
    assert "->>" not in plain.sql and not any(n.code == "W13" for n in plain.warnings)
    odoo = translate("SELECT name FROM product_template WHERE id = 1", "postgres", schema=ODOO_SCHEMA,
                     profile="odoo")
    assert "name ->> 'en_US'" in odoo.sql and any(n.code == "W13" for n in odoo.warnings)
    with pytest.raises(Refused) as info:
        translate("UPDATE product_template SET name = 'x' WHERE id = 1", "postgres", schema=ODOO_SCHEMA,
                  mode="write")
    assert info.value.code == "R46" and "Odoo" not in info.value.message


def run_cli(*args, stdin=""):
    return subprocess.run([sys.executable, "-m", "tsql_translator", *args], input=stdin, capture_output=True,
                          text=True, timeout=120)


def test_cli_translation():
    done = run_cli("--to", "postgres", stdin="SELECT TOP 3 name FROM orders ORDER BY id")
    assert done.returncode == 0 and done.stdout.strip().endswith("LIMIT 3") and "W19" in done.stderr


def test_cli_refusal():
    done = run_cli("--to", "oracle", stdin="EXEC sp_who")
    assert done.returncode == 2 and done.stdout == ""
    assert done.stderr.startswith("refused R04 at line 1, column 6:") and "^^^^^^" in done.stderr


def test_cli_schema_file(tmp_path):
    path = tmp_path / "schema.json"
    path.write_text(json.dumps(FIXTURE["select"]["oracle"]), encoding="utf-8")
    done = run_cli("--to", "oracle", "--schema", str(path), stdin="SELECT TOP 1 name FROM customers ORDER BY 1")
    assert done.returncode == 0 and "FETCH FIRST 1 ROWS ONLY" in done.stdout


def test_cli_bad_argument():
    done = run_cli("--to", "mysql", stdin="SELECT 1")
    assert done.returncode == 1


# -- a program that embeds the translator ---------------------------------------------------------------------------

PACKAGE_ROOT = str(Path(tsql_translator.__file__).resolve().parents[1])


def run_python(code, stdin="", **variables):
    """Run ``code`` in a new interpreter that imports this same package (not another copy), with the environment
    ``variables`` added."""
    import os

    env = dict(os.environ, PYTHONPATH=PACKAGE_ROOT, **variables)
    return subprocess.run([sys.executable, "-c", code], input=stdin, capture_output=True, text=True, timeout=300,
                          env=env, cwd=PACKAGE_ROOT)


def test_other_sqlglot_version_raises_unavailable():
    code = """
import sqlglot
sqlglot.__version__ = "0.0.0"
import tsql_translator
from tsql_translator import tsql
try:
    tsql_translator.translate("SELECT 1 AS a", "postgres")
except tsql.Unavailable as exc:
    print("UNAVAILABLE", exc)
"""
    done = run_python(code)
    assert done.returncode == 0, done.stderr[-800:]
    assert done.stdout.startswith("UNAVAILABLE sqlglot 0.0.0 is installed: the translator needs sqlglot 30.23.0")


def test_other_sqlglot_version_cli_exit_1():
    code = """
import sys
import sqlglot
sqlglot.__version__ = "0.0.0"
from tsql_translator.__main__ import main
sys.exit(main(["--to", "postgres"]))
"""
    done = run_python(code, stdin="SELECT 1 AS a")
    assert done.returncode == 1 and done.stdout == "", done.stderr[-800:]
    assert done.stderr.startswith("error: sqlglot 0.0.0 is installed") and "Traceback" not in done.stderr


BAD_SCHEMAS = [
    ({"tables": [{"name": "t", "columns": [{}]}]}, "postgres", "tables[0].columns[0]"),
    ({"tables": "orders"}, "postgres", "tables"),
    ({"tables": [["t"]]}, "postgres", "tables[0]"),
    ({"tables": [{"columns": [{"name": "a", "type": "integer"}]}]}, "postgres", "tables[0]"),
    ({"tables": [{"name": "t", "columns": [{"name": "a", "type": 5}]}]}, "postgres", "tables[0].columns[0].type"),
    ({"tables": [{"name": "t", "columns": {"name": "a"}}]}, "postgres", "tables[0].columns"),
    ({"tables": [{"name": "t", "keys": [{"type": "P", "columns": "id"}], "columns": [{"name": "id"}]}]}, "postgres",
     "tables[0].keys[0].columns"),
    ({"kind": "oracle", "objects": [{"owner": "APP", "name": "T", "columns": [{"data_type": "NUMBER"}]}]}, "oracle",
     "objects[0].columns[0]"),
    ({"kind": "oracle", "objects": [{"owner": "APP", "name": "T", "columns": [None]}]}, "oracle",
     "objects[0].columns[0]"),
    ({"kind": "oracle", "objects": [{"name": "T", "columns": []}]}, "oracle", "objects[0]"),
    ({"kind": "oracle", "objects": [], "synonyms": [{"name": "S"}]}, "oracle", "synonyms[0]"),
    ({"kind": "oracle", "objects": [], "links": ["REMOTE"]}, "oracle", "links"),
    ({"tables": [], "sequences": ["dbo.s"]}, "postgres", "sequences"),
]


@pytest.mark.parametrize("document, target, part", BAD_SCHEMAS, ids=[b[2] for b in BAD_SCHEMAS])
def test_bad_schema_is_value_error(document, target, part):
    with pytest.raises(ValueError) as info:
        translate("SELECT 1 AS a", target, schema=document)
    assert str(info.value).startswith("schema: %s" % part), str(info.value)


def test_cli_bad_schema(tmp_path):
    path = tmp_path / "schema.json"
    path.write_text(json.dumps({"tables": [{"name": "t", "columns": [{}]}]}), encoding="utf-8")
    done = run_cli("--to", "postgres", "--schema", str(path), stdin="SELECT 1 AS a")
    assert done.returncode == 1 and done.stdout == ""
    assert done.stderr.startswith("error: schema: tables[0].columns[0]") and "Traceback" not in done.stderr


def test_good_schemas_still_load():
    for docs in FIXTURE.values():
        for target, document in docs.items():
            translate("SELECT 1 AS a", target, schema=document)
    for name in ("schema_oracle_subset.json", "schema_pg_subset.json"):
        document = json.loads((HERE / "tsql_corpus" / name).read_text(encoding="utf-8"))
        translate("SELECT 1 AS a", document["kind"], schema=document)


W27_STATEMENT = "SELECT JSON_VALUE(note, '$.a[') AS v FROM customers"

LOGGING_PROBE = """
import json, logging, sys, threading
seen = []
class Keep(logging.Handler):
    def emit(self, record):
        seen.append((record.name, record.getMessage()))
logging.getLogger().addHandler(Keep())
logger = logging.getLogger("sqlglot")
def state():
    return [logger.propagate, logger.level, [type(h).__name__ for h in logger.handlers], len(logger.filters),
            logger.disabled]
before = state()
from tsql_translator import translate
codes = [n.code for n in translate(%(sql)r, "postgres").warnings]
after = state()
logger.warning("outside a translation")
out = {"before": before, "after": after, "codes": codes, "seen": seen}
if %(threads)r:
    results, stop = [], threading.Event()
    def work():
        for _ in range(40):
            results.append("W27" in [n.code for n in translate(%(sql)r, "postgres").warnings])
    def noise():
        while not stop.is_set():
            logger.warning("noise")
    workers = [threading.Thread(target=work) for _ in range(3)]
    other = threading.Thread(target=noise)
    other.start()
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    stop.set()
    other.join()
    out["threads"] = [len(results), all(results)]
    out["noise_lost"] = sum(1 for name, text in seen if text == "noise") == 0
    out["after_threads"] = state()
print(json.dumps(out))
"""


def test_logging_of_the_caller_is_kept():
    done = run_python(LOGGING_PROBE % {"sql": W27_STATEMENT, "threads": False})
    assert done.returncode == 0, done.stderr[-800:]
    out = json.loads(done.stdout)
    assert "W27" in out["codes"]
    assert out["after"] == out["before"] == [True, 0, [], 0, False]
    assert out["seen"] == [["sqlglot", "outside a translation"]]


def test_logging_capture_is_thread_safe():
    done = run_python(LOGGING_PROBE % {"sql": W27_STATEMENT, "threads": True})
    assert done.returncode == 0, done.stderr[-800:]
    out = json.loads(done.stdout)
    assert out["threads"] == [120, True]
    assert out["noise_lost"] is False
    assert out["after_threads"] == out["before"]
    assert not any(text.startswith("Invalid JSON path") for _, text in out["seen"])


SHARED_CLASSES_PROBE = """
import json, logging, sys
import sqlglot
from sqlglot import exp, generator, parser, schema, tokens
from sqlglot.dialects.dialect import Dialect
from sqlglot.dialects.oracle import Oracle
from sqlglot.dialects.postgres import Postgres
from sqlglot.dialects.tsql import TSQL
from sqlglot.optimizer import annotate_types, qualify

# SQLGlot's own lazy state first: the same work without the translator
for target in ("tsql", "oracle", "postgres"):
    sqlglot.transpile("SELECT TOP 1 CAST(a AS int) AS x FROM t WHERE b LIKE 'x%' ORDER BY 1", read="tsql", write=target)
tree = qualify.qualify(sqlglot.parse_one("SELECT a + 1 AS b FROM t", read="tsql"), schema={"t": {"a": "int"}})
annotate_types.annotate_types(tree).transform(lambda node: node)

def classes():
    found = {Dialect, type(Dialect), tokens.Tokenizer, parser.Parser, generator.Generator, schema.MappingSchema}
    for name, module in list(sys.modules.items()):
        if name == "sqlglot.expressions" or name.startswith("sqlglot.expressions."):
            found.update(v for v in vars(module).values() if isinstance(v, type) and v.__module__.startswith("sqlglot"))
    for dialect in (TSQL, Oracle, Postgres):
        found.update({dialect, dialect.Tokenizer, dialect.Parser, dialect.Generator})
    return found

def contents(value):
    if isinstance(value, dict):
        return sorted((repr(key), id(item)) for key, item in value.items())
    if isinstance(value, (list, tuple, set, frozenset)):
        return sorted(id(item) for item in value)
    return None

def snapshot():
    return {"%s.%s" % (cls.__module__, cls.__qualname__): {key: (id(value), contents(value))
                                                           for key, value in vars(cls).items()} for cls in classes()}

logger = logging.getLogger("sqlglot")

def logger_state():
    return [logger.level, [id(f) for f in logger.filters], [id(h) for h in logger.handlers], logger.propagate,
            logger.disabled, sorted(key for key in vars(logger) if key != "_cache")]

def changes(before, after):
    out = []
    for cls in sorted(set(before) | set(after)):
        for key in sorted(set(before.get(cls, {})) | set(after.get(cls, {}))):
            if before.get(cls, {}).get(key) != after.get(cls, {}).get(key):
                out.append("%s.%s" % (cls, key))
    return out

before, log_before = snapshot(), logger_state()
import tsql_translator
from tsql_translator import Refused, translate, tsql, tsql_expr
imported = changes(before, snapshot())
outcomes = []
for target in ("oracle", "postgres"):
    outcomes.append(translate("SELECT CAST('7' AS int) AS w, CONVERT(varchar(10), GETDATE(), 120) AS d",
                              target).sql is not None)
    try:
        translate("EXEC sp_who", target)
    except Refused as refusal:
        outcomes.append(refusal.code)
    original = tsql_expr.final_cast_check
    def broken(root, rc):
        raise KeyError("an internal error")
    tsql_expr.final_cast_check = broken
    logging.disable(logging.CRITICAL)
    try:
        translate("SELECT 1 AS a", target)
    except Refused as refusal:
        outcomes.append(refusal.code + (" internal" if "internal error" in refusal.message else ""))
    finally:
        tsql_expr.final_cast_check = original
        logging.disable(logging.NOTSET)
translated = changes(before, snapshot())
tree = sqlglot.parse_one("SELECT CAST(1 AS INT)")
marks = sorted({key for node in tree.walk() for key in (node._meta or {}) if key.startswith("tsql")})
print(json.dumps({"classes": len(before), "imported": imported, "translated": translated, "outcomes": outcomes,
                  "logger": logger_state() == log_before, "marks": marks}), flush=True)
sqlglot_walk = exp.Expression.__dict__["walk"]
from tsql_translator import tsql_base, tsql_owner
with tsql_owner.instrumented(), tsql_base.walks():
    during = [changes(before, snapshot()) != [], exp.Expression.__dict__["walk"] is not sqlglot_walk]
    translate("SELECT CAST('7' AS int) AS w", "oracle")
print(json.dumps({"during": during, "restored": changes(before, snapshot())}))
"""


def test_shared_sqlglot_classes_stay_unchanged():
    """A new interpreter records every attribute of every class of ``sqlglot.expressions`` and of the tokenizer,
    parser and generator classes of the dialects that the translator uses (the object, and the items of a dict, list
    or set). Importing the package and translations that end in a result, a refusal and an internal error change
    none of them, nor the ``sqlglot`` logger; a later parse has no mark of the translator. The checks' switches
    (``instrumented``, ``walks``) change them only while they are open."""
    done = run_python(SHARED_CLASSES_PROBE)
    lines = done.stdout.splitlines()
    assert done.returncode == 0 and len(lines) == 2, (done.stdout, done.stderr[-1500:])
    first = json.loads(lines[0])
    assert first["classes"] > 1000, first
    assert first == {"classes": first["classes"], "imported": [], "translated": [], "logger": True, "marks": [],
                     "outcomes": [True, "R04", "R25 internal", True, "R04", "R25 internal"]}
    assert json.loads(lines[1]) == {"during": [True, True], "restored": []}


def test_provenance_switch_of_the_environment():
    """TSQL_TRANSLATOR_PROVENANCE=1 turns the provenance on for the whole process (the checks can use it instead of
    tsql_owner.instrumented()); without it the import changes no SQLGlot class."""
    code = """
import json
from sqlglot import exp
before = exp.Expression.__dict__["type"]
from tsql_translator import translate, tsql_owner
translate("SELECT CAST('7' AS int) AS w", "oracle")
print(json.dumps({"open": tsql_owner._INSTRUMENTED, "replaced": exp.Expression.__dict__["type"] is not before}))
"""
    on = run_python(code, TSQL_TRANSLATOR_PROVENANCE="1")
    assert on.returncode == 0 and json.loads(on.stdout) == {"open": 1, "replaced": True}, (on.stdout, on.stderr[-800:])
    off = run_python(code, TSQL_TRANSLATOR_PROVENANCE="0")
    assert off.returncode == 0 and json.loads(off.stdout) == {"open": 0, "replaced": False}, off.stderr[-800:]


CLI_OPTIONS = [
    (["--nchar-keep"], {"nchar_keep": True}, "oracle", "SELECT name FROM customers WHERE name = N'x'"),
    (["--charset", "WE8MSWIN1252"], {"charset": "WE8MSWIN1252"}, "oracle",
     "SELECT name FROM customers WHERE name = N'Tahun Baru 元旦'"),
    (["--icu-collations", ""], {"icu_collations": ()}, "postgres",
     "SELECT customer_id FROM customers ORDER BY name"),
    (["--icu-collations", "en-US-x-icu"], {"icu_collations": ("en-US-x-icu",)}, "postgres",
     "SELECT customer_id FROM customers ORDER BY name"),
    (["--profile", "odoo", "--lang", "ms_MY"], {"profile": "odoo", "lang": "ms_MY"}, "postgres",
     "SELECT name FROM product_template WHERE id = 1"),
    (["--profile", "odoo", "--company", "3"], {"profile": "odoo", "company": 3}, "postgres",
     "SELECT list_price FROM product_template WHERE id = 1"),
]
ODOO_COMPANY_SCHEMA = {"kind": "postgres", "database": "app", "tables": [
    dict(ODOO_SCHEMA["tables"][0], columns=ODOO_SCHEMA["tables"][0]["columns"] + [
        {"name": "list_price", "type": "jsonb", "field": {"ttype": "float", "company_dependent": True}}])]}


@pytest.mark.parametrize("args, kwargs, target, sql", CLI_OPTIONS, ids=[" ".join(c[0]) for c in CLI_OPTIONS])
def test_cli_options_match_the_api(tmp_path, args, kwargs, target, sql):
    schema = ODOO_COMPANY_SCHEMA if kwargs.get("profile") else FIXTURE["select"][target]
    path = tmp_path / "schema.json"
    path.write_text(json.dumps(schema), encoding="utf-8")
    api = translate(sql, target, schema=schema, **kwargs)
    done = run_cli("--to", target, "--schema", str(path), *args, stdin=sql)
    assert done.returncode == 0, done.stderr
    assert done.stdout == api.sql + "\n"
    assert done.stderr == "".join("warning %s: %s\n" % (n.code, n.text) for n in api.warnings)


def test_cli_options_change_the_translation():
    """Each option of CLI_OPTIONS changes the translation or its warnings (so the test above proves the wiring)."""
    for args, kwargs, target, sql in CLI_OPTIONS:
        schema = ODOO_COMPANY_SCHEMA if kwargs.get("profile") else FIXTURE["select"][target]
        base = dict(profile=kwargs["profile"]) if "profile" in kwargs else {}
        plain = translate(sql, target, schema=schema, **base)
        given = translate(sql, target, schema=schema, **kwargs)
        assert (plain.sql, plain.warnings) != (given.sql, given.warnings), args


def test_logging_level_of_the_caller_is_kept():
    code = """
import json, logging
seen = []
class Keep(logging.Handler):
    def emit(self, record):
        seen.append(record.getMessage())
logging.getLogger().addHandler(Keep())
logger = logging.getLogger("sqlglot")
logger.setLevel(logging.ERROR)
from tsql_translator import translate
codes = [n.code for n in translate(%r, "postgres").warnings]
logger.warning("dropped by the level of the caller")
logger.error("kept")
print(json.dumps({"codes": codes, "level": logger.level, "seen": seen, "filters": len(logger.filters)}))
""" % W27_STATEMENT
    done = run_python(code)
    assert done.returncode == 0, done.stderr[-800:]
    out = json.loads(done.stdout)
    assert "W27" in out["codes"] and out["level"] == 40 and out["seen"] == ["kept"] and out["filters"] == 0


# -- Oracle output ------------------------------------------------------------------------------------------------

DROP_BLOCK = ("BEGIN\n  EXECUTE IMMEDIATE '%s';\nEXCEPTION\n  WHEN OTHERS THEN\n    IF SQLCODE != -942 THEN\n"
              "      RAISE;\n    END IF;\nEND;")


def test_oracle_drop_if_exists_is_driver_ready():
    """The PL/SQL block ends with END; and has no SQL*Plus "/" line: a driver (python-oracledb) runs it as it is."""
    result = translate("DROP TABLE IF EXISTS t_new3", "oracle", schema=FIXTURE["dml"]["oracle"], mode="write")
    assert result.sql == DROP_BLOCK % "DROP TABLE t_new3"


@pytest.mark.parametrize("tsql, inner", [
    ("DROP TABLE IF EXISTS [a  b]", 'DROP TABLE "a  b"'),
    ("DROP VIEW IF EXISTS [v \t x]", 'DROP VIEW "v \t x"'),
    ("DROP TABLE IF EXISTS [it's  x]", 'DROP TABLE "it\'\'s  x"'),
    ("DROP TABLE IF EXISTS [a\n  b]", 'DROP TABLE "a\n  b"'),
])
def test_oracle_drop_keeps_quoted_names(tsql, inner):
    """No whitespace change inside a quoted name: another name could drop another table."""
    import re

    result = translate(tsql, "oracle", schema=FIXTURE["dml"]["oracle"], mode="write")
    found = re.search(r"EXECUTE IMMEDIATE '(.*)';\nEXCEPTION", result.sql, re.S)
    assert found and found.group(1) == inner, result.sql
