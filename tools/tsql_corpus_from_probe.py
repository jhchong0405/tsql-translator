#!/usr/bin/env python3
"""Make the T-SQL corpus of the checks from the probe results.

usage: python tools/tsql_corpus_from_probe.py [--probe DIR] [--out DIR] [--catalog-dir DIR]

Reads the six probe reports (``<probe>/results/{select,funcs,dates,query,dml,schemas}.json``), the rule tables of
``<probe>/tsql-spec.md`` (the Cases column maps probe rule ids and case ids to the spec rule ids; the refusal table
maps refused cases to R ids), the probe fixture (``<probe>/harness/fixture.py``) and the probe set-up scripts, and
writes (all under ``--out``, default ``tests`` of this repository):

* ``tsql_corpus/<category>.json``: the cases in the format of spec 6.1. Every case has its category, the spec rule
  ids, the probe reference, the T-SQL, the mode, the expected SQL Server rows (the harness normalisation; at most
  100 rows kept), the expected refusal and warnings per target, the accepted engine difference (``known``) and the
  hand-written proof SQL of the probe. ``expect.<target>.sql`` (the golden translation) is null: the measurement
  fills it with ``check_tsql_engines.py --accept-golden`` for the cases whose engine run gives the expected rows.
  A new run of this tool keeps the accepted goldens of the cases whose id, T-SQL and mode did not change. NEEDS adds
  the rules that a case needs beyond the spec case lists; DESIGN_DIFFERENCES marks a difference that a spec rule
  makes on purpose; a dml check result of 12 rows without a count is marked truncated (the dml report keeps 12);
  the rows of a dates write case are its check rows. The finish cases of every case file ``tools/*_cases.json``
  (``case_files``: ``--finish-cases``, default ``tools/tsql_finish_cases.json``, then the others by name, for example
  the dates cases of ``tools/tsql_dates_cases.py`` and the funcs cases of ``tools/tsql_funcs_cases.py``) are added
  after the probe cases of their category: each one names its rules, its expectation per target (refuse, warnings,
  known, known_rows, known_error, skip) and its SQL Server reference (``mssql_result``, and ``mssql_check`` for the
  check query, written by ``check_tsql_engines.py --record-reference`` or the case tool from a run on SQL Server
  2022; a case without it has no expected rows yet). The cases that a case tool writes into the corpus itself
  (CORPUS_WRITERS: ``tools/tsql_class_cases.py``, ``tools/tsql_dml_cases.py``) are not in a case file: a new run keeps
  them from the corpus file it replaces, in their order, after the other cases of their category.
* ``tsql_corpus/schema_fixture.json``: per category the catalogue documents (``tsql_schema`` shape) of the probe
  fixture tables and the extra tables of that category, for Oracle and for the PostgreSQL shape. Every column carries its
  SQL Server type (``tsql_type``), because the expected rows come from SQL Server tables of those types; only the PostgreSQL
  twin of the dates extras (``PG_TWIN_TABLES``) is typed from its PostgreSQL type, as the server types PostgreSQL columns.
* ``tsql_corpus/schema_oracle_subset.json`` and ``schema_pg_subset.json``: the catalogue metadata (names, types,
  nullability, keys, synonyms, links, Odoo flags; no values, comments or samples: C11) of the objects that the
  schemas cases use, read from the catalogue files the schemas probe read (``--catalog-dir``, default the
  catalogue export of ``TSQL_CATALOG_DIR``, plus ``work-schemas/meta`` and ``work-schemas/pg_schema.sql``).
* ``tsql_fixture/fixture.py`` (a copy of the harness fixture), ``tsql_fixture/fixture_digest.json`` (the row counts
  and hashes of the shared ``probe_fixture``) and ``tsql_fixture/extras/<category>.<engine>.sql``: the statements
  of the probe set-up scripts, recorded by running each script against a recording stand-in of the harness
  (nothing connects to a database). A statement that held a password (the Oracle loopback link of the select probe)
  is written as the step ``-- @loopback_link <NAME>``; the engine helper makes that link with a new random password.

The probe fixture is synthetic: no real data reaches the corpus. Run it with the probe venv (sqlglot 30.23.0).
"""

import argparse
import collections
import contextlib
import io
import json
import os
import re
import runpy
import shutil
import sys
import types
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent.parent
# A rebuild of the corpus reads the probe results (TSQL_PROBE_DIR) and a catalogue export (TSQL_CATALOG_DIR); the
# checks read only the files of this repository.
PROBE = Path(os.environ.get("TSQL_PROBE_DIR") or TOOL_DIR / "probe")
CATALOG_DIR = Path(os.environ.get("TSQL_CATALOG_DIR") or PROBE / "catalog")
CATEGORIES = ("select", "funcs", "dates", "query", "dml", "schemas")
SOURCE_PREFIX = {"sel": "select", "fn": "funcs", "dt": "dates", "q": "query", "dml": "dml"}
TARGETS = ("oracle", "postgres")
KEEP_ROWS = 100
CATEGORY_DB = {"select": "probe_select", "funcs": "probe_funcs", "dates": "probe_dates", "query": "probe_query",
               "dml": "probe_dml"}
LINK_DBS = ("LEMIM2", "KAPUK2", "DEKOD2", "SENUN2", "GIGOS")
ORACLE_HOME = "FAPIR2"
SETUP_SCRIPTS = {
    "select": ["results/select_src/setup_extra.py"],
    "funcs": ["results/funcs_work/setup_fs.py", "results/funcs_work/setup_ff.py"],
    "dates": ["results/dates_src/setup_ev.py", "results/dates_src/setup_samples.py",
              "results/dates_src/setup_samples2.py"],
    "dml": ["results/dml_src/setup_extra.py"],
}
# query: the private objects of probe_query that cases read (build_md.py: view v_paid; the cost table is not part of
# the corpus). The probe report does not keep the view text; this definition is a choice of this tool (only the
# existence of the view is read, by m19_object_id_view).
# blank_vals: NULL, all-blank and other values of a varchar, a char and an nvarchar column, the
# same on the three engines (no '' value: Oracle cannot store it).
BLANK_ROWS = "(1, NULL, NULL, NULL)", "(2, '   ', '    ', N'   ')", "(3, 'x', 'x', N'x')", "(4, ' x', ' x', N' x')"
BLANK_INSERTS = ["INSERT INTO blank_vals (id, s, c, n) VALUES %s" % row for row in BLANK_ROWS]
# num_vals: an Oracle NUMBER and a PostgreSQL numeric column without precision (the catalogue types
# them as float, as it types real columns: tsql_schema.oracle_tsql_type and pg_tsql_type); SQL Server float with
# values that a float holds exactly, so that the SQL Server result is the result of the exact decimals of the targets.
NUM_ROWS = "(1, 12.5, 3)", "(2, 0.125, 7)", "(3, -2.75, 1)", "(4, NULL, NULL)", "(5, 1234.5625, 2)"
NUM_INSERTS = ["INSERT INTO num_vals (id, amt, qty) VALUES %s" % row for row in NUM_ROWS]
QUERY_EXTRAS = {
    "mssql": ["CREATE VIEW v_paid AS SELECT order_id, customer_id, total_amount FROM orders WHERE status = 'PAID'",
              "CREATE TABLE blank_vals (id int NOT NULL PRIMARY KEY, s varchar(10) NULL, c char(4) NULL, "
              "n nvarchar(10) NULL)"] + BLANK_INSERTS
    + ["CREATE TABLE num_vals (id int NOT NULL PRIMARY KEY, amt float NULL, qty float NULL)"] + NUM_INSERTS,
    "postgres": ["CREATE VIEW v_paid AS SELECT order_id, customer_id, total_amount FROM orders WHERE status = 'PAID'",
                 "CREATE TABLE blank_vals (id integer NOT NULL PRIMARY KEY, s varchar(10) NULL, c char(4) NULL, "
                 "n varchar(10) NULL)"] + [i.replace("N'", "'") for i in BLANK_INSERTS]
    + ["CREATE TABLE num_vals (id integer NOT NULL PRIMARY KEY, amt numeric NULL, qty numeric NULL)"] + NUM_INSERTS,
    "oracle": ["CREATE VIEW v_paid AS SELECT order_id, customer_id, total_amount FROM orders WHERE status = 'PAID'",
               "CREATE TABLE blank_vals (id NUMBER(10) NOT NULL PRIMARY KEY, s VARCHAR2(10 CHAR), c CHAR(4 CHAR), "
               "n NVARCHAR2(10))"] + BLANK_INSERTS
    + ["CREATE TABLE num_vals (id NUMBER(10) NOT NULL PRIMARY KEY, amt NUMBER, qty NUMBER)"] + NUM_INSERTS,
}
# dates: a PostgreSQL twin for the date rules. pg_stamps.write_date holds microseconds like an
# Odoo write_date: SQL Server datetime2(6), Oracle TIMESTAMP(6), PostgreSQL timestamp. Its PostgreSQL catalogue column has no
# tsql_type (PG_TWIN_TABLES), so tsql_schema types it as the server does for a PostgreSQL timestamp column (datetime), and
# the SQL Server rows give the value that the target stores.
_PG_STAMPS = [(1, "a", "2024-05-01 10:23:45.123456"), (2, "b", "2024-05-01 10:23:45.996666"),
              (3, "c", "2024-05-01 10:23:45.996667"), (4, "d", "2024-05-01 10:23:45.997"),
              (5, "e", "1999-12-31 23:59:59.999999"), (6, "f", "2024-05-01 10:23:45"), (7, "g", None),
              (8, "h", "2024-05-01 10:23:44.5"), (9, "i", "1999-06-30 08:00:00.5")]


def _pg_stamp_rows(literal):
    return ["INSERT INTO pg_stamps (id, s, write_date) VALUES (%d, '%s', %s)" % (i, s, literal(v) if v else "NULL")
            for i, s, v in _PG_STAMPS]


# dates: a second PostgreSQL twin. pg_moments.dtm is a PostgreSQL timestamp column (6 digits) and
# t3 a timestamp(3) column, both typed datetime as on PG. Its SQL Server twin is datetime, the declared type whose
# parse rules SQL Server applies to a text next to the column (SET DATEFORMAT dmy, ydm and dym read yyyy-n-n as year,
# day, month for datetime); every value is a whole second, so that SQL Server datetime, PostgreSQL timestamp and the
# Oracle DATE twin hold the same value.
_PG_MOMENTS = [(1, "a", "2024-03-02 10:00:00"), (2, "b", "2024-02-03 10:00:00"), (3, "c", "2024-02-29 13:45:10"),
               (4, "d", "2024-12-31 00:00:00"), (5, "e", "2024-01-12 08:30:00"), (6, "f", "2024-02-28 23:59:59"),
               (7, "g", None), (8, "h", "2024-03-02 00:00:00"), (9, "i", "2024-02-03 00:00:00")]


def _pg_moment_rows(literal):
    return ["INSERT INTO pg_moments (id, s, dtm, t3) VALUES (%d, '%s', %s, %s)"
            % (i, s, literal(v) if v else "NULL", literal(v) if v else "NULL") for i, s, v in _PG_MOMENTS]


