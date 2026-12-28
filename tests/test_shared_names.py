"""The names that several rule modules share: one value for each constant, and the shared helpers."""

import ast
import json
import os
import re
import subprocess
import sys
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlglot
from sqlglot import exp

from tsql_translator import (_contract, tsql, tsql_arguments, tsql_base, tsql_binding, tsql_casts, tsql_convert,
                             tsql_date_text, tsql_date_values, tsql_dialects, tsql_facts, tsql_names, tsql_nodes,
                             tsql_outputs, tsql_owner, tsql_text, tsql_types, tsql_variable_folds)

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "static_checks"))

import owner_scan  # noqa: E402

T = tsql_base.T
PACKAGE = HERE.parent / "tsql_translator"
FACTS = json.loads((HERE.parent / "tools" / "tsql_target_facts.json").read_text(encoding="utf-8"))["targets"]
FUNCS = json.loads((HERE / "tsql_corpus" / "funcs.json").read_text(encoding="utf-8"))["cases"]
ONE_VALUE = ("ARITHMETIC", "CASTS", "COMPARISONS", "CULTURES", "INTEGER_TEXT", "INT_RANGES", "INT_TYPES", "MODES",
             "MONEY_RANGES", "MONEY_TRY_RANGE", "NUMBER_KINDS", "ORACLE", "POSTGRES", "PROFILES", "TEXT_TYPES")
TEXT_PART = r"N?'(?:[^']|'')*'|N?CHAR\(\d+\)"
FACT_CAST = re.compile(r"SELECT CONVERT\(varchar\(\d+\), (?:TRY_)?CAST\(((?:%s|[ +])+) AS (\w+(?:\([\d, ]+\))?)\)"
                       r"(?:, \d+)?\)" % TEXT_PART)
CORPUS_ROW = re.compile(r"SELECT (\d+), CAST\(((?:%s|[ +])+) AS n?varchar\(\d+\)\)" % TEXT_PART)
CORPUS_CAST = re.compile(r"TRY_CAST\(v AS (\w+(?:\([\d, ]+\))?)\)")


def parse(sql):
    return sqlglot.parse_one(sql, read=tsql_dialects.TsqlX)


def context(target="postgres", mode="read"):
    return tsql_base.RuleContext(target, mode, tsql.Options(), None)


def typed(name, dtype):
    return tsql_base.set_type(exp.column(name), dtype)


def constant_text(expression):
    out = []
    for part in re.findall(TEXT_PART, expression):
        code = re.fullmatch(r"N?CHAR\((\d+)\)", part)
        out.append(chr(int(code.group(1))) if code else part[part.index("'") + 1:-1].replace("''", "'"))
    return "".join(out)


def evidence(node):
    stack = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if "sql" in item and "result" in item:
                yield item["sql"], item["result"]
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)


def same_number(found, shown):
    return abs(found - Fraction(Decimal(shown))) <= abs(found) * Fraction(1, 10 ** 8)


def assigned_names():
    out = {}
    for path in sorted(PACKAGE.glob("*.py")):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            for target in node.targets if isinstance(node, ast.Assign) else ():
                if isinstance(target, ast.Name):
                    out.setdefault(target.id, []).append(path.name)
    return out


def test_a_shared_constant_has_one_definition():
    names = assigned_names()
    assert {name: names.get(name) for name in ONE_VALUE if len(names.get(name, ())) != 1} == {
        "MODES": ["_contract.py", "tsql_convert.py"]}
    assert tuple(tsql_convert.MODES) == _contract.MODES


def test_ranges_are_the_facts():
    names = {T.TINYINT: "tinyint", T.UTINYINT: "tinyint", T.SMALLINT: "smallint", T.INT: "int", T.BIGINT: "bigint"}
    assert tsql_base.INT_RANGES == {kind: tsql_facts.INTS[name] for kind, name in names.items()}
    assert set(tsql_base.INT_RANGES) == set(tsql_nodes.INT_RANK) == set(tsql_base.INT_TYPES)
    assert {kind: tuple(map(str, pair)) for kind, pair in tsql_base.MONEY_RANGES.items()} == {
        T.MONEY: ("-922337203685477.5808", "922337203685477.5807"), T.SMALLMONEY: ("-214748.3648", "214748.3647")}
    for kind, name in ((T.MONEY, "money"), (T.SMALLMONEY, "smallmoney")):
        assert tuple(map(Fraction, tsql_base.MONEY_RANGES[kind])) == tsql_facts.MONEYS[name]
        assert tsql_nodes.MONEY_TRY_RANGE[kind] == (name,) + tsql_base.MONEY_RANGES[kind]
        assert tsql_variable_folds.MONEY_LIMITS[kind] == tsql_base.MONEY_RANGES[kind][1]
    assert tsql_casts.MONEY_LITERAL_MAX == tsql_base.MONEY_RANGES[T.MONEY][1]
    assert [tsql_base.in_int_range(v) for v in (-2 ** 31 - 1, -2 ** 31, 2 ** 31 - 1, 2 ** 31)] == [
        False, True, True, False]


