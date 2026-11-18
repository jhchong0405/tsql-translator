"""Static checks of group m1. No engine: the engine proof is the corpus cases (measured on SQL Server 2022, Oracle
XE 18c and PostgreSQL 16).

* ``compared_digits``: a text compared with a time(n), datetime2(n) or datetimeoffset(n) value converts
  with 7 fraction digits in SQL Server, not with n (measured: ``@t = '13:45:10.1234'`` of a time(3) 13:45:10.123 is
  false, ``@t < '13:45:10.4'`` of a time(0) 13:45:10 is true, NULLIF(@t, '13:45:10.1234') is @t, the same with a
  varchar variable, a CAST value, a derived column, IN, BETWEEN and a simple CASE). L01 rounded the text to n digits
  (``tsql_dates._literal_context``), so Oracle folded ``@t = '13:45:10.1234'`` to ``1 = 1`` and PostgreSQL compared
  TIME '13:45:10.123' with itself (SILENT). On PostgreSQL a "ceil" bound past
  23:59:59.999999 is TIME '24:00:00' (``@t < '23:59:59.99999999'`` is true). A datetime, smalldatetime or date value
  keeps its own rules.
* ``offset_local_text`` (found by the translation diff of the measured cells): a text in the
  datetimeoffset form compared with a date, time or datetime2 value. SQL Server 2022 reads its local part (measured:
  ``e.e_date = '2024-02-29 13:45:10 +08:00'`` of 2024-02-29 is true, ``CAST('13:45:10' AS time(0)) = '2024-02-29
  13:45:10 +08:00'`` is true; a datetime value raises Msg 241); the comparison path of L01 parsed the whole text and
  refused R50 with the SQL Server message, and a text subject joined it (the measured
  cells rci_between_lit_vc_dto_* and rci_in_list_lit_vc_dto_*). It reads ``offset_stripped`` now, as ``_parse`` does.
* ``text_subject``: a text that is the subject of IN or BETWEEN with date or time values
  (``'13:45:10.1230' IN (@t)``, ``'13:45:10.1230' BETWEEN @t AND @t``) converts to their type in SQL Server (true for
  a time(3) 13:45:10.123; Msg 241 for 'abc'). L01 converted only the IN items and the BETWEEN bounds, so Oracle
  compared two texts (SILENT for a text that is no canonical time text) and raised ORA-01843 for a datetime2 value
  (LOUD); ``tsql_dates._date_partner``. A text bound or two types of bounds keep the pairwise rules.
* ``offset_text``: a text compared with a datetimeoffset value. L01 left it a bare text
  (``tsql_dates.l01_literal``), and Oracle raised ORA-01843 (LOUD for every operator, IN and BETWEEN; SQL Server 2022
  converts the text to datetimeoffset(7): ``CAST('2024-01-31 13:45:10 +00:00' AS datetimeoffset(0)) = '2024-01-31
  21:45:10 +08:00'`` is true, ``.. = '2024-01-31 13:45:10.0000004 +00:00'`` is false, an offset of +15:00 is Msg
  241 and a UTC time before 0001-01-01 Msg 8114). The text is now the datetimeoffset(7) of ``_dto_literal``.
* ``setop_limit_parents``: ORDER BY with a row limit after a set operation under ALL or SOME (SQLGlot
  puts the set operation there with no subquery node; ANY has one). ``tsql_query.nested_setop_limit`` refused only
  under a subquery, a CTE and EXISTS, so ``10 <> ALL (SELECT 10 UNION ALL SELECT 9 ORDER BY 1 OFFSET 0 ROWS FETCH
  NEXT 1 ROWS ONLY)`` gave a row on both targets (none on SQL Server 2022, which applies the limit to the last
  branch; also 10 > ALL, 9 = ALL, 10 = SOME, 9 < SOME, HAVING, IIF, DELETE, UPDATE and INSERT .. WHERE). Every
  parent except the statement and INSERT .. SELECT now refuses (``STATEMENT_SETOP_PARENTS``).
* ``result_type_text``: a date or time text in a result of COALESCE, CASE or IIF converts
  to the type of the result, the date type of highest precedence of its values (measured: CASE of a date, a
  datetime2(1) and '2024-02-01 13:45:10.1234567' is 2024-02-01 13:45:10.1). L01 took the first date value of the
  results (``tsql_dates._literal_context``) and gave 2024-02-01 on both targets (SILENT).
* ``lazy_value_text``: a date or time text that SQL Server cannot convert in a result of COALESCE,
  ISNULL, CASE, IIF or CHOOSE. SQL Server converts a result only where it reads it (measured: ``COALESCE(@t,
  'N/A')`` of a time 12:00:00 is 12:00:00, NULL for a NULL value in a CASE whose text branch is not taken, Msg 241,
  242 or 295 where it reads the text; also date, datetime, datetime2 and smalldatetime); L01 refused the statement
  with R50 (the SQL Server message), and Oracle translated the time form. The text is now the run-time
  error of ``tsql_dates.lazy_raise`` (Oracle ORA-01722, PostgreSQL an invalid input with a late zero). NULLIF
  compares the text always: R50 stays.
* ``star_branch_output``: ``*`` or ``t.*`` as the output of a quantified subquery or of a branch of its
  set operation. ``tsql_edges._output`` gave None for *, so the set operation got no conversion check and the
  subquery no in_query edge: PostgreSQL raised "operator does not exist: integer = text" for ``10 IN (SELECT * FROM
  (SELECT '10' AS c) AS t UNION SELECT '9')`` and ``10 IN (SELECT * FROM (SELECT '10' AS c) AS t)`` (1 on SQL Server
  2022), and Oracle gave two rows for ``1 IN (SELECT * FROM (SELECT '1' AS c) AS t UNION ALL SELECT ' 1')``. The one
  column of the * is read (``tsql_edges.star_output``): a set operation follows the rules of its named columns, a
  subquery whose * column converts or is unknown is R25 (the conversion cannot be put on *), and the subject still
  takes its edge (``x IN (SELECT * FROM (SELECT 10 AS c) AS t UNION SELECT 9)`` of a text x). A * without FROM
  keeps the refusal of Q01 (Msg 263; the corpus case query/class_ex_in_star_refused).
* ``perf_no_sample``: ``tools/tsql_perf_lanes.py --only dml/not-a-case`` timed no translation
  report (exit 2), and an unknown case id of ``--only`` is a usage error (exit 2) before any run.
* ``real_into_float`` (a silent_type of the fuzzer, seed 1625828698, script 01295): a real value
  assigned to a float variable. SQL Server widens it to float, so later arithmetic of the variable is float
  (measured: @r real = 0.1, @v float = @r / 3.0 is 0.0333333351; @v = @r, SET @v = @v * 3 is 0.300000004). The V01
  "keep" of a float value kept the real type: Oracle BINARY_FLOAT (DUMP Typ=100) and PostgreSQL real, and the
  later arithmetic of the variable ran in binary32 (Oracle 13.166667 for 13.1666667, PostgreSQL 0.300000012). The
  value of a real T-SQL type is now ``CAST(v AS float)`` (``tsql._v01_build``); a float value stays as it is.
* ``real_constant_fold`` (a sibling): V01 folds constant arithmetic of the value of a real variable. SQL Server
  computes real op int, real op decimal and real op real in real (measured: @r real = 0.1, @r * 3 into a float
  variable is 0.300000012, @r + @s with @s real = 0.2 is 0.300000012, @r real = 16777217, @r + 1 is 16777216). The
  fold computed in float (Oracle 0.300000004 and 16777217). ``tsql._float_typed`` rounds each real operation to
  binary32; a float operand makes the operation float (@r * 3 + 1E0 is 1.30000001).
* ``float_round_type`` (a sibling): ROUND(x, n) and ROUND(x, n, 1) of a float are float in SQL Server. PostgreSQL got
  the NUMERIC of ``tsql_expr.exact_round`` (measured: with @f float = 0.1, ROUND(@f, 1) * 3 = 0.3E0 gives no row
  and ROUND(@f, 1) * 3 - 0.3E0 is 5.55E-17; PostgreSQL gave the row and 0; a float variable of ROUND was numeric).
  ``tsql_expr.pg_float_result`` casts every such result to DOUBLE PRECISION (it was only a scale below -291).
"""
import contextlib
import importlib
import io
import sys


