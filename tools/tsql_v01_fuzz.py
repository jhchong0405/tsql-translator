#!/usr/bin/env python3
"""Differential fuzzer of the V01 variable values.

usage: tsql_v01_fuzz.py [--seed N] [--count N] [--head-seeds N] [--head-count N] [--sha SHA] [--gate]
                        [--db-prefix NAME] [--out FILE] [--write-cases FILE] [--env-dir DIR] [--keep-dbs]
                        [--reuse-dbs] [--show N] [--list]

The fuzzer generates variable scripts from a grammar, with seeds, runs each one on SQL Server 2022 (the reference)
and, translated by ``tsql.translate()`` with the fixture catalogue, on Oracle XE 18c and PostgreSQL 16 (the engine
layer of tests/engines: the same databases, session settings, row normalisation and error classes as
check_tsql_engines.py), and classes each script per target:

* ``equal``: the same rows, or an error of the same class on both engines;
* ``refused``: the translator refuses the script (a loud answer, with its refusal id);
* ``loud_invalid_sql`` / ``loud_error``: the target raises an error where SQL Server gives rows or an error of another
  class (``invalid_sql`` for an Oracle ORA-009xx, ORA-00904, ORA-00932, ORA-22818, a PostgreSQL syntax error or an
  undefined function or operator);
* ``silent``: the rows differ with no refusal, or SQL Server raises an error (any error: a run-time error, an error of
  an error class, or a compile error of the script) and the target gives rows with no refusal;
* ``silent_type`` (the type lane of check_tsql_engines.py): the rows are equal, but a bare variable column of the last
  SELECT has a type other than its declared type on the target (PostgreSQL), or an integer or decimal(p, s) variable
  holds a value with more decimal places than its type has (both targets);
* ``owned``: a silent difference that an owner rule gives to another rule group or to a recorded decision. Each
  owner rule has the rule id of its owner, and it owns a line only by its cause: the construct must sit in the read
  path of the last SELECT (the statements that assign a variable that the last SELECT reads, also through other
  variables), W30 only when the translation shows W30 (it is tried first), W01 only for an empty_vs_null difference,
  fixture-date only for a time_part difference (or the DUMP type of a DATE difference on the type lane) or when the
  same script on SQL Server with the values of the Oracle DATE twin (no fraction of a second) is equal, and ``ties``
  only when the same script with a unique order is equal on that target (a tie never hides a type-lane or another
  difference). An owner rule of rule groups P2 to P5 owns nothing once the translator registers its rule: the next
  rule is tried, and with none left the line stays silent. The summary counts
  the lines per rule.

Seeds. ``--seed`` (default 6, ``--count`` 2,400 scripts) is the fixed regression seed. ``--head-seeds N`` adds N fresh
seeds derived from the commit under test: ``int(sha[:8], 16) + i`` for i = 0 .. N - 1 (``--sha`` names the commit;
default ``git rev-parse HEAD`` of this checkout), ``--head-count`` scripts each. ``--gate`` is seed 6 with 2,400
scripts plus 3 head seeds of 2,000 scripts (6,000 fresh scripts); a commit cannot pass by fitting one seed.

The grammar: every V01 declared type (also smalldatetime, nchar and decimal with p > 18); DECLARE with a value
(several declarators in one DECLARE too), SET, a compound SET (+= -= *= /= %= &= |= ^=), a re-assignment that reads
the variable (SET @v = @v .., SET @v = ~@v), SELECT assignment with and without FROM (one to three targets, the same
target twice, TOP 1, TOP n, TOP (@k) with k = 0, NULL, negative or positive, a unique-key filter, no row, many rows,
ORDER BY with a unique order, with ties and by position, JOIN, GROUP BY, DISTINCT, a CTE); sources: literals of each
family, aggregates, AVG(DISTINCT), window functions, POWER, LEN, DATEDIFF, DATEPART, YEAR, MONTH, DAY, ASCII,
CONVERT and CAST, CASE, integer division and %, ``/`` over AVG, AVG(DISTINCT), a window AVG and POWER, an expression
around a scalar subquery ((SELECT ..) - 1), large values (POWER(2, 40), tinyint * tinyint), DATEADD, earlier variables
(with + - * / %, unary minus and ~ & | ^), the target itself (accumulators) and random functions; uses: the select
list, ``* / % + -``, unary minus, ``~ & | ^``, mixed chains of ``& ^ |`` with binary ``+ -`` (BITMIX: one level, left
to right on SQL Server; also in sources, re-assignments, SELECT assignment columns, compound operands and WHERE),
WHERE, JOIN ON, GROUP BY, HAVING, ORDER BY, TOP (@n), IN, BETWEEN,
ISNULL, CAST to varchar, LEFT, SUBSTRING and REPLICATE arguments, comparisons with '' and with typed constants, a
date variable against a date column and in DATEADD, text concatenation, LIKE and LEN of a text variable. A random
script compares the random value with itself, so its SQL Server result is fixed.

Each script has a signature (assignment form, what the source reads, the row count, source kind, declared type, use);
the summary counts the outcomes per class and per owner rule and lists the silent signatures. ``--write-cases FILE``
writes the format of tools/tsql_v01_fuzz_cases.json: one script per signature whose worst class is silent,
silent_type or loud_invalid_sql, as a finish case with its SQL Server reference (``mssql_result``) and the expectation
of the commit under test. When FILE exists, its cases are
kept, the new signatures are added, and the header (``format``, ``parts``) says what each part holds. The private
databases ``<prefix>_query`` (fixture plus the query extras) are built at the start and dropped at the end.

Run it with the probe venv (pymssql, psycopg, oracledb, sqlglot 30.23.0). It prints no password.
"""
import argparse
import collections
import json
import random
import re
import subprocess
import sys
import time
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOL_DIR))
sys.path.insert(1, str(TOOL_DIR / "tests" / "engines"))

DEFAULT_SEED = 6
DEFAULT_COUNT = 2400
GATE_HEAD_SEEDS = 3
GATE_HEAD_COUNT = 2000
ROW = "FROM orders WHERE order_id = 1001"

# declared types -> family
TYPES = {"tinyint": "int", "smallint": "int", "int": "int", "bigint": "int", "decimal(10,2)": "dec",
         "decimal(6,3)": "dec", "numeric(12,4)": "dec", "decimal(5,1)": "dec", "decimal(20,4)": "dec",
         "decimal(38,2)": "dec", "numeric(28,10)": "dec", "money": "money", "smallmoney": "money", "bit": "bit",
         "float": "float", "real": "float", "date": "date", "datetime": "datetime", "smalldatetime": "datetime",
         "datetime2(0)": "dt2", "datetime2(3)": "dt2", "datetime2(7)": "dt2", "time(0)": "time", "time(3)": "time",
         "char(6)": "text", "nchar(4)": "text", "varchar(12)": "text", "varchar(30)": "text", "varchar(max)": "text",
         "nvarchar(20)": "text"}
NUMBER_TYPES = [t for t, f in TYPES.items() if f in ("int", "dec", "money", "bit", "float")]
INT_TYPES = [t for t, f in TYPES.items() if f == "int"]
DATE_TYPES = [t for t, f in TYPES.items() if f in ("date", "datetime", "dt2", "time")]
TEXT_TYPES = [t for t, f in TYPES.items() if f == "text"]
DEC_TYPES = ("decimal", "numeric", "money", "smallmoney", "float", "real")

# scalar sources: (T-SQL, tag, family). The order_lines rows of orders 1003 (qty 1, 1), 1006 (5, 10, 25, 12),
# 1007 (3, 2), 1009 (1, -1) and 1012 (3, 15, 2) stay inside the int range; order 1 has no line.
LITERALS = [("0", "lit_int", "int"), ("1", "lit_int", "int"), ("7", "lit_int", "int"), ("255", "lit_int", "int"),
            ("256", "lit_int", "int"), ("-3", "lit_int", "int"), ("32767", "lit_int", "int"),
            ("2.5", "lit_dec", "dec"), ("2.25", "lit_dec", "dec"), ("-1.5", "lit_dec", "dec"),
            ("0.125", "lit_dec", "dec"), ("12.3456", "lit_dec", "dec"), ("2.5E0", "lit_float", "float"),
            ("1E0", "lit_float", "float"), ("$2.5", "lit_money", "money"), ("$10", "lit_money", "money"),
            ("NULL", "lit_null", "null"), ("'5'", "lit_text_num", "text"), ("''", "lit_blank", "text"),
            ("'  '", "lit_blank", "text"), ("'abc'", "lit_text", "text"), ("'2024-02-29'", "lit_date_text", "text")]
LINE_ORDERS = ["1003", "1006", "1007", "1009", "1012"]
INT_AGG = ["SUM({c})", "AVG({c})", "MIN({c})", "MAX({c})", "COUNT(*)", "COUNT({c})", "AVG(DISTINCT {c})",
           "SUM({c}) / 2", "AVG({c}) * 2", "MAX({c}) % 4", "AVG({c}) + 1", "AVG(CONVERT(int, unit_price))",
           "AVG(CAST(line_amount AS int))", "SUM(DISTINCT {c})", "AVG({c} * 1)", "AVG(POWER({c}, 2))",
           "AVG({c}) / 2", "AVG(DISTINCT {c}) / 2", "AVG(POWER({c}, 1)) / 2", "MAX({c}) - 1", "10 - MIN({c})"]
