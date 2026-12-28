"""Edge pass of the T-SQL translator.

An implicit conversion edge is the place where SQL Server converts a child value to the type that its parent node
needs: a comparison, the subject and a WHEN value of a simple CASE, an IN list or subquery, ANY, ALL and SOME,
BETWEEN, the results of CASE, IIF, CHOOSE, COALESCE, GREATEST and LEAST, the first-type rule of ISNULL and of the
LAG and LEAD default, the compare of NULLIF, an arithmetic operand, LIKE, a set-operation operand and a VALUES row.
Each edge has one owner, the conversion table (``tsql_convert.lookup`` with the edge context,
``tsql_convert.EDGE_CONTEXTS``, and the source shape, ``shape_of``; ``edge_table`` adds the entries of the edge
contexts, ``EDGE_ENTRIES``, to the generated table). The assignment edges of INSERT, UPDATE and MERGE stay with
the conversion point (``tsql_assign.assign_conversion``). ``TRANSPARENT`` holds the operator classes whose implicit
conversions belong to their own rule: a function argument (the S, D and X rules of that function), a cast (the
conversion owner), a predicate or a connector of conditions (no value edge).

``elaborate(root, rc)`` runs once in ``tsql._pipeline`` on the T-SQL tree, after ``n08_expand_star`` and before
``assign_conversion`` (before any rule of P8). It visits the nodes deepest first; the handler of a node class
(``HANDLERS``) reads ``sql_type`` of each child and the type that the parent needs, records each edge (its child slot
and its context) in the ledger of the statement (``Ledger``, in ``rc.data[LEDGER_KEY]``) and decides it (``plan``):

* "identity": SQL Server and the target give the same value without a conversion: the same type, a numeric
  comparison, a comparison of two date values that are not a D14 pair, a result that keeps its value in the result
  type (``changes``), a NULL without a type or with a type of the same family;
* "child": a child recipe, ``CAST(child AS <required type>)`` marked ``tsql_cast_src = "implicit:<context>"``, which
  the conversion owner lowers (``tsql_casts.lower_cast``) and ``final_cast_check`` covers; a number literal folds
  there with the range check of its recipe;
* "parent": a parent recipe, an obligation that one named rule must discharge (``Ledger.discharge``): D14 for the
  exact compare of a datetime with a datetime2, time or datetimeoffset value in a comparison or BETWEEN; X14 for a
  text operand of an arithmetic operator (``tsql_concat.x14_text_operand``). NULLIF whose first value converts, a
  simple CASE, an IN list or a BETWEEN whose tested value converts in two ways or meets a D14 pair are rewritten
  here (rule E01) to the comparisons that SQL Server makes (NULLIF as ``CASE WHEN a = b THEN NULL ELSE a END``,
  which keeps a and its type), and their new comparisons are decided in turn;
* "literal": a literal folded by the fold function of its type family: a uniqueidentifier text now
  (``fold_uuid``), a date or time text by L01 in P8 (``tsql_date_casts.l01_literal``), and a typed NULL of another type
  family (``_null_apart``), which becomes the NULL of the required type;
* "refuse": the table does not certify the edge, a copy of a random or sequence
  value, or a quantified comparison of a D14 pair (R25 with the reason).

A node class of the operator scope (``_operator``) that has no handler and is not ``TRANSPARENT`` and whose
typed children are in different type families is refused (fail closed). In a typed statement (``_typed_statement``)
an edge whose child type is not known is refused, and so is a
result type that is not known while the known results are in different families; in a statement with an untyped
table (W19) such an edge is an identity edge of unknown type.

The comparison contexts read a text as SQL Server does; every other edge converts to the
type of highest precedence, the CAST of the conversion table. A literal that a lazy edge (``LAZY_CONTEXTS``: CASE,
IIF, CHOOSE, COALESCE, ISNULL, a set operation) cannot convert raises when the target reads it; a comparison and a
VALUES row refuse it.

``ledger_check(root, rc)`` runs after ``final_cast_check`` and before the generator: every recorded edge has a
decision and every parent obligation was discharged, or the statement gets an internal refusal (R25), and a text that
the pass left to L01 is no text any more (R25). The ledger is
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
or its expression can raise (``tsql_arguments.x13_lag_default``), as SQL Server evaluates it.

Steps P2 to P15: see ``tsql.py``.
"""

import re
from collections import ChainMap
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from sqlglot import exp

from . import tsql_convert
from . import tsql_facts
from . import tsql_owner
from . import tsql_types
from .tsql_base import (INT_RANGES, L01_DUE, NUMBER_KINDS, T, UNICODE_TYPES, build_type, dtype_text, is_assignment,
                        is_real, is_star, is_untyped_null, keep_slot, literal_text, set_type, str_literal, text_length,
                        tsql_name, unparen, unwrap_query)
from .tsql_binding import wrapped_set
from .tsql_changes import (DATE_KINDS, GRID_TYPES, LIKE_LENGTH, _decimal_fits, _fraction, _int_fits, _is_null,
                           _short_scale, changes, union_lossy)
from .tsql_date_nodes import _node, o_raise
from .tsql_date_text import CLOCKS, kind_of, type_text
from .tsql_date_values import d14_sides, dt_exact
from .tsql_dialects import source_name
from .tsql_literals import code_page_misfits, fit_text
from .tsql_names import free_ident
from .tsql_nodes import (INT_RANK, MONEY_TRY_RANGE, _num_text, bit_literal, case, cast_parts, is_choose, lit, made,
                         null_constant, num, number_value, own, target_type, typed_null, wrap_in_place)
from .tsql_numbers import bit_text_flag, float_literal, int_text_value, raise_overflow, raise_text, uuid_text_value
from .tsql_outputs import _star_columns
from .tsql_rows import _expand_stars
from .tsql_setops import (SEQUENCE_DERIVED_DETAIL, _recursive_body, _sequence_in, _sequence_name, _setop_inner,
                          _union_rows, _wrap_value, check_set_operation)
from .tsql_types import (TYPE_MEMO, UNION_CAST_KINDS, _branches, _kind_from, _pg_derived_items,
                         _precedence_type, _same_type, bit_boolean, bit_value, kind, null_pairs, ps_of,
                         result_text_width, set_operation_types, setop_edges, setop_leaves, sql_type, value_size)
from .tsql_volatile import volatile_counts

LEDGER_KEY = "edge_ledger"
CONTEXTS = tsql_convert.EDGE_CONTEXTS
DECISIONS = ("identity", "child", "parent", "literal", "refuse")
SHAPES = tsql_convert.SHAPES
LEDGER_DETAIL = "internal: %s (the check of the implicit conversions)"
L01_LEFT = ("the text %s stands beside a date or time value in a position that the date literal rule does not convert: "
            "CAST the text to the type of that value")
EDGE_RULE = "E01"
COMPARE_CONTEXTS = ("compare", "case_compare", "in_list", "in_query", "between", "nullif")
LAZY_CONTEXTS = ("result", "first", "edge")
L01_PARENTS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between, exp.In, exp.Case, exp.If, exp.Coalesce,
               exp.Nullif)
REFUSED = "the implicit conversion of %s to %s in %s: %s"
REFUSED_CAST = "the conversion of %s to %s: %s"
DTO_DETAIL = ("the implicit conversion of %s to %s in %s: a conversion of a non-literal value from or to "
              "datetimeoffset is not measured (not supported yet; CAST it to one type)")
COPY_DETAIL = ("%s names %s two times, and it holds a random or sequence value that SQL Server reads once (write the "
               "comparisons yourself)")
QUANTIFIED_D14 = ("the %s subquery compares a datetime value with a datetime2, time or datetimeoffset value: SQL "
                  "Server converts the datetime exactly, which this translation writes only for a comparison (write "
                  "it with EXISTS)")
DISTINCT_D14 = ("IS [NOT] DISTINCT FROM compares a datetime value with a datetime2, time or datetimeoffset value: SQL "
                "Server converts the datetime exactly, which this translation writes for =, <>, <, <=, >, >= and "
                "BETWEEN only (write it with = and IS NULL)")
UNKNOWN_RESULT = ("the type that %s converts its values to is not known here, and they are of the families %s: SQL "
                  "Server converts them to the type of highest precedence (CAST the values to one type)")
