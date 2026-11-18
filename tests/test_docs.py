"""The docs agree with the code: the catalogue examples of docs/schema.md build and translate with the types that the
text promises, and docs/known-differences.md names every class of the corpus expectations and no other."""

import json
import re
from pathlib import Path

import pytest

from tsql_translator import translate, tsql_schema

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
CORPUS = ROOT / "tests" / "tsql_corpus"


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


@pytest.mark.parametrize("target", sorted(EXPECTED_TYPES))
def test_schema_doc_example_translates(target):
    result = translate(QUERIES[target], target, schema=SCHEMA_EXAMPLES[target])
    assert result.schema_state == "loaded" and not [n for n in result.warnings if n.code == "W19"], result.warnings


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


def _doc_classes():
    text = (DOCS / "known-differences.md").read_text(encoding="utf-8")
    parts = text.split("## Classes of the corpus", 1)
    section = parts[1].split("\n## ", 1)[0] if len(parts) == 2 else ""
    return set(re.findall(r"^\| `([^`]+)` \|", section, re.M))


def test_known_classes_are_documented():
    corpus, doc = _corpus_classes(), _doc_classes()
    missing = {name: case for name, case in corpus.items() if name not in doc}
    assert not missing, "classes of the corpus not in docs/known-differences.md: %s" % missing
    assert not doc - set(corpus), "classes in docs/known-differences.md with no corpus case: %s" % (doc - set(corpus))