def _flat(sql):
    return " ".join((sql or "").split())


T3 = "DECLARE @t time(3) = '13:45:10.123'; "
T0 = "DECLARE @t time(0) = '13:45:10'; "
D0 = "DECLARE @d datetime2(0) = '2024-01-31 13:45:10'; "
CASE = "SELECT CASE WHEN %s THEN 1 ELSE 0 END AS v"

SEVEN = (
    (T3 + CASE % "@t = '13:45:10.1234'", {"oracle": "1 = 0", "postgres": "TIME '13:45:10.1234'"}),
    (T0 + CASE % "@t < '13:45:10.4'", {"oracle": "'13:45:10.4'", "postgres": "TIME '13:45:10.4'"}),
    (T0 + CASE % "'13:45:10.4' >= @t", {"oracle": "'13:45:10.4'", "postgres": "TIME '13:45:10.4'"}),
    (CASE % "CAST('13:45:10.123' AS time(3)) IN ('13:45:10.1234', '13:45:10.2')",
     {"oracle": "'13:45:10.1234'", "postgres": "TIME '13:45:10.1234'"}),
    (CASE % "d.t BETWEEN '13:45:10.1234' AND '13:45:10.2'" + " FROM (SELECT CAST('13:45:10.123' AS time(3)) AS t) AS d",
     {"oracle": "'13:45:10.1234'", "postgres": "TIME '13:45:10.1234'"}),
    (T3 + "SELECT CASE @t WHEN '13:45:10.1234' THEN 1 ELSE 0 END AS v",
     {"oracle": "'13:45:10.1234'", "postgres": "TIME '13:45:10.1234'"}),
    (T3 + "DECLARE @s varchar(40) = '13:45:10.1234'; " + CASE % "@s >= @t",
     {"oracle": "'13:45:10.1234'", "postgres": "TIME '13:45:10.1234'"}),
    (T3 + "SELECT NULLIF(@t, '13:45:10.1234') AS v", {"oracle": "'13:45:10.1234'", "postgres": "TIME '13:45:10.1234'"}),
    (D0 + "SELECT NULLIF(@d, '2024-01-31 13:45:10.4') AS v",
     {"oracle": "TIMESTAMP '2024-01-31 13:45:10.4'", "postgres": "TIMESTAMP '2024-01-31 13:45:10.4'"}),
    (T0.replace("13:45:10", "23:59:59") + CASE % "@t < '23:59:59.6'",
     {"oracle": "'23:59:59.6'", "postgres": "TIME '23:59:59.6'"}),
    (T3 + CASE % "@t < '23:59:59.99999999'", {"oracle": "'23:59:59.9999999'", "postgres": "TIME '24:00:00'"}),
    (T3 + "SELECT COUNT(*) AS v FROM orders WHERE @t = '13:45:10.1234'",
     {"oracle": "1 = 0", "postgres": "TIME '13:45:10.1234'"}),
)
SEVEN_GONE = ("TIME '13:45:10.123' = TIME '13:45:10.123'", "1 = 1", "TIME '00:00:00'")
OWN_TYPE = (
    ("DECLARE @d datetime = '2024-01-31 13:45:10'; SELECT NULLIF(@d, '2024-01-31 13:45:10.001') AS v",
     "13:45:10'", "13:45:10.001", None),
    ("DECLARE @d date = '2024-01-31'; " + CASE % "@d = '2024-01-31 13:45:10'", "DATE '2024-01-31'", "13:45:10", None),
    ("DECLARE @d datetime = '2024-01-31 13:45:10'; " + CASE % "@d = '2024-01-31 13:45:10.001'",
     "TIMESTAMP '2024-01-31 13:45:10.001'", None, "W06"),
)