UNKNOWN_NODE = "%s has values of the types %s, and its implicit conversions have no tested translation"
UNKNOWN_CHILD = ("the type of %s is not known here, and SQL Server converts it by its type in %s (CAST the value to "
                 "its type)")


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
                        rounding="the exact datetime cast", bounds=GUARD_BOUNDS, failure="raise", copies=3,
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


def _compare_same(source, required):
    """True for a comparison edge that the target compares as SQL Server does without a conversion: one family,
    two number families (bit with them: X15 owns the bit comparisons), two date values (D14 decides the datetime
    pairs before). A text compared with a bit converts to bit on SQL Server ('NaN' raises Msg 245, '17' is 1): the
    child recipe of the text to bit; a text literal stays with X15 (``plan``), which writes it in
    the form of the bit operand (a bit variable is an integer on PostgreSQL)."""
    ks, kr = kind(source), kind(required)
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
        kind(source) in DATE_KINDS and kind(required) in DATE_KINDS


def _what(dtype):
    return dtype_text(dtype)


WIDTH_DETAIL = ("SQL Server cuts the second value (%s) at the length of the first value, and the length that it gives "
                "a STUFF or a REPLICATE with these numbers is not measured: CAST the first value to varchar(n) in the "
                "query")
TIME_COMPARE = ("SQL Server raises Msg 402 (the data types %s and %s are incompatible in %s: a time value "
                "compares only with a time value)")


def plan(edge, rc):
    """The decision of ``edge``: (decision, entry, reason); see the module text. A D14 pair and the X14 operands are
    decided by their handlers before."""
    child, source, required, context = edge.child, edge.source, edge.required, edge.context
    apart = _is_null(child) and context != "like" and _null_apart(source, required, rc)
    if _is_null(child) and not apart:
        return "identity", None, None
    if source is None or required is None:
        if source is None and _typed_statement(rc) and not made(child) and not child.meta_get("tsql_raw"):
            return "refuse", None, UNKNOWN_CHILD % (child.sql(dialect="tsql")[:60], source_name(edge.parent))
        return "identity", None, "unknown"
    if tsql_convert.type_key(source) == tsql_convert.type_key(required) \
            or (rc.oracle and context != "first" and tsql_convert.long_varchar(required)
                and text_length(source) == "max"):
        return "identity", None, None
    literal = str_literal(child)
    if context in COMPARE_CONTEXTS and {kind(source), kind(required)} == {"date", "time"} \
            and (source.this == T.TIME) != (required.this == T.TIME):
        return "refuse", None, TIME_COMPARE % (_what(source), _what(required), source_name(edge.parent))
    if apart:
        return _plan_null(edge, rc)
    if context in COMPARE_CONTEXTS:
        if _compare_same(source, required):
            if _dto_mix(source, required) and not literal:
                return "refuse", None, DTO_DETAIL % (_what(source), _what(required), source_name(edge.parent))
            return "identity", None, None
    elif context == "arithmetic":
        if kind(source) == "bit" and kind(required) in NUMBER_KINDS and rc.postgres:
            pass
        else:
            return "identity", None, None
    elif context == "like":
        if kind(source) == "text":
            return "identity", None, None
    elif not changes(child, source, required, context, rc) and not _greatest_date(edge, rc):
        return "identity", None, None
    kr = kind(required)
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
    if literal and kr in DATE_KINDS and (isinstance(edge.parent, L01_PARENTS) or is_choose(edge.parent)):
        return "literal", None, "L01"
    return certify(edge, rc)


NULL_FAMILIES = {"int": "number", "decimal": "number", "money": "number", "float": "number", "text": "text",
                 "date": "date", "time": "time"}


def _null_apart(source, required, rc):
    """True when a typed NULL of ``source`` next to values of ``required`` has the type of another family on the
    target, which then finds no operator or no common type (PostgreSQL has no operator integer = varchar). Oracle has
    a number for a bit and a text for a uniqueidentifier, PostgreSQL a type of its own for each."""
    if source is None or required is None:
        return False
    own_types = {"bit": "bit", "uuid": "uuid"} if rc.postgres else {"bit": "number", "uuid": "text"}
    families = [own_types.get(kind(dtype), NULL_FAMILIES.get(kind(dtype))) for dtype in (source, required)]
    return None not in families and families[0] != families[1]


def _plan_null(edge, rc):
    """The decision of a typed NULL of another family (``_null_apart``): the NULL of the required type, or the refusal
    of a conversion that SQL Server does not permit (Msg 529) for a NULL too, also of a CAST inside the NULL."""
    if _not_permitted(lookup(edge.source, edge.required, edge.context, edge.shape, rc)):
        return certify(edge, rc)
    cast = edge.child
    while isinstance(cast, (exp.Paren, exp.Cast)):
        if isinstance(cast, exp.Cast) and not made(cast):
            source = sql_type(cast.this)
            if rejected_types(source, cast.to, isinstance(cast, exp.TryCast), rc):
                return "refuse", None, REFUSED_CAST % (_what(source), _what(cast.to), tsql_convert.MSG_529)
        cast = cast.this
    return "literal", None, "null"


def _not_permitted(entry):
    return entry is not None and entry.recipe == tsql_convert.RECIPE_REFUSE \
        and entry.validation == tsql_convert.MSG_529


XML_KINDS = {"text", "other"}


def rejected_types(source, to, safe, rc):
    if source is None:
        return False
    if T.XML in (source.this, to.this):
        return not {kind(source), kind(to)} <= XML_KINDS
    return _not_permitted(lookup(source, to, "try_cast" if safe else "cast", tsql_convert.SHAPE_ANY, rc))


def certify(edge, rc):
    """The decision (``plan``) of an edge whose child converts, from the conversion table: a child recipe, or the
    refusal of a pair that the table does not certify or refuses, and of a datetimeoffset mix that is no literal."""
    source, required, context = edge.source, edge.required, edge.context
    if _dto_mix(source, required) and not str_literal(edge.child):
        return "refuse", None, DTO_DETAIL % (_what(source), _what(required), source_name(edge.parent))
    entry = lookup(source, required, context, edge.shape, rc)
    if entry is None:
        return "refuse", None, REFUSED % (_what(source), _what(required), source_name(edge.parent),
                                          tsql_convert.UNTESTED)
    if entry.recipe == tsql_convert.RECIPE_REFUSE:
        return "refuse", entry, REFUSED % (_what(source), _what(required), source_name(edge.parent),
                                           entry.validation or tsql_convert.UNTESTED)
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
        and kind(edge.source) in DATE_KINDS


def implicit_cast(value, required, context, shape=None):
    """The child recipe: ``CAST(value AS <required>)`` of the T-SQL tree, typed and marked ``tsql_cast_src`` =
    "implicit:<context>" and ``tsql_edge_shape`` = the shape of the edge (``shape_of`` of the T-SQL child), which
    ``tsql_casts.lower_cast`` lowers through the edge table with the same context and shape as ``plan``."""
    cast = set_type(exp.Cast(this=value, to=required.copy()), required.copy())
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
    """The range guard around the lowered date or datetime2 ``value`` that a result
    edge converts to datetime or smalldatetime (``required``), typed as ``value``: below 1753-01-01 (smalldatetime:
    1900-01-01) and, for smalldatetime, from 2079-06-06 23:59:30 it raises an error of the conversion class where
    SQL Server raises Msg 242 (Oracle ORA-01722, PostgreSQL invalid input syntax, after a STABLE zero so that the
    error waits for the run time); a datetime2 value at or after 9999-12-31 23:59:59.998333 into datetime is
    9999-12-31 23:59:59.997, the value that SQL Server gives. The D14 cast lowers the guarded value. A random or
    sequence value in ``value`` is refused (the guard names it several times)."""
    vtype = sql_type(value)
    if vtype is None or vtype.this not in (T.DATE, T.DATETIME2) or required.this not in GRID_TYPES:
        return value
    if _volatile(value, rc):
        _refuse_copy(value, "the range guard of a datetime conversion", rc)
        return value
    date = vtype.this == T.DATE
    low = GUARD_LOW[required.this]
    message = GUARD_TEXT % ("datetime" if required.this == T.DATETIME else "smalldatetime")
    if rc.oracle:
        raised = o_raise([message, " || TO_CHAR(", value, ", 'YYYY-MM-DD')"], date=date)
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
    return _node(pieces, vtype.sql(dialect="tsql"), atomic=True, ora="DATE" if date else "TIMESTAMP")


