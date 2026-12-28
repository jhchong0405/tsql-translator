#!/usr/bin/env python3
import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(TOOL_DIR), str(TOOL_DIR / "tests" / "engines")]

import check_tsql_engines as engines
import tsql_engine as eng

USAGE = """Add cases that no generator makes to tests/tsql_corpus, with the results of an engine run.

A case file is a JSON list of corpus cases without expect.mssql: id (<category>/<name>), category, rules, tsql, mode,
check, options, schema (fixture or none), ordered, why, clock (true when the rows hold the date of the day of the run),
and expect with oracle and postgres (refuse, warnings, known, known_rows, known_error, skip).

A result file is a JSON list of runs: id, category, mode, tsql, check, mssql and mssql_check (ok, columns, rows,
row_count, affected, error), clock_date (the date of SQL Server at the run, yyyy-mm-dd; a clock case needs it), and for
each target of targets its status (EQUAL, SILENT, LOUD, REFUSED, ..), detail, warnings, result and result_check. A case
takes the run that has its category, mode, T-SQL and check query. When different runs have them, it takes the one that
has its id.

A case is added only when SQL Server gave an answer and each target did what the case expects. The other cases stay
out, with the reason, and the exit code is 1. Without --write no file changes.
"""
CORPUS = TOOL_DIR / "tests" / "tsql_corpus"
MARKS = TOOL_DIR / "tools" / "tsql_expect_marks.json"
CATEGORIES = ("select", "funcs", "dates", "query", "dml", "schemas")
TARGETS = ("oracle", "postgres")
KEEP_ROWS = 100
LOGIN_ERRORS = frozenset({4060, 18452, 18456})
NO_RESULT = {"columns": None, "rows": None, "row_count": None, "affected": None, "check_columns": None,
             "check_rows": None, "check_row_count": None, "error": None, "truncated": False}
SAME_INPUT = ("tsql", "mode", "check", "db")
RUN_INPUT = ("category", "mode", "tsql", "check")
CLOCK_DATE = re.compile(r"\d{4}-\d\d-\d\d")
KEYS = ("id", "category", "rules", "probe", "tsql", "mode", "options", "schema", "db", "check", "ordered", "expect",
        "proof", "proof_check", "note")
NOTE_BEFORE_EXPECT = KEYS[:11] + ("note",) + KEYS[11:14]
WHY_AFTER_PROBE = KEYS[:4] + ("why",) + KEYS[4:14]


def databases(name):
    return {"mssql": name, "oracle": name.upper(), "postgres": name}


FIXTURE_DB = databases(engines.SHARED)
SCHEMAS_DB = dict(databases("probe_schemas"), postgres="probe_pg")


@dataclass(frozen=True)
class Owner:
    prefixes: dict
    source: str | None = None
    keys: tuple = KEYS
    refusals_in_rules: bool = False
    pins_blank_as_null: bool = False

    def owns(self, case):
        prefix = self.prefixes.get(case["category"])
        return (prefix is not None and case["id"].startswith("%s/%s" % (case["category"], prefix))
                and (case.get("probe") or {}).get("file") == self.source)


OWNERS = {
    "dates": Owner({"dates": ""}, "tsql_dates_cases.json", refusals_in_rules=True),
    "matrix": Owner({"query": "matrix_", "dml": "matrix_", "schemas": "matrix_"}, "tsql_finish_cases.json",
                    refusals_in_rules=True, pins_blank_as_null=True),
    "funcs": Owner({"funcs": ""}, "tsql_funcs_cases.json", NOTE_BEFORE_EXPECT),
    "class": Owner({"query": "class_", "schemas": "class_"}),
    "dml": Owner({"dml": "class_"}, keys=WHY_AFTER_PROBE),
    "write matrix": Owner({"dml": "mx_"}, keys=WHY_AFTER_PROBE),
}
BY_HAND = Owner(dict.fromkeys(CATEGORIES, ""), refusals_in_rules=True)


def load(category):
    return json.loads((CORPUS / ("%s.json" % category)).read_text(encoding="utf-8"))


def save(category, doc):
    text = json.dumps(doc, ensure_ascii=False, indent=1) + "\n"
    (CORPUS / ("%s.json" % category)).write_text(text, encoding="utf-8")


