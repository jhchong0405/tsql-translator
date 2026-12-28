"""Engine checks of the translator: the corpus on SQL Server 2022, Oracle and PostgreSQL 16.

usage: python check_tsql_engines.py [--category C]... [--only ID[,ID]] [--rule PREFIX] [--disable-rule ID]...
                                    [--mutate-expected CASE]... [--accept-golden] [--out FILE] [--env-dir DIR]
                                    [--db-prefix NAME] [--keep-dbs] [--reuse-dbs] [--build-shared-fixture] [--quiet]
                                    [--private-fixture [--write-fixture-digest]] [--accept-reference]
                                    [--gate] [--no-type-lane] [--error-numbers]

Run it with a Python that has pymssql, psycopg, oracledb, sqlglot 30.23.0 and this package
(``pip install -e ".[engines]"``); ``run_engines.sh`` starts the engines and runs it.
The engines are SQL Server 2022, Oracle XE 18c and PostgreSQL 16; the connection settings come from ``dbs.env``
(``PG_*``, ``ORA_*``) and ``dbs-mssql.env`` (``MSSQL_*``) of ``--env-dir`` (default ``TSQL_ENV_DIR``, else
``tests/engines/env``). The passwords are read in code and never printed.

Databases:
* The shared ``probe_fixture`` (all three engines) is read only. Its digest is verified at the start (the rows of
  ``tsql_fixture/fixture_digest.json``); ``--build-shared-fixture`` builds it first (fresh throwaway engines only:
  ``run_engines.sh``). ``--private-fixture`` builds the fixture as the private database ``<prefix>_fixture``
  instead (for engines whose ``probe_fixture`` holds another version of the fixture) and runs the cases of
  ``probe_fixture`` there (a SQL Server value that is the private name, as ``DB_NAME()``, is read as
  ``probe_fixture``); ``--write-fixture-digest`` then writes the digest file from it (after a change of
  ``tsql_fixture/fixture.py``).
* The category databases of the corpus (``probe_select``, ``probe_funcs``, ``probe_dates``, ``probe_dml``,
  ``probe_query``) are built as private databases ``<db-prefix>_<category>`` (default prefix ``tsqlt``) with
  the fixture and ``tsql_fixture/extras/<category>.<engine>.sql``, and dropped at the end (``--keep-dbs`` keeps
  them; ``--reuse-dbs`` uses them as they are, without a new build). A database name in the T-SQL text and in the
  catalogue documents is changed to the private name, and the engines run that translation. The digest, the golden
  text and the ``translation`` of ``--out`` are those of the translation with the names of the corpus.
  ``--db-prefix probe`` uses the corpus names themselves (no name change): it drops and builds the probe databases.
* The schemas cases use databases that exist already: ``probe_schemas`` and the other databases that the cases name
  on SQL Server, ``PROBE_SCHEMAS`` on Oracle (with the owners, links and synonyms of
  ``tsql_corpus/schema_oracle_subset.json``) and ``probe_pg`` on PostgreSQL (``schema_pg_subset.json``). This
  repository has no tool that builds them; when they are missing (for example on fresh containers) the schemas cases
  are SKIP.

For each case: SQL Server runs the T-SQL (and the check query of a write) in a rolled-back transaction and the result
is compared with ``expect.mssql``; ``tsql.translate()``
translates it with the schema that ``tsql_schema`` builds from the catalogue document of the case (the code path of
the server); the refusal, the warnings and the digest of the translation must match the case (as check_tsql.py); then
Oracle and PostgreSQL run the translation in a rolled-back transaction (a
write: the statement, then the translated check query); the rows are compared with the SQL Server rows (ordered when
the T-SQL has a top-level ORDER BY), a write compares the affected count and the check rows, and an explicit alias of
the T-SQL must be the column name (N02).
An Oracle translation with ``Translation.returning`` (M04 OUTPUT) runs with the out binds of a caller
(``oracle_binds.oracle_out_binds``; the returned values are its rows). A DDL case checks its result with its native
check (``proof_check``) when the corpus has one, because its T-SQL check reads the SQL Server catalogue.
Identity and sequence values are not rolled back on any engine: before a case that names an identity table or a
sequence of its database, the counters go back to their start (``tsql_engine.reset_counters``): the recorded
results come from fresh objects.

Type lane (``--no-type-lane`` turns it off): a V01 case whose rows are equal and whose last SELECT reads bare
variables also gets the type of each such column on the target (PostgreSQL pg_typeof and the scale of a numeric,
Oracle the DUMP type code) compared with the declared type of the variable (TYPE_LANE_PG, TYPE_LANE_ORACLE); a
difference is a FAIL "type lane: ..." even when the value matches.

Error numbers (``--error-numbers``; off by default): a case that expects a SQL Server error is a FAIL when the run
raises another Msg number, or an error without one, in the statement or in the check query. Without the option each
SQL Server error passes as the expected one.

Errors: when SQL Server and the target both raise an error, the case passes only when the two errors have a class in
common (ERROR_CLASSES: cardinality, divide by zero, conversion, overflow, ...; an error can be in more than one class,
and SQL Server Msg 6521 is classed by the .NET exception that its text names: MSSQL_TEXT_CLASSES); an Oracle
ORA-009xx or a PostgreSQL syntax error on the target is a FAIL (the translation is wrong, whatever SQL Server did),
unless ERROR_CLASSES also gives it the class of the SQL Server error.

KNOWN: a case with ``expect.<target>.known`` accepts only its declared difference. Its warnings must show (as for
every case); when it has ``known_rows`` the target must give exactly those rows (the alias names may differ); an
error on the target is a FAIL unless the case declares it (``known_error``: the error class). A KNOWN line without
pinned rows says so.

One line per case and target: PASS, FAIL (with the diff hint), KNOWN or SKIP; then the counts per category and per
rule. Exit 1 on any FAIL, 2 when the engines cannot be used. When no schemas case can run (their databases are
missing, for example on ``run_engines.sh``) a line says so; with ``--gate`` that is a FAIL.
``--out`` writes the JSON results. ``--accept-golden`` writes the digest of every PASS and KNOWN translation into
``proved`` of ``tests/corpus_digest.json`` (not with --disable-rule or --mutate-expected), and its text into
``expect.<target>.sql`` when the case has one there. With it a translation whose digest or text differs runs on the
engines too; it is accepted only when its result is right, and one line names each replaced digest.

``--accept-reference`` (with ``--only``) writes the SQL Server result of each listed case whose reference changed
into its ``expect.mssql`` (after a change of the fixture: the cases whose rows read the changed values).

An Oracle translation must be driver-ready (python-oracledb runs it as it is: no SQL*Plus "/" line, no last ";"
outside PL/SQL); one that is not is a FAIL.

Negative controls: ``--disable-rule M08 --only dml/u15,dml/d12`` (NC2), ``--disable-rule D02 --only
dates/dateadd_month,dates/dateadd_year_minus`` (NC3), ``--mutate-expected select/top_pct_ties`` (NC4): each must FAIL.
"""
import argparse
import collections
import copy
import fcntl
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parents[2]
CORPUS = TOOL_DIR / "tests" / "tsql_corpus"
CATEGORIES = ("select", "funcs", "dates", "query", "dml", "schemas")
TARGETS = ("oracle", "postgres")
SHARED = "probe_fixture"
sys.path.insert(0, str(TOOL_DIR))
sys.path.insert(1, str(TOOL_DIR / "tests" / "engines"))
sys.path.insert(2, str(TOOL_DIR / "tests"))

import corpus_digest  # noqa: E402
import tsql_engine as eng  # noqa: E402

quiet = False


def say(text):
    print(text, flush=True)


def line(status, case_id, target, detail=""):
    if quiet and status == "PASS":
        return
    say("%-5s %s %s%s" % (status, case_id, target, ("  -- " + " ".join(str(detail).split())[:500]) if detail else ""))


