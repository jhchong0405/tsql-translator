"""Static checks of the pipeline and of the structure of the package (no engine, no database).

* ``pipeline_hooks``: ``tsql._pipeline`` calls ``final_write_check``, ``final_volatile_check`` and
  ``final_cast_check`` in this order before the generator, and ``emitted_volatile_check`` after the output check, each
  once and in both modes (a statement of the function body itself, not inside a condition).
* ``interface_signatures``: the parameters of ``once_value``, the three final checks, ``setop_edges`` and the record
  ``SetOpEdge``, and of ``tsql_convert.lookup``, ``load_allow``, ``allow_text`` and ``Conversion``.
* ``allow_format``: the committed ``tsql_convert_allow.py`` loads; ``allow_text`` and ``load_allow`` give the same
  records back; a file with code, another field list, an unknown syntax class or a key twice is refused; ``lookup``
  finds an entry by its key and gives None for a pair that the table does not hold.
* ``setop_edges_shape``: the records of nested, chained and parenthesized set operations, and a chain of 1,000
  branches without recursion.
* ``registry``: every module of the registry loads, has a ``CHECKS`` list and a text of 10 words or more that names
  its subject, and every module of the folder with a ``CHECKS`` list is in the registry.
* ``edge_hooks``: ``tsql._pipeline`` calls ``tsql_edges.elaborate`` once, after ``n08_expand_star`` and before
  ``assign_conversion``, and ``tsql_edges.ledger_check`` once, after ``final_cast_check`` and before the generator.
* ``edge_interfaces``: the parameters of ``tsql_edges.elaborate`` and ``ledger_check``, ``tsql_binding.record`` and
  ``binding_of``, ``tsql_owner.owner_scope`` and ``mark``; the edge contexts are syntax classes of ``tsql_convert``
  that fall back to "cast"; ``lookup`` of an edge context or of a shape with no entries of its own gives the entry of
  today; ``elaborate`` opens an empty ledger and ``ledger_check`` refuses a missing ledger, an edge with no decision
  and a parent obligation that no rule discharged.
* ``allow_shapes``: an allowlist of format 1 loads with the default shape; an entry of a named shape has its own key
  and wins over the ``SHAPE_ANY`` entry for that shape only.
* ``decimal_context``: ``translate`` runs the pipeline in a Decimal context of at least 400 digits; a constant of 29
  nines keeps its value in TRY_CAST and CAST to decimal(29,0), and with a context of 28 digits (a control) it does
  not.
* ``pipeline_order``: the steps of ``PIPELINE_ORDER`` run in the order of each chain, and those of ``PIPELINE_ONCE``
  run once and in every translation, in ``tsql._pipeline`` and the phase functions of its module that it calls.
* ``one_definition``, ``bound_names``, ``import_order``: no translator module defines a top-level function or class
  twice, every global name that a function reads is bound, and the top-level imports of the package have no cycle; a
  control for each.
* ``patch_controls``: ``env.patched`` reaches every binder and rule list and puts the original back; a patch that
  nothing calls is a FAIL.
"""

import inspect
import sys
import tempfile
from decimal import getcontext
from pathlib import Path

from . import helpers
from . import source_index

PIPELINE_ONCE = (
    "prepass", "parse", "_mark_money_literals", "reduce", "syntax_errors", "sequence_placement", "structural",
    "refuse_scan", "mode_check", "p7_types", "order_duplicates", "_v01_sources", "static_type_errors",
    "neutral_window_keys", "float_frame_order", "percentile_fractions", "n08_expand_star", "elaborate", "assign_conversion",
    "default_conversion", "int_parameter_casts", "date_parameter_casts", "assign_coverage", "walk P8_RULES",
    "l06_warn", "walk P9_RULES", "walk P10_RULES", "walk P11_RULES", "walk ORDER_RULES",
    "walk P12_RULES", "l06_settle", "final_write_check", "final_volatile_check", "final_cast_check",
    "final_dto_text_check", "final_dto_read_check", "ledger_check", "rename", "safe_comments",
    source_index.GENERATOR, "output_check", "emitted_volatile_check")