def recorded_cases(owner):
    return {case["id"]: case for category in owner.prefixes for case in load(category)["cases"] if owner.owns(case)}


def same_input(before, case):
    return before is not None and all(before[key] == case[key] for key in SAME_INPUT)


def replace_cases(category, owner, cases):
    doc = load(category)
    mine = [owner.owns(case) for case in doc["cases"]]
    others = [case for case, own in zip(doc["cases"], mine) if not own]
    foreign = [case["id"] for case in cases if case["category"] != category or not owner.owns(case)]
    taken = sorted({case["id"] for case in others} & {case["id"] for case in cases})
    if foreign or taken:
        raise SystemExit("%s.json: not a case of this generator: %s; the id of another case: %s"
                         % (category, foreign[:5], taken[:5]))
    first = mine.index(True) if True in mine else len(mine)
    doc["cases"] = others[:first] + cases + others[first:]
    save(category, doc)


def expect_marks():
    return json.loads(MARKS.read_text(encoding="utf-8"))


def apply_expect_marks(case, marks):
    targets = marks["cases"].get(case["id"], {})
    for target, mark in targets.items():
        entry = case["expect"][target]
        entry.update({key: mark[key] for key in ("refuse", "warnings") if key in mark})
        if mark.get("refuse"):
            entry.update(warnings=[], sql=None)
    refused = {case["expect"][target]["refuse"] for target in TARGETS} - {None}
    if targets and refused:
        case["rules"] = sorted(set(case["rules"]) | refused)
    case["rules"] = marks["rules"]["cases"].get(case["id"], case["rules"])


def mark_problems():
    marks = expect_marks()
    cases = {case["id"]: case for category in CATEGORIES for case in load(category)["cases"]}
    wrong = ["%s is not in the corpus" % name for name in sorted((set(marks["cases"]) | set(marks["rules"]["cases"]))
                                                                 - set(cases))]
    for name, targets in marks["cases"].items():
        wrong += ["%s %s: %s is %s in the corpus" % (name, target, key, cases[name]["expect"][target][key])
                  for target, mark in targets.items() for key in ("refuse", "warnings")
                  if name in cases and key in mark and cases[name]["expect"][target][key] != mark[key]]
    wrong += ["%s: the rules are %s in the corpus" % (name, cases[name]["rules"])
              for name, rules in marks["rules"]["cases"].items() if name in cases and cases[name]["rules"] != rules]
    return wrong


def _target(given):
    entry = {"sql": None, "refuse": given.get("refuse"), "warnings": sorted(set(given.get("warnings") or ())),
             "known": given.get("known")}
    entry.update({key: given[key] for key in ("skip", "known_rows", "known_error") if given.get(key) is not None})
    return entry


def corpus_case(owner, item, mssql=None):
    category, check = item["category"], item.get("check")
    mode = item.get("mode") or ("write" if check else "read")
    expect = {"mssql": mssql, **{target: _target((item.get("expect") or {}).get(target) or {}) for target in TARGETS}}
    rules = item["rules"]
    if owner.refusals_in_rules:
        rules = sorted(set(rules) | {expect[target]["refuse"] for target in TARGETS} - {None})
    no_proof = dict.fromkeys(TARGETS)
    values = {
        "id": "%s/%s" % (category, item["id"]), "category": category, "rules": list(rules),
        "probe": {"file": owner.source, "id": item["id"], "rule": None} if owner.source else None,
        "tsql": item["tsql"], "mode": mode, "options": dict(item.get("options") or {}),
        "schema": item.get("schema") or ("oracle_subset" if category == "schemas" else "fixture"),
        "db": dict(item.get("db") or (SCHEMAS_DB if category == "schemas" else databases("probe_" + category))),
        "check": check,
        "ordered": item["ordered"] if "ordered" in item else eng.tsql_order_info(check or item["tsql"])[0],
        "expect": expect, "proof": no_proof, "proof_check": item.get("proof_check") or dict(no_proof),
        "note": item["why"], "why": item["why"]}
    return {key: values[key] for key in owner.keys}


def _pin_blank_as_null(case):
    for target in TARGETS:
        entry, rows = case["expect"][target], case["expect"]["mssql"]["rows"]
        if entry["known"] == "empty_vs_null" and "known_rows" not in entry and rows is not None:
            entry["known_rows"] = [[None if value == "" else value for value in row] for row in rows]


