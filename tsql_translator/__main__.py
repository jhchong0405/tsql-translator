"""Command line: ``python -m tsql_translator --to postgres|oracle [--schema FILE] [--mode read|write] [FILE | -]``.

The options give every argument of ``translate`` (``python -m tsql_translator --help``). Prints the translation to
stdout and each warning to stderr. Exit codes: 0 translated; 1 bad input (an argument, a file, a schema document,
another SQLGlot version: one ``error:`` line); 2 refused (code, position and message on stderr).
"""

from __future__ import annotations

import argparse
import json
import sys

from . import DEFAULT_ICU_COLLATIONS, MODES, TARGETS, Refused, __version__, translate
from .tsql import Unavailable


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(1, "%s: error: %s\n" % (self.prog, message))


def _marker(sql, line, column, length):
    lines = sql.split("\n")
    if line is None or column is None or not 1 <= line <= len(lines):
        return ""
    text = lines[line - 1].rstrip("\r")
    return "  %s\n  %s%s\n" % (text, " " * (column - 1), "^" * max(1, length or 1))


def main(argv: list[str] | None = None) -> int:
    """Run the command line with ``argv`` (default: ``sys.argv[1:]``); returns the exit code.

    >>> main(["--to", "postgres", "--version"])  # doctest: +SKIP
    """
    parser = _Parser(prog="python -m tsql_translator",
                     description="Translate one T-SQL statement to PostgreSQL 16 or Oracle 19c, or refuse it.")
    parser.add_argument("--to", required=True, choices=TARGETS, help="the target database")
    parser.add_argument("--schema", metavar="FILE", help="a catalogue document of the target (JSON, docs/schema.md)")
    parser.add_argument("--mode", choices=MODES, default="read", help="read (a query, default) or write")
    parser.add_argument("--profile", choices=("odoo",), help="the optional Odoo profile (docs/odoo.md)")
    parser.add_argument("--no-text-rules", action="store_true",
                        help="Read: compare text with the target rules (case- and space-sensitive)")
    parser.add_argument("--nchar-keep", action="store_true",
                        help="Oracle: keep N'..' literals, also a text that fits the character set")
    parser.add_argument("--charset", metavar="NAME",
                        help="Oracle: the NLS_CHARACTERSET of the database (unknown: only ASCII fits; not given: no "
                        "check)")
    parser.add_argument("--icu-collations", metavar="LIST", default=",".join(DEFAULT_ICU_COLLATIONS),
                        help="PostgreSQL: the ICU collations of the database, comma-separated; empty: none "
                        "(default: %(default)s)")
    parser.add_argument("--lang", default="en_US", help="Odoo profile: the language of translated fields "
                        "(default: %(default)s)")
    parser.add_argument("--company", type=int, default=1, help="Odoo profile: the company of company-dependent "
                        "fields (default: %(default)s)")
    parser.add_argument("--version", action="version", version="tsql-translator %s" % __version__)
    parser.add_argument("file", nargs="?", default="-", help="the T-SQL file (default: standard input)")
    args = parser.parse_args(argv)
    try:
        if args.file == "-":
            sql = sys.stdin.read()
        else:
            with open(args.file, encoding="utf-8") as handle:
                sql = handle.read()
        schema = None
        if args.schema:
            with open(args.schema, encoding="utf-8") as handle:
                schema = json.load(handle)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    try:
        icu = tuple(name.strip() for name in args.icu_collations.split(",") if name.strip())
        result = translate(sql, args.to, schema=schema, mode=args.mode, profile=args.profile,
                           text_rules=not args.no_text_rules, nchar_keep=args.nchar_keep, charset=args.charset,
                           icu_collations=icu, lang=args.lang, company=args.company)
    except Refused as refusal:
        where = "" if refusal.line is None else " at line %d" % refusal.line + (
            "" if refusal.column is None else ", column %d" % refusal.column)
        sys.stderr.write("refused %s%s: %s\n%s" % (refusal.code, where, refusal.message,
                                                   _marker(sql, refusal.line, refusal.column, refusal.length)))
        return 2
    except (ValueError, Unavailable) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    for note in result.warnings:
        print("warning %s: %s" % (note.code, note.text), file=sys.stderr)
    print(result.sql)
    return 0


if __name__ == "__main__":
    sys.exit(main())
