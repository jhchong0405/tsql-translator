"""Shared contract of the T-SQL translator (``tsql.py`` and the ``tsql_*.py`` rule modules).

This module holds what every rule module needs and nothing that changes per rule: the API data classes
(re-exported by ``tsql``), the refusal and warning texts, the ``Rule`` registration record, the ``RuleContext``
that the pipeline hands to every rule, and the T-SQL type helpers. It imports sqlglot and the standard library
only; ``tsql.py`` imports it only when the sqlglot version guard passes.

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
from dataclasses import dataclass, field
from typing import Callable

from sqlglot import exp

TARGETS = ("oracle", "postgres")
MODES = ("read", "write")

# -- refusals and warnings ---------------------------------------------------------------------------

REFUSALS = {
    "R01": "Only one statement runs per run (DECLARE/SET of constants and GO lines before it are allowed).",
    "R02": "GO with a repeat count is not supported.",
    "R03": "Control flow is not supported: only one query or one write (with DECLARE/SET of constants before it) "
           "runs.",
    "R04": "EXEC, sp_ procedures and dynamic SQL are not supported: there is no stored procedure translation.",
    "R05": "Temporary tables and table variables are not supported: use a CTE or a derived table.",
    "R06": "The value of {var} would come from an undefined row: add TOP 1 .. ORDER BY or an aggregate.",
    "R07": "SET {option} OFF is not supported.",
    "R08": "SET LANGUAGE '{language}' is not supported: names are always English. Only us_english and British are "
           "accepted.",
    "R09": "Write mode runs one statement. Session settings are not supported.",
    "R10": "Write mode commits one statement itself. Remove BEGIN TRAN / COMMIT / ROLLBACK / SAVE TRAN.",
    "R11": "Four-part names are not supported: write database.schema.table.",
    "R12": "PostgreSQL reads only the current database: remove the database name or connect to that database.",
    "R13": "Table {table} exists under several owners ({owners}) and has no synonym: write OWNER.{table}, or "
           "LINK.OWNER.{table}.",
    "R14": "Oracle has no empty binary value (an empty RAW is NULL).",
    "R15": "TOP .. WITH TIES needs ORDER BY.",
    "R16": "UPDATE/DELETE/INSERT/MERGE TOP (n) changes an arbitrary set of n rows on SQL Server. Use a WHERE on the "
           "key, or a CTE with SELECT TOP (n) .. ORDER BY <unique key>.",
    "R17": "The ORDER BY of TOP does not end with a unique key: SQL Server picks arbitrary rows among ties. Add the "
           "key to the ORDER BY.",
    "R18": "The join matches several source rows for one target row. SQL Server picks an arbitrary row. Join on a "
           "unique key or aggregate the source.",
    "R19": "The column types are unknown, so the rows to change cannot be matched as SQL Server matches them. Pass "
           "the schema of the target (its column types), or write the statement in the target SQL.",
    "R20": "Oracle returns only new values, and only from single-row INSERT VALUES, UPDATE and DELETE. Remove OUTPUT "
           "and run a SELECT after the change.",
    "R21": "NEXT VALUE FOR .. OVER (ORDER BY ..) is not supported.",
    "R22": "These need the same session as the INSERT. Use OUTPUT inserted.<id>, or a SELECT after the change.",
    "R23": "@@ variables are not supported. Read the affected row count from the database driver.",
    "R24": "This statement is not supported by the translator.",
    "R25": "This T-SQL construct is not supported by the translator: {detail}.",
    "R26": "This recursive CTE has more than one recursive part. Combine them into one recursive SELECT and run "
           "again.",
    "R27": "This LIKE pattern has an empty [] set or ends with the escape character. Change the pattern.",
    "R28": "Write the PIVOT source as a derived table with an explicit column list.",
    "R29": "List the columns in the APPLY subquery instead of SELECT *.",
    "R30": "This collation has no equivalent on Oracle/PostgreSQL. Remove COLLATE.",
    "R31": "FOR XML is supported only as STUFF((SELECT ',' + col .. FOR XML PATH('')), 1, 1, ''). Use STRING_AGG.",
    "R32": "This SQL Server catalog view is not available. Use INFORMATION_SCHEMA.",
    "R33": "OBJECT_ID needs a literal name, for example OBJECT_ID('dbo.orders').",
    "R34": "CHECKSUM is a SQL Server hash. Use HASHBYTES('SHA2_256', ..) or compare the columns.",
    "R35": "RAND with a seed cannot give the SQL Server numbers here. Use RAND() without a seed.",
    "R36": "FORMAT with culture '{culture}' is not supported; use FORMAT without a culture, or CONVERT with a style.",
    "R37": "PATINDEX needs a literal pattern here. Write the pattern as a string literal.",
    "R38": "QUOTENAME needs a literal quote character.",
    "R39": "CONVERT style 130/131 (Hijri) is not supported.",
    "R40": "TRY_PARSE/PARSE with culture '{culture}' is not supported; use TRY_CONVERT(type, x, style).",
    "R41": "TIME arithmetic is not supported on Oracle; convert to datetime2 first.",
    "R42": "datetimeoffset offsets cannot be kept on PostgreSQL; the value is shown in the session time zone (instant "
           "is correct).",
    "R43": "Operand type clash: datetime2 is incompatible with int. Use DATEADD(day, n, column).",
    "R44": "Column {column} is an Oracle LONG column: it can only be selected, not filtered, sorted, grouped or "
           "passed to a function.",
    "R45": "Column {column} is an Oracle spatial column with no T-SQL type.",
    "R46": "Column {column} is a PostgreSQL jsonb column: a write into it cannot give the SQL Server result.",
    "R47": "TRUNCATE would not reset the identity on Oracle in one statement. Use DELETE, or write it in Oracle SQL.",
    "R48": "Read runs a query only. Switch to Write for INSERT, UPDATE, DELETE, MERGE or DDL.",
    "R49": "T-SQL syntax error at line {line}, column {col}: {detail}.",
    "R50": "Conversion failed when converting date and/or time from character string: '{text}'.",
    "R51": "The statement is too deeply nested or its translation is too long.",
}

# Second texts of the refusals that have two; a caller picks one with message=.
REFUSAL_VARIANTS = {
    "R06_write": "In Write, variables take constants only.",
    "R07_ANSI_NULLS": "SET ANSI_NULLS OFF is not supported: write IS NULL / IS NOT NULL.",
    "R07_CONCAT_NULL_YIELDS_NULL": "SET CONCAT_NULL_YIELDS_NULL OFF is not supported: wrap the operands in "
                                   "ISNULL(x, '').",
    "R20_merge": "MERGE .. OUTPUT is not supported.",
    "R36_pattern": "This FORMAT pattern is not supported. Use N, F, D, C, P, X or a #,##0.00 pattern.",
    "R49_variable": "Must declare the scalar variable {var}.",
    "R46_odoo": "Column {column} holds Odoo JSON data: change it in Odoo.",
}

WARNINGS = {
    "W01": "Oracle stores empty text as NULL. Empty text shows as NULL, and a write of '' stores NULL.",
    "W02": "Text comparisons are case-sensitive and see trailing spaces (SQL Server text rules are off).",
    "W03": "SQL Server text rules: these comparisons cannot use an index (measured 2x to 117x slower on 200,000 "
           "rows); a merged group shows MIN() of its values.",
    "W04": "Hints were removed: {hints}. MAXRECURSION has no equivalent (Oracle stops a cycle with ORA-32044; "
           "PostgreSQL runs until the time-out).",
    "W05": "LIKE ranges follow code-point order ('[a-f]' does not match 'é').",
    "W06": "'..23:59:59.999' keeps its value; SQL Server datetime rounds it to the next day.",
    "W07": "Metadata functions and INFORMATION_SCHEMA return the target's own names (schema, user, data types, "
           "version).",
    "W08": "GETDATE() reads the database host clock (Oracle SYSTIMESTAMP) / LOCALTIMESTAMP in the session time zone "
           "(PostgreSQL).",
    "W09": "PostgreSQL keeps microseconds: the 7th fraction digit is lost.",
    "W10": "Text with AM/PM, offsets or non-English month names does not convert (NULL or an error).",
    "W11": "ISNUMERIC: currency symbols other than $ and tab characters are not modelled.",
    "W12": "Company-dependent values of company {company}; NULL where Odoo uses the default value (ir_default).",
    "W13": "Translated values in language {lang}.",
    "W14": "Oracle commits DDL and TRUNCATE at once: this cannot be rolled back.",
    "W15": "Unique keys on this database are case- and space-sensitive: 'A' and 'a' are two keys here (SQL Server "
           "refuses the second).",
    "W16": "LISTAGG output is limited to 4,000 bytes (ORA-01489).",
    "W17": "ORDER BY a CLOB uses its first 4,000 characters.",
    "W19": "Column types are unknown: type rules are off for {tables}.",
    "W20": "A name over 63 bytes is cut by PostgreSQL.",
    "W22": "FOR XML PATH('') keeps the &amp; &lt; &gt; entities, as SQL Server. Use STRING_AGG for plain text.",
    "W23": "RAND() gives one value per query through a scalar subquery; Oracle does not guarantee it.",
    "W24": "CHAR/ASCII above 127 use code page 1252 and can differ.",
    "W25": "MIN/MAX of text: punctuation order can differ from SQL Server.",
    "W26": "The value shows in the session time zone; the instant is correct.",
    "W27": "SQLGlot: {message}",
    "W28": "N'..' holds characters that a database character set of this statement ({charset}) may not store: the N "
           "is kept, but a client that sends the statement text in the database character set can still turn "
           "such a character into '?'. Next to a VARCHAR2 or CHAR value in CASE, COALESCE or UNION, Oracle raises "
           "ORA-12704.",
    "W29": "These SET options were removed: {options}. On SQL Server they change messages, statistics, plans and "
           "limits only, except ANSI_WARNINGS OFF (with ARITHABORT OFF), where a divide by zero or an overflow gives "
           "NULL; here it raises an error.",
    "W30": "{names}: the statement does not read the value, so the target does not compute it. SQL Server computes it "
           "at the assignment and stops there on its error (an overflow, a conversion error, or a subquery with more "
           "than one row); remove the variable, or read it.",
}

WARNING_VARIANTS = {
    "W05_column": "A LIKE pattern from a column runs with the target LIKE: [ ] sets are not supported there.",
    "W08_postgres": "GETDATE() and the other clock functions read the clock in the time zone of the PostgreSQL session "
                    "(LOCALTIMESTAMP): set the session time zone of the SQL Server host (for example SET TIME ZONE "
                    "'UTC').",
    "W08_session_utc": "The session runs in UTC, so GETDATE() and the other clock functions read the clock in UTC: the "
                       "times are UTC.",
    "W20_quote": "A double quote in an Oracle name is replaced by '.",
    "W01_computed": "Oracle stores empty text as NULL: {column} is not a stored column, so where it is '' on SQL "
                    "Server it is NULL here, and the comparison with '' does not find that row.",
    "W01_untyped": "Oracle stores empty text as NULL: {column} is a column of a table that is not in the schema, "
                   "so where it is '' on SQL Server it is NULL here, and the comparison with '' does not find that "
                   "row.",
}


def _format(text, fmt):
    if not fmt:
        return text
    try:
        return text.format(**fmt)
    except (KeyError, IndexError, ValueError):
        return text


# -- API data classes -----------------------------------------------------------

@dataclass(frozen=True)
class Options:
    text_rules: bool = True        # C1; ignored in Write (always True)
    lang: str = "en_US"            # O01 (Odoo profile)
    company: int = 1               # O02 (Odoo profile)
    nchar_keep: bool = False       # L04: keep N'..' on Oracle, also a text that fits the character set (the user)
    # T03, T04 on PostgreSQL: the ICU collations that the target database has. A caller passes the names that it read
    # from pg_catalog.pg_collation (() when not known: the rules then use the form without ICU). The default (both
    # names) is the test engines and the documented form, for callers that do not read the target.
    icu_collations: tuple = ("en-US-x-icu", "und-x-icu")
    # L04 on Oracle: the NLS_CHARACTERSET of the home database (a caller passes it, "unknown" when it cannot read
    # it: then only ASCII fits; None: not given, no check, as for a Unicode database). N'..' is kept for a text with
    # a character that this character set, or the unknown character set of a database link of the statement, cannot
    # store (W28).
    charset: str = None
    # None (default) or "odoo": the Odoo profile reads the Odoo flags of a PostgreSQL catalogue document (the O rules,
    # W12, W13); without it these flags are ignored (tsql_schema.for_profile).
    profile: str = None
    # W08 on PostgreSQL: True when the caller runs the statement in a session whose time zone is UTC; W08 then has
    # the text W08_session_utc instead of the advice to set the session time zone. It changes no SQL.
    session_utc: bool = False


@dataclass(frozen=True)
class Context:
    target: str                    # "oracle" | "postgres"
    mode: str                      # "read" | "write"
    schema: object = None          # tsql_schema.TsqlSchema | None, from tsql_schema.build(document)
    options: Options = field(default_factory=Options)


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
    translator: str                # "tsql-translator 0.2.0; sqlglot 30.23.0; schema <12 hex of the signature>"
    elapsed_ms: int
    schema_signature: str | None = None

    def to_dict(self):
        """The body of /api/sql/translate, without the HTTP status."""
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

    def refusal(self):
        return Refusal(self.id, self.message, self.line, self.col)


# -- rule registration -------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Rule:
    """One translation rule, as a rule module registers it in one of its lists.

    ``id``      the spec id ("X01", "D02", "Q02", "T02", "O01", "M06", "K03"); the pipeline records it in
                ``Translation.rules`` when the rule changes the tree, and skips the rule when the id is in
                ``_disabled``.
    ``fn``      ``fn(node, rc) -> exp.Expr | None``: a replacement node, or None (no change; or an in-place change
                with ``rc.applied(id)``).
    ``nodes``   expression classes the rule wants. The pipeline walks the statement once per step, deepest node
                first (``reversed(list(tree.dfs()))``), and calls the rule for each node of these classes. Empty:
                the rule is called once per step with the statement root (return a new root or None).
    ``targets`` the target dialects where the rule applies ("oracle", "postgres").
    ``modes``   "read", "write" or both.
    ``types``   True when the rule needs column types: without a typed schema (W19) the pipeline skips it.
    ``name``    short name for the "applied rules" list of the screen.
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
    ``datefirst`` 7, ``language``, ``quoted_identifier``, ``rowcount``), ``disabled`` (the negative-control ids) and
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
        self.session = {"dateformat": "mdy", "datefirst": 7, "language": "us_english",
                        "quoted_identifier": True, "rowcount": None}
        self.root = None
        self.rules = []
        self.notes = {}
        self.causes = {}  # warning id -> the causes that raised it (warn, drop_cause)
        self.returning = None
        self.data = {}
        self.untyped_tables = []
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

    def refuse(self, rid, message=None, node=None, **fmt):
        """Stop the translation with refusal ``rid`` (raises RefuseError), unless ``rid`` is in ``_disabled``.
        ``node`` gives the line and column when sqlglot kept them (the line in the whole text: the pipeline keeps the
        first line of the batch of the statement in ``data["line_offset"]``)."""
        if rid in self.disabled:
            return
        if message is None:
            message = _format(REFUSALS.get(rid, rid), fmt)
        line, col = node_position(node)
        if line is not None:
            line += self.data.get("line_offset", 0)
        raise self.refusal_at(rid, message, line, col)

    def refusal_at(self, rid, message, line=None, col=None):
        """The RefuseError of refusal ``rid`` at ``line``, ``col`` of the edited batches (the line with the offset of
        its batch), with the position in the user's text (``source_position``): every refusal with a position is
        made here. ``message`` is the text, or a function of the source (line, col) that gives it."""
        line, col = self.source_position(line, col)
        return RefuseError(rid, message(line, col) if callable(message) else message, line, col)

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
        (``set_type_owner``; this reader is "rule"), the same answer that ``tsql_expr.sql_type`` and ``owner_type``
        give, or the pipeline type when no owner is registered."""
        owner = TYPE_OWNER
        return tsql_type(node) if owner is None else owner(node, self, "rule")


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


def walk(root, rules, rc):
    """Apply ``rules`` to ``root`` as one pipeline step; returns the (possibly new) root.

    Whole-statement rules (empty ``nodes``) run first, in list order. Then the node rules run on a snapshot of the
    nodes, deepest first; for each node every wanting rule of a matching class runs in list order, each on the
    node that the previous rule returned. A node that takes the place of a written value keeps the pending entry of
    that value (``settle_write``: the rule that decides the value finds it on the new node), its slot mark (the
    final check of the assignment targets, ``tsql_expr.final_slots``) and the real mark of a folded real variable
    (``tsql_v01_real``: the lowered PostgreSQL CAST AS DOUBLE PRECISION of the value stays the real value)."""
    active = [r for r in rules if r.wants(rc)]
    if not active:
        return root
    for rule in [r for r in active if not r.nodes]:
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
            new = rule.fn(current, rc)
            if new is None or new is current:
                continue
            if current is root:
                root = new
            else:
                current.replace(new)
            for key in ("tsql_assign_pending", "tsql_slot", "tsql_v01_real"):
                mark = current.meta_get(key)
                if mark is not None and new.meta_get(key) is None:
                    new.meta[key] = mark
            if type(new) is not type(current):
                order = _wanting(wanting, type(new), node_rules)
                k = bisect.bisect_right(order, position)
            current = new
            rc.applied(rule.id)
        rc.root = root
    return root


def _wanting(wanting, cls, node_rules):
    """The positions in ``node_rules`` of the rules that want a node of class ``cls``, once per class and walk."""
    order = wanting.get(cls)
    if order is None:
        order = wanting[cls] = [i for i, rule in enumerate(node_rules) if issubclass(cls, rule.nodes)]
    return order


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


FAST_WALKS = {"bfs": _bfs, "dfs": _dfs, "walk": _walk, "find_all": _find_all}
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

    They replace ``bfs``, ``dfs``, ``walk`` and ``find_all`` of ``exp.Expression`` only while a scope is open: nested
    and concurrent scopes share one installation (a count under a lock): the first one saves the four functions that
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
    try:
        yield
    finally:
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


def tsql_type(node):
    """``node.type`` when it is a known type, else None."""
    dtype = getattr(node, "type", None) if node is not None else None
    if dtype is None or dtype.this in (T.UNKNOWN, T.NULL):
        return None
    return dtype


TYPE_OWNER = None
TYPE_READERS = ("rule", "sql")
_ACTIVE = threading.local()


def active_context():
    """The RuleContext of the translation that runs in this thread (the newest one made here), or None when it is
    gone: a weak reference, so a finished translation and its tree are not kept."""
    ref = getattr(_ACTIVE, "context", None)
    return ref() if ref is not None else None


def set_type_owner(owner):
    """Register the one owner of the T-SQL type of a node,
    ``owner(node, rc, reader) -> exp.DataType | None``. ``reader`` names the asking reader (``TYPE_READERS``):
    "rule" for ``RuleContext.type_of``, "sql" for a call ``tsql_expr.sql_type(node)`` or ``owner_type(node)``;
    ``rc`` is the RuleContext, or None when the reader has none. Every reader gets the same answer.
    ``tsql_expr`` registers ``tsql_expr.sql_type`` at import (this module cannot import it). Returns the owner that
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
    return tsql_type(node) if owner is None else owner(node, None, "sql")


