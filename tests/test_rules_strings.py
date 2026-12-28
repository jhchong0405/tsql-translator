"""Text functions, LIKE and PATINDEX patterns, FORMAT and STR of a number, FOR XML lists and Oracle LOB values."""

import itertools
import json
import re
from pathlib import Path

import pytest

from tsql_translator import Refused, translate, tsql_like, tsql_number_format, tsql_strings

FIXTURE = json.loads((Path(__file__).resolve().parent / "tsql_corpus" / "schema_fixture.json").read_text(
    encoding="utf-8"))["catalogues"]
BOTH = ("oracle", "postgres")


def sql(text, target, category="funcs", schema=True, mode="read", **options):
    document = FIXTURE[category][target] if schema else None
    return " ".join(translate(text, target, schema=document, mode=mode, **options).sql.split())


def tight(text, target):
    return re.sub(r"\s+\)", ")", re.sub(r"\(\s+", "(", sql(text, target)))


def codes(text, target, category="funcs"):
    return [n.code for n in translate(text, target, schema=FIXTURE[category][target]).warnings]


def refusal(text, target, category="funcs", schema=True, mode="read", **options):
    with pytest.raises(Refused) as info:
        sql(text, target, category, schema, mode, **options)
    return info.value


def cases(table):
    out = []
    for text, wanted in table.items():
        for key, fragments in wanted.items():
            for target in BOTH if key == "both" else (key,):
                out.append((text, target, (fragments,) if isinstance(fragments, str) else fragments))
    return out


BINARY_COLUMN = "(SELECT s, s COLLATE Latin1_General_BIN2 AS k FROM fs) AS d"
LIKE_FORMS = {
    "SELECT 1 AS a FROM fs WHERE s LIKE '[a!-z]' ESCAPE '!'": {"postgres": "'^[az-] *$'"},
    "SELECT 1 AS a FROM fs WHERE s LIKE 'a[x!]y]b' ESCAPE '!'": {"postgres": "'^a[]xy]b *$'"},
    "SELECT 1 AS a FROM fs WHERE s LIKE '[!^!-]' ESCAPE '!'": {"postgres": "'^[-^] *$'"},
    "SELECT 1 AS a FROM fs WHERE s LIKE '[a-Z]'": {"both": "'^[a-zß-öø-ÿ] *$'"},
    "SELECT 1 AS a FROM fs WHERE s LIKE '[^A-z0-9]'": {"postgres": "'^[^a-zß-öø-ÿ0-9] *$'"},
    "SELECT 1 AS a FROM fs WHERE s LIKE '[d-f]%'": {"both": "'^[d-fè-ëð].* *$'"},
    "SELECT 1 AS a FROM fs WHERE s COLLATE Latin1_General_BIN2 LIKE '[d-f]%'": {"both": "'^[d-f].* *$'"},
    "SELECT CASE WHEN 'abc' LIKE '%[^]%' THEN 1 ELSE 0 END AS a": {"both": "'abc' LIKE '%_%'"},
    "SELECT 1 AS a FROM fs WHERE s LIKE '[[:]'": {"postgres": "'^[:[] *$'"},
    "SELECT 1 AS a FROM fs WHERE s LIKE '[\\-a]'": {"postgres": "'^[\\\\-a] *$'"},
    "SELECT 1 AS a FROM fs WHERE s LIKE 'Abc'": {"postgres": "UPPER(RTRIM(s)) LIKE 'ABC'"},
    "SELECT 1 AS a FROM fs WHERE s LIKE N'Abc'": {"postgres": "UPPER(s) LIKE 'ABC'"},
    "SELECT 1 AS a FROM fs WHERE s LIKE 'Abc' ESCAPE N'!'": {"postgres": "UPPER(s) LIKE 'ABC'"},
    "SELECT 1 AS a FROM fs WHERE ns LIKE s + '%'": {"postgres": "LIKE UPPER(s || '%') ESCAPE ''",
                                                   "oracle": "LIKE UPPER("},
    "SELECT 1 AS a FROM fs WHERE s LIKE 'a\\%'": {"postgres": "LIKE 'A\\\\%' ESCAPE '\\'"},
}
DASH_SETS = {
    "SELECT 1 AS a FROM fs WHERE s LIKE '[a!-!-]' ESCAPE '!'": {"both": "'^[a-] *$'"},
    "SELECT 1 AS a FROM fs WHERE s LIKE '[a!]!]]' ESCAPE '!'": {"both": "'^[]a] *$'"},
    "SELECT 1 AS a FROM fs WHERE s LIKE '[-a-]'": {"both": "'^[a-] *$'"},
    "SELECT 1 AS a FROM fs WHERE s LIKE '[a-b--z]'": {"both": "'^[a-bà-æ.-z-] *$'"},
    "SELECT 1 AS a FROM fs WHERE s LIKE '[^--9]'": {"both": "'^[^.-9-] *$'"},
    "SELECT PATINDEX('%[-0-9-]%', s) AS a FROM fs": {"both": "'[0-9-]'"},
}
CHAR_LIKE = {
    "SELECT id FROM blank_vals WHERE c LIKE 'x %'": "UPPER(RPAD(CAST(c AS TEXT), 4)) LIKE 'X %'",
    "SELECT id FROM blank_vals WHERE c LIKE '_x%'": "UPPER(RPAD(CAST(c AS TEXT), 4)) LIKE '_X%'",
    "SELECT id FROM blank_vals WHERE c LIKE N'x'": "UPPER(RPAD(CAST(c AS TEXT), 4)) LIKE 'X'",
    "SELECT id FROM blank_vals WHERE c LIKE 'x%'": "UPPER(c) LIKE 'X%'",
    "SELECT id FROM blank_vals WHERE c LIKE 'x'": "UPPER(RTRIM(c)) LIKE 'X'",
}


def with_one_end(text):
    return text.replace("\\z'", "$'")


@pytest.mark.parametrize("text, target, fragments", cases(LIKE_FORMS))
def test_like(text, target, fragments):
    out = with_one_end(sql(text, target))
    assert all(f in out for f in fragments), out


@pytest.mark.parametrize("text, target, fragments", cases(DASH_SETS))
def test_a_hyphen_stands_once_and_last_in_a_set(text, target, fragments):
    out = with_one_end(sql(text, target))
    assert all(f in out for f in fragments), out


def bracket_members(text, alphabet):
    """The characters of ``alphabet`` in the bracket expression ``text`` of a POSIX regular expression. A hyphen is a
    member only at an end of the set, a ``]`` only at its start."""
    body = text[1:-1]
    negated = body.startswith("^")
    body = body[negated:]
    assert body and "]" not in body[1:] and not any("[" + c in body for c in ":.="), text
    found, at = set(), 0
    while at < len(body):
        assert body[at] != "-" or at in (0, len(body) - 1), text
        if body[at + 1:at + 2] == "-" and at + 2 < len(body):
            assert body[at] <= body[at + 2], text
            found.update(c for c in alphabet if body[at] <= c <= body[at + 2])
            at += 3
        else:
            found.add(body[at])
            at += 1
    return {c for c in alphabet if (c in found) != negated}


def test_each_set_holds_its_members_in_the_grammar_of_the_target():
    alphabet = [chr(code) for code in range(33, 127)]
    members = ["-", "]", "^", "[", ":", "a", ("a", "c"), ("-", "9"), ("-", "-"), ("!", "-"), ("-", "."), ("^", "z"),
               ("X", "[")]
    for size in (1, 2, 3):
        for items in itertools.product(members, repeat=size):
            wanted = {c for c in alphabet for i in items if (i[0] <= c <= i[1] if isinstance(i, tuple) else c == i)}
            for negated in (False, True):
                try:
                    text = tsql_like._regex_set(negated, list(items), "oracle")
                except tsql_like._BadRange:
                    assert all(item[0] == "^" for item in items) and not negated
                    continue
                assert bracket_members(text, alphabet) == ({*alphabet} - wanted if negated else wanted), (items, text)


@pytest.mark.parametrize("text", CHAR_LIKE)
def test_like_keeps_the_padding_of_a_char_value(text):
    assert CHAR_LIKE[text] in sql(text, "postgres", "query")


@pytest.mark.parametrize("target", BOTH)
def test_a_sharp_s_is_after_s_in_a_range(target):
    held = {"[a-y]": True, "[r-t]": True, "[s-t]": True, "[S-Z]": True, "[a-s]": False, "[s-s]": False, "[t-z]": False,
            "[A-S]": False, "[^a-z]": False, "[^a-s]": True}
    for column in ("s", "ns"):
        for items, wanted in held.items():
            found = sql("SELECT 1 AS a FROM fs WHERE %s LIKE '%s'" % (column, items), target)
            pattern = re.search(r"'\^(\[.*?\]) ?\*?(?:\$|\\z)'", found).group(1)
            assert bool(re.fullmatch(pattern, "ß", re.IGNORECASE)) is wanted, found


def test_a_pattern_ends_at_the_end_of_the_text_on_oracle():
    for condition, end in (("s LIKE '[ab]'", "'^[ab] *\\z', 'in'"), ("ns LIKE '[ab]'", "'^[ab]\\z', 'in'"),
                           ("s LIKE s", "' *\\z'"), ("PATINDEX('%[ab]', s) = 1", "'[ab] *\\z', 1, 1, 0")):
        found = sql("SELECT 1 AS a FROM fs WHERE " + condition, "oracle")
        assert end in found and "$'" not in found, found


HEX, LETTER = "[0-9A-F]", "[a-y]"
GUID = "-".join(HEX * count for count in (8, 4, 4, 4, 12))


@pytest.mark.parametrize("pattern, form", [
    (GUID, "^" + GUID.replace("F]", "Fà-ëð]") + " *\\z"), ("-".join([LETTER * 4] * 4), None),
    (HEX * 40, "^[0-9A-Fà-ëð]{40} *\\z"), (LETTER * 60 + "x" + HEX + "_", "^[a-yß-öø-üþ]{60}x[0-9A-Fà-ëð]. *\\z")])
def test_a_pattern_of_many_sets_stays_below_the_limit_of_oracle(pattern, form):
    found = re.search("'(\\^.*?)', 'in'", sql("SELECT 1 AS a FROM fs WHERE s LIKE '%s'" % pattern, "oracle")).group(1)
    assert found == (form or found) and len(found.encode("utf-8")) <= 512, found
    assert "{" not in sql("SELECT 1 AS a FROM fs WHERE s LIKE '%s'" % pattern, "postgres")