PIPELINE_ORDER = (
    ("prepass", "parse", "_mark_money_literals", "reduce", "structural", "refuse_scan", "p7_types", "_v01_sources",
     "n08_expand_star", "elaborate", "assign_conversion", "assign_coverage", "walk P8_RULES", "walk P9_RULES",
     "walk P10_RULES", "walk P11_RULES", "walk ORDER_RULES", "walk P12_RULES", "final_write_check",
     "final_volatile_check", "final_cast_check", "ledger_check", "rename", source_index.GENERATOR, "output_check",
     "emitted_volatile_check"),
    ("_mark_money_literals", "zero_subnormal_literals", "reduce"),
    ("parse", "cte_queries", "reduce"),
    ("parse", "value_queries", "reduce"),
    ("parse", "order_sources", "reduce"),
    ("reduce", "syntax_errors", "structural"),
    ("reduce", "sequence_placement", "structural"),
    ("refuse_scan", "mode_check", "null_columns", "p7_types"),
    ("p7_types", "order_duplicates", "n08_expand_star"),
    ("p7_types", "static_type_errors", "neutral_window_keys", "elaborate"),
    ("p7_types", "float_frame_order", "elaborate"),
    ("p7_types", "percentile_fractions", "elaborate"),
    ("assign_conversion", "default_conversion", "assign_coverage"),
    ("assign_conversion", "int_parameter_casts", "assign_coverage"),
    ("assign_conversion", "date_parameter_casts", "assign_coverage"),
    ("walk P8_RULES", "l06_warn", "walk P9_RULES"),
    ("walk P10_RULES", "type_tree", "walk P11_RULES"),
    ("walk P12_RULES", "l06_settle", "final_write_check"),
    ("walk P12_RULES", "final_dto_text_check", "final_dto_read_check", "rename"),
    ("rename", "safe_comments", source_index.GENERATOR),
)
G0_HOOKS = ("final_write_check", "final_volatile_check", "final_cast_check", "output_check", "emitted_volatile_check")
EDGE_HOOKS = ("n08_expand_star", "elaborate", "assign_conversion", "final_cast_check", "ledger_check")


def pipeline_hooks(env):
    found = env.function("tsql.py", "_pipeline")
    env.check("tsql._pipeline is a function of tsql.py", found is not None)
    if found is None:
        return
    steps = source_index.pipeline(G0_HOOKS)
    names = [step.name for step in steps]
    wrong = source_index.order_problems(steps, (G0_HOOKS,), G0_HOOKS)
    env.check("tsql._pipeline calls final_write_check, final_volatile_check, final_cast_check, then (after the "
              "generator) output_check and emitted_volatile_check, each once, as statements of its body",
              not wrong, wrong)
    chain = ("final_cast_check", source_index.GENERATOR, "output_check")
    wrong = source_index.order_problems(steps, (chain, (source_index.GENERATOR, "emitted_volatile_check")), ())
    env.check("tsql._pipeline runs the final cast check before the generator and the emitted volatile check after "
              "it", not wrong, wrong)
    every = [names.count(name) for name in ("final_cast_check", "final_volatile_check", "emitted_volatile_check")]
    env.check("tsql._pipeline names each final check once", every == [1, 1, 1], every)


def pipeline_order(env):
    steps = source_index.pipeline(PIPELINE_ONCE)
    wrong = source_index.order_problems(steps, PIPELINE_ORDER, PIPELINE_ONCE)
    env.check("the steps of the pipeline run in the order of PIPELINE_ORDER (%d chains), and the steps of "
              "PIPELINE_ONCE (%d) once in every translation" % (len(PIPELINE_ORDER), len(PIPELINE_ONCE)), not wrong,
              wrong)
    moved = {name: steps[position]._replace(name=name) for position, name in enumerate(
        ("assign_conversion", "final_cast_check"))}
    controls = {
        "a step before its place": [moved["final_cast_check"]] + [s for s in steps if s.name != "final_cast_check"],
        "a step that is gone": [s for s in steps if s.name != "ledger_check"],
        "a step twice": steps + [moved["assign_conversion"]],
        "a step in a condition": [s._replace(plain=False) if s.name == "output_check" else s for s in steps]}
    missed = [label for label, found in controls.items()
              if not source_index.order_problems(found, PIPELINE_ORDER, PIPELINE_ONCE)]
    env.check("control: the order check finds %s" % ", ".join(controls), not missed, missed)


