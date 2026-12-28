"""Static checks of the edge pass ``tsql_edges``: the handlers, the edge plans, the ledger, the implicit contexts of
``lower_cast``, the second owners that go (``TO_FIRST``, ``_value_for_type``, the edge branches of X14, X16, X24, X29
and ``union_lossy``) and the parent recipes of D14.

The checks: every operator class of the corpus parse has a handler or is transparent; the second owners are gone or
call the owner; the edge table and the conversion owner read the edge contexts; the forms of each edge by their
translation needle or refusal on each target; and negative controls through the production code: a disabled D14 or X14
leaves an obligation that the ledger refuses, a pass without the ISNULL handler leaves the date edge native, and a
node class without a handler refuses mixed types.
"""

import ast

from . import source_index
from .helpers import absent, refused, sql_of
from .source_index import calls_of

EDGE_FORMS = [
    ("ISNULL(date, GETDATE()) converts GETDATE() to the date", "read",
     "SELECT ISNULL(s_date, GETDATE()) FROM w_matrix", "postgres", "COALESCE(s_date, CAST(LOCALTIMESTAMP(3) AS DATE))"),
    ("ISNULL(date, GETDATE()) converts GETDATE() to the date", "read",
     "SELECT ISNULL(s_date, GETDATE()) FROM w_matrix", "oracle", "TRUNC(CAST(SYSTIMESTAMP AS TIMESTAMP(3)))"),
    ("the optional date parameter ISNULL(@asof, GETDATE()) is a date", "read",
     "DECLARE @asof date = NULL; SELECT id FROM w_matrix WHERE s_dtm < ISNULL(@asof, GETDATE())", "postgres",
     "CAST(LOCALTIMESTAMP(3) AS DATE)"),
    ("ISNULL(date, datetime) in a comparison", "read",
     "SELECT id FROM w_matrix WHERE ISNULL(s_date, s_dtm) = '2024-02-29'", "oracle", "COALESCE(S_DATE, TRUNC(S_DTM))"),
    ("the LAG default takes the date type", "read",
     "SELECT LAG(s_date, 1, s_dtm) OVER (ORDER BY id) FROM w_matrix", "postgres", "LAG(s_date, 1, CAST(s_dtm AS DATE))"),
    ("COALESCE(datetime, datetime2) puts the datetime on its exact value", "read",
     "SELECT COALESCE(s_dtm, s_dt2) FROM w_matrix", "postgres", "ROUND(EXTRACT(SECOND FROM s_dtm) * 300) / 300, 6)"),
    ("a CASE of AVG and SUM has the union scale", "read",
     "SELECT CASE WHEN COUNT(*) > 1 THEN AVG(s_dec) ELSE SUM(s_dec) END FROM w_matrix", "both",
     "AS DECIMAL(38, 2))|AS NUMBER(38, 2))"),
    ("COALESCE(date, datetime) has the range guard", "read",
     "SELECT COALESCE(s_date, s_dtm) FROM w_matrix", "both", "s_date < DATE '1753-01-01'|S_DATE < DATE '1753-01-01'"),
    ("an assignment of a date to a datetime column has the range guard", "write",
     "UPDATE w_matrix SET t_dtm = s_date", "both", "s_date < DATE '1753-01-01'|S_DATE < DATE '1753-01-01'"),
    ("a comparison of a date with a datetime keeps the native comparison", "read",
     "SELECT id FROM w_matrix WHERE s_date < GETDATE()", "postgres", "s_date < LOCALTIMESTAMP(3)"),
    ("a text result of a decimal CASE folds to the result scale", "read",
     "SELECT CASE WHEN id = 1 THEN s_dec ELSE '1.555' END FROM w_matrix", "both", "ELSE 1.56|ELSE 1.56"),
    ("a text result of an int CASE raises at run time where SQL Server raises", "read",
     "SELECT CASE WHEN id = 1 THEN s_int ELSE '1.5' END FROM w_matrix", "postgres", "CAST('x' || '1.5'"),
    ("BETWEEN of a varchar with decimal bounds converts the varchar", "read",
     "SELECT id FROM w_matrix WHERE s_vc BETWEEN 1.5 AND 2.5", "postgres", "AS DECIMAL) END BETWEEN 1.5 AND 2.5"),
    ("ANY of a varchar with a decimal subquery converts the varchar", "read",
     "SELECT id FROM w_matrix WHERE s_vc = ANY (SELECT CAST(2.5 AS decimal(2,1)) FROM w_matrix)", "oracle",
     "AS NUMBER(2, 1)) WHEN NOT S_VC IS NULL"),
    ("a text column against a uniqueidentifier is checked as SQL Server converts it", "read",
     "SELECT m.id FROM w_matrix m WHERE m.s_uid = m.s_vc", "postgres", "AS UUID)"),
    ("a LAG default that can raise is evaluated on every row", "read",
     "SELECT LAG(s_int, 1, 10 / s_int) OVER (ORDER BY id) FROM w_matrix", "postgres", "WHEN 10 / s_int IS NULL"),
    ("R1 NULLIF of a text and a uniqueidentifier returns the text", "read",
     "SELECT NULLIF('00000000-0000-0000-0000-000000000001tail', CAST('00000000-0000-0000-0000-000000000002' AS "
     "uniqueidentifier))", "both", "ELSE '00000000-0000-0000-0000-000000000001tail'"),
    ("a simple CASE of a datetime2 and a datetime is the exact comparison of D14", "read",
     "SELECT CASE s_dt2 WHEN s_dtm THEN 1 ELSE 0 END FROM w_matrix", "postgres",
     "CEIL(ROUND(EXTRACT(SECOND FROM s_dtm) * 300) / 300 * 1000000)"),
    ("CHOOSE converts its values to their union type", "read",
     "SELECT CHOOSE(1, s_dtm, s_dt2) FROM w_matrix", "postgres", "ROUND(EXTRACT(SECOND FROM s_dtm) * 300) / 300, 6)"),
    ("an IN list with a D14 pair is the OR of its comparisons", "read",
     "SELECT id FROM w_matrix WHERE s_dt2 IN (s_dtm, s_date)", "postgres", "OR s_dt2 = s_date"),
    ("NULLIF of a datetime and a datetime2 compares exactly and returns the datetime", "read",
     "SELECT NULLIF(s_dtm, s_dt2) FROM w_matrix", "postgres", "ELSE s_dtm"),
    ("an int replacement of a decimal ISNULL shows the decimal scale on PostgreSQL", "read",
     "SELECT ISNULL(s_dec, 0) FROM w_matrix", "both", "COALESCE(s_dec, 0.00)|COALESCE(S_DEC, 0)"),
    ("an int branch of a decimal union shows the union scale on PostgreSQL", "read",
     "SELECT s_int FROM w_matrix UNION ALL SELECT s_dec FROM w_matrix", "both",
     "CAST(s_int AS DECIMAL(12, 2))|SELECT S_INT FROM W_MATRIX"),
    ("an int result of a decimal CASE shows the result scale on PostgreSQL", "read",
     "SELECT IIF(id > 1, s_int, s_dec) FROM w_matrix", "postgres", "THEN CAST(s_int AS DECIMAL(12, 2)) ELSE s_dec"),
    ("GREATEST of a date and a datetime2 converts the date on Oracle (X30 refused the mix)", "read",
     "SELECT GREATEST(s_date, s_dt2) FROM w_matrix", "oracle", "COALESCE(CAST(S_DATE AS TIMESTAMP(6)), S_DT2)"),
]