def implicit_context(node):
    """The edge context of a cast of the edge pass (``tsql_cast_src`` "implicit:<context>"), else None."""
    source = node.meta_get("tsql_cast_src") if hasattr(node, "meta_get") else None
    if isinstance(source, str) and source.startswith("implicit:"):
        return source.split(":", 1)[1]
    return None


def fold_uuid(node, rc):
    """The uniqueidentifier literal fold (the family fold of the edge pass; it replaces ``tsql_expr._uuid_literal``):
    the text literal ``node`` as SQL Server converts it next to a uniqueidentifier value: the guid at its start
    (``tsql_numbers.uuid_text_value``), ``CAST('<guid>' AS UUID)`` on PostgreSQL (uuid_in reads more forms than SQL
    Server: 32 hex digits) and the upper-case text on Oracle (a uniqueidentifier is VARCHAR2(36) of the SQL Server
    text there); R25 (Msg 8169) for a text that is not one."""
    text = literal_text(node)
    guid = uuid_text_value(text)
    if guid is None:
        rc.refuse("R25", node=node, detail="'%s' next to a uniqueidentifier value: SQL Server converts the text and "
                  "raises Msg 8169 (it is not a uniqueidentifier text)" % text[:40])
        return None
    if rc.postgres:
        return own(exp.Cast(this=lit(guid), to=exp.DataType.build("UUID", dialect="postgres")), "X24",
                   "uniqueidentifier")
    return own(lit(guid.upper()), "X24", "uniqueidentifier")


def source_type(node, rc):
    """The T-SQL type of a child of an edge: ``sql_type``, or for a clock function that the type owner types only
    after D01 (GETDATE and CURRENT_TIMESTAMP datetime, SYSDATETIME datetime2(7), SYSDATETIMEOFFSET datetimeoffset(7)
    ..) the type of its D rule kind (``tsql_date_text.kind_of``): ``ISNULL(due_date, GETDATE())`` is a date."""
    if node is None or is_untyped_null(node):
        return None
    dtype = sql_type(node)
    if dtype is not None:
        return dtype
    inner = node
    while isinstance(inner, exp.Paren):
        inner = inner.this
    if isinstance(inner, (exp.CurrentTimestamp, exp.CurrentTimestampLTZ)) or tsql_name(inner) in CLOCKS:
        kind, digits = kind_of(inner, rc)
        if kind is not None:
            return build_type(type_text(kind, digits))
    return None


def _precedence(nodes, rc):
    """``tsql_types._precedence_type`` of ``nodes`` with the types of ``source_type``."""
    nodes = [n for n in nodes if n is not None]
    return _precedence_type(nodes, vtypes={id(n): source_type(n, rc) for n in nodes})


def _unknown_mix(node, values, rc):
    """Fail closed for edges whose required type the owner does not know (no type of highest precedence for
    ``values``): in a typed statement, values of two or more known families (one outside the precedence list, such as
    xml or sql_variant, or a value of unknown type next to two families) are refused (R25), because SQL Server
    converts them to a type that the translation cannot name; True then. A value of unknown type in a typed statement
    is refused too. Else (a
    statement with an untyped table, W19) the edges stay identity edges of unknown type."""
    kinds = {_kind_from(v, source_type(v, rc)) for v in values if v is not None and not _is_null(v)} - {None, "null"}
    if len(kinds) > 1 and getattr(rc, "typed", False):
        rc.refuse("R25", node=node, detail=UNKNOWN_RESULT % (source_name(node), ", ".join(sorted(kinds))))
        return True
    return _unknown_child(node, values, rc)


def _unknown_child(node, values, rc):
    """R25 (and True) when a value of ``values`` that is no NULL and that no rule made has no known type
    (``source_type``) in a typed statement (``_typed_statement``): the edge needs its type; False else."""
    for value in values:
        if value is None or _is_null(value) or made(value) or value.meta_get("tsql_raw"):
            continue
        if source_type(value, rc) is None and _typed_statement(rc):
            rc.refuse("R25", node=node, detail=UNKNOWN_CHILD % (value.sql(dialect="tsql")[:60],
                                                                source_name(node)))
            return True
    return False


OVERFLOW = ("SQL Server raises Msg %s (the constant %s does not fit %s, the type that SQL Server converts it to)")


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


STAR_TYPES = (T.TINYINT, T.UTINYINT, T.SMALLINT, T.INT)


