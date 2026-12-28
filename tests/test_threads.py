"""Two threads: a translation changes nothing that another thread sees, and another thread changes nothing in a
running translation. Each check runs in a new interpreter that imports this same package."""

import json
import os
import subprocess
import sys
from pathlib import Path

import tsql_translator

PACKAGE_ROOT = str(Path(tsql_translator.__file__).resolve().parents[1])


def run_python(code, *args):
    env = dict(os.environ, PYTHONPATH=PACKAGE_ROOT)
    done = subprocess.run([sys.executable, "-c", code, *args], capture_output=True, text=True, timeout=300, env=env,
                          cwd=PACKAGE_ROOT)
    assert done.returncode == 0, done.stderr[-1500:]
    return json.loads(done.stdout)


LOGGING_PROBE = """
import json, logging, sys, threading
sys.setswitchinterval(1e-5)  # many thread switches: a gap in the start or the end of the capture shows
seen = []
class Keep(logging.Handler):
    def emit(self, record):
        seen.append((record.levelname, record.getMessage()))
logging.getLogger().addHandler(Keep())
logger = logging.getLogger("sqlglot")
logger.setLevel(logging.ERROR)
def state():
    return [logger.level, list(logger.filters), list(logger.handlers), logger.propagate, logger.disabled,
            sorted(key for key in vars(logger) if key != "_cache")]
before = state()
from tsql_translator.embed import Context, translate
postgres = Context(target="postgres", mode="read")
stop, logging_runs = threading.Event(), threading.Event()
count = [0]
def other():
    while not stop.is_set():
        logger.warning("other thread")
        count[0] += 1
        if count[0] == 100:
            logging_runs.set()
    for _ in range(100):
        logger.warning("other thread, after")
    logger.error("kept")
codes = []
def work():
    for _ in range(100):
        warnings = translate("SELECT JSON_QUERY(note, '$.a[') AS v FROM t", postgres).warnings
        codes.append("W27" in [n.id for n in warnings])
logger_thread = threading.Thread(target=other)
logger_thread.start()
logging_runs.wait()
translator_thread = threading.Thread(target=work)
translator_thread.start()
translator_thread.join()
stop.set()
logger_thread.join()
print(json.dumps({"w27": [len(codes), all(codes)], "warnings": sum(1 for level, _ in seen if level == "WARNING"),
                  "errors": [text for level, text in seen if level == "ERROR"], "same": state() == before}))
"""


def test_warning_of_another_thread_never_reaches_the_caller():
    """The caller set the ``sqlglot`` logger to ERROR. One thread logs WARNING records before, during and after the
    100 translations of another thread: none reaches the caller's handlers, each translation still has its SQLGlot
    warning (W27), and the logger is as before (level, filters, handlers, propagate, its attributes)."""
    out = run_python(LOGGING_PROBE)
    assert out == {"w27": [100, True], "warnings": 0, "errors": ["kept"], "same": True}


REBIND = """
import sys
def rebind(old, new, owner):
    package = owner.rpartition(".")[0]
    for name, module in list(sys.modules.items()):
        if name.rpartition(".")[0] == package:
            for key in [key for key, value in vars(module).items() if value is old]:
                setattr(module, key, new)
"""


