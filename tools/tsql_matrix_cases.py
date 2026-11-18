#!/usr/bin/env python3
"""Generate the finish cases of the V01 and L06 decision tables.

usage: python tools/tsql_matrix_cases.py [--write] [--list]

Reads the two decision tables from the code (``tsql.V01_TABLE`` and ``tsql_literals.L06_TABLE``) and makes one or
more finish cases per table row, with edge values on the probe fixture (half rounding, negative, overflow, NULL,
blank, a time part, midnight, .997 and .999999 fractions). Each case expects, per target, what its row says: equal
rows with SQL Server 2022 (an action), the refusal R25 (a refusal cell), or SKIP with the T02 reason. ``--write`` puts
the cases into ``tools/tsql_finish_cases.json`` (ids ``matrix_*``; a case keeps its recorded ``mssql_result`` when its
T-SQL did not change). Then ``check_tsql_engines.py --only <ids> --record-reference tools/tsql_finish_cases.json``
records the SQL Server results and ``tools/tsql_corpus_from_probe.py`` makes the corpus cases. Run it with a Python that
has sqlglot 30.23.0. The fixture is synthetic: no real data.

The matrix adds two dimensions, with the expectation of every case computed from the same tables:
chains of two and three variables (a value that uses an earlier variable through a copy, a subquery, a CASE, the
range guard and the bit CASE: each link is a V01 cell, and a chain is refused when one of its cells is), and typed
constants on the other side of L06 (int, money, decimal, bit, date and float variables that hold a value or NULL,
number literals and a typed NULL: the cell of their type). A KNOWN case of the empty_vs_null difference pins its rows
to the SQL Server rows with '' as NULL (``--write`` computes them from the recorded reference).
"""
import argparse
import json
import re
import sys
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOL_DIR))
FINISH = TOOL_DIR / "tools" / "tsql_finish_cases.json"
T02_SKIP = "T02 (P4): PostgreSQL compares trailing blanks; the L06 text cell keeps the comparison"
ROW = "FROM orders WHERE order_id = 1001"
MATRIX_PREFIXES = ("matrix_",)

# -- V01 -----------------------------------------------------------------------------------------------------------

# one declared type per class (more for the classes with several types)
DECLARED = {"int": ["int", "tinyint", "bigint"], "decimal": ["decimal(5,1)", "numeric(10,2)"], "money": ["money"],
            "bit": ["bit"], "float": ["float"], "date": ["date"], "datetime": ["datetime"],
            "datetime2": ["datetime2(3)"], "smalldatetime": ["smalldatetime"], "time": ["time(3)"],
            "varchar": ["varchar(3)", "nvarchar(4)"], "char": ["char(6)"], "text_max": ["varchar(max)",
                                                                                  "nvarchar(max)"]}
# value sources per family (scalar subqueries on the fixture): (T-SQL, note)
VALUE = {
    "int": ["(SELECT qty_on_hand FROM products WHERE product_id = 7)", "(SELECT COUNT(*) FROM orders)",
            "(SELECT MIN(order_id) - 1001 FROM orders)"],
    "decimal": ["(SELECT unit_price FROM products WHERE product_id = 7)",
                "(SELECT 0 - unit_price FROM products WHERE product_id = 8)",
                "(SELECT unit_price FROM products WHERE product_id = 5)"],
    "money": ["(SELECT total_amount FROM orders WHERE order_id = 1008)",
              "(SELECT total_amount FROM orders WHERE order_id = 1005)",
              "(SELECT total_amount FROM orders WHERE order_id = 1003)"],
    "float": ["(SELECT rating FROM products WHERE product_id = 6)",
              "(SELECT 0 - rating FROM products WHERE product_id = 7)",
              "(SELECT rating FROM products WHERE product_id = 5)"],
    "bit": ["(SELECT is_priority FROM orders WHERE order_id = 1001)",
            "(SELECT is_priority FROM orders WHERE order_id = 1002)",
            "(SELECT is_priority FROM orders WHERE order_id = 1003)"],
    "date": ["(SELECT due_date FROM orders WHERE order_id = 1001)",
             "(SELECT due_date FROM orders WHERE order_id = 1008)"],
    "datetime": ["(SELECT order_date FROM orders WHERE order_id = 1005)",
                 "(SELECT order_date FROM orders WHERE order_id = 1001)"],
    "datetime2": ["(SELECT ordered_at FROM orders WHERE order_id = 1006)",
                  "(SELECT ordered_at FROM orders WHERE order_id = 1005)",
                  "(SELECT ordered_at FROM orders WHERE order_id = 1007)"],
    "time": ["(SELECT CAST(order_date AS time) FROM orders WHERE order_id = 1005)"],
    "text": ["(SELECT status FROM orders WHERE order_id = 1007)", "(SELECT code FROM customers WHERE customer_id = 1)",
             "(SELECT order_no FROM orders WHERE order_id = 1001)"],
    "binary": ["(SELECT CAST(order_no AS varbinary(10)) FROM orders WHERE order_id = 1001)"],
    "null": ["(SELECT NULL FROM orders WHERE order_id = 1001)"],
    "unknown": ["(SELECT qty_on_hand FROM products WHERE product_id = 7)"],
}
# a source of unknown type (no catalogue) per class: a date for the date classes
UNKNOWN_FOR = {"date": ["(SELECT due_date FROM orders WHERE order_id = 1001)",
                        "(SELECT order_date FROM orders WHERE order_id = 1005)"]}
# declared types of a class for one cell (the int_text cell needs a text that holds every digit)
DECLARED_FOR = {("varchar", "value", "int"): ["varchar(11)", "nvarchar(20)"], ("char", "value", "int"): ["char(12)"],
                ("int", "value", "int"): ["int", "bigint", "smallint"]}
# literal sources of a declared type (tinyint has no negative value)
SOURCES_FOR_DECLARED = {("tinyint", "int"): ["7", "0", "255"], ("tinyint", "decimal"): ["2.25", "2.35"],
                        ("tinyint", "float"): ["2.5E0", "1.5E1"], ("tinyint", "text"): ["'12'", "''"],
                        ("tinyint", "money"): ["2.5", "2.45"]}
# cells whose generated value is refused while the cell is an action (none since The date
# texts that the core could not read are typed by tsql_dates.parse_literal)
EXPECT_REFUSED = set()
# a text value for the date classes (refused) and an integer source short enough for varchar(3) do not exist: the
# int_text cell refuses varchar(3) (11 digits); char(6) refuses too; varchar(max) runs
LITERAL = {
    "int": ["7", "-7", "0"], "decimal": ["2.25", "-2.25", "2.35"], "float": ["2.5E0", "-2.5E0", "1.5E1"],
    "text": ["'12'", "' -7 '", "''"], "date_text": ["'2024-02-29'", "'20240229'", "'2024-02-29T10:30:00'"],
    "binary": ["0x41"],
}
# literal values per class where the family list above does not fit the class (ok values)
LITERAL_FOR = {
    ("decimal", "text"): ["'2.25'", "' -2.35 '"], ("bit", "text"): ["'TRUE'", "'false'"],
    ("float", "text"): ["'2.5'", "' -1.25 '"], ("varchar", "text"): ["'abcdef'", "'Paid '"],
    ("char", "text"): ["'abcdefgh'", "'ab'"], ("text_max", "text"): ["'abcdef'", "'   '"],
    ("varchar", "int"): ["7", "-7"], ("varchar", "decimal"): ["2.5", "0.5"],
    ("char", "int"): ["7", "-7"], ("char", "decimal"): ["2.25"], ("text_max", "int"): ["7"],
    ("text_max", "decimal"): ["2.25"], ("time", "text"): ["'10:30'", "'23:59:59.997'"],
    ("datetime", "date_text"): ["'2024-02-29'", "'2024-02-29 23:59:59.997'", "'2024-02-29 23:59:59.998'"],
    ("smalldatetime", "date_text"): ["'2024-02-29 10:29:29'", "'2024-02-29 10:29:30'", "'2024-02-29 23:59:30'"],
    ("datetime2", "date_text"): ["'2024-02-29 23:59:59.9995'", "'2024-02-29 10:30:00'"],
    ("date", "text"): ["'01/31/2024'"], ("datetime", "text"): ["'01/31/2024 08:00'"],
    ("datetime2", "text"): ["'01/31/2024 08:00'"], ("smalldatetime", "text"): ["'01/31/2024 08:00'"],
    ("int", "money"): ["2.5", "-15.5", "2.45"], ("decimal", "money"): ["2.25", "-2.35"],
    ("bit", "money"): ["2.5", "0"], ("float", "money"): ["2.5"],
}
# a source of the "date_value" family: the value of a datetime2(7) variable
DATE_VALUE = "DECLARE @e datetime2(7) = '2024-01-31 23:59:59.9999999'; "
# refused edge values of action cells (SQL Server raises an error, or gives '*'): (class, kind, family, declared,
# value[, refusal id]; default R25). A time text out of range is SQL Server Msg 241, which L01 of P3 refuses with R50.
REFUSED_EDGES = [
    ("int", "literal", "int", "tinyint", "300"), ("int", "literal", "text", "int", "'12.5'"),
    ("decimal", "literal", "decimal", "decimal(5,1)", "12345.6"), ("decimal", "literal", "text", "decimal(5,1)", "''"),
    ("bit", "literal", "text", "bit", "'yes'"), ("varchar", "literal", "int", "varchar(3)", "1234"),
    ("varchar", "literal", "decimal", "varchar(3)", "2.25"), ("varchar", "value", "int", "varchar(3)",
                                                               "(SELECT COUNT(*) FROM orders)"),
    ("varchar", "literal", "decimal", "varchar(3)", "-.5"),
    ("time", "literal", "text", "time(3)", "'25:00'", "R50"),
]


def v01_cases(tsql):
    out = []
    table = tsql.V01_TABLE
    for cls, row in table.items():
        if cls == "money":
            declared_list = ["money", "smallmoney"]
        else:
            declared_list = DECLARED[cls]
        for (kind, family), cell in sorted(row.items()):
            declared = declared_list[0]
            refused = isinstance(cell, tuple)
            if kind == "null":
                sources = ["NULL"]
            elif kind == "literal":
                sources = LITERAL_FOR.get((cls, family)) or LITERAL.get(family)
                if family == "money":
                    sources = LITERAL_FOR.get((cls, family)) or ["2.5"]
                if family == "date_value":
                    sources = ["@e"]
            else:
                sources = (UNKNOWN_FOR.get(cls) if family == "unknown" else None) or VALUE[family]
            if sources is None:
                continue
            if refused:
                sources = sources[:1]
            if (cls, kind, family) in EXPECT_REFUSED:
                cell = ("R25", "until P3")
            for declared in DECLARED_FOR.get((cls, kind, family), declared_list)[:1 if refused else None]:
                given = SOURCES_FOR_DECLARED.get((declared, family)) if kind == "literal" else None
                out.append(_v01_case(cls, kind, family, cell, declared, given or sources))
    # declared types that are not a class of the table: refused for every source
    for declared, source in (("uniqueidentifier", "NULL"), ("varbinary(10)", "0x41"), ("datetimeoffset(3)",
                                                                                      "'2024-02-29 10:00'")):
        case = _v01_case("unsupported", "literal", "any", ("R25", "unsupported"), declared, [source])
        out.append(case)
    # money literals ($2.5): money -> integer rounds (NEW-5); money -> decimal(5,1) rounds half away from zero
    out.append(_v01_case("int", "literal", "money", "fold_int_round", "int", ["$2.5", "-$15.5", "$2.45"],
                         suffix="dollar"))
    out.append(_v01_case("decimal", "literal", "money", "fold_decimal", "decimal(5,1)", ["$2.25", "-$2.35"],
                         suffix="dollar"))
    # '' into varchar: NULL on Oracle (the accepted difference, W01; rows pinned), '' on PostgreSQL
    blank = _v01_case("varchar", "literal", "text", "fold_text", "varchar(3)", ["''"], suffix="blank")
    blank["expect"]["oracle"] = {"warnings": ["W01"], "known": "empty_vs_null", "known_rows": [[None]]}
    out.append(blank)
    # an integer value out of the range of a narrower type: SQL Server Msg 220, the targets an overflow error
    out.append(_v01_case("int", "value", "int", "range", "tinyint",
                         ["(SELECT qty_on_hand FROM products WHERE product_id = 7)"], suffix="overflow"))
    out.append(_v01_case("int", "value", "int", "range", "tinyint", ["(SELECT COUNT(*) FROM orders)"],
                         suffix="in_range"))
    for n, edge in enumerate(REFUSED_EDGES):
        cls, kind, family, declared, source = edge[:5]
        rid = edge[5] if len(edge) > 5 else "R25"
        out.append(_v01_case(cls, kind, family, (rid, "edge"), declared, [source], suffix="edge%d" % (n + 1)))
    return out


def _v01_case(cls, kind, family, cell, declared, sources, suffix=None):
    names = ["v%d" % (i + 1) for i in range(len(sources))]
    prefix = DATE_VALUE if kind == "literal" and family == "date_value" else ""
    money = kind == "literal" and family == "money"
    decls = []
    for name, source in zip(names, sources):
        if money:
            decls.append("DECLARE @m_%s money = %s; DECLARE @%s %s = @m_%s;" % (name, source, name, declared, name))
        else:
            decls.append("DECLARE @%s %s = %s;" % (name, declared, source))
    tsql_text = "%s%s SELECT %s %s" % (prefix, " ".join(decls), ", ".join("@%s AS %s" % (n, n) for n in names), ROW)
    refused = isinstance(cell, tuple)
    # Oracle has no TIME type: a time variable is refused there, except a time text, which L01 of P3 writes as the
    # time text that SQL Server stores (tsql_dates.parse_literal, V01 fold_time)
    time_oracle = cls == "time" and not (kind == "literal" and family == "text")
    expect = {}
    for target in ("oracle", "postgres"):
        if refused:
            expect[target] = {"refuse": cell[0]}
        elif time_oracle and target == "oracle":
            expect[target] = {"refuse": "R25"}
        else:
            expect[target] = {}
    if kind == "value" and family == "unknown":
        for target in expect:
            expect[target].setdefault("warnings", []).append("W19") if "refuse" not in expect[target] else None
    slug = re.sub(r"[^a-z0-9]+", "_", "%s_%s_%s_%s" % (cls, kind, family, declared)).strip("_")
    case = {"category": "query", "id": "matrix_v01_%s%s" % (slug, "_" + suffix if suffix else ""),
            "rules": ["V01"],
            "why": "V01 table row (%s, %s, %s) -> %s; declared %s; values %s" % (
                cls, kind, family, cell if isinstance(cell, str) else "refused (%s)" % cell[1], declared,
                ", ".join(sources)),
            "tsql": tsql_text, "expect": expect}
    if kind == "value" and family == "unknown":
        case["schema"] = "none"
    return case


# -- V01 edges: boundaries of the range checks and of the conversions ---------------------

def _q(value, declared):
    """A value from a query: the CAST of a constant in a scalar subquery (its family is the type of the CAST)."""
    return "(SELECT CAST(%s AS %s) FROM orders WHERE order_id = 1001)" % (value, declared)


# (name, declared type, sources, refused): each case declares one variable per source; a case with a value where
# SQL Server raises an error has that one source only (the error stops the batch)
EDGES = [
    # D7 literal: tinyint 255, 256, -1, -0.5; smallint 32767, 32768; int, bigint, decimal and money limits
    ("lit_tinyint_ok", "tinyint", ["255", "-0.5", "255.9", "-0.9", "0"], False),
    ("lit_tinyint_256", "tinyint", ["256"], True), ("lit_tinyint_neg1", "tinyint", ["-1"], True),
    ("lit_smallint_ok", "smallint", ["32767", "-32768", "32767.5", "-32768.9"], False),
    ("lit_smallint_32768", "smallint", ["32768"], True), ("lit_smallint_neg32769", "smallint", ["-32769"], True),
    ("lit_int_ok", "int", ["2147483647", "-2147483648", "2147483647.9"], False),
    ("lit_int_over", "int", ["2147483648"], True),
    ("lit_bigint_ok", "bigint", ["9223372036854775807", "-9223372036854775808"], False),
    ("lit_bigint_over", "bigint", ["9223372036854775808"], True),
    ("lit_decimal_ok", "decimal(5,1)", ["9999.94", "-9999.94", "0.05", "-0.05"], False),
    ("lit_decimal_over", "decimal(5,1)", ["9999.95"], True),
    ("lit_money_ok", "money", ["922337203685477.5807", "-922337203685477.5808"], False),
    ("lit_money_over", "money", ["922337203685477.5808"], True),
    ("lit_smallmoney_ok", "smallmoney", ["214748.3647", "-214748.3648", "214748.36474"], False),
    ("lit_smallmoney_over", "smallmoney", ["214748.36475"], True),
    # D7 float constants that are not exact halves: SQL Server converts the binary value
    ("lit_float_decimal", "decimal(5,2)", ["2.675E0", "1.005E0", "2.345E0", "0.125E0", "-2.675E0", "0.285E0"],
     False),
    ("lit_float_money", "money", ["2.67455E0", "1.00005E0", "0.00015E0", "-2.67455E0"], False),
    ("lit_float_int", "int", ["2.9999999999999999E0", "2.9999999999999996E0", "-2.5E0", "1E9"], False),
    # D7 datetime .999 (the next second, also over midnight and the year end) and smalldatetime 29.999 s
    ("lit_datetime_999", "datetime", ["'2024-02-29 23:59:59.999'", "'2024-12-31 23:59:59.999'",
                                      "'2024-02-29 10:00:00.999'"], False),
    ("lit_smalldatetime_29_999", "smalldatetime", ["'2024-02-29 23:59:29.999'", "'2024-02-29 23:59:29.998'"],
     False),
    # a bit from a text as SQL Server reads it
    ("lit_bit_text", "bit", ["'1'", "'0'", "' 1 '", "'2'", "'-1'", "''", "'+'", "'00'", "'99999999999'", "'- 1'",
                             "'true '", "'-0'"], False),
    ("lit_bit_text_point", "bit", ["'1.5'"], True), ("lit_bit_text_inner", "bit", ["'1 1'"], True),
    ("lit_bit_text_word", "bit", ["'t'"], True),
    # D7 and D9 values from a query: the range guard (tinyint, smallint; int and bigint on Oracle; money)
    ("val_tinyint_ok", "tinyint", [_q("255", "int"), _q("-0.5", "decimal(3,1)"), _q("255.9", "decimal(4,1)"),
                                   _q("0", "int")], False),
    ("val_tinyint_256", "tinyint", [_q("256", "int")], False), ("val_tinyint_neg1", "tinyint", [_q("-1", "int")],
                                                                 False),
    ("val_tinyint_dec_256", "tinyint", [_q("256.0", "decimal(4,1)")], False),
    ("val_smallint_ok", "smallint", [_q("32767.5", "decimal(7,1)"), _q("-32768.9", "decimal(7,1)")], False),
    ("val_smallint_32768", "smallint", [_q("32768.0", "decimal(7,1)")], False),
    ("val_int_ok", "int", [_q("2147483647.9", "decimal(11,1)"), _q("-2147483648.9", "decimal(11,1)"),
                           "(SELECT credit_limit FROM customers WHERE customer_id = 16)"], False),
    ("val_int_dec_over", "int", ["(SELECT unit_price * 10000 FROM products WHERE product_id = 9)"], False),
    ("val_int_money_over", "int", ["(SELECT credit_limit * 2 FROM customers WHERE customer_id = 16)"], False),
    ("val_bigint_ok", "bigint", [_q("9223372036854775807", "decimal(19,0)"),
                                 _q("-9223372036854775808.5", "decimal(20,1)")], False),
    ("val_bigint_over", "bigint", [_q("9223372036854775808", "decimal(19,0)")], False),
    ("val_decimal_ok", "decimal(5,1)", [_q("9999.94", "decimal(6,2)"), _q("-9999.94", "decimal(6,2)")], False),
    ("val_decimal_over", "decimal(5,1)", ["(SELECT unit_price FROM products WHERE product_id = 9)"], False),
    ("val_decimal_round_over", "decimal(5,1)", [_q("9999.95", "decimal(6,2)")], False),
    ("val_money_ok", "money", [_q("922337203685477.5807", "decimal(19,4)"),
                               _q("-922337203685477.58084", "decimal(20,5)")], False),
    ("val_money_over", "money", [_q("937500000000000", "decimal(16,0)")], False),
    ("val_money_round_over", "money", [_q("922337203685477.58075", "decimal(20,5)")], False),
    ("val_smallmoney_ok", "smallmoney", [_q("214748.3647", "decimal(10,4)"), _q("-214748.3648", "decimal(10,4)"),
                                         _q("214748.36474", "decimal(11,5)")], False),
    ("val_smallmoney_over", "smallmoney", ["(SELECT unit_price * 0.24 FROM products WHERE product_id = 9)"], False),
    ("val_smallmoney_round_over", "smallmoney", [_q("214748.36475", "decimal(11,5)")], False),
    # a float value into decimal or money: refused (the targets round a 15- or 17-digit form of the float)
    ("val_float_decimal", "decimal(5,2)", [_q("2.675", "float")], True),
    ("val_float_money", "money", [_q("2.67455", "float")], True),
]


