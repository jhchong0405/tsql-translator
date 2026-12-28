import contextlib
import dataclasses
import functools
import importlib
import re
import sys

from . import source_index

INTERNAL = re.compile(r"\binternal(?::|\s+error\b)", re.I)
KEEP = object()


def flat(text, tight=False):
    text = " ".join((text or "").split())
    return re.sub(r"\s+\)", ")", re.sub(r"\(\s+", "(", text)) if tight else text


def sql_of(result, tight=False):
    return flat(result.sql, tight)


def internal_refusal(result):
    """The message of a refusal by an internal check or an internal error (INTERNAL), else None."""
    if result is None or result.ok or result.refusal is None:
        return None
    message = result.refusal.message or ""
    return message if INTERNAL.search(message) else None


def refused(result, needle=None, rule="R25", internal=False):
    if result is None or result.ok or result.refusal is None or result.refusal.id != rule:
        return False
    if not internal and internal_refusal(result) is not None:
        return False
    return needle is None or needle in (result.refusal.message or "")


def tool(name):
    for folder in ("tests/engines", "tools", "tests"):
        path = str(source_index.TOOL_DIR / folder)
        if path not in sys.path:
            sys.path.insert(0, path)
    return importlib.import_module(name)


def absent(name):
    return source_index.absent(name)


class Spy:
    def __init__(self, original):
        self.original = original
        self.calls = 0


def _holders(name, module):
    found = [(m, vars(m)[name]) for m in source_index.package_modules() if name in vars(m)]
    if not found:
        raise LookupError("no module of the package binds %s" % name)
    if module is not None:
        found = [(m, value) for m, value in found
                 if m.__name__ == "%s.%s" % (source_index.PACKAGE, module[:-3])] or found
    objects = {id(value): value for _, value in found}
    if len(objects) > 1:
        raise LookupError("%s names %d objects (%s): give a module" % (
            name, len(objects), ", ".join(m.__name__ for m, _ in found)))
    return next(iter(objects.values()))


def _bindings(name, original):
    for m in source_index.package_modules():
        for key, value in list(vars(m).items()):
            if value is original and (key == name or callable(original)):
                yield m, key


def _rules(original):
    from tsql_translator import tsql_base
    seen = set()
    for m in source_index.package_modules():
        for value in list(vars(m).values()):
            if not isinstance(value, list) or id(value) in seen:
                continue
            seen.add(id(value))
            for position, rule in enumerate(value):
                if isinstance(rule, tsql_base.Rule) and rule.fn is original:
                    yield value, position, rule


@contextlib.contextmanager
def patched(name, new=KEEP, module=None, check=None, called=True):
    holder = None if module is None or isinstance(module, str) else module
    original = getattr(holder, name) if holder is not None else _holders(name, module)
    spy = Spy(original)
    value = original if new is KEEP else new
    counts = callable(original) and callable(value)
    if counts:
        real = value

        @functools.wraps(original)
        def value(*args, **kwargs):
            spy.calls += 1
            return real(*args, **kwargs)
    undo = []
    try:
        if holder is not None:
            own = name in vars(holder)
            undo.append((functools.partial(setattr, holder, name, vars(holder)[name]) if own
                         else functools.partial(delattr, holder, name)))
            setattr(holder, name, value)
        else:
            for m, key in list(_bindings(name, original)):
                undo.append(functools.partial(setattr, m, key, original))
                setattr(m, key, value)
            for rules, position, rule in list(_rules(original)) if counts else ():
                undo.append(functools.partial(rules.__setitem__, position, rule))
                rules[position] = dataclasses.replace(rule, fn=value)
        yield spy
    finally:
        for step in reversed(undo):
            step()
    if counts and called and not spy.calls:
        message = "the patch of %s is called (a patch that nothing calls proves nothing)" % name
        if check is None:
            raise AssertionError("not so: %s" % message)
        check(message, False, "0 calls")


def counted(name, module=None, check=None, called=True):
    return patched(name, KEEP, module, check, called)