def compared_digits(env):
    for text, expected in SEVEN:
        for target in env.targets:
            result = env.translate(text, target)
            flat = _flat(result.sql) if result.ok else ""
            env.check("%s: %s converts the text with 7 fraction digits (%s)" % (target, text, expected[target]),
                      result.ok and expected[target] in flat and not any(g in flat for g in SEVEN_GONE),
                      result.refusal or flat[-300:])
    for text, kept, gone, warning in OWN_TYPE:
        for target in env.targets:
            result = env.translate(text, target)
            flat = _flat(result.sql) if result.ok else ""
            warnings = [w.id for w in result.warnings] if result.ok else []
            env.check("%s: %s converts the text to the type of the other value (%s)" % (target, text, kept),
                      result.ok and kept in flat and (gone is None or gone not in flat)
                      and (warning is None or warning in warnings), result.refusal or (flat[-300:], warnings))


SUBJECT = (
    (T3 + CASE % "'13:45:10.1230' IN (@t)", {"oracle": "'13:45:10.123' IN ('13:45:10.123')",
                                              "postgres": "TIME '13:45:10.123' IN (TIME '13:45:10.123')"}),
    (T3 + CASE % "'13:45:10.1230' BETWEEN @t AND @t",
     {"oracle": "NLSSORT('13:45:10.123', 'NLS_SORT=UCA0700_DUCET_CI_VN') BETWEEN",
      "postgres": "TIME '13:45:10.123' BETWEEN"}),
    (D0 + CASE % "'2024-01-31 13:45:10.4' IN (@d)", {t: "TIMESTAMP '2024-01-31 13:45:10.4' IN" for t in
                                                     ("oracle", "postgres")}),
    (D0 + CASE % "'2024-01-31 13:45:10.4' BETWEEN @d AND @d", {t: "TIMESTAMP '2024-01-31 13:45:10.4' BETWEEN" for t
                                                               in ("oracle", "postgres")}),
    (D0 + "DECLARE @s varchar(40) = '2024-01-31 13:45:10.4'; " + CASE % "@s IN (@d)",
     {t: "TIMESTAMP '2024-01-31 13:45:10.4' IN" for t in ("oracle", "postgres")}),
)
SUBJECT_R50 = (T3 + CASE % "'abc' IN (@t)", T3 + CASE % "'abc' BETWEEN @t AND @t", D0 + CASE % "'abc' IN (@d)")
SUBJECT_TEXT = D0 + CASE % "'2024-01-31 13:45:10.4' BETWEEN @d AND '2024-02-01'"


