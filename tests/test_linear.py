"""The pre-pass does linear work: 4 times the edits of one kind take less than 8 times the time.

Each kind of edit that the pre-pass makes (and that its position map records) is built N times and 4N times into one
text; N is large enough that the pre-pass of the N text takes more than 20 ms of CPU time of the thread. The best of
3 runs is compared, so a quadratic step (16 times) is over the wide limit. The column and length of a refusal after
many GO lines are measured the same way. A time over the limit is a warning, and a failure only with
TSQL_TRANSLATOR_TIMING=1 (tests/time_limits.py); the rule that ran and the span are always checked.
"""

import time

import pytest
import time_limits

import tsql_translator
from tsql_translator import tsql
from tsql_translator.tsql_base import RuleContext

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


def _best(work):
    """The best CPU time of the thread of 3 runs of ``work`` and the result of the last one."""
    best = None
    for _ in range(3):
        started = time.thread_time()
        result = work()
        spent = time.thread_time() - started
        best = spent if best is None else min(best, spent)
    return best, result


def _prepass(text, mode):
    """The rules that the pre-pass of ``text`` applied."""
    rc = RuleContext("postgres", mode, tsql.Options(), None)
    tsql.prepass(text, rc)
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


def test_token_span_work_is_linear():
    """The column and length of a refusal after N GO lines: the text is read a fixed number of times."""
    def make(n):
        return "GO\n" * n + "SELECT 1 + FROM t"

    n, once, four, span = _linear(make, lambda text: tsql_translator._token_span(text, text.count("\n") + 1, 15))
    assert span == (12, 4), span
    _within_eight_times("the span after GO lines", n, once, four)
