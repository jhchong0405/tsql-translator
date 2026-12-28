import ast
import builtins
import functools
import importlib
import symtable
from pathlib import Path
from typing import NamedTuple

TOOL_DIR = Path(__file__).resolve().parents[2]
PACKAGE = "tsql_translator"
PACKAGE_DIR = TOOL_DIR / PACKAGE
DATA_FILES = frozenset({"tsql_convert_allow.py", "tsql_facts_data.py", "tsql_owner_sites.py",
                        "tsql_zones_data.py"})
MODULE_NAMES = frozenset({"__file__", "__name__", "__doc__", "__path__", "__package__", "__spec__", "__loader__",
                          "__builtins__", "__class__"})
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
DEFINITIONS = FUNCTIONS + (ast.ClassDef,)
GENERATOR = "the generator"
DOUBLE_EXCEPTIONS = frozenset()


@functools.lru_cache(maxsize=None)
def files():
    found = (p.relative_to(PACKAGE_DIR).as_posix() for p in PACKAGE_DIR.rglob("*.py"))
    return tuple(sorted(name for name in found if name.rsplit("/", 1)[-1] not in DATA_FILES))


def modules():
    return tuple(name for name in files() if name.rsplit("/", 1)[-1].startswith("tsql"))


def is_module(file_name):
    return str(file_name) in files() or str(file_name) in DATA_FILES


def path_of(file_name):
    return PACKAGE_DIR / file_name if is_module(file_name) else TOOL_DIR / file_name


@functools.lru_cache(maxsize=None)
def text_of(file_name):
    path = PACKAGE_DIR / file_name if file_name in files() else path_of(file_name)
    return path.read_text(encoding="utf-8")


@functools.lru_cache(maxsize=None)
def tree_of(file_name):
    return ast.parse(text_of(file_name), filename=str(file_name))


def _blocks(statement):
    if isinstance(statement, ast.If):
        return [statement.body, statement.orelse]
    if isinstance(statement, ast.Try):
        return [statement.body + statement.orelse + statement.finalbody] + [h.body for h in statement.handlers]
    if isinstance(statement, ast.With):
        return [statement.body]
    return []


def top_level(body):
    for statement in body:
        yield statement
        for block in _blocks(statement):
            yield from top_level(block)


def _stored(statement):
    if isinstance(statement, ast.Assign):
        targets = statement.targets
    elif isinstance(statement, (ast.AnnAssign, ast.AugAssign)):
        targets = [statement.target]
    else:
        return set()
    return {node.id for target in targets for node in ast.walk(target)
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}


@functools.lru_cache(maxsize=None)
def _index(file_name):
    defined, stored = {}, set()
    for statement in top_level(tree_of(file_name).body):
        if isinstance(statement, DEFINITIONS):
            defined.setdefault(statement.name, []).append(statement)
            if isinstance(statement, ast.ClassDef):
                for member in top_level(statement.body):
                    if isinstance(member, FUNCTIONS):
                        defined.setdefault("%s.%s" % (statement.name, member.name), []).append(member)
        stored |= _stored(statement)
    return defined, stored


@functools.lru_cache(maxsize=None)
def _nested(file_name):
    found = {}
    for node in ast.walk(tree_of(file_name)):
        if isinstance(node, FUNCTIONS):
            found.setdefault(node.name, []).append(node)
    return found


def defined_names(file_name):
    defined, stored = _index(file_name)
    return {name for name in defined if "." not in name} | stored


def definitions(name, module=None):
    places = modules() if module is None else (module,)
    found = [file for file in places if name in _index(file)[0]]
    return found or [file for file in places if name in _index(file)[1]]


def where(name, module=None):
    found = definitions(name, module)
    if len(found) != 1:
        raise LookupError("%s is defined in %s%s: %s" % (
            name, "no module" if not found else "%d modules" % len(found),
            " of %s" % module if module is not None else "",
            ", ".join(found) if found else "correct the name or the hint"))
    return found[0]


def _key(key):
    return key if isinstance(key, tuple) else (key, None)


def places(keys):
    return {(where(*_key(key)), _key(key)[0]) for key in keys if definitions(*_key(key))}


def undefined(keys):
    return sorted(_key(key)[0] for key in keys if not definitions(*_key(key)))


