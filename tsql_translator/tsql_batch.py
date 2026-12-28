import bisect
import itertools
import re
from collections.abc import Callable
from typing import NamedTuple

import sqlglot
from sqlglot import exp
from sqlglot.errors import ErrorLevel, ParseError, TokenError
from sqlglot.tokens import TokenType

from . import tsql_binding
from . import tsql_dialects
from . import tsql_names
from ._statement_checks import first_words, open_token
from .tsql_base import (INT_TYPES, REFUSAL_VARIANTS, T, balanced, dtype_text, mark_user, node_position, str_literal,
                        type_params, unwrap_query)
from .tsql_date_parse import FORMAT_NAME
from .tsql_dialects import clause_end, matching_paren
from .tsql_nodes import INDEX_OPTIONS_DETAIL, _bare_null_value, placed, result_values
from .tsql_rules import PREPASS_RULES
from .tsql_schema import MAX_FRACTION, MAX_MANTISSA, MAX_PRECISION, MAX_SIZES
from .tsql_types import INT_MIN_DIGITS

# -- small helpers --------------------------------------------------------------------------------------------

ANSI = re.compile(r"\x1b\[[0-9;]*m")
GO_TEXT = re.compile(r"(?i)go")
GO_LINE_DETAIL = "GO must stand alone on its line (a comment may follow it)"


class SetOption(NamedTuple):
    removed_values: str | None = None
    refusals: tuple = ((".*", "R24", "R24_set"),)
    refusal_in_write: str | None = None
    session_change: Callable | None = None
    silent_values: str | None = None


def _language_session(value):
    if "BRITISH" in value.upper():
        return {"language": "british", "dateformat": "dmy", "datefirst": 1}
    return {"language": "us_english", "dateformat": "mdy", "datefirst": 7}


# B02 in Read: options that change no row of a query (statistics output, plan choice, deadlock and cost limits,
# the session context; ANSI_WARNINGS OFF changes only warnings and the truncation of a write) are removed with
# W29 (silent_values). Write refuses them (R24): it runs one statement without session settings.
ON_ONLY = SetOption("ON", ((".*", "R24", "R24_default_only"),))
OFF_ONLY = SetOption("OFF", ((".*", "R24", "R24_no_run"),))
ON_OR_OFF = SetOption("ON|OFF")
INT_LIMIT = (r"-1|\d{1,9}|[01]\d{9}|20\d{8}|21[0-3]\d{7}|214[0-6]\d{6}|2147[0-3]\d{5}|21474[0-7]\d{4}|214748[0-2]\d{3}|"
             r"2147483[0-5]\d{2}|21474836[0-3]\d|214748364[0-7]")
SET_OPTIONS = {
    "NOCOUNT": ON_OR_OFF,
    "ARITHABORT": ON_OR_OFF,
    "LOCK_TIMEOUT": SetOption(r"-? *\d+|@@?\w+"),
    "QUOTED_IDENTIFIER": ON_OR_OFF,
    "XACT_ABORT": ON_OR_OFF._replace(refusal_in_write="R09"),
    "TEXTSIZE": SetOption(INT_LIMIT,
                          session_change=lambda value: {"textsize": None if value in ("-1", "2147483647") else value}),
    "ANSI_NULLS": SetOption("ON", (("OFF", "R07", "R07_ANSI_NULLS"), *ON_ONLY.refusals)),
    "CONCAT_NULL_YIELDS_NULL": SetOption("ON", (("OFF", "R07", "R07_CONCAT_NULL_YIELDS_NULL"), *ON_ONLY.refusals)),
    "ANSI_PADDING": ON_ONLY,
    "ANSI_WARNINGS": ON_ONLY._replace(silent_values="OFF"),
    "ANSI_NULL_DFLT_ON": ON_ONLY,
    "ANSI_DEFAULTS": SetOption(refusals=((".*", "R24", "R24_ansi_defaults"),)),
    "NOEXEC": OFF_ONLY,
    "PARSEONLY": OFF_ONLY,
    "FMTONLY": OFF_ONLY,
    "SHOWPLAN_TEXT": OFF_ONLY,
    "SHOWPLAN_ALL": OFF_ONLY,
    "SHOWPLAN_XML": OFF_ONLY,
    "IMPLICIT_TRANSACTIONS": OFF_ONLY,
    "IDENTITY_INSERT": SetOption(refusals=((".*", "R09", None),)),
    "ROWCOUNT": SetOption(r"\d+", refusal_in_write="R09",
                          session_change=lambda value: {"rowcount": int(value) or None}),
    "DATEFORMAT": SetOption("mdy|dmy|ymd|ydm|myd|dym", session_change=lambda value: {"dateformat": value.lower()}),
    "DATEFIRST": SetOption("[1-7]", session_change=lambda value: {"datefirst": int(value)}),
    "LANGUAGE": SetOption(r"['\"\[\]]*(us_english|english|british|british english)['\"\[\]]*",
                          ((".*", "R08", None),), session_change=_language_session),
    "STATISTICS": SetOption(silent_values=r"(IO|TIME|XML|PROFILE)( *, *(IO|TIME|XML|PROFILE))* +(ON|OFF)"),
    "NUMERIC_ROUNDABORT": SetOption(silent_values="OFF"),
    "ARITHIGNORE": SetOption(silent_values="ON|OFF"),
    "DEADLOCK_PRIORITY": SetOption(silent_values=r"LOW|NORMAL|HIGH|-? *\d+|@ *\w+"),
    "CURSOR_CLOSE_ON_COMMIT": SetOption(silent_values="OFF"),
    "FORCEPLAN": SetOption(silent_values="OFF"),
    "QUERY_GOVERNOR_COST_LIMIT": SetOption(silent_values="0+"),
    "CONTEXT_INFO": SetOption(silent_values=r"0[xX][0-9A-Fa-f]*|@ *\w+")}
ISOLATION_WORDS = ("READ", "UNCOMMITTED", "COMMITTED", "REPEATABLE", "SNAPSHOT", "SERIALIZABLE")
CONTROL_COMMANDS = {"WHILE", "IF", "BEGIN", "GOTO", "RETURN", "WAITFOR", "BREAK", "CONTINUE", "TRY", "CATCH",
                    "DECLARE", "OPEN", "FETCH", "CLOSE", "DEALLOCATE", "THROW", "RAISERROR"}
EXEC_COMMANDS = {"EXEC", "EXECUTE", "SP_EXECUTESQL"}
ADMIN_COMMANDS = {"DBCC", "BACKUP", "RESTORE", "KILL", "UPDATE", "CHECKPOINT", "RECONFIGURE", "SHUTDOWN", "GRANT",
                  "REVOKE", "DENY", "PRINT", "BULK", "RECEIVE", "SEND", "USE"}
PARSED_COMMANDS = {"BEGIN", "DECLARE", "FETCH", "IF", "PRINT", "UPDATE", "USE", "WHILE"}
UNRESERVED_COMMANDS = {"RECEIVE", "SEND"}
MODULE_KINDS = {"PROC": "R04", "PROCEDURE": "R04", "FUNCTION": "R24", "TRIGGER": "R24"}
COMPOUND_OPS = {TokenType.PLUS: "+", TokenType.DASH: "-", TokenType.STAR: "*", TokenType.SLASH: "/",
                TokenType.MOD: "%", TokenType.AMP: "&", TokenType.PIPE: "|", TokenType.CARET: "^"}
# B11: the expression of ``col += expr`` ends at depth 0 at one of these tokens (the first word of a next statement
# without a semicolon also ends it)
SET_END_TOKENS = {TokenType.COMMA, TokenType.WHERE, TokenType.FROM, TokenType.RETURNING, TokenType.OPTION,
                  TokenType.SEMICOLON, TokenType.SELECT, TokenType.UPDATE, TokenType.INSERT, TokenType.DELETE,
                  TokenType.MERGE, TokenType.SET, TokenType.WITH, TokenType.DECLARE, TokenType.WHEN,
                  TokenType.GROUP_BY, TokenType.ORDER_BY, TokenType.HAVING}
