#!/usr/bin/env python3
"""Read-CAST matrix of: source types x edge
values x source shapes x target types x syntax forms, the implicit conversion edges of the edge pass, and a held-out
cell set, with SQL Server 2022 references.

usage: python tools/tsql_read_cast_matrix.py --list [--set SET] [--only KEY,..]
       python tools/tsql_read_cast_matrix.py --static [--set SET] [--code DIR] [--out FILE] [--only KEY,..]
       python tools/tsql_read_cast_matrix.py --measure --db NAME --out FILE [--set SET] [--code DIR] [--only KEY,..]
                                             [--assign] [--env-dir DIR]
       python tools/tsql_read_cast_matrix.py --report FILE [--base FILE] [--out FILE.md]
       python tools/tsql_read_cast_matrix.py --allowlist --measured FILE[,FILE..] [--allow-base FILE]
                                             [--allow-out FILE] [--loud refuse|allow] [--details FILE]
       python tools/tsql_read_cast_matrix.py --held-out-gate FILE

The conversion owner (``tsql_convert``) certifies each (source type, target type, target engine, mode, syntax class,
source shape) with one entry of a generated table, and refuses a conversion that the table does not certify. This
tool measures the evidence of those entries. ``--set`` selects the cells: "cast" (the default), "implicit",
"held-out", "required", "required-write" or "all".

The "cast" cells. A cell is one statement ``SELECT <form>(<value> AS <type>) AS v`` that converts exactly one value
(SQL Server stops at the first error):

* the source types (SOURCES): one column of each type of the edge-value table ``w_edge`` of the dml fixture
  (``tools/tsql_corpus_from_probe.py`` W_EDGE_COLUMNS: tinyint to char(10)), and time(3), datetimeoffset(3) and
  nchar(10), which have no fixture column (their values are typed texts: EXPR_SOURCES);
* the edge values (``W_EDGE_ROWS``): the range ends, the rounding edges and the text grammars of each type, in every
  shape; the one exception is
  the random pick of the volatile shape, which reads v1 (an edge value out of the range of a target makes the
  conversion of the membership rows raise by the order of evaluation, so the cell would measure chance);
* the shapes of the value (SHAPES): the column itself, a literal, a typed text, a variable, a derived table, a CTE, a
  VALUES row, a union with another type, a nested set operation, CASE, IIF, COALESCE, a scalar subquery, a random
  choice of two rows (``volatile``: the check is the membership of the result in the converted rows, so a value that
  mixes two evaluations fails), NEXT VALUE FOR, and a CTE that has the name of a catalogue table (``cte_shadow``);
  a typed-text source takes every shape that needs no row of ``w_edge``;
* the shape key of a cell (``SHAPE_KEYS``): the source shape that the conversion owner looks up for the converted
  operand (``tsql_edges.shape_of``: "literal", "column" or "expression"), so that literal evidence never certifies a
  column lowering;
* the target types (TARGET_TYPES: the census of the conversion judge, 23 types, decimal(10,3) and
  nchar(5));
* the forms (FORMS): CAST and TRY_CAST for the column, literal and typed-text shapes, CAST for the others; CONVERT and
  TRY_CONVERT (no style) for the column shape of v1. A uniqueidentifier result is read as ``CAST(.. AS varchar(36))``,
  with its case (no LOWER).

The listed "cast" cells:
the sibling pairs of the census (``tools/tsql_read_cast_siblings.json``, ``sibling_cells``: each
exact pair that a family entry allowed for the corpus and the gates with no cell of its own, so that the measured
parameters of each family cover the parameters that the corpus looks up), the cells of the parameter classes, and the
cells that group GT asked for (``requested_cells``: AM/PM texts, datetimeoffset values with offsets, time to
datetimeoffset, offsets out of range).

The "implicit" cells: one
value a of a source type at each of its edge values and one value b of another type, in a comparison, a simple CASE,
IN (list), IN (subquery), >= ALL, BETWEEN, the results of CASE, COALESCE, IIF, CHOOSE and GREATEST, ISNULL and the
LAG default (the first type wins), NULLIF, +, a function argument (LEN, DATEADD), LIKE, UNION ALL and a VALUES row,
for every ordered pair of the sources that SQL Server converts implicitly (``implicit_allowed``); a as a column (or a
typed text) with b a typed text, and a as a literal with b a column. SQL Server gives the type of a, of b and of the
result of the edge (``SQL_VARIANT_PROPERTY`` of a CASE of the two, or of the ISNULL), so the generator knows which side
converts to which type.

The "held-out" cells (``HELD_PREFIX``): sibling types of the sources and the targets (varchar(5), varchar(max),
decimal(10,3), datetime2(0) and (7), time(0) and (7), datetimeoffset(0) and (7) ..), texts that no training cell has
(full-width digits, NBSP, two offsets, style 100 ..), bare literals at the edges of the float and decimal ranges, and
partner edge values in a union and a COALESCE. ``--allowlist`` never reads them; ``--held-out-gate`` scores a
measurement of them with the generated table installed.

The "required" cells: the cells
that a key must hold before a CAST or TRY_CAST entry of a number family to a number type, datetime or smalldatetime
(``required_pair``: the pairs that ``tsql_facts.final`` plans) is certified. The key (``required_key``): the source
family and its parameter class, the target family and its class, the shape key and the syntax class; the engine is
the target of the measurement; an edge context of a bounds pair reads no CAST entry (it is refused until required
cells of its context exist) and "assign" reads the write set (``required_write_cells``). For each target type of
``REQUIRED_TARGETS`` (one per decimal class) and each source type (``REQUIRED_SOURCES`` and, per decimal class, the
widest precision with scale 0, with the scale that reaches the greatest bound of the target and with the scale that
reaches its grid: ``_decimal_sources``; and the members that cover each distinct scale behaviour of a source class:
``_scale_sources``), and for the other members of each decimal class the members that
``class_bound_targets`` adds, the values (``required_points``) are the source values below, at and above
each point where the plan of ``tsql_facts.final`` changes its result, in the source representation (the binary64 or
binary32 neighbours, ``math.nextafter``; the decimal neighbours at the scale of the source): just inside and just
outside each bound, a grid midpoint and its negative, the second carry and the day carry of datetime (also of a
negative day) and the day carry of smalldatetime; a value between the bound and the point of the error (the check
order: "round, then check"); the range ends of the source, zero and the least value that is not zero. Each value is
a literal (``req_lit``: a literal of the source type only, an int, a decimal literal of the class, a money literal, a
float literal), a typed value ``CAST(<literal> AS <source type>)`` (``req_expr``) and the column of a derived table
of it (``req_col``), with CAST and TRY_CAST. The expected result of a cell (``required_expect``) is the facts model
of the plain text of the value: ``tsql_facts.source_value`` (a float literal is its binary64 value) and then
``tsql_facts.convert``, one plan for literals and run-time values; TRY_CAST gives NULL where CAST raises.

``--list`` prints the cell ids (``--only`` keeps the cells whose shape, source key, tag, target type, form, context
or id is in the list). ``--static`` translates every cell in-process on both targets with the translator of
``--code`` and no engine: a refusal whose message has "internal:" or "internal error" (the internal-refusal gate) and
a translation that names a random value or a sequence more often than the T-SQL does (``COPIED``) fail; it exits 1
when one fails. ``--measure`` runs each cell on SQL Server 2022 (the reference), and on Oracle XE and PostgreSQL 16
with the translation of ``--code`` (the catalogue is always the one of this tree), each in a rolled-back transaction
of the private dml database NAME (``check_tsql_engines.py --db-prefix P --keep-dbs --category dml`` builds
``P_dml``), and writes one JSON line per cell: the SQL Server types of the values (``SQL_VARIANT_PROPERTY``), the
status per target (PASS, KNOWN, REFUSED_OK, REFUSED, LOUD, ERR_CLASS, SILENT: the judge of
``tools/tsql_write_matrix.py``, with the strict compare of the harness) and the translation. The sequence counters
go back to their start before each NEXT VALUE FOR cell. ``--assign`` adds the assignment column on SQL Server only:
the value of each CAST cell of the column shape written into a temporary table of the target type, compared with the
CAST (SAME, or DIFF where SQL Server's assignment conversion is not its CAST). ``--report`` prints the counts, the
failing cells per shape and target type, the implicit cells per context and, with ``--base``, the moves against
another measurement.

``--allowlist`` writes the conversion table from the measurements through ``tsql_convert.allow_text`` (the one
format owner; ``--allow-base``, default ``tsql_convert_allow.py`` of this tree, is the table that the measured
translator used: the seed of ``python tsql_convert.py --seed`` for a certification, because a refusal never certifies
and the refusals of a generated table would only refuse again; the tool stops when a measurement was made with
another table, ``allow_sha256`` of its meta). The rules (``allowlist_entries``):

* an ERR_CLASS cell (both engines raise errors of no common class) stops the run as a judge gap: the error classes of
  ``check_tsql_engines.ERROR_CLASSES`` must be closed before a table is written;
* each cell and target belongs to the entry that ``tsql_convert.lookup`` finds in the base for (the measured source
  type, the target type, the engine, "read", the syntax class, the shape key);
* a cell of a context shape (``CONTEXT_SHAPES``: VALUES, a union, CASE, IIF, COALESCE, the volatile IN) that fails
  where a cell of an isolating shape with the same value, form, target type and shape key passes is a context defect
  of the edge context that owns the construct, not a failure of the conversion pair (measured);
* the refusing statuses are SILENT and, with ``--loud refuse`` (the default, ``LOUD_DEFAULT``), LOUD; ``--loud
  allow`` keeps a pair whose bad cells are only LOUD (the target raises an error where SQL Server returns a value).
  An exact pair with a refusing cell gets a ``refuse`` entry of its own for its shape key; the summary counts the
  pairs that the LOUD rule alone refuses, and lists the literal-shape refusals as literal defects (the owner of the
  literal, not the conversion);
* a family entry is certified for a shape key only by a PASS (or a KNOWN of at most one microsecond:
  ``certify_status``) of that shape and no SILENT member: a SILENT member, or no PASS, gives the family a ``refuse``
  entry of that shape (an unmeasured sibling could take the same recipe); REFUSED and REFUSED_OK
  cells never certify a recipe; a family that is certified for some shapes only is written as one entry per shape
  (no shape-free entry, so a lookup of another shape finds nothing and refuses);
* an allowed read entry (CAST or TRY_CAST in mode read or "*") that no cell measured gets a ``refuse`` entry with the
  evidence ``UNMEASURED`` (measured.counts);
* a text family to datetimeoffset is certified for the literal shape only;
* the required cells (``RequiredCheck``, the bounds design, step 4): a passing cell of a CAST or TRY_CAST entry of a
  ``required_pair`` certifies only when the required key of its source and target (``required_key``, its shape and
  syntax, on its engine) is complete: every required cell of the key is measured with the T-SQL of the generator,
  passes (``certify_status``; a cell whose model result is a raise also passes when the translator refuses it with
  the SQL Server message of its reference, ``refused_raise``), has the measured source type of the key, and SQL
  Server gives the result of the facts model (``required_problem``). A key with a missing or failing required cell
  certifies nothing, also when its other cells pass: the shape is refused (``REQUIRED_TEXT``, evidence
  ``REQUIRED_REFUSED`` and the cells) or keeps the parameter classes of its complete keys only. A certified entry of
  such a pair carries the mark "required:<cells>"
  (``required_mark``) before its evidence. An entry of another syntax class of a ``_bounds_pair`` certifies only
  from the required cells of its own context: an "assign" entry (mode
  write) of a shape is certified by the write set ("required-write": each required value of the pair written by
  INSERT and UPDATE into a column of its target type of ``WRITE_TABLE``, which ``--measure`` makes on the three
  engines and drops again; ``_write_entries``: the recipe that the measured write used, the class pairs of its
  complete keys); each bounds family pair gets a refusal floor of every other syntax class (mode ``ANY``, no shape:
  ``WRITE_TEXT``, ``EDGE_TEXT``), so that no edge context and no write falls back to the CAST entry; and the label of
  the table names ``REQUIRED_LABEL``. The "assign" entry of every other ``required_pair`` (a native or later write of
  the base: decimal, bigint or money into real or float, an int into decimal, a number into bit) certifies from the
  write set too: its base
  entry is refused (``WRITE_TEXT``) and an entry per shape keeps its recipe where the write keys of the shape are
  complete (``_planned_write_cut``);
* a certified family entry gets the parameter classes of the passing cells of its kept shapes as its
  ``param_domain`` (``tsql_convert.param_class``, ``tsql_convert.param_domain_text``, which ``tsql_convert.lookup``
  enforces: a parameter of an unmeasured class refuses; the grammar: clauses
  ``<source|target>.<lclass|dclass|fclass>=<class>|<class>..`` joined by "; ");
* an implicit cell belongs to the entry that ``tsql_convert.lookup`` finds for the edge (the converting side, the
  result type, the context as the syntax class): a refusing SILENT cell refuses the family of that entry in the
  context and shape (the key of the family with the context as its syntax class), a refusing LOUD cell the exact
  edge; a failing cell whose sides need no conversion is a context defect;
* a measured pair that the base does not certify and whose cells are all refusals gets a ``refuse`` entry; an
  assignment DIFF gives an exact ``refuse`` entry of the syntax class "assign" in mode "write" on both engines,
  unless the base holds a native or later "assign" entry for the pair; two SQL Server errors with one message number
  are SAME. Every other entry of the base is kept as it is. The tool never certifies a pair that the base does not hold.

``--details FILE`` writes the context defects, the literal defects, the pairs of the LOUD rule and the implicit
evidence as JSON. ``--held-out-gate FILE`` exits 1 when a held-out cell is SILENT or ERR_CLASS on a target (LOUD and
REFUSED cells are counted as friction).

Run it with the probe venv (sqlglot 30.23.0, pymssql, psycopg, oracledb). It prints no password. The fixture is
synthetic: no real data.
"""
import argparse
import collections
import hashlib
import importlib.util
import json
import math
import os
import re
import struct
import subprocess
import sys
import time
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent.parent
ENGINE_TARGETS = ("oracle", "postgres")
PREFIX = "rcm_"
IMPLICIT_PREFIX = "rci_"
HELD_PREFIX = "rch_"
EVIDENCE_LIMIT = 8
BAD = ("SILENT", "LOUD", "ERR_CLASS")
LOUD_RULES = {"refuse": ("SILENT", "LOUD"), "allow": ("SILENT",)}
LOUD_DEFAULT = "refuse"
CERTIFYING = ("PASS", "KNOWN")
UNMEASURED = "unmeasured"
ORDER = ["PASS", "KNOWN", "REFUSED_OK", "REFUSED", "ERR_CLASS", "LOUD", "SILENT"]
INTERNAL = re.compile(r"\binternal(?::|\s+error\b)", re.I)
VOLATILE_KINDS = {
    "random": re.compile(r"(?i)\bRAND\s*\(|\bNEWID\s*\(|\bNEWSEQUENTIALID\s*\(|\bCRYPT_GEN_RANDOM\s*\("),
    "sequence": re.compile(r"(?i)\bNEXT\s+VALUE\s+FOR\b"),
}
SETS = ("cast", "implicit", "held-out", "required", "required-write", "all")


