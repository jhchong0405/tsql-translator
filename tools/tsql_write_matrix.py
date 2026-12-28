#!/usr/bin/env python3
"""Write-conversion matrix of Target column types x source kinds x write syntaxes.

usage: python tools/tsql_write_matrix.py --list
       python tools/tsql_write_matrix.py --internal [--code DIR] [--only SYNTAX,..] [--out FILE]
       python tools/tsql_write_matrix.py --measure --db NAME --out FILE [--code DIR] [--only SYNTAX,..] [--env-dir DIR]
       python tools/tsql_write_matrix.py --report FILE [--base FILE] [--out FILE.md]
       python tools/tsql_write_matrix.py --corpus --measured FILE

Every value that a write assigns to a column goes through one conversion point (``tsql_assign.write_values`` and
``assign_conversion``). This tool proves it cell by cell. A cell is one write syntax (UPDATE SET, INSERT VALUES with
one row and with two rows, INSERT .. SELECT, the same in parentheses, a UNION ALL of two SELECT branches, MERGE WHEN
MATCHED UPDATE SET, MERGE WHEN NOT MATCHED INSERT VALUES, a column of a MERGE USING query and of a MERGE USING VALUES
source), one source kind (a literal, a variable and a column of each type, GETDATE, SYSDATETIME, NEWID, DATEADD, a
subquery, a CASE, a CAST) and one target column type (varchar(5), varchar(40), nvarchar(5), nvarchar(40), char(10),
int, smallint, tinyint, bigint, decimal(10,3), money, float, bit, date, datetime, datetime2(6), uniqueidentifier) of
the table ``w_matrix`` of the dml fixture (``tests/tsql_fixture/extras_source.py``; synthetic data, no real data).

Some syntaxes and sources have a part of the cells only (ONLY, ONLY_SOURCES). The syntaxes of a * in the written row
(ins_select_star, ins_select_tstar, ins_star_derived, ins_union_star, ins_cte_star, ins_wide_star), of a CTE source,
UPDATE .. FROM .. JOIN, UPDATE through a CTE, MERGE WHEN NOT MATCHED BY SOURCE and TOP .. ORDER BY of a value that the
write does not convert take the sources of STAR_SOURCES. ISNULL and LAG with a smallint value into tinyint, a random
value (rand, rand_row), arithmetic of 40 terms (chain_int_40, chain_dec_40), long text chains (chain_text_80, csv_40)
and NEXT VALUE FOR into narrower int and text columns (seq) are sources with a list of syntaxes and target columns. A
random value has two syntaxes more: it stands in the first of four VALUES rows of NEXT VALUE FOR into ``w_bag``
(ins_rows_seq), or next to random values that a NULL fold drops (upd_fold).

The pair syntaxes (PAIR_SYNTAXES) write two values of one column into ``w_bag`` (the target columns, no key: the check
shows the row count) or by MERGE USING VALUES: rows and UNION ALL branches of two types in both orders, and UNION,
INTERSECT, EXCEPT, DISTINCT and TOP .. ORDER BY of two values that are distinct before and equal after the
conversion, or that sort differently as texts. A pair cell is one corpus case (its check rows are not composed). The
pairs are also: two decimals whose common type has a lower scale (dec38_scale, dec38_int in the merging pair syntaxes;
dec38_round, dec32_round in the rows and UNION ALL), the ORDER BY names that rule Q09 must keep on Oracle
(ins_top_label_key, ins_top_label_expr, ins_top_label_swap, ins_top_collist with the label pairs), NULLs into smallint
and date next to a converted value (the null pair syntaxes), a bit next to each number type, texts that are equal only
without case and trailing blanks (their check is ``UPPER(RTRIM(..))``, flag ci), and a decimal(38,20) next to NEXT
VALUE FOR (PAIR_ONLY).

The edge-value fixture is ``w_edge`` / ``w_pg`` of ``tests/tsql_fixture/extras_source.py``. The edge sources (EDGE_SOURCES,
each with the cells of ONLY) are the texts that overflow an int type, the money bounds, 'NaN', 'Infinity', '1e5' and
their controls, the uniqueidentifier texts that SQL Server rejects, a float of 1.0005 into decimal and money, 1.0 /
NEXT VALUE FOR, and a random row of two datetime or datetime2 rows (checked by membership).

The other cells: the syntaxes of a CTE that has the name of a catalogue table or whose column has the name of another
column (SHADOW_SYNTAXES, SHADOW_WRITES); the nested and mixed set operations of three values (TRIPLE_SYNTAXES x
TRIPLES); the PostgreSQL writes of a translated jsonb name under DISTINCT, UNION, INTERSECT, EXCEPT, GROUP BY and TOP
.. ORDER BY (PG_WRITES); INSERT and MERGE into a CTE that has the name of a table (CTE_WRITES); and the fixed writes of
EXTRA_WRITES: a * or v.* over VALUES with a bracketed column list from one or two sources (star), two NEXT VALUE FOR of
one sequence in one row (seq2: SQL Server gives both the same value), VALUES of 1,000 rows and UNION ALL of 1,000
branches (deep), LEFT, RIGHT and REVERSE under DISTINCT, GROUP BY and = with case-insensitive ties (ci), char(n)
values in a CASE, a set operation and a write (char), GREATEST / LEAST with a NULL argument (greatest), NEXT VALUE FOR
in a set operation, a subquery, a derived table and a MERGE (seqplace: SQL Server rejects some of them, for example a
UNION with Msg 11721 and the VALUES rows of a derived table with Msg 11719) and single conversions of a text, a date
and a float (review).

A sequence value (flag seq) is compared by its value, not as set or NULL: the sequence counters go back to their start
before each cell that names NEXT VALUE FOR. ``--internal`` translates every cell in-process on both targets with no
engine (the internal-refusal gate: a refusal with "internal:" or "internal error" fails, and so does a translation
that names a random value or a sequence more often than the T-SQL; ``static_run`` of
``tools/tsql_read_cast_matrix.py``).

``--measure`` runs each cell on SQL Server 2022 (the reference) and on Oracle XE 18c and PostgreSQL 16 with the
translation of ``--code`` (a checkout of this repository; default this one; the catalogue is always the one of this
tree), each in a rolled-back transaction of the private dml database NAME (``check_tsql_engines.py --db-prefix P
--keep-dbs --category dml`` builds ``P_dml``), and writes one JSON line per cell. A cell is PASS (the check rows are
equal under the strict compare of the harness, ``tsql_engine.compare(.., strict=True)``: floats at 17 significant
digits, the decimal scale, the case of a uniqueidentifier text, a date not equal to a datetime at midnight; or both
raise an error of one class), KNOWN (a declared difference within its bound, ``known_within``: fixture-date on
Oracle, less than one second and no fraction on the target; pg_precision with W09 on PostgreSQL, at most one
microsecond; empty_vs_null with W01 on Oracle, which stores '' as NULL), REFUSED_OK (SQL Server raises an error, the
target refuses), REFUSED (the target refuses a write that SQL Server runs: friction, safe), LOUD (the target raises an
error where SQL Server runs), ERR_CLASS (two errors of no common class) or SILENT (the target writes other values, or
writes where SQL Server raises an error). A cell whose value or check needs the SQL Server text or the conversions of
a date or a time, or a money literal, is marked ``dates`` (``needs_of``). ``--report`` prints the number of failing
cells per syntax and target type (the ``dates`` cells in brackets) and the failing cells; with ``--base`` it compares
the measurement with an earlier one.

``--corpus`` writes the cells of ``--measured`` (a head measurement) into ``tests/tsql_corpus/dml.json`` (ids
``dml/mx_<syntax>_<source>_<target>``, in the place of the earlier mx_ cases) with the
SQL Server reference of the measurement and the head result as the expectation: equal rows, or the refusal that the
head gives. A ``dates`` cell that fails gets ``skip`` with its reason (``NEEDS``).

``--measure`` needs the three engines and ``pip install -e ".[engines]"`` (docs/testing.md); the other commands need
``pip install -e .`` only. The tool prints no password.
"""
import argparse
import collections
import json
import os
import re
import sys
import time
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(TOOL_DIR / folder) for folder in ("tools", "tests") if str(TOOL_DIR / folder) not in sys.path]

import corpus_cases as library  # noqa: E402
from tsql_fixture import extras_source as FIXTURE  # noqa: E402

ENGINE_TARGETS = ("oracle", "postgres")
PREFIX = "dml/mx_"
UID = "6F9619FF-8B86-D011-B42D-00C04FC964FF"
UID32 = UID.replace("-", "")

# (key, column, T-SQL type, family)
TARGETS = [
    ("vc5", "t_vc5", "varchar(5)", "text"), ("vc40", "t_vc40", "varchar(40)", "text"),
    ("nvc5", "t_nvc5", "nvarchar(5)", "text"), ("nvc40", "t_nvc40", "nvarchar(40)", "text"),
    ("ch10", "t_ch10", "char(10)", "text"), ("int", "t_int", "int", "int"), ("si", "t_si", "smallint", "int"),
    ("ti", "t_ti", "tinyint", "int"), ("bi", "t_bi", "bigint", "int"), ("dec", "t_dec", "decimal(10,3)", "decimal"),
    ("mon", "t_mon", "money", "money"), ("flt", "t_flt", "float", "float"), ("bit", "t_bit", "bit", "bit"),
    ("date", "t_date", "date", "date"), ("dtm", "t_dtm", "datetime", "date"), ("dt2", "t_dt2", "datetime2(6)", "date"),
    ("uid", "t_uid", "uniqueidentifier", "uuid"),
]

