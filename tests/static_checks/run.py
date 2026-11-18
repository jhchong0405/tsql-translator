"""Run the static checks alone, without the rest of check_tsql.py.

usage: python -I -B tests/static_checks/run.py [--verbose] [group ...]

The groups are the modules of the registry (``static_checks.GROUPS``: g0, ga to gg, gh, gr, gt, gv, gm, gl); no group
means every group. Use the probe venv (sqlglot 30.23.0). No engine, no database, no server. Prints one line per FAIL
(every line with --verbose), one line per check that this environment cannot run (NOT RUN, no PASS) and the counts;
exits 1 when a check fails.
"""

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main(argv=None):
    for path in (str(HERE.parent), str(HERE.parents[1])):
        if path not in sys.path:
            sys.path.insert(0, path)
    import static_checks
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("groups", nargs="*", metavar="group")
    args = parser.parse_args(argv)
    unknown = [g for g in args.groups if g not in static_checks.GROUPS]
    if unknown:
        parser.error("unknown group(s) %s: the groups are %s" % (", ".join(unknown), ", ".join(static_checks.GROUPS)))
    failures = []

    def check(name, ok, detail=""):
        if args.verbose or not ok:
            print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("  -- " + str(detail)[:400]) if detail and not ok
                                else ""))
        if not ok:
            failures.append(name)
        return ok
    from tsql_translator import tsql_base, tsql_owner

    # the run-time provenance of the checks (off in the default path), and the fast walks of a translation for the
    # checks that call the rules outside one
    with tsql_owner.instrumented(), tsql_base.walks():
        count = static_checks.run(check, tuple(args.groups) or static_checks.GROUPS)
    if static_checks.NOT_RUN:
        print("NOT RUN: %d check(s) did not run in this environment (no PASS): %s" % (
            len(static_checks.NOT_RUN), "; ".join(static_checks.NOT_RUN)))
    print("%s: %d check function(s), %d failed check(s)" % ("FAILED" if failures else "OK", count, len(failures)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
