"""Edge pass of the T-SQL translator.

An implicit conversion edge is the place where SQL Server converts a child value to the type that its parent node
needs: a comparison, the subject and a WHEN value of a simple CASE, an IN list or subquery, ANY, ALL and SOME,
BETWEEN, the results of CASE, IIF, CHOOSE, COALESCE, GREATEST and LEAST, the first-type rule of ISNULL and of the
LAG and LEAD default, the compare of NULLIF, an arithmetic operand, LIKE, a set-operation operand and a VALUES row.
Each edge has one owner, the conversion table (``tsql_convert.lookup`` with the edge context,
``tsql_convert.EDGE_CONTEXTS``, and the source shape, ``shape_of``; ``edge_table`` adds the entries of the edge
contexts, ``EDGE_ENTRIES``, to the generated table). The assignment edges of INSERT, UPDATE and MERGE stay with
the conversion point (``tsql_expr.assign_conversion``). ``TRANSPARENT`` holds the operator classes whose implicit
conversions belong to their own rule: a function argument (the S, D and X rules of that function), a cast (the
conversion owner), a predicate or a connector of conditions (no value edge).

``elaborate(root, rc)`` runs once in ``tsql._pipeline`` on the T-SQL tree, after ``n08_expand_star`` and before
``assign_conversion`` (before any rule of P8). It visits the nodes deepest first; for the node classes of
``SIGNATURES`` it reads ``sql_type`` of each child and the type that the parent needs (the ``Slot`` of the class
names the child slot and the context), records each edge in the ledger of the statement (``Ledger``, in
``rc.data[LEDGER_KEY]``) and decides it (``plan``):

* "identity": SQL Server and the target give the same value without a conversion: the same type, a numeric
  comparison, a comparison of two date values that are not a D14 pair, a result that keeps its value in the result
  type (``changes``), a NULL;
* "child": a child recipe, ``CAST(child AS <required type>)`` marked ``tsql_cast_src = "implicit:<context>"``, which
  the conversion owner lowers (``tsql_expr.lower_cast``) and ``final_cast_check`` covers; a number literal folds
  there with the range check of its recipe;
* "parent": a parent recipe, an obligation that one named rule must discharge (``Ledger.discharge``): D14 for the
  exact compare of a datetime with a datetime2, time or datetimeoffset value in a comparison or BETWEEN; X14 for a
  text operand of an arithmetic operator (``tsql_expr.x14_text_operand``). NULLIF whose first value converts, a
  simple CASE, an IN list or a BETWEEN whose tested value converts in two ways or meets a D14 pair are rewritten
  here (rule E01) to the comparisons that SQL Server makes (NULLIF as ``CASE WHEN a = b THEN NULL ELSE a END``,
  which keeps a and its type), and their new comparisons are decided in turn;
* "literal": a literal folded by the fold function of its type family: a uniqueidentifier text now
  (``fold_uuid``), a date or time text by L01 in P8 (``tsql_dates.l01_literal``);
* "refuse": the table does not certify the edge, a copy of a random or sequence
  value, or a quantified comparison of a D14 pair (R25 with the reason).

A node class of the operator scope (``_operator``) that has no signature and is not ``TRANSPARENT`` and whose
typed children are in different type families is refused (fail closed). In a typed statement (``_typed_statement``)
an edge whose child type is not known is refused, and so is a
result type that is not known while the known results are in different families; in a statement with an untyped
table (W19) such an edge is an identity edge of unknown type.

The comparison contexts read a text as SQL Server does; every other edge converts to the
type of highest precedence, the CAST of the conversion table. A literal that a lazy edge (``LAZY_CONTEXTS``: CASE,
IIF, CHOOSE, COALESCE, ISNULL, a set operation) cannot convert raises when the target reads it; a comparison and a
VALUES row refuse it.

``ledger_check(root, rc)`` runs after ``final_cast_check`` and before the generator: every recorded edge has a
decision and every parent obligation was discharged, or the statement gets an internal refusal (R25). The ledger is
keyed on the T-SQL edges (the node number of P7, the slot and the index in it), so a rule that rewrites or replaces
a node cannot hide an edge from it. No type check of the final target tree is made here: it would need made-node
exemptions.

Policies: a date or a datetime2 value that a result edge (CASE,
IIF, CHOOSE, COALESCE, ISNULL, a set operation, VALUES) converts to datetime or smalldatetime gets a range guard
(``range_guard``, lowered by ``lower_cast``): below 1753-01-01 (1900-01-01 for smalldatetime) and above 2079-06-06
for smalldatetime it raises an error of the conversion class (SQL Server Msg 242), and a datetime2 value at the
datetime maximum is 9999-12-31 23:59:59.997, as on SQL Server; a comparison, BETWEEN and IN keep the native
comparison (SQL Server 2022 raises no error there, measured). A conversion of a non-literal value from or to
datetimeoffset is refused. The LAG and LEAD default is evaluated on every row when its conversion
or its expression can raise (``tsql_expr.x13_lag_default``), as SQL Server evaluates it.
"""

import re
from collections import ChainMap
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Callable

from sqlglot import exp

from . import tsql_convert
from . import tsql_owner

LEDGER_KEY = "edge_ledger"
CONTEXTS = tsql_convert.EDGE_CONTEXTS
DECISIONS = ("identity", "child", "parent", "literal", "refuse")
SHAPES = tsql_convert.SHAPES
LEDGER_DETAIL = "internal: %s (the edge ledger)"
EDGE_RULE = "E01"
COMPARE_CONTEXTS = ("compare", "case_compare", "in_list", "in_query", "between", "nullif")
RESULT_CONTEXTS = ("result", "first", "edge", "values")
LAZY_CONTEXTS = ("result", "first", "edge")
NUMBER_KINDS = ("int", "decimal", "money", "float")
DATE_KINDS = ("date", "time")
L01_PARENTS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between, exp.In, exp.Case, exp.If, exp.Coalesce,
               exp.Nullif)
LIKE_LENGTH = 60
T = exp.DataType.Type
GRID_TYPES = (T.DATETIME, T.SMALLDATETIME)
FINE_TYPES = (T.DATETIME2, T.TIMESTAMPTZ)
NOT_CERTIFIED = ("the implicit conversion of %s to %s (%s) is not proven on %s (the conversion table has no entry for "
                 "it in %s mode)")
REFUSED = "the implicit conversion of %s to %s (%s): %s"
DTO_DETAIL = ("the implicit conversion of %s to %s (%s): a conversion of a non-literal value from or to "
              "datetimeoffset is not measured (not supported yet; CAST it to one type)")
COPY_DETAIL = ("%s names %s two times, and it holds a random or sequence value that SQL Server reads once (write the "
               "comparisons yourself)")
QUANTIFIED_D14 = ("an IN, ANY or ALL subquery compares a datetime value with a datetime2, time or datetimeoffset "
                  "value (%s): SQL Server converts the datetime exactly, which this translation writes only for a "
                  "comparison (write it with EXISTS)")
DISTINCT_D14 = ("IS [NOT] DISTINCT FROM compares a datetime value with a datetime2, time or datetimeoffset value: SQL "
                "Server converts the datetime exactly, which this translation writes for =, <>, <, <=, >, >= and "
                "BETWEEN only (write it with = and IS NULL)")
UNKNOWN_RESULT = ("the type that %s converts its values to is not known here, and they are of the families %s: SQL "
                  "Server converts them to the type of highest precedence (CAST the values to one type)")
UNKNOWN_NODE = ("%s has values of the types %s and its implicit conversions are not known to the translation (the "
                "edge pass has no signature for it)")
UNKNOWN_CHILD = ("the type of %s is not known here, and SQL Server converts it by its type in the %s edge of %s "
                 "(CAST the value to its type)")


@dataclass(frozen=True)
class Slot:
    """One edge slot of a node class: the child slot (an argument name of the node: "this", "expression",
    "expressions" ..; or the name of a group of edges, "then", "subject"), the context (``CONTEXTS``) and
    ``required(parent, rc)``, the list of (index, child, T-SQL type that the child must have) of the slot (the type
    is an ``exp.DataType``, or None when the owner does not know it)."""
    slot: str
    context: str
    required: Callable


@dataclass(eq=False)
class Edge:
    """One implicit conversion edge of the T-SQL tree.

    ``parent``     the T-SQL node that needs the type; ``slot`` and ``index`` the place of the child in it (``index``
                   0 for a slot of one node).
    ``child``      the child node at the time of the edge pass.
    ``context``    the edge context (``CONTEXTS``).
    ``source``     the T-SQL type of the child (``sql_type``), None when it is not known.
    ``required``   the T-SQL type that the parent needs, None when it is not known.
    ``shape``      the source shape (``SHAPES``): "literal", "column" or "expression".
    ``decision``   the decision (``DECISIONS``), None while the edge is open.
    ``entry``      the ``tsql_convert.Conversion`` that decided it, or None.
    ``obligation`` for a parent recipe: the id of the rule that must discharge it.
    ``discharged`` the id of the rule that discharged the obligation, or None.
    ``reason``     for a refused edge: the reason of the refusal; for an identity edge of an unknown type: "unknown".
    """
    parent: object
    slot: str
    index: int
    child: object
    context: str
    source: object = None
    required: object = None
    shape: str = tsql_convert.SHAPE_ANY
    decision: str = None
    entry: object = None
    obligation: str = None
    discharged: str = None
    reason: str = None
    key: tuple = field(init=False)

    def __post_init__(self):
        self.key = edge_key(self.parent, self.slot, self.index)

    @property
    def pending(self):
        return self.decision is None or (self.decision == "parent" and self.discharged is None)


EDGE_ID = "tsql_edge_id"
EDGE_COUNTER = "edge_id"


def parent_id(parent):
    """The identity of a T-SQL node in the ledger: its node number of P7, else the edge id of a comparison that E01
    wrote (``made_compare``: a copy of it that a later rule makes keeps the id), else its object id."""
    meta = parent.meta_get if hasattr(parent, "meta_get") else (lambda key: None)
    nid = meta("nid")
    if nid is not None:
        return ("nid", nid)
    eid = meta(EDGE_ID)
    return ("eid", eid) if eid is not None else ("id", id(parent))


def made_compare(cls, this, expression, rc):
    """A comparison ``this <cls> expression`` that rule E01 writes (an IN list, BETWEEN, a simple CASE, NULLIF as
    comparisons), with an edge id of the statement (``EDGE_ID``) so that its obligations follow it into a copy."""
    node = cls(this=this, expression=expression)
    data = getattr(rc, "data", None)
    if data is not None:
        number = data.get(EDGE_COUNTER, 0) + 1
        data[EDGE_COUNTER] = number
        node.meta[EDGE_ID] = number
    return node


def edge_key(parent, slot, index=0):
    """The ledger key of an edge: ``parent_id`` of the parent, the slot and the index."""
    return parent_id(parent) + (slot, index)


class Ledger:
    """The edges of one statement, in the order of the edge pass, keyed by ``edge_key``. The parent obligations are
    also indexed by (parent, rule) (``owed``), so that a discharge visits only the obligations of its own parent and
    rule (a statement of 1,000 UNION ALL branches has 1,000 X14 discharges)."""

    def __init__(self):
        self.edges = {}
        self.owed = {}

    def __len__(self):
        return len(self.edges)

    def __iter__(self):
        return iter(self.edges.values())

    def record(self, edge):
        """Add ``edge`` and return it; an edge of a key that the ledger holds gives the edge that it holds."""
        return self.edges.setdefault(edge.key, edge)

    def get(self, parent, slot, index=0):
        return self.edges.get(edge_key(parent, slot, index))

    def decide(self, edge, decision, entry=None, obligation=None, reason=None):
        """Record the decision of ``edge`` (``DECISIONS``); a parent recipe names its ``obligation``."""
        if decision not in DECISIONS:
            raise ValueError("decision %r is not one of %s" % (decision, DECISIONS))
        if decision == "parent" and not obligation:
            raise ValueError("a parent recipe needs the rule that discharges it")
        edge.decision, edge.entry, edge.obligation, edge.reason = decision, entry, obligation, reason
        if decision == "parent":
            self.owed.setdefault((edge.key[:2], obligation), []).append(edge)
        return edge

    def discharge(self, parent, rule):
        """Rule ``rule`` discharged the parent obligations of ``parent`` that name it; returns their number."""
        count = 0
        for edge in self.owed.get((parent_id(parent), rule), ()):
            if edge.decision == "parent" and edge.obligation == rule and edge.discharged is None:
                edge.discharged = rule
                count += 1
        return count

    def owes(self, parent, rule):
        """True when ``parent`` has an obligation of ``rule`` that no rule discharged."""
        return any(edge.decision == "parent" and edge.obligation == rule and edge.discharged is None
                   for edge in self.owed.get((parent_id(parent), rule), ()))

    def open_edges(self):
        """The edges with no decision, and the parent obligations that no rule discharged."""
        return [edge for edge in self.edges.values() if edge.pending]