# -- corpus and names ----------------------------------------------------------------------------------------------

def load_corpus(categories, only=None, rule=None):
    out = []
    for category in categories:
        with open(CORPUS / ("%s.json" % category), encoding="utf-8") as handle:
            doc = json.load(handle)
        for case in doc["cases"]:
            if only and case["id"] not in only and case["id"].split("/", 1)[1] not in only:
                continue
            if rule and not any(r.startswith(rule) for r in case.get("rules") or ()):
                continue
            out.append(case)
    return out


COMMITTED_CHANGE = re.compile(r"(?i)\b(?:ALTER|DROP|TRUNCATE)\s+TABLE\b")


def run_order(cases):
    def last(case):
        return case["mode"] == "write" and COMMITTED_CHANGE.search(case["tsql"]) is not None
    return sorted(cases, key=lambda case: (CATEGORIES.index(case["category"]), last(case)))


class Names:
    """The private database names: corpus name -> <prefix>_<rest>, the schemas databases unchanged; the shared
    fixture unchanged, or ``<prefix>_fixture`` with ``--private-fixture``."""

    def __init__(self, prefix, private_fixture=False):
        self.prefix = prefix.lower().rstrip("_")
        self.identity = self.prefix == "probe"
        self.private_fixture = private_fixture and not self.identity

    def private(self, name, category):
        if self.identity or category == "schemas" or (name.lower() == SHARED and not self.private_fixture) \
                or not name.lower().startswith("probe_"):
            return name
        new = self.prefix + name.lower()[len("probe"):]
        return new.upper() if name.isupper() else new

    def mapping(self, case):
        """{old lower name: new lower name} of the databases of a case that get a private name."""
        out = {}
        for name in (case.get("db") or {}).values():
            new = self.private(name, case["category"])
            if new.lower() != name.lower():
                out[name.lower()] = new.lower()
        return out


def rename_text(text, mapping):
    if not text or not mapping:
        return text
    for old, new in mapping.items():
        text = re.sub(r"(?i)\b%s\b" % re.escape(old), lambda m, new=new: new.upper() if m.group(0).isupper() else new,
                      text)
    return text


def rename_doc(doc, mapping):
    if not mapping:
        return doc
    table = {}
    for old, new in mapping.items():
        table[old] = new
        table[old.upper()] = new.upper()

    def walk(value):
        if isinstance(value, dict):
            return {table.get(k, k) if isinstance(k, str) else k: walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, str):
            return table.get(value, value)
        return value
    return walk(copy.deepcopy(doc))


class Schemas:
    """TsqlSchema objects of the corpus catalogue documents, per (schema name, category, target, names)."""

    def __init__(self, tsql_schema):
        self.tsql_schema = tsql_schema
        with open(CORPUS / "schema_fixture.json", encoding="utf-8") as handle:
            self.fixture = json.load(handle)["catalogues"]
        self.subsets = {}
        for name, file_name in (("oracle_subset", "schema_oracle_subset.json"), ("pg_subset", "schema_pg_subset.json")):
            with open(CORPUS / file_name, encoding="utf-8") as handle:
                self.subsets[name] = json.load(handle)
        self.cache = {}

    def get(self, case, target, mapping):
        key = (case.get("schema"), case["category"], target, tuple(sorted(mapping.items())))
        if key not in self.cache:
            if case.get("schema") == "fixture":
                doc = self.fixture.get(case["category"], {}).get(target)
            else:
                doc = self.subsets.get(case.get("schema"))
                if doc is not None and (doc.get("kind") == "oracle") != (target == "oracle"):
                    doc = None
            self.cache[key] = self.tsql_schema.build(rename_doc(doc, mapping)) if doc else None
        return self.cache[key]


# -- one case ------------------------------------------------------------------------------------------------------

# A GO line ends a batch: SSMS and sqlcmd send the batches one after the other on one connection, and so did the run
# that recorded the GO cases. SQL Server itself reads GO as a name (Msg 102, or an alias).
GO_LINE = re.compile(r"(?im)^[ \t]*GO[ \t]*(?:--[^\n]*)?$")


def mssql_batches(text):
    """The batches of a T-SQL text, split at GO lines."""
    return [b.strip() for b in GO_LINE.split(text) if b.strip()] or [text]


# (class, SQL Server Msg numbers, Oracle ORA numbers, PostgreSQL exception names): the errors that mean the same. An
# error can be in more than one class (ORA-01440 "column to be modified must be empty to decrease precision or scale"
# is the ALTER of a column that SQL Server stops with Msg 2628 for a text or Msg 220 for a number; ORA-01441 "cannot
# decrease column length because some value is too big" is the Msg 2628 of a narrower text column). K01 keeps the
# SQL Server range of tinyint and smallmoney (and of bit on Oracle) as a CHECK constraint, so the range error of SQL
# Server (Msg 220, 8115) is a CHECK violation on the target (ORA-02290, CheckViolation): an overflow.
ERROR_CLASSES = (
    ("cardinality", {512, 8672}, {1427, 30926}, {"CardinalityViolation"}),
    ("divide_by_zero", {8134}, {1476}, {"DivisionByZero"}),
    # Msg 536 / 537: a negative length of RIGHT, LEFT or SUBSTRING (S05 / S06 raise LN of zero; PostgreSQL SUBSTRING
    # raises SubstringError itself); Msg 127 / 1014: a negative or NULL TOP (Q04 raises LN of zero; PostgreSQL LIMIT
    # raises InvalidRowCountInLimitClause for a negative count)
    ("invalid_argument", {127, 536, 537, 1014, 3623, 8730, 9828}, {1428}, {
        "InvalidArgumentForLogarithm", "InvalidArgumentForPowerFunction", "SubstringError",
        "InvalidRowCountInLimitClause"}),
    ("overflow", {220, 232, 234, 237, 244, 248, 292, 294, 517, 535, 8115, 8170, 9837},
     {1426, 1438, 1440, 1455, 1841, 1873, 2290}, {"NumericValueOutOfRange", "CheckViolation", "DatetimeFieldOverflow"}),
    ("truncation", {292, 2628, 8115, 8152}, {1401, 1440, 1441, 12899}, {"StringDataRightTruncation"}),
    ("identity", {544}, {32795}, {"GeneratedAlways"}),
    # Msg 242 "the conversion .. resulted in an out-of-range value" is ORA-01841 "(full) year must be between -4713
    # and +9999" and the PostgreSQL "timestamp too large" / "timestamp out of range" (PG_TEXT_CLASSES): the date
    # value leaves the range of its type
    ("conversion", {235, 241, 242, 245, 289, 293, 295, 8114, 8169}, {1722, 1830, 1840, 1841, 1843, 1847, 1858, 1861},
     {"InvalidTextRepresentation", "InvalidDatetimeFormat", "DatetimeFieldOverflow"}),
    # Msg 206 "operand type clash" and Msg 402 "the data types .. are incompatible": SQL Server rejects the types of
    # the statement for every value; Oracle ORA-00932 "inconsistent datatypes" and ORA-01790 and the PostgreSQL
    # UndefinedFunction "operator does not exist" and DatatypeMismatch reject the types too (the implicit matrix of
    # Varchar = bit, a union of varchar and bit)
    ("incompatible", {206, 402}, {932, 1790}, {"UndefinedFunction", "DatatypeMismatch"}),
    ("unique", {1505, 2601, 2627}, {1, 1452}, {"UniqueViolation"}),
    ("not_null", {515}, {1400, 1407}, {"NotNullViolation"}),
    ("foreign_key", {547}, {2291, 2292}, {"ForeignKeyViolation"}),
    # Msg 213 "column name or number of supplied values does not match table definition"; ORA-00947 "not enough
    # values" (also in the ORA-009xx syntax class, so a declared known_error "syntax" still matches it)
    ("column_count", {213}, {947}, set()),
    ("unknown_column", {207}, {904}, {"UndefinedColumn"}),
)
# SQL Server errors whose class is the .NET exception named in the text: Msg 6521 ("A .NET Framework error occurred
# during statement execution: System.<exception>: ..."), raised by PARSE and TRY_PARSE
PG_TEXT_CLASSES = {"DataError": (("timestamp too large", "conversion"), ("timestamp out of range", "conversion"))}
MSSQL_TEXT_CLASSES = {
    6521: (("ArgumentOutOfRangeException", "overflow"), ("InvalidCastException", "conversion"),
           ("FormatException", "conversion")),
}