def text_subject(env):
    for text, expected in SUBJECT:
        for target in env.targets:
            result = env.translate(text, target)
            flat = _flat(result.sql) if result.ok else ""
            env.check("%s: %s converts the text subject to the type of the values (%s)" % (target, text,
                                                                                           expected[target]),
                      result.ok and expected[target] in flat and "13:45:10.1230" not in flat,
                      result.refusal or flat[-300:])
    for text in SUBJECT_R50:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R50 (SQL Server Msg 241)" % (target, text), not result.ok
                      and result.refusal.id == "R50", result.refusal or _flat(result.sql)[-300:])
    for target in env.targets:
        result = env.translate(SUBJECT_TEXT, target)
        flat = _flat(result.sql) if result.ok else ""
        env.check("%s: %s compares the text with the text bound as text" % (target, SUBJECT_TEXT),
                  result.ok and "TIMESTAMP '2024-01-31 13:45:10.4' >= TIMESTAMP '2024-01-31 13:45:10'" in flat
                  and "'2024-01-31 13:45:10.4'" in flat.replace("TIMESTAMP '2024-01-31 13:45:10.4'", ""),
                  result.refusal or flat[-300:])


DTO = "CAST('2024-01-31 13:45:10 +00:00' AS datetimeoffset(0))"
OFFSET = (
    (CASE % (DTO + " = '2024-01-31 13:45:10.4 +00:00'"),
     {"oracle": "FROM_TZ(CAST(TIMESTAMP '2024-01-31 13:45:10.4' AS TIMESTAMP(9)), '+00:00')",
      "postgres": "(TIMESTAMP '2024-01-31 13:45:10.4' AT TIME ZONE INTERVAL '+00:00')"}),
    (CASE % ("'2024-01-31 21:45:10 +08:00' IN (" + DTO + ")"),
     {"oracle": "FROM_TZ(CAST(TIMESTAMP '2024-01-31 21:45:10' AS TIMESTAMP(9)), '+08:00') IN",
      "postgres": "(TIMESTAMP '2024-01-31 21:45:10' AT TIME ZONE INTERVAL '+08:00') IN"}),
    (CASE % (DTO + " BETWEEN '2024-01-31 13:45:10.4 +00:00' AND '2024-01-31 13:45:11 +00:00'"),
     {"oracle": "FROM_TZ(CAST(TIMESTAMP '2024-01-31 13:45:10.4' AS TIMESTAMP(9)), '+00:00')",
      "postgres": "(TIMESTAMP '2024-01-31 13:45:10.4' AT TIME ZONE INTERVAL '+00:00')"}),
    (CASE % (DTO + " = '2024-01-31T13:45:10Z'"),
     {"oracle": "FROM_TZ(CAST(TIMESTAMP '2024-01-31 13:45:10' AS TIMESTAMP(9)), '+00:00')",
      "postgres": "(TIMESTAMP '2024-01-31 13:45:10' AT TIME ZONE INTERVAL '+00:00') = (TIMESTAMP"}),
)
OFFSET_R50 = (CASE % (DTO + " = '2024-01-31 13:45:10 +15:00'"), CASE % (DTO + " = 'abc'"),
              CASE % (DTO + " > '0001-01-01 00:00:00 +01:00'"))


def offset_text(env):
    for text, expected in OFFSET:
        for target in env.targets:
            result = env.translate(text, target)
            flat = _flat(result.sql) if result.ok else ""
            env.check("%s: %s converts the text to datetimeoffset(7) (%s)" % (target, text, expected[target]),
                      result.ok and expected[target] in flat, result.refusal or flat[-300:])
    for text in OFFSET_R50:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R50 (SQL Server Msg 241 or 8114)" % (target, text), not result.ok
                      and result.refusal.id == "R50", result.refusal or _flat(result.sql)[-300:])