def _is_answer(text):
    return (text.startswith("Msg ") and not eng._fatal("mssql", text)
            and engines.message_number(text) not in LOGIN_ERRORS)


def reference(ref, chk, write):
    failed = next((run for run in (ref, chk) if run is not None and not run.get("ok")), None)
    if failed is not None:
        text = failed.get("error") or "no error text"
        if not _is_answer(text):
            raise ValueError(text)
        return dict(NO_RESULT, error=text)
    out = dict(NO_RESULT, affected=ref.get("affected") if write else None)
    for prefix, run in (("", ref), ("check_", chk)):
        if run is not None and run.get("columns"):
            out.update({prefix + "columns": run["columns"], prefix + "rows": run["rows"][:KEEP_ROWS],
                        prefix + "row_count": run["row_count"]})
            out["truncated"] = out["truncated"] or len(run["rows"]) > KEEP_ROWS
    return out


def _make_database(name, category, shared):
    eng.create_db("mssql", name, drop_first=True)
    eng.load_fixture("mssql", name)
    if not shared:
        eng.load_extras("mssql", name, category)


def _run(case, clock, names, counters):
    public = case["db"]["mssql"]
    name, mapping = names.private(public, case["category"]), names.mapping(case)
    text, check = (engines.rename_text(case[key], mapping) for key in ("tsql", "check"))
    if counters.get(name) and (case["mode"] == "write" or engines.names_a_counter(counters[name], text, check)):
        eng.reset_counters("mssql", name, eng.sequence_starts(case["category"], "mssql"))
    ref, chk = engines.go("mssql", text, check, name)
    out = reference(engines.public_names(ref, name, public), chk, case["mode"] == "write")
    if clock:
        out["clock_date"] = engines.clock_today(name)
        if out["clock_date"] is None:
            raise ValueError("SQL Server gives no date")
    return out


def record(cases, clocks, prefix, make_databases=False):
    names = engines.Names(prefix, private_fixture=make_databases)
    if make_databases and names.identity:
        raise SystemExit("--make-dbs drops its databases at the end: use another --db-prefix than probe")
    wanted, made, counters, found, failed = {}, [], {}, {}, {}
    for case in cases:
        public = case["db"]["mssql"]
        wanted.setdefault(names.private(public, case["category"]), (case["category"], public))
    try:
        for name, (category, public) in wanted.items():
            if make_databases and name.lower() != public.lower():
                made.append(name)
                _make_database(name, category, public.lower() == engines.SHARED)
            elif not eng.exists_db("mssql", name):
                raise SystemExit("the SQL Server database %s does not exist: use --make-dbs, or build it with "
                                 "check_tsql_engines.py --db-prefix %s --category %s --keep-dbs"
                                 % (name, prefix, category))
            counters[name] = public.lower() != engines.SHARED and category != "schemas" \
                and eng.counter_objects("mssql", name)
        for case in cases:
            try:
                found[case["id"]] = _run(case, case["id"] in clocks, names, counters)
            except ValueError as error:
                failed[case["id"]] = str(error)
    finally:
        for name in made:
            eng.drop_db("mssql", name)
        eng.close_all()
    return found, failed


def load_results(paths):
    found = {}
    for path in paths:
        for run in json.loads(Path(path).read_text(encoding="utf-8")):
            found.setdefault(tuple(run.get(name) for name in RUN_INPUT), []).append(run)
    return found


def _unproved(target, case, got):
    entry, status, detail = case["expect"][target], got.get("status"), got.get("detail") or ""
    if entry.get("skip"):
        return None
    if entry["refuse"]:
        proved = status == "REFUSED" and detail.startswith(entry["refuse"] + ":")
        return None if proved else "%s: expects %s, gives %s %s" % (target, entry["refuse"], status, detail)
    hidden = sorted(set(entry["warnings"]) - set(got.get("warnings") or ()))
    if hidden and status != "REFUSED":
        return "%s: does not show %s" % (target, ", ".join(hidden))
    if status == "EQUAL":
        return None
    if entry["known"] and status in ("SILENT", "LOUD") and got.get("result"):
        dml, *order = engines.row_order(case)
        judged, detail = engines.judge_known(entry, detail, dml, got["result"], got.get("result_check"), target, *order)
        if judged == "KNOWN":
            return None
    return "%s: %s %s" % (target, status, detail)