def _text_decimal(text, required):
    """The value of a text converted to the decimal or money type ``required`` (``tsql_facts.read_number_text``, the
    grammar that SQL Server reads), None for a text that is no number there and for a text without a digit (L06
    converts a blank text), "range" for a value that the type does not hold."""
    if not re.search(r"[0-9]", text):
        return None
    target = tsql_convert.type_key(required)
    value = tsql_facts.read_number_text(text, target)
    if isinstance(value, tsql_facts.Raise):
        return None if value.msg == tsql_facts.TEXT_ERRORS[target.split("(")[0]] else "range"
    return None if value is None else Decimal(value.numerator) / Decimal(value.denominator)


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
    decimal literal (cut, padded to char(n), '*' for a tinyint, smallint or int that is too long for a non-Unicode
    type) or the first characters of a text."""
    kr = kind(required)
    text = literal_text(child) if str_literal(child) else None
    number = number_value(child) if text is None else None
    if text is None and number is None:
        return None
    length = text_length(required) if kr == "text" else None
    if text is not None and not (isinstance(child, exp.National) or child.meta_get("tsql_national")) \
            and code_page_misfits(text[:length] if isinstance(length, int) else text):
        return None
    if number is not None and _inexact_literal(child):
        return None
    tsql = required.sql(dialect="tsql")
    if kr == "int":
        if number is not None:
            value = int(number)
        else:
            value = int_text_value(text, T.BIGINT)
            if value is None:
                return None
        low, high = INT_RANGES.get(required.this, INT_RANGES[T.INT])
        if not low <= value <= high:
            return "refuse", OVERFLOW % (_int_overflow(text, number, required), (text or str(number))[:40],
                                         _what(required))
        return "literal", own(num(value), EDGE_RULE, tsql)
    if kr in ("decimal", "money"):
        ps = ps_of(required)
        if number is None:
            number = _text_decimal(text, required)
        if ps is None or number is None:
            return None
        p, scale = ps
        fits = number != "range"
        if fits:
            rounded = number.copy_abs().quantize(Decimal(1).scaleb(-scale), rounding=ROUND_HALF_UP).copy_sign(number)
            if required.this in (T.MONEY, T.SMALLMONEY):
                low, high = MONEY_TRY_RANGE[required.this][1:]
                fits = low <= rounded <= high
            else:
                fits = rounded.copy_abs() < Decimal(10) ** (p - scale)
        if not fits:
            return "refuse", OVERFLOW % ("8115", (text or str(number))[:40], _what(required))
        return "literal", own(num(rounded), EDGE_RULE, tsql)
    if kr == "bit":
        flag = (number != 0) if number is not None else bit_text_flag(text)
        if flag is None:
            return None
        return "literal", bit_literal(flag, rc)
    if kr == "text":
        if number is not None:
            source = _num_text(child)
            if source is None or re.search(r"[eE]", source):
                return None
            source = _number_text(number, source)
            if isinstance(length, int) and len(source) > length:
                dtype = sql_type(child)
                if dtype is None or dtype.this not in STAR_TYPES or required.this in UNICODE_TYPES:
                    return "refuse", OVERFLOW % ("8115", source[:40], _what(required))
                return "literal", own(lit("*"), EDGE_RULE, tsql)
        else:
            if not text.isascii() and required.this not in UNICODE_TYPES:
                return None
            source = text
        source = fit_text(source, required, length)
        if source is None:
            return None
        return "literal", own(lit(source), EDGE_RULE, tsql, nonnull=True)
    return None


def fold_raise(child, required, rc):
    """The run-time error of a literal that SQL Server cannot convert to ``required`` in a lazy edge: an error of the
    class of the SQL Server message (``fold_literal``) when the target reads the branch, typed ``required`` and made by
    E01: Msg 8114 (a text into bigint) a conversion error (``tsql_numbers.raise_text``), the others an overflow
    (``tsql_numbers.raise_overflow``). A VALUES row stays refused."""
    folded = fold_literal(child, required, rc)
    found = re.search(r"Msg (\d+)", folded[1] if folded is not None else "")
    target = target_type(required, rc).sql(dialect="oracle" if rc.oracle else "postgres")
    value = child.copy()
    if found is not None and found.group(1) == "8114":
        text = value if str_literal(value) else lit(value.sql(dialect="tsql"))
        node = raise_text(text, rc, target)
    else:
        node = raise_overflow(value, rc, "TEXT" if kind(required) == "text" else target)
    return own(node, EDGE_RULE, required.sql(dialect="tsql"), strict=True)


def _inexact_literal(child):
    """True for a float literal (its value is the double of the text: 1.005E0 is 1.00499..) or a money literal ($2.7
    rounds into an int, a decimal literal truncates): the literal fold does not take them, the child recipe of
    ``lower_cast`` converts them as the explicit CAST does."""
    inner = child
    while isinstance(inner, (exp.Paren, exp.Neg)):
        inner = inner.this
    return float_literal(inner) or bool(inner.meta_get("tsql_money")) or kind(sql_type(child)) in (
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
    integer = form == "int" and edge.required is not None and kind(edge.required) == "bit"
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
        build = wrap or wrap_in_place
        if integer:
            build(edge.child, lambda v, r=edge.required, c=edge.context, h=edge.shape: own(exp.Cast(
                this=implicit_cast(v, r, c, h), to=exp.DataType.build("INT", dialect="postgres")), "X16", "int",
                strict=True))
        else:
            build(edge.child, lambda v, r=edge.required, c=edge.context, h=edge.shape: implicit_cast(v, r, c, h))
        rc.applied(EDGE_RULE)
    elif edge.decision == "literal" and edge.reason == "fold":
        folded = fold_literal(edge.child, edge.required, rc)
        if folded is not None and folded[0] == "literal":
            if isinstance(folded[1], exp.Boolean) and integer:
                folded = "literal", own(num(1 if folded[1].this else 0), "X15", "bit")
            edge.child.replace(keep_slot(edge.child, folded[1]))
            rc.applied(EDGE_RULE)
    elif edge.decision == "literal" and edge.reason == "raise":
        edge.child.replace(keep_slot(edge.child, fold_raise(edge.child, edge.required, rc)))
        rc.applied(EDGE_RULE)
    elif edge.decision == "literal" and edge.reason == "L01":
        edge.child.meta[L01_DUE] = True
    elif edge.decision == "literal" and edge.reason == "null":
        new = own(exp.Cast(this=exp.Null(), to=exp.DataType.build("INT", dialect="postgres")), "X16", "bit") \
            if integer else typed_null(rc, edge.required.sql(dialect="tsql"))
        edge.child.replace(keep_slot(edge.child, new))
        rc.applied(EDGE_RULE)
    elif edge.decision == "literal" and edge.reason == "X24":
        new = fold_uuid(edge.child, rc)
        if new is not None:
            edge.child.replace(keep_slot(edge.child, new))
            rc.applied(EDGE_RULE)
    return edge


def pg_bit_form(values, rc):
    """The one owner of the physical form of the bit values of an edge group on PostgreSQL: the operands of a
    comparison, IN, BETWEEN, ANY and ALL, the results of CASE, IIF, CHOOSE, COALESCE, ISNULL and NULLIF, the rows of a
    column of a set operation or a VALUES list. "int" when every bit value of the group is an integer there
    (``tsql_types.bit_boolean`` false: a bit variable value, also a NULL one, a number, a CASE of numbers, a scalar
    subquery of one, arithmetic: ``tsql_types._pg_integer_form``), "bool" when one is a boolean (a bit column, a CAST to
    bit, a comparison); None on Oracle or for a group with no bit value (a bare NULL takes the form of the others). A
    child that converts to bit takes the form of its group (``_apply``), and in a "bool" group the integer values take
    ``CAST(v AS BOOLEAN)`` (``pg_bit_settle``): PostgreSQL raises for an integer next to a boolean."""
    if not rc.postgres:
        return None
    bits = [v for v in values if v is not None and not isinstance(v, exp.Null) and bit_value(v)]
    if not bits:
        return None
    return "bool" if any(bit_boolean(v, rc) for v in bits) else "int"


def pg_bit_settle(values, form, rc, wrap=None):
    """In a "bool" group (``pg_bit_form``) the bit values that are integers on PostgreSQL take ``CAST(v AS
    BOOLEAN)`` (``wrap``: the wrapper of a select-list value); the constant 1 or 0 of a bit (a folded bit variable)
    is TRUE or FALSE."""
    if form != "bool":
        return
    build = wrap or wrap_in_place
    for value in values:
        if value is None or isinstance(value, exp.Null) or value.parent is None or not bit_value(value) \
                or bit_boolean(value, rc):
            continue
        build(value, lambda v: own(_pg_boolean_of(v), "X16", "bit", strict=True))
        rc.applied("X16")


def view_query(root):
    """The query of CREATE VIEW and of ALTER VIEW, else None."""
    if isinstance(root, exp.Create) and (root.kind or "").upper() == "VIEW" and isinstance(root.expression, exp.Query):
        return root.expression
    if isinstance(root, exp.Alter) and (root.args.get("kind") or "").upper() == "VIEW":
        actions = root.args.get("actions") or ()
        return actions[0] if len(actions) == 1 and isinstance(actions[0], exp.Query) else None
    return None


def _stored_query(root):
    """The query whose columns a statement stores as new columns: the select of SELECT .. INTO (also a set operation
    whose first select has INTO) and ``view_query``; else None."""
    query = view_query(root)
    if query is not None:
        return query
    first = root
    while isinstance(first, exp.SetOperation):
        first = first.this
    if isinstance(first, exp.Select) and first.args.get("into") is not None:
        return wrapped_set(root)
    return None


def _stored_columns(query):
    """[[the values of one stored column], ..] of ``query`` with the T-SQL type of each column: the items of a select,
    the rows of a set operation (``tsql_types.set_operation_types``)."""
    if isinstance(query, exp.Select):
        values = [item.this if isinstance(item, exp.Alias) else item for item in query.expressions]
        return [([value], sql_type(value)) for value in values if not isinstance(value, exp.Star)
                and not (isinstance(value, exp.Column) and isinstance(value.this, exp.Star))]
    typed = set_operation_types(query) if isinstance(query, exp.SetOperation) else None
    if typed is None or typed.rows is None:
        return []
    return [([row[index] for row in typed.rows], dtype) for index, dtype in enumerate(typed.types)]


def _number_for_bit(value, rc):
    if not bit_value(value):
        return False
    if rc.postgres:
        return not bit_boolean(value, rc)
    if rc.column(value) is not None:
        return False
    items = _pg_derived_items(value) if isinstance(value, exp.Column) else None
    return not items or any(not _is_null(item) and _number_for_bit(item, rc) for item in items)


def _name_starred_bits(select, rc):
    written = select.expressions
    if not any(map(is_star, written)) or not _expand_stars(select, rc):
        return
    kept = {id(item) for item in written}
    numbers = [item for item in select.expressions if id(item) not in kept and _number_for_bit(item, rc)]
    if not numbers:
        select.set("expressions", written)
    for item in numbers:
        alias = free_ident(item.name, rc.target, "alias")
        wrap_in_place(item, lambda v, alias=alias: exp.Alias(this=v, alias=alias))


def storage_bits(root, rc):
    """A bit column that SELECT .. INTO, CREATE VIEW or ALTER VIEW stores: the column of the target is the bit column of
    a created table. PostgreSQL: boolean, so the integer form of a bit value (a bit variable, ~, & | ^ of a bit, a CASE
    of 1 and 0) takes ``CAST(v AS BOOLEAN)`` (``pg_bit_settle``). Oracle: NUMBER(1), so a bit value that is no
    catalogue bit column takes ``CAST(v AS NUMBER(1))``."""
    query = _stored_query(root)
    if query is None:
        return
    if isinstance(query, exp.Select):
        _name_starred_bits(query, rc)
    for values, dtype in _stored_columns(query):
        if kind(dtype) != "bit":
            continue
        bits = [v for v in values if v is not None and not isinstance(v, exp.Null) and v.parent is not None
                and bit_value(v)]
        if rc.postgres:
            pg_bit_settle(bits, "bool", rc, wrap=_wrap_value)
            continue
        for value in bits:
            if _is_null(value) or (isinstance(value, exp.Column) and rc.column(value) is not None):
                continue
            _wrap_value(value, lambda v: own(exp.Cast(this=v, to=exp.DataType.build("NUMBER(1)",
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
    if context not in COMPARE_CONTEXTS or source is None or required is None or kind(source) != "text":
        return required
    if required.this in (T.TINYINT, T.UTINYINT, T.SMALLINT):
        return build_type("int")
    if required.this in (T.TIME, T.DATETIME2, T.TIMESTAMPTZ) and _fraction(required) < 7:
        return build_type({T.TIME: "time(7)", T.DATETIME2: "datetime2(7)"}.get(required.this, "datetimeoffset(7)"))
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
    children = [value for value in list(group) + [edge.child for edge in edges] if value is not None]
    values = list({id(value): value for value in children}.values())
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
    return any(volatile_counts(node, rc))


def _refuse_copy(node, what, rc):
    rc.refuse("R25", node=node, detail=COPY_DETAIL % (what, node.sql(dialect="tsql")[:60]))


def _d14_pair(a, b, rc):
    """(datetime on the 1/300 s grid, datetime2, time or datetimeoffset value) when ``a`` and ``b`` are a D14 pair
    (``d14_sides``, the classification of D14 itself), else None; a typed NULL and a time next to another kind are
    none."""
    if _is_null(a) or _is_null(b):
        return None
    if (kind_of(a, rc)[0] == "time") != (kind_of(b, rc)[0] == "time"):
        return None
    return d14_sides(a, b, rc)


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


def subquery_output(query):
    """The one output value of a subquery (an ``exp.Select`` with one item that is no ``*``), else None."""
    while isinstance(query, (exp.Subquery, exp.Paren)):
        query = query.this
    if not isinstance(query, exp.Select) or len(query.expressions) != 1 or is_star(query.expressions[0]):
        return None
    item = query.expressions[0]
    return item.this if isinstance(item, exp.Alias) else item


ROW_BOUND = ("the subquery of %s has %s and a row limit (TOP, OFFSET or FETCH): SQL Server converts its output after "
             "these row operations, and a conversion of the output inside the subquery changes its rows")


def row_bound(query, order=True):
    """The row operation of the subquery ``query`` that reads the value of its one output before a row limit (TOP,
    OFFSET, FETCH), else None (measured on SQL Server 2022:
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
    DATE: ``tsql_date_values.dt_exact`` gives None, the exact value is the value). A set operation:
    ``_in_set_operation``."""
    if setop_outputs(query) is not None:
        _in_set_operation(parent, subject, query, ledger, rc)
        return
    value = subquery_output(query)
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
    if _type_null_output(query, required, "in_query", ledger, rc, form=pg_bit_form([subject], rc)):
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


def _type_null_output(query, required, context, ledger, rc, form=None):
    """On PostgreSQL the untyped NULL that the subquery ``query`` selects gets the type ``required`` (True then):
    PostgreSQL gives such an output the type text, which it does not compare or compute with a number or a date. The
    first argument of ISNULL gets it on both targets, because its type is the type of the result."""
    query = unwrap_query(query) if isinstance(query, exp.Expression) else None
    typed = rc.postgres or context == "first"
    value = subquery_output(query) if typed and isinstance(query, exp.Select) else None
    if value is None or not is_untyped_null(value) or required is None or kind(required) == "text":
        return False
    edge = ledger.record(Edge(query, "expressions", 0, value, context, required=required, shape="literal"))
    ledger.decide(edge, "literal", reason="null")
    _apply(edge, ledger, rc, form=form)
    _forget_types(query, rc)
    return True


def _forget_types(node, rc):
    memo = rc.data.get(TYPE_MEMO)
    while memo and node is not None:
        memo.pop(id(node), None)
        node = node.parent


def _null_operand(node, other, context, ledger, rc):
    """``_type_null_output`` of a scalar subquery beside a number or a bit: SQL Server types its untyped NULL as
    int. A derived column that holds only an untyped NULL beside a value that is no text is refused: PostgreSQL gives
    it the type text too, and the type that SQL Server gives it is not measured."""
    inner, family = unparen(node), kind(source_type(other, rc))
    if family in (None, "text"):
        return
    if isinstance(inner, exp.Subquery) and family in NUMBER_KINDS + ("bit",):
        _type_null_output(node, build_type("int"), context, ledger, rc)
    if not rc.postgres:
        return
    items = _pg_derived_items(inner) if isinstance(inner, exp.Column) else None
    if items and all(is_untyped_null(item) for item in items):
        rc.refuse("R25", node=node, detail=UNKNOWN_CHILD % (inner.sql(dialect="tsql")[:60],
                                                            source_name(node.parent)))


def _quantified_d14(parent, subject, value, rc):
    """Refuse (R25) and give True when ``subject`` and the output ``value`` of a quantified subquery are a D14 pair
    whose datetime has a fraction."""
    pair = _d14_pair(subject, value, rc)
    if pair is None or dt_exact(pair[0].copy(), rc) is None:
        return False
    rc.refuse("R25", node=parent, detail=QUANTIFIED_D14 % quantifier(parent))
    return True


SETOP_CONVERTS = ("the subquery of %s is a set operation whose branch output %s converts from %s to %s: SQL Server "
                  "converts the output after the set operation, and the target compares the values of each branch in "
                  "its own way")


def setop_outputs(query, rc=None):
    """The one output value of each branch of the set operation ``query`` (UNION, INTERSECT, EXCEPT; through
    parentheses), from left to right; [] when a branch has no one output value; None when ``query`` is no set
    operation. With ``rc`` a branch whose output is ``*`` or ``t.*`` of one known column gives the stand-in of
    ``star_output``."""
    while isinstance(query, (exp.Subquery, exp.Paren)):
        query = query.this
    if not isinstance(query, exp.SetOperation):
        return None
    values = []
    for leaf, _ in setop_leaves(setop_edges(query), query):
        value = subquery_output(leaf)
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
    return isinstance(query, exp.Select) and len(query.expressions) == 1 and is_star(query.expressions[0]) \
        and query.args.get("from_") is not None


def star_output(query, rc):
    """A stand-in for the one output of the select ``query`` that is ``*`` or ``t.*`` of one known column (the
    catalogue, a derived table, a CTE or VALUES: ``tsql_outputs._star_columns``): a column node of that name, typed
    with the T-SQL type of the column, that no tree holds; else None. Without the in_query edge
    ``10 IN (SELECT * FROM (SELECT '10' AS c) AS t)`` raises "operator does not exist: integer = text" on PostgreSQL;
    SQL Server 2022 gives 1."""
    if not _star_query(query):
        return None
    while isinstance(query, (exp.Subquery, exp.Paren)):
        query = query.this
    columns = _star_columns(query.expressions[0], query, rc)
    if not columns or len(columns) != 1 or not columns[0][2]:
        return None
    qualifier, name, tsql, _ = columns[0]
    return set_type(exp.column(name, qualifier), tsql)


def _setop_converts(value, source, required):
    """True when SQL Server's conversion of the set-operation output ``value`` (of ``source``) to the compared type
    ``required`` can change a value, merge two values or raise: every pair except one type, two text types, a wider
    integer type, an integer or decimal into a decimal that holds it (a number literal: its value), and an integer of
    the int range into float(53)."""
    if source is None or required is None or tsql_convert.type_key(source) == tsql_convert.type_key(required):
        return False
    ks, kr = kind(source), kind(required)
    if ks == kr == "text":
        return False
    number = number_value(value) if ks in ("int", "decimal") else None
    rank = INT_RANK.get(source.this, 5) if ks == "int" else None
    if kr == "int" and rank is not None:
        return not _int_fits(number, required) if number is not None else rank > INT_RANK.get(required.this, 0)
    if kr == "decimal" and ks in ("int", "decimal"):
        if number is not None:
            return not _decimal_fits(number, required)
        sp, ss = ps_of(source)
        p, s = ps_of(required)
        return ss > s or sp - ss > p - s
    if kr == "float" and rank is not None:
        return rank > INT_RANK[T.INT] or is_real(required)
    return True


def _in_set_operation(parent, subject, query, ledger, rc):
    """IN, ANY, ALL, SOME of a set operation: SQL Server converts the output of the set operation to the compared type
    after the set operation, so a branch output that converts is refused (R25: ``10 IN (SELECT '10' UNION SELECT '9')``
    raised on PostgreSQL; ``1 = ANY (SELECT '1' UNION ALL SELECT ' 1')`` gave two rows on Oracle XE 18c; a conversion
    inside each branch changes INTERSECT and EXCEPT). ORDER BY with a row limit after the set operation is refused by
    ``tsql_rows.nested_setop_limit``. When every branch output has the compared type, only the subject takes the
    in_query edge."""
    word = quantifier(parent)
    outputs = setop_outputs(query, rc)
    if not outputs:
        if any(_star_query(leaf) for leaf, _ in setop_leaves(setop_edges(query), query)):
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
    if is_assignment(node) or isinstance(node.parent, exp.SetItem):
        return
    a, b = node.this, node.expression
    for subject, side, slot in ((a, b, "expression"), (b, a, "this")):
        query = _quantified(side)
        if query is not None:
            _in_query(node, subject, query, ledger, rc, slot)
            return
    required = _precedence([a, b], rc)
    pair = _d14_pair(a, b, rc)
    if pair is not None:
        grid = pair[0]
        if isinstance(node, (exp.NullSafeEQ, exp.NullSafeNEQ)):
            if dt_exact(grid.copy(), rc) is not None:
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
    if _is_null(subject) or null_constant(subject):
        return False
    common = _precedence([subject] + items, rc)
    types = [_precedence([subject, item], rc) for item in items]
    if common is None or any(t is None for t in types):
        return False
    if _converts_apart(node, "this", subject, "in_list", types + [common], rc):
        return True
    return any(_converts_apart(node, "expressions", item, "in_list", [t, common], rc) for item, t in zip(items, types))


def _mark_rewritten(node, context, ledger, rc):
    """Rule E01 decides the edges of ``node`` by the comparisons that it writes: the ledger records the rewrite as a
    parent recipe that E01 discharged."""
    edge = ledger.record(Edge(node, "rewrite", 0, node, context))
    ledger.decide(edge, "parent", obligation=EDGE_RULE)
    edge.discharged = EDGE_RULE
    rc.applied(EDGE_RULE)


def _rewrite(node, new, ledger, rc):
    """Rule E01: ``new`` takes the place of ``node`` (``_mark_rewritten``)."""
    _mark_rewritten(node, "compare", ledger, rc)
    node.replace(keep_slot(node, new))


def _d14_reads(bound, rc):
    """True for the other bound of a BETWEEN with a D14 pair that needs no conversion before D14: a date value, a text
    literal (L01 converts it) or NULL."""
    return str_literal(bound) or is_untyped_null(bound) or kind(source_type(bound, rc)) == "date"


def _zones_apart(parts, rc):
    """True when the BETWEEN of the date values ``parts`` holds a datetimeoffset and a value without a zone that D14
    does not read at +00:00 (a date or a datetime2): the target would read it in the time zone of the session."""
    zoned = [part for part in parts if kind_of(part, rc)[0] == "datetimeoffset"]
    return bool(zoned) and any(kind(source_type(part, rc)) == "date" and _d14_pair(part, zoned[0], rc) is None
                               for part in parts if kind_of(part, rc)[0] != "datetimeoffset")


def _between(node, ledger, rc):
    """BETWEEN: the two comparisons ``x >= low`` and ``x <= high`` (context "between"), each with its own type of
    highest precedence. When x converts in two ways, the BETWEEN is the two comparisons (rule E01); a D14 pair is a
    parent recipe of D14 (it writes both comparisons), but next to a bound that D14 does not read
    (``_d14_reads``, ``_zones_apart``) it is the two comparisons too."""
    value, low, high = node.this, node.args.get("low"), node.args.get("high")
    if value is None or low is None or high is None:
        return
    others = [bound for bound in (low, high) if _d14_pair(value, bound, rc) is None]
    apart = len(others) == 1 and not _d14_reads(others[0], rc)
    apart = apart or len(others) < 2 and _zones_apart([value, low, high], rc)
    if len(others) < 2 and not apart:
        _owe(node, "this", 0, value, "between", None, "D14", ledger, rc)
        return
    first, second = _precedence([value, low], rc), _precedence([value, high], rc)
    if (first is None or second is None) and _unknown_mix(node, [value, low, high], rc):
        return
    if apart or _converts_apart(node, "this", value, "between", [first, second], rc):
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
    precedence (``tsql_types._precedence_type``, the type that ``sql_type`` gives the node)."""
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
            _mark_rewritten(node, "case_compare", ledger, rc)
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
    if is_untyped_null(first):
        return
    _null_operand(first, node.expressions[0], "first", ledger, rc)
    _settle([_edge(node, "expressions", 0, node.expressions[0], "first", _first_type(first, node.expressions[0], rc),
                   rc)], ledger, rc, group=[first])


