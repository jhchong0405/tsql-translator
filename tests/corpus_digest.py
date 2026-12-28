"""The digest of each corpus translation: ``corpus_digest.json`` of this folder.

usage: python -B tests/corpus_digest.py --check [--category C]...
       python -B tests/corpus_digest.py --write [--category C]... [--engine-results FILE]

Each case and target of ``tsql_corpus`` that must translate has one digest: the first 16 characters of the sha256 of
its SQL text, its keyword and its sorted warning ids. So a changed character in one translation is a failure that names
the case. The file holds no text: ``tests/static_checks/byte_equal.py`` shows the old and the new text.

``--check`` translates the cases and prints each digest that is missing, that differs or that has no case.
``--write`` translates them and writes the file again. Run it after a deliberate change of a translation or of the
corpus, and read the difference of the file.

The file has two parts. A digest is in ``proved`` when the engine check ran that translation and its result was right,
else in ``unproved``. ``--write`` keeps the part of a digest that did not change and puts each other one into
``unproved``. With ``--engine-results FILE`` (the file of ``tests/engines/check_tsql_engines.py --out``) it puts a
digest into ``proved`` when that run gave PASS or KNOWN for the same text and warnings.

Exit code: 0, or 1 when ``--check`` finds a difference.
"""
import argparse
import functools
import hashlib
import json
import sys
from pathlib import Path

PATH = Path(__file__).resolve().parent / "corpus_digest.json"
PARTS = ("proved", "unproved")
RIGHT = ("PASS", "KNOWN")


def digest(result):
    content = json.dumps([result.sql, result.keyword, sorted(note.id for note in result.warnings)], ensure_ascii=False)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]


@functools.lru_cache(maxsize=None)
def _rows(path):
    doc = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    out = {}
    for part in PARTS:
        for case_id, targets in doc.get(part, {}).items():
            for target, value in targets.items():
                if (case_id, target) in out:
                    raise ValueError("%s %s is in two parts of %s" % (case_id, target, path.name))
                out[(case_id, target)] = (value, part)
    return out


def read():
    """{(case id, target): (digest, part)} of the file."""
    return _rows(PATH)


def write(rows):
    """Write ``rows`` ({(case id, target): (digest, part)}), one line for each case and part."""
    parts = {part: {} for part in PARTS}
    for (case_id, target), (value, part) in sorted(rows.items()):
        parts[part].setdefault(case_id, {})[target] = value
    lines = []
    for part in PARTS:
        cases = ",\n".join("  %s: %s" % (json.dumps(case_id), json.dumps(targets))
                           for case_id, targets in parts[part].items())
        lines.append(' "%s": {\n%s\n }' % (part, cases) if cases else ' "%s": {}' % part)
    PATH.write_text("{\n%s\n}\n" % ",\n".join(lines), encoding="utf-8")
    _rows.cache_clear()


def pairs(cases):
    """[(case id, target)] that must translate."""
    return [(case["id"], target) for case in cases for target in ("oracle", "postgres")
            if not case["expect"][target].get("skip") and not case["expect"][target].get("refuse")]


def problem(case_id, target, result):
    """The difference between a translation and its digest, or None."""
    known, found = read().get((case_id, target)), digest(result)
    if known is None:
        return "no digest: read the translation, then run tests/corpus_digest.py --write: %s" % result.sql
    if known[0] != found:
        return "the digest is %s, the file has %s (byte_equal.py shows the old text): %s %s %s" % (
            found, known[0], result.keyword, sorted(note.id for note in result.warnings), result.sql)
    return None


def stale(cases):
    """The digests of the file with no case and target of ``cases`` (the whole corpus) that must translate."""
    return sorted(set(read()) - set(pairs(cases)))


def unproved(cases):
    """(the number of the digests of ``cases`` that no engine run proved, the number of all their digests)."""
    parts = [read()[key][1] for key in pairs(cases) if key in read()]
    return parts.count("unproved"), len(parts)


def accept(accepted):
    """Put the digests of ``accepted`` ({(case id, target): digest}: right results of an engine run) into ``proved``;
    returns the keys whose digest changed."""
    rows = dict(read())
    changed = [key for key, value in accepted.items() if rows.get(key, (None,))[0] != value]
    rows.update({key: (value, "proved") for key, value in accepted.items()})
    write(rows)
    return changed


def right_pairs(path, results):
    """The keys of ``results`` whose text and warnings the engine run of the file ``path`` ran with a right result."""
    items, out = json.loads(Path(path).read_text(encoding="utf-8"))["results"], set()
    wrong = {item["id"] for item in items if item["target"] == "mssql"}
    for item in items:
        key, record = (item["id"], item["target"]), item["record"]
        if item["status"] in RIGHT and item["id"] not in wrong and key in results \
                and record.get("translation") == results[key].sql \
                and sorted(record.get("warnings") or ()) == sorted(note.id for note in results[key].warnings):
            out.add(key)
    return out


def translate(cases):
    """({(case id, target): Translation}, [a line for each pair that must translate and is refused])."""
    import check_tsql
    from tsql_translator import tsql
    from tsql_translator import tsql_schema
    schemas = check_tsql.load_schemas(tsql_schema)
    by_id = {case["id"]: case for case in cases}
    results, refused = {}, []
    for case_id, target in pairs(cases):
        result = check_tsql.translate_case(tsql, schemas, by_id[case_id], target, frozenset())
        if result.ok:
            results[(case_id, target)] = result
        else:
            refused.append("%s %s: refused %s" % (case_id, target, result.refusal.id))
    return results, refused


def updated(results, cases, whole, engine_results=None):
    """The rows of the file after a new translation of ``cases``, a part of the corpus ``whole``."""
    old, selected = read(), set(pairs(cases))
    proved = right_pairs(engine_results, results) if engine_results else ()
    rows = {key: old[key] for key in pairs(whole) if key in old and key not in selected}
    for key, result in results.items():
        value = digest(result)
        rows[key] = (value, "proved" if key in proved or old.get(key) == (value, "proved") else "unproved")
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true")
    action.add_argument("--write", action="store_true")
    parser.add_argument("--category", action="append")
    parser.add_argument("--engine-results", metavar="FILE")
    args = parser.parse_args(argv)
    sys.path[:0] = [str(path) for path in (PATH.parents[1], PATH.parent) if str(path) not in sys.path]
    import check_tsql
    whole = check_tsql.load_corpus(check_tsql.CATEGORIES)
    cases = [case for case in whole if not args.category or case["category"] in args.category]
    results, refused = translate(cases)
    old = read()
    changed = [key for key, result in results.items() if old.get(key, (None,))[0] != digest(result)]
    gone = stale(whole)
    for line in refused:
        print("REFUSED  %s" % line)
    if args.write:
        rows = updated(results, cases, whole, args.engine_results)
        write(rows)
        print("%s: %d digests, %d of them not proved on an engine; %d new or changed, %d removed" % (
            PATH.name, len(rows), sum(part == "unproved" for _, part in rows.values()), len(changed),
            len(set(old) - set(rows))))
        return 0
    for key in changed:
        print("DIFF  %s %s: %s" % (*key, problem(*key, results[key])))
    for key in gone:
        print("STALE  %s %s: no case and target that must translate" % key)
    print("%s: %d digest(s) checked, %d different or missing, %d stale" % (
        PATH.name, len(results), len(changed), len(gone)))
    return 1 if changed or gone or refused else 0


if __name__ == "__main__":
    sys.exit(main())
