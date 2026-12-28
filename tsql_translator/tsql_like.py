import itertools

from sqlglot import exp

from .tsql_base import WARNING_VARIANTS, _func, literal_text, set_type
from .tsql_base import owner_type as tsql_type
from .tsql_collation import (_like_literal, _linguistic_order, _lob_type, _mode, _note_off, _record, _rtrim,
                             _text_operands)
from .tsql_nodes import PAD_TYPES, _shim, case, dpipe, fn, has_letters, is_null, lit, paren, result_values
from .tsql_outputs import _kind
from .tsql_text import _postgres_char_padded
from .tsql_types import unicode_text

# -- T01 LIKE patterns ---------------------------------------------------------------------------------------------

REGEX_META = frozenset("\\.^$|?*+()[]{}")


class BadPattern(Exception):
    """R27: an empty [] set or an escape character at the end of the pattern."""


class _BadRange(Exception):
    """R25: a set range that the targets cannot hold."""


def _set_members(pattern, i, escape):
    """([(char, escaped)], index after the set) of the set whose body starts at ``i``; (None, ..) when no ``]`` ends it.
    An escaped character is a plain member: it does not end the set."""
    members = []
    while i < len(pattern):
        char = pattern[i]
        if escape is not None and char == escape:
            if i + 1 >= len(pattern):
                raise BadPattern("escape character at the end")
            members.append((pattern[i + 1], True))
            i += 2
            continue
        if char == "]":
            return members, i + 1
        members.append((char, False))
        i += 1
    return None, i


def _set_token(members):
    """The token of a set: only an unescaped ``^`` negates it and only an unescaped ``-`` makes a range. ``[^]``
    excludes no character: it matches each one, as ``_`` (measured on SQL Server 2022)."""
    if not members:
        raise BadPattern("empty [] set")
    negated = members[0] == ("^", False)
    if negated:
        members = members[1:]
        if not members:
            return ("one",)
    items, k = [], 0
    while k < len(members):
        if k + 2 < len(members) and members[k + 1] == ("-", False):
            items.append((members[k][0], members[k + 2][0]))
            k += 3
        else:
            items.append(members[k][0])
            k += 1
    if not negated and len(items) == 1 and isinstance(items[0], str):
        return "lit", items[0]
    return "set", negated, items


def like_tokens(pattern, escape=None):
    """Tokens of a T-SQL LIKE pattern: ("any",), ("one",), ("lit", char), ("set", negated, items) with items a char
    or a (low, high) range; None for an unclosed '[' (SQL Server: it never matches). The escape character has its
    meaning inside a set too."""
    tokens, i, n = [], 0, len(pattern)
    while i < n:
        char = pattern[i]
        if escape is not None and char == escape:
            if i + 1 >= n:
                raise BadPattern("escape character at the end")
            tokens.append(("lit", pattern[i + 1]))
            i += 2
            continue
        if char == "%":
            tokens.append(("any",))
        elif char == "_":
            tokens.append(("one",))
        elif char == "[":
            members, i = _set_members(pattern, i + 1, escape)
            if members is None:
                return None
            tokens.append(_set_token(members))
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


ALL_LETTERS = ("a", "z")
ACCENTED_AFTER = {"a": "àáâãäåæ", "c": "ç", "d": "ð", "e": "èéêë", "i": "ìíîï", "n": "ñ", "o": "òóôõöø", "s": "ß",
                  "t": "þ", "u": "ùúûü", "y": "ýÿ"}


def is_letter_range(item):
    return isinstance(item, tuple) and any(c.isalpha() for c in item)


def letter_ranges(tokens):
    return [item for token in tokens or () if token[0] == "set" for item in token[2] if is_letter_range(item)]


def holds_all_letters(item):
    return isinstance(item, tuple) and tuple(c.lower() for c in item) == ALL_LETTERS