LAZY_RAISE = "+ 10 + 0 * PG_BACKEND_PID() AS DECIMAL(1, 0))|+ 10 AS NUMBER(1))"
EDGE_LAZY = [
    ("an ISNULL replacement out of the decimal range raises when it is read", "read",
     "SELECT ISNULL(CAST(NULL AS decimal(5,2)), '123456789012345678901234567890')", "both", LAZY_RAISE),
    ("an ISNULL number replacement out of the decimal range raises when it is read", "read",
     "SELECT ISNULL(s_dec, 123456) FROM w_matrix", "both", LAZY_RAISE),
    ("COALESCE(tinyint, '300') raises when the text is read", "read",
     "SELECT COALESCE(t_ti, '300') FROM w_matrix", "both", LAZY_RAISE),
    ("a CASE branch out of the decimal range raises when it is read", "read",
     "SELECT CASE WHEN id = 1 THEN s_dec ELSE '12345678' END FROM w_matrix", "both", LAZY_RAISE),
    ("a union operand out of the decimal range raises when its row is read", "read",
     "SELECT u.x FROM (SELECT s_dec AS x FROM w_matrix UNION ALL SELECT '12345678' FROM w_matrix WHERE id = 0) AS u",
     "both", LAZY_RAISE),
]

EDGE_REFUSED = [
    ("a VALUES text past the union precision", "read",
     "SELECT d.x FROM (VALUES (CAST(12.5 AS decimal(7,2))), ('12345678')) AS d(x)", "both", "8115"),
    ("a VALUES text past the union precision", "write",
     "INSERT INTO t_kv (k, v, n) VALUES ('a', 1.0, 1), ('b', '123456789012345678901234567890', 2)", "both", "8115"),
    ("a VALUES text past the int range", "write",
     "INSERT INTO t_kv (k, v, n) VALUES ('a', 1, 1), ('b', '2147483648', 2)", "both", "Msg 248"),
    ("a text column against a uniqueidentifier on Oracle", "read",
     "SELECT m.id FROM w_matrix m WHERE m.s_uid = m.s_vc", "oracle", "uniqueidentifier"),
    ("an IN subquery of a datetime2 and a datetime on PostgreSQL", "read",
     "SELECT id FROM w_matrix WHERE s_dt2 IN (SELECT s_dtm FROM w_matrix)", "postgres",
     "the IN subquery compares a datetime"),
    ("the datetimeoffset scope cut of a non-literal comparison", "read",
     "SELECT id FROM w_matrix WHERE SYSDATETIMEOFFSET() > s_dt2", "both", "not supported yet"),
    ("fail closed: a comparison of an xml value and a text (no type of highest precedence)", "read",
     "SELECT 1 WHERE CAST('<a/>' AS xml) = 'x'", "both", "is not known here"),
    ("fail closed: an IN list of a value of unknown type with a text and a number", "read",
     "SELECT id FROM w_matrix WHERE dbo.f(id) IN ('a', 5)", "both", "is not known here"),
    ("IS DISTINCT FROM of a datetime2 and a datetime (D14 writes the comparisons only)", "read",
     "SELECT id FROM w_matrix WHERE s_dt2 IS DISTINCT FROM s_dtm", "postgres", "IS [NOT] DISTINCT FROM"),
]

