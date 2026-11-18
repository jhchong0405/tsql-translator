"""Static checks of group gy (no engine, no database).
"""


def _flat(sql):
    return " ".join((sql or "").split())


def _refused(result, needle=""):
    return not result.ok and result.refusal.id == "R25" and needle in result.refusal.message \
        and "internal" not in result.refusal.message


TEXT_BIT = (
    ("a varchar column compared with a bit", "SELECT CASE WHEN e.e_vc = CAST('1' AS bit) THEN 'eq' END AS v "
     "FROM w_edge AS e"),
    ("a char column BETWEEN two bits", "SELECT CASE WHEN e.e_ch BETWEEN CAST('1' AS bit) AND CAST('0' AS bit) "
     "THEN 'in' END AS v FROM w_edge AS e"),
    ("a simple CASE of a varchar column and a bit", "SELECT CASE e.e_vc WHEN CAST('1' AS bit) THEN 'eq' END AS v "
     "FROM w_edge AS e"),
    ("a union of a varchar column and a bit", "SELECT u.x AS v FROM (SELECT e.e_vc AS x FROM w_edge AS e UNION ALL "
     "SELECT CAST('1' AS bit)) AS u"),
    ("a VALUES list of a varchar and a bit", "SELECT d.x AS v FROM (VALUES (CAST('NaN' AS varchar(40))), "
     "(CAST('1' AS bit))) AS d(x)"),
)


def text_bit(env):
    """A text compared with a bit, or in a union or VALUES column of a bit, converts to bit on SQL Server ('NaN'
    raises Msg 245, '17' is 1): the text gets the text-to-bit recipe (its TRUE / FALSE / digit test), where the
    targets compared a text with a boolean or a NUMBER (a type error for every value, the ERR_CLASS cells of the
    implicit matrix)."""
    for label, text in TEXT_BIT:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s converts the text to bit" % (target, label),
                      result.ok and "UPPER(TRIM(" in _flat(result.sql) and "= 'TRUE'" in _flat(result.sql),
                      result.refusal or _flat(result.sql)[:300])
    for target in env.targets:
        result = env.translate("SELECT CASE WHEN e.e_bit = 'TRUE' THEN 1 END AS v FROM w_edge AS e", target)
        want = "E_BIT = 1" if target == "oracle" else "e_bit = TRUE"
        env.check("%s: a bit column compared with a text literal keeps the literal fold" % target,
                  result.ok and want in _flat(result.sql), result.refusal or result.sql)


def union_date_float(env):
    """Oracle: CAST(u.x AS float) of a derived column of a union of a date and a datetime (a TIMESTAMP(3) there)
    takes the day count that reads both storages (the DATE form gave ORA-00932, an INTERVAL)."""
    text = ("SELECT CAST(u.x AS float) AS v FROM (SELECT e.e_date AS x FROM w_edge AS e UNION ALL SELECT e.e_dtm "
            "FROM w_edge AS e) AS u")
    result = env.translate(text, "oracle")
    env.check("oracle: the day count of a derived datetime column reads a TIMESTAMP", result.ok
              and "CAST((CAST(u.x AS DATE) - DATE '1900-01-01') +" in _flat(result.sql),
              result.refusal or result.sql)
    result = env.translate("SELECT CAST(e.e_dtm AS float) AS v FROM w_edge AS e", "oracle")
    env.check("oracle: the day count of a catalogue DATE column keeps the DATE form", result.ok
              and "CAST(e.E_DTM - DATE '1900-01-01' AS BINARY_DOUBLE)" in _flat(result.sql)
              or "CAST((CAST(e.E_DTM AS DATE)" in _flat(result.sql), result.refusal or result.sql)


