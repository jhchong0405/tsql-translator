"""The byte-equal check of the corpus (no engine, no database).

The head runs in this process: ``tsql_edges.ledger_check`` is wrapped to read the ledger of each statement
(``tsql_edges.ledger_of``), and an edge whose decision is not "identity" marks the statement as edged (its SQL may
differ by design). The base is ``git archive``d into a temporary folder and runs in a subprocess with that folder
first on ``sys.path`` (``--worker``). Both read the catalogues of the head's corpus. A translation compares its
SQL text; a refusal compares its refusal id (a message may change its words). The result counts the equal, the
edged and the different statements and lists the differences: a different statement with no non-identity edge is
a FAIL (a rule changed a statement that the edge pass did not touch).

usage: python -I -B tests/static_checks/byte_equal.py --base <rev> [--category c ..] [--limit n] [--out file]
  
"""

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parents[2]
CORPUS = TOOL_DIR / "tests" / "tsql_corpus"
CATEGORIES = ("select", "funcs", "dates", "query", "dml", "schemas")
TARGETS = ("oracle", "postgres")


def load_cases(categories=CATEGORIES, limit=None, corpus=CORPUS):
    """[case] of the corpus categories, at most ``limit`` cases of each category."""
    out = []
    for category in categories:
        doc = json.loads((Path(corpus) / ("%s.json" % category)).read_text(encoding="utf-8"))
        cases = doc["cases"] if limit is None else doc["cases"][:limit]
        out.extend({"id": c["id"], "category": c["category"], "tsql": c["tsql"], "mode": c["mode"],
                    "options": c.get("options") or {}, "schema": c.get("schema")} for c in cases)
    return out


def load_schemas(tsql_schema, corpus=CORPUS):
    """{(schema name, category, target): TsqlSchema} of the corpus catalogues (as check_tsql.load_schemas)."""
    fixture = json.loads((Path(corpus) / "schema_fixture.json").read_text(encoding="utf-8"))["catalogues"]
    out = {}
    for category, docs in fixture.items():
        for target in TARGETS:
            out[("fixture", category, target)] = tsql_schema.build(docs[target])
    for name, file_name in (("oracle_subset", "schema_oracle_subset.json"), ("pg_subset", "schema_pg_subset.json")):
        doc = json.loads((Path(corpus) / file_name).read_text(encoding="utf-8"))
        target = "oracle" if doc.get("kind") == "oracle" else "postgres"
        out[(name, "schemas", target)] = tsql_schema.build(doc)
    return out


def _record(case, target, result, edged):
    if result.ok:
        return [case["id"], target, True, result.sql, edged]
    return [case["id"], target, False, result.refusal.id, edged]


def translate_all(cases, capture=False, disabled=frozenset(), corpus=CORPUS):
    """[[case id, target, ok, SQL or refusal id, the number of non-identity edges or None]] of ``cases`` on both
    targets with the ``tsql`` of ``sys.path``; ``capture`` reads the edge ledger of each statement."""
    from tsql_translator import tsql
    from tsql_translator import tsql_schema
    schemas = load_schemas(tsql_schema, corpus)
    held = {}
    original = None
    if capture:
        from tsql_translator import tsql_edges
        original = tsql_edges.ledger_check

        def ledger_check(root, rc):
            ledger = tsql_edges.ledger_of(rc)
            held["edged"] = sum(1 for edge in (ledger or ()) if edge.decision not in (None, "identity"))
            return original(root, rc)
        tsql_edges.ledger_check = ledger_check
    out = []
    try:
        for case in cases:
            for target in TARGETS:
                held.pop("edged", None)
                options = tsql.Options(**case["options"])
                schema = schemas.get((case.get("schema"), case["category"], target))
                context = tsql.Context(target=target, mode=case["mode"], schema=schema, options=options)
                result = tsql.translate(case["tsql"], context, _disabled=frozenset(disabled))
                out.append(_record(case, target, result, held.get("edged") if capture else None))
    finally:
        if original is not None:
            from tsql_translator import tsql_edges
            tsql_edges.ledger_check = original
    return out


def compare(head, base):
    """{"equal", "edged", "differ": [(case id, target, head, base)], "missing"} of two record lists: a statement with
    a non-identity edge in the head is "edged" and not compared."""
    by_key = {(r[0], r[1]): r for r in base}
    out = {"equal": 0, "edged": 0, "differ": [], "missing": []}
    for record in head:
        key = (record[0], record[1])
        other = by_key.get(key)
        if other is None:
            out["missing"].append(key)
        elif record[4]:
            out["edged"] += 1
        elif (record[2], record[3]) == (other[2], other[3]):
            out["equal"] += 1
        else:
            out["differ"].append((record[0], record[1], record[3], other[3]))
    return out


def run_base(rev, cases, repo=TOOL_DIR):
    """The records of ``cases`` translated by the code of ``rev`` (git archive, a subprocess)."""
    with tempfile.TemporaryDirectory(prefix="tsql-byte-equal-") as folder:
        archive = subprocess.run(["git", "-C", str(repo), "archive", rev], check=True, capture_output=True).stdout
        subprocess.run(["tar", "-x", "-C", folder], input=archive, check=True)
        cases_file = Path(folder) / "byte_equal_cases.json"
        out_file = Path(folder) / "byte_equal_out.json"
        cases_file.write_text(json.dumps(cases), encoding="utf-8")
        subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--worker", folder,
                        str(cases_file), str(out_file), str(CORPUS)], check=True)
        return json.loads(out_file.read_text(encoding="utf-8"))


def _worker(folder, cases_file, out_file, corpus):
    sys.path.insert(0, folder)
    cases = json.loads(Path(cases_file).read_text(encoding="utf-8"))
    Path(out_file).write_text(json.dumps(translate_all(cases, corpus=corpus)), encoding="utf-8")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--worker"]:
        _worker(*argv[1:5])
        return 0
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", required=True)
    parser.add_argument("--category", action="append")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    if str(TOOL_DIR) not in sys.path:
        sys.path.insert(0, str(TOOL_DIR))
    cases = load_cases(tuple(args.category or CATEGORIES), args.limit)
    head = translate_all(cases, capture=True)
    base = run_base(args.base, cases)
    result = compare(head, base)
    print("byte-equal against %s: %d equal, %d edged (not compared), %d different, %d missing" % (
        args.base, result["equal"], result["edged"], len(result["differ"]), len(result["missing"])))
    for case_id, target, now, before in result["differ"][:40]:
        print("DIFF %s %s\n  head: %s\n  base: %s" % (case_id, target, " ".join(str(now).split())[:300],
                                                     " ".join(str(before).split())[:300]))
    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=1), encoding="utf-8")
    return 1 if result["differ"] or result["missing"] else 0


if __name__ == "__main__":
    sys.exit(main())