F4_FORMS = [
    ("INSERT INTO res_country (code, name) VALUES ('ZZ', 'Zed'), ('ZY', 'zed')", "JSONB_BUILD_OBJECT('en_US', 'zed')"),
    ("INSERT INTO res_country (code, name) VALUES ('ZZ', N'Zed'), ('ZY', N'zed')",
     "JSONB_BUILD_OBJECT('en_US', 'zed')"),
    ("INSERT INTO res_country (code, name) VALUES ('ZY', 1.5), ('ZX', '2')", "JSONB_BUILD_OBJECT('en_US', '2.0')"),
    ("INSERT INTO res_country (code, name) VALUES ('ZZ', 'Zed'), ('ZY', NULL)", "('ZY', NULL)"),
]

SHAPES = [("N'x'", "literal"), ("-N'1'", "literal"), ("-(1)", "literal"), ("(-(2.5))", "literal"), ("NULL", "literal"),
          ("s_int", "column"), ("(s_int)", "column"), ("-s_int", "expression"), ("s_int + 1", "expression"),
          ("@v", "expression")]

SECOND_OWNERS = ("TO_FIRST", "_value_for_type", "_literal_for_type", "_replace_by_type", "_fold_number_text",
                 "x16_boolean_number", "x24_uuid_text", "_uuid_literal", "UUID_TEXT_NODES", "_numeric_side",
                 "_literal_number_side")


def _targets(env, target):
    return env.targets if target == "both" else (target,)