COMPOUND_PLACE = "SQL Server has the compound operator %s only in SET and after a @variable of a select list"
OUTER_JOIN_OPERATOR = "SQL Server 2022 does not have the old outer join operator %s: write LEFT JOIN .. ON"
INSERT_HINTS = {"HOLDLOCK", "NOWAIT", "PAGLOCK", "READCOMMITTED", "READCOMMITTEDLOCK", "REPEATABLEREAD", "ROWLOCK",
                "SERIALIZABLE", "TABLOCK", "TABLOCKX", "UPDLOCK", "XLOCK"}
FLOAT_CONSTANT = re.compile(r"[0-9]+(?:\.[0-9]*)?[eE][+-]?[0-9]+")
EMPTY_EXPONENT = re.compile(r"[0-9]+(?:\.[0-9]*)?[eE](?P<sign>[+-](?P<end>(?=[\s,;)]|$))?)?")
EXPONENT_DETAIL = "a float constant whose exponent has a sign and no digits before other text: write its digits"
SIGNED_DIGIT = re.compile(r"[+-][0-9]")
LINE_CONTINUATION = re.compile(r"\\\r?\n")
MONEY_DETAIL = "a money constant that is not a currency sign with a number after it ($12 or $12.5): write it so"
NUL_DETAIL = "the NUL character: SQL Server reads the statement only up to it (Msg 105); write CHAR(0) for the value"
SET_LIST_DETAIL = "a SET statement has one value: write SET NOCOUNT, ARITHABORT ON or one SET for each option or variable"
OVERLAP_DETAIL = "two rewrites of the translator overlap at this place: write the statement in another form"


def _detail(exc):
    return " ".join(ANSI.sub("", str(exc)).split())[:300]


def _first_word(text):
    return next(iter(first_words(text or "", 1)), None)


# -- P2 pre-pass (B rules) ------------------------------------------------------------------------------------

class EditOverlap(Exception):
    def __init__(self, at):
        super().__init__("two edits overlap at offset %d" % at)
        self.at = at


class _Edits:
    """Text edits on raw character spans of one text, applied from the end. After ``apply``, ``to_source`` and
    ``to_edited`` map a character offset between the new text and the text (the position map of the edits)."""

    def __init__(self, text):
        self.text = text
        self.items = []
        self.segments = []  # (new start, new end, start, end, pieces) of each applied edit, from the start
        self.new_starts, self.starts = [], []  # the new starts and the starts of the segments (bisect)

    def replace(self, start, end, new, pieces=()):
        """Replace text[start:end] (end exclusive); ``pieces``: (offset in ``new``, offset in the text, length) of
        the parts of ``new`` that are copies of the text (the position map keeps them exact)."""
        self.items.append((start, end, new, tuple(pieces), False))

    def blank(self, start, end):
        """Replace text[start:end] with spaces (newlines kept), so later positions keep their line and column."""
        self.items.append((start, end, re.sub(r"[^\n]", " ", self.text[start:end]), (), True))

    def _applied(self):
        applied = []
        for item in reversed(sorted(self.items, key=lambda i: (i[0], i[1]), reverse=True)):
            start, end = item[:2]
            if applied and end > start and item[:3] == applied[-1][:3]:
                continue
            while applied and start < applied[-1][1]:
                before_start, before_end, _, _, blanked = applied[-1]
                if item[4] and start == before_start:
                    applied.pop()
                elif blanked and end <= before_end:
                    break
                else:
                    raise EditOverlap(start)
            else:
                applied.append(item)
        return applied

    def apply(self):
        text = self.text
        applied = self._applied()
        if not applied:
            return text
        parts, at, shift = [], 0, 0
        for start, end, new, pieces, _ in applied:
            parts += [text[at:start], new]
            at = end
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


LINE_BREAK = re.compile("\r\n|\r|\n")


def _line_starts(text):
    return [0] + [found.end() for found in LINE_BREAK.finditer(text)]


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
        _refuse_open_token(text, exc, rc, line_offset)
        return []


def _refuse_open_token(text, exc, rc, line_offset):
    found = open_token(text)
    if found is None:
        rc.refuse("R49", detail=_detail(exc))
        return
    line, col = _position_of(_line_starts(text), found[1])
    rc.refuse("R49", line=line + line_offset, col=col, detail="the %s that starts here does not end" % found[0])


def _name_end(tokens, at):
    names = (TokenType.VAR, TokenType.IDENTIFIER)
    if at >= len(tokens) or tokens[at].token_type not in names:
        return at
    at += 1
    while at + 1 < len(tokens) and tokens[at].token_type == TokenType.DOT and tokens[at + 1].token_type in names:
        at += 2
    return at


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
        if i and not LINE_BREAK.search(text, tokens[i - 1].end + 1, tok.start):
            continue  # not the first token of its line: the parser reports it
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        if nxt is None or LINE_BREAK.search(text, tok.end + 1, nxt.start):
            cuts.append(tok)
        elif wrong is None:
            wrong = (tok, nxt)
    return cuts, wrong


def _batch_bounds(text, cuts):
    """[(start, end, line offset)] of the batches of ``text`` that the GO lines ``cuts`` end: a batch ends before
    its GO line, the next one starts at the end of that line."""
    bounds, start, line_offset, starts = [], 0, 0, _line_starts(text) if cuts else []
    for tok in cuts:
        found = LINE_BREAK.search(text, tok.end + 1)
        bounds.append((start, tok.start, line_offset))
        start = found.start() if found else len(text)
        line_offset = bisect.bisect_right(starts, start) - 1
    bounds.append((start, len(text), line_offset))
    return bounds


def token_span(text, line, end_column):
    """(column, length) of the token of the user's text that ends at ``line``, ``end_column`` (a parser position),
    or (end_column, None) when no token ends there. Only the batch of the position is read, without the blanks at
    its end, so that a statement that SQLGlot reads as a command (PRINT, ..) holds only the text of its own
    batch. SQLGlot gives a command string the position of the blank after it: a position in the blanks at the end
    of a batch names the last token of the batch."""
    starts = _line_starts(text)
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
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as exc:
        line, col = _position_of(_line_starts(text), exc.start)
        rc.refuse("R49", line=line, col=col, detail="half of a surrogate pair is no character")
    tokens = _tokens(text, rc)
    cuts, wrong = _go_lines(text, tokens, rc)  # B01 GO lines
    if wrong is not None:
        go, nxt = wrong
        if nxt.token_type == TokenType.NUMBER:
            rc.refuse("R02", line=go.line, col=go.col)
        else:
            rc.refuse("R49", line=go.line, col=go.col, detail=GO_LINE_DETAIL)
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
            rc.refuse("R25", message=REFUSAL_VARIANTS["R25_split"].format(line=tok.line + offset),
                      line=tok.line + offset, col=tok.col)
        out.append(i)
        head, state = _head(tokens, i), set()
    return out


def _option_list(tokens, i):
    names, at = [], i + 1
    while at + 1 < len(tokens) and tokens[at + 1].token_type == TokenType.COMMA:
        names.append(tokens[at])
        at += 2
    if not names or at + 1 >= len(tokens) or _word(tokens[at + 1]) not in ("ON", "OFF"):
        return None
    return [*names, tokens[at]], tokens[at + 1]


def _unsupported_statement(tokens, i, offset, rc):
    word = _keyword(tokens[i])
    if tokens[i].token_type == TokenType.FROM:
        rc.refuse("R49", line=tokens[i].line + offset, col=tokens[i].col, detail="a query starts with SELECT")
    if word in CONTROL_COMMANDS - PARSED_COMMANDS:
        rc.refuse("R03", line=tokens[i].line + offset, col=tokens[i].col)
    if word in ADMIN_COMMANDS - PARSED_COMMANDS - UNRESERVED_COMMANDS:
        rc.refuse("R24", message=REFUSAL_VARIANTS["R24_statement"].format(statement=word),
                  line=tokens[i].line + offset, col=tokens[i].col)
    if word in ("CREATE", "ALTER", "DROP"):
        words = [_keyword(tok) for tok in tokens[i + 1:i + 4]]
        kind = (words[2:] if words[:1] == ["OR"] else words)[:1]
        if kind and kind[0] in MODULE_KINDS:
            code = MODULE_KINDS[kind[0]]
            rc.refuse(code, line=tokens[i].line + offset, col=tokens[i].col,
                      message=REFUSAL_VARIANTS[code + "_module"].format(verb=word, kind=kind[0]))