def test_a_pattern_over_the_limit_of_oracle_is_refused():
    for call in ("s LIKE '%s'", "PATINDEX('%s', s) = 1"):
        text = "SELECT 1 AS a FROM fs WHERE " + call % ((HEX + LETTER) * 30)
        assert "512 bytes" in refusal(text, "oracle").message and sql(text, "postgres")


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("condition", ["%s LIKE '[o-p]%%'", "%s NOT LIKE '%%[^A-Z]'", "PATINDEX('%%[o-p]%%', %s) = 1"])
def test_a_letter_range_follows_the_order_of_its_collation(condition, target):
    read = "SELECT 1 AS a FROM (SELECT s, s COLLATE Finnish_Swedish_CI_AS AS f FROM fs) AS d WHERE "
    for value in ("s COLLATE Finnish_Swedish_CI_AS", "f"):
        assert refusal(read + condition % value, target).code == "R30"
    for value in ("s", "s COLLATE Latin1_General_CI_AS", "s COLLATE Latin1_General_BIN2"):
        assert sql(read + condition % value, target)
    assert sql(read + (condition % "f").replace("o-p", "0-9").replace("A-Z", "0-9"), target)


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text, code", [
    ("SELECT 1 AS a FROM fs WHERE s COLLATE Latin1_General_CS_AS LIKE '[A-Z]'", "R30"),
    ("SELECT 1 AS a FROM fs WHERE s LIKE '[z-a]'", "R25"),
    ("SELECT 1 AS a FROM fs WHERE s COLLATE Latin1_General_BIN2 LIKE '[a-Z]'", "R25"),
    ("SELECT 1 AS a FROM fs WHERE s LIKE 'a!' ESCAPE '!'", "R27"),
    ("SELECT 1 AS a FROM fs WHERE s LIKE ns ESCAPE 'x'", "R25"),
])
def test_like_refusals(text, code, target):
    refused = refusal(text, target)
    assert refused.code == code and refused.line == 1 and "internal" not in refused.message


MEASURED_RANGES = [("[a-c]", "â", True), ("[d-f]", "é", True), ("[a-e]", "é", False), ("[e-f]", "é", True),
                   ("[A-Fa-f]", "é", True), ("[A-Z]", "é", True), ("[^A-Z0-9]", "é", False), ("[A-Za-z]", "É", True)]


@pytest.mark.parametrize("members, letter, found", MEASURED_RANGES)
def test_a_range_holds_the_accented_letters_between_its_ends(members, letter, found):
    for target in BOTH:
        text = translate("SELECT PATINDEX('%%%s%%', ns) AS a FROM fs" % members, target, schema=FIXTURE["funcs"][target])
        pattern = re.search(r"'(\[.*?\])'", text.sql).group(1)
        assert bool(re.search(pattern, letter, re.IGNORECASE)) == found, pattern


def test_a_set_never_starts_with_a_caret_by_itself():
    for members, body in ((["^", "-"], "[-^]"), (["^", "a"], "[a^]"), (["]", "^"], "[]^]"),
                          ([("^", "z"), "a"], "[a^-z]")):
        assert tsql_like._regex_set(False, members, "postgres") == body
    for members in (["^"], [("^", "z")]):
        with pytest.raises(tsql_like._BadRange):
            tsql_like._regex_set(False, members, "postgres")


@pytest.mark.parametrize("target", BOTH)
def test_the_warning_of_a_run_time_pattern_names_the_trailing_blanks_of_varchar(target):
    def note(text):
        warnings = translate(text, target, schema=FIXTURE["funcs"][target]).warnings
        return next(n.text for n in warnings if n.code == "W05")
    assert "trailing blanks" in note("SELECT 1 AS a FROM fs WHERE s LIKE s ESCAPE '!'")
    assert "trailing blanks" not in note("SELECT 1 AS a FROM fs WHERE s LIKE s")
    assert "trailing blanks" not in note("SELECT 1 AS a FROM fs WHERE ns LIKE ns")


PATTERN = {"oracle": "REPLACE(REPLACE(REGEXP_REPLACE(%s, '([].^$*+?(){}|\\[])', '\\\\\\1'), '%%', '.*'), '_', '.')",
           "postgres": "REPLACE(REPLACE(REGEXP_REPLACE(%s, '([]\\[\\\\.^$*+?(){}|])', '\\\\\\1', 'g'), '%%', '.*'), '_', '.')"}
VARCHAR_PAIR = "SELECT 1 AS a FROM (SELECT s, LEFT(s, 9) AS p FROM fs) AS v WHERE "


def test_a_run_time_pattern_ignores_the_trailing_blanks_of_a_varchar_value():
    found = tight(VARCHAR_PAIR + "v.s LIKE v.p", "oracle")
    assert "REGEXP_LIKE(v.S, CASE WHEN v.p IS NULL THEN NULL ELSE ('^' || %s || ' *\\z') END, 'in')" % (
        PATTERN["oracle"] % "v.p") in found, found
    found = tight(VARCHAR_PAIR + "v.s NOT LIKE v.p", "postgres")
    assert "NOT v.s ~* ('^' || %s || ' *$')" % (PATTERN["postgres"] % "v.p") in found, found
    found = tight(VARCHAR_PAIR + "v.s COLLATE Latin1_General_CS_AS LIKE v.p", "postgres")
    assert "v.s ~ ('^' || " in found, found


def test_a_run_time_pattern_keeps_the_blanks_of_its_char_type():
    padded = "RPAD(CAST(%s AS TEXT), %d)"
    found = tight("SELECT CASE WHEN s LIKE CAST('a' AS char(3)) THEN 1 END AS a FROM fs", "postgres")
    assert "~* ('^' || " + PATTERN["postgres"] % (padded % ("CAST('a' AS CHAR(3))", 3)) in found, found
    found = tight("SELECT CASE WHEN N'x' LIKE CAST('a' AS char(3)) THEN 1 END AS a", "postgres")
    assert "LIKE UPPER(%s) ESCAPE ''" % (padded % ("CAST('a' AS CHAR(3))", 3)) in found, found


def test_a_run_time_pattern_reads_the_blanks_of_a_char_value():
    found = " ".join(sql("SELECT id FROM blank_vals WHERE c LIKE s OR c LIKE n", "postgres", "query").split())
    assert "RPAD(CAST(c AS TEXT), 4) ~* (" in found and "UPPER(RPAD(CAST(c AS TEXT), 4)) LIKE UPPER(n) ESCAPE ''" in found


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("condition", ["v.s LIKE v.p + '%'", "RTRIM(v.s) LIKE v.p", "'abc' LIKE v.p", "v.s LIKE N'' + v.p",
                                       "v.s LIKE v.p ESCAPE '!'"])
def test_a_run_time_pattern_stays_a_like_where_the_blanks_are_the_same(condition, target):
    found = sql(VARCHAR_PAIR + condition, target)
    assert " LIKE " in found and "~*" not in found and "REGEXP_LIKE" not in found, found


PATINDEX_FORMS = {
    "SELECT PATINDEX(N'%ab', s) AS a, PATINDEX('ab', ns) AS b FROM fs": {"both": ("'ab$'", "'^ab$'")},
    "SELECT PATINDEX('%[^]%', s) AS a FROM fs": {"both": "'.', 1, 1, 0, "},
    "SELECT PATINDEX('%[d-f]%', s) AS a FROM fs": {"both": "'[d-fè-ëð]'"},
    "SELECT PATINDEX('%[a-e]%', s) AS a FROM fs": {"both": "'[a-eà-çð]'"},
    "SELECT PATINDEX('%[A-Fa-f]%', s) AS a FROM fs": {"both": "'[A-Fà-ëða-f]'"},
    "SELECT PATINDEX('%[A-Za-z]%', s) AS a FROM fs": {"both": "'[A-Za-zß-öø-ÿ]'"},
    "SELECT PATINDEX('%[%', 'a[b') AS a": {"both": "SELECT 0 AS"},
    "SELECT PATINDEX('%a[b%', s) AS a FROM fs": {"postgres": "CASE WHEN s IS NULL THEN NULL ELSE 0 END"},
    "SELECT PATINDEX('%[0-9]%', s) AS a FROM fs": {"oracle": "REGEXP_INSTR(S, '[0-9]', 1, 1, 0, 'in')",
                                                 "postgres": "REGEXP_INSTR(s, '[0-9]', 1, 1, 0, 'i')"},
    "SELECT PATINDEX('ab%', s) AS a, PATINDEX('%ab', s) AS b FROM fs": {"both": ("'^ab'", "'ab *$'")},
    "SELECT PATINDEX('%' + 'ab' + '%', s) AS a FROM fs": {"both": "'ab'"},
    "DECLARE @p varchar(9) = 'ab'; SELECT PATINDEX('%' + @p + '%', s) AS a FROM fs": {"both": "'ab'"},
    "SELECT PATINDEX('%[A-Z]%', s) AS a FROM fs": {"both": "'[A-Zß-öø-ÿ]'"},
    "SELECT PATINDEX('%[^a-Z0-9]%', s) AS a FROM fs": {"both": "'[^a-zß-öø-ÿ0-9]'"},
    "SELECT PATINDEX('%[^0-9-.]%', s) AS a FROM fs": {"both": "'[^0-9.-]'"},
    "SELECT PATINDEX('%[[]%', s) AS a FROM fs": {"both": "'\\['"},
    "SELECT PATINDEX('%', 'abc') AS a": {"both": "SELECT 1 AS"},
    "SELECT PATINDEX('%', s) AS a FROM fs": {"postgres": "CASE WHEN s IS NULL THEN NULL ELSE 1 END"},
    "SELECT PATINDEX('%b%', CAST('ab' AS varchar(max))) AS a": {
        "postgres": "CAST(REGEXP_INSTR(CAST('ab' AS TEXT), 'b', 1, 1, 0, 'i') AS BIGINT)",
        "oracle": "SELECT REGEXP_INSTR(TO_CLOB('ab'), 'b', 1, 1, 0, 'in') AS"},
    "SELECT PATINDEX('%[A-Z]%', s COLLATE Latin1_General_BIN2) AS a FROM fs": {
        "oracle": "REGEXP_INSTR(S, '[A-Z]', 1, 1, 0, 'cn')", "postgres": "REGEXP_INSTR(s, '[A-Z]', 1, 1, 0, 'c')"},
}


@pytest.mark.parametrize("text, target, fragments", cases(PATINDEX_FORMS))
def test_patindex(text, target, fragments):
    out = with_one_end(sql(text, target))
    assert all(f in out for f in fragments), out


@pytest.mark.parametrize("target", BOTH)
def test_patindex_warns_for_a_part_of_the_letters(target):
    assert "W05" in codes("SELECT PATINDEX('%[a-f]%', s) AS a FROM fs", target)
    for pattern in ("%[a-z]%", "%[A-Z]%", "%[0-9]%", "%[abc]%"):
        assert "W05" not in codes("SELECT PATINDEX('%s', s) AS a FROM fs" % pattern, target), pattern


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text, code, words", [
    ("SELECT PATINDEX(s, 'abc') AS a FROM fs", "R37", "literal pattern"),
    ("SELECT PATINDEX('%[]%', s) AS a FROM fs", "R27", "[] set"),
    ("SELECT PATINDEX('%[A-Z]%', s COLLATE Latin1_General_CS_AS) AS a FROM fs", "R25", "_BIN2"),
])
def test_patindex_refusals(text, code, words, target):
    refused = refusal(text, target)
    assert refused.code == code and words in refused.message


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("pattern", ["N'%e%' COLLATE Latin1_General_CI_AI", "('%e%' COLLATE Latin1_General_CS_AI)",
                                     "'%e%' COLLATE Turkish_CI_AS", "'%' COLLATE Latin1_General_100_CI_AI"])