COMPARE_TYPES = (
    ("a varchar column compared with a tinyint", "SELECT 1 AS v FROM w_edge AS e WHERE e.e_vc = e.e_ti", "int"),
    ("a varchar column compared with a smallint", "SELECT 1 AS v FROM w_edge AS e WHERE e.e_vc > e.e_si", "int"),
    ("a varchar column compared with a time(3)",
     "SELECT 1 AS v FROM w_edge AS e WHERE e.e_vc = CAST('13:45:10.123' AS time(3))", "time(7)"),
    ("a varchar column BETWEEN two datetime2(3)",
     "SELECT 1 AS v FROM w_edge AS e WHERE e.e_vc BETWEEN CAST('2024-01-01' AS datetime2(3)) AND "
     "CAST('2025-01-01' AS datetime2(3))", "datetime2(7)"),
    ("a varchar column IN tinyint items", "SELECT 1 AS v FROM w_edge AS e WHERE e.e_vc IN (e.e_ti, e.e_ti)", "int"),
)


def compare_types(env):
    """Decision f (measured on SQL Server 2022 against the explicit CAST of each implicit cell): in a comparison
    context a text compared with a tinyint or smallint is read as an int ('256' = CAST(1 AS tinyint) is false,
    CAST('256' AS tinyint) raises Msg 244) and a text compared with a time, datetime2 or datetimeoffset value is read
    with 7 fraction digits; every other context and type is the CAST of the type of highest precedence."""
    from tsql_translator import tsql_edges
    from sqlglot import exp
    for label, text, want in COMPARE_TYPES:
        for target in env.targets:
            ledger = {}
            original = tsql_edges.implicit_cast

            def spy(value, required, context, shape=None, seen=ledger):
                text = required.sql(dialect="tsql").lower().replace(" ", "")
                seen.setdefault(context, set()).add("int" if text == "integer" else text)
                return original(value, required, context, shape)
            tsql_edges.implicit_cast = spy
            try:
                result = env.translate(text, target)
            finally:
                tsql_edges.implicit_cast = original
            types = set().union(*ledger.values()) if ledger else set()
            env.check("%s: %s converts the text to %s" % (target, label, want),
                      want in types or (result.ok is False and "internal" not in result.refusal.message
                                        and want.split("(")[0] in result.refusal.message.lower()),
                      (sorted(types), result.refusal))
    source = exp.DataType.build("varchar(40)", dialect="tsql")
    for required, context, want in (("tinyint", "compare", "INTEGER"), ("tinyint", "result", "TINYINT"),
                                    ("time(3)", "between", "TIME(7)"), ("datetime2(3)", "first", "DATETIME2(3)"),
                                    ("decimal(5,2)", "compare", "NUMERIC(5, 2)")):
        got = tsql_edges.compare_required(source, exp.DataType.build(required, dialect="tsql"), context)
        env.check("compare_required(varchar(40), %s, %s) is %s" % (required, context, want),
                  got.sql(dialect="tsql").upper() == want, got.sql(dialect="tsql"))


DATETIME_PLUS = (
    ("smalldatetime + an int has the range guard", "SELECT e.e_sdt + 17 AS v FROM w_edge AS e",
     "> TIMESTAMP '2079-06-06 23:59:00'", "> TIMESTAMP '2079-06-06 23:59:00'"),
    ("smalldatetime + a money value rounds to the minute",
     "SELECT e.e_sdt + CAST('1234.5678' AS money) AS v FROM w_edge AS e", "DATE_TRUNC('minute', CAST(DATE_TRUNC(",
     "TRUNC(CAST(CAST(CAST(TRUNC("),
    ("datetime + a money value is on the datetime grid", "SELECT e.e_dtm + CAST('1234.5678' AS money) AS v FROM "
     "w_edge AS e", "* 300) / 300", "* 300) / 300"),
    ("datetime + a bit adds its integer", "SELECT e.e_dtm + CAST('1' AS bit) AS v FROM w_edge AS e",
     "CAST(TRUE AS INT) * INTERVAL '1 day'", "e.E_DTM + 1"),
    ("datetime - an int has the year guard", "SELECT e.e_dtm - 100000 AS v FROM w_edge AS e",
     "* 3000000000 AS INT)", "* 10000000000 AS NUMBER(10))"),
)


