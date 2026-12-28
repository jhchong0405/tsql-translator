"""The call-site scan of the conversion builders and the type writers of the T-SQL translator, and the generator of
``tsql_owner_sites.py``.

``scan(sources)`` reads every translator module and counts the builder call sites of each kind at each site, with the
names of the run
time (``tsql_owner.site_of``: ``"<file>:<top-level function or class>"``, ``"<file>:<module>"`` for module-level
code and module-level lambdas). A call inside a builder helper (``tsql_owner.HELPERS``) counts at the callers of the
helper, as the run time does. The kinds:

* "cast": a call of ``exp.Cast``, ``exp.TryCast``, ``exp.JSONCast`` (also a class chosen by an expression,
  ``(exp.TryCast if safe else exp.Cast)(..)``), ``exp.cast``, ``cast_to``, ``to_binary`` and ``typed_null``; every
  ``_template`` call and every parse of SQL text (``sqlglot.parse``, ``parse_one``, ``maybe_parse``, ``<parser>.parse``): the
  parser builds a CAST also for ``x::int`` and a typed literal, which no text test sees.
* "type": a call of ``set_type`` (a name or an attribute, any arguments), ``own`` with a type (a third positional
  argument or ``tsql=``), ``typed_null``, ``typed_literal`` with a type (a third positional argument or
  ``tsql_type=``), ``setattr(x, "type", ..)``; a store to ``.type`` or ``._type`` (also in a
  tuple target or an augmented assignment); a write of ``meta["tsql_type"]`` (a subscript store,
  ``meta.update({"tsql_type": ..})``, ``meta.setdefault("tsql_type", ..)``).
* "fn:<NAME>": ``fn(NAME, ..)`` with a target conversion function name (``tsql_owner.CONVERSION_FUNCTIONS``);
  "fn:*" for a name that is not a constant (each constant of a conditional name counts on its own).
* "date": a ``DateSql``, ``DateText`` or ``DateStyle`` built by its class or by ``_node`` (a ``_node`` call with
  a type is also of the kind "type": the helper sets it).
* "text": a string constant that holds a target conversion (``CAST(``, a conversion function name with ``(``)
  outside a docstring: the text pieces of the D rules and the template texts (a static kind only).

``tsql_owner_sites.BUILDERS`` holds the scan of the reviewed head ({kind: {site: count}}): the run time accepts a
site of its kind (``tsql_owner.owned``), and ``gl.owner_registry`` fails on a new site, a site with more calls than
reviewed, or a stale entry, with the difference. ``FINAL_CLASSES`` and ``FINAL_FUNCTIONS`` (``classes``) are the
node-class whitelist of the final tree for each target: the classes and the function names of the user's nodes
that may reach the generator as they were parsed (the classes of the corpus statements that a target translates, of
the function catalogue ``ga.FUNCTIONS`` and of the rule modules; not of the typing modules ``TYPING_FILES``). The function names are strict: a name that the user wrote reaches a target as written only when it is a
T-SQL name (``tsql_dialects.SQLSERVER_FUNCTIONS``, measured on SQL Server) of the corpus statements that the target
translates, of that catalogue or of ``ga.NATIVE_SAME`` for that target. The names that the rule modules write
(their upper-case name constants) are the separate list ``RULE_FUNCTIONS``: the final check reads it only for a
node of the user's statement that a rule renamed.

usage: python -I -B tests/static_checks/owner_scan.py [--write] [--no-classes]
   (a Python with sqlglot 30.23.0; --write rewrites tsql_owner_sites.py, else the difference is printed;
   --no-classes keeps the whitelist of the current file)
"""