def test_a_collation_of_the_pattern_without_an_equivalent_is_refused(pattern, target):
    assert refusal("SELECT PATINDEX(%s, ns) AS a FROM fs" % pattern, target).code == "R30"
    assert "'e', 1, 1, 0, 'i" in sql("SELECT PATINDEX('%e%' COLLATE Latin1_General_CI_AS, ns) AS a FROM fs", target)


def test_a_collation_inside_a_joined_pattern_is_refused():
    text = "SELECT PATINDEX('%' + ('e%' COLLATE Latin1_General_CI_AI), 'cafe') AS a"
    assert refusal(text, "postgres").code == "R30"


TEXT_COLUMNS = {
    "postgres": {"kind": "postgres", "tables": [{"name": "t", "columns": [
        {"name": "nt", "type": "text", "tsql_type": "ntext"}, {"name": "tx", "type": "text", "tsql_type": "text"},
        {"name": "vm", "type": "text", "tsql_type": "varchar(max)"}]}]},
    "oracle": {"kind": "oracle", "home": "ORCL", "account": "APP", "objects": [
        {"db": "ORCL", "owner": "APP", "name": "T", "type": "TABLE", "columns": [
            {"name": "NT", "data_type": "NCLOB", "tsql_type": "ntext"},
            {"name": "TX", "data_type": "CLOB", "tsql_type": "text"},
            {"name": "VM", "data_type": "CLOB", "tsql_type": "varchar(max)"}]}]}}


def of_columns(text, target):
    return " ".join(translate(text, target, schema=TEXT_COLUMNS[target]).sql.split())


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("call", ["DATALENGTH(%s)", "PATINDEX('%%a%%', %s)", "CHARINDEX('a', %s)"])
def test_a_length_of_a_legacy_text_is_an_int(call, target):
    for value, size in (("tx", 4), ("nt", 4), ("vm", 8), ("CAST('abc' AS text)", 4), ("CAST(N'abc' AS ntext)", 4),
                        ("CAST('abc' AS varchar(max))", 8), ("d.tx", 4), ("d.vm", 8)):
        text = "SELECT DATALENGTH(%s) AS v FROM t CROSS JOIN (SELECT * FROM t) d" % (call % value)
        assert "ELSE %d END" % size in of_columns(text.replace("(tx", "(t.tx"), target), value


@pytest.mark.parametrize("target", BOTH)
def test_an_ntext_value_is_unicode(target):
    for text in ("SELECT DATALENGTH(nt) AS v FROM t", "SELECT DATALENGTH(d.x) AS v FROM (SELECT nt AS x FROM t) d",
                 "SELECT DATALENGTH(SUBSTRING(nt, 1, 2)) AS v FROM t",
                 "SELECT DATALENGTH(d.nt) AS v FROM (SELECT * FROM t) d", "SELECT DATALENGTH(CAST('b' AS ntext)) AS v"):
        out = of_columns(text, target)
        assert "( 2 * " in out and "LENGTH2" not in out
        assert "2 * " not in of_columns(text.replace("ntext", "text").replace("nt", "tx"), target)
    assert "RTRIM" not in of_columns("SELECT 1 AS v FROM t WHERE nt LIKE 'a'", target)
    assert "RTRIM" in of_columns("SELECT 1 AS v FROM t WHERE tx LIKE 'a'", target)


def test_a_joined_legacy_text_is_not_cut():
    for value in ("tx", "CAST(vm AS text)", "CASE WHEN vm LIKE 'a' THEN 'a' ELSE tx END", "vm"):
        for call in ("CONCAT(", "CONCAT_WS('', "):
            text = "SELECT %s%s, REPLICATE('b', 8000)) AS v FROM t" % (call, value)
            assert "LEFT(" not in of_columns(text, "postgres")
    cut = of_columns("SELECT CONCAT(CAST(vm AS varchar(9)), REPLICATE('b', 8000)) AS v FROM t", "postgres")
    assert cut.startswith("SELECT LEFT(CONCAT(")


@pytest.mark.parametrize("target", BOTH)
def test_a_result_with_a_legacy_text_branch_has_its_type(target):
    for value in ("CASE WHEN vm LIKE 'a' THEN 'a' ELSE nt END", "ISNULL(nt, 'a')", "IIF(vm LIKE 'a', tx, nt)",
                  "COALESCE(vm, nt)", "(SELECT MAX(d.x) FROM (SELECT 'a' AS x UNION ALL SELECT nt FROM t) d)"):
        assert "( 2 * " in of_columns("SELECT DATALENGTH(%s) AS v FROM t" % value, target), value


def test_a_derived_text_column_is_a_lob_on_oracle():
    for column in ("tx", "vm"):
        source = "FROM (SELECT %s AS x FROM t) d" % column
        assert "COALESCE(d.x, TO_CLOB('a'))" in of_columns("SELECT ISNULL(d.x, 'a') AS v " + source, "oracle")
        assert "RTRIM(TO_CHAR(d.x))" in of_columns("SELECT 1 AS v %s WHERE d.x LIKE 'a'" % source, "oracle")


PAIR_COLLATIONS = ("Latin1_General_100_CI_AS_SC", "Japanese_XJIS_140_CI_AS", "Latin1_General_100_CS_AS_SC_UTF8")
ONE_TEXT = ("SELECT %%s(ns COLLATE %s) AS a FROM fs",
            "SELECT %%s(d.x) AS a FROM (SELECT ns COLLATE %s AS x FROM fs) d",
            "WITH c AS (SELECT * FROM (SELECT ns COLLATE %s AS x FROM fs) e) SELECT %%s(LEFT(c.x, 5)) AS a FROM c")


@pytest.mark.parametrize("collation", PAIR_COLLATIONS)
@pytest.mark.parametrize("text", ONE_TEXT)
def test_a_collation_with_supplementary_characters_reads_a_pair_as_one(text, collation):
    code = text % collation % "UNICODE"
    from_bytes = sql(code, "oracle")
    assert "65535" not in sql(code, "postgres")
    assert "/ 65536) - 55296 ) * 1024 + MOD(ASCII(" in from_bytes and "65536) + 9216 ELSE" in from_bytes
    assert (0xD83D - 55296) * 1024 + 0xDE00 + 9216 == ord("😀")
    size = text % collation % "LEN"
    assert "REGEXP_REPLACE" not in sql(size, "postgres")
    assert "LENGTH4(" in sql(size, "oracle") and "LENGTH2(" not in sql(size, "oracle")


@pytest.mark.parametrize("collation", ["Latin1_General_100_CI_AS", "Japanese_XJIS_140_BIN2", "DATABASE_DEFAULT"])
@pytest.mark.parametrize("text", ONE_TEXT)
def test_another_collation_reads_a_pair_as_two(text, collation):
    code, size = text % collation % "UNICODE", text % collation % "LEN"
    assert "55296 +" in sql(code, "postgres") and "9216" not in sql(code, "oracle")
    assert "REGEXP_REPLACE" in sql(size, "postgres") and "LENGTH2(" in sql(size, "oracle")


@pytest.mark.parametrize("target", BOTH)
def test_the_collation_that_a_length_reads(target):
    pairs, units = ("LENGTH4(", "LENGTH2(") if target == "oracle" else ("SELECT LENGTH(", "REGEXP_REPLACE(")
    supplementary = "ns COLLATE Latin1_General_100_CI_AS_SC"
    source = "FROM (SELECT ns, %s AS x FROM fs) d" % supplementary
    for text, wanted, other in (
            ("SELECT LEN(d.x + (d.ns COLLATE Latin1_General_CI_AS)) AS a " + source, units, pairs),
            ("SELECT LEN(CASE WHEN d.x = N'b' THEN d.ns END) AS a " + source, units, pairs),
            ("SELECT LEN(CASE d.x WHEN N'b' THEN d.ns END) AS a " + source, units, pairs),
            ("SELECT LEN(CASE WHEN d.ns = N'b' THEN d.x END) AS a " + source, pairs, units),
            ("SELECT LEN(LEFT(d.ns, UNICODE(d.x))) AS a " + source, units, pairs),
            ("SELECT LEN(NULLIF(d.ns, d.x)) AS a " + source, units, pairs),
            ("SELECT LEN(MAX(d.ns) OVER (PARTITION BY d.x)) AS a " + source, units, pairs),
            ("SELECT LEN(NULLIF(d.x, d.ns)) AS a " + source, pairs, units),
            ("SELECT LEN((SELECT MAX(%s) FROM fs)) AS a" % supplementary, pairs, units),
            ("SELECT LEN(d.x) AS a FROM (SELECT N'b' AS x UNION ALL SELECT %s FROM fs) d" % supplementary, pairs,
             units),
            ("SELECT LEN(ns) AS a, UNICODE(%s) AS b FROM fs" % supplementary, units, pairs)):
        out = tight(text, target)
        assert wanted in out and other not in out, out


@pytest.mark.parametrize("depth", [2, 3, 6])
def test_a_length_reads_each_output_of_its_columns_once(depth, monkeypatch):
    read, items = [], tsql_strings._source_output_items
    monkeypatch.setattr(tsql_strings, "_source_output_items", lambda origin: read.append(origin) or items(origin))
    chain = "".join(", c%d AS (SELECT CONCAT(x, x) AS x FROM c%d)" % (i, i - 1) for i in range(1, depth + 1))
    text = ("WITH c0 AS (SELECT LEFT(ns, 2) AS x FROM fs)%s SELECT LEN(c%d.x) AS a FROM c%d WHERE N'a' = "
            "(N'b' COLLATE Latin1_General_100_CI_AS_SC)" % (chain, depth, depth))
    assert "REGEXP_REPLACE(" in sql(text, "postgres")
    assert len(read) <= 2 * depth + 2


BYTES = "s COLLATE Latin1_General_100_%s_UTF8"
UTF8_ROWS = "FROM (SELECT s, %s AS u, ns COLLATE Latin1_General_100_CI_AS_SC_UTF8 AS n FROM fs) AS d" % (
    BYTES % "CI_AS_SC")


@pytest.mark.parametrize("target", BOTH)
def test_a_varchar_text_under_a_utf_8_collation_counts_bytes(target):
    for value in (BYTES % "BIN2", BYTES % "CS_AS_SC", "u", "CAST(u AS varchar(900))", "LEFT(u, 2)"):
        refused = refusal("SELECT DATALENGTH(%s) AS a %s" % (value, UTF8_ROWS), target)
        assert refused.code == "R25" and "UTF-8" in refused.message
    for value, dtype in (("u", "varchar(10)"), ("u", "char(900)"), ("n", "varchar"), ("u + u", "varchar(20)")):
        assert "UTF-8" in refusal("SELECT CAST(%s AS %s) AS a %s" % (value, dtype, UTF8_ROWS), target).message
    for item in ("DATALENGTH(s)", "DATALENGTH(n)", "DATALENGTH(CAST(u AS nvarchar(9)))", "CAST(u AS varchar(max))",
                 "CAST(u AS varchar(900))", "CAST(LEN(u) AS varchar(5))", "LEN(u)"):
        assert sql("SELECT %s AS a %s" % (item, UTF8_ROWS), target)