def one_definition(env):
    found = {name: sorted(source_index.doubles(source_index.tree_of(name).body)[1]
                          - source_index.DOUBLE_EXCEPTIONS) for name in source_index.files()}
    twice = {name: names for name, names in found.items() if names}
    env.check("no translator module defines a top-level function or class twice (the two branches of one if are one "
              "definition)", not twice,
              twice)
    import ast
    controls = (("def x(): pass\ndef x(): pass\n", {"x"}), ("if A:\n    def x(): pass\n    class x: pass\n", {"x"}),
                ("def x(): pass\nif A:\n    def x(): pass\n", {"x"}),
                ("if A:\n    def x(): pass\nelse:\n    def x(): pass\n", set()))
    wrong = [text for text, want in controls if source_index.doubles(ast.parse(text).body)[1] != want]
    env.check("control: a second definition is found, also inside a top-level if, and an else branch is none",
              not wrong, wrong)


def bound_names(env):
    free = {name: source_index.unbound(source_index.text_of(name), name) for name in source_index.files()}
    free = {name: names for name, names in free.items() if names}
    env.check("every global name that a function of a translator module reads is bound in its module", not free, free)
    missing = {name: source_index.missing_attributes(name) for name in source_index.files()}
    missing = {name: names for name, names in missing.items() if names}
    env.check("every name that a translator module reads from another one exists there (also an import inside a "
              "function)", not missing, missing)
    text = source_index.text_of("tsql_names.py")
    line = next(line for line in text.splitlines() if line.startswith("from sqlglot import"))
    found = source_index.unbound(text.replace(line, "", 1), "tsql_names.py")
    env.check("control: a module without its import of sqlglot (a missing import) has unbound names",
              "exp" in {name for _, name in found}, found[:4])


def import_order(env):
    found = source_index.cycle(source_index.import_graph())
    env.check("the top-level imports of the translator modules have no cycle", not found, found)
    sources = {"tsql_a.py": "from . import tsql_b\n", "tsql_b.py": "if X:\n    from .tsql_c import name\n",
               "tsql_c.py": "from . import tsql_a\n"}
    lazy = dict(sources, **{"tsql_c.py": "def late():\n    from . import tsql_a\n"})
    env.check("control: a cycle of three modules is found, and an import inside a function makes none",
              source_index.cycle(source_index.import_graph(sources)) == ["tsql_a.py", "tsql_b.py", "tsql_c.py",
                                                                         "tsql_a.py"]
              and not source_index.cycle(source_index.import_graph(lazy)))


def patch_controls(env):
    from tsql_translator import tsql_rules
    from tsql_translator import tsql_assign
    from tsql_translator import tsql_final
    recorded = []

    def check(name, ok, detail=""):
        recorded.append((name, ok))
        return ok

    def bound(name, value):
        return {module.__name__ for module in source_index.package_modules() if vars(module).get(name) is value}
    original = tsql_final.final_cast_check
    owners = bound("final_cast_check", original)
    with helpers.patched("final_cast_check", lambda root, rc: None, check=check):
        left = bound("final_cast_check", original)
    env.check("control: a patch that nothing calls records a FAIL", [ok for _, ok in recorded] == [False], recorded)
    env.check("a patch replaces the function in every module that binds it, and puts it back",
              owners and not left and bound("final_cast_check", original) == owners, (sorted(owners), sorted(left)))
    del recorded[:]
    with helpers.patched("final_cast_check", lambda root, rc: None, check=check, called=False):
        pass
    with helpers.counted("final_cast_check", check=check) as spy:
        env.translate("SELECT 1 AS v", "postgres")
    env.check("a patch that is called, and one that opts out (called=False), record nothing",
              not recorded and spy.calls == 1, (recorded, spy.calls))
    rule = tsql_assign.x15_into_bit

    def entries(fn):
        return [step for step in ("P8_RULES", "P9_RULES", "P10_RULES", "P11_RULES", "ORDER_RULES", "P12_RULES")
                if any(r.fn is fn for r in getattr(tsql_rules, step))]
    steps = entries(rule)
    with helpers.patched("x15_into_bit", lambda node, rc: None, called=False):
        during = entries(rule)
    env.check("a patch of a rule function replaces it in the rule lists of the pipeline, and puts it back",
              steps and not during and entries(rule) == steps, (steps, during))


