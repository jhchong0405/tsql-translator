"""Static checks that each shared fact of the package has one home.

* ``message_tables``: the text of a refusal or a warning comes from the tables of ``tsql_codes`` (docs/codes.md is made
  from them). ``INLINE_TEXTS`` holds the functions that pass on the text of their caller: another one fails, and so
  does an entry that is gone.
* ``plain_texts``: no text of the package names a rule id; the codes R.. and W.. are for the user.
* ``shared_helpers``: no two modules have a function with the same body, and no module defines a name of the shared
  modules (``SHARED``) again; ``SECOND_DEFINITIONS`` holds the names that mean another thing there.
* ``engine_constants``: ``tsql_convert`` and ``tsql_base`` import nothing of the public contract, so their targets and
  modes are compared with those of ``_contract``.
* ``named_files``: each file that a docstring of the package, the tests or the tools names is in the repository;
  ``MISSING_FILES`` holds the names of files that are not in it on purpose.
"""

import ast
import copy
import re

from . import source_index

TABLES = frozenset({"REFUSALS", "REFUSAL_VARIANTS", "WARNINGS", "WARNING_VARIANTS"})
CODE = re.compile(r"^[RW]\d\d$")
TEXT_KEYWORDS = {"refuse": "message", "refusal_at": "message", "RefuseError": "message", "warn": "text"}
INLINE_TEXTS = {"tsql_batch.py": {"_Scan": 1}, "tsql_variables.py": {"_assign": 1}}
RULE_ID = re.compile(r"\b(?![RW]\d)[A-Z]\d\d\b")
CONVERSION_DATA = ("tsql_convert.py", "tsql_convert_allow.py")
SHARED = ("_contract.py", "tsql_base.py", "tsql_codes.py", "tsql_nodes.py")
SECOND_DEFINITIONS = {
    ("BINARY_TYPES", "tsql_literals.py"): "the types of a binary literal, without rowversion",
    ("DBL_MIN", "tsql_facts.py"): "the exact value; tsql_nodes has the text of the SQL",
    ("Context", "embed.py"): "the stand-in without SQLGlot",
    ("INT_RANK", "tsql_convert.py"): "by type name; tsql_nodes ranks the SQLGlot types",
    ("MODES", "tsql_convert.py"): "compared by engine_constants",
    ("Note", "__init__.py"): "the public class",
    ("Options", "embed.py"): "the stand-in without SQLGlot",
    ("TARGETS", "tsql_base.py"): "compared by engine_constants",
    ("TARGETS", "tsql_convert.py"): "compared by engine_constants",
    ("Translation", "__init__.py"): "the public class",
    ("_ident", "tsql_writes.py"): "a name that is never quoted",
}
FILE_NAME = re.compile(r"(?<![\w*<>{}$%./-])((?:[\w-]+/)*[\w.-]*\w\.(?:py|jsonl|json|md|sql|sh|yml|toml|txt))\b"
                       r"(?![\w*(])")
PLACEHOLDERS = frozenset({"FILE.json", "FILE.md", "result.sql"})
MISSING_FILES = frozenset()
FOLDERS = ("tsql_translator", "tests", "tools", "docs", ".github")


def _in_tables(node):
    if isinstance(node, ast.Constant):
        return node.value is None
    if isinstance(node, ast.Subscript):
        return isinstance(node.value, ast.Name) and node.value.id in TABLES
    if isinstance(node, ast.IfExp):
        return _in_tables(node.body) and _in_tables(node.orelse)
    if isinstance(node, ast.BinOp):
        return _in_tables(node.left) and (isinstance(node.op, ast.Mod) or _in_tables(node.right))
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format" \
        and _in_tables(node.func.value)


def _text_of(call):
    name = getattr(call.func, "attr", getattr(call.func, "id", None))
    if name not in TEXT_KEYWORDS:
        return None
    given = [k.value for k in call.keywords if k.arg == TEXT_KEYWORDS[name]]
    code = next((i for i, a in enumerate(call.args) if isinstance(a, ast.Constant) and CODE.match(str(a.value))), 0)
    if name != "warn":
        given += call.args[code + 1:code + 2]
    return given[0] if given else None


def inline_texts(tree):
    """{function: the number of its refusals and warnings whose text is not of the tables}."""
    out = {}
    for statement in source_index.top_level(tree.body):
        for call in ast.walk(statement) if isinstance(statement, source_index.DEFINITIONS) else ():
            text = _text_of(call) if isinstance(call, ast.Call) else None
            if text is not None and not _in_tables(text):
                out[statement.name] = out.get(statement.name, 0) + 1
    return out


def message_tables(env):
    found = {(file, function): count for file in source_index.files() if file != "tsql_base.py"
             for function, count in inline_texts(source_index.tree_of(file)).items()}
    known = {(file, function): count for file, functions in INLINE_TEXTS.items()
             for function, count in functions.items()}
    new = sorted("%s:%s (%d)" % (*site, count) for site, count in found.items() if count > known.get(site, 0))
    env.check("every refusal and warning text comes from the tables of tsql_codes (the functions of INLINE_TEXTS still "
              "write their own)", not new, new)
    stale = sorted("%s:%s (%d)" % (*site, count) for site, count in known.items() if found.get(site, 0) < count)
    env.check("INLINE_TEXTS is current", not stale, stale)
    control = ast.parse(
        "def a(rc, scan):\n rc.refuse('R41')\n scan.refuse(1, 'R16')\n rc.refuse('R06', REFUSAL_VARIANTS['R06_x'])\n"
        " rc.warn('W01', text=WARNING_VARIANTS[v].format(column=c))\n rc.refuse('R25', detail='x')\n"
        "def b(rc):\n rc.refuse('R50', 'a text')\ndef c(rc):\n rc.warn('W25', text=NO_ORDER)\n"
        "def d(scan):\n scan.refuse(1, 'R04', message=TEXT % 1)\n"
        "def e(rc):\n rc.refuse('R41', None if rc.oracle else 'x')\n")
    env.check("control: a text of the call and a constant of the module are found, a text of the tables is not",
              inline_texts(control) == {"b": 1, "c": 1, "d": 1, "e": 1}, inline_texts(control))


