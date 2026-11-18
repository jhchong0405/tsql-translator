"""Static checks of group gg (no engine, no database).

* ``once_where_copied``: the conversion owner calls ``once_value`` only when the lowered form names a random or a
  sequence value again (GB with GE): CAST(RAND() * 100 AS int) and NEXT VALUE FOR into an int column translate on
  PostgreSQL with one evaluation, the tinyint range guard of a random value is refused; with the old call (every
  entry with copies > 1) the PostgreSQL forms are refused.
* ``deep_set_chains``: Q12, T03 and T05 walk a 1,000-branch chain with no recursion (``_flatten_set_chain``,
  ``_union_leaves``, ``_set_leaves``: AST, and translations under a low recursion limit).
* ``write_owner_marks``: the casts of the write boundary and of X09 are marked for the conversion owner
  (``tsql_cast_src``), and the write conversions read the union type of a set operation from
  ``set_operation_types``; an ORDER BY that the boundary moves out orders by its wb_ column (a bit column under UNION
  .. ORDER BY 1 translates; without the mark the coverage check refuses it).
* ``money_text_range``: M02 refuses a money or smallmoney text literal outside the range (Msg 8115) and keeps the
  bounds.
* ``sequence_forms``: X02 refuses arithmetic whose scale or division depends on an undeclared sequence, a declared
  sequence type of the catalogue document translates; V01 refuses a sequence variable read in each row.
* ``union_casts``: X29 casts a PostgreSQL bit branch to a number union type, and pads the char branches of an
  Oracle char union.
* ``function_rules``: S25 refuses the functions that neither target has, X30 gives GREATEST and LEAST the NULL rule of
  SQL Server on Oracle and refuses text arguments.
* ``char_text_forms``: a PostgreSQL char value converted to varchar or nvarchar at an
  assignment or a set-operation edge keeps its trailing blanks (the conversion table decides the assignment).
* ``untyped_conversions`` (finish, GB-7): a CAST of a value of unknown type is refused; NULL and NEXT VALUE FOR of an
  undeclared sequence are not.
* ``sequence_places`` (finish): NEXT VALUE FOR where SQL Server rejects it is refused with the message number.
* ``confirmed_defects``: the confirmed defects of an earlier version.
* ``x14_routing``: X14 converts through the conversion owner (``_owner_number``) and leaves
  ``to_number`` to a blank or an unknown type. The freeze of the builders of target casts and of the writers of type
  marks moved to the run-time provenance of
  ``tsql_owner`` and the call-site registry of ``owner_scan`` (``gl.owner_registry``, ``gl.runtime_controls``).
"""

import ast
import json
import re
import sys

RANDOM_TOKEN = re.compile(r"RANDOM\(\)|DBMS_RANDOM\.VALUE")
SEQUENCE_TOKEN = re.compile(r"NEXTVAL", re.I)


def _depth():
    depth, frame = 0, sys._getframe()
    while frame is not None:
        depth, frame = depth + 1, frame.f_back
    return depth


def _refused(result, rid="R25"):
    return result is not None and not result.ok and result.refusal.id == rid


def once_where_copied(env):
    from tsql_translator import tsql_expr
    forms = [("SELECT CAST(RAND() * 100 AS int) AS a", "read", RANDOM_TOKEN),
             ("UPDATE w_matrix SET t_int = NEXT VALUE FOR seq_dml WHERE id = 1", "write", SEQUENCE_TOKEN),
             ("INSERT INTO w_bag (t_int) VALUES (1), (NEXT VALUE FOR seq_dml)", "write", SEQUENCE_TOKEN)]
    for text, mode, token in forms:
        result = env.translate(text, "postgres", mode)
        env.check("postgres: %s translates with one evaluation (the lowering does not copy the value)" % text[:70],
                  result.ok and len(token.findall(result.sql)) == 1, result.refusal or result.sql)
    result = env.translate("SELECT CAST(RAND() * 100 AS tinyint) AS a", "postgres")
    env.check("postgres: the tinyint range guard of a random value is refused (it names the value again)",
              _refused(result), result.refusal or result.sql)
    old = tsql_expr.lower_cast
    try:

        def every_entry(node, rc, rule_id=None):
            decided = node.meta_get("tsql_conversion")
            if decided is None:
                decided = tsql_expr._conversion(node, rc)
                node.meta["tsql_conversion"] = decided
            entry = decided[2]
            if entry is not None and entry.copies > 1 and decided[1] is not None and (
                    rule_id is None or rule_id == decided[1]):
                value = tsql_expr.cast_parts(node)[0]
                tsql_expr.once_value(value, rc)
            return old(node, rc, rule_id)
        tsql_expr.lower_cast = every_entry
        result = env.translate(forms[0][0], "postgres")
    finally:
        tsql_expr.lower_cast = old
    env.check("negative control: once_value for every entry with copies > 1 refuses CAST(RAND() * 100 AS int) on "
              "postgres", _refused(result), result.refusal or result.sql)