# (key, T-SQL value ({a}: the alias of the source row), DECLARE text, family, flags): "col" reads a column of the
# source row (not in a VALUES row), "clock" and "newid" are not repeatable (the check reads the form of the value)
SOURCES = [
    ("lit_int", "42", "", "int", ()), ("lit_bigint", "3000000000", "", "decimal", ()),
    ("lit_dec", "12.50", "", "decimal", ()), ("lit_money", "$12.5", "", "money", ("money_literal",)),
    ("lit_float", "1.5E0", "", "float", ()), ("lit_text_num", "'17'", "", "text", ()),
    ("lit_text_date", "'2024-02-29 13:45:10'", "", "text", ()), ("lit_text_uid", "'%s'" % UID, "", "text", ()),
    ("lit_bit", "CAST(1 AS bit)", "", "bit", ()), ("lit_date", "CAST('2024-02-29' AS date)", "", "date", ()),
    ("lit_datetime", "CAST('2024-02-29 13:45:10.123' AS datetime)", "", "date", ("ticks",)),
    ("lit_datetime2", "CAST('2024-02-29 13:45:10.1234567' AS datetime2)", "", "date", ("seven_digits",)),
    ("lit_time", "CAST('13:45:10' AS time)", "", "time", ()),
    ("lit_uid", "CAST('%s' AS uniqueidentifier)" % UID, "", "uuid", ()),
    ("var_int", "@v", "DECLARE @v int = 42; ", "int", ()),
    ("var_dec", "@v", "DECLARE @v decimal(5,2) = 12.50; ", "decimal", ()),
    ("var_money", "@v", "DECLARE @v money = 1234.5678; ", "money", ()),
    ("var_float", "@v", "DECLARE @v float = 1.5; ", "float", ()),
    ("var_bit", "@v", "DECLARE @v bit = 1; ", "bit", ()),
    ("var_date", "@v", "DECLARE @v date = '2024-02-29'; ", "date", ()),
    ("var_datetime", "@v", "DECLARE @v datetime = '2024-02-29 13:45:10.123'; ", "date", ("ticks",)),
    ("var_datetime2", "@v", "DECLARE @v datetime2 = '2024-02-29 13:45:10.1234567'; ", "date",
     ("seven_digits",)),
    ("var_time", "@v", "DECLARE @v time = '13:45:10'; ", "time", ()),
    ("var_uid", "@v", "DECLARE @v uniqueidentifier = '%s'; " % UID, "uuid", ()),
    ("var_text", "@v", "DECLARE @v varchar(10) = '17'; ", "text", ()),
    ("getdate", "GETDATE()", "", "date", ("clock",)), ("sysdatetime", "SYSDATETIME()", "", "date", ("clock",)),
    ("newid", "NEWID()", "", "uuid", ("newid",)), ("dateadd_col", "DATEADD(day, 1, {a}s_dtm)", "", "date", ("col",)),
    ("dateadd_text", "DATEADD(day, 1, '2024-02-28')", "", "date", ()),
    ("col_int", "{a}s_int", "", "int", ("col",)), ("col_dec", "{a}s_dec", "", "decimal", ("col",)),
    ("col_money", "{a}s_mon", "", "money", ("col",)), ("col_float", "{a}s_flt", "", "float", ("col",)),
    ("col_bit", "{a}s_bit", "", "bit", ("col",)), ("col_date", "{a}s_date", "", "date", ("col",)),
    ("col_datetime", "{a}s_dtm", "", "date", ("col",)), ("col_datetime2", "{a}s_dt2", "", "date", ("col",)),
    ("col_uid", "{a}s_uid", "", "uuid", ("col",)), ("col_text", "{a}s_vc", "", "text", ("col",)),
    ("subquery", "(SELECT s_dec FROM w_matrix WHERE id = 1)", "", "decimal", ()),
    ("case", "CASE WHEN {a}id = 1 THEN {a}s_dec ELSE 0 END", "", "decimal", ("col",)),
    ("cast", "CAST({a}s_dec AS decimal(6,1))", "", "decimal", ("col",)),
    # L01 / D1 in every syntax: a date text under SET DATEFORMAT dmy (SQL Server reads 2030-05-01 as
    # 2030-01-05 for datetime) and a datetime text that SQL Server rounds to 1/300 s (10:30:00.999 is 10:30:01)
    ("text_dmy", "'2030-05-01 08:00'", "SET DATEFORMAT dmy; ", "text", ()),
    ("text_999", "'2024-02-03 10:30:00.999'", "", "text", ()),
    ("isnull_ti_si", "ISNULL({a}t_ti, {a}s_si)", "", "int", ("col",)),
    ("lag_ti_si", "LAG({a}t_ti, 1, {a}s_si) OVER (ORDER BY {a}id)", "", "int", ("col",)),
    ("isnull_int_bit_bi", "ISNULL({a}t_int, {a}s_bit + {a}s_bi)", "", "int", ("col",)),
    ("rand", "RAND() * 100", "", "float", ("random",)),
    ("rand_row", "(SELECT TOP 1 s_int FROM w_matrix ORDER BY NEWID())", "", "int", ("random",)),
    ("chain_int_40", "{a}s_int" + " + 1" * 39, "", "int", ("col",)),
    ("chain_dec_40", "{a}s_dec" + " + 0.5" * 39, "", "decimal", ("col",)),
    ("seq", "NEXT VALUE FOR seq_dml", "", "int", ("seq",)),
    ("chain_text_80", "{a}s_vc" + " + ''" * 79, "", "text", ("col",)),
    ("csv_40", " + ',' + ".join(["ISNULL(NULLIF({a}s_vc, '17'), '')"] * 40), "", "text", ("col",)),
]



def _edge(key, tag):
    """A scalar subquery that reads one value of the edge-value table w_edge (a column value, not a literal)."""
    return "(SELECT e.%s FROM w_edge AS e WHERE e.id = %d)" % (FIXTURE.W_EDGE_COLUMN[key][1],
                                                            FIXTURE.W_EDGE_ID[(key, tag)])


def _random_edge(key):
    return "(SELECT TOP 1 e.%s FROM w_edge AS e WHERE e.id IN (%d, %d) ORDER BY NEWID())" % (
        FIXTURE.W_EDGE_COLUMN[key][1], FIXTURE.W_EDGE_ID[(key, "v1")], FIXTURE.W_EDGE_ID[(key, "v2")])


EDGE_SOURCES = [
    ("lit_text_ovf", "'256'", "", "text", ()), ("cast_text_ovf", "CAST('256' AS varchar(3))", "", "text", ()),
    ("var_text_ovf", "@v", "DECLARE @v varchar(10) = '300'; ", "text", ()),
    ("edge_text_ovf", _edge("vc", "n256"), "", "text", ()), ("lit_text_neg", "'-1'", "", "text", ()),
    ("lit_text_si_over", "'40000'", "", "text", ()), ("lit_text_big", "'3000000000'", "", "text", ()),
    ("lit_text_bi_over", "'9223372036854775808'", "", "text", ()),
    ("lit_money_over", "950000000000000", "", "decimal", ()),
    ("lit_text_money_over", "'950000000000000'", "", "text", ()),
    ("cast_text_money_over", "CAST('950000000000000' AS varchar(15))", "", "text", ()),
    ("lit_dec_money_round", "922337203685477.58075", "", "decimal", ()),
    ("edge_bi_money_over", _edge("bi", "mon_over"), "", "int", ()),
    ("edge_d38_money_over", _edge("d38", "mon_over"), "", "decimal", ()),
    ("lit_text_nan", "'NaN'", "", "text", ()), ("lit_text_inf", "'Infinity'", "", "text", ()),
    ("lit_text_exp", "'1e5'", "", "text", ()), ("cast_text_nan", "CAST('NaN' AS varchar(3))", "", "text", ()),
    ("var_text_nan", "@v", "DECLARE @v varchar(10) = 'NaN'; ", "text", ()),
    ("edge_text_nan", _edge("vc", "nan"), "", "text", ()), ("edge_text_exp", _edge("vc", "exp"), "", "text", ()),
    ("lit_text_pad", "' 12 '", "", "text", ()), ("lit_text_comma", "'1,000'", "", "text", ()),
    ("lit_text_dollar", "'$5'", "", "text", ()),
    ("lit_text_uid32", "'%s'" % UID32, "", "text", ()),
    ("cast_vc_uid32", "CAST('%s' AS varchar(32))" % UID32, "", "text", ()),
    ("var_text_uid32", "@v", "DECLARE @v varchar(40) = '%s'; " % UID32, "text", ()),
    ("lit_text_uid_brace32", "'{%s}'" % UID32, "", "text", ()),
    ("lit_text_uid_hyph4", "'6F96-19FF-8B86-D011-B42D-00C0-4FC9-64FF'", "", "text", ()),
    ("lit_text_uid_brace", "'{%s}'" % UID, "", "text", ()), ("lit_text_uid_trail", "'%s   '" % UID, "", "text", ()),
    ("lit_text_uid_lead", "'   %s'" % UID, "", "text", ()),
    ("lit_text_uid_long", "'0E984725-C51C-4BF4-9960-E1C80E27ABA0wrong'", "", "text", ()),
    ("edge_text_uid32", _edge("vc", "uid32"), "", "text", ()),
    ("lit_float_10005", "1.0005E0", "", "float", ()), ("edge_flt_10005", _edge("flt", "f10005"), "", "float", ()),
    ("seq_div", "1.0 / NEXT VALUE FOR seq_dml", "", "decimal", ("seq",)),
    ("rand_row_dtm", _random_edge("dtm"), "", "date", ("member:dtm",)),
    ("rand_row_dt2", _random_edge("dt2"), "", "date", ("member:dt2",)),
]
SOURCES += EDGE_SOURCES
SOURCE_COLUMNS = "s_int, s_dec, s_mon, s_flt, s_bit, s_date, s_dtm, s_dt2, s_uid, s_vc"
ONE = "SELECT id, {c} AS v FROM w_matrix WHERE id = 1"
NEW = "SELECT id, {c} AS v FROM w_matrix WHERE id >= 9 ORDER BY id"
# (key, T-SQL with {t} the column and {v} the value, alias of the source row ({a}), check, VALUES only)
SYNTAXES = [
    ("upd", "UPDATE w_matrix SET {t} = {v} WHERE id = 1", "", ONE, False),
    ("ins_values", "INSERT INTO w_matrix (id, {t}) VALUES (9, {v})", "", NEW, True),
    ("ins_rows", "INSERT INTO w_matrix (id, {t}) VALUES (9, {v}), (10, {v})", "", NEW, True),
    ("ins_select", "INSERT INTO w_matrix (id, {t}) SELECT 9, {v} FROM w_matrix WHERE id = 1", "", NEW, False),
    ("ins_paren", "INSERT INTO w_matrix (id, {t}) (SELECT 9, {v} FROM w_matrix WHERE id = 1)", "", NEW, False),
    ("ins_union", "INSERT INTO w_matrix (id, {t}) SELECT 9, {v} FROM w_matrix WHERE id = 1 UNION ALL SELECT 10, {v} "
     "FROM w_matrix WHERE id = 1", "", NEW, False),
    ("mrg_update", "MERGE INTO w_matrix AS t USING (SELECT 1 AS id) AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET "
     "{t} = {v};", "t.", ONE, False),
    ("mrg_insert", "MERGE INTO w_matrix AS t USING (SELECT 9 AS id, %s FROM w_matrix WHERE id = 1) AS s ON t.id = s.id "
     "WHEN NOT MATCHED THEN INSERT (id, {t}) VALUES (s.id, {v});" % SOURCE_COLUMNS, "s.", NEW, False),
    ("mrg_source", "MERGE INTO w_matrix AS t USING (SELECT id, {v} AS v FROM w_matrix WHERE id = 1) AS s "
     "ON t.id = s.id "
     "WHEN MATCHED THEN UPDATE SET {t} = s.v;", "", ONE, False),
    ("mrg_values", "MERGE INTO w_matrix AS t USING (VALUES (1, {v})) AS s (id, v) ON t.id = s.id WHEN MATCHED THEN "
     "UPDATE SET {t} = s.v;", "", ONE, True),
    ("ins_select_star", "INSERT INTO w_matrix (id, {t}) SELECT x.*, {v} FROM (SELECT 9 AS k) AS x CROSS JOIN "
     "w_matrix AS r WHERE r.id = 1", "r.", NEW, False),
    ("ins_select_tstar", "INSERT INTO w_matrix (id, {t}) SELECT k.*, {v} FROM w_key AS k CROSS JOIN w_matrix AS r "
     "WHERE r.id = 1", "r.", NEW, False),
    ("ins_star_derived", "INSERT INTO w_matrix (id, {t}) SELECT * FROM (SELECT 9 AS id, {v_as} FROM w_matrix AS r "
     "WHERE r.id = 1) AS s", "r.", NEW, False),
    ("ins_union_star", "INSERT INTO w_matrix (id, {t}) SELECT 9, {v} FROM w_matrix AS r WHERE r.id = 1 UNION ALL "
     "SELECT x.*, {v} FROM (SELECT 10 AS k) AS x CROSS JOIN w_matrix AS r WHERE r.id = 1", "r.", NEW, False),
    ("ins_cte_star", "WITH c AS (SELECT 9 AS id, {v_as} FROM w_matrix AS r WHERE r.id = 1) INSERT INTO w_matrix (id, "
     "{t}) SELECT * FROM c", "r.", NEW, False),
    ("ins_wide_star", "INSERT INTO w_matrix (id, s_vc, {t}) SELECT x.*, {v} FROM (SELECT 9 AS k, 'a' AS c) AS x CROSS "
     "JOIN w_matrix AS r WHERE r.id = 1", "r.", NEW, False),
    ("ins_cte_source", "WITH c AS (SELECT 9 AS id, {v_as} FROM w_matrix AS r WHERE r.id = 1) INSERT INTO w_matrix (id, "
     "{t}) SELECT id, {v_names} FROM c", "r.", NEW, False),
    ("upd_from_join", "UPDATE m SET {t} = {v} FROM w_matrix AS m JOIN w_matrix AS r ON r.id = m.id WHERE m.id = 1",
     "r.", ONE, False),
    ("upd_cte", "WITH c AS (SELECT id, {t} FROM w_matrix) UPDATE c SET {t} = {v} WHERE id = 1", "", ONE, True),
    ("mrg_by_source", "MERGE INTO w_matrix AS t USING (SELECT 1 AS id) AS s ON t.id = s.id WHEN NOT MATCHED BY SOURCE "
     "AND t.id = 2 THEN UPDATE SET {t} = {v};", "t.", "SELECT id, {c} AS v FROM w_matrix WHERE id = 2", False),
    ("ins_top_by_id", "INSERT INTO w_matrix (id, {t}) SELECT TOP 1 9, {v} FROM w_matrix AS r WHERE r.id <= 2 ORDER BY "
     "r.id", "r.", NEW, False),
    ("ins_rows_seq", "INSERT INTO w_bag (t_bi, {t}) VALUES (NEXT VALUE FOR seq_dml, {v}), (NEXT VALUE FOR seq_dml, 1), "
     "(NEXT VALUE FOR seq_dml, 0), (NEXT VALUE FOR seq_dml, 1)", "", "SELECT {c} AS v FROM w_bag ORDER BY 1", True),
    ("upd_fold", "UPDATE w_matrix SET {t} = {v} WHERE id = 1 AND REPLICATE(CONCAT(NEWID(), NEWID(), NEWID()), -1) IS "
     "NULL", "", ONE, False),
]
STAR_SOURCES = ("text_dmy", "text_999", "lit_dec", "lit_float", "col_dec", "case", "lit_datetime", "col_datetime",
                "lit_int", "lit_text_uid", "lit_date", "col_date")