PROVENANCE_PROBE = REBIND + """
import json, threading
from sqlglot import exp
from tsql_translator import translate, tsql_final, tsql_owner
SQL = "SELECT CAST('7' AS int) AS w, CAST(2.5 AS varchar(10)) AS v"
original_type = exp.Expression.__dict__["type"]
expected = {target: translate(SQL, target).sql for target in ("oracle", "postgres")}
original = tsql_final.final_cast_check
reached, changed = threading.Barrier(2, timeout=60), threading.Barrier(2, timeout=60)
seen = {}
def held(root, rc):
    if threading.current_thread().name == "A":
        reached.wait()  # A made its conversions; B opens or closes the provenance now
        changed.wait()
        seen["active"] = tsql_owner.active()
        seen["installed"] = exp.Expression.__dict__["type"] is not original_type
    return original(root, rc)
rebind(original, held, original.__module__)
out = {}
for target in ("oracle", "postgres"):
    for start_on in (False, True):
        result = {}
        def a():
            try:
                result["sql"] = translate(SQL, target).sql
            except Exception as exc:
                result["sql"] = repr(exc)
        worker = threading.Thread(target=a, name="A")
        if start_on:
            scope = tsql_owner.instrumented()
            scope.__enter__()
            worker.start()
            reached.wait()
            scope.__exit__(None, None, None)
        else:
            worker.start()
            reached.wait()
            scope = tsql_owner.instrumented()
            scope.__enter__()
        changed.wait()
        worker.join()
        if not start_on:
            scope.__exit__(None, None, None)
        out["%s %s" % (target, "on" if start_on else "off")] = [result["sql"] == expected[target] or result["sql"],
                                                                seen["active"], seen["installed"]]
rebind(held, original, original.__module__)
out["restored"] = exp.Expression.__dict__["type"] is original_type and tsql_owner._INSTRUMENTED == 0
print(json.dumps(out))
"""


def test_provenance_mode_is_fixed_for_each_translation():
    """Thread A stops between its conversions and its final check while thread B opens ``instrumented()`` (A started
    with the provenance off) or closes it (A started with it on). A keeps the mode of its start: off, its translation
    is not refused for marks that it could not make; on, the installation stays until A ends."""
    out = run_python(PROVENANCE_PROBE)
    assert out == {"oracle off": [True, False, True], "oracle on": [True, True, True],
                   "postgres off": [True, False, True], "postgres on": [True, True, True], "restored": True}, out


LOGGER_METHOD_PROBE = REBIND + """
import json, logging, threading
from tsql_translator import translate, tsql_final
logger = logging.getLogger("sqlglot")
plain = type(logger)
class Answers(plain):
    def isEnabledFor(self, level):
        return level == 7
def answer(level):
    return level == 7
original = tsql_final.final_cast_check
reached, release = threading.Barrier(2, timeout=60), threading.Barrier(2, timeout=60)
def held(root, rc):
    reached.wait()  # the translation runs
    release.wait()
    return original(root, rc)
rebind(original, held, original.__module__)
out = {}
for kind in ("subclass", "instance attribute"):
    if kind == "subclass":
        logger.__class__ = Answers
    else:
        logger.isEnabledFor = answer
    worker = threading.Thread(target=translate, args=("SELECT 1 AS a", "postgres"))
    worker.start()
    reached.wait()
    during = [logger.isEnabledFor(7), logger.isEnabledFor(logging.DEBUG)]
    release.wait()
    worker.join()
    kept = vars(logger).get("isEnabledFor") is (answer if kind == "instance attribute" else None)
    out[kind] = [during, logger.isEnabledFor(7), kept]
    logger.__class__ = plain
    vars(logger).pop("isEnabledFor", None)
rebind(held, original, original.__module__)
print(json.dumps(out))
"""


def test_logger_method_of_the_caller_answers_other_threads():
    """While a translation runs, another thread gets the answer of the ``isEnabledFor`` that was in force before:
    the method of a Logger subclass, or a function that the caller set on the logger object."""
    out = run_python(LOGGER_METHOD_PROBE)
    assert out == {"subclass": [[True, False], True, True], "instance attribute": [[True, False], True, True]}, out


