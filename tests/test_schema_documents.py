"""A catalogue document with a wrong structure is a ValueError that names the bad part, never another exception.

The structure check of the schema (``tsql_schema.check_document``) runs before the build. The class check below takes
each example document of docs/schema.md (PostgreSQL without and with the ``field`` flags of the Odoo profile, and
Oracle), changes one place at a time (it deletes each key and each list item, and replaces each value with ``[]``,
``{}``, ``None``, ``1``, ``"x"`` and ``True``) and translates statements that read and write the changed table. Each
outcome must be a translation, a refusal or a ValueError.
"""

import copy
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tsql_translator import Refused, translate

ROOT = Path(__file__).resolve().parent.parent
VALUES = ([], {}, None, 1, "x", True)


def _examples():
    text = (ROOT / "docs" / "schema.md").read_text(encoding="utf-8")
    docs = {doc["kind"]: doc for doc in (json.loads(block) for block in re.findall(r"```json\n(.*?)```", text, re.S))}
    with_field = copy.deepcopy(docs["postgres"])
    with_field["tables"][0]["model"] = "res.partner"
    with_field["tables"][0]["columns"] += [
        {"name": "label", "type": "jsonb", "field": {"ttype": "char", "translate": True}},
        {"name": "price", "type": "jsonb", "field": {"ttype": "float", "company_dependent": True}}]
    read_pg = "SELECT customer_id, code, name, created_at FROM customers WHERE code = 'A'"
    return [
        ("postgres", docs["postgres"], [(None, "read", read_pg),
                                        (None, "write", "UPDATE customers SET name = 'x' WHERE customer_id = 1")]),
        ("postgres field", with_field, [
            (None, "read", read_pg.replace("created_at", "created_at, label, price")),
            ("odoo", "read", read_pg.replace("created_at", "created_at, label, price")),
            ("odoo", "write", "UPDATE customers SET label = 'x', price = 2 WHERE customer_id = 1")]),
        ("oracle", docs["oracle"], [
            (None, "read", "SELECT order_id, note, order_date FROM sales.orders WHERE note = 'A'"),
            (None, "read", "SELECT order_id FROM orders"),
            (None, "write", "UPDATE sales.orders SET note = 'x' WHERE order_id = 1")]),
    ]


EXAMPLES = _examples()


def _places(value, path=()):
    yield path
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _places(item, path + (key,))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _places(item, path + (index,))


def _changed(doc, path, change):
    """A copy of ``doc`` with the place ``path`` deleted (``change`` is None) or replaced by ``change[0]``."""
    if not path:
        return copy.deepcopy(change[0])
    doc = copy.deepcopy(doc)
    parent = doc
    for part in path[:-1]:
        parent = parent[part]
    if change is None:
        del parent[path[-1]]
    else:
        parent[path[-1]] = copy.deepcopy(change[0])
    return doc


@pytest.mark.parametrize("name, doc, statements", EXAMPLES, ids=[e[0] for e in EXAMPLES])
def test_each_changed_place_is_a_result_a_refusal_or_a_value_error(name, doc, statements):
    target = name.split()[0]
    assert translate(statements[0][2], target, schema=doc, profile=statements[0][0]).schema_state == "loaded"
    wrong, counted = [], {"result": 0, "refused": 0, "ValueError": 0}
    for path in list(_places(doc)):
        for change in [None] + [(value,) for value in VALUES]:
            if not path and change is None:
                continue
            changed = _changed(doc, path, change)
            for profile, mode, sql in statements:
                try:
                    translate(sql, target, schema=changed, mode=mode, profile=profile)
                    counted["result"] += 1
                except Refused as refusal:
                    counted["refused"] += 1
                    if "internal error" in refusal.message:
                        wrong.append((path, change, mode, refusal.message[:120]))
                except ValueError:
                    counted["ValueError"] += 1
                except Exception as exc:  # noqa: BLE001 - the property under test
                    wrong.append((path, change, mode, "%s: %s" % (type(exc).__name__, str(exc)[:120])))
    assert not wrong, wrong[:10]
    assert min(counted.values()) > 0, counted


TTYPE_LIST = {"kind": "postgres", "database": "app", "tables": [{"name": "t", "columns": [
    {"name": "c", "type": "jsonb", "field": {"ttype": [], "company_dependent": True}}]}]}


@pytest.mark.parametrize("document, part", [
    (TTYPE_LIST, "tables[0].columns[0].field.ttype must be a string"),
    ({"tables": [{"name": "t", "columns": [{"name": "c", "type": "jsonb", "field": {"translate": []}}]}]},
     "tables[0].columns[0].field.translate must be true or false"),
    ({"tables": [{"name": "t", "columns": [{"name": "c", "not_null": "yes"}]}]},
     "tables[0].columns[0].not_null must be true or false"),
    ({"tables": [{"name": "t", "columns": [{"name": "c", "default": 0}]}]},
     "tables[0].columns[0].default must be a string"),
    ({"tables": [{"name": "t", "columns": []}]}, "tables[0].columns must list the columns"),
    ({"tables": [{"name": "t"}]}, "tables[0].columns must list the columns"),
    ({"kind": "oracle", "objects": [{"owner": "A", "name": "T", "columns": [{"name": "C", "identity": "NO"}]}]},
     "objects[0].columns[0].identity must be true or false"),
    ({"kind": "oracle", "objects": [{"owner": "A", "name": "T"}]}, "objects[0].columns must list the columns"),
], ids=["ttype", "translate", "not_null", "default", "no columns", "columns missing", "identity", "oracle columns"])
def test_nested_value_is_a_value_error_that_names_it(document, part):
    target = document.get("kind", "postgres")
    with pytest.raises(ValueError) as info:
        translate("SELECT 1 AS a", target, schema=document)
    assert str(info.value).startswith("schema: %s" % part), str(info.value)


def test_cli_nested_value(tmp_path):
    path = tmp_path / "schema.json"
    path.write_text(json.dumps(TTYPE_LIST), encoding="utf-8")
    done = subprocess.run([sys.executable, "-m", "tsql_translator", "--to", "postgres", "--schema", str(path)],
                          input="SELECT c FROM t", capture_output=True, text=True, timeout=120)
    assert done.returncode == 1 and done.stdout == "", done.stderr
    assert done.stderr == "error: schema: tables[0].columns[0].field.ttype must be a string (docs/schema.md)\n"