def handlers(env):
    """Every operator class (``tsql_edges._operator``) of the parse of the corpus has a handler or is transparent, and
    no class is both. The parse is the translator's own one, so each case that a target translates must have it."""
    import logging

    from sqlglot import exp

    from tsql_translator import tsql_edges
    from . import owner_scan
    seen, lost = {}, []
    logger = logging.getLogger("sqlglot")
    level = logger.level
    logger.setLevel(logging.ERROR)
    try:
        for case, tree, own in owner_scan.corpus_parses(env.tool_dir):
            if not own and any(owner_scan.translated(case, target) for target in env.targets):
                lost.append(case["id"])
            for node in (tree.walk() if tree is not None else ()):
                if isinstance(node, (exp.Binary, exp.Func, exp.Predicate, exp.Unary)):
                    seen.setdefault(type(node), case["id"])
    finally:
        logger.setLevel(level)
    env.check("every corpus case that a target translates has the parse of the translator", not lost, lost[:8])
    missing = sorted("%s (%s)" % (cls.__name__, case) for cls, case in seen.items()
                     if cls not in tsql_edges.HANDLERS and cls not in tsql_edges.TRANSPARENT)
    env.check("every operator class of the corpus parse has a handler or is transparent (%d classes)" % len(seen),
              not missing, missing[:8])
    both = sorted(cls.__name__ for cls in tsql_edges.HANDLERS if cls in tsql_edges.TRANSPARENT)
    env.check("no class has a handler and is transparent", not both, both)


def second_owners(env):
    """The second owners of the edges are gone, or they call the owner (``tsql_edges``)."""
    from tsql_translator import tsql_expr
    left = [name for name in SECOND_OWNERS if not absent(name)]
    env.check("no translator module defines the second edge owners (%s)" % ", ".join(SECOND_OWNERS), not left, left)
    x29 = source_index.function("x29_union_types")
    builds = sorted(calls_of(x29) & {"Cast", "_edge_cast", "_wrap_value", "wrap_in_place", "l01_cast"}) \
        if x29 is not None else ["missing"]
    env.check("X29 selects no edge and builds no cast (the edge pass does)", not builds, builds)
    lossy = source_index.function("union_lossy", "tsql_setops.py")
    aliases = source_index.imported(source_index.tree_of("tsql_setops.py"))
    called = {aliases.get(name, (None, name))[1] for name in calls_of(lossy)}
    env.check("tsql_setops.union_lossy is a caller of tsql_changes.union_lossy",
              lossy is not None and "union_lossy" in called and len(lossy.body) <= 2, ast.dump(lossy)[:200]
              if lossy is not None else "missing")
    rules = [rule for rule in tsql_expr.EXPR_RULES if getattr(rule.fn, "__name__", "") == "x14_text_number"]
    from sqlglot import exp
    nodes = set(rules[0].nodes) if rules else set()
    env.check("X14 of the node walk keeps only the blank text of * - / % (CASE, COALESCE, IN and the comparisons are "
              "edges of the edge pass)", rules and nodes == {exp.Mul, exp.Sub, exp.Div, exp.Mod}, nodes)
    conversion = source_index.function("_conversion")
    calls = calls_of(conversion) if conversion is not None else set()
    env.check("the conversion owner reads the implicit contexts and the edge table (lower_cast)",
              {"implicit_context", "edge_table", "needs_guard", "range_guard"} <= calls, sorted(calls)[:20])
    d14 = source_index.function("d14_compare")
    env.check("D14 discharges the obligations of the edge pass", d14 is not None and "discharge" in calls_of(d14))
    operand = source_index.function("x14_text_operand")
    env.check("X14 (x14_text_operand) discharges the obligations of the text operands",
              operand is not None and "discharge" in calls_of(operand))


def edge_table(env):
    """The edge contexts read the generated table through ``tsql_edges.edge_table``: the entries of the date range
    guard decide a date into datetime of a result edge and of an assignment, the CAST entry still refuses the explicit
    CAST; an empty generated table certifies nothing."""
    from tsql_translator import tsql_convert
    from tsql_translator import tsql_edges
    for engine in tsql_convert.TARGETS:
        found = tsql_convert.lookup("date", "datetime", engine, "read", "result", table=tsql_edges.edge_table())
        env.check("%s: date into datetime of a result edge is the guarded D rule" % engine,
                  found is not None and found.recipe == tsql_convert.RECIPE_DATE, found)
        found = tsql_convert.lookup("date", "datetime", engine, "write", "assign", table=tsql_edges.edge_table())
        env.check("%s: date into a datetime column is the guarded D rule" % engine,
                  found is not None and found.recipe == tsql_convert.RECIPE_DATE, found)
        cast = tsql_convert.lookup("date", "datetime", engine, "read", "cast", table=tsql_edges.edge_table())
        plain = tsql_convert.lookup("date", "datetime", engine, "read", "cast")
        env.check("%s: the explicit CAST of date to datetime keeps the entry of the generated table" % engine,
                  cast is plain, (cast, plain))
    with env.patched("CONVERSIONS", {}):
        env.check("an empty generated table gives an empty edge table", not tsql_edges.edge_table())