def _fixture_tool():
    spec = importlib.util.spec_from_file_location("tsql_corpus_from_probe",
                                                  str(TOOL_DIR / "tools" / "tsql_corpus_from_probe.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


FIXTURE = _fixture_tool()
EDGE_ID = FIXTURE.W_EDGE_ID
EDGE_COLUMN = FIXTURE.W_EDGE_COLUMN
EDGE_VALUE = {(key, tag): value for key, tag, value in FIXTURE.W_EDGE_ROWS}

TARGET_TYPES = ["tinyint", "smallint", "int", "bigint", "decimal(5,2)", "decimal(10,3)", "decimal(38,0)", "money",
                "smallmoney", "float", "real", "bit", "char(5)", "varchar(5)", "varchar(40)", "nvarchar(40)",
                "varchar(max)", "nchar(5)", "date", "time(3)", "datetime", "smalldatetime", "datetime2(3)",
                "datetimeoffset(3)", "uniqueidentifier"]
CLASS_TARGETS = ["decimal(5,0)", "decimal(12,0)", "decimal(20,0)", "decimal(20,4)", "decimal(30,5)", "time(0)",
                 "time(7)", "datetime2(0)", "datetime2(7)", "datetimeoffset(0)", "datetimeoffset(7)", "nvarchar(5)",
                 "nvarchar(max)", "char(40)", "nchar(40)"]
CLASS_SHAPES = ("col", "lit", "expr")
CLASS_SOURCES = {
    "cd50": ("decimal(5,0)", [("v1", "17"), ("max", "99999"), ("neg", "-99999"), ("zero", "0")]),
    "cd120": ("decimal(12,0)", [("v1", "17"), ("max", "999999999999"), ("neg", "-999999999999"),
                                ("int", "2147483648")]),
    "cd122": ("decimal(12,2)", [("v1", "17.25"), ("max", "9999999999.99"), ("half", "2.50"), ("neg", "-0.05")]),
    "cd200": ("decimal(20,0)", [("v1", "17"), ("max", "99999999999999999999"), ("big", "9223372036854775808")]),
    "cd204": ("decimal(20,4)", [("v1", "12.3456"), ("max", "9999999999999999.9999"), ("neg", "-0.0005")]),
    "cd380": ("decimal(38,0)", [("v1", "17"), ("max", "99999999999999999999999999999999999999"), ("neg", "-1")]),
    "cdt20": ("datetime2(0)", [("v1", "2024-02-29 13:45:10"), ("min", "0001-01-01 00:00:00"),
                               ("max", "9999-12-31 23:59:59")]),
    "cdt27": ("datetime2(7)", [("v1", "2024-02-29 13:45:10.1234567"), ("s29", "2024-02-29 13:45:29.9999999"),
                               ("max", "9999-12-31 23:59:59.9999999")]),
    "ct0": ("time(0)", [("v1", "13:45:10"), ("max", "23:59:59")]),
    "ct7": ("time(7)", [("v1", "13:45:10.1234567"), ("half", "13:45:10.5000000"), ("max", "23:59:59.9999999")]),
    "cdo0": ("datetimeoffset(0)", [("v1", "2024-02-29 13:45:10 +08:00"), ("day", "2024-02-29 23:30:00 -05:00")]),
    "cdo7": ("datetimeoffset(7)", [("v1", "2024-02-29 13:45:10.1234567 +05:30"),
                                   ("max", "9999-12-31 23:59:59.9999999 +00:00")]),
    "cvmax": ("varchar(max)", [("v1", "17"), ("dec", "12.345"), ("date", "2024-02-29"), ("alpha", "abc"),
                               ("pad", " 12 ")]),
    "cnvmax": ("nvarchar(max)", [("v1", "17"), ("dec", "12.345"), ("date", "2024-02-29 13:45:10"), ("alpha", "abc")]),
}
FORMS = {"cast": ("CAST({x} AS {t})", "cast"), "try_cast": ("TRY_CAST({x} AS {t})", "try_cast"),
         "convert": ("CONVERT({t}, {x})", "cast"), "try_convert": ("TRY_CONVERT({t}, {x})", "try_cast")}
EXPR_SOURCES = {
    "time3": ("time(3)", [("v1", "13:45:10.123"), ("v2", "04:05:06.500"), ("min", "00:00:00.000"),
                          ("max", "23:59:59.999"), ("s29", "13:45:29.999"), ("s30", "13:45:30.000")]),
    "dto3": ("datetimeoffset(3)", [("v1", "2024-02-29 13:45:10.123 +08:00"), ("v2", "2024-02-01 04:05:06.500 +00:00"),
                                   ("day", "2024-02-29 23:30:00.000 -05:00"), ("max", "9999-12-31 23:59:59.999 +00:00"),
                                   ("min", "0001-01-01 00:00:00.000 +00:00")]),
    "nch": ("nchar(10)", [("v1", "17"), ("v2", "42"), ("alpha", "abc"), ("pad", " 12"), ("nan", "NaN"),
                          ("n256", "256"), ("neg", "-1"), ("date", "2024-02-29")]),
}
NATIONAL_TEXTS = ("nch",)


def source_type(key):
    """The T-SQL type text of a source key."""
    if key in EXPR_SOURCES:
        return EXPR_SOURCES[key][0]
    return EDGE_COLUMN[key][2]


SOURCES = [row[0] for row in FIXTURE.W_EDGE_COLUMNS] + list(EXPR_SOURCES)
COLUMN_SOURCES = [row[0] for row in FIXTURE.W_EDGE_COLUMNS]
PARTNERS = {
    "ti": ("int", "{a}e_int"), "si": ("ti", "{a}e_ti"), "int": ("si", "{a}e_si"), "bi": ("int", "{a}e_int"),
    "dec": ("int", "{a}e_int"), "d38": ("dec", "{a}e_dec"), "mon": ("smon", "{a}e_smon"),
    "smon": ("mon", "{a}e_mon"), "flt": ("real", "{a}e_real"), "real": ("flt", "{a}e_flt"),
    "bit": ("ti", "{a}e_ti"), "date": ("dtm", "{a}e_dtm"), "dtm": ("dt2", "CAST({a}e_dt2 AS datetime2(0))"),
    "sdt": ("dtm", "{a}e_dtm"), "dt2": ("dtm", "{a}e_dtm"), "uid": ("uid", "{a}e_uid"), "vc": ("ch", "{a}e_ch"),
    "nvc": ("vc", "{a}e_vc"), "ch": ("vc", "{a}e_vc"),
}
LITERAL_SOURCES = ("int", "dec", "flt", "mon", "vc", "nvc")
SHAPES = ["col", "lit", "expr", "var", "derived", "cte", "values", "union2", "nested", "case", "iif", "coalesce",
          "subq", "volatile", "seq", "cte_shadow", "list_col", "list_lit", "list_expr", "list_derived", "req_lit",
          "req_col", "req_expr"]
LISTED_SHAPES = ("list_col", "list_lit", "list_expr", "list_derived")
OWN_SET_SHAPES = ("req_lit", "req_col", "req_expr")
ONE_VALUE_SHAPES = ("derived", "cte", "values", "union2", "nested", "case", "iif", "coalesce", "subq", "volatile",
                    "cte_shadow")
ROW_SHAPES = ("union2", "nested", "volatile")
SHAPE_KEYS = {"col": "column", "lit": "literal", "expr": "expression", "var": "expression", "derived": "column",
              "cte": "column", "values": "column", "union2": "column", "nested": "column", "case": "expression",
              "iif": "expression", "coalesce": "expression", "subq": "expression", "volatile": "expression",
              "seq": "expression", "cte_shadow": "column", "list_col": "column", "list_lit": "literal",
              "list_expr": "expression", "list_derived": "column", "req_lit": "literal", "req_col": "column",
              "req_expr": "expression"}
CONTEXT_SHAPES = {"values": "values", "union2": "edge", "nested": "edge", "case": "result", "iif": "result",
                  "coalesce": "result", "volatile": "in_query"}
ISOLATING_SHAPES = tuple(s for s in SHAPES if s not in CONTEXT_SHAPES)
LITERAL_FAMILIES = ("int", "decimal", "float", "money", "varchar", "nvarchar")


def _quote(text):
    return "'%s'" % text.replace("'", "''")


def typed_text(key, tag):
    """CAST('<text>' AS <type>): a value of the source type that is not a column (the expr and values shapes)."""
    if key in EXPR_SOURCES:
        text = dict(EXPR_SOURCES[key][1])[tag]
    else:
        text = EDGE_VALUE[(key, tag)]
    return "CAST(%s%s AS %s)" % ("N" if key in NATIONAL_TEXTS else "", _quote(text), source_type(key))


def literal(key, tag):
    """The natural T-SQL literal of an edge value of a literal source (its type is the literal's own type)."""
    value = EDGE_VALUE[(key, tag)]
    if key == "vc":
        return _quote(value)
    if key == "nvc":
        return "N" + _quote(value)
    if key == "flt":
        return value if "E" in value.upper() else value + "E0"
    if key == "mon":
        return ("-$" + value[1:]) if value.startswith("-") else "$" + value
    return value


VOLATILE_PARTNER = "vol2"


def edges(key):
    if key in EXPR_SOURCES:
        return [tag for tag, _ in EXPR_SOURCES[key][1]]
    return [tag for k, tag, _ in FIXTURE.W_EDGE_ROWS if k == key and tag != VOLATILE_PARTNER]


def _volatile_rows(key):
    """The two rows of the random pick of a volatile cell: v1 and v2
    source is out of the range of a target type (smallint 300, bigint 3000000000: the conversion of the membership
    rows then raises on one engine and not on another, by the order of evaluation, so the cell measured chance)."""
    return (_row(key, "v1"), _row(key, VOLATILE_PARTNER if (key, VOLATILE_PARTNER) in EDGE_ID else "v2"))


def _col(key, alias="e."):
    return alias + EDGE_COLUMN[key][1]


def _row(key, tag):
    return EDGE_ID[(key, tag)]


def _decoy(key):
    """The column of the catalogue table w_bag that a CTE named w_bag hides (another type than the source)."""
    family = source_type(key)
    return "t_vc40" if family in ("tinyint", "smallint", "int", "bigint", "bit") else "t_int"


def _value(key, tag):
    """(the value of the source at ``tag``, the FROM clause that reads it): its column in its row of w_edge, or the
    typed text of a typed-text source with no FROM."""
    if key in EXPR_SOURCES:
        return typed_text(key, tag), ""
    return _col(key), " FROM w_edge AS e WHERE e.id = %d" % _row(key, tag)


def shape_text(shape, key, tag, convert):
    """The T-SQL of one cell, with ``convert(x)`` the converted expression of the value ``x``; None when the shape
    does not apply to the source."""
    if shape == "seq":
        return "SELECT %s AS v" % convert("NEXT VALUE FOR seq_dml")
    if shape == "col":
        if key in EXPR_SOURCES:
            return None
        value, source = _value(key, tag)
        return "SELECT %s AS v%s" % (convert(value), source)
    if shape == "lit":
        return "SELECT %s AS v" % convert(literal(key, tag))
    if shape == "expr":
        return "SELECT %s AS v" % convert(typed_text(key, tag))
    if shape == "var":
        value = typed_text(key, tag)
        return "DECLARE @v %s = %s; SELECT %s AS v" % (source_type(key), value, convert("@v"))
    if shape in ROW_SHAPES and key in EXPR_SOURCES:
        return None
    value, source = _value(key, tag)
    inner = "SELECT %s AS x%s" % (value, source)
    condition = "e.id > 0" if source else "1 = 1"
    if shape == "derived":
        return "SELECT %s AS v FROM (%s) AS d" % (convert("d.x"), inner)
    if shape == "cte":
        return "WITH c AS (%s) SELECT %s AS v FROM c" % (inner, convert("c.x"))
    if shape == "values":
        return "SELECT %s AS v FROM (VALUES (%s)) AS d(x)" % (convert("d.x"), typed_text(key, tag))
    if shape in ("union2", "nested"):
        partner, expression = PARTNERS[key]
        first = "SELECT %s FROM w_edge AS e WHERE e.id = %d" % (expression.replace("{a}", "e."), _row(partner, "v1"))
        if shape == "union2":
            body = "%s UNION ALL %s" % (inner, first)
        else:
            second = "SELECT %s FROM w_edge AS e WHERE e.id = %d" % (expression.replace("{a}", "e."),
                                                                     _row(partner, "v2"))
            body = "%s UNION ALL (%s UNION %s)" % (inner, first, second)
        return "SELECT %s AS v FROM (%s) AS u" % (convert("u.x"), body)
    if shape == "case":
        return "SELECT %s AS v%s" % (convert("CASE WHEN %s THEN %s END" % (condition, value)), source)
    if shape == "iif":
        return "SELECT %s AS v%s" % (convert("IIF(%s, %s, NULL)" % (condition, value)), source)
    if shape == "coalesce":
        return "SELECT %s AS v%s" % (convert("COALESCE(%s, %s)" % (value, typed_text(key, "v2"))), source)
    if shape == "subq":
        return "SELECT %s AS v" % convert("(SELECT %s%s)" % (value, source))
    if shape == "volatile":
        rows = _volatile_rows(key)
        pick = "(SELECT TOP 1 %s FROM w_edge AS e WHERE e.id IN (%d, %d) ORDER BY NEWID())" % ((_col(key),) + rows)
        return ("SELECT CASE WHEN %s IN (SELECT %s FROM w_edge AS e WHERE e.id IN (%d, %d)) THEN 'member' ELSE "
                "'other' END AS v" % ((convert(pick), convert(_col(key))) + rows))
    if shape == "cte_shadow":
        decoy = _decoy(key)
        return "WITH w_bag AS (SELECT %s AS %s%s) SELECT %s AS v FROM w_bag" % (value, decoy, source,
                                                                                 convert("w_bag.%s" % decoy))
    raise ValueError("unknown shape %s" % shape)


def _shape_sources(shape):
    if shape in LISTED_SHAPES or shape in OWN_SET_SHAPES:
        return []
    if shape == "lit":
        return list(LITERAL_SOURCES)
    if shape == "seq":
        return ["seq"]
    if shape == "col" or shape in ROW_SHAPES:
        return list(COLUMN_SOURCES)
    return list(SOURCES)


def _shape_tags(shape, key):
    if shape in ("volatile", "seq"):
        return ["v1"]
    return edges(key)


def _shape_forms(shape, tag):
    if shape == "col":
        return ["cast", "try_cast"] + (["convert", "try_convert"] if tag == "v1" else [])
    if shape in ("lit", "expr"):
        return ["cast", "try_cast"]
    return ["cast"]


def converter(form, target_type):
    template = FORMS[form][0]

    def convert(x):
        item = template.replace("{x}", x).replace("{t}", target_type)
        if target_type == "uniqueidentifier":
            return "CAST(%s AS varchar(36))" % item
        return item
    return convert


def _cell_id(shape, key, tag, form, target_type):
    clean = re.sub(r"[()]", "", target_type).replace(",", "_")
    return "%s%s_%s_%s_%s_%s" % (PREFIX, shape, form, key, tag, clean)


def _props(x):
    return ("CAST(SQL_VARIANT_PROPERTY(%s, 'BaseType') AS nvarchar(128)) AS b, "
            "CAST(SQL_VARIANT_PROPERTY(%s, 'Precision') AS int) AS p, "
            "CAST(SQL_VARIANT_PROPERTY(%s, 'Scale') AS int) AS s, "
            "CAST(SQL_VARIANT_PROPERTY(%s, 'MaxLength') AS int)" % (x, x, x, x))


def type_probe_text(shape, key, tag):
    """The SQL Server query of the type of the source value of a cell (None: the type is declared)."""
    if shape == "seq":
        return None
    if shape == "volatile":
        shape, tag = "col", "v1"
    return shape_text(shape, key, tag, _props)


def cells(only=None):
    """The "cast" cells (see the module text)."""
    out = []
    for shape in SHAPES:
        for key in _shape_sources(shape):
            for tag in _shape_tags(shape, key):
                for form in _shape_forms(shape, tag):
                    for target_type in TARGET_TYPES:
                        text = shape_text(shape, key, tag, converter(form, target_type))
                        if text is None:
                            continue
                        cell_id = _cell_id(shape, key, tag, form, target_type)
                        out.append({"id": cell_id, "kind": "cast", "shape": shape, "shape_key": SHAPE_KEYS[shape],
                                    "source": key, "tag": tag, "form": form, "syntax": FORMS[form][1],
                                    "type": target_type,
                                    "source_type": "int" if key == "seq" else source_type(key), "tsql": text,
                                    "type_probe": type_probe_text(shape, key, tag),
                                    "seq": key == "seq", "ordered": False})
    seen = {c["id"] for c in out}
    for cell in class_cells() + sibling_cells() + requested_cells():
        if cell["id"] not in seen:
            seen.add(cell["id"])
            out.append(cell)
    return _only(out, only)


def class_cells():
    """The cells of the parameter classes: the target types of ``CLASS_TARGETS`` (a class that no type of ``TARGET_TYPES``
    has: decimal(12,0), time(7), nvarchar(max) ..) for the column, literal and typed-text shapes of every source and
    edge value, with CAST and TRY_CAST; and the typed texts of ``CLASS_SOURCES`` (a class that no source has:
    decimal(20,4), datetime2(7), varchar(max) ..) converted to every target type, with CAST and TRY_CAST (shape key
    expression)."""
    out = []
    for shape in CLASS_SHAPES:
        for key in _shape_sources(shape):
            for tag in _shape_tags(shape, key):
                for form in ("cast", "try_cast"):
                    for target_type in CLASS_TARGETS:
                        text = shape_text(shape, key, tag, converter(form, target_type))
                        if text is None:
                            continue
                        out.append({"id": _cell_id(shape, key, tag, form, target_type), "kind": "cast",
                                    "shape": shape, "shape_key": SHAPE_KEYS[shape], "source": key, "tag": tag,
                                    "form": form, "syntax": FORMS[form][1], "type": target_type,
                                    "source_type": source_type(key), "tsql": text,
                                    "type_probe": type_probe_text(shape, key, tag), "seq": False, "ordered": False})
    for key, (type_text, values) in CLASS_SOURCES.items():
        national = type_text.startswith("n")
        for tag, value in values:
            typed = "CAST(%s%s AS %s)" % ("N" if national else "", _quote(value), type_text)
            for form in ("cast", "try_cast"):
                for target_type in TARGET_TYPES + CLASS_TARGETS:
                    out.append({"id": _listed_id("cls", form, type_text, target_type, tag), "kind": "cast",
                                "shape": "list_expr", "shape_key": SHAPE_KEYS["list_expr"], "source": type_text,
                                "tag": tag, "form": form, "syntax": FORMS[form][1], "type": target_type,
                                "source_type": type_text,
                                "tsql": "SELECT %s AS v" % converter(form, target_type)(typed),
                                "type_probe": "SELECT %s" % _props(typed),
                                "source_key": type_text if "(max)" in type_text else None,
                                "seq": False, "ordered": False})
    return out


SIBLING_FILE = TOOL_DIR / "tools" / "tsql_read_cast_siblings.json"
SIBLING_PAD = 40
SIBLING_TEXT_KEYS = {"varchar": "vc", "nvarchar": "nvc", "char": "vc", "nchar": "nvc"}
SIBLING_TYPED_KEYS = {"datetime2": "dt2", "time": "time3", "datetimeoffset": "dto3"}
SIBLING_BARE = ("decimal", "varchar", "nvarchar", "char", "nchar", "datetime2", "time", "datetimeoffset")
LISTED_VALUE_SHAPES = {"col": "list_col", "lit": "list_lit", "expr": "list_expr"}
_DIGITS = "1234567890" * 4


def load_siblings(path=None):
    """[(source key, target key, syntax)] of the sibling pairs: the census of
   . Their cells make the measured parameters of each family cover the
    parameters that the corpus looks up (``tsql_convert.lookup`` enforces the ``param_domain`` classes)."""
    path = Path(path) if path else SIBLING_FILE
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as handle:
        return [tuple(pair[:3]) for pair in json.load(handle)["pairs"]]


def _family_of(key):
    return key.partition("(")[0]


def _key_params(key):
    inside = key.partition("(")[2].rstrip(")")
    return [p for p in inside.split(",") if p] if inside else []


def _column_keys():
    tc = _convert_module()
    return {tc.type_key(row[2]): row[0] for row in FIXTURE.W_EDGE_COLUMNS}


def _decimal_literals(precision, scale):
    """Literals that SQL Server types decimal(precision, scale): the largest, its negative and a middle value with a
    5 at the first decimal place (or the largest but one without decimals)."""
    whole = precision - scale
    top = ("9" * whole if whole else "0") + ("." + "9" * scale if scale else "")
    if scale:
        middle = (_DIGITS[:whole] if whole else "0") + "." + "5" + "0" * (scale - 1)
    else:
        middle = "1" + "0" * (precision - 1)
    return [("max", top), ("neg", "-" + top), ("mid", middle)]


def _padded(text, length, national=False):
    return ("N" if national else "") + _quote(text + " " * (length - len(text)))


def _family_texts(key):
    if key in EXPR_SOURCES:
        return list(EXPR_SOURCES[key][1])
    return [(tag, EDGE_VALUE[(key, tag)]) for tag in edges(key)]


def sibling_values(source):
    """(value shape, [(tag, value T-SQL, w_edge row or None)]) of the values of a sibling source: a fixture column
    type its column with each edge value ("col"); a decimal that a literal can be the literals of ``_decimal_literals``
    ("lit"); a varchar or nvarchar up to 40 the text edge values padded with blanks to the length (a literal of
    exactly that type, "lit"); any other the edge texts of its family padded to 40 and cast to the type ("expr")."""
    keys = _column_keys()
    family, params = _family_of(source), _key_params(source)
    if source in keys:
        key = keys[source]
        return "col", [(tag, _col(key), _row(key, tag)) for tag in edges(key)]
    if family == "decimal" and len(params) == 2 and (int(params[1]) > 0 or int(params[0]) >= 10):
        return "lit", [(tag, text, None) for tag, text in _decimal_literals(int(params[0]), int(params[1]))]
    if family in ("varchar", "nvarchar") and params and params[0] != "max" and int(params[0]) <= SIBLING_PAD:
        length = int(params[0])
        texts = [(tag, text) for tag, text in _family_texts(SIBLING_TEXT_KEYS[family]) if len(text) <= length]
        texts = texts or [(tag, text[:length]) for tag, text in _family_texts(SIBLING_TEXT_KEYS[family])[:4]]
        return "lit", [(tag, _padded(text, length, family == "nvarchar"), None) for tag, text in texts]
    if family == "decimal":
        digits = int(params[0]) if params else 18
        texts = [("zero", "0"), ("one", "1"), ("neg", "-1"), ("max", "9" * digits), ("min", "-" + "9" * digits)]
    elif family in SIBLING_TEXT_KEYS:
        limit = SIBLING_PAD if not params or params[0] == "max" else min(int(params[0]), SIBLING_PAD)
        texts = [(tag, text) for tag, text in _family_texts(SIBLING_TEXT_KEYS[family]) if len(text) <= limit]
    elif family in SIBLING_TYPED_KEYS:
        texts = _family_texts(SIBLING_TYPED_KEYS[family])
    else:
        return None, []
    return "expr", [(tag, "CAST(%s AS %s)" % (_padded(text, SIBLING_PAD), source), None) for tag, text in texts]


def _listed_probe(value, row):
    props = _props(value)
    return "SELECT %s AS v FROM w_edge AS e WHERE e.id = %d" % (props, row) if row else "SELECT %s AS v" % props


def _listed_id(group, syntax, source, target, tag):
    clean = re.sub(r"[()]", "", "%s_%s" % (source, target)).replace(",", "_").replace(" ", "")
    return "%s%s_%s_%s_%s" % (PREFIX, group, syntax, clean, tag)


def sibling_cells(pairs=None):
    """The cells of the sibling pairs (``load_siblings``): one statement per value of the source (``sibling_values``)
    converted with the form of the pair's syntax class to its target type; the shape ``list_col``, ``list_lit`` or
    ``list_expr`` gives the shape key of the value. A source that SQL_VARIANT_PROPERTY cannot show (a max type, a
    family name without parameters) keeps its key as ``source_key``."""
    out = []
    for source, target, syntax in (load_siblings() if pairs is None else pairs):
        shape, values = sibling_values(source)
        if shape is None:
            continue
        convert = converter(syntax, target)
        listed = LISTED_VALUE_SHAPES[shape]
        for tag, value, row in values:
            item = convert(value) + " AS v"
            text = ("SELECT %s FROM w_edge AS e WHERE e.id = %d" % (item, row)) if row else "SELECT %s" % item
            out.append({"id": _listed_id("sib", syntax, source, target, tag), "kind": "cast", "shape": listed,
                        "shape_key": SHAPE_KEYS[listed], "source": source, "tag": tag, "form": syntax,
                        "syntax": syntax, "type": target, "source_type": source, "tsql": text,
                        "type_probe": _listed_probe(value, row),
                        "source_key": source if "(max)" in source or source in SIBLING_BARE else None,
                        "seq": False, "ordered": False})
    return out


AMPM_TEXTS = [("pm", "Feb 29 2024 1:45PM"), ("am12", "Feb  9 2024 12:00AM"), ("ms_pm", "2024-02-10 09:30:00:12 PM"),
              ("f7_pm", "2024-02-29 11:59:59.9999999 PM"), ("hour_pm", "Feb 29 2024 1PM")]
AMPM_TARGETS = ["datetime", "smalldatetime", "datetime2(0)", "datetime2(3)", "datetime2(7)", "date", "time(0)",
                "time(3)", "time(7)"]
DTO_TEXTS = [("v1", "2024-02-29 13:45:10.1234567 +05:30"), ("y1700", "1700-06-01 10:00:00 +05:00"),
             ("min", "0001-01-01 00:00:00 +00:00"), ("max", "9999-12-31 23:59:59.9999999 +00:00"),
             ("s29", "2024-02-29 13:45:29.999 +05:00"), ("day", "2024-02-29 23:30:00 -05:00")]
DTO_TARGETS = ["time(0)", "time(3)", "time(7)", "datetime", "smalldatetime", "datetime2(0)", "datetime2(3)",
               "datetime2(7)", "datetimeoffset(0)", "datetimeoffset(3)", "datetimeoffset(7)"]
TIME_TEXTS = [("v1", "13:45:10.1234567"), ("min", "00:00:00"), ("max", "23:59:59.9999999")]
TIME_TARGETS = ["datetimeoffset(0)", "datetimeoffset(3)", "datetimeoffset(7)"]
OFFSET_TEXTS = [("o1500", "2024-02-29 13:45:10 +15:00"), ("o1401", "2024-02-29 13:45:10 +14:01"),
                ("m60", "2024-02-29 13:45:10 +08:60"), ("on1430", "2024-02-29 13:45:10 -14:30"),
                ("o1400", "2024-02-29 13:45:10 +14:00"), ("o800", "2024-02-29 13:45:10 +8:00")]
OFFSET_TARGETS = ["date", "time(7)", "datetime2(7)"]
REQUESTED = [("ampm", "varchar(40)", AMPM_TEXTS, AMPM_TARGETS), ("dto", "datetimeoffset(7)", DTO_TEXTS, DTO_TARGETS),
             ("tdto", "time(7)", TIME_TEXTS, TIME_TARGETS), ("offs", "varchar(40)", OFFSET_TEXTS, OFFSET_TARGETS)]


def requested_cells():
    """The cells that group GT asked for (C2.counts: the recipes of these pairs changed,
    and their family entries had no PASS of the shape that reaches them): the SQL Server AM/PM texts of a varchar
    column into datetime, smalldatetime, datetime2(n), date and time(n); datetimeoffset values with offsets (also
    1700-06-01, 0001-01-01, 9999-12-31 23:59:59.9999999 and 13:45:29.999) into time(n), datetime, smalldatetime,
    datetime2(n) and datetimeoffset(n); a time column into datetimeoffset(n); offsets out of the range +-14:00 of a
    varchar column into date, time and datetime2. The column is a derived column of a typed text (shape
    ``list_derived``, shape key column), with CAST and TRY_CAST."""
    out = []
    for group, source, texts, targets in REQUESTED:
        for tag, text in texts:
            inner = "SELECT CAST(%s AS %s) AS x" % (_quote(text), source)
            for target in targets:
                for syntax in ("cast", "try_cast"):
                    out.append({"id": _listed_id("req_" + group, syntax, source, target, tag), "kind": "cast",
                                "shape": "list_derived", "shape_key": SHAPE_KEYS["list_derived"], "source": source,
                                "tag": tag, "form": syntax, "syntax": syntax, "type": target, "source_type": source,
                                "tsql": "SELECT %s AS v FROM (%s) AS d" % (converter(syntax, target)("d.x"), inner),
                                "type_probe": "SELECT %s AS v FROM (%s) AS d" % (_props("d.x"), inner),
                                "seq": False, "ordered": False})
    return out


def _only(out, only):
    if only:
        keep = set(only)
        out = [c for c in out if keep & {c.get("shape"), c.get("source"), c.get("tag"), c.get("type"), c.get("form"),
                                         c.get("context"), c.get("template"), c.get("group"), c["id"]}]
    return out


IMPLICIT_TEMPLATES = [
    ("compare", "compare", "precedence",
     "CASE WHEN {a} = {b} THEN 'eq' WHEN {a} < {b} THEN 'lt' WHEN {a} > {b} THEN 'gt' ELSE 'null' END"),
    ("case_compare", "case_compare", "precedence", "CASE {a} WHEN {b} THEN 'eq' ELSE 'ne' END"),
    ("in_list", "in_list", "precedence", "CASE WHEN {a} IN ({b}, {b2}) THEN 'in' ELSE 'out' END"),
    ("in_query", "in_query", "precedence", "CASE WHEN {a} IN (SELECT {b}) THEN 'in' ELSE 'out' END"),
    ("all", "in_query", "precedence", "CASE WHEN {a} >= ALL (SELECT {b}) THEN 'ge' ELSE 'lt' END"),
    ("between", "between", "precedence", "CASE WHEN {a} BETWEEN {b} AND {b2} THEN 'in' ELSE 'out' END"),
    ("case", "result", "precedence", "CASE WHEN 1 = 1 THEN {a} ELSE {b} END"),
    ("coalesce", "result", "precedence", "COALESCE({a}, {b})"),
    ("iif", "result", "precedence", "IIF(1 = 1, {a}, {b})"),
    ("choose", "result", "precedence", "CHOOSE(1, {a}, {b})"),
    ("greatest", "result", "precedence", "GREATEST({a}, {b})"),
    ("isnull", "first", "first", "ISNULL({nb}, {a})"),
    ("lag", "first", "first", "LAG({nb}, 1, {a}) OVER (ORDER BY (SELECT 1))"),
    ("nullif", "nullif", "precedence", "NULLIF({a}, {b})"),
    ("plus", "arithmetic", "precedence", "{a} + {b}"),
    ("len", "argument", "text", "LEN({a})"),
    ("dateadd", "argument", "datetime", "DATEADD(day, 1, {a})"),
    ("like", "like", "text", "CASE WHEN {a} LIKE '1%' THEN 'like' ELSE 'not' END"),
    ("union", "edge", "precedence", None),
    ("values", "values", "precedence", None),
]
IMPLICIT_TEMPLATE = {row[0]: row for row in IMPLICIT_TEMPLATES}
LITERAL_TEMPLATES = ("compare", "in_list", "between", "case", "coalesce", "nullif", "plus", "union", "values")
NUMBER_FAMILIES = ("int", "decimal", "money", "float", "bit")
DATE_FAMILIES = ("date", "datetime", "smalldatetime", "datetime2", "time", "datetimeoffset")
TEXT_FAMILIES = ("text", "ntext")
VC_TAGS = {
    "number": ("v1", "v2", "zero", "neg", "n256", "n3e9", "bi_over", "nan", "exp", "expp", "pad", "comma", "dollar",
               "hex", "dec", "r1005", "half", "neghalf", "plus", "lead0", "dot", "tdot", "blank", "alpha", "true"),
    "date": ("v1", "date", "dtm", "dt7", "dmy", "ymd", "time", "dto", "alpha", "blank", "pad"),
    "uuid": ("v1", "uid", "uid_lower", "uid32", "uid_brace", "uid_long", "uid_pad", "alpha"),
    "text": ("v1", "v2", "pad", "alpha", "blank", "uid_lower"),
}
TEXT_REQUIRED = {"text": "varchar(8000)", "ntext": "nvarchar(4000)"}


def implicit_family(key):
    """The family of a source for the implicit cells: int, decimal, money, float, bit, a date family, uuid, text or
    ntext."""
    name = source_type(key).partition("(")[0]
    if name in ("tinyint", "smallint", "int", "bigint"):
        return "int"
    if name in ("money", "smallmoney"):
        return "money"
    if name == "float":
        return "float"
    if name in ("varchar", "char"):
        return "text"
    if name in ("nvarchar", "nchar"):
        return "ntext"
    if name == "uniqueidentifier":
        return "uuid"
    return name


def implicit_allowed(a, b):
    """True when SQL Server converts the families ``a`` and ``b`` into each other implicitly (the implicit cells of
    the chart of CAST and CONVERT: numbers among themselves and into datetime and smalldatetime, the date families
    among themselves but date and time, a text with every type, uuid with a text)."""
    if a in TEXT_FAMILIES or b in TEXT_FAMILIES:
        return True
    if a in NUMBER_FAMILIES and b in NUMBER_FAMILIES:
        return True
    if {a, b} & set(NUMBER_FAMILIES) and {a, b} & {"datetime", "smalldatetime"} and \
            not {a, b} & {"date", "datetime2", "time", "datetimeoffset", "uuid"}:
        return True
    if a in DATE_FAMILIES and b in DATE_FAMILIES:
        return {a, b} != {"date", "time"}
    return a == b


def _arithmetic(a, b):
    if a in NUMBER_FAMILIES and b in NUMBER_FAMILIES:
        return True
    if (a in TEXT_FAMILIES and b in NUMBER_FAMILIES) or (b in TEXT_FAMILIES and a in NUMBER_FAMILIES):
        return True
    return ({a, b} & {"datetime", "smalldatetime"}) and ({a, b} & set(NUMBER_FAMILIES)) and len({a, b}) == 2


def implicit_tags(a, b):
    """The edge values of the source ``a`` in an implicit cell with ``b``: every edge value, but for varchar(40)
    the texts of the family of ``b`` (VC_TAGS)."""
    if a != "vc":
        return edges(a)
    family = implicit_family(b) if b is not None else "text"
    group = "number" if family in NUMBER_FAMILIES else "date" if family in DATE_FAMILIES else \
        "uuid" if family == "uuid" else "text"
    return [t for t in VC_TAGS[group] if (a, t) in EDGE_ID]


def _null_of(a, b):
    """A NULL of the type of ``b`` in the row of ``a``: the column of ``b`` (NULL in every row but its own) when both
    are columns, else a typed NULL."""
    if a in COLUMN_SOURCES and b in COLUMN_SOURCES:
        return _col(b)
    return "CAST(NULL AS %s)" % source_type(b)


def implicit_text(name, form, a, tag, b):
    """(T-SQL, probes, shape keys) of one implicit cell: template ``name``, ``form`` "col" (a its column or typed
    text, b a typed text) or "lit", the source ``a`` at ``tag``, the partner ``b``
    (None for a template of one type). The probes: the SQL Server type of a, of b and of the result of the edge
    (None when the template gives it: ``TEXT_REQUIRED`` or datetime)."""
    _, context, rule, template = IMPLICIT_TEMPLATE[name]
    if form == "lit":
        a_text, source = literal(a, tag), " FROM w_edge AS e WHERE e.id = %d" % _row(b, "v1")
        b_text, b2_text = _col(b), typed_text(b, "v2")
        a_shape, b_shape = "literal", "column"
    else:
        a_text, source = _value(a, tag)
        b_text = typed_text(b, "v1") if b else None
        b2_text = typed_text(b, "v2") if b else None
        a_shape, b_shape = ("column" if source else "expression"), "expression"
    if name == "union":
        if form == "lit":
            text = "SELECT u.x AS v FROM (SELECT %s AS x UNION ALL SELECT %s%s) AS u" % (a_text, b_text, source)
        else:
            text = "SELECT u.x AS v FROM (SELECT %s AS x%s UNION ALL SELECT %s) AS u" % (a_text, source, b_text)
        b_shape = "column" if form == "lit" else "expression"
    elif name == "values":
        if form == "lit":
            b_text, b_shape, source = typed_text(b, "v1"), "expression", ""
        else:
            a_text, a_shape, source = typed_text(a, tag), "expression", ""
        text = "SELECT d.x AS v FROM (VALUES (%s), (%s)) AS d(x)" % (a_text, b_text)
    else:
        expression = template.replace("{a}", a_text)
        if b:
            expression = expression.replace("{b2}", b2_text).replace("{b}", b_text)
            if "{nb}" in expression:
                expression = expression.replace("{nb}", _null_of(a, b))
        text = "SELECT %s AS v%s" % (expression, source)
    a_probe = "SELECT %s%s" % (_props(a_text), source)
    b_probe = "SELECT %s%s" % (_props(b_text), source) if b else None
    if rule == "precedence":
        required = "SELECT %s%s" % (_props("CASE WHEN 1 = 0 THEN %s ELSE %s END" % (a_text, b_text)), source)
    elif rule == "first":
        required = "SELECT %s%s" % (_props("ISNULL(%s, %s)" % (_null_of(a, b), a_text)), source)
    else:
        required = None
    return text, (a_probe, b_probe, required), (a_shape, b_shape)


def _implicit_pairs(name):
    _, context, rule, _ = IMPLICIT_TEMPLATE[name]
    out = []
    if rule == "text":
        return [(a, None) for a in SOURCES if implicit_family(a) not in TEXT_FAMILIES]
    if rule == "datetime":
        return [(a, None) for a in SOURCES if implicit_family(a) not in DATE_FAMILIES + ("uuid",)]
    for a in SOURCES:
        for b in SOURCES:
            fa, fb = implicit_family(a), implicit_family(b)
            if a == b or source_type(a) == source_type(b) or not implicit_allowed(fa, fb):
                continue
            if name == "plus" and not _arithmetic(fa, fb):
                continue
            if name == "greatest" and "uuid" in (fa, fb):
                continue
            out.append((a, b))
    return out


def _static_required(name, a):
    rule = IMPLICIT_TEMPLATE[name][2]
    if rule == "text":
        return TEXT_REQUIRED["ntext" if implicit_family(a) == "ntext" else "text"]
    if rule == "datetime":
        return "datetime"
    return None


def implicit_cells(only=None):
    """The "implicit" cells (see the module text): one per template, form, source, edge value and partner."""
    out = []
    for name, context, rule, _ in IMPLICIT_TEMPLATES:
        for a, b in _implicit_pairs(name):
            forms = ["col"]
            if name in LITERAL_TEMPLATES and a in LITERAL_SOURCES and b in COLUMN_SOURCES:
                forms.append("lit")
            for form in forms:
                for tag in implicit_tags(a, b):
                    if form == "lit" and (a, tag) not in EDGE_ID:
                        continue
                    text, probes, shapes = implicit_text(name, form, a, tag, b)
                    cell_id = "%s%s_%s_%s_%s%s" % (IMPLICIT_PREFIX, name, form, a, tag, ("_" + b) if b else "")
                    out.append({"id": cell_id, "kind": "implicit", "template": name, "context": context,
                                "rule": rule, "shape": "imp_" + form, "shape_key": shapes[0],
                                "partner_shape_key": shapes[1], "source": a, "tag": tag, "partner": b,
                                "form": form, "syntax": context, "type": source_type(b) if b else None,
                                "source_type": source_type(a), "partner_type": source_type(b) if b else None,
                                "required_type": _static_required(name, a), "tsql": text,
                                "type_probe": probes[0], "partner_probe": probes[1], "required_probe": probes[2],
                                "seq": False, "ordered": False})
    return _only(out, only)


HELD_SOURCES = {
    "vc5": ("varchar(5)", [("v1", "17"), ("neg", "-1"), ("n256", "256"), ("pad", " 12 "), ("dec", "1.005"),
                           ("alpha", "abc"), ("blank", "   "), ("exp", "1e5")]),
    "vcmax": ("varchar(max)", [("v1", "17"), ("big", "3000000000"), ("dec", "12.345"), ("date", "2024-02-29"),
                               ("uid", "6F9619FF-8B86-D011-B42D-00C04FC964FF"), ("dto", "2024-02-29 13:45:10 +08:00")]),
    "nvcmax": ("nvarchar(max)", [("v1", "17"), ("dec", "12.345"), ("date", "2024-02-29"), ("alpha", "abc")]),
    "ch1": ("char(1)", [("v1", "7"), ("alpha", "a"), ("blank", " ")]),
    "nch5": ("nchar(5)", [("v1", "17"), ("alpha", "abc"), ("pad", " 12")]),
    "dec103": ("decimal(10,3)", [("v1", "12.345"), ("half", "2.505"), ("neg", "-0.005"), ("max", "9999999.999")]),
    "d3810": ("decimal(38,10)", [("v1", "12.5000000000"), ("big", "1234567890123456789012345678.1234567890"),
                                 ("tiny", "-0.0000000005")]),
    "dt20": ("datetime2(0)", [("v1", "2024-02-29 13:45:10"), ("min", "0001-01-01 00:00:00"),
                              ("max", "9999-12-31 23:59:59")]),
    "dt27": ("datetime2(7)", [("v1", "2024-02-29 13:45:10.1234567"), ("carry", "2024-02-29 23:59:59.9999999"),
                              ("d1752", "1752-12-31 23:59:59.9999999"), ("max", "9999-12-31 23:59:59.9999999")]),
    "time0": ("time(0)", [("v1", "13:45:10"), ("max", "23:59:59")]),
    "time7": ("time(7)", [("v1", "13:45:10.1234567"), ("max", "23:59:59.9999999")]),
    "dto0": ("datetimeoffset(0)", [("v1", "2024-02-29 13:45:10 +08:00"), ("neg", "2024-02-29 23:30:00 -05:00")]),
    "dto7": ("datetimeoffset(7)", [("v1", "2024-02-29 13:45:10.1234567 +08:00"),
                                   ("max", "9999-12-31 23:59:59.9999999 +00:00")]),
}
HELD_TARGETS = ["varchar(100)", "nvarchar(max)", "char(1)", "nchar(10)", "decimal(10,2)", "decimal(38,10)",
                "datetime2(0)", "datetime2(7)", "time(0)", "time(7)", "datetimeoffset(7)"]
HELD_TEXTS = [("fullwidth", "１２"), ("nbsp_tail", "12 "), ("nbsp_head", " 12"), ("negzero", "-0"),
              ("pluszero", "+0.0"), ("huge_exp", "1e400"), ("tiny_exp", "1e-400"), ("bad_exp", "1.5E"),
              ("arabic", "٣"), ("hex_upper", "0x1F"), ("double_under", "1__0"), ("inner_space", "12 34"),
              ("money_neg", "$-5"), ("neg_money", "-$5"), ("paren", "(5)"), ("short_date", "2024-2-29"),
              ("dot_date", "29.02.2024"), ("style100", "Feb 29 2024 1:45PM"), ("iso_t", "2024-02-29T13:45:10"),
              ("frac8", "2024-02-29 13:45:10.12345678"), ("uid_short", "6F9619FF-8B86-D011-B42D-00C04FC964F"),
              ("uid_brace_lower", "{6f9619ff-8b86-d011-b42d-00c04fc964ff}"),
              ("two_offsets", "2024-02-29 13:45:10 +08:00 +00:00"), ("offset_over", "2024-02-29 13:45:10 +14:01")]
HELD_TEXT_TYPES = ("varchar(40)", "nvarchar(40)")
HELD_TEXT_TARGETS = ["int", "bigint", "decimal(10,3)", "money", "float", "real", "bit", "date", "datetime",
                     "datetime2(7)", "time(7)", "datetimeoffset(7)", "uniqueidentifier"]
HELD_LITERALS = [("f_tiny", "1E-300"), ("f_big", "1E308"), ("f_max", "1.7976931348623157E308"),
                 ("f_min_norm", "2.2250738585072014E-308"), ("f_sub", "4.9E-324"), ("f_mid", "1E-130"),
                 ("d38", "12345678901234567890123456789012345678"),
                 ("d38_frac", "0.12345678901234567890123456789012345678"), ("int_over", "2147483648"),
                 ("int_min", "-2147483648"), ("big_over", "9223372036854775808"),
                 ("money_max", "$922337203685477.5807"), ("n_text", "N'Ā€漢'")]
HELD_PARTNER_TARGETS = ("varchar(40)", "int", "decimal(10,3)", "float", "datetime2(3)")


def _held(group, key, tag, form, target_type, text, probe, shape, shape_key, source_type_text):
    clean = re.sub(r"[()]", "", target_type or "literal").replace(",", "_")
    return {"id": "%s%s_%s_%s_%s_%s" % (HELD_PREFIX, group, form, key, tag, clean), "kind": "held_out",
            "group": group, "shape": shape, "shape_key": shape_key, "source": key, "tag": tag, "form": form,
            "syntax": FORMS[form][1] if form in FORMS else form, "type": target_type,
            "source_type": source_type_text, "tsql": text, "type_probe": probe, "seq": False, "ordered": False}


def held_out_cells(only=None):
    """The "held-out" cells (see the module text); ``--allowlist`` never reads them."""
    out = []
    for key, (type_text, values) in HELD_SOURCES.items():
        national = type_text.startswith("n")
        for tag, value in values:
            typed = "CAST(%s%s AS %s)" % ("N" if national else "", _quote(value), type_text)
            for form in ("cast", "try_cast"):
                for target_type in TARGET_TYPES + HELD_TARGETS:
                    convert = converter(form, target_type)
                    out.append(_held("sibling_source", key, tag, form, target_type,
                                     "SELECT %s AS v" % convert(typed), "SELECT %s" % _props(typed), "expr",
                                     "expression", type_text))
    for key in COLUMN_SOURCES:
        for tag in edges(key):
            for form in ("cast", "try_cast"):
                for target_type in HELD_TARGETS:
                    out.append(_held("sibling_target", key, tag, form, target_type,
                                     shape_text("col", key, tag, converter(form, target_type)),
                                     type_probe_text("col", key, tag), "col", "column", source_type(key)))
    for text_type in HELD_TEXT_TYPES:
        national = text_type.startswith("n")
        for tag, value in HELD_TEXTS:
            typed = "CAST(%s%s AS %s)" % ("N" if national else "", _quote(value), text_type)
            for form in ("cast", "try_cast"):
                for target_type in HELD_TEXT_TARGETS:
                    out.append(_held("text_" + text_type.partition("(")[0], "txt", tag, form, target_type,
                                     "SELECT %s AS v" % converter(form, target_type)(typed),
                                     "SELECT %s" % _props(typed), "expr", "expression", text_type))
    tiny = _row("flt", "tiny")
    for tag, value in HELD_LITERALS:
        out.append(_held("literal", "lit", tag, "bare", None, "SELECT %s AS v" % value, "SELECT %s" % _props(value),
                         "lit", "literal", None))
        out.append(_held("literal_compare", "lit", tag, "compare", None,
                       "SELECT CASE WHEN e.e_flt < %s THEN 'lt' WHEN e.e_flt = %s THEN 'eq' ELSE 'ge' END AS v "
                       "FROM w_edge AS e WHERE e.id = %d" % (value, value, tiny),
                       "SELECT %s" % _props(value), "lit", "literal", None))
    for key in COLUMN_SOURCES:
        partner, expression = PARTNERS[key]
        inner = "SELECT %s AS x FROM w_edge AS e WHERE e.id = %d" % (_col(key), _row(key, "v1"))
        for tag in edges(partner):
            branch = "SELECT %s FROM w_edge AS e WHERE e.id = %d" % (expression.replace("{a}", "e."),
                                                                     _row(partner, tag))
            for target_type in HELD_PARTNER_TARGETS:
                convert = converter("cast", target_type)
                out.append(_held("union_partner", key, "%s_%s" % (partner, tag), "cast", target_type,
                                 "SELECT %s AS v FROM (%s UNION ALL %s) AS u" % (convert("u.x"), inner, branch),
                                 "SELECT %s FROM w_edge AS e WHERE e.id = %d" % (_props(_col(key)), _row(key, "v1")),
                                 "union2", "column", source_type(key)))
                coalesce = "COALESCE(%s, %s)" % (_col(key), expression.replace("{a}", "e."))
                out.append(_held("coalesce_partner", key, "%s_%s" % (partner, tag), "cast", target_type,
                                 "SELECT %s AS v FROM w_edge AS e WHERE e.id = %d" % (convert(coalesce),
                                                                                      _row(partner, tag)),
                                 "SELECT %s FROM w_edge AS e WHERE e.id = %d" % (_props(coalesce), _row(partner, tag)),
                                 "coalesce", "expression", source_type(key)))
    return _only(out, only)


REQUIRED_PREFIX = "rcr_"
REQUIRED_SHAPES = {"req_lit": "literal", "req_col": "column", "req_expr": "expression"}
REQUIRED_SYNTAXES = ("cast", "try_cast")
REQUIRED_SOURCES = ("tinyint", "smallint", "int", "bigint", "bit", "money", "smallmoney", "float", "real")
REQUIRED_DECIMAL_TARGETS = ("decimal(5,0)", "decimal(5,2)", "decimal(12,0)", "decimal(10,3)", "decimal(20,0)",
                            "decimal(20,4)", "decimal(38,0)", "decimal(30,5)")
REQUIRED_TARGETS = ("tinyint", "smallint", "int", "bigint", "bit", "money", "smallmoney", "real", "float", "datetime",
                    "smalldatetime") + REQUIRED_DECIMAL_TARGETS
REQUIRED_GRID_DIGITS = {"datetime": 10, "smalldatetime": 8, "money": 6, "smallmoney": 6, "real": 10, "float": 10}
REQUIRED_SIDES = ("below", "at", "above")
INT_LITERAL = (-2147483648, 2147483647)
MONEY_LITERAL_LOW = Fraction(-9223372036854775807, 10000)


def _facts_module():
    if str(TOOL_DIR) not in sys.path:
        sys.path.insert(0, str(TOOL_DIR))
    from tsql_translator import tsql_facts
    return tsql_facts


def required_source(type_text):
    """The source domain of a type of the required cells: its facts family, range and resolution (``step`` for the
    int, bit, money and decimal types; ``bits``, ``emin`` and ``tiny``, the least normal value, for float and real)."""
    tf = _facts_module()
    name, precision, scale = tf.target_parts(type_text)
    if name in tf.INTS or name == "bit":
        low, high = tf.INTS.get(name, (0, 1))
        return {"type": type_text, "name": name, "step": Fraction(1), "low": Fraction(low), "high": Fraction(high),
                "scale": 0}
    if name in tf.MONEYS:
        low, high = tf.MONEYS[name]
        return {"type": type_text, "name": name, "step": Fraction(1, 10000), "low": low, "high": high, "scale": 4}
    if name == "decimal":
        top = Fraction(10 ** precision - 1, 10 ** scale)
        return {"type": type_text, "name": name, "step": Fraction(1, 10 ** scale), "low": -top, "high": top,
                "scale": scale, "precision": precision}
    if name == "float":
        return {"type": type_text, "name": name, "bits": 53, "emin": -1022, "low": -tf.FLOAT_MAX,
                "high": tf.FLOAT_MAX, "tiny": tf.DBL_MIN}
    if name == "real":
        return {"type": type_text, "name": name, "bits": 24, "emin": -126, "low": -tf.REAL_MAX, "high": tf.REAL_MAX,
                "tiny": Fraction(2) ** -126}
    return None


def _next_binary(spec, value, up):
    """The binary64 or binary32 value next to the binary ``value`` of the source ``spec``, up or down; None past the
    largest finite value."""
    if spec["bits"] == 53:
        found = math.nextafter(float(value), math.inf if up else -math.inf)
    else:
        single = struct.unpack("<I", struct.pack("<f", float(value)))[0]
        if value == 0:
            single = 1 if up else 0x80000001
        elif (value > 0) == up:
            single += 1
        else:
            single -= 1
        found = struct.unpack("<f", struct.pack("<I", single))[0]
    return Fraction(found) if math.isfinite(found) else None


def _inside(spec, value):
    if value is None or not spec["low"] <= value <= spec["high"]:
        return False
    if "step" in spec:
        return (value / spec["step"]).denominator == 1
    return value == 0 or abs(value) >= spec["tiny"] and _facts_module().nearest_binary(value, spec["bits"],
                                                                                        spec["emin"]) == value


def _side(spec, m, side):
    """The source value next to the point ``m``: the greatest below it, ``m`` itself, or the least above it (None
    when the source has no such value)."""
    if side == "at":
        found = m
    elif "step" in spec:
        k = m / spec["step"]
        whole = math.ceil(k) - 1 if side == "below" else math.floor(k) + 1
        found = whole * spec["step"]
    elif side == "below" and m > spec["high"]:
        found = spec["high"]
    elif side == "above" and m < spec["low"]:
        found = spec["low"]
    else:
        tf = _facts_module()
        near = tf.nearest_binary(m, spec["bits"], spec["emin"])
        if side == "below":
            found = near if near < m else _next_binary(spec, near, False)
        else:
            found = near if near > m else _next_binary(spec, near, True)
    return found if _inside(spec, found) else None


def _bound_points(plan):
    """[(tag, point)]: the source values where the result of ``plan`` (``tsql_facts.Final``) goes from the greatest or
    the least value inside the range to an error."""
    if plan.low is None or plan.high is None:
        return []
    if plan.rounding == "truncate":
        width = Fraction(1)
    elif plan.rounding in ("half_away", "half_up"):
        width = plan.step / 2
    elif plan.rounding in ("binary32", "binary64"):
        bits = 24 if plan.rounding == "binary32" else 53
        width = Fraction(2) ** (plan.high.numerator.bit_length() - bits) / 2
    else:
        width = Fraction(1, 2)
    return [("hi", plan.high + width), ("lo", plan.low - width)]


def _grid_points(plan, target, spec):
    """[(tag, point)]: grid midpoints inside the range (a tie of the rounding of ``plan``), positive and negative:
    datetime the decimal tie of 40.5 ticks and the tie of 1/1024 day (a binary64 and decimal value), smalldatetime
    10.5 minutes and the tie of 1/64 day (``tsql_facts.DAY_TIES``), real from float also 2^-150 (the tie of 0 and
    the least binary32 value)."""
    rounding = plan.rounding
    if rounding == "truncate":
        base = [Fraction(2)]
    elif rounding in ("half_away", "half_up"):
        halves = {"datetime": (81, 50625), "smalldatetime": (21, 45)}.get(target, (21,))
        base = [1 + plan.step * Fraction(n, 2) for n in halves]
    elif rounding in ("binary32", "binary64"):
        bits = 24 if rounding == "binary32" else 53
        base = [1 + Fraction(1, 2 ** bits), Fraction(2 ** bits + 1)]
        if rounding == "binary32" and spec.get("bits") == 53:
            base.append(Fraction(1, 2 ** 150))
    else:
        base = []
    out = []
    for n, point in enumerate(base):
        out += [("grid%d" % n, point), ("gridn%d" % n, -point)]
    return out


def _carry_points(target):
    """[(tag, point)]: the second carry and the day carry of datetime (10:00:01 and the end of a day, also of a
    negative day) and the day carry of smalldatetime (23:59:30), each half a step before the carry."""
    tf = _facts_module()
    if target == "datetime":
        half = Fraction(1, 2 * tf.TICKS_PER_DAY)
        return [("carry_s", 1 + Fraction(36001, 86400) - half), ("carry_d", 2 - half), ("carry_dn", -1 - half)]
    if target == "smalldatetime":
        return [("carry_d", 2 - Fraction(1, 2 * tf.MINUTES_PER_DAY))]
    return []


def _order_points(spec, plan):
    """[(tag, value)]: a source value strictly between the greatest (least) value inside the range and the point of
    the error, where "round, then check" keeps the value and "check, then round" would raise."""
    if plan.low is None or plan.rounding not in ("truncate", "half_away", "half_up"):
        return []
    width = Fraction(1) if plan.rounding == "truncate" else plan.step / 2
    out = []
    for tag, bound, sign in (("order_hi", plan.high, 1), ("order_lo", plan.low, -1)):
        point = bound + sign * width / 2
        found = _side(spec, point, "at")
        if found is None:
            found = _side(spec, point, "below" if sign > 0 else "above")
        if found is not None and 0 < sign * (found - bound) < width:
            out.append((tag, found))
    return out


def required_points(source, target):
    """[(tag, exact value)] of the required cells of converting a value of the source type ``source`` to the target
    type ``target`` (see the module text), each value once (the first tag)."""
    tf = _facts_module()
    spec = required_source(source)
    plan = tf.final(target, spec["name"]) if spec else None
    if plan is None:
        return []
    found = {}

    def add(tag, value):
        if value is not None and _inside(spec, value) and value not in found:
            found[value] = tag
    for tag, point in _bound_points(plan) + _grid_points(plan, target, spec) + _carry_points(target):
        for side in REQUIRED_SIDES:
            add("%s_%s" % (tag, side), _side(spec, point, side))
    for tag, value in _order_points(spec, plan):
        add(tag, value)
    least = spec.get("step") or spec.get("tiny")
    for tag, value in (("src_min", spec["low"]), ("src_max", spec["high"]), ("zero", Fraction(0)),
                       ("tiny", least), ("tiny_neg", -least)):
        add(tag, value)
    return [(tag, value) for value, tag in found.items()]


def _decimal_text(value, scale):
    units = abs(value) * 10 ** scale
    digits = str(units.numerator).rjust(scale + 1, "0")
    return ("-" if value < 0 else "") + (digits[:-scale] + "." + digits[-scale:] if scale else digits)


def _float_literal(value):
    text = repr(float(value))
    if "e" in text:
        mantissa, _, exponent = text.partition("e")
        return "%sE%s" % (mantissa, exponent)
    return text + "E0"


def _band(precision):
    tc = _convert_module()
    return next((low, high) for low, high in tc.DECIMAL_BANDS if low <= precision <= high)


def _decimal_literal(spec, value):
    """(text, natural type) of a decimal literal of ``value`` whose type is in the parameter class of the decimal
    source ``spec`` (trailing zeros raise its precision into the band), or None (an int literal, or no such text)."""
    low, high = _band(spec["precision"])
    whole = math.floor(abs(value))
    digits = len(str(whole)) if whole else 0
    if spec["scale"] == 0:
        if INT_LITERAL[0] <= value <= INT_LITERAL[1] or not low <= digits <= high:
            return None
        return _decimal_text(value, 0), "decimal(%d,0)" % digits
    scale = max(spec["scale"], low - digits)
    if digits + scale > high:
        return None
    return _decimal_text(value, scale), "decimal(%d,%d)" % (digits + scale, scale)


def required_value(shape, spec, value):
    """(T-SQL of the value, its source type, its plain text, its precision and scale) of an exact source value in the
    required shape ``shape``, or None when the shape has no such value (a literal of a type with no literal)."""
    name = spec["name"]
    if name in ("float", "real"):
        text = _float_literal(value)
    elif name in ("money", "smallmoney"):
        text = _decimal_text(value, 4)
    elif name == "decimal":
        text = _decimal_text(value, spec["scale"])
    else:
        text = str(int(value))
    expression = "CAST(%s AS %s)" % (text, spec["type"])
    if shape == "req_expr":
        return expression, spec["type"], text, spec.get("precision"), spec.get("scale")
    if shape == "req_col":
        return "d.x", spec["type"], text, spec.get("precision"), spec.get("scale"), expression
    if name == "int" and INT_LITERAL[0] <= value <= INT_LITERAL[1]:
        return text, "int", text, None, None
    if name == "float":
        return text, "float", text, None, None
    if name == "money" and value >= MONEY_LITERAL_LOW:
        return ("-$" + text[1:]) if value < 0 else "$" + text, "money", text, None, None
    if name == "decimal":
        found = _decimal_literal(spec, value)
        if found is None:
            return None
        literal_text, natural = found
        _, precision, scale = _facts_module().target_parts(natural)
        return literal_text, natural, literal_text, precision, scale
    return None


def required_expect(target, source_type, text, precision, scale, syntax):
    """The result that the facts model gives for the cell (design step 4: the literal is first normalized to its SQL
    Server source representation, ``tsql_facts.source_value``, and literals and run-time values take the one plan
    ``tsql_facts.final``): "value:<numerator>/<denominator>" (days since 1900-01-01 for datetime and smalldatetime),
    "raise:<msg>" ("raise:" when the facts name no number) or, for TRY_CAST, "null" where CAST raises."""
    tf = _facts_module()
    family = tf.target_parts(source_type)[0]
    value = tf.source_value(family, text, precision, scale)
    result = tf.convert(target, family, value)
    if isinstance(result, tf.Raise):
        if syntax == "try_cast":
            return "null"
        return "raise:%s" % ("" if result.msg is None else result.msg)
    return "value:%d/%d" % (result.numerator, result.denominator)


def _decimal_sources(target):
    """The decimal source types of the required cells of ``target``: for each precision band of the parameter
    classes (``tsql_convert.DECIMAL_BANDS``) its widest precision with scale 0, with the scale that reaches the
    greatest bound of the target, and with the scale that reaches its grid."""
    tf = _facts_module()
    tc = _convert_module()
    plan = tf.final(target, "decimal")
    name, _, target_scale = tf.target_parts(target)
    if plan.high is not None:
        digits = len(str(math.floor(max(abs(plan.low), abs(plan.high))) + 1))
    else:
        digits = 1
    grid = REQUIRED_GRID_DIGITS.get(name, (target_scale or 0) + 2)
    out = []
    for _, high in tc.DECIMAL_BANDS:
        for scale in (0, min(high, max(1, high - digits)), min(high - 1, max(1, grid))):
            text = "decimal(%d,%d)" % (high, scale)
            if text not in out:
                out.append(text)
    return out


REQUIRED_EXACT_SCALE = {"money": 4, "smallmoney": 4, "datetime": 4, "smalldatetime": 1}


def exact_scale(target):
    """The greatest decimal scale whose every value the target type ``target`` holds with no rounding: the scale of a
    decimal target, 4 for money and smallmoney, 4 for datetime (10^-4 day is 2592 ticks of 1/300 s; 10^-5 is not a
    whole tick), 1 for smalldatetime (10^-1 day is 144 minutes), else 0 (an int type, bit, a binary float)."""
    name, _, scale = _facts_module().target_parts(target)
    return scale if name == "decimal" else REQUIRED_EXACT_SCALE.get(name, 0)


def _scale_sources(target):
    """The decimal source types beyond ``_decimal_sources`` that cover each distinct scale behaviour of a source class
    for the target ``target``: per
    precision band, at its widest precision the least scale (1) and the greatest scale (the precision), the
    ``exact_scale`` of the target and the scale above it (the scale where the conversion starts to round); and the two
    members on each side of each point where the source starts to pass a bound of the target (``_passes``), along the
    precisions of scale 0 and along the scales of the widest precision; then, for each behaviour of a member of the
    class (``scale_behaviour``) that no chosen source has, the member of that behaviour with the greatest value."""
    tc = _convert_module()
    have = _decimal_sources(target)
    grid = exact_scale(target)
    out = []
    for low, high in tc.DECIMAL_BANDS:
        found = [(high, 1), (high, high)] + [(high, s) for s in (grid, grid + 1) if 1 <= s <= high]
        for line in ([(p, 0) for p in range(low, high + 1)], [(high, s) for s in range(1, high + 1)]):
            relation = [_passes("decimal(%d,%d)" % ps, target) for ps in line]
            for at in range(1, len(line)):
                if relation[at] != relation[at - 1]:
                    found += [line[at - 1], line[at]]
        chosen = {scale_behaviour(m, target) for m in have + ["decimal(%d,%d)" % ps for ps in found]
                  if _band(int(m[8:-1].split(",")[0])) == (low, high)}
        members = [(p, 0) for p in range(low, high + 1)] + [(p, s) for p in range(low, high + 1)
                                                            for s in range(1, p + 1)]
        for ps in sorted(members, key=lambda ps: (Fraction(10 ** ps[0] - 1, 10 ** ps[1]), ps[1]), reverse=True):
            behaviour = scale_behaviour("decimal(%d,%d)" % ps, target)
            if behaviour not in chosen:
                chosen.add(behaviour)
                found.append(ps)
        for ps in found:
            text = "decimal(%d,%d)" % ps
            if text not in have and text not in out:
                out.append(text)
    return out


def scale_behaviour(source, target):
    """(scale above 0, the bounds of ``target`` that ``source`` passes: ``_passes``, rounding: the scale of the source
    above the ``exact_scale`` of the target) of a decimal source type: the behaviour of a member of its class."""
    scale = _facts_module().target_parts(source)[2]
    return scale > 0, _passes(source, target), scale > exact_scale(target)


def _class_members(target):
    """The decimal types of the parameter class of the decimal type ``target`` (``tsql_convert.param_class``: its
    precision band, with scale 0 or with a scale from 1 to the precision), ordered by their greatest value."""
    _, precision, scale = _facts_module().target_parts(target)
    low, high = _band(precision)
    if scale == 0:
        found = [(p, 0) for p in range(low, high + 1)]
    else:
        found = [(p, s) for p in range(low, high + 1) for s in range(1, p + 1)]
    return ["decimal(%d,%d)" % ps for ps in sorted(found, key=lambda ps: (Fraction(10 ** ps[0] - 1, 10 ** ps[1]),
                                                                          ps[1]))]


def _passes(source, target):
    """(passes the greatest value, passes the least value): True where the source type ``source`` has a value that
    rounds past that bound of the target type ``target`` (the required point "hi_above" or "lo_below")."""
    tags = {tag for tag, _ in required_points(source, target)}
    return "hi_above" in tags, "lo_below" in tags


_CLASS_TARGETS = {}


def class_bound_targets(target):
    """[(member, sources)] of the decimal class of ``target`` beyond ``target`` itself: the members with the
    least and the greatest bound of the class, of its least scale and of its greatest scale, with every source of
    the required cells (``REQUIRED_SOURCES`` and their ``_decimal_sources``); and for each source of
    ``REQUIRED_SOURCES``, the two members on each side of the point where its values start to pass a bound
    (``_passes``: below it every member is passed, above it none), with that source. Every other member has the bound
    relation of a member next to it for every source."""
    found = _CLASS_TARGETS.get(target)
    if found is not None:
        return found
    members = _class_members(target)
    tf = _facts_module()
    scales = sorted({tf.target_parts(m)[2] for m in members})
    corners = [members[0], members[-1]]
    for scale in (scales[0], scales[-1]):
        at = [m for m in members if tf.target_parts(m)[2] == scale]
        corners += [at[0], at[-1]]
    out = collections.OrderedDict()
    for member in corners:
        if member != target:
            out.setdefault(member, []).extend(s for s in REQUIRED_SOURCES + tuple(_decimal_sources(member))
                                              if s not in out.get(member, []))
    for source in REQUIRED_SOURCES:
        before = None
        for member in members:
            now = _passes(source, member)
            if before is not None and now != before[1]:
                for side in (before[0], member):
                    if side != target and source not in out.setdefault(side, []):
                        out[side].append(source)
            before = (member, now)
    _CLASS_TARGETS[target] = found = list(out.items())
    return found


def required_pairs():
    """[(target type, [source types])] of the required cells: each target of ``REQUIRED_TARGETS`` with
    ``REQUIRED_SOURCES``, its ``_decimal_sources`` and its ``_scale_sources``, then the members of each decimal class
    that ``class_bound_targets`` adds, with their sources."""
    out = [(target, list(REQUIRED_SOURCES + tuple(_decimal_sources(target)) + tuple(_scale_sources(target))))
           for target in REQUIRED_TARGETS]
    for target in REQUIRED_DECIMAL_TARGETS:
        out.extend(class_bound_targets(target))
    return out


def required_key(source_key, target_key, shape_key, syntax, tc=None):
    """The key of the required cells of a conversion: (source family, its parameter class, target family, its
    parameter class, shape key, syntax class); a class is "" for a type without parameters."""
    tc = tc or _convert_module()
    return (tc.type_family(source_key), tc.param_class("source", source_key, target_key) or "",
            tc.type_family(target_key), tc.param_class("target", target_key, source_key) or "", shape_key, syntax)


def required_pair(source, target, tc=None):
    """True for a conversion whose plan ``tsql_facts.final`` gives (a number family to a number type, datetime or
    smalldatetime): its CAST and TRY_CAST entries are certified only by complete required cells."""
    tc = tc or _convert_module()
    tf = _facts_module()
    return tf.FAMILY_NAMES.get(tc.type_family(source)) in tf.NUMBER_FAMILIES and \
        tc.type_family(target) in tf.NUMBER_TARGETS


def _clean(text):
    return re.sub(r"[()]", "", text).replace(",", "_")


def required_cells(only=None):
    """The "required" cells (see the module text): for each target type and its source types of ``required_pairs``,
    each value of ``required_points``, each shape of ``REQUIRED_SHAPES`` that has the value and each syntax of
    ``REQUIRED_SYNTAXES``."""
    tc = _convert_module()
    out = []
    for target, sources in required_pairs():
        for source in sources:
            spec = required_source(source)
            for tag, value in required_points(source, target):
                for shape, shape_key in REQUIRED_SHAPES.items():
                    made = required_value(shape, spec, value)
                    if made is None:
                        continue
                    operand, source_type, text, precision, scale = made[:5]
                    for syntax in REQUIRED_SYNTAXES:
                        convert = converter(syntax, target)
                        if shape == "req_col":
                            tsql = "SELECT %s AS v FROM (SELECT %s AS x) AS d" % (convert(operand), made[5])
                        else:
                            tsql = "SELECT %s AS v" % convert(operand)
                        key = required_key(tc.type_key(source_type), tc.type_key(target), shape_key, syntax, tc)
                        out.append({"id": "%s%s_%s_%s_%s_%s" % (REQUIRED_PREFIX, shape[4:], syntax, _clean(source),
                                                                _clean(target), tag),
                                    "kind": "required", "shape": shape, "shape_key": shape_key, "source": source,
                                    "tag": tag, "form": syntax, "syntax": syntax, "type": target,
                                    "source_type": source_type, "tsql": tsql,
                                    "type_probe": "SELECT %s" % _props(operand) if shape == "req_lit" else None,
                                    "seq": False, "ordered": False,
                                    "required": {"key": list(key), "value": "%d/%d" % (value.numerator,
                                                                                       value.denominator),
                                                 "text": text,
                                                 "expect": required_expect(target, source_type, text, precision,
                                                                           scale, syntax)}})
    return _only(out, only)


def required_index(found=None):
    """{required key: [cell]} of the required cells (``required_cells`` and ``required_write_cells`` when ``found`` is
    None)."""
    index = collections.defaultdict(list)
    for cell in required_cells() + required_write_cells() if found is None else found:
        index[tuple(cell["required"]["key"])].append(cell)
    return dict(index)


WRITE_PREFIX = "rcw_"
WRITE_SYNTAX = "assign"
WRITE_TABLE = "w_req"
WRITE_ROWS = {"insert": 1, "update": 0}
WRITE_PG = {"real": "real", "money": "decimal(19, 4)", "smallmoney": "decimal(10, 4)", "datetime": "timestamp(3)",
            "smalldatetime": "timestamp(0)", "tinyint": "smallint", "smallint": "smallint", "int": "integer",
            "bigint": "bigint", "bit": "boolean", "float": "double precision"}
WRITE_ORACLE = {"real": ("BINARY_FLOAT", None, None), "money": ("NUMBER", 19, 4), "smallmoney": ("NUMBER", 10, 4),
                "tinyint": ("NUMBER", 3, 0), "smallint": ("NUMBER", 5, 0), "int": ("NUMBER", 10, 0),
                "bigint": ("NUMBER", 19, 0), "bit": ("NUMBER", 1, 0), "float": ("BINARY_DOUBLE", None, None),
                "datetime": ("TIMESTAMP(3)", None, None), "smalldatetime": ("DATE", None, None)}
WRITE_ORACLE_DATE = {"datetime": "c_datetime_odate"}


def required_write_pairs():
    """[(target type, [source types])] of the write set: the pairs of ``required_pairs`` that ``tsql_facts.final``
    plans."""
    tc = _convert_module()
    out = []
    for target, sources in required_pairs():
        kept = [s for s in sources if required_pair(s, target, tc)]
        if kept:
            out.append((target, kept))
    return out


def write_column(target):
    """The column of the write table for the target type ``target``."""
    return "c_" + _clean(target)


def write_target_columns(target):
    """[column] of the write table for the target type ``target``: ``write_column`` and, for a type of
    ``WRITE_ORACLE_DATE``, the column that Oracle holds as DATE (the catalogue of the fixture and of a client holds a
    datetime column as DATE; the translated DDL makes TIMESTAMP(3)): a write certificate covers only the column types
    that it measured, so the key of the pair holds the cells of both."""
    return [write_column(target)] + ([WRITE_ORACLE_DATE[target]] if target in WRITE_ORACLE_DATE else [])


def write_columns():
    """[(column, T-SQL type)] of the write table ``WRITE_TABLE``: the columns of each target of the write set
    (``write_target_columns``)."""
    return [(column, target) for target, _ in required_write_pairs() for column in write_target_columns(target)]


def oracle_date_column(column):
    """True for a column of the write table that Oracle holds as DATE (``WRITE_ORACLE_DATE`` and smalldatetime)."""
    return column in WRITE_ORACLE_DATE.values() or column == write_column("smalldatetime")


def required_write_cells(only=None):
    """The write set of the required cells: each value of the
    required cells of a bounds pair (``required_write_pairs``), in each shape of ``REQUIRED_SHAPES`` that has it,
    written into the column of its target type of ``WRITE_TABLE`` by INSERT (row 1) and by UPDATE (row 0, which the
    measurement inserts with the table), and read back by the check query. The column shape is a column of a derived
    table, written by ``INSERT .. SELECT`` only (the PostgreSQL translation refuses ``UPDATE .. FROM`` a derived table:
    no unique key proves one source row). The key has the syntax class "assign"; the expected result is the model of
    the CAST (SQL Server's assignment of these pairs is its CAST)."""
    tc = _convert_module()
    out = []
    for target, sources in required_write_pairs():
        for column, source in ((c, s) for c in write_target_columns(target) for s in sources):
            spec = required_source(source)
            for tag, value in required_points(source, target):
                for shape, shape_key in REQUIRED_SHAPES.items():
                    made = required_value(shape, spec, value)
                    if made is None:
                        continue
                    operand, source_type, text, precision, scale = made[:5]
                    key = required_key(tc.type_key(source_type), tc.type_key(target), shape_key, WRITE_SYNTAX, tc)
                    for operation, row in WRITE_ROWS.items():
                        if operation == "insert" and shape == "req_col":
                            tsql = "INSERT INTO %s (id, %s) SELECT %d, d.x FROM (SELECT %s AS x) AS d" % (
                                WRITE_TABLE, column, row, made[5])
                        elif operation == "insert":
                            tsql = "INSERT INTO %s (id, %s) VALUES (%d, %s)" % (WRITE_TABLE, column, row, operand)
                        elif shape == "req_col":
                            continue
                        else:
                            tsql = "UPDATE %s SET %s = %s WHERE id = %d" % (WRITE_TABLE, column, operand, row)
                        out.append({"id": "%s%s_%s_%s_%s_%s" % (WRITE_PREFIX, shape[4:], operation, _clean(source),
                                                                column[2:], tag),
                                    "kind": "required_write", "shape": shape, "shape_key": shape_key, "column": column,
                                    "source": source, "tag": tag, "form": operation, "syntax": WRITE_SYNTAX,
                                    "type": target, "source_type": source_type, "tsql": tsql,
                                    "check": "SELECT %s AS v FROM %s WHERE id = %d" % (column, WRITE_TABLE, row),
                                    "type_probe": "SELECT %s" % _props(operand) if shape == "req_lit" else None,
                                    "seq": False, "ordered": False,
                                    "required": {"key": list(key), "value": "%d/%d" % (value.numerator,
                                                                                       value.denominator),
                                                 "text": text,
                                                 "expect": required_expect(target, source_type, text, precision,
                                                                           scale, "cast")}})
    return _only(out, only)


def write_table_ddl(engine, tsql=None, contexts=None):
    """[statement] that makes ``WRITE_TABLE`` on ``engine`` with its row 0: the T-SQL on SQL Server; on the targets the
    translation of that T-SQL (the column types and the range checks of the translator), and smalldatetime, which the
    translator does not create, as the catalogue of the fixture holds it (PostgreSQL timestamp(0), Oracle DATE)."""
    columns = write_columns()
    plain = [(c, t) for c, t in columns if not oracle_date_column(c) or (engine == "postgres" and t != "smalldatetime")]
    tsql_text = "CREATE TABLE %s (id int NOT NULL PRIMARY KEY, %s)" % (
        WRITE_TABLE, ", ".join("%s %s NULL" % ct for ct in (columns if engine == "mssql" else plain)))
    if engine == "mssql":
        out = [tsql_text]
    else:
        result = tsql.translate(tsql_text, contexts[engine])
        if not result.ok:
            raise RuntimeError("the write table does not translate on %s: %s" % (engine, result.refusal.message))
        out = [result.sql]
        out += ["ALTER TABLE %s ADD %s %s" % (WRITE_TABLE, c, "timestamp(0)" if engine == "postgres" else "DATE")
                for c, t in columns if (c, t) not in plain]
    return out + ["INSERT INTO %s (id) VALUES (%d)" % (WRITE_TABLE, WRITE_ROWS["update"])]


def write_catalogue(doc, engine):
    """The catalogue document ``doc`` of the dml fixture on ``engine`` with ``WRITE_TABLE`` added (the column types of
    ``write_table_ddl``)."""
    doc = json.loads(json.dumps(doc))
    tf = _facts_module()
    if engine == "postgres":
        columns = [{"name": "id", "type": "int", "kind": None, "not_null": True, "default": None, "field": None,
                    "tsql_type": "int"}]
        for column, target in write_columns():
            name, precision, scale = tf.target_parts(target)
            pg = "decimal(%d, %d)" % (precision, scale) if name == "decimal" else WRITE_PG[name]
            columns.append({"name": column, "type": pg, "kind": None, "not_null": False, "default": None,
                            "field": None, "tsql_type": target})
        doc["tables"].append({"name": WRITE_TABLE, "kind": "table", "model": None,
                              "keys": [{"type": "P", "columns": ["id"]}], "columns": columns})
        return doc
    home = next(o for o in doc["objects"] if o["name"] == "W_EDGE")
    columns = [{"name": "ID", "data_type": "NUMBER", "length": None, "precision": 10, "scale": 0, "nullable": False,
                "tsql_type": "int", "identity": False, "virtual": False}]
    for column, target in write_columns():
        name, precision, scale = tf.target_parts(target)
        data_type, precision, scale = ("NUMBER", precision, scale) if name == "decimal" else \
            ("DATE", None, None) if oracle_date_column(column) else WRITE_ORACLE[name]
        columns.append({"name": column.upper(), "data_type": data_type, "length": None, "precision": precision,
                        "scale": scale, "nullable": True, "tsql_type": target, "identity": False, "virtual": False})
    doc["objects"].append(dict(home, name=WRITE_TABLE.upper(), columns=columns,
                               keys=[{"type": "P", "columns": ["ID"]}]))
    return doc


STAMP = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?)?$")


def _day_number(text, target):
    """The days since 1900-01-01 of a datetime or smalldatetime text of the harness (a datetime to its 1/300 s tick),
    or None."""
    import datetime as dt
    found = STAMP.match(str(text).strip())
    if not found:
        return None
    tf = _facts_module()
    year, month, day, hour, minute, second = (int(v or 0) for v in found.groups()[:6])
    days = (dt.date(year, month, day) - dt.date(1900, 1, 1)).days
    fraction = Fraction(int(found.group(7)), 10 ** len(found.group(7))) if found.group(7) else Fraction(0)
    seconds = hour * 3600 + minute * 60 + second
    if target == "datetime":
        return days + Fraction(seconds * 300 + round(fraction * 300), tf.TICKS_PER_DAY)
    return days + (seconds + fraction) / 86400


def _reference_value(target, text):
    name = target.partition("(")[0]
    try:
        if name in ("datetime", "smalldatetime"):
            return _day_number(text, name)
        if name in ("real", "float"):
            return Fraction(float(text))
        return Fraction(Decimal(str(text)))
    except (ArithmeticError, ValueError, TypeError):
        return None


def required_problem(cell, row):
    """None when the SQL Server reference of a measured required cell is the result of the facts model
    (``required_expect``), else the difference: a model that does not give SQL Server's result cannot place the
    required cells at the bounds and the grid of SQL Server, so the key is not proven."""
    expect = cell["required"]["expect"]
    ref = row.get("mssql") or {}
    if expect.startswith("raise:"):
        if ref.get("ok"):
            return "SQL Server gives a value where the model raises"
        if ref.get("ok") is not False or not re.search(r"\bMsg \d+\b", ref.get("error") or ""):
            return "no SQL Server error record with a message number where the model raises"
        msg = expect.partition(":")[2]
        if msg and not re.search(r"\bMsg %s\b" % msg, ref.get("error") or ""):
            return "SQL Server raises %s, the model Msg %s" % ((ref.get("error") or "")[:40], msg)
        return None
    if not ref.get("ok"):
        return "SQL Server raises %s, the model gives %s" % ((ref.get("error") or "")[:40], expect)
    rows = ref.get("exact") or ref.get("rows") or []
    if len(rows) != 1 or len(rows[0]) != 1:
        return "SQL Server gives %d rows" % len(rows)
    got = rows[0][0]
    if expect == "null":
        return None if got is None else "SQL Server gives %s, the model NULL" % got
    if got is None:
        return "SQL Server gives NULL, the model %s" % expect
    value = _reference_value(cell["type"], got)
    numerator, _, denominator = expect.partition(":")[2].partition("/")
    if value != Fraction(int(numerator), int(denominator)):
        return "SQL Server gives %s, the model %s" % (got, expect)
    return None


def cell_set(name, only=None):
    """The cells of ``--set`` ``name`` (SETS)."""
    if name == "cast":
        return cells(only)
    if name == "implicit":
        return implicit_cells(only)
    if name == "held-out":
        return held_out_cells(only)
    if name == "required":
        return required_cells(only)
    if name == "required-write":
        return required_write_cells(only)
    return cells(only) + implicit_cells(only) + held_out_cells(only) + required_cells(only) + \
        required_write_cells(only)


def is_held_out(cell_id, row=None):
    """True for a cell of the held-out set (its id, or its kind)."""
    return str(cell_id).startswith(HELD_PREFIX) or (row or {}).get("kind") == "held_out"


def volatile_counts(tsql_text, sql, target):
    """{kind: [T-SQL count, emitted count]} of the random values and the sequence values of a statement and its
    translation on ``target``. The emitted count is the translator's own. An Oracle NEXTVAL gives one value per row
    however often a statement
    names it, so the sequence kind counts on PostgreSQL only (nextval() gives a new value at each call)."""
    from tsql_translator import tsql_expr
    emitted = dict(zip(("random", "sequence"), tsql_expr.emitted_volatile_counts(sql or "")))
    out = {}
    for kind, made in VOLATILE_KINDS.items():
        if kind == "sequence" and target == "oracle":
            continue
        out[kind] = [len(made.findall(tsql_text or "")), emitted[kind]]
    return out


def internal_refusal(result):
    """The refusal message of a translation refused by an internal check or an internal error, else None."""
    if result is None or result.ok or result.refusal is None:
        return None
    message = result.refusal.message or ""
    return message if INTERNAL.search(message) else None


def static_row(cell_id, tsql_text, results):
    """The static record of one statement: {target: {...}}, with the statuses INTERNAL, COPIED, OK, REFUSED."""
    row = {"id": cell_id, "targets": {}}
    for target, result in results.items():
        record = {"ok": bool(result.ok), "refuse": None if result.ok else result.refusal.id,
                  "message": None if result.ok else (result.refusal.message or "")[:300],
                  "sql": result.sql if result.ok else None}
        counts = volatile_counts(tsql_text, result.sql if result.ok else None, target)
        record["volatile"] = counts
        if internal_refusal(result):
            record["status"] = "INTERNAL"
        elif result.ok and any(emitted > made for made, emitted in counts.values()):
            record["status"] = "COPIED"
        else:
            record["status"] = "OK" if result.ok else "REFUSED"
        row["targets"][target] = record
    return row


def static_contexts(tsql, tsql_schema, mode):
    """{target: Context} of ``mode`` with the catalogue of the dml fixture and the write table (``write_catalogue``)."""
    with open(TOOL_DIR / "tests" / "tsql_corpus" / "schema_fixture.json", encoding="utf-8") as handle:
        docs = json.load(handle)["catalogues"]["dml"]
    return {t: tsql.Context(target=t, mode=mode, schema=tsql_schema.build(write_catalogue(docs[t], t)),
                            options=tsql.Options()) for t in ENGINE_TARGETS}


def static_run(items, mode, code=None, out=None, label="read-CAST matrix"):
    """Translate every (id, T-SQL) of ``items`` on both targets with the translator of ``code`` and no engine; print
    the counts and the failing statements (INTERNAL, COPIED); returns the number of failing statements."""
    code = Path(code).resolve() if code else TOOL_DIR
    if str(code) not in sys.path:
        sys.path.insert(0, str(code))
    from tsql_translator import tsql
    from tsql_translator import tsql_schema
    contexts = static_contexts(tsql, tsql_schema, mode)
    counts = collections.Counter()
    failing = []
    handle = open(out, "w", encoding="utf-8") if out else None
    started = time.time()
    try:
        for cell_id, text in items:
            results = {t: tsql.translate(text, contexts[t]) for t in ENGINE_TARGETS}
            row = static_row(cell_id, text, results)
            for target, record in row["targets"].items():
                counts[(target, record["status"])] += 1
            bad = {t: r for t, r in row["targets"].items() if r["status"] in ("INTERNAL", "COPIED")}
            if bad:
                failing.append((cell_id, bad))
            if handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    finally:
        if handle:
            handle.close()
    print("%s static: %d statements x %d targets in %.0f s (translator %s)" % (
        label, len(items), len(ENGINE_TARGETS), time.time() - started, code))
    for target in ENGINE_TARGETS:
        print("  %-8s %s" % (target, ", ".join("%s %d" % (s, counts[(target, s)])
                                             for s in ("OK", "REFUSED", "INTERNAL", "COPIED"))))
    for cell_id, bad in failing[:60]:
        print("FAIL  %s  %s" % (cell_id, "; ".join("%s %s: %s" % (t, r["status"], (r["message"] or "volatile %s"
                                                                                  % r["volatile"])[:160])
                                                for t, r in bad.items())))
    print("%s: %d statement(s) with an internal refusal or a copied value" % (
        "FAILED" if failing else "OK", len(failing)))
    return len(failing)


def variant_type(row):
    """The T-SQL type text of a row of SQL_VARIANT_PROPERTY (BaseType, Precision, Scale, MaxLength), or None."""
    if not row or row[0] is None:
        return None
    base = str(row[0]).strip().lower()

    def number(value):
        return int(float(value)) if value not in (None, "") else 0
    precision, scale, length = number(row[1]), number(row[2]), number(row[3])
    if base in ("decimal", "numeric"):
        return "decimal(%d,%d)" % (precision, scale)
    if base in ("datetime2", "time", "datetimeoffset"):
        return "%s(%d)" % (base, scale)
    if base in ("varchar", "char", "varbinary", "binary"):
        return "%s(%d)" % (base, length)
    if base in ("nvarchar", "nchar"):
        return "%s(%d)" % (base, length // 2)
    return base


def _head(code):
    out = {}
    for key, args in (("head", ["rev-parse", "HEAD"]), ("tree", ["rev-parse", "HEAD^{tree}"]),
                      ("dirty", ["status", "--porcelain"])):
        try:
            text = subprocess.run(["git", "-C", str(code)] + args, capture_output=True, text=True,
                                  timeout=30).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            text = None
        out[key] = (len(text.splitlines()) if text else 0) if key == "dirty" else text
    return out


def _allow_digest(code):
    path = Path(code) / "tsql_convert_allow.py"
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


PROBE_FIELDS = (("type_probe", "mssql_source_type"), ("partner_probe", "mssql_partner_type"),
                ("required_probe", "mssql_required_type"))


def measure(args):
    code = Path(args.code).resolve() if args.code else TOOL_DIR
    sys.path.insert(0, str(TOOL_DIR / "tests" / "engines"))
    sys.path.insert(1, str(code))
    sys.path.insert(2, str(TOOL_DIR / "tools"))
    if args.env_dir:
        os.environ["TSQL_ENV_DIR"] = args.env_dir
    from tsql_translator import tsql
    from tsql_translator import tsql_schema
    import tsql_engine as eng
    import check_tsql_engines as engines
    import tsql_write_matrix as matrix
    if args.env_dir:
        eng.set_env_dir(args.env_dir)
    contexts = static_contexts(tsql, tsql_schema, "read")
    todo = cell_set(args.set, args.only.split(",") if args.only else None)
    writes = any(c.get("kind") == "required_write" for c in todo)
    write_contexts = static_contexts(tsql, tsql_schema, "write") if writes else {}
    starts = {engine: eng.sequence_starts("dml", engine) for engine in eng.ENGINES}
    types = {}
    started = time.time()
    meta = {"code": str(code), "git": _head(code), "allow_sha256": _allow_digest(code), "cells": len(todo),
            "set": args.set, "db": args.db, "assign": bool(args.assign), "servers": eng.server_versions(),
            "packages": eng.package_versions(), "started": time.strftime("%Y-%m-%d %H:%M:%S"),
            "write_table": WRITE_TABLE if writes else None}
    if writes:
        _write_table(eng, args.db, {e: write_table_ddl(e, tsql, write_contexts) for e in eng.ENGINES})
    try:
        with open(args.out, "w", encoding="utf-8") as out:
            out.write(json.dumps({"meta": meta}, ensure_ascii=False) + "\n")
            for n, cell in enumerate(todo, 1):
                measured_types = {}
                for probe_field, type_field in PROBE_FIELDS:
                    probe = cell.get(probe_field)
                    if probe is not None and probe not in types:
                        result, _ = engines.go("mssql", probe, None, args.db)
                        types[probe] = variant_type((result.get("rows") or [None])[0]) if result.get("ok") else None
                    measured_types[type_field] = types.get(probe) if probe is not None else None
                if measured_types["mssql_source_type"] is None and cell.get("type_probe") is None:
                    measured_types["mssql_source_type"] = cell["source_type"]
                if cell.get("source_key"):
                    measured_types["mssql_source_type"] = cell["source_key"]
                if measured_types["mssql_required_type"] is None and cell.get("required_type"):
                    measured_types["mssql_required_type"] = cell["required_type"]
                if cell["seq"]:
                    for engine in eng.ENGINES:
                        eng.reset_counters(engine, args.db, starts.get(engine, {}))
                if cell.get("kind") == "required_write":
                    row = _write_cell(cell, measured_types, args.db, contexts, write_contexts, tsql, eng, engines,
                                      matrix)
                else:
                    ref = _rows(engines.go("mssql", cell["tsql"], None, args.db)[0], matrix)
                    row = dict(cell, mssql=ref, targets={}, **measured_types)
                    for target in ENGINE_TARGETS:
                        tr = tsql.translate(cell["tsql"], contexts[target])
                        refusal = None if tr.ok else "%s %s" % (tr.refusal.id, tr.refusal.message[:160])
                        got = _rows(engines.go(target, tr.sql, None, args.db)[0], matrix) if tr.ok else {}
                        warnings = [w.id for w in tr.warnings] if tr.ok else []
                        status, detail = matrix.judge(ref, got, refusal, eng, engines, False, target,
                                                      warnings=warnings)
                        row["targets"][target] = {"status": status, "detail": detail,
                                                  "sql": tr.sql if tr.ok else None, "warnings": warnings,
                                                  "refuse": tr.refusal.id if not tr.ok else None,
                                                  "internal": bool(internal_refusal(tr)),
                                                  "rows": got.get("rows") if status == "KNOWN" else None}
                    if args.assign and cell["shape"] == "col" and cell["form"] == "cast" and \
                            cell.get("kind") == "cast":
                        row["assign"] = assign_cell(engines, matrix, eng, cell, ref, args.db)
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
                if n % 500 == 0:
                    print("measured %d of %d cells (%.0f s)" % (n, len(todo), time.time() - started), flush=True)
    finally:
        if writes:
            _write_table(eng, args.db, None)
    eng.close_all()
    print("measured %d cells in %.0f s: %s" % (len(todo), time.time() - started, args.out))
    return 0


def _write_table(eng, db, ddl):
    """Drop ``WRITE_TABLE`` on the three engines of the private database ``db`` (a table that an earlier run left
    too), then make it with ``ddl`` {engine: [statement]} (None: drop only). Outside a case transaction: committed."""
    for engine in eng.ENGINES:
        c = eng._conn(engine, eng.db_name(engine, db))
        cur = c.raw.cursor()
        try:
            try:
                cur.execute("DROP TABLE %s" % WRITE_TABLE)
            except Exception:
                if engine == "postgres":
                    c.raw.rollback()
            for statement in (ddl or {}).get(engine, ()):
                cur.execute(statement)
            if engine != "mssql":
                c.raw.commit()
        except Exception:
            c.dirty = True
            raise
        finally:
            cur.close()


def _write_cell(cell, measured_types, db, contexts, write_contexts, tsql, eng, engines, matrix):
    """The measured row of a write-set cell: its statement and its check query on SQL Server and, translated in write
    mode (the check query with the seed table, ``tsql_write_matrix.translate_check``), on each target, in one
    rolled-back transaction; the judge reads the rows of the check query (the Oracle DATE column of a datetime with
    the fixture-date class: a KNOWN of a lost fraction certifies nothing, ``certify_status``)."""
    ref = matrix._result(*engines.go("mssql", cell["tsql"], cell["check"], db))
    row = dict(cell, mssql=ref, targets={}, **measured_types)
    for target in ENGINE_TARGETS:
        tr = tsql.translate(cell["tsql"], write_contexts[target])
        refusal = None if tr.ok else "%s %s" % (tr.refusal.id, tr.refusal.message[:160])
        got = {}
        if tr.ok:
            chk = matrix.translate_check(tsql, cell["check"], contexts[target])
            got = {"ok": False, "error": "check refused: %s %s" % (chk.refusal.id, chk.refusal.message)} \
                if not chk.ok else matrix._result(*engines.go(target, tr.sql, chk.sql, db,
                                                              returning=getattr(tr, "returning", None)))
        warnings = [w.id for w in tr.warnings] if tr.ok else []
        status, detail = matrix.judge(ref, got, refusal, eng, engines, False, target, warnings=warnings,
                                      fixture_date=target == "oracle" and cell.get("column") in
                                      WRITE_ORACLE_DATE.values())
        row["targets"][target] = {"status": status, "detail": detail, "sql": tr.sql if tr.ok else None,
                                  "warnings": warnings, "refuse": tr.refusal.id if not tr.ok else None,
                                  "internal": bool(internal_refusal(tr)),
                                  "rows": got.get("rows") if status == "KNOWN" else None}
    return row


def _rows(result, matrix):
    """The result of a cell statement for the judge: the rows of the SELECT itself (the cell has no check query)."""
    return matrix._result(result, result if result["ok"] else None)


def assign_text(cell):
    """(statement, check) of the assignment of the value of a column-shape cell to a temporary table of its type."""
    key = cell["source"]
    return ("CREATE TABLE #rcm_assign (c %s NULL); INSERT INTO #rcm_assign (c) SELECT %s FROM w_edge AS e WHERE "
            "e.id = %d" % (cell["type"], _col(key), _row(key, cell["tag"])),
            "SELECT %s AS v FROM #rcm_assign" % ("CAST(c AS varchar(36))" if cell["type"] == "uniqueidentifier"
                                                 else "c"))


def assign_cell(engines, matrix, eng, cell, ref, db):
    """SAME when SQL Server's assignment of the value equals its CAST (equal rows, or two errors of one class), DIFF
    otherwise (SQL Server only)."""
    text, check = assign_text(cell)
    result, check_result = engines.go("mssql", text, check, db)
    got = matrix._result(result, check_result)
    if not ref["ok"] and not got["ok"]:
        common = set(engines.error_classes("mssql", ref["error"])) & set(engines.error_classes("mssql", got["error"]))
        number = re.compile(r"Msg (\d+)")
        same = number.search(ref["error"] or "") and number.search(got["error"] or "") and \
            number.search(ref["error"]).group(1) == number.search(got["error"]).group(1)
        return {"status": "SAME" if common or same else "DIFF", "detail": (got["error"] or "")[:160]}
    if ref["ok"] != got["ok"]:
        return {"status": "DIFF", "detail": (got.get("error") or ref.get("error") or "")[:160]}
    cmp = eng.compare(ref, got, False, strict=True)
    return {"status": "SAME" if cmp["equal"] else "DIFF", "detail": cmp["diff"]}


def load(path):
    with open(path, encoding="utf-8") as handle:
        lines = [json.loads(line) for line in handle if line.strip()]
    meta = lines[0].get("meta", {}) if lines and "meta" in lines[0] else {}
    return meta, {row["id"]: row for row in lines[1:] if "id" in row}


def worst(row):
    return max((row["targets"][t]["status"] for t in ENGINE_TARGETS), key=ORDER.index)


def report(args):
    meta, head = load(args.report)
    base = load(args.base)[1] if args.base else None
    lines = ["# Read-CAST matrix", "", "Code: %s (%s). Cells: %d. Worst status of the two targets per cell."
             % (meta.get("code"), (meta.get("git") or {}).get("head"), len(head)), ""]
    counts = collections.Counter(worst(r) for r in head.values())
    bcounts = collections.Counter(worst(r) for r in base.values()) if base else {}
    lines.append("| Status | Head |" + (" Base |" if base else ""))
    lines.append("|---|---|" + ("---|" if base else ""))
    for status in ORDER:
        lines.append("| %s | %d |%s" % (status, counts.get(status, 0), (" %d |" % bcounts.get(status, 0)) if base
                                         else ""))
    kinds = collections.Counter((r.get("kind") or "cast", worst(r)) for r in head.values())
    if len({k for k, _ in kinds}) > 1 or any(k != "cast" for k, _ in kinds):
        lines += ["", "| Set | " + " | ".join(ORDER) + " |", "|---|" + "---|" * len(ORDER)]
        for kind in sorted({k for k, _ in kinds}):
            lines.append("| %s | %s |" % (kind, " | ".join(str(kinds.get((kind, s), 0)) for s in ORDER)))
    internal = sorted(c for c, r in head.items() if any(r["targets"][t].get("internal") for t in ENGINE_TARGETS))
    lines += ["", "Internal refusals: %d %s" % (len(internal), ", ".join(internal[:20]))]
    assign = collections.Counter((r.get("assign") or {}).get("status") for r in head.values() if r.get("assign"))
    if assign:
        lines.append("Assignment column (SQL Server): %s" % ", ".join("%s %d" % kv for kv in sorted(assign.items())))
    lines += ["", "## Failing cells per shape and target type", ""]
    lines.append("| shape | " + " | ".join(TARGET_TYPES) + " |")
    lines.append("|---|" + "---|" * len(TARGET_TYPES))
    for shape in SHAPES:
        row = []
        for target_type in TARGET_TYPES:
            rows = [r for r in head.values() if r["shape"] == shape and r["type"] == target_type
                    and (r.get("kind") or "cast") == "cast"]
            bad = [r for r in rows if worst(r) in BAD]
            row.append(str(len(bad)) if rows else "-")
        lines.append("| %s | %s |" % (shape, " | ".join(row)))
    implicit = [r for r in head.values() if r.get("kind") == "implicit"]
    if implicit:
        lines += ["", "## Implicit cells per template (failing / all)", ""]
        per = collections.Counter((r["template"], worst(r) in BAD) for r in implicit)
        for name, _, _, _ in IMPLICIT_TEMPLATES:
            lines.append("- %s: %d / %d" % (name, per.get((name, True), 0), per.get((name, True), 0)
                                            + per.get((name, False), 0)))
    lines += ["", "## Failing cells", ""]
    for cell_id, row in sorted(head.items()):
        if worst(row) in BAD:
            details = "; ".join("%s %s: %s" % (t, row["targets"][t]["status"], row["targets"][t]["detail"])
                                for t in ENGINE_TARGETS if row["targets"][t]["status"] in BAD)
            lines.append("- %s (%s): %s" % (cell_id, row.get("mssql_source_type"), details[:300]))
    if base:
        lines += ["", "## Against the base", ""]
        moves = collections.Counter((worst(base[c]), worst(r)) for c, r in head.items() if c in base)
        for (a, b), n in sorted(moves.items(), key=lambda kv: (ORDER.index(kv[0][0]), ORDER.index(kv[0][1]))):
            lines.append("- %s -> %s: %d" % (a, b, n))
    text = "\n".join(lines) + "\n"
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(text)
    print(text[:6000])
    return 0


def held_out_gate(args):
    """``--held-out-gate FILE``: exit 1 when a held-out cell of the measurement is SILENT or ERR_CLASS on a target;
    LOUD and REFUSED cells are counted as friction."""
    meta, rows = load(args.held_out_gate)
    held = {cid: row for cid, row in rows.items() if is_held_out(cid, row)}
    counts = collections.Counter()
    failing = []
    for cell_id, row in sorted(held.items()):
        for target in ENGINE_TARGETS:
            status = row["targets"][target]["status"]
            counts[(target, status)] += 1
            if status in ("SILENT", "ERR_CLASS"):
                failing.append("%s@%s %s: %s" % (cell_id, target, status, (row["targets"][target].get("detail")
                                                                         or "")[:160]))
    print("held-out gate: %d held-out cells of %d (code %s)" % (len(held), len(rows), (meta.get("git") or {}).get(
        "head")))
    for target in ENGINE_TARGETS:
        print("  %-8s %s" % (target, ", ".join("%s %d" % (s, counts[(target, s)]) for s in ORDER)))
    for line in failing[:80]:
        print("FAIL  " + line)
    ok = bool(held) and not failing
    print("%s: %d held-out cell(s) SILENT or ERR_CLASS%s" % ("OK" if ok else "FAILED", len(failing),
                                                               "" if held else " (no held-out cell measured)"))
    return 0 if ok else 1


def _convert_module():
    sys.path.insert(0, str(TOOL_DIR))
    from tsql_translator import tsql_convert
    return tsql_convert


def _evidence(ids):
    ids = sorted(set(ids))
    out = ids[:EVIDENCE_LIMIT]
    if len(ids) > EVIDENCE_LIMIT:
        out.append("+%d more cells" % (len(ids) - EVIDENCE_LIMIT))
    return tuple(out)


FRACTION = re.compile(r"^(.*\d{2}:\d{2}:\d{2})(?:\.(\d+))?(.*)$")


def fraction_only(ref_rows, got_rows):
    """True when two row lists differ only in the fraction of a second of their time values, by at most 1 microsecond
    (PostgreSQL keeps 6 digits and rounds the 7th of SQL Server)."""
    if not ref_rows or not got_rows or len(ref_rows) != len(got_rows):
        return False
    for ref_row, got_row in zip(sorted(map(tuple, ref_rows), key=str), sorted(map(tuple, got_rows), key=str)):
        if len(ref_row) != len(got_row):
            return False
        for a, b in zip(ref_row, got_row):
            if a == b:
                continue
            found_a, found_b = FRACTION.match(str(a)), FRACTION.match(str(b))
            if not found_a or not found_b or (found_a.group(1), found_a.group(3)) != (found_b.group(1),
                                                                                    found_b.group(3)):
                return False
            fa, fb = (float("0." + (f.group(2) or "0")) for f in (found_a, found_b))
            if abs(fa - fb) > 1.0000001e-6:
                return False
    return True


def certify_status(row, engine):
    """The status of a cell and target for the allowlist: a KNOWN cell is KNOWN only when its difference is a
    fraction of at most 1 microsecond (``fraction_only``), else SILENT; MISSING when the row has no result on
    ``engine``."""
    target = (row.get("targets") or {}).get(engine) or {}
    status = target.get("status") or "MISSING"
    if status == "KNOWN" and not fraction_only((row.get("mssql") or {}).get("rows"), target.get("rows")):
        return "SILENT"
    return status


SQLSERVER_ERROR = re.compile(r"^\s*Msg (\d+)\b[^:]*:\s*(.*?)\s*$", re.S)


def refused_raise(cell, row, engine):
    """True when a required cell whose expected result is a raise (the facts model: "raise:<msg>") is REFUSED_OK on
    ``engine`` and the refusal carries the SQL Server message of the reference: its number ("Msg <n>") or its text
   . ``required_problem`` then checks that SQL
    Server raises the message of the model."""
    if not str(cell.get("required", {}).get("expect", "")).startswith("raise:"):
        return False
    target = (row.get("targets") or {}).get(engine) or {}
    ref = row.get("mssql") or {}
    if target.get("status") != "REFUSED_OK" or ref.get("ok") is not False:
        return False
    found = SQLSERVER_ERROR.match(ref.get("error") or "")
    detail = target.get("detail") or ""
    if not found or not detail:
        return False
    number, text = found.groups()
    return bool(re.search(r"\bMsg %s\b" % number, detail)) or (len(text) >= 12 and text in detail)


class JudgeGap(Exception):
    """An ERR_CLASS cell in the measurement: the judge cannot class the two errors, so no table is written."""

    def __init__(self, cells):
        self.cells = cells
        super().__init__("%d ERR_CLASS cell(s): a judge gap (check_tsql_engines.ERROR_CLASSES): %s"
                         % (len(cells), ", ".join(cells[:8])))


def row_shape_key(row, tc):
    """The shape key of a measured cell: its own, else the key of its matrix shape, else ``SHAPE_ANY``."""
    return row.get("shape_key") or SHAPE_KEYS.get(row.get("shape")) or tc.SHAPE_ANY


DTO_SCOPE = "dto_scope"
DTO_SCOPE_TEXT = ("a value that is not a literal to datetimeoffset (the targets would read it with their session format, "
                  "not with the SQL Server parse and its offset)")


def _dto_scope_pair(entry, tc):
    """True for an entry of a text family to datetimeoffset: the translator refuses such a value that is not a literal
   , so the table certifies the literal shape only (GT request to
    GM). The conversion owner looks the pair up before the D rule reads the cut, so the refused column and expression
    shapes carry the reason of the cut (``DTO_SCOPE_TEXT``, the refusal text of the translator; finish 1c)."""
    return tc.type_family(entry.source) in tc.TEXTS and tc.type_family(entry.target_type) == "datetimeoffset"


BOUNDS_SCOPE = "bounds_scope"
BOUNDS_NUMBERS = ("tinyint", "smallint", "int", "bigint", "bit", "decimal", "numeric", "money", "smallmoney", "float",
                  "real")
BOUNDS_TEXT = ("the bounds and the grid of the target type are not proven for this source (the design review of the "
               "bounds, step 1: a number to datetime or smalldatetime reads days past the range and off the 1/300 "
               "second grid, a float to money, smallmoney or decimal rounds the decimal text, not the binary64 value)")


REQUIRED_MARK = "required:"
REQUIRED_REFUSED = REQUIRED_MARK + "refused"
REQUIRED_LABEL = "required cells of the bounds design, step 4"
REQUIRED_REASON = "a required cell is missing or fails"
REQUIRED_TEXT = ("the bounds and the grid of the target type are not proven for this source: a required cell of the "
                 "key (a value just inside and just outside each bound, the neighbours of a grid midpoint, a carry, a "
                 "check-order case) is missing or fails (the bounds design, step 4)")


def _bounds_pair(source, target, tc):
    """True for a pair of step 1 of the bounds design (CAST(CAST(-1 AS bigint) AS smalldatetime) is 1899-12-31,
CAST(CAST(-53691 AS int) AS
    datetime) 1752-12-31, CAST(ABS(1E-8) AS datetime) off the 1/300 second grid, CAST(922337203685477.5807E0 AS money)
    past the money range, CAST(1.00105E0 AS smallmoney) 1.0011). With the required cells (``allowlist_entries`` with
    a required index, step 4) the CAST and TRY_CAST entries of these pairs are certified exactly when their required
    cells hold, and an entry of another syntax class of the pair (an edge context or "assign" of its own, which no
    required cell measures) is refused; without an index every entry of the pair is refused (step 1). Float to real
    too."""
    s, t = tc.type_family(source), tc.type_family(target)
    return s in BOUNDS_NUMBERS and t in ("datetime", "smalldatetime") \
        or s in ("float", "real") and t in ("money", "smallmoney", "decimal", "numeric") \
        or s == "float" and t == "real"


WRITE_TEXT = ("a value of this source written into a column of the target type is not proven: a required cell of the "
              "write set (each required value written by INSERT and by UPDATE) is missing or fails ("
              "finish)")
EDGE_TEXT = ("an implicit conversion of this source to the target type in this context is not proven: no required "
             "cell measures the context (the required cells measure CAST, TRY_CAST and the writes"
             "finish)")


def _bounds_cut(out, tc, summary, required=None, checker=None, base=None):
    """Step 1 of the bounds design: every entry of a ``_bounds_pair`` is refused, except, with a required index, its
    CAST and TRY_CAST read entries (the required rule decided them). With a ``RequiredCheck``, each bounds family pair
    of the base gets on each engine a refusal floor (mode ``ANY``, ``SHAPE_ANY``)
    of every syntax class but CAST and TRY_CAST, so that no context and no write falls back to the CAST entry; and
    the "assign" entries that the write set certifies (``_write_entries``)."""
    for key, entry in list(out.items()):
        if entry.recipe == tc.RECIPE_REFUSE or not _bounds_pair(entry.source, entry.target_type, tc):
            continue
        if required is not None and entry.syntax in REQUIRED_SYNTAXES and entry.mode in ("read", tc.ANY):
            continue
        out[key] = tc.Conversion(**dict(_fields(entry), recipe=tc.RECIPE_REFUSE, validation=BOUNDS_TEXT,
                                        failure="refuse", copies=0, evidence=(BOUNDS_SCOPE,)))
        summary["refuse (bounds and grid not proven: the bounds design, step 1)"] += 1
    if checker is None:
        return
    base = base or {}
    families = sorted({(tc.type_family(e.source), tc.type_family(e.target_type)) for e in base.values()
                       if e.syntax in REQUIRED_SYNTAXES and _bounds_pair(e.source, e.target_type, tc)})
    for source, target in families:
        for engine in ENGINE_TARGETS:
            for syntax in tc.SYNTAXES:
                key = (source, target, engine, tc.ANY, syntax)
                if syntax in REQUIRED_SYNTAXES or key in out and out[key].recipe == tc.RECIPE_REFUSE:
                    continue
                out[key] = _refuse_entry(tc, key, tc.SHAPE_ANY, (REQUIRED_REFUSED,),
                                         WRITE_TEXT if syntax == WRITE_SYNTAX else EDGE_TEXT)
                summary["refuse floor of a bounds pair (%s)" % ("the write set" if syntax == WRITE_SYNTAX
                                                                 else "a context without required cells")] += 1
            for entry in _write_entries(tc, checker, source, target, engine, base):
                out[entry.key] = entry
                summary["kept assign entry for one shape (write set complete)"] += 1
    _planned_write_cut(out, tc, summary, checker, base)


def _planned_write_cut(out, tc, summary, checker, base):
    """The "assign" entry of the base of a
    ``required_pair`` that is no ``_bounds_pair`` (a native or later write: decimal, bigint or money into real or
    float, an int into decimal, a number into bit) certified with no evidence. With a ``RequiredCheck`` each such entry
    is refused (``REQUIRED_REFUSED``, ``WRITE_TEXT``), also an entry with a ``param_domain``,
    and ``_write_entries`` adds an entry per shape with its recipe (the measured write) where the write keys of the
    shape are complete."""
    held = sorted({(e.source, e.target_type, e.engine) for e in base.values()
                   if e.syntax == WRITE_SYNTAX and e.recipe != tc.RECIPE_REFUSE
                   and required_pair(e.source, e.target_type, tc) and not _bounds_pair(e.source, e.target_type, tc)})
    for source, target, engine in held:
        for key, entry in list(out.items()):
            if (entry.source, entry.target_type, entry.engine, entry.syntax) == (source, target, engine, WRITE_SYNTAX) \
                    and entry.recipe != tc.RECIPE_REFUSE:
                out[key] = _refuse_entry(tc, key[:5], entry.shape, (REQUIRED_REFUSED,), WRITE_TEXT)
                summary["refuse assign entry of a planned pair (the write set certifies its shapes)"] += 1
        for entry in _write_entries(tc, checker, tc.type_family(source), tc.type_family(target), engine, base,
                                    measured=(tc.RECIPE_NATIVE, tc.RECIPE_LATER)):
            out[entry.key] = entry
            summary["kept assign entry of a planned pair for one shape (write set complete)"] += 1


def _write_entries(tc, checker, source, target, engine, base, measured=()):
    """[Conversion] of the "assign" entries (mode write, one per shape key) of the planned family pair ``source`` to
    ``target`` on ``engine`` that the write set certifies: the recipe of the entry that the measured translator used
    for the write (``tsql_convert.lookup`` "assign" in the base, the CAST entry when the base has no "assign" entry),
    with the class pairs whose write key of the shape is complete (``RequiredCheck.key_problems``) as its
    ``param_domain``. None for a recipe that writes no CAST (native, later: the write was not the measured CAST) or a
    refusal; ``measured`` names the native or later recipes that a write cell measured (``_planned_write_cut``: the
    write of a planned pair that is no bounds pair keeps the native assignment or the write rule of the base)."""
    held = tc.lookup(source, target, engine, "write", WRITE_SYNTAX, table=base)
    if held is None or held.recipe == tc.RECIPE_REFUSE or held.recipe in (tc.RECIPE_NATIVE, tc.RECIPE_LATER) \
            and held.recipe not in measured:
        return []
    by_shape = collections.defaultdict(list)
    for key in checker.index:
        if key[0] == source and key[2] == target and key[5] == WRITE_SYNTAX:
            by_shape[key[4]].append(key)
    out = []
    for shape, keys in sorted(by_shape.items()):
        complete, count = [], 0
        for key in keys:
            problems, cells = checker.key_problems(key, engine)
            if not problems:
                complete.append(key)
                count += cells
        if not complete:
            continue
        cells = [c for key in complete for c in checker.index[key]]
        pairs = {(tc.type_key(c["source_type"]), tc.type_key(c["type"])) for c in cells}
        out.append(tc.Conversion(**dict(_fields(held), source=source, target_type=target, mode="write",
                                        syntax=WRITE_SYNTAX, shape=shape,
                                        evidence=(_required_mark(True, count),) + _evidence(
                                            "%s@%s" % (c["id"], engine) for c in cells),
                                        param_domain=tc.param_domain_text(source, target, pairs))))
    return out


class RequiredCheck:
    """The required-cell rule of ``allowlist_entries`` (the bounds design, step 4): ``index`` {required key: [cell]}
    (``required_index``), ``rows`` the measured cells {id: row}. A key is complete on an engine when each of its
    required cells is in the measurement with the T-SQL of the generator, certifies on that engine
    (``certify_status``, or ``refused_raise``: a raise of the model refused with the SQL Server message), has the
    measured source type of its key and a SQL Server result that the facts model gives (``required_problem``)."""

    def __init__(self, index, rows, tc):
        self.index, self.rows, self.tc = index, rows, tc
        self.states = {}
        self.problems = []

    def applies(self, entry):
        return entry.syntax in REQUIRED_SYNTAXES and required_pair(entry.source, entry.target_type, self.tc)

    def key_problems(self, key, engine):
        """([problem cell ids], the number of required cells) of a required key on ``engine``."""
        if (key, engine) in self.states:
            return self.states[(key, engine)]
        cells = self.index.get(key) or []
        found = [] if cells else ["no required cell of %s" % "/".join(v or "-" for v in key)]
        for cell in cells:
            cid = "%s@%s" % (cell["id"], engine)
            row = self.rows.get(cell["id"])
            if row is None or row.get("tsql") != cell["tsql"]:
                problem = "missing"
            elif certify_status(row, engine) not in CERTIFYING and not refused_raise(cell, row, engine):
                problem = certify_status(row, engine)
            elif not row.get("mssql_source_type"):
                problem = "no measured source type"
            elif required_key(self.tc.type_key(row["mssql_source_type"]),
                              self.tc.type_key(cell["type"]), cell["shape_key"], cell["syntax"], self.tc) != key:
                problem = "source type %s" % row.get("mssql_source_type")
            else:
                problem = required_problem(cell, row)
                problem = problem and "model: " + problem
            if problem:
                found.append(cid)
                self.problems.append({"cell": cid, "problem": problem})
        self.states[(key, engine)] = (found, len(cells))
        return self.states[(key, engine)]

    def classes(self, items, shape, syntax):
        return frozenset(required_key(o["source"], o["target"], shape, syntax, self.tc)[:4] for o in items)

    def filter(self, entry, shape, passes):
        """(kept passes, problem ids, required cells of the kept keys): the passing cells of an entry and shape whose
        required key is complete on the engine of the entry."""
        kept, problems, counted = [], [], {}
        for o in passes:
            key = required_key(o["source"], o["target"], shape, entry.syntax, self.tc)
            found, count = self.key_problems(key, entry.engine)
            if found:
                problems.extend(p for p in found if p not in problems)
            else:
                kept.append(o)
                counted[key] = count
        return kept, problems, sum(counted.values())


def _possible_shapes(source, tc):
    """The shape keys that a value of the family ``source`` can have in a translation: a literal only for the
    families of the T-SQL literals (an exact source key certifies the shapes that its cells measured)."""
    if "(" in source:
        return set()
    return {"column", "expression"} | ({"literal"} if source in LITERAL_FAMILIES else set())


def _observations(rows, base, tc, summary):
    """[observation] of every measured cell and target: the statuses and the entries that the base gives them."""
    out = []
    for cell_id, row in rows.items():
        if row.get("kind") == "required_write":
            summary["write-set cells (read by the required rule of the assign entries only)"] += 1
            continue
        implicit = row.get("kind") == "implicit"
        source = row.get("mssql_source_type")
        source_key = tc.type_key(source) if source else None
        shape_key = row_shape_key(row, tc)
        if implicit:
            partner, required = row.get("mssql_partner_type"), row.get("mssql_required_type")
            partner_key = tc.type_key(partner) if partner else None
            target_key = tc.type_key(required) if required else None
            if source_key is None or target_key is None:
                summary["implicit cells without a measured type (not read)"] += 1
                continue
            if source_key != target_key:
                edge_source, edge_shape = source_key, shape_key
            elif partner_key is not None and partner_key != target_key:
                edge_source, edge_shape = partner_key, row.get("partner_shape_key") or tc.SHAPE_ANY
            else:
                edge_source, edge_shape = None, shape_key
            syntax = row["context"]
        else:
            target_key = tc.type_key(row["type"]) if row.get("type") else None
            if source_key is None or target_key is None:
                summary["cells without a measured source type (not read)"] += 1
                continue
            edge_source, edge_shape, syntax = source_key, shape_key, row["syntax"]
        for engine in ENGINE_TARGETS:
            found = None
            if base and edge_source is not None:
                found = tc.lookup(edge_source, target_key, engine, "read", syntax, table=base, shape=edge_shape)
            out.append({"cid": "%s@%s" % (cell_id, engine), "row": row, "engine": engine, "implicit": implicit,
                        "status": certify_status(row, engine), "source": edge_source, "target": target_key,
                        "syntax": syntax, "shape": row.get("shape"), "shape_key": edge_shape, "entry": found,
                        "sibling": (engine, row.get("source"), row.get("tag"), row.get("form"), row.get("type"),
                                    shape_key)})
    return out


def _context_defects(observations, refusing, details):
    """The observations of the context shapes whose failure is a context defect (an isolating cell of the same value,
    form, target type and shape key passes); they leave the evaluation of the conversion pairs."""
    passing = {o["sibling"] for o in observations if not o["implicit"] and o["shape"] in ISOLATING_SHAPES
               and o["status"] in CERTIFYING}
    kept = []
    for o in observations:
        if not o["implicit"] and o["shape"] in CONTEXT_SHAPES and o["status"] in refusing and o["sibling"] in passing:
            details["context_defects"].append({"cell": o["cid"], "status": o["status"],
                                               "context": CONTEXT_SHAPES[o["shape"]]})
            continue
        kept.append(o)
    return kept


def _refuse_entry(tc, key_fields, shape, evidence, validation=""):
    return tc.Conversion(*key_fields, recipe=tc.RECIPE_REFUSE, validation=validation, failure="refuse", copies=0,
                         evidence=evidence, shape=shape)


def allowlist_entries(measured, base, tc, loud=LOUD_DEFAULT, details=None, required=None):
    """(entries, summary) of a new conversion table: ``measured`` {id: cell row}, ``base`` {key: Conversion},
    ``tc`` the module tsql_convert, ``loud`` the LOUD rule (``LOUD_RULES``), ``details`` a dict that gets the lists
    of the context defects, the literal defects, the LOUD pairs, the implicit evidence and the required-cell
    problems, ``required`` the required index (``required_index``; ``allowlist`` always passes it: None keeps step 1
    of the bounds design, every entry of a ``_bounds_pair`` refused, and certifies the other pairs from the cells
    that pass). Raises ``JudgeGap`` for an ERR_CLASS cell. See the module text for the rules."""
    details = details if details is not None else {}
    for name in ("context_defects", "literal_defects", "loud_pairs", "implicit_defects", "required_problems",
                 "required_refusals"):
        details.setdefault(name, [])
    details.setdefault("implicit_evidence", {})
    refusing = LOUD_RULES[loud]
    summary = collections.Counter()
    rows = {}
    for cell_id, row in measured.items():
        if is_held_out(cell_id, row):
            summary["held-out cells (never read by --allowlist)"] += 1
            continue
        rows[cell_id] = row
    gaps = sorted("%s@%s" % (cell_id, engine) for cell_id, row in rows.items() for engine in ENGINE_TARGETS
                  if ((row.get("targets") or {}).get(engine) or {}).get("status") == "ERR_CLASS")
    if gaps:
        raise JudgeGap(gaps)
    observations = _context_defects(_observations(rows, base, tc, summary), refusing, details)
    summary["context defects (not a conversion failure)"] += len(details["context_defects"])
    checker = RequiredCheck(required, rows, tc) if required is not None else None
    out = dict(base)
    groups = collections.defaultdict(list)
    uncertified = collections.defaultdict(list)
    implicit = collections.defaultdict(list)
    for o in observations:
        if o["implicit"]:
            implicit[(o["entry"].key if o["entry"] is not None else None, o["syntax"], o["shape_key"])].append(o)
        elif o["entry"] is None:
            uncertified[(o["source"], o["target"], o["engine"], "read", o["syntax"])].append(o)
        else:
            groups[(o["entry"].key, o["shape_key"])].append(o)
    for pair, items in uncertified.items():
        if all(o["status"] in ("REFUSED_OK", "REFUSED") for o in items):
            if pair not in out:
                out[pair] = _refuse_entry(tc, pair, tc.SHAPE_ANY, _evidence(o["cid"] for o in items))
                summary["refuse (uncertified pair, all refused)"] += 1
        else:
            summary["uncertified pair that translated (not admitted)"] += 1
    shapes = collections.defaultdict(dict)
    for (entry_key, shape), items in groups.items():
        entry = base[entry_key]
        if entry.recipe == tc.RECIPE_REFUSE:
            summary["refuse entry of the base (kept)"] += 1
            continue
        by_pair = collections.defaultdict(list)
        for o in items:
            by_pair[(o["source"], o["target"])].append(o)
        refused_pairs = set()
        for (source, target), pair_items in by_pair.items():
            bad = [o for o in pair_items if o["status"] in refusing]
            if not bad:
                continue
            refused_pairs.add((source, target))
            key_fields = (source, target, entry.engine, entry.mode, entry.syntax)
            refusal = _refuse_entry(tc, key_fields, shape, _evidence(o["cid"] for o in bad))
            out[refusal.key] = refusal
            statuses = sorted({o["status"] for o in bad})
            summary["refuse pair (measured %s)" % "/".join(statuses)] += 1
            if statuses == ["LOUD"]:
                summary["pairs refused by the LOUD rule only"] += 1
                details["loud_pairs"].append(list(refusal.key))
            if shape == "literal":
                details["literal_defects"].append({"key": list(refusal.key), "cells": [o["cid"] for o in bad]})
        silent = [o for o in items if o["status"] == "SILENT"]
        passes = [o for o in items if o["status"] in CERTIFYING and (o["source"], o["target"]) not in refused_pairs]
        if silent:
            shapes[entry_key][shape] = ("refuse", _evidence(o["cid"] for o in silent), "a silent member")
        elif not passes:
            shapes[entry_key][shape] = ("refuse", _evidence(o["cid"] for o in items), "no PASS of the shape")
        elif checker is not None and checker.applies(entry):
            kept, problems, count = checker.filter(entry, shape, passes)
            if problems:
                details["required_refusals"].append({"entry": list(entry_key), "shape": shape,
                                                     "kept": len(kept), "problems": problems[:EVIDENCE_LIMIT],
                                                     "count": len(problems)})
            if kept:
                shapes[entry_key][shape] = ("keep", kept, count)
            else:
                shapes[entry_key][shape] = ("refuse", (REQUIRED_REFUSED,) + _evidence(problems), REQUIRED_REASON)
        else:
            shapes[entry_key][shape] = ("keep", passes, None)
    for entry_key, entry in base.items():
        if entry.syntax not in ("cast", "try_cast") or entry.mode not in ("read", tc.ANY) \
                or entry.recipe == tc.RECIPE_REFUSE:
            continue
        decided = dict(shapes.get(entry_key, {}))
        if not decided:
            out[entry_key] = tc.Conversion(**dict(_fields(entry), recipe=tc.RECIPE_REFUSE, failure="refuse",
                                                  copies=0, evidence=(UNMEASURED,)))
            summary["refuse (allowed read entry that no cell measured)"] += 1
            continue
        if _dto_scope_pair(entry, tc) and entry.shape != "literal":
            for shape in ("column", "expression"):
                decided[shape] = ("refuse", (DTO_SCOPE,), "a text that is not a literal to datetimeoffset")
        split = entry.shape == tc.SHAPE_ANY and tc.SHAPE_ANY not in decided
        if split:
            for shape in sorted(_possible_shapes(entry.source, tc) - set(decided)):
                decided[shape] = ("refuse", (UNMEASURED,), "no cell of the shape")
        refused = sorted((shape, value) for shape, value in decided.items() if value[0] == "refuse")
        kept_passes = [o for state, items, _ in decided.values() if state == "keep" for o in items]
        planned = checker is not None and checker.applies(entry)
        uniform = not planned or not split or len({checker.classes(items, shape, entry.syntax)
                                                   for shape, (state, items, _) in decided.items()
                                                   if state == "keep"}) <= 1
        if not refused and uniform:
            counts = [count for state, _, count in decided.values() if state == "keep"]
            out[entry_key] = _certified(tc, entry, entry.shape, kept_passes, mark=_required_mark(planned, sum(counts)
                                                                                                  if planned else 0))
            summary["kept with evidence%s" % (" (required cells complete)" if planned else "")] += 1
            continue
        if split:
            del out[entry_key]
            for shape, (state, items, reason) in sorted(decided.items()):
                if state == "keep":
                    kept = _certified(tc, entry, shape, items, None if planned else kept_passes,
                                      mark=_required_mark(planned, reason))
                    out[kept.key] = kept
                    summary["kept for one shape (shape entry)"] += 1
                else:
                    refusal = _refuse_entry(tc, (entry.source, entry.target_type, entry.engine, entry.mode,
                                                 entry.syntax), shape, items,
                                            DTO_SCOPE_TEXT if tuple(items) == (DTO_SCOPE,) else
                                            REQUIRED_TEXT if reason == REQUIRED_REASON else "")
                    out[refusal.key] = refusal
                    summary["refuse family for one shape (%s)" % reason] += 1
            continue
        _, (_, items, reason) = refused[0]
        out[entry_key] = tc.Conversion(**dict(_fields(entry), recipe=tc.RECIPE_REFUSE, failure="refuse", copies=0,
                                              evidence=items,
                                              validation=REQUIRED_TEXT if reason == REQUIRED_REASON
                                              else entry.validation))
        summary["refuse family (%s)" % reason] += 1
    _implicit_entries(implicit, base, tc, refusing, out, summary, details)
    for cell_id, row in rows.items():
        assign = row.get("assign") or {}
        if assign.get("status") != "DIFF" or not row.get("mssql_source_type"):
            continue
        source_key, target_key = tc.type_key(row["mssql_source_type"]), tc.type_key(row["type"])
        for engine in ENGINE_TARGETS:
            key = (source_key, target_key, engine, "write", "assign")
            held = tc.lookup(source_key, target_key, engine, "write", "assign", table=base) if base else None
            if held is not None and held.syntax == "assign" and held.recipe in (tc.RECIPE_NATIVE, tc.RECIPE_LATER):
                summary["assign DIFF of a native or later assign entry (the write matrix proves it)"] += 1
                continue
            previous = out.get(key)
            ids = list(previous.evidence) if previous is not None and previous.recipe == tc.RECIPE_REFUSE else []
            out[key] = tc.Conversion(*key, recipe=tc.RECIPE_REFUSE, failure="refuse", copies=0,
                                     evidence=_evidence(ids + ["%s@assign" % cell_id]))
        summary["refuse assign (SQL Server assignment differs from CAST)"] += 1
    _bounds_cut(out, tc, summary, required, checker, base)
    if checker is not None:
        details["required_problems"].extend(checker.problems)
        summary["required cells with a problem (missing, failing, other source type, model)"] += len(checker.problems)
    return list(out.values()), summary


def _required_mark(planned, count):
    """The first evidence item of an entry that the required cells certify: "required:<cells>"; None otherwise."""
    return "%s%d" % (REQUIRED_MARK, count) if planned else None


def required_mark(entry):
    """(state, count) of the required mark of a table entry (``Conversion``): ("certified", cells) for an entry that
    complete required cells certify, ("refused", None) for an entry that the required rule refused, (None, None)
    for an entry without the mark (a pair outside the rule, or a table written before step 4)."""
    first = entry.evidence[0] if entry is not None and entry.evidence else ""
    if not first.startswith(REQUIRED_MARK):
        return None, None
    if first == REQUIRED_REFUSED:
        return "refused", None
    rest = first[len(REQUIRED_MARK):]
    return ("certified", int(rest)) if rest.isdigit() else (None, None)


def _certified(tc, entry, shape, passes, class_passes=None, mark=None):
    """``entry`` for ``shape`` with the passing cells as evidence and the parameter classes of ``class_passes`` (the
    passing cells of every shape of the entry that is kept; ``passes`` when None) as its ``param_domain``: the class
    of a parameter does not depend on the shape of the value, the shape is certified by its own cells. ``mark`` (the
    required mark) goes before the evidence."""
    keys = {(o["source"], o["target"]) for o in (passes if class_passes is None else class_passes)}
    evidence = ((mark,) if mark else ()) + _evidence(o["cid"] for o in passes)
    return tc.Conversion(**dict(_fields(entry), shape=shape, evidence=evidence,
                                param_domain=tc.param_domain_text(entry.source, entry.target_type, keys)))


def _implicit_entries(groups, base, tc, refusing, out, summary, details):
    """The context entries of the implicit cells (see the module text)."""
    for (entry_key, context, shape), items in groups.items():
        evidence = details["implicit_evidence"].setdefault(context, {"pass": 0, "refusing": 0, "other": 0})
        for o in items:
            evidence["pass" if o["status"] in CERTIFYING else "refusing" if o["status"] in refusing else "other"] += 1
        bad = [o for o in items if o["status"] in refusing]
        if not bad:
            continue
        if entry_key is None:
            details["implicit_defects"].extend({"cell": o["cid"], "status": o["status"], "context": context,
                                                "source": o["source"], "target": o["target"]} for o in bad)
            summary["implicit failures with no conversion entry (context defects)"] += len(bad)
            continue
        entry = base[entry_key]
        if entry.recipe == tc.RECIPE_REFUSE:
            continue
        silent = [o for o in bad if o["status"] == "SILENT"]
        if silent:
            refusal = _refuse_entry(tc, (entry.source, entry.target_type, entry.engine, entry.mode, context), shape,
                                    _evidence(o["cid"] for o in silent))
            out[refusal.key] = refusal
            summary["refuse context family (implicit SILENT)"] += 1
        loud = collections.defaultdict(list)
        for o in bad:
            if o["status"] != "SILENT":
                loud[(o["source"], o["target"])].append(o["cid"])
        for (source, target), ids in loud.items():
            refusal = _refuse_entry(tc, (source, target, entry.engine, entry.mode, context), shape, _evidence(ids))
            if refusal.key in out:
                continue
            out[refusal.key] = refusal
            summary["refuse context pair (implicit LOUD)"] += 1
            details["loud_pairs"].append(list(refusal.key))


def _fields(conversion):
    return {name: getattr(conversion, name) for name in conversion.__dataclass_fields__}


def allowlist(args):
    tc = _convert_module()
    base_path = Path(args.allow_base) if args.allow_base else tc.ALLOW_PATH
    out_path = Path(args.allow_out) if args.allow_out else base_path
    base = tc.load_allow(base_path)
    digest = hashlib.sha256(base_path.read_bytes()).hexdigest()
    measured, labels = {}, []
    for path in [p for p in args.measured.split(",") if p]:
        meta, rows = load(path)
        if meta.get("allow_sha256") and meta["allow_sha256"] != digest:
            print("allowlist: %s was measured with the table %s, not with --allow-base %s (%s): measure with the base "
                  "installed, or name the table of the measurement" % (path, meta["allow_sha256"][:12], base_path,
                                                                        digest[:12]), file=sys.stderr)
            return 2
        measured.update(rows)
        labels.append("%s (code %s, %d cells)" % (Path(path).name, (meta.get("git") or {}).get("head"), len(rows)))
    details = {}
    try:
        entries, summary = allowlist_entries(measured, base, tc, loud=args.loud, details=details,
                                             required=required_index())
    except JudgeGap as gap:
        print("allowlist: STOPPED, no table written: %s" % gap, file=sys.stderr)
        for cell in gap.cells[:60]:
            print("  ERR_CLASS %s" % cell, file=sys.stderr)
        return 1
    label = "; ".join(labels) + "; LOUD rule %s; %s" % (args.loud, REQUIRED_LABEL)
    text = tc.allow_text(entries, "tools/tsql_read_cast_matrix.py --allowlist", label)
    out_path.write_text(text, encoding="utf-8")
    tc.load_allow(out_path)
    print("allowlist: %d entries (base %d) written to %s (LOUD rule: %s)" % (len(entries), len(base), out_path,
                                                                              args.loud))
    for name, n in sorted(summary.items()):
        print("  %-70s %d" % (name, n))
    for name in ("context_defects", "literal_defects", "implicit_defects", "required_refusals"):
        print("  %-70s %d" % (name.replace("_", " "), len(details[name])))
    if args.details:
        Path(args.details).write_text(json.dumps(details, indent=1, ensure_ascii=False, default=str) + "\n",
                                      encoding="utf-8")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--static", action="store_true")
    parser.add_argument("--measure", action="store_true")
    parser.add_argument("--set", choices=SETS, default="cast")
    parser.add_argument("--assign", action="store_true")
    parser.add_argument("--code")
    parser.add_argument("--db", default="tsqlt_rcm_dml")
    parser.add_argument("--only")
    parser.add_argument("--out")
    parser.add_argument("--env-dir", default=os.environ.get("TSQL_ENV_DIR"))
    parser.add_argument("--report")
    parser.add_argument("--base")
    parser.add_argument("--allowlist", action="store_true")
    parser.add_argument("--measured")
    parser.add_argument("--allow-base")
    parser.add_argument("--allow-out")
    parser.add_argument("--loud", choices=sorted(LOUD_RULES), default=LOUD_DEFAULT)
    parser.add_argument("--details")
    parser.add_argument("--held-out-gate")
    args = parser.parse_args(argv)
    only = args.only.split(",") if args.only else None
    if args.list:
        found = cell_set(args.set, only)
        print("\n".join(c["id"] for c in found))
        print("%d cells" % len(found), file=sys.stderr)
        return 0
    if args.static:
        return 1 if static_run([(c["id"], c["tsql"]) for c in cell_set(args.set, only)],
                               "write" if args.set == "required-write" else "read", args.code, args.out) else 0
    if args.measure:
        return measure(args)
    if args.report:
        return report(args)
    if args.held_out_gate:
        return held_out_gate(args)
    if args.allowlist:
        if not args.measured:
            parser.error("--allowlist needs --measured FILE")
        return allowlist(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
