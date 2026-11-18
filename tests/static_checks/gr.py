"""Static checks of group GR of (binding and lineage): one binding resolver with lineage
(``tsql_binding``: a binding for every column reference, in reads too), ``derived_column_type``, the unknown check
and the volatile lineage over the bindings, the types of a lateral VALUES and of STRING_SPLIT, the coverage lineage
through the Q05 wrapper.

* ``binding_module``: ``tsql_binding`` imports only SQLGlot and dataclasses (a leaf); a copy of a column keeps its
  Binding object; a ``Relation`` compares by its node and prints its alias; the resolver on parsed statements (no
  catalogue): a lateral VALUES cell (values), STRING_SPLIT value and ordinal (function), a correlated bare name that
  no relation of the inner query holds, a member of a recursive CTE (derived,
  recursive), a bare ORDER BY name of a select-list alias, a name that two relations hold and an OPENJSON output
  (no binding), two relations of one alias in two scopes.
* ``binding_readers``: the readers ask the resolver (AST): ``derived_column_type`` types through ``_column_source``
  and ``_derived_output_type``, ``_column_source`` reads ``tsql_binding.binding_of``, ``_select_source``
  ``tsql_binding.lookup``, ``_derived_source`` ``tsql_binding.locate``, the unknown check and the volatile lineage
  ``binding_of``; ``_source_of`` and ``_query_sources`` are gone; the volatile lineage reads no alias text, and the
  name match of a column without a binding has only its fallback callers; the functions of the translator modules
  that walk the joins of a query and compare a qualifier or an alias are the known ones (``SOURCE_WALKERS``): a new
  one fails.
* ``binding_completeness``: run-time, at the edge pass (after P7 and the star expansion): every column of the
  user's text in ``FORMS`` has a binding, except a bare ORDER BY name of a select-list alias and the names that
  are no column reads (NEXT VALUE FOR, OUTPUT, MERGE ``$action``, DEFAULT).
* ``source_types``: T1, T2 and the new forms of the types group: at the edge pass the type owner (``sql_type``)
  gives the column its T-SQL type (the SQLGlot generator writes DECIMAL as NUMERIC and INT as INTEGER): a lateral
  VALUES cell, STRING_SPLIT value (the text type and length of the string, nvarchar with an nvarchar separator)
  and ordinal (bigint), also behind a ``*``, an unqualified correlated reference to an outer CTE or derived table;
  the statement is not refused as untyped; ``split_output_type`` of parsed calls.
* ``unknown_refuses``: a conversion of an OPENJSON output (no binding) is refused (R25, the type is unknown), and a
  negative control: with the lateral VALUES unbound, its conversion is refused, never the base lowering.
* ``volatile_lineage``: on Oracle the two-level, CTE-chain and write forms of V1 are refused (R25) like the
  one-level forms, a deterministic x.r of another scope with the same alias translates, names of a random output
  without a conversion translate; negative controls: without the transitive step the two-level read translates,
  and with the alias-text match the form with the same alias in another scope is refused.
* ``coverage_lineage``: R7, INSERT .. SELECT TOP .. UNION [ALL] with TOP in the first, a later or a parenthesized
  branch translates on Oracle (the final check follows the output slots of the unaliased Q05 wrapper); negative
  control: without the bare-name lineage the first-branch form is refused.
* ``derived_first_keys``: ``tsql._visible_info`` gives no catalogue key to a bare name that an inner derived table
  shows (``tsql._relations`` records the derived relations with their output names), and the candidate key to a
  bare name of the write target.
"""

import ast
import re

LEAF_IMPORTS = {"dataclasses", "sqlglot"}
READERS = {"derived_column_type": ("_column_source", "_derived_output_type"),
           "_column_source": ("binding_of",), "_select_source": ("lookup",), "_derived_source": ("locate",),
           "_unbound_column": ("binding_of",), "_random_reference": ("binding_of",), "_reads_random": ("binding_of",),
           "_volatile_refs": ("binding_of",)}