class _Depth:
    def __init__(self, opener=None):
        self.opener = opener
        self.clause = None
        self.operator = None


def _compound_assignments(tokens, splits):
    found = {}
    depths = [_Depth()]

    def close(depth, end):
        if depth.operator is not None:
            found[depth.operator] = (found[depth.operator][0], end)
            depth.operator = None

    for i, tok in enumerate(tokens):
        tt = tok.token_type
        depth = depths[-1]
        if tt in (TokenType.L_PAREN, TokenType.CASE):
            depths.append(_Depth(tt))
        elif tt == TokenType.R_PAREN:
            while depth.opener == TokenType.CASE:
                close(depths.pop(), i)
                depth = depths[-1]
            close(depth, i)
            if len(depths) > 1:
                depths.pop()
        elif tt == TokenType.END and depth.opener == TokenType.CASE:
            close(depths.pop(), i)
        elif tt in SET_END_TOKENS or i in splits:
            close(depth, i)
            if tt != TokenType.COMMA:
                depth.clause = {TokenType.SET: "set", TokenType.SELECT: "select"}.get(tt)
        elif tt in COMPOUND_OPS and i and i + 1 < len(tokens) and tokens[i + 1].token_type == TokenType.EQ \
                and tokens[i + 1].start == tok.end + 1:
            close(depth, i)
            found[i] = (depth.clause, None)
            depth.operator = i
    for depth in depths:
        close(depth, len(tokens))
    return found


class _Scan:
    def __init__(self, text, offset, tokens, splits, quoted_off, rc):
        self.text, self.offset, self.tokens, self.splits, self.rc = text, offset, tokens, splits, rc
        self.quoted_off = quoted_off
        self.edits = _Edits(text)
        self.compounds = _compound_assignments(tokens, splits)
        self.money_ends = []
        self.copied_reads = []
        self.float_end = 0

    def raw(self, i):
        return self.text[self.tokens[i].start:self.tokens[i].end + 1]

    def kind(self, i):
        return self.tokens[i].token_type if i < len(self.tokens) else None

    def word(self, i):
        return _word(self.tokens[i]) if i < len(self.tokens) else ""

    def starts(self, i):
        return i == 0 or self.tokens[i - 1].token_type == TokenType.SEMICOLON or i in self.splits

    def refuse(self, i, rid, message=None, **fmt):
        tok = self.tokens[i]
        self.rc.refuse(rid, message=message, line=tok.line + self.offset, col=tok.col, **fmt)

    def blank_statement(self, i, after):
        last = self.tokens[after if self.kind(after) == TokenType.SEMICOLON else after - 1]
        self.edits.blank(self.tokens[i].start, last.end + 1)

    def drop_hint(self, i, close, rid):
        start, end = self.tokens[i].start, self.tokens[close].end + 1
        self.rc.data.setdefault("hints", []).append(" ".join(self.text[start:end].split()))
        self.edits.blank(start, end)
        self.rc.applied(rid)

    def holds(self, i, close, first, second):
        return any(self.kind(k) == first and self.word(k + 1) == second for k in range(i + 1, close - 1))


# R16: TOP directly after UPDATE / DELETE / INSERT / MERGE
def _top_of_write(scan, i):
    if scan.kind(i + 1) == TokenType.TOP:
        scan.refuse(i, "R16")


# R10: SAVE TRAN[SACTION]
def _save_tran(scan, i):
    if scan.starts(i) and scan.word(i) == "SAVE" and scan.word(i + 1) in ("TRAN", "TRANSACTION"):
        scan.refuse(i, "R10")


# R04: a bare procedure call (sp_help 'x')
def _bare_call(scan, i):
    if scan.starts(i) and re.match(r"(?i)(sp|xp)_", scan.raw(i)):
        scan.refuse(i, "R04")


# R04: INSERT .. EXEC (SQLGlot cannot parse it)
def _insert_exec(scan, i):
    end = clause_end(scan.tokens, i + 1, (TokenType.SEMICOLON, TokenType.EXECUTE))
    if scan.kind(end) == TokenType.EXECUTE:
        scan.refuse(end, "R04")


# B07: !< and !> (the TsqlX tokenizer reads them)
def _not_less(scan, i):
    if scan.raw(i) in ("!<", "!>"):
        scan.rc.applied("B07")


def _float_sign(scan, i):
    text, tok = scan.text, scan.tokens[i]
    if tok.start < scan.float_end:
        return
    found, at = FLOAT_CONSTANT.match(text, tok.start), tok.start
    while found and found.end() <= max(tok.end, scan.float_end) and SIGNED_DIGIT.match(text, found.end()):
        scan.edits.replace(found.end(), found.end(), " ")
        at = found.end() + 1
        found = FLOAT_CONSTANT.match(text, at)
        scan.float_end = found.end() if found else tok.end + 1
    empty = EMPTY_EXPONENT.match(text, at) if not found else None
    if empty:
        if empty["sign"] and empty["end"] is None:
            scan.refuse(i, "R25", detail=EXPONENT_DETAIL)
        scan.edits.replace(at, empty.end(), empty.group() + "0", pieces=[(0, at, empty.end() - at)])


FACTOR_SIGNS = (TokenType.STAR, TokenType.SLASH, TokenType.MOD)


# B08: money literal $1.50 / -$2
def _money_literal(scan, i):
    if not tsql_dialects.money_start(scan.tokens, i):
        return
    end = tsql_dialects.money_end(scan.tokens, i, scan.text)
    if end is None:
        scan.refuse(i, "R25", detail=MONEY_DETAIL)
        return
    start = scan.tokens[i].start
    signed = scan.kind(i + 1) in (TokenType.DASH, TokenType.PLUS) and end > i
    between = signed and i > 0 and scan.kind(i - 1) in FACTOR_SIGNS and scan.kind(end + 1) in FACTOR_SIGNS
    scan.edits.replace(start, start + 1, "(" if between else "0" if len(scan.tokens[i].text) == 1 and not signed
                       else " ")
    if signed and scan.kind(i + 2) == TokenType.DOT:
        scan.edits.replace(scan.tokens[i + 2].start, scan.tokens[i + 2].start, "0")
    if between:
        scan.edits.replace(scan.tokens[end].end + 1, scan.tokens[end].end + 1, ")")
    # V01 reads a money literal as money (money -> integer rounds): the line and the end column of the
    # number that the parser makes ($2.5 is the tokens $2 . 5)
    scan.money_ends.append(scan.tokens[end].end)  # its line and end column in the edited text: after the edits
    scan.rc.applied("B08")


# B09: backslash + newline inside a string literal
def _line_continuation(scan, i):
    raw, start = scan.raw(i), scan.tokens[i].start
    if not LINE_CONTINUATION.search(raw):
        return
    kept, pieces, at, size = [], [], 0, 0
    for found in LINE_CONTINUATION.finditer(raw):
        pieces.append((size, start + at, found.start() - at))
        kept.append(raw[at:found.start()])
        size += found.start() - at
        at = found.end()
    pieces.append((size, start + at, len(raw) - at))
    kept.append(raw[at:])
    scan.edits.replace(start, start + len(raw), "".join(kept), pieces=pieces)
    scan.rc.applied("B09")


# B02: QUOTED_IDENTIFIER OFF: "x" is a string from here on
def _quoted_identifier(scan, i):
    if scan.word(i + 1) == "QUOTED_IDENTIFIER" and i + 2 < len(scan.tokens):
        scan.quoted_off[0] = scan.word(i + 2) == "OFF"


def _quoted_text(scan, i):
    tok, raw = scan.tokens[i], scan.raw(i)
    if scan.quoted_off[0] and raw.startswith('"') and scan.rc.enabled("B02"):
        joined = LINE_CONTINUATION.sub("", raw)
        if joined != raw:
            scan.rc.applied("B09")
        body = joined[1:-1].replace('""', '"').replace("'", "''")
        scan.edits.replace(tok.start, tok.end + 1, "'%s'" % body)
        scan.rc.applied("B02")
    elif not tok.text:
        scan.refuse(i, "R49", detail="the delimited name is empty")