def ledger_of(rc):
    """The ledger of the statement of ``rc``, or None before the edge pass."""
    data = getattr(rc, "data", None)
    return data.get(LEDGER_KEY) if data is not None else None


def discharge(parent, rule, rc):
    """``Ledger.discharge`` of the ledger of ``rc`` (none outside a translation); returns the number."""
    ledger = ledger_of(rc)
    return ledger.discharge(parent, rule) if ledger is not None else 0


def shape_of(node):
    """The source shape of a child node: "literal" (a number or text literal, N'..' included, a money literal of
    B08, or NULL, also negative or in parentheses), "column" or "expression"."""
    inner = node
    while isinstance(inner, (exp.Paren, exp.Neg)):
        inner = inner.this
    if isinstance(inner, (exp.Literal, exp.National, exp.Null)):
        return "literal"
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Column):
        return "column"
    return "expression"


GUARD_BOUNDS = ("a guard raises an error of the conversion class below 1753-01-01 (smalldatetime: below 1900-01-01 "
                "and after 2079-06-06 23:59:29.998) and gives 9999-12-31 23:59:59.997 at the datetime maximum")


GUARD_CONTEXTS = ("result", "first", "edge", "values", "assign")


def _edge_entries():
    """The entries of the edge contexts that differ from the CAST entry of the pair: a
    date or a datetime2 value of a result edge or of an assignment (``GUARD_CONTEXTS``) into datetime or
    smalldatetime is the D rule cast with the range guard of ``range_guard`` (the CAST entry refuses the pair: its
    pre-1753 cells were SILENT, and its datetime2 maximum was LOUD)."""
    rows = []
    for context in GUARD_CONTEXTS:
        for source in ("date", "datetime2"):
            for target in ("datetime", "smalldatetime"):
                for engine in tsql_convert.TARGETS:
                    rows.append(tsql_convert.Conversion(
                        source=source, target_type=target, engine=engine,
                        mode="write" if context == "assign" else tsql_convert.ANY, syntax=context,
                        recipe=tsql_convert.RECIPE_DATE, domain="", validation="the range of %s (range_guard)" % target,
                        rounding="the D14 cast", bounds=GUARD_BOUNDS, failure="raise", copies=3,
                        evidence=("policy:E3:%s:%s->%s" % (context, source, target),)))
    return {row.key: row for row in rows}


EDGE_ENTRIES = _edge_entries()


def edge_table():
    """The table of the edge lookups: ``EDGE_ENTRIES`` before the generated table ``tsql_convert.CONVERSIONS`` (the
    table itself when it is empty: every conversion is uncertified then)."""
    table = tsql_convert.CONVERSIONS
    return ChainMap(EDGE_ENTRIES, table) if table else table


def lookup(source, required, context, shape, rc):
    """``tsql_convert.lookup`` of an edge: the context and the shape on ``edge_table``."""
    return tsql_convert.lookup(source, required, rc.target, rc.mode, context, table=edge_table(), shape=shape)


def _x():
    from . import tsql_expr
    return tsql_expr


def _is_null(node):
    return node is None or isinstance(node, exp.Null) or _x().null_constant(node)


def _int_fits(value, dtype):
    x = _x()
    if value != value.to_integral_value():
        return False
    low, high = x.INT_RANGES.get(dtype.this, x.INT_RANGES[T.INT])
    return low <= value <= high


def _decimal_fits(value, dtype):
    """True when the number literal ``value`` keeps its value in the decimal or money type ``dtype``."""
    x = _x()
    ps = x.ps_of(dtype)
    if ps is None:
        return False
    p, s = ps
    if -value.as_tuple().exponent > s:
        return False
    if dtype.this in (T.MONEY, T.SMALLMONEY):
        low, high = x.MONEY_TRY_RANGE[dtype.this][1:]
        return low <= value <= high
    return value.copy_abs() < 10 ** (p - s)


def _fraction(dtype):
    return _x()._fraction_digits(dtype)


def _short_scale(value, vtype, union, rc):
    """True on PostgreSQL for an exact number ``value`` (a literal: its decimals; else its type ``vtype``) that has
    fewer decimals than the decimal or money type ``union`` of a result, set-operation or VALUES edge: PostgreSQL
    keeps the scale of each numeric value (``CASE .. THEN 1 ELSE 2.50 END`` shows 1 and 2.50, ``SELECT 1 UNION ALL
    SELECT 2.5`` shows 1), SQL Server converts every value to the union type (1.00; 1.0)."""
    x = _x()
    if not rc.postgres or union is None or x.kind(union) not in ("decimal", "money"):
        return False
    target = x.ps_of(union)
    if target is None or target[1] == 0:
        return False
    number = x.number_value(value) if value is not None else None
    if number is not None:
        return max(-number.as_tuple().exponent, 0) < target[1]
    own = x.ps_of(vtype) if vtype is not None and x.kind(vtype) in ("int", "decimal", "money") else None
    return own is not None and own[1] < target[1]


def _text_changes(child, source, required, context):
    """A text value of ``source`` into the text type ``required``: only the first-type rule (ISNULL, the LAG
    default) changes it (a shorter length cuts it, a char type pads it, a Unicode value into a non-Unicode type is
    converted); a result of CASE, COALESCE, IIF has the longest length (X11 pads the char branches)."""
    x = _x()
    if context != "first":
        return False
    if required.this in (T.CHAR, T.NCHAR) and not x._same_type(source, required):
        return True
    if source.this in x.UNICODE_TYPES and required.this not in x.UNICODE_TYPES:
        return True
    length, size = x.text_length(required), x.text_length(source)
    if x.str_literal(child):
        size = len(x.literal_text(child))
    if not isinstance(length, int):
        return False
    return not isinstance(size, int) or size > length


def _date_changes(source, required):
    """A date value of ``source`` into the date type ``required`` changes: a range (date into datetime or
    smalldatetime; datetime2 into datetime), the 1/300 s grid (datetime into datetime2: .997 is .9966667), the
    minute (into smalldatetime), the day (into date) or the fraction digits."""
    s, r = source.this, required.this
    if s == r:
        return r in FINE_TYPES and _fraction(source) > _fraction(required)
    if r == T.DATE:
        return True
    if r == T.SMALLDATETIME:
        return True
    if r == T.DATETIME:
        return s != T.SMALLDATETIME
    if r in FINE_TYPES:
        return s in GRID_TYPES or r == T.TIMESTAMPTZ or (s in FINE_TYPES and _fraction(source) > _fraction(required))
    return True


def changes(child, source, required, context, rc):
    """True when SQL Server's conversion of ``child`` (a value of ``source``) to ``required`` in a result context
    (``RESULT_CONTEXTS``) changes the value or its form on the target: the rules of ``tsql_expr.union_lossy`` (a
    decimal scale or integral part that the union type lowers, a decimal or float into money, the datetime grid
    into datetime2, more fraction digits), a number of a narrower type (an int literal keeps its value when it fits),
    a decimal into an integer type (truncation), a number into bit, a bit on PostgreSQL (a boolean there), a date
    range (``_date_changes``), a text of the first-type rule (``_text_changes``) and every conversion between two
    families. On PostgreSQL also an exact number with fewer decimals than the decimal or money result
    (``_short_scale``: PostgreSQL shows each numeric value with its own scale, SQL Server converts it, so
    ``ISNULL(decimal(7,2), 0)`` shows 0.00 there). A decimal, money or float value into an integer type changes
    also when its value fits: its own type would set the type of the target node (COALESCE of a NUMBER(19) and the
    BINARY_DOUBLE 1E0D is a BINARY_DOUBLE on Oracle and loses the digits of a bigint)."""
    x = _x()
    ks, kr = x.kind(source), x.kind(required)
    value = x.number_value(child)
    if ks == "bit" and kr in NUMBER_KINDS:
        return rc.postgres
    if kr == "bit":
        return ks != "bit"
    if kr == "int" and ks in NUMBER_KINDS:
        if ks != "int":
            return True
        if value is not None:
            return not _int_fits(value, required)
        return x.INT_RANK.get(source.this, 3) > x.INT_RANK.get(required.this, 3)
    if kr in ("decimal", "money") and ks in ("int", "decimal", "money"):
        if _short_scale(child, source, required, rc):
            return True
        if value is not None:
            return not _decimal_fits(value, required)
        sp, ss = x.ps_of(source)
        p, s = x.ps_of(required)
        return ss > s or sp - ss > p - s
    if kr in ("decimal", "money") and ks == "float":
        return True
    if kr == "float" and ks in NUMBER_KINDS:
        return False
    if ks == kr == "text":
        return _text_changes(child, source, required, context)
    if ks == kr == "date":
        return _date_changes(source, required)
    if ks == kr == "time":
        return _fraction(source) > _fraction(required)
    if ks == kr:
        return False
    return True


def _compare_same(source, required):
    """True for a comparison edge that the target compares as SQL Server does without a conversion: one family,
    two number families (bit with them: X15 owns the bit comparisons), two date values (D14 decides the datetime
    pairs before). A text compared with a bit converts to bit on SQL Server ('NaN' raises Msg 245, '17' is 1): the
    child recipe of the text to bit; a text literal stays with X15 (``plan``), which writes it in
    the form of the bit operand (a bit variable is an integer on PostgreSQL)."""
    x = _x()
    ks, kr = x.kind(source), x.kind(required)
    numbers = NUMBER_KINDS + ("bit",)
    if ks in numbers and kr in numbers:
        return True
    if ks in DATE_KINDS and kr in DATE_KINDS:
        return True
    if "bit" in (ks, kr):
        return "text" not in (ks, kr)
    return ks == kr


def _dto_mix(source, required):
    return (source.this == T.TIMESTAMPTZ) != (required.this == T.TIMESTAMPTZ) and \
        _x().kind(source) in DATE_KINDS and _x().kind(required) in DATE_KINDS


def _what(dtype):
    return _x()._type_text(dtype)


TIME_COMPARE = ("SQL Server raises Msg 402 (the data types %s and %s are incompatible in the %s comparison: a time "
                "value compares only with a time value)")


def plan(edge, rc):
    """The decision of ``edge``: (decision, entry, reason); see the module text. A D14 pair and the X14 operands are
    decided by their handlers before."""
    x = _x()
    child, source, required, context = edge.child, edge.source, edge.required, edge.context
    if _is_null(child):
        return "identity", None, None
    if source is None or required is None:
        if source is None and _typed_statement(rc) and not x.made(child) and not child.meta_get("tsql_raw"):
            return "refuse", None, UNKNOWN_CHILD % (child.sql(dialect="tsql")[:60], context, type(edge.parent).__name__)
        return "identity", None, "unknown"
    if tsql_convert.type_key(source) == tsql_convert.type_key(required):
        return "identity", None, None
    literal = x.str_literal(child)
    if context in COMPARE_CONTEXTS and {x.kind(source), x.kind(required)} == {"date", "time"} \
            and (source.this == T.TIME) != (required.this == T.TIME):
        return "refuse", None, TIME_COMPARE % (_what(source), _what(required), context)
    if context in COMPARE_CONTEXTS:
        if _compare_same(source, required):
            if _dto_mix(source, required) and not literal:
                return "refuse", None, DTO_DETAIL % (_what(source), _what(required), context)
            return "identity", None, None
    elif context == "arithmetic":
        if x.kind(source) == "bit" and x.kind(required) in NUMBER_KINDS and rc.postgres:
            pass
        else:
            return "identity", None, None
    elif context == "like":
        if x.kind(source) == "text":
            return "identity", None, None
    elif not changes(child, source, required, context, rc) and not _greatest_date(edge, rc):
        return "identity", None, None
    if _dto_mix(source, required) and not literal:
        return "refuse", None, DTO_DETAIL % (_what(source), _what(required), context)
    kr = x.kind(required)
    if literal and kr == "uuid":
        return "literal", None, "X24"
    if edge.shape == "literal" and kr in ("int", "decimal", "money", "bit", "text"):
        folded = fold_literal(child, required, rc)
        if folded is not None and folded[0] == "refuse":
            if context in LAZY_CONTEXTS:
                return "literal", None, "raise"
            return "refuse", None, folded[1]
        if folded is not None:
            return "literal", None, "fold"
    if literal and kr in DATE_KINDS and (isinstance(edge.parent, L01_PARENTS) or _choose(edge.parent)):
        return "literal", None, "L01"
    entry = lookup(source, required, context, edge.shape, rc)
    if entry is None:
        return "refuse", None, NOT_CERTIFIED % (_what(source), _what(required), context, rc.target, rc.mode)
    if entry.recipe == tsql_convert.RECIPE_REFUSE:
        return "refuse", entry, REFUSED % (_what(source), _what(required), context,
                                           entry.validation or "the conversion table refuses it")
    return "child", entry, None


