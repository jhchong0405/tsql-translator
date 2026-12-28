"""Write the facts table of the T-SQL translator (``tsql_facts_data.py``) from the measured SQL Server facts.

usage: python -I -B tools/tsql_target_facts.py [--write | --check] [--json PATH]

One module owns the target-type facts. The facts were measured on SQL Server 2022 CU26 (``tools/tsql_target_facts.json``: 1,861 facts of 2,812
statements, keyed by target type and then source family). This tool turns them into the data module
``tsql_facts_data.py`` (one row per target type, source family and field: the source value, the SQL Server result,
the error number, the evidence ids and the rule), which ``tsql_facts`` reads. ``--write`` writes the module,
``--check`` compares the module with the text that the JSON gives (exit 1 when they differ)
checks runs the same comparison and replays the facts through the model of ``tsql_facts``.
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent.parent
JSON_PATH = TOOL_DIR / "tools" / "tsql_target_facts.json"
DATA_PATH = TOOL_DIR / "tsql_translator" / "tsql_facts_data.py"
FORMAT = 1
FIELDS = ("target", "family", "field", "source", "result", "msg", "evidence", "rule")
BOUND_FIELDS = ("min", "max", "error_below", "error_above")
TOO_LONG = ("cut", "star", "error")
HEADER = ('"""Target-type facts of the T-SQL translator: generated data, read by ``tsql_facts``.\n\n'
          'Written by ``tools/tsql_target_facts.py --write`` from the SQL Server facts in '
          '``tools/tsql_target_facts.json``.\nChange the JSON and write it again, not this file: group gp of the static '
          'checks compares the two.\n'
          '"""\n')


def _evidence(value):
    found = value.get("evidence")
    if isinstance(found, dict):
        return [found]
    return list(found or [])


def _rule(value):
    if isinstance(value, list):
        return " | ".join("%s: %s (%s)" % (item.get("fact", ""), item.get("measurement", ""),
                                            item.get("sql_source", "")) for item in value)
    return value.get("rule", "") if isinstance(value, dict) else str(value)


def fact_rows(data):
    """[row] of the facts table (``FIELDS``) from the parsed JSON ``data``, in the JSON order."""
    rows = []
    for target, families in data["targets"].items():
        for family, fields in families.items():
            for field, value in fields.items():
                evidence = _evidence(value) if isinstance(value, dict) else []
                ids = tuple(item.get("id", "") for item in evidence)
                if field in BOUND_FIELDS and isinstance(value, dict) and "value" in value:
                    first = evidence[0] if evidence else {}
                    rows.append((target, family, field, str(first.get("fact", "")), str(value["value"]),
                                 first.get("msg"), ids, _rule(value)))
                else:
                    result, msg = "", None
                    if field == "part_1e":
                        msg = _part_msg(value)
                    elif field == "truncation":
                        result, msg = _truncation(target, family, value)
                    rows.append((target, family, field, "", result, msg, ids, _rule(value)))
    return rows


def _truncation(target, family, value):
    too_long, msg = value.get("too_long"), value.get("msg")
    if too_long not in TOO_LONG or isinstance(msg, int) != (too_long == "error"):
        raise SystemExit("the truncation entry of %s from %s needs too_long (one of %s), and msg only for error"
                         % (target, family, ", ".join(TOO_LONG)))
    return too_long, msg


def _part_msg(value):
    """The SQL Server error number that a ``part_1e`` row measured (its first "Msg n"), or None."""
    found = re.search(r"Msg (\d+)", _rule(value))
    return int(found.group(1)) if found else None


def facts_text(raw):
    """The text of ``tsql_facts_data.py`` for the JSON bytes ``raw``."""
    data = json.loads(raw)
    meta = data["meta"]
    counts = data["counts"]
    out = [HEADER, "FORMAT = %r" % FORMAT, "GENERATED_BY = 'tools/tsql_target_facts.py --write'",
           "SOURCE = 'tools/tsql_target_facts.json'", "DIGEST = %r" % hashlib.sha256(raw).hexdigest(),
           "ENGINE = %r" % meta["engine"], "COLLATION = %r" % meta["collation"],
           "COUNTS = %r" % ((counts["facts"], counts["statements"], counts["rules"]),),
           "FIELDS = %r" % (FIELDS,), "SUMMARY = ("]
    for target, summary in data["summary"].items():
        out.append("    %r," % ((target,) + tuple(summary[k] for k in ("range", "grid", "rounding",
                                                                         "check_order_or_overflow")),))
    out.append(")")
    out.append("FACTS = (")
    for row in fact_rows(data):
        out.append("    %r," % (row,))
    out.append(")")
    return "\n".join(out) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--json", default=str(JSON_PATH))
    args = parser.parse_args(argv)
    text = facts_text(Path(args.json).read_bytes())
    if args.write:
        DATA_PATH.write_text(text)
        print("wrote %s (%d lines)" % (DATA_PATH, text.count("\n")))
        return 0
    same = DATA_PATH.exists() and DATA_PATH.read_text() == text
    print("tsql_facts_data.py %s the JSON" % ("matches" if same else "DIFFERS FROM"))
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit(main())