STABLE_METHOD_PROBE = REBIND + """
import json, logging, threading
from tsql_translator import translate, tsql_final
logger = logging.getLogger("sqlglot")
def answer(level):
    return level == 7
original = tsql_final.final_cast_check
out = {}
for kind in ("instance attribute", "class method"):
    if kind == "instance attribute":
        logger.isEnabledFor = answer
    expected = logger.isEnabledFor(7)
    answers, line = [], 0
    while True:
        line += 1
        reached, release, inside, resume = (threading.Barrier(2, timeout=60) for _ in range(4))
        def held(root, rc):
            reached.wait()  # the translation runs
            release.wait()
            return original(root, rc)
        state = {"paused": False}
        def host():
            installed = vars(logger)["isEnabledFor"]
            code = getattr(installed, "__code__", None) or type(installed).__call__.__code__
            count = [0]
            def local(frame, event, arg):
                if event == "line":
                    count[0] += 1
                    if count[0] == line:
                        state["paused"] = True
                        inside.wait()  # this thread is inside the method of the logger at this line
                        resume.wait()  # the last translation has ended
                return local
            sys.settrace(lambda frame, event, arg: local if frame.f_code is code else None)
            try:
                state["answer"] = logger.isEnabledFor(7)
            except Exception as exc:
                state["answer"] = repr(exc)
            finally:
                sys.settrace(None)
            if not state["paused"]:
                inside.wait()
                resume.wait()
        rebind(original, held, original.__module__)
        worker = threading.Thread(target=translate, args=("SELECT 1 AS a", "postgres"))
        worker.start()
        reached.wait()
        other = threading.Thread(target=host)
        other.start()
        inside.wait()
        release.wait()
        worker.join()
        resume.wait()
        other.join()
        rebind(held, original, original.__module__)
        if not state["paused"]:
            break
        answers.append(state["answer"])
    after = vars(logger).get("isEnabledFor", "absent")
    out[kind] = [len(answers) > 1, sorted(set(map(repr, answers))) == [repr(expected)] or answers,
                 after is answer if kind == "instance attribute" else after == "absent"]
    vars(logger).pop("isEnabledFor", None)
print(json.dumps(out))
"""


def test_logger_method_stays_callable_while_the_last_translation_ends():
    """A host thread stops at each line of the logger's ``isEnabledFor`` (a trace and barriers, no sleep) while the
    last translation ends: it gets the normal answer, never an error. After that the logger is as before: an
    ``isEnabledFor`` that the caller set on the object is there again (the same object), else none is there."""
    out = run_python(STABLE_METHOD_PROBE)
    assert out == {"instance attribute": [True, True, True], "class method": [True, True, True]}, out


WALKS_PROBE = REBIND + """
import json, logging
from sqlglot import exp
from tsql_translator import Refused, translate, tsql_final
host = {}
for name in ("bfs", "dfs", "walk", "find_all"):
    def wrapper(self, *args, _original=exp.Expression.__dict__[name], **kwargs):
        return _original(self, *args, **kwargs)
    host[name] = wrapper
    setattr(exp.Expression, name, wrapper)
def replaced():
    return [name for name, fn in host.items() if exp.Expression.__dict__[name] is not fn]
out = {}
for target in ("oracle", "postgres"):
    translate("SELECT CAST('7' AS int) AS w", target)
    out[target + " result"] = replaced()
    try:
        translate("EXEC sp_who", target)
    except Refused as refusal:
        out[target + " refusal"] = [refusal.code] + replaced()
    original = tsql_final.final_cast_check
    def broken(root, rc):
        raise KeyError("an internal error")
    rebind(original, broken, original.__module__)
    logging.disable(logging.CRITICAL)
    try:
        translate("SELECT 1 AS a", target)
    except Refused as refusal:
        out[target + " internal error"] = ["internal error" in refusal.message] + replaced()
    finally:
        rebind(broken, original, original.__module__)
        logging.disable(logging.NOTSET)
print(json.dumps(out))
"""


def test_tree_walks_of_the_host_come_back():
    """The host replaced ``bfs``, ``dfs``, ``walk`` and ``find_all`` of ``exp.Expression`` after the import: after a
    translation that ends in a result, a refusal or an internal error, the host's functions are there again."""
    out = run_python(WALKS_PROBE)
    assert out == {"oracle result": [], "oracle refusal": ["R04"], "oracle internal error": [True],
                   "postgres result": [], "postgres refusal": ["R04"], "postgres internal error": [True]}, out
