"""Static checks of the row limit of a quantified subquery, of the bigint parameters of a max text and of the verdict
of the performance report. No engine: the engine proof is the corpus cases (measured on SQL Server 2022, Oracle XE 18c
and PostgreSQL 16).

* ``quantified_row_bound``: a conversion of the one output of an IN, ANY, SOME or ALL subquery is written inside its
  select list, before DISTINCT and the row limit (TOP, OFFSET, FETCH) of the subquery; SQL Server converts the output
  after them (measured on SQL Server 2022: ``CAST(16777216 AS real) = ANY (SELECT DISTINCT n FROM (VALUES (16777216),
  (16777217)) AS t(n) ORDER BY 1 OFFSET 1 ROWS)`` is true; PostgreSQL merged the two real values in DISTINCT and gave
  no row). Such a form is R25; an ORDER BY key that names a bare output column reads the input column (the output gets
  an alias of its own).
* ``max_bigint_parameters``: SQL Server converts the start, the length and the count of SUBSTRING, LEFT, RIGHT,
  REPLICATE, STUFF and CHARINDEX to bigint when the text input has a max type (varchar(max), nvarchar(max),
  varbinary(max); measured on SQL Server 2022: SUBSTRING(CAST('abc' AS varchar(max)), 1, CAST(2147483648 AS bigint))
  is 'abc'), and to int for the other inputs, text included (Msg 8115). The earlier int conversion raised on both
  targets. Oracle keeps the bigint value (SUBSTR and INSTR take any number); PostgreSQL holds it in the int range (its
  functions take integer). PostgreSQL OVERLAY of STUFF gets a length of at most LENGTH(s): STUFF('abc', 2, 2147483647,
  'x') is 'ax' on SQL Server and raised "integer out of range".
* ``perf_verdict``: tools/tsql_perf_lanes.py exits 1 when a judged tree has a group p95 over 20 ms (median of the
  counted rounds) or a case over its one-case limit in more than half of the counted rounds, or when a translation of
  a counted round raised; 2 when a judged tree has no counted run, else 0. A run at a 1-minute load of 8 or more does
  not count, and the output says so. With --only the p95 rule is not judged (the output says so).
"""
import contextlib
import io
import re

from .helpers import sql_of, tool

REAL_BOUND = (
    "SELECT 1 AS v WHERE CAST(16777216 AS real) = ANY (SELECT DISTINCT n FROM (VALUES (16777216), (16777217)) AS t(n) "
    "ORDER BY 1 OFFSET 1 ROWS)",
    "SELECT 1 AS v WHERE CAST(16777216 AS real) IN (SELECT DISTINCT n FROM (VALUES (16777216), (16777217)) AS t(n) "
    "ORDER BY 1 OFFSET 1 ROWS)",
    "SELECT 1 AS v WHERE CAST(0 AS real) = SOME (SELECT DISTINCT TOP 2 n FROM (VALUES (16777216), (16777217), (0)) AS "
    "t(n) ORDER BY 1 DESC)",
    "SELECT 1 AS v WHERE CAST(16777216 AS real) <> ALL (SELECT DISTINCT n FROM (VALUES (16777216), (16777217)) AS t(n) "
    "ORDER BY 1 OFFSET 1 ROWS)",
    "SELECT 1 AS v WHERE CAST(16777216 AS real) NOT IN (SELECT DISTINCT n FROM (VALUES (16777216), (16777217)) AS t(n) "
    "ORDER BY 1 OFFSET 1 ROWS FETCH NEXT 1 ROWS ONLY)",
)
EDGE_BOUND = (
    "SELECT 1 AS v WHERE 10 IN (SELECT TOP 1 c AS k FROM (VALUES ('10'), ('9')) AS t(c) ORDER BY k)",
    "SELECT 1 AS v WHERE 9 IN (SELECT TOP 1 c FROM (VALUES ('10'), ('9')) AS t(c) ORDER BY 1)",
    "SELECT 1 AS v WHERE 1 IN (SELECT DISTINCT c FROM (VALUES ('1'), (' 1'), ('01')) AS t(c) ORDER BY c OFFSET 2 ROWS)",
    "SELECT 1 AS v WHERE 1 = ANY (SELECT DISTINCT TOP 1 c FROM (VALUES ('01'), ('1'), ('2')) AS t(c) ORDER BY c DESC)",
)
KEPT = (
    ("postgres", "SELECT 1 AS v WHERE CAST(16777216 AS real) IN (SELECT n FROM (VALUES (16777216), (16777217)) AS "
                 "t(n) ORDER BY 1 OFFSET 1 ROWS)", r"SELECT CAST\(n AS REAL\) FROM"),
    ("postgres", "SELECT 1 AS v WHERE CAST(16777216 AS real) IN (SELECT DISTINCT n FROM (VALUES (16777216), "
                 "(16777217)) AS t(n))", r"SELECT DISTINCT CAST\(n AS REAL\) FROM"),
    ("postgres", "SELECT 1 AS v WHERE CAST(16777216 AS real) IN (SELECT TOP 1 n FROM (VALUES (16777217), "
                 "(16777216)) AS t(n) ORDER BY n DESC)", r"SELECT CAST\(n AS REAL\)"),
)
RENAMED = "SELECT 1 AS v WHERE 9 IN (SELECT TOP 1 c FROM (VALUES ('10'), ('9')) AS t(c) ORDER BY c)"


