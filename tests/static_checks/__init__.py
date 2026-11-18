"""Static checks of the translator source, one module per group (no engine, no database).

``check_tsql.py`` part b runs every group in ``GROUPS`` order through ``run(check)``, with its ``check`` function. A
group runs alone with ``python -I -B tests/static_checks/run.py <group> ..`` (a Python with sqlglot 30.23.0
and this package): no engine, no database.

The contract of a group module: a module-level list
``CHECKS`` of functions ``fn(env)``, each run once, in list order. ``env`` is an ``Env``:

* ``env.check(name, ok, detail="")`` records one fact.
* ``env.not_run(name, reason)`` names a fact that this environment cannot check (a module that is not installed): it
  prints "NOT RUN  <name>  -- <reason>" and adds the name to ``NOT_RUN``; it is no PASS and no FAIL, and the summary
  of ``run.py`` and of ``check_tsql.py`` counts it.
* ``env.tool_dir`` (the repository root), ``env.corpus`` (``tests/tsql_corpus``), ``env.targets``.
* ``env.source(file_name)`` the text of a repository file (a translator module ``tsql*.py`` is read from the
  package folder ``tsql_translator``), ``env.tree(file_name)`` its ``ast`` module and
  ``env.function(file_name, name)`` the ``ast`` node of a function of it (also a function inside ``if AVAILABLE:``
  of ``tsql.py`` or inside a class), or None: for the owner checks (which function reads or writes a fact).
* ``env.schema(category, target, name="fixture")`` a catalogue of the corpus (``schema_fixture.json`` per category;
  ``oracle_subset`` and ``pg_subset`` for the schemas cases) and ``env.translate(text, target, mode="read",
  category="dml", options=None, disabled=(), schema=None)`` one in-process translation with it.

A check never runs an engine, a database or a server, and restores in a ``finally`` what it patches. A check that
raises is a FAIL of its own (the other checks still run).
"""

import ast
import importlib
import json
import sys
import traceback
from pathlib import Path

GROUPS = ("g0", "ga", "gb", "gc", "gd", "ge", "gf", "gg", "gh", "gr", "gt", "gv", "gm", "gl", "gx", "gy", "gz", "gj", "gk", "gn", "gp",
          "gu", "gq", "gw", "gs", "i1", "i2", "i3", "i4", "i5", "i6", "im", "i7", "i8", "ix", "i9", "i10", "j1", "j2", "k1", "l1", "m1", "p1", "q1", "r1", "s1")
TOOL_DIR = Path(__file__).resolve().parents[2]
PACKAGE_DIR = TOOL_DIR / "tsql_translator"
CORPUS = TOOL_DIR / "tests" / "tsql_corpus"
for _path in (TOOL_DIR / "tests" / "engines", TOOL_DIR / "tools", TOOL_DIR / "tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))


def repo_path(file_name):
    """The path of a repository file; a bare translator module name (``tsql_expr.py``) is in the package folder."""
    if "/" not in str(file_name) and str(file_name).startswith("tsql") and (PACKAGE_DIR / file_name).exists():
        return PACKAGE_DIR / file_name
    return TOOL_DIR / file_name
TARGETS = ("oracle", "postgres")
_SCHEMAS = {}
_TREES = {}
NOT_RUN = []


class Env:
    """What a check function sees (see the module text)."""

    def __init__(self, check, group=None):
        self._check = check
        self.group = group
        self.tool_dir = TOOL_DIR
        self.corpus = CORPUS
        self.targets = TARGETS

    def for_group(self, group):
        return Env(self._check, group)

    def check(self, name, ok, detail=""):
        prefix = "B static %s: " % self.group if self.group else "B static: "
        return self._check(prefix + name, bool(ok), detail)

    def not_run(self, name, reason):
        prefix = "B static %s: " % self.group if self.group else "B static: "
        NOT_RUN.append(prefix + name)
        print("NOT RUN  %s%s  -- %s" % (prefix, name, reason))

    def source(self, file_name):
        return repo_path(file_name).read_text(encoding="utf-8")

    def tree(self, file_name):
        tree = _TREES.get(file_name)
        if tree is None:
            tree = _TREES[file_name] = ast.parse(self.source(file_name), filename=file_name)
        return tree

    def function(self, file_name, name):
        for node in ast.walk(self.tree(file_name)):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
                return node
        return None

    def schema(self, category, target, name="fixture"):
        key = (name, category, target)
        if key not in _SCHEMAS:
            from tsql_translator import tsql_schema
            if name == "fixture":
                with open(self.corpus / "schema_fixture.json", encoding="utf-8") as handle:
                    doc = json.load(handle)["catalogues"][category][target]
            else:
                with open(self.corpus / ("schema_%s.json" % name), encoding="utf-8") as handle:
                    doc = json.load(handle)
            _SCHEMAS[key] = tsql_schema.build(doc)
        return _SCHEMAS[key]

    def translate(self, text, target, mode="read", category="dml", options=None, disabled=(), schema=None):
        from tsql_translator import tsql
        schema = schema if schema is not None else self.schema(category, target)
        context = tsql.Context(target=target, mode=mode, schema=schema, options=options or odoo_options(schema))
        return tsql.translate(text, context, _disabled=frozenset(disabled))


def odoo_options(schema):
    """The options of a check translation: the Odoo profile for a catalogue with Odoo flags (the checks of the Odoo
    rules), else the defaults."""
    from tsql_translator import tsql, tsql_schema
    doc = getattr(schema, "document", None)
    return tsql.Options(profile="odoo") if doc and tsql_schema.has_odoo_flags(doc) else tsql.Options()


def checks(groups=GROUPS):
    """[(group, check function)] of ``groups``, in group order and list order."""
    out = []
    for group in groups:
        module = importlib.import_module("%s.%s" % (__name__, group))
        out.extend((group, fn) for fn in getattr(module, "CHECKS", ()))
    return out


def run(check, groups=GROUPS):
    """Run the checks of ``groups`` with ``check(name, ok, detail)``; returns the number of check functions run."""
    env = Env(check)
    count = 0
    for group in groups:
        try:
            found = checks((group,))
        except Exception:
            env.for_group(group).check("the module %s.py loads" % group, False, traceback.format_exc()[-600:])
            continue
        for _, fn in found:
            count += 1
            try:
                fn(env.for_group(group))
            except Exception:
                env.for_group(group).check("%s ran to its end" % fn.__name__, False, traceback.format_exc()[-600:])
    return count