def _dropped_set(scan, i, option, value):
    entry = SET_OPTIONS.get(option)
    if entry is None or entry.silent_values is None or scan.rc.write and entry.removed_values is not None \
            or not re.fullmatch(entry.silent_values, value, re.I):
        return False
    shown = "%s %s" % (option, value.upper())
    if scan.rc.write:
        scan.refuse(i, "R24", message=REFUSAL_VARIANTS["R24_set_in_write"].format(setting=shown))
    scan.rc.data.setdefault("dropped_sets", []).append("SET " + shown)
    scan.rc.applied("B02")
    return True


# B02: SET options that change no result (silent_values): removed in Read with W29, R24 in Write
def _set_without_result(scan, i):
    option, n = scan.word(i + 1), len(scan.tokens)
    if not scan.starts(i) or option not in SET_OPTIONS or SET_OPTIONS[option].silent_values is None:
        return None
    j = i + 2
    while j < n and scan.kind(j) != TokenType.SEMICOLON and j not in scan.splits:
        j += 1
    value = " ".join(scan.text[scan.tokens[i + 2].start:scan.tokens[j - 1].end + 1].split()) if j > i + 2 else ""
    if not _dropped_set(scan, i, option, value):
        return None
    scan.blank_statement(i, j)
    return j


def _set_of_options(scan, i):
    listed = _option_list(scan.tokens, i) if scan.starts(i) else None
    if listed is None:
        return None
    names, value = listed
    new, pieces = "", []
    for name in names:
        if _word(name) == "QUOTED_IDENTIFIER":
            scan.quoted_off[0] = _word(value) == "OFF"
        if _dropped_set(scan, i, _word(name), _word(value)):
            continue
        new += "; SET " if new else "SET "
        pieces.append((len(new), name.start, name.end + 1 - name.start))
        new += "%s %s" % (scan.text[name.start:name.end + 1], _word(value))
    after = i + 2 * len(names) + 1
    if scan.kind(after) == TokenType.COMMA:
        scan.refuse(after, "R49", detail=SET_LIST_DETAIL)
    scan.edits.replace(scan.tokens[i].start, value.end + 1, new, pieces=pieces)
    return after


def _set_of_values(scan, i):
    option = scan.word(i + 1)
    if not scan.starts(i) or option == "STATISTICS" or option not in SET_OPTIONS \
            and scan.kind(i + 1) != TokenType.PARAMETER:
        return
    depth, j = 0, i + 2
    while j < len(scan.tokens) and scan.kind(j) != TokenType.SEMICOLON and j not in scan.splits:
        depth += (scan.kind(j) == TokenType.L_PAREN) - (scan.kind(j) == TokenType.R_PAREN)
        if scan.kind(j) == TokenType.COMMA and depth == 0 and (option in SET_OPTIONS or (
                scan.kind(j + 1), scan.kind(j + 3)) == (TokenType.PARAMETER, TokenType.EQ)):
            scan.refuse(j, "R49", detail=SET_LIST_DETAIL)
        j += 1


# B02: SET TRANSACTION ISOLATION LEVEL ...
def _isolation_level(scan, i):
    if scan.word(i + 1) != "TRANSACTION" or scan.word(i + 2) != "ISOLATION":
        return None
    j = i + 4 if scan.word(i + 3) == "LEVEL" else i + 3
    while scan.word(j) in ISOLATION_WORDS:
        j += 1
    scan.blank_statement(i, j)
    scan.rc.applied("B02")
    return j


# B05: WITH (INDEX = n, ...) table hint (SQLGlot cannot parse INDEX =)
def _index_hint(scan, i):
    close = matching_paren(scan.tokens, i + 1) if scan.kind(i + 1) == TokenType.L_PAREN else -1
    if not scan.holds(i + 1, close, TokenType.INDEX, "="):
        return None
    scan.drop_hint(i, close, "B05")
    return close + 1


# B06: OPTION (... USE HINT (...) ...)
def _query_hint(scan, i):
    close = matching_paren(scan.tokens, i + 1) if scan.kind(i + 1) == TokenType.L_PAREN else -1
    if not scan.holds(i + 1, close, TokenType.USE, "HINT"):
        return None
    for k in range(i + 2, close):
        if scan.word(k) == "MAXRECURSION" and scan.word(k + 1).isdigit():
            scan.rc.data["max_recursion"] = int(scan.word(k + 1))
    scan.drop_hint(i, close, "B06")
    return close + 1


# B11: compound assignment col += expr
def _compound_assignment(scan, i):
    if i not in scan.compounds:
        return None
    tokens, (place, end) = scan.tokens, scan.compounds[i]
    target = i - 1
    while target - 2 >= 0 and tokens[target - 1].token_type == TokenType.DOT:
        target -= 2
    # a variable target: @ is its own token (SET @qty += 5 -> SET @qty = @qty + (5))
    variable = target > 0 and tokens[target - 1].token_type == TokenType.PARAMETER \
        and tokens[target - 1].end + 1 == tokens[target].start
    if variable:
        target -= 1
    operator = COMPOUND_OPS[scan.kind(i)]
    if place is None or place == "select" and not variable:
        joined = operator == "*" and place is None
        scan.refuse(i, "R25", detail=(OUTER_JOIN_OPERATOR if joined else COMPOUND_PLACE) % (operator + "="))
        return None
    if end <= i + 2 or scan.kind(i - 1) not in (TokenType.VAR, TokenType.IDENTIFIER, TokenType.PARAMETER):
        return None
    target_raw = scan.text[tokens[target].start:tokens[i - 1].end + 1]
    scan.edits.replace(tokens[i].start, tokens[i + 2].start, "= %s %s (" % (target_raw, operator))
    if target == i - 1:
        scan.copied_reads.append(tokens[i].start)
    scan.edits.replace(tokens[end - 1].end + 1, tokens[end - 1].end + 1, ")")
    scan.rc.applied("B11")
    return i + 2


def _insert_hint(scan, i):
    j = _name_end(scan.tokens, i + 2 if scan.kind(i + 1) == TokenType.INTO else i + 1)
    if scan.kind(j) != TokenType.WITH or scan.kind(j + 1) != TokenType.L_PAREN:
        return
    close = matching_paren(scan.tokens, j + 1)
    if close <= j + 2:
        return
    for k in range(j + 2, close):
        if scan.kind(k) != TokenType.COMMA and scan.word(k) not in INSERT_HINTS:
            scan.refuse(k, "R25", detail="the table hint %s of an INSERT" % scan.word(k))
    scan.drop_hint(j, close, "B05")


# M10: DELETE FROM <name> FROM ... -> DELETE <name> FROM ...
def _delete_from_from(scan, i):
    if scan.kind(i + 1) != TokenType.FROM:
        return
    j = _name_end(scan.tokens, i + 2)
    if j > i + 2 and scan.kind(j) == TokenType.FROM:
        scan.edits.blank(scan.tokens[i + 1].start, scan.tokens[i + 1].end + 1)
        scan.rc.applied("M10")


# K06: ALTER TABLE t ADD CONSTRAINT df DEFAULT v FOR c
def _default_constraint(scan, i):
    tokens = scan.tokens
    if not i or scan.word(i - 1) != "ADD" or scan.kind(i + 2) != TokenType.DEFAULT:
        return None
    j = clause_end(tokens, i + 3, (TokenType.FOR,))
    if j == i + 3 or scan.kind(j + 1) not in (TokenType.VAR, TokenType.IDENTIFIER):
        return None
    column = scan.raw(j + 1)
    scan.edits.replace(tokens[i - 1].start, tokens[i + 3].start, "ALTER COLUMN %s SET DEFAULT " % column,
                       pieces=[(len("ALTER COLUMN "), tokens[j + 1].start, len(column))])
    scan.edits.replace(tokens[j - 1].end + 1, tokens[j + 1].end + 1, "")
    scan.rc.applied("K06")
    return i + 3


