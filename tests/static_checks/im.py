"""Static checks of group im, each by its translation needle or refusal. No engine: the engine proof is the corpus
cases.
"""


def _flat(sql):
    return " ".join((sql or "").split())


STDEV_DISTINCT_FORMS = (
    "SELECT STDEV(DISTINCT unit_price) AS v FROM products",
    "SELECT VAR(DISTINCT rating) AS v FROM products",
    "SELECT STDEVP(DISTINCT x) AS v FROM (VALUES (1E0), (3E0), (3E0)) AS t(x)",
    "SELECT VARP(DISTINCT x) AS v FROM (VALUES (1E0), (3E0), (3E0)) AS t(x)",
)
PIVOT_DISTINCT_FORMS = (
    "SELECT * FROM (SELECT k, x FROM (VALUES (1, 1E0), (2, 3E0)) AS t(k, x)) AS s PIVOT (VARP(DISTINCT x) FOR k IN "
    "([1], [2])) AS p",
    "SELECT * FROM (SELECT k, x FROM (VALUES (1, 1E0), (2, 3E0)) AS t(k, x)) AS s PIVOT (SUM(DISTINCT x) FOR k IN "
    "([1], [2])) AS p",
)


def stdev_distinct(env):
    """Measured on SQL Server 2022: STDEV,
    STDEVP, VAR and VARP with DISTINCT are R25 on both targets (Oracle ORA-30482; PostgreSQL gave the last digits of
    a numeric variance: STDEV(DISTINCT unit_price) of products 416665.72919734 where SQL Server gives
    416665.72919733776). An aggregate of PIVOT with DISTINCT is R25: SQL Server raises Msg 156."""
    for text in STDEV_DISTINCT_FORMS:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R25 (DISTINCT)" % (target, text), not result.ok and result.refusal.id == "R25"
                      and "with DISTINCT" in result.refusal.message, result.refusal or _flat(result.sql)[:300])
    for text in PIVOT_DISTINCT_FORMS:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R25 (Msg 156)" % (target, text), not result.ok and result.refusal.id == "R25"
                      and "Msg 156" in result.refusal.message, result.refusal or _flat(result.sql)[:300])


VARIANCE_OVERFLOW_FORMS = (
    ("SELECT STDEV(x) AS v FROM (VALUES (1E155)) AS t(x)",
     "OR SUM(TO_BINARY_DOUBLE(x) * TO_BINARY_DOUBLE(x)) IS INFINITE OR ( SUM(TO_BINARY_DOUBLE(x)) * "
     "SUM(TO_BINARY_DOUBLE(x)) ) IS INFINITE THEN CAST(LENGTH('x') + 10 AS NUMBER(1)) ELSE STDDEV_SAMP(x) END"),
    ("SELECT k, VAR(x) OVER (PARTITION BY k) AS v FROM (VALUES (1, 1E155), (2, 1E0)) AS t(k, x)",
     "OR SUM(TO_BINARY_DOUBLE(x) * TO_BINARY_DOUBLE(x)) OVER (PARTITION BY k) IS INFINITE OR ( "
     "SUM(TO_BINARY_DOUBLE(x)) OVER (PARTITION BY k) * SUM(TO_BINARY_DOUBLE(x)) OVER (PARTITION BY k) ) IS INFINITE"),
    ("SELECT * FROM (SELECT parent_id, rating FROM products) AS s PIVOT (VARP(rating) FOR parent_id IN ([1], [2])) "
     "AS p", "OR SUM( TO_BINARY_DOUBLE(CASE WHEN parent_id = 1 THEN rating END) * TO_BINARY_DOUBLE(CASE WHEN "
     "parent_id = 1 THEN rating END) ) IS INFINITE"),
    ("SELECT STDEV(e_real) AS v FROM w_edge",
     "OR SUM(TO_BINARY_DOUBLE(E_REAL) * TO_BINARY_DOUBLE(E_REAL)) IS INFINITE"),
)