def deep_set_chains(env):
    tree = env.tree("tsql_query.py")
    functions = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    recursive = sorted(name for name in ("_flatten_set_chain", "_union_leaves", "_set_leaves")
                       if name not in functions or any(isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                                                       and c.func.id == name for c in ast.walk(functions[name])))
    env.check("tsql_query: _flatten_set_chain, _union_leaves and _set_leaves do not call themselves", not recursive,
              recursive)
    texts = [("read", "SELECT " + " UNION ALL SELECT ".join("%d AS a" % i for i in range(1000))),
             ("write", "INSERT INTO w_bag (t_int) SELECT " + " UNION ALL SELECT ".join(str(i) for i in range(1000))),
             ("read", "SELECT " + " UNION ALL SELECT ".join("'x%d' AS a" % i for i in range(1000)) + " ORDER BY 1"),
             ("read", "SELECT " + " UNION SELECT ".join("'x%d' AS a" % i for i in range(1000))),
             ("read", "SELECT 'a' AS a INTERSECT SELECT 'b' UNION SELECT " + " UNION SELECT ".join(
                 "'y%d'" % i for i in range(1000)))]
    for mode, text in texts:
        for target in env.targets:
            limit = sys.getrecursionlimit()
            try:
                sys.setrecursionlimit(_depth() + 300)
                result = env.translate(text, target, mode)
            finally:
                sys.setrecursionlimit(limit)
            env.check("%s %s: a 1,000-branch chain (%s ..) translates with no RecursionError" % (target, mode,
                                                                                                text[:40]),
                      result.ok, result.refusal)


def write_owner_marks(env):
    from tsql_translator import tsql_expr
    from sqlglot import exp
    seen = []
    original = tsql_expr.assign_coverage

    def spy(root, rc):
        seen.extend(n.meta_get("tsql_cast_src") for n in root.find_all(exp.Cast) if n.meta_get("tsql_cast_src"))
        return original(root, rc)
    try:
        tsql_expr.assign_coverage = spy
        result = env.translate("INSERT INTO w_bag (t_vc40) SELECT s_dtm FROM w_matrix UNION ALL SELECT s_dt2 FROM "
                               "w_matrix", "postgres", "write")
    finally:
        tsql_expr.assign_coverage = original
    env.check("X09 of a union into a text column marks its casts for the conversion owner (the set-operation edge "
              "of the edge pass, assign)",
              result.ok and "assign" in seen and bool({"edge", "implicit:edge"} & set(seen)), (seen, result.refusal))
    calls = {n.func.id for n in ast.walk(env.function("tsql_expr.py", "_group_union")) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Name)}
    env.check("the write conversions read the union type of a set operation from set_operation_types",
              "_setop_column_type" in calls and "set_operation_types" in {
                  n.func.id for n in ast.walk(env.function("tsql_expr.py", "_setop_column_type"))
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}, sorted(calls))
    text = "INSERT INTO w_bag (t_bit) SELECT s_int FROM w_matrix UNION SELECT s_int * 2 FROM w_matrix ORDER BY 1"
    for target in env.targets:
        result = env.translate(text, target, "write")
        env.check("%s: a bit column under UNION .. ORDER BY 1 translates, ordered by the wb_ column" % target,
                  result.ok and re.search(r"ORDER BY\s+wb_\.w1_", result.sql or ""), result.refusal or result.sql)
    order = tsql_expr._coverage_ordered

    def unmarked(ordered, first):
        for item in ordered.expressions:
            item.meta.pop("tsql_boundary_order", None)
        return order(ordered, first)
    try:
        tsql_expr._coverage_ordered = unmarked
        result = env.translate(text, "postgres", "write")
    finally:
        tsql_expr._coverage_ordered = order
    env.check("negative control: without the boundary order mark the coverage check refuses it (internal)",
              _refused(result) and "internal" in result.refusal.message, result.refusal or result.sql)


def money_text_range(env):
    refused = ["INSERT INTO w_bag (t_mon) VALUES ('950000000000000')", "UPDATE w_bag SET t_mon = '950000000000000'",
               "INSERT INTO w_bag (t_mon) VALUES ('922337203685477.58075')",
               "INSERT INTO w_edge (id, e_smon) VALUES (999, '300000')"]
    kept = ["INSERT INTO w_bag (t_mon) VALUES ('922337203685477.5807')",
            "INSERT INTO w_bag (t_mon) VALUES ('-922337203685477.5808'), ('12.5')",
            "INSERT INTO w_edge (id, e_smon) VALUES (999, '214748.3647')"]
    for target in env.targets:
        for text in refused:
            result = env.translate(text, target, "write")
            env.check("%s: M02 refuses %s (Msg 8115)" % (target, text[:70]),
                      _refused(result) and "8115" in result.refusal.message, result.refusal or result.sql)
        for text in kept:
            result = env.translate(text, target, "write")
            env.check("%s: M02 keeps %s" % (target, text[:70]), result.ok, result.refusal)


