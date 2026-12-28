#!/usr/bin/env python3
"""Perf lane report of the T-SQL translator: the translation time of the corpus
cases of some categories, with the hand-written cases and the generated cases apart and a per-step time table.

usage: python tools/tsql_perf_lanes.py --code DIR [--code DIR ..] [--corpus DIR] [--categories dml] [--rounds 3]
                                        [--steps] [--only ID,..] [--out FILE.json]
       python tools/tsql_perf_lanes.py --worker --code DIR --corpus DIR --categories C,.. --out FILE.json [--steps]

Each ``--code`` is a checkout of this repository (the first one is the base of the ratios); the cases and the
catalogues come from ``--corpus`` (default ``tests/tsql_corpus`` of this tree), the same for every tree. A round runs
one worker process per tree, in the order given, so that each tree imports its own translator. A worker translates
every case and target once (warm-up), then once timed; with ``--steps`` once more with every call of
``tsql._pipeline`` timed (the step table: the callees of the statements of its body, read from its source, so that a
new step cannot hide; ``walk`` is P8 to P12 in call order; ``rest`` is the time outside the timed calls: the generator
and the inline checks). A translation that raises has no time: the run counts it by its error class (``errors``; a
refusal is a result, not an error).

The groups: the cases that a case tool writes (the id prefixes of ``GENERATED``) are "generated", every other case is
"hand". The report has, per tree, the p95, median and max of each group in each round, the median of the rounds, the
ratio of each tree to the first one, the translations that raised, the 1-minute load average before and after each
run, and the git head, tree and dirty count of each tree. The speed rule (a p95 over 20 ms, or over two times the p95
of the first tree) is printed per group; its ratio part is information only. The one-case rule (one translation at
most ``CASE_LIMIT_MS``, 300 ms, on each target) is printed per tree and round with every case over its limit
(``over_case_limit``); ``CASE_LIMITS`` holds the declared exceptions with their own limit: plus1000 (1,000 branches of
'1' + 1, dml/mx_deep_plus1000) at 500 ms on each target; union1000x2 (1,000 UNION ALL branches of two columns,
dml/mx_deep_union1000x2) at 400 ms on each target.

The exit code is 1 when a judged tree breaks a limit or a translation of its counted runs raised, 0 when every judged
tree keeps the limits, 2 when a judged tree has no run that counts or no sample. The judged trees are every ``--code``
after the first one, or the only one. A run (one tree in one round) counts only at a 1-minute load average under
``LOAD_LIMIT`` (8) before and after it; the report names each run that does not count. A tree breaks a limit when the
median over its counted rounds of a group p95 is over ``P5_LIMIT_MS``, or when one case is over its one-case limit in
more than half of its counted rounds. With ``--only`` the p95 rule is not judged (the p95 of chosen cases is no lane
p95), and the report says so. A judged tree whose counted runs timed no translation has no report (exit 2), and
``--only`` with a case id that the categories do not have is a usage error (exit 2) before any run.

No engine, no database, no server: ``pip install -e .`` is enough. Run it at a 1-minute load average under 8.
"""
import argparse
import ast
import collections
import dataclasses
import inspect
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent.parent
TARGETS = ("oracle", "postgres")
GENERATED = {"dml/mx_": "write matrix", "dml/class_": "class cases", "dml/matrix_": "matrix cases"}
GROUPS = ("all", "hand", "generated")
P5_LIMIT_MS = 20.0
P5_RATIO = 2.0
CASE_LIMIT_MS = 300.0
CASE_LIMITS = {"dml/mx_deep_plus1000": 500.0, "dml/mx_deep_union1000x2": 400.0}
LOAD_LIMIT = 8.0


def group_of(case_id):
    """"generated" for a case that a case tool writes (GENERATED), "hand" for every other case."""
    return "generated" if case_id.startswith(tuple(GENERATED)) else "hand"


def case_limit(case_id):
    """The one-case limit in ms of ``case_id`` on each target: its declared exception, else ``CASE_LIMIT_MS``."""
    return CASE_LIMITS.get(case_id, CASE_LIMIT_MS)