def variance_overflow(env):
    """Measured on SQL Server 2022: SQL Server raises Msg 8115 for a
    STDEV, STDEVP, VAR or VARP of a float when SUM(x * x) or SUM(x) * SUM(x) passes the float range, also for one row
    (STDEV of (1E155), of (9E153, 9E153), VARP of (1E200), STDEV(x) OVER () of (1E155)); Oracle gave NULL or 0. The
    float exit of an Oracle variance tests both sums (grouped, in its OVER clause, in a PIVOT cell), in BINARY_DOUBLE
    (row FX07-h: a real near 1.96E38 overflowed the BINARY_FLOAT product, SQL Server computes in float). An int value
    has no exit (its squares stay in the float range)."""
    for text, needle in VARIANCE_OVERFLOW_FORMS:
        result = env.translate(text, "oracle")
        flat = _flat(result.sql) if result.ok else ""
        env.check("oracle: %s tests the sums of the variance" % text, result.ok and needle in flat,
                  result.refusal or flat[:400])
    result = env.translate("SELECT STDEV(product_id) AS v FROM products", "oracle")
    flat = _flat(result.sql) if result.ok else ""
    env.check("oracle: STDEV of an int has no sum test (its squares stay in the float range)", result.ok
              and "STDDEV_SAMP(TO_BINARY_DOUBLE(PRODUCT_ID))" in flat and "IS INFINITE" not in flat,
              result.refusal or flat[:400])


VARIANCE_WINDOW_FORMS = (
    ("SELECT parent_id, STDEV(rating) OVER (PARTITION BY parent_id ORDER BY product_id) AS v FROM products",
     "CASE WHEN COUNT(rating) OVER (PARTITION BY parent_id ORDER BY product_id NULLS FIRST) > 1 THEN SQRT("),
    ("SELECT VARP(qty_on_hand) OVER () AS v FROM products",
     "SUM(CAST(qty_on_hand AS DOUBLE PRECISION) * CAST(qty_on_hand AS DOUBLE PRECISION)) OVER ()"),
    ("SELECT STDEV(x) OVER () AS v FROM (VALUES (1E155)) AS t(x)", "CASE WHEN COUNT(x) OVER () > 1 THEN SQRT("),
)


def variance_window(env):
    """Measured on SQL Server 2022: STDEV(x) OVER () of (1E155)
    raises Msg 8115 (the native PostgreSQL STDDEV_SAMP gave NULL), and STDEV(rating) OVER (PARTITION BY parent_id
    ORDER BY product_id) of products differed in the last digit. On PostgreSQL a STDEV, STDEVP; Oracle keeps the native
    aggregate."""
    for text, needle in VARIANCE_WINDOW_FORMS:
        result = env.translate(text, "postgres")
        flat = _flat(result.sql) if result.ok else ""
        env.check("postgres: %s is the formula in its OVER clause" % text, result.ok and needle in flat
                  and "STDDEV_SAMP" not in flat and "VAR_POP" not in flat, result.refusal or flat[:400])
    result = env.translate(VARIANCE_WINDOW_FORMS[0][0], "oracle")
    flat = _flat(result.sql) if result.ok else ""
    env.check("oracle: STDEV(rating) OVER (..) keeps STDDEV_SAMP",
              result.ok and "ELSE STDDEV_SAMP(RATING) OVER" in flat, result.refusal or flat[:400])


def bare_names(env):
    """Tsql_expr defined ``_bare`` two times (Paren only, and Paren and Neg); the second one
    was in effect for every caller. ``_paren_inner`` (Paren only) serves the condition slots (``_condition_values``:
    "above their parentheses"); ``_bare`` (Paren and Neg) serves the kind, type and literal lookups, where -x has the
    kind and the type of x."""
    import inspect
    from sqlglot import exp
    from tsql_translator import tsql_expr
    source = inspect.getsource(tsql_expr)
    env.check("tsql_expr defines _bare one time", source.count("\ndef _bare(") == 1, source.count("\ndef _bare("))
    inner = getattr(tsql_expr, "_paren_inner", None)
    value = exp.Paren(this=exp.Neg(this=exp.column("x")))
    env.check("_paren_inner removes the parentheses only", inner is not None and isinstance(inner(value), exp.Neg),
              inner)
    env.check("_bare removes the parentheses and the sign", isinstance(tsql_expr._bare(value), exp.Column),
              tsql_expr._bare(value))
    for text, needle in (("SELECT STDEV(-(unit_price)) AS v FROM products",
                          "STDDEV_SAMP(TO_BINARY_DOUBLE(-( UNIT_PRICE )))"),
                         ("SELECT STDEV((unit_price)) AS v FROM products",
                          "STDDEV_SAMP(TO_BINARY_DOUBLE(( UNIT_PRICE )))")):
        result = env.translate(text, "oracle")
        flat = _flat(result.sql) if result.ok else ""
        env.check("oracle: %s reads the float of a signed or parenthesized decimal" % text,
                  result.ok and needle in flat, result.refusal or flat[:300])


