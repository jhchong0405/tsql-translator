"""The docs agree with the code: every example statement of the documents gives the result that its row names, the
catalogue examples of docs/schema.md build and translate with the types that the text promises, the two README files say
the same, and docs/known-differences.md names every class of the corpus expectations and no other."""

import copy
import json
import os
import re
import shutil
import subprocess
import sys
from collections import namedtuple
from pathlib import Path

import pytest

from tsql_translator import TARGETS, Refused, translate, tsql_batch, tsql_schema

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
CORPUS = ROOT / "tests" / "tsql_corpus"
FIRST_WORDS = "SELECT|WITH|DECLARE|SET|USE|INSERT|UPDATE|DELETE|MERGE|CREATE|ALTER|DROP|TRUNCATE"
STATEMENT = re.compile(r"`((?:%s)\b[^`]*)`(?: \(([a-z, ]+)\))?" % FIRST_WORDS)
OPTION = re.compile(r"with `(\w+)=\"([^\"]+)\"`")
CODE = re.compile(r"\b([RW]\d\d)\b(?: \((postgres|oracle)\))?")
LONG_TEXT = ("..4,001 characters..", "x" * 4001)

Example = namedtuple("Example", "sql mode targets options")
READMES = {"README.md": ("One statement, and what may come with it", "Option", "Read", "Write"),
           "README.zh-CN.md": ("一条语句，以及可以和它一起出现的内容", "选项", "读模式", "写模式")}


def text_of(name):
    return (ROOT / name).read_text(encoding="utf-8")


def section(text, title):
    start = re.search(r"^#+ %s\n" % re.escape(title), text, re.M)
    level = len(start.group().split(" ", 1)[0])
    end = re.search(r"^#{1,%d} " % level, text[start.end():], re.M)
    return text[start.end():start.end() + end.start()] if end else text[start.end():]


def tables(text):
    out, lines = [], text.split("\n")
    for at, line in enumerate(lines):
        if re.fullmatch(r"\|(---\|)+", line):
            titles, rows = cells(lines[at - 1]), []
            for row in lines[at + 1:]:
                if not row.startswith("|"):
                    break
                rows.append(dict(zip(titles, cells(row), strict=True)))
            out.append(rows)
    return out


def cells(line):
    return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", line)[1:-1]]


def statements(cell):
    out = []
    for sql, labels in STATEMENT.findall(cell):
        labels = [label.strip() for label in labels.split(",") if label.strip()]
        targets = tuple(target for target in TARGETS if target in labels) or TARGETS
        out.append(Example(sql.replace(*LONG_TEXT), "write" if "write" in labels else "read", targets,
                           dict(OPTION.findall(cell))))
    return out


def shown_codes(cell, target):
    return {code for code, only in CODE.findall(cell) if only in ("", target)}


def codes(cell):
    out = {}
    for code, target in CODE.findall(cell):
        out.update({name: code for name in ([target] if target else TARGETS)})
    return out


def _table(owner, name, columns, db):
    return {"db": db, "owner": owner, "name": name, "type": "TABLE", "keys": [], "columns": columns}