LIMITED = "(SELECT 10 AS n UNION ALL SELECT 9 ORDER BY 1 OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY)"
SETOP_UNDER = (
    ("SELECT 1 AS v WHERE 10 <> ALL " + LIMITED, "read"),
    ("SELECT 1 AS v WHERE 10 > ALL " + LIMITED, "read"),
    ("SELECT 1 AS v WHERE 9 = ALL " + LIMITED, "read"),
    ("SELECT 1 AS v WHERE 10 = SOME " + LIMITED, "read"),
    ("SELECT 1 AS v WHERE 9 < SOME " + LIMITED, "read"),
    ("SELECT 1 AS v FROM (SELECT 1 AS k) AS o GROUP BY k HAVING 10 <> ALL " + LIMITED, "read"),
    ("SELECT IIF(10 <> ALL " + LIMITED + ", 1, 0) AS v", "read"),
    ("SELECT CASE WHEN 9 = SOME " + LIMITED + " THEN 1 ELSE 0 END AS v", "read"),
    ("DELETE FROM t_kv WHERE 10 <> ALL " + LIMITED, "write"),
    ("UPDATE t_kv SET v = 'x' WHERE 10 = SOME " + LIMITED, "write"),
    ("INSERT INTO t_kv (k, v) SELECT 'zq', 'y' WHERE 10 <> ALL " + LIMITED, "write"),
)
SETOP_STATEMENT = (
    ("WITH c AS (SELECT 1 AS k) SELECT 10 AS n UNION ALL SELECT 9 ORDER BY 1 OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY",
     "read"),
    ("INSERT INTO t_kv (k, v) SELECT 'a1', 'x' UNION ALL SELECT 'a2', 'y' ORDER BY 1 OFFSET 0 ROWS FETCH NEXT 1 ROWS "
     "ONLY", "write"),
)


def setop_limit_parents(env):
    for text, mode in SETOP_UNDER:
        for target in env.targets:
            result = env.translate(text, target, mode=mode)
            env.check("%s: %s is R25 (SQL Server applies ORDER BY and the row limit to the last branch there)" % (
                target, text), not result.ok and result.refusal.id == "R25"
                and "after a set operation inside a subquery" in result.refusal.message,
                result.refusal or _flat(result.sql)[-300:])
    for text, mode in SETOP_STATEMENT:
        for target in env.targets:
            result = env.translate(text, target, mode=mode)
            env.check("%s: %s keeps its translation (the set operation of the statement)" % (target, text),
                      result.ok and ("FETCH NEXT 1 ROWS ONLY" in result.sql or "LIMIT 1" in result.sql),
                      result.refusal or _flat(result.sql)[-300:])


MIXED = "CAST('2024-01-31' AS date), CAST('2024-01-31 10:00:00.5' AS datetime2(1))"
RESULT_TYPE = (
    "DECLARE @k int = 3; SELECT CASE @k WHEN 1 THEN CAST('2024-01-31' AS date) WHEN 2 THEN CAST('2024-01-31 "
    "10:00:00.5' AS datetime2(1)) ELSE '2024-02-01 13:45:10.1234567' END AS v",
    "SELECT COALESCE(CAST(NULL AS date), CAST(NULL AS datetime2(1)), '2024-02-01 13:45:10.1234567') AS v",
    "SELECT IIF(1 = 0, IIF(1 = 0, CAST('2024-01-31' AS date), CAST('2024-01-31 10:00:00.5' AS datetime2(1))), "
    "'2024-02-01 13:45:10.1234567') AS v",
)


def result_type_text(env):
    for text in RESULT_TYPE:
        for target in env.targets:
            result = env.translate(text, target)
            flat = _flat(result.sql) if result.ok else ""
            env.check("%s: %s converts the text to the result type datetime2(1)" % (target, text),
                      result.ok and "TIMESTAMP '2024-02-01 13:45:10.1'" in flat and "DATE '2024-02-01'" not in flat,
                      result.refusal or flat[-300:])


LAZY_VALUES = (("time(0)", "'12:00:00'"), ("date", "'2024-01-31'"), ("datetime", "'2024-01-31 12:00:00'"),
               ("datetime2(3)", "'2024-01-31 12:00:00.123'"), ("smalldatetime", "'2024-01-31 12:00'"))
