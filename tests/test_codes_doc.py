"""docs/codes.md and docs/rules.md are the texts of tools/gen_codes.py, every example gives its code, and every rule id
of the source has a row."""

import re
import sys
from pathlib import Path

import pytest

from tsql_translator import TARGETS, Refused, translate

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import gen_codes  # noqa: E402

EXAMPLES = gen_codes.all_examples()
SCHEMAS = gen_codes.catalogues()["dml"]
FORMS = [(label, mode, sql) for _, forms in gen_codes.FORMS for label, mode, statements in forms for sql in statements]
SERVER_VARIABLES = (
    "CONNECTIONS CPU_BUSY CURSOR_ROWS DATEFIRST DBTS ERROR FETCH_STATUS IDENTITY IDLE IO_BUSY LANGID LANGUAGE "
    "LOCK_TIMEOUT MAX_CONNECTIONS MAX_PRECISION NESTLEVEL OPTIONS PACKET_ERRORS PACK_RECEIVED PACK_SENT PROCID "
    "REMSERVER ROWCOUNT SERVERNAME SERVICENAME SPID TEXTSIZE TIMETICKS TOTAL_ERRORS TOTAL_READ TOTAL_WRITE TRANCOUNT "
    "VERSION").split()


@pytest.fixture(scope="module")
def listed_functions():
    return "\n".join(gen_codes.function_table())


@pytest.mark.parametrize("name", sorted(gen_codes.FILES))
def test_doc_is_generated(name):
    assert (ROOT / "docs" / name).read_text(encoding="utf-8") == gen_codes.FILES[name](), \
        "run python tools/gen_codes.py"


@pytest.mark.parametrize("code, target, mode, sql, options, schema", EXAMPLES, ids=[e[0] for e in EXAMPLES])
def test_example_gives_its_code(code, target, mode, sql, options, schema):
    try:
        result = translate(sql, target, schema=schema, mode=mode, **options)
    except Refused as refusal:
        assert refusal.code == code, (refusal.code, refusal.message)
        return
    assert code in [note.code for note in result.warnings], [note.code for note in result.warnings]


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("label, mode, sql", FORMS, ids=[sql for _, _, sql in FORMS])
def test_a_form_of_the_list_is_refused(label, mode, sql, target):
    assert gen_codes.refusal(sql, target, mode, SCHEMAS[target]), label


def test_the_row_of_the_server_variables_names_each_other_one():
    (label, mode, statements), = [form for _, forms in gen_codes.FORMS for form in forms
                                  if form[0].startswith("The @@ variables but ")]
    code = gen_codes.form_codes(label, mode, statements, SCHEMAS)
    found = {name: [refused and refused[0] for refused in (
        gen_codes.refusal("SELECT @@%s AS v" % name, target, mode, SCHEMAS[target]) for target in TARGETS)]
        for name in SERVER_VARIABLES}
    assert {name for name, given in found.items() if given != [code, code]} == set(re.findall(r"@@(\w+)", label))


@pytest.mark.parametrize("name", ["PARSENAME", "STRING_ESCAPE", "JSON_QUERY", "ISJSON", "CHECKSUM", "DATE_BUCKET",
                                  "SWITCHOFFSET", "APP_NAME"])
def test_a_function_without_a_translation_is_in_the_list(name, listed_functions):
    assert "`%s`" % name in listed_functions


@pytest.mark.parametrize("name", ["LEN", "SOUNDEX", "DATEADD", "STRING_AGG", "NEWID", "GREATEST"])
def test_a_function_that_translates_is_not_in_the_list(name, listed_functions):
    assert "`%s`" % name not in listed_functions


def test_every_rule_id_of_the_source_has_a_row():
    used = set()
    for path in (ROOT / "tsql_translator").glob("*.py"):
        used.update(re.findall(r"""(?:applied\(|rule=)["']([A-Z]\d\d)["']""", path.read_text(encoding="utf-8")))
    rows = set(re.findall(r"^\| ([A-Z]\d\d) \|", gen_codes.rules_text(), re.M))
    assert used and not used - rows