MSG_NUMBER = re.compile(r"Msg (\d+)")


def message_number(text):
    found = MSG_NUMBER.search(text or "")
    return int(found.group(1)) if found else None


def error_classes(engine, text):
    """The classes of an error text of ``engine`` (a frozenset, empty when it is in no class): the classes of
    ERROR_CLASSES, and "syntax" for an Oracle ORA-009xx or a PostgreSQL syntax error."""
    text = text or ""
    if engine == "mssql":
        number = message_number(text)
        by_text = {name for word, name in MSSQL_TEXT_CLASSES.get(number, ()) if word in text}
        return frozenset({name for name, ms, _, _ in ERROR_CLASSES if number in ms} | by_text)
    if engine == "oracle":
        found = re.search(r"ORA-(\d{5})", text)
        number = int(found.group(1)) if found else None
        out = {name for name, _, ora, _ in ERROR_CLASSES if number in ora}
        if number is not None and 900 <= number <= 999:
            out.add("syntax")
        return frozenset(out)
    found = re.match(r"\s*([A-Za-z]+)\b", text)
    name = found.group(1) if found else ""
    out = {cls for cls, _, _, pg in ERROR_CLASSES if name in pg}
    out |= {cls for words, cls in PG_TEXT_CLASSES.get(name, ()) if words in text}
    if name == "SyntaxError":
        out.add("syntax")
    return frozenset(out)


def error_class(engine, text):
    """One class of an error text of ``engine`` for a message ("syntax" first), or None (error_classes)."""
    found = error_classes(engine, text)
    return "syntax" if "syntax" in found else (min(found) if found else None)


FINE_SKIP = re.compile(r"(?i)\bNEXT\s+VALUE\s+FOR\b|\b(?:RAND|NEWID|NEWSEQUENTIALID|CRYPT_GEN_RANDOM|SYSDATETIME|"
                       r"SYSDATETIMEOFFSET|SYSUTCDATETIME|GETDATE|GETUTCDATE|CURRENT_TIMESTAMP)\b")
_IDENTITY_TABLES = {}


def _fine_rerun_allowed(main_sql, check_sql, db):
    """True when the statements of a SQL Server cell can run a second time for the fine read (``go``): no sequence,
    random or clock value, and no identity table of the database (a sequence and an identity seed are not rolled
    back)."""
    text = "%s\n%s" % (main_sql if isinstance(main_sql, str) else "\n".join(main_sql or ()), check_sql or "")
    if FINE_SKIP.search(text):
        return False
    key = (db or eng.DEFAULT_DB).lower()
    if key not in _IDENTITY_TABLES:
        try:
            _IDENTITY_TABLES[key] = eng.counter_objects("mssql", key)
        except Exception:
            _IDENTITY_TABLES[key] = None
    names = _IDENTITY_TABLES[key]
    if names is None:
        return False
    lower = text.lower()
    return not any(re.search(r"\b%s\b" % re.escape(name), lower) for name in names)


def _go_once(engine, main_sql, check_sql, db, returning=None, tds=None):
    try:
        with eng.session(engine, db, tds=tds) as s:
            if engine == "mssql" and isinstance(main_sql, str):
                sets = 0
                for batch in mssql_batches(main_sql):
                    r = s.execute(batch)
                    sets += r["result_sets"]
                    if not r["ok"]:
                        break
                r["result_sets"] = sets
            else:
                r = s.execute(main_sql, returning=returning)
            rc = None
            if check_sql is not None and r["ok"]:
                rc = s.execute(check_sql)
        r["notes"] = r["notes"] + s.notes
        return r, rc
    except Exception as e:
        r = eng._empty_result()
        r["error"] = str(e)
        return r, None


def go(engine, main_sql, check_sql, db, returning=None):
    """(result, check result) of the statement and the check query in one rolled-back transaction. SQL Server runs
    the batches of the T-SQL one after the other; the result is the one of the last batch (its
    last result set), or of the first batch with an error. ``returning``: the out binds of an Oracle M04
    translation (``Translation.returning``). The exact values keep every fraction digit of the time, datetime2 and
    datetimeoffset values of SQL Server (pymssql cuts the 7th): a result with such a value runs again in a rolled-back
    transaction on a TDS 7.2 connection, which gives them as text (``tsql_engine.exact7_patch``; not for a cell with a
    sequence, random, clock or identity value, ``_fine_rerun_allowed``); the Oracle session reads its fine TIMESTAMP
    columns itself (``tsql_engine.oracle_fine_read``)."""
    r, rc = _go_once(engine, main_sql, check_sql, db, returning)
    if engine != "mssql" or not ((r or {}).get("fine") or (rc or {}).get("fine")):
        return r, rc
    if not _fine_rerun_allowed(main_sql, check_sql, db):
        r["notes"] = r["notes"] + ["fine read: skipped (a sequence, random, clock or identity value)"]
        return r, rc
    r2, rc2 = _go_once(engine, main_sql, check_sql, db, tds="7.2")
    notes = eng.exact7_patch(r, r2) + (eng.exact7_patch(rc, rc2) if rc is not None else [])
    r["notes"] = r["notes"] + notes
    return r, rc


def rows_problem(columns, rows, row_count, truncated, got, ordered, label):
    if row_count is not None and got.get("row_count") != row_count:
        return "%srows %s vs expected %s" % (label, got.get("row_count"), row_count)
    if truncated:
        head = got.get("rows") or []
        if ordered:
            if head[:len(rows)] != rows:
                return "%sthe first %d rows differ from the expected rows" % (label, len(rows))
        elif collections.Counter(map(tuple, rows)) - collections.Counter(map(tuple, head)):
            return "%sexpected rows missing" % label
        return None
    cmp = eng.compare({"columns": columns or got.get("columns") or [], "rows": rows}, got, ordered)
    return None if cmp["equal"] else label + cmp["diff"]


def error_number_problem(expected, raised):
    want, got = message_number(expected), message_number(raised)
    if want is None or got == want:
        return None
    return "SQL Server raises %s, expected Msg %d (%s)" % ("Msg %d" % got if got is not None else "no Msg number", want,
                                                           (raised or "")[:160])


def expected_problem(exp, ref, ref_chk, ordered_main, ordered_check, error_numbers=False):
    """Text of a difference between the SQL Server run and expect.mssql, or None."""
    if exp.get("error"):
        if ref["ok"] and (ref_chk is None or ref_chk["ok"]):
            return "SQL Server ran without the expected error (%s)" % exp["error"][:160]
        return error_number_problem(exp["error"], (ref_chk if ref["ok"] else ref)["error"]) if error_numbers else None
    if not ref["ok"]:
        return "SQL Server error: %s" % ref["error"]
    if ref_chk is not None and not ref_chk["ok"]:
        return "the check query failed on SQL Server: %s" % ref_chk["error"]
    if exp.get("affected") is not None and ref.get("affected") != exp["affected"]:
        return "affected rows %s vs expected %s" % (ref.get("affected"), exp["affected"])
    if exp.get("rows") is not None:
        problem = rows_problem(exp.get("columns"), exp["rows"], exp.get("row_count"), exp.get("truncated"), ref,
                               ordered_main, "")
        if problem:
            return problem
    if exp.get("check_rows") is not None and ref_chk is not None:
        problem = rows_problem(exp.get("check_columns"), exp["check_rows"], exp.get("check_row_count"),
                               exp.get("truncated"), ref_chk, ordered_check, "check: ")
        if problem:
            return problem
    return None