def _typed_statement(rc):
    """True for a statement whose tables the catalogue types (P7 typed it and no table is untyped, W19): there an edge
    whose child has no known type is refused; a statement with an untyped table keeps such an edge as an identity edge
    of unknown type."""
    return bool(getattr(rc, "typed", False)) and not getattr(rc, "untyped_tables", None)


def _greatest_date(edge, rc):
    """True on Oracle for a date or time argument of GREATEST or LEAST whose type is not the result type: Oracle
    converts every argument to the type of the first one, SQL Server to the type of highest precedence, so the
    argument gets the child recipe (X30 refuses a mix of date types that is left)."""
    return bool(getattr(rc, "oracle", False)) and isinstance(edge.parent, (exp.Greatest, exp.Least)) \
        and _x().kind(edge.source) in DATE_KINDS


def implicit_cast(value, required, context, shape=None):
    """The child recipe: ``CAST(value AS <required>)`` of the T-SQL tree, typed and marked ``tsql_cast_src`` =
    "implicit:<context>" and ``tsql_edge_shape`` = the shape of the edge (``shape_of`` of the T-SQL child), which
    ``tsql_expr.lower_cast`` lowers through the edge table with the same context and shape as ``plan``."""
    x = _x()
    cast = x.set_type(exp.Cast(this=value, to=required.copy()), required.copy())
    cast.meta["tsql_cast_src"] = "implicit:" + context
    cast.meta["tsql_edge_shape"] = shape or shape_of(value)
    return cast


def cast_shape(node, value):
    """The shape of the lookup of the conversion owner for the cast ``node`` of ``value``: the edge shape of a cast
    of the edge pass (``implicit_cast``), else ``shape_of(value)`` (a CAST, TRY_CAST, CONVERT, TRY_CONVERT of the
    user's text), and ``write_shape(value)`` for an assignment of the conversion point."""
    shape = node.meta_get("tsql_edge_shape") if hasattr(node, "meta_get") else None
    if shape in SHAPES:
        return shape
    if hasattr(node, "meta_get") and node.meta_get("tsql_cast_src") == "assign":
        return write_shape(value)
    return shape_of(value)


def write_shape(value):
    """The shape of a value written into a column (the "assign" lookup): ``shape_of``, but the value of a variable
    (V01 marks its root ``tsql_v01_value``) is an expression, also when V01 wrote it as a literal, as the write set
    and the read-CAST matrix measure a variable."""
    inner = value
    while isinstance(inner, exp.Paren):
        inner = inner.this
    if inner is not None and inner.meta.get("tsql_v01_value"):
        return "expression"
    return shape_of(value)


GUARD_TEXT = "'The conversion of a date or time value to %s resulted in an out-of-range value: '"
GUARD_LOW = {T.DATETIME: "1753-01-01", T.SMALLDATETIME: "1900-01-01"}


def needs_guard(source, required, context):
    """True when the conversion of a date or datetime2 value (``source``) to datetime or smalldatetime
    (``required``) of a result context or an assignment (``GUARD_CONTEXTS``) gets ``range_guard``."""
    return context in GUARD_CONTEXTS and source is not None and required is not None \
        and source.this in (T.DATE, T.DATETIME2) and required.this in GRID_TYPES


def range_guard(value, required, rc):
    """The range guard of policy E3 around the lowered date or datetime2 ``value`` that a result
    edge converts to datetime or smalldatetime (``required``), typed as ``value``: below 1753-01-01 (smalldatetime:
    1900-01-01) and, for smalldatetime, from 2079-06-06 23:59:30 it raises an error of the conversion class where
    SQL Server raises Msg 242 (Oracle ORA-01722, PostgreSQL invalid input syntax, after a STABLE zero so that the
    error waits for the run time); a datetime2 value at or after 9999-12-31 23:59:59.998333 into datetime is
    9999-12-31 23:59:59.997, the value that SQL Server gives. The D14 cast lowers the guarded value. A random or
    sequence value in ``value`` is refused (the guard names it several times)."""
    from . import tsql_dates
    x = _x()
    vtype = x.sql_type(value)
    if vtype is None or vtype.this not in (T.DATE, T.DATETIME2) or required.this not in GRID_TYPES:
        return value
    if _volatile(value, rc):
        _refuse_copy(value, "the range guard of a datetime conversion", rc)
        return value
    date = vtype.this == T.DATE
    low = GUARD_LOW[required.this]
    message = GUARD_TEXT % ("datetime" if required.this == T.DATETIME else "smalldatetime")
    if rc.oracle:
        raised = tsql_dates.o_raise([message, " || TO_CHAR(", value, ", 'YYYY-MM-DD')"], date=date)
    else:
        raised = ["CAST(", message, " || CAST(", value, " AS TEXT) || SUBSTR('x', 1, 0 * PG_BACKEND_PID()) AS ",
                  "DATE" if date else "TIMESTAMP", ")"]
    pieces = ["CASE WHEN ", value, " < ", ("DATE '%s'" % low) if date else ("TIMESTAMP '%s 00:00:00'" % low),
              " THEN ", raised]
    if required.this == T.SMALLDATETIME:
        pieces += [" WHEN ", value, " >= ", "DATE '2079-06-07'" if date else "TIMESTAMP '2079-06-06 23:59:30'",
                   " THEN ", raised]
    elif not date:
        pieces += [" WHEN ", value, " >= TIMESTAMP '9999-12-31 23:59:59.998333' THEN TIMESTAMP "
                   "'9999-12-31 23:59:59.997'"]
    pieces += [" ELSE ", value, " END"]
    return tsql_dates._node(pieces, vtype.sql(dialect="tsql"), atomic=True, ora="DATE" if date else "TIMESTAMP")


def implicit_context(node):
    """The edge context of a cast of the edge pass (``tsql_cast_src`` "implicit:<context>"), else None."""
    source = node.meta_get("tsql_cast_src") if hasattr(node, "meta_get") else None
    if isinstance(source, str) and source.startswith("implicit:"):
        return source.split(":", 1)[1]
    return None


def fold_uuid(node, rc):
    """The uniqueidentifier literal fold (the family fold of the edge pass; it replaces ``tsql_expr._uuid_literal``):
    the text literal ``node`` as SQL Server converts it next to a uniqueidentifier value: the guid at its start
    (``tsql_expr.uuid_text_value``), ``CAST('<guid>' AS UUID)`` on PostgreSQL (uuid_in reads more forms than SQL
    Server: 32 hex digits) and the upper-case text on Oracle (a uniqueidentifier is VARCHAR2(36) of the SQL Server
    text there); R25 (Msg 8169) for a text that is not one."""
    x = _x()
    text = x.literal_text(node)
    guid = x.uuid_text_value(text)
    if guid is None:
        rc.refuse("R25", node=node, detail="'%s' next to a uniqueidentifier value: SQL Server converts the text and "
                  "raises Msg 8169 (it is not a uniqueidentifier text)" % text[:40])
        return None
    if rc.postgres:
        return x.own(exp.Cast(this=x.lit(guid), to=exp.DataType.build("UUID", dialect="postgres")), "X24",
                     "uniqueidentifier")
    return x.own(x.lit(guid.upper()), "X24", "uniqueidentifier")


def source_type(node, rc):
    """The T-SQL type of a child of an edge: ``sql_type``, or for a clock function that the type owner types only
    after D01 (GETDATE and CURRENT_TIMESTAMP datetime, SYSDATETIME datetime2(7), SYSDATETIMEOFFSET datetimeoffset(7)
    ..) the type of its D rule kind (``tsql_dates.kind_of``): ``ISNULL(due_date, GETDATE())`` is a date."""
    x = _x()
    if node is None or _bare_null(node):
        return None
    dtype = x.sql_type(node)
    if dtype is not None:
        return dtype
    inner = node
    while isinstance(inner, exp.Paren):
        inner = inner.this
    from . import tsql_dates
    if isinstance(inner, (exp.CurrentTimestamp, exp.CurrentTimestampLTZ)) or x.tsql_name(inner) in tsql_dates.CLOCKS:
        kind, digits = tsql_dates.kind_of(inner, rc)
        if kind is not None:
            return x.build_type(tsql_dates.type_text(kind, digits))
    return None


def _precedence(nodes, rc):
    """``tsql_expr._precedence_type`` of ``nodes`` with the types of ``source_type``."""
    x = _x()
    nodes = [n for n in nodes if n is not None]
    return x._precedence_type(nodes, vtypes={id(n): source_type(n, rc) for n in nodes})


def _unknown_mix(node, values, rc):
    """Fail closed for edges whose required type the owner does not know (no type of highest precedence for
    ``values``): in a typed statement, values of two or more known families (one outside the precedence list, such as
    xml or sql_variant, or a value of unknown type next to two families) are refused (R25), because SQL Server
    converts them to a type that the translation cannot name; True then. A value of unknown type in a typed statement
    is refused too. Else (a
    statement with an untyped table, W19) the edges stay identity edges of unknown type."""
    x = _x()
    kinds = {x._kind_from(v, source_type(v, rc)) for v in values if v is not None and not _is_null(v)} - {None, "null"}
    if len(kinds) > 1 and getattr(rc, "typed", False):
        rc.refuse("R25", node=node, detail=UNKNOWN_RESULT % (type(node).__name__, ", ".join(sorted(kinds))))
        return True
    return _unknown_child(node, values, "implicit", rc)


def _unknown_child(node, values, context, rc):
    """R25 (and True) when a value of ``values`` that is no NULL and that no rule made has no known type
    (``source_type``) in a typed statement (``_typed_statement``): the edge needs its type; False else."""
    x = _x()
    for value in values:
        if value is None or _is_null(value) or x.made(value) or value.meta_get("tsql_raw"):
            continue
        if source_type(value, rc) is None and _typed_statement(rc):
            rc.refuse("R25", node=node, detail=UNKNOWN_CHILD % (value.sql(dialect="tsql")[:60], context,
                                                                type(node).__name__))
            return True
    return False


DECIMAL_TEXT = re.compile(r"\s*[+-]?(\d+\.?\d*|\.\d+)\s*")
OVERFLOW = ("SQL Server raises Msg %s (the constant %s does not fit %s, the type that the %s edge converts it to)")


def _int_overflow(text, number, required):
    """The SQL Server message of an integer constant out of the range of ``required``: a text into tinyint or
    smallint Msg 244, into int Msg 248, into bigint Msg 8114; an integer number into tinyint or smallint Msg 220;
    another number Msg 8115."""
    if text is not None:
        return {T.TINYINT: "244", T.UTINYINT: "244", T.SMALLINT: "244", T.BIGINT: "8114"}.get(required.this, "248")
    if number == number.to_integral_value() and -2147483648 <= number <= 2147483647 \
            and required.this in (T.TINYINT, T.UTINYINT, T.SMALLINT):
        return "220"
    return "8115"


