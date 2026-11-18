"""Static checks of group gz (no engine, no database).
"""

import importlib
import sys


def _flat(sql):
    return " ".join((sql or "").split())


def _refused(result, needle=""):
    return not result.ok and result.refusal.id == "R25" and needle in result.refusal.message \
        and "internal" not in result.refusal.message


AMPM_LITERALS = (
    ("Feb 29 2024 1PM", "datetime", "2024-02-29 13:00:00"),
    ("Feb 29 2024 13PM", "datetime", "2024-02-29 13:00:00"),
    ("Feb 29 2024 12AM", "datetime2(0)", "2024-02-29 00:00:00"),
    ("Feb 29 2024 13:45PM", "datetime2(0)", "2024-02-29 13:45:00"),
    ("1:45:5PM", "datetime2(0)", "1900-01-01 13:45:05"),
    ("2024-02-29 13:5", "datetime2(0)", "2024-02-29 13:05:00"),
)
AMPM_NULLS = (("Feb 29 2024 0PM", "datetime"), ("Feb 29 2024 0:45PM", "datetime2(0)"),
              ("Feb 29 2024 13AM", "datetime2(0)"), ("Feb 29 2024 24PM", "datetime"))
ODD_LITERALS = (("013:45", "datetime"), ("Feb 29 2024 009PM", "smalldatetime"), ("13:45Z", "datetime"),
                ("2024-02-29 13:45Z", "datetime2(3)"))


def ampm_clock(env):
    """SQL Server 2022 reads the hour alone with AM or PM ('1PM' is 13:00), the hours 13 to 23 with PM, 0 to 12 with
    AM, and a minute and a second of one digit; it rejects 0 with PM and 13 with AM. A literal of a form that SQL
    Server reads and the parser does not (a field of three digits for datetime, a Z after a time) is R25."""
    for text, kind, want in AMPM_LITERALS:
        for target in env.targets:
            result = env.translate("SELECT TRY_CAST('%s' AS %s) AS v" % (text, kind), target)
            env.check("%s: TRY_CAST('%s' AS %s) is %s" % (target, text, kind, want),
                      result.ok and ("'%s" % want) in _flat(result.sql), result.refusal or result.sql)
    for text, kind in AMPM_NULLS:
        for target in env.targets:
            result = env.translate("SELECT TRY_CAST('%s' AS %s) AS v" % (text, kind), target)
            env.check("%s: TRY_CAST('%s' AS %s) is NULL" % (target, text, kind),
                      result.ok and "'2024-02-29" not in _flat(result.sql) and "NULL" in _flat(result.sql),
                      result.refusal or result.sql)
    for text, kind in ODD_LITERALS:
        for target in env.targets:
            result = env.translate("SELECT TRY_CAST('%s' AS %s) AS v" % (text, kind), target)
            env.check("%s: TRY_CAST('%s' AS %s) is R25 (SQL Server reads the form)" % (target, text, kind),
                      _refused(result, "time form"), result.refusal or result.sql)


def held_out_folds(env):
    """The silent defects of the held-out cells: the int text fold read Unicode digits and inner spaces (Python's
    \\d and int()), a varchar literal outside code page 1252 is the best-fit text on SQL Server, a subnormal float
    literal is 0 there."""
    for text in ("N'١٢'", "N'１２'", "'12 34'"):
        for target in env.targets:
            result = env.translate("SELECT CAST(%s AS int) AS v" % text, target)
            env.check("%s: CAST(%s AS int) is not folded to a number (SQL Server raises Msg 245)" % (target, text),
                      result.ok and "REGEXP_LIKE(" in result.sql if target == "oracle" else result.ok and " ~ '"
                      in result.sql, result.refusal or result.sql)
    for target in env.targets:
        result = env.translate("SELECT TRY_CAST('１２' AS int) AS v", target)
        env.check("%s: a varchar literal outside code page 1252 is R25" % target, _refused(result, "code page 1252"),
                  result.refusal or result.sql)
        result = env.translate("SELECT N'１２' AS v, 'café €' AS w", target)
        env.check("%s: N'..' and a varchar literal in code page 1252 translate" % target, result.ok, result.refusal)
    want = {"oracle": "0E0D", "postgres": "CAST(0E0 AS DOUBLE PRECISION)"}
    for target in env.targets:
        result = env.translate("SELECT 4.9E-324 AS v, -1E-320 AS w, 1E-300 AS x", target)
        sql = _flat(result.sql) if result.ok else ""
        env.check("%s: a subnormal float literal is 0, a normal one keeps its value" % target,
                  result.ok and want[target] in sql and "4.9E-324" not in sql and "1E-320" not in sql
                  and "1E-300" in sql, result.refusal or sql)