DEC_AGG = ["SUM(unit_price)", "AVG(unit_price)", "MIN(line_amount)", "MAX(line_amount)", "AVG(line_amount)",
           "SUM(unit_price) / 2", "AVG(unit_price) * 2", "MAX(unit_price) - 1"]
WINDOW = ["AVG({c}) OVER (PARTITION BY order_id)", "SUM({c}) OVER (PARTITION BY order_id)",
          "MIN({c}) OVER (PARTITION BY order_id)", "COUNT(*) OVER (PARTITION BY order_id)",
          "AVG({c}) OVER ()", "MAX({c}) OVER (PARTITION BY order_id) / 2", "AVG({c}) OVER (PARTITION BY order_id) / 2"]
INT_FUNCS = [("LEN(sku)", "len", "products", "product_id"), ("ASCII(sku)", "ascii", "products", "product_id"),
             ("DATEDIFF(day, order_date, due_date)", "datediff", "orders", "order_id"),
             ("DATEPART(day, order_date)", "datepart", "orders", "order_id"),
             ("YEAR(order_date)", "year", "orders", "order_id"), ("MONTH(due_date)", "month", "orders", "order_id"),
             ("DAY(order_date)", "day", "orders", "order_id"),
             ("POWER(qty, 2)", "pow_int", "order_lines", None), ("POWER(qty, -1)", "pow_int", "order_lines", None),
             ("POWER(qty, 0.5)", "pow_int", "order_lines", None), ("POWER(qty, 1) / 2", "pow_div", "order_lines", None),
             ("POWER(unit_price, 2)", "pow_dec", "order_lines", None),
             ("CONVERT(int, unit_price)", "convert_int", "order_lines", None),
             ("CAST(line_amount AS int)", "cast_int", "order_lines", None), ("ABS(qty)", "abs", "order_lines", None),
             ("qty / 2", "intdiv", "order_lines", None), ("qty % 3", "mod", "order_lines", None),
             ("CASE WHEN qty > 2 THEN qty ELSE 0 END", "case", "order_lines", None),
             ("CAST(is_active AS int)", "bit_col", "products", "product_id")]
# an expression around a scalar subquery: the value is not folded, so a use under a stronger operator needs its
# parentheses
EXPR_SOURCES = [("(SELECT MAX(qty) FROM order_lines WHERE order_id = {o}) - 1", "int"),
                ("(SELECT MIN(qty) FROM order_lines WHERE order_id = {o}) + 2", "int"),
                ("10 - (SELECT MAX(qty) FROM order_lines WHERE order_id = {o})", "int"),
                ("(SELECT COUNT(*) FROM order_lines WHERE order_id = {o}) - 1", "int"),
                ("(SELECT MAX(qty) FROM order_lines WHERE order_id = {o}) * 2 - 3", "int"),
                ("(SELECT MAX(unit_price) FROM order_lines WHERE order_id = {o}) - 1", "dec"),
                ("(SELECT is_active FROM products WHERE product_id = {p})", "bit"),
                ("(SELECT is_priority FROM orders WHERE order_id = {r})", "bit")]
LARGE_SOURCES = [("POWER(2, 40)", "large_pow", "int"), ("POWER(2, 30)", "large_pow", "int"),
                 ("2147483647", "lit_int", "int"), ("2147483647 + 1", "large_lit_plus", "int"),
                 ("(SELECT big_qty FROM order_lines WHERE order_id = 1010 AND line_no = 2)", "large_col", "int")]
UNIQUE_ROWS = {"products": ["5", "6", "7", "9", "11", "12", "13"],
               "orders": ["1001", "1003", "1005", "1007", "1012"]}
# SELECT assignment tables: the row filters and a unique order of each
SELA = {
    "order_lines": {"int": ["qty", "line_no", "product_id"], "dec": ["unit_price", "line_amount"],
                    "zero": "order_id = 1", "one": "order_id = {o} AND line_no = 1",
                    "many": ["order_id = {o}", "order_id IN (1007, 1012)"], "order": "order_id, line_no",
                    "order_not_unique": "order_id", "group": "order_id"},
    "products": {"int": ["qty_on_hand", "product_id"], "dec": ["unit_price", "weight_kg"],
                 "zero": "product_id = 999", "one": "product_id = {p}",
                 "many": ["product_id BETWEEN 9 AND 13", "product_id IN (5, 6, 7)", "parent_id = 2"],
                 "order": "product_id", "order_not_unique": "parent_id", "group": "parent_id"},
}
USES_INT = ["plain", "div", "mod", "mul", "plus", "where", "join_on", "group_by", "having", "order_by", "top", "left",
            "substring", "replicate", "cmp_blank", "cmp_typed", "div_dec", "neg", "rsub", "bitnot", "bitand",
            "bitor", "bitxor", "in", "between", "isnull", "cast_varchar", "bitmix", "bitmix", "where_bitmix"]
USES_BIT = ["plain", "plus", "where", "cmp_blank", "cmp_typed", "bitnot", "bitand", "bitor", "bitxor", "in",
            "isnull", "cast_varchar", "bitnot_case", "bitmix"]
# mixed chains of & ^ | with binary + - (SQL Server operator precedence, level 3: one level, left to right; SQLGlot
# binds + - tighter): x stands for the value
BITMIX = ["{x} & 6 + 1", "{x} | 1 - 1", "{x} ^ 3 + 2", "{x} + 1 & 6", "10 - {x} ^ 1", "{x} & 7 | 1 + 2",
          "2 + {x} & 7 - 1", "{x} ^ {x} + 1", "{x} & 6 * 2 - 1", "{x} - 1 | 1 + 1"]
USES_NUM = ["plain", "div", "mul", "plus", "where", "join_on", "order_by", "cmp_blank", "cmp_typed", "div_dec", "neg",
            "rsub", "between", "isnull"]
USES_DATE = ["plain", "cmp_blank", "where_date", "dateadd"]
USES_TEXT = ["plain", "cmp_blank", "where_text", "concat", "like", "len", "isnull"]
USES_OTHER = ["plain", "cmp_blank", "where_text"]
COMPOUND = {"int": ["+=", "-=", "*=", "/=", "%=", "&=", "|=", "^="], "bit": ["&=", "|=", "^="],
            "dec": ["+=", "-=", "*=", "/="], "money": ["+=", "-=", "*=", "/="], "float": ["+=", "-=", "*="],
            "text": ["+="]}