def v01_edge_cases():
    out = []
    for name, declared, sources, refused in EDGES:
        names = ["v%d" % (i + 1) for i in range(len(sources))]
        decls = " ".join("DECLARE @%s %s = %s;" % (n, declared, source) for n, source in zip(names, sources))
        out.append({"category": "query", "id": "matrix_v01_edge_%s" % name, "rules": ["V01"],
                    "why": "V01 edge: %s from %s" % (declared, ", ".join(sources)),
                    "tsql": "%s SELECT %s %s" % (decls, ", ".join("@%s AS %s" % (n, n) for n in names), ROW),
                    "expect": {t: ({"refuse": "R25"} if refused else {}) for t in ("oracle", "postgres")}})
    return out


# -- V01 and L04: an N'..' value of a variable is decided by L04 as the literal is -----------------

# (name, T-SQL, options, warnings per target): the NCHAR partner rule (blank_vals.n is NVARCHAR2 on Oracle: a VARCHAR2
# value next to it in COALESCE or CASE raises ORA-12704), W28 for a character that the character set cannot store,
# nchar_keep, nchar padding, nvarchar(max); a varchar variable holds varchar text
NCHAR_CASES = [
    ("coalesce_partner", "DECLARE @n nvarchar(10) = N'x'; SELECT id, COALESCE(n, @n) AS t FROM blank_vals ORDER BY id",
     {}, {}),
    ("case_partner", "DECLARE @n nvarchar(10) = N'y'; SELECT id, CASE WHEN id = 2 THEN n ELSE @n END AS t FROM "
                     "blank_vals ORDER BY id", {}, {}),
    ("isnull_partner_nchar", "DECLARE @c nchar(4) = N'ab'; SELECT id, ISNULL(n, @c) AS t FROM blank_vals ORDER BY id",
     {}, {}),
    ("coalesce_partner_max", "DECLARE @n nvarchar(max) = N'z'; SELECT id, COALESCE(n, @n) AS t FROM blank_vals ORDER "
                             "BY id", {}, {}),
    ("w28_chinese", "DECLARE @n nvarchar(20) = N'\u9648\u5927\u6587'; SELECT customer_id FROM customers WHERE name = @n "
                    "ORDER BY customer_id", {"charset": "WE8MSWIN1252"}, {"oracle": ["W28"]}),
    ("w28_chain", "DECLARE @n nvarchar(20) = N'\u9648\u5927\u6587'; DECLARE @m nvarchar(20) = @n; SELECT customer_id "
                  "FROM customers WHERE name = @m ORDER BY customer_id", {"charset": "WE8MSWIN1252"},
     {"oracle": ["W28"]}),
    ("fits_cp1252", "DECLARE @n nvarchar(20) = N'\u00c9b\u00e8ne Caf\u00e9'; SELECT customer_id FROM customers WHERE "
                    "name = @n ORDER BY customer_id", {"charset": "WE8MSWIN1252"}, {}),
    ("nchar_keep", "DECLARE @n nvarchar(10) = N'Engine'; SELECT product_id FROM products WHERE name = @n ORDER BY "
                   "product_id", {"nchar_keep": True}, {}),
    ("varchar_value", "DECLARE @v varchar(10) = N'Engine'; SELECT product_id FROM products WHERE name = @v ORDER BY "
                      "product_id", {}, {}),
]


def l04_nchar_cases():
    out = []
    for name, text, options, warnings in NCHAR_CASES:
        case = {"category": "query", "id": "matrix_l04_variable_%s" % name, "rules": ["V01", "L04"],
                "why": "an N'..' value of a variable is decided by L04 as the literal is (%s)" % name,
                "tsql": text,
                "expect": {t: ({"warnings": warnings[t]} if t in warnings else {}) for t in ("oracle", "postgres")}}
        if options:
            case["options"] = options
        out.append(case)
    return out


# -- V01 random values: SQL Server computes the value of a variable once ----------------------------

# (name, T-SQL, refused): every result is the same on each run (a count, a comparison of the value with itself); the
# runnable cases order by RAND() (the NEWID translation of P2 is not part of this rule), the refused ones by NEWID()
RANDOM_CASES = [
    ("subquery_once_rows", "DECLARE @s int = (SELECT TOP 1 product_id FROM products ORDER BY RAND()); SELECT "
                           "COUNT(DISTINCT x) AS n FROM (SELECT @s AS x FROM order_lines) d", False),
    ("subquery_once_where", "DECLARE @a int = (SELECT TOP 1 product_id FROM products ORDER BY RAND()); SELECT COUNT(*) "
                            "AS n FROM products WHERE product_id = @a", False),
    ("bare_twice", "DECLARE @r float = RAND(); SELECT CASE WHEN @r = @r THEN 1 ELSE 0 END AS same FROM orders WHERE "
                   "order_id = 1001", True),
    ("bare_once_rows", "DECLARE @r float = RAND(); SELECT COUNT(DISTINCT x) AS n FROM (SELECT @r AS x FROM "
                       "order_lines) d", True),
    ("subquery_twice", "DECLARE @a int = (SELECT TOP 1 product_id FROM products ORDER BY NEWID()); SELECT CASE WHEN "
                       "@a = @a THEN 1 ELSE 0 END AS same FROM orders WHERE order_id = 1001", True),
    ("guard", "DECLARE @s smallint = (SELECT TOP 1 qty_on_hand FROM products WHERE qty_on_hand BETWEEN 0 AND 1000 "
              "ORDER BY NEWID()); SELECT CASE WHEN @s BETWEEN 0 AND 1000 THEN 1 ELSE 0 END AS ok FROM orders WHERE "
              "order_id = 1001", True),
    ("bit_case", "DECLARE @b bit = (SELECT TOP 1 qty_on_hand FROM products WHERE qty_on_hand > 0 ORDER BY NEWID()); "
                 "SELECT @b AS b FROM orders WHERE order_id = 1001", True),
    ("chain_twice", "DECLARE @a int = (SELECT TOP 1 product_id FROM products ORDER BY NEWID()); DECLARE @b int = @a + 0; "
                    "SELECT CASE WHEN @b = @b THEN 1 ELSE 0 END AS same FROM orders WHERE order_id = 1001", True),
    ("newid_text", "DECLARE @g varchar(36) = CAST(NEWID() AS varchar(36)); SELECT LEN(@g) AS n FROM orders WHERE "
                   "order_id = 1001", True),
]


def v01_random_cases():
    return [{"category": "query", "id": "matrix_v01_random_%s" % name, "rules": ["V01"],
             "why": "a random value is computed once by SQL Server (%s)" % name, "tsql": text,
             "expect": {t: ({"refuse": "R25"} if refused else {}) for t in ("oracle", "postgres")}}
            for name, text, refused in RANDOM_CASES]


# -- V01 chains: a value that uses an earlier variable ---------------------------------------------

# the first variable of a chain per family: its declared type (its own cell is an action) and its query values
CHAIN_START = {"int": "int", "decimal": "decimal(12,2)", "money": "money", "float": "float", "bit": "bit",
               "date": "date", "datetime": "datetime", "datetime2": "datetime2(6)", "text": "varchar(20)"}
# links that use the earlier variable {p} inside a query or a CASE: per family of {p}, the T-SQL and the family of
# the link value (COUNT and the CASE of 1 and 0 are int; MAX(unit_price) is decimal)
CHAIN_LINKS = {
    "subquery": ("int", {"int": "(SELECT COUNT(*) FROM products WHERE qty_on_hand > {p})",
                         "decimal": "(SELECT COUNT(*) FROM products WHERE unit_price > {p})",
                         "money": "(SELECT COUNT(*) FROM orders WHERE total_amount > {p})",
                         "float": "(SELECT COUNT(*) FROM products WHERE rating > {p})",
                         "date": "(SELECT COUNT(*) FROM orders WHERE due_date > {p})",
                         "datetime": "(SELECT COUNT(*) FROM orders WHERE order_date > {p})",
                         "text": "(SELECT COUNT(*) FROM orders WHERE order_no = {p})"}),
    "max": ("decimal", {"int": "(SELECT MAX(unit_price) FROM products WHERE qty_on_hand > {p})",
                        "decimal": "(SELECT MAX(unit_price) FROM products WHERE unit_price < {p})",
                        "money": "(SELECT MAX(unit_price) FROM products WHERE unit_price < {p})"}),
    "case": ("int", {"int": "CASE WHEN EXISTS (SELECT 1 FROM products WHERE qty_on_hand > {p}) THEN 1 ELSE 0 END",
                     "decimal": "CASE WHEN EXISTS (SELECT 1 FROM products WHERE unit_price > {p}) THEN 1 ELSE 0 END",
                     "money": "CASE WHEN {p} > 0 THEN 1 ELSE 0 END",
                     "date": "CASE WHEN EXISTS (SELECT 1 FROM orders WHERE due_date = {p}) THEN 1 ELSE 0 END",
                     "text": "CASE WHEN EXISTS (SELECT 1 FROM orders WHERE order_no = {p}) THEN 1 ELSE 0 END"}),
}
# declared types of the second variable of a link chain (the forms that copy their source: the range guard of
# tinyint, smallint, int and bigint, the bit CASE; and forms that do not)
LINK_DECLARED = ["int", "tinyint", "smallint", "bigint", "bit", "decimal(5,1)", "money", "float", "varchar(11)"]
# three-variable chains: the middle variable per start family (a copy), and the last variable (a copy or a
# subquery link)
CHAIN_MID = {"int": ["tinyint", "bigint"], "decimal": ["tinyint", "decimal(5,1)"], "money": ["int", "smallmoney"],
             "float": ["int", "smallint"], "date": ["datetime", "date"], "datetime": ["date", "smalldatetime"],
             "text": ["varchar(3)", "char(6)"]}
CHAIN_LAST = ["tinyint", "smallint", "bit", "decimal(5,1)", "varchar(20)", "date"]
# the B-1 inputs and variants
CHAIN_NAMED = [
    ("b1_total", "DECLARE @min int = (SELECT MIN(qty_on_hand) FROM products); DECLARE @total int = (SELECT "
                 "SUM(qty_on_hand) FROM products WHERE qty_on_hand > @min AND qty_on_hand < 1000); SELECT @total AS t "
                 "FROM orders WHERE order_id = 1001", ()),
    ("b1_total_overflow", "DECLARE @min int = (SELECT MIN(qty_on_hand) FROM products); DECLARE @total int = (SELECT "
                          "SUM(qty_on_hand) FROM products WHERE qty_on_hand > @min); SELECT @total AS t FROM orders "
                          "WHERE order_id = 1001", ()),
    ("b1_has", "DECLARE @min int = (SELECT MIN(qty_on_hand) FROM products); DECLARE @has bit = CASE WHEN EXISTS "
               "(SELECT 1 FROM products WHERE qty_on_hand > @min) THEN 1 ELSE 0 END; SELECT @has AS h FROM orders "
               "WHERE order_id = 1001", ()),
    ("b1_has_none", "DECLARE @max int = (SELECT MAX(qty_on_hand) FROM products); DECLARE @has bit = CASE WHEN EXISTS "
                    "(SELECT 1 FROM products WHERE qty_on_hand > @max) THEN 1 ELSE 0 END; SELECT @has AS h FROM "
                    "orders WHERE order_id = 1001", ()),
    ("b1_smallint_tinyint", "DECLARE @a decimal(10,2) = (SELECT AVG(unit_price) FROM products WHERE product_id < 9); "
                            "DECLARE @t tinyint = @a; DECLARE @s smallint = @t; SELECT @s AS s FROM orders WHERE "
                            "order_id = 1001", ()),
    ("b1_tinyint_overflow", "DECLARE @a decimal(10,2) = (SELECT AVG(unit_price) FROM products); DECLARE @t tinyint = "
                            "@a; DECLARE @s smallint = @t; SELECT @s AS s FROM orders WHERE order_id = 1001", ()),
    ("b1_bit_avg", "DECLARE @avg decimal(10,2) = (SELECT AVG(unit_price) FROM products); DECLARE @b bit = @avg; "
                   "SELECT @b AS b FROM orders WHERE order_id = 1001", ()),
    ("b1_bit_avg_zero", "DECLARE @avg decimal(10,2) = (SELECT AVG(unit_price) FROM products WHERE product_id = 13); "
                        "DECLARE @b bit = @avg; SELECT @b AS b FROM orders WHERE order_id = 1001", ()),
    ("b1_three", "DECLARE @a int = (SELECT MIN(qty_on_hand) FROM products); DECLARE @b tinyint = (SELECT COUNT(*) "
                 "FROM products WHERE qty_on_hand > @a); DECLARE @c bit = @b; SELECT @a AS a, @b AS b, @c AS c FROM "
                 "orders WHERE order_id = 1001", ()),
    ("b1_used_in_query", "DECLARE @a int = (SELECT MIN(qty_on_hand) FROM products); DECLARE @b tinyint = (SELECT "
                         "COUNT(*) FROM products WHERE qty_on_hand > @a); SELECT order_id FROM orders WHERE order_id "
                         "- 1000 <= @b ORDER BY order_id", ()),
]


def _family_of(tsql, declared):
    return tsql.V01_FAMILIES.get(tsql.build_type(declared).this, "other")


def _cell_of(tsql, declared, family):
    """The V01 cell for a value of ``family`` into ``declared`` (None: not a row), and whether it is refused."""
    cls = tsql._v01_class(tsql.build_type(declared))
    cell = tsql.V01_TABLE.get(cls, {}).get(("value", family)) if cls else None
    return cell, cell is None or isinstance(cell, tuple)


def _int_text_refused(tsql, declared, source_declared):
    """The int_text cell refuses a text variable shorter than the digits of the integer source type."""
    dtype = tsql.build_type(declared)
    if tsql._v01_class(dtype) not in ("varchar", "char"):
        return False
    length = tsql.text_length(dtype)
    source = tsql.build_type(source_declared).this if source_declared else None
    return isinstance(length, int) and length < tsql.INT_DIGITS.get(source, 20)