import argparse
import ast
import json
import re
import sys
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parents[2]
PACKAGE = "tsql_translator"
SITES_FILE = "tsql_owner_sites.py"
SKIP_FILES = frozenset({"tsql_owner.py", SITES_FILE})
TYPING_FILES = frozenset({"tsql_edges.py", "tsql_changes.py", "tsql_binding.py", "tsql_convert.py", "tsql_schema.py"})
MODULE_FILE = re.compile(r"^tsql(_[A-Za-z0-9_]+)?\.py$")
CAST_CLASSES = frozenset({"Cast", "TryCast", "JSONCast"})
DATE_CLASSES = frozenset({"DateSql", "DateText", "DateStyle"})
NODE_MODULES = frozenset({"tsql_expr", "tsql_nodes"})
DATE_NODE_MODULES = frozenset({"tsql_dates", "tsql_date_nodes"})
KINDS_ORDER = ("cast", "type", "date", "text")
NAME_CONSTANT = re.compile(r"^[A-Z][A-Z0-9_]{2,}$")
RULE_ID = re.compile(r"^[A-Z]{1,2}[0-9]{2}(_[A-Z0-9_]*)?$")
MEASURED_PREFIX = "SQLSERVER_"


def _on_path(tool_dir=TOOL_DIR):
    if str(tool_dir) not in sys.path:
        sys.path.insert(0, str(tool_dir))


def _helpers():
    _on_path()
    from tsql_translator import tsql_owner
    return tsql_owner.HELPERS, tsql_owner.CONVERSION_FUNCTIONS


def module_files(tool_dir=TOOL_DIR):
    """The translator modules of ``tool_dir`` (``tsql*.py``, not the owner module and its data)."""
    return sorted(p.name for p in (Path(tool_dir) / PACKAGE).glob("tsql*.py") if MODULE_FILE.match(p.name)
                  and p.name not in SKIP_FILES)


def _name(func):
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _constants(node):
    """The string constants of a name argument: a constant, or each branch of a conditional; None in the list for a
    part that is not a constant."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.IfExp):
        return _constants(node.body) + _constants(node.orelse)
    return [None]


def _text_of(node):
    """The text of a string argument when it is a constant (also a constant % values or a conditional of
    constants: each constant part), else None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        return _text_of(node.left)
    if isinstance(node, ast.IfExp):
        body, orelse = _text_of(node.body), _text_of(node.orelse)
        return None if body is None or orelse is None else body + " " + orelse
    return None


def _store_targets(node):
    targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(
        node, (ast.AugAssign, ast.AnnAssign)) else []
    out = []
    while targets:
        target = targets.pop()
        if isinstance(target, (ast.Tuple, ast.List)):
            targets.extend(target.elts)
        elif isinstance(target, ast.Starred):
            targets.append(target.value)
        else:
            out.append(target)
    return out


def _is_meta(node):
    return isinstance(node, ast.Attribute) and node.attr in ("meta", "_meta")


def _conversion_text(conversions):
    names = "|".join(sorted(conversions))
    return re.compile(r"\bCAST\s*\(|\b(%s)\s*\(" % names, re.I)


def _typed_argument(call, index, keyword):
    """True when ``call`` passes a type (not the constant None) as its positional argument ``index`` or as the
    keyword ``keyword``."""
    values = list(call.args[index:index + 1]) + [k.value for k in call.keywords if k.arg == keyword]
    return any(not (isinstance(v, ast.Constant) and v.value is None) for v in values)


def _constant_flag(node):
    return bool(node.value) if isinstance(node, ast.Constant) else None