DATES_EXTRAS = {
    "mssql": ["CREATE TABLE pg_stamps (id int PRIMARY KEY, s varchar(10) NULL, write_date datetime2(6) NULL)"]
    + _pg_stamp_rows(lambda v: "'%s'" % v)
    + ["CREATE TABLE pg_moments (id int PRIMARY KEY, s varchar(10) NULL, dtm datetime NULL, t3 datetime NULL)"]
    + _pg_moment_rows(lambda v: "'%s'" % v),
    "postgres": ["CREATE TABLE pg_stamps (id integer PRIMARY KEY, s varchar(10) NULL, write_date timestamp NULL)"]
    + _pg_stamp_rows(lambda v: "TIMESTAMP '%s'" % v)
    + ["CREATE TABLE pg_moments (id integer PRIMARY KEY, s varchar(10) NULL, dtm timestamp NULL, t3 timestamp(3) "
       "NULL)"] + _pg_moment_rows(lambda v: "TIMESTAMP '%s'" % v),
    "oracle": ["CREATE TABLE pg_stamps (id NUMBER(10) PRIMARY KEY, s VARCHAR2(10 CHAR) NULL, write_date TIMESTAMP(6) "
               "NULL)"] + _pg_stamp_rows(lambda v: "TIMESTAMP '%s'" % v)
    + ["CREATE TABLE pg_moments (id NUMBER(10) PRIMARY KEY, s VARCHAR2(10 CHAR) NULL, dtm DATE NULL, t3 DATE NULL)"]
    + _pg_moment_rows(lambda v: "TO_DATE('%s', 'YYYY-MM-DD HH24:MI:SS')" % v),
}
PG_TWIN_TABLES = frozenset({"pg_stamps", "pg_moments"})
# query: the order_notes block (The INFORMATION_SCHEMA constraint views, OBJECT_ID
# of a materialized view and a trigger), before v_paid
#, after the dml set-up scripts. The case tools wrote these blocks into the
# extras files; they are here so that a rebuild writes them again.
P4_QUERY_EXTRAS = {
    "mssql": [
        '-- order_notes: foreign keys, a UNIQUE and a CHECK constraint for the '
        'INFORMATION_SCHEMA\n-- constraint views; on Oracle the materialized view MV_NOTES and the '
        'trigger ORDER_NOTES share a table name (OBJECT_ID).\nCREATE TABLE order_notes (note_id int NOT '
        'NULL, order_id int NOT NULL, line_no int NULL, customer_id int NULL, note varchar(40) NULL, '
        'CONSTRAINT pk_order_notes PRIMARY KEY (note_id), CONSTRAINT uq_order_notes UNIQUE (order_id, '
        'note_id), CONSTRAINT fk_order_notes_line FOREIGN KEY (order_id, line_no) REFERENCES order_lines '
        '(order_id, line_no), CONSTRAINT fk_order_notes_customer FOREIGN KEY (customer_id) REFERENCES '
        "customers (customer_id) ON DELETE SET NULL, CONSTRAINT ck_order_notes_note CHECK (note <> 'x'))",
        'CREATE TABLE mv_notes (note_id int NOT NULL, note varchar(40) NULL)',
    ],
    "postgres": [
        '-- order_notes: foreign keys, a UNIQUE and a CHECK constraint for the '
        'INFORMATION_SCHEMA\n-- constraint views; on Oracle the materialized view MV_NOTES and the '
        'trigger ORDER_NOTES share a table name (OBJECT_ID).\nCREATE TABLE order_notes (note_id integer '
        'NOT NULL, order_id integer NOT NULL, line_no integer NULL, customer_id integer NULL, note '
        'varchar(40) NULL, CONSTRAINT pk_order_notes PRIMARY KEY (note_id), CONSTRAINT uq_order_notes '
        'UNIQUE (order_id, note_id), CONSTRAINT fk_order_notes_line FOREIGN KEY (order_id, line_no) '
        'REFERENCES order_lines (order_id, line_no), CONSTRAINT fk_order_notes_customer FOREIGN KEY '
        '(customer_id) REFERENCES customers (customer_id) ON DELETE SET NULL, CONSTRAINT '
        "ck_order_notes_note CHECK (note <> 'x'))",
        'CREATE TABLE mv_notes (note_id integer NOT NULL, note varchar(40) NULL)',
    ],
    "oracle": [
        '-- order_notes: foreign keys, a UNIQUE and a CHECK constraint for the '
        'INFORMATION_SCHEMA\n-- constraint views; on Oracle the materialized view MV_NOTES and the '
        'trigger ORDER_NOTES share a table name (OBJECT_ID).\nCREATE TABLE order_notes (note_id '
        'NUMBER(10) NOT NULL, order_id NUMBER(10) NOT NULL, line_no NUMBER(10) NULL, customer_id '
        'NUMBER(10) NULL, note VARCHAR2(40 CHAR) NULL, CONSTRAINT pk_order_notes PRIMARY KEY (note_id), '
        'CONSTRAINT uq_order_notes UNIQUE (order_id, note_id), CONSTRAINT fk_order_notes_line FOREIGN '
        'KEY (order_id, line_no) REFERENCES order_lines (order_id, line_no), CONSTRAINT '
        'fk_order_notes_customer FOREIGN KEY (customer_id) REFERENCES customers (customer_id) ON DELETE '
        "SET NULL, CONSTRAINT ck_order_notes_note CHECK (note <> 'x'))",
        'CREATE MATERIALIZED VIEW mv_notes AS SELECT note_id, note FROM order_notes',
        'CREATE TRIGGER order_notes BEFORE INSERT ON order_notes FOR EACH ROW BEGIN NULL; END;',
    ],
}
_W_MATRIX_COLUMNS = [  # name: (SQL Server, PostgreSQL, Oracle)
    ("t_vc5", "varchar(5)", "varchar(5)", "VARCHAR2(5 CHAR)"),
    ("t_vc40", "varchar(40)", "varchar(40)", "VARCHAR2(40 CHAR)"),
    ("t_nvc5", "nvarchar(5)", "varchar(5)", "VARCHAR2(5 CHAR)"),
    ("t_nvc40", "nvarchar(40)", "varchar(40)", "VARCHAR2(40 CHAR)"),
    ("t_ch10", "char(10)", "char(10)", "CHAR(10 CHAR)"), ("t_int", "int", "integer", "NUMBER(10)"),
    ("t_si", "smallint", "smallint", "NUMBER(5)"), ("t_ti", "tinyint", "smallint", "NUMBER(3)"),
    ("t_bi", "bigint", "bigint", "NUMBER(19)"), ("t_dec", "decimal(10,3)", "numeric(10,3)", "NUMBER(10,3)"),
    ("t_mon", "money", "numeric(19,4)", "NUMBER(19,4)"), ("t_flt", "float", "double precision", "BINARY_DOUBLE"),
    ("t_bit", "bit", "boolean", "NUMBER(1)"), ("t_date", "date", "date", "DATE"),
    ("t_dtm", "datetime", "timestamp(3)", "DATE"), ("t_dt2", "datetime2(6)", "timestamp(6)", "TIMESTAMP(6)"),
    ("t_uid", "uniqueidentifier", "uuid", "VARCHAR2(36)"),
    ("s_int", "int", "integer", "NUMBER(10)"), ("s_dec", "decimal(7,2)", "numeric(7,2)", "NUMBER(7,2)"),
    ("s_mon", "money", "numeric(19,4)", "NUMBER(19,4)"), ("s_flt", "float", "double precision", "BINARY_DOUBLE"),
    ("s_bit", "bit", "boolean", "NUMBER(1)"), ("s_date", "date", "date", "DATE"),
    ("s_dtm", "datetime", "timestamp(3)", "DATE"), ("s_dt2", "datetime2(6)", "timestamp(6)", "TIMESTAMP(6)"),
    ("s_uid", "uniqueidentifier", "uuid", "VARCHAR2(36)"), ("s_vc", "varchar(40)", "varchar(40)", "VARCHAR2(40 CHAR)"),
    ("s_si", "smallint", "smallint", "NUMBER(5)"), ("s_ti", "tinyint", "smallint", "NUMBER(3)"),
    ("s_bi", "bigint", "bigint", "NUMBER(19)"),
]
_W_MATRIX_ROW = {  # row 1: the source values (the Oracle datetime is DATE: the value has whole seconds)
    "mssql": ("1, 42, 12.50, 1234.5678, 1.5, 1, '2024-02-29', '2024-02-29 13:45:10', '2024-02-29 13:45:10.123456', "
              "'6F9619FF-8B86-D011-B42D-00C04FC964FF', '17', 256, 200, 3000000000"),
    "postgres": ("1, 42, 12.50, 1234.5678, 1.5, true, DATE '2024-02-29', TIMESTAMP '2024-02-29 13:45:10', "
                 "TIMESTAMP '2024-02-29 13:45:10.123456', '6f9619ff-8b86-d011-b42d-00c04fc964ff', '17', 256, 200, "
                 "3000000000"),
    "oracle": ("1, 42, 12.50, 1234.5678, 1.5, 1, DATE '2024-02-29', TIMESTAMP '2024-02-29 13:45:10', "
               "TIMESTAMP '2024-02-29 13:45:10.123456', '6F9619FF-8B86-D011-B42D-00C04FC964FF', '17', 256, 200, "
               "3000000000"),
}
_W_MATRIX_ROWS = ["INSERT INTO w_matrix (id, s_int, s_dec) VALUES (2, 9, 9.00)",
                  "INSERT INTO w_matrix (id, s_int, s_dec) VALUES (3, 10, 10.00)"]


def _w_matrix(engine):
    """The w_matrix block of the write matrix: a target column
    of each type (t_*) and a source column of each type (s_*, row 1; rows 2 and 3 for an order).:
    ``w_bag`` has the target columns and no key (a UNION, INTERSECT, EXCEPT or DISTINCT shows its row count there),
    ``w_key`` one int column (the * of a catalogue table)."""
    index = {"mssql": 1, "postgres": 2, "oracle": 3}[engine]
    key = {"mssql": "int", "postgres": "integer", "oracle": "NUMBER(10)"}[engine]
    columns = ", ".join("%s %s NULL" % (c[0], c[index]) for c in _W_MATRIX_COLUMNS)
    bag = ", ".join("%s %s NULL" % (c[0], c[index]) for c in _W_MATRIX_COLUMNS if c[0].startswith("t_"))
    sources = ", ".join(["id"] + [c[0] for c in _W_MATRIX_COLUMNS if c[0].startswith("s_")])
    return ["CREATE TABLE w_matrix (id %s NOT NULL PRIMARY KEY, %s)" % (key, columns),
            "INSERT INTO w_matrix (%s) VALUES (%s)" % (sources, _W_MATRIX_ROW[engine])] + _W_MATRIX_ROWS + [
        "CREATE TABLE w_bag (%s)" % bag, "CREATE TABLE w_key (id %s NOT NULL)" % key,
        "INSERT INTO w_key (id) VALUES (9)"]