def fold_literal(child, required, rc):
    """The validating literal fold of the number, bit and text families (the family folds of the edge pass; they
    replace ``tsql_expr._fold_number_text`` and ``_literal_for_type``): the literal ``child`` (a number literal, also
    negative, or a text literal) converted now to ``required`` as SQL Server converts the constant, with the range
    check at full precision (the 400-digit context of ``tsql.translate``): ("literal", node) with the folded node,
    typed ``required`` and made by E01; ("refuse", reason) where SQL Server raises for the constant; None when the
    fold does not take the literal (a text that SQL Server cannot
    read as that type converts at run time through the child recipe of ``lower_cast``, which raises where SQL Server
    raises). An integer type truncates a decimal; a decimal or money type rounds half away from zero at its scale; a
    bit is n <> 0 or the text 'true' / 'false' / an integer text; a text type takes the text of an integer or a
    decimal literal (cut, padded to char(n), '*' for an integer that is too long for a non-Unicode type) or the first
    characters of a text."""
    x = _x()
    kr = x.kind(required)
    text = x.literal_text(child) if x.str_literal(child) else None
    number = x.number_value(child) if text is None else None
    if text is None and number is None:
        return None
    if number is not None and _inexact_literal(child):
        return None
    tsql = required.sql(dialect="tsql")
    if kr == "int":
        if number is not None:
            value = int(number)
        else:
            value = x.int_text_value(text, T.BIGINT)
            if value is None:
                return None
        low, high = x.INT_RANGES.get(required.this, x.INT_RANGES[T.INT])
        if not low <= value <= high:
            return "refuse", OVERFLOW % (_int_overflow(text, number, required), (text or str(number))[:40],
                                         _what(required), "implicit")
        return "literal", x.own(x.num(value), EDGE_RULE, tsql)
    if kr in ("decimal", "money"):
        if number is None:
            if not DECIMAL_TEXT.fullmatch(text):
                return None
            number = Decimal(text.strip())
        ps = x.ps_of(required)
        if ps is None:
            return None
        p, scale = ps
        rounded = number.copy_abs().quantize(Decimal(1).scaleb(-scale), rounding=ROUND_HALF_UP).copy_sign(number)
        if required.this in (T.MONEY, T.SMALLMONEY):
            low, high = x.MONEY_TRY_RANGE[required.this][1:]
            fits = low <= rounded <= high
        else:
            fits = rounded.copy_abs() < Decimal(10) ** (p - scale)
        if not fits:
            return "refuse", OVERFLOW % ("8115", (text or str(number))[:40], _what(required), "implicit")
        return "literal", x.own(x.num(rounded), EDGE_RULE, tsql)
    if kr == "bit":
        flag = (number != 0) if number is not None else x.bit_text_flag(text)
        if flag is None:
            return None
        return "literal", x.bit_literal(flag, rc)
    if kr == "text":
        length = x.text_length(required)
        fixed = required.this in (T.CHAR, T.NCHAR)
        if number is not None:
            source = x._num_text(child)
            if source is None or re.search(r"[eE]", source):
                return None
            source = _number_text(number, source)
            if isinstance(length, int) and len(source) > length:
                if "." in source or required.this in x.UNICODE_TYPES:
                    return "refuse", OVERFLOW % ("8115", source[:40], _what(required), "implicit")
                return "literal", x.own(x.lit("*"), EDGE_RULE, tsql)
        else:
            if not text.isascii() and required.this not in x.UNICODE_TYPES:
                return None
            source = text[:length] if isinstance(length, int) else text
        if fixed and isinstance(length, int):
            source = source.ljust(length)
        return "literal", x.own(x.lit(source), EDGE_RULE, tsql, nonnull=True)
    return None


def fold_raise(child, required, rc):
    """The run-time error of a literal that SQL Server cannot convert to ``required`` in a lazy edge
   : an error of the class of the SQL Server message
    (``fold_literal``) when the target reads the branch, typed ``required`` and made by E01: Msg 8114 (a text into
    bigint) a conversion error (``tsql_expr.raise_text``), the others an overflow (``tsql_expr.raise_overflow``). A
    VALUES row stays refused."""
    x = _x()
    folded = fold_literal(child, required, rc)
    found = re.search(r"Msg (\d+)", folded[1] if folded is not None else "")
    target = x.target_type(required, rc).sql(dialect="oracle" if rc.oracle else "postgres")
    value = child.copy()
    if found is not None and found.group(1) == "8114":
        text = value if x.str_literal(value) else x.lit(value.sql(dialect="tsql"))
        node = x.raise_text(text, rc, target)
    else:
        node = x.raise_overflow(value, rc, "TEXT" if x.kind(required) == "text" else target)
    return x.own(node, EDGE_RULE, required.sql(dialect="tsql"), strict=True)


def _inexact_literal(child):
    """True for a float literal (its value is the double of the text: 1.005E0 is 1.00499..) or a money literal ($2.7
    rounds into an int, a decimal literal truncates): the literal fold does not take them, the child recipe of
    ``lower_cast`` converts them as the explicit CAST does."""
    x = _x()
    inner = child
    while isinstance(inner, (exp.Paren, exp.Neg)):
        inner = inner.this
    return x.float_literal(inner) or bool(inner.meta_get("tsql_money")) or x.kind(x.sql_type(child)) in (
        "money", "float")


def _number_text(number, source):
    """The text that SQL Server gives the number literal ``source`` of value ``number`` in a text type: an integer
    without its leading zeros (05 is '5'), a decimal with the digits of its scale and no leading zeros or sign of
    zero (007.50 is '7.50', -0.0 is '0.0'), in fixed-point notation."""
    if "." not in source:
        return str(int(number))
    text = format(number, "f")
    return text[1:] if number == 0 and text.startswith("-") else text


def _apply(edge, ledger, rc, wrap=None, form=None):
    """Record ``edge``, decide it (unless it is decided) and apply its recipe: a refusal refuses, a child recipe
    wraps the child (``wrap``: the wrapper of a select-list value), a uniqueidentifier literal folds. ``form``: the
    PostgreSQL form of the bit values of the group of the edge (``pg_bit_form``): a child converted to bit in an
    "int" group is 1 or 0, not a boolean."""
    x = _x()
    integer = form == "int" and edge.required is not None and x.kind(edge.required) == "bit"
    edge = ledger.record(edge)
    if edge.decision is None:
        decision, entry, reason = plan(edge, rc)
        if decision == "literal":
            ledger.decide(edge, "literal", reason=reason)
        else:
            ledger.decide(edge, decision, entry=entry, reason=reason)
    if edge.decision == "refuse":
        rc.refuse("R25", node=edge.parent, detail=edge.reason)
        return edge
    if edge.decision == "child":
        build = wrap or x.wrap_in_place
        if integer:
            build(edge.child, lambda v, r=edge.required, c=edge.context, h=edge.shape: x.own(exp.Cast(
                this=implicit_cast(v, r, c, h), to=exp.DataType.build("INT", dialect="postgres")), "X16", "int",
                strict=True))
        else:
            build(edge.child, lambda v, r=edge.required, c=edge.context, h=edge.shape: implicit_cast(v, r, c, h))
        rc.applied(EDGE_RULE)
    elif edge.decision == "literal" and edge.reason == "fold":
        folded = fold_literal(edge.child, edge.required, rc)
        if folded is not None and folded[0] == "literal":
            if isinstance(folded[1], exp.Boolean) and integer:
                folded = "literal", x.own(x.num(1 if folded[1].this else 0), "X15", "bit")
            slot = edge.child.meta_get("tsql_slot")
            edge.child.replace(folded[1])
            if slot is not None:
                folded[1].meta["tsql_slot"] = slot
            rc.applied(EDGE_RULE)
    elif edge.decision == "literal" and edge.reason == "raise":
        new = fold_raise(edge.child, edge.required, rc)
        slot = edge.child.meta_get("tsql_slot")
        edge.child.replace(new)
        if slot is not None:
            new.meta["tsql_slot"] = slot
        rc.applied(EDGE_RULE)
    elif edge.decision == "literal" and edge.reason == "X24":
        new = fold_uuid(edge.child, rc)
        if new is not None:
            slot = edge.child.meta_get("tsql_slot")
            edge.child.replace(new)
            if slot is not None:
                new.meta["tsql_slot"] = slot
            rc.applied(EDGE_RULE)
    return edge


def pg_bit_form(values, rc):
    """The one owner of the physical form of the bit values of an edge group on PostgreSQL: the operands of a comparison, IN,
BETWEEN, ANY and
    ALL, the results of CASE, IIF, CHOOSE, COALESCE, ISNULL and NULLIF, the rows of a column of a set operation or a
    VALUES list. "int" when every bit value of the group is an integer there (``tsql_expr.bit_boolean`` false: a bit
    variable value, also a NULL one, a number, a CASE of numbers, a scalar subquery of one, arithmetic:
    ``tsql_expr._pg_integer_form``), "bool" when one is a boolean (a bit column, a CAST to bit, a comparison); None
    on Oracle or for a group with no bit value (a bare NULL takes the form of the others). A child that
    converts to bit takes the form of its group (``_apply``), and in a "bool" group the integer values take
    ``CAST(v AS BOOLEAN)`` (``pg_bit_settle``): PostgreSQL raises for an integer next to a boolean."""
    if not rc.postgres:
        return None
    x = _x()
    bits = [v for v in values if v is not None and not isinstance(v, exp.Null) and x.bit_value(v)]
    if not bits:
        return None
    return "bool" if any(x.bit_boolean(v, rc) for v in bits) else "int"


def pg_bit_settle(values, form, rc, wrap=None):
    """In a "bool" group (``pg_bit_form``) the bit values that are integers on PostgreSQL take ``CAST(v AS
    BOOLEAN)`` (``wrap``: the wrapper of a select-list value); the constant 1 or 0 of a bit (a folded bit variable)
    is TRUE or FALSE."""
    if form != "bool":
        return
    x = _x()
    build = wrap or x.wrap_in_place
    for value in values:
        if value is None or isinstance(value, exp.Null) or value.parent is None or not x.bit_value(value) \
                or x.bit_boolean(value, rc):
            continue
        build(value, lambda v: x.own(_pg_boolean_of(v), "X16", "bit", strict=True))
        rc.applied("X16")


def _stored_query(root):
    """The query whose columns a statement stores as new columns: the select of SELECT .. INTO (also a set operation
    whose first select has INTO), of CREATE VIEW and of ALTER VIEW; else None."""
    if isinstance(root, exp.Create) and (root.kind or "").upper() == "VIEW" and isinstance(root.expression,
                                                                                         exp.Query):
        return root.expression
    if isinstance(root, exp.Alter) and (root.args.get("kind") or "").upper() == "VIEW":
        actions = root.args.get("actions") or ()
        return actions[0] if len(actions) == 1 and isinstance(actions[0], exp.Query) else None
    first = root
    while isinstance(first, exp.SetOperation):
        first = first.this
    if isinstance(first, exp.Select) and first.args.get("into") is not None:
        return root
    return None


def _stored_columns(query):
    """[[the values of one stored column], ..] of ``query`` with the T-SQL type of each column: the items of a select,
    the rows of a set operation (``tsql_expr.set_operation_types``)."""
    x = _x()
    if isinstance(query, exp.Select):
        values = [item.this if isinstance(item, exp.Alias) else item for item in query.expressions]
        return [([value], x.sql_type(value)) for value in values if not isinstance(value, exp.Star)
                and not (isinstance(value, exp.Column) and isinstance(value.this, exp.Star))]
    typed = x.set_operation_types(query) if isinstance(query, exp.SetOperation) else None
    if typed is None or typed.rows is None:
        return []
    return [([row[index] for row in typed.rows], dtype) for index, dtype in enumerate(typed.types)]


def storage_bits(root, rc):
    """A bit column that SELECT .. INTO, CREATE VIEW or ALTER VIEW stores: the column of the target is the bit column of a
created table.
    PostgreSQL: boolean, so the integer form of a bit value (a bit variable, ~, & | ^ of a bit, a CASE of 1 and 0)
    takes ``CAST(v AS BOOLEAN)`` (``pg_bit_settle``; it made an INTEGER column). Oracle: NUMBER(1), so a bit value
    that is no catalogue bit column takes ``CAST(v AS NUMBER(1))`` (CREATE TABLE AS SELECT and a view made a NUMBER
    column)."""
    query = _stored_query(root)
    if query is None:
        return
    x = _x()
    for values, dtype in _stored_columns(query):
        if x.kind(dtype) != "bit":
            continue
        bits = [v for v in values if v is not None and not isinstance(v, exp.Null) and v.parent is not None
                and x.bit_value(v)]
        if rc.postgres:
            pg_bit_settle(bits, "bool", rc, wrap=x._wrap_value)
            continue
        for value in bits:
            if _is_null(value) or (isinstance(value, exp.Column) and rc.column(value) is not None):
                continue
            x._wrap_value(value, lambda v: x.own(exp.Cast(this=v, to=exp.DataType.build("NUMBER(1)",
                                                                                        dialect="oracle")),
                                                 "X16", "bit", strict=True))
            rc.applied("X16")


def _pg_boolean_of(value):
    """The PostgreSQL boolean of the integer bit value ``value``: TRUE or FALSE for the number 1 or 0, else
    ``CAST(value AS BOOLEAN)``."""
    bare = value
    while isinstance(bare, exp.Paren):
        bare = bare.this
    if isinstance(bare, exp.Literal) and not bare.is_string and bare.name in ("0", "1"):
        return exp.Boolean(this=bare.name == "1")
    return exp.Cast(this=value, to=exp.DataType.build("BOOLEAN", dialect="postgres"))