GONE = ("_source_of", "_query_sources")
LINEAGE = ("_volatile_refs", "_random_output", "_random_columns", "_random_reference", "_reads_random")
FALLBACKS = {"_names_random_column": {"_random_reference"}, "_unbound_random_keys": {"_volatile_refs"}}
TRANSLATOR = ("tsql.py", "tsql_dates.py", "tsql_dml.py", "tsql_expr.py", "tsql_literals.py", "tsql_names.py",
              "tsql_odoo.py", "tsql_query.py")
SOURCE_WALKERS = {
    ("tsql.py", "_unique_order"): "V01: the unique keys of the FROM table",
    ("tsql.py", "_v01_key_order"): "V01: the unique keys of the FROM table",
    ("tsql.py", "_unique_where"): "V01: the unique keys of the FROM table",
    ("tsql.py", "_dml_proxy"): "the proxy SELECT of an UPDATE or DELETE (P7 types it)",
    ("tsql_dml.py", "_insert_value_count"): "M rules: the rows of an INSERT source",
    ("tsql_dml.py", "_bound_inside"): "M rules: a name bound inside a write source",
    ("tsql_dml.py", "_cte_base_column"): "M07: the base column of a CTE item",
    ("tsql_dml.py", "m07_cte_target"): "M07: a write through a CTE",
    ("tsql_dml.py", "m06_update_from"): "M06: UPDATE .. FROM as MERGE",
    ("tsql_dml.py", "m10_delete_from"): "M10: DELETE .. FROM",
    ("tsql_dml.py", "_merge_actions"): "M rules: the actions of a MERGE",
    ("tsql_expr.py", "outer_null_names"): "X11: the outer-join names",
    ("tsql_expr.py", "cte_target_column"): "P7: the base column of a CTE item (tsql._column_keys calls it)",
    ("tsql_literals.py", "_untyped_column"): "L rules: a column without a type",
    ("tsql_names.py", "_select_sources"): "N08: the catalogue tables of a select",
    ("tsql_names.py", "_derived_spelling"): "the rename pass: the spelling of a derived column",
    ("tsql_odoo.py", "_packed_inside"): "O03: a jsonb value inside a write source",
    ("tsql_query.py", "q13_percentile_over"): "Q13: PERCENTILE .. OVER",
    ("tsql_query.py", "q19_unpivot"): "Q19: UNPIVOT",
    ("tsql_query.py", "_recursive_types"): "Q rules: the types of a recursive CTE",
    ("tsql_query.py", "_rebind_order"): "Q09: ORDER BY names of a pushed column list",
}
FORMS = [
    ("read", "SELECT CAST(v.x AS int) FROM w_matrix m CROSS APPLY (VALUES (m.s_dec)) v(x)"),
    ("read", "SELECT m.id, v.x FROM w_matrix m OUTER APPLY (VALUES (m.s_dec), (m.s_int)) v(x)"),
    ("read", "SELECT TRY_CAST(value AS int) FROM STRING_SPLIT('1,2.5,,3', ',')"),
    ("read", "SELECT s.value, s.ordinal FROM w_matrix m CROSS APPLY STRING_SPLIT(m.s_vc, ',', 1) s"),
    ("read", "WITH p AS (SELECT product_id, unit_price * 1.10 AS new_price FROM products) SELECT o.order_id, "
             "(SELECT CAST(new_price AS varchar(20)) FROM order_lines l WHERE l.order_id = o.order_id AND "
             "l.product_id = 1) AS np FROM orders o CROSS JOIN p WHERE p.product_id = 1"),
    ("read", "SELECT (SELECT v / 3 FROM w_key WHERE id = 9) AS x FROM (SELECT 1.0 AS v) d"),
    ("read", "SELECT d.k FROM (SELECT 1 AS k, 1.0 AS v) d WHERE EXISTS (SELECT 1 FROM w_key WHERE "
             "v / 3 = 0.333333)"),
    ("read", "WITH r AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM r WHERE n < 5) SELECT n FROM r"),
    ("read", "SELECT x.r AS rr FROM (SELECT RAND() AS r) x ORDER BY rr"),
    ("read", "SELECT o.order_id, (SELECT MAX(l.qty) FROM order_lines l WHERE l.order_id = o.order_id) "
             "FROM orders o"),
    ("read", "SELECT m.id, a.x FROM w_matrix m OUTER APPLY (SELECT m.s_int AS x) a"),
    ("read", "SELECT CAST(d.s_dec AS int) FROM (SELECT * FROM w_matrix) d"),
    ("read", "WITH d AS (SELECT RAND() * 1000 AS r), e AS (SELECT r FROM d) SELECT x.r FROM e AS x"),
    ("write", "UPDATE m SET s_vc = d.v FROM w_matrix m JOIN (SELECT 1 AS id, 'a' AS v) d ON d.id = m.id"),
    ("write", "INSERT INTO m_target (id, val) SELECT TOP 3 id, val FROM m_source UNION ALL "
              "SELECT id + 100, val FROM m_source"),
]
NEW_PRICE = FORMS[4][1]
TYPES = [
    ("T1 lateral VALUES of a decimal", "SELECT CAST(v.x AS int) FROM w_matrix m CROSS APPLY (VALUES (m.s_dec)) v(x)",
     "v.x", "NUMERIC(7, 2)"),
    ("T1 OUTER APPLY VALUES", "SELECT CAST(v.x AS int) FROM w_matrix m OUTER APPLY (VALUES (m.s_dec)) v(x)",
     "v.x", "NUMERIC(7, 2)"),
    ("T1 lateral VALUES of a datetime", "SELECT CAST(v.x AS varchar(30)) FROM w_matrix m CROSS APPLY "
     "(VALUES (m.s_dtm)) v(x) WHERE m.id = 1", "v.x", "DATETIME"),
    ("T1 lateral VALUES of a float", "SELECT CAST(v.x AS int) FROM w_matrix m CROSS APPLY (VALUES (m.s_flt)) v(x)",
     "v.x", "FLOAT"),
    ("T1 lateral VALUES of money", "SELECT CAST(v.x AS varchar(30)) FROM w_matrix m CROSS APPLY "
     "(VALUES (m.s_mon)) v(x)", "v.x", "MONEY"),
    ("T1 lateral VALUES of a uniqueidentifier", "SELECT CAST(v.x AS varchar(36)) FROM w_matrix m CROSS APPLY "
     "(VALUES (m.s_uid)) v(x)", "v.x", "UNIQUEIDENTIFIER"),
    ("T1 lateral VALUES of a bit", "SELECT CAST(v.x AS varchar(5)) FROM w_matrix m CROSS APPLY "
     "(VALUES (m.s_bit)) v(x)", "v.x", "BIT"),
    ("T1 STRING_SPLIT value", "SELECT TRY_CAST(value AS int) FROM STRING_SPLIT('1,2.5,,3', ',')", "value",
     "VARCHAR(8)"),
    ("T1 STRING_SPLIT value with an nvarchar separator", "SELECT TRY_CAST(value AS int) FROM "
     "STRING_SPLIT('1,2', N',')", "value", "NVARCHAR(3)"),
    ("T1 STRING_SPLIT ordinal", "SELECT CAST(ordinal AS varchar(5)) FROM STRING_SPLIT('a,b', ',', 1)", "ordinal",
     "BIGINT"),
    ("T1 CROSS APPLY STRING_SPLIT of a column", "SELECT TRY_CAST(s.value AS date) FROM w_matrix m CROSS APPLY "
     "STRING_SPLIT(m.s_vc, ',') s", "s.value", "VARCHAR(40)"),
    ("T1 STRING_SPLIT behind a *", "SELECT CAST(d.value AS int) FROM (SELECT * FROM STRING_SPLIT('1,2', ',')) d",
     "d.value", "VARCHAR(3)"),
    ("a bare correlated name of an outer CTE", NEW_PRICE, "new_price", "NUMERIC(16, 4)"),
    ("a bare correlated name of an outer derived table", "SELECT (SELECT CAST(v AS varchar(30)) FROM w_key "
     "WHERE id = 9) AS x FROM (SELECT 1.0 AS v) d", "v", "NUMERIC(2, 1)"),
    ("a bare correlated name of an AVG", "SELECT (SELECT CAST(a AS varchar(10)) FROM w_key WHERE id = 9) AS x "
     "FROM (SELECT AVG(qty) AS a FROM order_lines WHERE order_id = 1007) d", "a", "INTEGER"),
    ("a bare correlated name of a decimal literal", "SELECT (SELECT CAST(a AS varchar(10)) FROM w_key WHERE "
     "id = 9) AS x FROM (SELECT 1.50 AS a) d", "a", "NUMERIC(3, 2)"),
]
V1_FORMS = [
    ("read", "WITH d AS (SELECT RAND()*1000 AS r), e AS (SELECT r FROM d) SELECT CAST(x.r AS tinyint) AS v "
             "FROM e AS x"),
    ("read", "SELECT CAST(b.r AS tinyint) FROM (SELECT a.r FROM (SELECT RAND()*1000 AS r) a) b"),
    ("write", "INSERT INTO w_bag (t_ti) SELECT b.r FROM (SELECT a.r FROM (SELECT RAND()*1000 AS r) a) b"),
    ("read", "SELECT CAST(c.r AS tinyint) FROM (SELECT b.r FROM (SELECT a.r FROM (SELECT RAND()*100 AS r) a) b) c"),
]
V1_CONTROLS = [("read", "SELECT CAST(a.r AS tinyint) FROM (SELECT RAND()*1000 AS r) a")]
SAME_ALIAS_OTHER_SCOPE = "SELECT (SELECT CAST(x.r AS tinyint) FROM (SELECT 1.5 AS r) x), (SELECT x.r FROM (SELECT RAND() AS r) x)"
PLAIN_RANDOM = ["SELECT b.r FROM (SELECT a.r FROM (SELECT RAND() AS r) a) b",
                "SELECT a.r, a.r FROM (SELECT RAND() AS r) a",
                "WITH d AS (SELECT RAND() AS r) SELECT a.r, b.r FROM d a CROSS JOIN d b"]