W_EDGE_COLUMNS = [
    ("ti", "e_ti", "tinyint", "smallint", "NUMBER(3)", "num"),
    ("si", "e_si", "smallint", "smallint", "NUMBER(5)", "num"),
    ("int", "e_int", "int", "integer", "NUMBER(10)", "num"),
    ("bi", "e_bi", "bigint", "bigint", "NUMBER(19)", "num"),
    ("dec", "e_dec", "decimal(7,2)", "numeric(7,2)", "NUMBER(7,2)", "num"),
    ("d38", "e_d38", "decimal(38,4)", "numeric(38,4)", "NUMBER(38,4)", "num"),
    ("mon", "e_mon", "money", "numeric(19,4)", "NUMBER(19,4)", "num"),
    ("smon", "e_smon", "smallmoney", "numeric(10,4)", "NUMBER(10,4)", "num"),
    ("flt", "e_flt", "float", "double precision", "BINARY_DOUBLE", "double"),
    ("real", "e_real", "float(24)", "real", "BINARY_FLOAT", "single"),
    ("bit", "e_bit", "bit", "boolean", "NUMBER(1)", "bit"),
    ("date", "e_date", "date", "date", "DATE", "date"),
    ("dtm", "e_dtm", "datetime", "timestamp(3)", "DATE", "ts"),
    ("sdt", "e_sdt", "smalldatetime", "timestamp(0)", "DATE", "ts"),
    ("dt2", "e_dt2", "datetime2(6)", "timestamp(6)", "TIMESTAMP(6)", "ts"),
    ("uid", "e_uid", "uniqueidentifier", "uuid", "VARCHAR2(36)", "uid"),
    ("vc", "e_vc", "varchar(40)", "varchar(40)", "VARCHAR2(40 CHAR)", "text"),
    ("nvc", "e_nvc", "nvarchar(40)", "varchar(40)", "VARCHAR2(40 CHAR)", "text"),
    ("ch", "e_ch", "char(10)", "char(10)", "CHAR(10 CHAR)", "text"),
]
_EDGE_UID = "6F9619FF-8B86-D011-B42D-00C04FC964FF"
_EDGE_TEXTS = [
    ("v1", "17"), ("v2", "42"), ("zero", "0"), ("one", "1"), ("two", "2"), ("neg", "-1"), ("n255", "255"),
    ("n256", "256"), ("n300", "300"), ("n40000", "40000"), ("n3e9", "3000000000"), ("bi_over", "9223372036854775808"),
    ("smon_over", "300000"), ("mon_over", "950000000000000"), ("nan", "NaN"), ("inf", "Infinity"), ("ninf", "-inf"),
    ("exp", "1e5"), ("expp", "1E+05"), ("pad", " 12 "), ("comma", "1,000"), ("dollar", "$5"), ("dollar_dec", "$1.50"),
    ("hex", "0x10"), ("under", "1_000"), ("dec", "12.345"), ("r1005", "1.005"), ("half", "2.5"), ("neghalf", "-2.5"),
    ("plus", "+7"), ("lead0", "007"), ("dot", ".5"), ("tdot", "5."), ("blank", "   "), ("alpha", "abc"),
    ("true", "true"), ("uid", _EDGE_UID), ("uid_lower", _EDGE_UID.lower()), ("uid32", _EDGE_UID.replace("-", "")),
    ("uid_brace", "{%s}" % _EDGE_UID), ("uid_long", _EDGE_UID + "xyz"), ("uid_pad", " %s " % _EDGE_UID),
    ("date", "2024-02-29"), ("dtm", "2024-02-29 13:45:10.999"), ("dt7", "2024-02-29 13:45:10.1234567"),
    ("dmy", "29/02/2024"), ("ymd", "20240229"), ("time", "13:45:10"), ("dto", "2024-02-29 13:45:10 +08:00"),
]
W_EDGE_ROWS = [
    ("ti", "v1", "17"), ("ti", "v2", "200"), ("ti", "zero", "0"), ("ti", "max", "255"),
    ("si", "v1", "17"), ("si", "v2", "300"), ("si", "neg", "-1"), ("si", "n256", "256"), ("si", "max", "32767"),
    ("si", "min", "-32768"),
    ("int", "v1", "17"), ("int", "v2", "42"), ("int", "zero", "0"), ("int", "two", "2"), ("int", "neg", "-1"),
    ("int", "n256", "256"), ("int", "n40000", "40000"), ("int", "smon_over", "300000"), ("int", "max", "2147483647"),
    ("int", "min", "-2147483648"),
    ("bi", "v1", "17"), ("bi", "v2", "3000000000"), ("bi", "int_over", "2147483648"),
    ("bi", "mon_over", "950000000000000"), ("bi", "max", "9223372036854775807"), ("bi", "min", "-9223372036854775808"),
    ("dec", "v1", "12.50"), ("dec", "v2", "9.00"), ("dec", "half", "2.50"), ("dec", "neghalf", "-2.50"),
    ("dec", "frac", "0.05"), ("dec", "d255_5", "255.50"), ("dec", "max", "99999.99"), ("dec", "neg", "-1.00"),
    ("d38", "v1", "12.5000"), ("d38", "v2", "9.0000"), ("d38", "r1005", "1.0050"), ("d38", "r1004", "1.0049"),
    ("d38", "negr", "-1.0050"), ("d38", "mon_max", "922337203685477.5807"), ("d38", "mon_over", "922337203685477.5808"),
    ("d38", "big", "99999999999999999999.9999"),
    ("mon", "v1", "1234.5678"), ("mon", "v2", "9.0000"), ("mon", "half", "2.5000"), ("mon", "frac", "0.0050"),
    ("mon", "ti_over", "256.0000"), ("mon", "smon_max", "214748.3647"), ("mon", "smon_over", "214748.3648"),
    ("mon", "max", "922337203685477.5807"), ("mon", "min", "-922337203685477.5808"),
    ("smon", "v1", "1234.5678"), ("smon", "v2", "9.0000"), ("smon", "half", "2.5000"), ("smon", "frac", "0.0050"),
    ("smon", "max", "214748.3647"), ("smon", "min", "-214748.3648"),
    ("flt", "v1", "1.5"), ("flt", "v2", "0.1"), ("flt", "half", "2.5"), ("flt", "f10005", "1.0005"),
    ("flt", "f255_5", "255.5"), ("flt", "neg", "-1.5"), ("flt", "e15", "1E15"), ("flt", "big", "1E308"),
    ("flt", "tiny", "1E-300"),
    ("real", "v1", "1.5"), ("real", "v2", "0.1"), ("real", "half", "2.5"), ("real", "big", "3.4E38"),
    ("bit", "v1", "1"), ("bit", "v2", "0"),
    ("date", "v1", "2024-02-29"), ("date", "v2", "2024-02-01"), ("date", "min", "0001-01-01"),
    ("date", "max", "9999-12-31"), ("date", "d1752", "1752-12-31"), ("date", "d1900", "1900-01-01"),
    ("date", "d2079", "2079-06-07"),
    ("dtm", "v1", "2024-02-29 13:45:10"), ("dtm", "v2", "2024-02-01 04:05:06"), ("dtm", "min", "1753-01-01 00:00:00"),
    ("dtm", "max", "9999-12-31 23:59:59"), ("dtm", "s29", "2024-02-29 13:45:29"), ("dtm", "s30", "2024-02-29 13:45:30"),
    ("dtm", "sdt_max", "2079-06-06 23:59:29"), ("dtm", "sdt_over", "2079-06-06 23:59:30"),
    ("dtm", "sdt_under", "1899-12-31 23:59:59"),
    ("sdt", "v1", "2024-02-29 13:45:00"), ("sdt", "v2", "2024-02-01 04:05:00"), ("sdt", "min", "1900-01-01 00:00:00"),
    ("sdt", "max", "2079-06-06 23:59:00"),
    ("dt2", "v1", "2024-02-29 13:45:10.123456"), ("dt2", "v2", "2024-02-01 04:05:06.500000"),
    ("dt2", "s29", "2024-02-29 13:45:29.999999"), ("dt2", "min", "0001-01-01 00:00:00.000000"),
    ("dt2", "max", "9999-12-31 23:59:59.999999"), ("dt2", "d1752", "1752-12-31 23:59:59.999999"),
    ("dt2", "day_carry", "2024-02-29 23:59:59.999999"), ("dt2", "f9995", "2024-02-29 13:45:10.999500"),
    ("dt2", "f1235", "2024-02-29 13:45:10.123500"),
    ("uid", "v1", _EDGE_UID), ("uid", "v2", "0E984725-C51C-4BF4-9960-E1C80E27ABA0"),
] + [("vc", tag, text) for tag, text in _EDGE_TEXTS] + [
    ("nvc", "v1", "17"), ("nvc", "v2", "42"), ("nvc", "alpha", "abc"), ("nvc", "nan", "NaN"), ("nvc", "exp", "1e5"),
    ("nvc", "pad", " 12 "), ("nvc", "n256", "256"), ("nvc", "uid32", _EDGE_UID.replace("-", "")),
    ("nvc", "dmy", "29/02/2024"),
    ("ch", "v1", "17"), ("ch", "v2", "42"), ("ch", "alpha", "abc"), ("ch", "pad", " 12"), ("ch", "nan", "NaN"),
    ("ch", "n256", "256"), ("ch", "neg", "-1"), ("ch", "date", "2024-02-29"),
    ("si", "vol2", "42"), ("bi", "vol2", "42"),
]
W_EDGE_COLUMN = {row[0]: row for row in W_EDGE_COLUMNS}
W_EDGE_ID = {(key, tag): n for n, (key, tag, _) in enumerate(W_EDGE_ROWS, 1)}
_PG_NAMES = [(1, "ab", "Abc"), (2, "AB", "ABC"), (3, "ab ", "abc "), (4, "cd", "apple"), (5, "CD", "Banana"),
             (6, "ef", "cherry")]
PG_FIELDS = {(table, "name"): {"ttype": "char", "translate": True, "company_dependent": False}
             for table in ("w_pg", "w_rpbag")}


def edge_literal(key, value, engine):
    """The literal of the w_edge value ``value`` of the column ``key`` on ``engine``."""
    kind = W_EDGE_COLUMN[key][5]
    if kind == "num":
        return value
    if kind in ("double", "single"):
        if engine == "oracle":
            return "%s('%s')" % ("TO_BINARY_DOUBLE" if kind == "double" else "TO_BINARY_FLOAT", value)
        return value
    if kind == "bit":
        return ("true" if value == "1" else "false") if engine == "postgres" else value
    if kind in ("date", "ts"):
        if engine == "mssql":
            return "'%s'" % value
        return "%s '%s'" % ("DATE" if kind == "date" else "TIMESTAMP", value)
    if kind == "uid":
        return "'%s'" % (value.lower() if engine == "postgres" else value)
    return "'%s'" % value.replace("'", "''")


def _w_edge(engine):
    """The edge-value fixture of (``tools/tsql_read_cast_matrix.py`` and the edge sources of
    ``tools/tsql_write_matrix.py``). ``w_edge`` has one source column per T-SQL type (W_EDGE_COLUMNS: key, column,
    SQL Server, PostgreSQL and Oracle type, literal kind) and one row per edge value of a type (W_EDGE_ROWS: column
    key, tag, the SQL Server literal text of the value; ids from 1 in list order, W_EDGE_ID; the other columns of the
    row are NULL), so that a cell reads exactly one value and SQL Server stops at its error. The values are the range
    ends, the rounding edges and the text grammars (_EDGE_TEXTS: numbers, uniqueidentifiers and dates) of each type,
    the same value on the three engines (an Oracle datetime is DATE, so the datetime rows have whole seconds; no text
    is '', which Oracle stores as NULL; a SQL Server real is float(24), the type text that the catalogue keeps). The
    tags v1 and v2 are two ordinary values of every type: the shapes of the read-CAST matrix read v1, and a random
    choice between v1 and v2 is the volatile source. ``w_pg`` (and ``w_rpbag``, no key) has an Odoo translated name:
    jsonb on PostgreSQL (its catalogue field is PG_FIELDS), text on SQL Server and Oracle, with names that differ in
    case and trailing blanks only and names whose binary and case-insensitive orders differ."""
    index = {"mssql": 2, "postgres": 3, "oracle": 4}[engine]
    key = {"mssql": "int", "postgres": "integer", "oracle": "NUMBER(10)"}[engine]
    columns = ", ".join("%s %s NULL" % (c[1], c[index]) for c in W_EDGE_COLUMNS)
    out = ["CREATE TABLE w_edge (id %s NOT NULL PRIMARY KEY, %s)" % (key, columns)]
    for n, (column, _, value) in enumerate(W_EDGE_ROWS, 1):
        out.append("INSERT INTO w_edge (id, %s) VALUES (%d, %s)" % (W_EDGE_COLUMN[column][1], n,
                                                                  edge_literal(column, value, engine)))
    text = {"mssql": "varchar(10)", "postgres": "varchar(10)", "oracle": "VARCHAR2(10 CHAR)"}[engine]
    name = {"mssql": "nvarchar(40)", "postgres": "jsonb", "oracle": "VARCHAR2(40 CHAR)"}[engine]
    out.append("CREATE TABLE w_pg (id %s NOT NULL PRIMARY KEY, code %s NULL, name %s NULL)" % (key, text, name))
    for n, code, label in _PG_NAMES:
        value = "'{\"en_US\": \"%s\"}'" % label if engine == "postgres" else "'%s'" % label
        out.append("INSERT INTO w_pg (id, code, name) VALUES (%d, '%s', %s)" % (n, code, value))
    out.append("CREATE TABLE w_rpbag (code %s NULL, name %s NULL)" % (text, name))
    return out


