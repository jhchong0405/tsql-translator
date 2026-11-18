"""Static checks of group l1. No engine: the engine proof is the corpus cases (measured on SQL Server 2022, Oracle
XE 18c and PostgreSQL 16).

* ``setop_quantified``: an IN, ANY, SOME or ALL subquery that is a set operation had no in_query edge
  (``tsql_edges._output`` gave None): PostgreSQL raised "operator does not exist: integer = text" for ``10 IN
  (SELECT '10' UNION SELECT '9')`` (1 on SQL Server), and Oracle XE 18c gave two rows for ``1 = ANY (SELECT '1'
  UNION ALL SELECT ' 1')`` and for ``CAST(16777216 AS real) IN (SELECT 16777216 UNION ALL SELECT 16777217)`` (one
  row on SQL Server). SQL Server converts the output after the set operation, so a branch output that converts to
  the compared type is R25 (``tsql_edges._in_set_operation``). A set operation whose branch outputs keep their values
  in the compared type (one type, two text types, a wider integer, a decimal that holds the value, an int into
  float(53)) translates, and only the subject takes the in_query edge (``c IN (SELECT 10 UNION SELECT 9)`` of a text
  c raised on PostgreSQL).
* ``nested_setop_limit``: ORDER BY with a row limit (OFFSET, FETCH) after a set operation inside a subquery, a
  derived table, a CTE or EXISTS: SQL Server applies them to the last branch there (measured: ``SELECT COUNT(*) FROM
  (SELECT 10 AS n UNION ALL SELECT 9 ORDER BY 1 OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY) AS d`` is 2; ``10 IN (SELECT 10
  UNION ALL SELECT 9 ORDER BY 1 OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY)`` is true), and raises Msg 156 for a
  parenthesized set operation before them; both targets applied them to the rows of the set operation (SILENT). R25
  (``tsql_query.nested_setop_limit``). The set operation of a statement and of INSERT .. SELECT keeps them
  (also in the derived table that the write conversion point makes). A scalar subquery with a set-operation body
  meets the R25 of ``tsql_query.value_queries`` first.
* ``time_variable_text``: a time
  variable compared with a text value. SQL Server converts the text to time (Msg 241 for ``order_no > @v`` with
  ``DECLARE @v time(3) = '12:34:56.789'``; measured for =, <>, <, <=, >, >=, IN and BETWEEN, both sides, time(0) and
  time(3)). On Oracle the value of a time variable is its text, and ``tsql_expr._kind_from`` gave it the kind "text",
  so the compare edge typed it as the text side and Oracle compared two texts (SILENT). The value of a variable has
  the kind of its declared type: the text side gets the SQL Server conversion to time, which raises for a text that
  is no time. A set operation of such values (``SELECT @v UNION SELECT @v`` into a varchar column) keeps the value:
  ``tsql_edges._set_plan`` reads it as a value of its declared type, not as a text literal of a time union.
* ``loader_not_run``: Part B in the pg-adapter venv raised at the F5 check of gm
  (``tsql_engine.float4_loader`` imports psycopg, which that venv does not have), so ``strict_compare`` stopped. In
  an environment without psycopg the loader check is NOT RUN by name (``Env.not_run``): no PASS, no exception, and
  the other F5 checks still run; with psycopg it runs and passes.
* ``datetime_seventh_digit``: a
  datetime converted to datetime2(7) or time(7) has the exact value k/300 s (SQL Server 2022: ``CAST(CAST('2024-01-31
  23:59:59.997' AS datetime) AS datetime2(7))`` is 23:59:59.9966667); PostgreSQL keeps 6 digits (``p_dt_exact`` cuts
  the 7th) and gave no W09 there (dates/x_exact_cast, x_exact_columns). D14 and D15 now give W09, as every
  other 7-digit value of PostgreSQL does.
"""
import re

