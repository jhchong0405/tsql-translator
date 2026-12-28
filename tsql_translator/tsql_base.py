"""Shared contract of the T-SQL translator (``tsql.py`` and the ``tsql_*.py`` rule modules).

This module holds what every rule module needs and nothing that changes per rule: the API data classes
(re-exported by ``tsql``), the refusal and warning texts, the ``Rule`` registration record, the ``RuleContext``
that the pipeline hands to every rule, and the T-SQL type helpers. It imports sqlglot, the standard library and
the modules without sqlglot (``_contract``, ``tsql_codes``, ``tsql_facts``) only; ``tsql.py`` imports it only when the
sqlglot version guard passes.

How a rule module plugs in (the full interface is in the docstring of ``Rule`` and ``RuleContext``):

* A rule is a function ``fn(node, rc) -> exp.Expr | None``. ``node`` is a node of one of the classes in
  ``Rule.nodes`` (deepest node first), or the statement root when ``Rule.nodes`` is empty. Return a new node to
  replace ``node`` (the pipeline replaces it and records the rule id), or None for "no change". A rule may also
  change ``node`` in place and call ``rc.applied(rule_id)``.
* It reads types with ``rc.type_of(node)`` (an ``exp.DataType`` in T-SQL terms, or None) and catalogue facts with
  ``rc.column(column_node)`` / ``rc.table(table_node)`` (``tsql_schema.ColumnInfo`` / ``TableInfo``, or None).
* It refuses with ``rc.refuse("R16", node=node)`` (raises ``RefuseError``; the message comes from REFUSALS, or
  pass ``message=``). A refusal id in the negative-control set ``_disabled`` makes ``refuse`` return instead.
* It adds a warning with ``rc.warn("W03", rule="T02")`` (text from WARNINGS; ``text=`` or ``**fmt`` for the
  placeholders). Warnings are deduplicated by id.
* ``_disabled`` skips a rule whose id is in the set: the pipeline does not call it (no code needed in the rule).
"""

import bisect
import collections
import contextlib
import re
import threading
import weakref
from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable

from sqlglot import exp

from ._contract import MAX_BYTES, MODES, Options
from .tsql_codes import REFUSALS, REFUSAL_VARIANTS, WARNINGS, WARNING_VARIANTS  # noqa: F401
from .tsql_facts import INTS, MONEYS

TARGETS = ("oracle", "postgres")


def _format(text, fmt):
    if not fmt:
        return text
    try:
        return text.format(**fmt)
    except (KeyError, IndexError, ValueError):
        return text


# -- API data classes -----------------------------------------------------------

@dataclass(frozen=True)
class Context:
    target: str                    # "oracle" | "postgres"
    mode: str                      # "read" | "write"
    schema: object = None          # tsql_schema.TsqlSchema | None, from tsql_schema.build(document)
    options: Options = field(default_factory=Options)

    def __post_init__(self):
        if self.options is not None and not isinstance(self.options, Options):
            raise ValueError("options must be an Options, not %r" % (self.options,))


@dataclass(frozen=True)
class Note:
    id: str
    text: str
    rule: str | None = None

    def to_dict(self):
        return {"id": self.id, "text": self.text, "rule": self.rule}


@dataclass(frozen=True)
class Refusal:
    id: str
    message: str
    line: int | None = None
    col: int | None = None

    def to_dict(self):
        return {"id": self.id, "message": self.message, "line": self.line, "col": self.col}


@dataclass
class Translation:
    ok: bool
    sql: str | None                # one target statement, pretty-printed: exactly what runs
    keyword: str | None            # first word of sql
    source_keyword: str | None     # first word of the T-SQL statement after reduction
    rules: list                    # rule ids that changed the tree, in order
    warnings: list                 # [Note]
    refusal: Refusal | None
    returning: list | None         # M04 Oracle out-bind columns [{name, type}]
    schema_state: str              # "loaded" | "partial" | "missing" | "failed"
    translator: str                # "tsql-translator 0.3.0; sqlglot 30.23.0; schema <12 hex of the signature>"
    elapsed_ms: int
    schema_signature: str | None = None

    def to_dict(self):
        """The translation as a dict of JSON values, for a program that sends it on."""
        out = {"ok": self.ok, "sql": self.sql, "keyword": self.keyword, "source_keyword": self.source_keyword,
               "rules": list(self.rules), "warnings": [n.to_dict() for n in self.warnings],
               "returning": self.returning,
               "schema": {"state": self.schema_state, "signature": self.schema_signature},
               "translator": self.translator, "elapsed_ms": self.elapsed_ms}
        if not self.ok:
            out["refused"] = self.refusal.to_dict() if self.refusal else None
        return out


class RefuseError(Exception):
    """Raised by ``RuleContext.refuse`` and by the pipeline; ``tsql.translate`` turns it into a Refusal."""

    def __init__(self, rid, message, line=None, col=None):
        super().__init__("%s: %s" % (rid, message))
        self.id = rid
        self.message = message
        self.line = line
        self.col = col

    def __reduce__(self):
        return type(self), (self.id, self.message, self.line, self.col)

    def refusal(self):
        return Refusal(self.id, self.message, self.line, self.col)


