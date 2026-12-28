import json
from pathlib import Path

import pytest
from sqlglot import exp

from tsql_translator import tsql, tsql_base, tsql_date_nodes, tsql_schema
from tsql_translator._contract import MAX_BYTES

CORPUS = Path(__file__).resolve().parent / "tsql_corpus"
FIXTURE = json.loads((CORPUS / "schema_fixture.json").read_text(encoding="utf-8"))["catalogues"]
TARGETS = ("oracle", "postgres")
SCHEMAS = {(category, target): tsql_schema.build(FIXTURE[category][target])
           for category in ("dates", "funcs") for target in TARGETS}
both = pytest.mark.parametrize("target", TARGETS)
MOST_NODES = 250_000
DEPTHS = (2, 3, 4, 6, 8, 12, 20, 30, 40)

DATES = {
    "float": ("dt", "CAST(CAST(%s AS float) AS datetime)"),
    "text": ("label", "TRY_CAST(CAST(%s AS varchar(30)) AS date)"),
    "text and style": ("dt", "CONVERT(datetime, CONVERT(varchar(30), %s, 121), 121)"),
    "datetime2": ("dt", "CAST(CAST(%s AS datetime2(3)) AS datetime)"),
    "smalldatetime": ("dt", "CAST(CAST(%s AS smalldatetime) AS datetime)"),
    "time": ("dt", "CAST(CAST(%s AS time(3)) AS datetime)"),
    "datetimeoffset": ("dt", "CAST(CAST(%s AS datetimeoffset(3)) AS datetime2(2))"),
    "minus": ("dt", "%s - dt"),
    "plus a number": ("dt", "%s + 0.1"),
    "DATEADD month": ("dt", "DATEADD(month, 1, %s)"),
    "DATEADD and DATEDIFF": ("dt", "DATEADD(day, DATEDIFF(day, 0, %s), 0)"),
    "EOMONTH": ("dt", "EOMONTH(%s, 1)"),
    "DATETRUNC": ("dt", "DATETRUNC(week, %s)"),
    "DATEFROMPARTS": ("dt", "DATEFROMPARTS(YEAR(%s), 2, 1)"),
}
VALUES = {
    "float to text": ("s", "TRY_CAST(TRY_CAST(%s AS float) AS varchar(20))"),
    "money": ("s", "CAST(CAST(%s AS money) AS varchar(20))"),
    "RIGHT": ("s", "RIGHT(%s, 4)"),
    "REPLACE": ("s", "REPLACE(%s, s, 'b')"),
    "SOUNDEX": ("s", "SOUNDEX(%s)"),
    "ISNUMERIC": ("s", "CAST(ISNUMERIC(%s) AS varchar(3))"),
}


def nested(first, form, depth):
    for _ in range(depth):
        first = form % first
    return first


def run(statement, target, category):
    return tsql.translate(statement, tsql.Context(target, "read", SCHEMAS[category, target], tsql.Options()))


@pytest.fixture
def nodes(monkeypatch):
    made = [0]
    original = exp.Expression.__init__

    def counted(self, **args):
        made[0] += 1
        assert made[0] <= MOST_NODES
        original(self, **args)

    monkeypatch.setattr(exp.Expression, "__init__", counted)
    return made


def outcome(statement, target, category):
    result = run(statement, target, category)
    if result.ok:
        assert len(result.sql.encode("utf-8")) <= MAX_BYTES
        return "ok"
    return result.refusal.id


@both
@pytest.mark.parametrize("name", DATES)
def test_a_nested_date_translates_or_is_refused_with_little_work(name, target, nodes):
    found = []
    for depth in DEPTHS:
        nodes[0] = 0
        found.append(outcome("SELECT %s AS v FROM calendar" % nested(*DATES[name], depth), target, "dates"))
    assert found[-1] == "R51" and found == sorted(found, reverse=True)


@both
@pytest.mark.parametrize("depth", [2, 4, 8, 20, 40])
@pytest.mark.parametrize("name", VALUES)
def test_a_nested_number_or_text_translates_or_is_refused_with_little_work(name, depth, target, nodes):
    found = outcome("SELECT %s AS v FROM fs" % nested(*VALUES[name], depth), target, "funcs")
    assert found in ("ok", "R51")


@both
@pytest.mark.parametrize("form", [" - dt", " + 0.1"])
def test_a_chain_of_date_arithmetic_is_refused_with_little_work(form, target, nodes):
    found = [outcome("SELECT dt%s AS v FROM calendar" % (form * length), target, "dates")
             for length in (2, 4, 10, 40, 200)]
    assert found == ["ok", "ok", "R51", "R51", "R51"]


APPLIED = {"%(x)s.i + %(x)s.i": ["ok", "ok", "R51", "R51"], "%(x)s.i + 1": ["ok", "ok", "R51", "R51"]}


