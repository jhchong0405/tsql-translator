"""Static checks of the binding of names: only ``_column_keys`` and ``_type_proxy`` write ``tsql_col``, no catalogue
table lookup outside the resolver (``name_owner``), and the deep shapes (a 1,000-row VALUES and a 1,000-branch UNION
ALL give no RecursionError).

* ``name_owner``: an AST scan of the translator modules. The resolver ``tsql_typing._column_keys`` computes the
  binding of every column, ``tsql_typing.type_tree`` and ``tsql_typing._type_proxy`` store it (``meta["tsql_col"]``);
  the only other writers are the rules in ``COPIES``, which build a new reference to a column and give it the key of
  the relation record or of the star that they write out. A new writer fails. A catalogue table lookup
  (``schema.table(..)``) is made only by the table and column binders (``BINDERS``) and by the readers in
  ``TABLE_READERS``, which read a table for another question (unique keys, an object id); a new reader fails.
  ``cte_target_column`` has one caller, the resolver; ``write_values``, ``assignment_slots``, ``_covered``,
  ``final_slots``, ``_slot_value`` and ``_derived_items`` find no catalogue column by its name: they read the binding
  (``rc.column``). A ``tsql_col`` write in every form (``meta.update``, ``meta.setdefault``, a tuple store) and a
  lookup through a local name of the catalogue count, with a control for each shape.
* ``derived_name_pairs``: a correlated reference to an outer derived table or CTE column gives the same translation
  with and without its qualifier, on both targets.
* ``name_bindings``: the binding of the conversion point (``write_values``) and of P7 on the V4 / T1 forms (a CTE with
  the name of a catalogue table, a CTE column with the name of another base column, a CTE column list), in writes and
  reads, on both targets.
* ``values_spelling``: V5, the references of a ``*`` over a VALUES list with a quoted mixed-case column list have the
  spelling of the list on PostgreSQL, and so does a qualified reference ``v.Price`` that the user wrote.
* ``set_operation_slots``: INSERT .. SELECT of a text column with UNION, EXCEPT or INTERSECT translates on both
  targets (the final check follows the MIN of the T05 wrapper).
* ``mark_keys``: every ``tsql_`` key of ``node.meta`` has a writer and a reader in the translator modules, because a
  key with a spelling error reads as no mark. ``HOOK_KEYS`` are written by code outside these modules, ``DEAD_KEYS``
  are known keys with one side only.
* ``deep_shapes``: the walkers have no recursion (AST, and a 1,000-branch chain under a low recursion limit), and a
  1,000-row INSERT VALUES, a 1,000-branch UNION ALL INSERT .. SELECT and read translate with no RecursionError on both
  targets; a RecursionError names the function that recursed.
"""

import ast
import collections
import re
import sys
import traceback

from . import source_index
from .helpers import refused

OWNER = ("type_tree", "_type_proxy")
COPIES = {
    "n08_expand_star": "N08 writes out the * of a PostgreSQL query or OUTPUT clause from the catalogue columns",
    "user_ref": "the reference of a query rule to a column that it found: the key of that column",
    "_bind_order_names": "the bare ORDER BY names of a select that Q13 gives a derived table",
    "_expand_write_stars": "the * of a written row from _star_sources",
    "m07_cte_target": "M07 writes the base columns of the CTE items",
    "expand_star": "the shared expansion of a * from the output columns",
}
BINDERS = ("_resolve_tables", "_own_from_aliases", "_relations", "_column_keys", "_pivot_info", "_qualify_hidden_names")
TABLE_READERS = {
    "group_alias_check": "GROUP BY of a name that is an alias of the select list and no column of the FROM tables",
    "_catalogue_table": "V01: the table whose keys a SELECT assignment reads",
    "_name_existing": "K rules: the table or view that a DROP or an ALTER TABLE names",
    "_object_id": "OBJECT_ID of a table name",
    "table_info": "the shared lookup of a table of a write target",
    "_rename_table": "R25: a table that the home database holds and the linked database does not (Msg 208)",
}
HOOK_KEYS = {"tsql_user_ref": "a rule marks a copied reference to a name of the user; the rename pass reads it"}
DEAD_KEYS = {}
CONSUMERS = ("write_values", "assignment_slots", "_covered", "final_slots", "_slot_value", "_derived_items")


