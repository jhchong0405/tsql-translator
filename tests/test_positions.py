"""The position of a refusal is the position in the user's text, also after the edits of the pre-pass.

The pre-pass edits the text before the parse: B09 joins the lines of a string with a backslash-newline, B02 turns
a "quoted" text into a 'string', B11 writes ``x += e`` as ``x = x + (e)``, K06 rewrites ADD CONSTRAINT .. DEFAULT ..
FOR, M04 moves an OUTPUT clause, and the rules K01, X05, D07, D18 and S14 change words. Each case has one edit that
changes the length or the line count before (or around) the refused token; the refusal must name the line, the
column and the length of that token in the text as the user wrote it.
"""

import json
import sys
from pathlib import Path

import pytest

import tsql_translator
from tsql_translator import Refused, translate, tsql, tsql_schema

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import check_tsql as ct  # noqa: E402

FIXTURE = json.loads((HERE / "tsql_corpus" / "schema_fixture.json").read_text(encoding="utf-8"))["catalogues"]

CASES = [
    ("B09 same line", "SELECT 'a\\\nb' AS x, CHECKSUM(name) AS c FROM customers", "read"),
    ("B09 later line", "SELECT 'a\\\nb' AS x,\n  CHECKSUM(name) AS c FROM customers", "read"),
    ("B09 three joins", "SELECT 'a\\\nb\\\nc' AS x, 'd\\\ne' AS y,\nCHECKSUM(name) AS c FROM customers", "read"),
    ("B09 CR LF", "SELECT 'a\\\r\nb' AS x, CHECKSUM(name) AS c FROM customers", "read"),
    ("B12 split", "DECLARE @a int = 1\nSELECT CHECKSUM(name) AS c FROM customers WHERE customer_id = @a", "read"),
    ("B02 quoted text longer", "SET QUOTED_IDENTIFIER OFF; SELECT \"it's\" AS x, CHECKSUM(name) AS c FROM customers",
     "read"),
    ("B02 quoted text shorter",
     "SET QUOTED_IDENTIFIER OFF; SELECT \"a\"\"b\" AS x, CHECKSUM(name) AS c FROM customers", "read"),
    ("B11 after", "DECLARE @q int = 1; SET @q += 2; SELECT @q AS q, CHECKSUM(name) AS c FROM customers", "read"),
    ("B11 inside", "DECLARE @q int = 1; SET @q += CHECKSUM(1); SELECT @q AS q", "read"),
    ("K06 inside", "ALTER TABLE t_kv ADD CONSTRAINT df_v DEFAULT CHECKSUM(1) FOR v", "write"),
    ("K06 lines", "ALTER TABLE t_kv ADD CONSTRAINT df_v\n  DEFAULT 0\n  FOR v; SELECT CHECKSUM(1) AS c", "write"),
    ("M04 inside the moved clause", "DELETE FROM orders OUTPUT CHECKSUM(deleted.status) WHERE order_id = 1", "write"),
    ("M04 after", "DELETE FROM orders OUTPUT deleted.status\nWHERE CHECKSUM(status) = 1", "write"),
    ("K01 real", "CREATE TABLE t_r (r real, c AS CHECKSUM(r))", "write"),
    ("X05 real", "SELECT CAST(1 AS real) AS r, CHECKSUM(name) AS c FROM customers", "read"),
    ("D07 weekday", "SELECT DATEPART(w, created_at) AS w, CHECKSUM(name) AS c FROM customers", "read"),
    ("D18 format", "SELECT FORMAT(created_at, 'yyyy-MM-dd') AS f, CHECKSUM(name) AS c FROM customers", "read"),
    ("S14 xml value", "SELECT (SELECT ',' + name FROM customers FOR XML PATH(''), TYPE).value('.', "
     "'nvarchar(max)') AS v, CHECKSUM(1) AS c", "read"),
    ("GO batch after B09", "SELECT 'a\\\nb' AS x\nGO\nSELECT CHECKSUM(name) AS c FROM customers", "read"),
    ("syntax error after B09", "SELECT 'a\\\nb' AS x, (1 + FROM customers", "read"),
]


def _where(sql, token):
    at = sql.find(token)
    return sql[:at].count("\n") + 1, at - sql.rfind("\n", 0, at), len(token)