P5_DML_EXTRAS = {
    "mssql": [
        'CREATE TABLE loc_part (id int NOT NULL PRIMARY KEY, grp int NOT NULL, qty int NULL)',
        'INSERT INTO loc_part VALUES (1,1,10),(2,1,20),(101,2,30),(102,2,40)',
    ] + _w_matrix("mssql") + _w_edge("mssql"),
    "postgres": [
        'CREATE TABLE loc_part (id integer NOT NULL PRIMARY KEY, grp integer NOT NULL, qty integer) '
        'PARTITION BY RANGE (id)',
        'CREATE TABLE loc_part_a PARTITION OF loc_part FOR VALUES FROM (MINVALUE) TO (100)',
        'CREATE TABLE loc_part_b PARTITION OF loc_part FOR VALUES FROM (100) TO (MAXVALUE)',
        'INSERT INTO loc_part VALUES (1,1,10),(2,1,20),(101,2,30),(102,2,40)',
    ] + _w_matrix("postgres") + _w_edge("postgres"),
    "oracle": [
        'CREATE TABLE loc_part (id NUMBER(10) NOT NULL PRIMARY KEY, grp NUMBER(10) NOT NULL, qty '
        'NUMBER(10))',
        'INSERT INTO loc_part (id, grp, qty) VALUES (1,1,10)',
        'INSERT INTO loc_part (id, grp, qty) VALUES (2,1,20)',
        'INSERT INTO loc_part (id, grp, qty) VALUES (101,2,30)',
        'INSERT INTO loc_part (id, grp, qty) VALUES (102,2,40)',
    ] + _w_matrix("oracle") + _w_edge("oracle"),
}
# Warnings that a rule always shows: rule id -> {target: [warning ids]}.
RULE_WARNINGS = {
    "B05": {"oracle": ["W04"], "postgres": ["W04"]}, "B06": {"oracle": ["W04"], "postgres": ["W04"]},
    "D01": {"oracle": ["W08"], "postgres": ["W08"]}, "O01": {"postgres": ["W13"]}, "O02": {"postgres": ["W12"]},
    "T04": {"oracle": ["W25"]}, "X23": {"oracle": ["W23"]}, "S14": {"oracle": ["W16", "W22"], "postgres": ["W22"]},
    "D22": {"postgres": ["W26"]},
}
# Warnings of a rule that shows them only for some inputs: W10 for D17 on a text column (the samples.s
# column of the dates cases; a D17 literal is parsed at translation time and has no W10).
CASE_WARNINGS = {"dates/" + name: {"oracle": ["W10"], "postgres": ["W10"]} for name in (
    "convert_column_style", "try_cast_date", "try_cast_datetime", "try_convert_date_style", "try_parse_culture",
    "try_convert_datetime_style", "cast_string_column_to_date", "parse_mode_date_none", "parse_mode_datetime_none",
    "parse_mode_datetime2_none", "parse_mode_date_101", "parse_mode_date_103", "parse_mode_date_111",
    "parse_mode_date_112", "parse_mode_datetime_101", "parse_mode_datetime_103", "parse_mode_datetime_112",
    "parse_mode_datetime_126", "parse_mode_datetime_127", "parse_mode_datetime2_104", "parse_mode_datetime2_120")}
KNOWN_WARNING = {"empty_vs_null": "W01", "pg_precision": "W09"}
# Probe reports that the spec overrides: case -> (expected refusal or None, reason).
OVERRIDES = {"dml/u18_declared_variable": (None, "Write accepts DECLARE/SET of constants (DML-16 verified)")}
# Per-target expectations that the spec sets and the probe reports do not give: case ->
# {target: {field: value}} applied last ("refuse", "warnings", "known", "known_error"), plus "rules" (spec ids added
# to the case).
EXPECT_OVERRIDES = {
    # C10 / R47: t_trunc has an identity column on Oracle (the fixture catalogue flags it, as a live refresh does).
    "dml/t01_truncate": {"oracle": {"refuse": "R47", "warnings": [], "known": None}, "rules": ["R47"]},
    # Spec 2.11 M06 / 3: Oracle runs the MERGE form; a non-unique source join stops with ORA-30926 (safe error, no
    # warning); R18 is the PostgreSQL refusal only (U07).
    # known_error: the class of the target error that the KNOWN accepts (check_tsql_engines.ERROR_CLASSES).
    "dml/u24_join_not_unique": {"oracle": {"refuse": None, "warnings": [], "known": "by_design",
                                           "known_error": "cardinality"}},
    # Spec 3 "warn and run": PostgreSQL checks a key row by row and raises (U08); the error is safe.
    "dml/u44_primary_key_shift": {"postgres": {"known": "by_design", "known_error": "unique"}},
    # Spec 3 "warn and run": Oracle stores '' as NULL (W01, U06).
    "dml/i15_empty_string": {"oracle": {"warnings": ["W01"], "known": "empty_vs_null"}},
    # Spec 3 "warn and run": the targets accept a key that differs only in case or trailing spaces (W15, U06).
    "dml/i20_pk_other_case": {"oracle": {"warnings": ["W15"], "known": "by_design"},
                              "postgres": {"warnings": ["W15"], "known": "by_design"}},
    "dml/i21_pk_trailing_space": {"oracle": {"warnings": ["W15"], "known": "by_design"},
                                  "postgres": {"warnings": ["W15"], "known": "by_design"}},
    # The fixture DATE column has no fraction (fixture_limit); an L01 form of the text with the fraction can raise
    # ORA-01830 there: the strict harness accepts only that declared error class.
    "query/bt11_datetime_997_eq": {"oracle": {"known_error": "conversion"}},
}
# Differences that a spec rule makes on purpose, with the warning that shows them: case -> {target: (known, warnings)}.
DESIGN_DIFFERENCES = {
    # N04: Oracle cannot store a double quote in a name; the alias "a\"b" becomes "a'b" with W20
    "select/alias_dq_inside": {"oracle": ("by_design", ["W20"])},
    # L01: a comparison keeps the value of the literal; SQL Server rounds
    # '.. 23:59:59.999' to the next day for a datetime column. W06 names the rounding that the target does not do.
    "query/bt03_datetime_999_rounds": {"oracle": ("by_design", ["W06"]), "postgres": ("by_design", ["W06"])},
}
# The accepted differences of the T1 scope, narrowed: the warning that must show and the
# rows that the target gives (pinned; measured on Oracle XE 18c: '' is stored and compared as NULL, and N04 writes
# the alias a"b as a'b). check_tsql_engines.py accepts a KNOWN case only with these rows and without a target error.
KNOWN_PINS = {
    "select/alias_dq_inside": {"oracle": {"warnings": ["W20"], "known_rows": [["2"]]}},
    "select/lit_nchar_empty": {"oracle": {"warnings": ["W01"], "known_rows": [[None]]}},
    "query/c16_isnull_empty": {"oracle": {"warnings": ["W01"], "known_rows": [["4", None], ["5", None]]}},
    "query/es01_eq_empty": {"oracle": {"warnings": ["W01"], "known_rows": []}},
    "query/es02_select_empty": {"oracle": {"warnings": ["W01"], "known_rows": [["1", None]]}},
    "query/c20_case_eq_empty": {"oracle": {"warnings": ["W01"],
                                           "known_rows": [["3", "text"], ["4", "null"], ["5", "null"]]}},
    "query/l18_like_empty_pattern": {"oracle": {"warnings": ["W01"], "known_rows": [["0"]]}},
}
# Rules that a case also needs beyond the case lists of the spec tables (the T1 finish engine run of 2026-11-08: the
# translation of these B, V, L cases fails on a target until the rule is built). Q01: a query block without FROM on
# Oracle; Q10: a recursive CTE; L01: a date text under SET DATEFORMAT dmy; X11: + with a text operand; X16: a bit
# value against a boolean column; X02: money and decimal division.
NEEDS = {
    "select/var_trunc_varchar": ["Q01"], "select/var_int_from_dec": ["Q01"], "select/var_dec_round": ["Q01"],
    "select/var_set_subquery": ["Q01"], "select/var_uninit": ["Q01"], "select/var_chain": ["Q01"],
    "select/var_select_no_row": ["Q01"], "select/var_select_multi": ["Q01"], "select/var_select_multi_rows": ["Q01"],
    "select/var_set_multi_rows": ["Q01"],
    "select/var_select_assign_expr": ["Q01", "X02"], "select/go_after_select_alias": ["Q01"],
    "select/opt_maxrecursion": ["Q01", "Q10"], "select/pre_dateformat": ["L01"],
    "dates/cmp_dmy_literal_dateformat": ["L01"], "dates/set_dateformat_cast": ["L01"],
    # the TRY_PARSE('abc' AS int) and CAST(' ' AS INT) parts of these dates cases are number rules
    "dates/parse_literals": ["X08"], "dates/cast_empty_string": ["X07"],
    "select/lit_nchar_trailing_concat": ["X11"], "select/lit_nchar_pg_bpchar": ["X11"],
    "select/var_in_select_list_scalar": ["X11"], "select/var_bit": ["X16"],
    # N02: a bare ORDER BY name binds to the select-list alias before a column of the same name
    "select/ord_alias_shadow": ["N02"], "query/x15_order_by_alias_same_as_col": ["N02"],
    # L05: CAST(0x.. AS INT) is the integer that SQL Server reads
    "select/lit_hex_to_int": ["L05"],
}
FINISH_CASES = TOOL_DIR / "tools" / "tsql_finish_cases.json"
# The case tools that write their cases into the corpus files themselves (no case file): category -> id prefixes. A
# new run of this tool keeps these cases from the corpus file that it replaces (they would be lost otherwise).
CORPUS_WRITERS = {
    "tools/tsql_class_cases.py": {"query": ("class_", "manual_"), "schemas": ("class_",)},
    "tools/tsql_dml_cases.py": {"dml": ("class_",)},
    "tools/tsql_write_matrix.py": {"dml": ("mx_",)},
}


# The case files that a case tool reads and writes into the finish case file (not loaded here: their cases come from
# that file): file name -> the tool. tools/tsql_matrix_cases.py copies the fuzzer cases into tsql_finish_cases.json.
CASE_INPUTS = {"tsql_v01_fuzz_cases.json": "tools/tsql_matrix_cases.py"}


def case_files(finish=FINISH_CASES):
    """The case files of the finish cases: ``finish`` first, then every other ``tools/*_cases.json`` by name, without
    the inputs of a case tool (CASE_INPUTS)."""
    finish = Path(finish)
    others = sorted(p for p in (TOOL_DIR / "tools").glob("*_cases.json")
                    if p.resolve() != finish.resolve() and p.name not in CASE_INPUTS)
    return [finish] + others


def kept_prefixes(category):
    """The id prefixes (without the category) of the cases that a case tool of CORPUS_WRITERS writes."""
    return tuple(prefix for writers in CORPUS_WRITERS.values() for prefix in writers.get(category, ()))


def kept_cases(path, category):
    """The cases of an existing corpus file that a case tool of CORPUS_WRITERS wrote, in their order."""
    prefixes = tuple("%s/%s" % (category, prefix) for prefix in kept_prefixes(category))
    if not prefixes or not path.exists():
        return []
    with open(path, encoding="utf-8") as handle:
        return [case for case in json.load(handle).get("cases") or () if case["id"].startswith(prefixes)]
# The dml report keeps the first 12 rows of each result and no row count (results/dml_src/merge.py slim()): a check
# result with 12 rows can be longer on SQL Server.
DML_REPORT_ROWS = 12

warnings_seen = []


def note(text):
    warnings_seen.append(text)


# -- spec tables -------------------------------------------------------------------------------------------------

def split_row(line):
    cells = re.split(r"(?<!\\)\|", line.strip())
    return [c.strip().replace("\\|", "|") for c in cells[1:-1]]


def spec_tables(spec_text):
    """(rule rows, refusal rows): [(id, cases cell)] of the rule tables of section 2 and the refusal table."""
    rules, refusals = [], []
    section = None
    for line in spec_text.splitlines():
        if line.startswith("### "):
            section = line[4:8].strip()
            continue
        if not line.startswith("| ") or line.startswith("| Id") or line.startswith("|---"):
            continue
        cells = split_row(line)
        if not cells or not re.fullmatch(r"[A-Z]\d{2}", cells[0]):
            continue
        if section == "2.12" and cells[0].startswith("R"):
            refusals.append((cells[0], cells[-1]))
        elif section in ("2.1", "2.2", "2.3", "2.4", "2.5", "2.6", "2.7", "2.8", "2.9", "2.10", "2.11"):
            rules.append((cells[0], cells[-1]))
    return rules, refusals


WORD = re.compile(r"sch\.[A-Z]\d+[a-z]?|[A-Z]+-\d+(?:/\d+)?|[A-Za-z][A-Za-z0-9_]*|[;():,]")
SKIP_WORDS = {"refuse", "limits", "no", "change", "cases", "warn", "not", "verified", "run", "Spatial", "in", "XE",
              "slim", "condition", "list", "notes", "on", "the", "note", "harness", "Oracle", "minmax_name", "and",
              "C4", "C10", "P3", "P6", "P15", "QUERY", "FUNCS", "DATES"}