@pytest.mark.parametrize("target", BOTH)
def test_a_constant_under_a_utf_8_collation_translates_where_its_bytes_are_known(target):
    read = "SELECT %s AS a"
    for value in ("CAST('ab' COLLATE Latin1_General_100_BIN2_UTF8 AS varchar(1))",
                  "DATALENGTH('ab' COLLATE Latin1_General_100_BIN2_UTF8)",
                  "DATALENGTH(CAST(N'ab' COLLATE Latin1_General_100_CI_AS_SC_UTF8 AS varchar(9)))",
                  "CAST('ab' COLLATE Latin1_General_100_BIN2_UTF8 AS char(9))",
                  "CAST(N'éé' COLLATE Latin1_General_100_BIN2_UTF8 AS varchar(4))"):
        assert sql(read % value, target)
    for value in ("CAST(N'éé' COLLATE Latin1_General_100_BIN2_UTF8 AS varchar(3))",
                  "CAST(N'éé' COLLATE Latin1_General_100_BIN2_UTF8 AS char(9))",
                  "DATALENGTH(CAST(N'é' COLLATE Latin1_General_100_BIN2_UTF8 AS varchar(10)))"):
        assert "UTF-8" in refusal(read % value, target).message


NATIONAL_LEN = "( LENGTH(RTRIM(CAST(ns AS TEXT), ' ')) + LENGTH("
FUNCTION_FORMS = {
    "SELECT STRING_AGG(x, ',') WITHIN GROUP (ORDER BY x) AS a FROM no_such_table": {
        "postgres": "STRING_AGG(x, ',' ORDER BY x NULLS FIRST)"},
    "SELECT LEN(ns) / 2 AS a FROM fs": {"postgres": NATIONAL_LEN},
    "SELECT 100 / DATALENGTH(ns) AS a FROM fs": {"postgres": "100 / ( 2 * ( LENGTH(ns)",
                                               "oracle": "100 / ( 2 * LENGTH2(NS) )"},
    "SELECT DATALENGTH(CAST(s AS varchar(max))) AS a FROM fs": {"postgres": "AS BIGINT)"},
    "SELECT DATALENGTH(CAST('13:45' AS time(0))) AS a": {"both": "THEN NULL ELSE 3 END"},
    "SELECT DATALENGTH(REPLACE(s, N'b', 'x')) AS a FROM fs": {"oracle": "( 2 * LENGTH2(REGEXP_REPLACE(S,",
                                                              "postgres": "( 2 * ( LENGTH(REGEXP_REPLACE(s,"},
    "SELECT DATALENGTH(REPLACE(s, '-', ns)) AS a FROM fs": {"oracle": "( 2 * LENGTH2(", "postgres": "( 2 * ( LENGTH("},
    "SELECT DATALENGTH(REPLACE(s, 'b', 'x')) AS a FROM fs": {"both": "SELECT LENGTH(REGEXP_REPLACE("},
    "SELECT DATALENGTH(CAST('2024-01-01 13:45:10 +08:00' AS datetimeoffset(3))) AS a": {"both": "ELSE 9 END"},
    "SELECT CHARINDEX(ns, s) AS a FROM fs": {"postgres": "CASE WHEN s IS NULL THEN NULL WHEN ns = '' THEN 0"},
    "SELECT CHARINDEX('b' COLLATE Latin1_General_BIN2, s) AS a FROM fs": {"oracle": "INSTR(S, 'b')",
                                                                       "postgres": "IN s)"},
    "SELECT REPLACE(s COLLATE Latin1_General_CS_AS, 'b', 'x') AS a FROM fs": {"oracle": "REPLACE(S, 'b', 'x')",
                                                                            "postgres": "REPLACE(s, 'b', 'x')"},
    "SELECT REPLACE('a?', '?', CAST(5 AS decimal(12,2))) AS a": {"oracle": "'FM9999999990.00'",
                                                              "postgres": "AS DECIMAL(12, 2)) AS TEXT)"},
    "SELECT REPLACE('a1', 1, 'x') AS a": {"oracle": "TO_CHAR(1)", "postgres": "CAST(1 AS TEXT)"},
    "SELECT REPLACE('x', '', ns) AS a FROM fs": {"postgres": "CASE WHEN ns IS NULL THEN NULL ELSE 'x' END"},
    "SELECT REPLACE(s, ns, ns) AS a FROM fs": {"postgres": "CASE WHEN ns IS NULL THEN NULL WHEN ns = '' THEN s"},
    "SELECT TRIM(N'ß' FROM ns) AS a FROM fs": {"postgres": "TRIM(BOTH 'ß' FROM ns)"},
    "SELECT TRANSLATE(ns, N'ßab', N'sxy') AS a FROM fs": {"both": "'ßaAbB', 'sxxyy'"},
    "SELECT TRANSLATE(ns, N'ı', N'x') AS a FROM fs": {"both": "'ı', 'x'"},
    "SELECT REVERSE(123) AS a": {"postgres": "REVERSE(CAST(123 AS TEXT))"},
    "SELECT REVERSE(CAST(1 AS bit)) AS a": {"postgres": "AS INT) AS TEXT))"},
    "SELECT STUFF('', 1, 0, 'x') AS a": {"oracle": "CAST(NULL AS"},
    "SELECT NCHAR(65536) AS a, NCHAR(-1) AS b": {"both": "CAST(NULL AS"},
    "SELECT NCHAR(55357) + NCHAR(56832) AS a": {"both": "SELECT '\U0001f600' AS "},
    "SELECT ns + NCHAR(55357) + NCHAR(56832) AS a FROM fs": {"postgres": "ns || '\U0001f600'"},
    "SELECT NCHAR(55357) + NCHAR(56832) + NCHAR(55357) + NCHAR(56833) AS a": {
        "postgres": "'\U0001f600' || '\U0001f601'"},
    "SELECT UNICODE(N'😀') AS a, UNICODE(N'陈') AS b": {"both": ("55357", "38472")},
    "SELECT CONCAT(REPLICATE('a', 5000), REPLICATE('b', 5000)) AS a": {"postgres": "LEFT(CONCAT("},
    "SELECT CONCAT_WS('-', REPLICATE('a', 5000), REPLICATE('b', 5000)) AS a": {"postgres": "8000)"},
    "SELECT CONCAT(s, 'x') AS a FROM fs": {"postgres": "SELECT CONCAT(s, 'x') AS a"},
    "SELECT value FROM STRING_SPLIT(CAST('a b' AS char(6)), ' ')": {"postgres": "RPAD(CAST("},
    "SELECT SUBSTRING(0x414243, 2, 1) AS a": {"postgres": "SUBSTRING(DECODE('414243', 'hex') FROM 2 FOR 1)"},
    "SELECT s.ordinal FROM STRING_SPLIT('a,b', ',', (1)) s": {"oracle": "LEVEL AS ordinal",
                                                             "postgres": "WITH ORDINALITY AS s(value, ordinal)"},
    "SELECT t.ordinal FROM fs CROSS APPLY STRING_SPLIT(s, ',', ((1))) AS t": {
        "oracle": "LEVEL AS ordinal", "postgres": "WITH ORDINALITY AS t(value, ordinal)"},
    "SELECT DATALENGTH(s.ordinal) AS a FROM STRING_SPLIT('a,b', ',', (1)) s": {"both": "ELSE 8 END"},
    "SELECT value FROM STRING_SPLIT('a,b', ',', (0))": {"oracle": "'n', 1) AS value FROM",
                                                        "postgres": "AS string_split(value)"},
    "SELECT value FROM STRING_SPLIT('a,b', ',', 0.0)": {"postgres": "AS string_split(value)"},
    "DECLARE @x varchar(max) = 'a'; SELECT REPLICATE(@x, n) AS a FROM fs": {"oracle": "N * LENGTHB('a') > 4000 THEN"},
    "SELECT REPLICATE(CAST(s AS varchar(max)), 4000) AS a FROM fs": {
        "oracle": "REGEXP_REPLACE(TO_CLOB(RPAD('x', 4000, 'x'))"},
    "SELECT REPLICATE(s, 2) AS a FROM fs": {"oracle": "REGEXP_REPLACE(RPAD('x', 2, 'x')"},
    "SELECT REPLICATE(CAST(s AS varchar(max)), n) AS a FROM fs": {
        "oracle": "CASE WHEN N > 4000 AND LENGTH(TO_CLOB(S)) > 0 THEN",
        "postgres": "ELSE REPEAT(CAST(s AS TEXT), n) END"},
    "SELECT REPLICATE(CAST('' AS varchar(max)), 9000) AS a": {"oracle": "RPAD('x', 9000, 'x')"},
    "DECLARE @x varchar(max) = 'a'; SELECT REPLICATE(@x, 4000) AS a": {"oracle": "RPAD('x', 4000, 'x')"},
    "SELECT CONCAT_WS(0, s, 'b') AS a FROM fs": {"oracle": "TO_CHAR(0)", "postgres": "CAST(0 AS TEXT)"},
    "SELECT REPLACE('a?', '?', CAST('2024-01-02' AS date)) AS a": {"both": "'YYYY-MM-DD')"},
    "SELECT TRANSLATE(s COLLATE Latin1_General_CS_AS, 'ab', 'xy') AS a FROM fs": {
        "oracle": "TRANSLATE(S, 'ab', 'xy')", "postgres": "TRANSLATE(s, 'ab', 'xy')"},
    "SELECT TRIM('a' FROM s COLLATE Latin1_General_BIN2) AS a FROM fs": {"postgres": "TRIM(BOTH 'a' FROM s)",
                                                                       "oracle": "LTRIM(RTRIM(S, 'a'), 'a')"},
    "SELECT value FROM STRING_SPLIT('aXbxc' COLLATE Latin1_General_CS_AS, 'x')": {"postgres": "('aXbxc', 'x')",
                                                                               "oracle": "'x', 1, 'c')"},
    "SELECT CHARINDEX('X', d.k) AS a FROM " + BINARY_COLUMN: {"oracle": "INSTR(d.k, 'X')", "postgres": "('X' IN d.k)"},
    "SELECT CHARINDEX('X', d.k COLLATE Latin1_General_CI_AS) AS a FROM " + BINARY_COLUMN: {
        "oracle": "INSTR(UPPER(d.k), UPPER('X'))", "postgres": "(UPPER('X') IN UPPER(d.k))"},
    "SELECT CHARINDEX('X', d.s) AS a FROM " + BINARY_COLUMN: {
        "oracle": "INSTR(UPPER(d.S), UPPER('X'))", "postgres": "(UPPER('X') IN UPPER(d.s))"},
    "SELECT d.s FROM " + BINARY_COLUMN + " WHERE EXISTS (SELECT 1 FROM fs WHERE CHARINDEX('X', d.k) > 0)": {
        "oracle": "INSTR(d.k, 'X')", "postgres": "('X' IN d.k)"},
    "WITH c AS (SELECT s COLLATE Latin1_General_BIN2 AS k FROM fs) SELECT CHARINDEX('X', d.k) AS a FROM (SELECT * FROM "
    "c) AS d": {"oracle": "INSTR(d.k, 'X')", "postgres": "('X' IN d.k)"},
    "SELECT PATINDEX('%X%', d.k) AS a FROM " + BINARY_COLUMN: {"oracle": "0, 'cn')", "postgres": "0, 'c')"},
    "SELECT REPLACE(d.k, 'X', 'z') AS a FROM " + BINARY_COLUMN: {"both": "SELECT REPLACE(d.k, 'X', 'z')"},
    "SELECT TRANSLATE(d.k, 'X', 'z') AS a FROM " + BINARY_COLUMN: {"both": "TRANSLATE(d.k, 'X', 'z')"},
    "SELECT TRIM('X' FROM d.k) AS a FROM " + BINARY_COLUMN: {"oracle": "LTRIM(RTRIM(d.k, 'X'), 'X')",
                                                              "postgres": "TRIM(BOTH 'X' FROM d.k)"},
    "SELECT t.value FROM " + BINARY_COLUMN + " CROSS APPLY STRING_SPLIT(d.k, 'X') AS t": {
        "oracle": "REGEXP_COUNT(d.k, 'X', 1, 'c')", "postgres": "REGEXP_SPLIT_TO_TABLE(d.k, 'X')"},
    "SELECT NCHAR(n) AS a FROM fs": {"oracle": "CASE WHEN N BETWEEN 0 AND 65535 THEN NCHR(N) END",
                                     "postgres": "CASE WHEN n BETWEEN 0 AND 65535 THEN CHR(n) END"},
    "SELECT UNICODE(ns) AS a FROM fs": {
        "oracle": "THEN TRUNC(ASCII(TO_NCHAR(SUBSTR(NS, 1, 1))) / 65536) ELSE",
        "postgres": "THEN 55296 + ( NULLIF(ASCII(ns), 0) - 65536 ) / 1024 ELSE"},
}