def datetime_plus(env):
    """D04: SQL Server converts n to the type of the datetime value and raises
    Msg 8115 when the sum leaves its range; smalldatetime 2079-06-06 23:59 + 17 and smalldatetime + 1234.5678 were
    silent on both targets, datetime + 1234.5678 on an Oracle DATE lost the fraction, datetime + a bit was a type
    error on PostgreSQL."""
    for label, text, pg, ora in DATETIME_PLUS:
        for target in env.targets:
            result = env.translate(text, target)
            want = pg if target == "postgres" else ora
            env.check("%s: %s" % (target, label), result.ok and want in _flat(result.sql),
                      result.refusal or _flat(result.sql)[:300])


def judge_1840(env):
    """The judge classes ORA-01840 ("input value not long enough for date format": TO_DATE of the text '17') with
    the SQL Server conversion errors of a text into a date type (Msg 241, Msg 295): the same meaning, the text is no
    date (the ERR_CLASS cells rci_in_list_lit_vc_v1_date and _sdt)."""
    import check_tsql_engines as engines
    for msg in ("Msg 241: Conversion failed when converting date and/or time from character string.",
                "Msg 295: Conversion failed when converting character string to smalldatetime data type."):
        ms = engines.error_classes("mssql", msg)
        env.check("judge: %s and ORA-01840 share a class" % msg[:7],
                  bool(ms & engines.error_classes("oracle", "DatabaseError: ORA-01840: input value not long enough "
                                                            "for date format")), sorted(ms))
    ms = engines.error_classes("mssql", "Msg 245: Conversion failed when converting the varchar value 'x' to int.")
    env.check("judge control: Msg 245 and ORA-01438 share no class",
              not ms & engines.error_classes("oracle", "ORA-01438: value larger than specified precision"),
              sorted(ms))


def decimal_text_fold(env):
    """A decimal literal folded into a text type keeps its fixed-point text with
    the scale of the literal (SQL Server: ISNULL(CAST(NULL AS varchar(20)), 0.0000001) is '0.0000001')."""
    for text, want in (("SELECT ISNULL(CAST(NULL AS varchar(20)), 0.0000001) AS v", "'0.0000001'"),
                       ("SELECT ISNULL(CAST(NULL AS varchar(20)), -0.00000010) AS v", "'-0.00000010'"),
                       ("SELECT ISNULL(CAST(NULL AS varchar(20)), 007.50) AS v", "'7.50'")):
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s folds to %s" % (target, text, want), result.ok and want in result.sql
                      and "E-" not in result.sql, result.refusal or result.sql)


def int_division_guard(env):
    """The guard of an int expression checks its final value also when the top
    is a division or a modulo (``(e_int + 1) / 1`` is 2147483648 on Oracle where SQL Server raises Msg 8115); the
    range of the operands keeps ``e_int / 2`` unguarded."""
    result = env.translate("SELECT (e.e_int + 1) / 1 AS v FROM w_edge AS e", "oracle")
    env.check("oracle: (e_int + 1) / 1 is guarded", result.ok and "NOT TRUNC(" in _flat(result.sql)
              and "BETWEEN -2147483648 AND 2147483647" in _flat(result.sql), result.refusal or result.sql)
    result = env.translate("SELECT e.e_int / 2 AS v FROM w_edge AS e", "oracle")
    env.check("oracle: e_int / 2 is not guarded (its range stays in int)", result.ok
              and "BETWEEN" not in _flat(result.sql), result.refusal or result.sql)