# -- rule registration -------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Rule:
    """One translation rule, as a rule module registers it in one of its lists.

    ``id``      the rule id of docs/rules.md ("X01", "D02", "Q02", "T02", "O01", "M06", "K03"); the pipeline records it
                in ``Translation.rules`` when the rule changes the tree, and skips the rule when the id is in
                ``_disabled``.
    ``fn``      ``fn(node, rc) -> exp.Expr | None``: a replacement node, or None (no change; or an in-place change
                with ``rc.applied(id)``).
    ``nodes``   expression classes the rule wants. The pipeline walks the statement once per step, deepest node
                first (``reversed(list(tree.dfs()))``), and calls the rule for each node of these classes. Empty:
                the rule is called once per step with the statement root (return a new root or None).
    ``targets`` the target dialects where the rule applies ("oracle", "postgres").
    ``modes``   "read", "write" or both.
    ``types``   True when the rule needs column types: without a typed schema (W19) the pipeline skips it.
    ``name``    short name of the rule for a list of the applied rules (docs/rules.md).

    The interface of a rule module (steps P2 to P15: see ``tsql.py``):

    * ``tsql_rules.py`` imports the module once and joins its lists (``LITERAL_RULES``, ``EXPR_RULES``, ``QUERY_RULES``,
      ``TEXT_RULES``, ``ORDER_RULES``, ``WRITE_RULES``, ``PREPASS_RULES``) and its generator tables. A new rule changes
      only the list of its module.
    * Within one step the lists of the modules run in the order of ``tsql_rules.py`` and, for one node, the rules run
      in list order, each on the node that the previous rule returned.
    * A rule that returns a node gets its id in ``Translation.rules``; a rule that changes ``node`` in place calls
      ``rc.applied(rule_id)`` itself.
    * Types: ``rc.type_of(node)`` gives the T-SQL type (``exp.DataType``) or None; ``tsql_types.kind_of``,
      ``tsql_types.sql_type``, ``tsql_base.precision_scale`` and ``text_length`` read it. Catalogue facts:
      ``rc.column(column_node)`` -> ``tsql_schema.ColumnInfo``, ``rc.table(table_node)`` -> ``tsql_schema.TableInfo``.
    * New nodes: type them with ``tsql_base.set_type(node, "decimal(12,2)")`` (the pipeline types untyped nodes again
      after P10 from the catalogue; a set type stays). Names that a rule creates (ROWID, dual, NEXTVAL, rid_) are
      written as made; ``tsql_base.raw(node)`` protects a copied user node from the rename pass.
    * Refuse: ``rc.refuse("R35", node=node)`` raises (message from ``tsql_base.REFUSALS``, placeholders as keyword
      arguments, or ``message=`` from ``REFUSAL_VARIANTS``). It returns without raising when the id is in the
      negative-control set ``_disabled``, so write ``rc.refuse(...); return None``.
    * Warn: ``rc.warn("W23", rule="X23")`` (text from ``tsql_base.WARNINGS``, or ``text=`` from ``WARNING_VARIANTS``).
    * Generator: ``GENERATOR_ORACLE`` / ``GENERATOR_POSTGRES`` map an expression class to ``fn(generator, node) ->
      str`` (added to the TRANSFORMS of ``tsql_dialects.OracleX`` / ``PostgresX``); ``GENERATOR_METHODS`` maps
      ``(target, method)`` for ``lateral_sql``, ``set_operation``, ``merge_sql``, ``delete_sql``, ``datatype_sql`` to
      ``fn(generator, node, base) -> str`` (``base(node)`` runs the SQLGlot method). ``tsql_rules.py`` raises at
      import when two modules register the same key.
    * Pre-pass (P2): ``fn(text, tokens, rc) -> [(start, end, new_text)]``, edits on raw character spans of one GO
      batch (``end`` exclusive), applied after the core rewrites. ``tokens`` come from
      ``tsql_dialects.TsqlX().tokenize(text)`` (inclusive ``start`` / ``end`` offsets; a string or a comment is one
      token or no token). An edit may add a fourth item, the parts of ``new_text`` that copy the text
      (``[(offset in new_text, offset in text, length)]``), so that a refusal inside the copy reports its source
      position. Use it only for a form that SQLGlot cannot parse (for example ``DELETE .. OUTPUT .. WHERE``).
    """
    id: str
    fn: Callable
    nodes: tuple = ()
    targets: tuple = TARGETS
    modes: tuple = MODES
    types: bool = False
    name: str = ""

    def wants(self, rc):
        return rc.target in self.targets and rc.mode in self.modes and (not self.types or rc.typed) \
            and self.id not in rc.disabled