def call_kinds(call, conversions):
    """The builder kinds of one call node (a list: a call can be of two kinds)."""
    func = call.func
    name = _name(func)
    kinds = []
    if any(isinstance(n, ast.Attribute) and n.attr in CAST_CLASSES for n in ast.walk(func)):
        kinds.append("cast")
    elif isinstance(func, ast.Attribute) and func.attr == "cast" and isinstance(func.value, ast.Name) \
            and func.value.id in ("exp", "expressions", "sqlglot"):
        kinds.append("cast")
    elif name in ("cast_to", "typed_null"):
        kinds.append("cast")
    elif name == "_template" or name in ("parse_one", "maybe_parse") or (
            name == "parse" and isinstance(func, ast.Attribute) and (
                (isinstance(func.value, ast.Name) and func.value.id == "sqlglot") or isinstance(func.value, ast.Call))):
        kinds.append("cast")
    if name in ("set_type", "typed_null"):
        kinds.append("type")
    elif name == "own" and (isinstance(func, ast.Name) or (isinstance(func.value, ast.Name)
                                                         and func.value.id in NODE_MODULES)):
        if _typed_argument(call, 2, "tsql"):
            kinds.append("type")
    elif name == "typed_literal" and _typed_argument(call, 2, "tsql_type"):
        kinds.append("type")
    elif name == "setattr" and len(call.args) >= 2 and isinstance(call.args[1], ast.Constant) \
            and call.args[1].value in ("type", "_type"):
        kinds.append("type")
    elif name in ("update", "setdefault", "__setitem__") and isinstance(func, ast.Attribute) and _is_meta(func.value):
        keys = []
        for arg in call.args[:1]:
            if isinstance(arg, ast.Dict):
                keys.extend(k.value for k in arg.keys if isinstance(k, ast.Constant))
            elif isinstance(arg, ast.Constant):
                keys.append(arg.value)
            else:
                keys.append(None)
        keys.extend(k.arg for k in call.keywords)
        if "tsql_type" in keys or (name == "update" and None in keys):
            kinds.append("type")
    if name == "fn" and (isinstance(func, ast.Name) or (isinstance(func.value, ast.Name)
                                                       and func.value.id in NODE_MODULES)) and call.args:
        for text in _constants(call.args[0]):
            if text is None:
                kinds.append("fn:*")
            elif text.upper() in conversions:
                kinds.append("fn:%s" % text.upper())
    if name == "to_binary":
        reals = [_constant_flag(v) for v in call.args[2:3] + [k.value for k in call.keywords if k.arg == "real"]]
        kinds.append("cast")
        if reals != [True]:
            kinds.append("fn:TO_BINARY_DOUBLE")
        if reals not in ([], [False]):
            kinds.append("fn:TO_BINARY_FLOAT")
    if name in DATE_CLASSES:
        kinds.append("date")
    elif name == "_node" and (isinstance(func, ast.Name) or (isinstance(func.value, ast.Name)
                                                            and func.value.id in DATE_NODE_MODULES)):
        kinds.append("date")
        if (len(call.args) >= 2 and not (isinstance(call.args[1], ast.Constant) and call.args[1].value is None)) \
                or any(k.arg == "dtype" for k in call.keywords):
            kinds.append("type")
    return kinds


def store_kinds(node):
    """The type kinds of one assignment node: a store to ``.type`` / ``._type`` or to ``meta["tsql_type"]``."""
    out = []
    for target in _store_targets(node):
        if isinstance(target, ast.Attribute) and target.attr in ("type", "_type"):
            out.append("type")
        elif isinstance(target, ast.Subscript) and _is_meta(target.value) and isinstance(target.slice, ast.Constant) \
                and target.slice.value == "tsql_type":
            out.append("type")
    return out


def _docstrings(tree):
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
                    and isinstance(first.value.value, str):
                found.add(id(first.value))
    return found