BIT_GROUPS = (
    ("a union of a bit variable and a text", "DECLARE @b bit = 1; SELECT @b AS v UNION ALL SELECT '1'",
     "SELECT 1 AS v UNION ALL SELECT CAST(TRUE AS INT)"),
    ("NULLIF of a CASE of bit variables and ''", "DECLARE @b bit = 0; SELECT NULLIF(CASE WHEN 1=1 THEN @b ELSE @b "
     "END, '') AS v", "ELSE 0 END, 0)"),
    ("a union of a bit variable and a bit column", "DECLARE @b bit = 1; SELECT @b AS v UNION ALL SELECT e.e_bit FROM "
     "w_edge AS e", "SELECT TRUE AS v UNION ALL SELECT e.e_bit"),
    ("a VALUES list of a bit variable and a CAST to bit", "DECLARE @b bit = 1; SELECT d.x AS v FROM (VALUES (@b), "
     "(CAST(0 AS bit))) AS d(x)", "(VALUES (TRUE), (FALSE))"),
    ("CASE results of a bit variable and a bit column", "DECLARE @b bit = 1; SELECT CASE WHEN 1=1 THEN @b ELSE "
     "e.e_bit END AS v FROM w_edge AS e", "THEN TRUE ELSE e.e_bit"),
    ("ISNULL of a bit column and a bit variable", "DECLARE @b bit = 1; SELECT ISNULL(e.e_bit, @b) AS v FROM w_edge "
     "AS e", "COALESCE(e.e_bit, TRUE)"),
    ("a bit variable IN a bit column and a text", "DECLARE @b bit = 1; SELECT CASE WHEN @b IN (e.e_bit, '1') THEN 'y' "
     "END AS v FROM w_edge AS e", "TRUE IN (e.e_bit, TRUE)"),
    ("a NULL bit variable compared with ''", "DECLARE @b bit; SELECT 1 AS v FROM w_edge AS e WHERE @b = ''",
     "WHERE CAST(NULL AS INT) = 0"),
    ("ISNULL of a bit variable that a query assigns", "DECLARE @a bit = 0; DECLARE @b decimal(10,2); SELECT @a = "
     "@b % 3 FROM w_edge AS e WHERE e.id = 1; SELECT ISNULL(@a, -1) AS u", "ELSE 0 END, 1 ) AS u"),
    ("a union of a CASE of bit variables and a bit column", "DECLARE @b bit = 1, @c bit = 0; SELECT CASE WHEN e.id = 1 "
     "THEN @b ELSE @c END AS v FROM w_edge AS e UNION ALL SELECT e.e_bit FROM w_edge AS e",
     "SELECT CAST(CASE WHEN e.id = 1 THEN 1 ELSE 0 END AS BOOLEAN) AS v FROM"),
    ("a bit variable compared with a text", "DECLARE @b bit = 1; SELECT CASE WHEN @b = '1' THEN 'y' END AS v",
     "WHEN 1 = 1 THEN"),
)


def bit_form(env):
    """PostgreSQL: the bit values of one edge group take one physical form (``tsql_edges.pg_bit_form``): integers
    when every bit value is an integer there (a bit variable value, a number, a CASE of numbers), else booleans (an
    integer value takes CAST(v AS BOOLEAN), the constant 1 or 0 is TRUE or FALSE); a text converted to bit takes the
    form of its group. Oracle keeps its NUMBER bits."""
    for label, text, needle in BIT_GROUPS:
        result = env.translate(text, "postgres")
        env.check("postgres: %s has one bit form" % label, result.ok and needle in _flat(result.sql),
                  result.refusal or _flat(result.sql)[:300])
        result = env.translate(text, "oracle")
        env.check("oracle: %s keeps NUMBER bits" % label, result.ok and "BOOLEAN" not in result.sql,
                  result.refusal or _flat(result.sql)[:300])