def float_exit(env):
    """Oracle float literals are BINARY_DOUBLE
    literals (9007199254740993E0 = 9007199254740992E0 is true, as on SQL Server) and the exit of their arithmetic
    raises the SQL Server error class for Infinity and NaN: a division by zero (ORA-01476), SQRT and LOG an invalid
    argument (ORA-01428), the others an overflow (ORA-01438); PostgreSQL reads a float literal as double precision."""
    for text, needles in (("SELECT CASE WHEN 9007199254740993E0 = 9007199254740992E0 THEN 1 ELSE 0 END AS v",
                           ("9007199254740993E0D = 9007199254740992E0D",)),
                          ("SELECT e.e_flt / e.e_int AS v FROM w_edge AS e",
                           ("IS INFINITE", "WHEN e.E_INT = 0 THEN 1 / 0")),
                          ("SELECT SQRT(e.e_flt) AS v FROM w_edge AS e", ("IS NAN", "LN(LENGTH('x') * 0)")),
                          ("SELECT EXP(e.e_flt) AS v FROM w_edge AS e", ("IS INFINITE", "AS NUMBER(1))"))):
        result = env.translate(text, "oracle")
        env.check("oracle: %s" % text, result.ok and all(n in _flat(result.sql) for n in needles),
                  result.refusal or _flat(result.sql)[:300])
    result = env.translate("SELECT e.e_flt / e.e_int AS v FROM w_edge AS e GROUP BY e.e_flt / e.e_int", "oracle")
    env.check("oracle: a grouped float division raises a division by zero without its divisor alone "
              "(ORA-00979)",
              result.ok and "THEN 1 / 0 ELSE" in _flat(result.sql) and "E_INT = 0" not in _flat(result.sql),
              result.refusal or result.sql)


def utf16_lengths(env):
    """LEN and DATALENGTH of an nvarchar value
    count UTF-16 code units on both targets (DATALENGTH of an emoji is 4, LEN 2)."""
    for text, ora, pg in (("SELECT DATALENGTH(e.e_nvc) AS v FROM w_edge AS e", "2 * LENGTH2(", "REGEXP_REPLACE("),
                          ("SELECT LEN(e.e_nvc) AS v FROM w_edge AS e", "LENGTH2(RTRIM(", "\\u0001-\\uffff")):
        for target in env.targets:
            result = env.translate(text, target)
            want = ora if target == "oracle" else pg
            env.check("%s: %s counts UTF-16 code units" % (target, text), result.ok and want in result.sql,
                      result.refusal or result.sql)
    result = env.translate("SELECT LEN(N'\U0001F600 ') AS v", "postgres")
    env.check("postgres: LEN of an emoji literal folds to 2", result.ok and "2 AS v" in _flat(result.sql),
              result.refusal or result.sql)


def national_results(env):
    """An Oracle result that mixes an
    NVARCHAR2 value with a VARCHAR2 value or a text literal converts the latter with TO_NCHAR (ORA-12704)."""
    for text, needle in (("SELECT COALESCE(n, CAST(N'fallback' AS nvarchar(10))) AS v FROM blank_vals",
                          "TO_NCHAR(CAST('fallback' AS VARCHAR2(10 CHAR)))"),
                         ("SELECT CASE WHEN id = 1 THEN n ELSE 'x' END AS v FROM blank_vals", "ELSE TO_NCHAR('x')"),
                         ("SELECT s FROM blank_vals UNION ALL SELECT n FROM blank_vals", "TO_NCHAR(S)")):
        result = env.translate(text, "oracle", category="query")
        env.check("oracle: %s" % text, result.ok and needle in _flat(result.sql), result.refusal or result.sql)
    result = env.translate("SELECT COALESCE(s, CAST(N'fallback' AS nvarchar(10))) AS v FROM blank_vals", "oracle",
                           category="query")
    env.check("oracle: a result of VARCHAR2 values only has no TO_NCHAR", result.ok
              and "TO_NCHAR" not in result.sql, result.refusal or result.sql)