TYPE_TARGETS = ("vc40", "nvc40", "ch10")
BIT_TARGETS = ("int", "mon", "dec", "flt", "ti", "bit", "vc40")
PAIRS = [
    ("si_int", "CAST(1 AS smallint)", "CAST(100000 AS int)", "", ("both",), "types", TYPE_TARGETS),
    ("ti_int", "CAST(1 AS tinyint)", "CAST(100000 AS int)", "", ("both",), "types", TYPE_TARGETS),
    ("int_bi", "CAST(1 AS int)", "CAST(30000000000 AS bigint)", "", ("both",), "types", TYPE_TARGETS),
    ("smon_mon", "CAST(1 AS smallmoney)", "CAST(1000000 AS money)", "", ("both",), "types", TYPE_TARGETS),
    ("real_flt", "CAST(1.5 AS real)", "CAST(0.1 AS float)", "", ("both",), "types", TYPE_TARGETS),
    ("date_dtm", "CAST('2024-02-29' AS date)", "CAST('2024-02-29 13:45:10' AS datetime)", "", ("both",), "types",
     TYPE_TARGETS),
    ("dtm_dt2", "CAST('2024-02-29 13:45:10' AS datetime)", "CAST('2024-02-29 13:45:10.1234567' AS datetime2)", "",
     ("both",), "types", TYPE_TARGETS),
    ("dtm_dt2_0", "CAST('2024-02-29 13:45:10.123' AS datetime)", "CAST('2024-02-29 13:45:10' AS datetime2(0))", "",
     ("both",), "types", TYPE_TARGETS),
    ("col_date_dtm", "{a}s_date", "{a}s_dtm", "", ("both", "col"), "types", TYPE_TARGETS),
    ("col_dtm_dt2", "{a}s_dtm", "{a}s_dt2", "", ("both", "col"), "types", TYPE_TARGETS),
    ("col_si_int", "{a}s_si", "{a}s_int", "", ("both", "col"), "types", TYPE_TARGETS),
    ("text_date_mix", "'2030-05-01'", "CAST('2030-06-01' AS date)", "SET DATEFORMAT dmy; ", ("both",), "types",
     ("dtm", "dt2", "vc40")),
    ("int_100k", "100000", "200000", "", (), "collide", ("vc5", "nvc5", "vc40")),
    ("dec_12_17", "1.2", "1.7", "", (), "collide", ("int", "ti", "vc40")),
    ("int_1_2", "1", "2", "", (), "collide", ("bit", "vc40")),
    ("money_pair", "@a", "@b", "DECLARE @a money = 1234.5678; DECLARE @b money = 1234.5691; ", (), "collide",
     ("vc40", "int")),
    ("float_pair", "1234567E0", "1234568E0", "", (), "collide", ("vc40", "int")),
    ("dtm_minute", "CAST('2024-02-29 13:45:10' AS datetime)", "CAST('2024-02-29 13:45:20' AS datetime)", "", (),
     "collide", ("vc40", "date")),
    ("text_date_pair", "'2030-05-01'", "'2030-05-01 00:00'", "SET DATEFORMAT dmy; ", (), "collide",
     ("dtm", "date", "dt2")),
    ("int_9_10", "9", "10", "", (), "collide", ("vc5", "vc40")),
    ("dec_9_10", "9.00", "10.00", "", (), "collide", ("vc40", "int")),
    ("time_var_pair", "@v", "@v", "DECLARE @v time = '13:45:10'; ", (), "collide", ("vc40", "ch10", "dt2")),
    ("dec38_scale", "CAST(1.11 AS decimal(38,2))", "CAST(1.1 AS decimal(38,1))", "", ("both",), "collide",
     ("vc40", "int", "dec")),
    ("dec38_int", "CAST(1.4 AS decimal(38,1))", "CAST(1 AS decimal(38,0))", "", (), "collide", ("int",)),
    ("dec38_round", "CAST(1.5 AS decimal(38,1))", "CAST(7 AS decimal(38,0))", "", ("both",), "types",
     ("int", "dec", "vc40")),
    ("dec32_round", "CAST(1.5 AS decimal(3,2))", "CAST(7 AS decimal(38,0))", "", ("both",), "types", ("dec",)),
    ("lbl_int", "9", "10", "", (), "label", ("vc40",)),
    ("lbl_dec", "9.00", "10.00", "", (), "label", ("vc40",)),
    ("null_27", "2.7", "3.2", "", (), "nulls", ("int", "dec", "mon", "bit", "vc5", "vc40")),
    ("bit_ti", "CAST(1 AS bit)", "CAST(2 AS tinyint)", "", ("both",), "types", BIT_TARGETS),
    ("bit_si", "CAST(1 AS bit)", "CAST(2 AS smallint)", "", ("both",), "types", BIT_TARGETS),
    ("bit_int", "CAST(1 AS bit)", "CAST(2 AS int)", "", ("both",), "types", BIT_TARGETS),
    ("bit_bi", "CAST(1 AS bit)", "CAST(2 AS bigint)", "", ("both",), "types", BIT_TARGETS),
    ("bit_dec", "CAST(1 AS bit)", "CAST(2.5 AS decimal(5,1))", "", ("both",), "types", BIT_TARGETS),
    ("bit_mon", "CAST(1 AS bit)", "CAST(2.5 AS money)", "", ("both",), "types", BIT_TARGETS),
    ("bit_flt", "CAST(1 AS bit)", "CAST(2.5 AS float)", "", ("both",), "types", BIT_TARGETS),
    ("bit_real", "CAST(1 AS bit)", "CAST(2.5 AS real)", "", ("both",), "types", BIT_TARGETS),
    ("col_bit_int", "{a}s_bit", "{a}s_int", "", ("both", "col"), "types", BIT_TARGETS),
    ("col_bit_ti", "{a}s_bit", "{a}s_ti", "", ("both", "col"), "types", BIT_TARGETS),
    ("col_bit_mon", "{a}s_bit", "{a}s_mon", "", ("both", "col"), "types", BIT_TARGETS),
    ("col_bit_dec", "{a}s_bit", "{a}s_dec", "", ("both", "col"), "types", BIT_TARGETS),
    ("txt_case", "'abc'", "'ABC'", "", ("ci",), "collide", ("vc40", "vc5", "nvc40", "ch10")),
    ("txt_blank", "'ab'", "'ab '", "", ("ci",), "collide", ("vc40", "vc5", "ch10")),
    ("txt_order", "'apple'", "'Banana'", "", ("ci",), "collide", ("vc40",)),
    ("col_txt_blank", "{a}s_vc", "'17 '", "", ("ci", "col"), "collide", ("vc40", "vc5")),
    ("dec38_20_seq", "CAST(0.12345678901234567895 AS decimal(38,20))", "NEXT VALUE FOR seq_dml", "", ("both", "seq"),
     "types", ("vc40",)),
]
PAIR_ONLY = {"dec38_20_seq": ("ins_rows2",)}
BRANCH = "SELECT {v} FROM w_matrix AS r WHERE r.id = 1"
BAG = "SELECT {c} FROM w_bag ORDER BY 1"
PAIRED = "SELECT {v} AS v FROM w_matrix AS r WHERE r.id = 1 UNION ALL SELECT {w} FROM w_matrix AS r WHERE r.id = 1"
NULLS_CHECK = "SELECT {c}, CASE WHEN t_si IS NULL AND t_date IS NULL THEN 'null' ELSE 'set' END AS n FROM w_bag ORDER BY 1"
PAIR_SYNTAXES = [
    ("ins_union_distinct", "INSERT INTO w_bag ({t}) %s UNION %s" % (BRANCH, BRANCH.replace("{v}", "{w}")), "r.", BAG,
     False, "collide"),
    ("ins_intersect", "INSERT INTO w_bag ({t}) %s INTERSECT %s" % (BRANCH, BRANCH.replace("{v}", "{w}")), "r.", BAG,
     False, "collide"),
    ("ins_except", "INSERT INTO w_bag ({t}) %s EXCEPT %s" % (BRANCH, BRANCH.replace("{v}", "{w}")), "r.", BAG,
     False, "collide"),
    ("ins_distinct", "INSERT INTO w_bag ({t}) SELECT DISTINCT x.v FROM (%s) AS x" % PAIRED, "r.", BAG, False,
     "collide"),
    ("ins_top_alias", "INSERT INTO w_bag ({t}) SELECT TOP 1 x.v AS k FROM (%s) AS x ORDER BY k" % PAIRED, "r.", BAG,
     False, "collide"),
    ("ins_top_ordinal", "INSERT INTO w_bag ({t}) SELECT TOP 1 x.v FROM (%s) AS x ORDER BY 1" % PAIRED, "r.", BAG,
     False, "collide"),
    ("ins_rows2", "INSERT INTO w_bag ({t}) VALUES ({v}), ({w})", "", BAG, True, "types"),
    ("ins_union2", "INSERT INTO w_bag ({t}) %s UNION ALL %s" % (BRANCH, BRANCH.replace("{v}", "{w}")), "r.", BAG,
     False, "types"),
    ("mrg_values2", "MERGE INTO w_matrix AS t USING (VALUES (2, {v}), (3, {w})) AS s (id, v) ON t.id = s.id WHEN "
     "MATCHED THEN UPDATE SET {t} = s.v;", "", "SELECT id, {c} FROM w_matrix WHERE id IN (2, 3) ORDER BY id", True,
     "types"),
    ("ins_top_label_key", "INSERT INTO w_bag ({t}) SELECT TOP 1 x.v FROM (SELECT {v} AS v, 2 AS w1_ FROM w_matrix AS r "
     "WHERE r.id = 1 UNION ALL SELECT {w}, 1 FROM w_matrix AS r WHERE r.id = 1) AS x ORDER BY w1_", "r.", BAG, False,
     "label"),
    ("ins_top_label_expr", "INSERT INTO w_bag ({t}) SELECT TOP 1 -x.w1_ FROM (SELECT {v} AS w1_ FROM w_matrix AS r "
     "WHERE r.id = 1 UNION ALL SELECT {w} FROM w_matrix AS r WHERE r.id = 1) AS x ORDER BY w1_", "r.", BAG, False,
     "label"),
    ("ins_top_label_swap", "INSERT INTO w_bag ({t}, t_vc5) SELECT TOP 1 x.w2_, x.w1_ FROM (SELECT {v} AS w1_, {w} AS "
     "w2_ FROM w_matrix AS r WHERE r.id = 1 UNION ALL SELECT {w}, {v} FROM w_matrix AS r WHERE r.id = 1) AS x ORDER "
     "BY w1_", "r.", "SELECT {c}, t_vc5 FROM w_bag ORDER BY 1", False, "label"),
    ("ins_top_collist", "INSERT INTO w_bag ({t}) SELECT d.v FROM (SELECT TOP 1 -x.v FROM (%s) AS x ORDER BY v) AS d(v)"
     % PAIRED, "r.", BAG, False, "label"),
    ("ins_null_order_alias", "INSERT INTO w_bag (t_si, t_date, {t}) SELECT NULL AS a, NULL AS d, {v} AS b FROM w_matrix "
     "AS r WHERE r.id = 1 ORDER BY b", "r.", NULLS_CHECK, False, "nulls"),
    ("ins_null_order_ordinal", "INSERT INTO w_bag (t_si, t_date, {t}) SELECT NULL, NULL, {v} FROM w_matrix AS r WHERE "
     "r.id = 1 ORDER BY 3", "r.", NULLS_CHECK, False, "nulls"),
    ("ins_null_top_alias", "INSERT INTO w_bag (t_si, t_date, {t}) SELECT TOP 1 NULL, NULL, x.v AS k FROM (SELECT {v} AS "
     "v FROM w_matrix AS r WHERE r.id = 1) AS x ORDER BY k", "r.", NULLS_CHECK, False, "nulls"),
    ("ins_null_distinct", "INSERT INTO w_bag (t_si, t_date, {t}) SELECT DISTINCT NULL, NULL, {v} FROM w_matrix AS r "
     "WHERE r.id = 1", "r.", NULLS_CHECK, False, "nulls"),
    ("ins_null_union", "INSERT INTO w_bag (t_si, t_date, {t}) SELECT NULL, NULL, {v} FROM w_matrix AS r WHERE r.id = 1 "
     "UNION SELECT NULL, NULL, {w} FROM w_matrix AS r WHERE r.id = 1", "r.", NULLS_CHECK, False, "nulls"),
]
ONLY = {
    "isnull_ti_si": (("upd", "ins_select", "mrg_source"), ("int", "ti", "vc40")),
    "lag_ti_si": (("ins_select", "ins_paren"), ("int", "bi", "vc40")),
    "isnull_int_bit_bi": (("upd", "ins_select", "mrg_source"), ("int", "bi", "vc40")),
}
RANDOM_SYNTAXES = ("upd", "ins_values", "ins_rows", "ins_select", "ins_paren", "ins_union", "mrg_update", "mrg_insert",
                   "mrg_source", "mrg_values", "ins_rows_seq", "upd_fold")