def fine_read(env):
    """The harness reads SQL Server time, datetime2 and datetimeoffset values with every fraction digit (pymssql cuts
    the 7th): ``fine_text`` writes the harness text of a TDS 7.2 value, and ``exact7_patch`` takes it only when the
    first read is that value cut to 6 digits."""
    sys.path.insert(0, str(env.tool_dir / "tests"))
    eng = importlib.import_module("tsql_engine")
    pairs = (("13:45:10.1234567", "13:45:10.1234567"), ("2024-02-29 13:45:10.1000000", "2024-02-29 13:45:10.1"),
             ("2024-02-29 13:45:10.1234567 +08:00", "2024-02-29 13:45:10.1234567+08:00"),
             ("0001-01-01 00:00:00.0000000", "0001-01-01 00:00:00"), ("abc", None))
    env.check("fine_text writes the harness text of every digit",
              all(eng.fine_text(a) == b for a, b in pairs), [(a, eng.fine_text(a)) for a, _ in pairs])
    first = {"ok": True, "columns": ["v", "w"], "exact": [["13:45:10.123456", "x"]], "fine": [0]}
    second = {"ok": True, "columns": ["v", "w"], "exact": [["13:45:10.1234567", "x"]]}
    notes = eng.exact7_patch(first, second)
    env.check("exact7_patch keeps the 7th digit", not notes and first["exact"] == [["13:45:10.1234567", "x"]],
              (notes, first["exact"]))
    first = {"ok": True, "columns": ["v"], "exact": [["13:45:10.123456"]], "fine": [0]}
    notes = eng.exact7_patch(first, {"ok": True, "columns": ["v"], "exact": [["13:45:11.1234567"]]})
    env.check("control: exact7_patch keeps the first read when the second read is another value",
              notes and first["exact"] == [["13:45:10.123456"]], (notes, first["exact"]))


CLASSES = (("target", "nvarchar(10)", "nvarchar(8)", "holds"), ("target", "varchar(5)", "int", "short"),
           ("target", "varchar(11)", "int", "holds"), ("target", "varchar(max)", "int", "max"),
           ("target", "varchar(5000)", "int", "wide"), ("target", "char(3000)", "varchar(40)", "wide"),
           ("source", "varchar(40)", "int", "n"), ("source", "decimal(12,0)", "int", "p10_18s0"),
           ("target", "decimal(10,3)", "int", "p10_18s1"), ("target", "decimal(38,0)", "int", "p29_38s0"),
           ("target", "time(7)", "time(3)", "d7"), ("target", "datetime2(0)", "date", "d0"),
           ("source", "datetimeoffset(3)", "date", "d1_6"), ("source", "decimal", "int", None))


def param_classes(env):
    """A family entry certifies the parameter classes of its measured
    cells (``tsql_convert.param_class``: a text length short, holds, wide or max; a decimal precision band with scale
    0 or above; fraction digits 0, 1-6 or 7), not the interval of the measured values: CAST(N'fallback' AS
    nvarchar(10)) is in the class of nvarchar(40) (the length holds the source), an unmeasured class refuses."""
    from tsql_translator import tsql_convert as tc
    got = [(side, key, other, tc.param_class(side, key, other)) for side, key, other, _ in CLASSES]
    env.check("param_class gives the class of each parameter", [g[3] for g in got] == [c[3] for c in CLASSES], got)
    pairs = {("nvarchar(40)", "nvarchar(40)"), ("nvarchar(40)", "nvarchar(5)"), ("nvarchar(40)", "nvarchar(max)")}
    domain = tc.param_domain_text("nvarchar", "nvarchar", pairs)
    env.check("a family certified by nvarchar(40) to nvarchar(5), (40) and (max) admits nvarchar(8) to nvarchar(10) "
              "and refuses nvarchar(5000)", domain == "source.lclass=n; target.lclass=holds|max|short"
              and tc.param_admits(domain, "nvarchar(8)", "nvarchar(10)")
              and not tc.param_admits(domain, "nvarchar(8)", "nvarchar(5000)"), domain)