def _first_type(first, second, rc):
    """The type that ISNULL, LAG and LEAD convert ``second`` to: the type of ``first``. A text ``first`` that can be
    longer than its declared length (``result_text_width``) gives the length that holds ``second`` within that
    width; a longer ``second`` than a length that is not measured is refused."""
    dtype = source_type(first, rc)
    length = text_length(dtype) if kind(dtype) == "text" else None
    if not isinstance(length, int):
        return dtype
    width = result_text_width(first)
    if str_literal(second) or kind(source_type(second, rc)) == "text":
        size = value_size(second)
    else:
        size = len(_num_text(second) or "") or LIKE_LENGTH
    size = min(size, width) if isinstance(size, int) else width
    if size > 1 and size > result_text_width(first, least=True):
        rc.refuse("R25", node=second, detail=WIDTH_DETAIL % _what(source_type(second, rc)))
        return dtype
    if width <= length:
        return dtype
    return build_type(("nvarchar(%d)" if dtype.this in UNICODE_TYPES else "varchar(%d)") % max(length, size))


NUMBER_RANK = {"int": 1, "decimal": 2, "money": 2, "float": 3}


def _nullif_promotes(a, b, rc):
    """True when NULLIF(a, b) of PostgreSQL has the number type of ``b``: PostgreSQL returns the first operand of the
    comparison, which it promotes when the two number families have no common operator (NULLIF(1, 2.2) is numeric)."""
    if not rc.postgres:
        return False
    ranks = [NUMBER_RANK.get(kind(source_type(value, rc)), 0) for value in (a, b)]
    return 0 < ranks[0] < ranks[1]


