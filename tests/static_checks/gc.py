"""Static checks of group GC (set-operation edges) of.

Its lever is ``edge_owner_check``: no union typing of the group walks the flat branch list, ``setop_edges`` and
``set_operation_types`` are not recursive, and O03 decides at the conversion point. The other checks translate fixed
inputs in-process (no engine, no database) and prove the items of the group:

* ``edge_grouping``: ``setop_edges`` gives the tree as SQL Server evaluates it (parentheses, INTERSECT before UNION
  and EXCEPT, then from left to right), with the leaves from left to right.
* ``deep_edges``: a chain of 1,000 branches is typed and checked with no recursion.
* ``q1_nested_edges``: a nested set operation whose edges SQL Server converts apart is refused on both targets, in
  reads and writes, before the conversion point casts its leaves; a flat chain of UNION and exact nested chains
  still translate.
* ``q2_sequence_unions``: NEXT VALUE FOR in a set operation or in the VALUES rows of a derived table is refused, and
  so is a multi-row VALUES column whose union type depends on the declared type of the sequence; a sequence in its
  own VALUES column and a CAST of it still translate.
* ``v2_derived_dates``: the text of a derived, CTE or VALUES column of a date or time union keeps the fraction
  digits of the union type on both targets.
* ``v9_pg_packing``: a PostgreSQL INSERT whose source merges or orders its rows by a jsonb value packs only the wb_
column
  of the boundary, and the case-insensitive rules work on the text inside it; without the boundary O03 refuses.
"""

FLAT_LISTERS = ("_branches", "_source_rows", "_select_branches", "_flatten_set_chain", "_union_all_branches",
                "_branch_selects")


def _calls(function):
    import ast
    names = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Call):
            target = node.func
            if isinstance(target, ast.Name):
                names.add(target.id)
            elif isinstance(target, ast.Attribute):
                names.add(target.attr)
    return names


def edge_owner_check(env):
    found = {}
    for name in ("setop_edges", "_setop_group", "setop_leaves", "set_operation_types", "_type_inner_edges",
                 "_setop_problem", "check_set_operation", "sequence_union_problem", "x29_union_types", "_union_rows",
                 "_write_boundary", "_values_sequence_check", "derived_column_type", "_derived_output_type",
                 "x10_derived_types", "union_lossy", "_union_cast_needed", "_packed"):
        function = env.function("tsql_expr.py", name)
        env.check("tsql_expr.%s is a function of tsql_expr.py" % name, function is not None)
        if function is not None:
            found[name] = (function, _calls(function))
    walkers = ("setop_edges", "_setop_group", "setop_leaves", "set_operation_types", "_type_inner_edges",
               "_setop_problem")
    recursive = [n for n in walkers if n in found and n in found[n][1]]
    env.check("the set-operation walkers (%s) do not call themselves (an explicit stack, no recursion)"
              % ", ".join(walkers), not recursive, recursive)
    typing = ("setop_edges", "_setop_group", "setop_leaves", "set_operation_types", "_type_inner_edges",
              "_setop_problem", "x29_union_types", "_union_rows", "_write_boundary", "derived_column_type",
              "_derived_output_type")
    flat = sorted((n, c) for n in typing if n in found for c in found[n][1] if c in FLAT_LISTERS)
    env.check("no union typing function of group GC walks a flat branch list (%s)" % ", ".join(FLAT_LISTERS),
              not flat, flat)
    direct = sorted(n for n in ("x29_union_types", "_union_rows", "_write_boundary", "_derived_output_type")
                    if n in found and "_precedence_type" in found[n][1])
    env.check("X29, the C1 boundary and the derived column types take the union type from set_operation_types "
              "(they do not call _precedence_type over the leaves themselves)", not direct, direct)
    owners = [n for n in ("_union_rows", "_write_boundary", "_derived_output_type")
              if n in found and "set_operation_types" not in found[n][1]]
    env.check("_union_rows (X29), _write_boundary (the conversion point) and _derived_output_type call "
              "set_operation_types", not owners, owners)
    checked = [n for n in ("x29_union_types", "_write_boundary") if n in found and "check_set_operation"
               not in found[n][1]]
    env.check("X29 and the conversion point run check_set_operation (Q1, Q2) on each set-operation tree",
              not checked, checked)
    env.check("derived_column_type types a derived source through _derived_output_type",
              "derived_column_type" in found and "_derived_output_type" in found["derived_column_type"][1])
    import ast
    packed = found.get("_packed")
    reads_jsonb = packed is not None and any(isinstance(n, ast.Constant) and n.value == "jsonb_kind"
                                             for n in ast.walk(packed[0]))
    env.check("the conversion point decides O03: _write_boundary calls _packed, which reads the jsonb kind of the "
              "column", reads_jsonb and "_write_boundary" in found and "_packed" in found["_write_boundary"][1])
    o03 = env.function("tsql_odoo.py", "o03_insert")
    env.check("tsql_odoo.o03_insert refuses a jsonb value inside a merging or ordered source (_packed_inside)",
              o03 is not None and "_packed_inside" in _calls(o03))