def compare_required(source, required, context):
    """The type that SQL Server converts a text value to in a comparison context (``COMPARE_CONTEXTS``), where it is
    not the CAST to the type of highest precedence: a text compared with a tinyint or smallint is read as an int
    ('256' = CAST(1 AS tinyint) is false, '1.5'
    raises Msg 245 "to data type int"), a text compared with a time, datetime2 or datetimeoffset value is read with 7
    fraction digits ('13:45:10.1234567' > CAST('13:45:10.123' AS time(3))). Every other type is the CAST type."""
    x = _x()
    if context not in COMPARE_CONTEXTS or source is None or required is None or x.kind(source) != "text":
        return required
    if required.this in (T.TINYINT, T.UTINYINT, T.SMALLINT):
        return x.build_type("int")
    if required.this in (T.TIME, T.DATETIME2, T.TIMESTAMPTZ) and _fraction(required) < 7:
        return x.build_type({T.TIME: "time(7)", T.DATETIME2: "datetime2(7)"}.get(required.this, "datetimeoffset(7)"))
    return required


def _edge(parent, slot, index, child, context, required, rc):
    source = source_type(child, rc)
    return Edge(parent, slot, index, child, context, source=source, required=compare_required(source, required,
                                                                                              context),
                shape=shape_of(child))


def _settle(edges, ledger, rc, group=()):
    """Decide and apply ``edges`` (one child converts once: the second edge of the same child gives its decision).
    A second edge of the same child that needs another type where the first converts it (a child recipe or a literal
    fold) is refused (R25): the caller must split the node into its comparisons (``_converts_apart``). The children
    and the values of ``group`` (the values of the group that are no edge: the first argument of ISNULL, the value of
    LAG) take the PostgreSQL bit form of the group (``pg_bit_form``)."""
    values = []
    for value in list(group) + [edge.child for edge in edges]:
        if value is not None and all(value is not v for v in values):
            values.append(value)
    form = pg_bit_form(values, rc)
    _settle_edges(edges, ledger, rc, form)
    pg_bit_settle(values, form, rc)


def _settle_edges(edges, ledger, rc, form):
    done = {}
    for edge in edges:
        first = done.get(id(edge.child))
        if first is not None:
            if first.decision in APART_DECISIONS and edge.required is not None and first.required is not None \
                    and tsql_convert.type_key(edge.required) != tsql_convert.type_key(first.required):
                rc.refuse("R25", node=edge.parent, detail=TWO_WAYS % (edge.child.sql(dialect="tsql")[:60],
                                                                     _what(first.required), _what(edge.required)))
                return
            recorded = ledger.record(edge)
            if recorded.decision is None:
                ledger.decide(recorded, first.decision, entry=first.entry, obligation=first.obligation,
                              reason=first.reason)
            continue
        done[id(edge.child)] = _apply(edge, ledger, rc, form=form)


APART_DECISIONS = ("child", "literal")
TWO_WAYS = "SQL Server converts %s to %s in one comparison and to %s in another"


def _converts_apart(node, slot, child, context, types, rc):
    """True when ``child`` converts in two ways under the required ``types`` of its comparisons (context
    ``context``): the decisions differ, or two child recipes or literal folds have different target types (a literal
    folds to the value of its own type: '1.4' is 1 as decimal(2,0) and 1.4 as decimal(2,1))."""
    source = source_type(child, rc)
    keys = set()
    for k, required in enumerate(types):
        required = compare_required(source, required, context)
        decision = plan(Edge(node, slot, k, child, context, source=source, required=required, shape=shape_of(child)),
                        rc)[0]
        keys.add((decision, tsql_convert.type_key(required) if decision in APART_DECISIONS else None))
    return len(keys) > 1


def _volatile(node, rc):
    x = _x()
    return any(x.volatile_counts(node, rc))


def _refuse_copy(node, what, rc):
    rc.refuse("R25", node=node, detail=COPY_DETAIL % (what, node.sql(dialect="tsql")[:60]))


def _d14_pair(a, b, rc):
    """True when ``a`` and ``b`` are a D14 pair: one a datetime on the 1/300 s grid, the other a datetime2, time or
    datetimeoffset value (``tsql_dates._grid_value`` and ``_fine_value``, the classification of D14 itself)."""
    from . import tsql_dates
    if _is_null(a) or _is_null(b):
        return False
    if (tsql_dates.kind_of(a, rc)[0] == "time") != (tsql_dates.kind_of(b, rc)[0] == "time"):
        return False
    return (tsql_dates._grid_value(a, rc) and tsql_dates._fine_value(b, rc)) or \
        (tsql_dates._grid_value(b, rc) and tsql_dates._fine_value(a, rc))


def _owe(parent, slot, index, child, context, required, rule, ledger, rc):
    edge = ledger.record(_edge(parent, slot, index, child, context, required, rc))
    if edge.decision is None:
        ledger.decide(edge, "parent", obligation=rule)
    return edge


def _quantified(node):
    """The SELECT of ``ANY`` / ``ALL`` / ``SOME (subquery)``, else None."""
    if isinstance(node, (exp.Any, exp.All)):
        inner = node.this
        while isinstance(inner, (exp.Subquery, exp.Paren)):
            inner = inner.this
        return inner
    return None


def _output(query):
    """The one output value of a subquery (an ``exp.Select`` with one item that is no ``*``), else None."""
    x = _x()
    while isinstance(query, (exp.Subquery, exp.Paren)):
        query = query.this
    if not isinstance(query, exp.Select) or len(query.expressions) != 1 or x._star(query.expressions[0]):
        return None
    item = query.expressions[0]
    return item.this if isinstance(item, exp.Alias) else item


ROW_BOUND = ("the subquery of %s has %s and a row limit (TOP, OFFSET or FETCH): SQL Server converts its output after "
             "these row operations, and a conversion of the output inside the subquery changes its rows")


def row_bound(query, order=True):
    """The row operation of the subquery ``query`` that reads the value of its one output before a row limit (TOP,
    OFFSET, FETCH), else None (part 2, measured on SQL Server 2022:
    ``CAST(16777216 AS real) = ANY (SELECT DISTINCT n FROM (VALUES (16777216), (16777217)) AS t(n) ORDER BY 1 OFFSET
    1 ROWS)`` is true, the int 16777217 is converted after the OFFSET; with the CAST to real inside the select list
    PostgreSQL merged the two values in DISTINCT and the OFFSET removed the row). "DISTINCT"; with ``order``, also an
    ORDER BY key that names the output (its position, its alias or its column name: PostgreSQL reads a bare name as
    the output column, ``TOP 1 c .. ORDER BY 1`` of a text c sorted the converted numbers; ``ROW_BOUND_COLUMN`` for a
    bare column output that a key names, which ``_rename_output`` settles). Without a row limit the set of the
    converted values does not depend on these operations. A converter of the output of a quantified subquery refuses
    the form (R25) when the conversion changes the value (``_in_query``, X05)."""
    while isinstance(query, (exp.Subquery, exp.Paren)):
        query = query.this
    if not isinstance(query, exp.Select) or not (query.args.get("limit") or query.args.get("offset")):
        return None
    if query.args.get("distinct"):
        return "DISTINCT"
    if not order or len(query.expressions) != 1:
        return None
    item = query.expressions[0]
    alias = item.alias.lower() if isinstance(item, exp.Alias) and item.alias else None
    column = item.name.lower() if isinstance(item, exp.Column) and item.name else None
    keys = [key.this if isinstance(key, exp.Ordered) else key
            for key in (query.args.get("order").expressions if query.args.get("order") else ())]
    if any(isinstance(key, exp.Literal) and not key.is_string for key in keys):
        return "an ORDER BY position"
    names = [key.name.lower() for key in keys if isinstance(key, exp.Column) and not key.table]
    if alias is not None and alias in names:
        return "an ORDER BY key that names its output"
    if column is not None and column in names:
        return ROW_BOUND_COLUMN
    return None


ROW_BOUND_COLUMN = "an ORDER BY key that names its output column"
OUTPUT_ALIAS = "tsql_in_value"


def _rename_output(query):
    """Give the one output of ``query`` (a bare column that an ORDER BY key names) an alias of its own, so that the
    key reads the input column on both targets, as SQL Server sorts the value before its conversion (PostgreSQL
    reads a bare ORDER BY name as the output column first, and ``CAST(c AS INT)`` keeps the name c)."""
    while isinstance(query, (exp.Subquery, exp.Paren)):
        query = query.this
    item = query.expressions[0]
    query.set("expressions", [exp.Alias(this=item, alias=exp.to_identifier(OUTPUT_ALIAS))])


def _in_query(parent, subject, query, ledger, rc, slot):
    """IN (subquery), ANY, ALL, SOME: the subject and the output value of the subquery have the type of highest
    precedence of the two (context "in_query"); a D14 pair is refused, unless its datetime has no fraction (an Oracle
    DATE: ``tsql_dates.dt_exact`` gives None, the exact value is the value). A set operation: ``_in_set_operation``."""
    if setop_outputs(query) is not None:
        _in_set_operation(parent, subject, query, ledger, rc)
        return
    value = _output(query)
    star = value is None and _star_query(query)
    if star:
        value = star_output(query, rc)
        if value is None:
            rc.refuse("R25", node=parent, detail=STAR_OUTPUT % quantifier(parent))
            return
    if value is None:
        return
    if _quantified_d14(parent, subject, value, rc):
        return
    required = _precedence([subject, value], rc)
    if required is None and _unknown_mix(parent, [subject, value], rc):
        return
    edges = [_edge(parent, "this", 0, subject, "in_query", required, rc),
             _edge(parent, slot, 0, value, "in_query", required, rc)]
    if star:
        if plan(edges[1], rc)[0] != "identity":
            rc.refuse("R25", node=parent, detail=STAR_OUTPUT % quantifier(parent))
            return
        _settle(edges[:1], ledger, rc)
        return
    bound = row_bound(query)
    if bound is not None and plan(edges[1], rc)[0] == "child":
        if bound == ROW_BOUND_COLUMN:
            _rename_output(query)
            bound = row_bound(query)
        if bound is not None:
            rc.refuse("R25", node=parent, detail=ROW_BOUND % (quantifier(parent), bound))
            return
    _settle(edges, ledger, rc)


def _quantified_d14(parent, subject, value, rc):
    """Refuse (R25) and give True when ``subject`` and the output ``value`` of a quantified subquery are a D14 pair
    whose datetime has a fraction."""
    if not _d14_pair(subject, value, rc):
        return False
    from . import tsql_dates
    grid = subject if tsql_dates._grid_value(subject, rc) else value
    if tsql_dates.dt_exact(grid.copy(), rc) is None:
        return False
    rc.refuse("R25", node=parent, detail=QUANTIFIED_D14 % type(parent).__name__)
    return True


SETOP_CONVERTS = ("the subquery of %s is a set operation whose branch output %s converts from %s to %s: SQL Server "
                  "converts the output after the set operation, and the target compares the values of each branch in "
                  "its own way")


def setop_outputs(query, rc=None):
    """The one output value of each branch of the set operation ``query`` (UNION, INTERSECT, EXCEPT; through
    parentheses), from left to right; [] when a branch has no one output value; None when ``query`` is no set
    operation. With ``rc`` a branch whose output is ``*`` or ``t.*`` of one known column gives the stand-in of
    ``star_output``."""
    x = _x()
    while isinstance(query, (exp.Subquery, exp.Paren)):
        query = query.this
    if not isinstance(query, exp.SetOperation):
        return None
    values = []
    for leaf, _ in x.setop_leaves(x.setop_edges(query), query):
        value = _output(leaf)
        if value is None and rc is not None:
            value = star_output(leaf, rc)
        if value is None:
            return []
        values.append(value)
    return values


STAR_OUTPUT = ("the subquery of %s has the output * of a source whose one column is not known, or whose column "
               "converts to the compared type: the conversion cannot be put on *; name the column instead of *")


def _star_query(query):
    """True when the one output of the select ``query`` (through parentheses) is ``*`` or ``t.*`` of a FROM source
    (a * without FROM is Q01's: SQL Server Msg 263)."""
    while isinstance(query, (exp.Subquery, exp.Paren)):
        query = query.this
    return isinstance(query, exp.Select) and len(query.expressions) == 1 and _x()._star(query.expressions[0]) \
        and query.args.get("from_") is not None


