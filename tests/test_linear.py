"""The pre-pass does linear work: 4 times the edits of one kind take less than 8 times the time.

Each kind of edit that the pre-pass makes (and that its position map records) is built N times and 4N times into one
text; N is large enough that the pre-pass of the N text takes more than 20 ms of CPU time of the thread. The best of
3 runs is compared, so a quadratic step (16 times) is over the wide limit. The column and length of a refusal after
many GO lines are measured the same way. A time over the limit is a warning, and a failure only with
TSQL_TRANSLATOR_TIMING=1 (tests/time_limits.py); the rule that ran and the span are always checked.

A long CASE, COALESCE and + chain is translated whole. There the calls of the functions that type a node are counted:
4 times the size with 8 times the calls is always a failure.
"""

import cProfile
import collections
import re
import time
from decimal import Decimal

import pytest
import time_limits
from sqlglot import exp

import tsql_translator
from tsql_translator import tsql, tsql_batch, tsql_date_text, tsql_facts, tsql_schema, tsql_write_values
from tsql_translator.tsql_base import RuleContext, node_depth

KINDS = {
    "B09 joins in one string": ("read", lambda n: "SELECT '" + "a\\\n" * n + "b' AS x"),
    "B09 joined strings": ("read", lambda n: "SELECT " + ", ".join("'a\\\nb' AS x%d" % i for i in range(n))),
    "B08 money literals": ("read", lambda n: "SELECT " + ", ".join("$%d AS m%d" % (i, i) for i in range(n))),
    "B12 splits": ("read", lambda n: "".join("SELECT %d AS a\n" % i for i in range(n))),
    "B02 quoted texts": ("read", lambda n: "SET QUOTED_IDENTIFIER OFF;\nSELECT "
                         + ", ".join('"t%d" AS c%d' % (i, i) for i in range(n))),
    "B02 SET options": ("read", lambda n: "SET STATISTICS IO ON;\n" * n + "SELECT 1 AS a"),
    "B02 isolation levels": ("read", lambda n: "SET TRANSACTION ISOLATION LEVEL READ COMMITTED;\n" * n
                             + "SELECT 1 AS a"),
    "B05 index hints": ("read", lambda n: "SELECT a FROM t0 WITH (INDEX = 1)"
                        + "".join(" JOIN t%d WITH (INDEX = 1) ON 1 = 1" % i for i in range(n))),
    "B06 query hints": ("read", lambda n: "SELECT 1 AS a OPTION (USE HINT ('X'));\n" * n),
    "B11 compound assignments": ("read", lambda n: "DECLARE @q int = 0;\n" + "SET @q += 1;\n" * n + "SELECT @q AS q"),
    "B11 with money literals": ("read", lambda n: "DECLARE @q money = 0;\n" + "SET @q += $1;\n" * n
                                + "SELECT @q AS q"),
    "M10 DELETE FROM FROM": ("write", lambda n: "DELETE FROM t FROM t;\n" * n),
    "K06 DEFAULT FOR": ("write", lambda n: "".join("ALTER TABLE t ADD CONSTRAINT d%d DEFAULT 0 FOR c;\n" % i
                                                  for i in range(n))),
    "M04 OUTPUT": ("write", lambda n: "DELETE FROM t OUTPUT deleted.a WHERE a = 1;\n" * n),
    "K04 CLUSTERED": ("write", lambda n: "".join("CREATE TABLE t%d (a int PRIMARY KEY CLUSTERED);\n" % i
                                                for i in range(n))),
    "K01 real columns": ("write", lambda n: "CREATE TABLE t (" + ", ".join("c%d real" % i for i in range(n)) + ")"),
    "D07 weekday": ("read", lambda n: "SELECT " + ", ".join("DATEPART(w, d) AS w%d" % i for i in range(n))),
    "D18 FORMAT": ("read", lambda n: "SELECT " + ", ".join("FORMAT(d, 'yyyy-MM-dd') AS f%d" % i for i in range(n))),
    "S14 FOR XML value": ("read", lambda n: "SELECT " + ", ".join(
        "(SELECT ',' + name FROM t FOR XML PATH(''), TYPE).value('.', 'nvarchar(max)') AS v%d" % i
        for i in range(n))),
    "X05 CAST AS real": ("read", lambda n: "SELECT " + ", ".join("CAST(x AS real) AS r%d" % i for i in range(n))),
    "B01 GO lines": ("read", lambda n: "GO\n" * n + "SELECT 1 AS a"),
}