@pytest.mark.parametrize("text, real, name", [
    ("real", True, "real"), ("float(24)", True, "real"), ("float(25)", False, "float"), ("float", False, "float"),
    ("decimal(10,2)", False, "decimal"), ("varchar(20)", False, "varchar"), ("varbinary(5)", False, None)])
def test_is_real(text, real, name):
    dtype = tsql_base.build_type(text)
    assert tsql_base.is_real(dtype) is real
    assert tsql_casts.final_name(dtype) == name
    assert tsql_base.is_real(None) is False


@pytest.mark.parametrize("text, pair", [
    ("bit", (1, 0)), ("int", (10, 0)), ("bigint", (19, 0)), ("money", (19, 4)), ("decimal(9,3)", (9, 3)),
    ("float", None), ("varchar(5)", None)])
def test_ps_of(text, pair):
    assert tsql_types.ps_of(tsql_base.build_type(text)) == pair


@pytest.mark.parametrize("name", ["tsql", "tsql_dates", "tsql_dml", "tsql_edges", "tsql_expr", "tsql_query"])
def test_a_module_answers_for_its_own_names_only(name):
    module = sys.modules["tsql_translator." + name]
    assert type(module) is type(sys) and not hasattr(module, "__getattr__")
    with pytest.raises(AttributeError):
        module.no_such_name


def test_read_number_text_gives_the_measured_facts():
    count = 0
    for sql, result in evidence(FACTS):
        found = FACT_CAST.fullmatch(sql)
        if found is None or tsql_facts.target_parts(found.group(2))[0] not in tsql_facts.TEXT_ERRORS:
            continue
        value = tsql_facts.read_number_text(constant_text(found.group(1)), found.group(2))
        if isinstance(value, tsql_facts.Raise):
            assert result.startswith("NULL" if "TRY_CAST" in sql else "Msg %d:" % value.msg), sql
        else:
            assert same_number(value, result), sql
        count += 1
    assert count > 200


def test_read_number_text_gives_the_corpus_rows():
    count = 0
    for case in FUNCS:
        targets = CORPUS_CAST.findall(case["tsql"])
        texts = dict(CORPUS_ROW.findall(case["tsql"]))
        if not case["id"].startswith(("funcs/try_number", "funcs/x08_try_cast")) or not targets or not texts:
            continue
        for row in case["expect"]["mssql"]["rows"]:
            for target, shown in zip(targets, row[1:]):
                value = tsql_facts.read_number_text(constant_text(texts[row[0]]), target)
                if shown is None:
                    assert isinstance(value, tsql_facts.Raise), (case["id"], row)
                else:
                    assert same_number(value, shown), (case["id"], row)
                count += 1
    assert count > 500


@pytest.mark.parametrize("text, target, expected", [
    ("2147483648", "int", 248), ("5\n", "int", 245), ("9" * 5000, "bigint", 8115), ("x", "bigint", 8114),
    ("5\n", "float", 8114), ("-1e999999999", "float", 8115), ("3.5e38", "real", 8115), ("\tTRUE", "bit", 245),
    ("214748.3648", "smallmoney", 294), ("x", "smallmoney", 293), ("1e2", "money", 235)])
def test_read_number_text_errors(text, target, expected):
    assert tsql_facts.read_number_text(text, target) == tsql_facts.Raise(expected)