def star_output(query, rc):
    """A stand-in for the one output of the select ``query`` that is ``*`` or ``t.*`` of one known column (the
    catalogue, a derived table, a CTE or VALUES: ``tsql_query._star_columns``): a column node of that name, typed
    with the T-SQL type of the column, that no tree holds; else None (part 2, so ``10 IN (SELECT * FROM (SELECT '10'
    AS c) AS t UNION SELECT '9')``
    and ``10 IN (SELECT * FROM (SELECT '10' AS c) AS t)`` got no in_query edge, and PostgreSQL raised "operator does
    not exist: integer = text"; SQL Server 2022 gives 1)."""
    if not _star_query(query):
        return None
    while isinstance(query, (exp.Subquery, exp.Paren)):
        query = query.this
    from . import tsql_query
    columns = tsql_query._star_columns(query.expressions[0], query, rc)
    if not columns or len(columns) != 1 or not columns[0][2]:
        return None
    qualifier, name, tsql, _ = columns[0]
    return _x().set_type(exp.column(name, qualifier), tsql)


def _setop_converts(value, source, required):
    """True when SQL Server's conversion of the set-operation output ``value`` (of ``source``) to the compared type
    ``required`` can change a value, merge two values or raise: every pair except one type, two text types, a wider
    integer type, an integer or decimal into a decimal that holds it (a number literal: its value), and an integer of
    the int range into float(53)."""
    x = _x()
    if source is None or required is None or tsql_convert.type_key(source) == tsql_convert.type_key(required):
        return False
    ks, kr = x.kind(source), x.kind(required)
    if ks == kr == "text":
        return False
    number = x.number_value(value) if ks in ("int", "decimal") else None
    rank = x.INT_RANK.get(source.this, 5) if ks == "int" else None
    if kr == "int" and rank is not None:
        return not _int_fits(number, required) if number is not None else rank > x.INT_RANK.get(required.this, 0)
    if kr == "decimal" and ks in ("int", "decimal"):
        if number is not None:
            return not _decimal_fits(number, required)
        sp, ss = x.ps_of(source)
        p, s = x.ps_of(required)
        return ss > s or sp - ss > p - s
    if kr == "float" and rank is not None:
        return rank > x.INT_RANK[T.INT] or x._real_type(required)
    return True


def _in_set_operation(parent, subject, query, ledger, rc):
    """IN, ANY, ALL, SOME of a set operation: SQL Server converts the output of the set operation to the compared type after
the set operation, so a
    branch output that converts is refused (R25: ``10 IN (SELECT '10' UNION SELECT '9')`` raised on PostgreSQL;
    ``1 = ANY (SELECT '1' UNION ALL SELECT ' 1')`` gave two rows on Oracle XE 18c; a conversion inside each branch
    changes INTERSECT and EXCEPT). ORDER BY with a row limit after the set operation is refused by
    ``tsql_query.nested_setop_limit``. When every branch output has the compared type, only the subject takes the
    in_query edge."""
    word = quantifier(parent)
    outputs = setop_outputs(query, rc)
    if not outputs:
        if any(_star_query(leaf) for leaf, _ in _x().setop_leaves(_x().setop_edges(query), query)):
            rc.refuse("R25", node=parent, detail=STAR_OUTPUT % word)
        return
    values = [v for v in outputs if not _is_null(v)]
    if not values:
        return
    for value in values:
        if _quantified_d14(parent, subject, value, rc):
            return
    required = _precedence([subject] + values, rc)
    if required is None and _unknown_mix(parent, [subject] + values, rc):
        return
    for value in values:
        source = source_type(value, rc)
        if _setop_converts(value, source, required):
            rc.refuse("R25", node=parent, detail=SETOP_CONVERTS % (word, value.sql(dialect="tsql")[:60], _what(source),
                                                                 _what(required)))
            return
    _settle([_edge(parent, "this", 0, subject, "in_query", required, rc)], ledger, rc)


def quantifier(node):
    """The name of the quantified subquery form of ``node``: IN, ANY (also SOME) or ALL."""
    if isinstance(node, exp.In):
        return "IN"
    side = node.expression if isinstance(node.expression, (exp.Any, exp.All)) else node.this
    return "ALL" if isinstance(side, exp.All) else "ANY"


def _compare(node, ledger, rc):
    """A comparison (=, <>, <, <=, >, >=, IS [NOT] DISTINCT FROM): both sides have the type of highest precedence of
    the two; a D14 pair is a parent recipe of D14 (IS [NOT] DISTINCT FROM, which D14 does not write, is refused
    where the exact value differs: ``DISTINCT_D14``); a quantified side is an IN subquery edge. A SET item of UPDATE
    is an assignment (the conversion point)."""
    x = _x()
    if x.is_assignment(node) or isinstance(node.parent, exp.SetItem):
        return
    a, b = node.this, node.expression
    for subject, side, slot in ((a, b, "expression"), (b, a, "this")):
        query = _quantified(side)
        if query is not None:
            _in_query(node, subject, query, ledger, rc, slot)
            return
    required = _precedence([a, b], rc)
    if _d14_pair(a, b, rc):
        from . import tsql_dates
        grid = a if tsql_dates._grid_value(a, rc) else b
        if isinstance(node, (exp.NullSafeEQ, exp.NullSafeNEQ)):
            if tsql_dates.dt_exact(grid.copy(), rc) is not None:
                rc.refuse("R25", node=node, detail=DISTINCT_D14)
            return
        _owe(node, "this" if grid is a else "expression", 0, grid, "compare", required, "D14", ledger, rc)
        return
    if required is None and _unknown_mix(node, [a, b], rc):
        return
    _settle([_edge(node, "this", 0, a, "compare", required, rc),
             _edge(node, "expression", 0, b, "compare", required, rc)], ledger, rc)


def _or_of(comparisons):
    node = comparisons[0]
    for other in comparisons[1:]:
        node = exp.Or(this=node, expression=other)
    return exp.Paren(this=node)


def _in(node, ledger, rc):
    """IN (list): the value and the items have the type of highest precedence of them all. An item that is a D14 pair
    with the value: the IN is the OR of its comparisons (rule E01; D14 decides each). IN (subquery):
    ``_in_query``. The IN list of a PIVOT or UNPIVOT names its output columns (``FOR y IN ([2023], [2024])``): no
    value edge (the PIVOT rule Q18 compares the FOR column with each value)."""
    if isinstance(node.parent, exp.Pivot):
        return
    subject = node.this
    query = node.args.get("query")
    if query is not None:
        _in_query(node, subject, query, ledger, rc, "query")
        return
    items = list(node.expressions)
    if not items:
        return
    if any(_d14_pair(subject, item, rc) for item in items) or _items_apart(node, subject, items, rc):
        if _volatile(subject, rc):
            _refuse_copy(node, "IN", rc)
            return
        comparisons = [made_compare(exp.EQ, subject.copy() if i else subject, item, rc)
                       for i, item in enumerate(items)]
        new = _or_of(comparisons)
        _rewrite(node, new, ledger, rc)
        for comparison in comparisons:
            _compare(comparison, ledger, rc)
        return
    required = _precedence([subject] + items, rc)
    if required is None and _unknown_mix(node, [subject] + items, rc):
        return
    edges = [_edge(node, "this", 0, subject, "in_list", required, rc)]
    edges += [_edge(node, "expressions", i, item, "in_list", required, rc) for i, item in enumerate(items)]
    _settle(edges, ledger, rc)


def _items_apart(node, subject, items, rc):
    """True when IN (list) is not one conversion: SQL Server compares the value with each item in the type of
    highest precedence of the two (measured on SQL Server 2022: '1.4' IN (CAST(1 AS decimal(2,0)),
    CAST(1.3 AS decimal(2,1))) is true), so the IN is the OR of its comparisons (rule E01) when the value or an item
    converts otherwise under the type of its own pair than under the type of the whole list. A NULL value (also a
    typed NULL, which the precedence leaves out) compares as NULL with every item: no split."""
    if _is_null(subject) or _x().null_constant(subject):
        return False
    common = _precedence([subject] + items, rc)
    types = [_precedence([subject, item], rc) for item in items]
    if common is None or any(t is None for t in types):
        return False
    if _converts_apart(node, "this", subject, "in_list", types + [common], rc):
        return True
    return any(_converts_apart(node, "expressions", item, "in_list", [t, common], rc) for item, t in zip(items, types))


def _rewrite(node, new, ledger, rc):
    """Rule E01: ``new`` takes the place of ``node``; the edges of ``node`` are decided by the new comparisons, and
    the ledger records the rewrite as a parent recipe that E01 discharged."""
    edge = ledger.record(Edge(node, "rewrite", 0, node, "compare"))
    ledger.decide(edge, "parent", obligation=EDGE_RULE)
    edge.discharged = EDGE_RULE
    slot = node.meta_get("tsql_slot")
    node.replace(new)
    if slot is not None:
        new.meta["tsql_slot"] = slot
    rc.applied(EDGE_RULE)


def _between(node, ledger, rc):
    """BETWEEN: the two comparisons ``x >= low`` and ``x <= high`` (context "between"), each with its own type of
    highest precedence. When x converts in two ways, the BETWEEN is the two comparisons (rule E01); a D14 pair is a
    parent recipe of D14 (it writes both comparisons)."""
    value, low, high = node.this, node.args.get("low"), node.args.get("high")
    if value is None or low is None or high is None:
        return
    if _d14_pair(value, low, rc) or _d14_pair(value, high, rc):
        _owe(node, "this", 0, value, "between", None, "D14", ledger, rc)
        return
    first, second = _precedence([value, low], rc), _precedence([value, high], rc)
    if (first is None or second is None) and _unknown_mix(node, [value, low, high], rc):
        return
    if _converts_apart(node, "this", value, "between", [first, second], rc):
        if _volatile(value, rc):
            _refuse_copy(node, "BETWEEN", rc)
            return
        comparisons = [made_compare(exp.GTE, value, low, rc), made_compare(exp.LTE, value.copy(), high, rc)]
        new = exp.Paren(this=exp.And(this=comparisons[0], expression=comparisons[1]))
        _rewrite(node, new, ledger, rc)
        for comparison in comparisons:
            _compare(comparison, ledger, rc)
        return
    _settle([_edge(node, "this", 0, value, "between", first, rc),
             _edge(node, "low", 0, low, "between", first, rc),
             _edge(node, "high", 0, high, "between", second, rc)], ledger, rc)


def _results(node, ledger, rc, context, values, slot):
    """The results ``values`` of ``node`` (CASE, IIF, CHOOSE, COALESCE, GREATEST, LEAST) have its type of highest
    precedence (``tsql_expr._precedence_type``, the type that ``sql_type`` gives the node)."""
    values = [v for v in values if v is not None]
    if not values:
        return None
    required = _precedence(values, rc)
    if required is None:
        _unknown_mix(node, values, rc)
        return None
    _settle([_edge(node, slot, i, v, context, required, rc) for i, v in enumerate(values)], ledger, rc)
    return required


def _case(node, ledger, rc):
    """CASE: a simple CASE compares its subject with each WHEN value (context "case_compare", the type of highest
    precedence of the two); when the subject converts in different ways or meets a D14 pair, it is the searched CASE
    of the comparisons (rule E01). The results: ``_results``."""
    subject = node.this
    ifs = node.args.get("ifs") or []
    if subject is not None and ifs:
        types = [_precedence([subject, i.this], rc) for i in ifs]
        if any(t is None for t in types) and _unknown_mix(node, [subject] + [i.this for i in ifs], rc):
            return
        apart = _converts_apart(node, "subject", subject, "case_compare", types, rc)
        if apart or any(_d14_pair(subject, i.this, rc) for i in ifs):
            if _volatile(subject, rc) and len(ifs) > 1:
                _refuse_copy(node, "a simple CASE", rc)
                return
            node.set("this", None)
            comparisons = []
            for k, branch in enumerate(ifs):
                comparison = made_compare(exp.EQ, subject if k == 0 else subject.copy(), branch.this, rc)
                branch.set("this", comparison)
                comparisons.append(comparison)
            edge = ledger.record(Edge(node, "rewrite", 0, node, "case_compare"))
            ledger.decide(edge, "parent", obligation=EDGE_RULE)
            edge.discharged = EDGE_RULE
            rc.applied(EDGE_RULE)
            for comparison in comparisons:
                _compare(comparison, ledger, rc)
        else:
            edges = []
            for k, (branch, required) in enumerate(zip(ifs, types)):
                edges.append(_edge(node, "subject", k, subject, "case_compare", required, rc))
                edges.append(_edge(node, "when", k, branch.this, "case_compare", required, rc))
            _settle(edges, ledger, rc)
    _results(node, ledger, rc, "result", [i.args.get("true") for i in node.args.get("ifs") or []]
             + [node.args.get("default")], "then")