LAZY_FORMS = ("COALESCE(@v, 'N/A')", "ISNULL(@v, 'N/A')", "CASE WHEN @k = 1 THEN @v ELSE 'N/A' END",
              "CASE WHEN @k = 1 THEN 'N/A' ELSE @v END", "IIF(@k = 1, @v, 'N/A')", "CHOOSE(@k, @v, 'N/A')",
              "CASE @k WHEN 1 THEN @v ELSE 'N/A' END")
LAZY_ERROR = "'Conversion failed when converting date and/or time from character string: ' || 'N/A'"


def lazy_value_text(env):
    for dtype, value in LAZY_VALUES:
        head = "DECLARE @v %s = %s; DECLARE @k int = 1; " % (dtype, value)
        for form in LAZY_FORMS:
            text = head + "SELECT %s AS v" % form
            for target in env.targets:
                result = env.translate(text, target)
                flat = _flat(result.sql) if result.ok else ""
                late = "TO_NUMBER(" + LAZY_ERROR if target == "oracle" else "PG_BACKEND_PID()"
                env.check("%s: %s makes the text a run-time error where the target reads it" % (target, text),
                          result.ok and LAZY_ERROR in flat and late in flat, result.refusal or flat[-300:])
        text = head + "SELECT NULLIF(@v, 'N/A') AS v"
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R50 (NULLIF compares the text always: Msg 241)" % (target, text),
                      not result.ok and result.refusal.id == "R50", result.refusal or _flat(result.sql)[-300:])
    text = "DECLARE @v time(0) = '12:00:00'; SELECT COALESCE(@v, 'N/A') AS v"
    result = env.translate(text, "oracle")
    env.check("oracle: %s keeps the time value a text (TO_CHAR of the error)" % text, result.ok
              and "TO_CHAR(TO_NUMBER(" + LAZY_ERROR in _flat(result.sql), result.refusal or _flat(result.sql))


STAR_REFUSED = (
    ("SELECT 1 AS v WHERE 10 IN (SELECT * FROM (SELECT '10' AS c) AS t UNION SELECT '9')", "is a set operation whose"),
    ("SELECT 1 AS v WHERE 10 IN (SELECT t.* FROM (SELECT '10' AS c) AS t UNION SELECT '9')",
     "is a set operation whose"),
    ("SELECT 1 AS v WHERE 10 <> ALL (SELECT * FROM (SELECT '10' AS c) AS t UNION SELECT '9')",
     "is a set operation whose"),
    ("SELECT 1 AS v WHERE 10 IN (SELECT '9' UNION SELECT * FROM (SELECT '10' AS c) AS t)", "is a set operation whose"),
    ("SELECT 1 AS v WHERE 1 IN (SELECT * FROM (SELECT '1' AS c) AS t UNION ALL SELECT ' 1')",
     "is a set operation whose"),
    ("SELECT 1 AS v WHERE 10 IN (SELECT * FROM (SELECT '10' AS c) AS t)", "has the output * of a source"),
    ("SELECT 1 AS v WHERE 10 = ANY (SELECT * FROM (SELECT '10' AS c) AS t)", "has the output * of a source"),
    ("SELECT 1 AS a WHERE 1 IN (SELECT *)", "SELECT * without FROM (SQL Server: Msg 263"),
)
STAR_KEPT = (
    "SELECT 1 AS v WHERE 10 IN (SELECT * FROM (SELECT 10 AS c) AS t UNION SELECT 9)",
    "SELECT 1 AS v WHERE 10 IN (SELECT * FROM w_key UNION SELECT 9)",
    "SELECT 1 AS v WHERE 'b' IN (SELECT * FROM (SELECT 'a' AS c) AS t UNION SELECT 'b ')",
    "SELECT 1 AS v WHERE 10 IN (SELECT * FROM (SELECT 10 AS c) AS t)",
)
STAR_SUBJECT = ("SELECT 1 AS v FROM (VALUES ('10')) AS q(x) WHERE x IN (SELECT * FROM (SELECT 10 AS c) AS t UNION "
                "SELECT 9)")


def star_branch_output(env):
    for text, detail in STAR_REFUSED:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R25 (%s)" % (target, text, detail), not result.ok and result.refusal.id == "R25"
                      and detail in result.refusal.message, result.refusal or _flat(result.sql)[-300:])
    for text in STAR_KEPT:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s keeps its translation (no conversion of the * column)" % (target, text), result.ok,
                      result.refusal)
    for target in env.targets:
        result = env.translate(STAR_SUBJECT, target)
        flat = _flat(result.sql) if result.ok else ""
        env.check("%s: %s converts the text subject to int" % (target, STAR_SUBJECT),
                  result.ok and "WHERE x IN" not in flat and "WHERE X IN" not in flat, result.refusal or flat[-300:])