def _chain_case(name, why, decls, select, refused, oracle_time=False):
    expect = {t: ({"refuse": "R25"} if refused or (oracle_time and t == "oracle") else {}) for t in ("oracle",
                                                                                                  "postgres")}
    return {"category": "query", "id": "matrix_v01_chain_%s" % name, "rules": ["V01"], "why": why,
            "tsql": "%s SELECT %s %s" % (" ".join(decls), select, ROW), "expect": expect}


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def v01_chain_cases(tsql):
    out = []
    # two variables, a copy: every "value" cell of a family that a variable can hold, with a variable as the source
    for cls, row in tsql.V01_TABLE.items():
        declared_list = ["money", "smallmoney"] if cls == "money" else DECLARED[cls]
        for (kind, family), cell in sorted(row.items()):
            if kind != "value" or family not in CHAIN_START:
                continue
            refused = isinstance(cell, tuple)
            start = CHAIN_START[family]
            for declared in DECLARED_FOR.get((cls, kind, family), declared_list)[:1 if refused else None]:
                no = refused or (cell == "int_text" and _int_text_refused(tsql, declared, start))
                decls, names = [], []
                for i, source in enumerate(VALUE[family]):
                    decls.append("DECLARE @a%d %s = %s; DECLARE @v%d %s = @a%d;" % (i + 1, start, source, i + 1,
                                                                                    declared, i + 1))
                    names.append("@v%d AS v%d" % (i + 1, i + 1))
                out.append(_chain_case("copy_%s_%s_%s" % (cls, family, _slug(declared)),
                                       "V01 chain: %s variable from a query, copied into %s: cell (%s, value, %s) %s"
                                       % (start, declared, cls, family, "refused" if no else cell),
                                       decls, ", ".join(names), no, oracle_time=cls == "time"))
    # two variables, a link that uses the earlier variable inside a query or a CASE (and the forms that copy it)
    for link, (link_family, templates) in sorted(CHAIN_LINKS.items()):
        for family, template in sorted(templates.items()):
            start = CHAIN_START[family]
            for declared in LINK_DECLARED:
                cell, refused = _cell_of(tsql, declared, link_family)
                refused = refused or (cell == "int_text" and _int_text_refused(tsql, declared, "int"))
                decls, names = [], []
                for i, source in enumerate(VALUE[family]):
                    decls.append("DECLARE @a%d %s = %s; DECLARE @v%d %s = %s;" % (
                        i + 1, start, source, i + 1, declared, template.format(p="@a%d" % (i + 1))))
                    names.append("@v%d AS v%d" % (i + 1, i + 1))
                out.append(_chain_case("%s_%s_%s" % (link, family, _slug(declared)),
                                       "V01 chain: %s variable used in a %s link into %s: cell (%s, value, %s)"
                                       % (start, link, declared, declared, link_family), decls, ", ".join(names),
                                       refused))
    # three variables: a copy, a subquery or a CASE, then a copy or a subquery
    for family, mids in sorted(CHAIN_MID.items()):
        start = CHAIN_START[family]
        firsts = [("copy", mid) for mid in mids]
        if family in CHAIN_LINKS["subquery"][1]:
            firsts.append(("subquery", "int"))
        if family in CHAIN_LINKS["case"][1]:
            firsts.append(("case", "tinyint"))
        for link1, mid in firsts:
            if link1 == "copy":
                cell1, no1 = _cell_of(tsql, mid, family)
                no1 = no1 or (cell1 == "int_text" and _int_text_refused(tsql, mid, start))
            else:
                cell1, no1 = _cell_of(tsql, mid, "int")
            mid_family = _family_of(tsql, mid)
            seconds = [("copy", last) for last in CHAIN_LAST]
            if mid_family in CHAIN_LINKS["subquery"][1]:
                seconds.append(("subquery", "smallint"))
            for link2, last in seconds:
                if link2 == "copy":
                    cell2, no2 = _cell_of(tsql, last, mid_family)
                    no2 = no2 or (cell2 == "int_text" and _int_text_refused(tsql, last, mid))
                else:
                    cell2, no2 = _cell_of(tsql, last, "int")
                decls, names = [], []
                for i, source in enumerate(VALUE[family][:2]):
                    a, b, c = "@a%d" % (i + 1), "@b%d" % (i + 1), "@c%d" % (i + 1)
                    first = a if link1 == "copy" else CHAIN_LINKS[link1][1][family].format(p=a)
                    second = b if link2 == "copy" else CHAIN_LINKS[link2][1][mid_family].format(p=b)
                    decls.append("DECLARE %s %s = %s; DECLARE %s %s = %s; DECLARE %s %s = %s;" % (
                        a, start, source, b, mid, first, c, last, second))
                    names.append("%s AS c%d" % (c, i + 1))
                out.append(_chain_case("three_%s_%s_%s_%s_%s" % (family, link1, _slug(mid), link2, _slug(last)),
                                       "V01 chain of three: %s from a query, %s into %s (%s), %s into %s (%s)" % (
                                           start, link1, mid, "refused" if no1 else cell1, link2, last,
                                           "refused" if no2 else cell2), decls, ", ".join(names), no1 or no2))
    for name, text, refused_on in CHAIN_NAMED:
        out.append({"category": "query", "id": "matrix_v01_chain_named_%s" % name, "rules": ["V01"],
                    "why": "V01 chain: a reported input", "tsql": text,
                    "expect": {t: ({"refuse": "R25"} if t in refused_on else {}) for t in ("oracle", "postgres")}})
    return out


# -- The report inputs and the dimensions of the blocking items (ids matrix_*) ---------------------------

def _expect_of(given, schema_skip=None):
    """The expectation per target of an entry of tools/tsql_reported_inputs.py (or of a named list below)."""
    given = dict(given or {})
    expect = {t: dict(given.pop(t, {})) for t in ("oracle", "postgres")}
    if schema_skip:
        expect["postgres"] = expect["postgres"] or {"skip": schema_skip}
    return expect, given


def _named_case(prefix, name, text, given, why, schema_skip=None, category="query"):
    expect, extra = _expect_of(given, schema_skip)
    case = {"category": category, "id": "%s%s" % (prefix, name), "rules": ["V01", "L06"], "why": why, "tsql": text,
            "expect": expect}
    if extra.get("options"):
        case["options"] = extra["options"]
    if extra.get("schema"):
        case["schema"] = extra["schema"]
    return case


def reported_input_cases():
    """Every reported input (tools/tsql_reported_inputs.py)."""
    sys.path.insert(0, str(TOOL_DIR / "tools"))
    import tsql_reported_inputs as vin
    out = []
    for group, how in (("fixture", "as reported"), ("adapted", "adapted to the fixture tables")):
        for entry in vin.FIXTURE_INPUTS if group == "fixture" else vin.ADAPTED_INPUTS:
            name, text = entry[:2]
            given = entry[2] if len(entry) > 2 else vin.FIXTURE_EXPECT.get(name) if group == "fixture" else None
            out.append(_named_case("matrix_vin_", name, text, given, "reported input (%s, %s)" % (how, name)))
    for name, text, *rest in vin.SCHEMAS_INPUTS:
        given = dict(rest[0]) if rest else {}
        given.setdefault("options", {"charset": "WE8MSWIN1252"})
        out.append(_named_case("matrix_vin_", name, text, given, "reported input (L04 over a link)",
                               schema_skip="the case reads the Oracle catalogue with links", category="schemas"))
    return out


# aggregate sources into each number type. Each source is (T-SQL, SQL Server value >= 0);
# the AVG of an integer column truncates toward zero on SQL Server (order 1007: qty 3 and 2 -> 2; order 1012: 3, 15
# and 2 -> 6; 2 - qty of order 1007 -> 0, the target computes -0.5). A negative value is not used for tinyint.
AGG_SOURCES = {
    ("avg", "int"): [("(SELECT AVG(qty) FROM order_lines WHERE order_id = 1007)", True),
                     ("(SELECT AVG(qty) FROM order_lines WHERE order_id = 1012)", True),
                     ("(SELECT AVG(0 - qty) FROM order_lines WHERE order_id = 1007)", False),
                     # AVG of 1 and 0 is 0 on SQL Server and 0.5 on the targets, so a bit
                     # variable is 0 only with the TRUNC
                     ("(SELECT AVG(qty) FROM order_lines WHERE order_id IN (1003, 1011) AND line_no = 1)", True)],
    ("sum", "int"): [("(SELECT SUM(qty) FROM order_lines WHERE order_id = 1007)", True),
                     ("(SELECT SUM(qty) FROM order_lines WHERE order_id = 1009)", True),
                     ("(SELECT SUM(0 - qty) FROM order_lines WHERE order_id = 1012)", False)],
    ("min", "int"): [("(SELECT MIN(qty) FROM order_lines WHERE order_id = 1012)", True),
                     ("(SELECT MIN(qty) FROM order_lines WHERE order_id = 1009)", False)],
    ("max", "int"): [("(SELECT MAX(qty) FROM order_lines WHERE order_id = 1007)", True),
                     ("(SELECT MAX(qty) FROM order_lines WHERE order_id = 1005)", False)],
    ("count", "int"): [("(SELECT COUNT(*) FROM order_lines WHERE order_id = 1006)", True),
                       ("(SELECT COUNT(qty) FROM order_lines WHERE order_id = 1007)", True),
                       ("(SELECT COUNT(*) FROM order_lines WHERE order_id = 1)", True)],
    ("avg", "decimal"): [("(SELECT AVG(unit_price) FROM order_lines WHERE order_id = 1012)", True),
                         ("(SELECT AVG(unit_price) FROM order_lines WHERE order_id = 1006)", True),
                         ("(SELECT AVG(0 - unit_price) FROM order_lines WHERE order_id = 1006)", False)],
    ("sum", "decimal"): [("(SELECT SUM(unit_price) FROM order_lines WHERE order_id = 1012)", True),
                         ("(SELECT SUM(0 - unit_price) FROM order_lines WHERE order_id = 1006)", False)],
    ("min", "decimal"): [("(SELECT MIN(unit_price) FROM order_lines WHERE order_id = 1006)", True),
                         ("(SELECT MIN(unit_price) FROM order_lines WHERE order_id = 1012)", False)],
    ("max", "decimal"): [("(SELECT MAX(unit_price) FROM order_lines WHERE order_id = 1012)", True)],
    ("avg", "money"): [("(SELECT AVG(total_amount) FROM orders WHERE order_id IN (1003, 1009))", True),
                       ("(SELECT AVG(total_amount) FROM orders WHERE order_id IN (1001, 1002))", True),
                       ("(SELECT AVG(total_amount) FROM orders WHERE order_id IN (1005, 1008))", False)],
    ("sum", "money"): [("(SELECT SUM(total_amount) FROM orders WHERE order_id < 1004)", True),
                       ("(SELECT SUM(total_amount) FROM orders WHERE order_id IN (1005, 1008))", False)],
    ("min", "money"): [("(SELECT MIN(total_amount) FROM orders WHERE order_id IN (1003, 1009))", True),
                       ("(SELECT MIN(total_amount) FROM orders WHERE order_id < 1006)", False)],
    ("max", "money"): [("(SELECT MAX(total_amount) FROM orders WHERE order_id IN (1003, 1009))", True)],
}
AGG_DECLARED = ["tinyint", "smallint", "int", "bigint", "decimal(10,2)", "money", "smallmoney", "bit", "float",
                "varchar(20)"]
# an AVG of an integer value into a decimal, money or float variable has the fraction of a plain AVG
AGG_P2 = {"decimal", "money", "float"}
P2_LEN = "P2: LEN is LENGTH(CAST(x AS CLOB)) on Oracle, which MAX and AVG cannot read (ORA-00932; the X rules of P2)"
P3_DATEDIFF = "P3: DATEDIFF on Oracle needs the D rules of rule group P3"
# G1 forms: an expression around AVG(int) (the TRUNC belongs to the AVG, not to the expression), SET and SELECT @v =
AVG_FORMS = [
    ("plus_crossing_zero", "DECLARE @i int = (SELECT AVG(2 - qty) + 1 FROM order_lines WHERE order_id = 1007); SELECT "
                           "@i AS i FROM orders WHERE order_id = 1001"),
    ("times_two", "DECLARE @i int = (SELECT AVG(qty) * 2 FROM order_lines WHERE order_id = 1007); SELECT @i AS i FROM "
                  "orders WHERE order_id = 1001"),
    # Order 1012 (AVG 6 on SQL Server, 6.67 on the targets) gives 9 with the TRUNC, 10 without
    ("times_decimal", "DECLARE @i int = (SELECT AVG(qty) * 1.5 FROM order_lines WHERE order_id = 1012); SELECT @i AS "
                      "i FROM orders WHERE order_id = 1001"),
    ("case", "DECLARE @i int = (SELECT AVG(CASE WHEN qty > 2 THEN qty ELSE 0 END) FROM order_lines WHERE order_id = "
             "1012); SELECT @i AS i FROM orders WHERE order_id = 1001"),
    ("set", "DECLARE @i int; SET @i = (SELECT AVG(qty) FROM order_lines WHERE order_id = 1007); SELECT line_no FROM "
            "order_lines WHERE order_id = 1007 AND qty >= @i ORDER BY line_no"),
    ("select_assign", "DECLARE @i int; SELECT @i = AVG(qty) FROM order_lines WHERE order_id = 1007; SELECT line_no FROM "
                      "order_lines WHERE order_id = 1007 AND qty >= @i ORDER BY line_no"),
    ("select_assign_tinyint", "DECLARE @t tinyint; SELECT @t = AVG(qty) FROM order_lines WHERE order_id = 1012; SELECT "
                              "@t AS t FROM orders WHERE order_id = 1001"),
    # AVG of 1 and 0 (two rows) is 0 on SQL Server; without the TRUNC the bit would be 1
    ("bit_half", "DECLARE @b bit = (SELECT AVG(qty) FROM order_lines WHERE order_id IN (1003, 1011) AND line_no = 1); "
                 "SELECT @b AS b FROM orders WHERE order_id = 1001"),
    # AVG(qty * 10) of order 1004 is 505, Msg 220 for tinyint (no int SUM overflow first)
    ("tinyint_over", "DECLARE @t tinyint = (SELECT AVG(qty * 10) FROM order_lines WHERE order_id = 1004); SELECT @t "
                     "AS t FROM orders WHERE order_id = 1001"),
    ("len_into_int", "DECLARE @i int = (SELECT AVG(LEN(sku)) FROM products); SELECT @i AS i FROM orders WHERE "
                     "order_id = 1001", {"oracle": {"skip": P2_LEN}}),
    ("copy_chain", "DECLARE @a int = (SELECT AVG(qty) FROM order_lines WHERE order_id = 1012); DECLARE @b int = @a * "
                   "2; SELECT @a AS a, @b AS b FROM orders WHERE order_id = 1001"),
]


def v01_aggregate_cases(tsql):
    out = []
    for (agg, family), sources in AGG_SOURCES.items():
        for declared in AGG_DECLARED:
            usable = [text for text, nonneg in sources if nonneg or declared != "tinyint"]
            cell, refused = _cell_of(tsql, declared, family)
            refused = refused or (cell == "int_text" and _int_text_refused(tsql, declared, "int"))
            cls = tsql._v01_class(tsql.build_type(declared))
            usable = usable[:1] if refused else usable
            decls = " ".join("DECLARE @v%d %s = %s;" % (i + 1, declared, text) for i, text in enumerate(usable))
            select = ", ".join("@v%d AS v%d" % (i + 1, i + 1) for i in range(len(usable)))
            if refused:
                expect = {t: {"refuse": "R25"} for t in ("oracle", "postgres")}
            elif agg == "avg" and family == "int" and cls in AGG_P2 | {"money"}:
                expect = {t: {"skip": AGG_SKIP} for t in ("oracle", "postgres")}
            else:
                expect = {t: {} for t in ("oracle", "postgres")}
            out.append({"category": "query", "id": "matrix_v01_agg_%s_%s_%s" % (agg, family, _slug(declared)),
                        "rules": ["V01"],
                        "why": "%s of a %s value into %s: cell (%s, value, %s) %s" % (
                            agg.upper(), family, declared, cls, family, "refused" if refused else cell),
                        "tsql": "%s SELECT %s %s" % (decls, select, ROW), "expect": expect})
    for name, text, *given in AVG_FORMS:
        expect, _ = _expect_of(given[0] if given else None)
        out.append({"category": "query", "id": "matrix_v01_agg_form_%s" % name, "rules": ["V01"],
                    "why": "AVG of an integer value inside an expression, SET or SELECT @v = (%s)" % name,
                    "tsql": text, "expect": expect})
    return out


AGG_SKIP = ("P2: AVG of an integer value is an integer on SQL Server (it truncates); a decimal, money or float "
            "variable gets the value of a plain AVG, which keeps the fraction until the X rules of rule group P2")
R25 = {"oracle": {"refuse": "R25"}, "postgres": {"refuse": "R25"}}
SKIP_P2 = {"oracle": {"skip": AGG_SKIP}, "postgres": {"skip": AGG_SKIP}}

# a variable in every clause of a SELECT assignment (and a variable of each source kind)
SELECT_ASSIGN = [
    ("where_literal", "DECLARE @a int = 5; DECLARE @b int; SELECT @b = COUNT(*) FROM products WHERE qty_on_hand > @a; "
                      "SELECT @b AS b FROM orders WHERE order_id = 1001"),
    ("where_query", "DECLARE @a int = (SELECT MIN(qty_on_hand) FROM products WHERE qty_on_hand > 0); DECLARE @b int; "
                    "SELECT @b = COUNT(*) FROM products WHERE qty_on_hand > @a; SELECT @a AS a, @b AS b FROM orders "
                    "WHERE order_id = 1001"),
    # 'SHIPPED' has no case or blank variant in the fixture (SQL Server would also count 'paid' and 'Paid ': T04)
    ("where_text", "DECLARE @s varchar(10) = 'SHIPPED'; DECLARE @n int; SELECT @n = COUNT(*) FROM orders WHERE status = "
                   "@s; SELECT @n AS n FROM orders WHERE order_id = 1001"),
    ("where_date", "DECLARE @d date = '2024-03-31'; DECLARE @n int; SELECT @n = COUNT(*) FROM orders WHERE due_date = "
                   "@d; SELECT @n AS n FROM orders WHERE order_id = 1001"),
    ("join_on", "DECLARE @q int = 2; DECLARE @n int; SELECT @n = COUNT(*) FROM orders o JOIN order_lines l ON "
                "l.order_id = o.order_id AND l.qty > @q WHERE o.order_id < 1010; SELECT @n AS n FROM orders WHERE "
                "order_id = 1001"),
    # TOP 1 of the groups in the order of SUM: SQL Server computes the SUM of every group before it
    # sorts (an int overflow in any group is an error), the range guard of the target tests one group: refused
    ("group_by", "DECLARE @k int = 0; DECLARE @t int; SELECT TOP 1 @t = SUM(qty) FROM order_lines WHERE order_id < "
                 "1010 GROUP BY order_id + @k ORDER BY SUM(qty) DESC; SELECT @t AS t FROM orders WHERE order_id = "
                 "1001", {"oracle": {"refuse": "R25"}, "postgres": {"refuse": "R25"}}),
    ("having", "DECLARE @k int = 2; DECLARE @o int; SELECT TOP 1 @o = order_id FROM order_lines GROUP BY order_id "
               "HAVING COUNT(*) > @k ORDER BY order_id; SELECT @o AS o FROM orders WHERE order_id = 1001"),
    ("order_by", "DECLARE @t int = 6; DECLARE @p int; SELECT TOP 1 @p = product_id FROM products WHERE qty_on_hand IS "
                 "NOT NULL ORDER BY ABS(qty_on_hand - @t), product_id; SELECT @p AS p FROM orders WHERE order_id = "
                 "1001"),
    ("order_by_last_row", "DECLARE @a int = 5; DECLARE @p int; SELECT @p = product_id FROM products WHERE qty_on_hand "
                          "> @a ORDER BY product_id; SELECT @p AS p FROM orders WHERE order_id = 1001"),
    ("select_expression", "DECLARE @a int = 5; DECLARE @b int; SELECT @b = MAX(qty_on_hand) + @a FROM products WHERE "
                          "qty_on_hand < 1000; SELECT @b AS b FROM orders WHERE order_id = 1001"),
    ("unique_key", "DECLARE @id int = 1005; DECLARE @c int; SELECT @c = customer_id FROM orders WHERE order_id = @id; "
                   "SELECT @c AS c FROM orders WHERE order_id = 1001"),
    ("unique_key_query", "DECLARE @id int = (SELECT MIN(order_id) FROM orders WHERE status = 'CANCEL'); DECLARE @c int; "
                         "SELECT @c = customer_id FROM orders WHERE order_id = @id; SELECT @c AS c FROM orders WHERE "
                         "order_id = 1001"),
    ("top_where", "DECLARE @id int = 1004; DECLARE @c int; SELECT TOP 1 @c = customer_id FROM orders WHERE order_id >= "
                  "@id ORDER BY order_id; SELECT @c AS c FROM orders WHERE order_id = 1001"),
    ("two_variables", "DECLARE @k int = 1006; DECLARE @a int; DECLARE @b int; SELECT @a = MIN(qty), @b = MAX(qty) FROM "
                      "order_lines WHERE order_id = @k; SELECT @a AS a, @b AS b FROM orders WHERE order_id = 1001"),
    ("earlier_value_kept", "DECLARE @k int = 1; DECLARE @p int = 99; SELECT @p = product_id FROM products WHERE "
                           "product_id = @k + 100; SELECT @p AS p FROM orders WHERE order_id = 1001"),
    ("no_from_where", "DECLARE @k int = 2; DECLARE @v int = 7; SELECT @v = 5 WHERE @k > 1; SELECT @v AS v FROM orders "
                      "WHERE order_id = 1001"),
    ("chain_of_assignments", "DECLARE @a int; DECLARE @b int; DECLARE @c int; SELECT @a = MIN(qty) FROM order_lines "
                             "WHERE order_id = 1012; SELECT @b = MAX(qty) FROM order_lines WHERE qty > @a AND order_id "
                             "= 1012; SELECT @c = COUNT(*) FROM order_lines WHERE qty BETWEEN @a AND @b; SELECT @a AS "
                             "a, @b AS b, @c AS c FROM orders WHERE order_id = 1001"),
    ("in_list_variable", "DECLARE @x int = 1003; DECLARE @n int; SELECT @n = COUNT(*) FROM orders WHERE order_id IN "
                         "(@x, @x + 1); SELECT @n AS n FROM orders WHERE order_id = 1001"),
    ("subquery_variable", "DECLARE @q int = 10; DECLARE @n int; SELECT @n = COUNT(*) FROM orders o WHERE EXISTS "
                          "(SELECT 1 FROM order_lines l WHERE l.order_id = o.order_id AND l.qty >= @q); SELECT @n AS n "
                          "FROM orders WHERE order_id = 1001"),
]


