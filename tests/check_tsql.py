"""Checks of the translator without a database: the corpus (part a) and the static checks (part b).

usage: python tests/check_tsql.py [--part a|b|all] [--category C] [--only ID[,ID]] [--rule PREFIX] [--disable-rule ID]...
                                  [--gate] [--verbose] [--fake-sqlglot-version V]

Run it with a Python that has sqlglot 30.23.0 and this package (``pip install -e ".[test]"``). No database, no
network. ``python -m pytest`` runs the same checks (tests/test_checks.py).

Part a: every case of ``tsql_corpus/*.json`` and target through ``tsql.translate()`` with the catalogue of the case
(``schema_fixture.json`` per category, ``schema_oracle_subset.json`` / ``schema_pg_subset.json`` for the schemas
cases): the refusal id must equal ``expect.<target>.refuse``, the warnings must hold ``expect.<target>.warnings`` and
``sql`` must equal the golden text ``expect.<target>.sql``. A null golden is counted ("no golden"); with ``--gate``
it is a FAIL. A refusal by an internal check or an internal error (its message has "internal:" or "internal
error": INTERNAL) is a FAIL even when the case expects that refusal id. Then the unit checks: the pre-pass (GO and $
inside strings and comments untouched, GO n, a variable across GO), V01, determinism, thread safety (8 threads
translate the corpus at the same time and give the serial results), the version guard (a fake
``sqlglot.__version__`` turns the translator off) and the time (median and p95 per case; a corpus median over 5 ms
is a FAIL). Counts per category and per rule are printed at the end.

Part b: the static checks of the source and the corpus: every substitution of a variable value goes through one
function, every write goes through one conversion point (the write matrix), the groups of ``tests/static_checks``
and the structure of the corpus and its tools (every SQL Server error that a running target must match has a class
of the engine harness, every ``known_error`` is a class).

Negative controls: ``--disable-rule N06`` (the cases of the rule FAIL once their goldens exist),
``--fake-sqlglot-version 30.24.0`` (the translator is off, part a FAILs).

Prints one line per FAIL (every line with --verbose) and the counts; exits 1 when a check fails.
"""
import argparse
import collections
import contextlib
import dataclasses
import gc
import json
import os
import re
import statistics
import sys
import threading
import time
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent.parent
CORPUS = TOOL_DIR / "tests" / "tsql_corpus"
CATEGORIES = ("select", "funcs", "dates", "query", "dml", "schemas")
TARGETS = ("oracle", "postgres")
MEDIAN_LIMIT_MS = 5.0
# the unit checks, each next to the others of its rule (value_form_checks runs them)
VALUE_FORM_UNITS = []
sys.path.insert(0, str(TOOL_DIR))
sys.path.insert(0, str(TOOL_DIR / "tests"))
import time_limits  # noqa: E402 - the one rule for the time limits of the checks

failures = []
verbose = False
INTERNAL = re.compile(r"\binternal(?::|\s+error\b)", re.I)
# an N'..' literal in a translation (not the N at the end of a name or of another literal); the T rules fold the
# comparisons around it, so a check asks whether the N stays, not where it stands
N_LITERAL = re.compile(r"(?<![A-Za-z0-9_$#'])N'")


def has_n_literal(sql):
    return bool(N_LITERAL.search(sql or ""))


def empty_identifier(sql):
    """The offset of the first delimited identifier without a name (``""``) in a translation, else None: it is invalid
    SQL on both targets (ORA-01741, PostgreSQL "zero-length delimited identifier"). A rule that writes the alias of a
    select item that has no name gave it (T05 ``MIN(UPPER(city)) AS ""``). Text literals,
    comments and identifiers that hold a doubled quote are skipped."""
    text, at, end = sql or "", 0, len(sql or "")
    while at < end:
        if text[at] == "'":
            at = text.find("'", at + 1)
            while at != -1 and text.startswith("''", at):
                at = text.find("'", at + 2)
            at = end if at == -1 else at + 1
        elif text.startswith("--", at):
            at = end if text.find("\n", at) == -1 else text.find("\n", at)
        elif text.startswith("/*", at):
            at = end if text.find("*/", at + 2) == -1 else text.find("*/", at + 2) + 2
        elif text[at] == '"':
            close = text.find('"', at + 1)
            while close != -1 and text.startswith('""', close):
                close = text.find('"', close + 2)
            if close == at + 1:
                return at
            at = end if close == -1 else close + 1
        else:
            at += 1
    return None


def check(name, ok, detail=""):
    if verbose or not ok:
        print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("  -- " + str(detail)[:400]) if detail and not ok else ""))
    if not ok:
        failures.append(name)
    return ok


# -- corpus ------------------------------------------------------------------------------------------------------

def load_corpus(categories, only=None, rule=None):
    out = []
    for category in categories:
        path = CORPUS / ("%s.json" % category)
        with open(path, encoding="utf-8") as handle:
            doc = json.load(handle)
        for case in doc["cases"]:
            if only and case["id"] not in only and case["id"].split("/", 1)[1] not in only:
                continue
            if rule and not any(r.startswith(rule) for r in case.get("rules") or ()):
                continue
            out.append(case)
    return out


def load_schemas(tsql_schema):
    """{(schema name, category, target): TsqlSchema} of the corpus catalogue documents."""
    with open(CORPUS / "schema_fixture.json", encoding="utf-8") as handle:
        fixture = json.load(handle)["catalogues"]
    out = {}
    for category, docs in fixture.items():
        for target in TARGETS:
            out[("fixture", category, target)] = tsql_schema.build(docs[target])
    for name, file_name in (("oracle_subset", "schema_oracle_subset.json"), ("pg_subset", "schema_pg_subset.json")):
        with open(CORPUS / file_name, encoding="utf-8") as handle:
            doc = json.load(handle)
        target = "oracle" if doc.get("kind") == "oracle" else "postgres"
        out[(name, "schemas", target)] = tsql_schema.build(doc)
    return out


def case_schema(schemas, case, target):
    return schemas.get((case.get("schema"), case["category"], target))


def translate_case(tsql, schemas, case, target, disabled):
    options = tsql.Options(**(case.get("options") or {}))
    ctx = tsql.Context(target=target, mode=case["mode"], schema=case_schema(schemas, case, target), options=options)
    return tsql.translate(case["tsql"], ctx, _disabled=disabled)


def internal_refusal(result):
    """The message of a refusal by an internal check or an internal error (INTERNAL), else None."""
    if result is None or result.ok or result.refusal is None:
        return None
    message = result.refusal.message or ""
    return message if INTERNAL.search(message) else None


def judge(case, target, result):
    """(status, detail): status PASS, FAIL or NOGOLDEN for one translation against the case expectations."""
    expect = case["expect"][target]
    want = expect.get("refuse")
    if want:
        if result.ok:
            return "FAIL", "expected refusal %s, got a translation: %s" % (want, (result.sql or "")[:200])
        if result.refusal.id != want:
            return "FAIL", "expected refusal %s, got %s: %s" % (want, result.refusal.id, result.refusal.message)
        return "PASS", None
    if not result.ok:
        return "FAIL", "refused %s: %s" % (result.refusal.id, result.refusal.message)
    empty = empty_identifier(result.sql)
    if empty is not None:
        return "FAIL", "the translation holds a delimited identifier without a name: ..%s.." % (
            " ".join(result.sql[max(0, empty - 60):empty + 20].split()))
    shown = {note.id for note in result.warnings}
    missing = [w for w in expect.get("warnings") or () if w not in shown]
    if missing:
        return "FAIL", "warnings %s missing (shown %s)" % (missing, sorted(shown))
    golden = expect.get("sql")
    if golden is None:
        return "NOGOLDEN", None
    if result.sql != golden:
        return "FAIL", "translation differs from the golden text:\n%s\n-- golden --\n%s" % (result.sql, golden)
    return "PASS", None


def part_a_corpus(tsql, tsql_schema, args):
    schemas = load_schemas(tsql_schema)
    cases = load_corpus(args.category or CATEGORIES, set(args.only.split(",")) if args.only else None, args.rule)
    disabled = frozenset(args.disable_rule or ())
    by_category = collections.defaultdict(collections.Counter)
    by_rule = collections.defaultdict(collections.Counter)
    times = []
    results = {}
    internal = []
    for case in cases:
        for target in TARGETS:
            if case["expect"][target].get("skip"):
                continue
            started = time.perf_counter()
            result = translate_case(tsql, schemas, case, target, disabled)
            times.append((time.perf_counter() - started) * 1000)
            results[(case["id"], target)] = (result.ok, result.sql, result.refusal.id if result.refusal else None)
            status, detail = judge(case, target, result)
            found = internal_refusal(result)
            if found:
                internal.append("%s %s" % (case["id"], target))
                if status != "FAIL":
                    status, detail = "FAIL", "an internal refusal: %s" % (
                        found[:300])
            if status == "NOGOLDEN" and args.gate:
                status, detail = "FAIL", "no golden translation (run check_tsql_engines.py --accept-golden first)"
            by_category[case["category"]][status] += 1
            for rule in case.get("rules") or ["none"]:
                by_rule[rule][status] += 1
            check("A %s %s" % (case["id"], target), status != "FAIL", detail)
    check("A internal-refusal gate: no corpus translation is refused by an internal check or an internal error (%d)"
          % len(internal), not internal, internal[:10])
    if times:
        median = statistics.median(times)
        p95 = sorted(times)[max(0, int(len(times) * 0.95) - 1)]
        print("time per translation: median %.2f ms, p95 %.2f ms, max %.1f ms (%d translations)"
              % (median, p95, max(times), len(times)))
        if not args.only and not args.rule:
            name = "A corpus median time under %.0f ms" % MEDIAN_LIMIT_MS
            check(name, time_limits.within(name, median, MEDIAN_LIMIT_MS), "%.2f ms" % median)
    print("counts per category (PASS / FAIL / NOGOLDEN):")
    for category in sorted(by_category):
        c = by_category[category]
        print("  %-8s %5d %5d %5d" % (category, c["PASS"], c["FAIL"], c["NOGOLDEN"]))
    print("counts per rule (PASS / FAIL / NOGOLDEN):")
    for rule in sorted(by_rule):
        c = by_rule[rule]
        print("  %-5s %5d %5d %5d" % (rule, c["PASS"], c["FAIL"], c["NOGOLDEN"]))
    return cases, schemas, results


# -- unit checks ---------------------------------------------------------------------------------------------------

@contextlib.contextmanager
def family_conversions():
    """The conversion table without the refuse entries that the read-CAST measurement wrote, and the seed entry where such
    a refusal replaced one (a pair of two types without parameters, date to datetime). The unit checks of the rounds
    before it test the lowerings of the family entries, which the other types of each family still take (int into
    varchar(6); the measured exact pair is int into varchar(5)); the shipped table and its refusals are tested by the
    corpus"""
    from tsql_translator import tsql_convert
    saved = dict(tsql_convert.CONVERSIONS)
    seed = {c.key: c for c in tsql_convert.seed_conversions()}
    table = {}
    for key, entry in saved.items():
        if entry.recipe == tsql_convert.RECIPE_REFUSE and not entry.validation:
            if key in seed:
                table[key] = seed[key]
        else:
            table[key] = entry
    tsql_convert.install(table)
    try:
        yield
    finally:
        tsql_convert.install(saved)


def legacy_unit_checks(tsql, tsql_schema, tr, fixture_ora, schemas):
    """The unit checks of the rule groups (``family_conversions``)."""
    review_checks(tsql, tr, fixture_ora, schemas)
    lane_checks(tsql, tr, schemas)
    reported_checks(tsql, tr, schemas)
    decision_table_checks(tsql, tr, schemas)
    chain_checks(tsql, tr, schemas)
    value_form_checks(tsql, tr, schemas)
    h_checks(tsql, tr, schemas)
    funcs_review_checks(tsql, tr)
    funcs_class_checks(tsql, tr)
    funcs_derived_checks(tsql, tr, schemas)
    dml_review_checks(tsql, tsql_schema, schemas)
    dml_class_checks(tsql, tsql_schema, schemas)
    dml_input_checks(tsql, tsql_schema, schemas)
    k_checks(tsql, tr, schemas)
    core_checks(tsql, tr, schemas)
    write_review_checks(tsql, schemas)
    build_review_checks(tsql, schemas)
    union_type_checks(tsql, schemas)