class RuleContext:
    """What a rule sees. One instance per ``translate()`` call (not shared between threads).

    Read-only for rules: ``target``, ``mode``, ``options``, ``schema`` (``tsql_schema.TsqlSchema`` or None),
    ``typed`` (True when the statement was typed from the catalogue), ``text_rules`` (the effective SQL Server text
    rules switch: always True in Write), ``session`` (batch settings consumed by B02: ``dateformat`` "mdy",
    ``datefirst`` 7, ``language``, ``rowcount``), ``disabled`` (the negative-control ids) and
    ``root`` (the current statement). Rules may keep their own data in ``rc.data[rule_id]``. The newest instance of a
    thread is the translation that runs there (``active_context``: the type owner keeps its per-translation memo in
    ``rc.data`` and reads the catalogue of a reader that has no RuleContext).
    """

    def __init__(self, target, mode, options, schema, disabled=frozenset()):
        self.target = target
        self.mode = mode
        self.options = options
        self.schema = schema
        self.disabled = frozenset(disabled)
        self.text_rules = True if mode == "write" else bool(options.text_rules)
        self.typed = False
        self.session = {"dateformat": "mdy", "datefirst": 7, "language": "us_english", "rowcount": None}
        self.root = None
        self.rules = []
        self.notes = {}
        self.causes = {}  # warning id -> the causes that raised it (warn, drop_cause)
        self.returning = None
        self.data = {}
        self.untyped_tables = []
        _GROWTH.statement = 0
        _ACTIVE.context = weakref.ref(self)

    @property
    def oracle(self):
        return self.target == "oracle"

    @property
    def postgres(self):
        return self.target == "postgres"

    @property
    def write(self):
        return self.mode == "write"

    # -- outcomes

    def applied(self, rid):
        """Record that rule ``rid`` changed the tree (kept once, in first-use order)."""
        if rid not in self.rules:
            self.rules.append(rid)

    def warn(self, wid, rule=None, text=None, cause=None, **fmt):
        """Add warning ``wid`` (once per id; the first text stays). ``text`` replaces the table text; ``fmt`` fills its
        placeholders. Every call keeps its ``cause`` (default: the rule id), so that a later rule can withdraw one
        cause with ``drop_cause`` while another cause still stands."""
        self.causes.setdefault(wid, set()).add(cause or rule or "-")
        if wid in self.notes:
            return
        if text is None:
            text = _format(WARNINGS.get(wid, wid), fmt)
        self.notes[wid] = Note(wid, text, rule)

    def drop_cause(self, wid, cause):
        """Withdraw one cause of warning ``wid``; the warning goes when no cause is left."""
        causes = self.causes.get(wid)
        if not causes or cause not in causes:
            return
        causes.discard(cause)
        if not causes:
            self.notes.pop(wid, None)

    def refuse(self, rid, message=None, node=None, line=None, col=None, **fmt):
        """Stop the translation with refusal ``rid`` (raises RefuseError), unless ``rid`` is in ``_disabled``.
        ``line`` and ``col`` give the position of a token in the edited batches; without them ``node`` gives the line
        and column when sqlglot kept them (the line in the whole text: the pipeline keeps the first line of the batch
        of the statement in ``data["line_offset"]``)."""
        if rid in self.disabled:
            return
        if message is None:
            message = _format(REFUSALS.get(rid, rid), fmt)
        if line is None:
            line, col = node_position(node)
            if line is not None:
                line += self.data.get("line_offset", 0)
        raise self.refusal_at(rid, message, line, col)

    def refusal_at(self, rid, message, line=None, col=None):
        """The RefuseError of refusal ``rid`` at ``line``, ``col`` of the edited batches (the line with the offset of
        its batch), with the position in the user's text (``source_position``): every refusal with a position is
        made here."""
        line, col = self.source_position(line, col)
        return RefuseError(rid, message, line, col)

    def source_position(self, line, col):
        """(line, col) in the user's text of a position in the edited batches: after the pre-pass every position is
        in the edited text of its batch, and ``data["position_map"]`` maps it back through the edits (B09 joins
        lines, B11 and K06 move text, ...); before it (no map yet) the position is the user's own."""
        mapper = self.data.get("position_map")
        if mapper is None or line is None:
            return line, col
        return mapper(line, col, self.data.get("line_offset"))

    def enabled(self, rid):
        return rid not in self.disabled

    # -- catalogue

    def column(self, node):
        """``tsql_schema.ColumnInfo`` of a column node, or None (unknown column, derived column, no schema)."""
        if self.schema is None or not isinstance(node, exp.Column):
            return None
        key = node.meta_get("tsql_col")
        return self.schema.side.get(key) if key else None

    def table(self, node):
        """``tsql_schema.TableInfo`` of a table node (as resolved by the pipeline at P7), or None."""
        if self.schema is None or not isinstance(node, exp.Table):
            return None
        key = node.meta_get("tsql_table")
        return self.schema.side.get(key) if key else None

    def type_of(self, node):
        """The T-SQL type of ``node`` (``exp.DataType``) or None when unknown: the answer of the one type owner
        (``set_type_owner``), the same answer that ``tsql_types.sql_type`` and ``owner_type`` give, or
        the pipeline type when no owner is registered."""
        owner = TYPE_OWNER
        return tsql_type(node) if owner is None else owner(node, self)


USER_NODE = "tsql_user"  # a node of the user's text: its line and column are in the user's batch (``mark_user``)