def _nullif(node, ledger, rc):
    """NULLIF(a, b): SQL Server compares a and b in their type of highest precedence and returns a with its own type
    and value (context "nullif"). When b converts, b gets the child recipe; when a converts, a and b are a D14 pair,
    or PostgreSQL would give the NULLIF the higher number type of b (``_nullif_promotes``), NULLIF is
    ``CASE WHEN a = b THEN NULL ELSE a END`` (rule E01), whose comparison converts a copy of a and whose result keeps
    a."""
    a, b = node.this, node.expression
    if a is None or b is None:
        return
    required = _precedence([a, b], rc)
    if required is None and _unknown_mix(node, [a, b], rc):
        return
    probe = plan(Edge(node, "this", 0, a, "nullif", source=source_type(a, rc), required=required, shape=shape_of(a)), rc)
    if probe[0] == "identity" and not _d14_pair(a, b, rc) and not _nullif_promotes(a, b, rc):
        _settle([_edge(node, "expression", 0, b, "nullif", required, rc)], ledger, rc, group=[a])
        return
    if _volatile(a, rc):
        _refuse_copy(node, "NULLIF", rc)
        return
    comparison = made_compare(exp.EQ, a.copy(), b, rc)
    new = case([(comparison, exp.Null())], a)
    dtype = sql_type(a)
    if dtype is not None:
        set_type(new, dtype.copy())
    _rewrite(node, new, ledger, rc)
    _compare(comparison, ledger, rc)


def _greatest(node, ledger, rc):
    _results(node, ledger, rc, "result", [node.this] + list(node.expressions or ()), "expressions")


def _anonymous(node, ledger, rc):
    """CHOOSE(i, a, b, ..): the values a, b, .. are the results (its type is their type of highest precedence, which
    X27 gives the CASE it writes). Another function keeps the rule of that function."""
    if not is_choose(node):
        return
    required = _results(node, ledger, rc, "result", list(node.expressions[1:]), "values")
    if required is not None and not node.meta_get("tsql_type"):
        set_type(node, required.copy())


LAG_TEXT_DETAIL = ("a text default of %s converted to %s on Oracle: SQL Server converts the default on every row, "
                   "and the text parse of the date type on every row of the window does not finish within the "
                   "statement limit on Oracle (measured on XE: 30 s for one row)")
LAG_LOB_DETAIL = ("a varchar(max) or nvarchar(max) default of %s converted to %s: Oracle has no window function of a "
                  "CLOB; CAST the default and the first value to varchar(4000)")