@pytest.mark.parametrize("sql, mode", [c[1:] for c in CASES], ids=[c[0] for c in CASES])
@pytest.mark.parametrize("target", ["postgres", "oracle"])
def test_refusal_position_is_in_the_source(sql, mode, target):
    schema = FIXTURE["dml"][target] if mode == "write" else None
    with pytest.raises(Refused) as info:
        translate(sql, target, schema=schema, mode=mode)
    refusal = info.value
    if refusal.code == "R49":
        line, column, _ = _where(sql, "FROM")
        assert (refusal.line, refusal.column) == (line, column), str(refusal)
        assert refusal.where == " at line %d, column %d" % (line, column)
    else:
        assert refusal.code == "R34", str(refusal)
        assert (refusal.line, refusal.column, refusal.length) == _where(sql, "CHECKSUM"), str(refusal)


def test_money_literal_after_a_joined_string():
    """B08 finds a money literal by its line and column in the edited text: after a B09 join on an earlier line,
    $2.5 is still money (money to int rounds: 3), not the decimal 2.5 (which truncates: 2)."""
    plain = translate("SELECT CAST($2.5 AS int) AS m", "postgres").sql
    joined = translate("SELECT 'a\\\nb' AS x, CAST($2.5 AS int) AS m", "postgres").sql
    assert plain.endswith("CAST(2.5 AS INT) AS m") and joined.endswith("CAST(2.5 AS INT) AS m"), (plain, joined)


# A neutral text before the statement that changes the edited text: B09 joins the 2 lines of its string into 1, so the
# position map must carry every later position back; GO starts another batch; a money literal is a B08 edit too.
PREAMBLES = [
    ("join", "DECLARE @tsql_pre varchar(20) = 'a\\\nb';\n", 2),
    ("join and GO", "DECLARE @tsql_pre varchar(20) = 'a\\\nb';\nGO\n", 3),
    ("join and money", "DECLARE @tsql_pre_m money = $1.5; DECLARE @tsql_pre varchar(20) = 'a\\\nb';\n", 2),
]


def _refusal(sql, case, target, schemas):
    """(code, line, column, length) of the refusal of ``sql`` with the options and the schema of ``case``, as
    ``translate`` reports it, or None when it is not refused."""
    ctx = tsql.Context(target=target, mode=case["mode"], schema=ct.case_schema(schemas, case, target),
                       options=tsql.Options(**(case.get("options") or {})))
    refusal = tsql.translate(sql, ctx).refusal
    if refusal is None:
        return None
    column, length = tsql_translator._token_span(sql, refusal.line, refusal.col)
    return refusal.id, refusal.line, column, length


def test_refusal_position_of_every_corpus_case_after_a_preamble():
    """Every corpus case that is refused with a line and a column keeps its refusal code, column and length after
    each preamble, and its line moves by the source lines of the preamble."""
    schemas = ct.load_schemas(tsql_schema)
    wrong, counted = [], 0
    for path in sorted((HERE / "tsql_corpus").glob("*.json")):
        if path.name.startswith("schema"):
            continue
        for case in json.loads(path.read_text(encoding="utf-8"))["cases"]:
            for target in ("oracle", "postgres"):
                if case["expect"][target].get("skip"):
                    continue
                plain = _refusal(case["tsql"], case, target, schemas)
                if plain is None or plain[1] is None or plain[2] is None:
                    continue
                counted += 1
                for name, preamble, lines in PREAMBLES:
                    moved = _refusal(preamble + case["tsql"], case, target, schemas)
                    if moved != (plain[0], plain[1] + lines) + plain[2:]:
                        wrong.append((case["id"], target, name, plain, moved))
    assert counted > 3000, counted
    assert not wrong, (len(wrong), wrong[:10])


def _refused(sql, target, mode="read"):
    with pytest.raises(Refused) as info:
        translate(sql, target, schema=FIXTURE["dml"][target] if mode == "write" else None, mode=mode)
    return info.value


@pytest.mark.parametrize("target", ["postgres", "oracle"])
def test_parser_error_in_a_later_go_batch(target):
    """M04 adds a line to the first batch: the parser position of the second batch maps through its own batch."""
    sql = "DELETE FROM orders OUTPUT\n deleted.order_id\n WHERE order_id = 1\nGO\nSELECT 1 + FROM orders"
    refusal = _refused(sql, target, "write")
    assert (refusal.code, refusal.line, refusal.column, refusal.length) == ("R49", 5, 12, 4), str(refusal)