def _lanes(env):
    path = str(env.tool_dir / "tools")
    if path not in sys.path:
        sys.path.insert(0, path)
    return importlib.import_module("tsql_perf_lanes")


def _perf_run(n, sampled=True, load=4.0):
    return {"round": n, "loadavg_before": [load, 0, 0], "loadavg_after": [load, 0, 0],
            "groups": {g: {"p95": 5.0 if sampled else None, "n": 10 if sampled else 0}
                       for g in ("all", "hand", "generated")}, "over_case_limit": []}


def perf_no_sample(env):
    lanes = _lanes(env)
    cases = (
        ("a judged tree with no translation sample", [_perf_run(1, False), _perf_run(2, False)], None, 2,
         "- head: the counted runs timed no translation: no report"),
        ("--only with no translation sample", [_perf_run(1, False)], "dml/not-a-case", 2,
         "the counted runs timed no translation: no report"),
        ("a sampled tree still keeps its limits", [_perf_run(1), _perf_run(2)], None, 0, "every limit kept"),
        ("a run with no sample at a load of 9 does not count either", [_perf_run(1, False, 9.0), _perf_run(2)], None,
         0, "every limit kept in 1 counted round(s)"),
    )
    for name, rounds, only, code, needle in cases:
        report = {"trees": ["/w/base", "/w/head"], "only": only,
                  "summary": {"/w/base": {"rounds": [_perf_run(1)]}, "/w/head": {"rounds": rounds}}}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got = lanes.report_code(report)
        env.check("perf report: %s gives exit %d" % (name, code), got == code and needle in out.getvalue(),
                  [got, out.getvalue()[-300:]])
    err, got = io.StringIO(), None
    with contextlib.redirect_stderr(err):
        try:
            lanes.main(["--code", str(env.tool_dir), "--only", "dml/not-a-case,dml/i01_values_one", "--rounds", "1"])
        except SystemExit as stop:
            got = stop.code
    env.check("perf lanes: --only with an unknown case id is a usage error (exit 2) before any run",
              got == 2 and "do not have: dml/not-a-case" in err.getvalue()
              and "dml/i01_values_one" not in err.getvalue().split("do not have:")[-1], [got, err.getvalue()[-300:]])


EDGE_ROW = " FROM w_edge AS e WHERE e.id = %d"
OFFSET_LOCAL = (
    (CASE % "e.e_date = '2024-02-29 13:45:10 +08:00'" + EDGE_ROW % 73,
     {"oracle": "DATE '2024-02-29'", "postgres": "DATE '2024-02-29'"}),
    (CASE % "'2024-02-29 13:45:10 +08:00' BETWEEN e.e_date AND CAST('2024-02-01' AS date)" + EDGE_ROW % 73,
     {"oracle": "DATE '2024-02-29' BETWEEN", "postgres": "DATE '2024-02-29' BETWEEN"}),
    (CASE % "e.e_dt2 < '2024-02-29 13:45:10 +08:00'" + EDGE_ROW % 93,
     {"oracle": "TIMESTAMP '2024-02-29 13:45:10'", "postgres": "TIMESTAMP '2024-02-29 13:45:10'"}),
    (CASE % "CAST('13:45:10' AS time(0)) = '2024-02-29 13:45:10 +08:00'",
     {"oracle": "CASE WHEN 1 = 1", "postgres": "TIME '13:45:10'"}),
)
OFFSET_DATETIME = CASE % "e.e_dtm = '2024-02-29 13:45:10 +08:00'" + EDGE_ROW % 73


def offset_local_text(env):
    for text, expected in OFFSET_LOCAL:
        for target in env.targets:
            result = env.translate(text, target)
            flat = _flat(result.sql) if result.ok else ""
            env.check("%s: %s reads the local part of the text (%s)" % (target, text, expected[target]),
                      result.ok and expected[target] in flat and "+08:00" not in flat, result.refusal or flat[-300:])
    for target in env.targets:
        result = env.translate(OFFSET_DATETIME, target)
        env.check("%s: %s is R50 (a datetime value: SQL Server Msg 241)" % (target, OFFSET_DATETIME),
                  not result.ok and result.refusal.id == "R50", result.refusal or _flat(result.sql)[-300:])