def _parameters(fn):
    return list(inspect.signature(fn).parameters)


def interface_signatures(env):
    import dataclasses

    from tsql_translator import tsql_convert
    from tsql_translator import tsql_final
    from tsql_translator import tsql_types
    from tsql_translator import tsql_volatile
    want = [(tsql_volatile, "once_value", ["node", "rc"]), (tsql_final, "final_volatile_check", ["root", "rc"]),
            (tsql_final, "final_cast_check", ["root", "rc"]), (tsql_final, "emitted_volatile_check", ["sql", "rc"]),
            (tsql_types, "setop_edges", ["query"]),
            (tsql_convert, "lookup", ["source", "target_type", "engine", "mode", "syntax", "table", "shape"]),
            (tsql_convert, "load_allow", ["path"]),
            (tsql_convert, "allow_text", ["conversions", "generated_by", "measurement"])]
    for module, name, parameters in want:
        fn = getattr(module, name, None)
        found = _parameters(fn) if callable(fn) else None
        env.check("%s.%s has the parameters (%s)" % (module.__name__, name, ", ".join(parameters)),
                  found == parameters, found)
    edge = [f.name for f in dataclasses.fields(tsql_types.SetOpEdge)]
    env.check("tsql_types.SetOpEdge starts with the fields node, operator, children, parent, types",
              edge[:5] == ["node", "operator", "children", "parent", "types"], edge)
    record = [f.name for f in dataclasses.fields(tsql_convert.Conversion)]
    env.check("tsql_convert.Conversion has the fields of tsql_convert.FIELDS in that order (the file format)",
              tuple(record) == tsql_convert.FIELDS, record)


def allow_format(env):
    from tsql_translator import tsql_convert
    env.check("the committed tsql_convert_allow.py loads (%s)" % (tsql_convert.ALLOW_PROBLEM or "no problem"),
              tsql_convert.ALLOW_PROBLEM is None, tsql_convert.ALLOW_PROBLEM)
    fields = dict(zip(tsql_convert.FIELDS, ("int", "tinyint", "postgres", "read", "cast", "g0_sample", "int",
                                            "range", "", "tinyint", "raise", 4, ("g0_cell_1", "g0_cell_2"))))
    first = tsql_convert.Conversion(**fields)
    second = tsql_convert.Conversion(**dict(fields, source="varchar", target_type="decimal", engine="oracle",
                                            mode=tsql_convert.ANY, recipe=tsql_convert.RECIPE_NATIVE, copies=1,
                                            evidence=("g0_cell_3",)))
    text = tsql_convert.allow_text([second, first], "g0 check", "g0 measurement")
    with tempfile.TemporaryDirectory(prefix="ov-v3-g0-") as tmp:
        path = Path(tmp) / "allow.py"
        path.write_text(text, encoding="utf-8")
        table = tsql_convert.load_allow(path)
        env.check("allow_text and load_allow give the same records back",
                  table == {first.key: first, second.key: second}, sorted(table))
        empty = tsql_convert.allow_text([], "g0 check")
        path.write_text(empty, encoding="utf-8")
        env.check("an allowlist with no entries loads as an empty table", tsql_convert.load_allow(path) == {}, empty)
        bad = {"code": text + "import os\n",
               "fields": text.replace("FIELDS = (", "FIELDS = ('extra', "),
               "syntax": text.replace("'cast'", "'implicit'", 1),
               "twice": text.replace("ENTRIES = (\n", "ENTRIES = (\n    %r,\n" % (first.row(),), 1)}
        accepted = []
        for name, content in bad.items():
            path.write_text(content, encoding="utf-8")
            try:
                tsql_convert.load_allow(path)
                accepted.append(name)
            except (ValueError, SyntaxError):
                pass
        env.check("load_allow refuses a file with code, another field list, an unknown syntax class or a key twice",
                  not accepted, accepted)
    table = {first.key: first, second.key: second}
    env.check("lookup finds an entry by its key",
              tsql_convert.lookup("int", "tinyint", "postgres", "read", "cast", table) is first)
    env.check("lookup gives None for a pair that the table does not hold, and for an empty table",
              tsql_convert.lookup("bigint", "uniqueidentifier", "oracle", "write", "cast", table) is None
              and tsql_convert.lookup("int", "tinyint", "postgres", "read", "cast", {}) is None)