def unit_checks(tsql, tsql_schema, schemas, cases, serial):
    Context, Options = tsql.Context, tsql.Options
    fixture_ora = schemas[("fixture", "select", "oracle")]
    fixture_pg = schemas[("fixture", "select", "postgres")]

    def tr(text, target="oracle", mode="read", schema=None, **options):
        schema = schema if schema is not None else (fixture_ora if target == "oracle" else fixture_pg)
        doc = getattr(schema, "document", None)
        if "profile" not in options and doc and tsql_schema.has_odoo_flags(doc):
            options["profile"] = "odoo"  # the checks of the Odoo rules
        return tsql.translate(text, Context(target, mode, schema, Options(**options)))

    # API shape
    check("API Options fields (icu_collations of T03/T04, charset of L04, profile of the Odoo rules, session_utc of "
          "W08)",
          [f.name for f in dataclasses.fields(tsql.Options)]
          == ["text_rules", "lang", "company", "nchar_keep", "icu_collations", "charset", "profile", "session_utc"],
          [f.name for f in dataclasses.fields(tsql.Options)])
    check("API Context fields", [f.name for f in dataclasses.fields(tsql.Context)]
          == ["target", "mode", "schema", "options"])
    names = [f.name for f in dataclasses.fields(tsql.Translation)]
    check("API Translation fields", names[:11] == ["ok", "sql", "keyword", "source_keyword", "rules", "warnings",
                                                   "refusal", "returning", "schema_state", "translator",
                                                   "elapsed_ms"], names)
    check("API Refusal and Note fields", [f.name for f in dataclasses.fields(tsql.Refusal)]
          == ["id", "message", "line", "col"] and [f.name for f in dataclasses.fields(tsql.Note)]
          == ["id", "text", "rule"])
    result = tr("SELECT code FROM customers WHERE customer_id = 1")
    check("API translator text names the package version",
          re.fullmatch(r"tsql-translator %s; sqlglot 30\.23\.0; schema [0-9a-f]{12}" % re.escape(tsql.PACKAGE_VERSION),
                       result.translator or ""), result.translator)
    check("API keyword and source keyword", result.keyword == "SELECT" and result.source_keyword == "SELECT",
          (result.keyword, result.source_keyword))

    # pre-pass (P2)
    result = tr("SELECT 'a\nGO\nb $1.50' AS s, N'x -- y' AS t FROM customers WHERE customer_id = 1 -- GO\n")
    check("pre-pass: GO and $ inside a string and a comment are untouched",
          result.ok and "a\nGO\nb $1.50" in (result.sql or ""), result.refusal or result.sql)
    result = tr("SELECT code FROM customers WHERE customer_id = 1\nGO\n")
    check("pre-pass: a trailing GO line is removed (B01)", result.ok and "B01" in result.rules, result.refusal)
    result = tr("SELECT 1 AS a\nGO 2\n")
    check("pre-pass: GO n is refused (R02)", not result.ok and result.refusal.id == "R02", result.refusal)
    result = tr("DECLARE @a INT = 1\nGO\nSELECT code FROM customers WHERE customer_id = @a")
    check("pre-pass: a variable of another GO batch is undeclared (R49)",
          not result.ok and result.refusal.id == "R49", result.refusal)
    result = tr("SELECT $1.50 AS m, -$2 AS n FROM customers WHERE customer_id = 1")
    check("pre-pass: money literals (B08)", result.ok and "B08" in result.rules and "$" not in result.sql,
          result.refusal or result.sql)
    result = tr("UPDATE TOP (5) customers SET city = 'X'", mode="write")
    check("pre-pass: UPDATE TOP (n) is refused (R16)", not result.ok and result.refusal.id == "R16", result.refusal)
    result = tr("UPDATE products SET qty_on_hand += 2 * 3 WHERE product_id = 1", mode="write")
    check("pre-pass: compound assignment keeps the precedence (B11)",
          result.ok and re.search(r"QTY_ON_HAND\s*\+\s*\(\s*2 \* 3\s*\)", result.sql or ""), result.refusal or result.sql)

    # V01 items 1-7
    result = tr("DECLARE @i INT = 2.7; SELECT customer_id FROM customers WHERE customer_id = @i")
    check("V01 item 2: int truncates toward zero", result.ok and re.search(r"= 2\b", result.sql or ""), result.sql)
    result = tr("DECLARE @d DECIMAL(5,2) = 1.005; SELECT customer_id FROM customers WHERE credit_limit = @d")
    check("V01 item 2: decimal rounds half away from zero", result.ok and "1.01" in (result.sql or ""), result.sql)
    result = tr("DECLARE @s VARCHAR(3) = 'C00123'; SELECT customer_id FROM customers WHERE code = @s")
    check("V01 item 2: varchar(n) cuts to n characters", result.ok and "'C00'" in (result.sql or ""), result.sql)
    result = tr("DECLARE @d DATE = '2024-02-29'; SELECT cal_date FROM calendar WHERE cal_date = @d")
    check("V01 item 2: a date variable is a typed literal", result.ok and "DATE '2024-02-29'" in (result.sql or ""),
          result.sql)
    result = tr("DECLARE @b BIT = 5; SELECT customer_id FROM customers WHERE is_active = @b")
    check("V01 item 2: bit n <> 0 is 1", result.ok and re.search(r"= 1\b", result.sql or ""), result.sql)
    result = tr("DECLARE @v INT; SELECT customer_id FROM customers WHERE customer_id = @v")
    check("V01 item 1: DECLARE without a value is a typed NULL", result.ok and "NULL" in (result.sql or ""),
          result.sql)
    result = tr("DECLARE @n INT; SET @n = (SELECT COUNT(*) FROM orders); SELECT @n AS n")
    check("V01 item 3: SET @v = (subquery) in Read is the scalar subquery",
          result.ok and "COUNT(*)" in (result.sql or ""), result.refusal or result.sql)
    result = tr("DECLARE @n INT; SET @n = (SELECT COUNT(*) FROM orders); UPDATE products SET qty_on_hand = @n "
                "WHERE product_id = 1", mode="write")
    check("V01 item 6: a variable from a query in Write is refused (R06)",
          not result.ok and result.refusal.id == "R06", result.refusal)
    result = tr("DECLARE @c VARCHAR(20); SELECT @c = code FROM customers WHERE city = 'Ipoh'; SELECT @c AS c")
    check("V01 item 4: SELECT @v = col without ORDER BY, aggregate or unique key is refused (R06)",
          not result.ok and result.refusal.id == "R06", result.refusal)
    result = tr("DECLARE @c VARCHAR(20); SELECT @c = code FROM customers WHERE customer_id <= 3 ORDER BY customer_id; "
                "SELECT @c AS c")
    check("V01 item 4: SELECT @v = .. ORDER BY keeps the last row (order reversed, one row)",
          result.ok and "DESC" in (result.sql or "").upper(), result.refusal or result.sql)
    result = tr("DECLARE @m MONEY; SELECT @m = MAX(credit_limit) FROM customers; SELECT @m AS m")
    check("V01 item 4: SELECT @v = aggregate is one scalar subquery", result.ok and "MAX(" in (result.sql or ""),
          result.refusal or result.sql)
    result = tr("DECLARE @n INT = 3; SELECT TOP (@n) customer_id FROM customers ORDER BY customer_id",
                target="postgres")
    check("V01 item 5: a variable in TOP", result.ok and re.search(r"LIMIT 3\b|FETCH FIRST 3 ROWS", result.sql or ""),
          result.sql)
    result = tr("SELECT customer_id FROM customers WHERE code = @nope")
    check("V01 item 7: an undeclared variable is R49", not result.ok and result.refusal.id == "R49", result.refusal)
    result = tr("DECLARE @n INT = 5; UPDATE products SET qty_on_hand = @n WHERE product_id = 5", mode="write")
    check("V01 in Write: DECLARE of a constant is inlined (C5)", result.ok and re.search(r"= 5\b", result.sql or ""),
          result.refusal or result.sql)
    with family_conversions():
        legacy_unit_checks(tsql, tsql_schema, tr, fixture_ora, schemas)

    # determinism
    sample = [c for c in cases if c["category"] != "schemas"][:150]
    same = True
    for case in sample:
        for target in TARGETS:
            schema = schemas.get(("fixture", case["category"], target))
            a = tsql.translate(case["tsql"], Context(target, case["mode"], schema, Options()))
            b = tsql.translate(case["tsql"], Context(target, case["mode"], schema, Options()))
            if (a.sql, a.rules, a.refusal and a.refusal.id) != (b.sql, b.rules, b.refusal and b.refusal.id):
                same = False
                check("determinism %s %s" % (case["id"], target), False, (a.sql, b.sql))
    check("determinism: two translations of %d cases are equal" % len(sample), same)

    # thread safety
    work = [(case, target) for case in cases for target in TARGETS
            if (case["id"], target) in serial][:1200]
    outcome = {}
    lock = threading.Lock()

    def worker(items):
        for case, target in items:
            result = translate_case(tsql, schemas, case, target, frozenset())
            with lock:
                outcome[(case["id"], target, threading.get_ident())] = (
                    result.ok, result.sql, result.refusal.id if result.refusal else None)

    # Each thread starts at another place of the list, so that the same cases run at the same time in other orders.
    threads = [threading.Thread(target=worker, args=(work[i * len(work) // 8:] + work[:i * len(work) // 8],))
               for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    diff = [key for key, value in outcome.items() if value != serial[(key[0], key[1])]]
    check("thread safety: 8 threads translate %d cases with the serial results" % len(work), not diff,
          diff[:5])

    # a Write without a catalogue is refused (R19)
    result = tsql.translate("UPDATE res_partner SET name = 'x' WHERE id = 1", Context("postgres", "write", None, Options()))
    check("PostgreSQL Write without a catalogue is refused (R19)", not result.ok and result.refusal.id == "R19"
          and result.schema_state == "missing", result.refusal)
    pg_first = tsql_schema.build({"kind": "postgres", "database": "app", "tables": [
        {"name": "res_partner", "kind": "table", "keys": [{"type": "P", "columns": ["id"]}],
         "columns": [{"name": "id", "type": "integer", "not_null": True},
                     {"name": "name", "type": "character varying", "not_null": False}]}]})
    result = tsql.translate("UPDATE res_partner SET name = 'x' WHERE id = 1",
                            Context("postgres", "write", pg_first, Options()))
    check("PostgreSQL Write with the catalogue translates", result.ok and result.schema_state == "loaded", result.refusal)

def select_assign_checks(tsql, tr, schemas):
    """G2 (matrix B2, tables B1) and G6 (tables F1): SELECT @x = .. FROM .. with other variables."""
    sql_of = lambda result: " ".join((result.sql or "").split())  # noqa: E731
    for target in TARGETS:
        for text, want in (
                ("DECLARE @id int = 1001; DECLARE @cust int; SELECT TOP 1 @cust = customer_id FROM orders WHERE "
                 "order_id >= @id ORDER BY order_id; SELECT @cust AS c FROM orders WHERE order_id = 1001", ">= 1001"),
                ("DECLARE @k int = 2; DECLARE @t int; SELECT @t = SUM(qty) * @k FROM order_lines; SELECT @t AS t FROM "
                 "orders WHERE order_id = 1001", "* 2"),
                ("DECLARE @q int = 2; DECLARE @n int; SELECT @n = COUNT(*) FROM orders o JOIN order_lines l ON "
                 "l.order_id = o.order_id AND l.qty > @q; SELECT @n AS n FROM orders WHERE order_id = 1001", "> 2"),
                ("DECLARE @k int = 2; DECLARE @o int; SELECT TOP 1 @o = order_id FROM order_lines GROUP BY order_id "
                 "HAVING COUNT(*) > @k ORDER BY order_id; SELECT @o AS o FROM orders WHERE order_id = 1001", "> 2"),
                ("DECLARE @id int = 1005; DECLARE @c int; SELECT @c = customer_id FROM orders WHERE order_id = @id; "
                 "SELECT @c AS c FROM orders WHERE order_id = 1001", "= 1005")):
            result = tr(text, target=target)
            check("%s .. gives %s and no variable text on %s" % (text[30:90], want, target),
                  result.ok and want in sql_of(result) and not re.search(r"[@$][a-z]", sql_of(result)),
                  result.refusal or result.sql)
        result = tr("DECLARE @a int, @b int; SELECT TOP 1 @a = product_id, @b = qty_on_hand FROM products ORDER BY "
                    "NEWID(); SELECT @a AS a, @b AS b FROM orders WHERE order_id = 1001", target=target)
        check("two variables from a random row are refused on %s" % target,
              not result.ok and result.refusal.id == "R25" and "same row" in result.refusal.message, result.refusal)
        result = tr("DECLARE @a int, @b int; SELECT TOP 1 @a = product_id, @b = qty_on_hand FROM products ORDER BY "
                    "qty_on_hand, product_id; SELECT @a AS a, @b AS b FROM orders WHERE order_id = 1001", target=target)
        check("two variables from an ordered row translate on %s" % target, result.ok, result.refusal)


VALUE_FORM_UNITS.append(select_assign_checks)


def lane_checks(tsql, tr, schemas):
    """Reported inputs: each check failed before its fix.
    The SQL Server results in the names were measured on SQL Server 2022 CU26 of the probe; the engine proof of each
    item is in the corpus (tools/tsql_finish_cases.json)."""
    from tsql_translator import tsql_dialects

    def sql_of(result):
        return " ".join((result.sql or "").split())

    def refused(result, rid):
        return not result.ok and result.refusal.id == rid

    # a bare ORDER BY name binds to the select-list alias before a column (N02)
    for target, want in (("oracle", 'ORDER BY "Credit_Limit" DESC'), ("postgres", 'ORDER BY "Credit_Limit" DESC')):
        result = tr("SELECT customer_id AS Credit_Limit FROM customers ORDER BY CREDIT_LIMIT DESC", target=target)
        check("ORDER BY <alias that is also a column> sorts by the alias on %s" % target,
              result.ok and want in sql_of(result), result.refusal or result.sql)
    result = tr("SELECT customer_id AS CREDIT_LIMIT FROM customers ORDER BY credit_limit + 0")
    check("an Oracle ORDER BY expression reads the column (qualified), not the alias",
          result.ok and "ORDER BY CUSTOMERS.CREDIT_LIMIT + 0" in sql_of(result), result.refusal or result.sql)
    result = tr("SELECT code AS name, name FROM customers ORDER BY name")
    check("an ORDER BY name of two outputs is R49 (SQL Server Msg 209)", refused(result, "R49"),
          result.refusal or result.sql)

    # an unqualified reference to a CTE or derived-table column uses the defining spelling (N02)
    for target, want in (("oracle", 'SELECT "Level" FROM c'), ("postgres", "SELECT Level FROM c")):
        result = tr("WITH c AS (SELECT order_id AS [Level] FROM orders) SELECT level FROM c", target=target)
        check("an unqualified CTE column reads the defining spelling on %s" % target,
              result.ok and want in sql_of(result), result.refusal or result.sql)
    result = tr("SELECT [Unit Price] FROM (SELECT order_id AS [unit price] FROM orders) d", target="postgres")
    check("an unqualified derived-table column reads the defining spelling",
          result.ok and 'SELECT "unit price" FROM' in sql_of(result), result.refusal or result.sql)

    # L06 keeps three-valued logic and maps the blank idioms exactly (Oracle)
    blank = "( LENGTH(CODE) > 0 AND RTRIM(CODE) IS NULL )"
    # W01 shows for a column form (a '' of SQL Server is NULL here); the null-safe form is exact: no W01
    for text, want, label, w01 in (
            ("code = ''", blank, "col = '' is UNKNOWN for NULL (LENGTH), TRUE for a blank value", True),
            ("NOT (code <> '')", "NOT ( NOT %s )" % blank, "NOT (col <> '') is NOT of NOT of the blank test", True),
            ("ISNULL(code, '') = ''", "RTRIM(CODE) IS NULL", "ISNULL(col, '') = '' finds NULL and blank values",
             False),
            ("COALESCE(code, '') <> ''", "NOT RTRIM(CODE) IS NULL", "COALESCE(col, '') <> ''", False),
            ("LTRIM(RTRIM(code)) = ''", blank, "LTRIM(RTRIM(col)) = '' is the blank test of col", True),
            ("code LIKE ''", blank, "varchar LIKE '' is the blank test", True),
            ("note NOT LIKE ''", "NOT LENGTH(NOTE) = 0", "nvarchar NOT LIKE '' keeps its NOT", True)):
        result = tr("SELECT customer_id FROM customers WHERE " + text)
        check("%s (%s)" % (label, "W01" if w01 else "exact: no W01"), result.ok and want in
              sql_of(result) and ("W01" in {n.id for n in result.warnings}) == w01, result.refusal or result.sql)
    result = tr("SELECT customer_id FROM customers WHERE SUBSTRING(code, 1, 2) = ''")
    check("another expression compared with '' is R25", refused(result, "R25"), result.refusal or result.sql)
    result = tr("SELECT customer_id FROM (SELECT customer_id, LTRIM(code) AS t FROM customers) d WHERE t = ''")
    check("a derived column compared with '' shows the W01 text of the row difference",
          result.ok and any(n.id == "W01" and "not a stored column" in n.text for n in result.warnings),
          result.refusal or result.sql)
    result = tr("SELECT CASE code WHEN '' THEN 'b' ELSE 'o' END AS k FROM customers")
    check("CASE col WHEN '' takes the searched L06 form", result.ok and "CASE WHEN %s THEN" % blank
          in sql_of(result), result.refusal or result.sql)

    # SELECT @v = e without FROM never assigns unconditionally
    result = tr("DECLARE @v INT = 7; SELECT @v = 5 WHERE 1 = 0; SELECT order_id FROM orders WHERE order_id = @v")
    check("SELECT @v = e WHERE <cond> without FROM is CASE WHEN <cond> (SQL Server keeps 7)",
          result.ok and "CASE WHEN 1 = 0 THEN 5 ELSE 7 END" in sql_of(result), result.refusal or result.sql)
    for text in ("SELECT TOP 0 @v = 5", "SELECT @v = 5 HAVING 1 = 0"):
        result = tr("DECLARE @v INT = 7; %s; SELECT order_id FROM orders WHERE order_id = @v" % text)
        check("%s without FROM is R25" % text, refused(result, "R25"), result.refusal or result.sql)
    result = tr("DECLARE @v INT = 7; SELECT @v = 5 WHERE 1 = 0; DELETE FROM orders WHERE order_id = @v", mode="write")
    check("in Write a conditional SELECT assignment is R06", refused(result, "R06"),
          result.refusal or result.sql)

    # B02 drops only its spec list; options that stop SQL Server from running or committing are refused
    for option in ("NOEXEC ON", "PARSEONLY ON", "FMTONLY ON", "SHOWPLAN_XML ON", "IMPLICIT_TRANSACTIONS ON",
                   "ANSI_DEFAULTS ON", "ANSI_WARNINGS OFF", "STATISTICS IO ON"):
        result = tr("SET %s; UPDATE orders SET status = 'x' WHERE order_id = 1" % option, mode="write")
        check("SET %s before a write is R24" % option, refused(result, "R24"), result.refusal or result.sql)
    result = tr("SET NOEXEC OFF; SET ANSI_PADDING ON; SET NOCOUNT ON; UPDATE orders SET status = 'x' WHERE "
                "order_id = 1", mode="write")
    check("the defaults (NOEXEC OFF, ANSI_PADDING ON) and NOCOUNT are dropped",
          result.ok and sql_of(result).startswith("UPDATE ORDERS"), result.refusal or result.sql)

    # statements on separate lines without semicolons (B12)
    from tsql_translator import tsql_base
    rc = tsql_base.RuleContext("oracle", "read", tsql.Options(), None, frozenset())
    for text, want, label in (
            ("DECLARE @x INT = 3\nSELECT 1 AS a FROM t WHERE b = @x", 1, "DECLARE, then SELECT on the next line"),
            ("SET NOCOUNT ON\nUSE db\nSELECT a FROM t", 2, "SET option, USE, SELECT"),
            ("INSERT INTO t (a)\nSELECT a FROM u", 0, "INSERT and its SELECT"),
            ("SELECT a FROM t\nUNION ALL\nSELECT a FROM u", 0, "a set operator and its SELECT"),
            ("UPDATE t\nSET a = 1\nWHERE b = 2", 0, "UPDATE and its SET"),
            ("WITH c AS (SELECT 1 AS a)\nSELECT a FROM c", 0, "a CTE and its SELECT"),
            ("MERGE t USING s ON t.a = s.a\nWHEN MATCHED THEN\nUPDATE SET a = 1\nWHEN NOT MATCHED THEN\n"
             "INSERT (a) VALUES (1);", 0, "MERGE and its WHEN clauses"),
            ("SELECT a FROM t\nWHERE b IN (\nSELECT b FROM u)", 0, "a subquery on its own line"),
            ("SELECT 'x\nSELECT' AS a -- SELECT\nFROM t", 0, "a keyword in a string or a comment"),
            ("SELECT TOP 5 WITH TIES a FROM t WITH (NOLOCK)\nORDER BY a", 0, "WITH TIES and a table hint"),
            ("BEGIN TRAN\nUPDATE t SET a = 1\nCOMMIT", 2, "BEGIN TRAN, UPDATE, COMMIT"),
            ("UPDATE t SET a = 1\nSET @x = 2\nSELECT @x AS x", 2, "a SET after the SET of an UPDATE")):
        tokens = tsql_dialects.TsqlX().tokenize(text)
        got = tsql.statement_splits(tokens, rc)
        check("%s gives %d split(s)" % (label, want), len(got) == want, (got, text))
    result = tr("DECLARE @x INT = 1 SELECT customer_id FROM customers WHERE customer_id = @x")
    check("a new statement on the same line without ; is R25 'end each statement with ;'",
          refused(result, "R25") and "end each statement with ;" in result.refusal.message, result.refusal or result.sql)

    # a node that a rule makes keeps the spelling that the rule made (a fake rule at P9 and at P11)
    from tsql_translator import tsql_base

    def rownum(node, rc):
        return tsql_base.exp.column("ROWNUM") if node.name.lower() == "customer_id" else None
    fake = tsql_base.Rule("ZZ9", rownum, nodes=(tsql_base.exp.Column,), targets=("oracle",))
    for step in ("P9_RULES", "P11_RULES"):
        saved = getattr(tsql, step)
        try:
            setattr(tsql, step, [fake] + list(saved))
            result = tr("SELECT customer_id FROM customers")
        finally:
            setattr(tsql, step, saved)
        check("a rule at %s that makes ROWNUM gets ROWNUM, not \"ROWNUM\"" % step.split("_")[0],
              result.ok and "SELECT ROWNUM FROM" in sql_of(result), result.refusal or result.sql)

    # Read refuses SELECT INTO anywhere in the tree (R48)
    for target in ("oracle", "postgres"):
        result = tr("SELECT customer_id INTO newtab FROM customers UNION SELECT customer_id FROM customers",
                    target=target)
        check("Read refuses SELECT INTO in a UNION branch on %s (R48)" % target, refused(result, "R48"),
              result.refusal or result.sql)

    # V01 converts a date variable to its declared type (SQL Server 2022 values in the labels). The check asks for
    # the converted value and not for its form: with rule group T3 the date rules write DATE, TIMESTAMP or TO_DATE
    # and may move the comparison (datetime2 against a datetime column); the raw text never stays
    for decl, raw, want in (("date = '2024-01-02 13:45'", "13:45", "'2024-01-02'"),
                            ("datetime = '2024-01-31 23:59:59.999'", "23:59", "'2024-02-01"),
                            ("datetime = '2024-01-31 10:00:00.002'", ".002", "'2024-01-31 10:00:00.003'"),
                            ("datetime = '2024-01-31 10:00:00.005'", ".005", "'2024-01-31 10:00:00.007'"),
                            ("smalldatetime = '2024-01-31 10:00:29.998'", "29.998", "'2024-01-31 10:00:00'"),
                            ("smalldatetime = '2024-01-31 10:00:29.999'", "29.999", "'2024-01-31 10:01:00'"),
                            ("datetime2(2) = '2024-01-31 10:00:00.125'", ".125", "'2024-01-31 10:00:00.13'"),
                            ("datetime = '01/31/2024'", "01/31", "'2024-01-31")):
        for target in ("oracle", "postgres"):
            result = tr("DECLARE @d %s; SELECT dt FROM calendar WHERE dt = @d" % decl, target=target)
            check("DECLARE @d %s is the value %s on %s" % (decl, want, target),
                  result.ok and want in sql_of(result) and raw not in sql_of(result), result.refusal or result.sql)
    for decl, rid in (("datetime = '2024-01-31 10:00:00.1234'", "R50"), ("date = '2024-01-02 24:00'", "R50")):
        result = tr("DECLARE @d %s; SELECT dt FROM calendar WHERE dt = @d" % decl)
        check("DECLARE @d %s is %s, never the raw text" % (decl, rid), refused(result, rid),
              result.refusal or result.sql)

    # B08 inside the B11 expression; R19 exempts only $action
    result = tr("UPDATE products SET unit_price += $5 WHERE product_id = 1", mode="write")
    check("price += $5 is price + (5) (B08 inside B11)", result.ok and "$" not in sql_of(result)
          and re.search(r"UNIT_PRICE \+ \( *5 *\)", sql_of(result)), result.refusal or result.sql)
    result = tr("UPDATE products SET unit_price = $abc WHERE product_id = 1", mode="write")
    check("a $name column in Write is R19 (SQL Server Msg 126)", refused(result, "R19"),
          result.refusal or result.sql)

    # V01 integer conversion as SQL Server (blanks, range, truncation toward zero)
    # (7 / 2.0: the division is the decimal division of rule group T2; the property is the INT cast of a TRUNC;
    # A tinyint literal is SMALLINT on PostgreSQL, the declared type)
    for decl, want in (("int = ' - 3 '", r"= -3\b"), ("int = '+'", r"= 0\b"),
                       ("tinyint = 255.9", r"= CAST\(255 AS SMALLINT\)"),
                       ("int = 7 / 2.0", r"= CAST\(TRUNC\(.*\b7\b.*\b2\.0\b.*\) AS INT\)")):
        result = tr("DECLARE @i %s; SELECT order_id FROM orders WHERE order_id = @i" % decl, target="postgres")
        check("DECLARE @i %s gives %s" % (decl, want), result.ok and re.search(want, sql_of(result)),
              result.refusal or result.sql)
    for decl in ("int = '12 3'", "int = '12.5'", "tinyint = 300", "tinyint = -1", "smallint = '32768'",
                 "int = 2147483648"):
        result = tr("DECLARE @i %s; SELECT order_id FROM orders WHERE order_id = @i" % decl)
        check("DECLARE @i %s is R25 (SQL Server raises an error)" % decl, refused(result, "R25"),
              result.refusal or result.sql)

    # F10: TOP .. PERCENT is never dropped (refused unless the query rule Q02 changed it; Q02 is switched off here so
    # that the check also holds in a build with rule group T4)
    for target in ("oracle", "postgres"):
        result = tsql.translate("SELECT TOP (2) PERCENT order_id FROM orders ORDER BY order_id",
                                tsql.Context(target, "read", schemas[("fixture", "select", target)], tsql.Options()),
                                _disabled=frozenset({"Q02"}))
        check("F10: TOP (2) PERCENT without Q02 is R25 on %s, never FETCH FIRST 2 ROWS" % target,
              refused(result, "R25") and "PERCENT" in result.refusal.message, result.refusal or result.sql)

    # F11: more than 4 distinct database links in one statement are refused (OPEN_LINKS = 4: ORA-02020)
    subset = schemas[("oracle_subset", "schemas", "oracle")]
    joins = ["LEMIM2.ZUTA.TOAD_PLAN_TABLE a", "KAPUK2.NUME.TOAD_PLAN_TABLE b ON b.ID = a.ID",
             "DEKOD2.TOL.TOAD_PLAN_TABLE c ON c.ID = a.ID", "SENUN2.LARE.TOAD_PLAN_TABLE d ON d.ID = a.ID",
             "GIGOS.FES.TOAD_PLAN_TABLE e ON e.ID = a.ID"]
    for count in (4, 5):
        result = tr("SELECT COUNT(*) AS n FROM " + " JOIN ".join(joins[:count]), schema=subset)
        check("F11: %d links in one statement %s" % (count, "translate" if count == 4 else "are R25"),
              result.ok if count == 4 else (refused(result, "R25") and "ORA-02020" in result.refusal.message),
              result.refusal or result.sql)

    # F12: N'..' on a database that is not Unicode: dropped when every character fits, else kept with W28
    for charset, text, kept in (("WE8MSWIN1252", "N'abc'", False), ("WE8MSWIN1252", "N'caf\u00e9'", False),
                                ("WE8MSWIN1252", "N'\u5143\u65e6'", True), ("WE8ISO8859P1", "N'\u20ac'", True),
                                (None, "N'abc'", False), (None, "N'caf\u00e9'", True), ("AL32UTF8", "N'\u5143'", False)):
        # a caller passes the character set ("unknown" when it cannot read it); nchar_keep is the user's
        result = tr("SELECT customer_id FROM customers WHERE code = %s" % text, charset=charset or "unknown")
        shown = {n.id for n in result.warnings}
        check("F12: %s on %s %s" % (text, charset or "an unknown character set", "keeps N with W28" if kept
                                           else "drops N"),
              result.ok and ((has_n_literal(result.sql) and "W28" in shown) if kept
                             else (not has_n_literal(result.sql) and "W28" not in shown)), result.refusal or result.sql)

    # CAST(0x.. AS <integer type>) is the integer that SQL Server reads
    for text, want in (("CAST(0x0100 AS int)", "256"), ("CAST(0x0102030405 AS INT)", "33752069"),
                       ("CAST(0xFFFF AS smallint)", "-1"), ("CONVERT(int, 0x10)", "16"), ("CAST(0x AS int)", "0")):
        for target in ("oracle", "postgres"):
            result = tr("SELECT %s AS i FROM customers" % text, target=target)
            check("%s is %s on %s" % (text, want, target), result.ok and re.search(
                r"SELECT %s AS" % re.escape(want), sql_of(result), re.I), result.refusal or result.sql)

    # a refusal gives the line and column of its token when they are known
    for text, rid, line in (("EXEC sp_who", "R04", 1), ("SELECT 1 AS a;\nEXEC sp_who", "R04", 2),
                            ("exec('select 1')", "R04", 1), ("BEGIN TRY\n SELECT 1\nEND TRY\nBEGIN CATCH\n SELECT 2\n"
                                                             "END CATCH", "R03", 1),
                            ("SELECT @x", "R49", 1), ("SELECT 1 AS a\nGO\nSELECT * FROM #tmp", "R05", 3),
                            ("SELECT 1 AS a FROM t\nSELECT 2 AS b FROM t", "R01", 2)):
        result = tr(text)
        check("%s gives %s at line %d with a column" % (text.split(chr(10))[-1][:24], rid, line),
              refused(result, rid) and result.refusal.line == line and result.refusal.col is not None,
              result.refusal or result.sql)


def value_checks(tsql, tr, schemas):
    """The V01 value forms: G1 (AVG of an integer value), G3 (a guard names its value once; a value of
    too many parts is refused early), G4 (NUMBER and numeric without precision are decimals), G5 (LEN, CHARINDEX,
    DATEDIFF, POWER) and the type of an expression over a V01 value (matrix F-a: @m / 100 with @m money)."""
    from tsql_translator import tsql_schema
    sql_of = lambda result: " ".join((result.sql or "").split())  # noqa: E731
    for target in TARGETS:
        upper = (lambda text: text.upper()) if target == "oracle" else (lambda text: text)
        # an AVG of an integer is truncated once, before the expression around it (AVG(qty) * 2 is 4 on SQL Server,
        # TRUNC(AVG(qty) * 2) would be 5): one TRUNC, of the AVG alone (X03 of P2 writes it; V01 G1 adds none)
        one_trunc = lambda sql: sql.upper().count("TRUNC(") == sql.upper().count("TRUNC(AVG(QTY))") >= 1  # noqa: E731
        for text, want in (
                ("DECLARE @i int = (SELECT AVG(qty) * 2 FROM order_lines WHERE order_id = 1007)", one_trunc),
                ("DECLARE @t tinyint = (SELECT AVG(qty) FROM order_lines WHERE order_id = 1012)", "BETWEEN 0 AND 255"),
                ("DECLARE @s varchar(20) = (SELECT AVG(qty) FROM order_lines WHERE order_id = 1007)", one_trunc),
                ("DECLARE @b bit = (SELECT AVG(qty) FROM order_lines WHERE order_id = 1007)", one_trunc),
                ("DECLARE @m money = (SELECT SUM(total_amount) FROM orders); DECLARE @n int = @m / 100", "ROUND(")):
            want = want[target] if isinstance(want, dict) else want
            last = re.findall(r"DECLARE (@\w+)", text)[-1]
            result = tr(text + "; SELECT %s AS x FROM orders WHERE order_id = 1001" % last, target=target)
            label = want if isinstance(want, str) else "one TRUNC, of the AVG"
            ok = want(sql_of(result)) if callable(want) else upper(want) in sql_of(result)
            check("%s .. gives %s on %s" % (text[:60], label, target), result.ok and ok,
                  result.refusal or result.sql)
        result = tr("DECLARE @d decimal(10,2) = (SELECT AVG(qty) FROM order_lines WHERE order_id = 1007); SELECT @d "
                    "AS d FROM orders WHERE order_id = 1001", target=target)
        check("AVG(int) into a decimal is truncated once (SQL Server gives 2 for the AVG of 3 and 2; X03 "
              "rule) on %s" % target, result.ok and one_trunc(sql_of(result)),
              result.refusal or result.sql)
        result = tr("DECLARE @d decimal(10,2) = (SELECT POWER(qty, 2) FROM order_lines WHERE order_id = 1006 AND "
                    "line_no = 3); SELECT @d AS d FROM orders WHERE order_id = 1001", target=target)
        # (one TRUNC of the POWER, never a TRUNC of a TRUNC; the Oracle range guard of X20 names it more than once)
        check("POWER(int) in a variable is truncated once on %s" % target,
              result.ok and "TRUNC(TRUNC(" not in sql_of(result).upper().replace(" ", "")
              and "TRUNC(POWER(QTY, 2))" in sql_of(result).upper(), result.refusal or result.sql)
        result = tr("DECLARE @t tinyint = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1006); SELECT @t AS t "
                    "FROM orders WHERE order_id = 1001", target=target)
        check("the tinyint guard names its source once on %s" % target,
              result.ok and sql_of(result).upper().count("SELECT MAX(QTY)") == 1 and "v01_x" in sql_of(result),
              result.refusal or result.sql)
        result = tr("DECLARE @s smallint = (SELECT TOP 1 qty_on_hand FROM products ORDER BY NEWID()); SELECT @s AS s "
                    "FROM orders WHERE order_id = 1001", target=target)
        check("a random value under the guard is still refused on %s" % target,
              not result.ok and result.refusal.id == "R25", result.refusal or result.sql)
        decls = ["DECLARE @a0 int = (SELECT MAX(qty) FROM order_lines);", "DECLARE @a1 int = @a0 + 1;"]
        decls += ["DECLARE @a%d int = @a%d + @a%d;" % (i, i - 1, i - 2) for i in range(2, 40)]
        started = time.perf_counter()
        result = tr(" ".join(decls) + " SELECT @a39 AS a FROM orders WHERE order_id = 1001", target=target)
        took = (time.perf_counter() - started) * 1000
        name = "a value over the size limit is R51 with its cause, in under 2 s, on %s" % target
        check(name, not result.ok and result.refusal.id == "R51"
              and "copies of the value of @a0" in result.refusal.message and time_limits.within(name, took, 2000),
              (result.refusal, took))
        for text, ok in (("DECLARE @d decimal(10,2) = (SELECT MAX(LEN(sku)) FROM products)", True),
                         ("DECLARE @m money = (SELECT CHARINDEX('-', sku) FROM products WHERE product_id = 5)", True),
                         ("DECLARE @d decimal(10,2) = (SELECT POWER(qty, 2) FROM order_lines WHERE order_id = 1006 AND "
                          "line_no = 3)", True),
                         ("DECLARE @d decimal(10,2) = (SELECT POWER(rating, 2) FROM products WHERE product_id = 6)",
                          False)):
            result = tr(text + "; SELECT @d AS d FROM orders WHERE order_id = 1001".replace(
                "@d", "@m" if "@m" in text else "@d"), target=target)
            check("%s .. %s on %s" % (text[:60], "translates" if ok else "is R25 (a float)", target),
                  result.ok if ok else (not result.ok and result.refusal.id == "R25"), result.refusal or result.sql)
    # a catalogue column without precision (Oracle NUMBER, PostgreSQL numeric) is an exact decimal; a binary
    # float column (BINARY_DOUBLE, double precision) keeps the float_round refusal
    ora = tsql_schema.build({"kind": "oracle", "home": "HOME", "account": "APP", "links": {}, "synonyms": [],
                             "objects": [{"db": "HOME", "owner": "APP", "name": "PARTS", "type": "TABLE", "keys": [],
                                          "columns": [{"name": "AMOUNT", "data_type": "NUMBER", "precision": None,
                                                       "scale": None, "length": None, "nullable": True},
                                                      {"name": "RATE", "data_type": "BINARY_DOUBLE", "precision": None,
                                                       "scale": None, "length": None, "nullable": True}]}]})
    pg = tsql_schema.build({"kind": "postgres", "database": "pg", "tables": [
        {"name": "sale_order_line", "kind": "table", "model": None, "keys": [],
         "columns": [{"name": "price_unit", "type": "numeric", "kind": None, "not_null": False, "default": None,
                      "field": None},
                     {"name": "rate", "type": "double precision", "kind": None, "not_null": False, "default": None,
                      "field": None}]}]})
    for target, schema, table, exact, binary in (("oracle", ora, "APP.PARTS", "AMOUNT", "RATE"),
                                                 ("postgres", pg, "sale_order_line", "price_unit", "rate")):
        for column, ok in ((exact, True), (binary, False)):
            for declared in ("decimal(18,2)", "money"):
                result = tr("DECLARE @v %s = (SELECT SUM(%s) FROM %s); SELECT @v AS v" % (declared, column, table),
                            target=target, schema=schema)
                check("%s into %s from a %s column %s on %s" % (
                    "SUM", declared, column, "translates" if ok else "is R25 (float_round)", target),
                      result.ok if ok else (not result.ok and "float" in result.refusal.message),
                      result.refusal or result.sql)


VALUE_FORM_UNITS.append(value_checks)


def decision_table_checks(tsql, tr, schemas):
    """The V01 and L06 decision tables. Each check failed
    before its fix; the engine proof of every table row is the generated matrix (tools/tsql_matrix_cases.py, ids
    matrix_*), with a SQL Server 2022 reference."""

    def sql_of(result):
        return " ".join((result.sql or "").split())

    def refused(result, rid):
        return not result.ok and result.refusal.id == rid

    both = ("oracle", "postgres")
    # NEW-1: an explicit NULL (and a variable without a value) is a NULL of the target type (CAST(NULL AS ..), on
    # Oracle TO_BINARY_DOUBLE(NULL) for float), never TRUNC(NULL) or SUBSTR(NULL). The check asks for the type family
    # and not for its spelling: Oracle writes int as NUMBER(10), tinyint as NUMBER(5) and VARCHAR2(n CHAR), and the
    # date rules of rule group T3 may wrap the typed NULL (CAST(CAST(NULL AS DATE) AS TIMESTAMP(7)))
    for target in both:
        for text, want in (
                ("DECLARE @n int = NULL; SELECT order_id FROM orders WHERE (@n IS NULL OR customer_id = @n)",
                 r"CAST\(NULL AS (INT|NUMBER\(10\))\) IS NULL"),
                ("DECLARE @n int; SET @n = NULL; SELECT order_id FROM orders WHERE (@n IS NULL OR customer_id = @n)",
                 r"CAST\(NULL AS (INT|NUMBER\(10\))\) IS NULL"),
                ("DECLARE @d date = NULL; SELECT order_id FROM orders WHERE due_date >= @d",
                 r"CAST\(NULL AS (DATE|TIMESTAMP)\)"),
                ("DECLARE @t tinyint = NULL; SELECT @t AS t FROM orders", r"CAST\(NULL AS (SMALLINT|NUMBER\(5\))\)"),
                ("DECLARE @m money; SELECT @m AS m FROM orders", r"CAST\(NULL AS (NUMBER|DECIMAL)\(19, 4\)\)"),
                ("DECLARE @b bit = NULL; SELECT @b AS b FROM orders", r"CAST\(NULL AS (INT|NUMBER\(10\))\)"),
                ("DECLARE @f float; SELECT @f AS f FROM orders",
                 r"CAST\(NULL AS DOUBLE PRECISION\)|TO_BINARY_DOUBLE\(NULL\)"),
                ("DECLARE @d datetime = NULL; SELECT @d AS d FROM orders", r"CAST\(NULL AS (DATE|TIMESTAMP)\)"),
                ("DECLARE @s varchar(max); SELECT order_id FROM orders WHERE status = @s",
                 r"CAST\(NULL AS (VARCHAR2\(4000( CHAR)?\)|TEXT)\)"),
                ("DECLARE @f varchar(10) = NULL; SELECT order_id FROM orders WHERE (@f IS NULL OR @f = '' OR "
                 "status = @f)", r"CAST\(NULL AS VARCHAR2?\(10( CHAR)?\)\) IS NULL OR .*CAST\(NULL AS VARCHAR")):
            result = tr(text, target=target)
            check("NEW-1: %s gives %s on %s" % (text.split(";")[0], want, target),
                  result.ok and re.search(want, sql_of(result), re.I) and "TRUNC(NULL" not in sql_of(result).upper()
                  and "SUBSTR(NULL" not in sql_of(result).upper(), result.refusal or result.sql)
    # NEW-3 / B1: decimal, money and bit from a query; smalldatetime, time and a datetime2 value into datetime refused
    for target in both:
        num = "NUMBER" if target == "oracle" else "DECIMAL"
        for text, want in (
                ("DECLARE @m decimal(5,1) = (SELECT MIN(order_id) * 2.25 FROM orders); SELECT order_id FROM orders "
                 "WHERE order_id * 1.15 > @m", "AS %s(5, 1))" % num),
                ("DECLARE @m decimal(5,1); SELECT @m = MIN(order_id) * 2.25 FROM orders; SELECT @m AS m FROM orders",
                 "AS %s(5, 1))" % num),
                ("DECLARE @m money = (SELECT MIN(total_amount) / 3.0 FROM orders); SELECT @m AS m FROM orders",
                 "AS %s(19, 4))" % num),
                ("DECLARE @b bit = (SELECT COUNT(*) FROM orders WHERE status = 'X'); SELECT order_id FROM orders "
                 "WHERE @b = 1", "<> 0 THEN 1 WHEN"),
                ("DECLARE @i int = (SELECT MAX(total_amount) FROM orders); SELECT @i AS i FROM orders",
                 "CAST(ROUND(")):
            result = tr(text, target=target)
            check("NEW-3: %s gives %s on %s" % (text.split(";")[0], want, target),
                  result.ok and want.lower() in sql_of(result).lower() and "MONEY" not in sql_of(result),
                  result.refusal or result.sql)
        for text in ("DECLARE @s smalldatetime = (SELECT MAX(order_date) FROM orders); SELECT @s AS s FROM orders",
                     "DECLARE @t time = (SELECT MAX(order_date) FROM orders); SELECT @t AS t FROM orders",
                     "DECLARE @d datetime = (SELECT MAX(ordered_at) FROM orders); SELECT @d AS d FROM orders",
                     "DECLARE @d date = (SELECT MAX(status) FROM orders); SELECT @d AS d FROM orders",
                     "DECLARE @s varchar(2) = 3.5; SELECT @s AS s FROM orders",
                     "DECLARE @s varchar(2) = 123; SELECT @s AS s FROM orders",
                     "DECLARE @d decimal(3,1) = 123.4; SELECT @d AS d FROM orders",
                     "DECLARE @d decimal(5,1) = ''; SELECT @d AS d FROM orders",
                     "DECLARE @g uniqueidentifier = NEWID(); SELECT @g AS g FROM orders"):
            result = tr(text, target=target)
            check("V01: %s is R25 on %s" % (text.split(";")[0], target),
                  refused(result, "R25") and result.refusal.line is not None, result.refusal or result.sql)
    # F1 / NEW-4: (n)varchar(max) from a query keeps the value (no CAST AS VARCHAR(MAX), no CAST of the query); the
    # query itself is the text rules'
    for target in both:
        for text in ("DECLARE @s varchar(max) = (SELECT MAX(status) FROM orders); SELECT order_id FROM orders WHERE "
                     "status = @s",
                     "DECLARE @s nvarchar(max); SELECT @s = MAX(status) FROM orders; SELECT order_id FROM orders WHERE "
                     "status = @s"):
            result = tr(text, target=target)
            check("%s keeps the value on %s" % (text.split(";")[0], target),
                  result.ok and "MAX)" not in sql_of(result).upper() and "CAST(( SELECT" not in sql_of(result).upper()
                  and "( SELECT " in sql_of(result).upper(), result.refusal or result.sql)
    # an integer query into varchar(n) is a conversion to text, not SUBSTR (PostgreSQL has no substr(bigint, ..));
    # Oracle writes TO_CHAR
    for target in both:
        result = tr("DECLARE @s varchar(20) = (SELECT COUNT(*) FROM orders); SELECT @s AS s FROM orders",
                    target=target)
        check("varchar(20) from COUNT(*) is a CAST or TO_CHAR on %s" % target,
              result.ok and "SUBSTR" not in sql_of(result).upper()
              and re.search(r"(CAST|TO_CHAR)\(\( SELECT COUNT\(\*\)", sql_of(result), re.I),
              result.refusal or result.sql)
    # NEW-5: money -> int rounds (SQL Server 2022: CAST($2.5 AS int) = 3); a money variable keeps its family
    for target in both:
        result = tr("DECLARE @m money = 2.5; DECLARE @i int = @m; SELECT @i AS i FROM orders", target=target)
        check("NEW-5: a money variable 2.5 into an int is 3 on %s" % target,
              result.ok and "SELECT 3 AS" in sql_of(result), result.refusal or result.sql)
        result = tr("DECLARE @i int = $2.5; DECLARE @j int = -$15.5; SELECT @i AS i, @j AS j FROM orders",
                    target=target)
        check("NEW-5: $2.5 and -$15.5 into an int are 3 and -16 on %s (SQL Server 2022)" % target,
              result.ok and "SELECT 3 AS" in sql_of(result) and "-16 AS" in sql_of(result), result.refusal or result.sql)
    # float is double precision: an integer value does not divide as an integer on PostgreSQL
    result = tr("DECLARE @f float = 7; SELECT @f / 2 AS h FROM orders", target="postgres")
    check("V01: a float variable 7 is CAST(7 AS DOUBLE PRECISION) on PostgreSQL",
          result.ok and "CAST(7 AS DOUBLE PRECISION)" in sql_of(result), result.refusal or result.sql)
    # a datetime2 value into datetime rounds with all its digits (.00167 s is one 1/300 s tick: .003)
    result = tr("DECLARE @e datetime2 = '2024-01-31 10:00:00.0016700'; DECLARE @d datetime = @e; "
                "SELECT @d AS d FROM orders")
    check("V01: a datetime2 variable into datetime rounds to .003", result.ok
          and "TIMESTAMP '2024-01-31 10:00:00.003'" in sql_of(result), result.refusal or result.sql)
    # NEW-2: a simple CASE on a typed column with WHEN '' reads '' as the type's value (0, 1900-01-01) on Oracle too
    for target in both:
        for text, want in (("SELECT order_id, CASE customer_id WHEN '' THEN 'z' ELSE 'o' END AS x FROM orders",
                            "WHEN 0 THEN"),
                           ("SELECT order_id, CASE due_date WHEN '' THEN 'z' ELSE 'o' END AS x FROM orders",
                            "WHEN DATE '1900-01-01' THEN")):
            result = tr(text, target=target)
            check("NEW-2: %s gives %s on %s" % (text[:48], want, target),
                  result.ok and want in sql_of(result), result.refusal or result.sql)
    # the optional-filter variants with @f = '' fold as SQL Server reads them ('' IS NULL is FALSE, LEN('') is 0,
    # LTRIM(RTRIM('')) = '' is TRUE)
    for target in both:
        for cond, want in (("@f IS NULL", "( 1 = 0 OR"), ("LEN(@f) = 0", "( 0 = 0 OR"),
                           ("LTRIM(RTRIM(@f)) = ''", "( 1 = 1 OR"), ("@f IS NOT NULL", "( NOT 1 = 0 OR")):
            result = tr("DECLARE @f varchar(10) = ''; SELECT order_id FROM orders WHERE (%s OR status = @f)" % cond,
                        target=target)
            check("(%s OR status = @f) with @f = '' gives %s on %s" % (cond, want, target),
                  result.ok and want in sql_of(result), result.refusal or result.sql)
    # ISNULL(x, '') NOT IN ('', 'A') is exact (no W01 from the copied ISNULL)
    result = tr("SELECT order_id FROM orders WHERE ISNULL(status, '') NOT IN ('', 'A')")
    check("ISNULL(status, '') NOT IN ('', 'A') shows no W01 on Oracle",
          result.ok and "W01" not in {n.id for n in result.warnings}, result.refusal or result.sql)
    # the ordering forms on PostgreSQL use the C collation (control characters sort below the blank)
    for text in ("SELECT order_id FROM orders WHERE status > ''", "SELECT order_id FROM orders WHERE '' <= status",
                 "SELECT order_id FROM orders WHERE status BETWEEN '' AND 'M'"):
        result = tr(text, target="postgres")
        check("%s is the C-collation ordering form on PostgreSQL" % text[34:],
              result.ok and 'COLLATE "C"' in sql_of(result) and "RPAD(' ', LENGTH(status))" in sql_of(result),
              result.refusal or result.sql)
    # the L06 table: every (class, shape) has a cell for both targets; l06_decide refuses a combination that is not
    # a row (fail closed)
    from tsql_translator import tsql_literals
    classes = {cls for cls, _ in tsql_literals.L06_TABLE}
    missing = [(c, s) for c in classes for s in tsql_literals.L06_SHAPES if (c, s) not in tsql_literals.L06_TABLE]
    check("L06 table: %d classes x %d shapes, every cell for both targets" % (len(classes),
                                                                                    len(tsql_literals.L06_SHAPES)),
          not missing and all(set(cell) == {"oracle", "postgres"} for cell in tsql_literals.L06_TABLE.values()),
          missing)
    saved = dict(tsql_literals.L06_TABLE)
    try:
        del tsql_literals.L06_TABLE[("column", "case")]
        result = tr("SELECT order_id, CASE status WHEN '' THEN 'z' ELSE 'o' END AS x FROM orders")
        check("L06 table: a combination that is not a row is refused (R25)", refused(result, "R25"),
              result.refusal or result.sql)
    finally:
        tsql_literals.L06_TABLE.clear()
        tsql_literals.L06_TABLE.update(saved)
    # over a link, a text of U+00A0-U+00FF drops its N (WE8MSWIN1252 and WE8ISO8859P1 store it); when one N'..'
    # of a CASE, COALESCE or UNION keeps its N, every N'..' of that group keeps it (no ORA-12704 between them)
    subset = schemas[("oracle_subset", "schemas", "oracle")]
    for text, want in (("SELECT COALESCE(a.STATEMENT_ID, N'caf\u00e9') AS k FROM LEMIM2.ZUTA.TOAD_PLAN_TABLE a",
                        "'caf\u00e9'"),
                       ("SELECT CASE WHEN a.STATEMENT_ID IS NULL THEN N'\u20acuro' ELSE N'-' END AS k FROM "
                        "LEMIM2.ZUTA.TOAD_PLAN_TABLE a", "ELSE N'-'")):
        result = tr(text, schema=subset, charset="WE8MSWIN1252")
        check("%s gives %s" % (text[:60], want), result.ok and want in sql_of(result)
              and (" N'caf" not in sql_of(result)), result.refusal or result.sql)
    # NEW-7 and W28: the texts say what happens (ANSI_WARNINGS OFF gives NULL on SQL Server; the statement text goes
    # in the database character set)
    from tsql_translator import tsql_base as base
    check("NEW-7: the W29 text names the ANSI_WARNINGS OFF difference", "ANSI_WARNINGS OFF" in
          base.WARNINGS["W29"] and "change no result" not in base.WARNINGS["W29"], base.WARNINGS["W29"])
    check("W28: the W28 text does not claim that the text stays Unicode", "stays Unicode" not in
          base.WARNINGS["W28"] and "database character set" in base.WARNINGS["W28"], base.WARNINGS["W28"])
    # the table: every cell is an action or a refusal, every class has a NULL row, and _v01_decide refuses a
    # combination that is not a row (fail closed)
    from tsql_translator import tsql_base
    cells = [(cls, key, cell) for cls, row in tsql.V01_TABLE.items() for key, cell in row.items()]
    check("V01 table: %d cells, each an action or a refusal" % len(cells),
          all(isinstance(cell, str) or (isinstance(cell, tuple) and cell[1] in tsql.V01_REASONS)
              for _, _, cell in cells))
    check("V01 table: every class has a NULL row", all(("null", "null") in row for row in
                                                             tsql.V01_TABLE.values()))
    rc = tsql_base.RuleContext("oracle", "read", tsql.Options(), None, frozenset())
    try:
        tsql._v01_decide(tsql.build_type("int"), "value", "no-such-family", rc)
        check("V01 table: a combination that is not a row is refused", False, "no refusal")
    except tsql_base.RefuseError as exc:
        check("V01 table: a combination that is not a row is refused", exc.id == "R25", exc.message)


def chain_checks(tsql, tr, schemas):
    """Each check failed before its fix; the engine proof
    is the generated matrix (tools/tsql_matrix_cases.py: the chain and typed-constant dimensions, ids matrix_*), with a
    SQL Server 2022 reference."""

    def sql_of(result):
        return " ".join((result.sql or "").split())

    def refused(result, rid):
        return not result.ok and result.refusal.id == rid

    both = ("oracle", "postgres")
    # a variable that uses an earlier variable from a query: the internal V01 marker never reaches
    # the SQL (the deepest pending value is decided first, so the guard and the bit CASE copy a decided value)
    for target in both:
        for text in (
                "DECLARE @min int = (SELECT MIN(qty_on_hand) FROM products); DECLARE @total int = (SELECT "
                "SUM(qty_on_hand) FROM products WHERE qty_on_hand > @min); SELECT @total AS t",
                "DECLARE @min int = (SELECT MIN(qty_on_hand) FROM products); DECLARE @has bit = CASE WHEN EXISTS "
                "(SELECT 1 FROM products WHERE qty_on_hand > @min) THEN 1 ELSE 0 END; SELECT @has AS h",
                "DECLARE @a decimal(10,2) = (SELECT AVG(unit_price) FROM products); DECLARE @t tinyint = @a; "
                "DECLARE @s smallint = @t; SELECT @s AS s",
                "DECLARE @avg decimal(10,2) = (SELECT AVG(unit_price) FROM products); DECLARE @b bit = @avg; "
                "SELECT @b AS b",
                "DECLARE @a int = (SELECT MIN(qty_on_hand) FROM products); DECLARE @b tinyint = (SELECT COUNT(*) "
                "FROM products WHERE qty_on_hand > @a); DECLARE @c bit = @b; SELECT @c AS c"):
            result = tr(text, target=target)
            check("%s .. gives no V01 marker on %s" % (text[:60], target),
                  result.ok and "V01(" not in sql_of(result).upper(), result.refusal or result.sql)
    # a NULL or number constant of a known type that is not text reads '' as that type's value (an
    # integer, money or float 0, a date 1900-01-01; decimal is Msg 8114), as SQL Server converts it. A want that
    # starts with ^ is a pattern: the spelling of the typed NULL is not the point (Oracle NUMBER(10); the date rules
    # of rule group T3 write TRUNC(CAST(NULL AS DATE)), PostgreSQL CAST(CAST(NULL AS TIMESTAMP) AS DATE))
    for target in both:
        for text, want in (
                ("DECLARE @n int = 0; SELECT product_id FROM products WHERE NULLIF(@n, '') IS NULL",
                 "NULLIF(0, 0) IS NULL"),
                ("DECLARE @n int = 0; SELECT product_id FROM products WHERE qty_on_hand = ISNULL(NULLIF(@n, ''), "
                 "qty_on_hand)", "COALESCE(NULLIF(0, 0)"),
                ("DECLARE @n int; SELECT product_id FROM products WHERE (ISNULL(@n, '') = '' OR qty_on_hand = @n)",
                 r"^COALESCE\(CAST\(NULL AS (INT|NUMBER\(10\))\), 0\) = 0"),
                ("SELECT ISNULL(5, '') AS a FROM products", "COALESCE(5, 0)"),
                ("SELECT ISNULL(CAST(NULL AS date), '') AS a FROM products",
                 r"^COALESCE\((TRUNC\(|CAST\()*CAST\(NULL AS (DATE|TIMESTAMP)\)[^,]*, DATE '1900-01-01'\)"),
                ("DECLARE @d date; SELECT CASE @d WHEN '' THEN 1 ELSE 0 END AS c FROM products",
                 "WHEN DATE '1900-01-01' THEN"),
                ("SELECT product_id FROM products WHERE CAST(NULL AS int) IN ('', 1)", "IN (0, 1)"),
                ("SELECT product_id FROM products WHERE CAST(NULL AS int) BETWEEN '' AND 1", "BETWEEN 0 AND 1"),
                ("DECLARE @m money = 0; SELECT customer_id FROM customers WHERE NULLIF(@m, '') IS NULL",
                 "NULLIF(0.0000, 0.0000) IS NULL"),
                ("SELECT customer_id FROM customers WHERE credit_limit = ''", "CREDIT_LIMIT = 0"),
                ("SELECT product_id FROM products WHERE 2.5E0 = ''",
                 {"oracle": "2.5E0D = TO_BINARY_DOUBLE(0)",
                  "postgres": "CAST(2.5E0 AS DOUBLE PRECISION) = CAST(0 AS DOUBLE PRECISION)"})):
            want = want[target] if isinstance(want, dict) else want
            result = tr(text, target=target)
            found = re.search(want[1:], sql_of(result), re.I) if want.startswith("^") \
                else want.lower() in sql_of(result).lower()
            check("%s .. gives %s on %s" % (text[:60], want.lstrip("^"), target),
                  result.ok and found and "''" not in sql_of(result), result.refusal or result.sql)
        for text in ("SELECT product_id FROM products WHERE 2.5 = ''",
                     "DECLARE @d decimal(5,1) = 1.5; SELECT product_id FROM products WHERE @d = ''",
                     "SELECT product_id FROM products WHERE 3000000000 = ''"):
            result = tr(text, target=target)
            check("%s .. is R25 (Msg 8114) on %s" % (text[:60], target),
                  refused(result, "R25") and "8114" in result.refusal.message, result.refusal or result.sql)
    # D10: money compared with '' is not refused with the decimal text (SQL Server reads '' as money 0); a bit is 0
    # on Oracle, and refused on PostgreSQL with a true text (bit is boolean there)
    result = tr("DECLARE @b bit = 0; SELECT customer_id FROM customers WHERE @b = ''")
    check("D10: a bit 0 against '' is 0 = 0 on Oracle", result.ok and "0 = 0" in sql_of(result),
          result.refusal or result.sql)
    # a bit variable is an INTEGER on PostgreSQL (0 = 0)
    # converts the '' of a bit column comparison to the bit FALSE, as SQL Server converts it to 0
    result = tr("SELECT customer_id FROM customers WHERE is_active = ''", target="postgres")
    check("D10: a bit column against '' is the bit FALSE on PostgreSQL",
          result.ok and "is_active = FALSE" in sql_of(result), result.refusal or result.sql)
    # ISNULL(x, '') = '' has the type of x, also when x is a NULL or a
    # constant (the annotated type of COALESCE(CAST(NULL AS DECIMAL(19, 4)), ..) is decimal, x is money)
    for target in both:
        for text, want in (
                ("DECLARE @t date = '2024-02-29'; SELECT order_id FROM orders WHERE ISNULL(@t, '') = ''",
                 "DATE '1900-01-01') = DATE '1900-01-01'"),
                ("DECLARE @m money; SELECT order_id FROM orders WHERE ISNULL(@m, '') = ''", "), 0.0000) = 0.0000")):
            result = tr(text, target=target)
            check("%s .. gives %s on %s" % (text[:50], want, target),
                  result.ok and want in sql_of(result), result.refusal or result.sql)
    # a char(n) value copied into varchar keeps its blanks on PostgreSQL (bpchar
    # loses them when it becomes text)
    result = tr("DECLARE @d char(6) = (SELECT MAX(status) FROM orders); DECLARE @e varchar(20) = @d; "
                "SELECT @e AS e FROM orders", target="postgres")
    check("a char(6) value into varchar(20) is RPAD(x, 6) on PostgreSQL",
          result.ok and re.search(r"SUBSTR\(\s*RPAD\(.*, 6\s*\), 1, 20\s*\)", sql_of(result)),
          result.refusal or result.sql)
    # the recorded matrix equals the matrix that the tables generate (ids, T-SQL, expectations), and every
    # KNOWN matrix case pins its rows
    import importlib.util
    spec = importlib.util.spec_from_file_location("tsql_matrix_cases", TOOL_DIR / "tools" / "tsql_matrix_cases.py")
    matrix = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(matrix)
    from tsql_translator import tsql_literals
    generated = matrix.all_cases(tsql, tsql_literals)
    with open(TOOL_DIR / "tools" / "tsql_finish_cases.json", encoding="utf-8") as handle:
        recorded = {c["id"]: c for c in json.load(handle)["cases"] if c["id"].startswith(matrix.MATRIX_PREFIXES)}
    drift = []
    for case in generated:
        old = recorded.get(case["id"])
        if old is not None:
            case["mssql_result"] = old.get("mssql_result") or case.get("mssql_result")
            matrix._pin_empty_as_null(case)
        if old is None or (old["tsql"], old["expect"]) != (case["tsql"], case["expect"]):
            drift.append(case["id"])
    drift += sorted(set(recorded) - {c["id"] for c in generated})
    check("the recorded matrix (%d cases) equals the generated one (chains %d, typed constants %d)" % (
        len(recorded), sum(1 for c in generated if c["id"].startswith("matrix_v01_chain_")),
        sum(1 for c in generated if c["id"].startswith("matrix_l06_typed_"))), not drift, drift[:10])
    check("every matrix case has a SQL Server reference",
          all(c.get("mssql_result") is not None for c in recorded.values()),
          [i for i, c in recorded.items() if c.get("mssql_result") is None][:10])
    unpinned = [i for i, c in recorded.items() for t in both
                if c["expect"][t].get("known") and "known_rows" not in c["expect"][t]]
    check("every KNOWN matrix case pins its rows", not unpinned, unpinned)
    # a float constant converts from its binary value (SQL Server 2022: 2.675E0 -> 2.67, 2.345E0 -> 2.35 as
    # decimal(5,2); 2.67455E0 -> 2.6745 as money; 2.9999999999999999E0 -> 3 as int); a float value into decimal or
    # money is refused (the targets round a 15- or 17-digit form); a decimal literal, AVG of a decimal and a
    # division by a decimal literal are not float (P7 types them DOUBLE)
    for target in both:
        result = tr("DECLARE @a decimal(5,2) = 2.675E0; DECLARE @b decimal(5,2) = 2.345E0; DECLARE @c money = "
                    "2.67455E0; DECLARE @d int = 2.9999999999999999E0; SELECT @a AS a, @b AS b, @c AS c, @d AS d "
                    "FROM orders", target=target)
        check("float constants convert from their binary value on %s" % target,
              result.ok and "2.67 AS" in sql_of(result) and "2.35 AS" in sql_of(result)
              and "2.6745 AS" in sql_of(result) and " 3 AS" in sql_of(result), result.refusal or result.sql)
        result = tr("DECLARE @d decimal(5,2) = (SELECT rating FROM products WHERE product_id = 5); SELECT @d AS d "
                    "FROM orders", target=target)
        check("a float value into decimal is R25 on %s" % target,
              refused(result, "R25") and "binary value of a float" in result.refusal.message,
              result.refusal or result.sql)
        for text in ("DECLARE @a decimal(10,2) = (SELECT AVG(unit_price) FROM products); SELECT @a AS a FROM orders",
                     "DECLARE @m money = (SELECT MIN(total_amount) / 3.0 FROM orders); SELECT @m AS m FROM orders"):
            result = tr(text, target=target)
            check("%s .. is not a float value on %s" % (text[:45], target), result.ok,
                  result.refusal or result.sql)
        result = tr("DECLARE @i int = (SELECT AVG(total_amount) FROM orders); SELECT @i AS i FROM orders",
                    target=target)
        # (on Oracle the int range guard names the value once, in an inline view: ROUND(v01_g1.v01_x, 0);
        # rule group T2 truncates the AVG of money to its scale: TRUNC(AVG(TOTAL_AMOUNT), 4))
        check("AVG of money into int rounds (money) on %s" % target,
              result.ok and re.search(r"ROUND\(\( SELECT (TRUNC\()?AVG\(|ROUND\(V01_G\d+\.V01_X, 0\)",
                                      sql_of(result).upper())
              and sql_of(result).upper().count("AVG(TOTAL_AMOUNT") == 1, result.refusal or result.sql)
        # money and smallmoney values get the range guard (NUMBER(19, 4) holds values above the money limit)
        result = tr("DECLARE @m smallmoney = (SELECT unit_price * 0.24 FROM products WHERE product_id = 9); "
                    "SELECT @m AS m FROM orders", target=target)
        check("a smallmoney value gets the range guard on %s" % target,
              result.ok and "BETWEEN -214748.36484999999999999999999999999999 AND 214748.36474999999999999999999999999999"
              in sql_of(result), result.refusal or result.sql)
        result = tr("DECLARE @m money = -922337203685477.5808; SELECT @m AS m FROM orders", target=target)
        check("the money minimum -922337203685477.5808 is a value on %s" % target,
              result.ok and "-922337203685477.5808" in sql_of(result), result.refusal or result.sql)
    # int and bigint from a decimal value get the range guard on Oracle (INT is NUMBER(38) there)
    result = tr("DECLARE @i int = (SELECT unit_price * 10000 FROM products WHERE product_id = 9); SELECT @i AS i "
                "FROM orders")
    check("an int from a decimal value gets the range guard on Oracle",
          result.ok and "BETWEEN -2147483648 AND 2147483647" in sql_of(result), result.refusal or result.sql)
    result = tr("DECLARE @b bigint = (SELECT unit_price * 100000000000 FROM products WHERE product_id = 9); SELECT @b AS "
                "b FROM orders")
    check("a bigint from a decimal value whose range can leave bigint gets the range guard on Oracle (a "
          "decimal(12,2) column cannot leave it and gets none: K8)",
          result.ok and "BETWEEN -9223372036854775808 AND 9223372036854775807" in sql_of(result),
          result.refusal or result.sql)
    # a bit from a text as SQL Server reads it ('1', ' 0 ', '-1', '' and 'true ' are values; '1.5' is Msg 245)
    for target in both:
        result = tr("DECLARE @a bit = '1'; DECLARE @b bit = ' 0 '; DECLARE @c bit = '-1'; DECLARE @d bit = ''; "
                    "DECLARE @e bit = 'true '; SELECT @a AS a, @b AS b, @c AS c, @d AS d, @e AS e FROM orders",
                    target=target)
        check("bit from '1', ' 0 ', '-1', '' and 'true ' is 1, 0, 1, 0, 1 on %s" % target,
              result.ok and "SELECT 1 AS a, 0 AS b, 1 AS c, 0 AS d, 1 AS e" in sql_of(result).replace('"', ""),
              result.refusal or result.sql)
        result = tr("DECLARE @a bit = '1.5'; SELECT @a AS a FROM orders", target=target)
        check("bit from '1.5' is R25 with Msg 245 on %s" % target,
              refused(result, "R25") and "Msg 245" in result.refusal.message, result.refusal or result.sql)
    # an N'..' value of an nvarchar or nchar variable stays N'..', so L04 decides it as it decides the literal:
    # W28 and the N kept for a character that the character set (or a link) cannot store, nchar_keep, the NCHAR
    # partner rule; a varchar variable holds varchar text (no N)
    subset = schemas[("oracle_subset", "schemas", "oracle")]
    # (the value is pinned with its N or without it
    # and may write the constant in upper case)
    for text, schema, options, want, warned in (
            ("DECLARE @n nvarchar(20) = N'\u20ac'; SELECT CUSTOMER_NAME FROM LEMIM2.VOGU.DA_RAZESENUSU WHERE "
             "CUSTOMER_NAME = @n", subset, {"charset": "WE8MSWIN1252"}, "N'\u20ac'", True),
            ("DECLARE @n nvarchar(20) = N'\u9648\u5927\u6587'; SELECT customer_id FROM customers WHERE name = @n", None,
             {"charset": "WE8MSWIN1252"}, "N'\u9648\u5927\u6587'", True),
            ("DECLARE @n nvarchar(10) = N'x'; SELECT customer_id FROM customers WHERE name = @n", None,
             {"nchar_keep": True}, "N'x'", False),
            ("DECLARE @n nvarchar(10) = N'x'; SELECT id, COALESCE(n, @n) AS t FROM blank_vals",
             schemas[("fixture", "query", "oracle")], {}, "COALESCE(N, N'x')", False),
            ("DECLARE @n varchar(10) = N'x'; SELECT customer_id FROM customers WHERE name = @n", None, {}, "'x'",
             False)):
        result = tr(text, schema=schema, **options)
        kept = want.startswith(("N'", "COALESCE"))
        found = re.search(r"(?<![A-Za-z0-9_$#'])" + re.escape(want), sql_of(result), re.I)
        check("%s .. gives %s on oracle%s" % (text[:50], want, " with W28" if warned else ""),
              result.ok and found and has_n_literal(result.sql) == kept
              and (("W28" in {n.id for n in result.warnings}) == warned), result.refusal or result.sql)
    result = tr("DECLARE @n nvarchar(10) = N'x'; SELECT id, COALESCE(n, @n) AS t FROM blank_vals", target="postgres",
                schema=schemas[("fixture", "query", "postgres")])
    check("the N goes on PostgreSQL", result.ok and "COALESCE(n, 'x')" in sql_of(result),
          result.refusal or result.sql)
    # a random value (RAND, NEWID, ORDER BY NEWID()) is translated only as a scalar subquery that the statement
    # uses once and that its form does not copy (both targets run such a subquery once per statement, a bare function
    # at each use and row); the range guard never runs a random subquery three times
    for target in both:
        for text in ("DECLARE @r float = RAND(); SELECT @r AS a, @r AS b FROM orders",
                     "DECLARE @r float = RAND(); SELECT order_id, @r AS a FROM orders",
                     "DECLARE @a int = (SELECT TOP 1 product_id FROM products ORDER BY NEWID()); SELECT @a AS a, "
                     "@a AS b FROM orders",
                     "DECLARE @s smallint = (SELECT TOP 1 qty_on_hand FROM products ORDER BY NEWID()); SELECT @s AS s "
                     "FROM orders",
                     "DECLARE @a int = (SELECT TOP 1 product_id FROM products ORDER BY NEWID()); DECLARE @b int = @a; "
                     "SELECT @b AS a, @b AS b FROM orders"):
            result = tr(text, target=target)
            check("%s .. is R25 on %s" % (text[:60], target),
                  refused(result, "R25") and "random" in result.refusal.message, result.refusal or result.sql)
        result = tr("DECLARE @a int = (SELECT TOP 1 product_id FROM products ORDER BY NEWID()); SELECT COUNT(*) AS n "
                    "FROM products WHERE product_id = @a", target=target)
        check("a random subquery used once keeps one scalar subquery on %s" % target,
              result.ok and sql_of(result).upper().count("SELECT PRODUCT_ID FROM PRODUCTS ORDER BY") == 1,
              result.refusal or result.sql)
        result = tr("DECLARE @d date = '2024-02-29'; SELECT @d AS a, @d AS b FROM orders", target=target)
        check("a constant used twice is not refused on %s" % target, result.ok,
              result.refusal or result.sql)


CHAIN_MAX_BYTES = 24 * 1024
CHAIN_LINK_BYTES = 1500
CHAIN_MAX_MS = 100.0


def value_form_checks(tsql, tr, schemas):
    """The V01 value forms G1 to G9. The engine proof is the generated matrix (tools/tsql_matrix_cases.py), with a
    SQL Server 2022 reference."""
    sys.path.insert(0, str(TOOL_DIR / "tools"))
    import tsql_matrix_cases as matrix
    schema = {t: schemas[("fixture", "query", t)] for t in TARGETS}

    # a chain of 2 to 8 guarded links stays under a fixed size and translates in under
    # 100 ms (the median of 3 runs); a chain whose links read one variable each grows by at most a fixed size per link.
    # Each run starts after a garbage collection: a full collection of the heap of this check (every corpus result)
    # inside a timed run adds about 45 ms that is not translation time (measured: 75, 119, 77 ms
    # without, 76, 75, 75 ms with it, on the same commit)
    for kind in matrix.CHAIN_KINDS:
        for target in TARGETS:
            sizes, problems = [], []
            for links in range(2, 9):
                text = matrix.chain_texts(kind, links)
                times = []
                for _ in range(3):
                    gc.collect()
                    started = time.perf_counter()
                    result = tr(text, target=target, schema=schema[target])
                    times.append((time.perf_counter() - started) * 1000)
                ms = sorted(times)[1]
                size = len((result.sql or "").encode("utf-8"))
                sizes.append(size)
                if not result.ok:
                    problems.append("%d links: refused %s" % (links, result.refusal.id))
                elif size > CHAIN_MAX_BYTES or not time_limits.within(
                        "a %s chain of %d links on %s" % (kind, links, target), ms, CHAIN_MAX_MS):
                    problems.append("%d links: %d bytes, %.1f ms" % (links, size, ms))
                if result.ok:
                    # the planner keeps each inline view of a guard only with its fence (a merged view puts the source
                    # in each place again: a PostgreSQL chain of 8 links planned for more than 30 s)
                    flat = " ".join(result.sql.split())
                    views = len(re.findall(r"\) (?:AS )?v01_g\d+\b", flat))
                    fences = flat.count("ROWNUM = 1") if target == "oracle" else flat.count("OFFSET 0")
                    if fences < views:
                        problems.append("%d links: %d inline views, %d fences" % (links, views, fences))
            growth = [b - a for a, b in zip(sizes, sizes[1:])]
            if kind != "money_calc" and growth and max(growth) > CHAIN_LINK_BYTES:
                problems.append("growth per link %s bytes" % growth)
            check("a %s chain of 2 to 8 links stays under %d bytes and %d ms per translation on %s, and "
                  "each guard view has its fence (sizes %s)" % (kind, CHAIN_MAX_BYTES, CHAIN_MAX_MS, target, sizes),
                  not problems, problems)
    for unit in VALUE_FORM_UNITS:
        unit(tsql, tr, schemas)


def h_checks(tsql, tr, schemas):
    """H1 to H10. The engine proof is the generated matrix
    (tools/tsql_matrix_cases.py, ids matrix_*), the type lane of check_tsql_engines.py and the V01 fuzzer
    (tools/tsql_v01_fuzz.py)."""
    sys.path.insert(0, str(TOOL_DIR / "tools"))
    import tsql_matrix_cases as matrix
    schema = {t: schemas[("fixture", "query", t)] for t in TARGETS}
    sql_of = lambda result: " ".join((result.sql or "").split())  # noqa: E731
    row = " SELECT @a AS a, @b AS b FROM orders WHERE order_id = 1001"
    for target in TARGETS:
        up = (lambda text: text.upper()) if target == "oracle" else (lambda text: text)

        def run(text):
            return tr(text, target=target, schema=schema[target])  # noqa: B023
        # a SELECT assignment that reads its own targets: refused over more than one row, left to right in one row
        for text in ("DECLARE @n int = 0; SELECT @n = @n + 1 FROM products ORDER BY product_id; SELECT @n AS n FROM "
                     "orders WHERE order_id = 1001",
                     "DECLARE @m money = 0; SELECT @m = @m + total_amount FROM orders ORDER BY order_id; SELECT @m AS m "
                     "FROM orders WHERE order_id = 1001",
                     "DECLARE @a int = 0, @b int; SELECT @a = qty, @b = @a * 2 FROM order_lines WHERE order_id = 1012 "
                     "ORDER BY line_no;" + row,
                     "DECLARE @a int = 0, @b int = 4; SELECT @a = @b + qty, @b = line_no FROM order_lines WHERE order_id "
                     "= 1012 ORDER BY line_no;" + row,
                     "DECLARE @a int = 0; DECLARE @b int; SELECT @b = line_no FROM order_lines WHERE qty > @b ORDER BY "
                     "order_id, line_no; SELECT @b AS b FROM orders WHERE order_id = 1001"):
            result = run(text)
            check("%s .. is R06 (reads its own target over more rows) on %s" % (text[:70], target),
                  not result.ok and result.refusal.id == "R06" and "assigns" in result.refusal.message,
                  result.refusal or result.sql)
        for text, want in (
                ("DECLARE @a int = 0, @b int; SELECT TOP 1 @a = product_id, @b = @a + 1 FROM products ORDER BY "
                 "product_id;" + row, "product_id + 1"),
                ("DECLARE @a int = 0, @b int; SELECT @a = qty_on_hand, @b = @a * 2 FROM products WHERE product_id = 3;"
                 + row, "qty_on_hand * 2"),
                ("DECLARE @a int = 0, @b int; SELECT @a = MAX(qty), @b = @a + 1 FROM order_lines WHERE order_id = "
                 "1007;" + row, "MAX(qty) + 1"),
                ("DECLARE @a int = 0, @b int = 4; SELECT @a = @b + qty, @b = line_no FROM order_lines WHERE order_id "
                 "= 1012 AND line_no = 2;" + row, "4 + qty"),
                ("DECLARE @a int = 5; SELECT @a = @a + SUM(qty) FROM order_lines WHERE order_id = 1007; SELECT @a AS a "
                 "FROM orders WHERE order_id = 1001", "5 + SUM(qty)"),
                ("DECLARE @a int = 0, @b int; SELECT @a = 5, @b = @a + 1;" + row, "6 AS")):
            result = run(text)
            # the property is the order of the reads; X03 of P2 puts its int SUM guard around SUM(qty)
            # (5 + CASE WHEN SUM(qty) BETWEEN .. THEN SUM(qty) ..)
            found = up(want) in sql_of(result) or (want == "5 + SUM(qty)" and re.search(
                r"\b5 \+ CASE WHEN SUM\(qty\) BETWEEN -2147483648 AND 2147483647 THEN SUM\(qty\)", sql_of(result),
                re.I) is not None)
            check("%s .. reads left to right (%s) on %s" % (text[:70], want, target),
                  result.ok and found, result.refusal or result.sql)
        # the last row of an order with ties: two variables would read two rows; one variable reads one of them
        result = run("DECLARE @a int, @b int; SELECT @a = qty, @b = line_no FROM order_lines WHERE order_id IN (1007, "
                     "1012) ORDER BY order_id;" + row)
        check("two variables from the last row of an order with ties are R06 on %s" % target,
              not result.ok and result.refusal.id == "R06" and "not unique" in result.refusal.message,
              result.refusal or result.sql)
        result = run("DECLARE @a int, @b int; SELECT TOP 1 @a = qty, @b = line_no FROM order_lines WHERE order_id IN "
                     "(1007, 1012) ORDER BY order_id;" + row)
        check("two variables from TOP 1 of an order with ties are R06 on %s" % target,
              not result.ok and result.refusal.id == "R06", result.refusal or result.sql)
        # TOP (@k) with a constant @k: the last of the first k rows
        result = run("DECLARE @k int = 2; DECLARE @n int; SELECT TOP (@k) @n = order_id FROM orders ORDER BY order_id; "
                     "SELECT @n AS n FROM orders WHERE order_id = 1001")
        check("SELECT TOP (@k) @n = .. with a constant @k translates (the last of the first 2 rows) on %s"
              % target, result.ok and "v01_t" in sql_of(result), result.refusal or result.sql)
        # an integer variable keeps its declared integer type on PostgreSQL (the guard is numeric there)
        for text, want in (("DECLARE @a smallint = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007); SELECT "
                            "@a / 2 AS h FROM orders WHERE order_id = 1001", "AS SMALLINT) / 2"),
                           ("DECLARE @s int = (SELECT SUM(qty) FROM order_lines WHERE order_id = 1007); SELECT @s / 2 "
                            "AS h FROM orders WHERE order_id = 1001", "AS INT) / 2"),
                           ("DECLARE @t tinyint = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007); SELECT "
                            "@t / 2 AS h FROM orders WHERE order_id = 1001", "AS SMALLINT) / 2"),
                           ("DECLARE @b bigint = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007); SELECT "
                            "@b * 2 AS h FROM orders WHERE order_id = 1001", "AS BIGINT) * 2")):
            if target != "postgres":
                continue
            result = run(text)
            check("%s .. gives %s on postgres" % (text[:60], want), result.ok and want in sql_of(result),
                  result.refusal or result.sql)
        # an AVG that is the function of a window: TRUNC around the window
        result = run("DECLARE @i int = (SELECT TOP 1 AVG(qty) OVER (PARTITION BY order_id) FROM order_lines WHERE "
                     "order_id = 1007 ORDER BY line_no); SELECT @i AS i FROM orders WHERE order_id = 1001")
        # the property: TRUNC around the window, never inside it (TRUNC(AVG(qty)) OVER is not SQL); the int SUM guard of
        # X03 (P2) may name SUM(qty) OVER (..) as well
        check("a window AVG into int is TRUNC(AVG(qty) OVER (..)) on %s" % target,
              result.ok and up("TRUNC(AVG(qty) OVER (") in sql_of(result)
              and re.search(r"TRUNC\(\s*AVG\(qty\)\s*\)\s*OVER", sql_of(result), re.I) is None,
              result.refusal or result.sql)
        # POWER of an integer first argument is truncated in every class; a decimal first argument is not (P2)
        for declared in ("decimal(10,2)", "money", "float", "int"):
            result = run("DECLARE @d %s = (SELECT POWER(qty, 0.5) FROM order_lines WHERE order_id = 1006 AND line_no "
                         "= 1); SELECT @d AS d FROM orders WHERE order_id = 1001" % declared)
            check("POWER(int, 0.5) into %s is TRUNC(POWER(..)) on %s" % (declared, target),
                  result.ok and up("TRUNC(POWER(qty, 0.5))") in sql_of(result), result.refusal or result.sql)
        result = run("DECLARE @d decimal(10,4) = POWER(10, -2); SELECT @d AS d FROM orders WHERE order_id = 1001")
        check("POWER(10, -2) into decimal(10,4) is TRUNC(POWER(10, -2)) on %s" % target,
              result.ok and "TRUNC(POWER(10, -2))" in sql_of(result), result.refusal or result.sql)
        result = run("DECLARE @d decimal(10,2) = (SELECT POWER(unit_price, 2) FROM order_lines WHERE order_id = 1007 "
                     "AND line_no = 1); SELECT @d AS d FROM orders WHERE order_id = 1001")
        check("POWER of a decimal first argument keeps its value (P2, X20) on %s" % target,
              result.ok and "TRUNC(POWER" not in sql_of(result).upper(), result.refusal or result.sql)
        # AVG(DISTINCT ..), CONVERT and the int date and text functions are read as int
        for source in ("AVG(DISTINCT qty) * 2 FROM order_lines WHERE order_id = 1007",
                       "AVG(CAST(qty AS int)) FROM order_lines WHERE order_id = 1007",
                       "AVG(DATEPART(day, order_date)) FROM orders WHERE order_id < 1004",
                       "AVG(MONTH(due_date)) FROM orders WHERE order_id < 1004",
                       "AVG(ASCII(sku)) FROM products WHERE product_id IN (5, 6, 8)"):
            result = run("DECLARE @i int = (SELECT %s); SELECT @i AS i FROM orders WHERE order_id = 1001" % source)
            check("SELECT %s .. into int truncates the AVG on %s" % (source[:40], target),
                  result.ok and re.search(r"TRUNC\(\s*AVG\(", sql_of(result), re.I) is not None
                  and re.search(r"TRUNC\(\s*TRUNC\(", sql_of(result), re.I) is None, result.refusal or result.sql)
        # a random WHERE of a SELECT assignment without FROM
        result = run("DECLARE @a int = 0, @b int = 0; SELECT @a = 1, @b = 2 WHERE RAND() > 0.5;" + row)
        check("SELECT @a = 1, @b = 2 WHERE RAND() > 0.5 is R25 (random) on %s" % target,
              not result.ok and result.refusal.id == "R25" and "random" in result.refusal.message,
              result.refusal or result.sql)
        # TRY_CAST and TRY_CONVERT of a blank text: NULL where CAST raises, the CAST fold elsewhere
        result = run("SELECT TRY_CAST('' AS decimal(10,2)) AS d, TRY_CONVERT(numeric(5,1), '  ') AS e, TRY_CAST('' AS "
                     "int) AS i, TRY_CONVERT(date, ' ') AS t FROM orders WHERE order_id = 1001")
        check("TRY_CAST and TRY_CONVERT of '' are NULL (decimal), 0 (int) and 1900-01-01 (date) on %s"
              % target, result.ok and sql_of(result).count("CAST(NULL AS") == 2 and "0 AS" in sql_of(result)
              and "1900-01-01" in sql_of(result), result.refusal or result.sql)
        # H10: a variable from a query in GROUP BY: refused on Oracle (ORA-22818), translated on PostgreSQL
        result = run("DECLARE @k tinyint = (SELECT MIN(qty) FROM order_lines WHERE order_id = 1007); SELECT "
                     "MIN(order_id) AS o FROM order_lines WHERE order_id < 1008 GROUP BY order_id + @k ORDER BY o")
        check("H10: a query variable in GROUP BY is %s on %s" % (
            "R25 (ORA-22818)" if target == "oracle" else "translated", target),
              (not result.ok and result.refusal.id == "R25" and "ORA-22818" in result.refusal.message)
              if target == "oracle" else result.ok, result.refusal or result.sql)
        # the value of a money variable in constant arithmetic stays money (an integer variable rounds it)
        result = run("DECLARE @h money = 12.3456; DECLARE @v int = @h * 2; SELECT @v AS v FROM orders WHERE order_id = "
                     "1001")
        check("money * 2 into int rounds as money (25) on %s" % target, result.ok and "25 AS" in sql_of(result),
              result.refusal or result.sql)
        # the size of a chain whose links read two earlier variables grows by at most the two values per link; a
        # translation over the limit is R51 with its cause, early
        # the value of a link holds a copy of each variable that it reads and one form: its size is at most 1.25 times
        # the sum of the sizes of those variables (each measured as the value of its own chain; the copies are nested
        # deeper, so their lines are indented more) plus 2,500 bytes; a form that copied its source again would be 3
        # times
        for kind, links_list in (("money_calc", matrix.MONEY_CALC_LINKS), ("long_chain", matrix.LONG_CHAIN_LINKS)):
            sizes, problems = {}, []
            for links in range(1, len(links_list)):
                text = matrix.chain_texts(kind, links)
                started = time.perf_counter()
                result = run(text)
                took = (time.perf_counter() - started) * 1000
                if not result.ok:
                    if result.refusal.id != "R51" or "copies of the value of" not in result.refusal.message \
                            or not time_limits.within("R51 of a %s chain on %s" % (kind, target), took, 2000):
                        problems.append("%d links: %s in %.0f ms" % (links, result.refusal.id, took))
                    break
                name, form = links_list[links]
                size = len(result.sql.encode("utf-8"))
                reads = re.findall(r"@(\w+)", form)
                bound = 1.25 * sum(sizes.get(read, 0) for read in reads) + 2500
                if size > bound:
                    problems.append("%d links (@%s): %d bytes, bound %d" % (links, name, size, bound))
                if not time_limits.within("%d links of a %s chain on %s" % (links, kind, target), took, 1000):
                    problems.append("%d links: %.0f ms" % (links, took))
                sizes[name] = size
            check("each link of a %s chain is at most 1.25 times the values it reads plus one form, and R51 "
                  "comes with its cause in under 2 s, on %s (%d links translated)" % (kind, target, len(sizes)),
                  not problems, problems)
        for links in (7, 10):
            text = matrix.fan_text(links)
            started = time.perf_counter()
            result = run(text)
            took = (time.perf_counter() - started) * 1000
            name = "a money fan of %d steps (each reads the last twice) is R51 with its cause in under 2 s on %s" % (
                links, target)
            check(name, not result.ok and result.refusal.id == "R51"
                  and "copies of the value of" in result.refusal.message and time_limits.within(name, took, 2000),
                  (result.refusal, took))


def k_checks(tsql, tr, schemas):
    """K1 to K11. The engine proof is the matrix (matrix_* of
    tools/tsql_matrix_cases.py) and the fuzzer with head-derived seeds (tools/tsql_v01_fuzz.py --gate)."""
    schema = {t: schemas[("fixture", "query", t)] for t in TARGETS}
    sql_of = lambda result: " ".join((result.sql or "").split())  # noqa: E731
    row = " FROM orders WHERE order_id = 1001"
    for target in TARGETS:
        up = (lambda text: text.upper()) if target == "oracle" else (lambda text: text)

        def run(text):
            return tr(text, target=target, schema=schema[target])  # noqa: B023

        # a value that is an expression keeps its parentheses under a stronger operator
        for text, bad, good in (
                ("DECLARE @b int = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007) - 1; SELECT @b * 2 AS u"
                 + row, "- 1 * 2", "* 2"),
                ("DECLARE @a float = 5; DECLARE @b float = @a + 1; SELECT @b / 2.0 AS u" + row, "+ 1 / 2.0", "/ 2.0"),
                ("DECLARE @a int, @b int; SELECT @a = MAX(qty) - 1, @b = @a * 10 FROM order_lines WHERE order_id = "
                 "1007; SELECT @a AS a, @b AS b" + row, "- 1 * 10",
                 "( MAX(qty) - 1 ) * 10" if target == "oracle" else "CAST(MAX(qty) - 1 AS INT) * 10"),
                ("DECLARE @b int = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007) - 1; SELECT -@b AS u" + row,
                 "-( SELECT", "-")):
            result = run(text)
            check("%s .. keeps the parentheses of the value on %s" % (text[:60], target),
                  result.ok and up(bad) not in sql_of(result) and up(good) in sql_of(result),
                  result.refusal or result.sql)
        # a / over the TRUNC of G1 is an integer division (TRUNC typed int; a CAST to INT on PostgreSQL)
        for source in ("AVG(DISTINCT qty) / 2 FROM order_lines WHERE order_id = 1006",
                       "TOP 1 AVG(qty) OVER (PARTITION BY order_id) / 2 FROM order_lines WHERE order_id = 1006 ORDER "
                       "BY line_no", "POWER(qty, 1) / 2 FROM order_lines WHERE order_id = 1007 AND line_no = 1"):
            result = run("DECLARE @h int = (SELECT %s); SELECT @h AS h" % source + row)
            # (composed batch: X03 / X20 of P2 own the AVG and POWER of an integer, item A6; the division is still
            # integral: TRUNC of the quotient on Oracle, an INT left operand on PostgreSQL)
            want = r"TRUNC\(.* / 2 ?\)" if target == "oracle" else r"AS INT\) (END )?/ 2"
            check("SELECT %s .. into int is an integer division on %s" % (source[:40], target),
                  result.ok and re.search(want, sql_of(result)) is not None, result.refusal or result.sql)
        result = run("DECLARE @v int = (SELECT MONTH(due_date) FROM orders WHERE order_id = 1001) / 2; SELECT @v AS v"
                     + row)
        check("a value that can hold a fraction on PostgreSQL is truncated before its CAST to int on %s"
              % target, result.ok and (target == "oracle" or "CAST(TRUNC(" in sql_of(result)),
              result.refusal or result.sql)
        result = run("DECLARE @b bigint = POWER(2, 40); SELECT @b AS b" + row)
        check("POWER of an int keeps the int range (SQL Server Msg 232) on %s" % target,
              result.ok and ("BETWEEN -2147483648 AND 2147483647" in sql_of(result) if target == "oracle"
                             else "AS INT) AS BIGINT)" in sql_of(result)), result.refusal or result.sql)
        # ~ & | ^ with the SQL Server result
        for text, want in (
                ("DECLARE @f bit = (SELECT is_active FROM products WHERE product_id = 5); SET @f = ~@f; SELECT @f AS f"
                 + row, "1 - "),
                ("DECLARE @t tinyint = 5; SELECT ~@t AS u" + row, "255 - "),
                ("DECLARE @i int = -5; SELECT ~@i AS u" + row, "-1 - "),
                ("DECLARE @i int = -5; SELECT @i & 3 AS u" + row, "BITAND(" if target == "oracle" else " & 3"),
                ("DECLARE @i int = -5; SELECT @i ^ 3 AS u" + row, "2 * BITAND(" if target == "oracle" else " # 3"),
                ("DECLARE @i int = -5; SELECT @i | 2 AS u" + row, "- BITAND(" if target == "oracle" else " | 2")):
            result = run(text)
            check("%s .. gives %s on %s" % (text[:60], want.strip(), target),
                  result.ok and want in sql_of(result) and "~" not in sql_of(result), result.refusal or result.sql)
        for text, why in (("DECLARE @d decimal(10,2) = 5; SELECT @d & 1 AS u" + row, "needs integer values"),
                          ("DECLARE @a bit = 1; SELECT -@a AS u" + row, "Msg 8117"),
                          ("DECLARE @a bit = 1, @b bit = 0; SELECT @a + @b AS u" + row, "Msg 402"),
                          ("DECLARE @f float = 5; SELECT @f % 2 AS u" + row, "Msg 402")):
            result = run(text)
            check("%s .. is R25 (%s) on %s" % (text[:50], why, target),
                  not result.ok and result.refusal.id == "R25" and why in result.refusal.message,
                  result.refusal or result.sql)
        # the same target twice: a later read takes the latest value to its left
        result = run("DECLARE @a int = 0, @b int = 0, @c int = 0; SELECT @a = 1, @b = @a, @a = 5, @c = @a; SELECT @a "
                     "AS a, @b AS b, @c AS c" + row)
        check("SELECT @a = 1, @b = @a, @a = 5, @c = @a gives 5, 1, 5 on %s" % target,
              result.ok and "5 as a, 1 as b, 5 as c" in sql_of(result).replace('"', "").lower(),
              result.refusal or result.sql)
        # TOP (0) keeps the old value; TOP (NULL) and a negative TOP are refused
        result = run("DECLARE @k int = 0, @n int = 5; SELECT TOP (@k) @n = order_id FROM orders ORDER BY order_id; "
                     "SELECT @n AS n" + row)
        check("SELECT TOP (@k) @n = .. with @k = 0 keeps @n on %s" % target,
              result.ok and "select 5 as n" in sql_of(result).replace('"', "").lower(), result.refusal or result.sql)
        for k, msg in (("NULL", "1014"), ("-1", "127")):
            result = run("DECLARE @k int = %s, @n int = 5; SELECT TOP (@k) @n = order_id FROM orders ORDER BY "
                         "order_id; SELECT @n AS n" % k + row)
            check("SELECT TOP (@k) @n = .. with @k = %s is R25 (Msg %s) on %s" % (k, msg, target),
                  not result.ok and "Msg %s" % msg in result.refusal.message, result.refusal or result.sql)
        # ORDER BY a position orders by that item
        result = run("DECLARE @n int = 0; SELECT TOP 3 @n = order_id FROM orders ORDER BY 1; SELECT @n AS n" + row)
        check("ORDER BY 1 of a SELECT assignment orders by the item on %s" % target,
              result.ok and "order_id as v01_k1" in sql_of(result).lower() and "ORDER BY 1" not in sql_of(result),
              result.refusal or result.sql)
        # a money variable from a decimal(12,2) or money column needs no guard over many rows
        result = run("DECLARE @m money = 0; SELECT @m = unit_price FROM products ORDER BY product_id; SELECT @m AS m"
                     + row)
        check("a money variable from decimal(12,2) over many rows translates with no guard on %s" % target,
              result.ok and "BETWEEN" not in sql_of(result), result.refusal or result.sql)
        # an = of a nested query and a CTE name pin no row
        for text in ("DECLARE @a int = 0; SELECT @a = @a + qty FROM order_lines WHERE order_id = 1007 AND EXISTS "
                     "(SELECT 1 FROM order_lines x WHERE x.line_no = 1); SELECT @a AS a" + row,
                     "DECLARE @a int = 0; WITH orders AS (SELECT order_id, qty FROM order_lines) SELECT @a = @a + qty "
                     "FROM orders WHERE order_id = 1007; SELECT @a AS a FROM order_lines WHERE order_id = 1001"):
            result = run(text)
            check("%s .. is R06 on %s" % (text[50:110], target),
                  not result.ok and result.refusal.id == "R06", result.refusal or result.sql)
        # K10: an unread target of a SELECT assignment gets W30 also when another target is read
        result = run("DECLARE @a int, @b tinyint; SELECT @a = product_id, @b = qty_on_hand FROM products WHERE "
                     "product_id = 12; SELECT @a AS a" + row)
        check("K10: the unread target @b gets W30 on %s" % target,
              result.ok and any(n.id == "W30" and "@b" in n.text for n in result.warnings),
              (result.refusal, [n.text for n in result.warnings]))
        # K11: YEAR is int (a tinyint variable gets the range guard)
        result = run("DECLARE @v tinyint = (SELECT YEAR(order_date) FROM orders WHERE order_id = 1003); SELECT @v AS v"
                     + row)
        check("K11: YEAR(..) into tinyint gets the range guard on %s" % target,
              result.ok and "BETWEEN 0 AND 255" in sql_of(result), result.refusal or result.sql)
        # the classes of the fuzzer with head-derived seeds: SQL Server errors that the targets did not raise
        for text, rid, why in (
                ("DECLARE @a int = 1, @b int = @a + 1; SELECT @b AS b" + row, "R49", "@a"),
                ("DECLARE @a int = 1; SELECT @a = SUM(qty) FROM order_lines WHERE order_id = 1007 ORDER BY order_id; "
                 "SELECT @a AS a" + row, "R25", "Msg 8127"),
                ("DECLARE @t tinyint = 200; DECLARE @v int = @t + @t; SELECT @v AS v" + row, "R25", "Msg 8115"),
                ("DECLARE @h datetime2(3) = POWER(2, 30); DECLARE @v int = 1; SELECT @v AS v" + row, "R25",
                 "conversion error")):
            result = run(text)
            check("%s .. is %s (%s) on %s" % (text[:60], rid, why, target),
                  not result.ok and result.refusal.id == rid and why in result.refusal.message,
                  result.refusal or result.sql)
        result = run("DECLARE @v int = POWER(2, 40); SET @v = 5; SELECT @v AS v" + row)
        check("a replaced value that SQL Server computes gets W30 on %s" % target,
              result.ok and any(n.id == "W30" for n in result.warnings), result.refusal or result.sql)


def core_checks(tsql, tr, schemas):
    """The group core: C1 (the write target of an unqualified UPDATE or DELETE) and C2 (& ^ | at the
    level of binary + -). The engine proof is the matrix_* cases of tools/tsql_matrix_cases.py."""
    import sqlglot
    from tsql_translator import tsql_dialects
    sql_of = lambda result: " ".join((result.sql or "").split())  # noqa: E731
    # the parser of the translator reads + - & ^ | << >> at one level, left to right (SQL Server operator
    # precedence, level 3), with the SQL Server grouping written out as parentheses
    for text, top, inner in (("a & b + c", "Add", "BitwiseAnd"),
                             ("a | b - c", "Sub", "BitwiseOr"),
                             ("a ^ b + c - d", "Sub", "Add"),
                             ("a + b & c", "BitwiseAnd", "Add"),
                             ("a & b * c", "BitwiseAnd", "Mul"),
                             ("a << b + c", "Add", "BitwiseLeftShift")):
        node = sqlglot.parse_one("SELECT %s" % text, read=tsql_dialects.TsqlX).expressions[0]
        left = node.this.this if type(node.this).__name__ == "Paren" else node.this
        check("TsqlX reads %s as %s over %s" % (text, top, inner),
              type(node).__name__ == top and (type(left).__name__ == inner or type(node.expression).__name__ == inner),
              repr(node)[:300])
    query = {t: schemas[("fixture", "query", t)] for t in TARGETS}
    dml = {t: schemas[("fixture", "dml", t)] for t in TARGETS}
    for target in TARGETS:
        oracle = target == "oracle"
        for text, want in (
                ("SELECT 12 & 7 + 2 AS v", r"BITAND\(12, 7\) \)? ?\+ 2" if oracle else r"\( ?\(? ?12 & 7 \)? ?\)? ?\+ 2"),
                ("SELECT 6 | 1 + 1 AS v", r"ELSE \( \( 6 \+ 1 - BITAND\(6, 1\) \) \) \+ 1 END AS" if oracle
                 else r"6 \| 1 \)? ?\)? ?\+ 1"),
                ("DECLARE @v int = 5; SET @v = @v | 1 + 1; SELECT @v AS v FROM orders WHERE order_id = 1001",
                 r"\) \)? ?\+ 1" if oracle else r"5 \| 1 \)? ?\)? ?\+ 1")):
            result = tr(text, target=target, schema=query[target])
            check("%s groups (x op y) + z as SQL Server on %s" % (text[:50], target),
                  result.ok and re.search(want, sql_of(result)) is not None, result.refusal or result.sql)
        for text in ("SELECT 1 << 2 + 1 AS v", "SELECT qty >> 1 AS v FROM order_lines"):
            result = tr(text, target=target, schema=query[target])
            check("%s is refused (R25: SQL Server shifts within the bit width) on %s" % (text, target),
                  not result.ok and result.refusal.id == "R25", result.refusal or result.sql)
        # a subquery, a CTE body or a join inside a subquery is another scope
        table = "M_TARGET" if oracle else "m_target"
        for text, verb in (
                ("DELETE m_target WHERE NOT EXISTS (SELECT 1 FROM m_source m_target WHERE m_target.qty = 0)",
                 "DELETE " if oracle else "DELETE FROM "),
                ("DELETE FROM m_target WHERE EXISTS (SELECT 1 FROM m_source m_target WHERE m_target.qty = 0)",
                 "DELETE FROM "),
                ("UPDATE m_target SET qty = (SELECT MAX(qty) FROM m_source m_target)", "UPDATE "),
                ("WITH s AS (SELECT id FROM m_source m_target WHERE m_target.qty > 0) UPDATE m_target SET qty = 0 "
                 "WHERE id IN (SELECT id FROM s)", "UPDATE "),
                ("DELETE m_target OUTPUT deleted.id WHERE EXISTS (SELECT 1 FROM m_source m_target WHERE m_target.qty "
                 "= 0)", "DELETE " if oracle else "DELETE FROM ")):
            result = tr(text, target=target, mode="write", schema=dml[target])
            check("%s .. writes %s on %s" % (text[:60], table, target),
                  result.ok and (verb + table + " ") in sql_of(result) + " ", result.refusal or result.sql)
        result = tr("UPDATE s SET qty = 1 WHERE EXISTS (SELECT 1 FROM m_source s)", target=target, mode="write",
                    schema=dml[target])
        check("a target named as a subquery alias only is an unknown table (R19, SQL Server Msg 208) on %s"
              % target, not result.ok and result.refusal.id == "R19", result.refusal or result.sql)
        result = tr("UPDATE m_target SET qty = 1 FROM m_source m_target WHERE m_target.id = 3", target=target,
                    mode="write", schema=dml[target])
        check("an alias of the write's own FROM is still the target (m_source) on %s" % target,
              result.ok and ("UPDATE " + ("M_SOURCE" if oracle else "m_source") + " ") in sql_of(result),
              result.refusal or result.sql)
        # core forms: a variable alone as an ORDER BY key (SQL Server Msg 1008), SELECT * without FROM (Msg 263)
        for text, msg in (("DECLARE @a int = 2; SELECT product_id, sku FROM products ORDER BY @a", "Msg 1008"),
                          ("DECLARE @a int = 2; SELECT TOP 2 product_id FROM products ORDER BY (@a), product_id",
                           "Msg 1008"),
                          ("SELECT *", "Msg 263"), ("SELECT DISTINCT *", "Msg 263")):
            result = tr(text, target=target, schema=query[target])
            check("core form: %s is refused (R25, SQL Server %s) on %s" % (text[:50], msg, target),
                  not result.ok and result.refusal.id == "R25" and msg in result.refusal.message,
                  result.refusal or result.sql)
        for text in ("DECLARE @a int = 2; SELECT TOP 2 product_id, COUNT(*) OVER (ORDER BY @a) AS n FROM products "
                     "ORDER BY product_id", "SELECT 1 AS a WHERE EXISTS (SELECT *)"):
            result = tr(text, target=target, schema=query[target])
            check("core form: %s is not refused (SQL Server runs it) on %s" % (text[:50], target), result.ok,
                  result.refusal)
        # an unaliased projection has no name on SQL Server, so a bare ORDER BY name is a column of the
        # sources (the typing copy: no text rule on an int key; PostgreSQL: the alias "?column?")
        result = tr("SELECT TOP 3 product_id, CAST(qty_on_hand AS varchar(12)) FROM products WHERE qty_on_hand IS NOT "
                    "NULL ORDER BY qty_on_hand", target=target, schema=query[target])
        check("core form: ORDER BY an int column next to CAST(col AS varchar) has no text rule on %s" % target,
              result.ok and re.search(r"ORDER BY qty_on_hand NULLS FIRST", sql_of(result), re.I) is not None,
              result.refusal or result.sql)
        result = tr("SELECT TOP 3 product_id, IIF(qty_on_hand > 50, 0, qty_on_hand) FROM products ORDER BY "
                    "qty_on_hand DESC", target=target, schema=query[target])
        check("core form: IIF(.., col) next to ORDER BY col is %s on %s"
              % ("aliased \"?column?\"" if not oracle else "unchanged", target),
              result.ok and (('END AS "?column?"' in sql_of(result)) != oracle), result.refusal or result.sql)


def write_review_checks(tsql, schemas):
    """The checks of the write rules that a verification confirmed. Each item failed before its fix.
    The SQL Server results in the names are the
    documented T-SQL rules of the reports; the engine proof is the write matrix (tools/tsql_write_matrix.py).
    one rank map of the int types (a second map 0..3 replaced the map 1..4, and smallint read as tinyint: ISNULL
    (t_ti, t_si) of t_si 256 is Msg 220 on SQL Server, the targets returned 256). The union type of rows or
    branches is the higher concrete type of the family (smallint UNION ALL int is int in both orders, date UNION ALL
    datetime is datetime). C1: SQL Server converts a written value on assignment, after the query, so a UNION,
    INTERSECT, EXCEPT, DISTINCT, TOP or ORDER BY of the source compares the source values: the source gets the
    boundary SELECT wb_.w1_ .. FROM (<query>) AS wb_ (w1_ ..), and the conversion point converts the wb_ columns (10
    UNION 20 into varchar(1) is two '*' rows; two date texts are merged as texts, then read with SET DATEFORMAT). C2:
    a * / t.* of a written row is written out before the values meet their columns, a * of unknown columns is refused.
    a random written value that a conversion form would name more than once (the X05 range guard, the Oracle bit
    CASE of X15, the float text of X09) is refused, as V01 K13 refuses it for a variable; one evaluation (a plain
    cast, a MERGE USING column, the C1 boundary) translates. One typing call is linear in the size of the
    expression (it was 2^depth), and a 40-term write translates within the one-case limit of the perf gate (300 ms)."""
    dml = {t: schemas[("fixture", "dml", t)] for t in TARGETS}
    sql_of = lambda result: " ".join((result.sql or "").split())  # noqa: E731

    def tr(text, target, mode="write"):
        return tsql.translate(text, tsql.Context(target, mode, dml[target], tsql.Options()))

    expr = (TOOL_DIR / "tsql_translator" / "tsql_expr.py").read_text(encoding="utf-8")
    check("tsql_expr.py defines INT_RANK once (tinyint 1, smallint 2, int 3, bigint 4)",
          re.findall(r"(?m)^INT_RANK = .*$", expr) == ["INT_RANK = {T.UTINYINT: 1, T.TINYINT: 1, T.SMALLINT: 2, "
                                                       "T.INT: 3, T.BIGINT: 4}"], re.findall(r"(?m)^INT_RANK = .*$", expr))
    for target in TARGETS:
        for text, mode, low in (("SELECT ISNULL(t_ti, t_si) FROM w_matrix", "read", "0 AND 255"),
                                ("SELECT LAG(t_ti, 1, t_si) OVER (ORDER BY id) FROM w_matrix", "read", "0 AND 255"),
                                ("SELECT LEAD(t_ti, 1, t_si) OVER (ORDER BY id) FROM w_matrix", "read", "0 AND 255"),
                                ("UPDATE w_matrix SET t_int = ISNULL(t_ti, t_si) WHERE id = 1", "write", "0 AND 255"),
                                ("SELECT ISNULL(t_int, t_bit + t_bi) FROM w_matrix", "read",
                                 "-2147483648 AND 2147483647")):
            result = tr(text, target, mode)
            native = target == "postgres" and low.startswith("-2147483648") and "+ t_bi AS INT))" in sql_of(result)
            check("%s converts the second value to the type of the first (BETWEEN %s; PostgreSQL INT raises "
                  "its own overflow) on %s" % (text[:60], low, target),
                  result.ok and (("BETWEEN %s" % low) in sql_of(result) or native), result.refusal or result.sql)

    union = "INSERT INTO w_matrix (id, t_vc40) SELECT 9, %s UNION ALL SELECT 10, %s"
    rows = "INSERT INTO w_matrix (id, t_vc40) VALUES (9, %s), (10, %s)"
    wanted = {
        "si_int": (("CAST(1 AS smallint)", "CAST(100000 AS int)"), "CAST(CAST(CAST(1 AS SMALLINT) AS INT) AS TEXT)",
                   "TO_CHAR(CAST(CAST(1 AS NUMBER(5)) AS NUMBER(10)))"),
        "ti_int": (("CAST(1 AS tinyint)", "CAST(100000 AS int)"), "AS SMALLINT) AS INT) AS TEXT)",
                   "TO_CHAR(CAST(CAST(1 AS NUMBER(3)) AS NUMBER(10)))"),
        "int_bi": (("CAST(1 AS int)", "CAST(30000000000 AS bigint)"), "CAST(CAST(CAST(1 AS INT) AS BIGINT) AS TEXT)",
                   "TO_CHAR(CAST(CAST(1 AS NUMBER(10)) AS NUMBER(19)))"),
        "smon_mon": (("CAST(1 AS smallmoney)", "CAST(1000000 AS money)"),
                     "CAST(CAST(1 AS DECIMAL(10, 4)) AS DECIMAL(19, 4))", "CAST(CAST(1 AS NUMBER(10, 4)) AS NUMBER(19, 4))"),
    }
    for target in TARGETS:
        for key, (pair, pg, ora) in wanted.items():
            for text in (union % pair, union % pair[::-1], rows % pair, rows % pair[::-1]):
                result = tr(text, target)
                check("%s .. converts every value to the higher type of the family (%s) on %s"
                      % (text[34:120], key, target), result.ok and (ora if target == "oracle" else pg) in sql_of(result)
                      and "100000 AS SMALLINT" not in sql_of(result) and "100000 AS NUMBER(5)" not in sql_of(result),
                      result.refusal or result.sql)
        for pair in (("s_date", "s_dtm"), ("s_dtm", "s_date")):
            text = ("INSERT INTO w_matrix (id, t_vc40) SELECT 9, %s FROM w_matrix WHERE id = 1 UNION ALL SELECT 10, %s "
                    "FROM w_matrix WHERE id = 1" % pair)
            result = tr(text, target)
            check("date UNION ALL datetime (%s first) is datetime: the style 0 text of both rows on %s"
                  % (pair[0], target), result.ok and sql_of(result).count("'Mon'") == 2
                  and sql_of(result).count("'YYYY-MM-DD')") <= sql_of(result).count("out-of-range value: ' ||"),
                  result.refusal or result.sql)
        result = tr(union % ("CAST('2024-01-01 10:30' AS datetime)", "CAST('2024-01-01 10:30:00.1234567' AS datetime2)"),
                    target)
        check("datetime UNION ALL datetime2 is datetime2(7): the ISO text of both rows on %s" % target,
              result.ok and sql_of(result).count("HH24:MI:SS.") == 2 and "'Mon'" not in sql_of(result),
              result.refusal or result.sql)

    boundary = (
        ("INSERT INTO w_bag (t_vc5) SELECT 100000 UNION SELECT 200000", r"100000 (AS w1_ FROM DUAL )?UNION SELECT "
         r"200000", "LENGTH"),
        ("INSERT INTO w_bag (t_vc5) SELECT 100000 INTERSECT SELECT 200000", r"100000 (AS w1_ FROM DUAL )?INTERSECT "
         r"SELECT 200000", "LENGTH"),
        ("INSERT INTO w_bag (t_vc5) SELECT 100000 EXCEPT SELECT 200000", r"100000 (AS w1_ FROM DUAL )?(EXCEPT|MINUS) "
         r"SELECT 200000", "LENGTH"),
        ("DECLARE @a money = 1234.5678; DECLARE @b money = 1234.5691; INSERT INTO w_bag (t_vc40) SELECT @a UNION "
         "SELECT @b", r"1234\.5678 (AS w1_ FROM DUAL )?UNION SELECT 1234\.5691", "ROUND(wb_.w1_, 2)"),
        ("INSERT INTO w_bag (t_vc40) SELECT 1234567E0 UNION SELECT 1234568E0", r"UNION SELECT (CAST\()?1234568",
         "wb_.w1_"),
        ("INSERT INTO w_bag (t_int) SELECT 1.2 UNION SELECT 1.7", r"1\.2 (AS w1_ FROM DUAL )?UNION SELECT 1\.7",
         "TRUNC(wb_.w1_)"),
        ("INSERT INTO w_bag (t_bit) SELECT 1 UNION SELECT 2", r"SELECT 1 (AS w1_ FROM DUAL )?UNION SELECT 2",
         "wb_.w1_ <> 0"),
        ("INSERT INTO w_bag (t_vc5) SELECT DISTINCT s_int * 100000 FROM w_matrix", r"(?i)SELECT DISTINCT (CASE WHEN "
         r"NOT )?s_int \* 100000", "LENGTH"),
        ("INSERT INTO w_bag (t_vc5) SELECT TOP 1 s_int AS k FROM w_matrix WHERE id IN (2, 3) ORDER BY k",
         r"(?i)ORDER BY (k|s_int) NULLS FIRST (LIMIT 1|FETCH FIRST 1 ROWS ONLY) \) (AS )?wb_", "LENGTH"),
        ("INSERT INTO w_bag (t_vc40) SELECT TOP 1 s_dec FROM w_matrix WHERE id IN (2, 3) ORDER BY 1",
         r"ORDER BY 1 NULLS FIRST (LIMIT 1|FETCH FIRST 1 ROWS ONLY) \) (AS )?wb_", "wb_.w1_"),
        ("INSERT INTO w_matrix (id, t_vc40) SELECT id + 10, s_dec AS v FROM w_matrix WHERE id IN (2, 3) ORDER BY v",
         r"\) (AS )?wb_(\(w1_, w2_\))? ORDER BY wb_\.w2_ NULLS FIRST$", "wb_.w2_"),
        ("INSERT INTO w_bag (t_vc40) (SELECT 10 UNION SELECT 20)", r"10 (AS w1_ FROM DUAL )?UNION SELECT 20",
         "wb_.w1_"),
    )
    for target in TARGETS:
        for text, inner, outer in boundary:
            result = tr(text, target)
            sql = sql_of(result)
            check("%s .. compares the source values and converts the boundary columns on %s"
                  % (text[-70:], target), result.ok and re.search(inner, sql) is not None and outer in sql
                  and "u_." not in sql and "COLLATE" not in sql and "NLSSORT" not in sql, result.refusal or result.sql)
        result = tr("SET DATEFORMAT dmy; INSERT INTO w_bag (t_dtm) SELECT '2030-05-01' UNION SELECT '2030-05-01 00:00'",
                    target)
        check("two date texts in a UNION into datetime are merged as texts, then read with DATEFORMAT dmy on %s"
              % target, result.ok and re.search(r"'2030-05-01' AS (c1_|w1_) (FROM DUAL )?UNION ALL SELECT '2030-05-01 "
                                                r"00:00'", sql_of(result)) is not None and "TIMESTAMP '2030-" not in
              sql_of(result) and "YYYY-DD-MM" in sql_of(result) if target == "oracle" else result.ok and "TIMESTAMP "
              "'2030-" not in sql_of(result) and re.search(r"'2030-05-01' AS (c1_|w1_) UNION ALL", sql_of(result)),
              result.refusal or result.sql)
    stars = (
        ("SET DATEFORMAT dmy; INSERT INTO w_matrix (id, t_dtm) SELECT k.*, '2030-05-01' FROM w_key AS k",
         ("2030-01-05",), 1),
        ("INSERT INTO w_matrix (id, t_int) SELECT * FROM (SELECT 9 AS a, 2.7 AS b) x", ("TRUNC(b)",), 1),
        ("INSERT INTO w_matrix (id, t_vc40) SELECT * FROM (SELECT 9 AS a, 0.5 AS b) x",
         ("TO_CHAR(b, 'FM0.0')", "CAST(CAST(b AS DECIMAL(1, 1)) AS TEXT)"), 1),
        ("SET DATEFORMAT dmy; INSERT INTO w_matrix (id, t_dtm) SELECT 9, '2030-05-01' UNION ALL SELECT x.*, "
         "'2030-05-01' FROM (SELECT 10 AS k) x", ("2030-01-05",), 2),
        ("WITH c AS (SELECT 9 AS id, 2.7 AS v) INSERT INTO w_matrix (id, t_int) SELECT * FROM c", ("TRUNC(v)",), 1),
        ("INSERT INTO w_matrix (id, s_vc, t_int) SELECT x.*, 2.7 FROM (SELECT 9 AS k, 'a' AS c) x", ("TRUNC(2.7)",), 1),
        ("INSERT INTO w_matrix (id, t_int) SELECT a.*, b.* FROM w_key AS a CROSS JOIN (SELECT 2.7 AS v) AS b",
         ("TRUNC(b.v)",), 1),
    )
    for target in TARGETS:
        for text, wants, count in stars:
            result = tr(text, target)
            sql = sql_of(result)
            check("%s .. writes the * out and converts each value for its own column on %s"
                  % (text[:80], target), result.ok and "*" not in sql.split(" FROM ")[0] and
                  any(sql.count(w) >= count for w in wants), result.refusal or result.sql)
        for text in ("INSERT INTO w_bag (t_vc40) SELECT * FROM (VALUES (1)) v",
                     "INSERT INTO w_bag (t_vc40) SELECT * FROM OPENJSON('[1]')"):
            result = tr(text, target)
            check("%s (the columns of * are unknown) is refused (R25) on %s" % (text, target),
                  not result.ok and result.refusal.id == "R25" and "instead of *" in result.refusal.message,
                  result.refusal or result.sql)
    randoms = (
        ("UPDATE w_matrix SET t_ti = RAND() * 1000 WHERE id = 1", TARGETS),
        ("UPDATE w_matrix SET t_ti = (SELECT TOP 1 s_int FROM w_matrix ORDER BY NEWID()) WHERE id = 1", TARGETS),
        ("INSERT INTO w_matrix (id, t_ti) VALUES (9, RAND() * 100), (10, RAND() * 100)", TARGETS),
        ("INSERT INTO w_matrix (id, t_ti) SELECT 9, RAND() * 100", TARGETS),
        ("MERGE INTO w_matrix AS t USING (SELECT 1 AS id) AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET t_ti = "
         "RAND() * 100;", TARGETS),
        ("INSERT INTO w_matrix (id, t_vc5) VALUES (9, RAND() * 1000)", TARGETS),
        ("UPDATE w_matrix SET t_si = RAND() * 100 WHERE id = 1", ("oracle",)),
        ("UPDATE w_matrix SET t_int = RAND() * 1000 WHERE id = 1", ("oracle",)),
        ("UPDATE w_matrix SET t_bit = RAND() WHERE id = 1", ("oracle",)),
        ("MERGE INTO w_matrix AS t USING (SELECT id, RAND() * 100 AS v FROM w_matrix WHERE id = 1) AS s ON t.id = s.id "
         "WHEN MATCHED THEN UPDATE SET t_ti = s.v;", ("oracle",)),
        ("INSERT INTO w_bag (t_ti) SELECT DISTINCT RAND() * 100", ("oracle",)),
    )
    once = (
        ("UPDATE w_matrix SET t_si = RAND() * 100 WHERE id = 1", ("postgres",)),
        ("UPDATE w_matrix SET t_bit = RAND() WHERE id = 1", ("postgres",)),
        ("UPDATE w_matrix SET t_flt = RAND() WHERE id = 1", TARGETS),
        ("MERGE INTO w_matrix AS t USING (SELECT id, RAND() * 100 AS v FROM w_matrix WHERE id = 1) AS s ON t.id = s.id "
         "WHEN MATCHED THEN UPDATE SET t_ti = s.v;", ("postgres",)),
        ("INSERT INTO w_bag (t_ti) SELECT DISTINCT RAND() * 100", ("postgres",)),
        ("INSERT INTO w_matrix (id, t_vc40) VALUES (9, NEWID())", TARGETS),
    )
    for text, targets in randoms:
        for target in targets:
            result = tr(text, target)
            check("%s (a random value that its conversion names again) is refused (R25) on %s"
                  % (text[:80], target), not result.ok and result.refusal.id == "R25" and "random" in
                  result.refusal.message, result.refusal or result.sql)
    for text, targets in once:
        for target in targets:
            result = tr(text, target)
            sql = sql_of(result)
            check("%s names its random value once on %s" % (text[:80], target),
                  result.ok and len(re.findall(r"RANDOM\(\)|DBMS_RANDOM\.VALUE|SYS_GUID\(\)|GEN_RANDOM_UUID\(\)",
                                               sql)) == 1, result.refusal or result.sql)
    import sqlglot
    from tsql_translator import tsql_dialects
    from tsql_translator import tsql_expr
    counted = [0]
    original = tsql_expr.sql_type

    def counting(node):
        counted[0] += 1
        return original(node)
    tsql_expr.sql_type = counting
    try:
        for name, build, sizes in (("int sum", lambda n: " + ".join(["1"] * n), (10, 20, 40)),
                                   ("decimal sum", lambda n: " + ".join(["1.5"] * n), (10, 20, 40)),
                                   ("decimal product", lambda n: " * ".join(["1.5"] * n), (10, 20, 40)),
                                   ("text concatenation", lambda n: " + ".join(["'ab'"] * n), (10, 20, 40)),
                                   ("nested CASE and COALESCE", lambda n: "COALESCE(CASE WHEN 1 = 1 THEN 1.5 + " * n
                                    + "2" + " END, 0)" * n, (4, 8, 16))):
            calls = []
            for n in sizes:
                node = sqlglot.parse_one("SELECT %s AS v" % build(n), read=tsql_dialects.TsqlX).expressions[0].this
                counted[0] = 0
                tsql_expr.sql_type(node)
                calls.append(counted[0])
            check("one sql_type call of a %s is linear in its size (calls for %s terms: %s)"
                  % (name, sizes, calls), calls[2] <= 8 * sizes[2] and calls[2] <= 2.5 * calls[1], calls)
    finally:
        tsql_expr.sql_type = original
    chains = (("UPDATE w_matrix SET t_dec = s_dec%s WHERE id = 1" % (" + 0.5" * 39)),
              ("UPDATE w_matrix SET t_vc40 = s_int%s WHERE id = 1" % (" + 1" * 39)),
              ("INSERT INTO w_matrix (id, t_vc40) SELECT 9, s_dec%s FROM w_matrix WHERE id = 1" % (" * 1.01" * 39)),
              ("UPDATE w_matrix SET t_int = %s WHERE id = 1" % ("(" * 12 + "s_int" + " * 2 + 1)" * 12)))
    for target in TARGETS:
        for text in chains:
            gc.collect()
            started = time.perf_counter()
            result = tr(text, target)
            took = (time.perf_counter() - started) * 1000
            name = "%s .. (%d characters) translates in 300 ms or less on %s (%.0f ms)" % (
                text[:40], len(text), target, took)
            check(name, result.ok and time_limits.within(name, took, 300.0), result.refusal or took)
        for text in ("INSERT INTO w_matrix (id, t_vc40) SELECT 9, 0.50 UNION ALL SELECT 10, 0.50",
                     "INSERT INTO w_matrix (id, t_vc40) SELECT 9, s_dec FROM w_matrix WHERE id = 1",
                     "INSERT INTO w_bag (t_int) SELECT DISTINCT s_int FROM w_matrix",
                     "SET DATEFORMAT dmy; INSERT INTO w_matrix (id, t_dtm) SELECT 9, '2030-05-01 08:00'"):
            result = tr(text, target)
            check("%s .. keeps its source (no boundary: UNION ALL, a plain SELECT, nothing to convert) on %s"
                  % (text[:70], target), result.ok and "wb_" not in sql_of(result), result.refusal or result.sql)


def build_review_checks(tsql, schemas):
    """Checks of the build. Each check failed before its fix.
    a wb_ column of the C1 boundary, and a derived column of several branches, has the type of its values with a
    V01 literal read by the kind of its type (an Oracle time value is its text; SQL Server writes time(7) as
    '13:45:10.0000000', the head wrote '13:45:10'). A random value that a rule names more often than its input is
    refused at that rule, so the one NEXTVAL that M01 writes for four VALUES rows no longer hides the four copies of
    the X05 range guard (about 19% of the runs stored 256..999 into tinyint). A TOP whose ORDER BY names no
    converted value keeps the conversion of each value (the head refused a date text under SET DATEFORMAT ymd and an
    Oracle uniqueidentifier literal). The coverage check reads the leaves of a set operation left first, so the
    ORDER BY names of the first branch are the ones it checks."""
    import sqlglot
    from tsql_translator import tsql_dialects
    from tsql_translator import tsql_expr
    dml = {t: schemas[("fixture", "dml", t)] for t in TARGETS}
    sql_of = lambda result: " ".join((result.sql or "").split())  # noqa: E731

    def tr(text, target):
        return tsql.translate(text, tsql.Context(target, "write", dml[target], tsql.Options()))

    def coverage_refusal(result):
        return not result.ok and result.refusal.id == "R25" and "(write coverage:" in result.refusal.message

    time_text = {"oracle": "SUBSTR(%s, 1, 8) || '.' || RPAD(NVL(SUBSTR(%s, 10), '0'), 7, '0')",
                 "postgres": "TO_CHAR(%s, 'HH24:MI:SS.US\"0\"')"}
    declare = "DECLARE @v time = '13:45:10'; "
    merged = [("INSERT INTO w_matrix (id, t_vc40) SELECT 9, @v %s SELECT 10, @v" % op, "wb_.w2_", TARGETS)
              for op in ("UNION", "INTERSECT", "EXCEPT")]
    merged += [("INSERT INTO w_bag (t_vc40) SELECT DISTINCT x.v FROM (SELECT @v AS v UNION ALL SELECT @v) AS x",
                "wb_.w1_", ("oracle",)),
               ("INSERT INTO w_bag (t_vc40) SELECT TOP 1 x.v AS k FROM (SELECT @v AS v UNION ALL SELECT @v) AS x "
                "ORDER BY k", "wb_.w1_", ("oracle",)),
               ("INSERT INTO w_matrix (id, t_vc40) SELECT x.id, x.v FROM (SELECT 9 AS id, @v AS v UNION ALL SELECT 10, "
                "@v) AS x", "x.v", ("oracle",)),
               ("MERGE INTO w_matrix AS t USING (VALUES (1, @v)) AS s (id, v) ON t.id = s.id WHEN MATCHED THEN UPDATE "
                "SET t_vc40 = s.v;", "s.v", ("oracle",))]
    for text, column, targets in merged:
        for target in targets:
            result = tr(declare + text, target)
            want = time_text[target] % ((column,) * time_text[target].count("%s"))
            check("%s .. writes the time(7) text of the union type on %s" % (text[:70], target),
                  result.ok and want in sql_of(result), result.refusal or result.sql)

    rows = ("INSERT INTO w_matrix (id, %s) VALUES (NEXT VALUE FOR seq_dml, %s), (NEXT VALUE FOR seq_dml, 1), "
            "(NEXT VALUE FOR seq_dml, 0), (NEXT VALUE FOR seq_dml, 1)")
    for column, value, targets, rule in (("t_ti", "RAND() * 1000", TARGETS, "X05"),
                                         ("t_int", "RAND() * 1000", ("oracle",), "X05"),
                                         ("t_bit", "RAND()", ("oracle",), "X15"),
                                         ("t_vc5", "RAND() * 1000", TARGETS, "X09")):
        for target in targets:
            result = tr(rows % (column, value), target)
            check("%s into %s in the first of four VALUES rows of NEXT VALUE FOR is refused at %s "
                  "(R25) on %s" % (value, column, rule, target), not result.ok and result.refusal.id == "R25"
                  and "random" in result.refusal.message and ("(%s:" % rule in result.refusal.message
                                                              or "the lowering of its conversion" in
                                                              result.refusal.message),
                  result.refusal or result.sql)
    for column, value, targets in (("t_flt", "RAND()", TARGETS), ("t_int", "RAND() * 1000", ("postgres",))):
        for target in targets:
            result = tr(rows % (column, value), target)
            check("%s into %s in four VALUES rows of NEXT VALUE FOR names the random value once on %s"
                  % (value, column, target), result.ok and len(re.findall(r"RANDOM\(\)|DBMS_RANDOM\.VALUE",
                                                                          sql_of(result))) == 1,
                  result.refusal or result.sql)
    node = sqlglot.parse_one("SELECT RAND(), NEWID(), NEXT VALUE FOR s, RAND()", read=tsql_dialects.TsqlX)
    check("volatile_counts counts the random and the sequence values apart",
          tsql_expr.volatile_counts(node) == (3, 1), tsql_expr.volatile_counts(node))

    tops = (
        ("SET DATEFORMAT ymd; INSERT INTO w_matrix (id, t_dtm) SELECT TOP 1 9, '2030-05-01' FROM w_matrix ORDER BY id",
         {"postgres": "TIMESTAMP '2030-05-01 00:00:00'", "oracle": "DATE '2030-05-01'"}),
        ("SET DATEFORMAT dmy; INSERT INTO w_matrix (id, t_dtm) SELECT TOP 1 9, '2030-05-01' FROM w_matrix ORDER BY id",
         {"postgres": "TIMESTAMP '2030-01-05 00:00:00'", "oracle": "DATE '2030-01-05'"}),
        ("INSERT INTO w_matrix (id, t_uid) SELECT TOP 1 9, '6f9619ff-8b86-d011-b42d-00c04fc964ff' FROM w_matrix ORDER "
         "BY id", {"postgres": "'6f9619ff-8b86-d011-b42d-00c04fc964ff'",
                   "oracle": "'6F9619FF-8B86-D011-B42D-00C04FC964FF'"}),
        ("INSERT INTO w_matrix (id, t_vc40) SELECT TOP 1 9, s_dec FROM w_matrix ORDER BY id",
         {"postgres": "CAST(CAST(s_dec AS DECIMAL(7, 2)) AS TEXT)", "oracle": "TO_CHAR(S_DEC, 'FM99990.00')"}),
        ("INSERT INTO w_bag (t_vc5) SELECT TOP 1 s_int FROM w_matrix WHERE id IN (2, 3)",
         {"postgres": "LENGTH(CAST(s_int AS TEXT)) > 5", "oracle": "LENGTH(TO_CHAR(S_INT)) > 5"}),
    )
    for text, wants in tops:
        for target in TARGETS:
            result = tr(text, target)
            check("%s .. (TOP, no ORDER BY of a converted value) converts each value, no boundary, on "
                  "%s" % (text[:80], target), result.ok and "wb_" not in sql_of(result) and wants[target] in
                  sql_of(result), result.refusal or result.sql)
        result = tr("INSERT INTO w_bag (t_vc5) SELECT 1 UNION ALL (SELECT TOP 1 s_int AS k FROM w_matrix WHERE id IN "
                    "(2, 3) ORDER BY k)", target)
        check("a branch TOP .. ORDER BY of a converted alias gets the boundary on %s" % target,
              result.ok and "wb_" in sql_of(result) and re.search(r"(?i)ORDER BY k NULLS FIRST", sql_of(result)),
              result.refusal or result.sql)

    def parsed(text):
        return sqlglot.parse_one(text, read=tsql_dialects.TsqlX)
    for text in ("SELECT 1 AS k, 0.50 AS v UNION ALL SELECT 2, 0.25 UNION ALL SELECT 3, 0.75 ORDER BY v",
                 "SELECT 1 AS k, 0.50 AS v UNION ALL (SELECT 2, 0.25 UNION ALL SELECT 3, 0.75) ORDER BY v"):
        leaves, merged_rows, named = tsql_expr._coverage_leaves(parsed(text))
        check("the coverage leaves of %s are left first and ORDER BY v names position 2" % text,
              [leaf.expressions[0].sql(dialect="tsql") for leaf in leaves] == ["1 AS k", "2", "3"]
              and not merged_rows and named == {1}, ([leaf.sql(dialect="tsql") for leaf in leaves], named))
    leaves, merged_rows, named = tsql_expr._coverage_leaves(parsed("SELECT TOP 1 9, '2030-05-01' FROM w_matrix ORDER "
                                                                   "BY id"))
    check("a TOP alone does not merge the rows for the coverage check", not merged_rows and not named,
          (merged_rows, named))
    boundary = tsql_expr._write_boundary
    tsql_expr._write_boundary = lambda insert, rc: False
    try:
        for text in ("INSERT INTO w_matrix (id, t_vc40) SELECT 1 AS k, 0.50 AS v UNION ALL SELECT 2, 0.25 UNION ALL "
                     "SELECT 3, 0.75 ORDER BY v", "INSERT INTO w_bag (t_vc40) SELECT s_dec FROM w_matrix UNION SELECT "
                     "0.50", "INSERT INTO w_bag (t_vc5) SELECT TOP 1 s_int AS k FROM w_matrix ORDER BY k"):
            for target in TARGETS:
                result = tr(text, target)
                check("without the boundary, %s .. is refused by the coverage check on %s"
                      % (text[:70], target), coverage_refusal(result), result.refusal or result.sql)
    finally:
        tsql_expr._write_boundary = boundary


def union_type_checks(tsql, schemas):
    """Checks of the build. Rows and
    branches get the union type before the set operation or the multi-row write where SQL Server changes the value
    (decimal(38,2) UNION decimal(38,1) is decimal(38,1): one row 1.1; 1.5 of decimal(38,1) UNION ALL decimal(38,0) is 2
    in int and 2.000 in decimal; under DATEFORMAT dmy a text next to a date in VALUES rows is the date of the text).
    a bare ORDER BY name keeps its T-SQL binding when Q09 puts the column-list names on the projections (Oracle).
    a random value copied next to random values that a fold drops is refused. A NULL position of the C1
    boundary is a bare NULL in the outer select (PostgreSQL types a derived NULL as text). 3a: the final tree
    is checked slot by slot. 3c: NEXT VALUE FOR into a narrower int column has its range checked (Oracle) or is
    refused (PostgreSQL tinyint). 3d: a datetime2(7) value into datetime2(6) rounds (.1234567 is .123457). The
    long text chains translate in 300 ms or less."""
    import time
    dml = {t: schemas[("fixture", "dml", t)] for t in TARGETS}
    sql_of = lambda result: " ".join((result.sql or "").split())  # noqa: E731

    def tr(text, target, mode="write"):
        return tsql.translate(text, tsql.Context(target, mode, dml[target], tsql.Options()))

    dec = {"postgres": "DECIMAL", "oracle": "NUMBER"}
    union = [("INSERT INTO w_bag (t_vc40) SELECT CAST(1.11 AS decimal(38,2)) %s SELECT CAST(1.1 AS decimal(38,1))"
              % op, "write") for op in ("UNION", "INTERSECT", "EXCEPT")]
    union += [("INSERT INTO w_bag (t_vc40) SELECT DISTINCT x.v FROM (SELECT CAST(1.11 AS decimal(38,2)) AS v UNION "
               "ALL SELECT CAST(1.1 AS decimal(38,1))) AS x", "write"),
              ("INSERT INTO w_bag (t_int) SELECT CAST(1.11 AS decimal(38,2)) UNION SELECT CAST(1.1 AS decimal(38,1))",
               "write"),
              ("SELECT CAST(1.11 AS decimal(38,2)) AS v UNION SELECT CAST(1.1 AS decimal(38,1))", "read")]
    for text, mode in union:
        for target in TARGETS:
            result = tr(text, target, mode)
            want = "CAST(CAST(1.11 AS %s(38, 2)) AS %s(38, 1))" % (dec[target], dec[target])
            check("the decimal(38,2) branch of %s .. is cast to the union type decimal(38,1) on %s"
                  % (text[:70], target), result.ok and want in sql_of(result), sql_of(result) or result.refusal)
    for text, want in (("INSERT INTO w_bag (t_int) SELECT CAST(1.5 AS decimal(38,1)) UNION ALL SELECT CAST(7 AS "
                        "decimal(38,0))", "CAST(CAST(1.5 AS %s(38, 1)) AS %s(38, 0))"),
                       ("INSERT INTO w_bag (t_dec) SELECT CAST(1.5 AS decimal(3,2)) UNION ALL SELECT CAST(7 AS "
                        "decimal(38,0))", "CAST(CAST(1.5 AS %s(3, 2)) AS %s(38, 0))"),
                       ("INSERT INTO w_bag (t_dec) VALUES (CAST(1.5 AS decimal(3,2))), (CAST(7 AS decimal(38,0)))",
                        "CAST(CAST(1.5 AS %s(3, 2)) AS %s(38, 0))")):
        for target in TARGETS:
            result = tr(text, target)
            check("3b: %s .. converts each row to the union type decimal(38,0) first on %s" % (text[:70], target),
                  result.ok and want % (dec[target], dec[target]) in sql_of(result), sql_of(result) or result.refusal)
    for text in ("SET DATEFORMAT dmy; INSERT INTO w_bag (t_dtm) VALUES ('2030-05-01'), (CAST('2030-06-01' AS date))",
                 "SET DATEFORMAT dmy; INSERT INTO w_bag (t_dtm) SELECT '2030-05-01' UNION ALL SELECT CAST('2030-06-01' "
                 "AS date)"):
        for target in TARGETS:
            result = tr(text, target)
            check("3b: %s .. reads the text as the union type date (2030-05-01) on %s" % (text[20:90], target),
                  result.ok and "2030-05-01" in sql_of(result) and "2030-01-05" not in sql_of(result),
                  sql_of(result) or result.refusal)

    for text, want, mode in (
            ("INSERT INTO w_bag (t_vc40, t_vc5) SELECT TOP 1 x.w2_, x.w1_ FROM (SELECT 9 AS w1_, 10 AS w2_ UNION ALL "
             "SELECT 10, 9) AS x ORDER BY w1_", "ORDER BY x.w1_", "write"),
            ("INSERT INTO w_bag (t_vc40) SELECT d.v FROM (SELECT TOP 1 -x.v FROM (SELECT 9 AS v UNION ALL SELECT 10) "
             "AS x ORDER BY v) AS d(v)", "ORDER BY x.v", "write"),
            ("INSERT INTO w_bag (t_vc40) SELECT d.v FROM (SELECT TOP 1 x.a FROM (SELECT 9 AS a, 2 AS v UNION ALL "
             "SELECT 10, 1) AS x ORDER BY v) AS d(v)", "ORDER BY x.v", "write"),
            ("INSERT INTO w_bag (t_vc40) SELECT x.a FROM (SELECT 9 AS a) AS x UNION SELECT 10 ORDER BY a OFFSET 0 "
             "ROWS FETCH NEXT 1 ROWS ONLY", "ORDER BY w1_", "write"),
            ("SELECT d.v FROM (SELECT TOP 1 -x.v FROM (SELECT 9 AS v UNION ALL SELECT 10) AS x ORDER BY v) AS d(v)",
             "ORDER BY x.v", "read")):
        result = tr(text, "oracle", mode)
        check("the ORDER BY name of %s .. keeps its T-SQL binding on oracle (%s)" % (text[:70], want),
              result.ok and want in sql_of(result), sql_of(result) or result.refusal)

    randoms = (("UPDATE w_matrix SET t_ti = RAND() * 1000, t_vc40 = REPLICATE(CONCAT(RAND(), RAND(), RAND()), -1) "
                "WHERE id = 1", TARGETS),
               ("UPDATE w_matrix SET t_ti = RAND() * 1000 WHERE id = 1 AND REPLICATE(CONCAT(NEWID(), NEWID(), NEWID()), "
                "-1) IS NULL", TARGETS),
               ("UPDATE w_matrix SET t_ti = RAND() * 1000, t_vc40 = CAST(RAND() AS varchar(20)) + CAST(RAND() AS "
                "varchar(20)) + CAST(RAND() AS varchar(20)) + NULL WHERE id = 1", TARGETS),
               ("UPDATE w_matrix SET t_bit = RAND(), t_vc40 = CAST(NEWID() AS varchar(36)) + NULL WHERE id = 1",
                ("oracle",)),
               ("UPDATE w_matrix SET t_si = RAND() * 100000, t_vc40 = REPLICATE(CONCAT(RAND(), RAND(), RAND()), -1) "
                "WHERE id = 1", ("oracle",)))
    for text, targets in randoms:
        for target in targets:
            result = tr(text, target)
            check("%s .. is refused (a copied random value) on %s" % (text[:70], target),
                  not result.ok and result.refusal.id == "R25", sql_of(result) or result.refusal.message[:120])

    for text in ("INSERT INTO w_bag (t_si, t_int) SELECT NULL AS a, s_dec AS b FROM w_matrix ORDER BY b",
                 "INSERT INTO w_bag (t_si, t_int) SELECT NULL, s_dec FROM w_matrix ORDER BY 2",
                 "INSERT INTO w_bag (t_date, t_int) SELECT TOP 1 NULL, x.v AS k FROM (SELECT 2.7 AS v) x ORDER BY k",
                 "INSERT INTO w_bag (t_si, t_int) SELECT DISTINCT NULL, s_dec FROM w_matrix",
                 "INSERT INTO w_bag (t_bit, t_int) SELECT NULL, 2.7 UNION SELECT NULL, 3.2"):
        for target in TARGETS:
            result = tr(text, target)
            out = sql_of(result)
            check("the NULL position of %s .. is a bare NULL in the outer select on %s" % (text[:70], target),
                  result.ok and "SELECT NULL, " in out and "wb_.w1_," not in out.split(" FROM ", 1)[0],
                  out or result.refusal)

    for text, targets, want in (
            ("UPDATE w_matrix SET t_ti = NEXT VALUE FOR seq_dml WHERE id = 1", ("oracle",), "BETWEEN 0 AND 255"),
            ("INSERT INTO m_target (id, val, qty) VALUES (NEXT VALUE FOR seq_dml, 'x', 1)", ("oracle",),
             "BETWEEN -2147483648 AND 2147483647"),
            ("INSERT INTO m_target (id, val, qty) VALUES (NEXT VALUE FOR seq_dml, 'x', 1), (NEXT VALUE FOR seq_dml, "
             "'y', 2)", ("oracle",), "BETWEEN -2147483648 AND 2147483647"),
            ("INSERT INTO m_target (id, val, qty) VALUES (NEXT VALUE FOR seq_dml, 'x', 1)", ("postgres",),
             "CAST(NEXTVAL('seq_dml') AS INT)")):
        for target in targets:
            result = tr(text, target)
            check("3c: %s .. checks the range of the sequence value on %s" % (text[:70], target),
                  result.ok and want in sql_of(result), sql_of(result) or result.refusal)
    result = tr("UPDATE w_matrix SET t_ti = NEXT VALUE FOR seq_dml WHERE id = 1", "postgres")
    check("3c: NEXT VALUE FOR into tinyint is refused on postgres (nextval() would be called four times)",
          not result.ok and result.refusal.id == "R25", sql_of(result))

    for text in ("DECLARE @v datetime2(7) = '2024-02-29 13:45:10.1234567'; UPDATE w_matrix SET t_dt2 = @v WHERE id = 1",
                 "UPDATE w_matrix SET t_dt2 = CAST('2024-02-29 13:45:10.1234567' AS datetime2(7)) WHERE id = 1",
                 "INSERT INTO w_bag (t_dt2) SELECT CAST('2024-02-29 13:45:10.1234567' AS datetime2(7))"):
        for target in TARGETS:
            result = tr(text, target)
            check("3d: %s .. rounds to .123457 in datetime2(6) on %s" % (text[:70], target),
                  result.ok and "13:45:10.123457'" in sql_of(result), sql_of(result) or result.refusal)
    for target in TARGETS:
        result = tr("DECLARE @v datetime2(7) = '2024-02-29 23:59:59.9999999'; SELECT CAST(@v AS datetime2(6)) AS a",
                    target, "read")
        check("3d: CAST of datetime2(7) 23:59:59.9999999 AS datetime2(6) is the next day on %s" % target,
              result.ok and "2024-03-01 00:00:00'" in sql_of(result), sql_of(result) or result.refusal)

    chains = (("UPDATE w_matrix SET t_vc40 = s_vc" + " + s_vc" * 79 + " WHERE id = 1", "write"),
              ("UPDATE w_matrix SET t_vc40 = " + " + ',' + ".join(["ISNULL(s_vc,'')"] * 40) + " WHERE id = 1", "write"),
              ("SELECT " + " + ',' + ".join(["ISNULL(s_vc,'')"] * 40) + " FROM w_matrix", "read"))
    for text, mode in chains:
        for target in TARGETS:
            tr(text, target, mode)
            best = None
            for _ in range(3):
                start = time.perf_counter()
                result = tr(text, target, mode)
                spent = (time.perf_counter() - start) * 1000
                best = spent if best is None else min(best, spent)
            name = "%s (%d characters, %s) translates in 300 ms or less on %s (%.0f ms)" % (
                text[:40], len(text), mode, target, best)
            check(name, result.ok and time_limits.within(name, best, 300), result.refusal)
    from tsql_translator import tsql_expr
    typed = tsql_expr.sql_type
    calls = [0]

    def counted(*args, **kwargs):
        calls[0] += 1
        return typed(*args, **kwargs)
    for target in TARGETS:
        calls[0] = 0
        tsql_expr.sql_type = counted
        try:
            tr(chains[0][0], target)
        finally:
            tsql_expr.sql_type = typed
        check("one translation of the 80-term text chain makes at most 20000 sql_type calls on %s (%d; the "
              "rules typed each operand subtree up to three times: 44485)" % (target, calls[0]), calls[0] <= 20000)


def reported_checks(tsql, tr, schemas):
    """Each check failed before its fix.
    The SQL Server results in the names were measured on SQL Server 2022 CU26 of the probe; the engine proof of each
    item is in the corpus (tools/tsql_finish_cases.json)."""
    from tsql_translator import tsql_base
    from tsql_translator import tsql_dialects

    def sql_of(result):
        return " ".join((result.sql or "").split())

    def refused(result, rid):
        return not result.ok and result.refusal.id == rid

    def no_q03(text, target):
        return tsql.translate(text, tsql.Context(target, "read", schemas[("fixture", "select", target)],
                                                 tsql.Options()), _disabled=frozenset({"Q03"}))

    rc = tsql_base.RuleContext("oracle", "read", tsql.Options(), None, frozenset())

    def splits(text):
        try:
            return tsql.statement_splits(tsql_dialects.TsqlX().tokenize(text), rc)
        except tsql_base.RefuseError as exc:  # a FAIL line, not a stop of the checks (the negative control of C3)
            return "refused %s: %s" % (exc.id, exc.message)

    # a join hint (INNER MERGE JOIN) and TOP .. WITH TIES (expr) are not the start of a statement (B12)
    for hint in ("INNER MERGE", "LEFT MERGE", "INNER HASH", "INNER LOOP"):
        result = tr("SELECT c.customer_id FROM customers c %s JOIN orders o ON o.customer_id = c.customer_id" % hint)
        check("%s JOIN translates without the hint (W04)" % hint,
              result.ok and "MERGE" not in sql_of(result) and "W04" in {n.id for n in result.warnings},
              result.refusal or result.sql)
    for text in ("SELECT TOP 5 WITH TIES (a) FROM t ORDER BY a", "SELECT a FROM t\nINNER MERGE JOIN u ON u.a = t.a",
                 "SELECT a FROM t GROUP BY a WITH ROLLUP"):
        check("%r gives no split" % text, splits(text) == [], splits(text))
    result = no_q03("SELECT TOP 5 WITH TIES (order_id) FROM orders ORDER BY order_id", "oracle")
    check("TOP 5 WITH TIES (expr) is not refused as two statements",
          result.ok or "end each statement" not in result.refusal.message, result.refusal or result.sql)

    # B11 ends at a B12 split (COMMIT, USE on the next line), as with ;
    for text, want in (("BEGIN TRAN\nUPDATE products SET qty_on_hand += 1 WHERE product_id = 1\nCOMMIT",
                        "ELSE QTY_ON_HAND + ( 1 ) END WHERE"),
                       ("BEGIN TRAN\nUPDATE products SET qty_on_hand += 1\nCOMMIT", "ELSE QTY_ON_HAND + ( 1 ) END")):
        result = tr(text, mode="write")
        check("%r translates like the text with ;" % text.replace("\n", " / "),
              result.ok and want in sql_of(result) and "COMMIT" not in sql_of(result), result.refusal or result.sql)
    result = tr("DECLARE @x int = 1\nSET @x += 1\nSELECT order_id FROM orders WHERE order_id = @x")
    check("SET @x += 1 on its own line ends at the next statement",
          result.ok and "ORDER_ID = 2" in sql_of(result), result.refusal or result.sql)

    # INSERT .. DEFAULT VALUES ends the INSERT (a statement on the next line is a new statement)
    check("INSERT .. DEFAULT VALUES then SELECT on the next line gives one split",
          len(splits("INSERT INTO t DEFAULT VALUES\nSELECT a FROM t")) == 1, splits("INSERT INTO t DEFAULT VALUES\nSELECT a"))
    check("INSERT .. VALUES with its row list on the next line gives no split",
          splits("INSERT INTO t VALUES\n(1)") == [], splits("INSERT INTO t VALUES\n(1)"))
    result = tr("INSERT INTO orders DEFAULT VALUES\nSELECT order_id FROM orders", mode="write")
    check("INSERT .. DEFAULT VALUES then SELECT is two statements (R01)", refused(result, "R01"),
          result.refusal or result.sql)

    # SET options that change no result are removed in Read with W29 (named); R24 in Write; R24 names the option
    plain = sql_of(tr("SELECT order_id FROM orders WHERE order_id = 1"))
    for option in ("STATISTICS IO ON", "STATISTICS TIME OFF", "STATISTICS XML ON", "STATISTICS PROFILE ON",
                   "STATISTICS IO, TIME ON", "NUMERIC_ROUNDABORT OFF", "ARITHIGNORE ON", "DEADLOCK_PRIORITY LOW",
                   "DEADLOCK_PRIORITY -5", "CURSOR_CLOSE_ON_COMMIT OFF", "FORCEPLAN OFF", "QUERY_GOVERNOR_COST_LIMIT 0",
                   "CONTEXT_INFO 0x01", "ANSI_WARNINGS OFF"):
        for sep in (";", "\n"):
            result = tr("SET %s%s SELECT order_id FROM orders WHERE order_id = 1" % (option, sep))
            note = [n.text for n in result.warnings if n.id == "W29"]
            check("SET %s%s in Read is removed with W29 that names it" % (option, " (own line)" if sep ==
                                                                                       "\n" else ""),
                  result.ok and sql_of(result) == plain and note and option.split()[0] in note[0],
                  result.refusal or (result.sql, note))
        result = tr("SET %s; UPDATE orders SET status = 'x' WHERE order_id = 1" % option, mode="write")
        check("SET %s in Write is R24 that names the option" % option,
              refused(result, "R24") and option.split()[0].rstrip(",") in result.refusal.message,
              result.refusal or result.sql)
    for option in ("NUMERIC_ROUNDABORT ON", "QUERY_GOVERNOR_COST_LIMIT 5", "FORCEPLAN ON", "CURSOR_CLOSE_ON_COMMIT ON",
                   "NOEXEC ON", "PARSEONLY ON", "FMTONLY ON", "SHOWPLAN_XML ON", "IMPLICIT_TRANSACTIONS ON",
                   "ANSI_DEFAULTS ON", "FOO ON", "DATEFORMAT xyz"):
        result = tr("SET %s; SELECT order_id FROM orders WHERE order_id = 1" % option)
        check("SET %s in Read is R24 that names the option, with a line and a column" % option,
              refused(result, "R24") and option.split()[0] in result.refusal.message and result.refusal.line == 1
              and result.refusal.col is not None, result.refusal or result.sql)

    # V01 converts every value to the declared type: a subquery, a SELECT assignment and another variable too
    for target in ("oracle", "postgres"):
        date_form = "TRUNC(( SELECT MAX(DT) FROM CALENDAR ))" if target == "oracle" else \
            "CAST(( SELECT MAX(dt) FROM calendar ) AS DATE)"
        for text in ("DECLARE @d DATE = (SELECT MAX(dt) FROM calendar); SELECT label FROM calendar WHERE dt > @d",
                     "DECLARE @d DATE; SET @d = (SELECT MAX(dt) FROM calendar); SELECT label FROM calendar WHERE dt > @d",
                     "DECLARE @d DATE; SELECT @d = MAX(dt) FROM calendar; SELECT label FROM calendar WHERE dt > @d"):
            result = tr(text, target=target)
            check("%s drops the time on %s (%s)" % (text.split(";")[0] if "SELECT @d" not in text
                                                                else "SELECT @d = MAX(dt)", target, date_form),
                  result.ok and date_form.lower() in sql_of(result).lower(), result.refusal or result.sql)
        result = tr("DECLARE @e DATETIME = '2024-12-25 19:00:00'; DECLARE @d DATE = @e; SELECT label FROM calendar "
                    "WHERE dt > @d", target=target)
        check("a date variable copied from a datetime variable drops the time (2024-12-25) on %s" % target,
              result.ok and re.search(r"DATE '2024-12-25'|TRUNC\(TO_DATE\('2024-12-25 19:00:00'", sql_of(result)),
              result.refusal or result.sql)
        # the property is the conversion (TRUNC and an integer cast, SUBSTR to the length, a CHAR cast), not the type
        # spelling: Oracle writes the int cast as NUMBER(10) under the range guard and CHAR(n CHAR); the AVG of a
        # decimal is AVG truncated to its SQL Server scale; SQRT and EXP take the float of
        # an exact argument, with the float exit guard on Oracle
        int_cast = r"AS (INT|NUMBER\(10\))\)"
        for decl, want in (("INT = (SELECT AVG(unit_price) FROM products)",
                            r"CAST\(TRUNC\(\( SELECT (TRUNC\()?AVG\(" if target == "postgres"
                            else r"CAST\(TRUNC\(v01_g1\.v01_x\) " + int_cast),
                           ("INT = SQRT(15)", r"CAST\(TRUNC\(.*SQRT\((TO_BINARY_DOUBLE\(15\)|CAST\(15 AS DOUBLE "
                            r"PRECISION\))\).*\) " + int_cast),
                           ("INT = EXP(1.9)", r"CAST\(TRUNC\(.*EXP\("),
                           # COUNT is bigint on PostgreSQL, so the int variable gets CAST(.. AS INT)
                           ("INT = (SELECT COUNT(*) FROM orders)", r"CAST\(\( SELECT COUNT\(\*\) FROM"
                            if target == "postgres" else r"SELECT \( SELECT COUNT\(\*\) FROM"),
                           ("VARCHAR(3) = (SELECT sku FROM products WHERE product_id = 1)",
                            r"SUBSTR\(\( SELECT .*, 1, 3\)"),
                           ("NVARCHAR(2) = (SELECT name FROM products WHERE product_id = 1)", r", 1, 2\)"),
                           ("VARCHAR = (SELECT sku FROM products WHERE product_id = 1)", r", 1, 1\)"),
                           ("CHAR(4) = (SELECT sku FROM products WHERE product_id = 1)", r"AS CHAR\(4( CHAR)?\)\)")):
            result = tr("DECLARE @v %s; SELECT @v AS v FROM orders WHERE order_id = 1001" % decl, target=target)
            check("DECLARE @v %s gives %s on %s" % (decl, want, target),
                  result.ok and re.search(want, sql_of(result), re.I), result.refusal or result.sql)
    # (V01 table): money and decimal get CAST(x AS NUMBER(p, s)) (never CAST AS MONEY: ORA-00902); a
    # datetime value into a datetime variable keeps its value
    for decl, want in (("MONEY; SELECT @v = MAX(credit_limit) FROM customers", "AS NUMBER(19, 4))"),
                       ("DECIMAL(12,2) = (SELECT MAX(unit_price) FROM products)", "AS NUMBER(12, 2))"),
                       ("DATETIME = (SELECT MAX(dt) FROM calendar)", "SELECT ( SELECT MAX(DT) FROM CALENDAR ) AS")):
        result = tr("DECLARE @v %s; SELECT @v AS v FROM orders WHERE order_id = 1001" % decl)
        check("DECLARE @v %s gives %s" % (decl, want),
              result.ok and want in sql_of(result) and "MONEY" not in sql_of(result), result.refusal or result.sql)
    result = tr("DECLARE @n INT; SELECT @n = AVG(unit_price) FROM products; SELECT @n AS n FROM orders")
    check("SELECT @n = AVG(..) into an int truncates",
          result.ok and re.search(r"CAST\(TRUNC\(v01_g1\.v01_x\) AS (INT|NUMBER\(10\))\)", sql_of(result))
          and sql_of(result).count("AVG(UNIT_PRICE") == 1, result.refusal or result.sql)
    for decl in ("INT = (SELECT code FROM customers WHERE customer_id = 1)",
                 "INT = (SELECT created_at FROM customers WHERE customer_id = 1)",
                 "VARCHAR(5) = (SELECT credit_limit FROM customers WHERE customer_id = 1)",
                 "VARCHAR(30) = (SELECT created_at FROM customers WHERE customer_id = 1)",
                 "VARCHAR(5) = (SELECT customer_id FROM customers WHERE customer_id = 1)"):
        result = tr("DECLARE @v %s; SELECT @v AS v FROM orders WHERE order_id = 1001" % decl)
        check("DECLARE @v %s is R25 (SQL Server converts that type with its own rules)" % decl,
              refused(result, "R25") and "a variable of type" in result.refusal.message,
              result.refusal or result.sql)

    # '' never gives a silent difference (SQL Server 2022 results in the labels)
    def w01(result):
        return "W01" in {n.id for n in result.warnings}

    for target in ("oracle", "postgres"):
        for text, want in (("DECLARE @f VARCHAR(10) = ''; SELECT order_id FROM orders WHERE (@f = '' OR order_id = "
                            "1)", "( 1 = 1 OR"),
                           ("DECLARE @f VARCHAR(10) = 'PAID'; SELECT order_id FROM orders WHERE (@f = '' OR status = @f)",
                            "( 1 = 0 OR"),
                           ("SELECT order_id FROM orders WHERE '' = '   '", "WHERE 1 = 1"),
                           ("SELECT order_id FROM orders WHERE 'PAID' <> ''", "WHERE 1 = 1"),
                           ("SELECT order_id FROM orders WHERE '   ' <> N''", "WHERE 1 = 0"),
                           ("SELECT order_id FROM orders WHERE '' < 'a'", "WHERE 1 = 1"),
                           ("SELECT order_id FROM orders WHERE CHAR(9) + 'x' < ''", None),
                           # a number constant is in its typed row: the blank text is its 0
                           ("SELECT order_id FROM orders WHERE 0 = '  ' AND 5 > ''", "WHERE 0 = 0 AND 5 > 0"),
                           ("DECLARE @f VARCHAR(5) = ''; SELECT order_id FROM orders WHERE @f IN ('', 'ALL')",
                            "WHERE 1 = 1"),
                           ("DECLARE @f VARCHAR(5) = ''; SELECT order_id FROM orders WHERE @f NOT IN ('A', 'B')",
                            "WHERE NOT 1 = 0"),
                           ("DECLARE @f VARCHAR(5) = 'ALL'; SELECT order_id FROM orders WHERE @f IN ('', 'ALL')",
                            "'ALL' IN ('ALL')")):
            result = tr(text, target=target)
            if want is None:  # a text of a control character: not a constant text, so not folded
                continue
            check("%s gives %s on %s (no W01)" % (text.split("WHERE ")[-1], want, target),
                  result.ok and want in sql_of(result) and not w01(result), result.refusal or result.sql)
        result = tr("DECLARE @f VARCHAR(10); SELECT order_id FROM orders WHERE (@f IS NULL OR @f = '' OR "
                    "status = @f)", target=target)
        check("an unset variable compared with '' is UNKNOWN on both engines: kept, not refused, no W01 "
              "on %s" % target, result.ok and "AS VARCHAR" in sql_of(result).upper()
              and re.search(r"= '\s?'", sql_of(result)) and not w01(result), result.refusal or result.sql)
        result = tr("SELECT product_id, ISNULL(parent_id, '') AS p FROM products WHERE ISNULL(parent_id, '') = ''",
                    target=target)
        check("ISNULL(int_col, '') reads '' as 0 on %s" % target, result.ok and
              re.search(r"COALESCE\(PARENT_ID, 0\) AS .* = 0$", sql_of(result), re.I), result.refusal or result.sql)
        for text in ("SELECT product_id FROM products WHERE 1.5 = ''",
                     "SELECT product_id FROM products WHERE unit_price = ''"):
            result = tr(text, target=target)
            check("%s is R25 on %s (SQL Server Msg 8114)" % (text.split("WHERE ")[-1], target),
                  refused(result, "R25"), result.refusal or result.sql)
    blank = "( LENGTH(STATUS) > 0 AND RTRIM(STATUS) IS NULL )"
    # the L06 part of each row is pinned; the other part (STATUS IN ('PAID'), STATUS <= 'M') is the text rule's (T02
    # of rule group T4), so the check asks only that it stays a comparison with the same constant
    for text, want, warns in (
            ("status NOT IN ('', 'PAID')", re.compile(r"NOT \( %s OR .*\bIN \('PAID'\) \)" % re.escape(blank)),
             True),
            ("status IN ('')", "WHERE %s" % blank, True),
            ("NULLIF(status, '') IS NULL", "CASE WHEN %s THEN NULL ELSE STATUS END IS NULL" % blank, False),
            ("status > ''", "STATUS > RPAD(' ', LENGTH(STATUS))", True),
            ("NOT (status <= '')", "NOT ( STATUS <= RPAD(' ', LENGTH(STATUS)) )", True),
            ("ISNULL(status, '') >= ''", "( STATUS IS NULL OR STATUS >= RPAD(' ', LENGTH(STATUS)) )", False),
            ("ISNULL(status, '') < ''", "( NOT STATUS IS NULL AND STATUS < RPAD(' ', LENGTH(STATUS)) )", False),
            ("status BETWEEN '' AND 'M'",
             re.compile(r"\( STATUS >= RPAD\(' ', LENGTH\(STATUS\)\) AND .*<= (NLSSORT\()?'M'"), True),
            ("REPLACE(status, ' ', '') = ''", "WHERE %s" % blank, True),
            ("REPLACE(LTRIM(status), '  ', '') <> ''", "WHERE NOT %s" % blank, True),
            ("ISNULL(SUBSTRING(status, 1, 2), '') = ''", "RTRIM(SUBSTR(STATUS, 1, 2)) IS NULL", False),
            ("customer_id IN ('', 3)", "CUSTOMER_ID IN (0, 3)", False),
            ("NULLIF(customer_id, '') IS NULL", "NULLIF(CUSTOMER_ID, 0) IS NULL", False)):
        result = tr("SELECT order_id FROM orders WHERE " + text)
        found = want.search(sql_of(result)) if isinstance(want, re.Pattern) else want in sql_of(result)
        check("%s on Oracle is %s (%s)" % (text, getattr(want, "pattern", want),
                                                     "W01" if warns else "exact: no W01"),
              result.ok and found and w01(result) == warns, result.refusal or result.sql)
    for text in ("LEFT(status, 1) = ''", "LEFT(status, 1) IN ('', 'P')", "LEFT(status, 1) > ''",
                 "CAST(customer_id AS VARCHAR(10)) = ''", "COALESCE(status, order_no, '') = ''"):
        result = tr("SELECT order_id FROM orders WHERE " + text)
        check("%s on Oracle is R25 (another expression compared with '')" % text, refused(result, "R25")
              and "compared with ''" in result.refusal.message, result.refusal or result.sql)
    result = tr("SELECT CASE '' WHEN '' THEN 1 ELSE 0 END AS k FROM orders")
    check("CASE '' WHEN '' (a constant subject) is folded on Oracle",
          result.ok and "CASE WHEN 1 = 1 THEN" in sql_of(result), result.refusal or result.sql)

    # C10: N'..' stays next to an NCHAR / NVARCHAR2 column of the catalogue (ORA-12704 for a VARCHAR2 literal, measured
    # on XE 18c), and when the user asks (nchar_keep), also for a text that fits the character set
    query_ora = schemas[("fixture", "query", "oracle")]
    for text in ("CASE WHEN id = 1 THEN n ELSE N'-' END", "CASE n WHEN N'x' THEN n ELSE N'-' END",
                 "COALESCE(n, N'-')", "ISNULL(n, N'-')"):
        result = tr("SELECT id, %s AS k FROM blank_vals" % text, schema=query_ora, charset="WE8MSWIN1252")
        check("C10: %s keeps N'-' next to the NVARCHAR2 column" % text,
              result.ok and "N'-'" in sql_of(result), result.refusal or result.sql)
    result = tr("SELECT n AS k FROM blank_vals UNION ALL SELECT s FROM blank_vals UNION SELECT N'-' FROM blank_vals",
                schema=query_ora, charset="WE8MSWIN1252")
    check("C10: a UNION branch keeps N'-' when a partner is an NVARCHAR2 column", result.ok
          and "N'-'" in sql_of(result), result.refusal or result.sql)
    result = tr("SELECT CASE WHEN id = 1 THEN s ELSE N'-' END AS k FROM blank_vals", schema=query_ora,
                charset="WE8MSWIN1252")
    check("C10: next to a VARCHAR2 column the fitting N'-' is still dropped", result.ok
          and "N'-'" not in sql_of(result), result.refusal or result.sql)
    for charset in ("AL32UTF8", "WE8MSWIN1252", "unknown"):
        result = tr("SELECT customer_id FROM customers WHERE code = N'abc'", nchar_keep=True, charset=charset)
        check("C10: the user option nchar_keep keeps the fitting N'abc' on %s" % charset,
              result.ok and re.search(r"(?<![A-Za-z0-9_$#'])N'abc'", sql_of(result), re.I),
              result.refusal or result.sql)
    result = tr("SELECT customer_id FROM customers WHERE code = N'abc'", target="postgres", nchar_keep=True)
    check("C10: PostgreSQL drops N also with nchar_keep", result.ok and "N'" not in sql_of(result),
          result.refusal or result.sql)

    # C11: a statement over a database link checks the N text against the link's character set too (LEMIM2 is
    # WE8ISO8859P1 on a linked database, the home WE8MSWIN1252, the euro sign not)
    subset = schemas[("oracle_subset", "schemas", "oracle")]
    for text, kept in (("N'\u20ac'", True), ("N'caf\u00e9'", False), ("N'abc'", False)):
        result = tr("SELECT COUNT(*) AS n FROM LEMIM2.ZUTA.TOAD_PLAN_TABLE a WHERE a.STATEMENT_ID = %s" % text,
                    schema=subset, charset="WE8MSWIN1252")
        shown = [n.text for n in result.warnings if n.id == "W28"]
        check("C11: %s over the link LEMIM2 %s" % (text, "keeps N with W28 that names the link" if kept
                                                          else "drops N"),
              result.ok and ((has_n_literal(result.sql) and shown and "LEMIM2" in shown[0]) if kept
                             else (not has_n_literal(result.sql) and not shown)), result.refusal or result.sql)
    result = tr("SELECT COUNT(*) AS n FROM V_KA_ZA_ZOB_GADI m WHERE m.KAMUM = N'\u20ac'", schema=subset,
                charset="WE8MSWIN1252")
    check("C11: a home synonym that reaches the link DEKOD2 counts as a link for N'..'",
          result.ok and has_n_literal(result.sql) and "DEKOD2" in " ".join(n.text for n in result.warnings),
          result.refusal or result.sql)

    # C12: the link count includes the links that a synonym of the catalogue reaches (OPEN_LINKS = 4)
    joins = ["LEMIM2.ZUTA.TOAD_PLAN_TABLE a", "KAPUK2.NUME.TOAD_PLAN_TABLE b ON b.ID = a.ID",
             "SENUN2.LARE.TOAD_PLAN_TABLE d ON d.ID = a.ID", "GIGOS.FES.TOAD_PLAN_TABLE e ON e.ID = a.ID"]
    for count in (3, 4):
        result = tr("SELECT COUNT(*) AS n FROM %s CROSS JOIN V_KA_ZA_ZOB_GADI m" % " JOIN ".join(joins[:count]),
                    schema=subset)
        check("C12: %d explicit links and a synonym to DEKOD2 %s" % (count, "translate" if count == 3
                                                                            else "are R25 (5 links)"),
              result.ok if count == 3 else (refused(result, "R25") and "DEKOD2" in result.refusal.message),
              result.refusal or result.sql)

    # C13: a binary literal converted to text is the text that SQL Server reads (measured on SQL Server 2022)
    for target in ("oracle", "postgres"):
        for text, want in (("CAST(0x41 AS varchar(10))", "'A'"), ("CAST(0x4100 AS nvarchar(10))", "'A'"),
                           ("CAST(0x414243 AS varchar(2))", "'AB'"), ("CAST(0x41 AS char(3))", "'A  '"),
                           ("CAST(0x80 AS varchar(1))", "'\u20ac'"), ("CAST(0x410042 AS nvarchar(10))", "'AB'"),
                           ("CONVERT(varchar(10), 0x41, 1)", "'0x41'"), ("CONVERT(varchar(10), 0x41, 2)", "'41'"),
                           ("CONVERT(varchar(10), 0x41)", "'A'"), ("CAST(0x4142 AS varchar(MAX))", "'AB'")):
            result = tr("SELECT %s AS t FROM orders" % text, target=target)
            check("C13: %s is %s on %s" % (text, want, target),
                  result.ok and ("%s AS " % want) in (result.sql or ""), result.refusal or result.sql)
        for text in ("CAST(0x41 AS text)", "CONVERT(varchar(10), 0x41, 3)", "CAST(0x00 AS varchar(3))",
                     "CAST(0x81 AS varchar(1))", "CAST(CAST(0x41 AS varbinary(4)) AS varchar(4))"):
            result = tr("SELECT %s AS t FROM orders" % text, target=target)
            check("C13: %s is R25 on %s" % (text, target), refused(result, "R25"), result.refusal or result.sql)

    # C14: the W01 text of a column of a table that is not in the schema (W19), and the line and column of the
    # V01 refusals (R25, R06, R50) and of the B4 R25
    result = tr("SELECT a FROM unknown_t WHERE name = ''")
    check("C14: W01 for a column of a table that is not in the schema says so (not 'not a stored column')",
          result.ok and any(n.id == "W01" and "not in the schema" in n.text for n in result.warnings)
          and not any("not a stored column" in n.text for n in result.warnings), result.refusal or result.warnings)
    result = tr("SELECT d.t FROM (SELECT LTRIM(code) AS t FROM customers) d WHERE d.t = ''")
    check("C14: W01 for a derived column still says 'not a stored column'",
          result.ok and any(n.id == "W01" and "not a stored column" in n.text for n in result.warnings),
          result.refusal or result.warnings)
    for text, rid, line, mode in (
            ("DECLARE @i INT = '12 3'; SELECT order_id FROM orders WHERE order_id = @i", "R25", 1, "read"),
            ("SELECT 1 AS a FROM orders;\nDECLARE @d DATETIME = '2024-01-31 10:00:00.1234'\nSELECT dt FROM calendar "
             "WHERE dt = @d", "R50", 2, "read"),
            #
            ("DECLARE @i INT;\nSET @i = '12 3'; SELECT order_id FROM orders WHERE order_id = @i", "R25", 2, "read"),
            ("DECLARE @c VARCHAR(20);\nSELECT @c = code FROM customers WHERE city = 'Ipoh'; SELECT @c AS c FROM orders",
             "R06", 2, "read"),
            ("DECLARE @v INT = 7;\nSELECT TOP 0 @v = 5; SELECT order_id FROM orders WHERE order_id = @v", "R25", 2,
             "read"),
            ("DECLARE @v INT = 7;\nSELECT @v = 5 HAVING 1 = 0; SELECT order_id FROM orders WHERE order_id = @v", "R25",
             2, "read"),
            ("DECLARE @n INT;\nSET @n = (SELECT COUNT(*) FROM orders); UPDATE products SET qty_on_hand = @n WHERE "
             "product_id = 1", "R06", 2, "write"),
            ("DECLARE @v INT = 7;\nSELECT @v = 5 WHERE 1 = 0; DELETE FROM orders WHERE order_id = @v", "R06", 2,
             "write")):
        result = tr(text, mode=mode)
        check("C14: %s gives %s at line %d with a column" % (text.split("\n")[-1][:40], rid, line),
              refused(result, rid) and result.refusal.line == line and result.refusal.col is not None,
              result.refusal or result.sql)

    # an aggregate or window function in SELECT @v = .. without FROM is refused (SQL Server: COUNT(*) is 1, and 0
    # with WHERE 1 = 0); a scalar subquery is not an aggregate of that SELECT
    for text in ("SELECT @v = COUNT(*)", "SELECT @v = COUNT(*) WHERE 1 = 0", "SELECT @v = MAX(5)",
                 "SELECT @v = ROW_NUMBER() OVER (ORDER BY (SELECT 1))"):
        result = tr("DECLARE @v INT = 7; %s; SELECT COUNT(*) AS n, @v AS v FROM orders" % text)
        check("%s without FROM is R25 with a line and a column" % text,
              refused(result, "R25") and "without FROM" in result.refusal.message and result.refusal.line == 1,
              result.refusal or result.sql)
    result = tr("DECLARE @v INT = 7; SELECT @v = (SELECT COUNT(*) FROM orders); SELECT @v AS v FROM customers")
    check("SELECT @v = (SELECT COUNT(*) FROM ..) without FROM is the scalar subquery",
          result.ok and "SELECT COUNT(*) FROM ORDERS" in sql_of(result), result.refusal or result.sql)

    # SQL Server reads at most 9 fraction digits of a datetime2 or date text (rounded half up), Msg 241 for more
    for decl, want in (("datetime2 = '2024-01-31 10:00:00.123456789'", "TIMESTAMP '2024-01-31 10:00:00.1234568'"),
                       ("datetime2 = '2024-01-31 23:59:59.99999999'", "TIMESTAMP '2024-02-01 00:00:00'"),
                       ("datetime2(3) = '2024-01-31 10:00:00.99950001'", "TIMESTAMP '2024-01-31 10:00:01'"),
                       ("date = '2024-01-31 10:00:00.123456789'", "DATE '2024-01-31'")):
        result = tr("DECLARE @d %s; SELECT dt FROM calendar WHERE dt < @d" % decl)
        check("DECLARE @d %s is %s" % (decl, want), result.ok and want in sql_of(result),
              result.refusal or result.sql)
    for decl in ("datetime2 = '2024-01-31 10:00:00.1234567890'", "date = '2024-01-31 10:00:00.1234567890'",
                 "datetime2(2) = '2024-01-31 10:00:00.1234567890123'"):
        result = tr("DECLARE @d %s; SELECT dt FROM calendar WHERE dt < @d" % decl)
        check("DECLARE @d %s is R50 (SQL Server Msg 241)" % decl, refused(result, "R50"),
              result.refusal or result.sql)

    # TOP n WITH TIES is never dropped (refused unless the query rule Q03 changed it; Q03 is off here)
    for target in ("oracle", "postgres"):
        result = no_q03("SELECT TOP 2 WITH TIES order_id FROM orders ORDER BY total_amount", target)
        check("TOP 2 WITH TIES without Q03 is R25 on %s, never FETCH FIRST 2 ROWS ONLY or LIMIT 2 WITH "
              "TIES" % target, refused(result, "R25") and "WITH TIES" in result.refusal.message,
              result.refusal or result.sql)


def float_constant_checks(tsql, tr, schemas):
    """An int / int division inside a float constant is an integer division first."""
    for target in TARGETS:
        for text, want in (("DECLARE @d decimal(5,2) = 7 / 2 + 1E0", "4.00"), ("DECLARE @b bit = 1 / 2 + 0E0", "0"),
                           ("DECLARE @i int = (7 / 2) * 1E0 * 1.9", "5"), ("DECLARE @i int = 7 / 2 * 1.5E0", "4")):
            result = tr(text + "; SELECT @%s AS v FROM orders WHERE order_id = 1001" % text.split("@")[1][0],
                        target=target)
            check("%s gives %s on %s" % (text, want, target),
                  result.ok and re.search(r"SELECT %s AS" % re.escape(want), " ".join((result.sql or "").split())),
                  result.refusal or result.sql)


VALUE_FORM_UNITS.append(float_constant_checks)


def review_checks(tsql, tr, fixture_ora, schemas):
    """Checks that each failed before their fix (the SQL Server
    results in the names were measured on SQL Server 2022 CU26 of the probe)."""
    Context, Options = tsql.Context, tsql.Options

    def sql_of(result):
        return " ".join((result.sql or "").split())

    # 1: the main statement reads the variables and settings of the statements before it only
    result = tr("DECLARE @id INT = 5; DELETE FROM orders WHERE order_id = @id; SET @id = 6", mode="write")
    check("review 1: SET @v after the main statement does not change it (SQL Server deletes row 5)",
          result.ok and re.search(r"ORDER_ID = 5\b", sql_of(result)), result.refusal or result.sql)
    result = tr("SELECT order_id FROM orders; SET ROWCOUNT 10")
    check("review 1: SET ROWCOUNT after the query does not limit it",
          result.ok and "FETCH" not in sql_of(result).upper(), result.refusal or result.sql)
    result = tr("SELECT order_id FROM orders WHERE order_id = @v; DECLARE @v INT = 1")
    check("review 1: a variable used before its DECLARE is R49 (Msg 137)",
          not result.ok and result.refusal.id == "R49", result.refusal or result.sql)
    result = tr("DECLARE @a INT = 1; DECLARE @a INT = 2; SELECT order_id FROM orders WHERE order_id = @a")
    check("review 1: a second DECLARE of one variable in a batch is R49 (Msg 134)",
          not result.ok and result.refusal.id == "R49" and "already been declared" in result.refusal.message,
          result.refusal or result.sql)
    result = tr("SELECT order_id FROM orders; USE probe_fixture")
    check("review 1: USE after the query does not move its tables to that database (no @LINK)",
          result.ok and "@" not in sql_of(result), result.refusal or result.sql)
    result = tr("USE probe_fixture; SELECT order_id FROM orders")
    check("review 1: USE before the query moves its tables to that database (the control of the check above)",
          result.ok and "@PROBE_FIXTURE" in sql_of(result), result.refusal or result.sql)
    result = tr("SET LANGUAGE british; DECLARE @d DATETIME = '2024-02-03'; SELECT dt FROM calendar WHERE dt = @d; "
                "SET LANGUAGE us_english")
    check("review 1+6: the DATEFORMAT of the main statement is the one before it (SQL Server 2024-03-02)",
          result.ok and "'2024-03-02" in sql_of(result), result.refusal or result.sql)

    # 3: B11 keeps the @ of a variable target
    result = tr("DECLARE @qty INT = 10; SET @qty += 5; SELECT product_id FROM products WHERE qty_on_hand > @qty")
    check("review 3: SET @v += n adds to the variable (SQL Server 15), not to a column named like it",
          result.ok and re.search(r"QTY_ON_HAND > 15\b", sql_of(result)), result.refusal or result.sql)
    from tsql_translator import tsql_base
    rc = tsql_base.RuleContext("oracle", "read", Options(), fixture_ora, frozenset())
    batches = tsql.prepass("DECLARE @q INT = 1;\nSET @q += 2\nSELECT @q AS q", rc)
    check("review 3: the B11 expression ends at the first word of a next statement without a semicolon",
          batches and re.search(r"SET @q = @q \+ \(2\);?\nSELECT", batches[0][0]), batches)

    # 4: an aggregate without GROUP BY and HAVING always assigns
    result = tr("DECLARE @n INT = -1; SELECT @n = COUNT(*) FROM orders WHERE 1 = 0; SELECT @n AS n")
    check("review 4: SELECT @v = COUNT(*) over no rows assigns 0 (no CASE WHEN EXISTS)",
          result.ok and "EXISTS" not in sql_of(result).upper() and "COUNT(*)" in sql_of(result),
          result.refusal or result.sql)
    result = tr("DECLARE @s DECIMAL(18,2) = 0; SELECT @s = SUM(total_amount) FROM orders WHERE 1 = 0; SELECT @s AS s")
    check("review 4: SELECT @v = SUM(..) over no rows assigns NULL (no earlier value 0.00)",
          result.ok and "EXISTS" not in sql_of(result).upper() and "0.00" not in sql_of(result),
          result.refusal or result.sql)
    result = tr("DECLARE @n INT = -1; SELECT @n = COUNT(*) FROM orders HAVING COUNT(*) > 100; SELECT @n AS n")
    check("review 4: with HAVING no row keeps the earlier value (SQL Server -1)",
          result.ok and "EXISTS" in sql_of(result).upper() and "ELSE -1" in sql_of(result),
          result.refusal or result.sql)
    result = tr("DECLARE @n INT = -1; SELECT @n = SUM(qty) OVER () FROM order_lines; SELECT @n AS n")
    check("review 4: a window function is not an aggregate of the SELECT (R06 without ORDER BY)",
          not result.ok and result.refusal.id == "R06", result.refusal or result.sql)

    # 5: L06 compares only, and with the type of the other side
    result = tr("UPDATE customers SET note = '' WHERE customer_id = 1", mode="write")
    check("review 5: SET col = '' on Oracle stays an assignment with W01",
          result.ok and "SET NOTE = ''" in sql_of(result) and "W01" in {n.id for n in result.warnings},
          result.refusal or result.sql)
    result = tr("MERGE m_target AS t USING m_source AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET t.val = '';",
                mode="write", schema=schemas[("fixture", "dml", "oracle")])
    check("review 5: MERGE .. UPDATE SET col = '' stays an assignment",
          result.ok and "RTRIM" not in sql_of(result).upper() and "VAL = ''" in sql_of(result).upper(),
          result.refusal or result.sql)
    result = tr("SELECT order_id FROM orders WHERE customer_id = ''")
    check("review 5: an integer column = '' compares with 0 (SQL Server converts '' to 0)",
          result.ok and re.search(r"CUSTOMER_ID = 0\b", sql_of(result)), result.refusal or result.sql)
    result = tr("SELECT cal_date FROM calendar WHERE cal_date <> ''")
    check("review 5: a date column <> '' compares with 1900-01-01",
          result.ok and "<> DATE '1900-01-01'" in sql_of(result), result.refusal or result.sql)
    result = tr("SELECT order_id FROM orders WHERE total_amount = ''")
    check("review 5: a money column = '' compares with 0",
          result.ok and re.search(r"TOTAL_AMOUNT = 0\b", sql_of(result)), result.refusal or result.sql)
    result = tr("SELECT product_id FROM products WHERE unit_price = ''")
    check("review 5: a decimal column = '' is refused (SQL Server raises Msg 8114)",
          not result.ok and result.refusal.id == "R25" and "8114" in result.refusal.message,
          result.refusal or result.sql)
    result = tr("SELECT customer_id FROM customers WHERE code = ''")
    check("review 5: a text column = '' keeps the L06 form",
          result.ok and "RTRIM(CODE) IS NULL" in sql_of(result), result.refusal or result.sql)

    # 6: the V01 date literal reads the DATEFORMAT of the batch (L01 of T3 writes DATE '..', TO_DATE('..') or
    # TIMESTAMP '..': the checks look for the value text)
    for text, want, label in (
            ("SET DATEFORMAT dmy; DECLARE @d DATETIME = '2024-02-03 10:00:00'",
             "'2024-03-02 10:00:00'", "datetime yyyy-mm-dd hh:mi:ss under dmy is year, day, month"),
            ("SET DATEFORMAT dmy; DECLARE @d DATETIME = '2024-02-03T10:00:00'",
             "'2024-02-03 10:00:00'", "the ISO T form is year, month, day under dmy"),
            ("SET DATEFORMAT dmy; DECLARE @d DATETIME = '20240203'",
             "'2024-02-03", "yyyymmdd is year, month, day under dmy"),
            ("SET DATEFORMAT dmy; DECLARE @d DATETIME2 = '2024-02-03 10:00:00'",
             "TIMESTAMP '2024-02-03 10:00:00'", "datetime2 is year, month, day under dmy"),
            ("SET DATEFORMAT ymd; DECLARE @d DATETIME = '2024-02-03'",
             "'2024-02-03", "datetime under ymd is year, month, day"),
            ("SET DATEFORMAT dmy; DECLARE @d DATETIME = '03/02/2024'",
             "'2024-02-03", "dd/mm/yyyy under dmy is day, month, year (L01; SQL Server 2024-02-03)")):
        result = tr(text + "; SELECT dt FROM calendar WHERE dt = @d")
        check("review 6: %s" % label, result.ok and want in sql_of(result), result.refusal or result.sql)
    result = tr("SET DATEFORMAT dmy; DECLARE @d DATE = '2024-02-03'; SELECT dt FROM calendar WHERE cal_date = @d")
    check("review 6: date yyyy-mm-dd is year, month, day under dmy",
          result.ok and "DATE '2024-02-03'" in sql_of(result), result.refusal or result.sql)
    result = tr("SET DATEFORMAT dmy; DECLARE @d DATETIME = '2024-02-13'; SELECT dt FROM calendar WHERE dt = @d")
    check("review 6: a month 13 after the dmy reading is R50 (Msg 242)",
          not result.ok and result.refusal.id == "R50", result.refusal or result.sql)
    for text in ("SET DATEFORMAT ydm; DECLARE @d DATETIME = '03/02/2024'",
                 "SET DATEFORMAT ymd; DECLARE @d DATETIME = '03/02/24'",
                 "SET DATEFORMAT myd; DECLARE @d DATE = '03/02/24'"):
        result = tr(text + "; SELECT dt FROM calendar WHERE dt = @d")
        check("review 6: a date text whose reading depends on an unmeasured DATEFORMAT is refused (%s)" % text[:22],
              not result.ok and result.refusal.id == "R25", result.refusal or result.sql)
    for text, label in (("SET DATEFORMAT ydm; SELECT TRY_CAST(s AS datetime) AS d FROM samples", "a text column"),
                        ("SET DATEFORMAT dym; SELECT id FROM samples WHERE ISDATE(s) = 1", "ISDATE of a text column")):
        result = tr(text, schema=schemas[("fixture", "dates", "oracle")])
        check("review 6: %s under an unmeasured DATEFORMAT is refused" % label,
              not result.ok and result.refusal.id == "R25", result.refusal or result.sql)
    result = tr("SET DATEFORMAT ydm; DECLARE @d DATE = '2024-02-03'; SELECT dt FROM calendar WHERE cal_date = @d")
    check("review 6: a date yyyy-mm-dd under ydm stays year, month, day (SQL Server 2022 measured)",
          result.ok and "DATE '2024-02-03'" in sql_of(result), result.refusal or result.sql)
    for dateformat in ("ydm", "dym"):
        result = tr("SET DATEFORMAT %s; DECLARE @d DATETIME = '2024-02-03'; SELECT dt FROM calendar WHERE dt = @d"
                    % dateformat)
        check("review 6: datetime yyyy-mm-dd under %s is year, day, month (SQL Server 2022 2024-03-02)" % dateformat,
              result.ok and "'2024-03-02" in sql_of(result), result.refusal or result.sql)

    # dates: L01 and the D rules of tsql_dates.py; each expected value was run on SQL Server 2022
    dates_ora, dates_pg = schemas[("fixture", "dates", "oracle")], schemas[("fixture", "dates", "postgres")]
    for target, schema in (("oracle", dates_ora), ("postgres", dates_pg)):
        result = tr("INSERT INTO orders (due_date, ordered_at, order_no) VALUES ('2024-03-01 14:30', "
                    "'2024-03-01 14:30', '2024-03-01 14:30')", target=target, mode="write", schema=schema)
        check("dates review 1: equal INSERT texts take the type of their own column (date, datetime2, text) (%s)" % target,
              result.ok and "(DATE '2024-03-01', TIMESTAMP '2024-03-01 14:30:00', '2024-03-01 14:30')"
              in sql_of(result), result.refusal or result.sql)
        result = tr("SELECT ISDATE('') AS a, ISDATE('   ') AS b, ISDATE(s) AS c FROM samples", target=target,
                    schema=schema)
        blank = "WHEN TRIM(S) IS NULL THEN 0" if target == "oracle" else "WHEN TRIM(s) = '' THEN 0"
        check("dates review 2: ISDATE of an empty or blank text is 0 (literal and column) (%s)" % target,
              result.ok and re.search(r"SELECT 0 AS \"?a\"?, 0 AS \"?b\"?,", sql_of(result))
              and ("CASE " + blank) in sql_of(result), result.refusal or result.sql)
        for text, want in (("SET DATEFORMAT dmy; SELECT PARSE('01/02/2024' AS date) AS p FROM calendar",
                            "DATE '2024-01-02'"),
                           ("SET LANGUAGE british; SELECT PARSE('01/02/2024' AS date) AS p FROM calendar",
                            "DATE '2024-02-01'")):
            result = tr(text, target=target, schema=schema)
            check("dates review 4: PARSE follows the language, not SET DATEFORMAT (%s; %s)" % (text[:21], target),
                  result.ok and want in sql_of(result), result.refusal or result.sql)
        result = tr("SELECT DATEADD(day, DATEDIFF(day, 0, dt), 0) AS a FROM calendar", target=target, schema=schema)
        base = ("DATE '1900-01-01' + NUMTODSINTERVAL(" if target == "oracle"
                else "TIMESTAMP '1900-01-01 00:00:00' + (CAST(dt AS DATE)")
        check("dates review 5: an integer literal as the DATEADD date is 1900-01-01 plus n days (%s)" % target,
              result.ok and base in sql_of(result) and "(0 +" not in sql_of(result) and " 0 + " not in sql_of(result),
              result.refusal or result.sql)
        for text, plan in (("DATEADD(month, 2, 1.5)", "1900-01-02 12:00:00"),
                           ("DATEADD(day, 1, day_offset)", "25920000")):
            result = tr("SELECT %s AS b FROM calendar" % text, target=target, schema=schema)
            check("dates review 5: %s converts its number date as CAST(x AS datetime) (%s)" % (text, target),
                  (result.ok and plan in sql_of(result)) or (not result.ok and result.refusal.id == "R25"
                                                                  and " to datetime" in result.refusal.message),
                  result.refusal or result.sql)
        for text, kind in (("DATETIMEFROMPARTS(1700, 1, 1, 0, 0, 0, 0)", "datetime"),
                           ("DATETIMEFROMPARTS(2024, 1, 1, 0, 0, 0, 1000)", "datetime"),
                           ("DATETIME2FROMPARTS(2024, 1, 1, 0, 0, 0, 100, 2)", "datetime2"),
                           ("SMALLDATETIMEFROMPARTS(2080, 1, 1, 0, 0)", "smalldatetime")):
            result = tr("SELECT %s AS a FROM calendar" % text, target=target, schema=schema)
            check("dates review 6: %s is R50 (SQL Server Msg 289) (%s)" % (text, target),
                  not result.ok and result.refusal.id == "R50" and ("type %s," % kind) in result.refusal.message,
                  result.refusal or result.sql)
    result = tr("SELECT DAY(dt2 AT TIME ZONE 'UTC' AT TIME ZONE 'Singapore Standard Time') AS d, "
                "YEAR(SYSDATETIMEOFFSET()) AS y, DAY(dt) AS e FROM calendar", schema=dates_ora)
    check("dates review 3: Oracle YEAR/MONTH/DAY of a datetimeoffset read the local fields (no UTC EXTRACT)",
          result.ok and "EXTRACT(DAY FROM CAST((FROM_TZ(" in sql_of(result)
          and "EXTRACT(YEAR FROM CAST(SYSTIMESTAMP AS TIMESTAMP(9)))" in sql_of(result)
          and "EXTRACT(DAY FROM DT)" in sql_of(result), result.refusal or result.sql)
    # The "applied rules" list keeps one name per rule id;
    # the engine cases of the date classes are tools/tsql_dates_cases.json (corpus dates/*)
    #
    names = collections.defaultdict(set)
    for rules in (tsql.P8_RULES, tsql.P9_RULES, tsql.P10_RULES, tsql.P11_RULES, tsql.P12_RULES):
        for rule in rules:
            names[rule.id].add(rule.name or rule.id)
    dates = {rid: sorted(found) for rid, found in names.items() if re.fullmatch(r"D\d\d", rid)}
    check("dates: one name per date rule id (D18 'FORMAT dates', D21 'datetime as a number')",
          all(len(found) == 1 for found in dates.values()) and dates.get("D18") == ["FORMAT dates"]
          and dates.get("D21") == ["datetime as a number"], dates)
    # The engine cases are tools/tsql_dates_cases.json (corpus dates/*);
    # these checks hold the translation shapes that the engine rows do not show
    result = tr("SELECT order_id FROM orders WHERE ordered_at <= {ts '2024-01-31 23:59:59.997'}", schema=dates_pg,
                target="postgres")
    check("dates N8: a D14 comparison rewrite is in the applied rules", result.ok and "D14" in result.rules,
          result.refusal or result.rules)
    for text, want in (
            ("UPDATE pg_stamps SET s = 'x' WHERE write_date = CAST('2024-05-01 10:23:45.123456' AS datetime2)",
             "write_date = TIMESTAMP '2024-05-01 10:23:45.123456'"),
            ("SELECT CAST(write_date AS datetime2) AS a FROM pg_stamps", "CAST(write_date AS TIMESTAMP(6))"),
            ("SELECT id FROM pg_stamps WHERE write_date + 1 > SYSDATETIME() AND DATEADD(hour, 1, write_date) < "
             "SYSDATETIME()", "((write_date + 1 * INTERVAL '1 day') + CAST(GREATEST(ABS(EXTRACT(YEAR FROM "
             "(write_date + 1 * INTERVAL '1 day')) - 5876) - 4123, 0) * 3000000000 AS INT) * INTERVAL '0 second') > "
             "LOCALTIMESTAMP"),
            ("SELECT id FROM pg_stamps WHERE write_date >= '2024-05-01 10:23:45.123456'",
             "write_date >= TIMESTAMP '2024-05-01 10:23:45.123456'")):
        result = tr(text, target="postgres", schema=dates_pg, mode="write" if text.startswith("UPDATE") else "read")
        check("dates N1: a PostgreSQL timestamp keeps its stored value, never the 1/300 s grid (%s)" % text[:48],
              result.ok and want in sql_of(result) and "* 300) / 300" not in sql_of(result),
              result.refusal or result.sql)
    result = tr("SELECT CASE WHEN CAST('2024-05-01 10:23:45.996666' AS datetime2(6)) = {ts '2024-05-01 10:23:45.997'} "
                "THEN 1 ELSE 0 END AS a FROM calendar", target="postgres", schema=dates_pg)
    check("dates N9: PostgreSQL = of a datetime2 and a datetime reads the microseconds above and below the exact value",
          result.ok and "CEIL(" in sql_of(result) and "TRUNC(ROUND(" in sql_of(result), result.refusal or result.sql)
    for target, schema in (("oracle", dates_ora), ("postgres", dates_pg)):
        result = tr("SELECT ev.id FROM ev WHERE t < '9999-12-31 23:59:59.99999999'", target=target, schema=schema)
        check("dates N5: a literal that rounds past 9999-12-31 is the largest value, no internal error (%s)" % target,
              result.ok and "9999-12-31 23:59:59.999999" in sql_of(result), result.refusal or result.sql)
    for target, schema, column, count in (("postgres", dates_pg, "TRY_CONVERT(datetime, s, 103)", 9),
                                          ("oracle", dates_ora, "TRY_CAST(s AS time(0))", 6),
                                          ("postgres", dates_pg, "TRY_PARSE(s AS smalldatetime)", 9)):
        cols = ", ".join("%s AS c%d" % (column, i) for i in range(count))
        result = tr("SELECT id, %s FROM samples" % cols, target=target, schema=schema)
        check("dates N4: %d x %s stays below the size limit (%s)" % (count, column, target),
              result.ok and len(result.sql) < 120 * 1024, result.refusal or len(result.sql or ""))
    result = tr("SELECT TRY_PARSE('2024-02-03' AS smalldatetime) AS a, TRY_PARSE('2079-06-06 23:59:29.998' AS "
                "smalldatetime) AS b FROM calendar", target="postgres", schema=dates_pg)
    check("dates N3: TRY_PARSE to smalldatetime gives the value",
          result.ok and "TIMESTAMP '2079-06-06 23:59:00'" in sql_of(result), result.refusal or result.sql)
    for target, schema in (("oracle", dates_ora), ("postgres", dates_pg)):
        result = tr("SELECT product_id, FORMAT(product_id, 'D3') AS a FROM products", target=target, schema=schema)
        # without S16 the number format is the loud NUMBER_TO_STR stub; with it, the TO_CHAR number pattern of D3
        # (at least 3 digits, no sign column): never the date TO_CHAR of 'D3'
        number_form = "NUMBER_TO_STR" in sql_of(result).upper() and "'D3'" in sql_of(result) \
            and "TO_CHAR" not in sql_of(result).upper()
        s16_form = re.search(r"TO_CHAR\(product_id, 'FM9*000'\)", sql_of(result), re.I) is not None \
            and "'D3'" not in sql_of(result)
        check("dates AO11: FORMAT of a number with a date-like pattern is a number format, never a date TO_CHAR (%s)"
              % target, result.ok and (number_form or s16_form), result.refusal or result.sql)
    result = tr("SELECT TRY_PARSE('2079-06-06 23:59:30' AS smalldatetime) AS a FROM calendar", target="postgres",
                schema=dates_pg)
    check("dates N3: TRY_PARSE to a smalldatetime past 2079-06-06 23:59 is R50 (SQL Server Msg 6521)",
          not result.ok and result.refusal.id == "R50" and "6521" in result.refusal.message,
          result.refusal or result.sql)

    # 7: only a database of the catalogue becomes @LINK
    result = tr("SELECT * FROM [X) T2, (SELECT 1 FROM DUAL].dbo.t")
    check("review 7: an unknown Oracle database name is refused, never put into the text",
          not result.ok and result.refusal.id == "R25", result.refusal or result.sql)
    result = tr("SELECT order_id FROM probe_fixture.dbo.orders")
    check("review 7: a database of the catalogue becomes its link text",
          result.ok and "@PROBE_FIXTURE" in sql_of(result), result.refusal or result.sql)

    # 8: Oracle OUTPUT without the M04 out binds is refused in the translator; with M04 it ends with RETURNING .. INTO
    dml_ora = schemas[("fixture", "dml", "oracle")]
    output = "UPDATE orders SET status = 'X' OUTPUT inserted.order_id WHERE order_id = 1"
    result = tsql.translate(output, tsql.Context("oracle", "write", dml_ora, tsql.Options()),
                            _disabled=frozenset({"M04"}))
    check("review 8: Oracle OUTPUT without RETURNING INTO (M04 off) is R20",
          not result.ok and result.refusal.id == "R20", result.refusal or result.sql)
    result = tr(output, mode="write", schema=dml_ora)
    check("review 8: Oracle OUTPUT with M04 runs as RETURNING .. INTO :o1 with Translation.returning",
          result.ok and sql_of(result).endswith("INTO :o1") and result.returning
          and [c["name"] for c in result.returning] == ["ORDER_ID"], result.refusal or (result.sql, result.returning))

    # 2: write_problem() names the write rules that a T-SQL Write needs
    from tsql_translator import tsql_dates
    from tsql_translator import tsql_dml
    from tsql_translator import tsql_query
    problem = tsql.write_problem()
    registered = {r.id for r in tsql_dates.LITERAL_RULES + tsql_query.TEXT_RULES + tsql_dml.WRITE_RULES}
    check("review 2: write_problem() names the missing write rules of this build",
          (problem is not None) == (not {"L01", "T02", "M06", "M07", "M08"} <= registered), problem)
    saved = (tsql_dates.LITERAL_RULES, tsql_query.TEXT_RULES, tsql_dml.WRITE_RULES)

    def markers(*ids):
        return [tsql_base.Rule(rid, lambda node, rc: None, nodes=(tsql_base.exp.Column,)) for rid in ids]
    try:
        tsql_dates.LITERAL_RULES, tsql_query.TEXT_RULES = markers("L01"), markers("T02")
        tsql_dml.WRITE_RULES = markers("M06", "M07", "M08")
        open_problem = tsql.write_problem()
        # the gate reads the rule ids, not only that the lists are not empty
        tsql_query.TEXT_RULES = markers("T01")
        no_t02 = tsql.write_problem()
        tsql_query.TEXT_RULES, tsql_dml.WRITE_RULES = markers("T02"), markers("K01")
        no_m = tsql.write_problem()
    finally:
        tsql_dates.LITERAL_RULES, tsql_query.TEXT_RULES, tsql_dml.WRITE_RULES = saved
    check("review 2: with L01, T02, M06, M07 and M08 registered write_problem() is None", open_problem is None,
          open_problem)
    check("a TEXT_RULES list without T02 keeps T-SQL Write off", no_t02 is not None and "T02" in no_t02,
          no_t02)
    check("a WRITE_RULES list without M06, M07 and M08 keeps T-SQL Write off",
          no_m is not None and "M06" in no_m, no_m)

def bit_variable_checks(tsql, tr, schemas):
    """G8 (tables F6: a bit variable on PostgreSQL) and G9."""
    sql_of = lambda result: " ".join((result.sql or "").split())  # noqa: E731
    result = tr("DECLARE @b bit = 0; SELECT customer_id FROM customers WHERE @b = ''", target="postgres")
    check("a bit variable against '' is 0 = 0 on PostgreSQL", result.ok and "0 = 0" in sql_of(result),
          result.refusal or result.sql)
    result = tr("DECLARE @b bit; SELECT customer_id, ISNULL(@b, '') AS v FROM customers", target="postgres")
    check("ISNULL of a NULL bit variable and '' is COALESCE(CAST(NULL AS INT), 0) on PostgreSQL",
          result.ok and "COALESCE(CAST(NULL AS INT), 0)" in sql_of(result), result.refusal or result.sql)
    for target in TARGETS:
        for text, want in (
                ("DECLARE @n int = 0; SELECT customer_id FROM customers WHERE @n IN ('  ', 5)", "0 IN (0, 5)"),
                ("SELECT customer_id FROM customers WHERE 0 IN ('  ', 5)", "0 IN (0, 5)"),
                ("DECLARE @n int = 0; SELECT customer_id FROM customers WHERE NULLIF(@n, '  ') IS NULL", "NULLIF(0, 0)"),
                ("DECLARE @n int = 0; SELECT customer_id FROM customers WHERE @n BETWEEN '  ' AND 3", "BETWEEN 0 AND 3"),
                ("DECLARE @n int = 0; SELECT CASE @n WHEN '  ' THEN 1 END AS t FROM customers", "CASE 0 WHEN 0"),
                ("DECLARE @f varchar(5) = ''; SELECT CAST(@f AS float) AS f FROM customers",
                 "CAST(0 AS DOUBLE PRECISION)" if target == "postgres" else "TO_BINARY_DOUBLE(0)"),
                ("DECLARE @f varchar(5) = '  '; SELECT CAST(@f AS money) AS m, CAST(@f AS bit) AS b FROM customers",
                 "SELECT 0.0000 AS"),
                ("SELECT customer_id FROM customers WHERE $2.5 = ''", "2.5 = 0")):
            result = tr(text, target=target)
            check("%s .. gives %s on %s" % (text[:60], want, target),
                  result.ok and want.lower() in sql_of(result).lower(), result.refusal or result.sql)
        result = tr("DECLARE @f varchar(5) = ''; SELECT CAST(@f AS decimal(5,2)) AS d FROM customers", target=target)
        check("CAST('' AS decimal) is R25 with Msg 8114 on %s" % target,
              not result.ok and "8114" in result.refusal.message, result.refusal or result.sql)


VALUE_FORM_UNITS.append(bit_variable_checks)


def funcs_review_checks(tsql, tr):
    """Checks of the X and S rules; each check failed before its fix."""
    def sql_of(result):
        return " ".join((result.sql or "").split())

    def untyped(text, target):
        return tsql.translate(text, tsql.Context(target, "read", None, tsql.Options()))

    # 1: the FOR XML idiom with DISTINCT, TOP or GROUP BY is R31; ORDER BY 1 sorts by the one column
    for target in TARGETS:
        for label, text in (
                ("DISTINCT", "SELECT STUFF((SELECT DISTINCT ', ' + city FROM customers FOR XML PATH('')), 1, 2, '') "
                             "AS x"),
                ("TOP", "SELECT STUFF((SELECT TOP 3 ', ' + name FROM customers ORDER BY name FOR XML PATH('')), 1, "
                        "2, '') AS x"),
                ("GROUP BY", "SELECT STUFF((SELECT ',' + city FROM customers GROUP BY city FOR XML PATH('')), 1, 1, "
                             "'') AS x")):
            result = tr(text, target=target)
            check("funcs case 1: the FOR XML idiom with %s is R31 (%s)" % (label, target),
                  not result.ok and result.refusal.id == "R31", result.refusal or result.sql)
        result = tr("SELECT STUFF((SELECT ', ' + name FROM customers ORDER BY 1 FOR XML PATH('')), 1, 2, '') AS x",
                    target=target)
        check("funcs case 1: the FOR XML idiom ORDER BY 1 sorts by the column, not by the constant 1 (%s)" % target,
              result.ok and re.search(r"ORDER BY [^)]*name", sql_of(result), re.I)
              and not re.search(r"ORDER BY 1\b", sql_of(result)), result.refusal or result.sql)

    # 2: a NOT NULL column on the NULL side of an outer join gets the NULL test of X11 on Oracle
    join = "SELECT o.order_id, o.status + ' - ' + c.code AS k FROM orders o %s customers c " \
           "ON c.customer_id = o.customer_id"
    result = tr(join % "LEFT JOIN")
    check("funcs case 2: LEFT JOIN: the NOT NULL c.code is tested for NULL (SQL Server gives NULL without a "
          "customer)", result.ok and re.search(r"\bc\.code IS NULL", sql_of(result), re.I),
          result.refusal or result.sql)
    result = tr(join % "JOIN")
    check("funcs case 2: inner JOIN: the NOT NULL c.code has no NULL test (the control of the check above)",
          result.ok and not re.search(r"\bc\.code IS NULL", sql_of(result), re.I)
          and re.search(r"\bo\.status IS NULL", sql_of(result), re.I), result.refusal or result.sql)
    result = tr("SELECT order_id, status + ' - ' + code AS k FROM orders o LEFT JOIN customers c "
                "ON c.customer_id = o.customer_id")
    check("funcs case 2: LEFT JOIN: an unqualified NOT NULL column is tested for NULL",
          result.ok and re.search(r"\bcode IS NULL", sql_of(result), re.I), result.refusal or result.sql)

    # 3 is not changed
    # 4: PostgreSQL X02 casts an integer literal numerator to NUMERIC (3600 * 1000000 overflows int4)
    result = tr("SELECT 3600 / 60.0 AS x", target="postgres")
    check("funcs case 4: X02 on PostgreSQL: the integer literal numerator is NUMERIC",
          result.ok and re.search(r"CAST\(3600 AS (NUMERIC|DECIMAL)\) \* 1000000", sql_of(result)),
          result.refusal or result.sql)

    for target in TARGETS:
        for text in ("SELECT CAST(ref AS INT) AS r FROM res_partner", "SELECT CAST(price / 2.0 AS INT) AS r FROM t"):
            result = untyped(text, target)
            check("funcs case 5: X05 without a catalogue: %s is refused (R25, GB-7) on %s" % (text[7:30], target),
                  not result.ok and result.refusal.id == "R25" and "is unknown here" in result.refusal.message,
                  result.refusal or result.sql)

    # 6: TRY_CAST gives NULL for a non-NULL text: the X11 NULL test of Oracle tests the TRY_CAST value
    result = tr("SELECT 'Value: ' + CAST(TRY_CAST(code AS INT) AS VARCHAR(10)) AS k FROM customers")
    check("funcs case 6: TRY_CAST inside string + is a NULL leaf of its own (SQL Server: NULL for code 'abc')",
          result.ok and re.search(r"WHEN CASE WHEN .* END IS NULL THEN NULL", sql_of(result)),
          result.refusal or result.sql)
    result = tr("SELECT 'Q: ' + QUOTENAME(code) AS k FROM customers")
    check("funcs case 6: QUOTENAME of a column inside string + is a NULL leaf of its own (NULL over 128 characters)",
          result.ok and re.search(r"WHEN CASE WHEN .* END IS NULL THEN NULL", sql_of(result)),
          result.refusal or result.sql)

    # the finish run: a bit variable against a boolean column (select/var_bit)
    result = tr("DECLARE @flag bit = 1; SELECT customer_id FROM customers WHERE is_active = @flag", target="postgres")
    check("t2 finish: a bit variable against a PostgreSQL boolean column is TRUE",
          result.ok and re.search(r"is_active = TRUE", sql_of(result)), result.refusal or result.sql)



def funcs_class_checks(tsql, tr):
    """Text checks of each finding class of the X and S rules (each one failed before its fix). The funcs cases of
    tools/tsql_funcs_cases.py prove the rows of the same classes on the engines."""
    def sql_of(result):
        return " ".join((result.sql or "").split())

    # X11 NULL classes on Oracle (meaning 1 and 2, output 3): the NULL test is the SQL Server condition
    result = tr("SELECT 'a' + ISNULL(city, '') AS x FROM customers")
    check("X11: ISNULL(city, '') is never NULL: no NULL test (Oracle reads its '' as NULL)",
          result.ok and "IS NULL" not in sql_of(result).upper(), result.refusal or result.sql)
    result = tr("SELECT 'a' + IIF(customer_id > 2, city, '') AS x FROM customers")
    check("X11: IIF with a '' branch: the NULL test is the indicator of the chosen branch",
          result.ok and re.search(r"END = 1 THEN NULL", sql_of(result)) and not re.search(
              r"END IS NULL", sql_of(result)), result.refusal or result.sql)
    result = tr("SELECT REPLICATE('0', 6 - LEN(code)) + code AS x FROM customers")
    check("X11: REPLICATE with a computed count: the NULL test is count < 0, not the RPAD value",
          result.ok and re.search(r"< 0 THEN NULL", sql_of(result)) and "') IS NULL" not in sql_of(result),
          result.refusal or result.sql)
    for label, text in (("a variable without a value", "DECLARE @v varchar(10); SELECT code + @v AS x FROM customers"),
                        ("UPPER(NULL)", "SELECT code + UPPER(NULL) AS x FROM customers"),
                        ("CAST(NULL AS varchar)", "SELECT code + CAST(NULL AS varchar(5)) AS x FROM customers")):
        result = tr(text)
        check("X11: %s makes the string + NULL (Oracle || ignores NULL)" % label,
              result.ok and "||" not in sql_of(result) and "CAST(NULL AS" in sql_of(result),
              result.refusal or result.sql)
    result = tr("SELECT 'a' + CONCAT(city, '') AS x FROM customers")
    check("X11: CONCAT is never NULL: no NULL test", result.ok and "IS NULL" not in sql_of(result).upper(),
          result.refusal or result.sql)
    result = tr("SELECT 'a' + REVERSE(city) AS x FROM customers")
    check("X11: the REVERSE subquery is tested in parentheses (ORA-00936 before)",
          result.ok and re.search(r"WHEN \( SELECT .* \) IS NULL THEN NULL", sql_of(result)),
          result.refusal or result.sql)

    # X12, X13: the value takes the type of the first argument also when it is not a literal (output 1, meaning 6)
    for target in TARGETS:
        result = tr("SELECT ISNULL(qty, unit_price) AS x FROM order_lines", target=target)
        check("X12: ISNULL(int, decimal column) truncates the column (it was a no-op) (%s)" % target,
              result.ok and re.search(r"COALESCE\( ?qty, (CASE WHEN TRUNC\(unit_price\) BETWEEN -2147483648 AND "
                                      r"2147483647 THEN )?(CAST\()?TRUNC\(unit_price\)", sql_of(result), re.I),
              result.refusal or result.sql)
        result = tr("SELECT LAG(qty, 1, unit_price) OVER (ORDER BY order_id) AS x FROM order_lines", target=target)
        check("X13: the LAG default column takes the int type of x (%s)" % target,
              result.ok and re.search(r"LAG\( ?qty, 1, (CASE WHEN TRUNC\(unit_price\) BETWEEN -2147483648 AND "
                                      r"2147483647 THEN )?(CAST\()?TRUNC\(unit_price\)", sql_of(result), re.I),
              result.refusal or result.sql)
        result = tr("SELECT ISNULL(o.status, c.city) AS x FROM orders o CROSS JOIN customers c", target=target)
        check("X12: ISNULL(varchar(10), varchar(50) column) cuts the column to 10 characters (%s)" % target,
              result.ok and re.search(r"(SUBSTR\(c\.city, 1, 10\)|CAST\(c\.city AS VARCHAR2?\(10( CHAR)?\)\))",
                                      sql_of(result), re.I), result.refusal or result.sql)
        result = tr("SELECT ISNULL(p.unit_price, o.total_amount) AS x FROM products p CROSS JOIN orders o",
                    target=target)
        check("X12: ISNULL(decimal(12,2), money column) rounds the money to the decimal type (%s)" % target,
              result.ok and re.search(r"CAST\(o\.total_amount AS (NUMBER|NUMERIC|DECIMAL)\(12, 2\)\)", sql_of(result),
                                      re.I), result.refusal or result.sql)
        result = tr("UPDATE order_lines SET qty = ISNULL(NULLIF(qty, 10), unit_price + 0.25) WHERE order_id = 1",
                    target=target, mode="write")
        check("X12: UPDATE int = ISNULL(int, decimal) truncates (Oracle and PostgreSQL round) (%s)" % target,
              result.ok and "TRUNC(" in sql_of(result).upper(), result.refusal or result.sql)
        result = tr("SELECT CAST(rating AS decimal(10,2)) AS x FROM products", target=target)
        check("X05: CAST(float AS decimal) rounds the exact binary value (%s)" % target,
              result.ok and re.search(r"LOG\(2, ABS|LN\(ABS", sql_of(result), re.I), result.refusal or result.sql)

    # X10: a decimal CASE / IIF / COALESCE has the union type; PostgreSQL decimal text keeps the T-SQL scale
    # (meaning 3 and 7); a number longer than varchar(n) gives '*' or an error, as SQL Server (meaning 9)
    result = tr("SELECT CAST(CASE WHEN customer_id > 0 THEN customer_id ELSE 0.5 END AS varchar(20)) AS x "
                "FROM customers")
    check("X10: CASE of an int and 0.5 is decimal(11,1): the Oracle mask has 10 digits and 1 decimal",
          result.ok and "'FM9999999990.0'" in sql_of(result), result.refusal or result.sql)
    result = tr("SELECT CONCAT('x', ROUND(unit_price, 1)) AS x FROM products", target="postgres")
    check("X10: PostgreSQL text of ROUND(decimal(12,2), 1) keeps the scale 2",
          result.ok and re.search(r"CAST\(ROUND\(unit_price, 1\) AS (NUMERIC|DECIMAL)\(12, 2\)\)", sql_of(result)),
          result.refusal or result.sql)
    for target in TARGETS:
        result = tr("SELECT CAST(qty AS varchar(2)) AS x FROM order_lines", target=target)
        check("X09: CAST(int AS varchar(2)) gives '*' for a longer value (%s)" % target,
              result.ok and "THEN '*'" in sql_of(result), result.refusal or result.sql)
        result = tr("SELECT CAST(unit_price AS varchar(5)) AS x FROM products", target=target)
        check("X09: CAST(decimal(12,2) AS varchar(5)) raises for a longer value (%s)" % target,
              result.ok and re.search(r"\+ 10 (\+ 0 \* PG_BACKEND_PID\(\) )?AS (NUMBER\(1\)|NUMERIC\(1, 0\)|DECIMAL\(1, 0\))",
                                      sql_of(result)),
              result.refusal or result.sql)

    # X08: TRY_CAST(text AS decimal) of '' or blank text is NULL (only the integer types read it as 0; output 2),
    # and a tab is not a space (output 9)
    for target in TARGETS:
        result = tr("SELECT TRY_CAST(code AS decimal(10,2)) AS x FROM customers", target=target)
        check("X08: TRY_CAST(text column AS decimal) has no blank-to-0 branch (%s)" % target,
              result.ok and "THEN 0" not in sql_of(result) and "\\s" not in sql_of(result),
              result.refusal or result.sql)
        result = tr("SELECT TRY_CAST('' AS decimal(10,2)) AS a, TRY_CONVERT(decimal(10,2), '   ') AS b", target=target)
        check("X08: TRY_CAST('' | '   ' AS decimal) folds to NULL (%s)" % target,
              result.ok and sql_of(result).count("CAST(NULL AS") == 2, result.refusal or result.sql)

    # more inputs of the X and S rules
    for target in TARGETS:
        result = tr("SELECT ISNUMERIC(code) AS x FROM customers", target=target)
        check("X28: the ISNUMERIC money form needs a character that is not a space (%s)" % target,
              result.ok and ("[^[:space:]]" in sql_of(result) or "\\S" in sql_of(result)), result.refusal or result.sql)
        result = tr("SELECT STUFF((SELECT code FROM customers ORDER BY code FOR XML PATH('')), 1, 0, '') AS x",
                    target=target)
        check("S14: a bare column in the FOR XML idiom is R31 (SQL Server writes element tags) (%s)" % target,
              not result.ok and result.refusal.id == "R31", result.refusal or result.sql)
        result = tr("SELECT TRANSLATE(code, 'ab', 'x') AS x FROM customers", target=target)
        check("S21: TRANSLATE with literal arguments of different lengths is R25 (SQL Server error 9828) (%s)"
              % target, not result.ok and result.refusal.id == "R25", result.refusal or result.sql)
        result = tr("SELECT SUM(qty) AS s, AVG(qty) AS a FROM order_lines", target=target)
        check("X03: SUM and AVG of int raise over the int range, as SQL Server (%s)" % target,
              result.ok and sql_of(result).count("BETWEEN -2147483648 AND 2147483647") == 2,
              result.refusal or result.sql)
        result = tr("SELECT FORMAT(unit_price, 'D3') AS a, FORMAT(rating, 'X') AS b FROM products", target=target)
        check("S16: FORMAT(decimal | float, 'D' | 'X') is NULL, as SQL Server (%s)" % target,
              result.ok and sql_of(result).count("CAST(NULL AS") == 2, result.refusal or result.sql)
    result = tr("SELECT x.value FROM STRING_SPLIT(NULL, ',') x")
    check("S22: STRING_SPLIT(NULL, ..) on Oracle keeps the WHERE (no row)",
          result.ok and "WHERE NOT NULL IS NULL" in sql_of(result), result.refusal or result.sql)
    result = tr("SELECT FORMAT(qty, 'X') AS x FROM order_lines")
    check("S16: FORMAT(int, 'X') of a negative int is the 32-bit two's complement on Oracle",
          result.ok and "4294967296" in sql_of(result), result.refusal or result.sql)


def funcs_derived_checks(tsql, tr, schemas):
    """Text checks of each finding class of derived columns, char padding, nested text and PIVOT (each one failed
    before its fix). The funcs cases of tools/tsql_funcs_cases.py prove the rows of the same classes on the engines."""
    def sql_of(result):
        text = " ".join((result.sql or "").split())
        return re.sub(r"\s+\)", ")", re.sub(r"\(\s+", "(", text))

    # a column of a derived table or CTE has the T-SQL type of its source expression (AVG, ROUND: not float)
    for target in TARGETS:
        result = tr("SELECT CAST(x.a AS decimal(10,2)) AS v FROM (SELECT order_id, AVG(unit_price) AS a "
                    "FROM order_lines GROUP BY order_id) x", target=target)
        check("N1 X05: CAST(derived AVG(decimal) AS decimal) is a plain CAST, not the float template (%s)"
              % target, result.ok and not re.search(r"LOG\(2, ABS|LN\(ABS", sql_of(result), re.I),
              result.refusal or result.sql)
        result = tr("WITH c AS (SELECT ROUND(SUM(unit_price), 2) AS q FROM order_lines) SELECT CONCAT('x', q) AS v "
                    "FROM c", target=target)
        check("N1 X10: the text of a CTE ROUND(SUM(decimal(12,4))) column is decimal(38,4) text (%s)" % target,
              result.ok and "EEEE" not in sql_of(result) and (
                  "'FM" + "9" * 33 + "0.0000'" in sql_of(result)
                  or re.search(r"(NUMERIC|DECIMAL)\(38, 4\)", sql_of(result))),
              result.refusal or result.sql)
        result = tr("SELECT v.a / 2 AS h FROM (SELECT order_id, AVG(qty) AS a FROM order_lines GROUP BY order_id) v",
                    target=target)
        check("N1 X01: a derived AVG(int) column is int: / 2 is an integer division (Oracle TRUNC, PostgreSQL "
              "an INT AVG) (%s)" % target, result.ok and re.search(
                  r"TRUNC\(v\.a / 2\)" if target == "oracle" else r"CAST\(TRUNC\(AVG\(qty\)\) AS INT\)",
                  sql_of(result), re.I), result.refusal or result.sql)
        result = tr("SELECT CONCAT('p', POWER(unit_price, 2)) AS v FROM products", target=target)
        check("F1 X20: POWER(decimal(12,2), 2) is decimal(38,2) (%s)" % target,
              result.ok and ("'FM" + "9" * 35 + "0.00'" in sql_of(result)
                             or re.search(r"(NUMERIC|DECIMAL)\(38, 2\)", sql_of(result))),
              result.refusal or result.sql)
    result = tr("SELECT CAST(ROR_ZO AS decimal(12,2)) AS v FROM DEMEKU.KID_PAPILUP_BUK",
                schema=schemas[("oracle_subset", "schemas", "oracle")])
    check("F2 X05: an Oracle NUMBER without precision (typed float) holds exact decimals: a plain CAST",
          result.ok and not re.search(r"LOG\(2, ABS", sql_of(result), re.I), result.refusal or result.sql)

    # a string function of char(n) is varchar (no padding of its result); PostgreSQL pads a char(n) value that a
    # text function or CAST AS varchar reads (bpchar to text drops the blanks; CONCAT keeps them: F3 is no defect)
    result = tr("SELECT RTRIM(CONVERT(char(10), qty)) + '|' AS v FROM order_lines", target="postgres")
    check("RTRIM of char(10) is varchar: its result is not padded again (PostgreSQL)",
          result.ok and not re.search(r"RPAD\(CAST\(RTRIM", sql_of(result), re.I), result.refusal or result.sql)
    result = tr("SELECT LTRIM(CAST(code AS char(10))) + '|' AS v, SUBSTRING(CAST(code AS char(10)), 2, 9) AS w "
                "FROM customers", target="postgres")
    check("LTRIM and SUBSTRING read the padded char(10) value (PostgreSQL)",
          result.ok and re.search(r"LTRIM\(RPAD\(CAST\(", sql_of(result), re.I)
          and re.search(r"SUBSTRING\(RPAD\(CAST\(", sql_of(result), re.I), result.refusal or result.sql)
    result = tr("SELECT ISNULL(CAST(city AS char(8)), 'none') + '|' AS v FROM customers")
    check("N2 X12: ISNULL(char(8), 'none') pads the second value to char(8) (Oracle)",
          result.ok and "'none    '" in (result.sql or ""), result.refusal or result.sql)

    # X11 inside X11: the inner chain is tested by its own SQL Server condition, never a predicate of the user
    result = tr("SELECT 'Code: ' + RIGHT('000' + CAST(IIF(qty > 0, qty, 0) AS varchar(3)), 3) AS v FROM order_lines")
    check("a nested string + does not test a predicate of the user as a value (Oracle: QTY > 0 IS NULL)",
          result.ok and not re.search(r"> 0 IS NULL", sql_of(result), re.I), result.refusal or result.sql)
    result = tr("SELECT 'x' + LTRIM(city + CASE WHEN customer_id > 0 THEN 'a' END) AS v FROM customers")
    check("a CASE without ELSE inside LTRIM inside a string + (Oracle)",
          result.ok and not re.search(r"> 0 IS NULL", sql_of(result), re.I), result.refusal or result.sql)

    # X03 puts no guard inside a PIVOT clause (Oracle ORA-56902); Q18 guards each cell of its CASE form (A11 of
    # the one guard per IN value, no PIVOT clause left)
    for target in TARGETS:
        result = tr("SELECT * FROM (SELECT order_id, line_no, qty FROM order_lines) s PIVOT (SUM(qty) FOR line_no "
                    "IN ([1], [2])) pv", target=target)
        check("SUM(int) inside PIVOT has one int guard per cell and no PIVOT clause (%s)" % target,
              result.ok and sql_of(result).count("BETWEEN -2147483648") == 2
              and "PIVOT(" not in sql_of(result).upper().replace(" ", ""), result.refusal or result.sql)


def dml_review_checks(tsql, tsql_schema, schemas):
    """Checks of the write and DDL rules (each check failed before its fix)."""
    dml = {target: schemas[("fixture", "dml", target)] for target in TARGETS}

    def tr(text, target, schema=None):
        return tsql.translate(text, tsql.Context(target, "write", schema or dml[target], tsql.Options()))

    def sql_of(result):
        return re.sub(r"\s+\)", ")", re.sub(r"\(\s+", "(", " ".join((result.sql or "").split())))

    # 1: a column qualified with the target name inside a subquery that reads that table stays in the subquery
    result = tr("UPDATE orders SET status = 'X' OUTPUT deleted.status WHERE orders.customer_id IN (SELECT "
                "orders.customer_id FROM orders WHERE orders.total_amount > 1000)", "postgres")
    check("dml review 1: PostgreSQL OUTPUT deleted keeps the subquery columns on the subquery table",
          result.ok and "n_.customer_id IN (SELECT orders.customer_id FROM orders WHERE orders.total_amount > 1000)"
          in sql_of(result), result.refusal or result.sql)
    result = tr("MERGE m_target USING m_source AS s ON m_target.id = s.id WHEN MATCHED AND m_target.qty IN (SELECT "
                "m_target.qty FROM m_target WHERE m_target.id > 3) THEN UPDATE SET val = s.val WHEN MATCHED THEN "
                "DELETE;", "oracle")
    check("dml review 1: the MERGE action form keeps the subquery columns on the subquery table",
          result.ok and "t2.QTY IN (SELECT M_TARGET.QTY FROM M_TARGET WHERE M_TARGET.ID > 3)" in sql_of(result),
          result.refusal or result.sql)

    # 2: PostgreSQL identity columns (a PostgreSQL serial id: the catalogue marks a nextval default as identity)
    with open(CORPUS / "schema_fixture.json", encoding="utf-8") as handle:
        doc = json.load(handle)["catalogues"]["dml"]["postgres"]
    for table in doc["tables"]:
        for column in table["columns"]:
            if table["name"] == "t_ident" and column["name"] == "id":
                column["default"] = "nextval('t_ident_id_seq'::regclass)"
    serial = tsql_schema.build(doc)
    for text, want in (("INSERT INTO t_ident VALUES ('a', 7)", "R25"),
                       ("INSERT INTO t_ident (id, name, qty) VALUES (50, 'x', 1)", "R25"),
                       ("UPDATE t_ident SET id = 9 WHERE qty = 1", "R25"),
                       ("INSERT INTO t_ident (name, qty) VALUES ('x', 1)", None),
                       ("INSERT INTO t_ident DEFAULT VALUES", None)):
        result = tr(text, "postgres", serial)
        check("dml review 2: PostgreSQL identity column: %s -> %s" % (text, want or "runs"),
              (result.ok and want is None) or (not result.ok and result.refusal.id == want),
              result.refusal or result.sql)

    # 4: DELETE .. OUTPUT before a trailing -- comment keeps its OUTPUT
    for target, end in (("postgres", "RETURNING k"), ("oracle", "INTO :o1")):
        result = tr("DELETE FROM t_kv OUTPUT deleted.k WHERE n = 5 -- tidy", target)
        check("dml review 4: DELETE .. OUTPUT before a -- comment keeps OUTPUT (%s)" % target,
              result.ok and end in sql_of(result),
              result.refusal or result.sql)

    # 5: '1 2' is a conversion error on SQL Server (Msg 245); '- 2' is -2
    result = tr("INSERT INTO t_kv (k, n) VALUES ('a', '1 2'), ('b', 3)", "postgres")
    check("dml review 5: M02 refuses '1 2' into int", not result.ok and result.refusal.id == "R25",
          result.refusal or result.sql)
    result = tr("INSERT INTO t_kv (k, n) VALUES ('a', '- 2'), ('b', 3)", "postgres")
    check("dml review 5: M02 reads '- 2' as -2", result.ok and "('a', -2)" in sql_of(result),
          result.refusal or result.sql)

    # 6: column types without a K01 proof
    for text, target, want in (("CREATE TABLE z1 (a datetimeoffset)", "postgres", "R42"),
                               ("CREATE TABLE z1 (a datetimeoffset)", "oracle", "R25"),
                               ("CREATE TABLE z2 (a smalldatetime)", "oracle", "R25"),
                               ("CREATE TABLE z3 (a ntext)", "oracle", "R25"),
                               ("ALTER TABLE t_alt ALTER COLUMN v time(3)", "postgres", "R25")):
        result = tr(text, target)
        check("dml review 6: %s on %s -> %s" % (text, target, want),
              not result.ok and result.refusal.id == want, result.refusal or result.sql)

    # 7: an ORDER BY name that is a select-list alias orders by the aliased expression
    result = tr("WITH x AS (SELECT TOP 2 status AS order_id FROM orders ORDER BY order_id) UPDATE x SET "
                "order_id = 'Z'", "postgres")
    check("dml review 7: ORDER BY a select-list alias over a non-key column is R17",
          not result.ok and result.refusal.id == "R17", result.refusal or result.sql)


def dml_class_checks(tsql, tsql_schema, schemas):
    """One text check per class of the write rules; the engine cases of each class are the dml/class_* corpus cases
    of the group ``writes`` (tools/tsql_dml_cases.py)."""
    dml = {target: schemas[("fixture", "dml", target)] for target in TARGETS}

    def tr(text, target, schema=None):
        return tsql.translate(text, tsql.Context(target, "write", schema or dml[target], tsql.Options()))

    def sql_of(result):
        return re.sub(r"\s+\)", ")", re.sub(r"\(\s+", "(", " ".join((result.sql or "").split())))

    # M06: every FROM source of the PostgreSQL inner-join form stays in FROM
    result = tr("UPDATE a SET qty = 0 FROM m_target a JOIN m_source s ON s.id = a.id JOIN t_kv k ON k.n = s.id "
                "CROSS JOIN m_source_dup d WHERE k.v = 'z'", "postgres")
    check("PostgreSQL UPDATE .. FROM keeps the third and fourth source",
          result.ok and "FROM m_source AS s, t_kv AS k, m_source_dup AS d WHERE" in sql_of(result),
          result.refusal or result.sql)

    # M07: a SET subquery reads the CTE row through the target alias x
    for target, want in (("oracle", "WHERE l.ORDER_ID = x.ORDER_ID"), ("postgres", "WHERE l.order_id = x.order_id")):
        result = tr("WITH x AS (SELECT TOP 10 * FROM orders ORDER BY order_id) UPDATE x SET total_amount = (SELECT "
                    "SUM(l.line_amount) FROM order_lines l WHERE l.order_id = x.order_id)", target)
        check("M07 keeps the correlation of x.order_id in a SET subquery (%s)" % target,
              result.ok and want in sql_of(result) and " x_" in sql_of(result), result.refusal or result.sql)
    result = tr("WITH x AS (SELECT id AS k, qty AS v, id AS qty FROM m_target) UPDATE x SET v = (SELECT COUNT(*) FROM "
                "m_source_dup d WHERE d.id = qty)", "postgres")
    check("a bare CTE name in a SET subquery reads the CTE column (qty = id)",
          result.ok and "WHERE d.id = x.id" in sql_of(result), result.refusal or result.sql)

    # M08, PostgreSQL: an INSERT without a column list, also the INSERT of a MERGE
    for text, want in (("MERGE t_ident AS t USING m_source AS s ON t.qty = s.qty WHEN NOT MATCHED THEN INSERT VALUES "
                        "(s.val, s.qty);", "R25"),
                       ("MERGE m_target AS t USING m_source AS s ON t.id = s.id WHEN NOT MATCHED THEN INSERT VALUES "
                        "(s.id, s.val);", "R25"),
                       ("INSERT INTO m_target SELECT id, val FROM m_source", "R25"),
                       ("MERGE m_target AS t USING m_source AS s ON t.id = s.id WHEN NOT MATCHED THEN INSERT VALUES "
                        "(s.id, s.val, s.qty);", None),
                       ("INSERT INTO t_ident DEFAULT VALUES", None)):
        result = tr(text, "postgres")
        check("%s -> %s" % (text[:70], want or "runs"),
              (result.ok and want is None) or (not result.ok and result.refusal.id == want),
              result.refusal or result.sql)

    # K05: the computed column stores the SQL Server result type
    for text, target, want in (
            ("CREATE TABLE z9 (Qty decimal(10,3), UnitPrice decimal(10,2), LineTotal AS (Qty * UnitPrice))", "postgres",
             "LineTotal numeric(21,5) GENERATED ALWAYS AS"),
            ("CREATE TABLE z10 (A int, B money, C AS (A - B))", "postgres", "C numeric(19,4) GENERATED ALWAYS AS"),
            ("CREATE TABLE z11 (A money, B money, C AS (A * B))", "oracle", "C NUMBER(19,4) AS (A * B)"),
            ("CREATE TABLE z12 (A decimal(10,1), B decimal(5,3), C AS (A + B))", "oracle", "C NUMBER(13,3) AS")):
        result = tr(text, target)
        check("%s on %s declares %s" % (text[:60], target, want.split(" AS")[0]),
              result.ok and want in sql_of(result), result.refusal or result.sql)
    result = tr("CREATE TABLE z13 (A money, B money, C AS ((A * B) + 1))", "postgres")
    check("money * money inside a larger computed expression is R25",
          not result.ok and result.refusal.id == "R25", result.refusal or result.sql)

    # K02: a type change runs only when the values stay (the K02 table)
    for text, want in (("ALTER TABLE orders ALTER COLUMN discount_pct int", "R25"),
                       ("ALTER TABLE customers ALTER COLUMN note varchar(200)", "R25"),
                       ("ALTER TABLE calendar ALTER COLUMN dt datetime2(3)", "R25"),
                       ("ALTER TABLE orders ALTER COLUMN total_amount int", None),
                       ("ALTER TABLE customers ALTER COLUMN city varchar(80)", None)):
        result = tr(text, "postgres")
        check("%s -> %s" % (text, want or "runs"),
              (result.ok and want is None) or (not result.ok and result.refusal.id == want),
              result.refusal or result.sql)

    # M02: a text literal into a column of another type takes the SQL Server value
    for text, target, want in (("UPDATE m_target SET qty = '' WHERE id = 1", "oracle", "SET QTY = 0 WHERE"),
                               ("UPDATE m_target SET qty = '' WHERE id = 1", "postgres", "SET qty = 0 WHERE"),
                               ("UPDATE orders SET is_priority = 'true' WHERE order_id = 1", "postgres",
                                "SET is_priority = TRUE"),
                               ("UPDATE orders SET discount_pct = '' WHERE order_id = 1", "oracle", "R25"),
                               ("UPDATE orders SET due_date = '' WHERE order_id = 1", "postgres",
                                "SET due_date = DATE '1900-01-01'")):
        result = tr(text, target)
        ok = (not result.ok and result.refusal.id == want) if want == "R25" else (result.ok and want in sql_of(result))
        check("%s on %s -> %s" % (text, target, want), ok, result.refusal or result.sql)

    # PostgreSQL row locators: ctid repeats in each partition, so the forms compare (tableoid, ctid)
    for text, want in (("WITH x AS (SELECT TOP 2 * FROM m_target ORDER BY id) DELETE FROM x",
                        "WHERE (tableoid, ctid) IN (SELECT tid_, rid_ FROM"),
                       ("DELETE a FROM m_target a LEFT JOIN m_source s ON s.id = a.id WHERE s.id IS NULL",
                        "(tableoid, ctid) IN (SELECT a.tableoid, a.ctid FROM"),
                       ("UPDATE a SET qty = 0 FROM m_target a LEFT JOIN m_source s ON s.id = a.id WHERE s.id IS NULL",
                        "WHERE a.ctid = s_.rid_ AND a.tableoid = s_.tid_"),
                       ("UPDATE m_target SET qty = 1 OUTPUT deleted.qty WHERE id = 1",
                        "o_.ctid = n_.ctid AND o_.tableoid = n_.tableoid")):
        result = tr(text, "postgres")
        check("%s compares (tableoid, ctid)" % text[:60], result.ok and want in sql_of(result),
              result.refusal or result.sql)
    # M04 PostgreSQL: a qualified SET column of UPDATE .. OUTPUT deleted loses its qualifier
    result = tr("UPDATE m_target SET m_target.qty = 1 OUTPUT deleted.qty WHERE id = 1", "postgres")
    check("OUTPUT deleted with a qualified SET column", result.ok and "SET qty = 1 FROM" in sql_of(result),
          result.refusal or result.sql)


def dml_input_checks(tsql, tsql_schema, schemas):
    """One text check per class of the write inputs; the engine cases are the dml/class_* corpus cases of the group
    ``inputs`` (tools/tsql_dml_cases.py). The N1 check does not depend on the core version: it adds a
    W01 of another rule that leaves no '' literal (as the L06 column form of ``col = ''`` and LEN do)."""
    from tsql_translator import tsql_literals

    dml = {target: schemas[("fixture", "dml", target)] for target in TARGETS}

    def tr(text, target, **options):
        return tsql.translate(text, tsql.Context(target, "write", dml[target], tsql.Options(**options)))

    def sql_of(result):
        return re.sub(r"\s+\)", ")", re.sub(r"\(\s+", "(", " ".join((result.sql or "").split())))

    # M02: a W01 that another rule raised stays after M02 rewrote a text literal
    original = tsql_literals.l06_warn

    def warn_too(root, rc):
        original(root, rc)
        if rc.oracle:
            rc.warn("W01", rule="OTHER", text="a W01 of another rule")

    tsql_literals.l06_warn = warn_too
    try:
        for text, want in (("UPDATE m_target SET qty = '5' WHERE id = 1", "SET QTY = 5 WHERE"),
                           ("UPDATE m_target SET qty = '' WHERE id = 1", "SET QTY = 0 WHERE"),
                           ("MERGE m_target AS t USING m_source AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET "
                            "qty = '7';", "SET QTY = 7")):
            result = tr(text, "oracle")
            check("M02 keeps the W01 of another rule (%s)" % text[:50],
                  result.ok and want in sql_of(result) and "W01" in {n.id for n in result.warnings},
                  (result.refusal or result.sql, [n.id for n in result.warnings]))
    finally:
        tsql_literals.l06_warn = original

    # M02: a text literal in parentheses is converted as the bare literal
    for text, target, want in (("UPDATE m_target SET qty = ('') WHERE id = 1", "postgres", "SET qty = 0 WHERE"),
                               ("UPDATE m_target SET qty = (('7')) WHERE id = 2", "oracle", "SET QTY = 7 WHERE"),
                               ("UPDATE orders SET discount_pct = ('') WHERE order_id = 1", "postgres", "R25")):
        result = tr(text, target)
        ok = (not result.ok and result.refusal.id == want) if want == "R25" else (result.ok and want in sql_of(result))
        check("%s on %s -> %s" % (text, target, want), ok, result.refusal or result.sql)

    # M02: float takes no blank after the sign (Msg 8114); bit, the int types, decimal and money take it
    for text, want in (("UPDATE products SET rating = '- 5' WHERE product_id = 1", "R25"),
                       ("UPDATE products SET rating = '+ 5' WHERE product_id = 1", "R25"),
                       ("UPDATE products SET rating = ' -5 ' WHERE product_id = 1", "SET rating = -5 WHERE"),
                       ("UPDATE orders SET discount_pct = '- 5' WHERE order_id = 1", "SET discount_pct = -5 WHERE"),
                       ("UPDATE orders SET is_priority = '- 1' WHERE order_id = 1", "SET is_priority = TRUE WHERE")):
        result = tr(text, "postgres")
        ok = (not result.ok and result.refusal.id == want) if want == "R25" else (result.ok and want in sql_of(result))
        check("%s -> %s" % (text, want), ok, result.refusal or result.sql)

    # K05: Oracle writes no PERSISTED; both targets keep NOT NULL of PERSISTED NOT NULL
    for text, target, want, absent in (
            ("CREATE TABLE z1 (a int, b int, c AS (a - b) PERSISTED)", "oracle", "c NUMBER(10) AS (a - b))",
             "PERSISTED"),
            ("CREATE TABLE z2 (a int, c AS (a * a) PERSISTED NOT NULL)", "oracle", "AS (a * a) NOT NULL)",
             "PERSISTED"),
            ("CREATE TABLE z2 (a int, c AS (a * a) PERSISTED NOT NULL)", "postgres",
             "GENERATED ALWAYS AS ((a * a)) STORED NOT NULL)", None),
            ("CREATE TABLE z3 (a int, c AS (a * 2) PERSISTED NOT NULL PRIMARY KEY)", "postgres",
             "STORED NOT NULL PRIMARY KEY)", None)):
        result = tr(text, target)
        check("%s on %s" % (text[:60], target),
              result.ok and want in sql_of(result) and (absent is None or absent not in sql_of(result)),
              result.refusal or result.sql)

    # K01, K02: smallmoney keeps the SQL Server range; ALTER COLUMN to smallmoney is R25
    for target, want in (("oracle", "a NUMBER(10,4) CHECK (a BETWEEN -214748.3648 AND 214748.3647)"),
                         ("postgres", "a numeric(10,4) CHECK (a BETWEEN -214748.3648 AND 214748.3647)")):
        result = tr("CREATE TABLE z4 (a smallmoney)", target)
        check("a smallmoney column on %s has the range CHECK" % target,
              result.ok and want in sql_of(result), result.refusal or result.sql)
    for text in ("ALTER TABLE orders ALTER COLUMN total_amount smallmoney",
                 "ALTER TABLE order_lines ALTER COLUMN discount smallmoney"):
        result = tr(text, "postgres")
        check("%s -> R25" % text, not result.ok and result.refusal.id == "R25", result.refusal or result.sql)

    # K01, Oracle: a text size over the STANDARD limit is R25 with the size that fits
    for text, want in (("CREATE TABLE z5 (a nvarchar(4000))", "R25"), ("CREATE TABLE z5 (a varchar(8000))", "R25"),
                       ("CREATE TABLE z5 (a nchar(1001))", "R25"), ("CREATE TABLE z5 (a char(2001))", "R25"),
                       ("ALTER TABLE customers ALTER COLUMN note nvarchar(3000)", "R25"),
                       ("CREATE TABLE z5 (a nvarchar(2000), b varchar(4000), c nchar(1000), d char(2000))", None)):
        result = tr(text, "oracle")
        check("%s on Oracle -> %s" % (text, want or "runs"),
              (result.ok and want is None) or (not result.ok and result.refusal.id == want
                                               and "MAX_STRING_SIZE" in result.refusal.message),
              result.refusal or result.sql)
    result = tr("CREATE TABLE z5 (a nvarchar(4000))", "postgres")
    check("nvarchar(4000) runs on PostgreSQL", result.ok, result.refusal or result.sql)

    # the M08 operand types of the batch: the Oracle blank guard of the query rules (NVL2(x, NVL(RTRIM(x), ' '),
    # NULL), meta tsql_rtrim) is a T02 wrapper, so a typed text column under it is typed
    from tsql_translator import tsql_dml
    guard = tsql_dml.exp.Anonymous(this="NVL2", expressions=[
        tsql_dml.exp.column("val"), tsql_dml.exp.Anonymous(this="NVL", expressions=[
            tsql_dml.exp.Anonymous(this="RTRIM", expressions=[tsql_dml.exp.column("val")]),
            tsql_dml.exp.Literal.string(" ")]), tsql_dml.exp.Null()])
    guard.meta["tsql_rtrim"] = True
    inner = tsql_dml._strip_wrappers(tsql_dml.exp.Upper(this=guard))
    check("M08: the Oracle blank guard of T02 is a wrapper (the operand under it is read)",
          isinstance(inner, tsql_dml.exp.Column) and inner.name == "val", inner.sql())


def version_guard(tsql):
    import sqlglot
    real = sqlglot.__version__
    try:
        sqlglot.__version__ = "30.24.0"
        status = tsql.status()
        check("version guard: another sqlglot version turns T-SQL off with the reason",
              status["available"] is False and "30.24.0" in (status["problem"] or ""), status)
        try:
            tsql.translate("SELECT 1 AS a", tsql.Context("oracle", "read", None, tsql.Options()))
            check("version guard: translate() raises Unavailable", False)
        except tsql.Unavailable:
            check("version guard: translate() raises Unavailable", True)
    finally:
        sqlglot.__version__ = real
    check("version guard: the right version turns T-SQL on", tsql.status()["available"] is True, tsql.status())


# -- part b: static checks -----------------------------------------------------------------------------------------

def _errors(value):
    """The error texts in an expect.mssql entry (the main and the check result)."""
    if isinstance(value, dict):
        return [v for k, v in value.items() if k == "error" and isinstance(v, str) and v] + [
            text for k, v in value.items() if k != "error" for text in _errors(v)]
    if isinstance(value, list):
        return [text for v in value for text in _errors(v)]
    return []


def corpus_structure_checks():
    """Static checks of the corpus and its tools, so that two defects of the merged
    batch cannot come back: (1) a SQL Server error of a corpus reference, or a declared ``known_error``, that the
    engine harness cannot class (check_tsql_engines.ERROR_CLASSES): two errors of no common class FAIL, so every
    error that a target must match needs a class; (2) a case file ``tools/*_cases.json`` that the corpus tool does
    not load, or a corpus case that a rebuild of the corpus (tools/tsql_corpus_from_probe.py) would drop."""
    import importlib.util
    import check_tsql_engines as engines
    names = {name for name, _, _, _ in engines.ERROR_CLASSES} | {"syntax"}
    unclassed, undeclared = collections.defaultdict(list), []
    for category in CATEGORIES:
        with open(CORPUS / ("%s.json" % category), encoding="utf-8") as handle:
            doc = json.load(handle)
        for case in doc["cases"]:
            expect = case["expect"]
            for target in TARGETS:
                entry = expect.get(target) or {}
                if entry.get("known_error") and entry["known_error"] not in names:
                    undeclared.append("%s %s: %s" % (case["id"], target, entry["known_error"]))
            # a target that runs without a declared difference must raise an error of the class of SQL Server's
            runs = [t for t in TARGETS if not (expect.get(t) or {}).get("refuse") and not (expect.get(t) or {}).get(
                "skip") and not (expect.get(t) or {}).get("known")]
            if not runs or (expect.get("mssql") or {}).get("skip"):
                continue
            for text in _errors(expect.get("mssql")):
                if not engines.error_classes("mssql", text):
                    found = re.search(r"Msg (\d+)", text)
                    unclassed[found.group(1) if found else text[:40]].append(case["id"])
    check("corpus: every SQL Server error that a running target must match has a class in ERROR_CLASSES",
          not unclassed, {k: v[:3] for k, v in sorted(unclassed.items())})
    check("corpus: every known_error is a class of ERROR_CLASSES (or syntax)", not undeclared, undeclared[:5])

    spec = importlib.util.spec_from_file_location("tsql_corpus_from_probe",
                                                  str(TOOL_DIR / "tools" / "tsql_corpus_from_probe.py"))
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    loaded = {path.resolve() for path in tool.case_files()}
    present = {path.resolve() for path in (TOOL_DIR / "tools").glob("*_cases.json")
               if path.name not in tool.CASE_INPUTS}
    check("corpus tool: every tools/*_cases.json is loaded (case_files), but the inputs of a case tool (CASE_INPUTS)",
          present <= loaded, sorted(p.name for p in present - loaded))
    files = {path.name for path in loaded}
    lost = collections.defaultdict(list)
    for category in CATEGORIES:
        with open(CORPUS / ("%s.json" % category), encoding="utf-8") as handle:
            doc = json.load(handle)
        kept = tuple("%s/%s" % (category, prefix) for prefix in tool.kept_prefixes(category))
        for case in doc["cases"]:
            source = (case.get("probe") or {}).get("file")
            if source == "%s.json" % category or source in files or (kept and case["id"].startswith(kept)):
                continue
            lost[source].append(case["id"])
    check("corpus tool: a rebuild keeps every corpus case (a probe case, a case of a case file or a case of a "
          "CORPUS_WRITERS tool)", not lost, {str(k): v[:3] for k, v in lost.items()})
    registered = tool.registered_rules()
    waiting = []
    for category in CATEGORIES:
        with open(CORPUS / ("%s.json" % category), encoding="utf-8") as handle:
            for case in json.load(handle)["cases"]:
                waiting += ["%s %s" % (case["id"], t) for t in TARGETS
                            if tool.owner_merged((case["expect"].get(t) or {}).get("skip"), registered)]
    check("corpus: no case skips a target for an owner whose rules are merged", not waiting,
          waiting[:5])
    inputs = sorted(name for name in tool.CASE_INPUTS if (TOOL_DIR / "tools" / name).exists())
    finish_ids = {c["id"] for c in json.loads(tool.FINISH_CASES.read_text(encoding="utf-8"))["cases"]}
    missing = {name: [c["id"] for c in json.loads((TOOL_DIR / "tools" / name).read_text(encoding="utf-8"))["cases"]
                      if c["id"] not in finish_ids][:3] for name in inputs}
    check("corpus tool: the cases of every case-tool input (CASE_INPUTS) are in the finish case file",
          not any(missing.values()), missing)

    # the fixture SQL and catalogue that a rebuild writes (a rebuild dropped the order_notes block of P4,
    # the loc_part table of P5 and the identity flags of the dml catalogue): the extras of the tool itself always,
    # the whole output when the probe folder is here
    def blocks(text):
        return [b for b in text.split("\n/\n") if b.strip()]

    extras = TOOL_DIR / "tests" / "tsql_fixture" / "extras"
    wrong = []
    for engine in ("mssql", "postgres", "oracle"):
        want = tool.extras_text("query", engine, tool.P4_QUERY_EXTRAS.get(engine, []) + tool.QUERY_EXTRAS[engine])
        if (extras / ("query.%s.sql" % engine)).read_text(encoding="utf-8") != want:
            wrong.append("query.%s.sql" % engine)
        for category, added in (("dates", tool.DATES_EXTRAS), ("dml", tool.P5_DML_EXTRAS)):
            have = blocks((extras / ("%s.%s.sql" % (category, engine))).read_text(encoding="utf-8"))
            tail = blocks(tool.extras_text(category, engine, added.get(engine, [])))[1:]
            if have[-len(tail):] != tail:
                wrong.append("%s.%s.sql" % (category, engine))
    check("corpus tool: the extras files hold the extras of the tool (QUERY_EXTRAS with P4_QUERY_EXTRAS, "
          "DATES_EXTRAS and P5_DML_EXTRAS at the end)", not wrong, wrong)
    import sqlglot
    if tool.PROBE.is_dir() and sqlglot.__version__ == "30.23.0":
        changed = [relative for relative, text in tool.fixture_files(tool.PROBE, sqlglot).items()
                   if (TOOL_DIR / "tests" / relative).read_text(encoding="utf-8") != text]
        check("corpus tool: a rebuild writes the fixture SQL and schema_fixture.json of the repository unchanged",
              not changed, changed)
    else:
        print("NOTE  corpus tool: no probe folder %s (or not sqlglot 30.23.0): the fixture rebuild is not compared"
              % tool.PROBE)


def static_substitution_check():
    """A variable value that is an expression went into the SQL with no parentheses ((x - 1) * 2
    became x - 1 * 2). Every substitution of the V01 functions of tsql.py (from _assign to the V01 constants) must go
    through _v01_put, which wraps a value that is not atomic: the only AST replace there is the one in _v01_put."""
    text = (TOOL_DIR / "tsql_translator" / "tsql.py").read_text(encoding="utf-8")
    start = text.index("    def _assign(var, value")
    end = text.index("    # -- V01 constants")
    first = text[:start].count("\n") + 1
    calls = [(first + i, line.strip()) for i, line in enumerate(text[start:end].splitlines())
             if re.search(r"\b\w+\.replace\(", line)]
    check("B static K1: every substitution of a value in the V01 functions goes through _v01_put (%d replace call(s))"
          % len(calls), [c[1] for c in calls] == ["old.replace(new)"], calls)
    body = text[text.index("    def _v01_put("):text.index("    def _v01_put(") + 400]
    check("B static K1: _v01_put wraps the value with _v01_atom", "new = _v01_atom(value)" in body, body[:200])


def write_conversion_check():
    """group write: every value that a write assigns to a column goes through one
    conversion point, and an independent coverage check proves it. Static: tsql.py calls ``assign_conversion`` and
    then ``assign_coverage`` before the P8 walk and ``final_write_check`` after P12; the L01 write context reads the
    column mark (tools/tsql_write_matrix.py) gives every target of its converted column the decision of a conversion (a
    decimal into a text column, X09; a date text under SET DATEFORMAT dmy into datetime, L01), read from the targets
    that
    ``tsql_expr.assignment_slots`` finds without ``write_values``. Mutation: a ``write_values`` that misses values
    (no list; the last group dropped; the second and later rows or branches dropped; nothing for a DISTINCT source)
    makes every write whose list changed a refusal (R25 of the coverage check), never a translation. Shapes: the
    INSERT, UPDATE and MERGE forms with a decimal into a text column translate with a decision on every target, or
    are refused by a rule (not by the coverage check). Corpus: no write case of the corpus is refused by the coverage
    check."""
    dates = (TOOL_DIR / "tsql_translator" / "tsql_dates.py").read_text(encoding="utf-8")
    expr = (TOOL_DIR / "tsql_translator" / "tsql_expr.py").read_text(encoding="utf-8")
    core = (TOOL_DIR / "tsql_translator" / "tsql.py").read_text(encoding="utf-8")

    def body(text, name):
        start = text.index("\ndef %s(" % name)
        end = text.find("\ndef ", start + 1)
        return text[start:end if end > 0 else len(text)]
    gone = [name for name in ("_insert_pairs", "_insert_column_values", "x09_into_text") if "def %s(" % name in expr]
    gone += [name for name in ("_insert_select", "_insert_column") if "def %s(" % name in dates]
    check("B static W: no other reader of INSERT / MERGE values is left", not gone,
          gone)
    context = body(dates, "_literal_context")
    check("B static W: the L01 write context of an INSERT value reads the tsql_write_column mark",
          'meta_get("tsql_write_column")' in context and "exp.Values" not in context, context[-600:])
    pipeline = core[core.index("    def _pipeline("):]
    order = [pipeline.find(call) for call in ("tsql_expr.assign_conversion(root, rc)",
                                              "tsql_expr.assign_coverage(root, rc)",
                                              "walk(root, tsql_expr.once_rules(P8_RULES, rc), rc)",
                                              "walk(root, tsql_expr.once_rules(P12_RULES, rc), rc)",
                                              "tsql_expr.final_write_check(root, rc)", "root.sql(dialect=dialect")]
    check("B static W: tsql.py calls assign_conversion, assign_coverage, the walks (each rule counted for the random "
          "values of a write: once_rules), final_write_check, the generator in this order",
          0 <= order[0] and order == sorted(order), order)
    walks = re.findall(r"walk\(root, ([^\n]*), rc\)", pipeline[:pipeline.find("tsql_expr.final_write_check(")])
    check("B static W: every rule walk of P8 to P12 goes through once_rules",
          len(walks) == 5 and all(w.startswith("tsql_expr.once_rules(P") for w in walks), walks)
    from tsql_translator import tsql
    from tsql_translator import tsql_expr
    from tsql_translator import tsql_schema
    sys.path.insert(0, str(TOOL_DIR / "tools"))
    import tsql_write_matrix as matrix
    with open(CORPUS / "schema_fixture.json", encoding="utf-8") as handle:
        docs = json.load(handle)["catalogues"]["dml"]
    contexts = {t: tsql.Context(target=t, mode="write", schema=tsql_schema.build(docs[t]), options=tsql.Options())
                for t in TARGETS}
    seen = []
    coverage = tsql_expr.assign_coverage

    def recording(root, rc):
        seen.append([(c.name.lower() if c is not None else None, n.meta_get("tsql_assign"))
                     for c, n, _, _ in tsql_expr.assignment_slots(root, rc)])
        return coverage(root, rc)

    def slots(text, target):
        del seen[:]
        tsql_expr.assign_coverage = recording
        try:
            result = tsql.translate(text, contexts[target])
        finally:
            tsql_expr.assign_coverage = coverage
        return result, (seen[0] if seen else [])

    def coverage_refusal(result):
        return not result.ok and result.refusal.id == "R25" and "(write coverage:" in result.refusal.message

    texts = []
    for syntax, template, alias, _, values_only in matrix.SYNTAXES:
        texts.append((syntax, "X09", template.replace("{t}", "t_vc40").replace("{v_as}", "0.50 AS v1").replace(
            "{v_names}", "v1").replace("{v}", "0.50"), "t_vc40"))
        texts.append((syntax, "L01", "SET DATEFORMAT dmy; " + template.replace("{t}", "t_dtm").replace(
            "{v_as}", "'2030-05-01' AS v1").replace("{v_names}", "v1").replace("{v}", "'2030-05-01'"), "t_dtm"))
    for syntax, template, alias, _, values_only, _ in matrix.PAIR_SYNTAXES:
        texts.append((syntax, "X09", template.replace("{t}", "t_vc40").replace("{v}", "0.50").replace("{w}", "0.25"),
                      "t_vc40"))
    missed = []
    for syntax, rule, text, column in texts:
        for target in TARGETS:
            result, found = slots(text, target)
            mine = [how for name, how in found if name == column]
            if not result.ok and result.refusal.id == "R25" and "the conversion table refuses it" in \
                    result.refusal.message:
                continue
            if not result.ok or not mine or any(how not in ("cast", "later") for how in mine):
                missed.append((syntax, rule, target, result.refusal and result.refusal.id, found))
    check("B static W: every target of the converted column of each write syntax of the write matrix has the "
          "decision of a conversion (X09, L01), or the refusal of the measured conversion table, on both targets (%d "
          "syntaxes)"
          % (len(matrix.SYNTAXES) + len(matrix.PAIR_SYNTAXES)), not missed, missed[:4])

    original = tsql_expr.write_values

    def no_list(stmt, rc):
        return []

    def last_dropped(stmt, rc):
        return original(stmt, rc)[:-1]

    def first_rows_only(stmt, rc):
        return [g._replace(values=g.values[:1]) for g in original(stmt, rc)]

    def no_distinct(stmt, rc):
        source = stmt.expression if isinstance(stmt, tsql.exp.Insert) else None
        if source is not None and any(s.args.get("distinct") for s in source.find_all(tsql.exp.Select)):
            return []
        return original(stmt, rc)
    survived = []
    for name, mutant in (("no list", no_list), ("last group dropped", last_dropped),
                         ("first row or branch only", first_rows_only), ("nothing for DISTINCT", no_distinct)):
        for syntax, rule, text, column in texts:
            for target in TARGETS:
                lists = []

                def spy(stmt, rc, mutant=mutant):
                    full, cut = original(stmt, rc), mutant(stmt, rc)
                    lists.append(sum(len(g.values) for g in full) != sum(len(g.values) for g in cut))
                    return cut
                tsql_expr.write_values = spy
                try:
                    result = tsql.translate(text, contexts[target])
                finally:
                    tsql_expr.write_values = original
                if lists and lists[0] and not coverage_refusal(result):
                    survived.append((name, syntax, rule, target, result.ok, result.refusal and result.refusal.id))
    check("B static W: a write_values that misses values (no list, the last group, the later rows or branches, a "
          "DISTINCT source) is refused by the coverage check in every write syntax, never translated", not survived,
          survived[:6])

    from tsql_translator import tsql_dates
    from tsql_translator import tsql_dml
    converted = {
        "_into_text": ("UPDATE w_matrix SET t_vc40 = s_dec WHERE id = 1",
                       "INSERT INTO w_matrix (id, t_vc40) SELECT 9, s_dec FROM w_matrix WHERE id = 1",
                       "INSERT INTO w_matrix (id, t_vc40) SELECT 9, s_dec FROM w_matrix WHERE id = 1 UNION ALL "
                       "SELECT 10, s_dec FROM w_matrix WHERE id = 1",
                       "INSERT INTO w_matrix (id, t_vc40) VALUES (9, 0.50)",
                       "MERGE INTO w_matrix AS t USING (SELECT 1 AS id) AS s ON t.id = s.id WHEN MATCHED THEN UPDATE "
                       "SET t_vc40 = 0.50;"),
        "_into_typed": ("UPDATE w_matrix SET t_int = s_dec WHERE id = 1",
                        "INSERT INTO w_matrix (id, t_ti) SELECT 9, s_int FROM w_matrix WHERE id = 1",
                        "INSERT INTO w_matrix (id, t_int) SELECT 9, '17'",
                        "INSERT INTO w_matrix (id, t_int) VALUES (9, 2.7)",
                        "UPDATE w_matrix SET t_dec = s_bit WHERE id = 1",
                        "UPDATE w_matrix SET t_date = s_dtm WHERE id = 1"),
        "_into_uuid": ("UPDATE w_matrix SET t_uid = s_vc WHERE id = 1",
                       "INSERT INTO w_matrix (id, t_uid) VALUES (9, '6f9619ff-8b86-d011-b42d-00c04fc964ff')",
                       "INSERT INTO w_matrix (id, t_uid) VALUES (9, '6f9619ff-8b86-d011-b42d-00c04fc964ff'), (10, "
                       "'6f9619ff-8b86-d011-b42d-00c04fc964ff')"),
    }
    later = {
        tsql_expr.x06_into_int: ("INSERT INTO w_matrix (id, t_int) VALUES (9, 2.7), (10, 1.2)",
                                 "INSERT INTO w_matrix (id, t_ti) VALUES (9, 1.5), (10, 2)"),
        tsql_expr.x15_into_bit: ("UPDATE w_matrix SET t_bit = 2 WHERE id = 1",
                                 "INSERT INTO w_matrix (id, t_bit) VALUES (9, 2)",
                                 "UPDATE w_matrix SET t_bit = s_dec WHERE id = 1",
                                 "INSERT INTO w_matrix (id, t_bit) SELECT 9, 'true'"),
        tsql_dates.l01_literal: ("SET DATEFORMAT dmy; INSERT INTO w_matrix (id, t_dtm) VALUES (9, '2030-05-01')",
                                 "SET DATEFORMAT dmy; UPDATE w_matrix SET t_dtm = '2030-05-01' WHERE id = 1",
                                 "SET DATEFORMAT dmy; INSERT INTO w_matrix (id, t_dtm) SELECT 9, '2030-05-01'"),
        tsql_dml.m02_text_values: ("UPDATE w_matrix SET t_int = '' WHERE id = 1",
                                   "INSERT INTO w_matrix (id, t_mon) VALUES (9, '')"),
        tsql_dml.m02_values_types: ("INSERT INTO w_matrix (id, t_vc40) VALUES (9, 1.5), (10, 2)",),
    }

    def same(a, b):
        return (a.ok, a.sql if a.ok else a.refusal.id) == (b.ok, b.sql if b.ok else b.refusal.id)

    def noop(node, rc):
        return None
    passed, idle = [], []
    for name, texts in converted.items():
        real = getattr(tsql_expr, name)
        caught = 0
        for text in texts:
            for target in TARGETS:
                wanted = tsql.translate(text, contexts[target])
                setattr(tsql_expr, name, lambda *args, **kwargs: False)
                try:
                    result = tsql.translate(text, contexts[target])
                finally:
                    setattr(tsql_expr, name, real)
                caught += coverage_refusal(result)
                if not coverage_refusal(result) and not same(result, wanted):
                    passed.append((name, text[:60], target, result.ok, result.refusal and result.refusal.id))
        if not caught:
            idle.append(name)
    steps = ("P8_RULES", "P9_RULES", "P12_RULES")
    for fn, texts in later.items():
        caught = 0
        for text in texts:
            for target in TARGETS:
                wanted = tsql.translate(text, contexts[target])
                saved = {step: getattr(tsql, step) for step in steps}
                try:
                    for step, rules in saved.items():
                        setattr(tsql, step, [dataclasses.replace(r, fn=noop) if r.fn is fn else r for r in rules])
                    result = tsql.translate(text, contexts[target])
                finally:
                    for step, rules in saved.items():
                        setattr(tsql, step, rules)
                caught += coverage_refusal(result)
                if not coverage_refusal(result) and not same(result, wanted):
                    passed.append((fn.__name__, text[:60], target, result.ok, result.refusal and result.refusal.id))
        if not caught:
            idle.append(fn.__name__)
    check("B static W: a conversion function that returns early (_into_text, _into_typed, _into_uuid) or a later rule "
          "that does nothing (X06, X15, L01, M02) leaves a value without a decision, and the write is refused by the "
          "coverage check; "
          "a mutant that changes no translation is the same translation", not passed and not idle,
          (passed[:5], idle))

    shapes = (
        ("INSERT INTO w_matrix (id, t_vc40) VALUES (9, 0.50)", True),
        ("INSERT INTO w_matrix (id, t_vc40) VALUES (9, 0.50), (10, 0.25)", True),
        ("INSERT INTO w_matrix (id, t_vc40) SELECT 9, s_dec FROM w_matrix WHERE id = 1", True),
        ("INSERT INTO w_matrix (id, t_vc40) (SELECT 9, s_dec FROM w_matrix WHERE id = 1)", True),
        ("INSERT INTO w_bag (t_vc40) SELECT s_dec FROM w_matrix UNION SELECT 0.50", True),
        ("INSERT INTO w_bag (t_vc40) SELECT s_dec FROM w_matrix UNION ALL SELECT 0.50", True),
        ("INSERT INTO w_bag (t_vc40) SELECT s_dec FROM w_matrix INTERSECT SELECT 0.50", True),
        ("INSERT INTO w_bag (t_vc40) SELECT s_dec FROM w_matrix EXCEPT SELECT 0.50", True),
        ("INSERT INTO w_bag (t_vc40) SELECT DISTINCT s_dec FROM w_matrix", True),
        ("INSERT INTO w_bag (t_vc40) SELECT TOP 1 s_dec AS v FROM w_matrix ORDER BY v", True),
        ("INSERT INTO w_bag (t_vc40) SELECT TOP 1 s_dec FROM w_matrix ORDER BY 1", True),
        ("INSERT INTO w_bag (t_vc40) SELECT TOP 1 s_dec FROM w_matrix ORDER BY s_dec", True),
        ("INSERT INTO w_matrix (id, t_vc40) SELECT id + 10, s_dec AS v FROM w_matrix WHERE id IN (2, 3) ORDER BY v",
         True),
        ("INSERT INTO w_matrix (id, t_vc40) SELECT k.*, 0.50 FROM w_key AS k", True),
        ("INSERT INTO w_matrix (id, t_vc40) SELECT * FROM (SELECT 9 AS id, 0.50 AS v) AS d", True),
        ("WITH c AS (SELECT 9 AS id, 0.50 AS v) INSERT INTO w_matrix (id, t_vc40) SELECT * FROM c", True),
        ("WITH c AS (SELECT 9 AS id, 0.50 AS v) INSERT INTO w_matrix (id, t_vc40) SELECT id, v FROM c", True),
        ("INSERT INTO t_alt SELECT 9, 0.50", True),
        ("INSERT INTO w_matrix (id, t_vc40) OUTPUT inserted.id VALUES (9, 0.50)", True),
        ("INSERT INTO w_matrix (id, t_vc40) OUTPUT inserted.id INTO w_key (id) VALUES (9, 0.50)", False),
        ("INSERT INTO w_matrix (id, t_vc40) EXEC dbo.some_proc", False),
        ("UPDATE w_matrix SET t_vc40 = 0.50 WHERE id = 1", True),
        ("UPDATE m SET t_vc40 = s.s_dec FROM w_matrix AS m JOIN w_matrix AS s ON s.id = m.id WHERE m.id = 1", True),
        ("WITH c AS (SELECT id, t_vc40 FROM w_matrix) UPDATE c SET t_vc40 = 0.50 WHERE id = 1", True),
        ("UPDATE w_matrix SET t_vc40 += 0.50 WHERE id = 1", True),
        ("MERGE INTO w_matrix AS t USING (SELECT 1 AS id) AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET t_vc40 = "
         "0.50;", True),
        ("MERGE INTO w_matrix AS t USING (SELECT 9 AS id) AS s ON t.id = s.id WHEN NOT MATCHED THEN INSERT (id, "
         "t_vc40) VALUES (s.id, 0.50);", True),
        ("MERGE INTO w_matrix AS t USING (SELECT 1 AS id) AS s ON t.id = s.id WHEN NOT MATCHED BY SOURCE AND t.id = 3 "
         "THEN UPDATE SET t_vc40 = 0.50;", True),
        ("MERGE INTO w_matrix AS t USING (SELECT 1 AS id) AS s ON t.id = s.id WHEN MATCHED AND t.id = 2 THEN DELETE "
         "WHEN MATCHED THEN UPDATE SET t_vc40 = 0.50;", True),
    )
    wrong = []
    for text, runs in shapes:
        for target in TARGETS:
            result, found = slots(text, target)
            column = "v" if "t_alt" in text else "t_vc40"
            decided = [how for name, how in found if name == column]
            ok = (result.ok and decided and all(how in ("cast", "later") for how in decided)) if runs else (
                not result.ok and not coverage_refusal(result))
            if not ok:
                wrong.append((text[:60], target, result.refusal and (result.refusal.id, result.refusal.message[:80]),
                              found))
    check("B static W: the INSERT, UPDATE and MERGE shapes (VALUES, SELECT, set operations, DISTINCT, TOP, ORDER BY, "
          "*, CTE, no column list, OUTPUT, UPDATE FROM, a CTE target, +=, every MERGE clause) decide every target or "
          "are refused by their rule (%d shapes)" % len(shapes), not wrong, wrong[:4])

    schemas = load_schemas(tsql_schema)
    refused = []
    for case in load_corpus(CATEGORIES):
        if case["mode"] != "write":
            continue
        for target in TARGETS:
            if case_schema(schemas, case, target) is None:
                continue
            result = translate_case(tsql, schemas, case, target, frozenset())
            if coverage_refusal(result):
                refused.append((case["id"], target, result.refusal.message[:120]))
    check("B static W: no write case of the corpus is refused by the coverage check (every target decided)",
          not refused, refused[:5])

    import sqlglot
    from tsql_translator import tsql_base
    from tsql_translator import tsql_dml
    from sqlglot import exp as sexp

    def raw_update(root, rc):
        if not isinstance(root, sexp.Update):
            return None
        raw_eq = sqlglot.parse_one("UPDATE w_matrix SET t_int = 2.7", read="tsql").expressions[0]
        return sexp.Update(this=root.this.copy(), expressions=[raw_eq], where=root.args.get("where"))
    raw_update.__name__ = "raw_update"
    passed = []
    saved = tsql.P12_RULES
    for wrapped in (True, False):
        rule = tsql_base.Rule("M99", tsql_dml.keeps_check(raw_update) if wrapped else raw_update, modes=("write",),
                              name="a rule that builds its own SET value")
        try:
            tsql.P12_RULES = saved + [rule]
            for target in TARGETS:
                result = tsql.translate("UPDATE w_matrix SET t_int = 2.7 WHERE id = 1", contexts[target])
                if not coverage_refusal(result):
                    passed.append((wrapped, target, result.ok, " ".join((result.sql or "").split())[:80]))
        finally:
            tsql.P12_RULES = saved
    check("B static W: a P12 rule that builds a new SET value (t_int = 2.7, no conversion) is refused by the final "
          "slot check, also when keeps_check wraps it", not passed, passed)


def static_group_checks():
    """The static checks of the G0 interfaces and of the build groups GA to GG,
    one module per group in ``tests/static_checks`` (its registry runs them in group order; each group also runs
    alone with ``tests/static_checks/run.py``)."""
    if str(TOOL_DIR / "tests") not in sys.path:
        sys.path.insert(0, str(TOOL_DIR / "tests"))
    import static_checks
    static_checks.run(check)


def part_b():
    static_substitution_check()
    write_conversion_check()
    static_group_checks()
    corpus_structure_checks()


# -- main ----------------------------------------------------------------------------------------------------------

def main(argv=None):
    global verbose
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--part", choices=("a", "b", "all"), default="all")
    parser.add_argument("--category", action="append", choices=CATEGORIES)
    parser.add_argument("--only", help="case ids (category/id or id), comma-separated")
    parser.add_argument("--rule", help="only the cases that carry a rule id with this prefix (N06, Q, R16)")
    parser.add_argument("--disable-rule", action="append", help="negative control: rule or refusal id to skip")
    parser.add_argument("--gate", action="store_true", help="a null golden translation is a FAIL")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--fake-sqlglot-version", help="negative control NC9: pretend this sqlglot version")
    args = parser.parse_args(argv)
    verbose = args.verbose
    if args.fake_sqlglot_version:
        import sqlglot
        sqlglot.__version__ = args.fake_sqlglot_version
    from tsql_translator import tsql
    if not check("tsql is available (%s)" % (tsql.PROBLEM or "sqlglot %s" % tsql.SQLGLOT_VERSION), tsql.AVAILABLE,
                 tsql.PROBLEM):
        print("FAILED: %d" % len(failures))
        return 1
    from tsql_translator import tsql_base, tsql_owner, tsql_schema
    # the run-time provenance of the checks (off in the default path), and the fast walks of a translation for the
    # checks that call the rules outside one
    with tsql_owner.instrumented(), tsql_base.walks():
        if args.part in ("a", "all"):
            cases, schemas, serial = part_a_corpus(tsql, tsql_schema, args)
            if not args.only and not args.rule and not args.disable_rule:
                unit_checks(tsql, tsql_schema, schemas, cases, serial)
                version_guard(tsql)
        if args.part in ("b", "all"):
            sys.path.insert(0, str(TOOL_DIR / "tests"))
            part_b()
    not_run = getattr(sys.modules.get("static_checks"), "NOT_RUN", None)
    if not_run:
        print("NOT RUN: %d check(s) did not run in this environment (no PASS): %s" % (len(not_run), "; ".join(not_run)))
    print("%s: %d failed check(s)" % ("FAILED" if failures else "OK", len(failures)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