def pivot_in_list(env):
    """Step 4: the IN list of a PIVOT names its output columns, no value edge."""
    text = ("SELECT order_id, [1], [2] FROM (SELECT order_id, line_no, qty FROM order_lines) s PIVOT (SUM(qty) FOR "
            "line_no IN ([1], [2])) pv")
    for target in env.targets:
        result = env.translate(text, target, category="funcs")
        env.check("%s: a PIVOT translates (no edge for its IN list)" % target, result.ok, result.refusal)


def overflow_raise_made(env):
    """Step 4: the nodes of ``raise_overflow`` are target SQL made by X05, so the conversion owner does not
    read the guard of a V01 value as a value of unknown type (the 11 refusals of
    ``LENGTH(TO_CHAR(."""
    text = ("DECLARE @t int = 10; SELECT @t = @t + SUM(qty) FROM order_lines WHERE order_id = 1007; SELECT @t * 2 AS u "
            "FROM orders WHERE order_id = 1001")
    result = env.translate(text, "oracle", category="query")
    env.check("oracle: the int guard of a V01 sum translates", result.ok, result.refusal)


def typed_null_precedence(env):
    """A typed NULL takes part in the type of highest precedence (COALESCE(CAST(NULL AS tinyint), '300') is tinyint
    and raises Msg 244 on SQL Server; the result was the text '300' on PostgreSQL, ORA-00932 on Oracle)."""
    for target in env.targets:
        result = env.translate("SELECT COALESCE(CAST(NULL AS tinyint), '300') AS v", target)
        env.check("%s: COALESCE(CAST(NULL AS tinyint), '300') converts the text to tinyint" % target,
                  result.ok and ", '300')" not in _flat(result.sql) and "LENGTH('300') + 10" in _flat(result.sql),
                  result.refusal or result.sql)


def sequence_subquery_clauses(env):
    """Step 6 (measured on SQL Server 2022): NEXT VALUE FOR over a derived table or with an IN subquery
    that has TOP, OFFSET or ORDER BY runs; the statement's own TOP and ORDER BY raise Msg 11739 and 11723."""
    for text in ("SELECT NEXT VALUE FOR seq_dml AS v FROM (SELECT TOP 1 e.id FROM w_edge AS e ORDER BY e.id) AS t",
                 "SELECT NEXT VALUE FOR seq_dml AS v FROM w_edge AS e WHERE e.id IN (SELECT TOP 1 x.id FROM w_edge "
                 "AS x ORDER BY x.id)"):
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s translates" % (target, text[:70]), result.ok, result.refusal)
    for text, msg in (("SELECT TOP 1 NEXT VALUE FOR seq_dml AS v FROM w_edge AS e", "11739"),
                      ("SELECT NEXT VALUE FOR seq_dml AS v FROM w_edge AS e ORDER BY e.id", "11723")):
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is refused as Msg %s" % (target, text[:60], msg), _refused(result, msg),
                      result.refusal or result.sql)


def literal_guards(env):
    """A text literal compared with a bit variable keeps X15 (the variable is an integer on PostgreSQL); an integer
    text literal operand has its value as the range of the int guard ('1' + 1 has no guard); a float function of an
    int value takes its float, so it has the float exit guard of a BINARY_DOUBLE."""
    text = "DECLARE @b bit = 0; SELECT order_id FROM orders WHERE @b IN ('', '1')"
    result = env.translate(text, "postgres", category="query")
    env.check("postgres: a bit variable IN text literals stays an integer compare", result.ok
              and "TRUE" not in result.sql.upper() and "FALSE" not in result.sql.upper(), result.refusal or result.sql)
    result = env.translate("SELECT '1' + 1 AS v", "oracle")
    env.check("oracle: '1' + 1 has no int guard", result.ok and "BETWEEN" not in result.sql,
              result.refusal or result.sql)
    result = env.translate("SELECT SQRT(15) AS v", "oracle")
    env.check("oracle: SQRT(15) computes on the BINARY_DOUBLE of 15", result.ok and "SQRT(TO_BINARY_DOUBLE(15))" in
              " ".join(result.sql.split()), result.refusal or result.sql)