def setop_edges_shape(env):
    import sqlglot
    from sqlglot import exp

    from tsql_translator import tsql_dialects
    from tsql_translator import tsql_types

    def edges(text):
        return tsql_types.setop_edges(sqlglot.parse_one(text, read=tsql_dialects.TsqlX))

    def shape(records):
        return [(r.operator, r.parent, [type(c).__name__ for c in r.children], r.types) for r in records]
    forms = [("SELECT 0 UNION ALL (SELECT 1.11 UNION SELECT 1.2)",
              [("UNION ALL", None, ["Select", "Union"], None), ("UNION", 0, ["Select", "Select"], None)]),
             ("SELECT 1 UNION SELECT 2 UNION ALL SELECT 3",
              [("UNION ALL", None, ["Union", "Select"], None), ("UNION", 0, ["Select", "Select"], None)]),
             ("(SELECT 1 UNION SELECT 2) EXCEPT (SELECT 3 INTERSECT SELECT 4)",
              [("EXCEPT", None, ["Union", "Intersect"], None), ("UNION", 0, ["Select", "Select"], None),
               ("INTERSECT", 0, ["Select", "Select"], None)]),
             ("SELECT 1", [])]
    for text, want in forms:
        found = shape(edges(text))
        env.check("setop_edges of %s" % text, found == want, found)
    records = edges("SELECT 0 UNION ALL (SELECT 1.11 UNION SELECT 1.2)")
    env.check("setop_edges gives each child as the node of the tree (the inner node is the node of its record)",
              len(records) == 2 and records[0].children[1] is records[1].node, records)
    chain = exp.Select(expressions=[exp.Literal.number(0)])
    for index in range(1, 1000):
        chain = exp.Union(this=chain, expression=exp.Select(expressions=[exp.Literal.number(index)]), distinct=False)
    depth, frame = 0, sys._getframe()
    while frame is not None:
        depth, frame = depth + 1, frame.f_back
    limit = sys.getrecursionlimit()
    try:
        sys.setrecursionlimit(depth + 100)
        try:
            records = tsql_types.setop_edges(chain)
            deep = [len(records), records[-1].parent, records[0].operator]
        except RecursionError as exc:
            deep = repr(exc)
    finally:
        sys.setrecursionlimit(limit)
    env.check("setop_edges of a UNION ALL chain of 1,000 branches needs no recursion (999 records, each the parent of "
              "the next)", deep == [999, 997, "UNION ALL"], deep)


def registry(env):
    import importlib

    import static_checks
    broken, short = [], []
    for group in static_checks.GROUPS:
        try:
            module = importlib.import_module("static_checks.%s" % group)
            if not isinstance(getattr(module, "CHECKS", None), list):
                broken.append((group, "no CHECKS list"))
            if len((module.__doc__ or "").split()) < 10:
                short.append(group)
        except Exception as exc:
            broken.append((group, repr(exc)))
    env.check("every module of the registry (%s) loads and has a CHECKS list" % ", ".join(static_checks.GROUPS),
              not broken, broken)
    env.check("the text of every module of the registry names its subject (10 words or more)", not short, short)
    listed = {path.stem for path in Path(__file__).parent.glob("*.py")
              if "CHECKS" in source_index.defined_names("tests/static_checks/%s" % path.name)}
    left = sorted(listed ^ set(static_checks.GROUPS))
    env.check("every module of the folder with a CHECKS list is in the registry", not left, left)