def functions(name, module=None):
    if module is not None and not is_module(module):
        return [(module, node) for node in _nested(module).get(name, ())[:1]]
    parts = modules() if module is None else (module,)
    found = [(file, _index(file)[0][name][0]) for file in parts
             if name in _index(file)[0] and isinstance(_index(file)[0][name][0], FUNCTIONS)]
    return found or [(file, _nested(file)[name][0]) for file in parts if name in _nested(file)]


def function(name, module=None):
    found = functions(name, module)
    if len(found) > 1:
        raise LookupError("%s is a function of %s: give a module" % (name, ", ".join(file for file, _ in found)))
    return found[0][1] if found else None


def definition_count(name, module=None):
    return len(_index(where(name, module))[0].get(name, ()))


def absent(name):
    return not any(name in _index(file)[0] or name in _index(file)[1] or name in _nested(file)
                   or name in imported(tree_of(file)) for file in modules())


@functools.lru_cache(maxsize=None)
def package_modules():
    names = [name[:-3].replace("/", ".") for name in files() if name not in ("__init__.py", "__main__.py")]
    return [importlib.import_module(PACKAGE)] + [importlib.import_module("%s.%s" % (PACKAGE, name)) for name in names]


def doubles(body):
    names, twice = set(), set()
    for statement in body:
        if isinstance(statement, DEFINITIONS):
            found = {statement.name}
        else:
            found = set()
            for block in _blocks(statement):
                inner, double = doubles(block)
                found |= inner
                twice |= double
        twice |= names & found
        names |= found
    return names, twice


def unbound(text, file_name="<text>"):
    table = symtable.symtable(text, file_name, "exec")
    bound = {s.get_name() for s in table.get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace()}
    bound |= set(dir(builtins)) | MODULE_NAMES
    scopes, queue = [], list(table.get_children())
    while queue:
        scope = queue.pop()
        scopes.append(scope)
        queue.extend(scope.get_children())
        bound |= {s.get_name() for s in scope.get_symbols() if s.is_declared_global() and s.is_assigned()}
    return sorted({(scope.get_name(), s.get_name()) for scope in scopes for s in scope.get_symbols()
                   if s.is_global() and s.is_referenced() and s.get_name() not in bound})


def imported(tree):
    out = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        if node.level == 1 or (node.level == 0 and (node.module or "").split(".")[0] == PACKAGE):
            inner = node.module or "" if node.level == 1 else (node.module or "")[len(PACKAGE) + 1:]
            for alias in node.names:
                out[alias.asname or alias.name] = (inner, alias.name)
    return out


def _file(inner):
    name = inner.replace(".", "/") + ".py"
    return name if inner and (PACKAGE_DIR / name).is_file() else None


def missing_attributes(file_name):
    tree = tree_of(file_name)
    names, out = {}, []
    for alias, (inner, name) in imported(tree).items():
        target = _file("%s.%s" % (inner, name) if inner else name)
        if target is not None:
            names[alias] = importlib.import_module("%s.%s" % (PACKAGE, target[:-3].replace("/", ".")))
            continue
        owner = importlib.import_module("%s.%s" % (PACKAGE, inner) if inner else PACKAGE)
        if name != "*" and not hasattr(owner, name):
            out.append("%s.%s" % (inner or PACKAGE, name))
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in names \
                and isinstance(node.ctx, ast.Load) and not hasattr(names[node.value.id], node.attr):
            out.append("%s.%s" % (node.value.id, node.attr))
    return sorted(set(out))


def import_graph(sources=None):
    trees = {name: ast.parse(text) for name, text in sources.items()} if sources is not None else {
        name: tree_of(name) for name in files()}
    graph = {}
    for file_name, tree in trees.items():
        edges = set()
        for statement in top_level(tree.body):
            for inner, name in imported(ast.Module(body=[statement], type_ignores=[])).values() \
                    if isinstance(statement, ast.ImportFrom) else ():
                candidates = ["%s.%s" % (inner, name) if inner else name, inner, "__init__"]
                edges.add(next(found for found in (c.replace(".", "/") + ".py" for c in candidates if c)
                               if found in trees or found == "__init__.py" or found.rsplit("/", 1)[-1] in DATA_FILES))
        graph[file_name] = {edge for edge in edges if edge in trees and edge != file_name}
    return graph