def _iif(node, ledger, rc):
    """IIF(c, a, b) (an ``exp.If`` that is no WHEN of a CASE): the results a and b."""
    if isinstance(node.parent, exp.Case) and node.arg_key == "ifs":
        return
    _results(node, ledger, rc, "result", [node.args.get("true"), node.args.get("false")], "then")


def _coalesce(node, ledger, rc):
    """COALESCE: ``_results``. ISNULL(a, b): b has the type of a (context "first"; a bare NULL a gives the type of
    b, a typed NULL keeps its type)."""
    if not node.args.get("is_null"):
        _results(node, ledger, rc, "result", [node.this] + list(node.expressions), "expressions")
        return
    if len(node.expressions) != 1:
        return
    first = node.this
    if _bare_null(first):
        return
    _settle([_edge(node, "expressions", 0, node.expressions[0], "first", source_type(first, rc), rc)], ledger, rc,
            group=[first])


def _bare_null(node):
    """True for the NULL literal of the user's text (also in parentheses), not a typed NULL (a NULL variable that
    V01 typed, ``CAST(NULL AS t)``)."""
    while isinstance(node, exp.Paren):
        node = node.this
    return isinstance(node, exp.Null) and not node.meta_get("tsql_type")


def _nullif(node, ledger, rc):
    """NULLIF(a, b): SQL Server compares a and b in their type of highest precedence and returns a with its own type
    and value (context "nullif"). When b converts, b gets the child recipe; when a converts (or a and b are a D14
    pair), NULLIF is ``CASE WHEN a = b THEN NULL ELSE a END`` (rule E01), whose comparison converts a copy of a and
    whose result keeps a."""
    x = _x()
    a, b = node.this, node.expression
    if a is None or b is None:
        return
    required = _precedence([a, b], rc)
    if required is None and _unknown_mix(node, [a, b], rc):
        return
    probe = plan(Edge(node, "this", 0, a, "nullif", source=source_type(a, rc), required=required, shape=shape_of(a)), rc)
    if probe[0] == "identity" and not _d14_pair(a, b, rc):
        _settle([_edge(node, "expression", 0, b, "nullif", required, rc)], ledger, rc, group=[a])
        return
    if _volatile(a, rc):
        _refuse_copy(node, "NULLIF", rc)
        return
    comparison = made_compare(exp.EQ, a.copy(), b, rc)
    new = x.case([(comparison, exp.Null())], a)
    dtype = x.sql_type(a)
    if dtype is not None:
        x.set_type(new, dtype.copy())
    _rewrite(node, new, ledger, rc)
    _compare(comparison, ledger, rc)


def _greatest(node, ledger, rc):
    _results(node, ledger, rc, "result", [node.this] + list(node.expressions or ()), "expressions")


def _choose(node):
    """True for CHOOSE(i, a, b, ..): its values are results that L01 converts as the results of CASE."""
    return isinstance(node, exp.Anonymous) and (node.name or "").upper() == "CHOOSE" and len(node.expressions) >= 2


def _anonymous(node, ledger, rc):
    """CHOOSE(i, a, b, ..): the values a, b, .. are the results (its type is their type of highest precedence, which
    X27 gives the CASE it writes). Another function keeps the rule of that function."""
    x = _x()
    if (node.name or "").upper() != "CHOOSE" or len(node.expressions) < 2:
        return
    required = _results(node, ledger, rc, "result", list(node.expressions[1:]), "values")
    if required is not None and not node.meta_get("tsql_type"):
        x.set_type(node, required.copy())


LAG_TEXT_DETAIL = ("a text default of %s converted to %s on Oracle: SQL Server converts the default on every row, "
                   "and the text parse of the date type on every row of the window does not finish within the "
                   "statement limit on Oracle (measured on XE: 30 s for one row)")


def _lag(node, ledger, rc):
    """LAG / LEAD(x, k, default): the default has the type of x (context "first"; a typed NULL x keeps its type:
    LAG(CAST(NULL AS int), 1, N'abc') converts the default to int). On Oracle a text default that is no literal into
    a date or time type is refused (``LAG_TEXT_DETAIL``)."""
    x = _x()
    default = node.args.get("default")
    if default is None or _bare_null(node.this):
        return
    required = source_type(node.this, rc)
    if rc.oracle and required is not None and x.kind(required) in ("date", "time") and not x.str_literal(default) \
            and x.kind(source_type(default, rc)) == "text":
        rc.refuse("R25", node=node, detail=LAG_TEXT_DETAIL % (type(node).__name__.upper(), _what(required)))
        return
    _settle([_edge(node, "default", 0, default, "first", source_type(node.this, rc), rc)], ledger, rc,
            group=[node.this])


def _arithmetic(node, ledger, rc):
    """+ - * / %: a text operand of a number operand is a parent recipe of X14 (``x14_text_operand`` converts it to
    the number type, or leaves a blank text to ``blank_number``); a bit operand of a number operand on PostgreSQL
    (a boolean there) gets the child recipe to the number type (X16 before); the number families compute as SQL
    Server (the operator rules X01, X02, X05 own the result types), and so does an operand of unknown type: no edge
    is recorded for it."""
    x = _x()
    sides = (node.this, node.expression)
    types = [source_type(s, rc) for s in sides]
    kinds = [x._kind_from(s, t) for s, t in zip(sides, types)]
    for text_index, number_index, slot in ((0, 1, "this"), (1, 0, "expression")):
        if kinds[text_index] == "text" and not x.made(sides[text_index]) and kinds[number_index] in NUMBER_KINDS \
                and types[number_index] is not None:
            _owe(node, slot, 0, sides[text_index], "arithmetic", types[number_index], "X14", ledger, rc)
            return
    if not rc.postgres or "bit" not in kinds:
        return
    required = _precedence(list(sides), rc)
    if required is None or x.kind(required) not in NUMBER_KINDS:
        return
    _settle([_edge(node, slot, 0, side, "arithmetic", required, rc) for side, slot, k in
             zip(sides, ("this", "expression"), kinds) if k == "bit"
             and not isinstance(side, (exp.Predicate, exp.Connector, exp.Not, exp.Is))], ledger, rc)


def _like(node, ledger, rc):
    """LIKE: SQL Server compares the text of a value of another family (a number, a date: its SQL Server text, which
    the D23 and X09 rules write); context "like", to varchar(60) (nvarchar when the other side is Unicode)."""
    x = _x()
    sides = [(node.this, "this"), (node.expression, "expression")]
    unicode = any(isinstance(s, exp.National) or (x.sql_type(s) is not None and x.sql_type(s).this in
                                                  x.UNICODE_TYPES) for s, _ in sides)
    required = x.build_type(("nvarchar(%d)" if unicode else "varchar(%d)") % LIKE_LENGTH)
    edges = [_edge(node, slot, 0, side, "like", required, rc) for side, slot in sides
             if side is not None and x.kind_of(side) not in ("text", None, "null")]
    _settle(edges, ledger, rc)


HANDLERS = {
    exp.EQ: _compare, exp.NEQ: _compare, exp.GT: _compare, exp.GTE: _compare, exp.LT: _compare, exp.LTE: _compare,
    exp.NullSafeEQ: _compare, exp.NullSafeNEQ: _compare, exp.In: _in, exp.Between: _between, exp.Case: _case,
    exp.If: _iif, exp.Coalesce: _coalesce, exp.Nullif: _nullif, exp.Greatest: _greatest, exp.Least: _greatest,
    exp.Anonymous: _anonymous, exp.Lag: _lag, exp.Lead: _lag, exp.Add: _arithmetic, exp.Sub: _arithmetic,
    exp.Mul: _arithmetic, exp.Div: _arithmetic, exp.Mod: _arithmetic, exp.Like: _like, exp.ILike: _like,
}


def _slot(slot, context):
    return Slot(slot, context, lambda parent, rc, s=slot: [])


SIGNATURES = {
    exp.EQ: (_slot("this", "compare"), _slot("expression", "compare")),
    exp.NEQ: (_slot("this", "compare"), _slot("expression", "compare")),
    exp.GT: (_slot("this", "compare"), _slot("expression", "compare")),
    exp.GTE: (_slot("this", "compare"), _slot("expression", "compare")),
    exp.LT: (_slot("this", "compare"), _slot("expression", "compare")),
    exp.LTE: (_slot("this", "compare"), _slot("expression", "compare")),
    exp.NullSafeEQ: (_slot("this", "compare"), _slot("expression", "compare")),
    exp.NullSafeNEQ: (_slot("this", "compare"), _slot("expression", "compare")),
    exp.In: (_slot("this", "in_list"), _slot("expressions", "in_list"), _slot("query", "in_query")),
    exp.Between: (_slot("this", "between"), _slot("low", "between"), _slot("high", "between")),
    exp.Case: (_slot("subject", "case_compare"), _slot("when", "case_compare"), _slot("then", "result")),
    exp.If: (_slot("then", "result"),),
    exp.Coalesce: (_slot("expressions", "result"), _slot("expressions", "first")),
    exp.Nullif: (_slot("this", "nullif"), _slot("expression", "nullif")),
    exp.Greatest: (_slot("expressions", "result"),),
    exp.Least: (_slot("expressions", "result"),),
    exp.Anonymous: (_slot("values", "result"),),
    exp.Lag: (_slot("default", "first"),),
    exp.Lead: (_slot("default", "first"),),
    exp.Add: (_slot("this", "arithmetic"), _slot("expression", "arithmetic")),
    exp.Sub: (_slot("this", "arithmetic"), _slot("expression", "arithmetic")),
    exp.Mul: (_slot("this", "arithmetic"), _slot("expression", "arithmetic")),
    exp.Div: (_slot("this", "arithmetic"), _slot("expression", "arithmetic")),
    exp.Mod: (_slot("this", "arithmetic"), _slot("expression", "arithmetic")),
    exp.Like: (_slot("this", "like"), _slot("expression", "like")),
    exp.ILike: (_slot("this", "like"), _slot("expression", "like")),
    exp.SetOperation: (_slot("column", "edge"),),
    exp.Values: (_slot("column", "values"),),
}

TRANSPARENT = frozenset({
    exp.Abs, exp.All, exp.And, exp.Any, exp.ApproxDistinct, exp.Ascii, exp.Atan2, exp.Avg, exp.BitwiseAnd,
    exp.BitwiseLeftShift, exp.BitwiseNot, exp.BitwiseOr, exp.BitwiseRightShift, exp.BitwiseXor, exp.Cast, exp.Ceil,
    exp.Chr, exp.Collate, exp.Concat, exp.ConcatWs, exp.Convert, exp.Cot, exp.Count, exp.CumeDist, exp.CurrentSchema,
    exp.CurrentTimestamp, exp.CurrentTimestampLTZ, exp.CurrentUser, exp.Date, exp.DateAdd, exp.DateDiff,
    exp.DateFromParts, exp.Day, exp.Degrees, exp.DenseRank, exp.Dot, exp.DPipe, exp.Escape, exp.Exists, exp.Exp,
    exp.Extract, exp.FirstValue, exp.Floor, exp.GroupConcat, exp.Grouping, exp.GroupingId, exp.Is, exp.LastDay,
    exp.LastValue, exp.Left, exp.Length, exp.Ln, exp.Log, exp.Lower, exp.Max, exp.Min, exp.Month, exp.Neg,
    exp.NextValueFor, exp.Not, exp.Ntile, exp.NumberToStr, exp.ObjectId, exp.OpenJSON, exp.Or, exp.Paren,
    exp.PercentRank, exp.PercentileCont, exp.PercentileDisc, exp.Pi, exp.Pow, exp.Radians, exp.Rand, exp.Rank,
    exp.Repeat, exp.Replace, exp.Reverse, exp.Right, exp.Round, exp.RowNumber, exp.Sign, exp.Sin, exp.Soundex,
    exp.Space, exp.Sqrt, exp.Stddev, exp.StrPosition, exp.Stuff, exp.Substring, exp.Sum, exp.Time,
    exp.TimeFromParts, exp.TimeStrToTime, exp.TimeToStr, exp.Timestamp, exp.TimestampFromParts, exp.TimestampTrunc,
    exp.Translate, exp.Trim, exp.TryCast, exp.TsOrDsToDate, exp.Unicode, exp.Upper, exp.Uuid, exp.Year,
    exp.AtTimeZone, exp.Xor, exp.Distinct,
})


def _operator(node):
    """True for a node of the operator scope of the fail-closed rule: an operator, a predicate or a function."""
    return isinstance(node, (exp.Binary, exp.Func, exp.Predicate, exp.Unary))