ONLY.update({"rand": (RANDOM_SYNTAXES, ("ti", "si", "int", "bi", "bit", "vc5", "flt")),
             "rand_row": (RANDOM_SYNTAXES, ("ti", "si", "int", "bi", "bit"))})
ONLY.update({key: (("upd", "ins_select", "mrg_update", "mrg_insert"), ("int", "vc40", "dec"))
             for key in ("chain_int_40", "chain_dec_40")})
ONLY_SOURCES = {syntax: STAR_SOURCES for syntax in ("ins_select_star", "ins_select_tstar", "ins_star_derived",
                                                     "ins_union_star", "ins_cte_star", "ins_wide_star",
                                                     "ins_cte_source", "upd_from_join", "upd_cte", "mrg_by_source",
                                                     "ins_top_by_id")}
ONLY_SOURCES["ins_rows_seq"] = ("rand", "rand_row", "lit_int", "lit_dec")
ONLY_SOURCES["upd_fold"] = ("rand", "rand_row")
ONLY["upd_fold"] = (("upd_fold",), ("ti", "si", "int", "bit"))
ONLY["seq"] = (("upd", "ins_values", "ins_select"), ("ti", "si", "int", "bi", "vc5"))
ONLY.update({key: (("upd", "ins_select", "mrg_update", "mrg_insert"), ("vc40",)) for key in ("chain_text_80", "csv_40")})
ONLY["ins_rows_seq"] = (("ins_rows_seq",), ("ti", "si", "int", "bit", "vc5", "flt"))
EDGE_SYNTAXES = ("upd", "ins_values", "ins_rows", "ins_select", "ins_paren", "ins_union", "mrg_update", "mrg_insert",
                 "mrg_source", "mrg_values", "upd_from_join", "upd_cte", "ins_cte_source")
EDGE_TARGETS = {
    ("lit_text_ovf", "cast_text_ovf", "var_text_ovf", "edge_text_ovf", "lit_text_neg"): ("ti",),
    ("lit_text_si_over",): ("si",), ("lit_text_big",): ("int",), ("lit_text_bi_over",): ("bi",),
    ("lit_money_over", "lit_text_money_over", "cast_text_money_over", "lit_dec_money_round", "edge_bi_money_over",
     "edge_d38_money_over"): ("mon",),
    ("lit_text_nan", "lit_text_inf", "lit_text_exp", "cast_text_nan", "var_text_nan", "edge_text_nan", "edge_text_exp",
     "lit_text_pad", "lit_text_comma", "lit_text_dollar"): ("dec", "mon", "flt", "int", "bit"),
    ("lit_text_uid32", "cast_vc_uid32", "var_text_uid32", "lit_text_uid_brace32", "lit_text_uid_hyph4",
     "lit_text_uid_brace", "lit_text_uid_trail", "lit_text_uid_lead", "lit_text_uid_long", "edge_text_uid32"): ("uid",),
    ("lit_float_10005", "edge_flt_10005"): ("dec", "mon", "int", "vc40"),
}
for keys, targets in EDGE_TARGETS.items():
    ONLY.update({key: (EDGE_SYNTAXES, targets) for key in keys})
ONLY["seq_div"] = (("upd", "ins_values", "ins_select", "mrg_update"), ("vc40", "dec"))
ONLY["rand_row_dtm"] = (RANDOM_SYNTAXES, ("dt2",))
ONLY["rand_row_dt2"] = (RANDOM_SYNTAXES, ("dtm",))
EDGE_KEYS = tuple(key for keys in EDGE_TARGETS for key in keys)
for syntax in ("upd_from_join", "upd_cte", "ins_cte_source"):
    ONLY_SOURCES[syntax] = ONLY_SOURCES[syntax] + EDGE_KEYS
DATE_FAMILIES = ("date", "time")
PER_CELL = ("ins_rows_seq",)
SYNTAX = {row[0]: row for row in SYNTAXES}
SOURCE = {row[0]: row for row in SOURCES}
TARGET = {row[0]: row for row in TARGETS}
PAIR = {row[0]: row for row in PAIRS}
PAIR_SYNTAX = {row[0]: row for row in PAIR_SYNTAXES}
NEEDS = {"dates": "needs D3/D4: the SQL Server text and conversions of a date or time "
                  "value",
         "expr": "needs E3: a money literal is money"}
# a datetime2 value with 7 fraction digits into a date column: the 7th digit rounds in SQL Server; the dates rules
# (L01, P3) keep 6 digits on PostgreSQL (pg_precision); a datetime value (1/300 s ticks) into datetime2: SQL Server
# shows the tick (.123 is .123333), the targets keep .123: marked "dates" too


COLUMN_TYPE = {row[1]: row[2] for row in TARGETS}


def _shown(column, family, flags, n=""):
    """The check item of a column: the value (a uniqueidentifier by its lower-case text, whose case the engines keep
    differently); for a value that is not repeatable its text length (and the case of a uniqueidentifier). A random
    value is shown as set or NULL, a random row of w_edge (flag member:<key>) by its membership in the converted rows
    that the random choice reads, a text that SQL Server compares without case and trailing blanks (flag ci) by
    ``UPPER(RTRIM(..))``; a sequence value (flag seq) by its value."""
    text = "CAST(%s AS varchar(60))" % column
    member = next((f.split(":", 1)[1] for f in flags if f.startswith("member:")), None)
    if member is not None:
        rows = (FIXTURE.W_EDGE_ID[(member, "v1")], FIXTURE.W_EDGE_ID[(member, "v2")])
        return ("CASE WHEN %s IN (SELECT CAST(e.%s AS %s) FROM w_edge AS e WHERE e.id IN (%d, %d)) THEN 'member' "
                "ELSE 'other' END AS n%s" % ((column, FIXTURE.W_EDGE_COLUMN[member][1], COLUMN_TYPE[column]) + rows
                                             + (n,)))
    if "ci" in flags:
        return "UPPER(RTRIM(%s)) AS v%s" % (column, n)
    if "random" in flags:
        return "CASE WHEN %s IS NULL THEN 'null' ELSE 'set' END AS n%s" % (column, n)
    if "clock" in flags or "newid" in flags:
        item = "LEN(%s) AS n%s" % (text, n)
        if "newid" in flags:
            item += ", CASE WHEN %s = UPPER(%s) COLLATE Latin1_General_BIN THEN 'U' ELSE 'L' END AS c%s" % (
                text, text, n)
        return item
    if family == "uuid":
        return "LOWER(CAST(%s AS varchar(36))) AS v%s" % (column, n)
    return "%s AS v%s" % (column, n)


def statement(syntax, source, columns):
    """The T-SQL and the check of ``syntax`` writing the value of ``source`` into ``columns`` [(column, family)]."""
    _, template, alias, check, _ = SYNTAX[syntax]
    _, value, declare, _, flags = SOURCE[source]
    v = value.replace("{a}", alias)
    names = [c for c, _ in columns]
    sets = ", ".join("%s = %s" % (c, v) for c in names)
    text = template.replace("{t} = {v}", sets).replace("{t} = s.v", ", ".join("%s = s.v" % c for c in names))
    text = text.replace("{t}", ", ".join(names))
    text = text.replace("{v_as}", ", ".join("%s AS v%d" % (v, i) for i in range(1, len(names) + 1)))
    text = text.replace("{v_names}", ", ".join("v%d" % i for i in range(1, len(names) + 1)))
    text = text.replace("{v}", v if syntax in ("mrg_source", "mrg_values") else ", ".join([v] * len(names)))
    single = len(columns) == 1
    items = ", ".join(_shown(c, f, flags, "" if single else str(i)) for i, (c, f) in enumerate(columns, 1))
    return declare + text, check.replace("{c} AS v", items)


def pair_statement(syntax, pair, columns, swap=False):
    """The T-SQL and the check of the pair ``syntax`` writing the two values of ``pair`` (swapped: the second value
    first) into ``columns`` [(column, family)]."""
    _, template, alias, check, _, _ = PAIR_SYNTAX[syntax]
    _, first, second, declare, flags, _, _ = PAIR[pair]
    v, w = (second, first) if swap else (first, second)
    v, w = v.replace("{a}", alias), w.replace("{a}", alias)
    names = [c for c, _ in columns]
    text = template.replace("{t} = s.v", ", ".join("%s = s.v" % c for c in names)).replace("{t}", ", ".join(names))
    if syntax == "mrg_values2":
        text = text.replace("{v}", v).replace("{w}", w)
    else:
        text = text.replace("{v}", ", ".join([v] * len(names))).replace("{w}", ", ".join([w] * len(names)))
    items = ", ".join(_shown(c, f, flags, "" if len(columns) == 1 else str(i)) for i, (c, f) in enumerate(columns, 1))
    return declare + text, check.replace("{c}", items)


def pair_cells():
    out = []
    for syntax, _, _, check, values_only, group in PAIR_SYNTAXES:
        for pair, _, _, _, flags, pair_group, targets in PAIRS:
            if pair_group != group or (values_only and "col" in flags) or (
                    pair in PAIR_ONLY and syntax not in PAIR_ONLY[pair]):
                continue
            for swap in ((False, True) if "both" in flags else (False,)):
                key = pair + ("_swap" if swap else "")
                for target in targets:
                    _, column, tsql_type, target_family = TARGET[target]
                    tsql, chk = pair_statement(syntax, pair, [(column, target_family)], swap)
                    out.append({"id": "%s_%s_%s" % (syntax, key, target), "syntax": syntax, "source": key,
                                "pair": pair, "swap": swap, "target": target, "type": tsql_type, "tsql": tsql,
                                "check": chk, "dates": False, "needs": None, "ordered": True})
    return out



DECOY = {"text": "t_int", "int": "t_vc40", "decimal": "t_int", "money": "t_int", "float": "t_int", "bit": "t_vc40",
         "date": "t_vc40", "uuid": "t_int"}