def sequence_forms(env):
    from tsql_translator import tsql_schema
    refused = [("SELECT 1.0 / NEXT VALUE FOR seq_dml AS a", "read"), ("SELECT NEXT VALUE FOR seq_dml / 2 AS a", "read"),
               ("UPDATE w_matrix SET t_vc40 = 1.0 / NEXT VALUE FOR seq_dml WHERE id = 1", "write"),
               ("SELECT NEXT VALUE FOR seq_dml * CAST(1.5 AS decimal(38,20)) AS a", "read"),
               ("DECLARE @n int = NEXT VALUE FOR seq_dml; SELECT @n AS a, customer_id FROM customers", "read"),
               ("SELECT NEXT VALUE FOR seq_dml + 0.5 AS a", "read")]
    kept = [("SELECT NEXT VALUE FOR seq_dml * 1.5 AS a", "read"),
            ("SELECT CAST(NEXT VALUE FOR seq_dml AS int) / 7.0 AS a", "read"),
            ("DECLARE @n int = NEXT VALUE FOR seq_dml; SELECT @n AS a", "read")]
    for target in env.targets:
        for text, mode in refused:
            result = env.translate(text, target, mode)
            env.check("%s: %s is refused (the value depends on the sequence)" % (target, text[:70]),
                      _refused(result), result.refusal or result.sql)
        for text, mode in kept:
            result = env.translate(text, target, mode)
            env.check("%s: %s translates" % (target, text[:70]), result.ok, result.refusal)
        with open(env.corpus / "schema_fixture.json", encoding="utf-8") as handle:
            base = json.load(handle)["catalogues"]["dml"][target]
        doc = dict(base, sequences={"seq_dml": "int"})
        result = env.translate("SELECT 1.0 / NEXT VALUE FOR seq_dml AS a", target, schema=tsql_schema.build(doc))
        env.check("%s: with the declared sequence type int, 1.0 / NEXT VALUE FOR seq_dml has the 12 decimals of SQL "
                  "Server" % target, result.ok and ("000000000001" in result.sql or ", 12)" in result.sql),
                  result.refusal or result.sql)


def union_casts(env):
    result = env.translate("SELECT s_bit AS v FROM w_matrix UNION SELECT s_ti FROM w_matrix", "postgres")
    env.check("postgres: a bit branch of a number union is CAST(CAST(v AS INT) AS <union type>)",
              result.ok and "CAST(CAST(s_bit AS INT) AS SMALLINT)" in result.sql, result.refusal or result.sql)
    text = ("SELECT v + '|' AS a FROM (SELECT CAST(name AS char(5)) AS v FROM products UNION ALL SELECT CAST(name AS "
            "char(10)) FROM products) d")
    result = env.translate(text, "oracle", category="funcs")
    env.check("oracle: the char(5) branch of a char(10) union is padded to CHAR(10)",
              result.ok and "AS CHAR(5 CHAR)) AS CHAR(10 CHAR))" in result.sql, result.refusal or result.sql)


def function_rules(env):
    for name, call in (("DIFFERENCE", "DIFFERENCE(city, state)"), ("ISJSON", "ISJSON(city)"),
                       ("CRYPT_GEN_RANDOM", "CRYPT_GEN_RANDOM(4)"), ("FORMATMESSAGE", "FORMATMESSAGE('%s', city)"),
                       ("COMPRESS", "COMPRESS(city)"), ("COL_LENGTH", "COL_LENGTH('customers', 'city')")):
        for target in env.targets:
            result = env.translate("SELECT %s AS d FROM customers" % call, target)
            env.check("%s: S25 refuses %s" % (target, name), _refused(result) and name in result.refusal.message,
                      result.refusal or result.sql)
    result = env.translate("SELECT GREATEST(s_int, NULL, 2) AS g FROM w_matrix", "oracle")
    env.check("oracle: X30 writes each GREATEST argument as COALESCE of the arguments",
              result.ok and "GREATEST(COALESCE(" in result.sql, result.refusal or result.sql)
    result = env.translate("SELECT GREATEST(s_int, NULL, 2) AS g FROM w_matrix", "postgres")
    env.check("postgres: GREATEST keeps its form (PostgreSQL ignores NULL arguments)",
              result.ok and "GREATEST(s_int, NULL, 2)" in result.sql, result.refusal or result.sql)
    for target in env.targets:
        result = env.translate("SELECT GREATEST(s_vc, 'a') AS g FROM w_matrix", target)
        env.check("%s: X30 refuses GREATEST of a text value" % target, _refused(result), result.refusal or result.sql)