class Gen:
    """One script: its statements, the final SELECT, the read path and the signature parts."""

    def __init__(self, rnd):
        self.r = rnd
        self.decls = []
        self.vars = {}  # name -> declared type
        self.tags = {}
        self.stmts = []  # [(text, assigned names, read names)]

    def pick(self, seq):
        return self.r.choice(seq)

    def add(self, text, sets, reads=None):
        self.decls.append(text)
        names = set(re.findall(r"@(\w+)", text)) if reads is None else set(reads)
        self.stmts.append((text, set(sets), names - set(sets) if reads is None else names))

    def declare(self, name, dtype, value=None):
        self.vars[name] = dtype
        self.add("DECLARE @%s %s%s;" % (name, dtype, "" if value is None else " = " + value), [name],
                 set(re.findall(r"@(\w+)", value or "")))

    def family(self, name):
        return TYPES.get(self.vars.get(name), "text")

    # -- sources ----------------------------------------------------------------------------------------------------
    def scalar_source(self, family_hint=None):
        """(T-SQL, tag, family) of a value for DECLARE or SET."""
        r = self.r
        kinds = ["literal", "agg", "agg", "window", "func", "func", "earlier", "random", "expr", "large", "tiny"]
        if family_hint in ("date", "datetime", "dt2", "time"):
            kinds = ["date_literal", "date_query", "date_query", "earlier", "dateadd"]
        elif family_hint == "text":
            kinds = ["text_literal", "text_query", "func", "agg", "text_expr"]
        kind = self.pick(kinds)
        if kind == "literal":
            return self.pick(LITERALS)
        if kind == "agg":
            c = self.pick(["qty", "line_no"])
            if r.random() < 0.3:
                text, family = self.pick(DEC_AGG), "dec"
            else:
                text, family = self.pick(INT_AGG).format(c=c), "int"
            where = "order_id = %s" % self.pick(LINE_ORDERS + ["1"])
            tag = "agg_" + re.sub(r"\W+", "_", text.split("(")[0].lower()).strip("_")
            if "DISTINCT" in text:
                tag += "_distinct"
            if "CONVERT" in text or "CAST" in text:
                tag += "_convert"
            if "POWER" in text:
                tag += "_power"
            if re.search(r"\) [/*+%-] \d+$|^\d+ - ", text):
                tag += "_op"
            return "(SELECT %s FROM order_lines WHERE %s)" % (text, where), tag, family
        if kind == "window":
            text = self.pick(WINDOW).format(c=self.pick(["qty", "unit_price"]))
            where = "order_id = %s" % self.pick(LINE_ORDERS)
            tag = "window_" + text.split("(")[0].lower() + ("_div" if text.endswith("/ 2") else "")
            return "(SELECT TOP 1 %s FROM order_lines WHERE %s ORDER BY line_no)" % (text, where), tag, "num"
        if kind == "func":
            text, tag, table, key = self.pick(INT_FUNCS)
            if r.random() < 0.3 and table == "order_lines":
                agg = self.pick(["AVG", "SUM", "MAX"])
                return ("(SELECT %s(%s) FROM order_lines WHERE order_id = %s)" % (agg, text, self.pick(LINE_ORDERS)),
                        "agg_%s_%s" % (agg.lower(), tag), "int")
            if r.random() < 0.3 and table in ("orders", "products"):
                return ("(SELECT AVG(%s) FROM %s WHERE %s < %s)" % (text, table, key, self.pick(UNIQUE_ROWS[table])),
                        "agg_avg_%s" % tag, "int")
            if table == "order_lines":
                where = "order_id = %s AND line_no = 1" % self.pick(LINE_ORDERS)
            else:
                where = "%s = %s" % (key, self.pick(UNIQUE_ROWS[table]))
            return "(SELECT %s FROM %s WHERE %s)" % (text, table, where), tag, "int"
        if kind == "expr":
            text, family = self.pick(EXPR_SOURCES)
            return (text.format(o=self.pick(LINE_ORDERS), p=self.pick(UNIQUE_ROWS["products"] + ["10"]),
                                r=self.pick(UNIQUE_ROWS["orders"] + ["1002"])),
                    "expr_" + ("query" if text.startswith("(") and text.endswith(")") else "op"), family)
        if kind == "large":
            return self.pick(LARGE_SOURCES)
        if kind == "tiny":
            if "t" not in self.vars:
                self.declare("t", "tinyint", self.pick(["255", "200", "16", "(SELECT MAX(qty) FROM order_lines "
                                                                          "WHERE order_id = 1006)"]))
            return self.pick([("@t * @t", "tiny_mul", "int"), ("@t + @t", "tiny_plus", "int"),
                              ("@t * 2", "tiny_mul_int", "int"), ("@t - 20", "tiny_minus", "int")])
        if kind == "earlier":
            numbers = [n for n, t in self.vars.items() if TYPES.get(t) in ("int", "dec", "money", "bit", "float")]
            if family_hint in ("date", "datetime", "dt2", "time"):
                numbers = [n for n, t in self.vars.items() if TYPES.get(t) in ("date", "datetime", "dt2")]
                if numbers:
                    return "@" + self.pick(numbers), "earlier_copy", "date"
                return self.scalar_source("date")
            if not numbers:
                return self.pick(LITERALS)
            v = self.pick(numbers)
            ops = ["+ 1", "* 2", "/ 2", "% 3", "- 1", "* 1.5", "/ 2.0", "", "* @%s" % v, "neg", "rsub"]
            if TYPES.get(self.vars[v]) in ("int", "bit"):
                ops += ["~", "& 6", "| 1", "^ 3", "bitmix"]
            op = self.pick(ops)
            if op == "neg":
                return "-@%s" % v, "earlier_neg", "num"
            if op == "rsub":
                return "10 - @%s" % v, "earlier_rsub", "num"
            if op == "~":
                return "~@%s" % v, "earlier_bitnot", "num"
            if op == "bitmix":
                return self.pick(BITMIX).format(x="@" + v), "earlier_bitmix", "num"
            return ("@%s %s" % (v, op)).strip(), "earlier_" + {"+": "plus", "*": "mul", "/": "div", "%": "mod",
                                                                 "-": "minus", "&": "bitand", "|": "bitor",
                                                                 "^": "bitxor"}.get(op[:1], "copy"), "num"
        if kind == "random":
            return self.pick([("RAND()", "rand", "float"),
                              ("(SELECT TOP 1 qty FROM order_lines WHERE order_id = 1006 ORDER BY NEWID())", "newid",
                               "int"),
                              ("(SELECT MAX(qty) FROM order_lines WHERE order_id = 1006 AND RAND() < 2)", "rand_where",
                               "int")])
        if kind == "date_literal":
            return self.pick([("'2024-02-29'", "lit_date", "date"), ("'2024-01-31 23:59:59.997'", "lit_dt", "dt"),
                              ("'20240229'", "lit_date", "date"), ("'12:34:56.789'", "lit_time", "time")])
        if kind == "date_query":
            return self.pick([("(SELECT order_date FROM orders WHERE order_id = %s)" % self.pick(UNIQUE_ROWS["orders"]),
                               "q_datetime", "datetime"),
                              ("(SELECT MAX(due_date) FROM orders)", "q_date", "date"),
                              ("(SELECT ordered_at FROM orders WHERE order_id = 1006)", "q_dt2", "dt2"),
                              ("(SELECT launched_on FROM products WHERE product_id = 7)", "q_date", "date")])
        if kind == "dateadd":
            return self.pick([("DATEADD(day, 1, (SELECT due_date FROM orders WHERE order_id = %s))"
                               % self.pick(UNIQUE_ROWS["orders"]), "dateadd_q_date", "date"),
                              ("DATEADD(month, -1, (SELECT order_date FROM orders WHERE order_id = %s))"
                               % self.pick(UNIQUE_ROWS["orders"]), "dateadd_q_datetime", "datetime"),
                              ("DATEADD(day, 30, '2024-01-31')", "dateadd_lit", "datetime")])
        if kind == "text_literal":
            return self.pick([("'abc'", "lit_text", "text"), ("''", "lit_blank", "text"), ("'  x '", "lit_text",
                                                                                          "text"),
                              ("N'Ab'", "lit_ntext", "text"), ("'5'", "lit_text_num", "text")])
        if kind == "text_expr":
            return self.pick([("(SELECT sku FROM products WHERE product_id = %s) + '-x'"
                               % self.pick(UNIQUE_ROWS["products"]), "q_text_concat", "text"),
                              ("'OF' + '-'", "lit_text_concat", "text")])
        return self.pick([("(SELECT sku FROM products WHERE product_id = %s)" % self.pick(UNIQUE_ROWS["products"]),
                           "q_text", "text"), ("(SELECT MAX(status) FROM orders)", "q_text_agg", "text"),
                          ("(SELECT name FROM products WHERE product_id = 7)", "q_ntext", "text")])

    def declared_for(self, family):
        """A declared type for a source family (mostly a type of the same family, sometimes any type)."""
        if self.r.random() < 0.15:
            return self.pick(list(TYPES))
        if family in ("int", "num", "null"):
            return self.pick(NUMBER_TYPES + INT_TYPES)
        if family == "bit":
            return self.pick(["bit", "bit", "int", "tinyint", "decimal(5,1)"])
        if family in ("dec", "money", "float"):
            return self.pick(NUMBER_TYPES)
        if family in ("date", "datetime", "dt2", "dt", "time"):
            return self.pick(DATE_TYPES + ["varchar(30)"])
        return self.pick(TEXT_TYPES + INT_TYPES)

    # -- assignment forms -------------------------------------------------------------------------------------------
    def helpers(self):
        """0 to 2 earlier variables."""
        for i in range(self.r.choice([0, 0, 1, 2])):
            text, tag, family = self.scalar_source()
            if tag in ("rand", "newid", "rand_where"):
                text, tag, family = self.pick(LITERALS[:12])
            self.declare("h%d" % i, self.declared_for(family), text)

    def form_declare(self, set_form=False):
        text, tag, family = self.scalar_source(self.pick([None, None, None, "date", "text"]))
        dtype = self.declared_for(family)
        if set_form:
            self.declare("v", dtype)
            self.add("SET @v = %s;" % text, ["v"])
        else:
            self.declare("v", dtype, text)
        self.tags.update(assign="set" if set_form else "declare", reads="-", rows="-", src=tag)
        return ["v"]

    def form_multi(self):
        """Several declarators in one DECLARE (SQL Server: a declarator cannot read an earlier one of the same
        DECLARE, Msg 137, so most of them read only helpers)."""
        text_a, tag_a, family_a = self.scalar_source()
        text_v, tag_v, family_v = self.scalar_source(self.pick([None, None, "text"]))
        if self.r.random() < 0.25:
            text_v, tag_v = "@a + 1", "same_declare"
        type_a, type_v = self.declared_for(family_a), self.declared_for(family_v)
        if tag_a in ("rand", "newid", "rand_where"):
            text_a, tag_a, family_a = self.pick(LITERALS[:12])
        self.vars["a"], self.vars["v"] = type_a, type_v
        self.add("DECLARE @a %s = %s, @v %s = %s;" % (type_a, text_a, type_v, text_v), ["a", "v"],
                 set(re.findall(r"@(\w+)", text_a + " " + text_v)) - {"a", "v"} | (
                     {"a"} if "@a" in text_v else set()))
        self.tags.update(assign="multi", reads="-", rows="-", src=tag_v)
        return ["v"]

    def form_compound(self):
        """DECLARE @v T = x; SET @v op= y."""
        text, tag, family = self.scalar_source()
        if tag in ("rand", "newid", "rand_where"):
            text, tag, family = self.pick(LITERALS[:12])
        dtype = self.pick(INT_TYPES + ["bit", "decimal(10,2)", "money", "float", "varchar(12)", "int", "int"])
        fam = TYPES[dtype]
        self.declare("v", dtype, self.pick(["5", "1", "0", "NULL", "'ab'" if fam == "text" else "7"]))
        op = self.pick(COMPOUND.get(fam, ["+="]))
        operand = self.pick([text, "2", "3", "(SELECT MAX(qty) FROM order_lines WHERE order_id = 1007) - 1",
                             "bitmix"]) \
            if fam != "text" else self.pick(["'x'", "(SELECT sku FROM products WHERE product_id = 5)"])
        if operand == "bitmix":
            operand = self.pick(BITMIX).format(x="(SELECT MAX(qty) FROM order_lines WHERE order_id = 1007)") \
                if fam in ("int", "bit") else "2"
        self.add("SET @v %s %s;" % (op, operand), ["v"], set(re.findall(r"@(\w+)", operand)) | {"v"})
        self.tags.update(assign="compound", reads="same", rows="-", src="op_" + {
            "+=": "plus", "-=": "minus", "*=": "mul", "/=": "div", "%=": "mod", "&=": "and", "|=": "or",
            "^=": "xor"}[op])
        return ["v"]

    def form_reassign(self):
        """DECLARE @v T = x; SET @v = <expression of @v>."""
        text, tag, family = self.scalar_source(self.pick([None, None, None, "date"]))
        if tag in ("rand", "newid", "rand_where"):
            text, tag, family = self.pick(LITERALS[:12])
        dtype = self.declared_for(family)
        self.declare("v", dtype, text)
        fam = TYPES.get(dtype, "text")
        if fam in ("int", "bit"):
            form = self.pick(["~@v", "-@v", "@v * 2", "@v - 1", "@v / 2", "@v & 3", "@v | 4", "@v ^ 1",
                              "10 - @v", "bitmix"])
            if form == "bitmix":
                form = self.pick(BITMIX).format(x="@v")
        elif fam in ("dec", "money", "float"):
            form = self.pick(["-@v", "@v * 2", "@v - 1", "@v / 2", "10 - @v", "@v * @v"])
        elif fam in ("date", "datetime", "dt2"):
            form = self.pick(["DATEADD(day, 1, @v)", "DATEADD(month, -1, @v)"])
        else:
            form = self.pick(["@v + 'x'", "LEFT(@v, 2)"])
        self.add("SET @v = %s;" % form, ["v"], {"v"})
        self.tags.update(assign="reassign", reads="same", rows="-", src=tag)
        return ["v"]

    def column_expr(self, table, target, reads, targets, agg, alias=""):
        """A source expression of a SELECT assignment that reads columns of ``table`` and maybe a target."""
        spec = SELA[table]
        c = alias + self.pick(spec["int"])
        d = alias + self.pick(spec["dec"])
        if agg:
            base = self.pick(["SUM(%s)" % c, "MAX(%s)" % c, "MIN(%s)" % c, "COUNT(*)", "AVG(%s)" % c,
                              "AVG(DISTINCT %s)" % c, "SUM(%s)" % d, "AVG(%s)" % d, "SUM(%s) / 2" % c,
                              "MAX(%s) %% 3" % c, "MAX(%s) - 1" % c, "AVG(%s) / 2" % c])
        else:
            base = self.pick([c, "%s * 2" % c, "%s / 2" % c, "%s %% 3" % c, d, "ABS(%s)" % c,
                              "CASE WHEN %s > 2 THEN %s ELSE 0 END" % (c, c), "POWER(%s, 2)" % c,
                              "CONVERT(int, %s)" % d, "%s + 1" % c, "%s - 1" % c, "bitmix"])
            if base == "bitmix":
                base = self.pick(BITMIX).format(x=c)
        if reads == "none":
            return base, "base"
        i = targets.index(target)
        if reads == "same":
            other = target
        elif reads == "earlier":
            other = targets[self.r.randrange(i)] if i > 0 else None
        else:
            other = targets[self.r.randrange(i + 1, len(targets))] if i + 1 < len(targets) else None
        if other is None:
            return base, "base"
        form = self.pick(["@{o} + {b}", "@{o} * 2", "@{o} + 1", "CASE WHEN {b} > @{o} THEN {b} ELSE @{o} END",
                          "@{o} / 2", "@{o} - {b}", "@{o} * 10", "10 - @{o}", "-@{o}", "@{o} % 3"])
        return form.format(o=other, b=base), "reads"

    def form_sela(self):
        table = self.pick(list(SELA))
        spec = SELA[table]
        n = self.pick([1, 1, 2, 2, 3])
        targets = ["a", "b", "c"][:n]
        rows = self.pick(["zero", "one", "top", "agg", "many", "many", "topn", "topk", "join", "group", "distinct",
                          "cte"])
        reads = self.pick(["none", "none", "same", "earlier", "later"])
        if n == 1 and reads in ("earlier", "later"):
            reads = "same"
        agg = rows in ("agg", "group")
        alias = ""
        if rows == "join":
            table, spec, alias = "order_lines", SELA["order_lines"], "l."
        exprs, read_any = [], False
        for t in targets:
            # one target of the statement reads the chosen kind; the others read nothing
            want = reads if (not read_any and (reads == "same" or (reads == "earlier" and t != "a")
                                               or (reads == "later" and t != targets[-1]))) else "none"
            expr, how = self.column_expr(table, t, want, targets, agg, alias)
            read_any = read_any or how == "reads"
            exprs.append("@%s = %s" % (t, expr))
        for t in targets:
            family = "int" if self.r.random() < 0.7 else "dec"
            dtype = self.declared_for(family) if self.r.random() < 0.3 else self.pick(
                ["int", "int", "smallint", "tinyint", "bigint", "decimal(10,2)", "money", "bit", "float"])
            self.declare(t, dtype, self.pick([None, "0", "5", "1"]))
        o = self.pick(LINE_ORDERS)
        p = self.pick(UNIQUE_ROWS["products"])
        top, order, group, head, source = "", "", "", "SELECT ", table
        where = self.pick(spec["many"]).format(o=o, p=p)
        if rows == "zero":
            where = spec["zero"]
        elif rows == "one":
            where = spec["one"].format(o=o, p=p)
        elif rows == "top":
            top = "TOP 1 "
            order = " ORDER BY %s" % (spec["order"] if self.r.random() < 0.8 else spec["order_not_unique"])
        elif rows == "topn":
            top = "TOP %d " % self.pick([2, 3])
            order = " ORDER BY %s" % self.pick([spec["order"], spec["order"] + " DESC"])
            if table == "products" and self.r.random() < 0.4:
                exprs[0] = "@%s = product_id" % targets[0]  # ORDER BY a position: the first item is the key
                order = " ORDER BY 1"
        elif rows == "topk":
            k = self.pick(["0", "NULL", "-1", "2", "3", "1"])
            self.declare("k", "int", k)
            top = "TOP (@k) "
            order = " ORDER BY %s" % spec["order"]
        elif rows == "join":
            source = "orders o JOIN order_lines l ON l.order_id = o.order_id"
            where = self.pick(["o.order_id = %s AND l.line_no = 1" % o, "o.order_id = %s" % o])
            order = self.pick(["", " ORDER BY l.order_id, l.line_no"])
        elif rows == "group":
            group = " GROUP BY %s" % spec["group"]
            order = self.pick(["", " ORDER BY %s" % spec["group"]])
        elif rows == "distinct":
            head = "SELECT DISTINCT "
        elif rows == "cte":
            # a CTE named as another catalogue table; a CTE named as the table it reads is recursive on SQL Server
            name = self.pick(["x", "orders" if table == "order_lines" else "order_lines"])
            cols = "order_id, line_no, qty, unit_price, line_amount, product_id" if table == "order_lines" else \
                "product_id, parent_id, qty_on_hand, unit_price, weight_kg"
            head = "WITH %s AS (SELECT %s FROM %s) SELECT " % (name, cols, table)
            source = name
            where = self.pick([spec["one"], spec["zero"]] + spec["many"]).format(o=o, p=p)
        else:
            order = self.pick([" ORDER BY %s" % spec["order"], " ORDER BY %s DESC" % spec["order"], "",
                               " ORDER BY %s" % spec["order_not_unique"]])
        names = set(targets) | ({"k"} if rows == "topk" else set())
        self.add("%s%s%s FROM %s WHERE %s%s%s;" % (head, top, ", ".join(exprs), source, where, group, order),
                 targets, names - set(targets) | ({t for t in targets if read_any}))
        # an order with ties: the ORDER BY does not hold a key (the WHERE pins order_id of order_lines at most)
        ties = bool(order) and spec["order"] not in order and order != " ORDER BY 1" and rows != "join"
        self.tags.update(assign="sela", reads=reads if read_any else "none", rows=rows,
                         src="agg" if agg else "col", order="ties" if ties else "unique" if order else "none")
        if ties:
            self.tags["twin_from"] = order
            self.tags["twin_to"] = order + ", " + ", ".join(c for c in spec["order"].split(", ") if c not in order)
        return targets

    def form_twice(self):
        """The same target twice in one SELECT assignment (a later read takes the latest value to its left)."""
        for t in ("a", "b", "c"):
            self.declare(t, self.pick(["int", "int", "smallint", "bigint", "decimal(10,2)"]), self.pick(["0", "5"]))
        if self.r.random() < 0.5:
            self.add("SELECT @a = 1, @b = @a, @a = 5, @c = @a;", ["a", "b", "c"], {"a"})
            self.tags.update(assign="twice", reads="earlier", rows="one", src="const")
        else:
            where = self.pick(["order_id = 1007 AND line_no = 1", "order_id = 1012 AND line_no = 2",
                               "order_id = 1007"])
            self.add("SELECT @a = qty, @a = @a * 10, @c = @a, @b = @a - 1 FROM order_lines WHERE %s;" % where,
                     ["a", "b", "c"], {"a"})
            self.tags.update(assign="twice", reads="earlier", rows="one" if "line_no" in where else "many",
                             src="col")
        return ["a", "b", "c"]

    def form_nofrom(self):
        n = self.pick([1, 2, 2, 3])
        targets = ["a", "b", "c"][:n]
        for t in targets:
            self.declare(t, self.pick(["int", "smallint", "decimal(10,2)", "money", "bit", "tinyint"]),
                         self.pick(["0", "5", None]))
        exprs, reads = [], "none"
        for i, t in enumerate(targets):
            if i > 0 and self.r.random() < 0.5:
                expr, reads = "@%s + %s" % (targets[i - 1], self.pick(["1", "2.5", "@" + t])), "earlier"
            elif self.r.random() < 0.2:
                expr, reads = "@%s * 2" % t, "same"
            else:
                expr = self.pick(["1", "7", "2.5", "300", "-1"])
            exprs.append("@%s = %s" % (t, expr))
        cond = self.pick(["", "", " WHERE 1 = 0", " WHERE @%s >= 0" % targets[0], " WHERE RAND() > 0.5"])
        self.add("SELECT %s%s;" % (", ".join(exprs), cond), targets)
        self.tags.update(assign="nofrom", reads=reads, rows="where" if cond else "one",
                         src="rand_where" if "RAND" in cond else "const")
        return targets

    # -- uses -------------------------------------------------------------------------------------------------------
    def use(self, targets):
        main = targets[0]
        dtype = self.vars[main]
        family = TYPES.get(dtype, "text")
        plain = ", ".join("@%s AS %s" % (t, t) for t in targets)
        if self.tags.get("src") in ("rand", "newid", "rand_where"):
            if self.tags.get("assign") == "nofrom":
                cond = " AND ".join("@%s = %s" % (t, "@" + t) for t in targets)
                self.tags["use"] = "random_same"
                return "SELECT CASE WHEN %s THEN 1 ELSE 0 END AS same %s" % (cond, ROW)
            self.tags["use"] = "random_same"
            return "SELECT CASE WHEN @%s = @%s THEN 1 ELSE 0 END AS same %s" % (main, main, ROW)
        uses = USES_INT if family == "int" else USES_BIT if family == "bit" else USES_NUM \
            if family in ("dec", "money", "float") else USES_DATE if family in ("date", "datetime", "dt2") \
            else USES_TEXT if family == "text" else USES_OTHER
        use = self.pick(uses)
        self.tags["use"] = use
        v = "@" + main
        if use == "plain":
            return "SELECT %s %s" % (plain, ROW)
        if use in ("div", "mod", "mul", "plus", "div_dec"):
            op = {"div": "/ 2", "mod": "% 3", "mul": "* 2", "plus": "+ 1", "div_dec": "/ 2.0"}[use]
            return "SELECT %s %s AS u, %s %s" % (v, op, plain, ROW)
        if use in ("neg", "rsub", "bitnot", "bitand", "bitor", "bitxor", "isnull", "cast_varchar"):
            form = {"neg": "-%s", "rsub": "10 - %s", "bitnot": "~%s", "bitand": "%s & 6", "bitor": "%s | 1",
                    "bitxor": "%s ^ 3", "isnull": "ISNULL(%s, -1)", "cast_varchar": "CAST(%s AS varchar(20))"}[use]
            if use == "isnull" and family == "text":
                form = "ISNULL(%s, 'none')"
            return "SELECT %s AS u, %s %s" % (form % v, plain, ROW)
        if use == "bitmix":
            return "SELECT %s AS u, %s %s" % (self.pick(BITMIX).format(x=v), plain, ROW)
        if use == "where_bitmix":
            return "SELECT order_id FROM orders WHERE %s ORDER BY order_id" % self.pick(
                ["order_id & 7 + 1 > %s" % v, "order_id - 1000 | 1 - 1 = %s" % v, "%s ^ order_id - 1000 > 3" % v])
        if use == "bitnot_case":
            return "SELECT CASE WHEN ~%s = 1 THEN 1 ELSE 0 END AS u, %s %s" % (v, plain, ROW)
        if use == "between":
            return "SELECT CASE WHEN %s BETWEEN 1 AND 5 THEN 1 ELSE 0 END AS u, %s %s" % (v, plain, ROW)
        if use == "in":
            return "SELECT order_id FROM orders WHERE order_id - 1000 IN (%s, 3) ORDER BY order_id" % v
        if use == "where":
            if family in ("int", "bit"):
                return "SELECT order_id FROM orders WHERE order_id - 1000 >= %s / 2 + 1 ORDER BY order_id" % v
            return "SELECT product_id FROM products WHERE unit_price >= %s ORDER BY product_id" % v
        if use == "where_text":
            return "SELECT order_id FROM orders WHERE order_no > %s OR %s IS NULL ORDER BY order_id" % (v, v)
        if use == "where_date":
            return "SELECT order_id FROM orders WHERE order_date >= %s ORDER BY order_id" % v
        if use == "dateadd":
            return "SELECT DATEADD(day, 1, %s) AS u, %s %s" % (v, plain, ROW)
        if use == "concat":
            return "SELECT %s + 'x' AS u, %s %s" % (v, plain, ROW)
        if use == "like":
            return "SELECT product_id FROM products WHERE sku LIKE %s + '%%' ORDER BY product_id" % v
        if use == "len":
            return "SELECT LEN(%s) AS u, %s %s" % (v, plain, ROW)
        if use == "join_on":
            return "SELECT COUNT(*) AS n FROM orders o JOIN order_lines l ON l.order_id = o.order_id AND l.qty > %s" % v
        if use == "group_by":
            return "SELECT MIN(order_id) AS o, COUNT(*) AS n FROM order_lines WHERE order_id < 1008 GROUP BY " \
                   "order_id + %s ORDER BY o" % v
        if use == "having":
            return "SELECT order_id FROM order_lines WHERE order_id < 1010 GROUP BY order_id HAVING SUM(qty) > %s " \
                   "ORDER BY order_id" % v
        if use == "order_by":
            return "SELECT TOP 3 product_id FROM products WHERE qty_on_hand IS NOT NULL ORDER BY ABS(qty_on_hand - " \
                   "%s), product_id" % v
        if use == "top":
            return "SELECT TOP (%s) order_id FROM orders ORDER BY order_id" % v
        if use == "left":
            return "SELECT LEFT(sku, %s) AS x FROM products WHERE product_id = 5" % v
        if use == "substring":
            return "SELECT SUBSTRING(sku, 1, %s) AS x FROM products WHERE product_id = 5" % v
        if use == "replicate":
            return "SELECT REPLICATE('x', %s) AS x FROM products WHERE product_id = 5" % v
        if use == "cmp_blank":
            return "SELECT CASE WHEN %s = '' THEN 1 ELSE 0 END AS u, %s %s" % (v, plain, ROW)
        return "SELECT CASE WHEN %s > 2.5 THEN 1 WHEN %s = 2 THEN 2 ELSE 0 END AS u, %s %s" % (v, v, plain, ROW)

    def read_path(self, final):
        """The statements that the last SELECT reads (a variable it reads, also through other variables)."""
        need = set(re.findall(r"@(\w+)", final))
        path = []
        for text, sets, reads in reversed(self.stmts):
            if sets & need:
                path.append(text)
                need |= reads
        return list(reversed(path))