LONG_NUMBERS = """
import sys
if sys.argv[1] == "python":
    sys.modules["_decimal"] = None
from fractions import Fraction
from tsql_translator.tsql_facts import Raise, read_number_text as read
zeros, threes, nines = "0" * 5000, "3" * 5000, "9" * 5000
assert read(zeros + "7", "int") == 7
assert read("-" + zeros + "7.5", "decimal(10,1)") == Fraction(-15, 2)
assert read("0." + threes, "decimal(10,2)") == Fraction(33, 100)
assert read("0.00" + "4" + nines, "decimal(10,2)") == 0
assert read("0.00" + "5" + zeros, "decimal(10,2)") == Fraction(1, 100)
assert read("0." + threes, "money") == Fraction(3333, 10000)
assert read(zeros, "bit") == 0 and read(nines, "bit") == 1
assert read(nines, "decimal(38,0)") == Raise(8115) and read("-" + nines, "bigint") == Raise(8115)
"""


@pytest.mark.parametrize("module", ["c", "python"])
def test_a_text_of_thousands_of_digits_is_read_by_both_decimal_modules(module):
    subprocess.run([sys.executable, "-B", "-c", LONG_NUMBERS, module], check=True, cwd=HERE.parent,
                   env={**os.environ, "PYTHONPATH": str(HERE.parent)})


def test_read_number_text_of_another_type():
    assert tsql_facts.read_number_text("1", "varchar(5)") is None


def info_of(*columns):
    return SimpleNamespace(columns={name: SimpleNamespace(name=name, identity=identity) for name, identity in columns})


def test_insert_columns():
    info = info_of(("id", True), ("a", False), ("b", False))

    def names(sql, table=info):
        found = tsql_base.insert_columns(parse(sql), table)
        return found if found is None else [column and column.name for column in found]
    assert names("INSERT INTO t VALUES (1, 2)") == ["a", "b"]
    assert names("INSERT INTO t (B, id) VALUES (1, 2)") == ["b", "id"]
    assert names("INSERT INTO t (a, x) VALUES (1, 2)") == ["a", None]
    assert names("INSERT INTO t VALUES (1, 2)", None) is None
    assert names("INSERT INTO t (a) VALUES (1)", None) == [None]
    merge = parse("MERGE INTO t USING s ON t.id = s.id WHEN NOT MATCHED THEN INSERT (b, a) VALUES (1, 2);")
    insert = merge.find(exp.Insert)
    assert [column.name for column in tsql_base.insert_columns(insert, info)] == ["b", "a"]


def test_group_items():
    def items(text):
        group = parse("SELECT 1 FROM t GROUP BY " + text).args["group"]
        return [(item.sql(), total) for item, total in tsql_binding.group_items(group)]
    assert items("a, (b), c + 1") == [("a", False), ("b", False), ("c + 1", False)]
    assert items("a, ROLLUP(b, (c, d))") == [("a", False), ("b", True), ("c", True), ("d", True)]
    assert items("a, b WITH ROLLUP") == [("a", True), ("b", True)]
    assert items("GROUPING SETS ((a, b), CUBE(c), ())") == [("a", True), ("b", True), ("c", True)]


def test_table_info():
    known = object()
    catalogue = {(None, "dbo", "t"): known}
    schema = SimpleNamespace(failed=False, table=lambda *key: catalogue.get(key))
    rc = SimpleNamespace(schema=schema, table=lambda table: None)
    table = parse("SELECT 1 FROM dbo.t").find(exp.Table)
    assert tsql_base.table_info(rc, table) is known
    assert tsql_base.table_info(rc, exp.Schema(this=table.copy(), expressions=[])) is known
    assert tsql_base.table_info(rc, exp.column("t")) is None
    schema.failed = True
    assert tsql_base.table_info(rc, table) is None
    resolved = object()
    assert tsql_base.table_info(SimpleNamespace(schema=None, table=lambda table: resolved), table) is resolved


def test_format_culture():
    rc = context()
    node = exp.Null()
    assert tsql_base.format_culture(node, None, rc) == "us"
    assert tsql_base.format_culture(node, exp.Literal.string("EN-gb"), rc) == "gb"
    rc.session["language"] = "british"
    assert tsql_base.format_culture(node, None, rc) == "gb"
    assert tsql_base.format_culture(node, exp.Literal.string("en-US"), rc) == "us"
    for culture in (exp.Literal.string(""), exp.Literal.string("invariant"), exp.Literal.string(" en-us"),
                    exp.column("c")):
        with pytest.raises(tsql_base.RefuseError) as info:
            tsql_base.format_culture(node, culture, rc)
        assert info.value.id == "R36"