def mark_user(statement):
    """Mark the nodes of a statement that the parser read from the user's text (P3). A node that the translator
    parses from its own text (a type text such as ``DECIMAL(2)``, a template) has the line and column of that text,
    which ``node_position`` must not report."""
    for item in statement.walk():
        if item.meta_get("line") is not None:
            item.meta[USER_NODE] = True
    return statement


def node_position(node):
    """(line, col) that sqlglot kept on the first node of the user's text (``mark_user``) in the subtree of ``node``,
    else (None, None)."""
    if node is None:
        return None, None
    if not isinstance(node, exp.Expr):
        return None, None
    for item in node.walk():
        if item.meta_get(USER_NODE) and item.meta_get("line") is not None:
            return item.meta_get("line"), item.meta_get("col")
    return None, None


CARRIED = ("tsql_assign_pending", "tsql_slot", "tsql_v01_real")
L01_DUE = "tsql_l01_due"


def carry(old, new, keys=CARRIED):
    for key in keys:
        mark = old.meta_get(key)
        if mark is not None and new is not old and new.meta_get(key) is None:
            new.meta[key] = mark
    return new


def walk(root, rules, rc):
    """Apply ``rules`` to ``root`` as one pipeline step; returns the (possibly new) root.

    Whole-statement rules (empty ``nodes``) run first, in list order. Then the node rules run on a snapshot of the
    nodes, deepest first; for each node every wanting rule of a matching class runs in list order, each on the
    node that the previous rule returned. A node that takes the place of a written value keeps the pending entry of
    that value (``settle_write``: the rule that decides the value finds it on the new node), its slot mark (the
    final check of the assignment targets, ``tsql_final.final_slots``) and the real mark of a folded real variable
    (``tsql_v01_real``: the lowered PostgreSQL CAST AS DOUBLE PRECISION of the value stays the real value)."""
    active = [r for r in rules if r.wants(rc)]
    if not active:
        return root
    for rule in [r for r in active if not r.nodes]:
        refuse_grown(root)
        rc.root = root
        new = rule.fn(root, rc)
        if new is not None and new is not root:
            root = new
            rc.applied(rule.id)
    rc.root = root
    node_rules = [r for r in active if r.nodes]
    if not node_rules:
        return root
    wanting = {}
    try:
        for node in reversed(list(root.dfs())):
            current = node
            order = _wanting(wanting, type(current), node_rules)
            k = 0
            while k < len(order):
                position = order[k]
                k += 1
                rule = node_rules[position]
                if current is not root and current.parent is None:
                    break  # removed from the tree by an earlier rule
                refuse_grown(root)
                _GROWTH.rule = 0
                new = rule.fn(current, rc)
                if new is None or new is current:
                    continue
                if current is root:
                    root = new
                else:
                    current.replace(new)
                carry(current, new)
                if type(new) is not type(current):
                    order = _wanting(wanting, type(new), node_rules)
                    k = bisect.bisect_right(order, position)
                current = new
                rc.applied(rule.id)
            rc.root = root
    finally:
        _GROWTH.rule = None
    return root


def _wanting(wanting, cls, node_rules):
    """The positions in ``node_rules`` of the rules that want a node of class ``cls``, once per class and walk."""
    order = wanting.get(cls)
    if order is None:
        order = wanting[cls] = [i for i, rule in enumerate(node_rules) if issubclass(cls, rule.nodes)]
    return order


GROWTH_LIMIT = MAX_BYTES * 6 // 5
RULE_GROWTH_LIMIT = 2 * GROWTH_LIMIT
OWN_SIZES = ((exp.Dot, 1), (exp.Binary, 3), (exp.Paren, 2), (exp.Case, 8), (exp.If, 10), (exp.Anonymous, 2),
             (exp.Cast, 0), (exp.TsOrDsToDate, 0), (exp.TimeStrToTime, 0), (exp.Func, 5), (exp.DataType, 3),
             (exp.Null, 4), (exp.Not, 4), (exp.Between, 13), (exp.Select, 7))
NAMED = (exp.Identifier, exp.Literal, exp.Var, exp.National, exp.Anonymous)
_OWN_SIZES = {}


class _Growth(threading.local):
    scopes = 0
    statement = 0
    rule = None


_GROWTH = _Growth()


def _own_size(cls):
    size = next((size for kind, size in OWN_SIZES if issubclass(cls, kind)), 0)
    _OWN_SIZES[cls] = size, issubclass(cls, NAMED), hasattr(cls, "holes")
    return _OWN_SIZES[cls]


def written_size(node, limit=GROWTH_LIMIT):
    total, waiting = 0, [(node, 1)]
    while waiting and total <= limit:
        item, times = waiting.pop()
        cls = type(item)
        size, named, joins = _OWN_SIZES.get(cls) or _own_size(cls)
        if joins:
            size, children = item.holes()
            total += times * size
            waiting.extend((child, times * uses) for child, uses in children if uses)
            continue
        total += times * (size + len(item.name) if named else size)
        for value in item.args.values():
            if isinstance(value, exp.Expr):
                waiting.append((value, times))
            elif type(value) is list:
                waiting.extend((child, times) for child in value if isinstance(child, exp.Expr))
    return total