def _accented_letters_between(item):
    if not isinstance(item, tuple) or not all(c.isascii() and c.isalpha() for c in item):
        return ""
    low, high = (c.lower() for c in item)
    return "".join(letters for letter, letters in ACCENTED_AFTER.items() if low <= letter < high)


def _joined_ranges(letters):
    ranges = []
    for letter in sorted(set(letters)):
        if ranges and ord(letter) == ord(ranges[-1][1]) + 1:
            ranges[-1] = (ranges[-1][0], letter)
        else:
            ranges.append((letter, letter))
    return [low if low == high else (low, high) for low, high in ranges]


def with_accents(tokens):
    out = []
    for token in tokens:
        found = {item: _accented_letters_between(item) for item in token[2]} if token[0] == "set" else {}
        found = {item: letters for item, letters in found.items() if letters}
        if found:
            at = token[2].index(ALL_LETTERS if ALL_LETTERS in found else next(iter(found))) + 1
            token = token[0], token[1], [*token[2][:at], *_joined_ranges("".join(found.values())), *token[2][at:]]
        out.append(token)
    return out


def ordered_ranges(tokens, ci):
    """``tokens`` with set ranges that a regular expression can hold. The targets read a range by code points, also
    without case: ``[a-Z]`` is an invalid range there and ``[A-z]`` holds the characters between Z and a, so without
    case a range between ASCII letters of different case has both ends in lower case. Raises _BadRange for a range
    whose low end is still above its high end, and for an escaped ``]`` as an end."""
    out = []
    for token in tokens:
        if token[0] != "set":
            out.append(token)
            continue
        items = []
        for item in token[2]:
            if isinstance(item, tuple):
                low, high = item
                if ci and low.isascii() and high.isascii() and low.isalpha() and high.isalpha() \
                        and low.isupper() != high.isupper():
                    item = low, high = low.lower(), high.lower()
                if low > high or "]" in item:
                    raise _BadRange("%s-%s" % (low, high))
            items.append(item)
        out.append((token[0], token[1], items))
    return out


def _members_without_hyphen_ends(items):
    out = []
    for item in items:
        if isinstance(item, tuple) and "-" in item:
            out.append("-")
            low, high = ("." if item[0] == "-" else item[0]), ("," if item[1] == "-" else item[1])
            if low > high:
                continue
            item = (low, high) if low < high else low
        out.append(item)
    return list(dict.fromkeys(out))


def _regex_set(negated, items, target):
    """The bracket expression of a set, each member one time: ``]`` first, ``-`` last (a range that starts or ends with
    it holds it as a member of its own: ``--9`` is ``.-9`` and ``-``), ``^`` not first, and a ``[`` that would stand
    before ``:``, ``.`` or ``=`` (a class or a collating element of the target) after the other members."""
    items = _members_without_hyphen_ends(items)

    def written(item):
        text = "-".join(item) if isinstance(item, tuple) else item
        return text.replace("\\", "\\\\") if target == "postgres" else text

    first = [i for i in items if i == "]"]
    last = [i for i in items if i == "-"]
    middle = [i for i in items if i not in ("]", "-")]
    if not negated and not first and middle and middle[0][0] == "^":
        middle.sort(key=lambda i: i[0] == "^")
        first, last = last, []
        if not first and middle[0][0] == "^":
            raise _BadRange("-".join(middle[0]))
    if any(a[-1] == "[" and b[0] in ":.=" for a, b in zip(middle, middle[1:])):
        middle.sort(key=lambda i: (i[0] == "^", i[-1] == "["))
    return "[" + ("^" if negated else "") + "".join(written(i) for i in first + middle + last) + "]"


TEXT_END = {"oracle": r"\z", "postgres": "$"}