def v01_select_assign_cases():
    return [{"category": "query", "id": "matrix_v01_sela_%s" % entry[0], "rules": ["V01"],
             "why": "a variable in a SELECT assignment (%s)" % entry[0], "tsql": entry[1],
             "expect": dict(entry[2]) if len(entry) > 2 else {t: {} for t in ("oracle", "postgres")}}
            for entry in SELECT_ASSIGN]


# chains of 2 to 8 guarded links (each link reads the one before it), with SQL Server
# results; check_tsql.py asserts their size and time
def chain_texts(kind, links):
    if kind == "money":
        decls = ["DECLARE @v0 money = (SELECT SUM(total_amount) FROM orders WHERE order_id < 1004);"]
        steps = ["* 0.94", "- 1.5", "* 1.06", "+ 0.25"]
        for i in range(1, links + 1):
            decls.append("DECLARE @v%d money = @v%d %s;" % (i, i - 1, steps[(i - 1) % len(steps)]))
    elif kind == "mixed":
        decls = ["DECLARE @v0 money = (SELECT MAX(total_amount) FROM orders WHERE total_amount < 100);"]
        for i in range(1, links + 1):
            decls.append("DECLARE @v%d %s = @v%d;" % (i, "smallint" if i % 2 else "smallmoney", i - 1))
    elif kind == "int":
        decls = ["DECLARE @v0 int = (SELECT SUM(qty) FROM order_lines WHERE order_id = 1006);"]
        steps = ["/ 2.0", "* 1.5", "/ 3.0", "* 2.5"]
        for i in range(1, links + 1):
            decls.append("DECLARE @v%d int = @v%d %s;" % (i, i - 1, steps[(i - 1) % len(steps)]))
    elif kind == "tinyint":
        decls = ["DECLARE @v0 decimal(10,2) = (SELECT AVG(unit_price) FROM products WHERE unit_price < 20);"]
        for i in range(1, links + 1):
            decls.append("DECLARE @v%d %s = @v%d;" % (i, "tinyint" if i % 2 else "smallint", i - 1))
    elif kind == "long_chain":
        decls = ["DECLARE @%s money = %s;" % link for link in LONG_CHAIN_LINKS[:links + 1]]
        return "%s SELECT @%s AS v %s" % (" ".join(decls), LONG_CHAIN_LINKS[links][0], ROW)
    else:  # money_calc: each link reads the two before it
        decls = ["DECLARE @%s money = %s;" % link for link in MONEY_CALC_LINKS[:links + 1]]
        return "%s SELECT @%s AS v %s" % (" ".join(decls), MONEY_CALC_LINKS[links][0], ROW)
    return "%s SELECT @v%d AS v %s" % (" ".join(decls), links, ROW)


CHAIN_KINDS = ("money", "mixed", "int", "tinyint", "money_calc")
MONEY_CALC_LINKS = [("total", "(SELECT SUM(total_amount) FROM orders WHERE order_id < 1004)"), ("tax", "@total * 0.06"),
                    ("net", "@total - @tax"), ("disc", "@net * 0.1"), ("final", "@net - @disc"), ("round", "@final * 1.0"),
                    ("fee", "@final * 0.02"), ("pay", "@final + @fee"), ("due", "@pay - @tax")]
# A longer chain of a reported pattern: each link reads one or two earlier variables
LONG_CHAIN_LINKS = [("total", "(SELECT SUM(total_amount) FROM orders WHERE order_id < 1004)"), ("tax", "@total * 0.06"),
              ("net", "@total - @tax"), ("disc", "@net * 0.1"), ("final", "@net - @disc"), ("round", "@final * 1.0"),
              ("fee", "@final * 0.02"), ("pay", "@final + @fee"), ("due", "@pay - @tax"), ("adj", "@due * 0.01"),
              ("gst", "@due * 0.06"), ("grand", "@due + @gst - @adj"), ("paid", "@grand * 0.5"),
              ("bal", "@grand - @paid"), ("owed", "@bal + @adj")]


def fan_text(steps, declared="money"):
    """A fan: each step reads the step before it twice (@b = @a + @a), so the value doubles per step."""
    names = [chr(ord("a") + i) for i in range(steps + 1)]
    decls = ["DECLARE @a %s = (SELECT SUM(total_amount) FROM orders);" % declared]
    decls += ["DECLARE @%s %s = @%s + @%s;" % (names[i], declared, names[i - 1], names[i - 1]) for i in range(1, steps + 1)]
    return "%s SELECT @%s AS r %s" % (" ".join(decls), names[steps], ROW)


def v01_chain_length_cases():
    return [{"category": "query", "id": "matrix_v01_len_%s_%d" % (kind, links), "rules": ["V01"],
             "why": "a chain of %d guarded links (%s): the SQL grows linearly" % (links, kind),
             "tsql": chain_texts(kind, links), "expect": {t: {} for t in ("oracle", "postgres")}}
            for kind in CHAIN_KINDS for links in range(2, 9)]


# more inputs, with their variants
EXTRA_CASES = [
    # Oracle NUMBER and PostgreSQL numeric without precision (num_vals: SQL Server float with values that a
    # float holds exactly; the catalogue types the columns as float, as on real databases) are exact decimals
    ("g4_number_sum_decimal", "DECLARE @t decimal(18,2) = (SELECT SUM(amt) FROM num_vals); SELECT @t AS t FROM orders "
                              "WHERE order_id = 1001"),
    ("g4_number_max_money", "DECLARE @p money = (SELECT MAX(amt) FROM num_vals); SELECT @p AS p FROM orders WHERE "
                            "order_id = 1001"),
    ("g4_number_avg_decimal", "DECLARE @a decimal(10,3) = (SELECT AVG(amt) FROM num_vals); SELECT @a AS a FROM orders "
                              "WHERE order_id = 1001"),
    ("g4_number_value_decimal", "DECLARE @a decimal(6,2) = (SELECT amt FROM num_vals WHERE id = 3); SELECT @a AS a "
                                "FROM orders WHERE order_id = 1001"),
    ("g4_number_where", "DECLARE @a decimal(6,1) = (SELECT amt FROM num_vals WHERE id = 1); SELECT id FROM num_vals "
                        "WHERE amt >= @a ORDER BY id"),
    ("g4_number_int", "DECLARE @i int = (SELECT AVG(qty) FROM num_vals); SELECT @i AS i FROM orders WHERE order_id = "
                      "1001"),
    ("g4_binary_float_refused", "DECLARE @d decimal(5,2) = (SELECT rating FROM products WHERE product_id = 6); SELECT "
                                "@d AS d FROM orders WHERE order_id = 1001", R25),
    # LEN, DATEDIFF, CHARINDEX and POWER have their SQL Server types
    ("g5_len_decimal", "DECLARE @d decimal(10,2) = (SELECT MAX(LEN(sku)) FROM products); SELECT @d AS d FROM orders "
                       "WHERE order_id = 1001", {"oracle": {"skip": P2_LEN}}),
    ("g5_charindex_money", "DECLARE @m money = (SELECT CHARINDEX('-', sku) FROM products WHERE product_id = 5); SELECT "
                           "@m AS m FROM orders WHERE order_id = 1001"),
    ("g5_power_int_decimal", "DECLARE @d decimal(10,2) = (SELECT POWER(qty, 2) FROM order_lines WHERE order_id = 1006 "
                             "AND line_no = 3); SELECT @d AS d FROM orders WHERE order_id = 1001"),
    ("g5_power_decimal_money", "DECLARE @m money = (SELECT POWER(unit_price, 2) FROM order_lines WHERE order_id = 1007 "
                               "AND line_no = 1); SELECT @m AS m FROM orders WHERE order_id = 1001"),
    ("g5_power_float_refused", "DECLARE @d decimal(10,2) = (SELECT POWER(rating, 2) FROM products WHERE product_id = "
                               "6); SELECT @d AS d FROM orders WHERE order_id = 1001", R25),
    ("g5_datediff_decimal", "DECLARE @d decimal(10,2) = (SELECT DATEDIFF(day, order_date, due_date) FROM orders WHERE "
                            "order_id = 1001); SELECT @d AS d FROM orders WHERE order_id = 1001",
     {"oracle": {"skip": P3_DATEDIFF}}),
    ("g5_avg_len_decimal", "DECLARE @d decimal(10,2) = (SELECT AVG(LEN(sku)) FROM products); SELECT @d AS d FROM "
                           "orders WHERE order_id = 1001", SKIP_P2),
    # a random row assigned to more than one variable
    ("g6_random_two_variables_newid", "DECLARE @a int, @b int; SELECT TOP 1 @a = product_id, @b = qty_on_hand FROM "
                                      "products WHERE qty_on_hand IS NOT NULL ORDER BY NEWID(); SELECT COUNT(*) AS n "
                                      "FROM products WHERE product_id = @a AND qty_on_hand = @b", R25),
    ("g6_random_two_variables_rand", "DECLARE @a int; DECLARE @b int; SELECT TOP 1 @a = product_id, @b = qty_on_hand "
                                     "FROM products WHERE qty_on_hand IS NOT NULL ORDER BY RAND(); SELECT COUNT(*) AS n "
                                     "FROM products WHERE product_id = @a AND qty_on_hand = @b", R25),
    ("g6_two_variables_ordered", "DECLARE @a int; DECLARE @b int; SELECT TOP 1 @a = product_id, @b = qty_on_hand FROM "
                                 "products WHERE qty_on_hand IS NOT NULL ORDER BY qty_on_hand, product_id; SELECT "
                                 "COUNT(*) AS n FROM products WHERE product_id = @a AND qty_on_hand = @b"),
    ("g6_one_variable_random", "DECLARE @a int; SELECT TOP 1 @a = product_id FROM products WHERE qty_on_hand = 3 ORDER "
                               "BY RAND(); SELECT COUNT(*) AS n FROM products WHERE product_id = @a"),
    # an int / int division inside a float constant is an integer division first
    ("g7_decimal_int_division_float", "DECLARE @d decimal(5,2) = 7 / 2 + 1E0; SELECT @d AS d FROM orders WHERE "
                                      "order_id = 1001"),
    ("g7_bit_int_division_float", "DECLARE @b bit = 1 / 2 + 0E0; SELECT @b AS b FROM orders WHERE order_id = 1001"),
    ("g7_int_division_times_float", "DECLARE @i int = (7 / 2) * 1E0 * 1.9; SELECT @i AS i FROM orders WHERE order_id = "
                                    "1001"),
    ("g7_int_division_float_product", "DECLARE @i int = 7 / 2 * 1.5E0; SELECT @i AS i FROM orders WHERE order_id = "
                                      "1001"),
    ("g7_negative_division_float", "DECLARE @d decimal(6,2) = -7 / 2 + 0.5E0; SELECT @d AS d FROM orders WHERE "
                                   "order_id = 1001"),
    ("g7_decimal_part_before_float", "DECLARE @d decimal(8,4) = 1.9 * 1.1 * 1E0; SELECT @d AS d FROM orders WHERE "
                                     "order_id = 1001"),
    # a bit variable is an integer on PostgreSQL; a boolean column against '' is the bit FALSE there
    ("g8_bit_variable_eq_blank", "DECLARE @b bit = 0; SELECT id FROM blank_vals WHERE @b = '' ORDER BY id"),
    ("g8_bit_variable_one_eq_blank", "DECLARE @b bit = 1; SELECT id FROM blank_vals WHERE @b = '' ORDER BY id"),
    ("g8_bit_variable_isnull", "DECLARE @b bit; SELECT id, ISNULL(@b, '') AS v FROM blank_vals ORDER BY id"),
    ("g8_bit_variable_case", "DECLARE @b bit = 0; SELECT id, CASE @b WHEN '' THEN 'z' ELSE 'o' END AS v FROM "
                             "blank_vals ORDER BY id"),
    ("g8_bit_and_money_variables", "DECLARE @b bit = 0; DECLARE @m money = 0; SELECT id FROM blank_vals WHERE @b = '' "
                                   "AND @m = '' ORDER BY id"),
    ("g8_bit_variable_from_case", "DECLARE @b bit = CASE WHEN 1 = 1 THEN 0 ELSE 1 END; SELECT id FROM blank_vals WHERE "
                                  "@b = '' ORDER BY id"),
    ("g8_bit_column_refused_pg", "SELECT product_id FROM products WHERE is_active = '' ORDER BY product_id"),
    # a blank-only text next to a typed constant; CAST('' AS ..); a money literal
    ("g9_int_variable_in_blanks", "DECLARE @n int = 0; SELECT id FROM blank_vals WHERE @n IN ('  ', 5) ORDER BY id"),
    ("g9_int_literal_in_blanks", "SELECT id FROM blank_vals WHERE 0 IN ('  ', 5) ORDER BY id"),
    ("g9_int_variable_nullif_blanks", "DECLARE @n int = 0; SELECT id, CASE WHEN NULLIF(@n, '  ') IS NULL THEN 1 ELSE 0 "
                                      "END AS t FROM blank_vals ORDER BY id"),
    ("g9_int_variable_between_blanks", "DECLARE @n int = 0; SELECT id FROM blank_vals WHERE @n BETWEEN '  ' AND 3 "
                                       "ORDER BY id"),
    ("g9_int_variable_case_blanks", "DECLARE @n int = 0; SELECT id, CASE @n WHEN '  ' THEN 1 ELSE 0 END AS t FROM "
                                    "blank_vals ORDER BY id"),
    ("g9_int_variable_eq_blanks", "DECLARE @n int = 5; SELECT id FROM blank_vals WHERE @n <> '  ' ORDER BY id"),
    ("g9_int_column_eq_blanks", "SELECT product_id FROM products WHERE qty_on_hand = '  ' ORDER BY product_id"),
    ("g9_date_column_eq_blanks", "SELECT product_id FROM products WHERE launched_on > '  ' AND product_id < 8 ORDER BY "
                                 "product_id"),
    ("g9_cast_blank_numbers", "DECLARE @f varchar(10) = ''; SELECT CAST(@f AS float) AS a, CAST(@f AS money) AS b, "
                              "CAST(@f AS bit) AS c, CAST(@f AS real) AS d, CAST(@f AS smallmoney) AS e, CAST(@f AS "
                              "int) AS f FROM orders WHERE order_id = 1001"),
    ("g9_cast_blank_decimal_refused", "DECLARE @f varchar(10) = ''; SELECT CAST(@f AS decimal(5,2)) AS a FROM orders "
                                      "WHERE order_id = 1001", R25),
    ("g9_money_literal_eq_blank", "SELECT order_id FROM orders WHERE $2.5 = '' AND order_id < 1004 ORDER BY order_id"),
    ("g9_money_literal_neq_blank", "SELECT order_id FROM orders WHERE $2.5 <> '' AND order_id < 1004 ORDER BY "
                                   "order_id"),
    ("g9_money_zero_eq_blank", "SELECT order_id FROM orders WHERE $0 = '' AND order_id < 1004 ORDER BY order_id"),
]
EXTRA_WHY = {
    "g4": "Oracle NUMBER and PostgreSQL numeric without precision are exact decimals",
    "g5": "LEN, DATEDIFF, CHARINDEX and POWER have their SQL Server types",
    "g6": "a random row assigned to more than one variable",
    "g7": "an int / int division inside a float constant is an integer division first",
    "g8": "a bit variable is an integer on PostgreSQL; a boolean column against '' is the bit FALSE there",
    "g9": "a blank-only text next to a typed constant; CAST('' AS ..); a money literal",
}


def extra_cases():
    out = []
    for entry in EXTRA_CASES:
        name, text = entry[:2]
        given = entry[2] if len(entry) > 2 else None
        why = EXTRA_WHY[name.split("_")[0]] + (PG_EDGE_WHY if name == "g8_bit_column_refused_pg" else "")
        out.append(_named_case("matrix_", name, text, given, why))
    return out


# -- -------------------------------------------------------------------------------

R06 = {"oracle": {"refuse": "R06"}, "postgres": {"refuse": "R06"}}
P2_X20 = ("P2: POWER of a decimal first argument has the decimal type of its argument on SQL Server; its value keeps "
          "the precision of the target until X20 of rule group P2")