CHAR_TEXT_FORMS = [
    ("an INSERT .. SELECT of a char value into a varchar column", "write",
     "INSERT INTO w_bag (t_vc40) SELECT CAST('a' AS char(5))", "RPAD(CAST(CAST('a' AS CHAR(5)) AS TEXT), 5)"),
    ("an UPDATE of a char column into a varchar column", "write", "UPDATE w_matrix SET t_vc40 = t_ch10",
     "SET t_vc40 = RPAD(CAST(t_ch10 AS TEXT), 10)"),
    ("a MERGE INSERT of a char value into a varchar column", "write",
     "MERGE INTO w_bag AS t USING (SELECT CAST('q' AS char(4)) AS c) AS s ON 1 = 0 WHEN NOT MATCHED THEN INSERT "
     "(t_vc40) VALUES (s.c);", "VALUES (RPAD(CAST(s.c AS TEXT), 4))"),
    ("a char branch of a varchar union written into a varchar column", "write",
     "INSERT INTO w_bag (t_vc40) SELECT CAST('a' AS char(5)) UNION ALL SELECT CAST('b' AS varchar(10))",
     "CAST(RPAD(CAST(CAST('a' AS CHAR(5)) AS TEXT), 5) AS VARCHAR(10))"),
    ("a char branch of a varchar union in a derived table (char_union_varchar)", "read",
     "SELECT d.v + '|' FROM (SELECT CAST('a' AS char(5)) AS v UNION ALL SELECT CAST('b' AS varchar(10))) AS d",
     "CAST(RPAD(CAST(CAST('a' AS CHAR(5)) AS TEXT), 5) AS VARCHAR(10))"),
]


def char_text_forms(env):
    """Finish, item a (char_union_varchar): on PostgreSQL a char(n) value converted to varchar or
    nvarchar keeps its trailing blanks, as on SQL Server: the assignment of the conversion point is the padded text
    (the conversion table has no native assign entry for it), and a char branch of a varchar union gets the edge cast
    of X29, whose argument X11 pads. The length check of the assignment stays PostgreSQL's (no cast to the column
    type). Oracle keeps the blanks of a CHAR value and is unchanged. The control installs the native assign entries
    again: the INSERT then has no padding."""
    import dataclasses

    from tsql_translator import tsql_convert
    for label, mode, text, needle in CHAR_TEXT_FORMS:
        result = env.translate(text, "postgres", mode=mode)
        env.check("postgres: %s keeps the blanks" % label, result.ok and needle in " ".join(result.sql.split()),
                  result.refusal or result.sql)
        result = env.translate(text, "oracle", mode=mode)
        env.check("oracle: %s translates with no RPAD" % label, result.ok and "RPAD" not in result.sql,
                  result.refusal or result.sql)
    result = env.translate("INSERT INTO w_bag (t_vc5) SELECT CAST('abcdefg' AS char(10))", "postgres", mode="write")
    env.check("postgres: a char(10) into varchar(5) is refused (the measured table: SQL Server's assignment raises "
              "Msg 2628 where its CAST cuts, and the pair has no assign entry)",
              not result.ok and result.refusal.id == "R25" and "the conversion table refuses it" in
              result.refusal.message, result.refusal or result.sql)
    result = env.translate("INSERT INTO w_bag (t_vc40) SELECT CAST('abc' AS char(10))", "postgres", mode="write")
    env.check("postgres: the padded value of a char(10) into varchar(40) has no cast to VARCHAR(40) (PostgreSQL's "
              "assignment raises for characters that are not blanks, as SQL Server does)",
              result.ok and "VARCHAR(40)" not in result.sql and "RPAD(" in result.sql, result.refusal or result.sql)
    for source, column, engine, native in (("char", "varchar", "postgres", False), ("nchar", "nvarchar", "postgres",
                                                                                     False),
                                           ("char", "varchar", "oracle", False), ("char", "char", "postgres", True)):
        entry = tsql_convert.lookup(source, column, engine, "write", "assign")
        env.check("the conversion table: %s into %s on %s is %s" % (source, column, engine,
                                                                   "native" if native else "not native"),
                  (entry is not None and entry.syntax == "assign" and entry.recipe == tsql_convert.RECIPE_NATIVE)
                  == native, entry)
    saved = dict(tsql_convert.CONVERSIONS)
    try:
        extra = {}
        for source in ("char", "nchar"):
            for column in ("varchar", "nvarchar"):
                base = tsql_convert.lookup("char", "char", "postgres", "write", "assign")
                entry = dataclasses.replace(base, source=source, target_type=column)
                extra[entry.key] = entry
        table = dict(saved)
        table.update(extra)
        tsql_convert.install(table)
        result = env.translate(CHAR_TEXT_FORMS[0][2], "postgres", mode="write")
        env.check("control: with the native assign entries the PostgreSQL INSERT drops the blanks (no RPAD)",
                  result.ok and "RPAD" not in result.sql, result.refusal or result.sql)
    finally:
        tsql_convert.install(saved)