CORE_PREPASS = {
    TokenType.INSERT: ((None, _top_of_write), (None, _insert_exec), ("B05", _insert_hint)),
    TokenType.UPDATE: ((None, _top_of_write),),
    TokenType.DELETE: ((None, _top_of_write), ("M10", _delete_from_from)),
    TokenType.MERGE: ((None, _top_of_write),),
    TokenType.VAR: ((None, _save_tran), (None, _bare_call), ("B08", _money_literal)),
    TokenType.GTE: ((None, _not_less),),
    TokenType.LTE: ((None, _not_less),),
    TokenType.NUMBER: ((None, _float_sign),),
    TokenType.STRING: (("B09", _line_continuation),),
    TokenType.NATIONAL_STRING: (("B09", _line_continuation),),
    TokenType.IDENTIFIER: ((None, _quoted_text),),
    TokenType.SET: ((None, _quoted_identifier), ("B02", _set_without_result), ("B02", _set_of_options),
                    ("B02", _isolation_level), (None, _set_of_values)),
    TokenType.WITH: (("B05", _index_hint),),
    TokenType.OPTION: (("B06", _query_hint),),
    TokenType.CONSTRAINT: (("K06", _default_constraint),),
    **dict.fromkeys(COMPOUND_OPS, (("B11", _compound_assignment),))}


def _refused_tokens(tokens, offset, rc):
    for i, tok in enumerate(tokens):
        if i == 0 or tokens[i - 1].token_type == TokenType.SEMICOLON:
            _unsupported_statement(tokens, i, offset, rc)
    definitions = any(tok.token_type == TokenType.TABLE for tok in tokens)
    for tok, nxt in zip(tokens, itertools.chain(tokens[1:], (None,))):
        name = _word(tok)
        if name in tsql_dialects.FOREIGN_OPERATORS and _keyword(tok):
            rc.refuse("R49", line=tok.line + offset, col=tok.col, detail="SQL Server has no operator %s: %s" % (
                name, tsql_dialects.FOREIGN_OPERATORS[name]))
        pair = tsql_dialects.REFUSED_PAIRS.get((tok.token_type, nxt.token_type if nxt is not None else None))
        if pair is not None and not (definitions and nxt is not None and nxt.token_type == TokenType.R_PAREN):
            rc.refuse(pair[0], line=tok.line + offset, col=tok.col, detail=pair[1])
        if name in tsql_dialects.PREPASS_FUNCTIONS and nxt is not None and nxt.token_type == TokenType.L_PAREN:
            rc.refuse("R25", line=tok.line + offset, col=tok.col,
                      detail=tsql_dialects.sqlserver_refusal("call", name))


def _refuse_nul(scan):
    for i, tok in enumerate(scan.tokens):
        if "\0" in scan.raw(i) or any("\0" in comment for comment in tok.comments):
            scan.refuse(i, "R25", detail=NUL_DETAIL)


def _prepass_batch(text, offset, rc, quoted_off, given=None):
    """The text of one batch after the B rules. ``given``: the tokens of this text (the batch is the whole text);
    a batch without an edit keeps its tokens for the parse."""
    tokens = given if given is not None else _tokens(text, rc, offset)
    _refused_tokens(tokens, offset, rc)
    splits = set(statement_splits(tokens, rc, offset)) if rc.enabled("B12") else set()
    scan = _Scan(text, offset, tokens, splits, quoted_off, rc)
    edits = scan.edits
    for i in sorted(splits):
        _unsupported_statement(tokens, i, offset, rc)
        edits.replace(tokens[i - 1].end + 1, tokens[i - 1].end + 1, ";")
    if splits:
        rc.applied("B12")
    if "\0" in text:
        _refuse_nul(scan)
    i, n = 0, len(tokens)
    while i < n:
        after = None
        for rid, rule in CORE_PREPASS.get(tokens[i].token_type, ()):
            after = rule(scan, i) if rid is None or rc.enabled(rid) else None
            if after is not None:
                break
        i = i + 1 if after is None else after
    for rule in PREPASS_RULES:
        if rule.id in rc.disabled:
            continue
        for start, end, new, *pieces in rule.fn(text, tokens, rc) or ():
            edits.replace(start, end, new, pieces=pieces[0] if pieces else ())
            rc.applied(rule.id)
    try:
        new_text = edits.apply()
    except EditOverlap as exc:
        tok = next(tok for tok in tokens if exc.at <= tok.end)
        rc.refuse("R25", line=tok.line + offset, col=tok.col, detail=OVERLAP_DETAIL)
        raise
    for start, _, written, end, _ in edits.segments:
        if new_text.startswith(FORMAT_NAME, start):
            rc.data.setdefault("renamed_formats", {})[offset, start] = text[written:end]
    if scan.money_ends:
        starts = _line_starts(new_text)
        for end in scan.money_ends:
            rc.data.setdefault("money_ends", set()).add((offset,) + _position_of(starts, edits.to_edited(end)))
    for at in scan.copied_reads:
        rc.data.setdefault("copied_reads", set()).add((offset, edits.to_edited(at) + len("= ")))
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
            _unread_form(text, first, rc, offset)
            _foreign_word(text, first, rc, offset)
            detail = " ".join(ANSI.sub("", str(description)).split())[:300]
            rc.refuse("R49", message=REFUSAL_VARIANTS["R49_parser"].format(detail=detail),
                      line=(line + offset) if line else None, col=first.get("col"))
            continue
        except TokenError as exc:
            _refuse_open_token(text, exc, rc, offset)
            continue
        for statement in statements:
            if statement is None:
                continue
            if "{" in text and rc.enabled("L03"):
                _odbc_dates(statement, rc)
            _balance_conditions(statement)
            _minus_after_factors(statement)
            _sign_between_factors(statement)
            _format_names(statement, rc, offset)
            _target_reads(statement, rc, offset)
            written_form_check(mark_user(statement), rc, text)
            out.append((index, statement))
    return out


LONG_CONDITION = 64


def _balance_conditions(statement):
    """An AND or OR chain of ``LONG_CONDITION`` or more operands becomes a balanced tree of its operands in their
    order: the parser nests each operand one level deeper, and a walk from each column to its query then takes n * n
    steps. The generated text is the same."""
    for top in list(statement.find_all(exp.And, exp.Or)):
        kind = type(top)
        if top.parent is None or type(top.parent) is kind and top.arg_key == "this":
            continue
        links, operands, node = [], [], top
        while type(node) is kind:
            links.append(node)
            operands.append(node.expression)
            node = node.this
        if len(links) < LONG_CONDITION:
            continue
        operands.append(node)
        operands.reverse()
        place = exp.Placeholder()
        top.replace(place)
        place.replace(balanced(operands, links))


FACTORS = (exp.Mul, exp.Div, exp.Mod)


def _minus_after_factors(statement):
    for minus in list(statement.find_all(exp.Neg)):
        literal, signs = minus.this, 1
        if not isinstance(literal, exp.Literal) or literal.is_string or literal.name != INT_MIN_DIGITS:
            continue
        while isinstance(minus.parent, exp.Neg):
            minus, signs = minus.parent, signs + 1
        top = minus
        while isinstance(top.parent, FACTORS) and top.arg_key == "this":
            top = top.parent
        if top is not minus:
            minus.replace(literal)
            place = exp.Placeholder()
            top.replace(place)
            for _ in range(signs):
                top = exp.Neg(this=exp.Paren(this=top))
            place.replace(top)


def _sign_between_factors(statement):
    for factor in list(statement.find_all(*FACTORS)):
        operand = factor.expression
        if not isinstance(operand, exp.Neg) and not operand.meta_get(tsql_dialects.PLUS_SIGN):
            continue
        top = factor
        while isinstance(top.parent, FACTORS) and top.arg_key == "this":
            top = top.parent
        if top is factor:
            continue
        while isinstance(operand, exp.Neg):
            operand = operand.this
        sign, place = operand.parent, exp.Placeholder()
        top.replace(place)
        factor.replace(operand)
        sign.set("expression" if sign is factor else "this", exp.Paren(this=top))
        place.replace(factor)


