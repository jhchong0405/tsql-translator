"""Query-structure and text-semantics rules of the T-SQL translator: Q and T.

Steps: P10 (``QUERY_RULES``: Q01-Q22) and P11 (``TEXT_RULES``: T01-T06). The B05/B06 hint and OPTION removal and
the R15 refusal are in ``tsql.py``. Ported from the probe prototypes ``results/query_rules_prototype.py`` (type-free
Q rules), ``results/query_likeconv.py`` (T01 LIKE sets) and the hand-proved forms of ``results/query.json`` and
``results/select.json``; every rule id below is a row of the spec.

Q rules (P10, whole-statement rules in this order, because later rules need the shape the earlier ones make):

* Q20 / Q21 ``INFORMATION_SCHEMA`` views and ``sys.*`` views become derived tables over the target dictionary
  (the shims of QUERY-30/31); Q22 the metadata functions (``OBJECT_ID``, ``DB_NAME()``, ``@@VERSION`` ..). The
  shim nodes carry ``meta["tsql_shim"]`` (the T rules leave them alone) and ``meta["tsql_raw"]`` (the rename pass
  writes them as made). PostgreSQL also has the constraint views KEY_COLUMN_USAGE, TABLE_CONSTRAINTS,
  REFERENTIAL_CONSTRAINTS and CONSTRAINT_COLUMN_USAGE, built from pg_constraint with the SQL Server rows (Oracle
  refuses them, R32). ``OBJECT_ID`` without a type finds the object of the table namespace first. ``SCHEMA_NAME(id)``
  reads the schema id of the sys.schemas shim; ``SUSER_NAME(id)`` / ``SUSER_SNAME(sid)`` are refused (R25). W07,
  also for a metadata function that the target keeps as written.
* Q15 named ``WINDOW`` (Oracle), Q16 ``WITH ROLLUP / CUBE``, Q17 ``GROUPING_ID`` (PostgreSQL), Q06 ``ORDER BY
  (SELECT NULL)`` (Oracle), Q13 ``PERCENTILE_* .. OVER`` and Q14 ``IGNORE NULLS`` (PostgreSQL), Q18 PIVOT, Q19
  UNPIVOT, Q10 recursive CTE (R26), Q12 set-operation precedence, Q11 ``EXCEPT`` -> ``MINUS`` (Oracle), Q02 ``TOP n
  PERCENT``, Q03 ``TOP n WITH TIES``, Q04 ``TOP (subquery)`` and non-literal OFFSET / FETCH counts, Q05 TOP in a
  UNION branch (Oracle), Q09 derived-table column lists (Oracle, R29), Q08 ``VALUES`` tables (Oracle), Q07 APPLY
  (Oracle) and Q01 ``FROM DUAL`` (Oracle) last.

Column references that a P10 rule makes have no node number: the pipeline numbers and types the new nodes after
P10, and the rename pass then writes them like the user's names (``_ref``).

T rules (P11): ``rc.text_rules`` is the "SQL Server text rules" switch (on by default in Read, always on in
Write, where the text comparisons are also M08). With the switch off, a text comparison, ORDER BY, GROUP BY or
DISTINCT adds W02 and is left as it is.

* T05 (whole statement, first): GROUP BY, DISTINCT, UNION and window PARTITION BY keys of text become
  ``UPPER(RTRIM(x))`` (``RTRIM(x)`` under a case-sensitive COLLATE); a select item, HAVING, ORDER BY or window
  reference to a merged key shows ``MIN(x)`` (a key inside ROLLUP / CUBE / GROUPING SETS: ``CASE WHEN
  GROUPING(<key>) = 1 THEN NULL ELSE MIN(x) END``), also an outer reference in a correlated subquery (PostgreSQL).
  ``*`` of a select that merges rows is expanded from its sources (a table function there is refused, R25). A
  DISTINCT select with a window or subquery item becomes the derived table ``u_`` of a GROUP BY select; the deepest
  select is merged first. EXCEPT / INTERSECT with text columns: ``SELECT MIN(u_.a) .. FROM (<left>) u_ WHERE EXISTS
  (SELECT UPPER(RTRIM(u_.a)) EXCEPT|INTERSECT <right, folded>) GROUP BY UPPER(RTRIM(u_.a))``. A set-operation column
  without a name gets ``c<n>_``. W03.
* T03 (whole statement): a set operation whose ORDER BY sorts text is wrapped (``SELECT <names> FROM (..) u_ ORDER
  BY ..``) so that the sort key can be an expression.
* T06 ``COLLATE``: ``*_CS_*``, ``*_BIN``, ``*_BIN2`` are dropped and mark the expression case-sensitive (trailing
  spaces are still ignored); an order (ORDER BY, <, >, BETWEEN, MIN, MAX) under ``*_CS_*`` is refused (R30: SQL
  Server sorts 'a' < 'B' < 'b' there); ``*_CI_*`` marks it case-insensitive (also with the switch off);
  DATABASE_DEFAULT is dropped; other collations and accent-insensitive ones are refused (R30).
* T02 text ``=``, ``<>``, ``<``, ``>``, IN (lists and subqueries), BETWEEN, ANY/ALL, simple CASE, NULLIF,
  IS [NOT] DISTINCT FROM and ``COUNT(DISTINCT x)``: both sides ``UPPER(RTRIM(..))`` (literals folded at translation
  time when ASCII); ``column = 'literal'`` in a WHERE or ON keeps the index: ``(col LIKE 'pai%' OR .. the case
  variants of the first three characters) AND UPPER(RTRIM(col)) = 'PAID'`` (catalogue columns only). W03 for a
  column-to-column comparison.
  An operand of unknown type against a date-like or number-like literal (``'2024-03-02'``, ``'5'``) is no text
  evidence: Read leaves it as written. In Write, a comparison whose operands have no known type is refused (R19).
  An order (``<``, ``>``, BETWEEN, ``> ALL`` / ``ANY``) compares the T03 sort keys of both sides, so that a filter
  and an ORDER BY of the same column agree, as on SQL Server ('Ébène' sorts with E, punctuation before the
  letters). IN / ANY / ALL subqueries fold every branch of a set operation. Oracle: RTRIM of an all-blank value is
  NULL, so every RTRIM is ``NVL2(x, NVL(RTRIM(x), ' '), NULL)`` there (``_rtrim``).
* T01 LIKE with T-SQL patterns (port of ``query_likeconv.py``): single-character sets become LIKE with ``ESCAPE
  '\\'``, real sets a regular expression (``REGEXP_LIKE(x, '^..$', 'cn')`` / ``x ~ '^..$'``), an unclosed ``[``
  never matches, a varchar match expression ignores its trailing blanks (also before an empty pattern: ``x LIKE
  ''`` matches the all-blank values; every rewritten form is UNKNOWN for a NULL value, as the LIKE), ``[]`` or a
  trailing escape character is refused (R27); with T02 the match is case-insensitive (``UPPER(x) LIKE 'PAT'`` or
  the regex flag ``i`` / ``~*``). W05 for a range or a non-literal pattern.
* T03 ORDER BY (also window and WITHIN GROUP ORDER BY) of text, trailing blanks removed: Oracle
  ``NLSSORT(RTRIM(x), 'NLS_SORT=UCA0700_DUCET_CI_VN')``, PostgreSQL ``LOWER(RTRIM(x)) COLLATE "und-x-icu"``
  (``LOWER(RTRIM(x))`` with W25 when the database has no ``und-x-icu``: ``Options.icu_collations``); a ``*_BIN`` /
  ``*_BIN2`` key ``NLSSORT(RTRIM(x), 'NLS_SORT=BINARY')`` / ``RTRIM(x) COLLATE "C"``. W03.
* T04 ``MIN`` / ``MAX`` of text by the T03 key, the binary-smallest value of a tie shown: Oracle ``MIN(x) KEEP
  (DENSE_RANK FIRST|LAST ORDER BY <T03 key>)`` (W25), PostgreSQL ``(array_agg(x ORDER BY <T03 key> [DESC], x
  COLLATE "C") FILTER (WHERE x IS NOT NULL))[1]``; in a window ``MIN(x COLLATE "en-US-x-icu")`` (without that
  collation: W25).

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
  modules (``tsql.py`` raises at import when two modules register the same key). This module registers
  ``("oracle", "lateral_sql")`` (Q07) and ``("oracle", "set_operation")`` (Q11).
* Pre-pass (optional, P2): ``PREPASS_RULES = [Rule(id, fn)]`` with ``fn(text, tokens, rc) -> [(start, end,
  new_text)]``: edits on raw character spans of one GO batch (``end`` exclusive), applied after the core rewrites of
  ``tsql.py``. ``tokens`` come from ``tsql_dialects.TsqlX().tokenize(text)`` (inclusive ``start`` / ``end``
  offsets; strings and comments are single tokens or no tokens, so an edit never lands inside them by accident).
  Use it only for a form that SQLGlot cannot parse (for example ``DELETE .. OUTPUT .. WHERE``).
"""

import math
import re
from fractions import Fraction

import sqlglot
from sqlglot import exp, transforms

from . import tsql_dialects
from . import tsql_odoo
from . import tsql_owner
from .tsql_base import (BIT_TYPES, NUMERIC_TYPES, TEXT_TYPES, WARNING_VARIANTS, Rule, int_literal, literal_text,
                       number_literal, raw, set_type, str_literal)
from .tsql_base import owner_type as tsql_type
from .tsql_names import catalogue_ident, free_ident

T = exp.DataType.Type
PAD_TYPES = frozenset({T.VARCHAR, T.CHAR, T.TEXT})
COMPARISONS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)
NULL_SAFE = (exp.NullSafeEQ, exp.NullSafeNEQ)  # IS NOT DISTINCT FROM, IS DISTINCT FROM
WRAPPER_ALIAS = "u_"


# -- shared helpers -----------------------------------------------------------------------------------------------

def _shim(node):
    return node is not None and bool(node.meta_get("tsql_shim"))


def _mark_shim(tree):
    """Mark a tree of target SQL that a rule made: the T rules leave it alone (``tsql_shim``) and the rename pass
    writes it as made (``tsql_raw``; the pipeline numbers every node again after P10, so without the mark a
    dictionary name such as USER or ROWNUM would be quoted as a reserved word)."""
    for node in tree.walk():
        node.meta["tsql_shim"] = True
        node.meta["tsql_raw"] = True
    return tree


def _func(name, *args):
    """A target function call written as made (``RTRIM(x)``, ``NLSSORT(x, '..')``)."""
    node = exp.Anonymous(this=name, expressions=list(args))
    node.meta["tsql_raw"] = True
    return node


def _ident(name, quoted=False):
    return exp.Identifier(this=name, quoted=quoted)


def _ref(name, table=None, dtype=None, late=False):
    """A column reference that the rename pass writes like the user's names (catalogue spelling, or the spelling of
    the derived table or CTE that it reads).

    A P10 rule (``late`` False) leaves it without a node number: the pipeline numbers and types every new node
    after P10 (``type_tree``), which binds it to its own catalogue column. A P11 rule (``late`` True) runs after
    that pass, so the reference carries the number -1 that makes the rename pass treat it as the user's (several
    nodes with -1 before ``type_tree`` would all take the catalogue key of one of them)."""
    column = exp.Column(this=_ident(name), table=_ident(table) if table else None)
    if late:
        for node in column.walk():
            node.meta["nid"] = -1
    if dtype is not None:
        set_type(column, dtype.copy())
    return column


def _dual():
    return raw(exp.From(this=exp.Table(this=_ident("DUAL"))))


def _type_copy(node, default=None):
    dtype = tsql_type(node)
    while dtype is None and isinstance(node, (exp.Collate, exp.Paren)):
        node = node.this  # T05 runs before T06 drops a COLLATE: the value keeps its type
        dtype = tsql_type(node)
    if dtype is not None:
        return dtype.copy()
    return exp.DataType.build(default, dialect="tsql") if default else None


def _output_name(item):
    """The output column name of a select item (its alias, or the name of a bare column), else None."""
    if isinstance(item, exp.Alias):
        return item.alias or None
    if isinstance(item, exp.Column) and not isinstance(item.this, exp.Star):
        return item.name or None
    return None


def _star(item):
    return isinstance(item, exp.Star) or (isinstance(item, exp.Column) and isinstance(item.this, exp.Star))


def _leftmost_select(query):
    while True:
        if isinstance(query, exp.SetOperation):
            query = query.this
        elif isinstance(query, exp.Subquery):
            query = query.this
        else:
            return query if isinstance(query, exp.Select) else None


def _constant(node):
    """True for a literal or an expression without a column or a subquery (GROUP BY must not list it)."""
    return node.find(exp.Column, exp.Query) is None


def _swap(node, new, root):
    """Put ``new`` where ``node`` is; returns the statement root (``new`` when ``node`` was the root)."""
    if node is root:
        return new
    node.replace(new)
    return root


def _has_modifiers(node):
    return any(node.args.get(key) is not None for key in ("order", "limit", "offset"))


def _template(sql, rc, **subs):
    """A tree of target SQL (parsed with the target dialect, marked as shim) with the placeholder columns ``subs``
    (bare column names) replaced by copies of the given nodes."""
    cache = rc.data.setdefault("tsql_query_templates", {})
    key = (rc.target, sql)
    if key not in cache:
        cache[key] = _mark_shim(sqlglot.parse_one(sql, read=tsql_dialects.target_dialect(rc.target)))
    tree = cache[key].copy()
    for column in list(tree.find_all(exp.Column)):
        if not column.table and column.name in subs:
            new = subs[column.name].copy()
            if column is tree:
                tree = new
            else:
                column.replace(new)
    return tree


# -- text kinds and the case-insensitive fold ---------------------------------------------------------------------

def _kind(node):
    """"text", "other" (a known type that is not text), "null" or "unknown" for one operand."""
    while isinstance(node, (exp.Paren, exp.Collate)) and tsql_type(node) is None:
        node = node.this  # a COLLATE key is text when its value is (T05 runs before T06 drops the COLLATE)
    if isinstance(node, exp.Null):
        return "null"
    if str_literal(node):
        return "text"
    if number_literal(node) or isinstance(node, exp.Boolean):
        return "other"
    dtype = tsql_type(node)
    if dtype is None:
        return "unknown"
    return "text" if dtype.this in TEXT_TYPES else "other"


def _merge_kinds(kinds):
    kinds = [k for k in kinds if k != "null"]
    if "other" in kinds:
        return "other"
    if "text" in kinds:
        return "text"
    return "unknown" if kinds else "null"


def _rules_on(rc):
    """T02 is active: SQL Server text rules apply by default (the switch is on and, in Write, M08 is enabled)."""
    return rc.text_rules and rc.enabled("T02") and not (rc.write and not rc.enabled("M08"))


GUARD_FREE = (exp.Column, exp.Literal, exp.Null, exp.National, exp.Boolean, exp.Var, exp.Parameter, exp.Placeholder,
              exp.Subquery, exp.Query, exp.Star, exp.Tuple, exp.DataType, exp.Identifier, exp.Predicate, exp.Connector,
              exp.Not)
MADE_MARKS = ("tsql_made", "tsql_raw", "tsql_shim", "tsql_rule_made")
UNTYPED_OPERAND = ("the type of %s is not known to the translator, so the SQL Server text rules (comparison, sort and "
                   "grouping without case and trailing blanks) cannot be applied to it; CAST it to its type")


def _untyped_operand(node, rc):
    """Fail-closed lever of group GA: ``node`` (under its parentheses and COLLATE) when it
    is an expression of the user (a function, an operator, a CASE) whose T-SQL type the type owner does not know
    while every column in it has a type, else None. The type decides whether the text rules apply; a T rule that
    skips such an operand compares, sorts or groups it as the target does. A column (its type is the catalogue's: W19
    in Read, R19 in Write), a literal,
    a NULL, a variable, a subquery, a constant and a node that a rule made are not guarded, nor is a statement that
    P7 did not type (``rc.typed``)."""
    while isinstance(node, (exp.Paren, exp.Collate)):
        node = node.this
    if node is None or not rc.typed or isinstance(node, GUARD_FREE) or _constant(node):
        return None
    if any(node.meta_get(mark) for mark in MADE_MARKS) or tsql_type(node) is not None:
        return None
    if any(tsql_type(column) is None for column in node.find_all(exp.Column)):
        return None
    return node


def _guard_untyped(operands, rc, extra_kinds=()):
    """R25 (``UNTYPED_OPERAND``) when an operand of a text rule has no T-SQL type (``_untyped_operand``) and no other
    operand shows that the rule compares numbers or dates (kind "other"; ``extra_kinds``: the projection kind of an
    IN or ANY / ALL subquery). The operands are the two sides of a comparison, IS [NOT] DISTINCT FROM or NULLIF, the
    subject and the values of IN, BETWEEN and a simple CASE, or one value: COUNT(DISTINCT), an ORDER BY item, MIN /
    MAX, a GROUP BY, DISTINCT or PARTITION BY key, a column of a set operation that merges or sorts its rows. In Write
    the comparisons whose operands have no text evidence stay with the R19 of the T02 helpers. Only while the
    text rules are on (``_rules_on``). It raises the refusal; with R25 in ``_disabled`` (a negative control) it returns
    False and the rule goes on as before the guard."""
    if not _rules_on(rc):
        return False
    operands = [o for o in operands if o is not None]
    untyped = [o for o in operands if _untyped_operand(o, rc) is not None]
    if not untyped:
        return False
    kinds = [_kind(o) for o in operands if not any(o is u for u in untyped)] + list(extra_kinds)
    if "other" in kinds:
        return False
    if rc.write and len(operands) > 1 and ("text" not in kinds or _literal_only_evidence(operands, [_kind(o) for o in
                                                                                                    operands])):
        return False
    node = _untyped_operand(untyped[0], rc)
    rc.refuse("R25", node=node, detail=UNTYPED_OPERAND % node.sql(dialect="tsql")[:80])
    return False


def _set_leaves_iterative(setop):
    """The leaf queries of the set-operation tree ``setop`` (left to right, with an explicit stack: a chain of 1,000
    branches needs no recursion) and whether a node of the tree merges rows (UNION without ALL, EXCEPT, INTERSECT)."""
    leaves, merges, stack = [], False, [setop]
    while stack:
        node = stack.pop()
        while isinstance(node, exp.Subquery) and not node.alias and node.this is not None:
            node = node.this
        if isinstance(node, exp.SetOperation):
            merges = merges or not isinstance(node, exp.Union) or bool(node.args.get("distinct"))
            stack.append(node.expression)
            stack.append(node.this)
        else:
            leaves.append(node)
    return leaves, merges


def _guard_set_columns(setop, rc, indexes=None):
    """``_guard_untyped`` for each output column (``indexes``: only these positions) of the set operation ``setop``,
    over the items of all its branches."""
    leaves, _ = _set_leaves_iterative(setop)
    selects = [_leftmost_select(leaf) for leaf in leaves]
    if not selects or any(s is None or any(_star(i) for i in s.expressions) for s in selects):
        return
    width = len(selects[0].expressions)
    if any(len(s.expressions) != width for s in selects):
        return
    for index in range(width) if indexes is None else indexes:
        if 0 <= index < width:
            _guard_untyped([s.expressions[index].unalias() for s in selects], rc)


def _guard_merged_keys(root, rc):
    """The fail-closed lever of T05: every GROUP BY, DISTINCT and PARTITION BY key and every column of a set operation
    that merges rows has a T-SQL type, or the statement is refused (``_guard_untyped``)."""
    for select in root.find_all(exp.Select):
        if _shim(select):
            continue
        group = select.args.get("group")
        if group is not None:
            for key in _group_keys(group):
                _guard_untyped([key], rc)
        if select.args.get("distinct") is not None:
            for item in select.expressions:
                if not _star(item):
                    _guard_untyped([item.unalias()], rc)
    for setop in root.find_all(exp.SetOperation):
        parent = setop.parent
        while isinstance(parent, exp.Subquery) and not parent.alias:
            parent = parent.parent
        if _shim(setop) or isinstance(parent, exp.SetOperation):
            continue
        if _set_leaves_iterative(setop)[1]:
            _guard_set_columns(setop, rc)
    for window in root.find_all(exp.Window):
        if not _shim(window):
            for key in window.args.get("partition_by") or ():
                _guard_untyped([key], rc)


COLLATION_STOPS = (exp.Query, exp.Subquery, exp.Predicate, exp.Connector, exp.Not)


def _collate_mark(node):
    """The collation kind that T06 left on ``node`` or on an operand whose collation flows into it (SQL Server: a
    function or CASE result keeps the explicit collation of its text argument: ``LEFT(code COLLATE
    Latin1_General_BIN2, 3) = 'abc'`` is case-sensitive; also MIN / MAX). A condition or a subquery does not pass
    its collation on."""
    if node is None:
        return None
    if isinstance(node, exp.Collate):
        return _collation_kind(node.expression)
    for sub in node.walk(bfs=True, prune=lambda n: n is not node and isinstance(n, COLLATION_STOPS)):
        if isinstance(sub, exp.Collate):
            return _collation_kind(sub.expression)
        mark = sub.meta_get("tsql_collate")
        if mark:
            return mark
    return None


def _mode(nodes, rc):
    """"ci" (case-insensitive, trailing spaces ignored), "cs" (case-sensitive, trailing spaces ignored) or None
    (leave the text comparison as it is)."""
    marks = {_collate_mark(n) for n in nodes if n is not None}
    if "ci" in marks:
        return "ci" if rc.enabled("T02") else None
    if marks & {"cs", "bin"}:
        return "cs" if _rules_on(rc) else None
    return "ci" if _rules_on(rc) else None


def _linguistic_order(nodes, rc):
    """R30 for an order (ORDER BY, <, >, BETWEEN, MIN, MAX) under a case-sensitive linguistic collation (*_CS_*):
    SQL Server sorts 'a' < 'B' < 'b' there, and the binary order of the targets differs. Equality, IN, LIKE,
    GROUP BY and DISTINCT under *_CS_* are exact (binary with RTRIM: q h01); *_BIN / *_BIN2 orders are binary on
    every engine. Returns True when the caller must stop."""
    if "cs" not in {_collate_mark(n) for n in nodes if n is not None}:
        return False
    rc.refuse("R30", node=nodes[0], message=CS_ORDER_REFUSAL)
    return True


def _note_off(rc, rule):
    """W02: the switch is off and a text comparison, sort or grouping was left case-sensitive."""
    if not rc.text_rules:
        rc.warn("W02", rule=rule)


def _record(rc):
    rc.applied("T02")
    if rc.write:
        rc.applied("M08")


def _strip_folds(node, ci):
    """The operand under redundant UPPER( ) / LOWER( ) / RTRIM( ) wrappers (UPPER(RTRIM(UPPER(x))) =
    UPPER(RTRIM(x))), also under the Oracle blank guard of ``_rtrim``."""
    while True:
        if ci and isinstance(node, (exp.Upper, exp.Lower)):
            node = node.this
        elif isinstance(node, exp.Trim) and node.args.get("position") == "TRAILING" \
                and node.args.get("expression") is None:
            node = node.this
        elif isinstance(node, exp.Anonymous) and (node.name or "").upper() == "RTRIM" and len(node.expressions) == 1:
            node = node.expressions[0]
        elif isinstance(node, exp.Anonymous) and node.meta_get("tsql_rtrim"):
            node = node.expressions[0]
        else:
            return node


def _fold_text(text, mode, order=False):
    text = text.rstrip(" ")
    if mode != "ci":
        return text
    return text.lower() if order else text.upper()


BLANK = " "


def _rtrim(node, rc):
    """``RTRIM(node)``. Oracle: ``NVL2(node, NVL(RTRIM(node), ' '), NULL)``: RTRIM of an all-blank value is NULL there
    ('' is NULL), where SQL Server compares it as ''. The single blank keeps such a value non-NULL, equal to the other
    blank values and below every other text (an RTRIM result never ends with a blank), so ``<>``, NOT, GROUP BY,
    COUNT(DISTINCT) and joins treat it as SQL Server does. Also a NOT NULL catalogue column keeps the NVL2 test: on
    the NULL side of an outer join or OUTER APPLY it is NULL, and SQL Server compares that NULL as UNKNOWN."""
    if not rc.oracle:
        return _func("RTRIM", node)
    new = _func("NVL2", node, _func("NVL", _func("RTRIM", node.copy()), exp.Literal.string(BLANK)), exp.Null())
    new.meta["tsql_rtrim"] = True
    return new


def _order_key(node, mode, rc):
    """The operand of a text order (<, >, <=, >=, BETWEEN, > ALL / ANY): the T03 sort key (``_sort_key``), so that
    a filter keeps the rows that ORDER BY puts on the same side ('Ébène' sorts with E, punctuation before the
    letters, case ignored), as SQL Server orders them. Oracle ``NLSSORT(<blank-guarded RTRIM>,
    'NLS_SORT=UCA0700_DUCET_CI_VN')``, PostgreSQL ``LOWER(RTRIM(x)) COLLATE "und-x-icu"``; a string literal is
    trimmed now (an all-blank one is ' ' on Oracle) and lower-cased when it is ASCII; on PostgreSQL it takes the
    collation of the other side (``x BETWEEN 'a' COLLATE .. AND ..`` is a syntax error there); "cs" (T06 BIN): the
    BINARY / "C" key."""
    text = literal_text(node)
    if text is None:
        return set_type(_sort_key(_strip_folds(node, mode == "ci"), mode, rc), _type_copy(node, "nvarchar(4000)"))
    trimmed = text.rstrip(" ")
    if rc.oracle:
        value = exp.Literal.string(trimmed or BLANK)
        if isinstance(node, exp.National) or node.meta_get("tsql_national"):
            value = exp.National(this=trimmed or BLANK)
            value.meta["tsql_national"] = True
        collation = "NLS_SORT=UCA0700_DUCET_CI_VN" if mode == "ci" else "NLS_SORT=BINARY"
        return set_type(_func("NLSSORT", value, exp.Literal.string(collation)), _type_copy(node, "varchar(8000)"))
    if mode == "cs":
        value = exp.Literal.string(trimmed)
    else:
        value = exp.Literal.string(trimmed.lower()) if trimmed.isascii() \
            else exp.Lower(this=exp.Literal.string(trimmed))
    return set_type(value, _type_copy(node, "varchar(8000)"))


def _fold(node, mode, rc, order=False):
    """``UPPER(RTRIM(node))`` ("ci") or ``RTRIM(node)`` ("cs"), with the Oracle blank guard of ``_rtrim``; for an order
    (<, >, BETWEEN) the T03 sort key (``_order_key``). A string literal is folded now when it is ASCII (the engines
    fold non-ASCII letters with their own rules, so both sides then use the engine's UPPER); an all-blank literal is
    ' ' on Oracle."""
    if order:
        return _order_key(node, mode, rc)
    text = literal_text(node)
    if text is not None and (text.isascii() or mode == "cs"):
        folded = _fold_text(text, mode, order)
        if rc.oracle and folded == "":
            folded = BLANK
        new = exp.National(this=folded) if isinstance(node, exp.National) else exp.Literal.string(folded)
        if node.meta_get("tsql_national"):
            new.meta["tsql_national"] = True
        return set_type(new, _type_copy(node, "varchar(8000)"))
    inner = _strip_folds(node, mode == "ci")
    new = _rtrim(inner.copy(), rc)
    if mode == "ci":
        new = exp.Lower(this=new) if order else exp.Upper(this=new)
    return set_type(new, _type_copy(node, "nvarchar(4000)"))


def _min(node):
    """``MIN(node)``: the value shown for a group merged by T02 (T05; T04 leaves it alone)."""
    new = exp.Min(this=node)
    new.meta["tsql_t05"] = True
    return set_type(new, _type_copy(node, "nvarchar(4000)"))


def _same(a, b):
    """True when two expressions name the same value as T-SQL compares them (names without case; a column with or
    without its table qualifier)."""
    if type(a) is not type(b):
        return False
    if isinstance(a, exp.Column):
        if a.name.lower() != b.name.lower():
            return False
        ta, tb = (a.table or "").lower(), (b.table or "").lower()
        return not ta or not tb or ta == tb
    return _norm(a) == _norm(b)


def _norm(node):
    copy = node.copy()
    for column in copy.find_all(exp.Column):
        column.set("table", None)
    for ident in copy.find_all(exp.Identifier):
        ident.set("this", ident.name.lower())
        ident.set("quoted", False)
    return copy.sql(dialect="tsql")


def _header_alias(item, rc):
    """The alias that keeps the output name of a select item that a rule rewrites: a copy of the user's alias (the
    rename pass then applies the N02 header policy), else the catalogue spelling of a bare column. None for an item
    that has no name (an expression without an alias: SQL Server gives it none, and AS "" is invalid SQL on both
    targets): the rewritten item stays without an alias (``_named``)."""
    if isinstance(item, exp.Alias):
        return item.args["alias"].copy()
    if _output_name(item) is None:
        return None
    info = rc.column(item)
    ident = catalogue_ident(info.name, rc.target, "alias") if info is not None \
        else free_ident(item.name, rc.target, "alias")
    ident.meta["tsql_raw"] = True
    return ident


def _named(new, item, rc):
    """``new`` (the rewritten select item ``item``) with the output name of ``item`` (``_header_alias``), or ``new``
    itself when ``item`` has no name."""
    alias = _header_alias(item, rc)
    return new if alias is None else exp.Alias(this=new, alias=alias)


