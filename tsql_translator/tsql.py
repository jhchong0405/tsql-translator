"""The translator core: translate one T-SQL statement to Oracle 19c or PostgreSQL 16 (the public API is
``tsql_translator.translate``).

``translate(text, ctx)`` gives a ``Translation``: the one target statement that runs (exactly the text the user
sees), the rule ids that changed the tree, the warnings, or the refusal (a refusal id with its message and the
line and column when known). A construct without a proved equal result is refused, never dropped.

Pipeline:

* P2 pre-pass with the tokenizer of ``tsql_dialects.TsqlX`` (never a regex over strings or comments): split at GO
  lines (B01; ``GO n`` R02, other text after GO R49), statements on separate lines without ``;`` (B12), money
  literals (B08), backslash-newline in strings (B09), ``WITH (INDEX = n ..)`` hints (B05), ``OPTION (USE HINT
  (..))`` (B06), ``SET TRANSACTION ISOLATION LEVEL`` and, in Read, the SET options that change no result (B02, W29;
  R24 in Write), compound assignment (B11), ``DELETE FROM t FROM`` (M10), ``ADD CONSTRAINT .. DEFAULT .. FOR``
  (K06), ``QUOTED_IDENTIFIER OFF`` text; ``UPDATE/DELETE/INSERT/MERGE TOP`` is refused here (R16) because SQLGlot
  cannot parse it.
* P3 parse each batch with ``ErrorLevel.RAISE`` (R49 with line and column).
* P4 batch reduction: SET options (B02), USE (B03), comment-only statements (B04), the BEGIN TRAN/COMMIT wrapper
  (B10), DECLARE/SET/``SELECT @v =`` (V01). Exactly one statement must remain (R01); it reads the
  variables, session settings and USE of the statements before it only (a SET or USE after it has no effect, as on
  SQL Server). Hints and OPTION are removed with W04 (B05, B06); N05 ``'alias' = expr``.
* P5 refuse scan of the AST. P6 mode check (R48).
* P7 types: ``qualify`` on a copy of the tree, ``annotate_types``, and the types and catalogue keys go back to the
  user's own nodes (the output keeps the user's shape: no added aliases or expanded stars). Write needs every table
  and column typed (R19); Read goes on without types (W19). N08 expands ``SELECT *`` where a per-column rule
  must apply.
* P8 literal folds, P9 expression rules, P10 query rules, P11 text semantics, P12 write rules: the lists of the rule
  modules (``tsql_base.walk``); the nodes without a type are typed again after P10.
* P13 names (``tsql_names.rename``). P14 generate with ``unsupported_level=ErrorLevel.RAISE`` (R25). P15 output
  checks: Oracle Read ``_statement_checks.oracle_read_check``, PostgreSQL ``_statement_checks.pg_statement``, at
  most 204,800 bytes (R51).

The translation is deterministic: the same (text, target, mode, options, schema signature, PACKAGE_VERSION, sqlglot
version) gives the same ``sql``. ``_disabled`` (rule and refusal ids to skip) is for the negative controls of the checks
only; the public API never sets it. ``translate`` runs the pipeline in
its own Decimal context of ``DECIMAL_PRECISION`` digits, not the context of the caller's thread: a
fold, a range check or an ``abs`` of a constant keeps every digit of a value of up to 400 significant digits.

Version guard: importing this module never fails for a missing or other sqlglot, or for a sqlglot whose import
raises another ImportError (``SQLGLOT_LOAD_ERROR`` keeps its class and text); ``AVAILABLE`` and ``PROBLEM`` say why
the translator is off, ``status()`` reads ``sqlglot.__version__`` again at each call and ``translate()`` raises
``Unavailable`` when the guard fails.

sqlglot logger: only while ``translate()`` runs, a filter on the ``sqlglot`` logger takes the records of the
translating thread into a per-thread list (they never reach the caller's handlers, so the caller's log gets no
statement text), and ``isEnabledFor`` of the logger object lets the warnings of that thread through also when the
caller set a higher level; a message that is not already a refusal becomes warning W27. The records of other threads
pass or stop as before (the level never changes; ``isEnabledFor`` gives them the answer of the method that was in
force before), and the last translation that ends removes both: the caller's logging configuration (handlers,
filters, ``propagate``, level, an ``isEnabledFor`` on the logger object) is not changed.

Shared SQLGlot classes: only while a translation runs are the fast tree walks installed (``tsql_base.walks``), and
only inside ``tsql_owner.instrumented()`` (the checks) the provenance hooks; the first user saves the attributes that
are there at that moment, and the last user that ends puts them back.
"""

import bisect
import collections
import datetime
import itertools
import logging
import re
import struct
import threading
import time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from fractions import Fraction
from decimal import Context as DecimalContext

from . import __version__ as PACKAGE_VERSION

VERSION = "1"  # the engine text of 0.1.0 ("tsql 1"), kept for programs that read it; PACKAGE_VERSION names the release
PROFILES = (None, "odoo")
SQLGLOT_VERSION = "30.23.0"
MAX_BYTES = 200 * 1024
DECIMAL_PRECISION = 400

SQLGLOT_LOAD_ERROR = None
try:
    import sqlglot
except ImportError as exc:  # the translator is off
    sqlglot = None
    if not (isinstance(exc, ModuleNotFoundError) and exc.name == "sqlglot"):
        SQLGLOT_LOAD_ERROR = "%s: %s" % (type(exc).__name__, " ".join(str(exc).split())[:200])

log = logging.getLogger("tsql")


def sqlglot_found():
    return getattr(sqlglot, "__version__", None) if sqlglot is not None else None


def problem():
    """None when the translator can run, else the reason (names the sqlglot version found, or the error of a sqlglot
    that is installed but does not load)."""
    if SQLGLOT_LOAD_ERROR is not None:
        return "sqlglot does not load (%s): the translator needs sqlglot %s" % (SQLGLOT_LOAD_ERROR, SQLGLOT_VERSION)
    found = sqlglot_found()
    if found is None:
        return "sqlglot is not installed: the translator needs sqlglot %s" % SQLGLOT_VERSION
    if found != SQLGLOT_VERSION:
        return "sqlglot %s is installed: the translator needs sqlglot %s" % (found, SQLGLOT_VERSION)
    return None


PROBLEM = problem()
AVAILABLE = PROBLEM is None


class Unavailable(Exception):
    """translate() was called while the version guard fails (sqlglot is missing, does not load, or is another
    version)."""


def status():
    """The state of the version guard: ``available``, ``problem``, the sqlglot version and the translator text."""
    reason = problem()
    return {"available": reason is None, "problem": reason, "sqlglot": sqlglot_found(),
            "translator": "tsql-translator %s; sqlglot %s" % (PACKAGE_VERSION, sqlglot_found())}