LONG_CONDITIONS = {
    "OR": lambda n: "SELECT id FROM t WHERE " + " OR ".join("id = %d" % i for i in range(n)),
    "AND": lambda n: "SELECT id FROM t WHERE " + " AND ".join("id <> %d" % i for i in range(n)),
    "IN": lambda n: "SELECT id FROM t WHERE id IN (%s)" % ", ".join(str(i) for i in range(n)),
}


SCHEMAS = {
    "oracle": {"kind": "oracle", "home": "ORCL", "account": "APP", "objects": [
        {"db": "ORCL", "owner": "APP", "name": "T", "type": "TABLE", "columns": [
            {"name": "A", "data_type": "NUMBER(9)"}, {"name": "D", "data_type": "NUMBER(10,2)"},
            {"name": "S", "data_type": "VARCHAR2(20)"}]}]},
    "postgres": {"kind": "postgres", "tables": [
        {"name": "t", "columns": [{"name": "a", "type": "integer"}, {"name": "d", "type": "numeric(10,2)"},
                                  {"name": "s", "type": "varchar(20)"}]}]}}
LONG_EXPRESSIONS = {
    "searched CASE": lambda n: "CASE%s END" % "".join(" WHEN a = %d THEN 'r%d'" % (i, i) for i in range(n)),
    "simple CASE": lambda n: "CASE a%s END" % "".join(" WHEN %d THEN 'r%d'" % (i, i) for i in range(n)),
    "COALESCE": lambda n: "COALESCE(s, %s)" % ", ".join("'t%d'" % i for i in range(n)),
    "+ of texts": lambda n: " + ".join(["s"] * n),
    "+ of numbers": lambda n: " + ".join(["d"] * n),
}


def _best(work, runs=3):
    """The best CPU time of the thread of ``runs`` runs of ``work`` and the result of the last one."""
    best = None
    for _ in range(runs):
        started = time.thread_time()
        result = work()
        spent = time.thread_time() - started
        best = spent if best is None else min(best, spent)
    return best, result


def _prepass(text, mode):
    """The rules that the pre-pass of ``text`` applied."""
    rc = RuleContext("postgres", mode, tsql.Options(), None)
    tsql_batch.prepass(text, rc)
    return rc.rules


def _linear(make, work):
    """N and the times of ``work`` for the texts of N and 4N; the result of the N text."""
    n = 250
    while True:
        once, result = _best(lambda: work(make(n)))
        if once > 0.02 or n >= 2 ** 18:
            break
        n *= 2
    four, _ = _best(lambda: work(make(4 * n)))
    return n, once, four, result


def _within_eight_times(name, n, once, four):
    """The time of the 4N text against 8 times the time of the N text (tests/time_limits.py)."""
    name = "%s: N=%d %.1f ms, 4N %.1f ms (%.1f times)" % (name, n, once * 1000, four * 1000, four / once)
    assert time_limits.within(name, four * 1000, 8 * once * 1000), name


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_prepass_work_is_linear(kind):
    mode, make = KINDS[kind]
    n, once, four, rules = _linear(make, lambda text: _prepass(text, mode))
    assert kind.split()[0] in rules, rules
    _within_eight_times(kind, n, once, four)


@pytest.mark.parametrize("kind", sorted(LONG_CONDITIONS))
def test_a_long_condition_is_linear(kind):
    make, n = LONG_CONDITIONS[kind], 2500
    once, _ = _best(lambda: tsql_translator.translate(make(n), "postgres"), 1)
    four, result = _best(lambda: tsql_translator.translate(make(4 * n), "postgres"), 1)
    assert " ".join(result.sql.split()) == make(4 * n).replace("(", "( ").replace(")", " )")
    _within_eight_times(kind, n, once, four)