def _format_names(statement, rc, offset):
    renamed = rc.data.get("renamed_formats")
    for name in statement.find_all(exp.Identifier) if renamed else ():
        name.set("this", renamed.get((offset, name.meta.get("start")), name.this))


def _target_reads(statement, rc, offset):
    copied = rc.data.get("copied_reads")
    for update in statement.find_all(exp.Update) if copied else ():
        merge = update.find_ancestor(exp.Merge)
        target = merge.this if merge is not None else _changed_source(update)
        if not isinstance(target, exp.Table):
            continue
        alias = target.args.get("alias")
        name = alias.this if alias is not None else target.this
        for item in update.expressions:
            for column in item.find_all(exp.Column):
                if not column.table and (offset, column.this.meta.get("start")) in copied:
                    column.set("table", name.copy())


def _changed_source(update):
    target, source = update.this, update.args.get("from_")
    if source is None or not isinstance(target, exp.Table):
        return None
    sources = [source.this, *(join.this for join in source.this.args.get("joins") or ())]
    aliased = [item for item in sources if item.alias and item.alias.lower() == target.name.lower() and not target.db]
    same = [item for item in sources if isinstance(item, exp.Table) and item.name.lower() == target.name.lower()]
    found = aliased or [item for item in same if not item.alias] or same or [target]
    return found[0] if len(found) == 1 else None


ODBC_DATES = {
    exp.Date: (re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})"), r"\1\2\3", "{d 'yyyy-mm-dd'}"),
    exp.Timestamp: (re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2}) ([0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,3})?)"), r"\1T\2",
                    "{ts 'yyyy-mm-dd hh:mi:ss[.fff]'}")}


def _odbc_dates(statement, rc):
    for node in list(statement.find_all(*ODBC_DATES)):
        if not node.meta.get(tsql_dialects.ODBC_LITERAL):
            continue
        pattern, form, escape = ODBC_DATES[type(node)]
        text = node.this
        if not isinstance(text, exp.Literal) or not pattern.fullmatch(text.name):
            rc.refuse("R25", node=mark_user(node), detail="an ODBC escape that is not " + escape)
            continue
        value = exp.Literal.string(pattern.sub(form, text.name))
        value.meta.update(text.meta)
        node.replace(exp.Cast(this=value, to=exp.DataType(this=exp.DType.DATETIME, nested=False)))
        rc.applied("L03")


UNREAD_FORMS = {
    ("WITH", "XMLNAMESPACES", "("): "WITH XMLNAMESPACES has no translation; read the xml in the program",
    ("OPENROWSET", "(", "BULK"): "OPENROWSET(BULK ..) has no translation; load the file into a table and read the table",
    ("CURRENT", "OF"): "WHERE CURRENT OF needs a cursor, and a cursor has no translation; write a WHERE on the key"}
COLUMN_PROPERTIES = frozenset({"SPARSE", "ROWGUIDCOL", "FILESTREAM", "MASKED", "ENCRYPTED", "COLUMN_SET"})
COLUMN_PROPERTY_DETAIL = "the column property %s has no translation; write the table in the target SQL"
VARIABLE_METHOD = (TokenType.SET, TokenType.PARAMETER, TokenType.VAR, TokenType.DOT, TokenType.VAR, TokenType.L_PAREN)
VARIABLE_METHOD_DETAIL = "SET @variable.%s(..) has no translation; change the value in the program"


def _error_token(tokens, error):
    return next((i for i, tok in enumerate(tokens) if (tok.line, tok.col) == (error.get("line"), error.get("col"))),
                None)


def _unread_form(text, error, rc, offset):
    tokens = _tokens(text, rc, offset)
    at = _error_token(tokens, error)
    for i in range(at + 1) if at is not None else ():
        detail = next((detail for words, detail in UNREAD_FORMS.items()
                       if tuple(map(_keyword, tokens[i:i + len(words)])) == words), None)
        if tuple(tok.token_type for tok in tokens[i:i + len(VARIABLE_METHOD)]) == VARIABLE_METHOD:
            detail = VARIABLE_METHOD_DETAIL % tokens[i + 4].text
        if i == at and _keyword(tokens[i]) in COLUMN_PROPERTIES:
            detail = COLUMN_PROPERTY_DETAIL % _keyword(tokens[i])
        if detail is not None:
            rc.refuse("R25", line=tokens[i].line + offset, col=tokens[i].col, detail=detail)


def _foreign_word(text, error, rc, offset):
    tokens = _tokens(text, rc, offset)
    at = _error_token(tokens, error)
    if at is not None and tokens[at].token_type == TokenType.ON:
        rc.refuse("R49", line=tokens[at].line + offset, col=tokens[at].col, detail=tsql_dialects.UNEXPECTED_ON)
    for i in range(at + 1, at - 2, -1) if at is not None else ():
        word = _keyword(tokens[i]) if 0 <= i < len(tokens) else ""
        after = tokens[i + 1] if i + 1 < len(tokens) else None
        pair = "%s %s" % (word, _word(after))
        word = pair if pair in tsql_dialects.FOREIGN_WORDS else word
        call = after is not None and after.token_type == TokenType.L_PAREN
        if word in tsql_dialects.FOREIGN_WORDS and not (word == "ISNULL" and call):
            rc.refuse("R49", line=tokens[i].line + offset, col=tokens[i].col,
                      detail="SQL Server has no %s here: %s" % (word, tsql_dialects.FOREIGN_WORDS[word]))


OWN_ROWS = {(exp.Union, "this"), (exp.Union, "expression"), (exp.Except, "this"), (exp.Except, "expression"),
            (exp.Intersect, "this"), (exp.Intersect, "expression"), (exp.CTE, "this"), (exp.With, "expressions"),
            (exp.Select, "with_"), (exp.Select, "from_"), (exp.Select, "joins"), (exp.From, "this"), (exp.Join, "this"),
            (exp.Subquery, "this"), (exp.Insert, "expression"), (exp.Insert, "with_"), (exp.Create, "expression")}
ASSIGNMENT_DETAIL = ("a SELECT statement that assigns a value to a variable must not be combined with data-retrieval "
                     "operations")
ORDERED_WINDOWS = (exp.RowNumber, exp.Rank, exp.DenseRank, exp.Ntile, exp.PercentRank, exp.CumeDist, exp.Lag, exp.Lead,
                   exp.FirstValue, exp.LastValue)
ROW_LISTS = (exp.Values, exp.Insert, exp.Group, exp.GroupingSets, exp.Rollup, exp.Cube)
QUERIES = (exp.Union, exp.Except, exp.Intersect, exp.Subquery)


EMPTY_ALIAS = "the column alias is empty"


def _alias_form(node, rc):
    if node.parent is not None and not (isinstance(node.parent, (exp.Select, exp.Returning))
                                        and node.arg_key == "expressions"):
        rc.refuse("R49", node=node.args["alias"], detail="an alias stands only in a select list")
    if not isinstance(node.args["alias"], exp.Identifier):
        rc.refuse("R49", node=node, detail="an alias is a name or a string")
    if not node.alias:
        rc.refuse("R49", node=node.args["alias"], detail=EMPTY_ALIAS)


def _is_form(node, rc):
    if not isinstance(node.expression, (exp.Null, exp.Boolean)):
        rc.refuse("R49", node=node, detail="IS needs NULL, NOT NULL or [NOT] DISTINCT FROM")


def _page_form(node, rc):
    limit, offset = node.args.get("limit"), node.args.get("offset")
    if offset is not None and node.args.get("order") is None:
        rc.refuse("R49", node=offset, detail="OFFSET needs ORDER BY")
    if offset is not None and isinstance(limit, exp.Limit):
        rc.refuse("R49", node=limit, detail="TOP and OFFSET cannot stand in one query: write OFFSET .. ROWS FETCH "
                                            "NEXT .. ROWS ONLY")
    if isinstance(limit, exp.Fetch):
        options = limit.args.get("limit_options")
        if offset is None:
            rc.refuse("R49", node=limit, detail="FETCH needs OFFSET .. ROWS before it")
        if options is not None and (options.args.get("with_ties") or options.args.get("percent")):
            rc.refuse("R49", node=limit, detail="FETCH takes a number of rows and ONLY: write SELECT TOP (n) PERCENT "
                                                "or WITH TIES")