def bit_text_write(env):
    """A text literal written into a bit column that SQL Server cannot convert (Msg 245: '1.5', '1E0', '0.0', '1e5')
    is R25 in INSERT .. SELECT as in VALUES (Oracle stored '1.5' as 2 and raised ORA-01438 for '1e5'); the texts that
    SQL Server converts keep the X15 constant."""
    for text in ("1.5", "1E0", "0.0", "1e5"):
        for target in env.targets:
            result = env.translate("INSERT INTO w_matrix (id, t_bit) SELECT 9, '%s'" % text, target, mode="write")
            env.check("%s: INSERT .. SELECT '%s' into a bit column is R25 (Msg 245)" % (target, text),
                      _refused(result, "to bit (Msg 245)"), result.refusal or result.sql)
    for text, want in (("1", {"oracle": "9, 1", "postgres": "9, TRUE"}), (" -1 ", {"oracle": "9, 1",
                                                                                   "postgres": "9, TRUE"})):
        for target in env.targets:
            result = env.translate("INSERT INTO w_matrix (id, t_bit) SELECT 9, '%s'" % text, target, mode="write")
            env.check("%s: INSERT .. SELECT '%s' into a bit column is the bit constant" % (target, text),
                      result.ok and want[target] in _flat(result.sql), result.refusal or result.sql)


def write_check_table(env):
    """The check query of a write-matrix cell is translated with the seed table (``translate_check``), so that a
    refusal of the table under test never makes the check, and so the cell, LOUD (mrg_source_rand_row_dt2_dtm)."""
    from tsql_translator import tsql
    from tsql_translator import tsql_convert as tc
    sys.path.insert(0, str(env.tool_dir / "tools"))
    matrix = importlib.import_module("tsql_write_matrix")
    check = ("SELECT id, CASE WHEN t_dtm IN (SELECT CAST(e.e_dt2 AS datetime) FROM w_edge AS e WHERE e.id IN (93, 94)) "
             "THEN 'member' ELSE 'other' END AS n FROM w_matrix WHERE id = 1")
    before = tc.install({})
    try:
        context = tsql.Context(target="postgres", mode="read", schema=env.schema("dml", "postgres"),
                               options=tsql.Options())
        plain = tsql.translate(check, context)
        seeded = matrix.translate_check(tsql, check, context)
        empty = not tc.CONVERSIONS
    finally:
        tc.install(before)
    env.check("the check query translates with the seed table when the table under test refuses its CAST, and the "
              "table under test is back after it", not plain.ok and seeded.ok and empty,
              (plain.refusal, seeded.refusal or seeded.sql))


def order_mirror(env):
    """Decision j: an ORDER BY expression that repeats a select item (``GROUP BY COALESCE(..) ORDER BY
    COALESCE(..)``) takes the types of the select item (``tsql._order_mirrors``: qualify wrote it as the alias of the
    item, so its columns had no type and the edge of COALESCE refused)."""
    text = ("SELECT COALESCE(state, UPPER(city)) FROM customers GROUP BY COALESCE(state, UPPER(city)) ORDER BY "
            "COALESCE(state, UPPER(city))")
    for target in env.targets:
        result = env.translate(text, target, category="query")
        env.check("%s: GROUP BY and ORDER BY of the same COALESCE translate" % target, result.ok, result.refusal)


FLOAT_AGGREGATES = (
    ("SUM", "SELECT SUM(POWER(10E0, 308)) AS v FROM (VALUES (1), (2)) AS t(i)"),
    ("AVG", "SELECT AVG(POWER(10E0, 308)) AS v FROM (VALUES (1), (2)) AS t(i)"),
    ("STDEVP", "SELECT STDEVP(POWER(10E0, 308) * i) AS v FROM (VALUES (1), (-1)) AS t(i)"),
    ("VAR", "SELECT VAR(1E200 * i) AS v FROM (VALUES (1), (-1)) AS t(i)"),
    ("SUM OVER", "SELECT SUM(POWER(10E0, 308)) OVER () AS v FROM (VALUES (1), (2)) AS t(i)"),
    ("HAVING SUM", "SELECT 1 AS v FROM (VALUES (1), (2)) AS t(i) HAVING SUM(POWER(10E0, 308)) > 0"),
    ("a subquery column", "SELECT q.s FROM (SELECT SUM(POWER(10E0, 308)) AS s FROM (VALUES (1), (2)) AS t(i)) AS q"),
)