def edge_hooks(env):
    if env.function("tsql.py", "_pipeline") is None:
        env.check("tsql._pipeline is a function of tsql.py", False)
        return
    steps = source_index.pipeline(EDGE_HOOKS)
    names = [step.name for step in steps]
    wrong = source_index.order_problems(steps, (EDGE_HOOKS,), EDGE_HOOKS)
    env.check("tsql._pipeline calls n08_expand_star, tsql_edges.elaborate, assign_conversion, final_cast_check and "
              "tsql_edges.ledger_check in this order, each once, as statements of its body", not wrong, wrong)
    wrong = source_index.order_problems(steps, (("ledger_check", source_index.GENERATOR),), ())
    env.check("tsql._pipeline runs the ledger check before the generator", not wrong, wrong)
    env.check("tsql._pipeline names each edge hook once",
              names.count("elaborate") == 1 and names.count("ledger_check") == 1)


class _Context:
    def __init__(self):
        from tsql_translator import tsql_base
        self.data = {}
        self.refusals = []
        self._error = tsql_base.RefuseError

    def enabled(self, rid):
        return True

    def refuse(self, rid, message=None, node=None, detail=None, **fmt):
        self.refusals.append((rid, detail))
        raise self._error(rid, detail or "", None, None)


def _ledger_refusal(tsql_edges, rc):
    from sqlglot import exp

    from tsql_translator import tsql_base
    try:
        tsql_edges.ledger_check(exp.Select(), rc)
    except tsql_base.RefuseError:
        pass
    return rc.refusals[-1] if rc.refusals else None


