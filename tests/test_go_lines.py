"""GO lines: one rule wherever the line is.

A line that holds only GO (any letter case, blanks and a comment after it) ends a batch. ``GO <count>`` is refused
(R02), and GO with any other text on its line is refused too (R49). A GO line inside a string literal or a block
comment is text. Each form has one outcome in every context, and a refusal names the GO of the form.

sqlcmd 18.6 refuses a GO that starts a line inside a statement too (``SELECT`` on line 1, ``go FROM (SELECT 1 AS
go) AS t`` on line 2: "Syntax error at line 2 near command 'go'"), so a column named go there is R49 here as well.
"""

import pytest

from tsql_translator import Refused, translate

FORMS = {
    "GO": "ok",
    "go": "ok",
    "  Go  ": "ok",
    "GO -- a comment": "ok",
    "GO /* a comment */": "ok",
    "GO 2": "R02",
    "GO nonsense": "R49",
    "GO;": "R49",
    "DECLARE @s varchar(9) = 'x\nGO\ny';": "ok",
    "/* x\nGO\ny */": "ok",
}
CONTEXTS = {
    "first line": "{form}\nSELECT 1 AS a",
    "after a statement without ;": "SET NOCOUNT ON\n{form}\nSELECT 1 AS a",
    "after a statement with ;": "SET NOCOUNT ON;\n{form}\nSELECT 1 AS a",
    "after another GO line": "GO\n{form}\nSELECT 1 AS a",
    "after a DECLARE without ;": "DECLARE @x int = 1\n{form}\nSELECT 2 AS b",
    "after a DECLARE with ;": "DECLARE @x int = 1;\n{form}\nSELECT 2 AS b",
    "last line": "SELECT 1 AS a\n{form}",
    "last line after ;": "SELECT 1 AS a;\n{form}",
}


def _outcome(sql, target):
    try:
        translate(sql, target)
        return "ok"
    except Refused as refusal:
        return refusal.code, refusal.line, refusal.column, refusal.length


@pytest.mark.parametrize("form", sorted(FORMS), ids=repr)
@pytest.mark.parametrize("target", ["postgres", "oracle"])
def test_go_form_has_one_outcome_in_every_context(form, target):
    expected = FORMS[form]
    wrong = {}
    for name, context in CONTEXTS.items():
        line = context[:context.index("{form}")].count("\n") + 1
        want = "ok" if expected == "ok" else (expected, line, form.index("G") + 1, 2)
        got = _outcome(context.replace("{form}", form), target)
        if got != want:
            wrong[name] = (got, want)
    assert not wrong, wrong


def test_go_with_other_text_says_what_is_wrong():
    with pytest.raises(Refused) as info:
        translate("GO nonsense\nSELECT 1 AS a", "postgres")
    assert info.value.code == "R49" and "GO must stand alone on its line" in info.value.message, info.value


# statements that SQLGlot reads as a command (the text after the first word is one string) and that are refused
COMMAND_STATEMENTS = ["PRINT 'hi'", "PRINT 'a' + 'b'", "FETCH NEXT FROM c", "CALL p()", "EXPLAIN SELECT 1",
                      "VACUUM t", "UPDATE STATISTICS t"]
LATER_BATCHES = {
    "a good statement": ("SELECT 1 AS a", "first"),
    "a syntax error": ("SELECT 1 + FROM t", "later"),
    "a refusal with a position": ("SELECT CHECKSUM(a) AS c FROM t", "first"),
}


@pytest.mark.parametrize("statement", COMMAND_STATEMENTS)
@pytest.mark.parametrize("target", ["postgres", "oracle"])
def test_command_batch_keeps_its_own_span(statement, target):
    """A command in the first batch holds only the text of its batch: the refusal before or after the GO line has
    the code, line, column and length that its batch has alone (a later batch after a harmless first batch)."""
    wrong = {}
    for name, (later, refused) in LATER_BATCHES.items():
        got = _outcome(statement + "\nGO\n" + later, target)
        want = _outcome(statement, target) if refused == "first" else _outcome("DECLARE @x int = 1\nGO\n" + later,
                                                                              target)
        if got != want:
            wrong[name] = (got, want)
    assert not wrong, wrong