SHADOW_SYNTAXES = [
    ("upd_cte_table", "WITH w_bag AS (SELECT id, {t} AS {d} FROM w_matrix) UPDATE w_bag SET {d} = {v} WHERE id = 1", "",
     ONE, True),
    ("upd_cte_alias", "WITH x AS (SELECT id, {t} AS {d} FROM w_matrix) UPDATE x SET {d} = {v} WHERE id = 1", "", ONE,
     True),
    ("mrg_using_table", "WITH w_bag AS (SELECT {v} AS {d} FROM w_matrix AS r WHERE r.id = 1) MERGE INTO w_matrix AS t "
     "USING w_bag AS s ON t.id = 1 WHEN MATCHED THEN UPDATE SET {t} = s.{d};", "r.", ONE, False),
    ("upd_from_table", "WITH w_bag AS (SELECT {v} AS {d} FROM w_matrix AS r WHERE r.id = 1) UPDATE m SET {t} = s.{d} "
     "FROM w_matrix AS m CROSS JOIN w_bag AS s WHERE m.id = 1", "r.", ONE, False),
    ("ins_select_table", "WITH w_key AS (SELECT {v} AS id FROM w_matrix AS r WHERE r.id = 1) INSERT INTO w_matrix (id, "
     "{t}) SELECT 9, k.id FROM w_key AS k", "r.", NEW, False),
    ("ins_select_bare", "WITH w_key AS (SELECT {v} AS id FROM w_matrix AS r WHERE r.id = 1) INSERT INTO w_matrix (id, "
     "{t}) SELECT 9, id FROM w_key", "r.", NEW, False),
]
SHADOW_SOURCES = ("lit_dec", "lit_float", "col_dec", "lit_int", "lit_text_num", "lit_date", "lit_datetime",
                  "col_datetime", "lit_text_uid")
SHADOW_CHECK = "SELECT id FROM w_pg ORDER BY id"
SHADOW_WRITES = [
    ("del_table", "WITH w_bag AS (SELECT id, code AS t_int FROM w_pg) DELETE FROM w_bag WHERE t_int = 'ab'",
     SHADOW_CHECK),
    ("del_alias", "WITH x AS (SELECT id, code AS name FROM w_pg) DELETE FROM x WHERE name = 'ab'", SHADOW_CHECK),
    ("mrg_using_source", "WITH m_source AS (SELECT id, qty * 1.5 AS qty FROM dbo.m_source) MERGE m_target AS t USING "
     "m_source AS s ON t.id = s.id WHEN MATCHED THEN UPDATE SET t.qty = s.qty;",
     "SELECT id, qty FROM m_target ORDER BY id"),
]


def _branch(name):
    return "SELECT {%s} FROM w_matrix AS r WHERE r.id = 1" % name


TRIPLE_SYNTAXES = [
    ("ins_nest_union", "INSERT INTO w_bag ({t}) %s UNION ALL (%s UNION %s)" % (_branch("u"), _branch("v"),
                                                                             _branch("w")), "r.", BAG),
    ("ins_nest_except", "INSERT INTO w_bag ({t}) %s UNION ALL (%s EXCEPT %s)" % (_branch("u"), _branch("v"),
                                                                               _branch("w")), "r.", BAG),
    ("ins_nest_intersect", "INSERT INTO w_bag ({t}) %s UNION ALL (%s INTERSECT %s)" % (_branch("u"), _branch("v"),
                                                                                     _branch("w")), "r.", BAG),
    ("ins_nest_union_all", "INSERT INTO w_bag ({t}) %s UNION (%s UNION ALL %s)" % (_branch("u"), _branch("v"),
                                                                                 _branch("w")), "r.", BAG),
    ("ins_chain_union", "INSERT INTO w_bag ({t}) %s UNION %s UNION ALL %s" % (_branch("v"), _branch("w"),
                                                                            _branch("u")), "r.", BAG),
    ("ins_chain_intersect", "INSERT INTO w_bag ({t}) %s UNION ALL %s INTERSECT %s" % (_branch("u"), _branch("v"),
                                                                                    _branch("w")), "r.", BAG),
    ("ins_nest_derived", "INSERT INTO w_bag ({t}) SELECT x.v FROM (SELECT {u} AS v FROM w_matrix AS r WHERE r.id = 1 "
     "UNION ALL (%s UNION %s)) AS x" % (_branch("v"), _branch("w")), "r.", BAG),
]
TRIPLES = [
    ("dec38_nest", "CAST(0 AS decimal(38,0))", "CAST(1.11 AS decimal(38,2))", "CAST(1.2 AS decimal(38,1))", "", (),
     ("dec", "int", "vc40")),
    ("dec12_nest", "CAST(0 AS decimal(38,0))", "CAST(1.11 AS decimal(12,2))", "CAST(1.12 AS decimal(12,2))", "", (),
     ("dec", "int", "vc40")),
    ("dec38_dround", "CAST(0 AS decimal(38,0))", "CAST(1.45 AS decimal(38,2))", "CAST(1.2 AS decimal(38,1))", "", (),
     ("dec", "int", "vc40")),
    ("txt_int_nest", "2", "'1'", "'01'", "", (), ("dec", "int", "vc40")),
    ("dtm_dt2_nest", "CAST('2024-02-29 13:45:10.123' AS datetime)", "CAST('2024-02-29 13:45:10.1234567' AS datetime2)",
     "CAST('2024-02-29 13:45:10.1231' AS datetime2(4))", "", (), ("dt2", "vc40")),
    ("mon_dec_nest", "CAST(1 AS money)", "CAST(1.00004 AS decimal(10,5))", "CAST(1.00001 AS decimal(10,5))", "", (),
     ("mon", "dec", "vc40")),
    ("txt_case_nest", "'b'", "'abc'", "'ABC'", "", ("ci",), ("vc40", "vc5", "ch10")),
]
PG_CHECK = ("SELECT COUNT(*) AS n, MIN(UPPER(RTRIM(code))) AS c, MIN(UPPER(RTRIM(name))) AS lo, "
            "MAX(UPPER(RTRIM(name))) AS hi FROM w_rpbag")