def _functions(tree):
    """[(function name, ast node)] of every function of ``tree``, a nested one under its own name."""
    out = []

    def visit(node, owner):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.append((child.name, child))
                visit(child, child.name)
            else:
                visit(child, owner)
    visit(tree, None)
    return out


def _own_nodes(function):
    """The nodes of ``function`` without those of the functions nested in it."""
    stack = list(function.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) and node is not function:
            if isinstance(node, ast.Lambda):
                stack.append(node.body)
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def _is_meta(node):
    return isinstance(node, ast.Attribute) and node.attr in ("meta", "_meta")


def _writes_col(node):
    """True for a write of ``meta["tsql_col"]`` in any form: a subscript
    store (also in a tuple target or an augmented assignment), ``meta.update({"tsql_col": ..})`` or with a keyword or
    a dictionary that is not a literal, ``meta.setdefault("tsql_col", ..)`` and ``meta.__setitem__("tsql_col", ..)``.
    ``meta.update(other.meta)`` copies the marks of the node that a new node replaces (the binding that the resolver
    gave it), not a binding of its own."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and _is_meta(node.func.value) \
            and node.func.attr in ("update", "setdefault", "__setitem__"):
        if node.func.attr == "update" and len(node.args) == 1 and not node.keywords and _is_meta(node.args[0]):
            return False
        keys = [k.arg for k in node.keywords]
        for arg in node.args[:1]:
            if isinstance(arg, ast.Dict):
                keys.extend(k.value if isinstance(k, ast.Constant) else None for k in arg.keys)
            else:
                keys.append(arg.value if isinstance(arg, ast.Constant) else None)
        return "tsql_col" in keys or (node.func.attr == "update" and None in keys)
    targets = list(node.targets) if isinstance(node, ast.Assign) else [node.target] if isinstance(
        node, (ast.AugAssign, ast.AnnAssign)) else []
    while targets:
        target = targets.pop()
        if isinstance(target, (ast.Tuple, ast.List)):
            targets.extend(target.elts)
        elif isinstance(target, ast.Subscript) and _is_meta(target.value) and isinstance(target.slice, ast.Constant) \
                and target.slice.value == "tsql_col":
            return True
    return False


def _schema_aliases(function):
    """The local names of ``function`` that hold the catalogue (``x = rc.schema``, ``x = schema``,
    ``x = getattr(rc, "schema")``): an earlier version looked a table up through such a name."""
    names = set()
    for node in _own_nodes(function):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            value = node.value
            if (isinstance(value, ast.Attribute) and value.attr == "schema") or (
                    isinstance(value, ast.Name) and (value.id == "schema" or value.id in names)) or (
                    isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "getattr"
                    and len(value.args) >= 2 and isinstance(value.args[1], ast.Constant)
                    and value.args[1].value == "schema"):
                names.add(node.targets[0].id)
    return names


def _table_lookup(node, aliases=frozenset()):
    """True for a catalogue table lookup: ``.table(..)`` on ``schema``, on an attribute ``.schema`` or on a local name
    that holds the catalogue (``aliases``)."""
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute) or node.func.attr != "table":
        return False
    holder = node.func.value
    return (isinstance(holder, ast.Name) and (holder.id == "schema" or holder.id in aliases)) or (
        isinstance(holder, ast.Attribute) and holder.attr == "schema")


def _calls(function, name):
    return [n for n in _own_nodes(function) if isinstance(n, ast.Call) and (
        (isinstance(n.func, ast.Name) and n.func.id == name)
        or (isinstance(n.func, ast.Attribute) and n.func.attr == name))]


def name_owner(env):
    writers, lookups, callers = set(), set(), set()
    owner, copies, binders, readers = (source_index.places(keys) for keys in (OWNER, COPIES, BINDERS, TABLE_READERS))
    resolver = source_index.places(["_column_keys"])
    for file_name in source_index.modules():
        for name, function in _functions(source_index.tree_of(file_name)):
            own = list(_own_nodes(function))
            aliases = _schema_aliases(function)
            if any(_writes_col(n) for n in own):
                writers.add((file_name, name))
            if any(_table_lookup(n, aliases) for n in own):
                lookups.add((file_name, name))
            if _calls(function, "cte_target_column"):
                callers.add((file_name, name))
    extra = sorted(writers - owner - copies)
    env.check("only the resolver (tsql_typing._column_keys through type_tree and _type_proxy) and the declared copying rules "
              "write meta['tsql_col']", not extra, extra)
    env.check("the resolver stores the bindings of tsql_typing._column_keys (type_tree and _type_proxy write tsql_col)",
              len(owner) == len(OWNER) and owner <= writers, sorted(owner - writers))
    stale = sorted((copies - writers) | (readers - lookups)) + source_index.undefined(COPIES) \
        + source_index.undefined(TABLE_READERS)
    env.check("the declared copying rules and table readers are current (each still writes tsql_col or looks up a "
              "table)", not stale, stale)
    extra = sorted(lookups - binders - readers)
    env.check("no catalogue table lookup (schema.table) outside the table and column binders and the declared "
              "readers", not extra, extra)
    env.check("the column binder looks up catalogue tables itself (tsql_typing._column_keys, _relations)",
              len(resolver) == 1 and resolver | source_index.places(["_relations"]) <= lookups,
              sorted(lookups & binders))
    env.check("cte_target_column has one caller, the scoped resolver tsql_typing._column_keys",
              len(resolver) == 1 and callers == resolver, sorted(callers))
    found = []
    for name in CONSUMERS:
        function = source_index.function(name)
        if function is None:
            found.append((name, "missing"))
            continue
        own = list(_own_nodes(function))
        if any(_table_lookup(n) for n in own):
            found.append((name, "schema.table"))
        if name == "write_values" and any(isinstance(c.func, ast.Attribute) and isinstance(c.func.value, ast.Attribute)
                                          and c.func.value.attr == "columns" for c in _calls(function, "get")):
            found.append((name, "a catalogue column found by its name (.columns.get)"))
    env.check("the conversion point and the coverage check read the binding of the resolver (no catalogue lookup in "
              "%s)" % ", ".join(CONSUMERS), not found, found)
    controls = {
        "a lookup through a local name of rc.schema":
            ("lookup", "def x99(rc, node):\n    catalogue = rc.schema\n    return catalogue.table(node)\n"),
        "meta.update({'tsql_col': key})": ("writer", "def x99(column, key):\n    column.meta.update({'tsql_col': "
                                                        "key})\n"),
        "meta.setdefault('tsql_col', key)": ("writer", "def x99(column, key):\n    column.meta.setdefault('tsql_col', "
                                                       "key)\n"),
        "a tuple store of meta['tsql_col']": ("writer", "def x99(a, key):\n    a.meta['tsql_col'], b = key, 1\n"),
        "a direct write": ("writer", "def x99(column, key):\n    column.meta['tsql_col'] = key\n"),
        "meta.update of a dictionary that is not a literal": ("writer", "def x99(column, marks):\n"
                                                                       "    column.meta.update(marks)\n")}
    missed = []
    for label, (kind, source) in controls.items():
        function = _functions(ast.parse(source))[0][1]
        own = list(_own_nodes(function))
        hit = any(_writes_col(n) for n in own) if kind == "writer" else any(
            _table_lookup(n, _schema_aliases(function)) for n in own)
        if not hit:
            missed.append(label)
    env.check("control: the name-owner scan finds each shape of L2 (%s)"
              % ", ".join(controls), not missed, missed)
    asked = source_index.calls_of(source_index.function("_column_keys"))
    env.check("tsql_typing._column_keys binds the columns that the scopes did not bind through the visible relations, a CTE "
              "before a catalogue table (_relations, _visible_info, tsql_binding.cte_of)",
              {"_relations", "_visible_info", "cte_of"} <= asked, sorted(asked))


def _bound_at_conversion(env, text, target):
    """[(table name, column name) or None] of the write_values of ``text`` at the conversion point."""
    from tsql_translator import tsql_assign
    seen = []
    original = tsql_assign.assign_conversion

    def capture(root, rc):
        try:
            seen.extend((g.column.table[-1] if g.column.table else None, g.column.name.lower())
                        for g in tsql_assign.write_values(root, rc))
        except Exception as exc:
            seen.append(repr(exc))
        return original(root, rc)
    with env.patched("assign_conversion", capture):
        env.translate(text, target, mode="write")
    return seen


def _keys_after_p7(env, text, target, mode):
    """{column text: catalogue key or None} of the statement after P7."""
    from tsql_translator import tsql_typing
    from sqlglot import exp
    seen = {}
    original = tsql_typing.p7_types

    def capture(root, rc):
        original(root, rc)
        for column in root.find_all(exp.Column):
            seen.setdefault(column.sql(dialect="tsql").lower(), column.meta_get("tsql_col"))
    with env.patched("p7_types", capture):
        env.translate(text, target, mode=mode)
    return seen


WRITE_BINDINGS = [
    ("WITH w_bag AS (SELECT id, t_vc40 AS t_int FROM w_matrix WHERE id = 1) UPDATE w_bag SET t_int = 0.50",
     [("w_matrix", "t_vc40")]),
    ("WITH w_bag AS (SELECT id, t_int AS t_vc40 FROM w_matrix WHERE id = 1) UPDATE w_bag SET t_vc40 = 0.5",
     [("w_matrix", "t_int")]),
    ("WITH m_target AS (SELECT id, t_vc5 AS qty FROM w_matrix) UPDATE m_target SET qty = 12.50 WHERE id = 1",
     [("w_matrix", "t_vc5")]),
    ("WITH x AS (SELECT id, qty AS val FROM m_source) UPDATE x SET val = 2.7", [("m_source", "qty")]),
    ("WITH x (k, t_vc5) AS (SELECT id, t_int FROM w_matrix) UPDATE x SET t_vc5 = 1 WHERE k = 1",
     [("w_matrix", "t_int")]),
    ("WITH x AS (SELECT * FROM w_matrix) UPDATE x SET t_vc40 = 2.5 WHERE id = 1", [("w_matrix", "t_vc40")]),
    ("WITH m_source AS (SELECT id, qty * 1.5 AS qty FROM dbo.m_source) MERGE m_target AS t USING m_source AS s ON "
     "t.id = s.id WHEN MATCHED THEN UPDATE SET t.qty = s.qty;", [("m_target", "qty")]),
    ("UPDATE w_matrix SET t_int = 2.7 WHERE id = 1", [("w_matrix", "t_int")]),
    ("UPDATE t SET t.t_int = s.s_dec FROM w_matrix t JOIN w_matrix s ON s.id = t.id + 1", [("w_matrix", "t_int")]),
]
FREE_COLUMNS = [
    ("write", "WITH m_source AS (SELECT id, qty * 1.5 AS qty FROM dbo.m_source) MERGE m_target AS t USING m_source AS "
              "s ON t.id = s.id WHEN MATCHED THEN UPDATE SET t.qty = s.qty;", ["s.qty"]),
    ("write", "WITH m_target AS (SELECT id, t_vc5 AS qty FROM w_matrix) DELETE FROM m_target WHERE qty = 'a'", ["qty"]),
    ("write", "WITH x AS (SELECT id, t_vc5 AS t_int FROM w_matrix) DELETE FROM x WHERE t_int = 'a'", ["t_int"]),
    ("write", "WITH w_key AS (SELECT 0.50 AS id) INSERT INTO w_bag (t_vc40) SELECT id FROM w_key", ["id"]),
    ("read", "WITH m_source AS (SELECT id, 7.0 AS qty FROM m_target) SELECT s.qty / 2 FROM m_source s", ["s.qty"]),
    ("read", "WITH w_key AS (SELECT 0.50 AS id) SELECT CAST(id AS varchar(10)) FROM w_key", ["id"]),
]


def name_bindings(env):
    for text, want in WRITE_BINDINGS:
        for target in env.targets:
            found = _bound_at_conversion(env, text, target)
            env.check("%s: the conversion point writes %s (%s)" % (target, want, text[:90]), found == want, found)
    for mode, text, names in FREE_COLUMNS:
        for target in env.targets:
            keys = _keys_after_p7(env, text, target, mode)
            wrong = {name: keys.get(name) for name in names if keys.get(name) is not None}
            env.check("%s %s: a CTE column gets no catalogue key (%s; %s)" % (target, mode, ", ".join(names),
                                                                              text[:80]),
                      not wrong and all(name in keys for name in names), (wrong, sorted(keys)))
    expected = [
        ("WITH w_bag AS (SELECT id, t_vc40 AS t_int FROM w_matrix WHERE id = 1) UPDATE w_bag SET t_int = 0.50",
         lambda sql: "TRUNC" not in sql.upper()),
        ("WITH x AS (SELECT id, qty AS val FROM m_source) UPDATE x SET val = 2.7",
         lambda sql: "TRUNC(2.7)" in sql.upper()),
        ("WITH m_source AS (SELECT id, qty * 1.5 AS qty FROM dbo.m_source) MERGE m_target AS t USING m_source AS s ON "
         "t.id = s.id WHEN MATCHED THEN UPDATE SET t.qty = s.qty;", lambda sql: "TRUNC(S.QTY)" in sql.upper()),
        ("WITH m_target AS (SELECT id, t_vc5 AS qty FROM w_matrix) DELETE FROM m_target WHERE qty = 'a'",
         lambda sql: "UPPER(" in sql.upper()),
    ]
    for text, test in expected:
        for target in env.targets:
            result = env.translate(text, target, mode="write")
            env.check("%s: the translation converts for the bound column (%s)" % (target, text[:90]),
                      result.ok and test(result.sql), result.refusal or result.sql)


def values_spelling(env):
    forms = ["INSERT INTO w_bag (t_vc40) SELECT * FROM (VALUES (0.50)) AS v([Price])",
             "INSERT INTO w_bag (t_vc40) SELECT v.* FROM (VALUES ('a')) AS v([Price])",
             "INSERT INTO w_bag (t_vc40, t_int) SELECT * FROM (VALUES ('a')) AS v([Price]) CROSS JOIN (SELECT 1 AS k) "
             "AS k",
             "INSERT INTO w_bag (t_vc40) SELECT Price FROM (VALUES (0.50)) AS v([Price])"]
    for text in forms:
        result = env.translate(text, "postgres", mode="write")
        sql = result.sql or ""
        bare = re.findall(r'(?<!")\bPrice\b(?!")', sql, flags=re.IGNORECASE)
        env.check("postgres: every reference to the VALUES column has the spelling of its list (%s)" % text,
                  result.ok and not bare and sql.count('"Price"') >= 2, result.refusal or sql)
        result = env.translate(text, "oracle", mode="write")
        env.check("oracle: the same form translates (%s)" % text, result.ok, result.refusal)
    text = ("INSERT INTO w_bag (t_vc40, t_int) SELECT * FROM (VALUES ('a')) AS v([Price]) CROSS JOIN (SELECT 1 AS "
            "Price) AS k")
    result = env.translate(text, "postgres", mode="write")
    env.check("postgres: a quoted VALUES column that another source also shows keeps its qualifier and the spelling "
              "of its list (tsql_names.rename: a VALUES source is a derived qualifier)",
              result.ok and 'v."Price"' in (result.sql or ""), result.refusal or result.sql)
    for text, mode in (("SELECT v.Price FROM (VALUES (1.5), (2.5)) AS v([Price]) ORDER BY v.Price", "read"),
                       ("SELECT v.Price, w.Price FROM (VALUES (1.5)) AS v([Price]) CROSS JOIN (VALUES (2.5)) AS "
                        "w([Price])", "read"),
                       ("INSERT INTO w_bag (t_dec) SELECT V.PRICE FROM (VALUES (1.5)) AS v([Price])", "write")):
        result = env.translate(text, "postgres", mode=mode)
        sql = result.sql or ""
        bare = re.findall(r'(?<!")\bPrice\b(?!")', sql, flags=re.IGNORECASE)
        env.check("postgres: a qualified reference to a quoted VALUES column has the spelling of its list (%s)" % text,
                  result.ok and not bare, result.refusal or sql)


NAME_PAIRS = (
    ("select", "p", "new_price",
     "WITH p AS (SELECT product_id, unit_price * 1.10 AS new_price FROM products) SELECT o.order_id, (SELECT "
     "CAST({ref} AS varchar(20)) FROM order_lines l WHERE l.order_id = o.order_id AND l.product_id = 1) AS np "
     "FROM orders o CROSS JOIN p WHERE p.product_id = 1"),
    ("dml", "d", "v", "SELECT (SELECT {ref} / 3 FROM w_key WHERE id = 1) AS x FROM (SELECT 1.0 AS v) d"),
    ("dml", "d", "a", "SELECT (SELECT {ref} / 2 FROM w_key WHERE id = 1) AS x FROM (SELECT AVG(qty) AS a FROM "
                      "m_source) d"),
    ("dml", "d", "a", "SELECT (SELECT CAST({ref} AS varchar(10)) FROM w_key WHERE id = 1) AS x FROM (SELECT 1.50 AS a) "
                      "d"),
)


def derived_name_pairs(env):
    """A bare name in a correlated subquery that names a
    column of an outer derived table or CTE is bound by the same resolver as its qualified form, so the two
    translations are equal once the qualifier is taken out of the qualified one."""
    for category, alias, name, text in NAME_PAIRS:
        for target in env.targets:
            bare = env.translate(text.format(ref=name), target, category=category)
            qualified = env.translate(text.format(ref="%s.%s" % (alias, name)), target, category=category)
            unqualified = re.sub(r"(?i)\b%s\.(%s)\b" % (re.escape(alias), re.escape(name)), r"\1",
                                 qualified.sql) if qualified.ok else None
            env.check("pair on %s: %s .. gives the same translation with %s and with %s.%s" % (
                target, text.format(ref=name)[:60], name, alias, name),
                bare.ok and qualified.ok and bare.sql == unqualified,
                (bare.sql or bare.refusal, unqualified or qualified.refusal))


def set_operation_slots(env):
    forms = ["INSERT INTO m_target (id, val) SELECT id, val FROM m_source UNION SELECT id, val FROM m_source_dup",
             "INSERT INTO m_target (id, val) SELECT id, val FROM m_source EXCEPT SELECT id, val FROM m_source_dup",
             "INSERT INTO m_target (id, val) SELECT id, val FROM m_source INTERSECT SELECT id, val FROM m_source_dup",
             "INSERT INTO m_target (id, val) SELECT id, val FROM m_source UNION SELECT 99, 'x'",
             "INSERT INTO w_bag (t_vc40) SELECT CONCAT(s_int, '') FROM w_matrix UNION SELECT s_vc FROM w_matrix"]
    for text in forms:
        for target in env.targets:
            result = env.translate(text, target, mode="write")
            env.check("%s: the write translates, the final check follows MIN(u_.c) of T05 (%s)" % (target, text[:90]),
                      result.ok and "MIN(" in result.sql.upper(), result.refusal)
    from tsql_translator import tsql_assign
    original = tsql_assign.assign_coverage

    def drop_slots(root, rc):
        original(root, rc)
        for node in root.walk():
            node.meta.pop("tsql_slot", None)
    with env.patched("assign_coverage", drop_slots):
        result = env.translate(forms[0], "postgres", mode="write")
    env.check("negative control: without the slot marks of the coverage check the form is refused (the final check "
              "does not pass the MIN on its own)", refused(result, internal=True),
              result.refusal or result.sql)


WALKERS = ("_branches", "_source_rows", "_coverage_leaves", "_derived_items", "_derived_source",
           "_output_branches", "_visible_holders", "_visible_info", "_relations")


def _recursive(function):
    names = {function.name} | {n.name for n in ast.walk(function) if isinstance(n, (ast.FunctionDef,
                                                                                     ast.AsyncFunctionDef))}
    return [n.func.id for n in ast.walk(function) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
            and n.func.id in names]


def _depth():
    depth, frame = 0, sys._getframe()
    while frame is not None:
        depth, frame = depth + 1, frame.f_back
    return depth


def _recursing(env, text, target, mode):
    """(ok, refusal id, the function that recursed most in a RecursionError or None)."""
    from tsql_translator import tsql
    seen = {}
    original = tsql._pipeline

    def wrapped(source, rc):
        try:
            return original(source, rc)
        except RecursionError:
            frames = traceback.extract_tb(sys.exc_info()[2])
            counts = collections.Counter("%s:%s" % (f.filename.rsplit("/", 1)[-1], f.name) for f in frames)
            seen["function"] = counts.most_common(1)[0][0] if counts else "?"
            raise
    with env.patched("_pipeline", wrapped):
        result = env.translate(text, target, mode=mode)
    return result.ok, result.refusal.id if result.refusal else None, seen.get("function")


def _constants():
    out = {}
    for name in source_index.files():
        for statement in source_index.tree_of(name).body:
            if isinstance(statement, ast.Assign) and isinstance(statement.value, ast.Constant) \
                    and isinstance(statement.value.value, str):
                for target in statement.targets:
                    if isinstance(target, ast.Name):
                        out.setdefault(target.id, set()).add(statement.value.value)
    return out


def _mark_uses(tree, constants):
    def keys(node):
        if isinstance(node, ast.Constant):
            return {node.value} if isinstance(node.value, str) else set()
        return constants.get(getattr(node, "id", getattr(node, "attr", None)), set())
    written, read = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and _is_meta(node.value):
            (written if isinstance(node.ctx, ast.Store) else read).update(keys(node.slice))
        elif isinstance(node, ast.Compare) and any(_is_meta(c) for c in node.comparators):
            read |= keys(node.left)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "meta" and node.args:
            read |= keys(node.args[0])
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            method, on_meta = node.func.attr, _is_meta(node.func.value)
            if method == "update" and on_meta:
                written |= {k.arg for k in node.keywords if k.arg}
                for arg in node.args:
                    for key in arg.keys if isinstance(arg, ast.Dict) else ():
                        written |= keys(key)
            elif node.args and (method == "meta_get" or on_meta and method in ("get", "pop", "setdefault")):
                (written if method == "setdefault" else read).update(keys(node.args[0]))
    return written, read


def mark_keys(env):
    constants = _constants()
    written, read = set(), set()
    for name in source_index.files():
        found = _mark_uses(source_index.tree_of(name), constants)
        written |= found[0]
        read |= found[1]
    one_sided = {key for key in written ^ read if key.startswith("tsql_")} - set(HOOK_KEYS)
    env.check("every tsql_ key of node.meta has a writer and a reader", not one_sided - set(DEAD_KEYS),
              sorted(one_sided - set(DEAD_KEYS)))
    env.check("the known keys of one side are current", not set(DEAD_KEYS) - one_sided,
              sorted(set(DEAD_KEYS) - one_sided))
    control = _mark_uses(ast.parse("n.meta['tsql_a'] = 1\nn.meta_get('tsql_b')\nn.meta.update({'tsql_c': 1})\n"
                                   "'tsql_d' in n.meta\nn.meta.setdefault(KEY, 2)\n"), {"KEY": {"tsql_e"}})
    env.check("control: each form of a write and a read of a key is found",
              control == ({"tsql_a", "tsql_c", "tsql_e"}, {"tsql_b", "tsql_d"}), control)


def deep_shapes(env):
    found = []
    for name in WALKERS:
        function = source_index.function(name)
        if function is None:
            found.append((name, "missing"))
        elif _recursive(function):
            found.append((name, _recursive(function)))
    env.check("the name walkers keep their own stack (no function calls itself: %s)"
              % ", ".join(WALKERS), not found, found)
    import sqlglot

    from tsql_translator import tsql_dialects
    from tsql_translator import tsql_assign
    from tsql_translator import tsql_types
    from tsql_translator import tsql_outputs
    chain = sqlglot.parse_one(" UNION ALL ".join("SELECT %d AS a, 'v%d' AS b" % (i, i) for i in range(1000)),
                              read=tsql_dialects.TsqlX)
    values = sqlglot.parse_one("INSERT INTO t (a) VALUES " + ", ".join("(%d)" % i for i in range(1000)),
                               read=tsql_dialects.TsqlX)
    limit = sys.getrecursionlimit()
    try:
        sys.setrecursionlimit(_depth() + 100)
        try:
            leaves, merged, _ = tsql_assign._coverage_leaves(chain)
            deep = [len(tsql_types._branches(chain, False)), len(tsql_assign._source_rows(chain)), len(leaves), merged,
                    len(tsql_outputs._output_branches(chain)), len(tsql_assign._source_rows(values.expression))]
        except RecursionError as exc:
            deep = repr(exc)
    finally:
        sys.setrecursionlimit(limit)
    env.check("_branches, _source_rows, _coverage_leaves and _output_branches of a 1,000-branch UNION ALL (and the "
              "rows of a 1,000-row VALUES) need no recursion", deep == [1000, 1000, 1000, False, 1000, 1000], deep)
    rows = ", ".join("(%d, 'v%d', %d)" % (i, i, i) for i in range(1000))
    union = " UNION ALL ".join("SELECT %d, 'v%d'" % (i, i) for i in range(1000))
    shapes = [("write", "INSERT INTO m_target (id, val, qty) VALUES " + rows, "a 1,000-row INSERT VALUES"),
              ("write", "INSERT INTO m_target (id, val) " + union, "a 1,000-branch UNION ALL INSERT .. SELECT"),
              ("read", " UNION ALL ".join("SELECT %d AS a, 'v%d' AS b" % (i, i) for i in range(1000)),
               "a 1,000-branch UNION ALL read")]
    for mode, text, what in shapes:
        for target in env.targets:
            ok, refusal, function = _recursing(env, text, target, mode)
            env.check("%s: %s translates with no RecursionError" % (target, what), function is None and ok,
                      (refusal, function))


CHECKS = [name_owner, derived_name_pairs, name_bindings, values_spelling, set_operation_slots, mark_keys,
          deep_shapes]