def _translate(expression, target, schema=True):
    context = tsql.Context(target, "read", tsql_schema.build(SCHEMAS[target]) if schema else None)
    return tsql.translate("SELECT %s AS v FROM t" % expression, context)


def _counted(run, *arguments):
    profile = cProfile.Profile()
    result = profile.runcall(run, *arguments)
    calls = collections.Counter()
    for entry in profile.getstats():
        calls[getattr(entry.code, "co_name", None)] += entry.callcount
    return calls, result


def _calls(expression, target, schema=True):
    return _counted(_translate, expression, target, schema)


@pytest.mark.parametrize("target", tsql.TARGETS)
@pytest.mark.parametrize("kind", LONG_EXPRESSIONS)
def test_a_long_expression_is_linear(kind, target):
    make, n = LONG_EXPRESSIONS[kind], 50
    (once, _), (four, result) = _calls(make(n), target), _calls(make(4 * n), target)
    assert result.ok and "W19" not in {note.id for note in result.warnings}, (result.refusal, result.warnings)
    for name in ("kind_of", "_v01_tsql_kind") if kind.startswith("+") else ("kind_of",):
        assert 0 < four[name] < 8 * once[name], (name, once[name], four[name])
    (once, _), (four, _) = (_best(lambda: _translate(make(size), target)) for size in (n, 4 * n))
    _within_eight_times("%s on %s" % (kind, target), n, once, four)


@pytest.mark.parametrize("target", tsql.TARGETS)
@pytest.mark.parametrize("schema", (True, False))
def test_each_node_of_a_chain_is_typed_a_fixed_number_of_times(schema, target):
    once, four = (_calls(LONG_EXPRESSIONS["+ of texts"](n), target, schema)[0]["sql_type"] for n in (15, 60))
    assert 0 < four < 8 * once, (once, four)


def test_the_blanks_of_nested_values_are_read_a_fixed_number_of_times():
    def read(n):
        nested = "ISNULL(" * n + "s" + ", '')" * n
        calls, result = _calls("CASE WHEN %s = 'a' THEN 1 ELSE 0 END" % nested, "oracle")
        assert result.ok, result.refusal
        return calls["literal_text"] + calls["iter_expressions"]

    once, four = read(6), read(24)
    assert 0 < four < 8 * once, (once, four)


GUIDS = {"kind": "oracle", "home": "ORCL", "account": "APP", "objects": [
    {"db": "ORCL", "owner": "APP", "name": "T", "type": "TABLE", "columns": [
        {"name": "U", "data_type": "RAW(16)", "tsql_type": "uniqueidentifier"}]}]}


@pytest.mark.parametrize("item", ["u", "*"])
def test_each_output_of_nested_unions_is_read_one_time_for_its_storage(item):
    def nested(depth):
        queries = ["c0 AS (SELECT u FROM t)"] + ["c%d AS (%s)" % (level, " UNION ALL ".join(
            ["SELECT %s FROM c%d" % (item, level - 1)] * 3)) for level in range(1, depth + 1)]
        text = "WITH %s SELECT u FROM t WHERE u IN (SELECT u FROM c%d)" % (", ".join(queries), depth)
        calls, result = _counted(tsql.translate, text, tsql.Context("oracle", "read", tsql_schema.build(GUIDS)))
        assert result.ok, result.refusal
        return calls["uuid_storages"] + calls["_uuid_parts"] + calls["_output_origin"]
    assert 0 < nested(6) < 8 * nested(3)


def test_each_output_of_nested_unions_is_read_one_time_for_a_bigint():
    def nested(depth, value):
        queries = ["c0 AS (SELECT %s AS n FROM t GROUP BY a)" % value] + ["c%d AS (%s)" % (level, " UNION ALL ".join(
            ["SELECT n FROM c%d" % (level - 1)] * 3)) for level in range(1, depth + 1)]
        text = "WITH %s SELECT LEFT('abcdef', n) AS v FROM c%d" % (", ".join(queries), depth)
        calls, result = _counted(tsql.translate, text, tsql.Context("postgres", "read", tsql_schema.build(
            SCHEMAS["postgres"])))
        assert result.ok, result.refusal
        return calls["derived_items"], result.sql
    assert 0 < nested(6, "MAX(a)")[0] < 8 * nested(3, "MAX(a)")[0]
    assert "CAST(n AS INT)" in nested(10, "COUNT(*)")[1] and "CAST(n AS INT)" not in nested(6, "MAX(a)")[1]