P2_CONVERT = "P2: CONVERT(type, x) on Oracle needs the X rules of rule group P2"
P3_DATE = "P3: DATEPART, YEAR, MONTH and DAY on Oracle need the D rules of rule group P3"
P2_LEFT = "P2: LEFT on Oracle is a function rule of rule group P2"
T02_SKIP_TEXT = "T02 (P4): PostgreSQL compares the trailing blanks of a char(n) text"
# H1 and the new matrix dimension: in a SELECT assignment the source reads no target, the same target, an earlier
# target or a later target, crossed with the rows of the statement (none of a unique filter, one of a unique filter,
# TOP 1 over a unique order, an aggregate, many). SQL Server assigns row by row and left to right; over more than
# one row a read of a target is undefined (Microsoft) and refused (R06); in one row an earlier target reads its new
# value. order_lines of order 1012: qty 3, 15, 2 at line_no 1, 2, 3.
SELA_READS = {"none": ("@a = qty", "@b = line_no", "@a = MAX(qty)", "@b = COUNT(*)"),
              "same": ("@a = @a + qty", "@b = line_no", "@a = @a + SUM(qty)", "@b = COUNT(*)"),
              "earlier": ("@a = qty", "@b = @a * 10", "@a = MAX(qty)", "@b = @a * 10"),
              "later": ("@a = @b + qty", "@b = line_no", "@a = @b + MIN(qty)", "@b = COUNT(*)")}
SELA_ROWS = {"zero": ("", "WHERE order_id = 1 AND line_no = 1", ""),
             "one": ("", "WHERE order_id = 1012 AND line_no = 2", ""),
             "top": ("TOP 1 ", "WHERE order_id = 1012", " ORDER BY line_no DESC"),
             "agg": ("", "WHERE order_id = 1012", ""),
             "many": ("", "WHERE order_id = 1012", " ORDER BY line_no")}


def v01_sela_dimension_cases():
    out = []
    for reads, (col_a, col_b, agg_a, agg_b) in SELA_READS.items():
        for rows, (top, where, order) in SELA_ROWS.items():
            a, b = (agg_a, agg_b) if rows == "agg" else (col_a, col_b)
            text = ("DECLARE @a int = 5; DECLARE @b int = 7; SELECT %s%s, %s FROM order_lines %s%s; SELECT @a AS a, "
                    "@b AS b, @b / 2 AS h %s" % (top, a, b, where, order, ROW))
            refused = reads != "none" and rows == "many"
            out.append({"category": "query", "id": "matrix_v01_sela_%s_%s" % (reads, rows), "rules": ["V01"],
                        "why": "a SELECT assignment whose source reads %s target, %s row(s)%s" % (
                            {"none": "no", "same": "its own", "earlier": "an earlier", "later": "a later"}[reads],
                            rows, ": refused (R06)" if refused else ""),
                        "tsql": text, "expect": R06 if refused else {t: {} for t in ("oracle", "postgres")}})
    # the last row of more rows into a type with a range: SQL Server stops on the first row out of the range (R25)
    out.append({"category": "query", "id": "matrix_v01_sela_many_guarded", "rules": ["V01"],
                "why": "fuzzer class: the last row of more rows into tinyint (SQL Server converts every row) is refused",
                "tsql": "DECLARE @a tinyint = 0; SELECT @a = qty_on_hand FROM products WHERE product_id IN (5, 6, 7) "
                        "ORDER BY product_id DESC; SELECT @a AS a %s" % ROW, "expect": R25})
    out.append({"category": "query", "id": "matrix_v01_sela_many_smallint", "rules": ["V01"],
                "why": "fuzzer class: the last row of more rows of an int column into smallint is refused",
                "tsql": "DECLARE @b smallint = 7; SELECT @b = line_no FROM order_lines WHERE order_id = 1012 ORDER BY "
                        "line_no; SELECT @b AS b %s" % ROW, "expect": R25})
    # the last row of an order with ties: two variables would read two rows (R06); one variable reads one of them
    out.append({"category": "query", "id": "matrix_v01_sela_ties_two", "rules": ["V01"],
                "why": "two variables from the last row of an order with ties are refused (R06)",
                "tsql": "DECLARE @a int, @b int; SELECT @a = qty, @b = line_no FROM order_lines WHERE order_id IN "
                        "(1007, 1012) ORDER BY order_id; SELECT @a AS a, @b AS b %s" % ROW, "expect": R06})
    out.append({"category": "query", "id": "matrix_v01_sela_top_ties_two", "rules": ["V01"],
                "why": "two variables from TOP 1 of an order with ties are refused (R06)",
                "tsql": "DECLARE @a int, @b int; SELECT TOP 1 @a = qty, @b = line_no FROM order_lines WHERE order_id "
                        "IN (1007, 1012) ORDER BY order_id; SELECT @a AS a, @b AS b %s" % ROW, "expect": R06})
    return out


# the new matrix dimension: the source of a value sits in a window, a DISTINCT, a CONVERT or an int function, into
# each number class (SQL Server value in the comment)
SOURCE_POSITIONS = [
    ("window_avg", "(SELECT TOP 1 AVG(qty) OVER (PARTITION BY order_id) FROM order_lines WHERE order_id = 1007 ORDER BY "
                   "line_no)", "avg"),  # 2
    ("window_sum_div", "(SELECT TOP 1 SUM(qty) OVER (PARTITION BY order_id) / 2 FROM order_lines WHERE order_id = 1007 "
                       "ORDER BY line_no)", "int"),  # 2
    ("window_avg_all", "(SELECT TOP 1 AVG(qty) OVER () FROM order_lines WHERE order_id = 1012 ORDER BY line_no)",
     "avg"),  # 6
    ("distinct_avg", "(SELECT AVG(DISTINCT qty) * 2 FROM order_lines WHERE order_id = 1007)", "avg"),  # 4
    ("distinct_sum", "(SELECT SUM(DISTINCT qty) FROM order_lines WHERE order_id = 1003)", "int"),  # 1
    ("cast_avg", "(SELECT AVG(CAST(qty AS int)) FROM order_lines WHERE order_id = 1007)", "avg"),  # 2
    ("convert_avg", "(SELECT AVG(CONVERT(int, qty)) FROM order_lines WHERE order_id = 1007)", "avg_convert"),  # 2
    ("datepart_avg", "(SELECT AVG(DATEPART(day, order_date)) FROM orders WHERE order_id < 1004)", "avg_date"),  # 20
    ("month_avg", "(SELECT AVG(MONTH(due_date)) * 2 FROM orders WHERE order_id IN (1001, 1002))", "avg_date"),  # 4
    ("ascii_avg", "(SELECT AVG(ASCII(sku)) FROM products WHERE product_id IN (5, 6, 8))", "avg"),  # 80
    ("pow_half", "(SELECT POWER(qty, 0.5) FROM order_lines WHERE order_id = 1006 AND line_no = 1)", "int"),  # 2
    ("pow_minus", "(SELECT POWER(qty, -1) FROM order_lines WHERE order_id = 1006 AND line_no = 1)", "int"),  # 0
    ("pow_literal", "POWER(10, -2)", "int"),  # 0
    ("pow_decimal", "(SELECT POWER(unit_price, 0.5) FROM order_lines WHERE order_id = 1007 AND line_no = 1)",
     "pow_decimal"),  # 1.5811
]
POSITION_DECLARED = ["tinyint", "smallint", "int", "bigint", "bit", "varchar(20)", "decimal(10,2)", "money", "float"]


def v01_source_position_cases():
    out = []
    for name, source, kind in SOURCE_POSITIONS:
        for declared in POSITION_DECLARED:
            cls = "int" if declared in ("tinyint", "smallint", "int", "bigint") else declared.split("(")[0]
            use = ", @v / 2 AS h" if cls in ("int", "bit") else ""
            expect = {t: {} for t in ("oracle", "postgres")}
            if kind.startswith("avg") and cls in ("decimal", "money", "float"):
                expect = {t: {"skip": AGG_SKIP} for t in ("oracle", "postgres")}
            elif kind == "pow_decimal" and cls in ("decimal", "money", "float"):
                expect = {t: {"skip": P2_X20} for t in ("oracle", "postgres")}
            elif kind == "pow_decimal" and cls == "varchar":
                expect = R25  # a decimal value into varchar: SQL Server writes it in its own format (V01 style)
            elif kind == "avg_convert":
                expect["oracle"] = {"skip": P2_CONVERT}
            elif kind == "avg_date":
                expect["oracle"] = {"skip": P3_DATE}
            out.append({"category": "query", "id": "matrix_v01_src_%s_%s" % (name, _slug(declared)), "rules": ["V01"],
                        "why": "a value from %s into %s" % (name.replace("_", " "), declared),
                        "tsql": "DECLARE @v %s = %s; SELECT @v AS v%s %s" % (declared, source, use, ROW),
                        "expect": expect})
    return out


# an integer division of a guarded integer variable, in a value, the select list and WHERE (reported
# inputs), and an int variable as a LEFT, SUBSTRING or REPLICATE argument
H_INPUTS = [
    ("div_smallint_var_into_int", "DECLARE @a smallint = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007); "
                                  "DECLARE @h int = @a / 2; SELECT @h AS h FROM orders WHERE order_id = 1001"),
    ("div_tinyint_var_select", "DECLARE @a tinyint = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007); SELECT "
                               "@a / 2 AS h FROM orders WHERE order_id = 1001"),
    ("div_smallint_var_where", "DECLARE @a smallint = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007); SELECT "
                               "line_no FROM order_lines WHERE order_id = 1007 AND qty * 1.0 = @a / 2 + 0.5 ORDER BY "
                               "line_no"),
    ("div_int_var_oracle_guard", "DECLARE @a int = (SELECT MAX(big_qty) FROM order_lines WHERE order_id = 1007); "
                                 "SELECT @a / 2 AS h FROM orders WHERE order_id = 1001"),
    ("div_smallint_selassign", "DECLARE @a smallint; SELECT @a = MAX(qty) FROM order_lines WHERE order_id = 1007; "
                               "SELECT @a / 2 AS h FROM orders WHERE order_id = 1001"),
    ("div_bit_from_tinyint", "DECLARE @a tinyint = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007); DECLARE "
                             "@b bit = @a / 4; SELECT @b AS b FROM orders WHERE order_id = 1001"),
    ("mod_tinyint_var", "DECLARE @a tinyint = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007); SELECT @a % 2 "
                        "AS m FROM orders WHERE order_id = 1001"),
    ("div_count_int_var", "DECLARE @n int = (SELECT COUNT(*) FROM orders); SELECT @n / 2 AS h FROM orders WHERE "
                          "order_id = 1001"),
    ("div_count_int_var_where", "DECLARE @n int = (SELECT COUNT(*) FROM orders WHERE order_id < 1004); SELECT order_id "
                                "FROM orders WHERE order_id - 1000 = @n / 2 + 1 ORDER BY order_id"),
    ("div_sum_int_var", "DECLARE @s int = (SELECT SUM(qty) FROM order_lines WHERE order_id = 1007); SELECT @s / 2 AS h "
                        "FROM orders WHERE order_id = 1001"),
    ("div_avg_int_var", "DECLARE @a int = (SELECT AVG(qty) FROM order_lines WHERE order_id = 1007); SELECT @a / 2 AS h "
                        "FROM orders WHERE order_id = 1001"),
    # 'SHIPPED' has no case or blank variant in the fixture ('PAID' would also count 'paid' and 'Paid ': T04, P4)
    ("div_count_pct", "DECLARE @n int = (SELECT COUNT(*) FROM orders); DECLARE @p int = (SELECT COUNT(*) FROM orders "
                      "WHERE status = 'SHIPPED'); SELECT @p * 100 / @n AS pct FROM orders WHERE order_id = 1001"),
    ("div_zero_rows_guard", "DECLARE @a smallint = 5; SELECT @a = weight_kg FROM products WHERE product_id = 999; "
                            "SELECT @a / 2 AS u, @a AS a FROM orders WHERE order_id = 1001"),
    ("div_bigint_from_int", "DECLARE @b bigint = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1010); SELECT @b "
                            "* 2 AS h FROM orders WHERE order_id = 1001"),
    ("left_avg_int_var", "DECLARE @c int = (SELECT AVG(qty) FROM order_lines WHERE order_id = 1007); SELECT LEFT(sku, "
                         "@c) AS x FROM products WHERE product_id = 5", {"oracle": {"skip": P2_LEFT}}),
    ("substring_avg_int_var", "DECLARE @c int = (SELECT AVG(qty) FROM order_lines WHERE order_id = 1007); SELECT "
                              "SUBSTRING(sku, 1, @c) AS x FROM products WHERE product_id = 5"),
    ("left_tinyint_var", "DECLARE @c tinyint = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007); SELECT "
                         "LEFT(sku, @c) AS x FROM products WHERE product_id = 5", {"oracle": {"skip": P2_LEFT}}),
    # H1
    ("acc_int_ordered", "DECLARE @s int = 0; SELECT @s = @s + qty_on_hand FROM products WHERE qty_on_hand IS NOT NULL "
                        "ORDER BY product_id; SELECT @s AS s FROM orders WHERE order_id = 1001", R06),
    ("acc_money_ordered", "DECLARE @m money = 0; SELECT @m = @m + total_amount FROM orders WHERE total_amount IS NOT "
                          "NULL ORDER BY order_id; SELECT @m AS m FROM orders WHERE order_id = 1001", R06),
    ("acc_max_ordered", "DECLARE @m int = 0; SELECT @m = CASE WHEN qty_on_hand > @m THEN qty_on_hand ELSE @m END FROM "
                        "products WHERE qty_on_hand IS NOT NULL ORDER BY product_id; SELECT @m AS m FROM orders WHERE "
                        "order_id = 1001", R06),
    ("acc_count_ordered", "DECLARE @n int = 0; SELECT @n = @n + 1 FROM products ORDER BY product_id; SELECT @n AS n "
                          "FROM orders WHERE order_id = 1001", R06),
    ("acc_concat_fn", "DECLARE @s varchar(400) = ''; SELECT @s = CONCAT(@s, sku, ',') FROM products ORDER BY "
                      "product_id; SELECT @s AS s FROM orders WHERE order_id = 1001", R06),
    ("sela_left_to_right_unique", "DECLARE @a int = 0, @b int; SELECT @a = qty_on_hand, @b = @a * 2 FROM products "
                                  "WHERE product_id = 3; SELECT @a AS a, @b AS b FROM orders WHERE order_id = 1001"),
    ("sela_left_to_right_unique_value", "DECLARE @a int = 0, @b int; SELECT @a = qty_on_hand, @b = @a * 2 FROM "
                                        "products WHERE product_id = 6; SELECT @a AS a, @b AS b FROM orders WHERE "
                                        "order_id = 1001"),
    ("sela_left_to_right_top1", "DECLARE @a int = 0, @b int; SELECT TOP 1 @a = product_id, @b = @a + 1 FROM products "
                                "ORDER BY product_id; SELECT @a AS a, @b AS b FROM orders WHERE order_id = 1001"),
    ("sela_left_to_right_agg", "DECLARE @a int = 0, @b int; SELECT @a = MAX(qty), @b = @a + 1 FROM order_lines WHERE "
                               "order_id = 1007; SELECT @a AS a, @b AS b FROM orders WHERE order_id = 1001"),
    ("sela_left_to_right_decimal", "DECLARE @a decimal(5,1) = 0, @b int; SELECT TOP 1 @a = unit_price, @b = @a * 10 "
                                   "FROM order_lines WHERE order_id = 1012 ORDER BY line_no; SELECT @a AS a, @b AS b "
                                   "FROM orders WHERE order_id = 1001"),
    ("sela_self_ref_unique", "DECLARE @a int = 5; SELECT @a = @a + qty_on_hand FROM products WHERE product_id = 5; "
                             "SELECT @a AS a FROM orders WHERE order_id = 1001"),
    ("sela_self_ref_agg", "DECLARE @a int = 5; SELECT @a = @a + SUM(qty) FROM order_lines WHERE order_id = 1007; "
                          "SELECT @a AS a FROM orders WHERE order_id = 1001"),
    ("sela_isnull_concat_ordered", "DECLARE @s varchar(400) = NULL; SELECT @s = ISNULL(@s, '') + sku FROM products "
                                   "WHERE product_id < 5 ORDER BY product_id; SELECT @s AS s FROM orders WHERE "
                                   "order_id = 1001", R06),
    ("sela_sum_ordered_where", "DECLARE @t money = 0; SELECT @t = @t + total_amount FROM orders WHERE order_id BETWEEN "
                               "1001 AND 1003 ORDER BY order_id; SELECT @t AS t FROM orders WHERE order_id = 1001", R06),
    ("sela_where_reads_target", "DECLARE @b int = 0; SELECT @b = line_no FROM order_lines WHERE order_id = 1012 AND qty "
                                "> @b ORDER BY line_no; SELECT @b AS b FROM orders WHERE order_id = 1001", R06),
    ("sela_top_k_constant", "DECLARE @k int = 2; DECLARE @n int; SELECT TOP (@k) @n = order_id FROM orders ORDER BY "
                            "order_id; SELECT @n AS n FROM orders WHERE order_id = 1001"),
    ("sela_top_k_desc", "DECLARE @k int = 3; DECLARE @n int; SELECT TOP (@k) @n = line_no FROM order_lines WHERE "
                        "order_id = 1006 ORDER BY line_no DESC; SELECT @n AS n FROM orders WHERE order_id = 1001"),
    ("sela_top_k_more_than_rows", "DECLARE @n int; SELECT TOP 5 @n = line_no FROM order_lines WHERE order_id = 1012 "
                                  "ORDER BY line_no; SELECT @n AS n FROM orders WHERE order_id = 1001"),
    ("nofrom_left_to_right", "DECLARE @a money = 0; DECLARE @b int = 5; SELECT @a = 2.5, @b = @a + 1; SELECT @a AS a, "
                             "@b AS b FROM orders WHERE order_id = 1001"),
    # a random WHERE of a SELECT assignment without FROM
    ("nofrom_random_where", "DECLARE @a int = 0, @b int = 0; SELECT @a = 1, @b = 2 WHERE RAND() > 0.5; SELECT CASE "
                            "WHEN (@a = 1 AND @b = 2) OR (@a = 0 AND @b = 0) THEN 1 ELSE 0 END AS same FROM orders "
                            "WHERE order_id = 1001", R25),
    # TRY_CAST and TRY_CONVERT of a blank text
    ("try_cast_blank", "SELECT TRY_CAST('' AS decimal(10,2)) AS d, TRY_CONVERT(numeric(5,1), '  ') AS e, TRY_CAST('' "
                       "AS int) AS i, TRY_CONVERT(int, ' ') AS j, TRY_CAST('' AS date) AS t, TRY_CAST('' AS money) AS m "
                       "FROM orders WHERE order_id = 1001"),
    ("try_cast_blank_variable", "DECLARE @s varchar(10) = ''; SELECT TRY_CAST(@s AS decimal(5,2)) AS d, TRY_CAST(@s AS "
                                "bit) AS b FROM orders WHERE order_id = 1001"),
    # TRY_CONVERT and CONVERT to float or real of a blank text read it as CAST does (0 on SQL Server)
    ("try_cast_blank_float", "SELECT TRY_CONVERT(float, ' ') AS a, TRY_CAST(' ' AS float) AS b, TRY_CONVERT(real, '') AS "
                             "c, CONVERT(float, '  ') AS d FROM orders WHERE order_id = 1001"),
    # H10: a variable from a query in GROUP BY: Oracle has no subquery there (ORA-22818)
    ("group_by_query_variable", "DECLARE @k tinyint = (SELECT MIN(qty) FROM order_lines WHERE order_id = 1007); SELECT "
                                "MIN(order_id) AS o, COUNT(*) AS n FROM order_lines WHERE order_id < 1008 GROUP BY "
                                "order_id + @k ORDER BY o", {"oracle": {"refuse": "R25"}}),
    ("group_by_constant_variable", "DECLARE @k int = 2; SELECT MIN(order_id) AS o, COUNT(*) AS n FROM order_lines WHERE "
                                   "order_id < 1008 GROUP BY order_id + @k ORDER BY o"),
    # constant arithmetic of a money variable stays money (an integer variable rounds it)
    ("money_constant_times_int", "DECLARE @h money = 12.3456; DECLARE @v int = @h * 2; SELECT @v AS v FROM orders "
                                 "WHERE order_id = 1001"),
    ("money_constant_times_decimal", "DECLARE @h money = 12.3456; DECLARE @v int = @h * 1.5; SELECT @v AS v FROM "
                                     "orders WHERE order_id = 1001"),
    # the type lane: a bigint, smallint and char(n) literal keep their declared type on PostgreSQL
    ("literal_types", "DECLARE @b bigint = 2000000000; DECLARE @s smallint = 300; DECLARE @c char(6) = 'ab'; SELECT "
                      "@b * 2 AS b2, @s AS s, @c AS c, CASE WHEN @c = 'ab' THEN 1 ELSE 0 END AS ceq FROM orders WHERE "
                      "order_id = 1001", {"postgres": {"skip": T02_SKIP_TEXT}}),
]
def h_input_cases():
    out = []
    for entry in H_INPUTS:
        name, text = entry[:2]
        given = entry[2] if len(entry) > 2 else None
        out.append(_named_case("matrix_", name, text, given, "%s" % name.replace("_", " ")))
        out[-1]["rules"] = ["V01"] if not name.startswith("try_cast") else ["L06"]
    return out