def over_case_limit(times):
    """[[case_id, target, ms, limit]] of the timed translations ``times`` ([(case_id, target, ms)]) that take more
    than the one-case limit of their case (``case_limit``), the slowest first."""
    return [[cid, target, ms, case_limit(cid)] for ms, cid, target in sorted(
        ((ms, cid, target) for cid, target, ms in times if ms > case_limit(cid)), reverse=True)]


def counts(run):
    """True when the 1-minute load average before and after the run ``run`` (a worker result) is under
    ``LOAD_LIMIT``: a perf number counts only then."""
    return max(run["loadavg_before"][0], run["loadavg_after"][0]) < LOAD_LIMIT


def error_counts(runs):
    errors = collections.Counter()
    for run in runs:
        errors.update(run.get("errors") or {})
    return ", ".join("%s %d" % item for item in sorted(errors.items()))


def verdict(report):
    """(exit code, lines) of the limits for the judged trees of ``report`` (see the module text): 1 when a judged
    tree breaks a limit or a translation of a counted run raised, else 2 when a judged tree has no counted run or its
    counted runs timed no translation, else 0."""
    trees = report["trees"]
    lines, failed, missing = [], False, False
    for code in (trees[1:] if len(trees) > 1 else trees):
        name, rounds = Path(code).name, report["summary"][code]["rounds"]
        valid = [r for r in rounds if counts(r)]
        for r in rounds:
            if not counts(r):
                lines.append("- %s r%d: load %.1f / %.1f, %.0f or more: this run does not count" % (
                    name, r["round"], r["loadavg_before"][0], r["loadavg_after"][0], LOAD_LIMIT))
        if not valid:
            missing = True
            lines.append("- %s: no run under a load of %.0f: no report" % (name, LOAD_LIMIT))
            continue
        errors = error_counts(valid)
        if not errors and not any(r["groups"]["all"]["n"] for r in valid):
            missing = True
            lines.append("- %s: the counted runs timed no translation: no report" % name)
            continue
        broken = ["- FAIL %s: translations of the counted rounds raised: %s" % (name, errors)] if errors else []
        for group in (() if report.get("only") else GROUPS):
            values = [r["groups"][group]["p95"] for r in valid if r["groups"][group]["p95"] is not None]
            if values and statistics.median(values) > P5_LIMIT_MS:
                broken.append("- FAIL %s: %s p95 %.2f ms (median of %d counted rounds) is over %.0f ms" % (
                    name, group, statistics.median(values), len(values), P5_LIMIT_MS))
        over = collections.defaultdict(list)
        for r in valid:
            for cid, target, ms, limit in r.get("over_case_limit") or []:
                over[(cid, target, limit)].append(ms)
        for (cid, target, limit), times in sorted(over.items()):
            if 2 * len(times) > len(valid):
                broken.append("- FAIL %s: %s %s is over its limit of %.0f ms in %d of %d counted rounds (%s ms)" % (
                    name, cid, target, limit, len(times), len(valid), ", ".join("%.0f" % ms for ms in times)))
        failed = failed or bool(broken)
        lines.extend(broken or ["- %s: every limit kept in %d counted round(s)" % (name, len(valid))])
    if report.get("only"):
        lines.insert(0, "- the p95 rule is not judged: --only chose the cases (%s)" % report["only"])
    return (1 if failed else 2 if missing else 0), lines


def report_code(report):
    """Print the report of ``report`` and return its exit code."""
    code, lines = verdict(report)
    print("\nVerdict (exit %d: %s):" % (code, {0: "every limit kept", 1: "a limit broken or a translation raised",
                                               2: "no report"}[code]))
    print("\n".join(lines))
    return code


def pct(values, q):
    """The q-th percentile as the report perf tools compute it (nearest rank)."""
    s = sorted(values)
    return s[max(0, min(len(s) - 1, int(round(q / 100.0 * len(s) + 0.5)) - 1))]


def stats(values):
    if not values:
        return {"n": 0, "median": None, "p95": None, "max": None}
    return {"n": len(values), "median": statistics.median(values), "p95": pct(values, 95), "max": max(values)}


def pipeline_steps(tsql_module):
    """The callees of the call statements of ``tsql._pipeline`` in source order, as dotted names ("prepass",
    "tsql_assign.assign_conversion", "walk"): the names that the step table times."""
    source = inspect.getsource(tsql_module._pipeline)
    return steps_of(ast.parse(_dedent(source)).body[0])