@pytest.mark.parametrize("text, target, fragments", cases(FUNCTION_FORMS))
def test_text_functions(text, target, fragments):
    out = sql(text, target)
    assert all(f in out for f in fragments), out


@pytest.mark.parametrize("target", BOTH)
def test_string_split_keeps_the_join_that_is_nested_on_it(target):
    text = ("SELECT s.value FROM fs f JOIN STRING_SPLIT('a,b', ',') s JOIN (SELECT 1 AS k) d ON d.k = 1 ON f.id = 1")
    out = sql(text, target)
    assert "d.k = 1 ON" in out and "ID = 1" in out.upper()


@pytest.mark.parametrize("text, parts", [
    ("a,b\n", ["a", "b\n"]), ("a\n,b", ["a\n", "b"]), ("\n", ["\n"]), (",\n", ["", "\n"]), ("a,", ["a", ""]),
    (",,a", ["", "", "a"])])
@pytest.mark.parametrize("source", ["STRING_SPLIT(f.s, ',')", "STRING_SPLIT(f.s, v.x)"])
def test_string_split_keeps_a_line_feed_at_the_end_on_oracle(source, text, parts):
    out = sql("SELECT p.value FROM fs f CROSS JOIN (VALUES (',')) v(x) CROSS APPLY %s p" % source, "oracle")
    end = re.search(r"\|(\\z|\$)\)'", out).group(1).replace("\\z", r"\Z")
    assert [found for found, _ in re.findall("(.*?)(,|%s)" % end, text, re.DOTALL)][:len(parts)] == parts


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("flag, shown", [("1", True), ("((1))", True), ("0", False), ("(0)", False), ("0.0", False)])
def test_a_star_shows_the_ordinal_of_its_flag(flag, shown, target):
    out = sql("SELECT DISTINCT * FROM STRING_SPLIT('a,b', ',', %s) s" % flag, target)
    assert ("AS value, ordinal FROM" in out) == shown
    assert ("(value, ordinal)" in out) == (shown and target == "postgres")


FUNCTION_REFUSALS = [
    ("SELECT DATALENGTH(x.y) AS a FROM (SELECT z AS y FROM unknown_table) AS x", BOTH, "DATALENGTH of"),
    ("SELECT DATALENGTH(0x4142) AS a", BOTH, "DATALENGTH of"),
    ("SELECT REPLACE('a?', '?', CAST('13:45' AS time)) AS a", BOTH, "argument 3 of REPLACE"),
    ("SELECT TRANSLATE('a1', CAST('2024-01-02' AS date), 'x') AS a", BOTH, "argument 2 of TRANSLATE"),
    ("SELECT LTRIM(s, 5) AS a FROM fs", BOTH, "the character set of LTRIM"),
    ("SELECT CHARINDEX('a' COLLATE Latin1_General_BIN2, 'A' COLLATE Latin1_General_CS_AS) AS a", BOTH, "468"),
    ("SELECT CHARINDEX(d.s, d.k) AS a FROM " + BINARY_COLUMN, BOTH, "468"),
    ("SELECT REPLACE(d.k, d.s, 'x') AS a FROM " + BINARY_COLUMN, BOTH, "468"),
    ("SELECT NCHAR(55357) AS a", BOTH, "surrogate"),
    ("SELECT NCHAR(56832) + NCHAR(55357) AS a", BOTH, "surrogate"),
    ("SELECT NCHAR(55357) + 'a' + NCHAR(56832) AS a", BOTH, "surrogate"),
    ("SELECT value FROM STRING_SPLIT('a, b', ', ')", BOTH, "not one character"),
    ("SELECT value FROM STRING_SPLIT('ab', '')", BOTH, "not one character"),
    ("SELECT value FROM STRING_SPLIT('ab', NULL)", BOTH, "not one character"),
    ("SELECT value FROM STRING_SPLIT('a,b', ',', 2)", BOTH, "not 0 or 1"),
    ("SELECT CONCAT('x', CAST(NULL AS varbinary(3))) AS a", BOTH, "binary value as an argument of CONCAT"),
    ("SELECT UPPER(0x41) AS a", BOTH, "binary value as an argument of UPPER"),
    ("SELECT SUBSTRING(0x414243, 2, 1) AS a", ("oracle",), "binary value as an argument of SUBSTRING"),
    ("SELECT CAST(SUBSTRING(0x00000102, 3, 2) AS int) AS a", BOTH, "binary value as an argument of SUBSTRING"),
    ("SELECT v FROM STRING_SPLIT('a,b', ',') AS t(v) ORDER BY v", BOTH, "Msg 195"),
    ("SELECT t.v, t.[o x] FROM STRING_SPLIT('a,b', ',', 1) AS t(v, [o x])", BOTH, "Msg 195"),
    ("SELECT t.v FROM STRING_SPLIT('a,b', ',') AS t(v, o)", BOTH, "Msg 195"),
    ("SELECT f.id, t.v FROM fs f CROSS APPLY STRING_SPLIT(f.s, ',') AS t(v)", BOTH, "Msg 195"),
    ("SELECT a.x FROM (VALUES ('C001')) a(x) WHERE a.x IN (SELECT x FROM STRING_SPLIT('C001,C002', ',') AS s(x))", BOTH,
     "Msg 195"),
    ("SELECT TRANSLATE('a1b2', 12, 34) AS a", BOTH, "int as argument 2 of TRANSLATE"),
    ("SELECT TRANSLATE('a1b2', '12', 34) AS a", BOTH, "int as argument 3 of TRANSLATE"),
    ("SELECT CHARINDEX(0.50, 'x=0.50') AS b", BOTH, "argument 1 of CHARINDEX"),
    ("SELECT CHARINDEX(n, s) AS b FROM fs", BOTH, "int as argument 1 of CHARINDEX"),
    ("SELECT LEN(REPLICATE(CAST(s AS varchar(max)), 9000)) AS a FROM fs", ("oracle",), "at most 4000 bytes"),
    ("DECLARE @x varchar(max) = 'a'; SELECT REPLICATE(@x, 9000) AS a", ("oracle",), "has 9000 characters"),
]


@pytest.mark.parametrize("text, target, words", [(t, g, w) for t, targets, w in FUNCTION_REFUSALS for g in targets])
def test_text_function_refusals(text, target, words):
    refused = refusal(text, target)
    assert refused.code == "R25" and words in refused.message and refused.line == 1


@pytest.mark.parametrize("target", BOTH)
def test_a_number_argument_gives_no_internal_error(target):
    for text in ("SELECT REPLACE('a5', 5, 7) AS a", "SELECT STUFF('x=?', 3, 1, 0.50) AS a",
                 "SELECT CONCAT_WS(5, 'a', 'b') AS a"):
        assert "5" in sql(text, target)


def test_case_variants_are_single_characters_that_map_both_ways():
    assert tsql_strings.case_variants("a") == ["a", "A"] and tsql_strings.case_variants("É") == ["É", "é"]
    for char in "ß1-ıİſ":
        assert tsql_strings.case_variants(char) == [char]


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("call", [
    "JSON_VALUE('{\"a\":1}', 'strict $.b')", "JSON_QUERY('{\"a\":1}', 'lax $.a')", "JSON_VALUE(s, '$.a')",
    "JSON_VALUE('{\"a\":1}', '$.' + s)", "JSON_VALUE('not json', '$.a')", "JSON_VALUE('{\"a\":1}', 'a')",
    "JSON_VALUE('[1]', '$[0]')", "JSON_VALUE('{\"a\":true}', '$.a')", "JSON_VALUE('{\"a\":1.50}', '$.a')",
    "JSON_VALUE('{\"a\":NaN}', '$.a')", "JSON_VALUE('{\"a\":\"%s\"}', '$.a')" % ("x" * 4001),
    "JSON_VALUE(N'{\"a\":\"%s\"}', '$.a')" % ("😀" * 2001), "JSON_VALUE('{\"a\":\"A\\u0000B\"}', '$.a')"])
def test_json_functions_are_refused(call, target):
    refused = refusal("SELECT %s AS a FROM fs" % call, target)
    assert refused.code == "R25" and "JSON_" in refused.message


@pytest.mark.parametrize("statement", [
    "SELECT JSON_VALUE('{\"a\":\"\"}', '$.a') AS a", "SELECT ISNULL(JSON_VALUE('{\"a\":\"\"}', '$.a'), 'x') AS a",
    "SELECT CASE WHEN JSON_VALUE('{\"a\":\"\"}', '$.a') IS NULL THEN 1 ELSE 0 END AS a",
    "DECLARE @j nvarchar(max) = N'{\"a\":\"\"}'; SELECT COUNT(JSON_VALUE(@j, '$.a')) AS a"])
def test_an_empty_json_value_is_no_null_on_oracle(statement):
    assert refusal(statement, "oracle").code == "R25" and "''" in sql(statement, "postgres")


