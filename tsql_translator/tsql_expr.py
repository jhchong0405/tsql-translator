"""Number, conversion, bit, NULL-function and string rules of the T-SQL translator: X and S.

Step: P9 (``EXPR_RULES``: X01-X30 and S01-S25, deepest node first, before the D and O rules of the same walk).
``LITERAL_RULES`` (P8) is empty: the literal folds of X07, X12, X15, X17, S01, S02 and S18 need the type of the
other operand or of the conversion, so they run in P9 inside their rule (the '' folds of L06 stay in
``tsql_literals``). ``PREPASS_RULES`` (P2) has one S14 edit: ``(SELECT .. FOR XML PATH(''), TYPE).value('.', ..)``
becomes ``TSQL_XML_VALUE((SELECT ..), '.', ..)``, because SQLGlot reads the ``.value`` method call by turning every
column of the subquery into a bare identifier.

What this module holds besides the rules:

* ``sql_type(node)``: the T-SQL type of an expression. It starts from the pipeline type (``tsql_base.tsql_type``)
  and corrects the places where SQLGlot's ``annotate_types`` differs from SQL Server: numeric literals (``2.0`` is
  decimal(2,1), not float; an integer literal is decimal(digits, 0) in decimal arithmetic), AVG and SUM, POWER
  (decimal(38,s)), the precision and scale of decimal ``+ - * / %``, ISNULL, CASE and COALESCE, string functions
  (a char(n) argument gives varchar(n), measured on SQL Server 2022), and the columns of a derived table, a CTE or
  VALUES (``derived_column_type``: the type of the source item; a UNION or VALUES the union of its branches; a
  recursive CTE its anchor member; SQLGlot types AVG and ROUND there as float).
* ``to_text(node, rc)``: X10, the SQL Server text of a value (decimal keeps its scale, money 2 decimals, float style
  0, datetime ``Mon dd yyyy hh:miAM``, datetime2(n) n digits, bit 1/0, uniqueidentifier upper case) for CONCAT,
  ``+``, STRING_AGG, LEN/LEFT/REPLACE of a non-text value and ``CAST(x AS varchar)``.
* ``avg_scale(arg_type)`` and ``int_sum_guard(value, total, rc)``: X03/X04 for other modules. X03/X04 leave an
  AVG or a SUM inside PIVOT to Q18 (Oracle PIVOT needs a bare aggregate); Q18 applies them per pivot cell
  (tsql_query._pivot_cell, through the registered X03 / X04 rules).
* the warning-only rule ``W01`` (FUNCS-12, U06): on Oracle a string function that reads a nullable text column or
  can return '' (Oracle shows NULL there) adds W01.

Every node that a rule makes is marked with ``meta["tsql_raw"]`` (on that node only, never on the user's nodes
inside it) and ``meta["tsql_made"]`` (the rule id): the rename pass writes it as made, the later rules of the walk
skip it, and the T rules can tell a comparison that a rule made (``UPPER(TRIM(s)) = 'TRUE'``, ``pat = ''``, marked
``"cmp"``) from a comparison of the user. A made text result carries its T-SQL type (``varchar(n)``), so that the T
rules of P11 apply the SQL Server text rules to it. X11 builds its Oracle NULL test from the NULL class of each
operand (``NULL_CLASSES``), read from these marks first: ``meta["tsql_strict"]`` True says that the T-SQL value is
NULL exactly when one of its arguments is NULL (the search goes on into the node), and ``meta["tsql_null_when"]``
adds the extra NULL condition of such a node (REPLICATE with a computed count: n < 0); a made node that can be NULL
for a non-NULL argument (TRY_CAST of text, QUOTENAME over 128 characters) has ``tsql_strict`` False and is its own
NULL test; ``meta["tsql_nonnull"]`` marks a value that is never NULL (CONCAT, CONCAT_WS). ``meta["tsql_outer_null"]``
marks a column on the NULL side of an outer join: X11 tests it also when the catalogue says NOT NULL. An X11 chain
keeps the condition that it tested in ``meta["tsql_null_cond"]``: a chain inside another chain (through RIGHT, LTRIM
..) is tested by that condition, never by a walk into its CASE; a predicate of the user inside a made node (the WHEN of
an IIF) is never a NULL value. On PostgreSQL a char(n) value that a string function, CAST AS varchar or STRING_AGG
reads is padded again (``x11_char_reader``; bpchar becomes text without its blanks there).

Interfaces with other modules: S22 under CROSS APPLY keeps the ``exp.Lateral`` node (only its ``this`` changes), so
the APPLY is written by Q07's ``lateral_sql`` hook (until it lands, SQLGlot writes ``INNER JOIN LATERAL`` without
ON on Oracle: ORA-00905). S16 leaves FORMAT of a date value (``exp.TimeToStr``, ``exp.NumberToStr`` with a date) to
the D rules, except a culture other than en-US, en-GB or invariant: R36 (the same list as D18). S23's ORDER BY form
is typed text, so T03 can add its sort key to it.

The class cases (``tools/tsql_funcs_cases.py``, funcs cases ``*``) prove the tables of this
module (NULL_CLASSES, the text plan of the target finalizer, the decimal union of ``_precedence_type``,
DECIMAL_TEXT, ISNUMERIC_MONEY) against SQL Server 2022 on Oracle XE 18c and PostgreSQL 16. The first-type table of
ISNULL and LAG (TO_FIRST) is gone: the edge pass (``tsql_edges``) converts those values through the
conversion owner.

Probe sources ported: ``results/funcs_work/tpl.py`` (templates) and ``rules.py`` (FUNCS-01..42), the X and S parts
of ``work-schemas/proto.py`` (SCHEMAS-04/05/07/11/12/13/14/15/21/22) and ``results/select_src/fixes.py``
(SELECT-23 division, money / int); the verified probe proofs of the corpus cases decide the forms where the spec
table and a proof differ in detail.

Registration interface (the same in every rule module; the full text is in ``tsql_base``):

* ``tsql.py`` imports this module once and reads only the module-level names listed below. An empty list is a
  valid module: the pipeline then skips the step for these rules. Never edit ``tsql.py`` to add a rule.
* A rule is ``tsql_base.Rule(id, fn, nodes=(exp.Div, ...), targets=("oracle", "postgres"), modes=("read",
  "write"), types=False, name="short name")``. The pipeline walks the statement deepest node first
  (``reversed(list(tree.dfs()))``) and calls ``fn(node, rc)`` for each node of a class in ``nodes`` (an empty
  ``nodes`` means: once, with the statement root). Within one step the lists of the modules run in spec order and,
  for one node, the rules run in list order, each on the node that the previous rule returned.
* ``fn(node, rc) -> exp.Expr | None``: return the replacement node (the pipeline puts it in the tree and records
  the rule id in ``Translation.rules``), or None for no change. A rule that changes ``node`` in place calls
  ``rc.applied(rule_id)`` itself.
* Types: ``rc.type_of(node)`` gives the T-SQL type (``exp.DataType``) or None; ``tsql_base.is_text``, ``is_int``,
  ``is_decimal``, ``is_float``, ``is_date``, ``is_bit``, ``precision_scale``, ``text_length`` read it. Catalogue
  facts: ``rc.column(column_node)`` -> ``tsql_schema.ColumnInfo`` (exact name, ``target_type``, precision, scale,
  length, nullable, keys, Odoo ``jsonb_kind`` / ``ttype``), ``rc.table(table_node)`` -> ``tsql_schema.TableInfo``.
  ``types=True`` on a rule: the pipeline calls it only when the statement was typed from the catalogue
  (``rc.typed``); without types the user already sees W19.
* New nodes: type them with ``tsql_base.set_type(node, "decimal(12,2)")`` (the pipeline types untyped nodes again
  after P10 from the catalogue; a set type stays). Names that a rule creates (ROWID, dual, NEXTVAL, rid_) are
  written as made; protect a copied user node from the rename pass with ``tsql_base.raw(node)``. Typed literals:
  ``tsql_literals.typed_literal("DATE", "2024-02-29", "date")``.
* Refuse: ``rc.refuse("R35", node=node)`` raises (message from ``tsql_base.REFUSALS``, placeholders as keyword
  arguments, or ``message=``). It returns without raising when the id is in the negative-control set
  ``_disabled``, so write ``rc.refuse(...); return None``.
* Warn: ``rc.warn("W23", rule="X23")`` (text from ``tsql_base.WARNINGS``; ``text=`` or keyword placeholders).
* ``_disabled``: a rule whose id is in it is not called (nothing to code). ``rc.enabled("R27")`` tells whether a
  refusal id is active.
* Session facts of the batch: ``rc.session`` (``dateformat`` "mdy", ``datefirst`` 7, ``language``,
  ``quoted_identifier``, ``rowcount``); options: ``rc.options`` (``text_rules``, ``lang``, ``company``,
  ``nchar_keep``); effective text rules: ``rc.text_rules`` (always True in Write); ``rc.target``, ``rc.mode``,
  ``rc.oracle``, ``rc.postgres``, ``rc.write``; per-rule scratch data: ``rc.data[rule_id]``.
* Generator: ``GENERATOR_ORACLE`` / ``GENERATOR_POSTGRES`` map an expression class to ``fn(generator, node) ->
  str`` (added to the TRANSFORMS of ``tsql_dialects.OracleX`` / ``PostgresX``); ``GENERATOR_METHODS`` maps
  ``(target, method)`` for ``lateral_sql``, ``set_operation``, ``merge_sql``, ``delete_sql``, ``datatype_sql`` to
  ``fn(generator, node, base) -> str`` (``base(node)`` runs the SQLGlot method). Keys must not collide between
  modules (``tsql.py`` raises at import when two modules register the same key).
* Pre-pass (optional, P2): ``PREPASS_RULES = [Rule(id, fn)]`` with ``fn(text, tokens, rc) -> [(start, end,
  new_text)]``: edits on raw character spans of one GO batch (``end`` exclusive), applied after the core rewrites of
  ``tsql.py``. ``tokens`` come from ``tsql_dialects.TsqlX().tokenize(text)`` (inclusive ``start`` / ``end``
  offsets; strings and comments are single tokens or no tokens, so an edit never lands inside them by accident).
  Use it only for a form that SQLGlot cannot parse (for example ``DELETE .. OUTPUT .. WHERE``).
"""

import collections
import dataclasses
import math
import re
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from fractions import Fraction

from sqlglot import exp
from sqlglot.dialects.tsql import TSQL
from sqlglot.tokens import TokenType

from . import tsql_binding
from . import tsql_convert
from . import tsql_dialects
from . import tsql_edges
from . import tsql_facts
from . import tsql_owner
from .tsql_base import (BIT_TYPES, DATE_TYPES, FLOAT_TYPES, INT_TYPES, REFUSAL_VARIANTS, TEXT_TYPES,
                       TIME_TYPES, UNICODE_TYPES, Rule, build_type, keep_slot, literal_text, set_type, set_type_owner,
                       settle_write, str_literal,
                       text_length, tsql_name, tsql_type, type_params)
from .tsql_base import active_context

T = exp.DataType.Type

LATIN1_LETTERS = "A-Za-zÀ-ÖØ-öø-ÿ"
REGEX_META = frozenset(".^$*+?(){}|\\[]")
INT_RANGES = {T.INT: (-2147483648, 2147483647), T.BIGINT: (-9223372036854775808, 9223372036854775807),
              T.SMALLINT: (-32768, 32767), T.TINYINT: (0, 255), T.UTINYINT: (0, 255)}
ORACLE_INT = {T.INT: "NUMBER(10)", T.BIGINT: "NUMBER(19)", T.SMALLINT: "NUMBER(5)", T.TINYINT: "NUMBER(3)",
              T.UTINYINT: "NUMBER(3)"}
POSTGRES_INT = {T.INT: "INT", T.BIGINT: "BIGINT", T.SMALLINT: "SMALLINT", T.TINYINT: "SMALLINT",
                T.UTINYINT: "SMALLINT"}
TSQL_INT = {T.INT: "int", T.BIGINT: "bigint", T.SMALLINT: "smallint", T.TINYINT: "tinyint", T.UTINYINT: "tinyint"}
INT_RANK = {T.UTINYINT: 1, T.TINYINT: 1, T.SMALLINT: 2, T.INT: 3, T.BIGINT: 4}
MONEY_TYPES = frozenset({T.MONEY, T.SMALLMONEY})
# S02: storage size of the fixed-size types
DATALENGTH_FIXED = {T.INT: 4, T.BIGINT: 8, T.SMALLINT: 2, T.TINYINT: 1, T.UTINYINT: 1, T.BIT: 1, T.BOOLEAN: 1,
                    T.MONEY: 8, T.SMALLMONEY: 4, T.DATETIME: 8, T.SMALLDATETIME: 4, T.DATE: 3, T.UUID: 16}
# S18: code page 1252 bytes 0x80-0x9F (the other bytes are Latin-1)
CP1252 = {}
for _byte in range(0x80, 0xA0):
    try:
        CP1252[ord(bytes([_byte]).decode("cp1252"))] = _byte
    except UnicodeDecodeError:
        pass
SOUNDEX_FROM = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
SOUNDEX_TO = "01230120022455012623010202"
# S15: QUOTENAME quote characters -> (left, right)
QUOTE_PAIRS = {"[": ("[", "]"), "]": ("[", "]"), "'": ("'", "'"), '"': ('"', '"'), "(": ("(", ")"), ")": ("(", ")"),
               "<": ("<", ">"), ">": ("<", ">"), "{": ("{", "}"), "}": ("{", "}"), "`": ("`", "`")}
# S16: FORMAT digit templates (18 integer digits, as the probe)
GROUPED_DIGITS = "999,999,999,999,999,990"
PLAIN_DIGITS = "9999999999999999990"
FORMAT_CULTURES = ("", "en-us", "en-gb", "invariant")
HEX_WIDTH = {T.TINYINT: 8, T.UTINYINT: 8, T.BIT: 8, T.SMALLINT: 16, T.INT: 32, T.BIGINT: 64}  # S16 FORMAT(x, 'X')
# X28: ISNUMERIC (W11)
ISNUMERIC_NUMBER = r"^[[:space:]]*[+-]?[[:space:]]*([0-9]+\.?[0-9]*|\.[0-9]+)([eEdD][+-]?[0-9]+)?[[:space:]]*$"
# the money form (SQL Server 2022): one sign, before or after one $ ('+$1', '$+1' and '-$' are 1; '+-1' and
# '+ $ - 1.5' are 0), digits and commas on both sides of one point ('1.,2' is 1); X28 also needs a character that is
# not a space ('' and blank text are 0)
ISNUMERIC_MONEY = (r"^[[:space:]]*([+-][[:space:]]*[$]?|[$][[:space:]]*[+-]?)?[[:space:]]*[0-9,]*\.?[0-9,]*"
                   r"[[:space:]]*$")
INTEGER_TEXT = r"^ *[+-]? *[0-9]* *$"
# X08: the text that TRY_CAST(.. AS decimal) reads (SQL Server 2022: spaces around and after the sign; '' / blank /
# a lone sign / tab, CR, LF / exponent / $ / , give NULL)
DECIMAL_TEXT = r"^ *[+-]? *([0-9]+\.?[0-9]*|\.[0-9]+) *$"
# X08: the texts that TRY_CAST / TRY_CONVERT read as float, real, money or smallmoney (SQL Server
# 2022, measured: funcs/try_number_*). WHITE: the Unicode white space (U+0009-U+000D, U+0020, U+0085, U+00A0,
# U+1680, U+180E, U+2000-U+200A, U+2028, U+2029, U+202F, U+205F, U+3000; not U+200B or U+FEFF). CURRENCY: the
# currency symbols of money. float: white space before the number, spaces after it, one sign, an exponent e, E, d or
# D; '' and spaces are 0. money: spaces, then one sign and one currency symbol in either order (spaces between them),
# spaces, digits and commas on both sides of one point, then white space; no digit is 0.
TRY_WHITE = [0x9, 0xA, 0xB, 0xC, 0xD, 0x20, 0x85, 0xA0, 0x1680, 0x180E] + list(range(0x2000, 0x200B)) + [
    0x2028, 0x2029, 0x202F, 0x205F, 0x3000]
TRY_CURRENCY = [0x24, 0xA2, 0xA3, 0xA4, 0xA5, 0x9F2, 0x9F3, 0xE3F, 0x17DB] + list(range(0x20A0, 0x20B2)) + [
    0xFDFC, 0xFE69, 0xFF04, 0xFFE0, 0xFFE1, 0xFFE5, 0xFFE6]
FLOAT_TRY_TEXT = r"^[W]*[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eEdD][+-]?[0-9]+)? *$"
MONEY_TRY_TEXT = r"^ *([+-] *[C]?|[C] *[+-]?)? *[0-9,]*\.?[0-9,]*[W]*$"
MONEY_TRY_RANGE = {T.MONEY: ("money", Decimal("-922337203685477.5808"), Decimal("922337203685477.5807")),
                   T.SMALLMONEY: ("smallmoney", Decimal("-214748.3648"), Decimal("214748.3647"))}
DBL_MIN = "2.2250738585072014E-308"  # SQL Server reads a float text below it as 0 (no subnormal float; real keeps them)
# SUBSTR/INSTR... that SQL Server returns NULL for exactly when an argument is NULL (X11 Oracle NULL check)
STRICT_CLASSES = (exp.Upper, exp.Lower, exp.Substring, exp.Left, exp.Right, exp.Trim, exp.Replace, exp.Cast,
                  exp.Length, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Neg, exp.Paren, exp.StrPosition,
                  exp.Repeat, exp.Reverse, exp.Abs, exp.Round, exp.Ceil, exp.Floor, exp.Translate, exp.Pow,
                  exp.Initcap)


# -- node builders ------------------------------------------------------------------------------------------------

def made(node):
    """True for a node that a rule of this walk made (the later rules leave it as it is)."""
    return node is not None and node.meta_get("tsql_made") is not None


def own(node, rule, tsql=None, strict=None, nonnull=False):
    """Mark ``node`` as made by ``rule`` (see the module text) and give it the T-SQL type ``tsql``."""
    node.meta["tsql_raw"] = True
    node.meta["tsql_made"] = rule
    if strict is not None:
        node.meta["tsql_strict"] = strict
    if nonnull:
        node.meta["tsql_nonnull"] = True
    if tsql is not None:
        set_type(node, tsql)
    return node


def fn(name, *args):
    """A target function call ``NAME(args)``, written as it is. A target conversion function
    (``tsql_owner.CONVERSION_FUNCTIONS``: TO_NUMBER, TO_CHAR, TO_DATE ..) gets the owner mark of its builder
    (``tsql_owner.mark``: the open owner scope and the site that called this), which ``final_cast_check`` reads."""
    node = exp.Anonymous(this=name, expressions=[a for a in args if a is not None])
    node.meta["tsql_raw"] = True
    if isinstance(name, str) and name.upper() in tsql_owner.CONVERSION_FUNCTIONS:
        tsql_owner.mark(node, 2)
    return node


def lit(text):
    return exp.Literal.string(text)


def num(value):
    """A number literal (int, Decimal or text); a negative value is ``-n``."""
    text = value if isinstance(value, str) else (format(value, "f") if isinstance(value, Decimal) else str(value))
    if text.startswith("-"):
        return exp.Neg(this=exp.Literal.number(text[1:]))
    return exp.Literal.number(text)


def typed_null(rc, tsql):
    """``CAST(NULL AS <target type of tsql>)``: a NULL that keeps the column type of the result."""
    return own(exp.Cast(this=exp.Null(), to=target_type(tsql, rc)), "X00", tsql)


def paren(node):
    """``node`` in parentheses when it is an operator (the generator does not add precedence parentheses)."""
    if isinstance(node, (exp.Binary, exp.Not, exp.Neg)) and not isinstance(node, exp.Paren):
        return exp.Paren(this=node)
    return node


def is_null(node):
    return exp.Is(this=node, expression=exp.Null())


def not_null(node):
    return exp.Not(this=is_null(node))


def any_of(conditions):
    return conditions[0] if len(conditions) == 1 else exp.or_(*conditions)


def case(whens, default=None, subject=None):
    """``CASE [subject] WHEN c THEN v .. [ELSE d] END``."""
    node = exp.Case(ifs=[exp.If(this=c, true=v) for c, v in whens])
    if subject is not None:
        node.set("this", subject)
    if default is not None:
        node.set("default", default)
    return node


def compare(cls, left, right):
    """A comparison that a rule made (the T rules leave it as it is: ``tsql_shim``, the mark that they read)."""
    node = cls(this=left, expression=right)
    node.meta["tsql_raw"] = True
    node.meta["tsql_made"] = "cmp"
    node.meta["tsql_shim"] = True
    return node


def dpipe(parts):
    node = parts[0]
    for part in parts[1:]:
        node = exp.DPipe(this=node, expression=part, safe=True)
    return node


def regex_match(subject, pattern, rc, flags=None):
    """Oracle ``REGEXP_LIKE(s, p[, flags])``; PostgreSQL ``s ~ p`` (``~*`` with the flag i)."""
    if rc.oracle:
        return fn("REGEXP_LIKE", subject, lit(pattern), lit(flags) if flags else None)
    cls = exp.RegexpILike if flags and "i" in flags else exp.RegexpLike
    node = cls(this=subject, expression=lit(pattern))
    node.meta["tsql_raw"] = True
    node.meta["tsql_made"] = "cmp"
    return node


def wrap_in_place(child, build):
    """Replace ``child`` in its parent by ``build(child)``, a new node that holds the child itself."""
    holder = exp.Null()
    child.replace(holder)
    new = build(child)
    holder.replace(new)
    for key in ("tsql_slot", "tsql_assign_pending"):
        mark = child.meta_get(key)
        if mark is not None and new is not child and new.meta_get(key) is None:
            new.meta[key] = mark
    return new


def target_type(tsql, rc):
    """``exp.DataType`` of the target for a T-SQL type text or DataType (the casts that the rules write)."""
    dtype = build_type(tsql) if isinstance(tsql, str) else tsql
    kind = dtype.this
    params = [p for p in type_params(dtype)]
    if kind in INT_TYPES:
        text = ORACLE_INT[kind] if rc.oracle else POSTGRES_INT[kind]
    elif kind in (T.DECIMAL,):
        p, s = (params + [18, 0])[:2] if params else (18, 0)
        text = "NUMBER(%d, %d)" % (p, s) if rc.oracle else "NUMERIC(%d, %d)" % (p, s)
    elif kind in MONEY_TYPES:
        text = ("NUMBER(19, 4)" if kind == T.MONEY else "NUMBER(10, 4)") if rc.oracle else \
            ("NUMERIC(19, 4)" if kind == T.MONEY else "NUMERIC(10, 4)")
    elif kind in FLOAT_TYPES:
        if rc.oracle:
            return exp.DataType.build("BINARY_DOUBLE", udt=True)
        text = "DOUBLE PRECISION"
    elif kind in BIT_TYPES:
        text = "NUMBER(1)" if rc.oracle else "BOOLEAN"
    elif kind in TEXT_TYPES:
        length = params[0] if params else 30
        unicode = kind in UNICODE_TYPES
        if length == "max" or kind == T.TEXT:
            text = ("NCLOB" if unicode else "CLOB") if rc.oracle else "TEXT"
        elif kind in (T.CHAR, T.NCHAR):
            if rc.oracle:
                text = "CHAR(%d CHAR)" % min(length, 2000)
            else:
                text = "CHAR(%d)" % length
        elif rc.oracle:
            text = "VARCHAR2(%d CHAR)" % min(length, 4000)
        else:
            text = "VARCHAR(%d)" % length
    else:
        return dtype.copy()
    return exp.DataType.build(text, dialect="oracle" if rc.oracle else "postgres")


def cast_to(node, tsql, rc):
    """``CAST(node AS <target type of tsql>)``, with the owner mark of its builder (``tsql_owner.mark``: the open
    owner scope and the site that called this)."""
    return tsql_owner.mark(exp.Cast(this=node, to=target_type(tsql, rc)), 2)


# -- T-SQL types --------------------------------------------------------------------------------------------------

def _num_text(node):
    """Text of a number literal expression (``-`` sign included), or None."""
    if isinstance(node, exp.Paren):
        return _num_text(node.this)
    if isinstance(node, exp.Neg):
        inner = _num_text(node.this)
        return None if inner is None or inner.startswith("-") else "-" + inner
    if isinstance(node, exp.Literal) and not node.is_string:
        return node.name
    return None


def number_value(node):
    """Decimal value of a number literal (also ``-n`` and ``(n)``), or None."""
    text = _num_text(node)
    if text is None:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def int_value(node):
    value = number_value(node)
    return int(value) if value is not None and value == value.to_integral_value() else None


_SHARED_TYPES = {}


def _shared_type(text):
    """The one ``exp.DataType`` of a T-SQL type text for the results of ``sql_type``: a reader of a type never
    changes it (``sql_type`` also gives the ``to`` of a CAST and the type of a column), so the types of literals and
    of arithmetic results are not copied at each of the many typing calls of a long expression."""
    built = _SHARED_TYPES.get(text)
    if built is None:
        built = build_type(text)
        if len(_SHARED_TYPES) < 4096:
            _SHARED_TYPES[text] = built
    return built


INT_MIN_DIGITS = "2147483648"


def _literal_type(node):
    """T-SQL type of a literal: ``7`` int, ``2.0`` decimal(2,1), ``1.5e0`` float, ``'ab'`` varchar(2), ``$2.5`` money
    (B08 marks a money literal ``tsql_money``: ``'1.25' * $1.1`` is money 1.3750, LEFT(s, $2.5) rounds the count).
    ``-2147483648`` is an int, as SQL Server types the negative literal; the
    unary minus of ``2147483648`` is typed so in ``sql_type``."""
    if not node.is_string and node.name == "-" + INT_MIN_DIGITS:
        return _shared_type("int")
    if node.is_string:
        size = max(len(node.name), 1)
        return _shared_type(("nvarchar(%d)" if node.meta_get("tsql_national") else "varchar(%d)") % size)
    if node.meta_get("tsql_money"):
        return _shared_type("money")
    if node.meta_get("tsql_v01_real"):
        return _shared_type("real")
    text = node.name.lstrip("+-")
    if re.search(r"[eE]", text):
        return _shared_type("float")
    if "." in text:
        whole, frac = text.split(".", 1)
        p = max(len(whole.lstrip("0")) + len(frac), len(frac), 1)
        return _shared_type("decimal(%d,%d)" % (min(p, 38), min(len(frac), 38)))
    if re.fullmatch(r"\d+", text):
        if int(text) <= 2147483647:
            return _shared_type("int")
        return _shared_type("decimal(%d,0)" % min(len(text.lstrip("0")) or 1, 38))
    return None


def kind(dtype):
    """Family of a T-SQL type: text, int, decimal, money, float, bit, date, time, uuid, other; None if unknown."""
    if dtype is None:
        return None
    k = dtype.this
    if k in TEXT_TYPES:
        return "text"
    if k in INT_TYPES:
        return "int"
    if k == T.DECIMAL:
        return "decimal"
    if k in MONEY_TYPES:
        return "money"
    if k in FLOAT_TYPES:
        return "float"
    if k in BIT_TYPES:
        return "bit"
    if k in DATE_TYPES:
        return "date"
    if k in TIME_TYPES:
        return "time"
    if k == T.UUID:
        return "uuid"
    if k in (T.UNKNOWN, T.NULL):
        return None
    return "other"


def kind_of(node):
    """``kind`` of an expression; "null" for the NULL literal, "text" for any string literal."""
    if isinstance(node, exp.Null):
        return "null"
    if str_literal(node):
        return "text"
    return kind(sql_type(node))


NUMERIC_KINDS = ("int", "decimal", "money", "float")


def num_ps(node, dtype=None):
    """T-SQL (precision, scale) of an exact numeric operand of decimal arithmetic: an integer literal is
    decimal(digits, 0), an int column decimal(10,0), money decimal(19,4); None when it is not exact numeric.
    ``dtype``: the ``sql_type`` of ``node`` when the caller has it (each node is typed once)."""
    value_text = _num_text(node)
    if value_text is not None:
        digits = value_text.lstrip("+-")
        if digits.isdigit() and int(digits) <= 2147483647:
            return max(len(digits.lstrip("0")), 1), 0
    return ps_of(sql_type(node) if dtype is None else dtype)


def ps_of(dtype):
    if dtype is None:
        return None
    k = dtype.this
    if k == T.INT:
        return 10, 0
    if k == T.BIGINT:
        return 19, 0
    if k == T.SMALLINT:
        return 5, 0
    if k in (T.TINYINT, T.UTINYINT):
        return 3, 0
    if k in BIT_TYPES:
        return 1, 0
    if k == T.MONEY:
        return 19, 4
    if k == T.SMALLMONEY:
        return 10, 4
    if k == T.DECIMAL:
        params = [p for p in type_params(dtype) if isinstance(p, int)]
        if len(params) >= 2:
            return params[0], params[1]
        if len(params) == 1:
            return params[0], 0
        return 18, 0
    return None


def decimal_result(op, a, b):
    """T-SQL precision and scale of ``a op b`` for decimal operands (Precision, scale, and length; the 38-digit
    reduction keeps the integral part and at least 6 decimals for * and /). + and - keep the integral digits of the
    operands without the carry digit: the scale becomes 38 - max(p1 - s1, p2 - s2)."""
    p1, s1 = a
    p2, s2 = b
    if op in ("add", "sub"):
        s = max(s1, s2)
        p = s + max(p1 - s1, p2 - s2) + 1
        if p > 38:
            return 38, max(min(s, 38 - max(p1 - s1, p2 - s2)), 0)
    elif op == "mul":
        p, s = p1 + p2 + 1, s1 + s2
    elif op == "div":
        s = max(6, s1 + p2 + 1)
        p = p1 - s1 + s2 + s
    else:
        s = max(s1, s2)
        p = min(p1 - s1, p2 - s2) + s
    if p > 38:
        integral = p - s
        if integral < 32:
            s = min(s, 38 - integral)
        elif s > 6:
            s = 6
        p = 38
    return max(p, 1), max(s, 0)


OPS = {exp.Add: "add", exp.Sub: "sub", exp.Mul: "mul", exp.Div: "div", exp.Mod: "mod"}


def decimal_capped(op, a, b):
    """True when SQL Server caps the precision of the decimal result of ``a op b`` at 38 (``decimal_result``: the
    precision before the 38-digit reduction is above 38), so that a value of the operands can pass the result type
    and raise Msg 8115."""
    p1, s1 = a
    p2, s2 = b
    if op in ("add", "sub"):
        return max(s1, s2) + max(p1 - s1, p2 - s2) + 1 > 38
    if op == "mul":
        return p1 + p2 + 1 > 38
    if op == "div":
        return p1 - s1 + s2 + max(6, s1 + p2 + 1) > 38
    return False


def _arith_type(node):
    """T-SQL type of ``a op b``; each operand is typed once."""
    a, b = node.this, node.expression
    ta, tb = sql_type(a), sql_type(b)
    ka, kb = _kind_from(a, ta), _kind_from(b, tb)
    if "null" in (ka, kb):
        return tb if ka == "null" else ta
    if ka is None or kb is None:
        return tsql_type(node)
    if isinstance(node, exp.Add) and ka == "text" and kb == "text":
        return _concat_type([a, b], [ta, tb])
    if ka == "text" and kb in NUMERIC_KINDS:
        return tb
    if kb == "text" and ka in NUMERIC_KINDS:
        return ta
    if "date" in (ka, kb):
        return ta if ka == "date" else tb
    if ka not in NUMERIC_KINDS + ("bit",) or kb not in NUMERIC_KINDS + ("bit",):
        return tsql_type(node)
    if "float" in (ka, kb):
        floats = [t for k, t in ((ka, ta), (kb, tb)) if k == "float"]
        return _shared_type("real" if all(_real_type(t) for t in floats) else "float")
    if "decimal" in (ka, kb):
        p, s = decimal_result(OPS[type(node)], num_ps(a, ta), num_ps(b, tb))
        return _shared_type("decimal(%d,%d)" % (p, s))
    if "money" in (ka, kb):
        return _shared_type("money")
    best = max((ta, tb), key=lambda t: INT_RANK.get(t.this, 3))
    return _shared_type(TSQL_INT.get(best.this, "int"))


def _real_type(dtype):
    """True for the T-SQL type real (float(1..24))."""
    if dtype is None or dtype.this != T.FLOAT:
        return False
    bits = [p for p in type_params(dtype) if isinstance(p, int)]
    return bool(bits) and bits[0] <= 24


def _concat_type(parts, types=None):
    total, unicode, maximum = 0, False, False
    for part, dtype in zip(parts, types if types is not None else [sql_type(p) for p in parts]):
        if dtype is None:
            continue
        if dtype.this in UNICODE_TYPES:
            unicode = True
        length = text_length(dtype)
        if length == "max" or dtype.this == T.TEXT:
            maximum = True
        elif isinstance(length, int):
            total += length
        else:
            total += 30
    limit = 4000 if unicode else 8000
    if maximum or total > limit:
        return build_type("nvarchar(max)" if unicode else "varchar(max)")
    return build_type(("nvarchar(%d)" if unicode else "varchar(%d)") % max(total, 1))


PRECEDENCE = ("date", "time", "float", "decimal", "money", "int", "bit", "uuid", "text")
CONCRETE_RANK = {**INT_RANK, T.SMALLMONEY: 1, T.MONEY: 2, T.DATE: 1, T.SMALLDATETIME: 2, T.DATETIME: 3, T.DATETIME2: 4,
                 T.TIMESTAMP: 4, T.TIMESTAMPTZ: 5}
FRACTION_NAMES = {T.DATETIME2: "datetime2", T.TIMESTAMPTZ: "datetimeoffset", T.TIME: "time"}


def _kind_from(node, dtype, written=False):
    """``kind_of`` of ``node`` whose ``sql_type`` is ``dtype``; with ``written`` the ``written_kind`` (a text literal
    that V01 or a rule typed has the kind of its type). The value of a variable has the kind of its declared type in
    every context, also when its target form is a text literal (a time value on Oracle): SQL Server converts the text
    side of ``order_no > @t`` to time (Msg 241 for a text that is no time)."""
    if isinstance(node, exp.Null):
        return "null"
    if str_literal(node):
        typed = node.meta_get("tsql_v01_value") or (written and node.meta_get("tsql_type"))
        return (kind(dtype) or "text") if typed else "text"
    return kind(dtype)


def _fraction_digits(dtype):
    params = [p for p in type_params(dtype) if isinstance(p, int)]
    return params[0] if params else 7


def _precedence_type(nodes, written=False, vtypes=None):
    """T-SQL type of CASE / IIF / COALESCE results and of the rows of a UNION or VALUES column: the highest data type
    precedence; None when one is unknown. Inside a family the higher concrete type wins. A decimal result is the union
    of the exact numeric branches (SQL Server, measured
    on 2022: CASE WHEN
    .. THEN int ELSE 0.5 END is decimal(11,1)): scale max(s), integral digits max(p - s), an int column (10,0), an
    integer literal (digits,0), money (19,4), bit (1,0); over 38 digits the scale gives way (min(s, 38 - integral)). A
    text result has the longest length (max when one is max), nvarchar when one branch is Unicode; it is char(n)
    (nchar(n)) when every branch is char or nchar (SQL Server: CASE of char(5) and char(10) is char(10), and the
    shorter value is padded to it; a literal or a varchar branch makes it varchar). ``written``: the
    kinds of written values (``written_kind``; the conversion point, with ``vtypes`` the types of its values). Each node
    is typed once. The integer literal rule holds in every context, VALUES included."""
    best_rank, values = len(PRECEDENCE), []
    for node in nodes:
        if node is None or (null_constant(node) and _bare_null_value(node)):
            continue
        dtype = vtypes[id(node)] if vtypes is not None and id(node) in vtypes else sql_type(node)
        k = _kind_from(node, dtype, written)
        if k is None or k not in PRECEDENCE:
            return None
        values.append((node, k, dtype))
        best_rank = min(best_rank, PRECEDENCE.index(k))
    if not values:
        return None
    family = PRECEDENCE[best_rank]
    members = [(node, dtype) for node, k, dtype in values if k == family]
    best = members[0][1]
    if family == "decimal":
        parts = [num_ps(node, dtype) for node, k, dtype in values if k in ("decimal", "int", "money", "bit")]
        if all(parts):
            scale = max(s for _, s in parts)
            integral = max(p - s for p, s in parts)
            scale = min(scale, max(38 - integral, 0))
            return build_type("decimal(%d,%d)" % (max(min(integral + scale, 38), 1), scale))
        return best
    if family == "text":
        sizes = [max(len(literal_text(node)), 1) if str_literal(node) else text_length(dtype) for node, dtype in members]
        unicode = any(isinstance(node, exp.National) or node.meta_get("tsql_national")
                      or (dtype is not None and dtype.this in UNICODE_TYPES) for node, dtype in members)
        if sizes and all(sizes):
            if "max" in sizes:
                return build_type("nvarchar(max)" if unicode else "varchar(max)")
            fixed = all(not str_literal(node) and dtype is not None and dtype.this in (T.CHAR, T.NCHAR)
                        for node, dtype in members)
            return build_type(("%schar(%d)" if fixed else "%svarchar(%d)") % ("n" if unicode else "", max(sizes)))
        return best
    for _, dtype in members[1:]:
        if dtype is not None and CONCRETE_RANK.get(dtype.this, 0) > CONCRETE_RANK.get(best.this, 0):
            best = dtype
    if best is not None and best.this in FRACTION_NAMES:
        digits = max(_fraction_digits(dtype) for _, dtype in members if dtype is not None and dtype.this == best.this)
        if best.this != T.TIME and any(dtype is not None and dtype.this == T.DATETIME for _, dtype in members):
            digits = max(digits, 3)
        if digits != _fraction_digits(best):
            return build_type("%s(%d)" % (FRACTION_NAMES[best.this], digits))
    return best


def values_type(cells, written=False, vtypes=None):
    """The T-SQL type of a column of a VALUES list from its rows ``cells``: the one owner of the VALUES type:
``_precedence_type``, with the integer literal rule of every
    context. M02 (``tsql_dml._union_ps``), the conversion point (``_group_union``), a
    derived VALUES column (``_source_output_type``, ``tsql_query._values_output``), the VALUES unions of X29 and of
    the edge pass (``_values_types``) and the sequence check of a VALUES column (``sequence_union_problem``) ask it."""
    return _precedence_type(cells, written, vtypes)


NARROW_INTS = (T.TINYINT, T.UTINYINT, T.SMALLINT)


FUNCTION_RESULTS = {
    "ROUND": ("int", "money", "same", "float"), "SIGN": ("int", "money", "same", "float"),
    "ABS": ("int", "money", "same", "float"), "CEILING": ("int", "money", "scale0", "float"),
    "FLOOR": ("int", "money", "scale0", "float"), "DEGREES": ("int", "money", "38,18", "float"),
    "RADIANS": ("int", "money", "38,18", "float"), "POWER": ("int", "money", "38,s", "float"),
}
FUNCTION_NODES = ((exp.Round, "ROUND"), (exp.Sign, "SIGN"), (exp.Abs, "ABS"), (exp.Ceil, "CEILING"),
                  (exp.Floor, "FLOOR"), (exp.Degrees, "DEGREES"), (exp.Radians, "RADIANS"), (exp.Pow, "POWER"))


def function_result_type(name, dtype):
    """The T-SQL result type of the number function ``name`` (FUNCTION_RESULTS) of an argument of type ``dtype``, as
    SQL Server 2022 returns it: tinyint, smallint and int give int, bigint bigint; money
    and smallmoney give money; float, real and bit give float; decimal(p,s) keeps it (ROUND, SIGN, ABS), gives
    decimal(p,0) (CEILING, FLOOR), decimal(38,18) (DEGREES, RADIANS) or decimal(38,s) (POWER). The cast, the range
    guard and the type mark of a rewrite of these functions read it. None for another argument type."""
    k = kind(dtype)
    integer, money, decimal, floating = FUNCTION_RESULTS[name]
    if k == "int":
        return build_type("bigint" if dtype.this == T.BIGINT else integer)
    if k == "money":
        return build_type(money)
    if k in ("float", "bit"):
        return build_type(floating)
    if k == "decimal":
        p, sc = ps_of(dtype)
        return build_type({"same": "decimal(%d,%d)" % (p, sc), "scale0": "decimal(%d,0)" % p, "38,18": "decimal(38,18)",
                           "38,s": "decimal(38,%d)" % sc}[decimal])
    return None


def function_name(node):
    for cls, name in FUNCTION_NODES:
        if isinstance(node, cls):
            return name
    return None


def _power_type(node):
    """POWER(x, y) has the type of x, a decimal(p,s) x gives decimal(38,s) (measured on SQL Server 2022: POWER(d, 2)
    of decimal(12,3) is decimal(38,3), of int int, of money money); a tinyint or smallint x gives int; SQUARE(x) is
    float."""
    if is_square(node):
        return build_type("float")
    return function_result_type("POWER", sql_type(node.this)) or tsql_type(node)


def sql_type(node, rc=None, reader="sql"):
    """The T-SQL type of ``node`` (``exp.DataType``) or None
    the same answer: a call ``sql_type(node)`` (reader "sql"), ``RuleContext.type_of`` (reader "rule": this module
    registers this function with ``tsql_base.set_type_owner`` at import) and the name ``tsql_type`` of ``tsql_query``
    and ``tsql_dml`` (``tsql_base.owner_type``). ``rc`` is the RuleContext of the translation, or None when the
    reader has none (then ``tsql_base.active_context``); ``reader`` does not change the answer. The pipeline type
    (``tsql_base.tsql_type``: SQLGlot's annotate type, or a type that a rule set) is where it starts; the corrections
    below are the T-SQL rules. NEXT VALUE FOR has the declared type of its sequence when the catalogue holds it
    (``sequence_type``), else no type.

    Cost: a node whose type needs the types of its operands (``TYPE_MEMO_CLASSES``) is
    typed once per translation (``rc.data[TYPE_MEMO]``, after P7 typed the statement). The entry holds the node and
    its operands (the objects, so that no new node takes the id of a replaced one): a rule that puts another operand
    in its place makes the next reader type the node again; the second typing pass after P10 empties the memo
    (``tsql.type_tree``).

    A ``tsql_type`` mark is the answer only when an owner wrote it
    (``tsql_owner.type_owned``, while the provenance is instrumented: ``tsql_owner.instrumented``); an unowned mark is
    recorded for ``final_cast_check`` (R25 internal) and the node is typed as an unmarked node."""
    if node is None:
        return None
    if node.meta_get("tsql_type"):
        if not tsql_owner.active() or tsql_owner.type_owned(node):
            return tsql_type(node)
        tsql_owner.unowned(rc if rc is not None else active_context(), "type mark",
                           tsql_owner.type_provenance(node))
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal) and not node.this.is_string \
            and node.this.name == INT_MIN_DIGITS:
        return _shared_type("int")
    if isinstance(node, exp.Neg):
        dtype = sql_type(node.this)
        return _shared_type("smallint") if dtype is not None and dtype.this in (T.TINYINT, T.UTINYINT) else dtype
    if isinstance(node, exp.Paren):
        return sql_type(node.this)
    if isinstance(node, exp.Literal):
        return _literal_type(node)
    if isinstance(node, exp.National):
        return build_type("nvarchar(%d)" % max(len(node.name), 1))
    if isinstance(node, exp.Null):
        return None
    if isinstance(node, (exp.Cast, exp.TryCast)):
        return node.to
    if isinstance(node, exp.Convert):
        return node.this if isinstance(node.this, exp.DataType) else None
    if isinstance(node, exp.Column):
        derived = derived_column_type(node)
        return derived if derived is not None else tsql_type(node)
    if isinstance(node, exp.NextValueFor):
        return sequence_type(node, rc)
    if not isinstance(node, TYPE_MEMO_CLASSES):
        return _plain_type(node)
    memo = _type_memo(rc)
    if memo is None:
        return _operand_type(node)
    operands = tuple(node.iter_expressions())
    ids = tuple(map(id, operands))
    entry = memo.get(id(node))
    if entry is not None and entry[0] is node and entry[2] == ids:
        return entry[1]
    dtype = _operand_type(node)
    memo[id(node)] = (node, dtype, ids, operands)
    return dtype


TYPE_MEMO = "tsql_type_memo"


def _type_memo(rc):
    """The per-translation memo of ``sql_type`` ({id(node): (node, type, operand ids, operands)}), or None before P7
    typed the statement (``rc.typed``) and outside a translation."""
    if rc is None:
        rc = active_context()
    if rc is None or not rc.typed:
        return None
    memo = rc.data.get(TYPE_MEMO)
    if memo is None:
        memo = rc.data[TYPE_MEMO] = {}
    return memo


def sequence_type(node, rc=None):
    """The declared T-SQL type of the sequence of ``NEXT VALUE FOR`` (``node``) when the catalogue holds it
    (``schema.sequences``: {"schema.name" in lower case: T-SQL type text}, the schema dbo when the name has none),
    else None: SQL Server gives the value the type of its sequence (tinyint .. bigint, decimal(p,0)), and a guess
    changes the precision of a union or of an arithmetic result."""
    rc = rc if rc is not None else active_context()
    sequences = getattr(rc.schema, "sequences", None) if rc is not None and rc.schema is not None else None
    seq = node.this
    if not sequences or not isinstance(seq, exp.Column) or not seq.name:
        return None
    text = sequences.get("%s.%s" % ((seq.table or "dbo").lower(), seq.name.lower()))
    return build_type(text) if isinstance(text, str) else None


INT_PREDICATES = frozenset({"ISNUMERIC", "ISDATE"})
OFFSET_FUNCTIONS = frozenset({"TODATETIMEOFFSET", "SWITCHOFFSET"})
OFFSET_DIGITS = {T.DATETIME: 3, T.SMALLDATETIME: 0, T.DATE: 0}


def _offset_type(node):
    """TODATETIMEOFFSET(x, offset) and SWITCHOFFSET(x, offset): datetimeoffset with the fraction digits of x (3 for a
    datetime, 0 for a smalldatetime or a date, n for a datetime2(n) or datetimeoffset(n), 7 else), as SQL Server
    types them."""
    dtype = sql_type(node.expressions[0]) if node.expressions else None
    if dtype is None:
        digits = 7
    elif dtype.this in OFFSET_DIGITS:
        digits = OFFSET_DIGITS[dtype.this]
    elif dtype.this in (T.DATETIME2, T.TIMESTAMP, T.TIMESTAMPTZ):
        digits = min(_fraction_digits(dtype), 7)
    else:
        digits = 7
    return build_type("datetimeoffset(%d)" % digits)


ZONE_SOURCES = frozenset({T.DATETIME, T.SMALLDATETIME, T.DATETIME2, T.TIMESTAMP, T.TIMESTAMPTZ})


def _zone_type(node):
    """``x AT TIME ZONE 'zone'``: datetimeoffset with the fraction digits of x (3 for a datetime, 0 for a
    smalldatetime, n for a datetime2(n) or a datetimeoffset(n)), as SQL Server 2022 types it. None for another x: a
    date, a time and a text raise Msg 8116 there, and x of unknown type stays unknown."""
    dtype = sql_type(node.this)
    if dtype is None or dtype.this not in ZONE_SOURCES:
        return None
    digits = OFFSET_DIGITS.get(dtype.this)
    return build_type("datetimeoffset(%d)" % (min(_fraction_digits(dtype), 7) if digits is None else digits))


def _plain_type(node):
    """``sql_type`` of a node whose type needs no walk of its operands. YEAR, MONTH and DAY are int, as DATEPART
(``exp.Extract``) is; ISNUMERIC and ISDATE are int, and
    TODATETIMEOFFSET and SWITCHOFFSET datetimeoffset (``_offset_type``), and ``x AT TIME ZONE 'zone'`` too
    (``_zone_type``): the edge pass refuses an edge of a child of unknown type in a typed statement since the merge
    stage, and ``ISNUMERIC(x) = 1`` and ``order_date AT TIME ZONE 'UTC' < SYSDATETIMEOFFSET()`` are
    common idioms."""
    if isinstance(node, exp.Count):
        return build_type("bigint" if node.args.get("big_int") else "int")
    if isinstance(node, (exp.Length, exp.StrPosition, exp.Year, exp.Month, exp.Day)):
        return build_type("int")
    if isinstance(node, exp.Anonymous) and (node.name or "").upper() in INT_PREDICATES:
        return build_type("int")
    if isinstance(node, exp.Anonymous) and (node.name or "").upper() in OFFSET_FUNCTIONS and not node.meta_get(
            "tsql_made"):
        return _offset_type(node)
    if isinstance(node, exp.AtTimeZone) and not made(node):
        return _zone_type(node)
    if isinstance(node, exp.Anonymous) and (node.name or "").upper() == "TRUNC" and node.expressions:
        return sql_type(node.expressions[0])  # a TRUNC that another rule wrote (V01: TRUNC(AVG(int))) keeps the type
    dtype = tsql_type(node)
    return dtype if dtype is not None else _function_type(node)


FIXED_FUNCTION_TYPES = {"DATENAME": "nvarchar(30)", "QUOTENAME": "nvarchar(258)", "NCHAR": "nchar(1)",
                        "TSQLX_FORMAT": "nvarchar(4000)", "DB_NAME": "nvarchar(128)", "USER_NAME": "nvarchar(128)",
                        "HOST_NAME": "nvarchar(128)",
                        "SMALLDATETIMEFROMPARTS": "smalldatetime", "LOG10": "float"}
PARTS_PRECISION = {"TIMEFROMPARTS": ("time", 4), "DATETIME2FROMPARTS": ("datetime2", 7)}
LENGTH_FUNCTIONS = frozenset({"DATALENGTH", "PATINDEX"})


def _function_type(node):
    """The T-SQL type of a function of the user that the annotate pass leaves untyped, as SQL Server 2022 types it (measured
with
    ``sys.dm_exec_describe_first_result_set``): a clock (GETDATE datetime, SYSDATETIME datetime2(7) ..); DATEADD and
    DATETRUNC the type of the date argument (a text datetime or datetime2(7), a number datetime for DATEADD), so
    that ``DATEADD(day, -30, GETDATE())`` and ``GETDATE() - 1`` are datetime; STR varchar(length) (10 without a
    length, 8000 for a length that is no literal); FORMAT nvarchar(4000); DATENAME nvarchar(30); QUOTENAME
    nvarchar(258); NCHAR nchar(1); DATALENGTH and PATINDEX int (bigint of a max text); NEWID uniqueidentifier;
    ``x COLLATE c`` the type of x; GROUPING tinyint and GROUPING_ID int;
    PARSE and TRY_PARSE their type; the FROMPARTS functions their type and precision; DB_NAME, USER_NAME and
    HOST_NAME nvarchar(128). None for a node that a rule made and for any other node."""
    if made(node):
        return None
    from . import tsql_dates
    name = tsql_name(node)
    if isinstance(node, (exp.CurrentTimestamp, exp.CurrentTimestampLTZ)) or name in tsql_dates.CLOCKS:
        found, digits = tsql_dates.kind_of(node, None)
        return build_type(tsql_dates.type_text(found, digits)) if found is not None else None
    if isinstance(node, (exp.DateAdd, exp.TimestampTrunc)):
        inner = sql_type(node.this)
        if inner is None:
            return None
        if inner.this in DATE_TYPES or inner.this in TIME_TYPES:
            return inner
        if kind(inner) == "text":
            return build_type("datetime" if isinstance(node, exp.DateAdd) else "datetime2(7)")
        if isinstance(node, exp.DateAdd) and kind(inner) in NUMERIC_KINDS:
            return build_type("datetime")
        return None
    if isinstance(node, exp.NumberToStr):
        return build_type("nvarchar(4000)")
    if isinstance(node, exp.Collate):
        return sql_type(node.this)
    if isinstance(node, exp.Grouping):
        return build_type("tinyint")
    if isinstance(node, exp.GroupingId):
        return build_type("int")
    if isinstance(node, exp.Uuid):
        return build_type("uniqueidentifier")
    if isinstance(node, exp.TimestampFromParts):
        return build_type("datetime")
    if name in FIXED_FUNCTION_TYPES:
        return build_type(FIXED_FUNCTION_TYPES[name])
    args = list(node.expressions) if isinstance(node, exp.Anonymous) else []
    if name in LENGTH_FUNCTIONS and args:
        dtype = sql_type(args[-1])
        if dtype is None:
            return None
        return build_type("bigint" if dtype.this == T.TEXT or text_length(dtype) == "max" else "int")
    if name == "STR" and args:
        if len(args) < 2:
            return build_type("varchar(10)")
        length = number_value(args[1])
        if length is not None and length == length.to_integral_value() and 1 <= length <= 8000:
            return build_type("varchar(%d)" % int(length))
        return build_type("varchar(8000)")
    if name in ("PARSE", "TRY_PARSE") and len(args) >= 2 and isinstance(args[1], exp.DataType):
        return args[1]
    if name in PARTS_PRECISION:
        family, slot = PARTS_PRECISION[name]
        digits = number_value(args[slot]) if len(args) > slot else None
        if digits is None or digits != digits.to_integral_value() or not 0 <= digits <= 7:
            return None
        return build_type("%s(%d)" % (family, int(digits)))
    return None


def _operand_type(node):
    """``sql_type`` of a node of ``TYPE_MEMO_CLASSES``: from the types of its operands."""
    if isinstance(node, exp.Subquery):
        if isinstance(node.this, exp.Subquery) and not node.alias:
            return sql_type(node.this)  # ((SELECT ..)): the parentheses around a scalar subquery (B11 writes them)
        if isinstance(node.this, exp.Select) and len(node.this.expressions) == 1 \
                and not _star(node.this.expressions[0]):
            item = node.this.expressions[0]  # a scalar subquery has the type of its one item
            return sql_type(item.this if isinstance(item, exp.Alias) else item)
        return tsql_type(node)
    if isinstance(node, tuple(OPS)):
        return _arith_type(node)
    if isinstance(node, exp.Avg):
        dtype = sql_type(_agg_arg(node))
        if dtype is None:
            return None
        if _real_type(dtype):
            return build_type("float")
        scale = avg_scale(dtype)
        if kind(dtype) == "decimal":
            return build_type("decimal(38,%d)" % scale)
        if kind(dtype) == "int":
            return build_type("bigint" if dtype.this == T.BIGINT else "int")
        return dtype
    if isinstance(node, exp.Pow):
        return _power_type(node)
    if isinstance(node, exp.Sum):
        dtype = sql_type(_agg_arg(node))
        if _real_type(dtype):
            return build_type("float")
        if kind(dtype) == "decimal":
            return build_type("decimal(38,%d)" % ps_of(dtype)[1])
        if kind(dtype) == "int":
            return build_type("bigint" if dtype.this == T.BIGINT else "int")
        return dtype
    if isinstance(node, (exp.Min, exp.Max)):
        return sql_type(_agg_arg(node))
    if isinstance(node, (exp.Round, exp.Abs, exp.Ceil, exp.Floor, exp.Sign, exp.Degrees, exp.Radians)):
        dtype = sql_type(node.this)
        return function_result_type(function_name(node), dtype) or dtype
    if isinstance(node, (exp.Window, exp.Nullif)):
        return sql_type(node.this)  # NULLIF(a, b) has the type of a
    if isinstance(node, exp.Coalesce):
        if node.args.get("is_null") and not _bare_null(node.this):
            return sql_type(node.this)  # ISNULL(NULL, b) has the type of b
        return _precedence_type([node.this] + list(node.expressions))
    if isinstance(node, exp.Case):
        return _precedence_type([i.args.get("true") for i in node.args.get("ifs") or ()] + [node.args.get("default")])
    if isinstance(node, exp.If):
        return _precedence_type([node.args.get("true"), node.args.get("false")])
    if isinstance(node, TEXT_RESULT_CLASSES):
        return _text_function_type(node)
    return tsql_type(node)


def _bare_null(node):
    """True for the NULL literal (also in parentheses), not a typed NULL: ISNULL(NULL, b) has the type of b, and
    ISNULL(CAST(NULL AS date), b) and ISNULL(@d, b) of a date variable NULL (V01 writes the typed NULL) are dates."""
    while isinstance(node, exp.Paren):
        node = node.this
    return isinstance(node, exp.Null) and not node.meta_get("tsql_type")


set_type_owner(sql_type)


DERIVED_NONE = "none"  # meta["tsql_derived_type"] of a column that reads no derived source


def derived_column_type(column):
    """The T-SQL type of a column that reads a derived table, a CTE or VALUES (it has no
    catalogue key): the type of the matching item of its source as SQL Server types it. SQLGlot's
    annotate_types gives such a column the type of its own rules (AVG and ROUND are float there), and the X rules read
    this type. None for any other column (a base table column keeps the catalogue type). The answer is kept in
    ``meta["tsql_derived_type"]`` (``x10_derived_types`` resolves every column while the tree is whole; a copy that a
    rule makes keeps the mark). Group GC: a set-operation source is typed by its owner
    ``set_operation_types`` (``_derived_output_type``).

    Group GR: the source is the binding of the column, so a cell column of a lateral VALUES and the value and ordinal
    columns of STRING_SPLIT are typed too
   . A copy of the column keeps the binding, so a detached copy is typed when its binding is known."""
    known = column.meta_get("tsql_derived_type")
    if known is not None:
        return None if isinstance(known, str) else known
    if column.meta_get("tsql_col") is not None or column.meta_get("tsql_expr_typing") or not column.name:
        return None
    source = _column_source(column)
    dtype = None
    if source is not None:
        column.meta["tsql_expr_typing"] = True  # a CTE that reads itself (the recursive member)
        try:
            dtype = _derived_output_type(source, column.name.lower())
        finally:
            column.meta.pop("tsql_expr_typing", None)
    if column.parent is not None or source is not None:
        column.meta["tsql_derived_type"] = dtype if dtype is not None else DERIVED_NONE
    return dtype


def _derived_output_type(source, name):
    """The T-SQL type of the output column ``name`` of a derived source (``_column_source``): a set operation that is
    not the body of a recursive CTE gets the root type of that column from ``set_operation_types`` (the column that
    its leftmost SELECT names); every other source, and a set operation with a ``*`` or leaves of different widths,
    gets ``_source_output_type``. A STRING_SPLIT source gets the types
    of its outputs (``split_output_type``)."""
    kind_name, node, columns, recursive = source
    if kind_name == "function":
        return split_output_type(node, columns, name)
    if kind_name != "query" or recursive or not isinstance(_setop_operand(node), exp.SetOperation):
        return _source_output_type(source, name)
    first = _setop_operand(node)
    while isinstance(first, exp.SetOperation):
        first = _setop_operand(first.this)
    index = _item_index(first, columns, name) if isinstance(first, exp.Select) else None
    if index is None:
        return _source_output_type(source, name)
    typed = set_operation_types(node, written=True, columns=(index,), inner=False)
    if typed.rows is None:
        return _source_output_type(source, name)
    return typed.types[index]


SPLIT_TYPES = "tsql_split_types"


def split_output_type(call, columns, name):
    """The T-SQL type of the output ``name`` of ``STRING_SPLIT(string, separator [,
    enable_ordinal])`` (``call``; ``columns`` the column list of its alias, else ``value`` and ``ordinal``), as SQL
    Server types it: ``value`` is nvarchar when the string or the separator is nvarchar or nchar, else varchar, of
    the length of the string (max for a max string); ``ordinal`` is bigint. None for another output and for a string
    that is not text, or text of no declared length (its type is unknown, and its conversion is refused)."""
    names = list(columns) if columns else list(tsql_binding.function_outputs(call))
    if name not in names or not call.expressions:
        return None
    index = names.index(name)
    if index == 1:
        return build_type("bigint")
    if index != 0:
        return None
    string = call.expressions[0]
    dtype = sql_type(string)
    length = text_length(dtype) if kind(dtype) == "text" else None
    if length is None:
        return None
    unicode = any(unicode_text(arg) for arg in call.expressions[:2])
    if unicode and isinstance(length, int) and length > 4000:
        length = "max"
    return build_type("%s(%s)" % ("nvarchar" if unicode else "varchar", length))


BASE_SOURCE = ("base",)


def _source_tuple(binding):
    """(kind, node, alias column names, cte recursive) of a relation binding (kind "query" for a derived table, a
    CTE or an APPLY query, "values" for VALUES, "function" for STRING_SPLIT)."""
    kind_name = "query" if binding.kind == "derived" else binding.kind
    return kind_name, binding.source, list(binding.columns), binding.recursive


def _column_source(column):
    """(kind, node, alias column names, cte recursive) of the derived source that ``column`` reads, from its binding
    (``tsql_binding.binding_of``: the innermost query that holds it outwards, a correlated reference to an outer
    query, a MERGE USING source, the FROM sources of an UPDATE; an output that the ``*`` of the first branch of a
    derived source shows is the output of the relation behind that ``*``); None for a catalogue column and an
    unknown name."""
    rc = active_context()
    binding = tsql_binding.binding_of(column, rc)
    for _ in range(tsql_binding.STAR_DEPTH):
        origin = binding.origin if binding is not None else None
        if origin is None or origin.kind not in tsql_binding.RELATION_KINDS:
            return None
        if origin.kind != "derived" or origin.index is not None:
            return _source_tuple(origin)
        binding = tsql_binding.through_star(origin, rc)
    return None


def _select_source(select, table, name):
    """The derived source of ``select`` that a column ``table.name`` (or ``name``) reads among its own relations (the
    resolver, ``tsql_binding.lookup``), BASE_SOURCE when a catalogue table holds it or it is unknown, None when no
    relation of this SELECT has it (the search goes outwards)."""
    found = tsql_binding.lookup(select, table, name, active_context())
    if found is tsql_binding.MISSING:
        return None
    if found is None or found.origin.kind not in tsql_binding.RELATION_KINDS:
        return BASE_SOURCE
    return _source_tuple(found.origin)


def _branches(query, recursive):
    """The SELECT branches of a query (a UNION: every branch, left first; a recursive CTE: its anchor), or None when
    a branch is not a SELECT. The walk keeps its own stack, so a chain of 1,000 branches needs
    no recursion."""
    if isinstance(query, exp.Subquery):
        query = query.this
    if recursive:
        while isinstance(query, exp.SetOperation):
            query = query.this
            if isinstance(query, exp.Subquery):
                query = query.this
        return [query] if isinstance(query, exp.Select) else None
    out = []
    stack = [query]
    while stack:
        node = stack.pop()
        if isinstance(node, exp.Subquery):
            node = node.this
        if isinstance(node, exp.SetOperation):
            stack.append(node.expression)
            stack.append(node.this)
        elif isinstance(node, exp.Select):
            out.append(node)
        else:
            return None
    return out


SET_OPERATORS = {exp.Union: "UNION", exp.Intersect: "INTERSECT", exp.Except: "EXCEPT"}


@dataclasses.dataclass(eq=False)
class SetOpEdge:
    """One node of a set-operation tree and the edges to its two operands.
    ``node`` is the ``exp.SetOperation``; ``operator`` "UNION", "UNION ALL", "INTERSECT" or "EXCEPT" (with " ALL"
    when the node keeps duplicates); ``children`` its two operands in order (left, right), each without the
    parentheses that have no alias: an ``exp.SetOperation`` (it has its own record) or a leaf query (a SELECT, a
    VALUES); ``parent`` the index of the record of the parent node in the list of ``setop_edges``, None for the root;
    ``types`` the type slot: one T-SQL type per output column of the node, None until ``set_operation_types`` (group
    GC) fills it."""
    node: exp.Expr
    operator: str
    children: tuple
    parent: int = None
    types: list = None


def _setop_operand(node):
    while isinstance(node, (exp.Subquery, exp.Paren)) and not node.alias and node.this is not None:
        node = node.this
    return node


SETOP_MODIFIERS = ("order", "limit", "offset")


def _setop_group(operand):
    """One operand of a set operation as SQL Server evaluates it: the operand without its unaliased parentheses (a
    leaf query), or for a set operation the group (node, left group, right group) of its chain. The chain is the
    left spine of set operations without parentheses and without ORDER BY, TOP or OFFSET below its top (the chain of
    Q12, ``tsql_query._flatten_set_chain``, here without recursion); INTERSECT goes before UNION and EXCEPT, the
    others from left to right."""
    top = _setop_operand(operand)
    if not isinstance(top, exp.SetOperation):
        return top
    ops, node = [], top
    while True:
        ops.append((node, node.expression))
        left = node.this
        if not isinstance(left, exp.SetOperation) or any(left.args.get(k) is not None for k in SETOP_MODIFIERS):
            break
        node = left
    ops.reverse()
    terms, pending, current = [], [], left
    for node, right in ops:
        if isinstance(node, exp.Intersect):
            current = (node, current, right)
        else:
            terms.append(current)
            pending.append(node)
            current = right
    terms.append(current)
    group = terms[0]
    for node, right in zip(pending, terms[1:]):
        group = (node, group, right)
    return group


def setop_edges(query):
    """The records (``SetOpEdge``) of the set-operation tree of ``query`` as SQL Server evaluates it, parent before
    child, the left operand before the right one: [] when ``query`` (without its parentheses) is not a set operation.
    Parentheses first, then INTERSECT before UNION and EXCEPT, then from left to right. Each record is the node of the
    tree that holds its operator, and ``children`` are its
    operands in SQL Server's order, which can differ from the node's own ``this`` and ``expression``. The walk keeps
    its own stack, so a chain of 1,000 branches needs no recursion."""
    root = _setop_group(query)
    if not isinstance(root, tuple):
        return []
    edges = []
    stack = [(root, None)]
    while stack:
        (node, left, right), parent = stack.pop()
        sides = [side if isinstance(side, tuple) else _setop_group(side) for side in (left, right)]
        children = tuple(side[0] if isinstance(side, tuple) else side for side in sides)
        name = SET_OPERATORS.get(type(node), type(node).__name__.upper())
        edges.append(SetOpEdge(node, name if node.args.get("distinct") else name + " ALL", children, parent))
        index = len(edges) - 1
        for side in reversed(sides):
            if isinstance(side, tuple):
                stack.append((side, index))
    return edges


def setop_leaves(edges, query=None):
    """[(leaf query, index of the record that holds it)] of the records of ``setop_edges``, from left to right; for a
    query that is no set operation (no records) [(``query`` without its parentheses, None)]."""
    if not edges:
        return [(_setop_operand(query), None)] if query is not None else []
    index_of = {id(edge.node): i for i, edge in enumerate(edges)}
    leaves, stack = [], [0]
    while stack:
        item = stack.pop()
        if isinstance(item, tuple):
            leaves.append(item)
            continue
        for child in reversed(edges[item].children):
            found = index_of.get(id(child))
            stack.append(found if found is not None else (child, item))
    return leaves


SetOpTypes = collections.namedtuple("SetOpTypes", "edges leaves rows vtypes types lossy")


def _setop_skip(value, skip):
    return skip is not None and skip(value)


def set_operation_types(query, written=False, prepare=None, skip=None, columns=None, inner=True):
    """Group GC: the one owner of the types of a set operation and of its edges
   . Returns ``SetOpTypes(edges, leaves, rows, vtypes, types, lossy)``:

    * ``edges``: ``setop_edges(query)`` with the type slot of each record filled, one T-SQL type per output column
      (None when unknown). The root record has the union type of all its leaves: the union rules are associative,
      and a literal keeps its own digits there (the type that X29 and the conversion point always used). A record
      below the root has the union type of its own two operands (``_precedence_type``; an operand that is a set
      operation takes part with its type), as SQL Server types each set operation, in each column where a leaf
      value converts with a loss to the root type (``_merges_values``): only there can an edge below the root
      differ, because the union types only grow toward the root; its other columns stay None. ``inner`` False
      leaves every record below the root untyped.
    * ``leaves``: ``setop_leaves``; ``rows``: the select-list values of each leaf (None when a leaf is no SELECT, has
      a ``*``, or the leaves differ in width); ``vtypes``: {id(value): ``sql_type``}, after ``prepare(value)`` (the
      conversion point first types the clock functions, NEWID and NEXT VALUE FOR of a written value).
    * ``types``: the root type of each column; for a query that is no set operation the type of its one value.
    * ``lossy``: the indexes of the columns typed below the root (a leaf value there converts with a loss).

    ``written``: the kinds of written values (``_precedence_type``); ``skip(value)``: a value that takes no part in
    the union (at the conversion point NULL, DEFAULT and an untyped variable); ``columns``: the column indexes to
    type (the others stay None). The records are typed from the last to the first (each child before its parent),
    with no recursion."""
    edges = setop_edges(query)
    leaves = setop_leaves(edges, query)
    rows = []
    for leaf, _ in leaves:
        if not isinstance(leaf, exp.Select) or any(_star(i) for i in leaf.expressions):
            rows = None
            break
        rows.append([i.unalias() for i in leaf.expressions])
    if rows is not None and (not rows or any(len(row) != len(rows[0]) for row in rows)):
        rows = None
    if rows is None:
        return SetOpTypes(edges, leaves, None, {}, None, ())
    width = len(rows[0])
    wanted = range(width) if columns is None else [i for i in columns if 0 <= i < width]
    vtypes = {}
    for row in rows:
        for i in wanted:
            if prepare is not None:
                prepare(row[i])
            vtypes[id(row[i])] = sql_type(row[i])
    types = [None] * width
    for i in wanted:
        values = [row[i] for row in rows if not _setop_skip(row[i], skip)]
        if values:
            types[i] = vtypes[id(values[0])] if len(rows) == 1 else _precedence_type(values, written, vtypes)
    lossy = ()
    if edges:
        for edge in edges:
            edge.types = [None] * width
        edges[0].types = list(types)
        if inner and len(edges) > 1:
            lossy = tuple(i for i in wanted if types[i] is not None and any(
                not _setop_skip(row[i], skip) and _merges_values(
                    vtypes[id(row[i])], _kind_from(row[i], vtypes[id(row[i])], written), types[i]) for row in rows))
            if lossy:
                _type_inner_edges(edges, leaves, rows, vtypes, lossy, written, skip)
    return SetOpTypes(edges, leaves, rows, vtypes, types, lossy)


def _type_inner_edges(edges, leaves, rows, vtypes, wanted, written, skip):
    """The type slots of the records below the root (``set_operation_types``): each record over its two operands, a
    set-operation operand by a stand-in column of its type; an operand that is NULL in every row takes no part."""
    leaf_rows = {id(leaf): row for (leaf, _), row in zip(leaves, rows)}
    index_of = {id(edge.node): j for j, edge in enumerate(edges)}
    stand = [exp.column("u_") for _ in edges]
    empty = [set() for _ in edges]
    for j in range(len(edges) - 1, 0, -1):
        edge = edges[j]
        for i in wanted:
            pairs, unknown = [], False
            for child in edge.children:
                k = index_of.get(id(child))
                if k is not None:
                    if i in empty[k]:
                        continue
                    if edges[k].types[i] is None:
                        unknown = True
                        break
                    pairs.append((stand[k], edges[k].types[i]))
                    continue
                value = leaf_rows[id(child)][i]
                if not _setop_skip(value, skip) and not null_constant(value):
                    pairs.append((value, vtypes[id(value)]))
            if unknown:
                continue
            if not pairs:
                empty[j].add(i)
                continue
            edge.types[i] = _precedence_type([m for m, _ in pairs], written, {id(m): t for m, t in pairs})


def _float_digits(dtype):
    """The decimal digits that a float type keeps: 7 for real (float(1) to float(24)), else 15."""
    params = [p for p in type_params(dtype) if isinstance(p, int)]
    return 7 if params and params[0] <= 24 else 15


def _merges_values(vtype, vkind, union):
    """True when SQL Server's conversion of values of the type ``vtype`` (of the kind ``vkind``; a text
    literal is text) to the type ``union`` can give two different values one value, so that a set operation keeps
    them apart at ``vtype`` and merges them at ``union``: a text into another family ('1' and '01' are 1), a
    decimal, money or integer into a decimal of a smaller scale (the 38-digit limit: 1.11 and 1.12 of decimal(38,2)
    are 1 in decimal(38,0)), a decimal or float into money with more than 4 decimals, an exact number of more digits
    than a float (15) or a real (7) keeps, a time into datetime, smalldatetime or fewer fraction digits, a date or
    time value into fewer fraction digits."""
    if vtype is None or union is None or vtype is union or (
            vtype.this == union.this and type_params(vtype) == type_params(union)):
        return False
    uk = kind(union)
    if vkind == "text":
        return uk != "text"
    if uk == "decimal" and vkind in ("decimal", "money", "int", "bit"):
        pv, pu = ps_of(vtype), ps_of(union)
        return pv is not None and pu is not None and pv[1] > pu[1]
    if uk == "money" and vkind in ("decimal", "float"):
        pv = ps_of(vtype) if vkind == "decimal" else None
        return pv is None or pv[1] > 4
    if uk == "float" and vkind in ("decimal", "money", "int", "bit"):
        pv = ps_of(vtype)
        return pv is None or pv[0] > _float_digits(union)
    if vkind == "time" and uk == "date":
        return union.this not in (T.DATETIME2, T.TIMESTAMPTZ) or _fraction_digits(vtype) > _fraction_digits(union)
    if vkind == uk and uk in ("date", "time"):
        return union.this in FINE_TYPES and vtype.this == union.this and \
            _fraction_digits(vtype) > _fraction_digits(union)
    return False


def _setop_problem(typed, written=False, skip=None):
    """(column index, record, type before, type after) of the first edge where SQL
    Server's conversion at each set operation and the translation's one conversion of every leaf to the root type
    (X29, the conversion point) can give other rows or values; None when every edge agrees. Two cases:

    * a set operation inside another one that compares its rows (UNION, INTERSECT, EXCEPT) at a type whose
      conversion to the root type merges values. A
      UNION under another UNION, INTERSECT or EXCEPT is exempt: that operation compares the same rows again at its
      own type, so the inner merge changes nothing (a flat chain of UNION);
    * a value that two edges on its way to the root convert with a loss (1.45 of decimal(38,2) is 1.5 in decimal(38,1)
      and then 2 in decimal(38,0); one conversion gives 1), also under UNION ALL alone.

    Only the columns of ``typed.lossy`` can have such an edge (no leaf value of the others converts with a loss). A
    column of unknown type is not decided here (the path of the flat union stays). Until a measured set-operation
    matrix certifies SQL Server's behaviour for such a tree, the caller refuses it."""
    edges, rows = typed.edges, typed.rows
    if len(edges) < 2 or rows is None or typed.types is None or not typed.lossy:
        return None
    index_of = {id(edge.node): j for j, edge in enumerate(edges)}
    leaf_rows = {id(leaf): row for (leaf, _), row in zip(typed.leaves, rows)}
    merged_above = [False] * len(edges)
    for j in range(1, len(edges)):
        parent = edges[j].parent
        merged_above[j] = merged_above[parent] or not edges[parent].operator.endswith(" ALL")
    for i in typed.lossy:
        root_type = typed.types[i]
        steps = [0] * len(edges)
        for j in range(len(edges) - 1, -1, -1):
            edge = edges[j]
            here = root_type if j == 0 else edge.types[i]
            if here is None:
                continue
            best = 0
            for child in edge.children:
                k = index_of.get(id(child))
                if k is not None:
                    before, before_kind, count = edges[k].types[i], kind(edges[k].types[i]), steps[k]
                else:
                    value = leaf_rows[id(child)][i]
                    if _setop_skip(value, skip) or null_constant(value):
                        continue
                    before = typed.vtypes.get(id(value))
                    before_kind, count = _kind_from(value, before, written), 0
                if before is None:
                    continue
                if _merges_values(before, before_kind, here):
                    count += 1
                    if count >= 2:
                        return i, edge, before, here
                best = max(best, count)
            steps[j] = best
            if j and not edge.operator.endswith(" ALL") and not (edge.operator == "UNION" and merged_above[j]) \
                    and _merges_values(here, kind(here), root_type):
                return i, edge, here, root_type
    return None


SETOP_DETAIL = ("column %d of a set operation inside another one has the type %s, and the outer set operation "
                "converts it to %s: SQL Server converts the rows at each set operation before it merges, compares or "
                "rounds them, the translation converts each row once to the type of the whole query (CAST the "
                "branches to one type)")
SEQUENCE_SETOP_DETAIL = ("NEXT VALUE FOR %s in a set operation: SQL Server raises Msg 11721 (NEXT VALUE FOR is not "
                         "allowed in a statement with UNION, INTERSECT or EXCEPT)")
SEQUENCE_DERIVED_DETAIL = ("NEXT VALUE FOR %s in the VALUES rows of a derived table: SQL Server raises Msg 11719 "
                           "(NEXT VALUE FOR is not allowed in a derived table)")
SEQUENCE_UNION_DETAIL = ("the type of NEXT VALUE FOR %s is the declared type of the sequence, which the catalogue "
                         "does not hold, and the union type of the rows of column %s depends on it: SQL Server "
                         "converts the other rows to that type (write CAST(NEXT VALUE FOR %s AS <its type>))")


def _sequence_in(rows):
    """The first NEXT VALUE FOR in the values ``rows``, or None."""
    for row in rows:
        for value in row:
            found = value if isinstance(value, exp.NextValueFor) else value.find(exp.NextValueFor)
            if found is not None:
                return found
    return None


def _sequence_name(node):
    return node.this.sql(dialect="tsql") if node.this is not None else "?"


def check_set_operation(typed, rc, written=False, skip=None):
    """Q1 and Q2 for one set-operation tree (``set_operation_types``), in reads and writes: R25 for NEXT
    VALUE FOR in a leaf (SQL Server raises Msg 11721; its type is not known either) and for an edge of
    ``_setop_problem``."""
    if not typed.edges or typed.rows is None:
        return
    found = _sequence_in(typed.rows)
    if found is not None:
        rc.refuse("R25", node=found, detail=SEQUENCE_SETOP_DETAIL % _sequence_name(found))
        return
    problem = _setop_problem(typed, written, skip)
    if problem is not None:
        index, edge, before, after = problem
        rc.refuse("R25", node=edge.node, detail=SETOP_DETAIL % (index + 1, before.sql(dialect="tsql"),
                                                                after.sql(dialect="tsql")))


SEQUENCE_TYPES = ("tinyint", "smallint", "int", "bigint", "decimal(38,0)")


def _assumed_sequence(value):
    """(NEXT VALUE FOR node, bare) of a written value whose type depends on a sequence value of an assumed type
    (``_write_function_type``: the catalogue does not hold the declared type): bare when the value is that NEXT VALUE
    FOR itself; a NEXT VALUE FOR under a CAST or CONVERT of the value does not count. None for any other value."""
    for node in value.walk():
        if not isinstance(node, exp.NextValueFor) or not node.meta_get("tsql_seq_assumed"):
            continue
        holder = node.parent
        while holder is not None and holder is not value.parent and not isinstance(holder, CASTS):
            holder = holder.parent
        if holder is None or holder is value.parent:
            return node, _bare(value) is node
    return None


def sequence_union_problem(values, vtypes, written=True):
    """The NEXT VALUE FOR of ``values`` (the rows of one column of a multi-row VALUES
    list: the only union where SQL Server allows it) when the union type of the rows depends on the declared type of
    its sequence; None otherwise. The union is typed with each possible sequence type (``SEQUENCE_TYPES``): when the
    types differ and another row is a text or converts with a loss to one of them, SQL Server's result depends on the
    type. An
    expression of a sequence value that is not an integer depends on it too."""
    found, sequence = None, {}
    for value in values:
        hit = _assumed_sequence(value)
        if hit is None:
            continue
        node, bare = hit
        if found is None:
            found = node
        sequence[id(value)] = node
        if not bare and kind(vtypes.get(id(value))) != "int":
            return node
    if found is None:
        return None
    others = [v for v in values if id(v) not in sequence and not null_constant(v)]
    if not others:
        return None
    unions = []
    for name in SEQUENCE_TYPES:
        candidate = build_type(name)
        local = {id(v): candidate if id(v) in sequence else vtypes.get(id(v)) for v in values}
        unions.append(values_type(values, written, local))
    if any(u is None for u in unions):
        return found
    if all(_same_type(u, unions[0]) for u in unions):
        return None
    for value in others:
        vtype = vtypes.get(id(value))
        vkind = _kind_from(value, vtype, written)
        if vkind == "text" or any(union_lossy(vtype, u) or _merges_values(vtype, vkind, u) for u in unions):
            return found
    return None


def _star(item):
    return isinstance(item, exp.Star) or (isinstance(item, exp.Column) and isinstance(item.this, exp.Star))


def _item_index(select, columns, name):
    """Index of the item named ``name`` in ``select`` (by the alias column list when there is one), or None."""
    if columns:
        if any(_star(i) for i in select.expressions):
            return None
        return columns.index(name) if name in columns else None
    for index, item in enumerate(select.expressions):
        if not _star(item) and (item.alias_or_name or "").lower() == name:
            return index
    return None


def _source_output_type(source, name):
    kind_name, node, columns, recursive = source
    if kind_name == "values":
        if name not in columns:
            return None
        index = columns.index(name)
        cells = [row.expressions[index] for row in node.expressions
                 if isinstance(row, exp.Tuple) and len(row.expressions) > index]
        return values_type(cells, written=True) if cells else None
    branches = _branches(node, recursive)
    if not branches:
        return None
    first = branches[0]
    index = _item_index(first, columns, name)
    if index is None:
        if columns:
            return None
        star = next((i for i in first.expressions if _star(i)), None)
        if star is None:
            return None
        inner = _select_source(first, (star.table or "").lower() if isinstance(star, exp.Column) else "", name)
        return _source_output_type(inner, name) if inner is not None and inner is not BASE_SOURCE else None
    values = []
    for branch in branches:
        if len(branch.expressions) <= index:
            return None
        item = branch.expressions[index]
        values.append(item.this if isinstance(item, exp.Alias) else item)
    if len(values) == 1:
        return sql_type(values[0])
    return _precedence_type(values, written=True)


# string functions whose T-SQL result type follows their text argument
TEXT_RESULT_CLASSES = (exp.Left, exp.Right, exp.Substring, exp.Upper, exp.Lower, exp.Initcap, exp.Trim, exp.Replace,
                       exp.Reverse, exp.Translate, exp.Repeat, exp.Stuff, exp.Concat)
TYPE_MEMO_CLASSES = tuple(OPS) + (exp.Subquery, exp.Avg, exp.Pow, exp.Sum, exp.Min, exp.Max, exp.Abs, exp.Round,
                                  exp.Window, exp.Nullif, exp.Ceil, exp.Floor, exp.Coalesce, exp.Case,
                                  exp.If, exp.Sign, exp.Degrees, exp.Radians) + TEXT_RESULT_CLASSES


def _text_function_type(node):
    """T-SQL type of a string function that no rule changed (LEFT, UPPER ..): the type of its text argument (LEFT and
    RIGHT with a literal length: that length); CONCAT the sum of its parts."""
    if isinstance(node, exp.Concat):
        return _concat_type(list(node.expressions[1:] if isinstance(node, exp.ConcatWs) else node.expressions))
    arg = unwrap_text_cast(node.this)
    dtype = sql_type(arg)
    if kind(dtype) != "text" and not str_literal(arg):
        return tsql_type(node) if kind(tsql_type(node)) == "text" else build_type("varchar(8000)")
    unicode = isinstance(arg, exp.National) or bool(arg.meta_get("tsql_national")) or (
        dtype is not None and dtype.this in UNICODE_TYPES)
    if isinstance(node, (exp.Left, exp.Right)) and int_value(node.expression) is not None:
        size = max(int_value(node.expression), 1)
        return build_type(("nvarchar(%d)" if unicode else "varchar(%d)") % min(size, 4000 if unicode else 8000))
    if dtype is None:
        size = max(len(literal_text(arg) or ""), 1)
        return build_type(("nvarchar(%d)" if unicode else "varchar(%d)") % size)
    if dtype.this in (T.CHAR, T.NCHAR):  # SQL Server 2022: RTRIM, SUBSTRING, UPPER .. of char(n) are varchar(n)
        length = text_length(dtype)
        return build_type(("nvarchar(%s)" if dtype.this == T.NCHAR else "varchar(%s)") % length)
    return dtype


def _agg_arg(node):
    arg = node.this
    if isinstance(arg, exp.Distinct) and arg.expressions:
        return arg.expressions[0]
    return arg


def text_size(node):
    """Declared length of a text expression (int), "max", or None."""
    if str_literal(node):
        return max(len(literal_text(node)), 1)
    return text_length(sql_type(node))


def unicode_text(node):
    if isinstance(node, exp.National) or node.meta_get("tsql_national"):
        return True
    dtype = sql_type(node)
    return dtype is not None and dtype.this in UNICODE_TYPES


def bit_value(node):
    """True for a bit / boolean value (a column or a converted value), not for a predicate."""
    if isinstance(node, (exp.Predicate, exp.Connector, exp.Not, exp.Is)):
        return False
    return kind_of(node) == "bit"


def bit_boolean(node, rc):
    """True for a bit value that is a boolean on the target. On PostgreSQL a bit column is boolean, but the value of a
    bit variable is an INT: the core marks it ``tsql_v01_value`` and writes it as a number, ``CAST(.. AS INT)`` or a
    CASE of 1 and 0 (``_pg_integer_form``). ISNULL / COALESCE and NULLIF of such a value have its type: NULLIF the
    type of its first value, COALESCE the type of its first value that is no NULL of the user's text."""
    if not bit_value(node):
        return False
    if rc.postgres:
        inner = node
        while isinstance(inner, (exp.Paren, exp.Coalesce, exp.Nullif)):
            if isinstance(inner, exp.Coalesce):
                values = [inner.this] + list(inner.expressions)
                inner = next((v for v in values if not (isinstance(v, exp.Null) and not v.meta_get(
                    "tsql_v01_value"))), inner.this)
            else:
                inner = inner.this
        if _pg_integer_form(inner):
            return False
    return True


def _pg_integer_form(node):
    """True for a bit value written as an integer on PostgreSQL: a variable value of the core, a number, a CAST to a
    type that is not boolean (a T-SQL CAST to bit is a boolean there), a CASE whose results are numbers, NULL or
    such values, a scalar subquery of such a value (the core reads a variable that a query assigns through one), or
    arithmetic (the ~ & | ^ forms of the core for a bit value: ~@b is 1 - b, an integer)."""
    while isinstance(node, exp.Paren):
        node = node.this
    if node.meta_get("tsql_v01_value") or number_value(node) is not None:
        return True
    if isinstance(node, exp.Subquery) and isinstance(node.this, exp.Select) and len(node.this.expressions) == 1:
        return _pg_integer_form(node.this.expressions[0].unalias())
    if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Neg, exp.BitwiseAnd, exp.BitwiseOr,
                         exp.BitwiseXor, exp.BitwiseNot)):
        return True
    if isinstance(node, exp.Cast):
        return node.to is not None and node.to.this not in (T.BOOLEAN, T.BIT)
    if isinstance(node, exp.Case):
        results = [i.args.get("true") for i in node.args.get("ifs") or ()] + [node.args.get("default")]
        return all(r is None or isinstance(r, exp.Null) or _pg_integer_form(r) for r in results)
    if isinstance(node, exp.Column) and node.meta_get("tsql_col") is None:
        items = _pg_derived_items(node)
        values = [i for i in items or () if not isinstance(i, exp.Null)]
        return bool(values) and all(_pg_integer_form(i) for i in values)
    return False


def _pg_derived_items(column):
    """The items of the derived source of ``column`` that give its value, through the binding
    resolver (``_column_source``), or None when the source is unknown or not a query or VALUES."""
    if column.meta_get("tsql_pg_items"):
        return None
    source = _column_source(column)
    if source is None:
        return None
    kind_name, node, columns, recursive = source
    name = column.name.lower()
    column.meta["tsql_pg_items"] = True
    try:
        if kind_name == "values":
            if not columns or name not in columns or not isinstance(node, exp.Values):
                return None
            index = columns.index(name)
            rows = [row.expressions if isinstance(row, exp.Tuple) else [row] for row in node.expressions]
            return [row[index].unalias() for row in rows if index < len(row)]
        if kind_name != "query":
            return None
        branches = _branches(node, recursive)
        if not branches:
            return None
        items = []
        for select in branches:
            index = _item_index(select, columns, name)
            if index is None:
                return None
            items.append(select.expressions[index].unalias())
        return items
    finally:
        column.meta.pop("tsql_pg_items", None)


def column_info(node, rc):
    return rc.column(node) if isinstance(node, exp.Column) else None


def is_clob(node, rc):
    info = column_info(node, rc)
    return info is not None and (info.target_type or "").upper() in ("CLOB", "NCLOB")


def has_letters(text):
    return any(c.upper() != c.lower() for c in text)


def re_escape(text):
    return "".join("\\" + c if c in REGEX_META else c for c in text)


def w01(rc, rule):
    """W01 on Oracle: SQL Server text functions return or read '' where Oracle has NULL."""
    if rc.oracle:
        rc.warn("W01", rule=rule)


def unwrap_text_cast(node):
    """The argument of LEN / LEFT / RIGHT without the CAST(x AS TEXT) that the SQLGlot T-SQL parser adds."""
    if isinstance(node, exp.Cast) and node.to.this == T.TEXT and not made(node):
        return node.this
    return node


# -- static errors of SQL Server --

CONDITIONS = (exp.Predicate, exp.Connector, exp.Not)
VALUE_PARENTS = (exp.Alias, exp.Select, exp.Cast, exp.TryCast, exp.Predicate, exp.Binary, exp.Func, exp.Tuple,
                 exp.Values, exp.Ordered, exp.Group, exp.Case, exp.Neg, exp.Bracket)
BIT_AGGREGATES = (exp.Max, exp.Min, exp.Sum, exp.Avg, exp.Stddev, exp.StddevPop, exp.StddevSamp, exp.Variance,
                  exp.VariancePop)
BIT_AGGREGATE_NAMES = {"STDEVP": "stdevp", "VAR": "var", "VARP": "varp"}
NON_TEXT_KINDS = ("int", "float", "decimal", "money", "bit", "date", "time", "uuid")


def _slot(node):
    """(parent, arg key) of ``node`` above its parentheses."""
    child, parent = node, node.parent
    while isinstance(parent, (exp.Paren, exp.Escape)):
        child, parent = parent, parent.parent
    return parent, child.arg_key


def _paren_inner(node):
    """``node`` without its parentheses (a condition slot: a sign is no part of T-SQL there)."""
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _value_slot(node):
    """True when the condition ``node`` stands where T-SQL takes a value (a select item, a CAST, an operand, a
    function argument, a CASE result, the value of SET): T-SQL has no boolean value there (Msg 102). A select item
    ``a = b`` is the T-SQL alias (or variable) form."""
    parent, key = _slot(node)
    if parent is None or isinstance(parent, (exp.Connector, exp.Not, exp.Where, exp.Having, exp.Join, exp.When,
                                             exp.Merge, exp.Exists)):
        return False
    if isinstance(parent, exp.If):
        return key != "this"
    if isinstance(parent, exp.SubqueryPredicate) or isinstance(parent, exp.Select) and isinstance(node, exp.EQ) \
            and node.parent is parent:
        return False
    return isinstance(parent, VALUE_PARENTS)


def _boolean_column(node, rc):
    """True when the TRUE or FALSE that SQLGlot read as a boolean ``node`` names a column in scope (the binding
    resolver): it becomes that column reference. ``x IS TRUE`` names no column."""
    if isinstance(node.parent, exp.Is):
        return False
    column = exp.Column(this=exp.to_identifier("TRUE" if node.this else "FALSE"))
    node.replace(column)
    try:
        found = tsql_binding.binding_of(column, rc) is not None
    except Exception:
        found = False
    if not found:
        column.replace(node)
    return found


def syntax_errors(root, rc):
    """P5 (before the structural rules make nodes): SQLGlot reads forms that SQL Server rejects at compile time, and
    PostgreSQL runs them:
    TRUE and FALSE are no T-SQL keywords (SQL Server reads a column name: Msg 207), and a condition in a value
    position (``SELECT (a > 1)``, ``CAST(a > 1 AS bit)``, ``SET b = a > 1``, ``WHERE b = (a > 1)``, ``IS TRUE``) is
    Msg 102. Both are R25 on both targets (PostgreSQL returned or wrote booleans)."""
    for node in list(root.walk()):
        if isinstance(node, exp.Boolean) and not _boolean_column(node, rc):
            rc.refuse("R25", node=node, detail="TRUE and FALSE are no T-SQL keywords: SQL Server reads a column name "
                                               "(Msg 207)")
        if isinstance(node, CONDITIONS) and not (isinstance(node, exp.SubqueryPredicate)
                                                 and not isinstance(node, exp.Exists)) and _value_slot(node):
            rc.refuse("R25", node=node, detail="a condition in a value position raises Msg 102 on SQL Server (T-SQL "
                                               "has no boolean value: write CASE WHEN .. THEN 1 ELSE 0 END)")
    return None


def _condition_values(root):
    """The nodes in the condition slots of ``root`` (WHERE, HAVING, JOIN .. ON, CASE WHEN, IIF, NOT, AND, OR, MERGE
    ON and its WHEN .. AND), above their parentheses."""
    for node in root.find_all(exp.Where, exp.Having, exp.Join, exp.If, exp.Not, exp.Connector, exp.Merge, exp.When):
        if isinstance(node, (exp.Where, exp.Having, exp.Not)):
            slots = [node.this]
        elif isinstance(node, (exp.Join, exp.Merge)):
            slots = [node.args.get("on")]
        elif isinstance(node, exp.When):
            slots = [node.args.get("condition")]
        elif isinstance(node, exp.If):
            if isinstance(node.parent, exp.Case) and node.parent.this is not None:
                continue
            slots = [node.this]
        else:
            slots = [node.this, node.expression]
        for value in slots:
            if value is not None:
                yield _paren_inner(value)


def static_type_errors(root, rc):
    """After the types and the V01 values: SQL Server rejects these typed forms for every
    value, where a target returned or changed rows. Each is R25 on both targets:

    * a value of a known type (a bit column, a variable, a number, a text) in a condition slot (WHERE, HAVING, ON,
      CASE WHEN, IIF, NOT, AND, OR): Msg 4145 (PostgreSQL read a boolean bit column as the condition; DELETE ..
      WHERE is_active deleted rows);
    * MAX, MIN, SUM, AVG, STDEV, STDEVP, VAR and VARP of a bit value (also DISTINCT and OVER): Msg 8117 (Oracle
      returned a number; COUNT, COUNT(DISTINCT) and GROUPING take a bit);
    * argument 1 of SUBSTRING and of TRIM (no LEADING, TRAILING or set: LTRIM and RTRIM convert) that is no text:
      Msg 8116 (Oracle read the number or date as its text);
    * a TOP count of a bit, float, decimal or money type without PERCENT: Msg 1060 (Oracle read TOP (-1E0) as no rows);
    * the argument kinds of ``_argument_kind_errors``."""
    for value in _condition_values(root):
        if made(value) or isinstance(value, (exp.Boolean, exp.Escape, exp.Exists) + CONDITIONS):
            continue
        k = kind_of(value)
        if k in NON_TEXT_KINDS + ("text",) or isinstance(value, (exp.Column, exp.Literal)):
            rc.refuse("R25", node=value, detail="a %s value as a condition raises Msg 4145 on SQL Server (write a "
                                                "comparison, for example x = 1)" % (k or "column"))
    for node in root.find_all(*BIT_AGGREGATES, exp.Anonymous):
        if made(node):
            continue
        if isinstance(node, exp.Anonymous):
            name = BIT_AGGREGATE_NAMES.get((node.name or "").upper())
            arg = node.expressions[0] if name and node.expressions else None
        else:
            name = node.key
            arg = node.this
        if isinstance(arg, exp.Distinct):
            arg = arg.expressions[0] if arg.expressions else None
        if arg is not None and kind_of(arg) == "bit":
            rc.refuse("R25", node=node, detail="%s of a bit value raises Msg 8117 on SQL Server (operand data type bit "
                                               "is invalid; CAST it to int)" % name.upper())
    for node in root.find_all(exp.Substring, exp.Trim):
        if made(node) or isinstance(node, exp.Trim) and (node.args.get("expression") is not None or (
                node.text("position") or "BOTH").upper() != "BOTH"):
            continue
        k = kind_of(node.this)
        if k in NON_TEXT_KINDS:
            rc.refuse("R25", node=node, detail="a %s argument 1 of %s raises Msg 8116 on SQL Server (CAST it to "
                                               "varchar)" % (k, "SUBSTRING" if isinstance(node, exp.Substring)
                                                             else "TRIM"))
    for node in root.find_all(exp.Upper, exp.Lower, exp.Trim):
        dtype = sql_type(node.this) if node.this is not None and not made(node) else None
        if dtype is not None and (kind(dtype) == "time" or dtype.this == T.TIMESTAMPTZ):
            rc.refuse("R25", node=node, detail="%s of a %s value (SQL Server converts it to its varchar text, which "
                                               "the translator does not write for this type)" % (
                                                   node.key.upper(), dtype.sql(dialect="tsql")))
    for limit in root.find_all(exp.Limit):
        options = limit.args.get("limit_options")
        if options is not None and options.args.get("percent") or limit.expression is None:
            continue
        k = kind_of(_bare(limit.expression))
        if k in ROW_COUNT_REJECTED:
            rc.refuse("R25", node=limit, detail="a TOP count of a %s value raises Msg 1060 on SQL Server (the count "
                                                "must be an integer)" % k)
    _argument_kind_errors(root, rc)
    return None


FRAME_SUM_AGGREGATES = (exp.Sum, exp.Avg)


def _frame_bound(spec, side):
    """(the text of the bound, its side) of the window frame ``spec`` at ``side`` ("start" or "end")."""
    value = spec.args.get(side)
    text = value if isinstance(value, str) or value is None else value.sql(dialect="tsql")
    return (text.upper() if text else None), spec.args.get(side + "_side")
FRAME_DETAIL = {
    "oracle": "%s in a window frame that does not start at UNBOUNDED PRECEDING: Oracle moves the frame by "
              "adding the new row and taking away the old one, where SQL Server adds the rows of each frame (SUM(x) "
              "OVER (ORDER BY k ROWS 2 PRECEDING) of 2.45, 2.55 and 15.5 after the rows 1E16, 1 and -1E16 is 17.5 on "
              "Oracle, 20.5 on SQL Server)",
    "postgres": "%s in a window frame that ends at UNBOUNDED FOLLOWING and does not start at UNBOUNDED "
                "PRECEDING: SQL Server adds the rows from the last row of the partition back to the first row of the "
                "frame, where PostgreSQL adds them from the first row (SUM(x) OVER (ORDER BY k ROWS BETWEEN CURRENT "
                "ROW AND UNBOUNDED FOLLOWING) is 28.6 on SQL Server and 26.20099983215332 on PostgreSQL for the same "
                "16 rows)",
}


def float_frame_order(root, rc):
    """Measured on SQL Server 2022, Oracle 19c and
    PostgreSQL 16 with 16 float rows that hold 1E16, -1E16, 1E10 and -1E10, and 14 frames): SUM and AVG of a float,
    and STDEV, STDEVP, VAR and VARP of a number (which SQL Server and the translation compute in float), in a window
    frame. SQL Server adds the rows of each frame in the order of the window; a frame that ends at UNBOUNDED FOLLOWING
    and starts after UNBOUNDED PRECEDING it adds from the last row back. Oracle gave the SQL Server bits only for a
    frame that starts at UNBOUNDED PRECEDING and for a frame of one row (ROWS CURRENT ROW, ROWS BETWEEN 1 FOLLOWING
    AND 1 FOLLOWING); it moves every other frame by addition and subtraction (R25);
    PostgreSQL gave them for every frame but one that ends at UNBOUNDED FOLLOWING after a moving start (R25). The
    order of the rows of a partition without ORDER BY is a known difference (row OV23)."""
    for window in root.find_all(exp.Window):
        spec = window.args.get("spec")
        aggregate = window.this
        if made(window) or spec is None or aggregate is None:
            continue
        start, end = _frame_bound(spec, "start"), _frame_bound(spec, "end")
        if start == ("UNBOUNDED", "PRECEDING") or start == (end if end[0] is not None else ("CURRENT ROW", None)):
            continue
        if rc.postgres and not (spec.args.get("end") == "UNBOUNDED" and spec.args.get("end_side") == "FOLLOWING"):
            continue
        if isinstance(aggregate, exp.Anonymous) and (aggregate.name or "").upper() in FLOAT_AGGREGATE_NAMES:
            name, args, numbers = aggregate.name, list(aggregate.expressions), NUMERIC_KINDS
        elif isinstance(aggregate, VARIANCE_AGGREGATES):
            name, args, numbers = "stdev", [aggregate.this], NUMERIC_KINDS
        elif isinstance(aggregate, FRAME_SUM_AGGREGATES):
            name, args, numbers = aggregate.key, [aggregate.this], ("float",)
        else:
            continue
        value = args[0] if len(args) == 1 else None
        if isinstance(value, exp.Distinct):
            value = value.expressions[0] if len(value.expressions) == 1 else None
        if value is not None and kind_of(_bare(value)) in numbers:
            rc.refuse("R25", node=window, detail=FRAME_DETAIL[rc.target] % ("%s of a %s" % (
                name.upper(), "float" if kind_of(_bare(value)) == "float" else "number (read as float)")))


ROW_COUNT_REJECTED = ("bit", "float", "decimal", "money")
ARGUMENT_KIND_ERRORS = (
    (exp.Substring, ("start", "length"), ("bit", "float", "money"), "8116", "substring"),
    (exp.Stuff, ("start", "length"), ("bit", "float", "money"), "8116", "stuff"),
    (exp.StrPosition, ("position",), ("bit", "float", "money"), "8116", "charindex"),
    (exp.DateAdd, ("expression",), ("bit",), "8116", "dateadd"),
    (exp.Round, ("decimals", "truncate"), ("bit",), "8116", "round"),
    (exp.Ntile, ("this",), ROW_COUNT_REJECTED, "4116", "ntile"),
    (exp.Offset, ("expression",), ROW_COUNT_REJECTED, "10743", "offset"),
    (exp.Fetch, ("count",), ROW_COUNT_REJECTED, "1060", "fetch"),
)
ANONYMOUS_KIND_ERRORS = {"STR": ((1, 2), ROW_COUNT_REJECTED, "8116")}


def _constant_literal(node):
    """The literal of an ORDER BY, GROUP BY or window item that is a constant that the user wrote (a number or a text
    literal, also in parentheses; not the value of a variable that V01 folded, which SQL Server accepts there), else
    None."""
    while isinstance(node, exp.Paren):
        node = node.this
    return node if isinstance(node, exp.Literal) and not node.meta_get("tsql_v01_value") else None


CONSTANT_KEY_NODES = (exp.Literal, exp.Null, exp.HexString, exp.Paren, exp.Neg, exp.Add, exp.Sub, exp.Mul, exp.Div,
                      exp.Mod, exp.Cast, exp.TryCast, exp.DataType, exp.DataTypeParam, exp.Abs, exp.Coalesce, exp.Case,
                      exp.If, exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.And, exp.Or, exp.Not,
                      exp.National, exp.Ascii, exp.Chr, exp.StrPosition, exp.Concat, exp.ConcatWs, exp.Left,
                      exp.Length, exp.Trim, exp.Replace, exp.Repeat, exp.Reverse, exp.Right, exp.Soundex, exp.Space,
                      exp.Stuff, exp.Substring, exp.Translate, exp.Unicode, exp.Acos, exp.Asin, exp.Atan, exp.Atan2,
                      exp.Ceil, exp.Cos, exp.Cot, exp.Degrees, exp.Exp, exp.Floor, exp.Ln, exp.Log, exp.Pi, exp.Pow,
                      exp.Radians, exp.Round, exp.Sign, exp.Sin, exp.Sqrt, exp.Tan, exp.DateAdd, exp.DateDiff,
                      exp.TimeStrToTime, exp.TsOrDsToDate, exp.DateFromParts, exp.Extract, exp.TimestampFromParts,
                      exp.TimestampTrunc, exp.Day, exp.Month, exp.Year, exp.LastDay, exp.Greatest, exp.Least,
                      exp.Convert, exp.Nullif, exp.JSONExtractScalar, exp.JSONExtract, exp.JSONPath,
                      exp.JSONPathKey, exp.JSONPathRoot)
CONSTANT_KEY_FUNCTIONS = frozenset({"NCHAR", "PATINDEX", "STR", "LOG10", "DATENAME", "DATETIME2FROMPARTS",
                                    "SMALLDATETIMEFROMPARTS", "TIMEFROMPARTS", "TODATETIMEOFFSET", "ISNUMERIC",
                                    "DATALENGTH"})


def _constant_key_node(item):
    """True for a node of a constant ORDER BY key (``_constant_key``): a node of ``CONSTANT_KEY_NODES``, a kept
    function of ``CONSTANT_KEY_FUNCTIONS``, or the date part of a date function (not the name of a @@ variable)."""
    if isinstance(item, exp.Anonymous):
        return (item.name or "").upper() in CONSTANT_KEY_FUNCTIONS
    if isinstance(item, exp.Var):
        return not isinstance(item.parent, exp.Parameter)
    return isinstance(item, CONSTANT_KEY_NODES)


def _constant_key(node):
    """True for an ORDER BY key that SQL Server reads as a constant expression: NULL, CAST(NULL AS int), 1 + 1, 'a' +
    'b', ABS(1), COALESCE(NULL, 1), CASE WHEN 1 = 1 THEN 1 END, 0x01 and -1 raise Msg 408 in the ORDER BY of a query
    (-1 Msg 108) and Msg 5308 or 5309 in the ORDER BY of a window or of WITHIN GROUP. The value of a variable (V01:
    ORDER BY @a + 1, OVER (ORDER BY @a)), ISNULL(NULL, 1), GETDATE(), NEWID() and (SELECT NULL) are accepted there,
    so a key with such a node, a column or a node that a rule made is no constant.

    The functions that SQL Server folds: ASCII, CHAR, NCHAR, CHARINDEX, PATINDEX, CONCAT,
    CONCAT_WS, LEFT, RIGHT, LEN, DATALENGTH, LTRIM, RTRIM, TRIM, REPLACE, REPLICATE, REVERSE, SOUNDEX, SPACE, STR,
    STUFF, SUBSTRING, TRANSLATE, UNICODE, the math functions (ABS, ACOS .. TAN, CEILING, FLOOR, LOG, LOG10, PI,
    POWER, SQUARE, ROUND, SIGN, SQRT), DATEADD, DATEDIFF, DATEDIFF_BIG, DATEPART, DATENAME, DAY, MONTH, YEAR, EOMONTH,
    DATETRUNC, the FROMPARTS functions, TODATETIMEOFFSET, GREATEST, LEAST, CONVERT, TRY_CONVERT, NULLIF, ISNUMERIC,
    JSON_VALUE and JSON_QUERY raise Msg 408 in the ORDER BY of a query and Msg 5308 or 5309 in a window; UPPER,
    LOWER, FORMAT, QUOTENAME, ISDATE, PARSE, TRY_PARSE, CHOOSE, AT TIME ZONE, OBJECT_ID, OBJECT_NAME, DB_NAME, the
    user and the clock functions, NEWID and @@VERSION are accepted there (no node of the list)."""
    for item in node.walk():
        if not _constant_key_node(item) or item.meta_get("tsql_v01_value") or made(item) \
                or (isinstance(item, exp.Coalesce) and item.args.get("is_null")):
            return False
    return True


KEY_FAULTS = {"zero": "8134", "overflow": "8115", "invalid": "3623"}
KEY_DOMAIN_STEPS = (exp.Sqrt, exp.Ln, exp.Log)


def _constant_function_key(key):
    """True for a key of constants: the nodes of ``_constant_key`` and the float functions of ``FLOAT_PARAMETERS``,
    LOG and POWER (no column, variable value, subquery or other function)."""
    for item in key.walk():
        if not (_constant_key_node(item) or isinstance(item, FLOAT_PARAMETERS + (exp.Log, exp.Pow))) \
                or item.meta_get("tsql_v01_value") or made(item) \
                or (isinstance(item, exp.Coalesce) and item.args.get("is_null")):
            return False
    return True


def _key_fault(key):
    """The SQL Server error number of the constant fold of the ORDER BY or PARTITION BY key ``key`` when the fold
    raises, else None: such a key
    is no constant there. A window takes it without evaluating it (ROW_NUMBER() OVER (ORDER BY 1 / 0) numbers the
    rows; 1 % 0, 2147483647 + 1, 1E308 * 10, 0 * (1 / 0), CAST(1 / 0 AS int), SQRT(-1) and LOG(0) too; RANK() and
    SUM() OVER (ORDER BY 1 / 0) see one peer group; PARTITION BY 1 / 0 one partition), where both targets raised;
    the ORDER BY of a query and WITHIN GROUP evaluate it for each row (Msg 8134, 8115, 3623; no error without a
    row). A step that ``_fold_exact`` or ``_fold_float`` sees raise, through parentheses, unary minus, + - * / %, CAST
    and the argument of SQRT, LN and LOG (a value at or below 0 for LN and LOG, below 0 for SQRT); not the branches
    of CASE or COALESCE, which SQL Server folds only where it takes them (CASE WHEN 1 = 0 THEN 1 / 0 ELSE 2 END and
    COALESCE(1, 1 / 0) raise Msg 5308), and not NULL / 0 (Msg 5309)."""
    pending = [key]
    while pending:
        node = pending.pop()
        if isinstance(node, (exp.Paren, exp.Cast)):
            pending.append(node.this)
        elif isinstance(node, KEY_DOMAIN_STEPS) and len(node.args.get("expressions") or ()) == 0 \
                and node.args.get("expression") is None:
            folded = _fold_float(node.this)
            folded = _fold_exact(node.this) if folded is None else folded
            if isinstance(folded, str):
                return KEY_FAULTS[folded]
            number = folded[0] if isinstance(folded, tuple) else folded
            if number is not None and (number < 0 or number == 0 and not isinstance(node, exp.Sqrt)):
                return KEY_FAULTS["invalid"]
            pending.append(node.this)
        elif isinstance(node, (exp.Neg,) + EXACT_OPERATORS):
            folded = _fold_float(node)
            folded = _fold_exact(node) if folded is None else folded
            if isinstance(folded, str):
                return KEY_FAULTS[folded]
            if folded is None:
                pending.extend(c for c in (node.this, node.args.get("expression")) if isinstance(c, exp.Expression))
    return None


def _group_items(group):
    """The grouping expressions of a GROUP BY: its items and the items of its ROLLUP, CUBE and GROUPING SETS (the
    elements of a set in parentheses; the empty set has none)."""
    pending = list(group.expressions)
    for name in ("rollup", "cube", "grouping_sets"):
        pending.extend(group.args.get(name) or ())
    out = []
    while pending:
        item = pending.pop(0)
        if isinstance(item, (exp.Rollup, exp.Cube, exp.GroupingSets, exp.Tuple)):
            pending.extend(item.expressions)
        elif isinstance(item, exp.Expression):
            out.append(item)
    return out


def _user_nodes(item):
    """The nodes of ``item`` outside the values of variables (V01 marks the root of each value ``tsql_v01_value``:
    a value from a query is a subquery that the user did not write in the GROUP BY)."""
    if item.meta_get("tsql_v01_value"):
        return []
    out, pending = [], [item]
    while pending:
        node = pending.pop()
        out.append(node)
        pending.extend(child for child in node.iter_expressions() if not child.meta_get("tsql_v01_value"))
    return out


def _group_key_error(item, rc):
    """The SQL Server error of a GROUP BY expression, or None (measured on SQL Server 2022): Msg 144 for a subquery,
    Msg 164 for an expression without a column of the query itself (a constant, NULL, GETDATE(), the value of a
    variable, also @a + 1 and an item of ROLLUP; only columns of an enclosing query: the "outer" bindings of the
    resolver ``tsql_binding``). ``customer_id + @a`` is accepted, also when the value of @a comes from a query (the
    subquery and its columns that V01 wrote for it are no part of the user's expression)."""
    nodes = _user_nodes(item)
    if any(isinstance(node, (exp.Select, exp.Subquery)) for node in nodes):
        return "144"
    columns = [node for node in nodes if isinstance(node, exp.Column)]
    if not columns:
        return "164"
    bindings = [tsql_binding.resolve(column, rc, keys=False) for column in columns]
    if all(binding is not None and binding.kind == "outer" for binding in bindings):
        return "164"
    return None


def _argument_kind_errors(root, rc):
    """SQL Server rejects
    an argument of these kinds before it reads a row, where both targets returned rows (R25 on both):

    * argument 2 or 3 of SUBSTRING and STUFF and argument 3 of CHARINDEX of a bit, float, real or money value (Msg
      8116; decimal and the int types are accepted); argument 2 of DATEADD and argument 2 or 3 of ROUND of a bit
      value (Msg 8116, ROUND(1.25, 0, CAST(1 AS bit)) raises,
      ROUND(1.25, 0, 1.5), 1E0, money, bigint and tinyint are accepted; both targets gave 1);
      argument 2 or 3 of STR of any type but an int type (Msg 8116);
    * the count of NTILE (Msg 4116), OFFSET (Msg 10743), FETCH and TOP (Msg 1060) of a bit, float, real, decimal or
      money value (also an integral 1E0);
    * a constant in ORDER BY that is no integer ordinal, a constant in GROUP BY (1, 1E0,
      'a': Msg 164), a constant in the ORDER BY of a window (an integer: Msg 5308, another constant: Msg 5309), a
      window frame offset that is no integer literal (ROWS BETWEEN 1E0 PRECEDING: Msg 102);
    * bit % bit in every operand form (Msg 402; bit % int and int % bit are accepted; V01 refuses bit + - * / bit of
      variables).

    LEFT, RIGHT, REPLICATE, SPACE, CHAR, LAG and DATEFROMPARTS accept every number kind (measured), and so does the
    month count of EOMONTH (the DATEADD that the parser makes directly under it
    ``EOMONTH(d, CAST(1 AS bit))`` is the end of the next month)."""
    for cls, slots, kinds, number, name in ARGUMENT_KIND_ERRORS:
        for node in root.find_all(cls):
            if made(node) or (isinstance(node, exp.DateAdd) and isinstance(node.parent, exp.LastDay)):
                continue
            for slot in slots:
                arg = node.args.get(slot)
                k = kind_of(_bare(arg)) if isinstance(arg, exp.Expression) else None
                if k in kinds:
                    rc.refuse("R25", node=node, detail="a %s value as an argument of %s raises Msg %s on SQL Server "
                                                       "(CAST it to int)" % (k, name.upper(), number))
    for node in root.find_all(exp.Anonymous):
        rule = ANONYMOUS_KIND_ERRORS.get((node.name or "").upper())
        if rule is None or made(node):
            continue
        positions, kinds, number = rule
        for position in positions:
            if position < len(node.expressions) and kind_of(_bare(node.expressions[position])) in kinds:
                rc.refuse("R25", node=node, detail="a %s value as argument %d of %s raises Msg %s on SQL Server (CAST "
                          "it to int)" % (kind_of(_bare(node.expressions[position])), position + 1,
                                          node.name.upper(), number))
    for window_node in root.find_all(exp.Window):
        for key in list(window_node.args.get("partition_by") or ()):
            if _key_fault(key) is not None and _constant_function_key(key):
                key.replace(exp.Null())
    for order in root.find_all(exp.Order):
        window = isinstance(order.parent, (exp.Window, exp.WithinGroup)) or order.this is not None
        for item in order.expressions:
            key = item.this if isinstance(item, exp.Ordered) else item
            literal = _constant_literal(key)
            if literal is None or made(literal):
                fault = _key_fault(key) if key is not None and _constant_function_key(key) else None
                if fault is not None and isinstance(order.parent, exp.Window):
                    key.replace(exp.Subquery(this=exp.Select(expressions=[exp.Null()])))
                elif fault is not None:
                    rc.refuse("R25", node=key, detail="the constant expression %s in the ORDER BY of a %s raises Msg "
                              "%s on SQL Server for each row" % (key.sql(dialect="tsql")[:60], "query" if not window
                                                                 else "WITHIN GROUP", fault))
                elif key is not None and _constant_key(key):
                    bare = key
                    while isinstance(bare, exp.Paren):
                        bare = bare.this
                    number = "5308 or 5309" if window else "108" if isinstance(bare, exp.Neg) and isinstance(
                        bare.this, exp.Literal) and re.fullmatch(r"\d+", bare.this.name or "") else "408"
                    rc.refuse("R25", node=key, detail="the constant expression %s in the ORDER BY of a %s raises Msg "
                              "%s on SQL Server" % (key.sql(dialect="tsql")[:60], "window" if window else "query",
                                                     number))
                continue
            integer = not literal.is_string and re.fullmatch(r"\d+", literal.name or "") is not None \
                and not literal.meta_get("tsql_v02_value")
            if window:
                rc.refuse("R25", node=literal, detail="a constant in the ORDER BY of a window raises Msg %s on SQL "
                                                      "Server" % ("5308" if integer else "5309"))
            elif not integer:
                rc.refuse("R25", node=literal, detail="the constant %s in ORDER BY raises Msg 408 on SQL Server (an "
                                                      "ordinal is an integer)" % literal.sql(dialect="tsql"))
    for group in root.find_all(exp.Group):
        for item in _group_items(group):
            if made(item):
                continue
            number = _group_key_error(item, rc)
            if number is not None:
                rc.refuse("R25", node=item, detail="the GROUP BY expression %s raises Msg %s on SQL Server (%s)" % (
                    item.sql(dialect="tsql")[:60], number, "a subquery in GROUP BY" if number == "144" else
                    "each GROUP BY expression needs a column of the query"))
    for spec in root.find_all(exp.WindowSpec):
        for side in ("start", "end"):
            bound = spec.args.get(side)
            if isinstance(bound, exp.Literal) and not bound.is_string and not re.fullmatch(r"\d+", bound.name or ""):
                rc.refuse("R25", node=spec, detail="the window frame offset %s raises Msg 102 on SQL Server (an "
                                                   "offset is an integer)" % bound.name)
    for node in root.find_all(exp.Mod):
        if not made(node) and kind_of(_bare(node.this)) == "bit" and kind_of(_bare(node.expression)) == "bit":
            rc.refuse("R25", node=node, detail="bit % bit raises Msg 402 on SQL Server (the data types bit and bit are "
                                               "incompatible in the modulo operator)")


# -- X10 to_text --------------------------------------------------------------------------------------------------

def explicit_ps(dtype):
    """True for a decimal type with a written precision (a type without one has no known scale)."""
    return dtype is not None and len([p for p in type_params(dtype) if isinstance(p, int)]) >= 1


def _decimal_mask(p, s):
    digits = max(p - s, 1)
    return "FM" + "9" * (digits - 1) + "0" + ("." + "0" * s if s else "")


def _float_text(x, rc):
    """FUNCS-16 float text (CONVERT style 0: 6 significant digits, e+NNN outside 1e-4 .. 1e6)."""
    def t():
        return fn("TRIM", fn("TO_CHAR", x.copy(), lit("9.99999EEEE")))
    if rc.oracle:
        def epos():
            return fn("INSTR", fn("UPPER", t()), lit("E"))
        mant = fn("SUBSTR", t(), num(1), exp.Sub(this=epos(), expression=num(1)))
        def ex():
            return fn("TO_NUMBER", fn("SUBSTR", t(), exp.Add(this=epos(), expression=num(1))))
        abs_text = fn("TO_CHAR", fn("ABS", ex()))
        number = fn("TO_NUMBER", mant.copy())
    else:
        def epos():
            return fn("STRPOS", fn("UPPER", t()), lit("E"))
        mant = exp.Substring(this=t(), start=num(1), length=exp.Sub(this=epos(), expression=num(1)))
        def ex():
            return exp.Cast(this=exp.Substring(this=t(), start=exp.Add(this=epos(), expression=num(1))),
                            to=exp.DataType.build("INTEGER", dialect="postgres"))
        abs_text = exp.Cast(this=fn("ABS", ex()), to=exp.DataType.build("TEXT", dialect="postgres"))
        number = exp.Cast(this=mant.copy(), to=exp.DataType.build("NUMERIC", dialect="postgres"))
    mtrim = fn("RTRIM", fn("RTRIM", mant, lit("0")), lit("."))
    sign = case([(compare(exp.LT, ex(), num(0)), lit("-"))], lit("+"))
    sci = dpipe([mtrim, lit("e"), sign, fn("LPAD", abs_text, num(3), lit("0"))])
    fixed = fn("RTRIM", fn("TO_CHAR", exp.Mul(this=number, expression=fn("POWER", num(10), ex())),
                           lit("FM999990.99999999999")), lit("."))
    body = case([(exp.or_(compare(exp.LT, ex(), num(-4)), compare(exp.GTE, ex(), num(6))), sci)], fixed)
    return case([(is_null(x.copy()), exp.Null())], body)


def _datetime_text(x, rc):
    """SQL Server style 0 of datetime / smalldatetime: ``Mon dd yyyy hh:miAM`` (day and hour space-padded)."""
    if rc.oracle:
        lang = lit("NLS_DATE_LANGUAGE=AMERICAN")
        return dpipe([fn("TO_CHAR", x.copy(), lit("Mon "), lang), fn("LPAD", fn("TO_CHAR", x.copy(), lit("FMDD")),
                                                                     num(2)),
                      fn("TO_CHAR", x.copy(), lit(" YYYY ")), fn("LPAD", fn("TO_CHAR", x.copy(), lit("FMHH")), num(2)),
                      fn("TO_CHAR", x.copy(), lit(":MIAM"), lang.copy())])
    return dpipe([fn("TO_CHAR", x.copy(), lit("Mon ")), fn("LPAD", fn("TO_CHAR", x.copy(), lit("FMDD")), num(2)),
                  fn("TO_CHAR", x.copy(), lit(" YYYY ")), fn("LPAD", fn("TO_CHAR", x.copy(), lit("FMHH12")), num(2)),
                  fn("TO_CHAR", x.copy(), lit(":MIAM"))])


def _datetime2_text(x, digits, rc):
    """``yyyy-mm-dd hh:mi:ss[.f(n)]`` of datetime2(n); PostgreSQL keeps 6 digits (W09 for the 7th)."""
    if digits == 0:
        return fn("TO_CHAR", x, lit("YYYY-MM-DD HH24:MI:SS"))
    if rc.oracle:
        return fn("TO_CHAR", x, lit("YYYY-MM-DD HH24:MI:SS.FF%d" % digits))
    text = fn("TO_CHAR", x, lit("YYYY-MM-DD HH24:MI:SS.US"))
    if digits < 6:
        return exp.Substring(this=text, start=num(1), length=num(20 + digits))
    if digits > 6:
        rc.warn("W09", rule="X10")
        return dpipe([text, lit("0" * (digits - 6))])
    return text


def to_text(node, rc, dtype=None):
    """X10: the SQL Server text of a value of T-SQL type ``dtype`` (default ``sql_type(node)``), as a made node;
    a text value is returned as it is, and None when the type has no SQL Server text form here (time)."""
    dtype = dtype if dtype is not None else sql_type(node)
    k = kind(dtype)
    if k == "text" or (k is None and str_literal(node)):
        return node
    if isinstance(node, exp.Null):
        return node
    if k == "int":
        new = fn("TO_CHAR", node) if rc.oracle else exp.Cast(this=node, to=exp.DataType.build("TEXT",
                                                                                           dialect="postgres"))
        tsql = "varchar(12)"
    elif k == "bit":
        if rc.oracle:
            new = fn("TO_CHAR", node)
        else:
            new = exp.Cast(this=exp.Cast(this=node, to=exp.DataType.build("INTEGER", dialect="postgres")),
                           to=exp.DataType.build("TEXT", dialect="postgres"))
        tsql = "varchar(1)"
    elif k == "decimal":
        p, s = ps_of(dtype)
        if rc.oracle:
            new = fn("TO_CHAR", node, lit(_decimal_mask(p, s)))
        else:  # the text keeps the T-SQL scale (a PostgreSQL numeric value keeps its own: ROUND(1.234, 2) = 1.23)
            value = node
            if explicit_ps(dtype):
                value = exp.Cast(this=node, to=exp.DataType.build("NUMERIC(%d, %d)" % (p, s), dialect="postgres"))
            new = exp.Cast(this=value, to=exp.DataType.build("TEXT", dialect="postgres"))
        tsql = "varchar(%d)" % (p + 2)
    elif k == "money":
        rounded = fn("ROUND", node, num(2))
        new = fn("TO_CHAR", rounded, lit(_decimal_mask(19, 2))) if rc.oracle else \
            exp.Cast(this=rounded, to=exp.DataType.build("TEXT", dialect="postgres"))
        tsql = "varchar(30)"
    elif k == "float":
        new = _float_text(node, rc)
        tsql = "varchar(30)"
    elif k == "date":
        t = dtype.this
        if t == T.DATE:
            new = fn("TO_CHAR", node, lit("YYYY-MM-DD"))
            tsql = "varchar(10)"
        elif t in (T.DATETIME, T.SMALLDATETIME):
            new = _datetime_text(node, rc)
            tsql = "varchar(19)"
        elif t == T.DATETIME2:
            params = [p for p in type_params(dtype) if isinstance(p, int)]
            digits = params[0] if params else 7
            new = _datetime2_text(node, digits, rc)
            tsql = "varchar(%d)" % (19 + (digits + 1 if digits else 0))
        else:
            return None
    elif k == "uuid":
        new = fn("UPPER", node if rc.oracle else exp.Cast(this=node, to=exp.DataType.build("VARCHAR",
                                                                                         dialect="postgres")))
        tsql = "varchar(36)"
    elif k is None and rc.oracle:
        return node
    elif k is None or k == "other":
        if k == "other" and rc.oracle:
            return None
        new = exp.Cast(this=node, to=exp.DataType.build("TEXT", dialect="postgres"))
        tsql = "nvarchar(4000)"
    else:
        return None
    return own(new, "X10", tsql, strict=True)


def text_arg(node, rc, rule):
    """A string-function argument: a non-text value goes through X10 (records X10)."""
    k = kind_of(node)
    if k in ("text", "null", None):
        return node
    new = to_text(node, rc)
    if new is None or new is node:
        return node
    rc.applied("X10")
    return new


# -- X11: Oracle NULL check of string + -------------------------------------------------------------------------

# X11 (Oracle): the SQL Server NULL condition of an operand of string ``+``, by the NULL class of the expression.
# Oracle ``||`` ignores NULL and reads '' as NULL, so ``e IS NULL`` is the SQL Server condition only for a value that
# SQL Server never makes '' (a column: a stored '' is NULL on Oracle, the empty_vs_null difference of W01). The table
# names the class of each expression; ``null_class`` reads the marks of the rules first (see the module text).
NULL_CLASSES = {
    "never": "never NULL: a literal, a typed literal, a node marked tsql_nonnull (S12 CONCAT, S13 CONCAT_WS)",
    "always": "always NULL: NULL, CAST(NULL AS t) (also a typed NULL of a rule)",
    "column": "a column: NULL when the catalogue says nullable, or on the NULL side of an outer join",
    "strict": "NULL exactly when an argument is NULL (STRICT_CLASSES, a rule's node with tsql_strict True): the "
              "conditions of the arguments, plus the extra condition of the node (tsql_null_when: S09 n < 0)",
    "coalesce": "COALESCE / ISNULL: NULL when every argument is NULL (never when one argument is never NULL)",
    "branch": "CASE / IIF: NULL when the chosen branch is NULL (an indicator CASE; never when no branch is NULL)",
    "own": "any other value (subquery, TRY_CAST, QUOTENAME, a function of the user): its own test e IS NULL",
}
NULL_CLASS_OF = (((exp.Literal, exp.National, exp.Var, exp.DataType), "never"), ((exp.Column,), "column"),
                 ((exp.Coalesce,), "coalesce"), ((exp.Case, exp.If), "branch"), (STRICT_CLASSES, "strict"))
ALWAYS = "always"


def _bare_null_value(node):
    """True for NULL and (NULL); False for a typed NULL, CAST(NULL AS t), whose type takes part in the type of highest
    precedence as on SQL Server (COALESCE(CAST(NULL AS tinyint), '300') is tinyint and
    raises Msg 244; the result was the text '300' on PostgreSQL)."""
    while isinstance(node, exp.Paren):
        node = node.this
    return isinstance(node, exp.Null)


def null_constant(node):
    """True for NULL, (NULL) and CAST(NULL AS t) (a typed NULL of the user or of a rule)."""
    while isinstance(node, (exp.Paren, exp.Cast)) and not isinstance(node, exp.TryCast):
        node = node.this
    return isinstance(node, exp.Null)


def null_class(node):
    """The NULL class of ``node`` (a key of NULL_CLASSES)."""
    if node.meta_get("tsql_typed_literal") or node.meta_get("tsql_nonnull"):
        return "never"
    if null_constant(node):
        return ALWAYS
    if isinstance(node, (exp.Subquery, exp.Select)):
        return "own"
    strict = node.meta_get("tsql_strict")
    if strict is True:
        return "strict"
    if strict is False or made(node) or safe_cast(node):
        return "own"
    for classes, name in NULL_CLASS_OF:
        if isinstance(node, classes):
            return name
    return "own"


def null_union(parts):
    """The OR of NULL conditions: ALWAYS when one is ALWAYS, else the predicates without repeats."""
    out = []
    for part in parts:
        if part is ALWAYS:
            return ALWAYS
        out += part
    return null_leaves_unique(out)


def null_condition(node, rc):
    """The SQL Server NULL condition of ``node`` on Oracle: a list of predicates (NULL when one is true), [] for a
    value that is never NULL, or ALWAYS."""
    if node is None:
        return ALWAYS
    known = node.meta_get("tsql_null_cond")
    if known is not None:  # an X11 chain: the condition that it tested (never a walk into its CASE)
        return [c.copy() for c in known]
    cls = null_class(node)
    if cls == "never":
        return []
    if cls == ALWAYS:
        return ALWAYS
    if cls == "column":
        info = rc.column(node)
        if info is None or info.nullable or node.meta_get("tsql_outer_null"):
            return [is_null(node.copy())]
        return []
    if cls == "strict":
        if made(node):
            parts = [_made_strict_condition(node, rc)]
        else:
            parts = [null_condition(child, rc) for child in node.iter_expressions()
                     if not isinstance(child, exp.DataType)]
        parts += [[when.copy()] for when in node.meta_get("tsql_null_when") or ()]
        return null_union(parts)
    if cls == "coalesce":
        conditions = [null_condition(arg, rc) for arg in [node.this] + list(node.expressions)]
        if any(c == [] for c in conditions):
            return []
        conditions = [c for c in conditions if c is not ALWAYS]
        if not conditions:
            return ALWAYS
        tests = [exp.Paren(this=any_of(c)) if len(c) > 1 else c[0] for c in conditions]
        return [exp.and_(*tests) if len(tests) > 1 else tests[0]]
    if cls == "branch":
        return _branch_condition(node, rc)
    return [is_null(node.copy())]


def _branch_condition(node, rc):
    """CASE / IIF: ``CASE WHEN c1 THEN <1 when v1 is NULL, else 0> .. ELSE .. END = 1`` (no ELSE: NULL)."""
    if isinstance(node, exp.If):
        pairs, default = [(node.this, node.args.get("true"))], node.args.get("false")
    else:
        pairs = [(i.this, i.args.get("true")) for i in node.args.get("ifs") or ()]
        default = node.args.get("default")
    conditions = [null_condition(value, rc) for _, value in pairs] + [null_condition(default, rc)]
    if all(c == [] for c in conditions):
        return []
    if all(c is ALWAYS for c in conditions):
        return ALWAYS

    def flag(c):
        if c is ALWAYS:
            return num(1)
        return case([(any_of(c), num(1))], num(0)) if c else num(0)
    subject = node.this.copy() if isinstance(node, exp.Case) and node.this is not None else None
    indicator = case([(when.copy(), flag(c)) for (when, _), c in zip(pairs, conditions)], flag(conditions[-1]),
                     subject=subject)
    return [compare(exp.EQ, indicator, num(1))]


def _template_null(node):
    """True for a NULL that is part of a rule's SQL: ``x IS NULL``, ``THEN NULL``, ``ELSE NULL``."""
    parent = node.parent
    return isinstance(parent, exp.Is) or (isinstance(parent, exp.If) and node.arg_key == "true") or \
        (isinstance(parent, exp.Case) and node.arg_key == "default")


USER_PREDICATES = (exp.Predicate, exp.Connector, exp.Not, exp.Exists)


def _made_strict_condition(node, rc):
    """The condition inside a node that a rule made with ``strict`` True: the SQL of the rule passes NULL through, so
    the search goes on into it (also into the comparisons it made, ``tsql_made`` "cmp"); a user expression inside it
    (it has a ``nid`` from P7) and a value that another rule made follow their own class; a subquery is its own
    test; a NULL argument (not a NULL of the rule's SQL) makes it NULL."""
    parts = []
    for child in node.iter_expressions():
        if isinstance(child, (exp.Literal, exp.National, exp.Var, exp.DataType)):
            continue
        if isinstance(child, exp.Null):
            if not _template_null(child):
                return ALWAYS
            continue
        if isinstance(child, USER_PREDICATES) and not made(child) and child.meta_get("nid") is not None:
            continue  # a predicate of the user (the WHEN of an IIF): it picks a branch, it is never a NULL value
        if isinstance(child, (exp.Subquery, exp.Select)):
            parts.append([is_null(child.copy() if isinstance(child, exp.Subquery) else
                                  exp.Subquery(this=child.copy()))])
        elif made(child) and child.meta_get("tsql_made") == "cmp":
            parts.append(_made_strict_condition(child, rc))
        elif made(child) or child.meta_get("nid") is not None:
            parts.append(null_condition(child, rc))
        else:
            parts.append(_made_strict_condition(child, rc))
    return null_union(parts)


def safe_cast(node):
    """True for TRY_CAST / TRY_CONVERT: NULL also for a value that does not convert."""
    return isinstance(node, exp.TryCast) or (isinstance(node, (exp.Cast, exp.Convert)) and bool(node.args.get("safe")))


def x10_derived_types(root, rc):
    """whole statement, before the node rules: ``derived_column_type`` of every column, while the tree is whole
    (a rule copies columns into new nodes; the copy keeps the answer). The D rules read the type of such a column
    from the type owner (``rc.type_of`` asks ``sql_type``, which gives ``derived_column_type``: datetime UNION ALL
    datetime2(0) is datetime2(3), time(0) UNION ALL time(3) is time(3))
    second fix of group GC here (a ``set_type`` of the date and time columns)"""
    for column in root.find_all(exp.Column):
        derived_column_type(column)
    return None


def _recursive_body(query):
    """True for the body of a recursive CTE (it names its own CTE): SQL Server requires the same types there."""
    cte = query.parent
    if not isinstance(cte, exp.CTE):
        return False
    name = (cte.alias_or_name or "").lower()
    return any(t.name.lower() == name and not t.args.get("db") for t in query.find_all(exp.Table))


def _setop_outer(query):
    """The set operation that ``query`` is an operand of (also in parentheses), or None: then it is part of that
    tree."""
    parent = query.parent
    while isinstance(parent, (exp.Subquery, exp.Paren)) and not parent.alias:
        parent = parent.parent
    return parent if isinstance(parent, exp.SetOperation) else None


def _setop_inner(query):
    """True for a set operation that is an operand of another one, except an operand in parentheses of the body of
    a recursive CTE (that body is not typed as one union: SQL Server requires the same types there, so its anchor in
    parentheses is a tree of its own)."""
    outer = _setop_outer(query)
    if outer is None:
        return False
    if not isinstance(query.parent, (exp.Subquery, exp.Paren)):
        return True
    top = outer
    while _setop_outer(top) is not None:
        top = _setop_outer(top)
    return not _recursive_body(top)


def _values_types(values):
    """``SetOpTypes`` of a VALUES list of more than one row of one width (no records): its rows, the ``sql_type`` of
    each value and the union type of each column (SQL Server types the rows of a VALUES list at once), or None."""
    rows = [r.expressions for r in values.expressions if isinstance(r, exp.Tuple)]
    if len(rows) != len(values.expressions) or len(rows) < 2 or any(len(row) != len(rows[0]) for row in rows):
        return None
    vtypes = {id(v): sql_type(v) for row in rows for v in row}
    types = [values_type([row[i] for row in rows], vtypes=vtypes) for i in range(len(rows[0]))]
    return SetOpTypes([], [], rows, vtypes, types, ())


def _union_rows(root, rc=None):
    """[(node, ``SetOpTypes``)] of the unions of ``root`` that X29 types: each set-operation tree from its root (a set
    operation that is no operand of another one; not the body of a recursive CTE, where SQL Server requires the same
    types), typed by its owner ``set_operation_types``, and each VALUES list of more than one row that is not the
    source of an INSERT (a derived table, a MERGE USING source). With ``rc``
    the ``*`` of the branches is written out first (``tsql_query._expand_set_stars``), so that the union types and
    the Q1 check see every column; a typed statement whose ``*`` columns are not known is refused (R25)."""
    out = []
    for query in root.find_all(exp.SetOperation, exp.Values):
        if isinstance(query, exp.Values):
            if isinstance(query.parent, exp.Insert):
                continue
            typed = _values_types(query)
            if typed is not None:
                out.append((query, typed))
            continue
        if _setop_inner(query) or _recursive_body(query):
            continue
        typed = set_operation_types(query)
        if typed.rows is None and rc is not None and any(_star(i) for leaf, _ in typed.leaves
                                                         if isinstance(leaf, exp.Select) for i in leaf.expressions):
            from . import tsql_query
            tsql_query._expand_set_stars(query, rc)
            typed = set_operation_types(query)
            if typed.rows is None and rc.typed:
                rc.refuse("R25", node=query, detail=STAR_SETOP_DETAIL)
                continue
            if typed.rows is not None and _derived_query(query) and any(
                    not all(_same_type(typed.vtypes.get(id(row[i])), typed.types[i]) for row in typed.rows)
                    for i in range(len(typed.types))):
                rc.refuse("R25", node=query, detail=STAR_SETOP_DETAIL)
                continue
        if typed.rows is not None:
            out.append((query, typed))
    return out


def _derived_query(query):
    """True when the set operation ``query`` is the body of a derived table or a CTE (its output types were read
    before its ``*`` was written out)."""
    parent = query.parent
    while isinstance(parent, exp.Paren) or (isinstance(parent, exp.Subquery) and not parent.alias):
        parent = parent.parent
    return isinstance(parent, (exp.Subquery, exp.CTE))


def _wrap_value(value, build):
    """``wrap_in_place`` of a set-operation or VALUES value; a bare column of a select list keeps its output name
    (``CAST(v AS ..) AS v``), which the outer query and the column header read."""
    name = value.this.copy() if isinstance(value, exp.Column) and isinstance(value.this, exp.Identifier) \
        and isinstance(value.parent, exp.Select) and value.arg_key == "expressions" else None
    new = wrap_in_place(value, build)
    if name is not None:
        alias = exp.Alias(this=exp.Null(), alias=name)
        new.replace(alias)
        alias.set("this", new)
    return new


STAR_SETOP_DETAIL = ("a set operation with * whose columns are not known here: SQL Server converts each branch to "
                     "the union type of its columns, which the translation needs (list the columns)")


def x29_union_types(root, rc):
    """X29 (whole statement, before the node rules): the checks of the set operations and of the VALUES lists of a
    derived table or a MERGE USING source: a tree whose edges SQL Server converts apart or that holds NEXT VALUE
    FOR is refused, in reads and writes, and so is NEXT VALUE
    FOR in the rows of a VALUES list of a derived table (SQL Server Msg 11719).

    Each row value of a set operation or of a VALUES list is an edge
    of the edge pass (``tsql_edges``, contexts "edge" and "values"), which converts it to the union type of its
    column before the rules of P8 (the cast of a decimal scale or of money that the union lowers, of the datetime
    grid in a datetime2 union, of a text literal of a number, date or time union, of a bit on PostgreSQL, of a char
    value of a varchar union on PostgreSQL and of a char or nchar union on Oracle, of a date into a datetime union
    with the range guard of policy E3, of a value of another family; the uniqueidentifier fold of a text literal),
    so this rule no longer selects edges: the checks here are the backstop of the casts that the edge pass wrote."""
    for query, typed in _union_rows(root, rc):
        if isinstance(query, exp.Values):
            found = _sequence_in(typed.rows)
            if found is not None:
                rc.refuse("R25", node=found, detail=SEQUENCE_DERIVED_DETAIL % _sequence_name(found))
        else:
            check_set_operation(typed, rc)
    return None


def x11_mark_outer_null(root, rc):
    """X11 (whole statement, before the node rules): ``meta["tsql_outer_null"]`` on each column that can come from
    the NULL side of an outer join, while the columns are still in the tree (a rule moves them into new nodes)."""
    for column in root.find_all(exp.Column):
        if outer_join_null(column):
            column.meta["tsql_outer_null"] = True
    return None


def outer_join_null(column):
    """True when ``column`` can come from the NULL side of an outer join (LEFT / RIGHT / FULL JOIN, OUTER APPLY) of a
    query that holds it: a NOT NULL column of the catalogue is NULL there. A column without a table name is NULL
    when the query has an outer join."""
    name = (column.table or "").lower()
    scope = column.parent
    while scope is not None:
        if isinstance(scope, exp.Select):
            names = outer_null_names(scope)
            if names is ALL_NAMES or (names and (not name or name in names)):
                return True
        scope = scope.parent
    return False


ALL_NAMES = frozenset(["*"])


def outer_null_names(select):
    """The lower-case names of the tables on the NULL side of the outer joins of ``select`` (ALL_NAMES when a
    nested join has no name)."""
    source = select.args.get("from_")
    names = [(source.this.alias_or_name or "").lower()] if source is not None and source.this is not None else []
    out = set()
    for join in select.args.get("joins") or ():
        side = (join.side or "").upper()
        this = join.this
        joined = (this.alias_or_name or "").lower() if this is not None else ""
        outer_apply = isinstance(this, exp.Lateral) and this.args.get("cross_apply") is False
        if side in ("LEFT", "RIGHT", "FULL") or outer_apply:
            if not joined or (side in ("RIGHT", "FULL") and not all(names)):
                return ALL_NAMES
            if side in ("RIGHT", "FULL"):
                out.update(names)
            if side != "RIGHT":
                out.add(joined)
        names.append(joined)
    return out


def concat(parts, rc, rule="X11"):
    """String ``+`` of SQL Server: NULL when an operand is NULL (Oracle ``||`` ignores NULL: a CASE tests the SQL
    Server NULL condition of the operands, NULL_CLASSES; a '' literal is not NULL)."""
    tsql = _concat_type(parts).sql(dialect="tsql")
    if any(null_constant(p) for p in parts):
        return typed_null(rc, tsql)
    if rc.postgres:  # PostgreSQL || reads char(n) as text without its trailing spaces: pad it again
        parts = [_postgres_char_padded(p) for p in parts]
    chain = dpipe([paren(p) if isinstance(p, exp.Binary) and not isinstance(p, exp.DPipe) else p for p in parts])
    if rc.postgres:
        return own(chain, rule, tsql, strict=True)
    condition = null_union([null_condition(part, rc) for part in parts])
    w01(rc, rule)
    if condition is ALWAYS:
        return typed_null(rc, tsql)
    if not condition:
        new = own(chain, rule, tsql, strict=True)
    else:
        new = own(case([(any_of(condition), exp.Null())], chain), rule, tsql, strict=True)
    new.meta["tsql_null_cond"] = [c.copy() for c in condition]  # its SQL Server NULL condition
    return new


def _oracle_char_assigned(value, to):
    """The assignment of a char(n) or nchar(n) value to a varchar(m) or nvarchar(m) column on Oracle: SQL Server drops the
blanks over the length m and raises Msg 2628 for any
    other character there; Oracle's assignment of the CHAR value raised ORA-12899 for the blanks too. m >= n: the
    value itself (Oracle keeps the blanks, as SQL Server); m < n: ``CASE WHEN RTRIM(SUBSTR(v, m + 1)) IS NULL THEN
    SUBSTR(v, 1, m) ELSE v END`` (the column raises for the other characters). None for another value."""
    dtype = sql_type(value)
    width, length = text_length(dtype), text_length(to)
    if dtype is None or dtype.this not in (T.CHAR, T.NCHAR) or not isinstance(width, int) or str_literal(value):
        return None
    if not isinstance(length, int) or length >= width:
        return value
    rest = fn("RTRIM", fn("SUBSTR", value.copy(), num(length + 1)))
    return own(case([(exp.Is(this=rest, expression=exp.Null()), fn("SUBSTR", value.copy(), num(1), num(length)))],
                    value), "X09", to.sql(dialect="tsql"), strict=True)


def _postgres_char_padded(part, width=None):
    """``RPAD(CAST(x AS TEXT), n)`` for a char(n) / nchar(n) value of string + (SQL Server keeps its padding),
    typed varchar(n) / nvarchar(n): the text with its blanks (``width``: the n of a wider char result)."""
    dtype = sql_type(part)
    length = text_length(dtype)
    if str_literal(part) or dtype is None or dtype.this not in (T.CHAR, T.NCHAR) or not isinstance(length, int):
        return part
    length = max(length, width or 0)
    text = exp.Cast(this=part, to=exp.DataType.build("TEXT", dialect="postgres"))
    tsql = ("nvarchar(%d)" if dtype.this == T.NCHAR else "varchar(%d)") % length
    return own(fn("RPAD", text, num(length)), "X11", tsql, strict=True)


def _result_branches(node):
    """The values that a COALESCE / ISNULL, a CASE or an IIF can return."""
    if isinstance(node, exp.Coalesce):
        return [node.this] + list(node.expressions)
    if isinstance(node, exp.Case):
        return [i.args.get("true") for i in node.args.get("ifs") or ()] + [node.args.get("default")]
    if isinstance(node, exp.If):
        return [node.args.get("true"), node.args.get("false")]
    return []


def _oracle_char_padded(part, width, unicode, rc):
    """``CAST(x AS CHAR(n CHAR))`` (``NCHAR(n)``) for a char value shorter than the char(n) result of its CASE,
    COALESCE or IIF: Oracle returns each CHAR branch with its own length (RPAD counts the display width there)."""
    if text_length(sql_type(part)) >= width:
        return part
    tsql = ("nchar(%d)" if unicode else "char(%d)") % width
    return own(cast_to(part, tsql, rc), "X11", tsql, strict=True)


def x11_char_branches(node, rc):
    """X11: a char(n) value that COALESCE, ISNULL, CASE or IIF returns as a varchar keeps its trailing blanks on SQL
    Server (COALESCE(char(10), '') + '|' is 'SKU-1     |'); PostgreSQL computes the result as bpchar or text and drops
    them in ||, in a string function and in its text output: each char(n) branch is padded again
    (``_postgres_char_padded``). When every branch is char, the result is char (nchar when one branch is nchar) of the
    longest length, and SQL Server pads the shorter values to it: PostgreSQL pads each branch to that length, Oracle
    casts the shorter branches to it (``_oracle_char_padded``; Oracle keeps the blanks of a CHAR value but not the
    result length). The WHEN of a CASE (an exp.If in its ``ifs``) is not a result of its own: the CASE pads all its
    branches; an IIF in the ELSE of a CASE is. The node gets the char type (``_precedence_type`` gives it too), so that
    a CASE or IIF inside another one counts
    as a char branch. The comparisons keep their SQL Server meaning through T02 (RTRIM)."""
    if made(node):
        return None
    if isinstance(node, exp.If) and isinstance(node.parent, exp.Case) and node.arg_key == "ifs":
        return None  # a WHEN .. THEN of the CASE: the CASE pads its branches together
    if isinstance(node, exp.Coalesce) and node.args.get("is_null") and sql_type(node.this) is not None \
            and sql_type(node.this).this in (T.CHAR, T.NCHAR):
        return None  # ISNULL(char(n), x) is char(n): the readers pad the whole value (x12_isnull types it)
    branches = [v for v in _result_branches(node) if v is not None and not null_constant(v)]
    chars = [v for v in branches if not str_literal(v) and sql_type(v) is not None
             and sql_type(v).this in (T.CHAR, T.NCHAR) and isinstance(text_length(sql_type(v)), int)]
    if not chars:
        return None
    # all branches char: the result is char of the longest length (SQL Server pads the shorter values to it)
    all_char = len(chars) == len(branches)
    width = max(text_length(sql_type(v)) for v in chars) if all_char else None
    unicode = any(sql_type(v).this == T.NCHAR for v in chars)
    if rc.oracle and not all_char:
        return None
    changed = False
    for value in chars:
        if value.parent is None:
            continue
        if rc.oracle:
            wrap_in_place(value, lambda v: _oracle_char_padded(v, width, unicode, rc))
        else:
            wrap_in_place(value, lambda v: _postgres_char_padded(v, width))
        changed = True
    if all_char:
        set_type(node, build_type(("nchar(%d)" if unicode else "char(%d)") % width))
    if changed:
        rc.applied("X11")
    return None


# PostgreSQL: SQL Server reads a char(n) value with its trailing blanks in a string function, in
# CAST AS varchar and in STRING_AGG (measured on SQL Server 2022: LTRIM(char(7) '  ab') is 'ab   '); PostgreSQL turns
# bpchar into text without them before LTRIM, SUBSTRING, UPPER .. run. The argument is padded again
# (``_postgres_char_padded``). String + pads in ``concat``; CONCAT and CONCAT_WS read the bpchar text with its blanks
# (measured on PostgreSQL 16); RTRIM, TRIM, LEN, DATALENGTH and the comparisons do not depend on them.
CHAR_READERS = (exp.Substring, exp.Left, exp.Right, exp.Reverse, exp.Upper, exp.Lower, exp.Initcap, exp.Replace,
                exp.Stuff, exp.Repeat, exp.Translate, exp.StrPosition, exp.GroupConcat, exp.Trim, exp.Cast,
                exp.TryCast, exp.Convert)


def _char_read_args(node):
    """The arguments of ``node`` that it reads as text with their trailing blanks (see CHAR_READERS)."""
    if isinstance(node, (exp.Cast, exp.TryCast, exp.Convert)):
        value, to, _, _ = cast_parts(node)
        if value is None or to is None or to.this not in TEXT_TYPES or to.this in (T.CHAR, T.NCHAR) \
                or node.meta_get("tsql_cast_src") == "assign":
            return []
        return [value]
    if isinstance(node, exp.Trim):
        return [node.this] if (node.args.get("position") or "").upper() == "LEADING" else []
    if isinstance(node, exp.GroupConcat):
        value = node.this.this if isinstance(node.this, exp.Order) else node.this
        return [value]
    if isinstance(node, exp.StrPosition):
        return [node.this, node.args.get("substr")]
    return [node.this]


def x11_char_reader(node, rc):
    """X11 (PostgreSQL): pad a char(n) argument that ``node`` reads with its blanks (CHAR_READERS)."""
    if made(node):
        return None
    changed = False
    for value in _char_read_args(node):
        if value is None or value.parent is None or str_literal(value):
            continue
        dtype = sql_type(value)
        if dtype is None or dtype.this not in (T.CHAR, T.NCHAR) or not isinstance(text_length(dtype), int):
            continue
        wrap_in_place(value, _postgres_char_padded)
        changed = True
    if changed:
        rc.applied("X11")
    return None


def null_leaves_unique(leaves):
    """The leaves without repeats (the same column twice is one NULL test). The key is the tree itself (SQLGlot
    compares and hashes the structure; an unquoted name in any case is the same column), not its SQL text."""
    seen, unique = set(), []
    for leaf in leaves:
        if leaf not in seen:
            seen.add(leaf)
            unique.append(leaf)
    return unique


def blank_text(node):
    """True for a text that holds only blanks: a literal ('', '   ', N''), also in parentheses or in a CAST to a text
    type. SQL Server converts it to 0 for an int, float or money value (``7 + ''`` is 7) and raises Msg 8114 for a
    decimal (measured on SQL Server 2022); Oracle reads '' as NULL and PostgreSQL raises (invalid input syntax)."""
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, (exp.Cast, exp.TryCast)) and isinstance(node.args.get("to"), exp.DataType) \
            and node.args["to"].this in TEXT_TYPES:
        return blank_text(node.this)
    text = literal_text(node)
    return text is not None and not text.strip(" ")


def blank_number(node, num_kind, num_type, rc, rule):
    """The number that SQL Server makes of the blank text ``node`` for a value of ``num_kind``: 0 for int, float and
    money; a decimal raises Msg 8114 there (R25: the translation would give NULL on Oracle)."""
    if num_kind == "decimal":
        rc.refuse("R25", node=node, detail="a blank text converted to decimal raises Msg 8114 on SQL Server (Error "
                                           "converting data type varchar to numeric)")
    tsql = num_type.sql(dialect="tsql") if num_type is not None else {"money": "money", "float": "float"}.get(
        num_kind, "int")
    return own(num(0), rule, tsql)


def _text_number(node, num_kind, num_type, rc):
    """A text operand of a + run converted to the number type of the run: the conversion owner (``_owner_number``)
    when that type is known, a blank text by ``blank_number``, else ``to_number``."""
    if num_type is None or blank_text(node):
        return to_number(node, num_kind, num_type, rc)
    return _owner_number(node, num_type, rc)


def to_number(node, num_kind, num_type, rc):
    """A text operand converted to the number type of the other operand (T-SQL type precedence). A blank text is the
    number SQL Server makes of it (``blank_number``: 0, or R25 for decimal)."""
    if blank_text(node):
        return blank_number(node, num_kind, num_type, rc, "X11")
    if rc.oracle:
        new = fn("TO_NUMBER", node)
    else:
        text = {"int": "BIGINT" if num_type is not None and num_type.this == T.BIGINT else "INTEGER",
                "decimal": "NUMERIC", "money": "NUMERIC", "float": "DOUBLE PRECISION"}[num_kind]
        new = exp.Cast(this=node, to=exp.DataType.build(text, dialect="postgres"))
    return own(new, "X11", num_type.sql(dialect="tsql") if num_type is not None else None, strict=True)


# -- casts: shared parts ------------------------------------------------------------------------------------------

def cast_parts(node):
    """(value, T-SQL target DataType, safe, style) of CAST, TRY_CAST, CONVERT and TRY_CONVERT."""
    if isinstance(node, exp.Convert):
        to = node.this if isinstance(node.this, exp.DataType) else None
        return node.expression, to, bool(node.args.get("safe")), node.args.get("style")
    if isinstance(node, exp.TryCast):
        return node.this, node.to, True, None
    if isinstance(node, exp.Cast):
        return node.this, node.to, bool(node.args.get("safe")), None
    return None, None, False, None


def int_text_value(text, int_kind):
    """SQL Server CAST(text AS int type) of a literal (``INTEGER_TEXT``): spaces around the number and after the sign
    are ignored, '' and a lone sign are 0; None when SQL Server raises (not an integer, out of range). The digits are
    0 to 9 only and no space is inside them."""
    if not re.fullmatch(INTEGER_TEXT, text):
        return None
    cleaned = text.replace(" ", "")
    digits = cleaned.lstrip("+-")
    value = int(cleaned) if digits else 0
    low, high = INT_RANGES.get(int_kind, INT_RANGES[T.INT])
    return value if low <= value <= high else None


def bit_literal(flag, rc):
    """A bit constant: Oracle 1 / 0 (NUMBER(1)), PostgreSQL TRUE / FALSE (Odoo boolean)."""
    if rc.oracle:
        return own(num(1 if flag else 0), "X15", "bit")
    return own(exp.true() if flag else exp.false(), "X15", "bit")


def bit_text_flag(text):
    """SQL Server CAST(text AS bit) of a literal: True, False, or None when it raises."""
    word = text.strip().upper()
    if word in ("TRUE", "FALSE"):
        return word == "TRUE"
    if re.fullmatch(INTEGER_TEXT, text):
        return bool(re.search(r"[1-9]", text))
    return None


def _pg_late_zero():
    """``0 * PG_BACKEND_PID()``: a zero that PostgreSQL does not fold when it plans the statement (a STABLE
    function). PostgreSQL folds a constant expression in every branch of a CASE at plan time, also in a branch that
    never runs (the PostgreSQL manual, 4.2.14), so the error branch of a constant value raised before the CASE ran:
    a VALUES row, a variable or a literal of a MERGE source or a CTE. The run-time errors of
    this module add it on PostgreSQL."""
    return exp.Mul(this=num(0), expression=fn("PG_BACKEND_PID"))


def raise_text(value, rc, kind_text):
    """A run-time error for a text that SQL Server cannot convert (a value no number or boolean accepts). On
    PostgreSQL the text gets an empty suffix of a STABLE function (``_pg_late_zero``), so the error waits for the
    run time."""
    if rc.oracle:
        return fn("TO_NUMBER", dpipe([lit("x"), value]))
    late = fn("SUBSTR", lit("x"), num(1), _pg_late_zero())
    return exp.Cast(this=dpipe([lit("x"), value, late]), to=exp.DataType.build(kind_text, dialect="postgres"))


def raise_overflow(value, rc, pg_type="INTEGER"):
    """A run-time overflow error where SQL Server raises one (8115, 232, 234): ``CAST(LENGTH(<text of value>) + 10 AS
    NUMBER(1))`` (Oracle ORA-01438, PostgreSQL numeric field overflow: the same error class as SQL Server, which the
    engine checks compare), typed ``pg_type`` on PostgreSQL ("TEXT" for a text branch; Oracle: TO_CHAR for it); on
    PostgreSQL the length gets ``_pg_late_zero``. Its nodes are target SQL, made by X05. The nodes are NULL exactly
    when the value is
    NULL (``tsql_strict``): a NULL test of the guard never reads the error itself (SPACE(2.7) raised ORA-01438)."""
    if kind_of(value) == "text":
        text = value
    else:
        text = own(fn("TO_CHAR", value) if rc.oracle else exp.Cast(this=value, to=exp.DataType.build(
            "TEXT", dialect="postgres")), "X05", strict=True)
    length = exp.Add(this=own(fn("LENGTH", text), "X05", "int", strict=True), expression=num(10))
    if not rc.oracle:
        length = exp.Add(this=length, expression=_pg_late_zero())
    too_big = own(exp.Cast(this=length, to=exp.DataType.build("NUMBER(1)" if rc.oracle else "NUMERIC(1, 0)",
                                                              dialect="oracle" if rc.oracle else "postgres")), "X05",
                  strict=True)
    if rc.oracle:
        return own(fn("TO_CHAR", too_big), "X05", strict=True) if pg_type == "TEXT" else too_big
    return own(exp.Cast(this=too_big, to=exp.DataType.build(pg_type, dialect="postgres")), "X05", strict=True)


def raise_argument(value, rc):
    """A run-time error for an invalid argument (SQL Server 9828, TRANSLATE): ``LN(LENGTH(value) * 0)`` (Oracle
    ORA-01428, PostgreSQL cannot take logarithm of zero), as text."""
    zero = exp.Mul(this=fn("LENGTH", value), expression=num(0))
    if rc.oracle:
        return fn("TO_CHAR", fn("LN", zero))
    return exp.Cast(this=fn("LN", exp.Add(this=zero, expression=_pg_late_zero())),
                    to=exp.DataType.build("TEXT", dialect="postgres"))


def _int_text_cast(s, int_kind, safe, rc):
    """X07 (CAST) and X08 (TRY_CAST) of a text expression to an integer type. The CAST form checks the range of the
    type too: an overflow raises, as the TRY form gives NULL there."""
    cleaned = fn("REPLACE", s.copy(), lit(" "), lit(""))
    low, high = INT_RANGES[int_kind]
    pg_name = {T.BIGINT: "bigint", T.SMALLINT: "smallint", T.TINYINT: "smallint", T.UTINYINT: "smallint"}.get(
        int_kind, "integer")
    if rc.oracle:
        number = fn("TO_NUMBER", cleaned)
        no_digit = exp.Not(this=regex_match(s.copy(), "[0-9]", rc))
        if safe:
            inner = case([(no_digit, num(0)),
                          (exp.Between(this=number.copy(), low=num(low), high=num(high)), number)])
            return case([(exp.and_(is_null(fn("TRIM", s.copy())), not_null(s.copy())), num(0)),
                         (regex_match(s.copy(), INTEGER_TEXT, rc), inner)])
        inner = case([(no_digit, num(0)), (exp.Between(this=number.copy(), low=num(low), high=num(high)),
                                           number.copy())], raise_overflow(number, rc))
        return case([(regex_match(s.copy(), INTEGER_TEXT, rc), inner),
                     (not_null(s.copy()), raise_text(s.copy(), rc, "INTEGER"))])
    target = exp.DataType.build(POSTGRES_INT[int_kind], dialect="postgres")
    number = exp.Cast(this=cleaned, to=target)
    if safe:
        valid = fn("pg_input_is_valid", cleaned.copy(), lit(pg_name))
        if int_kind in (T.TINYINT, T.UTINYINT):
            valid = exp.and_(valid, exp.Between(this=number.copy(), low=num(low), high=num(high)))
        return case([(regex_match(s.copy(), r"^ *[+-]? *$", rc), num(0)),
                     (exp.and_(regex_match(s.copy(), INTEGER_TEXT, rc), valid), number)])
    whens = [(exp.Not(this=regex_match(s.copy(), "[0-9]", rc)), num(0))]
    if int_kind in (T.TINYINT, T.UTINYINT):
        whens.append((exp.Between(this=number.copy(), low=num(low), high=num(high)), number.copy()))
        inner = case(whens, raise_overflow(number, rc, "SMALLINT"))
    else:
        inner = case(whens, number)
    return case([(regex_match(s.copy(), INTEGER_TEXT, rc), inner),
                 (not_null(s.copy()), raise_text(s.copy(), rc, "INTEGER"))])


def _decimal_text_cast(s, p, scale, rc, safe=True):
    """X08 TRY_CAST(text AS decimal(p,s)) (DATES-21 proof form): DECIMAL_TEXT without its spaces, rounded to s, NULL
    over p - s integral digits; a blank text is NULL (only the integer types read it as 0). ``safe`` False: the CAST
    form: the text that DECIMAL_TEXT does not take raises, and the
    target CAST to (p,s) rounds half away from zero and raises its own overflow (Msg 8115 there)."""
    def cleaned():
        return fn("REPLACE", s.copy(), lit(" "), lit(""))
    if not safe:
        if rc.oracle:
            number = exp.Cast(this=fn("TO_NUMBER", cleaned()),
                              to=exp.DataType.build("NUMBER(%d, %d)" % (p, scale), dialect="oracle"))
        else:
            number = exp.Cast(this=cleaned(), to=exp.DataType.build("NUMERIC(%d, %d)" % (p, scale), dialect="postgres"))
        return case([(regex_match(s.copy(), DECIMAL_TEXT, rc), number),
                     (not_null(s.copy()), raise_text(s.copy(), rc, "NUMERIC"))])
    if rc.oracle:
        rounded = fn("ROUND", fn("TO_NUMBER", cleaned()), num(scale))
        inner = case([(compare(exp.LT, fn("ABS", rounded.copy()), exp.Literal.number("1E%d" % (p - scale))),
                       rounded)])
        return case([(regex_match(s.copy(), DECIMAL_TEXT, rc), inner)])
    type_text = "numeric(%d,%d)" % (p, scale)
    valid = fn("pg_input_is_valid", cleaned(), lit(type_text))
    number = exp.Cast(this=cleaned(), to=exp.DataType.build("NUMERIC(%d, %d)" % (p, scale), dialect="postgres"))
    return case([(exp.and_(regex_match(s.copy(), DECIMAL_TEXT, rc), valid), number)])


def _try_set(codes, python=False, oracle=False):
    """The characters ``codes`` for a bracket expression: Python text, Oracle UNISTR text, PostgreSQL ARE escapes
    (each character on its own: a range depends on the collation)."""
    if python:
        return "".join(re.escape(chr(c)) for c in codes)
    if oracle:
        return "".join("\\%04X" % c for c in codes)
    return "".join("\\u%04x" % c for c in codes)


def _try_pattern(template, rc):
    """The pattern ``template`` (W: TRY_WHITE, C: TRY_CURRENCY inside its brackets) as a target text: PostgreSQL one
    literal of ARE escapes; Oracle literals joined with UNISTR (a VARCHAR2 literal of a WE8MSWIN1252 database cannot
    hold U+3000), an NVARCHAR2 pattern that ``_try_match`` compares with a source in the national character set."""
    sets = {"W": TRY_WHITE, "C": TRY_CURRENCY}
    if not rc.oracle:
        return lit(re.sub(r"\[([WC])\]", lambda m: "[%s]" % _try_set(sets[m.group(1)]), template))
    parts = []
    for i, piece in enumerate(re.split(r"\[([WC])\]", template)):
        if i % 2:
            parts.extend([lit("["), fn("UNISTR", lit(_try_set(sets[piece], oracle=True))), lit("]")])
        elif piece:
            parts.append(lit(piece))
    merged = []
    for part in parts:  # join the neighbouring plain literals
        if merged and isinstance(merged[-1], exp.Literal) and isinstance(part, exp.Literal):
            merged[-1] = lit(merged[-1].name + part.name)
        else:
            merged.append(part)
    return dpipe(merged)


NCHAR_LIMIT = 2000


def _try_match(value, template, rc):
    """``value`` matches the TRY pattern ``template`` (Oracle ``REGEXP_LIKE``, PostgreSQL ``~``).

    Oracle converts the pattern of REGEXP_LIKE to the data type of the
    source, so with a VARCHAR2 source the UNISTR sets of the pattern became the database character set (WE8MSWIN1252:
    U+20A7 is 'P', the unmapped currency and white characters are the replacement character), and '¿5' or 'P5' read
    as 5 where SQL Server raises Msg 235 or 8114 (or gives NULL). The source is compared in the national character
    set: ``REGEXP_LIKE(TO_NCHAR(value), ..)``, ``TO_NCLOB`` for a max or text type and for a declared length above
    ``NCHAR_LIMIT`` (an NVARCHAR2 of STANDARD holds 2000 characters; a WE8MSWIN1252 text converts to AL16UTF16 without
    loss, so those characters stay themselves and do not match). Every source is converted: a catalogue gives
    nvarchar to VARCHAR2 columns too, and the conversion of an NVARCHAR2 value changes nothing."""
    pattern = _try_pattern(template, rc)
    if rc.oracle:
        dtype = sql_type(value)
        length = text_length(dtype) if dtype is not None else None
        wide = dtype is not None and (dtype.this == T.TEXT or length == "max"
                                      or (isinstance(length, int) and length > NCHAR_LIMIT))
        return fn("REGEXP_LIKE", fn("TO_NCLOB" if wide else "TO_NCHAR", value), pattern)
    node = exp.RegexpLike(this=value, expression=pattern)
    node.meta["tsql_raw"] = True
    node.meta["tsql_made"] = "cmp"
    return node


def _python_try(template):
    sets = {"W": TRY_WHITE, "C": TRY_CURRENCY}
    return re.compile(re.sub(r"\[([WC])\]", lambda m: "[%s]" % _try_set(sets[m.group(1)], python=True), template))


FLOAT_TRY_RE = _python_try(FLOAT_TRY_TEXT)
MONEY_TRY_RE = _python_try(MONEY_TRY_TEXT)
TRY_LEAD_WHITE = "".join(chr(c) for c in TRY_WHITE)


def _const_text(node):
    """The text of a string literal, also of CAST(literal AS varchar(n)) (cut to n, as SQL Server cuts it); else
    None. A constant must fold: PostgreSQL evaluates CAST(constant AS DOUBLE PRECISION) at plan time, also in a CASE
    branch that the row never takes."""
    text = literal_text(node)
    if text is not None:
        return text
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, (exp.Cast, exp.TryCast)) and isinstance(node.args.get("to"), exp.DataType) \
            and node.args["to"].this in (T.VARCHAR, T.NVARCHAR) and literal_text(node.this) is not None:
        length = text_length(node.args["to"])
        text = literal_text(node.this)
        return text if length in (None, "max") else text[:length]
    return None


def _float_text_value(text, real):
    """SQL Server TRY_CAST(text AS float | real) of a literal: ("number", cleaned text), ("zero", None) or ("null",
    None)."""
    if not text.strip(" "):
        return "zero", None
    if not FLOAT_TRY_RE.match(text):
        return "null", None
    cleaned = text.lstrip(TRY_LEAD_WHITE).rstrip(" ").replace("d", "e").replace("D", "e")
    value = float(cleaned)
    if value in (float("inf"), float("-inf")):
        return "null", None
    if real:
        import struct
        try:
            value = struct.unpack("f", struct.pack("f", value))[0]  # rounds to the nearest real
        except OverflowError:
            return "null", None
        if value in (float("inf"), float("-inf")):
            return "null", None
        if value == 0:
            return "zero", None
    elif abs(value) < float(DBL_MIN):
        return "zero", None
    return "number", cleaned


def _float_text_cast(s, real, rc, safe=True):
    """X08 TRY_CAST(text AS float | real) of a column: FLOAT_TRY_TEXT; blanks are 0; a float overflow is NULL and a
    float below DBL_MIN is 0 (a real keeps its subnormal values). Oracle: TO_BINARY_DOUBLE / TO_BINARY_FLOAT of the
    text without its white space and with e for d, NULL when it is infinite; PostgreSQL: the CAST when
    pg_input_is_valid, else 0 for a value below 1 (an underflow) and NULL for an overflow. ``safe`` False: the CAST
    form: every NULL exit raises (a text that FLOAT_TRY_TEXT does not take: raise_text; an overflow: raise_overflow)."""
    lead = _try_pattern(r"^[W]+", rc)
    stripped = fn("REGEXP_REPLACE", s.copy(), lead, lit(""))

    def cleaned():
        return fn("TRANSLATE", stripped.copy(), lit("dD"), lit("ee"))
    blank = regex_match(s.copy(), r"^ *$", rc)
    tsql = "real" if real else "float"
    pg_type = "REAL" if real else "DOUBLE PRECISION"
    if rc.oracle:
        def number():  # typed: M08 refuses a comparison of a write whose operands have no type (R19)
            return own(fn("TO_BINARY_FLOAT" if real else "TO_BINARY_DOUBLE", cleaned()), "X08", tsql)
        whens = [(exp.Is(this=number(), expression=exp.Var(this="INFINITE")),
                  exp.Null() if safe else raise_overflow(number(), rc))]
        if not real:
            whens.append((compare(exp.LT, own(fn("ABS", number()), "X08", tsql),
                                  own(fn("TO_BINARY_DOUBLE", lit(DBL_MIN)), "X08", tsql)), num(0)))
        inner = case(whens, number())
    else:
        def number():
            return exp.Cast(this=cleaned(), to=exp.DataType.build(pg_type, dialect="postgres"))
        value = number()
        if not real:
            tiny = exp.Cast(this=num(DBL_MIN), to=exp.DataType.build("DOUBLE PRECISION", dialect="postgres"))
            value = case([(compare(exp.LT, fn("ABS", number()), tiny), num(0))], number())
        numeric = exp.Cast(this=cleaned(), to=exp.DataType.build("NUMERIC", dialect="postgres"))
        overflow = None if safe else raise_overflow(numeric.copy(), rc, pg_type)
        inner = case([(fn("pg_input_is_valid", cleaned(), lit("real" if real else "double precision")), value),
                      (fn("pg_input_is_valid", cleaned(), lit("numeric")),
                       case([(compare(exp.LT, fn("ABS", numeric), num(1)), num(0))], overflow)),
                      (regex_match(cleaned(), "[eE]-", rc), num(0))],
                     None if safe else raise_text(s.copy(), rc, pg_type))
    whens = [(blank, num(0)), (_try_match(s.copy(), FLOAT_TRY_TEXT, rc), inner)]
    if not safe:
        whens.append((not_null(s.copy()), raise_text(s.copy(), rc, "INTEGER" if rc.oracle else pg_type)))
    return case(whens)


MONEY_ZERO = Decimal("0.0000")
"""The money value of a text without a digit ('', '   ', '$'): 0 with the 4 decimals of money (finish 1c, the class
cells of the read-CAST matrix: PostgreSQL showed 0 where SQL Server shows 0.0000)."""


def _money_text_value(text, to):
    """SQL Server TRY_CAST(text AS money | smallmoney) of a literal: the Decimal, or None."""
    _, low, high = MONEY_TRY_RANGE[to]
    if not MONEY_TRY_RE.match(text):
        return None
    digits = re.sub(r"[^0-9.-]", "", text)
    if not re.search(r"[0-9]", digits):
        return MONEY_ZERO
    value = Decimal(digits).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    return value if low <= value <= high else None


def _money_text_cast(s, to, rc, safe=True):
    """X08 TRY_CAST(text AS money | smallmoney) of a column: MONEY_TRY_TEXT; the digits, the point and the sign
    of the text as a number, rounded half away from zero to 4 decimals; NULL outside the range; 0.0000 without a digit.
    ``safe`` False: the CAST form: a text
    that MONEY_TRY_TEXT does not take raises, and so does a value outside the range."""
    tsql, low, high = MONEY_TRY_RANGE[to]
    half = Decimal("0.00005")

    def number():
        if rc.oracle:
            return own(fn("TO_NUMBER", fn("REGEXP_REPLACE", s.copy(), lit("[^0-9.-]"), lit(""))), "X08",
                       "decimal(38,10)")
        return own(exp.Cast(this=fn("REGEXP_REPLACE", s.copy(), lit("[^0-9.-]"), lit(""), lit("g")),
                            to=exp.DataType.build("NUMERIC", dialect="postgres")), "X08", "decimal(38,10)")
    in_range = exp.and_(compare(exp.GT, number(), num(low - half)), compare(exp.LT, number(), num(high + half)))
    overflow = None if safe else raise_overflow(number(), rc, "NUMERIC")
    digits = case([(regex_match(s.copy(), "[0-9]", rc), case([(in_range, cast_to(number(), tsql, rc))], overflow))],
                  num(MONEY_ZERO))
    whens = [(_try_match(s.copy(), MONEY_TRY_TEXT, rc), digits)]
    if not safe:
        whens.append((not_null(s.copy()), raise_text(s.copy(), rc, "NUMERIC")))
    return case(whens)


# -- X01, X02: division -------------------------------------------------------------------------------------------

def x01_int_division(node, rc):
    """X01 (Oracle): int / int truncates toward zero in T-SQL (7 / 2 = 3, -7 / 2 = -3): ``TRUNC(a / b)``.
    PostgreSQL integer division already truncates."""
    if made(node) or kind_of(node.expression) != "int" or kind_of(node.this) != "int":
        return None
    tsql = _arith_type(node).sql(dialect="tsql")
    inner = exp.Div(this=node.this, expression=node.expression)  # untyped: TRUNC does the truncation
    return own(fn("TRUNC", inner), "X01", tsql, strict=True)


SEQUENCE_ARITH_DETAIL = ("the %s of NEXT VALUE FOR %s: SQL Server types it from the declared type of the sequence "
                         "(an integer or a decimal division, the scale of the result), which the catalogue does not "
                         "hold (write CAST(NEXT VALUE FOR %s AS <its type>))")


def _sequence_operand(operand, rc):
    """(NEXT VALUE FOR, bare) in the arithmetic operand ``operand`` (not under a CAST or CONVERT) whose sequence has
    no declared type in the catalogue (``sequence_type``; a write types it bigint for its range guard only,
    ``tsql_seq_assumed``): bare when the operand is that NEXT VALUE FOR itself; None otherwise."""
    stack = [operand]
    while stack:
        node = stack.pop()
        if isinstance(node, CASTS):
            continue
        if isinstance(node, exp.NextValueFor):
            if sequence_type(node, rc) is None:
                return node, _bare(operand) is node
            continue
        stack.extend(node.iter_expressions())
    return None


def x02_sequence_scale(node, rc):
    """The arithmetic form of NEXT VALUE FOR of a sequence whose declared type the catalogue does not hold, as an operand of / or of * + - next to a
    decimal or money value. SQL Server types the sequence value with its declared type (tinyint .. bigint,
    decimal(p,0)): ``1.0 / NEXT VALUE FOR s`` has the scale of its precision (a write typed it bigint: 21 decimals
    where an int sequence gives 12), ``NEXT VALUE FOR s / 2`` is an integer division for an integer type (a read left
    both to the target, which has no type for it), and the 38-digit reduction of * + - depends on the precision.
    R25 for a division, and for * + - when the result scale differs over the candidate types of ``SEQUENCE_TYPES``
   ; None
    otherwise (the X01 and X02 rules then decide)."""
    if made(node) or isinstance(node, exp.Mod):
        return None
    operands = (node.this, node.expression)
    for index, operand in enumerate(operands):
        found = _sequence_operand(operand, rc)
        if found is None:
            continue
        sequence, bare = found
        if not isinstance(node, exp.Div):
            other = operands[1 - index]
            other_type = sql_type(other)
            if _kind_from(other, other_type) not in ("decimal", "money"):
                continue
            other_ps = num_ps(other, other_type)
            if bare and other_ps is not None:
                op = OPS[type(node)]
                scales = {decimal_result(op, *((ps_of(build_type(c)), other_ps) if index == 0 else
                                               (other_ps, ps_of(build_type(c)))))[1] for c in SEQUENCE_TYPES}
                if len(scales) == 1:
                    continue
        name = _sequence_name(sequence)
        rc.refuse("R25", node=sequence, detail=SEQUENCE_ARITH_DETAIL % (
            {exp.Add: "sum", exp.Sub: "difference", exp.Mul: "product", exp.Div: "quotient"}[type(node)], name, name))
    return None


def x02_decimal_division(node, rc):
    """X02: decimal division truncates the quotient at the SQL Server result scale s (FUNCS-32): Oracle
    ``TRUNC(a / b, s)``, PostgreSQL ``DIV(a * 10^s, b) * 10^-s`` (exact). money / int and money / money keep 4
    decimals (SELECT-23)."""
    if made(node):
        return None
    a, b = node.this, node.expression
    tb = sql_type(b)
    kb = _kind_from(b, tb)
    if kb not in ("int", "decimal", "money"):
        return None
    ta = sql_type(a)
    ka = _kind_from(a, ta)
    kinds = {ka, kb}
    if not kinds <= {"int", "decimal", "money"} or kinds == {"int"}:
        return None
    if "decimal" in kinds:
        p, scale = decimal_result("div", num_ps(a, ta), num_ps(b, tb))
        tsql = "decimal(%d,%d)" % (p, scale)
    else:
        scale, tsql = 4, "money"
    if rc.oracle:
        return _decimal_cap(node, own(fn("TRUNC", exp.Div(this=a, expression=b), num(scale)), "X02", tsql,
                                      strict=True), rc)
    left = a
    if ka == "int":  # also a literal: 3600 * 1000000 overflows int4
        left = exp.Cast(this=a, to=exp.DataType.build("NUMERIC", dialect="postgres"))
    if scale == 0:
        return _decimal_cap(node, own(fn("DIV", left, b), "X02", tsql, strict=True), rc)
    scaled = exp.Mul(this=paren(left), expression=exp.Literal.number("1" + "0" * scale))
    unit = exp.Literal.number("0." + "0" * (scale - 1) + "1")
    return _decimal_cap(node, own(exp.Mul(this=fn("DIV", scaled, b), expression=unit), "X02", tsql, strict=True), rc)


def x02_decimal_scale(node, rc):
    """X02: past 38 digits SQL Server reduces the result scale of decimal * + - (``decimal_result``: 6 decimals when
    the integral part needs 32 digits or more) and rounds the value there; the targets keep every digit (12.3456 *
    12.3456 as numeric(28,10) * numeric(28,10) is 152.413839 on SQL Server): ``ROUND(a op b, s)`` (half away from
    zero on both targets, as SQL Server rounds)."""
    if made(node):
        return None
    a, b = node.this, node.expression
    tb = sql_type(b)
    kb = _kind_from(b, tb)
    if kb not in ("int", "decimal", "money"):
        return None
    ta = sql_type(a)
    kinds = {_kind_from(a, ta), kb}
    if "decimal" not in kinds or not kinds <= {"int", "decimal", "money"}:
        return None
    pa, pb = num_ps(a, ta), num_ps(b, tb)
    if pa is None or pb is None:
        return None
    op = OPS[type(node)]
    p, s = decimal_result(op, pa, pb)
    if s >= (pa[1] + pb[1] if op == "mul" else max(pa[1], pb[1])):
        return None
    return _decimal_cap(node, own(fn("ROUND", type(node)(this=a, expression=b), num(s)), "X02", "decimal(%d,%d)" % (
        p, s), strict=True), rc)


DECIMAL_CAP_STEPS = (exp.Add, exp.Sub, exp.Mul, exp.Div)


def _decimal_step_types(node):
    """((p1, s1), (p2, s2)) of the operands of the decimal step ``node`` (+ - * / with a decimal operand and int,
    decimal or money operands), else None."""
    a, b = node.this, node.expression
    ta, tb = sql_type(a), sql_type(b)
    kinds = {_kind_from(a, ta), _kind_from(b, tb)}
    if "decimal" not in kinds or not kinds <= {"int", "decimal", "money"}:
        return None
    pa, pb = num_ps(a, ta), num_ps(b, tb)
    return None if pa is None or pb is None else (pa, pb)


def _capped_top(node):
    """(p, s) of the decimal step ``node`` when it is the top of a maximal chain of decimal steps (its parent,
    through parentheses, is no decimal step) and SQL Server caps its result type (``decimal_capped``), else None."""
    parent = node.parent
    while isinstance(parent, exp.Paren):
        parent = parent.parent
    if isinstance(parent, DECIMAL_CAP_STEPS) and _decimal_step_types(parent) is not None:
        return None
    types = _decimal_step_types(node)
    if types is None or not decimal_capped(OPS[type(node)], *types):
        return None
    return decimal_result(OPS[type(node)], *types)


def _decimal_cap(node, out, rc):
    """``out`` (the translation of the decimal step ``node``) in one CAST to the SQL Server result type when
    ``_capped_top`` gives one (``x02_decimal_cap``), else ``out``."""
    capped = _capped_top(node)
    if capped is None:
        return out
    tsql = "decimal(%d,%d)" % capped
    return own(cast_to(out, tsql, rc), "X02", tsql, strict=True)


def x02_decimal_cap(node, rc):
    """X02: SQL Server computes each decimal + - * / step in its result type and
    raises Msg 8115 where the value passes it; past 38 digits that type is capped (``decimal_capped``: decimal(38,37)
    + decimal(38,37) is decimal(38,37), so 9.5 + 0.5 raises, and 9.5 + 1 too, the literal 1 being decimal(1,0);
    99999999999999999999 * 99999999999999999999 of decimal(20,0) and 1E32 / 1 of decimal(38,0) raise too), and the
    targets kept the exact value. One CAST to the SQL Server result type decimal(38, s) at the top of each maximal
    chain of such steps (``_capped_top``): the chain is evaluated once, and the target raises its overflow error
    (numeric field overflow, ORA-01438) where SQL Server raises. ``x02_decimal_division`` and ``x02_decimal_scale``
    put their TRUNC, DIV or ROUND inside that CAST (``_decimal_cap``); this rule wraps a step that they leave as it
    is. A step inside the chain that passes its type while a later step brings the value back is not seen (a known
    difference)."""
    if made(node) or _capped_top(node) is None:
        return None
    return _decimal_cap(node, type(node)(this=node.this, expression=node.expression), rc)


def _money_operand(node):
    """True for a money value: its T-SQL type, or a money literal of the text ($2.5: B08 marks it tsql_money)."""
    bare = node
    while isinstance(bare, (exp.Paren, exp.Neg)):
        bare = bare.this
    return kind_of(node) == "money" or (isinstance(bare, exp.Literal) and bool(bare.meta_get("tsql_money")))


def x02_money_product(node, rc):
    """X02: money * money is money in T-SQL, rounded half away from zero to 4 decimals ($1.0001 * $1.5555 is 1.5557,
    measured on SQL Server 2022; each * of a chain rounds); the targets keep every digit (1.55565555): ``ROUND(a * b,
    4)``. money * int needs no rounding; money * decimal is decimal (X02 scale) and money * float is float."""
    if made(node) or not (_money_operand(node.this) and _money_operand(node.expression)):
        return None
    small = all(sql_type(n) is not None and sql_type(n).this == T.SMALLMONEY for n in (node.this, node.expression))
    tsql = "smallmoney" if small else "money"
    return own(fn("ROUND", exp.Mul(this=node.this, expression=node.expression), num(4)), "X02", tsql, strict=True)


# -- X30: GREATEST, LEAST -----------------------------------------------------------------------------------------

def x30_greatest_least(node, rc):
    """X30:
    SQL Server 2022 ignores a NULL argument (the result is NULL only when every argument is NULL), compares text
    arguments by their collation (case-insensitive, trailing blanks ignored) and converts every argument to the type
    of highest precedence. Oracle gives NULL when one argument is NULL and converts a date or time argument to the
    type of the first one; neither target compares text as SQL Server does. A text argument is refused on both
    targets (R25), and so are date or time arguments of different types on Oracle. On Oracle each argument then
    becomes ``COALESCE(it, the other arguments)``, so a NULL takes the value of another argument and the result is
    NULL only when all are NULL. Documented semantics, not measured."""
    if made(node):
        return None
    args = [node.this] + list(node.expressions or ())
    types = [sql_type(a) for a in args]
    kinds = [_kind_from(a, t) for a, t in zip(args, types)]
    name = "GREATEST" if isinstance(node, exp.Greatest) else "LEAST"
    if "text" in kinds:
        rc.refuse("R25", node=node, detail="%s of a text value: SQL Server compares text by its collation "
                  "(case-insensitive, trailing blanks ignored), the targets compare it as stored (CAST the "
                  "arguments to a number or a date type, or use CASE)" % name)
    if not rc.oracle or len(args) < 2:
        return None
    dated = {t.sql(dialect="tsql") for t, k in zip(types, kinds) if k in ("date", "time") and t is not None}
    if len(dated) > 1:
        rc.refuse("R25", node=node, detail="%s of date or time values of the types %s: Oracle converts every "
                  "argument to the type of the first one, SQL Server to the type of highest precedence (CAST the "
                  "arguments to one type)" % (name, ", ".join(sorted(dated))))
    parts = [exp.Coalesce(this=arg.copy(), expressions=[o.copy() for j, o in enumerate(args) if j != i])
             for i, arg in enumerate(args)]
    new = type(node)(this=parts[0], expressions=parts[1:])
    return own(new, "X30", sql_type(node), strict=False)


# -- X03, X04: AVG ------------------------------------------------------------------------------------------------

def under_trunc(node):
    """True when ``node`` is the argument of a TRUNC that another rule wrote around it (the core's V01 truncates AVG
    and POWER of an integer in a variable value): no CAST AS INT on PostgreSQL there, because TRUNC of an integer is
    double precision on PostgreSQL (ROUND(double precision, n) does not exist)."""
    parent = node.parent
    return isinstance(parent, exp.Anonymous) and (parent.name or "").upper() == "TRUNC"


def avg_scale(arg_type):
    """X03/X04: the TRUNC scale of AVG(x) for the T-SQL type of x: 0 for an integer type, max(s, 6) for
    decimal(p,s), 4 for money; None when SQL Server does not truncate (float) or the type is unknown."""
    k = kind(arg_type)
    if k == "int":
        return 0
    if k == "decimal":
        return max(ps_of(arg_type)[1], 6)
    if k == "money":
        return 4
    return None


def _avg_target(node):
    """The AVG node that ``node`` stands for (an AVG, or a window over AVG), or None."""
    if isinstance(node, exp.Window):
        avg = node.this
        return avg if isinstance(avg, exp.Avg) and not made(avg) else None
    if isinstance(node.parent, exp.Window) and node.arg_key == "this":
        return None  # the window is rewritten as a whole: TRUNC(AVG(x) OVER (..))
    return node


def _avg_rule(rule_id, kinds):
    def avg_truncates(node, rc):
        """X03 AVG(int) returns int truncated (TRUNC(AVG(x)), also DISTINCT and OVER); X04 AVG(decimal(p,s)) is
        decimal(38, max(s,6)) truncated, AVG(money) 4 decimals truncated. An AVG inside PIVOT is left to Q18."""
        if made(node):
            return None
        avg = _avg_target(node)
        if avg is None or avg.find_ancestor(exp.Pivot) is not None:
            return None
        arg_type = sql_type(_agg_arg(avg))
        if kind(arg_type) not in kinds:
            return None
        scale = avg_scale(arg_type)
        tsql = sql_type(avg).sql(dialect="tsql")
        trunc = fn("TRUNC", node.copy(), num(scale) if scale else None)
        if rc.postgres and kind(arg_type) == "int" and not under_trunc(node):
            trunc = cast_to(trunc, tsql, rc)  # TRUNC(AVG(int)) is numeric there: an int / 2 divides as int
        return own(trunc, rule_id, tsql, strict=True)
    return avg_truncates


x03_avg_int_base = _avg_rule("X03", ("int",))
# SUM and AVG of these add in int (8115 over 2^31), of bigint in bigint (8115 over 2^63)
INT_SUM_TYPES = (T.INT, T.SMALLINT, T.TINYINT, T.UTINYINT, T.BIGINT)


def _int_sum_guard(value, total, rc, arg_type=None):
    """``CASE WHEN SUM(x) BETWEEN -2^31 AND 2^31 - 1 THEN value WHEN SUM(x) IS NOT NULL THEN <error> END``: SQL Server
    adds an int, smallint or tinyint SUM and AVG in int and raises 8115 over its range (the targets add in NUMBER /
    bigint); a bigint SUM and AVG (``arg_type`` BIGINT) in bigint, with its range (the targets add in NUMBER /
    numeric)."""
    big = arg_type == T.BIGINT
    low, high = INT_RANGES[T.BIGINT if big else T.INT]
    return case([(exp.Between(this=total.copy(), low=num(low), high=num(high)), value),
                 (not_null(total.copy()), raise_overflow(total.copy(), rc, "BIGINT" if big else "INTEGER"))])


int_sum_guard = _int_sum_guard  # the interface for Q18 (a SUM / AVG of int inside PIVOT)


def _int_sum_of(avg_or_sum):
    """The SUM node (a copy, also with DISTINCT and OVER) that SQL Server adds for SUM / AVG(x)."""
    node = avg_or_sum
    agg = node.this if isinstance(node, exp.Window) else node
    total = exp.Sum(this=agg.this.copy())
    if isinstance(node, exp.Window):
        window = node.copy()
        window.set("this", total)
        return window
    return total


def x03_sum_int(node, rc):
    """X03 (overflow): SUM(int | smallint | tinyint) [OVER (..)] raises 8115 over the int range, SUM(bigint) over the
    bigint range (_int_sum_guard). A SUM inside PIVOT is left to Q18."""
    if made(node):
        return None
    agg = node.this if isinstance(node, exp.Window) else node
    if not isinstance(agg, exp.Sum) or made(agg) or (isinstance(node.parent, exp.Window) and node.arg_key == "this"):
        return None
    if agg.find_ancestor(exp.Pivot) is not None:
        return None  # PIVOT needs a bare aggregate (Oracle ORA-56902): Q18 owns the cells (as for AVG)
    arg_type = sql_type(_agg_arg(agg))
    if kind(arg_type) != "int" or arg_type.this not in INT_SUM_TYPES:
        return None
    return own(_int_sum_guard(node.copy(), _int_sum_of(node), rc, arg_type.this), "X03",
               "bigint" if arg_type.this == T.BIGINT else "int", strict=True)


def x03_avg_int(node, rc):
    """X03: AVG(int) truncates (x03_avg_int_base) and raises 8115 when its int SUM overflows."""
    new = x03_avg_int_base(node, rc)
    if new is None:
        return None
    avg = _avg_target(node)
    arg_type = sql_type(_agg_arg(avg))
    if arg_type is None or arg_type.this not in INT_SUM_TYPES:
        return new
    return own(_int_sum_guard(new, _int_sum_of(node), rc, arg_type.this), "X03", sql_type(avg).sql(dialect="tsql"),
               strict=True)
x04_avg_decimal = _avg_rule("X04", ("decimal", "money"))


# -- the target finalizer -----------------------------------

FINAL_NUMBERS = ("tinyint", "smallint", "int", "bigint", "decimal", "money", "smallmoney", "bit", "real", "float")
FINAL_DAYS = ("datetime", "smalldatetime")
FINAL_TEXTS = ("char", "nchar", "varchar", "nvarchar")
FINAL_TARGETS = FINAL_NUMBERS + FINAL_DAYS + FINAL_TEXTS + ("uniqueidentifier",)
FINAL_NAMES = {T.TINYINT: "tinyint", T.UTINYINT: "tinyint", T.SMALLINT: "smallint", T.INT: "int", T.BIGINT: "bigint",
               T.DECIMAL: "decimal", T.MONEY: "money", T.SMALLMONEY: "smallmoney", T.BIT: "bit", T.BOOLEAN: "bit",
               T.DOUBLE: "float", T.DATETIME: "datetime", T.SMALLDATETIME: "smalldatetime", T.CHAR: "char",
               T.NCHAR: "nchar", T.VARCHAR: "varchar", T.NVARCHAR: "nvarchar", T.TEXT: "varchar",
               T.UUID: "uniqueidentifier", T.DATE: "date", T.DATETIME2: "datetime2", T.TIMESTAMP: "datetime2",
               T.TIMESTAMPTZ: "datetimeoffset", T.TIME: "time"}
FINAL_PG_TYPES = {"tinyint": "SMALLINT", "smallint": "SMALLINT", "int": "INTEGER", "bigint": "BIGINT",
                  "decimal": "NUMERIC", "money": "NUMERIC", "smallmoney": "NUMERIC", "real": "REAL",
                  "float": "DOUBLE PRECISION"}
REAL_OVERFLOW = "3.4028235677973366E38"
REAL_UNDERFLOW = "7.006492321624085E-46"
DAY_FLOAT_TINY = "1.4901161193847656E-8"
DAY_FLOAT_BIG = 4194304
DAY_DECIMAL_DIGITS = 34
FINAL_TEXT_FAMILIES = {"int": "int", "decimal": "decimal", "money": "money", "float": "float", "bit": "bit",
                       "text": "text", "date": "datetime", "uuid": "uniqueidentifier"}
FINAL_REAL_TINY = (
    ("SELECT CONVERT(varchar(40), CAST(1E-50 AS real), 3), CONVERT(varchar(40), CAST(-1E-50 AS real), 3), "
     "CONVERT(varchar(40), CAST(1E-45 AS real), 3), CONVERT(varchar(40), TRY_CAST(1E39 AS real), 3)",
     "'0.0000000000000000e+000', '-0.0000000000000000e+000', '1.4012984643248171e-045', NULL"),
    ("SELECT CONVERT(varchar(40), CAST(1E39 AS real), 3)", "Msg 232: Arithmetic overflow error for type real"),
)


def final_name(dtype):
    """The finalizer name of a T-SQL type (``FINAL_TARGETS``, or a date family: date, datetime2, datetimeoffset,
    time): real for a float of at most 24 bits; None for another type."""
    if dtype is None:
        return None
    if dtype.this == T.FLOAT:
        params = [p for p in type_params(dtype) if isinstance(p, int)]
        return "real" if params and params[0] <= 24 else "float"
    return FINAL_NAMES.get(dtype.this)


def final_family(dtype):
    """The source family of the facts (``tsql_facts``) of a T-SQL type: int (tinyint, smallint, int), bigint,
    decimal, money, smallmoney, float, real, bit, text, uniqueidentifier, or a date family; None when unknown."""
    name = final_name(dtype)
    if name in ("tinyint", "smallint"):
        return "int"
    if name in FINAL_TEXTS:
        return "text"
    return name


def final_target(to):
    """The facts target text of a target type (``tsql_facts.final``, ``tsql_facts.text_final``): "tinyint",
    "decimal(18,0)" (a decimal without a precision), "money", "real", "datetime", "char(30)" (a text type without a
    length); None for a type outside ``FINAL_TARGETS``."""
    name = final_name(to)
    if name not in FINAL_TARGETS:
        return None
    if name == "decimal":
        p, scale = ps_of(to) or (18, 0)
        return "decimal(%d,%d)" % (p, scale)
    if name in FINAL_TEXTS:
        length = text_length(to)
        return "%s(%s)" % (name, 30 if length is None else length)
    return name


def finalize(value, to, rc, safe=False, family=None, text=None, kind_text=None, checked=False, node=None,
             rounded=None, rule="X05", fold=True):
    """The target finalizer of the T-SQL translator: every
    conversion owner of a listed target type (``FINAL_TARGETS``: tinyint, smallint, int, bigint, decimal(p,s),
    money, smallmoney, bit, real, float, datetime, smalldatetime, char(n), nchar(n), varchar(n), nvarchar(n),
    uniqueidentifier) builds the rounding and the range guard of its result here, from the facts of
    ``tsql_facts`` (``final``: the rounding, its step, the range, the error of each side, "round, then check";
    ``grid_bounds``; ``text_final``; ``UUID_TEXT``). ``value`` is the source value, ``to`` the target type,
    ``family`` the facts family of the source (``final_family`` of its type by default); ``safe`` is TRY_CAST and
    TRY_CONVERT: NULL where SQL Server raises; ``node`` the cast (the position of a refusal); ``rule`` the rule id
    of a folded text constant; ``fold`` False for the value of a variable (``tsql_v01_value``: V01 converted it
    already, and its node keeps the type of the variable), which takes the run-time path. The result is the lowered
    node, or None when the target CAST of the cast node is final (a decimal target of an exact source: the target
    CAST rounds half away from zero at the scale and raises its overflow, as SQL Server).

    * A number target of a number family (``_final_number``): a literal folds through ``tsql_facts.source_value``
      and ``tsql_facts.convert`` (a float literal is its binary64 value: CAST(1.00105E0 AS smallmoney) is 1.0010); a
      value out of the range raises at run time (``raise_overflow``) or is NULL (TRY). A run-time value is rounded
      as the plan says (TRUNC, the exact binary round of a float, the target CAST) and checked against the range of
      the plan (``checked``: a V01 range guard checked it already).
    * datetime and smalldatetime of a number family (``_final_days``, the run time of D21): the day number rounded
      half away from zero to a whole tick of 1/300 s or a whole minute in exact NUMERIC / NUMBER integers, the range
      check on that count (Msg 8115), then the datetime of the count.
    * A text target (``_final_text``): ``text`` is the SQL Server text of the value of the kind ``kind_text``
      (``to_text``); a text longer than n is cut, '*' or the error of the facts (TRY: NULL); char(n) and nchar(n)
      pad to n (money right-justified).
    * uniqueidentifier (``_final_uuid``): the uniqueidentifier that SQL Server reads from a text literal (the guid
      of its first 36 characters, or in braces; the rest is ignored), or None when it is no guid.
    * datetime and smalldatetime of a date or text family (D14, D17, D22: ``tsql_dates.grid_guard``): the range of
      the facts around ``rounded`` (the grid rounding of the D rule): the pieces of a CASE; for a text (D17) the
      condition of its window.
    * An int or decimal target of a constant text ``text`` (X07, X08, the text path of x00_decimal_cast;
      ``_final_text_number``): the value of the SQL Server text grammar in the range of the facts model, NULL (TRY)
      or the refusal with the SQL Server message outside it, None for a text that is not of the grammar (the owner
      raises or gives NULL as before)."""
    name = final_name(to)
    family = family or final_family(sql_type(value) if value is not None else None)
    if name in FINAL_TEXTS:
        return _final_text(text, kind_text, sql_type(value) if value is not None else None, to, rc, safe)
    if name == "uniqueidentifier":
        return _final_uuid(text)
    if name in FINAL_DAYS and family not in tsql_facts.NUMBER_FAMILIES:
        from . import tsql_dates
        return tsql_dates.grid_guard(value, name, family, rc, safe, rounded)
    if name in FINAL_DAYS:
        return _final_days(value, to, name, family, rc, safe, node)
    if name in FINAL_NUMBERS and family == "text":
        return _final_text_number(to, name, text, rc, safe, node, rule)
    if name in FINAL_NUMBERS:
        return _final_number(value, to, name, family, rc, safe, checked, node, fold)
    return None


def _final_plan(to, family):
    target = final_target(to)
    return tsql_facts.final(target, family) if target is not None and family is not None else None


def _final_source(value, family):
    """The exact SQL Server value of a number literal ``value`` of ``family`` (``tsql_facts.source_value``: a float
    literal is its binary64 value, a decimal literal its digits), or None for a value that is no literal."""
    text = _num_text(value)
    if text is None or family not in tsql_facts.NUMBER_FAMILIES:
        return None
    parts = ps_of(sql_type(value)) or (None, None)
    exact = tsql_facts.source_value(family, text, parts[0], parts[1])
    return None if isinstance(exact, tsql_facts.Raise) else exact


def _final_decimal_text(exact):
    """The decimal text of an exact Fraction whose denominator divides a power of ten."""
    sign = "-" if exact < 0 else ""
    exact = abs(exact)
    digits = 0
    while (exact * 10 ** digits).denominator != 1:
        digits += 1
    whole = exact * 10 ** digits
    text = str(whole.numerator).rjust(digits + 1, "0")
    return sign + (text[:-digits] + "." + text[-digits:] if digits else text)


def _final_raise(text, name, tsql, plan, rc, safe, node):
    """The result of a literal whose conversion SQL Server raises: NULL (TRY), the refusal of a money or smallmoney
    target, else the overflow at run time (SQL
    Server raises it when the value is read)."""
    if safe and name == "real":
        return own(exp.Cast(this=exp.Null(), to=exp.DataType.build("BINARY_FLOAT", udt=True) if rc.oracle else
                            exp.DataType.build("REAL", dialect="postgres")), "X05", "real")
    if safe:
        return typed_null(rc, tsql)
    if name in ("money", "smallmoney"):
        rc.refuse("R25", node=node, detail="CAST(%s AS %s): SQL Server raises Msg %s there (arithmetic overflow "
                  "converting to %s)" % (text, tsql, plan.msg_high or 8115, tsql))
        return None
    return own(raise_overflow(num(text), rc, FINAL_PG_TYPES.get(name, "NUMERIC")), "X05", tsql, strict=True)


def _final_fold(value, to, name, tsql, family, plan, rc, safe, node):
    """The result of a number literal ``value`` (``_final_source``) converted as ``plan`` says
    (``tsql_facts.convert``): ``_final_raise`` outside the range; inside it the target form of the literal where the
    target computes the value of the plan from its text (TRUNC and the CAST of an int type, the CAST of an exact
    literal to decimal or money), else the literal of the planned value; None for a value that is no
    literal; a float or a real literal into an int type is the integer of the plan (Oracle converts a BINARY_DOUBLE to
    NUMBER at 17 significant digits: CAST(TRUNC(9223372036854774784E0D) AS NUMBER(19)) is 9223372036854774800)."""
    exact = _final_source(value, family)
    if exact is None:
        return None
    result = tsql_facts.convert(final_target(to), family, exact)
    text = _num_text(value)
    if isinstance(result, tsql_facts.Raise):
        return _final_raise(text, name, tsql, plan, rc, safe, node)
    if name == "bit":
        return own(bit_literal(result != 0, rc), "X17", "bit")
    if name in ("real", "float"):
        parsed = Fraction(Decimal(text))
        if family in ("float", "real"):
            parsed = tsql_facts.binary64(parsed)
        if family == "real":
            parsed = tsql_facts.binary32(parsed)
        if (tsql_facts.binary32(parsed) if name == "real" else tsql_facts.binary64(parsed)) == result \
                and not (result == 0 and parsed != 0):
            return None
        return num(_final_binary_text(result, name == "real"))
    if name in ("decimal", "money", "smallmoney"):
        shown = num(_final_decimal_text(result)) if family in ("float", "real") else value
        return own(cast_to(shown, tsql, rc), "X05", tsql, strict=True)
    if family in ("float", "real") and result.denominator == 1:
        return own(cast_to(num(str(result.numerator)), tsql, rc), "X05", tsql, strict=not safe)
    if plan.rounding == "truncate" and not re.fullmatch(r"-?\d+", text or ""):
        value = fn("TRUNC", value)
    return own(cast_to(value, tsql, rc), "X05", tsql, strict=not safe)


def _final_binary_text(value, real):
    """The shortest decimal text of the binary32 (``real``) or binary64 value ``value`` (a Fraction) that a correctly
    rounded parse to that format gives back."""
    import struct
    number = float(value)
    if not real:
        return repr(number).replace("e", "E")
    for digits in range(1, 10):
        text = "%.*E" % (digits - 1, number)
        if struct.unpack("f", struct.pack("f", float(text)))[0] == number:
            return text
    return "%.9E" % number


def _final_number(value, to, name, family, rc, safe, checked, node=None, fold=True):
    """A number target of a number family (``finalize``): the literal fold (``_final_fold``), then the run-time
    rounding and range guard of the plan for each target class; None when the plan is unknown (a value of unknown
    type keeps the base path of its owner) or the target CAST is final."""
    plan = _final_plan(to, family)
    if plan is None:
        return None
    tsql = final_target(to) if name not in FINAL_NUMBERS[:4] else name
    folded = _final_fold(value, to, name, tsql, family, plan, rc, safe, node) if fold else None
    if folded is not None:
        return folded
    if name in FINAL_NUMBERS[:4]:
        return _final_int(value, to, plan, family, rc, safe, checked)
    if name == "decimal":
        return _final_decimal(value, to, plan, family, rc, safe)
    if name in ("money", "smallmoney"):
        return _final_money(value, to, plan, family, rc, safe)
    if name == "bit":
        return own(bit_of_number(value, rc), "X17", "bit", strict=True)
    return _final_binary(value, name, family, rc, safe)


def _final_bounds(plan):
    return int(plan.low), int(plan.high)


def _final_int(value, to, plan, family, rc, safe, checked):
    """An int target (X05): TRUNC of a decimal or a float ("truncate"; an integer literal of a decimal type has
    nothing to truncate), the CAST, and the range of the plan for a source whose range is wider."""
    tsql = TSQL_INT[to.this]
    source = value
    if plan.rounding == "truncate" and not re.fullmatch(r"-?\d+", _num_text(value) or ""):
        value = fn("TRUNC", value)
    low, high = _final_bounds(plan)
    if safe:
        return own(_int_try_guard(source, value, to, rc, low, high), "X05", tsql, strict=False)
    if checked:
        return own(_int_cast(source, value, to, rc), "X05", tsql, strict=True)
    return own(_int_range_guard(_int_cast(source, value, to, rc), source, to, rc, value, low, high), "X05", tsql,
               strict=True)


BINARY_SPLIT = 4294967296


def _int_cast(source, value, to, rc):
    """The CAST of the integral value ``value`` (the TRUNC of ``source``) to the int type ``to``. Oracle converts a
    BINARY_FLOAT to NUMBER at 9 significant digits and a BINARY_DOUBLE at 17 (measured, Oracle 19c:
    CAST(TRUNC(TO_BINARY_FLOAT(-2147483648)) AS NUMBER(10)) is -2147483650, CAST(TO_BINARY_DOUBLE(9223372036854774784)
    AS NUMBER(19)) is 9223372036854774800; SQL Server gives -2147483648 and 9223372036854774784): a real is read as
    its BINARY_DOUBLE (exact), and a bigint target takes the value in two exact halves, ``CAST(TRUNC(v / 2^32) AS
    NUMBER(10)) * 2^32 + CAST(v - TRUNC(v / 2^32) * 2^32 AS NUMBER(10))`` (every part an exact binary64 integer)."""
    tsql = TSQL_INT[to.this]
    if not rc.oracle or kind(sql_type(source)) != "float":
        return cast_to(value, tsql, rc)
    if _real_type(sql_type(source)):
        value = fn("TO_BINARY_DOUBLE", value)
    if to.this != T.BIGINT:
        return cast_to(value, tsql, rc)
    high = fn("TRUNC", exp.Div(this=value.copy(), expression=num(BINARY_SPLIT)))
    low = exp.Sub(this=value.copy(), expression=exp.Mul(this=high.copy(), expression=num(BINARY_SPLIT)))
    return cast_to(exp.Add(this=exp.Mul(this=cast_to(high, "int", rc), expression=num(BINARY_SPLIT)),
                           expression=cast_to(low, "int", rc)), tsql, rc)


def _int_range_test(source, checked, low, high):
    """The test that the integral value ``checked`` is in ``low`` .. ``high``: ``BETWEEN`` for an exact source; for a
    float or real source ``checked >= low AND checked < high + 1``."""
    if kind(sql_type(source)) != "float":
        return exp.Between(this=checked.copy(), low=num(low), high=num(high))
    return exp.and_(exp.GTE(this=checked.copy(), expression=num(low)),
                    exp.LT(this=checked.copy(), expression=num(high + 1)))


def _final_decimal(value, to, plan, family, rc, safe):
    """decimal(p,s) (X05): a float or a real rounds its exact binary value half away from zero at s
    (``float_to_decimal``; the targets CAST a 15-17 digit text), an exact source is the target CAST (it rounds half
    away from zero and raises its overflow, as SQL Server); TRY: NULL over the range of the plan
    (``_decimal_try``)."""
    p, scale = ps_of(to)
    tsql = "decimal(%d,%d)" % (p, scale)
    binary = family in ("float", "real") and not exact_float(value, rc)
    if safe:
        return own(_decimal_try(value, p, scale, rc, plan), "X05", tsql, strict=False)
    if binary:
        return own(float_to_decimal(value, p, scale, rc), "X05", tsql, strict=True)
    return None


MONEY_RANGE_DIGITS = 16


def _final_money(value, to, plan, family, rc, safe):
    """money and smallmoney (X05): a float or a real rounds its exact binary value at 4 decimals, an exact source is
    the CAST (half away from zero); the range of the plan for a source whose range is wider (Msg 8115, 232 or 220
    there; TRY: NULL)."""
    tsql = "money" if to.this == T.MONEY else "smallmoney"
    low, high = (Decimal(plan.low.numerator) / plan.low.denominator, Decimal(plan.high.numerator)
                 / plan.high.denominator)
    vtype = sql_type(value)
    if vtype is None or _money_fits(vtype, to.this):
        return own(cast_to(value, tsql, rc), "X05", tsql, strict=True)
    p = 19 if to.this == T.MONEY else 10
    binary = family in ("float", "real") and not exact_float(value, rc)
    rounded = float_to_decimal(value, p, 4, rc) if binary else cast_to(value, tsql, rc)
    if safe:
        pre = float_to_decimal(value.copy(), 38, 4, rc) if binary else fn("ROUND", value.copy(), num(4))
        inner = case([(exp.Between(this=pre, low=num(low), high=num(high)), rounded)])
        if binary:
            inner = _binary_range_first(value, MONEY_RANGE_DIGITS, inner, rc)
        return own(inner, "X05", tsql, strict=False)
    return own(_smallmoney_guard(rounded, rc, to.this, low, high), "X05", tsql, strict=True)


def _final_binary(value, name, family, rc, safe):
    """real and float (X05): the nearest binary value (TO_BINARY_FLOAT, TO_BINARY_DOUBLE, CAST AS REAL or DOUBLE
    PRECISION). A float into real raises Msg 232 from the binary64 midpoint above the largest real
    (``REAL_OVERFLOW``; Oracle gave Inf; TRY: NULL), and a float at or below 2^-150 is 0 (``REAL_UNDERFLOW``;
    PostgreSQL raised its underflow; ``FINAL_REAL_TINY``)."""
    real = name == "real"
    if real:
        new = fn("TO_BINARY_FLOAT", value) if rc.oracle else \
            exp.Cast(this=value, to=exp.DataType.build("REAL", dialect="postgres"))
    elif rc.oracle:
        new = fn("TO_BINARY_DOUBLE", value)
    else:
        new = exp.Cast(this=value, to=exp.DataType.build("DOUBLE PRECISION", dialect="postgres"))
    if not real or family != "float" or exact_float(value, rc) or _num_text(value) is not None:
        return own(new, "X05", name, strict=True)
    whens = []
    if rc.postgres:
        zero = exp.Cast(this=exp.Mul(this=paren(value.copy()), expression=num(0)),
                        to=exp.DataType.build("REAL", dialect="postgres"))
        whens.append((compare(exp.LTE, fn("ABS", value.copy()), num(REAL_UNDERFLOW)), zero))
    whens.append((compare(exp.LT, fn("ABS", value.copy()), num(REAL_OVERFLOW)), new))
    default = None if safe else raise_overflow(value.copy(), rc, "REAL")
    return own(case(whens, default), "X05", name, strict=not safe)


def _final_days(value, to, name, family, rc, safe, node):
    """datetime and smalldatetime of a number family (D21; ``finalize``): a literal folds through the facts model
    (``tsql_dates.literal_for`` of the rounded day number; SQL Server Msg 8115 outside the range: R50, TRY NULL). A
    run-time value: the whole units of the day number (``_final_units``: ticks of 1/300 s, minutes), rounded half
    away from zero (``tsql_facts.DAY_TIES``), checked against ``tsql_facts.grid_bounds`` (Msg 8115; TRY: NULL),
    then the datetime of the count (``tsql_dates.units_moment``)."""
    from . import tsql_dates
    plan = _final_plan(to, family)
    if plan is None:
        return None
    tsql = name
    exact = _final_source(value, family)
    if exact is not None:
        result = tsql_facts.convert(name, family, exact)
        if isinstance(result, tsql_facts.Raise):
            if safe:
                return tsql_dates.typed_day_null(name, rc)
            rc.refuse("R50", node=node, message="Arithmetic overflow error converting expression to data type %s."
                                                % name)
            return None
        return tsql_dates.literal_for(tsql_dates.days_moment(result, name), name, 3, rc)
    units, low, high = tsql_facts.grid_bounds(name)
    count = _final_units(value, family, units, rc, node, name)
    if count is None:
        return None
    whens = [(exp.Between(this=count.copy(), low=num(low), high=num(high)), tsql_dates.units_moment(count, name, rc))]
    default = None if safe else tsql_dates.overflow_moment(value.copy(), name, rc)
    return tsql_dates.day_node(case(whens, default), tsql, rc)


def _constant_decimal(value, rc, depth=0):
    """The exact SQL Server value of the decimal constant ``value`` (a Fraction): a number literal, a CAST of one to
    decimal(p, s) that keeps its digits, or a column of a derived table whose output is such a constant; else None."""
    node = value
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Column):
        try:
            binding = tsql_binding.resolve(node, rc, keys=False)
        except Exception:
            return None
        if depth > 3 or binding is None or binding.kind != "derived" or binding.index is None \
                or not isinstance(binding.source, exp.Select) or binding.index >= len(binding.source.expressions):
            return None
        item = binding.source.expressions[binding.index]
        return _constant_decimal(item.this if isinstance(item, exp.Alias) else item, rc, depth + 1)
    if isinstance(node, exp.Cast) and not isinstance(node, exp.TryCast):
        parts = ps_of(node.to) if isinstance(node.to, exp.DataType) and node.to.this in (T.DECIMAL, T.BIGDECIMAL) \
            else None
        inner = _constant_decimal(node.this, rc, depth)
        if parts is None or inner is None or (inner * 10 ** parts[1]).denominator != 1 \
                or abs(inner) >= 10 ** (parts[0] - parts[1]):
            return None
        return inner
    text = _num_text(node)
    if text is None or "e" in text.lower():
        return None
    try:
        return Fraction(Decimal(text))
    except (InvalidOperation, ValueError):
        return None


def _final_units(value, family, units, rc, node, name=None):
    """The whole ``units`` of a day number (exact NUMERIC / NUMBER), rounded half away from zero (measured,
    ``tsql_facts.DAY_TIES``): an integer family times ``units``; a decimal or money ROUND(x * units) (Oracle: the
    whole days and the fraction apart for a precision over ``DAY_DECIMAL_DIGITS``, so that each product is exact;
    a scale over it is refused, with the SQL Server message where the value is a constant that SQL Server rejects,
    ``_constant_decimal``: CAST(-0.99999999999999999999999999999999999999 AS
    decimal(38,38)) to smalldatetime raises Msg 8115); a float or real from its exact binary value
    (``_float_units``)."""
    vtype = sql_type(value)
    number = "NUMBER" if rc.oracle else "NUMERIC"
    if family in ("int", "bigint", "bit"):
        return exp.Mul(this=exp.Cast(this=value.copy(), to=exp.DataType.build(number, dialect=rc.target)),
                       expression=num(units))
    if family in ("float", "real") and not exact_float(value, rc):
        return _float_units(value, units, rc)
    parts = ps_of(vtype) or (38, 38)
    if rc.oracle and parts[0] > DAY_DECIMAL_DIGITS:
        if parts[1] > DAY_DECIMAL_DIGITS:
            constant = _constant_decimal(value, rc) if family == "decimal" and name else None
            if constant is not None and isinstance(tsql_facts.convert(name, family, constant), tsql_facts.Raise):
                rc.refuse("R50", node=node, message="Arithmetic overflow error converting expression to data type %s."
                                                    % name)
                return None
            rc.refuse("R25", node=node, detail="a decimal(%d,%d) day number on Oracle: its product with the units of "
                      "a day has more than 38 digits, so the 1/300 second grid of SQL Server is not exact there"
                      % parts)
            return None
        whole = fn("TRUNC", value.copy())
        rest = exp.Sub(this=paren(value.copy()), expression=fn("TRUNC", value.copy()))
        return exp.Add(this=exp.Mul(this=whole, expression=num(units)),
                       expression=fn("ROUND", exp.Mul(this=paren(rest), expression=num(units))))
    return fn("ROUND", exp.Mul(this=exp.Cast(this=value.copy(), to=exp.DataType.build(number, dialect=rc.target)),
                               expression=num(units)))


def _float_units(value, units, rc):
    """The whole ``units`` of the exact binary64 day number ``value``, rounded half away from zero, as an exact
    NUMERIC / NUMBER integer. ``x = m / 2^e`` with the 53-bit integer mantissa ``m`` (``exact_round``): PostgreSQL
    ``SIGN(x) * DIV(2 * m * units + 2^e, 2^(e + 1))`` in NUMERIC integers; Oracle ``SIGN(x) * ROUND(m * units /
    2^e)`` in NUMBER (the 38 digits of the quotient are exact enough: its fraction is a multiple of 2^-e). |x| below
    2^-26 (``DAY_FLOAT_TINY``) is 0 units; from 2^22 days (``DAY_FLOAT_BIG``) it is outside the range of both
    targets (a count past the bounds)."""
    def v():
        return value.copy()
    if rc.oracle:
        x = v() if kind(sql_type(value)) == "float" and final_name(sql_type(value)) == "float" else \
            fn("TO_BINARY_DOUBLE", v())
        k = exp.Sub(this=num(53), expression=fn("FLOOR", fn("LOG", num(2), fn("ABS", x.copy()))))
        mantissa = exp.Cast(this=exp.Mul(this=fn("ABS", x.copy()), expression=fn("POWER", exp.Var(this="2D"), k)),
                            to=exp.DataType.build("NUMBER", dialect="oracle"))
        power = fn("POWER", num(2), exp.Cast(this=k.copy(), to=exp.DataType.build("NUMBER", dialect="oracle")))
        count = fn("ROUND", exp.Div(this=exp.Mul(this=mantissa, expression=num(units)), expression=power))
        sign = exp.Cast(this=fn("SIGN", x.copy()), to=exp.DataType.build("NUMBER", dialect="oracle"))
    else:
        x = exp.Cast(this=v(), to=exp.DataType.build("DOUBLE PRECISION", dialect="postgres"))

        def e(extra=0):
            exponent = fn("FLOOR", exp.Div(this=fn("LN", fn("ABS", x.copy())), expression=fn("LN", num(2))))
            return exp.Cast(this=exp.Sub(this=num(53 + extra), expression=exponent),
                            to=exp.DataType.build("INTEGER", dialect="postgres"))

        def power(exponent):
            return fn("POWER", exp.Cast(this=num(2), to=exp.DataType.build("NUMERIC", dialect="postgres")), exponent)
        scaled = exp.Mul(this=fn("ABS", x.copy()), expression=fn("POWER", exp.Cast(
            this=num(2), to=exp.DataType.build("DOUBLE PRECISION", dialect="postgres")), e()))
        mantissa = exp.Cast(this=exp.Cast(this=scaled, to=exp.DataType.build("BIGINT", dialect="postgres")),
                            to=exp.DataType.build("NUMERIC", dialect="postgres"))
        twice = exp.Add(this=exp.Mul(this=num(2 * units), expression=mantissa), expression=power(e()))
        count = fn("DIV", twice, power(e(1)))
        sign = exp.Cast(this=fn("SIGN", x.copy()), to=exp.DataType.build("NUMERIC", dialect="postgres"))
    past = num(10 * (DAY_FLOAT_BIG * units))
    return case([(compare(exp.LT, fn("ABS", x.copy()), num(DAY_FLOAT_TINY)), num(0)),
                 (compare(exp.GTE, fn("ABS", x.copy()), num(DAY_FLOAT_BIG)), exp.Mul(this=sign.copy(),
                                                                                     expression=past))],
                exp.Mul(this=sign, expression=paren(count)))


def _final_text_number(to, name, text, rc, safe, node, rule):
    """A constant text into an int type or decimal(p,s) (``finalize``): the integer text grammar (``INTEGER_TEXT``:
    spaces around the number and after the sign, '' and a lone sign are 0) or the decimal grammar
    (``DECIMAL_TEXT``, rounded half away from zero at the scale), then the range of ``tsql_facts.final`` (SQL Server
    Msg 244 / 248 and 8115 there: TRY NULL, else R25). None for another target or a text outside the grammar."""
    if text is None or name not in FINAL_NUMBERS[:4] + ("decimal",):
        return None
    target = final_target(to)
    tsql = name if name != "decimal" else target
    if name == "decimal":
        if not re.fullmatch(DECIMAL_TEXT, text):
            return None
        exact = Fraction(Decimal(text.replace(" ", "")))
        result = tsql_facts.convert(target, "decimal", exact)
        message = "SQL Server raises Msg 8114 or 8115 there (error converting data type varchar to numeric, or an " \
                  "overflow)"
    else:
        if not re.fullmatch(INTEGER_TEXT, text):
            return None
        cleaned = text.replace(" ", "")
        result = tsql_facts.convert(target, "bigint", Fraction(int(cleaned) if cleaned.lstrip("+-") else 0))
        message = "SQL Server raises Msg 244 / 248 (the conversion of the varchar value overflowed the %s column)" \
                  % tsql
    if isinstance(result, tsql_facts.Raise):
        if safe:
            return typed_null(rc, tsql)
        rc.refuse("R25", node=node, detail="CAST('%s' AS %s): %s" % (text[:40], tsql, message))
        return None
    if name == "decimal":
        with localcontext() as context:
            context.prec = 400
            shown = Decimal(_final_decimal_text(result)).quantize(Decimal(1).scaleb(-final_scale(to)))
        return own(_typed_number(shown, tsql, rc), rule, tsql)
    return own(num(int(result)), rule, tsql)


def final_scale(to):
    """The scale of a decimal target type (0 without one)."""
    return (ps_of(to) or (18, 0))[1]


def _final_text(text, kind_text, value_type, to, rc, safe=False):
    """A text target (X09, X10, X12; ``finalize``): the SQL Server text ``text`` of a value of kind ``kind_text`` in
    the text type ``to`` (length n), by the plan of ``tsql_facts.text_final``: as it is when it fits, else cut,
    '*' or the error of the facts (TRY_CAST and TRY_CONVERT: NULL); char(n) and nchar(n) pad to n (money and
    smallmoney before the text). A type without a plan (a max type) keeps the text."""
    length = text_length(to)
    if not isinstance(length, int):
        return text
    family = final_family(value_type)
    if family not in tsql_facts.TEXT_FAMILIES:
        family = FINAL_TEXT_FAMILIES.get(kind_text, "text")
    plan = tsql_facts.text_final(final_target(to), family)
    if kind_text == "int":
        natural = INT_TEXT_SIZE.get(value_type.this if value_type is not None else None, 20)
    elif kind_text == "text":
        natural = text_size(text)
    elif kind_text == "uuid":
        natural = tsql_facts.UUID_TEXT
    else:
        natural = text_length(sql_type(text))
    how = plan.too_long if plan is not None else "cut"
    if isinstance(natural, int) and natural <= length:
        fitted = text
    elif how == "cut":
        fitted = text_cut(text, length, rc)
    elif how == "star":
        fitted = case([(compare(exp.GT, fn("LENGTH", text.copy()), num(length)), lit("*"))], text)
    elif safe:
        fitted = case([(compare(exp.LTE, fn("LENGTH", text.copy()), num(length)), text)])
    elif kind_text == "uuid" and isinstance(natural, int):
        fitted = raise_overflow(text, rc, "TEXT")
    else:
        fitted = case([(compare(exp.GT, fn("LENGTH", text.copy()), num(length)), raise_overflow(text.copy(), rc,
                                                                                               "TEXT"))], text)
    if plan is not None and plan.pad:
        if plan.right:
            fitted = fn("LPAD", fitted, num(length))
        fitted = cast_to(fitted, to, rc)
    return fitted


def _final_uuid(text):
    """The uniqueidentifier that SQL Server reads from the text ``text`` (``tsql_facts.UUID_TEXT``: the 8-4-4-4-12
    form of its first 36 characters, or that form in braces; every character after it is ignored), or None."""
    guid = uuid_text_value(text) if text is not None else None
    return guid if guid is not None and len(guid) == tsql_facts.UUID_TEXT else None


# -- X05, X07, X08, X09, X17: CAST / CONVERT ----------------------------------------------------------------------

def x05_cast_int(node, rc):
    """X05: CAST/CONVERT(non-integer AS int | bigint | smallint | tinyint) truncates in T-SQL: Oracle
    ``CAST(TRUNC(x) AS NUMBER(10))`` (19, 5, 3), PostgreSQL ``CAST(TRUNC(x) AS INT)`` (BIGINT, SMALLINT; TINYINT is
    SMALLINT). money rounds on all three (no TRUNC); text input is X07/X08. The CAST of a variable value of the core
    (``tsql_v01_value``: a bit variable is CAST(.. AS INT) on PostgreSQL) is its target form already and keeps its
    T-SQL type (X12 then reads ISNULL(@bit, -1) as a bit). The range of the int type is checked for every source
    whose range is wider, in reads and writes (``_int_range_guard``), and TRY_CAST / TRY_CONVERT of a number is NULL
    outside it (``_int_try_guard``; the targets returned the value or raised). The in-range CAST of a V01 range guard
    (``tsql_range_checked``: the guard checks the same range) gets no second guard.
    The target finalizer (``finalize``) folds a literal and builds the TRUNC and the range of
    a value of a known number family from the facts (``tsql_facts.final``); a value of unknown type (W19) keeps the
    base form (TRUNC of a number shape, the CAST)."""
    if made(node) or node.meta_get("tsql_v01_value"):
        return None
    value, to, safe, style = cast_parts(node)
    if to is None or to.this not in INT_TYPES or style is not None:
        return None
    k = kind_of(value)
    if k in ("text", "date", "time", "uuid", "other"):
        return None
    final = finalize(value, to, rc, safe=safe, checked=bool(node.meta_get("tsql_range_checked")), node=node)
    if final is not None:
        return final
    tsql = TSQL_INT[to.this]
    if k is None and numeric_shape(value) and not re.fullmatch(r"-?\d+", _num_text(value) or ""):
        value = fn("TRUNC", value)  # another value of unknown type (no catalogue: W19) can be text: no TRUNC
    return own(cast_to(value, tsql, rc), "X05", tsql, strict=not safe)


def _binary_number(source, vtype):
    """The value of the number literal ``source`` as SQL Server converts it: a float literal is its binary64 value
   , not the decimal of its text; None when it is no literal."""
    number = number_value(source)
    if number is None or kind(vtype) != "float":
        return number
    try:
        return Decimal(float(number))
    except (OverflowError, ValueError):
        return None


def _int_try_guard(source, value, to, rc, low, high):
    """TRY_CAST / TRY_CONVERT(number AS int type): NULL outside the range ``low`` ..
    ``high`` of ``to`` (the plan of the target finalizer, ``finalize``), as SQL Server gives it (TRY_CAST(300 AS
    tinyint) is NULL; the targets gave 300, or raised the overflow of a PostgreSQL INT). ``value`` is the source as
    the CAST reads it (TRUNC of a decimal or a float); a money value rounds half away from zero first. ``CASE WHEN v
    BETWEEN low AND high THEN CAST(v AS <type>) END``; the CAST alone for a type that fits or an unknown type (W19)
    (the finalizer folded a literal)."""
    tsql = TSQL_INT[to.this]
    vtype = sql_type(source)
    if vtype is None or kind(vtype) == "bit" or (kind(vtype) == "int" and INT_RANK[vtype.this] <= INT_RANK[to.this]):
        return cast_to(value, tsql, rc)
    if kind(vtype) == "money":
        value = fn("ROUND", value)
    return case([(_int_range_test(source, value, low, high), _int_cast(source, value.copy(), to, rc))])


def _int_range_guard(cast, source, to, rc, value, low, high):
    """The range ``low`` .. ``high`` of the int type ``to`` (the plan of the target finalizer, ``finalize``) for a
    value converted to it: SQL Server raises Msg 220 / 232 / 8115 outside it; Oracle
    NUMBER(3), NUMBER(5) and NUMBER(10) hold more, and PostgreSQL SMALLINT holds a tinyint over 255 (the write
    matrix: money 1234.5678 into tinyint, 3000000000 into int). ``CASE WHEN v BETWEEN low AND high THEN c ELSE
    <overflow of v> END``: ``v`` is the integral value that the CAST ``c`` reads (``value``: the TRUNC of a decimal or
    a float), else the CAST itself (money: the CAST rounds it first); the overflow of NULL is NULL, so a NULL
    needs no branch of its own. None for a
    value whose type fits (an int type of the same or a smaller range, a bit), a value of unknown type (no
    catalogue: W19 keeps the base form) (the finalizer folded a literal)."""
    vtype = sql_type(source)
    if vtype is None or kind(vtype) == "bit" or (kind(vtype) == "int" and INT_RANK[vtype.this] <= INT_RANK[to.this]):
        return cast
    if rc.postgres and to.this not in (T.TINYINT, T.UTINYINT) and kind(vtype) in ("int", "decimal", "float",
                                                                                   "money"):
        return cast  # PostgreSQL SMALLINT, INT and BIGINT raise their own overflow
    checked = value if value is not None and value is not source and kind(vtype) != "money" else cast
    return case([(_int_range_test(source, checked, low, high), cast)], raise_overflow(checked.copy(), rc))


NUMERIC_SHAPES = (exp.Div, exp.Mul, exp.Sub, exp.Mod, exp.Neg, exp.Avg, exp.Sum, exp.Round, exp.Abs, exp.Ceil,
                  exp.Floor, exp.Pow)


def numeric_shape(node):
    """True for an expression that is a number whatever the types of its operands (-, *, /, %, AVG, SUM, ROUND ..)."""
    while isinstance(node, exp.Paren):
        node = node.this
    return isinstance(node, NUMERIC_SHAPES)


def x07_cast_text_int(node, rc):
    """X07: CAST(text AS INT): ``' 42 '`` = 42, ``'- 7'`` = -7, ``''`` / ``' '`` / ``'-'`` = 0, ``'2.5'`` raises.
    A literal folds; a column: the integer regex guard of X08, a sign-only text 0
   : the range of the type too (``_int_text_cast``); a constant text (also CAST('256' AS varchar(3))) that is an
    integer outside the range is refused (R25: SQL Server raises Msg 244 / 248 there, and PostgreSQL would raise
    the folded constant at plan time, also where no row reads it). The constant goes through the target finalizer ."""
    if made(node):
        return None
    value, to, safe, style = cast_parts(node)
    if safe or to is None or to.this not in INT_TYPES or style is not None or kind_of(value) != "text":
        return None
    tsql = TSQL_INT[to.this]
    text = _const_text(value)
    if text is not None:
        folded = finalize(value, to, rc, family="text", text=text, node=node, rule="X07")
        if folded is not None:
            return folded
    w01(rc, "X07")
    return own(_int_text_cast(value, to.this, False, rc), "X07", tsql, strict=True)


def x08_try_cast(node, rc):
    """X08: TRY_CAST/TRY_CONVERT(text AS INT | BIGINT | SMALLINT | TINYINT | DECIMAL(p,s)) (Oracle DEFAULT NULL ON
    CONVERSION ERROR accepts '2.5' and '1e5': not enough); FLOAT | REAL | MONEY | SMALLMONEY (SQLGlot kept the
    PostgreSQL REAL and MONEY and the Oracle TRY_CAST; ``_float_text_cast``, ``_money_text_cast``). Literals fold;
    an int or decimal literal through the target finalizer."""
    if made(node):
        return None
    value, to, safe, style = cast_parts(node)
    if not safe or to is None or style is not None or kind_of(value) != "text":
        return None
    if to.this in FLOAT_TYPES:
        params = [p for p in type_params(to) if isinstance(p, int)]
        real = bool(params) and params[0] <= 24
        tsql = "real" if real else "float"
        text = _const_text(value)
        if text is None:
            return own(_float_text_cast(value, real, rc), "X08", tsql, strict=False)
        state, cleaned = _float_text_value(text, real)
        if state == "zero":
            return own(num(0), "X08", tsql)
        if state == "null":
            return typed_null(rc, tsql)
        if rc.oracle:
            return own(fn("TO_BINARY_FLOAT" if real else "TO_BINARY_DOUBLE", lit(cleaned)), "X08", tsql)
        return own(exp.Cast(this=lit(cleaned), to=exp.DataType.build("REAL" if real else "DOUBLE PRECISION",
                                                                      dialect="postgres")), "X08", tsql)
    if to.this in MONEY_TYPES:
        tsql = MONEY_TRY_RANGE[to.this][0]
        text = _const_text(value)
        if text is None:
            return own(_money_text_cast(value, to.this, rc), "X08", tsql, strict=False)
        folded = _money_text_value(text, to.this)
        return own(num(folded), "X08", tsql) if folded is not None else typed_null(rc, tsql)
    text = literal_text(value)
    if to.this in INT_TYPES:
        tsql = TSQL_INT[to.this]
        if text is not None:
            folded = finalize(value, to, rc, safe=True, family="text", text=text, node=node, rule="X08")
            return folded if folded is not None else typed_null(rc, tsql)
        return own(_int_text_cast(value, to.this, True, rc), "X08", tsql, strict=False)  # NULL for bad text
    if to.this == T.DECIMAL:
        p, scale = ps_of(to)
        tsql = "decimal(%d,%d)" % (p, scale)
        if text is not None:
            # '' and blank text are NULL (they do not match DECIMAL_TEXT)
            folded = finalize(value, to, rc, safe=True, family="text", text=text, node=node, rule="X08")
            return folded if folded is not None else typed_null(rc, tsql)
        return own(_decimal_text_cast(value, p, scale, rc), "X08", tsql, strict=False)
    return None


def _text_target(to):
    """(T-SQL type text, length or "max") of a CAST to a text type (no length: 30, as SQL Server)."""
    length = text_length(to)
    if length is None:
        length = 30
    name = {T.VARCHAR: "varchar", T.NVARCHAR: "nvarchar", T.CHAR: "char", T.NCHAR: "nchar", T.TEXT: "varchar"}[to.this]
    if to.this == T.TEXT:
        length = "max"
    return "%s(%s)" % (name, length), length


def x09_cast_text(node, rc):
    """X09/X10: CAST/CONVERT to VARCHAR / NVARCHAR / CHAR without a style. No length means 30 (SQL Server cuts);
    MAX is ``TO_CLOB`` / ``TO_NCLOB`` on Oracle and TEXT on PostgreSQL. A non-text value gets the SQL Server text
    (X10; bit on PostgreSQL X16, uniqueidentifier upper case X24). An Oracle CLOB is S23. On PostgreSQL the cast of
    the conversion point (``tsql_cast_src`` "assign") of a char(n) or nchar(n) value into a varchar or nvarchar column
    is the padded text ``RPAD(CAST(x AS TEXT), n)`` with no cast to the column type: the assignment of bpchar drops
    the trailing blanks that SQL Server keeps, and PostgreSQL's own assignment then checks the length as SQL Server
    does (blanks over the length go, other characters raise)., the padding and
    the TRY NULL of a number, date or uniqueidentifier text come from the target finalizer (``finalize``,
    ``tsql_facts.text_final``): a uniqueidentifier in char(n) over 36 is padded, in a shorter text it raises Msg
    8170 / 8115 (TRY: NULL); an Oracle CLOB (a max text) into a text of length n is its first n characters
    (``DBMS_LOB.SUBSTR``; CAST of a CLOB raised ORA-25137), char(n) and nchar(n) padded."""
    if made(node) or parser_text_cast(node):
        return None
    value, to, safe, style = cast_parts(node)
    if to is None or to.this not in TEXT_TYPES or style is not None:
        return None
    tsql, length = _text_target(to)
    if rc.oracle and is_clob(value, rc) and not isinstance(length, int):
        return None
    if rc.oracle and (is_clob(value, rc) or _max_text(value)) and isinstance(length, int):
        part = own(fn("DBMS_LOB.SUBSTR", value, num(length), num(1)), "S23", "nvarchar(%d)" % length)
        return own(finalize(value, build_type(tsql), rc, safe=safe, text=part, kind_text="text"), "X09", tsql,
                   strict=True)
    k = kind_of(value)
    explicit = text_length(to) is not None and to.this != T.TEXT
    if rc.postgres and k == "text" and node.meta_get("tsql_cast_src") == "assign" and to.this not in (T.CHAR, T.NCHAR):
        padded = _postgres_char_padded(value)
        if padded is not value:
            return padded
    if rc.oracle and k == "text" and node.meta_get("tsql_cast_src") == "assign" and to.this not in (T.CHAR, T.NCHAR):
        kept = _oracle_char_assigned(value, to)
        if kept is not None:
            return kept
    if k in ("text", "null") or k is None:
        if length == "max":
            if rc.oracle:
                new = fn("TO_NCLOB" if to.this in UNICODE_TYPES else "TO_CLOB", value)
            else:
                new = exp.Cast(this=value, to=exp.DataType.build("TEXT", dialect="postgres"))
        elif rc.postgres and explicit:
            return None
        else:
            new = cast_to(value, tsql, rc)
        return own(new, "X09", tsql, strict=True)
    if k == "uuid":
        text = fn("UPPER", value) if rc.oracle else fn("UPPER", cast_to(value, "varchar(36)", rc))
        target = build_type(tsql) if length != "max" else to
        return own(finalize(value, target, rc, safe=safe, text=text, kind_text="uuid"), "X24", tsql,
                   strict=not safe)
    if k in ("int", "bit", "decimal", "money", "float", "date"):
        dtype = sql_type(value)
        text = to_text(value, rc, dtype)  # the SQL Server text (X10), then the length (the target finalizer)
        if text is None:
            return None
        rule = "X16" if k == "bit" and rc.postgres else ("X09" if k in ("int", "bit") else "X10")
        target = build_type(tsql) if length != "max" else to
        return own(finalize(value, target, rc, safe=safe, text=text, kind_text=k), rule, tsql, strict=not safe)
    return None


GUID_RE = r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
UUID_PATTERN = r"^(\{%s\}|%s)" % (GUID_RE, GUID_RE)
UUID_PREFIX = re.compile(r"^(?:\{(%s)\}|(%s))" % (GUID_RE, GUID_RE))


def uuid_text_value(text):
    """The uniqueidentifier that SQL Server reads from ``text`` (measured on SQL Server 2022): the 8-4-4-4-12 hex
    form at the start, or that form in braces at the start; every character after it is ignored ('<guid>wrong',
    '<guid> x', '{<guid>}x' and '<guid>}' are that guid); a blank or another character before it, a brace that is not
    closed, or fewer digits raise Msg 8169 (TRY_CAST: NULL). None when the text is not one."""
    found = UUID_PREFIX.match(text)
    return (found.group(1) or found.group(2)) if found else None


def _uuid_null(rc):
    """The NULL of a uniqueidentifier: Oracle holds it as VARCHAR2(36) (CAST(NULL AS UUID) is ORA-00902)."""
    to = exp.DataType.build("VARCHAR2(36)", dialect="oracle") if rc.oracle else exp.DataType.build("UUID",
                                                                                                    dialect="postgres")
    return own(exp.Cast(this=exp.Null(), to=to), "X24", "uniqueidentifier")


def x24_cast_uuid(node, rc):
    """X24: CAST / CONVERT(text AS uniqueidentifier). Oracle (SQLGlot writes the type UUID: ORA-00902; the catalogue
    holds a uniqueidentifier as VARCHAR2(36)): a literal is checked now (SQL Server Msg 8169 for a text that is not a
    uniqueidentifier: R25) and written ``UPPER('<text>')``, typed uniqueidentifier (the SQL Server text is upper
    case); another text gets R25 (SQL Server checks it at run time). PostgreSQL: a literal is checked the same way and
    written ``CAST('<text>' AS UUID)``; another text is checked at
    run time against UUID_TEXT (``UUID_PATTERN``: 8-4-4-4-12, the braces, the blanks after it that SQL Server
    ignores) and raises outside it (22P02, the class of Msg 8169). TRY_CAST and TRY_CONVERT give NULL for a text
    outside it. SQL Server reads the guid at the start and ignores every character after it; a blank before it is not
    taken. A literal reads the
    uniqueidentifier of the target finalizer."""
    if made(node):
        return None
    value, to, safe, style = cast_parts(node)
    if to is None or to.this != T.UUID or kind_of(value) != "text":
        return None
    text = _const_text(value)
    if text is None and rc.postgres:
        def checked():
            return regex_match(value.copy(), UUID_PATTERN, rc)
        good = exp.Cast(this=fn("REGEXP_SUBSTR", value.copy(), lit(GUID_RE)),
                        to=exp.DataType.build("UUID", dialect="postgres"))
        if safe:
            return own(case([(checked(), good)]), "X24", "uniqueidentifier", strict=False)
        bad = exp.Cast(this=dpipe([lit("x"), value.copy()]), to=exp.DataType.build("UUID", dialect="postgres"))
        return own(case([(checked(), good), (not_null(value.copy()), bad)]), "X24", "uniqueidentifier", strict=True)
    clean = finalize(value, to, rc, safe=safe, text=text)
    if clean is None:
        if safe and text is not None:
            return _uuid_null(rc)
        rc.refuse("R25", node=node, detail="CAST(%s AS uniqueidentifier) on %s: SQL Server checks the text "
                  "(Msg 8169); write a uniqueidentifier literal" % (("'%s'" % text[:40]) if text is not None else
                                                                    "a text value",
                                                                    "Oracle" if rc.oracle else "PostgreSQL"))
        return None
    if rc.postgres:
        return own(exp.Cast(this=lit(clean), to=exp.DataType.build("UUID", dialect="postgres")), "X24",
                   "uniqueidentifier")
    return own(fn("UPPER", lit(clean.upper())), "X24", "uniqueidentifier")


def x17_cast_bit(node, rc):
    """X17: CAST/TRY_CAST(x AS BIT) (SQLGlot keeps BIT: ORA-00902, a PostgreSQL bit string). Numbers: n <> 0 is 1;
    text: 'TRUE' / 'FALSE' (any case, trimmed), an integer text is 1 when it has a digit 1-9; CAST raises for other
    text, TRY_CAST gives NULL. Literals fold; PostgreSQL returns booleans. A number goes through the target finalizer
   ."""
    if made(node):
        return None
    value, to, safe, style = cast_parts(node)
    if to is None or to.this != T.BIT or style is not None:
        return None
    if isinstance(value, exp.Null):
        return typed_null(rc, "bit")
    number = number_value(value)
    if number is not None:
        return finalize(value, to, rc, safe=safe, family=final_family(sql_type(value)) or "decimal", node=node)
    text = literal_text(value)
    if text is not None:
        flag = bit_text_flag(text)
        if flag is not None:
            return own(bit_literal(flag, rc), "X17", "bit")
        if safe:
            return typed_null(rc, "bit")
    k = kind_of(value)
    if k == "bit":
        if rc.postgres and isinstance(value, exp.Column) and derived_column_type(value) is not None:
            # a bit of a derived source: a V01 bit value there is an INT on PostgreSQL, a column a boolean
            as_int = exp.Cast(this=value, to=exp.DataType.build("INT", dialect="postgres"))
            return own(exp.Paren(this=compare(exp.NEQ, as_int, num(0))), "X17", "bit")
        return value
    if k in NUMERIC_KINDS:
        return finalize(value, to, rc, safe=safe, node=node)
    if k != "text":
        return None
    return own(bit_of_text(value, safe, rc), "X17", "bit", strict=not safe)  # TRY: NULL for bad text


def bit_of_number(value, rc):
    """CAST(number AS bit): 1 for a value <> 0 (Oracle 1 / 0, PostgreSQL a boolean)."""
    nonzero = compare(exp.NEQ, paren(value.copy()), num(0))
    if rc.oracle:
        return case([(is_null(value.copy()), exp.Null()), (nonzero, num(1))], num(0))
    return exp.Paren(this=nonzero)


def bit_of_text(value, safe, rc):
    """CAST / TRY_CAST(text AS bit): 'TRUE' / 'FALSE' (any case, trimmed), an integer text is 1 when it has a digit
    1-9; another text raises (CAST) or is NULL (TRY_CAST)."""
    word = fn("UPPER", fn("TRIM", value.copy()))
    one, zero = (num(1), num(0)) if rc.oracle else (exp.true(), exp.false())
    whens = [(compare(exp.EQ, word, lit("TRUE")), one), (compare(exp.EQ, word.copy(), lit("FALSE")), zero.copy())]
    if rc.oracle:
        whens.append((exp.and_(is_null(fn("TRIM", value.copy())), not_null(value.copy())), num(0)))
        digit = case([(regex_match(value.copy(), "[1-9]", rc), num(1))], num(0))
    else:
        digit = regex_match(value.copy(), "[1-9]", rc)
    whens.append((regex_match(value.copy(), INTEGER_TEXT, rc), digit))
    if not safe:
        whens.append((not_null(value.copy()), raise_text(value.copy(), rc, "BOOLEAN") if rc.postgres else
                      raise_text(value.copy(), rc, "INTEGER")))
    return case(whens)


def x00_float_cast(node, rc):
    """CAST/CONVERT to float (T-SQL float is 8 bytes): Oracle ``TO_BINARY_DOUBLE(x)``, PostgreSQL ``DOUBLE
    PRECISION`` (SQLGlot writes Oracle FLOAT, a decimal NUMBER, and PostgreSQL REAL, 4 bytes); real (float(1..24)):
    ``TO_BINARY_FLOAT`` / REAL. A text value too (CAST('1.23456789' AS float) gave REAL 1.2345679 on PostgreSQL); a
    blank text literal is 0 there (SQL Server converts '' and blanks to 0; Oracle reads '' as NULL, PostgreSQL
    raises). TRY_CAST and TRY_CONVERT of a text are X08. CAST of a text reads the same grammar (``_float_text_cast``
    with ``safe`` False): 'NaN', 'Infinity' and 'inf' raise Msg 8114 on SQL Server (both targets stored NaN); a constant
    text folds (``_float_text_value``), or is refused (R25) where SQL Server raises. through the target finalizer
    (``finalize``): a literal is the binary value of the facts (a subnormal float literal is 0, a real of a float
    literal rounds twice), a float into real raises Msg 232 from the midpoint above
    the largest real and is 0 at or below 2^-150, TRY: NULL."""
    if made(node):
        return None
    value, to, safe, style = cast_parts(node)
    if to is None or to.this not in FLOAT_TYPES or style is not None or kind_of(value) in ("date", "time") \
            or (safe and kind_of(value) == "text"):
        return None
    params = [p for p in type_params(to) if isinstance(p, int)]
    real = bool(params) and params[0] <= 24
    if blank_text(value):
        value = num(0)
    elif kind_of(value) == "text":
        tsql = "real" if real else "float"
        text = _const_text(value)
        if text is None:
            w01(rc, "X05")
            return own(_float_text_cast(value, real, rc, safe=False), "X05", tsql, strict=True)
        state, cleaned = _float_text_value(text, real)
        if state == "zero":
            text, state, cleaned = "0", "ok", "0"
        if state == "null":
            rc.refuse("R25", node=node, detail="CAST('%s' AS %s): SQL Server raises Msg 8114 or an overflow there "
                      "(error converting data type varchar to float)" % (text[:40], tsql))
            return None
        value = lit(cleaned)
    family = final_family(sql_type(value)) if kind_of(value) in NUMERIC_KINDS + ("bit",) else None
    if family is not None:
        folded = finalize(value, to, rc, safe=safe, family=family, node=node,
                          fold=not node.meta_get("tsql_v01_value"))
        if isinstance(folded, exp.Literal) or isinstance(folded, exp.Neg):
            value = folded
        elif folded is not None:
            return folded
    if params and params[0] <= 24:
        new = fn("TO_BINARY_FLOAT", value) if rc.oracle else \
            exp.Cast(this=value, to=exp.DataType.build("REAL", dialect="postgres"))
    elif rc.oracle:
        new = fn("TO_BINARY_DOUBLE", value)
    else:
        new = exp.Cast(this=value, to=exp.DataType.build("DOUBLE PRECISION", dialect="postgres"))
    return own(new, "X05", "real" if real else "float", strict=True)


def x00_decimal_cast(node, rc):
    """CAST/CONVERT(x AS decimal | numeric [(p[,s])]). A type without a precision is decimal(18,0) in T-SQL, which
    rounds (CAST(2.5 AS decimal) is 3, measured on SQL Server 2022); the targets keep the fraction (Oracle NUMBER,
    PostgreSQL NUMERIC): the type gets (18,0), also in TRY_CAST. float: SQL Server rounds the binary value of the
    float (``float_to_decimal``; the Oracle and PostgreSQL CAST round a 15-17 digit decimal text: 1.005 is 1.01 on
    PostgreSQL, 1.00 on SQL Server). A CONVERT without a style is a CAST (SQLGlot writes the Oracle TRY_CAST, which
    does not exist). SQL Server ignores the style of a number value (CONVERT(decimal, total_amount, 0) is
    decimal(18,0)). TRY_CAST and TRY_CONVERT of a number are NULL over p - s integral
    digits (``_decimal_try``; Oracle has no TRY_CAST, the PostgreSQL CAST raised); CAST of a text reads the SQL
    Server grammar (``_decimal_text_cast`` with ``safe`` False; a constant text folds, or is refused where SQL
    Server raises Msg 8114 / 8115). TRY_CAST of a text is X08.
    target finalizer (``finalize``): a literal folds through the facts (a float literal is its binary64 value), a
    float rounds its binary value, TRY reads the range of the plan; an exact source keeps the target CAST. A bit
    source goes through the finalizer too (TRY_CAST(CAST(1 AS bit) AS
    decimal(1,1)) is NULL on SQL Server, the PostgreSQL CAST raised its overflow)."""
    if made(node):
        return None
    value, to, safe, style = cast_parts(node)
    if style is not None and kind_of(value) in NUMERIC_KINDS + ("bit",):
        style = None  # SQL Server ignores the style of a conversion of a number to decimal
    if to is None or to.this != T.DECIMAL or style is not None:
        return None
    defaulted = not type_params(to)
    if defaulted:
        to.set("expressions", [exp.DataTypeParam(this=exp.Literal.number(18)),
                               exp.DataTypeParam(this=exp.Literal.number(0))])
        if node.meta_get("tsql_type") is None:
            set_type(node, "decimal(18,0)")
    p, scale = ps_of(to)
    tsql = "decimal(%d,%d)" % (p, scale)
    k = kind_of(value)
    if k in NUMERIC_KINDS + ("bit",):
        final = finalize(value, to, rc, safe=safe, node=node, fold=not node.meta_get("tsql_v01_value"))
        if final is not None:
            return final
    if safe:
        if defaulted:
            rc.applied("X05")
        return None
    if k == "text":
        text = _const_text(value)
        if text is None:
            w01(rc, "X05")
            return own(_decimal_text_cast(value, p, scale, rc, safe=False), "X05", tsql, strict=True)
        folded = finalize(value, to, rc, family="text", text=text, node=node)
        if folded is not None:
            return folded
        rc.refuse("R25", node=node, detail="CAST('%s' AS %s): SQL Server raises Msg 8114 or 8115 there (error "
                  "converting data type varchar to numeric, or an overflow)" % (text[:40], tsql))
        return None
    if defaulted or isinstance(node, exp.Convert):
        return own(exp.Cast(this=value, to=target_type(tsql, rc)), "X05", tsql, strict=True)
    return None


def _typed_number(value, tsql, rc):
    """A folded decimal constant with its target type: ``CAST(<value> AS NUMERIC(p, s))`` / ``NUMBER(p, s)``, so
    that the arithmetic around it is decimal arithmetic (a bare 2147483647 is an integer on PostgreSQL)."""
    return exp.Cast(this=num(value), to=target_type(tsql, rc))


INT_DIGITS = {T.TINYINT: 3, T.UTINYINT: 3, T.SMALLINT: 5, T.INT: 10, T.BIGINT: 19}


def _integral_fits(vtype, p, scale):
    """True when every value of the exact type ``vtype`` (an int type, bit, decimal, money) fits decimal(p, scale)
    after its rounding to ``scale``; False for another type."""
    digits = INT_DIGITS.get(vtype.this) if vtype is not None else None
    if digits is not None:
        return digits <= p - scale
    if kind(vtype) == "bit":
        return p - scale >= 1
    parts = ps_of(vtype) if kind(vtype) in ("decimal", "money") else None
    if not parts:
        return False
    q, t = parts
    return q - t < p - scale or (q - t <= p - scale and t <= scale)


def _decimal_try(value, p, scale, rc, plan):
    """TRY_CAST / TRY_CONVERT(number AS decimal(p,s)): NULL when the value rounded half away
    from zero to s is outside the range of the plan (``tsql_facts.final``: p - s integral digits), as SQL Server
    gives it (Oracle has no TRY_CAST, and the PostgreSQL CAST raised its overflow); a float rounds its binary value
    (``float_to_decimal``). A type that always fits is the CAST alone (the target finalizer folded a literal)."""
    tsql = "decimal(%d,%d)" % (p, scale)
    vtype = sql_type(value)
    top = plan.high + plan.step
    limit = Decimal(top.numerator) / Decimal(top.denominator)
    if _integral_fits(vtype, p, scale):
        return cast_to(value, tsql, rc)
    binary = kind(vtype) == "float" and not exact_float(value, rc)
    if binary:
        rounded = float_to_decimal(value.copy(), 38, scale, rc)
    else:
        rounded = fn("ROUND", value, num(scale))
    inner = case([(compare(exp.LT, fn("ABS", rounded.copy()), exp.Literal.number("1E%d" % (limit.adjusted()))),
                   cast_to(rounded.copy(), tsql, rc))])
    return _binary_range_first(value, limit.adjusted(), inner, rc) if binary else inner


def _binary_below(digits):
    """The text of the largest binary64 value below 10 ** ``digits`` (a decimal literal that both targets read as
    that binary value when they compare it with a float)."""
    bound = 10 ** digits
    value = float(bound)
    if Fraction(value) >= bound:
        value = math.nextafter(value, 0.0)
    return repr(value).replace("e", "E")


def _binary_range_first(value, digits, inner, rc):
    """The TRY form of a float into decimal or money tests the range on the binary
    source first: ``CASE WHEN ABS(value) <= <the largest binary64 below 10 ** digits> THEN inner END``. ``inner``
    builds the exact decimal of the value (``float_to_decimal`` in NUMERIC(38, s)), which overflows on PostgreSQL
    and Oracle for a large value (1E40: numeric field overflow, ORA-01438; about 1E126 and more: ORA-01426 of
    POWER(2, n)) where SQL Server gives NULL. A value above the bound is at least 10 ** digits, outside the range
    of the type, so NULL there is SQL Server's result; a NULL value stays NULL. The bound is a binary64 value on
    both targets: PostgreSQL compares a real with a numeric literal in float8; Oracle converted a NUMBER literal to
    BINARY_FLOAT for a real value, which rounded the bound up to 10 ** digits or above (measured: TRY_CAST(CAST(1E8 AS
    real) AS decimal(38,30)) is NULL on SQL Server and raised
    ORA-01438), so the Oracle bound is a BINARY_DOUBLE literal (``99999999.99999999D``)."""
    bound = _binary_below(digits)
    limit = exp.Var(this=bound + "D") if rc.oracle else num(bound)
    return case([(compare(exp.LTE, fn("ABS", value.copy()), limit), inner)])


MONEY_LITERAL_MAX = Decimal("922337203685477.5807")  # also for -$: -$922337203685477.5808 raises Msg 151 (measured)


def x00_money_literal(node, rc):
    """X05: a money literal of the text ($1.23456; B08 marks it ``tsql_money``) is money: SQL
    Server rounds it half away from zero to 4 decimals ($1.23455 is 1.2346, -$1.23455 is -1.2346, measured on SQL Server
    2022) and raises Msg 151 for one past the money range (R25)."""
    if node.is_string or not node.meta_get("tsql_money"):
        return None
    value = number_value(node)
    if value is None:
        return None
    with localcontext() as context:
        context.prec = 400
        rounded = value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    if abs(rounded) > MONEY_LITERAL_MAX:
        rc.refuse("R25", node=node, detail="the money literal $%s is past the money range (Msg 151 on SQL Server)" %
                  node.name)
    if rounded == value:
        return None
    new = exp.Literal.number(format(rounded, "f"))
    new.meta.update(node.meta)
    return new


def x00_money_cast(node, rc):
    """CAST/CONVERT to money / smallmoney (4 decimals, rounded): ``NUMBER(19, 4)`` / ``NUMERIC(19, 4)`` (SQLGlot
    keeps MONEY: ORA-00902; PostgreSQL money is locale text); a blank text literal is 0.0000. TRY_CAST and TRY_CONVERT
    of a text are X08. The value rounded to 4 decimals is checked against the range of money or smallmoney for a source
    whose range is wider (bigint, a decimal with more integral digits, float, an int into smallmoney: ``_money_fits``),
    which SQL Server raises Msg 8115 outside (NUMERIC(19, 4) and NUMERIC(10, 4) hold more); TRY_CAST of a number is NULL
    there; a float rounds its binary value (``float_to_decimal``); a text reads MONEY_TRY_TEXT (``_money_text_cast``
    with ``safe`` False: '$5' and '1,000' are 5.0000 and 1000.0000 as on SQL Server, '1e5' raises); a constant folds or
    is refused (R25) where SQL Server raises. A number goes through the target finalizer (``finalize``): a literal folds
    through the facts (CAST(1.00105E0 AS smallmoney) is 1.0010: the binary64 value) and one outside
    the range raises at run time (TRY: NULL); the range and its error are the plan of ``tsql_facts.final``."""
    if made(node):
        return None
    value, to, safe, style = cast_parts(node)
    if to is None or to.this not in MONEY_TYPES or style is not None or kind_of(value) in ("date", "time") \
            or (safe and kind_of(value) == "text"):
        return None
    tsql = "money" if to.this == T.MONEY else "smallmoney"
    if blank_text(value):
        return own(num(MONEY_ZERO), "X05", tsql)
    if kind_of(value) == "text":
        text = _const_text(value)
        if text is None:
            w01(rc, "X05")
            return own(_money_text_cast(value, to.this, rc, safe=False), "X05", tsql, strict=True)
        folded = _money_text_value(text, to.this)
        if folded is None:
            rc.refuse("R25", node=node, detail="CAST('%s' AS %s): SQL Server raises Msg 235 or 8115 there (the text "
                      "is no %s value, or it is outside the range)" % (text[:40], tsql, tsql))
            return None
        return own(num(folded), "X05", tsql)
    final = finalize(value, to, rc, safe=safe, node=node, fold=not node.meta_get("tsql_v01_value"))
    if final is not None:
        return final
    return own(cast_to(value, tsql, rc), "X05", tsql, strict=True)


def _money_fits(vtype, to):
    """True when every value of ``vtype`` is inside the range of ``to`` (money or smallmoney) after its rounding to
    4 decimals: the int types of at most 10 digits (money) or 5 (smallmoney), bit, smallmoney, money into money, a
    decimal with at most 14 (money) or 5 (smallmoney) integral digits."""
    if kind(vtype) == "bit" or vtype.this == T.SMALLMONEY or (vtype.this == T.MONEY and to == T.MONEY):
        return True
    return _integral_fits(vtype, 18 if to == T.MONEY else 9, 4)


SMALLMONEY_RANGE = (Decimal("-214748.3648"), Decimal("214748.3647"))


def _smallmoney_guard(value, rc, to=T.SMALLMONEY, low=None, high=None):
    """``CASE WHEN v BETWEEN -214748.3648 AND 214748.3647 THEN v WHEN v IS NOT NULL THEN <overflow> END``; ``to``
    T.MONEY: the range of money; ``low`` and
    ``high``: the range of the plan of the target finalizer (``finalize``)."""
    if low is None:
        _, low, high = MONEY_TRY_RANGE[to]
    copies = [value.copy() for _ in range(4)]
    for copy in copies:
        copy.meta["tsql_made"] = "X05"  # the rules of this walk have seen it
    return case([(exp.Between(this=copies[0], low=num(low), high=num(high)), copies[1]),
                 (not_null(copies[2]), raise_overflow(copies[3], rc, "NUMERIC"))])


def x05_smallmoney_arith(node, rc):
    """X05 (an implicit conversion): +, -, * and / of a smallmoney value and an int or bit value give smallmoney
    (data type precedence), so SQL Server converts the other value to smallmoney and raises Msg 220 / 8115 outside
    -214748.3648 .. 214748.3647 (the targets compute in NUMBER and give a value). The int operand (not a literal in
    the range) gets the range guard. A decimal, money or float operand wins the precedence: no smallmoney range then.
    Not guarded: a result of two values inside the range that leaves it (each guard copies its value, so a guard of
    every intermediate result would grow the SQL with each operator)."""
    if made(node):
        return None
    operands = [node.this, node.expression]
    small = [False, False]
    for index in (1, 0):
        dtype = sql_type(operands[index])
        small[index] = dtype is not None and dtype.this == T.SMALLMONEY
        if not small[index] and _kind_from(operands[index], dtype) not in ("int", "bit", "null"):
            return None
    if not any(small):
        return None
    low, high = SMALLMONEY_RANGE
    changed = False
    for operand, is_small in zip(operands, small):
        value = number_value(operand)
        if is_small or isinstance(operand, exp.Null) or (value is not None and low <= value <= high):
            continue
        wrap_in_place(operand, lambda v: own(_smallmoney_guard(v, rc), "X05", "smallmoney", strict=True))
        changed = True
    if changed:
        rc.applied("X05")
    return None


INT_ARITH_CLASSES = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Neg, exp.Abs)
INT_ARITH_CHECKED = INT_ARITH_CLASSES
def _int_arith_type(node, rc):
    """The int type (``INT_RANGES`` key) of ``node`` when it is an int ``+ - * / %``, unary minus or ABS of the user
    (the node number of P7, not made by a rule, not a written literal that a rule settles), else None."""
    if not isinstance(node, INT_ARITH_CLASSES) or node.meta_get("nid") is None or made(node) \
            or node.meta_get("tsql_rule_made") or node.meta_get("tsql_assign_pending") is not None:
        return None
    dtype = sql_type(node, rc)
    return dtype.this if dtype is not None and dtype.this in INT_RANGES else None


INT_FUNCTION_RANGES = ((exp.Year, (1, 9999)), (exp.Month, (1, 12)), (exp.Day, (1, 31)), (exp.Sign, (-1, 1)),
                       (exp.Ascii, (0, 255)), (exp.Unicode, (0, 1114111)))
DATEPART_RANGES = {"YEAR": (1, 9999), "QUARTER": (1, 4), "MONTH": (1, 12), "DAYOFYEAR": (1, 366), "DAY": (1, 31),
                   "WEEK": (1, 54), "DAYOFWEEK": (1, 7), "WEEKISO": (1, 53), "HOUR": (0, 23), "MINUTE": (0, 59),
                   "SECOND": (0, 59), "MILLISECOND": (0, 999), "MICROSECOND": (0, 999999),
                   "NANOSECOND": (0, 999999900), "TIMEZONE_MINUTE": (-840, 840)}
RANK_FUNCTIONS = (exp.RowNumber, exp.Rank, exp.DenseRank, exp.Ntile)
NARROW_SOURCES = (exp.Column, exp.Cast, exp.TryCast, exp.Convert, exp.Literal, exp.Subquery, exp.Min, exp.Max,
                  exp.Coalesce, exp.Case, exp.If, exp.Nullif, exp.Lag, exp.Lead, exp.FirstValue, exp.LastValue)


def _int_leaf_type(node, rc):
    """The int type of an operand of an int step that is not a step itself, for the range of the steps above it: the
    type of the owner (``sql_type``), but a function whose result the owner types tinyint or smallint is an int (SQL
    Server gives int for YEAR, MONTH, DAY, POWER, ROUND and SIGN of a narrow value) unless it keeps the type of its
    argument (``NARROW_SOURCES``: a column, a CAST, a literal, a subquery, MIN, MAX, ISNULL, COALESCE, CASE, IIF,
    NULLIF, LAG, LEAD, FIRST_VALUE, LAST_VALUE) or a rule wrote its type (the ``tsql_type`` mark: a V01 value, the
    ``~ & | ^`` of K3); None for a bit, a NULL and a value that is not an int."""
    while isinstance(node, exp.Paren):
        node = node.this
    dtype = sql_type(node, rc)
    if dtype is None or dtype.this not in INT_RANGES:
        return None
    source = node.this if isinstance(node, exp.Window) else node
    if INT_RANK[dtype.this] < INT_RANK[T.INT] and not isinstance(source, NARROW_SOURCES) \
            and not node.meta_get("tsql_type"):
        return T.INT
    return dtype.this


def _int_leaf_range(node, rc):
    """The (low, high) values of an operand of an int step that is not a step itself: an integer literal its value ,
    NULL 0 (the step is NULL), YEAR, MONTH, DAY and DATEPART their calendar range (``DATEPART_RANGES``: weekday 1 to
    7, hour 0 to 23), SIGN -1 to 1, ASCII 0 to 255, UNICODE 0 to 1114111, ROW_NUMBER, RANK, DENSE_RANK and NTILE 1 and
    up, LEN and CHARINDEX of a text of declared length n 0 to n, a CAST of an int value to a wider int type the range
    of the value, another int value the range of its type (``_int_leaf_type``), a bit 0 to 1; None when it is not
    known."""
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Null):
        return 0, 0
    if isinstance(node, exp.Literal):
        if node.is_string:
            value = int_text_value(node.name, T.BIGINT)
            return (value, value) if value is not None else None
        value = number_value(node)
        return (int(value), int(value)) if value is not None and value == value.to_integral_value() else None
    for cls, bounds in INT_FUNCTION_RANGES:
        if isinstance(node, cls):
            return bounds
    if isinstance(node, exp.Extract) and isinstance(node.this, exp.Var) \
            and (node.this.name or "").upper() in DATEPART_RANGES:
        return DATEPART_RANGES[node.this.name.upper()]
    if isinstance(node, exp.Window) and isinstance(node.this, RANK_FUNCTIONS):
        return 1, INT_RANGES[T.BIGINT][1]
    if isinstance(node, (exp.Length, exp.StrPosition)):
        length = text_length(sql_type(unwrap_text_cast(node.this), rc))
        if isinstance(length, int):
            return 0, length
    itype = _int_leaf_type(node, rc)
    if itype is not None and isinstance(node, exp.Cast) and isinstance(node.this, exp.Literal):
        bounds = _int_leaf_range(node.this, rc)
        low, high = INT_RANGES[itype]
        if bounds is not None and low <= bounds[0] <= bounds[1] <= high:
            return bounds
    if itype is not None and isinstance(node, exp.Cast) and _int_leaf_type(node.this, rc) is not None \
            and INT_RANK[_int_leaf_type(node.this, rc)] <= INT_RANK[itype]:
        return INT_RANGES[_int_leaf_type(node.this, rc)]
    if itype is not None:
        return INT_RANGES[itype]
    return (0, 1) if kind(sql_type(node, rc)) == "bit" else None


def _int_operands(node):
    operands = [node.this] if isinstance(node, (exp.Neg, exp.Abs)) else [node.this, node.expression]
    out = []
    for child in operands:
        while isinstance(child, exp.Paren):
            child = child.this
        out.append(child)
    return out


def _int_step_type(node, types, rc):
    """The int type of the step ``node`` for its range: the higher type of its operands (a step operand from
    ``types``, else ``_int_leaf_type``), the operand type for ABS, and smallint for the minus of a tinyint (SQL Server
    promotes it); the owner's type (``_int_arith_type``) when an operand type is not known."""
    operands = [types[id(child)] if id(child) in types else _int_leaf_type(child, rc) for child in _int_operands(node)]
    if None in operands:
        return _int_arith_type(node, rc)
    if isinstance(node, exp.Neg):
        return T.SMALLINT if operands[0] in (T.TINYINT, T.UTINYINT) else operands[0]
    return max(operands, key=lambda t: INT_RANK[t])


def _v01_guard_range(node):
    """The (low, high) bounds of the V01 range guard whose value is ``node`` (``tsql._v01_guard``: a CASE
    marked ``tsql_v01_guard``, ``CASE WHEN v BETWEEN low AND high THEN v ELSE CAST(v * 1000 AS DECIMAL(2)) END``, also
    with the value in the inline view ``v01_x`` of ``_v01_once`` and a CAST of the kept value), else None."""
    child, parent = node, node.parent
    while isinstance(parent, exp.Paren) or (isinstance(parent, exp.Cast) and parent.meta_get("tsql_range_checked")):
        child, parent = parent, parent.parent
    guard = None
    if isinstance(parent, exp.Alias) and parent.alias == "v01_x" and isinstance(parent.parent, exp.Select):
        view = parent.parent.parent
        outer = view.parent.parent if isinstance(view, exp.Subquery) and isinstance(view.parent, exp.From) else None
        if isinstance(outer, exp.Select) and len(outer.expressions) == 1:
            guard = outer.expressions[0]
    elif isinstance(parent, exp.Between) and child is parent.this and isinstance(parent.parent, exp.If):
        guard = parent.parent.parent
    elif isinstance(parent, exp.If) and child is parent.args.get("true"):
        guard = parent.parent
    elif isinstance(parent, exp.Mul) and child is parent.this and isinstance(parent.parent, exp.Cast):
        guard = parent.parent.parent
    if not isinstance(guard, exp.Case) or not guard.meta_get("tsql_v01_guard") or len(guard.args.get("ifs") or ()) != 1:
        return None
    inside = guard.args["ifs"][0].this
    if not isinstance(inside, exp.Between):
        return None
    low, high = number_value(inside.args.get("low")), number_value(inside.args.get("high"))
    return (low, high) if low is not None and high is not None else None


def _int_step_range(node, ranges, rc):
    """The (low, high) values of the step ``node`` from the ranges of its operands (a step operand from ``ranges``),
    or None when an operand range is not known. ``a / b`` is at most the size of ``a`` divided by the smallest size of
    ``b`` (1 when the range of ``b`` holds -1, 0 or 1), ``a % b`` at most the size of ``a`` and below the size of
    ``b``."""
    operands = []
    for child in _int_operands(node):
        bounds = ranges[id(child)] if id(child) in ranges else _int_leaf_range(child, rc)
        if bounds is None:
            return None
        operands.append(bounds)
    (a0, a1) = operands[0]
    if isinstance(node, exp.Neg):
        return -a1, -a0
    if isinstance(node, exp.Abs):
        return (a0, a1) if a0 >= 0 else ((-a1, -a0) if a1 <= 0 else (0, max(-a0, a1)))
    (b0, b1) = operands[1]
    if isinstance(node, exp.Add):
        return a0 + b0, a1 + b1
    if isinstance(node, exp.Sub):
        return a0 - b1, a1 - b0
    if isinstance(node, exp.Mul):
        products = (a0 * b0, a0 * b1, a1 * b0, a1 * b1)
        return min(products), max(products)
    size = max(abs(a0), abs(a1))
    if isinstance(node, exp.Div):
        size //= 1 if b0 <= 1 and b1 >= -1 else min(abs(b0), abs(b1))
    else:
        size = min(size, max(abs(b0), abs(b1)))
    return -size, size


def _int_arith_steps(top, rc):
    """The steps of the int expression ``top`` (its nodes of ``INT_ARITH_CLASSES`` that ``_int_arith_type`` types,
    through parentheses), deepest first, each with its int type (``_int_step_type``) and the range of its values
    (``_int_step_range``; one pass, no recursion: a chain of 1,000 steps)."""
    steps, types, ranges, stack = [], {}, {}, [(top, False)]
    while stack:
        node, done = stack.pop()
        if done:
            itype = types[id(node)] = _int_step_type(node, types, rc)
            bounds = _int_step_range(node, ranges, rc)
            if bounds is not None:
                ranges[id(node)] = bounds
            steps.append((node, itype, bounds))
            continue
        stack.append((node, True))
        for child in node.iter_expressions():
            while isinstance(child, exp.Paren):
                child = child.this
            if _int_arith_type(child, rc) is not None:
                stack.append((child, False))
    return steps


FLOAT_STEPS = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Neg, exp.Pow, exp.Sqrt, exp.Ln, exp.Log, exp.Exp,
               exp.Degrees, exp.Radians, exp.Cot, exp.Asin, exp.Acos)
FLOAT_DOMAIN_STEPS = (exp.Sqrt, exp.Ln, exp.Log, exp.Cot, exp.Asin, exp.Acos)
DOUBLE_FUNCTIONS = (exp.Pi, exp.Cot, exp.Degrees, exp.Radians)


def _float_step(node, rc):
    return isinstance(node, FLOAT_STEPS) and not made(node) and kind(sql_type(node, rc)) == "float"


def _binary_double(top, rc):
    """True when the float expression ``top`` reads a BINARY_DOUBLE or BINARY_FLOAT value on Oracle (a float literal
    or float variable value, a float column that is no exact NUMBER or FLOAT column, ``exact_float_column``, a CAST to
    float): a NUMBER computation raises its own errors and has no Infinity or NaN (SQRT(15) needs no guard)."""
    for node in _value_paths(top):
        if float_literal(node):
            return True
        if isinstance(node, DOUBLE_FUNCTIONS) and kind(sql_type(node, rc)) == "float":
            return True
        if isinstance(node, exp.Column) and kind(sql_type(node, rc)) == "float" and not exact_float_column(node, rc):
            return True
        if isinstance(node, (exp.Cast, exp.TryCast)) and node.to is not None and node.to.this in FLOAT_TYPES:
            return True
    return False


def _value_paths(top):
    """The nodes of ``top`` that can give its value: not a condition (a CASE WHEN or IIF test, a predicate, a WHERE
    or FILTER of a subquery), whose float operands never reach the result."""
    stack = [top]
    while stack:
        node = stack.pop()
        yield node
        for child in node.iter_expressions():
            if isinstance(child, (exp.Predicate, exp.Connector, exp.Not, exp.Where, exp.Having, exp.Filter)) \
                    or isinstance(node, exp.If) and child.arg_key == "this":
                continue
            stack.append(child)


def _depth(node):
    depth = 0
    while node.parent is not None:
        node, depth = node.parent, depth + 1
    return depth


def _float_operand(value):
    """``value`` as a float: itself when it is a float, else ``value * 1E0`` (a float literal: the BINARY_DOUBLE or
    DOUBLE PRECISION of the target, so the target converts the number as SQL Server converts a function argument to
    float)."""
    if kind(sql_type(value)) == "float":
        return value
    return own(exp.Mul(this=paren(value), expression=own(num("1E0"), "X05", "float")), "X05", "float")


def x05_log(root, rc):
    """X05: LOG(x, b) and LOG10(x) as SQL Server 2022 computes them: LOG(x, b) is
    LN(x) / LN(b) in float, LOG10(x) the correctly rounded common logarithm; an argument that is no float is converted
    to float first; x <= 0, b <= 0 and b = 1 raise Msg 3623. PostgreSQL: ``LN(x) / LN(CASE WHEN b = 1 THEN 0 ELSE b
    END)`` (its LOG(b, x) takes NUMERIC only, and NUMERIC rounds otherwise: LOG(1000E0, 10) is 2.9999999999999996 on
    SQL Server), LOG10 its LOG of a DOUBLE PRECISION; Oracle: LOG(b, x) of BINARY_DOUBLE values with a base 0 as NaN
    (``x05_float_exit`` raises for its NaN and Infinity; LOG of a base 0 was 0), LOG10 ``TO_BINARY_DOUBLE(LOG(10,
    TO_NUMBER(x)))`` (LOG(10, x) of a BINARY_DOUBLE differs in the last bit for 14 of 24 values; a value outside the
    NUMBER range raises). sqlglot reads LOG10(x) as LOG(x, 10), so the dialect keeps LOG10 (``KEPT_FUNCTIONS``). A
    base with a value that is new at each evaluation is refused on PostgreSQL (it is read twice)."""
    if isinstance(root, (exp.Create, exp.Alter, exp.Drop)):
        return None
    nodes = [n for n in root.find_all(exp.Log, exp.Anonymous)
             if not made(n) and (isinstance(n, exp.Log) or tsql_name(n) == "LOG10")]
    nodes.sort(key=lambda n: -_depth(n))
    for node in nodes:
        if isinstance(node, exp.Log):
            base, value = node.this, node.expression
            if base is None or value is None:
                continue
            if rc.postgres:
                if any(_copy_counts(volatile_counts(base, rc), rc)):
                    rc.refuse("R25", node=node, detail="LOG(x, b) with a base that is new at each evaluation")
                    return None
                b = _float_operand(base.copy())
                x = _float_operand(value.copy())
                safe = case([(is_null(paren(x.copy())), exp.Null()),
                             (compare(exp.EQ, paren(b), num(1)), num(0))], b.copy())
                kept = case([(is_null(paren(b.copy())), exp.Null())], x)
                new = exp.Div(this=fn("LN", kept), expression=fn("LN", safe))
                node.replace(keep_slot(node, own(new, "X05", "float")))
            else:
                b = _float_operand(base.copy())
                node.set("this", case([(compare(exp.EQ, paren(b), num(0)), exp.Var(this="BINARY_DOUBLE_NAN"))],
                                      b.copy()))
                node.set("expression", _float_operand(value.copy()))
            rc.applied("X05")
            continue
        if not node.expressions:
            continue
        value = _float_operand(node.expressions[0].copy())
        if rc.postgres:
            new = fn("LOG", value)
        elif any(_copy_counts(volatile_counts(value, rc), rc)):
            rc.refuse("R25", node=node, detail="LOG10 of a value that is new at each evaluation on Oracle")
            return None
        else:
            new = fn("TO_BINARY_DOUBLE", _o_log10(value))
        node.replace(keep_slot(node, own(new, "X05", "float")))
        rc.applied("X05")
    return None


def _o_log10(value):
    """Oracle: the common logarithm of the BINARY_DOUBLE ``value`` x in NUMBER, so that its BINARY_DOUBLE is the
    correctly rounded value of SQL Server (TO_NUMBER of a BINARY_DOUBLE is its shortest decimal, which moved LOG10 of
    1.0005 by 2E-17): x = m * 2^(e - 52) with e = FLOOR(LOG(2, |x|)) and m = |x| * 2^(52 - e) (two exact power-of-2
    steps; m has at most 17 digits, so TO_NUMBER(m) is exact), then ``LOG(10, m) + (e - 52) * LOG(10, 2)`` in NUMBER.
    A value of 0 or below raises (ORA-01428, as Msg 3623). The value 1 is 0 (finish, FLOATARG-05: the
    NUMBER sum left -6E-38 there, which TO_BINARY_DOUBLE keeps; SQL Server gives 0, so SIGN(LOG10(1)) was -1); for
    every other value the residue is far below half a unit in the last place of the result."""
    size = fn("ABS", value.copy())
    exponent = fn("FLOOR", fn("LOG", exp.Literal.number("2D"), size.copy()))
    shift = exp.Sub(this=num(52), expression=exponent.copy())
    half = fn("FLOOR", exp.Div(this=paren(shift.copy()), expression=num(2)))
    rest = exp.Sub(this=paren(shift.copy()), expression=half.copy())
    mantissa = own(exp.Mul(this=own(exp.Mul(this=size.copy(), expression=fn("POWER", exp.Literal.number("2D"), half)),
                                    "X05", "float"),
                           expression=fn("POWER", exp.Literal.number("2D"), rest)), "X05", "float")
    log = exp.Add(this=fn("LOG", num(10), fn("TO_NUMBER", mantissa)),
                  expression=exp.Mul(this=paren(exp.Sub(this=fn("TO_NUMBER", exponent), expression=num(52))),
                                     expression=fn("LOG", num(10), num(2))))
    fault = fn("LN", exp.Mul(this=fn("LENGTH", lit("x")), expression=num(0)))
    return case([(compare(exp.LTE, paren(value.copy()), num(0)), fault),
                 (compare(exp.EQ, paren(value.copy()), num(1)), num(0))], log)


FLOAT_AGGREGATES = (exp.Sum, exp.Avg, exp.Stddev, exp.StddevPop, exp.StddevSamp, exp.Variance, exp.VariancePop)
FLOAT_AGGREGATE_NAMES = ("STDEVP", "VAR", "VARP")


def _float_aggregate_top(node, rc):
    """The exit of a float aggregate (SUM, AVG, STDEV, STDEVP, VAR, VARP, also DISTINCT, and its OVER form) that
    reads a BINARY_DOUBLE value on Oracle (``_binary_double``) and is not an operand of a float step (the exit of
    that step guards it), else None. An aggregate of PIVOT is no exit: Oracle takes only a bare aggregate there
   ; Q18 writes a PIVOT of a
    float aggregate in the CASE form on Oracle and guards each cell (``float_aggregate_exit``)."""
    if not (isinstance(node, FLOAT_AGGREGATES) or isinstance(node, exp.Anonymous)
            and (node.name or "").upper() in FLOAT_AGGREGATE_NAMES):
        return None
    if node.find_ancestor(exp.Pivot) is not None:
        return None
    top = node.parent if isinstance(node.parent, exp.Window) and node.parent.this is node else node
    parent = top.parent
    while isinstance(parent, exp.Paren):
        parent = parent.parent
    if parent is not None and _float_step(parent, rc) or not isinstance(node, exp.Anonymous) \
            and kind(sql_type(node, rc)) != "float":
        return None
    return top if _binary_double(node, rc) else None


def x05_float_exit(root, rc):
    """X05 on Oracle: a float value is a BINARY_DOUBLE there (a float literal or float variable value is a BINARY_DOUBLE
    literal, ``oracle_literal_sql``), whose IEEE arithmetic gives Infinity or NaN with no error where SQL Server
    raises. Each float expression of the user where it leaves the arithmetic (a top step of ``FLOAT_STEPS``, whose
    parent is no float step: an assignment, a projected column, a compare operand, a function argument, an ORDER BY
    key) that reads a BINARY_DOUBLE value (``_binary_double``: a NUMBER computation raises its own errors) gets
    ``CASE WHEN top IS NAN OR top IS INFINITE THEN <error> ELSE top END``, with the error of SQL Server
    (measured on SQL Server 2022): a top division or modulo by zero divides by zero (Msg 8134, ORA-01476; every top
    division in a select with a GROUP BY whose divisor names a column outside an aggregate, since that column alone
    is no GROUP BY expression: ORA-00979, ``_group_column``), another top division and every other step overflow
    (Msg 8115: ``1E308 * 10``, EXP(1000E0), POWER(10E0, 400); ORA-01438), SQRT, LOG and LOG10 an invalid floating
    point operation (Msg 3623: SQRT(-1E0), LOG(0E0); ORA-01428). POWER raises Msg 3623 for its NaN (POWER(-8E0,
    0.5E0)), Msg 8134 for a base 0 (POWER(0E0, -1E0)) and
    else Msg 8115, and is a top of its own also under another step, as a domain step is.
    The result of a float aggregate is an exit too: it gets the overflow guard, and its input keeps its own. An
    Infinity that leaves the value before an
    exit (``1 / (1E308 * 10)``), a running sum that overflows and comes back in range (the order of the rows decides
    on both engines) and a GROUP BY key (ORA-00979, as for the int guard) are known differences; an expression with a
    value that is new at each evaluation is not guarded (its copies would differ).

    The siblings (FX-03, MX-01, FLOATARG-02, measured on SQL Server 2022):
    DEGREES, RADIANS, COT, ASIN and ACOS are steps too (DEGREES(1E308), COT(0E0) and ACOS(2E0) gave Infinity or NaN
    on Oracle), PI(), COT, DEGREES and RADIANS read a BINARY_DOUBLE there (``DOUBLE_FUNCTIONS``: EXP(PI() * 300) was
    not guarded), a domain step (SQRT, LN, LOG, COT, ASIN, ACOS) is a top of its own also under another step, and the
    tops are guarded inner first, so that ``SQRT(-1E0) * 2`` raises Msg 3623 as SQL Server does (it raised the
    overflow error), build stage 2 (FX-05): the select of ALTER VIEW and a DEFAULT value of CREATE TABLE,
    ALTER TABLE .. ADD and ALTER COLUMN .. SET DEFAULT are guarded too (``_ddl_float_roots``: SQL Server raises Msg
    8115 when it evaluates the default of an inserted row; Oracle stored Infinity); a computed column is guarded by
    K01, which knows the types of its columns (``tsql_dml._computed_column``, ``float_exit_guard``)."""
    if isinstance(root, exp.Create) and (root.kind or "").upper() == "VIEW" \
            and isinstance(root.expression, exp.Query):
        roots = [root.expression]
    elif isinstance(root, (exp.Create, exp.Alter)):
        roots = _ddl_float_roots(root)
    elif isinstance(root, exp.Drop):
        return None
    else:
        roots = [root]
    tops = []
    for scope in roots:
        for node in scope.find_all(*FLOAT_STEPS):
            if not _float_step(node, rc):
                continue
            parent = node.parent
            while isinstance(parent, exp.Paren):
                parent = parent.parent
            if (parent is None or not _float_step(parent, rc) or isinstance(node, FLOAT_DOMAIN_STEPS + (exp.Pow,))) \
                    and node.find_ancestor(exp.Group) is None:
                tops.append(node)
        for node in scope.find_all(exp.AggFunc, exp.Anonymous):
            top = _float_aggregate_top(node, rc)
            if top is not None:
                tops.append(top)
    tops.sort(key=lambda t: -_depth(t))
    changed = False
    for top in tops:
        if any(_copy_counts(volatile_counts(top, rc), rc)) or not _binary_double(top, rc):
            continue
        overflow = raise_overflow(lit("x"), rc)
        if not isinstance(top, FLOAT_STEPS):
            fault = overflow
        elif isinstance(top, FLOAT_DOMAIN_STEPS):
            fault = fn("LN", exp.Mul(this=fn("LENGTH", lit("x")), expression=num(0)))
        elif isinstance(top, (exp.Div, exp.Mod)):
            zero = own(exp.Div(this=num(1), expression=num(0)), "X05", "int")
            fault = zero if _group_column(top, top.expression) else case(
                [(compare(exp.EQ, paren(top.expression.copy()), num(0)), zero)], overflow)
        elif isinstance(top, exp.Pow):
            nan = exp.Is(this=paren(top.copy()), expression=exp.Var(this="NAN"))
            whens = [(nan, _domain_fault(rc))]
            if not _group_column(top, top.this):
                whens.append((compare(exp.EQ, paren(top.this.copy()), num(0)),
                              own(exp.Div(this=num(1), expression=num(0)), "X05", "int")))
            fault = case(whens, overflow)
        else:
            fault = overflow
        tsql = sql_type(top, rc)
        float_exit_guard(top, fault, tsql.sql(dialect="tsql") if kind(tsql) == "float" else "float")
        changed = True
    if changed:
        rc.applied("X05")
    return None


def _group_column(top, operand):
    """True when ``operand`` of the float step ``top`` names a column outside an aggregate and ``top`` is a value of
    the groups of a select with a GROUP BY (not in its WHERE, a join condition or the argument of an aggregate, where
    it is a value of a row): Oracle takes no such column alone there (ORA-00979). A window aggregate or an aggregate
    of a subquery makes no select grouped."""
    select = top.find_ancestor(exp.Select)
    if select is None or select.args.get("group") is None:
        return False
    node = top.parent
    while node is not None and node is not select:
        if _row_aggregate(node) or isinstance(node, (exp.Where, exp.Join)):
            return False
        node = node.parent
    for column in operand.find_all(exp.Column):
        node = column
        while node is not operand and not _row_aggregate(node):
            node = node.parent
        if not _row_aggregate(node):
            return True
    return False


def _row_aggregate(node):
    """True for an aggregate that reads the rows of its group: an aggregate function that is no window function."""
    if not (isinstance(node, exp.AggFunc) or isinstance(node, exp.Anonymous)
            and (node.name or "").upper() in FLOAT_AGGREGATE_NAMES):
        return False
    return not (isinstance(node.parent, exp.Window) and node.parent.this is node)


def float_aggregate_exit(node, rc):
    """The overflow guard of X05 on ``node``, a float aggregate of a float value that a later pass made (a cell of the
    CASE form of Q18, also in its X25 form) and that reads a BINARY_DOUBLE value: True when it guarded it."""
    if any(_copy_counts(volatile_counts(node, rc), rc)) or not _binary_double(node, rc):
        return False
    float_exit_guard(node, raise_overflow(lit("x"), rc), "float")
    rc.applied("X05")
    return True


def float_exit_guard(top, fault, tsql):
    """The float exit guard of X05 in the place of ``top``: ``CASE WHEN top IS NAN OR top IS INFINITE THEN <fault>
    ELSE top END``, typed ``tsql``; a STDEV, STDEVP, VAR or VARP also tests its sums (``_variance_overflow``)."""
    bad = exp.Or(this=exp.Is(this=paren(top.copy()), expression=exp.Var(this="NAN")),
                 expression=exp.Is(this=paren(top.copy()), expression=exp.Var(this="INFINITE")))
    sums = _variance_overflow(top)
    if sums is not None:
        bad = exp.Or(this=bad, expression=sums)
    return wrap_in_place(top, lambda value: own(case([(bad, fault)], value), "X05", tsql, strict=True))


VARIANCE_AGGREGATES = (exp.Stddev, exp.StddevPop, exp.StddevSamp, exp.Variance, exp.VariancePop)


def _variance_overflow(top):
    """``SUM(x * x) IS INFINITE OR SUM(x) * SUM(x) IS INFINITE`` (in the OVER clause of ``top`` when it has one) for
    ``top``, a STDEV, STDEVP, VAR or VARP of one value x without DISTINCT, else None. SQL Server computes the variance
    of a float from SUM(x * x) and SUM(x) * SUM(x) and raises Msg 8115 when one of
    them passes the float range, also for one row, where Oracle STDDEV_SAMP, STDDEV_POP, VAR_SAMP and VAR_POP of a
    BINARY_DOUBLE return NULL, 0 or a finite value. The sums read ``TO_BINARY_DOUBLE(x)``: SQL Server computes the
    variance of a
    real in float (STDEV of a real near 1.96E38 is 1.9629908876152633E38), where the BINARY_FLOAT product x * x of
    Oracle overflows."""
    window = top if isinstance(top, exp.Window) else None
    node = top.this if window is not None else top
    if not (isinstance(node, VARIANCE_AGGREGATES) or isinstance(node, exp.Anonymous)
            and (node.name or "").upper() in FLOAT_AGGREGATE_NAMES + tuple(STDEV_NAMES.values())):
        return None
    args = list(node.expressions) if isinstance(node, exp.Anonymous) else [node.this]
    if len(args) != 1 or args[0] is None or isinstance(args[0], exp.Distinct):
        return None
    value = own(fn("TO_BINARY_DOUBLE", args[0].copy()), "X05", "float", strict=True)

    def over(aggregate):
        if window is None:
            return aggregate
        copy = window.copy()
        copy.set("this", aggregate)
        return copy

    squares = over(exp.Sum(this=exp.Mul(this=paren(value.copy()), expression=paren(value.copy()))))
    total = over(exp.Sum(this=value.copy()))
    return exp.Or(this=exp.Is(this=paren(squares), expression=exp.Var(this="INFINITE")),
                  expression=exp.Is(this=paren(exp.Mul(this=total, expression=total.copy())),
                                    expression=exp.Var(this="INFINITE")))


def _ddl_float_roots(root):
    """The parts of a CREATE or ALTER statement that SQL Server evaluates as values, which the float exit of X05
    guards on Oracle: the select of ALTER VIEW; each DEFAULT value (a column of CREATE TABLE or ALTER TABLE .. ADD,
    ALTER COLUMN .. SET DEFAULT)."""
    if isinstance(root, exp.Alter) and (root.args.get("kind") or "").upper() == "VIEW":
        return [a for a in root.args.get("actions") or () if isinstance(a, exp.Query)]
    out = [c.this for c in root.find_all(exp.DefaultColumnConstraint) if isinstance(c.this, exp.Expression)]
    return out + [a.args["default"] for a in root.find_all(exp.AlterColumn)
                  if isinstance(a.args.get("default"), exp.Expression)]


PG_UNDERFLOW_STEPS = (exp.Mul, exp.Div, exp.Pow, exp.Exp)
PG_UNDERFLOW_LN = "745.1332191019417E0"
PG_EXP_ZERO = "745.1332191019411E0"
PG_POWER_CLAMP = "1E305"
PG_UNDERFLOW_LEVELS = 4
PG_TWO_537 = "4.4989137945431964E161"
PG_TWO_538 = "8.997827589086393E161"


def _pg_float(text, negative=False):
    value = own(exp.Literal.number(text), "X05", "float")
    return exp.Neg(this=value) if negative else value


def _ln_abs(value):
    """``LN(NULLIF(ABS(value), 0))``: NULL for 0 and NULL, else the logarithm of the size (never an error)."""
    return fn("LN", exp.Nullif(this=fn("ABS", value), expression=num(0)))


def _pg_underflow_level(node):
    return max([n.meta_get("tsql_pg_uf") or 0 for n in node.walk()] or [0])


def _pg_source(node):
    """The node under the parentheses and the CASTs to a float type of ``node`` (the value that the target converts
    to its double)."""
    while isinstance(node, exp.Paren) or isinstance(node, exp.Cast) and node.to is not None \
            and node.to.this in FLOAT_TYPES:
        node = node.this
    return node


def _pg_whole(node, kinds=("int", "bit")):
    """True when the value of the operand ``node`` is of one of ``kinds`` before the target makes it a double: an int
    or a bit is 0 or at least 1 in size, a money value 0 or at least 0.0001; also POWER of such a value to a literal
    integer of 0 or more (SQUARE of a bit)."""
    source = _pg_source(node)
    if isinstance(source, exp.Pow):
        power = number_value(source.expression)
        return power is not None and power >= 0 and power == power.to_integral_value() \
            and _pg_whole(source.this, kinds)
    return kind(sql_type(source)) in kinds


def _pg_constant_zero(step, values):
    """For literal operands: True when the IEEE result of ``step`` is 0 from operands that are not 0."""
    try:
        x, y = (float(v) for v in values)
        if x == 0 or isinstance(step, (exp.Mul, exp.Div)) and y == 0:
            return False
        result = x * y if isinstance(step, exp.Mul) else x / y if isinstance(step, exp.Div) else math.pow(x, y)
    except (OverflowError, ValueError, ZeroDivisionError):
        return False
    return result == 0


def _pg_skips(step):
    """True when the step ``step`` cannot give 0 from operands that are not 0, or a literal operand makes the result 0
    by itself: ``x * c`` with ``|c| > 0.5``, ``x / c`` with ``|c| < 2``, ``c / x`` with ``|c| >= 2^-51`` (the result
    is at least 4.9E-324 / 0.5, 4.9E-324 / 2 and 2^-51 / 1.8E308 in size), ``POWER(x, c)`` with ``|c| <= 1``, POWER(0,
    y) and POWER(1, y), ``EXP(c)`` above ``-PG_EXP_ZERO``; a literal 0 or NULL operand; two literal operands whose
    IEEE result is not 0 (``_pg_constant_zero``); a factor that is an int or bit value, a dividend that is an int,
    bit, money or smallmoney value, a divisor or a POWER exponent that is a bit value (``_pg_whole``)."""
    if isinstance(step, exp.Exp):
        value = number_value(_pg_source(step.this))
        return value is not None and value > -Decimal(PG_EXP_ZERO)
    a, b = step.this, step.expression
    if isinstance(a, exp.Null) or isinstance(b, exp.Null):
        return True
    values = [number_value(_pg_source(a)), number_value(_pg_source(b))]
    if None not in values:
        return not _pg_constant_zero(step, values)
    sizes = [None if v is None else abs(float(v)) for v in values]
    if isinstance(step, exp.Mul):
        return any(s is not None and (s == 0 or s > 0.5) for s in sizes) or _pg_whole(a) or _pg_whole(b)
    if isinstance(step, exp.Div):
        return sizes[1] is not None and sizes[1] < 2 or sizes[0] is not None and (
            sizes[0] == 0 or sizes[0] >= 2.0 ** -51) or _pg_whole(a, ("int", "bit", "money")) or _pg_whole(b, ("bit",))
    return sizes[1] is not None and sizes[1] <= 1 or sizes[0] is not None and sizes[0] in (0, 1) \
        or _pg_whole(b, ("bit",))


def pg_underflow_guard(step, rc):
    """The X05 underflow guard of the float step ``step`` on PostgreSQL (``x05_pg_underflow``), or None (no guard: a
    literal operand that keeps the result away from 0, ``_pg_skips``; more than ``PG_UNDERFLOW_LEVELS`` guards
    inside each other, each of which names its operands twice). ``step`` is the node that the guard holds (a copy
    of the user's node)."""
    if _pg_skips(step):
        return None
    level = 1 + max(_pg_underflow_level(step.this), _pg_underflow_level(step.args.get("expression") or exp.Null()))
    if level > PG_UNDERFLOW_LEVELS:
        return None
    a, b = step.this, step.args.get("expression")
    zero, one = _pg_float("0E0"), _pg_float("1E0")
    if isinstance(step, exp.Exp):
        guard = case([(compare(exp.LTE, paren(a.copy()), _pg_float(PG_EXP_ZERO, True)), zero)], step)
    elif isinstance(step, exp.Pow):
        size = fn("GREATEST", fn("LEAST", fn("ABS", b.copy()), _pg_float(PG_POWER_CLAMP)), one)
        times = exp.Mul(this=_ln_abs(a.copy()), expression=exp.Paren(this=exp.Mul(this=fn("SIGN", b.copy()),
                                                                                    expression=size)))
        signed = exp.Mul(this=exp.Pow(this=fn("SIGN", a.copy()), expression=b.copy()), expression=zero)
        guard = case([(compare(exp.LT, times, _pg_float(PG_UNDERFLOW_LN, True)), signed)], step)
    else:
        sizes = (exp.Add if isinstance(step, exp.Mul) else exp.Sub)(this=_ln_abs(a.copy()),
                                                                     expression=_ln_abs(b.copy()))
        factor = case([(compare(exp.LT, sizes, _pg_float(PG_UNDERFLOW_LN, True)), zero)], one)
        guard = type(step)(this=exp.Paren(this=exp.Mul(this=paren(a), expression=factor)), expression=paren(b))
    guard = own(guard, "X05", "float", strict=True)
    guard.meta["tsql_pg_uf"] = level
    return guard


def x05_pg_underflow(node, rc):
    """X05 on PostgreSQL: float8 ``*``, ``/``, POWER and EXP raise 'value out of range: underflow' when the IEEE result
    is 0 although no operand is 0, where SQL Server gives that 0 (1E-300 * 1E-300, 1E-300 / 1E300, EXP(-1000E0),
    POWER(10E0, -400), SQUARE(1E-200), -1E-300 * 1E-300 is -0); a subnormal result is kept on all three. Each such
    float step (not a real one) gets a guard that gives the IEEE zero, else the step itself:

    * ``a * b``, ``a / b``: ``(a * CASE WHEN LN(|a|) +/- LN(|b|) < -745.1332191019417 THEN 0E0 ELSE 1E0 END) * b``
      (``_ln_abs``; the sum of two logarithms is within 2E-13 of the exact value, so the bound is below ln(2^-1075)
      by more than that: the product is then below 2^-1075 and rounds to the zero of its sign; a product within
      5E-13 of 2^-1075 runs as the step, and PostgreSQL raises where it rounds to 0).
    * ``EXP(x)``: 0 for x <= -745.1332191019411 (SQL Server gives 0 there and 4.9E-324 for the next double above
      it, measured; PostgreSQL gave 4.9E-324 for that x and raised for the next one below it).
    * ``POWER(x, y)``: ``POWER(SIGN(x), y) * 0E0`` (the zero of the sign of the result; a negative x with a y that
      is no integer still raises) when ``LN(|x|) * y`` is below the same bound; y is first limited to the sizes 1 to
      1E305, which keeps the product in range and decides nothing else. SQL Server gives 4.9E-324 for 2^-1075 itself
      (POWER(2E0, -1075E0)), PostgreSQL raises: a known difference.

    A step with a literal operand that keeps its result away from 0 has no guard (``_pg_skips``), nor a step whose
    value is new at each evaluation (the guard names each operand twice, as the Oracle exit of ``x05_float_exit``
    does). PostgreSQL plans a constant CASE by its first true condition, so a constant step that underflows is the
    zero of its guard. The new nodes of AVG (``x05_pg_float_avg``) and of the STDEV formula (``_stdev_sums``) get the
    guard where they are made."""
    if not isinstance(node, PG_UNDERFLOW_STEPS) or not _float_step(node, rc) or _real_typed(node):
        return None
    if any(_copy_counts(volatile_counts(node, rc), rc)):
        return None
    return pg_underflow_guard(node.copy(), rc)


def pg_underflow_tree(tree, rc):
    """``tree`` with the guard of ``pg_underflow_guard`` on each float step of PostgreSQL that a rule made in it
    (deepest first)."""
    for node in reversed(list(tree.dfs())):
        if isinstance(node, PG_UNDERFLOW_STEPS) and node.meta_get("tsql_pg_uf") is None \
                and kind(sql_type(node, rc)) == "float" and not _real_typed(node):
            guard = pg_underflow_guard(node.copy(), rc)
            if guard is not None:
                if node is tree:
                    return guard
                node.replace(guard)
    return tree


def x05_pg_float_avg(node, rc):
    """X05 on PostgreSQL:
    PostgreSQL avg(float8) also sums the squares of the values (float8_accum), which overflows for values near 1E200
    although the average is finite: AVG of (1E200, 2E200) raised, SQL Server gives 1.5E200 (and 0 for (1E200,
    -1E200)). SQL Server AVG of a float is SUM / COUNT bit for bit (measured on 6 value sets, also DISTINCT and a
    window ROWS frame; Msg 8115 where the SUM overflows), and so is the PostgreSQL avg (the same sum, divided in C).
    AVG(x) [OVER (..)] of a float is ``CASE WHEN LEAST(ABS(SUM(x)), 1E-300) * 2^538 * 2^537 <= COUNT(x) THEN SUM(x)
    * 0E0 ELSE SUM(x) / COUNT(x) END`` (each with the OVER clause, DISTINCT kept): the float8 division raised its
    underflow where the IEEE quotient is 0 (SQL Server and the native avg give that 0 for an AVG of subnormal
    values). The test is exact: a sum below 1E-300 is k * 2^-1074, the quotient rounds to 0 when 2k <= n, and the
    scaled sum stays below 5E23 (PostgreSQL computes every aggregate of a CASE, so the native avg cannot be a
    branch). Not for a value that is new at each evaluation, nor for a value of a real, int, bit, decimal or money
    source (its squares stay in range). Q18 applies it to each cell of a PostgreSQL PIVOT (``tsql_query._pivot_cell``:
    AVG of (1E200, 2E200) in a PIVOT raised the same overflow)."""
    if made(node):
        return None
    avg = _avg_target(node)
    if avg is None or made(avg) or avg.find_ancestor(exp.Pivot) is not None:
        return None
    value = _agg_arg(avg)
    if kind(sql_type(value)) != "float" or _real_typed(_pg_source(value)) \
            or _pg_whole(value, ("int", "bit", "decimal", "money")) or any(_copy_counts(volatile_counts(avg, rc), rc)):
        return None

    def over(aggregate):
        if not isinstance(node, exp.Window):
            return aggregate
        window = node.copy()
        window.set("this", aggregate)
        return window

    def total():
        return over(exp.Sum(this=avg.this.copy()))

    def count():
        return over(exp.Count(this=avg.this.copy()))

    scaled = exp.Mul(this=exp.Mul(this=fn("LEAST", fn("ABS", total()), _pg_float("1E-300")),
                                  expression=_pg_float(PG_TWO_538)), expression=_pg_float(PG_TWO_537))
    zero = exp.Mul(this=total(), expression=_pg_float("0E0"))
    return own(case([(compare(exp.LTE, scaled, count()), zero)], exp.Div(this=total(), expression=count())), "X05",
               "float", strict=True)


def x05_int_arith(root, rc):
    """X05: SQL Server
    computes ``+ - *``, unary minus and ABS of int values in their int type (the higher of the two,
    ``_int_step_type``: the minus of a tinyint is a smallint, DAY(d) is an int) and raises Msg 8115 when a step
    leaves its range (``s_int * s_int``, ``2147483647 + 1``, ``-s_int`` and ``ABS(s_int)`` of -2147483648, ``s_si +
    s_si`` past smallint, ``s_ti + s_ti`` past 255, ``s_bi * s_bi``), also in INSERT, UPDATE and VALUES. Oracle
    NUMBER never overflows there and PostgreSQL computes a tinyint in SMALLINT, so both stored or showed the value.

    The guard checks the range where an int value leaves the arithmetic: each int expression of the user (a top
    step, whose parent is no int step: an assignment, a projected column, a compare operand, a function argument)
    gets ``CASE WHEN top NOT BETWEEN low AND high THEN <overflow of top> ELSE top END`` in the int type
    of the top, on Oracle for every int type and on PostgreSQL for tinyint (its SMALLINT, INT and BIGINT raise their
    own overflow); the overflow of a NULL is NULL and NOT BETWEEN of NULL is unknown, so a NULL operand gives NULL as
    on SQL Server. The top is named twice, so the SQL grows linearly with the steps. An inner step that leaves its
    range while the top comes back into it (``s_int * s_int - s_int * s_int``) is a known difference: SQL Server
    raises Msg 8115 and the target gives the value. A top whose values stay in its type (``_int_step_range`` from
    the ranges of its operands: a constant of integer literals and V01 values, ``YEAR(d) * 100 + MONTH(d)``,
    ``ROW_NUMBER() OVER (..) - 1``, ``LEN(s) + 1`` of a varchar(n)) gets no guard; a constant top outside it gets its
    overflow.

    A top ``/`` or ``%`` is guarded too. Not guarded: a GROUP BY key (Oracle
    needs the select items built from the bare key: a guarded key gives ORA-00979 for ``SELECT s_si + s_si + 1 ..
    GROUP BY s_si + s_si``, measured on XE), DDL, an expression that
    holds a value that is new at each evaluation (RAND, NEWID; NEXT VALUE FOR on PostgreSQL), whose copies would
    differ, and a top that the V01 range guard of K3 or of a variable already checks in its type
    (``_v01_guard_range``)."""
    if isinstance(root, (exp.Create, exp.Alter, exp.Drop)):
        return None
    tops = []
    grouped = {id(n) for group in root.find_all(exp.Group) for n in group.walk()}
    for node in root.find_all(*INT_ARITH_CLASSES):
        if _int_arith_type(node, rc) is None:
            continue
        parent = node.parent
        while isinstance(parent, exp.Paren):
            parent = parent.parent
        if (parent is None or _int_arith_type(parent, rc) is None) and id(node) not in grouped:
            tops.append(node)
    changed = False
    for top in tops:
        if not isinstance(top, INT_ARITH_CHECKED):
            continue
        steps = _int_arith_steps(top, rc)
        _, itype, bounds = steps[-1]
        if rc.postgres and itype not in (T.TINYINT, T.UTINYINT):
            continue
        low, high = INT_RANGES[itype]
        guarded = _v01_guard_range(top)
        if (bounds is not None and low <= bounds[0] <= bounds[1] <= high) \
                or (guarded is not None and low <= guarded[0] <= guarded[1] <= high):
            continue
        if any(_copy_counts(volatile_counts(top, rc), rc)):
            continue
        whens = [(exp.Not(this=exp.Between(this=top.copy(), low=num(low), high=num(high))),
                  raise_overflow(top.copy(), rc, POSTGRES_INT[itype]))]
        tsql = sql_type(top, rc).sql(dialect="tsql")
        wrap_in_place(top, lambda value: own(case(whens, value), "X05", tsql, strict=True))
        changed = True
    if changed:
        rc.applied("X05")
    return None


# -- the conversion owner ------------------------------------------------

CONVERSION_RECIPES = {
    "x05_cast_int": ("X05", x05_cast_int), "x07_cast_text_int": ("X07", x07_cast_text_int),
    "x08_try_cast": ("X08", x08_try_cast), "x17_cast_bit": ("X17", x17_cast_bit),
    "x09_cast_text": ("X09", x09_cast_text), "x24_cast_uuid": ("X24", x24_cast_uuid),
    "x00_float_cast": ("X05", x00_float_cast), "x00_money_cast": ("X05", x00_money_cast),
    "x00_decimal_cast": ("X05", x00_decimal_cast)}
LOWERING_IDS = ("X17", "X05", "X07", "X08", "X24", "X09")
UNTYPED_RECIPES = {"int": "x05_cast_int", "bit": "x17_cast_bit", "decimal": "x00_decimal_cast",
                   "money": "x00_money_cast", "float": "x00_float_cast", "text": "x09_cast_text",
                   "date": tsql_convert.RECIPE_DATE, "time": tsql_convert.RECIPE_DATE}
SOURCE_FORM_KINDS = ("int", "decimal", "money", "float", "date")
STYLE_FREE_TARGETS = ("int", "decimal", "money", "float", "bit", "uuid")
STYLE_FREE_TEXT_SOURCES = ("int", "bit", "decimal", "text", "uuid")
NOT_CERTIFIED = ("the conversion of %s to %s is not proven on %s (the conversion table tsql_convert_allow.py has no "
                 "entry for it in %s mode, syntax %s)")
CAST_COVERAGE = "internal: %s (cast coverage: the conversion owner did not lower it)"
UNTYPED_DETAIL = ("the type of %s is unknown here (a table without column types, W19, or a function without a type "
                  "rule), and SQL Server's conversion to %s depends on it: CAST a value of a known type, or read a "
                  "table of the catalogue")


def _type_text(dtype):
    return dtype.sql(dialect="tsql").lower() if dtype is not None else "a value of unknown type"


def source_form(value, rc, number=False):
    """The form of a source value that the lowerings of a number or date type read: on PostgreSQL a bit value that is a
boolean there (``bit_boolean``: a bit column,
    a comparison; not the INT of a bit variable) is ``CAST(v AS INT)`` first, typed bit (PostgreSQL has a cast from
    boolean to integer only: CAST(boolean AS SMALLINT | NUMERIC | DOUBLE PRECISION) raises, also in the union cast of
    a set operation). ``number``: a D rule reads the bit as a number (D21, a bit into datetime: days since
    1900-01-01, the write matrix measured it): ``CAST(v AS INT)`` on both targets, typed int. ``value`` itself
    elsewhere."""
    if number:
        return own(cast_to(value, "int", rc), "X05", "int", strict=True)
    if rc.postgres and bit_boolean(value, rc):
        return own(exp.Cast(this=value, to=exp.DataType.build("INT", dialect="postgres")), "X05", "bit", strict=True)
    return value


def _date_rule_takes(node, value, to, rc):
    """True when a D rule of ``tsql_dates`` lowers the cast ``node`` later in P9: D23 for a text type (the date or
    time value has a text kind), else the D rule that ``classify_cast`` names (not one that the negative control
    disabled)."""
    from . import tsql_dates
    if kind(to) == "text":
        return tsql_dates.text_kind(value, rc)[0] is not None and "D23" not in rc.disabled
    found = tsql_dates.classify_cast(node, rc)
    return found is not None and found[0] not in rc.disabled


def _strip_style(node, value, to, stype, style, rc):
    """CONVERT with a style: SQL Server reads no style for a number, bit or uniqueidentifier
    target and for the text of an int, bit, decimal, text or uniqueidentifier value (style 0 is the default of
    money and float too): the style goes, and the CONVERT is a CAST. Another style of a money or float value refuses
    (R25: its text is not built here). A date or time style stays for the D rules (D16). True when it went."""
    target_kind, source_kind = kind(to), kind(stype)
    if target_kind in STYLE_FREE_TARGETS or (target_kind == "text" and source_kind in STYLE_FREE_TEXT_SOURCES) or (
            target_kind == "text" and source_kind in ("money", "float") and int_value(style) == 0):
        node.set("style", None)
        return True
    if target_kind == "text" and source_kind in ("money", "float"):
        rc.refuse("R25", node=node, detail="CONVERT(%s, <a %s value>, %s): SQL Server writes the text of that style, "
                  "which this translation does not make" % (_type_text(to), source_kind, style.sql(dialect="tsql")))
    return False


def _conversion(node, rc):
    """The decision of the conversion owner for the cast ``node`` (CAST, TRY_CAST, CONVERT, TRY_CONVERT; also a cast
    of the conversion point, ``tsql_cast_src`` "assign" or "edge"): (recipe, rule id, entry). The entry of
    ``tsql_convert.lookup`` for (``sql_type`` of the value, the target type, the target, the mode, the syntax class)
    decides: no entry or ``RECIPE_REFUSE`` refuses (R25), ``RECIPE_NATIVE`` keeps the target CAST, ``RECIPE_DATE``
    leaves the cast to the D rule that takes it (refused when none does), another recipe is the X rule function of
    ``CONVERSION_RECIPES``. NULL gets the recipe of its target family (``UNTYPED_RECIPES``: its result is the NULL of
    the target type whatever its own type). A value whose source has no type (W19: a table that the catalogue does
    not hold, an untyped statement; a function without a type rule: ``_unknown_source``) is refused: SQL Server's
    conversion depends on the source type (a text
    grammar, a number rounding, a date style), which nobody knows there. A value that the type owner does not type
    although its parts are typed (a node that a rule made) keeps the base path of its target family (a residual). A
    NEXT VALUE FOR
    of a sequence that the catalogue does not declare is an exact integer of some type: its conversion depends only
    on the value, so it is converted as the assumed bigint of the range guard (``_write_function_type``, the mark
    ``tsql_seq_assumed``). The kept and the D-rule casts get the lowered mark here.

    Every lookup names the source shape (``tsql_edges.cast_shape``: the edge shape of a cast of the
    edge pass, else ``shape_of`` of the value), so a family that the generated table certifies or refuses for one
    shape only decides by the shape that the value has. A cast of the edge pass (``tsql_cast_src``
    "implicit:<context>", ``tsql_edges.implicit_context``) is looked up in its edge context on
    ``tsql_edges.edge_table`` (the entries of the edge contexts before the generated table; a context falls back to
    the CAST entry of the pair), and so is an assignment of the conversion point (``tsql_cast_src`` "assign"). A
    date or datetime2 value of a result edge or
    an assignment into datetime or smalldatetime gets the range guard of policy E3 first
    (``tsql_edges.range_guard``, built in the owner scope of its recipe), which the D14 cast then lowers. The source
    type is the source fact of the edge pass (``tsql_edges.cast_source_type``: the T-SQL type of the value before a
    rule lowered it), else ``sql_type`` of the value."""
    value, to, safe, style = cast_parts(node)
    if value is None or to is None or parser_text_cast(node):
        node.meta["tsql_lowered"] = "untouched"
        return ("untouched", None, None)
    stype = tsql_edges.cast_source_type(node) or sql_type(value)
    if style is not None and stype is not None and _strip_style(node, value, to, stype, style, rc):
        style = None
    syntax = node.meta_get("tsql_cast_src") or ("try_cast" if safe else "cast")
    context = tsql_edges.implicit_context(node)
    table = None
    if context is not None:
        syntax, table = context, tsql_edges.edge_table()
    elif syntax == "assign":
        context, table = syntax, tsql_edges.edge_table()
    entry = None
    if isinstance(value, exp.Null) or null_constant(value):
        recipe = UNTYPED_RECIPES.get(kind(to), tsql_convert.RECIPE_NATIVE)
    else:
        if stype is None and isinstance(value, exp.NextValueFor) and not value.args.get("order"):
            stype = _write_function_type(value)
            set_type(value, stype)
        if stype is None and _unknown_source(value, rc):
            rc.refuse("R25", node=node, detail=UNTYPED_DETAIL % (value.sql(dialect="tsql")[:60], _type_text(to)))
            return ("refused", None, None)
    if stype is None:
        recipe = UNTYPED_RECIPES.get(kind(to), tsql_convert.RECIPE_NATIVE)
    elif not (isinstance(value, exp.Null) or null_constant(value)):
        shape = tsql_edges.cast_shape(node, value)
        entry = tsql_convert.lookup(stype, to, rc.target, rc.mode, syntax, table=table, shape=shape)
        if entry is not None and entry.syntax in ("assign", "edge") and entry.recipe in (
                tsql_convert.RECIPE_NATIVE, tsql_convert.RECIPE_LATER):
            entry = tsql_convert.lookup(stype, to, rc.target, rc.mode, "cast", shape=shape)
        if entry is None:
            rc.refuse("R25", node=node, detail=NOT_CERTIFIED % (_type_text(stype), _type_text(to), rc.target, rc.mode,
                                                                syntax))
            return ("refused", None, None)
        recipe = entry.recipe
        if recipe == tsql_convert.RECIPE_REFUSE:
            rc.refuse("R25", node=node, detail="the conversion of %s to %s: %s" % (
                _type_text(stype), _type_text(to), entry.validation or "the conversion table refuses it"))
            return ("refused", None, None)
        if recipe == tsql_convert.RECIPE_DATE and kind(stype) == "bit" and kind(to) == "date":
            value = wrap_in_place(value, lambda v: source_form(v, rc, number=True))
        if recipe == tsql_convert.RECIPE_DATE and tsql_edges.needs_guard(stype, to, context):
            with tsql_owner.owner_scope(recipe):
                value = wrap_in_place(value, lambda v: tsql_edges.range_guard(v, to, rc))
        if recipe == tsql_convert.RECIPE_DATE:
            value = _clob_text(value, to, recipe, "D17", rc)
        if recipe == tsql_convert.RECIPE_DATE and not _date_rule_takes(node, value, to, rc):
            rc.refuse("R25", node=node, detail="the conversion of %s to %s needs a date rule, and none takes this form"
                      % (_type_text(stype), _type_text(to)))
            return ("refused", None, None)
    if recipe in (tsql_convert.RECIPE_NATIVE, tsql_convert.RECIPE_DATE):
        node.meta["tsql_lowered"] = recipe
        return (recipe, None, entry)
    if recipe not in CONVERSION_RECIPES:
        rc.refuse("R25", node=node, detail=CAST_COVERAGE % ("the recipe %s of the conversion table is not a lowering"
                                                            % recipe))
        return ("refused", None, None)
    return (recipe, CONVERSION_RECIPES[recipe][0], entry)


def _unknown_source(value, rc):
    """True when the type of ``value`` is unknown because the translator has no type for its source: the statement is untyped
(W19 for every table, or qualify failed), a column of it reads a table
    that the catalogue does not hold (W19), or it holds a call of a function without a type rule (a UDF
    ``dbo.fn(..)``, an unknown function name). A value that the type owner merely does not type (a node that a rule
    made from typed parts, a target function that V01 wrote: ``tsql_raw``) keeps the base path.

    A column of the user's text that has no type and whose
    binding is unknown (``_unbound_column``: a bare name that an unknown relation or two relations may hold, a table
    function other than STRING_SPLIT, a PIVOT output) or whose source items have an unknown source is unknown too;
    it no longer takes the base lowering of its target family."""
    if not rc.typed or (rc.untyped_tables and "all tables" in rc.untyped_tables):
        return True
    missing = {str(t).lower() for t in rc.untyped_tables or ()}
    for node in value.walk():
        if isinstance(node, (exp.Dot, exp.Anonymous)) and not made(node) and not node.meta_get("tsql_raw"):
            return True
        if missing and isinstance(node, exp.Column) and node.table and node.table.lower() in missing:
            return True
        if missing and isinstance(node, exp.Column) and not node.table and rc.column(node) is None:
            return True
        if isinstance(node, exp.Column) and _unbound_column(node, rc):
            return True
    return False


UNBOUND_DEPTH = 8


def _unbound_column(column, rc, depth=0):
    """True for a column of the user's text without a type whose source is unknown (``_unknown_source``): no
    binding, a source item with an unknown source, an output behind a ``*`` that no relation shows, a STRING_SPLIT
    of a string of unknown type. Not for a column that a rule made, a catalogue column, a name of NEXT VALUE FOR,
    OUTPUT or MERGE ``$action``, the DEFAULT keyword and a typed column."""
    if made(column) or column.meta_get("tsql_raw") or isinstance(column.this, exp.Star) or not column.name \
            or column.meta_get("tsql_col") is not None or column.meta_get("tsql_expr_typing"):
        return False
    if column.find_ancestor(exp.NextValueFor, exp.Returning) is not None or column.name.lower() == "$action" or (
            column.name.upper() == "DEFAULT" and not column.table and not column.this.args.get("quoted")):
        return False
    if sql_type(column) is not None:
        return False
    binding = tsql_binding.binding_of(column, rc)
    origin = binding.origin if binding is not None else None
    if origin is None:
        return True
    if origin.kind == "catalogue":
        return False
    if depth >= UNBOUND_DEPTH:
        return True
    if origin.kind == "derived" and origin.index is None:
        inner = tsql_binding.through_star(origin, rc)
        return inner is None or (inner.origin.kind != "catalogue" and _unbound_items(inner.origin, column, rc, depth))
    return _unbound_items(origin, column, rc, depth)


def _unbound_items(origin, column, rc, depth):
    """True when the output of ``origin`` (a relation binding) has an item with an unknown source, or no items."""
    if origin.kind == "function":
        return split_output_type(origin.source, origin.columns, origin.name) is None
    items = _source_output_items(origin)
    if items is None:
        return True
    column.meta["tsql_expr_typing"] = True
    try:
        for item in items:
            if null_constant(item):
                continue
            for node in item.walk():
                if isinstance(node, (exp.Dot, exp.Anonymous)) and not made(node) and not node.meta_get("tsql_raw"):
                    return True
                if isinstance(node, exp.Column) and _unbound_column(node, rc, depth + 1):
                    return True
    finally:
        column.meta.pop("tsql_expr_typing", None)
    return False


def _source_output_items(binding):
    """The items of the output of a relation binding in every branch and row (``derived_outputs``), or None when they
    are unknown (an output behind a ``*``, a branch that is no SELECT or VALUES, a STRING_SPLIT output)."""
    if binding.kind not in ("derived", "values") or binding.index is None:
        return None
    holder = binding.source.parent if isinstance(binding.source.parent, exp.CTE) else binding.scope
    if holder is None:
        return None
    _, rows, complete = derived_outputs(holder)
    if not rows or not complete or any(binding.index >= len(row) for row in rows):
        return None
    return [row[binding.index].unalias() for row in rows]


def _volatile_names(value, rc):
    """The volatile counts of ``value`` that a copy can change, or
    None when the statement holds no random or sequence value (the counts of P8, ``volatile_start``)."""
    start = rc.data.get("volatile_start")
    if start is not None and not any(_copy_counts(start, rc)):
        return None
    counts = _copy_counts(volatile_counts(value, rc), rc)
    return counts if any(counts) else None


def lower_cast(node, rc, rule_id=None):
    """The one conversion rule of P9: every CAST, TRY_CAST, CONVERT and
    TRY_CONVERT that no rule made goes through the conversion table (``_conversion``), and the X rule function that
    the table names lowers it; the table is the only place that names a lowering for a type pair, and a pair that it
    does not certify is refused, never left to the native CAST of the target. It is registered once for each rule id
    of its lowerings (``LOWERING_IDS``, in the order of the base): the first registration that sees the cast
    decides (the decision stays in ``meta["tsql_conversion"]``), the registration of the recipe's id applies it,
    so the applied rules, the volatile counts of ``once_rules`` ("X05: a range check") and the negative
    controls keep the rule ids of the base (a disabled lowering leaves its casts without the lowered mark, and
    ``final_cast_check`` refuses them). Before the lowering: ``source_form`` for a number or date target. After it:
    ``once_value`` of the value when the entry says that its recipe can name the value more than once
    (``copies`` > 1) and the lowered form does name a random or sequence value of it more often (the counts of group
    GE; the copies of a recipe depend on the engine, the source and the parameters, and the seed gives an upper
    bound). A D rule lowers a ``RECIPE_DATE`` cast later, and the rule check of ``once_rules`` counts its copies. The
    result (or the kept cast) carries ``meta["tsql_lowered"]``, the recipe name. The lowering runs in the scope of
    the conversion owner."""
    if made(node):
        return None
    decided = node.meta_get("tsql_conversion")
    if decided is None:
        decided = _conversion(node, rc)
        node.meta["tsql_conversion"] = decided
    recipe, recipe_id, entry = decided
    if recipe_id is None or (rule_id is not None and rule_id != recipe_id):
        return None
    value, to, _, _ = cast_parts(node)
    formed = False
    if kind(to) in SOURCE_FORM_KINDS and rc.postgres and bit_boolean(value, rc):
        value = wrap_in_place(value, lambda v: source_form(v, rc))
        rc.applied(recipe_id)
        formed = True
    before = _volatile_names(value, rc) if entry is not None and entry.copies > 1 else None
    with tsql_owner.owner_scope(recipe):
        value = _clob_text(value, to, recipe, recipe_id, rc)
        if formed and recipe == "x05_cast_int" and to.this == T.INT and tsql_edges.implicit_context(node):
            new = set_type(value, to.copy())
        else:
            new = CONVERSION_RECIPES[recipe][1](node, rc)
    if before is not None and new is not None and _volatile_copied(
            before, _copy_counts(volatile_counts(new, rc), rc)) is not None:
        once_value(value, rc)
    (new if new is not None else node).meta["tsql_lowered"] = recipe
    return new


CLOB_TEXT_KINDS = ("date", "time", "bit")


def _max_text(value):
    """True for a value of a max text type (varchar(max), nvarchar(max), text, ntext): a CLOB on Oracle, which the
    date and time parse (TO_TIMESTAMP) and the bit test (=) do not take: ``lower_cast`` reads it through ``TO_CHAR``
    (a text over 4,000
    bytes raises ORA-22835 there; such a text is no date, time or bit)."""
    dtype = sql_type(value)
    return dtype is not None and (dtype.this == T.TEXT or kind(dtype) == "text"
                                  and text_length(dtype) == "max")


def _clob_text(value, to, recipe, rule_id, rc):
    """Oracle: ``TO_CHAR(value)`` for a max text value (``_max_text``) converted to a date, time or bit type, in the
    scope of the conversion owner; the value itself else."""
    if not (rc.oracle and kind(to) in CLOB_TEXT_KINDS and _max_text(value)):
        return value
    with tsql_owner.owner_scope(recipe):
        value = wrap_in_place(value, lambda v: own(fn("TO_CHAR", v), rule_id, "nvarchar(4000)"))
    rc.applied(rule_id)
    return value


def _lowering(rule_id):
    def rule(node, rc):
        return lower_cast(node, rc, rule_id)
    rule.__name__ = "lower_cast_%s" % rule_id.lower()
    return rule


PG_NO_BOOLEAN_CAST = frozenset({T.SMALLINT, T.TINYINT, T.UTINYINT, T.BIGINT, T.DECIMAL, T.DOUBLE, T.FLOAT, T.MONEY,
                                T.SMALLMONEY})


def _pg_boolean(node):
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, (exp.Predicate, exp.Connector, exp.Not, exp.Boolean)):
        return True
    return bit_value(node) and not _pg_integer_form(node)


def pg_cast_sql(generator, node):
    """The PostgreSQL 16 cast hook for bit and boolean: PostgreSQL
    has a cast from boolean to integer only, so a CAST of a boolean value (a bit column, a comparison, TRUE / FALSE;
    not the INT of a bit variable) to SMALLINT, BIGINT, NUMERIC, DOUBLE PRECISION or REAL is written through INT
    (``CAST(CAST(b AS INT) AS SMALLINT)``), the value SQL Server gives (1 or 0). Every other CAST is the generator's."""
    to = node.args.get("to")
    if isinstance(to, exp.DataType) and to.this in PG_NO_BOOLEAN_CAST and isinstance(node.this, exp.Expression) \
            and _pg_boolean(node.this):
        return "CAST(CAST(%s AS INT) AS %s)" % (generator.sql(node, "this"), generator.sql(node, "to"))
    return generator.cast_sql(node)


FLOAT_LITERAL_TEXT = re.compile(r"(?:[0-9]+\.?[0-9]*|\.[0-9]+)[eE][+-]?[0-9]+")
WIDE_INT_RANGE = (2147483648, 9223372036854775807)
ARITHMETIC_OPERATORS = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)


def user_number_literal(node):
    """True for a number literal of the user's T-SQL text or a copy of one (the node number of P7, not a node that a
    rule made: ``tsql_rule_made``); a literal that a rule builds (the bounds of a range guard, ``1E19`` of a decimal
    check) is the rule's own NUMBER constant."""
    return isinstance(node, exp.Literal) and not node.is_string and node.meta_get("nid") is not None \
        and not node.meta_get("tsql_rule_made") and not node.meta_get("tsql_money")


def float_literal(node):
    """True for a T-SQL float literal (a number with an exponent: ``1E-300``, ``2.5e0``) of the user, or a number
    literal that a rule typed float (the ``tsql_type`` mark: the value of a V01 float variable, which V01 writes
    without its exponent), that is still a float (``sql_type``: a rule that typed the literal otherwise is followed)."""
    if not isinstance(node, exp.Literal) or node.is_string or kind(sql_type(node)) != "float":
        return False
    return bool(node.meta_get("tsql_type")) or (
        user_number_literal(node) and FLOAT_LITERAL_TEXT.fullmatch(node.name or "") is not None)


def _double_text(text):
    """The shortest text of the double value of the number text ``text`` (``1e-300`` for the 300 decimals that V01
    writes), or None when it is not a finite double."""
    try:
        value = float(Decimal(text))
    except (InvalidOperation, ValueError, OverflowError):
        return None
    return repr(value) if value not in (float("inf"), float("-inf")) else None


def subnormal_literal(node):
    """True for a float literal whose text is not 0 and whose binary64 value is below ``DBL_MIN`` in size (subnormal,
    or 0 below the binary64 range): SQL Server reads it as 0, the targets
    keep the subnormal value and raise for a value below the range (ORA-01426, PostgreSQL 'out of range')."""
    try:
        number = Decimal(node.name)
        value = float(number)
    except (InvalidOperation, ValueError, OverflowError):
        return False
    return number != 0 and abs(value) < float(DBL_MIN)


def _literal_precision(text):
    """The precision that SQL Server gives the number literal ``text`` without an exponent: its integer digits after
    the leading zeros and all its fraction digits (0 for another text)."""
    found = re.fullmatch(r"([0-9]*)(?:\.([0-9]*))?", text or "")
    if found is None:
        return 0
    return len(found.group(1).lstrip("0")) + len(found.group(2) or "")


def zero_subnormal_literals(root, rc=None):
    """P5: a
    float literal of the user's text whose binary64 value is subnormal is 0 there (``SELECT 1E-310``, ``DECLARE @f
    float = 1E-310``), while a computed value keeps it (``DECLARE @f float = 1E-300 * 1E-10`` is 1E-310): the literal
    becomes 0E0 before V01 folds, so a value that V01 computes is written as it is (the generators zeroed every
    subnormal literal, also the value that V01 wrote for the product). A literal below the binary64 range is 0E0 too
    (``subnormal_literal``).

    A float
    literal above the binary64 range is Msg 168 when SQL Server compiles the batch, also in a predicate that no row
    reaches and in TRY_CAST (1E309, -1E309, 1.8E308, 100E307, 1E99999, 1.7976931348623159E308; the text
    1.797693134862315807E308 rounds to the maximum, 1.797693134862315808E308 does not): with ``rc``, R25 with that
    message. Oracle raised ORA-01426 and PostgreSQL 'out of range' (an error class that is no Msg 168). A number
    literal without an exponent whose precision passes 38 is Msg 1007 there (``_literal_precision``: 39 integer
    digits, 0. and 39 fraction digits, 1. and 38 zeros, also in a predicate that no row reaches and in TRY_CAST; 38
    digits and leading zeros are read), where both targets returned the number: R25 with that message."""
    for node in list(root.find_all(exp.Literal)):
        if node.is_string:
            continue
        if rc is not None and not node.meta_get("tsql_money") and _literal_precision(node.name) > 38:
            rc.refuse("R25", node=node, detail="SQL Server raises an error here (Msg 1007: the number '%s' is out of "
                                               "the range for numeric representation (maximum precision 38))"
                                               % node.name[:40])
        if not FLOAT_LITERAL_TEXT.fullmatch(node.name or ""):
            continue
        if rc is not None and _double_text(node.name) is None:
            rc.refuse("R25", node=node, detail="SQL Server raises an error here (Msg 168: the floating point value "
                                               "'%s' is out of the range of computer representation (8 bytes))"
                                               % node.name[:40])
        if subnormal_literal(node):
            new = exp.Literal.number("0E0")
            new.meta.update(node.meta)
            node.replace(new)
    return None


def number_holds(text):
    """True when an Oracle NUMBER holds the value of the number text ``text`` (0, or 38 significant digits or fewer
    with a decimal exponent from -130 to 125)."""
    try:
        value = Decimal(text)
    except (InvalidOperation, ValueError):
        return False
    if not value.is_finite():
        return False
    if value == 0:
        return True
    return len(value.normalize().as_tuple().digits) <= 38 and -130 <= value.adjusted() <= 125


def oracle_literal_sql(generator, node):
    """The owner of the Oracle spelling of a T-SQL float literal: a BINARY_DOUBLE
    literal (``1.5E0D``), the binary64 value that SQL Server rounds the literal to (``9007199254740993E0 =
    9007199254740992E0`` is true there; a NUMBER literal kept the decimal text and was false). The Infinity and NaN
    of its arithmetic raise where the value leaves the arithmetic (``x05_float_exit``). A float value that a rule
    wrote without an exponent (V01: DECLARE @f float = 1E-300 gave 300 decimals, ORA-00923, and 1E308 309 digits,
    ORA-01426) is the shortest text of its double. Every other literal is the generator's."""
    text = generator.literal_sql(node)
    if not float_literal(node):
        return text
    if FLOAT_LITERAL_TEXT.fullmatch(node.name or "") is None:
        text = _double_text(node.name) or text
    return text + ("F" if node.meta_get("tsql_v01_real") else "D")


def _decimal_operand(node):
    """True when the integer literal ``node`` (under its parentheses and its minus) is a decimal operand of + - * / %:
    ``-2147483648`` is an int (``sql_type``), so its literal stays."""
    operand = node
    while isinstance(operand.parent, (exp.Paren, exp.Neg)):
        if kind(sql_type(operand.parent)) != "decimal":
            return False
        operand = operand.parent
    return isinstance(operand.parent, ARITHMETIC_OPERATORS)


def postgres_literal_sql(generator, node):
    """SQL Server types an integer literal
    past the int range as decimal(p,0) (``sql_type``), PostgreSQL types one up to 9223372036854775807 as bigint. An
    operand of + - * / % then overflows the bigint range on PostgreSQL where SQL Server computes the decimal
    (``SELECT 9223372036854775807 + 1`` is 9223372036854775808 on SQL Server and Oracle, 'bigint out of range' on
    PostgreSQL): such a user literal is ``CAST(n AS NUMERIC)`` there. A literal in a comparison, an IN list, a TOP or
    a function keeps its bigint form (PostgreSQL compares a bigint and a numeric by value, and a bigint key keeps its
    index). A float literal or float variable value is a double precision value."""
    text = generator.literal_sql(node)
    if float_literal(node):
        if FLOAT_LITERAL_TEXT.fullmatch(node.name or "") is None:
            text = _double_text(node.name) or text
        return "CAST(%s AS DOUBLE PRECISION)" % text
    if not user_number_literal(node) or not re.fullmatch(r"[0-9]+", node.name or "") \
            or not WIDE_INT_RANGE[0] <= int(node.name) <= WIDE_INT_RANGE[1] or kind(sql_type(node)) != "decimal" \
            or not _decimal_operand(node):
        return text
    return "CAST(%s AS NUMERIC)" % text


def _assign_entries(value, vtype, dtype, rc):
    """The "assign" entries of a value of ``vtype`` written into ``dtype`` on the targets, looked up with the shape of
    ``value`` (``tsql_edges.write_shape``), as the conversion owner looks up the CAST of the conversion point: the
    generated table certifies the assign entry of a planned pair per shape and refuses its entry with no shape (found with the generated table: ``a int DEFAULT 0`` became ``DEFAULT CAST(0 AS
    NUMBER(10))``)."""
    engines = (rc.target,) if rc is not None else tsql_convert.TARGETS
    vtype, dtype = tsql_convert.exact_type(vtype), tsql_convert.exact_type(dtype)
    shape = tsql_edges.write_shape(value) if value is not None else tsql_convert.SHAPE_ANY
    return [tsql_convert.lookup(vtype, dtype, engine, "write", "assign", shape=shape) for engine in engines]


def _stored_apart(value, vtype, dtype):
    """A bit of a derived source written into a bit column: a bit variable there is an INT on PostgreSQL, a column a
    boolean, so the CAST (X17) writes it."""
    return kind(vtype) == "bit" and kind(dtype) == "bit" and isinstance(value, exp.Column) \
        and derived_column_type(value) is not None


def _clock_fraction(value, vtype, dtype):
    """A clock function into a datetime2 column keeps the server's own fraction (the targets keep theirs)."""
    return vtype.this == T.DATETIME2 and dtype.this == T.DATETIME2 and _clock(value)


def assign_needs_cast(value, vtype, dtype, rc=None):
    """True when the conversion point writes ``CAST(value AS <dtype>)`` for a value of the T-SQL type ``vtype`` written
    into a column of ``dtype``: the "assign" entry of the conversion table (falling back to
    its "cast" entry) is not ``RECIPE_NATIVE`` or ``RECIPE_LATER`` on a target, or the table has none (the CAST is
    then refused by ``lower_cast``: fail closed). Without ``rc`` (a caller of the conversion point that has none)
    both targets are asked. Two storage facts of the value: a bit of a derived source (``_stored_apart``) and a clock
    function into datetime2 (``_clock_fraction``)."""
    entries = _assign_entries(value, vtype, dtype, rc)
    if any(e is None for e in entries):
        return True
    if _stored_apart(value, vtype, dtype):
        return True
    if _clock_fraction(value, vtype, dtype):
        return False
    return any(e.recipe not in (tsql_convert.RECIPE_NATIVE, tsql_convert.RECIPE_LATER) for e in entries)


def assign_converts(value, vtype, dtype, rc=None):
    """True when the conversion point or a write rule changes the written value (``_may_convert``): as
    ``assign_needs_cast``, and an entry ``RECIPE_LATER`` converts too (X15 of P12)."""
    entries = _assign_entries(value, vtype, dtype, rc)
    if any(e is None for e in entries) or _stored_apart(value, vtype, dtype):
        return True
    if _clock_fraction(value, vtype, dtype):
        return False
    return any(e.recipe != tsql_convert.RECIPE_NATIVE for e in entries)


def later_literal(value, dtype, in_set):
    """A text literal that a later rule converts (``_later_rule``): any literal into a date or time column (L01, its
    column mark), a literal of VALUES or SET (not ``in_set``) into a number or bit column (M02, X15). A literal that
    V01 typed as another type (an Oracle time value is the text of its typed literal) is no text literal: the
    conversion CAST takes it."""
    if _paren_text(value) is None or kind(sql_type(_bare(value))) not in (None, "text"):
        return False
    column_kind = kind(dtype)
    return column_kind in ("date", "time") or (not in_set and column_kind in NUMBER_KINDS)


# -- X06, X15, X24: values written to columns ---------------------------------------------------------------------

def _table_info(table, rc):
    if isinstance(table, exp.Schema):
        table = table.this
    return rc.table(table) if isinstance(table, exp.Table) else None


def _source_rows(source):
    """The value rows of an INSERT source, one list per VALUES row or SELECT branch, in their order: VALUES, a row
    Tuple (MERGE INSERT), a SELECT, a UNION of SELECTs, each also in parentheses (``INSERT .. (SELECT ..)``).
    The walk keeps its own stack."""
    out = []
    stack = [source]
    while stack:
        node = stack.pop()
        while isinstance(node, (exp.Subquery, exp.Paren)) and not node.alias and node.this is not None:
            node = node.this
        if isinstance(node, exp.Values):
            out.extend(row.expressions for row in node.expressions if isinstance(row, exp.Tuple))
        elif isinstance(node, exp.Tuple):
            out.append(node.expressions)
        elif isinstance(node, exp.Select):
            out.append([e.this if isinstance(e, exp.Alias) else e for e in node.expressions])
        elif isinstance(node, exp.SetOperation):
            stack.append(node.expression)
            stack.append(node.this)
    return out


def _insert_columns(insert, info):
    """[ColumnInfo or None] of the target columns of one INSERT in their order, or None when they are unknown. No
    column list: the columns of the table without its identity column (SQL Server skips it)."""
    target = insert.this
    if isinstance(target, (exp.Schema, exp.Tuple)) and target.expressions and \
            all(isinstance(c, (exp.Column, exp.Identifier)) for c in target.expressions):
        names = [c.name for c in target.expressions]
    elif info is not None:
        names = [c.name for c in info.columns.values() if not c.identity]
    else:
        return None
    return [info.columns.get(name.lower()) if info is not None else None for name in names]


def _insert_groups(insert, info, rc):
    """[WriteGroup] of one INSERT (also the INSERT of a MERGE WHEN NOT MATCHED): the values of each column. A ``*``
    that is still in a row (``_expand_write_stars`` writes out every known one) is refused: its values cannot be
    matched to the columns."""
    columns = _insert_columns(insert, info)
    if columns is None:
        return []
    rows = _source_rows(insert.expression)
    star = next((v for row in rows for v in row if _star(v)), None)
    if star is not None:
        rc.refuse("R25", node=star, detail="the columns of %s in the source of an INSERT are not known: SQL Server "
                  "converts each of its values to its target column (name the columns instead of *)"
                  % star.sql(dialect="tsql"))
    source = insert.expression
    while isinstance(source, (exp.Subquery, exp.Paren)) and not source.alias and source.this is not None:
        source = source.this
    from_values = isinstance(source, (exp.Values, exp.Tuple))
    by_column = collections.OrderedDict()
    for row in rows:
        for index, value in enumerate(row):
            if index < len(columns) and columns[index] is not None:
                by_column.setdefault(index, (columns[index], []))[1].append(value)
    return [WriteGroup(col, values, len(rows) > 1, from_values, not from_values)
            for col, values in by_column.values()]


WriteGroup = collections.namedtuple("WriteGroup", "column values several from_values from_query", defaults=(False,))


def cte_target_column(stmt, column, rc):
    """The catalogue column that the SET column ``column`` of an UPDATE through a CTE writes (M07 writes the base
    table: a CTE of one SELECT over one table, without GROUP BY, HAVING or DISTINCT; the item at the position of the
    name, by the CTE column list when it has one, else by the item's own name; an item that is a column of that
    table, or a * of it), or None. The scoped resolver (``tsql._column_keys``) is its one caller,
    and every other reader takes the binding from ``rc.column``."""
    target, with_ = stmt.this, stmt.args.get("with_")
    if not isinstance(target, exp.Table) or target.args.get("db") or target.args.get("catalog") or with_ is None:
        return None
    cte = next((c for c in with_.expressions if (c.alias_or_name or "").lower() == target.name.lower()), None)
    body = cte.this if cte is not None else None
    if not isinstance(body, exp.Select) or body.args.get("joins") or any(
            body.args.get(key) is not None for key in ("group", "having", "distinct")):
        return None
    from_ = body.args.get("from_")
    base = from_.this if from_ is not None else None
    info = rc.table(base) if isinstance(base, exp.Table) and not base.args.get("joins") else None
    if info is None:
        return None
    name = column.name.lower()
    alias = cte.args.get("alias")
    listed = [c.name.lower() for c in alias.columns] if alias is not None and alias.columns else None
    items = list(body.expressions)
    if listed is not None:
        if any(_star(i) for i in items) or len(listed) != len(items) or name not in listed:
            return None
        item = items[listed.index(name)]
    else:
        item = next((i for i in items if not _star(i) and (i.alias_or_name or "").lower() == name), None)
        if item is None:
            return info.columns.get(name) if any(_star(i) for i in items) else None
    inner = item.unalias()
    return info.columns.get(inner.name.lower()) if isinstance(inner, exp.Column) and not _star(inner) else None


def write_values(stmt, rc):
    """The one list of the values that the write ``stmt`` assigns to columns: [WriteGroup(column,
    values, several, from_values)] for UPDATE SET, MERGE WHEN MATCHED UPDATE SET, INSERT VALUES (one row and many
    rows), INSERT .. SELECT (every branch of a UNION, a source in parentheses) and MERGE WHEN NOT MATCHED INSERT.
    ``several``: the column gets the union of several VALUES rows or SELECT branches; ``from_values``: VALUES rows;
    ``from_query``: the branches of INSERT .. query.
    ``assign_conversion`` (before P8), X06, X15 and the L01 write context (its ``tsql_write_column`` mark) read only
    this list. ``assign_coverage`` finds the assignment targets of the statement without this
    list and refuses a target that got no decision of the conversion point. The column of a SET
    item is the binding of the scoped resolver (``rc.column``: the target column, through a CTE the base column of
    its item), never a catalogue column found by its name here."""
    out = []
    if isinstance(stmt, exp.Update):
        for eq in stmt.expressions:
            if isinstance(eq, exp.EQ):
                out.append(WriteGroup(rc.column(eq.this), [eq.expression], False, False))
    elif isinstance(stmt, exp.Insert):
        out += _insert_groups(stmt, _table_info(stmt.this, rc), rc)
    elif isinstance(stmt, exp.Merge):
        info = _table_info(stmt.this, rc)
        whens = stmt.args.get("whens")
        for when in (whens.expressions if whens is not None else ()):
            then = when.args.get("then")
            if isinstance(then, exp.Update):
                for eq in then.expressions:
                    if isinstance(eq, exp.EQ) and isinstance(eq.this, exp.Column):
                        out.append(WriteGroup(rc.column(eq.this), [eq.expression], False, False))
            elif isinstance(then, exp.Insert):
                out += _insert_groups(then, info, rc)
    return [g for g in out if g.column is not None and all(v is not None for v in g.values)]


def assignments(stmt, rc):
    """[(ColumnInfo, value)] of ``write_values``, one pair per value."""
    return [(g.column, value) for g in write_values(stmt, rc) for value in g.values]


def is_assignment(node):
    """True for ``col = value`` of UPDATE / MERGE SET (not a comparison)."""
    return isinstance(node, exp.EQ) and isinstance(node.parent, exp.Update) and node.arg_key == "expressions"


def _write_root(node, rc):
    """True for the statement of a write (an INSERT / UPDATE inside MERGE is handled with the MERGE)."""
    return node is rc.root and isinstance(node, (exp.Insert, exp.Update, exp.Merge))


def _skip_value(value):
    return isinstance(value, (exp.Null, exp.Var)) or (isinstance(value, exp.Column) and value.name.upper() == "DEFAULT"
                                                      and not value.table)


def x06_into_int(node, rc):
    """X06: a decimal or float value written to an integer column truncates in SQL Server: ``TRUNC(value)``
    (money rounds on all three: no change). It decides each value of an int column (``settle_write``: the literal
    VALUES rows that the conversion point left to it)."""
    if not _write_root(node, rc):
        return None
    for info, value in assignments(node, rc):
        dtype = build_type(info.tsql) if info.tsql else None
        if dtype is None or dtype.this not in INT_TYPES or _skip_value(value) or made(value):
            continue
        settle_write(value, "X06", rc)
        if kind_of(value) in ("decimal", "float"):
            wrap_in_place(value, lambda v: own(fn("TRUNC", v), "X06", info.tsql, strict=True))
            rc.applied("X06")
    return None


INTO_TEXT_KINDS = ("int", "decimal", "money", "float", "bit", "date", "time", "uuid")


CLOCK_TYPES = {"GETDATE": "datetime", "GETUTCDATE": "datetime", "SYSDATETIME": "datetime2(7)",
               "SYSUTCDATETIME": "datetime2(7)", "SYSDATETIMEOFFSET": "datetimeoffset(7)"}


def _write_function_type(node):
    """The T-SQL type of a clock function, NEWID or DATEADD that has no type yet (P7 types only the queries):
    GETDATE() datetime, SYSDATETIME() datetime2(7), NEWID() uniqueidentifier, DATEADD the type of its date argument
    (a text is datetime). NEXT VALUE FOR is bigint, the widest integer type of a sequence and the type of a sequence
    without AS: the catalogue does not know the sequence types, and SQL Server checks the value against the column type.
    that bigint is for the range check only. The node gets the mark
    ``tsql_seq_assumed``: a union whose type depends on the declared type of the sequence is refused
    (``sequence_union_problem``; SQL Server refuses NEXT VALUE FOR in a set operation itself). None for any other
    node."""
    if isinstance(node, exp.NextValueFor):
        node.meta["tsql_seq_assumed"] = True
        return build_type("bigint")
    if isinstance(node, exp.Uuid):
        return build_type("uniqueidentifier")
    if isinstance(node, exp.CurrentTimestamp):
        return build_type("datetime")
    if isinstance(node, exp.Anonymous) and (node.name or "").upper() in CLOCK_TYPES and not node.expressions:
        return build_type(CLOCK_TYPES[node.name.upper()])
    if isinstance(node, exp.DateAdd):
        if str_literal(node.this):
            return build_type("datetime")
        dtype = sql_type(node.this)
        return dtype.copy() if kind(dtype) in ("date", "time") else None
    return None


WRITE_FUNCTION_CLASSES = (exp.Uuid, exp.CurrentTimestamp, exp.Anonymous, exp.DateAdd, exp.NextValueFor)


def _type_write_functions(value):
    """Type the clock functions, NEWID and DATEADD of a written value (deepest first: DATEADD(day, 1, GETDATE())).
    Only the nodes of those classes are typed (``sql_type`` of every node of the value was a walk of each
    subtree)."""
    for node in reversed(list(value.dfs())):
        if isinstance(node, WRITE_FUNCTION_CLASSES) and sql_type(node) is None:
            dtype = _write_function_type(node)
            if dtype is not None:
                set_type(node, dtype)


def _value_type(value, vtypes=None):
    """``sql_type`` of a written value, from ``vtypes`` ({id(value): type}) when the conversion point has it (each
    written value is typed once there)."""
    if vtypes is not None and id(value) in vtypes:
        return vtypes[id(value)]
    return sql_type(value)


def written_kind(value, vtypes=None):
    """``kind_of`` of a written value, with the type of a text literal that V01 or a rule typed: an Oracle time value
    is its text (Oracle has no TIME type; ``DECLARE @v time = '13:45:10'`` puts the typed literal '13:45:10'), so
    ``kind_of`` alone reads it as text and the time text of D23 never comes."""
    return _kind_from(value, _value_type(value, vtypes), True)


def typed_value(value, vtypes=None):
    """``value`` with its T-SQL type (``sql_type``) as the meta type, for the CAST that the conversion point puts
    around it: the CAST rules of P3 read the meta type (``rc.type_of``), and only the expression rules know the type
    of a derived column (SQLGlot types ``s.v`` of ``(SELECT '13:45:10' AS v)`` as VARCHAR on Oracle, where the source
    is a time value), a CASE or a scalar subquery. A literal keeps its own type rules (M02, L01)."""
    if isinstance(value, (exp.Literal, exp.National, exp.Null, exp.Var)) or value.meta_get("tsql_type"):
        return value
    dtype = _value_type(value, vtypes)
    if dtype is not None:
        set_type(value, dtype.copy())
    return value


def _into_text_skip(value):
    """A value that keeps its own text in a text column: NULL, DEFAULT, an untyped Var (a typed literal that V01 or a
    rule made has its type)."""
    if isinstance(value, exp.Var):
        return sql_type(value) is None
    return isinstance(value, exp.Null) or null_constant(value) or (
        isinstance(value, exp.Column) and value.name.upper() == "DEFAULT" and not value.table)


def _same_type(a, b):
    return a is not None and b is not None and a.sql(dialect="tsql") == b.sql(dialect="tsql")


def _group_union(group, values, vtypes):
    """The union type of the rows or branches of the write group ``group`` (``values``: its values that take part):
    for a set-operation source the root type of the column from the one owner of the set-operation types
   , for the rows of a VALUES list their
    union (``values_type``: SQL Server types the rows of a VALUES list at once, an integer literal as int)."""
    if group.from_query and values:
        found = _setop_column_type(values[0])
        if found is not None:
            return found[0]
        return _precedence_type(values, written=True, vtypes=vtypes)
    return values_type(values, written=True, vtypes=vtypes)


def _setop_column_type(value):
    """(root type,) of the column of the set-operation source of an INSERT that ``value`` is a select-list item of
    (``set_operation_types`` of that column only), or None when ``value`` is no item of such a source."""
    item = value.parent if isinstance(value.parent, exp.Alias) else value
    select = item.parent
    if not isinstance(select, exp.Select):
        return None
    index = next((i for i, e in enumerate(select.expressions) if e is item), None)
    insert = select.find_ancestor(exp.Insert)
    query = _query_source(insert) if insert is not None else None
    if index is None or not isinstance(query, exp.SetOperation):
        return None
    typed = set_operation_types(query, written=True, prepare=_type_write_functions, skip=_into_text_skip,
                                columns=[index], inner=False)
    if typed.rows is None or index >= len(typed.types):
        return None
    return (typed.types[index],)


def _edge_cast(value, union):
    """``CAST(value AS <union type>)`` of a set-operation operand or a VALUES row that the conversion point writes,
    typed and marked ``tsql_cast_src`` "edge": the conversion owner lowers it (``lower_cast``) and the cast check of
    the final tree covers it (``final_cast_check``)."""
    cast = set_type(exp.Cast(this=value, to=union.copy()), union.copy())
    cast.meta["tsql_cast_src"] = "edge"
    return cast


def _into_text(group, dtype, rc, vtypes=None):
    """X09 (an implicit conversion): a number, money, bit, date, time or uniqueidentifier value written into a text
    column gets the SQL Server text of its type, as ``CAST(value AS <column type>)`` does (measured on SQL Server
    2022: 0.50 is '0.50', money 1234.5678 is '1234.57', datetime 'Jan 31 2024 10:00AM', 100 into varchar(2) '*', 2.5
    into varchar(2) Msg 8115); the targets store their own text (Oracle '.5', PostgreSQL 'true'). Several VALUES rows
    or SELECT branches (also literals in a UNION) first get their union type (data type precedence: VALUES
    (1.5), (2) is decimal(2,1)), then the column type: ``CAST(CAST(v AS <union type>) AS <column type>)``; literal
    VALUES rows stay with M02, which types the column over the rows. True when a value changed. The two casts are
    marked ``tsql_cast_src`` "edge" and "assign": the conversion owner lowers
    them and ``final_cast_check`` covers them."""
    values = [v for v in group.values if not _into_text_skip(v)]
    kinds = {id(v): written_kind(v, vtypes) for v in values}
    texts = [v for v in values if kinds[id(v)] == "text" and not made(v)
             and assign_needs_cast(v, _value_type(v, vtypes), dtype, rc)]
    if not texts and not any(kinds[id(v)] in INTO_TEXT_KINDS and not made(v) for v in values):
        return False
    union = None
    if group.several:
        if group.from_values and all(_plain_literal(v) for v in values):
            return False
        union = _group_union(group, values, vtypes)
        if union is None:
            rc.refuse("R25", node=values[0], detail="the rows of column %s have values of different types; SQL "
                      "Server converts their union type to text (CAST each value to one type)" % group.column.name)
            return False
        if kind(union) == "text":
            return _text_into_text(group, texts, union, dtype, rc, vtypes)
        if kind(union) not in INTO_TEXT_KINDS:
            return False
    elif texts:
        return _text_into_text(group, texts, None, dtype, rc, vtypes)
    for value in values:
        if made(value) or (union is None and kinds[id(value)] not in INTO_TEXT_KINDS):
            continue

        def build(v, union=union):
            v = typed_value(v, vtypes)
            if union is not None and not _same_type(sql_type(v), union):
                v = _edge_cast(v, union)
            cast = set_type(exp.Cast(this=v, to=dtype.copy()), dtype.copy())
            cast.meta["tsql_cast_src"] = "assign"
            return cast
        _decide(wrap_in_place(value, build), "cast", group.column)
        _decide(value, "cast", group.column)
    return True


def _text_into_text(group, texts, union, dtype, rc, vtypes):
    """A text value whose assignment to the text column ``dtype`` the conversion table does not keep native. One value, or
rows whose union type is char(m):
    ``CAST(v AS <column type>)`` of the conversion point (after the cast to the char union type), which X09 lowers to
    the padded text. Rows whose union type is another text type: the cast to that union type, as SQL Server converts
    each row before the set operation (X11 pads its char argument), and the union type needs no conversion."""
    edge = union is not None and union.this not in (T.CHAR, T.NCHAR)
    changed = False
    for value in texts:
        if edge:
            if _same_type(_value_type(value, vtypes), union):
                continue
            _decide(wrap_in_place(value, lambda v: _edge_cast(typed_value(v, vtypes), union)), "union", group.column)
            _decide(value, "union", group.column)
            changed = True
            continue

        def build(v):
            v = typed_value(v, vtypes)
            if union is not None and not _same_type(sql_type(v), union):
                v = _edge_cast(v, union)
            cast = set_type(exp.Cast(this=v, to=dtype.copy()), dtype.copy())
            cast.meta["tsql_cast_src"] = "assign"
            return cast
        _decide(wrap_in_place(value, build), "cast", group.column)
        _decide(value, "cast", group.column)
        changed = True
    return changed


def _cte_write_target(root):
    """The INSERT or MERGE target of ``root`` that is the name of a CTE of the statement, or None."""
    targets = []
    if isinstance(root, exp.Insert):
        targets.append(root.this.this if isinstance(root.this, exp.Schema) else root.this)
    elif isinstance(root, exp.Merge):
        targets.append(root.this)
    with_ = root.args.get("with_")
    names = {(cte.alias_or_name or "").lower() for cte in with_.expressions} if with_ is not None else set()
    for target in targets:
        if isinstance(target, exp.Table) and not target.args.get("db") and not target.args.get("catalog") \
                and target.name.lower() in names:
            return target
    return None


def _query_source(insert):
    """The query of ``INSERT .. query`` without its unaliased parentheses, or None (VALUES, EXEC, DEFAULT)."""
    source = insert.expression
    while isinstance(source, (exp.Subquery, exp.Paren)) and not source.alias and source.this is not None:
        source = source.this
    return source if isinstance(source, (exp.Select, exp.SetOperation)) else None


def _merges_or_limits(query):
    """(dedup, limited, orders) of a query: a UNION without ALL, an INTERSECT, an EXCEPT or a DISTINCT anywhere in its
    set operation tree (SQL Server compares the values of the union type there); a TOP, OFFSET or FETCH on it or on a
    branch; [(ORDER BY, its first SELECT)] of the query and of each branch in parentheses (SQL Server orders, and
    picks with TOP, by those values)."""
    dedup = limited = False
    orders, stack = [], [query]
    while stack:
        node = stack.pop()
        if isinstance(node, exp.Subquery) and not node.alias:
            stack.append(node.this)
            continue
        if any(node.args.get(k) is not None for k in ("limit", "offset", "fetch")):
            limited = True
        if node.args.get("order") is not None:
            first = _branches(node, False)
            if first:
                orders.append((node.args["order"], first[0]))
        if isinstance(node, exp.SetOperation):
            dedup = dedup or isinstance(node, (exp.Intersect, exp.Except)) or bool(node.args.get("distinct"))
            stack += [node.this, node.expression]
        elif isinstance(node, exp.Select) and node.args.get("distinct") is not None:
            dedup = True
    return dedup, limited, orders


def _may_convert(value, dtype, vtypes=None, rc=None):
    """True when the conversion point or a write rule of P9 (X06, X15, L01) changes ``value`` written into a
    column of the T-SQL type ``dtype`` (a superset: a source boundary that converts nothing changes no result). A
    value that a rule made before the conversion point is left by every conversion function. ``vtypes``: the types of
    the values (each value is typed once). The conversion table decides
    (``assign_converts``: its "assign" entry is not ``RECIPE_NATIVE``); this function holds no type pair."""
    if _into_text_skip(value) or made(value):
        return False
    vtype = _value_type(value, vtypes)
    return vtype is not None and assign_converts(value, vtype, dtype, rc)


def _order_position(expr, first, names):
    """The 0-based select-list position that an ORDER BY item names (an ordinal, the name of an item, or the item
    itself), or None."""
    ordinal = int_value(expr) if isinstance(expr, exp.Literal) else None
    if ordinal is not None:
        return ordinal - 1 if 1 <= ordinal <= len(first.expressions) else None
    if isinstance(expr, exp.Column) and not expr.table:
        for index, name in enumerate(names):
            if name and name == expr.name.lower():
                return index
    text = expr.sql(dialect="tsql")
    for index, item in enumerate(first.expressions):
        if item.unalias().sql(dialect="tsql") == text:
            return index
    return None


def _write_star_columns(item, select, insert, rc):
    """[(qualifier, name, T-SQL type, catalogue key, source)] that ``*`` / ``t.*`` of a row written by ``insert``
    stands for, in SQL Server's order (``tsql_query._star_columns``; a CTE of the write itself, ``WITH c AS (..)
    INSERT ..``, too, before a catalogue table of its name), with the FROM or JOIN source of each, or None when the
    columns of a source are unknown."""
    from . import tsql_query
    qualifier = item.table if isinstance(item, exp.Column) else None
    with_ = insert.args.get("with_")
    ctes = {(c.alias_or_name or "").lower(): c for c in (with_.expressions if with_ is not None else ())}
    out = []
    for source in tsql_query._select_sources(select):
        name = tsql_query._source_name(source)
        if qualifier and (name or "").lower() != qualifier.lower():
            continue
        cte = ctes.get(source.name.lower()) if isinstance(source, exp.Table) and not source.args.get("db") \
            and not source.args.get("pivots") and tsql_query._cte_query(source) is None else None
        if cte is not None:
            columns = tsql_query._renamed(tsql_query._query_columns(cte.this, rc), cte.args.get("alias"))
        else:
            columns = tsql_query._source_output(source, rc)
        if columns is None:
            return None
        out.extend((name, n, t, k, source) for n, t, k in columns)
    return out or None


def _expand_write_stars(insert, rc):
    """``*`` / ``t.*`` in a row of ``INSERT .. query`` (every branch, also in parentheses) is
    written out from the catalogue, the derived table, the CTE or the VALUES list that it reads, before the values
    are matched to the target columns: each value then gets the conversion of its own column (SET DATEFORMAT dmy;
    INSERT t(i, d) SELECT s.*, '2030-05-01' FROM s writes 2030-01-05 into the datetime d). A ``*`` whose columns are
    unknown is refused (R25): its values cannot be matched to the columns. The references are numbered like the
    user's names (the rename pass writes them in the spelling of their source). V5: PostgreSQL
    keeps a VALUES list and its column list as written (``AS v("Price")``), so a reference to a VALUES column has no
    qualifier when one source of the select shows that name (it binds there as in SQL Server, and
    ``tsql_names._derived_spelling`` spells it as the list does); a name that two sources show keeps its qualifier,
    which the rename pass spells as the list does. True when a row changed."""
    query = _query_source(insert)
    branches = _branches(query, False) if query is not None else None
    changed = False
    for select in branches or ():
        if not any(_star(i) for i in select.expressions):
            continue
        from . import tsql_query
        several = len(tsql_query._select_sources(select)) > 1
        shown = None
        if rc.postgres and several:
            every = _write_star_columns(exp.Star(), select, insert, rc)
            shown = collections.Counter(n.lower() for _, n, _, _, _ in every) if every is not None else None
        items = []
        for item in select.expressions:
            if not _star(item):
                items.append(item)
                continue
            columns = _write_star_columns(item, select, insert, rc)
            if columns is None:
                rc.refuse("R25", node=item, detail="the columns of %s in the source of an INSERT are not known: SQL "
                          "Server converts each of its values to its target column (name the columns instead of *)"
                          % item.sql(dialect="tsql"))
            for qualifier, name, dtype, key, source in columns:
                qualified = several or isinstance(item, exp.Column)
                if qualified and rc.postgres and isinstance(source, exp.Values) and (
                        not several or (shown is not None and shown[name.lower()] == 1)):
                    qualified = False
                ref = exp.column(name, table=qualifier if qualified else None)
                for node in ref.walk():
                    number = rc.data.get("nid")
                    node.meta["nid"] = number or -1
                    if number:
                        rc.data["nid"] = number + 1
                if key:
                    ref.meta["tsql_col"] = key
                if dtype is not None:
                    ref.type = dtype.copy()
                items.append(ref)
        select.set("expressions", items)
        changed = True
    return changed


BOUNDARY = "wb_"
FINE_TYPES = (T.DATETIME2, T.TIMESTAMPTZ, T.TIME)


def union_lossy(vtype, union):
    """True when SQL Server's conversion of a value of the type ``vtype`` to the union type ``union`` of a set
    operation (or of several VALUES rows) can change the value inside one family: a decimal with more scale or more
    integral digits than the union decimal (the 38-digit limit lowers the scale: 1.11 of decimal(38,2) is 1.1 in
    decimal(38,1)), a decimal or float into money with more than 4 decimals, a datetime or smalldatetime into
    datetime2 or datetimeoffset (the 1/300 s tick), a datetime2, datetimeoffset or time with more fraction digits.
    Group GC: a money value in a decimal union is decimal(19,4) there, as
    ``_precedence_type`` types it (money next to decimal(38,0) is decimal(38,0), so 1.5 is 2).

    A caller of the edge owner (``tsql_edges.union_lossy``), which selects the set-operation edges of
    the edge pass; the conversion point reads it for the union cast of a written row."""
    return tsql_edges.union_lossy(vtype, union)


def _union_cast_needed(value, vtype, union):
    """True when a row or branch value gets ``CAST(v AS <union type>)`` before the
    set operation or the multi-row write, as SQL Server converts it: a value of another family, or ``union_lossy``."""
    if union is None or _into_text_skip(value):
        return False
    return _kind_from(value, vtype, True) != kind(union) or union_lossy(vtype, union)


def _packed(column, rc):
    """True for a PostgreSQL column that O03 packs into Odoo jsonb (``jsonb_kind``: a translated, company or
    json field), a conversion of every value written into it."""
    return rc.postgres and column is not None and getattr(column, "jsonb_kind", None) is not None


def _values_sequence_check(insert, values, rc):
    """R25 for a column of the rows of ``INSERT .. VALUES`` whose union type depends on the declared
    type of a sequence (``sequence_union_problem``). The clock functions, NEWID and NEXT VALUE FOR of the rows are
    typed first (``_type_write_functions``)."""
    rows = [r.expressions for r in values.expressions if isinstance(r, exp.Tuple)]
    if len(rows) < 2 or values.find(exp.NextValueFor) is None:
        return
    columns = _insert_columns(insert, _table_info(insert.this, rc)) or []
    for row in rows:
        for value in row:
            _type_write_functions(value)
    for index in range(max(len(row) for row in rows)):
        column = [row[index] for row in rows if index < len(row)]
        if _sequence_in([column]) is None:
            continue
        found = sequence_union_problem(column, {id(v): sql_type(v) for v in column})
        if found is not None:
            name = _sequence_name(found)
            target = columns[index].name if index < len(columns) and columns[index] is not None else index + 1
            rc.refuse("R25", node=found, detail=SEQUENCE_UNION_DETAIL % (name, target, name))


def _write_boundary(insert, rc):
    """A source query whose rows SQL Server merges or orders by their source values (a UNION
    without ALL, INTERSECT, EXCEPT, DISTINCT, or an ORDER BY, with or without TOP / OFFSET / FETCH, of a value that the
    write converts) gets a boundary: ``SELECT wb_.w1_, .. FROM (<query>) AS wb_ (w1_, ..)``. SQL Server converts the
    values to the column types on assignment, after the query, so the conversion point then converts the wb_ columns
    and the query compares the source values: ``SELECT 10 UNION SELECT 20`` into varchar(1) is two rows of '*' (the
    targets merged the two '*' texts into one row). Each wb_ column has the T-SQL type of its values. The branches
    keep the cast to the union type that SQL Server
    makes before the set operation. A TOP whose ORDER BY
    names no converted value keeps the conversion of each value. An ORDER BY without TOP moves to the outer select (the
    order of the rows of an identity column). A position that is NULL in every row is a bare NULL in the outer select
   . True when the source changed.

    Group GC: the rows and union types come from ``set_operation_types``, and a source
    whose set-operation edges SQL Server converts apart or that holds NEXT VALUE FOR in a set operation is
    refused here, at the conversion point, before any value gets the cast to the union type; multi-row VALUES rows
    whose union type depends on the declared type of a sequence are refused too (``sequence_union_problem``). A
    column that O03 packs into Odoo jsonb (PostgreSQL) counts as a converted column, so a source that merges or orders its
    rows by that value gets the boundary, T03 to T05 work on the text inside it, and O03 packs only the wb_ column of
    the completed source."""
    source = _setop_operand(insert.expression)
    if isinstance(source, exp.Values):
        _values_sequence_check(insert, source, rc)
        return False
    query = _query_source(insert)
    if query is None:
        return False
    typed = set_operation_types(query, written=True, prepare=_type_write_functions, skip=_into_text_skip)
    if typed.rows is None:
        return False
    check_set_operation(typed, rc, written=True, skip=_into_text_skip)
    rows, vtypes = typed.rows, typed.vtypes
    first = typed.leaves[0][0]
    width = len(rows[0])
    columns = _insert_columns(insert, _table_info(insert.this, rc)) or []
    if width > len(columns):
        return False
    dtypes = [build_type(c.tsql) if c is not None and c.tsql else None for c in columns[:width]]
    converts = [d is not None and any(_may_convert(row[i], d, vtypes, rc) for row in rows)
                for i, d in enumerate(dtypes)]
    converts = [c or _packed(columns[i], rc) for i, c in enumerate(converts)]
    if not any(converts):
        return False
    dedup, limited, orders = _merges_or_limits(query)
    ordered = set()
    for order_by, first in orders:
        names = [(item.alias_or_name or "").lower() if not _star(item) else "" for item in first.expressions]
        ordered.update(p for p in (_order_position(o.this, first, names) for o in order_by.expressions)
                       if p is not None and p < width)
    if not dedup and not any(converts[p] for p in ordered):
        return False
    unions = typed.types
    for i in range(width):
        values = [row[i] for row in rows if not _into_text_skip(row[i])]
        if len(rows) == 1 or not values:
            continue
        union = unions[i]
        if union is None:
            if converts[i]:
                rc.refuse("R25", node=values[0], detail="the rows of column %s have values of different types; SQL "
                          "Server converts their union type (CAST each value to one type)" % columns[i].name)
            continue
        for value in values:
            if _union_cast_needed(value, vtypes[id(value)], union):
                wrap_in_place(value, lambda v, union=union: _edge_cast(typed_value(v, vtypes), union))
    labels = ["w%d_" % (i + 1) for i in range(width)]
    nulls = [all(null_constant(row[i]) for row in rows) for i in range(width)]

    def outer_column(i):
        column = exp.column(labels[i], table=BOUNDARY)
        return set_type(column, unions[i].copy()) if unions[i] is not None else column
    outer = exp.Select(expressions=[exp.Null() if nulls[i] else outer_column(i) for i in range(width)])
    order = query.args.get("order")
    names = [(item.alias_or_name or "").lower() if not _star(item) else "" for item in first.expressions]
    positions = [_order_position(o.this, first, names) for o in (order.expressions if order else ())]
    if order is not None and not limited and all(p is not None and p < width for p in positions):
        query.set("order", None)
        moved = [exp.Ordered(this=outer_column(p), desc=o.args.get("desc"), nulls_first=o.args.get("nulls_first"))
                 for o, p in zip(order.expressions, positions)]
        for ordered in moved:
            ordered.meta["tsql_boundary_order"] = True
        outer.set("order", exp.Order(expressions=moved))
    holder = exp.Null()
    insert.expression.replace(holder)
    view = exp.Subquery(this=query, alias=exp.TableAlias(this=exp.to_identifier(BOUNDARY),
                                                         columns=[exp.to_identifier(label) for label in labels]))
    outer.set("from_", exp.From(this=view))
    holder.replace(outer)
    return True


def _typed_nulls(insert, rc):
    """PostgreSQL: a position of an INSERT source that is NULL in every row of a set operation or of a DISTINCT
    select gets ``CAST(NULL AS <column type>)``. True when a value changed."""
    query = _query_source(insert)
    if not rc.postgres or query is None:
        return False
    dedup = _merges_or_limits(query)[0]
    if not isinstance(query, exp.SetOperation) and not dedup:
        return False
    branches = _branches(query, False)
    if not branches or any(any(_star(i) for i in b.expressions) for b in branches):
        return False
    columns = _insert_columns(insert, _table_info(insert.this, rc)) or []
    changed = False
    for index, column in enumerate(columns):
        values = [b.expressions[index].unalias() if index < len(b.expressions) else None for b in branches]
        if column is None or not column.tsql or not values or not all(isinstance(v, exp.Null) for v in values):
            continue
        for value in values:
            dtype = build_type(column.tsql)
            value.replace(set_type(exp.Cast(this=exp.Null(), to=dtype.copy()), dtype.copy()))
        changed = True
    return changed


RANDOM_CALLS = frozenset({"NEWSEQUENTIALID", "CRYPT_GEN_RANDOM", "RANDOM", "GEN_RANDOM_UUID", "SYS_GUID"})
VOLATILE_DETAIL = ("a value is random or a sequence value (RAND, NEWID, CRYPT_GEN_RANDOM, NEXT VALUE FOR, ORDER BY "
                   "NEWID()): SQL Server computes it once, the translation of its conversion (%s: a range check, a bit "
                   "CASE, a text form) would compute it %d times instead of %d; write it through a derived table "
                   "(PostgreSQL) or a variable of the column type")
ONCE_DETAIL = ("a value is random or a sequence value (RAND, NEWID, CRYPT_GEN_RANDOM, NEXT VALUE FOR, ORDER BY "
               "NEWID()): SQL Server computes it once, the lowering of its conversion names it more than once and the "
               "target would compute it again at each name; convert a value that is not random, or write it through "
               "a derived table (PostgreSQL)")
DERIVED_RANDOM_DETAIL = ("the random value of column %s of the derived table %s is named %d times, the T-SQL names it "
                         "%d times: SQL Server computes it once for each row, Oracle can merge the derived table into "
                         "the query and compute the value again at each name; name the column once")
VOLATILE_NODES = (exp.NextValueFor, exp.Rand, exp.Uuid, exp.Anonymous, exp.Var, exp.Column)
VOLATILE_WORDS = re.compile(r"(?i)rand|newid|next|guid|crypt_gen|newsequential")
EMITTED_VOLATILE_RE = re.compile(
    r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|--[^\n]*|/\*.*?\*/"
    r"|(?P<random>\b(?:RANDOM|GEN_RANDOM_UUID|GEN_RANDOM_BYTES|SYS_GUID|CRYPT_GEN_RANDOM|NEWSEQUENTIALID|NEWID|RAND)"
    r"\s*\(|\bDBMS_RANDOM\s*\.\s*\w+|\bDBMS_CRYPTO\s*\.\s*RANDOMBYTES\b)"
    r"|(?P<sequence>\bNEXTVAL\s*\(|\.\s*NEXTVAL\b)", re.IGNORECASE | re.DOTALL)


def volatile_counts(node, rc=None):
    """(random, sequence), the numbers of values in ``node`` that are new at each evaluation:
    RAND, NEWID, NEWSEQUENTIALID and CRYPT_GEN_RANDOM and their target forms (X23 ``RANDOM()`` /
    ``DBMS_RANDOM.VALUE``,
    X24 ``SYS_GUID()``, PostgreSQL ``GEN_RANDOM_UUID()``; ORDER BY NEWID() is DBMS_RANDOM.VALUE on Oracle), and NEXT
    VALUE FOR (M14 ``seq.NEXTVAL`` / ``nextval``), counted apart. A
    child of a ``tsql_dates.DateSql`` counts as often as the holes that it fills (``DateSql.hole_uses``; a DateSql
    inside such a child multiplies again), because ``_generate`` writes the child again in each hole: D14 names its
    value two times on PostgreSQL and four times on Oracle. With ``rc`` on Oracle, a
    column that names a column of a derived table, a VALUES table or a CTE whose item holds a random value
    (``rc.data["volatile_refs"]``, ``_volatile_refs``) counts as one random value too: Oracle can merge the derived
    table into the query and compute the item again at each name. The column is a random
    reference by its binding (``_random_reference``: any depth, the scoped relation and output, no alias key). The
    walk keeps its own stack (``_evaluations``, no recursion)."""
    keys = rc.data.get("volatile_ref_keys") if rc is not None and rc.oracle else None
    random = sequence = 0
    for n, times in _evaluations(node):
        if not isinstance(n, VOLATILE_NODES):
            continue
        if isinstance(n, exp.NextValueFor):
            sequence += times
        elif isinstance(n, (exp.Rand, exp.Uuid)):
            random += times
        else:
            name = (n.name or "").upper()
            if name == "NEXTVAL" and (isinstance(n, exp.Anonymous) or (isinstance(n, exp.Column) and n.table)):
                sequence += times
            elif (isinstance(n, exp.Anonymous) and name in RANDOM_CALLS) or (
                    isinstance(n, exp.Var) and name == "DBMS_RANDOM.VALUE"):
                random += times
            elif keys and isinstance(n, exp.Column) and _random_reference(n, keys, rc):
                random += times
    return random, sequence


def _evaluations(node):
    """(n, times) for ``node`` and each node under it: ``times`` is the number of places where the generated SQL
    names ``n``. A child of a ``tsql_dates.DateSql`` fills as many places as its holes (``DateSql.hole_uses``, at
    least one: a form of ``meta["tsql_forms"]`` may write it), and the places multiply down the tree. The walk keeps
    its own stack (no recursion)."""
    from . import tsql_dates
    date_sql = tsql_dates.DateSql
    stack = [(node, 1)]
    while stack:
        n, times = stack.pop()
        yield n, times
        if isinstance(n, date_sql):
            stack.extend((child, times * max(uses, 1)) for child, uses in zip(n.expressions, n.hole_uses())
                         if isinstance(child, exp.Expr))
            continue
        for value in n.args.values():
            if type(value) is list:
                stack.extend((child, times) for child in value if isinstance(child, exp.Expr))
            elif isinstance(value, exp.Expr):
                stack.append((value, times))


def _random_reference(column, keys, rc):
    """True when ``column`` reads a random output (``_random_output``) through its binding
    (``tsql_binding.binding_of``); a column without a binding (unknown: a detached node, a bare ORDER BY name of a
    select-list alias) is a random reference when its name is one of a random output (``_names_random_column``, fail
    closed)."""
    binding = tsql_binding.binding_of(column, rc)
    if binding is None:
        return _names_random_column(column, keys)
    return _random_output(binding, rc)


def _names_random_column(column, keys):
    """True when ``column`` names a random column of ``keys`` (the (qualified, bare) sets of
    ``rc.data["volatile_ref_keys"]``) by the text of its table alias and its name, or by its name alone when it has no
    table: the fallback of a column without a binding."""
    qualified, bare = keys
    name = column.name.lower()
    if column.table:
        table = column.table.lower()
        return any(str(alias) == table and str(key) == name for alias, key in qualified)
    return name in {str(key) for key in bare}


RANDOM_OUTPUTS = "tsql_random_outputs"


def _random_output(binding, rc, memo=None):
    """True when the output that ``binding`` reads holds a random value in any row or branch: an item that names RAND, NEWID
.. itself (``volatile_counts``), or a column of
    it that reads a random output (any depth, through the bindings of the item's columns: the static rule of
    ``final_volatile_check`` holds for chains of derived tables and CTEs). The answer is kept per scoped output
    identity (``Binding.identity``: the random positions of each relation) in ``rc.data[RANDOM_OUTPUTS]``; a cycle (a
    recursive CTE) counts as not random until its items say so."""
    origin = binding.origin
    if origin.kind not in ("derived", "values"):
        return False
    if memo is None:
        memo = rc.data.setdefault(RANDOM_OUTPUTS, {}) if rc is not None else {}
    if origin.index is None:
        inner = tsql_binding.through_star(origin, rc)
        return inner is not None and _random_output(inner, rc, memo)
    relation = origin.identity[0]
    found = memo.get(relation)
    if found is None:
        memo[relation] = frozenset()
        found = memo[relation] = frozenset(_random_columns(origin, rc, memo))
    return origin.index in found


def _random_columns(binding, rc=None, memo=None):
    """The output positions of the relation of ``binding`` (a derived table, a VALUES table or a CTE) whose item holds
    a random value in any row or branch, itself or through a column that reads a random output; the items come from
    ``derived_outputs`` (the one reader of a derived
    source's output)."""
    holder = binding.source.parent if isinstance(binding.source.parent, exp.CTE) else binding.scope
    if holder is None:
        return []
    memo = {} if memo is None else memo
    names, rows, _ = derived_outputs(holder)
    out = []
    for index in range(len(names)):
        for row in rows:
            item = row[index] if index < len(row) else None
            if item is not None and (volatile_counts(item)[0] or any(
                    _reads_random(column, rc, memo) for column in item.find_all(exp.Column))):
                out.append(index)
                break
    return out


def _reads_random(column, rc, memo):
    binding = tsql_binding.binding_of(column, rc)
    return binding is not None and _random_output(binding, rc, memo)


def _volatile_refs(root):
    """Return-write C of {(relation, column): the number of places where the SQL of ``root``
    names it (``_evaluations``: with the holes of a DateSql)} for each output of a derived table, a VALUES table or a
    CTE whose item holds a random value (``_random_output``). The key is the scoped output
    identity of the bindings (``Binding.identity``: the relation is a ``tsql_binding.Relation``, the alias text that
    compares by the relation node), so a column counts for the output that it reads and no other, at any depth (a
    column of an outer derived table that reads a random column of an inner one is random too); an output of a
    relation of the statement (``tsql_binding.relations``) that the SQL does not name counts 0."""
    rc = active_context()
    refs = {}
    relations = [r for holder in root.find_all(*tsql_binding.HOLDERS) if tsql_binding.is_holder(holder)
                 for r in tsql_binding.relations(holder)]
    for relation in relations:
        kind_name, source, columns, recursive, _ = tsql_binding.describe(relation, rc)
        if kind_name not in ("derived", "values"):
            continue
        names = tsql_binding.outputs(kind_name, source, columns) or []
        for index, name in enumerate(names):
            binding = tsql_binding.Binding(kind_name, source=source, index=index, scope=relation, name=name,
                                           columns=columns, recursive=recursive)
            if _random_output(binding, rc):
                refs.setdefault(binding.identity, 0)
    for column, times in _evaluations(root):
        if not isinstance(column, exp.Column) or isinstance(column.this, exp.Star) or not column.name:
            continue
        binding = tsql_binding.binding_of(column, rc)
        if binding is None:
            for key in _unbound_random_keys(column, refs):
                refs[key] += times
            continue
        if binding.origin.kind not in ("derived", "values") or not _random_output(binding, rc):
            continue
        key = binding.identity
        refs[key] = refs.get(key, 0) + times
    return refs


def _unbound_random_keys(column, refs):
    """The random outputs of ``refs`` that a column without a binding may name (a bare ORDER BY name of a select-list
    alias, a detached node): those of its table alias text and name, or of its name alone when it has no table."""
    name = column.name.lower()
    table = (column.table or "").lower()
    return [key for key in refs if str(key[1]) == name and (not table or str(key[0]) == table)]


def _volatile_copied(before, after):
    """The (after, before) count of the kind of volatile value that ``after`` names more often, or None."""
    return next(((a, b) for a, b in zip(after, before) if a > b), None)


def _copy_counts(counts, rc):
    """The volatile counts that a copy can change: Oracle gives every NEXTVAL of a sequence in one row of a statement
    the same value (and SQL Server every NEXT VALUE FOR of it), so there only the random values count."""
    return (counts[0], 0) if rc.oracle else counts


def _volatile_before(rc):
    """The volatile counts of the T-SQL statement: the counts of a write before its conversion point
    (``assign_conversion``), else the counts before the rule walks (``once_rules``); None before both."""
    counts = rc.data.get("write_volatile")
    return counts if counts is not None else rc.data.get("volatile_start")


def _volatile_start(rc):
    """The counts of the statement before the rule walks of P8, the
    names of the random derived-table columns on Oracle, and the check of the conversion point: a write whose
    statement names a volatile value more often after the conversion point than before it is refused (R25). A
    statement whose T-SQL text has none of the words of a volatile value (``VOLATILE_WORDS``: RAND, NEWID, NEXT
    VALUE FOR, NEWSEQUENTIALID, CRYPT_GEN_RANDOM, the GUID and NEXTVAL forms) counts (0, 0) without a walk."""
    root = rc.root
    texts = rc.data.get("batch_texts")
    written = rc.data.get("write_volatile")
    if root is None or (texts is not None and not any(VOLATILE_WORDS.search(t or "") for t in texts)):
        counts = (0, 0)
    else:
        counts = volatile_counts(root)
    rc.data["volatile_start"] = counts
    rc.data["volatile_refs"] = {}
    rc.data["volatile_ref_keys"] = None
    if written is not None:
        copied = _volatile_copied(_copy_counts(written, rc), _copy_counts(counts, rc))
        if copied is not None:
            rc.refuse("R25", detail=VOLATILE_DETAIL % (("the conversion point",) + copied))
    if rc.oracle and counts[0] and root is not None:
        refs = _volatile_refs(root)
        rc.data["volatile_refs"] = refs
        if refs:
            rc.data["volatile_ref_keys"] = (frozenset(refs), frozenset(name for _, name in refs))


def once_rules(rules, rc):
    """In a statement whose values hold a random or a
    sequence value, each rule application of P8 to P12 must not name such a value more often than its input did (the
    range guard of X05 names its value four times, the Oracle bit CASE of X15 twice, the float and int texts of X09,
    the text conversions of X07 and of the D rules several times): ``rules`` with each rule wrapped, else ``rules``
    itself. The rule's own input is the count, so a rule that drops values elsewhere cannot hide a copy.

    In reads too. The first call (P8) counts the
    statement (``_volatile_start``); a value counts once for each hole of a DateSql that names it, and on Oracle a
    name of a random derived-table column counts as the value (``volatile_counts``)."""
    if "volatile_start" not in rc.data:
        _volatile_start(rc)
    if not any(_copy_counts(rc.data["volatile_start"], rc)):
        return rules
    return [dataclasses.replace(rule, fn=_counted(rule)) for rule in rules]


def _counted(rule):
    def run(node, rc):
        before = _copy_counts(volatile_counts(node, rc), rc)
        new = rule.fn(node, rc)
        if any(before):
            copied = _volatile_copied(before, _copy_counts(volatile_counts(new if new is not None else node, rc), rc))
            if copied is not None:
                rc.refuse("R25", node=node, detail=VOLATILE_DETAIL % ((rule.id,) + copied))
        return new
    run.__name__ = rule.fn.__name__
    return run


def once_value(node, rc):
    """``node`` in a form that the target evaluates once, for a lowering
    that names its input more than once (``tsql_convert.Conversion.copies`` > 1). The caller builds its copies from
    the node that this returns, so the copies give one value only when ``node`` holds no value that is new at each
    evaluation: ``node`` itself when it holds no random value, no sequence value on PostgreSQL (Oracle gives every
    NEXTVAL of a sequence in one row the same value) and on Oracle no name of a random derived-table column; else
    R25 (fail closed). The fenced once-form of V01 (``tsql._v01_once``) is not used: V01 refuses a random value in it
    too, because neither target documents that it computes such a view once."""
    if any(_copy_counts(volatile_counts(node, rc), rc)):
        rc.refuse("R25", node=node, detail=ONCE_DETAIL)
    return node


def final_write_check(root, rc):
    """The checks of a write on the final tree (after P12, before the generator). Each INSERT,
    UPDATE and MERGE node carries the mark of the coverage check (``_covered``; a rule that builds a write node from
    a checked one copies it), no OUTPUT INTO is left, and no value waits for the rule that the conversion point left
    it to. The volatile check of C5
    comes next, in ``final_volatile_check``."""
    if not rc.write:
        return
    for node in root.find_all(exp.Insert, exp.Update, exp.Merge):
        if not node.meta_get("tsql_assign_checked"):
            rc.refuse("R25", node=node, detail=COVERAGE % ("a %s that a rule made after the conversion point"
                                                           % type(node).__name__.upper()))
    for returning in root.find_all(exp.Returning):
        if isinstance(returning.args.get("into"), exp.Expression):
            rc.refuse("R25", node=returning, detail=COVERAGE % "OUTPUT INTO writes values that no conversion saw")
    final_slots(root, rc)
    for rule, name in list((rc.data.get("write_pending") or {}).values()):
        rc.refuse("R25", detail=COVERAGE % ("the value for column %s waits for rule %s, which did not decide it"
                                            % (name, rule)))


def final_volatile_check(root, rc):
    """The volatile check of the final tree (after ``final_write_check``, before the generator). C5:
    as V01 K13 for a variable, a value that is random keeps one evaluation: each rule application is counted
    (``once_rules``)

    In reads and writes, with the hole multiplicity of the DateSql nodes
    (``volatile_counts``). A random value of a derived table is evaluated there once on PostgreSQL (the planner
    does not pull up a subquery whose select list holds a volatile function), so there its column is what the forms
    copy. Oracle can merge such a derived table into the query (return-write C), so on Oracle every column of a
    derived table, a VALUES table or a CTE whose item holds a random value is named no more often than the T-SQL named
    it before the rule walks (at least once: a derived table that a rule made, M06, T05), else R25. The counts of the
    final tree are kept for ``emitted_volatile_check``."""
    before = _volatile_before(rc)
    if before is None or not any(_copy_counts(before, rc)):
        return
    after = volatile_counts(root)
    rc.data["volatile_final"] = after
    copied = _volatile_copied(_copy_counts(before, rc), _copy_counts(after, rc))
    if copied is not None:
        rc.refuse("R25", detail=VOLATILE_DETAIL % (("the final tree",) + copied))
    if rc.oracle and before[0]:
        start = rc.data.get("volatile_refs") or {}
        for (alias, name), count in sorted(_volatile_refs(root).items()):
            limit = max(1, start.get((alias, name), 0))
            if count > limit:
                rc.refuse("R25", detail=DERIVED_RANDOM_DETAIL % (name, alias, count, limit))


OWNER_COVERAGE = "internal: %s (owner coverage: no owner made it, run-time provenance)"
FINAL_CLASS_DETAIL = ("the %s %s has no rule of the translator for %s and would reach the target as SQLGlot writes "
                      "it, with a meaning that nobody checked: write it with a function or a form that the translator "
                      "knows")
CONVERSION_TEXT = re.compile(r"\bCAST\s*\(|\b(%s)\s*\(" % "|".join(sorted(tsql_owner.CONVERSION_FUNCTIONS)), re.I)
DATE_TEXT_CLASSES = ("DateSql", "DateText")


def _rule_built(node):
    """True for a node that a rule built (no node number of P7, or numbered by the second typing pass), not a cast of
    the conversion point (``tsql_cast_src``)."""
    return node.meta_get("tsql_cast_src") is None and (node.meta_get("nid") is None
                                                       or bool(node.meta_get("tsql_rule_made")))


def _user_node(node):
    """True for a node of the user's statement as the parser made it (a node number of P7, not made by a rule)."""
    return node.meta_get("nid") is not None and not node.meta_get("tsql_rule_made") and not node.meta_get(
        "tsql_raw") and not node.meta_get("tsql_shim") and not made(node)


def _final_class(node, rc):
    """The node-class whitelist of the final tree: a node of the user's statement whose
    class no rule knows for the target (``tsql_owner.FINAL_CLASSES``), or a call of a function that SQLGlot keeps
    as it was written (``exp.Anonymous``, not a schema-qualified user function or a table source) whose name is not
    known for the target, would pass to the target unchecked: R25 with the reason. G10: a call with
    the name that the user wrote (``tsql_dialects.written_names``) is known only by the strict list of T-SQL names
    of the target (``tsql_owner.FINAL_FUNCTIONS``); a user call that a rule renamed is known by the names that the
    rules write (``tsql_owner.RULE_FUNCTIONS``)."""
    name = type(node).__name__
    if name not in tsql_owner.FINAL_CLASSES.get(rc.target, ()):
        rc.refuse("R25", node=node, detail=FINAL_CLASS_DETAIL % ("form", name, rc.target))
        return
    if isinstance(node, exp.Anonymous) and not isinstance(node.parent, (exp.Dot, exp.Table)):
        call = (tsql_name(node) or "").upper()
        written = {written_name for _, written_name in tsql_dialects.written_names(node)}
        known = tsql_owner.FINAL_FUNCTIONS if not written or call in written else tsql_owner.RULE_FUNCTIONS
        if call not in known.get(rc.target, ()):
            rc.refuse("R25", node=node, detail=FINAL_CLASS_DETAIL % ("function", call, rc.target))


def _final_owner(node, rc):
    """The run-time provenance of one node of the final tree: a CAST or
    TRY_CAST that a rule built, a target conversion function (``fn``: TO_NUMBER, TO_CHAR ..), a DateSql with a
    conversion text when its class is watched, and a ``tsql_type`` mark carry the mark of an owner, else R25
    internal. Only while the provenance is instrumented (``tsql_owner.instrumented``, the checks): the default path
    writes no marks."""
    if not tsql_owner.active():
        return
    if isinstance(node, exp.Cast) and _rule_built(node):
        record = tsql_owner.provenance(node)
        if not tsql_owner.owned(record, tsql_owner.KIND_CAST):
            rc.refuse("R25", node=node, detail=OWNER_COVERAGE % (
                "the CAST %s that %s built" % (" ".join(node.sql(dialect="tsql").split())[:60],
                                               tsql_owner.describe(record))))
    elif isinstance(node, exp.Anonymous) and node.meta_get("tsql_raw"):
        name = (node.name or "").upper()
        if name in tsql_owner.CONVERSION_FUNCTIONS:
            record = tsql_owner.provenance(node)
            if not tsql_owner.owned(record, "fn:%s" % name):
                rc.refuse("R25", node=node, detail=OWNER_COVERAGE % (
                    "the conversion function %s that %s built" % (name, tsql_owner.describe(record))))
    elif type(node).__name__ in DATE_TEXT_CLASSES and tsql_owner.watched(node) == tsql_owner.KIND_DATE \
            and CONVERSION_TEXT.search(node.this if isinstance(node.this, str) else ""):
        record = tsql_owner.provenance(node)
        if not tsql_owner.owned(record, tsql_owner.KIND_DATE):
            rc.refuse("R25", node=node, detail=OWNER_COVERAGE % (
                "the date text %s that %s built" % (type(node).__name__, tsql_owner.describe(record))))
    if node.meta_get("tsql_type") and not tsql_owner.type_owned(node):
        rc.refuse("R25", node=node, detail=OWNER_COVERAGE % (
            "the T-SQL type mark of a %s that %s wrote" % (type(node).__name__,
                                                           tsql_owner.describe(tsql_owner.type_provenance(node)))))


def final_cast_check(root, rc):
    """The cast check of the final tree (after
    ``final_volatile_check``, before the generator, in both modes): no T-SQL conversion reaches the generator
    without the lowered mark of the conversion owner (``tsql_convert``, ``lower_cast``). A T-SQL conversion is a
    CAST, TRY_CAST, CONVERT or TRY_CONVERT of the user's text (it has the node number of P7 and is not one that a rule
    made: ``tsql_made``, ``tsql_rule_made``) or of the conversion point (``tsql_cast_src``). It carries
    ``tsql_lowered``, or the translation is refused (R25 internal): a rule that drops the owner or a disabled lowering
    would else reach the native CAST of the target. A cast of ``RECIPE_DATE`` that its D rule kept (D15 of a time
    value to time) is the D rule's form.

    In the same walk, every CAST and
    TRY_CAST that a rule built, every target conversion function that ``fn`` built (TO_NUMBER, TO_CHAR, TO_DATE,
    TO_TIMESTAMP, TO_BINARY_DOUBLE, TO_BINARY_FLOAT, TO_NCHAR, TO_CLOB, FROM_TZ ..) and every ``tsql_type`` mark
    carries the mark of an owner (an owner scope, or a reviewed builder site of ``tsql_owner_sites``), and a type mark
    that ``sql_type`` refused to honour during the translation is refused here too (R25 internal: a second owner).
    Then the node-class whitelist of the target (``_final_class``) for the nodes of the user's statement."""
    for node in root.walk():
        if isinstance(node, (exp.Cast, exp.Convert)) and not made(node) \
                and node.meta_get("tsql_lowered") is None and (
                    node.meta_get("tsql_cast_src") is not None or (node.meta_get("nid") is not None
                                                                   and not node.meta_get("tsql_rule_made"))):
            what = "the %s %s" % ("conversion" if node.meta_get("tsql_cast_src") else "T-SQL",
                                  " ".join(node.sql(dialect="tsql").split())[:80])
            rc.refuse("R25", node=node, detail=CAST_COVERAGE % (what + " reached the generator"))
        _final_owner(node, rc)
        if rc.oracle and (isinstance(node, exp.TryCast) or (isinstance(node, (exp.Cast, exp.Convert))
                                                             and node.args.get("safe"))):
            rc.refuse("R25", node=node, detail="internal: a TRY_CAST or TRY_CONVERT reached the Oracle generator "
                      "(Oracle 19c has neither)")
        if _user_node(node):
            _final_class(node, rc)
    for (what, site), count in sorted((rc.data.get(tsql_owner.UNOWNED) or {}).items()):
        rc.refuse("R25", detail=OWNER_COVERAGE % ("%d read(s) of a T-SQL %s that %s wrote" % (count, what, site)))


def emitted_volatile_check(sql, rc):
    """The volatile check of the emitted SQL text ``sql`` (after the
    output check of P15, in both modes), the backstop of the tree checks for a copy that the generator makes: when the
    T-SQL holds a random or a sequence value, the text must not name the random values (``RANDOM(``,
    ``GEN_RANDOM_UUID(``, ``DBMS_RANDOM.VALUE``, ``SYS_GUID(`` ..) or the sequence values (``NEXTVAL``) more often
    than the T-SQL and the final tree (``final_volatile_check``) name them, each kind on its own and with the
    sequences only on PostgreSQL (``_copy_counts``), else R25. String literals, quoted names and comments are not
    read (``emitted_volatile_counts``)."""
    before = _volatile_before(rc)
    if before is None or not any(_copy_counts(before, rc)):
        return
    final = rc.data.get("volatile_final") or before
    limit = tuple(min(a, b) for a, b in zip(_copy_counts(before, rc), _copy_counts(final, rc)))
    copied = _volatile_copied(limit, _copy_counts(emitted_volatile_counts(sql), rc))
    if copied is not None:
        rc.refuse("R25", detail=VOLATILE_DETAIL % (("the SQL text",) + copied))


def emitted_volatile_counts(sql):
    """(random, sequence): the names of random values and of sequence values in the SQL text ``sql``, outside its
    string literals, quoted names and comments."""
    random = sequence = 0
    for match in EMITTED_VOLATILE_RE.finditer(sql or ""):
        if match.group("random"):
            random += 1
        elif match.group("sequence"):
            sequence += 1
    return random, sequence


def final_slots(root, rc):
    """The assignment targets of the final tree (``assignment_slots`` again,
    after P12) each hold a value that the conversion point decided for that column: the value or a node inside it
    (a rule that converts a value keeps it in its form: ``(v <> 0)``, ``TO_CHAR(v)``) carries the slot mark of its
    column, or it is NULL or
    DEFAULT, the column itself, a CASE whose results are such
    values (M13), a column of a derived table of the statement whose items in every branch are such values (the
    USING source of M06, the rows of M01 around NEXTVAL), or MIN / MAX of such a column (the T05 wrapper of a
    UNION, EXCEPT or INTERSECT shows ``MIN(u_.c)`` of the merged rows, one of the decided values). A rule that builds
    a SET or INSERT value of its own (M06, M07, M12 and M13 copy the converted values; ``keeps_check`` marks only the
    write nodes) is refused (R25), so an unconverted value cannot pass."""
    for column, node, merged, what in assignment_slots(root, rc):
        if column is None:
            continue
        if not _slot_value(node, _slot_key(column), root, 0):
            rc.refuse("R25", node=node, detail=COVERAGE % ("%s for column %s on the final tree" % (what, column.name)))


def _slot_key(column):
    """The identity of an assignment target column (``ColumnInfo``) in the slot marks: its table key and its name."""
    return tuple(column.table or ()) + (column.name.lower(),)


def _slot_value(node, key, root, depth):
    if any(key in (n.meta_get("tsql_slot") or ()) for n in node.walk()):
        return True
    if node.meta_get("tsql_slot") is not None:
        return False
    while isinstance(node, exp.Paren):
        node = node.this
    if null_constant(node) or _skip_value(node):
        return True
    if depth > 4:
        return False
    if isinstance(node, exp.Column) and not isinstance(node.this, exp.Star):
        if node.name.lower() == key[-1] and not isinstance(root, exp.Insert) \
                and node.find_ancestor(exp.Select) is None and _target_column(node, root):
            return True
        items = _derived_items(node, root)
        return bool(items) and all(_slot_value(i, key, root, depth + 1) for i in items)
    if isinstance(node, (exp.Min, exp.Max)):
        arg = node.this
        while isinstance(arg, (exp.Paren, exp.Collate)):
            arg = arg.this
        if not isinstance(arg, exp.Column) or isinstance(arg.this, exp.Star) or not arg.table:
            return False
        items = _derived_items(arg, root)
        return bool(items) and all(_slot_value(i, key, root, depth + 1) for i in items)
    if isinstance(node, exp.Case):
        ifs = node.args.get("ifs") or []
        default = node.args.get("default")
        return bool(ifs) and all(_slot_value(i.args.get("true"), key, root, depth + 1) for i in ifs) and (
            default is None or _slot_value(default, key, root, depth + 1))
    return False


def _target_column(column, root):
    """True when ``column`` names the write target itself (no table, or the target's name or alias)."""
    if not column.table:
        return True
    target = root.this.this if isinstance(root.this, exp.Schema) else root.this
    return isinstance(target, exp.Table) and column.table.lower() in {
        (target.alias_or_name or "").lower(), (target.name or "").lower()}


def _derived_source(column, root):
    """The derived relation that ``column`` reads on the tree ``root``, else, for a qualified name that no
    query of its scope chain has a relation of, the first derived table of that alias in the statement (a value that
    a rule moved out of its query), or None."""
    found, binding = tsql_binding.locate(column, active_context(), keys=False)
    origin = binding.origin if binding is not None else None
    if origin is not None and origin.kind in ("derived", "values"):
        return origin.scope
    if found or not column.table:
        return None
    name = column.table.lower()
    return next((s for s in root.find_all(exp.Subquery) if (s.alias_or_name or "").lower() == name), None)


def derived_outputs(table):
    """The output of the derived source ``table`` (a derived table, a VALUES table or a CTE): (names, rows, complete).
    ``names``: the output names in lower case (the alias column list, else the item names of the left-most branch);
    ``rows``: the select-list items of every SELECT branch and the values of every VALUES row, from left to right
    (with an explicit stack: a chain of 1,000 branches); ``complete``: False when a branch is neither. The one reader
    of the output names and items of a derived source for the coverage check (``_derived_items``) and the volatile
    owner."""
    alias = table.args.get("alias")
    rows, complete = [], True
    stack = [table if isinstance(table, exp.Values) else table.this]
    while stack:
        node = _setop_operand(stack.pop())
        if isinstance(node, exp.SetOperation):
            stack.extend((node.expression, node.this))
        elif isinstance(node, exp.Values):
            rows.extend(list(row.expressions) for row in node.expressions if isinstance(row, exp.Tuple))
        elif isinstance(node, exp.Select):
            rows.append(list(node.expressions))
        else:
            complete = False
    if alias is not None and alias.columns:
        names = [c.name.lower() for c in alias.columns]
    else:
        names = [(item.alias_or_name or "").lower() for item in rows[0]] if rows else []
    return names, rows, complete


def _derived_items(column, root):
    """The items of every branch of the derived table that ``column`` reads (by its output name in the left-most
    branch, or by its position in the alias column list), or None (a base table, an unknown source).
    GD: the derived table is the source that the column sees (``_derived_source``), not the first subquery of that
    alias in the statement. The names and items come from ``derived_outputs``. A bare name
    reads the derived table that the resolver binds it to (the output slots of the unaliased wrapper of Q05 lead to
    the decided items of the branch); the same-name rule of the column itself stays out of an INSERT source."""
    sub = _derived_source(column, root)
    if not isinstance(sub, exp.Subquery):
        return None
    names, rows, complete = derived_outputs(sub)
    if not rows or not complete or column.name.lower() not in names:
        return None
    index = names.index(column.name.lower())
    if any(index >= len(row) for row in rows):
        return None
    return [row[index].unalias() for row in rows]


def assign_conversion(root, rc):
    """The one conversion point of written values, before the rule walks (P8): every value of
    ``write_values`` gets the mark ``tsql_write_column`` (its catalogue column: the L01 write context reads it), the
    type of its clock functions, NEWID and DATEADD, and a value written into a text column the T-SQL
    ``CAST(value AS <column type>)`` of X09 (``_into_text``), which the CAST rules of P2 (X09, X10, X16, X24) and P3
    translate. X06 (int columns) and X15 (bit columns) read the same list at the end of the walk. An INSERT or a
    MERGE into a CTE writes the base table of the CTE in SQL Server, the targets would write a table of that name:
    R25."""
    if not rc.write or not isinstance(root, (exp.Insert, exp.Update, exp.Merge)):
        return False
    rc.data["write_volatile"] = volatile_counts(root)
    target = _cte_write_target(root)
    if target is not None:
        rc.refuse("R25", node=target, detail="INSERT or MERGE into the CTE %s: SQL Server writes the base table of "
                  "the CTE (write the base table itself)" % target.name)
        return False
    changed = isinstance(root, exp.Insert) and _expand_write_stars(root, rc)
    changed = (isinstance(root, exp.Insert) and _write_boundary(root, rc)) or changed
    changed = (isinstance(root, exp.Insert) and _typed_nulls(root, rc)) or changed
    for group in write_values(root, rc):
        for value in group.values:
            value.meta["tsql_write_column"] = group.column
            _type_write_functions(value)
        dtype = build_type(group.column.tsql) if group.column.tsql else None
        if dtype is None:
            for value in group.values:
                _decide(value, "untyped", group.column)
            continue
        vtypes = {id(value): sql_type(value) for value in group.values}
        for value in group.values:
            vtype = vtypes[id(value)]
            if vtype is not None and _type_clash(kind(vtype), dtype):
                rc.refuse("R25", node=value, detail="SQL Server raises Msg 206 (operand type clash): %s is "
                          "incompatible with %s (column %s)" % (vtype.sql(dialect="tsql"), group.column.tsql,
                                                                group.column.name))
        if dtype.this in TEXT_TYPES:
            if _into_text(group, dtype, rc, vtypes):
                changed = True
                rc.applied("X09")
        elif dtype.this == T.UUID:
            changed = _into_uuid(group, rc, vtypes) or changed
        elif _into_typed(group, dtype, vtypes, rc=rc):
            changed = True
        for value in group.values:
            if value.meta_get("tsql_assign") is not None or value.parent is None:
                continue
            if _into_text_skip(value) or _skip_value(value):
                _decide(value, "skip", group.column)
            elif not _may_convert(value, dtype, vtypes, rc):
                _decide(value, "kept", group.column)
            else:
                rule = _later_rule(group, value, dtype)
                if rule is not None:
                    _pending(value, rule, group.column, rc)
    return changed


DefaultColumn = collections.namedtuple("DefaultColumn", "name tsql target_type")
DEFAULT_FAULTS = {"overflow": "Msg 8115", "zero": "Msg 8134", "invalid": "Msg 3623"}


def _default_values(root, rc):
    """The DEFAULT values of a CREATE TABLE or ALTER TABLE statement with the column that each one fills: (value,
    column, T-SQL type or None). A column definition names its type; ``ADD CONSTRAINT .. DEFAULT v FOR c`` (an
    ALTER COLUMN .. SET DEFAULT of the parser) takes the type of the catalogue column. A computed column has no
    DEFAULT."""
    if not isinstance(root, (exp.Create, exp.Alter)):
        return []
    out = []
    for coldef in root.find_all(exp.ColumnDef):
        constraints = list(coldef.args.get("constraints") or ())
        if any(isinstance(c.kind, exp.ComputedColumnConstraint) for c in constraints):
            continue
        dtype = coldef.args.get("kind") if isinstance(coldef.args.get("kind"), exp.DataType) else None
        column = DefaultColumn(coldef.name, dtype.sql(dialect="tsql") if dtype is not None else None, None)
        for constraint in constraints:
            if isinstance(constraint.kind, exp.DefaultColumnConstraint) and \
                    isinstance(constraint.kind.this, exp.Expression):
                out.append((constraint.kind.this, column, dtype))
    if isinstance(root, exp.Alter):
        from . import tsql_dml
        info = tsql_dml._table_info(rc, root.this)
        for action in root.args.get("actions") or ():
            default = action.args.get("default") if isinstance(action, exp.AlterColumn) else None
            if not isinstance(default, exp.Expression) or action.args.get("dtype") is not None:
                continue
            col = info.columns.get(action.name.lower()) if info is not None else None
            dtype = build_type(col.tsql) if col is not None and col.tsql else None
            out.append((default, col or DefaultColumn(action.name, None, None), dtype))
    return out


def _fold_float(node):
    """The binary64 value of a constant float expression of literals, + - * /, unary minus and SQRT (Python float
    arithmetic is the IEEE arithmetic of SQL Server for these), or the SQL Server fault it raises ("overflow",
    "zero", "invalid"). A part without a float literal keeps its T-SQL type until it meets a float: ``_fold_exact``
    computes it, and
    a part that it cannot compute (a decimal division) stops the fold. None when the expression holds another node
    or no float literal."""

    def is_float(n):
        return isinstance(n, exp.Literal) and not n.is_string and kind(sql_type(n)) == "float"

    if not any(is_float(n) for n in node.walk()):
        return None

    def value(n):
        while isinstance(n, exp.Paren):
            n = n.this
        if isinstance(n, exp.Sqrt):
            v = value(n.this)
            if v < 0:
                raise ArithmeticError("invalid")
            return v ** 0.5
        if not any(is_float(item) for item in n.walk()):
            exact = _fold_exact(n)
            if exact is None:
                raise LookupError
            if isinstance(exact, str):
                raise ArithmeticError(exact)
            return float(exact[0])
        if isinstance(n, exp.Literal) and not n.is_string:
            return float(n.this)
        if isinstance(n, exp.Neg):
            return -value(n.this)
        if isinstance(n, (exp.Add, exp.Sub, exp.Mul, exp.Div)):
            a, b = value(n.this), value(n.expression)
            if isinstance(n, exp.Div) and b == 0:
                raise ArithmeticError("zero")
            v = {exp.Add: a + b, exp.Sub: a - b, exp.Mul: a * b}[type(n)] if not isinstance(n, exp.Div) else a / b
            if v != v or v in (float("inf"), float("-inf")):
                raise ArithmeticError("overflow")
            return v
        raise LookupError
    try:
        return value(node)
    except ArithmeticError as fault:
        return str(fault)
    except (LookupError, ValueError, OverflowError):
        return None


class _ConstantFault(Exception):
    pass


EXACT_INT_TEXT = re.compile(r"\d+")
EXACT_DECIMAL_TEXT = re.compile(r"\d+\.\d*|\.\d+")
EXACT_OPERATORS = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)


def _fold_exact(node):
    """The SQL Server value of a constant expression of integer and decimal literals, + - * / % and unary minus:
    (value, "int" | "decimal"), the fault it raises ("overflow": Msg 8115, "zero": Msg 8134), or None when the
    expression holds another node (a float literal, a function, a column) or divides a decimal (its scale is not
    modelled). An integer literal is int inside the int range and decimal outside it; ``-2147483648`` written with
    its sign is int (measured on SQL Server 2022: ``(-2147483648 / -1)`` raises Msg 8115, ``(2147483648 - 1)`` is
    2147483647). int with int is int arithmetic (Msg 8115 outside the int range at each step, / truncates toward
    zero, % takes the sign of the dividend), int with decimal is decimal arithmetic in the type of each step
    (``decimal_result``; an integer literal is decimal(digits, 0), another int decimal(10,0)): the value rounds half
    away from zero to the scale of the step, and passes the precision with Msg 8115."""
    low, high = INT_RANGES[T.INT]

    def literal(n, sign=1):
        text = n.name or ""
        if n.is_string or n.meta_get("tsql_money") or n.meta_get("tsql_v01_value"):
            raise LookupError
        if EXACT_INT_TEXT.fullmatch(text):
            number = sign * Decimal(text)
            digits = max(len(text.lstrip("0")), 1)
            return number, "int" if low <= number <= high else "decimal", (min(digits, 38), 0)
        if EXACT_DECIMAL_TEXT.fullmatch(text):
            return sign * Decimal(text), "decimal", ps_of(_literal_type(n))
        raise LookupError

    def value(n):
        while isinstance(n, exp.Paren):
            n = n.this
        if isinstance(n, exp.Literal):
            return literal(n)
        if isinstance(n, exp.Neg):
            if isinstance(n.this, exp.Literal):
                return literal(n.this, -1)
            number, k, ps = value(n.this)
            if k == "int" and not low <= -number <= high:
                return -number, "decimal", (10, 0)
            return -number, k, ps
        if not isinstance(n, EXACT_OPERATORS):
            raise LookupError
        (a, ka, pa), (b, kb, pb) = value(n.this), value(n.expression)
        k = "int" if ka == kb == "int" else "decimal"
        if isinstance(n, (exp.Div, exp.Mod)):
            if b == 0:
                raise _ConstantFault("zero")
            if k != "int":
                raise LookupError
            quotient = (a / b).to_integral_value(rounding=ROUND_DOWN)
            number = quotient if isinstance(n, exp.Div) else a - b * quotient
        else:
            number = a + b if isinstance(n, exp.Add) else a - b if isinstance(n, exp.Sub) else a * b
        if k == "int":
            if not low <= number <= high:
                raise _ConstantFault("overflow")
            return number, k, (10, 0)
        p, scale = decimal_result(OPS[type(n)], pa, pb)
        number = number.quantize(Decimal(1).scaleb(-scale), rounding=ROUND_HALF_UP)
        if abs(number) >= Decimal(10) ** (p - scale):
            raise _ConstantFault("overflow")
        return number, k, (p, scale)

    with localcontext() as context:
        context.prec = 100
        try:
            number, k, _ = value(node)
            return number, k
        except _ConstantFault as fault:
            return str(fault)
        except (LookupError, InvalidOperation):
            return None


def _exact_fault_into(number, dtype):
    """The SQL Server error of the conversion of the exact constant ``number`` into a column of type ``dtype`` at an
    INSERT (measured on SQL Server 2022): Msg 220 for tinyint and smallint and Msg 8115 for int and bigint outside
    their range (a decimal truncates toward zero first: ``int DEFAULT (2147483647.5 + 0)`` stores 2147483647), Msg
    8115 for decimal(p, s) when the value rounded half away from zero to s places has more than p - s integral
    digits (``decimal(5,2) DEFAULT (999 + 1)``); None for another type."""
    if dtype is None:
        return None
    if dtype.this in INT_RANGES:
        low, high = INT_RANGES[dtype.this]
        if low <= number.to_integral_value(rounding=ROUND_DOWN) <= high:
            return None
        return "Msg 220" if dtype.this in (T.TINYINT, T.UTINYINT, T.SMALLINT) else "Msg 8115"
    if dtype.this == T.DECIMAL:
        parts = ps_of(dtype) or (18, 0)
        p, scale = parts
        with localcontext() as context:
            context.prec = 100
            rounded = number.quantize(Decimal(1).scaleb(-scale), rounding=ROUND_HALF_UP)
        return "Msg 8115" if abs(rounded) >= Decimal(10) ** (p - scale) else None
    return None


def _arithmetic_nodes(node):
    """``node`` and every node below it through parentheses, unary minus and + - * / % (the steps that SQL Server
    computes for a constant expression; the branches of CASE and the arguments of a function are left out)."""
    out, pending = [], [node]
    while pending:
        item = pending.pop()
        if isinstance(item, (exp.Paren, exp.Neg) + EXACT_OPERATORS):
            out.append(item)
            pending.extend(c for c in (item.this, item.args.get("expression")) if isinstance(c, exp.Expression))
    return out


def _default_fault(value, dtype):
    """The SQL Server error of a constant DEFAULT value at an INSERT that uses it: a float expression that overflows,
    divides by zero or takes the root of a negative value (``_fold_float``), an int or decimal step that overflows
    or divides by zero (``_fold_exact``, measured: ``int DEFAULT
    (2147483647 + 1)``, ``(2 * 1500000000)``, ``(2147483647 + 1 - 1)``, ``((2147483647 + 1) * 0)``, also into a
    bigint or float column, raise Msg 8115; ``(10 / 0)`` and ``(7 % 0)`` Msg 8134; Oracle stored 2147483648 or
    raised when it made the table), an integer literal outside the range of an int column (Msg 220 for tinyint and
    smallint, Msg 8115 for int and bigint), or an exact constant outside the range of the column type
    (``_exact_fault_into``: ``smallint DEFAULT (32767 + 1)`` Msg 220, ``bigint DEFAULT (9223372036854775807 + 1)``
    and ``decimal(5,2) DEFAULT (999 + 1)`` Msg 8115; Oracle raised ORA-01438 when it made the table). None when the
    value raises nothing that the translator can see."""
    folded = _fold_float(value)
    if isinstance(folded, str):
        return DEFAULT_FAULTS[folded]
    for step in _arithmetic_nodes(value):
        exact = _fold_exact(step)
        if isinstance(exact, str):
            return DEFAULT_FAULTS[exact]
    bare = value
    while isinstance(bare, exp.Paren):
        bare = bare.this
    if dtype is not None and dtype.this in INT_RANGES and _out_of_range(bare, dtype):
        return "Msg 220" if dtype.this in (T.TINYINT, T.UTINYINT, T.SMALLINT) else "Msg 8115"
    exact = _fold_exact(value)
    if isinstance(exact, tuple):
        return _exact_fault_into(exact[0], dtype)
    return None


def default_conversion(root, rc):
    """SQL Server converts a DEFAULT value to the
    column type at each INSERT that uses it, as it converts a written value (measured: ``int DEFAULT 2.7`` stores 2,
    ``decimal(5,2) DEFAULT 1.005E0`` stores 1.00, ``real DEFAULT 1E-50`` stores 0, through an INSERT that leaves
    the column out, ``DEFAULT VALUES`` and ``ADD CONSTRAINT .. DEFAULT .. FOR``). The targets store the value with
    their own assignment (3, 1.01, an underflow error). Each DEFAULT of a column of a known type gets the conversion
    of the conversion point (``_into_text``, ``_into_uuid``, ``_into_typed``: the "assign" entries of the table and
    the finalizer); a value that a later write rule would convert in an INSERT (a text literal into a date or number
    column) gets that CAST here, as no write rule reads a DEFAULT. A bit column keeps the K01 / K06 forms on
    PostgreSQL; on Oracle (NUMBER(1)) it gets the X15 value of an INSERT; a text that SQL Server cannot
    convert stays (``'abc'``: Msg 245 and ORA-01722 at the INSERT that uses it). A DEFAULT of a catalogue column
    without a type is refused (R19), except NULL; ``ADD CONSTRAINT .. DEFAULT .. FOR`` a column that the catalogue
    does not hold (an unknown table) keeps its value, as K06 wrote it before the conversion. Oracle evaluates a
    constant DEFAULT when it makes the table, so a constant that raises in SQL Server (only at an INSERT that uses it)
    is refused
    there (``_default_fault``)."""
    if not rc.write:
        return False
    changed = False
    for value, column, dtype in _default_values(root, rc):
        bare = _bare(value)
        if isinstance(bare, exp.Null) or null_constant(bare):
            continue
        fault = _default_fault(value, dtype) if rc.oracle else None
        if fault is not None:
            rc.refuse("R25", node=value, detail="the constant DEFAULT of column %s raises %s in SQL Server at an INSERT "
                      "that uses it; Oracle evaluates it when it makes the table" % (column.name, fault))
            continue
        if dtype is None:
            if isinstance(column, DefaultColumn):
                continue
            rc.refuse("R19", node=value, detail="the DEFAULT of column %s, whose type the catalogue does not give: SQL "
                      "Server converts the value to the column type" % column.name)
            continue
        if kind(dtype) == "bit":
            text = literal_text(value)
            if rc.oracle and (text is None or bit_text_flag(text) is not None):
                new = _bit_value_for_column(value, rc)
                if new is not None and new is not value:
                    value.replace(new)
                    changed = True
            continue
        vtype = sql_type(value)
        if vtype is not None and _type_clash(kind(vtype), dtype):
            rc.refuse("R25", node=value, detail="SQL Server raises Msg 206 (operand type clash): %s is incompatible "
                      "with %s (column %s)" % (vtype.sql(dialect="tsql"), column.tsql, column.name))
            continue
        group = WriteGroup(column, [value], False, True, False)
        vtypes = {id(value): vtype}
        if dtype.this in TEXT_TYPES:
            changed = _into_text(group, dtype, rc, vtypes) or changed
        elif dtype.this == T.UUID:
            changed = _into_uuid(group, rc, vtypes) or changed
        else:
            changed = _into_typed(group, dtype, vtypes, rc=rc) or changed
        if value.meta_get("tsql_assign") is None and value.parent is not None and not _into_text_skip(value) \
                and not _skip_value(value) and _may_convert(value, dtype, vtypes, rc):
            def build(v):
                cast = set_type(exp.Cast(this=typed_value(v, vtypes), to=dtype.copy()), dtype.copy())
                cast.meta["tsql_cast_src"] = "assign"
                return cast
            _decide(wrap_in_place(value, build), "cast", column)
            _decide(value, "cast", column)
            changed = True
    return changed


INT_PARAMETERS = {
    exp.Left: ("expression",), exp.Right: ("expression",), exp.Space: ("this",), exp.Repeat: ("times",),
    exp.Round: ("decimals", "truncate"),
    exp.DateFromParts: ("year", "month", "day"),
    exp.TimestampFromParts: ("year", "month", "day", "hour", "min", "sec", "milli"),
    exp.Stuff: ("start", "length"), exp.StrPosition: ("position",), exp.DateAdd: ("expression",),
    exp.Substring: ("start", "length"),
}
ANONYMOUS_FLOAT_PARAMETERS = {"LOG10": (0,)}
ANONYMOUS_INT_PARAMETERS = {"NCHAR": (0,), "CHOOSE": (0,), "TIMEFROMPARTS": tuple(range(4)),
                            "DATETIME2FROMPARTS": tuple(range(7)),
                            "SMALLDATETIMEFROMPARTS": tuple(range(5)), "DATETIMEOFFSETFROMPARTS": tuple(range(9))}
INT_PARAMETER_KINDS = ("bit", "float", "decimal", "money")


def _int_parameter_args(root, rc):
    """(argument, "int" | "bigint") of each int parameter and of the bigint offset of LAG and LEAD, in one walk; the
    constant offset is settled first (``_lag_constant_offset``), and one that it wrote or refused is left out."""
    for node in root.find_all(*INT_PARAMETERS, *BIGINT_PARAMETERS, exp.Chr, exp.Anonymous):
        if made(node):
            continue
        if isinstance(node, exp.Chr):
            if node.expressions:
                yield node.expressions[0], "int"
        elif isinstance(node, exp.Anonymous):
            for position in ANONYMOUS_INT_PARAMETERS.get((node.name or "").upper(), ()):
                if position < len(node.expressions):
                    yield node.expressions[position], "int"
        elif type(node) in BIGINT_PARAMETERS:
            offset = _lag_constant_offset(node, rc)
            if offset is not None:
                yield offset, "bigint"
        else:
            name = "bigint" if max_input(node) else "int"
            for slot in INT_PARAMETERS[type(node)]:
                arg = node.args.get(slot)
                if isinstance(arg, exp.Expression) and not (isinstance(node, exp.DateAdd) and _outside_int(arg)):
                    yield arg, name


MAX_INPUT_ARGS = {exp.Substring: ("this",), exp.Left: ("this",), exp.Right: ("this",), exp.Repeat: ("this",),
                  exp.Stuff: ("this", "expression"), exp.StrPosition: ("this",)}
MAX_INPUT_TYPES = (T.VARCHAR, T.NVARCHAR, T.VARBINARY)


def max_input(node):
    """True when the text input of SUBSTRING, LEFT, RIGHT, REPLICATE, STUFF (the text or the inserted text) or
    CHARINDEX (the searched text) has a max type (varchar(max), nvarchar(max), varbinary(max)): SQL Server converts
    the count, the start and the length to bigint then (part 2, measured
    on SQL Server 2022: SUBSTRING(CAST('abc' AS varchar(max)), 1, CAST(2147483648 AS bigint)) is 'abc', a start of
    2147483648 gives '', -2147483649 with the length 2147483652 gives 'ab', LEFT and RIGHT give 'abc', CHARINDEX with
    the start 2147483648 is 0, STUFF with that start is NULL and with that length 'x', REPLICATE of '' is ''; a value
    past the bigint range raises Msg 8115 for bigint, 2147483648.7 is 2147483648). The other inputs, text and ntext
    included, take int (Msg 8115 for int; also CHARINDEX of a max text in a text that is not max)."""
    for slot in MAX_INPUT_ARGS.get(type(node), ()):
        dtype = sql_type(unwrap_text_cast(node.args.get(slot)))
        if dtype is not None and dtype.this in MAX_INPUT_TYPES and text_length(dtype) == "max":
            return True
    return False


def _outside_int(node):
    """True for a number literal outside the int range after the truncation of its fraction: the D rules refuse such
    a DATEADD or EOMONTH count (``tsql_dates._int_count``, Msg 8115 or 232)."""
    value = number_value(node)
    return value is not None and not -2 ** 31 <= int(value) <= 2 ** 31 - 1


FLOAT_PARAMETERS = (exp.Sqrt, exp.Exp, exp.Ln, exp.Sin, exp.Cos, exp.Tan, exp.Asin, exp.Acos, exp.Atan, exp.Atan2,
                    exp.Cot)
FLOAT_PARAMETER_KINDS = ("bit", "int", "decimal", "money")


def _float_parameter_args(root):
    for node in root.find_all(*FLOAT_PARAMETERS, exp.Log, exp.Anonymous):
        if made(node):
            continue
        if isinstance(node, exp.Anonymous):
            for position in ANONYMOUS_FLOAT_PARAMETERS.get((node.name or "").upper(), ()):
                if position < len(node.expressions):
                    yield node.expressions[position]
            continue
        for slot in ("this", "expression"):
            arg = node.args.get(slot)
            if isinstance(arg, exp.Expression):
                yield arg


BIGINT_PARAMETERS = {exp.Lag: ("offset",), exp.Lead: ("offset",)}
BIGINT_MAX = 9223372036854775807
PG_LAG_OFFSET_MAX = 2147483647


def _lag_constant_offset(node, rc):
    """The constant offset of LAG and LEAD: SQL Server converts it to bigint (LAG(x, 3000000000), 3000000000.0 and 3E9 give
    NULL on every row; 2.7 and 2.7E0 are 2, -0.5 is 0), raises Msg 8730 for a negative offset (-1, -2.5), Msg 8115
    past the bigint range (1E19, 9223372036854775808) and Msg 8115 for LEAD when the row position plus the offset
    passes the bigint range (LEAD(x, 9223372036854775800) on 16 rows; 9223372036854775790 gives NULL), and gives
    the default for a NULL offset (LAG(x, NULL, 5) is 5). A negative or too large constant, and a LEAD offset within
    2147483647 of the bigint maximum, is refused (R25; Oracle raised ORA-01428, PostgreSQL read LAG(x, -1) as LEAD(x,
    1)). PostgreSQL has only lag(x, integer) and gives NULL for a NULL offset: an offset past 2147483647 rows gives
    the same NULL or default, so PostgreSQL gets the int literal of the truncated offset, at most 2147483647, and
    2147483647 for a NULL offset. Returns the offset that the bigint conversion reads, or None (written, refused or
    NULL)."""
    offset = node.args.get("offset")
    if not isinstance(offset, exp.Expression):
        return None
    if null_constant(offset):
        if rc.postgres:
            node.set("offset", own(num(PG_LAG_OFFSET_MAX), "X13"))
        return None
    number = number_value(offset)
    if number is None:
        return offset
    whole = _bigint_constant(offset)
    name = type(node).__name__.upper()
    if whole is None:
        rc.refuse("R25", node=node, detail="the offset %s of %s raises Msg 8115 on SQL Server (the conversion of "
                  "the offset to bigint)" % (offset.sql(dialect="tsql"), name))
        return None
    if whole < 0:
        rc.refuse("R25", node=node, detail="the offset %s of %s raises Msg 8730 on SQL Server (an offset cannot be "
                  "negative)" % (offset.sql(dialect="tsql"), name))
        return None
    if whole > BIGINT_MAX or (isinstance(node, exp.Lead) and whole > BIGINT_MAX - PG_LAG_OFFSET_MAX):
        rc.refuse("R25", node=node, detail="the offset %s of %s raises Msg 8115 on SQL Server (the offset and the "
                  "row position are bigint values)" % (offset.sql(dialect="tsql"), name))
        return None
    if rc.postgres and (whole > PG_LAG_OFFSET_MAX or kind_of(_bare(offset)) != "int" or number != whole):
        node.set("offset", own(num(min(whole, PG_LAG_OFFSET_MAX)), "X13"))
        return None
    return offset


def _bigint_constant(literal):
    """The bigint that SQL Server converts the number literal ``literal`` to (also -n and (n)): its source value
    first, then the
    conversion of its family (``tsql_facts.convert``: a float or decimal truncates, money rounds); None when the
    conversion raises."""
    family = final_family(sql_type(_bare(literal)))
    exact = _final_source(literal, family)
    if exact is None:
        number = number_value(literal)
        return int(number.to_integral_value(rounding=ROUND_DOWN))
    converted = tsql_facts.convert("bigint", family, exact)
    return None if converted is None or isinstance(converted, tsql_facts.Raise) else int(converted)


def _plain_offset(offset):
    """True for an offset that PostgreSQL takes as it is: an integer literal from 0 to 2147483647."""
    number = number_value(offset)
    return number is not None and number == number.to_integral_value() and 0 <= number <= PG_LAG_OFFSET_MAX


def x13_lag_offset(node, rc):
    """X13 (PostgreSQL): an offset of LAG and LEAD that is no constant (``_lag_constant_offset`` wrote each
    constant) becomes ``CAST(CASE WHEN o < 0 THEN <raise> WHEN o IS NULL OR o > 2147483647 THEN 2147483647 ELSE o
    END AS INT)``: PostgreSQL has only lag(x, integer) (a bigint offset raised UndefinedFunction), SQL Server takes
    a bigint offset, gives the default for a NULL offset (measured: LAG(id, e_int, -7) with a NULL e_int is -7, as
    on Oracle; PostgreSQL gave NULL) and raises Msg 8730 for a negative one, which PostgreSQL read as the other
    direction (LAG(id, e_int) with -1). The raise is ``LN(0)`` (invalid argument, as Oracle's ORA-01428 for a
    negative offset). A LEAD offset within 2147483647 of the bigint maximum raises an overflow, as SQL Server raises
    Msg 8115 when the row position plus the offset passes the bigint range (a table of fewer rows than the rest
    returns the default there: loud, never silent). A random or sequence value in the offset is refused (the CASE
    names it up to five times)."""
    offset = node.args.get("offset")
    if made(node) or not isinstance(offset, exp.Expression) or _plain_offset(offset):
        return None
    if any(volatile_counts(offset, rc)):
        rc.refuse("R25", node=node, detail="the offset of %s holds a random or sequence value, which this translation "
                  "writes up to five times" % type(node).__name__.upper())
        return None
    pg_int = exp.DataType.build("INT", dialect="postgres")
    raised = own(exp.Cast(this=fn("LN", _pg_late_zero()), to=pg_int.copy()), "X13", "int")
    beyond = exp.or_(is_null(paren(offset.copy())), compare(exp.GT, paren(offset.copy()), num(PG_LAG_OFFSET_MAX)))
    whens = [(own(compare(exp.LT, paren(offset.copy()), num(0)), "X13"), raised)]
    if isinstance(node, exp.Lead):
        whens.append((own(compare(exp.GT, paren(offset.copy()), num(BIGINT_MAX - PG_LAG_OFFSET_MAX)), "X13"),
                      raise_overflow(offset.copy(), rc)))
    guarded = case(whens + [(own(beyond, "X13"), num(PG_LAG_OFFSET_MAX))], offset)
    holder = exp.Null()
    node.set("offset", holder)
    holder.replace(own(exp.Cast(this=guarded, to=pg_int), "X13", "int"))
    rc.applied("X13")
    return None


def int_parameter_casts(root, rc):
    """SQL Server converts a bit, float, real, decimal or money value of an int parameter to int, as
    ``CAST(x AS int)`` does (truncation of a float or decimal, rounding of money, Msg 8115 outside the range):
    the count of LEFT, RIGHT, SPACE and REPLICATE, CHAR and NCHAR, the digits and the
    function of ROUND, each part of the FROMPARTS functions (DATEFROMPARTS(2020.7E0, 1, 1) is 2020-01-01, measured;
    Oracle rounded the part in TO_CHAR and gave 2021-01-01), the decimal start and length of STUFF and the decimal
    start of CHARINDEX, the start and length of SUBSTRING, the count of DATEADD and the month count of EOMONTH, also a
    bigint one (finish
    DATEADD(nanosecond, 250E0, ..) adds 3 ticks, DATEADD(day, CAST(1.5 AS money), ..) 2 days,
    a bigint count past the int range raises Msg 8115; a literal count past the range keeps the static refusal of the D
    rules, ``_outside_int``) (the kinds that SQL Server rejects there are refused by ``static_type_errors``). PostgreSQL
    has no float or numeric form of these functions (left(text, double precision) does not exist). Each such argument
    gets ``CAST(x AS int)`` of the edge pass (context "argument", the CAST entry of the table), which the conversion
    owner lowers. The functions of a float argument (SQRT, EXP, LOG, the trigonometric functions, ATN2, COT; rows FX-11,
    MX-01, bitform-04, missed-01) take the float of a bit, int, decimal or money value the same way: SQL Server computes
    them in binary64 (EXP(300) is 1.9424263952412558E130, EXP(CAST(710 AS decimal(12,2))) raises Msg 8115; Oracle NUMBER
    raised ORA-01426, PostgreSQL numeric gave a value and other last digits, and PostgreSQL had no form for a boolean).
    The offset of LAG and LEAD is a bigint parameter:
    it gets ``CAST(x AS bigint)``, and its constants and the PostgreSQL int offset are ``_lag_constant_offset`` and
    ``x13_lag_offset``."""
    changed = False
    targets = {"int": build_type("int"), "bigint": build_type("bigint")}
    for arg, name in list(_int_parameter_args(root, rc)):
        if arg.parent is None or null_literal(arg):
            continue
        bare = _bare(arg)
        k = kind_of(bare)
        if k not in INT_PARAMETER_KINDS and not (name == "int" and k == "int" and getattr(
                sql_type(bare), "this", None) == T.BIGINT):
            continue
        wrap_in_place(arg, lambda v, t=targets[name]: tsql_edges.implicit_cast(v, t, "argument"))
        changed = True
    target = build_type("float")
    for arg in list(_float_parameter_args(root)):
        if arg.parent is None or kind_of(_bare(arg)) not in FLOAT_PARAMETER_KINDS or null_literal(arg):
            continue
        wrap_in_place(arg, lambda v: tsql_edges.implicit_cast(v, target, "argument"))
        changed = True
    return changed


def _decide(node, how, column):
    """The decision of the conversion point for one assignment target: "cast" (the conversion CAST, also on the
    value it holds), "union" (only the cast to the union type of the rows or branches, which SQL Server makes before
    the set operation: the column type needs no conversion, so a merge of the rows may follow), "later" (the rule
    ``tsql_assign_rule`` decides the value in P8 / P9 / P12 and settles its
    pending entry: ``_pending``), "kept" (nothing converts the value: ``_may_convert`` is false, or the conversion
    function left it on purpose), "skip" (NULL, DEFAULT) or "untyped" (a column without a T-SQL type). A value that
    the conversion functions leave and no later rule decides gets no decision: the coverage check refuses it."""
    node.meta["tsql_assign"] = how
    node.meta["tsql_assign_column"] = column
    return node


def _later_rule(group, value, dtype):
    """The rule that decides a written value that the conversion functions leave to it:
    X15 for a bit column (n <> 0 and the text flags), L01 for a date or time text literal, M02 for a text literal of
    VALUES or SET into a number column and for literal VALUES rows into a text column (M02 types the rows), X06 for
    literal VALUES rows into an int column; None when no rule decides it (a value that a conversion function missed:
    the coverage check refuses the write)."""
    column_kind = kind(dtype)
    bare = _bare(value)
    if column_kind == "bit":
        return "X15"
    if column_kind in ("date", "time"):
        return "L01" if str_literal(bare) else None
    if column_kind in NUMERIC_KINDS and str_literal(bare) and not group.from_query:
        return "M02"
    if group.several and group.from_values and _plain_literal(value):
        return {"int": "X06", "text": "M02"}.get(column_kind)
    return None


def _pending(value, rule, column, rc):
    """Record that ``rule`` must decide the written ``value`` (``rc.data["write_pending"]``; the value and
    the literal in its parentheses carry the number). The rule settles it (``tsql_base.settle_write``) when it decides
    the value, whether it changes it or not; ``final_write_check`` refuses an entry that is left."""
    number = rc.data.get("write_pending_last", 0) + 1
    rc.data["write_pending_last"] = number
    rc.data.setdefault("write_pending", {})[number] = (rule, column.name)
    node = value
    while node is not None:
        node.meta["tsql_assign_pending"] = number
        node = node.this if isinstance(node, (exp.Paren, exp.Neg)) else None
    _decide(value, "later", column)
    value.meta["tsql_assign_rule"] = rule


COVERAGE = "internal: %s (write coverage: the conversion point gave it no decision)"


def _coverage_insert_columns(insert, info):
    target = insert.this
    if isinstance(target, (exp.Schema, exp.Tuple)) and target.expressions and \
            all(isinstance(c, (exp.Column, exp.Identifier)) for c in target.expressions):
        names = [c.name.lower() for c in target.expressions]
    elif info is not None:
        names = [c.name.lower() for c in info.columns.values() if not c.identity]
    else:
        return None
    return [info.columns.get(name) if info is not None else None for name in names]


def _coverage_leaves(query):
    """The SELECT leaves of a query, left first, whether the query merges its rows (a UNION without ALL, INTERSECT, EXCEPT or
    DISTINCT anywhere) and the select-list positions that an ORDER BY of the query or of a branch names. The
    walk keeps its own stack (M01 writes 1,000 VALUES rows as a chain of 1,000 branches)."""
    leaves, merged, named = [], False, set()
    stack = [(query, None)]
    while stack:
        node, start = stack.pop()
        if start is not None:
            first = leaves[start] if len(leaves) > start else None
            if first is not None and node.args.get("order") is not None:
                named.update(_coverage_ordered(node.args["order"], first))
            continue
        while isinstance(node, (exp.Subquery, exp.Paren)) and not node.alias:
            node = node.this
        if isinstance(node, exp.SetOperation):
            merged = merged or isinstance(node, (exp.Intersect, exp.Except)) or bool(node.args.get("distinct"))
            stack.append((node, len(leaves)))
            stack.append((node.expression, None))
            stack.append((node.this, None))
        elif isinstance(node, exp.Select):
            merged = merged or node.args.get("distinct") is not None
            leaves.append(node)
            if node.args.get("order") is not None:
                named.update(_coverage_ordered(node.args["order"], node))
        else:
            leaves.append(None)
    return leaves, merged, named


def _coverage_ordered(order, first):
    """The positions of the select list of ``first`` that the ORDER BY ``order`` names (an ordinal, a name, the same
    item). An ORDER BY that the C1 boundary moved to its outer select (``tsql_boundary_order``) orders by the wb_
    column, the source value, whatever a later rule makes of the select item, so it names no position."""
    named = set()
    for ordered in order.expressions:
        if ordered.meta_get("tsql_boundary_order"):
            continue
        expr = ordered.this
        number = int_value(expr) if isinstance(expr, exp.Literal) else None
        for index, item in enumerate(first.expressions):
            if number == index + 1 or (isinstance(expr, exp.Column) and not expr.table and isinstance(item, exp.Alias)
                                        and item.alias.lower() == expr.name.lower()) \
                    or item.unalias().sql(dialect="tsql") == expr.sql(dialect="tsql"):
                named.add(index)
    return named


def assignment_slots(root, rc):
    """Every assignment target of the write ``root``, found without ``write_values``: [(column or
    None, node, merged, what)] for each value of INSERT VALUES and INSERT .. query (every SELECT leaf of a set
    operation; ``merged`` when the query merges, picks or orders the rows of that value), of MERGE WHEN NOT MATCHED
    INSERT, of UPDATE SET and of MERGE WHEN MATCHED UPDATE SET, and (column None, node, False, what) for a target that
    cannot get a decision: a * in a written row, an INSERT .. EXEC or another source, a SET item that is not col =
    value, a MERGE action that is not UPDATE, INSERT or DELETE, a variable assignment that V01 left. SELECT INTO
    makes its columns from the source (M16), OUTPUT INTO is refused by M04 (the final check sees what is left)."""
    out = []

    def insert(node, info):
        if node.args.get("default"):
            return
        columns = _coverage_insert_columns(node, info)
        if columns is None:
            out.append((None, node, False, "the target columns of an INSERT are unknown"))
            return
        source = node.expression
        while isinstance(source, (exp.Subquery, exp.Paren)) and not source.alias and source.this is not None:
            source = source.this
        rows, merged, named = [], False, set()
        if isinstance(source, exp.Values):
            rows = [r.expressions if isinstance(r, exp.Tuple) else [r] for r in source.expressions]
        elif isinstance(source, exp.Tuple):
            rows = [source.expressions]
        elif isinstance(source, (exp.Select, exp.SetOperation)):
            leaves, merged, named = _coverage_leaves(source)
            if any(leaf is None for leaf in leaves):
                out.append((None, node, False, "a branch of an INSERT source is not a SELECT"))
                return
            rows = [[i.unalias() for i in leaf.expressions] for leaf in leaves]
        else:
            out.append((None, node, False, "an INSERT source that is not VALUES or a query (%s)"
                        % type(source).__name__))
            return
        for row in rows:
            for index, value in enumerate(row):
                if _star(value):
                    out.append((None, value, False, "a * in a written row"))
                elif index < len(columns):
                    out.append((columns[index], value, merged or index in named, "an INSERT value"))

    def update(node, info):
        for eq in node.expressions:
            if not isinstance(eq, exp.EQ) or not isinstance(eq.this, exp.Column):
                out.append((None, eq, False, "a SET item that is not column = value"))
                continue
            column = rc.column(eq.this) or (info.columns.get(eq.this.name.lower()) if info is not None else None)
            out.append((column, eq.expression, False, "a SET value of %s" % eq.this.name))

    if isinstance(root, exp.Insert):
        insert(root, _table_info(root.this, rc))
    elif isinstance(root, exp.Update):
        update(root, _table_info(root.this, rc))
    elif isinstance(root, exp.Merge):
        info = _table_info(root.this, rc)
        whens = root.args.get("whens")
        for when in (whens.expressions if whens is not None else ()):
            then = when.args.get("then")
            if isinstance(then, exp.Update):
                update(then, info)
            elif isinstance(then, exp.Insert):
                insert(then, info)
            elif not (isinstance(then, exp.Var) and (then.name or "").upper() == "DELETE"):
                out.append((None, when, False, "a MERGE action that is not UPDATE, INSERT or DELETE"))
    for node in root.find_all(exp.Anonymous, exp.Declare, exp.Set):
        if node.meta_get("tsql_v01_pending") is not None or isinstance(node, (exp.Declare, exp.Set)):
            out.append((None, node, False, "a variable assignment that V01 did not decide"))
    for select in root.find_all(exp.Select):
        if any(isinstance(e, exp.EQ) and isinstance(e.this, exp.Parameter) for e in select.expressions):
            out.append((None, select, False, "SELECT @v = .. that V01 did not decide"))
    return out


def assign_coverage(root, rc):
    """The coverage check of a write, called by the pipeline after ``assign_conversion`` (and
    independent of it: ``assignment_slots`` does not read ``write_values``); ``final_write_check`` checks the final
    tree again."""
    if rc.write and isinstance(root, (exp.Insert, exp.Update, exp.Merge)):
        _covered(root, rc)


def _covered(root, rc):
    """Each assignment target of ``assignment_slots`` carries the decision of the conversion point for its own
    column, and a value under a merge (UNION, DISTINCT, TOP ..) is not converted there (the C1 boundary converts the
    columns of the completed query); otherwise the write is refused (R25: fail closed, as the V01 pending marker).
    The checked write nodes get ``tsql_assign_checked``: the final check refuses a write node without it (a rule
    that builds a write node copies it, ``tsql_dml.keeps_check``). Each checked value gets the slot mark
    ``tsql_slot`` (the identity of its column, ``_slot_key``: through a CTE the base column that the scoped resolver
    bound and M07 writes): a copy keeps it, a node that a rule puts in its place takes it over (``walk``,
    ``wrap_in_place``, ``keep_slot``), and ``final_slots`` finds it on every assignment target of the final tree."""
    for column, node, merged, what in assignment_slots(root, rc):
        if column is None:
            rc.refuse("R25", node=node, detail=COVERAGE % what)
        how = node.meta_get("tsql_assign")
        if how is None or node.meta_get("tsql_assign_column") is not column:
            rc.refuse("R25", node=node, detail=COVERAGE % ("%s for column %s" % (what, column.name)))
        if merged and how in ("cast", "later"):
            rc.refuse("R25", node=node, detail=COVERAGE % ("%s for column %s is converted before the query merges or "
                                                           "orders its rows" % (what, column.name)))
        node.meta["tsql_slot"] = frozenset({_slot_key(column)})
    for node in [root] + [w.args.get("then") for w in (root.args.get("whens").expressions
                                                         if isinstance(root, exp.Merge) and root.args.get("whens")
                                                         else ())]:
        if isinstance(node, (exp.Insert, exp.Update, exp.Merge)):
            node.meta["tsql_assign_checked"] = True


NUMBER_KINDS = ("int", "decimal", "money", "float", "bit")


def _type_clash(value_kind, column_type):
    """True when SQL Server rejects every value of the kind ``value_kind`` for the column type (Msg 206 / 257 at
    compile time; measured on SQL Server 2022 by the write matrix): a number or bit into date, datetime2 or
    uniqueidentifier, a date or time into a number or bit, a time into date, a uniqueidentifier into a number, bit or
    date type. A text is converted at run time (Msg 241 / 245 / 8169 for a bad text)."""
    column_kind = kind(column_type)
    if column_kind == "uuid":
        return value_kind in NUMBER_KINDS + ("date", "time")
    if value_kind == "uuid":
        return column_kind in NUMBER_KINDS + ("date", "time")
    if column_kind == "date":
        if value_kind in NUMBER_KINDS:
            return column_type.this not in (T.DATETIME, T.SMALLDATETIME)
        return value_kind == "time" and column_type.this == T.DATE
    return value_kind in ("date", "time") and column_kind in NUMBER_KINDS


def _paren_text(value):
    """The text of a string literal, also in parentheses (``(('7'))``), or None."""
    while isinstance(value, exp.Paren):
        value = value.this
    return literal_text(value)


def _typed_cast_needed(value, dtype, in_set=False, vtypes=None, rc=None):
    """True when SQL Server converts ``value`` for a column of the non-text type ``dtype`` in a way that the target
    does not by itself, so the conversion point writes ``CAST(value AS <column type>)`` and the conversion owner
    lowers it. The conversion table decides (``assign_needs_cast``: the "assign" entry of
    the pair is not ``RECIPE_NATIVE`` or ``RECIPE_LATER``; the seed holds the pairs of the base, a bit or a text into
    a number, a number into a smaller int type, a date into another date type .., and the pairs that had no
    conversion: a float into decimal or money, a source wider than money or smallmoney); this function holds no
    type pair. A text literal that a later rule converts is left to it (``later_literal``: M02, X15, L01)."""
    vtype = _value_type(value, vtypes)
    if vtype is None or made(value) or later_literal(value, dtype, in_set):
        return False
    return assign_needs_cast(value, vtype, dtype, rc)


def _clock(value):
    """True for a clock function (its fraction is the server's own: the targets keep theirs)."""
    bare = _bare(value)
    return isinstance(bare, exp.CurrentTimestamp) or (
        isinstance(bare, exp.Anonymous) and (bare.name or "").upper() in CLOCK_TYPES and not bare.expressions)


UUID_TEXT = re.compile(r"(?i)^(\{)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?(1)\})$")


def _into_uuid(group, rc, vtypes=None):
    """A text written into a uniqueidentifier column: SQL Server checks it (Msg 8169) and stores the value. Oracle
    keeps it in VARCHAR2(36) as it is: a literal must be a uniqueidentifier text (R25 otherwise) and is written in
    upper case (the SQL Server text); another text gets R25. PostgreSQL: another text gets ``CAST(v AS
    uniqueidentifier)`` (no assignment cast from varchar), which the conversion owner lowers; a literal is checked
    here as on Oracle (R25 outside UUID_TEXT; the blanks after it go, as SQL Server reads 36 characters). A blank before
    the text is not taken on either target (not measured). The literal that PostgreSQL then reads and a text into an
    Oracle RAW column get the decision "kept" here. True when a value changed."""
    target = (group.column.target_type or "").upper()
    changed = False
    for value in group.values:
        if _into_text_skip(value) or _kind_from(value, _value_type(value, vtypes)) != "text" or made(value):
            continue
        text = _paren_text(value)
        raw = rc.oracle and target.startswith("RAW")
        if text is not None and not raw and uuid_text_value(text) is None:
            rc.refuse("R25", node=value, detail="a text into the uniqueidentifier column %s: SQL Server checks it "
                      "(Msg 8169: '%s' is not a uniqueidentifier text)" % (group.column.name, text[:40]))
            continue
        if rc.oracle and not raw:
            if text is None:
                rc.refuse("R25", node=value, detail="a text into the uniqueidentifier column %s: SQL Server checks "
                          "it (Msg 8169), Oracle VARCHAR2(36) stores any text (write a uniqueidentifier literal)"
                          % group.column.name)
                continue
            _decide(value.replace(set_type(lit(uuid_text_value(text).upper()), "uniqueidentifier")), "cast",
                    group.column)
            changed = True
        elif rc.postgres and (text is None or group.several):
            dtype = build_type("uniqueidentifier")

            def build(v):
                cast = set_type(exp.Cast(this=v, to=dtype.copy()), dtype.copy())
                cast.meta["tsql_cast_src"] = "assign"
                return cast
            _decide(wrap_in_place(value, build), "cast", group.column)
            _decide(value, "cast", group.column)
            changed = True
        elif rc.postgres and text != uuid_text_value(text):
            _decide(value.replace(set_type(lit(uuid_text_value(text)), "uniqueidentifier")), "cast", group.column)
            changed = True
        else:
            _decide(value, "kept", group.column)
    return changed


def _into_typed(group, dtype, vtypes=None, rc=None):
    """``CAST(value AS <column type>)`` for each value that ``_typed_cast_needed`` names (the CAST rules X05, X07,
    X17 and D21 of P2 and P3 translate it); literal VALUES rows stay with M02, X06 and X15. A text literal of an
    INSERT .. query (one branch too) gets the CAST: M02 converts only the literals of VALUES and SET. Several rows or
    branches first get their union type where SQL Server converts the value. True when one changed. Every CAST that this
    writes is lowered by the conversion owner (``lower_cast``), marked ``tsql_cast_src`` "assign" (the column) or "edge"
    (the union type); the bit of a value into a number column is ``source_form``'s there (no CAST AS int here), and the
    range of an int column is X05's in every mode (no ``tsql_int_guard`` mark). ``rc``: the table entries of the target
    alone (without it, a value
    gets the CAST when either target needs it)."""
    values = [v for v in group.values if not _into_text_skip(v)]
    if group.several and group.from_values and kind(dtype) != "date" and all(_plain_literal(v) for v in values) \
            and not (kind(dtype) == "int" and any(_out_of_range(v, dtype) for v in values)) \
            and (kind(dtype) in ("int", "bit") or not any(_typed_cast_needed(v, dtype, False, vtypes, rc)
                                                          for v in values)):
        return False
    changed = False
    in_set = (group.several and not group.from_values) or (group.from_query and kind(dtype) != "bit")
    union = None
    if group.several and kind(dtype) in UNION_CAST_KINDS and len(values) > 1:
        union = _group_union(group, values, vtypes)
    for value in values:
        to_union = _union_cast_needed(value, _value_type(value, vtypes), union)
        if to_union:
            probe = set_type(exp.Cast(this=exp.Null(), to=union.copy()), union.copy())
            column_cast = _typed_cast_needed(probe, dtype, in_set, rc=rc)
        else:
            column_cast = _typed_cast_needed(value, dtype, in_set, vtypes, rc)
        if not column_cast and not to_union:
            continue

        def build(v, to_union=to_union, column_cast=column_cast):
            v = typed_value(v, vtypes)
            if to_union:
                v.meta.pop("tsql_write_column", None)
                v = set_type(exp.Cast(this=v, to=union.copy()), union.copy())
                v.meta["tsql_cast_src"] = "edge"
            if not column_cast:
                return v
            cast = set_type(exp.Cast(this=v, to=dtype.copy()), dtype.copy())
            cast.meta["tsql_cast_src"] = "assign"
            return cast
        how = "cast" if column_cast else "union"
        _decide(wrap_in_place(value, build), how, group.column)
        _decide(value, how, group.column)
        changed = True
    return changed


UNION_CAST_KINDS = ("int", "decimal", "money", "float", "date", "time")
NUMBER_UNION_KINDS = ("int", "decimal", "money", "float")


def _out_of_range(value, dtype):
    """True for a number literal outside the range of the int type ``dtype`` (SQL Server raises Msg 8115 / 220)."""
    number = number_value(value)
    low, high = INT_RANGES.get(dtype.this, (None, None))
    return number is not None and low is not None and not low <= int(number) <= high


def _plain_literal(value):
    """A literal of the T-SQL text (not a variable value that V01 typed, not a money literal): M02 types a VALUES
    column of them by their digits. A money literal ($12.5, B08 marks it ``tsql_money``) is money, so its rows
    go through the conversion point: VALUES (9, $12.5), (10, $12.5) into a text column is '12.50'."""
    bare = _bare(value)
    return isinstance(bare, (exp.Literal, exp.National)) and not bare.meta_get("tsql_type") \
        and not bare.meta_get("tsql_money")


def _bare(node):
    """``node`` without its parentheses and its minus signs: the kind and the type of -x are those of x (a kind or
    type lookup, a literal test, a sequence or clock value)."""
    while isinstance(node, (exp.Paren, exp.Neg)):
        node = node.this
    return node


def _bit_value_for_column(value, rc):
    """X15: a value written to a bit column (Oracle NUMBER(1): n <> 0 is 1; PostgreSQL boolean), or None. A text
    literal that SQL Server cannot convert to bit is R25, as in VALUES. A bit value that a rule
    made is a NUMBER(1) on Oracle; on PostgreSQL its integer form (``~b`` is ``1 - b``, ``b & c``, a bit variable)
    takes ``CAST(v AS BOOLEAN)``."""
    if made(value) and kind(sql_type(value)) == "bit":
        return _pg_boolean_write(value, rc)
    number = number_value(value)
    if number is not None:
        if rc.oracle and number in (0, 1):
            return None
        return bit_literal(number != 0, rc)
    text = literal_text(value)
    if text is not None:
        flag = bit_text_flag(text)
        if flag is None:
            rc.refuse("R25", node=value, detail="SQL Server cannot convert '%s' to bit (Msg 245)" % text[:40])
            return None
        return bit_literal(flag, rc)
    if isinstance(value, (exp.Case, exp.If)):
        changed = False
        branches = [i.args.get("true") for i in value.args.get("ifs") or ()] if isinstance(value, exp.Case) else \
            [value.args.get("true")]
        branches.append(value.args.get("default") if isinstance(value, exp.Case) else value.args.get("false"))
        for branch in branches:
            if branch is None or isinstance(branch, exp.Null):
                continue
            new = _bit_value_for_column(branch, rc)
            if new is not None:
                branch.replace(new)
                changed = True
        if changed:
            set_type(value, "bit")
        return value if changed else None
    k = kind_of(value)
    if k == "bit":
        return _pg_boolean_write(value, rc)
    if k not in NUMERIC_KINDS:
        return None
    nonzero = compare(exp.NEQ, paren(value.copy()), num(0))
    if rc.oracle:
        return own(case([(is_null(value.copy()), exp.Null()), (nonzero, num(1))], num(0)), "X15", "bit", strict=True)
    return own(exp.Paren(this=nonzero), "X15", "bit", strict=True)


def _pg_boolean_write(value, rc):
    """The bit value ``value`` written to a PostgreSQL boolean column: ``CAST(v AS BOOLEAN)`` for its integer form,
    else None (``_bit_value_for_column``)."""
    if rc.postgres and _pg_integer_form(value):
        return own(tsql_edges._pg_boolean_of(value.copy()), "X15", "bit", strict=True)
    return None


def x15_into_bit(node, rc):
    """X15: a value written to a bit / boolean column (INSERT VALUES and SELECT, UPDATE SET, MERGE): Oracle
    NUMBER(1) stores 1 for n <> 0 (VALUES (2) would store 2), PostgreSQL booleans TRUE / FALSE, an expression
    ``(e <> 0)``. It decides each value of a bit column (``settle_write``)."""
    if not _write_root(node, rc):
        return None
    for info, value in assignments(node, rc):
        dtype = build_type(info.tsql) if info.tsql else None
        if dtype is None or dtype.this != T.BIT or _skip_value(value):
            continue
        settle_write(value, "X15", rc)
        new = _bit_value_for_column(value, rc)
        if new is not None and new is not value:
            value.replace(keep_slot(value, new))
        if new is not None:
            rc.applied("X15")
    return None


def _bit_compare_literal(other, rc):
    """X15 in a comparison with a bit column: the literal as a bit constant, or None to leave it."""
    number = number_value(other)
    if number is not None:
        if rc.oracle or number not in (0, 1):
            return None
        return bit_literal(number == 1, rc)
    text = literal_text(other)
    if text is not None:
        flag = bit_text_flag(text)
        return bit_literal(flag, rc) if flag is not None else None
    return None


def _pg_int_bit(col):
    wrap_in_place(col, lambda c: own(exp.Cast(this=c, to=exp.DataType.build("INTEGER", dialect="postgres")), "X16",
                                     "int", strict=True))


def _bit_number(node):
    return not isinstance(node, exp.Null) and (number_value(node) is not None or kind_of(node) in NUMERIC_KINDS)


def _bit_flag_literal(node):
    number = number_value(node)
    return number in (0, 1) if number is not None and is_literal(node) else False


def _pg_number(node, rc):
    """True for a number on PostgreSQL that is no boolean bit (a bit variable value is an integer there)."""
    return _bit_number(node) and not bit_boolean(node, rc)


def _pg_boolean_bit(node, rc):
    return bit_value(node) and bit_boolean(node, rc)


def _query_values(query):
    """The output values of the one column of the subquery ``query``: the item of a SELECT, the item of each branch
    of a set operation; None for another shape (a ``*``, more columns)."""
    while isinstance(query, (exp.Subquery, exp.Paren)):
        query = query.this
    if isinstance(query, exp.Select):
        item = tsql_edges._output(query)
        return [item] if item is not None else None
    if isinstance(query, exp.SetOperation):
        rows = set_operation_types(query, inner=False).rows
        if rows and all(len(row) == 1 for row in rows):
            return [row[0] for row in rows]
    return None


def _pg_bit_query_compare(subject, query, rc):
    """IN (subquery), ANY and ALL on PostgreSQL: a
    boolean bit subject compared with a subquery of numbers, or a number subject compared with a subquery of boolean
    bits, compares the boolean as an integer (SQL Server converts the bit to the number type)."""
    values = _query_values(query)
    if subject is None or not values:
        return False
    if _pg_boolean_bit(subject, rc) and any(_pg_number(v, rc) for v in values):
        _pg_int_bit(subject)
        rc.applied("X16")
        return True
    if _pg_number(subject, rc) and any(_pg_boolean_bit(v, rc) for v in values):
        for value in values:
            if _pg_boolean_bit(value, rc):
                _pg_int_bit(value)
        rc.applied("X16")
        return True
    return False


def _pg_bit_integer_compare(node, rc):
    """X15/X16 on PostgreSQL: a boolean bit compared
    with a number in a form that has no boolean literal of SQL Server's value: an order compare (> >= < <=), BETWEEN,
    IN with a number other than 0 and 1 or a number expression, NULLIF and a simple CASE with such a value. SQL Server
    converts the bit to the number type; the target compares CAST(bit AS INTEGER) (the boolean raised "operator does
    not exist: boolean > integer"). NULLIF and a simple CASE with only 0 and 1 get the boolean literals (the value
    keeps the bit type). True when the node is decided here.

    A comparison with ANY or ALL and IN (subquery) read the
    output values of the subquery (``_pg_bit_query_compare``); BETWEEN compares every boolean bit of its three values
    as an integer when one of them is a number (a bound that the edge pass made TRUE is one); NULLIF and a simple CASE
    whose number comes first compare the boolean bit of the second place as an integer."""
    if isinstance(node, (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ, exp.NEQ)):
        for subject, side in ((node.this, node.expression), (node.expression, node.this)):
            query = tsql_edges._quantified(side)
            if query is not None:
                return _pg_bit_query_compare(subject, query, rc)
        if isinstance(node, (exp.EQ, exp.NEQ)):
            return False
        for col, other in ((node.this, node.expression), (node.expression, node.this)):
            if bit_boolean(col, rc) and not is_literal(col) and _bit_number(other) and not bit_boolean(other, rc):
                _pg_int_bit(col)
                rc.applied("X16")
                return True
        return False
    if isinstance(node, exp.Between):
        values = [v for v in (node.this, node.args.get("low"), node.args.get("high")) if v is not None]
        booleans = [v for v in values if _pg_boolean_bit(v, rc)]
        if not booleans or not any(_pg_number(v, rc) for v in values):
            return False
        for value in booleans:
            _pg_int_bit(value)
        rc.applied("X16")
        return True
    if isinstance(node, exp.In):
        query = node.args.get("query")
        if query is not None:
            return _pg_bit_query_compare(node.this, query, rc)
        if not bit_boolean(node.this, rc):
            return False
        if any(_bit_number(item) and not _bit_flag_literal(item) for item in node.expressions):
            _pg_int_bit(node.this)
            rc.applied("X16")
            return True
        return False
    if isinstance(node, exp.Nullif):
        other = node.expression
        if other is None:
            return False
        if not bit_boolean(node.this, rc):
            if not _pg_number(node.this, rc) or not _pg_boolean_bit(other, rc):
                return False
            _pg_int_bit(other)
            rc.applied("X16")
            return True
        if not _bit_number(other) or bit_boolean(other, rc):
            return False
        if _bit_flag_literal(other):
            other.replace(bit_literal(number_value(other) == 1, rc))
            rc.applied("X15")
        else:
            _pg_int_bit(node.this)
            rc.applied("X16")
        return True
    if isinstance(node, exp.Case) and node.this is not None:
        whens = [branch.this for branch in node.args.get("ifs") or ()]
        if not bit_boolean(node.this, rc):
            booleans = [w for w in whens if _pg_boolean_bit(w, rc)]
            if not booleans or not _pg_number(node.this, rc):
                return False
            for w in booleans:
                _pg_int_bit(w)
            rc.applied("X16")
            return True
        if not any(_bit_number(w) for w in whens):
            return False
        if all(_bit_flag_literal(w) or isinstance(w, exp.Null) for w in whens):
            for w in whens:
                if not isinstance(w, exp.Null):
                    w.replace(bit_literal(number_value(w) == 1, rc))
            rc.applied("X15")
        else:
            _pg_int_bit(node.this)
            rc.applied("X16")
        return True
    return False


def x15_compare_bit(node, rc):
    """X15: a bit / boolean column against a literal: ``= 1`` / ``= 0`` / ``<> 0`` / ``IN (0, 1)`` are TRUE / FALSE
    on PostgreSQL; ``'TRUE'`` / ``'false'`` are 1 / 0 on Oracle. A number other than 0 and 1, or a numeric expression,
    compares the PostgreSQL boolean as an integer (X16), as SQL Server converts bit to int. A bit variable is an
    integer on PostgreSQL (``bit_boolean``): its literals stay numbers there. The other compare forms of a PostgreSQL
    boolean bit against a number (``_pg_bit_integer_compare``) compare it as an integer. IS [NOT] DISTINCT FROM is an
    ``=`` here."""
    if made(node) or is_assignment(node):
        return None
    if rc.postgres and _pg_bit_integer_compare(node, rc):
        return None
    if not isinstance(node, (exp.EQ, exp.NEQ, exp.NullSafeEQ, exp.NullSafeNEQ, exp.In)):
        return None
    if isinstance(node, exp.In):
        if not bit_boolean(node.this, rc) or node.args.get("query") is not None:
            return None
        changed = False
        for item in list(node.expressions):
            new = _bit_compare_literal(item, rc)
            if new is not None:
                item.replace(new)
                changed = True
        if changed:
            rc.applied("X15")
        return None
    for col, other in ((node.this, node.expression), (node.expression, node.this)):
        if not bit_boolean(col, rc) or isinstance(other, exp.Null) or is_literal(col):
            continue
        if bit_value(other) and not is_literal(other):  # a bit variable (V01) is a typed literal 0 / 1
            continue
        new = _bit_compare_literal(other, rc)
        if new is not None:
            other.replace(new)
            rc.applied("X15")
            return None
        if rc.postgres and kind_of(other) in NUMERIC_KINDS:
            wrap_in_place(col, lambda c: own(exp.Cast(this=c, to=exp.DataType.build("INTEGER", dialect="postgres")),
                                             "X16", "int", strict=True))
            rc.applied("X16")
            return None
    return None


def x24_newid(node, rc):
    """X24 (Oracle): NEWID(). A RAW(16) column gets ``SYS_GUID()``; elsewhere the VARCHAR2(36) text form
    ``UPPER(REGEXP_REPLACE(RAWTOHEX(SYS_GUID()), ..))``; ``ORDER BY NEWID()`` is ``ORDER BY DBMS_RANDOM.VALUE``.
    PostgreSQL ``GEN_RANDOM_UUID()`` is SQLGlot's output. Upper case,
    the SQL Server text that ``_uuid_literal`` and the assignment path write and compare (a lower-case NEWID row
    missed every literal compare, UPDATE and JOIN on Oracle)."""
    if made(node):
        return None
    if isinstance(node.parent, exp.Ordered):
        return own(exp.Var(this="DBMS_RANDOM.VALUE"), "X24", "float")
    root = node.find_ancestor(exp.Insert, exp.Update, exp.Merge) or rc.root
    for info, value in assignments(root, rc) if isinstance(root, (exp.Insert, exp.Update, exp.Merge)) else ():
        if value is node and "RAW" in (info.target_type or "").upper():
            return own(fn("SYS_GUID"), "X24", "uniqueidentifier")
    text = fn("REGEXP_REPLACE", fn("RAWTOHEX", fn("SYS_GUID")), lit("^(.{8})(.{4})(.{4})(.{4})(.{12})$"),
              lit("\\1-\\2-\\3-\\4-\\5"))
    return own(fn("UPPER", text), "X24", "uniqueidentifier")


# -- X11, X14, X16: mixed operand types ---------------------------------------------------------------------------

def _add_operands(node):
    out = []
    while isinstance(node, exp.Add) and not made(node):
        out.append(node.expression)
        node = node.this
    out.append(node)
    out.reverse()
    return out


def x11_string_plus(node, rc):
    """X11: ``a + b`` with a string operand (SQLGlot keeps ``+``: ORA-01722, "operator does not exist"). string +
    string concatenates with NULL propagation (Oracle: ``CASE WHEN <nullable leaf> IS NULL .. THEN NULL ELSE a || b
    END``; PostgreSQL ``a || b``); string + number converts the string to the number type (``TO_NUMBER(s) + n``,
    ``CAST(s AS INTEGER | NUMERIC) + n``). A chain ``a + b + c`` is evaluated left to right as in SQL Server."""
    if made(node) or (isinstance(node.parent, exp.Add) and node.arg_key == "this" and not made(node.parent)):
        return None
    operands = _add_operands(node)
    kinds = [kind_of(o) for o in operands]
    if "text" in kinds and "bit" in kinds and all(k in ("text", "null", "bit") + NUMERIC_KINDS for k in kinds):
        # SQL Server: "The data types bit and varchar are incompatible in the add operator" (Msg 402); the targets
        # would add the text as a number (Oracle: '' is NULL)
        rc.refuse("R25", node=node, detail="a bit value and a text in one + raise Msg 402 on SQL Server; CAST the bit "
                                           "value to int or to varchar")
    if "text" not in kinds or any(k not in ("text", "null") + NUMERIC_KINDS for k in kinds):
        return None
    run, acc, acc_kind, acc_type = [], None, None, None
    for operand, k in zip(operands, kinds):
        if acc is None and k in ("text", "null"):
            run.append(operand)
            continue
        if acc is None:
            if run and all(blank_text(r) for r in run):
                acc = exp.Add(this=blank_number(run[0], k, sql_type(operand), rc, "X11"), expression=paren(operand))
            elif run and any(kind_of(r) == "text" for r in run):
                text = concat(run, rc) if len(run) > 1 else run[0]
                acc = exp.Add(this=paren(_text_number(text, k, sql_type(operand), rc)), expression=paren(operand))
            elif run:
                acc = exp.Add(this=dpipe(run) if len(run) > 1 else run[0], expression=paren(operand))
            else:
                acc = operand
            acc_kind, acc_type = k, sql_type(operand)
            set_type(acc, acc_type) if acc_type is not None and acc is not operand else None
            run = []
            continue
        if k == "text":
            right = _text_number(operand, acc_kind, acc_type, rc)
        else:
            right = paren(operand)
            if k in NUMERIC_KINDS:
                acc_kind = "float" if "float" in (acc_kind, k) else ("decimal" if "decimal" in (acc_kind, k) else
                                                                     acc_kind)
        acc = exp.Add(this=acc, expression=right)
        if acc_type is not None:
            set_type(acc, acc_type)
    if acc is None:
        return concat(run, rc)
    return own(acc, "X11", acc_type.sql(dialect="tsql") if acc_type is not None else None, strict=True)


ARITHMETIC = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)


def _blank_operand(node):
    """True for a blank text or a + run of blank texts (``'' + ''``): blank_number gives the SQL Server 0 for it."""
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Add) and not made(node):
        return all(_blank_operand(o) for o in _add_operands(node))
    return blank_text(node)


def x14_text_operand(root, rc):
    """X14 (whole statement, before the node walk): a text operand of + - * / % whose other operand is a number is
    converted to the type of that number, as SQL Server does (type precedence; measured on SQL Server 2022: '5' / 2
    is 2, 10 / '3' is 3, '5.55' * 1.5 is 8.40 (numeric(2,1)), '5.12345' * CAST(2 AS money) is 10.247, '1e2' * 2E0 is
    200; '5.5' / 2 and '5.5' + 2 raise Msg 245, '55.5' * 1.5 Msg 8115). The targets read the text as a NUMBER of its
    own. The text is wrapped
    in the T-SQL ``CAST(text AS <type of the number>)``, which the CAST rules of the node walk translate (X07, X05,
    X00); the operator then has two numbers (X01 truncates the int division). % of a text and a number that is not
    an integer raises Msg 402 on SQL Server: R25. A blank text or a + run of blank texts stays with blank_number
    (X11, X14: 0, or R25 for a decimal; Oracle reads '' || '' as NULL); a + run of blank texts in parentheses gets it
    here (the node walk would join the run first), and a bit or NULL operand stays with X11 and X14.

    The edge pass (``tsql_edges``) records each text operand of a number operand as a parent
    obligation of X14; this rule discharges it when it takes the operand (the CAST, or the blank text that it leaves
    to ``blank_number``), and ``tsql_edges.ledger_check`` refuses an obligation that no rule discharged. The CAST is
    the child recipe of the edge context "arithmetic" (``tsql_edges.implicit_cast``), which the conversion owner
    looks up in that context on the edge table."""
    changed = False
    for node in list(root.find_all(*ARITHMETIC)):
        if made(node):
            continue
        sides = (node.this, node.expression)
        types = [sql_type(side) for side in sides]
        kinds = [_kind_from(side, dtype) for side, dtype in zip(sides, types)]
        for text_index, number_index in ((0, 1), (1, 0)):
            text_side, number_side = sides[text_index], sides[number_index]
            if kinds[text_index] != "text" or made(text_side):
                continue
            if kinds[number_index] in NUMERIC_KINDS and types[number_index] is not None:
                tsql_edges.discharge(node, "X14", rc)
            if _blank_operand(text_side):
                if isinstance(text_side, exp.Paren) and not blank_text(text_side) \
                        and kinds[number_index] in NUMERIC_KINDS:
                    # qty * (@a + @b) with two blank texts is qty * 0 on SQL Server;
                    # the node walk would make the run '' || '' first (NULL on Oracle, an error on PostgreSQL)
                    text_side.replace(blank_number(text_side, kinds[number_index], types[number_index], rc, "X14"))
                    changed = True
                    break
                continue
            dtype = types[number_index]
            if kinds[number_index] not in NUMERIC_KINDS or dtype is None:
                continue
            if isinstance(node, exp.Mod) and kinds[number_index] != "int":
                rc.refuse("R25", node=node, detail="%% of a text and a %s value raises Msg 402 on SQL Server (the data "
                                                   "types are incompatible in the modulo operator)" % kind(dtype))
            wrap_in_place(text_side, lambda t: tsql_edges.implicit_cast(t, dtype, "arithmetic"))
            changed = True
            break
    if changed:
        rc.applied("X14")
    return None


def x14_text_number(node, rc):
    """X14: a blank text operand of * - / % next to a number (``7E0 * ''``): SQL Server converts the blank text to 0
    for an int, float or money operand and raises Msg 8114 for a decimal operand (``blank_number``: R25); a bit
    operand next to a blank text raises Msg 402 (R25). Oracle reads '' as NULL, PostgreSQL raises.

    The conversion of a varchar against a number (a comparison, IN, BETWEEN, a CASE, IIF or
    COALESCE result) is an edge of the edge pass (``tsql_edges``): its child recipe ``CAST(text AS <number type>)``
    goes through the conversion owner (``lower_cast``: the grammar, the range and the rounding of SQL Server; a
    literal folds to the value of the result type, R25 where SQL Server raises), so this rule no longer folds a
    literal to its own value or converts those edges itself."""
    if made(node) or is_assignment(node) or not isinstance(node, (exp.Mul, exp.Sub, exp.Div, exp.Mod)):
        return None
    for blank, number in ((node.this, node.expression), (node.expression, node.this)):
        bare = blank
        while isinstance(bare, exp.Paren):
            bare = bare.this
        if blank_text(bare) and kind_of(number) in ("bit",):
            rc.refuse("R25", node=node, detail="a bit value and a text in one operator raise Msg 402 on SQL "
                                               "Server; CAST the bit value to int")
        if blank_text(bare) and kind_of(number) in NUMERIC_KINDS:
            blank.replace(blank_number(bare, kind_of(number), sql_type(number), rc, "X14"))
            rc.applied("X14")
            return None
    return None


def _owner_number(value, target, rc):
    """X14: the text ``value`` converted to the number type ``target`` of the
    other side, as SQL Server converts it (type precedence), by the conversion owner: the T-SQL ``CAST(value AS
    <target>)``, lowered now by ``lower_cast`` (the SQL Server text grammar, the range and the rounding of its recipe:
    Msg 8114, 8115, 244, 245 raise; a literal folds or is refused). Before, ``to_number`` wrote a bare CAST AS NUMERIC
    / INTEGER or TO_NUMBER with no grammar and no range, and Oracle compared with its implicit conversion. The cast
    is the child recipe of the edge context "arithmetic" (``tsql_edges.implicit_cast``; a text operand of a + run is
    an arithmetic operand), so the edge table decides it, not the syntax class "branch"."""
    cast = tsql_edges.implicit_cast(value, target, "arithmetic")
    new = lower_cast(cast, rc)
    return new if new is not None else cast


# -- X12, X13: the type of the first argument -----------------------------------------------------------------------

# the longest SQL Server text of an integer type (sign included)
INT_TEXT_SIZE = {T.INT: 11, T.BIGINT: 20, T.SMALLINT: 6, T.TINYINT: 3, T.UTINYINT: 3, T.BIT: 1, T.BOOLEAN: 1}
def fit_text(text, value_kind, value_type, to, rc):
    """The SQL Server text ``text`` of a value of kind ``value_kind`` in the text type ``to`` (length n): the text
    plan of the target finalizer (``_final_text``, ``tsql_facts.text_final``: as it is when it fits, else cut, '*'
    or the error of the facts; char(n) / nchar(n) pad to n)."""
    return _final_text(text, value_kind, value_type, to, rc)


def text_cut(value, length, rc):
    """The first ``length`` characters (Oracle SUBSTR: CAST to a shorter NVARCHAR2 raises ORA-01401)."""
    if rc.oracle:
        return fn("SUBSTR", value, num(1), num(length))
    return exp.Cast(this=value, to=exp.DataType.build("VARCHAR(%d)" % length, dialect="postgres"))


def exact_float_column(node, rc):
    """True for a column that the catalogue types as float but the target holds as exact decimals: Oracle NUMBER or
    FLOAT, PostgreSQL numeric without a precision (tsql_schema; the V01 rule of the core reads them the same way)."""
    info = rc.column(node) if isinstance(node, exp.Column) else None
    if info is None:
        return False
    target = (info.target_type or "").strip().upper()
    return (target == "FLOAT" or bool(re.match(r"(NUMBER|NUMERIC|DECIMAL)\b", target))) \
        and (info.tsql or "").strip().lower().startswith(("float", "real"))


def exact_float(value, rc):
    """True when every float part of ``value`` is an ``exact_float_column``, so the
    binary-float rounding of SQL Server (``float_to_decimal``) does not apply: the value is an exact decimal on the
    target, as in the base translation."""
    origins = []
    for node in value.walk():
        if kind(sql_type(node)) == "float" and not any(kind(sql_type(c)) == "float" for c in node.iter_expressions()):
            origins.append(node)
    return bool(origins) and all(exact_float_column(n, rc) for n in origins)


def float_to_decimal(value, p, scale, rc):
    """CAST(float AS decimal(p,s)): SQL Server rounds the binary value half away from zero at s (the Oracle and
    PostgreSQL CAST, and Oracle ROUND(BINARY_DOUBLE, s), round a 15-17 digit decimal text instead: 1.005 gives 1.01,
    4.45 * 0.3 gives 1.34; SQL Server 1.00 and 1.33): ``CAST(<exact round> AS NUMBER(p, s) | NUMERIC(p, s))``."""
    if rc.oracle:
        return cast_to(exact_round_oracle(value, scale), "decimal(%d,%d)" % (p, scale), rc)
    return exp.Cast(this=exact_round(value, num(scale)),
                    to=exp.DataType.build("NUMERIC(%d, %d)" % (p, scale), dialect="postgres"))


ORACLE_TINY_FLOAT = "1E-100"
POSTGRES_TINY_FLOAT = "1E-280"


def exact_round_oracle(value, scale, trunc=False):
    """Oracle: ROUND of the exact binary value of a BINARY_DOUBLE, half away from zero: the 53-bit mantissa
    ``m = |x| * 2^k`` is an exact integer (k = 53 - FLOOR(LOG(2, |x|))), and NUMBER divides it by 2^k with 38
    digits: ``SIGN(x) * ROUND(m / 2^k, s)``; 0 rounds as it is, and so does |x| below ``ORACLE_TINY_FLOAT``. |x| >=
    2^52 is an integer: ``exact_integer_oracle``. ``scale`` is an
    int or an expression (ROUND(x, @n)); ``trunc`` truncates with TRUNC in each branch (ROUND(x, n, 1)). Oracle
    ROUND and TRUNC of a BINARY_DOUBLE read its 17-digit decimal instead."""
    def v():
        return value.copy()

    def s():
        return num(scale) if isinstance(scale, int) else scale.copy()

    def k():
        return exp.Sub(this=num(53), expression=fn("FLOOR", fn("LOG", num(2), fn("ABS", v()))))
    mantissa = exp.Cast(this=exp.Mul(this=fn("ABS", v()), expression=fn("POWER", exp.Var(this="2D"), k())),
                        to=exp.DataType.build("NUMBER", dialect="oracle"))
    power = fn("POWER", num(2), exp.Cast(this=k(), to=exp.DataType.build("NUMBER", dialect="oracle")))
    exact = fn("TRUNC" if trunc else "ROUND", exp.Div(this=mantissa, expression=power), s())
    plain = fn("TRUNC" if trunc else "ROUND", exp.Cast(this=v(), to=exp.DataType.build("NUMBER", dialect="oracle")),
               s())
    sign = exp.Cast(this=fn("SIGN", v()), to=exp.DataType.build("NUMBER", dialect="oracle"))
    return case([(is_null(v()), exp.Null()),
                 (exp.or_(compare(exp.EQ, v(), num(0)), compare(exp.LT, fn("ABS", v()), num(ORACLE_TINY_FLOAT))),
                  plain),
                 (compare(exp.GTE, fn("ABS", v()), num(4503599627370496)),
                  fn("TRUNC" if trunc else "ROUND", exact_integer_oracle(v()), s()))],
                exp.Mul(this=sign, expression=exact))


def exact_integer_oracle(value):
    """Oracle: the exact NUMBER of a BINARY_DOUBLE ``value`` that is an integer: CAST(x AS NUMBER) keeps 17 significant
digits (160978210179491616 gave 160978210179491620, SQL
    Server converts the binary value). ``j = FLOOR(LOG(2, |x|)) - 53`` makes ``x / 2^j`` an integer below 2^55 (also
    when FLOOR(LOG) is one off), which NUMBER holds exactly, and NUMBER multiplies it by the exact 2^j:
    ``CAST(x / POWER(2D, j) AS NUMBER) * POWER(2, CAST(j AS NUMBER))``."""
    def j():
        return exp.Sub(this=fn("FLOOR", fn("LOG", num(2), fn("ABS", value.copy()))), expression=num(53))
    quotient = exp.Cast(this=exp.Div(this=paren(value.copy()), expression=fn("POWER", exp.Var(this="2D"), j())),
                        to=exp.DataType.build("NUMBER", dialect="oracle"))
    return exp.Mul(this=quotient, expression=fn("POWER", num(2), exp.Cast(this=j(), to=exp.DataType.build(
        "NUMBER", dialect="oracle"))))


def x12_isnull(node, rc):
    """X12: ISNULL(a, b) returns the type of a (SQLGlot writes COALESCE, the wider type). The edge pass
    converts b to the type of a; ``TO_FIRST`` and ``_value_for_type``, a second owner, went. On PostgreSQL a bit a
    that is an
    INT there (a bit variable, not a boolean: ``bit_boolean``) takes a boolean b as 1 / 0 (X16)."""
    if made(node) or not node.args.get("is_null") or len(node.expressions) != 1 or not rc.postgres:
        return None
    first, second = node.this, node.expressions[0]
    if kind(sql_type(first)) != "bit" or bit_boolean(first, rc):
        return None
    if isinstance(second, exp.Boolean) or (kind(sql_type(second)) == "bit" and bit_boolean(second, rc)):
        _bit_as_int(second)
        rc.applied("X16")
    return None


def _bit_as_int(value):
    """The PostgreSQL boolean ``value`` (a bit conversion of X12 / X16) as the integer 1 / 0 in its place."""
    if isinstance(value, exp.Boolean):
        value.replace(own(num(1 if value.this else 0), "X16", "bit"))
    else:
        wrap_in_place(value, lambda v: own(exp.Cast(this=v, to=exp.DataType.build("INTEGER", dialect="postgres")),
                                           "X16", "bit", strict=True))


PLAIN_DEFAULTS = (exp.Literal, exp.Null, exp.Boolean, exp.Column, exp.Parameter, exp.Var, exp.National)


def _plain_default(value):
    """True for a default of LAG / LEAD that cannot raise: a literal, NULL, a column or a variable (also negative,
    in parentheses, or a typed NULL)."""
    while isinstance(value, (exp.Paren, exp.Neg)):
        value = value.this
    return isinstance(value, PLAIN_DEFAULTS) or null_constant(value)


def x13_lag_default(node, rc):
    """X13: the default of LAG/LEAD(x, k, default) takes the type of x: the edge pass converts it (``tsql_edges``,
    context "first", the child recipe of the conversion owner; ``TO_FIRST`` went). SQL Server evaluates the default,
    with its conversion, on every row;
    the targets evaluate it only on a row without an offset row. A default that can raise (an expression that is not
    ``_plain_default``, or a value whose conversion of the edge pass can fail: its entry has a failure) is evaluated
    on every row: ``CASE WHEN <default> IS NULL THEN <window> ELSE
    <window> END``, whose WHEN evaluates it (both branches are the window function itself). A random or sequence
    value in such a default is refused (the CASE names it three times)."""
    if made(node):
        return None
    default = node.args.get("default")
    window = node.parent
    if default is None or not isinstance(window, exp.Window) or window.this is not node:
        return None
    ledger = tsql_edges.ledger_of(rc)
    edge = ledger.get(node, "default") if ledger is not None else None
    if edge is not None and edge.decision == "child":
        if _plain_default(edge.child) and edge.entry is not None and edge.entry.failure == "none":
            return None
    elif _plain_default(default):
        return None
    if any(volatile_counts(default, rc)):
        rc.refuse("R25", node=node, detail="the default of %s holds a random or sequence value that SQL Server "
                  "evaluates on every row, which this translation writes three times" % type(node).__name__.upper())
        return None
    holder = exp.Null()
    window.replace(holder)
    new = own(case([(is_null(default.copy()), window.copy())], window), "X13", strict=False)
    holder.replace(new)
    slot = window.meta_get("tsql_slot")
    if slot is not None:
        new.meta["tsql_slot"] = slot
    rc.applied("X13")
    return None


# -- X18 .. X28: numeric functions --------------------------------------------------------------------------------

def exact_round(value, digits, trunc=False):
    """FUNCS-26 (PostgreSQL): ROUND (or truncate) of the exact binary value of a float, half away from zero, as SQL
    Server (PostgreSQL has no ROUND(double precision, int); ROUND(CAST(x AS NUMERIC), n) is wrong on 9 of 25
    values). The 53-bit mantissa ``m = |x| * 2^e`` (e = 53 - FLOOR(LOG2 |x|)) is an exact integer; with ``X = m *
    10^n`` and ``P = 2^e`` the rounded value is ``DIV(2X + P, 2P) * 10^-n`` (``DIV(X, P) * 10^-n`` truncated), in
    exact NUMERIC integers; 0 and |x| >= 2^52 (an integer) round as NUMERIC, and so does |x| below
    ``POSTGRES_TINY_FLOAT``. A NULL x
    is NULL in every branch (no IS NULL branch, and P once per term keep the SQL small: STR wrote 40-51 KB).
    |x| >= 2^52 is an integer, which CAST AS NUMERIC cut to 15 digits: ``CAST(CAST(x / 2^j AS BIGINT) AS NUMERIC) *
    2^j`` with
    ``j = FLOOR(LOG2 |x|) - 53`` (an integer below 2^55 times the exact NUMERIC power)."""
    pg = "postgres"

    def v():
        return value.copy()

    def power(base, exponent, type_text):
        return fn("POWER", exp.Cast(this=num(base), to=exp.DataType.build(type_text, dialect=pg)), exponent)

    def e(extra=0):
        exponent = fn("FLOOR", exp.Div(this=fn("LN", fn("ABS", v())), expression=fn("LN", num(2))))
        return exp.Cast(this=exp.Sub(this=num(53 + extra), expression=exponent),
                        to=exp.DataType.build("INTEGER", dialect=pg))

    scaled = exp.Mul(this=fn("ABS", v()), expression=power(2, e(), "DOUBLE PRECISION"))
    m = exp.Cast(this=exp.Cast(this=scaled, to=exp.DataType.build("BIGINT", dialect=pg)),
                 to=exp.DataType.build("NUMERIC", dialect=pg))
    x = exp.Mul(this=m, expression=power(10, digits.copy(), "NUMERIC"))
    if trunc:
        quotient = fn("DIV", x, power(2, e(), "NUMERIC"))
    else:
        quotient = fn("DIV", exp.Add(this=exp.Mul(this=num(2), expression=x), expression=power(2, e(), "NUMERIC")),
                      power(2, e(1), "NUMERIC"))
    body = exp.Mul(this=quotient, expression=power(10, exp.Neg(this=paren(digits.copy())), "NUMERIC"))
    as_numeric = exp.Cast(this=v(), to=exp.DataType.build("NUMERIC", dialect=pg))
    small = fn("TRUNC" if trunc else "ROUND", as_numeric, digits.copy())
    j = exp.Cast(this=exp.Sub(this=fn("FLOOR", exp.Div(this=fn("LN", fn("ABS", v())), expression=fn("LN", num(2)))),
                              expression=num(53)), to=exp.DataType.build("INTEGER", dialect=pg))
    integer = exp.Mul(this=exp.Cast(this=exp.Cast(this=exp.Div(this=paren(v()), expression=power(2, j, "DOUBLE PRECISION"),
                                                               typed=True),
                                                  to=exp.DataType.build("BIGINT", dialect=pg)),
                                    to=exp.DataType.build("NUMERIC", dialect=pg)),
                      expression=power(2, j.copy(), "NUMERIC"))
    big = fn("TRUNC" if trunc else "ROUND", integer, digits.copy())
    sign = exp.Cast(this=fn("SIGN", v()), to=exp.DataType.build("NUMERIC", dialect=pg))
    return case([(exp.or_(compare(exp.EQ, v(), num(0)), compare(exp.LT, fn("ABS", v()), num(POSTGRES_TINY_FLOAT))),
                  small), (compare(exp.GTE, fn("ABS", v()), num(4503599627370496)), big)],
                exp.Mul(this=sign, expression=paren(body)))


def x18_round_float(node, rc):
    """X18: ROUND(float, n) with the exact binary template on both targets: SQL Server rounds the binary value half
    away from zero (ROUND(4.45E0 * 0.3E0, 2) is 1.33), where Oracle ROUND of a BINARY_DOUBLE rounds its 17-digit
    decimal (1.34) and returns a NUMBER, and SQL Server returns float: ``TO_BINARY_DOUBLE(<exact_round_oracle>)``
    (``float_round_oracle``)."""
    if made(node) or node.args.get("truncate") is not None or kind_of(node.this) != "float":
        return None
    if rc.oracle:
        return float_round_oracle(node, rc)
    digits = node.args.get("decimals") or num(0)
    return pg_float_result(exact_round(node.this, digits), "X18")


def float_round_oracle(node, rc):
    """Oracle: ``TO_BINARY_DOUBLE(<exact_round_oracle of x at n>)`` for ROUND(x, n) of a float: the binary rounding
    and the float type of SQL Server's ROUND of a float, inside ``big_round_oracle`` (a value past the NUMBER range
    keeps its float)."""
    digits = node.args.get("decimals") or num(0)
    return own(big_round_oracle(node, node.this, node.args.get("decimals"),
                                fn("TO_BINARY_DOUBLE", exact_round_oracle(node.this, digits)), rc),
               "X18", "float", strict=True)


def big_round_oracle(node, value, digits, rounded, rc):
    """Oracle: ``CASE WHEN ABS(x) >= <bound> THEN x ELSE <rounded> END`` for ROUND(x, n) and ROUND(x, n, 1) of a
    float x: Oracle ROUND and TRUNC
    of a BINARY_DOUBLE with a scale return a NUMBER, which raises ORA-01426 past about 1E126, where SQL Server returns
    the float (ROUND(1E200, 2), ROUND(1E200, 2, 1) and ROUND(1E200, -2) are 1E200 bit for bit). A float with |x| >=
    2^52 is an integer, so a scale n >= 0 keeps it; a scale n < 0 keeps it when 10^-n * 2^55 <= |x| (the rounding
    moves the exact value by less than a quarter of its last place): a literal n folds the bound, another n is
    ``n IS NULL`` (NULL, as SQL Server gives; ROUND(1E200D, NULL) raised ORA-01426) and ``ABS(x) >= 2^52 AND (n >= 0
    OR ABS(x) >= POWER(10D, -n) * 2^55)``. ``node`` (the ROUND) with a value that is new at each evaluation keeps
    ``rounded`` (the CASE would read it again)."""
    if any(_copy_counts(volatile_counts(node, rc), rc)):
        return rounded
    digits = digits if digits is not None else num(0)
    scale = literal_int(digits)
    if scale is not None and scale < -ORACLE_ROUND_NUMBER_DIGITS:
        flag = node.args.get("truncate") if isinstance(node, exp.Round) else None
        trunc = False if flag is None else (number_value(flag) != 0 if number_value(flag) is not None else None)
        return _far_round_oracle(value, -scale, rounded, rc, trunc)
    if scale is not None:
        bound = num(4503599627370496 if scale >= 0 else 10 ** -scale * 2 ** 55)
        return case([(compare(exp.GTE, fn("ABS", value.copy()), bound), value.copy())], rounded)
    far = exp.Mul(this=fn("POWER", exp.Var(this="10D"), exp.Neg(this=paren(digits.copy()))),
                  expression=num(2 ** 55))
    big = exp.and_(compare(exp.GTE, fn("ABS", value.copy()), num(4503599627370496)),
                   exp.or_(compare(exp.GTE, paren(digits.copy()), num(0)),
                           compare(exp.GTE, fn("ABS", value.copy()), far)))
    return case([(is_null(paren(digits.copy())), exp.Null()), (big, value.copy())], rounded)


ORACLE_ROUND_NUMBER_DIGITS = 108


def _double_at_least(exact):
    """The text of the least BINARY_DOUBLE literal >= the exact positive ``exact`` (``ABS(x) >= it`` is ``|x| >=
    exact`` for every binary64 x), or None past the binary64 range."""
    try:
        value = float(exact)
    except OverflowError:
        return None
    if Fraction(value) < exact:
        value = math.nextafter(value, math.inf)
    return None if math.isinf(value) else repr(value).upper() + "D"


def _far_round_oracle(value, places, rounded, rc, trunc):
    """Oracle ROUND(x, -d) of a float with d > ``ORACLE_ROUND_NUMBER_DIGITS``: SQL Server rounds the exact binary value half
away from zero at 10^d
    and converts the result to the nearest float (ROUND(1E0, -120), ROUND(1E200, -300) and ROUND(1E0, -400) are 0,
    ROUND(5E307, -308) is 1E308, ROUND(1.5E200, -200) is 1E200 as 1.5E200 is below 1.5 * 10^200, ROUND(1E300, -299)
    1E300; ROUND(1.7E308, -308) raises Msg 8115; ROUND(x, -d, 1) truncates). A NUMBER bound past 1E126 raised
    ORA-01426 there for every x
    (also for 1E0), and so does the NUMBER route of ``exact_round_oracle`` for |x| or the result past it. ``CASE
    WHEN ABS(x) >= <10^d * 2^55> THEN x WHEN ABS(x) < <10^d / 2 (10^d for ``trunc``)> THEN 0 ELSE <rounded> END``
    (``trunc`` None for a flag that is no literal), each bound the least
    BINARY_DOUBLE at or above the exact value (no bound past the float range: 0 for every finite x); a float
    literal x folds to its SQL Server result (the raise of an overflow past the float range). The NUMBER route of
    the ELSE stays for another x between the bounds (ORA-01426 for |x| from about 1E125: loud)."""
    step = Fraction(10) ** places
    literal = number_value(_exit_inner(value))
    if literal is not None and kind_of(_bare(_exit_inner(value))) == "float" and trunc is not None:
        exact = Fraction(float(literal))
        quotient = abs(exact) / step
        whole = int(quotient)
        whole += 1 if not trunc and quotient - whole >= Fraction(1, 2) else 0
        try:
            result = math.copysign(float(whole * step), float(literal)) if whole else 0.0
        except OverflowError:
            return raise_overflow(value.copy(), rc)
        return exp.Var(this=repr(result).upper() + "D")
    whens = []
    keep = _double_at_least(step * 2 ** 55)
    if keep is not None:
        whens.append((compare(exp.GTE, fn("ABS", value.copy()), exp.Var(this=keep)), value.copy()))
    half = _double_at_least(step if trunc else step / 2)
    small = compare(exp.LT if half is not None else exp.LTE, fn("ABS", value.copy()),
                    exp.Var(this=half or "1.7976931348623157E+308D"))
    whens.append((small, exp.Var(this="0D")))
    return case(whens, rounded)


def _exit_inner(value):
    """The value under the float exit guard of X05 (``float_exit_guard``: ``CASE WHEN v IS NAN OR v IS INFINITE THEN
    <fault> ELSE v END``), else ``value``."""
    ifs = value.args.get("ifs") if isinstance(value, exp.Case) else None
    if ifs and len(ifs) == 1 and value.args.get("default") is not None:
        test = ifs[0].this
        if isinstance(test, exp.Or) and isinstance(test.this, exp.Is) and test.this.expression.name == "NAN":
            return value.args["default"]
    return value


def pg_float_result(new, rule):
    """PostgreSQL: the NUMERIC result of ``exact_round`` of ROUND(x, n) or ROUND(x, n, f) of a float as DOUBLE
    PRECISION, the float that SQL Server returns. The CAST also raises the overflow of a scale that rounds past the
    float range."""
    return own(exp.Cast(this=new, to=exp.DataType.build("DOUBLE PRECISION", dialect="postgres")), rule, "float",
               strict=True)


def x19_round_truncate(node, rc):
    """X19: ROUND(x, n, f) with f <> 0 truncates (Oracle ORA-00939; SQLGlot's PostgreSQL output rounds): ``TRUNC(x,
    n)``; f = 0 rounds; a non-literal f: ``CASE WHEN f = 0 THEN ROUND(..) ELSE TRUNC(..) END``; a float uses the
    exact binary template of X18 (PostgreSQL ``exact_round``, Oracle ``exact_round_oracle``), without the half-up
    term for TRUNC: SQL Server truncates the binary value (ROUND(12.97195E0, 5, 1) is 12.97194), Oracle TRUNC of a
    BINARY_DOUBLE its 17-digit decimal (12.97195)."""
    if made(node):
        return None
    flag = node.args.get("truncate")
    if flag is None:
        return None
    x, digits = node.this, node.args.get("decimals") or num(0)
    floating = kind_of(x) == "float"
    tsql = sql_type(x).sql(dialect="tsql") if sql_type(x) is not None else None

    def rounded():
        if floating:
            return exact_round_oracle(x, digits) if rc.oracle else exact_round(x, digits)
        return exp.Round(this=x.copy(), decimals=digits.copy())

    def truncated():
        if floating:
            return exact_round_oracle(x, digits, trunc=True) if rc.oracle else exact_round(x, digits, trunc=True)
        return fn("TRUNC", x.copy(), digits.copy())

    value = number_value(flag)
    if value is not None:
        new = truncated() if value != 0 else rounded()
    else:
        new = case([(compare(exp.EQ, flag.copy(), num(0)), rounded())], truncated())
    result = function_result_type("ROUND", sql_type(x))
    if rc.oracle and kind_of(x) == "float":
        new = big_round_oracle(node, x, digits, fn("TO_BINARY_DOUBLE", new), rc)
    elif floating:
        new = pg_float_result(new, "X19")
    if kind(result) in ("decimal", "money"):
        if kind(result) == "money" and (value is None or value == 0) and _volatile_refusal(node, rc, "ROUND"):
            return None
        new = number_result(own(new, "X19", tsql, strict=True), result, rc,
                            "SIGN" if value is not None and value != 0 else "ROUND")
    return own(new, "X19", tsql, strict=True)


def is_square(node):
    """True for the POWER node that SQLGlot builds for SQUARE(x) (float in T-SQL, so X20 leaves it): its exponent
    literal 2 has no source position and the function name has six letters."""
    exponent = node.expression
    start, end = node.meta_get("start"), node.meta_get("end")
    return isinstance(exponent, exp.Literal) and exponent.name == "2" and exponent.meta_get("line") is None \
        and start is not None and end is not None and end - start == 5


POWER_NEAR_ZERO = -200
POWER_EXPONENT_KINDS = ("int", "decimal", "money", "float", "bit")


def _power_double(value, rc):
    """The binary64 of a number ``value``: Oracle ``TO_BINARY_DOUBLE(v)``, PostgreSQL ``CAST(v AS DOUBLE PRECISION)``
    (a boolean bit through INT)."""
    if rc.postgres and bit_boolean(value, rc):
        value = own(exp.Cast(this=value, to=exp.DataType.build("INT", dialect="postgres")), "X20", "int", strict=True)
    if rc.oracle:
        return own(fn("TO_BINARY_DOUBLE", value), "X20", "float", strict=True)
    return own(exp.Cast(this=value, to=exp.DataType.build("DOUBLE PRECISION", dialect="postgres")), "X20", "float",
               strict=True)


def _power_faults(x, y, p, scale, rc):
    """The errors of POWER of the binary64 values ``x`` and ``y`` in SQL Server 2022, as the WHEN branches of a CASE whose
ELSE is the decimal(p, scale) result: a negative x and a y that is
    no integer raise Msg 3623 (``_domain_fault``), x = 0 and y < 0 Msg 8134 (a division by zero), a result past the
    float range Msg 8115 (PostgreSQL raises its own overflow; Oracle gives Infinity: ``raise_overflow``). PostgreSQL
    raises an underflow for a result below the double range where SQL Server gives 0: a result whose y * LN |x| (|x|
    at least 1E-300, y clipped to 1E300) is below ``POWER_NEAR_ZERO`` is 0 there (below 1E-86, it rounds to 0 at every
    decimal scale). The two clamps are CASE forms: PostgreSQL GREATEST and LEAST skip a NULL argument, and a NULL x or
    y then took the 0 branch where SQL Server gives NULL."""
    def a():
        return paren(x.copy())

    def b():
        return paren(y.copy())
    if rc.oracle:
        zero = exp.Div(this=num(1), expression=num(0))
    else:
        zero = exp.Cast(this=exp.Div(this=num(1), expression=exp.Paren(this=_pg_late_zero())),
                        to=exp.DataType.build("NUMERIC", dialect="postgres"))
    whens = [(exp.And(this=compare(exp.LT, a(), num(0)), expression=compare(exp.NEQ, b(), fn("FLOOR", b()))),
              _domain_fault(rc, "NUMERIC")),
             (exp.And(this=compare(exp.EQ, a(), num(0)), expression=compare(exp.LT, b(), num(0))), zero)]
    if rc.oracle:
        power = fn("POWER", x.copy(), y.copy())
        whens.append((exp.Is(this=paren(power), expression=exp.Var(this="INFINITE")), raise_overflow(lit("x"), rc)))
        return whens
    size = fn("LN", case([(compare(exp.LT, fn("ABS", a()), num("1E-300")), num("1E-300"))], fn("ABS", a())))
    clipped = case([(compare(exp.LT, b(), num("-1E300")), num("-1E300")),
                    (compare(exp.GT, b(), num("1E300")), num("1E300"))], b())
    whens.append((compare(exp.LT, exp.Mul(this=size, expression=clipped), num(POWER_NEAR_ZERO)),
                  exp.Cast(this=num(0), to=exp.DataType.build("NUMERIC(%d, %d)" % (p, scale), dialect="postgres"))))
    return whens


def _power_exact(node, dtype, rc):
    """POWER of a decimal or money x: SQL Server
    converts x and y to float, computes POWER in binary64 and converts the result to the type of x (decimal(38,s),
    money) by its exact binary value, half away from zero (POWER(CAST(0.1 AS decimal(20,18)), 1) is
    0.100000000000000006, POWER(CAST(10 AS decimal(5,0)), 38E0) 99999999999999997748809823456034029568,
    POWER(CAST(92233720368547.758 AS money), 1) 92233720368547.7656, POWER(1.9 of decimal(5,1), 0.5E0) 1.4), Msg 8115
    past decimal(38,s) and Msg 232 past money; also for an int or decimal y. The targets computed in NUMBER (Oracle
    POWER(NUMBER, NUMBER), PostgreSQL power(numeric, numeric)) and PostgreSQL raised for a float y
    (round(double precision, integer) does not exist): ``CASE <_power_faults> ELSE <float_to_decimal of POWER(x, y)>
    END`` of the binary64 values (and the money range guard). A y that is no number or bit is R25 (SQL Server reads a
    text y with its float grammar)."""
    x, y = node.this, node.expression
    if not (isinstance(y, exp.Null) or null_constant(y) or kind(sql_type(y)) in POWER_EXPONENT_KINDS):
        rc.refuse("R25", node=node, detail="POWER of a %s value with a %s exponent (CAST the exponent to float)"
                  % (kind(dtype), _type_text(sql_type(y))))
        return None
    if _volatile_refusal(node, rc, "POWER"):
        return None
    xd, yd = _power_double(x, rc), _power_double(y, rc)
    p, scale = (19, 4) if kind(dtype) == "money" else (38, ps_of(dtype)[1])
    value = float_to_decimal(fn("POWER", xd.copy(), yd.copy()), p, scale, rc)
    if kind(dtype) == "money":
        value = _smallmoney_guard(value, rc, T.MONEY)
    return case(_power_faults(xd, yd, p, scale, rc), value)


def x20_power(node, rc):
    """X20: POWER(x, y) returns the type of x (``POWER(2, 0.5)`` = 1, ``POWER(2.5, 0.5)`` = 1.6): an integer x
    ``TRUNC(POWER(x, y))`` (PostgreSQL: CAST AS INT), a decimal(p,s) x decimal(38,s) and a money x money of the binary64
    POWER (``_power_exact``, typed by ``_power_type``), float unchanged. SQL Server raises Msg 232 when the POWER of an
    integer leaves the range of int (bigint for a bigint x): PostgreSQL raises it in the CAST, Oracle (NUMBER) in a
    range guard (``POWER(2, 40)`` gave 1099511627776 there)."""
    if made(node) or is_square(node):
        return None
    dtype = sql_type(node.this)
    k = kind(dtype)
    if k not in ("int", "decimal", "money"):
        return None
    tsql = _power_type(node).sql(dialect="tsql")
    if k in ("decimal", "money"):
        new = _power_exact(node, dtype, rc)
        return own(new, "X20", tsql, strict=True) if new is not None else None
    power = exp.Pow(this=node.this, expression=node.expression)
    trunc = fn("TRUNC", power)
    if rc.oracle:
        low, high = INT_RANGES[T.BIGINT if dtype.this == T.BIGINT else T.INT]
        trunc = case([(exp.Between(this=trunc.copy(), low=num(low), high=num(high)), trunc.copy()),
                      (not_null(trunc.copy()), raise_overflow(trunc.copy(), rc))])
    return own(trunc if rc.oracle or under_trunc(node) else cast_to(trunc, tsql, rc), "X20", tsql, strict=True)


def x20_int_function(node, rc):
    """X20:
    CEILING, FLOOR, SIGN and ROUND of an integer return its integer type (CEILING(7) / 2 is 3), and ROUND raises Msg
    8115 past its range (ROUND(2147483647, -1)). PostgreSQL resolved them to double precision or numeric (3.5):
    ``CAST(f(x) AS <integer type>)``, which raises past the range itself; Oracle NUMBER keeps the integer and the
    division (X01), and ROUND of an integer gets the range of its type (a value that is new at each evaluation is
    R25 there)."""
    if made(node) or node.this is None or node.args.get("truncate") is not None:
        return None
    if kind(sql_type(node.this)) != "int":
        return None
    dtype = function_result_type(function_name(node), sql_type(node.this))
    tsql = dtype.sql(dialect="tsql")
    inner = node.copy()
    inner.meta["tsql_made"] = "X20"
    if rc.oracle:
        if not isinstance(node, exp.Round) or node.args.get("decimals") is None:
            return None
        if _volatile_refusal(node, rc, "ROUND"):
            return None
        low, high = INT_RANGES.get(dtype.this, INT_RANGES[T.INT])
        new = case([(exp.Between(this=inner.copy(), low=num(low), high=num(high)), inner.copy()),
                    (not_null(inner.copy()), raise_overflow(inner.copy(), rc))])
        return own(new, "X20", tsql, strict=True)
    target = exp.DataType.build(POSTGRES_INT.get(dtype.this, "INT"), dialect="postgres")
    if isinstance(node, (exp.Ceil, exp.Floor)):
        inner = node.this
    return own(exp.Cast(this=inner, to=target), "X20", tsql, strict=True)


NUMBER_RESULT_NODES = (exp.Round, exp.Ceil, exp.Floor, exp.Sign, exp.Abs)


def number_result(value, dtype, rc, name):
    """The result form of a number function of a decimal or money argument: the result type ``dtype``
(``function_result_type``)
    holds the value or SQL Server raises Msg 8115 (ROUND(CAST(922337203685477.5807 AS money), -1) and
    ROUND(999.99 of decimal(5,2), -1)); PostgreSQL shows the scale of that type (ROUND(214748.3647 of smallmoney, -1)
    is 214750.0000, SIGN(-2.5 of decimal(5,2)) -1.00, where PostgreSQL showed 214750 and -1). money: the money range
    guard (``_smallmoney_guard``), then PostgreSQL CAST AS NUMERIC(19, 4); decimal(p,s): CAST AS NUMBER(p, s) /
    NUMERIC(p, s) (it raises past the precision; ROUND only on Oracle, where NUMBER shows no scale). ``name`` is the
    function (SIGN and CEILING and FLOOR of a decimal cannot leave their type on Oracle)."""
    k = kind(dtype)
    if k == "money":
        value = _smallmoney_guard(value, rc, T.MONEY) if name != "SIGN" else value
        if rc.postgres:
            value = exp.Cast(this=value, to=exp.DataType.build("NUMERIC(19, 4)", dialect="postgres"))
        return value
    p, sc = ps_of(dtype)
    if rc.oracle and name != "ROUND":
        return value
    return exp.Cast(this=value, to=exp.DataType.build("%s(%d, %d)" % ("NUMBER" if rc.oracle else "NUMERIC", p, sc),
                                                      dialect="oracle" if rc.oracle else "postgres"))


def x20_number_result(node, rc):
    """X20: ROUND, CEILING, FLOOR, SIGN and ABS of a decimal or money value in the result type of SQL Server
    (``number_result``: the range of money, the precision of the decimal, the scale on PostgreSQL). A value that is
    new at each evaluation is R25 where the money guard copies it."""
    if made(node) or node.this is None or node.args.get("truncate") is not None:
        return None
    k = kind(sql_type(node.this))
    if k not in ("decimal", "money"):
        return None
    name = function_name(node)
    dtype = function_result_type(name, sql_type(node.this))
    if dtype is None:
        return None
    if k == "money" and name != "SIGN" and _volatile_refusal(node, rc, name):
        return None
    inner = node.copy()
    inner.meta["tsql_made"] = "X20"
    tsql = dtype.sql(dialect="tsql")
    new = number_result(own(inner, "X20", tsql), dtype, rc, name)
    if new is inner:
        return None
    return own(new, "X20", tsql, strict=True)


BIT_FUNCTION_NODES = (exp.Round, exp.Ceil, exp.Floor, exp.Sign, exp.Abs, exp.Pow)


def x20_bit_function(node, rc):
    """X20: ROUND,
    CEILING, FLOOR, SIGN, ABS, POWER and SQUARE of a bit return float (``function_result_type``: ABS(CAST(1 AS bit)) /
    7 is 0.14285714285714285). PostgreSQL has none of them for a boolean (round(boolean, integer) does not exist), and
    the Oracle NUMBER result divided as an integer (ABS(1) / 7 was 0): the function of the integer value of the bit (0
    or 1, exact; ROUND(x, n, f) of 0 or 1 is ROUND(x, n) for every f) in the double type of the target, Oracle
    ``TO_BINARY_DOUBLE(f(x))``, PostgreSQL ``CAST(f(x) AS DOUBLE PRECISION)`` (a boolean x through INT)."""
    if made(node) or node.this is None or kind(sql_type(node.this)) != "bit":
        return None
    if isinstance(node, exp.Round) and node.args.get("truncate") is not None:
        if number_value(node.args["truncate"]) is None:
            return None
    x = node.this
    if rc.postgres and bit_boolean(x, rc):
        x = own(exp.Cast(this=x, to=exp.DataType.build("INT", dialect="postgres")), "X20", "int", strict=True)
    inner = node.copy()
    inner.set("this", x)
    if isinstance(inner, exp.Round):
        inner.set("truncate", None)
    inner.meta["tsql_made"] = "X20"
    if rc.oracle:
        new = fn("TO_BINARY_DOUBLE", inner)
    else:
        new = exp.Cast(this=inner, to=exp.DataType.build("DOUBLE PRECISION", dialect="postgres"))
    return own(new, "X20", "float", strict=True)


def _pi(rc):
    return own(fn("ACOS", exp.Var(this="-1D")), "X21", "float")


DEGREES_FACTOR = "57.29577951308232"
RADIANS_FACTOR = "0.017453292519943295"


def _float_factor(text, rc):
    """The double ``text`` as a float literal of the target (Oracle ``<text>D``, PostgreSQL ``CAST(<text> AS DOUBLE
    PRECISION)``)."""
    if rc.oracle:
        return own(exp.Var(this=text + "D"), "X21", "float")
    return own(exp.Cast(this=exp.Literal.number(text), to=exp.DataType.build("DOUBLE PRECISION", dialect="postgres")),
               "X21", "float")


def _domain_fault(rc, pg_type="DOUBLE PRECISION"):
    """The invalid floating point operation of SQL Server (Msg 3623): LN of zero (ORA-01428; PostgreSQL cannot take
    the logarithm of zero, with ``_pg_late_zero``)."""
    if rc.oracle:
        return fn("LN", exp.Mul(this=fn("LENGTH", lit("x")), expression=num(0)))
    return exp.Cast(this=fn("LN", _pg_late_zero()), to=exp.DataType.build(pg_type, dialect="postgres"))


def x21_trigonometry(node, rc):
    """X21: PI(), COT(x), DEGREES(x), RADIANS(x) (Oracle has none): ``ACOS(-1D)``, ``COS(x) / SIN(x)``. DEGREES and RADIANS
    multiply by one double, as SQL Server 2022 does: a float x ``x * <factor>``
    in binary double (PostgreSQL RADIANS is its own, the same product); an integer x returns its integer type:
    ``TRUNC(x * <factor>)`` with the range of that type (SQL Server: DEGREES(2147483647) is Msg 8115; PostgreSQL
    CAST AS the integer type, which also keeps an integer division after it: DEGREES(180) / 7 is 1473); a money x
    returns money (4 decimals: DEGREES($1) is 57.2958). COT(x) is COS(x) / SIN(x) in binary64 on SQL Server 2022:
    ``COS(x) / SIN(x)`` on
    both targets; on PostgreSQL cot(0) is Infinity where SQL Server raises Msg 3623: ``CASE WHEN x = 0 THEN <error>
    ELSE COS(x) / SIN(x) END`` (a value that is new at each evaluation is R25: x is named twice)."""
    if made(node):
        return None
    if isinstance(node, exp.Pi):
        return _pi(rc) if rc.oracle else None
    if isinstance(node, exp.Cot):
        if any(_copy_counts(volatile_counts(node.this, rc), rc)):
            rc.refuse("R25", node=node, detail="COT of a value that is new at each evaluation")
            return None
        x = node.this
        if rc.postgres:
            ratio = exp.Div(this=fn("COS", x.copy()), expression=fn("SIN", x))
            new = case([(compare(exp.EQ, paren(x.copy()), num(0)), _domain_fault(rc))], ratio)
            return own(new, "X21", "float", strict=True)
        return own(exp.Div(this=fn("COS", fn("TO_BINARY_DOUBLE", x.copy())), expression=fn("SIN", fn(
            "TO_BINARY_DOUBLE", x))), "X21", "float", strict=True)
    x = node.this
    dtype = sql_type(x)
    k = kind(dtype)
    factor = DEGREES_FACTOR if isinstance(node, exp.Degrees) else RADIANS_FACTOR
    if rc.postgres and k == "bit" and bit_boolean(x, rc):
        x = own(exp.Cast(this=x, to=exp.DataType.build("INT", dialect="postgres")), "X21", "int", strict=True)
    if k not in ("int", "money", "decimal"):
        if rc.postgres and isinstance(node, exp.Radians) and k == "float":
            return None
        if rc.oracle:
            value = fn("TO_BINARY_DOUBLE", x)
        elif k == "float":
            value = x
        else:
            value = own(exp.Cast(this=x, to=exp.DataType.build("DOUBLE PRECISION", dialect="postgres")), "X21",
                        "float", strict=True)
        return own(exp.Mul(this=paren(value), expression=_float_factor(factor, rc)), "X21", "float", strict=True)
    double = fn("TO_BINARY_DOUBLE", x) if rc.oracle else exp.Cast(this=x, to=exp.DataType.build(
        "DOUBLE PRECISION", dialect="postgres"))
    product = exp.Mul(this=double, expression=_float_factor(factor, rc))
    dtype = function_result_type(function_name(node), dtype)
    tsql = dtype.sql(dialect="tsql")
    if k in ("money", "decimal"):
        if k == "money" and _volatile_refusal(node, rc, function_name(node)):
            return None
        p, sc = (19, 4) if k == "money" else ps_of(dtype)
        value = float_to_decimal(product, p, sc, rc)
        return own(_smallmoney_guard(value, rc, T.MONEY) if k == "money" else value, "X21", tsql, strict=True)
    trunc = fn("TRUNC", product)
    if rc.oracle:
        low, high = INT_RANGES.get(dtype.this, INT_RANGES[T.INT])
        exact = case([(compare(exp.LT, fn("ABS", trunc.copy()), num(4503599627370496)),
                       exp.Cast(this=trunc.copy(), to=exp.DataType.build("NUMBER", dialect="oracle")))],
                     exact_integer_oracle(trunc.copy()))
        new = case([(exp.Between(this=trunc.copy(), low=num(low), high=num(high)), exact),
                    (not_null(trunc.copy()), raise_overflow(trunc.copy(), rc))])
        return own(new, "X21", tsql, strict=True)
    return own(exp.Cast(this=trunc, to=exp.DataType.build(POSTGRES_INT.get(dtype.this, "INT"), dialect="postgres")),
               "X21", tsql, strict=True)


def _volatile_refusal(node, rc, what):
    if any(_copy_counts(volatile_counts(node, rc), rc)):
        rc.refuse("R25", node=node, detail="%s of a value that is new at each evaluation" % what)
        return True
    return False


def x21_atan2(node, rc):
    """X21: ATN2(0,
    0) raises Msg 3623 (also with -0), where both targets return 0: ``CASE WHEN y = 0 AND x = 0 THEN <error> ELSE
    ATAN2(y, x) END`` (a value that is new at each evaluation is R25)."""
    if made(node) or node.this is None or node.expression is None:
        return None
    if _volatile_refusal(node, rc, "ATN2"):
        return None
    y, x = node.this, node.expression
    zero = exp.And(this=compare(exp.EQ, paren(y.copy()), num(0)), expression=compare(exp.EQ, paren(x.copy()), num(0)))
    new = case([(zero, _domain_fault(rc))], exp.Atan2(this=y, expression=x))
    return own(new, "X21", "float", strict=True)


def x21_sign(node, rc):
    """X21: SIGN of a BINARY_DOUBLE is
    the sign bit there (SIGN(0D) is 1), where SQL Server gives the float 0 (and -1.0, 1.0): ``CASE WHEN x > 0 THEN 1D
    WHEN x < 0 THEN -1D WHEN x = 0 THEN 0D END`` (a value that is new at each evaluation is R25)."""
    if made(node) or kind_of(node.this) != "float" or not _binary_double(node.this, rc):
        return None
    if _volatile_refusal(node, rc, "SIGN"):
        return None
    x = node.this
    new = case([(compare(exp.GT, paren(x.copy()), num(0)), exp.Var(this="1D")),
                (compare(exp.LT, paren(x.copy()), num(0)), exp.Var(this="-1D")),
                (compare(exp.EQ, paren(x.copy()), num(0)), exp.Var(this="0D"))])
    return own(new, "X21", "float", strict=True)


def x21_arc_domain(node, rc):
    """X21: ASIN and ACOS outside -1 .. 1 raise Msg 3623 on SQL
    Server, PostgreSQL raises "input is out of range" (an overflow class): ``CASE WHEN x < -1 OR x > 1 THEN <error>
    ELSE ASIN(x) END`` (a value that is new at each evaluation is R25). Oracle: ``x05_float_exit`` (NaN)."""
    if made(node) or node.this is None:
        return None
    if _volatile_refusal(node, rc, node.key.upper()):
        return None
    x = node.this
    outside = exp.Or(this=compare(exp.LT, paren(x.copy()), num(-1)), expression=compare(exp.GT, paren(x.copy()),
                                                                                         num(1)))
    new = case([(outside, _domain_fault(rc))], node.__class__(this=x))
    return own(new, "X21", "float", strict=True)


def x22_mod_zero(node, rc):
    """X22 (Oracle): ``a % b`` with b = 0 raises in SQL Server (Msg 8134) while Oracle MOD(a, 0) returns a:
    ``CASE WHEN b = 0 THEN a / 0 ELSE MOD(a, b) END`` (ORA-01476); no CASE for a non-zero literal b."""
    if made(node):
        return None
    a, b = node.this, node.expression
    value = number_value(b)
    if value is not None and value != 0:
        return None
    dtype = sql_type(node)
    division = exp.Div(this=paren(a.copy()), expression=num(0))
    new = case([(compare(exp.EQ, paren(b.copy()), num(0)), division)], fn("MOD", a, b))
    return own(new, "X22", dtype.sql(dialect="tsql") if dtype is not None else None, strict=True)


def x23_rand(node, rc):
    """X23: RAND() is one value per query in SQL Server: Oracle ``(SELECT DBMS_RANDOM.VALUE FROM dual)`` (W23),
    PostgreSQL ``(SELECT RANDOM())``. RAND(seed) is refused at P5 (R35)."""
    if made(node):
        return None
    if node.this is not None:
        rc.refuse("R35", node=node)
        return None
    if rc.oracle:
        rc.warn("W23", rule="X23")
        select = exp.Select(expressions=[exp.Var(this="DBMS_RANDOM.VALUE")])
        select.set("from_", exp.From(this=dual()))
    else:
        select = exp.Select(expressions=[fn("RANDOM")])
    return own(exp.Subquery(this=select), "X23", "float")


STDEV_NAMES = {"STDEVP": "STDDEV_POP", "VAR": "VAR_SAMP", "VARP": "VAR_POP"}
STDEV_DISTINCT_DETAIL = ("%s with DISTINCT: Oracle STDDEV_SAMP, STDDEV_POP, VAR_SAMP and VAR_POP take no DISTINCT "
                         "(ORA-30482), and PostgreSQL stddev_samp and var_samp of the distinct values differ from SQL "
                         "Server in the last digits (SQL Server reads each value as float in its own variance formula)")


def x25_stdev(node, rc):
    """X25: STDEV, STDEVP, VAR, VARP (SQLGlot maps STDEV to STDDEV: one row gives 0, SQL Server NULL):
    STDDEV_SAMP, STDDEV_POP, VAR_SAMP, VAR_POP. An aggregate inside PIVOT is left to Q18, which applies X25 to each
    cell of its CASE form. An integer, decimal or money argument is read as float
    (``_stdev_float``). DISTINCT is R25 on both targets."""
    window = node if isinstance(node, exp.Window) else None
    target = node.this if window is not None else node
    if made(node) or made(target) or target.find_ancestor(exp.Pivot) is not None:
        return None
    name = "stdev" if isinstance(target, exp.Stddev) else target.meta_get("tsql") \
        if isinstance(target, exp.Anonymous) else None
    if name not in STDEV_NAMES and name != "stdev":
        return None
    args = [target.this] if isinstance(target, exp.Stddev) else list(target.expressions)
    if any(isinstance(arg, exp.Distinct) for arg in args):
        rc.refuse("R25", node=target, detail=STDEV_DISTINCT_DETAIL % name.upper())
        return None
    if len(args) == 1 and args[0] is not None and kind_of(_bare(args[0])) in ("int", "decimal", "money"):
        args = [_stdev_float(args[0].copy(), rc)]
    outer = window if window is not None else target.parent \
        if isinstance(target.parent, exp.Window) and target.arg_key == "this" else None
    sums = _stdev_sums(name, args, outer, rc)
    if outer is not None and (window is None) == (sums is not None):
        return None
    return own(sums if sums is not None else fn(STDEV_NAMES.get(name, "STDDEV_SAMP"), *args), "X25", "float")


def _stdev_float(value, rc):
    """The float of an integer, decimal or money argument of STDEV, STDEVP, VAR and VARP: Oracle ``TO_BINARY_DOUBLE(x)``,
PostgreSQL ``CAST(x AS DOUBLE PRECISION)``."""
    if rc.oracle:
        return own(fn("TO_BINARY_DOUBLE", value), "X25", "float", strict=True)
    return own(exp.Cast(this=value, to=exp.DataType.build("DOUBLE PRECISION", dialect="postgres")), "X25", "float",
               strict=True)


def _stdev_sums(name, args, window, rc):
    """SQL Server computes VAR and VARP of a
    float as ``(SUM(x * x) - SUM(x) * SUM(x) / COUNT(x)) / (COUNT(x) - 1)`` (``/ COUNT(x)``), 0 when the numerator
    is below 0, NULL for fewer than 2 (VARP: 1) values, and STDEV and STDEVP as their SQRT: measured on 9 value sets
    (36 aggregates), this formula gives the SQL Server bits on both targets (1E10 + 1, + 2, + 3 cancels to -65536,
    and SQL Server gives 0). Oracle STDDEV, VARIANCE, STDDEV_POP and VAR_POP of a BINARY_DOUBLE gave the SQL Server
    bits for all 36, so Oracle keeps them; the PostgreSQL STDDEV_SAMP and VAR_SAMP differed in the last bits for 27.
    PostgreSQL: the formula, for a float argument outside a window, without DISTINCT, whose value is not new at each
    evaluation (it is read three times). Its products and divisions have the underflow guard of PostgreSQL
   . In a window (``window``, the OVER node) each aggregate
    of the formula takes its OVER clause."""
    if not rc.postgres or len(args) != 1:
        return None
    x = args[0]
    if isinstance(x, exp.Distinct) or kind_of(_bare(x)) != "float" or any(_copy_counts(volatile_counts(x, rc), rc)):
        return None

    def over(aggregate):
        if window is None:
            return aggregate
        copy = window.copy()
        copy.set("this", aggregate)
        return copy

    population = name in ("STDEVP", "VARP")
    count = over(exp.Count(this=x.copy()))
    total = over(exp.Sum(this=x.copy()))
    squares = over(exp.Sum(this=exp.Mul(this=paren(x.copy()), expression=paren(x.copy()))))
    numerator = exp.Sub(this=squares, expression=exp.Div(this=exp.Mul(this=total, expression=total.copy()),
                                                         expression=count.copy()))
    divisor = count.copy() if population else paren(exp.Sub(this=count.copy(), expression=num(1)))
    variance = case([(compare(exp.LT, paren(numerator.copy()), num(0)), num(0))],
                    exp.Div(this=paren(numerator), expression=divisor))
    if name in ("stdev", "STDEVP"):
        variance = fn("SQRT", variance)
    return pg_underflow_tree(case([(compare(exp.GT, count, num(0 if population else 1)), variance)]), rc)


def x26_approx_count_distinct(node, rc):
    """X26: APPROX_COUNT_DISTINCT(x) (SQLGlot writes APPROX_DISTINCT): Oracle ``APPROX_COUNT_DISTINCT(x)``,
    PostgreSQL ``COUNT(DISTINCT x)`` (exact)."""
    if made(node):
        return None
    if rc.oracle:
        return own(fn("APPROX_COUNT_DISTINCT", node.this), "X26", "bigint")
    return own(exp.Count(this=exp.Distinct(expressions=[node.this])), "X26", "bigint")


def x27_choose(node, rc):
    """X27: CHOOSE(i, a, b, ..) is ``CASE i WHEN 1 THEN a WHEN 2 THEN b .. END`` (no ELSE: NULL out of range); a
    decimal index is truncated (``CASE TRUNC(i)``), a NULL literal index is ``CAST(NULL AS INTEGER)``."""
    if made(node) or (node.name or "").upper() != "CHOOSE" or len(node.expressions) < 2:
        return None
    index, values = node.expressions[0], node.expressions[1:]
    if isinstance(index, exp.Null):
        subject = exp.Cast(this=exp.Null(), to=exp.DataType.build("INTEGER", dialect="postgres"))
    elif kind_of(index) in ("decimal", "float", "money"):
        subject = fn("TRUNC", index)
    else:
        subject = index
    dtype = _precedence_type(values)
    new = case([(num(position), value) for position, value in enumerate(values, 1)], subject=subject)
    return own(new, "X27", dtype.sql(dialect="tsql") if dtype is not None else None)


ISNUMERIC_NUMBER_KINDS = ("int", "bit", "decimal", "money", "float")
ISNUMERIC_ZERO_TYPES = (T.DATETIME, T.SMALLDATETIME, T.UUID)


def x28_isnumeric(node, rc):
    """X28: ISNUMERIC(x): the two SQL Server number forms as regular expressions (W11: currency symbols other than $
    and tab characters are not modelled) for a text. A value of a number type is 1, and NULL 0 (PostgreSQL
    raised 'operator does not exist: double precision ~ unknown' on the expression): ``CASE WHEN x IS NULL THEN 0
    ELSE 1 END``; datetime, smalldatetime and uniqueidentifier are 0 (``CASE WHEN x IS NULL THEN 0 ELSE 0 END``,
    which still reads x); date, time, datetime2, datetimeoffset, sql_variant and xml raise Msg 8116 (R25); a binary
    value is the text of its bytes there (0x31 is 1, 0x41 0), which Oracle reads as hex digits and PostgreSQL not at
    all (R25). The kind is the one of the T-SQL type: a time value is a text literal on Oracle."""
    if made(node) or node.meta_get("tsql") != "ISNUMERIC" or len(node.expressions) != 1:
        return None
    value = node.expressions[0]
    k = kind(sql_type(value)) or kind_of(value)
    if k in ISNUMERIC_NUMBER_KINDS:
        return own(case([(is_null(value.copy()), num(0))], num(1)), "X28", "int")
    if k in ("date", "time", "uuid", "other"):
        dtype = sql_type(value)
        if dtype.this in ISNUMERIC_ZERO_TYPES:
            return own(case([(is_null(value.copy()), num(0))], num(0)), "X28", "int")
        binary = dtype.this in (T.BINARY, T.VARBINARY)
        rc.refuse("R25", node=node, detail="ISNUMERIC of a %s value %s" % (
            dtype.sql(dialect="tsql"), "reads the text of its bytes on SQL Server, which neither target writes"
            if binary else "raises Msg 8116 on SQL Server"))
        return None
    rc.warn("W11", rule="X28")
    if rc.oracle:
        number, money = ISNUMERIC_NUMBER, ISNUMERIC_MONEY
    else:
        number = ISNUMERIC_NUMBER.replace("[[:space:]]", r"\s")
        money = ISNUMERIC_MONEY.replace("[[:space:]]", r"\s")
    filled = regex_match(value.copy(), "[^[:space:]]" if rc.oracle else r"\S", rc)
    test = exp.or_(regex_match(value.copy(), number, rc), exp.and_(regex_match(value.copy(), money, rc), filled))
    return own(case([(test, num(1))], num(0)), "X28", "int")


# -- S: string functions --------------------------------------------------------------------------------------------

STRING_TYPES_MAX = {True: "nvarchar(4000)", False: "varchar(8000)"}


def result_text_type(node, size=None):
    """T-SQL type of a string-function result over ``node``: nvarchar when ``node`` is Unicode, max when it is max,
    else ``size`` (default the SQL Server limit 8000 / 4000)."""
    unicode = node is not None and unicode_text(node)
    length = text_size(node) if node is not None else None
    if length == "max":
        return "nvarchar(max)" if unicode else "varchar(max)"
    if isinstance(size, int):
        return ("nvarchar(%d)" if unicode else "varchar(%d)") % max(min(size, 4000 if unicode else 8000), 1)
    return STRING_TYPES_MAX[unicode]


def parser_text_cast(node):
    """True for the CAST(x AS TEXT) that the SQLGlot T-SQL parser puts around the argument of LEN, LEFT and RIGHT
    (S01, S06 drop it; X09 must leave it)."""
    return isinstance(node, exp.Cast) and node.to.this == T.TEXT and node.arg_key == "this" \
        and isinstance(node.parent, (exp.Length, exp.Left, exp.Right))


def null_literal(node):
    return isinstance(node, exp.Null)


def is_literal(node):
    """A literal value (string, number, NULL): its NULL test is known at translation time."""
    return str_literal(node) or number_value(node) is not None or null_literal(node)


def upper_of(node):
    """``UPPER(node)``; a literal without letters stays as it is (S03)."""
    text = literal_text(node)
    if text is not None and not has_letters(text):
        return node
    return fn("UPPER", node)


def literal_int(node):
    """The value of an integer literal (also ``-n``), else None."""
    value = number_value(node)
    if value is None or value != value.to_integral_value():
        return None
    return int(value)


def raw_tree(node):
    """Mark every node of a subtree that a rule built from nothing (dual, LEVEL, aliases) as made; returns it."""
    for item in node.walk():
        item.meta["tsql_raw"] = True
    return node


def ident(name):
    node = exp.Identifier(this=name, quoted=False)
    node.meta["tsql_raw"] = True
    return node


def dual():
    return raw_tree(exp.Table(this=exp.Identifier(this="dual", quoted=False)))


def level():
    return own(exp.Var(this="LEVEL"), "S00", "int")


def substr(node, start, length=None, rc=None):
    """Oracle ``SUBSTR(s, start[, length])``; PostgreSQL ``SUBSTRING(s FROM start [FOR length])``."""
    if rc is not None and rc.postgres:
        return exp.Substring(this=node, start=start, length=length)
    return fn("SUBSTR", node, start, length)


# -- S01 LEN, S02 DATALENGTH -----------------------------------------------------------------------------------------

def s01_len(node, rc):
    """S01: LEN(x) ignores trailing spaces (SQLGlot writes LENGTH(CAST(x AS CLOB)): ORA-00932). Oracle ``CASE WHEN x
    IS NULL THEN NULL ELSE NVL(LENGTH(RTRIM(x, ' ')), 0) END`` (also for a CLOB: FUNCS-01 len_clob), PostgreSQL
    ``LENGTH(RTRIM(CAST(x AS TEXT), ' '))``; a non-text x through X10. Literals fold (``LEN('abc  ')`` = 3, ``LEN('')``
    = 0, ``LEN(NULL)`` is NULL)."""
    if made(node):
        return None
    arg = unwrap_text_cast(node.this)
    if null_literal(arg):
        return typed_null(rc, "int")
    text = literal_text(arg)
    if text is not None:
        kept = text.rstrip(" ")
        return own(num(len(kept.encode("utf-16-le")) // 2 if unicode_text(arg) else len(kept)), "S01", "int")
    if kind_of(arg) == "int" and literal_int(arg) is not None:
        return own(num(len(str(literal_int(arg)))), "S01", "int")
    unicode = unicode_text(arg)
    arg = text_arg(arg, rc, "S01")
    if rc.oracle:
        length = fn("NVL", utf16_units(fn("RTRIM", arg.copy(), lit(" ")), rc) if unicode else
                    fn("LENGTH", fn("RTRIM", arg.copy(), lit(" "))), num(0))
        new = case([(is_null(arg), exp.Null())], length)
    else:
        trimmed = fn("RTRIM", exp.Cast(this=arg, to=exp.DataType.build("TEXT", dialect="postgres")), lit(" "))
        new = utf16_units(trimmed, rc) if unicode else fn("LENGTH", trimmed)
    return own(new, "S01", "int", strict=True)


NATIONAL_TYPES = ("NVARCHAR2", "NCHAR", "NCLOB")
CHAR_TYPES = ("VARCHAR2", "VARCHAR", "CHAR", "CLOB")
CHARSET_KEEPING = ("UPPER", "LOWER", "TRIM", "LTRIM", "RTRIM", "SUBSTR", "SUBSTRING", "REPLACE", "LPAD", "RPAD",
                   "NVL")


def _oracle_charset(node, rc):
    """The character set of an Oracle text value of the final tree: "N" (NVARCHAR2, NCHAR, NCLOB: a catalogue
    column of such a type, a CAST to it, TO_NCHAR, an N'' literal), "C" (VARCHAR2, CHAR, CLOB, a text literal,
    TO_CHAR), or None (not a text, a NULL, or not known: a derived column)."""
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.National):
        return "N"
    if isinstance(node, exp.Literal):
        return "C" if node.is_string else None
    if isinstance(node, exp.Column):
        info = rc.column(node)
        target = (info.target_type or "").upper() if info is not None else ""
        return "N" if target.startswith(NATIONAL_TYPES) else "C" if target.startswith(CHAR_TYPES) else None
    if isinstance(node, exp.Cast):
        target = node.to.sql(dialect="oracle").upper() if node.to is not None else ""
        return "N" if target.startswith(NATIONAL_TYPES) else "C" if target.startswith(CHAR_TYPES) else None
    if isinstance(node, (exp.DPipe, exp.Concat, exp.Case, exp.Coalesce, exp.If)):
        found = {_oracle_charset(c, rc) for c in _result_branches(node) or node.iter_expressions()}
        return "N" if "N" in found else "C" if "C" in found else None
    name = (node.name if isinstance(node, exp.Anonymous) else node.sql_name() if isinstance(node, exp.Func)
            else "").upper()
    if name in ("TO_NCHAR", "TO_NCLOB"):
        return "N"
    if name in ("TO_CHAR", "TO_CLOB"):
        return "C"
    if isinstance(node, exp.Func) and name in CHARSET_KEEPING:
        first = node.this if node.args.get("this") is not None else next(iter(node.iter_expressions()), None)
        return _oracle_charset(first, rc) if first is not None else None
    return None


def _result_branches(node):
    """The result values of a CASE, COALESCE (NVL), IIF, GREATEST or LEAST node, or None for another node."""
    if isinstance(node, exp.Case):
        return [i.args.get("true") for i in node.args.get("ifs") or ()] + [node.args.get("default")]
    if isinstance(node, exp.If):
        return [node.args.get("true"), node.args.get("false")]
    if isinstance(node, (exp.Coalesce, exp.Greatest, exp.Least)):
        return [node.this] + list(node.expressions)
    return None


def _set_columns(node):
    """The select items of each operand of the set operation ``node`` (its leaf SELECTs), or None."""
    selects, stack = [], [node]
    while stack:
        item = stack.pop()
        while isinstance(item, exp.Subquery):
            item = item.this
        if isinstance(item, exp.SetOperation):
            stack.extend([item.right, item.this])
        elif isinstance(item, exp.Select):
            selects.append(item)
        else:
            return None
    return [list(select.expressions) for select in selects]


def x09_national_results(root, rc):
    """X09 on Oracle: an nvarchar value is a VARCHAR2 on Oracle (many catalogues have no NVARCHAR2 column), but a result
    of CASE, COALESCE, IIF, GREATEST, LEAST or a set operation that mixes an NVARCHAR2, NCHAR or NCLOB value with a
    VARCHAR2, CHAR or text literal raises ORA-12704 (character set mismatch; COALESCE(n, CAST(N'fallback' AS
    nvarchar(10))) of an NVARCHAR2 column, measured on XE): there each value of the other character set is
    ``TO_NCHAR(value)`` (``_oracle_charset``)."""
    changed = False
    for node in list(root.find_all(exp.Case, exp.If, exp.Coalesce, exp.Greatest, exp.Least, exp.SetOperation)):
        if isinstance(node, exp.SetOperation):
            if isinstance(node.parent, exp.SetOperation):
                continue
            rows = _set_columns(node)
            if not rows or len({len(r) for r in rows}) != 1:
                continue
            groups = [[(row[i].this if isinstance(row[i], exp.Alias) else row[i]) for row in rows]
                      for i in range(len(rows[0]))]
        else:
            groups = [_result_branches(node)]
        for values in groups:
            sets = [_oracle_charset(v, rc) if v is not None else None for v in values]
            if "N" not in sets or "C" not in sets:
                continue
            for value, charset in zip(values, sets):
                if charset == "C":
                    value.replace(own(fn("TO_NCHAR", value.copy()), "X09", "nvarchar(4000)", strict=True))
                    changed = True
    if changed:
        rc.applied("X09")
    return None


def utf16_units(value, rc):
    """The UTF-16 code units of the text ``value``, which SQL Server's LEN and DATALENGTH count in an nvarchar value
   : Oracle ``LENGTH2`` (UCS-2 code units, measured on XE: 3 for 'a' and an emoji, NULL for NULL),
    PostgreSQL ``LENGTH(v) + LENGTH(REGEXP_REPLACE(v, '[\\u0001-\\uffff]', '', 'g'))`` (the characters past U+FFFF
    count twice). Oracle LENGTH2 does not take a LOB (ORA-00932 on a CLOB column: funcs len_clob): a max or text
    value or a CLOB column keeps LENGTH (known difference: a character past U+FFFF in a LOB counts once)."""
    if rc.oracle:
        return fn("LENGTH" if _oracle_lob(value, rc) else "LENGTH2", value)
    beyond = fn("REGEXP_REPLACE", value.copy(), lit("[\\u0001-\\uffff]"), lit(""), lit("g"))
    return exp.Add(this=fn("LENGTH", value), expression=fn("LENGTH", beyond))


def _oracle_lob(value, rc):
    """True for a text value that is a LOB on Oracle: a part of it of a max or text type, TO_CLOB or TO_NCLOB, or a
    CLOB or NCLOB column."""
    for node in value.walk():
        dtype = sql_type(node)
        if dtype is not None and dtype.this in TEXT_TYPES and (dtype.this == T.TEXT or text_length(dtype) == "max"):
            return True
        if isinstance(node, exp.Anonymous) and (node.name or "").upper() in ("TO_CLOB", "TO_NCLOB"):
            return True
        if isinstance(node, exp.Column) and is_clob(node, rc):
            return True
    return False


def _datalength_fixed(dtype):
    """S02: the storage size of a fixed-size T-SQL type, or None."""
    k = dtype.this
    if k in DATALENGTH_FIXED:
        return DATALENGTH_FIXED[k]
    if k in FLOAT_TYPES:
        params = [p for p in type_params(dtype) if isinstance(p, int)]
        return 4 if params and params[0] <= 24 else 8
    if k == T.DECIMAL:
        p = ps_of(dtype)[0]
        return 5 if p <= 9 else 9 if p <= 19 else 13 if p <= 28 else 17
    if k == T.DATETIME2:
        params = [p for p in type_params(dtype) if isinstance(p, int)]
        n = params[0] if params else 7
        return 6 if n < 3 else 7 if n < 5 else 8
    if k == T.TIME:
        params = [p for p in type_params(dtype) if isinstance(p, int)]
        n = params[0] if params else 7
        return 3 if n < 3 else 4 if n < 5 else 5
    return None


def s02_datalength(node, rc):
    """S02: DATALENGTH(x) (not translated by SQLGlot): varchar ``LENGTH(x)``, nvarchar 2 * its UTF-16 code units
    (``utf16_units``), char(n) and
    the fixed-size types ``CASE WHEN x IS NULL THEN NULL ELSE k END`` (int 4, bigint 8, smallint 2, tinyint 1, bit 1,
    float 8, real 4, money 8, datetime 8, date 3, uniqueidentifier 16, decimal 5/9/13/17 by precision). Literals fold
    (``'abc  '`` = 5, ``N'abc'`` = 6, ``''`` = 0). An unknown type stays DATALENGTH (the target refuses it)."""
    if made(node) or tsql_name(node) != "DATALENGTH" or len(node.expressions) != 1:
        return None
    arg = node.expressions[0]
    if null_literal(arg):
        return typed_null(rc, "int")
    text = literal_text(arg)
    if text is not None:
        if unicode_text(arg):
            return own(num(len(text.encode("utf-16-le")) if text else 0), "S02", "int")
        return own(num(len(text)), "S02", "int")
    dtype = sql_type(arg)
    if dtype is None:
        return None
    if kind(dtype) == "text":
        length = text_length(dtype)
        unicode = dtype.this in UNICODE_TYPES
        if dtype.this in (T.CHAR, T.NCHAR) and isinstance(length, int):
            size = length * (2 if unicode else 1)
            return own(case([(is_null(arg), exp.Null())], num(size)), "S02", "int", strict=True)
        measured = fn("LENGTH", arg)
        if unicode:
            measured = exp.Mul(this=num(2), expression=paren(utf16_units(arg, rc)))
        return own(measured, "S02", "int", strict=True)
    size = _datalength_fixed(dtype)
    if size is None:
        return None
    if number_value(arg) is not None:
        return own(num(size), "S02", "int")
    return own(case([(is_null(arg), exp.Null())], num(size)), "S02", "int", strict=True)


# -- S03 CHARINDEX, S04 PATINDEX -------------------------------------------------------------------------------------

def s03_charindex(node, rc):
    """S03: CHARINDEX(sub, s [, start]) is case-insensitive, a start <= 0 means 1 and ``CHARINDEX('', s)`` is 0.
    Oracle ``INSTR(UPPER(s), UPPER(sub) [, GREATEST(start, 1)])``; PostgreSQL ``POSITION(UPPER(sub) IN UPPER(s))``,
    with a start ``CASE WHEN POSITION(.. IN UPPER(SUBSTRING(s FROM g))) = 0 THEN 0 ELSE that + g - 1 END``, ``g =
    CASE WHEN start < 1 THEN 1 ELSE start END`` (PostgreSQL GREATEST skips a NULL start, which gave a position where
    SQL Server gives NULL); a non-literal sub adds ``WHEN sub = '' THEN 0``. No UPPER for a literal without letters."""
    if made(node):
        return None
    s, sub, start = node.this, node.args.get("substr"), node.args.get("position")
    if s is None or sub is None:
        return None
    if any(null_literal(a) for a in (s, sub, start) if a is not None):
        return typed_null(rc, "int")
    if literal_text(sub) == "":
        if is_literal(s):
            return own(num(0), "S03", "int")
        return own(case([(is_null(s), exp.Null())], num(0)), "S03", "int")
    wide = max_input(node)
    s = text_arg(s, rc, "S03")
    sub = text_arg(sub, rc, "S03")
    first = literal_int(start) if start is not None else None
    if start is None or (first is not None and first <= 1):
        g = None
    elif first is not None:
        g = num(first)
    elif rc.oracle:
        g = fn("GREATEST", start, num(1))
    elif wide and getattr(sql_type(start), "this", None) == T.BIGINT:
        g = pg_int_clamp(start, low=1)
    else:
        g = case([(compare(exp.LT, start.copy(), num(1)), num(1))], start)
    if rc.oracle:
        new = fn("INSTR", upper_of(s), upper_of(sub), g)
        return own(new, "S03", "int", strict=True)
    if g is None:
        new = exp.StrPosition(this=upper_of(s), substr=upper_of(sub))
    else:
        def position():
            return exp.StrPosition(this=upper_of(exp.Substring(this=s.copy(), start=g.copy())),
                                   substr=upper_of(sub.copy()))
        new = case([(compare(exp.EQ, position(), num(0)), num(0))],
                   exp.Sub(this=exp.Add(this=position(), expression=g.copy()), expression=num(1)))
    if literal_text(sub) is None:
        new = case([(compare(exp.EQ, sub.copy(), lit("")), num(0))], new)
    return own(new, "S03", "int", strict=True)


def like_to_regex(pattern, rc):
    """S04: a T-SQL LIKE pattern as a regular expression (FUNCS-04): ``%`` -> ``.*``, ``_`` -> ``.``, ``[..]`` and
    ``[^..]`` kept (``a-z`` widened with ``à-öø-ÿ``, a backslash doubled on PostgreSQL), metacharacters escaped,
    ``^`` without a leading ``%``, `` *$`` without a trailing ``%`` (LIKE ignores the trailing blanks of the
    expression)."""
    lead = pattern.startswith("%")
    trail = pattern.endswith("%")
    body = pattern.strip("%")
    out = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "%":
            out.append(".*")
        elif ch == "_":
            out.append(".")
        elif ch == "[":
            close = body.find("]", i + 2 if i + 1 < len(body) and body[i + 1] == "]" else i + 1)
            if close < 0:
                out.append("\\[")
            else:
                inner = body[i + 1:close]
                negated = inner.startswith("^")
                if negated:
                    inner = inner[1:]
                if rc.postgres:
                    inner = inner.replace("\\", "\\\\")
                inner = inner.replace("a-z", "a-zà-öø-ÿ")
                out.append("[" + ("^" if negated else "") + inner + "]")
                i = close
        elif ch in REGEX_META:
            out.append("\\" + ch)
        else:
            out.append(ch)
        i += 1
    regex = "".join(out)
    if not lead:
        regex = "^" + regex
    if not trail:
        regex += " *$"
    return regex


def s04_patindex(node, rc):
    """S04: PATINDEX('%pat%', s) with a literal pattern (else R37): Oracle ``REGEXP_INSTR(s, rx, 1, 1, 0, 'in')``,
    PostgreSQL ``REGEXP_INSTR(s, rx, 1, 1, 0, 'i')``; rx is the LIKE pattern converted at translation time."""
    if made(node) or tsql_name(node) != "PATINDEX" or len(node.expressions) != 2:
        return None
    pattern, s = node.expressions
    if null_literal(pattern) or null_literal(s):
        return typed_null(rc, "int")
    text = literal_text(pattern)
    if text is None:
        rc.refuse("R37", node=node)
        return None
    s = text_arg(s, rc, "S04")
    flags = "in" if rc.oracle else "i"
    new = fn("REGEXP_INSTR", s, lit(like_to_regex(text, rc)), num(1), num(1), num(0), lit(flags))
    return own(new, "S04", "int", strict=True)


# -- S05 SUBSTRING, S06 LEFT / RIGHT ---------------------------------------------------------------------------------

def pg_int_count(node, rc, wide=False):
    """A count or position argument as PostgreSQL reads it: LEFT, RIGHT, REPEAT and SUBSTRING take integer there
    (``left(text, bigint)`` does not exist), while SQL Server converts a bigint or decimal count. A value that is not
    an integer literal or an int / smallint / tinyint / bit value gets ``CAST(.. AS INT)``. SQL Server truncates a
    decimal or float count (``LEFT(s, 2.7)`` is 2 characters, measured on SQL Server 2022) and rounds a money count,
    as its conversion to int does; the PostgreSQL CAST rounds: a decimal or float count is ``CAST(TRUNC(x) AS
    INT)``. ``wide``: the bigint count of a max input (``max_input``) is held in the int range (``pg_int_clamp``):
    a text holds fewer characters than that range, so a count past it reads as the end of the range."""
    if not rc.postgres or node is None or literal_int(node) is not None or null_literal(node):
        return node
    dtype = sql_type(node)
    if dtype is not None and dtype.this in (T.INT, T.SMALLINT, T.TINYINT, T.UTINYINT):
        return node
    if wide and dtype is not None and dtype.this == T.BIGINT:
        return pg_int_clamp(node)
    if kind(dtype) in ("decimal", "float"):
        node = fn("TRUNC", node)
    return own(exp.Cast(this=node, to=exp.DataType.build("INT")), "S06", "int", strict=True)


INT_MAX, INT_MIN = 2 ** 31 - 1, -2 ** 31


def pg_int_clamp(node, low=INT_MIN):
    """PostgreSQL: the bigint ``node`` held in ``low`` .. 2147483647 as an integer, ``CAST(CASE WHEN n > 2147483647
    THEN 2147483647 WHEN n < low THEN low ELSE n END AS INT)``; NULL stays NULL. The CHARINDEX start and the
    SUBSTRING start of a max input have ``low`` 1 (a start below 1 is 1 there)."""
    bound = case([(compare(exp.GT, node.copy(), num(INT_MAX)), num(INT_MAX)),
                  (compare(exp.LT, node.copy(), num(low)), num(low))], node)
    return own(exp.Cast(this=bound, to=exp.DataType.build("INT")), "S06", "int", strict=True)


def oracle_int_count(node, rc, k=None):
    """A count or position argument as SQL Server converts it to int, on Oracle: SUBSTR and RPAD truncate a decimal
    or float there, which is the SQL Server value only inside SUBSTR(s, p, n) with p and n >= 1; RIGHT and a start
    below 1 compute with it first (RIGHT(s, 2.7) gave 3 characters), and a money count rounds on SQL Server (LEFT(s,
    $2.5) is 3 characters). ``TRUNC(x)`` for decimal and float, ``ROUND(x)`` for money."""
    if not rc.oracle or node is None or literal_int(node) is not None or null_literal(node):
        return node
    k = k or kind_of(node)
    if k in ("decimal", "float"):
        return own(fn("TRUNC", node), "S06", "int", strict=True)
    if k == "money":
        return own(fn("ROUND", node), "S06", "int", strict=True)
    return node


def _negative_count(n, k=None):
    """The SQL Server condition of a length that raises Msg 536 / 537: the count after its conversion to int is
    negative. An int is negative below 0; a decimal or float count truncates (-0.5 is 0: ``n <= -1``); a money count
    rounds half away from zero (``n <= -0.5``). ``k``: the kind of the count when ``n`` is a guard around it."""
    k = k or kind_of(n)
    if k in ("decimal", "float"):
        return exp.LTE(this=paren(n.copy()), expression=num(-1))
    if k == "money":
        return exp.LTE(this=paren(n.copy()), expression=num(Decimal("-0.5")))
    return exp.LT(this=paren(n.copy()), expression=num(0))


def length_guard(n, rc, rule, msg):
    """S05 / S06: SQL Server raises Msg 536 (RIGHT) or 537 (LEFT, SUBSTRING) for a negative length; the targets give
    a string (PostgreSQL LEFT and RIGHT count from the other end, Oracle SUBSTR gives NULL). A literal that is
    negative after the SQL Server conversion to int is refused; a value that is not a literal gets ``CASE WHEN
    <negative> THEN <error> ELSE n END`` (``_negative_count``: -0.5 is the length 0 there), whose error is LN of zero
    (ORA-01428, PostgreSQL "cannot take logarithm of zero": the invalid-argument class of Msg 536 and 537; an Oracle
    BINARY_DOUBLE count is converted to NUMBER first, because LN(0D) is -Infinity); a NULL length stays NULL, as on
    SQL Server."""
    if n is None or null_literal(n) or n.meta_get("tsql_length_guard"):
        return n
    value = number_value(n)
    if value is not None:
        if value <= -1 or (kind_of(n) == "money" and value <= Decimal("-0.5")):
            rc.refuse("R25", node=n, detail="a negative length raises Msg %d on SQL Server (Invalid length parameter "
                                            "passed to the %s function)" % (msg, "RIGHT" if msg == 536 else
                                                                            "LEFT or SUBSTRING"))
        return n
    zero = paren(n.copy())
    if rc.oracle and kind_of(n) == "float":
        zero = exp.Cast(this=zero, to=exp.DataType.build("NUMBER", dialect="oracle"))  # LN(0D) is -Infinity
    error = fn("LN", exp.Mul(this=num(0), expression=zero))
    if rc.postgres:
        error = exp.Cast(this=error, to=exp.DataType.build("INT"))
    guard = case([(_negative_count(n), error)], n)
    guard.meta["tsql_length_guard"] = True
    return own(guard, rule, (sql_type(n) or build_type("int")).sql(dialect="tsql"))


def substring_arg_types(node, rc):
    """S05: SQL Server raises Msg 8116 for a float or money start or length of SUBSTRING ("Argument data type float
    is invalid for argument 2 of substring function", measured on SQL Server 2022; LEFT, RIGHT, REPLICATE and SPACE
    take them); the targets would give a text: R25."""
    for position, key in ((2, "start"), (3, "length")):
        value = node.args.get(key)
        k = kind_of(value) if value is not None else None
        if k in ("float", "money"):
            rc.refuse("R25", node=node, detail="a %s argument %d of SUBSTRING raises Msg 8116 on SQL Server (CAST it to "
                                               "int)" % (k, position))


def s05_pg_int_counts(node, rc):
    """S05 (PostgreSQL): the start and length of SUBSTRING as integers (``pg_int_count``); a negative length raises
    (``length_guard``)."""
    if made(node):
        return None
    substring_arg_types(node, rc)
    changed = False
    length = node.args.get("length")
    guarded = length_guard(length, rc, "S05", 537)
    if guarded is not length:
        node.set("length", guarded)
        changed = True
    if _pg_wide_substring(node):
        rc.applied("S05")
        return None
    for key in ("start", "length"):
        value = node.args.get(key)
        new = pg_int_count(value, rc)
        if new is not value:
            node.set(key, new)
            changed = True
    if changed:
        rc.applied("S05")
    return None


def _pg_wide_substring(node):
    """S05 (PostgreSQL), a max input with a bigint start or length (``max_input``): SQL Server returns the positions
    start .. start + length - 1 inside the text; PostgreSQL substring takes integers. The start becomes ``a0 = CASE
    WHEN start < 1 THEN 1 ELSE start END`` and the length the rest of that range, ``start + length - a0`` (in numeric),
    both held in the int range (``pg_int_clamp``, the start at least 1): SUBSTRING(s, -2147483649, 2147483652) is
    'ab'. A literal start of 1 .. 2147483647 keeps its place."""
    start, length = node.args.get("start"), node.args.get("length")
    if start is None or length is None or null_literal(start) or null_literal(length) or not max_input(node):
        return False
    if not any(getattr(sql_type(v), "this", None) == T.BIGINT for v in (start, length)):
        return False
    first = literal_int(start)
    if first is not None and 1 <= first <= INT_MAX:
        node.set("length", _pg_count(length))
        return True
    a0 = case([(compare(exp.LT, start.copy(), num(1)), num(1))], start.copy())
    end = exp.Add(this=exp.Cast(this=paren(start.copy()), to=exp.DataType.build("NUMERIC")), expression=paren(length))
    rest = exp.Sub(this=paren(end), expression=paren(a0.copy()))
    node.set("start", pg_int_clamp(start, low=1))
    node.set("length", pg_int_clamp(rest, low=0))
    return True


def _pg_count(node):
    """The length of ``_pg_wide_substring`` after a literal start: an int value stays, a bigint one is held in the
    int range."""
    if literal_int(node) is not None or getattr(sql_type(node), "this", None) != T.BIGINT:
        return node
    return pg_int_clamp(node)


def s05_substring(node, rc):
    """S05 (Oracle): SUBSTRING(s, start, len) with start <= 0 returns only the positions start .. start+len-1 inside
    the string (Oracle SUBSTR treats 0 as 1 and counts a negative start from the end): ``SUBSTR(s, GREATEST(start, 1),
    len + LEAST(start, 1) - 1)``; a literal start >= 1 needs no change. PostgreSQL SUBSTRING FROM/FOR has the SQL
    Server rule."""
    if made(node):
        return None
    substring_arg_types(node, rc)
    start, length = node.args.get("start"), node.args.get("length")
    if start is None or length is None:
        return None
    guarded = length_guard(length, rc, "S05", 537)
    if guarded is not length:
        node.set("length", guarded)
        length = guarded
        rc.applied("S05")
    first = literal_int(start)
    if first is not None and first >= 1:
        return None
    if null_literal(start):
        return None
    s = text_arg(node.this, rc, "S05")
    start, length = oracle_int_count(start, rc), oracle_int_count(length, rc)
    fixed = fn("GREATEST", start.copy(), num(1))
    count = exp.Sub(this=exp.Add(this=paren(length), expression=fn("LEAST", start, num(1))), expression=num(1))
    return own(fn("SUBSTR", s, fixed, count), "S05", result_text_type(node.this), strict=True)


def s06_left_right(node, rc):
    """S06: LEFT(s, n) / RIGHT(s, n). Oracle has neither (and SQLGlot casts to CLOB): ``SUBSTR(s, 1, n)``, ``SUBSTR(s,
    GREATEST(LENGTH(s) - n + 1, 1))``. PostgreSQL LEFT/RIGHT are right for n >= 0; a negative n raises on SQL Server
    (``length_guard``); a non-text s goes through X10 on both."""
    if made(node):
        return None
    s, n = unwrap_text_cast(node.this), node.expression
    size = literal_int(n)
    tsql = result_text_type(s, size if size is not None and size >= 0 else None)
    wide = max_input(node)
    n = length_guard(n, rc, "S06", 536 if isinstance(node, exp.Right) else 537)
    if rc.postgres:
        count = pg_int_count(n, rc, wide=wide)
        if kind_of(s) in ("text", "null", "int", "decimal", None):
            if count is not node.expression:
                node.set("expression", count)
                rc.applied("S06")
            return None
        new = node.__class__(this=text_arg(s, rc, "S06"), expression=count)
        return own(new, "S06", tsql, strict=True)
    s = text_arg(s, rc, "S06")
    n = oracle_int_count(n, rc)
    if isinstance(node, exp.Left):
        new = fn("SUBSTR", s, num(1), n)
    else:
        start = exp.Add(this=exp.Sub(this=fn("LENGTH", s.copy()), expression=paren(n)), expression=num(1))
        new = fn("SUBSTR", s, fn("GREATEST", start, num(1)))
    return own(new, "S06", tsql, strict=True)


# -- S07 REPLACE, S08 STUFF and the S14 FOR XML idiom ----------------------------------------------------------------

O_REGEX_ESCAPE = "([].^$*+?(){}|\\[])"
P_REGEX_ESCAPE = "([]\\[\\\\.^$*+?(){}|])"


def runtime_escape(node, rc):
    """A regular expression that matches the text of ``node`` (a column): its metacharacters escaped at run time."""
    if rc.oracle:
        return fn("REGEXP_REPLACE", node, lit(O_REGEX_ESCAPE), lit("\\\\\\1"))
    return fn("REGEXP_REPLACE", node, lit(P_REGEX_ESCAPE), lit("\\\\\\1"), lit("g"))


def replacement_text(node):
    """The replacement of REGEXP_REPLACE: a backslash is doubled (a literal at translation time)."""
    text = literal_text(node)
    if text is not None:
        return lit(text.replace("\\", "\\\\"))
    return fn("REPLACE", node, lit("\\"), lit("\\\\"))


def s07_replace(node, rc):
    """S07: REPLACE(s, pat, rep) is case-insensitive and NULL when the pattern or the replacement is NULL. A literal
    pattern with letters: ``REGEXP_REPLACE(s, escaped, rep, 1, 0, 'i')`` (PostgreSQL ``'gi'``); without letters
    REPLACE; a column pattern: the escape at run time inside ``CASE WHEN pat IS NULL OR rep IS NULL THEN NULL ..``
    (PostgreSQL ``CASE WHEN pat = '' THEN s ..``). A NULL literal argument folds to NULL, a ``''`` pattern to s."""
    if made(node):
        return None
    s, pattern, replacement = node.this, node.args.get("expression"), node.args.get("replacement")
    if pattern is None or replacement is None:
        return None
    tsql = result_text_type(s)
    if any(null_literal(a) for a in (s, pattern, replacement)):
        return typed_null(rc, tsql)
    s = text_arg(s, rc, "S07")
    text = literal_text(pattern)
    if text == "":
        return s if s is node.this else own(s, "S07", tsql)
    rep_text = literal_text(replacement)
    if text is not None:
        if not has_letters(text):
            new = fn("REPLACE", s, pattern, replacement)
        elif rc.oracle:
            new = fn("REGEXP_REPLACE", s, lit(re_escape(text)), replacement_text(replacement), num(1), num(0),
                     lit("i"))
        else:
            new = fn("REGEXP_REPLACE", s, lit(re_escape(text)), replacement_text(replacement), lit("gi"))
        if rc.oracle and rep_text is None:
            new = case([(is_null(replacement.copy()), exp.Null())], new)
        return own(new, "S07", tsql, strict=True)
    if rc.oracle:
        body = fn("REGEXP_REPLACE", s, runtime_escape(pattern.copy(), rc), replacement_text(replacement), num(1),
                  num(0), lit("i"))
        nulls = [is_null(pattern.copy())] + ([] if rep_text is not None else [is_null(replacement.copy())])
        new = case([(any_of(nulls), exp.Null())], body)
    else:
        body = fn("REGEXP_REPLACE", s.copy(), runtime_escape(pattern.copy(), rc), replacement_text(replacement),
                  lit("gi"))
        new = case([(compare(exp.EQ, pattern.copy(), lit("")), s)], body)
    return own(new, "S07", tsql, strict=True)


XML_VALUE = "TSQL_XML_VALUE"


def s14_prepass_xml_value(text, tokens, rc):
    """S14 pre-pass: ``(SELECT .. FOR XML PATH(''), TYPE).value('.', 'nvarchar(max)')`` -> ``TSQL_XML_VALUE((SELECT ..
    FOR XML PATH(''), TYPE), '.', 'nvarchar(max)')``. SQLGlot reads ``(..).value(..)`` as a method call and turns
    every column of the subquery into a bare identifier (no types, no catalogue names); the wrapper keeps the
    subquery as it is. Only a parenthesised group with FOR XML is changed."""
    edits = []
    for i in range(len(tokens) - 3):
        close, dot, name, open_ = tokens[i:i + 4]
        if close.token_type != TokenType.R_PAREN or dot.token_type != TokenType.DOT \
                or name.text.lower() != "value" or open_.token_type != TokenType.L_PAREN:
            continue
        depth, start = 0, None
        for j in range(i, -1, -1):
            if tokens[j].token_type == TokenType.R_PAREN:
                depth += 1
            elif tokens[j].token_type == TokenType.L_PAREN:
                depth -= 1
                if depth == 0:
                    start = j
                    break
        if start is None:
            continue
        words = [t.text.upper() for t in tokens[start:i]]
        if not any(a == "FOR" and b == "XML" for a, b in zip(words, words[1:])):
            continue
        edits.append((tokens[start].start, tokens[start].start, XML_VALUE + "("))
        edits.append((dot.start, open_.end + 1, ", "))
    return edits


def for_xml_source(node):
    """(subquery, entities) of the S14 idiom argument of STUFF: ``(SELECT .. FOR XML PATH(''))`` (also with ``, TYPE``:
    the xml converts to text with its entities) or ``TSQL_XML_VALUE((SELECT .. FOR XML PATH(''), TYPE), '.', ..)``
    from the pre-pass (``.value`` gives the plain text: no entities); else None."""
    subquery, entities = node, True
    if isinstance(node, exp.Anonymous) and (node.name or "").upper() == XML_VALUE and node.expressions:
        subquery, entities = node.expressions[0], False
    if not isinstance(subquery, exp.Subquery) or not isinstance(subquery.this, exp.Select):
        return None
    select = subquery.this
    for_ = select.args.get("for_")
    if for_ is None or len(select.expressions) != 1 or isinstance(select.expressions[0], exp.Alias):
        return None
    text = " ".join(i.sql(dialect="tsql").upper() for i in (for_ if isinstance(for_, list) else [for_]))
    if "XML" not in text or "PATH('')" not in text.replace(" ", ""):
        return None
    if not entities and "TYPE" not in text.split():
        return None
    return subquery, entities


def xml_entities(value):
    """``REPLACE(REPLACE(REPLACE(v, '&', '&amp;'), '<', '&lt;'), '>', '&gt;')``: the text FOR XML writes."""
    for char, entity in (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;")):
        value = fn("REPLACE", value, lit(char), lit(entity))
    return value


def aggregate_text(value, separator, order, rc):
    """Oracle ``LISTAGG(value, sep) WITHIN GROUP (ORDER BY order | NULL)``; PostgreSQL ``STRING_AGG(value, sep ORDER
    BY order)`` (S14). ``order`` is a list of ``exp.Ordered`` or None."""
    if rc.oracle:
        rc.warn("W16", rule="S14")
        items = order or [exp.Ordered(this=exp.Null())]
        return exp.WithinGroup(this=fn("LISTAGG", value, separator), expression=exp.Order(expressions=items))
    if order:
        value = exp.Order(this=value, expressions=order)
    return exp.GroupConcat(this=value, separator=separator)


FOR_XML_REFUSED = ("distinct", "limit", "group", "having", "qualify", "offset", "fetch")


def s14_stuff_idiom(node, rc):
    """S14: the FOR XML idiom inside STUFF (``s14_for_xml``); None for any other STUFF (S08). DISTINCT, TOP, GROUP
    BY, HAVING or OFFSET in the subquery, or ORDER BY a position other than 1, is R31: LISTAGG / STRING_AGG would
    aggregate before these clauses, so the list would be wrong."""
    if made(node):
        return None
    source = for_xml_source(node.this)
    if source is None:
        return None
    select = source[0].this
    order = select.args.get("order")
    positions = [literal_int(o.this) for o in (order.expressions if order is not None else [])
                 if isinstance(o.this, exp.Literal) and not o.this.is_string]
    if any(select.args.get(key) for key in FOR_XML_REFUSED) or any(p != 1 for p in positions):
        rc.refuse("R31", node=node)
        return None
    item = select.expressions[0]
    while isinstance(item, exp.Paren):
        item = item.this
    if isinstance(item, exp.Column) and source[1]:
        # a bare column is a named column for FOR XML: SQL Server writes <s>a</s><s>b</s> (the .value('.') form
        # reads the text without the tags, as the idiom)
        rc.refuse("R31", node=node)
        return None
    return s14_for_xml(node, rc, source[0], source[1])


def s14_for_xml(node, rc, source, entities):
    """S14: ``STUFF((SELECT sep + x .. FOR XML PATH('')), 1, k, '')``: Oracle ``SUBSTR((SELECT LISTAGG(ent(x), '')
    WITHIN GROUP (ORDER BY ..) FROM ..), k + 1)``, PostgreSQL ``SUBSTRING((SELECT STRING_AGG(ent(x), '' ORDER BY ..)
    FROM ..) FROM k + 1)``; ``ent`` writes the &amp; &lt; &gt; entities of FOR XML (W22), the TYPE form has none."""
    select = source.this
    value = select.expressions[0]
    order = select.args.get("order")
    items = [o for o in order.expressions] if order is not None else None
    for item in items or ():
        if isinstance(item.this, exp.Literal) and not item.this.is_string:
            item.set("this", value.copy())  # ORDER BY 1: the one column of the subquery
    select.set("order", None)
    select.set("for_", None)
    value.pop()
    value = to_text(value, rc) or value
    if entities:
        value = xml_entities(value)
        rc.warn("W22", rule="S14")
    select.set("expressions", [own(aggregate_text(value, lit(""), items, rc), "S14", "nvarchar(max)")])
    aggregated = own(exp.Subquery(this=select), "S14", "nvarchar(max)")
    start, length, insert = node.args.get("start"), node.args.get("length"), node.args.get("expression")
    k = literal_int(length)
    if literal_int(start) == 1 and literal_text(insert) == "" and k is not None and k >= 0:
        return own(substr(aggregated, num(k + 1), rc=rc), "S14", "nvarchar(max)")
    rc.applied("S08")
    return stuff_generic(aggregated, start, length, insert, rc)


def stuff_generic(s, start, length, insert, rc, wide=False):
    """S08 body: NULL when start < 1, start > LENGTH(s) or len < 0; a NULL r deletes. PostgreSQL OVERLAY adds the
    start and the length as integers ("integer out of range" for STUFF('abc', 2, 2147483647, 'x'), which is 'ax' on
    SQL Server, measured): the length is held at LENGTH(s) (a longer one deletes the same rest); ``wide``: the bigint
    start and length of a max input (``max_input``) are held in the int range (``pg_int_count``)."""
    tsql = result_text_type(s)
    first, count = literal_int(start), literal_int(length)
    if null_literal(s) or null_literal(start) or null_literal(length) \
            or (first is not None and first < 1) or (count is not None and count < 0):
        return typed_null(rc, tsql)
    conditions = []
    if rc.oracle and not is_literal(s):
        conditions.append(is_null(s.copy()))
    if rc.oracle and first is None:
        conditions.append(is_null(start.copy()))
    if rc.oracle and count is None:
        conditions.append(is_null(length.copy()))
    if first is None:
        conditions.append(compare(exp.LT, start.copy(), num(1)))
    conditions.append(compare(exp.GT, start.copy(), fn("LENGTH", s.copy())))
    if count is None:
        conditions.append(compare(exp.LT, length.copy(), num(0)))
    if rc.oracle:
        head = fn("SUBSTR", s.copy(), num(1), num(first - 1) if first is not None else
                  exp.Sub(this=start.copy(), expression=num(1)))
        rest = num(first + count) if first is not None and count is not None else \
            exp.Add(this=paren(start.copy()), expression=paren(length.copy()))
        body = dpipe([head, insert, fn("SUBSTR", s, rest)])
    else:
        if count is None or count > 0:
            length = case([(compare(exp.GT, length.copy(), fn("LENGTH", s.copy())), fn("LENGTH", s.copy()))], length)
        body = exp.Overlay(this=s, expression=fn("COALESCE", insert, lit("")), from_=pg_int_count(start, rc, wide=wide),
                           for_=pg_int_count(length, rc, wide=wide) if count is None or count > 0 else length)
    return own(case([(any_of(conditions), exp.Null())], body), "S08", tsql)


def s08_stuff(node, rc):
    """S08: STUFF(s, start, len, r) (not translated by SQLGlot): NULL when start < 1, start > length or len < 0; a NULL
    r deletes. Oracle ``CASE WHEN .. THEN NULL ELSE SUBSTR(s, 1, start - 1) || r || SUBSTR(s, start + len) END``,
    PostgreSQL ``CASE WHEN .. THEN NULL ELSE OVERLAY(s PLACING COALESCE(r, '') FROM start FOR len) END``. The FOR XML
    idiom inside STUFF is S14 (the rule before this one)."""
    if made(node) or for_xml_source(node.this) is not None:
        return None
    wide = max_input(node)
    s = text_arg(node.this, rc, "S08")
    insert = node.args.get("expression")
    insert = text_arg(insert, rc, "S08") if insert is not None else exp.Null()
    return stuff_generic(s, node.args.get("start"), node.args.get("length"), insert, rc, wide=wide)


# -- S09 REPLICATE / SPACE, S10 REVERSE, S11 TRIM sets -----------------------------------------------------------------

def s09_replicate(node, rc):
    """S09: REPLICATE(s, n), SPACE(n). Oracle ``REGEXP_REPLACE(RPAD('x', n, 'x'), 'x', REPLACE(s, '\\', '\\\\'))``
    (RPAD of s counts display width: wrong for CJK), ``SPACE(n)`` ``RPAD(' ', n)``; PostgreSQL ``CASE WHEN n < 0 THEN
    NULL ELSE REPEAT(s, n) END`` (no CASE for a literal n >= 0). SQL Server cuts the result of a text that is not max
    at 8000 bytes (nvarchar: 4000 characters): PostgreSQL ``LEFT(REPEAT(s, <n, at most the limit>), limit)``; Oracle
    SQL holds at most 4000 bytes and RPAD cuts there without an error, so a result longer than that raises
    (REPLICATE('x', POWER(2, 30)) gave 4000 characters where SQL Server gives 8000)."""
    if made(node):
        return None
    if isinstance(node, exp.Space):
        s, n = lit(" "), node.this
    else:
        s, n = node.this, node.args.get("times")
    if n is None:
        return None
    count = literal_int(n)
    size = len(literal_text(s) or "") * count if count is not None and literal_text(s) is not None else None
    tsql = result_text_type(s, size if size else None)
    if null_literal(s) or null_literal(n) or (count is not None and count < 0):
        return typed_null(rc, tsql)
    limit = None if text_size(s) == "max" else 4000 if unicode_text(s) else 8000
    declared = text_size(s) if isinstance(text_size(s), int) else None
    most = size if size is not None else declared * count if declared is not None and count is not None else None
    long = limit is not None and (most is None or most > (4000 if rc.oracle else limit))
    if rc.oracle and long and count is not None and size is not None:
        rc.refuse("R25", node=node, detail="the result of REPLICATE has %d characters; an Oracle text in SQL holds "
                                           "at most 4000 bytes" % size)
    s = text_arg(s, rc, "S09")
    count_kind = kind_of(n)
    if rc.oracle:
        if long:  # a result past 4000 bytes: an error, not a cut text
            unit = lit(" ") if isinstance(node, exp.Space) else s.copy()
            n = case([(compare(exp.GT, exp.Mul(this=paren(n.copy()), expression=fn("LENGTHB", unit)), num(4000)),
                       raise_overflow(n.copy(), rc))], n)
        negative = _negative_count(n, count_kind)
        n = oracle_int_count(n, rc, count_kind)
        if isinstance(node, exp.Space):
            new = fn("RPAD", lit(" "), n)
        else:
            new = fn("REGEXP_REPLACE", fn("RPAD", lit("x"), n, lit("x")), lit("x"), replacement_text(s))
        if count is None:  # n < 0 is NULL; n = 0 is '' (RPAD gives NULL, which || ignores as SQL Server's '')
            new.meta["tsql_null_when"] = [negative]
        return own(new, "S09", tsql, strict=True)
    count_int = pg_int_count(n.copy(), rc, wide=max_input(node))  # REPEAT(text, bigint) does not exist
    times = case([(compare(exp.GT, count_int.copy(), num(limit)), num(limit))], count_int) if long and count is None \
        else num(limit) if long and count > limit else count_int
    repeat = fn("REPEAT", s, times)
    if long:
        repeat = fn("LEFT", repeat, num(limit))
    if count is not None:
        return own(repeat, "S09", tsql, strict=True)
    return own(case([(_negative_count(n), exp.Null())], repeat), "S09", tsql, strict=False)


def s10_reverse(node, rc):
    """S10 (Oracle): REVERSE(s) reverses bytes on Oracle (invalid UTF-8): ``(SELECT LISTAGG(SUBSTR(s, LEVEL, 1)) WITHIN
    GROUP (ORDER BY LEVEL DESC) FROM dual CONNECT BY LEVEL <= LENGTH(s))``."""
    if made(node):
        return None
    tsql = result_text_type(node.this)
    if null_literal(node.this):
        return typed_null(rc, tsql)
    s = text_arg(node.this, rc, "S10")
    piece = fn("LISTAGG", fn("SUBSTR", s.copy(), level(), num(1)))
    ordered = exp.Ordered(this=level(), desc=True, nulls_first=True)
    select = exp.Select(expressions=[exp.WithinGroup(this=piece, expression=exp.Order(expressions=[ordered]))])
    select.set("from_", exp.From(this=dual()))
    select.set("connect", exp.Connect(connect=compare(exp.LTE, level(), fn("LENGTH", s))))
    return own(exp.Subquery(this=select), "S10", tsql, strict=True)


def both_cases(text):
    """S11: each character of a trim set in both cases (``'ab'`` -> ``'aAbB'``)."""
    out = []
    for char in text:
        for variant in (char, char.lower(), char.upper()):
            if variant not in out:
                out.append(variant)
    return "".join(out)


def s11_text_argument(node, rc):
    """S11: UPPER, LOWER, LTRIM and RTRIM convert a non-text argument to its varchar text (CONVERT style 0:
    UPPER(1.5E0) is '1.5', LTRIM(1E15) '1e+015', UPPER(1234567.0E0) '1.23457E+006', UPPER(datetime) 'JAN  1 2020
    12:00AM'), where Oracle read a BINARY_DOUBLE as '1.5E+000' and PostgreSQL had no such function for the type: the
    argument goes through X10 (``text_arg``). A type with no X10 text (time, datetimeoffset) is R25. TRIM of a
    non-text raises Msg 8116 (``static_type_errors``); LTRIM and RTRIM with a set are S11."""
    if made(node) or node.this is None:
        return None
    if isinstance(node, exp.Trim) and (node.args.get("expression") is not None
                                       or (node.text("position") or "BOTH").upper() == "BOTH"):
        return None
    k = kind_of(node.this)
    if k in ("text", "null", None):
        return None
    new = to_text(node.this, rc)
    if new is None or new is node.this:
        rc.refuse("R25", node=node, detail="%s of a %s value (SQL Server converts it to its varchar text, which the "
                                           "translator does not write for this type)" % (node.key.upper(), k))
        return None
    node.set("this", new)
    rc.applied("X10")
    return None


def s11_trim_set(node, rc):
    """S11: TRIM(chars FROM s), LTRIM(s, chars), RTRIM(s, chars), TRIM(LEADING | TRAILING | BOTH ..): the set is
    case-insensitive (both cases added: literal ``'ab'`` -> ``'aAbB'``, column ``set || UPPER(set) || LOWER(set)``).
    Oracle TRIM takes one character (ORA-30001): BOTH ``LTRIM(RTRIM(s, set), set)``, LEADING LTRIM, TRAILING RTRIM;
    PostgreSQL ``TRIM(BOTH | LEADING | TRAILING set FROM s)``. A ``''`` set folds to s, a NULL set to NULL."""
    if made(node):
        return None
    chars = node.args.get("expression")
    if chars is None:
        return None
    s = node.this
    tsql = result_text_type(s)
    if null_literal(chars) or null_literal(s):
        return typed_null(rc, tsql)
    text = literal_text(chars)
    if text == "":
        return own(text_arg(s, rc, "S11"), "S11", tsql) if kind_of(s) != "text" else s
    s = text_arg(s, rc, "S11")
    if text is not None:
        def charset():
            return lit(both_cases(text))
    else:
        def charset():
            return dpipe([chars.copy(), fn("UPPER", chars.copy()), fn("LOWER", chars.copy())])
    where = (node.args.get("position") or "BOTH")
    where = (where.name if isinstance(where, exp.Expr) else str(where)).upper()
    if rc.oracle:
        if where == "LEADING":
            new = fn("LTRIM", s, charset())
        elif where == "TRAILING":
            new = fn("RTRIM", s, charset())
        else:
            new = fn("LTRIM", fn("RTRIM", s, charset()), charset())
    else:
        new = exp.Trim(this=s, expression=charset(), position=where)
    return own(new, "S11", tsql, strict=True)


# -- S12 CONCAT, S13 CONCAT_WS, S14 STRING_AGG -----------------------------------------------------------------------

def _postgres_text_differs(node):
    """True when PostgreSQL writes the text of a value unlike SQL Server (money, float, bit, dates, uniqueidentifier,
    and a decimal expression: its numeric value keeps its own scale, not the T-SQL one): the S12, S13 and S14
    arguments that need X10 on PostgreSQL. A decimal column of a table keeps the scale of its type."""
    k = kind_of(node)
    if k == "decimal":
        if isinstance(node, exp.Literal) or (isinstance(node, exp.Column) and derived_column_type(node) is None):
            return False  # a column of a derived table or CTE is an expression there (ROUND(SUM(d), 2))
        return explicit_ps(sql_type(node))
    return k in ("money", "float", "bit", "date", "uuid")


def s12_concat(node, rc):
    """S12: CONCAT(a, b, ..). Oracle CONCAT takes 2 arguments (and SQLGlot wraps COALESCE): ``a || b || c`` (Oracle
    ``||`` ignores NULL), non-text arguments through X10; PostgreSQL CONCAT is right (it ignores NULL), only bit,
    money, float, date and uniqueidentifier arguments need X10. (CONCAT_WS is S13: ``exp.ConcatWs`` is a subclass of
    ``exp.Concat``.)"""
    if made(node) or isinstance(node, exp.ConcatWs):
        return None
    parts = list(node.expressions)
    if rc.oracle:
        texts = [text_arg(p, rc, "S12") for p in parts]
        chain = dpipe([paren(p) if isinstance(p, exp.Binary) else p for p in texts])
        return own(chain, "S12", _concat_type(texts).sql(dialect="tsql"), nonnull=True)  # a NULL part is ''
    changed = False
    for part in parts:
        if _postgres_text_differs(part) and to_text(part.copy(), rc) is not None:
            wrap_in_place(part, lambda p: text_arg(p, rc, "S12"))
            changed = True
    if changed:
        set_type(node, _concat_type(list(node.expressions)))
        rc.applied("S12")
    return None


def s13_concat_ws(node, rc):
    """S13: CONCAT_WS(sep, ..) skips NULL arguments and reads a NULL separator as ``''``. Oracle ``SUBSTR(CASE WHEN a
    IS NOT NULL THEN sep || a END || .., NVL(LENGTH(sep), 0) + 1)``; PostgreSQL ``CONCAT_WS(COALESCE(sep, ''), a, b,
    ..)`` (COALESCE only for a non-literal separator; none on the arguments)."""
    if made(node) or len(node.expressions) < 2:
        return None
    separator, args = node.expressions[0], list(node.expressions[1:])
    tsql = _concat_type(args + [separator]).sql(dialect="tsql")
    if rc.oracle:
        values = [text_arg(a, rc, "S13") for a in args if not null_literal(a)]
        if not values:
            return typed_null(rc, tsql)
        pieces = []
        for value in values:
            joined = dpipe([separator.copy(), paren(value.copy())])
            pieces.append(joined if is_literal(value) else case([(not_null(value), joined)]))
        sep_text = literal_text(separator)
        if sep_text is not None:
            skip = num(len(sep_text) + 1)
        elif null_literal(separator):
            skip = num(1)
        else:
            skip = exp.Add(this=fn("NVL", fn("LENGTH", separator.copy()), num(0)), expression=num(1))
        return own(fn("SUBSTR", dpipe(pieces), skip), "S13", tsql, nonnull=True)  # all parts NULL: ''
    if null_literal(separator):
        separator = lit("")
    elif literal_text(separator) is None:
        separator = fn("COALESCE", separator, lit(""))
    values = [text_arg(a, rc, "S13") if _postgres_text_differs(a) else a for a in args]
    return own(fn("CONCAT_WS", separator, *values), "S13", tsql)


def s14_string_agg(node, rc):
    """S14: STRING_AGG(x, sep) [WITHIN GROUP (ORDER BY ..)]: Oracle ``LISTAGG(to_text(x), sep) WITHIN GROUP (ORDER BY
    <order> or NULL)`` (W16: 4,000 bytes); PostgreSQL ``STRING_AGG(CAST(x AS TEXT), sep ORDER BY ..)`` for a non-text
    x (X10 forms for money, float, bit and dates)."""
    if made(node):
        return None
    value, order = node.this, None
    if isinstance(value, exp.Order):
        order = [o for o in value.expressions]
        value = value.this
    separator = node.args.get("separator") or lit(",")
    if rc.oracle:
        text = to_text(value, rc) or value
        if text is not value:
            rc.applied("X10")
        return own(aggregate_text(text, separator, order, rc), "S14", "nvarchar(max)")
    if kind_of(value) in ("text", "null", None):
        return None
    text = to_text(value, rc)
    if text is None or text is value:
        return None
    rc.applied("X10")
    if order is not None:
        node.this.set("this", text)
    else:
        node.set("this", text)
    set_type(node, "nvarchar(max)")
    rc.applied("S14")
    return None


# -- S15 QUOTENAME, S16 FORMAT, S17 STR ------------------------------------------------------------------------------

def s15_quotename(node, rc):
    """S15: QUOTENAME(s [, q]) with a literal q (else R38): ``CASE WHEN s IS NULL OR LENGTH(s) > 128 THEN NULL ELSE '['
    || REPLACE(s, ']', ']]') || ']' END`` (PostgreSQL: ``||`` keeps NULL, no IS NULL test); the pairs '', "", (),
    <>, {}, ``; another q gives NULL."""
    if made(node) or tsql_name(node) != "QUOTENAME" or len(node.expressions) not in (1, 2):
        return None
    s = node.expressions[0]
    quote = node.expressions[1] if len(node.expressions) == 2 else lit("[")
    text = literal_text(quote)
    if text is None and not null_literal(quote):
        rc.refuse("R38", node=node)
        return None
    if null_literal(s) or text is None or text[:1] not in QUOTE_PAIRS:
        return typed_null(rc, "nvarchar(258)")
    left, right = QUOTE_PAIRS[text[:1]]
    s = text_arg(s, rc, "S15")
    body = dpipe([lit(left), fn("REPLACE", s.copy(), lit(right), lit(right + right)), lit(right)])
    too_long = compare(exp.GT, fn("LENGTH", s.copy()), num(128))
    test = exp.or_(is_null(s), too_long) if rc.oracle and not is_literal(s) else too_long
    return own(case([(test, exp.Null())], body), "S15", "nvarchar(258)", strict=is_literal(s))  # > 128: NULL


def _format_mask(fmt):
    """S16: (kind, mask, digits) of a .NET numeric format for TO_CHAR (FUNCS-19), or None when it is not supported:
    kind "plain" (TO_CHAR(x, mask)), "trim" (RTRIM(TO_CHAR(..), '.')), "currency", "percent", "hex"."""
    text = fmt.strip()
    upper = text.upper()
    match = re.fullmatch(r"([NFDCPX])(\d{0,2})", upper)
    if match:
        code, digits = match.group(1), match.group(2)
        k = int(digits) if digits else None
        if code == "N":
            k = 2 if k is None else k
            return "plain", "FM" + GROUPED_DIGITS + ("." + "0" * k if k else ""), k
        if code == "F":
            k = 2 if k is None else k
            return "plain", "FM" + PLAIN_DIGITS + ("." + "0" * k if k else ""), k
        if code == "D":
            k = 1 if k is None else k
            return "plain", "FM" + "9" * 19 + "0" * k, k
        if code in ("C", "P"):
            k = 2 if k is None else k
            return ("currency" if code == "C" else "percent"), "FM" + GROUPED_DIGITS + ("." + "0" * k if k else ""), k
        if code == "X":
            return ("hex_lower" if text[0] == "x" else "hex"), "FM" + "X" * 16, k
    if not text or not set(text) <= set("#0,."):
        return None
    whole, _, fraction = text.partition(".")
    if "," in fraction or whole.count(".") or not whole.replace(",", ""):
        return None
    grouped = "," in whole
    zeros = whole.replace(",", "").count("0")
    if "#" in whole.replace(",", "").split("0", 1)[-1] and zeros:
        return None  # a # after a 0 in the integer part: not a .NET form this rule knows
    if grouped:
        if zeros > 1:
            return None
        base = GROUPED_DIGITS if zeros == 1 else GROUPED_DIGITS[:-1] + "9"
    else:
        base = "9" * (19 - zeros) + "0" * zeros
    if not set(fraction) <= set("#0") or ("0" in fraction and "#" in fraction.split("0")[0] and "0" in fraction[
            fraction.index("#"):]):
        return None
    required, optional = fraction.count("0"), fraction.count("#")
    if not fraction:
        return "plain", "FM" + base, 0
    mask = "FM" + base + "." + "0" * required + "9" * optional
    return ("trim" if optional and not required else "plain"), mask, required + optional


def s16_format(node, rc):
    """S16: FORMAT(number, fmt [, culture]) with the en-US culture (SQLGlot writes NUMBER_TO_STR): ``TO_CHAR(x, mask)``
    for N, F, D and the ``#,##0.00`` / ``0.##`` patterns, the C and P CASE forms, X ``TO_CHAR(x, 'FMXX..')``
    (PostgreSQL ``UPPER(TO_HEX(x))``); a float is first rounded to 15 significant digits. A culture other than en-US,
    en-GB or invariant (C and P: en-US only) is R36; E, G, R and other patterns are R36 (pattern). A date value is
    the D rules' FORMAT."""
    if made(node):
        return None
    x, fmt, culture = node.this, node.args.get("format"), node.args.get("culture")
    if kind_of(x) in ("date", "time"):
        name = literal_text(culture) if culture is not None else None
        if culture is not None and (name is None or name.strip().lower() not in FORMAT_CULTURES):
            # R36 also for a date (D18 has the same list): the D rules write English names only
            rc.refuse("R36", node=node, culture=name if name is not None else culture.sql(dialect="tsql"))
        return None
    pattern = literal_text(fmt)
    if isinstance(node, exp.TimeToStr):
        # SQLGlot reads a format with d, m, y, h or s as a date format (FORMAT(qty, 'D5')); a number value keeps the
        # .NET number format: 'D' alone was mapped to a date pattern and is mapped back here
        if kind_of(x) not in NUMERIC_KINDS or pattern is None:
            return None
        pattern = SINGLE_DATE_FORMATS.get(pattern, pattern)
    if culture is not None:
        name = literal_text(culture)
        if name is None or name.strip().lower() not in FORMAT_CULTURES:
            rc.refuse("R36", node=node, culture=name if name is not None else culture.sql(dialect="tsql"))
            return None
    if pattern is None:
        rc.refuse("R36", node=node, message=REFUSAL_VARIANTS["R36_pattern"])
        return None
    shape = _format_mask(pattern)
    if shape is None:
        rc.refuse("R36", node=node, message=REFUSAL_VARIANTS["R36_pattern"])
        return None
    form, mask, digits = shape
    if culture is not None and form in ("currency", "percent") and literal_text(culture).strip().lower() not in (
            "", "en-us"):
        rc.refuse("R36", node=node, culture=literal_text(culture))
        return None
    if null_literal(x):
        return typed_null(rc, "nvarchar(4000)")
    integral = kind_of(x) in ("int", "bit")
    if form in ("hex", "hex_lower") or re.fullmatch(r"[dD]\d{0,2}", pattern.strip()):
        if not integral and kind_of(x) in NUMERIC_KINDS:
            return typed_null(rc, "nvarchar(4000)")  # .NET D and X take integer types only: SQL Server gives NULL
    custom = not re.fullmatch(r"[NFDCPXnfdcpx]\d{0,2}", pattern.strip())
    x_type = sql_type(x)
    if kind_of(x) == "float":
        if rc.oracle:
            x = fn("TO_NUMBER", fn("TO_CHAR", x, lit("9.99999999999999EEEE")))
        else:
            x = exp.Cast(this=x, to=exp.DataType.build("NUMERIC", dialect="postgres"))
    elif kind_of(x) == "text":
        return None  # .NET FORMAT of a string: SQL Server returns the text unchanged only for some types; not modelled

    def to_char(value):
        return fn("TO_CHAR", value, lit(mask))

    if form == "plain":
        new = to_char(x)
    elif form == "trim":
        new = fn("RTRIM", to_char(x), lit("."))
    elif form == "currency":
        negative = dpipe([lit("($"), to_char(fn("ABS", x.copy())), lit(")")])
        new = case([(is_null(x.copy()), exp.Null()), (compare(exp.LT, x.copy(), num(0)), negative)],
                   dpipe([lit("$"), to_char(x.copy())]))
    elif form == "percent":
        new = case([(is_null(x.copy()), exp.Null())],
                   dpipe([to_char(exp.Mul(this=exp.Paren(this=x.copy()), expression=num(100))), lit("%")]))
    else:  # X: a negative integer is its two's complement in the width of its type (.NET), at least k digits
        width = HEX_WIDTH.get(x_type.this if x_type is not None else None, 32)
        if rc.oracle:
            unsigned = case([(compare(exp.LT, x.copy(), num(0)), exp.Add(this=x.copy(), expression=num(2 ** width)))],
                            x.copy())
            new = to_char(unsigned)
        elif width == 16:
            as_int = exp.Cast(this=x, to=exp.DataType.build("INTEGER", dialect="postgres"))
            new = fn("UPPER", fn("TO_HEX", exp.Paren(this=exp.BitwiseAnd(this=as_int, expression=num(65535)))))
        elif width == 8:
            new = fn("UPPER", fn("TO_HEX", exp.Cast(this=x, to=exp.DataType.build("INTEGER", dialect="postgres"))))
        else:
            new = fn("UPPER", fn("TO_HEX", x))
        if form == "hex_lower":
            new = fn("LOWER", new)
        if digits:
            new = case([(compare(exp.LT, fn("LENGTH", new.copy()), num(digits)), fn("LPAD", new.copy(), num(digits),
                                                                                   lit("0")))], new)
    if custom and form in ("plain", "trim"):
        # a custom pattern of a value that rounds to 0: '' without a 0 placeholder ('#', '#.##'), else the 0 text
        # without a sign (FORMAT(-0.04, '0.#') = '0')
        zero = lit("") if "0" not in pattern else to_char(num(0))
        if form == "trim" and "0" in pattern:
            zero = fn("RTRIM", zero, lit("."))
        if "0" not in pattern:
            w01(rc, "S16")
        new = case([(compare(exp.EQ, fn("ROUND", x.copy(), num(digits or 0)), num(0)), zero)], new)
    return own(new, "S16", "nvarchar(4000)", strict=form not in ("currency", "percent"))


# S16: the single-letter .NET formats that SQLGlot's T-SQL parser rewrote as date patterns (date value -> letter)
SINGLE_DATE_FORMATS = {pattern: letter for letter, pattern in TSQL.FORMAT_TIME_MAPPING.items()}
STR_DIGITS = "9.9999999999999999EEEE"
ORACLE_MASK_DIGITS = 63


def s17_str(node, rc):
    """S17: STR(x [, len [, dec]]): SQL Server rounds the 17-significant-digit decimal of the float value half away from
    zero, drops decimals until the text fits len, fills with ``*`` when the
    integer part does not fit and writes ``-0`` for a negative value that rounds to 0. Oracle: the ladder ``CASE WHEN
    x IS NULL THEN NULL WHEN LENGTH(t_dec) <= len THEN LPAD(t_dec, len) .. ELSE RPAD('*', len, '*') END`` on
    ``ROUND(TO_BINARY_DOUBLE(x), k)``, which rounds that decimal; PostgreSQL the same ladder on
    ``ROUND(CAST(TO_CHAR(x,
    STR_DIGITS) AS NUMERIC), k)``: the float8 TO_CHAR of an EEEE pattern with 16 decimals writes the correctly rounded
    17 digits. len and dec must be literals. The TO_CHAR mask of rung k has the m integer digits of its bound. An
    Oracle mask holds at most 63 digits (ORA-01481), so STR longer than 63 is R25
    there, and |x| >= 10^len is the stars before the ROUND of the BINARY_DOUBLE, whose NUMBER overflowed above 1E126
    (ORA-01426: STR(1E200, 10) is ********** on SQL Server)."""
    if made(node) or tsql_name(node) != "STR" or not 1 <= len(node.expressions) <= 3:
        return None
    x = node.expressions[0]
    length = literal_int(node.expressions[1]) if len(node.expressions) > 1 else 10
    decimals = literal_int(node.expressions[2]) if len(node.expressions) > 2 else 0
    if length is None or decimals is None:
        rc.refuse("R25", node=node, detail="STR with a length or a number of decimals that is not a literal")
        return None
    decimals = max(min(decimals, 16), 0)
    tsql = "varchar(%d)" % max(length, 1)
    if null_literal(x) or length <= 0:
        return typed_null(rc, tsql)
    if rc.oracle and length > ORACLE_MASK_DIGITS:
        rc.refuse("R25", node=node, detail="STR with a length over %d: an Oracle TO_CHAR mask holds at most %d digits"
                  % (ORACLE_MASK_DIGITS, ORACLE_MASK_DIGITS))
        return None

    def value():
        if rc.oracle:
            return fn("TO_BINARY_DOUBLE", x.copy())
        if kind_of(x) == "float" and not exact_float(x, rc):
            return x.copy()  # double precision already
        return exp.Cast(this=x.copy(), to=exp.DataType.build("DOUBLE PRECISION", dialect="postgres"))

    def rounded(k):
        if rc.oracle:
            return exp.Round(this=value(), decimals=num(k))
        digits17 = exp.Cast(this=fn("TO_CHAR", value(), lit(STR_DIGITS)),
                            to=exp.DataType.build("NUMERIC", dialect="postgres"))
        return fn("ROUND", digits17, num(k))

    # the text of rung k is the sign of x and the digits of |round(x, k)| (one rounding, also for -0.00); it fits
    # len when |round(x, k)| < 10^m, m = len - (k decimals and the point) - (1 for the sign): one more rounding, not a
    # second text (STR wrote 40-51 KB on PostgreSQL)
    negative = compare(exp.LT, value(), num(0))
    sign = case([(negative, lit("-"))], lit(""))
    stars = fn("RPAD", lit("*"), num(length), lit("*")) if rc.oracle else fn("REPEAT", lit("*"), num(length))
    whens = [(is_null(x.copy()), exp.Null())]
    if rc.oracle:
        whens.append((compare(exp.GTE, fn("ABS", value()), exp.Literal.number("1E%d" % length)), stars.copy()))
    for k in range(decimals, -1, -1):
        digits = length - (k + 1 if k else 0)
        mask = "FM" + "9" * max(digits - 1, 0) + "0" + ("." + "0" * k if k else "")
        text = dpipe([sign.copy(), fn("TO_CHAR", fn("ABS", rounded(k)), lit(mask))])
        bounds = [Decimal(10) ** d if d >= 1 else Decimal(0) for d in (digits - 1, digits)]
        limit = case([(negative.copy(), num(bounds[0]))], num(bounds[1]))
        whens.append((compare(exp.LT, fn("ABS", rounded(k)), limit), fn("LPAD", text, num(length))))
    return own(case(whens, stars), "S17", tsql)


# -- S18 CHAR / ASCII, S19 NCHAR / UNICODE ---------------------------------------------------------------------------

def cp1252_to_unicode(n):
    """``CASE WHEN n BETWEEN 0 AND 127 OR n BETWEEN 160 AND 255 THEN n ELSE CASE n WHEN 128 THEN 8364 .. END END``."""
    inner = case([(num(byte), num(code)) for code, byte in sorted(CP1252.items(), key=lambda item: item[1])],
                 subject=n.copy())
    return case([(exp.or_(exp.Between(this=n.copy(), low=num(0), high=num(127)),
                          exp.Between(this=n.copy(), low=num(160), high=num(255))), n.copy())], inner)


def unicode_to_cp1252(u):
    """``CASE WHEN u IS NULL THEN NULL WHEN u < 128 OR u BETWEEN 160 AND 255 THEN u ELSE CASE u WHEN 8364 THEN 128 ..
    ELSE 63 END END`` (63 is '?', the SQL Server replacement character)."""
    inner = case([(num(code), num(byte)) for code, byte in sorted(CP1252.items())], num(63), subject=u.copy())
    return case([(is_null(u.copy()), exp.Null()),
                 (exp.or_(compare(exp.LT, u.copy(), num(128)), exp.Between(this=u.copy(), low=num(160),
                                                                             high=num(255))), u.copy())], inner)


def s18_char(node, rc):
    """S18: CHAR(n) uses code page 1252 (CHAR(128) = '€', CHAR(256) is NULL): a literal 0-127 is ``CHR(n)``; else
    Oracle ``CASE WHEN n BETWEEN 0 AND 127 THEN CHR(n) ELSE TO_CHAR(NCHR(cp1252_to_unicode(n))) END``, PostgreSQL
    ``CHR(cp1252_to_unicode(n))`` (W24 above 127). CHAR(0) is the NUL character on SQL Server (LEN 1, ASCII 0), which
    PostgreSQL text cannot hold (CHR(0) raised 'null character not permitted'): a constant 0 is R25 there
    (``nul_refusal``)."""
    if made(node) or len(node.expressions) != 1:
        return None
    n = node.expressions[0]
    if null_literal(n):
        return typed_null(rc, "varchar(1)")
    value = literal_int(n)
    if nul_refusal(node, value, rc):
        return None
    if value is not None and 0 <= value <= 127:
        return own(fn("CHR", num(value)), "S18", "varchar(1)", strict=True)
    if value is not None and not 0 <= value <= 255:
        return typed_null(rc, "varchar(1)")
    rc.warn("W24", rule="S18")
    if rc.oracle:
        new = case([(exp.Between(this=n.copy(), low=num(0), high=num(127)), fn("CHR", n.copy()))],
                   fn("TO_CHAR", fn("NCHR", cp1252_to_unicode(n))))
    else:
        new = fn("CHR", cp1252_to_unicode(n))
    return own(new, "S18", "varchar(1)", strict=value is not None)  # n > 255: NULL


def first_char_code(node):
    """(code point of the first character, national) of a string literal, or (None, None)."""
    text = literal_text(node)
    if text is None:
        return None, None
    return (ord(text[0]) if text else -1), unicode_text(node)


def s18_ascii(node, rc):
    """S18: ASCII(s) gives the code page 1252 byte of the first character (ASCII(N'陈') = 63, ASCII('') is NULL):
    Oracle ``unicode_to_cp1252(ASCII(TO_NCHAR(SUBSTR(s, 1, 1))))``, PostgreSQL ``unicode_to_cp1252(NULLIF(ASCII(s),
    0))`` (W24: above 127 SQL Server uses best-fit characters too). A literal below 128 folds."""
    if made(node):
        return None
    s = node.this
    if null_literal(s):
        return typed_null(rc, "int")
    code, _national = first_char_code(s)
    if code == -1:
        return typed_null(rc, "int")
    if code is not None and code < 128:
        return own(num(code), "S18", "int")
    s = text_arg(s, rc, "S18")
    rc.warn("W24", rule="S18")
    if rc.oracle:
        u = fn("ASCII", fn("TO_NCHAR", fn("SUBSTR", s, num(1), num(1))))
    else:
        u = fn("NULLIF", fn("ASCII", s), num(0))
    return own(unicode_to_cp1252(u), "S18", "int", strict=rc.oracle)  # ASCII('') is NULL


def nul_refusal(node, value, rc):
    """R25 on PostgreSQL for CHAR(0) and NCHAR(0) of a constant 0 (``value``,
    the literal or folded integer of the argument), the NUL character that PostgreSQL text cannot hold. True when it
    refused."""
    if value != 0 or not rc.postgres:
        return False
    rc.refuse("R25", node=node, detail="%s(0) is the NUL character, which PostgreSQL text cannot hold"
              % (tsql_name(node) or "CHAR"))
    return True


def s19_nchar(node, rc):
    """S19: NCHAR(n): Oracle ``NCHR(n)``, PostgreSQL ``CHR(n)``; NCHAR(0) of a constant 0 is R25 on PostgreSQL
    (``nul_refusal``)."""
    if made(node) or tsql_name(node) != "NCHAR" or len(node.expressions) != 1:
        return None
    n = node.expressions[0]
    if null_literal(n):
        return typed_null(rc, "nvarchar(1)")
    if nul_refusal(node, literal_int(n), rc):
        return None
    return own(fn("NCHR" if rc.oracle else "CHR", n), "S19", "nvarchar(1)", strict=True)


def s19_unicode(node, rc):
    """S19: UNICODE(s): Oracle ``ASCII(TO_NCHAR(SUBSTR(s, 1, 1)))`` (SQLGlot's ASCII(UNISTR(s)) reads backslash
    escapes), PostgreSQL ``NULLIF(ASCII(s), 0)`` (ASCII('') is 0 there). A Unicode literal or one below 128 folds."""
    if made(node):
        return None
    s = node.this
    if null_literal(s):
        return typed_null(rc, "int")
    code, national = first_char_code(s)
    if code == -1:
        return typed_null(rc, "int")
    if code is not None and (code < 128 or (national and code <= 0xFFFF)):
        return own(num(code), "S19", "int")
    s = text_arg(s, rc, "S19")
    if rc.oracle:
        new = fn("ASCII", fn("TO_NCHAR", fn("SUBSTR", s, num(1), num(1))))
    else:
        new = fn("NULLIF", fn("ASCII", s), num(0))
    return own(new, "S19", "int", strict=rc.oracle)  # UNICODE('') is NULL


# -- S20 SOUNDEX, S21 TRANSLATE --------------------------------------------------------------------------------------

def s20_soundex(node, rc):
    """S20: SOUNDEX(s) stops at the first non-letter, keeps an accented first letter and gives '0000' when the first
    character is not a letter (Oracle SOUNDEX skips non-letters; PostgreSQL needs fuzzystrmatch, not in Odoo):
    ``w = REGEXP_SUBSTR(s, '^[A-Za-zÀ-ÖØ-öø-ÿ]+')``; ``CASE WHEN s IS NULL THEN NULL WHEN w IS NULL THEN '0000'
    ELSE SUBSTR(UPPER(SUBSTR(w, 1, 1)) || REPLACE(SUBSTR(<codes of w with runs merged>, 2), '0', '') || '000', 1, 4)
    END``."""
    if made(node):
        return None
    s = node.this
    if null_literal(s):
        return typed_null(rc, "varchar(4)")
    s = text_arg(s, rc, "S20")
    letters = "^[%s]+" % LATIN1_LETTERS

    def word():
        if rc.oracle:
            return fn("REGEXP_SUBSTR", s.copy(), lit(letters))
        return fn("SUBSTRING", s.copy(), lit(letters))

    flags = [] if rc.oracle else [lit("g")]
    codes = fn("TRANSLATE", fn("UPPER", word()), lit(SOUNDEX_FROM), lit(SOUNDEX_TO))
    codes = fn("REGEXP_REPLACE", codes, lit("[^0-9]"), lit("0"), *flags)
    codes = fn("REGEXP_REPLACE", codes, lit("([0-9])\\1+"), lit("\\1"), *[f.copy() for f in flags])
    head = fn("UPPER", substr(word(), num(1), num(1), rc))
    tail = fn("REPLACE", substr(codes, num(2), rc=rc), lit("0"), lit(""))
    padded = dpipe([head, tail, lit("000")])
    code = fn("SUBSTR", padded, num(1), num(4)) if rc.oracle else fn("LEFT", padded, num(4))
    new = case([(is_null(s.copy()), exp.Null()), (is_null(word()), lit("0000"))], code)
    return own(new, "S20", "varchar(4)", strict=True)


def s21_translate(node, rc):
    """S21: TRANSLATE(s, from, to) is case-insensitive: the other case of each letter is added to from with its target
    repeated (``'abc', 'xyz'`` -> ``'aAbBcC', 'xxyyzz'``; a column ``from || UPPER(from) || LOWER(from)``, ``to || to ||
    to``)."""
    if made(node):
        return None
    s, source, target = node.this, node.args.get("from_"), node.args.get("to")
    if source is None or target is None:
        return None
    tsql = result_text_type(s)
    if any(null_literal(a) for a in (s, source, target)):
        return typed_null(rc, tsql)
    s = text_arg(s, rc, "S21")
    source_text, target_text = literal_text(source), literal_text(target)
    if source_text is not None and target_text is not None and len(source_text) != len(target_text):
        rc.refuse("R25", node=node, detail="TRANSLATE with a second and third argument of different lengths (SQL "
                                           "Server error 9828)")
        return None
    if source_text == "":
        return own(s, "S21", tsql) if s is not node.this else s
    if source_text is not None and target_text is not None:
        frm, to = [], []
        for a, b in zip(source_text, target_text):
            for variant in (a, a.lower(), a.upper()):
                if variant not in frm:
                    frm.append(variant)
                    to.append(b)
        new = fn("TRANSLATE", s, lit("".join(frm)), lit("".join(to)))
    else:
        frm = dpipe([source.copy(), fn("UPPER", source.copy()), fn("LOWER", source.copy())])
        to = dpipe([target.copy(), target.copy(), target.copy()])
        new = fn("TRANSLATE", s, frm, to)
        # SQL Server raises 9828 when the lengths differ (Oracle and PostgreSQL drop the extra characters)
        unequal = compare(exp.NEQ, fn("LENGTH", source.copy()), fn("LENGTH", target.copy()))
        new = case([(unequal, raise_argument(source.copy(), rc))], new)
    return own(new, "S21", tsql, strict=True)


# -- S22 STRING_SPLIT ------------------------------------------------------------------------------------------------

def _string_split_call(node):
    """The STRING_SPLIT call of a FROM table or a CROSS / OUTER APPLY, else None."""
    call = node.this
    if isinstance(call, exp.Anonymous) and (call.name or "").upper() == "STRING_SPLIT":
        return call
    return None


def s22_string_split(node, rc):
    """S22: STRING_SPLIT(s, sep [, 1]) in FROM or CROSS APPLY. Oracle: the derived table ``(SELECT REGEXP_SUBSTR(s,
    '(.*?)(' || esc(sep) || '|$)', 1, LEVEL, 'n', 1) AS value [, LEVEL AS ordinal] FROM dual WHERE s IS NOT NULL
    CONNECT BY LEVEL <= REGEXP_COUNT(s, esc(sep), 1, 'c') + 1)`` (CROSS APPLY stays); PostgreSQL
    ``REGEXP_SPLIT_TO_TABLE(s, esc(sep)) [WITH ORDINALITY] AS t(value [, ordinal])``. A separator with a letter
    matches without case (flags ``in`` / ``i``). The Oracle items have the types of the STRING_SPLIT outputs
   , the types that a column reading them had before this rule (its binding); the PostgreSQL function keeps
    them as T-SQL type texts (``SPLIT_TYPES``) for ``tsql_query._split_columns``."""
    if made(node):
        return None
    call = _string_split_call(node)
    if call is None or not 2 <= len(call.expressions) <= 3:
        return None
    s, separator = call.expressions[0], call.expressions[1]
    ordinal = False
    if len(call.expressions) == 3:
        flag = literal_int(call.expressions[2])
        if flag is None:
            rc.refuse("R25", node=node, detail="STRING_SPLIT with an enable_ordinal argument that is not 0 or 1")
            return None
        ordinal = flag != 0
    s = text_arg(s, rc, "S22")
    sep_text = literal_text(separator)
    insensitive = sep_text is None or has_letters(sep_text)
    escaped = lit(re_escape(sep_text)) if sep_text is not None else runtime_escape(separator.copy(), rc)
    alias = node.args.get("alias")
    alias_name = alias.this if isinstance(alias, exp.TableAlias) and alias.this is not None else None
    if rc.oracle:
        if sep_text is not None:
            pattern = lit("(.*?)(" + re_escape(sep_text) + "|$)")
        else:
            pattern = dpipe([lit("(.*?)("), escaped.copy(), lit("|$)")])
        value = fn("REGEXP_SUBSTR", s.copy(), pattern, num(1), level(), lit("in" if insensitive else "n"), num(1))
        value_type = split_output_type(call, (), "value")
        set_type(value, value_type if value_type is not None else result_text_type(call.expressions[0]))
        items = [exp.Alias(this=value, alias=ident("value"))]
        if ordinal:
            items.append(exp.Alias(this=set_type(level(), split_output_type(call, (), "ordinal")),
                                   alias=ident("ordinal")))
        count = fn("REGEXP_COUNT", s.copy(), escaped, num(1), lit("i" if insensitive else "c"))
        select = exp.Select(expressions=items)
        select.set("from_", exp.From(this=dual()))
        if not is_literal(s) or null_literal(s):  # STRING_SPLIT(NULL, ..) has no rows (CONNECT BY gives one)
            select.set("where", exp.Where(this=not_null(s.copy())))
        select.set("connect", exp.Connect(connect=compare(exp.LTE, level(), exp.Add(this=count, expression=num(1)))))
        if isinstance(node, exp.Lateral):
            # the APPLY keeps its alias; the generator of the APPLY is Q07's (CROSS APPLY stays on Oracle)
            node.set("this", own(exp.Subquery(this=select), "S22"))
            rc.applied("S22")
            return None
        table_alias = exp.TableAlias(this=alias_name) if alias_name is not None else None
        return own(exp.Subquery(this=select, alias=table_alias), "S22")
    args = [s, escaped] + ([lit("i")] if insensitive else [])
    function = fn("REGEXP_SPLIT_TO_TABLE", *args)
    outputs = [split_output_type(call, (), n) for n in ("value", "ordinal")[:2 if ordinal else 1]]
    function.meta[SPLIT_TYPES] = tuple(t.sql(dialect="tsql") if t is not None else None for t in outputs)
    columns = [ident("value")] + ([ident("ordinal")] if ordinal else [])
    table_alias = exp.TableAlias(this=alias_name if alias_name is not None else ident("string_split"),
                                 columns=columns)
    if isinstance(node, exp.Lateral):
        node.set("this", function)
        node.set("alias", table_alias)
        node.set("ordinality", ordinal)
        rc.applied("S22")
        return None
    table = exp.Table(this=function, alias=table_alias)
    if ordinal:
        table.set("ordinality", True)
    return own(table, "S22")


# -- S23 Oracle CLOB columns -----------------------------------------------------------------------------------------

def clob_fold(node, rc):
    """The CLOB side of a comparison under the SQL Server text rules: ``UPPER(RTRIM(c))``."""
    if rc.text_rules:
        return fn("UPPER", fn("RTRIM", node))
    return node


def s23_clob_compare(node, rc):
    """S23 (Oracle): a CLOB column compared with text (``c = 'x'``, ``c <> 'x'``): ``DBMS_LOB.COMPARE(c, TO_CLOB('x'))
    = 0`` (ORA-00932 otherwise), with the T02 fold ``UPPER(RTRIM(..))`` on both sides under the text rules. An UPDATE
    SET ``c = ..`` is an assignment, not a comparison."""
    if made(node) or is_assignment(node):
        return None
    for clob, other in ((node.this, node.expression), (node.expression, node.this)):
        if not is_clob(clob, rc) or is_clob(other, rc) or kind_of(other) not in ("text", None) \
                or null_literal(other):
            continue
        text = literal_text(other)
        if text is not None and rc.text_rules:
            other = lit(text.rstrip(" "))
        right = fn("TO_CLOB", other)
        left = clob_fold(clob, rc)
        if rc.text_rules:
            right = fn("UPPER", fn("RTRIM", right)) if text is None else fn("UPPER", right)
        comparison = fn("DBMS_LOB.COMPARE", left, right)
        cls = exp.EQ if isinstance(node, exp.EQ) else exp.NEQ
        return own(compare(cls, comparison, num(0)), "S23", "bit")
    return None


def s23_clob_cast(node, rc):
    """S23 (Oracle): CAST/CONVERT(clob AS varchar(n)) is ``DBMS_LOB.SUBSTR(c, n, 1)`` (CAST to VARCHAR2(n) raises
    ORA-22835); no length is 30; MAX keeps the CLOB."""
    if made(node) or parser_text_cast(node):
        return None
    value, to, safe, style = cast_parts(node)
    if to is None or to.this not in TEXT_TYPES or style is not None or not is_clob(value, rc):
        return None
    tsql, length = _text_target(to)
    if length == "max":
        return value
    return own(fn("DBMS_LOB.SUBSTR", value, num(length), num(1)), "S23", tsql)


def s23_clob_group(node, rc):
    """S23 (Oracle): a CLOB in a DISTINCT select list or in GROUP BY: ``TO_CHAR(c)`` (the select item keeps the column
    name as its alias); ORA-22835 above 4,000 characters."""
    if not (node.args.get("distinct") or node.args.get("group")):
        return None
    changed = False
    group = node.args.get("group")
    grouped = []
    if group is not None:
        for item in group.expressions:
            if is_clob(item, rc):
                grouped.append(item.sql(dialect="tsql").lower())
                wrap_in_place(item, lambda c: own(fn("TO_CHAR", c), "S23", "nvarchar(4000)"))
                changed = True
    for item in list(node.expressions):
        column = item.this if isinstance(item, exp.Alias) else item
        if not is_clob(column, rc):
            continue
        if not node.args.get("distinct") and column.sql(dialect="tsql").lower() not in grouped:
            continue
        if isinstance(item, exp.Alias):
            wrap_in_place(column, lambda c: own(fn("TO_CHAR", c), "S23", "nvarchar(4000)"))
        else:
            name = column.name
            wrap_in_place(column, lambda c: exp.Alias(this=own(fn("TO_CHAR", c), "S23", "nvarchar(4000)"),
                                                      alias=exp.Identifier(this=name, quoted=False)))
        changed = True
    if changed:
        rc.applied("S23")
    return None


def s23_clob_order(node, rc):
    """S23 (Oracle): ORDER BY a CLOB column uses ``DBMS_LOB.SUBSTR(c, 4000, 1)`` (W17)."""
    if made(node.this) or not is_clob(node.this, rc):
        return None
    rc.warn("W17", rule="S23")
    wrap_in_place(node.this, lambda c: own(fn("DBMS_LOB.SUBSTR", c, num(4000), num(1)), "S23", "nvarchar(4000)"))
    rc.applied("S23")
    return None


# -- W01: '' data and '' results on Oracle ------------------------------------------------------------------------

def s24_string_escape(node, rc):
    """S24: ``STRING_ESCAPE(text, 'json')`` has no
    translation. Neither target has the function or its JSON escape table, and the call went to the target as it was
    (invalid SQL on both): it is refused with a reason (R25)."""
    if tsql_name(node) != "STRING_ESCAPE":
        return None
    rc.refuse("R25", node=node, detail="STRING_ESCAPE has no translation: PostgreSQL and Oracle have no function "
                                       "with its JSON escape rules; escape the text in the script (REPLACE)")
    return None


NO_TARGET_FUNCTIONS = {
    "DIFFERENCE": "Oracle has no DIFFERENCE, and PostgreSQL has it only in the fuzzystrmatch extension",
    "ISJSON": "neither target has the JSON test of SQL Server",
    "CRYPT_GEN_RANDOM": "neither target has a function for its random bytes",
    "FORMATMESSAGE": "neither target has its message formats",
    "COMPRESS": "neither target writes the GZIP value of SQL Server",
    "ERROR_MESSAGE": "neither target has the error state of a CATCH block",
    "COL_LENGTH": "neither target gives the byte length of a column definition",
    "DATETIMEOFFSETFROMPARTS": "neither target has it, and no rule builds its value with the offset parts yet",
    "CONTEXT_INFO": "neither target has the context information of a SQL Server session",
}
ONE_TARGET_FUNCTIONS = {
    "oracle": {
        exp.SessionUser: ("SESSION_USER", "Oracle has no SESSION_USER; write USER_NAME()"),
        exp.JSONExtractScalar: ("JSON_VALUE", "no rule writes the Oracle JSON_VALUE with the SQL Server path, type "
                                              "and error rules"),
        exp.JSONExtract: ("JSON_QUERY", "no rule writes the Oracle JSON_QUERY with the SQL Server path, type and "
                                        "error rules"),
    },
}
NO_TARGET_NODES = (exp.Anonymous, exp.Compress, exp.Column, *{c for t in ONE_TARGET_FUNCTIONS.values() for c in t})


def _bare_user(node):
    """True for the T-SQL niladic function USER: an unquoted, unqualified name USER (a keyword of SQL Server, never
    a column there)."""
    return isinstance(node, exp.Column) and not node.table and isinstance(node.this, exp.Identifier) \
        and not node.this.quoted and node.name.upper() == "USER"


def s25_no_target_function(node, rc):
    """S25: a T-SQL
    function that neither target has (``NO_TARGET_FUNCTIONS``) went to the target as it was written, which is invalid
    SQL there: it is refused with a reason (R25), as STRING_ESCAPE (S24). Finish, G7-4 (measured on the
    engines): DATETIMEOFFSETFROMPARTS and CONTEXT_INFO() reached both targets as written (ORA-00904,
    UndefinedFunction), the niladic USER reached them as a quoted column, and on Oracle SESSION_USER and the
    JSON_EXTRACT_SCALAR and JSON_EXTRACT that SQLGlot writes for JSON_VALUE and JSON_QUERY do not exist
    (``ONE_TARGET_FUNCTIONS``)."""
    if made(node) or node.meta_get("tsql_raw"):
        return None
    if isinstance(node, exp.Column):
        if _bare_user(node):
            rc.refuse("R25", node=node, detail="USER has no translation: neither target reads the niladic USER of "
                                               "SQL Server; write USER_NAME()")
        return None
    one = ONE_TARGET_FUNCTIONS.get(rc.target, {}).get(type(node))
    if one is not None:
        rc.refuse("R25", node=node, detail="%s has no translation on %s: %s" % (one[0], rc.target, one[1]))
        return None
    name = "COMPRESS" if isinstance(node, exp.Compress) else tsql_name(node)
    reason = NO_TARGET_FUNCTIONS.get(name or "")
    if reason is None:
        return None
    rc.refuse("R25", node=node, detail="%s has no translation: %s" % (name, reason))
    return None


TEXT_FUNCTIONS = (exp.Upper, exp.Lower, exp.Initcap, exp.Substring, exp.Trim, exp.Length, exp.Left, exp.Right,
                  exp.Replace, exp.StrPosition, exp.Repeat, exp.Space, exp.Reverse, exp.Translate, exp.Soundex,
                  exp.Concat, exp.GroupConcat, exp.Stuff, exp.Ascii, exp.Unicode, exp.Anonymous, exp.Lateral,
                  exp.Table)
# functions whose SQL Server result is '' for some non-empty arguments (SUBSTRING past the end, REPLICATE(s, 0),
# SPACE(0), TRIM of spaces, CONCAT(NULL, NULL), an empty STRING_SPLIT part ..): Oracle shows NULL there
EMPTY_RESULTS = (exp.Substring, exp.Left, exp.Right, exp.Repeat, exp.Space, exp.Replace, exp.Stuff, exp.Trim,
                 exp.Concat)
TEXT_ANONYMOUS = frozenset({"DATALENGTH", "PATINDEX", "QUOTENAME", "STRING_SPLIT"})


def w01_text_data(node, rc):
    """W01 (FUNCS-12, U06): on Oracle a string function sees NULL where SQL Server has '' (Oracle stores '' as NULL),
    and a SQL Server result '' shows as NULL. There is no fix for '' data, so the user sees W01 when a string
    function reads a nullable text column or can return '' (SUBSTRING, LEFT, RIGHT, REPLICATE, SPACE, REPLACE, STUFF,
    TRIM, CONCAT, CONCAT_WS, STRING_SPLIT). The rule only warns. The subject of a null-safe L06 blank test
    (``ISNULL(SUBSTRING(x, 1, 2), '') = ''`` is ``RTRIM(SUBSTR(x, 1, 2)) IS NULL``, mark ``tsql_l06_blank_safe``) gives
    the SQL Server result for NULL and '' alike, so it gets no W01."""
    if node.meta_get("tsql_l06_blank_safe"):
        return None
    if isinstance(node, (exp.Anonymous, exp.Lateral, exp.Table)):
        call = node if isinstance(node, exp.Anonymous) else node.this
        name = (call.meta.get("tsql") or call.name or "").upper() if isinstance(call, exp.Anonymous) else ""
        if name not in TEXT_ANONYMOUS:
            return None
        if name == "STRING_SPLIT":
            rc.warn("W01", rule="S22")
            return None
        args = list(call.expressions)
    else:
        if isinstance(node, EMPTY_RESULTS):
            rc.warn("W01", rule="L06")
            return None
        args = [a for a in node.iter_expressions() if not isinstance(a, exp.DataType)]
    for arg in args:
        for column in [arg] if isinstance(arg, exp.Column) else arg.find_all(exp.Column):
            info = column_info(column, rc)
            if kind_of(column) == "text" and (info is None or info.nullable):
                rc.warn("W01", rule="L06")
                return None
    return None


# -- registration (tsql.py reads these names) -----------------------------------------------------------------------

CASTS = (exp.Cast, exp.TryCast, exp.Convert)
COMPARISONS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)
ORACLE = ("oracle",)
POSTGRES = ("postgres",)

LITERAL_RULES = []
def x05_prepass_real(text, tokens, rc):
    """X05 pre-pass: SQLGlot reads the T-SQL types ``real`` and ``float`` as one type (FLOAT), but ``real`` is
    ``float(24)``, 4 bytes (CAST('1.23456789' AS real) is 1.23456788 on SQL Server 2022): ``CAST(x AS real)``,
    ``TRY_CAST(x AS real)``, ``CONVERT(real, x)`` and ``TRY_CONVERT(real, x)`` are written ``float(24)``, which X05
    gives TO_BINARY_FLOAT / REAL; so is the type of a variable. The longer text moves the columns of the tokens after
    it on that line, and V01 finds
    a money literal ($2.5) by its line and column (B08): a money literal after it on the same line is refused (R25:
    write it on another line)."""
    edits = []
    last_money = {}  # line -> the index of the last money literal on it
    for i, tok in enumerate(tokens):
        if tok.token_type == TokenType.VAR and re.fullmatch(r"\$\d+", tok.text or ""):
            last_money[tok.line] = i
    for i, tok in enumerate(tokens):
        if tok.token_type != TokenType.FLOAT or (tok.text or "").upper() != "REAL" or i < 2:
            continue
        before = tokens[i - 1]
        if before.token_type == TokenType.L_PAREN:
            ok = (tokens[i - 2].text or "").upper() in ("CONVERT", "TRY_CONVERT")
        elif _variable_before(tokens, i - 1) or before.token_type == TokenType.ALIAS and _variable_before(tokens, i - 2):
            ok = True
        elif before.token_type == TokenType.ALIAS:
            depth, ok = 0, False
            for j in range(i - 1, -1, -1):
                if tokens[j].token_type == TokenType.R_PAREN:
                    depth += 1
                elif tokens[j].token_type == TokenType.L_PAREN:
                    if depth == 0:
                        ok = j > 0 and (tokens[j - 1].text or "").upper() in ("CAST", "TRY_CAST")
                        break
                    depth -= 1
        else:
            ok = False
        if not ok:
            continue
        if last_money.get(tok.line, -1) > i:
            rc.refuse("R25", detail="a money literal after CAST .. AS real on the same line (write it on another line)")
        edits.append((tok.start, tok.end + 1, "float(24)"))
    return edits


def _variable_before(tokens, i):
    """True when the token ``i`` ends a variable name (``@`` then a name)."""
    return i >= 1 and tokens[i].token_type == TokenType.VAR and tokens[i - 1].token_type == TokenType.PARAMETER


PREPASS_RULES = [Rule("S14", s14_prepass_xml_value, name="STRING_AGG"),
                 Rule("X05", x05_prepass_real, name="CAST to a number type")]

# P9: the whole-statement rule (X11 outer-join marks) first; then deepest node first, and for one node the rules run
# in this order (W01 first: it reads the node before an S rule replaces it; X14 before X01/X02/X22: the text side is
# converted before the division is typed).
REAL_COMPARES = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)
REAL_ARITHMETIC = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)
REAL_NUMBER_KINDS = ("int", "decimal", "money", "bit")


def _real_typed(node):
    return _real_type(sql_type(node))


def _real_value(node):
    """True for the folded value of a real variable (V01 marks it ``tsql_v01_real``, also its PostgreSQL CAST), through
    parentheses, a minus and a CAST to real. An explicit CAST or CONVERT to float(53) or to a wider type ends it."""
    while isinstance(node, (exp.Paren, exp.Cast, exp.Neg)) and not node.meta_get("tsql_v01_real"):
        if isinstance(node, exp.Cast) and not _real_typed(node):
            return False
        node = node.this
    return bool(node.meta_get("tsql_v01_real"))


def x05_real_operands(node, rc):
    """X05: SQL Server converts the int,
    decimal, money or bit operand of an operator or compare with a real value to real and computes in real
    (CAST(16777216 AS real) + 1 is 16777216, real 0.1 + 1 is 1.100000023841858, e_real = 0.1 holds for the real 0.1).
    PostgreSQL resolved real + integer and real = numeric to the double precision operator (float48pl, float48eq):
    16777217, 1.1000000014901161 and a missing row. The other operand gets ``CAST(x AS REAL)``, so PostgreSQL computes
    in real (float4pl; rounding the binary64 result of + - * / of two binary32 values to binary32 is binary32
    arithmetic). A float(53) operand makes the operator a float one (both targets widen the real). A SET item of
    UPDATE or MERGE is no compare. The operand of a subquery (IN, ANY, SOME, ALL) is its one output value
    (``_subquery_operand``): the quantified node itself is no value (measured: ``e_real >= ALL (SELECT
    CAST('17' AS smallint))`` was written ``CAST(CAST(ALL (..) AS INT) AS REAL)``, a PostgreSQL syntax error). A
    subquery whose DISTINCT comes before a row limit is refused:
    SQL Server converts its output after the row operations."""
    if made(node) or is_assignment(node):
        return None
    query = None
    if isinstance(node, exp.In):
        operands = [node.this] + list(node.expressions)
        if node.args.get("query") is not None:
            query = node.args["query"]
            operands.append(_subquery_operand(query, rc))
    elif isinstance(node, exp.Between):
        operands = [node.this, node.args.get("low"), node.args.get("high")]
    else:
        operands = [node.this, node.expression]
        if isinstance(node.expression, (exp.Any, exp.All)):
            query = tsql_edges._quantified(node.expression)
            operands[1] = _subquery_operand(node.expression, rc)
    types = [sql_type(o) if o is not None and o is not False else None for o in operands]
    if not any(_real_type(t) for t in types):
        return None
    if any(kind(t) == "float" and not _real_type(t) for t in types):
        return None
    if any(o is False for o in operands):
        rc.refuse("R25", node=node, detail="a real compared with a subquery that has no one output value: SQL Server "
                  "converts the output to real, and this form has no translation")
        return None
    bound = tsql_edges.row_bound(query, order=False) if query is not None else None
    if bound is not None and not _real_type(types[-1]) and kind(types[-1]) in REAL_NUMBER_KINDS:
        rc.refuse("R25", node=node, detail=tsql_edges.ROW_BOUND % (tsql_edges.quantifier(node), bound))
        return None
    changed = False
    for operand, dtype in zip(operands, types):
        if operand is None or isinstance(operand, exp.Null) or _real_type(dtype):
            continue
        if kind(dtype) not in REAL_NUMBER_KINDS:
            continue
        wrap_in_place(operand, lambda v: own(exp.Cast(this=v, to=exp.DataType.build("REAL", dialect="postgres")),
                                             "X05", "real", strict=True))
        changed = True
    if changed:
        rc.applied("X05")
    return None


def _subquery_operand(node, rc):
    """The one output value of the subquery of IN, ANY, SOME or ALL (``node``) as an operand of X05, or False when the
    subquery has no one output value (X05 refuses it, R25, when the compare has a real)."""
    query = tsql_edges._quantified(node) if isinstance(node, (exp.Any, exp.All)) else node
    value = tsql_edges._output(query)
    return False if value is None else value


def _real_double(value, rc):
    """The double of the real ``value`` in its place: Oracle ``TO_BINARY_DOUBLE(x)``, PostgreSQL ``CAST(x AS DOUBLE
    PRECISION)`` (exact: every binary32 value is a binary64 value)."""
    if rc.oracle:
        wrap_in_place(value, lambda v: own(fn("TO_BINARY_DOUBLE", v), "X05", "float", strict=True))
    else:
        wrap_in_place(value, lambda v: own(exp.Cast(this=v, to=exp.DataType.build("DOUBLE PRECISION",
                                                                                     dialect="postgres")),
                                           "X05", "float", strict=True))


REAL_AGGREGATES = (exp.Sum, exp.Avg, exp.Stddev, exp.StddevPop, exp.StddevSamp, exp.Variance, exp.VariancePop)


def x05_real_aggregate(node, rc):
    """X05: SUM, AVG,
    STDEV, STDEVP, VAR and VARP of real return float on SQL Server 2022 and add the binary64 values (SUM of the
    reals 1.5, 0.1 and 2.5 is 4.100000001490116); Oracle summed BINARY_FLOAT (4.099999904632568) and PostgreSQL
    sum(real) is real. The argument is the double of the real value: Oracle ``TO_BINARY_DOUBLE(x)``, PostgreSQL
    ``CAST(x AS DOUBLE PRECISION)``."""
    if made(node):
        return None
    if isinstance(node, exp.Anonymous):
        if node.meta_get("tsql") not in STDEV_NAMES or not node.expressions:
            return None
        value = node.expressions[0]
    else:
        value = node.this
    if isinstance(value, exp.Distinct):
        if len(value.expressions) != 1:
            return None
        value = value.expressions[0]
    if value is None or not _real_typed(value):
        return None
    _real_double(value, rc)
    rc.applied("X05")
    return None


REAL_FUNCTION_SKIP = CASTS + (exp.AggFunc, exp.Coalesce, exp.Case, exp.If, exp.Nullif, exp.Greatest, exp.Least,
                              exp.Window, exp.Anonymous)


def _function_values(node):
    for value in node.args.values():
        for item in (value if isinstance(value, list) else [value]):
            if isinstance(item, exp.Expression):
                yield item


def x05_real_function(node, rc):
    """X05:
    a scalar function whose T-SQL result type is float takes the double of its real argument. SQL Server returns
    float for ABS, ROUND, CEILING, FLOOR, SIGN, DEGREES, RADIANS and POWER of a real (``function_result_type``) and
    for SQRT, SQUARE, EXP, LOG, LOG10 and the trigonometric functions, and computes them in binary64: DECLARE @r real =
    16777216; SELECT ABS(@r) + CAST(1 AS real) is 16777217, SQRT(@r) of 2 is 1.4142135623730951. Native ABS,
    CEILING, FLOOR, ROUND, SIGN of a REAL or a BINARY_FLOAT keep binary32 (16777216; Oracle SQRT, EXP, LN and the
    trigonometric functions of a BINARY_FLOAT too). The real argument becomes ``_real_double``. Not for a CAST, a
    conditional, an aggregate (``x05_real_aggregate``) or a window."""
    if made(node) or isinstance(node, REAL_FUNCTION_SKIP):
        return None
    result = sql_type(node)
    if kind(result) != "float" or _real_type(result):
        return None
    reals = [value for value in _function_values(node) if _real_typed(value)]
    for value in reals:
        _real_double(value, rc)
    if reals:
        rc.applied("X05")
    return None


EXPR_RULES = [
    Rule("X10", x10_derived_types, name="derived column types"),
    Rule("X29", x29_union_types, name="union type of a set operation"),
    Rule("X14", x14_text_operand, name="varchar against a number"),
    Rule("X05", x05_real_operands, nodes=REAL_COMPARES + REAL_ARITHMETIC + (exp.In, exp.Between),
         targets=POSTGRES, name="CAST to a number type"),
    Rule("X05", x05_real_aggregate, nodes=REAL_AGGREGATES + (exp.Anonymous,), name="CAST to a number type"),
    Rule("X05", x05_real_function, nodes=(exp.Func,), name="CAST to a number type"),
    Rule("X11", x11_mark_outer_null, targets=ORACLE, name="string +"),
    Rule("X05", x05_int_arith, name="CAST to a number type"),
    Rule("X05", x05_log, name="CAST to a number type"),
    Rule("X05", x05_float_exit, targets=ORACLE, name="CAST to a number type"),
    Rule("X11", x11_char_reader, nodes=CHAR_READERS, targets=POSTGRES, name="string +"),
    Rule("X11", x11_char_branches, nodes=(exp.Coalesce, exp.Case, exp.If), name="string +"),
    Rule("W01", w01_text_data, nodes=TEXT_FUNCTIONS, targets=ORACLE, name="'' data on Oracle"),
    # conversions
    Rule("X05", x00_money_literal, nodes=(exp.Literal,), name="CAST to a number type"),
    Rule("S23", s23_clob_cast, nodes=CASTS, targets=ORACLE, name="CLOB columns"),
    Rule("X17", _lowering("X17"), nodes=CASTS, name="CAST to bit"),
    Rule("X05", _lowering("X05"), nodes=CASTS, name="CAST to a number type"),
    Rule("X07", _lowering("X07"), nodes=CASTS, name="CAST(text AS INT)"),
    Rule("X08", _lowering("X08"), nodes=CASTS, name="TRY_CAST of text"),
    Rule("X24", _lowering("X24"), nodes=CASTS, name="NEWID"),
    Rule("X09", _lowering("X09"), nodes=CASTS, name="CAST to varchar"),
    Rule("X05", x05_smallmoney_arith, nodes=(exp.Add, exp.Sub, exp.Mul, exp.Div), name="CAST to a number type"),
    # mixed operand types and arithmetic
    Rule("X14", x14_text_number, nodes=(exp.Mul, exp.Sub, exp.Div, exp.Mod), name="varchar against a number"),
    Rule("X02", x02_sequence_scale, nodes=(exp.Div, exp.Mul, exp.Add, exp.Sub), name="decimal division scale"),
    Rule("X01", x01_int_division, nodes=(exp.Div,), targets=ORACLE, name="int / int truncates"),
    Rule("X02", x02_decimal_division, nodes=(exp.Div,), name="decimal division scale"),
    Rule("X02", x02_decimal_scale, nodes=(exp.Mul, exp.Add, exp.Sub), name="decimal division scale"),
    Rule("X02", x02_money_product, nodes=(exp.Mul,), name="decimal division scale"),
    Rule("X02", x02_decimal_cap, nodes=DECIMAL_CAP_STEPS, name="decimal division scale"),
    Rule("X22", x22_mod_zero, nodes=(exp.Mod,), targets=ORACLE, name="% by zero raises"),
    Rule("X11", x11_string_plus, nodes=(exp.Add,), name="string +"),
    Rule("X15", x15_compare_bit, nodes=(exp.EQ, exp.NEQ, exp.In, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between,
                                           exp.Nullif, exp.Case, exp.NullSafeEQ, exp.NullSafeNEQ),
         name="bit literals"),
    Rule("S23", s23_clob_compare, nodes=(exp.EQ, exp.NEQ), targets=ORACLE, name="CLOB columns"),
    Rule("X12", x12_isnull, nodes=(exp.Coalesce,), name="ISNULL keeps the first type"),
    Rule("X13", x13_lag_offset, nodes=(exp.Lag, exp.Lead), targets=POSTGRES, name="LAG/LEAD default type"),
    Rule("X13", x13_lag_default, nodes=(exp.Lag, exp.Lead), name="LAG/LEAD default type"),
    Rule("X03", x03_avg_int, nodes=(exp.Avg, exp.Window), name="AVG and SUM of int"),
    Rule("X03", x03_sum_int, nodes=(exp.Sum, exp.Window), name="AVG and SUM of int"),
    Rule("X04", x04_avg_decimal, nodes=(exp.Avg, exp.Window), name="AVG(decimal) scale"),
    Rule("X05", x05_pg_float_avg, nodes=(exp.Avg, exp.Window), targets=POSTGRES, name="CAST to a number type"),
    # numeric functions
    Rule("X20", x20_bit_function, nodes=BIT_FUNCTION_NODES, name="POWER keeps the type of x"),
    Rule("X19", x19_round_truncate, nodes=(exp.Round,), name="ROUND(x, n, 1) truncates"),
    Rule("X18", x18_round_float, nodes=(exp.Round,), name="ROUND(float, n)"),
    Rule("X20", x20_power, nodes=(exp.Pow,), name="POWER keeps the type of x"),
    Rule("X20", x20_int_function, nodes=(exp.Ceil, exp.Floor, exp.Sign, exp.Round), name="POWER keeps the type of x"),
    Rule("X20", x20_number_result, nodes=NUMBER_RESULT_NODES, name="POWER keeps the type of x"),
    Rule("X30", x30_greatest_least, nodes=(exp.Greatest, exp.Least), name="GREATEST, LEAST"),
    Rule("X21", x21_trigonometry, nodes=(exp.Pi, exp.Cot, exp.Degrees, exp.Radians), name="PI, COT, DEGREES"),
    Rule("X21", x21_atan2, nodes=(exp.Atan2,), name="PI, COT, DEGREES"),
    Rule("X21", x21_sign, nodes=(exp.Sign,), targets=ORACLE, name="PI, COT, DEGREES"),
    Rule("X21", x21_arc_domain, nodes=(exp.Asin, exp.Acos), targets=POSTGRES, name="PI, COT, DEGREES"),
    Rule("X23", x23_rand, nodes=(exp.Rand,), name="RAND once per query"),
    Rule("X24", x24_newid, nodes=(exp.Uuid,), targets=ORACLE, name="NEWID"),
    Rule("X25", x25_stdev, nodes=(exp.Stddev, exp.Anonymous, exp.Window), name="STDEV, VAR"),
    Rule("X26", x26_approx_count_distinct, nodes=(exp.ApproxDistinct,), name="APPROX_COUNT_DISTINCT"),
    Rule("X27", x27_choose, nodes=(exp.Anonymous,), name="CHOOSE"),
    Rule("X28", x28_isnumeric, nodes=(exp.Anonymous,), name="ISNUMERIC"),
    Rule("X05", x05_pg_underflow, nodes=PG_UNDERFLOW_STEPS, targets=POSTGRES, name="CAST to a number type"),
    # string functions
    Rule("S01", s01_len, nodes=(exp.Length,), name="LEN"),
    Rule("S02", s02_datalength, nodes=(exp.Anonymous,), name="DATALENGTH"),
    Rule("S03", s03_charindex, nodes=(exp.StrPosition,), name="CHARINDEX"),
    Rule("S04", s04_patindex, nodes=(exp.Anonymous,), name="PATINDEX"),
    Rule("S05", s05_substring, nodes=(exp.Substring,), targets=ORACLE, name="SUBSTRING start <= 0"),
    Rule("S05", s05_pg_int_counts, nodes=(exp.Substring,), targets=POSTGRES, name="SUBSTRING start <= 0"),
    Rule("S06", s06_left_right, nodes=(exp.Left, exp.Right), name="LEFT, RIGHT"),
    Rule("S07", s07_replace, nodes=(exp.Replace,), name="REPLACE"),
    Rule("S14", s14_stuff_idiom, nodes=(exp.Stuff,), name="STRING_AGG"),
    Rule("S08", s08_stuff, nodes=(exp.Stuff,), name="STUFF"),
    Rule("S09", s09_replicate, nodes=(exp.Repeat, exp.Space), name="REPLICATE, SPACE"),
    Rule("S10", s10_reverse, nodes=(exp.Reverse,), targets=ORACLE, name="REVERSE"),
    Rule("S11", s11_text_argument, nodes=(exp.Upper, exp.Lower, exp.Trim), name="TRIM sets"),
    Rule("S11", s11_trim_set, nodes=(exp.Trim,), name="TRIM sets"),
    Rule("S12", s12_concat, nodes=(exp.Concat,), name="CONCAT"),
    Rule("S13", s13_concat_ws, nodes=(exp.ConcatWs,), name="CONCAT_WS"),
    Rule("S14", s14_string_agg, nodes=(exp.GroupConcat,), name="STRING_AGG"),
    Rule("S15", s15_quotename, nodes=(exp.Anonymous,), name="QUOTENAME"),
    Rule("S16", s16_format, nodes=(exp.NumberToStr, exp.TimeToStr), name="FORMAT"),
    Rule("S17", s17_str, nodes=(exp.Anonymous,), name="STR"),
    Rule("S18", s18_char, nodes=(exp.Chr,), name="CHAR, ASCII"),
    Rule("S18", s18_ascii, nodes=(exp.Ascii,), name="CHAR, ASCII"),
    Rule("S19", s19_nchar, nodes=(exp.Anonymous,), name="NCHAR, UNICODE"),
    Rule("S19", s19_unicode, nodes=(exp.Unicode,), name="NCHAR, UNICODE"),
    Rule("S20", s20_soundex, nodes=(exp.Soundex,), name="SOUNDEX"),
    Rule("S21", s21_translate, nodes=(exp.Translate,), name="TRANSLATE"),
    Rule("S22", s22_string_split, nodes=(exp.Table, exp.Lateral), name="STRING_SPLIT"),
    Rule("S23", s23_clob_group, nodes=(exp.Select,), targets=ORACLE, name="CLOB columns"),
    Rule("S23", s23_clob_order, nodes=(exp.Ordered,), targets=ORACLE, name="CLOB columns"),
    Rule("S24", s24_string_escape, nodes=(exp.Anonymous,), name="STRING_ESCAPE"),
    Rule("S25", s25_no_target_function, nodes=NO_TARGET_NODES, name="functions without a target"),
    # writes (the statement root is the last node of the walk)
    Rule("X06", x06_into_int, nodes=(exp.Insert, exp.Update, exp.Merge), modes=("write",),
         name="decimal into an int column"),
    Rule("X15", x15_into_bit, nodes=(exp.Insert, exp.Update, exp.Merge), modes=("write",), name="bit literals"),
]

GENERATOR_ORACLE = {exp.Literal: oracle_literal_sql}
GENERATOR_POSTGRES = {exp.Cast: pg_cast_sql, exp.TryCast: pg_cast_sql, exp.Literal: postgres_literal_sql}
GENERATOR_METHODS = {}