def public_names(result, private, public):
    """The SQL Server result with the private database name read as the corpus name: a value that is the name of
    the private database of the case (``DB_NAME()`` with ``--private-fixture``) is the corpus name of that database,
    so the expected rows of the shared fixture hold."""
    if result is None or not result.get("rows") or private.lower() == public.lower():
        return result
    rows = [[public if isinstance(value, str) and value.lower() == private.lower() else value for value in row]
            for row in result["rows"]]
    return dict(result, rows=rows) if rows != result["rows"] else result


CLOCK_QUERY = "SELECT CONVERT(char(10), SYSDATETIME(), 23) AS d"


def with_clock(exp, today):
    """expect.mssql of a clock case for the run of ``today`` (SQL Server's date, yyyy-mm-dd): the recorded date
    ``clock_date`` replaced by ``today`` in every text value of the rows and the check rows; the case itself when it
    has no clock date or ``today`` is unknown. A clock case reads the date of the run (TRY_PARSE of a time-only text
    to a date type gives the date of the day), so its recorded rows hold the date of the recording."""
    recorded = exp.get("clock_date")
    if not recorded or not today or recorded == today:
        return exp
    exp = copy.deepcopy(exp)
    for rows_key in ("rows", "check_rows"):
        if exp.get(rows_key):
            exp[rows_key] = [[value.replace(recorded, today) if isinstance(value, str) else value for value in row]
                             for row in exp[rows_key]]
    return exp


def clock_today(db):
    """SQL Server's date (yyyy-mm-dd) in database ``db``, or None."""
    result, _ = go("mssql", CLOCK_QUERY, None, db)
    rows = result.get("rows") or []
    return str(rows[0][0]).strip() if result.get("ok") and rows and rows[0] else None


def mutate(exp):
    """Negative control NC4: one expected row removed."""
    exp = copy.deepcopy(exp)
    for rows_key, count_key in (("rows", "row_count"), ("check_rows", "check_row_count")):
        if exp.get(rows_key):
            exp[rows_key] = exp[rows_key][:-1]
            if exp.get(count_key):
                exp[count_key] -= 1
            return exp, True
    return exp, False


def compare_target(case, dml, ref, ref_chk, got, got_chk, ordered_main, ordered_check, aliases, target):
    """The difference between the SQL Server run and the target run, or None. Two errors agree only in one stage: an
    error of the statement against an error of the check query is a difference (the target ran the statement that SQL
    Server rejected, or the other way)."""
    if not ref["ok"] or (ref_chk is not None and not ref_chk["ok"]):
        ref_error = ref["error"] or (ref_chk or {}).get("error") or ""
        if not got["ok"] or (got_chk is not None and not got_chk["ok"]):
            got_error = got["error"] or (got_chk or {}).get("error") or ""
            if ref["ok"] != got["ok"]:
                return "SQL Server raises in the %s (%s); the target raises in the %s (%s)" % (
                    "check query" if ref["ok"] else "statement", ref_error[:120],
                    "check query" if got["ok"] else "statement", got_error[:160])
            ref_classes, got_classes = error_classes("mssql", ref_error), error_classes(target, got_error)
            common = ref_classes & got_classes
            ref_class = ",".join(sorted(ref_classes)) or None
            if "syntax" in got_classes and not common:
                return "a syntax error on the target (SQL Server raises %s): %s" % (ref_class, got_error[:200])
            if not common:
                return "the errors differ: SQL Server %s (%s), the target %s (%s)" % (
                    ref_class, ref_error[:120], ",".join(sorted(got_classes)) or None, got_error[:160])
            return None  # both engines raise an error of a common class
        return "SQL Server raises an error (%s); the target gives a result" % ref_error[:200]
    if not got["ok"]:
        return "error on the target: %s" % got["error"]
    if case.get("check") and (got_chk is None or not got_chk["ok"]):
        return "the check query failed on the target: %s" % ((got_chk or {}).get("error") or "not run")
    diffs = []
    if dml:
        # SQL Server gives no count when the batch ends with a statement without one (the COMMIT of B10, SET
        # NOCOUNT ON): then the check rows alone compare the change
        if ref.get("affected") is not None and ref.get("affected") != got.get("affected"):
            diffs.append("affected rows %s vs %s" % (ref.get("affected"), got.get("affected")))
        if ref["result_sets"] or got["result_sets"]:
            cmp = eng.compare(ref, got, False)
            if not cmp["equal"]:
                diffs.append(cmp["diff"])
    else:
        cmp = eng.compare(ref, got, ordered_main)
        if not cmp["equal"]:
            diffs.append(cmp["diff"])
        elif len(got.get("columns") or ()) == len(ref.get("columns") or ()):
            for index, alias in aliases:
                if index < len(got["columns"]) and got["columns"][index] != alias:
                    diffs.append("N02: column %d is named %r, the T-SQL alias is %r" % (
                        index + 1, got["columns"][index], alias))
    if ref_chk is not None and got_chk is not None:
        cmp = eng.compare(ref_chk, got_chk, ordered_check)
        if not cmp["equal"]:
            diffs.append("check: " + cmp["diff"])
    return "; ".join(diffs) or None


# -- type lane ----------------------------------------------------------------------------------------
# A value can be right while its type is wrong: a later use then computes in the wrong type (report B-2: the range
# guard made a smallint variable numeric on PostgreSQL, so @a / 2 kept the fraction). For a V01 case whose last
# SELECT reads bare variables, the type lane reads the type of each such column on the target and compares it with
# the declared type of the variable: PostgreSQL pg_typeof (and scale() of a numeric value, which sets the scale of
# later arithmetic), Oracle the type code of DUMP (every Oracle number is NUMBER, code 2; a binary float column keeps
# BINARY_DOUBLE, code 101). A NULL value has no Oracle type code, so only PostgreSQL proves its type. A char(n) value
# may be text on PostgreSQL (bpchar would lose its blanks in a text context; the trailing blanks of a comparison are
# T02).
TYPE_LANE_PG = {"tinyint": {"smallint"}, "smallint": {"smallint"}, "int": {"integer"}, "bigint": {"bigint"},
                "bit": {"integer"}, "decimal": {"numeric"}, "numeric": {"numeric"}, "money": {"numeric"},
                "smallmoney": {"numeric"}, "float": {"double precision"}, "real": {"real"},
                "date": {"date"}, "datetime": {"timestamp without time zone"},
                "datetime2": {"timestamp without time zone"}, "smalldatetime": {"timestamp without time zone"},
                "time": {"time without time zone"}, "char": {"character", "text"}, "nchar": {"character", "text"},
                "varchar": {"text", "character varying"}, "nvarchar": {"text", "character varying"}}
# Oracle DUMP type codes: 1 VARCHAR2/NVARCHAR2, 2 NUMBER, 12/13 DATE, 96 CHAR (also every text literal: Oracle types
# 'abc' as CHAR), 100/101 BINARY_FLOAT/DOUBLE, 180/187 TIMESTAMP. A datetime value from a datetime column of the
# catalogue is an Oracle DATE (the catalogue maps datetime to DATE, as real databases store it).
TYPE_LANE_ORACLE = {"tinyint": {2}, "smallint": {2}, "int": {2}, "bigint": {2}, "bit": {2}, "decimal": {2},
                    "numeric": {2}, "money": {2}, "smallmoney": {2}, "float": {2, 101}, "real": {100},
                    "date": {12, 13}, "datetime": {12, 13, 180, 187}, "datetime2": {180, 187},
                    "smalldatetime": {12, 13, 180, 187},
                    "time": {1, 96}, "char": {96}, "nchar": {96}, "varchar": {1, 96}, "nvarchar": {1, 96}}