# == Q rules ======================================================================================================

# -- Q20 / Q21: catalogue views -----------------------------------------------------------------------------------

OWN = "SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA')"


def _lower_name(column):
    """QUERY-30: plain (all upper-case) Oracle names show in lower case, so ``WHERE TABLE_NAME = 'orders'`` works."""
    return "CASE WHEN %s = UPPER(%s) THEN LOWER(%s) ELSE %s END" % (column, column, column, column)


ORACLE_SHIMS = {
    ("information_schema", "tables"):
        "SELECT SYS_CONTEXT('USERENV', 'DB_NAME') AS table_catalog, %s AS table_schema, %s AS table_name, "
        "'BASE TABLE' AS table_type FROM all_tables WHERE owner = %s UNION ALL SELECT SYS_CONTEXT('USERENV', "
        "'DB_NAME'), %s, %s, 'VIEW' FROM all_views WHERE owner = %s"
        % (_lower_name("owner"), _lower_name("table_name"), OWN, _lower_name("owner"), _lower_name("view_name"), OWN),
    ("information_schema", "views"):
        "SELECT SYS_CONTEXT('USERENV', 'DB_NAME') AS table_catalog, %s AS table_schema, %s AS table_name, text_vc AS "
        "view_definition FROM all_views WHERE owner = %s" % (_lower_name("owner"), _lower_name("view_name"), OWN),
    ("information_schema", "columns"):
        "SELECT SYS_CONTEXT('USERENV', 'DB_NAME') AS table_catalog, %s AS table_schema, %s AS table_name, %s AS "
        "column_name, column_id AS ordinal_position, CASE nullable WHEN 'Y' THEN 'YES' ELSE 'NO' END AS is_nullable, "
        "LOWER(data_type) AS data_type, char_length AS character_maximum_length, data_precision AS "
        "numeric_precision, data_scale AS numeric_scale FROM all_tab_columns WHERE owner = %s"
        % (_lower_name("owner"), _lower_name("table_name"), _lower_name("column_name"), OWN),
    ("information_schema", "routines"):
        "SELECT %s AS routine_schema, %s AS routine_name, object_type AS routine_type FROM all_procedures WHERE owner "
        "= %s AND object_type IN ('PROCEDURE', 'FUNCTION')" % (_lower_name("owner"), _lower_name("object_name"), OWN),
    ("sys", "objects"):
        "SELECT object_id, %s AS name, CASE object_type WHEN 'TABLE' THEN 'U' WHEN 'VIEW' THEN 'V' WHEN 'PROCEDURE' "
        "THEN 'P' WHEN 'FUNCTION' THEN 'FN' WHEN 'SEQUENCE' THEN 'SO' WHEN 'TRIGGER' THEN 'TR' ELSE 'X' END AS type, "
        "created AS create_date, last_ddl_time AS modify_date FROM all_objects WHERE owner = %s"
        % (_lower_name("object_name"), OWN),
    ("sys", "tables"):
        "SELECT object_id, %s AS name, created AS create_date, last_ddl_time AS modify_date FROM all_objects WHERE "
        "owner = %s AND object_type = 'TABLE'" % (_lower_name("object_name"), OWN),
    ("sys", "views"):
        "SELECT object_id, %s AS name, created AS create_date, last_ddl_time AS modify_date FROM all_objects WHERE "
        "owner = %s AND object_type = 'VIEW'" % (_lower_name("object_name"), OWN),
    ("sys", "columns"):
        "SELECT o.object_id, %s AS name, tc.column_id, CASE tc.nullable WHEN 'Y' THEN 1 ELSE 0 END AS is_nullable "
        "FROM all_tab_columns tc JOIN all_objects o ON o.owner = tc.owner AND o.object_name = tc.table_name AND "
        "o.object_type IN ('TABLE', 'VIEW') WHERE tc.owner = %s" % (_lower_name("tc.column_name"), OWN),
    ("sys", "schemas"):
        "SELECT user_id AS schema_id, %s AS name FROM all_users" % _lower_name("username"),
}
PG_NOT_SYSTEM = "NOT IN ('pg_catalog', 'information_schema')"
# The INFORMATION_SCHEMA constraint views are built from pg_constraint with the SQL Server rows: the information_schema
# views of PostgreSQL show a constraint only to the table owner (CONSTRAINT_COLUMN_USAGE) or to a role with a write
# privilege (TABLE_CONSTRAINTS, REFERENTIAL_CONSTRAINTS), and CONSTRAINT_COLUMN_USAGE lists the referenced columns
# of a FOREIGN KEY under the referenced table. SQL Server shows the constraints of every table on which the user has a
# permission (also SELECT only, as the PostgreSQL role) and lists the referencing columns. NOT NULL is no constraint on SQL
# Server (PostgreSQL 18 keeps it in pg_constraint as contype 'n'), an EXCLUDE (contype 'x') has no SQL Server
# equivalent: both are left out.
PG_CONSTRAINT_ROWS = (
    "c.oid = k.conrelid AND n.oid = c.relnamespace AND c.relkind IN ('r', 'p') AND n.nspname <> "
    "'information_schema' AND n.nspname NOT LIKE 'pg\\_%' AND (pg_has_role(c.relowner, 'USAGE') OR "
    "has_table_privilege(c.oid, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER') OR "
    "has_any_column_privilege(c.oid, 'SELECT, INSERT, UPDATE, REFERENCES'))")
PG_CONSTRAINT_NAME = ("current_database()::text AS constraint_catalog, n.nspname::text AS constraint_schema, "
                      "k.conname::text AS constraint_name")
PG_TABLE_NAME = ("current_database()::text AS table_catalog, n.nspname::text AS table_schema, c.relname::text AS "
                 "table_name")
PG_KEY_COLUMNS = (
    "SELECT %s FROM pg_catalog.pg_constraint AS k, pg_catalog.pg_class AS c, pg_catalog.pg_namespace AS n, "
    "pg_catalog.pg_attribute AS a WHERE a.attrelid = k.conrelid AND a.attnum = ANY(k.conkey) AND %s AND ")
PG_FK_RULE = ("CASE %s WHEN 'c' THEN 'CASCADE' WHEN 'n' THEN 'SET NULL' WHEN 'd' THEN 'SET DEFAULT' ELSE 'NO ACTION' "
              "END AS %s")
PG_SHIMS = {
    ("information_schema", "tables"): "SELECT * FROM information_schema.tables WHERE table_schema " + PG_NOT_SYSTEM,
    ("information_schema", "views"): "SELECT * FROM information_schema.views WHERE table_schema " + PG_NOT_SYSTEM,
    ("information_schema", "columns"): "SELECT * FROM information_schema.columns WHERE table_schema " + PG_NOT_SYSTEM,
    ("information_schema", "routines"):
        "SELECT * FROM information_schema.routines WHERE routine_schema " + PG_NOT_SYSTEM,
    ("information_schema", "key_column_usage"): PG_KEY_COLUMNS % (
        PG_CONSTRAINT_NAME + ", " + PG_TABLE_NAME + ", a.attname::text AS column_name, array_position(k.conkey, "
        "a.attnum) AS ordinal_position", "k.contype IN ('p', 'u', 'f')") + PG_CONSTRAINT_ROWS,
    ("information_schema", "table_constraints"):
        "SELECT " + PG_CONSTRAINT_NAME + ", " + PG_TABLE_NAME + ", CASE k.contype WHEN 'p' THEN 'PRIMARY KEY' WHEN "
        "'u' THEN 'UNIQUE' WHEN 'f' THEN 'FOREIGN KEY' ELSE 'CHECK' END AS constraint_type, CASE WHEN k.condeferrable "
        "THEN 'YES' ELSE 'NO' END AS is_deferrable, CASE WHEN k.condeferred THEN 'YES' ELSE 'NO' END AS "
        "initially_deferred FROM "
        "pg_catalog.pg_constraint AS k, pg_catalog.pg_class AS c, pg_catalog.pg_namespace AS n WHERE k.contype IN "
        "('p', 'u', 'f', 'c') AND " + PG_CONSTRAINT_ROWS,
    ("information_schema", "referential_constraints"):
        "SELECT " + PG_CONSTRAINT_NAME + ", current_database()::text AS unique_constraint_catalog, un.nspname::text AS "
        "unique_constraint_schema, COALESCE(u.conname, ui.relname)::text AS unique_constraint_name, CASE "
        "k.confmatchtype WHEN 'f' THEN 'FULL' WHEN 'p' THEN 'PARTIAL' ELSE 'SIMPLE' END AS match_option, "
        + PG_FK_RULE % ("k.confupdtype", "update_rule") + ", " + PG_FK_RULE % ("k.confdeltype", "delete_rule") + " "
        "FROM pg_catalog.pg_constraint AS k JOIN pg_catalog.pg_class AS c ON c.oid = k.conrelid JOIN "
        "pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace JOIN pg_catalog.pg_class AS ui ON ui.oid = k.conindid "
        "JOIN pg_catalog.pg_namespace AS un ON un.oid = ui.relnamespace LEFT JOIN pg_catalog.pg_constraint AS u ON "
        "u.conindid = k.conindid AND u.conrelid = k.confrelid AND u.contype IN ('p', 'u') WHERE k.contype = 'f' AND "
        + PG_CONSTRAINT_ROWS,
    ("information_schema", "constraint_column_usage"): PG_KEY_COLUMNS % (
        PG_TABLE_NAME + ", a.attname::text AS column_name, " + PG_CONSTRAINT_NAME,
        "k.contype IN ('p', 'u', 'f', 'c')") + PG_CONSTRAINT_ROWS,
    ("sys", "objects"):
        "SELECT c.oid::bigint AS object_id, c.relname::text AS name, CASE c.relkind WHEN 'r' THEN 'U' WHEN 'p' THEN "
        "'U' WHEN 'v' THEN 'V' WHEN 'm' THEN 'V' WHEN 'S' THEN 'SO' ELSE 'X' END AS type, n.oid::bigint AS schema_id "
        "FROM pg_catalog.pg_class AS c JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace WHERE c.relkind "
        "IN ('r', 'p', 'v', 'm', 'S') AND n.nspname " + PG_NOT_SYSTEM + " AND n.nspname NOT LIKE 'pg\\_toast%'",
    ("sys", "tables"):
        "SELECT c.oid::bigint AS object_id, c.relname::text AS name, n.oid::bigint AS schema_id FROM "
        "pg_catalog.pg_class AS c JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace WHERE c.relkind IN "
        "('r', 'p') AND n.nspname " + PG_NOT_SYSTEM + " AND n.nspname NOT LIKE 'pg\\_toast%'",
    ("sys", "views"):
        "SELECT c.oid::bigint AS object_id, c.relname::text AS name, n.oid::bigint AS schema_id FROM "
        "pg_catalog.pg_class AS c JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace WHERE c.relkind IN "
        "('v', 'm') AND n.nspname " + PG_NOT_SYSTEM,
    ("sys", "columns"):
        "SELECT a.attrelid::bigint AS object_id, a.attname::text AS name, a.attnum AS column_id, CASE WHEN "
        "a.attnotnull THEN 0 ELSE 1 END AS is_nullable FROM pg_catalog.pg_attribute AS a JOIN pg_catalog.pg_class AS "
        "c ON c.oid = a.attrelid JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace WHERE a.attnum > 0 AND "
        "NOT a.attisdropped AND c.relkind IN ('r', 'p', 'v', 'm', 'f') AND n.nspname " + PG_NOT_SYSTEM + " AND "
        "n.nspname NOT LIKE 'pg\\_toast%'",
    ("sys", "schemas"):
        "SELECT n.oid::bigint AS schema_id, n.nspname::text AS name FROM pg_catalog.pg_namespace AS n WHERE "
        "n.nspname " + PG_NOT_SYSTEM + " AND n.nspname NOT LIKE 'pg\\_%'",
}
INFORMATION_SCHEMA_REFUSAL = ("INFORMATION_SCHEMA.%s is not available here: use INFORMATION_SCHEMA.TABLES, "
                              "COLUMNS, VIEWS or ROUTINES%s.")
PG_MORE_VIEWS = " (on PostgreSQL also KEY_COLUMN_USAGE, TABLE_CONSTRAINTS, REFERENTIAL_CONSTRAINTS or CONSTRAINT_COLUMN_USAGE)"


def _catalogue_views(root, rc, schema_name):
    shims = ORACLE_SHIMS if rc.oracle else PG_SHIMS
    changed = False
    for table in list(root.find_all(exp.Table)):
        if (table.db or "").lower() != schema_name or _shim(table):
            continue
        key = (schema_name, table.name.lower())
        if key not in shims:
            if schema_name == "information_schema":
                rc.refuse("R32", node=table, message=INFORMATION_SCHEMA_REFUSAL % (
                    table.name.upper(), PG_MORE_VIEWS if rc.postgres else ""))
            continue  # sys.*: tsql.py refused it already (R32)
        alias = table.args.get("alias")
        alias_ident = alias.this.copy() if alias is not None and alias.this is not None \
            else _ident(table.name.lower())
        body = _template(shims[key], rc)
        root = _swap(table, exp.Subquery(this=body, alias=exp.TableAlias(this=alias_ident)), root)
        changed = True
    if changed:
        rc.warn("W07", rule="Q20" if schema_name == "information_schema" else "Q21")
    return root, changed


def q20_information_schema(root, rc):
    """Q20: INFORMATION_SCHEMA.TABLES / COLUMNS / VIEWS / ROUTINES -> a derived table over the target dictionary
    (Oracle ALL_* views of the current schema with the INFORMATION_SCHEMA column names; PostgreSQL information_schema
    without the system schemas; PostgreSQL also KEY_COLUMN_USAGE, TABLE_CONSTRAINTS without the NOT NULL checks,
    REFERENTIAL_CONSTRAINTS and CONSTRAINT_COLUMN_USAGE). Other INFORMATION_SCHEMA views are refused (R32). W07."""
    new, changed = _catalogue_views(root, rc, "information_schema")
    if changed and new is root:
        rc.applied("Q20")
    return new if new is not root else None


def q21_sys_views(root, rc):
    """Q21: sys.tables / views / objects / columns / schemas -> shims over ALL_OBJECTS / ALL_TAB_COLUMNS / ALL_USERS
    or pg_class / pg_namespace / pg_attribute (other sys.* views are refused by tsql.py, R32). W07."""
    new, changed = _catalogue_views(root, rc, "sys")
    if changed and new is root:
        rc.applied("Q21")
    return new if new is not root else None


# -- Q22: metadata functions --------------------------------------------------------------------------------------

OBJECT_TYPES = {"U": ("TABLE",), "V": ("VIEW",), "P": ("PROCEDURE",), "FN": ("FUNCTION",), "IF": ("FUNCTION",),
                "TF": ("FUNCTION",), "TR": ("TRIGGER",), "SO": ("SEQUENCE",)}
PG_RELKINDS = {"U": "('r', 'p')", "V": "('v', 'm')", "SO": "('S')"}
NOT_SYS_OBJECTS = ("INDEX", "LOB", "PACKAGE BODY", "TYPE BODY")
TABLE_NAMESPACE = ("TABLE", "VIEW", "SEQUENCE", "PROCEDURE", "FUNCTION", "PACKAGE", "TYPE", "SYNONYM")


def _object_name_parts(node, rc):
    """(owner or None, name) of an OBJECT_ID literal ('[dbo].[x]', 'db.dbo.x', 'owner.x'); refuses R33."""
    text = literal_text(node)
    if text is None:
        rc.refuse("R33", node=node)
        return None
    parts = [p.strip().strip("[]\"") for p in text.split(".")]
    name = parts[-1]
    owner = parts[-2] if len(parts) > 1 and parts[-2] and parts[-2].lower() != "dbo" else None
    return owner, name


def _object_id(node, rc):
    parts = _object_name_parts(node.this, rc)
    if parts is None:
        return None
    owner, name = parts
    kind = literal_text(node.expression) if node.expression is not None else None
    kind = kind.strip().upper() if kind else None
    info = rc.schema.table(None, owner, name) if rc.schema is not None and not rc.schema.failed else None
    if rc.oracle:
        exact = info.name if info is not None else name.upper()
        owner_sql = "owner = p__owner" if owner else "owner = %s" % OWN
        lookup = "(SELECT MAX(object_id) FROM all_objects WHERE %s AND object_name = p__name AND %%s)" % owner_sql
        if kind:
            sql = lookup % ("object_type IN (%s)" % ", ".join("'%s'" % t for t in OBJECT_TYPES.get(kind, ("?",))))
        else:
            # SQL Server OBJECT_ID finds the one object of sys.objects with the name: never a partition (an Oracle
            # subobject that carries the table name and its own, larger OBJECT_ID), an index, a LOB or a package /
            # type body. An object of the table namespace comes first: an Oracle trigger may carry the name of a
            # table, and a materialized view is a MATERIALIZED VIEW and a TABLE object of one name (the TABLE is
            # the one that sys.columns and sys.tables show)
            others = "subobject_name IS NULL AND object_type NOT IN (%s)" % ", ".join(
                "'%s'" % t for t in NOT_SYS_OBJECTS)
            sql = "COALESCE(%s, %s)" % (lookup % ("subobject_name IS NULL AND object_type IN (%s)" % ", ".join(
                "'%s'" % t for t in TABLE_NAMESPACE)), lookup % others)
        return _template(sql, rc, p__name=exp.Literal.string(exact),
                         p__owner=exp.Literal.string(owner.upper() if owner else ""))
    exact = info.name if info is not None else name
    target = exact if re.fullmatch(r"[a-z_][a-z0-9_$]*", exact) else '"%s"' % exact.replace('"', '""')
    if owner:
        target = "%s.%s" % (owner.lower() if owner.lower() != "dbo" else "public", target)
    kinds = " AND c.relkind IN %s" % PG_RELKINDS.get(kind, "('?')") if kind else ""
    sql = "(SELECT c.oid::bigint FROM pg_catalog.pg_class AS c WHERE c.oid = to_regclass(p__name)%s)" % kinds
    return _template(sql, rc, p__name=exp.Literal.string(target))


def _db_id_call(node):
    """True for ``DB_ID()`` without an argument (the current database)."""
    return isinstance(node, exp.Anonymous) and (node.name or "").upper() == "DB_ID" and not node.expressions


METADATA_NAMES = frozenset({"DB_NAME", "DB_ID", "USER_NAME", "SUSER_NAME", "SUSER_SNAME", "HOST_NAME",
                            "OBJECT_NAME"})


def _metadata_call(node):
    """True for a node that Q22 reads (also when the target keeps it as written: W07 still applies)."""
    if isinstance(node, (exp.ObjectId, exp.CurrentSchema, exp.CurrentUser)):
        return True
    if isinstance(node, exp.Parameter) and isinstance(node.this, exp.Parameter):
        return node.this.name.upper() in ("VERSION", "SERVERNAME")
    return isinstance(node, exp.Anonymous) and (node.name or "").upper() in METADATA_NAMES


# Lookups of a name by an id that the user's query gives (SCHEMA_NAME(id), OBJECT_NAME(id)): (Oracle, PostgreSQL)
# derived tables that show only the two private columns i__ (the id) and n__ (the name). The user's argument is
# placed outside them, so an unqualified ``object_id`` or a qualifier such as ``c.`` binds to the user's query
# and never to a dictionary column of the same name (ALL_OBJECTS.OBJECT_ID: ORA-01427).
ID_LOOKUPS = {
    "schema": ("SELECT user_id AS i__, %s AS n__ FROM all_users" % _lower_name("username"),
               "SELECT n.oid::bigint AS i__, n.nspname::text AS n__ FROM pg_catalog.pg_namespace AS n"),
    "object": ("SELECT object_id AS i__, %s AS n__ FROM all_objects" % _lower_name("object_name"),
               "SELECT c.oid::bigint AS i__, c.relname::text AS n__ FROM pg_catalog.pg_class AS c"),
}


def _name_by_id(kind, value, rc):
    """``(SELECT k__.n__ FROM (<lookup>) k__ WHERE k__.i__ = <value>)`` (``ID_LOOKUPS``)."""
    lookup = ID_LOOKUPS[kind][0 if rc.oracle else 1]
    return _template("(SELECT k__.n__ FROM (%s) k__ WHERE k__.i__ = p__id)" % lookup, rc, p__id=value)


def _schema_name(schema_id, rc):
    """``SCHEMA_NAME(id)``: the name of the schema whose id the sys.schemas shim of Q21 shows (Oracle ALL_USERS.USER_ID,
    a plain upper-case name in lower case; PostgreSQL pg_namespace.oid)."""
    return _name_by_id("schema", schema_id, rc)


def _metadata_node(node, rc):
    """The target form of one metadata function node, or None."""
    name = (node.name or "").upper() if isinstance(node, exp.Anonymous) else None
    args = node.expressions if isinstance(node, exp.Anonymous) else []
    if isinstance(node, exp.ObjectId):
        return _object_id(node, rc)
    if isinstance(node, exp.Parameter) and isinstance(node.this, exp.Parameter):
        var = node.this.name.upper()
        if var == "VERSION":
            return _template("(SELECT banner FROM v$version WHERE ROWNUM = 1)" if rc.oracle else "version()", rc)
        if var == "SERVERNAME":
            return _template("SYS_CONTEXT('USERENV', 'SERVER_HOST')" if rc.oracle
                             else "CAST(inet_server_addr() AS TEXT)", rc)
        return None
    if isinstance(node, exp.CurrentSchema):
        if node.this is not None:
            return _schema_name(node.this, rc)
        return _template(OWN, rc) if rc.oracle else None
    if isinstance(node, exp.CurrentUser):
        if node.this is not None:  # SUSER_NAME(id), SUSER_SNAME(sid): another login than the current one
            rc.refuse("R25", node=node, detail="SUSER_NAME/SUSER_SNAME with an argument")
            return None
        return _template("SYS_CONTEXT('USERENV', 'SESSION_USER')" if rc.oracle else "SESSION_USER", rc)
    if name == "DB_NAME":
        if args and not _db_id_call(args[0]):
            rc.refuse("R25", node=node, detail="DB_NAME with an argument other than DB_ID()")
            return None
        return _template("SYS_CONTEXT('USERENV', 'DB_NAME')" if rc.oracle else "current_database()", rc)
    if name == "DB_ID" and not args and _db_id_call(node) and isinstance(node.parent, exp.Anonymous) \
            and (node.parent.name or "").upper() == "DB_NAME":
        return None  # DB_NAME(DB_ID()) is the current database: the parent call is written whole
    if name == "DB_ID" and not args:
        return _template("TO_NUMBER(SYS_CONTEXT('USERENV', 'CON_ID'))" if rc.oracle
                         else "(SELECT oid::bigint FROM pg_catalog.pg_database WHERE datname = current_database())",
                         rc)
    if name == "USER_NAME":
        if args:
            rc.refuse("R25", node=node, detail="USER_NAME with an argument")
            return None
        return _template("USER" if rc.oracle else "CURRENT_USER", rc)
    if name in ("SUSER_NAME", "SUSER_SNAME"):
        return _template("SYS_CONTEXT('USERENV', 'SESSION_USER')" if rc.oracle else "SESSION_USER", rc)
    if name == "HOST_NAME" and not args:
        return _template("SYS_CONTEXT('USERENV', 'HOST')" if rc.oracle else "CAST(inet_client_addr() AS TEXT)", rc)
    if name == "OBJECT_NAME":
        if len(args) != 1:
            rc.refuse("R25", node=node, detail="OBJECT_NAME with a database id")
            return None
        return _name_by_id("object", args[0], rc)
    return None


def q22_metadata_functions(root, rc):
    """Q22: OBJECT_ID, OBJECT_NAME, DB_NAME, DB_ID, SCHEMA_NAME, USER_NAME, SUSER_SNAME, HOST_NAME, @@VERSION,
    @@SERVERNAME (children first: OBJECT_NAME(OBJECT_ID(..))). A non-literal OBJECT_ID name is refused (R33). W07."""
    changed = seen = False
    for node in reversed(list(root.walk())):
        if _shim(node) or (node is not root and node.parent is None) or not _metadata_call(node):
            continue
        seen = True
        new = _metadata_node(node, rc)
        if new is None:
            continue
        set_type(new, "int" if isinstance(node, exp.ObjectId) or (node.name or "").upper() == "DB_ID"
                 else "nvarchar(128)")
        root = _swap(node, new, root)
        changed = True
    if changed:
        rc.applied("Q22")
    if seen:
        rc.warn("W07", rule="Q22")
    return None


# -- Q15, Q16, Q17, Q06 -------------------------------------------------------------------------------------------

def q15_window_clause(root, rc):
    """Q15: a named WINDOW clause (Oracle 19c has none) is inlined, also chained windows."""
    for select in list(root.find_all(exp.Select)):
        if select.args.get("windows"):
            transforms.eliminate_window_clause(select)
            rc.applied("Q15")
    return None


def q16_with_rollup(root, rc):
    """Q16: GROUP BY a, b WITH ROLLUP / WITH CUBE -> GROUP BY ROLLUP (a, b) / CUBE (a, b)."""
    for group in list(root.find_all(exp.Group)):
        for key, cls in (("rollup", exp.Rollup), ("cube", exp.Cube)):
            items = group.args.get(key)
            if items and len(items) == 1 and not items[0].expressions and group.expressions:
                group.set(key, [cls(expressions=[e.copy() for e in group.expressions])])
                group.set("expressions", [])
                rc.applied("Q16")
    return None


def q17_grouping_id(root, rc):
    """Q17: GROUPING_ID(a, b) -> GROUPING(a, b) on PostgreSQL (the multi-argument GROUPING gives the same bit mask)."""
    for node in list(root.find_all(exp.GroupingId)):
        root = _swap(node, exp.Grouping(expressions=[e.copy() for e in node.expressions]), root)
        rc.applied("Q17")
    return None


def _select_null(node):
    return isinstance(node, exp.Subquery) and isinstance(node.this, exp.Select) \
        and node.this.args.get("from_") is None and len(node.this.expressions) == 1 \
        and isinstance(node.this.expressions[0], (exp.Null, exp.Literal))


def q06_order_by_select_null(root, rc):
    """Q06: ORDER BY (SELECT NULL) and OVER (ORDER BY (SELECT NULL)) -> ORDER BY NULL on Oracle."""
    for ordered in list(root.find_all(exp.Ordered)):
        if _select_null(ordered.this):
            ordered.set("this", exp.Null())
            rc.applied("Q06")
    return None


# -- Q13, Q14 (PostgreSQL windows) --------------------------------------------------------------------------------

def _percentile_window(node):
    return isinstance(node, exp.Window) and isinstance(node.this, exp.WithinGroup) \
        and isinstance(node.this.this, (exp.PercentileCont, exp.PercentileDisc))


PG_PERCENTILE_CONT = (
    "(SELECT CASE WHEN FLOOR(q.rn) = CEIL(q.rn) THEN q.s[CAST(FLOOR(q.rn) AS INT)] ELSE (CEIL(q.rn) - q.rn) * "
    "q.s[CAST(FLOOR(q.rn) AS INT)] + (q.rn - FLOOR(q.rn)) * q.s[CAST(CEIL(q.rn) AS INT)] END FROM (SELECT "
    "CAST(p__frac AS DOUBLE PRECISION) * (COUNT(u.v) - 1) + 1 AS rn, ARRAY_AGG(CAST(u.v AS DOUBLE PRECISION) ORDER BY "
    "u.v%s) FILTER (WHERE NOT u.v IS NULL) AS s FROM unnest(t__.%s) AS u(v)) AS q)")
ORACLE_PERCENTILE_CONT = ("CASE WHEN FLOOR(r__rn) = CEIL(r__rn) THEN w__a ELSE (CEIL(r__rn) - r__rn) * w__a + "
                          "(r__rn - FLOOR(r__rn)) * w__b END")


def _oracle_nth(window, ordered, position):
    """``NTH_VALUE(TO_BINARY_DOUBLE(x), GREATEST(position, 1)) OVER (PARTITION BY .. ORDER BY x [DESC] NULLS LAST
    ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)``: the value at a 1-based position of the sorted
    values of the partition that are not NULL (they sort first)."""
    value = tsql_owner.mark(_func("TO_BINARY_DOUBLE", ordered.this.copy()))
    nth = _func("NTH_VALUE", value, _func("GREATEST", position, exp.Literal.number(1)))
    order = exp.Order(expressions=[exp.Ordered(this=ordered.this.copy(), desc=bool(ordered.args.get("desc")),
                                               nulls_first=False)])
    spec = exp.WindowSpec(kind="ROWS", start="UNBOUNDED", start_side="PRECEDING", end="UNBOUNDED",
                          end_side="FOLLOWING")
    return _mark_shim(exp.Window(this=nth, partition_by=[p.copy() for p in window.args.get("partition_by") or ()],
                                 order=order, spec=spec))


PERCENTILE_RANGE = "Input parameter of percentile function is outside of range [0, 1]."
PERCENTILE_CONSTANT = "Input parameter of %s function must be a constant."
PERCENTILE_UNFOLDED = ("a %s fraction that the translator cannot evaluate as a constant number (write a number "
                       "literal, a variable of a constant, or + - * / of these)")