CONVERTS = (
    "SELECT 1 AS v WHERE 10 IN (SELECT '10' UNION SELECT '9')",
    "SELECT 1 AS v WHERE 1 = ANY (SELECT '1' UNION ALL SELECT ' 1')",
    "SELECT 1 AS v WHERE CAST(16777216 AS real) IN (SELECT n FROM (VALUES (16777217)) AS a(n) UNION SELECT 5)",
    "SELECT 1 AS v WHERE CAST(16777216 AS real) IN (SELECT 16777216 UNION ALL SELECT 16777217)",
    "SELECT 1 AS v WHERE 1 = ANY (SELECT '1' EXCEPT SELECT ' 1')",
    "SELECT 1 AS v WHERE 1 IN (SELECT '1' INTERSECT SELECT ' 1')",
    "SELECT 1 AS v WHERE 10 NOT IN (SELECT '9' UNION SELECT '11')",
    "SELECT 1 AS v WHERE 10 > ALL (SELECT '9' UNION SELECT '10 ')",
    "SELECT 1 AS v WHERE CAST('2020-01-01' AS datetime) IN (SELECT CAST('2020-01-01' AS date) UNION SELECT "
    "CAST('2020-01-02' AS date))",
)
KEPT = (
    "SELECT 1 AS v WHERE 10 IN (SELECT 10.0 UNION SELECT 9)",
    "SELECT 1 AS v WHERE CAST(10 AS bigint) IN (SELECT 10 UNION SELECT 9)",
    "SELECT 1 AS v WHERE 'b' IN (SELECT 'a' UNION SELECT 'b ')",
    "SELECT 1 AS v WHERE '10' IN (SELECT 10 UNION SELECT 9)",
    "SELECT 1 AS v WHERE 5 IN (SELECT NULL UNION SELECT 5)",
    "SELECT 1 AS v WHERE 10 IN ((SELECT TOP 1 n FROM (VALUES (10), (9)) AS t(n) ORDER BY n DESC) UNION SELECT 5)",
    "SELECT 1 AS v WHERE 10 IN (SELECT 9 UNION (SELECT 10 EXCEPT SELECT 11))",
    "SELECT 1 AS v FROM (VALUES (CAST(5 AS smallint))) AS t(c) WHERE c NOT IN (SELECT 10 INTERSECT SELECT 10)",
    "SELECT 1 AS v WHERE 10 < ALL (SELECT 11 UNION SELECT 12.5)",
    "SELECT 1 AS v WHERE N'b' IN (SELECT 'a' UNION SELECT 'b')",
    "SELECT 1 AS v WHERE CAST(1 AS money) IN (SELECT 1.00001 UNION SELECT 2)",
    "SELECT 1 AS v WHERE CAST(10 AS float) IN (SELECT 10 UNION SELECT 9)",
    "SELECT 1 AS v WHERE CAST(10 AS bigint) IN (SELECT 9 UNION SELECT CAST(10 AS bigint))",
)
SUBJECT = "SELECT 1 AS v FROM (VALUES ('10')) AS t(c) WHERE c IN (SELECT 10 UNION SELECT 9)"

NESTED = (
    "SELECT COUNT(*) AS v FROM (SELECT 10 AS n UNION ALL SELECT 9 ORDER BY 1 OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY) AS d",
    "SELECT (SELECT 10 UNION ALL SELECT 9 ORDER BY 1 OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY) AS v",
    "SELECT 1 AS v WHERE EXISTS (SELECT 10 UNION ALL SELECT 9 ORDER BY 1 OFFSET 2 ROWS)",
    "WITH c AS (SELECT 10 AS n UNION ALL SELECT 9 ORDER BY 1 OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY) SELECT COUNT(*) AS v "
    "FROM c",
    "SELECT 1 AS v WHERE 9 = (SELECT 10 UNION ALL SELECT 9 ORDER BY 1 OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY)",
    "SELECT 1 AS v WHERE 10 IN (SELECT 10 UNION ALL SELECT 9 ORDER BY 1 OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY)",
    "SELECT 1 AS v WHERE '9' IN (SELECT c FROM (VALUES ('10')) AS a(c) UNION SELECT c FROM (VALUES ('9')) AS b(c) "
    "ORDER BY 1 OFFSET 1 ROWS)",
    "SELECT 1 AS v WHERE 10 IN (SELECT 9 UNION (SELECT 10 UNION SELECT 11 ORDER BY 1 OFFSET 1 ROWS))",
    "SELECT n AS v FROM ((SELECT 10 AS n UNION ALL SELECT 9) ORDER BY 1 OFFSET 1 ROWS) AS d",
)
NESTED_WRITE = ("INSERT INTO products(product_id, sku, name, rating, is_active) SELECT n, 'a', 'b', 1, 1 FROM (SELECT "
                "101 AS n UNION ALL SELECT 102 ORDER BY 1 OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY) AS d")
TOP_LEVEL_WRITE = ("INSERT INTO w_bag (t_vc40) SELECT x.a FROM (SELECT 9 AS a) AS x UNION SELECT 10 ORDER BY a OFFSET 0 "
                   "ROWS FETCH NEXT 1 ROWS ONLY")
TOP_LEVEL = (
    "SELECT 10 AS n UNION ALL SELECT 9 ORDER BY 1 OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY",
    "(SELECT 10 AS n UNION ALL SELECT 9) ORDER BY 1 OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY",
    "SELECT n AS v FROM (SELECT n FROM (SELECT 10 AS n UNION ALL SELECT 9) AS u ORDER BY 1 OFFSET 1 ROWS) AS d",
    "SELECT n AS v FROM (SELECT TOP 1 n FROM (SELECT 10 AS n UNION ALL SELECT 9) AS u ORDER BY 1) AS d",
)