def parse_cases_cell(cell):
    """(probe rule ids, [(category, case id)]) named in a Cases cell."""
    probe_rules, cases = [], []
    source = None
    for token in WORD.findall(cell):
        if re.fullmatch(r"[A-Z]+-\d+(?:/\d+)?", token):
            head, _, tail = token.partition("/")
            probe_rules.append(head)
            if tail:
                probe_rules.append(head.rsplit("-", 1)[0] + "-" + tail)
            continue
        if token.startswith("sch."):
            cases.append(("schemas", token[4:]))
            source = None
            continue
        if token == ";":
            source = None
            continue
        if token in SOURCE_PREFIX:
            source = SOURCE_PREFIX[token]
            continue
        if token in "():," or token in SKIP_WORDS:
            continue
        if source is not None and re.fullmatch(r"[a-z][a-z0-9_]*", token):
            cases.append((source, token))
    return probe_rules, cases


def resolve_case(category, short, ids):
    if short in ids:
        return short
    found = [i for i in ids if i.startswith(short + "_")]
    return found[0] if len(found) == 1 else None


# -- probe results -------------------------------------------------------------------------------------------------

def load_probe(probe):
    out = {}
    for category in CATEGORIES:
        with open(probe / "results" / ("%s.json" % category), encoding="utf-8") as handle:
            out[category] = json.load(handle)
    return out


def tag_cases(probe_data, spec_text):
    """{(category, id): {"rules": set, "refuse": {target: R id}}} from the spec tables."""
    rules, refusals = spec_tables(spec_text)
    ids = {c: {case["id"] for case in probe_data[c]["cases"]} for c in CATEGORIES}
    tags = collections.defaultdict(lambda: {"rules": set(), "refuse": {}})
    by_probe_rule = collections.defaultdict(set)
    for rule_id, cell in rules:
        probe_rules, cases = parse_cases_cell(cell)
        for probe_rule in probe_rules:
            by_probe_rule[probe_rule].add(rule_id)
        for category, short in cases:
            case_id = resolve_case(category, short, ids[category])
            if case_id is None:
                note("spec %s names %s %s: no such probe case" % (rule_id, category, short))
                continue
            tags[(category, case_id)]["rules"].add(rule_id)
    refuse_by_case = {}
    for rid, cell in refusals:
        _, cases = parse_cases_cell(cell)
        for category, short in cases:
            case_id = resolve_case(category, short, ids[category])
            if case_id is not None:
                refuse_by_case.setdefault((category, case_id), rid)
    return tags, by_probe_rule, refuse_by_case


REFUSE_WORDS = [
    (r"[Ff]our-part", "R11"), (r"current database|[Cc]ross-database|other database", "R12"),
    (r"several owners", "R13"), (r"empty binary|empty RAW", "R14"), (r"WITH TIES needs ORDER BY", "R15"),
    (r"TOP \(n\)|TOP in (UPDATE|DELETE|INSERT|MERGE)|(UPDATE|DELETE|INSERT|MERGE) TOP", "R16"),
    (r"[Tt]emporary tables|[Tt]able variables|#temp", "R05"), (r"undefined row", "R06"),
    (r"ANSI_NULLS OFF|CONCAT_NULL_YIELDS_NULL OFF", "R07"), (r"SET LANGUAGE", "R08"),
    (r"IDENTITY_INSERT|SET ROWCOUNT|XACT_ABORT|[Ss]ession settings", "R09"),
    (r"BEGIN TRAN|ROLLBACK|SAVE TRAN|COMMIT", "R10"), (r"OUTPUT", "R20"), (r"NEXT VALUE FOR .*OVER", "R21"),
    (r"SCOPE_IDENTITY|@@IDENTITY|IDENT_CURRENT", "R22"), (r"@@", "R23"),
    (r"STATISTICS|DBCC|BACKUP|KILL|IDENTITY\(", "R24"), (r"recursive", "R26"), (r"LIKE pattern|empty \[\]", "R27"),
    (r"PIVOT", "R28"), (r"APPLY", "R29"), (r"[Cc]ollation|COLLATE", "R30"), (r"FOR XML|FOR JSON", "R31"),
    (r"sys\.|catalog view", "R32"), (r"OBJECT_ID", "R33"), (r"CHECKSUM", "R34"), (r"RAND", "R35"),
    (r"FORMAT", "R36"), (r"PATINDEX", "R37"), (r"QUOTENAME", "R38"), (r"Hijri|130|131", "R39"),
    (r"PARSE", "R40"), (r"TIME arithmetic|TIME values|time arith", "R41"), (r"offset|SWITCHOFFSET", "R42"),
    (r"type clash|incompatible with int", "R43"), (r"LONG column", "R44"), (r"spatial|SDO_GEOMETRY", "R45"),
    (r"JSON data|jsonb", "R46"), (r"TRUNCATE", "R47"), (r"EXEC|sp_|dynamic SQL|procedure", "R04"),
    (r"WHILE|IF|control flow|[Cc]ontrol flow|cursor|TRY", "R03"), (r"one statement|[Bb]atches", "R01"),
]


def refusal_id(message):
    for pattern, rid in REFUSE_WORDS:
        if message and re.search(pattern, message):
            return rid
    return None


# -- expected rows -------------------------------------------------------------------------------------------------

def keep_goldens(path, doc):
    """Carry the accepted golden translations of an existing corpus file over to the new cases (same id and same
    T-SQL), so that a new run of this tool does not lose the work of ``check_tsql_engines.py --accept-golden``."""
    if not path.exists():
        return
    with open(path, encoding="utf-8") as handle:
        old = {case["id"]: case for case in json.load(handle).get("cases") or ()}
    for case in doc["cases"]:
        before = old.get(case["id"])
        if before is None or before.get("tsql") != case["tsql"] or before.get("mode") != case["mode"]:
            continue
        for target in TARGETS:
            golden = (before.get("expect") or {}).get(target, {}).get("sql")
            if golden is not None and case["expect"][target].get("refuse") is None:
                case["expect"][target]["sql"] = golden


def _rows(result):
    if not isinstance(result, dict):
        return None
    rows = result.get("rows")
    return rows[:KEEP_ROWS] if isinstance(rows, list) else None


def mssql_expect(category, case):
    result = case.get("mssql_result") or {}
    if isinstance(result, list):  # several result sets (GO batches): the last one, as the harness compares
        result = dict(result[-1] if result else {}, result_sets=len(result))
    if category == "dml":
        main = result.get("main") or {}
        check = result.get("check") or {}
        capped = check.get("row_count") is None and len(check.get("rows") or []) >= DML_REPORT_ROWS
        return {"columns": None, "rows": None, "row_count": None, "affected": main.get("affected"),
                "check_columns": check.get("columns"), "check_rows": _rows(check),
                "check_row_count": None if capped else check.get(
                    "row_count", len(check.get("rows") or []) if check else None),
                "error": main.get("error") or check.get("error"),
                "truncated": bool(check.get("rows_truncated")) or capped}
    out = {"columns": result.get("columns"), "rows": _rows(result),
           "row_count": result.get("row_count", len(result.get("rows") or [])),
           "affected": result.get("affected"), "check_columns": None, "check_rows": None, "check_row_count": None,
           "error": result.get("error"), "truncated": bool(result.get("rows_truncated"))
           or len(result.get("rows") or []) < (result.get("row_count") or 0)}
    check = case.get("mssql_check")
    if isinstance(check, dict):
        out["check_columns"] = check.get("columns")
        out["check_rows"] = _rows(check)
        out["check_row_count"] = check.get("row_count")
    elif case.get("check"):
        # the dates probe kept the rows of the check query of a write as the result of the case (insert_string_dates,
        # update_dateadd, date_type_in_insert_select): they are the check rows
        out["check_columns"], out["check_rows"], out["check_row_count"] = out["columns"], out["rows"], out["row_count"]
        out["columns"], out["rows"], out["row_count"] = None, None, None
    if out["rows"] is not None and len(out["rows"]) < len(result.get("rows") or []):
        out["truncated"] = True
    return out


def proof(case, target):
    for key in ("fixed_%s" % target,):
        value = case.get(key)
        if value:
            return value
    if case.get("target") == target and isinstance(case.get("prototype"), dict) and case.get("fixed_verified") \
            and not case.get("fixed_%s" % target):
        return None
    return None


def proof_check(case, target):
    for key in ("fixed_check_%s" % target, "fixed_%s_check" % target):
        if case.get(key):
            return case[key]
    return None


def known_for(category, case, target, limits):
    verdict = case.get("verdict_%s" % target)
    fixed_verified = case.get("fixed_verified_%s" % target)
    if isinstance(fixed_verified, str) and fixed_verified in ("by_design", "fixture_limit", "oracle_limit"):
        return fixed_verified
    for name in ("by_design", "fixture_limit", "oracle_limit"):
        if case["id"] in limits.get(name, ()) and (name != "oracle_limit" or target == "oracle"):
            if name == "fixture_limit" and target != "oracle" and case.get("verdict_postgres") == "ok":
                continue
            return name
    detail = case.get("fixed_verdict_detail_%s" % target) or case.get("verdict_detail_%s" % target)
    if target == "oracle" and detail in ("ok_empty_input", "ok_empty_null"):
        return "empty_vs_null"
    diff = " ".join(str(case.get(k) or "") for k in ("diff_%s" % target, "fixed_diff_%s" % target, "diff"))
    if target == "oracle" and "empty_vs_null" in diff and verdict != "ok":
        return "empty_vs_null"
    if category == "dates" and target == "postgres" and case["id"] in ("datediff_100ns", "datetime2_7_digits"):
        return "pg_precision"
    # select/lit_empty_string ('' IS NULL) is exact since Not a known difference
    if category == "select" and target == "oracle" and case["id"] == "lit_nchar_empty":
        return "empty_vs_null"
    return None


def _statements(sqlglot, tsql):
    """The statements of a T-SQL text (GO lines removed), or None when SQLGlot cannot parse it."""
    text = re.sub(r"(?im)^\s*GO\s*(--.*)?$", ";", tsql or "")
    try:
        return [s for s in sqlglot.parse(text, read="tsql") if s is not None]
    except Exception:  # noqa: BLE001
        return None


WRITE_WORDS = re.compile(r"(?is)^\s*(?:WITH\b.*?\)\s*)?(INSERT|UPDATE|DELETE|MERGE|TRUNCATE|CREATE|ALTER|DROP)\b")


def is_write(sqlglot, category, case):
    """Write when a statement of the case changes data or the schema (also SELECT .. INTO), or the case has a
    check query."""
    from sqlglot import exp
    if case.get("check"):
        return True
    statements = _statements(sqlglot, case.get("tsql"))
    if statements is None:
        return bool(WRITE_WORDS.match(re.sub(r"(?s)/\*.*?\*/|--[^\n]*", "", case.get("tsql") or "")))
    for statement in statements:
        if isinstance(statement, (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.TruncateTable, exp.Create,
                                  exp.Alter, exp.Drop)):
            return True
        if isinstance(statement, exp.Select) and statement.args.get("into") is not None:
            return True
        if isinstance(statement, exp.Command) and WRITE_WORDS.match(statement.sql(dialect="tsql")):
            return True
    return False


def main_statements(sqlglot, tsql):
    """How many statements remain after the batch reduction of spec 1.3 P4 (None: SQLGlot cannot parse it)."""
    from sqlglot import exp
    statements = _statements(sqlglot, tsql)
    if statements is None:
        return None
    count = 0
    for statement in statements:
        if isinstance(statement, (exp.Declare, exp.Set, exp.Use, exp.Transaction, exp.Commit, exp.Semicolon)):
            continue
        if isinstance(statement, exp.Select) and statement.expressions and all(
                isinstance(e, exp.EQ) and isinstance(e.this, exp.Parameter) for e in statement.expressions):
            continue
        count += 1
    return count


def order_info(sqlglot, tsql):
    from sqlglot import exp
    try:
        statements = [s for s in sqlglot.parse(tsql, read="tsql") if s is not None]
    except Exception:  # noqa: BLE001 - a case that SQLGlot cannot parse is compared unordered
        return False
    for statement in reversed(statements):
        if isinstance(statement, exp.Query):
            return statement.args.get("order") is not None
    return False