PG_WRITES = [
    ("distinct", "INSERT INTO w_rpbag (code, name) SELECT DISTINCT code, name FROM w_pg WHERE id <= 3"),
    ("union", "INSERT INTO w_rpbag (code, name) SELECT code, name FROM w_pg WHERE id = 1 UNION SELECT code, name FROM "
     "w_pg WHERE id = 2"),
    ("intersect", "INSERT INTO w_rpbag (code, name) SELECT code, name FROM w_pg WHERE id = 1 INTERSECT SELECT code, "
     "name FROM w_pg WHERE id = 3"),
    ("except", "INSERT INTO w_rpbag (code, name) SELECT code, name FROM w_pg WHERE id = 1 EXCEPT SELECT code, name "
     "FROM w_pg WHERE id = 2"),
    ("top_order", "INSERT INTO w_rpbag (code, name) SELECT TOP 1 code, name FROM w_pg WHERE id >= 4 ORDER BY name"),
    ("top_ordinal", "INSERT INTO w_rpbag (code, name) SELECT TOP 1 code, name FROM w_pg WHERE id >= 4 ORDER BY 2"),
    ("top_desc", "INSERT INTO w_rpbag (code, name) SELECT TOP 1 code, name FROM w_pg WHERE id >= 4 ORDER BY name DESC"),
    ("group", "INSERT INTO w_rpbag (code, name) SELECT MIN(code), name FROM w_pg WHERE id <= 3 GROUP BY name"),
    ("distinct_top", "INSERT INTO w_rpbag (code, name) SELECT DISTINCT TOP 2 code, name FROM w_pg ORDER BY name"),
]
BAG_TWO = "SELECT t_int, t_bi FROM w_bag ORDER BY 1"
BAG_VC40 = "SELECT t_vc40 FROM w_bag ORDER BY 1"
BAG_VC40_INT = "SELECT t_vc40, t_int FROM w_bag ORDER BY 1"
BAG_CI = "SELECT COUNT(*) AS n, MAX(UPPER(RTRIM(t_vc40))) AS m FROM w_bag"
EXTRA_WRITES = [
    ("star", "values_bracket", "INSERT INTO w_bag (t_vc40) SELECT * FROM (VALUES (0.50)) AS v([Price])",
     "SELECT t_vc40 FROM w_bag ORDER BY 1"),
    ("star", "values_bracket_text", "INSERT INTO w_bag (t_vc40) SELECT * FROM (VALUES ('a')) AS v([Price])",
     "SELECT t_vc40 FROM w_bag ORDER BY 1"),
    ("star", "values_bracket_ref", "INSERT INTO w_bag (t_vc40) SELECT v.Price FROM (VALUES (0.50)) AS v([Price])",
     "SELECT t_vc40 FROM w_bag ORDER BY 1"),
    ("seq2", "upd_two", "UPDATE w_matrix SET t_int = NEXT VALUE FOR seq_dml, t_bi = NEXT VALUE FOR seq_dml WHERE "
     "id = 1", "SELECT id, t_int, t_bi FROM w_matrix WHERE id = 1"),
    ("seq2", "ins_values_two", "INSERT INTO w_bag (t_int, t_bi) VALUES (NEXT VALUE FOR seq_dml, NEXT VALUE FOR "
     "seq_dml)", BAG_TWO),
    ("seq2", "ins_select_two", "INSERT INTO w_bag (t_int, t_bi) SELECT NEXT VALUE FOR seq_dml, NEXT VALUE FOR seq_dml",
     BAG_TWO),
    ("seq2", "mrg_two", "MERGE INTO w_matrix AS t USING (SELECT 1 AS id) AS s ON t.id = s.id WHEN MATCHED THEN UPDATE "
     "SET t_int = NEXT VALUE FOR seq_dml, t_bi = NEXT VALUE FOR seq_dml;", "SELECT id, t_int, t_bi FROM w_matrix WHERE "
     "id = 1"),
    ("deep", "rows1000", "INSERT INTO w_bag (t_int, t_vc40) VALUES %s" % ", ".join(
        "(%d, 'v%d')" % (n, n) for n in range(1000)), "SELECT COUNT(*) AS n, SUM(t_int) AS s, MAX(t_vc40) AS m FROM "
     "w_bag"),
    ("deep", "union1000", "INSERT INTO w_bag (t_int) %s" % " UNION ALL ".join("SELECT %d" % n for n in range(1000)),
     "SELECT COUNT(*) AS n, SUM(t_int) AS s FROM w_bag"),
    ("deep", "union1000x2", "INSERT INTO w_bag (t_int, t_vc40) %s" % " UNION ALL ".join(
        "SELECT %d, 'v%d'" % (n, n) for n in range(1000)), "SELECT COUNT(*) AS n, SUM(t_int) AS s, MAX(t_vc40) AS m "
     "FROM w_bag"),
    ("deep", "plus1000", "INSERT INTO w_bag (t_int) %s" % " UNION ALL ".join("SELECT '1' + 1" for _ in range(1000)),
     "SELECT COUNT(*) AS n, SUM(t_int) AS s FROM w_bag"),
    ("star", "values_qualified_star", "INSERT INTO w_bag (t_vc40) SELECT v.* FROM (VALUES ('a')) AS v([Price])",
     BAG_VC40),
    ("star", "values_two_unique", "INSERT INTO w_bag (t_vc40, t_int) SELECT * FROM (VALUES ('a')) AS v([Price]) "
     "CROSS JOIN (VALUES (1)) AS w([Qty])", BAG_VC40_INT),
    ("star", "values_two_same", "INSERT INTO w_bag (t_vc40, t_int) SELECT * FROM (VALUES ('a')) AS v([Price]) "
     "CROSS JOIN (VALUES (1)) AS w([Price])", BAG_VC40_INT),
    ("seqplace", "union", "INSERT INTO w_bag (t_int) SELECT NEXT VALUE FOR seq_dml UNION ALL SELECT 1",
     "SELECT t_int FROM w_bag ORDER BY 1"),
    ("seqplace", "derived_values", "INSERT INTO w_bag (t_int) SELECT d.v FROM (VALUES (NEXT VALUE FOR seq_dml), (1)) "
     "AS d(v)", "SELECT t_int FROM w_bag ORDER BY 1"),
    ("review", "case_text_dec", "INSERT INTO w_bag (t_dec) SELECT CASE WHEN r.id = 2 THEN r.s_dec ELSE "
     "e.e_vc END FROM w_matrix AS r JOIN w_edge AS e ON e.id = 107 WHERE r.id = 1", "SELECT t_dec FROM w_bag"),
    ("review", "coalesce_text_ti", "UPDATE w_matrix SET t_ti = COALESCE(t_ti, s_vc) WHERE id = 1",
     "SELECT t_ti FROM w_matrix WHERE id = 1"),
    ("review", "compare_text_dec", "INSERT INTO w_bag (t_int) SELECT COUNT(*) FROM w_edge AS e WHERE e.e_vc = 17",
     "SELECT t_int FROM w_bag"),
    ("review", "uid_compare", "INSERT INTO w_bag (t_int) SELECT COUNT(*) FROM w_matrix WHERE s_uid = "
     "'6f9619ff-8b86-d011-b42d-00c04fc964ff'", "SELECT t_int FROM w_bag"),
    ("review", "uid_suffix", "UPDATE w_matrix SET t_uid = '6F9619FF-8B86-D011-B42D-00C04FC964FFwrong' WHERE id = 1",
     "SELECT LOWER(CAST(t_uid AS varchar(36))) AS v FROM w_matrix WHERE id = 1"),
    ("review", "date_union_read", "INSERT INTO w_bag (t_vc40) SELECT CONVERT(varchar(40), d.v, 121) FROM (SELECT "
     "CAST('2024-06-30 23:59:58.997' AS datetime) AS v UNION ALL SELECT CAST('2024-01-01' AS datetime2(6))) AS d",
     BAG_VC40),
    ("review", "folded_float", "INSERT INTO w_bag (t_flt) SELECT 1 / (CAST('0' AS float) + 2)",
     "SELECT t_flt FROM w_bag"),
    ("review", "folded_dec38", "INSERT INTO w_bag (t_vc40) SELECT CAST(CAST('123456789012345678901234567890' AS "
     "decimal(30,0)) AS varchar(40))", BAG_VC40),
    ("seqplace", "distinct", "INSERT INTO w_bag (t_int) SELECT DISTINCT NEXT VALUE FOR seq_dml FROM w_matrix",
     "SELECT COUNT(*) AS n FROM w_bag"),
    ("seqplace", "order_top", "INSERT INTO w_bag (t_int) SELECT TOP 2 NEXT VALUE FOR seq_dml FROM w_matrix ORDER BY "
     "id", "SELECT COUNT(*) AS n FROM w_bag"),
    ("seqplace", "isnull", "INSERT INTO w_bag (t_int) SELECT ISNULL(NEXT VALUE FOR seq_dml, 0)",
     "SELECT COUNT(*) AS n FROM w_bag"),
    ("seqplace", "subquery", "UPDATE w_matrix SET t_int = (SELECT NEXT VALUE FOR seq_dml) WHERE id = 1",
     "SELECT COUNT(*) AS n FROM w_matrix WHERE t_int IS NOT NULL"),
    ("seqplace", "derived_select", "INSERT INTO w_bag (t_int) SELECT d.v FROM (SELECT NEXT VALUE FOR seq_dml AS v) "
     "AS d", "SELECT COUNT(*) AS n FROM w_bag"),
    ("seqplace", "merge_insert", "MERGE INTO w_bag AS t USING (SELECT 1 AS k) AS s ON 1 = 0 WHEN NOT MATCHED THEN "
     "INSERT (t_int) VALUES (NEXT VALUE FOR seq_dml);", "SELECT COUNT(*) AS n FROM w_bag"),
    ("seqplace", "merge_update", "MERGE INTO w_matrix AS t USING (SELECT 1 AS k) AS s ON t.id = s.k WHEN MATCHED THEN "
     "UPDATE SET t_int = NEXT VALUE FOR seq_dml;", "SELECT COUNT(*) AS n FROM w_matrix WHERE t_int IS NOT NULL"),
    ("seqplace", "update_where_subquery", "UPDATE w_matrix SET t_int = NEXT VALUE FOR seq_dml WHERE id IN (SELECT id "
     "FROM w_matrix WHERE id = 1)", "SELECT COUNT(*) AS n FROM w_matrix WHERE t_int IS NOT NULL"),
    ("char", "iif_else", "INSERT INTO w_bag (t_vc40) SELECT CASE WHEN r.id > 100 THEN r.s_vc ELSE IIF(r.id = 1, "
     "CAST(r.s_vc AS char(5)), CAST(r.s_vc AS char(10))) END + '|' FROM w_matrix AS r WHERE r.id = 1", BAG_VC40),
    ("char", "union_derived", "INSERT INTO w_bag (t_vc40) SELECT d.v + '|' FROM (SELECT CAST('a' AS char(5)) AS v "
     "UNION ALL SELECT CAST('b' AS char(10))) AS d", BAG_VC40),
    ("char", "union_varchar", "INSERT INTO w_bag (t_vc40) SELECT d.v + '|' FROM (SELECT CAST('a' AS char(5)) AS v "
     "UNION ALL SELECT CAST('b' AS varchar(10))) AS d", BAG_VC40),
    ("char", "into_vc40", "INSERT INTO w_bag (t_vc40) SELECT e.e_ch FROM w_edge AS e WHERE e.e_ch IS NOT NULL",
     BAG_VC40),
    ("char", "into_vc5", "INSERT INTO w_bag (t_vc5) SELECT CAST('abc' AS char(10))", "SELECT t_vc5 FROM w_bag"),
    ("char", "into_vc5_over", "INSERT INTO w_bag (t_vc5) SELECT CAST('abcdefg' AS char(10))", "SELECT t_vc5 FROM w_bag"),
    ("char", "upd_vc40", "UPDATE w_matrix SET t_vc40 = CAST(s_vc AS char(10)) WHERE id = 1",
     "SELECT t_vc40 FROM w_matrix WHERE id = 1"),
    ("char", "values_vc40", "INSERT INTO w_bag (t_vc40) VALUES (CAST('a' AS char(5))), ('bb')", BAG_VC40),
    ("char", "union_all_nvc40", "INSERT INTO w_bag (t_nvc40) SELECT CAST('a' AS char(5)) UNION ALL SELECT CAST('b' AS "
     "nvarchar(10))", "SELECT t_nvc40 FROM w_bag ORDER BY 1"),
    ("char", "union_char_vc40", "INSERT INTO w_bag (t_vc40) SELECT CAST('a' AS char(5)) UNION SELECT CAST('b' AS "
     "char(10))", BAG_VC40),
    ("char", "mrg_insert_vc40", "MERGE INTO w_bag AS t USING (SELECT CAST('q' AS char(4)) AS c) AS s ON 1 = 0 WHEN NOT "
     "MATCHED THEN INSERT (t_vc40) VALUES (s.c);", BAG_VC40),
    ("ci", "distinct_left", "INSERT INTO w_bag (t_vc40) SELECT DISTINCT LEFT(d.v, 2) FROM (VALUES ('Ab1'), ('ab2'), "
     "('AB3')) AS d(v)", BAG_CI),
    ("ci", "distinct_reverse", "INSERT INTO w_bag (t_vc40) SELECT DISTINCT REVERSE(d.v) FROM (VALUES ('aB'), ('Ab')) "
     "AS d(v)", BAG_CI),
    ("ci", "group_right", "INSERT INTO w_bag (t_vc40, t_int) SELECT RIGHT(d.v, 2), COUNT(*) FROM (VALUES ('xAb'), "
     "('yab'), ('zAB')) AS d(v) GROUP BY RIGHT(d.v, 2)", "SELECT COUNT(*) AS n, MAX(t_int) AS m FROM w_bag"),
    ("ci", "where_left", "INSERT INTO w_bag (t_int) SELECT COUNT(*) FROM (VALUES ('Abc'), ('aBd'), ('xyz')) AS d(v) "
     "WHERE LEFT(d.v, 2) = 'ab'", "SELECT t_int FROM w_bag ORDER BY 1"),
    ("greatest", "null_arg", "INSERT INTO w_bag (t_int, t_bi) SELECT GREATEST(r.s_int, NULL, 2), LEAST(r.s_int, NULL, "
     "-5) FROM w_matrix AS r WHERE r.id = 1", BAG_TWO),
    ("greatest", "all_null", "INSERT INTO w_bag (t_int) SELECT GREATEST(CAST(NULL AS int), NULL)",
     "SELECT t_int FROM w_bag ORDER BY 1"),
]
SHADOW_SYNTAX = {row[0]: row for row in SHADOW_SYNTAXES}
TRIPLE_SYNTAX = {row[0]: row for row in TRIPLE_SYNTAXES}
TRIPLE = {row[0]: row for row in TRIPLES}
CTE_PER_CELL = tuple(SHADOW_SYNTAX) + tuple(TRIPLE_SYNTAX) + ("shadow", "pg") + tuple(
    sorted({row[0] for row in EXTRA_WRITES}))


def shadow_statement(syntax, source, column, family):
    """The T-SQL and the check of the CTE-shadow ``syntax`` writing the value of ``source`` into ``column``: the CTE
    has the name of a catalogue table (w_bag, w_key) or its column has the name {d} of another column (DECOY)."""
    _, template, alias, check, _ = SHADOW_SYNTAX[syntax]
    _, value, declare, _, flags = SOURCE[source]
    text = template.replace("{t}", column).replace("{d}", DECOY[family]).replace("{v}", value.replace("{a}", alias))
    return declare + text, check.replace("{c} AS v", _shown(column, family, flags))


def triple_statement(syntax, triple, column, family):
    """The T-SQL and the check of the set-operation ``syntax`` writing the three values {u} {v} {w} of ``triple``."""
    _, template, alias, check = TRIPLE_SYNTAX[syntax]
    _, u, v, w, declare, flags, _ = TRIPLE[triple]
    text = template.replace("{t}", column)
    for name, value in (("u", u), ("v", v), ("w", w)):
        text = text.replace("{%s}" % name, value.replace("{a}", alias))
    return declare + text, check.replace("{c}", _shown(column, family, flags))


def cte_cells():
    """The cells of the CTE shadows, the nested set operations, the fixed CTE and PostgreSQL writes."""
    out = []
    for syntax, _, _, check, values_only in SHADOW_SYNTAXES:
        for source in SHADOW_SOURCES:
            if values_only and "col" in SOURCE[source][4]:
                continue
            for target, column, tsql_type, family in TARGETS:
                tsql, chk = shadow_statement(syntax, source, column, family)
                out.append({"id": "%s_%s_%s" % (syntax, source, target), "syntax": syntax, "source": source,
                            "target": target, "type": tsql_type, "tsql": tsql, "check": chk, "dates": False,
                            "needs": None, "ordered": "ORDER BY" in chk})
    for syntax, _, _, _ in TRIPLE_SYNTAXES:
        for triple, _, _, _, _, _, targets in TRIPLES:
            for target in targets:
                _, column, tsql_type, family = TARGET[target]
                tsql, chk = triple_statement(syntax, triple, column, family)
                out.append({"id": "%s_%s_%s" % (syntax, triple, target), "syntax": syntax, "source": triple,
                            "target": target, "type": tsql_type, "tsql": tsql, "check": chk, "dates": False,
                            "needs": None, "ordered": True})
    for key, tsql, check in SHADOW_WRITES:
        out.append({"id": "shadow_" + key, "syntax": "shadow", "source": key, "target": "cte", "type": "a CTE",
                    "tsql": tsql, "check": check, "dates": False, "needs": None, "ordered": True})
    for key, tsql in PG_WRITES:
        out.append({"id": "pg_" + key, "syntax": "pg", "source": key, "target": "pg", "type": "a PostgreSQL translated name",
                    "tsql": tsql, "check": PG_CHECK, "dates": False, "needs": None, "ordered": True})
    for kind, key, tsql, check in EXTRA_WRITES:
        out.append({"id": "%s_%s" % (kind, key), "syntax": kind, "source": key, "target": kind, "type": kind,
                    "tsql": tsql, "check": check, "dates": False, "needs": None, "ordered": True})
    return out


def needs_of(family, flags, target, target_family):
    """What the value or the check of a cell needs, a key of ``NEEDS`` ("dates": the text or the conversions of a date
    or a time; "expr": a money literal as money), or None."""
    if family == "time" or (family == "date" and target_family == "text") or (
            "seven_digits" in flags and target_family == "date") or ("ticks" in flags and target == "dt2"):
        return "dates"
    return "expr" if "money_literal" in flags else None


def _wanted(key, syntax, target):
    syntaxes, targets = ONLY.get(key, (None, None))
    return (syntaxes is None or syntax in syntaxes) and (targets is None or target in targets)