def steps_of(function):
    """The dotted callees of every call in ``function`` (an ``ast`` function), in source order, each once."""
    calls = sorted((node.lineno, node.col_offset, _dotted(node.func) or "") for node in ast.walk(function)
                   if isinstance(node, ast.Call))
    out = []
    for _, _, name in calls:
        if name and name not in out:
            out.append(name)
    return out


def _dedent(source):
    lines = source.splitlines()
    indent = min(len(line) - len(line.lstrip()) for line in lines if line.strip())
    return "\n".join(line[indent:] for line in lines)


def _dotted(func):
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return "%s.%s" % (func.value.id, func.attr)
    return None


class StepTimer:
    """Times the top-level calls of the patched callees of ``tsql._pipeline`` (a call inside another timed call is
    part of that call); ``walk`` gets the labels walk#1 .. walk#n in call order (P8 to P12)."""

    def __init__(self):
        self.depth = 0
        self.walks = 0
        self.times = collections.defaultdict(float)

    def reset(self):
        self.depth = 0
        self.walks = 0
        self.times = collections.defaultdict(float)

    def wrap(self, name, fn):
        timer = self

        def timed(*args, **kwargs):
            if timer.depth:
                return fn(*args, **kwargs)
            label = name
            if name == "walk":
                timer.walks += 1
                label = "walk#%d" % timer.walks
            timer.depth += 1
            started = time.perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                timer.times[label] += (time.perf_counter() - started) * 1000.0
                timer.depth -= 1
        timed.__wrapped__ = fn
        return timed


def patch_steps(tsql_module, timer):
    """Patch every callee of ``pipeline_steps`` that is a function of tsql.py or of a module that tsql.py names (a
    function that this module only passes on: in its own module); returns (patched names, restore function)."""
    patched, undo = [], []
    for name in pipeline_steps(tsql_module):
        owner, attr = (tsql_module, name) if "." not in name else (getattr(tsql_module, name.split(".")[0], None),
                                                                 name.split(".", 1)[1])
        fn = getattr(owner, attr, None) if owner is not None else None
        if owner is None or not inspect.ismodule(owner) or not inspect.isfunction(fn):
            continue
        if attr not in vars(owner):
            owner = sys.modules[fn.__module__]
        setattr(owner, attr, timer.wrap(name, fn))
        undo.append((owner, attr, fn))
        patched.append(name)

    def restore():
        for owner, attr, fn in reversed(undo):
            setattr(owner, attr, fn)
    return patched, restore


def load_cases(corpus, categories, only=None):
    cases = []
    for category in categories:
        with open(Path(corpus) / ("%s.json" % category), encoding="utf-8") as handle:
            for case in json.load(handle)["cases"]:
                if only and case["id"] not in only:
                    continue
                case.setdefault("category", category)
                cases.append(case)
    return cases


