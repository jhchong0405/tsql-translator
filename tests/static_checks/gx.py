"""Static checks of group gx (no engine, no database).
"""

from .gq import required_verdict


def _flat(sql):
    return " ".join((sql or "").split())


def _refused(result, needle=""):
    return not result.ok and result.refusal.id == "R25" and needle in result.refusal.message \
        and "internal" not in result.refusal.message


APART_FORMS = (
    ("BETWEEN of a text literal and two decimal bounds of different scales",
     "SELECT 1 AS v WHERE '1.4' BETWEEN CAST(1 AS decimal(2,0)) AND CAST(1.3 AS decimal(2,1))",
     ("1 >= CAST(1 AS", "1.4 <= CAST(1.3 AS")),
    ("NOT BETWEEN of the same values",
     "SELECT 1 AS v WHERE '1.4' NOT BETWEEN CAST(1 AS decimal(2,0)) AND CAST(1.3 AS decimal(2,1))",
     ("1 >= CAST(1 AS", "1.4 <= CAST(1.3 AS")),
    ("simple CASE of a text literal and decimal WHEN values of different scales",
     "SELECT CASE '1.4' WHEN CAST(2 AS decimal(2,0)) THEN 'a' WHEN CAST(1.4 AS decimal(2,1)) THEN 'b' END AS v",
     ("WHEN 1 = CAST(2 AS", "WHEN 1.4 = CAST(1.4 AS")),
    ("IN list of a text literal and decimal items of different scales",
     "SELECT 1 AS v WHERE '1.4' IN (CAST(1 AS decimal(2,0)), CAST(1.3 AS decimal(2,1)))",
     ("1 = CAST(1 AS", "1.4 = CAST(1.3 AS")),
)


def literal_apart(env):
    """A literal that two comparisons convert to two types folds once per type (rule
    E01 splits BETWEEN, the simple CASE and IN into their comparisons); SQL Server 2022 measured: '1.4' BETWEEN
    decimal(2,0) 1 AND decimal(2,1) 1.3 is false, '1.4' IN (1, 1.3) of those types is true."""
    for label, text, needles in APART_FORMS:
        for target in env.targets:
            result = env.translate(text, target)
            flat = _flat(result.sql)
            env.check("%s: %s splits into its comparisons" % (target, label),
                      result.ok and all(n in flat for n in needles), result.refusal or flat[:300])
    from tsql_translator import tsql_edges
    apart = tsql_edges._converts_apart
    try:
        tsql_edges._converts_apart = lambda *args: False
        for target in env.targets:
            result = env.translate(APART_FORMS[0][1], target)
            env.check("%s: control: without the split, BETWEEN folds the literal once (the merged head)" % target,
                      result.ok and "1 BETWEEN CAST(1 AS" in _flat(result.sql), result.refusal or result.sql)
            result = env.translate(APART_FORMS[2][1], target)
            env.check("%s: control: without the split, the second WHEN edge of the CASE subject is refused by "
                      "_settle" % target, _refused(result, "in one comparison and to"), result.refusal or result.sql)
    finally:
        tsql_edges._converts_apart = apart


def first_int(env):
    """A float or decimal default of an int first type converts to the int type also when its value fits
    (Oracle: COALESCE of a NUMBER(19) and 1E0D was a BINARY_DOUBLE, 9007199250000000)."""
    for text, needle in (("SELECT ISNULL(CAST(9007199254740993 AS bigint), 1E0) AS v", "CAST(1 AS NUMBER(19))"),
                         ("SELECT ISNULL(CAST(NULL AS int), 1.0) AS v", "AS NUMBER(10)), 1)")):
        result = env.translate(text, "oracle")
        env.check("oracle: %s converts the default to the int type" % text,
                  result.ok and needle in _flat(result.sql), result.refusal or result.sql)


FUNCTION_FORMS = (
    "SELECT order_id FROM orders WHERE order_date >= DATEADD(day, -30, GETDATE())",
    "SELECT order_id FROM orders WHERE order_date >= GETDATE() - 1",
    "SELECT order_id FROM orders WHERE order_date >= DATEADD(day, DATEDIFF(day, 0, GETDATE()), 0)",
    "SELECT order_id FROM orders WHERE order_date BETWEEN GETDATE() AND DATEADD(day, 7, GETDATE())",
    "SELECT order_id FROM orders WHERE ISNULL(due_date, DATEADD(day, 1, GETDATE())) > GETDATE()",
    "SELECT order_id FROM orders WHERE DATETRUNC(month, order_date) = '2024-02-01'",
    "SELECT customer_id FROM customers WHERE code = STR(customer_id)",
    "SELECT customer_id FROM customers WHERE FORMAT(created_at, 'yyyyMMdd') = '20240229'",
    "SELECT customer_id FROM customers WHERE PATINDEX('%a%', name) = 2",
    "SELECT customer_id FROM customers WHERE DATALENGTH(name) = 10",
    "SELECT customer_id FROM customers WHERE DATENAME(month, created_at) = 'February'",
    "SELECT customer_id FROM customers WHERE QUOTENAME(name) = '[x]'",
    "SELECT COALESCE(STR(12.3), '0') AS v",
    "SELECT 1 AS v WHERE DATALENGTH('abc') = 3",
)