MEASURED_JSON = [
    ("JSON_VALUE('{\"a\":\"x\"}', '$.a')", "'x'"), ("JSON_VALUE('{\"a\":{\"b\":12}}', '$.a.b')", "'12'"),
    ("JSON_VALUE('{\"a\":1,\"a\":2}', '$.a')", "'1'"), ("JSON_VALUE('{\"a\":1}', 'lax $.a')", "'1'"),
    ("JSON_VALUE('{\"a\":{\"b\":1}}', '$.a')", "CAST(NULL AS"), ("JSON_VALUE('{\"a\":[1]}', '$.a')", "CAST(NULL AS"),
    ("JSON_VALUE('{\"a\":null}', '$.a')", "CAST(NULL AS"), ("JSON_VALUE('{\"a\":1}', '$.b')", "CAST(NULL AS"),
    ("JSON_VALUE('{\"a\":1}', '$.A')", "CAST(NULL AS"), ("JSON_VALUE('{\"a\":1}', '$.a.b')", "CAST(NULL AS"),
    ("TRY_CAST(JSON_VALUE('{\"d\":\"7\"}', '$.d') AS int)", "7"),
    ("TRY_CAST(JSON_VALUE('{\"d\":\"x\"}', '$.d') AS int)", "NULL"),
    ("JSON_VALUE('{\"a\":1}', '$.a') + 1", "1 + 1"), ("LEN(JSON_VALUE('{\"a\":\"%s\"}', '$.a'))" % ("x" * 4000), "4000"),
    ("LEN(JSON_VALUE(N'{\"a\":\"%s\"}', '$.a'))" % ("😀" * 2000), "4000"),
]


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("call, value", MEASURED_JSON)
def test_json_value_of_a_constant_is_its_value(call, value, target):
    found = tight("SELECT %s AS a" % call, target)
    assert value in found and "JSON" not in found, found
    assert found == tight("DECLARE @j nvarchar(99) = N'{\"z\":0}'; SELECT %s AS a" % call, target)


def for_xml(item, tail="", order=""):
    return "SELECT STUFF((SELECT %s FROM fs%s FOR XML PATH('')%s, 1, 1, '') AS a" % (item, order, tail or ")")


TYPED = ", TYPE).value('%s', '%s')"


def test_for_xml_paths_of_the_first_text_node():
    assert "NULLIF(" in sql(for_xml("',' + s", TYPED % ("(./text())[1]", "varchar(max)")), "postgres")
    assert "NULLIF(" not in sql(for_xml("',' + s", TYPED % (".", "nvarchar(MAX)")), "postgres")


def test_an_empty_for_xml_list_is_null():
    for path in (".", "(.)[1]", "(./text())[1]"):
        assert "NULLIF((" in tight(for_xml("'' + s", TYPED % (path, "varchar(max)")), "postgres")
    assert "NULLIF((" in tight(for_xml("s + ns"), "postgres")
    for item in ("',' + s", "ISNULL(s, 'a')", "(s + '/') + s", "n * 2", "CAST('13:45:10' AS time)"):
        assert "NULLIF(" not in sql(for_xml(item), "postgres"), item


def test_a_blank_for_xml_item_ends_with_an_entity():
    for target in BOTH:
        for item in ("s + s", "' ' + s", "(s + ' ')"):
            assert ", '^( *) $', '\\1&#x20;'" in " ".join(sql(for_xml(item), target).split()), item
        for text in (for_xml("', ' + s"), for_xml("s + ',' + s"), for_xml("i * 2"), for_xml("s", TYPED % (".", "varchar(9)"))):
            assert "&#x20;" not in sql(text, target), text


def test_a_for_xml_time_has_no_zero_fraction_and_another_fraction_raises():
    item = for_xml("CAST('13:45:10' AS time)")
    assert "TO_CHAR(TO_DATE('13:45:10', 'HH24:MI:SS'), 'HH24:MI:SS')" in tight(item, "oracle")
    assert "CAST(CAST(REPLACE(CAST(TIME '13:45:10' AS TEXT), '.', ' and the fraction ') AS TIME) AS TEXT)" \
        in tight(item, "postgres")


def test_for_xml_value_with_a_length_cuts_the_list():
    text = for_xml("',' + s", TYPED % (".", "varchar(5)"))
    assert "FROM 1 FOR 5)" in tight(text, "postgres") and ", 1, 5)" in tight(text, "oracle")


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("text", [
    for_xml("',' + s", TYPED % (".", "char(5)")), for_xml("',' + s", TYPED % (".", "int")),
    for_xml("',' + s", TYPED % ("(./text())[2]", "varchar(max)")), for_xml("s", TYPED % ("text()[1]", "varchar(max)")),
    for_xml("',' + MAX(s)"), for_xml("',' + CAST(ROW_NUMBER() OVER (ORDER BY id) AS varchar(9))"),
    for_xml("',' + s", order=" ORDER BY COUNT(*) OVER ()"), for_xml("f * 1"), for_xml("CAST(d AS money) + 0"),
    for_xml("CAST('2024-02-29 13:45' AS datetime2(0))"), for_xml("CAST('2024-02-29 13:45 +01:00' AS datetimeoffset)"),
])
def test_for_xml_refusals(text, target):
    assert refusal(text, target).code == "R31"


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("clause, text", [
    ("FOR JSON PATH", "FOR JSON is not supported"), ("FOR JSON AUTO, ROOT('r')", "FOR JSON is not supported"),
    ("FOR BROWSE", "FOR BROWSE is not supported"), ("FOR XML AUTO", "FOR XML is supported only as"),
    ("FOR XML PATH('o')", "FOR XML is supported only as"),
])
def test_a_for_clause_is_refused_by_its_name(clause, text, target):
    found = refusal("SELECT s FROM fs " + clause, target)
    assert found.code == "R31" and found.message.startswith(text), found.message


XML_METHODS = {
    "query": "SELECT s.query('/a') AS v FROM fs", "exist": "SELECT id FROM fs WHERE f.s.exist('/a') = 1",
    "value": "SELECT [s].[value]('(/a)[1]', 'int') AS v FROM fs",
    "nodes": "SELECT t.c FROM fs CROSS APPLY fs.s.nodes('/a') AS t(c)",
    "query of a subquery": "SELECT (SELECT s FROM fs WHERE id = 1).query('/a') AS v",
    "value of a CONVERT": "SELECT CONVERT(xml, '<a/>').value('(/a)[1]', 'int') AS v",
    "query of a FOR XML": "SELECT (SELECT s FROM fs FOR XML PATH(''), TYPE).query('/s') AS v",
}


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("schema", [True, False])
@pytest.mark.parametrize("name", sorted(XML_METHODS))
def test_an_xml_method_is_refused(name, schema, target):
    found = refusal(XML_METHODS[name], target, schema=schema)
    assert found.code == "R25" and "the xml method %s() has no translation" % name.split()[0] in found.message


@pytest.mark.parametrize("target", BOTH)
def test_a_method_of_a_value_is_refused_and_a_user_function_translates(target):
    assert "the method STAsText() of a value" in refusal("SELECT (SELECT s FROM fs).STAsText() AS v", target).message
    assert "the method Buffer() of a value" in refusal("SELECT dbo.shape(1).Buffer(2) AS v", target).message
    assert "dbo.value(1)" in sql("SELECT dbo.value(1) AS v", target)
    assert "app.dbo.query('x')" in sql("SELECT app.dbo.query('x') AS v", target)


def test_a_carriage_return_is_an_entity_in_the_text_form_only():
    assert "CHR(13), '&#x0D;')" in tight(for_xml("',' + s"), "postgres")
    assert "CHR(13), '&#x0D;')" in tight(for_xml("',' + s"), "oracle")
    assert "&#x0D;" not in sql(for_xml("CHAR(13) + s", TYPED % (".", "varchar(max)")), "postgres")


def test_a_nested_order_by_stays_in_its_query():
    text = for_xml("',' + (SELECT TOP 1 x.s FROM fs AS x ORDER BY x.id DESC)")
    assert "LIMIT 1 )" in sql(text, "postgres") and "'' ORDER BY" not in sql(text, "postgres")
    nested = for_xml("',' + STUFF((SELECT '/' + x.s FROM fs AS x ORDER BY x.id FOR XML PATH('')), 1, 1, '')")
    assert sql(nested, "postgres").count("STRING_AGG(") == 2


@pytest.mark.parametrize("target", BOTH)
def test_string_agg_of_an_aggregate_is_refused(target):
    refused = refusal("SELECT STRING_AGG(MAX(s), ',') AS a FROM fs", target)
    assert refused.code == "R25" and "Msg 130" in refused.message


@pytest.mark.parametrize("item, oracle, postgres", [
    ("CAST('13:45' AS time)", ", 7, '0')", "TO_CHAR(TIME '13:45:00', 'HH24:MI:SS.US\"0\"')"),
    ("CAST('2024-01-01 13:45:10 +08:00' AS datetimeoffset)", "'YYYY-MM-DD HH24:MI:SS.FF7 TZH:TZM'",
     "'YYYY-MM-DD HH24:MI:SS.US\"0\"'")])
def test_string_agg_of_a_time_or_an_offset_value_joins_its_text(item, oracle, postgres):
    text = "SELECT STRING_AGG(%s, ',') AS a FROM fs" % item
    assert oracle in sql(text, "oracle") and postgres in sql(text, "postgres")


@pytest.mark.parametrize("text", ["SELECT REVERSE(s) AS r, COUNT(*) AS n FROM fs GROUP BY REVERSE(s)",
                                  "SELECT REVERSE(MAX(s)) AS r FROM fs",
                                  "SELECT s FROM fs GROUP BY s HAVING REVERSE(s) = 'x'"])
def test_reverse_in_a_grouped_query_is_refused_on_oracle(text):
    assert "derived table" in refusal(text, "oracle").message
    assert "REVERSE(" in sql(text, "postgres")


@pytest.mark.parametrize("text", ["SELECT MAX(REVERSE(s)) AS r FROM fs", "SELECT REVERSE(s) AS r FROM fs",
                                  "SELECT s FROM fs WHERE REVERSE(s) LIKE 'a%' GROUP BY s",
                                  "SELECT REVERSE('ab') AS r, COUNT(*) AS n FROM fs GROUP BY s"])
def test_reverse_of_a_row_stays_on_oracle(text):
    assert "CONNECT BY LEVEL" in sql(text, "oracle")


@pytest.mark.parametrize("pattern, record", [
    ("N2", ("N", False, True, 1, 2, 0)), ("f0", ("F", True, False, 1, 0, 0)), ("D5", ("D", False, False, 5, 0, 0)),
    ("x4", ("X", True, False, 4, 0, 0)), ("#,##0.00", (None, False, True, 1, 2, 0)),
    ("0.##", (None, False, False, 1, 0, 2)), ("#,#", (None, False, True, 0, 0, 0)),
    ("0.0#", (None, False, False, 1, 1, 1)), ("#,##0,", (None, False, True, 1, 0, 0, 1)),
    ("0,,.0", (None, False, False, 1, 1, 0, 2)),
])
def test_number_patterns(pattern, record):
    assert tuple(tsql_number_format.parse_net_number_format(pattern)) == record + (0,) * (7 - len(record))


@pytest.mark.parametrize("pattern", [",0", "0.0#0", "0.#0", "N2 ", " 0", "0 ", "E2", "G",
                                     "0;(0)", "#0#", "0,0", ""])