if AVAILABLE:
    from sqlglot import exp
    from sqlglot.errors import ErrorLevel, ParseError, TokenError, UnsupportedError
    from sqlglot.optimizer.annotate_types import TypeAnnotator, annotate_types
    from sqlglot.optimizer.qualify import qualify
    from sqlglot.optimizer.scope import traverse_scope
    from sqlglot.schema import ensure_schema
    from sqlglot.tokens import TokenType

    from . import _statement_checks
    from . import tsql_binding
    from . import tsql_dates
    from . import tsql_dialects
    from . import tsql_dml
    from . import tsql_edges
    from . import tsql_expr
    from . import tsql_facts
    from . import tsql_literals
    from . import tsql_names
    from . import tsql_odoo
    from . import tsql_owner
    from . import tsql_query
    from . import tsql_schema
    from .tsql_base import (MODES, REFUSAL_VARIANTS, REFUSALS, TARGETS, Context, Note, Options,  # noqa: F401
                           Refusal, RefuseError, RuleContext, Translation, build_type, int_literal, literal_text,
                           mark_user, node_position, precision_scale, text_length, tsql_type, type_params, walk,
                           walks)

    __all__ = ["translate", "Options", "Context", "Translation", "Refusal", "Note", "VERSION", "PACKAGE_VERSION",
               "status", "AVAILABLE", "PROBLEM", "Unavailable", "write_problem"]

    # -- rule lists in spec order (P8-P12) ------------------------------------------------------------------------

    P8_RULES = tsql_dates.LITERAL_RULES + tsql_literals.LITERAL_RULES + tsql_expr.LITERAL_RULES
    P9_RULES = tsql_expr.EXPR_RULES + tsql_dates.EXPR_RULES + tsql_odoo.EXPR_RULES
    P10_RULES = tsql_query.QUERY_RULES
    P11_RULES = tsql_query.TEXT_RULES
    P12_RULES = tsql_dml.WRITE_RULES
    RULE_MODULES = (tsql_expr, tsql_dates, tsql_query, tsql_odoo, tsql_dml, tsql_literals)
    # optional text rules of the modules for P2 (after the core rewrites of a batch)
    PREPASS_RULES = [rule for module in RULE_MODULES for rule in getattr(module, "PREPASS_RULES", [])]

    def _install_generators():
        seen = {}
        for module in RULE_MODULES:
            for attr, target in (("GENERATOR_ORACLE", "oracle"), ("GENERATOR_POSTGRES", "postgres")):
                mapping = getattr(module, attr, None) or {}
                for cls in mapping:
                    if (target, cls) in seen:
                        raise RuntimeError("generator transform %s/%s is registered by %s and %s"
                                           % (target, cls.__name__, seen[(target, cls)], module.__name__))
                    seen[(target, cls)] = module.__name__
                tsql_dialects.install_transforms(target, mapping)
            methods = getattr(module, "GENERATOR_METHODS", None) or {}
            for key in methods:
                if key in seen:
                    raise RuntimeError("generator method %s is registered by %s and %s"
                                       % (key, seen[key], module.__name__))
                seen[key] = module.__name__
            tsql_dialects.install_methods(methods)

    _install_generators()

    def write_problem():
        """None when the rule lists that a T-SQL Write needs are registered, else the reason. A caller refuses every T-SQL Write while it is
        set; ``translate()`` itself still translates a write (the checks measure the rules)."""
        modules = {"tsql_dates": tsql_dates, "tsql_query": tsql_query, "tsql_dml": tsql_dml}
        missing = []
        for label, path, ids in WRITE_RULE_LISTS:
            module, attr = path.split(".")
            registered = {getattr(rule, "id", None) for rule in getattr(modules[module], attr, None) or ()}
            if not set(ids) <= registered:
                missing.append(label)
        if not missing:
            return None
        return ("T-SQL Write is not available in this build: the %s are not installed yet, so a write could change "
                "other rows than SQL Server. Write it in the target SQL." % ", ".join(missing))

    # -- sqlglot logger capture -----------------------------------------------------------------------------------

    _LOCAL = threading.local()
    _SQLGLOT_LOG = logging.getLogger("sqlglot")

    class _Capture(logging.Filter):
        """The capture of SQLGlot warnings while a translation runs. A record of a thread that translates goes to the
        list of that thread and nowhere else. The ``sqlglot`` logger is enabled for WARNING and above in such a thread
        only (``_enabled``): its level never changes, so a record of another thread is logged or dropped as the
        caller's configuration says, also while the capture starts and ends."""

        def __init__(self):
            super().__init__()
            self.users = 0
            self.restore = None  # how to put back the ``isEnabledFor`` of the logger object when the last user ends

        def filter(self, record):
            messages = getattr(_LOCAL, "messages", None)
            if messages is None:
                return True
            try:
                messages.append(record.getMessage())
            except Exception:  # noqa: BLE001 - a broken log record must not break a translation
                messages.append(str(record.msg))
            return False

    def _enabled(before):
        """``isEnabledFor`` of the ``sqlglot`` logger while the capture runs: true for WARNING and above in a thread
        that translates (the warnings of a translation do not depend on the caller's level), else the answer of
        ``before``, the method that was in force when the capture started (found by normal attribute lookup: the
        method of a Logger subclass or a function on the logger object). Each installation makes a new one, and its
        ``before`` never changes: a thread that is inside it when the last translation ends still gets that answer."""
        def enabled(level):
            if level >= logging.WARNING and getattr(_LOCAL, "messages", None) is not None \
                    and not _SQLGLOT_LOG.disabled:
                return True
            return before(level)
        return enabled

    _CAPTURE = _Capture()
    _CAPTURE_LOCK = threading.Lock()

    def _capture_start():
        """Start the capture of SQLGlot warnings for this thread. The first user adds the filter and an ``_enabled``
        to the ``sqlglot`` logger; ``_capture_end`` of the last user takes both back. Neither changes what another
        thread logs."""
        with _CAPTURE_LOCK:
            if _CAPTURE.users == 0:
                own = vars(_SQLGLOT_LOG)
                _CAPTURE.restore = ("isEnabledFor" in own, own.get("isEnabledFor"))
                _SQLGLOT_LOG.addFilter(_CAPTURE)
                _SQLGLOT_LOG.isEnabledFor = _enabled(_SQLGLOT_LOG.isEnabledFor)
            _CAPTURE.users += 1
        _LOCAL.messages = []

    def _capture_end():
        """The SQLGlot messages of this thread's translation; the logger is as before when no other thread
        translates: an ``isEnabledFor`` that the caller set on the logger object is there again (the same object),
        else none is there."""
        messages = getattr(_LOCAL, "messages", None) or []
        _LOCAL.messages = None
        with _CAPTURE_LOCK:
            _CAPTURE.users -= 1
            if _CAPTURE.users == 0:
                had, method = _CAPTURE.restore
                if had:
                    _SQLGLOT_LOG.isEnabledFor = method
                else:
                    del _SQLGLOT_LOG.isEnabledFor
                _CAPTURE.restore = None
                _SQLGLOT_LOG.removeFilter(_CAPTURE)
        return messages

    # -- small helpers --------------------------------------------------------------------------------------------

    ANSI = re.compile(r"\x1b\[[0-9;]*m")
    GO_TEXT = re.compile(r"(?i)go")
    GO_LINE_DETAIL = "GO must stand alone on its line (a comment may follow it)"
    # B02 (spec list): dropped with any value; XACT_ABORT in Read only (Write: R09)
    SESSION_DROP = {"NOCOUNT", "ARITHABORT", "LOCK_TIMEOUT", "TEXTSIZE", "XACT_ABORT"}
    # "ANSI_* ON": ON is the SQL Server default and is dropped; OFF is R07 for these two, R24 for the others
    SESSION_DEFAULT_ON = {"ANSI_NULLS", "ANSI_PADDING", "ANSI_WARNINGS", "ANSI_NULL_DFLT_ON", "CONCAT_NULL_YIELDS_NULL"}
    SESSION_ON_REQUIRED = {"ANSI_NULLS", "CONCAT_NULL_YIELDS_NULL"}
    # ON tells SQL Server not to run the statement, or not to commit it: refused (OFF, the default, is dropped)
    SESSION_NO_RUN = {"NOEXEC", "PARSEONLY", "FMTONLY", "SHOWPLAN_TEXT", "SHOWPLAN_ALL", "SHOWPLAN_XML",
                      "IMPLICIT_TRANSACTIONS"}
    NO_RUN_MESSAGE = ("SET {option} ON tells SQL Server not to run the statement (or not to commit it), but the "
                      "translation runs and commits it. Remove the SET.")
    # B02 in Read: options that change no row of a query (statistics output, plan choice, deadlock and cost limits,
    # the session context; ANSI_WARNINGS OFF changes only warnings and the truncation of a write) are removed with
    # W29. The value pattern of each; another value is R24. Write refuses them (R24): it runs one statement without
    # session settings.
    READ_DROP_SET = {"STATISTICS": r"(IO|TIME|XML|PROFILE)( *, *(IO|TIME|XML|PROFILE))* +(ON|OFF)",
                     "NUMERIC_ROUNDABORT": r"OFF", "ARITHIGNORE": r"ON|OFF",
                     "DEADLOCK_PRIORITY": r"LOW|NORMAL|HIGH|-? *\d+|@ *\w+", "CURSOR_CLOSE_ON_COMMIT": r"OFF",
                     "FORCEPLAN": r"OFF", "QUERY_GOVERNOR_COST_LIMIT": r"0+", "CONTEXT_INFO": r"0[xX][0-9A-Fa-f]*|@ *\w+",
                     "ANSI_WARNINGS": r"OFF"}
    SET_R24_MESSAGE = "SET {option} is not supported by the translator."
    DATEFORMATS = ("mdy", "dmy", "ymd", "ydm", "myd", "dym")
    LANGUAGES_US = ("us_english", "english")
    LANGUAGES_BRITISH = ("british", "british english")
    ISOLATION_WORDS = ("READ", "UNCOMMITTED", "COMMITTED", "REPEATABLE", "SNAPSHOT", "SERIALIZABLE")
    REFUSED_FUNCTIONS = {"CHECKSUM": "R34", "BINARY_CHECKSUM": "R34", "CHECKSUM_AGG": "R34",
                         "SCOPE_IDENTITY": "R22", "IDENT_CURRENT": "R22", "IDENTITY": "R24"}
    ALLOWED_GLOBALS = {"DATEFIRST", "VERSION", "SERVERNAME"}
    SYS_SHIMS = {"tables", "views", "objects", "columns", "schemas"}
    CONTROL_COMMANDS = {"WHILE", "IF", "BEGIN", "GOTO", "RETURN", "WAITFOR", "BREAK", "CONTINUE", "TRY", "CATCH",
                        "DECLARE", "OPEN", "FETCH", "CLOSE", "DEALLOCATE", "THROW", "RAISERROR"}
    EXEC_COMMANDS = {"EXEC", "EXECUTE", "SP_EXECUTESQL"}
    ADMIN_COMMANDS = {"DBCC", "BACKUP", "RESTORE", "KILL", "UPDATE", "CHECKPOINT", "RECONFIGURE", "SHUTDOWN", "GRANT",
                      "REVOKE", "DENY", "PRINT", "BULK", "RECEIVE", "SEND", "USE"}
    WRITE_KINDS = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.TruncateTable, exp.Create, exp.Alter, exp.Drop)
    COMPOUND_OPS = {TokenType.PLUS: "+", TokenType.DASH: "-", TokenType.STAR: "*", TokenType.SLASH: "/",
                    TokenType.MOD: "%", TokenType.AMP: "&", TokenType.PIPE: "|", TokenType.CARET: "^"}
    # B11: the expression of ``col += expr`` ends at depth 0 at one of these tokens (the first word of a next statement
    # without a semicolon also ends it)
    SET_END_TOKENS = {TokenType.COMMA, TokenType.WHERE, TokenType.FROM, TokenType.RETURNING, TokenType.OPTION,
                      TokenType.SEMICOLON, TokenType.SELECT, TokenType.UPDATE, TokenType.INSERT, TokenType.DELETE,
                      TokenType.MERGE, TokenType.SET, TokenType.WITH, TokenType.DECLARE}
    # The rules that a T-SQL Write needs, by the rule ids that the modules register. A caller refuses a T-SQL Write
    # while one is missing: see write_problem().
    WRITE_RULE_LISTS = (("L01 date literals", "tsql_dates.LITERAL_RULES", ("L01",)),
                        ("T02 text rules", "tsql_query.TEXT_RULES", ("T02",)),
                        ("M06, M07 and M08 write rules", "tsql_dml.WRITE_RULES", ("M06", "M07", "M08")))
    # R20 for an Oracle OUTPUT without the M04 out binds
    ORACLE_OUTPUT_MESSAGE = ("Oracle OUTPUT (RETURNING INTO) is not supported for this statement. Remove OUTPUT and "
                             "run a SELECT after the change.")

    def _refuse(rc, rid, message=None, line=None, col=None, node=None, **fmt):
        """Refuse from the core (P2-P7); like rc.refuse but with an explicit position (a token), or the position of
        ``node`` in its batch."""
        if rid in rc.disabled:
            return
        if line is None and node is not None:
            line, col = node_position(node)
            if line is not None:
                line += rc.data.get("line_offset", 0)

        def text(line, col):
            if message is not None:
                return message
            fmt.setdefault("line", line if line is not None else "?")
            fmt.setdefault("col", col if col is not None else "?")
            template = REFUSALS.get(rid, rid)
            try:
                return template.format(**fmt)
            except (KeyError, IndexError, ValueError):
                return template
        raise rc.refusal_at(rid, text, line, col)

    def _detail(exc):
        return " ".join(ANSI.sub("", str(exc)).split())[:300]

    def _first_word(text):
        found = re.match(r"\s*(?:(?:--[^\n]*\n|/\*.*?\*/)\s*)*\(*\s*([A-Za-z_]+)", text or "", re.S)
        return found.group(1).upper() if found else None

    # -- P2 pre-pass (B rules) ------------------------------------------------------------------------------------

    class _Edits:
        """Text edits on raw character spans of one text, applied from the end. After ``apply``, ``to_source`` and
        ``to_edited`` map a character offset between the new text and the text (the position map of the edits)."""

        def __init__(self, text):
            self.text = text
            self.items = []
            self.marks = []  # the positions of the marks of the applied edits in the new text
            self.segments = []  # (new start, new end, start, end, pieces) of each applied edit, from the start
            self.new_starts, self.starts = [], []  # the new starts and the starts of the segments (bisect)

        def replace(self, start, end, new, marks=(), pieces=()):
            """Replace text[start:end] (end exclusive); ``marks``: offsets in ``new`` whose position in the new text
            ``apply`` records; ``pieces``: (offset in ``new``, offset in the text, length) of the parts of ``new``
            that are copies of the text (the position map keeps them exact)."""
            self.items.append((start, end, new, tuple(marks), tuple(pieces)))

        def blank(self, start, end):
            """Replace text[start:end] with spaces (newlines kept), so later positions keep their line and column."""
            self.replace(start, end, re.sub(r"[^\n]", " ", self.text[start:end]))

        def apply(self):
            text = self.text
            last = len(text) + 1
            applied = []
            for start, end, new, marks, pieces in sorted(self.items, key=lambda i: (i[0], i[1]), reverse=True):
                if end > last:
                    continue  # overlaps an edit already chosen
                last = start
                applied.append((start, end, new, marks, pieces))
            if not applied:
                return text
            parts, at, shift = [], 0, 0
            for start, end, new, marks, pieces in reversed(applied):  # from the start: the shift of the edits before
                parts += [text[at:start], new]
                at = end
                self.marks.extend(start + shift + m for m in marks)
                new_start = start + shift
                self.segments.append((new_start, new_start + len(new), start, end,
                                      tuple((new_start + offset, source, length) for offset, source, length in pieces)))
                shift += len(new) - (end - start)
            parts.append(text[at:])
            self.new_starts = [segment[0] for segment in self.segments]
            self.starts = [segment[2] for segment in self.segments]
            return "".join(parts)

        def to_source(self, at):
            """The offset in the text of the character at offset ``at`` of the new text. A character of an edit is a
            copy (``pieces``) or maps into the replaced span (its last character to the last character)."""
            k = bisect.bisect_right(self.new_starts, at) - 1
            if k < 0:
                return at
            new_start, new_end, start, end, pieces = self.segments[k]
            if at >= new_end:
                return at - (new_end - end)
            for offset, source, length in pieces:
                if offset <= at < offset + length:
                    return source + at - offset
            if end <= start:
                return start
            return end - 1 if at == new_end - 1 else min(start + at - new_start, end - 1)

        def to_edited(self, at):
            """The offset in the new text of the character at offset ``at`` of the text (the inverse of
            ``to_source`` outside the edits)."""
            k = bisect.bisect_right(self.starts, at) - 1
            if k < 0:
                return at
            new_start, new_end, start, end, pieces = self.segments[k]
            if at >= end:
                return at + (new_end - end)
            for offset, source, length in pieces:
                if source <= at < source + length:
                    return offset + at - source
            return new_start + min(at - start, max(new_end - new_start - 1, 0))

    def _line_starts(text):
        starts = [0]
        at = text.find("\n")
        while at >= 0:
            starts.append(at + 1)
            at = text.find("\n", at + 1)
        return starts

    def _offset_of(starts, size, line, col):
        """The character offset of (line, col) (1-based) in a text with the line starts ``starts``, or None."""
        if line is None or not 1 <= line <= len(starts):
            return None
        return min(starts[line - 1] + max(col or 1, 1) - 1, max(size - 1, 0))

    def _position_of(starts, at):
        """(line, col) (1-based) of the character offset ``at``."""
        line = bisect.bisect_right(starts, at)
        return line, at - starts[line - 1] + 1

    class _PositionMap:
        """The source position of a position in the edited batches (``rc.source_position``): every position after
        P2 (the parser, the tokens of the batches, the nodes) is in the edited text of its batch; a refusal reports
        the line and column of the user's text."""

        def __init__(self, batches):
            self.batches = []  # (line offset, edited line starts, edited size, source line starts, edits)
            for offset, source, edited, edits in batches:
                self.batches.append((offset, _line_starts(edited), len(edited), _line_starts(source), edits))

        def __call__(self, line, col, line_offset=None):
            if line is None or not self.batches:
                return line, col
            found = [b for b in self.batches if b[0] < line <= b[0] + len(b[1])]
            if not found:
                return line, col
            batch = next((b for b in found if b[0] == line_offset), found[0])
            offset, edited_starts, size, source_starts, edits = batch
            if not edits.segments:
                return line, col
            at = _offset_of(edited_starts, size, line - offset, col)
            if at is None:
                return line, col
            source_line, source_col = _position_of(source_starts, edits.to_source(at))
            return source_line + offset, (source_col if col is not None else None)

    def _tokens(text, rc, line_offset=0, tokenizer=None):
        try:
            return (tokenizer or tsql_dialects.TsqlX().tokenizer()).tokenize(text)
        except TokenError as exc:
            if rc is None:
                raise
            found = re.search(r"[Ll]ine (\d+), [Cc]ol(?:umn)?:? (\d+)", str(exc))
            line = int(found.group(1)) + line_offset if found else None
            col = int(found.group(2)) if found else None
            _refuse(rc, "R49", line=line, col=col, detail=_detail(exc))
            return []

    def _matching_paren(tokens, at):
        """Index of the R_PAREN that closes the L_PAREN at ``at``, or -1."""
        depth = 0
        for i in range(at, len(tokens)):
            if tokens[i].token_type == TokenType.L_PAREN:
                depth += 1
            elif tokens[i].token_type == TokenType.R_PAREN:
                depth -= 1
                if depth == 0:
                    return i
        return -1

    class _LineTokenizer(tsql_dialects.TsqlX.Tokenizer):
        """The tokenizer of ``TsqlX`` without command strings: SQLGlot reads the text after a command (GO, EXEC, ..)
        that starts a statement as one string up to the next ';'; this one reads it as tokens."""
        COMMANDS = set()

    def _go_lines(text, tokens, rc=None):
        """B01 in one pass over the source: the GO tokens that stand alone on their line (each ends a batch), and the
        first GO line with more on it as (GO token, next token), or None (``GO 2`` is R02, any other text R49). A GO
        is a GO line when no token comes before it on its line, wherever the line is; a comment may follow it.
        ``tokens`` are the tokens of ``text``; when one of them is a command, the text is read once more with
        ``_LineTokenizer``, because a command string can hold GO lines (a text that does not tokenize: R49, or the
        TokenError when ``rc`` is None)."""
        if not any(tok.token_type in tsql_dialects.TsqlX.Tokenizer.COMMANDS for tok in tokens):
            return [], None
        tokens = _tokens(text, rc, tokenizer=_LineTokenizer(tsql_dialects.TsqlX()))
        cuts, wrong = [], None
        for i, tok in enumerate(tokens):
            if tok.token_type != TokenType.COMMAND or not GO_TEXT.fullmatch(tok.text or ""):
                continue
            if i and "\n" not in text[tokens[i - 1].end + 1:tok.start]:
                continue  # not the first token of its line: the parser reports it
            nxt = tokens[i + 1] if i + 1 < len(tokens) else None
            if nxt is None or "\n" in text[tok.end + 1:nxt.start]:
                cuts.append(tok)
            elif wrong is None:
                wrong = (tok, nxt)
        return cuts, wrong

    def _batch_bounds(text, cuts):
        """[(start, end, line offset)] of the batches of ``text`` that the GO lines ``cuts`` end: a batch ends before
        its GO line, the next one starts at the end of that line."""
        bounds, start, line_offset = [], 0, 0
        for tok in cuts:
            end_line = text.find("\n", tok.end)
            end_line = len(text) if end_line < 0 else end_line
            bounds.append((start, tok.start, line_offset))
            line_offset += text.count("\n", start, end_line)
            start = end_line
        bounds.append((start, len(text), line_offset))
        return bounds

    def token_span(text, line, end_column):
        """(column, length) of the token of the user's text that ends at ``line``, ``end_column`` (a parser position),
        or (end_column, None) when no token ends there. Only the batch of the position is read, without the blanks at
        its end, so that a statement that SQLGlot reads as a command (PRINT, ..) holds only the text of its own
        batch. SQLGlot gives a command string the position of the blank after it: a position in the blanks at the end
        of a batch names the last token of the batch."""
        starts = [0] + [at + 1 for at, char in enumerate(text) if char == "\n"]
        if not 0 < line <= len(starts):
            return end_column, None
        first = starts[line - 1]
        at = first + end_column - 1
        cuts, _ = _go_lines(text, tsql_dialects.TsqlX().tokenize(text))
        for start, end, line_offset in _batch_bounds(text, cuts):
            if not start <= at < end:
                continue
            core = text[start:end].rstrip()
            tokens = tsql_dialects.TsqlX().tokenize(core)
            if at >= start + len(core):
                found = tokens[-1:]
            else:
                found = [tok for tok in tokens if tok.line + line_offset == line and tok.col == end_column]
            if found and start + found[0].end >= first:
                begin = max(start + found[0].start, first)
                return begin - first + 1, start + found[0].end - begin + 1
            break
        return end_column, None

    def prepass(text, rc):
        """P2: [(batch text, line offset)] after the B rules and the parse-enabling rewrites."""
        tokens = _tokens(text, rc)
        cuts, wrong = _go_lines(text, tokens, rc)  # B01 GO lines
        if wrong is not None:
            go, nxt = wrong
            if nxt.token_type == TokenType.NUMBER:
                _refuse(rc, "R02", line=go.line, col=go.col)
            else:
                _refuse(rc, "R49", line=go.line, col=go.col, detail=GO_LINE_DETAIL)
        if cuts and rc.enabled("B01"):
            rc.applied("B01")
        else:
            cuts = []
        batches = [(text[start:end], line_offset) for start, end, line_offset in _batch_bounds(text, cuts)]
        out = []
        maps = []
        quoted_off = [False]
        for batch, offset in batches:
            if not batch.strip():
                continue
            given = tokens if batch == text else None
            edited, edits = _prepass_batch(batch, offset, rc, quoted_off, given)
            out.append((edited, offset))
            maps.append((offset, batch, edited, edits))
        rc.data["position_map"] = _PositionMap(maps)  # from here on a position is in the edited batches
        return out

    # B12: the first tokens of a statement (SSMS style: one statement per line, no semicolons)
    STARTER_TYPES = {TokenType.SELECT, TokenType.INSERT, TokenType.UPDATE, TokenType.DELETE, TokenType.MERGE,
                     TokenType.WITH, TokenType.DECLARE, TokenType.SET, TokenType.USE, TokenType.COMMIT,
                     TokenType.ROLLBACK, TokenType.BEGIN, TokenType.EXECUTE, TokenType.TRUNCATE, TokenType.CREATE,
                     TokenType.ALTER, TokenType.DROP}
    STARTER_WORDS = {"IF", "WHILE"}
    # a statement with one of these heads ends only at ';' (MERGE needs it on SQL Server; DDL bodies and control flow
    # hold other statements)
    NO_SPLIT_HEADS = {"MERGE", "CREATE", "ALTER", "DROP", "IF", "WHILE", "BLOCK", "EXECUTE"}
    # after one of these tokens the statement goes on (an operator, a clause word, a set operator)
    CONTINUE_TYPES = {TokenType.COMMA, TokenType.L_PAREN, TokenType.DOT, TokenType.EQ, TokenType.NEQ, TokenType.GT,
                      TokenType.LT, TokenType.GTE, TokenType.LTE, TokenType.PLUS, TokenType.DASH, TokenType.STAR,
                      TokenType.SLASH, TokenType.MOD, TokenType.AMP, TokenType.PIPE, TokenType.CARET,
                      TokenType.DPIPE, TokenType.AND, TokenType.OR, TokenType.NOT, TokenType.WHERE, TokenType.FROM,
                      TokenType.JOIN, TokenType.ON, TokenType.ALIAS, TokenType.IN, TokenType.LIKE,
                      TokenType.BETWEEN, TokenType.IS, TokenType.CASE, TokenType.WHEN, TokenType.THEN,
                      TokenType.ELSE, TokenType.UNION, TokenType.ALL, TokenType.EXCEPT, TokenType.INTERSECT,
                      TokenType.SELECT, TokenType.DISTINCT, TokenType.TOP, TokenType.INTO, TokenType.VALUES,
                      TokenType.SET, TokenType.HAVING, TokenType.EXISTS, TokenType.ORDER_BY, TokenType.GROUP_BY,
                      TokenType.OVER, TokenType.USING, TokenType.FOR, TokenType.WITH, TokenType.UPDATE,
                      TokenType.INSERT, TokenType.DELETE, TokenType.DECLARE, TokenType.USE}
    SPLIT_MESSAGE = ("Two statements follow each other on line {line} without ';' between them: end each statement "
                     "with ;")

    def _word(tok):
        return (tok.text or "").upper() if tok is not None else ""

    def _starter(tokens, i):
        tok = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        if tok.token_type == TokenType.WITH:
            # a CTE (WITH name AS ( / WITH name (cols)), not a table hint, WITH TIES (expr) or WITH ROLLUP
            return i + 2 < len(tokens) and nxt.token_type in (TokenType.VAR, TokenType.IDENTIFIER) \
                and _word(nxt) not in ("TIES", "ROLLUP", "CUBE") \
                and tokens[i + 2].token_type in (TokenType.ALIAS, TokenType.L_PAREN)
        if tok.token_type == TokenType.MERGE and nxt is not None and nxt.token_type == TokenType.JOIN:
            return False  # the join hint of INNER MERGE JOIN / LEFT MERGE JOIN (B05 removes it)
        return tok.token_type in STARTER_TYPES or (tok.token_type == TokenType.VAR and _word(tok) in STARTER_WORDS)

    def _head(tokens, i):
        tok = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        if tok.token_type == TokenType.SET:
            return "SET_VAR" if nxt is not None and nxt.token_type == TokenType.PARAMETER else "SET_OPTION"
        if tok.token_type == TokenType.BEGIN:
            return "TRAN" if _word(nxt) in ("TRAN", "TRANSACTION") else "BLOCK"
        if tok.token_type == TokenType.VAR and _word(tok) in STARTER_WORDS:
            return _word(tok)
        return tok.token_type.name

    def statement_splits(tokens, rc, offset=0):
        """B12: the indices of the tokens that start a new statement after a statement without ';' at depth 0 (a
        DECLARE, SET, USE, BEGIN TRAN, COMMIT, or a new SELECT, INSERT, UPDATE, DELETE, WITH or MERGE on its own
        line). Never inside parentheses, a CTE before its statement, INSERT .. SELECT, UPDATE .. SET, a set operator
        and its SELECT, MERGE, DDL or control flow; strings and comments are single tokens. A new statement on the
        same line as the end of the one before it is refused (the split is not certain)."""
        out = []
        depth = 0
        head, state = None, set()
        for i, tok in enumerate(tokens):
            tt = tok.token_type
            if tt == TokenType.L_PAREN:
                depth += 1
                head = head or "PAREN"
                continue
            if tt == TokenType.R_PAREN:
                depth -= 1
                continue
            if depth > 0:
                continue
            if tt == TokenType.SEMICOLON:
                head, state = None, set()
                continue
            if head is None:
                head, state = _head(tokens, i), set()
                continue
            if not _starter(tokens, i):
                if head == "INSERT" and tt == TokenType.VALUES:
                    state.add("source")
                continue
            prev = tokens[i - 1]
            # DEFAULT VALUES ends an INSERT (VALUES goes on only before its row list)
            default_values = prev.token_type == TokenType.VALUES and i >= 2 \
                and tokens[i - 2].token_type == TokenType.DEFAULT
            if head in NO_SPLIT_HEADS or (prev.token_type in CONTINUE_TYPES and not default_values
                                          and not (head == "SET_OPTION" and prev.token_type == TokenType.ON)):
                continue
            if head == "INSERT" and "source" not in state and tt in (TokenType.SELECT, TokenType.EXECUTE):
                state.add("source")
                continue
            if head == "UPDATE" and "set" not in state and tt == TokenType.SET:
                state.add("set")
                continue
            if head == "WITH" and tt in (TokenType.SELECT, TokenType.INSERT, TokenType.UPDATE, TokenType.DELETE,
                                         TokenType.MERGE):
                head, state = tt.name, set()  # the statement of the CTE
                continue
            if tok.line == prev.line:
                _refuse(rc, "R25", message=SPLIT_MESSAGE.format(line=tok.line + offset), line=tok.line + offset,
                        col=tok.col)
            out.append(i)
            head, state = _head(tokens, i), set()
        return out

    def _prepass_batch(text, offset, rc, quoted_off, given=None):
        """The text of one batch after the B rules. ``given``: the tokens of this text (the batch is the whole text);
        a batch without an edit keeps its tokens for the parse."""
        tokens = given if given is not None else _tokens(text, rc, offset)
        for i, tok in enumerate(tokens[:-1]):
            name = (tok.text or "").upper()
            if name in tsql_dialects.PREPASS_FUNCTIONS and tokens[i + 1].token_type == TokenType.L_PAREN:
                _refuse(rc, "R25", line=tok.line + offset, col=tok.col,
                        detail=tsql_dialects.sqlserver_refusal("call", name))
        edits = _Edits(text)
        money_ends = []
        splits = set(statement_splits(tokens, rc, offset)) if rc.enabled("B12") else set()
        for i in sorted(splits):
            edits.replace(tokens[i - 1].end + 1, tokens[i - 1].end + 1, ";")
        if splits:
            rc.applied("B12")
        n = len(tokens)
        i = 0
        while i < n:
            tok = tokens[i]
            tt = tok.token_type
            raw = text[tok.start:tok.end + 1]
            nxt = tokens[i + 1] if i + 1 < n else None
            # R16: TOP directly after UPDATE / DELETE / INSERT / MERGE
            if tt in (TokenType.UPDATE, TokenType.DELETE, TokenType.INSERT, TokenType.MERGE) and nxt is not None \
                    and nxt.token_type == TokenType.TOP:
                _refuse(rc, "R16", line=tok.line + offset, col=tok.col)
            starts = i == 0 or tokens[i - 1].token_type == TokenType.SEMICOLON or i in splits
            # R10: SAVE TRAN[SACTION]
            if starts and (tok.text or "").upper() == "SAVE" and nxt is not None \
                    and (nxt.text or "").upper() in ("TRAN", "TRANSACTION"):
                _refuse(rc, "R10", line=tok.line + offset, col=tok.col)
            # R04: a bare procedure call (sp_help 'x')
            if starts and tt == TokenType.VAR and re.match(r"(?i)(sp|xp)_", raw):
                _refuse(rc, "R04", line=tok.line + offset, col=tok.col)
            # R04: INSERT .. EXEC (SQLGlot cannot parse it)
            if tt == TokenType.INSERT:
                depth = 0
                for later in itertools.islice(tokens, i + 1, None):
                    if later.token_type == TokenType.L_PAREN:
                        depth += 1
                    elif later.token_type == TokenType.R_PAREN:
                        depth -= 1
                    elif later.token_type == TokenType.SEMICOLON and depth == 0:
                        break
                    elif later.token_type == TokenType.EXECUTE and depth == 0:
                        _refuse(rc, "R04", line=later.line + offset, col=later.col)
            # B07: !< and !> (the TsqlX tokenizer reads them)
            if tt in (TokenType.GTE, TokenType.LTE) and raw in ("!<", "!>"):
                rc.applied("B07")
            # B08: money literal $1.50 / -$2
            if tt == TokenType.VAR and re.fullmatch(r"\$\d+", raw) and rc.enabled("B08"):
                edits.replace(tok.start, tok.start + 1, " ")
                # V01 reads a money literal as money (money -> integer rounds): the line and the end column of the
                # number that the parser makes ($2.5 is the tokens $2 . 5)
                end = tok
                if i + 2 < n and tokens[i + 1].token_type == TokenType.DOT and tokens[i + 1].start == tok.end + 1 \
                        and tokens[i + 2].token_type == TokenType.NUMBER and tokens[i + 2].start == tokens[i + 1].end + 1:
                    end = tokens[i + 2]
                money_ends.append(end.end)  # its line and end column in the edited text: after the edits
                rc.applied("B08")
            # B09: backslash + newline inside a string literal
            if tt in (TokenType.STRING, TokenType.NATIONAL_STRING) and re.search(r"\\\r?\n", raw) \
                    and rc.enabled("B09"):
                kept, pieces, at, size = [], [], 0, 0
                for found in re.finditer(r"\\\r?\n", raw):
                    pieces.append((size, tok.start + at, found.start() - at))
                    kept.append(raw[at:found.start()])
                    size += found.start() - at
                    at = found.end()
                pieces.append((size, tok.start + at, len(raw) - at))
                kept.append(raw[at:])
                edits.replace(tok.start, tok.end + 1, "".join(kept), pieces=pieces)
                rc.applied("B09")
            # B02: QUOTED_IDENTIFIER OFF: "x" is a string from here on
            if tt == TokenType.SET and nxt is not None and (nxt.text or "").upper() == "QUOTED_IDENTIFIER" \
                    and i + 2 < n:
                quoted_off[0] = (tokens[i + 2].text or "").upper() == "OFF"
            if quoted_off[0] and tt == TokenType.IDENTIFIER and raw.startswith('"') and rc.enabled("B02"):
                body = raw[1:-1].replace('""', '"').replace("'", "''")
                edits.replace(tok.start, tok.end + 1, "'%s'" % body)
                rc.applied("B02")
            # B02: SET options that change no result (READ_DROP_SET): removed in Read with W29, R24 in Write
            option = (nxt.text or "").upper() if nxt is not None else ""
            if starts and tt == TokenType.SET and option in READ_DROP_SET and rc.enabled("B02") \
                    and not (rc.write and option == "ANSI_WARNINGS"):
                j = i + 1
                while j < n and tokens[j].token_type != TokenType.SEMICOLON and (j == i + 1 or j not in splits):
                    j += 1
                value = " ".join(text[tokens[i + 2].start:tokens[j - 1].end + 1].split()) if j > i + 2 else ""
                if re.fullmatch(READ_DROP_SET[option], value, re.I):
                    shown = "%s %s" % (option, value.upper())
                    if rc.write:
                        _refuse(rc, "R24", message=SET_R24_MESSAGE.format(option=shown) + " Write runs one statement "
                                "without session settings: remove the SET.", line=tok.line + offset, col=tok.col)
                    end = tokens[j].end + 1 if j < n and tokens[j].token_type == TokenType.SEMICOLON \
                        else tokens[j - 1].end + 1
                    edits.blank(tok.start, end)
                    rc.data.setdefault("dropped_sets", []).append("SET " + shown)
                    rc.applied("B02")
                    i = j
                    continue
            # B02: SET TRANSACTION ISOLATION LEVEL ...
            if tt == TokenType.SET and nxt is not None and (nxt.text or "").upper() == "TRANSACTION" \
                    and i + 2 < n and (tokens[i + 2].text or "").upper() == "ISOLATION" and rc.enabled("B02"):
                j = i + 3
                if j < n and (tokens[j].text or "").upper() == "LEVEL":
                    j += 1
                while j < n and (tokens[j].text or "").upper() in ISOLATION_WORDS:
                    j += 1
                end = tokens[j].end + 1 if j < n and tokens[j].token_type == TokenType.SEMICOLON \
                    else tokens[j - 1].end + 1
                edits.blank(tok.start, end)
                rc.applied("B02")
                i = j
                continue
            # B05: WITH (INDEX = n, ...) table hint (SQLGlot cannot parse INDEX =)
            if tt == TokenType.WITH and nxt is not None and nxt.token_type == TokenType.L_PAREN \
                    and rc.enabled("B05"):
                close = _matching_paren(tokens, i + 1)
                inner = tokens[i + 2:close] if close > 0 else []
                if close > 0 and any(t.token_type == TokenType.INDEX and k + 1 < len(inner)
                                     and inner[k + 1].token_type == TokenType.EQ for k, t in enumerate(inner)):
                    rc.data.setdefault("hints", []).append(" ".join(text[tok.start:tokens[close].end + 1].split()))
                    edits.blank(tok.start, tokens[close].end + 1)
                    rc.applied("B05")
                    i = close + 1
                    continue
            # B06: OPTION (... USE HINT (...) ...)
            if tt == TokenType.OPTION and nxt is not None and nxt.token_type == TokenType.L_PAREN \
                    and rc.enabled("B06"):
                close = _matching_paren(tokens, i + 1)
                inner = tokens[i + 2:close] if close > 0 else []
                if close > 0 and any(t.token_type == TokenType.USE and k + 1 < len(inner)
                                     and (inner[k + 1].text or "").upper() == "HINT" for k, t in enumerate(inner)):
                    rc.data.setdefault("hints", []).append(" ".join(text[tok.start:tokens[close].end + 1].split()))
                    edits.blank(tok.start, tokens[close].end + 1)
                    rc.applied("B06")
                    i = close + 1
                    continue
            # B11: compound assignment col += expr
            if tt in COMPOUND_OPS and nxt is not None and nxt.token_type == TokenType.EQ \
                    and nxt.start == tok.end + 1 and i > 0 and rc.enabled("B11"):
                target_end = i - 1
                target_start = target_end
                while target_start - 2 >= 0 and tokens[target_start - 1].token_type == TokenType.DOT:
                    target_start -= 2
                # a variable target: @ is its own token (SET @qty += 5 -> SET @qty = @qty + (5))
                if target_start > 0 and tokens[target_start - 1].token_type == TokenType.PARAMETER \
                        and tokens[target_start - 1].end + 1 == tokens[target_start].start:
                    target_start -= 1
                if tokens[target_end].token_type in (TokenType.VAR, TokenType.IDENTIFIER, TokenType.PARAMETER) \
                        or tokens[target_end].token_type.name in ("VAR", "IDENTIFIER"):
                    target_raw = text[tokens[target_start].start:tokens[target_end].end + 1]
                    depth, j = 0, i + 2
                    while j < n:
                        tj = tokens[j].token_type
                        if tj == TokenType.L_PAREN:
                            depth += 1
                        elif tj == TokenType.R_PAREN:
                            if depth == 0:
                                break
                            depth -= 1
                        elif depth == 0 and (tj in SET_END_TOKENS or j in splits):
                            break  # a B12 split (COMMIT, USE, .. on the next line) also ends the expression
                        j += 1
                    if j > i + 2:
                        start = tokens[i + 2].start
                        expr_raw = text[start:tokens[j - 1].end + 1]
                        prefix = "= %s %s (" % (target_raw, COMPOUND_OPS[tt])
                        marks = []
                        if rc.enabled("B08"):  # money literals inside the expression ($5 -> 5)
                            for k in range(i + 2, j):
                                money = tokens[k]
                                if money.token_type == TokenType.VAR \
                                        and re.fullmatch(r"\$\d+", text[money.start:money.end + 1]):
                                    at = money.start - start
                                    expr_raw = expr_raw[:at] + " " + expr_raw[at + 1:]
                                    # the number stays money for V01 (SET @i += $2.5 is money arithmetic: 1 + $2.5
                                    # rounds to 4 in an int): the end of the number in the new text is recorded
                                    end = money
                                    if k + 2 < j and tokens[k + 1].token_type == TokenType.DOT \
                                            and tokens[k + 1].start == money.end + 1 \
                                            and tokens[k + 2].token_type == TokenType.NUMBER \
                                            and tokens[k + 2].start == tokens[k + 1].end + 1:
                                        end = tokens[k + 2]
                                    marks.append(len(prefix) + end.end - start)
                                    rc.applied("B08")
                        edits.replace(tok.start, tokens[j - 1].end + 1, "%s%s)" % (prefix, expr_raw), marks=marks,
                                      pieces=[(len(prefix), start, len(expr_raw))])
                        rc.applied("B11")
                        i = j
                        continue
            # M10: DELETE FROM <name> FROM ... -> DELETE <name> FROM ...
            if tt == TokenType.DELETE and nxt is not None and nxt.token_type == TokenType.FROM \
                    and rc.enabled("M10"):
                j = i + 2
                if j < n and tokens[j].token_type in (TokenType.VAR, TokenType.IDENTIFIER):
                    j += 1
                    while j + 1 < n and tokens[j].token_type == TokenType.DOT \
                            and tokens[j + 1].token_type in (TokenType.VAR, TokenType.IDENTIFIER):
                        j += 2
                    if j < n and tokens[j].token_type == TokenType.FROM:
                        edits.blank(nxt.start, nxt.end + 1)
                        rc.applied("M10")
            # K06: ALTER TABLE t ADD CONSTRAINT df DEFAULT v FOR c
            if tt == TokenType.CONSTRAINT and i > 0 and (tokens[i - 1].text or "").upper() == "ADD" \
                    and i + 2 < n and tokens[i + 2].token_type == TokenType.DEFAULT and rc.enabled("K06"):
                depth, j = 0, i + 3
                while j < n:
                    tj = tokens[j].token_type
                    if tj == TokenType.L_PAREN:
                        depth += 1
                    elif tj == TokenType.R_PAREN:
                        depth -= 1
                    elif depth == 0 and tj == TokenType.FOR:
                        break
                    j += 1
                if j + 1 < n and j > i + 3 and tokens[j + 1].token_type in (TokenType.VAR, TokenType.IDENTIFIER):
                    value_raw = text[tokens[i + 3].start:tokens[j - 1].end + 1]
                    column_raw = text[tokens[j + 1].start:tokens[j + 1].end + 1]
                    head = "ALTER COLUMN %s SET DEFAULT " % column_raw
                    edits.replace(tokens[i - 1].start, tokens[j + 1].end + 1, head + value_raw,
                                  pieces=[(len("ALTER COLUMN "), tokens[j + 1].start, len(column_raw)),
                                          (len(head), tokens[i + 3].start, len(value_raw))])
                    rc.applied("K06")
                    i = j + 2
                    continue
            i += 1
        for rule in PREPASS_RULES:
            if rule.id in rc.disabled:
                continue
            for start, end, new, *pieces in rule.fn(text, tokens, rc) or ():
                edits.replace(start, end, new, pieces=pieces[0] if pieces else ())
                rc.applied(rule.id)
        new_text = edits.apply()
        if money_ends or edits.marks:
            starts = _line_starts(new_text)
            for end in money_ends:
                rc.data.setdefault("money_ends", set()).add((offset,) + _position_of(starts, edits.to_edited(end)))
            for at in edits.marks:  # money literals that a compound assignment moved: their line and end column
                rc.data.setdefault("money_ends", set()).add((offset,) + _position_of(starts, at))
        if new_text is text:
            rc.data.setdefault("batch_tokens", {})[id(text)] = (text, tokens)
        return new_text, edits

    # -- P3 parse -------------------------------------------------------------------------------------------------

    def parse(batches, rc):
        """P3: [(batch index, statement)] of every batch (empty statements dropped). A batch that the pre-pass did not
        edit is parsed from its tokens of the pre-pass (``_prepass_batch``)."""
        out = []
        kept = rc.data.pop("batch_tokens", None) or {}
        for index, (text, offset) in enumerate(batches):
            rc.data["line_offset"] = offset  # the batch of a parser position (the position map: ``rc.source_position``)
            try:
                tokens = kept.get(id(text))
                if tokens is not None and tokens[0] is text:
                    statements = tsql_dialects.TsqlX().parser(error_level=ErrorLevel.RAISE).parse(tokens[1], text)
                else:
                    statements = sqlglot.parse(text, read=tsql_dialects.TsqlX, error_level=ErrorLevel.RAISE)
            except ParseError as exc:
                _control_flow(text, rc, offset)
                first = exc.errors[0] if exc.errors else {}
                line = first.get("line")
                description = first.get("description") or _detail(exc)
                _refuse(rc, "R49", line=(line + offset) if line else None, col=first.get("col"),
                        detail=" ".join(ANSI.sub("", str(description)).split())[:300])
                continue
            except TokenError as exc:
                _refuse(rc, "R49", detail=_detail(exc))
                continue
            for statement in statements:
                if statement is None:
                    continue
                out.append((index, mark_user(statement)))
        return out

    CONTROL_STARTS = {"IF", "WHILE", "GOTO", "RETURN", "WAITFOR", "BREAK", "CONTINUE", "THROW", "RAISERROR", "OPEN",
                      "FETCH", "CLOSE", "DEALLOCATE", "TRY", "CATCH"}

    def _control_flow(text, rc, offset):
        """R03 for a batch that the parser cannot read because of control flow."""
        tokens = _tokens(text, rc, offset)
        for i, tok in enumerate(tokens):
            word = (tok.text or "").upper()
            starts = i == 0 or tokens[i - 1].token_type in (TokenType.SEMICOLON, TokenType.R_PAREN) \
                or (tokens[i - 1].text or "").upper() in ("BEGIN", "END", "ELSE")
            if word in CONTROL_STARTS and (starts or word in ("TRY", "CATCH")):
                _refuse(rc, "R03", line=tok.line + offset, col=tok.col)
            if word == "CURSOR" and i > 1 and (tokens[i - 2].text or "").upper() == "DECLARE":
                _refuse(rc, "R03", line=tok.line + offset, col=tok.col)

    # -- P4 batch reduction ---------------------------------------------------------------------------------------

    def _command_refusal(statement):
        name = (statement.name or "").upper() if isinstance(statement, exp.Command) else ""
        first = name.split()[0] if name else ""
        expression = statement.args.get("expression") if isinstance(statement, exp.Command) else None
        rest = str(expression.name if isinstance(expression, exp.Expr) else expression or "").upper()
        if first == "SET":
            option = rest.split()[0] if rest.split() else ""
            return "R09" if option in ("IDENTITY_INSERT", "ROWCOUNT", "XACT_ABORT") else "R24"
        if first in EXEC_COMMANDS or first.startswith("SP_"):
            return "R04"
        if first in ("SAVE", "COMMIT", "ROLLBACK"):
            return "R10"
        if first in CONTROL_COMMANDS:
            return "R03"
        if first in ADMIN_COMMANDS:
            return "R24"
        return "R25"

    def reduce(statements, rc):
        """P4: the one remaining statement after SET / USE / comments / BEGIN TRAN / DECLARE / SET @v."""
        variables = {}
        main = []
        # The variables, the session settings and the USE database when the main statement starts: a DECLARE, SET @v,
        # SELECT @v =, SET option or USE after it does not change what it reads (SQL Server runs the statements in
        # order).
        at_main = None
        transaction = {"begin": 0, "commit": 0}
        offsets = rc.data.get("batch_offsets") or []
        main_offset = 0
        for position, (batch, statement) in enumerate(statements):
            rc.data["line_offset"] = offsets[batch] if batch < len(offsets) else 0
            if isinstance(statement, exp.Semicolon):
                if rc.enabled("B04"):
                    rc.applied("B04")
                    continue
            if isinstance(statement, exp.Set):
                _reduce_set(statement, batch, variables, rc)
                continue
            if isinstance(statement, exp.Use):
                _reduce_use(statement, rc)
                continue
            if isinstance(statement, exp.Declare):
                _reduce_declare(statement, batch, variables, rc)
                continue
            if isinstance(statement, exp.Transaction):
                transaction["begin"] += 1
                transaction.setdefault("begin_at", len(main))
                continue
            if isinstance(statement, exp.Commit):
                transaction["commit"] += 1
                transaction.setdefault("commit_at", len(main))
                continue
            if isinstance(statement, exp.Rollback):
                _refuse(rc, "R10", **_statement_position(statement, batch, rc))
                continue
            if isinstance(statement, exp.Select) and statement.expressions \
                    and all(isinstance(e, exp.EQ) and _variable_name(e.this) for e in statement.expressions):
                _reduce_select_assign(statement, batch, variables, rc)
                continue
            if isinstance(statement, (exp.IfBlock, exp.WhileBlock, exp.Block)):
                _refuse(rc, "R03", **_statement_position(statement, batch, rc))
                continue
            if isinstance(statement, exp.Execute):
                _refuse(rc, "R04", **_statement_position(statement, batch, rc))
                continue
            if isinstance(statement, exp.Command):
                rid = _command_refusal(statement)
                message = None
                if rid == "R24" and (statement.name or "").upper() == "SET":
                    rest = statement.args.get("expression")
                    rest = rest.name if isinstance(rest, exp.Expr) else str(rest or "")
                    message = SET_R24_MESSAGE.format(option=" ".join(rest.split())[:80])
                _refuse(rc, rid, message=message, detail="the parser read it as a command",
                        **_statement_position(statement, batch, rc))
                continue
            main.append((batch, statement))
            if len(main) == 1:
                main_offset = rc.data["line_offset"]
            if at_main is None:
                at_main = ({name: dict(entry) for name, entry in variables.items()}, dict(rc.session),
                           rc.data.get("use_link"))
        if transaction["begin"] or transaction["commit"]:
            if transaction["begin"] != 1 or transaction["commit"] != 1 or len(main) != 1 \
                    or transaction.get("begin_at") != 0 or transaction.get("commit_at") != 1:
                _refuse(rc, "R10")
            elif rc.enabled("B10"):
                rc.applied("B10")
        if not main:
            _refuse(rc, "R25", detail="no statement is left to run")
            return None
        if len(main) > 1:
            for other_batch, other in main:
                rc.data["line_offset"] = offsets[other_batch] if other_batch < len(offsets) else 0
                refuse_scan(other, rc)  # a specific refusal (SCOPE_IDENTITY, #temp, @@ROWCOUNT) tells more
            second_batch, second = main[1]
            rc.data["line_offset"] = offsets[second_batch] if second_batch < len(offsets) else 0
            _refuse(rc, "R01", **_statement_position(second, second_batch, rc))
        rc.data["line_offset"] = main_offset
        variables, session, use_link = at_main
        rc.session.clear()
        rc.session.update(session)
        if use_link is None:
            rc.data.pop("use_link", None)
        else:
            rc.data["use_link"] = use_link
        batch, statement = main[0]
        _inline_variables(statement, batch, variables, rc)
        return statement

    def _batch_tokens(batch, rc):
        texts = rc.data.get("batch_texts") or []
        if batch >= len(texts):
            return []
        try:
            return tsql_dialects.TsqlX().tokenize(texts[batch])
        except TokenError:
            return []

    def _variable_position(var, batch, rc, nth=0):
        """{line, col} of the first use of @var in its batch (the name token), or {} when not found."""
        tokens = _batch_tokens(batch, rc)
        for i, tok in enumerate(tokens[:-1]):
            if tok.token_type == TokenType.PARAMETER and (tokens[i + 1].text or "").lower() == var \
                    and tokens[i + 1].start == tok.end + 1:
                return {"line": tokens[i + 1].line + rc.data.get("line_offset", 0), "col": tokens[i + 1].col}
        return {}

    def _statement_position(statement, batch, rc):
        """{line, col} of a statement: a position that sqlglot kept on it, else its first word in the batch."""
        line, col = node_position(statement)
        if line is not None:
            return {"line": line + rc.data.get("line_offset", 0), "col": col}
        word = _first_word(statement.sql(dialect="tsql"))
        for tok in _batch_tokens(batch, rc):
            if (tok.text or "").upper() == word:
                return {"line": tok.line + rc.data.get("line_offset", 0), "col": tok.col}
        return {}

    def _variable_name(node):
        """The lower-case name of a @variable (None for @@globals and for the inner part of @@X)."""
        if isinstance(node, exp.Parameter) and isinstance(node.this, (exp.Var, exp.Identifier)) \
                and not isinstance(node.parent, exp.Parameter):
            return node.this.name.lower()
        return None

    def _global_name(node):
        if isinstance(node, exp.Parameter) and isinstance(node.this, exp.Parameter):
            return node.this.name.upper()
        return None

    def _reduce_set(statement, batch, variables, rc):
        position = _statement_position(statement, batch, rc)

        def r24(shown=None, message=None):
            shown = shown or " ".join(statement.sql(dialect="tsql").split())[4:80]
            _refuse(rc, "R24", message=message or SET_R24_MESSAGE.format(option=shown), **position)

        for item in statement.expressions:
            eq = item.this if isinstance(item, exp.SetItem) else item
            if not isinstance(eq, exp.EQ):
                r24()
                continue
            var = _variable_name(eq.this)
            if var is not None:
                _assign(var, eq.expression, batch, variables, rc, node=eq)
                continue
            option = (eq.this.name if isinstance(eq.this, (exp.Column, exp.Identifier, exp.Var)) else "").upper()
            value_node = eq.expression
            value = (value_node.name if isinstance(value_node, (exp.Var, exp.Literal, exp.National, exp.Column,
                                                                exp.Identifier))
                     else value_node.sql(dialect="tsql")).strip()
            upper = value.upper()
            shown = "%s %s" % (option, value)
            if option in SESSION_ON_REQUIRED and upper == "OFF":
                _refuse(rc, "R07", message=REFUSAL_VARIANTS["R07_" + option], **position)
            elif option in SESSION_DEFAULT_ON and upper != "ON":
                r24(message="SET %s is not supported: only the SQL Server default (ON) is." % shown)
            elif option in SESSION_NO_RUN and upper != "OFF":
                r24(message=NO_RUN_MESSAGE.format(option=option))
            elif option == "ANSI_DEFAULTS":
                r24(message="SET ANSI_DEFAULTS sets several options at once (IMPLICIT_TRANSACTIONS among them) and is "
                            "not supported. Set the options one by one.")
            elif option == "XACT_ABORT" and rc.write:
                _refuse(rc, "R09", **position)
            elif option in ("IDENTITY_INSERT",):
                _refuse(rc, "R09", **position)
            elif option == "DATEFORMAT":
                if value.lower() not in DATEFORMATS:
                    r24(shown)
                rc.session["dateformat"] = value.lower()
            elif option == "DATEFIRST":
                if not re.fullmatch(r"[1-7]", value):
                    r24(shown)
                rc.session["datefirst"] = int(value)
            elif option == "LANGUAGE":
                lang = value.strip("'\"[]").lower()
                if lang in LANGUAGES_US:
                    rc.session.update(language="us_english", dateformat="mdy", datefirst=7)
                elif lang in LANGUAGES_BRITISH:
                    rc.session.update(language="british", dateformat="dmy", datefirst=1)
                else:
                    _refuse(rc, "R08", language=value.strip("'\""), **position)
            elif option == "QUOTED_IDENTIFIER":
                rc.session["quoted_identifier"] = upper != "OFF"
            elif option == "ROWCOUNT":
                if rc.write:
                    _refuse(rc, "R09", **position)
                if not re.fullmatch(r"\d+", value):
                    r24(shown)
                rc.session["rowcount"] = int(value) or None
            elif option in SESSION_DROP | SESSION_DEFAULT_ON | SESSION_NO_RUN:
                pass
            else:
                r24(shown)
                continue
            if rc.enabled("B02"):
                rc.applied("B02")

    def _reduce_use(statement, rc):
        name = statement.this.name if statement.this is not None else ""
        schema = rc.schema
        if schema is None or schema.failed or not schema.home:
            if rc.postgres:
                _refuse(rc, "R12")
            _refuse(rc, "R25", detail="USE needs the schema of the target")
            return
        if name.lower() == schema.home.lower():
            rc.applied("B03")
            return
        if rc.postgres:
            _refuse(rc, "R12")
            return
        if schema.link_of(name) is None:
            _refuse(rc, "R25", detail="database %s is not a database of the catalogue" % name)
            return
        rc.data["use_link"] = name
        rc.applied("B03")

    def _reduce_declare(statement, batch, variables, rc):
        declared = set()  # SQL Server declares the variables of one DECLARE when the statement ends (Msg 137)
        for item in statement.expressions:
            kind = item.args.get("kind")
            names = item.this if isinstance(item.this, list) else [item.this]
            if not isinstance(kind, exp.DataType):
                _refuse(rc, "R05", node=item)
                continue
            for name_node in names:
                var = _variable_name(name_node)
                if var is None:
                    _refuse(rc, "R24")
                    continue
                if var in variables and variables[var]["batch"] == batch:
                    # SQL Server Msg 134: the batch does not compile
                    _refuse(rc, "R49", message="The variable name @%s has already been declared. Variable names must "
                                               "be unique within a query batch." % var)
                default = item.args.get("default")
                declared.add(var)
                if isinstance(default, exp.Expr):
                    early = sorted({n for n in (_variable_name(p) for p in default.find_all(exp.Parameter)) if n}
                                   & declared)
                    if early:
                        _refuse(rc, "R49", message=REFUSAL_VARIANTS["R49_variable"].format(var="@" + early[0])
                                + " (a DECLARE declares its variables when the statement ends)",
                                **_variable_position(early[0], batch, rc))
                variables[var] = {"type": kind, "value": None, "batch": batch, "query": False}
                if isinstance(default, exp.Expr):
                    _assign(var, default, batch, variables, rc, node=item)

    def _assign(var, value, batch, variables, rc, node=None, keeps=False):
        """V01 items 2 and 3: store the value of @var converted to its declared type, whatever the source, by the
        V01 decision table (``_v01_decide``). A refusal without a position (R25, R06, R50 of the value) gets the
        position of the assignment."""
        entry = variables.get(var)
        if entry is None or entry["batch"] != batch:
            _refuse(rc, "R49", message=REFUSAL_VARIANTS["R49_variable"].format(var="@" + var),
                        **_variable_position(var, batch, rc))
            return
        try:
            _assign_value(var, entry, value, batch, variables, rc, keeps=keeps)
        except RefuseError as exc:
            if exc.line is not None:
                raise
            line, col = node_position(node)
            where = {"line": line + rc.data.get("line_offset", 0), "col": col} if line is not None \
                else _variable_position(var, batch, rc)
            raise rc.refusal_at(exc.id, exc.message, where.get("line"), where.get("col")) from None

    def _assign_value(var, entry, value, batch, variables, rc, keeps=False):
        """V01: every value goes through the decision table (``_v01_decide``): NULL and a literal now, any other
        value (a scalar subquery, an expression, another variable) after P7, when the type of its source is known
        (``_v01_pending`` / ``_v01_sources``)."""
        entry["deps"] = {n for n in (_variable_name(p) for p in value.find_all(exp.Parameter)) if n}
        if not keeps and var not in entry["deps"] and _v01_risky(entry):
            # the earlier value is replaced and never read: SQL Server computed it, and stops on its error (W30)
            rc.data.setdefault("v01_dead", []).append((var, entry["value"]))
        value = _substitute(value.copy(), batch, variables, rc)
        # each use of a variable copies its value: stop before the copies make the build slow (the size check of P15
        # comes only after the SQL is written), counted on the built form (each pending value becomes its form)
        _v01_budget(value, "the value of @" + var, rc)
        if isinstance(value, exp.Paren) and isinstance(value.this, exp.Query):
            value = exp.Subquery(this=value.this.copy())
        entry["query"] = isinstance(value, exp.Subquery)
        if entry["query"] and rc.write:
            _refuse(rc, "R06", message=REFUSAL_VARIANTS["R06_write"])
        if _v01_is_null(value):
            entry["value"] = _v01_null(entry["type"], rc)
            rc.applied("V01")
            return
        family = None if entry["query"] else _v01_literal_family(value)
        if family in ("int", "decimal") and _v01_money_literal(value, batch, rc):
            family = "money"  # a money literal ($2.5, B08)
        if family in ("int", "decimal", "money"):
            for item in value.find_all(exp.Neg, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod):
                _v01_operator_error(item, rc)  # a constant that SQL Server rejects (-@b with @b bit: Msg 8117)
        _v01_const_overflow(value, rc)  # also the constant parts of a value that the target computes
        if family is not None:
            entry["value"] = _v01_exact_literal(
                _v01_fold(_v01_decide(entry["type"], "literal", family, rc), value, entry["type"], rc),
                entry["type"], rc)
            rc.applied("V01")
            return
        if rc.write:
            _refuse(rc, "R06", message=REFUSAL_VARIANTS["R06_write"])
        entry["value"] = _v01_pending(value, entry["type"], var, rc)
        rc.applied("V01")

    # the size of a translation that copies variable values is estimated before V01 builds the forms (the bytes of
    # the names, literals and operators, plus the bytes that the form of each pending value adds around its source: a
    # range guard with its inline view, the money guard, the bit CASE, a CAST, with the indentation of a select list).
    # the form bytes are measured on flat copies (101 uses of one variable, per copy: Oracle guard
    # 358 B, money 463 B, bit 288 B, cast 95 B with a source of about 60 B; PostgreSQL 346, 434, 257, 94 B)
    # had about twice that, so flat copies that fit the limit were refused. A value over 1.2 times the size limit of P15
    # (MAX_BYTES) stops at once; below that the build goes on, and P15 measures the built SQL: over the limit it refuses
    # with the cause (the copies of a variable) and the real size. A statement without copies of a variable value gets
    # the plain R51 of P15 (the copies are not its cause).
    V01_BUDGET_MESSAGE = ("The translation of {what} would have about {size} KB (the limit is {limit} KB): each use of a "
                          "variable copies its value into the statement, and it holds {count} copies of the value of "
                          "@{most}. Compute the value in one query, or let fewer variables read other variables.")
    V01_FORM_BYTES = {("guard", True): 340, ("guard", False): 300, ("money", True): 410, ("money", False): 380,
                      ("bit", True): 240, ("bit", False): 210, ("cast", True): 40, ("cast", False): 40}

    def _v01_risky(entry):
        """True when the value of a variable is computed by the target (a query or a pending V01 value), so that an
        error of SQL Server at the assignment has no counterpart when the value is never read."""
        value = entry.get("value")
        if value is None:
            return False
        return bool(entry.get("query")) or any(n.meta_get("tsql_v01_pending") is not None
                                               for n in value.find_all(exp.Anonymous))

    V01_INT_KINDS = {"tinyint": exp.DataType.Type.TINYINT, "smallint": exp.DataType.Type.SMALLINT,
                     "int": exp.DataType.Type.INT, "bigint": exp.DataType.Type.BIGINT}

    def _v01_const_overflow(value, rc):
        """SQL Server computes constant arithmetic in the type of its operands (tinyint * tinyint is tinyint, 255 *
        255 is Msg 8115; 2147483647 + 1 is int, Msg 8115); V01 folds such a value now, so a step out of the range of its
        type is refused (the fold would give the wide value)."""
        for node in value.find_all(exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod):
            if isinstance(node, (exp.Div, exp.Mod)) and _number(node.expression) == 0:
                # SQL Server raises Msg 8134 for a constant divisor 0 (Oracle MOD(x, 0) is x)
                rc.refuse("R25", node=node, detail="SQL Server raises a divide by zero error (Msg 8134) for this value")
            kind = _v01_tsql_kind(node, rc)
            number = _number(node) if kind in V01_INT_KINDS else None
            if number is None:
                continue
            low, high = INT_RANGES[V01_INT_KINDS[kind]]
            if not low <= number <= high:
                rc.refuse("R25", node=node, detail="SQL Server computes this constant expression in %s and raises an "
                                                   "arithmetic overflow (Msg 8115) for the value %s" % (kind, number))

    def _v01_size(node, rc):
        """(estimated bytes after V01 builds the forms, copies of each variable) of ``node``."""
        size, copies = 0, collections.Counter()
        for item in node.walk():
            if isinstance(item, (exp.Identifier, exp.Var, exp.Literal)):
                size += len(item.name or "") + 3
            elif not isinstance(item, (exp.Column, exp.Table, exp.Alias, exp.TableAlias)):
                size += 6
            dtype = item.meta_get("tsql_v01_pending") if isinstance(item, exp.Anonymous) else None
            if dtype is not None:
                copies[item.meta_get("tsql_v01_var") or "?"] += 1
                cls = _v01_class(dtype)
                kind = "money" if dtype.this in MONEY_LIMITS else "guard" if cls == "int" else \
                    "bit" if cls == "bit" else "cast"
                size += V01_FORM_BYTES[(kind, bool(rc.oracle))]
        return size, copies

    def _v01_budget(node, what, rc, limit=MAX_BYTES * 6 // 5):
        size, copies = _v01_size(node, rc)
        rc.data["v01_size"] = (what, size, copies.most_common(1)[0] if copies else ("?", 0))
        if size > limit and copies:
            _v01_too_long(rc, size)

    def _v01_too_long(rc, size):
        what, _, (most, count) = rc.data["v01_size"]
        rc.refuse("R51", message=V01_BUDGET_MESSAGE.format(what=what, size=size // 1024, limit=MAX_BYTES // 1024,
                                                           most=most, count=count))

    # -- V01 decision table: the value that SQL Server stores in a variable ------------------------------
    #
    # V01_TABLE[declared class][(source kind, source family)] is an action or a refusal ("R25", reason key). Source
    # kinds: "null" (NULL, CAST(NULL AS ..), a variable that holds NULL), "literal" (a constant that the translator
    # computes now; the action names the fold of _v01_fold) and "value" (an expression, a scalar subquery, a SELECT
    # assignment or another variable; decided after P7 by the type of the source, the action names the form of
    # _v01_build). ``_v01_decide`` is the one decision function: a combination that is not a row is refused (fail
    # closed). tools/tsql_matrix_cases.py makes the finish cases of every row (edge values, SQL Server 2022 reference).
    _T = exp.DataType.Type
    V01_CLASSES = {_T.TINYINT: "int", _T.UTINYINT: "int", _T.SMALLINT: "int", _T.INT: "int", _T.BIGINT: "int",
                   _T.DECIMAL: "decimal", _T.MONEY: "money", _T.SMALLMONEY: "money", _T.BIT: "bit",
                   _T.FLOAT: "float", _T.DOUBLE: "float", _T.DATE: "date", _T.DATETIME: "datetime",
                   _T.DATETIME2: "datetime2", _T.SMALLDATETIME: "smalldatetime", _T.TIME: "time",
                   _T.VARCHAR: "varchar", _T.NVARCHAR: "varchar", _T.CHAR: "char", _T.NCHAR: "char"}
    V01_FAMILIES = {_T.TINYINT: "int", _T.UTINYINT: "int", _T.SMALLINT: "int", _T.INT: "int", _T.BIGINT: "int",
                    _T.DECIMAL: "decimal", _T.MONEY: "money", _T.SMALLMONEY: "money", _T.FLOAT: "float",
                    _T.DOUBLE: "float", _T.BIT: "bit", _T.BOOLEAN: "bit", _T.DATE: "date", _T.DATETIME: "datetime",
                    _T.SMALLDATETIME: "datetime", _T.DATETIME2: "datetime2", _T.TIMESTAMP: "datetime2",
                    _T.TIME: "time", _T.VARCHAR: "text", _T.NVARCHAR: "text", _T.CHAR: "text", _T.NCHAR: "text",
                    _T.TEXT: "text", _T.VARBINARY: "binary", _T.BINARY: "binary", _T.NULL: "null"}
    V01_REASONS = {
        "error": "SQL Server raises a conversion error for this value, or reads it with rules that are not "
                 "translated; CAST the value in the query",
        "days": "SQL Server reads a number as a count of days from 1900-01-01 (and a datetime as a number of days); "
                "CAST the value in the query",
        "style": "SQL Server writes this value as text in its own format (style 0); convert it with CONVERT or "
                 "FORMAT in the query",
        "text_date": "SQL Server reads the text with its DATEFORMAT and language; CAST the column to a date type in "
                     "the query",
        "rounding": "SQL Server rounds the value to that type (1/300 second, or the minute); declare the variable as "
                    "datetime2(n)",
        "unknown": "the type of the value is not known (a table that is not in the schema, or an expression "
                   "without a type), so its conversion cannot be chosen; CAST the value in the query",
        "unproved": "this conversion is not proved equal to SQL Server on the target; CAST the value in the query",
        "time": "a time variable gets only a time text here (Oracle has no TIME type); write the time in the query",
        "float_round": "SQL Server rounds the exact binary value of a float; the target rounds a 15-digit "
                       "(PostgreSQL) or 17-digit (Oracle) form of it, so a value such as 2.675E0 can round the other "
                       "way; declare the variable as float",
    }
    V01_UNSUPPORTED = ("uniqueidentifier, binary, varbinary, datetimeoffset, text, ntext, image, xml and sql_variant "
                       "variables are not translated")

    def _v01_table():
        E, D, S, TD = ("R25", "error"), ("R25", "days"), ("R25", "style"), ("R25", "text_date")
        RND, U, NP, TM = ("R25", "rounding"), ("R25", "unknown"), ("R25", "unproved"), ("R25", "time")
        FR = ("R25", "float_round")
        numbers = ("int", "decimal", "money", "float")
        dates = ("date", "datetime", "datetime2")

        def row(null="null_cast", literal=None, value=None):
            out = {("null", "null"): null}
            for family, cell in (literal or {}).items():
                out[("literal", family)] = cell
            for family, cell in (value or {}).items():
                out[("value", family)] = cell
            return out

        def each(families, cell):
            return {f: cell for f in families}

        table = {
            "int": row(literal=dict(each(("int", "decimal", "float"), "fold_int"), money="fold_int_round",
                                    text="fold_int_text",
                                    date_text=E, binary=NP, date_value=E),
                       value=dict(int="keep", decimal="trunc_int", float="trunc_int", money="round_int",
                                  bit="cast_int", text=E, date=E, datetime=D, datetime2=E, time=E, binary=NP,
                                  null="null_cast", unknown="trunc_int")),
            "decimal": row(literal=dict(each(numbers, "fold_decimal"), text="fold_decimal_text",
                                        date_text=E, binary=NP, date_value=E),
                           value=dict(each(("int", "decimal", "money"), "cast"), float=FR, bit=NP, text=NP, date=E,
                                      datetime=D, datetime2=E, time=E, binary=NP, null="null_cast", unknown="cast")),
            "bit": row(literal=dict(each(numbers, "fold_bit"), text="fold_bit_text",
                                    date_text=E, binary=NP, date_value=E),
                       value=dict(each(numbers, "bit_case"), bit="keep", text=NP, date=E, datetime=E, datetime2=E,
                                  time=E, binary=NP, null="null_cast", unknown="bit_case")),
            "float": row(literal=dict(each(numbers, "fold_float"), text="fold_float_text",
                                      date_text=E, binary=NP, date_value=E),
                         value=dict(int="cast", decimal="cast", money="cast", float="keep", bit=NP, text=NP,
                                    date=E, datetime=D, datetime2=E, time=E, binary=NP, null="null_cast",
                                    unknown="cast")),
            "date": row(literal=dict(text="fold_date", date_text="fold_date", date_value="fold_date_value",
                                     **each(numbers, E), binary=NP),
                        value=dict(date="keep", datetime="date_trunc", datetime2="date_trunc", time=NP, text=TD,
                                   bit=E, binary=NP, null="null_cast", unknown="date_trunc_strict",
                                   **each(numbers, E))),
            "datetime": row(literal=dict(text="fold_date", date_text="fold_date", date_value="fold_date_value",
                                         **each(numbers, D), binary=NP),
                            value=dict(date="to_timestamp", datetime="keep", datetime2=RND, time=NP, text=TD,
                                       bit=E, binary=NP, null="null_cast", unknown=U, **each(numbers, D))),
            "datetime2": row(literal=dict(text="fold_date", date_text="fold_date", date_value="fold_date_value",
                                          **each(numbers, E), binary=NP),
                             value=dict(each(dates, "to_timestamp"), time=NP, text=TD, bit=E, binary=NP,
                                        null="null_cast", unknown=U, **each(numbers, E))),
            "smalldatetime": row(literal=dict(text="fold_date", date_text="fold_date", date_value="fold_date_value",
                                              **each(numbers, D), binary=NP),
                                 value=dict(date="to_timestamp", datetime=RND, datetime2=RND, time=NP, text=TD,
                                            bit=E, binary=NP, null="null_cast", unknown=U, **each(numbers, D))),
            "time": row(null="null_cast_time",
                        literal=dict(text="fold_time", date_text=TM, date_value=TM, binary=NP, **each(numbers, E)),
                        value=dict(each(numbers + dates + ("time", "text", "bit", "binary", "unknown"), TM),
                                   null="null_cast_time")),
        }
        text_literal = dict(text="fold_text", date_text="fold_text", int="fold_number_text",
                            decimal="fold_number_text", float=S, money=S, binary=NP, date_value=S)
        for cls, text_cell in (("varchar", "substr"), ("char", "substr"), ("text_max", "keep")):
            table[cls] = row(literal=text_literal,
                             value=dict(text=text_cell, int="int_text", null="null_cast", unknown=U, binary=NP,
                                        **each(("decimal", "money", "float", "bit", "date", "datetime", "datetime2",
                                                "time"), S)))
        table["money"] = table["decimal"]
        # SELECT NULL is an int NULL on SQL Server: a NULL query value follows the int cell (Msg 206 for a date),
        # and an action of that cell is CAST(NULL AS <type>)
        for row in table.values():
            if ("value", "int") in row:
                cell = row[("value", "int")]
                row[("value", "null")] = cell if isinstance(cell, tuple) or row[("null", "null")] != "null_cast" \
                    else "null_cast"
        return table

    V01_TABLE = _v01_table()

    def _v01_class(dtype):
        cls = V01_CLASSES.get(dtype.this) if isinstance(dtype, exp.DataType) else None
        if cls in ("varchar", "char") and text_length(dtype) == "max":
            return "text_max"
        return cls

    def _v01_shown(dtype):
        return dtype.sql(dialect="tsql").lower() if isinstance(dtype, exp.DataType) else "?"

    def _v01_decide(dtype, kind, family, rc, node=None):
        """The one V01 decision: the action of the table cell (declared class, source kind, source family), or the
        refusal of that cell, or a refusal for a combination that is not a row (fail closed)."""
        cls = _v01_class(dtype)
        if cls is None:
            rc.refuse("R25", node=node, detail="%s (@variable of type %s)" % (V01_UNSUPPORTED, _v01_shown(dtype)))
            return None
        cell = V01_TABLE.get(cls, {}).get((kind, family))
        if cell is None:
            rc.refuse("R25", node=node, detail="a variable of type %s gets a %s %s: this conversion is not in the "
                                               "translation table; CAST the value in the query"
                      % (_v01_shown(dtype), family, "literal" if kind == "literal" else "value"))
            return None
        if isinstance(cell, tuple):
            rc.refuse(cell[0], node=node, detail="a variable of type %s gets a %s %s: %s"
                      % (_v01_shown(dtype), family, "literal" if kind == "literal" else "value",
                         V01_REASONS[cell[1]]))
            return None
        return cell

    def _v01_is_null(value):
        return isinstance(value, exp.Null) or _is_null_cast(value) or (
            isinstance(value, exp.Paren) and _v01_is_null(value.this))

    def _v01_literal_family(value):
        """The family of a constant that V01 computes now (int, decimal, float, text, date_text, binary, date_value),
        or None for a value that is not a constant (decided after P7)."""
        if isinstance(value, exp.Var) and value.meta_get("tsql_typed_literal") in ("DATE", "TIMESTAMP"):
            return "date_value"
        bare = value.this if isinstance(value, exp.Neg) else value
        if isinstance(bare, exp.Literal) and bare.meta_get("tsql_v01_money"):
            return "money"  # the value of a money variable (money -> integer rounds)
        if isinstance(value, exp.HexString) or (isinstance(value, exp.Column) and not value.table
                                                and value.name in ("0x", "0X")):
            return "binary"
        if _number(value) is not None:
            # SQL Server types arithmetic of constants by precedence (float > decimal > money > int): the value of a
            # money variable times 2 is money, so an integer variable rounds it (12.3456 * 2 -> 25, not 24)
            leaves = [n for n in value.find_all(exp.Literal) if not n.is_string]
            digits = _literal_digits(value)
            if re.search(r"[eE]", digits):
                return "float"
            # a money literal of the text ($2.5, B08 marks it tsql_money) is money like the value of a money
            # variable: 1 + $2.5 is money 3.5, an int variable rounds it to 4
            money = [n.meta_get("tsql_v01_money") or n.meta_get("tsql_money") for n in leaves]
            if any("." in n.name and not m for n, m in zip(leaves, money)):
                return "decimal"
            return "money" if any(money) else "int"
        text = _text(value)
        if text is not None:
            stripped = text.strip()
            dated = BASIC_DATE.fullmatch(stripped) or SEPARATED_DATE.fullmatch(stripped) \
                or ISO_DATETIME.fullmatch(stripped)
            return "date_text" if dated else "text"
        return None

    def _v01_money_literal(value, batch, rc):
        """True for a money literal of the T-SQL text ($2.5, -$15; B08 removes the $ and records where it was)."""
        bare = value.this if isinstance(value, exp.Neg) else value
        if not isinstance(bare, exp.Literal) or bare.is_string:
            return False
        offsets = rc.data.get("batch_offsets") or []
        key = (offsets[batch] if batch < len(offsets) else 0, bare.meta_get("line"), bare.meta_get("col"))
        return key in rc.data.get("money_ends", ())

    def _v01_null_query(source):
        """True for a scalar subquery whose one value is NULL (SELECT NULL FROM ..): its family is "null"."""
        query = source.this if isinstance(source, exp.Subquery) else None
        return isinstance(query, exp.Select) and len(query.expressions) == 1 \
            and _v01_is_null(query.expressions[0].unalias())

    def _v01_value_family(source, rc=None):
        dtype = getattr(source, "type", None)
        if dtype is None or dtype.this == exp.DataType.Type.UNKNOWN:
            # P7 gives no type to an expression over a V01 value (@m / 100 with @m money): its parts can still tell
            # the family (money: an integer variable rounds it, it does not truncate it)
            return _v01_number_family(source, rc) or "unknown"
        family = V01_FAMILIES.get(dtype.this, "other")
        if family in V01_NUMBER_RANK:
            # P7 types a decimal literal, AVG, a division, POWER and the date and text functions without a set type as
            # DOUBLE: the family of a number is read as SQL Server types it, when that can be told
            tsql_family = _v01_number_family(source, rc)
            if tsql_family in V01_NUMBER_RANK:
                family = tsql_family
        return family

    # SQL Server data type precedence of the number families (float > decimal > money > int > bit)
    V01_NUMBER_RANK = {"bit": 0, "int": 1, "money": 2, "decimal": 3, "float": 4}
    V01_FLOAT_FUNCS = (exp.Sqrt, exp.Ln, exp.Log, exp.Exp, exp.Rand, exp.Stddev, exp.StddevPop, exp.StddevSamp,
                       exp.Variance, exp.VariancePop)
    # LEN, DATALENGTH, CHARINDEX, DATEDIFF, DATEPART, YEAR, MONTH, DAY, ASCII and UNICODE return int
    V01_INT_FUNCS = (exp.Length, exp.StrPosition, exp.DateDiff, exp.Extract, exp.Year, exp.Month, exp.Day, exp.Ascii,
                     exp.Unicode)
    V01_INT_NAMES = {"DATALENGTH", "DATEPART", "YEAR", "MONTH", "DAY", "ASCII", "UNICODE"}
    V01_FLOAT_NAMES = {"SIN", "COS", "TAN", "ASIN", "ACOS", "ATAN", "ATN2", "COT", "LOG10", "PI", "VAR", "VARP",
                       "STDEVP", "SQUARE"}

    def _v01_number_family(node, rc=None):
        """The family of a number value as SQL Server types it (the precedence of its parts: float > decimal > money
        > int > bit), or None when that cannot be told (the P7 type stays). A column of the catalogue that is an
        Oracle NUMBER or FLOAT or a PostgreSQL numeric without a precision holds exact decimals (the catalogue types
        it as float: tsql_schema), so it is a decimal value here: the binary-float rounding of the float cells does
        not apply to it. LEN, DATALENGTH, CHARINDEX, DATEDIFF, DATEPART, YEAR, MONTH, DAY, ASCII and UNICODE are int;
        POWER has the type of its first argument; AVG(DISTINCT x) reads x; CONVERT(type, x) has the type it names."""
        def best(nodes):
            families = [_v01_number_family(n, rc) for n in nodes if not isinstance(n, exp.Null)]
            if not families or None in families:
                return None
            return max(families, key=V01_NUMBER_RANK.get)

        if isinstance(node, (exp.Paren, exp.Alias)):
            return _v01_number_family(node.this, rc)
        if node.meta_get("tsql_type") and isinstance(getattr(node, "type", None), exp.DataType):
            # a value that V01 or a rule typed (the form of an earlier variable): its declared type, not its parts
            family = V01_FAMILIES.get(node.type.this)
            return family if family in V01_NUMBER_RANK else None
        if isinstance(node, exp.Subquery):
            query = node.this
            if isinstance(query, exp.Select) and len(query.expressions) == 1:
                return _v01_number_family(query.expressions[0], rc)
            return None
        if isinstance(node, exp.Column) and rc is not None:
            info = rc.column(node)
            kind = (info.target_type or "").strip().upper() if info is not None else ""
            if (kind == "FLOAT" or re.match(r"(NUMBER|NUMERIC|DECIMAL)\b", kind)) \
                    and (info.tsql or "").strip().lower().startswith(("float", "real")):
                return "decimal"  # an exact decimal of the target that the catalogue types as float
        if node.meta_get("tsql_type") or isinstance(node, (exp.Column, exp.Cast, exp.TryCast)):
            dtype = node.to if isinstance(node, (exp.Cast, exp.TryCast)) else getattr(node, "type", None)
            family = V01_FAMILIES.get(dtype.this) if isinstance(dtype, exp.DataType) else None
            return family if family in V01_NUMBER_RANK else None
        if isinstance(node, exp.Window):
            return _v01_number_family(node.this, rc)  # AVG(x) OVER (..): the type of the function
        if isinstance(node, exp.Distinct) and len(node.expressions) == 1:
            return _v01_number_family(node.expressions[0], rc)  # AVG(DISTINCT x), SUM(DISTINCT x): the type of x
        if isinstance(node, exp.Convert) and isinstance(node.this, exp.DataType):
            family = V01_FAMILIES.get(node.this.this)  # CONVERT(int, x): the type it names
            return family if family in V01_NUMBER_RANK else None
        if isinstance(node, V01_INT_FUNCS) or (
                isinstance(node, exp.Anonymous) and (node.meta_get("tsql") or node.name).upper() in V01_INT_NAMES):
            return "int"
        if isinstance(node, exp.Pow):
            return _v01_number_family(node.this, rc)
        if isinstance(node, exp.Literal):
            if node.is_string:
                return None
            if node.meta_get("tsql_money") or node.meta_get("tsql_v01_money"):
                return "money"
            digits = node.name or ""
            if re.search(r"[eE]", digits):
                return "float"
            if "." in digits:
                return "decimal"
            return "int" if digits.isdigit() and int(digits) < 2 ** 31 else "decimal"
        if isinstance(node, exp.Neg):
            return _v01_number_family(node.this, rc)
        if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
            return best([node.this, node.expression])
        if isinstance(node, exp.Count):
            return "int"
        if isinstance(node, (exp.Sum, exp.Min, exp.Max, exp.Avg, exp.Abs, exp.Round, exp.Floor, exp.Ceil, exp.Sign,
                             exp.Nullif)):
            return _v01_number_family(node.this, rc)
        if isinstance(node, exp.Coalesce):
            return best([node.this] + list(node.expressions))
        if isinstance(node, exp.Case):
            return best([i.args.get("true") for i in node.args.get("ifs") or ()]
                        + ([node.args["default"]] if node.args.get("default") is not None else []))
        if isinstance(node, exp.If):
            return best([node.args.get("true")] + ([node.args["false"]] if node.args.get("false") is not None
                                                   else []))
        if isinstance(node, V01_FLOAT_FUNCS) or (isinstance(node, exp.Anonymous)
                                                and node.name.upper() in V01_FLOAT_NAMES):
            return "float"
        return None

    def _v01_real(dtype):
        """True for a declared real (float(1..24); the pre-pass X05 writes ``real`` so)."""
        bits = [p for p in type_params(dtype) if isinstance(p, int)] if _v01_class(dtype) == "float" else []
        return bool(bits) and bits[0] <= 24

    def _v01_target_type(dtype, rc):
        """The target type of a CAST that V01 writes for a declared type: tinyint is SMALLINT (Oracle has no
        UTINYINT), money DECIMAL(19, 4), smallmoney DECIMAL(10, 4), bit INT (the 0/1 of the literal path), float
        DOUBLE PRECISION (PostgreSQL FLOAT is REAL), real (float(1..24)) the T-SQL real, which the conversion owner
        writes REAL on PostgreSQL and TO_BINARY_FLOAT on Oracle, datetime
        TIMESTAMP, smalldatetime TIMESTAMP(0), nchar and nvarchar CHAR and VARCHAR (NVARCHAR2 next to VARCHAR2 raises
        ORA-12704), varchar(max) VARCHAR2(4000) on Oracle and TEXT on PostgreSQL."""
        T = exp.DataType.Type
        cls, kind = _v01_class(dtype), dtype.this
        build = exp.DataType.build
        if kind in (T.TINYINT, T.UTINYINT):
            return build("SMALLINT")
        if kind == T.MONEY:
            return build("DECIMAL(19, 4)")
        if kind == T.SMALLMONEY:
            return build("DECIMAL(10, 4)")
        if cls == "bit":
            return build("INT")
        if _v01_real(dtype):
            return build("float(24)", dialect="tsql")
        if cls == "float":
            return build("DOUBLE")
        if cls == "datetime":
            return build("TIMESTAMP")
        if cls == "smalldatetime":
            return build("TIMESTAMP(0)")
        if cls == "text_max":
            return build("VARCHAR(4000)") if rc.oracle else build("TEXT")
        if cls in ("varchar", "char"):
            length = text_length(dtype)
            return build("%s(%d)" % ("VARCHAR" if cls == "varchar" else "CHAR", length if isinstance(length, int)
                                     else 1))
        return dtype.copy()

    # tinyint and smallint get the range guard for any value that is not a narrower integer on both targets; int and
    # bigint on Oracle only (INT and BIGINT are NUMBER(38) there; PostgreSQL CAST AS INT/BIGINT raises the overflow);
    # money and smallmoney on both (NUMBER(19, 4) and NUMBER(10, 4) hold values above the money limits)
    V01_GUARDED = {exp.DataType.Type.TINYINT, exp.DataType.Type.UTINYINT, exp.DataType.Type.SMALLINT}
    V01_GUARDED_ORACLE = {exp.DataType.Type.INT, exp.DataType.Type.BIGINT}

    def _v01_guarded(dtype, rc):
        return dtype.this in V01_GUARDED or (rc.oracle and dtype.this in V01_GUARDED_ORACLE)

    def _v01_guard(value, dtype, target):
        """``CASE WHEN v BETWEEN low AND high THEN v ELSE CAST(v * 1000 AS DECIMAL(2)) END``: SQL Server raises an
        overflow (Msg 220, 232, 8115) for a value out of the range of the declared integer type; the ELSE raises the
        overflow on both targets for every such value (ORA-01438, numeric field overflow). Money and smallmoney: the
        values that round (to 4 places, half away from zero) into the money range, with bounds one unit of the 38th
        digit inside the half points (no decimal value of 38 digits lies between a bound and its half point).
        ``target``: the CAST of the in-range value, or None to keep it."""
        # the value in parentheses: ``CASE .. END + 0 * 1000`` is the value itself and raises nothing (fuzzer gate
        # seed 4198551527: @b = @a + @b of a tinyint gave -1 where SQL Server raises Msg 220)
        guard = exp.Cast(this=exp.Mul(this=_v01_atom(value.copy()), expression=exp.Literal.number(1000)),
                         to=exp.DataType.build("DECIMAL(2)"))
        kept = value if target is None else exp.Cast(this=value, to=target)
        if target is not None:
            kept.meta["tsql_range_checked"] = True
        if dtype.this in MONEY_LIMITS:
            limit = MONEY_LIMITS[dtype.this]
            exact = DecimalContext(prec=60)
            unit = Decimal(1).scaleb(-(38 - len(str(int(limit)))))
            low = exact.add(exact.minus(exact.add(limit, Decimal("0.00015"))), unit)
            high = exact.subtract(exact.add(limit, Decimal("0.00005")), unit)
        else:
            low, high = INT_RANGES[dtype.this]
        inside = exp.Between(this=value.copy(), low=_v01_int(low), high=_v01_int(high))
        case = exp.Case(ifs=[exp.If(this=inside, true=kept)], default=guard)
        case.meta["tsql_v01_guard"] = True  # its ELSE only raises: the value is the one of the THEN
        return case

    def _v01_once(source, form, rc):
        """A form that names its value more than once (the range guard: 3 times, the bit CASE: 2 times) names a
        value that holds a query once: ``(SELECT <form of v01_x> FROM (SELECT <source> AS v01_x FROM DUAL WHERE
        ROWNUM = 1) v01_gN)`` on Oracle, ``(SELECT <form of v01_x> FROM (SELECT <source> AS v01_x OFFSET 0) AS
        v01_gN)`` on PostgreSQL. The fence (ROWNUM = 1, OFFSET 0) keeps the planner from merging the view, so the
        source is evaluated one time and a chain of guarded variables grows linearly (a copy of the source in each
        place grew the SQL about 3 times per link: R51 at 5 or 6 links). A value without a query (a literal, NULL) is
        named in place, and so is a value that reads a column of the statement row outside its subqueries (the new
        value of an earlier target of a SELECT assignment): a view in FROM cannot read that row. Any other value
        of a variable reads no column of the statement, so the view is uncorrelated."""
        if source.find(exp.Query, exp.Subquery) is None:
            return form(source)
        if not isinstance(source, exp.Subquery) and any(_v01_row_column(c, source) for c in source.find_all(exp.Column)):
            rc.data["v01_copied"] = True
            return form(source)
        rc.data["v01_once"] = rc.data.get("v01_once", 0) + 1
        rc.data["v01_copied"] = True
        alias = "v01_g%d" % rc.data["v01_once"]
        ref = exp.column("v01_x", table=alias)
        ref.meta["tsql_v01_int"] = bool(rc.postgres and _v01_pg_int(source, rc))  # integral on PostgreSQL
        # the T-SQL type of the source when the expression rules know it (P7 types AVG and a division of decimals as
        # DOUBLE, and X05 of P2 then rounded the binary value of the view column into money: 0.56875 gave 0.5687)
        known = tsql_expr.sql_type(source)
        if isinstance(known, exp.DataType) or getattr(source, "type", None) is not None:
            ref.meta["tsql_type"] = True
            ref.type = (known if isinstance(known, exp.DataType) else source.type).copy()
        inner = exp.Select(expressions=[exp.Alias(this=source, alias=exp.to_identifier("v01_x"))])
        # the planner must keep the inline view: merged, it puts the source in each place of the form again, and the
        # plan of a chain grows about 8 times per link on PostgreSQL (30 s at 8 links) and 3 times on Oracle. A view
        # with ROWNUM (Oracle) or OFFSET (PostgreSQL) is not merged.
        if rc.oracle:
            inner.set("from_", exp.From(this=exp.Table(this=exp.to_identifier("DUAL"))))
            fence = tsql_expr.own(exp.EQ(this=exp.column("ROWNUM"), expression=exp.Literal.number(1)), "V01")
            inner.set("where", exp.Where(this=fence))
        else:
            inner.set("offset", exp.Offset(expression=exp.Literal.number(0)))
        view = exp.Subquery(this=inner, alias=exp.TableAlias(this=exp.to_identifier(alias)))
        outer = exp.Select(expressions=[form(ref)])
        outer.set("from_", exp.From(this=view))
        new = exp.Subquery(this=outer)
        new.meta["tsql_v01_once"] = True
        return new

    def _v01_row_column(column, top):
        """True when ``column`` sits in ``top`` outside every subquery of ``top`` (it reads the statement row)."""
        node = column.parent
        while node is not None and node is not top:
            if isinstance(node, (exp.Query, exp.Subquery)):
                return False
            node = node.parent
        return True

    def _v01_int(value):
        node = exp.Literal.number(format(value.copy_abs(), "f") if isinstance(value, Decimal) else abs(value))
        return exp.Neg(this=node) if value < 0 else node

    def _v01_typed(node, dtype):
        node.meta["tsql_type"] = True
        node.type = dtype.copy()
        return node

    def _v01_exact(node, dtype, rc, integral=False):
        """PostgreSQL computes in the type of a value, so an integer variable keeps its declared integer type there
        (the range guard is numeric on PostgreSQL: @a / 2 kept the fraction; TRUNC and AVG are numeric, POWER double
        precision, COUNT and SUM bigint), and a bit variable is INT there (a bit column is boolean: G8 reads a bit
        variable as an integer). Oracle computes every number as NUMBER and writes TRUNC for an integer division of
        typed integers, so it needs no CAST."""
        if not rc.postgres or _v01_class(dtype) not in ("int", "bit"):
            return node
        target = _v01_target_type(dtype, rc)
        # the type is known exactly for a CAST, a catalogue column (also as the one value of a scalar subquery) and
        # the value of an earlier variable (its declared type, which is exact on PostgreSQL when it is an integer);
        # the P7 type of another expression (a division, a window, COUNT) is not the PostgreSQL type
        bare = node.this.expressions[0].unalias() if isinstance(node, exp.Subquery) \
            and isinstance(node.this, exp.Select) and len(node.this.expressions) == 1 else node
        stype = None
        if isinstance(node, exp.Cast):
            stype = node.to
        elif node.meta_get("tsql_type") and isinstance(getattr(node, "type", None), exp.DataType) \
                and not node.meta_get("tsql_v01_bit"):
            # (not a ~ & | ^ result or a small-int guard of the operator pass: their PostgreSQL type is wider)
            stype = _v01_target_type(node.type, rc) if _v01_class(node.type) == "int" else None
        elif (isinstance(bare, exp.Column) and rc.column(bare) is not None) or (
                isinstance(bare, (exp.Min, exp.Max)) and isinstance(bare.this, exp.Column)
                and rc.column(bare.this) is not None):
            # a catalogue column (MIN and MAX keep its type); a column of a derived table has P7's type only
            stype = getattr(bare if isinstance(bare, exp.Column) else bare.this, "type", None)
        if isinstance(stype, exp.DataType) and stype.this == target.this:
            return node
        if _v01_class(dtype) == "int" and not integral and not _v01_pg_int(bare, rc):
            # a value that can hold a fraction on PostgreSQL (EXTRACT, a division of numeric values, POWER) is
            # truncated before the CAST, which rounds (SQL Server keeps the integer part of an int expression); the
            # TRUNC is typed bigint, so that X05 of P2 (CAST of a non-integer AS int) adds no second TRUNC
            exact = exp.Cast(this=node, to=exp.DataType.build("NUMERIC"))
            return exp.Cast(this=_v01_typed(_v01_func("TRUNC", exact), build_type("bigint")), to=target)
        if _v01_class(dtype) == "int" and not isinstance(node, exp.Column) and stype is None:
            # an integer value (a value of the int family, the range guard, TRUNC or ROUND): typed bigint, so that
            # X05 of P2 adds no TRUNC around it
            node = _v01_typed(node, build_type("bigint"))
        return exp.Cast(this=node, to=target)

    def _v01_pg_date(node):
        """True when the PostgreSQL value of ``node`` is a date: a date column, a CAST to DATE, a V01 date value, the
        one value of a scalar subquery of these."""
        while isinstance(node, exp.Paren) or (isinstance(node, exp.Subquery) and isinstance(node.this, exp.Select)
                                              and len(node.this.expressions) == 1):
            node = node.this if isinstance(node, exp.Paren) else node.this.expressions[0].unalias()
        if isinstance(node, (exp.Cast, exp.TryCast)):
            return node.to.this == exp.DataType.Type.DATE
        if isinstance(node, (exp.Column, exp.Min, exp.Max)) or node.meta_get("tsql_type"):
            column = node.this if isinstance(node, (exp.Min, exp.Max)) else node
            return isinstance(getattr(column, "type", None), exp.DataType) and column.type.this == exp.DataType.Type.DATE
        return False

    V01_PG_INTS = (exp.DataType.Type.TINYINT, exp.DataType.Type.UTINYINT, exp.DataType.Type.SMALLINT,
                   exp.DataType.Type.INT, exp.DataType.Type.BIGINT)

    def _v01_pg_int(node, rc):
        """True when the PostgreSQL value of ``node`` never holds a fraction: an integer literal, column, CAST or V01
        value, and the integer arithmetic, COUNT, SUM, MIN, MAX, ABS, LENGTH, ASCII, CASE and windows of them
        (PostgreSQL divides integers as SQL Server does)."""
        if isinstance(node, (exp.Paren, exp.Alias, exp.Neg)):
            return _v01_pg_int(node.this, rc)
        if isinstance(node, exp.Literal):
            return not node.is_string and node.name.isdigit()
        if isinstance(node, (exp.Cast, exp.TryCast)):
            return node.to.this in V01_PG_INTS
        if isinstance(node, exp.Column) and node.meta_get("tsql_v01_int") is not None:
            return node.meta["tsql_v01_int"]  # the value of the inline view of _v01_once: its source decides
        if node.meta_get("tsql_type") and isinstance(getattr(node, "type", None), exp.DataType):
            return node.type.this in V01_PG_INTS
        if isinstance(node, exp.Column):
            return isinstance(node.type, exp.DataType) and node.type.this in V01_PG_INTS
        if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
            return _v01_pg_int(node.this, rc) and _v01_pg_int(node.expression, rc)
        if isinstance(node, (exp.Count, exp.Length, exp.Ascii, exp.StrPosition)):
            return True
        if isinstance(node, (exp.Sum, exp.Min, exp.Max, exp.Abs, exp.Window)):
            return _v01_pg_int(node.this, rc)
        if isinstance(node, (exp.Avg, exp.Pow)) and _v01_owned_trunc(node, rc) \
                and _v01_number_family(node.this, rc) == "int":
            return True  # X03 / X20 of P2 write CAST(TRUNC(..) AS INT) for the AVG and POWER of an integer
        if isinstance(node, exp.Distinct) and len(node.expressions) == 1:
            return _v01_pg_int(node.expressions[0], rc)
        if isinstance(node, exp.Subquery):
            query = node.this
            return isinstance(query, exp.Select) and len(query.expressions) == 1 \
                and _v01_pg_int(query.expressions[0].unalias(), rc)
        if isinstance(node, exp.Case):
            parts = [i.args.get("true") for i in node.args.get("ifs") or ()]
            if not node.meta_get("tsql_v01_guard"):
                parts.append(node.args.get("default"))
            return all(p is None or isinstance(p, exp.Null) or _v01_pg_int(p, rc) for p in parts)
        return False

    def _v01_exact_literal(node, dtype, rc):
        """The literal of a tinyint, smallint or bigint variable is SMALLINT or BIGINT on PostgreSQL (a bare integer
        literal is INTEGER there), and a char(n) text is CHAR(n) on Oracle (blank-padded comparison, as on SQL Server:
        Oracle XE compares the literal 'ab    ' with 'ab' as not equal, CAST('ab' AS CHAR(6)) as equal; measured).
        On PostgreSQL a char(n) literal stays text: bpchar loses its blanks in a text context (COALESCE with varchar,
        concatenation); an nchar literal keeps its
        N'..' for L04. The cast is marked, so that the literal readers of V01 (``_number``, ``_text``) still read the
        constant."""
        if node is None:
            return node
        T = exp.DataType.Type
        if (rc.postgres and dtype.this in (T.TINYINT, T.UTINYINT, T.SMALLINT, T.BIGINT)) or (
                rc.oracle and _v01_class(dtype) == "char" and isinstance(node, exp.Literal) and node.is_string):
            node = exp.Cast(this=node, to=_v01_target_type(dtype, rc))
            node.meta["tsql_v01_cast"] = True
        return node

    def _v01_bare(node):
        """The constant inside a marked V01 cast (``_v01_exact_literal``), else the node."""
        while isinstance(node, exp.Cast) and node.meta_get("tsql_v01_cast"):
            node = node.this
        return node

    def _v01_func(name, *args):
        node = exp.Anonymous(this=name, expressions=list(args))
        node.meta["tsql_raw"] = True
        return node

    # a value that takes the place of a variable (or of a V01 marker) is an operand of whatever holds that place:
    # sqlglot writes the tree as it is, so (x - 1) * 2 becomes x - 1 * 2 when the value x - 1 goes in unwrapped.
    # Every substitution goes through _v01_put, which wraps a value that is not atomic in parentheses (the Paren keeps
    # the type of the value, so the typed division of Oracle still sees an integer).
    V01_ATOMS = (exp.Literal, exp.National, exp.HexString, exp.BitString, exp.ByteString, exp.Null, exp.Boolean,
                 exp.Column, exp.Var, exp.Identifier, exp.Parameter, exp.Paren, exp.Subquery, exp.Func, exp.Window,
                 exp.Tuple, exp.Star, exp.Placeholder)

    def _v01_atom(value):
        """``value``, or ``(value)`` when it is not atomic (an operator, a comparison, a unary minus of a non-literal,
        a CASE is a function and stays as it is)."""
        if isinstance(value, V01_ATOMS) or (isinstance(value, exp.Neg) and isinstance(value.this, exp.Literal)):
            return value
        wrapped = exp.Paren(this=value)
        if value.meta_get("tsql_type") and isinstance(getattr(value, "type", None), exp.DataType):
            wrapped.meta["tsql_type"] = True
            wrapped.type = value.type.copy()
        elif getattr(value, "type", None) is not None:
            wrapped.type = value.type.copy()
        return wrapped

    def _v01_put(old, value):
        """The one substitution of V01: ``value`` takes the place of ``old`` (a Parameter or a V01 marker),
        wrapped by _v01_atom; returns the node that now holds the place."""
        new = _v01_atom(value)
        if isinstance(new, exp.Neg) and isinstance(old.parent, exp.Neg):
            new = exp.Paren(this=new)  # - -245 is ORA-00936 on Oracle: -(-245)
        old.replace(new)
        return new

    def _v01_null(dtype, rc, node=None):
        action = _v01_decide(dtype, "null", "null", rc, node=node)
        if action == "null_cast_time" and rc.oracle:
            rc.refuse("R25", node=node, detail="a time variable: %s" % V01_REASONS["time"])
        return _v01_typed(exp.Cast(this=exp.Null(), to=_v01_target_type(dtype, rc)), dtype)

    def _v01_pending(value, dtype, var, rc):
        """A value that V01 converts after P7 (when the type of its source is known): typed as the declared type
        for P7, resolved by ``_v01_sources``. Every copy of it (one per use of the variable) keeps the id of the
        assignment and the variable name."""
        node = exp.Anonymous(this="V01", expressions=[value])
        node.meta["tsql_raw"] = True
        node.meta["tsql_v01_pending"] = dtype.copy()
        rc.data["v01_ids"] = rc.data.get("v01_ids", 0) + 1
        node.meta["tsql_v01_id"] = rc.data["v01_ids"]
        node.meta["tsql_v01_var"] = var
        return _v01_typed(node, dtype)

    def _v01_depth(top):
        """The depth of each node under ``top``, as a sort key."""
        depths, stack = {}, [(top, 0)]
        while stack:
            node, depth = stack.pop()
            depths[id(node)] = depth
            stack.extend((child, depth + 1) for child in node.iter_expressions())
        return lambda node: depths.get(id(node), 0)

    def _v01_dead_values(rc):
        """A value that the statement never reads (an unread variable, or a value that a later assignment replaces)
        is still computed by SQL Server: a cell of the V01 table where SQL Server raises a conversion error (an int
        value into a date variable: Msg 206) is refused; any other error of that value gets W30."""
        if rc.schema is None or rc.schema.failed:
            return
        for var, value in rc.data.pop("v01_dead", ()):
            markers = [n for n in value.find_all(exp.Anonymous) if n.meta_get("tsql_v01_pending") is not None
                       and n.meta_get("tsql_v01_var") == var]
            if not markers:
                continue
            holder = exp.Select(expressions=[value.copy()])
            type_tree(holder, rc)
            _v01_bitwise(holder, rc)  # the operator errors of SQL Server (Msg 8117, 402) also in a value never read
            for node in holder.find_all(exp.Anonymous):
                dtype = node.meta_get("tsql_v01_pending")
                if dtype is None or node.meta_get("tsql_v01_var") != var:
                    continue
                source = node.expressions[0]
                if _v01_is_null(source):
                    continue
                family = "null" if _v01_null_query(source) else _v01_value_family(source, rc)
                cell = V01_TABLE.get(_v01_class(dtype), {}).get(("value", family))
                if isinstance(cell, tuple) and cell[1] == "error":
                    _v01_decide(dtype, "value", family, rc, node=source)

    def _v01_sources(root, rc):
        """After P7: each pending V01 value gets the form of its table cell, chosen by the type of its source. The
        deepest pending value goes first: a form that copies its source (the range guard, the bit CASE) then copies
        a source whose inner values (a variable that uses an earlier variable) are already decided. A pending value
        that is still left after that is refused (fail closed): the marker never reaches the SQL."""
        uses = None
        _v01_dead_values(rc)
        _v01_budget(root, "the statement", rc)
        for _ in range(2):
            pending = [n for n in root.find_all(exp.Anonymous) if n.meta_get("tsql_v01_pending") is not None]
            if not pending:
                _v01_bitwise(root, rc)
                return root
            if uses is None:  # the uses of each assignment, counted before a form copies a value
                uses = collections.Counter(n.meta_get("tsql_v01_id") for n in pending)
            for node in sorted(pending, key=_v01_depth(root), reverse=True):
                if node.parent is None and node is not root:
                    continue
                root = _v01_resolve(node, root, rc, uses)
            if not any(n.meta_get("tsql_v01_pending") is not None for n in root.find_all(exp.Anonymous)):
                _v01_bitwise(root, rc)
                return root
        rc.refuse("R25", detail="internal: a V01 value is left without a form")
        return root

    def _v01_resolve(node, root, rc, uses):
        dtype = node.meta_get("tsql_v01_pending")
        source = _v01_bitwise(node.expressions[0], rc)
        if _v01_is_null(source):
            new = _v01_null(dtype, rc, node=source)
        else:
            family = "null" if _v01_null_query(source) else _v01_value_family(source, rc)
            action = _v01_decide(dtype, "value", family, rc, node=source)
            # K13: every copy of one assignment has the same source; its random count is counted once per assignment
            counted = rc.data.setdefault("v01_random_counts", {})
            key = node.meta_get("tsql_v01_id")
            if key not in counted:
                counted[key] = tsql_expr.volatile_counts(source)
            randoms, sequences = counted[key]
            rc.data["v01_rows"] = node.meta_get("tsql_v01_var") if node.meta_get("tsql_v01_rows") else None
            source = _v01_int_parts(source, rc, _v01_class(dtype))
            rc.data["v01_copied"] = False
            new = _v01_build(action, source, dtype, family, rc)
            rc.data["v01_rows"] = None
            after = tsql_expr.volatile_counts(new)
            copied = randoms and (rc.data["v01_copied"] or after[0] > randoms)
            if randoms and (not isinstance(source, exp.Subquery) or uses[node.meta_get("tsql_v01_id")] > 1 or copied):
                # a form that names the value more than once (the range guard, the bit CASE) is refused too: the
                # fence of the inline view of _v01_once kept both planners from merging it in the measured plans, but
                # neither target documents that it computes such a view once, so a random value is not trusted there
                rc.refuse("R25", node=source, detail=V01_RANDOM % ("@" + (node.meta_get("tsql_v01_var") or "?")))
            if sequences and (_v01_reads_rows(node) or (rc.postgres and (uses[key] > 1 or after[1] > sequences))):
                rc.refuse("R25", node=source, detail=V01_SEQUENCE % ("@" + (node.meta_get("tsql_v01_var") or "?")))
        if node.meta_get("tsql_v01_value"):
            new.meta["tsql_v01_value"] = True  # the built form is still the value of a variable (_value_node)
        new.meta["tsql_v01_done"] = True  # its parts were checked (the operator pass does not enter it again)
        if node is root:
            return new
        _v01_put(node, new)
        return root

    # ~, &, | and ^ compute on the two's complement of an integer type, with the result of SQL Server on both
    # targets: ~ on bit is NOT (1 - x), on tinyint 255 - x (unsigned), on smallint, int and bigint -1 - x (no overflow:
    # ~(-2^63) is 2^63 - 1); a & b is BITAND(a, b) on Oracle (two's complement up to 64 bits, measured), a | b is
    # a + b - BITAND(a, b) and a ^ b is a + b - 2 * BITAND(a, b); PostgreSQL keeps & | # on integers (a bit column is
    # boolean there: CAST to INT first). The result has the type of SQL Server (bit & bit is bit, else the wider
    # integer type). A value whose type is not an integer type (SQL Server Msg 402 or 8117) or is not known is
    # refused, and so are the operator errors of SQL Server on typed values: unary minus of a bit (Msg 8117),
    # bit + - * / bit and % of a float (Msg 402). The pass runs on each V01 source before its family is read and on
    # the statement after the V01 forms.
    V01_BIT_RANK = ("bit", "tinyint", "smallint", "int", "bigint")
    V01_BIT_TYPES = {exp.DataType.Type.BIT: "bit", exp.DataType.Type.BOOLEAN: "bit", exp.DataType.Type.TINYINT: "tinyint",
                     exp.DataType.Type.UTINYINT: "tinyint", exp.DataType.Type.SMALLINT: "smallint",
                     exp.DataType.Type.INT: "int", exp.DataType.Type.BIGINT: "bigint",
                     exp.DataType.Type.FLOAT: "float", exp.DataType.Type.DOUBLE: "float",
                     exp.DataType.Type.DECIMAL: "decimal", exp.DataType.Type.MONEY: "decimal",
                     exp.DataType.Type.SMALLMONEY: "decimal"}
    V01_BIT_SQL = {"bit": "BIT", "tinyint": "TINYINT", "smallint": "SMALLINT", "int": "INT", "bigint": "BIGINT"}
    V01_BITWISE = (exp.BitwiseNot, exp.BitwiseAnd, exp.BitwiseOr, exp.BitwiseXor)
    V01_OPERATOR_ERROR = ("SQL Server raises Msg %s for this operator on these types (%s); the target would compute a "
                          "value. CAST the operand in the query")

    def _v01_tsql_kind(node, rc):
        """The T-SQL type class of a value for the operator rules: bit, tinyint, smallint, int, bigint, decimal,
        float, text, or None when it is not known."""
        if node.meta_get("tsql_type") and isinstance(getattr(node, "type", None), exp.DataType):
            return V01_BIT_TYPES.get(node.type.this, "other")
        if isinstance(node, (exp.Paren, exp.Alias)):
            return _v01_tsql_kind(node.this, rc)
        if isinstance(node, exp.Column):
            info = rc.column(node)
            if info is not None and info.tsql:
                word = re.match(r"\s*(\w+)", info.tsql.lower())
                name = word.group(1) if word else ""
                return {"real": "float", "numeric": "decimal", "money": "decimal", "smallmoney": "decimal"}.get(
                    name, name if name in V01_BIT_RANK + ("float", "decimal") else "other")
            return V01_BIT_TYPES.get(node.type.this) if isinstance(node.type, exp.DataType) else None
        if isinstance(node, exp.Literal):
            if node.is_string:
                return "text"
            digits = node.name or ""
            if re.search(r"[eE]", digits):
                return "float"
            if node.meta_get("tsql_money") or node.meta_get("tsql_v01_money"):
                return "decimal"  # a money literal ($10, B08)
            return "int" if digits.isdigit() and int(digits) < 2 ** 31 else "decimal"
        if isinstance(node, exp.Neg):
            return _v01_tsql_kind(node.this, rc)
        if isinstance(node, (exp.Cast, exp.TryCast)):
            return V01_BIT_TYPES.get(node.to.this, "other")
        if isinstance(node, exp.Convert) and isinstance(node.this, exp.DataType):
            return V01_BIT_TYPES.get(node.this.this, "other")
        if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
            # a NULL literal is an int on SQL Server (@v %= NULL is @v % NULL)
            kinds = ["int" if k == "null" else k for k in (_v01_tsql_kind(node.this, rc),
                                                             _v01_tsql_kind(node.expression, rc))]
            if None in kinds:
                return None
            for kind in ("other", "text", "float", "decimal"):
                if kind in kinds:
                    return kind
            return max(("int" if k == "bit" else k for k in kinds), key=V01_BIT_RANK.index)
        if isinstance(node, exp.Subquery):
            query = node.this
            while isinstance(query, (exp.Subquery, exp.Paren)):  # ((SELECT ..)) of a compound SET
                query = query.this
            if isinstance(query, exp.Select) and len(query.expressions) == 1:
                return _v01_tsql_kind(query.expressions[0].unalias(), rc)
            return None
        if isinstance(node, (exp.Count, exp.Length, exp.Ascii, exp.StrPosition, exp.DateDiff, exp.Year, exp.Month,
                             exp.Day, exp.Extract)):
            return "int"
        if isinstance(node, exp.Sum):
            kind = _v01_tsql_kind(node.this, rc)
            return "int" if kind in ("bit", "tinyint", "smallint") else kind
        if isinstance(node, exp.Avg):
            kind = _v01_tsql_kind(node.this, rc)
            return "int" if kind in ("tinyint", "smallint") else kind
        if isinstance(node, (exp.Min, exp.Max, exp.Abs, exp.Window)):
            return _v01_tsql_kind(node.this, rc)
        if isinstance(node, exp.Distinct) and len(node.expressions) == 1:
            return _v01_tsql_kind(node.expressions[0], rc)
        if isinstance(node, exp.Case):
            kinds = [_v01_tsql_kind(i.args.get("true"), rc) for i in node.args.get("ifs") or ()]
            if node.args.get("default") is not None and not isinstance(node.args["default"], exp.Null):
                kinds.append(_v01_tsql_kind(node.args["default"], rc))
            kinds = [k for k in kinds if k != "null"]
            if not kinds or None in kinds or any(k not in V01_BIT_RANK for k in kinds):
                return None
            return max(kinds, key=V01_BIT_RANK.index)
        if isinstance(node, exp.Null):
            return "null"
        return None

    V01_OPERATOR_SIGNS = {exp.Add: "+", exp.Sub: "-", exp.Mul: "*", exp.Div: "/", exp.Mod: "%"}

    def _v01_operator_error(item, rc):
        """The operator errors of SQL Server on typed values: unary minus of a bit (Msg 8117), bit + - * /
        bit and % of a float (Msg 402)."""
        if isinstance(item, exp.Neg):
            if _v01_tsql_kind(item.this, rc) == "bit":
                rc.refuse("R25", node=item, detail=V01_OPERATOR_ERROR % ("8117", "unary minus of a bit"))
            operand = _v01_unparen(item.this)
            dtype = operand.to if isinstance(operand, exp.Cast) else getattr(operand, "type", None) \
                if operand.meta_get("tsql_type") else None
            if (isinstance(operand, exp.Literal) and operand.is_string) or (
                    isinstance(dtype, exp.DataType) and dtype.this in V01_TEXT_TYPES):
                # SQL Server: Msg 8117 (Operand data type nchar is invalid for minus operator); Oracle converts the
                # text (fuzzer seed 372185970: -@a with @a nchar(4) = 1 gave -1)
                rc.refuse("R25", node=item, detail=V01_OPERATOR_ERROR % ("8117", "unary minus of a text"))
            return
        if not isinstance(item, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
            return
        kinds = (_v01_tsql_kind(item.this, rc), _v01_tsql_kind(item.expression, rc))
        if kinds == ("bit", "bit"):
            rc.refuse("R25", node=item, detail=V01_OPERATOR_ERROR % ("402", "bit and bit"))
        if isinstance(item, exp.Mod) and "float" in kinds:
            rc.refuse("R25", node=item, detail=V01_OPERATOR_ERROR % ("402", "% of a float"))

    V01_TEXT_TYPES = frozenset({exp.DataType.Type.CHAR, exp.DataType.Type.NCHAR, exp.DataType.Type.VARCHAR,
                                exp.DataType.Type.NVARCHAR, exp.DataType.Type.TEXT})

    def _v01_unparen(node):
        while isinstance(node, exp.Paren):
            node = node.this
        return node

    def _v01_bit_operand(node, rc):
        """The operand as an integer of the target: a bit column (boolean on PostgreSQL) gets CAST to INT there."""
        value = node.copy()
        bare = value
        while isinstance(bare, exp.Paren):
            bare = bare.this
        if rc.postgres and (isinstance(bare, exp.Column) or (
                isinstance(bare, (exp.Cast, exp.TryCast))
                and bare.to.this in (exp.DataType.Type.BIT, exp.DataType.Type.BOOLEAN))) \
                and _v01_tsql_kind(value, rc) == "bit":
            value = exp.Cast(this=value, to=exp.DataType.build("INT"))
        return _v01_atom(value)

    def _v01_null_folds(value, kinds, rc):
        """True when the target folds ``NULL op value`` to NULL without computing ``value`` while SQL Server computes
        it and can raise its error: a POWER or a range guard in it (Msg 232, 220, 8115), or a text that SQL Server
        converts to the number of the other operand and that is not a number literal (Msg 245, 8114: SET @v -=
        '2024-02-29' with @v NULL). Oracle folds every such operation, and so does PostgreSQL: it folds a strict
        operator with a NULL constant at plan time, and the error branches of the run-time errors wait for the run
        time, so a constant value is lost there too."""
        raises = any(isinstance(n, exp.Pow) or n.meta_get("tsql_v01_guard") for n in value.find_all(exp.Case, exp.Pow))
        if not raises and "text" in kinds and set(kinds) & (set(V01_BIT_RANK) | {"decimal", "float"}):
            # (a text against a typed NULL number; text + text is a concatenation)
            bare = _v01_unparen(value)
            number = r"\s*[+-]?\d+\s*" if not set(kinds) & {"decimal", "float"} else r"\s*[+-]?(\d+\.?\d*|\.\d+)\s*"
            raises = not (isinstance(bare, exp.Literal) and bare.is_string and re.fullmatch(number, bare.name))
        return raises

    def _v01_bitwise(node, rc):
        """The ~ & | ^ nodes of ``node`` (deepest first) and the operator errors; returns the node
        that holds the place of ``node``."""
        kinds_of = V01_BITWISE + (exp.Neg, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)
        found = [n for n in node.walk(prune=lambda n: n is not node and n.meta_get("tsql_v01_done"))
                 if isinstance(n, kinds_of)]
        for item in sorted(found, key=_v01_depth(node), reverse=True):
            if item.meta_get("tsql_v01_bit") or (item is not node and item.parent is None):
                continue
            _v01_operator_error(item, rc)
            if isinstance(item, exp.Neg):
                continue
            if not isinstance(item, V01_BITWISE):
                kinds = (_v01_tsql_kind(item.this, rc), _v01_tsql_kind(item.expression, rc))
                if isinstance(item, exp.Div) and all(k in V01_BIT_RANK for k in kinds):
                    # an integer division of SQL Server: an operand that P7 did not type (a parenthesised subquery of a
                    # compound SET: @v /= (SELECT ..)) gets its integer type, so the typed division of Oracle
                    # truncates (5 / 87 is 0 on SQL Server)
                    for operand, kind in zip((item.this, item.expression), kinds):
                        if not operand.is_type(*exp.DataType.INTEGER_TYPES):
                            operand.type = exp.DataType.build(V01_BIT_SQL["int" if kind == "bit" else kind])
                others = [o for o in (item.this, item.expression) if not _v01_is_null(_v01_unparen(o))]
                if len(others) == 1 and _v01_null_folds(others[0], kinds, rc):
                    # Oracle folds NULL - x to NULL and never computes x: a range guard in x cannot raise there, where
                    # SQL Server raises the error of x (NULL - POWER(2, 40) is Msg 232; the G1 guard of a POWER comes
                    # after this pass, so a POWER counts as a guard); PostgreSQL folds it too when x is not constant
                    rc.refuse("R25", node=item, detail="NULL %s a value that SQL Server computes and can raise an error "
                                                       "for; %s folds the NULL and never computes it. Remove the "
                                                       "NULL operand" % (V01_OPERATOR_SIGNS.get(type(item), "op"),
                                                                         "Oracle" if rc.oracle else "PostgreSQL"))
                if set(kinds) <= {"tinyint", "smallint"} and not isinstance(item, (exp.Div, exp.Mod)) and any(
                        o.meta_get("tsql_type") for o in (_v01_unparen(item.this), _v01_unparen(item.expression))):
                    # SQL Server computes tinyint and smallint arithmetic in that type (200 + 200 as tinyint is
                    # Msg 8115); the targets compute wider, so the result gets the range guard of its type
                    kind = max(kinds, key=V01_BIT_RANK.index)
                    dtype = exp.DataType.build(V01_BIT_SQL[kind])
                    guarded = _v01_typed(_v01_once(item.copy(), lambda v: _v01_guard(v, dtype, None), rc), dtype)
                    guarded.meta["tsql_v01_bit"] = True
                    if item is node:
                        node = guarded
                    else:
                        _v01_put(item, guarded)
                continue
            operands = [item.this] if isinstance(item, exp.BitwiseNot) else [item.this, item.expression]
            kinds = [_v01_tsql_kind(o, rc) for o in operands]
            if any(k not in V01_BIT_RANK for k in kinds):
                shown = ", ".join(k or "not known" for k in kinds)
                rc.refuse("R25", node=item, detail="the operator %s needs integer values (SQL Server raises Msg 402 or "
                                                   "8117 for other types; the type here: %s); CAST the operand to an "
                                                   "integer type in the query" % (
                                                       {exp.BitwiseNot: "~", exp.BitwiseAnd: "&", exp.BitwiseOr: "|",
                                                        exp.BitwiseXor: "^"}[type(item)], shown))
            kind = max(kinds, key=V01_BIT_RANK.index)
            ints = [_v01_bit_operand(o, rc) for o in operands]
            if rc.oracle and isinstance(item, (exp.BitwiseOr, exp.BitwiseXor)) and any(
                    _v01_randoms(o) for o in operands):
                rc.refuse("R25", node=item, detail=V01_RANDOM % "the operand of | or ^")
            if isinstance(item, exp.BitwiseNot):
                top = {"bit": 1, "tinyint": 255}.get(kind)
                left = exp.Literal.number(top) if top is not None else exp.Neg(this=exp.Literal.number(1))
                new = exp.Sub(this=left, expression=ints[0])
            elif rc.postgres:
                new = type(item)(this=ints[0], expression=ints[1])
            else:
                band = _v01_func("BITAND", ints[0].copy(), ints[1].copy())
                if isinstance(item, exp.BitwiseAnd):
                    new = band
                elif isinstance(item, exp.BitwiseOr):
                    new = exp.Sub(this=exp.Add(this=ints[0], expression=ints[1]), expression=band)
                else:
                    new = exp.Sub(this=exp.Add(this=ints[0], expression=ints[1]),
                                  expression=exp.Mul(this=exp.Literal.number(2), expression=band))
            new.meta["tsql_v01_bit"] = True
            new = _v01_typed(new, exp.DataType.build(V01_BIT_SQL[kind]))
            if item is node:
                node = _v01_atom(new)
                node.meta["tsql_v01_bit"] = True
            else:
                _v01_put(item, new).meta["tsql_v01_bit"] = True
            rc.applied("V01")
        return node

    # a random value (RAND, NEWID, NEWSEQUENTIALID, CRYPT_GEN_RANDOM, also a TOP 1 .. ORDER BY NEWID()) is
    # computed once by SQL Server. On both targets an uncorrelated scalar subquery runs once per statement (Oracle
    # scalar subquery caching, the PostgreSQL InitPlan; measured), a bare function runs at each use and each row.
    # So the value is translated only when it is a scalar subquery that the statement uses once and whose form names
    # it once (the range guard and the bit CASE name it more than once: since G3 through the inline view of
    # _v01_once, which sets v01_copied). The clock functions are not random: SYSDATE,
    # SYSTIMESTAMP, CURRENT_TIMESTAMP, LOCALTIMESTAMP (Oracle) and now(), CURRENT_TIMESTAMP, LOCALTIMESTAMP
    # (PostgreSQL) keep one value in a statement (measured).
    V01_RANDOM = ("the value of %s is random (RAND, NEWID or ORDER BY NEWID()): SQL Server computes it once, the "
                  "target would compute it again at each use or row; use a scalar subquery value once, in a "
                  "variable of the type of that value")
    V01_RANDOM_WHERE = ("the WHERE of SELECT @a = .. without FROM is random (RAND or NEWID): SQL Server tests it once "
                        "for all the variables, the target would test it again for each variable and at each use; "
                        "assign the variables without the random WHERE")
    V01_RANDOM_ROW = ("SELECT @a = .., @b = .. reads a random row (RAND, NEWID or ORDER BY NEWID()): SQL Server assigns "
                      "every variable from the same row, the target would pick a row for each variable; assign one "
                      "variable, or order the rows by a column")

    V01_SEQUENCE = ("the value of %s is a sequence value (NEXT VALUE FOR): SQL Server takes one value for the "
                    "variable, the target would take a new value at each use or row; name the variable once, in a "
                    "statement that reads no rows")

    def _v01_randoms(node):
        """The random values of ``node`` (RAND, NEWID, ORDER BY NEWID(), NEWSEQUENTIALID, CRYPT_GEN_RANDOM), counted by
        the one counter of volatile values (``tsql_expr.volatile_counts``: with the holes of a DateSql)."""
        return tsql_expr.volatile_counts(node)[0]

    def _v01_reads_rows(node):
        """True when the place of a V01 value is evaluated once for each row of a statement: inside a SELECT with a
        FROM clause, or in an UPDATE, DELETE or MERGE. A variable whose value holds NEXT VALUE FOR is refused there on
        both targets (each row takes a new value, SQL Server one value for the
        variable), and on PostgreSQL also when the statement names it more than once or its form copies it (nextval()
        is new at each name; Oracle gives every NEXTVAL of one row the same value)."""
        parent = node.parent
        while parent is not None:
            if isinstance(parent, (exp.Update, exp.Delete, exp.Merge)) or (
                    isinstance(parent, exp.Select) and parent.args.get("from_") is not None):
                return True
            parent = parent.parent
        return False

    # SQL Server types AVG of an integer value as an integer (it truncates toward zero: AVG of 3 and 2 is 2), and
    # POWER of an integer first argument too (POWER(10, -2) is 0, POWER(5, 0.5) is 2); the targets keep the fraction.
    # The classes that keep an integer value as it is (int, bit, the text classes) get TRUNC of each such AVG, before
    # the expression around it (AVG(qty) * 2 is 4 on SQL Server, TRUNC(AVG(qty) * 2) would be 5); an AVG that is the
    # function of a window gets TRUNC around the window (TRUNC(AVG(x)) OVER (..) is not SQL). A POWER of an integer
    # first argument is truncated in every class (a decimal, money or float variable reads the int value too). A
    # decimal, money or float variable gets the value of a plain AVG, and POWER of a decimal first argument keeps its
    # value. While P2 registers X03 or X20 and the rule is on, G1 leaves that part to it,
    # and G1 never puts a second TRUNC around a value that a TRUNC already holds.
    V01_INT_CLASSES = ("int", "bit", "varchar", "char", "text_max")
    V01_TRUNC_RULES = {exp.Avg: "X03", exp.Pow: "X20"}
    P9_RULE_IDS = frozenset(getattr(rule, "id", None) for rule in P9_RULES)

    def _v01_truncated(node):
        parent = node.parent
        while isinstance(parent, exp.Paren):
            parent = parent.parent
        return isinstance(parent, exp.Anonymous) and (parent.name or "").upper() == "TRUNC"

    def _v01_int_parts(source, rc, cls):
        for part in list(source.find_all(exp.Avg, exp.Pow)):
            if _v01_owned_trunc(part, rc):
                if isinstance(part, exp.Pow) and not _v01_in_aggregate(part) \
                        and _v01_number_family(part.this, rc) == "int":
                    # X20 of P2 writes the int form of this POWER with the range check of each row (PostgreSQL: CAST
                    # AS INT; Oracle: its range guard), as the G1 guard does: the same row-guard rule (open
                    # question 2 of P1 A sorted TOP or last-row assignment is refused)
                    _v01_guard_check(rc)
                continue
            if isinstance(part, exp.Avg) and cls not in V01_INT_CLASSES:
                continue
            if part.meta_get("tsql_v01_trunc") or _v01_number_family(part.this, rc) != "int" \
                    or (part is not source and part.parent is None):
                continue
            part.meta["tsql_v01_trunc"] = True
            node = part.parent if isinstance(part.parent, exp.Window) and part.parent.this is part else part
            if _v01_truncated(node):
                continue
            wrapped = _v01_int_trunc(part, node.copy(), rc)
            if node is source:
                return wrapped
            _v01_put(node, wrapped)
        return source

    def _v01_owned_trunc(part, rc):
        """True when P2 owns the integer form of this AVG or POWER: G1
        adds no TRUNC of its own."""
        owner = V01_TRUNC_RULES[type(part)]
        return owner in P9_RULE_IDS and rc.enabled(owner)

    def _v01_int_trunc(part, value, rc):
        """The TRUNC of G1 has the integer type of SQL Server (AVG and POWER of an int, smallint or tinyint value
        are int, of a bigint value bigint), so the division rule of the target makes an integer division over it
        (TRUNC(AVG(DISTINCT qty)) / 2 is 6 on SQL Server, 6.5 as a numeric division): PostgreSQL gets a CAST to that
        type (TRUNC first, so the CAST does not round), Oracle the type on the node (sqlglot writes
        CAST(TRUNC(a / b) AS INT) for a typed integer division). POWER can leave that type (POWER(2, 40) is
        Msg 232): PostgreSQL raises the overflow in the CAST, Oracle in the range guard."""
        arg = part.this.expressions[0] if isinstance(part.this, exp.Distinct) and part.this.expressions \
            else part.this
        width = exp.DataType.build("BIGINT" if _v01_bigint(arg, rc) else "INT")
        if isinstance(part, exp.Pow) and not _v01_in_aggregate(part):
            _v01_guard_check(rc)  # the overflow of POWER is a range check of each row (both targets compute an
            # aggregate argument for each row)
        new = _v01_func("TRUNC", value)
        if rc.postgres:
            new = exp.Cast(this=new, to=width.copy())
        elif isinstance(part, exp.Pow):
            new = _v01_typed(new, width)
            new = _v01_guard(new, width, None)
        return _v01_typed(new, width)

    def _v01_in_aggregate(node):
        """True when ``node`` is inside an aggregate of its own SELECT."""
        parent = node.parent
        while parent is not None and not isinstance(parent, exp.Select):
            if isinstance(parent, exp.AggFunc):
                return True
            parent = parent.parent
        return False

    def _v01_bigint(node, rc):
        """True when ``node`` has the T-SQL type bigint (a column, a CAST, a typed value)."""
        if isinstance(node, (exp.Paren, exp.Neg)):
            return _v01_bigint(node.this, rc)
        if isinstance(node, (exp.Cast, exp.TryCast)):
            return node.to.this == exp.DataType.Type.BIGINT
        if isinstance(node, exp.Column):
            info = rc.column(node)
            if info is not None and info.tsql:
                return info.tsql.strip().lower().startswith("bigint")
        dtype = getattr(node, "type", None)
        return isinstance(dtype, exp.DataType) and dtype.this == exp.DataType.Type.BIGINT

    INT_DIGITS = {exp.DataType.Type.TINYINT: 3, exp.DataType.Type.UTINYINT: 3, exp.DataType.Type.SMALLINT: 6,
                  exp.DataType.Type.INT: 11, exp.DataType.Type.BIGINT: 20}

    V01_ROWS_GUARD = ("{var} gets one row of a SELECT assignment over more rows (TOP n, or the last row), and the "
                      "type of the value can hold values outside the range of the declared type: SQL Server can "
                      "convert the value of every row before it takes that row (it does when it sorts the rows) and "
                      "stops on the first one out of the range, the target converts only the row that it assigns; "
                      "assign it from an aggregate or from a WHERE on a unique key, or declare a type that holds every "
                      "value")

    def _v01_guard_check(rc):
        """A range guard in the value of a SELECT assignment that takes one row of more rows would test only that row:
        refused."""
        if rc.data.get("v01_rows"):
            rc.refuse("R25", detail=V01_ROWS_GUARD.format(var="@" + rc.data["v01_rows"]))

    def _v01_range_of(text):
        """(low, high) of a T-SQL type text (int types, decimal(p, s), numeric(p, s), money, smallmoney, bit), or
        None."""
        found = re.match(r"\s*(\w+)\s*(?:\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\))?", (text or "").lower())
        if not found:
            return None
        name, precision, scale = found.group(1), found.group(2), found.group(3)
        kinds = {"tinyint": exp.DataType.Type.TINYINT, "smallint": exp.DataType.Type.SMALLINT,
                 "int": exp.DataType.Type.INT, "integer": exp.DataType.Type.INT, "bigint": exp.DataType.Type.BIGINT}
        if name in kinds:
            low, high = INT_RANGES[kinds[name]]
            return Decimal(low), Decimal(high)
        if name == "bit":
            return Decimal(0), Decimal(1)
        if name in ("money", "smallmoney"):
            limit = MONEY_LIMITS[exp.DataType.Type.MONEY if name == "money" else exp.DataType.Type.SMALLMONEY]
            return -limit - Decimal("0.0001"), limit
        if name in ("decimal", "numeric") and precision:
            p, sc = int(precision), int(scale or 0)
            top = Decimal(10) ** (p - sc) - Decimal(1).scaleb(-sc)
            return -top, top
        return None

    def _v01_source_range(node, rc):
        """The range of the values that ``node`` can hold by its type (a catalogue column, a typed value, a
        CAST, a literal, MIN, MAX or ABS of them, the one value of a scalar subquery), or None."""
        while isinstance(node, (exp.Paren, exp.Alias)) or (isinstance(node, exp.Subquery) and isinstance(
                node.this, exp.Select) and len(node.this.expressions) == 1):
            node = node.this if not isinstance(node, exp.Subquery) else node.this.expressions[0]
        if isinstance(node, (exp.Min, exp.Max)):
            return _v01_source_range(node.this, rc)
        if isinstance(node, exp.Abs):
            inner = _v01_source_range(node.this, rc)
            return (Decimal(0), max(abs(inner[0]), abs(inner[1]))) if inner else None
        if isinstance(node, exp.Neg):
            inner = _v01_source_range(node.this, rc)
            return (-inner[1], -inner[0]) if inner else None
        if isinstance(node, exp.Literal) and not node.is_string:
            value = _number(node)
            return (value, value) if value is not None else None
        if isinstance(node, exp.Column):
            info = rc.column(node)
            return _v01_range_of(info.tsql) if info is not None else None
        if isinstance(node, (exp.Cast, exp.TryCast)) or node.meta_get("tsql_type"):
            dtype = node.to if isinstance(node, (exp.Cast, exp.TryCast)) else node.type
            if isinstance(dtype, exp.DataType):
                return _v01_range_of(dtype.sql(dialect="tsql"))
        return None

    def _v01_fits(source, dtype, rc, margin):
        """True when every value of the type of ``source`` (moved by at most ``margin`` by the rounding of the form)
        lies in the range of the declared type, so the form needs no range guard (and a last-row assignment is not
        refused)."""
        found = _v01_source_range(source, rc)
        own = _v01_range_of(dtype.sql(dialect="tsql"))
        return found is not None and own is not None and own[0] <= found[0] - margin and found[1] + margin <= own[1]

    def _v01_scale(text):
        """The scale of a decimal / numeric type text, 0 for an integer type, or None."""
        found = re.match(r"\s*(\w+)\s*(?:\(\s*\d+\s*(?:,\s*(\d+)\s*)?\))?", (text or "").lower())
        if not found:
            return None
        if found.group(1) in ("tinyint", "smallint", "int", "integer", "bigint", "bit"):
            return 0
        return int(found.group(2) or 0) if found.group(1) in ("decimal", "numeric") else None

    def _v01_type_fits(source, dtype, rc):
        """True when every value of the source lies in the range of the decimal(p, s) ``dtype`` after the rounding to
        s places (moved by half a unit of the last place when the source has more places): by ``_v01_fits`` (the
        catalogue range) or by the type of the source (``_v01_source_type``: the last-row or TOP form of a SELECT
        assignment reads a column of its own view, whose type P7 gives)."""
        text = dtype.sql(dialect="tsql")
        scale = _v01_scale(text) or 0
        half = Decimal(1).scaleb(-scale) / 2
        if _v01_fits(source, dtype, rc, half):
            return True
        stype = _v01_source_type(source)
        stext = stype.sql(dialect="tsql") if isinstance(stype, exp.DataType) else None
        found, own = _v01_range_of(stext), _v01_range_of(text)
        sscale = _v01_scale(stext)
        margin = Decimal(0) if sscale is not None and sscale <= scale else half
        return found is not None and own is not None and own[0] <= found[0] - margin and found[1] + margin <= own[1]

    V01_INT_DATE_PARTS = (exp.Year, exp.Month, exp.Day, exp.Extract, exp.DateDiff)

    def _v01_source_type(source):
        """The T-SQL type of a value for the range and width rules: P7's type, except that YEAR, MONTH, DAY, DATEPART
        and DATEDIFF are int on SQL Server (K11: sqlglot types YEAR as TINYINT, so a tinyint variable got no range
        guard for YEAR(order_date) = 2024, which is Msg 220 on SQL Server)."""
        node = source
        while True:
            if isinstance(node, exp.Paren):
                node = node.this
            elif isinstance(node, exp.Subquery) and isinstance(node.this, exp.Select) \
                    and len(node.this.expressions) == 1:
                node = node.this.expressions[0].unalias()
            else:
                break
        if isinstance(node, V01_INT_DATE_PARTS) or (
                isinstance(node, exp.Anonymous) and (node.meta_get("tsql") or node.name).upper() in V01_INT_NAMES):
            return exp.DataType.build("INT")
        return getattr(source, "type", None)

    def _v01_build(action, source, dtype, family, rc):
        """The target form of a "value" cell of the V01 table (source: the value node, moved into the form). A real
        variable (float(1..24)) holds the binary32 of its value: every
        value is ``CAST(v AS real)`` (``_v01_target_type``), also a float value that the table keeps, so the
        conversion owner rounds it to binary32 or refuses the source that its table does not certify."""
        target = _v01_target_type(dtype, rc)
        if action in ("null_cast", "null_cast_time"):
            if action == "null_cast_time" and rc.oracle:
                rc.refuse("R25", node=source, detail="a time variable: %s" % V01_REASONS["time"])
            return _v01_typed(exp.Cast(this=source, to=target), dtype)
        if action == "keep" and _v01_real(dtype):
            return _v01_typed(exp.Cast(this=source, to=target), dtype)
        if action == "keep" and _v01_class(dtype) == "float" and _v01_real(tsql_expr.sql_type(source)):
            return _v01_typed(exp.Cast(this=source, to=target), dtype)
        if action == "keep":
            stype = _v01_source_type(source)
            # an integer value of a type that P7 does not give (AVG, POWER, a division: DOUBLE) can be any bigint
            srange = INT_RANGES.get(stype.this if stype is not None else None, INT_RANGES[exp.DataType.Type.BIGINT])
            if _v01_class(dtype) == "int" and not (INT_RANGES[dtype.this][0] <= srange[0]
                                                   and srange[1] <= INT_RANGES[dtype.this][1]):
                _v01_guard_check(rc)
                # the guard keeps the value of its source (its ELSE only raises): integral when the source is
                integral = rc.postgres and _v01_pg_int(source, rc)
                return _v01_typed(_v01_exact(_v01_once(source, lambda v: _v01_guard(v, dtype, None), rc), dtype, rc,
                                             integral=integral), dtype)  # narrower
            if _v01_class(dtype) == "date" and rc.postgres and not _v01_pg_date(source):
                # a date value of SQL Server whose PostgreSQL form can be a timestamp (DATEADD writes + INTERVAL)
                return _v01_typed(exp.Cast(this=source, to=exp.DataType.build("DATE")), dtype)
            return _v01_typed(_v01_exact(source, dtype, rc), dtype)  # an integer or bit value
        if action == "cast":
            if dtype.this in MONEY_LIMITS and _v01_fits(source, dtype, rc, Decimal(0)):
                # a value whose type cannot leave the money range (decimal(12,2), money) needs no guard
                return _v01_typed(exp.Cast(this=source, to=target), dtype)
            if dtype.this in MONEY_LIMITS:  # SQL Server Msg 8115 above the limit
                _v01_guard_check(rc)
                return _v01_typed(_v01_once(source, lambda v: _v01_guard(v, dtype, target), rc), dtype)
            if dtype.this == exp.DataType.Type.DECIMAL and not _v01_type_fits(source, dtype, rc):
                # a decimal(p, s) that can overflow (Msg 8115): the CAST raises for the assigned row only; SQL Server
                # converts every row of a TOP n or last-row assignment (fuzzer gate seed 4198551529: TOP (2) @a =
                # CONVERT(int, unit_price) with @a decimal(6,3))
                _v01_guard_check(rc)
            return _v01_typed(exp.Cast(this=source, to=target), dtype)
        if action == "cast_int":
            # a bit (boolean on PostgreSQL, which casts it to INT only) to an integer type
            return _v01_typed(_v01_exact(exp.Cast(this=source, to=exp.DataType.build("INT")), dtype, rc), dtype)
        if action in ("trunc_int", "round_int"):
            # an integer type truncates toward zero (CAST alone rounds on both targets); money -> integer rounds half
            # away from zero on SQL Server (measured: $2.5 -> 3, -$15.5 -> -16; Oracle and PostgreSQL ROUND do the same)
            def rounded(value):
                # an integer value (typed bigint): the X05 rule of P2 (CAST of a non-integer AS int) adds no second
                # TRUNC around it
                node = _v01_func("TRUNC", value) if action == "trunc_int" else \
                    _v01_func("ROUND", value, exp.Literal.number(0))
                return _v01_typed(node, build_type("bigint"))
            if _v01_guarded(dtype, rc) and not _v01_fits(source, dtype, rc, Decimal("0.5")):
                _v01_guard_check(rc)
                return _v01_typed(_v01_exact(_v01_once(source, lambda v: _v01_guard(rounded(v), dtype, target), rc),
                                             dtype, rc), dtype)
            return _v01_typed(exp.Cast(this=rounded(source), to=target), dtype)
        if action == "bit_case":
            def case(value):
                return exp.Case(ifs=[exp.If(this=exp.NEQ(this=value, expression=exp.Literal.number(0)),
                                            true=exp.Literal.number(1)),
                                     exp.If(this=exp.EQ(this=value.copy(), expression=exp.Literal.number(0)),
                                            true=exp.Literal.number(0))])
            return _v01_typed(_v01_once(source, case, rc), dtype)
        if action == "date_trunc":
            # DATE drops the time: Oracle CAST AS DATE keeps it, TRUNC drops it
            new = _v01_func("TRUNC", source) if rc.oracle else exp.Cast(this=source, to=exp.DataType.build("DATE"))
            return _v01_typed(new, dtype)
        if action == "date_trunc_strict":
            # a source of unknown type: forms that raise an error for a text source (PostgreSQL CAST AS DATE would
            # read the text with its DateStyle, not with the DATEFORMAT of SQL Server)
            if rc.oracle:
                return _v01_typed(_v01_func("TRUNC", source), dtype)
            inner = _v01_func("DATE_TRUNC", exp.Literal.string("day"), source)
            return _v01_typed(exp.Cast(this=inner, to=exp.DataType.build("DATE")), dtype)
        if action == "to_timestamp":
            return _v01_typed(exp.Cast(this=source, to=target), dtype)

        if action == "substr":
            length = text_length(dtype)
            length = 1 if length is None else length
            stype = getattr(source, "type", None)
            padded = text_length(stype) if stype is not None and stype.this in (exp.DataType.Type.CHAR,
                                                                                exp.DataType.Type.NCHAR) else None
            if rc.postgres and isinstance(padded, int):
                # a char(n) value keeps its blanks on SQL Server; PostgreSQL drops them when bpchar becomes text
                source = _v01_func("RPAD", source, exp.Literal.number(padded))
            inner = _v01_func("SUBSTR", source, exp.Literal.number(1), exp.Literal.number(length))
            if _v01_class(dtype) == "char":
                inner = exp.Cast(this=inner, to=target)  # char(n) pads with blanks
            return _v01_typed(inner, dtype)
        if action == "int_text":
            length = text_length(dtype)
            length = 1 if length is None else length
            stype = _v01_source_type(source)
            digits = INT_DIGITS.get(stype.this if stype is not None else None, 20)
            if isinstance(length, int) and length < digits:
                rc.refuse("R25", node=source, detail="a variable of type %s gets an integer value of up to %d "
                                                     "characters (SQL Server gives '*' or Msg 8115 when it does not "
                                                     "fit); declare a longer variable"
                          % (_v01_shown(dtype), digits))
            cast_to = target if _v01_class(dtype) != "text_max" else exp.DataType.build("VARCHAR(20)")
            return _v01_typed(exp.Cast(this=source, to=cast_to), dtype)
        rc.refuse("R25", node=source, detail="internal: V01 action %s has no form" % action)
        return source

    V01_READS_OWN = ("SELECT @a = .. reads {var}, a variable that the same SELECT assigns, over more than one row: SQL "
                     "Server assigns row by row (Microsoft documents the result of this form as undefined); compute "
                     "the value with an aggregate (SUM, COUNT, MAX), or read one row (TOP 1 .. ORDER BY a unique key, "
                     "or a unique-key filter)")
    V01_TIES = ("the value of {var} comes from the last row of an order that is not unique, and the SELECT assigns "
                "more than one variable: SQL Server takes every variable from the same row, the target would pick the "
                "row for each variable on its own; order the rows by a unique key")

    def _own_reads(expr, index, names, new_values, entries, rc):
        """One rule of a SELECT assignment, with and without FROM (SQL Server assigns left to right within a row): in
        the source of target ``index``, a target that is assigned earlier in the list reads the new value of its
        latest assignment to the left (``new_values``; the same target can be assigned twice), the target itself
        and a later target read the value from before the statement. Each value goes in through _v01_put, so it keeps
        its parentheses under a stronger operator."""
        expr = expr.copy()
        for param in list(expr.find_all(exp.Parameter)):
            var = _variable_name(param)
            if var not in names or (param.parent is None and param is not expr):
                continue
            # the latest assignment of the variable to the left of this source (the same target can be assigned
            # twice); none: the value from before the statement
            left = [k for k in range(index) if names[k] == var and new_values[k] is not None]
            value = new_values[left[-1]].copy() if left else _value_node(entries[names.index(var)], rc)
            if param is expr:
                return value
            _v01_put(param, value)
        return expr

    def _reduce_select_assign(statement, batch, variables, rc):
        """V01 item 4: SELECT @a = e1, @b = e2 FROM .. WHERE .. (Read only). Without FROM: the assignment, or with a
        WHERE (Read) ``CASE WHEN <where> THEN e ELSE <earlier value> END`` (SQL Server assigns only when the WHERE is
        true); GROUP BY, HAVING or TOP without FROM is refused. Both forms read their own targets by one rule
        (``_own_reads``); with FROM, a statement that reads one of its own targets, in a source or in a clause (WHERE,
        ORDER BY, TOP, ..), needs at most one row (an aggregate without GROUP BY, TOP 1 over a unique order, a
        unique-key filter), else R06: a clause reads the value from before the statement, and over more rows SQL
        Server can read it again after each row (Microsoft documents such a form as undefined), so the cursor walk
        ``WHERE order_id > @id`` translates only with TOP 1 over a unique order.
        TOP (0) assigns nothing; TOP (NULL) and a negative TOP are refused (Msg 1014, 127); ORDER BY a position orders
        by that item."""
        if statement.args.get("from_") is None and statement.args.get("from") is None:
            if statement.args.get("group") or statement.args.get("having") or statement.args.get("limit"):
                _refuse(rc, "R25", detail="SELECT @variable = .. without FROM but with GROUP BY, HAVING or TOP "
                                          "(the assignment can be skipped); write a SET or a query with FROM",
                        **_statement_position(statement, batch, rc))
                return
            if any(_aggregate_of(eq.expression) or eq.expression.find(exp.Window) is not None
                   for eq in statement.expressions):
                # SQL Server aggregates the one row of the select (filtered by its WHERE): SELECT @v = COUNT(*) is 1,
                # with WHERE 1 = 0 it is 0 (measured); inlined into the main query it would aggregate other rows
                _refuse(rc, "R25", detail="SELECT @variable = <aggregate or window function> without FROM (SQL Server "
                                          "aggregates the one row of that SELECT); write the value, or a query with "
                                          "FROM", **_statement_position(statement, batch, rc))
                return
            where = statement.args.get("where")
            if where is not None and rc.write:
                _refuse(rc, "R06", message=REFUSAL_VARIANTS["R06_write"], **_statement_position(statement, batch, rc))
                return
            if where is not None and _v01_randoms(where):
                # SQL Server tests the WHERE once for all the variables; the target would test a random WHERE again
                # in each variable and at each use
                _refuse(rc, "R25", detail=V01_RANDOM_WHERE, **_statement_position(statement, batch, rc))
                return
            condition = _substitute(where.this.copy(), batch, variables, rc) if where is not None else None
            names = [_variable_name(eq.this) for eq in statement.expressions]
            entries = [variables.get(var) for var in names]
            for var, entry in zip(names, entries):
                if entry is None or entry["batch"] != batch:
                    _refuse(rc, "R49", message=REFUSAL_VARIANTS["R49_variable"].format(var="@" + str(var)),
                            **_variable_position(var, batch, rc))
                    return
            new_values = [None] * len(names)
            for i, (eq, var, entry) in enumerate(zip(statement.expressions, names, entries)):
                earlier = _value_node(entry, rc)
                source = _own_reads(eq.expression, i, names, new_values, entries, rc)
                keeps = condition is not None or var in {_variable_name(p) for p in eq.expression.find_all(
                    exp.Parameter)}  # the old value stays in the new one (an own read, or the CASE of a WHERE)
                _assign(var, source, batch, variables, rc, node=eq, keeps=keeps)
                if condition is not None:
                    case = exp.Case(ifs=[exp.If(this=condition.copy(), true=_value_node(entry, rc))], default=earlier)
                    case.meta["tsql_type"] = True
                    case.type = entry["type"].copy()
                    entry["value"] = case
                    entry["query"] = True
                new_values[i] = _value_node(entry, rc)
            return
        if rc.write:
            _refuse(rc, "R06", message=REFUSAL_VARIANTS["R06_write"], **_statement_position(statement, batch, rc))
            return
        names = [_variable_name(eq.this) for eq in statement.expressions]
        for var in names:
            if var not in variables or variables[var]["batch"] != batch:
                _refuse(rc, "R49", message=REFUSAL_VARIANTS["R49_variable"].format(var="@" + var),
                        **_variable_position(var, batch, rc))
        entries = [variables[var] for var in names]
        # K10: a target depends on the variables of its own source and of the clauses (WHERE, ORDER BY, TOP, ..),
        # not on the other targets: an unread target then gets W30 also when the statement reads another one
        in_items = {id(n) for eq in statement.expressions for n in eq.walk()}
        clause_vars = {_variable_name(p) for p in statement.find_all(exp.Parameter) if id(p) not in in_items} - {None}
        item_vars = [{_variable_name(p) for p in eq.expression.find_all(exp.Parameter)} - {None}
                     for eq in statement.expressions]
        base = statement.copy()
        targets = {id(eq.this) for eq in base.expressions}
        own_read = None
        # every other @v of every clause (the select expressions, WHERE, JOIN ON, GROUP BY, HAVING, ORDER BY, TOP) gets
        # its value; _substitute returns the value for a Parameter node, which then takes the place of the Parameter.
        # A target of this statement read in a clause (WHERE, ORDER BY, ..) reads its value from before the statement
        # (the clause is evaluated before the row is assigned); in a source it follows _own_reads below.
        sources = {id(eq.expression) for eq in base.expressions}
        for param in list(base.find_all(exp.Parameter)):
            if id(param) in targets or _variable_name(param) is None or param.parent is None:
                continue
            var = _variable_name(param)
            in_source = any(id(up) in sources for up in _ancestors(param))
            if var in names:
                own_read = own_read or var
                if in_source:
                    continue
            value = _substitute(param, batch, variables, rc)
            if value is not param:
                _v01_group_check(param, value, var, rc)
                _v01_put(param, _v01_limit_value(param, value))
        if len(names) > 1 and _v01_randoms(base):
            # SQL Server assigns every variable from the one row of the statement; each variable becomes its own
            # scalar subquery here, and a random order can give each one another row
            _refuse(rc, "R25", detail=V01_RANDOM_ROW, **_statement_position(statement, batch, rc))
            return
        # an aggregate select without GROUP BY: every source is an aggregate or reads no column (a variable or a
        # literal is one value of the statement: SELECT @a = MAX(qty), @b = @a + 1 is one row)
        aggregate = not base.args.get("group") and any(_aggregate_of(e.expression) for e in base.expressions) \
            and all(_aggregate_of(e.expression) or e.expression.find(exp.Column) is None for e in base.expressions)
        # An aggregate without GROUP BY and HAVING gives exactly one row, also over no rows (COUNT 0, SUM NULL): the
        # assignment always happens, so the earlier value is never kept.
        one_row = aggregate and not base.args.get("having")
        order = base.args.get("order")
        limit = base.args.get("limit")
        percent = isinstance(limit, exp.Limit) and limit.args.get("limit_options") is not None \
            and limit.args["limit_options"].args.get("percent")
        if isinstance(limit, exp.Limit) and not percent:
            count = _v01_bare(limit.expression)
            while isinstance(count, exp.Paren):
                count = _v01_bare(count.this)
            if _v01_is_null(count) or (_number(count) is not None and _number(count) < 0):
                # SQL Server Msg 1014 (TOP (NULL)) and Msg 127 (a negative TOP)
                _refuse(rc, "R25", detail="TOP (%s) of a SELECT assignment raises an error on SQL Server (Msg %s)" % (
                    "NULL" if _v01_is_null(count) else _number(count), "1014" if _v01_is_null(count) else "127"),
                        **_statement_position(statement, batch, rc))
                return
        top = int(_v01_bare(limit.expression).name) if isinstance(limit, exp.Limit) \
            and int_literal(_v01_bare(limit.expression)) and not percent else None
        if top == 0:
            # TOP (0) assigns nothing: every target keeps its value from before the statement; SQL Server still
            # compiles the sources, so their operator errors (-@a with @a bit: Msg 8117) are refused
            for i, eq in enumerate(base.expressions):
                source = _own_reads(eq.expression, i, names, [None] * len(names), entries, rc)
                for item in source.find_all(exp.Neg, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod):
                    _v01_operator_error(item, rc)
            rc.applied("V01")
            return
        if order is not None:
            for ordered in order.expressions:
                # ORDER BY a position orders by that item of the select list (the source of that target)
                if isinstance(ordered.this, exp.Literal) and int_literal(ordered.this):
                    k = int(ordered.this.name)
                    if not 1 <= k <= len(base.expressions):
                        _refuse(rc, "R25", detail="the ORDER BY position number %d is out of range of the select list "
                                                  "(SQL Server Msg 108)" % k, **_statement_position(statement, batch, rc))
                        return
                    item = base.expressions[k - 1].expression
                    if any(_variable_name(p) in names for p in item.find_all(exp.Parameter)):
                        _refuse(rc, "R25", detail="ORDER BY %d orders by an item that reads a target of the same "
                                                  "SELECT; write the order expression" % k,
                                **_statement_position(statement, batch, rc))
                        return
                    ordered.set("this", item.copy())
        if aggregate and order is not None and any(
                o.this.find(exp.Column) is not None and not _aggregate_of(o.this) for o in order.expressions):
            # SQL Server Msg 8127: a column in the ORDER BY of an aggregate select
            _refuse(rc, "R25", detail="the ORDER BY of an aggregate SELECT assignment orders by a column that is not "
                                      "in an aggregate (SQL Server Msg 8127)", **_statement_position(statement, batch, rc))
            return
        unique_order = order is not None and _unique_order(base, rc)
        top_one = top == 1 and unique_order
        at_most_one = aggregate or top_one or (not base.args.get("group") and _unique_where(base, rc))
        if own_read is not None and not at_most_one:
            _refuse(rc, "R06", message=V01_READS_OWN.format(var="@" + own_read),
                    **_statement_position(statement, batch, rc))
            return
        last = None  # the order of the rows whose last one gives the values (SQL Server assigns row by row)
        if not at_most_one:
            if top == 1 and len(names) == 1:
                pass  # one variable from one row of an order with ties: SQL Server also takes any of the tied rows
            elif order is not None and (limit is None or top is not None):
                if len(names) > 1 and not unique_order:
                    _refuse(rc, "R06", message=V01_TIES.format(var="@" + names[0]),
                            **_statement_position(statement, batch, rc))
                    return
                last = order
            elif not _unique_where(base, rc):
                _refuse(rc, "R06", var="@" + names[0], **_statement_position(statement, batch, rc))
                return
        # TOP n of more rows: SQL Server can convert every row before it takes the first n (it does when it sorts)
        top_rows = limit is not None and not aggregate and not (not base.args.get("group") and _unique_where(base, rc)) \
            and not _v01_key_order(base, rc)
        new_values = [None] * len(names)
        # the variables that each assignment reads (W30 of the variables that the next statements do not read): a
        # target of an earlier assignment of this SELECT is its new value, a later one its old value (with the reads
        # of that old value), a variable of FROM / WHERE .. its value (fuzzer seed 1108: @a = @b + x, @b = .. reads
        # the old @b, so the new @b is not read and its error is W30)
        old_deps = {name: set(entries[k].get("deps") or ()) for k, name in enumerate(names)}
        assigned = [{n for n in (_variable_name(p) for p in eq.expression.find_all(exp.Parameter)) if n}
                    for eq in statement.expressions if isinstance(eq, exp.EQ)]
        inside = {id(p) for eq in statement.expressions if isinstance(eq, exp.EQ) for p in eq.find_all(exp.Parameter)}
        outside = set()
        for p in statement.find_all(exp.Parameter):
            name = _variable_name(p)
            if name and id(p) not in inside:
                outside |= old_deps.get(name, {name})

        def reads_of(i):
            out = set(outside)
            for name in assigned[i] if i < len(assigned) else ():
                k = names.index(name) if name in names else None
                out |= {name} if k is not None and k < i else old_deps.get(name, {name})
            return out

        for i, (eq, var) in enumerate(zip(base.expressions, names)):
            source = _own_reads(eq.expression, i, names, new_values, entries, rc)
            if own_read is not None:
                new_values[i] = _v01_pending(source.copy(), entries[i]["type"], var, rc)
            if aggregate and not _aggregate_of(source) and source.find(exp.Column) is None:
                # a source of variables and literals in an aggregate select (SELECT @a = @a * 2, @b = COUNT(*)): one
                # value, not a query over the rows of the table (that query would return each row)
                value = _v01_pending(source.copy(), entries[i]["type"], var, rc)
            else:
                sub = base.copy()
                item = source.copy()
                if sub.args.get("order") is not None and not isinstance(item, exp.Column):
                    # PostgreSQL binds a bare ORDER BY name to an output column first, and it names CASE .. ELSE col
                    # END and CAST(col ..) after col: ORDER BY col then sorted by the value (fuzzer seed 1169623462)
                    item = exp.Alias(this=item, alias=exp.to_identifier("v01_v"))
                sub.set("expressions", [item])
                if last is not None:
                    sub = _last_row(sub, top)
                value = _v01_pending(exp.Subquery(this=sub), entries[i]["type"], var, rc)
            if last is not None or top_rows:
                value.meta["tsql_v01_rows"] = True
            earlier = entries[i]["value"]
            if one_row and var not in (clause_vars | item_vars[i]) and _v01_risky(entries[i]):
                rc.data.setdefault("v01_dead", []).append((var, earlier))  # replaced, never read (W30)
            if not one_row and earlier is not None and not isinstance(earlier, exp.Null) \
                    and not _is_null_cast(earlier):
                probe = base.copy()
                probe.set("expressions", [exp.Literal.number(1)])
                probe.set("order", None)
                probe.set("limit", None)
                dtype = entries[i]["type"]
                if isinstance(dtype, exp.DataType):
                    # the CASE and its earlier value hold values of the declared type, which the X rules read: a bit
                    # @a = .. FROM t (no row: the earlier 0) is bit, so ISNULL(@a, -1) is 1 on SQL Server; X16 typed
                    # the CASE int by its THEN bit and ELSE 0 and PostgreSQL kept -1 (fuzzer gate seed 1937275471,
                    # script 01169)
                    earlier = _value_node({"value": earlier, "type": dtype}, rc)
                value = exp.Case(ifs=[exp.If(this=exp.Exists(this=probe), true=value)], default=earlier.copy())
                if isinstance(dtype, exp.DataType):
                    value = _v01_typed(value, dtype)
            entries[i]["value"] = value
            entries[i]["query"] = True
            entries[i]["deps"] = reads_of(i) - {var}
        rc.applied("V01")

    def _ancestors(node):
        while node is not None:
            yield node
            node = node.parent

    def _last_row(sub, top):
        """The select of the last row that SQL Server assigns from: ORDER BY reversed and LIMIT 1; with TOP n (n > 1)
        the last of the first n rows, ``SELECT v FROM (SELECT v, k1, .. ORDER BY .. LIMIT n) ORDER BY k1 DESC ..
        LIMIT 1``."""
        order = sub.args["order"]
        if top is None or top == 1:
            sub.set("limit", None)
            for ordered in order.expressions:
                ordered.set("desc", not bool(ordered.args.get("desc")))
                if ordered.args.get("nulls_first") is not None:
                    ordered.set("nulls_first", not ordered.args.get("nulls_first"))
            sub.set("limit", exp.Limit(expression=exp.Literal.number(1)))
            return sub
        inner = sub.copy()
        keys = []
        columns = [exp.Alias(this=inner.expressions[0].unalias().copy(), alias=exp.to_identifier("v01_v"))]
        for k, ordered in enumerate(order.expressions):
            columns.append(exp.Alias(this=ordered.this.copy(), alias=exp.to_identifier("v01_k%d" % (k + 1))))
            flipped = ordered.copy()
            flipped.set("this", exp.column("v01_k%d" % (k + 1), table="v01_t"))
            flipped.set("desc", not bool(ordered.args.get("desc")))
            if ordered.args.get("nulls_first") is not None:
                flipped.set("nulls_first", not ordered.args.get("nulls_first"))
            keys.append(flipped)
        inner.set("expressions", columns)
        outer = exp.Select(expressions=[exp.column("v01_v", table="v01_t")])
        outer.set("from_", exp.From(this=exp.Subquery(this=inner, alias=exp.TableAlias(
            this=exp.to_identifier("v01_t")))))
        outer.set("order", exp.Order(expressions=keys))
        outer.set("limit", exp.Limit(expression=exp.Literal.number(1)))
        return outer

    def _unique_order(select, rc):
        """True when the ORDER BY of a one-table select gives each row its own place: its bare columns, with the
        columns that the WHERE pins with ``col = constant``, hold every column of a P/U key."""
        if rc.schema is None:
            return False
        from_ = select.args.get("from_") or select.args.get("from")
        order = select.args.get("order")
        if from_ is None or order is None or select.args.get("joins") or select.args.get("group") \
                or not isinstance(from_.this, exp.Table):
            return False
        table = from_.this
        if not table.db and table.name.lower() in _cte_names(select):
            return False  # a CTE of the statement, not the catalogue table of that name
        info = rc.schema.table(table.catalog or None, table.db or None, table.name)
        if info is None:
            return False
        named = {o.this.name.lower() for o in order.expressions if isinstance(o.this, exp.Column)}
        where = select.args.get("where")
        if where is not None and where.find(exp.Or) is None:
            for eq in where.find_all(exp.EQ):
                parent = eq.parent
                while isinstance(parent, (exp.And, exp.Paren)):
                    parent = parent.parent
                if parent is not where:
                    continue  # an = in a nested query of the WHERE pins nothing of this select
                for a, b in ((eq.this, eq.expression), (eq.expression, eq.this)):
                    if isinstance(a, exp.Column) and _statement_constant(b):
                        named.add(a.name.lower())
        return any(all(c.lower() in named for c in key["columns"]) for key in info.keys)

    def _v01_key_order(select, rc):
        """True when SQL Server reads the rows of a one-table select in the order of its ORDER BY without a sort: the
        bare columns of the ORDER BY, in one direction, are the columns of the P key in key order, after the key
        columns that the WHERE pins with ``col = constant`` (the P key is the clustered index of the table, the default
        of SQL Server). TOP n then stops after n rows and converts no other row."""
        if rc.schema is None:
            return False
        from_ = select.args.get("from_") or select.args.get("from")
        order = select.args.get("order")
        if from_ is None or order is None or not isinstance(from_.this, exp.Table) or any(
                select.args.get(k) for k in ("joins", "group", "having", "distinct", "qualify")):
            return False
        if any(e.find(exp.Window) is not None for e in select.expressions):
            return False
        table = from_.this
        if not table.db and table.name.lower() in _cte_names(select):
            return False
        info = rc.schema.table(table.catalog or None, table.db or None, table.name)
        if info is None:
            return False
        key = next((k["columns"] for k in info.keys if k.get("type") == "P"), None)
        if not key or not all(isinstance(o.this, exp.Column) and not o.this.table for o in order.expressions):
            return False
        if len({bool(o.args.get("desc")) for o in order.expressions}) > 1:
            return False
        pinned = set()
        where = select.args.get("where")
        if where is not None and where.find(exp.Or) is None:
            for eq in where.find_all(exp.EQ):
                parent = eq.parent
                while isinstance(parent, (exp.And, exp.Paren)):
                    parent = parent.parent
                if parent is not where:
                    continue
                for a, b in ((eq.this, eq.expression), (eq.expression, eq.this)):
                    if isinstance(a, exp.Column) and _statement_constant(b):
                        pinned.add(a.name.lower())
        named = [o.this.name.lower() for o in order.expressions if o.this.name.lower() not in pinned]
        rest = [c.lower() for c in key if c.lower() not in pinned]
        return named == rest[:len(named)]

    def _is_null_cast(node):
        return isinstance(node, exp.Cast) and isinstance(node.this, exp.Null)

    def _aggregate_of(node):
        """True when ``node`` holds an aggregate of its own SELECT (not one of a window or of a nested query)."""
        for agg in node.find_all(exp.AggFunc):
            up, nested = agg, False
            while up is not node and up is not None:
                up = up.parent
                if isinstance(up, (exp.Window, exp.Query, exp.Subquery)):
                    nested = True
                    break
            if not nested:
                return True
        return False

    def _unique_where(select, rc):
        """True when the WHERE of a one-table select pins every column of a P/U key with ``col = literal``."""
        if rc.schema is None:
            return False
        from_ = select.args.get("from_") or select.args.get("from")
        if from_ is None or select.args.get("joins") or not isinstance(from_.this, exp.Table):
            return False
        table = from_.this
        if not table.db and table.name.lower() in _cte_names(select):
            return False  # a CTE of the statement, not the catalogue table of that name
        info = rc.schema.table(table.catalog or None, table.db or None, table.name)
        where = select.args.get("where")
        if info is None or where is None:
            return False
        pinned = set()
        for eq in where.find_all(exp.EQ):
            parent = eq.parent
            while isinstance(parent, (exp.And, exp.Paren)):
                parent = parent.parent
            if parent is not where:
                continue  # an = in a nested query of the WHERE pins nothing of this select
            for a, b in ((eq.this, eq.expression), (eq.expression, eq.this)):
                if isinstance(a, exp.Column) and _statement_constant(b):
                    pinned.add(a.name.lower())
        if where.find(exp.Or) is not None:
            return False
        return any(all(c.lower() in pinned for c in key["columns"]) for key in info.keys)

    def _statement_constant(node):
        """True for one value of the whole statement: a literal, the value of a variable (it reads no column of the
        select) or arithmetic of them."""
        if isinstance(node, (exp.Literal, exp.Null)) or node.meta_get("tsql_type"):
            return True
        if isinstance(node, (exp.Neg, exp.Paren)):
            return _statement_constant(node.this)
        if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
            return _statement_constant(node.this) and _statement_constant(node.expression)
        return False

    def _substitute(node, batch, variables, rc):
        """Replace the @v references inside ``node`` with their values and return ``node``; when ``node`` is itself a
        Parameter, return its value (the caller puts it in the place of the Parameter)."""
        for param in list(node.find_all(exp.Parameter)):
            var = _variable_name(param)
            if var is None or (param.parent is None and param is not node):
                continue
            entry = variables.get(var)
            if entry is None or entry["batch"] != batch:
                _refuse(rc, "R49", message=REFUSAL_VARIANTS["R49_variable"].format(var="@" + var),
                        **_variable_position(var, batch, rc))
                continue
            value = _value_node(entry, rc)
            if param is node:
                return value
            _v01_put(param, value)
        return node

    def _value_node(entry, rc):
        value = entry["value"]
        if value is None:
            node = _v01_null(entry["type"], rc)  # a DECLARE without a value: NULL of the declared type (V01 table)
        else:
            node = value.copy()
        node.meta["tsql_type"] = True
        # the value of a variable (the expression rules read it: a bit variable is INT on PostgreSQL, _v01_exact,
        # while a bit column is boolean there)
        node.meta["tsql_v01_value"] = True
        node.type = entry["type"].copy()
        return node

    def _inline_variables(statement, batch, variables, rc):
        """V01 item 5/7: every @v of the statement gets its value; an undeclared @v is R49. A value that the target
        would compute (a query or a pending V01 value) and that the statement does not read, also through another
        variable (a target of a SELECT assignment depends only on the variables of its own source and of the clauses,
        K10), gets W30, and so does such a value that a later assignment replaces: SQL Server computes it at the
        assignment and stops on its error there, the target never computes it. _v01_dead_values refuses such a value
        when its V01 table cell is a conversion error of SQL Server."""
        read = {n for n in (_variable_name(p) for p in statement.find_all(exp.Parameter)) if n}
        todo = list(read)
        while todo:
            entry = variables.get(todo.pop())
            for dep in (entry or {}).get("deps") or ():
                if dep not in read:
                    read.add(dep)
                    todo.append(dep)
        unread = sorted("@" + name for name, entry in variables.items()
                        if entry["batch"] == batch and _v01_risky(entry) and name not in read)
        for name, entry in variables.items():
            if entry["batch"] == batch and _v01_risky(entry) and name not in read:
                rc.data.setdefault("v01_dead", []).append((name, entry["value"]))
        replaced = sorted({"@%s (a value that a later assignment replaces)" % name
                           for name, _ in rc.data.get("v01_dead", ()) if "@" + name not in unread})
        if unread or replaced:
            rc.warn("W30", rule="V01", names=", ".join(unread + replaced))
        for param in list(statement.find_all(exp.Parameter)):
            if _global_name(param) is not None:
                continue
            var = _variable_name(param)
            if var is None:
                continue
            entry = variables.get(var)
            if entry is None or entry["batch"] != batch:
                _refuse(rc, "R49", message=REFUSAL_VARIANTS["R49_variable"].format(var="@" + var),
                        **_variable_position(var, batch, rc))
                continue
            value = _value_node(entry, rc)
            _v01_group_check(param, value, var, rc)
            _v01_order_check(param, var, rc)
            _v01_put(param, _v01_limit_value(param, value))
            rc.applied("V01")

    def _v01_limit_value(param, value):
        """A value of TOP, OFFSET or FETCH that is not a constant is written in parentheses there (FETCH FIRST (..)
        ROWS): also a CASE or a subquery."""
        if not isinstance(value, (exp.Literal, exp.Null, exp.Var, exp.Neg, exp.Paren)) \
                and isinstance(param.parent, (exp.Limit, exp.Offset, exp.Fetch)):
            return exp.Paren(this=value)
        return value

    V01_GROUP_ORACLE = ("@{var} takes its value from a query, and Oracle does not allow a subquery in GROUP BY "
                        "(ORA-22818); group by the column, and use the variable in the select list, WHERE or HAVING")
    V01_ORDER_VARIABLE = ("@{var} is a key of the ORDER BY on its own: SQL Server raises Msg 1008 (a variable cannot "
                          "name a column position); order by the column itself")

    def _v01_order_check(param, var, rc):
        """A variable alone as a key of the ORDER BY of a query (also in parentheses) is SQL Server Msg 1008; after
        V01 the target would read its value as a column position (ORDER BY 2) or as a constant. A window ORDER BY may
        hold a variable."""
        node = param
        while isinstance(node.parent, exp.Paren):
            node = node.parent
        ordered = node.parent
        if isinstance(ordered, exp.Ordered) and ordered.this is node and isinstance(ordered.parent, exp.Order) \
                and not isinstance(ordered.parent.parent, exp.Window):
            rc.refuse("R25", node=param, detail=V01_ORDER_VARIABLE.format(var=var))

    def _v01_group_check(param, value, var, rc):
        """H10: a variable whose value holds a query is refused in a GROUP BY on Oracle (ORA-22818)."""
        if rc.oracle and value.find(exp.Query, exp.Subquery) is not None \
                and any(isinstance(up, exp.Group) for up in _ancestors(param)):
            rc.refuse("R25", detail=V01_GROUP_ORACLE.format(var=var))

    # -- V01 constants (section 1.5 item 2) -----------------------------------------------------------------------

    def _number(node):
        """Decimal value of a numeric literal expression (literals, unary minus, + - * / %), or None."""
        if isinstance(node, exp.Paren) or (isinstance(node, exp.Cast) and node.meta_get("tsql_v01_cast")):
            return _number(node.this)
        if isinstance(node, exp.Literal) and not node.is_string:
            try:
                return Decimal(node.name)
            except InvalidOperation:
                return None
        if isinstance(node, exp.Neg):
            value = _number(node.this)
            return -value if value is not None else None
        if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
            a, b = _number(node.this), _number(node.expression)
            if a is None or b is None:
                return None
            if isinstance(node, (exp.Add, exp.Sub, exp.Mul)):
                value = a + b if isinstance(node, exp.Add) else a - b if isinstance(node, exp.Sub) else a * b
                scale = _decimal_scale(node)
                return _round_half_away(value, scale) if scale is not None else value
            if b == 0:
                return None
            if isinstance(node, exp.Mod):
                return a - b * Decimal(int(a / b))
            if a == a.to_integral_value() and b == b.to_integral_value() and _int_typed(node.this) \
                    and _int_typed(node.expression):
                return Decimal(int(a / b))
            return None  # decimal division: keep the expression (X02 decides its scale)
        return None

    def _decimal_ps(node):
        """T-SQL (precision, scale) of a constant operand: a typed value (a decimal variable), a CAST to decimal, a
        number literal; None when it is not known."""
        while isinstance(node, exp.Paren) or (isinstance(node, exp.Cast) and node.meta_get("tsql_v01_cast")):
            node = node.this
        dtype = node.type if node.meta_get("tsql_type") and isinstance(getattr(node, "type", None), exp.DataType) \
            else node.to if isinstance(node, exp.Cast) else None
        if dtype is not None:
            if dtype.this == exp.DataType.Type.DECIMAL and len(dtype.expressions) == 2:
                return tuple(int(e.this.name) for e in dtype.expressions)
            return None
        if isinstance(node, exp.Neg):
            return _decimal_ps(node.this)
        if isinstance(node, exp.Literal) and not node.is_string and re.fullmatch(r"\d+(\.\d*)?", node.name):
            whole, _, frac = node.name.partition(".")
            return max(len(whole.lstrip("0")) + len(frac), 1), len(frac)
        return None

    def _decimal_scale(node):
        """The scale that SQL Server rounds a constant decimal + - * to when its result passes 38 digits (12.3456 *
        12.3456 of numeric(28,10) values is 152.413839: tsql_expr.decimal_result), or None."""
        pa, pb = _decimal_ps(node.this), _decimal_ps(node.expression)
        if pa is None or pb is None:
            return None
        op = "mul" if isinstance(node, exp.Mul) else "add"
        _, scale = tsql_expr.decimal_result(op, pa, pb)
        return scale if scale < (pa[1] + pb[1] if op == "mul" else max(pa[1], pb[1])) else None

    def _int_typed(node):
        """True when SQL Server computes the constant ``node`` as an integer: integer literals and their arithmetic,
        not the value of a float, decimal or money variable (DECLARE @v float = 3: @v / 2 is 1.5, not 1)."""
        if node.meta_get("tsql_type") and isinstance(getattr(node, "type", None), exp.DataType) \
                and node.type.this not in INT_RANGES:
            return False
        if isinstance(node, exp.Cast) and node.to.this not in INT_RANGES:
            return False
        if isinstance(node, (exp.Paren, exp.Neg, exp.Cast)):
            return _int_typed(node.this)
        if isinstance(node, exp.Literal):
            return not node.is_string and node.name.isdigit()
        if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
            return _int_typed(node.this) and _int_typed(node.expression)
        return False

    def _float_number(node):
        """The IEEE double value of a constant number expression as SQL Server computes it in float (a literal,
        unary minus, + - * /), or None (overflow, division by zero, a decimal division, not a constant). A part
        without a float literal has the type of its own operands first (7 / 2 is the integer 3 before + 1E0 makes
        it float, as on SQL Server); only then does it join the float arithmetic. A part whose float literals are all
        the value of a real variable (``tsql_v01_real``) computes in real (``_float_typed``)."""
        found = _float_typed(node)
        return float(found[0]) if found is not None else None

    def _float_typed(node):
        """(value, kind) of a constant number expression: kind "exact" (int or decimal: the Decimal value), "real" or
        "float" (the value as a float), or None. SQL Server types real op int, real op decimal and real op real as
        real: the other operand converts to real and the result rounds to real (binary32); with a float operand the
        operation is float."""
        if not re.search(r"[eE]", _literal_digits(node)):
            exact = _number(node)
            return (exact, "exact") if exact is not None else None
        if isinstance(node, exp.Paren) or (isinstance(node, exp.Cast) and node.meta_get("tsql_v01_cast")):
            return _float_typed(node.this)
        if isinstance(node, exp.Literal) and not node.is_string:
            try:
                value = float(node.name)
            except ValueError:
                return None
            if value in (float("inf"), float("-inf")):
                return None
            return value, "real" if node.meta_get("tsql_v01_real") else "float"
        if isinstance(node, exp.Neg):
            found = _float_typed(node.this)
            return (-found[0], found[1]) if found is not None else None
        if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div)):
            a, b = _float_typed(node.this), _float_typed(node.expression)
            if a is None or b is None:
                return None
            kind = "float" if "float" in (a[1], b[1]) else "real"
            x, y = (_real_value(a[0]), _real_value(b[0])) if kind == "real" else (float(a[0]), float(b[0]))
            if x is None or y is None or (isinstance(node, exp.Div) and y == 0):
                return None
            value = x + y if isinstance(node, exp.Add) else x - y if isinstance(node, exp.Sub) else \
                x * y if isinstance(node, exp.Mul) else x / y
            if kind == "real":
                value = _real_value(value) if abs(value) != float("inf") else None
            return (value, kind) if value is not None and abs(value) != float("inf") else None
        return None

    def _real_value(value):
        """The real (binary32) nearest to an exact or float value, or None past the real range (SQL Server Msg 232)."""
        rounded = tsql_facts.binary32(Fraction(value))
        return float(rounded) if abs(rounded) <= tsql_facts.REAL_MAX else None

    def _literal_digits(node):
        return "".join(n.name for n in node.find_all(exp.Literal) if not n.is_string)

    def _text(node):
        """Text of a string expression of literals (+ concatenation), or None."""
        if isinstance(node, exp.Paren) or (isinstance(node, exp.Cast) and node.meta_get("tsql_v01_cast")):
            return _text(node.this)
        text = literal_text(node)
        if text is not None:
            return text
        if isinstance(node, (exp.Add, exp.DPipe)):
            a, b = _text(node.this), _text(node.expression)
            if a is not None and b is not None:
                return a + b
        return None

    def _round_half_away(value, scale):
        quant = Decimal(1).scaleb(-scale)
        sign = -1 if value < 0 else 1
        return sign * abs(value).quantize(quant, rounding=ROUND_HALF_UP)

    INT_RANGES = {exp.DataType.Type.TINYINT: (0, 255), exp.DataType.Type.UTINYINT: (0, 255),
                  exp.DataType.Type.SMALLINT: (-32768, 32767), exp.DataType.Type.INT: (-2 ** 31, 2 ** 31 - 1),
                  exp.DataType.Type.BIGINT: (-2 ** 63, 2 ** 63 - 1)}

    MONEY_LIMITS = {exp.DataType.Type.MONEY: Decimal("922337203685477.5807"),
                    exp.DataType.Type.SMALLMONEY: Decimal("214748.3647")}
    NUMBER_TEXT = re.compile(r" *([+-]?) *(\d+\.?\d*|\.\d+) *")

    def _v01_fold(action, value, dtype, rc):
        """The target literal of a "literal" cell of the V01 table, computed with the SQL Server conversion rules
        (measured on SQL Server 2022; tools/tsql_matrix_cases.py)."""
        T = exp.DataType.Type
        kind = dtype.this
        name = _v01_shown(dtype)
        number = _number(value)
        text = _text(value) if number is None else None
        if number is not None and action in ("fold_int", "fold_decimal", "fold_bit") \
                and re.search(r"[eE]", _literal_digits(value)):
            # a float constant: SQL Server converts its binary value (2.675E0 is 2.67499.. and gives 2.67 as
            # decimal(5,2); 2.9999999999999999E0 is 3.0 and gives 3 as int; measured on SQL Server 2022)
            binary = _float_number(value)
            if binary is None:
                _refuse(rc, "R25", detail="the float constant %s is not translated (overflow, division by zero or a "
                                          "decimal division); write the value" % value.sql(dialect="tsql")[:40])
            number = Decimal(binary)
        if action == "fold_int_text":
            # SQL Server 2022: blanks around the text and between the sign and the digits are allowed; '', '+' and
            # '-' are 0; anything else (an inner blank, a decimal point, a tab) is Msg 245
            found = re.fullmatch(r"([+-]?) *(\d*)", text.strip(" "))
            if found is None:
                _refuse(rc, "R25", detail="SQL Server raises an error here (Msg 245: conversion failed when "
                                          "converting the varchar value '%s' to data type %s)" % (text[:40], name))
            number = Decimal((found.group(1) or "") + (found.group(2) or "0"))
            action = "fold_int"
        if action in ("fold_int", "fold_int_round"):
            # decimal and float truncate toward zero; money rounds half away from zero
            whole = int(_round_half_away(number, 0)) if action == "fold_int_round" else int(number)
            low, high = INT_RANGES[kind]
            if not low <= whole <= high:
                _refuse(rc, "R25", detail="SQL Server raises an error here (arithmetic overflow for data type %s, "
                                          "value = %s)" % (name, whole))
            node = exp.Literal.number(abs(whole))
            return exp.Neg(this=node) if whole < 0 else node
        if action == "fold_decimal_text" and kind in MONEY_LIMITS and not text.strip(" "):
            text = "0"  # SQL Server 2022: '' and a blank text are 0 as money (Msg 8114 as decimal)
        if action == "fold_decimal_text":
            found = NUMBER_TEXT.fullmatch(text)
            if found is None:
                _refuse(rc, "R25", detail="SQL Server raises an error here (Msg 8114: error converting data type "
                                          "varchar to %s, for '%s')" % (name, text[:40]))
            number = Decimal(found.group(1) + found.group(2))
            action = "fold_decimal"
        if action == "fold_decimal":
            precision, scale = precision_scale(dtype) or (18, 0)
            rounded = _round_half_away(number, scale)
            limit = MONEY_LIMITS.get(kind)
            if (limit is not None and not -(limit + Decimal("0.0001")) <= rounded <= limit) or (
                    limit is None and abs(rounded) >= Decimal(10) ** (precision - scale)):
                _refuse(rc, "R25", detail="SQL Server raises an error here (Msg 8115: arithmetic overflow "
                                          "converting %s to data type %s)" % (format(number, "f")[:40], name))
            node = exp.Literal.number(format(abs(rounded), "f"))
            if kind in MONEY_LIMITS:
                node.meta["tsql_v01_money"] = True
            return exp.Neg(this=node) if rounded < 0 else node
        if action == "fold_bit_text":
            # SQL Server 2022 (measured): blanks around the text are allowed; TRUE and FALSE in any case; else the
            # integer text rule (a sign, blanks after it, digits; '', '+' and '-' are 0) and any value but 0 is 1, also
            # one above the bigint range; a decimal point, an exponent, an inner blank or a tab is Msg 245
            word = text.strip(" ")
            if word.upper() in ("TRUE", "FALSE"):
                return exp.Literal.number(1 if word.upper() == "TRUE" else 0)
            found = re.fullmatch(r"([+-]?) *(\d*)", word)
            if found is None:
                _refuse(rc, "R25", detail="SQL Server raises an error here (Msg 245: conversion failed when "
                                          "converting the varchar value '%s' to data type bit)" % text[:40])
            return exp.Literal.number(1 if int(found.group(2) or "0") != 0 else 0)
        if action == "fold_bit":
            return exp.Literal.number(1 if number != 0 else 0)
        if action == "fold_float_text":
            found = NUMBER_TEXT.fullmatch(text)
            if found is None:
                _refuse(rc, "R25", detail="SQL Server raises an error here (Msg 8114: error converting data type "
                                          "varchar to float, for '%s')" % text[:40])
            number = Decimal(found.group(1) + found.group(2))
            action = "fold_float"
        if action == "fold_float":
            #, (measured on SQL Server
            # 2022): the value is the binary64 of the constant as SQL Server computes it (0.1 + 0.2E0 is
            # 0.30000000000000004, also when 0.1 is the value of a float variable), written with an exponent so that
            # the next fold reads it as a float; float(24) keeps 24 bits (16777217 is 16777216) and raises Msg 232
            # past its range; an overflow is Msg 8115 (R25)
            binary = _float_number(value) if re.search(r"[eE]", _literal_digits(value)) else float(number)
            if binary is None or abs(binary) == float("inf"):
                _refuse(rc, "R25", detail="SQL Server raises an error here (Msg 8115: arithmetic overflow of the float "
                                          "constant %s)" % value.sql(dialect="tsql")[:40])
            bits = [p for p in type_params(dtype) if isinstance(p, int)]
            if kind == T.FLOAT and bits and bits[0] <= 24:
                try:
                    binary = struct.unpack("<f", struct.pack("<f", binary))[0]
                except OverflowError:
                    _refuse(rc, "R25", detail="SQL Server raises an error here (Msg 232: arithmetic overflow error for "
                                              "type real, value %s)" % repr(binary)[:40])
            text = repr(abs(binary))
            node = exp.Literal.number(text if re.search(r"[eE]", text) else text + "E0")
            node = exp.Neg(this=node) if binary < 0 or (binary == 0 and number < 0) else node
            real = kind == T.FLOAT and bits and bits[0] <= 24
            if real:
                for part in node.walk():
                    part.meta["tsql_v01_real"] = True
            if rc.postgres:
                # float is double precision: an integer literal would divide as an integer on PostgreSQL
                node = exp.Cast(this=node, to=exp.DataType.build("float(24)" if real else "DOUBLE",
                                                                 dialect="tsql" if real else None))
                if real:
                    node.meta["tsql_v01_real"] = True
            return node
        if action == "fold_date":
            parsed = tsql_dates.parse_literal(text, name, rc)
            return parsed if parsed is not None else _basic_date_literal(text, kind, rc, dtype)
        if action == "fold_date_value":
            # the value of another date or time variable (a typed literal): read as it is (no DATEFORMAT) and
            # converted to the declared type (a date drops the time, datetime and smalldatetime round)
            found = re.fullmatch(r"(?:DATE|TIMESTAMP) '([^']*)'", value.name or "")
            return _basic_date_literal(found.group(1), kind, rc, dtype, canonical=True)
        if action in ("fold_text", "fold_number_text"):
            length = text_length(dtype)
            if length is None:
                length = 1  # DECLARE @v varchar = 'abc' keeps one character in SQL Server
            if action == "fold_number_text":
                text = format(number, "f")
                if isinstance(length, int) and len(text) > length:
                    _refuse(rc, "R25", detail="SQL Server gives '*' or raises Msg 8115 for the number %s in a "
                                              "variable of type %s; declare a longer variable" % (text[:40], name))
            elif isinstance(length, int):
                text = text[:length]
            if isinstance(length, int) and kind in (T.CHAR, T.NCHAR):
                text = text.ljust(length)
            if action == "fold_text" and kind in (T.NVARCHAR, T.NCHAR) \
                    and (isinstance(value, exp.National) or value.find(exp.National) is not None):
                # an nvarchar or nchar value of an N'..' text stays N'..': L04 decides it as it decides the literal
                # (nchar_keep, W28 for a character that the character set cannot store, the link rule, the NCHAR
                # partner rule); a varchar variable holds varchar text (the N goes, as on SQL Server)
                return exp.National(this=text)
            return exp.Literal.string(text)
        if action == "fold_time":
            # L01 of the date rules reads the time text as SQL Server stores it in time(p) (rounded to p digits) and
            # writes the value of the target (Oracle has no TIME type); the form below is the one without it
            parsed = tsql_dates.parse_literal(text, name, rc)
            if parsed is not None:
                return parsed
            if rc.oracle:
                _refuse(rc, "R25", detail="a time variable: Oracle has no TIME type; write the time in the query")
            found = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2})(\.\d+)?)?", text.strip())
            param = dtype.expressions[0] if dtype.expressions else None
            given = param.this.name if isinstance(param, exp.DataTypeParam) else None
            scale = int(given) if given and given.isdigit() else 7
            if found is None or int(found.group(1)) > 23 or int(found.group(2)) > 59 \
                    or int(found.group(3) or 0) > 59 or len((found.group(4) or ".")[1:]) > min(scale, 6):
                _refuse(rc, "R25", detail="the time text '%s' is not translated (hh:mi[:ss[.fraction]] with at most "
                                          "%d fraction digits only)" % (text[:40], min(scale, 6)))
            body = "%02d:%s:%s%s" % (int(found.group(1)), found.group(2), found.group(3) or "00", found.group(4) or "")
            return tsql_literals.typed_literal("TIME", body, "time")
        _refuse(rc, "R25", detail="internal: V01 literal action %s has no fold" % action)
        return None

    BASIC_DATE = re.compile(r"(\d{4})(\d{2})(\d{2})")
    SEPARATED_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
    ISO_DATETIME = re.compile(r"(\d{4})-(\d{2})-(\d{2})([ T])(\d{2}):(\d{2})(?::(\d{2})(\.\d+)?)?")

    def _date_parts(text, y, m, d, rc):
        """(y, m, d) as text after a validity check (R50 for a date that SQL Server cannot convert)."""
        try:
            datetime.date(int(y), int(m), int(d))
        except ValueError:
            _refuse(rc, "R50", text=text[:80])
        return y, m, d

    def _rounded_time(text, kind, dtype, y, m, d, hh, mi, ss, frac, rc, canonical=False):
        """The 'yyyy-mm-dd hh:mi:ss[.f]' text of the value that SQL Server stores for the declared type (measured on
        SQL Server 2022): datetime rounds to 1/300 s (.001 -> .000, .002 -> .003, .005 -> .007, .999 -> the next
        second) and refuses more than 3 fraction digits (Msg 241: R50); smalldatetime rounds that value to the
        minute (29.998 s down, 29.999 s up); datetime2(p) rounds half up to p digits and refuses more than 9 fraction
        digits (Msg 241: R50; '.123456789' is '.1234568')."""
        T = exp.DataType.Type
        if int(hh) > 23 or int(mi) > 59 or int(ss) > 59:
            _refuse(rc, "R50", text=text[:80])
        digits = (frac or ".")[1:]
        base = datetime.datetime(int(y), int(m), int(d), int(hh), int(mi), int(ss))
        if kind in (T.DATETIME, T.SMALLDATETIME):
            if len(digits) > 3 and not canonical:
                _refuse(rc, "R50", text=text[:80])
            # a text has at most 3 digits; the value of a datetime2 variable rounds with all its digits
            ticks = int((Decimal("0." + (digits or "0")) * 300).quantize(Decimal(1), rounding=ROUND_HALF_UP))
            value = base + datetime.timedelta(milliseconds=ticks * 10 / 3)
            if kind == T.SMALLDATETIME:
                value = value.replace(second=0, microsecond=0) + datetime.timedelta(
                    minutes=1 if value.second >= 30 else 0)
                return value.strftime("%Y-%m-%d %H:%M:00")
            millis = int(round(value.microsecond / 1000.0))
            return value.strftime("%Y-%m-%d %H:%M:%S") + (".%03d" % millis if millis else "")
        # datetime2(p): SQL Server reads at most 9 fraction digits (rounded half up to p) and raises Msg 241 for more
        if len(digits) > 9:
            _refuse(rc, "R50", text=text[:80])
        param = dtype.expressions[0] if dtype.expressions else None
        given = param.this.name if isinstance(param, exp.DataTypeParam) else None
        scale = min(int(given), 7) if given and given.isdigit() else 7
        fraction = Decimal("0." + digits) if digits else Decimal(0)
        fraction = fraction.quantize(Decimal(1).scaleb(-scale), rounding=ROUND_HALF_UP) if scale else \
            fraction.quantize(Decimal(1), rounding=ROUND_HALF_UP)
        if fraction >= 1:
            base += datetime.timedelta(seconds=1)
            fraction -= 1
        text_fraction = format(fraction, "f")[1:] if fraction else ""
        return base.strftime("%Y-%m-%d %H:%M:%S") + text_fraction.rstrip("0")

    def _basic_date_literal(text, kind, rc, dtype=None, canonical=False):
        """ISO-like date and datetime texts only (until tsql_dates.parse_literal types the other forms), read as SQL
        Server reads them under the DATEFORMAT of the batch (results/dates_src/gen.py strdt_mode, style None) and
        converted to the declared type (V01: a date drops the time; datetime, smalldatetime and datetime2(p) round as
        SQL Server does):

        * ``yyyymmdd`` and ``yyyy-mm-ddThh:mi:ss``: year, month, day for every type and DATEFORMAT;
        * ``yyyy-mm-dd[ hh:mi:ss]``: date and datetime2 always year, month, day; datetime and smalldatetime year,
          month, day under DATEFORMAT mdy or ymd, year, day, month under dmy (also SET LANGUAGE british); the other
          DATEFORMATs are not measured (refused).

        Another text is refused (R25): the target session reads only yyyy-mm-dd, so the text never goes into the
        statement as it is. ``canonical``: the value of another date variable (already year, month, day; no
        DATEFORMAT; a datetime2 value rounds to datetime with all its digits)."""
        T = exp.DataType.Type
        stripped = text.strip()
        dateformat = rc.session.get("dateformat", "mdy")
        old_type = kind in (T.DATETIME, T.SMALLDATETIME)
        found = BASIC_DATE.fullmatch(stripped)
        separated = SEPARATED_DATE.fullmatch(stripped)
        timed = ISO_DATETIME.fullmatch(stripped)
        if found or separated or timed:
            hh = mi = ss = frac = None
            if found:
                y, m, d = found.groups()
            elif separated:
                y, m, d = separated.groups()
            else:
                y, m, d, sep, hh, mi, ss, frac = timed.groups()
            iso_t = timed is not None and timed.group(4) == "T"
            if old_type and not found and not iso_t and not canonical:
                if dateformat == "dmy":
                    m, d = d, m
                elif dateformat not in ("mdy", "ymd"):
                    _refuse(rc, "R25", detail="the date text '%s' under SET DATEFORMAT %s cannot be read here yet; "
                                              "write it as 'yyyymmdd'" % (text[:40], dateformat))
            y, m, d = _date_parts(text, y, m, d, rc)
            body = "%s-%s-%s" % (y, m, d)
            if kind == T.DATE:
                # the time is checked and dropped; more than 9 fraction digits is Msg 241 on SQL Server
                if hh is not None and (int(hh) > 23 or int(mi) > 59 or int(ss or 0) > 59 or len(frac or "") > 10):
                    _refuse(rc, "R50", text=text[:80])
                return tsql_literals.typed_literal("DATE", body, "date")
            value = _rounded_time(text, kind, dtype if dtype is not None else exp.DataType.build(kind), y, m, d,
                                  hh or "00", mi or "00", ss or "00", frac, rc, canonical=canonical)
            return tsql_literals.typed_literal("TIMESTAMP", value, "datetime")
        _refuse(rc, "R25", detail="the date text '%s' cannot be converted here yet (the target reads yyyy-mm-dd "
                                  "only); write it as 'yyyy-mm-dd' or 'yyyymmdd'" % text[:40])
        return None

    # -- structural B rules, N05, P5 refuse scan, P6 mode check ---------------------------------------------------

    def structural(root, rc):
        """B05/B06 hints and OPTION (W04), N05, the B03 link of USE, the SET ROWCOUNT limit of B02."""
        hints = list(rc.data.get("hints", []))
        if rc.enabled("B05"):
            for table in root.find_all(exp.Table):
                if table.args.get("hints"):
                    hints.append(", ".join(h.sql(dialect="tsql") for h in table.args["hints"]))
                    table.set("hints", None)
                    rc.applied("B05")
            for join in root.find_all(exp.Join):
                if join.args.get("hint"):
                    hints.append("%s JOIN" % join.args["hint"])
                    join.set("hint", None)
                    rc.applied("B05")
        if rc.enabled("B06"):
            for node in [root] + list(root.find_all(exp.Select, exp.SetOperation)):
                if node.args.get("options"):
                    hints.append("OPTION (%s)" % ", ".join(o.sql(dialect="tsql") for o in node.args["options"]))
                    node.set("options", None)
                    rc.applied("B06")
        if hints:
            rc.warn("W04", rule="B05" if "B05" in rc.rules else "B06", hints="; ".join(dict.fromkeys(hints)))
        if rc.data.get("dropped_sets"):
            rc.warn("W29", rule="B02", options="; ".join(dict.fromkeys(rc.data["dropped_sets"])))
        tsql_names.n05_string_alias(root, rc)
        for column in list(root.find_all(exp.Column)):
            # DEFAULT is a keyword in T-SQL (a column named default must be bracketed): SET c = DEFAULT, VALUES
            if column.name.upper() == "DEFAULT" and not column.table and isinstance(column.this, exp.Identifier) \
                    and not column.this.args.get("quoted"):
                keyword = exp.Var(this="DEFAULT")
                keyword.meta["tsql_raw"] = True
                column.replace(keyword)
        link_db = rc.data.get("use_link")
        if link_db:
            ctes = {c.alias_or_name.lower() for c in root.find_all(exp.CTE)}
            for table in root.find_all(exp.Table):
                if not table.args.get("catalog") and table.name.lower() not in ctes:
                    table.set("catalog", exp.to_identifier(link_db))
                    if table.args.get("db") is None:
                        table.set("db", exp.to_identifier("dbo"))
        rowcount = rc.session.get("rowcount")
        if rowcount and isinstance(root, (exp.Select, exp.SetOperation)):
            limit = root.args.get("limit")
            if limit is None:
                root.set("limit", exp.Limit(expression=exp.Literal.number(rowcount)))
            elif isinstance(limit, exp.Limit) and int_literal(limit.expression) \
                    and not limit.args.get("limit_options"):
                limit.set("expression", exp.Literal.number(min(rowcount, int(limit.expression.name))))
            else:
                _refuse(rc, "R25", detail="SET ROWCOUNT with TOP PERCENT, WITH TIES or an expression")
            rc.applied("B02")
        return root

    def _is_for_xml_idiom(select):
        """S14: STUFF((SELECT ',' + col .. FOR XML PATH('')), 1, 1, '')."""
        for_ = select.args.get("for_") or select.args.get("for")
        items = for_ if isinstance(for_, list) else [for_]
        text = " ".join(i.sql(dialect="tsql").upper() for i in items if isinstance(i, exp.Expr))
        if "JSON" in text or "PATH('')" not in text.replace(" ", "") or any(
                w in text for w in ("ROOT", "ELEMENTS", "RAW", "AUTO", "EXPLICIT")):
            return False
        if len(select.expressions) != 1 or isinstance(select.expressions[0], exp.Alias):
            return False
        node = select.parent
        for _ in range(4):  # Subquery, then .value('.', ..) of the TYPE form, then STUFF
            if node is None or isinstance(node, exp.Stuff):
                break
            node = node.parent
        return isinstance(node, exp.Stuff)

    def written_check(node, rc):
        """P5, A function name that the user wrote without a schema and that
        SQL Server does not have (NVL, LENGTH, SUBSTR, CEIL, CURRENT_TIMESTAMP() ..: the parser mark
        ``tsql_dialects.WRITTEN``) raises on SQL Server (Msg 195 or the measured syntax error), while the target has
        a function of that name: R25 with the SQL Server error. A table source (a table-valued function in FROM or
        APPLY) keeps its present handling. The names that the pre-pass writes (``tsql_dialects.PREPASS_FUNCTIONS``:
        FORMAT renamed TSQLX_FORMAT by D18, the XML .value of S14) are a rule's; ``_prepass_batch`` refuses them when
        the user wrote them. A call with an argument count that SQL Server rejects (``tsql_dialects.arity_refusal``)
        and an ODBC escape whose translation is not measured (``tsql_dialects.odbc_refusal``) are R25 too."""
        if isinstance(node.parent, (exp.Table, exp.Lateral)):
            return
        for space, name in tsql_dialects.written_names(node):
            if not tsql_dialects.sqlserver_has(space, name) and name not in tsql_dialects.PREPASS_FUNCTIONS:
                rc.refuse("R25", node=node, detail=tsql_dialects.sqlserver_refusal(space, name))
                return
            if space == "odbc" and name not in tsql_dialects.SQLSERVER_ODBC_EQUAL:
                rc.refuse("R25", node=node, detail=tsql_dialects.odbc_refusal(name))
                return
            refusal = tsql_dialects.arity_refusal(name, tsql_dialects.written_arguments(node, space, name)) \
                if space == "call" else None
            if refusal is not None:
                rc.refuse("R25", node=node, detail=refusal)
                return

    def refuse_scan(root, rc):
        """P5: the AST refusals of spec 1.6 layer 2 (and V02). A four-part name is R11 here, before the edge pass
        reads the unknown types of its columns (decision j). Each function node first goes through
        ``written_check``."""
        for node in list(root.walk()):
            written_check(node, rc)
            if isinstance(node, exp.Command):
                _refuse(rc, _command_refusal(node), detail="the parser read part of it as a command")
            elif isinstance(node, exp.Execute):
                _refuse(rc, "R04")
            elif isinstance(node, exp.Table):
                name = node.name or ""
                ident = node.this
                if isinstance(ident, exp.Dot):
                    rc.refuse("R11", node=node)
                if name.startswith("#") or (isinstance(ident, exp.Identifier)
                                            and (ident.args.get("temporary") or ident.args.get("global_"))):
                    rc.refuse("R05", node=node)
                if (node.db or "").lower() == "sys" and name.lower() not in SYS_SHIMS:
                    rc.refuse("R32", node=node)
            elif isinstance(node, exp.Parameter) and _global_name(node) is not None:
                name = _global_name(node)
                if name == "DATEFIRST" and rc.enabled("V02"):
                    value = exp.Literal.number(rc.session["datefirst"])
                    value.type = build_type("int")
                    value.meta["tsql_type"] = True
                    value.meta["tsql_v02_value"] = True
                    node.replace(value)
                    rc.applied("V02")
                elif name == "IDENTITY":
                    rc.refuse("R22", node=node)
                elif name not in ALLOWED_GLOBALS:
                    rc.refuse("R23", node=node)
            elif isinstance(node, exp.Anonymous):
                rid = REFUSED_FUNCTIONS.get((node.name or "").upper())
                if rid:
                    rc.refuse(rid, node=node)
            elif isinstance(node, exp.Rand) and node.this is not None:
                rc.refuse("R35", node=node)
            elif isinstance(node, exp.Select):
                if (node.args.get("for_") or node.args.get("for")) and not _is_for_xml_idiom(node):
                    rc.refuse("R31", node=node)
                into = node.args.get("into")
                if into is not None and (into.find(exp.Table) is not None
                                         and (into.find(exp.Table).name or "").startswith("#")):
                    rc.refuse("R05", node=node)
                limit = node.args.get("limit")
                options = limit.args.get("limit_options") if isinstance(limit, exp.Limit) else None
                if options is not None and options.args.get("with_ties") and not node.args.get("order"):
                    rc.refuse("R15", node=node)
            elif isinstance(node, (exp.Update, exp.Delete)) and node.args.get("limit") is not None:
                rc.refuse("R16", node=node)
            elif isinstance(node, exp.NextValueFor) and node.args.get("order"):
                rc.refuse("R21", node=node)
            elif isinstance(node, (exp.BitwiseLeftShift, exp.BitwiseRightShift)):
                # SQL Server 2022 shifts within the bit width of the left operand (1 << 32 is 0, 255 of a tinyint
                # << 1 is 254) and shifts a negative value as unsigned (-8 >> 1 is 2147483644); Oracle has no shift
                # operator and PostgreSQL shifts by the count modulo the width, with the sign
                rc.refuse("R25", node=node, detail="the operator %s needs a rule that this build does not have (SQL "
                                                   "Server shifts within the bit width of the left operand)"
                          % ("<<" if isinstance(node, exp.BitwiseLeftShift) else ">>"))

    def mode_check(root, rc):
        """P6: Read runs a query only; Write runs a change or DDL (R48). W14 for Oracle DDL / TRUNCATE / SELECT INTO."""
        select_into = isinstance(root, exp.Select) and root.args.get("into") is not None
        if not rc.write:
            # a SELECT .. INTO anywhere in the tree (the first branch of a UNION too) makes a table
            if not isinstance(root, exp.Query) or select_into \
                    or any(s.args.get("into") is not None for s in root.find_all(exp.Select)):
                _refuse(rc, "R48", node=root)
            return
        if not (isinstance(root, WRITE_KINDS) or select_into):
            _refuse(rc, "R48", message="Write runs INSERT, UPDATE, DELETE, MERGE, TRUNCATE, SELECT INTO or DDL. Use "
                                       "Read for a query.")
        if rc.oracle and (select_into or isinstance(root, (exp.TruncateTable, exp.Create, exp.Alter, exp.Drop))):
            rc.warn("W14")

    # -- P7 types -------------------------------------------------------------------------------------------------

    def _cte_names(root):
        return {c.alias_or_name.lower() for c in root.find_all(exp.CTE)}

    def _write_targets(write):
        """The target tables of an UPDATE (``this``) or a DELETE (``tables`` of ``DELETE a FROM ..``, else ``this``)."""
        if isinstance(write, exp.Delete) and write.args.get("tables"):
            return [t for t in write.args["tables"] if isinstance(t, exp.Table)]
        return [write.this] if isinstance(write.this, exp.Table) else []

    def _own_from_aliases(write, rc):
        """{lower alias: TableInfo} of the catalogue tables of the write's own FROM (``UPDATE .. FROM t a JOIN ..``,
        ``DELETE a FROM t a``): its FROM and JOIN tables, not a table of a subquery, a derived table or a CTE body,
        whose aliases SQL Server does not see from the target."""
        source = write.args.get("from_") if isinstance(write, exp.Update) else (
            write.this if isinstance(write, exp.Delete) and write.args.get("tables") else None)
        aliases = {}
        if not isinstance(source, exp.Expr):  # DELETE t WHERE ..: tables [t], this False
            return aliases
        for table in source.find_all(exp.Table):
            node = table.parent
            while node is not None and node is not write and not isinstance(
                    node, (exp.Select, exp.SetOperation, exp.Subquery, exp.CTE)):
                node = node.parent
            if node is write and table.alias:
                info = rc.schema.table(table.catalog or None, table.db or None, table.name)
                if info is not None:
                    aliases.setdefault(table.alias.lower(), info)
        return aliases

    def _resolve_tables(root, rc):
        """meta["tsql_table"] on every catalogue table of the statement; returns the names not found. The target of
        ``UPDATE o .. FROM orders o`` and ``DELETE a FROM t a`` is an alias of a FROM table of that write; any other
        target is the catalogue table of its name."""
        missing = []
        ctes = _cte_names(root)
        for write in root.find_all(exp.Update, exp.Delete):
            aliases = _own_from_aliases(write, rc)
            for table in _write_targets(write):
                if not table.args.get("db") and not table.args.get("catalog") and not table.alias \
                        and table.name.lower() in aliases:
                    table.meta["tsql_table"] = aliases[table.name.lower()].key
                    table.meta["tsql_target_alias"] = True
        for table in root.find_all(exp.Table):
            if isinstance(table.this, exp.Dot) or not table.name or table.meta_get("tsql_target_alias"):
                continue
            if not table.args.get("db") and not table.args.get("catalog") and table.name.lower() in ctes:
                continue
            if _made_or_dropped(table):
                continue  # the object that the statement makes, drops or changes (DDL), or SELECT .. INTO
            catalog = table.catalog or None
            db = table.db or None
            info = rc.schema.table(catalog, db, table.name)
            if info is not None:
                table.meta["tsql_table"] = info.key if info.synonym is None else (
                    (catalog or rc.schema.home).lower(), (db or "dbo").lower(), table.name.lower())
            else:
                missing.append(".".join(p for p in (catalog, db, table.name) if p))
        return missing

    def _made_or_dropped(table):
        parent = table.parent
        if isinstance(parent, exp.Schema):
            parent = parent.parent
        if isinstance(parent, exp.Drop):
            return True
        return isinstance(parent, (exp.Into, exp.Create, exp.Alter)) and (parent.this is table
                                                                          or parent.this is table.parent)

    def _number_nodes(root, start):
        n = start
        for node in root.walk():
            if node.meta_get("nid") is None:
                node.meta["nid"] = n
                n += 1
        return n

    def _twins(nodes):
        """{nid: the first node of ``nodes`` with that nid}: the nodes of an annotated typing copy, by the number that
        ``_number_nodes`` gave the user's node before the copy."""
        by_nid = {}
        for node in nodes:
            nid = node.meta_get("nid")
            if nid is not None and nid not in by_nid:
                by_nid[nid] = node
        return by_nid

    def _take_type(node, twin):
        """``node`` takes the type of ``twin``, its node in an annotated typing copy, unless a rule wrote the T-SQL
        type of ``node`` (its ``tsql_type`` mark: the declared type of a V01 value, where SQLGlot's annotate pass gives
        the literal the type of its text). ``type_tree`` and the branch of ``p7_types`` with no catalogue take the
        types here."""
        if twin is not None and twin.type is not None and not node.meta_get("tsql_type"):
            node.type = twin.type.copy()

    def _dateadd_text_types(copy):
        """In the typing copy: DATEADD of a text is datetime in SQL Server (the return type of a string literal date
        argument), where SQLGlot types DATEADD(day, 1, '2024-02-28') as DATE. The CAST makes the copy type the call and
        every derived column that reads it (``s.v`` of ``(SELECT DATEADD(day, 1, '2024-02-28') AS v) s``: style 0 text
        'Feb 29 2024 12:00AM'; write matrix)."""
        for node in list(copy.find_all(exp.DateAdd)):
            date = node.this
            if isinstance(date, exp.National) or (isinstance(date, exp.Literal) and date.is_string):
                node.set("this", exp.Cast(this=date.copy(), to=exp.DataType.build("DATETIME")))

    def type_tree(root, rc, only_missing=False):
        """Types and catalogue keys of the user's nodes from a qualified, annotated copy (spec P7). The second pass
        (``only_missing``, after P10) also types the nodes that the rules made; it marks them ``tsql_rule_made`` so
        that the rename pass writes them as the rule made them (their nid only maps the types). It copies, qualifies
        and annotates the statement only when a made node needs it, and it empties the memo of the type owner
        (``tsql_expr.TYPE_MEMO``: the types change here)."""
        schema = rc.schema
        if only_missing:
            made = []
            for node in root.walk():
                if node.meta_get("nid") is None:
                    node.meta["tsql_rule_made"] = True
                    made.append(node)
            rc.data.pop(tsql_expr.TYPE_MEMO, None)
            if not _second_pass_needed(root, made):
                rc.data["nid"] = _number_nodes(root, rc.data.get("nid", 1))
                for column in root.find_all(exp.Column):
                    info = rc.column(column)
                    if info is not None and info.tsql and (column.type is None
                                                           or column.type.this == exp.DataType.Type.UNKNOWN):
                        column.type = build_type(info.tsql)
                return True
        rc.data["nid"] = _number_nodes(root, rc.data.get("nid", 1))
        mirrors = _order_mirrors(root)
        copy = root.copy()
        _unnamed_projections(copy)
        side, loose = _typing_chain(copy)
        qualified = True
        try:
            copy = qualify(copy, schema=schema.mapping, dialect="tsql", catalog=schema.home, db="dbo",
                           validate_qualify_columns=False, quote_identifiers=False, identify=False)
        except Exception as exc:  # noqa: BLE001 - qualify raises AssertionError and others
            qualified = False
            rc.data["qualify_error"] = "%s: %s" % (type(exc).__name__, _detail(exc))
            copy = root.copy()
            side, loose = None, []
        _dateadd_text_types(copy)
        try:
            copy = annotate_types(copy, schema=schema.mapping, dialect="tsql")
            if side is not None:
                _dateadd_text_types(side)
                side = TypeAnnotator(schema=ensure_schema(schema.mapping, dialect="tsql")).annotate(
                    side, annotate_scope=False)
        except Exception as exc:  # noqa: BLE001
            rc.data["annotate_error"] = "%s: %s" % (type(exc).__name__, _detail(exc))
            return False
        for link in loose:
            link.type = exp.DataType.Type.UNKNOWN
        keys = _column_keys(copy, rc, scopes=qualified)
        by_nid = _twins(itertools.chain(copy.walk(), side.walk() if side is not None else (), loose))
        for node in root.walk():
            twin = by_nid.get(node.meta_get("nid"))
            if twin is None:
                twin = by_nid.get(mirrors.get(node.meta_get("nid")))
            if twin is None:
                continue
            if isinstance(node, exp.Column):
                key = keys.get(id(twin))
                if key is not None and (not only_missing or node.meta_get("tsql_col") is None):
                    node.meta["tsql_col"] = key
            if only_missing and node.type is not None and node.type.this != exp.DataType.Type.UNKNOWN:
                continue
            _take_type(node, twin)
        if isinstance(root, (exp.Update, exp.Delete, exp.Merge)) and (not qualified or _untyped_columns(root, False)):
            _type_proxy(root, rc)
        for column in root.find_all(exp.Column):
            info = rc.column(column)
            if info is not None and info.tsql and (column.type is None
                                                   or column.type.this == exp.DataType.Type.UNKNOWN):
                column.type = build_type(info.tsql)
        if only_missing:
            rc.data.pop(tsql_expr.TYPE_MEMO, None)
        return qualified

    def _order_mirrors(root):
        """{nid of a node of an ORDER BY expression: nid of the node at its place in the select-list expression that
        it repeats}. SQLGlot's qualify writes such an ORDER BY expression as the alias of the select item (``ORDER BY
        _col_0``), so the copy has no twin of its nodes, and a column of it had no type (decision j:
        ``SELECT COALESCE(state, UPPER(city)) .. GROUP BY COALESCE(..) ORDER BY COALESCE(..)``
        refused "the type of state is not known"); the nodes take the types and keys of the select item."""
        out = {}
        for select in root.find_all(exp.Select):
            order = select.args.get("order")
            if order is None:
                continue
            items = {}
            for item in select.expressions:
                value = item.this if isinstance(item, exp.Alias) else item
                items.setdefault(value.sql(dialect="tsql"), value)
            for ordered in order.expressions:
                value = ordered.this
                if isinstance(value, (exp.Column, exp.Literal)) or value is None:
                    continue
                twin = items.get(value.sql(dialect="tsql"))
                if twin is None:
                    continue
                for a, b in zip(value.walk(), twin.walk()):
                    if type(a) is type(b) and a.meta_get("nid") is not None and b.meta_get("nid") is not None:
                        out[a.meta_get("nid")] = b.meta_get("nid")
        return out

    GENERATOR_TYPED = (exp.Div, exp.Round, exp.Concat, exp.Day, exp.Month, exp.Year)

    def _second_pass_needed(root, made):
        """Cost: the second typing pass copies, qualifies and annotates the whole statement
        again. With one type owner (``tsql_expr.sql_type``: a made node carries its T-SQL type or the owner computes
        it from its operands) it is needed only for a column reference that a rule of P8 to P10 made without a
        catalogue key (``tsql_query._ref``: the pass binds it to its catalogue column, for its type and its spelling
        in the rename pass; a reference to a derived table that a rule made, such as ``wb_.w1_`` of the write
        boundary, has the type of its source item from the owner), for a made node that the SQLGlot generator writes
        from the types of its operands, or an operand of one (``GENERATOR_TYPED``: Div, the PostgreSQL CAST AS DOUBLE
        PRECISION of an untyped division and the Oracle truncated integer division, as Q02 TOP PERCENT divides its
        count by 100.0; Round, the PostgreSQL CAST of a double; Concat, the COALESCE of a part that is not text; Day,
        Month and Year of an integer) and for an UPDATE, DELETE or MERGE whose columns have no type yet
        (``_type_proxy``)."""
        for node in made:
            if isinstance(node, exp.Column) and not isinstance(node.this, exp.Star) \
                    and node.meta_get("tsql_col") is None and not node.meta_get("tsql_raw") \
                    and not node.meta_get("tsql_shim") and tsql_expr.derived_column_type(node) is None:
                return True
            if isinstance(node, GENERATOR_TYPED) or isinstance(node.parent, GENERATOR_TYPED):
                return True
        return isinstance(root, (exp.Update, exp.Delete, exp.Merge)) and bool(_untyped_columns(root))

    SET_CHAIN_ARGS = ("this", "expression", "distinct")

    def _set_chain_link(node, kind, distinct):
        return type(node) is kind and node.args.get("distinct") == distinct and not any(
            value for key, value in node.args.items() if key not in SET_CHAIN_ARGS)

    CONSTANT_STOPS = (exp.Column, exp.Table, exp.Star, exp.Dot, exp.Query, exp.Subquery)

    def _constant_select(node):
        """A select of values only: qualify has
        nothing to bind in it, and its types do not depend on the statement around it."""
        return isinstance(node, exp.Select) and not any(
            value for key, value in node.args.items() if key != "expressions") and not any(
            item.find(*CONSTANT_STOPS) for item in node.expressions)

    def _balanced(operands, spare):
        """A balanced tree of ``operands`` (in their order) on the links ``spare`` (taken from its end)."""

        def build(lo, hi):
            if hi - lo == 1:
                return operands[lo]
            mid = (lo + hi + 1) // 2
            link = spare.pop()
            link.set("this", build(lo, mid))
            link.set("expression", build(mid, hi))
            return link

        return build(0, len(operands))

    def _typing_chain(copy):
        """The typing copy of a long chain of one set operator (``A UNION
        ALL B UNION ALL C ..``: the same class and the same ALL) that is the statement or the source of an INSERT.

        SQLGlot's qualify walks, for each scope of a left-deep chain, the left spine to its first branch
        (``named_selects``) and, for each branch, the scopes above it (``_expand_alias_refs``): n * n steps for n
        branches (1,000 branches: about 200 ms). The chain of the copy becomes a balanced tree of its operands in their
        order (about n steps). A select of values only after the second operand (``_constant_select``: the 1,000-row
        INSERT .. SELECT .. UNION ALL of a data load) leaves the copy for a second balanced tree that is annotated
        without qualify and without scopes (it has nothing to bind, and annotate types a value without a column the
        same way in a scope and outside one: SQLGlot's ``annotate_scope=False``, the partial type inference of
        non-column expressions; the copy keeps the first two operands, so the names of the chain and its shape
        stay). The chain is not a derived table, a CTE or a subquery, so no reader takes its column types
        from the shape (``_get_setop_column_types`` coerces the branches of a source only); each branch keeps its
        scope and its own types, and each link keeps its node id (a link that the two trees do not need is typed
        UNKNOWN, as annotate types a link), so the translation reads the same types and catalogue keys. The tree of
        the translation keeps its chain. Returns (the second tree or None, the links outside both trees)."""
        top = copy.args.get("expression") if isinstance(copy, exp.Insert) else copy
        if not isinstance(top, exp.SetOperation):
            return None, []
        kind, distinct = type(top), top.args.get("distinct")
        links, operands, node = [top], [top.expression], top.this
        while _set_chain_link(node, kind, distinct):
            links.append(node)
            operands.append(node.expression)
            node = node.this
        if len(operands) < 3:
            return None, []
        operands.append(node)
        operands.reverse()
        spare = links[1:]
        side = [o for o in operands[2:] if _constant_select(o)]
        if len(side) < 2:
            side = []
        kept = operands[:2] + [o for o in operands[2:] if not side or not _constant_select(o)]
        mid = (len(kept) + 1) // 2
        left, right = _balanced(kept[:mid], spare), _balanced(kept[mid:], spare)
        top.set("this", left)
        top.set("expression", right)
        tree = _balanced(side, spare) if side else None
        return tree, spare

    def _unnamed_projections(copy):
        """An unaliased projection that is not a column has no name on SQL Server, so a bare ORDER BY name of its
        query is a column of the sources. SQLGlot names CAST(col ..) and CASE .. ELSE col END after col and binds the
        ORDER BY name to it (T03 then typed an int key as text); in the typing copy such a projection gets a name that
        no ORDER BY holds."""
        for select in copy.find_all(exp.Select):
            if select.args.get("order") is None:
                continue
            for i, item in enumerate(select.expressions):
                if not isinstance(item, (exp.Alias, exp.Column, exp.Star)):
                    select.expressions[i] = exp.Alias(this=item, alias=exp.to_identifier("tsql_unnamed_%d" % i))
                    select.expressions[i].parent = select

    def _pg_output_name(node):
        """The name that PostgreSQL gives an unaliased projection (FigureColname): a column its name, a CAST or a
        parenthesis the name of its value, a CASE the name of its ELSE value (else "case"), a function its name."""
        while isinstance(node, exp.Paren):
            node = node.this
        if isinstance(node, exp.Column):
            return node.name.lower()
        if isinstance(node, (exp.Cast, exp.TryCast)):
            return _pg_output_name(node.this)
        if isinstance(node, (exp.Case, exp.If)):  # IIF is an exp.If, written as CASE
            default = node.args.get("default" if isinstance(node, exp.Case) else "false")
            return (_pg_output_name(default) if default is not None else None) or "case"
        if isinstance(node, exp.Func):
            found = re.match(r"\s*([A-Za-z_]\w*)\s*\(", node.sql(dialect=tsql_dialects.PostgresX))
            return found.group(1).lower() if found else None
        return None

    def _pg_order_names(root):
        """PostgreSQL binds a bare ORDER BY name to an output column first; SQL Server gives an unaliased projection
        no name. A projection that PostgreSQL would name as a bare ORDER BY name of its query gets the alias
        "?column?" (the PostgreSQL name of an unnamed value), so the name is the column of the sources there too ."""
        for select in root.find_all(exp.Select):
            order = select.args.get("order")
            if order is None:
                continue
            names = {o.this.name.lower() for o in order.expressions
                     if isinstance(o, exp.Ordered) and isinstance(o.this, exp.Column) and not o.this.table}
            if not names:
                continue
            for i, item in enumerate(select.expressions):
                if not isinstance(item, (exp.Alias, exp.Column, exp.Star)) and _pg_output_name(item) in names:
                    select.expressions[i] = exp.Alias(this=item, alias=exp.to_identifier("?column?", quoted=True))
                    select.expressions[i].parent = select

    def _dml_proxy(root):
        """A SELECT with the same sources, WITH and WHERE as an UPDATE or DELETE, holding copies of its expressions
        (same nids), so that qualify can type a write that it cannot qualify itself (UPDATE .. FROM .. JOIN,
        UPDATE through a CTE, DELETE a FROM t a JOIN ..)."""
        if isinstance(root, exp.Update):
            items = []
            for eq in root.expressions:
                if isinstance(eq, exp.EQ):
                    items += [eq.this.copy(), eq.expression.copy()]
            source = root.args.get("from_")
            target = root.this
        elif isinstance(root, exp.Delete):
            items = [exp.Literal.number(1)]
            source = None
            # DELETE a FROM t a ..: this is the FROM; DELETE t WHERE ..: this is False and the target is in tables
            target = root.this if isinstance(root.this, exp.Table) else next(iter(_write_targets(root)), None)
        elif isinstance(root, exp.Merge):
            items = [c.copy() for c in root.args["whens"].find_all(exp.Column)] if root.args.get("whens") else []
            using = root.args.get("using")
            if not isinstance(root.this, exp.Table) or using is None:
                return None
            proxy = exp.Select(expressions=items or [exp.Literal.number(1)])
            proxy.set("from_", exp.From(this=root.this.copy()))
            proxy.set("joins", [exp.Join(this=using.copy(), on=root.args["on"].copy() if root.args.get("on")
                                         else exp.true())])
            if root.args.get("with_") is not None:
                proxy.set("with_", root.args["with_"].copy())
            return proxy
        else:
            return None
        proxy = exp.Select(expressions=items or [exp.Literal.number(1)])
        joins = []
        if source is not None:
            first = source.this.copy()
        elif isinstance(target, exp.Table):
            first = target.copy()
        else:
            return None
        if isinstance(first, exp.Table) and first.args.get("joins"):
            joins = list(first.args["joins"])
            first.set("joins", None)
        names = {(first.alias_or_name or "").lower()} | {(j.this.alias_or_name or "").lower() for j in joins}
        if source is not None and isinstance(target, exp.Table) and target.name.lower() not in names:
            joins.append(exp.Join(this=target.copy()))
        proxy.set("from_", exp.From(this=first))
        if joins:
            proxy.set("joins", [j.copy() for j in joins])
        for key in ("where", "with_"):
            if root.args.get(key) is not None:
                proxy.set(key, root.args[key].copy())
        return proxy

    def _type_proxy(root, rc):
        """Types of an UPDATE / DELETE from its proxy SELECT, for the nodes that are still without a type."""
        proxy = _dml_proxy(root)
        if proxy is None:
            return
        try:
            proxy = qualify(proxy, schema=rc.schema.mapping, dialect="tsql", catalog=rc.schema.home, db="dbo",
                            validate_qualify_columns=False, quote_identifiers=False, identify=False)
            proxy = annotate_types(proxy, schema=rc.schema.mapping, dialect="tsql")
        except Exception:  # noqa: BLE001 - the write is then refused (R19) as before
            return
        keys = _column_keys(proxy, rc)
        by_nid = {}
        for node in proxy.walk():
            nid = node.meta_get("nid")
            if nid is not None and nid not in by_nid:
                by_nid[nid] = node
        for node in root.walk():
            twin = by_nid.get(node.meta_get("nid"))
            if twin is None or node.meta_get("tsql_type"):
                continue
            if isinstance(node, exp.Column) and node.meta_get("tsql_col") is None and id(twin) in keys:
                node.meta["tsql_col"] = keys[id(twin)]
            if (node.type is None or node.type.this == exp.DataType.Type.UNKNOWN) and twin.type is not None \
                    and twin.type.this != exp.DataType.Type.UNKNOWN:
                node.type = twin.type.copy()

    def _alias_refs(tree):
        """ids of the bare ORDER BY names that name a select-list alias: T-SQL binds them to the alias (N02), so they
        are not columns of the FROM tables."""
        out = set()
        for holder in [tree] + list(tree.find_all(exp.Select, exp.SetOperation)):
            order = holder.args.get("order")
            source = tsql_names.header_select(holder) if order is not None else None
            if source is None:
                continue
            aliases = {item.alias.lower() for item in source.expressions if isinstance(item, exp.Alias)}
            for ordered in order.expressions:
                column = ordered.this
                if isinstance(column, exp.Column) and not column.table and column.name.lower() in aliases:
                    out.add(id(column))
        return out

    RELATION_HOLDERS = (exp.Select, exp.Update, exp.Delete, exp.Insert, exp.Merge)

    def _cte_reference(table, ctes):
        """True for a table reference that names a CTE of the statement (no database or owner part): SQL Server reads
        the CTE there, not a catalogue table of that name (``_resolve_tables`` gives it no table key either)."""
        return not table.args.get("db") and not table.args.get("catalog") and table.name.lower() in ctes

    def _relations(copy, rc, ctes):
        """{id(select or write): [(lower names, TableInfo or None, cte)]}: the table references of each select or
        write that holds them (its FROM, JOIN, target, USING), each under its name and its alias: a catalogue table
        (TableInfo), a CTE reference (cte True, a derived relation) or an unknown table (None). The target of
        ``UPDATE o .. FROM orders o`` names the FROM table (``tsql_target_alias``): it is not a relation of its own.
        Also the derived relations of each query (a derived table, a VALUES table, an APPLY
        query or VALUES, STRING_SPLIT; ``tsql_binding.relations``), under their alias, with info None and in the
        place of ``cte`` the set of their output names (``tsql_binding.output_names``; True when they are unknown):
        a name that such a relation shows is a derived column, which gets no catalogue key."""
        out = {}
        for table in copy.find_all(exp.Table):
            if isinstance(table.this, (exp.Dot, exp.Func)) or not table.name or table.meta_get("tsql_target_alias"):
                continue
            holder = table.parent
            while holder is not None and not isinstance(holder, RELATION_HOLDERS):
                holder = holder.parent
            if holder is None:
                holder = copy
            cte = _cte_reference(table, ctes)
            info = None if cte else rc.schema.table(table.catalog or None, table.db or None, table.name)
            names = {table.name.lower()} | ({table.alias.lower()} if table.alias else set())
            out.setdefault(id(holder), []).append((names, info, cte))
        for holder in copy.find_all(*RELATION_HOLDERS):
            for relation in tsql_binding.relations(holder):
                if isinstance(relation, exp.Table) and not isinstance(relation.this, exp.Func):
                    continue
                shown = tsql_binding.output_names(relation, rc)
                name = tsql_binding.relation_name(relation)
                out.setdefault(id(holder), []).append(({name} if name else set(), None,
                                                       True if shown is None else shown))
        return out

    def _visible_holders(column, copy):
        """The selects and writes whose relations ``column`` sees, innermost first (correlation reads the enclosing
        ones), then the statement ``copy`` itself (a DDL statement holds its tables); a CTE body sees only its own."""
        out = []
        node = column.parent
        while node is not None:
            if isinstance(node, RELATION_HOLDERS):
                out.append(node)
            if isinstance(node, exp.CTE):
                return out
            node = node.parent
        if not any(holder is copy for holder in out):
            out.append(copy)
        return out

    def _write_targets_of(copy):
        """ids of the columns that name a target column of the write ``copy``: the SET columns of an UPDATE and of a
        MERGE WHEN MATCHED, the column list of a MERGE WHEN NOT MATCHED INSERT."""
        sets = []
        if isinstance(copy, exp.Update):
            sets = [copy]
        elif isinstance(copy, exp.Merge) and copy.args.get("whens") is not None:
            for when in copy.args["whens"].expressions:
                then = when.args.get("then")
                if isinstance(then, exp.Update):
                    sets.append(then)
                elif isinstance(then, exp.Insert) and isinstance(then.this, (exp.Tuple, exp.Schema)):
                    yield from (id(c) for c in then.this.expressions if isinstance(c, exp.Column))
        for update in sets:
            yield from (id(eq.this) for eq in update.expressions
                        if isinstance(eq, exp.EQ) and isinstance(eq.this, exp.Column))

    def _visible_info(column, copy, relations, candidate, root_write, target_info):
        """The TableInfo of the relation that ``column`` reads, or None. A qualified name: the nearest visible relation
        of that name (a CTE, a derived relation or an unknown table: None; ``inserted`` / ``deleted`` of OUTPUT: the
        write target). A bare name: ``candidate`` (the write target, else the one catalogue table of the statement)
        when it is visible, and no CTE, no derived relation that shows the name and no
        other catalogue table with a column of that name comes first."""
        holders = _visible_holders(column, copy)
        if column.table:
            name = column.table.lower()
            for holder in holders:
                for names, info, _ in relations.get(id(holder), ()):
                    if name in names:
                        return info
            return target_info if name in ("inserted", "deleted") and any(h is root_write for h in holders) else None
        if candidate is None:
            return None
        lower = column.name.lower()
        for holder in holders:
            rels = relations.get(id(holder), ())
            if any(cte is True or (cte and lower in cte) for _, _, cte in rels):
                return None
            if any(info is not None and info.key != candidate.key and lower in info.columns for _, info, _ in rels):
                return None
            if any(info is not None and info.key == candidate.key for _, info, _ in rels) or (
                    holder is root_write and candidate is target_info):
                return candidate
        return None

    def _column_keys(copy, rc, scopes=True):
        """id(column of the copy) -> side key of its catalogue column: the one scoped resolver of names. The scopes of the
qualified copy bind first. Every other column (the
        SET, WHERE and VALUES columns of a write, a copy that qualify could not qualify) binds to a relation that is
        visible from it (``_visible_info``: its own select or write and the enclosing ones, never across a CTE body),
        and a CTE comes before a catalogue table of its name: a CTE column is a derived column and gets no key
        (``derived_column_type`` types it). The SET column of an UPDATE through a CTE binds to the base column of the
        CTE item at its position (``tsql_expr.cte_target_column``; M07 writes that column), a SET or INSERT column of
        another write to its target table. A bare ORDER BY name of a select-list alias gets no key.

        The key is the catalogue binding of a column
        (``tsql_binding.binding_of`` gives it from ``meta["tsql_col"]``); a name that a derived relation of a visible
        query shows (a derived table, a VALUES table, an APPLY query or VALUES, STRING_SPLIT: ``_relations``) is a
        derived column and gets no key, and its derived, outer, VALUES or function binding comes from the same
        resolver (``tsql_binding.resolve``) on the statement tree at its first read: this copy is qualified and
        annotated by SQLGlot, and the rules never see its nodes."""
        out = {}
        schema = rc.schema
        alias_refs = _alias_refs(copy)
        ctes = _cte_names(copy)
        try:
            scope_list = list(traverse_scope(copy)) if scopes else []
        except Exception:  # noqa: BLE001 - DML and DDL trees
            scope_list = []
        for scope in scope_list:
            sources = {}
            for alias, source in scope.sources.items():
                if isinstance(source, exp.Table) and not _cte_reference(source, ctes):
                    info = schema.table(source.catalog or None, source.db or None, source.name)
                    if info is not None:
                        sources[alias.lower()] = info
            for column in scope.columns:
                if id(column) in alias_refs:
                    continue
                info = sources.get((column.table or "").lower())
                if info is None and not column.table and len(sources) == 1:
                    info = next(iter(sources.values()))
                col = info.columns.get(column.name.lower()) if info is not None else None
                if col is not None:
                    out[id(column)] = info.key + (column.name.lower(),)
        relations = _relations(copy, rc, ctes)
        root_write = copy if isinstance(copy, (exp.Update, exp.Delete, exp.Insert, exp.Merge)) else None
        target = copy.this if root_write is not None else None
        if isinstance(target, exp.Schema):
            target = target.this
        target_info = target_cte = None
        if isinstance(target, exp.Table):
            if _cte_reference(target, ctes):
                target_cte = target
            else:
                target_info = rc.table(target) if target.meta_get("tsql_target_alias") else schema.table(
                    target.catalog or None, target.db or None, target.name)
                if target_info is None and not target.db:
                    target_info = next((info for names, info, _ in relations.get(id(copy), ())
                                        if info is not None and target.name.lower() in names), None)
        infos = {id(info): info for rels in relations.values() for _, info, _ in rels if info is not None}
        if target_info is not None:
            infos[id(target_info)] = target_info
        candidate = target_info or (next(iter(infos.values())) if len(infos) == 1 else None)
        written = set(_write_targets_of(copy)) if root_write is not None else set()
        for column in copy.find_all(exp.Column):
            if id(column) in out or id(column) in alias_refs:
                continue
            if id(column) in written:
                if target_cte is not None:
                    col = tsql_expr.cte_target_column(copy, column, rc)
                    if col is not None:
                        out[id(column)] = tuple(col.table) + (col.name.lower(),)
                elif target_info is not None and column.name.lower() in target_info.columns:
                    out[id(column)] = target_info.key + (column.name.lower(),)
                continue
            info = _visible_info(column, copy, relations, candidate, root_write, target_info)
            col = info.columns.get(column.name.lower()) if info is not None else None
            if col is not None:
                out[id(column)] = info.key + (column.name.lower(),)
        return out

    def p7_types(root, rc):
        schema = rc.schema
        if schema is None or schema.failed:
            if rc.write:
                _refuse(rc, "R19")
            rc.untyped_tables = ["all tables"]
            rc.warn("W19", tables="all tables")
            _number_nodes(root, 1)
            copy = root.copy()
            try:
                annotate_types(copy, dialect="tsql")
            except Exception:  # noqa: BLE001
                pass
            twins = _twins(copy.walk())
            for node in root.walk():
                _take_type(node, twins.get(node.meta_get("nid")))
            return
        missing = _resolve_tables(root, rc)
        if missing:
            rc.untyped_tables = missing
            if rc.write:
                _refuse(rc, "R19", node=root)
            rc.warn("W19", tables=", ".join(dict.fromkeys(missing)))
        qualified = type_tree(root, rc)
        untyped = _untyped_columns(root)
        if not qualified and untyped:
            rc.warn("W19", tables="this statement (%s)" % rc.data.get("qualify_error", "qualify failed"))
        rc.typed = qualified or not untyped
        if rc.write:
            for column in untyped:
                rc.refuse("R19", node=column)
        _long_and_spatial(root, rc)

    def _untyped_columns(root, bound=True):
        """The column references without a type and without a catalogue column (Write refuses them, R19). A
        column of an OUTPUT clause (M04 decides) and the ``$action`` pseudo-column of MERGE are not counted, nor
        (``bound``) a column that the type owner types through its binding. ``type_tree`` asks with ``bound`` False
        before the catalogue types reach the columns, so its proxy
        decision is the one of the SQLGlot types."""
        out = []
        for column in root.find_all(exp.Column):
            if isinstance(column.this, exp.Star) or (column.name or "").lower() == "$action" \
                    or column.find_ancestor(exp.Returning, exp.NextValueFor) is not None \
                    or (column.name.upper() == "DEFAULT" and not column.table and not column.this.args.get("quoted")):
                continue
            create = column.find_ancestor(exp.Create)
            if create is not None and (create.kind or "").upper() == "TABLE":
                continue  # the columns of the table that the statement makes
            if (column.type is None or column.type.this == exp.DataType.Type.UNKNOWN) \
                    and column.meta_get("tsql_col") is None and (not bound or _bound_type(column) is None):
                out.append(column)
        return out

    def _bound_type(column):
        """The type of ``column`` through its binding (``tsql_expr.derived_column_type``) with no memo left behind:
        P7 asks before the rules of P8 to P10 type the items of its source, and the memos of the type and of the
        binding belong to the readers after them."""
        had = {key: key in column.meta for key in ("tsql_derived_type", tsql_binding.MEMO)}
        try:
            return tsql_expr.derived_column_type(column)
        finally:
            for key, present in had.items():
                if not present:
                    column.meta.pop(key, None)

    def _long_and_spatial(root, rc):
        """R44 (Oracle LONG / LONG RAW outside the select list) and R45 (SDO_GEOMETRY in an expression)."""
        if not rc.oracle:
            return
        for column in root.find_all(exp.Column):
            info = rc.column(column)
            if info is None:
                continue
            kind = (info.target_type or "").upper()
            parent = column.parent
            bare = isinstance(parent, exp.Select) or (isinstance(parent, exp.Alias) and isinstance(parent.parent,
                                                                                                   exp.Select))
            if kind in ("LONG", "LONG RAW") and not bare:
                rc.refuse("R44", node=column, column=info.name)
            if info.tsql is None and not bare:
                rc.refuse("R45", node=column, column=info.name)

    # -- comments -------------------------------------------------------------------------------------------------

    def safe_comments(root):
        """Keep a comment only when it cannot end the target comment early or become an Oracle hint."""
        for node in root.walk():
            comments = node.comments
            if not comments:
                continue
            kept = []
            for comment in comments:
                if "*/" in comment or "/*" in comment or re.search(r"[\x00-\x08\x0b-\x1f]", comment):
                    continue
                text = comment.rstrip()
                if text.lstrip().startswith("+"):
                    text = " " + text.lstrip()
                kept.append(text)
            node.comments = kept or None

    # -- P15 output checks ----------------------------------------------------------------------------------------

    def output_check(sql, rc):
        if len(sql.encode("utf-8")) > MAX_BYTES:
            if rc.data.get("v01_size") and rc.data["v01_size"][2][1] > 1:
                _v01_too_long(rc, len(sql.encode("utf-8")))  # the copies of variable values made it too long
            _refuse(rc, "R51")
        try:
            if rc.postgres:
                if _statement_checks.pg_statement(sql) != sql:
                    raise _statement_checks.StatementError("the translation holds more than one statement")
            elif not rc.write:
                _statement_checks.oracle_read_check(sql)
        except _statement_checks.StatementError as exc:
            _refuse(rc, "R25", detail="the translation fails the output check: %s" % exc.message)

    # -- translate ------------------------------------------------------------------------------------------------

    def _pipeline(text, rc):
        batches = prepass(text, rc)
        rc.data["batch_texts"] = [b for b, _ in batches]
        rc.data["batch_offsets"] = [offset for _, offset in batches]
        statements = parse(batches, rc)
        _mark_money_literals(statements, rc)
        offsets = rc.data["batch_offsets"]
        for batch, statement in statements:
            rc.data["line_offset"] = offsets[batch] if batch < len(offsets) else 0
            tsql_expr.zero_subnormal_literals(statement, rc)
        for batch, statement in statements:
            rc.data["line_offset"] = offsets[batch] if batch < len(offsets) else 0
            tsql_query.value_queries(statement, rc)
            tsql_query.order_sources(statement)
        root = reduce(statements, rc)
        tsql_expr.syntax_errors(root, rc)
        rc.root = root
        tsql_dml.sequence_placement(root, rc)
        source_keyword = _first_word(root.sql(dialect="tsql"))
        if isinstance(root, exp.Select) and root.args.get("with_") is not None:
            source_keyword = "WITH"
        root = structural(root, rc)
        refuse_scan(root, rc)
        mode_check(root, rc)
        p7_types(root, rc)
        tsql_query.order_duplicates(root, rc)
        _v01_sources(root, rc)
        tsql_expr.static_type_errors(root, rc)
        tsql_expr.float_frame_order(root, rc)
        tsql_query.percentile_fractions(root, rc)
        tsql_names.n08_expand_star(root, rc)
        tsql_edges.elaborate(root, rc)
        tsql_expr.assign_conversion(root, rc)  # every written value, before the rule walks
        tsql_expr.default_conversion(root, rc)
        tsql_expr.int_parameter_casts(root, rc)
        tsql_dates.date_parameter_casts(root, rc)
        tsql_expr.assign_coverage(root, rc)
        root = walk(root, tsql_expr.once_rules(P8_RULES, rc), rc)
        tsql_literals.l06_warn(root, rc)
        root = walk(root, tsql_expr.once_rules(P9_RULES, rc), rc)
        root = walk(root, tsql_expr.once_rules(P10_RULES, rc), rc)
        if rc.schema is not None and not rc.schema.failed:
            type_tree(root, rc, only_missing=True)
        root = walk(root, tsql_expr.once_rules(P11_RULES, rc), rc)
        root = walk(root, tsql_expr.once_rules(P12_RULES, rc), rc)
        tsql_literals.l06_settle(root, rc)
        tsql_expr.final_write_check(root, rc)
        tsql_expr.final_volatile_check(root, rc)
        tsql_expr.final_cast_check(root, rc)
        tsql_dates.final_dto_text_check(root, rc)
        tsql_dates.final_dto_read_check(root, rc)
        tsql_edges.ledger_check(root, rc)
        for limit in root.find_all(exp.Limit):
            options = limit.args.get("limit_options")
            if options is not None and options.args.get("percent"):
                # never dropped (Oracle would write FETCH FIRST n ROWS): Q02 of the query rules rewrites it
                rc.refuse("R25", node=limit, detail="TOP .. PERCENT needs rule Q02, which this build does not have")
            if options is not None and options.args.get("with_ties"):
                # never dropped (Oracle would write FETCH FIRST n ROWS ONLY, PostgreSQL LIMIT n WITH TIES): Q03 of the
                # query rules writes FETCH FIRST n ROWS WITH TIES
                rc.refuse("R25", node=limit, detail="TOP .. WITH TIES needs rule Q03, which this build does not have")
        if rc.oracle and rc.returning is None:
            # OUTPUT on Oracle needs RETURNING .. INTO with out binds (M04 sets rc.returning); a bare RETURNING is
            # rejected by Oracle
            returning = root.find(exp.Returning)
            if returning is not None:
                rc.refuse("R20", message=ORACLE_OUTPUT_MESSAGE, node=returning)
        rc.root = root
        root = tsql_names.rename(root, rc)
        if rc.postgres:
            _pg_order_names(root)
        safe_comments(root)
        dialect = tsql_dialects.target_dialect(rc.target)
        try:
            sql = root.sql(dialect=dialect, pretty=True, unsupported_level=ErrorLevel.RAISE, copy=False)
        except UnsupportedError as exc:
            _refuse(rc, "R25", detail=_detail(exc))
        sql = sql.strip()
        if not isinstance(root, tsql_dml.PlsqlDropIfExists):  # a PL/SQL block keeps the ``;`` of its END
            sql = sql.rstrip(";").rstrip()
        output_check(sql, rc)
        tsql_expr.emitted_volatile_check(sql, rc)
        return sql, source_keyword

    def _mark_money_literals(statements, rc):
        """meta["tsql_money"] on each number literal that B08 found as a money literal ($2.5): V01 and L06 read it as
        money (L06: '' is money 0 there, as SQL Server converts it)."""
        ends = rc.data.get("money_ends")
        if not ends:
            return
        offsets = rc.data.get("batch_offsets") or []
        for batch, statement in statements:
            offset = offsets[batch] if batch < len(offsets) else 0
            for literal in statement.find_all(exp.Literal):
                if not literal.is_string and (offset, literal.meta_get("line"), literal.meta_get("col")) in ends:
                    literal.meta["tsql_money"] = True

    def translate(text, ctx, *, _disabled=frozenset()):
        """Translate one T-SQL text for ``ctx`` (a Context). Never raises for the user's text: a refusal is a
        Translation with ok False. Raises Unavailable when the version guard fails and ValueError for a bad context
        (also a schema whose ``kind`` is not the target)."""
        reason = problem()
        if reason is not None:
            raise Unavailable(reason)
        if not isinstance(ctx, Context) or ctx.target not in TARGETS or ctx.mode not in MODES:
            raise ValueError("ctx must be a tsql.Context with target in %s and mode in %s" % (TARGETS, MODES))
        if ctx.schema is not None and getattr(ctx.schema, "kind", None) != ctx.target:
            raise ValueError("ctx.schema is a %r schema, the target is %r: build the schema from a catalogue document "
                             "of the target" % (getattr(ctx.schema, "kind", None), ctx.target))
        options = ctx.options if isinstance(ctx.options, Options) else Options()
        if options.profile not in PROFILES:
            raise ValueError("profile must be one of %s" % (PROFILES,))
        started = time.perf_counter()
        with walks():  # the fast tree walks (tsql_base.walks) while the translator works, the SQLGlot ones after it
            schema = tsql_schema.for_profile(ctx.schema, options.profile)
        rc = RuleContext(ctx.target, ctx.mode, options, schema, _disabled)
        _capture_start()
        sql = keyword = source_keyword = None
        refusal = None
        try:
            with localcontext(DecimalContext(prec=DECIMAL_PRECISION)):
                with walks(), tsql_owner.translation():
                    if not isinstance(text, str) or not text.strip():
                        _refuse(rc, "R25", detail="the statement is empty")
                    sql, source_keyword = _pipeline(text, rc)
                    keyword = _first_word(sql)
        except RefuseError as exc:
            refusal = exc.refusal()
        except RecursionError:
            refusal = Refusal("R51", REFUSALS["R51"])
        except Exception as exc:  # noqa: BLE001 - an internal error is a refusal; the log gets the traceback
            log.exception("tsql internal error (%s)", type(exc).__name__)
            refusal = Refusal("R25", REFUSALS["R25"].format(detail="internal error %s" % type(exc).__name__))
        finally:
            messages = _capture_end()
        for message in messages:
            clean = " ".join(ANSI.sub("", message).split())[:300]
            if refusal is None or clean not in refusal.message:
                rc.warn("W27", message=clean)
                break
        if schema is None:
            state = "missing"
        elif schema.failed:
            state = "failed"
        elif rc.untyped_tables:
            state = "partial"
        else:
            state = "loaded"
        signature = schema.short_signature if schema is not None and not schema.failed else None
        translator = "tsql-translator %s; sqlglot %s; schema %s" % (PACKAGE_VERSION, sqlglot_found(),
                                                                    signature or "-")
        ok = refusal is None
        return Translation(ok=ok, sql=sql if ok else None, keyword=keyword if ok else None,
                           source_keyword=source_keyword, rules=list(rc.rules), warnings=list(rc.notes.values()),
                           refusal=refusal, returning=rc.returning if ok else None, schema_state=state,
                           translator=translator, elapsed_ms=int(round((time.perf_counter() - started) * 1000)),
                           schema_signature=signature)


else:  # the version guard failed: the translator is off

    def translate(text, ctx, *, _disabled=frozenset()):
        raise Unavailable(problem())

    def write_problem():
        return problem()