def _source_ident(source):
    """A copy of the identifier that names ``source`` (its alias, else its table name) with its quote state."""
    alias = source.args.get("alias")
    ident = alias.this if isinstance(alias, exp.TableAlias) else None
    if not isinstance(ident, exp.Identifier) and isinstance(source, exp.Table):
        ident = source.this
    return ident.copy() if isinstance(ident, exp.Identifier) else _ident(source.alias_or_name)


def _percentile_fraction(window, select, rc):
    """The fraction of PERCENTILE_CONT / PERCENTILE_DISC: a fraction below 0, above 1 or NULL raises Msg 8727 (a literal 2,
-0.1,
    NULL, the expression 1.0 + 1 and a variable of 2; 0 and 1 are valid), a fraction that reads a column raises Msg
    8726 (it must be a constant). The rewrite of Q13 computes the rank from the fraction and gave NULL or a value.
    The fraction is the value of ``percentile_fractions``, folded with the SQL Server types before P9: outside the
    range, NULL or a column it is refused with the SQL Server message, and a
    fraction that the typed fold does not evaluate (SQRT(0.25), RAND(), a variable of a query value) is refused too ."""
    from . import tsql_expr
    from . import tsql_facts
    function = window.this.this
    fraction = function.this
    name = function.sql_name()
    if fraction is None or _reads_row(fraction):
        rc.refuse("R25", node=select, message=PERCENTILE_CONSTANT % name)
        return
    if isinstance(fraction, exp.Null) or tsql_expr.null_constant(fraction):
        rc.refuse("R25", node=select, message=PERCENTILE_RANGE)
        return
    value = function.meta_get(FRACTION_KEY)
    if value == FRACTION_NULL or isinstance(value, Fraction) and not 0 <= value <= 1:
        rc.refuse("R25", node=select, message=PERCENTILE_RANGE)
    elif isinstance(value, tsql_facts.Raise):
        rc.refuse("R25", node=select, detail=PERCENTILE_RAISES % (name, "Msg %s" % value.msg if value.msg else
                                                                   "an error"))
    elif not isinstance(value, Fraction):
        rc.refuse("R25", node=select, detail=PERCENTILE_UNFOLDED % name)


def _reads_row(fraction):
    """True when ``fraction`` reads a column of the row (not one inside a subquery of it, such as the value of a
    variable that a query assigns)."""
    for column in fraction.find_all(exp.Column):
        node = column.parent
        while node is not None and node is not fraction and not isinstance(node, (exp.Subquery, exp.Query)):
            node = node.parent
        if node is None or node is fraction:
            return True
    return False


VALUE_QUERY_HOLDERS = (exp.Exists, exp.Any, exp.All, exp.From, exp.Join, exp.Lateral, exp.SetOperation,
                       exp.Subquery, exp.CTE)
SET_VALUE_DETAIL = ("a scalar subquery whose body is a set operation (UNION, UNION ALL, EXCEPT, INTERSECT), used as "
                    "one value: SQL Server types that value by the data type precedence of every branch, and the "
                    "translator reads the type of one branch only, so the target value or its error can differ. "
                    "Write the value as one SELECT")


def value_query(node):
    """True when the Subquery ``node`` is a scalar subquery: a subquery used as one value (an item, an operand, an
    argument, a DECLARE or SET value, a VALUES item, an IN list item). Not the query of IN, EXISTS, ANY, SOME and
    ALL, a derived table, an APPLY, a CTE, a branch of a set operation, the rows of INSERT or a statement."""
    parent = node.parent
    if parent is None or node.alias or isinstance(parent, VALUE_QUERY_HOLDERS):
        return False
    if isinstance(parent, exp.In) and node.arg_key == "query":
        return False
    return not (isinstance(parent, exp.Insert) and node.arg_key == "expression")


def value_queries(root, rc):
    """P3, on each statement that the parser read (before P4 reduces the batch and V01 reads the variable values):
    the one owner of a scalar subquery. A set operation (UNION, UNION ALL, EXCEPT, INTERSECT, nested
    or in parentheses) as the body is R25 (``SET_VALUE_DETAIL``): SQL Server types the value by the precedence of
    every branch, and the type rules of the translator read one branch (P7 the first; measured on SQL Server 2022:
    ``(SELECT NULL WHERE 1 = 0 UNION ALL SELECT 7) / 2`` is 3, both targets gave 3.5; ``DECLARE @t tinyint = (SELECT
    YEAR(order_date) .. UNION ALL ..)`` is Msg 220, both targets gave 2024; ``DECLARE @v int = (SELECT NULL ..
    UNION ALL ..)`` is NULL, PostgreSQL raised "function trunc(text) does not exist"). The query of IN, EXISTS, ANY,
    SOME and ALL, a derived table and a CTE keep their rules.

    Decision B: extra parentheses, ``((SELECT v))``, are ``(SELECT v)`` on SQL Server (measured: each form of the
    case set h1 gives the value of its one-SELECT body), so the outer Subquery goes here and every rule reads the
    one-SELECT body (``_pg_integer_form`` read ``((SELECT @b))`` as no integer form: PostgreSQL raised "operator does
    not exist: integer = boolean"; ``_v01_value_family`` gave "unknown": ORA-00932 for DATEADD of a date variable)."""
    for node in list(root.find_all(exp.Subquery)):
        if not value_query(node):
            continue
        while isinstance(node.this, exp.Subquery) and not node.this.alias \
                and not any(value is not None and value != [] for key, value in node.args.items() if key != "this"):
            inner = node.this
            node.replace(inner)
            node = inner
        body = node.this
        while isinstance(body, exp.Subquery) and not body.alias:
            body = body.this
        if isinstance(body, exp.SetOperation):
            rc.refuse("R25", node=node, detail=SET_VALUE_DETAIL)


ORDER_TWICE_DETAIL = ("SQL Server raises an error here (Msg 169: a column has been specified more than once in the "
                      "order by list; columns in the order by list must be unique)")
ORDER_STAR_DETAIL = ("an ORDER BY position over a * whose columns the translator cannot list, with an ORDER BY name or "
                     "expression: SQL Server raises Msg 169 when the two name one column")
ORDER_UNKNOWN = "unknown"
ORDER_SOURCE = "tsql_order_source"


def order_sources(statement):
    """Before V01: each ORDER BY of a
    query with two or more keys keeps a copy of its source keys and of the source items of its first SELECT in
    ``meta[ORDER_SOURCE]``. ``order_duplicates`` compares these: V01 writes the value of a variable in its place
    (``order_id + @a, order_id + @b`` with equal values gave two equal keys; SQL Server 2022 returns rows) and the
    item of an assignment SELECT in the place of a position (``ORDER BY 1, 2`` of ``@x = order_id, @y = order_id``
    gave two equal keys; SQL Server returns rows)."""
    from . import tsql_binding
    for order in statement.find_all(exp.Order):
        query = order.parent
        if not isinstance(query, (exp.Select, exp.SetOperation)) or order.arg_key != "order" \
                or len(order.expressions) < 2:
            continue
        first = tsql_binding.first_select(query)
        if first is not None:
            order.meta[ORDER_SOURCE] = ([ordered.this.copy() for ordered in order.expressions],
                                        [item.copy() for item in first.expressions])


def order_duplicates(root, rc):
    """After P7 (the binding resolver reads the catalogue tables): the ORDER BY of a query (a SELECT or a set
    operation, also of a derived table, a CTE and a subquery; not of a window and not WITHIN GROUP) that names one
    column twice is R25 with Msg 169: a name, a position, an alias, a qualified name and one expression
    twice (``ORDER BY 1, order_id``, ``order_id ASC, order_id DESC``, ``v, o.order_id``, ``NEWID(), NEWID()``,
    ``(order_id), order_id``). An item of the ORDER BY is the select item that it names (a position, an alias, a
    name, an expression equal to the item; the first such item) or its own expression (``_order_identity``): two
    aliases of one column (``ORDER BY v, w``), an expression and the column (``order_id + 0, order_id``), ``order_id
    + 1, 1 + order_id`` and two subqueries pass there and stay."""
    from . import tsql_binding
    for order in list(root.find_all(exp.Order)):
        query = order.parent
        if not isinstance(query, (exp.Select, exp.SetOperation)) or order.arg_key != "order" \
                or len(order.expressions) < 2:
            continue
        first = tsql_binding.first_select(query)
        if first is None:
            continue
        source = order.meta_get(ORDER_SOURCE)
        sources, source_items = source if source is not None and len(source[0]) == len(order.expressions) \
            else ([ordered.this for ordered in order.expressions], first.expressions)
        items = _order_items(first, source_items, rc)
        keys = [_order_identity(key, first, items, rc) for key in sources]
        if any(key is not None and key[0] == "position" for key in keys) \
                and any(key is not None and key[0] == "expr" for key in keys):
            rc.refuse("R25", node=order, detail=ORDER_STAR_DETAIL)
        seen = set()
        for ordered, key in zip(order.expressions, keys):
            if key is None:
                continue
            if key in seen:
                rc.refuse("R25", node=ordered, detail=ORDER_TWICE_DETAIL)
            seen.add(key)


def _order_items(select, source_items, rc):
    """[(output name, canonical text)] of the source items of ``select`` with each ``*`` listed by the binding
    resolver (a catalogue table in its column order, a derived table, a CTE or a VALUES table by its output names);
    the list stops with ``ORDER_UNKNOWN`` at a ``*`` that it cannot list. The item of an assignment (``@x =
    order_id``) is its source (SQL Server 2022: ``ORDER BY 1, order_id`` is Msg 169 there). The output name of an
    item is its alias (also the string form ``'v' = expr``, ``tsql_names.string_alias``, whose source is its
    expression) or the name of a column reference; an item that is not a column and has no alias (a literal, a
    variable, an expression, a function call) has none."""
    from . import tsql_binding
    from . import tsql_names
    out = []
    for item in source_items:
        if isinstance(item, exp.EQ) and isinstance(item.this, exp.Parameter):
            out.append(("", _order_canon(item.expression, select, rc)))
            continue
        named = tsql_names.string_alias(item)
        if named is not None:
            out.append((named[0].lower(), _order_canon(named[1], select, rc)))
            continue
        if not tsql_binding.is_star(item):
            name = item.alias if isinstance(item, exp.Alias) else item.name if isinstance(item, exp.Column) else ""
            out.append(((name or "").lower(), _order_canon(item.unalias(), select, rc)))
            continue
        qualifier = (item.table or "").lower() if isinstance(item, exp.Column) else ""
        for relation in tsql_binding.relations(select):
            name = tsql_binding.relation_name(relation)
            if qualifier and name != qualifier:
                continue
            kind, source, columns, _, info = tsql_binding.describe(relation, rc)
            names = list(info.columns) if kind == "catalogue" else tsql_binding.outputs(kind, source, columns)
            if names is None:
                out.append(ORDER_UNKNOWN)
                return out
            out.extend((column, "%s.%s" % (name, column)) for column in names)
    return out


def _order_canon(node, select, rc):
    """The text of the expression ``node`` with each column as relation.name (the binding resolver of ``select``),
    each variable as its lower-case name, and the grouping of the parse tree: the parentheses of the source go, and
    each operator that is an operand of an operator gets its own (measured on SQL Server 2022: ``(order_id + 1) *
    customer_id, order_id + 1 * customer_id`` and ``order_id + (customer_id + 1), order_id + customer_id + 1``
    return rows; ``order_id + (1 * customer_id), order_id + 1 * customer_id``, ``-(order_id), -order_id`` and
    ``order_id + @a, order_id + @A`` are Msg 169)."""
    copy = node.copy()
    while isinstance(copy, exp.Paren):
        copy = copy.this
    for paren in list(copy.find_all(exp.Paren)):
        paren.replace(paren.this)
    if isinstance(copy, exp.Column):
        return _order_column(copy, select, rc)
    for column in list(copy.find_all(exp.Column)):
        column.replace(exp.column(_order_column(column, select, rc)))
    for param in list(copy.find_all(exp.Parameter)):
        param.replace(exp.Var(this="@" + param.name.lower()))
    operators = (exp.Binary, exp.Neg, exp.Not, exp.BitwiseNot)
    operands = [n for n in copy.find_all(*operators) if n is not copy and isinstance(n.parent, operators)]
    for operand in reversed(operands):
        operand.replace(exp.Paren(this=operand.copy()))
    return copy.sql(dialect="tsql")


def _order_column(column, select, rc):
    from . import tsql_binding
    qualifier, name = (column.table or "").lower(), (column.name or "").lower()
    found = tsql_binding.lookup(select, qualifier, name, rc)
    if isinstance(found, tsql_binding.Binding) and found.scope is not None:
        qualifier = tsql_binding.relation_name(found.scope)
    return "%s.%s" % (qualifier, name)


def _order_identity(key, select, items, rc):
    """("item", index) for an ORDER BY item that names a select item, ("expr", text) for another expression, None
    for an item that SQL Server does not compare (a subquery, a position out of range, a V01 value), or ("position",
    index) for a position over a ``*`` that ``_order_items`` cannot list (two positions are two columns)."""
    while isinstance(key, exp.Paren):
        key = key.this
    if key.find(exp.Subquery) is not None:
        return None
    if isinstance(key, exp.Literal) and not key.is_string:
        if key.meta_get("tsql_v01_value") or key.meta_get("tsql_type") or not key.name.isdigit():
            return None
        index = int(key.name) - 1
        known = items[:items.index(ORDER_UNKNOWN)] if ORDER_UNKNOWN in items else items
        if 0 <= index < len(known):
            return ("item", index)
        return ("position", index) if ORDER_UNKNOWN in items else None
    known = [item for item in items if item != ORDER_UNKNOWN]
    if isinstance(key, exp.Column) and not key.table:
        name = (key.name or "").lower()
        for index, (output, _) in enumerate(known):
            if output == name:
                return ("item", index)
    canon = _order_canon(key, select, rc)
    for index, (_, text) in enumerate(known):
        if text == canon:
            return ("item", index)
    return ("expr", canon)


FRACTION_KEY = "tsql_fraction"
FRACTION_NULL = "null"
FRACTION_FAMILIES = {"tinyint": "int", "smallint": "int", "int": "int", "bigint": "bigint", "decimal": "decimal",
                     "numeric": "decimal", "float": "float", "real": "real", "money": "money",
                     "smallmoney": "smallmoney", "bit": "bit"}
PERCENTILE_RAISES = "a %s fraction that SQL Server cannot compute (%s)"


def percentile_fractions(root, rc):
    """The fraction of each PERCENTILE_CONT / PERCENTILE_DISC .. OVER of ``root``, folded with the SQL Server types
    while the tree is T-SQL (after V01 and P7, before P9 lowers the casts):
    ``meta[FRACTION_KEY]`` of the function is the exact value (``Fraction``), ``FRACTION_NULL``, a
    ``tsql_facts.Raise`` or None (no constant). ``_percentile_fraction`` reads it in Q13."""
    for window in root.find_all(exp.Window):
        if _percentile_window(window):
            function = window.this.this
            function.meta[FRACTION_KEY] = _typed_fraction(function.this) if function.this is not None else None


def _typed_fraction(node):
    """The value of the T-SQL constant number expression ``node`` as SQL Server computes it (measured on SQL Server
    2022, build stage 2: CAST(1.1 AS decimal(2,0)) is 1, 3 / 2 is 1, CONVERT(decimal(3,2), 0.555)
    is 0.56, 2 / 3.0 is 0.666666): a literal is the value of its type (``tsql_facts.source_value``: a float literal
    its binary64 value), a CAST or CONVERT to a number type converts it (``tsql_facts.convert``: the rounding and the
    range of the target), an int division truncates, a decimal division truncates at the scale of its type, a float
    operation rounds to binary64, + - * are exact in their decimal type. ``FRACTION_NULL`` for a TRY_ conversion that
    fails, a ``tsql_facts.Raise`` where SQL Server raises, None for any other expression."""
    from . import tsql_convert
    from . import tsql_expr
    from . import tsql_facts
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Neg):
        value = _typed_fraction(node.this)
        return -value if isinstance(value, Fraction) else value
    dtype = tsql_expr.sql_type(node)
    key = tsql_convert.type_key(dtype)
    family = FRACTION_FAMILIES.get(tsql_convert.type_family(key))
    if family is None:
        return None
    if isinstance(node, exp.Literal) and not node.is_string:
        _, precision, scale = tsql_facts.target_parts(key)
        value = tsql_facts.source_value(family, node.name, precision, scale)
        return value if isinstance(value, (Fraction, tsql_facts.Raise)) else None
    if isinstance(node, tsql_expr.CASTS):
        value, to, safe, style = tsql_expr.cast_parts(node)
        inner = _typed_fraction(value) if value is not None and style is None else None
        source = FRACTION_FAMILIES.get(tsql_convert.type_family(tsql_convert.type_key(tsql_expr.sql_type(value)))) \
            if value is not None else None
        if not isinstance(inner, Fraction) or source is None or to is None:
            return inner if not isinstance(inner, Fraction) else None
        out = tsql_facts.convert(tsql_convert.type_key(to), source, inner)
        if isinstance(out, tsql_facts.Raise):
            return FRACTION_NULL if safe else out
        return out if isinstance(out, Fraction) else None
    if not isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div)):
        return None
    left, right = _typed_fraction(node.this), _typed_fraction(node.expression)
    if not isinstance(left, Fraction):
        return left
    if not isinstance(right, Fraction):
        return right
    if family in ("float", "real"):
        left, right = tsql_facts.binary64(left), tsql_facts.binary64(right)
    if isinstance(node, exp.Div):
        if right == 0:
            return tsql_facts.Raise(8134)
        exact = left / right
        if family in ("int", "bigint"):
            exact = Fraction(math.trunc(exact))
        elif family == "decimal":
            step = Fraction(1, 10 ** (tsql_facts.target_parts(key)[2] or 0))
            exact = math.trunc(exact / step) * step
        elif family not in ("float", "real"):
            return None
    elif isinstance(node, exp.Mul):
        if family in ("money", "smallmoney"):
            return None
        exact = left * right
    else:
        exact = left + right if isinstance(node, exp.Add) else left - right
    out = tsql_facts.convert(key, family, exact)
    return out if isinstance(out, (Fraction, tsql_facts.Raise)) else None


def _star_item(item):
    return isinstance(item, exp.Star) or isinstance(item, exp.Column) and isinstance(item.this, exp.Star)


def _percentile_source_columns(select, source, rc):
    """The columns of the source of a select that Q13 rewrites, as references of its derived table. The rename pass writes
    each one like its definition, and the outer references copy that spelling. None when they are unknown."""
    columns = _star_columns(exp.Star(), select, rc)
    if columns is None:
        return None
    return [_source_ref(name, dtype, _source_ident(source), rc) for _, name, dtype, _ in columns]


def _percentile_stars(select, rc):
    """Expand ``*`` and ``t.*`` of a select that Q13 rewrites into the columns of its source;
    a star whose columns the catalogue or the derived table does not give is refused. False when refused."""
    items = []
    for item in select.expressions:
        if not (isinstance(item, exp.Star) or isinstance(item, exp.Column) and isinstance(item.this, exp.Star)):
            items.append(item)
            continue
        columns = _star_columns(item, select, rc)
        if columns is None:
            rc.refuse("R25", node=select, detail="* next to PERCENTILE_CONT/PERCENTILE_DISC .. OVER over a source "
                                                 "whose columns are unknown: name the columns")
            return False
        source = select.args["from_"].this
        for _, name, dtype, _ in columns:
            items.append(_source_ref(name, dtype, _source_ident(source), rc))
    select.set("expressions", items)
    return True


def _source_ref(name, dtype, table, rc):
    """A reference of a column that ``*`` stands for (Q13), which the rename pass writes like the user's names: a node number
of its own (as a node of the user's statement: the rename pass
    copies the spelling of the definition that it reads, a VALUES column list as written, a derived alias, the
    column of a catalogue table) and the T-SQL type of the column."""
    column = exp.Column(this=exp.to_identifier(name), table=table)
    number = rc.data.get("nid", 1)
    for node in column.walk():
        node.meta["nid"] = number
        number += 1
    rc.data["nid"] = number
    if dtype is not None:
        set_type(column, dtype.copy())
    return column


def q13_percentile_over(root, rc):
    """Q13: PERCENTILE_CONT / PERCENTILE_DISC .. WITHIN GROUP .. OVER (PARTITION BY ..). PostgreSQL has no OVER for
    ordered-set aggregates: the FROM / WHERE become a derived table that adds ``array_agg(x) OVER (PARTITION BY ..)
    AS arr__``, and the item reads that array. PERCENTILE_CONT computes the SQL Server formula in binary64 on both
    targets: RN = 1 + P * (N - 1), FRN = FLOOR(RN), CRN =
    CEILING(RN), the value at FRN when FRN = CRN, else (CRN - RN) * a + (RN - FRN) * b of the values a at FRN and b
    at CRN of the sorted values that are not NULL (PostgreSQL percentile_cont interpolates a + f * (b - a): 34 of
    the 72 cells differed in the last bits, and (-1.7E308, 1.7E308) gave Infinity; Oracle 11). PostgreSQL: a subquery
    over the array; Oracle: the derived table adds ``COUNT(x) OVER (PARTITION BY ..) AS n__`` and the item takes a
    and b with NTH_VALUE (``_oracle_nth``). PERCENTILE_DISC stays PostgreSQL percentile_disc and the Oracle function."""
    for select in list(root.find_all(exp.Select)):
        windows = [w for w in select.find_all(exp.Window) if _percentile_window(w)
                   and w.find_ancestor(exp.Select) is select
                   and (rc.postgres or isinstance(w.this.this, exp.PercentileCont))]
        if not windows:
            continue
        from_ = select.args.get("from_")
        if from_ is None or select.args.get("joins") or select.args.get("group") or select.args.get("having") \
                or any(e.find(exp.AggFunc) is not None and not _percentile_window(e.find_ancestor(exp.Window))
                       for e in select.expressions if e.find(exp.AggFunc) is not None
                       and all(not _percentile_window(w) for w in [e.find(exp.Window)] if w is not None)):
            rc.refuse("R25", node=select, detail="PERCENTILE_CONT/PERCENTILE_DISC .. OVER with a join, GROUP BY or "
                                                 "an aggregate")
            return None
        source = from_.this
        qualifier = source.alias_or_name if isinstance(source, (exp.Table, exp.Subquery, exp.Values)) else None
        if rc.oracle and not qualifier:
            rc.refuse("R25", node=select, detail="PERCENTILE_CONT .. OVER on Oracle over a source without a name")
            return None
        for window in windows:
            _percentile_fraction(window, select, rc)
        starred = any(_star_item(item) for item in select.expressions)
        if not _percentile_stars(select, rc):
            return None
        star = exp.Star() if rc.postgres else exp.Column(this=exp.Star(), table=_source_ident(source))
        inner = exp.Select(expressions=(_percentile_source_columns(select, source, rc) if starred else None) or [star])
        inner.set("from_", from_.copy())
        if select.args.get("where") is not None:
            inner.set("where", select.args["where"].copy())
        for index, window in enumerate(windows):
            ordered = window.this.expression.expressions[0]
            cont = isinstance(window.this.this, exp.PercentileCont)
            partition = [p.copy() for p in window.args.get("partition_by") or ()]
            if rc.postgres:
                name = "arr__" if index == 0 else "arr__%d" % (index + 1)
                agg = exp.Window(this=exp.ArrayAgg(this=ordered.this.copy()), partition_by=partition)
                inner.append("expressions", exp.Alias(this=agg, alias=_ident(name)))
                desc = " DESC" if ordered.args.get("desc") else ""
                if cont:
                    sql = PG_PERCENTILE_CONT % (desc, name)
                else:
                    sql = "(SELECT percentile_disc(p__frac) WITHIN GROUP (ORDER BY u.v%s) FROM unnest(t__.%s) AS u(v))" \
                          % (desc, name)
                new = _template(sql, rc, p__frac=window.this.this.this)
            else:
                name = "n__" if index == 0 else "n__%d" % (index + 1)
                count = exp.Window(this=exp.Count(this=ordered.this.copy()), partition_by=partition)
                inner.append("expressions", exp.Alias(this=_mark_shim(count), alias=_ident(name)))
                with tsql_owner.owner_scope("q13_percentile_over"):
                    rn = _template("(p__frac * (t__.%s - 1) + 1)" % name, rc,
                                   p__frac=tsql_owner.mark(_func("TO_BINARY_DOUBLE", window.this.this.this.copy())))
                    new = _template(ORACLE_PERCENTILE_CONT, rc, r__rn=rn,
                                    w__a=_oracle_nth(window, ordered, _func("FLOOR", rn.copy())),
                                    w__b=_oracle_nth(window, ordered, _func("CEIL", rn.copy())))
            set_type(new, "float")
            window.replace(new)
        for column in select.find_all(exp.Column):
            if column.find_ancestor(exp.Select) is select and column.table and qualifier \
                    and column.table.lower() == qualifier.lower():
                column.set("table", _ident("t__"))
        select.set("from_", exp.From(this=exp.Subquery(this=inner, alias=exp.TableAlias(this=_ident("t__")))))
        select.set("where", None)
        rc.applied("Q13")
    return None


def _mirror_bound(value, side):
    if value == "CURRENT ROW":
        return value, None
    return value, {"PRECEDING": "FOLLOWING", "FOLLOWING": "PRECEDING"}.get(side, side)


def _reverse_window(window):
    """The window with its ORDER BY reversed and its frame mirrored (QUERY-16)."""
    new = window.copy()
    order = new.args.get("order")
    if order is not None:
        for ordered in order.expressions:
            ordered.set("desc", not ordered.args.get("desc"))
            if ordered.args.get("nulls_first") is not None:
                ordered.set("nulls_first", not ordered.args.get("nulls_first"))
    spec = new.args.get("spec")
    if spec is not None:
        start, start_side = spec.args.get("start"), spec.args.get("start_side")
        end, end_side = spec.args.get("end"), spec.args.get("end_side")
        if end is None:  # ROWS UNBOUNDED PRECEDING = ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
            end, end_side = "CURRENT ROW", None
        new_start, new_start_side = _mirror_bound(end, end_side)
        new_end, new_end_side = _mirror_bound(start, start_side)
        spec.set("start", new_start)
        spec.set("start_side", new_start_side)
        spec.set("end", new_end)
        spec.set("end_side", new_end_side)
    elif order is not None:
        new.set("spec", exp.WindowSpec(kind="RANGE", start="CURRENT ROW", end="UNBOUNDED", end_side="FOLLOWING"))
    return new


def _array_pick(window, value, index):
    """``(array_remove(array_agg(value) OVER (window), NULL))[index]``."""
    agg = window.copy()
    agg.set("this", exp.ArrayAgg(this=value.copy()))
    remove = _func("array_remove", agg, exp.Null())
    return exp.Bracket(this=exp.Paren(this=remove), expressions=[index.copy()], offset=1)


def q14_ignore_nulls(root, rc):
    """Q14: FIRST_VALUE / LAST_VALUE / LAG / LEAD .. IGNORE NULLS on PostgreSQL (SQLGlot drops IGNORE NULLS):
    ``(array_remove(array_agg(x) OVER (w), NULL))[1]``; LAST_VALUE and LAG reverse the window (ORDER BY reversed,
    frame mirrored); LAG / LEAD take the frame 1 FOLLOWING .. UNBOUNDED FOLLOWING and ``[k]``; a default becomes
    ``COALESCE(.., default)``. RESPECT NULLS (the default) is dropped."""
    for node in list(root.find_all(exp.RespectNulls)):
        root = _swap(node, node.this.copy(), root)
        rc.applied("Q14")
    for window in list(root.find_all(exp.Window)):
        ignore = window.this
        if not isinstance(ignore, exp.IgnoreNulls):
            continue
        func = ignore.this
        base = window.copy()
        base.set("this", None)
        one = exp.Literal.number(1)
        default = None
        if isinstance(func, exp.FirstValue):
            new = _array_pick(base, func.this, one)
        elif isinstance(func, exp.LastValue):
            new = _array_pick(_reverse_window(base), func.this, one)
        elif isinstance(func, (exp.Lag, exp.Lead)):
            offset = func.args.get("offset") or one
            default = func.args.get("default")
            frame = base.copy() if isinstance(func, exp.Lead) else _reverse_window(base)
            if frame.args.get("order") is None:
                rc.refuse("R25", node=window, detail="LAG/LEAD .. IGNORE NULLS without ORDER BY")
                return None
            frame.set("spec", exp.WindowSpec(kind="ROWS", start=exp.Literal.number(1), start_side="FOLLOWING",
                                             end="UNBOUNDED", end_side="FOLLOWING"))
            new = _array_pick(frame, func.this, offset)
        else:
            rc.refuse("R25", node=window, detail="%s .. IGNORE NULLS on PostgreSQL" % func.key.upper())
            return None
        if default is not None:
            new = exp.Coalesce(this=new, expressions=[default.copy()])
        set_type(new, _type_copy(func.this, "float"))
        root = _swap(window, new, root)
        rc.applied("Q14")
    return None


# -- Q18 PIVOT, Q19 UNPIVOT ---------------------------------------------------------------------------------------