def _shape(edges):
    from sqlglot import exp
    return [(e.operator, e.parent, [c.sql(dialect="tsql") if isinstance(c, exp.Select) else type(c).__name__
                                    for c in e.children]) for e in edges]


def edge_grouping(env):
    import sqlglot

    from tsql_translator import tsql_dialects
    from tsql_translator import tsql_expr

    def edges(text):
        query = sqlglot.parse_one(text, read=tsql_dialects.TsqlX)
        records = tsql_expr.setop_edges(query)
        return records, [leaf.sql(dialect="tsql") for leaf, _ in tsql_expr.setop_leaves(records, query)]
    forms = [("SELECT 1 UNION ALL SELECT 2 INTERSECT SELECT 3",
              [("UNION ALL", None, ["SELECT 1", "Intersect"]), ("INTERSECT", 0, ["SELECT 2", "SELECT 3"])]),
             ("SELECT 1 INTERSECT SELECT 2 UNION SELECT 3",
              [("UNION", None, ["Intersect", "SELECT 3"]), ("INTERSECT", 0, ["SELECT 1", "SELECT 2"])]),
             ("SELECT 1 UNION SELECT 2 INTERSECT SELECT 3 EXCEPT SELECT 4 INTERSECT SELECT 5",
              [("EXCEPT", None, ["Union", "Intersect"]), ("UNION", 0, ["SELECT 1", "Intersect"]),
               ("INTERSECT", 1, ["SELECT 2", "SELECT 3"]), ("INTERSECT", 0, ["SELECT 4", "SELECT 5"])]),
             ("(SELECT 1 UNION ALL SELECT 2) INTERSECT SELECT 3",
              [("INTERSECT", None, ["Union", "SELECT 3"]), ("UNION ALL", 0, ["SELECT 1", "SELECT 2"])]),
             ("SELECT 1 UNION SELECT 2 UNION ALL SELECT 3",
              [("UNION ALL", None, ["Union", "SELECT 3"]), ("UNION", 0, ["SELECT 1", "SELECT 2"])])]
    for text, want in forms:
        records, leaves = edges(text)
        found = _shape(records)
        env.check("setop_edges groups %s as SQL Server evaluates it" % text, found == want, found)
        env.check("setop_leaves of %s are the SELECTs from left to right" % text,
                  leaves == ["SELECT %d" % i for i in range(1, len(leaves) + 1)], leaves)
        index_of = {id(r.node): i for i, r in enumerate(records)}
        linked = all(index_of.get(id(c)) is None or records[index_of[id(c)]].parent == i
                     for i, r in enumerate(records) for c in r.children)
        env.check("each set-operation child of %s is the node of a record whose parent is that record" % text,
                  linked)


def deep_edges(env):
    import sys

    from sqlglot import exp

    from tsql_translator import tsql_expr

    def chain(mixed):
        query = exp.Select(expressions=[exp.Literal.number(0)])
        for index in range(1, 1000):
            query = exp.Union(this=query, expression=exp.Select(expressions=[exp.Literal.number(index)]),
                              distinct=bool(mixed and index % 2 == 0))
        return query
    for mixed in (False, True):
        query = chain(mixed)
        depth, frame = 0, sys._getframe()
        while frame is not None:
            depth, frame = depth + 1, frame.f_back
        limit = sys.getrecursionlimit()
        try:
            sys.setrecursionlimit(depth + 100)
            try:
                typed = tsql_expr.set_operation_types(query)
                problem = tsql_expr._setop_problem(typed)
                found = [len(typed.edges), len(typed.leaves), typed.types[0].sql(dialect="tsql"), problem]
            except RecursionError as exc:
                found = repr(exc)
        finally:
            sys.setrecursionlimit(limit)
        env.check("set_operation_types and the edge check of a %s chain of 1,000 branches need no recursion (999 "
                  "records, 1,000 leaves, INT, no problem)" % ("mixed UNION / UNION ALL" if mixed else "UNION ALL"),
                  found == [999, 1000, "INTEGER", None], found)