def generate(seed, count):
    """The scripts of a seed: [{id, tsql, sig, tags, path}]."""
    out = []
    for i in range(count):
        g = Gen(random.Random(seed * 1000003 + i))
        g.helpers()
        form = g.pick(["declare", "declare", "set", "sela", "sela", "sela", "nofrom", "compound", "multi", "reassign",
                       "twice"])
        targets = {"declare": g.form_declare, "set": lambda: g.form_declare(set_form=True), "sela": g.form_sela,
                   "nofrom": g.form_nofrom, "compound": g.form_compound, "multi": g.form_multi,
                   "reassign": g.form_reassign, "twice": g.form_twice}[form]()
        final = g.use(targets)
        tags = dict(g.tags)
        tags["decl"] = g.vars[targets[0]]
        tags["helpers"] = sum(1 for n in g.vars if n.startswith("h"))
        sig = "%(assign)s|reads=%(reads)s|rows=%(rows)s|src=%(src)s|decl=%(decl)s|use=%(use)s" % tags
        text = " ".join(g.decls + [final])
        record = {"id": "fz%d_%05d" % (seed, i), "tsql": text, "sig": sig, "tags": tags,
                  "path": g.read_path(final) + [final],
                  "declared": dict(g.vars)}
        if tags.get("twin_from"):
            record["twin"] = text.replace(tags["twin_from"] + ";", tags["twin_to"] + ";", 1)
        out.append(record)
    return out