def refuse_long(size, limit=GROWTH_LIMIT):
    if size > limit:
        raise RefuseError("R51", REFUSALS["R51"])


def refuse_grown(root):
    if _GROWTH.statement > GROWTH_LIMIT:
        _GROWTH.statement = 0
        refuse_long(written_size(root))


class Kept(tuple):
    def __deepcopy__(self, memo):
        return self


def _measured_copy(self):
    if _GROWTH.scopes and not isinstance(self, exp.DataType):
        size = written_size(self)
        refuse_long(size)
        _GROWTH.statement += size
        if _GROWTH.rule is not None:
            _GROWTH.rule += size
            refuse_long(_GROWTH.rule, RULE_GROWTH_LIMIT)
    return deepcopy(self)


# -- tree walks ---------------------------------------------------------------------------------------------------

SQLGLOT_WALKS = {name: exp.Expression.__dict__[name] for name in ("bfs", "dfs", "walk", "find_all")}


def _bfs(self, prune=None):
    queue = collections.deque((self,))
    popleft, append = queue.popleft, queue.append
    while queue:
        node = popleft()
        yield node
        if prune and prune(node):
            continue
        for value in node.args.values():
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, exp.Expr):
                        append(item)
            elif isinstance(value, exp.Expr):
                append(value)


def _dfs(self, prune=None):
    stack = [self]
    pop, append = stack.pop, stack.append
    while stack:
        node = pop()
        yield node
        if prune and prune(node):
            continue
        for value in reversed(node.args.values()):
            if isinstance(value, list):
                for item in reversed(value):
                    if isinstance(item, exp.Expr):
                        append(item)
            elif isinstance(value, exp.Expr):
                append(value)


def _walk(self, bfs=True, prune=None):
    return self.bfs(prune=prune) if bfs else self.dfs(prune=prune)


def _find_all(self, *expression_types, bfs=True):
    if not bfs:
        for node in self.dfs():
            if isinstance(node, expression_types):
                yield node
        return
    queue = collections.deque((self,))
    popleft, append = queue.popleft, queue.append
    while queue:
        node = popleft()
        if isinstance(node, expression_types):
            yield node
        for value in node.args.values():
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, exp.Expr):
                        append(item)
            elif isinstance(value, exp.Expr):
                append(value)


def balanced(operands, links):
    """A balanced tree of ``operands`` in their order. The links between them come from the end of ``links``, the link
    of the first two operands first."""
    if len(operands) == 1:
        return operands[0]
    middle = (len(operands) + 1) // 2
    left = balanced(operands[:middle], links)
    link = links.pop()
    link.set("this", left)
    link.set("expression", balanced(operands[middle:], links))
    return link


FAST_WALKS = {"bfs": _bfs, "dfs": _dfs, "walk": _walk, "find_all": _find_all, "copy": _measured_copy}
_WALKS_LOCK = threading.Lock()
_WALKS_USERS = 0
_WALKS_BEFORE = {}  # the walks of ``exp.Expression`` when the first open scope started


@contextlib.contextmanager
def walks():
    """The fast tree walks for the code inside. A translation walks the whole tree about 126 times (one walk for each
    whole-statement rule and pass), and the generator chain of sqlglot 30.23.0 (``find_all`` over ``walk`` over
    ``bfs`` over ``iter_expressions``, a generator for each node) took about 60 % of the time of a statement of 1,000
    UNION ALL branches. ``FAST_WALKS`` give the same nodes in the same order, read the children when the walk resumes
    after a node (a rule that changes the node it got sees its new children), and keep ``prune``; ``walks_match``
    compares them with the sqlglot walks (``SQLGLOT_WALKS``).

    They replace ``bfs``, ``dfs``, ``walk``, ``find_all`` and ``copy`` (``_measured_copy`` counts the copied text) of
    ``exp.Expression`` only while a scope is open: nested
    and concurrent scopes share one installation (a count under a lock): the first one saves the functions that
    ``exp.Expression`` has at that moment (SQLGlot's, or a function that the host put there), and the last one that
    closes puts them back, also after an exception. ``tsql.translate`` opens one for each translation; a check or a
    tool that calls the rules outside a translation opens its own."""
    global _WALKS_USERS
    with _WALKS_LOCK:
        if _WALKS_USERS == 0:
            _WALKS_BEFORE.update((name, exp.Expression.__dict__[name]) for name in FAST_WALKS)
            for name, fn in FAST_WALKS.items():
                setattr(exp.Expression, name, fn)
        _WALKS_USERS += 1
    _GROWTH.scopes += 1
    try:
        yield
    finally:
        _GROWTH.scopes -= 1
        with _WALKS_LOCK:
            _WALKS_USERS -= 1
            if _WALKS_USERS == 0:
                for name in FAST_WALKS:
                    setattr(exp.Expression, name, _WALKS_BEFORE[name])