R01 = "DECLARE @r real = 0.1; "
WIDEN = (
    (R01 + "DECLARE @v float = @r / 3.0; SELECT @v AS v",
     {"oracle": "SELECT TO_BINARY_DOUBLE( CASE WHEN ( 0.10000000149011612E0F / 3.0 )",
      "postgres": "AS REAL) / CAST(3.0 AS REAL) AS DOUBLE PRECISION) AS v"}),
    (R01 + "DECLARE @v float = ISNULL(@r, 0); SELECT @v AS v",
     {"oracle": "TO_BINARY_DOUBLE(COALESCE(0.10000000149011612E0F, 0))",
      "postgres": "AS REAL), 0) AS DOUBLE PRECISION) AS v"}),
    (R01 + "DECLARE @v float = (SELECT @r); SELECT @v AS v",
     {"oracle": "TO_BINARY_DOUBLE(( SELECT 0.10000000149011612E0F FROM DUAL ))",
      "postgres": "AS REAL) ) AS DOUBLE PRECISION) AS v"}),
    (R01 + "DECLARE @v float; SET @v = @r; SELECT @v AS v",
     {"oracle": "SELECT 0.10000000149011612E0D AS", "postgres": "AS REAL) AS DOUBLE PRECISION) AS v"}),
)
WIDEN_KEPT = ("DECLARE @f float = (SELECT rating FROM products WHERE product_id = 5); DECLARE @v float = @f; "
              "SELECT @v AS v")


def real_into_float(env):
    for text, expected in WIDEN:
        for target in env.targets:
            result = env.translate(text, target)
            flat = _flat(result.sql) if result.ok else ""
            env.check("%s: %s widens the real value to float (%s)" % (target, text, expected[target]),
                      result.ok and expected[target] in flat, result.refusal or flat[-300:])
    for target in env.targets:
        result = env.translate(WIDEN_KEPT, target)
        flat = _flat(result.sql) if result.ok else ""
        env.check("%s: %s keeps the float value as it is" % (target, WIDEN_KEPT),
                  result.ok and "TO_BINARY_DOUBLE" not in flat and "DOUBLE PRECISION" not in flat,
                  result.refusal or flat[-300:])


REAL_FOLD = (
    (R01 + "DECLARE @v float = @r * 3; SELECT @v AS v", "SELECT 0.30000001192092896E0D AS"),
    (R01 + "DECLARE @s real = 0.2; DECLARE @v float = @r + @s; SELECT @v AS v", "SELECT 0.30000001192092896E0D AS"),
    ("DECLARE @r real = 16777217; DECLARE @v float = @r + 1; SELECT @v AS v", "SELECT 16777216.0E0D AS"),
    (R01 + "DECLARE @v decimal(12,10) = @r * 3; SELECT @v AS v", "SELECT 0.3000000119 AS"),
    (R01 + "DECLARE @v float = @r * 3; SET @v = @v * 3; SELECT @v AS v", "SELECT 0.9000000357627869E0D AS"),
    (R01 + "DECLARE @v float = @r * 3 + 1E0; SELECT @v AS v", "SELECT 1.300000011920929E0D AS"),
    ("DECLARE @f float = 0.1; DECLARE @v float = @f * 3; SELECT @v AS v", "SELECT 0.30000000000000004E0D AS"),
)


def real_constant_fold(env):
    for text, expected in REAL_FOLD:
        result = env.translate(text, "oracle")
        flat = _flat(result.sql) if result.ok else ""
        env.check("oracle: %s folds to %s" % (text, expected), result.ok and expected in flat,
                  result.refusal or flat[-300:])


ROUNDS = (
    ("DECLARE @f float = 0.1; SELECT ROUND(@f, 1) * 3 AS v", "END AS DOUBLE PRECISION) * 3 AS v"),
    ("DECLARE @f float = 0.1; SELECT ROUND(@f, 1, 1) * 3 AS v", "END AS DOUBLE PRECISION) * 3 AS v"),
    ("SELECT ROUND(rating, 1) AS v FROM products", "END AS DOUBLE PRECISION) AS v FROM products"),
    ("DECLARE @f float = 0.1; DECLARE @v float = ROUND(@f, 2); SELECT @v AS v", "END AS DOUBLE PRECISION) AS v"),
)


def float_round_type(env):
    for text, expected in ROUNDS:
        result = env.translate(text, "postgres")
        flat = _flat(result.sql) if result.ok else ""
        env.check("postgres: %s is DOUBLE PRECISION (%s)" % (text, expected), result.ok and expected in flat
                  and flat.startswith("SELECT CAST(CASE WHEN"), result.refusal or flat[-300:])


CHECKS = [compared_digits, text_subject, offset_text, setop_limit_parents, result_type_text, lazy_value_text,
          star_branch_output, perf_no_sample, offset_local_text, real_into_float, real_constant_fold,
          float_round_type]