def float_aggregates(env):
    """On Oracle the result of a float aggregate of BINARY_DOUBLE values is an
    exit of the float arithmetic (SQL Server raises Msg 8115 where the sum overflows, Oracle gave Infinity): the
    aggregate gets the IS NAN / IS INFINITE guard, also with OVER, in HAVING and in a subquery column; an aggregate of
    NUMBER values gets none."""
    for label, text in FLOAT_AGGREGATES:
        result = env.translate(text, "oracle")
        sql = _flat(result.sql) if result.ok else ""
        env.check("oracle: %s of BINARY_DOUBLE values is guarded at its result" % label,
                  result.ok and sql.count("IS INFINITE") >= 2 and ") IS INFINITE THEN CAST(LENGTH('x') + 10 AS "
                  "NUMBER(1))" in sql, result.refusal or sql[:300])
    result = env.translate("SELECT SUM(e.e_int) AS v FROM w_edge AS e", "oracle")
    env.check("oracle: SUM of an int column has no float guard", result.ok and "IS INFINITE" not in result.sql,
              result.refusal or result.sql)


LOG_FORMS = (
    ("LOG(x, b)", "SELECT LOG(8E0, 2) AS v", {"postgres": "ELSE CAST(8E0 AS DOUBLE PRECISION) END ) AS DOUBLE "
                                                          "PRECISION) / LN( CASE WHEN CAST(8E0 AS DOUBLE PRECISION) IS "
                                                          "NULL THEN NULL WHEN CAST(2 AS DOUBLE PRECISION) = 1 THEN 0",
                                              "oracle": "LOG( CASE WHEN TO_BINARY_DOUBLE(2) = 0 THEN BINARY_DOUBLE_NAN"}),
    ("LOG10(x)", "SELECT LOG10(8E0) AS v", {"postgres": "LOG(CAST(8E0 AS DOUBLE PRECISION))",
                                            "oracle": "TO_BINARY_DOUBLE("}),
)


def log_forms(env):
    """LOG(x, b) is LN(x) / LN(b) in float on SQL Server (PostgreSQL had no
    LOG(int, double precision); its NUMERIC LOG rounds otherwise), LOG10 the correctly rounded common logarithm
    (sqlglot read it as LOG(x, 10); Oracle LOG(10, x) of a BINARY_DOUBLE differs in the last bit): the X05 forms. An
    int base takes its float before X05."""
    for label, text, want in LOG_FORMS:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s has the SQL Server form" % (target, label),
                      result.ok and want[target] in _flat(result.sql), result.refusal or _flat(result.sql)[:300])


def clob_text(env):
    """Oracle: a max text value (a CLOB there) converted to a date, time or bit type is read through TO_CHAR (the
    date parse and the bit test raised ORA-00932 for a CLOB: the class cells of the read-CAST matrix)."""
    for target_type in ("date", "datetime2(3)", "time(7)", "bit"):
        for source in ("varchar(max)", "nvarchar(max)"):
            result = env.translate("SELECT TRY_CAST(CAST('2024-02-29' AS %s) AS %s) AS v" % (source, target_type),
                                   "oracle")
            env.check("oracle: %s to %s reads TO_CHAR of the CLOB" % (source, target_type),
                      result.ok and "TO_CHAR(TO_" in result.sql, result.refusal or _flat(result.sql)[:300])


def wide_union_walks(env):
    """Perf of the wide union (finish 1c): the installed tree walks give the nodes of the sqlglot walks in the same
    order; the int guard of X05 and the depth order of V01 read each node once, where they climbed the chain of
    1,000 set operations from each branch (the ancestor steps grew with the square of the branches)."""
    import json
    import sqlglot
    from tsql_translator import tsql
    from tsql_translator import tsql_base
    from tsql_translator import tsql_dialects
    from sqlglot import exp
    texts = []
    for name in ("query.json", "dml.json", "funcs.json"):
        with open(env.corpus / name, encoding="utf-8") as handle:
            texts.extend(case["tsql"] for case in json.load(handle)["cases"][:400] if "tsql" in case)
    trees = []
    for text in texts:
        try:
            trees.append(sqlglot.parse_one(text, read=tsql_dialects.TsqlX))
        except Exception:
            continue
    bad = [tree.sql(dialect="tsql")[:120] for tree in trees if not tsql_base.walks_match(tree)]
    env.check("the installed walks give the nodes of the sqlglot walks in the same order (%d corpus trees)"
              % len(trees), len(trees) > 300 and not bad and exp.Expression.bfs is tsql_base._bfs, bad[:3])
    steps = [0]
    original = exp.Expression.find_ancestor

    def counted(self, *types):
        node = self.parent
        while node is not None and not isinstance(node, types):
            steps[0] += 1
            node = node.parent
        return node
    exp.Expression.find_ancestor = counted
    counts = {}
    try:
        for size in (250, 1000):
            steps[0] = 0
            text = "INSERT INTO w_bag (t_int) %s" % " UNION ALL ".join("SELECT '1' + 1" for _ in range(size))
            result = env.translate(text, "oracle", "write")
            counts[size] = (result.ok, steps[0])
    finally:
        exp.Expression.find_ancestor = original
    env.check("oracle: the ancestor steps of 1,000 UNION ALL branches of '1' + 1 grow linearly (%s)" % counts,
              counts[250][0] and counts[1000][0] and counts[1000][1] <= 5 * counts[250][1] + 100, counts)
    root = sqlglot.parse_one("SELECT 1 UNION ALL SELECT 2 + (3 * 4) UNION ALL SELECT 5", read=tsql_dialects.TsqlX)
    key = tsql._v01_depth(root)

    def climbed(node):
        depth = 0
        while node is not root:
            node, depth = node.parent, depth + 1
        return depth
    wrong = [n.sql(dialect="tsql") for n in root.walk() if key(n) != climbed(n)]
    env.check("the V01 depth order is one walk of the statement and gives the depth of each node", not wrong, wrong)