def item_forms(env):
    """The checks by their translation needle (a needle "a|b" is a for PostgreSQL, b for Oracle) or
    refusal."""
    for label, mode, text, target, needle in EDGE_FORMS:
        for one in _targets(env, target):
            want = needle.split("|")[0 if one == "postgres" else -1]
            result = env.translate(text, one, mode=mode)
            env.check("%s: %s" % (one, label), result.ok and want in sql_of(result), result.refusal or result.sql)
    for label, mode, text, target, needle in EDGE_LAZY:
        for one in _targets(env, target):
            want = needle.split("|")[0 if one == "postgres" else -1]
            result = env.translate(text, one, mode=mode)
            env.check("%s: %s" % (one, label), result.ok and want in sql_of(result), result.refusal or result.sql)
    for label, mode, text, target, needle in EDGE_REFUSED:
        for one in _targets(env, target):
            result = env.translate(text, one, mode=mode)
            env.check("%s: %s is refused" % (one, label), refused(result, needle),
                      result.refusal or result.sql)
    pg = env.schema("dml", "postgres", name="pg_subset")
    for text, needle in F4_FORMS:
        result = env.translate(text, "postgres", mode="write", schema=pg)
        env.check("postgres: %s translates with each value in its jsonb object" % text,
                  result.ok and needle in sql_of(result), result.refusal or result.sql)
    text = "INSERT INTO res_country (code, name) VALUES ('ZZ', 'Zed'), ('ZY', 5)"
    result = env.translate(text, "postgres", mode="write", schema=pg)
    env.check("postgres: %s is refused as SQL Server raises (Msg 245), not by an internal check" % text,
              refused(result, "cannot convert 'Zed' to int"), result.refusal or result.sql)


def controls(env):
    """Negative controls through the production code: a disabled D14 or X14 leaves an obligation that the ledger
    refuses (R25 internal); without the ISNULL handler of the edge pass the date edge stays native; a node class
    without a handler whose children are in different families is refused."""
    from sqlglot import exp

    from tsql_translator import tsql_base
    from tsql_translator import tsql_edges
    result = env.translate("SELECT id FROM w_matrix WHERE s_dt2 = s_dtm", "postgres", disabled=("D14",))
    env.check("control: with D14 disabled the D14 obligation is refused by the ledger",
              refused(result, "check of the implicit conversions", internal=True), result.refusal or result.sql)
    result = env.translate("SELECT '5' / 2", "oracle", disabled=("X14",))
    env.check("control: with X14 disabled the obligation of the text operand is refused by the ledger",
              refused(result, "check of the implicit conversions", internal=True), result.refusal or result.sql)
    text = "SELECT ISNULL(s_date, GETDATE()) FROM w_matrix"
    original = tsql_edges.HANDLERS.pop(exp.Coalesce)
    try:
        result = env.translate(text, "postgres")
        env.check("control: without the ISNULL handler of the edge pass GETDATE() stays a timestamp",
                  result.ok and "CAST(LOCALTIMESTAMP(3) AS DATE)" not in sql_of(result), result.refusal or result.sql)
    finally:
        tsql_edges.HANDLERS[exp.Coalesce] = original
    result = env.translate(text, "postgres")
    env.check("control: with the handler back the date edge converts", result.ok and "CAST(LOCALTIMESTAMP(3) AS DATE)"
              in sql_of(result), result.refusal or result.sql)

    class Context:
        def __init__(self):
            self.refusals = []

        def refuse(self, rid, message=None, node=None, detail=None, **fmt):
            self.refusals.append((rid, detail))
            raise tsql_base.RefuseError(rid, detail or "", None, None)

    rc = Context()
    node = exp.Levenshtein(this=exp.Literal.string("a"), expression=exp.Literal.number(1))
    try:
        tsql_edges._fail_closed(node, rc)
    except tsql_base.RefuseError:
        pass
    env.check("control: a node class without a handler whose children are text and int is refused",
              exp.Levenshtein not in tsql_edges.TRANSPARENT and rc.refusals and rc.refusals[-1][0] == "R25",
              rc.refusals)


