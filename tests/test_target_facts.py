import copy
import importlib.util
import json
from pathlib import Path

import pytest

from tsql_translator import tsql_facts

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("tsql_target_facts", ROOT / "tools" / "tsql_target_facts.py")
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)
DATA = json.loads((ROOT / "tools" / "tsql_target_facts.json").read_text(encoding="utf-8"))


def truncation(rows):
    return {(row[0], row[1]): (row[4], row[5]) for row in rows if row[2] == "truncation"}


@pytest.mark.parametrize("target, family, too_long, msg", [
    ("char(3)", "int", "star", None), ("varchar(3)", "tinyint", "star", None), ("nchar(3)", "int", "error", 8115),
    ("char(3)", "bigint", "error", 8115), ("varchar(3)", "decimal", "error", 8115), ("char(3)", "float", "error", 232),
    ("varchar(5)", "text", "cut", None), ("nvarchar(5)", "text", "cut", None), ("char(5)", "date", "cut", None),
])
def test_what_a_too_long_text_gives(target, family, too_long, msg):
    plan = tsql_facts.text_final(target, family)
    assert (plan.too_long, plan.msg, plan.try_null) == (too_long, msg, too_long == "error")


def test_the_words_of_a_rule_decide_nothing():
    changed = copy.deepcopy(DATA)
    for families in changed["targets"].values():
        for fields in families.values():
            if "truncation" in fields:
                fields["truncation"]["rule"] = "Msg 1 before the word cut, and '*'."
    plans = truncation(tool.fact_rows(DATA))
    assert len(plans) == 64 and truncation(tool.fact_rows(changed)) == plans
    assert {too_long for too_long, _ in plans.values()} == {"cut", "star", "error"}


@pytest.mark.parametrize("fields", [{}, {"too_long": "long"}, {"too_long": "error"}, {"too_long": "cut", "msg": 2628}])
def test_a_truncation_fact_without_its_fields_is_refused(fields):
    changed = copy.deepcopy(DATA)
    entry = changed["targets"]["char(n)"]["int"]["truncation"]
    for name in ("too_long", "msg"):
        entry.pop(name, None)
    entry.update(fields)
    with pytest.raises(SystemExit, match="too_long"):
        tool.fact_rows(changed)