TYPE_LANE_SCALE = {"money": 4, "smallmoney": 4}


def type_lane_columns(tsql_text):
    """[(index, @name, declared type text, base type, scale, width of the select list)] of the columns of the last
    SELECT of the T-SQL that are a bare declared @variable (aliased or not). Empty when the text does not parse or has
    no such column."""
    from sqlglot import exp
    try:
        statements = eng._parse_tsql(GO_LINE.sub(";", tsql_text))
    except Exception:
        return []
    declared = {}
    for statement in statements:
        if isinstance(statement, exp.Declare):
            for item in statement.expressions:
                kind = item.args.get("kind")
                names = item.this if isinstance(item.this, list) else [item.this]
                if isinstance(kind, exp.DataType):
                    for name in names:
                        if isinstance(name, exp.Parameter):
                            declared[name.name.lower()] = kind
    last = statements[-1] if statements else None
    if not isinstance(last, exp.Select):
        return []
    out = []
    for index, column in enumerate(last.expressions):
        node = column.this if isinstance(column, exp.Alias) else column
        if isinstance(node, exp.Parameter) and not isinstance(node.this, exp.Parameter) \
                and node.name.lower() in declared:
            dtype = declared[node.name.lower()]
            text = dtype.sql(dialect="tsql").lower()
            base = re.match(r"[a-z0-9]+", text).group(0)
            if base in ("varchar", "nvarchar") and "max" in text:
                base = "varchar"
            if base == "float" and _declared_real(tsql_text, node.name):
                base = "real"
            scale = TYPE_LANE_SCALE.get(base)
            if base in ("decimal", "numeric"):
                params = [p.name for p in dtype.expressions]
                scale = int(params[1]) if len(params) > 1 else 0
            out.append((index, "@" + node.name.lower(), text, base, scale, len(last.expressions)))
    return out


def _declared_real(tsql_text, name):
    """True when the T-SQL declares the variable ``name`` real or float(1..24)."""
    found = re.search(r"@%s\s+(?:AS\s+)?(real|float\s*\(\s*(\d+)\s*\))" % re.escape(name), tsql_text, re.I)
    return bool(found) and (found.group(1).lower() == "real" or int(found.group(2)) <= 24)


TYPE_LANE_INT = ("tinyint", "smallint", "int", "bigint", "bit")


def type_lane(target, sql, db, columns):
    """(problem or None, the types read): the type of each variable column of a translated query on the target.
    Oracle types every number as NUMBER (DUMP Typ=2), so the Oracle query also reads the value: an integer variable
    must hold no fraction (c = TRUNC(c)) and a decimal(p, s), money or smallmoney variable no more than s places
    (c = ROUND(c, s)). A translation that holds a WITH is read through an inline view on Oracle (a WITH clause
    inside the WITH of that query is ORA-32034)."""
    if not columns:
        return None, {}
    width = columns[0][5]
    names = ", ".join("c%d" % i for i in range(width))
    if target == "postgres":
        reads = ", ".join("pg_typeof(c%d)::text" % index for index, *_ in columns)
        probe = "WITH v01_q (%s) AS (%s) SELECT %s FROM v01_q" % (names, sql, reads)
    else:
        # the query is put together from parts: the SQL is never a format string (a LIKE 'new%' of T02 in it)
        refs = {index: "c%d" % index for index, *_ in columns}
        head_sql, tail_sql = "WITH v01_q (%s) AS (%s) SELECT " % (names, sql), " FROM v01_q"
        if re.search(r"\bWITH\b", sql, re.I):
            head = eng.run(target, [eng.ORACLE_TSQL_SESSION, "SELECT * FROM (%s) v01_q WHERE 1 = 0" % sql], db=db)
            if not head["ok"] or len(head["columns"]) != width:
                return "type lane: the type probe failed: %s" % (head["error"] or "the columns")[:200], {}
            refs = {index: 'v01_q."%s"' % head["columns"][index].replace('"', '') for index, *_ in columns}
            head_sql, tail_sql = "SELECT ", " FROM (%s) v01_q" % sql
        reads = []
        for index, var, text, base, scale, _ in columns:
            reads.append("DUMP(%s)" % refs[index])
            check = "TRUNC(%s)" % refs[index] if base in TYPE_LANE_INT else "ROUND(%s, %d)" % (refs[index], scale) \
                if scale is not None else None
            reads.append("CASE WHEN %s <> %s THEN 1 ELSE 0 END" % (refs[index], check) if check else "0")
        probe = head_sql + ", ".join(reads) + tail_sql
    stmts = [eng.ORACLE_TSQL_SESSION, probe] if target == "oracle" else [probe]
    got = eng.run(target, stmts, db=db)
    if not got["ok"]:
        return "type lane: the type probe failed: %s" % (got["error"] or "")[:200], {}
    if not got["rows"]:
        return None, {}
    row = got["rows"][0]
    problems, seen = [], {}
    numeric = []
    if target == "oracle":
        for (index, var, text, base, scale, _), flag in zip(columns, row[1::2]):
            if str(flag) == "1":
                problems.append("%s %s holds a value with %s" % (var, text, "a fraction" if base in TYPE_LANE_INT
                                                                  else "more than %s decimal places" % scale))
        row = row[0::2]
    for (index, var, text, base, scale, _), value in zip(columns, row):
        if target == "postgres":
            seen[var] = value
            want = TYPE_LANE_PG.get(base)
            if want is not None and value not in want:
                problems.append("%s %s is %s (the declared type gives %s)" % (var, text, value,
                                                                               " or ".join(sorted(want))))
            elif value == "numeric" and scale is not None:
                numeric.append((index, var, text, scale))
        else:
            found = re.match(r"Typ=(\d+)", value or "")
            seen[var] = value.split(":")[0] if value else value
            want = TYPE_LANE_ORACLE.get(base)
            if found and want is not None and int(found.group(1)) not in want:
                problems.append("%s %s has DUMP %s (the declared type gives Typ=%s)" % (
                    var, text, value.split(":")[0], "/".join(str(w) for w in sorted(want))))
    if numeric:
        probe = "WITH v01_q (%s) AS (%s) SELECT %s FROM v01_q" % (
            names, sql, ", ".join("scale(c%d)" % index for index, *_ in numeric))
        got = eng.run("postgres", [probe], db=db)
        if got["ok"] and got["rows"]:
            for (index, var, text, scale), value in zip(numeric, got["rows"][0]):
                if value is not None and int(value) != scale:
                    problems.append("%s %s has scale %s (the declared type gives %d)" % (var, text, value, scale))
                seen[var] = "%s scale %s" % (seen[var], value)
    return ("type lane: " + "; ".join(problems)) if problems else None, seen


def judge_translation(case, target, result, golden_ok):
    """(status, detail) of a translation against the case: PASS, FAIL, REFUSED (the expected refusal) or None when
    the translation runs."""
    expect = case["expect"][target]
    want = expect.get("refuse")
    if want:
        if result.ok:
            return "FAIL", "expected refusal %s, got a translation: %s" % (want, (result.sql or "")[:200])
        if result.refusal.id != want:
            return "FAIL", "expected refusal %s, got %s: %s" % (want, result.refusal.id, result.refusal.message)
        return "REFUSED", None
    if not result.ok:
        return "FAIL", "refused %s: %s" % (result.refusal.id, result.refusal.message)
    shown = {note.id for note in result.warnings}
    missing = [w for w in expect.get("warnings") or () if w not in shown]
    if missing:
        return "FAIL", "warnings %s missing (shown %s)" % (missing, sorted(shown))
    golden = expect.get("sql")
    if golden_ok and golden is not None and result.sql != golden:
        return "FAIL", "translation differs from the golden text: %s -- golden: %s" % (result.sql, golden)
    problem = corpus_digest.problem(case["id"], target, result) if golden_ok else None
    return ("FAIL", problem) if problem else (None, None)