def bit_literal_compare(env):
    """A text literal compared with a bit (=, <, BETWEEN, IN, NULLIF) converts to bit as SQL Server converts it ('17'
    is 1, 'NaN' raises Msg 245): an integer text folds, another text gets the text-to-bit recipe; on PostgreSQL the
    folded value is 1 or 0 next to a bit variable (an INT there) and TRUE or FALSE next to a bit column. The X15 fold
    of only '0', '1', 'true' and 'false' in = and IN left '17' as a text (SILENT on Oracle, LOUD on PostgreSQL) and
    NULLIF('NaN', e_bit) raised ORA-00932 (the ERR_CLASS cells of the implicit matrix). A blank text cast to bit is
    FALSE on PostgreSQL (the 0 of L06 did not match a boolean column in a union)."""
    cases = (
        ("NULLIF of a text and a bit column", "SELECT NULLIF('17', e.e_bit) AS v FROM w_edge AS e",
         {"oracle": "WHEN 1 = e.E_BIT THEN NULL ELSE '17'", "postgres": "WHEN TRUE = e.e_bit THEN NULL ELSE '17'"}),
        ("a text BETWEEN bits", "SELECT CASE WHEN '17' BETWEEN e.e_bit AND CAST('0' AS bit) THEN 1 END AS v "
         "FROM w_edge AS e", {"oracle": "WHEN 1 BETWEEN e.E_BIT AND 0", "postgres": "WHEN TRUE BETWEEN e.e_bit AND "
                                                                                  "FALSE"}),
        ("a text < a bit column", "SELECT CASE WHEN '17' < e.e_bit THEN 1 END AS v FROM w_edge AS e",
         {"oracle": "WHEN 1 < e.E_BIT", "postgres": "WHEN TRUE < e.e_bit"}),
        ("a text IN bits", "SELECT CASE WHEN '17' IN (e.e_bit, CAST('0' AS bit)) THEN 1 END AS v FROM w_edge AS e",
         {"oracle": "WHEN 1 IN (e.E_BIT, 0)", "postgres": "WHEN TRUE IN (e.e_bit, FALSE)"}),
        ("a bit variable = a text", "DECLARE @b bit = 1; SELECT CASE WHEN @b = '17' THEN 1 END AS v",
         {"oracle": "WHEN 1 = 1", "postgres": "WHEN 1 = 1"}),
        ("a simple CASE of a varchar column and a CAST to bit", "SELECT CASE e.e_vc WHEN CAST('1' AS bit) THEN 1 "
         "END AS v FROM w_edge AS e", {"oracle": "THEN 0 WHEN TRIM(e.E_VC) IS NULL", "postgres": "END WHEN TRUE THEN 1"}),
        ("NULLIF of a bit variable and a blank text", "DECLARE @b bit = 0; SELECT NULLIF(@b, '') AS v",
         {"oracle": "NULLIF(0, 0)", "postgres": "NULLIF(0, 0)"}),
        ("a blank text in a union with a bit column", "SELECT '   ' AS x UNION ALL SELECT e.e_bit FROM w_edge AS e",
         {"oracle": "SELECT 0 AS \"x\" FROM DUAL UNION ALL", "postgres": "SELECT FALSE AS x UNION ALL"}),
    )
    for label, text, wants in cases:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s converts the text to bit" % (target, label),
                      result.ok and wants[target] in _flat(result.sql), result.refusal or _flat(result.sql)[:300])
    for target in env.targets:
        result = env.translate("SELECT NULLIF('NaN', e.e_bit) AS v FROM w_edge AS e", target)
        env.check("%s: NULLIF('NaN', e_bit) converts 'NaN' with the text-to-bit recipe" % target,
                  result.ok and "UPPER(TRIM('NaN')) = 'TRUE'" in _flat(result.sql), result.refusal or result.sql)