def _lag(node, ledger, rc):
    """LAG / LEAD(x, k, default): the default has the type of x (context "first"; a typed NULL x keeps its type:
    LAG(CAST(NULL AS int), 1, N'abc') converts the default to int). On Oracle a text default that is no literal into
    a date or time type is refused (``LAG_TEXT_DETAIL``), and so is a max text as the default of a longer text than
    Oracle holds outside a CLOB."""
    default = node.args.get("default")
    if default is None or is_untyped_null(node.this):
        return
    required = source_type(node.this, rc)
    if rc.oracle and required is not None and kind(required) in ("date", "time") and not str_literal(default) \
            and kind(source_type(default, rc)) == "text":
        rc.refuse("R25", node=node, detail=LAG_TEXT_DETAIL % (type(node).__name__.upper(), _what(required)))
        return
    required = _first_type(node.this, default, rc)
    if rc.oracle and tsql_convert.long_varchar(required) and text_length(source_type(default, rc)) == "max":
        rc.refuse("R25", node=node, detail=LAG_LOB_DETAIL % (type(node).__name__.upper(), _what(required)))
        return
    _settle([_edge(node, "default", 0, default, "first", required, rc)], ledger, rc, group=[node.this])


def _arithmetic(node, ledger, rc):
    """+ - * / %: a text operand of a number operand is a parent recipe of X14 (``x14_text_operand`` converts it to
    the number type, or leaves a blank text to ``blank_number``); a bit operand of a number operand on PostgreSQL
    (a boolean there) gets the child recipe to the number type (X16 before); the number families compute as SQL
    Server (the operator rules X01, X02, X05 own the result types), and so does an operand of unknown type: no edge
    is recorded for it."""
    sides = (node.this, node.expression)
    _null_operand(sides[0], sides[1], "arithmetic", ledger, rc)
    _null_operand(sides[1], sides[0], "arithmetic", ledger, rc)
    types = [source_type(s, rc) for s in sides]
    kinds = [_kind_from(s, t) for s, t in zip(sides, types)]
    for text_index, number_index, slot in ((0, 1, "this"), (1, 0, "expression")):
        if kinds[text_index] == "text" and not made(sides[text_index]) and kinds[number_index] in NUMBER_KINDS \
                and types[number_index] is not None:
            _owe(node, slot, 0, sides[text_index], "arithmetic", types[number_index], "X14", ledger, rc)
            return
    if not rc.postgres or "bit" not in kinds:
        return
    required = _precedence(list(sides), rc)
    if required is None or kind(required) not in NUMBER_KINDS:
        return
    _settle([_edge(node, slot, 0, side, "arithmetic", required, rc) for side, slot, k in
             zip(sides, ("this", "expression"), kinds) if k == "bit"
             and not isinstance(side, (exp.Predicate, exp.Connector, exp.Not, exp.Is))], ledger, rc)


def _like(node, ledger, rc):
    """LIKE: SQL Server compares the text of a value of another family (a number, a date: its SQL Server text, which
    the D23 and X09 rules write); context "like", to varchar(60) (nvarchar when the other side is Unicode)."""
    sides = [(node.this, "this"), (node.expression, "expression")]
    unicode = any(isinstance(s, exp.National) or (sql_type(s) is not None and sql_type(s).this in
                                                  UNICODE_TYPES) for s, _ in sides)
    required = build_type(("nvarchar(%d)" if unicode else "varchar(%d)") % LIKE_LENGTH)
    edges = [_edge(node, slot, 0, side, "like", required, rc) for side, slot in sides
             if side is not None and tsql_types.kind_of(side) not in ("text", None, "null")]
    _settle(edges, ledger, rc)


HANDLERS = {
    exp.EQ: _compare, exp.NEQ: _compare, exp.GT: _compare, exp.GTE: _compare, exp.LT: _compare, exp.LTE: _compare,
    exp.NullSafeEQ: _compare, exp.NullSafeNEQ: _compare, exp.In: _in, exp.Between: _between, exp.Case: _case,
    exp.If: _iif, exp.Coalesce: _coalesce, exp.Nullif: _nullif, exp.Greatest: _greatest, exp.Least: _greatest,
    exp.Anonymous: _anonymous, exp.Lag: _lag, exp.Lead: _lag, exp.Add: _arithmetic, exp.Sub: _arithmetic,
    exp.Mul: _arithmetic, exp.Div: _arithmetic, exp.Mod: _arithmetic, exp.Like: _like, exp.ILike: _like,
}


TRANSPARENT = frozenset({
    exp.Abs, exp.Acos, exp.All, exp.And, exp.Any, exp.ApproxDistinct, exp.Ascii, exp.Asin, exp.Atan, exp.Atan2, exp.Avg,
    exp.BitwiseAnd, exp.BitwiseLeftShift, exp.BitwiseNot, exp.BitwiseOr, exp.BitwiseRightShift, exp.BitwiseXor,
    exp.Cast, exp.Ceil, exp.Chr, exp.Collate, exp.Concat, exp.ConcatWs, exp.Convert, exp.Cos, exp.Cot, exp.Count,
    exp.CumeDist, exp.CurrentSchema, exp.CurrentTimestamp, exp.CurrentTimestampLTZ, exp.CurrentUser, exp.Date,
    exp.DateAdd, exp.DateDiff, exp.DateFromParts, exp.Day, exp.Degrees, exp.DenseRank, exp.Dot, exp.DPipe, exp.Escape,
    exp.Exists, exp.Exp, exp.Extract, exp.FirstValue, exp.Floor, exp.GroupConcat, exp.Grouping, exp.GroupingId, exp.Is,
    exp.JSONExtractScalar, exp.LastDay, exp.LastValue, exp.Left, exp.Length, exp.Ln, exp.Log, exp.Lower, exp.Max,
    exp.Min, exp.Month, exp.Neg, exp.NextValueFor, exp.Not, exp.Ntile, exp.NumberToStr, exp.ObjectId, exp.OpenJSON,
    exp.Or, exp.Paren, exp.PercentRank, exp.PercentileCont, exp.PercentileDisc, exp.Pi, exp.Pow, exp.Radians, exp.Rand,
    exp.Rank, exp.Repeat, exp.Replace, exp.Reverse, exp.Right, exp.Round, exp.RowNumber, exp.SHA2, exp.Sign, exp.Sin,
    exp.Soundex, exp.Space, exp.Sqrt, exp.Stddev, exp.StrPosition, exp.Stuff, exp.Substring, exp.Sum, exp.Tan, exp.Time,
    exp.TimeFromParts, exp.TimeStrToTime, exp.TimeToStr, exp.Timestamp, exp.TimestampFromParts, exp.TimestampTrunc,
    exp.Translate, exp.Trim, exp.TryCast, exp.TsOrDsToDate, exp.Unicode, exp.Upper, exp.Uuid, exp.Year, exp.AtTimeZone,
    exp.Xor, exp.Distinct,
})


def _operator(node):
    """True for a node of the operator scope of the fail-closed rule: an operator, a predicate or a function."""
    return isinstance(node, (exp.Binary, exp.Func, exp.Predicate, exp.Unary))


def _fail_closed(node, rc):
    """A node class with no handler (not ``TRANSPARENT``) whose typed children are in different type families is
    refused (R25): its implicit conversions are not known."""
    kinds = set()
    for child in node.iter_expressions():
        if isinstance(child, (exp.DataType, exp.Identifier, exp.Var)) or _is_null(child):
            continue
        found = tsql_types.kind_of(child)
        if found not in (None, "null"):
            kinds.add(found)
    if len(kinds) > 1:
        rc.refuse("R25", node=node, detail=UNKNOWN_NODE % (source_name(node), ", ".join(sorted(kinds))))