def function_types(env):
    """The type owner types the functions that the translator supports (DATEADD and
    DATETRUNC over a clock, clock arithmetic, STR, FORMAT, PATINDEX, DATALENGTH, DATENAME, QUOTENAME ..), so that the
    edge pass does not refuse them as values of unknown type (decision j stays)."""
    for text in FUNCTION_FORMS:
        for target in env.targets:
            result = env.translate(text, target, category="select")
            env.check("%s: %s translates" % (target, text), result.ok, result.refusal)
    import sqlglot
    from tsql_translator import tsql_dialects
    from tsql_translator import tsql_expr
    for text, want in (("DATEADD(day, 1, GETDATE())", "datetime"), ("SYSDATETIME()", "datetime2(7)"),
                       ("STR(1.5, 25, 2)", "varchar(25)"), ("STR(1.5)", "varchar(10)"),
                       ("DATENAME(month, '2024-01-01')", "nvarchar(30)"), ("QUOTENAME('a')", "nvarchar(258)")):
        node = sqlglot.parse_one("SELECT %s AS v" % text, read=tsql_dialects.TsqlX).expressions[0].this
        dtype = tsql_expr._function_type(node)
        got = dtype.sql(dialect="tsql").lower().replace(" ", "") if dtype is not None else None
        env.check("_function_type(%s) is %s" % (text, want), got == want, got)


def delete_target(env):
    """The binding resolver reads the target of a DELETE with no FROM keyword (an AttributeError at the merged head:
    10 dml cases were internal refusals)."""
    for target in env.targets:
        result = env.translate("DELETE order_lines WHERE qty <= 0", target, mode="write")
        env.check("%s: DELETE order_lines WHERE qty <= 0 translates" % target, result.ok, result.refusal)


def stored_dateadd(env):
    """stored_digits reads a DATEADD of whole units and datetime +- n in the T-SQL tree as the D rules mark their
    results, so the edge pass and D14 classify a pair alike (an internal 'needs rule D14' at the merged head)."""
    text = ("SELECT id FROM pg_stamps WHERE DATEADD(day, -1, write_date) < CAST('2024-05-01 00:00:00' AS datetime2) "
            "ORDER BY id")
    for target in env.targets:
        result = env.translate(text, target, category="dates")
        env.check("%s: DATEADD of a PostgreSQL timestamp against a datetime2 is no open D14 obligation" % target,
                  result.ok, result.refusal)


def cast_source(env):
    """A cast is decided by the T-SQL type of its value before the rules lowered it (the source fact of the edge
    pass): on Oracle a time value is a text, and CAST(CASE .. time .. END AS date) gave 1900-01-01 where SQL Server
    raises Msg 529."""
    for target_type in ("date", "tinyint"):
        text = "SELECT CAST(CASE WHEN 1 = 1 THEN CAST('13:45:10.123' AS time(3)) END AS %s) AS v" % target_type
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is refused as Msg 529" % (target, text), _refused(result, "Msg 529"),
                      result.refusal or result.sql)
    from tsql_translator import tsql_edges
    record = tsql_edges._cast_sources
    try:
        tsql_edges._cast_sources = lambda root, rc: None
        result = env.translate("SELECT CAST(CASE WHEN 1 = 1 THEN CAST('13:45:10.123' AS time(3)) END AS date) AS v",
                               "oracle")
        env.check("oracle: control: without the source facts the time CASE converts as a text (not Msg 529)",
                  result.ok, result.refusal)
    finally:
        tsql_edges._cast_sources = record