def type_in(node, kinds):
    dtype = tsql_type(node)
    return dtype is not None and dtype.this in kinds


def is_text(node):
    return type_in(node, TEXT_TYPES) or str_literal(node)


def is_int(node):
    return type_in(node, INT_TYPES)


def is_decimal(node):
    return type_in(node, DECIMAL_TYPES)


def is_float(node):
    return type_in(node, FLOAT_TYPES)


def is_numeric(node):
    return type_in(node, NUMERIC_TYPES)


def is_date(node):
    return type_in(node, DATE_TYPES)


def is_bit(node):
    return type_in(node, BIT_TYPES)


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


_BUILT_TYPES = {}
BUILT_TYPES_MAX = 4096  # a long-running caller translates for a long time: the texts of new lengths stop being kept here


def build_type(text):
    """``exp.DataType`` of a T-SQL type text ("decimal(12,2)", "nvarchar(max)"): a new copy of the type that was
    parsed the first time (a parse costs about 50 us, and the typing of a guarded chain of 8 links asks for about
    370 types). "real" is FLOAT(24), as the parser gives it in a statement (SQLGlot builds the text "real" as FLOAT
    without a size, which is float(53)): a catalogue column declared real keeps the type real."""
    if not isinstance(text, str):
        return exp.DataType.build(text, dialect="tsql")
    built = _BUILT_TYPES.get(text)
    if built is None:
        built = exp.DataType.build("float(24)" if text.strip().lower() == "real" else text, dialect="tsql")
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
    conversion point left to it (``tsql_expr.assign_conversion`` records it in ``rc.data["write_pending"]`` and marks
    the value and the literal in its parentheses with ``tsql_assign_pending``). ``tsql_expr.final_write_check``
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
    final check of the assignment targets, ``tsql_expr.final_slots``)."""
    slot = old.meta_get("tsql_slot")
    if slot is not None and new is not old and new.meta_get("tsql_slot") is None:
        new.meta["tsql_slot"] = slot
    return new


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


def tsql_name(node):
    """The T-SQL function name the TsqlX parser kept on an Anonymous node ("GETDATE"), else None."""
    if isinstance(node, exp.Anonymous):
        return (node.meta.get("tsql") if node.meta else None) or (node.name or "").upper()
    return None