def worker(args):
    code = Path(args.code[0]).resolve()
    sys.path.insert(0, str(code))
    from tsql_translator import tsql
    from tsql_translator import tsql_schema
    corpus = Path(args.corpus)
    with open(corpus / "schema_fixture.json", encoding="utf-8") as handle:
        fixture = json.load(handle)["catalogues"]
    schemas = {}
    for category, docs in fixture.items():
        for target in TARGETS:
            schemas[("fixture", category, target)] = tsql_schema.build(docs[target])
    for name, file_name in (("oracle_subset", "schema_oracle_subset.json"), ("pg_subset", "schema_pg_subset.json")):
        path = corpus / file_name
        if path.exists():
            with open(path, encoding="utf-8") as handle:
                doc = json.load(handle)
            schemas[(name, "schemas", "oracle" if doc.get("kind") == "oracle" else "postgres")] = tsql_schema.build(doc)
    fields = {f.name for f in dataclasses.fields(tsql.Options)}
    pairs = []
    for case in load_cases(corpus, args.categories.split(","), set(args.only.split(",")) if args.only else None):
        for target in TARGETS:
            schema = schemas.get((case.get("schema"), case["category"], target))
            if schema is None and case.get("schema") not in (None, "fixture"):
                continue
            options = tsql.Options(**{k: v for k, v in (case.get("options") or {}).items() if k in fields})
            pairs.append((case["id"], target, tsql.Context(target=target, mode=case["mode"], schema=schema,
                                                           options=options), case["tsql"]))
    errors = collections.Counter()

    def one(context, text):
        started = time.perf_counter()
        try:
            tsql.translate(text, context)
        except Exception as exc:
            errors[type(exc).__name__] += 1
            return None
        return (time.perf_counter() - started) * 1000.0

    load_before = os.getloadavg()
    for _, _, context, text in pairs:
        one(context, text)
    errors.clear()
    times = [(case_id, target, one(context, text)) for case_id, target, context, text in pairs]
    times = [row for row in times if row[2] is not None]
    load_after = os.getloadavg()
    result = {"code": str(code), "translations": len(times), "errors": dict(errors),
              "loadavg_before": load_before, "loadavg_after": load_after,
              "groups": {g: stats([ms for cid, _, ms in times if g == "all" or group_of(cid) == g]) for g in GROUPS},
              "worst5": sorted(((ms, cid, t) for cid, t, ms in times), reverse=True)[:5],
              "over_case_limit": over_case_limit(times)}
    if args.steps:
        timer = StepTimer()
        patched, restore = patch_steps(tsql, timer)
        per = {g: collections.defaultdict(list) for g in GROUPS}
        try:
            for case_id, target, context, text in pairs:
                timer.reset()
                total = one(context, text)
                if total is None:
                    continue
                steps = dict(timer.times)
                steps["rest"] = max(0.0, total - sum(steps.values()))
                for group in ("all", group_of(case_id)):
                    for label, ms in steps.items():
                        per[group][label].append(ms)
        finally:
            restore()
        result["steps"] = {"patched": patched, "table": {g: {label: {"sum_ms": sum(v), "p95": pct(v, 95),
                                                                       "n": len(v)}
                                                               for label, v in per[g].items()} for g in GROUPS}}
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(result, handle, indent=1)
    return 0


def _git(code):
    out = {}
    for key, git_args in (("head", ["rev-parse", "HEAD"]), ("tree", ["rev-parse", "HEAD^{tree}"]),
                          ("dirty", ["status", "--porcelain"])):
        try:
            text = subprocess.run(["git", "-C", str(code)] + git_args, capture_output=True, text=True,
                                  timeout=30).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            text = None
        out[key] = (len(text.splitlines()) if text else 0) if key == "dirty" else text
    return out


def run_rounds(args):
    trees = [str(Path(code).resolve()) for code in args.code]
    runs = collections.defaultdict(list)
    with tempfile.TemporaryDirectory(prefix="tsql-perf-") as tmp:
        for n in range(1, args.rounds + 1):
            for index, code in enumerate(trees):
                out = Path(tmp) / ("round%d-tree%d.json" % (n, index))
                command = [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--worker", "--code", code,
                           "--corpus", str(args.corpus), "--categories", args.categories, "--out", str(out)]
                if args.steps:
                    command.append("--steps")
                if args.only:
                    command += ["--only", args.only]
                started = time.time()
                done = subprocess.run(command, capture_output=True, text=True)
                if done.returncode != 0:
                    print("FAIL  round %d tree %s: %s" % (n, code, done.stderr[-600:]))
                    return 1
                result = json.loads(out.read_text(encoding="utf-8"))
                result["seconds"] = round(time.time() - started, 1)
                result["round"] = n
                runs[code].append(result)
                print("round %d %s: %s" % (n, code, ", ".join(
                    "%s p95 %.2f ms (n %d)" % (g, result["groups"][g]["p95"] or 0, result["groups"][g]["n"])
                    for g in GROUPS)), flush=True)
    summary = {}
    base = trees[0]
    for code in trees:
        summary[code] = {"git": _git(code), "rounds": runs[code], "median_of_rounds": {}}
        for group in GROUPS:
            values = [r["groups"][group]["p95"] for r in runs[code] if r["groups"][group]["p95"] is not None]
            summary[code]["median_of_rounds"][group] = statistics.median(values) if values else None
    for code in trees:
        for group in GROUPS:
            mine, theirs = summary[code]["median_of_rounds"][group], summary[base]["median_of_rounds"][group]
            summary[code].setdefault("ratio_to_first", {})[group] = (mine / theirs) if mine and theirs else None
    report = {"categories": args.categories, "corpus": str(args.corpus), "rounds": args.rounds, "trees": trees,
              "generated_prefixes": GENERATED, "summary": summary, "only": args.only}
    print_report(report)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=1)
    return report_code(report)