def _flat(sql):
    return " ".join((sql or "").split())


def setop_quantified(env):
    for text in CONVERTS:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R25 (a branch output converts to the compared type after the set operation)" % (
                target, text), not result.ok and result.refusal.id == "R25"
                and "is a set operation whose branch output" in result.refusal.message,
                result.refusal or _flat(result.sql)[-300:])
    for text in KEPT:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s keeps its translation (each branch output keeps its value in the compared type)" % (
                target, text), result.ok, result.refusal)
    for target in env.targets:
        result = env.translate(SUBJECT, target)
        flat = _flat(result.sql) if result.ok else ""
        env.check("%s: %s converts the text subject to int (the in_query edge of the subject)" % (target, SUBJECT),
                  result.ok and re.search(r"WHERE c IN", flat, re.I) is None and "CASE" in flat,
                  result.refusal or flat[-300:])


def nested_setop_limit(env):
    for text in NESTED:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R25 (SQL Server applies ORDER BY and the row limit to the last branch there)" % (
                target, text), not result.ok and result.refusal.id == "R25"
                and ("after a set operation inside a subquery" in result.refusal.message
                     or "whose body is a set operation" in result.refusal.message),
                result.refusal or _flat(result.sql)[-300:])
    for target in env.targets:
        result = env.translate(NESTED_WRITE, target, mode="write")
        env.check("%s: %s is R25 (the derived table of INSERT .. SELECT)" % (target, NESTED_WRITE),
                  not result.ok and result.refusal.id == "R25"
                  and "after a set operation inside a subquery" in result.refusal.message,
                  result.refusal or _flat(result.sql)[-300:])
    for target in env.targets:
        result = env.translate(TOP_LEVEL_WRITE, target, mode="write")
        env.check("%s: %s keeps its translation (the derived table that the write conversion point makes is no "
                  "subquery of the T-SQL text)" % (target, TOP_LEVEL_WRITE),
                  result.ok and re.search(r"FETCH NEXT 1 ROWS ONLY|LIMIT 1", _flat(result.sql), re.I) is not None,
                  result.refusal or _flat(result.sql)[-300:])
    for text in TOP_LEVEL:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s keeps its translation (ORDER BY of the statement or of one select)" % (target, text),
                      result.ok and re.search(r"FETCH NEXT 1 ROWS ONLY|OFFSET 1|FETCH FIRST 1|LIMIT 1", _flat(result.sql),
                                              re.I) is not None, result.refusal or _flat(result.sql)[-300:])


TIME_DECLARE = "DECLARE @v time(3) = '12:34:56.789'; "
TIME_TEXT = tuple(TIME_DECLARE + "SELECT order_id FROM orders WHERE %s ORDER BY order_id" % where for where in (
    ["order_no %s @v" % op for op in ("=", "<>", "<", "<=", ">", ">=")] + ["@v < order_no", "order_no IN (@v, 'x')",
                                                                          "@v IN (order_no)",
                                                                          "order_no BETWEEN @v AND @v",
                                                                          "order_no > @v OR @v IS NULL"])) + (
    "DECLARE @v time(0) = '12:34:56.789'; SELECT order_id FROM orders WHERE order_no > @v OR @v IS NULL ORDER BY "
    "order_id",)
TIME_KEPT = (TIME_DECLARE + "SELECT @v AS x", TIME_DECLARE + "SELECT 1 AS x WHERE '12:00:00' < @v")
TIME_SET = tuple("DECLARE @v time = '13:45:10'; INSERT INTO w_bag (t_vc40) %s" % body for body in (
    "SELECT DISTINCT x.v FROM (SELECT @v AS v FROM w_matrix AS r WHERE r.id = 1 UNION ALL SELECT @v FROM w_matrix AS r "
    "WHERE r.id = 1) AS x", "SELECT @v UNION SELECT @v", "SELECT @v INTERSECT SELECT @v"))