def _select_form(node, rc):
    if not node.expressions:
        rc.refuse("R49", node=node, detail="a SELECT needs a select list")
    for item in node.expressions:
        if isinstance(item, exp.EQ) and str_literal(item.this) and not item.this.name:
            rc.refuse("R49", node=item.this, detail=EMPTY_ALIAS)
        if isinstance(item, exp.EQ) and isinstance(item.this, exp.National):
            name = exp.Literal.string(item.this.name)
            name.meta.update(item.this.meta)
            item.set("this", name)
        if isinstance(item, exp.EQ) and _variable_name(item.this) is None \
                and not (isinstance(item.this, exp.Literal) and item.this.is_string):
            rc.refuse("R49", node=item, detail="a select list has no condition: write CASE WHEN .. THEN 1 ELSE 0 END")
    assigned = [item for item in node.expressions if isinstance(item, exp.EQ) and _variable_name(item.this)]
    if assigned and (node.parent is not None or len(assigned) < len(node.expressions)):
        rc.refuse("R25", node=assigned[0], detail=ASSIGNMENT_DETAIL)
    _page_form(node, rc)
    _group_form(node, rc)


def _column_scope(node):
    while node.parent is not None:
        if (type(node.parent), node.arg_key) not in OWN_ROWS:
            return False
        node = node.parent
    return True


def _named_item(item):
    named = tsql_names.string_alias(item)
    if named is not None:
        return named[0].lower(), named[1]
    return item.alias.lower() if isinstance(item, exp.Alias) else None, item.unalias()


def _group_form(node, rc):
    group, order = node.args.get("group"), node.args.get("order")
    grouped = [item for item, _ in tsql_binding.group_items(group)] if group is not None else []
    if not grouped or not all(isinstance(key, exp.Column) for key in grouped) or not _column_scope(node):
        return
    keys = {key.name.lower() for key in grouped}
    items = [_named_item(item) for item in node.expressions]
    names = keys | {name for name, _ in items if name is not None}
    selected = [(value, keys) for _, value in items]
    ordered = [(item.this, names) for item in order.expressions] if order is not None else []
    for item, known in selected + ordered:
        if isinstance(item, exp.Column) and not isinstance(item.this, exp.Star) and item.name.lower() not in known:
            rc.refuse("R25", node=item, detail="the column %s is neither in the GROUP BY nor in an aggregate function"
                                               % item.name)


def group_alias_check(statement, rc):
    if rc.schema is None or rc.schema.failed or rc.data.get("use_link"):
        return
    shadowed = {cte.alias.lower() for cte in statement.find_all(exp.CTE)}
    for select in statement.find_all(exp.Select):
        group, source = select.args.get("group"), select.args.get("from_")
        if group is None or source is None or not _column_scope(select):
            continue
        aliases = {_named_item(item)[0] for item in select.expressions}
        named = [key for key in group.expressions
                 if isinstance(key, exp.Column) and not key.table and key.name.lower() in aliases]
        tables = [source.this, *(join.this for join in select.args.get("joins") or ())] if named else []
        found = [rc.schema.table(table.catalog or None, table.db or None, table.name)
                 if isinstance(table, exp.Table) and (table.db or table.name.lower() not in shadowed) else None
                 for table in tables]
        for key in named if None not in found else ():
            if not any(key.name.lower() in info.columns for info in found):
                rc.refuse("R25", node=key, detail="GROUP BY %s names an alias of the select list, and SQL Server "
                                                  "groups by the columns of FROM: write the expression" % key.name)


def _window_ordered(window):
    select, seen = window.find_ancestor(exp.Select), set()
    while window.args.get("order") is None:
        name = window.alias.lower()
        if not name:
            return False
        named = [w for w in (select.args.get("windows") or () if select is not None else ()) if w.name.lower() == name]
        if not named or name in seen:
            return True
        seen.add(name)
        window = named[0]
    return True


def _window_form(node, rc):
    function = node.this
    while isinstance(function, (exp.IgnoreNulls, exp.RespectNulls)):
        function = function.this
    spec = node.args.get("spec")
    if isinstance(function, ORDERED_WINDOWS) and not _window_ordered(node):
        rc.refuse("R49", node=function, detail="%s needs ORDER BY in its OVER clause" % function.sql_name())
    if spec is not None and (spec.text("kind") or "").upper() == "GROUPS":
        rc.refuse("R49", node=node, detail="SQL Server has no GROUPS frame: write ROWS or RANGE")
    if spec is not None and not _window_ordered(node):
        rc.refuse("R49", node=node, detail="a ROWS or RANGE frame needs ORDER BY in its OVER clause")


def _ranking_form(node, rc):
    parent = node.parent
    while isinstance(parent, (exp.IgnoreNulls, exp.RespectNulls)):
        parent = parent.parent
    if not isinstance(parent, exp.Window):
        rc.refuse("R49", node=node, detail="%s needs an OVER clause" % node.sql_name())


def _row_form(node, rc):
    if not isinstance(node.parent, ROW_LISTS):
        rc.refuse("R49", node=node, detail="SQL Server has no row value (a, b): compare the columns one by one, or "
                                           "write EXISTS (..)")


def _quantified_form(node, rc):
    if not isinstance(unwrap_query(node.this), exp.Query):
        rc.refuse("R49", node=node, detail="%s needs a subquery: write IN (..) for a list" % node.key.upper())


def _values_form(node, rc):
    if isinstance(node.parent, exp.Insert) and node.args.get("alias") is not None:
        rc.refuse("R49", node=node.args["alias"], detail="the VALUES of an INSERT takes no alias")


def _create_form(node, rc):
    query = node.args.get("expression")
    if node.kind != "TABLE" or query is None:
        return
    joined, line, col = query.meta.get(tsql_dialects.QUERY_START) or (True, *node_position(query))
    line = line + rc.data.get("line_offset", 0) if line is not None else None
    if isinstance(node.this, exp.Schema) and not joined:
        rc.refuse("R01", line=line, col=col)
    rc.refuse("R49", line=line, col=col,
              detail="SQL Server has no CREATE TABLE .. AS SELECT: write SELECT .. INTO <table>")


def _target_form(node, rc):
    if node.this is not None and node.this.args.get("joins"):
        rc.refuse("R49", node=node.this, detail="UPDATE names one table: write UPDATE <alias> SET .. FROM <tables>")
    for item in node.expressions:
        if isinstance(item, exp.Column):
            rc.refuse("R49", node=item, detail="a SET item is <column> = <value>")


def _truncate_form(node, rc):
    if len(node.expressions) > 1:
        rc.refuse("R49", node=node.expressions[1], detail="TRUNCATE TABLE names one table")


NULL_RESULTS = {exp.Case: ("each result of a CASE", "8133"), exp.If: ("each result of an IIF", "8133"),
                exp.Coalesce: ("each argument of a COALESCE", "4127"), exp.Nullif: ("argument 1 of a NULLIF", "4151")}


def _null_result_form(node, rc):
    if isinstance(node, exp.If) and node.arg_key == "ifs" or node.args.get("is_null"):
        return
    values = [node.this] if isinstance(node, exp.Nullif) else result_values(node)
    if all(value is None or _bare_null_value(value) for value in values):
        rc.refuse("R25", node=node, detail="%s is the NULL constant, so the value has no type (SQL Server raises "
                                           "Msg %s): write CAST(NULL AS int)" % NULL_RESULTS[type(node)])


SIZED_TEXTS = {T.VARCHAR: "varchar", T.CHAR: "char", T.NVARCHAR: "nvarchar", T.NCHAR: "nchar",
               T.VARBINARY: "varbinary", T.BINARY: "binary"}
SIZED_FRACTIONS = (T.TIME, T.DATETIME2, T.TIMESTAMPTZ)
UNSIZED_TYPES = INT_TYPES | {T.BIT, T.MONEY, T.SMALLMONEY, T.DOUBLE, T.DATE, T.DATETIME, T.SMALLDATETIME, T.UUID,
                             T.TEXT, T.IMAGE, T.ROWVERSION, T.VARIANT}


