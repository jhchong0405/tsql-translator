"""docs/codes.md is the text of tools/gen_codes.py, and every example gives its code."""

import sys
from pathlib import Path

import pytest

from tsql_translator import Refused, translate

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import gen_codes  # noqa: E402

EXAMPLES = gen_codes.all_examples()


def test_doc_is_generated():
    assert (ROOT / "docs" / "codes.md").read_text(encoding="utf-8") == gen_codes.text(), \
        "run python tools/gen_codes.py"


@pytest.mark.parametrize("code, target, mode, sql, options, schema", EXAMPLES, ids=[e[0] for e in EXAMPLES])
def test_example_gives_its_code(code, target, mode, sql, options, schema):
    try:
        result = translate(sql, target, schema=schema, mode=mode, **options)
    except Refused as refusal:
        assert refusal.code == code, (refusal.code, refusal.message)
        return
    assert code in [note.code for note in result.warnings], [note.code for note in result.warnings]