def walks_match(tree):
    """True when ``bfs``, ``dfs``, ``walk`` and ``find_all`` of the fast walks give the nodes of ``tree`` in the order
    of the sqlglot walks (with and without a prune)."""
    def prune(node):
        return isinstance(node, (exp.Subquery, exp.Paren))
    pairs = [(lambda f: f(tree), "bfs"), (lambda f: f(tree, prune=prune), "bfs"), (lambda f: f(tree), "dfs"),
             (lambda f: f(tree, prune=prune), "dfs"), (lambda f: f(tree, bfs=False), "walk"),
             (lambda f: f(tree), "walk"), (lambda f: f(tree, exp.Column, exp.Literal), "find_all"),
             (lambda f: f(tree, exp.Select, bfs=False), "find_all")]
    theirs = [[id(n) for n in call(SQLGLOT_WALKS[name])] for call, name in pairs]
    with walks():
        mine = [[id(n) for n in call(getattr(exp.Expression, name))] for call, name in pairs]
    return mine == theirs


# -- T-SQL types -------------------------------------------------------------------------------------------------

T = exp.DataType.Type
INT_TYPES = frozenset({T.INT, T.BIGINT, T.SMALLINT, T.TINYINT, T.UTINYINT})
DECIMAL_TYPES = frozenset({T.DECIMAL, T.MONEY, T.SMALLMONEY})
FLOAT_TYPES = frozenset({T.FLOAT, T.DOUBLE})
NUMERIC_TYPES = INT_TYPES | DECIMAL_TYPES | FLOAT_TYPES
TEXT_TYPES = frozenset({T.VARCHAR, T.NVARCHAR, T.CHAR, T.NCHAR, T.TEXT})
UNICODE_TYPES = frozenset({T.NVARCHAR, T.NCHAR})
DATE_TYPES = frozenset({T.DATE, T.DATETIME, T.DATETIME2, T.SMALLDATETIME, T.TIMESTAMP, T.TIMESTAMPTZ})
TIME_TYPES = frozenset({T.TIME})
BIT_TYPES = frozenset({T.BIT, T.BOOLEAN})
INT_RANGES = {T.INT: INTS["int"], T.BIGINT: INTS["bigint"], T.SMALLINT: INTS["smallint"], T.TINYINT: INTS["tinyint"],
              T.UTINYINT: INTS["tinyint"]}


def _money(value):
    units = int(value * 10000)
    return Decimal("%s%d.%04d" % (("-" if units < 0 else "",) + divmod(abs(units), 10000)))


MONEY_RANGES = {T.MONEY: tuple(map(_money, MONEYS["money"])), T.SMALLMONEY: tuple(map(_money, MONEYS["smallmoney"]))}
# FORMAT cultures (SQL Server 2022 measured): en-US and en-GB in any letter case; without a culture the language of
# the session (us_english en-US, british en-GB); '' and 'invariant' raise Msg 9818 (R36).
CULTURES = {"en-us": "us", "en-gb": "gb"}
LANGUAGE_CULTURE = {"british": "gb"}
FromParts = collections.namedtuple("FromParts", "kind fields precision")
_DAY_FIELDS = ("year", "month", "day")
_CLOCK_FIELDS = ("hour", "min", "sec")
FROM_PARTS = {
    exp.DateFromParts: FromParts("date", _DAY_FIELDS, None),
    exp.TimestampFromParts: FromParts("datetime", _DAY_FIELDS + _CLOCK_FIELDS + ("milli",), None),
    "SMALLDATETIMEFROMPARTS": FromParts("smalldatetime", _DAY_FIELDS + _CLOCK_FIELDS[:2], None),
    "TIMEFROMPARTS": FromParts("time", _CLOCK_FIELDS + ("fraction",), 4),
    "DATETIME2FROMPARTS": FromParts("datetime2", _DAY_FIELDS + _CLOCK_FIELDS + ("fraction",), 7),
    "DATETIMEOFFSETFROMPARTS": FromParts("datetimeoffset", _DAY_FIELDS + _CLOCK_FIELDS + (
        "fraction", "hour_offset", "minute_offset"), 9)}
COMPARISONS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)
FLIPPED = {exp.EQ: exp.EQ, exp.NEQ: exp.NEQ, exp.GT: exp.LT, exp.GTE: exp.LTE, exp.LT: exp.GT, exp.LTE: exp.GTE}
ARITHMETIC = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)
CASTS = (exp.Cast, exp.TryCast, exp.Convert)
NUMBER_KINDS = ("int", "decimal", "money", "float")
ORACLE = ("oracle",)
POSTGRES = ("postgres",)


def tsql_type(node):
    """``node.type`` when it is a known type, else None."""
    dtype = getattr(node, "type", None) if node is not None else None
    if dtype is None or dtype.this in (T.UNKNOWN, T.NULL):
        return None
    return dtype


TYPE_OWNER = None
_ACTIVE = threading.local()


def active_context():
    """The RuleContext of the translation that runs in this thread (the newest one made here), or None when it is
    gone: a weak reference, so a finished translation and its tree are not kept."""
    ref = getattr(_ACTIVE, "context", None)
    return ref() if ref is not None else None