def untyped_conversions(env):
    """Finish, GB-7: a CAST of a value whose type the owner does not know (a table that the catalogue
    does not hold, W19; a function without a type rule) is refused (R25), because SQL Server's conversion depends on
    the source type; CAST(NULL AS t) keeps the base lowering (its result does not depend on a type), and NEXT VALUE
    FOR of an undeclared sequence converts as the assumed bigint (an exact integer). The control patches the refusal
    out (the base path, ``UNTYPED_RECIPES``): the unknown-type CAST then translates."""
    from tsql_translator import tsql_expr
    for text in ("SELECT CAST(x AS int) AS v FROM no_such_table", "SELECT CAST(x AS varchar(10)) AS v FROM no_such_table",
                 "SELECT CAST(dbo.fn(s_int) AS decimal(10,2)) AS v FROM w_matrix"):
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is refused (unknown source type)" % (target, text), _refused(result)
                      and "is unknown here" in result.refusal.message, result.refusal or result.sql)
    for text in ("SELECT CAST(NULL AS int) AS v FROM no_such_table", "SELECT CAST(NEXT VALUE FOR seq_dml AS bigint) AS v"):
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s translates" % (target, text), result.ok, result.refusal or result.sql)
    result = env.translate("SELECT CAST(NEXT VALUE FOR seq_dml AS tinyint) AS v", "oracle")
    env.check("oracle: CAST(NEXT VALUE FOR s AS tinyint) of an undeclared sequence gets the tinyint range guard",
              result.ok and "BETWEEN 0 AND 255" in result.sql, result.refusal or result.sql)
    saved = tsql_expr.UNTYPED_DETAIL
    source = env.source("tsql_expr.py")
    env.check("the conversion owner refuses an unknown type before the table lookup",
              "rc.refuse(\"R25\", node=node, detail=UNTYPED_DETAIL" in source)
    original = tsql_expr._conversion
    try:
        def patched(node, rc):
            value = tsql_expr.cast_parts(node)[0]
            if value is not None and tsql_expr.sql_type(value) is None and not isinstance(value, tsql_expr.exp.Null):
                recipe = tsql_expr.UNTYPED_RECIPES.get(tsql_expr.kind(tsql_expr.cast_parts(node)[1]), "native")
                if recipe in ("native", tsql_expr.tsql_convert.RECIPE_DATE):
                    node.meta["tsql_lowered"] = recipe
                    return (recipe, None, None)
                return (recipe, tsql_expr.CONVERSION_RECIPES[recipe][0], None)
            return original(node, rc)
        tsql_expr._conversion = patched
        result = env.translate("SELECT CAST(x AS int) AS v FROM no_such_table", "postgres")
        env.check("control: with the base path of UNTYPED_RECIPES the unknown-type CAST translates", result.ok,
                  result.refusal or result.sql)
    finally:
        tsql_expr._conversion = original
        tsql_expr.UNTYPED_DETAIL = saved


SEQUENCE_PLACES = [
    ("SELECT DISTINCT NEXT VALUE FOR seq_dml AS v FROM w_matrix", "read", 11721),
    ("SELECT NEXT VALUE FOR seq_dml AS v FROM w_matrix ORDER BY id", "read", 11723),
    ("SELECT id FROM w_matrix WHERE id = (SELECT NEXT VALUE FOR seq_dml)", "read", 11719),
    ("WITH c AS (SELECT NEXT VALUE FOR seq_dml AS v) SELECT v FROM c", "read", 11719),
    ("SELECT CASE WHEN id > 0 THEN NEXT VALUE FOR seq_dml END AS v FROM w_matrix", "read", 11741),
    ("SELECT COUNT(*) AS n FROM w_matrix GROUP BY id HAVING MAX(id) < NEXT VALUE FOR seq_dml", "read", 11720),
    ("INSERT INTO w_bag (t_int) SELECT ISNULL(NEXT VALUE FOR seq_dml, 0)", "write", 11741),
    ("UPDATE w_matrix SET t_int = (SELECT NEXT VALUE FOR seq_dml) WHERE id = 1", "write", 11719),
    ("MERGE INTO w_bag AS t USING (SELECT 1 AS k) AS s ON 1 = 0 WHEN NOT MATCHED THEN INSERT (t_int) VALUES (NEXT "
     "VALUE FOR seq_dml);", "write", 11742),
    ("INSERT INTO w_bag (t_int) SELECT TOP 2 NEXT VALUE FOR seq_dml FROM w_matrix ORDER BY id", "write", 11723),
]
SEQUENCE_ALLOWED = [
    ("UPDATE w_matrix SET t_int = NEXT VALUE FOR seq_dml WHERE id IN (SELECT id FROM w_matrix WHERE id = 1)", "write"),
    ("INSERT INTO w_bag (t_int, t_bi) VALUES (NEXT VALUE FOR seq_dml, 1), (NEXT VALUE FOR seq_dml, 2)", "write"),
    ("INSERT INTO w_bag (t_int) SELECT NEXT VALUE FOR seq_dml FROM w_matrix AS a JOIN w_key AS k ON k.id > a.id",
     "write"),
    ("DECLARE @n int = NEXT VALUE FOR seq_dml; SELECT CASE WHEN 1 > 0 THEN @n END AS a", "read"),
    ("SELECT NEXT VALUE FOR seq_dml AS a", "read"),
]