def dto_local_once(env):
    """Oracle: a text column read into time, date or datetime2 takes the local part of a datetimeoffset text in one
    CASE branch with the parse branches that read that part; the other texts keep the whole parse of the text. The
    local part was written into each of the about 60 readings of the parse, and 6 x TRY_CAST(s AS time(0)) grew to
    129,810 bytes."""
    cols = ", ".join("TRY_CAST(s AS time(0)) AS c%d" % i for i in range(6))
    result = env.translate("SELECT id, %s FROM samples" % cols, "oracle", category="dates")
    env.check("oracle: 6 x TRY_CAST(s AS time(0)) stays below 120 KB", result.ok and len(result.sql) < 120 * 1024,
              result.refusal or len(result.sql or ""))
    result = env.translate("SELECT TRY_CAST(s AS datetime2(3)) AS c FROM samples", "oracle", category="dates")
    sql = _flat(result.sql)
    env.check("oracle: the local part of a datetimeoffset text is read in one branch",
              result.ok and sql.count("14:00) *$'") <= 20 and "CASE WHEN REGEXP_LIKE(S, '^( *[0-9]{4}" in sql,
              result.refusal or sql.count("14:00) *$'"))


def four_part_r11(env):
    """A four-part name is R11 before the edge pass, which gave the decision j refusal (R25) for the unknown type
    of its columns."""
    for target in env.targets:
        result = env.translate("SELECT code FROM loopsrv.probe_fixture.dbo.customers WHERE customer_id = 1", target,
                               category="select")
        env.check("%s: a four-part name is R11" % target, not result.ok and result.refusal.id == "R11",
                  result.refusal or result.sql)


def raise_null_test(env):
    """The run-time overflow of ``raise_overflow`` is NULL exactly when its value is NULL (``tsql_strict``): the NULL
    test of a guarded count reads the count, the
    NULL test of SPACE(2.7) on Oracle read the error itself and raised ORA-01438 on every row (funcs corpus
    count_literal and 9 more)."""
    result = env.translate("SELECT '[' + SPACE(2.7) + ']' AS e", "oracle", category="funcs")
    env.check("oracle: the NULL test of SPACE(2.7) does not read the overflow error",
              result.ok and "+ 10 AS NUMBER(1)) IS NULL" not in _flat(result.sql), result.refusal or result.sql)


def lob_length(env):
    """Oracle LENGTH2 does not take a LOB (ORA-00932 on the CLOB column orders.remarks: funcs len_clob): LEN and
    DATALENGTH of a CLOB column or a max value keep LENGTH; an nvarchar value of a declared length counts UTF-16
    units with LENGTH2."""
    result = env.translate("SELECT LEN(remarks) AS l, DATALENGTH(remarks) AS d FROM orders", "oracle",
                           category="funcs")
    env.check("oracle: LEN and DATALENGTH of a CLOB column use LENGTH", result.ok and "LENGTH2" not in result.sql,
              result.refusal or result.sql)
    result = env.translate("SELECT LEN(CAST(N'ab' AS nvarchar(max))) AS a", "oracle", category="funcs")
    env.check("oracle: LEN of an nvarchar(max) value uses LENGTH", result.ok and "LENGTH2" not in result.sql,
              result.refusal or result.sql)
    result = env.translate("SELECT LEN(CAST(N'ab' AS nvarchar(10))) AS a", "oracle", category="funcs")
    env.check("oracle: LEN of an nvarchar(10) value uses LENGTH2", result.ok and "LENGTH2(" in result.sql,
              result.refusal or result.sql)


CHECKS = [text_bit, union_date_float, compare_types, datetime_plus, judge_1840, decimal_text_fold, int_division_guard,
          float_exit, utf16_lengths, national_results, pivot_in_list, overflow_raise_made, typed_null_precedence,
          sequence_subquery_clauses, literal_guards, bit_literal_compare,
          dto_local_once, four_part_r11, raise_null_test,
          lob_length]