def catalogues():
    path = CORPUS / "schema_fixture.json"
    out = copy.deepcopy(json.loads(path.read_text(encoding="utf-8"))["catalogues"]["dml"])
    oracle, home = out["oracle"], out["oracle"]["home"]
    oracle["links"] = {"ARCHIVE": "ARCHIVE"}
    number = {"data_type": "NUMBER", "precision": 9, "scale": 0}
    price = {"data_type": "NUMBER", "precision": 12, "scale": 2}
    oracle["objects"] += [
        _table(home, "TOKENS", [{"name": "TOKEN_ID", "data_type": "RAW", "length": 16, "tsql_type": "uniqueidentifier"},
                                {"name": "NOTE", "data_type": "VARCHAR2", "length": 40}], home),
        _table(home, "SCANS", [{"name": "HASH_A", "data_type": "RAW", "length": 8},
                               {"name": "HASH_B", "data_type": "RAW", "length": 8}], home),
        _table(home, "PRICES", [{"name": "PRICE_ID", **number}, {"name": "NET", **price},
                                {"name": "GROSS", **price, "virtual": True}], home),
        _table("OTHER", "T_KV", [{"name": "K", "data_type": "VARCHAR2", "length": 10}, {"name": "N", **number}], home),
        _table("SALES", "VISITS", [{"name": "ID", **number}], "ARCHIVE")]
    out["postgres"]["tables"] += [
        {"name": "tokens", "columns": [{"name": "token_id", "type": "uuid"}, {"name": "note", "type": "varchar(40)"}]},
        {"name": "scans", "columns": [{"name": "hash_a", "type": "bytea"}, {"name": "hash_b", "type": "bytea"}]},
        {"name": "prices", "columns": [{"name": "price_id", "type": "integer"},
                                       {"name": "net", "type": "numeric(12,2)"},
                                       {"name": "gross", "type": "numeric(12,2)"}]}]
    return out


CATALOGUES = catalogues()
DIFFERENCES = text_of("docs/known-differences.md")


def outcome(example, target, schema=True):
    try:
        result = translate(example.sql, target, schema=CATALOGUES[target] if schema else None, mode=example.mode,
                           **example.options)
    except Refused as refused:
        return refused.code, set()
    return None, {note.code for note in result.warnings}


def rows_of(title, cell="Example"):
    return [pytest.param(row, id=row[cell][:80]) for rows in tables(section(DIFFERENCES, title)) for row in rows
            if statements(row[cell])]


def test_a_difference_without_a_statement_links_its_document():
    rows = tables(section(DIFFERENCES, "Known differences"))[0]
    assert [row["Example"] for row in rows if not statements(row["Example"])] == ["[odoo.md](odoo.md)"]


@pytest.mark.parametrize("row", rows_of("Without a schema"))
def test_a_form_without_a_schema_translates_with_the_warning(row):
    for example in statements(row["Example"]):
        for target in example.targets:
            refusal, warnings = outcome(example, target, schema=False)
            assert refusal is None and "W19" in warnings, (target, refusal, warnings)


@pytest.mark.parametrize("row", rows_of("Known differences"))
def test_a_known_difference_translates_with_its_warnings(row):
    example = statements(row["Example"])[0]
    assert {target: outcome(example, target) for target in example.targets} \
        == {target: (None, shown_codes(row["You see"], target)) for target in example.targets}


@pytest.mark.parametrize("row", rows_of("Refused forms that SQL Server runs")
                         + rows_of("Refused because SQL Server raises"))
def test_a_refused_form_gives_its_code_and_the_other_form_translates(row):
    example, = statements(row["Example"])
    expected = codes(row["Code"])
    assert expected
    assert {target: outcome(example, target)[0] for target in TARGETS} \
        == {target: expected.get(target) for target in TARGETS}
    for instead in statements(row.get("Write instead", "")):
        assert [outcome(instead, target)[0] for target in TARGETS] == [None, None], instead.sql


STYLE = re.compile(r"CONVERT\([^,]+, .*, (\d+)\)")
INSTEAD = [(example, instead, row["Write instead"])
           for row in (param.values[0] for param in rows_of("Refused forms that SQL Server runs"))
           for example in statements(row["Example"]) for instead in statements(row["Write instead"])]


def test_a_conditional_value_has_a_conditional_value_to_write_instead():
    pairs = [(example.sql, instead.sql) for example, instead, _ in INSTEAD if example.sql.startswith("SELECT CASE")]
    assert pairs and not [pair for pair in pairs if not pair[1].startswith("SELECT CASE")]


def test_a_form_with_another_convert_style_says_what_differs():
    styles = [(STYLE.findall(example.sql), STYLE.findall(instead.sql), cell) for example, instead, cell in INSTEAD]
    assert not [cell for old, new, cell in styles if old and new and old != new and cell.startswith("`")]