# -- cases ---------------------------------------------------------------------------------------------------------

def build_cases(probe_data, spec_text, sqlglot):
    tags, by_probe_rule, refuse_by_case = tag_cases(probe_data, spec_text)
    out = {}
    stats = collections.Counter()
    for category in CATEGORIES:
        data = probe_data[category]
        limits = (data.get("summary") or {}).get("limits") or {}
        cases = []
        for case in data["cases"]:
            key = (category, case["id"])
            tag = tags.get(key, {"rules": set(), "refuse": {}})
            rules = set(tag["rules"])
            probe_rule = case.get("rule_id") or case.get("rule")
            if not rules and probe_rule and probe_rule not in ("none", "None"):
                for part in str(probe_rule).split(","):
                    rules |= by_probe_rule.get(part.strip(), set())
            rules |= set(NEEDS.get("%s/%s" % key, ()))
            targets = [case["target"]] if category == "schemas" and case.get("target") in TARGETS else list(TARGETS)
            write = is_write(sqlglot, category, case)
            several = (main_statements(sqlglot, case.get("tsql")) or 0) > 1
            expect = {"mssql": mssql_expect(category, case)}
            for target in TARGETS:
                entry = {"sql": None, "refuse": None, "warnings": [], "known": None}
                if target not in targets:
                    entry["skip"] = "the probe ran this case on %s only" % targets[0]
                    expect[target] = entry
                    continue
                verdict = case.get("verdict_%s" % target)
                override = OVERRIDES.get("%s/%s" % key)
                if override is not None:
                    verdict = "refuse" if override[0] else "ok"
                    case = dict(case, **{"refuse_%s" % target: override[0] or ""})
                if several and verdict != "refuse":
                    verdict = "refuse"
                    case = dict(case, **{"refuse_%s" % target: "one statement per run"})
                limit = next((name for name in ("oracle_limit", "fixture_limit", "by_design")
                              if case["id"] in limits.get(name, ())), None)
                if verdict == "refuse" and limit is not None:
                    verdict = "limit"
                if verdict == "refuse":
                    message = case.get("refuse_%s" % target) or case.get("refuse_message") or ""
                    rid = refuse_by_case.get(key) or refusal_id(message)
                    if several and key not in refuse_by_case and rid not in ("R03", "R04", "R05", "R10", "R22",
                                                                            "R23", "R09"):
                        rid = "R01"
                    if rid is None:
                        note("%s/%s %s: refuse without an id (%s)" % (category, case["id"], target, message[:80]))
                        rid = "R25"
                    entry["refuse"] = rid
                    rules.add(rid)
                else:
                    entry["known"] = known_for(category, case, target, limits)
                    warnings = []
                    design = DESIGN_DIFFERENCES.get("%s/%s" % key, {}).get(target)
                    if design is not None:
                        entry["known"] = design[0]
                        warnings += design[1]
                    for rule in sorted(rules):
                        warnings += RULE_WARNINGS.get(rule, {}).get(target, [])
                    warnings += CASE_WARNINGS.get("%s/%s" % (category, case["id"]), {}).get(target, [])
                    if entry["known"] in KNOWN_WARNING and (target == "oracle" or entry["known"] == "pg_precision"):
                        warnings.append(KNOWN_WARNING[entry["known"]])
                    if write and target == "oracle" and re.match(r"(?is)\s*(TRUNCATE|CREATE|ALTER|DROP|SELECT\b.*\bINTO\b)",
                                                                   case.get("tsql") or ""):
                        warnings.append("W14")
                    pin = KNOWN_PINS.get("%s/%s" % key, {}).get(target)
                    if pin is not None and entry["known"]:
                        warnings += pin["warnings"]
                        entry["known_rows"] = pin["known_rows"]
                    entry["warnings"] = sorted(set(warnings))
                expect[target] = entry
            extra = EXPECT_OVERRIDES.get("%s/%s" % key, {})
            for target in TARGETS:
                if target in extra and not expect[target].get("skip"):
                    expect[target].update(extra[target])
            rules |= set(extra.get("rules", ()))
            check = case.get("check")
            db = {"mssql": CATEGORY_DB.get(category, "probe_schemas"), "oracle": CATEGORY_DB.get(
                category, "probe_schemas").upper(), "postgres": CATEGORY_DB.get(category, "probe_pg")}
            if category == "query" and not case.get("db"):
                db = {"mssql": "probe_fixture", "oracle": "PROBE_FIXTURE", "postgres": "probe_fixture"}
            schema = "fixture"
            if category == "schemas":
                schema = "oracle_subset" if targets == ["oracle"] else "pg_subset"
            item = {
                "id": "%s/%s" % (category, case["id"]),
                "category": category,
                "rules": sorted(rules),
                "probe": {"file": "%s.json" % category, "id": case["id"], "rule": probe_rule},
                "tsql": case.get("tsql"),
                "mode": "write" if write else "read",
                "options": {},
                "schema": schema,
                "db": db,
                "check": check,
                "ordered": order_info(sqlglot, check if (write and check) else case.get("tsql") or ""),
                "expect": expect,
                "proof": {t: proof(case, t) for t in TARGETS},
                "proof_check": {t: proof_check(case, t) for t in TARGETS},
            }
            if case.get("note"):
                item["note"] = case["note"]
            cases.append(item)
            stats[category] += 1
        fixture = ["base"] + (["%s_extra" % category] if category in SETUP_SCRIPTS or category == "query" else [])
        if category == "schemas":
            fixture = ["schemas_subset"]
        out[category] = {"format": 1, "category": category, "fixture": fixture,
                         "source": "%s/results/%s.json (generated %s)" % (PROBE, category, data.get("generated")),
                         "cases": cases}
    return out, stats


# A skip that waits for a rule of another rule group of the T-SQL batch names its owner ("T02 (P4): ..",
# "X05 (P2): ..", "T01/T02 ..", "P2: ..", "P3: ..", "needs S16: .."). When the translator
# registers that rule, the owner is
# merged and the skip is dropped, so the case runs. Any other skip stays.
# A skip of a finish case can name the owner of the missing part: rule ids with their rule group ("X03 (P2)",
# "X03/X20 (rule group P2)") or the rule group alone ("P2: .."). The rule groups P2 to P5 are the groups of the X, D,
# T and M rules; GROUP_RULE gives the rule whose registration completes each group. A skip whose rules are all
# registered is dropped (``owner_merged``).
OWNED_SKIP = re.compile(r"^(?:needs )?(?:(?P<rules>[A-Z]\d\d(?:/[A-Z]\d\d)*) \((?:rule group )?P[2-5]\)|"
                        r"(?P<group>P[2-5]):)")
GROUP_RULE = {"P2": "X03", "P3": "D05", "P4": "T02", "P5": "M08"}


def registered_rules():
    """The rule ids that the translator of this repository registers (empty when it cannot be imported)."""
    sys.path.insert(0, str(TOOL_DIR))
    try:
        from tsql_translator import tsql
    except Exception:  # noqa: BLE001 - no translator: no skip is dropped
        return frozenset()
    finally:
        sys.path.remove(str(TOOL_DIR))
    lists = [getattr(tsql, name) for name in dir(tsql) if name.startswith("P") and name.endswith("_RULES")]
    return frozenset(getattr(rule, "id", None) for rules in lists for rule in rules)


def owner_merged(reason, registered):
    """True when ``reason`` is a skip of an owner (OWNED_SKIP) whose rules are all registered."""
    found = OWNED_SKIP.match(reason or "")
    if found is None:
        return False
    rules = found.group("rules").split("/") if found.group("rules") else [GROUP_RULE[found.group("group")]]
    return all(rule in registered for rule in rules)


def finish_items(category, records, sqlglot, source=None):
    """Corpus cases of the finish cases of one category (the format of build_cases). A record names its rules
    (``rules``), its expectation per target (``expect``: refuse, warnings, known, known_rows, known_error; ``skip`` for
    a target that the case does not prove) and its SQL Server reference in the probe format (``mssql_result``, and
    ``mssql_check`` for the check query; a ``mssql_result`` with ``check_columns``, ``check_rows`` and
    ``check_row_count``, as ``tools/tsql_funcs_cases.py`` records it, holds the check result itself). ``mssql_clock``
    (a clock case: the date of SQL Server when the reference was recorded) becomes ``expect.mssql.clock_date``, which
    the engine harness replaces by the date of the run. ``mssql_skip`` (the reason) keeps a
    case off the shared SQL
    Server connection (a SET option would stay on it); such a case expects a refusal on both targets. ``source`` is
    the name of the case file (default ``tools/tsql_finish_cases.json``). A skip of an owner that is merged
    (``owner_merged``) is dropped."""
    out = []
    registered = registered_rules()
    for record in records:
        if record["category"] != category:
            continue
        result, check = record.get("mssql_result"), record.get("mssql_check")
        if isinstance(result, dict) and check is None and "check_rows" in result:
            check = {"columns": result.get("check_columns"), "rows": result.get("check_rows"),
                     "row_count": result.get("check_row_count")}
            result = {k: v for k, v in result.items() if not k.startswith("check_")}
        case = {"id": record["id"], "tsql": record["tsql"], "check": record.get("check"),
                "mssql_result": result, "mssql_check": check}
        write = record["mode"] == "write" if record.get("mode") else is_write(sqlglot, category, case)
        expect = {"mssql": mssql_expect(category, case)}
        if record.get("mssql_skip"):
            expect["mssql"]["skip"] = record["mssql_skip"]
        if record.get("mssql_clock"):
            expect["mssql"]["clock_date"] = record["mssql_clock"]
        for target in TARGETS:
            given = (record.get("expect") or {}).get(target) or {}
            entry = {"sql": None, "refuse": given.get("refuse"), "warnings": sorted(set(given.get("warnings") or ())),
                     "known": given.get("known")}
            if given.get("skip") and not owner_merged(given["skip"], registered):
                entry["skip"] = given["skip"]
            for key in ("known_rows", "known_error"):  # the pinned rows / the declared error class of a KNOWN
                if given.get(key) is not None:
                    entry[key] = given[key]
            expect[target] = entry
        schema = record.get("schema") or ("fixture" if category != "schemas" else "oracle_subset")
        if category == "schemas":
            db = {"mssql": "probe_schemas", "oracle": "PROBE_SCHEMAS", "postgres": "probe_pg"}
        else:
            db = {"mssql": CATEGORY_DB[category], "oracle": CATEGORY_DB[category].upper(),
                  "postgres": CATEGORY_DB[category]}
        rules = set(record.get("rules") or ())
        rules |= {e["refuse"] for e in expect.values() if isinstance(e, dict) and e.get("refuse")}
        item = {
            "id": "%s/%s" % (category, record["id"]),
            "category": category,
            "rules": sorted(rules),
            "probe": {"file": source or FINISH_CASES.name, "id": record["id"], "rule": None},
            "tsql": record["tsql"],
            "mode": "write" if write else "read",
            "options": record.get("options") or {},
            "schema": schema,
            "db": db,
            "check": record.get("check"),
            "ordered": order_info(sqlglot, record["check"] if (write and record.get("check")) else record["tsql"]),
            "expect": expect,
            "proof": {t: None for t in TARGETS},
            "proof_check": {t: None for t in TARGETS},
            "note": record["why"],
        }
        out.append(item)
    return out


# -- set-up scripts (recorded) -------------------------------------------------------------------------------------

class _Recorder:
    def __init__(self):
        self.statements = collections.defaultdict(list)


class _FakeCursor:
    def __init__(self, recorder, engine, admin=False):
        self.recorder, self.engine, self.admin = recorder, engine, admin

    def execute(self, sql, *args, **kwargs):
        text = sql.strip()
        upper = text.upper()
        if upper.startswith("SELECT"):
            return None
        if "IDENTIFIED BY" in upper:
            found = re.search(r"(?i)CREATE DATABASE LINK\s+(\w+)", text)
            if found:
                self.recorder.statements[self.engine].append("-- @loopback_link %s" % found.group(1).upper())
            return None
        if upper.startswith("GRANT CREATE DATABASE LINK"):
            return None
        self.recorder.statements[self.engine].append(text)
        return None

    def setinputsizes(self, *args, **kwargs):
        return None

    def fetchone(self):
        return (0,)

    def fetchall(self):
        return []

    def close(self):
        return None