def _source_columns(source, rc):
    """[(name, type or None)] of a pivot source (a derived table's select list, or the catalogue columns of a
    table), or None when they are unknown (SELECT *, no schema)."""
    if isinstance(source, exp.Subquery):
        select = _leftmost_select(source.this)
        if select is None or any(_star(i) for i in select.expressions):
            return None
        out = []
        for item in select.expressions:
            name = _output_name(item)
            if name is None:
                return None
            out.append((name, tsql_type(item.unalias()), item.unalias()))
        return out
    if isinstance(source, exp.Table):
        info = rc.table(source)
        if info is None:
            return None
        return [(c.name, exp.DataType.build(c.tsql, dialect="tsql") if c.tsql else None, None)
                for c in info.columns.values()]
    return None


def _pivot_value(column_node, rc, dtype, origin):
    """The literal of one PIVOT IN value: a number when the FOR column is numeric (or untyped and the value looks
    like a number), a boolean for a PostgreSQL boolean column, else a string."""
    name = column_node.name
    numeric_text = re.fullmatch(r"-?\d+(\.\d+)?", name) is not None
    info = rc.column(origin) if isinstance(origin, exp.Column) else None
    if rc.postgres and ((info is not None and (info.target_type or "").lower() in ("boolean", "bool"))
                        or (dtype is not None and dtype.this in BIT_TYPES)) and name in ("0", "1"):
        return exp.Boolean(this=name == "1")
    if dtype is not None:
        if dtype.this in NUMERIC_TYPES or dtype.this in BIT_TYPES:
            return exp.Literal.number(name) if numeric_text else exp.Literal.string(name)
        return exp.Literal.string(name)
    return exp.Literal.number(name) if numeric_text else exp.Literal.string(name)


def _for_column(pivot):
    fields = pivot.args.get("fields") or []
    if len(fields) != 1 or not isinstance(fields[0], exp.In):
        return None, []
    return fields[0].this, list(fields[0].expressions)


def _pivot_holder(pivot):
    """(source node that carries the pivot, the pivot alias identifier)."""
    holder = pivot.parent
    alias = pivot.args.get("alias")
    return holder, (alias.this if alias is not None and alias.this is not None else None)


def _table_as_derived(table, rc):
    """A table source with known catalogue columns as ``(SELECT c1, c2, .. FROM table [alias]) alias`` carrying
    the table's pivots, so that one column can be rewritten (Q18 on Oracle); None when the columns are unknown."""
    info = rc.table(table)
    if info is None or not info.columns:
        return None
    inner_table = table.copy()
    inner_table.set("pivots", None)
    items = []
    for col in info.columns.values():
        ref = _ref(col.name, dtype=exp.DataType.build(col.tsql, dialect="tsql") if col.tsql else None)
        ref.meta["tsql_col"] = info.key + (col.name.lower(),)
        items.append(ref)
    select = exp.Select(expressions=items)
    select.set("from_", exp.From(this=inner_table))
    alias = table.args.get("alias")
    name = alias.this.copy() if alias is not None and alias.this is not None else _ident(table.name)
    new = exp.Subquery(this=select, alias=exp.TableAlias(this=name))
    new.set("pivots", [p.copy() for p in table.args.get("pivots") or ()])
    return new


def _fold_pivot_source(pivot, source, for_name, rc):
    """Oracle PIVOT under T02: the FOR column of the source becomes UPPER(RTRIM(..)) AS <name> (QUERY-26); a table
    source becomes a derived table first. Returns the pivot that now holds the folded source, or None when the
    source columns are unknown (SELECT *, no catalogue)."""
    if isinstance(source, exp.Table):
        derived = _table_as_derived(source, rc)
        if derived is None:
            return None
        source.replace(derived)
        source = derived
        pivot = derived.args["pivots"][0]
    if not isinstance(source, exp.Subquery):
        return None
    select = _leftmost_select(source.this)
    if select is None or any(_star(i) for i in select.expressions):
        return None
    for index, item in enumerate(select.expressions):
        if (_output_name(item) or "").lower() == for_name.lower() and _kind(item.unalias()) == "text":
            select.expressions[index].replace(_named(_fold(item.unalias(), "ci", rc), item, rc))
            return pivot
    return None


def _pivot_needs_fold(dtype, values, rc):
    """True when T02 applies to the FOR column: it is text, or its type is unknown and a value holds a letter."""
    if not _rules_on(rc):
        return False
    if dtype is not None:
        return dtype.this in TEXT_TYPES
    return any(re.search(r"[^\W\d_]", v.name or "") for v in values)


def _pivot_groups_text(pivot, columns, for_col, rc):
    """True when the PIVOT groups its rows by a text column of the source (a column that is neither the FOR column
    nor an aggregate argument) under T02: Oracle's native PIVOT groups it in binary, SQL Server without case and
    trailing blanks. Q18 then writes the GROUP BY form on Oracle too, and T05 merges its text keys."""
    if columns is None or not _rules_on(rc):
        return False
    used = {c.name.lower() for c in pivot.expressions[0].find_all(exp.Column)} | {for_col.name.lower()}
    return any(name.lower() not in used and dtype is not None and dtype.this in TEXT_TYPES
               for name, dtype, _ in columns)


PIVOT_DISTINCT_DETAIL = ("an aggregate of PIVOT with DISTINCT: SQL Server raises Msg 156 (incorrect syntax near "
                         "the keyword 'DISTINCT')")


def q18_pivot(root, rc):
    """Q18 PIVOT. Oracle: ``IN (2023 AS "2023", 'PAID' AS PAID)`` (a number literal when the FOR column is numeric,
    else a string). Under T02 a text FOR column is folded in the source (a table source becomes a derived table with
    the catalogue columns) and the values with it; a source without known columns is then refused (R28). The alias of a
    value is spelled as the rename pass spells a reference to that column (quoted when it is not a plain name), so
    an outer ``SELECT [Paid]`` finds it. PostgreSQL (no PIVOT), and Oracle when the rows are grouped by a text column
    under T02 (``_pivot_groups_text``): the source becomes ``(SELECT <other source columns>, AGG(CASE WHEN col =
    value THEN v END) AS "value", .. FROM (source) s GROUP BY <other source columns>) p`` (T02 and T05 then fold
    the test and the text keys); without known source columns R28. Each cell of that form gets the X rule of P2 for
    its aggregate (X03 / X04: AVG and SUM of an integer, AVG of a decimal or money; X25: STDEV, STDEVP, VAR, VARP),
    and Oracle takes the form too when a cell needs one (``_pivot_cells_change``: a PIVOT clause takes only a bare
    aggregate) or the aggregate is a float aggregate (``_pivot_float_cells``: the float exit of X05 on each cell)."""
    for pivot in list(root.find_all(exp.Pivot)):
        if pivot.args.get("unpivot"):
            continue
        for_col, values = _for_column(pivot)
        if for_col is None or len(pivot.expressions) != 1:
            rc.refuse("R28", node=pivot)
            return None
        aggregate = pivot.expressions[0].unalias()
        if any(isinstance(arg, exp.Distinct) for arg in [aggregate.args.get("this")] + list(aggregate.expressions)):
            rc.refuse("R25", node=pivot, detail=PIVOT_DISTINCT_DETAIL)
            return None
        source, _ = _pivot_holder(pivot)
        columns = _source_columns(source, rc)
        found = next((c for c in columns or () if c[0].lower() == for_col.name.lower()), None)
        dtype, origin = (found[1], found[2]) if found else (tsql_type(for_col), None)
        if rc.oracle and (_pivot_groups_text(pivot, columns, for_col, rc) or _pivot_cells_change(pivot, columns, rc)
                          or _pivot_float_cells(pivot, columns)):
            root = _pivot_postgres(pivot, source, columns, for_col, values, dtype, origin, rc, root)
            if root is None:
                return None
            continue
        if rc.oracle:
            fold = False
            if _pivot_needs_fold(dtype, values, rc):
                folded = _fold_pivot_source(pivot, source, for_col.name, rc)
                if folded is None:
                    rc.refuse("R28", node=pivot)  # SQL Server matches the values without case: fold the source
                    return None
                pivot, fold = folded, True
            items = []
            for value in values:
                literal = _pivot_value(value, rc, dtype, origin)
                if fold and literal.is_string:
                    literal = exp.Literal.string(_fold_text(literal.name, "ci"))
                alias = free_ident(value.name, rc.target, "column")
                alias.meta["tsql_raw"] = True
                items.append(exp.PivotAlias(this=literal, alias=alias))
            pivot.args["fields"][0].set("expressions", items)
            if fold:
                _record(rc)
            rc.applied("Q18")
            continue
        root = _pivot_postgres(pivot, source, columns, for_col, values, dtype, origin, rc, root)
        if root is None:
            return None
    return None


# The X rules of AVG and SUM (tsql_expr X03, X04) leave an aggregate inside PIVOT to Q18 (an Oracle
# PIVOT takes only a bare aggregate: ORA-56902), so Q18 applies them to each cell of the CASE form: AVG of an integer
# truncates and raises Msg 8115 when its int SUM overflows, AVG of a decimal or money keeps its scale (avg_scale),
# SUM of an int, smallint or tinyint raises Msg 8115 past the int range (int_sum_guard), AVG of a float is SUM / COUNT
# on PostgreSQL (x05_pg_float_avg). A PIVOT whose cells need a rule takes the CASE form on Oracle too.
PIVOT_CELL_RULES = ("X03", "X04", "X25")
PIVOT_CELL_FUNCTIONS = ("x05_pg_float_avg",)


def _cell_type(argument, columns):
    """The T-SQL type of the value of a pivot cell: the source column that the aggregate argument names (a derived
    table column has no type of its own on the reference), else the type of the argument."""
    if isinstance(argument, exp.Column) and not argument.table:
        found = next((c for c in columns or () if c[0].lower() == argument.name.lower() and c[1] is not None), None)
        if found is not None:
            return found[1].copy()
    return _type_copy(argument)


def _pivot_cell(cell, rc):
    """(rule id, new node) of the X rule of P2 that applies to the pivot cell aggregate ``cell`` (typed; the rules as
    tsql_expr registers them, for the node classes they want), or (None, ``cell``): no rule applies, the rule is off,
    or the build has no X rules."""
    from . import tsql_expr  # the X rules (step P9); imported here so that the two modules stay independent at import
    for rule in getattr(tsql_expr, "EXPR_RULES", ()):
        if rule.id not in PIVOT_CELL_RULES and rule.fn.__name__ not in PIVOT_CELL_FUNCTIONS \
                or not isinstance(cell, rule.nodes) or not rule.wants(rc):
            continue
        new = rule.fn(cell, rc)
        if new is not None:
            return rule.id, new
    return None, cell


def _pivot_cells_change(pivot, columns, rc):
    """True when an X rule of P2 changes the cells of ``pivot`` (then Oracle takes the CASE form too)."""
    if columns is None or len(pivot.expressions) != 1:
        return False
    agg = pivot.expressions[0].copy()
    target = _cell_target(agg)
    if target is None or _cell_argument(target) is None or isinstance(_cell_argument(target), exp.Star):
        return False
    argument = _cell_argument(target).copy()
    set_type(argument, _cell_type(_cell_argument(target), columns))
    _set_cell_argument(target, argument)
    return _pivot_cell(target, rc)[0] is not None


def _cell_target(agg):
    """The aggregate of the pivot aggregate ``agg``: an aggregate function, or STDEVP, VAR and VARP (SQLGlot reads
    them as a function call); None without one."""
    from . import tsql_expr
    if isinstance(agg, exp.Anonymous) and (agg.name or "").upper() in tsql_expr.FLOAT_AGGREGATE_NAMES:
        return agg
    return agg if isinstance(agg, exp.AggFunc) else agg.find(exp.AggFunc)


def _cell_argument(target):
    if isinstance(target, exp.Anonymous):
        return (target.expressions or [None])[0]
    return target.this


def _set_cell_argument(target, value):
    if isinstance(target, exp.Anonymous):
        target.set("expressions", [value] + list(target.expressions[1:]))
    else:
        target.set("this", value)


def _pivot_float_cells(pivot, columns):
    """True when the aggregate of ``pivot`` is a float aggregate (SUM, AVG, STDEV, STDEVP, VAR, VARP) of a float
    value: an Oracle PIVOT takes only a bare aggregate (ORA-56902), so the float exit of X05 guards the cells of the
    CASE form (SQL Server raises Msg 8115 where the BINARY_DOUBLE sum is Infinity)."""
    from . import tsql_expr
    if columns is None or len(pivot.expressions) != 1:
        return False
    agg = pivot.expressions[0]
    if not (isinstance(agg, tsql_expr.FLOAT_AGGREGATES) or isinstance(agg, exp.Anonymous)
            and (agg.name or "").upper() in tsql_expr.FLOAT_AGGREGATE_NAMES):
        return False
    argument = _cell_argument(agg)
    if argument is None or isinstance(argument, exp.Star):
        return False
    return tsql_expr.kind(_cell_type(argument, columns)) == "float"


def _pivot_postgres(pivot, source, columns, for_col, values, dtype, origin, rc, root):
    if columns is None:
        rc.refuse("R28", node=pivot)
        return None
    aggregate = pivot.expressions[0]
    used = {c.name.lower() for c in aggregate.find_all(exp.Column)} | {for_col.name.lower()}
    others = [name for name, _, _ in columns if name.lower() not in used]
    _, alias_ident = _pivot_holder(pivot)
    source_alias = source.args.get("alias")
    source_name = source_alias.this.copy() if source_alias is not None and source_alias.this is not None \
        else _ident("s__")
    inner_source = source.copy()
    inner_source.set("pivots", None)
    if isinstance(inner_source, exp.Table) and inner_source.args.get("alias") is None:
        inner_source.set("alias", exp.TableAlias(this=source_name.copy()))
    elif isinstance(inner_source, exp.Subquery) and inner_source.args.get("alias") is None:
        inner_source.set("alias", exp.TableAlias(this=source_name.copy()))
    items = [_ref(name) for name in others]
    for value in values:
        literal = _pivot_value(value, rc, dtype, origin)
        agg = aggregate.copy()
        target = _cell_target(agg)
        condition = exp.EQ(this=for_col.copy(), expression=literal)
        if dtype is not None:
            set_type(condition.this, dtype.copy())
        argument = _cell_argument(target)
        if argument is None or isinstance(argument, exp.Star):
            rc.refuse("R28", node=pivot)
            return None
        # AGG(CASE WHEN col = value THEN x END): the PIVOT aggregates ignore NULLs, and T04 can still rewrite a MIN /
        # MAX of text (a FILTER clause would sit between T04's array form and its own FILTER: a syntax error)
        picked = exp.Case(ifs=[exp.If(this=condition, true=argument.copy())])
        set_type(picked, _cell_type(argument, columns))
        _set_cell_argument(target, picked)
        rule, cell = _pivot_cell(target, rc)  # the X rule of P2 for this cell (AVG / SUM of int, AVG of decimal)
        if rule is not None:
            rc.applied(rule)
            if target is agg:
                agg = cell
            else:
                target.replace(cell)
        items.append(exp.Alias(this=agg, alias=_ident(value.name, quoted=True)))
    inner = exp.Select(expressions=items)
    inner.set("from_", exp.From(this=inner_source))
    if others:
        inner.set("group", exp.Group(expressions=[_ref(name) for name in others]))
    if rc.oracle and _pivot_float_cells(pivot, columns):
        from . import tsql_expr
        for item in inner.expressions[len(others):]:
            tsql_expr.float_aggregate_exit(item.this, rc)
    alias = alias_ident.copy() if alias_ident is not None else source_name.copy()
    new = exp.Subquery(this=inner, alias=exp.TableAlias(this=alias))
    root = _swap(source, new, root)
    rc.applied("Q18")
    return root


def _unpivot_labels(source, columns, rc):
    """The label of each IN column of an UNPIVOT: SQL Server shows the name of the source column as the source spells
    it (the catalogue name, the alias of a derived-table column, the column list of a CTE), not as the IN list spells
    it (``IN (ORDER_ID, [Customer_Id])`` over orders gives 'order_id' and 'customer_id'); a plain (all upper-case)
    Oracle catalogue name in lower case, as the catalogue views show it (QUERY-30). The IN spelling when the source
    columns are unknown."""
    base = _base_output(source, rc) or []
    out = []
    for column in columns:
        hit = next(((n, k) for n, _, k in base if n.lower() == column.name.lower()), None)
        if hit is None:
            out.append(column.name)
            continue
        name, key = hit
        if key is not None and rc.oracle and name == name.upper():
            name = name.lower()
        out.append(name)
    return out


def _unpivot_stars(pivot, rc):
    """Oracle's UNPIVOT shows the name column before the value column, SQL Server's ``*`` the value column first: a
    ``*`` / ``u.*`` of the select that reads the UNPIVOT is written out in SQL Server's order (``_star_columns``).
    Returns False after R28, when the columns are unknown."""
    holder = pivot.parent
    select = holder.parent.parent if isinstance(holder.parent, (exp.From, exp.Join)) else None
    if not isinstance(select, exp.Select) or not any(_star(i) for i in select.expressions):
        return True
    sources = _select_sources(select)
    items, changed = [], False
    for item in select.expressions:
        qualifier = item.table if _star(item) and isinstance(item, exp.Column) else None
        if not _star(item) or (qualifier and qualifier.lower() != (_source_name(holder) or "").lower()):
            items.append(item)
            continue
        columns = _star_columns(item, select, rc)
        if columns is None:
            rc.refuse("R28", node=pivot)
            return False
        for name_of_source, name, dtype, key in columns:
            ref = _ref(name, name_of_source if len(sources) > 1 or qualifier else None, dtype)
            if key:
                ref.meta["tsql_col"] = key
            items.append(ref)
        changed = True
    if changed:
        select.set("expressions", items)
    return True


def _n08_item(item, key):
    """True for a select item that N08 wrote for a ``*`` over the catalogue table ``key`` (a column, or the CAST AS
    TEXT of a json column)."""
    if isinstance(item, exp.Alias) and isinstance(item.this, exp.Cast):
        item = item.this.this
    return isinstance(item, exp.Column) and item.meta.get("nid") == -1 \
        and tuple(item.meta.get("tsql_col") or ())[:-1] == tuple(key)


def _unpivot_star_items(pivot, source, others, value_col, name_col, alias_ident, rc):
    """PostgreSQL, before Q19 builds the UNPIVOT of a table: N08 (P7) has written out the ``*`` of the select that
    reads it when a column of the table needs a rule of its own (an Odoo jsonb column), with the columns of the table,
    not of the UNPIVOT result (the IN columns, but no value and name column). That run of items becomes the columns
    of the result in SQL Server's order: the other columns, the value column, the name column. False after R28 when
    the run is not the whole table."""
    table = rc.table(source) if isinstance(source, exp.Table) else None
    holder = source.parent
    select = holder.parent if isinstance(holder, (exp.From, exp.Join)) else None
    if table is None or not table.columns or not isinstance(select, exp.Select):
        return True
    items = list(select.expressions)
    run = [index for index, item in enumerate(items) if _n08_item(item, table.key)]
    if not run:
        return True
    names = [c.name.lower() for c in table.columns.values()]
    if run != list(range(run[0], run[0] + len(names))) or [(items[i].alias_or_name or "").lower() for i in run] \
            != names:
        rc.refuse("R28", node=pivot)
        return False
    first = items[run[0]].this.this if isinstance(items[run[0]], exp.Alias) else items[run[0]]
    qualifier = alias_ident.name if alias_ident is not None and first.table else None
    info = {c.name.lower(): c for c in table.columns.values()}
    new = []
    for name in others:
        ref = _ref(name, qualifier)
        if getattr(info.get(name.lower()), "jsonb_kind", None) == "json":
            ref = exp.Alias(this=exp.Cast(this=ref, to=exp.DataType.build("TEXT")),
                            alias=catalogue_ident(name, "postgres", "alias"))
        new.append(ref)
    new += [_ref(value_col.name, qualifier), _ref(name_col.name, qualifier)]
    select.set("expressions", items[:run[0]] + new + items[run[-1] + 1:])
    return True


def q19_unpivot(root, rc):
    """Q19 UNPIVOT. The label of a row is the name of its source column as the source spells it
    (``_unpivot_labels``). Oracle: ``IN (price AS 'price', weight AS 'weight')``, and a ``*`` of the UNPIVOT result
    is written out with the value column before the name column, as SQL Server shows it (``_unpivot_stars``).
    PostgreSQL: ``(SELECT s.<other columns>, u__.val, u__.attr FROM (source) s CROSS JOIN LATERAL (VALUES ('price',
    s.price), ('weight', s.weight)) AS u__(attr, val) WHERE u__.val IS NOT NULL) u`` (T-SQL drops NULLs); the source
    is a table, a derived table or a CTE (``_base_output``). An Odoo translated or company-dependent column of a table
    source is read there with its O01 / O02 form (``tsql_odoo.read_form``: the IN values and the columns that the
    UNPIVOT passes through), and a ``*`` that N08 wrote out shows the columns of the result
    (``_unpivot_star_items``)."""
    for pivot in list(root.find_all(exp.Pivot)):
        if not pivot.args.get("unpivot"):
            continue
        fields = pivot.args.get("fields") or []
        if len(fields) != 1 or not isinstance(fields[0], exp.In) or len(pivot.expressions) != 1:
            rc.refuse("R28", node=pivot)
            return None
        name_col = fields[0].this
        value_col = pivot.expressions[0]
        columns = list(fields[0].expressions)
        source, alias_ident = _pivot_holder(pivot)
        labels = _unpivot_labels(source, columns, rc)
        if rc.oracle:
            if not _unpivot_stars(pivot, rc):
                return None
            fields[0].set("expressions", [exp.PivotAlias(this=c.copy(), alias=exp.Literal.string(label))
                                          for c, label in zip(columns, labels)])
            rc.applied("Q19")
            continue
        source_columns = _base_output(source, rc)
        if source_columns is None:
            rc.refuse("R28", node=pivot)
            return None
        unpivoted = {c.name.lower() for c in columns}
        others = [name for name, _, _ in source_columns if name.lower() not in unpivoted]
        if not _unpivot_star_items(pivot, source, others, value_col, name_col, alias_ident, rc):
            return None
        source_alias = source.args.get("alias")
        s_name = source_alias.this.name if source_alias is not None and source_alias.this is not None else "s__"
        inner_source = source.copy()
        inner_source.set("pivots", None)
        if inner_source.args.get("alias") is None:
            inner_source.set("alias", exp.TableAlias(this=_ident(s_name)))
        table = rc.table(source) if isinstance(source, exp.Table) else None
        odoo = {c.name.lower(): c for c in table.columns.values()} if table is not None and table.columns else {}

        def read(name):
            # an Odoo translated or company-dependent column of a table source: its O01 / O02 read (the UNPIVOT
            # result is not the table to O01 / O02, tsql_odoo._unpivoted)
            return tsql_odoo.read_form(_ref(name, s_name), odoo.get(name.lower()), rc)

        rows = [exp.Tuple(expressions=[exp.Literal.string(label), read(c.name)]) for c, label in zip(columns, labels)]
        _unpivot_bits(columns, rows, source_columns, rc)
        lateral_alias = exp.TableAlias(this=_ident("u__"), columns=[_ident(name_col.name), _ident(value_col.name)])
        lateral = exp.Lateral(this=exp.Subquery(this=exp.Values(expressions=rows)), alias=lateral_alias)
        passed = [(n, read(n)) for n in others]
        inner = exp.Select(expressions=[v if isinstance(v, exp.Column) else exp.Alias(this=v, alias=_ident(n))
                                        for n, v in passed]
                           + [_ref(value_col.name, "u__"), _ref(name_col.name, "u__")])
        inner.set("from_", exp.From(this=inner_source))
        inner.set("joins", [exp.Join(this=lateral, kind="CROSS")])
        inner.set("where", exp.Where(this=exp.Not(this=exp.Is(this=_ref(value_col.name, "u__"),
                                                                expression=exp.Null()))))
        alias = alias_ident.copy() if alias_ident is not None else _ident(s_name)
        root = _swap(source, exp.Subquery(this=inner, alias=exp.TableAlias(this=alias)), root)
        rc.applied("Q19")
    return None


def _unpivot_bits(columns, rows, source_columns, rc):
    """The bit form of the value column of the VALUES rows of a PostgreSQL UNPIVOT: SQL Server requires one type of the
unpivoted columns, but a bit column of the source is a
    boolean there and a bit variable value an integer ("VALUES types boolean and integer cannot be matched"); when
    both forms meet, the integer ones take ``CAST(v AS BOOLEAN)``, as in a set operation (``tsql_edges.pg_bit_form``).
    """
    from . import tsql_edges
    from . import tsql_expr
    types = {name.lower(): dtype for name, dtype, _ in source_columns}
    bits = [i for i, c in enumerate(columns) if tsql_expr.kind(types.get(c.name.lower())) == "bit"]
    booleans = [i for i in bits if tsql_expr.bit_value(columns[i]) and tsql_expr.bit_boolean(columns[i], rc)]
    if not booleans or len(booleans) == len(bits):
        return
    for i in bits:
        if i not in booleans:
            tsql_expr.wrap_in_place(rows[i].expressions[1], lambda v: tsql_expr.own(
                tsql_edges._pg_boolean_of(v), "Q19", "bit", strict=True))
    rc.applied("Q19")


# -- Q10 recursive CTE ---------------------------------------------------------------------------------------------

def _union_all_branches(query):
    if isinstance(query, exp.Union) and query.args.get("distinct") is False and not _has_modifiers(query):
        return _union_all_branches(query.this) + _union_all_branches(query.expression)
    return [query]


def _references(query, name):
    return any(t.name.lower() == name and not t.args.get("db") and not t.args.get("catalog")
               for t in query.find_all(exp.Table))


def _name_ident(item):
    if isinstance(item, exp.Alias):
        return item.args["alias"].copy()
    if isinstance(item, exp.Column):
        return item.this.copy()
    return None


def q10_recursive_cte(root, rc):
    """Q10: a CTE that references its own name. PostgreSQL: WITH RECURSIVE. Oracle: the column list from the anchor
    projections (ORA-32039); two or more anchor members are wrapped (``SELECT cols FROM (a1 UNION ALL a2) UNION ALL
    recursive``, ORA-32041). Both: the recursive member keeps the anchor types (``_recursive_types``). More than
    one recursive member is refused (R26)."""
    for with_ in list(root.find_all(exp.With)):
        recursive = False
        for cte in with_.expressions:
            name = cte.alias_or_name.lower()
            if rc.oracle and any(t.name.lower() == name and (t.args.get("db") or t.args.get("catalog"))
                                 for t in cte.this.find_all(exp.Table)):
                rc.refuse("R25", node=cte, detail="the CTE %s reads the table %s of its own name: Oracle reads that "
                          "name in the body as the CTE (a recursive WITH, ORA-32039); give the CTE another name"
                          % (name, name))
                return None
            if not _references(cte.this, name):
                continue
            recursive = True
            branches = _union_all_branches(cte.this)
            anchors = [b for b in branches if not _references(b, name)]
            members = [b for b in branches if _references(b, name)]
            if len(members) > 1 or not anchors:
                rc.refuse("R26", node=cte)
                return None
            anchor = _leftmost_select(anchors[0])
            if anchor is not None:
                _recursive_types(cte, anchor, members[0], rc)
            if rc.oracle:
                alias = cte.args.get("alias")
                if anchor is not None and alias is not None and not alias.columns:
                    idents = [_name_ident(item) for item in anchor.expressions]
                    if all(i is not None for i in idents):
                        alias.set("columns", idents)
                if len(anchors) > 1 and anchor is not None:
                    inner = anchors[0].copy()
                    for other in anchors[1:]:
                        inner = exp.Union(this=inner, expression=other.copy(), distinct=False)
                    names = [_output_name(item) for item in anchor.expressions]
                    wrapped = exp.Select(expressions=[_ref(n) for n in names])
                    wrapped.set("from_", exp.From(this=exp.Subquery(this=inner)))
                    cte.set("this", exp.Union(this=wrapped, expression=members[0].copy(), distinct=False))
        if recursive:
            if rc.postgres:
                with_.set("recursive", True)
            rc.applied("Q10")
    return None


RECURSIVE_DATE_TYPES = frozenset({T.DATE, T.DATETIME, T.SMALLDATETIME, T.DATETIME2})


def _anchor_target_type(a_type, rc):
    """The CAST type that keeps a recursive date column in the anchor type: the anchor's T-SQL type, written by the
    target generator exactly as a CAST of the anchor would be (PostgreSQL also checks the precision of a recursive
    column), except T-SQL datetime on Oracle, which is DATE there."""
    if rc.oracle and a_type.this == T.DATETIME:
        return exp.DataType.build("DATE")
    return a_type.copy()


def _anchor_columns(cte, anchor):
    """[(lower column name, T-SQL type or None)] of a recursive CTE, from its column list or the anchor projections."""
    alias = cte.args.get("alias")
    names = [c.name for c in alias.columns] if alias is not None and alias.columns else \
        [_output_name(item) for item in anchor.expressions]
    types = [tsql_type(item.unalias()) for item in anchor.expressions]
    return [((n or "").lower(), t) for n, t in zip(names, types)]


