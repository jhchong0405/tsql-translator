"""Output checks of a translation: one statement for PostgreSQL, a query for Oracle Read.

``pg_statement`` reads a text as the PostgreSQL lexer reads it and gives the one statement without a trailing ``;``;
``oracle_read_check`` makes sure that an Oracle text starts with SELECT or WITH in every reading and holds no inline
PL/SQL declaration. Both raise ``StatementError``; ``tsql.output_check`` turns it into refusal R25.
"""

import re

READ_FIRST_ORACLE = ("SELECT", "WITH")
# WITH FUNCTION / WITH PROCEDURE: an inline PL/SQL declaration (it can hold an autonomous transaction).
INLINE_PLSQL = ("FUNCTION", "PROCEDURE")
# The hint that lets a subquery or a DML statement hold an inline PL/SQL declaration (any place of the text).
WITH_PLSQL_HINT = re.compile(r"WITH_PLSQL", re.I)
# The next token of an Oracle text for the inline PL/SQL scan of Read: a comment start, a q'..' literal start (in
# the reading with q-quotes), a '...' literal start, a quoted name start, a word or one other ASCII character.
# Other characters (white space, non-ASCII) are skipped: they never join two words into one.
ORACLE_NEXT_Q = re.compile(r"--|/\*|[nN]?[qQ]'|[nN]?'|\"|[A-Za-z0-9_$#]+|[!-~]")
ORACLE_NEXT = re.compile(r"--|/\*|[nN]?'|\"|[A-Za-z0-9_$#]+|[!-~]")
Q_CLOSE = {"[": "]", "{": "}", "<": ">", "(": ")"}
WORD = re.compile(r"[A-Za-z_\u0080-\U0010ffff][A-Za-z0-9_$\u0080-\U0010ffff]*")
DOLLAR_TAG = re.compile(r"\$(?:[A-Za-z_\u0080-\U0010ffff][A-Za-z0-9_\u0080-\U0010ffff]*)?\$")
# A -- comment of Postgres ends at a CR or a LF (scan.l: newline [\n\r]).
LINE_END = re.compile(r"[\r\n]")
TSQL_OPEN = re.compile(r"--|/\*|['\"\[]")
TSQL_CLOSE = {"'": ("'", "string"), '"': ('"', "text in double quotes"), "[": ("]", "name")}
# A string goes on after its closing quote across white space with a new line and a quote (scan.l: quotecontinue);
# the part after it keeps the rules of its start, so an E'...' string keeps its backslash escapes.
QUOTE_CONTINUE = re.compile(r"(?:[ \t\f]|--[^\n\r]*)*[\n\r](?:[ \t\n\r\f\v]|--[^\n\r]*[\n\r])*'")