def set_type_owner(owner):
    """Register the one owner of the T-SQL type of a node, ``owner(node, rc=None) -> exp.DataType | None``; ``rc`` is
    the RuleContext, or None when the caller has none. ``tsql_expr`` registers ``tsql_types.sql_type``
    at import (this module cannot import it). Returns the owner that
    was registered before."""
    global TYPE_OWNER
    before, TYPE_OWNER = TYPE_OWNER, owner
    return before


def owner_type(node):
    """The T-SQL type of ``node`` from the one type owner (``set_type_owner``), for a rule module that cannot import
    ``tsql_expr`` at its own import: ``tsql_query`` and ``tsql_dml`` bind their name ``tsql_type`` to this function,
    so that a T rule, a Q rule and an M rule read the type that ``RuleContext.type_of`` and the X rules read
    (``tsql_type`` itself stays the pipeline type, which the owner starts from)."""
    owner = TYPE_OWNER
    return tsql_type(node) if owner is None else owner(node)


def dtype_text(dtype):
    if dtype is None:
        return "a value of unknown type"
    return re.sub(r"\binteger\b", "int", dtype.sql(dialect="tsql").lower())


def type_params(dtype):
    """The integer parameters of a data type: DECIMAL(12, 2) -> [12, 2]; VARCHAR(MAX) -> ["max"]."""
    out = []
    for param in (dtype.expressions if dtype is not None else ()):
        value = param.this if isinstance(param, exp.DataTypeParam) else param
        text = value.name if isinstance(value, exp.Expr) else str(value)
        if re.fullmatch(r"\d+", text or ""):
            out.append(int(text))
        elif text:
            out.append(text.lower())
    return out


def precision_scale(dtype):
    """T-SQL (precision, scale) of an exact numeric type, or None."""
    if dtype is None:
        return None
    kind = dtype.this
    if kind == T.INT:
        return 10, 0
    if kind == T.BIGINT:
        return 19, 0
    if kind == T.SMALLINT:
        return 5, 0
    if kind in (T.TINYINT, T.UTINYINT):
        return 3, 0
    if kind == T.MONEY:
        return 19, 4
    if kind == T.SMALLMONEY:
        return 10, 4
    if kind == T.DECIMAL:
        params = [p for p in type_params(dtype) if isinstance(p, int)]
        if len(params) >= 2:
            return params[0], params[1]
        if len(params) == 1:
            return params[0], 0
        return 18, 0
    return None


def text_length(dtype):
    """Declared length of a text type (int), "max", or None when none was declared."""
    params = type_params(dtype)
    return params[0] if params else None


def text_limit(unicode):
    return 4000 if unicode else 8000


def text_literal_type(text, unicode):
    """The T-SQL type of a text literal: varchar(n) or nvarchar(n), a max type for one over 8,000 characters (4,000 with
    N'..')."""
    size = max(text_units(text), 1)
    return "%s(%s)" % ("nvarchar" if unicode else "varchar", size if size <= text_limit(unicode) else "max")


_BUILT_TYPES = {}
BUILT_TYPES_MAX = 4096  # a long-running caller translates for a long time: the texts of new lengths stop being kept here


def build_type(text):
    """``exp.DataType`` of a T-SQL type text ("decimal(12,2)", "nvarchar(max)"): a new copy of the type that was
    parsed the first time (a parse costs about 50 us, and the typing of a guarded chain of 8 links asks for about
    370 types). "real" is FLOAT(24), as the parser gives it in a statement (SQLGlot builds the text "real" as FLOAT
    without a size, which is float(53)): a catalogue column declared real keeps the type real. "ntext" is TEXT with
    the mark ``tsql_national`` (SQLGlot has one type for text and ntext)."""
    if not isinstance(text, str):
        return exp.DataType.build(text, dialect="tsql")
    built = _BUILT_TYPES.get(text)
    if built is None:
        built = exp.DataType.build("float(24)" if text.strip().lower() == "real" else text, dialect="tsql")
        if text.strip().lower() == "ntext":
            built.meta["tsql_national"] = True
        if len(_BUILT_TYPES) < BUILT_TYPES_MAX:
            _BUILT_TYPES[text] = built
    return built.copy()


def set_type(node, dtype):
    """Give ``node`` a T-SQL type (an ``exp.DataType`` or a type text); returns the node. The pipeline types the
    nodes that have no type after P10 again from the catalogue; a type set here stays."""
    node.type = build_type(dtype) if isinstance(dtype, str) else dtype
    node.meta["tsql_type"] = True
    return node


def settle_write(node, rule, rc):
    """The rule ``rule`` (L01, X06, X15, M02) decided the written value ``node`` that the
    conversion point left to it (``tsql_assign.assign_conversion`` records it in ``rc.data["write_pending"]`` and marks
    the value and the literal in its parentheses with ``tsql_assign_pending``). ``tsql_final.final_write_check``
    refuses a write with an entry that no rule settled: a decision is the record that the named rule ran on that
    value, not a prediction."""
    pending = rc.data.get("write_pending")
    while pending and node is not None:
        number = node.meta_get("tsql_assign_pending")
        if number is not None and pending.get(number, (None,))[0] == rule:
            del pending[number]
        node = node.this if isinstance(node, (exp.Paren, exp.Neg)) else None