class _Compare:
    """A stand-in of tsql_engine for ``judge``: the compare gives the keyed rows of the cell as they are."""

    @staticmethod
    def compare(ref, got, ordered, strict=False):
        return {"equal": ref["rows"] == got["rows"], "keyed": (ref["rows"], got["rows"]), "diff": "rows differ"}


W01_CASES = (
    ("'' against NULL with W01", [["", 1]], [[None, 1]], "oracle", ["W01"], "KNOWN"),
    ("'' against NULL, unordered rows", [["a", 2], ["", 1]], [[None, 1], ["a", 2]], "oracle", ["W01"], "KNOWN"),
    ("'' against NULL without W01", [["", 1]], [[None, 1]], "oracle", [], "SILENT"),
    ("'' against NULL on PostgreSQL", [["", 1]], [[None, 1]], "postgres", ["W01"], "SILENT"),
    ("NULL against ''", [[None, 1]], [["", 1]], "oracle", ["W01"], "SILENT"),
    ("'' against NULL and another value", [["", 1]], [[None, 2]], "oracle", ["W01"], "SILENT"),
    ("a text against NULL", [["a", 1]], [[None, 1]], "oracle", ["W01"], "SILENT"),
)


def judge_w01(env):
    """The write-matrix judge honours the empty_vs_null mark of the corpus judge (Oracle
    stores '' as NULL) only when the translation shows W01 and only for '' on SQL Server against NULL on Oracle;
    any other difference stays SILENT."""
    import importlib
    import sys
    path = str(env.tool_dir / "tools")
    if path not in sys.path:
        sys.path.insert(0, path)
    matrix = importlib.import_module("tsql_write_matrix")
    wrong = []
    for name, ref_rows, got_rows, target, warnings, want in W01_CASES:
        status, _ = matrix.judge({"ok": True, "rows": ref_rows}, {"ok": True, "rows": got_rows}, None, _Compare,
                                 None, False, target, warnings=warnings)
        if status != want:
            wrong.append((name, status, want))
    env.check("judge: '' against NULL is KNOWN empty_vs_null only on Oracle with W01", not wrong, wrong)


DATEADD_RANGE_FORMS = (
    "SELECT DATEADD(hour, o.order_id * CAST(1000000 AS bigint), CAST('2020-01-01' AS datetime2(7))) AS v "
    "FROM orders o",
    "SELECT DATEADD(day, -800000, CAST('2020-01-01' AS date)) AS v",
    "SELECT DATEADD(month, -30000, CAST('2020-01-01' AS date)) AS v",
    "SELECT DATEADD(nanosecond, 999999999, CAST('9999-12-31 23:59:59.5' AS datetime2(7))) AS v",
)


def dateadd_range(env):
    """Measured on SQL Server 2022 (DATEADD(hour, 1001000000, datetime2(7)) and
    DATEADD(day, -800000, date) raise Msg 517; Oracle returned a TIMESTAMP of the year 10741 or a DATE of the year
    -171, which the driver could not read): every DATEADD unit of a date or datetime2 has the year range guard on
    Oracle, as datetime and smalldatetime had."""
    for text in DATEADD_RANGE_FORMS:
        result = env.translate(text, "oracle")
        flat = _flat(result.sql) if result.ok else ""
        env.check("oracle: %s has the year range guard" % text, result.ok and "GREATEST(ABS(EXTRACT(YEAR FROM" in flat
                  and "- 5000) - 4999, 0) * 10000000000 AS NUMBER(10)), 'SECOND')" in flat, result.refusal or flat[:300])