def test_unsupported_number_patterns(pattern):
    assert tsql_number_format.parse_net_number_format(pattern) is None
    assert refusal("SELECT FORMAT(1234567, '%s') AS a" % pattern, "postgres").code == "R36"


FORMAT_FORMS = {
    "SELECT FORMAT(n, 'N0') AS a FROM fs": {"both": "'FM999,999,999,999,999,990'"},
    "SELECT FORMAT(CAST(n AS bigint), 'N0') AS a FROM fs": {"both": "'FM999,999,999,999,999,999,990'"},
    "SELECT FORMAT(CAST(d AS decimal(38,0)), '0') AS a FROM fs": {"both": "'FM" + "9" * 37 + "0'"},
    "SELECT FORMAT(CAST(d AS decimal(18,2)), 'N2') AS a FROM fs": {"both": "'FM999,999,999,999,999,990.00'"},
    "SELECT FORMAT(f, 'N2') AS a FROM ff": {"both": ">= 1000000000000000000 THEN"},
    "SELECT FORMAT(1234.5, 'N2', 'EN-us') AS a": {"both": "990.00'"},
    "SELECT FORMAT(CAST(1E18 AS float), 'N0') AS a": {"both": "'FM999,999,999,999,999,999,990'"},
    "SELECT FORMAT(CAST(1E20 AS float), 'N0') AS a": {"both": "'FM999,999,999,999,999,999,990'"},
    "SELECT FORMAT(CAST(1.2345678901234567E20 AS float), '0') AS a": {"both": "'FM999999999999999999990'"},
    "SELECT FORMAT(CAST(9.999999999999999E20 AS float), '0') AS a": {"both": "'FM9999999999999999999990'"},
    "SELECT FORMAT(-1E21, 'N0') AS a": {"postgres": "'FM999,999,999,999,999,999,999,990'"},
    "SELECT STR(1, 4999) AS a": {"postgres": "4999"},
    "SELECT FORMAT(1234567, '#,##0,') AS a": {"both": ("ROUND(( 1234567 ) * 0.001, 0) = 0", "990'")},
    "SELECT FORMAT(1234567, '0,,.0') AS a": {"both": "( 1234567 ) * 0.000001"},
    "SELECT FORMAT(-0.001, 'C') AS a": {"both": "WHEN ROUND(-0.001, 2) < 0 THEN"},
    "SELECT FORMAT(-0.001, 'N2') AS a": {"oracle": "TO_CHAR(ROUND(-0.001, 2),", "postgres": "TO_CHAR(-0.001,"},
    "SELECT FORMAT(-0.001, 'P0') AS a": {"oracle": "TO_CHAR(ROUND(( -0.001 ) * 100, 0),"},
    "SELECT FORMAT(CAST(d AS decimal(9,2)), 'N2') AS a FROM fs": {"oracle": "TO_CHAR(CAST(D AS NUMBER(9, 2)),"},
}


@pytest.mark.parametrize("text, target, fragments", cases(FORMAT_FORMS))
def test_format_and_str(text, target, fragments):
    out = sql(text, target)
    assert all(f in out for f in fragments), out


def test_format_of_a_wide_constant_float_has_no_run_time_guard():
    for target in BOTH:
        out = sql("SELECT FORMAT(CAST(1E18 AS float), 'N0') AS a", target)
        assert "CASE" not in out and "TO_CHAR(" in out, out
        assert ">= 1000000000000000000 THEN" in sql("SELECT FORMAT(f, 'N0') AS a FROM ff", target)


@pytest.mark.parametrize("text, target, code", [
    ("SELECT FORMAT(5, 'N2', '') AS a", "both", "R36"),
    ("SELECT FORMAT(5, 'N2', 'invariant') AS a", "both", "R36"),
    ("SELECT FORMAT(5, 'N2', 'en-US ') AS a", "both", "R36"),
    ("SELECT FORMAT(5, 'C', 'en-GB') AS a", "both", "R36"),
    ("SET LANGUAGE british; SELECT FORMAT(5, 'C') AS a", "both", "R36"),
    ("SELECT FORMAT(5, 'D70') AS a", "oracle", "R25"),
    ("SELECT FORMAT(CAST(99999999999999999999999999999 AS decimal(38,0)), 'N0') AS a", "both", "R25"),
    ("SELECT FORMAT(1E39, 'N0') AS a", "both", "R25"),
    ("SELECT STR(1, 8001) AS a", "both", "R25"),
    ("SELECT STR(1, 64) AS a", "oracle", "R25"),
])
def test_format_and_str_refusals(text, target, code):
    for name in BOTH if target == "both" else (target,):
        refused = refusal(text, name)
        assert refused.code == code and "internal" not in refused.message


LOB_FORMS = {
    "SELECT CAST(remarks AS char(10)) AS a FROM orders": "CAST(DBMS_LOB.SUBSTR(REMARKS, 10, 1) AS CHAR(10 CHAR))",
    "SELECT CAST(remarks AS varchar(10)) AS a FROM orders": "SELECT DBMS_LOB.SUBSTR(REMARKS, 10, 1) AS",
    "SELECT ISNULL(remarks, 'x') AS a FROM orders": "COALESCE(REMARKS, TO_CLOB('x'))",
    "SELECT CASE WHEN order_id = 1 THEN 'x' ELSE remarks END AS a FROM orders": "THEN TO_CLOB('x') ELSE REMARKS",
    "SELECT remarks FROM orders UNION ALL SELECT 'x'": "SELECT TO_CLOB('x')",
    "SELECT CASE WHEN order_id = 1 THEN remarks END AS a FROM orders": "THEN REMARKS END",
    "SELECT order_id FROM orders WHERE remarks = N'x'": "DBMS_LOB.COMPARE(",
    "SELECT order_id FROM orders WHERE LEFT(CAST(remarks AS nvarchar(4000)), 2) = 'x'": "DBMS_LOB.SUBSTR(",
    "SELECT order_id FROM orders WHERE LEN(remarks) = 2 AND LEFT(remarks, 2) LIKE 'a%'": "UPPER(SUBSTR(REMARKS",
}


@pytest.mark.parametrize("call", ["LEN(name)", "LEN(name) * 2", "LEFT(name, 2)", "RIGHT(p.name, 2)", "CONCAT(id, name)",
                                  "CONCAT_WS('-', id, name)"])
def test_a_translated_column_as_text_needs_the_odoo_profile(call):
    text = "SELECT %s AS a FROM w_pg AS p" % call
    refused = refusal(text, "postgres", "dml")
    assert refused.code == "R25" and "jsonb column name" in refused.message
    assert "name->>'en_US'" in sql(text, "postgres", "dml", profile="odoo").replace("p.", "").replace(" ->> ", "->>")
    assert "NAME" in sql(text, "oracle", "dml")


@pytest.mark.parametrize("text", LOB_FORMS)
def test_lob_values(text):
    assert LOB_FORMS[text] in sql(text, "oracle")


@pytest.mark.parametrize("text", [
    "SELECT order_id FROM orders WHERE LEFT(remarks, 4) = 'leap'",
    "SELECT order_id FROM orders WHERE UPPER(remarks) IN ('A', 'B')",
    "SELECT order_id FROM orders WHERE ISNULL(remarks, '') <> 'x'",
    "SELECT MAX(LEFT(remarks, 3)) AS a FROM orders", "SELECT COUNT(DISTINCT LEFT(remarks, 3)) AS a FROM orders",
    "SELECT DISTINCT LEFT(remarks, 3) AS a FROM orders", "SELECT COUNT(*) AS n FROM orders GROUP BY LEFT(remarks, 3)",
    "SELECT ROW_NUMBER() OVER (PARTITION BY LEFT(remarks, 3) ORDER BY order_id) AS n FROM orders",
    "SELECT LEFT(remarks, 3) AS a FROM orders UNION SELECT 'x'",
    "WITH c AS (SELECT remarks FROM orders) SELECT 1 AS a FROM c WHERE LEFT(c.remarks, 4) = 'leap'",
])
def test_a_lob_expression_is_compared_as_text_by_the_text_rules_only(text):
    refused = refusal(text, "oracle", text_rules=False)
    assert refused.code == "R25" and "nvarchar(4000)" in refused.message
    assert "TO_CHAR(" in sql(text, "oracle") and sql(text, "postgres")


def test_a_grouped_lob_column_is_not_read_again():
    text = "SELECT remarks, LEN(remarks) AS l, COUNT(*) AS n FROM orders GROUP BY remarks"
    refused = refusal(text, "oracle")
    assert refused.code == "R25" and "nvarchar(4000)" in refused.message
    assert sql(text, "postgres")


def test_a_lob_branch_keeps_the_output_name():
    out = sql("SELECT v.note FROM (SELECT note FROM customers UNION ALL SELECT remarks FROM orders) v", "oracle")
    assert "SELECT TO_CLOB(NOTE) AS NOTE FROM CUSTOMERS" in out


@pytest.mark.parametrize("text", [
    "SELECT ISNULL(x.c, N'-') AS v FROM (SELECT NCHAR(n) AS c FROM fs) AS x",
    "WITH c AS (SELECT NCHAR(n) AS c FROM fs) SELECT CASE WHEN 1 = 1 THEN c ELSE N'-' END AS v FROM c",
    "SELECT ISNULL((SELECT NCHAR(n) FROM fs WHERE id = 1), N'-') AS v",
    "SELECT ISNULL(MAX(NCHAR(n)), N'-') AS v FROM fs",
    "SELECT ISNULL(x.c, N'-') AS v FROM (SELECT 'a' AS c UNION ALL SELECT NCHAR(233)) AS x",
])
def test_a_text_beside_a_national_value_is_national(text):
    assert "TO_NCHAR('-')" in sql(text, "oracle")


def lob_schema(name):
    return json.loads(json.dumps(FIXTURE["funcs"]["oracle"]).replace('"REMARKS"', json.dumps(name)))


@pytest.mark.parametrize("name", ["a, b", "x FROM dual --", "ORDER"])
@pytest.mark.parametrize("text", ["SELECT DISTINCT [%s] FROM orders", "SELECT [%s] FROM orders GROUP BY [%s]"])
def test_the_name_of_a_grouped_lob_column_keeps_its_quotes(text, name):
    out = " ".join(translate(text.replace("%s", name), "oracle", schema=lob_schema(name)).sql.split())
    assert name not in out.replace('"%s"' % name, "").replace("ORDERS", "")


def constant(expression, target="postgres"):
    text = tight("SELECT %s AS v" % expression, target)
    return text[len("SELECT "):text.rindex(" AS ")]