def test_from_parts():
    table = tsql_base.FROM_PARTS
    assert {name: parts.kind for name, parts in table.items() if parts.precision is not None} == \
        tsql_date_text.FROM_PARTS_KINDS
    assert {name: (parts.kind, parts.precision) for name, parts in table.items()
            if name in tsql_types.PARTS_PRECISION} == tsql_types.PARTS_PRECISION
    for name, parts in table.items():
        assert parts.precision in (None, len(parts.fields))
        if isinstance(name, str):
            assert tsql_arguments.ANONYMOUS_INT_PARAMETERS[name] == tuple(range(len(parts.fields)))
        else:
            assert tsql_arguments.INT_PARAMETERS[name] == parts.fields


def test_carry():
    old, new = exp.column("a"), exp.column("b")
    for position, key in enumerate(tsql_base.CARRIED):
        old.meta[key] = position
    old.meta["tsql_raw"] = True
    new.meta["tsql_slot"] = "kept"
    assert tsql_base.carry(old, new) is new
    assert new.meta == {"tsql_assign_pending": 0, "tsql_slot": "kept", "tsql_v01_real": 2}


@pytest.mark.parametrize("sql, leaves, merges", [
    ("SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3", ["1", "2", "3"], False),
    ("SELECT 1 UNION ALL (SELECT 2 UNION SELECT 3)", ["1", "2", "3"], True),
    ("(SELECT 1) EXCEPT SELECT 2", ["1", "2"], True), ("SELECT 1 INTERSECT SELECT 2", ["1", "2"], True),
    ("SELECT 1", ["1"], False)])
def test_set_leaves(sql, leaves, merges):
    query = parse(sql)
    assert [leaf.expressions[0].sql() for leaf in tsql_binding.set_leaves(query)] == leaves
    assert tsql_binding.merges_rows(query) is merges


def test_set_leaves_of_an_aliased_subquery():
    query = parse("SELECT * FROM (SELECT 1 AS a UNION SELECT 2) d").args["from_"].this
    assert tsql_binding.set_leaves(query) == [query] and not tsql_binding.merges_rows(query)
    assert len(tsql_binding.set_leaves(query, aliased=True)) == 2


def test_set_leaves_of_a_long_chain():
    query = parse("SELECT 0")
    for number in range(1, 3000):
        query = exp.Union(this=query, expression=exp.select(str(number)), distinct=False)
    leaves = tsql_binding.set_leaves(query)
    assert len(leaves) == 3000 and leaves[0].sql() == "SELECT 0" and leaves[-1].sql() == "SELECT 2999"


@pytest.mark.parametrize("sql, names", [
    ("SELECT * FROM a LEFT JOIN (b JOIN c ON b.x = c.x) ON a.x = b.x JOIN d ON 1 = 1", "a b:LEFT c: d:"),
    ("SELECT * FROM a JOIN b JOIN c ON b.x = c.x ON a.x = b.x JOIN d ON 1 = 1", "a b: c: d:"),
    ("SELECT * FROM (a FULL JOIN b ON 1 = 1) JOIN c ON 1 = 1", "a b:FULL c:"),
    ("SELECT * FROM a CROSS APPLY (SELECT 1 AS k) z, e", "a z: e:"),
    ("SELECT * FROM ((SELECT 1 AS k) s JOIN b ON 1 = 1)", "s b:"),
    ("UPDATE t SET x = 1 FROM t JOIN u ON 1 = 1", "t u:"), ("SELECT 1", "")])
def test_joined_relations(sql, names):
    found = tsql_binding.joined_relations(parse(sql))
    assert " ".join(relation.alias_or_name + ("" if join is None else ":" + (join.side or ""))
                    for relation, join in found) == names


def test_to_binary():
    for target, real, text in (("oracle", False, "TO_BINARY_DOUBLE(a)"), ("oracle", True, "TO_BINARY_FLOAT(a)"),
                               ("postgres", False, "CAST(a AS DOUBLE PRECISION)"),
                               ("postgres", True, "CAST(a AS REAL)")):
        assert tsql_nodes.to_binary(exp.column("a"), context(target), real).sql(target) == text