def head_seeds(sha, n):
    """The fresh seeds of a commit: int(sha[:8], 16) + i."""
    return [int(sha[:8], 16) + i for i in range(n)]


def head_sha():
    return subprocess.run(["git", "-C", str(TOOL_DIR), "rev-parse", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()


# -- classes -------------------------------------------------------------------------------------------------------

INVALID_ORA = re.compile(r"ORA-(009\d\d|00904|00932|22818|00937|00979|01788|00934|32034)")
INVALID_PG = ("SyntaxError", "UndefinedFunction", "UndefinedColumn", "GroupingError", "DatatypeMismatch",
              "WindowingError", "AmbiguousFunction", "FeatureNotSupported")
INT_COLUMNS = r"(qty|line_no|product_id|qty_on_hand|order_id|customer_id|LEN\(|ASCII\(|DATEPART\(|YEAR\(|MONTH\(|DAY\(|" \
              r"CAST\(\w+ AS int\)|" \
              r"DATEDIFF\(|POWER\((qty|line_no|product_id|qty_on_hand)|CONVERT\(int|CAST\(line_amount AS int|ABS\(qty|" \
              r"CASE WHEN qty)"


def _x03(ctx):
    for statement in ctx["path"]:
        names = re.findall(r"@(\w+) (?:[a-z0-9(), ]+? )?[-+*/%&|^]?= ", statement)
        assigned = re.findall(r"@(\w+) (?:[a-z0-9(), ]+? )?[-+*/%&|^]?= ([^,;]*AVG\([^)]*\)[^,;]*)", statement)
        for name, value in assigned:
            if ctx["declared"].get(name, "").startswith(DEC_TYPES) and re.search(r"AVG\((DISTINCT )?" + INT_COLUMNS,
                                                                                 value):
                return True
        if names and "AVG(" in statement and ctx["declared"].get(names[0], "").startswith(DEC_TYPES) \
                and re.search(r"AVG\((DISTINCT )?" + INT_COLUMNS, statement) and not assigned:
            return True
    return False


def _ref_msg(ctx):
    found = re.search(r"Msg (\d+)", ctx["ref_error"] or "")
    return int(found.group(1)) if found else None


# Owner rules: (rule id, owner text, predicate). The predicate reads the read path of the last SELECT (``path``, the
# statements in upper case), the last SELECT (``final``), the target, the class (``cls``), the difference text
# (``detail``, with the class of the engine harness in brackets: [empty_vs_null], [time_part], ..), the SQL Server
# error, the warnings of the translation and the declared types. The first rule whose predicate holds owns the line.
# A rule owns by the cause that the difference shows, not by a word of the script (an earlier version:
# W01 owned every Oracle line whose read path held '', also a blank read as NULL in arithmetic,
# and fixture-date every line that named ORDER_DATE, also overflow errors): W30 comes first (the translation shows
# it and an assignment that the statement does not read raised the SQL Server error), W01 needs the empty_vs_null
# difference and fixture-date the time_part difference (or the DUMP type of a DATE difference on the type lane), or
# a cause run: the same script on SQL Server with the values of the Oracle twin (``date_twin``: a row filter on a value
# with a fraction of a second, 2024-01-31 23:59:59.997, which the Oracle DATE twin stores as 23:59:59).
OWNER_RULES = [
    ("W30", "W30: SQL Server stops on an error of an assignment that the statement does not read (the translation "
            "shows W30)", lambda c: c["cls"] == "silent" and c["assign_error"] and "W30" in c["warnings"]),
    ("W01", "W01: Oracle stores '' as NULL",
     lambda c: c["target"] == "oracle" and "[empty_vs_null]" in c["detail"]),
    ("fixture-date", "fixture: a datetime column is an Oracle DATE (no fraction of a second)",
     lambda c: c["target"] == "oracle" and (c["date_twin"] == "equal" or "ORDER_DATE" in c["up"] and (
         "[time_part]" in c["detail"] or (c["cls"] == "silent_type" and "DUMP Typ=14" in c["detail"])))),
    ("D14", "D14 (P3): SQL Server compares a datetime (1/300 second) with a datetime2 value after converting it",
     lambda c: "ORDER_DATE" in c["final"] and any(c["declared"].get(n, "").startswith("datetime2")
                                                   for n in re.findall(r"@(\w+)", c["final"].lower()))),
    ("S01", "S01 (P2): LEN ignores the trailing blanks on SQL Server",
     lambda c: "LEN(" in c["final"]),
    ("X12", "X12 (P2): ISNULL has the type of its first argument on SQL Server",
     lambda c: "ISNULL(" in c["final"]),
    ("X02", "X02 (P2): money / int keeps 4 decimal places, truncated, on SQL Server",
     lambda c: any(c["declared"].get(n, "") in ("money", "smallmoney")
                   for n in re.findall(r"@(\w+) / ", c["final"].lower())) or (
         "numeric (rounding)" in c["detail"] and any(c["declared"].get(n, "") in ("money", "smallmoney")
                                                     for n in re.findall(r"@(\w+) /= ", " ".join(c["path"]).lower())))),
    ("X20", "X20 (P2): POWER of a decimal first argument has the decimal type of its argument on SQL Server",
     lambda c: re.search(r"POWER\((L\.)?(UNIT_PRICE|LINE_AMOUNT|WEIGHT_KG)", c["up"]) is not None),
    ("T04", "T04 (P4): SQL Server compares text without case",
     lambda c: "MAX(STATUS)" in c["up"] or "ORDER_NO >" in c["up"]),
    ("carried-nvarchar", "carried: an nvarchar value into a varchar variable (SQL Server writes '?'; P7 README)",
     lambda c: "SELECT NAME FROM PRODUCTS WHERE PRODUCT_ID = 7" in c["up"]),
    ("X05", "X05 (P2): CAST or CONVERT of a decimal to int truncates",
     lambda c: re.search(r"CONVERT\(INT, (L\.)?(UNIT_PRICE|LINE_AMOUNT|WEIGHT_KG)|CAST\((UNIT_PRICE|LINE_AMOUNT|"
                         r"WEIGHT_KG) AS INT", c["up"]) is not None),
    ("X03", "X03 (P2): AVG of an integer into a decimal, money or float variable", _x03),
    ("S09", "S09 (P2): REPLICATE with a negative count is NULL on SQL Server",
     lambda c: "REPLICATE(" in c["final"]),
    ("Q04", "Q04 (P4): TOP (NULL) and TOP (a negative count) raise an error on SQL Server",
     lambda c: _ref_msg(c) in (1014, 127) and "TOP (" in c["up"]),
    ("S06", "S06/S05 (P2): LEFT and SUBSTRING with a negative or a bit length raise an error on SQL Server",
     lambda c: _ref_msg(c) in (536, 537, 8116) and re.search(r"LEFT\(|SUBSTRING\(", c["final"]) is not None),
    ("D05", "D05 (P3): DATEDIFF counts the day boundaries on SQL Server",
     lambda c: c["target"] == "postgres" and "DATEDIFF(" in c["up"]),
    ("real", "carried: real is double precision on the targets",
     lambda c: any(c["declared"].get(n, "").startswith("real") for n in re.findall(r"@(\w+)", c["up"].lower()))
     and re.search(r"numeric \((rounding|value)\)", c["detail"]) is not None),
    ("X22", "X22 (P2): x % 0 raises Msg 8134 on SQL Server; Oracle MOD(x, 0) is x",
     lambda c: c["target"] == "oracle" and _ref_msg(c) == 8134 and "%" in " ".join(c["path"])),
    ("P2-overflow", "X03 (P2, carried sum_int_overflow): integer arithmetic of the last SELECT overflows on SQL Server",
     lambda c: c["final_error"] and c["ref_class"] == "overflow" and not c["assign_error"]),
]


def owner_of(record, target, entry, detail):
    """(rule id, owner text) of a silent line, or (None, None). An owner rule of another rule group of the batch
    (its text names the rule and the package: ``X05 (P2): ..``) owns nothing once that rule is registered in the
    translator: the next rule is tried, and with none
    left the line stays silent."""
    path = record.get("path") or [record["tsql"]]
    final = path[-1].upper()
    ref_error = record["mssql"].get("error") if not record["mssql"].get("ok") else None
    ctx = {"path": path, "up": " ".join(path).upper(), "final": final, "target": target, "detail": detail or "",
           "cls": entry.get("cls"),
           "ref_error": ref_error, "warnings": entry.get("warnings") or [], "declared": record.get("declared", {}),
           "assign_error": bool(record.get("assign_error")), "final_error": bool(ref_error),
           "ref_class": record.get("ref_class"), "date_twin": entry.get("date_twin")}
    for rule, text, predicate in OWNER_RULES:
        if predicate(ctx) and not merged_owner(text):
            return rule, text
    return None, None


_MERGED = {}


def merged_owner(text):
    """True when the owner text names rules of rule groups P2 to P5 that the translator registers (once per run:
    tools/tsql_corpus_from_probe.registered_rules and owner_merged)."""
    if not _MERGED:
        import importlib.util
        spec = importlib.util.spec_from_file_location("tsql_corpus_from_probe",
                                                      str(TOOL_DIR / "tools" / "tsql_corpus_from_probe.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _MERGED.update(tool=module, registered=module.registered_rules())
    return _MERGED["tool"].owner_merged(text, _MERGED["registered"])


def classify(cte, eng, ref, got, target, text, sql, db, type_lane=True):
    """(class, detail) of one target run against the SQL Server run."""
    if not ref["ok"]:
        if got["ok"]:
            return "silent", "SQL Server raises an error (%s); the target gives rows" % (ref["error"] or "")[:200]
        error = got["error"] or ""
        ref_class, got_class = cte.error_class("mssql", ref["error"]), cte.error_class(target, error)
        if (bool(INVALID_ORA.search(error)) if target == "oracle" else error.split(":")[0].strip() in INVALID_PG):
            return "loud_invalid_sql", "SQL Server %s; the target: %s" % ((ref["error"] or "")[:120], error[:160])
        if ref_class is not None and ref_class == got_class:
            return "equal", ""
        return "loud_error", "the errors differ: SQL Server %s, the target %s" % ((ref["error"] or "")[:120],
                                                                                   error[:160])
    ordered = eng.tsql_order_info(text)[0]
    aliases = eng.explicit_aliases(text)
    case = {"check": None}
    diff = cte.compare_target(case, False, ref, None, got, None, ordered, False, aliases, target)
    if diff is None:
        if type_lane and got["ok"]:
            columns = cte.type_lane_columns(text)
            if columns:
                problem, _ = cte.type_lane(target, sql, db, columns)
                if problem:
                    return "silent_type", problem
        return "equal", ""
    if not got["ok"]:
        error = got["error"] or ""
        invalid = bool(INVALID_ORA.search(error)) if target == "oracle" else error.split(":")[0].strip() in INVALID_PG
        return ("loud_invalid_sql" if invalid else "loud_error"), diff
    return "silent", diff


def run_target(tsql, cte, eng, text, target, schema, db, type_lane):
    """The entry of one target: refusal, or the run and its class."""
    t0 = time.perf_counter()
    result = tsql.translate(text, tsql.Context(target, "read", schema, tsql.Options()))
    entry = {"ms": round((time.perf_counter() - t0) * 1000, 1), "warnings": [n.id for n in result.warnings]}
    if not result.ok:
        entry.update(cls="refused", refusal=result.refusal.id, detail=result.refusal.message[:300])
        return entry, None
    stmts = [eng.ORACLE_TSQL_SESSION, result.sql] if target == "oracle" else [result.sql]
    got, _ = cte.go(target, stmts, None, db)
    entry.update(sql=result.sql, rows=got.get("rows") if got["ok"] else None, error=got.get("error"))
    return entry, got


def date_twin_columns(eng):
    """(table, column) names in upper case of the fixture columns that are a SQL Server datetime and an Oracle DATE
    (tests/tsql_fixture/fixture.py TABLES): the Oracle twin stores them without the fraction of a second."""
    return [c[0].upper() for t in eng._fx.TABLES for c in t["columns"] if c[1] == "datetime" and c[3] == "DATE"]


def date_twin_sql(eng):
    """T-SQL that gives these columns of SQL Server the values of the Oracle twin (the fraction of a second goes; the
    run is rolled back)."""
    return " ".join("UPDATE %s SET %s = DATEADD(ms, -DATEPART(ms, %s), %s);" % (t["name"], c[0], c[0], c[0])
                    for t in eng._fx.TABLES for c in t["columns"] if c[1] == "datetime" and c[3] == "DATE")


def judge(tsql, cte, eng, record, ref, target, schema, db, type_lane, twin_cache):
    text = record["tsql"]
    entry, got = run_target(tsql, cte, eng, text, target, schema, db, type_lane)
    if got is None:
        return entry
    cls, detail = classify(cte, eng, ref, got, target, text, entry["sql"], db, type_lane=type_lane)
    entry.update(cls=cls, detail=(detail or "")[:400])
    if cls == "silent" and record.get("twin"):
        # an order with ties: the same script with a unique order tells whether the tie is the cause
        if "ref" not in twin_cache:
            twin_cache["ref"], _ = cte.go("mssql", record["twin"], None, twin_cache["mssql_db"])
        twin, twin_got = run_target(tsql, cte, eng, record["twin"], target, schema, db, type_lane)
        if twin_got is not None:
            twin_cls, twin_detail = classify(cte, eng, twin_cache["ref"], twin_got, target, record["twin"],
                                             twin["sql"], db, type_lane=type_lane)
        else:
            twin_cls, twin_detail = "refused", twin.get("refusal")
        entry["twin"] = {"cls": twin_cls, "detail": (twin_detail or "")[:300]}
        if twin_cls in ("equal", "refused"):
            entry.update(cls="owned", owner_rule="ties", owner="undefined: the last row of an order with ties (SQL "
                         "Server takes any of the tied rows; the same script with a unique order is %s)" % twin_cls)
            return entry
        entry.update(cls=twin_cls, detail=("with a unique order: " + (twin_detail or ""))[:400])
    if entry["cls"] == "silent" and target == "oracle" and record["mssql"].get("ok") and got is not None \
            and any(column in " ".join(record.get("path") or [text]).upper() for column in date_twin_columns(eng)):
        # the cause run of fixture-date: the same script on SQL Server with the values that the Oracle twin stores
        if "date_twin" not in twin_cache:
            twin_cache["date_twin"], _ = cte.go("mssql", date_twin_sql(eng) + " " + text, None,
                                                twin_cache["mssql_db"])
        twin_ref = twin_cache["date_twin"]
        entry["date_twin"] = classify(cte, eng, twin_ref, got, target, text, entry["sql"], db, type_lane=False)[0] \
            if twin_ref["ok"] else "error"
    if entry["cls"] in ("silent", "silent_type"):
        rule, owner = owner_of(record, target, entry, entry["detail"])
        if rule:
            entry.update(cls="owned", owner_rule=rule, owner=owner)
    return entry


def loud_owner(entry, target):
    """The owner rule of a loud invalid-SQL line."""
    error = (entry.get("error") or "").upper()
    for pattern, owner in ((r"UNKNOWN \+ UNKNOWN|OPERATOR IS NOT UNIQUE",
                            "X11 (P2): string + of two texts needs the X rules of rule group P2"),
                           (r"GOT CLOB", "S01 (P2): LEN of a text value on Oracle needs the S rules of rule group P2"),
                           (r"INVALID INPUT SYNTAX FOR TYPE (DOUBLE|NUMERIC|INTEGER|SMALLINT|BIGINT)",
                            "X14 (P2): a text in arithmetic needs the X rules of rule group P2"),
                           (r"LIMIT MUST NOT BE NEGATIVE|ROWCOUNT",
                            "Q04 (P4): TOP (a negative count) raises an error on SQL Server"),
                           (r"DATE_ADD", "D02 (P3): DATEADD needs the D rules of rule group P3"),
                           (r"\bLEFT\b|\bRIGHT\b", "S06 (P2): LEFT and RIGHT need the S rules of rule group P2"),
                           (r"REPEAT|REPLICATE|SPACE", "S09 (P2): REPLICATE needs the S rules of rule group P2"),
                           (r"DATEDIFF", "D05 (P3): DATEDIFF needs the D rules of rule group P3"),
                           (r"\bYEAR\b|\bMONTH\b|\bDAY\b|DATEPART|EXTRACT",
                            "D06 (P3): DATEPART, YEAR, MONTH and DAY on Oracle need the D rules of rule group P3"),
                           (r"DATEADD|INTERVAL", "D02 (P3): DATEADD needs the D rules of rule group P3"),
                           (r"CONVERT", "X05 (P2): CONVERT(type, x) on Oracle needs the X rules of rule group P2"),
                           (r"SUBSTR|SUBSTRING", "S05 (P2): SUBSTRING needs the S rules of rule group P2"),
                           (r"LENGTH|\bLEN\b", "S01 (P2): LEN needs the S rules of rule group P2")):
        if re.search(pattern, error) and not merged_owner(owner):
            return owner
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT)
    parser.add_argument("--no-fixed-seed", action="store_true", help="run only the head seeds")
    parser.add_argument("--head-seeds", type=int, default=0, help="fresh seeds int(sha[:8], 16) + i")
    parser.add_argument("--head-count", type=int, default=GATE_HEAD_COUNT)
    parser.add_argument("--sha", help="the commit of the head seeds (default: git rev-parse HEAD)")
    parser.add_argument("--gate", action="store_true", help="seed 6 x 2,400 plus 3 head seeds x 2,000")
    parser.add_argument("--db-prefix", default="tsqlt_fuzz")
    parser.add_argument("--out", help="write every result to this JSON file")
    parser.add_argument("--write-cases", help="add the silent and invalid-SQL signatures to this cases file")
    parser.add_argument("--cases-part", default="", help="the name of the part that --write-cases adds")
    parser.add_argument("--cases-from", help="an --out file of an earlier run: --write-cases takes the signatures that "
                                             "were silent there (same seeds), with the expectation of this run")
    parser.add_argument("--env-dir")
    parser.add_argument("--keep-dbs", action="store_true")
    parser.add_argument("--reuse-dbs", action="store_true")
    parser.add_argument("--no-type-lane", action="store_true")
    parser.add_argument("--show", type=int, default=3, help="example scripts per silent signature")
    parser.add_argument("--list", action="store_true", help="print the scripts and stop")
    args = parser.parse_args(argv)
    if args.gate:
        args.seed, args.count, args.head_seeds = DEFAULT_SEED, DEFAULT_COUNT, max(args.head_seeds, GATE_HEAD_SEEDS)
        args.head_count = max(args.head_count, GATE_HEAD_COUNT)
    sha = args.sha or (head_sha() if args.head_seeds else "")
    plan = [] if args.no_fixed_seed else [(args.seed, args.count)]
    plan += [(s, args.head_count) for s in head_seeds(sha, args.head_seeds)] if args.head_seeds else []
    scripts = [(seed, s) for seed, count in plan for s in generate(seed, count)]
    if args.list:
        for seed, s in scripts:
            print(s["id"], "|", s["sig"], "|", s["tsql"])
        return 0
    if not re.match(r"^[a-z][a-z0-9_]{0,15}$", args.db_prefix):
        parser.error("--db-prefix must match [a-z][a-z0-9_]{0,15}")
    import check_tsql_engines as cte
    import tsql_engine as eng
    from tsql_translator import tsql
    from tsql_translator import tsql_schema
    if args.env_dir:
        eng.set_env_dir(args.env_dir)
    missing = eng.missing_settings()
    if missing:
        print("FAIL  engine settings missing: %s" % ", ".join(missing))
        return 2
    print("seeds: %s (sha %s)" % (", ".join("%d x %d" % p for p in plan), sha[:12] or "-"), flush=True)
    held = cte.lock(args.db_prefix)
    names = cte.Names(args.db_prefix)
    schemas = cte.Schemas(tsql_schema)
    dbs = {e: names.private("PROBE_QUERY" if e == "oracle" else "probe_query", "query") for e in eng.ENGINES}
    built = []
    started = time.time()
    results = []
    try:
        for engine, name in dbs.items():
            if args.reuse_dbs and eng.exists_db(engine, name):
                continue
            eng.create_db(engine, name, drop_first=True)
            built.append((engine, name))
            eng.load_fixture(engine, name)
            eng.load_extras(engine, name, "query")
        if args.reuse_dbs:
            built = [(e, n) for e, n in dbs.items()]
        mapping = {"probe_query": dbs["mssql"]}
        schema = {t: schemas.get({"schema": "fixture", "category": "query"}, t, mapping) for t in cte.TARGETS}
        for n, (seed, script) in enumerate(scripts):
            text = script["tsql"]
            ref, _ = cte.go("mssql", text, None, dbs["mssql"])
            record = {"id": script["id"], "seed": seed, "sig": script["sig"], "tags": script["tags"], "tsql": text,
                      "path": script["path"], "declared": script["declared"],
                      "mssql": {k: ref.get(k) for k in ("ok", "columns", "rows", "row_count", "error")}, "targets": {}}
            if script.get("twin"):
                record["twin"] = script["twin"]
            if not ref["ok"]:
                record["ref_class"] = cte.error_class("mssql", ref["error"])
                # an error of an assignment: the statements before the last SELECT raise it on their own
                prefix = text.rsplit(";", 1)[0] + ";"
                pre, _ = cte.go("mssql", prefix, None, dbs["mssql"])
                record["assign_error"] = not pre["ok"] and pre["error"] == ref["error"]
                record["ref_invalid"] = record["ref_class"] is None
            twin_cache = {"mssql_db": dbs["mssql"]}
            for target in cte.TARGETS:
                record["targets"][target] = judge(tsql, cte, eng, record, ref, target, schema[target], dbs[target],
                                                  not args.no_type_lane, twin_cache)
            results.append(record)
            if (n + 1) % 500 == 0:
                print("... %d scripts, %.0f s" % (n + 1, time.time() - started), flush=True)
    finally:
        if built and not args.keep_dbs:
            for engine, name in reversed(built):
                try:
                    eng.drop_db(engine, name)
                except Exception as e:
                    print("warning: drop of %s on %s failed: %s" % (name, engine, e))
        eng.close_all()
        held.close()
    summaries = {}
    for seed, count in plan:
        print("== seed %d (%d scripts)" % (seed, count))
        summaries[str(seed)] = summarise([r for r in results if r["seed"] == seed], args.show)
    total = summarise(results, 0, quiet=len(plan) == 1)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump({"seeds": plan, "sha": sha, "translator": "tsql-translator %s; sqlglot %s" % (
                tsql.PACKAGE_VERSION, tsql.SQLGLOT_VERSION), "seconds": round(time.time() - started), "summary": total,
                       "per_seed": summaries, "results": results}, handle, ensure_ascii=False, indent=1, default=str)
    if args.write_cases:
        earlier = None
        if args.cases_from:
            with open(args.cases_from, encoding="utf-8") as handle:
                earlier = {r["id"]: (next((c for c in ORDER if c in {e["cls"] for e in r["targets"].values()}),
                                          "equal"), r["tsql"]) for r in json.load(handle)["results"]}
        write_cases(results, args.write_cases, args.cases_part or "seeds %s at %s" % (
            ", ".join(str(s) for s, _ in plan), sha[:7] or "?"), earlier)
    print("%d scripts, %.0f s; silent %d, silent_type %d" % (len(results), time.time() - started,
                                                             total["classes"].get("silent", 0),
                                                             total["classes"].get("silent_type", 0)))
    return 1 if total["silent_scripts"] else 0


ORDER = ("silent", "silent_type", "loud_invalid_sql", "loud_error", "owned", "refused", "equal")


def summarise(results, show, quiet=False):
    counts = collections.Counter()
    per_target = collections.Counter()
    sigs = collections.defaultdict(list)
    invalid = collections.defaultdict(list)
    ref_errors = sum(1 for r in results if not r["mssql"].get("ok"))
    for record in results:
        classes = {t: e["cls"] for t, e in record["targets"].items()}
        for target, cls in classes.items():
            per_target[(target, cls)] += 1
        worst = next((c for c in ORDER if c in classes.values()), "equal")
        counts[worst] += 1
        if worst in ("silent", "silent_type"):
            sigs[record["sig"]].append(record)
        elif worst == "loud_invalid_sql":
            invalid[record["sig"]].append(record)
    owners = collections.Counter(e.get("owner_rule") for r in results for e in r["targets"].values()
                                 if e.get("cls") == "owned")
    if not quiet:
        print("scripts per class (the worst target): %s; SQL Server errors %d (judged)" % (
            dict(sorted(counts.items())), ref_errors))
        print("owned target lines by rule: %s" % "; ".join("%s: %d" % kv for kv in owners.most_common()))
        print("per target: %s" % ", ".join("%s %s %d" % (t, c, n) for (t, c), n in sorted(per_target.items())))
        print("silent signatures: %d (%d scripts)" % (len(sigs), sum(len(v) for v in sigs.values())))
        for sig, records in sorted(sigs.items(), key=lambda kv: -len(kv[1])):
            print("SILENT %3d  %s" % (len(records), sig))
            for record in records[:show]:
                for target, entry in record["targets"].items():
                    if entry["cls"] in ("silent", "silent_type"):
                        print("        %s %s %s -- %s" % (record["id"], target, record["tsql"][:400],
                                                          entry["detail"][:200]))
        print("invalid-SQL signatures: %d (%d scripts)" % (len(invalid), sum(len(v) for v in invalid.values())))
    return {"classes": dict(counts), "per_target": {"%s %s" % k: v for k, v in per_target.items()},
            "owned": dict(owners), "sql_server_errors": ref_errors,
            "silent_scripts": sum(len(v) for v in sigs.values()), "silent_signatures": sorted(sigs),
            "silent_ids": sorted(r["id"] for v in sigs.values() for r in v),
            "invalid_sql_scripts": sum(len(v) for v in invalid.values()), "invalid_sql_signatures": sorted(invalid)}


CASES_FORMAT = ("finish cases of the V01 fuzzer (tools/tsql_v01_fuzz.py): per part, one script per signature whose "
                "worst class was silent, silent_type or loud_invalid_sql in the run that the part names, with the "
                "SQL Server 2022 reference (mssql_result) and the expectation of the commit that wrote the part (a "
                "refusal id, equal rows ({})). The parts list says, per part, which "
                "seeds and commit made it and how many signatures of each class it holds and leaves out.")


def write_cases(results, path, part_name, earlier=None):
    """Add one case per new silent, silent_type or invalid-SQL signature to the cases file (the committed format).
    With ``earlier`` (the worst class per script id of an earlier run of the same seeds), the signatures that were
    silent or silent_type there are taken, with the expectation of this run (the regression cases of a fix)."""
    target = Path(path)
    doc = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {"cases": []}
    have_sigs = {c.get("sig") for c in doc["cases"] if c.get("sig")}
    have_ids = {c["id"] for c in doc["cases"]}
    taken, added, left = set(), [], collections.Counter()
    for record in results:
        classes = {t: e["cls"] for t, e in record["targets"].items()}
        worst = next((c for c in ORDER if c in classes.values()), "equal")
        if earlier is not None:
            worst, text = earlier.get(record["id"], ("equal", None))
            if worst not in ("silent", "silent_type"):
                continue
            if text != record["tsql"]:
                left["the grammar changed the script since the earlier run"] += 1
                continue
        elif worst not in ("silent", "silent_type", "loud_invalid_sql"):
            continue
        if record["sig"] in taken or record["sig"] in have_sigs:
            left["another script of a signature that has a case (%s)" % worst] += 1
            continue
        if "RAND()" in record["tsql"] or "NEWID()" in record["tsql"]:
            left["random (no stable reference)"] += 1
            continue
        taken.add(record["sig"])
        expect = {}
        for name, entry in record["targets"].items():
            if entry["cls"] == "refused":
                expect[name] = {"refuse": entry["refusal"]}
            elif entry["cls"] == "owned":
                expect[name] = {"skip": entry["owner"]}
            elif entry["cls"] in ("loud_invalid_sql", "loud_error") and loud_owner(entry, name):
                expect[name] = {"skip": loud_owner(entry, name)}
            else:
                expect[name] = {}
        case_id = "matrix_fz_%s" % record["id"]
        if case_id in have_ids:
            continue
        ms = record["mssql"]
        added.append({"category": "query", "id": case_id, "rules": ["V01"], "sig": record["sig"],
                      "why": "V01 fuzzer %s: %s (%s)" % (part_name, record["sig"], ", ".join(
                          "%s %s" % kv for kv in classes.items())),
                      "tsql": record["tsql"], "expect": expect,
                      "mssql_result": {"columns": ms["columns"], "rows": ms["rows"], "row_count": ms["row_count"],
                                       "affected": None, "error": None if ms["ok"] else ms["error"]}})
    parts = doc.get("parts") or []
    parts.append({"part": part_name, "cases": len(added), "selected_by": "silent or silent_type in the earlier run"
                  if earlier is not None else "silent, silent_type or loud_invalid_sql in this run",
                  "classes_now": dict(collections.Counter(
                      next((c for c in ORDER if c in {e["cls"] for e in r["targets"].values()}), "equal")
                      for r in results)), "left_out": dict(left)})
    doc = {"format": CASES_FORMAT, "parts": parts, "cases": doc["cases"] + added}
    target.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("write-cases: %d case(s) added to %s (part %s)" % (len(added), path, part_name))


if __name__ == "__main__":
    sys.exit(main())