LONG_TEXTS = [
    ("DECLARE @s varchar(max) = 'a'; SELECT @s + REPLICATE('b', 8000) AS v", "SELECT 'a' || REPEAT('b', 8000) AS v"),
    ("DECLARE @s nvarchar(max) = N'a'; SELECT @s + REPLICATE(N'b', 4000) AS v", "SELECT 'a' || REPEAT('b', 4000) AS v"),
    ("DECLARE @s varchar(max) = 'a'; SET @s = @s + REPLICATE('b', 8000); SELECT CONCAT(@s, 'c') AS v", None),
    ("DECLARE @s varchar(max) = 'a'; SELECT CONCAT(@s, REPLICATE('b', 8000)) AS v",
     "SELECT CONCAT('a', REPEAT('b', 8000)) AS v"),
    ("DECLARE @s varchar(max) = 'a'; SELECT COALESCE(@s, 'x') + REPLICATE('b', 8000) AS v", None),
    ("SELECT '%s' + 'bc' AS v" % ("y" * 8001), None), ("SELECT N'%s' + N'bc' AS v" % ("y" * 4001), None),
    ("SELECT CONCAT(N'%s', name) AS v FROM customers" % ("y" * 4001), None)]


@pytest.mark.parametrize("text, written", LONG_TEXTS)
def test_a_max_text_is_not_cut_on_postgres(text, written):
    found = sql(text, "postgres", "select")
    assert "LEFT(" not in found and (written is None or found == written)


def test_a_write_keeps_the_end_of_a_long_text():
    for text in ("UPDATE customers SET name = N'%s' + N'bc' WHERE customer_id = 1" % ("x" * 4001),
                 "DECLARE @s nvarchar(max) = N'x'; UPDATE customers SET name = @s + CAST(name AS nvarchar(4000)) "
                 "WHERE customer_id = 1"):
        assert "LEFT(" not in sql(text, "postgres", "dml", mode="write")


@pytest.mark.parametrize("expression, postgres", [
    ("(REPLICATE('ab', 4000) + 'a') + 'b'", "LEFT((LEFT(REPEAT('ab', 4000) || 'a', 8000)) || 'b', 8000)"),
    ("UPPER(REPLICATE('ab', 4000) + 'a') + 'b'", "LEFT(UPPER(LEFT(REPEAT('ab', 4000) || 'a', 8000)) || 'b', 8000)"),
    ("CONCAT(REPLICATE('ab', 4000), 'a') + 'b'", "LEFT(LEFT(CONCAT(REPEAT('ab', 4000), 'a'), 8000) || 'b', 8000)"),
    ("CONCAT(CONCAT(REPLICATE('ab', 4000), 'a'), 'b')",
     "LEFT(CONCAT(LEFT(CONCAT(REPEAT('ab', 4000), 'a'), 8000), 'b'), 8000)"),
    ("CONCAT_WS(REPLICATE('-', 3000), 'a', 'b', 'c', 'd')",
     "LEFT(CONCAT_WS(COALESCE(REPEAT('-', 3000), ''), 'a', 'b', 'c', 'd'), 8000)"),
    ("TRIM('a' FROM 'abc') + 'd'", "TRIM(BOTH 'aA' FROM 'abc') || 'd'")])
def test_each_concatenation_ends_at_the_limit_on_postgres(expression, postgres):
    assert constant(expression) == postgres


@pytest.mark.parametrize("source", [
    "SELECT REPLICATE('ab', 4000) + 'a' AS y", "SELECT REPLICATE('ab', 4000) AS y UNION ALL SELECT 'a'",
    "SELECT y FROM (SELECT CONCAT(REPLICATE('ab', 4000), 'a') AS y) AS e"])
def test_a_long_text_of_a_derived_table_ends_at_the_limit_on_postgres(source):
    text = sql("SELECT d.y + 'b' AS v FROM (%s) AS d" % source, "postgres")
    assert "SELECT LEFT(d.y || 'b', 8000) AS v FROM" in text


@pytest.mark.parametrize("expression, postgres", [
    ("REPLICATE('a', 9000)", "LEFT(REPEAT('a', 8000), 8000)"),
    ("REPLICATE(N'a', 5000)", "LEFT(REPEAT('a', 4000), 4000)"),
    ("REPLICATE(CAST('a' AS varchar(max)), 9000)", "REPEAT(CAST('a' AS TEXT), 9000)")])
def test_replicate_ends_at_the_limit_of_its_text_on_postgres(expression, postgres):
    assert constant(expression) == postgres


def test_replicate_of_a_max_text():
    text = "DECLARE @s varchar(max) = 'a'; SELECT REPLICATE(@s, 9000) AS v"
    assert sql(text, "postgres") == "SELECT REPEAT('a', 9000) AS v"
    assert "9000 characters" in refusal(text, "oracle").message


EMOJI = "\U0001F600"
UNITS = ("REGEXP_REPLACE(%s(REGEXP_REPLACE(%s, '([^\\u0001-\\uffff])', '\\1' || CHR(65535), 'g'), %d), "
         "'([^\\u0001-\\uffff])\\uffff', '\\1', 'g')")


@pytest.mark.parametrize("expression, postgres", [
    ("REPLICATE(N'xy', 1998) + N'%sxyxy'" % EMOJI, UNITS % ("LEFT", "REPEAT('xy', 1998) || '%sxyxy'" % EMOJI, 4000)),
    ("CONCAT(REPLICATE(N'xy', 1998), N'%sxyxy')" % EMOJI,
     UNITS % ("LEFT", "CONCAT(REPEAT('xy', 1998), '%sxyxy')" % EMOJI, 4000)),
    ("REPLICATE(N'xy', 1998) + N'xyxyxy'", "LEFT(REPEAT('xy', 1998) || 'xyxyxy', 4000)"),
    ("REVERSE(CAST(UPPER(N'%s') AS nchar(2)))" % EMOJI,
     "REVERSE(%s)" % UNITS % ("RPAD", "CAST(CAST(UPPER('%s') AS CHAR(2)) AS TEXT)" % EMOJI, 2)),
    ("REVERSE(CAST(N'%s' AS nchar(2)))" % EMOJI, "REVERSE('%s')" % EMOJI),
    ("REVERSE(CAST(N'%s' AS nchar(3)))" % EMOJI, "REVERSE('%s ')" % EMOJI),
    ("REVERSE(CAST(N'a' AS nchar(2)))", "REVERSE(RPAD(CAST(CAST('a' AS CHAR(2)) AS TEXT), 2))")])
def test_a_unicode_text_is_cut_and_padded_in_utf_16_units_on_postgres(expression, postgres):
    assert constant(expression) == postgres


@pytest.mark.parametrize("text, limit, kept", [
    ("\uFFFFa", 5, "\uFFFFa"), (EMOJI + "\uFFFFa", 5, EMOJI + "\uFFFFa"), (EMOJI + "\uFFFFa", 3, EMOJI + "\uFFFF"),
    ("a" + EMOJI + EMOJI + "b", 5, "a" + EMOJI + EMOJI), ("a" + EMOJI, 2, "a" + EMOJI)])
def test_the_utf_16_count_keeps_the_characters_of_the_text(text, limit, kept):
    counted, unit, removed, first = re.findall(r"'((?:\(\[|\\1)[^']*)'", UNITS)
    assert (unit, first) == (r"\1", r"\1") and UNITS.count("CHR(65535)") == 1
    cut = re.sub(counted, unit + "\uFFFF", text)[:limit]
    assert re.sub(removed, first, cut) == kept


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("value, code", [("0x3DD800DE", 0xD83D), ("0x4100", 65), ("0x2D4E", 0x4E2D)])
def test_unicode_of_a_binary_constant_is_its_first_unit(value, code, target):
    assert sql("SELECT UNICODE(%s) AS v" % value, target).startswith("SELECT %d AS " % code)


@pytest.mark.parametrize("target", BOTH)
@pytest.mark.parametrize("expression", ["'x' + CAST('6F9619FF-8B86-D011-B42D-00C04FC964FF' AS uniqueidentifier)",
                                        "name + customer_guid", "customer_guid + name", "'a' + name + customer_guid"])
def test_a_text_and_a_uniqueidentifier_have_no_sum(expression, target):
    found = refusal("SELECT %s AS v FROM customers" % expression, target, "query")
    assert found.code == "R25" and "Msg 402" in found.message
    assert sql("SELECT name + CAST(customer_guid AS varchar(36)) AS v FROM customers", target, "query")


CHAR_NULL = "CAST(NULL AS CHAR(5))"
WIDE_X = "RPAD(CAST(CAST('x' AS CHAR(2)) AS TEXT), 5)"


@pytest.mark.parametrize("form", ["COALESCE(%s, %s)", "CASE WHEN 1 = 1 THEN %s ELSE %s END", "IIF(1 = 1, %s, %s)",
                                  "CHOOSE(1, %s, %s)"])
def test_a_typed_null_takes_part_in_the_width_of_a_char_result(form):
    text = form % ("CAST('x' AS char(2))", "CAST(NULL AS char(5))")
    assert WIDE_X in constant(text + " + '|'")
    assert "CAST(CAST('x' AS CHAR(2 CHAR)) AS CHAR(5 CHAR))" in constant(text + " + '|'", "oracle")
    assert " ELSE 5 END" in constant("DATALENGTH(%s)" % text, "oracle") or "CHOOSE" in form
    text = form % ("CAST('x' AS char(2))", "CAST(NULL AS varchar(9))")
    assert "RPAD(CAST(CAST('x' AS CHAR(2)) AS TEXT), 2)" in constant(text + " + '|'")
    assert "CAST(CAST('x'" not in constant(text + " + '|'", "oracle")


@pytest.mark.parametrize("expression, form", [
    ("LEN(REPLACE(code, '0', REPLICATE('x', 2000)))", "NVL(LENGTH(RTRIM(CASE WHEN %s IS NULL THEN NULL ELSE "
     "REPLACE(TO_CLOB(CODE), '0', %s) END, ' ')), 0)"),
    ("REPLACE(code, '0', REPLICATE('x', 2000))", "TO_CHAR(CASE WHEN %s IS NULL THEN NULL ELSE REPLACE(TO_CLOB(CODE), "
     "'0', %s) END)")])
def test_oracle_replaces_in_a_clob_where_the_result_can_pass_4000_bytes(expression, form):
    filler = "REGEXP_REPLACE(RPAD('x', 2000, 'x'), 'x', 'x')"
    assert form % (filler, filler) in tight("SELECT %s AS v FROM customers" % expression, "oracle")
    assert "CLOB" not in tight("SELECT %s AS v FROM customers" % expression, "postgres")


@pytest.mark.parametrize("expression, lobs", [
    ("REPLACE(name, '&', '&amp;')", 0), ("REPLACE(name, 'a', 'b')", 0), ("REPLACE(name, 'abc', '')", 0),
    ("REPLACE('Item #', '#', name)", 0), ("REPLACE(code, '0', name)", 1), ("REPLACE(code, '0', email)", 1),
    ("REPLACE(REPLACE(name, 'a', REPLICATE('b', 300)), 'c', 'dddd')", 1)])
def test_oracle_replaces_in_a_varchar2_where_the_result_fits(expression, lobs):
    assert tight("SELECT %s AS v FROM customers" % expression, "oracle").count("TO_CLOB(") == lobs


def test_oracle_replaces_in_a_varchar2_where_the_lengths_are_not_known():
    assert "TO_CLOB" not in sql("SELECT REPLACE(a, 'x', b) AS v FROM t", "oracle", schema=False)