def _json_blocks(name):
    text = (DOCS / name).read_text(encoding="utf-8")
    return [json.loads(block) for block in re.findall(r"```json\n(.*?)```", text, re.S)]


SCHEMA_EXAMPLES = {doc["kind"]: doc for doc in _json_blocks("schema.md")}
# the SQL Server type of every column of the examples, as the text of docs/schema.md describes it
EXPECTED_TYPES = {
    "postgres": {"customer_id": "int", "code": "nvarchar(20)", "name": "nvarchar(100)", "created_at": "datetime"},
    "oracle": {"ORDER_ID": "bigint", "NOTE": "varchar(200)", "ORDER_DATE": "datetime"},
}
QUERIES = {"postgres": "SELECT customer_id, code, name, created_at FROM customers WHERE code = 'A'",
           "oracle": "SELECT order_id, note, order_date FROM sales.orders WHERE note = 'A'"}
CATALOGUE_KEYS = {
    "postgres": {"kind", "database", "tables", "name", "keys", "type", "columns", "not_null", "identity", "default"},
    "oracle": {"kind", "home", "account", "links", "objects", "synonyms", "db", "owner", "name", "type", "keys",
               "columns", "data_type", "precision", "scale", "length", "nullable", "identity", "virtual", "target"},
}


def test_schema_doc_has_one_example_per_target():
    assert sorted(SCHEMA_EXAMPLES) == ["oracle", "postgres"]


@pytest.mark.parametrize("target", sorted(EXPECTED_TYPES))
def test_schema_doc_example_column_types(target):
    doc = SCHEMA_EXAMPLES[target]
    if target == "oracle":
        found = {c["name"]: tsql_schema.oracle_tsql_type(c.get("data_type"), c.get("precision"), c.get("scale"),
                                                          c.get("length"))
                 for o in doc["objects"] for c in o["columns"]}
    else:
        found = {c["name"]: tsql_schema.pg_tsql_type(c.get("type")) for t in doc["tables"] for c in t["columns"]}
    assert found == EXPECTED_TYPES[target]


TYPES = section(text_of("docs/schema.md"), "Types")
TYPE_OF = {"PostgreSQL": tsql_schema.pg_tsql_type, "Oracle": tsql_schema.oracle_tsql_type}
KNOWN_TYPES = {"PostgreSQL": [tsql_schema.PG_TYPES, tsql_schema.PG_SIZED],
               "Oracle": [tsql_schema.ORACLE_TYPES, tsql_schema.ORACLE_SIZED]}


def _sized(text):
    return text.replace("p,s", "12,2").replace("(n)", "(7)")


def listed_types():
    out = {name: {} for name in TYPE_OF}
    for row in tables(TYPES)[0]:
        given = re.findall(r"`([^`]+)`", row["SQL Server type"].split(";")[0])
        for part in row["Type in the document"].split("; "):
            names = re.findall(r"`([^`]+)`", part)
            if part.split()[0] in out and names != ["NUMBER(p,s)"]:
                out[part.split()[0]].update(zip(names, given * len(names) if len(given) == 1 else given, strict=True))
    return out


@pytest.mark.parametrize("engine", sorted(TYPE_OF))
def test_the_types_of_the_schema_doc_are_those_of_the_translator(engine):
    listed, type_of = listed_types()[engine], TYPE_OF[engine]
    assert {name: type_of(_sized(name)) for name in listed} == {name: _sized(given) for name, given in listed.items()}
    kinds = {re.sub(r"\(\d+\)", "(n)", type_of(name + size)) for names in KNOWN_TYPES[engine] for name in names
             for size in (("(7)",) if names is KNOWN_TYPES[engine][1] else ("",))}
    assert kinds <= set(listed.values()), kinds - set(listed.values())