def cycle(graph):
    state = {}
    for start in sorted(graph):
        if start in state:
            continue
        state[start] = 1
        path, stack = [start], [iter(sorted(graph[start]))]
        while stack:
            for following in stack[-1]:
                if state.get(following) == 1:
                    return path[path.index(following):] + [following]
                if following not in state:
                    state[following] = 1
                    path.append(following)
                    stack.append(iter(sorted(graph.get(following, ()))))
                    break
            else:
                state[path.pop()] = 2
                stack.pop()
    return []


class Step(NamedTuple):
    name: str
    plain: bool
    call: ast.Call


def _name_of(func):
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else None


def _callee(call):
    return _name_of(call.func)


def _step_name(call):
    name = _callee(call)
    if name == "walk":
        rules = {getattr(node, "id", None) or getattr(node, "attr", None) for node in ast.walk(call)
                 if isinstance(node, (ast.Name, ast.Attribute))}
        return " ".join([name] + sorted(rule for rule in rules if rule.endswith("_RULES")))
    if name == "sql" and any(k.arg == "dialect" and not isinstance(k.value, ast.Constant) for k in call.keywords):
        return GENERATOR
    return name


def _plain_calls(body):
    out = set()
    for statement in body:
        if isinstance(statement, (ast.Expr, ast.Assign, ast.AnnAssign, ast.Return)) \
                and isinstance(statement.value, ast.Call):
            out.add(id(statement.value))
        elif isinstance(statement, (ast.With, ast.Try)):
            out |= _plain_calls(statement.body)
    return out


def steps(function, phases=None):
    phases = phases or {}
    plain = _plain_calls(function.body)
    out = []
    for call in sorted((node for node in ast.walk(function) if isinstance(node, ast.Call)),
                       key=lambda node: (node.lineno, node.col_offset)):
        name = _step_name(call)
        if name in phases:
            inner = {other: node for other, node in phases.items() if other != name}
            out.extend(step._replace(plain=step.plain and id(call) in plain) for step in steps(phases[name], inner))
        elif name is not None:
            out.append(Step(name, id(call) in plain, call))
    return out


def pipeline(pinned=()):
    functions = {name: nodes[0] for name, nodes in _index(where("_pipeline"))[0].items()
                 if "." not in name and isinstance(nodes[0], FUNCTIONS)}
    return phased_steps(functions.pop("_pipeline"), functions, pinned)


def phased_steps(function, functions, pinned):
    found = steps(function)
    missing = set(pinned) - {step.name for step in found}
    named = {name: {step.name for step in steps(node)} for name, node in functions.items()} if missing else {}
    phases, size = set(), -1
    while size != len(phases):
        size = len(phases)
        phases |= {name for name, inner in named.items() if inner & (missing | phases)}
    return steps(function, {name: functions[name] for name in phases}) if phases else found


def calls_of(function):
    nodes = ast.walk(function) if function is not None else ()
    return {name for name in (_callee(node) for node in nodes if isinstance(node, ast.Call)) if name}


def package_calls(file_name, function):
    owners = imported(tree_of(file_name))
    called = [node.func for node in ast.walk(function) if isinstance(node, ast.Call)]
    return {_name_of(func) for func in called if isinstance(func, ast.Name) or isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name) and func.value.id in owners}


def reached(roots, module=None):
    found, waiting = {}, list(roots)
    while waiting:
        name = waiting.pop()
        if name not in found:
            places = functions(name, module)
            found[name] = [node for _, node in places]
            waiting.extend(sorted(called for file_name, node in places for called in package_calls(file_name, node)))
    return {name: nodes for name, nodes in found.items() if nodes}


def callers(name):
    return sorted({node.name for file_name in modules() for node in ast.walk(tree_of(file_name))
                   if isinstance(node, FUNCTIONS) and node.name != name and name in calls_of(node)})


def order_problems(found, chains, once):
    names = [step.name for step in found]
    out = ["%s runs %d times" % (name, names.count(name)) for name in once if names.count(name) != 1]
    out.extend("%s is inside a condition" % step.name for step in found if step.name in once and not step.plain)
    for chain in chains:
        out.extend("%s is not a step" % name for name in chain if name not in names)
        known = [name for name in chain if name in names]
        for first, second in zip(known, known[1:]):
            if len(names) - 1 - names[::-1].index(first) >= names.index(second):
                out.append("%s does not run before %s" % (first, second))
    return out