def cells():
    out = []
    for syntax, _, _, check, values_only in SYNTAXES:
        for source, _, _, family, flags in SOURCES:
            if values_only and "col" in flags:
                continue
            for target, column, tsql_type, target_family in TARGETS:
                if not (_wanted(source, syntax, target) and _wanted(syntax, syntax, target)) or (
                        syntax in ONLY_SOURCES and source not in ONLY_SOURCES[syntax]):
                    continue
                tsql, chk = statement(syntax, source, [(column, target_family)])
                needs = needs_of(family, flags, target, target_family)
                out.append({"id": "%s_%s_%s" % (syntax, source, target), "syntax": syntax, "source": source,
                            "target": target, "type": tsql_type, "tsql": tsql, "check": chk,
                            "dates": needs is not None, "needs": needs, "ordered": "ORDER BY" in chk})
    for key, tsql, check in CTE_WRITES:
        out.append({"id": "cte_" + key, "syntax": "cte", "source": key, "target": "cte", "type": "a CTE",
                    "tsql": tsql, "check": check, "dates": False, "needs": None, "ordered": True})
    return out + pair_cells() + cte_cells()


# INSERT or MERGE into a CTE that has the name of a table: SQL Server writes the base table of the CTE (m_source
# here), the targets would write the table of that name (m_target); the head refuses (R25)
CTE_CHECK = "SELECT 't' AS t, id, val FROM m_target UNION ALL SELECT 's', id, val FROM m_source ORDER BY 1, 2"
CTE_WRITES = [
    ("insert_values", "WITH m_target AS (SELECT id, val, qty FROM m_source) INSERT INTO m_target (id, val, qty) "
     "VALUES (50, 'z', 1)", CTE_CHECK),
    ("insert_select", "WITH m_target AS (SELECT id, val, qty FROM m_source WHERE qty > 0) INSERT INTO m_target (id, "
     "val) SELECT 51, 'y'", CTE_CHECK),
    ("merge", "WITH m_target AS (SELECT id, val FROM m_source) MERGE m_target AS t USING (SELECT 3 AS id) AS s "
     "ON t.id = s.id WHEN MATCHED THEN UPDATE SET val = 'q';", CTE_CHECK),
]


# -- measure ---------------------------------------------------------------------------------------------------------

def _context(tsql, schema_mod, docs, target, mode):
    return tsql.Context(target=target, mode=mode, schema=schema_mod.build(docs[target]), options=tsql.Options())


CHECK_ERROR = "check: "


def engine_error(text):
    """The error text of the engine in an error of ``_result``: without the mark ``CHECK_ERROR`` of an error of the
    check query, which the engine did not write (the class of a PostgreSQL error is the first word of its text)."""
    text = text or ""
    return text[len(CHECK_ERROR):] if text.startswith(CHECK_ERROR) else text


def _result(r, rc):
    out = {"ok": bool(r["ok"] and (rc is None or rc["ok"])), "error": None, "columns": None, "rows": None}
    if not r["ok"]:
        out["error"] = r["error"]
    elif rc is not None and not rc["ok"]:
        out["error"] = CHECK_ERROR + rc["error"]
    elif rc is not None:
        for key in ("columns", "rows", "row_count", "kinds", "truncated", "exact", "types", "scales"):
            out[key] = rc.get(key)
    return out


KNOWN_STAMP = re.compile(r"^(?:(\d{4}-\d{2}-\d{2}) )?(\d{2}:\d{2}:\d{2})(?:\.(\d+))?( ?[+-]\d{2}:\d{2})?$")