def print_report(report):
    trees = report["trees"]
    print("\nPerf lanes: categories %s, %d round(s), corpus %s" % (report["categories"], report["rounds"],
                                                                  report["corpus"]))
    print("| tree | head | group | p95 per round (ms) | median p95 | ratio to the first | speed rule (information) |")
    print("|---|---|---|---|---|---|---|")
    for code in trees:
        entry = report["summary"][code]
        for group in GROUPS:
            rounds = ", ".join("%.2f" % r["groups"][group]["p95"] for r in entry["rounds"]
                               if r["groups"][group]["p95"] is not None)
            median = entry["median_of_rounds"][group]
            ratio = entry["ratio_to_first"][group]
            rule = "-" if code == trees[0] or median is None else "%s / %s" % (
                "over %.0f ms" % P5_LIMIT_MS if median > P5_LIMIT_MS else "under %.0f ms" % P5_LIMIT_MS,
                ("over %.1fx" % P5_RATIO if ratio and ratio > P5_RATIO else "within %.1fx" % P5_RATIO))
            print("| %s | %s | %s | %s | %s | %s | %s |" % (
                Path(code).name, (entry["git"]["head"] or "")[:9], group, rounds,
                "%.2f" % median if median is not None else "-", "%.2f" % ratio if ratio else "-", rule))
    for code in trees:
        errors = error_counts(report["summary"][code]["rounds"])
        if errors:
            print("\nTranslations of %s that raised, all rounds: %s" % (Path(code).name, errors))
    print("\nOne-case rule (%.0f ms; declared exceptions: %s):" % (CASE_LIMIT_MS, ", ".join(
        "%s %.0f ms" % item for item in sorted(CASE_LIMITS.items()))))
    for code in trees:
        for r in report["summary"][code]["rounds"]:
            over = r.get("over_case_limit") or []
            print("- %s r%d: %s" % (Path(code).name, r["round"], "; ".join(
                "%s %s %.0f ms (limit %.0f ms)" % tuple(item) for item in over) or "every case within its limit"))
    loads = [(Path(c).name, r["round"], r["loadavg_before"][0], r["loadavg_after"][0])
             for c in trees for r in report["summary"][c]["rounds"]]
    print("\n1-minute load before / after: " + "; ".join("%s r%d %.1f / %.1f" % row for row in loads))
    for code in trees:
        steps = [r.get("steps") for r in report["summary"][code]["rounds"] if r.get("steps")]
        if not steps:
            continue
        table = steps[-1]["table"]
        labels = sorted({label for g in GROUPS for label in table[g]},
                        key=lambda label: -table["all"].get(label, {}).get("sum_ms", 0))
        print("\nSteps of %s (last round; sum ms / p95 ms per group)" % Path(code).name)
        print("| step | " + " | ".join(GROUPS) + " |")
        print("|---|" + "---|" * len(GROUPS))
        for label in labels:
            print("| %s | %s |" % (label, " | ".join(
                "%.0f / %.2f" % (table[g][label]["sum_ms"], table[g][label]["p95"]) if label in table[g] else "-"
                for g in GROUPS)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--code", action="append", required=True)
    parser.add_argument("--corpus", default=str(TOOL_DIR / "tests" / "tsql_corpus"))
    parser.add_argument("--categories", default="dml")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--steps", action="store_true")
    parser.add_argument("--only")
    parser.add_argument("--out")
    parser.add_argument("--worker", action="store_true")
    args = parser.parse_args(argv)
    if args.worker:
        if not args.out:
            parser.error("--worker needs --out")
        return worker(args)
    if args.only:
        known = {case["id"] for case in load_cases(args.corpus, args.categories.split(","))}
        unknown = sorted(set(args.only.split(",")) - known)
        if unknown:
            parser.error("--only names case ids that the categories %s do not have: %s" % (
                args.categories, ", ".join(unknown)))
    return run_rounds(args)


if __name__ == "__main__":
    sys.exit(main())