# -- L06 -----------------------------------------------------------------------------------------------------------

# the side of each class, in the fixture: (T-SQL of the side, FROM clause)
SIDE = {
    "null": ("CAST(NULL AS varchar(10))", "FROM blank_vals"),
    "constant": ("@f", "FROM blank_vals"),
    "constant_idiom": ("LTRIM(RTRIM(@f))", "FROM blank_vals"),
    "int": ("qty_on_hand", "FROM products"), "decimal": ("unit_price", "FROM products"),
    "money": ("credit_limit", "FROM customers"),
    "float": ("rating", "FROM products"), "bit": ("is_active", "FROM products"),
    "date": ("launched_on", "FROM products"), "datetime": ("order_date", "FROM orders"),
    "other_typed": ("customer_guid", "FROM customers"),
    "null_safe": ("ISNULL(s, '')", "FROM blank_vals"), "column": ("s", "FROM blank_vals"),
    "ncolumn": ("n", "FROM blank_vals"), "expression": ("SUBSTRING(s, 1, 5)", "FROM blank_vals"),
}
# the other IN item and the BETWEEN high bound per class (a value of the type of the side)
OTHER = {"int": "'5'", "decimal": "'5'", "money": "'5'", "float": "'5'", "bit": "'1'", "date": "'2024-02-29'",
         "datetime": "'2024-03-01'", "other_typed": "'x'"}
KEY = {"FROM blank_vals": "id", "FROM products": "product_id", "FROM orders": "order_id",
       "FROM customers": "customer_id"}
SHAPE = {
    "eq": "{x} = ''", "neq": "{x} <> ''", "order": "{x} > ''", "in": "{x} IN ('', 'x')",
    "between": "{x} BETWEEN '' AND 'x'", "like": "{x} LIKE ''", "is_null": "{x} IS NULL",
}


PG_EDGE_LIKE = ("int", "money", "float", "date", "datetime", "decimal", "other_typed", "bit")
PG_EDGE_TYPED_LIKE = ("date", "float", "money")
PG_EDGE_WHY = (" PostgreSQL translates it (the edge pass converts the text; the rows equal SQL Server's on "
               "the engines).")


def _pg_edge(cls, shape, typed=False, variant=""):
    """True for a PostgreSQL cell of the L06 table that the edge pass settles before L06 reads it
   : the '' of a bit column comparison becomes the bit FALSE, and the
    typed side of a LIKE its SQL Server text (a typed constant: a date, a float and a money value that is not NULL;
    an int, decimal or bit constant and a typed NULL keep the L06 refusal)."""
    if typed:
        return shape == "like" and cls in PG_EDGE_TYPED_LIKE and not variant.endswith("null")
    return (cls == "bit" and shape != "is_null") or (shape == "like" and cls in PG_EDGE_LIKE)


def l06_cases(tsql_literals):
    out = []
    for (cls, shape), cells in sorted(tsql_literals.L06_TABLE.items()):
        side, source = SIDE[cls]
        key = KEY[source]
        declare = "DECLARE @f varchar(10) = '%s'; " % ("" if cls != "constant_idiom" else "  ")
        if cls not in ("constant", "constant_idiom"):
            declare = ""
        if shape in SHAPE:
            cond = SHAPE[shape].format(x=side).replace("'x'", OTHER.get(cls, "'x'"))
            texts = {"where": "%sSELECT %s %s WHERE %s ORDER BY %s" % (declare, key, source, cond, key),
                     "not": "%sSELECT %s %s WHERE NOT (%s) ORDER BY %s" % (declare, key, source, cond, key)}
            if shape in ("eq", "in"):
                texts["select"] = "%sSELECT %s, CASE WHEN %s THEN 1 ELSE 0 END AS t %s ORDER BY %s" % (
                    declare, key, cond, source, key)
        elif shape == "nullif":
            texts = {"select": "%sSELECT %s, CASE WHEN NULLIF(%s, '') IS NULL THEN 1 ELSE 0 END AS t %s ORDER BY %s"
                               % (declare, key, side, source, key)}
        elif shape == "case":
            texts = {"select": "%sSELECT %s, CASE %s WHEN '' THEN 1 ELSE 0 END AS t %s ORDER BY %s"
                               % (declare, key, side, source, key)}
        elif shape == "coalesce":
            if cls in ("int", "money", "date", "datetime", "decimal", "float", "bit", "other_typed"):
                texts = {"where": "SELECT %s %s WHERE ISNULL(%s, '') = '' ORDER BY %s" % (key, source, side, key)}
            else:
                texts = {"select": "%sSELECT %s, ISNULL(%s, '') AS t %s WHERE %s IS NOT NULL ORDER BY %s" % (
                    declare, key, side if cls != "null" else "CAST(NULL AS varchar(10))", source, key, key)}
        else:
            continue
        if shape == "eq" and cls == "column":
            texts["join"] = ("SELECT a.id FROM blank_vals a JOIN blank_vals b ON b.id = a.id AND b.s = '' "
                             "ORDER BY a.id")
            texts["having"] = "SELECT s FROM blank_vals GROUP BY s HAVING s = '' ORDER BY s"
        for context, text in texts.items():
            expect = {}
            edge = ""
            for target in ("oracle", "postgres"):
                form = cells[target]
                if target == "postgres" and _pg_edge(cls, shape):
                    expect[target] = {}
                    edge = PG_EDGE_WHY if isinstance(form, tuple) else ""
                elif isinstance(form, tuple):
                    expect[target] = {"refuse": "R25"}
                elif form == "pg_t02":
                    expect[target] = {"skip": T02_SKIP}
                elif form in ("value", "nvalue") and target == "oracle" and shape == "coalesce":
                    expect[target] = {"warnings": ["W01"], "known": "empty_vs_null"}
                else:
                    expect[target] = {}
            if shape == "coalesce" and cls == "null":
                expect["postgres"] = {}
            out.append({"category": "query", "id": "matrix_l06_%s_%s_%s" % (cls, shape, context), "rules": ["L06"],
                        "why": "L06 table row (%s, %s): oracle %s, postgres %s; %s%s" % (
                            cls, shape, _form(cells["oracle"]), _form(cells["postgres"]), context, edge),
                        "tsql": text, "expect": expect})
    return out


# typed constants on the other side of '': per class, (variant, DECLARE text, side)
TYPED_SIDES = {
    "int": [("var0", "DECLARE @n int = 0; ", "@n"), ("var5", "DECLARE @n int = 5; ", "@n"),
            ("varnull", "DECLARE @n int; ", "@n"), ("lit0", "", "0"), ("litneg", "", "-5"),
            ("castnull", "", "CAST(NULL AS int)")],
    "money": [("var0", "DECLARE @m money = 0; ", "@m"), ("var", "DECLARE @m money = 2.5; ", "@m"),
              ("varnull", "DECLARE @m money; ", "@m")],
    "decimal": [("var", "DECLARE @d decimal(5,1) = 1.5; ", "@d"), ("varnull", "DECLARE @d decimal(5,1); ", "@d"),
                ("lit", "", "2.5")],
    "bit": [("var0", "DECLARE @b bit = 0; ", "@b"), ("var1", "DECLARE @b bit = 1; ", "@b"),
            ("varnull", "DECLARE @b bit; ", "@b")],
    "date": [("var", "DECLARE @t date = '2024-02-29'; ", "@t"), ("var1900", "DECLARE @t date = '1900-01-01'; ", "@t"),
             ("varnull", "DECLARE @t date; ", "@t"), ("castnull", "", "CAST(NULL AS date)")],
    "float": [("lit", "", "2.5E0"), ("lit0", "", "0E0"), ("var0", "DECLARE @f float = 0; ", "@f")],
}
TYPED_FROM = "FROM orders WHERE order_id <= 1004"
TYPED_PARTNER = {"int": "order_id", "money": "total_amount", "date": "due_date"}


def l06_typed_cases(tsql_literals):
    out = []
    for cls, variants in sorted(TYPED_SIDES.items()):
        for variant, declare, side in variants:
            for shape in tsql_literals.L06_SHAPES:
                cells = tsql_literals.L06_TABLE[(cls, shape)]
                other = OTHER.get(cls, "'x'")
                texts = {}
                if shape in SHAPE:
                    cond = SHAPE[shape].format(x=side).replace("'x'", other)
                    texts["where"] = "%sSELECT order_id %s AND %s ORDER BY order_id" % (declare, TYPED_FROM, cond)
                    if shape == "eq":
                        texts["not"] = "%sSELECT order_id %s AND NOT (%s) ORDER BY order_id" % (declare, TYPED_FROM,
                                                                                               cond)
                    if shape in ("eq", "in"):
                        texts["select"] = "%sSELECT order_id, CASE WHEN %s THEN 1 ELSE 0 END AS t %s ORDER BY " \
                                          "order_id" % (declare, cond, TYPED_FROM)
                elif shape == "nullif":
                    texts["select"] = "%sSELECT order_id, CASE WHEN NULLIF(%s, '') IS NULL THEN 1 ELSE 0 END AS t " \
                                      "%s ORDER BY order_id" % (declare, side, TYPED_FROM)
                    if side.startswith("@") and cls in TYPED_PARTNER:
                        # qty = ISNULL(NULLIF(@n, ''), qty): a partner of the same type (ISNULL has the type of its
                        # first argument on SQL Server: another type tests ISNULL, not L06)
                        texts["value"] = "%sSELECT order_id, ISNULL(NULLIF(%s, ''), %s) AS t %s ORDER BY " \
                                         "order_id" % (declare, side, TYPED_PARTNER[cls], TYPED_FROM)
                elif shape == "case":
                    texts["select"] = "%sSELECT order_id, CASE %s WHEN '' THEN 1 ELSE 0 END AS t %s ORDER BY " \
                                      "order_id" % (declare, side, TYPED_FROM)
                elif shape == "coalesce":
                    texts["where"] = "%sSELECT order_id %s AND ISNULL(%s, '') = '' ORDER BY order_id" % (
                        declare, TYPED_FROM, side)
                    texts["select"] = "%sSELECT order_id, ISNULL(%s, '') AS t %s ORDER BY order_id" % (
                        declare, side, TYPED_FROM)
                for context, text in sorted(texts.items()):
                    expect = {}
                    edge = ""
                    for target in ("oracle", "postgres"):
                        form = cells[target]
                        if cls == "bit" and target == "postgres":
                            # A bit variable is an INTEGER on PostgreSQL: the int cell
                            form = tsql_literals.L06_TABLE[("int", shape)][target]
                        expect[target] = {"refuse": "R25"} if isinstance(form, tuple) else {}
                        if target == "postgres" and _pg_edge(cls, shape, typed=True, variant=variant):
                            edge = PG_EDGE_WHY if expect[target] else ""
                            expect[target] = {}
                    out.append({"category": "query", "id": "matrix_l06_typed_%s_%s_%s_%s" % (cls, variant, shape,
                                                                                          context),
                                "rules": ["L06"],
                                "why": "L06 table row (%s, %s) for a typed constant %s (%s): oracle %s, postgres %s; "
                                       "%s%s" % (cls, shape, side, variant, _form(cells["oracle"]),
                                                 _form(cells["postgres"]), context, edge),
                                "tsql": text, "expect": expect})
    return out


# -- -------------------------------------------------------------------------------

ROW7 = " FROM orders WHERE order_id = 1001"
W30_TEXT = ("W30 (V01): SQL Server stops on the error of an assignment that the statement does not read; the "
            "translation shows W30")


def _w30(rows):
    """The expectation of a W30 case on both targets: W30 shown, and the rows of the target pinned."""
    one = {"warnings": ["W30"], "known": W30_TEXT, "known_rows": rows}
    return {"oracle": dict(one), "postgres": dict(one)}