def ledger_index(env):
    """A discharge visits only the obligations of its parent and rule (1,000 UNION ALL branches of
    '1' + 1: 1,000 visits, not 2,000,000)."""
    import ast
    import inspect
    from tsql_translator import tsql_edges
    for name in ("discharge", "owes"):
        body = ast.unparse(ast.parse(inspect.getsource(getattr(tsql_edges.Ledger, name)).strip()))
        env.check("Ledger.%s reads the obligation index, not every edge" % name,
                  "self.owed" in body and "self.edges" not in body, body[:200])
    visits = [0]
    discharge = tsql_edges.Ledger.discharge

    def counted(self, parent, rule):
        visits[0] += len(self.owed.get((tsql_edges.parent_id(parent), rule), ()))
        return discharge(self, parent, rule)
    try:
        tsql_edges.Ledger.discharge = counted
        text = " UNION ALL ".join(["SELECT '1' + 1 AS v"] * 1000)
        result = env.translate(text, "postgres")
        env.check("postgres: 1,000 branches of '1' + 1 translate with at most 1,000 obligation visits (%d)"
                  % visits[0], result.ok and visits[0] <= 1000, result.refusal)
    finally:
        tsql_edges.Ledger.discharge = discharge


def int_guard(env):
    """The Oracle int guard checks the top of an int expression once."""
    text = "UPDATE w_matrix SET t_vc40 = s_int + %s WHERE id = 1" % " + ".join(["1"] * 39)
    result = env.translate(text, "oracle", mode="write")
    env.check("oracle: an int expression of 39 steps translates with one guard (the top named at most 3 times)",
              result.ok and result.sql.upper().count("S_INT") <= 3, result.refusal or result.sql[:200])
    result = env.translate("SELECT CAST(2147483647 AS int) + s_int AS v FROM w_matrix", "oracle")
    env.check("oracle: the top of an int sum is guarded", result.ok and "NOT" in result.sql.upper()
              and "BETWEEN" in result.sql.upper(), result.refusal or result.sql)


def oracle_float_literals(env):
    """A float literal is a
    BINARY_DOUBLE literal on Oracle (the binary64 value of SQL Server), and its Infinity and NaN raise at the exit of
    the arithmetic (``x05_float_exit``)."""
    result = env.translate("SELECT unit_price * 1.0E0 / qty_on_hand AS v FROM products", "oracle", category="select")
    env.check("oracle: 1.0E0 is a BINARY_DOUBLE literal and the division raises at its exit",
              result.ok and "1.0E0D" in result.sql and "IS INFINITE" in result.sql, result.refusal or result.sql)
    result = env.translate("SELECT 1E-300 AS v", "oracle", category="select")
    env.check("oracle: 1E-300 is a BINARY_DOUBLE literal", result.ok and "1E-300D" in result.sql,
              result.refusal or result.sql)
    result = env.translate("SELECT 1E308 * 10 AS v", "oracle", category="select")
    env.check("oracle: 1E308 * 10 raises at its exit (BINARY_DOUBLE Infinity)", result.ok
              and "IS INFINITE" in result.sql, result.refusal or result.sql)
    result = env.translate("SELECT CASE WHEN 9007199254740993E0 = 9007199254740992E0 THEN 1 ELSE 0 END AS v",
                           "postgres")
    env.check("postgres: a float literal is a double precision value",
              result.ok and "CAST(9007199254740993E0 AS DOUBLE PRECISION)" in result.sql, result.refusal or result.sql)


def literal_fold(env):
    """The edge fold takes only the literals that it converts exactly; a float or money literal goes
    through the child recipe (as the explicit CAST), and a number into a text type takes the text of its value."""
    ok, detail = required_verdict(env, "SELECT ISNULL(CAST(NULL AS decimal(7,2)), 1.005E0) AS v", "postgres", "read",
                                  "float", "decimal(7,2)", "first", "literal", sql_ok=lambda sql: "1.01" not in sql)
    env.check("postgres: ISNULL(decimal(7,2), 1.005E0) is not the fold 1.01: it is certified exactly when the "
              "required cells of the binary64 rounding of float to decimal hold (the bounds design, step 4; decision "
              "5)", ok, detail)
    for target in env.targets:
        result = env.translate("SELECT ISNULL(CAST(NULL AS varchar(40)), 05) AS a, ISNULL(CAST(NULL AS varchar(40)), "
                               "007.50) AS b, ISNULL(CAST(NULL AS varchar(40)), -0.0) AS c", target)
        flat = _flat(result.sql)
        env.check("%s: number literals into a text type take the text of their value ('5', '7.50', '0.0')" % target,
                  result.ok and "'5'" in flat and "'7.50'" in flat and "'0.0'" in flat and "'05'" not in flat,
                  result.refusal or flat)
        result = env.translate("SELECT ISNULL(CAST(NULL AS int), $2.7) AS v", target)
        env.check("%s: ISNULL(int, $2.7) is not the truncated literal 2" % target,
                  result.ok and ", 2)" not in _flat(result.sql), result.refusal or result.sql)