def money_zero(env):
    """A text without a digit converted to money or smallmoney is 0.0000, the 4 decimals that SQL Server shows
    (the class cells of the read-CAST matrix: PostgreSQL showed 0; the strict table refused every text to money pair
    for it)."""
    for text in ("SELECT CAST('   ' AS money) AS v", "SELECT CAST('' AS smallmoney) AS v",
                 "SELECT TRY_CAST('   ' AS money) AS v", "SELECT TRY_CONVERT(money, '') AS v"):
        result = env.translate(text, "postgres")
        env.check("postgres: %s is 0.0000" % text, result.ok and " 0.0000 AS v" in _flat(result.sql),
                  result.refusal or _flat(result.sql))
    from tsql_translator import tsql_expr
    env.check("the money value of a text without a digit has 4 decimals",
              str(tsql_expr._money_text_value("$", tsql_expr.T.MONEY)) == "0.0000"
              and str(tsql_expr._money_text_value("  ", tsql_expr.T.SMALLMONEY)) == "0.0000")


def date_text_once(env):
    """PostgreSQL reads the text of a date parse once per row (``tsql_dates.P_TEXT``: the trimmed text with the hour
    of an hour-only AM/PM time written as hh:00): written into each of its about 50 readings it took the check query
    of the dates corpus (11 conversions of one column) past the size limit (R51); the ISO T form with a Z is read by
    its own branch (it raised in the odd-clock test)."""
    from tsql_translator import tsql
    text = ("SELECT id, " + ", ".join("TRY_CAST(s AS %s) AS c%d" % (t, n) for n, t in enumerate(
        ("date", "datetime", "smalldatetime", "datetime2(0)", "datetime2(3)", "datetime2(6)", "datetime2", "time(0)",
         "time(3)", "time(6)"))) + ", ISDATE(s) AS i FROM samples WHERE id = 90")
    result = env.translate(text, "postgres", category="dates")
    env.check("postgres: 11 conversions of a text column translate under the size limit (%s bytes)"
              % (len(result.sql.encode("utf-8")) if result.ok else result.refusal.id),
              result.ok and len(result.sql.encode("utf-8")) < tsql.MAX_BYTES
              and result.sql.count("AS s) AS tsqlx_s") == 11, result.refusal or len(result.sql))
    for target in env.targets:
        result = env.translate("SELECT TRY_CAST('2026-02-28T10:00:00.123Z' AS datetime) AS v", target)
        env.check("%s: TRY_CAST of the ISO T form with a Z is its value" % target,
                  result.ok and "2026-02-28 10:00:00.123" in _flat(result.sql), result.refusal or result.sql)
        result = env.translate("SELECT TRY_CAST(s AS datetime) AS v FROM samples", target, category="dates")
        env.check("%s: the odd-clock test of a text column leaves the ISO T form with a Z to its branch" % target,
                  result.ok and "(^| )[0-9]{1,2}:[0-9]{1,2}(:[0-9]{1,2}([.:][0-9]*)?)? *[Zz] *$" in result.sql,
                  result.refusal or _flat(result.sql)[:200])


CHECKS = [ampm_clock, held_out_folds, bit_form, fine_read, param_classes, bit_text_write, write_check_table,
          order_mirror, float_aggregates, log_forms, clob_text, wide_union_walks, money_zero, date_text_once]