def _recursive_types(cte, anchor, member, rc):
    """Q10, "keep the anchor types": (1) the columns of the recursive member that read the CTE itself get the anchor
    types (annotate_types cannot type a self-reference), so that the T rules see a date or a number where the anchor
    has one and never fold it as text; (2) a member projection of a date type that is an expression (DATEADD ..)
    is cast to the anchor's target type: PostgreSQL date + interval is a timestamp, Oracle TIMESTAMP + n is a DATE,
    and a recursive CTE needs the anchor type (SQL Server already requires it: Msg 240)."""
    name = cte.alias_or_name.lower()
    columns = _anchor_columns(cte, anchor)
    by_name = {n: t for n, t in columns if n and t is not None}
    member_select = _leftmost_select(member)
    if member_select is None:
        return
    sources = [s for s in [(member_select.args.get("from_") or exp.From()).this]
               + [j.this for j in member_select.args.get("joins") or ()] if s is not None]
    self_names = {(s.alias_or_name or "").lower() for s in sources
                  if isinstance(s, exp.Table) and s.name.lower() == name and not s.args.get("db")}
    only_self = len(sources) == 1 and bool(self_names)
    for column in member_select.find_all(exp.Column):
        if column.find_ancestor(exp.Select) is not member_select or tsql_type(column) is not None:
            continue
        qualifier = (column.table or "").lower()
        if (qualifier in self_names or (not qualifier and only_self)) and column.name.lower() in by_name:
            set_type(column, by_name[column.name.lower()].copy())
    for (_, a_type), m_item in zip(columns, member_select.expressions):
        expr = m_item.unalias()
        if a_type is None or a_type.this not in RECURSIVE_DATE_TYPES \
                or isinstance(expr, (exp.Column, exp.Literal, exp.Cast, exp.Null)):
            continue
        cast = set_type(exp.Cast(this=expr.copy(), to=_anchor_target_type(a_type, rc)), a_type.copy())
        if isinstance(m_item, exp.Alias):
            m_item.set("this", cast)
        else:
            m_item.replace(cast)


# -- Q12 set-operation precedence, Q11 EXCEPT ---------------------------------------------------------------------

def _flatten_set_chain(node):
    """([(class, distinct, right operand)], left-most operand) of a left-associative set-operation chain, with no
    recursion (a chain of 1,000 branches)."""
    ops = []
    while isinstance(node, exp.SetOperation) and not _has_modifiers(node):
        ops.append((type(node), node.args.get("distinct"), node.expression))
        node = node.this
    ops.reverse()
    return ops, node


def _chain_kinds(node):
    """The set-operation classes of the chain that ``_intersect_first`` flattens: the class of ``node`` and of each
    link of its left spine without ORDER BY, TOP or OFFSET."""
    kinds = {type(node)}
    node = node.this
    while isinstance(node, exp.SetOperation) and not _has_modifiers(node):
        kinds.add(type(node))
        node = node.this
    return kinds


def _intersect_first(node):
    """The chain with INTERSECT evaluated first and a set-operation right operand in parentheses (T-SQL precedence);
    None when the chain needs no change (decided before the chain is copied: a chain of 1,000 branches without
    INTERSECT costs no copy)."""
    kinds = _chain_kinds(node)
    if exp.Intersect not in kinds or kinds == {exp.Intersect}:
        return None
    modifiers = {key: node.args.get(key) for key in ("order", "limit", "offset", "with_", "options")}
    base = node.copy()
    for key in modifiers:
        base.set(key, None)
    ops, first = _flatten_set_chain(base)
    terms, pending, current = [], [], first
    for op, distinct, right in ops:
        if op is exp.Intersect:
            current = exp.Intersect(this=current, expression=right, distinct=distinct)
        else:
            terms.append(current)
            pending.append((op, distinct))
            current = right
    terms.append(current)
    out = terms[0]
    for (op, distinct), right in zip(pending, terms[1:]):
        if isinstance(right, exp.SetOperation):
            right = exp.Subquery(this=right)
        out = op(this=out, expression=right, distinct=distinct)
    for key, value in modifiers.items():
        if value is not None:
            out.set(key, value.copy())
    return out


def _depth(node):
    depth = 0
    while node.parent is not None:
        node, depth = node.parent, depth + 1
    return depth


def q12_set_precedence(root, rc):
    """Q12: ``A UNION B INTERSECT C`` -> ``A UNION (B INTERSECT C)`` (SQLGlot parses set operators
    left-associative; T-SQL evaluates INTERSECT first). The deepest chain goes first: an outer chain is rebuilt from
    a copy, so a chain inside its operands (in parentheses) must already be in T-SQL order when it is copied."""
    chains = [n for n in root.find_all(exp.SetOperation)
              if not isinstance(n.parent, exp.SetOperation) or _has_modifiers(n)]
    for chain in sorted(chains, key=_depth, reverse=True):
        if not _in_tree(chain, root):
            continue
        new = _intersect_first(chain)
        if new is not None:
            root = _swap(chain, new, root)
            rc.applied("Q12")
    return root


def q11_except(root, rc):
    """Q11: EXCEPT -> MINUS on Oracle 19c (same distinct and NULL semantics); the generator hook writes it."""
    for node in root.find_all(exp.Except):
        node.meta["tsql_minus"] = True
        rc.applied("Q11")
    return None


def _oracle_set_operation(gen, node, base):
    text = base(node)
    if isinstance(node, exp.Except) and node.meta_get("tsql_minus"):
        return text.replace("EXCEPT", "MINUS", 1)
    return text


# -- Q02, Q03, Q04, Q05 TOP / OFFSET / FETCH -----------------------------------------------------------------------

def _limit_options(select):
    limit = select.args.get("limit")
    if not isinstance(limit, exp.Limit):
        return None, False, False
    options = limit.args.get("limit_options")
    return limit, bool(options and options.args.get("percent")), bool(options and options.args.get("with_ties"))


def _fetch(count, percent=False, ties=False):
    return exp.Fetch(direction="FIRST", count=count,
                     limit_options=exp.LimitOptions(percent=percent, rows=True, with_ties=ties))


def q02_top_percent(root, rc):
    """Q02: TOP n PERCENT [WITH TIES]. Oracle: ``FETCH FIRST n PERCENT ROWS ONLY / WITH TIES`` (rounds up, as
    T-SQL). PostgreSQL: ``FETCH FIRST (SELECT CAST(CEIL(COUNT(*) * n / 100.0) AS bigint) FROM (<the query without
    ORDER BY, TOP and INTO>) AS q_) ROWS ONLY / WITH TIES``."""
    for select in list(root.find_all(exp.Select)):
        limit, percent, ties = _limit_options(select)
        if not percent:
            continue
        count = limit.expression.copy()
        if rc.postgres:
            body = select.copy()
            for key in ("order", "limit", "offset", "with_", "into"):
                body.set(key, None)  # the count body never writes (SELECT .. INTO stays on the outer select)
            rows = exp.Div(this=exp.Mul(this=exp.Count(this=exp.Star()), expression=exp.Paren(this=count)),
                           expression=exp.Literal.number("100.0"))
            total = exp.Cast(this=exp.Ceil(this=rows), to=exp.DataType.build("BIGINT"))
            counter = exp.Select(expressions=[total])
            counter.set("from_", exp.From(this=exp.Subquery(this=body, alias=exp.TableAlias(this=_ident("q_")))))
            count = exp.Subquery(this=counter)
        select.set("limit", _fetch(count, percent=rc.oracle, ties=ties))
        rc.applied("Q02")
    return None


def q03_top_ties(root, rc):
    """Q03: TOP n WITH TIES -> FETCH FIRST n ROWS WITH TIES (Oracle and PostgreSQL; never LIMIT). Without ORDER BY
    tsql.py refuses it (R15)."""
    for select in list(root.find_all(exp.Select)):
        limit, percent, ties = _limit_options(select)
        if ties and not percent:
            select.set("limit", _fetch(limit.expression.copy(), ties=True))
            rc.applied("Q03")
    return None


def _top_count(value):
    """("null" | "negative" | "count" | None, value) of a TOP count: a NULL constant (also CAST(NULL AS t)), a
    negative number literal, another number literal, or a value that is not a literal (None)."""
    bare = value
    while isinstance(bare, (exp.Paren, exp.Cast)) and not isinstance(bare, exp.TryCast):
        bare = bare.this
    if isinstance(bare, exp.Null):
        return "null"
    sign, number = 1, bare
    if isinstance(number, exp.Neg):
        sign, number = -1, number.this
        while isinstance(number, exp.Paren):
            number = number.this
    if isinstance(number, exp.Literal) and not number.is_string:
        try:
            return "negative" if sign * float(number.name) <= -1 else "count"
        except ValueError:
            return None
    return None


def _top_guard(root, rc):
    """Q04: SQL Server raises Msg 1014 for TOP (NULL) and Msg 127 for a negative TOP; Oracle FETCH FIRST gives no
    rows for both, PostgreSQL LIMIT NULL gives every row. A NULL or negative literal is refused; a count that is not
    a literal (the value of a variable, a subquery) is written ``CASE WHEN c >= 0 THEN c ELSE <error> END``, whose
    error is LN of zero (the invalid-argument class of the engine checks), also for a NULL c."""
    for select in list(root.find_all(exp.Select)):
        limit, percent, _ = _limit_options(select)
        if limit is None or percent or limit.meta_get("tsql_top_guard"):
            continue
        count = limit.expression
        found = _top_count(count)
        if found in ("null", "negative"):
            rc.refuse("R25", node=select, detail="TOP (%s) raises an error on SQL Server (Msg %s)" % (
                "NULL" if found == "null" else count.sql(dialect="tsql"), "1014" if found == "null" else "127"))
        if found is not None:
            continue
        if isinstance(count, exp.Query):
            count = exp.Subquery(this=count.copy())
        error = exp.Ln(this=exp.Mul(this=exp.Literal.number(0), expression=exp.Coalesce(
            this=exp.Paren(this=count.copy()), expressions=[exp.Literal.number(0)])))
        if rc.postgres:
            error = exp.Cast(this=error, to=exp.DataType.build("BIGINT"))
        guard = exp.Case(ifs=[exp.If(this=exp.GTE(this=exp.Paren(this=count.copy()), expression=exp.Literal.number(0)),
                                     true=count.copy())], default=error)
        limit.set("expression", exp.Paren(this=guard))
        limit.meta["tsql_top_guard"] = True
        rc.applied("Q04")


def q04_top_expression(root, rc):
    """Q04: ``TOP (subquery)`` keeps its parentheses (SQLGlot keeps the bare query and writes ``LIMIT SELECT ..`` /
    ``FETCH FIRST SELECT .. ROWS ONLY``): Oracle ``FETCH FIRST (subquery) ROWS ONLY``, PostgreSQL ``LIMIT
    (subquery)``. PostgreSQL: a non-literal OFFSET / FETCH count is written in parentheses (``OFFSET ((expr))
    ROWS``, ``FETCH NEXT ((expr)) ROWS ONLY``). A TOP count that can be NULL or negative raises as on SQL Server
    (``_top_guard``)."""
    _top_guard(root, rc)
    for node in list(root.find_all(exp.Limit, exp.Offset, exp.Fetch)):
        key = "count" if isinstance(node, exp.Fetch) else "expression"
        value = node.args.get(key)
        if value is None or isinstance(value, (exp.Literal, exp.Paren, exp.Subquery)):
            continue
        if isinstance(value, exp.Query):
            node.set(key, exp.Subquery(this=value.copy()))
        elif isinstance(node, exp.Limit) or rc.oracle:
            continue
        else:
            node.set(key, exp.Paren(this=value.copy()))
        rc.applied("Q04")
    return None


BRANCH_ORDER_DETAIL = ("ORDER BY inside a branch of UNION, EXCEPT or INTERSECT that has no parentheses: SQL Server "
                       "raises Msg 156 (incorrect syntax near the set operator), where both targets ran it; put the "
                       "branch in parentheses with its TOP, or move the ORDER BY after the last branch")


def q05_branch_order(root, rc):
    """An ORDER BY of a branch
    of a set operation that is not the last one and has no parentheses (``SELECT TOP 3 id FROM a ORDER BY id UNION ALL
    SELECT ..``; SQLGlot keeps it on that branch, and the ORDER BY of the last branch is the set operation's) is Msg
    156 on SQL Server: R25 in reads and writes on both targets. A parenthesized branch (a subquery) and a select that
    a rule made are not read."""
    for setop in root.find_all(exp.SetOperation):
        for branch in (setop.this, setop.expression):
            if isinstance(branch, exp.Select) and branch.args.get("order") is not None \
                    and branch.meta_get("nid") is not None and not any(branch.meta_get(m) for m in MADE_MARKS):
                rc.refuse("R25", node=branch, detail=BRANCH_ORDER_DETAIL)
                return None
    node = nested_setop_limit(root)
    if node is not None:
        rc.refuse("R25", node=node, detail=NESTED_SETOP_LIMIT_DETAIL)
    return None


NESTED_SETOP_LIMIT_DETAIL = ("ORDER BY with a row limit (OFFSET or FETCH) after a set operation inside a subquery, a "
                             "derived table, a CTE, EXISTS, ALL, ANY or SOME: SQL Server applies them to the last "
                             "branch there, not to the rows of the set operation (measured: SELECT COUNT(*) FROM "
                             "(SELECT 10 AS n UNION ALL SELECT 9 ORDER BY 1 OFFSET 0 ROWS FETCH NEXT 1 ROWS ONLY) AS d "
                             "is 2), and raises Msg 156 for a set operation in parentheses before them; put the set "
                             "operation in a derived table and the ORDER BY with its row limit on the outer SELECT")
STATEMENT_SETOP_PARENTS = (exp.Insert,)


def nested_setop_limit(root):
    """The first set operation inside a subquery, a derived table, a CTE, EXISTS, ALL, ANY or SOME that has ORDER BY
    with a row limit (OFFSET, FETCH), or a nested parenthesized set operation with them, else None. The set operation
    of a statement and of INSERT .. SELECT keeps them for its rows
    (measured): every other parent refuses."""
    for node in root.find_all(exp.SetOperation, exp.Subquery):
        if node.args.get("order") is None or not (node.args.get("limit") or node.args.get("offset")):
            continue
        if node.meta_get("nid") is None or any(node.meta_get(m) for m in MADE_MARKS):
            continue
        if isinstance(node, exp.Subquery):
            inner = node.this
            while isinstance(inner, (exp.Subquery, exp.Paren)):
                inner = inner.this
            if isinstance(inner, exp.SetOperation) and _source_node(node.parent) \
                    and not isinstance(node.parent, exp.Insert):
                return node
            continue
        parent = node.parent
        while isinstance(parent, exp.Paren):
            parent = parent.parent
        if parent is not None and not isinstance(parent, STATEMENT_SETOP_PARENTS) and _source_node(parent):
            return node
    return None


def _source_node(node):
    """True for a node of the T-SQL text (it has a node id and no mark of a rule), not one that a rule made (the
    write conversion point puts the set operation of INSERT .. SELECT in a derived table of its own)."""
    return node is not None and node.meta_get("nid") is not None and not any(node.meta_get(m) for m in MADE_MARKS)


def q05_union_branch_top(root, rc):
    """Q05 (Oracle): a set-operation branch with TOP / FETCH becomes ``SELECT <projection names> FROM (branch)``
    (else a later ORDER BY fails with ORA-00904)."""
    for setop in list(root.find_all(exp.SetOperation)):
        for key in ("this", "expression"):
            branch = setop.args.get(key)
            inner = branch.this if isinstance(branch, exp.Subquery) and not branch.alias else branch
            if not isinstance(inner, exp.Select) or inner.args.get("limit") is None:
                continue
            body = inner.copy()
            names = []
            for index, item in enumerate(body.expressions):
                name = _output_name(item)
                if name is None or _star(item):
                    name = "c%d_" % (index + 1)
                    body.expressions[index].replace(exp.Alias(this=item.copy(), alias=_ident(name)))
                names.append(name)
            wrapper = exp.Select(expressions=[_ref(n) for n in names])
            wrapper.set("from_", exp.From(this=exp.Subquery(this=body)))
            setop.set(key, wrapper)
            rc.applied("Q05")
    return None


# -- Q09 derived-table column lists, Q08 VALUES, Q07 APPLY, Q01 FROM DUAL (Oracle) ---------------------------------

def _push_names(query, names):
    """Q09: put the column-list names on the projections of the left-most select; False with SELECT *, or when a bare
    ORDER BY name cannot keep its T-SQL meaning (``_rebind_order``: the caller then makes a CTE with a column list)."""
    select = _leftmost_select(query)
    if select is None or any(_star(i) for i in select.expressions):
        return False
    old = [(_output_name(item) or "").lower() for item in select.expressions]
    items = [item.unalias().copy() for item in select.expressions]
    new = [n.name.lower() for n in names]
    holder = query if isinstance(query, exp.SetOperation) else select
    order = holder.args.get("order")
    plan = _rebind_order(order, holder is select, select, old, items, new) if order is not None else []
    if plan is None:
        return False
    for index, item in enumerate(list(select.expressions)):
        if index < len(names):
            select.expressions[index].replace(exp.Alias(this=item.unalias().copy(), alias=names[index].copy()))
    for ordered, value in plan:
        ordered.set("this", value)
    return True


def _rebind_order(order, in_select, select, old, items, new):
    """T-SQL binds a bare ORDER BY name to a select-list output name first (an alias or a bare column), then to a
    column of the FROM sources. After Q09 the projections have the new names, and the targets bind a bare name to
    them: [(Ordered, new value)] that keeps the T-SQL meaning. A name of item i that the column list renames becomes
    item i (a select: its expression; a set operation: its new name), so ``(SELECT TOP 1 x.w2_, x.w1_ .. ORDER BY
    w1_) AS d(a, b)`` keeps x.w1_. A name
    that bound to a FROM column and is now a new name is qualified with the one FROM source; None when the select has
    several sources (the column list cannot go on the projections)."""
    plan = []
    for ordered in order.expressions:
        expr = ordered.this
        if not isinstance(expr, exp.Column) or expr.table or isinstance(expr.this, exp.Star):
            continue
        name = expr.name.lower()
        if name in old:
            index = old.index(name)
            if index < len(new) and new[index] == name:
                continue
            if index >= len(new):
                if name in new:
                    return None
                continue
            plan.append((ordered, items[index].copy() if in_select else exp.Column(this=exp.to_identifier(new[index]))))
        elif name in new and in_select:
            from_ = select.args.get("from_")
            source = from_.this if from_ is not None and not select.args.get("joins") else None
            qualifier = source.alias_or_name if isinstance(source, (exp.Table, exp.Subquery)) else None
            if not qualifier:
                return None
            plan.append((ordered, exp.Column(this=expr.this.copy(), table=exp.to_identifier(qualifier))))
    return plan


def q09_derived_columns(root, rc):
    """Q09 (Oracle): ``(SELECT ..) AS d(a, b)`` -> the names go on the projections of the left-most SELECT; over
    ``SELECT *`` the derived table becomes a CTE with a column list; under CROSS/OUTER APPLY with ``*`` R29."""
    for holder in list(root.find_all(exp.Subquery, exp.Lateral)):
        alias = holder.args.get("alias")
        if alias is None or not alias.columns:
            continue
        body = holder.this
        if isinstance(holder, exp.Lateral):
            if not isinstance(body, exp.Subquery) or isinstance(body.this, exp.Values):
                continue
            body = body.this
        elif isinstance(body, exp.Values) or isinstance(holder.parent, exp.Lateral):
            continue
        if not isinstance(body, exp.Query):
            continue
        names = list(alias.columns)
        if _push_names(body, names):
            alias.set("columns", None)
            rc.applied("Q09")
            continue
        if isinstance(holder, exp.Lateral) or isinstance(holder.parent, exp.Lateral):
            rc.refuse("R29", node=holder)
            return None
        if not isinstance(root, exp.Query):
            rc.refuse("R25", node=holder, detail="a derived-table column list over SELECT * in a write")
            return None
        with_ = root.args.get("with_")
        name = alias.this.name.lower()
        if with_ is not None and any(c.alias_or_name.lower() == name for c in with_.expressions):
            rc.refuse("R29", node=holder)
            return None
        cte = exp.CTE(this=body.copy(), alias=exp.TableAlias(this=alias.this.copy(),
                                                             columns=[c.copy() for c in names]))
        if with_ is None:
            root.set("with_", exp.With(expressions=[cte]))
        else:
            with_.append("expressions", cte)
        holder.replace(exp.Table(this=alias.this.copy()))
        rc.applied("Q09")
    return None


def _values_union(values, names):
    """``SELECT v1 AS c1"""
    union = None
    for index, row in enumerate(values.expressions):
        items = row.expressions if isinstance(row, exp.Tuple) else [row]
        projections = []
        for position, item in enumerate(items):
            if index == 0 and position < len(names):
                projections.append(exp.Alias(this=item.copy(), alias=names[position].copy()))
            else:
                projections.append(item.copy())
        select = exp.Select(expressions=projections)
        select.set("from_", _dual())
        union = select if union is None else exp.Union(this=union, expression=select, distinct=False)
    return union


def q08_values_table(root, rc):
    """Q08 (Oracle 19c has no multi-row VALUES): a VALUES table constructor in FROM, JOIN, APPLY or MERGE USING ->
    `` alias`` with the alias column names on the
    first branch. INSERT .. VALUES is M01 (tsql_dml)."""
    for values in list(root.find_all(exp.Values)):
        parent = values.parent
        if isinstance(parent, exp.Insert) or not values.expressions:
            continue
        if values.args.get("alias") is not None:
            alias = values.args["alias"]
            union = _values_union(values, list(alias.columns or ()))
            new = exp.Subquery(this=union, alias=exp.TableAlias(this=alias.this.copy()) if alias.this else None)
            root = _swap(values, new, root)
        elif isinstance(parent, exp.Subquery):
            holder = parent.parent if isinstance(parent.parent, exp.Lateral) else parent
            alias = holder.args.get("alias")
            union = _values_union(values, list(alias.columns or ()) if alias is not None else [])
            values.replace(union)
            if alias is not None:
                alias.set("columns", None)
        else:
            continue
        rc.applied("Q08")
    return root


def _order_alias(column, select):
    """True when ``column`` is a bare ORDER BY name of a select-list alias of ``select`` (T-SQL binds it to the
    alias)."""
    order = select.args.get("order")
    if column.table or order is None or column.find_ancestor(exp.Order) is not order:
        return False
    return any(isinstance(i, exp.Alias) and i.alias.lower() == column.name.lower() for i in select.expressions)


def _bound_type(column, rc, cache):
    """The T-SQL type of the source column that ``column`` names (the nearest select whose sources have it; T-SQL
    binds a name to the nearest scope), or None when the source, or the column there, is not known or not clear."""
    name = column.name.lower()
    qualifier = (column.table or "").lower()
    node = column.parent
    while node is not None:
        if isinstance(node, exp.Select):
            if _order_alias(column, node):
                return None
            found, unknown = [], False
            for source in _select_sources(node):
                if qualifier and (_source_name(source) or "").lower() != qualifier:
                    continue
                if id(source) not in cache:
                    cache[id(source)] = _source_output(source, rc)
                columns = cache[id(source)]
                if columns is None:
                    unknown = True
                    continue
                found += [t for n, t, _ in columns if n.lower() == name]
            if found or unknown or qualifier and any((_source_name(s) or "").lower() == qualifier
                                                     for s in _select_sources(node)):
                return found[0] if len(found) == 1 and not unknown else None
        node = node.parent
    return None


APPLY_TEXT = re.compile(r"(?i)\bAPPLY\b|\bSTRING_SPLIT\b")


def _batch_text(rc):
    return "\n".join(rc.data.get("batch_texts") or ())


def q07_source_types(root, rc):
    """Q07 (both targets, first of P10): a column of a CROSS / OUTER APPLY query, of an APPLY VALUES list or of
    STRING_SPLIT gets the type of the source column it names. SQLGlot types the columns of a derived table and a CTE
    from their select lists, but not these (it does not read a LATERAL query): such a column had no type, so the T
    rules did not fold it (DISTINCT, GROUP BY, COUNT(DISTINCT), PARTITION BY, ORDER BY, MIN / MAX kept 'PAID' and
    'paid' apart). Only a column without a type and without a catalogue column is typed, from ``_source_output``; a
    derived table, a CTE or a later APPLY over such a column is typed in the next pass (at most four)."""
    if not APPLY_TEXT.search(_batch_text(rc)):
        return None  # every source of this kind comes from CROSS / OUTER APPLY or STRING_SPLIT in the T-SQL text
    columns = [c for c in root.find_all(exp.Column)
               if not _star(c) and tsql_type(c) is None and c.meta_get("tsql_col") is None
               and c.find_ancestor(exp.Pivot) is None]
    for _ in range(4):
        cache, typed = {}, []
        for column in columns:
            dtype = _bound_type(column, rc, cache)
            if dtype is not None:
                set_type(column, dtype.copy())
                typed.append(column)
        if not typed:
            break
        columns = [c for c in columns if tsql_type(c) is None]
    return None


def q07_apply(root, rc):
    """Q07 (Oracle): CROSS APPLY / OUTER APPLY are written natively (``CROSS APPLY (subquery) x``: alias without AS,
    no column list) by the ``lateral_sql`` hook; SQLGlot writes ``INNER/LEFT JOIN LATERAL`` without ON (ORA-00905).
    PostgreSQL keeps SQLGlot's ``JOIN LATERAL (..) AS x ON TRUE``."""
    for lateral in root.find_all(exp.Lateral):
        if lateral.args.get("cross_apply") is not None:
            lateral.meta["tsql_apply"] = True
            rc.applied("Q07")
    return None


def _oracle_lateral(gen, node, base):
    cross = node.args.get("cross_apply")
    if cross is None or not node.meta_get("tsql_apply"):
        return base(node)
    alias = node.args.get("alias")
    name = gen.sql(alias, "this") if alias is not None and alias.this is not None else ""
    return "%s %s%s" % ("CROSS APPLY" if cross else "OUTER APPLY", gen.sql(node, "this"), " " + name if name else "")


NO_FROM_STAR = "SELECT * without FROM (SQL Server: Msg 263, Must specify table to select from)"
# a * select item in the T-SQL text (``SELECT *``, ``DISTINCT *``, ``TOP (n) *``, ``t.*``, ``, *``), not COUNT(*) or a
# multiplication. The gate only saves the walk of the tree, so it matches every * item (a superset): blanks and
# comments may stand around the * (``SELECT /* all */ *``, ``SELECT * -- all``), and after a word, a comma or a dot
# a * is always an item, whatever follows (``SELECT * OPTION (MAXDOP 1)``); only after a number or a ``)`` (``TOP 5
# *``, ``TOP (5) *`` against ``5 * qty``) must a list end, a clause or a comment follow it.
_STAR_GAP = r"(?:\s|/\*.*?\*/|--[^\n]*(?:\n|$))*"
STAR_ITEM_TEXT = re.compile(r"(?is)(?:\bSELECT|\bDISTINCT|\bALL|\bTIES|\bPERCENT|,|\.)" + _STAR_GAP + r"\*"
                            r"|(?:\d|\))" + _STAR_GAP + r"\*" + _STAR_GAP
                            + r"(?:,|\bFROM\b|\bINTO\b|\bWHERE\b|\bUNION\b|\bEXCEPT\b|\bINTERSECT\b|\bORDER\b"
                              r"|\bGROUP\b|\bHAVING\b|\bOPTION\b|\bFOR\b|\)|;|/\*|--|$)")


def q01_star_without_from(root, rc):
    """Q01 (both targets, before FROM DUAL): ``SELECT *`` without FROM is an error on SQL Server (Msg 263); Oracle's
    FROM DUAL would show its DUMMY row. R25. Directly under EXISTS SQL Server runs it (``EXISTS (SELECT *)`` is TRUE,
    ``EXISTS (SELECT * WHERE 1 = 0)`` FALSE; measured on SQL Server 2022), so the * items there are the literal 1:
    PostgreSQL raises "SELECT * with no tables specified is not valid" for the *."""
    if not STAR_ITEM_TEXT.search(_batch_text(rc)):
        return None
    for select in list(root.find_all(exp.Select)):
        if select.args.get("from_") is None and any(_star(i) for i in select.expressions) and not _shim(select):
            if isinstance(select.parent, exp.Exists):
                select.set("expressions", [exp.Literal.number(1) if _star(i) else i for i in select.expressions])
                rc.applied("Q01")
                continue
            rc.refuse("R25", node=select, detail=NO_FROM_STAR)
            return None
    return None


def q01_from_dual(root, rc):
    """Q01 (Oracle): every query block without FROM gets FROM DUAL (top level, UNION branch, CTE body, recursive
    anchor, derived table, scalar or EXISTS subquery, APPLY, INSERT .. SELECT, SELECT 1 WHERE cond)."""
    for select in root.find_all(exp.Select):
        if select.args.get("from_") is None and select.expressions and not _shim(select):
            select.set("from_", _dual())
            rc.applied("Q01")
    return None


# == T rules ======================================================================================================

# -- T06 COLLATE --------------------------------------------------------------------------------------------------

DEFAULT_COLLATIONS = frozenset({"DATABASE_DEFAULT", "CATALOG_DEFAULT"})
CS_ORDER_REFUSAL = ("This collation has no equivalent on Oracle/PostgreSQL for an order (ORDER BY, <, >, BETWEEN, "
                    "MIN, MAX): case-sensitive collations sort 'a' before 'B'. Use a _BIN2 collation, or remove "
                    "COLLATE.")