def measured(case, results, clock=False):
    runs = results.get(tuple(case[name] for name in RUN_INPUT), [])
    runs = [run for run in runs if run["id"] == case["id"]] or runs
    if not runs:
        return None, None
    run = runs[0]
    if any(other[key] != run[key] for other in runs for key in ("mssql", "mssql_check", "targets")):
        return None, "%d different results have its T-SQL and none has its id" % len(runs)
    try:
        mssql = reference(run["mssql"], run["mssql_check"], case["mode"] == "write")
    except ValueError as error:
        return None, "SQL Server gave no answer: %s" % error
    problems = [_unproved(target, case, run["targets"].get(target) or {}) for target in TARGETS]
    if clock:
        mssql["clock_date"] = run.get("clock_date")
        if not CLOCK_DATE.fullmatch(mssql["clock_date"] or ""):
            problems.append("its run has no clock_date (the date of SQL Server, yyyy-mm-dd)")
    problems = [problem for problem in problems if problem]
    return (None, "; ".join(problems)) if problems else (mssql, None)


def build(owner, items, fresh=None):
    ids = [(item["category"], item["id"]) for item in items]
    if len(ids) != len(set(ids)):
        raise SystemExit("duplicate case ids: %s" % sorted({name for name in ids if ids.count(name) > 1}))
    kept, marks = recorded_cases(owner), expect_marks()
    built, waiting = [], []
    for item in items:
        case = corpus_case(owner, item)
        before = kept.get(case["id"])
        same = same_input(before, case) and ("clock_date" in before["expect"]["mssql"]) == bool(item.get("clock"))
        mssql = (fresh or {}).get(case["id"]) or (before["expect"]["mssql"] if same else item.get("mssql"))
        if mssql is None:
            waiting.append(case)
            continue
        case["expect"]["mssql"] = mssql
        if owner.pins_blank_as_null:
            _pin_blank_as_null(case)
        for target in TARGETS if same and before["options"] == case["options"] else ():
            if case["expect"][target]["refuse"] is None:
                case["expect"][target]["sql"] = before["expect"][target]["sql"]
        apply_expect_marks(case, marks)
        built.append(case)
    return built, waiting


def write(owner, built, waiting):
    kept = set(recorded_cases(owner))
    lost = sorted({case["id"] for case in waiting} & kept)
    if lost:
        raise SystemExit("%d changed case(s) have no SQL Server result for the new input (run --record first): %s"
                         % (len(lost), ", ".join(lost[:5])))
    gone = sorted(kept - {case["id"] for case in built})
    for category in owner.prefixes:
        replace_cases(category, owner, [case for case in built if case["category"] == category])
    for name in gone:
        print("removed: %s" % name)
    print("%d cases written" % len(built))