def quantified_row_bound(env):
    for text in REAL_BOUND:
        result = env.translate(text, "postgres")
        env.check("postgres: %s is R25 (the CAST to real would come before DISTINCT and the row limit)" % text,
                  not result.ok and result.refusal.id == "R25" and "row limit" in result.refusal.message,
                  result.refusal or sql_of(result)[-300:])
    for text in EDGE_BOUND:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R25 (the text output converts before the row operations)" % (target, text),
                      not result.ok and result.refusal.id == "R25" and "row limit" in result.refusal.message,
                      result.refusal or sql_of(result)[-300:])
    for target, text, needle in KEPT:
        result = env.translate(text, target)
        flat = sql_of(result) if result.ok else ""
        env.check("%s: %s keeps its translation (no DISTINCT before a row limit, or no row limit)" % (target, text),
                  result.ok and re.search(needle, flat) is not None, result.refusal or flat[-300:])
    for target in env.targets:
        result = env.translate(RENAMED, target)
        flat = sql_of(result) if result.ok else ""
        env.check("%s: %s gives the output an alias of its own, so that ORDER BY c reads the input column" % (
            target, RENAMED), result.ok and re.search(r'END AS "?tsql_in_value"?', flat, re.I) is not None
                  and not re.search(r"ORDER BY (1|tsql_in_value)\b", flat, re.I), result.refusal or flat[-300:])


WIDE = (
    "SELECT SUBSTRING(CAST('abc' AS varchar(max)), 1, CAST(2147483648 AS bigint)) AS v",
    "SELECT SUBSTRING(CAST('abc' AS nvarchar(max)), CAST(-2147483649 AS bigint), CAST(2147483652 AS bigint)) AS v",
    "SELECT LEFT(CAST('abc' AS varchar(max)), CAST(2147483648 AS bigint)) AS v",
    "SELECT RIGHT(CAST('abc' AS nvarchar(max)), 3000000000.0) AS v",
    "SELECT REPLICATE(CAST('' AS varchar(max)), CAST(2147483648 AS bigint)) AS v",
    "SELECT CHARINDEX('b', CAST('abc' AS varchar(max)), CAST(2147483648 AS bigint)) AS v",
    "SELECT STUFF(CAST('abc' AS varchar(max)), CAST(2147483648 AS bigint), 1, 'x') AS v",
    "SELECT STUFF(CAST('abc' AS varchar(10)), 1, CAST(2147483648 AS bigint), CAST('x' AS varchar(max))) AS v",
)
NARROW = (
    "SELECT SUBSTRING(CAST('abc' AS varchar(10)), 1, CAST(2147483648 AS bigint)) AS v",
    "SELECT SUBSTRING(CAST('abc' AS text), 1, CAST(2147483648 AS bigint)) AS v",
    "SELECT LEFT(CAST('abc' AS varchar(10)), CAST(2147483648 AS bigint)) AS v",
    "SELECT CHARINDEX(CAST('b' AS varchar(max)), 'abc', CAST(2147483648 AS bigint)) AS v",
)
CLAMP = re.compile(r"> 2147483647 THEN 2147483647")
STUFF_LONG = "SELECT STUFF('abc', 2, 2147483647, 'x') AS v"