def rule_texts(tree):
    """[(line, text)] of the texts of ``tree`` that name a rule id: a string of more than one word, no docstring."""
    texts = {id(node.body[0].value) for node in ast.walk(tree)
             if isinstance(node, (ast.Module, *source_index.DEFINITIONS)) and ast.get_docstring(node) is not None}
    return [(node.lineno, node.value[:80]) for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in texts
            and " " in node.value.strip() and RULE_ID.search(node.value)]


def plain_texts(env):
    from tsql_translator import tsql_convert
    found = [(file, *text) for file in source_index.files() if file not in CONVERSION_DATA
             for text in rule_texts(source_index.tree_of(file))]
    found += sorted({("the conversion table", entry.validation) for entry in tsql_convert.CONVERSIONS.values()
                     if entry.recipe == tsql_convert.RECIPE_REFUSE and RULE_ID.search(entry.validation)})
    env.check("no text of a message names a rule id (only the codes R.. and W..)", not found, found[:8])
    control = ast.parse("def f(rc):\n    'the text of X09'\n    rc.refuse('R25', detail='needs rule Q02')\n"
                        "    rc.warn('W19', text='R19 and W19 are codes')\n    return 'X09'\n")
    env.check("control: a text that names a rule id is found, a docstring, a code and a bare id are not",
              rule_texts(control) == [(3, "needs rule Q02")], rule_texts(control))


def _body(function):
    """The code of ``function`` without its name, its docstring and the names of its parameters."""
    function = copy.deepcopy(function)
    function.name = "_"
    if ast.get_docstring(function) is not None:
        function.body = function.body[1:]
    arguments = function.args.posonlyargs + function.args.args + function.args.kwonlyargs
    names = {argument.arg: "_%d" % i for i, argument in enumerate(arguments)}
    for node in ast.walk(function):
        if isinstance(node, ast.arg):
            node.arg = names.get(node.arg, node.arg)
        elif isinstance(node, ast.Name):
            node.id = names.get(node.id, node.id)
    return ast.dump(function)


def equal_functions(trees):
    """[["file:function", ..]] of the top-level functions with one body."""
    bodies = {}
    for name, tree in sorted(trees.items()):
        for node in source_index.top_level(tree.body):
            if isinstance(node, source_index.FUNCTIONS):
                bodies.setdefault(_body(node), []).append("%s:%s" % (name, node.name))
    return [sites for sites in bodies.values() if len(sites) > 1]


def shared_helpers(env):
    files = source_index.files()
    equal = equal_functions({name: source_index.tree_of(name) for name in files})
    env.check("no two translator modules have a function with the same body", not equal, equal)
    homes = {name: home for home in reversed(SHARED) for name in source_index.defined_names(home)}
    second = {(name, file) for file in files for name in source_index.defined_names(file)
              if homes.get(name, file) != file}
    new = sorted("%s in %s" % key for key in second - set(SECOND_DEFINITIONS))
    env.check("no module defines a name of the shared modules again (%s; SECOND_DEFINITIONS holds the names that mean "
              "another thing)" % ", ".join(SHARED), not new, new)
    stale = sorted("%s in %s" % key for key in set(SECOND_DEFINITIONS) - second)
    env.check("SECOND_DEFINITIONS is current", not stale, stale)
    control = {"a.py": ast.parse("def x(n):\n    'text'\n    return n.this\n"),
               "b.py": ast.parse("def y(node):\n    return node.this\ndef z(node):\n    return node.that\n")}
    env.check("control: two functions with one body and other names are found",
              equal_functions(control) == [["a.py:x", "b.py:y"]], equal_functions(control))


def engine_constants(env):
    from tsql_translator import _contract
    from tsql_translator import tsql_base
    from tsql_translator import tsql_convert
    wrong = [(module.__name__, name) for module, name in (
        (tsql_convert, "TARGETS"), (tsql_convert, "MODES"), (tsql_base, "TARGETS"))
        if sorted(getattr(module, name)) != sorted(getattr(_contract, name))]
    env.check("the targets and modes of tsql_convert and tsql_base are those of _contract", not wrong, wrong)


def named_files(env):
    present = {path.relative_to(env.tool_dir).as_posix() for path in env.tool_dir.iterdir() if path.is_file()}
    present |= {path.relative_to(env.tool_dir).as_posix() for folder in FOLDERS
                for path in (env.tool_dir / folder).rglob("*") if path.is_file()}
    ends = {"/".join(name.split("/")[i:]) for name in present for i in range(name.count("/") + 1)}
    unknown = {}
    for name in sorted(present):
        if name.endswith(".py"):
            for node in ast.walk(source_index.tree_of(name)):
                text = ast.get_docstring(node) if isinstance(node, (ast.Module, *source_index.DEFINITIONS)) else None
                for found in FILE_NAME.findall(text or ""):
                    if found not in ends and found not in PLACEHOLDERS:
                        unknown.setdefault(found, name)
    new = {found: name for found, name in unknown.items() if found not in MISSING_FILES}
    env.check("every script and file that a docstring names is in the repository", not new, new)
    stale = sorted(MISSING_FILES - set(unknown))
    env.check("MISSING_FILES is current", not stale, stale)


CHECKS = [message_tables, plain_texts, shared_helpers, engine_constants, named_files]