R7_FORMS = ["INSERT INTO m_target (id, val) SELECT TOP 3 id, val FROM m_source UNION ALL SELECT id + 100, val FROM "
            "m_source",
            "INSERT INTO m_target (id, val) SELECT TOP 3 id, val FROM m_source UNION SELECT id + 100, val FROM "
            "m_source",
            "INSERT INTO m_target (id, val) SELECT id, val FROM m_source UNION ALL SELECT TOP 2 id + 100, val FROM "
            "m_source",
            "INSERT INTO m_target (id, val) (SELECT TOP 3 id, val FROM m_source ORDER BY id) UNION ALL SELECT "
            "id + 100, val FROM m_source"]


def _parse(text):
    import sqlglot

    from tsql_translator import tsql_dialects
    return sqlglot.parse_one(text, read=tsql_dialects.TsqlX)


def _column(tree, text):
    return next((c for c in tree.find_all(_exp().Column) if c.sql(dialect="tsql") == text), None)


def _exp():
    from sqlglot import exp
    return exp


def _kind(binding):
    if binding is None:
        return None
    return binding.kind if binding.kind != "outer" else "outer:" + binding.origin.kind


def _refusal(result):
    return None if result.ok else "%s %s" % (result.refusal.id, result.refusal.message[:160])


def binding_module(env):
    import copy

    from tsql_translator import tsql_binding
    tree = env.tree("tsql_binding.py")
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    env.check("tsql_binding is a leaf module (it imports only %s)" % ", ".join(sorted(LEAF_IMPORTS)),
              imported <= LEAF_IMPORTS, sorted(imported))
    exp = _exp()
    rows = [
        ("a lateral VALUES cell", "SELECT v.x FROM t m CROSS APPLY (VALUES (m.a)) v(x)", "v.x", "values", 0),
        ("STRING_SPLIT value", "SELECT value, ordinal FROM STRING_SPLIT('a,b', ',', 1)", "value", "function", 0),
        ("STRING_SPLIT ordinal", "SELECT value, ordinal FROM STRING_SPLIT('a,b', ',', 1)", "ordinal", "function", 1),
        ("an APPLY STRING_SPLIT value", "SELECT s.value FROM t m CROSS APPLY STRING_SPLIT(m.a, ',') s", "s.value",
         "function", 0),
        ("a correlated bare name of an outer derived table", "SELECT (SELECT new_price FROM (SELECT 1 AS k) i) "
         "FROM (SELECT 2 AS new_price) p", "new_price", "outer:derived", 0),
        ("a derived column list", "SELECT d.b FROM (SELECT 1, 2) d(a, b)", "d.b", "derived", 1),
        ("a CTE through its alias", "WITH c AS (SELECT 1 AS a) SELECT x.a FROM c AS x", "x.a", "derived", 0),
        ("a bare ORDER BY name of a select-list alias", "SELECT a AS b FROM (SELECT 1 AS a) d ORDER BY b", "b",
         None, None),
        ("a name that two relations hold", "SELECT x FROM (SELECT 1 AS x) a CROSS JOIN (SELECT 2 AS x) b", "x",
         None, None),
        ("an OPENJSON output", "SELECT j.value FROM OPENJSON('[1]') j", "j.value", None, None),
    ]
    for what, text, column, kind, index in rows:
        tree = _parse(text)
        node = _column(tree, column)
        binding = tsql_binding.binding_of(node, None) if node is not None else "no column"
        found = _kind(binding) if binding != "no column" else binding
        ok = found == kind and (kind is None or binding.origin.index == index)
        env.check("tsql_binding: %s binds to %s" % (what, kind or "nothing (unknown)"), ok,
                  (found, getattr(binding, "index", None)))
    tree = _parse("WITH r AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM r WHERE n < 3) SELECT n FROM r")
    inner = next(c for c in tree.find_all(exp.Column) if c.find_ancestor(exp.CTE) is not None)
    outer = next(c for c in tree.find_all(exp.Column) if c.find_ancestor(exp.CTE) is None)
    a, b = tsql_binding.binding_of(inner, None), tsql_binding.binding_of(outer, None)
    env.check("tsql_binding: the member of a recursive CTE reads the CTE (recursive), the outer query does not",
              a is not None and a.kind == "derived" and a.recursive and b is not None and not b.recursive,
              (a, b))
    tree = _parse("SELECT (SELECT x.r FROM (SELECT 1.5 AS r) x), (SELECT x.r FROM (SELECT RAND() AS r) x)")
    first, second = [c for c in tree.find_all(exp.Column) if c.table == "x"][:2]
    one, two = tsql_binding.binding_of(first, None).identity, tsql_binding.binding_of(second, None).identity
    env.check("tsql_binding: two relations of one alias in two scopes are two output identities of one text "
              "(no global alias key)", one != two and str(one[0]) == str(two[0]) == "x" and
              one == tsql_binding.binding_of(first, None).identity, (one, two))
    copied = copy.deepcopy(first)
    env.check("tsql_binding: a copy of a column keeps its Binding object (Binding.__deepcopy__)",
              copied.meta.get(tsql_binding.MEMO) is first.meta.get(tsql_binding.MEMO) is not None
              and first.copy().meta.get(tsql_binding.MEMO) is first.meta.get(tsql_binding.MEMO))