def _collation_kind(name_node):
    """"ci", "cs" (case-sensitive linguistic), "bin" (*_BIN, *_BIN2: code-point order), "default" (DATABASE_DEFAULT
    / CATALOG_DEFAULT: the default text rules of C1) or None (no equivalent, R30) for a T-SQL collation name. An
    accent-insensitive collation (``_AI``) has no equivalent: UPPER() does not fold accents, so
    ``Latin1_General_CI_AI`` is refused although it matches ``*_CI_*``."""
    name = (name_node.name if isinstance(name_node, exp.Expr) else str(name_node or "")).upper()
    if name in DEFAULT_COLLATIONS:
        return "default"
    if re.search(r"_AI(?:_|$)", name):
        return None
    if "_CI_" in name or name.endswith("_CI"):
        return "ci"
    if name.endswith("_BIN") or name.endswith("_BIN2"):
        return "bin"
    if "_CS_" in name or name.endswith("_CS"):
        return "cs"
    return None


def t06_collate(node, rc):
    """T06: ``x COLLATE *_CS_* / *_BIN / *_BIN2`` -> x marked case-sensitive (binary comparisons are native, trailing
    spaces still ignored; ORDER BY of *_BIN / *_BIN2 ``NLSSORT(x, 'NLS_SORT=BINARY')`` / ``x COLLATE "C"``; an order
    under *_CS_* is refused, ``_linguistic_order``); ``*_CI_*`` -> x marked case-insensitive (T02 applies to it,
    also with the switch off); DATABASE_DEFAULT -> x (the default rules); other collations, also
    accent-insensitive ones, are refused (R30). The ``x COLLATE "C"`` of the L06 order forms is target SQL that L06
    marks (``tsql_shim``): T06 and T02 leave it alone."""
    if _shim(node):
        return None
    kind = _collation_kind(node.expression)
    if kind is None:
        rc.refuse("R30", node=node)
        return None
    inner = node.this.copy()
    if kind != "default":
        inner.meta["tsql_collate"] = kind
    if tsql_type(node.this) is not None:
        set_type(inner, tsql_type(node.this).copy())
    return inner


# -- T05 merged groups ---------------------------------------------------------------------------------------------

def _shown_value(node, key, rolled):
    """MIN(node) for a merged key; a key inside ROLLUP / CUBE / GROUPING SETS shows NULL on its super-aggregate
    rows, as the key itself does: ``CASE WHEN GROUPING(<folded key>) = 1 THEN NULL ELSE MIN(node) END``."""
    new = _min(node.copy())
    folded = (rolled or {}).get(id(key))
    if folded is None:
        return new
    test = exp.EQ(this=exp.Grouping(expressions=[folded.copy()]), expression=exp.Literal.number(1))
    return set_type(exp.Case(ifs=[exp.If(this=test, true=exp.Null())], default=new),
                    _type_copy(node, "nvarchar(4000)"))


def _min_over_keys(node, keys, rolled=None, outer=None):
    """Each sub-expression of ``node`` equal to a merged key (outside aggregates and subqueries; in a window only
    its PARTITION BY and ORDER BY; with ``outer`` = (the grouped select, rc) also an outer reference inside a
    subquery: ``_outer_key_refs``) becomes MIN(sub) (``_shown_value``); returns the new node (``node`` itself when
    only its children changed)."""
    for key in keys:
        if _same(node, key):
            return _shown_value(node, key, rolled)
    if isinstance(node, exp.Window):
        children = list(node.args.get("partition_by") or ()) + [node.args.get("order")]
    elif isinstance(node, (exp.Subquery, exp.Query)):
        if outer:
            _outer_key_refs(node, keys, rolled, *outer)
        return node
    elif isinstance(node, (exp.AggFunc, exp.Grouping, exp.GroupingId)):
        return node
    else:
        children = list(node.iter_expressions())
    for child in children:
        if child is None:
            continue
        new = _min_over_keys(child, keys, rolled, outer)
        if new is not child:
            child.replace(new)
    return node


def _select_sources(select):
    from_ = select.args.get("from_")
    return [s for s in [from_.this if from_ is not None else None] + [j.this for j in select.args.get("joins") or ()]
            if s is not None]


def _binds_inside(column, query, rc):
    """True when the unqualified ``column`` of the subquery ``query`` names a column of a source inside it (T-SQL
    binds a name to the nearest scope), False when no source there has it, None when a source is not known (no
    catalogue, a table function: ``_source_output``)."""
    name = column.name.lower()
    node = column.parent
    while node is not None:
        if isinstance(node, exp.Select):
            for source in _select_sources(node):
                columns = _source_output(source, rc)
                if columns is None:
                    return None
                if name in [n.lower() for n, _, _ in columns]:
                    return True
        if node is query:
            return False
        node = node.parent
    return None


def _outer_key_refs(query, keys, rolled, select=None, rc=None):
    """A correlated subquery that reads a merged key of the outer select (``(SELECT COUNT(*) FROM customers c2 WHERE
    c2.city = c.city)`` with ``GROUP BY c.city`` or ``GROUP BY city``) shows MIN(key) there too: the outer rows are
    grouped by the folded key, and PostgreSQL refuses the bare column ("subquery uses ungrouped column"). PostgreSQL
    only: Oracle refuses an outer aggregate there (ORA-00934) and accepts the bare column, because T02 folds it inside
    the subquery into the GROUP BY expression itself. An outer reference is a qualified column whose qualifier names no
    source inside the subquery, or an unqualified one that no source inside it has (``_binds_inside``); it is the key
    when the two name the same column of the grouped select (an unqualified name takes the qualifier of the one source
    of ``select`` that has it: ``_source_qualifier``). A reference inside an aggregate of the subquery is left alone."""
    inner = {(_source_name(s) or "").lower() for s in query.find_all(exp.Table, exp.Subquery, exp.Lateral, exp.Values)
             if s is not query}

    def qualifier(column):
        if column.table:
            return column.table.lower()
        found = _source_qualifier(column, select, rc) if select is not None else None
        return found.lower() if found else None

    for column in list(query.find_all(exp.Column)):
        if column.find_ancestor(exp.AggFunc) is not None or isinstance(column.this, exp.Star):
            continue
        if column.table:
            if column.table.lower() in inner:
                continue
        elif select is None or _binds_inside(column, query, rc) is not False:
            continue
        for key in keys:
            if not isinstance(key, exp.Column) or key.name.lower() != column.name.lower():
                continue
            if column.table and key.table and column.table.lower() != key.table.lower():
                continue
            if (not column.table or not key.table) and (qualifier(column) is None
                                                       or qualifier(column) != qualifier(key)):
                continue
            column.replace(_shown_value(column, key, rolled))
            break


def _source_qualifier(column, select, rc):
    """The name that qualifies an unqualified column of ``select`` (its only source, else the one source whose columns
    have it: ``_source_output``, also an APPLY query); None when it is not clear. The name of a PIVOT / UNPIVOT
    source is the alias of its result (``_source_name``)."""
    sources = _select_sources(select)
    if len(sources) != 1:
        name = column.name.lower()
        found = []
        for source in sources:
            columns = _source_output(source, rc)
            if columns is not None and any(n.lower() == name for n, _, _ in columns):
                found.append(source)
        sources = found
    if len(sources) != 1:
        return None
    return _source_name(sources[0])


def _order_safe(expr, select, rc):
    """Oracle binds a name inside an ORDER BY expression to a select-list alias first: after T05 the select item
    ``MIN(STATE) AS STATE`` turns ``ORDER BY NLSSORT(MIN(STATE), ..)`` into MIN(MIN(STATE)) (ORA-00935). The columns
    inside a T05 MIN of an ORDER BY get their table qualifier, which never names an alias."""
    if not rc.oracle or not isinstance(select, exp.Select):
        return expr
    for agg in expr.find_all(exp.Min):
        if not agg.meta_get("tsql_t05"):
            continue
        for column in agg.find_all(exp.Column):
            if not column.table:
                qualifier = _source_qualifier(column, select, rc)
                if qualifier:
                    column.set("table", _ident(qualifier))
    return expr


def _show_min(select, keys, rc, aliases=None, rolled=None):
    """T05: the select items, HAVING and ORDER BY of a select whose text keys were merged show MIN(key)."""
    outer = (select, rc) if rc.postgres else None
    for index, item in enumerate(list(select.expressions)):
        inner = item.this if isinstance(item, exp.Alias) else item
        new = _min_over_keys(inner, keys, rolled, outer)
        if new is inner:
            continue
        if isinstance(item, exp.Alias):
            item.set("this", new)
        else:
            select.expressions[index].replace(_named(new, item, rc))
    having = select.args.get("having")
    if having is not None:
        new = _min_over_keys(having.this, keys, rolled, outer)
        if new is not having.this:
            having.set("this", new)
    order = select.args.get("order")
    if order is not None:
        for ordered in order.expressions:
            expr = ordered.this
            if aliases and isinstance(expr, exp.Column) and not expr.table and expr.name.lower() in aliases:
                ordered.set("this", _order_safe(_min(aliases[expr.name.lower()].copy()), select, rc))
                continue
            new = _min_over_keys(expr, keys, rolled, outer)
            if new is not expr:
                ordered.set("this", _order_safe(new, select, rc))


def _group_keys(group):
    out = []

    def collect(node):
        if isinstance(node, (exp.Rollup, exp.Cube, exp.GroupingSets, exp.Tuple)):
            for child in node.expressions:
                collect(child)
        else:
            out.append(node)

    for node in list(group.expressions):
        collect(node)
    for key in ("rollup", "cube", "grouping_sets"):
        for node in group.args.get(key) or ():
            collect(node)
    return out


def _t05_group(select, rc, on):
    keys = [k for k in _group_keys(select.args["group"]) if _kind(k) == "text" and not _constant(k)]
    if not keys:
        return
    if not on:
        _note_off(rc, "T05")
        return
    merged, rolled = [], {}
    for key in keys:
        mode = _mode([key], rc) or "ci"
        original = key.copy()
        folded = _fold(key, mode, rc)
        merged.append(original)
        if isinstance(key.find_ancestor(exp.Rollup, exp.Cube, exp.GroupingSets, exp.Group),
                      (exp.Rollup, exp.Cube, exp.GroupingSets)):
            rolled[id(original)] = folded
        key.replace(folded)
    for grouping in list(select.find_all(exp.Grouping, exp.GroupingId)):
        if grouping.find_ancestor(exp.Select) is not select:
            continue
        for arg in list(grouping.expressions):
            if any(_same(arg, k) for k in merged):
                arg.replace(_fold(arg, _mode([arg], rc) or "ci", rc))
    _show_min(select, merged, rc, rolled=rolled)
    rc.applied("T05")
    _record(rc)
    rc.warn("W03", rule="T05")


def _aggregate_here(item, select):
    """True when a select item holds an aggregate of ``select`` itself (not a window function, not an aggregate of
    a subquery): the select then gives one row per group, and DISTINCT has nothing to merge."""
    for agg in item.find_all(exp.AggFunc):
        if isinstance(agg.parent, exp.Window) and agg.arg_key == "this":
            continue
        if agg.find_ancestor(exp.Select) is select:
            return True
    return False


def _t05_distinct(select, rc, on, root):
    """DISTINCT of text: ``GROUP BY UPPER(RTRIM(x))`` with MIN(x) shown. A select item with a window function or a
    subquery cannot go into GROUP BY: the select (without DISTINCT, ORDER BY and TOP) becomes the derived table
    ``u_`` of a DISTINCT select of its output columns, which then merges the same way (SQL Server computes the
    window before DISTINCT). Returns the statement root."""
    distinct = select.args.get("distinct")
    items = select.expressions
    if distinct.args.get("on") is not None or any(_star(i) for i in items) \
            or any(_aggregate_here(i, select) for i in items):
        return root
    text = [i for i in items if _kind(i.unalias()) == "text" and not _constant(i.unalias())]
    if not text:
        return root
    if not on:
        _note_off(rc, "T05")
        return root
    if any(i.find(exp.Window, exp.Query) is not None for i in items):
        inner = select.copy()
        for key in ("distinct", "order", "limit", "offset", "with_", "options"):
            inner.set(key, None)
        wrapped = _wrap_set_operation(select, inner, rc)
        if wrapped is None:
            return root
        outer, names = wrapped
        outer.set("distinct", exp.Distinct())
        _order_refs(outer, names)
        if isinstance(select.parent, exp.SetOperation):
            root = _swap(select, exp.Subquery(this=outer), root)
        else:
            root = _swap(select, outer, root)
        return _t05_distinct(outer, rc, on, root)
    keys, merged, aliases = [], [], {}
    for item in items:
        expr = item.unalias()
        if _constant(expr):
            continue
        if any(item is t for t in text):
            keys.append(_fold(expr, _mode([expr], rc) or "ci", rc))
            merged.append(expr.copy())
            name = _output_name(item)
            if name:
                aliases[name.lower()] = expr.copy()
        else:
            keys.append(expr.copy())
    select.set("distinct", None)
    select.set("group", exp.Group(expressions=keys))
    _show_min(select, merged, rc, aliases)
    rc.applied("T05")
    _record(rc)
    rc.warn("W03", rule="T05")
    return root


# -- T05: ``*`` of a select that merges rows, and window PARTITION BY ------------------------------------------------

def _cte_query(table):
    """The query of the CTE that a table reference names (the nearest WITH that defines it), else None."""
    if table.args.get("db") is not None or table.args.get("catalog") is not None:
        return None
    name = table.name.lower()
    node = table.parent
    while node is not None:
        with_ = node.args.get("with_") if isinstance(node, exp.Query) else None
        for cte in (with_.expressions if with_ is not None else ()):
            if (cte.alias_or_name or "").lower() == name:
                return cte
        node = node.parent
    return None


def _renamed(columns, alias):
    """Columns of a derived table or CTE with a column list (``x (a, b)``): the list names them in order."""
    names = [c.name for c in (alias.columns if alias is not None else ()) or ()]
    if not names:
        return columns
    if columns is None or len(names) != len(columns):
        return None
    return [(name, dtype, None) for name, (_, dtype, _) in zip(names, columns)]


def _branch_selects(query):
    """The select of every branch of a set operation (the query itself when it is a select); None for a branch that is
    not a select."""
    if isinstance(query, exp.Subquery):
        return _branch_selects(query.this)
    if isinstance(query, exp.SetOperation):
        return _branch_selects(query.this) + _branch_selects(query.expression)
    return [query if isinstance(query, exp.Select) else None]


def _merged_type(values):
    """The T-SQL type of a column whose values are ``values`` (the items of the branches of a set operation, or the
    cells of a VALUES column): a text type when every value with a known kind is text, else the type of the first
    value that is not text; None when no value has a known type. SQL Server converts a text branch to the number or
    date type of another branch, so a column of mixed kinds is not text."""
    text = other = None
    for value in values:
        kind = _kind(value)
        if kind == "text" and text is None:
            text = tsql_type(value) or exp.DataType.build(
                "nvarchar(4000)" if isinstance(value, exp.National) else "varchar(8000)", dialect="tsql")
        elif kind == "other" and other is None:
            other = tsql_type(value) or (exp.DataType.build("int", dialect="tsql") if int_literal(value) else None)
            if other is None:
                return None
    return other or text


def _output_branches(query):
    """``_branch_selects`` with its own stack: the select of
    every branch, left first, None for a branch that is not a select."""
    out = []
    stack = [query]
    while stack:
        node = stack.pop()
        while isinstance(node, exp.Subquery):
            node = node.this
        if isinstance(node, exp.SetOperation):
            stack.append(node.expression)
            stack.append(node.this)
        else:
            out.append(node if isinstance(node, exp.Select) else None)
    return out


def _query_columns(query, rc, depth=0):
    """[(name, T-SQL type or None, catalogue key or None)] of the output columns of a query (its left-most select,
    ``*`` expanded from its sources; the type of a set-operation column merges the types of its branches:
    ``_merged_type``; the branches are walked without recursion: ``_output_branches``), or None when a column or its
    name is unknown."""
    select = _leftmost_select(query)
    if select is None or depth > 8:
        return None
    out = []
    for item in select.expressions:
        if _star(item):
            columns = _star_columns(item, select, rc, depth + 1)
            if columns is None:
                return None
            out.extend((name, dtype, key) for _, name, dtype, key in columns)
            continue
        name = _output_name(item)
        if name is None:
            return None
        out.append((name, tsql_type(item.unalias()), None))
    branches = _output_branches(query)
    if len(branches) > 1:
        if any(b is None or len(b.expressions) != len(out) or any(_star(i) for i in b.expressions)
               for b in branches[1:]):
            return [(name, None, key) for name, _, key in out]
        out = [(name, _merged_type([b.expressions[i].unalias() for b in branches]), key)
               for i, (name, _, key) in enumerate(out)]
    return out


def _values_output(values, alias):
    """[(name, T-SQL type or None, None)] of a VALUES list whose column names ``alias`` gives (``(VALUES ..) v (a,
    b)``), the type of each column over its rows from the one owner of the VALUES type, or None."""
    from . import tsql_expr
    names = [c.name for c in (alias.columns if alias is not None else ()) or ()]
    rows = values.expressions
    if not names or not rows or any(not isinstance(r, exp.Tuple) or len(r.expressions) != len(names) for r in rows):
        return None
    out = []
    for i, name in enumerate(names):
        dtype = tsql_expr.values_type([r.expressions[i] for r in rows], written=True)
        out.append((name, dtype.copy() if dtype is not None else None, None))
    return out


def _values_columns(values):
    return _values_output(values, values.args.get("alias"))


SPLIT_FUNCTIONS = frozenset({"STRING_SPLIT", "REGEXP_SPLIT_TO_TABLE"})


def _function_call(source):
    """The table function call of a FROM or APPLY source (``STRING_SPLIT(..) s``, ``CROSS APPLY STRING_SPLIT(..)
    s``), else None."""
    inner = source.this if isinstance(source, (exp.Table, exp.Lateral)) else None
    return inner if isinstance(inner, exp.Func) else None


def _split_columns(call, alias):
    """The columns of STRING_SPLIT (also S22's PostgreSQL REGEXP_SPLIT_TO_TABLE .. AS t(value [, ordinal])) with the
    types of the one owner of the STRING_SPLIT outputs;
    S22 keeps them on the REGEXP_SPLIT_TO_TABLE that it writes (``tsql_expr.SPLIT_TYPES``). An output whose type the
    owner does not know (a string of no declared length) has no type; None for another function (its columns are
    unknown)."""
    from . import tsql_expr
    name = (call.name or "").upper() if isinstance(call, exp.Anonymous) else ""
    if name not in SPLIT_FUNCTIONS or not call.expressions:
        return None
    names = [c.name for c in (alias.columns if alias is not None else ()) or ()]
    if not names:
        ordinal = name == "STRING_SPLIT" and len(call.expressions) == 3 and call.expressions[2].name not in ("0", "")
        names = ["value"] + (["ordinal"] if ordinal else [])
    if name == "STRING_SPLIT":
        types = [tsql_expr.split_output_type(call, names, n) for n in names]
    else:
        kept = list(call.meta_get(tsql_expr.SPLIT_TYPES) or ())
        types = [exp.DataType.build(kept[i], dialect="tsql") if i < len(kept) and kept[i] else None
                 for i in range(len(names))]
    return [(n, t.copy() if t is not None else None, None) for n, t in zip(names, types)]


UNPIVOT_NAME_TYPE = "nvarchar(128)"  # the name column of an UNPIVOT result is sysname on SQL Server


def _pivot_output(pivot, base):
    """[(name, T-SQL type or None, catalogue key or None)] of a PIVOT / UNPIVOT result over the source columns
    ``base``, in the order of SQL Server's ``*``: UNPIVOT the source columns that the IN list does not name, then the
    value column, then the name column; PIVOT the source columns that are neither the FOR column nor an argument of the
    aggregate, then one column per IN value. None when it is not known. Also after Q18 / Q19 (``IN ('PAID' AS PAID)``,
    ``IN (price AS 'price')``)."""
    fields = pivot.args.get("fields") or []
    if base is None or len(fields) != 1 or not isinstance(fields[0], exp.In) or len(pivot.expressions) != 1:
        return None
    in_ = fields[0]
    entries = list(in_.expressions)
    if pivot.args.get("unpivot"):
        listed = {(e.this if isinstance(e, exp.PivotAlias) else e).name.lower() for e in entries}
        value_type = next((t for n, t, _ in base if n.lower() in listed and t is not None), None)
        others = [c for c in base if c[0].lower() not in listed]
        value = pivot.expressions[0]
        return others + [(value.name, value_type.copy() if value_type is not None else None, None),
                         (in_.this.name, exp.DataType.build(UNPIVOT_NAME_TYPE, dialect="tsql"), None)]
    aggregate = pivot.expressions[0]
    used = {c.name.lower() for c in aggregate.find_all(exp.Column)} | {in_.this.name.lower()}
    others = [c for c in base if c[0].lower() not in used]
    cell = tsql_type(aggregate)
    if cell is None and isinstance(aggregate, (exp.Min, exp.Max)) and isinstance(aggregate.this, exp.Column):
        cell = next((t for n, t, _ in base if n.lower() == aggregate.this.name.lower()), None)
    if cell is None and isinstance(aggregate, exp.Count):
        cell = exp.DataType.build("int", dialect="tsql")
    names = []
    for entry in entries:
        alias = entry.args.get("alias") if isinstance(entry, exp.PivotAlias) else None
        name = alias.name if alias is not None else entry.name
        if not name:
            return None
        names.append(name)
    return others + [(n, cell.copy() if cell is not None else None, None) for n in names]


def _source_name(source):
    """The name that qualifies the columns of a FROM, JOIN or APPLY source: the alias of its PIVOT / UNPIVOT when it
    has one (SQL Server does not bind ``t.col`` to the source under the clause: Msg 4104; Oracle: ORA-00904), else its
    own alias or name. None when it has none."""
    pivots = source.args.get("pivots") if isinstance(source, (exp.Table, exp.Subquery)) else None
    if pivots:
        alias = pivots[-1].args.get("alias")
        return (alias.name or None) if alias is not None else None
    return source.alias_or_name or None


def _base_output(source, rc, depth=0):
    """[(name, T-SQL type or None, catalogue key or None)] of a source without its PIVOT / UNPIVOT, or None."""
    if depth > 8:
        return None
    if isinstance(source, exp.Table):
        call = _function_call(source)
        if call is not None:
            return _split_columns(call, source.args.get("alias"))
        cte = _cte_query(source)
        if cte is not None:
            return _renamed(_query_columns(cte.this, rc, depth + 1), cte.args.get("alias"))
        info = rc.table(source)
        if info is None or not info.columns:
            return None
        return [(c.name, exp.DataType.build(c.tsql, dialect="tsql") if c.tsql else None, info.key + (c.name.lower(),))
                for c in info.columns.values()]
    if isinstance(source, exp.Subquery):
        if isinstance(source.this, exp.Values):
            return _values_output(source.this, source.args.get("alias"))
        return _renamed(_query_columns(source.this, rc, depth + 1), source.args.get("alias"))
    if isinstance(source, exp.Lateral):
        call = _function_call(source)
        if call is not None:
            return _split_columns(call, source.args.get("alias"))
        query = source.this.this if isinstance(source.this, exp.Subquery) else source.this
        if isinstance(query, exp.Values):
            return _values_output(query, source.args.get("alias"))
        if isinstance(query, exp.Query):
            # CROSS / OUTER APPLY (SELECT ..) x [(a, ..)]: the columns of the applied query
            return _renamed(_query_columns(query, rc, depth + 1), source.args.get("alias"))
        return None
    if isinstance(source, exp.Values):
        return _values_columns(source)
    return None


def _source_output(source, rc, depth=0):
    """[(name, T-SQL type or None, catalogue key or None)] of the columns that a FROM, JOIN or APPLY source shows to
    its select, in the order of ``*`` (a catalogue table, a CTE, a derived table, an APPLY query, a VALUES list,
    STRING_SPLIT; a PIVOT / UNPIVOT that Oracle keeps on its source shows the columns of its result:
    ``_pivot_output``), or None when they are unknown (no catalogue, another table function)."""
    pivots = source.args.get("pivots") if isinstance(source, (exp.Table, exp.Subquery)) else None
    base = _base_output(source, rc, depth)
    if not pivots:
        return base
    if len(pivots) != 1:
        return None
    return _pivot_output(pivots[0], base)


def _star_columns(item, select, rc, depth=0):
    """[(qualifier, name, T-SQL type, catalogue key)] that ``*`` / ``t.*`` of ``select`` stands for, in the order
    SQL Server shows them (FROM, then each JOIN; the catalogue column order; ``_source_output``), or None when the
    columns of a source are unknown (no catalogue, a table function other than STRING_SPLIT)."""
    qualifier = item.table if isinstance(item, exp.Column) else None
    out = []
    for source in _select_sources(select):
        name = _source_name(source)
        if qualifier and (name or "").lower() != qualifier.lower():
            continue
        columns = _source_output(source, rc, depth + 1)
        if columns is None:
            return None
        out.extend((name, n, t, k) for n, t, k in columns)
    return out or None


def _function_source(item, select):
    """The table function (``STRING_SPLIT(..)``, ``OPENJSON(..)``, ``CROSS APPLY fn(x)``) among the sources that
    ``*`` / ``t.*`` of ``select`` covers, else None: its columns are not in the catalogue."""
    qualifier = item.table if isinstance(item, exp.Column) else None
    for source in _select_sources(select):
        if qualifier and (source.alias_or_name or "").lower() != qualifier.lower():
            continue
        inner = source.this if isinstance(source, exp.Lateral) else source
        if isinstance(inner, exp.Table) and isinstance(inner.this, exp.Func):
            return source
        if isinstance(inner, exp.Func):
            return source
    return None


STAR_FUNCTION = ("* of a table function in a DISTINCT, UNION, EXCEPT, INTERSECT or IN select (SQL Server merges "
                 "text values that differ only in case or trailing blanks there, and the columns of the function are "
                 "unknown): name the columns instead of *")


def _merges_rows(select):
    """True when the rows of ``select`` are merged as SQL Server merges text: DISTINCT, a branch of a UNION, EXCEPT
    or INTERSECT, or the projection of an IN / ANY / ALL subquery (T02 folds it there)."""
    if select.args.get("distinct") is not None and select.args.get("group") is None:
        return True
    node = select
    while isinstance(node.parent, (exp.SetOperation, exp.Subquery)):
        parent = node.parent
        if isinstance(parent, exp.Subquery) and parent.alias:
            break
        if isinstance(parent, (exp.Except, exp.Intersect)) or (isinstance(parent, exp.Union)
                                                                and parent.args.get("distinct")):
            return True
        node = parent
    if isinstance(node.parent, exp.Subquery):
        node = node.parent
    return isinstance(node.parent, (exp.In, exp.Any, exp.All))


def _t05_stars(root, rc, on):
    """``*`` / ``t.*`` of a select that merges rows (``_merges_rows``) is expanded from the catalogue, the derived
    table, the CTE or the VALUES list it reads, when it covers a text column: then DISTINCT, UNION, EXCEPT,
    INTERSECT and IN fold its text columns as they fold a named column; also the query of a CROSS / OUTER APPLY. A
    table whose columns are unknown leaves the ``*`` as written (W19 names an untyped table); a table function is
    refused (R25: its columns are never known)."""
    for select in list(root.find_all(exp.Select)):
        if _shim(select) or not any(_star(i) for i in select.expressions) or not _merges_rows(select):
            continue
        sources = [s for s in [select.args.get("from_").this if select.args.get("from_") is not None else None]
                   + [j.this for j in select.args.get("joins") or ()] if s is not None]
        items, text = [], False
        for item in select.expressions:
            columns = _star_columns(item, select, rc) if _star(item) else None
            if columns is None:
                if _star(item) and on and _function_source(item, select) is not None:
                    rc.refuse("R25", node=item, detail=STAR_FUNCTION)
                    return
                items.append(item)
                continue
            qualify = len(sources) > 1 or isinstance(item, exp.Column)
            for qualifier, name, dtype, key in columns:
                ref = _ref(name, qualifier if qualify else None, dtype, late=True)
                if key:
                    ref.meta["tsql_col"] = key
                items.append(ref)
                text = text or (dtype is not None and dtype.this in TEXT_TYPES)
        if not text:
            continue
        if not on:
            _note_off(rc, "T05")
            continue
        select.set("expressions", items)
        rc.applied("T05")


def _t05_partitions(root, rc, on):
    """A window PARTITION BY key of text partitions as SQL Server groups (case-insensitive, trailing blanks ignored:
    'Kuala Lumpur' and 'kuala lumpur ' are one partition): ``UPPER(RTRIM(x))``. W03."""
    for window in list(root.find_all(exp.Window)):
        if _shim(window):
            continue
        keys = [k for k in window.args.get("partition_by") or () if _kind(k) == "text" and not _constant(k)]
        if not keys:
            continue
        if not on:
            _note_off(rc, "T05")
            continue
        for key in keys:
            key.replace(_fold(key, _mode([key], rc) or "ci", rc))
        rc.applied("T05")
        _record(rc)
        rc.warn("W03", rule="T05")