R25 = {"oracle": {"refuse": "R25"}, "postgres": {"refuse": "R25"}}
R49 = {"oracle": {"refuse": "R49"}, "postgres": {"refuse": "R49"}}
# the owned_* cases waited for owner rules of P2 to P4, and
# each case now expects what the composed translator gives (a run, or R25 for TOP (NULL), a negative TOP and a
# negative LEFT length)
# a value that is an expression keeps its parentheses under a stronger operator; K2: a /
# over a G1 TRUNC is an integer division; K3: ~ & | ^ with the SQL Server result; K4 to K12: more inputs
K_INPUTS = [
    ("par_query_minus_mul", "DECLARE @b int = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007) - 1; SELECT @b * 2 "
                            "AS u" + ROW7),
    ("par_query_plus_sub", "DECLARE @b int = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007) + 1; SELECT 10 - "
                           "@b AS u" + ROW7),
    ("par_count_minus_where", "DECLARE @n int = (SELECT COUNT(*) FROM order_lines WHERE order_id = 1007) - 1; SELECT "
                              "order_id FROM orders WHERE order_id - 1000 < @n * 3 ORDER BY order_id"),
    ("par_bigint_query", "DECLARE @b bigint = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007) - 1; SELECT @b * "
                         "2 AS u" + ROW7),
    ("par_dec_query", "DECLARE @d decimal(10,2) = (SELECT MAX(unit_price) FROM order_lines WHERE order_id = 1007) - 1; "
                      "SELECT @d * 2 AS u" + ROW7),
    ("par_float_var", "DECLARE @a float = 5; DECLARE @b float = @a + 1; SELECT @b / 2.0 AS u" + ROW7),
    ("par_float_query", "DECLARE @b float = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007) + 1; SELECT @b / 2 "
                        "AS u" + ROW7),
    ("par_set_tinyint_bigint", "DECLARE @h tinyint = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007); DECLARE "
                               "@v bigint; SET @v = @h - 1; SELECT @v * 2 AS u" + ROW7),
    ("par_sela_agg_own2", "DECLARE @a int = 1, @b int; SELECT @a = @a + 1, @b = MAX(qty_on_hand) FROM products WHERE "
                          "parent_id = 2; SELECT @a * 2 AS u" + ROW7),
    ("par_sela_agg_sum", "DECLARE @t int = 10; SELECT @t = @t + SUM(qty) FROM order_lines WHERE order_id = 1007; SELECT "
                         "@t * 2 AS u" + ROW7),
    ("par_sela_one_col", "DECLARE @a int; SELECT @a = qty - 1 FROM order_lines WHERE order_id = 1007 AND line_no = 1; "
                         "SELECT @a * 2 AS u" + ROW7),
    ("par_sela_top1_col", "DECLARE @a int; SELECT TOP 1 @a = qty + line_no FROM order_lines WHERE order_id = 1007 ORDER "
                          "BY line_no; SELECT @a * 2 AS u" + ROW7),
    ("par_order_by", "DECLARE @a int; SELECT @a = qty + 1 FROM order_lines WHERE order_id = 1007 AND line_no = 1; SELECT "
                     "TOP 3 product_id FROM products WHERE qty_on_hand IS NOT NULL ORDER BY ABS(qty_on_hand - @a), "
                     "product_id"),
    ("par_money_query", "DECLARE @m money = (SELECT MAX(unit_price) FROM order_lines WHERE order_id = 1007) - 1; SELECT "
                        "@m * 2 AS u" + ROW7),
    ("par_neg", "DECLARE @b int = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007) - 1; SELECT -@b AS u" + ROW7),
    ("par_mod", "DECLARE @b int = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007) + 4; SELECT @b % 3 AS u"
     + ROW7),
    ("par_h9_max_then_mul", "DECLARE @a int, @b int; SELECT @a = MAX(qty) - 1, @b = @a * 10 FROM order_lines WHERE "
                            "order_id = 1007; SELECT @a AS a, @b AS b" + ROW7),
    ("par_h1_top1_expr_then_mul", "DECLARE @a int = 0, @b int; SELECT TOP 1 @a = qty + 1, @b = @a * 10 FROM order_lines "
                                  "WHERE order_id = 1007 ORDER BY line_no; SELECT @a AS a, @b AS b" + ROW7),
    ("par_h1_nofrom_expr_then_mul", "DECLARE @x int = 4, @a int, @b int; SELECT @a = @x + 1, @b = @a * 10; SELECT @a AS "
                                    "a, @b AS b" + ROW7),
    ("par_compound_float", "DECLARE @v float = 7; SET @v -= 2; SELECT @v / 2.0 AS u" + ROW7),
    ("par_expr_order_abs", "DECLARE @v bigint = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1003) - 1; SELECT TOP "
                           "3 product_id FROM products WHERE qty_on_hand IS NOT NULL ORDER BY ABS(qty_on_hand - @v), "
                           "product_id"),
    ("div_avg_distinct_int", "DECLARE @h int = (SELECT AVG(DISTINCT qty) / 2 FROM order_lines WHERE order_id = 1006); "
                             "SELECT @h AS h" + ROW7),
    ("div_avg_distinct_bigint", "DECLARE @h bigint = (SELECT AVG(DISTINCT qty) / 2 FROM order_lines WHERE order_id = "
                                "1006); SELECT @h AS h" + ROW7),
    ("div_avg_distinct_varchar", "DECLARE @h varchar(20) = (SELECT AVG(DISTINCT qty) / 2 FROM order_lines WHERE "
                                 "order_id = 1006); SELECT @h AS h" + ROW7),
    ("div_window_avg_int", "DECLARE @h int = (SELECT TOP 1 AVG(qty) OVER (PARTITION BY order_id) / 2 FROM order_lines "
                           "WHERE order_id = 1006 ORDER BY line_no); SELECT @h AS h" + ROW7),
    ("div_avg_int", "DECLARE @h int = (SELECT AVG(qty) / 2 FROM order_lines WHERE order_id = 1006); SELECT @h AS h"
     + ROW7),
    ("div_power_int", "DECLARE @h int = (SELECT POWER(qty, 1) / 2 FROM order_lines WHERE order_id = 1007 AND line_no = "
                      "1); SELECT @h AS h" + ROW7),
    ("div_avg_distinct_bit", "DECLARE @v bit = (SELECT AVG(DISTINCT qty) / 2 FROM order_lines WHERE order_id = 1003); "
                             "SELECT @v AS v" + ROW7),
    ("pow_overflow_bigint", "DECLARE @b bigint = POWER(2, 40); SELECT @b AS b" + ROW7),
    ("pow_overflow_float", "DECLARE @v float = POWER(2, 40); SELECT @v AS v" + ROW7),
    ("month_div_int", "DECLARE @v int = (SELECT MONTH(due_date) FROM orders WHERE order_id = 1001) / 2; SELECT @v AS v"
     + ROW7),
    ("bit_not_query", "DECLARE @flag bit = (SELECT is_active FROM products WHERE product_id = 5); SET @flag = ~@flag; "
                      "SELECT @flag AS f" + ROW7),
    ("bit_not_where", "DECLARE @flag bit = 1; SET @flag = ~@flag; SELECT order_id FROM orders WHERE order_id < 1004 AND "
                      "@flag = 1 ORDER BY order_id"),
    ("bit_not_case", "DECLARE @a bit = 0; SELECT CASE WHEN ~@a = 1 THEN 1 ELSE 0 END AS u, ~@a AS n" + ROW7),
    ("bit_not_column", "SELECT product_id, ~is_active AS n FROM products WHERE product_id IN (5, 10) ORDER BY "
                       "product_id"),
    ("tinyint_not", "DECLARE @t tinyint = 5; SELECT ~@t AS u" + ROW7),
    ("tinyint_not_query", "DECLARE @t tinyint = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007); SELECT ~@t AS "
                          "u, @t ^ 255 AS x" + ROW7),
    ("int_not_and_or_xor", "DECLARE @i int = -5; SELECT ~@i AS n, @i & 3 AS a, @i | 2 AS o, @i ^ 3 AS x" + ROW7),
    ("smallint_bitwise_query", "DECLARE @s smallint = (SELECT MIN(qty) FROM order_lines WHERE order_id = 1009); SELECT "
                               "~@s AS n, @s & 6 AS a, @s | 8 AS o, @s ^ 5 AS x" + ROW7),
    ("bigint_bitwise", "DECLARE @b bigint = (SELECT big_qty FROM order_lines WHERE order_id = 1010 AND line_no = 2); "
                       "SELECT ~@b AS n, @b & 255 AS a, @b | 1 AS o, @b ^ 7 AS x" + ROW7),
    ("bitwise_column", "SELECT order_id, line_no, ~qty AS n, qty & 6 AS a, qty | 8 AS o, qty ^ 5 AS x FROM order_lines "
                       "WHERE order_id IN (1007, 1009) ORDER BY order_id, line_no"),
    ("bitwise_set_compound", "DECLARE @v int = 6; SET @v ^= 3; SET @v &= 7; SET @v |= 8; SELECT @v AS v" + ROW7),
    ("bitwise_div_type", "DECLARE @v int = 7; SELECT (@v & 5) / 2 AS u" + ROW7),
    ("bitwise_decimal_refused", "DECLARE @d decimal(10,2) = 5; SELECT @d & 1 AS u" + ROW7, R25),
    ("neg_bit_refused", "DECLARE @a bit = 1; SELECT -@a AS u" + ROW7, R25),
    ("bit_plus_bit_refused", "DECLARE @a bit = 1, @b bit = 0; SELECT @a + @b AS u" + ROW7, R25),
    ("float_mod_refused", "DECLARE @f float = 5; SELECT @f % 2 AS u" + ROW7, R25),
    ("twice_nofrom", "DECLARE @a int = 0, @b int = 0, @c int = 0; SELECT @a = 1, @b = @a, @a = 5, @c = @a; SELECT @a AS "
                     "a, @b AS b, @c AS c" + ROW7),
    ("twice_from", "DECLARE @a int = 0, @c int = 0; SELECT @a = qty, @a = @a * 10, @c = @a FROM order_lines WHERE "
                   "order_id = 1007 AND line_no = 1; SELECT @a AS a, @c AS c" + ROW7),
    ("top_k_zero", "DECLARE @k int = 0, @n int = 5; SELECT TOP (@k) @n = order_id FROM orders ORDER BY order_id; SELECT "
                   "@n AS n" + ROW7),
    ("top_zero", "DECLARE @n int = 5; SELECT TOP 0 @n = order_id FROM orders ORDER BY order_id; SELECT @n AS n" + ROW7),
    ("top_k_null_refused", "DECLARE @k int, @n int = 5; SELECT TOP (@k) @n = order_id FROM orders ORDER BY order_id; "
                           "SELECT @n AS n" + ROW7, R25),
    ("top_k_negative_refused", "DECLARE @k int = -1, @n int = 5; SELECT TOP (@k) @n = order_id FROM orders ORDER BY "
                               "order_id; SELECT @n AS n" + ROW7, R25),
    ("top3_order_position", "DECLARE @n int = 0; SELECT TOP 3 @n = order_id FROM orders ORDER BY 1; SELECT @n AS n"
     + ROW7),
    ("order_position_out_of_range", "DECLARE @n int = 0; SELECT TOP 2 @n = qty FROM order_lines WHERE order_id = 1006 "
                                    "ORDER BY 2; SELECT @n AS n" + ROW7, R25),
    ("money_rows_decimal", "DECLARE @m money = 0; SELECT @m = unit_price FROM products ORDER BY product_id; SELECT @m AS "
                           "m" + ROW7),
    ("money_rows_money", "DECLARE @m money = 0; SELECT @m = total_amount FROM orders ORDER BY order_id; SELECT @m AS m"
     + ROW7),
    ("smallmoney_rows_decimal", "DECLARE @m smallmoney = 0; SELECT @m = unit_price FROM products ORDER BY product_id; "
                                "SELECT @m AS m" + ROW7, R25),
    ("unique_where_nested_eq", "DECLARE @a int = 0; SELECT @a = @a + qty FROM order_lines WHERE order_id = 1007 AND "
                               "EXISTS (SELECT 1 FROM order_lines x WHERE x.line_no = 1); SELECT @a AS a" + ROW7, R06),
    ("unique_where_cte_name", "DECLARE @a int = 0; WITH orders AS (SELECT order_id, qty FROM order_lines) SELECT @a = "
                              "@a + qty FROM orders WHERE order_id = 1007; SELECT @a AS a FROM order_lines WHERE "
                              "order_id = 1001 AND line_no = 1", R06),
    ("w30_other_target_read", "DECLARE @a int, @b tinyint; SELECT @a = product_id, @b = qty_on_hand FROM products WHERE "
                              "product_id = 12; SELECT @a AS a" + ROW7,
     _w30([["12"]])),
    ("w30_unread_aggregate", "DECLARE @a int = 0, @b smallint = 0; SELECT @a = SUM(product_id), @b = AVG(unit_price) "
                             "FROM products WHERE parent_id = 2; SELECT @a AS a" + ROW7,
     _w30([["43"]])),
    ("w30_unread_top1", "DECLARE @a int = 0, @b tinyint = 0; SELECT TOP 1 @a = product_id, @b = unit_price FROM products "
                        "WHERE product_id BETWEEN 9 AND 13 ORDER BY product_id; SELECT @a AS a" + ROW7,
     _w30([["9"]])),
    ("w30_replaced_value", "DECLARE @v int = POWER(2, 40); SET @v = 5; SELECT @v AS v" + ROW7,
     _w30([["5"]])),
    ("dead_value_error_cell", "DECLARE @h datetime2(3) = POWER(2, 30); DECLARE @v int = 1; SELECT @v AS v" + ROW7, R25),
    ("year_tinyint", "DECLARE @v tinyint = (SELECT YEAR(order_date) FROM orders WHERE order_id = 1003); SELECT @v AS v"
     + ROW7),
    ("declare_reads_same_declare", "DECLARE @a int = 1, @b int = @a + 1; SELECT @b AS b" + ROW7, R49),
    ("aggregate_order_column", "DECLARE @a int = 1; SELECT @a = SUM(qty) FROM order_lines WHERE order_id = 1007 ORDER BY "
                               "order_id; SELECT @a AS a" + ROW7, R25),
    ("tinyint_constant_overflow", "DECLARE @t tinyint = 200; DECLARE @v int = @t + @t; SELECT @v AS v" + ROW7, R25),
    ("int_constant_overflow", "DECLARE @v bigint = 2147483647 + 1; SELECT @v AS v" + ROW7, R25),
    ("tinyint_query_overflow", "DECLARE @t tinyint = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1006); DECLARE "
                               "@v int = @t * @t; SELECT @v AS v" + ROW7),
    ("tinyint_query_in_range", "DECLARE @t tinyint = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007); DECLARE "
                               "@v int = @t * @t; SELECT @v AS v" + ROW7),
    ("compound_div_query", "DECLARE @v smallint = 5; SET @v /= (SELECT ASCII(sku) FROM products WHERE product_id = 13); "
                           "SELECT @v % 3 AS u, @v AS v" + ROW7),
    ("top_zero_operator_error", "DECLARE @a bit; DECLARE @k int = 0; SELECT TOP (@k) @a = -@a FROM products WHERE "
                                "product_id BETWEEN 9 AND 13 ORDER BY product_id; SELECT @a AS a" + ROW7, R25),
    ("money_literal_plus_int", "DECLARE @i int = 1 + $2.5; SELECT @i AS i" + ROW7),
    ("compound_money_int", "DECLARE @i int = 1; SET @i += $2.5; SELECT @i AS i" + ROW7),
    ("compound_money_sum_int", "DECLARE @i int = 1; SET @i += $2.5 + $1; SELECT @i AS i" + ROW7),
    ("compound_money_bitand_refused", "DECLARE @v smallint = 7; SET @v &= $10; SELECT @v AS v" + ROW7, R25),
    ("constant_zero_divisor_refused", "DECLARE @v tinyint = 0; SET @v %= 0; SELECT @v AS v" + ROW7, R25),
    ("constant_overflow_in_query_value_refused", "DECLARE @v money = NULL; SET @v /= 2147483647 + 1; SELECT @v AS v"
     + ROW7, R25),
    ("date_dateadd_query", "DECLARE @v date = DATEADD(day, 1, (SELECT due_date FROM orders WHERE order_id = 1005)); "
                           "SELECT @v AS v" + ROW7),
    ("selassign_cte_type_lane", "DECLARE @k int = 2; DECLARE @n int; WITH d AS (SELECT order_id FROM order_lines WHERE "
                                "qty > @k) SELECT @n = COUNT(*) FROM d; SELECT @n AS n" + ROW7),
    ("selassign_cte_unique_filter", "DECLARE @a int = 0; WITH x AS (SELECT order_id, line_no, qty FROM order_lines WHERE "
                                    "order_id IN (1007, 1012)) SELECT @a = qty FROM x WHERE order_id = 1007 AND line_no "
                                    "= 1; SELECT @a AS a" + ROW7, R06),
    # fuzzer: TOP n reads the rows in the order of the P key (no sort: SQL Server converts only n rows) or
    # sorts first (SQL Server converts every row: Msg 220 for product 12); the G1 guard of POWER in a last-row
    # assignment; NULL - POWER on Oracle; money /= int (X02)
    ("top_sort_guard_refused", "DECLARE @a tinyint; SELECT TOP 1 @a = POWER(qty_on_hand, 2) FROM products WHERE "
                               "product_id BETWEEN 9 AND 13 ORDER BY parent_id, product_id; SELECT @a AS a" + ROW7, R25),
    ("top_sort_power_refused", "DECLARE @a bigint; SELECT TOP 1 @a = POWER(qty_on_hand, 4) FROM products WHERE "
                               "product_id BETWEEN 9 AND 13 ORDER BY parent_id, product_id; SELECT @a AS a" + ROW7, R25),
    ("top_key_order_guard", "DECLARE @a tinyint; SELECT TOP 1 @a = POWER(qty_on_hand, 2) FROM products WHERE "
                            "product_id BETWEEN 9 AND 13 ORDER BY product_id; SELECT @a AS a" + ROW7),
    ("top_key_order_desc_guard", "DECLARE @a tinyint; SELECT TOP 1 @a = POWER(qty_on_hand, 2) FROM products WHERE "
                                 "product_id BETWEEN 9 AND 13 ORDER BY product_id DESC; SELECT @a AS a" + ROW7),
    # TOP 2 assigns each of the two rows (SQL Server converts both), the target the last one: refused
    ("top2_key_order_guard_refused", "DECLARE @a tinyint; SELECT TOP 2 @a = POWER(qty_on_hand, 2) FROM products WHERE "
                                     "product_id BETWEEN 9 AND 13 ORDER BY product_id; SELECT @a AS a" + ROW7, R25),
    ("top_key_order_pinned", "DECLARE @a tinyint; SELECT TOP 1 @a = qty * 50 FROM order_lines WHERE order_id = 1007 "
                             "ORDER BY line_no; SELECT @a AS a" + ROW7),
    ("top_sort_unique_where_guard", "DECLARE @a tinyint; SELECT TOP 1 @a = POWER(qty_on_hand, 2) FROM products WHERE "
                                    "product_id = 11 ORDER BY parent_id; SELECT @a AS a" + ROW7),
    ("last_row_power_refused", "DECLARE @a bigint; SELECT @a = POWER(qty_on_hand, 4) FROM products WHERE product_id "
                               "BETWEEN 9 AND 13 ORDER BY product_id; SELECT @a AS a" + ROW7, R25),
    ("aggregate_power_guard", "DECLARE @a bigint; SELECT @a = MAX(POWER(qty_on_hand, 2)) FROM products WHERE "
                              "product_id BETWEEN 9 AND 13; SELECT @a AS a" + ROW7),
    ("null_minus_power", "DECLARE @v int = NULL; SET @v -= POWER(2, 40); SELECT @v AS v" + ROW7,
     {"oracle": {"refuse": "R25"}}),
    ("owned_compound_money_div", "DECLARE @v money = 5; SET @v /= 3; SELECT @v AS v" + ROW7),
    ("owned_money_int_div", "DECLARE @m money = 38.3333; SELECT @m / 2 AS u" + ROW7),
    ("owned_top_null_query", "DECLARE @a int; SELECT TOP (@a) order_id FROM orders ORDER BY order_id",
     R25),
    ("owned_top_negative_query", "DECLARE @a int = -1; SELECT TOP (@a) order_id FROM orders ORDER BY order_id",
     R25),
    ("owned_left_negative", "DECLARE @v smallint = -3; SELECT LEFT(sku, @v) AS x FROM products WHERE product_id = 5",
     {"oracle": {"refuse": "R25"}}),
    ("owned_datediff_day", "DECLARE @v int = (SELECT AVG(DATEDIFF(day, order_date, due_date)) FROM orders WHERE order_id "
                           "< 1007); SELECT @v AS v" + ROW7),
    ("owned_month_div_query", "SELECT MONTH(due_date) / 2 AS u FROM orders WHERE order_id = 1001"),
]


def k_input_cases():
    out = []
    for entry in K_INPUTS:
        name, text = entry[:2]
        given = entry[2] if len(entry) > 2 else None
        out.append(_named_case("matrix_", name, text, given, "%s" % name.replace("_", " ")))
        out[-1]["rules"] = ["V01"]
    return out


FUZZ_CASES = TOOL_DIR / "tools" / "tsql_v01_fuzz_cases.json"


def fuzz_cases():
    """The scripts of tools/tsql_v01_fuzz.py that gave a silent mismatch or invalid SQL before their fix, as
    finish cases; the file holds their expectation at the head and their SQL Server reference."""
    if not FUZZ_CASES.exists():
        return []
    doc = json.loads(FUZZ_CASES.read_text(encoding="utf-8"))
    return [dict(case) for case in doc["cases"]]