def edge_interfaces(env):
    from sqlglot import exp

    from tsql_translator import tsql_binding
    from tsql_translator import tsql_convert
    from tsql_translator import tsql_edges
    from tsql_translator import tsql_owner
    want = [(tsql_edges, "elaborate", ["root", "rc"]), (tsql_edges, "ledger_check", ["root", "rc"]),
            (tsql_binding, "record", ["column", "binding"]), (tsql_binding, "binding_of", ["column", "rc"]),
            (tsql_owner, "owner_scope", ["owner"]), (tsql_owner, "mark", ["node", "depth"])]
    for module, name, parameters in want:
        fn = getattr(module, name, None)
        found = _parameters(fn) if callable(fn) else None
        env.check("%s.%s has the parameters (%s)" % (module.__name__, name, ", ".join(parameters)),
                  found == parameters, found)
    contexts = tsql_convert.EDGE_CONTEXTS
    bad = [c for c in contexts if c not in tsql_convert.SYNTAXES or c not in tsql_convert.SYNTAX_FALLBACK
           or tsql_convert.SYNTAX_FALLBACK[c][0] != c or tsql_convert.SYNTAX_FALLBACK[c][-1] != "cast"]
    env.check("every edge context (%s) is a syntax class whose lookup tries itself first and the cast entry last"
              % ", ".join(contexts), not bad and set(tsql_edges.CONTEXTS) == set(contexts), bad)
    changed = []
    for source, target in (("varchar", "int"), ("int", "tinyint"), ("datetime", "datetime2"), ("varchar", "date"),
                           ("decimal(10,2)", "int"), ("uniqueidentifier", "varchar")):
        for engine in tsql_convert.TARGETS:
            for mode in ("read", "write"):
                cast = tsql_convert.lookup(source, target, engine, mode, "cast")
                for context in contexts:
                    if context in ("edge", "values"):
                        base = tsql_convert.lookup(source, target, engine, mode, "edge")
                    elif context in ("result", "first"):
                        base = tsql_convert.lookup(source, target, engine, mode, "branch")
                    else:
                        base = cast
                    found = tsql_convert.lookup(source, target, engine, mode, context)
                    if found is not base:
                        changed.append((source, target, engine, mode, context))
                own = [s for s in tsql_convert.SHAPES[1:]
                       if (tsql_convert.lookup(source, target, engine, mode, "cast", shape=s) or cast).shape == s]
                for shape in tsql_convert.SHAPES:
                    if not own and tsql_convert.lookup(source, target, engine, mode, "cast", shape=shape) is not cast:
                        changed.append((source, target, engine, mode, "cast", shape))
    env.check("lookup of an edge context, and of a shape with no entries of its own, gives the entry of today",
              not changed, changed[:6])
    rc = _Context()
    env.check("ledger_check refuses a statement whose edge pass did not run (R25 internal)",
              _ledger_refusal(tsql_edges, rc) is not None and rc.refusals[-1][0] == "R25"
              and "internal" in (rc.refusals[-1][1] or ""), rc.refusals)
    rc = _Context()
    root = exp.Select(expressions=[exp.Literal.number(1)])
    tsql_edges.elaborate(root, rc)
    ledger = tsql_edges.ledger_of(rc)
    env.check("elaborate opens an empty ledger, and ledger_check passes it (no signature, no edge)",
              isinstance(ledger, tsql_edges.Ledger) and len(ledger) == 0 and _ledger_refusal(tsql_edges, rc) is None,
              rc.refusals)
    parent = exp.EQ(this=exp.column("a"), expression=exp.column("b"))
    edge = ledger.record(tsql_edges.Edge(parent, "expression", 0, parent.expression, "compare"))
    env.check("ledger_check refuses an edge with no decision", _ledger_refusal(tsql_edges, rc) is not None,
              rc.refusals)
    ledger.decide(edge, "parent", obligation="D14")
    rc.refusals = []
    env.check("ledger_check refuses a parent obligation that no rule discharged",
              _ledger_refusal(tsql_edges, rc) is not None, rc.refusals)
    rc.refusals = []
    env.check("ledger_check passes when the named rule discharged the obligation",
              ledger.discharge(parent, "D14") == 1 and _ledger_refusal(tsql_edges, rc) is None, rc.refusals)
    node = exp.Literal.number(1)
    with tsql_owner.owner_scope("x05_cast_int"):
        marked = tsql_owner.mark(node)
    env.check("owner_scope and mark run (no state, the node comes back)", marked is node)


def allow_shapes(env):
    from tsql_translator import tsql_convert as tc
    family = tc.Conversion("varchar", "int", "postgres", tc.ANY, "cast", "x07_cast_text_int", evidence=("g0",))
    literal = tc.Conversion("varchar", "int", "postgres", tc.ANY, "cast", tc.RECIPE_REFUSE, failure="refuse",
                            copies=0, evidence=("g0",), shape="literal", param_domain="source.length=10|40")
    env.check("an entry of SHAPE_ANY keeps the key of five fields, an entry of a named shape adds the shape",
              family.key == ("varchar", "int", "postgres", tc.ANY, "cast")
              and literal.key == ("varchar", "int", "postgres", tc.ANY, "cast", "literal"), (family.key, literal.key))
    text = tc.allow_text([family, literal], "g0 check", "g0 measurement")
    with tempfile.TemporaryDirectory(prefix="tsqlt-g0-") as tmp:
        path = Path(tmp) / "allow.py"
        path.write_text(text, encoding="utf-8")
        table = tc.load_allow(path)
        env.check("allow_text and load_allow give the entries of a named shape and a parameter domain back",
                  table == {family.key: family, literal.key: literal}, sorted(table))
        old = text.replace("FORMAT = %d" % tc.ALLOW_FORMAT, "FORMAT = 1").replace(
            "FIELDS = %r" % (tc.FIELDS,), "FIELDS = %r" % (tc.FIELDS[:13],)).replace(
            repr(family.row()), repr(family.row()[:13])).replace(repr(literal.row()) + ",\n", "")
        path.write_text(old, encoding="utf-8")
        try:
            loaded = tc.load_allow(path)
        except (ValueError, SyntaxError) as exc:
            loaded = repr(exc)
        env.check("an allowlist of format 1 loads with the default shape",
                  loaded == {family.key: family}, loaded)
        bad = {"bad shape": text.replace("'literal'", "'cell'"),
               "format 1 with 15 fields": text.replace("FORMAT = %d" % tc.ALLOW_FORMAT, "FORMAT = 1"),
               "format 3": text.replace("FORMAT = %d" % tc.ALLOW_FORMAT, "FORMAT = 3")}
        accepted = []
        for name, content in bad.items():
            path.write_text(content, encoding="utf-8")
            try:
                tc.load_allow(path)
                accepted.append(name)
            except (ValueError, SyntaxError):
                pass
        env.check("load_allow refuses an unknown shape, a field list of another format and an unknown format",
                  not accepted, accepted)
    table = {family.key: family, literal.key: literal}
    env.check("lookup of the literal shape finds the entry of that shape, the other shapes find the SHAPE_ANY entry",
              tc.lookup("varchar(40)", "int", "postgres", "read", "cast", table, shape="literal") is literal
              and tc.lookup("varchar(40)", "int", "postgres", "read", "cast", table, shape="column") is family
              and tc.lookup("varchar(40)", "int", "postgres", "read", "cast", table) is family
              and tc.lookup("varchar(40)", "int", "postgres", "read", "compare", table, shape="literal") is literal)