def values_literal(env):
    """One integer literal rule in every context (SQL Server 2022: VALUES (1), (2.5) is numeric(2,1),
    VALUES (1), (2.5), ('123') raises Msg 8115)."""
    for target in env.targets:
        result = env.translate("SELECT v FROM (VALUES (1), (2.5), ('123')) t(v)", target)
        env.check("%s: VALUES (1), (2.5), ('123') is refused as Msg 8115 of decimal(2,1)" % target,
                  _refused(result, "decimal(2,1)"), result.refusal or result.sql)


def lag_text_default(env):
    """A text default of LAG converted to a date type on Oracle is refused (the every-row text parse timed out at
    30 s on XE in the implicit matrix); PostgreSQL translates it."""
    text = "SELECT LAG(e.e_dtm, 1, e.e_vc) OVER (ORDER BY e.id) AS v FROM w_edge AS e"
    result = env.translate(text, "oracle")
    env.check("oracle: %s is refused" % text, _refused(result, "every row"), result.refusal or result.sql)
    result = env.translate(text, "postgres")
    env.check("postgres: %s translates" % text, result.ok, result.refusal)


def dto_datetime_max(env):
    """A datetimeoffset value past the datetime maximum raises Msg 242 (TRY_CAST NULL); SQL Server caps only a
    datetime2 value at 9999-12-31 23:59:59.997 (measured on SQL Server 2022: .9983334 +00:00 raises)."""
    text = "SELECT CAST(CAST('9999-12-31 23:59:59.9999999 +00:00' AS datetimeoffset(7)) AS datetime) AS v"
    for target in env.targets:
        result = env.translate(text, target)
        env.check("%s: %s has no cap at .997" % (target, text), result.ok
                  and "TIMESTAMP '9999-12-31 23:59:59.997'" not in result.sql, result.refusal or result.sql)


def judge_classes(env):
    """The engine judge classes the out-of-range date errors of the three engines as one meaning (Msg 242,
    ORA-01841, PostgreSQL 'timestamp too large')."""
    import check_tsql_engines as engines
    ms = engines.error_classes("mssql", "Msg 242: The conversion of a datetime2 data type to a smalldatetime data "
                                        "type resulted in an out-of-range value.")
    for engine, text in (("oracle", "DatabaseError: ORA-01841: (full) year must be between -4713 and +9999"),
                         ("postgres", "DataError: timestamp too large (after year 10K): '10000-01-01 00:00:00'")):
        env.check("judge: Msg 242 and the %s range error share a class" % engine,
                  bool(ms & engines.error_classes(engine, text)), (sorted(ms), engine))


def implicit_defects(env):
    """The defects of the implicit matrix: the LAG default of a typed NULL takes its type; DATEADD of a
    text value that is no literal and a time value compared with a date value are refused (SQL Server parses the text
    on every row; Msg 402); the judge classes Msg 402 with the type errors of the targets."""
    text = "SELECT LAG(CAST(NULL AS int), 1, CAST(N'17' AS nchar(10))) OVER (ORDER BY e.id) AS v FROM w_edge AS e"
    for target in env.targets:
        result = env.translate(text, target)
        sql = (result.sql or "").upper()
        env.check("%s: the LAG default of a typed NULL int converts to int" % target, result.ok
                  and "1, CAST('17' AS CHAR(10" not in sql, result.refusal or result.sql)
        result = env.translate("SELECT DATEADD(day, 1, e.e_vc) AS v FROM w_edge AS e", target)
        env.check("%s: DATEADD of a varchar column is refused" % target, _refused(result, "DATEADD of a text value"),
                  result.refusal or result.sql)
        result = env.translate("SELECT CASE e.e_dtm WHEN CAST('13:45:10.123' AS time(3)) THEN 'eq' END AS v "
                               "FROM w_edge AS e", target)
        env.check("%s: a datetime compared with a time is refused as Msg 402" % target, _refused(result, "Msg 402"),
                  result.refusal or result.sql)
    import check_tsql_engines as engines
    ms = engines.error_classes("mssql", "Msg 402: The data types datetime and time are incompatible")
    env.check("judge: Msg 402 and the PostgreSQL UndefinedFunction share a class",
              bool(ms & engines.error_classes("postgres", "UndefinedFunction: operator does not exist")), sorted(ms))


CHECKS = [literal_apart, first_int, function_types, delete_target, stored_dateadd, cast_source, ledger_index,
          int_guard, oracle_float_literals, literal_fold, values_literal, lag_text_default, dto_datetime_max,
          judge_classes, implicit_defects]