def like_regex(tokens, target, pad=False, search=False, counted=False):
    """The anchored regular expression of LIKE tokens; ``pad`` adds `` *`` before ``$`` (a varchar match expression
    ignores its trailing blanks). ``search`` (PATINDEX: the position of the match): a ``%`` at an end of the pattern
    drops the anchor of that end. ``counted``: equal sets in a row are one set with its count."""
    start, end = 0, len(tokens)
    while search and start < end and tokens[start][0] == "any":
        start += 1
    while search and end > start and tokens[end - 1][0] == "any":
        end -= 1
    anchored = end == len(tokens)
    out = ["^"] if start == 0 else []
    for token in tokens[start:end]:
        if token[0] == "any":
            out.append(".*")
        elif token[0] == "one":
            out.append(".")
        elif token[0] == "lit":
            out.append("\\" + token[1] if token[1] in REGEX_META else token[1])
        else:
            out.append(_regex_set(token[1], token[2], target))
    if counted:
        runs = [(part, len(list(run))) for part, run in itertools.groupby(out)]
        out = ["%s{%d}" % (part, count) if part[0] == "[" and count > 1 else part * count for part, count in runs]
    if anchored:
        out.append((" *" if pad else "") + TEXT_END[target])
    return "".join(out)


def pattern_text(node):
    """The text of a pattern made of string literals (also concatenated, as V01 inlines ``'%' + @p``, and with a
    COLLATE), else None."""
    if isinstance(node, (exp.Paren, exp.Collate)):
        return pattern_text(node.this)
    text = literal_text(node)
    if text is not None:
        return text
    if isinstance(node, (exp.DPipe, exp.Add)):
        a, b = pattern_text(node.this), pattern_text(node.expression)
        return a + b if a is not None and b is not None else None
    if isinstance(node, exp.Concat) and node.expressions:
        parts = [pattern_text(e) for e in node.expressions]
        return "".join(parts) if all(p is not None for p in parts) else None
    return None


def _pads(subject, pattern, escape=None):
    """True when LIKE ignores the trailing blanks of ``subject``: a varchar, char or text value with a pattern and an
    escape character that are not Unicode (SQL Server converts all of them to Unicode when one is, and the blanks
    count there)."""
    dtype = tsql_type(subject)
    return dtype is not None and dtype.this in PAD_TYPES and not any(
        unicode_text(n) for n in (subject, pattern, escape) if n is not None)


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


def _simple_like(subject, tokens, like, ci, pad, rc):
    """LIKE with simple tokens (no sets), or None when the regex form is needed (padding before ``_`` or a blank). An
    empty pattern on a varchar / char value matches '' and every all-blank value (SQL Server ignores the trailing
    blanks of the match expression): ``RTRIM(x) LIKE ''``; Oracle (where '' is NULL and LIKE '' never matches):
    ``NVL2(x, NVL2(RTRIM(x), 0, 1), NULL) = 1``. PostgreSQL UPPER reads a char(n) value without its blanks, so the
    value is padded again when a token can match one of them. On Oracle an empty pattern on an nvarchar value (trailing
    blanks count) matches no value (the '' rows are NULL there: W01). Each form is UNKNOWN for a NULL value, as the
    LIKE (``_known_test``): NOT LIKE '' and NOT (x LIKE '') keep the NULL rows out."""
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
    elif ci and rc.postgres and (last[0] != "any" or any(t[0] == "one" or t == ("lit", " ") for t in tokens)):
        value = _postgres_char_padded(value)
    pattern = like_text(tokens)
    if ci:
        value = exp.Upper(this=value)
    pattern_node = _upper_pattern(pattern) if ci else exp.Literal.string(pattern)
    new = exp.Like(this=value, expression=pattern_node)
    if "\\" in pattern:
        new = exp.Escape(this=new, expression=exp.Literal.string("\\"))
    return _negate(new, like)


ORACLE_REGEX_BYTES = 512


def _too_long(regex, rc):
    return rc.oracle and len(regex.encode("utf-8")) > ORACLE_REGEX_BYTES