def time_variable_text(env):
    sys_path = str(env.tool_dir)
    import sys
    if sys_path not in sys.path:
        sys.path.insert(0, sys_path)
    from tsql_translator import tsql_expr
    from sqlglot import exp
    value = exp.Literal.string("12:34:56.789")
    value.meta["tsql_v01_value"] = True
    plain = exp.Literal.string("12:34:56.789")
    dtype = exp.DataType.build("time(3)", dialect="tsql")
    got = (tsql_expr._kind_from(value, dtype), tsql_expr._kind_from(plain, dtype))
    env.check("the value of a time variable has the kind time, a text literal the kind text", got == ("time", "text"),
              got)
    for text in TIME_TEXT:
        for target in env.targets:
            result = env.translate(text, target)
            flat = _flat(result.sql) if result.ok else ""
            env.check("%s: %s converts the text side to time (SQL Server Msg 241 for a text that is no time)" % (
                target, text), result.ok and "NLSSORT('12:34:56" not in flat
                and "NVL(RTRIM(ORDER_NO), ' '), NULL)) = '12:34:56" not in flat
                and ("Conversion failed when converting date and/or time" in flat or "TIME(6)" in flat),
                result.refusal or flat[-300:])
    for target in env.targets:
        text = TIME_DECLARE + "DECLARE @s varchar(40) = 'abc'; SELECT 1 AS x WHERE @s > @v"
        result = env.translate(text, target)
        env.check("%s: %s is R50 (SQL Server Msg 241)" % (target, text), not result.ok and result.refusal.id == "R50",
                  result.refusal or _flat(result.sql)[-300:])
    for text in TIME_SET:
        result = env.translate(text, "oracle", mode="write")
        env.check("oracle: %s writes the time(7) text of the union type (a time variable is no literal of the set "
                  "operation: _set_plan)" % text, result.ok and "RPAD(" in result.sql and "'13:45:10'" in result.sql,
                  result.refusal or _flat(result.sql)[-300:])
    for text in TIME_KEPT:
        result = env.translate(text, "oracle")
        env.check("oracle: %s keeps the time text" % text, result.ok and "12:34:56.789" in result.sql
                  and "Conversion failed" not in result.sql, result.refusal or _flat(result.sql)[-300:])


def loader_not_run(env):
    import importlib
    import static_checks
    gm = importlib.import_module("static_checks.gm")
    _, eng = gm._harness(env)
    loader_name = "a PostgreSQL real is read as its binary32 value (the value of a SQL Server real)"
    seen, saved, saved_not_run = [], eng.float4_loader, list(static_checks.NOT_RUN)

    class Probe(static_checks.Env):
        def check(self, name, ok, detail=""):
            seen.append((name, bool(ok)))
            return ok

    def missing():
        raise ModuleNotFoundError("No module named 'psycopg'")
    import contextlib
    import io
    probe, out = Probe(lambda *a: None, "gm"), io.StringIO()
    try:
        eng.float4_loader = missing
        raised = None
        try:
            with contextlib.redirect_stdout(out):
                gm.strict_compare(probe)
        except Exception as exc:
            raised = repr(exc)
        added = static_checks.NOT_RUN[len(saved_not_run):]
    finally:
        eng.float4_loader = saved
        static_checks.NOT_RUN[:] = saved_not_run
    names = [name for name, _ in seen]
    env.check("without psycopg: the loader check of gm F5 is NOT RUN by name, no PASS, no exception, and the other F5 "
              "checks run and pass", raised is None and added == ["B static gm: " + loader_name]
              and out.getvalue().startswith("NOT RUN  B static gm: " + loader_name + "  -- ")
              and loader_name not in names and all(ok for _, ok in seen) and len(seen) >= 5,
              [raised, added, out.getvalue()[:200], seen])
    seen.clear()
    try:
        import psycopg  # noqa: F401
        present = True
    except ImportError:
        present = False
    if present:
        gm.strict_compare(Probe(lambda *a: None, "gm"))
        env.check("with psycopg: the loader check of gm F5 runs and passes", (loader_name, True) in seen, seen)
    else:
        env.not_run("with psycopg: the loader check of gm F5 runs and passes", "this environment has no psycopg")


SEVENTH = ("SELECT CAST(CAST('2024-01-31 23:59:59.997' AS datetime) AS datetime2(7)) AS a",
           "SELECT CAST(CAST('2024-01-31 23:59:59.997' AS datetime) AS time(7)) AS a",
           "SELECT CAST(order_date AS datetime2(7)) AS a FROM orders",
           "SELECT CAST(order_date AS time(7)) AS a FROM orders",
           "SELECT CAST(order_date AS datetime2) AS a FROM orders")
SIXTH = ("SELECT CAST(order_date AS datetime2(6)) AS a FROM orders",
         "SELECT CAST(order_date AS time(4)) AS a FROM orders")


def datetime_seventh_digit(env):
    for target in env.targets:
        for text in SEVENTH + SIXTH:
            result = env.translate(text, target)
            ids = sorted({w.id for w in result.warnings}) if result.ok else None
            want = target == "postgres" and text in SEVENTH
            env.check("%s: %s %s W09 (the 7th fraction digit of the exact datetime value)" % (
                target, text, "gives" if want else "gives no"), result.ok and ("W09" in ids) == want,
                result.refusal or ids)


CHECKS = [setop_quantified, nested_setop_limit, time_variable_text, loader_not_run, datetime_seventh_digit]