def sequence_places(env):
    """NEXT VALUE FOR where SQL Server rejects it (Msg 11719,
    11720, 11721, 11723, 11741, 11742) is refused on both targets with the message number; PostgreSQL ran these
    forms (Oracle most of them raised ORA-02287, its CASE form ran). The allowed places translate. The control
    patches ``tsql_dml.sequence_placement`` out: the PostgreSQL forms then translate."""
    from tsql_translator import tsql_dml
    for text, mode, number in SEQUENCE_PLACES:
        for target in env.targets:
            result = env.translate(text, target, mode=mode)
            env.check("%s: Msg %d form refused: %s" % (target, number, text[:70]), _refused(result)
                      and ("Msg %d" % number) in result.refusal.message, result.refusal or result.sql)
    for text, mode in SEQUENCE_ALLOWED:
        for target in env.targets:
            result = env.translate(text, target, mode=mode)
            env.check("%s: an allowed place translates: %s" % (target, text[:70]), result.ok,
                      result.refusal or result.sql)
    original = tsql_dml.sequence_placement
    try:
        tsql_dml.sequence_placement = lambda root, rc: None
        result = env.translate(SEQUENCE_PLACES[0][0], "postgres")
        env.check("control: without the placement check PostgreSQL translates SELECT DISTINCT NEXT VALUE FOR",
                  result.ok, result.refusal or result.sql)
    finally:
        tsql_dml.sequence_placement = original


REVIEW_FORMS = [
    ("a folded float text keeps its float type", "read", "SELECT 1 / (CAST('0' AS float) + 2) AS v", "postgres",
     "CAST('0' AS DOUBLE PRECISION)"),
    ("a folded decimal text keeps its decimal type", "read", "SELECT CAST('2147483647' AS decimal(10,0)) + 1 AS v",
     "postgres", "CAST(2147483647 AS DECIMAL(10, 0))"),
    ("a 30-digit decimal text folds", "read", "SELECT CAST('123456789012345678901234567890' AS decimal(30,0)) AS v",
     "both", "123456789012345678901234567890"),
    ("a uniqueidentifier text with a suffix is the guid", "read",
     "SELECT TRY_CAST('0E984725-C51C-4BF4-9960-E1C80E27ABA0wrong' AS uniqueidentifier) AS v", "postgres",
     "CAST('0E984725-C51C-4BF4-9960-E1C80E27ABA0' AS UUID)"),
    ("a uniqueidentifier compared with a text is normalized", "read",
     "SELECT COUNT(*) AS n FROM w_matrix WHERE s_uid = '6f9619ff-8b86-d011-b42d-00c04fc964ff'", "oracle",
     "'6F9619FF-8B86-D011-B42D-00C04FC964FF'"),
    ("a CASE text result reads the decimal grammar", "read",
     "SELECT CASE WHEN id = 1 THEN s_dec ELSE s_vc END AS v FROM w_matrix", "both", "'x' ||"),
    ("a set operation with * is written out and cast", "read",
     "SELECT * FROM (SELECT CAST(1.11 AS decimal(38,2)) AS v) a UNION SELECT CAST(1.1 AS decimal(38,1))", "postgres",
     "CAST(v AS DECIMAL(38, 1)) AS v"),
    ("a datetime branch of a datetime2 union is converted in reads", "read",
     "SELECT CAST('2024-06-30 23:59:58.997' AS datetime) AS v UNION ALL SELECT CAST('2024-01-01' AS datetime2(6))",
     "postgres", "* 300) / 300"),
]
REVIEW_REFUSED = [
    ("a 32-digit text next to a uniqueidentifier", "read",
     "SELECT COUNT(*) AS n FROM w_matrix WHERE s_uid = '6F9619FF8B86D011B42D00C04FC964FF'", "Msg 8169"),
    ("a text literal 'NaN' compared with a decimal", "read", "SELECT id FROM w_matrix WHERE s_dec = 'NaN'",
     "Msg 8114"),
    ("a derived set operation with * of differing types", "read",
     "SELECT d.v + '|' AS v FROM (SELECT * FROM (SELECT CAST('a' AS char(5)) AS v) x UNION ALL SELECT CAST('b' AS "
     "char(10))) d", "with *"),
]