@pytest.mark.parametrize("target", tsql.TARGETS)
def test_only_a_statement_with_a_sequence_is_searched_for_one(target):
    assert _calls("d + d / d", target)[0]["_sequence_operand"] == 0
    assert _calls("d / NEXT VALUE FOR q", target)[0]["_sequence_operand"] > 0


def test_a_long_condition_is_a_balanced_tree():
    chain = " OR ".join("(a = %d AND b = %d)" % (i, i) for i in range(1000))
    rc = RuleContext("postgres", "read", tsql.Options(), None)
    statement = tsql_batch.parse(tsql_batch.prepass("SELECT a FROM t WHERE %s" % chain, rc), rc)[0][1]
    condition = statement.args["where"].this
    assert max(node_depth(node) for node in condition.find_all(exp.Column)) < 20
    assert condition.sql() == chain


class _Patterns:
    IGNORECASE = re.IGNORECASE

    def __init__(self, pattern=None):
        self.pattern = pattern
        self.sizes = []

    def fullmatch(self, *arguments, **options):
        return self._read(re.fullmatch, arguments, options)

    def match(self, *arguments, **options):
        return self._read(re.match, arguments, options)

    def search(self, *arguments, **options):
        return self._read(re.search, arguments, options)

    def sub(self, pattern, new, text, **options):
        return re.sub(pattern, new, text if pattern == " +" else self._seen(text), **options)

    def _read(self, call, arguments, options):
        pattern, text = arguments if self.pattern is None else (self.pattern, *arguments)
        return call(pattern, self._seen(text), **options)

    def _seen(self, text):
        self.sizes.append(len(text))
        return text


@pytest.mark.parametrize("dtype", ["int", "bigint", "bit", "decimal(9, 2)", "money", "smallmoney", "float", "real"])
def test_a_run_of_blanks_in_a_number_text_is_read_as_one(monkeypatch, dtype):
    module, money = _Patterns(), _Patterns(tsql_facts.MONEY_TRY_RE)
    monkeypatch.setattr(tsql_facts, "re", module)
    monkeypatch.setattr(tsql_facts, "MONEY_TRY_RE", money)
    blanks = " " * 300
    assert isinstance(tsql_facts.read_number_text("+" + blanks + "x" + blanks, dtype), tsql_facts.Raise)
    assert 0 < max(module.sizes + money.sizes, default=0) < 10 or dtype in ("float", "real")
    value = tsql_facts.read_number_text(blanks + "7" + blanks, dtype)
    assert value == (1 if dtype == "bit" else 7) and max(module.sizes + money.sizes, default=0) < 10


def test_a_run_of_blanks_in_a_written_decimal_text_is_read_as_one(monkeypatch):
    patterns = _Patterns()
    monkeypatch.setattr(tsql_write_values, "re", patterns)
    assert tsql_write_values._decimal_text("+" + " " * 300 + "x") is None
    assert tsql_write_values._decimal_text("+" + " " * 300 + "7.5 ") == Decimal("7.5")
    assert 0 < max(patterns.sizes) < 10


@pytest.mark.parametrize("kind", ["date", "datetime", "datetime2", "time"])
def test_a_run_of_blanks_in_a_date_text_is_read_as_one(monkeypatch, kind):
    text, mode = "2020-01-01" + " " * 300 + "x", tsql_date_text.text_mode(kind, None, "mdy")
    patterns, offset = _Patterns(), _Patterns(tsql_date_text.DTO_OFFSET)
    monkeypatch.setattr(tsql_date_text, "_text_forms", lambda mode: ())
    monkeypatch.setattr(tsql_date_text, "re", patterns)
    monkeypatch.setattr(tsql_date_text, "DTO_OFFSET", offset)
    assert tsql_date_text._unread_form(text, mode) is None and not tsql_date_text.offset_error(text)
    assert 0 < max(patterns.sizes[:2]) < 20 and 0 < max(offset.sizes) < 20