@pytest.mark.parametrize("target", ["postgres", "oracle"])
def test_assignment_refusal_after_a_joined_string(target):
    """A refusal of a DECLARE value gets the position of the assignment, in the user's text."""
    refusal = _refused("DECLARE @s varchar(10) = 'a\\\nb';\nDECLARE @i int = 'bad'; SELECT @i", target)
    assert (refusal.code, refusal.line, refusal.column, refusal.length) == ("R25", 3, 18, 5), str(refusal)


@pytest.mark.parametrize("target", ["postgres", "oracle"])
def test_go_lines_after_a_semicolon(target):
    """After ``;`` the tokenizer reads the text after GO as one command string: the later GO lines still end their
    batches."""
    assert translate("DECLARE @x int = 1;\nGO\nSELECT 1 AS a\nGO", target).sql.startswith("SELECT")
    refusal = _refused("SELECT 1 AS a;\nGO\nSELECT 2 AS b\nGO\nSELECT 3 AS c", target)
    assert (refusal.code, refusal.line, refusal.column, refusal.length) == ("R01", 3, 8, 1), str(refusal)


@pytest.mark.parametrize("target", ["postgres", "oracle"])
@pytest.mark.parametrize("sql, line, column", [
    ("SELECT 1 AS a%s, CHECKSUM(1) AS c", 2, 3), ("SELECT 'a\\\nb' AS x%s, CHECKSUM(1) AS c", 3, 3),
    ("SELECT 1 AS a -- it's%s, 2 AS b%sGO%sSELECT CHECKSUM(1) AS c", 4, 8),
    ("DECLARE @a int = 1%sGO -- a batch%sSELECT 2 AS b, CHECKSUM(1) AS c", 3, 16)])
def test_each_line_end_starts_a_line(sql, line, column, target):
    for end in ("\n", "\r\n", "\r"):
        refusal = _refused(sql.replace("%s", end), target)
        assert (refusal.code, refusal.line, refusal.column, refusal.length) == ("R34", line, column, 8), (end, refusal)


@pytest.mark.parametrize("target", ["postgres", "oracle"])
def test_real_column_after_a_declare(target):
    """K01 writes a real column as float(24) also when a DECLARE comes before the CREATE TABLE: real arithmetic in a
    computed column stays refused (without K01 it was a silent double precision column)."""
    plain = _refused("CREATE TABLE cc_a20 (a real, b int, c AS (a * b))", target, "write")
    after = _refused("DECLARE @n int = 1;\nCREATE TABLE cc_a20 (a real, b int, c AS (a * b))", target, "write")
    assert (after.code, after.message, after.line, after.column) == (plain.code, plain.message, 2, plain.column)


@pytest.mark.parametrize("target", ["postgres", "oracle"])
def test_no_position_from_a_text_of_the_translator(target):
    """A node that the translator parsed from its own text (the DECIMAL(2) of a range guard) has positions in that
    text: the refusal has no position rather than a wrong one."""
    sql = ("DECLARE @v1 money = (SELECT qty_on_hand FROM products WHERE product_id = 7); "
           "SELECT @v1 AS v1 FROM orders WHERE order_id = 1001")
    refusal = _refused(sql, target)
    assert refusal.code == "R25" and (refusal.line, refusal.column) == (None, None), str(refusal)


@pytest.mark.parametrize("target", ["postgres", "oracle"])
def test_literal_error_in_a_later_batch(target):
    """A number literal out of the float range (Msg 168) in the second of three batches is refused at its position."""
    refusal = _refused("SELECT 1 AS a\nGO\nSELECT 1E309 AS b\nGO\nSELECT 2 AS c", target)
    assert (refusal.code, refusal.line, refusal.column, refusal.length) == ("R25", 3, 8, 5), str(refusal)


def test_refusals_with_a_position_are_made_in_one_place():
    """``RuleContext.refusal_at`` maps the position of a refusal to the user's text; ``refuse_long`` refuses a size,
    which has no position. No other place of the package makes a ``RefuseError``."""
    import ast

    places = []
    for path in sorted(Path(tsql_translator.__file__).parent.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(function):
                if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "RefuseError":
                    places.append("%s:%s" % (path.name, function.name))
    assert sorted(set(places)) == ["tsql_base.py:refusal_at", "tsql_base.py:refuse_long"], places