def _set_plan(value, vtype, union, context, rc):
    """The decision of a set-operation operand or a VALUES row ``value`` (its type ``vtype``) in the column of the
    union type ``union`` (the edge selection of X29 before; contexts "edge" and "values"): "child" for a value that
    SQL Server converts with a change (``changes``: a decimal scale or integral part, money, the datetime grid, a
    date range of datetime or smalldatetime), a text literal of a number, date or time union, a bit of a
    number union on PostgreSQL, a char value of a varchar union on PostgreSQL (X11 pads it), a value of a char or
    nchar union of another type (SQL Server pads every row), on PostgreSQL an exact number with fewer
    decimals than a decimal or money union (``_short_scale``), an integer that a money union does not hold
    (``changes``), and a value of another family; "literal" for a text
    literal of a uniqueidentifier union; "child" for a text value of a bit union (SQL Server converts it to bit);
    the value of a variable whose declared type is not text (the text of a time value on Oracle) is no literal here;
    "null" for a typed NULL of another family (``_null_apart``); "identity" else."""
    if union is not None and _is_null(value) and _null_apart(vtype, union, rc):
        return "null"
    if made(value) or _is_null(value) or union is None:
        return "identity"
    ku, kv = kind(union), kind(vtype)
    literal = str_literal(value) and not (value.meta_get("tsql_v01_value") and kv not in (None, "text"))
    if ku == "uuid":
        if literal:
            return "literal"
        return "child" if kv not in (None, "uuid") else "identity"
    if ku == "text":
        if union.this in (T.CHAR, T.NCHAR):
            if vtype is not None and not _same_type(vtype, union):
                return "child"
        elif rc.postgres and not literal and vtype is not None and vtype.this in (T.CHAR, T.NCHAR) \
                and isinstance(text_length(vtype), int):
            return "child"
        return "child" if kv not in (None, "text") and not literal else "identity"
    if ku == "bit":
        return "child" if kv == "text" else "identity"
    if ku not in ("decimal", "money", "int", "float", "date", "time"):
        return "identity"
    if rc.postgres and ku in NUMBER_KINDS and kv == "bit":
        return "child"
    if literal:
        return "child" if ku in UNION_CAST_KINDS else "identity"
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
    if ku == "money" and kv == "int" and changes(value, vtype, union, context, rc):
        return "child"
    if kv == ku or (ku in NUMBER_KINDS and kv in NUMBER_KINDS + ("bit",)):
        return "identity"
    return "child"


def _raises_folded(value, union, shape, rc):
    """True for a literal set-operation operand or VALUES row that SQL Server cannot convert to the union type
    ``union`` (``fold_literal`` refuses it): it raises when the target reads its row (``fold_raise``)."""
    if shape != "literal" or kind(union) not in ("int", "decimal", "money", "text"):
        return False
    folded = fold_literal(value, union, rc)
    return folded is not None and folded[0] == "refuse"


def _set_edges(root, ledger, rc):
    """The operands of the set operations and the rows of the VALUES lists of ``root`` (``tsql_setops._union_rows``:
    the union types of ``set_operation_types``): the checks of X29 first (``check_set_operation``; NEXT VALUE
    FOR in a VALUES list of a derived table), then each value is an edge of its column (``_set_plan``), decided by
    the table."""
    for query, typed in _union_rows(root, rc):
        if isinstance(query, exp.Values):
            found = _sequence_in(typed.rows)
            if found is not None:
                rc.refuse("R25", node=found, detail=SEQUENCE_DERIVED_DETAIL % _sequence_name(found))
            context = "values"
        else:
            check_set_operation(typed, rc)
            context = "edge"
        for index, union in enumerate(typed.types):
            column = [row[index] for row in typed.rows]
            if union is None and _unknown_mix(query, column, rc):
                continue
            form = pg_bit_form(column, rc)
            _set_column(query, typed, index, union, context, form, ledger, rc)
            pg_bit_settle(column, form, rc, wrap=_wrap_value)


def _recursive_bits(root, rc):
    """The bit form of each column of the body of a recursive CTE on PostgreSQL: SQL Server requires the same types of
    its anchor and recursive members, so the body has no union edges (``tsql_setops._union_rows``), but a bit variable
    of one member is an integer there and a bit column of another a boolean ("UNION types integer and boolean cannot be
    matched"): the column takes the form of ``pg_bit_form`` (``pg_bit_settle``)."""
    if not rc.postgres:
        return
    for query in root.find_all(exp.SetOperation):
        if not _recursive_body(query) or _setop_inner(query):
            continue
        leaves = _branches(query, False)
        if not leaves or any(is_star(i) for leaf in leaves for i in leaf.expressions) \
                or any(len(leaf.expressions) != len(leaves[0].expressions) for leaf in leaves):
            continue
        for index in range(len(leaves[0].expressions)):
            column = [leaf.expressions[index].unalias() for leaf in leaves]
            pg_bit_settle(column, pg_bit_form(column, rc), rc, wrap=_wrap_value)


def _set_column(query, typed, index, union, context, form, ledger, rc):
    """The edges of the column ``index`` of a set operation or a VALUES list (``_set_edges``)."""
    first_nulls = null_pairs(typed, index) if rc.postgres else ()
    for row_number, row in enumerate(typed.rows):
        value = row[index]
        vtype = typed.vtypes.get(id(value))
        decision = "null" if id(value) in first_nulls else _set_plan(value, vtype, union, context, rc)
        edge = Edge(query, "column%d" % index, row_number, value, context, source=vtype, required=union,
                    shape=shape_of(value))
        if decision == "child" and context in LAZY_CONTEXTS and _raises_folded(value, union, edge.shape, rc):
            ledger.decide(ledger.record(edge), "literal", reason="raise")
            _apply(edge, ledger, rc, form=form)
            continue
        if decision == "identity":
            if vtype is None and not _is_null(value) and not made(value) and not value.meta_get("tsql_raw") \
                    and _typed_statement(rc):
                ledger.decide(ledger.record(edge), "refuse", reason=UNKNOWN_CHILD % (
                    value.sql(dialect="tsql")[:60], source_name(query)))
                _apply(edge, ledger, rc, wrap=_wrap_value, form=form)
                continue
            ledger.decide(ledger.record(edge), "identity", reason=None if vtype is not None else "unknown")
            continue
        if decision == "null" and vtype is not None:
            decision, entry, reason = _plan_null(edge, rc)
            ledger.decide(ledger.record(edge), decision, entry=entry, reason=reason)
            _apply(edge, ledger, rc, form=form)
            continue
        if decision in ("literal", "null"):
            ledger.decide(ledger.record(edge), "literal", reason="X24" if decision == "literal" else "null")
            _apply(edge, ledger, rc, form=form)
            continue
        decision, entry, reason = certify(edge, rc) if vtype is not None else ("child", None, None)
        ledger.decide(ledger.record(edge), decision, entry=entry, reason=reason)
        _apply(edge, ledger, rc, wrap=_wrap_value, form=form)


def elaborate(root, rc):
    """The edge pass (see the module text): opens the ledger of the statement, records and decides the edges of
    ``root`` (deepest node first, then the set operations and VALUES lists) and applies their recipes."""
    ledger = rc.data[LEDGER_KEY] = Ledger()
    if root is None or not isinstance(root, exp.Expression):
        return
    with tsql_owner.owner_scope("edges"):
        for node in reversed(list(root.dfs())):
            if node is not root and node.parent is None:
                continue
            if made(node):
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
    for node in root.find_all(exp.Cast, exp.Convert):
        if made(node) or node.meta_get(SOURCE_TYPE_KEY) is not None:
            continue
        value = cast_parts(node)[0]
        dtype = source_type(value, rc) if value is not None else None
        if dtype is not None:
            node.meta[SOURCE_TYPE_KEY] = dtype


def cast_source_type(node):
    """The source fact of the cast ``node`` (``_cast_sources``), or None."""
    return node.meta_get(SOURCE_TYPE_KEY)


def ledger_check(root, rc):
    """The final obligation check (see the module text): R25 internal when the edge pass did not run, when an edge
    has no decision, or when a parent obligation was not discharged; R25 for a text literal that the pass left to L01
    (``L01_DUE``) and that is still a text."""
    ledger = ledger_of(rc)
    if ledger is None:
        rc.refuse("R25", detail=LEDGER_DETAIL % "the implicit conversions were not read")
        return
    for edge in ledger.open_edges():
        what = "the implicit conversion of %s in %s" % (edge.slot, source_name(edge.parent))
        if edge.decision is None:
            rc.refuse("R25", node=edge.parent, detail=LEDGER_DETAIL % (what + " has no decision"))
        else:
            rc.refuse("R25", node=edge.parent, detail=LEDGER_DETAIL % (
                what + " was left to a step that did not write it"))
    for literal in root.find_all(exp.Literal, exp.National) if rc.enabled("L01") else ():
        if literal.meta_get(L01_DUE) and kind(sql_type(literal)) in (None, "text"):
            rc.refuse("R25", node=literal, detail=L01_LEFT % literal.sql(dialect="tsql")[:60])