def _calls(function):
    return {n.func.id if isinstance(n.func, ast.Name) else n.func.attr for n in ast.walk(function)
            if isinstance(n, ast.Call) and isinstance(n.func, (ast.Name, ast.Attribute))}


def _attributes(function):
    return {n.attr for n in ast.walk(function) if isinstance(n, ast.Attribute)}


def _walks_sources(function):
    constants = {n.value for n in ast.walk(function) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    attributes = _attributes(function)
    return "joins" in constants and ("alias_or_name" in attributes or "alias" in constants or "table" in attributes)


def binding_readers(env):
    missing = []
    for name, wanted in READERS.items():
        function = env.function("tsql_expr.py", name)
        if function is None:
            missing.append((name, "missing"))
            continue
        calls = _calls(function)
        missing += [(name, w) for w in wanted if w not in calls]
    env.check("the readers ask the resolver: %s" % ", ".join("%s -> %s" % (n, "/".join(w)) for n, w in
                                                              READERS.items()), not missing, missing)
    present = [name for name in GONE if env.function("tsql_expr.py", name) is not None]
    env.check("tsql_expr has no second walker of derived sources (%s are gone)" % ", ".join(GONE), not present,
              present)
    reads = []
    for name in LINEAGE:
        function = env.function("tsql_expr.py", name)
        if function is None:
            reads.append((name, "missing"))
        elif _attributes(function) & {"alias_or_name", "alias", "table"}:
            reads.append((name, sorted(_attributes(function) & {"alias_or_name", "alias", "table"})))
    env.check("the volatile lineage (%s) reads no alias text: it reads bindings" % ", ".join(LINEAGE), not reads,
              reads)
    callers = {name: set() for name in FALLBACKS}
    for node in ast.walk(env.tree("tsql_expr.py")):
        if isinstance(node, ast.FunctionDef):
            for name in FALLBACKS:
                if name in _calls(node) and node.name != name:
                    callers[name].add(node.name)
    wrong = {name: sorted(found) for name, found in callers.items() if found != FALLBACKS[name]}
    env.check("the name match of a column without a binding has only its fallback callers (%s)"
              % ", ".join("%s <- %s" % (n, "/".join(sorted(c))) for n, c in FALLBACKS.items()), not wrong, wrong)
    found = set()
    for file_name in TRANSLATOR:
        for node in ast.walk(env.tree(file_name)):
            if isinstance(node, ast.FunctionDef) and _walks_sources(node):
                found.add((file_name, node.name))
    new = sorted(found - set(SOURCE_WALKERS))
    stale = sorted(set(SOURCE_WALKERS) - found)
    env.check("no new function of the translator modules walks the joins of a query and compares a qualifier "
              "(the resolver is tsql_binding; known: %d)" % len(SOURCE_WALKERS), not new, new)
    env.check("the known walkers of query sources are current", not stale, stale)


def _patched(module, name, replacement):
    original = getattr(module, name)
    setattr(module, name, replacement(original))
    return original


def binding_completeness(env):
    from tsql_translator import tsql
    from tsql_translator import tsql_binding
    from tsql_translator import tsql_expr
    exp = _exp()
    missing = []
    seen = []
    original = tsql.tsql_edges.elaborate

    def inspect(root, rc):
        seen.append(True)
        for column in root.find_all(exp.Column):
            if isinstance(column.this, exp.Star) or not column.name or tsql_expr.made(column) \
                    or column.find_ancestor(exp.NextValueFor, exp.Returning) is not None \
                    or column.name.lower() == "$action" or column.name.upper() == "DEFAULT":
                continue
            if tsql_binding.binding_of(column, rc) is not None:
                continue
            holder = column.parent.parent.parent if isinstance(column.parent, exp.Ordered) else None
            if holder is not None and tsql_binding.order_alias(column, holder, column.name.lower()):
                continue
            missing.append((rc.target, column.sql(dialect="tsql")))
        return original(root, rc)
    tsql.tsql_edges.elaborate = inspect
    count = 0
    try:
        for mode, text in FORMS:
            for target in env.targets:
                del seen[:]
                env.translate(text, target, mode)
                count += bool(seen)
    finally:
        tsql.tsql_edges.elaborate = original
    env.check("every column of the user's text has a binding at the edge pass (%d translations reached it)" % count,
              count >= len(FORMS) and not missing, missing[:8])


def _column_types(env, text, target, mode="read"):
    """{column text: T-SQL type text} that the type owner (``sql_type``) gives the columns of the user's text at the
    edge pass (after P7 and the star expansion, before the rules), and the translation."""
    from tsql_translator import tsql
    from tsql_translator import tsql_expr
    found = {}
    original = tsql.tsql_edges.elaborate

    def record(root, rc):
        for column in root.find_all(_exp().Column):
            dtype = tsql_expr.sql_type(column)
            found.setdefault(column.sql(dialect="tsql"), dtype.sql(dialect="tsql").upper() if dtype is not None
                             else None)
        return original(root, rc)
    tsql.tsql_edges.elaborate = record
    try:
        result = env.translate(text, target, mode)
    finally:
        tsql.tsql_edges.elaborate = original
    return found, result


def source_types(env):
    for what, text, column, want in TYPES:
        for target in env.targets:
            found, result = _column_types(env, text, target)
            env.check("%s on %s: the type owner types %s as %s, and the statement translates or is refused by the "
                      "conversion table (never as untyped)" % (what, target, column, want),
                      found.get(column) == want and (result.ok or "unknown here" not in result.refusal.message),
                      (found.get(column), _refusal(result)))
    from tsql_translator import tsql_expr
    exp = _exp()
    rows = [("STRING_SPLIT('1,2.5,,3', ',')", "value", "VARCHAR(8)"), ("STRING_SPLIT(N'a,b', ',')", "value",
                                                                         "NVARCHAR(3)"),
            ("STRING_SPLIT('a,b', N',', 1)", "value", "NVARCHAR(3)"), ("STRING_SPLIT('a,b', ',', 1)", "ordinal",
                                                                        "BIGINT"),
            ("STRING_SPLIT(CAST('a,b' AS varchar(max)), ',')", "value", "VARCHAR(MAX)"),
            ("STRING_SPLIT(12, ',')", "value", None)]
    for call_text, name, want in rows:
        call = _parse("SELECT %s" % call_text).expressions[0]
        call = call if isinstance(call, exp.Anonymous) else call.find(exp.Anonymous)
        dtype = tsql_expr.split_output_type(call, (), name)
        found = dtype.sql(dialect="tsql").upper() if dtype is not None else None
        env.check("split_output_type of %s: %s is %s" % (call_text, name, want or "unknown"), found == want, found)


def unknown_refuses(env):
    from tsql_translator import tsql_binding
    text = "SELECT CAST(j.value AS int) FROM OPENJSON('[1,2]') j"
    for target in env.targets:
        result = env.translate(text, target)
        env.check("%s: a conversion of an OPENJSON output (no binding) is refused, the type is unknown (%s)"
                  % (target, text), not result.ok and result.refusal.id == "R25"
                  and "unknown" in result.refusal.message, _refusal(result) or result.sql)
    control = "SELECT CAST(v.x AS int) FROM w_matrix m CROSS APPLY (VALUES (m.s_dec)) v(x)"

    def unbound(original):
        def describe(relation, rc):
            found = original(relation, rc)
            return ("unknown",) + found[1:] if found[0] == "values" else found
        return describe
    for target in env.targets:
        result = env.translate(control, target)
        env.check("%s: the conversion of a lateral VALUES cell translates (%s)" % (target, control), result.ok,
                  _refusal(result))
        original = _patched(tsql_binding, "describe", unbound)
        try:
            result = env.translate(control, target)
        finally:
            tsql_binding.describe = original
        env.check("%s: negative control: with the lateral VALUES unbound, its conversion is refused (R25), never "
                  "the base lowering" % target, not result.ok and result.refusal.id == "R25",
                  _refusal(result) or result.sql)


def volatile_lineage(env):
    from tsql_translator import tsql_expr
    for mode, text in V1_FORMS + V1_CONTROLS:
        result = env.translate(text, "oracle", mode)
        env.check("oracle: a random value read through derived tables or CTEs at any depth and converted with "
                  "copies is refused (V1: %s)" % text, not result.ok and result.refusal.id == "R25",
                  _refusal(result) or result.sql)
    result = env.translate(SAME_ALIAS_OTHER_SCOPE, "oracle")
    env.check("oracle: a deterministic x.r of one scope is not the random x.r of another scope (%s)"
              % SAME_ALIAS_OTHER_SCOPE, result.ok and result.sql.count("DBMS_RANDOM.VALUE") == 1, _refusal(result))
    for text in PLAIN_RANDOM:
        result = env.translate(text, "oracle")
        env.check("oracle: names of a random output without a conversion translate (%s)" % text, result.ok,
                  _refusal(result))
    original = _patched(tsql_expr, "_reads_random", lambda original: lambda column, rc, memo: False)
    try:
        result = env.translate(V1_FORMS[1][1], "oracle")
    finally:
        tsql_expr._reads_random = original
    env.check("negative control: without the transitive step of _random_output the two-level read translates",
              result.ok, _refusal(result))
    original = _patched(tsql_expr, "_random_reference",
                        lambda original: lambda column, keys, rc: tsql_expr._names_random_column(column, keys))
    try:
        result = env.translate(SAME_ALIAS_OTHER_SCOPE, "oracle")
    finally:
        tsql_expr._random_reference = original
    env.check("negative control: with the alias-text match the form with the same alias in another scope is refused", not result.ok,
              result.sql)


def coverage_lineage(env):
    from tsql_translator import tsql_expr
    for text in R7_FORMS:
        result = env.translate(text, "oracle", "write")
        env.check("oracle: R7, the final check follows the output slots of the unaliased Q05 wrapper (%s)" % text,
                  result.ok and "FETCH FIRST" in result.sql.upper(), _refusal(result))
    original = _patched(tsql_expr, "_derived_source",
                        lambda original: lambda column, root: original(column, root) if column.table else None)
    try:
        result = env.translate(R7_FORMS[0], "oracle", "write")
    finally:
        tsql_expr._derived_source = original
    env.check("negative control: without the bare-name lineage the first-branch TOP form is refused (R25)",
              not result.ok and result.refusal.id == "R25" and re.search(r"(?i)insert value", result.refusal.message)
              is not None, _refusal(result) or result.sql)


def derived_first_keys(env):
    from tsql_translator import tsql
    from tsql_translator import tsql_base
    exp = _exp()
    rc = tsql_base.RuleContext("postgres", "write", tsql.Options(), env.schema("dml", "postgres"))
    target = rc.schema.table(None, None, "w_matrix")
    for text, column, want in (
            ("UPDATE w_matrix SET s_vc = (SELECT s_int FROM (SELECT 1.5 AS s_int) d) WHERE id = 1", "s_int", None),
            ("UPDATE w_matrix SET s_vc = (SELECT s_int FROM (SELECT 1.5 AS k) d) WHERE id = 1", "s_int", "w_matrix"),
            ("UPDATE w_matrix SET s_vc = 'a' WHERE s_int = 1", "s_int", "w_matrix")):
        copy = _parse(text)
        relations = tsql._relations(copy, rc, tsql._cte_names(copy))
        node = next(c for c in copy.find_all(exp.Column) if c.name == column and c.find_ancestor(exp.Subquery,
                                                                                                    exp.Where))
        info = tsql._visible_info(node, copy, relations, target, copy, target)
        found = info.key[-1] if info is not None else None
        env.check("tsql._visible_info of the bare %s in %s: %s" % (column, text, want or "no key (a derived column)"),
                  found == want, found)


CHECKS = [binding_module, binding_readers, binding_completeness, source_types, unknown_refuses, volatile_lineage,
          coverage_lineage, derived_first_keys]