def keep_slot(old, new):
    """``new``, the node that takes the place of the written value ``old``, with its slot mark (``tsql_slot``: the
    final check of the assignment targets, ``tsql_final.final_slots``)."""
    return carry(old, new, ("tsql_slot",))


def raw(node):
    """Mark a node that a rule made so that the rename pass (P13) writes it as it is; returns the node."""
    for item in node.walk():
        item.meta["tsql_raw"] = True
    return node


def str_literal(node):
    return (isinstance(node, exp.Literal) and node.is_string) or isinstance(node, exp.National)


def int_literal(node):
    return isinstance(node, exp.Literal) and not node.is_string and bool(re.fullmatch(r"\d+", node.name or ""))


def number_literal(node):
    return isinstance(node, exp.Literal) and not node.is_string


def literal_text(node):
    """The text of a string literal (Literal or National), else None."""
    if isinstance(node, exp.National):
        return node.name
    if isinstance(node, exp.Literal) and node.is_string:
        return node.name
    return None


def text_units(text):
    return len(text) if text.isascii() else len(text.encode("utf-16-le", "surrogatepass")) // 2


def user_function(node):
    return isinstance(node.parent, exp.Dot) and node.arg_key == "expression"


def tsql_name(node):
    """The T-SQL function name the TsqlX parser kept on an Anonymous node ("GETDATE"), else None: also for a
    ``user_function``."""
    if isinstance(node, exp.Anonymous) and not user_function(node):
        return (node.meta.get("tsql") if node.meta else None) or (node.name or "").upper()
    return None


def unparen(node):
    """``node`` without its parentheses; a sign stays (``tsql_nodes._bare`` takes it off too)."""
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def in_int_range(value):
    low, high = INT_RANGES[T.INT]
    return low <= int(value) <= high


def is_assignment(node):
    """True for ``col = value`` of UPDATE / MERGE SET (not a comparison)."""
    return isinstance(node, exp.EQ) and isinstance(node.parent, exp.Update) and node.arg_key == "expressions"


def is_star(item):
    return isinstance(item, exp.Star) or (isinstance(item, exp.Column) and isinstance(item.this, exp.Star))


def fraction_digits(dtype):
    params = [p for p in type_params(dtype) if isinstance(p, int)]
    return params[0] if params else 7


NULL_COLUMN = "tsql_null_column"


def is_untyped_null(node):
    """True for the NULL literal (also in parentheses), not a typed NULL: ISNULL(NULL, b) has the type of b, and
    ISNULL(CAST(NULL AS date), b) and ISNULL(@d, b) of a date variable NULL (V01 writes the typed NULL) are dates."""
    while isinstance(node, exp.Paren):
        node = node.this
    return isinstance(node, exp.Null) and not node.meta_get("tsql_type")


def node_depth(node):
    depth = 0
    while node.parent is not None:
        node, depth = node.parent, depth + 1
    return depth


def is_parser_text_cast(node):
    """True for the CAST(x AS TEXT) that the SQLGlot T-SQL parser puts around the argument of LEN, LEFT and RIGHT
    (S01, S06 drop it; X09 must leave it)."""
    return isinstance(node, exp.Cast) and node.to.this == T.TEXT and node.arg_key == "this" \
        and isinstance(node.parent, (exp.Length, exp.Left, exp.Right))


def _func(name, *args):
    """A target function call written as made (``RTRIM(x)``, ``NLSSORT(x, '..')``)."""
    node = exp.Anonymous(this=name, expressions=list(args))
    node.meta["tsql_raw"] = True
    return node


def is_default(node):
    """True for the keyword DEFAULT as a written value; the name ``[default]`` is a column."""
    return isinstance(node, exp.Var) and node.name.upper() == "DEFAULT"


def unwrap_query(node):
    while isinstance(node, (exp.Subquery, exp.Paren)) and not node.alias and node.this is not None:
        node = node.this
    return node


def is_real(dtype):
    """True for the T-SQL type real (float(1..24))."""
    if dtype is None or dtype.this != T.FLOAT:
        return False
    bits = [p for p in type_params(dtype) if isinstance(p, int)]
    return bool(bits) and bits[0] <= 24


def table_info(rc, table):
    if isinstance(table, exp.Schema):
        table = table.this
    if not isinstance(table, exp.Table):
        return None
    info = rc.table(table)
    if info is None and rc.schema is not None and not rc.schema.failed:
        info = rc.schema.table(table.catalog or None, table.db or None, table.name)
    return info


def format_culture(node, culture, rc):
    if culture is None:
        return LANGUAGE_CULTURE.get(rc.session.get("language"), "us")
    text = literal_text(culture)
    style = CULTURES.get(text.lower()) if text is not None else None
    if style is None:
        rc.refuse("R36", node=node, culture=text if text is not None else culture.sql())
    return style


def insert_columns(insert, info):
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