def _union_leaves(node, top=True):
    """The branches of the UNION tree ``node`` from left to right (a UNION with ORDER BY, OFFSET or FETCH below the
    top is one branch), with an explicit stack (a chain of 1,000 branches)."""
    leaves, stack = [], [(node, top)]
    while stack:
        current, first = stack.pop()
        if isinstance(current, exp.Union) and (first or not _has_modifiers(current)):
            stack.append((current.expression, False))
            stack.append((current.this, False))
        else:
            leaves.append(current)
    return leaves


def _column_kinds(leaves):
    """Per output column, the merged text kind over the set-operation branches; None with SELECT * or a branch of
    another width."""
    selects = [_leftmost_select(leaf) for leaf in leaves]
    if any(s is None or any(_star(i) for i in s.expressions) for s in selects):
        return None
    width = len(selects[0].expressions)
    if any(len(s.expressions) != width for s in selects):
        return None
    return [_merge_kinds([_kind(s.expressions[i].unalias()) for s in selects]) for i in range(width)]


def _column_marks(leaves):
    """Per output column, the collation kind that a COLLATE of a set-operation branch gives it (``_collate_mark``:
    "ci", "cs", "bin" or None), as SQL Server gives the explicit collation of one branch to the whole column."""
    selects = [_leftmost_select(leaf) for leaf in leaves]
    out = []
    for index in range(len(selects[0].expressions)):
        marks = {_collate_mark(s.expressions[index].unalias()) for s in selects}
        out.append(next((m for m in ("ci", "cs", "bin") if m in marks), None))
    return out


def _carry_mark(ref, mark):
    """Give the column ``ref`` of a T05 wrapper the collation kind of the column it reads, so that every later fold of
    it (the GROUP BY of the wrapper, T02, T03) keeps the case rule of the user's COLLATE."""
    if mark is not None:
        ref.meta["tsql_collate"] = mark
    return ref


def _wrap_set_operation(setop, inner, rc):
    """``SELECT u_.c1 AS c1, .. FROM (inner) u_`` with the ORDER BY / OFFSET / FETCH / WITH of ``setop`` moved to it.
    An output column of the first branch without a name, or with the name of an earlier column, gets the name
    ``c<n>_`` inside ``inner`` (as Q05), so that the wrapper can read it; the wrapper shows it without an alias
    (unnamed) or with its first-branch name (duplicate). Returns (wrapper, first-branch names with None for an unnamed
    column), or None with SELECT *."""
    first = _leftmost_select(setop)
    inner_first = _leftmost_select(inner)
    if first is None or inner_first is None or any(_star(i) for i in first.expressions) \
            or len(first.expressions) != len(inner_first.expressions):
        return None
    names = [_output_name(i) for i in first.expressions]
    seen, inner_names = set(), []
    for index, (item, name) in enumerate(zip(list(inner_first.expressions), names)):
        if name is None or name.lower() in seen:
            inner_name = "c%d_" % (index + 1)
            item.replace(exp.Alias(this=item.unalias().copy(), alias=_ident(inner_name)))
        else:
            inner_name = name
        inner_names.append(inner_name)
        if name is not None:
            seen.add(name.lower())
    projections = []
    for item, name, inner_name in zip(first.expressions, names, inner_names):
        ref = _carry_mark(_ref(inner_name, WRAPPER_ALIAS, _type_copy(item.unalias()), late=True),
                          _collate_mark(item.unalias()))
        projections.append(_named(ref, item, rc))
    outer = exp.Select(expressions=projections)
    outer.set("from_", exp.From(this=exp.Subquery(this=inner, alias=exp.TableAlias(this=_ident(WRAPPER_ALIAS)))))
    for key in ("order", "limit", "offset", "with_", "options"):
        value = setop.args.get(key)
        if value is not None:
            outer.set(key, value.copy())
    return outer, names


def _order_refs(outer, names):
    """ORDER BY items of a wrapped set operation that name an output column or give its position -> u_.column."""
    order = outer.args.get("order")
    if order is None:
        return
    lowered = [(n or "").lower() for n in names]
    for ordered in order.expressions:
        expr = ordered.this
        index = None
        if int_literal(expr) and 1 <= int(expr.name) <= len(names):
            index = int(expr.name) - 1
        elif isinstance(expr, exp.Column) and expr.name and expr.name.lower() in lowered \
                and (not expr.table or expr.table.lower() != WRAPPER_ALIAS):
            index = lowered.index(expr.name.lower())
        if index is not None:
            source = outer.expressions[index].unalias()
            ordered.set("this", source.copy())


def _t05_unions(root, rc, on):
    for union in reversed(list(root.find_all(exp.Union))):
        if (union is not root and union.parent is None) or not union.args.get("distinct") or _shim(union):
            continue
        parent = union.parent
        if isinstance(parent, exp.Union) and parent.args.get("distinct") and not _has_modifiers(union):
            continue  # the enclosing UNION dedupes these rows
        if isinstance(parent, exp.Subquery) and isinstance(parent.parent, (exp.In, exp.Exists)):
            continue  # duplicates do not matter in IN / EXISTS
        leaves = _union_leaves(union)
        kinds = _column_kinds(leaves)
        if kinds is None or "text" not in kinds:
            continue
        if not on:
            _note_off(rc, "T05")
            continue
        inner = None
        for leaf in leaves:
            part = leaf.copy()
            if inner is not None and isinstance(part, exp.SetOperation):
                part = exp.Subquery(this=part)
            inner = part if inner is None else exp.Union(this=inner, expression=part, distinct=False)
        wrapped = _wrap_set_operation(union, inner, rc)
        if wrapped is None:
            continue
        outer, names = wrapped
        keys, merged = [], []
        for item, kind, mark in zip(outer.expressions, kinds, _column_marks(leaves)):
            ref = _carry_mark(item.unalias(), mark)
            if kind == "text":
                keys.append(_fold(ref, _mode([ref], rc) or "ci", rc))
                merged.append(ref.copy())
            else:
                keys.append(ref.copy())
        outer.set("group", exp.Group(expressions=keys))
        _order_refs(outer, names)
        _show_min(outer, merged, rc)
        if isinstance(parent, exp.SetOperation):
            outer = exp.Subquery(this=outer)
        root = _swap(union, outer, root)
        rc.applied("T05")
        _record(rc)
        rc.warn("W03", rule="T05")
    return root


def _in_tree(node, root):
    """True while ``node`` is still reachable from ``root`` (an earlier rewrite may have replaced an ancestor)."""
    while node is not root:
        parent = node.parent
        if parent is None:
            return False
        value = parent.args.get(node.arg_key)
        if value is not node and not (isinstance(value, list) and any(v is node for v in value)):
            return False
        node = parent
    return True


def _fold_positions(query, positions, rc):
    """Fold the projections at ``positions`` ({index: T02 mode}) of every branch of ``query`` in place."""
    for leaf in _set_leaves(query):
        select = _leftmost_select(leaf)
        if select is None or any(_star(i) for i in select.expressions):
            continue
        for index, mode in positions.items():
            if index < len(select.expressions):
                item = select.expressions[index]
                if isinstance(item, exp.Alias):
                    item.set("this", _fold(item.this, mode, rc))
                else:
                    item.replace(_fold(item, mode, rc))


def _membership_only(setop):
    """True for a set operation whose rows only feed ``x IN (..)`` or ``x = ANY (..)``: T02 folds every branch
    there (``_fold_projection``)."""
    parent = setop.parent
    if isinstance(parent, exp.Subquery):
        parent = parent.parent
    return isinstance(parent, (exp.In, exp.Any, exp.All))


def _t05_except_intersect(root, rc, on):
    """EXCEPT / INTERSECT with text columns compare the rows as SQL Server does (case-insensitive, trailing blanks
    ignored): ``SELECT MIN(u_.a) AS a, u_.n AS n FROM (<left>) u_ WHERE EXISTS (SELECT UPPER(RTRIM(u_.a)), u_.n
    EXCEPT|INTERSECT <right with its text projections folded>) GROUP BY UPPER(RTRIM(u_.a)), u_.n`` (Oracle: FROM DUAL
    and MINUS). The EXCEPT / INTERSECT inside EXISTS keeps the NULL semantics of the set operation; the GROUP BY
    removes the duplicates as the set operation does and MIN shows one member of a merged group (T05)."""
    for setop in reversed(list(root.find_all(exp.Except, exp.Intersect))):
        if not _in_tree(setop, root) or _shim(setop) or _membership_only(setop):
            continue
        leaves = _set_leaves(setop.this) + _set_leaves(setop.expression)
        kinds = _column_kinds(leaves)
        if kinds is None or "text" not in kinds:
            continue
        if not on:
            _note_off(rc, "T05")
            continue
        marks = _column_marks(leaves)
        modes = [_mode([_carry_mark(exp.Column(this=_ident("m_")), mark)], rc) or "ci" for mark in marks]
        parent = setop.parent
        right = setop.expression.copy()
        _fold_positions(right, {i: modes[i] for i, k in enumerate(kinds) if k == "text"}, rc)
        wrapped = _wrap_set_operation(setop, setop.this.copy(), rc)
        if wrapped is None:
            continue
        outer, names = wrapped
        refs = [_carry_mark(item.unalias(), mark) for item, mark in zip(outer.expressions, marks)]
        keys = [_fold(ref, mode, rc) if kind == "text" else ref.copy() for ref, kind, mode in zip(refs, kinds, modes)]
        probe = exp.Select(expressions=[key.copy() for key in keys])
        if rc.oracle:
            probe.set("from_", _dual())
        check = type(setop)(this=probe, expression=right, distinct=True)
        if rc.oracle and isinstance(check, exp.Except):
            check.meta["tsql_minus"] = True
        outer.set("where", exp.Where(this=exp.Exists(this=check)))
        outer.set("group", exp.Group(expressions=keys))
        _order_refs(outer, names)
        _show_min(outer, [ref.copy() for ref, kind in zip(refs, kinds) if kind == "text"], rc)
        if isinstance(parent, exp.SetOperation):
            outer = exp.Subquery(this=outer)
        root = _swap(setop, outer, root)
        rc.applied("T05")
        _record(rc)
        rc.warn("W03", rule="T05")
    return root


def t05_merged_groups(root, rc):
    """T05 (with T02): GROUP BY, DISTINCT and UNION keys of text become ``UPPER(RTRIM(x))`` (SQL Server merges
    'Kuala Lumpur' and 'kuala lumpur ') and the merged group shows ``MIN(x)``; a UNION becomes a GROUP BY over UNION
    ALL; an EXCEPT / INTERSECT a GROUP BY with an EXISTS test (``_t05_except_intersect``). ``*`` of such a select is
    expanded first (``_t05_stars``); window PARTITION BY keys of text are folded last (``_t05_partitions``). W03. With
    the switch off: W02. A key without a T-SQL type is refused first. A select is
    tested for being still in the tree (``_in_tree``) only after a GROUP BY or DISTINCT rewrite of this loop: before
    it, every select of the list is in the tree, and the walk up from each branch of a chain of n branches is n * n
    steps."""
    if not rc.enabled("T02"):
        return None
    _guard_merged_keys(root, rc)
    on = _rules_on(rc)
    _t05_stars(root, rc, on)
    root = _t05_unions(root, rc, on)
    root = _t05_except_intersect(root, rc, on)
    # deepest select first: a DISTINCT select with a window or subquery item becomes the derived table of a wrapper
    # (``_t05_distinct``) as a copy, so every select nested in it (an IN / EXISTS / scalar subquery, a derived table,
    # a CTE body, the Q02 count body) is merged before the copy is made
    moved = False
    for select in reversed(list(root.find_all(exp.Select))):
        if _shim(select) or (moved and not _in_tree(select, root)):
            continue
        if select.args.get("group") is not None:
            _t05_group(select, rc, on)
            moved = True
        elif select.args.get("distinct") is not None:
            root = _t05_distinct(select, rc, on, root)
            moved = True
    _t05_partitions(root, rc, on)
    return root


# -- T03 ORDER BY --------------------------------------------------------------------------------------------------

def _expand_set_stars(setop, rc):
    """The ``*`` / ``t.*`` items of every branch of a set operation with ORDER BY are written out
    (``_star_columns``), when the columns of every such branch are known: Oracle binds an ORDER BY name of a set
    operation to the select list of its first branch and does not see the columns of ``*`` there (ORA-00904, also as
    native SQL), and the T03 wrapper below needs the column names."""
    leaves = [_leftmost_select(leaf) for leaf in _set_leaves(setop)]
    if any(leaf is None for leaf in leaves) or not any(_star(i) for leaf in leaves for i in leaf.expressions):
        return
    plans = []
    for leaf in leaves:
        sources = _select_sources(leaf)
        items = []
        for item in leaf.expressions:
            if not _star(item):
                items.append(item)
                continue
            columns = _star_columns(item, leaf, rc)
            if columns is None:
                return
            qualify = len(sources) > 1 or isinstance(item, exp.Column)
            for qualifier, name, dtype, key in columns:
                ref = _ref(name, qualifier if qualify else None, dtype, late=True)
                if key:
                    ref.meta["tsql_col"] = key
                items.append(ref)
        plans.append((leaf, items))
    for leaf, items in plans:
        leaf.set("expressions", items)


def t03_set_operation_order(root, rc):
    """T03: a set operation whose ORDER BY sorts a text column is wrapped (``SELECT u_.a AS a, .. FROM (..) u_ ORDER
    BY ..``): the sort key of a set operation cannot be an expression. The ``*`` of its branches is written out first
    (``_expand_set_stars``). A sorted column without a T-SQL type is refused."""
    for setop in reversed(list(root.find_all(exp.SetOperation))):
        if (setop is not root and setop.parent is None) or setop.args.get("order") is None or _shim(setop):
            continue
        _expand_set_stars(setop, rc)
        kinds = _column_kinds(_union_leaves(setop) if isinstance(setop, exp.Union) else [setop])
        first = _leftmost_select(setop)
        if kinds is None or first is None:
            continue
        names = [(_output_name(i) or "").lower() for i in first.expressions]
        _guard_set_columns(setop, rc, [int(o.this.name) - 1 if int_literal(o.this) else (
            names.index(o.this.name.lower()) if isinstance(o.this, exp.Column) and o.this.name.lower() in names
            else -1) for o in setop.args["order"].expressions])
        text_order = False
        for ordered in setop.args["order"].expressions:
            expr = ordered.this
            index = int(expr.name) - 1 if int_literal(expr) else (
                names.index(expr.name.lower()) if isinstance(expr, exp.Column) and expr.name.lower() in names
                else None)
            if index is not None and 0 <= index < len(kinds) and kinds[index] == "text":
                text_order = True
        if not text_order:
            continue
        if _mode([], rc) is None:
            _note_off(rc, "T03")
            continue
        inner = setop.copy()
        for key in ("order", "limit", "offset", "with_", "options"):
            inner.set(key, None)
        wrapped = _wrap_set_operation(setop, inner, rc)
        if wrapped is None:
            continue
        outer, out_names = wrapped
        for item, kind in zip(outer.expressions, kinds):
            if kind == "text" and tsql_type(item.unalias()) is None:
                set_type(item.unalias(), "nvarchar(4000)")
        _order_refs(outer, out_names)
        if isinstance(setop.parent, exp.SetOperation):
            outer = exp.Subquery(this=outer)
        root = _swap(setop, outer, root)
        rc.applied("T03")
    return root


def _order_target(ordered):
    """The expression that an ORDER BY item sorts: a position or a select-list alias of a plain select resolves to
    the select item; None when it cannot carry a function (a DISTINCT select)."""
    expr = ordered.this
    order = ordered.parent
    select = order.parent if isinstance(order, exp.Order) else None
    if not isinstance(select, exp.Select) or select.args.get("order") is not order:
        return expr
    if select.args.get("distinct") is not None:
        return None
    items = select.expressions
    if int_literal(expr):
        index = int(expr.name) - 1
        return items[index].unalias() if 0 <= index < len(items) and not _star(items[index]) else None
    if isinstance(expr, exp.Column) and not expr.table:
        named = [item.unalias() for item in items if (_output_name(item) or "").lower() == expr.name.lower()]
        if len({_norm(value) for value in named}) > 1:
            return None  # two outputs carry the name: SQL Server Msg 209 (the B1 check refuses it, R49)
        for item in items:
            if isinstance(item, exp.Alias) and item.alias.lower() == expr.name.lower():
                return item.this
    return expr


def _sort_key(expr, mode, rc):
    """The sort key of a text value: trailing blanks removed (SQL Server ignores them: 'Paid ' sorts with 'PAID',
    query t09_order_nulls), then Oracle ``NLSSORT(.., 'NLS_SORT=UCA0700_DUCET_CI_VN')`` / PostgreSQL ``LOWER(..)
    COLLATE "und-x-icu"`` (``LOWER(..)`` without ICU); a case-sensitive key ``NLSSORT(.., 'NLS_SORT=BINARY')`` /
    ``.. COLLATE "C"``."""
    trimmed = _rtrim(_strip_folds(expr, False).copy(), rc)
    if rc.oracle:
        collation = "NLS_SORT=UCA0700_DUCET_CI_VN" if mode == "ci" else "NLS_SORT=BINARY"
        return _func("NLSSORT", trimmed, exp.Literal.string(collation))
    if mode == "cs":
        return exp.Collate(this=trimmed, expression=_ident("C", quoted=True))
    lowered = exp.Lower(this=trimmed)
    if _icu(rc):
        return exp.Collate(this=lowered, expression=_ident("und-x-icu", quoted=True))
    return lowered


NO_ICU_ORDER = ("Text order (ORDER BY, <, >, BETWEEN, MIN/MAX) follows the code points of the lower-case text here: "
                "the database has no und-x-icu collation, so accented letters and punctuation can sort differently "
                "from SQL Server.")


def _icu(rc):
    """True when the PostgreSQL database has the ICU collation of the T03 key; else W25 (the order of accented letters
    and punctuation then differs from SQL Server, with no other sign)."""
    if "und-x-icu" in (rc.options.icu_collations or ()):
        return True
    rc.warn("W25", rule="T03", text=NO_ICU_ORDER)
    return False


def t03_order(node, rc):
    """T03: ORDER BY (also window ORDER BY, TOP n ORDER BY, WITHIN GROUP ORDER BY) on text sorts as SQL Server
    (case-insensitive, accent-sensitive, linguistic): Oracle ``NLSSORT(x, 'NLS_SORT=UCA0700_DUCET_CI_VN')``,
    PostgreSQL ``LOWER(x) COLLATE "und-x-icu"`` (``LOWER(x)`` without ICU). A case-sensitive key (T06):
    ``NLSSORT(x, 'NLS_SORT=BINARY')`` / ``x COLLATE "C"``. W03. An ORDER BY value without a T-SQL type is refused ."""
    if _shim(node):
        return None
    target = _order_target(node)
    _guard_untyped([target], rc)
    if target is None or _kind(target) != "text" or str_literal(target) or _linguistic_order([node.this, target], rc):
        return None
    mode = _mode([target, node.this], rc)
    if mode is None:
        _note_off(rc, "T03")
        return None
    order = node.parent
    select = order.parent if isinstance(order, exp.Order) else None
    node.set("this", _sort_key(_order_safe(target.copy(), select, rc), mode, rc))
    rc.applied("T03" if mode == "ci" else "T06")
    rc.warn("W03", rule="T03")
    return None


UUID_ORDER_DETAIL = ("%s of a uniqueidentifier: SQL Server orders uniqueidentifier values by their last group first "
                     "(bytes 10 to 15, then 8-9, 6-7, 4-5 and 0-3), Oracle by the text and PostgreSQL by the bytes in "
                     "order, so the order, the TOP rows, the range and MIN / MAX would differ; ORDER BY NEWID() alone "
                     "is kept (uniqueidentifier order is not translated)")
UUID_RANGES = (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between)
UUID_ORDER_NODES = (exp.Ordered, exp.Min, exp.Max, exp.Greatest, exp.Least) + UUID_RANGES
UUID_MADE_MARKS = ("tsql_made", "tsql_shim", "tsql_rule_made")


def _uuid_typed(node):
    while isinstance(node, (exp.Paren, exp.Distinct)):
        node = node.this if isinstance(node, exp.Paren) else (node.expressions[0] if len(node.expressions) == 1
                                                              else None)
    if isinstance(node, exp.Uuid):
        return True
    dtype = tsql_type(node) if node is not None else None
    return dtype is not None and dtype.this == T.UUID


def _uuid_order_target(ordered):
    """The value that an ORDER BY item of a select or of a set operation sorts: a position or an output name resolves
    to the select item (of the left-most select of a set operation), else the item itself."""
    expr = ordered.this
    order = ordered.parent
    query = order.parent if isinstance(order, exp.Order) else None
    if not isinstance(query, (exp.Select, exp.SetOperation)) or query.args.get("order") is not order:
        return expr
    select = _leftmost_select(query)
    items = select.expressions if select is not None else []
    if int_literal(expr):
        index = int(expr.name) - 1
        return items[index].unalias() if 0 <= index < len(items) and not _star(items[index]) else expr
    if isinstance(expr, exp.Column) and not expr.table:
        named = [item.unalias() for item in items if (_output_name(item) or "").lower() == expr.name.lower()]
        if named:
            return named[0]
    return expr


def t03_uuid_order(node, rc):
    """An ORDER
    BY (also of a window, a TOP, a set operation and WITHIN GROUP), a range comparison (``<``, ``<=``, ``>``, ``>=``,
    BETWEEN, also with ANY and ALL), MIN, MAX, GREATEST or LEAST of a uniqueidentifier value of the user is refused
    (R25). SQL Server compares two uniqueidentifier values from their last group (rows 00000000-..-000000000001 and
    10000000-..-000000000000: TOP 1 .. ORDER BY gave the second on SQL Server, the first on both targets; MIN gave the
    second on SQL Server, the first on Oracle). ORDER BY NEWID() alone, the random-order idiom, is kept (Oracle
    DBMS_RANDOM.VALUE, PostgreSQL GEN_RANDOM_UUID()); equality, IN, GROUP BY, DISTINCT and PARTITION BY are not orders.
    A node that a rule made is not read; the text rules switch does not apply here."""
    if node.meta_get("nid") is None or any(node.meta_get(mark) for mark in UUID_MADE_MARKS):
        return None
    if isinstance(node, exp.Ordered):
        target = node.this
        while isinstance(target, exp.Paren):
            target = target.this
        if isinstance(target, exp.Uuid):
            return None
        values, what = [node.this, _uuid_order_target(node)], "ORDER BY"
    elif isinstance(node, (exp.Min, exp.Max)):
        values, what = [node.this], node.key.upper()
    elif isinstance(node, (exp.Greatest, exp.Least)):
        values, what = [node.this] + list(node.expressions), node.key.upper()
    elif isinstance(node, exp.Between):
        values, what = [node.this, node.args.get("low"), node.args.get("high")], "BETWEEN"
    else:
        other = node.expression.this if isinstance(node.expression, (exp.Any, exp.All)) else node.expression
        values, what = [node.this, other], "a range comparison"
    if any(_uuid_typed(value) for value in values if value is not None):
        rc.refuse("R25", node=node, detail=UUID_ORDER_DETAIL % what)
    return None


# -- T04 MIN / MAX of text -----------------------------------------------------------------------------------------

MIN_MAX_PG = {
    "min": '(array_agg(p__x ORDER BY p__k, p__x COLLATE "C") FILTER (WHERE p__x IS NOT NULL))[1]',
    "max": '(array_agg(p__x ORDER BY p__k DESC, p__x COLLATE "C") FILTER (WHERE p__x IS NOT NULL))[1]',
}
NO_ICU_WINDOW = ("MIN/MAX of text in a window compares case-sensitively here: the database has no en-US-x-icu "
                 "collation.")
ORDERED_WINDOW = "MIN/MAX of text in a window with ORDER BY compares case-sensitively on Oracle (no KEEP there)."


def t04_min_max(node, rc):
    """T04: MIN / MAX of text compare as SQL Server compares them (case-insensitive, trailing blanks ignored, the T03
    linguistic order); among the values that compare equal the binary-smallest one shows (query g18_max_text_ci:
    'ZULKIFLI ENTERPRISE' / 'Zulkifli Enterprise '). Oracle: ``MIN(x) KEEP (DENSE_RANK FIRST ORDER BY <T03 key of
    x> NULLS LAST)``, MAX ``MIN(x) KEEP (DENSE_RANK LAST ORDER BY <key> NULLS FIRST)`` (W25). PostgreSQL:
    ``(array_agg(x ORDER BY <T03 key of x> [DESC], x COLLATE "C") FILTER (WHERE x IS NOT NULL))[1]``; in a window
    (no ORDER BY inside a window aggregate) ``MIN(x COLLATE "en-US-x-icu")``, and without that collation W25 (the
    window keeps the binary order); an Oracle window with ORDER BY or a frame (KEEP takes only PARTITION BY) keeps
    the binary order with W25. A value without a T-SQL type is refused."""
    if _shim(node) or node.meta_get("tsql_t05") or node.args.get("expressions"):
        return None
    value = node.this
    if isinstance(value, exp.Distinct):
        value = value.expressions[0] if len(value.expressions) == 1 else None
    _guard_untyped([value], rc)
    if value is None or _kind(value) != "text" or _linguistic_order([value], rc):
        return None
    mode = _mode([value], rc)
    if mode != "ci":
        if mode is None:
            _note_off(rc, "T04")
        return None
    is_min = isinstance(node, exp.Min)
    windowed = isinstance(node.parent, exp.Window) and node.arg_key == "this"
    if rc.oracle:
        if windowed and (node.parent.args.get("order") is not None or node.parent.args.get("spec") is not None):
            rc.warn("W25", rule="T04", text=ORDERED_WINDOW)  # KEEP allows only PARTITION BY in its OVER clause
            return None
        sort = exp.Ordered(this=_sort_key(value.copy(), "ci", rc), nulls_first=not is_min)
        shown = exp.Min(this=value.copy())
        shown.meta["tsql_t05"] = True
        new = exp.Window(this=shown, order=exp.Order(expressions=[sort]), alias=_ident("DENSE_RANK"), over="KEEP",
                         first=is_min)
        rc.warn("W25", rule="T04")
    elif windowed:
        if "en-US-x-icu" not in (rc.options.icu_collations or ()):
            rc.warn("W25", rule="T04", text=NO_ICU_WINDOW)
            return None
        new = node.copy()
        new.set("this", exp.Collate(this=value.copy(), expression=_ident("en-US-x-icu", quoted=True)))
        new.meta["tsql_t05"] = True
    else:
        new = _template(MIN_MAX_PG["min" if is_min else "max"], rc, p__x=value, p__k=_sort_key(value, "ci", rc))
    return set_type(new, _type_copy(value, "nvarchar(4000)"))


# -- T02 comparisons -----------------------------------------------------------------------------------------------

def _assignment(node):
    """An ``=`` that assigns (UPDATE SET, MERGE .. UPDATE SET), not a comparison."""
    return isinstance(node, exp.EQ) and isinstance(node.parent, exp.Update) and node.arg_key == "expressions"


def _quantified_query(node):
    """The query of ``ANY (subquery)`` / ``ALL (subquery)``, else None."""
    if isinstance(node, (exp.Any, exp.All)):
        inner = node.this
        if isinstance(inner, exp.Subquery):
            inner = inner.this
        return inner if isinstance(inner, exp.Query) else None
    return None


def _set_leaves(query):
    """The query blocks of every branch of a set-operation tree (UNION, EXCEPT, INTERSECT, also in parentheses), from
    left to right, with an explicit stack (a chain of 1,000 branches)."""
    leaves, stack = [], [query]
    while stack:
        node = stack.pop()
        if isinstance(node, exp.SetOperation):
            stack.append(node.expression)
            stack.append(node.this)
        elif isinstance(node, exp.Subquery) and not node.alias:
            stack.append(node.this)
        else:
            leaves.append(node)
    return leaves


def _projection_kind(query):
    kinds = []
    for leaf in _set_leaves(query):
        select = _leftmost_select(leaf)
        if select is None or not select.expressions or _star(select.expressions[0]):
            return "unknown"
        kinds.append(_kind(select.expressions[0].unalias()))
    return _merge_kinds(kinds)


def _fold_projection(query, mode, rc, order=False):
    """Fold the (single) projection of every branch of a subquery in place: all branches of a UNION, EXCEPT or
    INTERSECT, so that the set operation itself compares the folded values (``x IN (SELECT a FROM t EXCEPT SELECT b
    FROM u)``: SQL Server removes 'x1' when u holds 'X1')."""
    for leaf in _set_leaves(query):
        select = _leftmost_select(leaf)
        if select is None or not select.expressions or _star(select.expressions[0]):
            continue
        item = select.expressions[0]
        if isinstance(item, exp.Alias):
            item.set("this", _fold(item.this, mode, rc, order))
        else:
            item.replace(_fold(item, mode, rc, order))


def _text_operands(kinds):
    """True when a comparison of these operand kinds compares text (a string literal on one side is enough)."""
    kinds = [k for k in kinds if k != "null"]
    return bool(kinds) and "text" in kinds and "other" not in kinds


def _unknown_operands(nodes, kinds):
    return all(k == "unknown" for k in kinds) and not any(isinstance(n, exp.Literal) for n in nodes)