class _FakeRaw:
    def __init__(self, recorder, engine, admin=False):
        self.recorder, self.engine, self.admin = recorder, engine, admin

    def cursor(self):
        return _FakeCursor(self.recorder, self.engine, self.admin)

    def commit(self):
        return None

    def rollback(self):
        return None

    def close(self):
        return None


def record_setup(paths):
    """{engine: [statements]} of probe set-up scripts, run against a recording stand-in of the harness."""
    recorder = _Recorder()

    class FakeConn:
        def __init__(self, engine, db):
            self.engine, self.db = engine, db
            self.raw = None

        def open(self):
            self.raw = _FakeRaw(recorder, self.engine)
            return self

        def close(self):
            return None

    fake = types.ModuleType("harness")
    fake._Conn = FakeConn
    fake.db_name = lambda engine, db: db.upper() if engine == "oracle" else db.lower()
    fake._admin_conn = lambda engine: _FakeRaw(recorder, engine, admin=True)
    fake.run = lambda *a, **k: {"ok": True, "rows": [], "error": None}
    fake.config = lambda: {}
    saved = sys.modules.get("harness")
    saved_argv = list(sys.argv)
    sys.modules["harness"] = fake
    try:
        for path in paths:
            sys.argv = [str(path)]
            with contextlib.redirect_stdout(io.StringIO()):
                runpy.run_path(str(path), run_name="__main__")
    finally:
        sys.argv = saved_argv
        if saved is not None:
            sys.modules["harness"] = saved
        else:
            sys.modules.pop("harness", None)
    out = {}
    for engine, statements in recorder.statements.items():
        out[engine] = [s for s in statements if not re.match(r"(?i)DROP\s+(TABLE|SEQUENCE)\b", s)]
    return out


def extras_text(category, engine, statements):
    """The text of ``tsql_fixture/extras/<category>.<engine>.sql``: one statement per block, each ended by '/'."""
    out = ["-- %s extras for %s (generated by tools/tsql_corpus_from_probe.py from the probe set-up scripts).\n-- One "
           "statement per block; blocks end with a line holding only '/'.\n" % (category, engine)]
    for statement in statements:
        text = statement.rstrip()
        if not re.search(r"\bEND;$", text, re.I):  # a PL/SQL block keeps its END; (the P4 trigger)
            text = text.rstrip(";")
        out.append(text + "\n/\n")
    return "".join(out)


# -- catalogue documents -------------------------------------------------------------------------------------------

ORA_TYPE = re.compile(r"(?i)^\s*([A-Z_ ]+?)\s*(?:\(\s*(\d+|\*)\s*(?:,\s*(\d+))?\s*(CHAR|BYTE)?\s*\))?\s*$")


def oracle_column(name, type_text, nullable, tsql_type=None, identity=None):
    found = ORA_TYPE.match(type_text)
    base = found.group(1).upper() if found else type_text.upper()
    first, second = (found.group(2), found.group(3)) if found else (None, None)
    column = {"name": name, "data_type": base,
              "length": None, "precision": None, "scale": None, "nullable": nullable}
    if base == "NUMBER":
        if first and first != "*":
            column["precision"] = int(first)
            column["scale"] = int(second or 0)
        elif first == "*":
            column["scale"] = int(second or 0)
    elif base.startswith("TIMESTAMP"):
        column["data_type"] = "TIMESTAMP(%s)" % (first or "6")
    elif base in ("VARCHAR2", "NVARCHAR2", "CHAR", "NCHAR", "RAW"):
        column["length"] = int(first or 1)
    if tsql_type:
        column["tsql_type"] = tsql_type
    if identity is not None:
        # the flags of a live refresh (live.py column_flags, A10): the fixture tables are known, none is virtual
        column["identity"] = identity
        column["virtual"] = False
    return column


def parse_create(sqlglot, statement, dialect):
    """(table name, [(column, type text, nullable, identity)], primary key columns) of a CREATE TABLE text, or None
    (identity: IDENTITY(1,1), GENERATED .. AS IDENTITY). An Oracle BINARY_FLOAT column keeps its type name: SQLGlot
    writes FLOAT, which the catalogue reads as an exact NUMBER."""
    from sqlglot import exp
    try:
        tree = sqlglot.parse_one(statement, read=dialect)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(tree, exp.Create) or tree.kind != "TABLE" or not isinstance(tree.this, exp.Schema):
        return None
    table = tree.this.this.name
    columns, pk = [], []
    for item in tree.this.expressions:
        if isinstance(item, exp.ColumnDef):
            kind = item.args.get("kind")
            type_text = kind.sql(dialect=dialect) if kind is not None else ""
            if dialect == "oracle" and re.search(r"\b%s\s+BINARY_FLOAT\b" % re.escape(item.name), statement, re.I):
                type_text = "BINARY_FLOAT"
            constraints = [c.kind for c in item.args.get("constraints") or ()]
            nullable = not any(isinstance(k, (exp.NotNullColumnConstraint, exp.PrimaryKeyColumnConstraint))
                               and not (isinstance(k, exp.NotNullColumnConstraint) and k.args.get("allow_null"))
                               for k in constraints)
            if any(isinstance(k, exp.PrimaryKeyColumnConstraint) for k in constraints):
                pk.append(item.name)
            identity = any(isinstance(k, exp.GeneratedAsIdentityColumnConstraint) and k.args.get("this") is not None
                           and k.args.get("expression") is None for k in constraints)
            columns.append((item.name, type_text, nullable, identity))
        elif isinstance(item, (exp.PrimaryKey, exp.Constraint)):
            key = item if isinstance(item, exp.PrimaryKey) else item.find(exp.PrimaryKey)
            if key is not None:
                pk = [e.name for e in key.expressions]
    return table, columns, pk


def fixture_tables(probe):
    """The probe fixture tables: (names {engine: table name}, [column], pk) with a column
    ({engine: column name}, mssql type, pg type, oracle type, nullable, identity) (the probe fixture has no identity
    column)."""
    namespace = runpy.run_path(str(probe / "harness" / "fixture.py"))
    out = []
    for table in namespace["TABLES"]:
        name = table["name"]
        columns = [({"mssql": c[0], "postgres": c[0], "oracle": c[0].upper()}, c[1], c[2], c[3], c[5], False)
                   for c in table["columns"]]
        out.append(({"mssql": name, "postgres": name, "oracle": name.upper()}, columns, list(table["pk"])))
    return out


def extra_tables(sqlglot, statements):
    """The CREATE TABLE statements of one category in the shape of ``fixture_tables``."""
    parsed = {}
    for engine, dialect in (("mssql", "tsql"), ("postgres", "postgres"), ("oracle", "oracle")):
        for statement in statements.get(engine, []):
            found = parse_create(sqlglot, statement, dialect)
            if found:
                parsed.setdefault(found[0].lower(), {})[engine] = found
    out = []
    for engines in parsed.values():
        if not all(e in engines for e in ("mssql", "postgres", "oracle")):
            continue
        ms, pg, ora = engines["mssql"], engines["postgres"], engines["oracle"]
        pg_cols = {c[0].lower(): c for c in pg[1]}
        ora_cols = {c[0].lower(): c for c in ora[1]}
        columns = []
        for col, mstype, nullable, identity in ms[1]:
            p, o = pg_cols.get(col.lower()), ora_cols.get(col.lower())
            if p is None or o is None:
                continue
            columns.append(({"mssql": col, "postgres": p[0], "oracle": o[0].upper()}, mstype.lower(), p[1].lower(),
                            o[1], nullable, identity))
        pk = ms[2] or pg[2] or ora[2]
        out.append(({"mssql": ms[0], "postgres": pg[0], "oracle": ora[0].upper()}, columns, pk))
    return out


def _ora_object(db, owner, names, columns, pk, kind="TABLE"):
    by_ms = {c[0]["mssql"].lower(): c[0]["oracle"] for c in columns}
    return {"db": db, "owner": owner, "name": names["oracle"], "type": kind,
            "keys": [{"type": "P", "columns": [by_ms.get(k.lower(), k.upper()) for k in pk]}] if pk else [],
            "columns": [oracle_column(c[0]["oracle"], c[3], c[4], c[1], identity=c[5]) for c in columns]}


def _pg_table(names, columns, pk, kind="table"):
    by_ms = {c[0]["mssql"].lower(): c[0]["postgres"] for c in columns}
    twin = names["postgres"].lower() in PG_TWIN_TABLES  # typed from the PostgreSQL type, as a PostgreSQL catalogue is
    return {"name": names["postgres"], "kind": kind, "model": None,
            "keys": [{"type": "P", "columns": [by_ms.get(k.lower(), k) for k in pk]}] if pk else [],
            "columns": [dict({"name": c[0]["postgres"], "type": c[2], "kind": None, "not_null": not c[4],
                              "default": None, "field": PG_FIELDS.get((names["postgres"].lower(),
                                                                       c[0]["postgres"].lower()))},
                             **({} if twin else {"tsql_type": c[1]}),
                             **({"identity": True} if c[5] else {}))
                        for c in columns]}


def fixture_documents(probe, sqlglot, extras_by_category):
    base = fixture_tables(probe)
    docs = {}
    for category in CATEGORIES:
        if category == "schemas":
            continue
        db = CATEGORY_DB[category]
        user = db.upper()
        tables = list(base) + extra_tables(sqlglot, extras_by_category.get(category, {}))
        ora_objects = [_ora_object(user, user, names, columns, pk) for names, columns, pk in tables]
        pg_tables = [_pg_table(names, columns, pk) for names, columns, pk in tables]
        ora_doc = {"kind": "oracle", "home": user, "account": user, "links": {}, "objects": ora_objects,
                   "synonyms": []}
        if category == "select":
            # probe_fixture.customers: the shared fixture user (role PROBE_READ); probe_fixture.dbo.customers: the
            # loopback link PROBE_FIXTURE of the select probe
            ora_doc["links"] = {"PROBE_FIXTURE": "PROBE_FIXTURE"}
            for names, columns, pk in base:
                ora_objects.append(_ora_object(user, "PROBE_FIXTURE", names, columns, pk))
                ora_objects.append(_ora_object("PROBE_FIXTURE", "PROBE_FIXTURE", names, columns, pk))
        if category == "query":
            view = ({"mssql": "v_paid", "postgres": "v_paid", "oracle": "V_PAID"},
                    [({"mssql": "order_id", "postgres": "order_id", "oracle": "ORDER_ID"}, "int", "integer",
                      "NUMBER(10)", False, False),
                     ({"mssql": "customer_id", "postgres": "customer_id", "oracle": "CUSTOMER_ID"}, "int", "integer",
                      "NUMBER(10)", True, False),
                     ({"mssql": "total_amount", "postgres": "total_amount", "oracle": "TOTAL_AMOUNT"}, "money",
                      "numeric(19,4)", "NUMBER(19,4)", True, False)], [])
            ora_objects.append(_ora_object(user, user, view[0], view[1], [], kind="VIEW"))
            pg_tables.append(_pg_table(view[0], view[1], [], kind="view"))
        docs[category] = {"oracle": ora_doc, "postgres": {"kind": "postgres", "database": db, "tables": pg_tables}}
    return docs


def fixture_files(probe, sqlglot):
    """{path under tests: text} of the fixture SQL (``tsql_fixture/extras``) and of the catalogue documents
    (``tsql_corpus/schema_fixture.json``) that a rebuild writes: the probe set-up scripts, the extras of this tool
    (QUERY_EXTRAS, DATES_EXTRAS, P4_QUERY_EXTRAS, P5_DML_EXTRAS) and the catalogue of the fixture and extra tables.
    Part B of check_tsql compares it with the files of the repository."""
    extras = {}
    for category, scripts in SETUP_SCRIPTS.items():
        extras[category] = record_setup([probe / s for s in scripts])
        added = {"dates": DATES_EXTRAS, "dml": P5_DML_EXTRAS}.get(category, {})
        for engine, statements in added.items():
            extras[category].setdefault(engine, []).extend(statements)
    extras["query"] = {engine: P4_QUERY_EXTRAS.get(engine, []) + statements
                       for engine, statements in QUERY_EXTRAS.items()}
    files = {}
    for category, statements in extras.items():
        for engine in ("mssql", "postgres", "oracle"):
            files["tsql_fixture/extras/%s.%s.sql" % (category, engine)] = extras_text(
                category, engine, statements.get(engine, []))
    # the catalogue documents keep the tables that the cases were measured with: P4's order_notes block is not in
    # the query catalogue (its cases read the INFORMATION_SCHEMA and OBJECT_ID of the database, not the catalogue)
    docs = fixture_documents(probe, sqlglot, dict(extras, query=QUERY_EXTRAS))
    files["tsql_corpus/schema_fixture.json"] = json.dumps({"format": 1, "catalogues": docs}, ensure_ascii=False,
                                                          indent=1) + "\n"
    return files