def shapes(env):
    """The source shape of an operand (``tsql_edges.shape_of``, the shape keys of the generated table: GM request) and
    the shape that the conversion owner looks up: the edge shape of a cast of the edge pass, in every lookup of
    ``_conversion``; the arithmetic text operands of X14 are casts of the edge context "arithmetic"."""
    import sqlglot
    from sqlglot import exp

    from tsql_translator import tsql_dialects
    from tsql_translator import tsql_edges
    from tsql_translator import tsql_base
    wrong = []
    for text, want in SHAPES:
        tree = sqlglot.parse_one("SELECT CAST(%s AS int) AS v FROM w_matrix" % text, read=tsql_dialects.TsqlX)
        found = tsql_edges.shape_of(tree.find(exp.Cast).this)
        if found != want:
            wrong.append((text, found))
    env.check("shape_of: a literal (N'..', negative, in parentheses, NULL), a column and an expression", not wrong,
              wrong)
    cast = tsql_edges.implicit_cast(exp.Literal.number(1), tsql_base.build_type("decimal(5,2)"), "result", "literal")
    env.check("an implicit cast carries its context and the edge shape",
              tsql_edges.implicit_context(cast) == "result" and tsql_edges.cast_shape(cast, cast.this) == "literal")
    conversion = source_index.function("_conversion")
    lookups = [node for node in ast.walk(conversion) if isinstance(node, ast.Call)
               and isinstance(node.func, ast.Attribute) and node.func.attr == "lookup"] if conversion else []
    env.check("every lookup of the conversion owner names the source shape (%d)" % len(lookups),
              lookups and all(any(k.arg == "shape" for k in call.keywords) for call in lookups), len(lookups))
    for name in ("_owner_number", "x14_text_operand"):
        function = source_index.function(name)
        env.check("%s builds the cast of the edge context arithmetic" % name,
                  function is not None and "implicit_cast" in calls_of(function))
    m02 = source_index.function("_union_ps")
    env.check("M02 takes the union type of a VALUES column from the owner of the VALUES type (values_type)",
              m02 is not None and "values_type" in calls_of(m02))
    owner = source_index.function("values_type")
    env.check("the owner of the VALUES type is the union owner with the int-literal rule of every context",
              owner is not None and "_precedence_type" in calls_of(owner) and "rows=" not in ast.unparse(owner))
    result = env.translate("INSERT INTO t_kv (k, v, n) VALUES ('a', 1, 1), ('b', 2.5, 2), ('c', '123', 3)",
                           "postgres", mode="write")
    env.check("VALUES ('a', 1, 1), ('b', 2.5, 2), ('c', '123', 3) is refused as Msg 8115 of "
              "decimal(2,1) (SQL Server 2022 raises it in a derived table and an INSERT into a temporary table; "
              "the INSERT into a table that simple parameterization types as int stores '123.0')",
              not result.ok and "decimal(2,1)" in result.refusal.message, result.refusal or result.sql)
    readers = ("_group_union", "_source_output_type", "_values_types", "sequence_union_problem", "_values_output")
    missing = [name for name in readers if "values_type" not in calls_of(source_index.function(name))]
    env.check("the VALUES readers (conversion point, derived VALUES, X29 and edge-pass VALUES, sequence check, the * "
              "of a VALUES source) ask the owner of the VALUES type", not missing, missing)


def copy_control(env):
    """Control through the production code: a rule that replaces the comparisons of rule E01 by copies before D14
    runs (simulated by wrapping the edge pass) leaves no open obligation, because the ledger keys an E01 comparison
    on its edge id (``tsql_edges.made_compare``), which a copy keeps; with the edge id removed the ledger refuses."""
    from sqlglot import exp

    from tsql_translator import tsql_edges
    original = tsql_edges.elaborate
    text = "SELECT id FROM w_matrix WHERE s_dt2 IN (s_dtm, s_date)"

    def copying(strip):
        def run(root, rc):
            original(root, rc)
            for node in list(root.find_all(exp.EQ)):
                if node.meta_get(tsql_edges.EDGE_ID) is not None:
                    twin = node.copy()
                    if strip:
                        twin.meta.pop(tsql_edges.EDGE_ID, None)
                    node.replace(twin)
        return run

    with env.patched("elaborate", copying(False)):
        kept = env.translate(text, "postgres")
    with env.patched("elaborate", copying(True)):
        stripped = env.translate(text, "postgres")
    env.check("control: copies of the E01 comparisons keep their D14 obligations (the edge id)",
              kept.ok and "CEIL(ROUND(EXTRACT(SECOND FROM s_dtm)" in sql_of(kept), kept.refusal or kept.sql)
    env.check("control: copies without the edge id leave the D14 obligation open (the ledger refuses)",
              refused(stripped, "check of the implicit conversions", internal=True), stripped.refusal or stripped.sql)