class StatementError(ValueError):
    """The output text is not one statement of the allowed kind; ``message`` says why."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def _block_end(text, at, nest=True):
    """The index after the block comment that starts at ``at``; -1 when it does not end.
    ``nest``: comments nest (Postgres); else the comment ends at the first ``*/`` (Oracle)."""
    if not nest:
        end = text.find("*/", at + 2)
        return -1 if end < 0 else end + 2
    depth, at, n = 1, at + 2, len(text)
    while at < n:
        if text.startswith("/*", at):
            depth += 1
            at += 2
        elif text.startswith("*/", at):
            depth -= 1
            at += 2
            if depth == 0:
                return at
        else:
            at += 1
    return -1


def _line_end(text, at, cr=True):
    """The index of the end of the line at or after ``at`` (a LF, and with ``cr`` also a
    CR), or -1."""
    if not cr:
        return text.find("\n", at)
    found = LINE_END.search(text, at)
    return found.start() if found else -1


def _skip_space(text, at, cr=True, nest=True):
    """The index of the first character at or after ``at`` that is not white space or a
    comment; -1 when a block comment does not end. A ``--`` comment ends at a CR or a LF
    (``cr``, as Postgres) or at a LF only. ``nest``: block comments nest (Postgres), or
    end at the first ``*/`` (Oracle)."""
    n = len(text)
    while at < n:
        if text[at].isspace():
            at += 1
        elif text.startswith("--", at):
            end = _line_end(text, at, cr)
            at = n if end < 0 else end + 1
        elif text.startswith("/*", at):
            at = _block_end(text, at, nest)
            if at < 0:
                return -1
        else:
            break
    return at


def first_words(text, count=6, cr=True, nest=True):
    """The first words of a statement in upper case, after white space, comments and
    opening parentheses. ``cr``: a ``--`` comment also ends at a CR. ``nest``: block
    comments nest (Postgres); False for the reading of Oracle."""
    words, at, n = [], 0, len(text)
    while len(words) < count:
        at = _skip_space(text, at, cr, nest)
        if at < 0 or at >= n:
            break
        if text[at] == "(" and not words:
            at += 1
            continue
        found = WORD.match(text, at)
        if not found:
            break
        words.append(found.group(0).upper())
        at = found.end()
    return words


def open_token(text):
    at = 0
    while True:
        found = TSQL_OPEN.search(text, at)
        if not found:
            return None
        mark, start = found.group(0), found.start()
        if mark == "--":
            at = _line_end(text, start)
            if at < 0:
                return None
        elif mark == "/*":
            at = _block_end(text, start)
            if at < 0:
                return "comment", start
        else:
            close, kind = TSQL_CLOSE[mark]
            at = text.find(close, start + 1)
            while at >= 0 and text.startswith(close, at + 1):
                at = text.find(close, at + 2)
            if at < 0:
                return kind, start
            at += 1


def _unterminated():
    return StatementError("the statement ends inside a quote, a quoted name or a comment")


def _quote_end(text, at, backslash):
    """The index after the string literal that starts with the quote at ``at``. A doubled
    quote stays in the string; in an E'...' string a backslash escapes the next character,
    also in a part after a new line (QUOTE_CONTINUE)."""
    n, at = len(text), at + 1
    while at < n:
        char = text[at]
        if backslash and char == "\\":
            at += 2
        elif char == "'":
            if at + 1 < n and text[at + 1] == "'":
                at += 2
            else:
                more = QUOTE_CONTINUE.match(text, at + 1) if backslash else None
                if more is None:
                    return at + 1
                at = more.end()
        else:
            at += 1
    raise _unterminated()


def _name_end(text, at):
    """The index after the quoted name that starts at ``at`` ("" is a quote in the name)."""
    n, at = len(text), at + 1
    while at < n:
        if text[at] == '"':
            if at + 1 < n and text[at + 1] == '"':
                at += 2
            else:
                return at + 1
        else:
            at += 1
    raise _unterminated()


def pg_statement(text):
    """The one statement of ``text`` for Postgres, without a trailing ``;`` and what follows
    it (white space, comments, more ``;``). StatementError when the text holds a second
    statement or ends inside a quote, a quoted name or a comment.

    The scan follows the lexer of Postgres with standard_conforming_strings on (the
    default of PostgreSQL): '...' with doubled quotes, E'...' with backslash escapes, "..." names,
    $tag$...$tag$ strings, -- and nested /* */ comments. Postgres parses the whole text
    before it runs a statement, so a text that it would read differently fails as a
    whole."""
    n, at = len(text), 0
    while at < n:
        char = text[at]
        if char == ";":
            rest = at + 1
            while True:
                rest = _skip_space(text, rest)
                if rest < 0:
                    raise _unterminated()
                if rest < n and text[rest] == ";":
                    rest += 1
                    continue
                break
            if rest < n:
                raise StatementError("one statement per run: the text goes on after a ';' "
                                                   "(remove the other statements, or run them one by one)")
            return text[:at]
        if char == "-" and text.startswith("--", at):
            end = _line_end(text, at)
            at = n if end < 0 else end + 1
        elif char == "/" and text.startswith("/*", at):
            at = _block_end(text, at)
            if at < 0:
                raise _unterminated()
        elif char == "'":
            at = _quote_end(text, at, backslash=False)
        elif char == '"':
            at = _name_end(text, at)
        elif char == "$":
            tag = DOLLAR_TAG.match(text, at)
            if tag:
                close = text.find(tag.group(0), tag.end())
                if close < 0:
                    raise _unterminated()
                at = close + len(tag.group(0))
            else:
                at += 1
        else:
            found = WORD.match(text, at)
            if found:
                at = found.end()
                if found.group(0) in ("E", "e") and at < n and text[at] == "'":
                    at = _quote_end(text, at, backslash=True)
            else:
                at += 1
    return text


def _oracle_tokens(text, cr, q_quotes):
    """The tokens of an Oracle text for the inline PL/SQL scan: each word in upper case,
    and "" for each literal, quoted name or other character. Comments end at the first
    ``*/`` (Oracle does not nest them); a ``--`` comment ends at a LF, and with ``cr`` also
    at a CR. ``q_quotes``: q'[...]' and nq'[...]' are literals. A literal, a quoted name or a
    comment that does not end is read as text (more words, never fewer). Each closing text
    that is missing is searched once, so the scan stays linear."""
    tokens, at, n, missing = [], 0, len(text), set()
    pattern = ORACLE_NEXT_Q if q_quotes else ORACLE_NEXT

    def close(mark, start):
        if mark in missing:
            return -1
        found = text.find(mark, start)
        if found < 0:
            missing.add(mark)
        return found

    while True:
        found = pattern.search(text, at)
        if not found:
            return tokens
        token, at = found.group(0), found.end()
        if token == "--":
            end = _line_end(text, at, cr)
            at = n if end < 0 else end + 1
        elif token == "/*":
            end = close("*/", at)
            if end >= 0:
                at = end + 2
            else:
                tokens.append("")
        elif len(token) >= 2 and token[-1] == "'" and token[-2] in "qQ":
            delimiter = text[at:at + 1]
            end = close(Q_CLOSE.get(delimiter, delimiter) + "'", at + 1) if delimiter and not delimiter.isspace() else -1
            if end >= 0:
                at = end + 2
                tokens.append("")
            else:
                # Not a q-literal that ends: the word, then the quote as the start of a '...' literal.
                tokens.append(token[:-1].upper())
                at -= 1
        elif token[-1] == "'":
            pos = at
            while True:
                end = close("'", pos)
                if end >= 0 and text.startswith("''", end):
                    pos = end + 2
                    continue
                if end >= 0:
                    at = end + 1
                break
            tokens.append("")
        elif token == '"':
            end = close('"', at)
            if end >= 0:
                at = end + 1
            tokens.append("")
        elif token[0].isalnum() or token[0] in "_$#":
            tokens.append(token.upper())
        else:
            tokens.append("")


def oracle_inline_plsql(sql):
    """True when an Oracle text may hold an inline PL/SQL declaration at any place: the
    hint WITH_PLSQL (any place of the text), or the words WITH FUNCTION or WITH PROCEDURE
    outside comments, literals and quoted names, unless AS follows them (a WITH query whose
    name is function). The text is read four ways (a ``--`` comment ends at a LF only, or
    also at a CR; with and without q-quotes): True when one of them finds it."""
    if WITH_PLSQL_HINT.search(sql):
        return True
    for cr in (False, True):
        for q_quotes in (True, False):
            tokens = _oracle_tokens(sql, cr, q_quotes)
            for at, token in enumerate(tokens[:-1]):
                if token == "WITH" and tokens[at + 1] in INLINE_PLSQL and tokens[at + 2:at + 3] != ["AS"]:
                    return True
    return False


def oracle_read_check(sql):
    """StatementError unless an Oracle statement may run in Read: its first word is SELECT
    or WITH in each reading of the text (a ``--`` comment ends at a LF only, or also at a CR;
    a block comment ends at the first ``*/`` as in Oracle, or nests as in Postgres), so the
    check holds whichever way Oracle reads it, and it holds no inline PL/SQL declaration
    (WITH FUNCTION or WITH PROCEDURE, also in a subquery, a quoted function name and the
    hint WITH_PLSQL: a function of the statement can commit by itself)."""
    inline = StatementError("Read refuses WITH FUNCTION and WITH PROCEDURE (also in a subquery, and the "
                                          "hint WITH_PLSQL): a function of the statement can commit by itself (an "
                                          "autonomous transaction). Use Write.")
    for cr in (False, True):
        for nest in (False, True):
            words = first_words(sql, cr=cr, nest=nest)
            if not words or words[0] not in READ_FIRST_ORACLE:
                raise StatementError("Read runs a query only: an Oracle statement in Read must start "
                                                   "with SELECT or WITH. Oracle commits before a DDL statement and a "
                                                   "PL/SQL block can commit, so a read-only transaction does not stop "
                                                   "them. Use Write for other statements.")
            if words[0] == "WITH" and len(words) > 1 and words[1] in INLINE_PLSQL and words[2:3] != ["AS"]:
                raise inline
    if oracle_inline_plsql(sql):
        raise inline
