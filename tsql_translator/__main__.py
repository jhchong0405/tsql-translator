"""Command line: ``tsql-translate --to postgres|oracle [--schema FILE] [--mode read|write] [FILE | -]`` (also ``python
-m tsql_translator ..``).

The options give every argument of ``translate`` (``tsql-translate --help``). Prints the translation to stdout and
each warning to stderr. A file or the standard input is UTF-8 text, or the UTF-16 text that its byte order mark
names; the output is UTF-8. Exit codes: 0 translated; 1 bad input (an argument, a file, a schema document, another
SQLGlot version: one ``error:`` line); 2 refused (code, position and message on stderr).
"""

from __future__ import annotations

import argparse
import codecs
import json
import os
import re
import sys

from . import DEFAULT_ICU_COLLATIONS, MODES, TARGETS, Refused, Unavailable, __version__, translate

COMMAND = "tsql-translate"
MARKS = ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"))


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(1, "%s: error: %s\n" % (self.prog, message))


def _marker(sql, line, column, length):
    lines = re.split("\r\n|\r|\n", sql)
    if line is None or column is None or not 1 <= line <= len(lines):
        return ""
    text = lines[line - 1]
    indent = "".join("\t" if char == "\t" else " " for char in text[:column - 1]).ljust(column - 1)
    return "  %s\n  %s%s\n" % (text, indent, "^" * max(1, length or 1))


def _read_text(path=None):
    name = "standard input" if path is None else path
    if path is not None:
        with open(path, "rb") as handle:
            data = handle.read()
    elif hasattr(sys.stdin, "buffer"):
        data = sys.stdin.buffer.read()
    else:
        return sys.stdin.read()
    mark, encoding = next((item for item in MARKS if data.startswith(item[0])), (b"", "utf-8"))
    try:
        text = data[len(mark):].decode(encoding)
    except UnicodeDecodeError as exc:
        raise ValueError("%s: not %s text at byte %d" % (name, encoding.upper(), len(mark) + exc.start)) from None
    if "\0" in text:
        raise ValueError("%s: a NUL character in the text; save it as UTF-8, or as UTF-16 with a byte order mark" % name)
    return text


def _read_schema(path):
    text = _read_text(path)
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ValueError("%s: %s" % (path, exc)) from None


def _write_utf8():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")


def _command():
    name = os.path.basename(sys.argv[0]) if sys.argv else ""
    return COMMAND if name.startswith(COMMAND) else "python -m tsql_translator"


def _parser():
    parser = _Parser(prog=_command(),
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
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the command line with ``argv`` (default: ``sys.argv[1:]``); returns the exit code.

    >>> main(["--to", "postgres", "--version"])  # doctest: +SKIP
    """
    _write_utf8()
    args = _parser().parse_args(argv)
    try:
        sql = _read_text() if args.file == "-" else _read_text(args.file)
        schema = _read_schema(args.schema) if args.schema else None
    except (OSError, ValueError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    try:
        icu = tuple(name.strip() for name in args.icu_collations.split(",") if name.strip())
        result = translate(sql, args.to, schema=schema, mode=args.mode, profile=args.profile,
                           text_rules=not args.no_text_rules, nchar_keep=args.nchar_keep, charset=args.charset,
                           icu_collations=icu, lang=args.lang, company=args.company)
    except Refused as refusal:
        sys.stderr.write("refused %s%s: %s\n%s" % (refusal.code, refusal.where, refusal.message,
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