def confirmed_defects(env):
    """The confirmed defects, each by its translation needle or refusal, on the targets where it differed. The
    controls take away the CASE edges of the edge pass and
    patch the uniqueidentifier reader back to the base."""
    from tsql_translator import tsql_convert
    from tsql_translator import tsql_expr
    for label, mode, text, target, needle in REVIEW_FORMS:
        for one in (env.targets if target == "both" else (target,)):
            result = env.translate(text, one, mode=mode)
            env.check("%s: %s" % (one, label), result.ok and needle in " ".join(result.sql.split()),
                      result.refusal or result.sql)
    for label, mode, text, needle in REVIEW_REFUSED:
        for one in env.targets:
            result = env.translate(text, one, mode=mode)
            env.check("%s: %s is refused" % (one, label), _refused(result) and needle in result.refusal.message,
                      result.refusal or result.sql)
    result = env.translate("WITH d AS (SELECT RAND()*1000 AS r) SELECT CAST(x.r AS tinyint) AS v FROM d AS x", "oracle")
    env.check("oracle: C3 a random CTE column read through an alias is counted (refused, as without the alias)",
              _refused(result) and "random" in result.refusal.message, result.refusal or result.sql)
    docs = json.loads((env.corpus / "schema_fixture.json").read_text(encoding="utf-8"))["catalogues"]["dml"]["oracle"]
    real = [c for t in docs["objects"] if t.get("name", "").upper() == "W_EDGE" for c in t.get("columns", ())
            if c.get("name", "").upper() == "E_REAL"]
    env.check("the Oracle catalogue types W_EDGE.E_REAL as BINARY_FLOAT, as its DDL does",
              bool(real) and real[0].get("data_type") == "BINARY_FLOAT", real)
    entry = tsql_convert.lookup("float", "real", "oracle", "write", "assign")
    env.check("a float into a real column on Oracle is not a native assign entry",
              entry is None or entry.syntax != "assign" or entry.recipe != tsql_convert.RECIPE_NATIVE, entry)
    from tsql_translator import tsql_edges
    from sqlglot import exp
    original = tsql_edges.HANDLERS[exp.Case]
    try:
        tsql_edges.HANDLERS[exp.Case] = lambda node, ledger, rc: None
        result = env.translate("SELECT CASE WHEN id = 1 THEN s_dec ELSE s_vc END AS v FROM w_matrix", "postgres")
        env.check("control: without the CASE edges of the edge pass (the owner of the CASE result) the "
                  "CASE text result has no recipe", result.ok and "'x' ||" not in result.sql,
                  result.refusal or result.sql)
    finally:
        tsql_edges.HANDLERS[exp.Case] = original
    original = tsql_expr.uuid_text_value
    try:
        tsql_expr.uuid_text_value = lambda text: (text.rstrip(" ").strip("{}") if tsql_expr.UUID_TEXT.match(
            text.rstrip(" ")) else None)
        result = env.translate("SELECT TRY_CAST('0E984725-C51C-4BF4-9960-E1C80E27ABA0wrong' AS uniqueidentifier) AS v",
                               "postgres")
        env.check("control: with the base grammar the TRY_CAST of a guid with a suffix is NULL",
                  result.ok and "NULL" in result.sql, result.refusal or result.sql)
    finally:
        tsql_expr.uuid_text_value = original


def x14_routing(env):
    """X14 converts a text operand through the conversion owner
    (``_owner_number``), and ``to_number`` is left only for a blank or an unknown type (``_text_number``)."""
    env.check("X14 converts through the conversion owner (_owner_number), and to_number is left only for a blank or "
              "an unknown type (_text_number)", "_owner_number" in env.source("tsql_expr.py") and not any(
                  isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "to_number"
                  for n in ast.walk(env.function("tsql_expr.py", "x14_text_number"))))


FINISH_FORMS = [
    ("a multi-row VALUES list of literals into money gets the conversion CAST (no internal refusal)", "write",
     "INSERT INTO w_matrix (id, t_mon) VALUES (9, 3000000000), (10, 30)", "both", "AS DECIMAL(19, 4)"),
    ("a time variable into a datetime column translates (L01 takes no typed time literal)", "write",
     "DECLARE @v time = '13:45:10'; INSERT INTO w_matrix (id, t_dtm) VALUES (9, @v)", "both", None),
    ("ROUND with a negative length translates on PostgreSQL (the CAST hook reads no text argument)", "read",
     "SELECT ROUND(n, -1) AS d, ROUND(15, -1) AS a FROM fs", "postgres", None),
    ("-2147483648 is an int: CAST to varchar(5) is the int text form ('*')", "read",
     "SELECT CAST(-2147483648 AS varchar(5)) AS v", "both", "'*'"),
    ("a uniqueidentifier text with a suffix converts (SQL Server reads the GUID at the start)", "read",
     "SELECT CAST('6F9619FF-8B86-D011-B42D-00C04FC964FF xyz' AS uniqueidentifier) AS u", "both",
     "'6F9619FF-8B86-D011-B42D-00C04FC964FF'"),
    ("a text of the datetimeoffset form reads its local part into date and time (SQL Server: 2024-02-29, 13:45:10)",
     "read", "SELECT TRY_CAST('2024-02-29 13:45:10 +08:00' AS date) AS v, CAST('2024-02-29 13:45:10 +08:00' AS "
     "time(3)) AS w", "both", "'2024-02-29'"),
    ("a text column of the datetimeoffset form is read by its local part at run time (D17)", "read",
     "SELECT TRY_CAST(s_vc AS time(3)) AS v FROM w_matrix", "both", "[+-]((0?[0-9]|1[0-3]):[0-5][0-9]|14:00) *$"),
    ("the text '-2147483648' stays a text (TRY_PARSE reads it)", "read",
     "SELECT TRY_PARSE('-2147483648' AS int) AS v", "both", None),
    ("a text of a MERGE source into float: the error branch waits for the run time on PostgreSQL", "write",
     "MERGE INTO w_matrix AS t USING (VALUES (1, '17')) AS s (id, v) ON t.id = s.id WHEN MATCHED THEN UPDATE SET "
     "t_flt = s.v;", "postgres", "+ 10 + 0 * PG_BACKEND_PID() AS DECIMAL(1, 0))"),
    ("a char(10) value into varchar(5) keeps the SQL Server assignment on Oracle (the blanks over 5 go)", "write",
     "INSERT INTO w_bag (t_vc5) SELECT CAST('abc' AS char(8))", "oracle", "), 6)) IS NULL THEN SUBSTR("),
    ("a char branch of an nvarchar union gets the cast to the union type on Oracle", "write",
     "INSERT INTO w_bag (t_nvc40) SELECT CAST('a' AS char(5)) UNION ALL SELECT CAST('b' AS nvarchar(10))", "oracle",
     "CAST(CAST('a' AS CHAR(5 CHAR)) AS VARCHAR2(10 CHAR))"),
]
FINISH_REFUSED = [
    ("CAST of a time value to date is refused (Msg 529) on both targets", "SELECT CAST(CAST('13:45:10.123' AS "
     "time(3)) AS date) AS v", "Msg 529"),
    ("NULL - a text that SQL Server converts and rejects is refused (both targets fold the NULL)",
     "DECLARE @v bigint = NULL; SET @v -= '2024-02-29'; SELECT @v AS v FROM orders", "folds the NULL"),
]
FINISH_REFUSED_ORACLE = [
    ("a CTE that reads the table of its own name is refused on Oracle (ORA-32039)", "write",
     "WITH m_source AS (SELECT id, qty * 1.5 AS qty FROM dbo.m_source) MERGE m_target AS t USING m_source AS s ON "
     "t.id = s.id WHEN MATCHED THEN UPDATE SET t.qty = s.qty;", "of its own name"),
]


