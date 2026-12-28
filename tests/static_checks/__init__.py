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
  ``source_index.function(name)`` finds a function of the translator in the one module that defines it.
* ``env.patched(name, new, module=None, called=True)`` a context manager that puts ``new`` in the place of the object
  ``name`` in every module and rule list that binds it, and ``env.counted(name)`` the same with the object itself:
  the value has the number of ``calls``. A patch that nothing calls is a FAIL, but with ``called=False``.
* ``env.schema(category, target, name="fixture")`` a catalogue of the corpus (``schema_fixture.json`` per category;
  ``oracle_subset`` and ``pg_subset`` for the schemas cases) and ``env.translate(text, target, mode="read",
  category="dml", options=None, disabled=(), schema=None)`` one in-process translation with it.

A check never runs an engine, a database or a server, and restores in a ``finally`` what it patches. A check that
raises, or that records no fact (``env.check`` or ``env.not_run``), is a FAIL of its own (the other checks still run).
"""

import importlib
import json
import sys
import traceback
from pathlib import Path

from . import helpers
from . import source_index

GROUPS = ("g0", "ga", "gb", "gc", "gd", "ge", "gf", "gg", "gh", "gr", "gt", "gv", "gm", "gl", "gx", "gy", "gz", "gj", "gk", "gn", "gp",
          "gu", "gq", "gw", "gs", "i1", "i2", "i3", "i4", "i5", "i6", "im", "i7", "i8", "ix", "i9", "i10", "j1", "j2", "k1", "l1", "m1", "p1", "q1", "r1", "s1",
          "one_home")
TOOL_DIR = Path(__file__).resolve().parents[2]
CORPUS = TOOL_DIR / "tests" / "tsql_corpus"
for _path in (TOOL_DIR / "tests" / "engines", TOOL_DIR / "tools", TOOL_DIR / "tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
TARGETS = ("oracle", "postgres")
_SCHEMAS = {}
NOT_RUN = []


class Env:
    """What a check function sees (see the module text)."""

    def __init__(self, check, group=None):
        self._check = check
        self.group = group
        self.tool_dir = TOOL_DIR
        self.corpus = CORPUS
        self.targets = TARGETS
        self.records = 0

    def for_group(self, group):
        return Env(self._check, group)

    def check(self, name, ok, detail=""):
        prefix = "B static %s: " % self.group if self.group else "B static: "
        self.records += 1
        return self._check(prefix + name, bool(ok), detail)

    def not_run(self, name, reason):
        prefix = "B static %s: " % self.group if self.group else "B static: "
        self.records += 1
        NOT_RUN.append(prefix + name)
        print("NOT RUN  %s%s  -- %s" % (prefix, name, reason))

    def source(self, file_name):
        return source_index.text_of(file_name)

    def tree(self, file_name):
        return source_index.tree_of(file_name)

    def function(self, file_name, name):
        return source_index.function(name, file_name)

    def patched(self, name, new=helpers.KEEP, module=None, called=True):
        return helpers.patched(name, new, module, self.check, called)

    def counted(self, name, module=None, called=True):
        return helpers.counted(name, module, self.check, called)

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
            own = env.for_group(group)
            try:
                fn(own)
            except Exception:
                own.check("%s ran to its end" % fn.__name__, False, traceback.format_exc()[-600:])
            if not own.records:
                own.check("%s records a check" % fn.__name__, False)
    return count