def max_bigint_parameters(env):
    for text in WIDE:
        oracle = env.translate(text, "oracle")
        flat = sql_of(oracle) if oracle.ok else ""
        env.check("oracle: %s keeps the bigint value (no int range guard)" % text,
                  oracle.ok and "NUMBER(10)" not in flat and "BETWEEN -2147483648 AND 2147483647" not in flat,
                  oracle.refusal or flat[-300:])
        postgres = env.translate(text, "postgres")
        flat = sql_of(postgres) if postgres.ok else ""
        env.check("postgres: %s holds the bigint value in the int range (STUFF: the length at LENGTH(s))" % text,
                  postgres.ok and (CLAMP.search(flat) is not None or "STUFF" in text and "> LENGTH(" in flat)
                  and "AS BIGINT) AS INT)" not in flat, postgres.refusal or flat[-300:])
    for text in NARROW:
        oracle = env.translate(text, "oracle")
        flat = sql_of(oracle) if oracle.ok else ""
        env.check("oracle: %s converts to int (Msg 8115 past the int range)" % text,
                  oracle.ok and "NUMBER(10)" in flat, oracle.refusal or flat[-300:])
        postgres = env.translate(text, "postgres")
        flat = sql_of(postgres) if postgres.ok else ""
        env.check("postgres: %s converts to int (Msg 8115 past the int range)" % text,
                  postgres.ok and "AS BIGINT) AS INT)" in flat and CLAMP.search(flat) is None,
                  postgres.refusal or flat[-300:])
    result = env.translate(STUFF_LONG, "postgres")
    flat = sql_of(result) if result.ok else ""
    env.check("postgres: %s holds the OVERLAY length at LENGTH(s)" % STUFF_LONG,
              result.ok and re.search(r"FOR CAST\(CASE WHEN 2147483647 > LENGTH\('abc'\) THEN LENGTH\('abc'\)", flat)
              is not None, result.refusal or flat[-300:])


def _run(n, p95=10.0, load=4.0, over=(), after=None, errors=None):
    return {"round": n, "loadavg_before": [load, 0, 0], "loadavg_after": [after if after is not None else load, 0, 0],
            "groups": {g: {"p95": p95, "n": 0 if p95 is None else 10} for g in ("all", "hand", "generated")},
            "over_case_limit": [list(item) for item in over], **({} if errors is None else {"errors": errors})}


def _report(*rounds, base=True):
    trees = (["/w/base"] if base else []) + ["/w/head"]
    summary = {"/w/base": {"rounds": [_run(1, p95=99.0, load=20.0, over=[("dml/x", "oracle", 900.0, 300.0)])]}}
    summary["/w/head"] = {"rounds": list(rounds)}
    return {"trees": trees, "summary": summary}