DECIMAL_FORMS = (("SELECT TRY_CAST(99999999999999999999999999999 AS decimal(29,0)) AS v",
                  "99999999999999999999999999999"),
                 ("SELECT CAST('99999999999999999999999999999' AS decimal(29,0)) AS v",
                  "99999999999999999999999999999"),
                 ("SELECT TRY_CAST(9999999999999999999999999999.5 AS decimal(38,10)) AS v",
                  "9999999999999999999999999999.5"))
CONTEXT_FORMS = (("DECLARE @d decimal(38,0) = 99999999999999999999999999999; SELECT @d AS v",
                  "99999999999999999999999999999"),
                 ("DECLARE @d decimal(38,10) = 9999999999999999999999999999.5; SELECT @d AS v",
                  "9999999999999999999999999999.5"))


def decimal_context(env):
    from tsql_translator import tsql
    pipeline, before, seen = tsql._pipeline, getcontext().prec, []

    def reading(text, rc):
        seen.append(getcontext().prec)
        return pipeline(text, rc)
    with env.patched("_pipeline", reading):
        env.translate("SELECT 1 AS v", "postgres")
    env.check("tsql.translate runs the pipeline in localcontext(DecimalContext(prec=DECIMAL_PRECISION))",
              seen == [tsql.DECIMAL_PRECISION] and getcontext().prec == before, (seen, before))
    env.check("tsql.DECIMAL_PRECISION is at least 400", getattr(tsql, "DECIMAL_PRECISION", 0) >= 400,
              getattr(tsql, "DECIMAL_PRECISION", None))

    def results(forms=DECIMAL_FORMS):
        out = []
        for form, value in forms:
            for target in env.targets:
                result = env.translate(form, target)
                out.append((form, target, result.ok and value in result.sql and "NULL" not in result.sql,
                            result.sql if result.ok else result.refusal.message[:160]))
        return out
    found = results()
    wrong = [r for r in found if not r[2]]
    env.check("a constant of 29 significant digits keeps its value in TRY_CAST and CAST to decimal (R2)",
              not wrong, wrong[:3])
    with env.patched("DECIMAL_PRECISION", 28):
        control = results(CONTEXT_FORMS)
    kept = [r for r in control if r[2]]
    env.check("control: with a context of 28 digits the forms that read the Decimal context lose the value (NULL or "
              "a refusal; the target finalizer folds number and text constants exactly)",
              not kept, kept[:3])


CHECKS = [pipeline_hooks, interface_signatures, allow_format, setop_edges_shape, registry, edge_hooks,
          edge_interfaces, allow_shapes, decimal_context, pipeline_order, one_definition, bound_names, import_order,
          patch_controls]