def finish_fixes(env):
    """The fixes that no group check covers: three internal refusals of the merged head
    (multi-row VALUES literals into money, a time variable on Oracle, the PostgreSQL CAST hook), the V01 range guard
    without a second X05 guard, a target function of V01 for GB-7, the int type of -2147483648, a text with an
    offset, the Msg 529 of a time value on Oracle, and the volatile rows of the read-CAST matrix."""
    for label, mode, text, targets, needle in FINISH_FORMS:
        for target in env.targets if targets == "both" else (targets,):
            result = env.translate(text, target, mode=mode, category="funcs" if "FROM fs" in text else "dml")
            want = needle if needle is None or target == "postgres" or "PG_BACKEND_PID" in needle else \
                needle.replace("DECIMAL", "NUMBER")
            env.check("%s on %s" % (label, target), result.ok and (want is None or want in " ".join(result.sql.split())),
                      result.refusal or result.sql)
    for label, text, needle in FINISH_REFUSED:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s on %s" % (label, target), _refused(result) and needle in result.refusal.message,
                      result.refusal or result.sql)
    for label, mode, text, needle in FINISH_REFUSED_ORACLE:
        result = env.translate(text, "oracle", mode=mode)
        env.check(label, _refused(result) and needle in result.refusal.message, result.refusal or result.sql)
        result = env.translate(text, "postgres", mode=mode)
        env.check(label.replace("is refused on Oracle", "translates on PostgreSQL"), result.ok,
                  result.refusal or result.sql)
    text = ("DECLARE @v0 int = (SELECT SUM(qty) FROM order_lines WHERE order_id = 1006); DECLARE @v1 int = @v0 / 2.0; "
            "SELECT @v1 AS v FROM orders WHERE order_id = 1001")
    result = env.translate(text, "oracle", category="query")
    env.check("oracle: the in-range CAST of a V01 int guard gets no second range guard (no CASE in its THEN)",
              result.ok and "TRUNC(v01_g2.v01_x) BETWEEN" in result.sql and not re.search(
                  r"BETWEEN -2147483648 AND 2147483647\s+THEN CASE", result.sql), result.refusal or result.sql)
    text = "DECLARE @v CHAR(4) = (SELECT sku FROM products WHERE product_id = 1); SELECT @v AS v FROM orders"
    for target in env.targets:
        result = env.translate(text, target, category="select")
        env.check("GB-7: the SUBSTR that V01 writes for a char variable is no unknown function on %s" % target,
                  result.ok, result.refusal or result.sql)
    import importlib.util
    path = env.tool_dir / "tools" / "tsql_read_cast_matrix.py"
    spec = importlib.util.spec_from_file_location("tsql_read_cast_matrix_gg", str(path))
    matrix = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(matrix)
    texts = {key: matrix.shape_text("volatile", key, "v1", matrix.converter("cast", "int"))
             for key in ("si", "bi", "int")}
    vol2 = {key: matrix.EDGE_ID.get((key, matrix.VOLATILE_PARTNER)) for key in ("si", "bi")}
    env.check("read-CAST volatile cells of smallint and bigint pick v1 or vol2 (42), not v2 (300, 3000000000)",
              all(vol2[k] and "%d)" % vol2[k] in texts[k] and "%d)" % matrix.EDGE_ID[(k, "v2")] not in texts[k]
                  for k in vol2) and "%d)" % matrix.EDGE_ID[("int", "v2")] in texts["int"], texts)
    env.check("read-CAST: the row vol2 is no edge value of its own (no cell)",
              matrix.VOLATILE_PARTNER not in matrix.edges("si") + matrix.edges("bi"),
              matrix.edges("si") + matrix.edges("bi"))


CHECKS = [once_where_copied, deep_set_chains, write_owner_marks, money_text_range, sequence_forms, union_casts,
          function_rules, char_text_forms, untyped_conversions, sequence_places, confirmed_defects, x14_routing,
          finish_fixes]