def judge_known(expect, diff, dml, got, got_chk, target, ordered_main, ordered_check):
    """(status, detail) of a case with a declared difference (``known``) whose run differs from SQL Server."""
    known = expect["known"]
    error = got.get("error") if not got["ok"] else ((got_chk or {}).get("error") if got_chk is not None
                                                     and not got_chk["ok"] else None)
    if error:
        if expect.get("known_error") and expect["known_error"] in error_classes(target, error):
            return "KNOWN", "%s (the declared error %s): %s" % (known, expect["known_error"], diff)
        return "FAIL", "a target error under KNOWN %s (not declared): %s" % (known, error[:200])
    if "known_rows" not in expect:
        return "KNOWN", "%s (rows not pinned): %s" % (known, diff)
    result, ordered = (got_chk, ordered_check) if dml and got_chk is not None else (got, ordered_main)
    pinned = eng.compare({"columns": result.get("columns") or [], "rows": expect["known_rows"]}, result, ordered)
    if not pinned["equal"]:
        return "FAIL", "KNOWN %s: the rows differ from the pinned rows: %s" % (known, pinned["diff"])
    return "KNOWN", "%s (pinned rows): %s" % (known, diff)


def row_order(case):
    text, check = case["tsql"], case.get("check")
    dml = case["mode"] == "write" or bool(check)
    ordered = case.get("ordered")
    if ordered is None:
        ordered = eng.tsql_order_info(check if dml and check else text)[0]
    return dml, bool(ordered) and not dml, bool(ordered) and bool(check)


def names_a_counter(counters, *texts):
    return bool(counters) and re.search(r"(?i)\b(%s)\b" % "|".join(re.escape(name) for name in sorted(counters)),
                                        "\n".join(text or "" for text in texts)) is not None


DDL_TEXT = re.compile(r"(?is)^\s*(CREATE|ALTER|DROP)\b")


def native_check(case, target, mapping):
    """The native check of a DDL case on the target (``proof_check``: a statement or a list), or None. The check
    query of a DDL case reads the SQL Server catalogue (sys.indexes, OBJECT_ID, COLUMNPROPERTY) or runs several
    statements, which the translator refuses (R32, R01) or translates with other rules; the
    native check reads what the DDL made instead. The DDL statement itself is still the translation
    under test, and the rows are still compared with the SQL Server check rows."""
    if case["mode"] != "write" or not DDL_TEXT.match(case.get("tsql") or ""):
        return None
    proof = (case.get("proof_check") or {}).get(target)
    if not proof:
        return None
    return [rename_text(text, mapping) for text in ([proof] if isinstance(proof, str) else proof)]


def run_case(tsql, case, ctx):
    """[(target, status, detail, record)] of one case (target "mssql" for a reference problem)."""
    out = []
    mapping = ctx.names.mapping(case)
    text = rename_text(case["tsql"], mapping)
    check_text = rename_text(case.get("check"), mapping)
    dml, ordered_main, ordered_check = row_order(case)
    dbs = {engine: ctx.names.private((case.get("db") or {}).get(engine) or SHARED, case["category"])
           for engine in eng.ENGINES}
    skip = ctx.skip.get(case["category"])
    if skip:
        return [(target, "SKIP", skip, {}) for target in TARGETS]

    counters = ctx.counters.get(case["category"])
    stateful = names_a_counter(counters and counters["names"], text, check_text)

    def reset(engine):
        """Identity and sequence values survive the rollback of the cases before: put them back first."""
        if stateful and dbs[engine].lower() != SHARED:
            eng.reset_counters(engine, dbs[engine], counters["starts"].get(engine, {}))

    exp = case["expect"]["mssql"]
    problem = None
    if exp.get("skip"):
        ref = ref_chk = None  # never on the shared SQL Server connection (a SET option would stay on it)
    else:
        reset("mssql")
        ref, ref_chk = go("mssql", text, check_text, dbs["mssql"])
        ref = public_names(ref, dbs["mssql"], (case.get("db") or {}).get("mssql") or SHARED)
        ctx.references[case["id"]] = (ref, ref_chk)
        if exp.get("clock_date"):
            exp = with_clock(exp, clock_today(dbs["mssql"]))
        if case["id"] in ctx.mutate:
            exp, done = mutate(exp)
            if not done:
                out.append(("mssql", "FAIL", "--mutate-expected: the case has no expected rows", {}))
        problem = expected_problem(exp, ref, ref_chk, ordered_main, ordered_check, ctx.error_numbers)
        if problem:
            out.append(("mssql", "FAIL", "reference changed: " + problem,
                        {"mssql": {k: ref.get(k) for k in ("ok", "columns", "rows", "row_count", "affected",
                                                            "error")}}))
    aliases = eng.explicit_aliases(GO_LINE.sub("", text)) if not dml else []  # a GO line is no alias (B01)

    for target in TARGETS:
        expect = case["expect"][target]
        if expect.get("skip"):
            out.append((target, "SKIP", expect["skip"], {}))
            continue
        schema = ctx.schemas.get(case, target, mapping)
        options = tsql.Options(**(case.get("options") or {}))
        result = public = tsql.translate(text, tsql.Context(target, case["mode"], schema, options),
                                         _disabled=ctx.disabled)
        if mapping:
            public = tsql.translate(case["tsql"], tsql.Context(target, case["mode"], ctx.schemas.get(case, target, {}),
                                                               options), _disabled=ctx.disabled)
        record = {"translation": public.sql, "digest": corpus_digest.digest(public),
                  "refusal": public.refusal.to_dict() if public.refusal else None,
                  "warnings": [n.id for n in public.warnings], "rules_applied": public.rules}
        if result.sql != public.sql:
            record["private_translation"] = result.sql
        status, detail = judge_translation(case, target, public, golden_ok=not ctx.accept_golden)
        if mapping and status != "FAIL":
            status, detail = judge_translation(case, target, result, golden_ok=False)
        if status == "REFUSED":
            out.append((target, "PASS", "refused %s as expected" % result.refusal.id, record))
            continue
        if status == "FAIL":
            out.append((target, "FAIL", detail, record))
            continue
        if ref is None:
            out.append((target, "FAIL", "translated, but the case has no SQL Server run (%s)" % exp["skip"], record))
            continue
        chk_sql = native_check(case, target, mapping)
        if chk_sql is not None:
            record["check_translation"] = "proof_check: " + "; ".join(chk_sql)
        elif check_text:
            check_result = tsql.translate(check_text, tsql.Context(target, "read", schema, options),
                                          _disabled=ctx.disabled)
            if not check_result.ok:
                out.append((target, "FAIL", "the check query is refused: %s %s" % (
                    check_result.refusal.id, check_result.refusal.message), record))
                continue
            chk_sql = [check_result.sql]
            record["check_translation"] = check_result.sql
        if target == "oracle" and eng.oracle_statement(result.sql) != result.sql:
            out.append((target, "FAIL", "the Oracle translation is not driver-ready (a SQL*Plus '/' line or a last "
                        "';' outside PL/SQL)", record))
            continue
        main_sql = [result.sql]
        if target == "oracle":
            main_sql = [eng.ORACLE_TSQL_SESSION, result.sql]
        reset(target)
        oracle_ddl = target == "oracle" and dbs[target].lower() != SHARED and DDL_TEXT.match(result.sql or "")
        before = eng.oracle_objects(dbs[target]) if oracle_ddl else None
        got, got_chk = go(target, main_sql, chk_sql, dbs[target],
                          returning=result.returning if target == "oracle" else None)
        if oracle_ddl:
            record["dropped"] = eng.drop_new_oracle_objects(dbs[target], before)  # Oracle DDL committed
        record["result"] = {k: got.get(k) for k in ("ok", "columns", "row_count", "affected", "error")}
        diff = compare_target(case, dml, ref, ref_chk, got, got_chk, ordered_main, ordered_check, aliases, target)
        typed = None
        if not diff and ctx.type_lane and "V01" in (case.get("rules") or ()) and not dml and got["ok"]:
            columns = type_lane_columns(text)
            if columns:
                typed, record["types"] = type_lane(target, result.sql, dbs[target], columns)
        if typed:
            out.append((target, "FAIL", typed, record))
        elif diff and expect.get("known"):
            out.append((target,) + judge_known(expect, diff, dml, got, got_chk, target, ordered_main, ordered_check)
                       + (record,))
        elif diff:
            out.append((target, "FAIL", diff, record))
        else:
            out.append((target, "PASS", "", record))
        record["accept"] = not problem and result.sql is not None and out[-1][1] in ("PASS", "KNOWN")
    return out


