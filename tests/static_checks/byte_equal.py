"""The byte-equal check of the corpus against another revision (no engine, no database): run it before a change of
structure is merged, and to see the text of a translation whose digest changed (``tests/corpus_digest.py``).

usage: python -I -B tests/static_checks/byte_equal.py [--base REV] [--skip-edged] [--category C]... [--limit N]
                                                      [--out FILE]

The head runs in this process. The base (default: the merge base with the main branch) is ``git archive``d into a
temporary folder and runs in a subprocess with that folder first on ``sys.path`` (``--worker``). Both read the cases and
the catalogues of the head's corpus. Each translation is compared: the SQL text, the keyword, the sorted warning ids and
the returning list; of a refusal its id and whether an internal check made it (a message may change its words). Each
difference is printed with the field and the two texts, and the exit code is 1; it is 2 when there is nothing to compare.

``--skip-edged`` does not compare a statement with an implicit conversion that the edge pass decided in another way than
"identity" (read from the ledger, ``tsql_edges.ledger_of``): use it only when such a conversion changes by design.
"""

import argparse
import contextlib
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
    from static_checks import helpers
    refusal = result.refusal
    return {"id": case["id"], "target": target, "edged": edged, "translation": {
        "sql": result.sql, "keyword": result.keyword, "warnings": sorted(note.id for note in result.warnings),
        "returning": result.returning, "refusal": refusal and refusal.id,
        "internal": helpers.internal_refusal(result) is not None}}


def translate_all(cases, capture=False, disabled=frozenset(), corpus=CORPUS):
    """The records of ``cases`` on both targets with the ``tsql`` of ``sys.path``, in their JSON form; ``capture`` reads
    the number of non-identity edges of each statement from its ledger."""
    if str(TOOL_DIR / "tests") not in sys.path:
        sys.path.append(str(TOOL_DIR / "tests"))
    from tsql_translator import tsql
    from tsql_translator import tsql_schema
    schemas = load_schemas(tsql_schema, corpus)
    held = {}
    watch = contextlib.nullcontext()
    if capture:
        from tsql_translator import tsql_edges
        original = tsql_edges.ledger_check

        def ledger_check(root, rc):
            ledger = tsql_edges.ledger_of(rc)
            held["edged"] = sum(1 for edge in (ledger or ()) if edge.decision not in (None, "identity"))
            return original(root, rc)
        from static_checks import helpers
        watch = helpers.patched("ledger_check", ledger_check)
    out = []
    with watch:
        for case in cases:
            for target in TARGETS:
                held.pop("edged", None)
                options = tsql.Options(**case["options"])
                schema = schemas.get((case.get("schema"), case["category"], target))
                context = tsql.Context(target=target, mode=case["mode"], schema=schema, options=options)
                result = tsql.translate(case["tsql"], context, _disabled=frozenset(disabled))
                out.append(_record(case, target, result, held.get("edged") if capture else None))
    return json.loads(json.dumps(out))


def compare(head, base, skip_edged=False):
    """{"equal", "edged", "differ": [(case id, target, field, head, base)], "missing"} of two record lists; with
    ``skip_edged`` a statement with a non-identity edge in the head is "edged" and not compared."""
    by_key = {(r["id"], r["target"]): r["translation"] for r in base}
    out = {"equal": 0, "edged": 0, "differ": [], "missing": []}
    for record in head:
        key, now = (record["id"], record["target"]), record["translation"]
        before = by_key.get(key)
        if before is None:
            out["missing"].append(key)
        elif skip_edged and record["edged"]:
            out["edged"] += 1
        elif now == before:
            out["equal"] += 1
        else:
            field = next(name for name in now if now[name] != before[name])
            out["differ"].append((*key, field, now[field], before[field]))
    return out


def _git(*arguments):
    done = subprocess.run(["git", "-C", str(TOOL_DIR), *arguments], capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else None


def default_base():
    """(revision, None) of the merge base with the main branch, or (None, the reason why there is none)."""
    base = next(filter(None, (_git("merge-base", "HEAD", ref) for ref in ("origin/main", "main"))), None)
    if base is None:
        return None, "no branch origin/main or main: name the base with --base"
    if base == _git("rev-parse", "HEAD") and not _git("status", "--porcelain", "--", "tsql_translator"):
        return None, "HEAD is the merge base with the main branch and the package has no change: nothing to compare"
    return base, None


def _shown(text, other):
    """``text`` on one line, from a little before its first difference with ``other``."""
    text, other = str(text), str(other)
    at = next((i for i, (a, b) in enumerate(zip(text, other)) if a != b), min(len(text), len(other)))
    return ("" if at <= 60 else "..") + " ".join(text[max(0, at - 60):at + 240].split())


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
    parser.add_argument("--base")
    parser.add_argument("--skip-edged", action="store_true")
    parser.add_argument("--category", action="append")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    if str(TOOL_DIR) not in sys.path:
        sys.path.insert(0, str(TOOL_DIR))
    base, problem = (args.base, None) if args.base else default_base()
    if problem:
        print(problem)
        return 2
    cases = load_cases(tuple(args.category or CATEGORIES), args.limit)
    result = compare(translate_all(cases, capture=args.skip_edged), run_base(base, cases), args.skip_edged)
    print("byte-equal against %s: %d equal, %d edged (not compared), %d different, %d missing" % (
        base, result["equal"], result["edged"], len(result["differ"]), len(result["missing"])))
    for case_id, target, field, now, before in result["differ"][:40]:
        print("DIFF %s %s %s\n  head: %s\n  base: %s" % (case_id, target, field, _shown(now, before),
                                                        _shown(before, now)))
    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=1), encoding="utf-8")
    return 1 if result["differ"] or result["missing"] else 0


if __name__ == "__main__":
    sys.exit(main())