def set_regex(tokens, ci, rc, node, **anchors):
    try:
        tokens = ordered_ranges(with_accents(tokens) if ci else tokens, ci)
        regex = like_regex(tokens, rc.target, **anchors)
        if _too_long(regex, rc):
            regex = like_regex(tokens, rc.target, counted=True, **anchors)
        if _too_long(regex, rc):
            rc.refuse("R25", node=node, detail="a LIKE or PATINDEX pattern whose regular expression has more than %d "
                                               "bytes on Oracle (ORA-12733)" % ORACLE_REGEX_BYTES)
            return None
        return regex
    except _BadRange as error:
        rc.refuse("R25", node=node, detail="the range %s of a [ ] set has no form in a regular expression of the "
                                           "target (its low end is above its high end in code-point order, or an end "
                                           "is ] or ^)" % error)
        return None


def _regex_like(subject, tokens, like, ci, pad, rc):
    regex = set_regex(tokens, ci, rc, like, pad=pad)
    if regex is None:
        return None
    return _regex_test(subject.copy(), exp.Literal.string(regex), like, ci, rc)


def _regex_test(value, pattern, like, ci, rc):
    if rc.oracle:
        new = exp.RegexpLike(this=value, expression=pattern, flag=exp.Literal.string(("i" if ci else "c") + "n"))
    else:
        new = (exp.RegexpILike if ci else exp.RegexpLike)(this=value, expression=pattern)
    return _negate(new, like)


O_REGEX_ESCAPE = "([].^$*+?(){}|\\[])"
P_REGEX_ESCAPE = "([]\\[\\\\.^$*+?(){}|])"


def runtime_escape(node, rc):
    if rc.oracle:
        return fn("REGEXP_REPLACE", node, lit(O_REGEX_ESCAPE), lit("\\\\\\1"))
    return fn("REGEXP_REPLACE", node, lit(P_REGEX_ESCAPE), lit("\\\\\\1"), lit("g"))


def _run_time_pattern(like, rc):
    pattern = like.expression.copy()
    return _postgres_char_padded(pattern) if rc.postgres else pattern


def _run_time_regex(like, ci, rc):
    pattern = like.expression
    regex = runtime_escape(_run_time_pattern(like, rc), rc)
    for wildcard, wanted in (("%", ".*"), ("_", ".")):
        regex = fn("REPLACE", regex, lit(wildcard), lit(wanted))
    regex = paren(dpipe([lit("^"), regex, lit(" *" + TEXT_END[rc.target])]))
    if rc.oracle:
        regex = case([(is_null(pattern.copy()), exp.Null())], regex)
    value = like.this.copy()
    return _regex_test(_postgres_char_padded(value) if rc.postgres else value, regex, like, ci, rc)


def _ends_with_any(pattern):
    while isinstance(pattern, (exp.Paren, exp.DPipe)):
        pattern = pattern.this if isinstance(pattern, exp.Paren) else pattern.expression
    if isinstance(pattern, exp.Case):
        return all(_ends_with_any(value) for value in result_values(pattern)
                   if value is not None and not isinstance(value, exp.Null))
    return (literal_text(pattern) or "").endswith("%")


def _can_end_with_a_blank(subject):
    text = literal_text(subject)
    if text is not None:
        return text.endswith(" ")
    return not isinstance(subject, exp.Trim) or subject.args.get("expression") is not None \
        or subject.args.get("position") == "LEADING"


def _fold_like(like, escape_node, rc):
    """``UPPER(x) LIKE UPPER(p)`` (T02 without a pattern conversion: a non-literal pattern, or T01 disabled). A char(n)
    value against a Unicode pattern keeps its blanks on PostgreSQL; against a varchar pattern the trailing blanks of
    the value do not count on SQL Server."""
    pattern = like.expression
    text = pattern_text(pattern)
    new_pattern = _upper_pattern(text) if text is not None else exp.Upper(this=_run_time_pattern(like, rc))
    value = like.this.copy()
    if rc.postgres and not _pads(like.this, pattern, escape_node):
        value = _postgres_char_padded(value)
    return exp.Like(this=exp.Upper(this=value), expression=new_pattern, negate=like.args.get("negate"))