Q1_REFUSED = [
    ("write", "INSERT INTO w_bag(t_dec) SELECT CAST(0 AS decimal(38,0)) UNION ALL (SELECT CAST(1.11 AS decimal(38,2)) "
              "UNION SELECT CAST(1.2 AS decimal(38,1)))"),
    ("write", "INSERT INTO w_bag(t_vc40) SELECT CAST(0 AS decimal(38,0)) UNION ALL (SELECT CAST(1.11 AS "
              "decimal(38,2)) UNION SELECT CAST(1.2 AS decimal(38,1)))"),
    ("write", "INSERT INTO w_bag(t_int) SELECT CAST(0 AS decimal(38,0)) UNION ALL (SELECT CAST(1.11 AS decimal(12,2)) "
              "UNION SELECT CAST(1.12 AS decimal(12,2)))"),
    ("write", "INSERT INTO w_bag(t_int) SELECT '1' UNION SELECT '01' UNION ALL SELECT 2"),
    ("write", "INSERT INTO w_bag(t_dec) SELECT CAST(0 AS decimal(38,0)) UNION ALL (SELECT CAST(1.45 AS decimal(38,2)) "
              "UNION ALL SELECT CAST(1.2 AS decimal(38,1)))"),
    ("write", "MERGE m_target AS t USING (SELECT 1 AS id, CAST(0 AS decimal(38,0)) AS q UNION ALL (SELECT 2, "
              "CAST(1.11 AS decimal(38,2)) UNION SELECT 3, CAST(1.2 AS decimal(38,1)))) AS s ON t.id = s.id WHEN "
              "MATCHED THEN UPDATE SET t.qty = s.q;"),
    ("read", "SELECT CAST(0 AS decimal(38,0)) UNION ALL (SELECT CAST(1.11 AS decimal(38,2)) UNION SELECT CAST(1.2 AS "
             "decimal(38,1)))"),
    ("read", "SELECT CAST(1.11 AS decimal(38,2)) UNION SELECT CAST(1.12 AS decimal(38,2)) UNION ALL SELECT CAST(5 AS "
             "decimal(38,0))"),
    ("read", "SELECT CAST(1.11 AS decimal(38,2)) AS a EXCEPT SELECT CAST(1.12 AS decimal(38,2)) UNION ALL SELECT "
             "CAST(0 AS decimal(38,0))"),
    ("read", "(SELECT CAST(1.11 AS decimal(38,2)) AS a INTERSECT SELECT CAST(1.12 AS decimal(38,2))) UNION ALL SELECT "
             "CAST(0 AS decimal(38,0))"),
    ("read", "SELECT x FROM (SELECT CAST(0 AS decimal(38,0)) AS x UNION ALL (SELECT CAST(1.11 AS decimal(38,2)) UNION "
             "SELECT CAST(1.2 AS decimal(38,1)))) d"),
]
Q1_TRANSLATED = [
    ("write", "INSERT INTO w_bag(t_int) SELECT CAST(1.11 AS decimal(38,2)) UNION SELECT CAST(1.12 AS decimal(38,2)) "
              "UNION SELECT CAST(5 AS decimal(38,0))"),
    ("write", "INSERT INTO w_bag(t_vc40) SELECT s_int FROM w_matrix UNION SELECT s_int FROM w_matrix UNION ALL SELECT "
              "s_dec FROM w_matrix"),
    ("write", "INSERT INTO w_bag(t_dec) SELECT 1.5 UNION ALL SELECT 2 UNION ALL SELECT 3"),
    ("read", "SELECT CAST(1.11 AS decimal(38,2)) UNION SELECT CAST(1.12 AS decimal(38,2)) UNION SELECT CAST(5 AS "
             "decimal(38,0))"),
    ("read", "SELECT s_vc FROM w_matrix UNION SELECT s_vc FROM w_matrix UNION ALL SELECT t_vc40 FROM w_matrix"),
    ("read", "SELECT CAST(1.11 AS decimal(38,2)) UNION ALL SELECT CAST(1.11 AS decimal(38,2)) INTERSECT SELECT CAST(1 "
             "AS decimal(38,0))"),
]