@pytest.mark.parametrize("call, kinds", [
    ("to_binary(v, rc)", ["cast", "fn:TO_BINARY_DOUBLE"]),
    ("to_binary(v, rc, True)", ["cast", "fn:TO_BINARY_FLOAT"]),
    ("to_binary(v, rc, real=False)", ["cast", "fn:TO_BINARY_DOUBLE"]),
    ("to_binary(v, rc, real=small)", ["cast", "fn:TO_BINARY_DOUBLE", "fn:TO_BINARY_FLOAT"])])
def test_owner_scan_counts_to_binary(call, kinds):
    assert ("tsql_nodes.py", "to_binary") in tsql_owner.HELPERS
    assert owner_scan.call_kinds(ast.parse(call).body[0].value, tsql_owner.CONVERSION_FUNCTIONS) == kinds


@pytest.mark.parametrize("sql, width", [
    ("REPLACE(a, '-', '')", 8000), ("REPLACE(n, '-', '')", 4000), ("REPLACE(m, '-', '')", "max"),
    ("REPLICATE(a, 3)", 60), ("REPLICATE(a, i)", 8000), ("STUFF(a, 1, 1, 'zz')", 21), ("STUFF(a, i, 1, 'zz')", 8000),
    ("UPPER(a)", 20), ("LEFT(a, 5)", 5), ("a", 20)])
def test_result_text_width(sql, width):
    node = parse("SELECT " + sql).expressions[0]
    types = {"a": "varchar(20)", "n": "nvarchar(20)", "m": "varchar(max)", "i": "int"}
    for column in list(node.find_all(exp.Column)):
        tsql_base.set_type(column, types[column.name])
    assert tsql_types.result_text_width(node) == width


@pytest.mark.parametrize("target, types, written", [
    ("postgres", ("varchar(5000)", "varchar(5000)"), "LEFT(a || b, 8000)"),
    ("postgres", ("varchar(5000)", "nvarchar(10)"),
     "REGEXP_REPLACE(LEFT(REGEXP_REPLACE(a || b, '([^\\u0001-\\uffff])', '\\1' || CHR(65535), 'g'), 4000), "
     "'([^\\u0001-\\uffff])\\uffff', '\\1', 'g')"),
    ("postgres", ("varchar(5000)", "varchar(3000)"), None), ("postgres", ("varchar(5000)", "varchar(max)"), None),
    ("oracle", ("varchar(5000)", "varchar(5000)"), None)])
def test_concat_cut(target, types, written):
    parts = [typed("a", types[0]), typed("b", types[1])]
    chain = tsql_nodes.dpipe([part.copy() for part in parts])
    cut = tsql_text.concat_cut(chain, parts, context(target))
    assert cut is chain if written is None else cut.sql("postgres") == written


@pytest.mark.parametrize("sql, items", [
    ("SELECT * FROM (SELECT 1 AS a, 2 AS b) s", "a, b"), ("SELECT s.* FROM (SELECT 1 AS a, 2 AS b) s", "s.a, s.b"),
    ("SELECT * FROM (SELECT 1 AS a) s CROSS JOIN (SELECT 2 AS b) u", "s.a, u.b"), ("SELECT * FROM t", None)])
def test_expand_star(sql, items):
    select = parse(sql)
    for late in (False, True):
        found = tsql_outputs.expand_star(select.expressions[0], select, context(), late)
        assert (found if found is None else ", ".join(node.sql() for node in found)) == items
        assert all(node.meta_get("nid") == (-1 if late else None) for node in found or ())


def test_d14_sides():
    rc = context("oracle")
    grid, fine, day = typed("a", "datetime"), typed("b", "datetime2(7)"), typed("c", "date")
    assert tsql_date_values.d14_sides(grid, fine, rc) == (grid, fine)
    assert tsql_date_values.d14_sides(fine, grid, rc) == (grid, fine)
    assert tsql_date_values.d14_sides(grid, day, rc) is None and tsql_date_values.d14_sides(fine, fine, rc) is None


def test_user_ref():
    node = exp.column("a")
    assert not tsql_names._ours(None) and not tsql_names._ours(node)
    node.meta.update({"nid": 7, "tsql_rule_made": True})
    assert not tsql_names._ours(node)
    node.meta[tsql_names.USER_REF] = True
    assert tsql_names._ours(node)
    node.meta["tsql_raw"] = True
    assert not tsql_names._ours(node)