FRAME_FORMS = (
    ("SELECT product_id, VARP(unit_price) OVER (ORDER BY product_id ROWS BETWEEN 2 PRECEDING AND CURRENT ROW) AS v "
     "FROM products", ("R25", "PASS")),
    ("SELECT SUM(rating) OVER (ORDER BY product_id ROWS 2 PRECEDING) AS v FROM products", ("R25", "PASS")),
    ("SELECT AVG(rating) OVER (PARTITION BY parent_id ORDER BY product_id ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) "
     "AS v FROM products", ("R25", "PASS")),
    ("SELECT STDEV(qty_on_hand) OVER (ORDER BY product_id ROWS BETWEEN 1 FOLLOWING AND 2 FOLLOWING) AS v "
     "FROM products", ("R25", "PASS")),
    ("SELECT SUM(rating) OVER (ORDER BY product_id ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) AS v FROM products",
     ("R25", "PASS")),
    ("SELECT SUM(rating) OVER (ORDER BY product_id ROWS CURRENT ROW) AS v FROM products", ("PASS", "PASS")),
    ("SELECT VARP(rating) OVER (ORDER BY product_id ROWS BETWEEN 1 FOLLOWING AND 1 FOLLOWING) AS v FROM products",
     ("PASS", "PASS")),
    ("SELECT SUM(rating) OVER (ORDER BY product_id ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) AS v "
     "FROM products", ("R25", "R25")),
    ("SELECT VAR(rating) OVER (ORDER BY product_id RANGE BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) AS v "
     "FROM products", ("R25", "R25")),
    ("SELECT SUM(rating) OVER (ORDER BY product_id ROWS BETWEEN 1 PRECEDING AND UNBOUNDED FOLLOWING) AS v "
     "FROM products", ("R25", "R25")),
    ("SELECT SUM(rating) OVER (ORDER BY product_id ROWS UNBOUNDED PRECEDING) AS v FROM products", ("PASS", "PASS")),
    ("SELECT SUM(rating) OVER (ORDER BY product_id ROWS BETWEEN UNBOUNDED PRECEDING AND 1 FOLLOWING) AS v "
     "FROM products", ("PASS", "PASS")),
    ("SELECT STDEV(rating) OVER (ORDER BY product_id ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING) AS v "
     "FROM products", ("PASS", "PASS")),
    ("SELECT SUM(rating) OVER (ORDER BY product_id) AS v FROM products", ("PASS", "PASS")),
    ("SELECT SUM(unit_price) OVER (ORDER BY product_id ROWS 2 PRECEDING) AS v FROM products", ("PASS", "PASS")),
    ("SELECT MAX(rating) OVER (ORDER BY product_id ROWS 2 PRECEDING) AS v FROM products", ("PASS", "PASS")),
    ("SELECT COUNT(rating) OVER (ORDER BY product_id ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) AS v "
     "FROM products", ("PASS", "PASS")),
)


def float_frames(env):
    """Measured on SQL Server 2022, Oracle 19c and PostgreSQL 16, 16 float rows with 1E16,
    -1E16, 1E10 and -1E10, 14 frames): SUM and AVG of a float and STDEV, STDEVP, VAR and VARP of a number in a window
    frame. SQL Server adds the rows of each frame in the window order (from the last row back for a frame that ends
    at UNBOUNDED FOLLOWING after a moving start). Oracle moves a frame that does not start at UNBOUNDED PRECEDING by
    addition and subtraction (ROWS 2 PRECEDING: 17.5 where SQL Server gives 20.5; VARP(unit_price) of products in
    ROWS BETWEEN 2 PRECEDING AND CURRENT ROW 37.5572222222222 where SQL Server gives 37.557222222222215): R25.
    PostgreSQL adds from the first row: R25 for a frame that ends at UNBOUNDED FOLLOWING after a moving start. A frame
    of one row (ROWS CURRENT ROW, 1 FOLLOWING AND 1 FOLLOWING) gave the SQL Server bits on Oracle too. A decimal SUM,
    MAX and COUNT keep every frame."""
    for text, wants in FRAME_FORMS:
        for target, want in zip(("oracle", "postgres"), wants):
            result = env.translate(text, target)
            if want == "R25":
                ok = not result.ok and result.refusal.id == "R25" and "window frame" in result.refusal.message
            else:
                ok = result.ok
            env.check("%s: %s is %s" % (target, text, "R25 (the order of the frame)" if want == "R25" else
                                         "translated"), ok, result.refusal or _flat(result.sql)[:300])