# -- group core (ids matrix_c1_*, matrix_c2_*, matrix_f_*) ------------------------------------------------------
# the target of an unqualified UPDATE or DELETE binds to the catalogue table of its name, or
# to an alias of the write's own FROM; an alias of a subquery, of a CTE body or of a join inside a subquery is another
# scope (SQL Server). The check reads both tables, so a write into the wrong table shows. SQL
# Server reads & ^ | (and the 2022 shifts << >>) at the level of binary + -, left to right; SQLGlot binds + - tighter.
# Rows: literals, columns, WHERE, GROUP BY, CASE, a function argument, TOP, JOIN ON, the V01 forms (DECLARE, SET,
# compound SET, SELECT assignment, query values, tinyint, bigint, bit), writes (UPDATE SET, INSERT VALUES, DELETE
# WHERE: the fixture tables, because the dml fixture types the columns of its extra tables "integer", which the
# V01 bit rules do not read), and the controls whose SQLGlot grouping is already the SQL Server one. << and >> keep
# the bit width of the left operand and shift a negative value as unsigned on SQL Server: refused (R25).
CORE_CHECK = "SELECT 1 AS t, id, qty FROM m_target UNION ALL SELECT 2, id, qty FROM m_source"
CORE_CHECK_DUP = CORE_CHECK + " UNION ALL SELECT 3, id, 0 FROM m_source_dup"
CORE_R19 = {"oracle": {"refuse": "R19"}, "postgres": {"refuse": "R19"}}
CORE_C1 = [
    ("delete_exists_inner_alias", "DELETE m_target WHERE EXISTS (SELECT 1 FROM m_source m_target WHERE m_target.qty = "
                                  "0)", CORE_CHECK),
    ("delete_not_exists_inner_alias", "DELETE m_target WHERE NOT EXISTS (SELECT 1 FROM m_source m_target WHERE "
                                      "m_target.qty = 1)", CORE_CHECK),
    # the reported input: no m_source row has qty 0 on its fixture; here one has, so SQL Server deletes no row
    # (Part A checks the target name of the translation)
    ("delete_not_exists_audit_input", "DELETE m_target WHERE NOT EXISTS (SELECT 1 FROM m_source m_target WHERE "
                                      "m_target.qty = 0)", CORE_CHECK),
    ("delete_from_exists_inner_alias", "DELETE FROM m_target WHERE EXISTS (SELECT 1 FROM m_source m_target WHERE "
                                       "m_target.qty = 0)", CORE_CHECK),
    ("update_scalar_inner_alias", "UPDATE m_target SET qty = (SELECT MAX(qty) FROM m_source m_target)", CORE_CHECK),
    ("update_cte_body_alias", "WITH s AS (SELECT id FROM m_source m_target WHERE m_target.qty > 0) UPDATE m_target "
                              "SET qty = 0 WHERE id IN (SELECT id FROM s)", CORE_CHECK),
    ("update_unknown_target_inner_alias", "UPDATE s SET qty = 1 WHERE EXISTS (SELECT 1 FROM m_source s)", CORE_CHECK,
     CORE_R19),
    ("delete_output_inner_alias", "DELETE m_target OUTPUT deleted.id WHERE EXISTS (SELECT 1 FROM m_source m_target "
                                  "WHERE m_target.qty = 0)", CORE_CHECK),
    ("delete_join_subquery_alias", "DELETE m_target WHERE id IN (SELECT x.id FROM m_source x JOIN m_source_dup "
                                   "m_target ON m_target.id = x.id)", CORE_CHECK_DUP),
    ("update_from_subquery_alias", "UPDATE m_target SET qty = 0 FROM m_target JOIN m_source s ON s.id = m_target.id "
                                   "WHERE EXISTS (SELECT 1 FROM m_source_dup m_target WHERE m_target.id = s.id)",
     CORE_CHECK_DUP),
    ("update_where_inner_alias", "UPDATE m_target SET qty = 7 WHERE id IN (SELECT m_target.id FROM m_source m_target "
                                 "WHERE m_target.qty > 40)", CORE_CHECK),
    ("delete_where_derived_alias", "DELETE m_target WHERE id IN (SELECT m_target.id FROM (SELECT id FROM m_source WHERE "
                                   "qty > 40) m_target)", CORE_CHECK),
    # DELETE t WHERE .. (no FROM keyword) with a subquery: the typing proxy of the write took the target from the
    # FROM of DELETE a FROM t a only, so the column types stayed unknown (R19 on a valid statement)
    ("delete_no_from_in_subquery", "DELETE m_target WHERE id IN (SELECT x.id FROM m_source x WHERE x.qty > 40)",
     CORE_CHECK),
    ("delete_no_from_correlated", "DELETE m_target WHERE EXISTS (SELECT 1 FROM m_source s WHERE s.id = m_target.id AND "
                                  "s.qty > 40)", CORE_CHECK),
    ("update_own_from_alias_named_as_table", "UPDATE m_target SET qty = 1 FROM m_source m_target WHERE m_target.id = "
                                             "3", CORE_CHECK),
    ("delete_own_join_alias_named_as_table", "DELETE m_target FROM m_source s JOIN m_source_dup m_target ON "
                                             "m_target.id = s.id", CORE_CHECK_DUP),
    ("update_own_from_alias", "UPDATE a SET qty = 0 FROM m_target a JOIN m_source s ON s.id = a.id WHERE s.qty > 40",
     CORE_CHECK),
    ("insert_select_inner_alias", "INSERT INTO m_target (id, val, qty) SELECT m_target.id + 10, m_target.val, "
                                  "m_target.qty FROM m_source m_target", CORE_CHECK),
]
CORE_R25 = {"oracle": {"refuse": "R25"}, "postgres": {"refuse": "R25"}}
CORE_C2 = [
    ("literal_bitwise_then_add", "SELECT 12 & 7 + 2 AS a, 6 | 1 + 1 AS o, 5 ^ 3 - 1 AS x, 12 & 7 + 2 - 1 AS c, 2 + 12 "
                                 "& 7 + 2 AS m, 7 & 6 | 1 + 8 AS n, 6 ^ 3 & 5 + 1 AS p, 5 % 3 & 1 + 1 AS q"),
    ("literal_controls", "SELECT 12 + 7 & 2 AS a, 10 - 3 ^ 1 AS b, 6 & 3 * 2 AS c, 6 * 3 & 2 AS d, 4 | 2 & 1 AS e, ~1 "
                         "+ 2 AS f, - 1 & 3 AS g, 1 | 2 & 3 AS h"),
    ("column_select", "SELECT order_id, line_no, qty & 6 - 2 AS a, qty | 1 + 1 AS o, qty ^ 3 - 1 AS x, qty + 1 & 6 + "
                      "1 AS m FROM order_lines WHERE order_id IN (1006, 1007, 1009) ORDER BY order_id, line_no"),
    ("column_where", "SELECT order_id, line_no FROM order_lines WHERE qty & 1 + 1 = 2 ORDER BY order_id, line_no"),
    ("column_group_by", "SELECT qty & 3 + 1 AS k, COUNT(*) AS n FROM order_lines WHERE order_id < 1010 GROUP BY qty & "
                        "3 + 1 ORDER BY k"),
    ("column_order_by", "SELECT TOP 4 order_id, line_no FROM order_lines WHERE order_id IN (1006, 1012) ORDER BY qty "
                        "^ 8 - 1 DESC, order_id, line_no"),
    ("case_when", "SELECT line_no, CASE WHEN qty & 1 + 1 = 2 THEN 1 ELSE 0 END AS odd FROM order_lines WHERE order_id "
                  "= 1006 ORDER BY line_no"),
    ("function_argument", "SELECT line_no, ABS(qty ^ 3 - 10) AS v FROM order_lines WHERE order_id = 1006 ORDER BY "
                          "line_no"),
    ("top_expression", "SELECT TOP (2 & 3 + 1) order_id FROM orders ORDER BY order_id"),
    ("join_on", "SELECT COUNT(*) AS n FROM orders o JOIN order_lines l ON l.order_id = o.order_id AND l.qty | 1 - 1 = "
                "l.qty"),
    ("declare_literal", "DECLARE @v int = 12 & 7 + 2; SELECT @v AS v" + ROW7),
    ("set_reassign", "DECLARE @v int = 5; SET @v = @v | 1 + 1; SELECT @v AS v" + ROW7),
    ("query_value_uses", "DECLARE @v int = (SELECT MAX(qty) FROM order_lines WHERE order_id = 1007); SELECT @v & 6 - 2 "
                         "AS a, @v | 1 + 1 AS o, @v ^ 3 - 1 AS x" + ROW7),
    ("compound_operand", "DECLARE @v int = 12; SET @v ^= 12 & @v + 2; SELECT @v AS v" + ROW7),
    ("compound_whole_operand", "DECLARE @v int = 12; SET @v &= 7 + 2; SELECT @v AS v" + ROW7),
    ("select_assign", "DECLARE @a int; SELECT @a = qty | 1 + 1 FROM order_lines WHERE order_id = 1007 AND line_no = 1; "
                      "SELECT @a AS a" + ROW7),
    ("tinyint_mixed", "DECLARE @t tinyint = 200; SELECT @t & 7 + 250 AS v" + ROW7),
    ("bigint_mixed", "DECLARE @b bigint = (SELECT big_qty FROM order_lines WHERE order_id = 1010 AND line_no = 2); "
                     "SELECT @b & 255 + 1 AS a, @b | 1 - 1 AS o" + ROW7),
    ("bit_mixed", "DECLARE @f bit = 1; SELECT @f | 0 + 1 AS v" + ROW7),
    ("where_variable", "DECLARE @k int = 1; SELECT order_id, line_no FROM order_lines WHERE qty & @k + 1 = 2 ORDER BY "
                       "order_id, line_no"),
    ("shift_left_then_add_refused", "SELECT 1 << 2 + 1 AS v", CORE_R25),
    ("shift_right_column_refused", "SELECT line_no, qty >> 1 AS v FROM order_lines WHERE order_id = 1006 ORDER BY "
                                   "line_no", CORE_R25),
    ("shift_negative_refused", "SELECT -8 >> 1 AS v", CORE_R25),
]
CORE_C2_WRITES = [
    ("update_set_or_then_add", "UPDATE products SET qty_on_hand = qty_on_hand | 1 + 1 WHERE product_id IN (9, 11, 13)",
     "SELECT product_id, qty_on_hand FROM products WHERE product_id IN (9, 11, 13)"),
    ("update_set_and_then_add", "UPDATE order_lines SET qty = qty & 7 + 2 WHERE order_id = 1006",
     "SELECT order_id, line_no, qty FROM order_lines WHERE order_id = 1006"),
    ("insert_values_and_then_add", "INSERT INTO m_target (id, val, qty) VALUES (9, 'z', 12 & 7 + 2)", CORE_CHECK),
    ("delete_where_and_then_sub", "DELETE order_lines WHERE qty & 6 - 2 = 4",
     "SELECT order_id, line_no, qty FROM order_lines"),
]

# core forms of the reports: a variable alone as an ORDER BY key is SQL Server Msg 1008
# (after V01 the target reads its value as a column position, ORDER BY 2, or sorts by the
# text rule of that column); a window ORDER BY may hold it. SELECT * without FROM is Msg 263 (a gate F11: Oracle
# returns the DUAL row). A bare ORDER BY name next to an unaliased projection named after that column (below).
CORE_FORMS = [
    ("order_by_variable_refused", "DECLARE @a int = 2; SELECT product_id, sku FROM products ORDER BY @a", CORE_R25),
    ("order_by_variable_paren_refused", "DECLARE @a int = 2; SELECT TOP 2 product_id FROM products ORDER BY (@a), "
                                        "product_id", CORE_R25),
    ("order_by_text_variable_desc_refused", "DECLARE @a varchar(10) = 'x'; SELECT TOP 2 product_id FROM products "
                                            "ORDER BY @a DESC, product_id", CORE_R25),
    ("order_by_variable_union_refused", "DECLARE @a int = 2; SELECT product_id FROM products UNION SELECT order_id "
                                        "FROM orders ORDER BY @a", CORE_R25),
    ("order_by_variable_expression", "DECLARE @a int = 2; SELECT TOP 3 product_id FROM products ORDER BY @a + 0, "
                                     "product_id", {}),
    ("order_by_variable_case", "DECLARE @a int = 1; SELECT TOP 2 product_id FROM products ORDER BY CASE WHEN @a = 1 "
                               "THEN sku END, product_id", {}),
    ("window_order_by_variable", "DECLARE @a int = 2; SELECT TOP 2 product_id, COUNT(*) OVER (ORDER BY @a) AS n FROM "
                                 "products ORDER BY product_id", {}),
    ("star_without_from_refused", "SELECT *", CORE_R25),
    ("distinct_star_without_from_refused", "SELECT DISTINCT *", CORE_R25),
    ("top_star_without_from_refused", "SELECT TOP 1 *", CORE_R25),
    # an unaliased projection has no name on
    # SQL Server, so a bare ORDER BY name is the table column; SQLGlot (the typing copy: T03 then sorted an int column
    # as text) and PostgreSQL (CASE .. ELSE col END and CAST(col ..) take the name col) bound it to the projection
    ("iif_order_by_column", "SELECT TOP 3 product_id, IIF(qty_on_hand > 50, 0, qty_on_hand) FROM products ORDER BY "
                            "qty_on_hand DESC", {}),
    ("cast_text_order_by_column", "SELECT TOP 3 product_id, CAST(qty_on_hand AS varchar(12)) FROM products WHERE "
                                  "qty_on_hand IS NOT NULL ORDER BY qty_on_hand", {}),
    ("case_order_by_column", "SELECT product_id, CASE WHEN qty_on_hand > 50 THEN 0 ELSE qty_on_hand END FROM products "
                             "WHERE product_id BETWEEN 5 AND 13 ORDER BY qty_on_hand, product_id", {}),
    ("cast_money_order_by_desc", "SELECT TOP 4 order_id, CAST(total_amount AS varchar(20)) FROM orders ORDER BY "
                                 "total_amount DESC, order_id", {}),
    ("left_order_by_text_column", "SELECT TOP 3 product_id, LEFT(sku, 3) FROM products ORDER BY sku, product_id", {}),
    ("isnull_order_by_column", "SELECT TOP 3 product_id, ISNULL(qty_on_hand, 0) FROM products ORDER BY qty_on_hand, "
                               "product_id", {}),
    ("alias_named_as_column_order_by", "SELECT TOP 3 product_id, qty_on_hand * -1 AS qty_on_hand FROM products WHERE "
                                       "qty_on_hand IS NOT NULL ORDER BY qty_on_hand", {}),
]


def core_cases():
    """The cases of the core group, with the expectation of the fixed head."""
    out = []
    for entry in CORE_C1:
        name, text, check = entry[:3]
        given = entry[3] if len(entry) > 3 else {}
        out.append({"category": "dml", "id": "matrix_c1_" + name, "rules": ["P7"], "check": check,
                    "why": "the write target binds only to its table or an alias of its own "
                           "FROM (%s)" % name.replace("_audit_input", "").replace("_", " "), "tsql": text,
                    "expect": {t: dict(given.get(t, {})) for t in ("oracle", "postgres")}})
    for entry in CORE_C2:
        name, text = entry[:2]
        given = entry[2] if len(entry) > 2 else {}
        out.append({"category": "query", "id": "matrix_c2_" + name, "rules": ["P3"],
                    "why": "& ^ | at the level of binary + - (%s)" % name.replace("_", " "),
                    "tsql": text, "expect": {t: dict(given.get(t, {})) for t in ("oracle", "postgres")}})
    for name, text, given in CORE_FORMS:
        out.append({"category": "query", "id": "matrix_f_" + name, "rules": ["V01"] if "@" in text else ["P5"],
                    "why": "a core form (%s)"
                           % name.replace("_", " "), "tsql": text,
                    "expect": {t: dict(given.get(t, {})) for t in ("oracle", "postgres")}})
    for name, text, check in CORE_C2_WRITES:
        out.append({"category": "dml", "id": "matrix_c2_" + name, "rules": ["P3"], "check": check,
                    "why": "& ^ | at the level of binary + - in a write (%s)"
                           % name.replace("_", " "), "tsql": text, "expect": {"oracle": {}, "postgres": {}}})
    return out


def all_cases(tsql, tsql_literals):
    """Every generated finish case of the matrix (rounds 3 to 6), in the order of tools/tsql_finish_cases.json."""
    return v01_cases(tsql) + l06_cases(tsql_literals) + v01_chain_cases(tsql) + l06_typed_cases(tsql_literals) \
        + v01_edge_cases() + l04_nchar_cases() + v01_random_cases() + reported_input_cases() \
        + v01_aggregate_cases(tsql) + v01_select_assign_cases() + v01_chain_length_cases() + extra_cases() \
        + v01_sela_dimension_cases() + v01_source_position_cases() + h_input_cases() + k_input_cases() \
        + fuzz_cases() + core_cases()


def _pin_empty_as_null(case):
    """A KNOWN empty_vs_null case pins its rows: the SQL Server rows with '' as NULL (Oracle stores '' as NULL)."""
    result = case.get("mssql_result")
    for target in ("oracle", "postgres"):
        expect = case["expect"][target]
        if expect.get("known") == "empty_vs_null" and "known_rows" not in expect and result \
                and result.get("rows") is not None:
            expect["known_rows"] = [[None if v == "" else v for v in row] for row in result["rows"]]


def _form(form):
    return form if isinstance(form, str) else "refused " + form[1]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args(argv)
    from tsql_translator import tsql
    from tsql_translator import tsql_literals
    cases = all_cases(tsql, tsql_literals)
    ids = [c["id"] for c in cases]
    if len(ids) != len(set(ids)):
        raise SystemExit("duplicate matrix ids: %s" % sorted({i for i in ids if ids.count(i) > 1}))
    if args.list:
        for case in cases:
            print(case["id"], "|", case["tsql"])
    if args.write:
        doc = json.loads(FINISH.read_text(encoding="utf-8"))
        old = {c["id"]: c for c in doc["cases"] if c["id"].startswith(MATRIX_PREFIXES)}
        for case in cases:
            before = old.get(case["id"])
            # a fuzzer case brings its SQL Server reference from the fuzzer run
            case["mssql_result"] = before.get("mssql_result") if before and before["tsql"] == case["tsql"] \
                else case.get("mssql_result")
            _pin_empty_as_null(case)
        unpinned = [c["id"] for c in cases if any(c["expect"][t].get("known") and "known_rows" not in c["expect"][t]
                                                  for t in ("oracle", "postgres"))]
        if unpinned:
            print("KNOWN cases without pinned rows (record the SQL Server reference, then --write again): %s"
                  % ", ".join(unpinned))
        doc["cases"] = [c for c in doc["cases"] if not c["id"].startswith(MATRIX_PREFIXES)] + cases
        FINISH.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("matrix cases: %d (V01 %d, L06 %d, L04 %d; chains %d, typed constants %d)" % (
        len(cases), sum(1 for i in ids if "_v01_" in i), sum(1 for i in ids if "_l06_" in i),
        sum(1 for i in ids if "_l04_" in i),
        sum(1 for i in ids if i.startswith("matrix_v01_chain_")), sum(1 for i in ids if i.startswith("matrix_l06_typed_"))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