def test_the_types_that_the_schema_doc_names_as_not_known():
    text = re.search(r"Every other type is not known: (.*?)\. The translator", TYPES, re.S).group(1)
    both, postgres, oracle = re.split(r"a PostgreSQL|an Oracle", text)
    names = {"PostgreSQL": both + postgres, "Oracle": both + oracle}
    found = {(engine, name): TYPE_OF[engine](_sized(name)) for engine, part in names.items()
             for name in re.findall(r"`([^`]+)`", part)}
    assert len(found) > 12 and set(found.values()) == {""}, found


@pytest.mark.parametrize("target", sorted(EXPECTED_TYPES))
def test_schema_doc_example_translates(target):
    result = translate(QUERIES[target], target, schema=SCHEMA_EXAMPLES[target])
    assert result.schema_state == "loaded" and not [n for n in result.warnings if n.code == "W19"], result.warnings


@pytest.mark.parametrize("target, title, key", [("postgres", "PostgreSQL query", r"'(\w+)', "),
                                                ("oracle", "Oracle query", r"'(\w+)' VALUE ")])
def test_a_catalogue_query_writes_the_keys_that_the_translator_reads(target, title, key):
    query, = re.findall(r"```sql\n(.*?)```", section(text_of("docs/schema.md"), title), re.S)
    values = {target, "p", "u", "r", "v", "m", "f"}
    assert set(re.findall(key, query)) - values == CATALOGUE_KEYS[target]


def _corpus_classes():
    classes = {}
    for path in sorted(CORPUS.glob("*.json")):
        if path.name.startswith("schema"):
            continue
        for case in json.loads(path.read_text(encoding="utf-8"))["cases"]:
            for target in ("oracle", "postgres"):
                known = (case["expect"].get(target) or {}).get("known")
                if known:
                    classes.setdefault(re.split(r"[:(]", known)[0].strip(), case["id"])
    return classes


def test_known_classes_are_documented():
    corpus = _corpus_classes()
    doc = {row["Class"].strip("`") for row in tables(section(DIFFERENCES, "Classes of the corpus"))[0]}
    missing = {name: case for name, case in corpus.items() if name not in doc}
    assert not missing, "classes of the corpus not in docs/known-differences.md: %s" % missing
    assert not doc - set(corpus), "classes in docs/known-differences.md with no corpus case: %s" % (doc - set(corpus))


def set_table(readme):
    title, option, read, write = READMES[readme]
    rows = tables(re.sub(r"^  \|", "|", section(text_of(readme), title), flags=re.M))[0]
    return [(value, row[read], row[write]) for row in rows for value in re.findall(r"`([^`]+)`", row[option])]


@pytest.mark.parametrize("readme", sorted(READMES))
def test_the_set_table_is_what_the_translator_does(readme):
    found = {}
    for value, read, write in set_table(readme):
        for mode, cell, statement in (("read", read, "SELECT order_id FROM orders"),
                                      ("write", write, "UPDATE t_kv SET n = 1 WHERE k = 'a'")):
            expected = CODE.findall(cell)
            example = Example("SET %s; %s" % (value, statement), mode, TARGETS, {})
            for target in TARGETS:
                refusal, warnings = outcome(example, target)
                given = [refusal] if refusal else sorted(warnings & {"W29"})
                if given != [code for code, _ in expected]:
                    found[value, mode, target] = (given, cell)
    assert not found


@pytest.mark.parametrize("readme", sorted(READMES))
def test_the_set_table_names_every_option(readme):
    named = {value.split()[0] for value, _, _ in set_table(readme)}
    assert named == set(tsql_batch.SET_OPTIONS) | {"TRANSACTION"}


@pytest.fixture
def command(tmp_path):
    script = tmp_path / "bin" / "tsql-translate"
    script.parent.mkdir()
    script.write_text('#!/bin/sh\nexec "%s" -B -m tsql_translator "$@"\n' % sys.executable, encoding="utf-8")
    script.chmod(0o755)
    package = Path(tsql_schema.__file__).resolve().parent.parent
    return tmp_path, dict(os.environ, PATH="%s%s%s" % (script.parent, os.pathsep, os.environ["PATH"]),
                          PYTHONPATH=str(package))