def test_a_run_of_blanks_in_a_datetimeoffset_text_is_read_as_one(monkeypatch):
    offset = _Patterns(tsql_date_text.DTO_OFFSET)
    monkeypatch.setattr(tsql_date_text, "DTO_OFFSET", offset)
    texts = ["2024-02-29%s13:45:00%s%s" % (" " * 300, " " * 300, end) for end in ("", "Z", "+08:00")]
    found = [tsql_translator.translate("SELECT CAST('%s' AS datetimeoffset(0)) AS v" % text, "oracle").sql
             for text in texts]
    assert [("TIMESTAMP '2024-02-29 13:45:00'" in sql, "'+08:00'" in sql) for sql in found] == [
        (True, False), (True, False), (True, True)]
    assert offset.sizes and max(offset.sizes) < 30


def test_a_run_of_blanks_in_an_offset_text_under_another_dateformat_is_read_as_one(monkeypatch):
    offset = _Patterns(tsql_date_text.DTO_OFFSET)
    monkeypatch.setattr(tsql_date_text, "DTO_OFFSET", offset)
    text = ("DECLARE @m int = DATEPART(month, CAST('01/02/2024%s13:05%s+08:00' AS datetimeoffset)); "
            "SET DATEFORMAT dmy; SELECT @m AS m" % (" " * 300, " " * 300))
    with pytest.raises(tsql_translator.Refused) as refused:
        tsql_translator.translate(text, "oracle")
    assert refused.value.code == "R25"
    assert offset.sizes and max(offset.sizes) < 30


def test_no_form_of_a_date_text_has_two_runs_of_blanks_side_by_side():
    for form in tsql_date_text.TEXT_FORMS:
        assert not re.search(r" [*+][^ ()]\? [*+]", form.date), form


def test_token_span_work_is_linear():
    """The column and length of a refusal after N GO lines: the text is read a fixed number of times."""
    def make(n):
        return "GO\n" * n + "SELECT 1 + FROM t"

    n, once, four, span = _linear(make, lambda text: tsql_translator._token_span(text, text.count("\n") + 1, 15))
    assert span == (12, 4), span
    _within_eight_times("the span after GO lines", n, once, four)


SAME = "COALESCE(x, x, x, x, x, x)"
STACKED = {
    "wide integer": ("postgres", "SELECT 3000000000 AS x", "SELECT x AS v FROM c%d"),
    "operand of an int step": ("postgres", "SELECT 1 AS x", "SELECT x + 1 AS v FROM c%d"),
    "count of REPLICATE": ("postgres", "SELECT a AS x FROM t", "SELECT REPLICATE('a', x) AS v FROM c%d"),
    "datetime": ("postgres", "SELECT GETDATE() AS x", "SELECT x AS v FROM c%d WHERE x > '2024-01-01'"),
    "text": ("oracle", "SELECT s AS x FROM t", "SELECT x AS v FROM c%d")}


def _stacked_calls(kind, layers):
    target, first, last = STACKED[kind]
    steps = "".join(", c%d AS (SELECT %s AS x FROM c%d)" % (i, SAME, i - 1) for i in range(1, layers + 1))
    context = tsql.Context(target, "read", tsql_schema.build(SCHEMAS[target]))
    profile = cProfile.Profile()
    result = profile.runcall(tsql.translate, "WITH c0 AS (%s)%s %s" % (first, steps, last % layers), context)
    assert result.ok, result.refusal
    return sum(entry.callcount for entry in profile.getstats())


@pytest.mark.parametrize("kind", STACKED)
def test_a_column_of_stacked_ctes_is_read_a_fixed_number_of_times(kind):
    few, many = _stacked_calls(kind, 2), _stacked_calls(kind, 5)
    assert many < 4 * few, (few, many)