def scan_tree(file_name, tree, helpers, conversions):
    """{kind: {site: count}} of one module ``tree`` (see the module text)."""
    out = {}
    docs = _docstrings(tree)
    text_re = _conversion_text(conversions)

    def add(kind, site):
        out.setdefault(kind, {})
        out[kind][site] = out[kind].get(site, 0) + 1

    def visit(node, top):
        for child in ast.iter_child_nodes(node):
            child_top = top
            if top is None and isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                child_top = child.name
            if child_top is not None and (file_name, child_top) in helpers:
                continue
            site = "%s:%s" % (file_name, child_top or "<module>")
            if isinstance(child, ast.Call):
                for kind in call_kinds(child, conversions):
                    add(kind, site)
            elif isinstance(child, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                for kind in store_kinds(child):
                    add(kind, site)
            elif isinstance(child, ast.Constant) and isinstance(child.value, str) and id(child) not in docs \
                    and text_re.search(child.value):
                add("text", site)
            visit(child, child_top)
    visit(tree, None)
    return out


def scan(sources, helpers=None, conversions=None):
    """{kind: {site: count}} of the modules ``sources`` ({file name: text, or an ``ast`` module})."""
    if helpers is None or conversions is None:
        found_helpers, found_conversions = _helpers()
        helpers = found_helpers if helpers is None else helpers
        conversions = found_conversions if conversions is None else conversions
    out = {}
    for file_name, source in sorted(sources.items()):
        tree = source if isinstance(source, ast.AST) else ast.parse(source, filename=file_name)
        for kind, sites in scan_tree(file_name, tree, helpers, conversions).items():
            bucket = out.setdefault(kind, {})
            for site, count in sites.items():
                bucket[site] = bucket.get(site, 0) + count
    return out


def scan_dir(tool_dir=TOOL_DIR):
    return scan({name: (Path(tool_dir) / PACKAGE / name).read_text(encoding="utf-8") for name in module_files(tool_dir)})


def difference(found, frozen):
    """[(kind, site, frozen count, found count)] of the sites whose count changed, new and stale sites included."""
    out = []
    for kind in sorted(set(found) | set(frozen)):
        a, b = frozen.get(kind, {}), found.get(kind, {})
        for site in sorted(set(a) | set(b)):
            if a.get(site, 0) != b.get(site, 0):
                out.append((kind, site, a.get(site, 0), b.get(site, 0)))
    return out


def corpus_parses(tool_dir=TOOL_DIR):
    """(case, parsed statement or None, own) of the corpus statements: the translator's own pre-pass and parse (P2 and
    P3, no rule and no translation; ``own`` is True), else SQLGlot's T-SQL parser for a text that the pre-pass
    refuses."""
    _on_path(tool_dir)
    import sqlglot
    from sqlglot.errors import ErrorLevel

    from tsql_translator import tsql
    from tsql_translator import tsql_batch
    from tsql_translator import tsql_base
    from tsql_translator import tsql_dialects
    for path in sorted((Path(tool_dir) / "tests" / "tsql_corpus").glob("*.json")):
        if path.name.startswith("schema_"):
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        for case in doc.get("cases", ()):
            text = case.get("tsql")
            if not isinstance(text, str) or not text.strip():
                continue
            rc = tsql_base.RuleContext("postgres", case.get("mode") or "read", tsql.Options(), None)
            own = True
            try:
                trees = [tree for _, tree in tsql_batch.parse(tsql_batch.prepass(text, rc), rc)]
            except Exception:
                trees, own = [], False
                for batch in re.split(r"(?im)^\s*GO\s*$", text):
                    try:
                        trees.extend(sqlglot.parse(batch, read=tsql_dialects.TsqlX, error_level=ErrorLevel.IGNORE))
                    except Exception:
                        continue
            for tree in trees or [None]:
                yield case, tree, own


def translated(case, target):
    expect = (case.get("expect") or {}).get(target) or {}
    return not expect.get("refuse")


def _code_classes(tool_dir):
    """The SQLGlot expression classes that the rule modules name (``exp.<Class>``), its own expression classes, and
    the uppercase name constants of the modules (the function names that the rules know). The typing, binding and
    catalogue modules (``TYPING_FILES``: the edge pass names the classes that it types or lets through, not a target
    form) give no class and no name; the module-level tables of the names that SQL Server has are T-SQL names, not
    names that a rule writes, and give no name."""
    from sqlglot import exp
    classes, names = set(), set()
    for name in module_files(tool_dir):
        if name in TYPING_FILES:
            continue
        tree = ast.parse((Path(tool_dir) / PACKAGE / name).read_text(encoding="utf-8"))
        measured = set()
        for statement in tree.body:
            if isinstance(statement, ast.Assign) and any(isinstance(t, ast.Name) and t.id.startswith(MEASURED_PREFIX)
                                                         for t in statement.targets):
                measured.update(id(n) for n in ast.walk(statement))
        for node in ast.walk(tree):
            if id(node) in measured:
                continue
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "exp":
                cls = getattr(exp, node.attr, None)
                if isinstance(cls, type) and issubclass(cls, exp.Expr):
                    classes.add(cls.__name__)
            elif isinstance(node, ast.ClassDef) and any(_name(b) in ("Expression", "Func", "Expr") for b in node.bases):
                classes.add(node.name)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and NAME_CONSTANT.match(node.value) \
                    and not RULE_ID.match(node.value):
                names.add(node.value)
    return classes, names


def _ga_lists(tool_dir):
    """(the calls of FUNCTIONS, {target: names} of NATIVE_SAME) of ga.py, read without importing it."""
    tree = ast.parse((Path(tool_dir) / "tests" / "static_checks" / "ga.py").read_text(encoding="utf-8"))
    calls, native = [], {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id == "FUNCTIONS":
                calls = [entry[1] for entry in ast.literal_eval(node.value)]
            elif node.targets[0].id == "NATIVE_SAME":
                native = {key.value: set(ast.literal_eval(value.args[0]))
                          for key, value in zip(node.value.keys, node.value.values)}
    return calls, native


def _user_anonymous(tree):
    """The names of the function calls of a parsed statement that SQLGlot keeps as exp.Anonymous, outside a
    schema-qualified call (a user function) and a table source."""
    from sqlglot import exp
    out = set()
    for node in tree.find_all(exp.Anonymous):
        if isinstance(node.parent, (exp.Dot, exp.Table)):
            continue
        out.add((node.name or "").upper())
    return out


def classes(tool_dir=TOOL_DIR):
    """({target: class names}, {target: function names}, {target: rule names}): the node-class whitelist of the final
    tree (see the module text). A class is allowed on a target when a corpus statement that the target translates has
    it (its T-SQL parse), when the function catalogue ``ga.FUNCTIONS`` has it, or when the translator modules name it.
    A function name that the user wrote is allowed on a target when it is a T-SQL name
    (``tsql_dialects.SQLSERVER_FUNCTIONS``) of such a corpus statement, of that catalogue or of ``ga.NATIVE_SAME`` for
    the target; the names that the translator modules write are the third table (``RULE_FUNCTIONS``), for a user node
    that a rule renamed."""
    import sqlglot

    from tsql_translator import tsql_dialects
    from tsql_translator.tsql_owner import CONVERSION_FUNCTIONS
    code_classes, code_names = _code_classes(tool_dir)
    ga_calls, native = _ga_lists(tool_dir)
    targets = ("oracle", "postgres")
    final_classes = {t: set(code_classes) for t in targets}
    final_names = {t: set(native.get(t, set())) for t in targets}
    rule_names = {t: set(code_names) - CONVERSION_FUNCTIONS for t in targets}
    for call in ga_calls:
        tree = sqlglot.parse_one("SELECT %s AS k FROM w_matrix" % call, read=tsql_dialects.TsqlX)
        for target in targets:
            final_classes[target].update(type(n).__name__ for n in tree.walk())
            final_names[target].update(_user_anonymous(tree))
    for case, tree, _ in corpus_parses(tool_dir):
        for target in targets if tree is not None else ():
            if translated(case, target):
                final_classes[target].update(type(n).__name__ for n in tree.walk())
                final_names[target].update(_user_anonymous(tree))
    return ({t: frozenset(v) for t, v in final_classes.items()},
            {t: frozenset(v & tsql_dialects.SQLSERVER_FUNCTIONS) for t, v in final_names.items()},
            {t: frozenset(v) for t, v in rule_names.items()})


def _set_text(values, indent):
    items = sorted(values)
    lines, line = [], indent
    for item in items:
        piece = "%r, " % item
        if len(line) + len(piece) > 118:
            lines.append(line.rstrip())
            line = indent
        line += piece
    if line.strip():
        lines.append(line.rstrip())
    return "\n".join(lines)


def sites_text(builders, final_classes, final_functions, rule_functions):
    """The text of ``tsql_owner_sites.py``."""
    out = ['"""The reviewed builder sites and the final-tree whitelist of the T-SQL translator, generated by',
           '``python -I -B tests/static_checks/owner_scan.py --write``: do not edit it by hand. Regenerate it after a',
           'change of the translator modules and review the difference of the file.',
           '',
           '``BUILDERS``: {kind: {site: the number of builder calls at the site}} (``owner_scan.scan``);',
           '``tsql_owner.owned`` accepts a site of its kind, and ``gl.owner_registry`` compares the counts with a new',
           'scan. ``FINAL_CLASSES`` and ``FINAL_FUNCTIONS``: {target: the expression class names and the T-SQL',
           'function names of the user\'s nodes that may reach the generator as written}; ``RULE_FUNCTIONS``: {target:',
           'the function names that the rule modules write, for a user node that a rule renamed}',
           '(``owner_scan.classes``).', '"""', '',
           'BUILDERS = {']
    for kind in sorted(builders, key=lambda k: (KINDS_ORDER.index(k) if k in KINDS_ORDER else len(KINDS_ORDER), k)):
        out.append("    %r: {" % kind)
        for site in sorted(builders[kind]):
            out.append("        %r: %d," % (site, builders[kind][site]))
        out.append("    },")
    out.append("}")
    for name, table in (("FINAL_CLASSES", final_classes), ("FINAL_FUNCTIONS", final_functions),
                        ("RULE_FUNCTIONS", rule_functions)):
        out.append("%s = {" % name)
        for target in sorted(table):
            out.append("    %r: frozenset({" % target)
            out.append(_set_text(table[target], " " * 8))
            out.append("    }),")
        out.append("}")
    return "\n".join(out) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--no-classes", action="store_true")
    args = parser.parse_args(argv)
    _on_path()
    from tsql_translator import tsql_owner_sites
    found = scan_dir()
    old_rules = getattr(tsql_owner_sites, "RULE_FUNCTIONS", {})
    if args.no_classes:
        final_classes, final_functions = tsql_owner_sites.FINAL_CLASSES, tsql_owner_sites.FINAL_FUNCTIONS
        rule_functions = old_rules
    else:
        final_classes, final_functions, rule_functions = classes()
    changes = difference(found, tsql_owner_sites.BUILDERS)
    for kind, site, before, after in changes:
        print("%-12s %-60s %d -> %d" % (kind, site, before, after))
    for name, old, new in (("FINAL_CLASSES", tsql_owner_sites.FINAL_CLASSES, final_classes),
                           ("FINAL_FUNCTIONS", tsql_owner_sites.FINAL_FUNCTIONS, final_functions),
                           ("RULE_FUNCTIONS", old_rules, rule_functions)):
        for target in sorted(set(old) | set(new)):
            added = sorted(set(new.get(target, ())) - set(old.get(target, ())))
            gone = sorted(set(old.get(target, ())) - set(new.get(target, ())))
            if added or gone:
                print("%s %s: +%s -%s" % (name, target, added, gone))
    if args.write:
        (TOOL_DIR / PACKAGE / SITES_FILE).write_text(sites_text(found, final_classes, final_functions, rule_functions),
                                           encoding="utf-8")
        print("wrote %s (%d kinds, %d sites)" % (SITES_FILE, len(found), sum(len(v) for v in found.values())))
    print("%d site change(s)" % len(changes))
    return 0


if __name__ == "__main__":
    sys.exit(main())