def _refused(result, text):
    return not result.ok and result.refusal is not None and result.refusal.id == "R25" and \
        text in (result.refusal.message or "")


def q1_nested_edges(env):
    for target in env.targets:
        for mode, text in Q1_REFUSED:
            result = env.translate(text, target, mode=mode)
            env.check("%s %s: Q1 refuses %s" % (target, mode, text[:90]),
                      _refused(result, "set operation inside another one"),
                      result.refusal and result.refusal.message or result.sql)
        for mode, text in Q1_TRANSLATED:
            result = env.translate(text, target, mode=mode)
            env.check("%s %s: Q1 keeps %s" % (target, mode, text[:90]), result.ok,
                      result.refusal and result.refusal.message)
    result = env.translate("SELECT CAST(1.5 AS money) AS m UNION SELECT CAST(1 AS decimal(38,0))", "postgres")
    cast = "CAST(CAST(1.5 AS DECIMAL(19, 4)) AS DECIMAL(38, 0))"
    env.check("a money value in a decimal union gets the cast to the union type (union_lossy: 1.5 is 2 in "
              "decimal(38,0))", result.ok and cast in (result.sql or ""), result.sql)


def q2_sequence_unions(env):
    import sqlglot
    from sqlglot import exp

    from tsql_translator import tsql_dialects
    from tsql_translator import tsql_expr
    node = sqlglot.parse_one("SELECT NEXT VALUE FOR s", read=tsql_dialects.TsqlX).find(exp.NextValueFor)
    dtype = tsql_expr._write_function_type(node)
    env.check("_write_function_type types NEXT VALUE FOR as bigint and marks it assumed (tsql_seq_assumed)",
              dtype is not None and dtype.sql(dialect="tsql") == "BIGINT" and node.meta.get("tsql_seq_assumed"))
    refused = [("write", "INSERT INTO w_bag(t_dec) VALUES (CAST(0.12345678901234567895 AS decimal(38,20))), "
                         "(NEXT VALUE FOR seq_dml)", "the catalogue does not hold"),
               ("write", "INSERT INTO w_bag(t_vc40) VALUES (12.34), (NEXT VALUE FOR seq_dml)",
                "the catalogue does not hold"),
               ("write", "INSERT INTO w_bag(t_vc40) VALUES (CAST(1.5 AS money)), (NEXT VALUE FOR seq_dml)",
                "the catalogue does not hold"),
               ("write", "INSERT INTO w_bag(t_int) SELECT NEXT VALUE FOR seq_dml UNION ALL SELECT 1", "Msg 11721"),
               ("read", "SELECT NEXT VALUE FOR seq_dml UNION ALL SELECT 1", "Msg 11721"),
               ("read", "SELECT v FROM (VALUES (1), (NEXT VALUE FOR seq_dml)) AS d(v)", "Msg 11719")]
    kept = [("INSERT INTO w_bag (t_bi, t_vc5) VALUES (NEXT VALUE FOR seq_dml, 12.50), (NEXT VALUE FOR seq_dml, 1)",
             env.targets),
            ("INSERT INTO m_target (id, val, qty) VALUES (NEXT VALUE FOR seq_dml, 'x', 1), (NEXT VALUE FOR seq_dml, "
             "'y', 2)", env.targets),
            ("INSERT INTO m_target (id, val, qty) SELECT NEXT VALUE FOR seq_dml, code, customer_id FROM customers",
             env.targets),
            ("INSERT INTO w_bag(t_int) VALUES (1), (NEXT VALUE FOR seq_dml)", ("postgres",)),
            ("INSERT INTO w_bag(t_dec) VALUES (CAST(NEXT VALUE FOR seq_dml AS int)), (CAST(0.5 AS decimal(38,20)))",
             ("postgres",))]
    for target in env.targets:
        for mode, text, detail in refused:
            result = env.translate(text, target, mode=mode)
            env.check("%s %s: Q2 refuses %s" % (target, mode, text[:90]), _refused(result, detail),
                      result.refusal and result.refusal.message or result.sql)
    for text, targets in kept:
        for target in targets:
            result = env.translate(text, target, mode="write")
            env.check("%s write: Q2 keeps %s" % (target, text[:90]), result.ok,
                      result.refusal and result.refusal.message)