@pytest.mark.parametrize("form", APPLIED)
def test_a_chain_of_applies_in_a_recursive_member_is_refused_with_little_work(form, nodes):
    found = []
    for length in (2, 4, 8, 12):
        nodes[0] = 0
        applies = " ".join("CROSS APPLY (SELECT %s AS i) x%d" % (form % {"x": "x%d" % (i - 1)}, i)
                           for i in range(1, length))
        found.append(outcome("WITH r AS (SELECT 1 AS n UNION ALL SELECT x%d.i FROM r CROSS APPLY (SELECT r.n + 1 AS i) "
                             "x0 %s WHERE r.n < 2) SELECT n FROM r" % (length - 1, applies), "oracle", "dates"))
    assert found == APPLIED[form]


@both
def test_the_columns_of_a_wide_statement_count_together(target, nodes):
    form = nested("dt", "CAST(CAST(%s AS datetime2(3)) AS datetime)", 3)
    for columns, expected in ((2, "ok"), (100, "R51")):
        items = ", ".join("%s AS c%d" % (form, i) for i in range(columns))
        assert outcome("SELECT %s FROM calendar" % items, target, "dates") == expected


@both
def test_a_chain_of_copied_variables_names_the_variable(target, nodes):
    statement = "DECLARE @a int = (SELECT MAX(n) FROM fs); %sSELECT @a AS v" % ("SET @a = @a * @a; " * 20)
    result = run(statement, target, "funcs")
    assert result.refusal.id == "R51" and "copies of the value of @a" in result.refusal.message


@both
@pytest.mark.parametrize("last", ["SELECT %s", "DECLARE @b int; SET @b = %s; SELECT @b AS v",
                                  "DECLARE @b int; SELECT @b = %s FROM fs WHERE n = 1; SELECT @b AS v"])
def test_the_copies_of_a_variable_stop_before_all_of_them_are_in_the_tree(last, target, nodes):
    statement = "DECLARE @a int = (SELECT 1); " + "SET @a = @a + @a + @a + @a; " * 4
    items = ", ".join("@a AS c%d" % i for i in range(1000)) if last.startswith("SELECT") else " + ".join(["@a"] * 1000)
    result = run(statement + last % items, target, "funcs")
    assert result.refusal.id == "R51" and "copies of the value of @a" in result.refusal.message


def test_the_size_counts_a_value_at_each_of_its_places():
    value = exp.column("order_date")
    single = tsql_base.written_size(value)
    twice = tsql_date_nodes._node(["GREATEST(", value, ", ", value, ")"], atomic=True)
    assert single == len("order_date") and tsql_base.written_size(twice) == len("GREATEST(, )") + 2 * single
    again = tsql_date_nodes._node([twice, " + ", twice, " + ", twice], atomic=True)
    assert tsql_base.written_size(again) == 3 * tsql_base.written_size(twice) + len(" +  + ")


@both
@pytest.mark.parametrize("item", ["CAST(dt AS float)", "DATEADD(month, 1, dt)", "TRY_CAST(label AS datetime)",
                                  "ISNULL(label, 'x') + label", "CASE WHEN label IN ('a', 'b') THEN 1 ELSE 0 END"])
def test_the_size_is_never_more_than_the_text(item, target, monkeypatch):
    sizes = []
    original = tsql.written_size
    monkeypatch.setattr(tsql, "written_size", lambda root: sizes.append(original(root)) or sizes[-1])
    result = run("SELECT %s AS v FROM calendar" % item, target, "dates")
    assert result.ok and len(sizes) == 1 and 0.3 * len(result.sql) < sizes[0] <= len(result.sql)


def test_a_text_node_over_the_limit_is_refused_when_it_is_made():
    value = exp.column("x" * 1000)
    tsql_date_nodes._node([value] * 200)
    with pytest.raises(tsql_base.RefuseError) as found:
        tsql_date_nodes._node([value] * 300)
    assert found.value.id == "R51"


def test_copies_outside_a_translation_have_no_limit():
    value = exp.column("x" * (2 * tsql_base.GROWTH_LIMIT))
    assert value.copy() == value
    with tsql_base.walks(), pytest.raises(tsql_base.RefuseError):
        value.copy()


def test_the_kept_conditions_of_a_value_are_shared_by_its_copies():
    statement = nested("s", "REPLICATE(%s, n)", 3)
    with tsql_base.walks():
        node = exp.Anonymous(this="F")
        node.meta["tsql_null_when"] = tsql_base.Kept([exp.column("a")])
        assert node.copy().meta["tsql_null_when"] is node.meta["tsql_null_when"]
    assert run("SELECT %s + 'x' AS v FROM fs" % statement, "oracle", "funcs").ok