def _fail_closed(node, rc):
    """A node class with no signature (not ``TRANSPARENT``) whose typed children are in different type families is
    refused (R25): its implicit conversions are not known."""
    x = _x()
    kinds = set()
    for child in node.iter_expressions():
        if isinstance(child, (exp.DataType, exp.Identifier, exp.Var)) or _is_null(child):
            continue
        found = x.kind_of(child)
        if found not in (None, "null"):
            kinds.add(found)
    if len(kinds) > 1:
        rc.refuse("R25", node=node, detail=UNKNOWN_NODE % (type(node).__name__, ", ".join(sorted(kinds))))


def union_lossy(vtype, union):
    """True when SQL Server's conversion of a value of the type ``vtype`` to the union type ``union`` of a set
    operation (or of several VALUES rows) can change the value inside one family (the edge selection of X29 and the
    union cast of the conversion point, ``tsql_expr.union_lossy``): a decimal with more scale or more integral digits
    than the union decimal (the 38-digit limit lowers the scale: 1.11 of decimal(38,2) is 1.1 in decimal(38,1); a
    money value is decimal(19,4) there), a decimal or float into money with more than 4 decimals, a datetime or
    smalldatetime into datetime2 or datetimeoffset (the 1/300 s tick), a datetime2, datetimeoffset or time with more
    fraction digits."""
    x = _x()
    if vtype is None or union is None:
        return False
    vk, uk = x.kind(vtype), x.kind(union)
    if uk == "decimal" and vk in ("decimal", "money"):
        pv, pu = x.ps_of(vtype), x.ps_of(union)
        return pv is not None and pu is not None and (pv[1] > pu[1] or pv[0] - pv[1] > pu[0] - pu[1])
    if uk == "money" and vk in ("decimal", "float"):
        pv = x.ps_of(vtype) if vk == "decimal" else None
        return vk == "float" or pv is None or pv[1] > 4
    if uk in DATE_KINDS and vk == uk:
        fine = (T.DATETIME2, T.TIMESTAMPTZ, T.TIME)
        if union.this in fine and vtype.this in GRID_TYPES:
            return True
        return union.this in fine and vtype.this == union.this and _fraction(vtype) > _fraction(union)
    return False


def _set_plan(value, vtype, union, rc):
    """The decision of a set-operation operand or a VALUES row ``value`` (its type ``vtype``) in the column of the
    union type ``union`` (the edge selection of X29 before; contexts "edge" and "values"): "child" for a value that
    SQL Server converts with a change (``changes``: a decimal scale or integral part, money, the datetime grid, a
    date range of datetime or smalldatetime), a text literal of a number, date or time union, a bit of a
    number union on PostgreSQL, a char value of a varchar union on PostgreSQL (X11 pads it), a value of a char or
    nchar union of another type on Oracle (SQL Server pads every row), on PostgreSQL an exact number with fewer
    decimals than a decimal or money union (``_short_scale``), and a value of another family; "literal" for a text
    literal of a uniqueidentifier union; "child" for a text value of a bit union (SQL Server converts it to bit);
    the value of a variable whose declared type is not text (the text of a time value on Oracle) is no literal here;
    "identity" else."""
    x = _x()
    if x.made(value) or _is_null(value) or union is None:
        return "identity"
    ku, kv = x.kind(union), x.kind(vtype)
    literal = x.str_literal(value) and not (value.meta_get("tsql_v01_value") and kv not in (None, "text"))
    if ku == "uuid":
        if literal:
            return "literal"
        return "child" if kv not in (None, "uuid") else "identity"
    if ku == "text":
        if rc.postgres and union.this not in (T.CHAR, T.NCHAR):
            if not literal and vtype is not None and vtype.this in (T.CHAR, T.NCHAR) \
                    and isinstance(x.text_length(vtype), int):
                return "child"
        elif rc.oracle and union.this in (T.CHAR, T.NCHAR):
            if vtype is not None and not x._same_type(vtype, union):
                return "child"
        return "child" if kv not in (None, "text") and not literal else "identity"
    if ku == "bit":
        return "child" if kv == "text" else "identity"
    if ku not in ("decimal", "money", "int", "float", "date", "time"):
        return "identity"
    if rc.postgres and ku in x.NUMBER_UNION_KINDS and kv == "bit":
        return "child"
    if literal:
        return "child" if ku in x.UNION_CAST_KINDS else "identity"
    if vtype is None:
        return "identity"
    if ku == kv == "date" and union.this in GRID_TYPES and vtype.this not in GRID_TYPES:
        return "child"
    if ku == kv == "date" and union.this == T.SMALLDATETIME and vtype.this != T.SMALLDATETIME:
        return "child"
    if ku in ("decimal", "money", "date", "time") and union_lossy(vtype, union):
        return "child"
    if ku in ("decimal", "money") and kv in ("int", "decimal", "money") and _short_scale(value, vtype, union, rc):
        return "child"
    if kv == ku or (ku in NUMBER_KINDS and kv in NUMBER_KINDS + ("bit",)):
        return "identity"
    return "child"


def _raises_folded(value, union, shape, rc):
    """True for a literal set-operation operand or VALUES row that SQL Server cannot convert to the union type
    ``union`` (``fold_literal`` refuses it): it raises when the target reads its row (``fold_raise``, decision k)."""
    if shape != "literal" or _x().kind(union) not in ("int", "decimal", "money", "text"):
        return False
    folded = fold_literal(value, union, rc)
    return folded is not None and folded[0] == "refuse"


def _set_edges(root, ledger, rc):
    """The operands of the set operations and the rows of the VALUES lists of ``root`` (``tsql_expr._union_rows``:
    the union types of ``set_operation_types``): the checks of X29 first (``check_set_operation``; NEXT VALUE
    FOR in a VALUES list of a derived table), then each value is an edge of its column (``_set_plan``), decided by
    the table."""
    x = _x()
    for query, typed in x._union_rows(root, rc):
        if isinstance(query, exp.Values):
            found = x._sequence_in(typed.rows)
            if found is not None:
                rc.refuse("R25", node=found, detail=x.SEQUENCE_DERIVED_DETAIL % x._sequence_name(found))
            context = "values"
        else:
            x.check_set_operation(typed, rc)
            context = "edge"
        for index, union in enumerate(typed.types):
            column = [row[index] for row in typed.rows]
            form = pg_bit_form(column, rc)
            _set_column(query, typed, index, union, context, form, ledger, rc)
            pg_bit_settle(column, form, rc, wrap=x._wrap_value)


def _recursive_bits(root, rc):
    """The bit form of each column of the body of a recursive CTE on PostgreSQL: SQL Server requires the same types of its
anchor and recursive members, so the body has no union
    edges (``tsql_expr._union_rows``), but a bit variable of one member is an integer there and a bit column of
    another a boolean ("UNION types integer and boolean cannot be matched"): the column takes the form of
    ``pg_bit_form`` (``pg_bit_settle``)."""
    if not rc.postgres:
        return
    x = _x()
    for query in root.find_all(exp.SetOperation):
        if not x._recursive_body(query) or x._setop_inner(query):
            continue
        leaves = x._branches(query, False)
        if not leaves or any(x._star(i) for leaf in leaves for i in leaf.expressions) \
                or any(len(leaf.expressions) != len(leaves[0].expressions) for leaf in leaves):
            continue
        for index in range(len(leaves[0].expressions)):
            column = [leaf.expressions[index].unalias() for leaf in leaves]
            pg_bit_settle(column, pg_bit_form(column, rc), rc, wrap=x._wrap_value)


def _set_column(query, typed, index, union, context, form, ledger, rc):
    """The edges of the column ``index`` of a set operation or a VALUES list (``_set_edges``)."""
    x = _x()
    for row_number, row in enumerate(typed.rows):
        value = row[index]
        vtype = typed.vtypes.get(id(value))
        decision = _set_plan(value, vtype, union, rc)
        edge = Edge(query, "column%d" % index, row_number, value, context, source=vtype, required=union,
                    shape=shape_of(value))
        if decision == "child" and context in LAZY_CONTEXTS and _raises_folded(value, union, edge.shape, rc):
            ledger.decide(ledger.record(edge), "literal", reason="raise")
            _apply(edge, ledger, rc, form=form)
            continue
        if decision == "identity":
            if vtype is None and not _is_null(value) and not x.made(value) and not value.meta_get("tsql_raw") \
                    and _typed_statement(rc):
                ledger.decide(ledger.record(edge), "refuse", reason=UNKNOWN_CHILD % (
                    value.sql(dialect="tsql")[:60], context, type(query).__name__))
                _apply(edge, ledger, rc, wrap=x._wrap_value, form=form)
                continue
            ledger.decide(ledger.record(edge), "identity", reason=None if vtype is not None else "unknown")
            continue
        if decision == "literal":
            ledger.decide(ledger.record(edge), "literal", reason="X24")
            _apply(edge, ledger, rc, form=form)
            continue
        if vtype is None:
            entry = None
            ledger.decide(ledger.record(edge), "child")
        else:
            entry = lookup(vtype, union, context, edge.shape, rc)
            if _dto_mix(vtype, union) and not x.str_literal(value):
                ledger.decide(ledger.record(edge), "refuse",
                              reason=DTO_DETAIL % (_what(vtype), _what(union), context))
            elif entry is None:
                ledger.decide(ledger.record(edge), "refuse", reason=NOT_CERTIFIED % (
                    _what(vtype), _what(union), context, rc.target, rc.mode))
            elif entry.recipe == tsql_convert.RECIPE_REFUSE:
                ledger.decide(ledger.record(edge), "refuse", entry=entry, reason=REFUSED % (
                    _what(vtype), _what(union), context,
                    entry.validation or "the conversion table refuses it"))
            else:
                ledger.decide(ledger.record(edge), "child", entry=entry)
        _apply(edge, ledger, rc, wrap=x._wrap_value, form=form)


def elaborate(root, rc):
    """The edge pass (see the module text): opens the ledger of the statement, records and decides the edges of
    ``root`` (deepest node first, then the set operations and VALUES lists) and applies their recipes."""
    ledger = rc.data[LEDGER_KEY] = Ledger()
    if root is None or not isinstance(root, exp.Expression):
        return
    x = _x()
    with tsql_owner.owner_scope("edges"):
        for node in reversed(list(root.dfs())):
            if node is not root and node.parent is None:
                continue
            if x.made(node):
                continue
            handler = HANDLERS.get(type(node))
            if handler is not None:
                handler(node, ledger, rc)
            elif _operator(node) and type(node) not in TRANSPARENT:
                _fail_closed(node, rc)
        if getattr(rc, "target", None) in tsql_convert.TARGETS:
            _set_edges(root, ledger, rc)
            _recursive_bits(root, rc)
            storage_bits(root, rc)
    _cast_sources(root, rc)


SOURCE_TYPE_KEY = "tsql_src_type"


def _cast_sources(root, rc):
    """The source fact of every CAST, TRY_CAST, CONVERT and TRY_CONVERT of the T-SQL tree after the edges: the T-SQL
    type of its value (``source_type``), kept on the cast node as ``meta[SOURCE_TYPE_KEY]``, so that the conversion
    owner decides the cast by the type that SQL Server converts from, also after a rule lowered the value (on Oracle
    a time value is a text: ``CAST(CASE WHEN .. THEN CAST(t AS time(3)) END AS date)`` is Msg 529 on SQL Server, not
    the text to date conversion)."""
    x = _x()
    for node in root.find_all(exp.Cast, exp.Convert):
        if x.made(node) or node.meta_get(SOURCE_TYPE_KEY) is not None:
            continue
        value = x.cast_parts(node)[0]
        dtype = source_type(value, rc) if value is not None else None
        if dtype is not None:
            node.meta[SOURCE_TYPE_KEY] = dtype


def cast_source_type(node):
    """The source fact of the cast ``node`` (``_cast_sources``), or None."""
    return node.meta_get(SOURCE_TYPE_KEY)


def ledger_check(root, rc):
    """The final obligation check (see the module text): R25 internal when the edge pass did not run, when an edge
    has no decision, or when a parent obligation was not discharged."""
    ledger = ledger_of(rc)
    if ledger is None:
        rc.refuse("R25", detail=LEDGER_DETAIL % "the edge pass did not run")
        return
    for edge in ledger.open_edges():
        what = "the %s edge %s of %s" % (edge.context, edge.slot, type(edge.parent).__name__)
        if edge.decision is None:
            rc.refuse("R25", node=edge.parent, detail=LEDGER_DETAIL % (what + " has no decision"))
        else:
            rc.refuse("R25", node=edge.parent, detail=LEDGER_DETAIL % (
                what + " needs rule %s, which did not discharge it" % edge.obligation))