def _stamp(text):
    """(whole seconds, 100 ns units, has a fraction, offset text) of a date and time text, a time text or a
    datetimeoffset text of the harness, else None."""
    found = KNOWN_STAMP.match(text) if isinstance(text, str) else None
    if not found:
        return None
    from datetime import datetime
    try:
        whole = datetime.strptime("%s %s" % (found.group(1) or "1900-01-01", found.group(2)), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    fraction = found.group(3) or ""
    return whole, int((fraction + "0" * 7)[:7]), bool(fraction.strip("0")), (found.group(4) or "").strip()


def known_within(ref_rows, got_rows, ordered, limit, whole_target):
    """True when two row lists differ only in date and time values, each by at most ``limit`` units of 100 ns;
    ``whole_target``: every differing target value has no fraction of a second (the Oracle DATE of a datetime
    column). The KNOWN classes of ``judge`` accept no other difference."""
    if ref_rows is None or got_rows is None or len(ref_rows) != len(got_rows):
        return False
    pairs = zip(ref_rows, got_rows) if ordered else zip(sorted(map(tuple, ref_rows), key=str),
                                                       sorted(map(tuple, got_rows), key=str))
    for ref_row, got_row in pairs:
        if len(ref_row) != len(got_row):
            return False
        for a, b in zip(ref_row, got_row):
            if a == b:
                continue
            sa, sb = _stamp(a), _stamp(b)
            if sa is None or sb is None or (whole_target and sb[2]) or sa[3] != sb[3]:
                return False
            delta = abs((sa[0] - sb[0]).total_seconds() * 10 ** 7 + sa[1] - sb[1])
            if delta > limit:
                return False
    return True


def empty_within(ref_rows, got_rows, ordered):
    """True when two row lists differ only where SQL Server gives '' and the target gives NULL (the empty_vs_null class
    of the corpus judge: Oracle stores '' as NULL, warning W01)."""
    if ref_rows is None or got_rows is None or len(ref_rows) != len(got_rows):
        return False

    def key(row):
        return str(tuple(None if v == "" else v for v in row))

    pairs = zip(ref_rows, got_rows) if ordered else zip(sorted(map(tuple, ref_rows), key=key),
                                                       sorted(map(tuple, got_rows), key=key))
    for ref_row, got_row in pairs:
        if len(ref_row) != len(got_row):
            return False
        for a, b in zip(ref_row, got_row):
            if a != b and not (a == "" and b is None):
                return False
    return True


FIXTURE_DATE_LIMIT = 10 ** 7 - 1
PG_PRECISION_LIMIT = 10


def judge(ref, got, refusal, eng, engines, ordered, target, fixture_date=False, warnings=()):
    """(status, detail) of one target cell, with the strict compare of the harness (``tsql_engine.compare(..,
    strict=True)``: floats at 17 significant digits, the decimal scale, the case of a uniqueidentifier text, a date
    is not a datetime at midnight). KNOWN: the declared differences, each within its bound (``known_within``):
    fixture-date (the Oracle DATE of a datetime column has no fraction: less than one second, the target value with
    no fraction), pg_precision (PostgreSQL keeps 6 fraction digits, the translation shows W09: at most one
    microsecond) and empty_vs_null (``empty_within``); a wider difference is SILENT. The classes of two errors are the
    classes of the engine texts (``engine_error``: an error of the check query keeps its mark in the detail only).
    Two errors pass only in one stage: an error of the statement on SQL Server
    against an error of the check query on the target is SILENT (the target wrote the row: LAG(1,
    9223372036854775807E0, 7) raised Msg 8115 in the INSERT, PostgreSQL stored 7 and its check raised an overflow),
    the other way LOUD."""
    if refusal is not None:
        return ("REFUSED_OK" if not ref["ok"] else "REFUSED"), refusal
    if not ref["ok"] and not got["ok"]:
        ref_check, got_check = (str(r["error"] or "").startswith(CHECK_ERROR) for r in (ref, got))
        if ref_check != got_check:
            return ("SILENT" if got_check else "LOUD"), "SQL Server raises in the %s: %s; the target in the %s: %s" % (
                "check query" if ref_check else "statement", engine_error(ref["error"])[:80],
                "check query" if got_check else "statement", engine_error(got["error"])[:80])
        common = set(engines.error_classes("mssql", engine_error(ref["error"]))) & set(
            engines.error_classes(target, engine_error(got["error"])))
        return ("PASS" if common else "ERR_CLASS"), got["error"][:160]
    if not ref["ok"]:
        return "SILENT", "SQL Server: %s; target rows %s" % (ref["error"][:100], got.get("rows"))
    if not got["ok"]:
        return "LOUD", got["error"][:160]
    cmp = eng.compare(ref, got, ordered, strict=True)
    if cmp["equal"]:
        return "PASS", None
    keyed = cmp.get("keyed") or (None, None)
    if fixture_date and known_within(keyed[0], keyed[1], ordered, FIXTURE_DATE_LIMIT, True):
        return "KNOWN", "fixture-date: the Oracle DATE of a datetime column has no fraction; " + cmp["diff"][:150]
    if target == "postgres" and "W09" in warnings and known_within(keyed[0], keyed[1], ordered, PG_PRECISION_LIMIT,
                                                                    False):
        return "KNOWN", "pg_precision: PostgreSQL keeps 6 fraction digits (W09); " + cmp["diff"][:150]
    if target == "oracle" and "W01" in warnings and empty_within(keyed[0], keyed[1], ordered):
        return "KNOWN", "empty_vs_null: Oracle stores '' as NULL (W01); " + cmp["diff"][:150]
    return "SILENT", cmp["diff"][:200]


_CHECK_TABLE = {}


def translate_check(tsql, check, context):
    """The translation of the check query ``check`` of a cell: with the seed conversion table
    (``tsql_convert.seed_conversions``: the recipe of every pair of the census), not with the table that the
    measurement tests. The check reads the written row (CAST(e.e_dt2 AS datetime) for the membership of a random
    value): it is part of the harness, and a refusal of the table under test made the cell LOUD where the write
    itself was not measured."""
    from tsql_translator import tsql_convert
    if not _CHECK_TABLE:
        _CHECK_TABLE.update({c.key: c for c in tsql_convert.seed_conversions()})
    before = tsql_convert.install(_CHECK_TABLE)
    try:
        return tsql.translate(check, context)
    finally:
        tsql_convert.install(before)


def measure(args):
    code = Path(args.code).resolve() if args.code else TOOL_DIR
    sys.path.insert(0, str(TOOL_DIR / "tests" / "engines"))
    sys.path.insert(1, str(code))
    if args.env_dir:
        os.environ["TSQL_ENV_DIR"] = args.env_dir
    from tsql_translator import tsql
    from tsql_translator import tsql_schema
    import tsql_engine as eng
    import check_tsql_engines as engines
    if args.env_dir:
        eng.set_env_dir(args.env_dir)
    with open(TOOL_DIR / "tests" / "tsql_corpus" / "schema_fixture.json", encoding="utf-8") as handle:
        docs = json.load(handle)["catalogues"]["dml"]
    todo = cells()
    if args.only:
        keep = set(args.only.split(","))
        todo = [c for c in todo if c["syntax"] in keep or c["source"] in keep or c["id"] in keep]
    contexts = {(t, m): _context(tsql, tsql_schema, docs, t, m) for t in ENGINE_TARGETS for m in ("write", "read")}
    starts = {engine: eng.sequence_starts("dml", engine) for engine in eng.ENGINES}
    started = time.time()
    with open(args.out, "w", encoding="utf-8") as out:
        out.write(json.dumps({"meta": {"code": str(code), "cells": len(todo), "db": args.db}}) + "\n")
        for n, cell in enumerate(todo, 1):
            if SEQUENCE.search(cell["tsql"]):
                for engine in eng.ENGINES:
                    eng.reset_counters(engine, args.db, starts.get(engine, {}))
            ref = _result(*engines.go("mssql", cell["tsql"], cell["check"], args.db))
            row = dict(cell, mssql=ref, targets={})
            for target in ENGINE_TARGETS:
                tr = tsql.translate(cell["tsql"], contexts[(target, "write")])
                refusal = None if tr.ok else "%s %s" % (tr.refusal.id, tr.refusal.message[:160])
                got, sql = None, tr.sql if tr.ok else None
                if tr.ok:
                    chk = translate_check(tsql, cell["check"], contexts[(target, "read")])
                    if not chk.ok:
                        got = {"ok": False, "error": "check refused: %s %s" % (chk.refusal.id, chk.refusal.message)}
                    else:
                        got = _result(*engines.go(target, tr.sql, chk.sql, args.db,
                                                  returning=getattr(tr, "returning", None)))
                warnings = [w.id for w in tr.warnings] if tr.ok else []
                status, detail = judge(ref, got or {}, refusal, eng, engines, cell["ordered"], target,
                                       fixture_date=target == "oracle" and cell["target"] == "dtm",
                                       warnings=warnings)
                row["targets"][target] = {"status": status, "detail": detail, "sql": sql, "warnings": warnings,
                                          "refuse": tr.refusal.id if not tr.ok else None,
                                          "rows": (got or {}).get("rows") if status == "KNOWN" else None}
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            if n % 250 == 0:
                print("measured %d of %d cells (%.0f s)" % (n, len(todo), time.time() - started), flush=True)
    eng.close_all()
    print("measured %d cells in %.0f s: %s" % (len(todo), time.time() - started, args.out))
    return 0


# -- report ----------------------------------------------------------------------------------------------------------

ORDER = ["PASS", "KNOWN", "REFUSED_OK", "REFUSED", "ERR_CLASS", "LOUD", "SILENT"]
SEQUENCE = re.compile(r"(?i)\bNEXT\s+VALUE\s+FOR\b")
FAILING = ("SILENT", "LOUD", "ERR_CLASS")


def load(path):
    with open(path, encoding="utf-8") as handle:
        lines = [json.loads(line) for line in handle if line.strip()]
    return {row["id"]: row for row in lines[1:]}


def worst(row):
    return max((row["targets"][t]["status"] for t in ENGINE_TARGETS), key=ORDER.index)


def status_table(head, base):
    counts = collections.Counter(worst(r) for r in head.values())
    base_counts = collections.Counter(worst(r) for r in base.values()) if base else {}
    lines = ["| Status | Head |" + (" Base |" if base else ""), "|---|---|" + ("---|" if base else "")]
    for status in ORDER:
        lines.append("| %s | %d |%s" % (status, counts.get(status, 0),
                                         " %d |" % base_counts.get(status, 0) if base else ""))
    return lines


def moves_table(head, base):
    moves = collections.Counter((worst(base[c]), worst(r)) for c, r in head.items() if c in base)
    return ["- %s -> %s: %d" % (before, after, n) for (before, after), n in sorted(
        moves.items(), key=lambda move: tuple(map(ORDER.index, move[0])))]


def report(args):
    head = load(args.report)
    base = load(args.base) if args.base else None
    lines = ["# Write-conversion matrix", "", "Cells: %d. Worst status of the two targets per cell." % len(head), ""]
    lines += status_table(head, base)
    lines += ["", "## Failing cells per syntax and target type (head; dates cells in brackets)", ""]
    keys = [t[0] for t in TARGETS]
    lines.append("| syntax | " + " | ".join(keys) + " |")
    lines.append("|---|" + "---|" * len(keys))
    for syntax in [s[0] for s in SYNTAXES] + [s[0] for s in PAIR_SYNTAXES] + list(CTE_PER_CELL):
        row = []
        for key in keys:
            rows = [r for r in head.values() if r["syntax"] == syntax and r["target"] == key]
            bad = [r for r in rows if worst(r) in FAILING and not r["dates"]]
            dates = [r for r in rows if worst(r) in FAILING and r["dates"]]
            row.append("%d%s" % (len(bad), " (%d)" % len(dates) if dates else "") if rows else "-")
        lines.append("| %s | %s |" % (syntax, " | ".join(row)))
    lines += ["", "## Failing cells (head)", ""]
    for cell_id, row in sorted(head.items()):
        if worst(row) in FAILING:
            details = "; ".join("%s %s: %s" % (t, row["targets"][t]["status"], row["targets"][t]["detail"])
                                for t in ENGINE_TARGETS if row["targets"][t]["status"] in FAILING)
            lines.append("- %s%s: %s" % (cell_id, " [dates]" if row["dates"] else "", details[:300]))
    if base:
        lines += ["", "## Against the base", ""] + moves_table(head, base)
        worse = [c for c, r in head.items() if c in base and ORDER.index(worst(r)) > ORDER.index(worst(base[c]))
                 and worst(r) in FAILING]
        lines.append("")
        lines.append("Cells worse than the base: %d %s" % (len(worse), ", ".join(sorted(worse)[:40])))
    text = "\n".join(lines) + "\n"
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(text)
    print(text[:6000])
    return 0


# -- corpus ----------------------------------------------------------------------------------------------------------

def _case(case_id, why, tsql, check, ordered, mssql, expect):
    out = {"id": PREFIX + case_id, "category": "dml", "rules": ["X09"], "probe": None, "why": why,
           "tsql": tsql, "mode": "write", "options": {}, "schema": "fixture",
           "db": {"mssql": "probe_dml", "oracle": "PROBE_DML", "postgres": "probe_dml"}, "check": check,
           "ordered": ordered, "expect": {"mssql": mssql}, "proof": {t: None for t in ENGINE_TARGETS},
           "proof_check": {t: None for t in ENGINE_TARGETS}}
    out["expect"].update(expect)
    return out


def _mssql(ref, columns=None, rows=None):
    ok = ref is None or ref["ok"]
    return {"columns": None, "rows": None, "row_count": None, "affected": None,
            "check_columns": (columns or ref["columns"]) if ok else None,
            "check_rows": (rows if rows is not None else ref["rows"]) if ok else None,
            "check_row_count": (len(rows) if rows is not None else ref.get("row_count")) if ok else None,
            "error": None if ok else ref["error"], "truncated": False}


def _target_expect(got_rows, needs):
    """expect.<target> of a case of the cells ``got_rows`` (their head results on that target)."""
    entry = {"sql": None, "refuse": None, "warnings": sorted({w for g in got_rows for w in g["warnings"]}),
             "known": None}
    refused = {g["refuse"] for g in got_rows if g["refuse"]}
    if refused:
        entry["refuse"] = sorted(refused)[0]
        entry["warnings"] = []
    if needs and any(g["status"] in FAILING for g in got_rows):
        entry["skip"] = NEEDS[needs]
    return entry


def _pg_precision(row):
    """True for a cell that passes on Oracle and is KNOWN pg_precision on PostgreSQL (W09: the 7th fraction digit)."""
    pg = row["targets"]["postgres"]
    return row["targets"]["oracle"]["status"] == "PASS" and pg["status"] == "KNOWN" \
        and (pg["detail"] or "").startswith("pg_precision") and pg.get("rows") is not None


def corpus_cases(measured):
    """The gate cases of a head measurement: per syntax and source one case that writes every target column that
    SQL Server takes and that passes at the head on both targets (the composed SQL Server check rows of the cells),
    one for the cells that are KNOWN pg_precision on PostgreSQL only (the PostgreSQL rows pinned, ``known_rows``),
    one more for the cells that wait for another group (``skip`` on the target that fails), one case per cell that
    SQL Server rejects at run time (both targets raise an error of its class), and for UPDATE one case per cell that
    SQL Server rejects at compile time (the refusal). A syntax of PER_CELL (ins_rows_seq: its later VALUES rows hold one
    value, so the columns of several cells do not compose) gets one case per cell, as a pair syntax, and so does the
    source seq. The cells that the
    head refuses although SQL Server runs them
    (friction), the fixture-date cells (KNOWN) and the open cells are only in the measurement."""
    out = []
    by = collections.defaultdict(list)
    for row in measured.values():
        by[(row["syntax"], row["source"])].append(row)
    for (syntax, source), rows in sorted(by.items()):
        rows.sort(key=lambda r: [t[0] for t in TARGETS].index(r["target"]) if r["target"] in TARGET else 99)
        if syntax in PAIR_SYNTAX or syntax in PER_CELL or syntax in CTE_PER_CELL or source == "seq":
            out += _pair_cases(rows)
            continue
        for label, picked in (("all", [r for r in rows if r["mssql"]["ok"] and worst(r) == "PASS"
                                        and syntax != "cte"]),
                              ("p6", [r for r in rows if r["mssql"]["ok"] and _pg_precision(r)]),
                              ("wait", [r for r in rows if r["mssql"]["ok"] and r["needs"] and worst(r) in FAILING
                                        and all(r["targets"][t]["status"] in FAILING + ("PASS",)
                                                for t in ENGINE_TARGETS)])):
            if not picked:
                continue
            columns = [(TARGET[r["target"]][1], TARGET[r["target"]][3]) for r in picked]
            tsql, check = statement(syntax, source, columns)
            ref_rows, names = None, ["id"]
            for i, r in enumerate(picked, 1):
                cols = r["mssql"]["columns"][1:]
                names += [c + ("" if len(picked) == 1 else str(i)) for c in cols]
                part = r["mssql"]["rows"]
                ref_rows = [list(x) for x in part] if ref_rows is None else [a + list(x[1:])
                                                                              for a, x in zip(ref_rows, part)]
            needs = next((r["needs"] for r in picked if r["needs"]), None)
            expect = {t: _target_expect([r["targets"][t] for r in picked], needs if label == "wait" else None)
                      for t in ENGINE_TARGETS}
            if label == "p6":
                pinned = None
                for r in picked:
                    part = r["targets"]["postgres"]["rows"]
                    pinned = [list(x) for x in part] if pinned is None else [a + list(x[1:])
                                                                              for a, x in zip(pinned, part)]
                expect["postgres"].update(known="pg_precision", known_rows=pinned,
                                          warnings=sorted(set(expect["postgres"]["warnings"]) | {"W09"}))
            why = "write matrix: %s of %s into %s" % (syntax, source, ", ".join(r["type"]
                                                                                            for r in picked))
            out.append(_case("%s_%s_%s" % (syntax, source, label), why, tsql, check, picked[0]["ordered"],
                             _mssql(None, names, ref_rows), expect))
        for r in rows:
            if syntax == "cte":
                expect = {t: _target_expect([r["targets"][t]], None) for t in ENGINE_TARGETS}
                out.append(_case(r["id"], "%s into a CTE that has the name of a table" % source,
                                 r["tsql"], r["check"], r["ordered"], _mssql(r["mssql"]), expect))
                continue
            if r["mssql"]["ok"]:
                continue
            if worst(r) == "PASS" or (worst(r) == "REFUSED_OK" and syntax == "upd"):
                expect = {t: _target_expect([r["targets"][t]], None) for t in ENGINE_TARGETS}
                out.append(_case(r["id"], "write matrix: %s of %s into %s (SQL Server: %s)" % (
                    syntax, source, r["type"], r["mssql"]["error"][:60]), r["tsql"], r["check"], r["ordered"],
                    _mssql(r["mssql"]), expect))
    return out


def _pair_cases(rows):
    """The gate cases of the cells of one pair syntax and pair: one case per cell (the check rows of w_bag differ by
    target column, so they are not composed): equal rows, the errors of one class, or the refusal of the head."""
    out = []
    for r in rows:
        status = worst(r)
        if status not in ("PASS", "REFUSED_OK") and not (status == "REFUSED" and r["mssql"]["ok"] is False):
            continue
        expect = {t: _target_expect([r["targets"][t]], None) for t in ENGINE_TARGETS}
        why = "write matrix: %s of %s into %s" % (r["syntax"], r["source"], r["type"])
        if not r["mssql"]["ok"]:
            why += " (SQL Server: %s)" % r["mssql"]["error"][:60]
        out.append(_case(r["id"], why, r["tsql"], r["check"], r["ordered"], _mssql(r["mssql"]), expect))
    return out


def corpus(args):
    cases = corpus_cases(load(args.measured))
    library.replace_cases("dml", library.OWNERS["write matrix"], cases)
    print("dml.json: %d matrix cases written" % len(cases))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--measure", action="store_true")
    parser.add_argument("--code")
    parser.add_argument("--db", default="tsqlt_mx_dml")
    parser.add_argument("--only")
    parser.add_argument("--out")
    parser.add_argument("--env-dir", default=os.environ.get("TSQL_ENV_DIR"))
    parser.add_argument("--report")
    parser.add_argument("--base")
    parser.add_argument("--corpus", action="store_true")
    parser.add_argument("--measured")
    parser.add_argument("--internal", action="store_true")
    args = parser.parse_args(argv)
    if args.list:
        all_cells = cells()
        print("\n".join(c["id"] for c in all_cells))
        print("%d cells" % len(all_cells), file=sys.stderr)
        return 0
    if args.internal:
        sys.path.insert(0, str(TOOL_DIR / "tools"))
        import tsql_read_cast_matrix as reads
        todo = cells()
        if args.only:
            keep = set(args.only.split(","))
            todo = [c for c in todo if c["syntax"] in keep or c["source"] in keep or c["id"] in keep]
        return 1 if reads.static_run([(c["id"], c["tsql"]) for c in todo], "write", args.code, args.out,
                                     label="write matrix") else 0
    if args.measure:
        return measure(args)
    if args.report:
        return report(args)
    if args.corpus:
        return corpus(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