# -- schemas subsets (C11) -----------------------------------------------------------------------------------------

def used_names(sqlglot, texts):
    """Upper-case table names (and dotted parts) that the T-SQL texts use."""
    from sqlglot import exp
    names = set()
    for text in texts:
        if not text:
            continue
        try:
            trees = [t for t in sqlglot.parse(text, read="tsql") if t is not None]
        except Exception:  # noqa: BLE001 - fall back to words
            names |= {w.upper() for w in re.findall(r"[A-Za-z_][A-Za-z0-9_$#]*", text)}
            continue
        for tree in trees:
            for table in tree.find_all(exp.Table):
                if table.name:
                    names.add(table.name.upper())
    return names


def oracle_subset(probe, sqlglot, cases, catalog_dir):
    texts = []
    for case in cases:
        if case.get("target") == "oracle":
            texts += [case.get("tsql"), case.get("check")]
    names = used_names(sqlglot, texts)
    objects, synonyms = [], []
    wanted = {}
    keys_rows = {}
    for db in (ORACLE_HOME,) + LINK_DBS:
        path = catalog_dir / ("%s.json" % db)
        if not path.is_file():
            note("catalogue file missing: %s" % path)
            continue
        with open(path, encoding="utf-8") as handle:
            live = json.load(handle)
        if db == ORACLE_HOME:
            for syn in live.get("synonyms") or ():
                if syn.get("OWNER") in ("NABILIMOP", "PUBLIC") and (syn.get("SYNONYM_NAME") or "").upper() in names:
                    link = (syn.get("DB_LINK") or "").strip()
                    target_db = link.split(".")[0].upper() if link else ORACLE_HOME
                    synonyms.append({"db": ORACLE_HOME, "owner": syn["OWNER"], "name": syn["SYNONYM_NAME"],
                                     "target": "%s:%s.%s" % (target_db, syn.get("TABLE_OWNER"), syn.get("TABLE_NAME"))})
                    wanted.setdefault(target_db, set()).add((syn.get("TABLE_OWNER"), syn.get("TABLE_NAME")))
        by_object = collections.defaultdict(list)
        for col in live.get("columns") or ():
            by_object[(col.get("OWNER"), col.get("TABLE_NAME"))].append(col)
        for row in live.get("keys") or ():
            keys_rows.setdefault((db, row.get("OWNER"), row.get("TABLE_NAME")), []).append(row)
        types = {(o.get("OWNER"), o.get("OBJECT_NAME")): o.get("OBJECT_TYPE") for o in live.get("objects") or ()}
        for (owner, table), cols in sorted(by_object.items()):
            if (table or "").upper() not in names and (owner, table) not in wanted.get(db, set()):
                continue
            keys = collections.defaultdict(lambda: {"type": None, "columns": []})
            for row in sorted(keys_rows.get((db, owner, table), []), key=lambda r: (r.get("CONSTRAINT_NAME") or "",
                                                                                     int(r.get("POSITION") or 0))):
                if row.get("CONSTRAINT_TYPE") not in ("P", "U"):
                    continue
                key = keys[row.get("CONSTRAINT_NAME")]
                key["type"] = row["CONSTRAINT_TYPE"]
                key["columns"].append(row.get("COLUMN_NAME"))
            objects.append({
                "db": db, "owner": owner, "name": table, "type": types.get((owner, table)) or "TABLE",
                "keys": [dict(k) for k in keys.values()],
                "columns": [{"name": c.get("COLUMN_NAME"), "data_type": c.get("DATA_TYPE"),
                             "length": _int(c.get("CHAR_LENGTH")) or _int(c.get("DATA_LENGTH"))
                             if c.get("DATA_TYPE") in ("VARCHAR2", "NVARCHAR2", "CHAR", "NCHAR", "RAW") else None,
                             "precision": _int(c.get("DATA_PRECISION")), "scale": _int(c.get("DATA_SCALE")),
                             "nullable": c.get("NULLABLE") != "N"}
                            for c in sorted(cols, key=lambda c: _int(c.get("COLUMN_ID")) or 0)]})
    return {"kind": "oracle", "home": ORACLE_HOME, "account": "NABILIMOP",
            "links": {db: db for db in LINK_DBS}, "objects": objects, "synonyms": synonyms}


def _int(value):
    try:
        return int(str(value).strip()) if value not in (None, "") else None
    except ValueError:
        return None


def pg_subset(probe, sqlglot, cases):
    texts = []
    for case in cases:
        if case.get("target") == "postgres":
            texts += [case.get("tsql"), case.get("check")]
    names = {n.lower() for n in used_names(sqlglot, texts)}
    meta = probe / "work-schemas" / "meta"
    fields = {}
    with open(meta / "pg_fields.tsv", encoding="utf-8") as handle:
        for line in handle:
            parts = line.rstrip("\n").split("\t")
            if len(parts) != 5:
                continue
            model, name, ttype, translate, cdep = parts
            fields[(model.replace(".", "_"), name)] = {"ttype": ttype, "translate": translate,
                                                       "company_dependent": cdep in ("t", "true")}
    tables = collections.OrderedDict()
    with open(meta / "pg_columns.tsv", encoding="utf-8") as handle:
        for line in handle:
            parts = line.rstrip("\n").split("\t")
            if len(parts) != 8:
                continue
            schema, rel, kind, num, col, fmt, typname, notnull = parts
            if schema != "public" or rel.lower() not in names:
                continue
            table = tables.setdefault(rel, {"name": rel, "kind": {"r": "table", "v": "view", "m": "matview",
                                                                  "p": "table"}.get(kind, "table"),
                                            "model": None, "keys": [], "columns": []})
            field = fields.get((rel, col))
            table["columns"].append({"name": col, "type": fmt, "kind": None, "not_null": notnull == "t",
                                     "default": None,
                                     "field": {"ttype": field["ttype"], "translate": field["translate"],
                                               "company_dependent": field["company_dependent"]} if field else None})
    dump = probe / "work-schemas" / "pg_schema.sql"
    if dump.is_file():
        text = dump.read_text(encoding="utf-8", errors="replace")
        for found in re.finditer(r"ALTER TABLE ONLY public\.\"?([A-Za-z0-9_]+)\"?\s+ADD CONSTRAINT \S+ "
                                 r"(PRIMARY KEY|UNIQUE) \(([^)]*)\);", text):
            rel, kind, cols = found.groups()
            if rel in tables:
                tables[rel]["keys"].append({"type": "P" if kind.startswith("PRIMARY") else "U",
                                            "columns": [c.strip().strip('"') for c in cols.split(",")]})
    # the catalogue of the T-SQL view is the SQL Server database of the cases (probe_schemas); the PostgreSQL
    # database of the probe was probe_pg
    return {"kind": "postgres", "database": "probe_schemas", "tables": list(tables.values())}


# -- main ----------------------------------------------------------------------------------------------------------

EXPECT_MARKS = TOOL_DIR / "tools" / "tsql_expect_marks.json"


def expect_marks(path=EXPECT_MARKS):
    """{case id: {target: {"refuse", "warnings", "why"}}} of ``tools/tsql_expect_marks.json``: the expectations that the
    finish chose (a refusal of the measured conversion table, of GB-7 or of GE's volatile check; a
    warning or a refusal that the type owner of GA no longer gives), each with its reason."""
    if not Path(path).exists():
        return {}
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)["cases"]


def apply_expect_marks(doc, marks):
    """Apply ``expect_marks`` to the cases of one corpus document: "refuse" (an R id or null) and "warnings" replace the
    expectation of the target; the reason stays in the marks file."""
    for case in doc["cases"]:
        if case["id"] not in marks:
            continue
        for target, mark in marks[case["id"]].items():
            entry = case["expect"][target]
            if "refuse" in mark:
                entry["refuse"] = mark["refuse"]
                if mark["refuse"]:
                    entry["warnings"] = []
                    entry["sql"] = None
            if "warnings" in mark:
                entry["warnings"] = list(mark["warnings"])
        refused = {e["refuse"] for t, e in case["expect"].items() if t != "mssql" and e.get("refuse")}
        if refused:
            case["rules"] = sorted(set(case.get("rules") or ()) | refused)


def main(argv=None):
    from tsql_translator import tsql_base

    with tsql_base.walks():  # the tree walks of a translation also for the trees of this tool
        return _main(argv)


def _main(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--probe", default=str(PROBE))
    parser.add_argument("--out", default=str(TOOL_DIR / "tests"))
    parser.add_argument("--catalog-dir", default=str(CATALOG_DIR))
    parser.add_argument("--finish-cases", default=str(FINISH_CASES))
    args = parser.parse_args(argv)
    probe, out_dir = Path(args.probe), Path(args.out)
    import logging
    import sqlglot
    logging.getLogger("sqlglot").setLevel(logging.ERROR)
    if sqlglot.__version__ != "30.23.0":
        raise SystemExit("run this tool with sqlglot 30.23.0 (found %s)" % sqlglot.__version__)
    spec_text = (probe / "tsql-spec.md").read_text(encoding="utf-8")
    probe_data = load_probe(probe)
    corpus, stats = build_cases(probe_data, spec_text, sqlglot)
    sources = []
    for path in case_files(args.finish_cases):
        sources.append((path.name, json.loads(path.read_text(encoding="utf-8"))["cases"] if path.exists() else []))
    corpus_dir = out_dir / "tsql_corpus"
    seen = set()
    for _name, records in sources:
        for record in records:
            key = "%s/%s" % (record["category"], record["id"])
            if key in seen or any(c["id"] == key for c in corpus[record["category"]]["cases"]):
                raise SystemExit("finish case %s is not unique" % key)
            if kept_prefixes(record["category"]) and record["id"].startswith(kept_prefixes(record["category"])):
                raise SystemExit("finish case %s has the id prefix of a case tool that writes the corpus" % key)
            seen.add(key)
    for category in CATEGORIES:
        for name, records in sources:
            items = finish_items(category, records, sqlglot, source=name)
            corpus[category]["cases"] += items
            stats[category] += len(items)
        kept = kept_cases(corpus_dir / ("%s.json" % category), category)
        corpus[category]["cases"] += kept
        stats[category] += len(kept)
    corpus_dir.mkdir(parents=True, exist_ok=True)
    marks = expect_marks()
    for category, doc in corpus.items():
        apply_expect_marks(doc, marks)
        keep_goldens(corpus_dir / ("%s.json" % category), doc)
        with open(corpus_dir / ("%s.json" % category), "w", encoding="utf-8") as handle:
            json.dump(doc, handle, ensure_ascii=False, indent=1)
            handle.write("\n")
    for relative, text in fixture_files(probe, sqlglot).items():
        path = out_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    schemas_cases = probe_data["schemas"]["cases"]
    with open(corpus_dir / "schema_oracle_subset.json", "w", encoding="utf-8") as handle:
        json.dump(oracle_subset(probe, sqlglot, schemas_cases, Path(args.catalog_dir)), handle, ensure_ascii=False,
                  indent=1)
        handle.write("\n")
    with open(corpus_dir / "schema_pg_subset.json", "w", encoding="utf-8") as handle:
        json.dump(pg_subset(probe, sqlglot, schemas_cases), handle, ensure_ascii=False, indent=1)
        handle.write("\n")
    fixture_dir = out_dir / "tsql_fixture"
    fixture_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(probe / "harness" / "fixture.py", fixture_dir / "fixture.py")
    shutil.copyfile(probe / "harness" / "fixture_digest.json", fixture_dir / "fixture_digest.json")
    print("cases: %s (total %d)" % (dict(stats), sum(stats.values())))
    for text in warnings_seen:
        print("note: " + text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