def options(description):
    parser = argparse.ArgumentParser(description=description, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list", action="store_true", help="print the case ids and the T-SQL (the default)")
    parser.add_argument("--write", action="store_true",
                        help="write the cases into tests/tsql_corpus with the SQL Server results that it holds")
    parser.add_argument("--record", action="store_true",
                        help="run the cases without a result on SQL Server 2022, then --write")
    parser.add_argument("--rerecord", action="store_true",
                        help="run every case (or those of --only) again, then --write")
    parser.add_argument("--results", action="append", default=[], metavar="FILE",
                        help="take the results of the cases without one from a result file (tools/corpus_cases.py "
                             "--help gives its form), then --write")
    parser.add_argument("--only", default="", metavar="PREFIX", help="list or record only the ids with this prefix")
    parser.add_argument("--make-dbs", action="store_true",
                        help="make the private databases of --db-prefix for this run and drop them at the end")
    parser.add_argument("--db-prefix", default="tsqlt", help="the private databases <prefix>_<category> to use")
    parser.add_argument("--env-dir", help="folder of dbs.env and dbs-mssql.env")
    return parser


def run(owner, make, description, argv=None):
    args = options(description).parse_args(argv)
    items = make()
    built, waiting = build(owner, items)
    chosen = [case for case in built + waiting if case["id"].split("/", 1)[1].startswith(args.only)]
    clocks = {"%s/%s" % (item["category"], item["id"]) for item in items if item.get("clock")}
    found, failed = {}, {}
    if args.results:
        results = load_results(args.results)
        for case in waiting:
            mssql, problem = measured(case, results, case["id"] in clocks)
            if mssql is not None:
                found[case["id"]] = mssql
            elif problem:
                failed[case["id"]] = problem
        built, waiting = build(owner, items, found)
    if args.record or args.rerecord:
        if args.env_dir:
            eng.set_env_dir(args.env_dir)
        due = {case["id"] for case in (chosen if args.rerecord else waiting)} & {case["id"] for case in chosen}
        fresh, failed = record([case for case in chosen if case["id"] in due], clocks, args.db_prefix, args.make_dbs)
        print("%d results recorded" % len(fresh))
        built, waiting = build(owner, items, {**found, **fresh})
    elif not (args.write or args.results):
        for case in chosen:
            print("%s | %s" % (case["id"], case["tsql"]))
    for name, text in failed.items():
        print("not recorded: %s -- %s" % (name, text[:200]))
    if args.write or args.results or args.record or args.rerecord:
        write(owner, built, waiting)
    for case in waiting:
        print("no SQL Server result: %s" % case["id"])
    print("%d cases, %d without a SQL Server result" % (len(items), len(waiting)))
    return 1 if failed else 0


def _case_by_hand(raw):
    category, _, name = raw["id"].partition("/")
    schema = raw.get("schema", "fixture")
    item = dict(raw, id=name, why=raw.get("why") or raw.get("note"),
                schema="fixture" if schema is True else schema or "none")
    case = corpus_case(BY_HAND, item)
    if category != raw["category"] or not name or not item["why"]:
        raise SystemExit("%s: a case needs the id <category>/<name> and a why" % raw["id"])
    if any(owner.owns(case) for owner in OWNERS.values()):
        raise SystemExit("%s: a generator makes the cases with this id prefix" % raw["id"])
    return case


def add_cases(raw_cases, results):
    cases = [_case_by_hand(raw) for raw in raw_cases]
    docs = {category: load(category) for category in sorted({case["category"] for case in cases})}
    places = {old["id"]: (doc["cases"], n) for doc in docs.values() for n, old in enumerate(doc["cases"])}
    added, held = [], {}
    for raw, case in zip(raw_cases, cases):
        name, (kept, n) = case["id"], places.get(case["id"], (docs[case["category"]]["cases"], None))
        before = None if n is None else kept[n]
        clock = bool(raw.get("clock")) or before is not None and "clock_date" in before["expect"]["mssql"]
        mssql, problem = measured(case, results, clock)
        if name in added or before is not None and not same_input(before, case):
            problem = "the corpus has another case with this id"
        elif before is not None and any(owner.owns(before) for owner in OWNERS.values()):
            problem = "a generator makes the case with this id"
        if problem or mssql is None:
            held[name] = problem or "no result"
            continue
        case["expect"]["mssql"] = mssql
        if n is None:
            kept.append(case)
        else:
            kept[n] = case
        added.append(name)
    return docs, added, held


def main(argv=None):
    parser = argparse.ArgumentParser(description=USAGE, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("cases", nargs="+", help="case files")
    parser.add_argument("--results", action="append", required=True, metavar="FILE", help="result files")
    parser.add_argument("--write", action="store_true", help="write the added cases into tests/tsql_corpus")
    args = parser.parse_args(argv)
    raw_cases = [case for path in args.cases for case in json.loads(Path(path).read_text(encoding="utf-8"))]
    docs, added, held = add_cases(raw_cases, load_results(args.results))
    for name in added:
        print("added: %s" % name)
    for name, reason in held.items():
        print("stays out: %s -- %s" % (name, " ".join(reason.split())[:300]))
    if args.write:
        for category, doc in docs.items():
            save(category, doc)
    print("%d cases: %d %s, %d stay out"
          % (len(raw_cases), len(added), "added" if args.write else "to add", len(held)))
    return 1 if held else 0


if __name__ == "__main__":
    sys.exit(main())