V2_FORMS = [
    "SELECT CAST(v AS varchar(40)) AS t FROM (SELECT created_at AS v FROM customers WHERE customer_id = 1 UNION ALL "
    "SELECT CAST(created_at AS datetime2(1)) FROM customers WHERE customer_id = 1) d",
    "SELECT CAST(v AS varchar(40)) AS t FROM (VALUES (CAST('2024-01-02 13:05:10' AS datetime)), (CAST('2024-01-02 "
    "13:05:10' AS datetime2(0)))) x(v)",
    "WITH c AS (SELECT created_at AS v FROM customers WHERE customer_id = 1 UNION ALL SELECT CAST(created_at AS "
    "datetime2(0)) FROM customers WHERE customer_id = 1) SELECT CAST(v AS varchar(40)) AS t FROM c",
    "SELECT COUNT(*) AS n FROM (SELECT created_at AS v FROM customers WHERE customer_id = 1 UNION ALL SELECT "
    "CAST(created_at AS datetime2(0)) FROM customers WHERE customer_id = 1) d WHERE CAST(v AS varchar(40)) LIKE "
    "'%.000'",
]
V2_TIME = ("SELECT CAST(v AS varchar(40)) AS t FROM (SELECT CAST('13:45:10' AS time(0)) AS v UNION ALL SELECT "
           "CAST('13:45:10.123' AS time(3))) d")


def v2_derived_dates(env):
    marks = {"postgres": "HH24:MI:SS.MS", "oracle": "HH24:MI:SS.FF3"}
    for target in env.targets:
        for text in V2_FORMS:
            result = env.translate(text, target, category="query")
            env.check("%s: the text of the datetime UNION datetime2(0..2) column keeps 3 digits: %s"
                      % (target, text[:80]), result.ok and marks[target] in (result.sql or ""), result.sql)
        result = env.translate(V2_TIME, target, category="query")
        want = "HH24:MI:SS.MS" if target == "postgres" else "RPAD(NVL(SUBSTR(v, 10), '0'), 3, '0')"
        env.check("%s: the text of the time(0) UNION ALL time(3) column has 3 digits" % target,
                  result.ok and want in (result.sql or ""), result.sql)


V9_FORMS = [
    "INSERT INTO res_country (id, code, name) SELECT TOP 1 900, 'ZZ', name FROM res_country ORDER BY name",
    "INSERT INTO res_country (code, name) SELECT DISTINCT code, name FROM res_country",
    "INSERT INTO res_country (code, name) SELECT code, name FROM res_country UNION SELECT 'ZZ', 'Zed'",
    "INSERT INTO res_country (id, code, name) SELECT 900, 'ZZ', name FROM res_country ORDER BY name",
]


def v9_pg_packing(env):
    from tsql_translator import tsql_expr
    schema = env.schema("schemas", "postgres", name="pg_subset")
    for text in V9_FORMS:
        result = env.translate(text, "postgres", mode="write", schema=schema)
        sql = (result.sql or "").upper().replace("\n", " ")
        inner = sql[sql.find(" FROM ("):] if " FROM (" in sql else ""
        env.check("PG: the jsonb packing is on the wb_ column of the completed source, and the inner source "
                  "compares the case-insensitive text: %s" % text[:90],
                  result.ok and "JSONB_BUILD_OBJECT('EN_US', CAST(WB_.W" in sql and "JSONB_BUILD_OBJECT" not in inner
                  and ("UPPER(RTRIM(" in inner or 'COLLATE "UND-X-ICU"' in sql),
                  result.refusal and result.refusal.message or result.sql)
    packed = tsql_expr._packed
    try:
        tsql_expr._packed = lambda column, rc: False
        result = env.translate(V9_FORMS[1], "postgres", mode="write", schema=schema)
    finally:
        tsql_expr._packed = packed
    env.check("PG: without the boundary decision of the conversion point, O03 refuses a jsonb value inside a "
              "DISTINCT source (R25 internal)", _refused(result, "is packed inside a source"),
              result.refusal and result.refusal.message or result.sql)


CHECKS = [edge_owner_check, edge_grouping, deep_edges, q1_nested_edges, q2_sequence_unions, v2_derived_dates,
          v9_pg_packing]