def _size_rule(kind, sizes):
    """The sizes that SQL Server takes for the type ``kind`` when it rejects ``sizes``, else None."""
    numbers, first = all(isinstance(size, int) for size in sizes), sizes[0] if sizes else None
    if kind == T.DECIMAL:
        precision, scale = (sizes + [0])[:2]
        good = numbers and len(sizes) <= 2 and 1 <= precision <= MAX_PRECISION and 0 <= scale <= precision
        return None if good else "the precision is 1 to %d and the scale 0 to the precision" % MAX_PRECISION
    if kind in SIZED_TEXTS:
        limit = MAX_SIZES[SIZED_TEXTS[kind]][1]
        maximum = SIZED_TEXTS[kind].startswith(("var", "nvar"))
        good = len(sizes) == 1 and (maximum if first == "max" else numbers and 1 <= first <= limit)
        return None if good else "the length is 1 to %d%s" % (limit, " or max" if maximum else "")
    if kind == T.FLOAT:
        good = len(sizes) == 1 and numbers and 1 <= first <= MAX_MANTISSA
        return None if good else "the size is 1 to %d" % MAX_MANTISSA
    if kind in SIZED_FRACTIONS:
        good = len(sizes) == 1 and numbers and 0 <= first <= MAX_FRACTION
        return None if good else "the fraction has 0 to %d digits" % MAX_FRACTION
    return "the type takes no size" if kind in UNSIZED_TYPES else None


def _type_form(node, rc):
    rule = _size_rule(node.this, type_params(node)) if node.expressions else None
    if rule is not None:
        name = "text(%s)" % node.expressions[0].sql() if node.this == T.TEXT else dtype_text(node)
        rc.refuse("R25", node=placed(node), detail="SQL Server has no type %s: %s" % (name, rule))


NOT_BEFORE_SIGN_DETAIL = ("~ before a sign with a * / or % after its operand (~-1 * 2): the order that SQL Server "
                          "takes was not measured; write ~(-1) * 2 or ~(-1 * 2)")


def _not_form(node, rc):
    if not isinstance(node.this, exp.Neg) and not node.this.meta_get(tsql_dialects.PLUS_SIGN):
        return
    top = node
    while isinstance(top.parent, (exp.Neg, exp.BitwiseNot)):
        top = top.parent
    factor = top.parent
    if isinstance(factor, FACTORS) and (
            top.arg_key == "this" or isinstance(factor.parent, FACTORS) and factor.arg_key == "this"):
        rc.refuse("R25", node=node, detail=NOT_BEFORE_SIGN_DETAIL)


FORM_CHECKS = {exp.Alias: _alias_form, exp.DataType: _type_form, exp.Is: _is_form, exp.Window: _window_form,
               exp.Tuple: _row_form, **dict.fromkeys(NULL_RESULTS, _null_result_form),
               exp.Any: _quantified_form, exp.All: _quantified_form, exp.Values: _values_form,
               exp.Create: _create_form, exp.Update: _target_form, exp.TruncateTable: _truncate_form,
               **dict.fromkeys(QUERIES, _page_form), **dict.fromkeys(ORDERED_WINDOWS, _ranking_form),
               exp.Select: _select_form, exp.BitwiseNot: _not_form}


NAME_PLACES = {(exp.Schema, "expressions"), (exp.ColumnDef, "this"), (exp.Drop, "tables"), (exp.Column, "this"),
               (exp.NextValueFor, "this")}
INNER_NAME_PLACES = {(exp.Ordered, "this", exp.IndexParameters), (exp.Ordered, "this", exp.PrimaryKey),
                     (exp.EQ, "this", exp.Update)}
STRING_START = re.compile("[nN]?'")


def _name_place(node):
    parent = node.parent
    if isinstance(parent, exp.Tuple) and isinstance(parent.parent, exp.Insert):
        return parent.arg_key == "this"
    return (type(parent), node.arg_key) in NAME_PLACES or parent is not None \
        and (type(parent), node.arg_key, type(parent.parent)) in INNER_NAME_PLACES


def _name_form(node, rc, text):
    if isinstance(node, exp.Identifier):
        start = node.meta.get("start")
        found = start is not None and not isinstance(node.parent, exp.Alias) and STRING_START.match(text, start)
    else:
        found = str_literal(node) and _name_place(node)
    if found and node.find_ancestor(exp.Execute) is None:
        rc.refuse("R49", node=node, detail="a string stands where SQL Server needs a name: write [%s]" % node.name)


def written_form_check(statement, rc, text):
    if isinstance(statement, exp.Set) and statement.find(exp.Parameter) is None:
        return
    for node in statement.walk():
        kind = type(node)
        if kind in (exp.Identifier, exp.Literal, exp.National):
            _name_form(node, rc, text)
        for arg, form in tsql_dialects.FOREIGN_ARGS.get(kind, ()):
            if node.args.get(arg):
                rc.refuse("R49", node=node, detail="SQL Server has no " + form)
        check = FORM_CHECKS.get(kind)
        if check is not None:
            check(node, rc)


CONTROL_STARTS = {"IF", "WHILE", "GOTO", "RETURN", "WAITFOR", "BREAK", "CONTINUE", "THROW", "RAISERROR", "OPEN",
                  "FETCH", "CLOSE", "DEALLOCATE", "TRY", "CATCH"}


def _keyword(tok):
    return "" if tok.token_type in (TokenType.STRING, TokenType.NATIONAL_STRING, TokenType.IDENTIFIER) \
        else (tok.text or "").upper()


def _control_flow(text, rc, offset):
    """R03 for a batch that the parser cannot read because of control flow."""
    tokens = _tokens(text, rc, offset)
    for i, tok in enumerate(tokens):
        word = _keyword(tok)
        starts = i == 0 or tokens[i - 1].token_type in (TokenType.SEMICOLON, TokenType.R_PAREN) \
            or _keyword(tokens[i - 1]) in ("BEGIN", "END", "ELSE")
        if word in CONTROL_STARTS and (starts or word in ("TRY", "CATCH")):
            rc.refuse("R03", line=tok.line + offset, col=tok.col)
        if word == "CURSOR" and i > 1 and _keyword(tokens[i - 2]) == "DECLARE":
            rc.refuse("R03", line=tok.line + offset, col=tok.col)


# -- P4 batch reduction ---------------------------------------------------------------------------------------

def _command_detail(statement):
    """The detail of an R25 of a statement that the parser keeps as text: it reads no CREATE INDEX with a WHERE and a
    WITH clause."""
    rest = statement.args.get("expression")
    rest = str(rest.name if isinstance(rest, exp.Expr) else rest or "")
    index = (statement.name or "").upper() == "CREATE" and re.match(
        r"\s*(UNIQUE\s+)?((NON)?CLUSTERED\s+)?INDEX\b", rest, re.I)
    return INDEX_OPTIONS_DETAIL if index else "this statement has no translation"


def _command_refusal(statement):
    name = (statement.name or "").upper() if isinstance(statement, exp.Command) else ""
    first = name.split()[0] if name else ""
    expression = statement.args.get("expression") if isinstance(statement, exp.Command) else None
    rest = str(expression.name if isinstance(expression, exp.Expr) else expression or "").upper()
    if first == "SET":
        entry = SET_OPTIONS.get(rest.split()[0] if rest.split() else "", SetOption())
        return "R09" if "R09" in (entry.refusal_in_write, entry.refusals[-1][1]) else "R24"
    if first in EXEC_COMMANDS or first.startswith("SP_"):
        return "R04"
    if first in ("SAVE", "COMMIT", "ROLLBACK"):
        return "R10"
    if first in CONTROL_COMMANDS:
        return "R03"
    if first in ADMIN_COMMANDS:
        return "R24"
    return "R25"


def _batch_tokens(batch, rc):
    texts = rc.data.get("batch_texts") or []
    if batch >= len(texts):
        return []
    try:
        return tsql_dialects.TsqlX().tokenize(texts[batch])
    except TokenError:
        return []


def _variable_position(var, batch, rc):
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