@pytest.mark.skipif(shutil.which("bash") is None, reason="the commands of the README need bash")
@pytest.mark.parametrize("readme", sorted(READMES))
def test_a_readme_command_gives_its_output(readme, command):
    folder, environment = command
    text = text_of(readme)
    commands = re.findall(r"^```console\n\$ (.*?\| tsql-translate[^\n]*\n)(.*?)^```", text, re.S | re.M)
    assert len(commands) == text.count("```console\n") == 3
    for line, expected in commands:
        run = subprocess.run(["bash", "-c", line], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             encoding="utf-8", cwd=folder, env=environment)
        assert run.stdout == expected


@pytest.mark.parametrize("readme", sorted(READMES))
def test_a_readme_program_runs(readme):
    programs = re.findall(r"^```python\n(.*?)^```", text_of(readme), re.S | re.M)
    assert programs
    for program in programs:
        exec(compile(program, readme, "exec"), {"__name__": "example"})


def _shape(readme):
    text = text_of(readme)
    blocks = [re.sub(r"\s+#.*", "", block) for block in re.findall(r"^```.*?^```", text, re.S | re.M)]
    prose = re.sub(r"^```.*?^```", "", text, flags=re.S | re.M)
    return {"sections": [len(marks) for marks in re.findall(r"^(#+) ", prose, re.M)],
            "blocks": blocks,
            "items": len(re.findall(r"^- ", prose, re.M)),
            "links": sorted(re.findall(r"\]\(([^)#]+(?:#[^)]*)?)\)", re.sub(r"README(?:\.zh-CN)?\.md", "", prose))),
            "spans": sorted(set(re.findall(r"`([^`\n]+)`", prose))),
            "codes": sorted(set(re.findall(r"\b[RW]\d\d\b", prose))),
            "numbers": sorted(re.findall(r"(?<![\w.])\d[\d,.]*\d(?!\w)", prose)),
            "to measure": prose.count("TO_MEASURE")}


def test_the_two_readme_files_say_the_same():
    english, chinese = (_shape(readme) for readme in sorted(READMES))
    for part in english:
        assert english[part] == chinese[part], part


def test_the_measured_numbers_are_those_of_the_newest_results():
    newest = re.search(r"^## Results of .*?(?=^## )", text_of("docs/testing.md"), re.S | re.M).group()
    lines = re.compile(r"([\d,]+|TO_MEASURE) (PASS|KNOWN|SKIP|FAIL)\b")
    for readme in READMES:
        assert lines.findall(text_of(readme)) == lines.findall(newest), readme


def test_the_links_of_the_documents_have_a_target():
    def anchors(path):
        return {re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")
                for title in re.findall(r"^#+ (.+)$", path.read_text(encoding="utf-8"), re.M)}

    broken = []
    for path in [ROOT / name for name in READMES] + sorted(DOCS.glob("*.md")):
        for link in re.findall(r"\]\((?!https?:)([^)]+)\)", path.read_text(encoding="utf-8")):
            name, _, anchor = link.partition("#")
            target = (path.parent / name).resolve() if name else path
            if not target.exists() or anchor and anchor not in anchors(target):
                broken.append((path.name, link))
    assert not broken


def test_the_module_map_names_each_module():
    rows = tables(section(text_of("docs/testing.md"), "The modules"))[0]
    named = [row["Module"].strip("`") for row in rows]
    assert sorted(named) == sorted(path.stem for path in (ROOT / "tsql_translator").glob("*.py"))


def test_the_test_table_names_each_test_file():
    rows = tables(section(text_of("docs/testing.md"), "Unit checks (no database)"))[0]
    named = [row["File"].strip("`") for row in rows]
    assert sorted(named) == sorted("tests/" + path.name for path in (ROOT / "tests").glob("test_*.py"))