def _run_time_escape(new, like, escape_node, rc):
    """The LIKE ``new`` of a run-time pattern with its escape: the user's one, else on PostgreSQL ``ESCAPE ''`` (a
    backslash is the default escape character there; SQL Server and Oracle have none)."""
    if escape_node is not None:
        if new is not like and has_letters(literal_text(escape_node) or ""):
            rc.refuse("R25", node=escape_node, detail="a letter as the ESCAPE character of a LIKE pattern that is not "
                                                      "a constant (the pattern is compared in upper case here)")
        return exp.Escape(this=new, expression=escape_node.copy())
    if rc.postgres:
        return exp.Escape(this=new, expression=exp.Literal.string(""))
    return new


def t01_like(node, rc):
    """T01: T-SQL LIKE patterns (``[abc]``, ``[a-z]``, ``[^a]``, ``[%]``, ``[_]``, ``[[]``, ESCAPE) on targets whose
    LIKE has no sets: LIKE with ``ESCAPE '\\'`` or a regular expression (Oracle ``REGEXP_LIKE(x, '^..$', 'cn')``,
    PostgreSQL ``x ~ '^..$'``); with T02 case-insensitive. A run-time pattern stays a LIKE, or is a regular expression
    where the trailing blanks of the value do not count (``_run_time_regex``). R27, W05."""
    if _shim(node):
        return None
    like, escape_node = _like_parts(node)
    if like is None:
        return None
    subject = like.this
    escape = literal_text(escape_node) if escape_node is not None else None
    text = pattern_text(like.expression)
    mode = _mode([subject, like.expression], rc)
    kinds = [_kind(subject), _kind(like.expression)]
    if text is None or (escape_node is not None and (escape is None or len(escape) != 1)):
        blanks = mode is not None and _pads(subject, like.expression, escape_node) and _can_end_with_a_blank(subject) \
            and not _ends_with_any(like.expression)
        as_regex = blanks and escape_node is None and kinds[1] == "text" and _lob_type(like.expression, rc) is None
        rc.warn("W05", rule="T01", text=WARNING_VARIANTS["W05_column_blanks" if blanks and not as_regex else
                                                         "W05_column"])
        if as_regex:
            if mode == "ci":
                _record(rc)
            return set_type(_run_time_regex(like, mode == "ci", rc), "bit")
        if mode == "ci" and _text_operands(kinds):
            _record(rc)
            return _run_time_escape(_fold_like(like, escape_node, rc), like, escape_node, rc)
        return _run_time_escape(like.copy(), like, None, rc) if rc.postgres and escape_node is None else None
    try:
        tokens = like_tokens(text, escape)
    except BadPattern:
        rc.refuse("R27", node=node)
        return None
    if tokens is None:
        return set_type(_never_matches(subject, like, rc), "bit")
    if letter_ranges(tokens) and _linguistic_order([subject, like.expression], rc):
        return None
    if mode is None and _text_operands(kinds):
        _note_off(rc, "T01")
    if like_has_range(tokens):
        rc.warn("W05", rule="T01")
    ci = mode == "ci" and like_has_letters(tokens)
    pad = mode is not None and _pads(subject, like.expression, escape_node)
    if like_simple(tokens):
        last = tokens[-1] if tokens else None
        unchanged = like_text(tokens) == text and escape is None and "\\" not in text and not ci \
            and not (pad and (last is None or last[0] != "any")) and not (last is None and rc.oracle)
        if unchanged:
            return None
        new = _simple_like(subject, tokens, like, ci, pad, rc)
        if new is None:
            new = _regex_like(subject, tokens, like, ci, pad, rc)
    else:
        new = _regex_like(subject, tokens, like, ci, pad, rc)
    if new is None:
        return None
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
    new = _fold_like(like, escape_node, rc)
    new.meta["tsql_t02"] = True
    new = _run_time_escape(new, like, escape_node, rc)
    new.meta["tsql_t02"] = True
    _record(rc)
    return set_type(new, "bit")