NUMBER_LIKE = re.compile(r"[+-]?\$?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
DATE_LIKE = re.compile(r"\d[\d\s,:/.\-]*(?:T[\d:.]+)?(?:\s*[AaPp][Mm])?")
MONTH_NAME = re.compile(r"(?i)\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
                        r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?")


def _typeless_literal(node):
    """True for a string literal that reads as a date or a number (``'2024-03-02'``, ``'20240302'``, ``'Mar 2
    2024'``, ``'10:30 PM'``, ``'5'``). Compared with an operand of unknown type it is no evidence of a text
    comparison: the operand can be a date or a number (a recursive CTE column, a column of an untyped table), and
    UPPER(RTRIM()) would turn a date comparison into a text comparison."""
    text = literal_text(node)
    stripped = (text or "").strip()
    if not any(c.isdigit() for c in stripped):
        return False
    if NUMBER_LIKE.fullmatch(stripped):
        return True
    return bool(DATE_LIKE.fullmatch(MONTH_NAME.sub(" ", stripped, count=1).strip()))


def _literal_only_evidence(nodes, kinds):
    """True when the only evidence of text is a date-like or number-like string literal and the other operands
    have no known type (see ``_typeless_literal``)."""
    known = [n for n, k in zip(nodes, kinds) if k not in ("unknown", "null")]
    return bool(known) and "unknown" in kinds and all(str_literal(n) and _typeless_literal(n) for n in known)


def _untyped_text(node, nodes, kinds, rc):
    """The comparison is text only by a date-like or number-like literal: Read leaves it as written, Write refuses
    it (R19). Returns True when the caller must stop."""
    if not _literal_only_evidence(nodes, kinds):
        return False
    if rc.write:
        rc.refuse("R19", node=node)
    return True


def _index_context(node):
    anchor = node.find_ancestor(exp.Where, exp.Join, exp.Having, exp.Select, exp.Case, exp.If, exp.Window,
                                exp.Filter, exp.Update, exp.Merge)
    return isinstance(anchor, exp.Join) or (isinstance(anchor, exp.Where)
                                             and not isinstance(anchor.parent, exp.Filter))


def _like_literal(text):
    return re.sub(r"([%_\\])", r"\\\1", text)


def _index_form(column, literal, mode, rc):
    """``(col LIKE 'pai%' OR .. ) AND UPPER(RTRIM(col)) = 'PAID'``: the prefix filter keeps an index range scan
    (the measured cost rows "C1 CI literal" and "P1"). The caller uses it only for a catalogue column in a WHERE or ON
    (an index exists only on a base table), else the plain fold."""
    trimmed = literal_text(literal).rstrip(" ")
    prefix = trimmed[:3]
    if not trimmed or not trimmed.isascii():
        return None
    variants = [""]
    for char in prefix:
        options = [char.lower(), char.upper()] if mode == "ci" and char.lower() != char.upper() else [char]
        variants = [v + _like_literal(o) for v in variants for o in options]
    likes = []
    for variant in variants:
        like = exp.Like(this=column.copy(), expression=exp.Literal.string(variant + "%"))
        if "\\" in variant:
            like = exp.Escape(this=like, expression=exp.Literal.string("\\"))
        likes.append(like)
    prefilter = likes[0]
    for like in likes[1:]:
        prefilter = exp.Or(this=prefilter, expression=like)
    if len(likes) > 1:
        prefilter = exp.Paren(this=prefilter)
    check = exp.EQ(this=_fold(column, mode, rc), expression=_fold(literal, mode, rc))
    return set_type(exp.Paren(this=exp.And(this=prefilter, expression=check)), "bit")


def _compare(node, rc):
    a, b = node.this, node.expression
    qa, qb = _quantified_query(a), _quantified_query(b)
    kinds = [_projection_kind(qa) if qa is not None else _kind(a), _projection_kind(qb) if qb is not None
             else _kind(b)]
    if not _text_operands(kinds):
        if rc.write and _unknown_operands([a, b], kinds) and qa is None and qb is None:
            rc.refuse("R19", node=node)
        return None
    if qa is None and qb is None and _untyped_text(node, [a, b], kinds, rc):
        return None
    if isinstance(node, (exp.GT, exp.GTE, exp.LT, exp.LTE)) and _linguistic_order([a, b], rc):
        return None
    mode = _mode([a, b], rc)
    if mode is None:
        _note_off(rc, "T02")
        return None
    if str_literal(a) and str_literal(b) and isinstance(node, (exp.EQ, exp.NEQ)):
        ta, tb = literal_text(a), literal_text(b)
        if ta.isascii() and tb.isascii():
            equal = _fold_text(ta, mode) == _fold_text(tb, mode)
            truth = equal if isinstance(node, exp.EQ) else not equal
            _record(rc)
            return set_type(exp.EQ(this=exp.Literal.number(1), expression=exp.Literal.number(1 if truth else 0)),
                            "bit")
    # an all-blank literal on Oracle folds to ' ' and meets the blank guard of the other side, so ``col = ''`` keeps
    # the all-blank values and stays UNKNOWN for a NULL col (also under NOT: the SCHEMAS-24 form RTRIM(col) IS NULL
    # AND col IS NOT NULL made NOT (col = '') true for a NULL)
    column, literal = (a, b) if str_literal(b) and not str_literal(a) else (b, a) if str_literal(a) else (None, None)
    if isinstance(node, exp.EQ) and isinstance(column, exp.Column) and rc.column(column) is not None \
            and _index_context(node):
        new = _index_form(column, literal, mode, rc)
        if new is not None:
            _record(rc)
            return new
    order = isinstance(node, (exp.GT, exp.GTE, exp.LT, exp.LTE))
    for side, query in ((a, qa), (b, qb)):
        if query is not None:
            _fold_projection(query, mode, rc, order)
        else:
            node.set("this" if side is a else "expression", _fold(side, mode, rc, order))
    if not str_literal(a) and not str_literal(b):
        rc.warn("W03", rule="T02")
    _record(rc)
    return None


def _in(node, rc):
    subject = node.this
    query = node.args.get("query")
    if query is not None:
        inner = query.this if isinstance(query, exp.Subquery) else query
        kinds = [_kind(subject), _projection_kind(inner)]
    else:
        inner = None
        kinds = [_kind(subject)] + [_merge_kinds([_kind(e) for e in node.expressions])]
    if not _text_operands(kinds):
        if rc.write and kinds[0] == "unknown" and kinds[1] in ("unknown", "null"):
            rc.refuse("R19", node=node)
        return None
    if inner is None and _untyped_text(node, [subject] + list(node.expressions),
                                       [_kind(subject)] + [_kind(e) for e in node.expressions], rc):
        return None
    mode = _mode([subject] + list(node.expressions), rc)
    if mode is None:
        _note_off(rc, "T02")
        return None
    node.set("this", _fold(subject, mode, rc))
    if inner is not None:
        _fold_projection(inner, mode, rc)
        rc.warn("W03", rule="T02")
    else:
        node.set("expressions", [e.copy() if isinstance(e, exp.Null) else _fold(e, mode, rc)
                                 for e in node.expressions])
    _record(rc)
    return None


def _between(node, rc):
    parts = [node.this, node.args.get("low"), node.args.get("high")]
    kinds = [_kind(p) for p in parts]
    if not _text_operands(kinds):
        if rc.write and _unknown_operands(parts, kinds):
            rc.refuse("R19", node=node)
        return None
    if _untyped_text(node, parts, kinds, rc) or _linguistic_order(parts, rc):
        return None
    mode = _mode(parts, rc)
    if mode is None:
        _note_off(rc, "T02")
        return None
    for key in ("this", "low", "high"):
        value = node.args.get(key)
        if not isinstance(value, exp.Null):
            node.set(key, _fold(value, mode, rc, order=True))
    if not any(str_literal(p) for p in parts):
        rc.warn("W03", rule="T02")
    _record(rc)
    return None


def _nullif(node, rc):
    a, b = node.this, node.expression
    kinds = [_kind(a), _kind(b)]
    if not _text_operands(kinds) or _untyped_text(node, [a, b], kinds, rc):
        return None
    mode = _mode([a, b], rc)
    if mode is None:
        _note_off(rc, "T02")
        return None
    test = exp.EQ(this=_fold(a, mode, rc), expression=_fold(b, mode, rc))
    new = exp.Case(ifs=[exp.If(this=test, true=exp.Null())], default=a.copy())
    _record(rc)
    return set_type(new, _type_copy(a, "nvarchar(4000)"))


def _simple_case(node, rc):
    subject = node.this
    if subject is None:
        return None
    values = [i.this for i in node.args.get("ifs") or ()]
    kinds = [_kind(subject), _merge_kinds([_kind(v) for v in values])]
    if not _text_operands(kinds) or _untyped_text(node, [subject] + values,
                                                   [_kind(subject)] + [_kind(v) for v in values], rc):
        return None
    mode = _mode([subject] + values, rc)
    if mode is None:
        _note_off(rc, "T02")
        return None
    node.set("this", _fold(subject, mode, rc))
    for branch in node.args.get("ifs") or ():
        if not isinstance(branch.this, exp.Null):
            branch.set("this", _fold(branch.this, mode, rc))
    _record(rc)
    return None


def _count_distinct(node, rc):
    distinct = node.this
    if not isinstance(distinct, exp.Distinct) or len(distinct.expressions) != 1:
        return None
    value = distinct.expressions[0]
    if _kind(value) != "text" or str_literal(value):
        return None
    mode = _mode([value], rc)
    if mode is None:
        _note_off(rc, "T02")
        return None
    distinct.set("expressions", [_fold(value, mode, rc)])
    rc.warn("W03", rule="T02")
    if rc.oracle:
        rc.warn("W01", rule="T02")  # '' is NULL on Oracle: SQL Server counts it as one more distinct value
    _record(rc)
    return None


def _null_safe(node, rc):
    """``a IS [NOT] DISTINCT FROM b`` of text: both sides folded as for ``=``. Oracle 19c has no IS DISTINCT FROM:
    ``DECODE(a, b, 1, 0) = 1`` (IS NOT DISTINCT FROM) / ``= 0`` (DECODE treats two NULLs as equal), also for the
    operands of the other types."""
    a, b = node.this, node.expression
    kinds = [_kind(a), _kind(b)]
    if _text_operands(kinds):
        if _untyped_text(node, [a, b], kinds, rc):
            return None
        mode = _mode([a, b], rc)
        if mode is None:
            _note_off(rc, "T02")
            return None
        folded = [e.copy() if isinstance(e, exp.Null) else _fold(e, mode, rc) for e in (a, b)]
        if not str_literal(a) and not str_literal(b):
            rc.warn("W03", rule="T02")
        _record(rc)
        if not rc.oracle:
            node.set("this", folded[0])
            node.set("expression", folded[1])
            return None
        a, b = folded
    elif not rc.oracle:
        return None
    same = isinstance(node, exp.NullSafeEQ)
    decode = _func("DECODE", a, b, exp.Literal.number(1), exp.Literal.number(0))
    return set_type(exp.EQ(this=decode, expression=exp.Literal.number(1 if same else 0)), "bit")


def _guard_compare(node, rc):
    """``_guard_untyped`` over the operands of the T02 node ``node`` (see ``t02_compare``); a side that is an ANY / ALL
    or IN subquery counts by the kind of its projection."""
    extra = []
    if isinstance(node, COMPARISONS + NULL_SAFE + (exp.Nullif,)):
        operands = []
        for side in (node.this, node.expression):
            query = _quantified_query(side)
            if query is not None:
                extra.append(_projection_kind(query))
            else:
                operands.append(side)
    elif isinstance(node, exp.In):
        if isinstance(node.parent, exp.Pivot):
            return False
        operands = [node.this] + list(node.expressions)
        query = node.args.get("query")
        if query is not None:
            extra.append(_projection_kind(query.this if isinstance(query, exp.Subquery) else query))
    elif isinstance(node, exp.Between):
        operands = [node.this, node.args.get("low"), node.args.get("high")]
    elif isinstance(node, exp.Case):
        if node.this is None:
            return False
        operands = [node.this] + [i.this for i in node.args.get("ifs") or ()]
    elif isinstance(node, exp.Count):
        distinct = node.this
        if not isinstance(distinct, exp.Distinct) or len(distinct.expressions) != 1:
            return False
        operands = list(distinct.expressions)
    else:
        return False
    return _guard_untyped(operands, rc, extra)


def t02_compare(node, rc):
    """T02: SQL Server text rules for text comparisons (``=``, ``<>``, ``<``, ``>``, IS [NOT] DISTINCT FROM, IN,
    BETWEEN, ANY/ALL, simple CASE, NULLIF, COUNT(DISTINCT)): both sides ``UPPER(RTRIM(..))``; ``column = 'literal'``
    in WHERE / ON keeps the index (prefix LIKE filter). In Write this is M08; an untyped comparison is refused there
    (R19). An operand without a T-SQL type next to text is refused in both modes."""
    if _shim(node) or _assignment(node):
        return None
    _guard_compare(node, rc)
    if isinstance(node, COMPARISONS):
        return _compare(node, rc)
    if isinstance(node, NULL_SAFE):
        return _null_safe(node, rc)
    if isinstance(node, exp.In):
        if isinstance(node.parent, exp.Pivot):
            return None  # the FOR .. IN list of a PIVOT names columns: Q18 folds it with the source
        return _in(node, rc)
    if isinstance(node, exp.Between):
        return _between(node, rc)
    if isinstance(node, exp.Nullif):
        return _nullif(node, rc)
    if isinstance(node, exp.Case):
        return _simple_case(node, rc)
    if isinstance(node, exp.Count):
        return _count_distinct(node, rc)
    return None


# -- T01 LIKE patterns (port of query_likeconv.py) -----------------------------------------------------------------

REGEX_META = frozenset("\\.^$|?*+()[]{}")


class _BadPattern(Exception):
    """R27: an empty [] set or an escape character at the end of the pattern."""


def like_tokens(pattern, escape=None):
    """Tokens of a T-SQL LIKE pattern: ("any",), ("one",), ("lit", char), ("set", negated, items) with items a char
    or a (low, high) range; None for an unclosed '[' (SQL Server: it never matches)."""
    tokens, i, n = [], 0, len(pattern)
    while i < n:
        char = pattern[i]
        if escape is not None and char == escape:
            if i + 1 >= n:
                raise _BadPattern("escape character at the end")
            tokens.append(("lit", pattern[i + 1]))
            i += 2
            continue
        if char == "%":
            tokens.append(("any",))
        elif char == "_":
            tokens.append(("one",))
        elif char == "[":
            close = pattern.find("]", i + 1)
            if close < 0:
                return None
            body = pattern[i + 1:close]
            if body == "":
                raise _BadPattern("empty [] set")
            negated = body.startswith("^") and len(body) > 1
            if negated:
                body = body[1:]
            items, k = [], 0
            while k < len(body):
                if k + 2 < len(body) and body[k + 1] == "-":
                    items.append((body[k], body[k + 2]))
                    k += 3
                else:
                    items.append(body[k])
                    k += 1
            if not negated and len(items) == 1 and isinstance(items[0], str):
                tokens.append(("lit", items[0]))
            else:
                tokens.append(("set", negated, items))
            i = close + 1
            continue
        else:
            tokens.append(("lit", char))
        i += 1
    return tokens


def like_simple(tokens):
    return all(t[0] != "set" for t in tokens)


def like_has_range(tokens):
    return any(t[0] == "set" and any(isinstance(item, tuple) for item in t[2]) for t in tokens)


def like_has_letters(tokens):
    for token in tokens:
        chars = [token[1]] if token[0] == "lit" else []
        if token[0] == "set":
            for item in token[2]:
                chars.extend(item if isinstance(item, tuple) else [item])
        if any(c.lower() != c.upper() for c in chars):
            return True
    return False


def like_text(tokens):
    """The LIKE pattern of simple tokens with '\\' as the escape of % _ and \\."""
    out = []
    for token in tokens:
        if token[0] == "any":
            out.append("%")
        elif token[0] == "one":
            out.append("_")
        else:
            out.append(_like_literal(token[1]))
    return "".join(out)


def _regex_set(negated, items, target):
    chars = [("r", item) if isinstance(item, tuple) else ("c", item) for item in items]
    first = [c for c in chars if c == ("c", "]")]
    last = [c for c in chars if c == ("c", "-")]
    middle = [c for c in chars if c not in first and c not in last]
    body = ""
    for kind, value in first + middle + last:
        if kind == "r":
            body += value[0] + "-" + value[1]
        elif value == "\\" and target == "postgres":
            body += "\\\\"
        else:
            body += value
    if body.startswith("^") and not negated:
        body = body[1:] + "^" if len(body) > 1 else "\\^"
    return "[" + ("^" if negated else "") + body + "]"


def like_regex(tokens, target, pad=False):
    """The anchored regular expression of LIKE tokens; ``pad`` adds `` *`` before ``$`` (a varchar match expression
    ignores its trailing blanks)."""
    out = ["^"]
    for token in tokens:
        if token[0] == "any":
            out.append(".*")
        elif token[0] == "one":
            out.append(".")
        elif token[0] == "lit":
            out.append("\\" + token[1] if token[1] in REGEX_META else token[1])
        else:
            out.append(_regex_set(token[1], token[2], target))
    if pad:
        out.append(" *")
    out.append("$")
    return "".join(out)


def _const_text(node):
    """The text of a pattern made of string literals (also concatenated, as V01 inlines ``'%' + @p``), else None."""
    if isinstance(node, exp.Paren):
        return _const_text(node.this)
    text = literal_text(node)
    if text is not None:
        return text
    if isinstance(node, (exp.DPipe, exp.Add)):
        a, b = _const_text(node.this), _const_text(node.expression)
        return a + b if a is not None and b is not None else None
    if isinstance(node, exp.Concat) and node.expressions:
        parts = [_const_text(e) for e in node.expressions]
        return "".join(parts) if all(p is not None for p in parts) else None
    return None


def _pads(node):
    dtype = tsql_type(node)
    return dtype is not None and dtype.this in PAD_TYPES and not node.meta_get("tsql_national")


def _like_parts(node):
    """(Like node, escape literal node or None) of a Like / Escape node, or (None, None)."""
    if isinstance(node, exp.Escape) and isinstance(node.this, exp.Like):
        return node.this, node.expression
    if isinstance(node, exp.Like) and not isinstance(node.parent, exp.Escape):
        return node, None
    return None, None


def _negate(new, like):
    return exp.Not(this=new) if like.args.get("negate") else new


def _upper_pattern(text):
    return exp.Literal.string(text.upper()) if text.isascii() else exp.Upper(this=exp.Literal.string(text))


def _known_test(subject, test, rc):
    """A predicate that is UNKNOWN when ``subject`` is NULL, as the LIKE it replaces (SQL Server: NULL LIKE p is
    UNKNOWN, so NOT keeps the row out too), else ``test``: Oracle ``NVL2(subject, <1 or 0>, NULL) = 1`` (``test`` is a
    number expression there: 1 matches), PostgreSQL ``CASE WHEN NOT subject IS NULL THEN <test> END``."""
    if rc.oracle:
        return exp.EQ(this=_func("NVL2", subject.copy(), test, exp.Null()), expression=exp.Literal.number(1))
    return exp.Paren(this=exp.Case(ifs=[exp.If(this=exp.Not(this=exp.Is(this=subject.copy(), expression=exp.Null())),
                                               true=test)]))


def _never_matches(subject, like, rc):
    """A LIKE that never matches a value (an unclosed ``[``; on Oracle an empty pattern on an nvarchar value): FALSE
    for a value, UNKNOWN for NULL (``_known_test``); NOT LIKE: TRUE for a value."""
    never = exp.Literal.number(0) if rc.oracle else exp.Boolean(this=False)
    return _negate(_known_test(subject, never, rc), like)


def _simple_like(subject, text, tokens, like, ci, pad, rc):
    """LIKE with simple tokens (no sets), or None when the regex form is needed (padding before ``_`` or a blank).
    An empty pattern on a varchar / char value matches '' and every all-blank value (SQL Server ignores the trailing
    blanks of the match expression): ``RTRIM(x) LIKE ''``; Oracle (where '' is NULL and LIKE '' never matches):
    ``NVL2(x, NVL2(RTRIM(x), 0, 1), NULL) = 1``. On Oracle an empty pattern on an nvarchar value (trailing blanks
    count) matches no value (the '' rows are NULL there: W01). Each form is UNKNOWN for a NULL value, as the LIKE
    (``_known_test``): NOT LIKE '' and NOT (x LIKE '') keep the NULL rows out."""
    last = tokens[-1] if tokens else None
    value = subject.copy()
    if last is None and rc.oracle and not pad:
        return _never_matches(subject, like, rc)
    if pad and last is None:
        if rc.oracle:
            blank = _func("NVL2", _func("RTRIM", subject.copy()), exp.Literal.number(0), exp.Literal.number(1))
            return _negate(_known_test(subject, blank, rc), like)
        return _negate(exp.Like(this=_rtrim(value, rc), expression=exp.Literal.string("")), like)
    if pad and last is not None and last[0] == "lit" and last[1] != " ":
        value = _rtrim(value, rc)  # Oracle: an all-blank value stays non-NULL, so NOT LIKE keeps it
    elif pad and last is not None and last[0] != "any":
        return None
    pattern = like_text(tokens)
    if ci:
        value = exp.Upper(this=value)
    pattern_node = _upper_pattern(pattern) if ci else exp.Literal.string(pattern)
    new = exp.Like(this=value, expression=pattern_node)
    if "\\" in pattern:
        new = exp.Escape(this=new, expression=exp.Literal.string("\\"))
    return _negate(new, like)


def _regex_like(subject, tokens, like, ci, pad, rc):
    pattern = exp.Literal.string(like_regex(tokens, rc.target, pad))
    if rc.oracle:
        new = exp.RegexpLike(this=subject.copy(), expression=pattern,
                             flag=exp.Literal.string(("i" if ci else "c") + "n"))
    elif ci:
        new = exp.RegexpILike(this=subject.copy(), expression=pattern)
    else:
        new = exp.RegexpLike(this=subject.copy(), expression=pattern)
    return _negate(new, like)


def _fold_like(like, rc):
    """``UPPER(x) LIKE UPPER(p)`` (T02 without a pattern conversion: a non-literal pattern, or T01 disabled)."""
    pattern = like.expression
    text = _const_text(pattern)
    new_pattern = _upper_pattern(text) if text is not None else exp.Upper(this=pattern.copy())
    return exp.Like(this=exp.Upper(this=like.this.copy()), expression=new_pattern, negate=like.args.get("negate"))


def t01_like(node, rc):
    """T01: T-SQL LIKE patterns (``[abc]``, ``[a-z]``, ``[^a]``, ``[%]``, ``[_]``, ``[[]``, ESCAPE) on targets whose
    LIKE has no sets: LIKE with ``ESCAPE '\\'`` or a regular expression (Oracle ``REGEXP_LIKE(x, '^..$', 'cn')``,
    PostgreSQL ``x ~ '^..$'``); with T02 case-insensitive. R27, W05."""
    if _shim(node):
        return None
    like, escape_node = _like_parts(node)
    if like is None:
        return None
    subject = like.this
    escape = literal_text(escape_node) if escape_node is not None else None
    text = _const_text(like.expression)
    mode = _mode([subject, like.expression], rc)
    kinds = [_kind(subject), _kind(like.expression)]
    if text is None or (escape_node is not None and (escape is None or len(escape) != 1)):
        rc.warn("W05", rule="T01", text=WARNING_VARIANTS["W05_column"])
        if mode == "ci" and _text_operands(kinds):
            _record(rc)
            new = _fold_like(like, rc)
            return exp.Escape(this=new, expression=escape_node.copy()) if escape_node is not None else new
        return None
    try:
        tokens = like_tokens(text, escape)
    except _BadPattern:
        rc.refuse("R27", node=node)
        return None
    if tokens is None:
        return set_type(_never_matches(subject, like, rc), "bit")
    if mode is None and _text_operands(kinds):
        _note_off(rc, "T01")
    if like_has_range(tokens):
        rc.warn("W05", rule="T01")
    ci = mode == "ci" and like_has_letters(tokens)
    pad = mode is not None and _pads(subject)
    if like_simple(tokens):
        last = tokens[-1] if tokens else None
        unchanged = like_text(tokens) == text and escape is None and "\\" not in text and not ci \
            and not (pad and (last is None or last[0] != "any")) and not (last is None and rc.oracle)
        if unchanged:
            return None
        new = _simple_like(subject, text, tokens, like, ci, pad, rc)
        if new is None:
            new = _regex_like(subject, tokens, like, ci, pad, rc)
    else:
        new = _regex_like(subject, tokens, like, ci, pad, rc)
    if ci:
        _record(rc)
    return set_type(new, "bit")


def t02_like(node, rc):
    """T02 for LIKE when T01 is disabled: ``UPPER(x) LIKE UPPER(p)`` (no pattern conversion)."""
    if rc.enabled("T01") or _shim(node):
        return None
    like, escape_node = _like_parts(node)
    if like is None or node.meta_get("tsql_t02"):
        return None
    if _mode([like.this, like.expression], rc) != "ci" or not _text_operands([_kind(like.this),
                                                                            _kind(like.expression)]):
        return None
    new = _fold_like(like, rc)
    new.meta["tsql_t02"] = True
    if escape_node is not None:
        new = exp.Escape(this=new, expression=escape_node.copy())
        new.meta["tsql_t02"] = True
    _record(rc)
    return set_type(new, "bit")


# -- registration --------------------------------------------------------------------------------------------------

QUERY_RULES = [
    Rule("Q05", q05_branch_order, name="TOP in a UNION branch"),
    Rule("Q07", q07_source_types, name="column types of APPLY sources"),
    Rule("Q20", q20_information_schema, name="INFORMATION_SCHEMA views"),
    Rule("Q21", q21_sys_views, name="sys catalog views"),
    Rule("Q22", q22_metadata_functions, name="metadata functions"),
    Rule("Q15", q15_window_clause, targets=("oracle",), name="named WINDOW"),
    Rule("Q16", q16_with_rollup, name="WITH ROLLUP / CUBE"),
    Rule("Q17", q17_grouping_id, targets=("postgres",), name="GROUPING_ID"),
    Rule("Q06", q06_order_by_select_null, targets=("oracle",), name="ORDER BY (SELECT NULL)"),
    Rule("Q13", q13_percentile_over, name="PERCENTILE .. OVER"),
    Rule("Q14", q14_ignore_nulls, targets=("postgres",), name="IGNORE NULLS"),
    Rule("Q18", q18_pivot, name="PIVOT"),
    Rule("Q19", q19_unpivot, name="UNPIVOT"),
    Rule("Q10", q10_recursive_cte, name="recursive CTE"),
    Rule("Q12", q12_set_precedence, name="INTERSECT precedence"),
    Rule("Q11", q11_except, targets=("oracle",), name="EXCEPT as MINUS"),
    Rule("Q02", q02_top_percent, name="TOP PERCENT"),
    Rule("Q03", q03_top_ties, name="TOP WITH TIES"),
    Rule("Q04", q04_top_expression, name="TOP / OFFSET / FETCH expressions"),
    Rule("Q05", q05_union_branch_top, targets=("oracle",), name="TOP in a UNION branch"),
    Rule("Q09", q09_derived_columns, targets=("oracle",), name="derived-table column list"),
    Rule("Q08", q08_values_table, targets=("oracle",), name="VALUES table"),
    Rule("Q07", q07_apply, targets=("oracle",), name="CROSS / OUTER APPLY"),
    Rule("Q01", q01_star_without_from, name="SELECT * without FROM"),
    Rule("Q01", q01_from_dual, targets=("oracle",), name="FROM DUAL"),
]

def x09_national_results(root, rc):
    """X09 of the conversion owner on the Oracle results of the final text step (``tsql_expr.x09_national_results``;
    imported here so that the two modules stay independent at import)."""
    from . import tsql_expr
    return tsql_expr.x09_national_results(root, rc)


TEXT_RULES = [
    Rule("X09", x09_national_results, targets=("oracle",), name="national results"),
    Rule("T05", t05_merged_groups, name="merged text groups"),
    Rule("T03", t03_set_operation_order, name="text ORDER BY of a set operation"),
    Rule("T06", t06_collate, nodes=(exp.Collate,), name="COLLATE"),
    Rule("T02", t02_compare,
         nodes=COMPARISONS + NULL_SAFE + (exp.In, exp.Between, exp.Nullif, exp.Case, exp.Count),
         name="SQL Server text rules"),
    Rule("T01", t01_like, nodes=(exp.Like, exp.Escape), name="LIKE patterns"),
    Rule("T02", t02_like, nodes=(exp.Like, exp.Escape), name="SQL Server text rules"),
    Rule("T03", t03_uuid_order, nodes=UUID_ORDER_NODES, name="uniqueidentifier order"),
    Rule("T03", t03_order, nodes=(exp.Ordered,), name="text ORDER BY"),
    Rule("T04", t04_min_max, nodes=(exp.Min, exp.Max), name="MIN / MAX of text"),
]

GENERATOR_ORACLE = {}
GENERATOR_POSTGRES = {}
GENERATOR_METHODS = {
    ("oracle", "lateral_sql"): _oracle_lateral,
    ("oracle", "set_operation"): _oracle_set_operation,
}