def planned_writes(env):
    """The native or later "assign" entry of a planned pair that is no
    bounds pair (decimal into real, int into bit) certified with no evidence. The write set holds every planned pair
    of the required cells; a native or later assign entry of such a pair is refused, and an entry per shape keeps its
    recipe where the write keys of the shape are complete (a failing write cell refuses its shape only); a pair
    outside the rule keeps its native entry."""
    import importlib
    import sys
    from tsql_translator import tsql_convert as tc
    path = str(env.tool_dir / "tools")
    if path not in sys.path:
        sys.path.insert(0, path)
    reads = importlib.import_module("tsql_read_cast_matrix")
    from .gq import _measured, _table
    writes = reads.required_write_cells()
    planned = {(s, t) for t, sources in reads.required_pairs() for s in sources if reads.required_pair(s, t, tc)}
    env.check("write set: every planned pair of the required cells (%d pairs, %d cells)" % (len(planned), len(writes)),
              {(c["source"], c["type"]) for c in writes} == planned, len(planned))
    got = {}
    for source, target, recipe in (("decimal", "real", tc.RECIPE_NATIVE), ("int", "bit", tc.RECIPE_LATER)):
        cells = [c for c in reads.required_cells() + writes if tc.type_family(tc.type_key(c["source_type"])) == source
                 and c["type"] == target and c["syntax"] in ("cast", "assign")]
        write_cells = [c for c in cells if c["syntax"] == "assign"]
        index = reads.required_index(cells)
        cast = tc.Conversion(source, target, "postgres", tc.ANY, "cast", "x00_float_cast" if target == "real"
                             else "x17_cast_bit", evidence=("seed",))
        native = tc.Conversion(source, target, "postgres", "write", "assign", recipe, evidence=())
        other = tc.Conversion("varchar", "varchar", "postgres", "write", "assign", tc.RECIPE_NATIVE, evidence=())
        lit = next(c for c in write_cells if c["shape"] == "req_lit")
        failing = [dict(_measured(c), targets={"postgres": {"status": "SILENT"}, "oracle": {"status": "PASS"}})
                   if c["id"] == lit["id"] else _measured(c) for c in cells]

        def states(rows):
            table, _, _ = _table(tc, reads, [cast, native, other], rows, index)
            out = []
            for shape in ("column", "literal"):
                entry = tc.lookup(lit["source_type"], target, "postgres", "write", "assign", table, shape)
                out.append(None if entry is None else (entry.recipe, reads.required_mark(entry)[0]))
            entry = tc.lookup("varchar(10)", "varchar(20)", "postgres", "write", "assign", table, "column")
            out.append(None if entry is None else entry.recipe)
            return out
        got[(source, target)] = [states([_measured(c) for c in cells]),
                                 states([_measured(c) for c in cells if c["syntax"] == "cast"]), states(failing)]
        certified = (recipe, "certified")
        refused = (tc.RECIPE_REFUSE, "refused")
        native_text = tc.RECIPE_NATIVE
        env.check("generator: the %s assign entry of %s into %s certifies per shape from complete write keys, is "
                  "refused without the write set, and a failing write cell refuses its shape only; a pair outside "
                  "the rule keeps its native entry" % (recipe, source, target),
                  got[(source, target)] == [[certified, certified, native_text], [refused, refused, native_text],
                                            [certified, refused, native_text]], got[(source, target)])


CHECKS = [stdev_distinct, variance_overflow, variance_window, bare_names, judge_w01, dateadd_range, float_frames,
          planned_writes]