# -- set-up --------------------------------------------------------------------------------------------------------

class Context:
    accept_golden = False
    error_numbers = False


def prepare(cases, ctx, args):
    """Build the private category databases; mark categories whose databases are missing. Returns the built list."""
    built = []
    needed = collections.OrderedDict()
    for case in cases:
        if case["category"] == "schemas":
            continue
        for engine, name in (case.get("db") or {}).items():
            if name.lower() == SHARED:
                continue
            needed[(case["category"], engine, ctx.names.private(name, case["category"]))] = True
    for category, engine, name in needed:
        if args.reuse_dbs:
            if not eng.exists_db(engine, name):
                ctx.skip[category] = "the database %s is missing on %s (--reuse-dbs)" % (name, engine)
            continue
        started = time.time()
        try:
            eng.create_db(engine, name, drop_first=True)
            built.append((engine, name))
            eng.load_fixture(engine, name)
            blocks = eng.load_extras(engine, name, category)
        except Exception as e:  # the cases of the category are FAIL with this reason
            ctx.failed_setup[category] = "set-up of %s on %s failed: %s" % (name, engine, e)
            say("FAIL  set-up %s %s %s  -- %s" % (category, engine, name, e))
            continue
        say("set-up %s %s %s: fixture + %d extras blocks (%.1f s)" % (category, engine, name, blocks,
                                                                     time.time() - started))
    for category, engine, name in needed:
        if category in ctx.failed_setup or category in ctx.skip:
            continue
        try:
            names, starts = eng.counter_objects(engine, name), eng.sequence_starts(category, engine)
        except Exception as e:  # noqa: BLE001 -- the cases of the category are FAIL with this reason
            ctx.failed_setup[category] = "the counters of %s on %s: %s" % (name, engine, e)
            continue
        ctx.counters.setdefault(category, {"names": set(), "starts": {}})["names"].update(names)
        ctx.counters[category]["starts"][engine] = starts
    schemas = [c for c in cases if c["category"] == "schemas"]
    if schemas:
        missing = [(engine, name) for engine, name in sorted(set(
            (engine, name) for c in schemas for engine, name in (c.get("db") or {}).items()))
            if not eng.exists_db(engine, name)]
        if missing:
            ctx.skip["schemas"] = "the schemas probe databases are missing: %s" % ", ".join(
                "%s %s" % m for m in missing)
            say("SKIP  schemas cases: %s" % ctx.skip["schemas"])
    return built


def accept_goldens(results):
    """Write the digests of the accepted translations as proved, and the text of a case that has a full text."""
    accepted = {(item["id"], item["target"]): item["record"] for item in results if item["record"].get("accept")}
    known = set(corpus_digest.read())
    changed = corpus_digest.accept({key: record["digest"] for key, record in accepted.items()})
    for key in changed:
        if key in known:
            say("accept-golden: %s %s replaced: %s" % (*key, " ".join(accepted[key]["translation"].split())[:400]))
    say("accept-golden: %d digest(s) proved, %d of them new or changed" % (len(accepted), len(changed)))
    for category in sorted({item["category"] for item in results if item["record"].get("accept")}):
        path = CORPUS / ("%s.json" % category)
        with open(path, encoding="utf-8") as handle:
            doc = json.load(handle)
        texts = 0
        for case in doc["cases"]:
            for target in TARGETS:
                record, golden = accepted.get((case["id"], target)), case["expect"][target].get("sql")
                if record is not None and golden is not None and golden != record["translation"]:
                    case["expect"][target]["sql"] = record["translation"]
                    texts += 1
        if texts:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(doc, handle, ensure_ascii=False, indent=1)
                handle.write("\n")
            say("accept-golden: %s.json %d full text(s) written" % (category, texts))


def accept_references(results, references, cases):
    """``--accept-reference``: write the SQL Server result of each case of this run whose reference changed into
    ``expect.mssql`` of the corpus files (the rows, the row count, the columns, the affected count and the check
    rows; a truncated expectation keeps its number of rows). Use it with ``--only`` after a change of the fixture."""
    changed_ids = {item["id"] for item in results if item["target"] == "mssql" and item["status"] == "FAIL"
                   and item["detail"].startswith("reference changed")}
    by_category = collections.defaultdict(set)
    for case in cases:
        if case["id"] in changed_ids:
            by_category[case["category"]].add(case["id"])
    for category, ids in sorted(by_category.items()):
        path = CORPUS / ("%s.json" % category)
        with open(path, encoding="utf-8") as handle:
            doc = json.load(handle)
        written = 0
        for case in doc["cases"]:
            if case["id"] not in ids or case["id"] not in references:
                continue
            ref, ref_chk = references[case["id"]]
            exp = case["expect"]["mssql"]
            if not ref.get("ok") or (ref_chk is not None and not ref_chk.get("ok")):
                say("accept-reference: %s not written (SQL Server raised an error)" % case["id"])
                continue
            if exp.get("rows") is not None:
                rows = ref.get("rows") or []
                exp["rows"] = rows[:len(exp["rows"])] if exp.get("truncated") else rows
                exp["row_count"] = ref.get("row_count")
                exp["columns"] = ref.get("columns") or exp.get("columns")
            if exp.get("affected") is not None:
                exp["affected"] = ref.get("affected")
            if exp.get("check_rows") is not None and ref_chk is not None:
                rows = ref_chk.get("rows") or []
                exp["check_rows"] = rows[:len(exp["check_rows"])] if exp.get("truncated") else rows
                exp["check_row_count"] = ref_chk.get("row_count")
                exp["check_columns"] = ref_chk.get("columns") or exp.get("check_columns")
            written += 1
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, ensure_ascii=False, indent=1)
            handle.write("\n")
        say("accept-reference: %s.json %d SQL Server result(s) written" % (category, written))