def perf_verdict(env):
    lanes = tool("tsql_perf_lanes")
    slow = ("dml/mx_deep_rows1000", "oracle", 320.0, 300.0)
    union = ("dml/mx_deep_union1000x2", "oracle", 420.0, 400.0)
    plus = ("dml/mx_deep_plus1000", "oracle", 520.0, 500.0)
    cases = (
        ("every limit kept (the base is not judged)", _report(_run(1), _run(2), _run(3)), 0, "every limit kept"),
        ("a p95 over 20 ms in the median of the counted rounds", _report(_run(1, 21.0), _run(2, 22.0), _run(3, 10.0)),
         1, "p95 21.00 ms (median of 3 counted rounds) is over 20 ms"),
        ("a p95 over 20 ms in one round of three", _report(_run(1, 25.0), _run(2), _run(3)), 0, "every limit kept"),
        ("a case over its limit in two rounds of three", _report(_run(1, over=[slow]), _run(2, over=[slow]),
                                                                 _run(3)), 1, "over its limit of 300 ms in 2 of 3"),
        ("a case over its limit in one round of three", _report(_run(1, over=[slow]), _run(2), _run(3)), 0,
         "every limit kept"),
        ("plus1000 over its own limit of 500 ms", _report(_run(1, over=[plus]), _run(2, over=[plus])), 1,
         "dml/mx_deep_plus1000 oracle is over its limit of 500 ms in 2 of 2"),
        ("union1000x2 over its own limit of 400 ms", _report(_run(1, over=[union]), _run(2, over=[union])), 1,
         "dml/mx_deep_union1000x2 oracle is over its limit of 400 ms in 2 of 2"),
        ("a run at a load of 8 does not count", _report(_run(1, 30.0, load=8.0), _run(2), _run(3)), 0,
         "r1: load 8.0 / 8.0, 8 or more: this run does not count"),
        ("a run with a load of 9 after it does not count", _report(_run(1, 30.0, after=9.0), _run(2), _run(3)), 0,
         "r1: load 4.0 / 9.0, 8 or more: this run does not count"),
        ("no counted run: no report", _report(_run(1, load=8.5), _run(2, load=12.0)), 2,
         "no run under a load of 8: no report"),
        ("one tree is judged itself", _report(_run(1, over=[slow]), base=False), 1, "in 1 of 1 counted rounds"),
        ("a translation that raises", _report(_run(1, errors={}), _run(2, 0.01, errors={"ValueError": 2}),
                                              _run(3, 0.01, errors={"ValueError": 1, "KeyError": 4})), 1,
         "- FAIL head: translations of the counted rounds raised: KeyError 4, ValueError 3"),
        ("every translation raises", _report(_run(1, None, errors={"Unavailable": 8094})), 1,
         "- FAIL head: translations of the counted rounds raised: Unavailable 8094"),
        ("a translation that raises in a run that does not count", _report(
            _run(1, load=9.0, errors={"ValueError": 2}), _run(2, errors={})), 0,
         "every limit kept in 1 counted round(s)"),
        ("--only: the p95 rule is not judged", dict(_report(_run(1, 409.0), _run(2, 409.0)), only="dml/x"), 0,
         "the p95 rule is not judged: --only chose the cases (dml/x)"),
        ("--only: the one-case rule is judged", dict(_report(_run(1, 409.0, over=[slow])), only="dml/x"), 1,
         "over its limit of 300 ms in 1 of 1"),
    )
    for name, report, code, needle in cases:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got = lanes.report_code(report)
        text = out.getvalue()
        env.check("perf report: %s gives exit %d" % (name, code), got == code and needle in text,
                  [got, text[-300:]])
    env.check("perf report: the load limit is 8 and the limits are 20 ms (p95), 300 ms (one case), plus1000 500 ms, "
              "union1000x2 400 ms",
              (lanes.LOAD_LIMIT, lanes.P5_LIMIT_MS, lanes.CASE_LIMIT_MS, lanes.case_limit("dml/mx_deep_plus1000"),
               lanes.case_limit("dml/mx_deep_union1000x2"), lanes.case_limit("dml/mx_deep_rows1000"))
              == (8.0, 20.0, 300.0, 500.0, 400.0, 300.0))
    times = [[row[:2] for row in lanes.over_case_limit([(case_id, "oracle", ms)])] for case_id, ms in (
        ("dml/mx_deep_union1000x2", 350.0), ("dml/mx_deep_union1000x2", 401.0),
        ("dml/mx_deep_rows1000", 301.0))]
    env.check("perf report: union1000x2 at 350 ms passes and at 401 ms fails; another case at 301 ms fails",
              times == [[], [["dml/mx_deep_union1000x2", "oracle"]], [["dml/mx_deep_rows1000", "oracle"]]],
              times)
    source = env.source("tools/tsql_perf_lanes.py")
    env.check("perf report: run_rounds returns the report code", "return report_code(report)" in source)


CHECKS = [quantified_row_bound, max_bigint_parameters, perf_verdict]