def context_controls(env):
    """Controls through the production code: a refuse entry of one edge context in the edge table refuses the edge
    of that context only (the context reaches the table), for an arithmetic text operand, a CASE result and a
    comparison."""
    from tsql_translator import tsql_convert
    from tsql_translator import tsql_edges
    from tsql_translator import tsql_base
    cases = [
        ("arithmetic", "varchar(20)", "int", "SELECT order_no * 2 FROM orders",
         "SELECT order_id FROM orders WHERE order_no = 2"),
        ("result", "int", "decimal(12,2)", "SELECT IIF(id > 1, s_int, s_dec) FROM w_matrix",
         "SELECT s_int + s_dec FROM w_matrix"),
        ("compare", "varchar(40)", "decimal(2,1)", "SELECT id FROM w_matrix WHERE s_vc = 2.5",
         "SELECT id FROM w_matrix WHERE s_vc BETWEEN 2.5 AND 2.5"),
    ]
    for context, source, target, text, other in cases:
        key_source = tsql_convert.type_key(tsql_base.build_type(source))
        key_target = tsql_convert.type_key(tsql_base.build_type(target))
        entry = tsql_convert.Conversion(source=key_source, target_type=key_target, engine="postgres",
                                        mode=tsql_convert.ANY, syntax=context, recipe=tsql_convert.RECIPE_REFUSE,
                                        validation="control of gh.context_controls", failure="refuse", copies=0,
                                        evidence=("control",))
        tsql_edges.EDGE_ENTRIES[entry.key] = entry
        try:
            result = env.translate(text, "postgres")
            second = env.translate(other, "postgres")
        finally:
            del tsql_edges.EDGE_ENTRIES[entry.key]
        env.check("control: a refuse entry of the context %s refuses %s" % (context, text),
                  refused(result, "control of gh.context_controls"),
                  result.refusal or result.sql)
        env.check("control: the refuse entry of the context %s does not refuse %s (another context)" % (context, other),
                  second.ok or "control of gh.context_controls" not in second.refusal.message,
                  second.refusal or second.sql)
        again = env.translate(text, "postgres")
        env.check("control: without the entry %s translates" % text, again.ok, again.refusal)


UNKNOWN_CHILD_FORMS = ["SELECT 1 AS k FROM w_matrix WHERE s_int = dbo.f(s_int)",
                       "SELECT CASE WHEN id = 1 THEN dbo.f(s_int) ELSE 0 END AS k FROM w_matrix",
                       "SELECT dbo.f(s_int) AS k FROM w_matrix UNION ALL SELECT s_int FROM w_matrix"]
UNKNOWN_CHILD_KEPT = ["SELECT 1 AS k FROM nosuch WHERE a = 5",
                      "SELECT 1 AS k FROM w_matrix WHERE ISNUMERIC(s_vc) = 1 AND ISDATE(s_vc) = 1",
                      "SELECT dbo.f(s_int) AS k FROM w_matrix", "SELECT dbo.f(s_int) + 1 AS k FROM w_matrix"]


def unknown_children(env):
    """In a typed statement an
    edge whose child has no known type is refused (R25, the type is not known), also a result and a set-operation
    edge; in a statement with an untyped table (W19) it stays an identity edge, and a value that no edge converts is
    kept (a bare output; an arithmetic operand, for which the edge pass records no edge). The owner types ISNUMERIC
    and ISDATE (int), so the common idioms keep translating."""
    for text in UNKNOWN_CHILD_FORMS:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: an edge of a child of unknown type in a typed statement is refused: %s" % (target, text),
                      refused(result, "is not known here"), result.refusal or result.sql)
    for text in UNKNOWN_CHILD_KEPT:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: no edge of a child of unknown type to refuse (W19, a typed predicate, a bare output): %s"
                      % (target, text), result.ok, result.refusal)


CHECKS = [handlers, second_owners, edge_table, item_forms, controls, shapes, context_controls, copy_control,
          unknown_children]