def lock(prefix):
    handle = open(os.path.join(tempfile.gettempdir(), "tsql-translator-engines-%s.lock" % prefix), "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit("another check_tsql_engines.py run uses the prefix %s: wait for it or use --db-prefix" % prefix)
    return handle


# -- main ----------------------------------------------------------------------------------------------------------

def main(argv=None):
    global quiet
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--category", action="append", choices=CATEGORIES)
    parser.add_argument("--only", help="case ids (category/id or id), comma-separated")
    parser.add_argument("--rule", help="only the cases that carry a rule id with this prefix (M08, D, R16)")
    parser.add_argument("--disable-rule", action="append", default=[], help="negative control: rule id to skip")
    parser.add_argument("--mutate-expected", action="append", default=[], help="negative control: case id")
    parser.add_argument("--accept-golden", action="store_true")
    parser.add_argument("--out", help="write the JSON results to this file")
    parser.add_argument("--env-dir", help="folder of dbs.env and dbs-mssql.env")
    parser.add_argument("--db-prefix", default="tsqlt", help="prefix of the private category databases")
    parser.add_argument("--keep-dbs", action="store_true", help="do not drop the private databases at the end")
    parser.add_argument("--reuse-dbs", action="store_true", help="use the private databases as they are")
    parser.add_argument("--build-shared-fixture", action="store_true",
                        help="build probe_fixture first (fresh throwaway engines only)")
    parser.add_argument("--private-fixture", action="store_true",
                        help="build the fixture as the private database <prefix>_fixture and run the cases of "
                        "probe_fixture there (engines whose probe_fixture holds another fixture version)")
    parser.add_argument("--write-fixture-digest", action="store_true",
                        help="with --private-fixture: write tsql_fixture/fixture_digest.json from the built fixture")
    parser.add_argument("--accept-reference", action="store_true",
                        help="write the SQL Server result of each case whose reference changed into expect.mssql "
                        "(use it with --only)")
    parser.add_argument("--quiet", action="store_true", help="no PASS lines")
    parser.add_argument("--gate", action="store_true",
                        help="the finish gate: a run in which no schemas case can run is a FAIL")
    parser.add_argument("--no-type-lane", action="store_true",
                        help="do not read the target type of the variable columns of the V01 cases")
    parser.add_argument("--error-numbers", action=argparse.BooleanOptionalAction, default=Context.error_numbers,
                        help="a SQL Server error with another Msg number than the expected one is a FAIL")
    args = parser.parse_args(argv)
    quiet = args.quiet
    if args.env_dir:
        eng.set_env_dir(args.env_dir)
    if args.accept_golden and (args.disable_rule or args.mutate_expected):
        parser.error("--accept-golden cannot go with --disable-rule or --mutate-expected")
    if args.accept_reference and (args.disable_rule or args.mutate_expected or not args.only):
        parser.error("--accept-reference needs --only and cannot go with --disable-rule or --mutate-expected")
    if args.write_fixture_digest and not args.private_fixture:
        parser.error("--write-fixture-digest needs --private-fixture")
    if args.private_fixture and args.db_prefix.lower().rstrip("_") == "probe":
        parser.error("--private-fixture needs a --db-prefix other than probe")
    if not re.match(r"^[a-z][a-z0-9_]{0,15}$", args.db_prefix.lower()):
        parser.error("--db-prefix must match [a-z][a-z0-9_]{0,15}")

    from tsql_translator import tsql
    if not tsql.AVAILABLE:
        say("FAIL  tsql is not available: %s" % tsql.PROBLEM)
        return 2
    from tsql_translator import tsql_schema
    missing = eng.missing_settings()
    if missing:
        say("FAIL  engine settings missing in %s: %s" % (eng.ENV_DIR, ", ".join(missing)))
        return 2
    held = lock(args.db_prefix.lower())
    started = time.time()
    ctx = Context()
    ctx.names = Names(args.db_prefix, private_fixture=args.private_fixture)
    ctx.schemas = Schemas(tsql_schema)
    ctx.disabled = frozenset(args.disable_rule)
    ctx.accept_golden = args.accept_golden
    ctx.error_numbers = args.error_numbers
    ctx.type_lane = not args.no_type_lane
    ctx.mutate = set(args.mutate_expected)
    ctx.skip = {}
    ctx.failed_setup = {}
    ctx.references = {}
    ctx.counters = {}
    cases = run_order(load_corpus(args.category or CATEGORIES, set(args.only.split(",")) if args.only else None,
                                  args.rule))
    say("cases: %d; engines: %s; env dir: %s; packages: %s" % (
        len(cases), ", ".join(eng.ENGINES), eng.ENV_DIR, json.dumps(eng.package_versions(), sort_keys=True)))
    built = []
    results = []
    failed = 0
    try:
        if args.build_shared_fixture:
            eng.build_fixture()
            say("set-up: probe_fixture built on the three engines")
        fixture_db = ctx.names.private(SHARED, "query")
        if args.private_fixture:
            for engine in eng.ENGINES:
                eng.create_db(engine, fixture_db, drop_first=True)
                built.append((engine, fixture_db))
                eng.load_fixture(engine, fixture_db)
            say("set-up: the fixture built as %s on the three engines" % fixture_db)
            if args.write_fixture_digest:
                digest = {engine: eng.fixture_digest(engine, fixture_db) for engine in eng.ENGINES}
                with open(eng.DIGEST_FILE, "w", encoding="utf-8") as handle:
                    json.dump(digest, handle, ensure_ascii=False, indent=1, sort_keys=True)
                say("set-up: %s written" % eng.DIGEST_FILE.name)
        for engine in eng.ENGINES:
            probe = eng.run(engine, "SELECT 1 FROM dual" if engine == "oracle" else "SELECT 1", db=fixture_db)
            if not probe["ok"]:
                say("FAIL  engine %s does not answer on %s: %s" % (engine, fixture_db, probe["error"]))
                return 2
        if not eng.verify_fixture(name=fixture_db, exact=True, log=None if quiet else say):
            say("FAIL  the fixture %s changed (row counts or digests differ from fixture_digest.json)" % fixture_db)
            return 2
        built += prepare(cases, ctx, args)
        by_category = collections.defaultdict(lambda: collections.defaultdict(collections.Counter))
        by_rule = collections.defaultdict(collections.Counter)
        for case in cases:
            if case["category"] in ctx.failed_setup:
                outcome = [(target, "FAIL", ctx.failed_setup[case["category"]], {}) for target in TARGETS]
            else:
                try:
                    outcome = run_case(tsql, case, ctx)
                except Exception as e:  # never lose the run for one case
                    outcome = [(target, "FAIL", "check error %s: %s" % (type(e).__name__, e), {})
                               for target in TARGETS]
            for target, status, detail, record in outcome:
                line(status, case["id"], target, detail)
                failed += status == "FAIL"
                by_category[case["category"]][target][status] += 1
                for rule in case.get("rules") or ["none"]:
                    by_rule[rule][status] += 1
                results.append({"id": case["id"], "category": case["category"], "rules": case.get("rules"),
                                "target": target, "status": status, "detail": detail, "record": record})
        if ctx.skip.get("schemas") and any(c["category"] == "schemas" for c in cases):
            text = ("no schemas case ran (%s): the N06 and N07 link and synonym cases are not covered"
                    % ctx.skip["schemas"])
            if args.gate:
                say("FAIL  schemas  -- " + text)
                failed += 1
            else:
                say("WARN  schemas  -- " + text)
        say("counts per category and target (PASS / FAIL / KNOWN / SKIP):")
        for category in CATEGORIES:
            for target in ("mssql",) + TARGETS:
                c = by_category.get(category, {}).get(target)
                if c:
                    say("  %-8s %-8s %5d %5d %5d %5d" % (category, target, c["PASS"], c["FAIL"], c["KNOWN"],
                                                         c["SKIP"]))
        say("counts per rule (PASS / FAIL / KNOWN / SKIP):")
        for rule in sorted(by_rule):
            c = by_rule[rule]
            say("  %-5s %5d %5d %5d %5d" % (rule, c["PASS"], c["FAIL"], c["KNOWN"], c["SKIP"]))
        if args.out:
            with open(args.out, "w", encoding="utf-8") as handle:
                json.dump({"generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                           "translator": "tsql-translator %s; sqlglot %s" % (tsql.PACKAGE_VERSION,
                                                                             tsql.SQLGLOT_VERSION),
                           "disabled": sorted(ctx.disabled), "mutated": sorted(ctx.mutate), "results": results},
                          handle, ensure_ascii=False, indent=1, default=str)
        if args.accept_golden:
            accept_goldens(results)
        if args.accept_reference:
            accept_references(results, ctx.references, cases)
    finally:
        if built and not args.keep_dbs:
            for engine, name in reversed(built):
                try:
                    eng.drop_db(engine, name)
                except Exception as e:
                    say("warning: drop of %s on %s failed: %s" % (name, engine, e))
        eng.close_all()
        held.close()
    say("%s: %d FAIL line(s), %d result line(s), %.0f s" % ("FAILED" if failed else "OK", failed, len(results),
                                                             time.time() - started))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
