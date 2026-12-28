"""Literal rules of the T-SQL translator, except L01.

L01 (a string literal in a date context) is in ``tsql_dates.py``; L02 is not a translation rule. This module has:

* L03 ODBC escapes ``{d '..'}``, ``{ts '..'}``, ``{t '..'}`` (SQLGlot parses them as DATE('..') and friends, which
  both targets reject): Oracle ``DATE '..'``, ``TIMESTAMP '..'``, ``TRUNC(SYSDATE) + INTERVAL '..' HOUR TO SECOND``;
  PostgreSQL ``TIMESTAMP '.. 00:00:00'`` (SQL Server types ``{d}`` as datetime), ``TIMESTAMP '..'``, ``CURRENT_DATE +
  TIME '..'`` (SQL Server gives today's date).
* L04 ``N'..'``: PostgreSQL always drops the N (``N'ab '`` is bpchar there: trailing blanks vanish). Oracle drops it
  when every character fits the database character set (``Options.charset``, "unknown": ASCII only): an NVARCHAR2
  literal next to a VARCHAR2 or CHAR value in CASE, COALESCE or UNION raises ORA-12704 (measured on XE 18c). A text
  with a character that the character set, or the character set of a database link that the statement reads
  (WE8MSWIN1252 or WE8ISO8859P1: ASCII and U+00A0-U+00FF fit both), cannot store keeps its N and shows W28. The N
  also stays next to an NCHAR or NVARCHAR2 column of the catalogue in CASE, COALESCE or UNION (the VARCHAR2 literal
  raises ORA-12704 there), on every N'..' of a CASE, COALESCE or UNION when one of them keeps it, and when the user
  asks (``Options.nchar_keep``).
* L05 binary literals ``0x1F``: Oracle ``HEXTORAW('1F')``, PostgreSQL ``DECODE('1F', 'hex')``; ``0x`` is refused on
  Oracle (R14) and is ``DECODE('', 'hex')`` on PostgreSQL. ``CAST(0x.. AS <integer type>)`` is the integer that SQL
  Server reads (the rightmost bytes of the type size, two's complement; tinyint unsigned; ``0x`` is 0), and
  ``CAST(0x.. AS varchar(n))`` (nvarchar, char, nchar, CONVERT with style 0, 1 or 2) the text that it reads; another
  binary value converted to text is refused. Next to an integer in + - * / % it is that integer; any other arithmetic,
  and binary constants of one comparison that differ only in 0x00 bytes at the end, are refused.
* L06 ``''``: one decision table (``L06_TABLE``, read by ``l06_decide``) for every comparison of a value with ''
  (=, <>, <, <=, >, >=, IN and NOT IN, NULLIF, BETWEEN, LIKE, simple CASE, IS NULL, ISNULL / COALESCE of a typed
  value), by the class of the other side and the target; a combination that is not a row is refused. A blank constant
  in parentheses, CAST, TRIM, UPPER or LOWER is the ``''`` that it is (``l06_blank_operand``). Constants fold
  with the SQL Server rules (``'' = '   '`` TRUE, ``'PAID' <> ''`` TRUE, ``'' IS NULL`` FALSE, LEN of a blank text 0,
  a decimal constant is R25: Msg 8114), so the optional filter ``(@f = '' OR code = @f)`` and its variants are
  right; '' (and a blank-only text) against a value of a known type that is not text, also a NULL or a number
  constant of that type (a variable folded to 0 or to ``CAST(NULL AS int)``, ``CAST(NULL AS date)``, a number literal,
  a money literal ``$2.5``), is that type's value as SQL Server converts it (an integer, money or float 0, a date
  1900-01-01; a bit 0, but a bit column is refused on PostgreSQL where it is boolean, while a bit variable is an
  integer there; a decimal is R25: Msg 8114). ``CAST('' AS <type>)`` (also a blank-only text) is folded on both
  targets for the integer types, float, real, money, smallmoney, bit, date, datetime, datetime2 and smalldatetime
  (``l06_cast_blank``; decimal and numeric are R25, time is not folded); CONVERT without a style folds the same
  way; TRY_CAST and TRY_CONVERT without a style fold the same way and give NULL for decimal and numeric. A CONVERT or
  TRY_CONVERT with a style is not folded here.
  Oracle (stored and compared as NULL): the folds for DATALENGTH, CHARINDEX, TRIM, ASCII and
  UNICODE with a ``''`` argument; ``col = ''`` -> ``(LENGTH(col) > 0 AND RTRIM(col) IS NULL)``
  (three-valued logic), ``col <> ''`` -> ``NOT (..)``, ``ISNULL(x, '') = ''`` -> ``RTRIM(x) IS NULL``, ``col IN ('',
  ..)`` -> the blank test OR ``col IN (..)``, ``NULLIF(x, '')`` -> ``CASE WHEN <blank test> THEN NULL ELSE x END``,
  ``col LIKE ''`` -> the blank test (nvarchar: ``LENGTH(col) = 0``), another text expression is refused. Both
  targets: ``col > ''`` (and <, <=, >=, a BETWEEN bound) -> ``col op RPAD(' ', LENGTH(col))`` in binary order
  (PostgreSQL ``COLLATE "C"``: control characters sort below the blank, as on SQL Server). The PostgreSQL text cells
  of =, <>, IN, NULLIF and LIKE keep the comparison. A column form adds W01
  on Oracle (a column that is not a stored column, or of a table that is not in the schema, names that row
  difference); the null-safe, NULLIF and folded forms are exact and add none; any other ``''`` left adds W01
  (``l06_warn``, run by the pipeline at the end of P8; ``l06_settle``, after the write rules, withdraws that W01
  from a write in which no such ``''`` is left, because M02 wrote the value that SQL Server stores, and from a
  statement whose ``''`` are all inside text comparisons that T02 wrote for a value that is never NULL).

Every rule here has the ``tsql_base.Rule`` signature ``fn(node, rc) -> exp.Expr | None``.

Steps P2 to P15: see ``tsql.py``.
"""

import re
from decimal import Decimal, InvalidOperation

from sqlglot import exp

from . import tsql_names
from .tsql_base import (COMPARISONS, FLIPPED, INT_TYPES, L01_DUE, TEXT_TYPES, UNICODE_TYPES, USER_NODE,
                        WARNING_VARIANTS, Rule, _func, carry, is_assignment, literal_text, set_type, str_literal,
                        text_length, text_units, unparen)
from .tsql_base import owner_type as _type_of
from .tsql_nodes import cast_parts, fn, int_value, placed

DATE_TEXT = re.compile(r"\d{4}-\d{2}-\d{2}")
TIMESTAMP_TEXT = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?")
TIME_TEXT = re.compile(r"\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?")
HEX_TEXT = re.compile(r"[0-9A-Fa-f]*")


def typed_literal(kind, text, tsql_type=None):
    """A target typed literal (``DATE '2024-02-29'``, ``TIMESTAMP '..'``, ``TIME '..'``) as an ``exp.Var`` that the
    generators write as it is. ``text`` must already be a valid literal body (checked here)."""
    patterns = {"DATE": DATE_TEXT, "TIMESTAMP": TIMESTAMP_TEXT, "TIME": TIME_TEXT}
    if kind not in patterns or not patterns[kind].fullmatch(text):
        raise ValueError("not a %s literal: %r" % (kind, text))
    node = exp.Var(this="%s '%s'" % (kind, text.replace("T", " ")))
    node.meta["tsql_raw"] = True
    node.meta["tsql_typed_literal"] = kind
    if tsql_type:
        set_type(node, tsql_type)
    return node


def _target_sql(node):
    """Mark ``node`` (not its children) as target SQL that a rule made: the T rules leave it alone (``tsql_shim``,
    tsql_nodes._shim). Its operands keep their own marks, so the rename pass still writes the user's names."""
    node.meta["tsql_shim"] = True
    return node


# -- L03 ----------------------------------------------------------------------------------------------------------

def l03_odbc(node, rc):
    text = literal_text(node.this)
    if text is None or any(value is not None for key, value in node.args.items() if key != "this"):
        return None
    text = text.strip()
    if isinstance(node, exp.Date):
        if not DATE_TEXT.fullmatch(text):
            return None
        if rc.oracle:
            return typed_literal("DATE", text, "datetime")
        return typed_literal("TIMESTAMP", text + " 00:00:00", "datetime")
    if isinstance(node, exp.Timestamp):
        if not TIMESTAMP_TEXT.fullmatch(text):
            return None
        return typed_literal("TIMESTAMP", text, "datetime")
    if isinstance(node, exp.Time):
        if not TIME_TEXT.fullmatch(text):
            return None
        if rc.oracle:
            interval = exp.Var(this="INTERVAL '%s' HOUR TO SECOND" % (text if text.count(":") == 2 else text + ":00"))
            interval.meta["tsql_raw"] = True
            new = exp.Add(this=_func("TRUNC", exp.Var(this="SYSDATE")), expression=interval)
        else:
            new = exp.Add(this=exp.Var(this="CURRENT_DATE"), expression=typed_literal("TIME", text))
        return set_type(new, "datetime")
    return None


# -- L04 ----------------------------------------------------------------------------------------------------------

# Python codecs of the Oracle character sets of common Oracle databases and of the test engine
CHARSET_CODECS = {"AL32UTF8": "utf-8", "UTF8": "utf-8", "WE8MSWIN1252": "cp1252", "WE8ISO8859P1": "latin-1",
                  "WE8ISO8859P15": "iso8859_15", "US7ASCII": "ascii"}


def fits_charset(text, charset):
    """True when every character of ``text`` can be stored in the Oracle character set (an unknown character set:
    ASCII only, which every Oracle database character set holds)."""
    try:
        text.encode(CHARSET_CODECS.get((charset or "").upper(), "ascii"))
        return True
    except UnicodeEncodeError:
        return False


NATIONAL_TYPES = ("NVARCHAR2", "NCHAR", "NCLOB")


def _partners(node):
    """The values that share one result type with ``node`` on Oracle: the other results of its CASE, the other
    arguments of its COALESCE / ISNULL, and the values at its place in the other branches of its UNION."""
    up, parent = node, node.parent
    while isinstance(parent, exp.Paren):
        up, parent = parent, parent.parent
    case = None
    if isinstance(parent, exp.If) and up.arg_key == "true" and isinstance(parent.parent, exp.Case):
        case = parent.parent
    elif isinstance(parent, exp.Case) and up.arg_key == "default":
        case = parent
    if case is not None:
        return [i.args.get("true") for i in case.args.get("ifs") or ()] + [case.args.get("default")]
    if isinstance(parent, exp.Coalesce):
        return [parent.this] + list(parent.expressions or ())
    item = parent if isinstance(parent, exp.Alias) else up
    select = item.parent
    if not isinstance(select, exp.Select) or item.arg_key != "expressions":
        return []
    index = next((i for i, e in enumerate(select.expressions) if e is item), None)
    top = select.parent
    while isinstance(top, exp.Subquery) and not top.alias:
        top = top.parent
    if not isinstance(top, exp.SetOperation) or index is None:
        return []
    while isinstance(top.parent, exp.SetOperation):
        top = top.parent
    branches = []

    def collect(part):
        if isinstance(part, exp.SetOperation):
            collect(part.this)
            collect(part.expression)
        elif isinstance(part, exp.Subquery) and not part.alias:
            collect(part.this)
        elif isinstance(part, exp.Select):
            branches.append(part)
    collect(top)
    return [b.expressions[index] for b in branches if b is not select and index < len(b.expressions)]


def _nchar_partner(node, rc):
    """True when a CASE, COALESCE or UNION partner of ``node`` is an NCHAR / NVARCHAR2 column of the catalogue:
    a VARCHAR2 literal next to it raises ORA-12704 (measured on XE 18c), the N'..' literal runs."""
    for partner in _partners(node):
        if partner is None:
            continue
        partner = unparen(partner.this if isinstance(partner, exp.Alias) else partner)
        info = rc.column(partner)
        if info is not None and (info.target_type or "").upper().startswith(NATIONAL_TYPES):
            return True
    return False


def _misfits(text, rc):
    """The character sets (with their database) that cannot store ``text``: the home database (Options.charset) and,
    when the home character set is given, each database link of the statement. The character set of a link is not
    known: the translator assumes WE8MSWIN1252 or WE8ISO8859P1, so a link text fits when it is ASCII or
    U+00A0-U+00FF, the characters that both store (they differ in 0x80-0x9F: the euro sign, the typographic quotes)."""
    charset = rc.options.charset
    if charset is None:
        return []
    shown = "not known" if charset.upper() not in CHARSET_CODECS else charset
    out = [] if fits_charset(text, charset) else ["%s (home)" % shown]
    if not fits_links(text):
        out += ["not known (link %s)" % link for link in sorted(tsql_names.statement_links(rc.root, rc))]
    return out


def fits_links(text):
    """True when every character of ``text`` is stored the same in WE8MSWIN1252 and WE8ISO8859P1 (the character sets
    of common database links): ASCII and U+00A0-U+00FF."""
    return all(ord(ch) < 0x80 or 0xA0 <= ord(ch) <= 0xFF for ch in text)


def _national_partner_kept(node, rc):
    """True when another N'..' literal of the CASE, COALESCE or UNION of ``node`` keeps its N (a character that a
    character set cannot store): the N stays on every N'..' of that group, else Oracle raises ORA-12704 between
    the NVARCHAR2 and the VARCHAR2 literal."""
    for partner in _partners(node):
        partner = unparen(partner.this if isinstance(partner, exp.Alias) else partner) if partner is not None \
            else None
        if partner is not node and isinstance(partner, exp.National) and _misfits(partner.name, rc):
            return True
    return False


def l04_nchar(node, rc):
    if rc.oracle:
        misfits = _misfits(node.name, rc)
        if misfits:
            rc.warn("W28", rule="L04", charset=", ".join(misfits))
        if misfits or rc.options.nchar_keep or _nchar_partner(node, rc) or _national_partner_kept(node, rc):
            return None
    new = exp.Literal.string(node.name)
    new.meta["tsql_national"] = True
    if node.meta_get("nid") is not None:
        new.meta["nid"] = node.meta_get("nid")
    carry(node, new, (L01_DUE,))
    return set_type(new, _type_of(node).copy())


def fit_text(text, dtype, length):
    if not isinstance(length, int):
        return text
    unicode = dtype.this in UNICODE_TYPES
    if unicode:
        try:
            text = text.encode("utf-16-le", "surrogatepass")[:2 * length].decode("utf-16-le")
        except UnicodeDecodeError:
            return None
    else:
        text = text[:length]
    if dtype.this in (exp.DataType.Type.CHAR, exp.DataType.Type.NCHAR):
        text += " " * (length - (text_units(text) if unicode else len(text)))
    return text


def refuse_half_pair(text, dtype, node, rc):
    rc.refuse("R25", node=node, detail="the text '%s' as %s ends with one half of a surrogate pair, which a text of the "
              "target cannot hold" % (text[:40], dtype.sql(dialect="tsql").lower()))


def l04_unicode_cast(node, rc):
    value, dtype, _, style = cast_parts(node)
    literal = unparen(value) if dtype is not None and dtype.this in UNICODE_TYPES else None
    text = literal_text(literal)
    if text is None or text_units(text) == len(text) or (style is not None and int_value(style) is None):
        return None
    dtype = _type_of(node)
    fitted = fit_text(text, dtype, text_length(dtype))
    if fitted is None:
        refuse_half_pair(text, dtype, node, rc)
        return None
    if fitted == text and dtype.this == exp.DataType.Type.NVARCHAR:
        return None
    new = literal.copy()
    new.set("this", fitted)
    return set_type(new, dtype.copy())


LITERAL_BYTES = 4000


def _literal_codec(node, rc):
    return "utf-8" if isinstance(node, exp.National) \
        else CHARSET_CODECS.get((rc.options.charset or "").upper(), "utf-8")


def _literal_pieces(node, rc):
    """The text of ``node`` cut between characters into parts that one Oracle literal holds, N'..' also in UTF-16."""
    text, codec = literal_text(node), _literal_codec(node, rc)
    out, start, size = [], 0, 0
    for index, char in enumerate(text):
        width = len(char.encode(codec, "replace"))
        if isinstance(node, exp.National):
            width = max(width, len(char.encode("utf-16-le", "surrogatepass")))
        if size + width > LITERAL_BYTES:
            out.append(text[start:index])
            start, size = index, 0
        size += width
    return out + [text[start:]]


def _whole_value(node, rc):
    """True for a literal that is a whole item of a query that merges, compares and sorts nothing by it, or a whole
    value written to a column that is a CLOB or NCLOB on Oracle (or is not in the schema)."""
    item = node.parent if isinstance(node.parent, exp.Alias) else node
    parent = item.parent
    if isinstance(parent, exp.Select):
        return not isinstance(parent.parent, exp.SetOperation) and not _sorts_by(parent, item) and not any(
            parent.args.get(key) is not None for key in ("distinct", "group"))
    column = None
    if is_assignment(parent) and parent.expression is node:
        column = rc.column(parent.this)
    elif isinstance(parent, exp.Tuple) and isinstance(parent.parent, exp.Values) \
            and isinstance(parent.parent.parent, exp.Insert):
        target = parent.parent.parent.this
        names = target.expressions if isinstance(target, exp.Schema) else []
        table = rc.table(target.this if isinstance(target, exp.Schema) else target)
        index = next(i for i, value in enumerate(parent.expressions) if value is node)
        if table is not None and index < len(names):
            column = table.columns.get(names[index].name.lower())
    else:
        return False
    return column is None or (column.target_type or "").upper() in ("CLOB", "NCLOB")


def _sorts_by(select, item):
    order = select.args.get("order")
    for key in order.expressions if order is not None else ():
        value = key.this if isinstance(key, exp.Ordered) else key
        if isinstance(value, exp.Literal) and not value.is_string:
            if value.name == str(item.index + 1):
                return True
        elif any(column.name.lower() == item.alias.lower() for column in value.find_all(exp.Column) if not column.table):
            return True
    return False


def _literal_bytes(node, rc):
    text = literal_text(node)
    if text is None or len(text) * 4 <= LITERAL_BYTES:
        return 0
    return len(text.encode(_literal_codec(node, rc), "replace"))


def _same_place_rows(node):
    row = node.parent
    if not isinstance(row, exp.Tuple) or not isinstance(row.parent, exp.Values):
        return []
    index = next(i for i, value in enumerate(row.expressions) if value is node)
    return [other.expressions[index] for other in row.parent.expressions
            if other is not row and index < len(other.expressions)]


def l04_long_literal(node, rc):
    """L04 (Oracle, last): a text literal over 4,000 bytes (ORA-01704) as a whole value is ``TO_CLOB('..') ||
    TO_CLOB('..')``, and the values at its place in the other rows of the VALUES are CLOB too; in another place it is
    refused (R25)."""
    size = _literal_bytes(node, rc)
    if size <= LITERAL_BYTES:
        return None
    if not _whole_value(node, rc):
        rc.refuse("R25", node=placed(node), detail="a text literal of %d bytes: Oracle takes 4,000 bytes in one literal "
                  "(ORA-01704), and only a whole select item or a whole value of a CLOB column can be written in parts"
                  % size)
        return None
    national = isinstance(node, exp.National)
    call = "TO_NCLOB" if national else "TO_CLOB"
    dtype = _type_of(node) or exp.DataType.build("varchar(max)", dialect="tsql")
    for value in _same_place_rows(node):
        if _literal_bytes(value, rc) <= LITERAL_BYTES and not isinstance(value, (exp.Null, exp.DPipe)):
            value.replace(set_type(fn(call, value.copy()), dtype.copy()))
    parts = [fn(call, type(node)(**{**node.args, "this": piece})) for piece in _literal_pieces(node, rc)]
    chain = parts[0]
    for part in parts[1:]:
        chain = exp.DPipe(this=chain, expression=part)
    chain.meta["tsql_raw"] = True
    return set_type(chain, dtype.copy())


def code_page_misfits(text):
    """The characters of ``text`` that code page 1252 cannot hold (in order, each once)."""
    out = []
    for ch in text or "":
        try:
            ch.encode("cp1252")
        except UnicodeEncodeError:
            if ch not in out:
                out.append(ch)
    return out


def l04_code_page(node, rc):
    """L04: a varchar literal ('..', not N'..') of the user with a character outside code page 1252 is refused (R25).
    SQL Server reads the literal in the code page of the collation (SQL_Latin1_General_CP1_CI_AS: 1252) and converts
    such a character to a best-fit character or '?'; the targets keep the
    character. The text in N'..' is exact on both sides."""
    if not node.is_string or node.meta_get("tsql_national") or node.meta_get("nid") is None \
            or node.meta_get("tsql_rule_made"):
        return None
    refuse_code_page(node.name, node, rc)
    return None


def refuse_code_page(text, node, rc):
    misfits = code_page_misfits(text)
    if misfits:
        rc.refuse("R25", node=node, detail="the varchar literal '%s' has characters outside code page 1252 (%s): SQL "
                  "Server reads them as best-fit characters or '?'; write N'..'" % (
                      text[:40], ", ".join("U+%04X" % ord(ch) for ch in misfits[:4])))


# -- L05 ----------------------------------------------------------------------------------------------------------

# CAST(0x.. AS <integer type>): SQL Server reads the rightmost bytes of the type size, big-endian, two's complement
# (tinyint unsigned); a shorter value gets 0x00 bytes on its left (0xFF AS int is 255); 0x is 0 (measured on SQL Server
# 2022: 0x0102030405 AS INT = 33752069, 0xFFFF AS smallint = -1)
INT_BYTES = {exp.DataType.Type.TINYINT: (1, False), exp.DataType.Type.UTINYINT: (1, False),
             exp.DataType.Type.SMALLINT: (2, True), exp.DataType.Type.INT: (4, True),
             exp.DataType.Type.BIGINT: (8, True)}


def hex_text(node):
    """The hex digits of a binary literal (``0x`` alone: ''), or None."""
    if isinstance(node, exp.HexString):
        return node.name or "" if HEX_TEXT.fullmatch(node.name or "") else None
    if isinstance(node, exp.Column) and not node.table and isinstance(node.this, exp.Identifier) \
            and node.name in ("0x", "0X"):
        return ""
    return None


def _hex_bytes(text):
    """The bytes of the hex digits of a binary literal: SQL Server reads 0xABC as 0x0ABC."""
    return bytes.fromhex(text if len(text) % 2 == 0 else "0" + text)


HEX_VALUE = "tsql_hex"  # meta: the hex digits of a binary literal; rc.data: the statement has one
BINARY_TYPES = {exp.DataType.Type.VARBINARY, exp.DataType.Type.BINARY}


def _int_cast(node):
    """True when ``node`` is the value of a CAST / CONVERT that l05_hex_int or l05_hex_text reads whole."""
    value, dtype, _, style = cast_parts(node.parent)
    return value is node and dtype is not None and (dtype.this in INT_BYTES and style is None
                                                    or dtype.this in TEXT_TYPES)


def l05_hex_int(node, rc):
    """``CAST(0x.. AS <integer type>)`` (or CONVERT) -> the integer literal that SQL Server reads."""
    value, dtype, _, style = cast_parts(node)
    text = hex_text(value) if value is not None and dtype is not None and style is None else None
    if text is None or dtype.this not in INT_BYTES:
        return None
    return hex_integer(text, dtype)


def hex_integer(text, dtype):
    size, signed = INT_BYTES[dtype.this]
    value = int.from_bytes(_hex_bytes(text)[-size:].rjust(size, b"\x00"), "big", signed=signed)
    new = exp.Literal.number(abs(value))
    return set_type(exp.Neg(this=new) if value < 0 else new, dtype.copy())


def _bytes_text(data, unicode):
    """The text that SQL Server reads from the bytes (style 0): varchar code page 1252 (the default collation;
    0x81, 0x8D, 0x8F, 0x90 and 0x9D are U+0081 ..), nvarchar UTF-16LE (an odd last byte gets 0x00); None for a
    control character or a lone surrogate (the literal could not carry it)."""
    if unicode:
        if len(data) % 2:
            data = data + b"\x00"
        try:
            text = data.decode("utf-16-le")
        except UnicodeDecodeError:
            return None
    else:
        text = "".join(bytes([b]).decode("cp1252", errors="ignore") or chr(b) for b in data)
    if any(ord(ch) < 32 or 127 <= ord(ch) < 160 or 0xD800 <= ord(ch) < 0xE000 for ch in text):
        return None
    return text


def hex_as_text(value, dtype, default, rc, node, style=None):
    """The text that the binary literal ``value`` gives in the text type ``dtype`` (``default`` characters without a
    length), or None after the refusal of a control character or a half of a surrogate pair at ``node``."""
    data = _hex_bytes(hex_text(value))
    length = text_length(dtype) or default
    if style in ("1", "2"):
        text = ("0x" if style == "1" else "") + data.hex().upper()
    else:
        unicode = dtype.this in UNICODE_TYPES
        text = _bytes_text(data[:2 * length] if unicode and isinstance(length, int) else data, unicode)
        if text is None:
            rc.refuse("R25", node=node, detail="%s as text holds a control character%s" % (
                value.sql(dialect="tsql"), " or one half of a surrogate pair" if unicode else ""))
            return None
    return fit_text(text, dtype, length)


def l05_hex_text(node, rc):
    """``CAST(0x.. AS varchar(n))``, nvarchar, char, nchar, and ``CONVERT(type, 0x.. [, style])``: the text that SQL
    Server gives (measured on SQL Server 2022: 0x41 -> 'A', 0x80 -> the euro sign, 0x4100 as nvarchar -> 'A',
    varchar without a length keeps 30 bytes, char pads; style 1 '0x41', style 2 '41'). HEXTORAW and DECODE give the
    hex digits or the bytes instead. CAST to text (Msg 529), another style, a control character and any other
    binary value cast to text are refused (R25)."""
    value, dtype, _, style = cast_parts(node)
    if value is None or dtype is None or dtype.this not in TEXT_TYPES:
        return None
    if hex_text(value) is None:
        if _type_of(value) is not None and _type_of(value).this in BINARY_TYPES:
            rc.refuse("R25", node=node, detail="a binary value converted to text: SQL Server reads its bytes in the "
                                               "code page of the collation; write the text")
        return None
    style = None if style is None else style.name if isinstance(style, exp.Literal) else "?"
    if dtype.this == exp.DataType.Type.TEXT or style not in (None, "0", "1", "2"):
        rc.refuse("R25", node=node, detail="this binary to text conversion is not translated (SQL Server: %s)"
                  % ("Msg 529" if dtype.this == exp.DataType.Type.TEXT else "style %s" % style))
        return None
    text = hex_as_text(value, dtype, 30, rc, node, style)
    if text is None:
        return None
    if dtype.this in (exp.DataType.Type.NVARCHAR, exp.DataType.Type.NCHAR):
        national = exp.National(this=text)
        new = l04_nchar(national, rc) or national
    else:
        new = exp.Literal.string(text)
    return set_type(new, dtype.copy())


def _with_position(new, node):
    """``new``, made from the user's ``node``, with the position of ``node`` for the refusals of the later rules."""
    first = next((n for n in node.walk() if n.meta_get(USER_NODE) and n.meta_get("line") is not None), None)
    if first is not None:
        for key in (USER_NODE, "line", "col"):
            new.meta[key] = first.meta_get(key)
    return new


HEX_ARITHMETIC = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Neg)


def _hex_arithmetic(node, text, rc):
    """R25 for a binary literal as an operand of + - * / % whose other operand is no integer: SQL Server converts it to
    the type of the other operand, and + of two binary values joins them; the targets have no such operator for
    bytes."""
    operator = node.parent
    while isinstance(operator, exp.Paren):
        operator = operator.parent
    if not isinstance(operator, HEX_ARITHMETIC):
        return False
    rc.refuse("R25", node=node, detail="the binary literal %s in arithmetic: SQL Server converts it to the type of the "
              "other operand, or joins two binary values; CAST it to an integer type" % ("0x" + text)[:40])
    return True


def _integer_operand(node):
    """The integer type of the other operand of ``node`` in + - * / %, or None."""
    operator = node.parent
    while isinstance(operator, exp.Paren):
        node, operator = operator, operator.parent
    if not isinstance(operator, HEX_ARITHMETIC) or isinstance(operator, exp.Neg):
        return None
    dtype = _type_of(operator.expression if operator.this is node else operator.this)
    return dtype if dtype is not None and dtype.this in INT_BYTES else None


def l05_hex(node, rc):
    text = node.name or ""
    if not HEX_TEXT.fullmatch(text) or _int_cast(node):
        return None
    integer = _integer_operand(node)
    if integer is not None:
        return hex_integer(text, integer)
    if _hex_arithmetic(node, text, rc):
        return None
    text = _hex_bytes(text).hex().upper()
    if rc.oracle:
        if text == "":
            rc.refuse("R14", node=node)
            return None
        new = _func("HEXTORAW", exp.Literal.string(text))
    else:
        new = _func("DECODE", exp.Literal.string(text), exp.Literal.string("hex"))
    new.meta[HEX_VALUE] = text
    rc.data[HEX_VALUE] = True
    return set_type(_with_position(new, node), "varbinary(max)")


def l05_empty_hex(node, rc):
    """``0x`` alone: the T-SQL tokenizer reads it as a quoted name ``"0x"``."""
    if node.table or not isinstance(node.this, exp.Identifier) or node.name not in ("0x", "0X"):
        return None
    if _int_cast(node):
        return None  # l05_hex_int reads CAST(0x AS int) as 0
    if _hex_arithmetic(node, "", rc):
        return None
    if rc.oracle:
        rc.refuse("R14", node=node)
        return None
    return set_type(_func("DECODE", exp.Literal.string(""), exp.Literal.string("hex")), "varbinary(max)")


# -- L06 ----------------------------------------------------------------------------------------------------------

def _empty(node):
    return str_literal(node) and literal_text(node) == ""


def l06_fold(node, rc):
    """Calls with a '' literal argument on Oracle (the L06 list). S07 reads the '' pattern of REPLACE after it has
    tested the replacement for NULL."""
    if isinstance(node, exp.Length) and _empty(node.this):
        return set_type(exp.Literal.number(0), "int")
    if isinstance(node, exp.Anonymous) and (node.meta_get("tsql") or node.name.upper()) == "DATALENGTH" \
            and len(node.expressions) == 1 and _empty(node.expressions[0]):
        return set_type(exp.Literal.number(0), "int")
    if isinstance(node, exp.StrPosition) and _empty(node.args.get("substr")) and node.args.get("position") is None:
        subject = node.this
        return set_type(exp.Case(ifs=[exp.If(this=exp.Is(this=subject.copy(), expression=exp.Null()),
                                             true=exp.Null())], default=exp.Literal.number(0)), "int")
    if isinstance(node, exp.Replace) and _empty(node.args.get("expression")):
        _exact([node.args["expression"]])
        rc.applied("L06")
        return None
    if isinstance(node, exp.Trim) and _empty(node.args.get("expression")):
        return node.this.copy()
    if isinstance(node, (exp.Ascii, exp.Unicode)) and _empty(node.this):
        return set_type(exp.Cast(this=exp.Null(), to=exp.DataType.build("INT")), "int")
    return None


def l06_cast_blank(node, rc):
    """``CAST('' AS <type>)`` and a blank-only text (both targets; SQL Server 2022, measured): 0 for the integer types,
    float, real and bit (FALSE, a boolean, for bit on PostgreSQL), 0.0000 for money and smallmoney (the 4 decimals that
    SQL Server shows: PostgreSQL showed 0), 1900-01-01 for date, datetime, datetime2 and smalldatetime; decimal
    and numeric raise Msg 8114 (R25). Oracle reads '' as NULL and PostgreSQL raises an error for these casts.
    TRY_CAST and TRY_CONVERT (``exp.TryCast``, a subclass of ``exp.Cast``) give the same values where CAST folds, and
    NULL where CAST raises (decimal, numeric: ``CAST(NULL AS <type>)``; SQL Server 2022, measured)."""
    if isinstance(node, exp.Convert) and isinstance(node.this, exp.DataType) and node.args.get("style") is None:
        # CONVERT(type, '') and TRY_CONVERT(type, '') without a style read the text as CAST and TRY_CAST do
        node = (exp.TryCast if node.args.get("safe") else exp.Cast)(this=node.expression.copy(), to=node.this.copy())
    if not isinstance(node, exp.Cast) or not _blank(unparen(node.this)):
        return None
    dtype = node.to.copy()
    cls = TYPED_CLASSES.get(dtype.this)
    if cls == "decimal":
        if isinstance(node, exp.TryCast):
            rc.applied("L06")
            return set_type(exp.Cast(this=exp.Null(), to=dtype), dtype.copy())
        rc.refuse("R25", node=node, detail="%s, for CAST('' AS %s)" % (L06_REASONS["decimal"],
                                                                       dtype.sql(dialect="tsql").lower()))
        return None
    value = blank_value(dtype)
    if value is None:
        return None
    rc.applied("L06")
    if cls in ("date", "datetime"):
        return value
    if cls == "money":
        value = exp.Literal.number("0.0000")
    elif cls == "float":
        # a float 0 (PostgreSQL would divide an integer 0 as an integer)
        value = exp.Cast(this=value, to=exp.DataType.build("DOUBLE"))
    elif cls == "bit" and rc.postgres:
        value = exp.false()
    return set_type(value, dtype)


def _blank(node):
    """A string literal of blanks only: SQL Server compares it equal to ''."""
    text = literal_text(node)
    return text is not None and text.strip(" ") == ""


OPERAND_ARGUMENTS = (exp.Length, exp.StrPosition, exp.Replace, exp.Ascii, exp.Unicode, exp.Coalesce)


def _constant_text(node):
    """(text, True for N'..') of a text literal, also in parentheses, in CAST or CONVERT to a character type and in
    LTRIM, RTRIM, TRIM, UPPER and LOWER (these five for a blank text only), as SQL Server computes it, else None."""
    if isinstance(node, exp.Paren):
        return _constant_text(node.this)
    if literal_text(node) is not None:
        return literal_text(node), isinstance(node, exp.National) or bool(node.meta_get("tsql_national"))
    if isinstance(node, (exp.Upper, exp.Lower)) or (isinstance(node, exp.Trim) and node.args.get("expression") is None):
        found = _constant_text(node.this)
        if found is None or found[0].strip(" "):
            return None
        return ("", found[1]) if isinstance(node, exp.Trim) else found
    value, dtype, _, style = cast_parts(node)
    if value is None or dtype is None or style is not None or dtype.this not in TEXT_TYPES:
        return None
    found = _constant_text(value)
    if found is None:
        return None
    length = text_length(dtype) or 30
    text = found[0] if length == "max" else found[0][:length]
    if dtype.this in (exp.DataType.Type.CHAR, exp.DataType.Type.NCHAR):
        text = text.ljust(length)
    return text, dtype.this in UNICODE_TYPES


def _blank_value(node):
    found = _constant_text(node)
    return found is not None and not found[0].strip(" ")


def l06_blank_operand(node, rc):
    """A blank text constant that is not written as a literal (``('')``, a variable folded to it, ``LTRIM('')``,
    ``CAST('' AS varchar(10))``) is that literal, with the type of the constant, as an operand of a comparison, so that
    every entry point of the L06 table sees it. As an argument of a function or of ISNULL / COALESCE, which keeps its
    type, only the parentheses go."""
    parent = node.parent
    if isinstance(parent, exp.If):
        operand = node.arg_key == "this" and isinstance(parent.parent, exp.Case) and parent.parent.this is not None
    elif isinstance(parent, exp.In):
        operand = not isinstance(parent.parent, exp.Pivot)
    elif isinstance(parent, exp.Case):
        operand = node.arg_key == "this"
    else:
        operand = isinstance(parent, COMPARISONS + (exp.Nullif, exp.Between, exp.Is, exp.Like)) \
            and not is_assignment(parent)
    if not operand and not (isinstance(node, exp.Paren) and isinstance(parent, OPERAND_ARGUMENTS)):
        return None
    found = _constant_text(node if operand else unparen(node))
    if found is None or found[0].strip(" ") or (not operand and literal_text(unparen(node)) is None):
        return None
    text, national = found
    rc.applied("L06")
    new = _as_text(exp.Literal.string(text), _type_of(node),
                   "%s(%d)" % ("nvarchar" if national else "varchar", max(len(text), 1)))
    if national:
        new.meta["tsql_national"] = True
    return _with_position(new, node)


def _as_text(node, dtype, default=None):
    if dtype is not None and dtype.this in TEXT_TYPES:
        return set_type(node, dtype.copy())
    return node if default is None else set_type(node, default)


def _null_constant(node):
    """NULL or CAST(NULL AS ..): compared with '' it is UNKNOWN on SQL Server and on both targets."""
    node = unparen(node)
    return isinstance(node, exp.Null) or (isinstance(node, exp.Cast) and isinstance(unparen(node.this), exp.Null))


def _exact(empties):
    """Mark '' literals that keep the SQL Server result as they are (no W01 from l06_warn)."""
    for node in empties:
        if _empty(node):
            node.meta["tsql_l06_exact"] = True


# -- L06 constant folds (both targets) ----------------------------------------------------------------------------

def _truth(value):
    """TRUE or FALSE as a condition that both targets read (Oracle 19c SQL has no boolean literal)."""
    return set_type(exp.EQ(this=exp.Literal.number(1), expression=exp.Literal.number(1 if value else 0)), "bit")


def _holds(op, order):
    return {exp.EQ: order == 0, exp.NEQ: order != 0, exp.GT: order > 0, exp.GTE: order >= 0, exp.LT: order < 0,
            exp.LTE: order <= 0}[op]


def _number_constant(node):
    """(value, kind) of a number literal or its negation (kind "int", "decimal" or "float"), else None."""
    node = unparen(node)
    negative = isinstance(node, exp.Neg)
    node = unparen(node.this) if negative else node
    if not isinstance(node, exp.Literal) or node.is_string:
        return None
    text = node.name or ""
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    kind = "float" if re.search(r"[eE]", text) else ("decimal" if "." in text else "int")
    return (-value if negative else value), kind


def _blank_order(a, b):
    """-1, 0 or 1: the SQL Server order of two texts of which one is blank only. The shorter text is padded with
    blanks; a control character (below the space) sorts before the blank and any other character after it (measured
    on SQL Server 2022, SQL_Latin1_General_CP1_CI_AS: CHAR(1), 9, 10, 13 and 31 < '' < CHAR(33), 'a', CHAR(160))."""
    other = a if a.strip(" ") else b
    if not other.strip(" "):
        return 0
    order = -1 if ord(other.lstrip(" ")[0]) < 32 else 1
    return order if other is a else -order


# -- L06 on Oracle ------------------------------------------------------------------------------------------------

def _blank_subject(node):
    """(x, null_safe) of the side of ``.. = ''``: parentheses and the LTRIM, RTRIM, TRIM, UPPER and LOWER calls go
    (they keep NULL as NULL and a blank value blank), and so does ``REPLACE(x, ' ', '')`` (blank only exactly when x
    is); ``ISNULL(x, '')`` and ``COALESCE(x, '')`` make NULL compare as '' (null_safe)."""
    null_safe = False
    while True:
        if isinstance(node, exp.Paren):
            node = node.this
        elif isinstance(node, exp.Trim) and node.args.get("expression") is None:
            node = node.this
        elif isinstance(node, (exp.Upper, exp.Lower)):
            node = node.this
        elif isinstance(node, exp.Replace) and _blank(node.args.get("expression")) \
                and literal_text(node.args.get("expression")) != "" and _blank(node.args.get("replacement")):
            node = node.this
        elif isinstance(node, exp.Coalesce) and len(node.expressions) == 1 and _blank_value(node.expressions[0]):
            null_safe = True
            node = node.this
        else:
            return node, null_safe


def _blank_test(subject, null_safe):
    """The Oracle condition that is TRUE where SQL Server finds ``subject = ''``: TRUE for a blank value, FALSE for
    another value, and for NULL UNKNOWN (null_safe: TRUE). Oracle has no '' value: RTRIM of a blank value is NULL.
    In the null-safe test NULL and '' give the same result, so the subject is marked ``tsql_l06_blank_safe``: the W01
    of a string function that can return '' (tsql_strings.w01_text_data) does not apply to it."""
    if null_safe:
        safe = subject.copy()
        safe.meta["tsql_l06_blank_safe"] = True
        return exp.Is(this=_func("RTRIM", safe), expression=exp.Null())
    rtrim_null = exp.Is(this=_func("RTRIM", subject.copy()), expression=exp.Null())
    length = exp.GT(this=_func("LENGTH", subject.copy()), expression=exp.Literal.number(0))
    return exp.Paren(this=exp.and_(length, rtrim_null))


def _untyped_column(subject, rc):
    """True for a column that can be a stored column of a table that is not in the schema (W19): its qualifier is
    not a derived table or CTE, or (unqualified) its SELECT reads such a table."""
    if not isinstance(subject, exp.Column) or not rc.untyped_tables:
        return False
    root = rc.root if rc.root is not None else subject.root()
    derived = {s.alias_or_name.lower() for s in root.find_all(exp.Subquery) if s.alias} \
        | {c.alias_or_name.lower() for c in root.find_all(exp.CTE)}
    if subject.table:
        return subject.table.lower() not in derived
    select = subject.find_ancestor(exp.Select)
    if select is None:
        return True
    sources = []
    from_ = select.args.get("from_")
    if from_ is not None:
        sources.append(from_.this)
    sources += [j.this for j in select.args.get("joins") or ()]
    return any(isinstance(s, exp.Table) and s.name.lower() not in derived and rc.table(s) is None for s in sources)


def _warn_blank(subject, rc):
    if rc.column(subject) is not None:
        rc.warn("W01", rule="L06")
        return
    variant = "W01_untyped" if _untyped_column(subject, rc) else "W01_computed"
    rc.warn("W01", rule="L06", text=WARNING_VARIANTS[variant].format(column=subject.sql(dialect="tsql")))


def _typed_empty(dtype, node, rc):
    """'' converted to the non-text type of the other side, as SQL Server converts it (measured on SQL Server 2022):
    an integer, money, float or bit 0, a date 1900-01-01; another type is refused (decimal raises Msg 8114 on SQL
    Server; time, uniqueidentifier and the others are not proved)."""
    value = blank_value(dtype)
    if value is None:
        rc.refuse("R25", node=node, detail="'' with a %s value has no proved translation; use a value of that type"
                  % dtype.sql(dialect="tsql").lower())
        return None
    cls = TYPED_CLASSES[dtype.this]
    return value if cls in ("date", "datetime") else set_type(value, "int" if cls == "int" else dtype.copy())


def _typed_side(node):
    """The T-SQL type of ``node`` when it is known and not text, else None."""
    dtype = _type_of(node)
    return dtype if dtype is not None and dtype.this not in TEXT_TYPES else None


def _replace_typed(empties, dtype, node, rc):
    changed = False
    for empty in empties:
        value = _typed_empty(dtype, node, rc)
        if value is not None:
            value.meta["tsql_l06_typed"] = True  # the '' of SQL Server as a value of the type (for _l06_class)
            empty.replace(value)
            changed = True
    if changed:
        rc.applied("L06")


# -- L06 decision table (both targets) ----------------------------------------------------------------------------
#
# L06_TABLE[(side class, shape)] = {"oracle": form, "postgres": form}: the form of a comparison of a value with '',
# or a refusal ("R25", reason key). ``l06_decide`` is the one decision function; every comparison entry point
# (comparisons and ordering, IN lists, NULLIF, BETWEEN, LIKE, simple CASE, IS NULL, ISNULL / COALESCE) calls it. The
# folds of a constant argument (``l06_fold``, ``l06_len_blank``, ``l06_cast_blank``) are not comparisons and do not.
# A combination that is not a row is refused (fail closed). The side classes (``_l06_class``): NULL (untyped or
# text); a text constant (a text literal, a variable folded to one); a blank-keeping function of a constant
# (LTRIM(RTRIM(@f)) with @f = ''); a value of a known type that is not text, also a number literal, a money literal
# and a variable folded to a number or a typed NULL (SQL Server converts the '' to it: an integer, money, float or bit
# 0, a date 1900-01-01; decimal is Msg 8114; a blank-only text the same); ISNULL(x, '') / COALESCE(x, ''); a text
# column (nchar and nvarchar apart for LIKE); another text expression.
# PostgreSQL stores '' as a value: its text cells keep the comparison (the trailing blanks of SQL Server belong to
# T02) except the ordering forms (control characters sort below the blank on SQL Server: the C
# collation gives that order). tools/tsql_matrix_cases.py makes the cases of every row.
L06_REASONS = {
    "decimal": "SQL Server raises an error here (Msg 8114: error converting data type varchar to numeric)",
    "bit": "SQL Server reads '' as bit 0 here, but a bit column is boolean on PostgreSQL; write 0 or 1 in the "
           "comparison",
    "unproved": "'' with this value has no proved translation; write a value of that type",
    "expression": "Oracle stores '' as NULL, so this expression can be NULL where it is '' on SQL Server; compare a "
                  "column, or write ISNULL(expression, '') = ''",
    "like": "LIKE '' is translated for a text column only; write col = ''",
}
L06_SHAPES = ("eq", "neq", "order", "in", "nullif", "between", "like", "case", "is_null", "coalesce")
TYPED_CLASSES = {exp.DataType.Type.INT: "int", exp.DataType.Type.BIGINT: "int", exp.DataType.Type.SMALLINT: "int",
                 exp.DataType.Type.TINYINT: "int", exp.DataType.Type.UTINYINT: "int",
                 exp.DataType.Type.DECIMAL: "decimal", exp.DataType.Type.MONEY: "money",
                 exp.DataType.Type.SMALLMONEY: "money", exp.DataType.Type.FLOAT: "float",
                 exp.DataType.Type.DOUBLE: "float", exp.DataType.Type.BIT: "bit", exp.DataType.Type.BOOLEAN: "bit",
                 exp.DataType.Type.DATE: "date", exp.DataType.Type.DATETIME: "datetime",
                 exp.DataType.Type.DATETIME2: "datetime", exp.DataType.Type.SMALLDATETIME: "datetime"}


def blank_value(dtype):
    """The value that SQL Server gives '' in the type ``dtype``: 0 for a number or a bit, 1900-01-01 for a date type;
    None for a type that raises an error (decimal) or whose value is not proved."""
    cls = TYPED_CLASSES.get(dtype.this)
    if cls == "date":
        return typed_literal("DATE", "1900-01-01", "date")
    if cls == "datetime":
        return typed_literal("TIMESTAMP", "1900-01-01 00:00:00", "datetime")
    return exp.Literal.number(0) if cls in ("int", "money", "float", "bit") else None


def _l06_table():
    def both(form, pg=None):
        return {"oracle": form, "postgres": form if pg is None else pg}

    unproved, decimal, bit = ("R25", "unproved"), ("R25", "decimal"), ("R25", "bit")
    expression, like = ("R25", "expression"), ("R25", "like")
    table = {}
    for shape in L06_SHAPES:
        # an untyped or text NULL against '' is UNKNOWN on SQL Server and on both targets (NULLIF(NULL, '') is NULL);
        # a NULL of a known type that is not text is in the row of that type (ISNULL(CAST(NULL AS int), '') is 0)
        table[("null", shape)] = both("exact")
        # SQL Server converts the '' to the type of the other side (measured on SQL Server 2022): an integer, money
        # or float 0, a date 1900-01-01; a decimal raises Msg 8114; a bit is 0, but boolean on PostgreSQL
        for cls in ("int", "money", "float", "date", "datetime"):
            table[(cls, shape)] = both(like if shape == "like" else "typed_value")
        table[("bit", shape)] = both(like if shape == "like" else "typed_value", like if shape == "like" else bit)
        table[("decimal", shape)] = both(decimal)
        table[("other_typed", shape)] = both(unproved)
    for cls in ("null", "int", "money", "date", "datetime", "decimal", "float", "bit", "other_typed"):
        table[(cls, "is_null")] = both("value")  # x IS NULL holds no '' (only a blank constant is folded)
    for shape in ("eq", "neq", "order", "in", "nullif", "is_null"):
        table[("constant", shape)] = both("fold")
    table[("constant", "between")] = both("split")
    table[("constant", "case")] = both("searched")
    table[("constant", "like")] = both(unproved)
    for shape in L06_SHAPES:
        table[("constant_idiom", shape)] = both("fold_blankness" if shape in ("eq", "neq", "is_null") else unproved)
    for cls in ("null", "constant", "constant_idiom", "null_safe", "column", "ncolumn", "expression"):
        table[(cls, "coalesce")] = both("value")  # ISNULL(text, ''): the '' is a value (W01 on Oracle)
    # ISNULL(nvarchar column, ''): N'' on Oracle when the column is NVARCHAR2 or NCHAR there (COALESCE of NVARCHAR2
    # and VARCHAR2 raises ORA-12704); an nvarchar column that is VARCHAR2 on Oracle keeps ''
    table[("ncolumn", "coalesce")] = both("nvalue", "value")
    for cls in ("column", "ncolumn", "expression"):
        table[(cls, "is_null")] = both("value")  # x IS NULL holds no '' (only a blank constant is folded)
    table[("null_safe", "is_null")] = both("fold")  # ISNULL(x, '') IS NULL is FALSE on SQL Server
    for cls in ("null_safe", "column", "ncolumn", "expression"):
        text_ora = {"eq": "blank_test", "neq": "blank_test", "order": "rpad_order", "in": "in_split",
                    "nullif": "nullif_case", "between": "split", "case": "searched",
                    "like": "like_len0" if cls == "ncolumn" else "like_eq"}
        for shape, form in text_ora.items():
            pg = {"order": "rpad_order_c", "between": "split"}.get(shape, "pg_t02")
            if cls == "expression" and shape in ("eq", "neq", "order", "in", "between", "case"):
                form = expression
            if shape == "like" and cls in ("null_safe", "expression"):
                form = like
            table[(cls, shape)] = both(form, pg)
    return table


L06_TABLE = _l06_table()


def _l06_type(side):
    """The known type of the side that is not text, as SQL Server types it, or None. ISNULL(x, '') and COALESCE(x,
    '') have the type of x (ISNULL: the first argument; COALESCE: the type of higher precedence than varchar), also
    when x is a NULL or a constant of that type (the annotated type can be the target type of x)."""
    bare = unparen(side)
    kind = _user_number(bare)
    if kind is not None:
        return exp.DataType.build({"int": "INT", "decimal": "DECIMAL", "float": "FLOAT", "money": "MONEY"}[kind],
                                  dialect="tsql")
    if isinstance(bare, exp.Coalesce) and bare.expressions:
        first = _type_of(bare.this)
        # the other arguments: '', the '' that L06 typed, or a typed literal of the type of x that an earlier rule
        # wrote (L01 of the date rules converts the '' of ISNULL(@d, '') to DATE '1900-01-01' before L06 runs)
        if all(_blank(a) or a.meta_get("tsql_l06_typed") or _typed_literal_of(a, first) for a in bare.expressions) \
                and first is not None:
            return first if first.this not in TEXT_TYPES else None
    return _typed_side(side)


def _typed_literal_of(node, dtype):
    """True for a typed literal (DATE '..', TIMESTAMP '..', a typed number) of the type ``dtype``."""
    found = _type_of(node)
    return dtype is not None and found is not None and found.this == dtype.this \
        and bool(node.meta_get("tsql_typed_literal"))


def _user_number(bare):
    """The kind of a number literal of the user's text ("int", "decimal" or "float"), else None. SQL Server types it
    by its text (P7 types 2.5 and 2.5E0 alike): an exponent is float, a point or an integer out of the int range is
    numeric (decimal). A literal that a rule typed (a variable folded to its value) is not one."""
    number = _number_constant(bare)
    if number is None or bare.meta_get("tsql_type"):
        return None
    inner = unparen(bare.this) if isinstance(unparen(bare), exp.Neg) else unparen(bare)
    if inner.meta_get("tsql_money"):
        return "money"  # $2.5 (B08 marks it): '' is money 0 there
    value, kind = number
    return "decimal" if kind == "int" and not -2 ** 31 <= value < 2 ** 31 else kind


def _l06_class(side):
    """The class of the value that is compared with '' (the rows of L06_TABLE). The known type comes first: a NULL
    or a number constant of a known type that is not text (a variable folded to 0 or to CAST(NULL AS int), a number
    literal, CAST(NULL AS date)) is in the row of that type, as SQL Server converts the '' to it; "null" and
    "constant" are an untyped or text NULL and a text or untyped number constant."""
    bare = unparen(side)
    dtype = _l06_type(side)
    if dtype is not None:
        return TYPED_CLASSES.get(dtype.this, "other_typed")
    if _null_constant(bare):
        return "null"
    if literal_text(bare) is not None:
        return "constant"
    subject, null_safe = _blank_subject(side)
    if literal_text(unparen(subject)) is not None or (null_safe and _null_constant(subject)):
        return "constant_idiom"
    if _null_constant(subject):
        return "null"
    if null_safe:
        return "null_safe"
    if isinstance(subject, exp.Column):
        dtype = _type_of(subject)
        return "ncolumn" if dtype is not None and dtype.this in UNICODE_TYPES else "column"
    return "expression"


def _bit_as_integer(side):
    """True for a bit value that V01 writes as an integer (the 1 or 0 of a bit literal or variable, CAST(NULL AS INT),
    the bit CASE with THEN 1 / THEN 0, also in the inline view of a guarded value and inside ISNULL(x, '')); a bit
    column or query value is a boolean on PostgreSQL."""
    bare = unparen(side)
    if isinstance(bare, exp.Coalesce):
        bare = unparen(bare.this)
    if isinstance(bare, exp.Subquery) and isinstance(bare.this, exp.Select) and len(bare.this.expressions) == 1:
        return _bit_as_integer(bare.this.expressions[0].unalias())
    if _number_constant(bare) is not None:
        return True
    if isinstance(bare, exp.Cast) and isinstance(unparen(bare.this), exp.Null):
        return bare.to.this in INT_TYPES
    if isinstance(bare, exp.Case) and bare.this is None:
        values = [i.args.get("true") for i in bare.args.get("ifs") or ()] + [bare.args.get("default")]
        return all(v is None or isinstance(unparen(v), exp.Null) or _number_constant(v) is not None for v in values)
    return False


TYPED_SIDE_CLASSES = set(TYPED_CLASSES.values()) | {"other_typed"}


def _blanks_for(side, items):
    """The items that are '' for a comparison with ``side``: '' always; a blank-only text too when the side has a
    known type that is not text (SQL Server converts '  ' to that type as it converts '')."""
    if _l06_class(side) in TYPED_SIDE_CLASSES:
        return [i for i in items if i is not None and _blank(i)]
    return [i for i in items if i is not None and _empty(i)]


def l06_decide(side, shape, rc, node=None):
    """The one L06 decision: (side class, form) of the table cell, or a refusal (also for a combination that is not
    a row: fail closed)."""
    cls = _l06_class(side)
    cell = L06_TABLE.get((cls, shape))
    if cls == "bit" and rc.postgres and _bit_as_integer(side):
        cell = L06_TABLE.get(("int", shape))  # a bit variable is an INTEGER on PostgreSQL (V01), not a boolean
    if cell is None:
        rc.refuse("R25", node=node, detail="'' %s a %s value is not in the translation table"
                  % ({"eq": "=", "neq": "<>", "order": "ordered against", "in": "IN a list with",
                      "nullif": "in NULLIF with", "between": "as a BETWEEN bound of", "like": "as a LIKE pattern of",
                      "case": "in a simple CASE of", "is_null": "IS NULL as"}.get(shape, shape), cls))
        return cls, None
    form = cell[rc.target]
    if isinstance(form, tuple):
        if cls == "expression" or form[1] == "like":
            text = "'%s' compared with '' on %s: %s" % (side.sql(dialect="tsql")[:80], rc.target.capitalize(),
                                                       L06_REASONS[form[1]])
        elif form[1] == "decimal":
            text = "%s, for '' against %s" % (L06_REASONS["decimal"], side.sql(dialect="tsql")[:80])
        else:
            text = "%s (%s)" % (L06_REASONS[form[1]], side.sql(dialect="tsql")[:80])
        rc.refuse(form[0], node=node, detail=text)
        return cls, None
    return cls, form


def _shape_of(op):
    return "eq" if op is exp.EQ else "neq" if op is exp.NEQ else "order"


def _fold_compare(node, rc):
    """A comparison of two text constants with a blank-only text, folded with the SQL Server rules: ``'' = '   '``
    and ``'' = ''`` are TRUE and ``'PAID' <> ''`` is TRUE. Oracle reads '' as NULL (UNKNOWN), PostgreSQL compares ''
    and '   ' as different texts. A number constant is in its typed row (the blank text is its 0, or Msg 8114)."""
    left, right = unparen(node.this), unparen(node.expression)
    op = type(node)
    ltext, rtext = literal_text(left), literal_text(right)
    if ltext is None or rtext is None or not (_blank(left) or _blank(right)):
        return None
    rc.applied("L06")
    return _truth(_holds(op, _blank_order(ltext, rtext)))


def l06_compare(node, rc):
    """``x = ''``, ``<>``, ``<``, ``<=``, ``>``, ``>=`` (both targets) through l06_decide. A SET item of UPDATE or
    MERGE is a write of '' (W01), not a comparison."""
    if isinstance(node.parent, exp.Update) and node.arg_key == "expressions":
        return None
    left, right = node.this, node.expression
    if isinstance(left, (exp.Any, exp.All)) or isinstance(right, (exp.Any, exp.All)):
        return None
    lconst = literal_text(unparen(left)) is not None or _number_constant(left) is not None
    rconst = literal_text(unparen(right)) is not None or _number_constant(right) is not None
    if lconst and rconst:
        if not (_blank(unparen(left)) or _blank(unparen(right))):
            return None
        side, blank = (left, right) if _blank(unparen(right)) else (right, left)
        cls, form = l06_decide(side, _shape_of(type(node)), rc, node=node)
        if form == "typed_value":
            _replace_typed([unparen(blank)], _l06_type(side), node, rc)
            return None
        return _fold_compare(node, rc) if form == "fold" else None
    if _blanks_for(left, [right]) and not isinstance(left, exp.Literal):
        side, empty, op = left, right, type(node)
    elif _blanks_for(right, [left]) and not isinstance(right, exp.Literal):
        side, empty, op = right, left, FLIPPED[type(node)]
    else:
        return None
    cls, form = l06_decide(side, _shape_of(op), rc, node=node)
    return _apply_compare(form, node, side, empty, op, rc)


def _apply_compare(form, node, side, empty, op, rc):
    if form == "exact":
        _exact([empty])
        return None
    if form == "pg_t02":
        return None
    if form == "typed_value":
        _replace_typed([empty], _l06_type(side), node, rc)
        return None
    if form == "fold_blankness":
        subject, null_safe = _blank_subject(side)
        blank = _null_constant(subject) or _blank(unparen(subject))
        rc.applied("L06")
        return _truth(blank if op is exp.EQ else not blank)
    if form == "blank_test":
        subject, null_safe = _blank_subject(side)
        if not null_safe:
            _warn_blank(subject, rc)
        test = _blank_test(subject, null_safe)
        rc.applied("L06")
        return set_type(test if op is exp.EQ else exp.Not(this=test), "bit")
    if form in ("rpad_order", "rpad_order_c"):
        return _text_order(side, op, rc, collate_c=form == "rpad_order_c")
    return None


def _text_order(side, op, rc, collate_c=False):
    """``side < ''``, ``<=``, ``>``, ``>=`` (op with the text on the left). SQL Server compares the value with blanks
    of its own length (control characters sort below the blank, others above): ``x op RPAD(' ', LENGTH(x))`` in
    binary order (Oracle binary comparison; PostgreSQL ``COLLATE "C"``); NULL stays UNKNOWN. ``ISNULL(x, '')``: NULL
    is '' (equal), so ``x IS NULL OR ..`` for <= and >=, ``x IS NOT NULL AND ..`` for < and >."""
    subject, null_safe = _blank_subject(side) if rc.oracle else (side, False)
    if rc.postgres:
        inner, null_safe = _blank_subject(side)
        if null_safe:
            subject = inner
    # the form is target SQL (tsql_shim: the T rules of P4 leave it alone, so T02 does not fold the binary order into
    # its case-insensitive one); the blanks and the COLLATE "C" operand have the text type of the subject, so that M08
    # reads a text comparison in a write
    text_type = _type_of(subject)
    text_type = text_type.copy() if text_type is not None and text_type.this in TEXT_TYPES else "varchar(8000)"
    length = _target_sql(_func("LENGTH", subject.copy()))
    pad = _target_sql(set_type(_func("RPAD", exp.Literal.string(" "), length), text_type))
    left = subject.copy()
    if collate_c:
        left = _target_sql(set_type(exp.Collate(this=left, expression=exp.Identifier(this="C", quoted=True)),
                                    text_type.copy() if isinstance(text_type, exp.DataType) else text_type))
    new = _target_sql(op(this=left, expression=pad))
    if null_safe:
        if op in (exp.GTE, exp.LTE):
            new = exp.Paren(this=exp.or_(exp.Is(this=subject.copy(), expression=exp.Null()), new))
        else:
            new = exp.Paren(this=exp.and_(exp.Not(this=exp.Is(this=subject.copy(), expression=exp.Null())), new))
    elif rc.oracle:
        _warn_blank(subject, rc)
    rc.applied("L06")
    return set_type(new, "bit")


def l06_in(node, rc):
    """``x IN ('', ..)`` and ``x NOT IN ('', ..)`` (both targets) through l06_decide. Oracle: the list holds NULL
    there, so NOT IN finds no row: the blank test of x OR x IN (the other items); NOT stays outside."""
    items = node.expressions or []
    if not items or node.args.get("query") is not None:
        return None
    side = node.this
    cls = _l06_class(side)
    if cls == "constant":
        if not any(_blank(i) for i in items) and literal_text(unparen(side)) is None:
            return None
        if not any(_blank(i) for i in items) and (literal_text(unparen(side)) or "").strip(" "):
            return None
        l06_decide(side, "in", rc, node=node)
        return _in_constants(node, rc)
    blanks = _blanks_for(side, items)
    if not blanks:
        return None
    cls, form = l06_decide(side, "in", rc, node=node)
    if form == "exact":
        _exact(items)
        return None
    if form == "pg_t02" or form is None:
        return None
    if form == "typed_value":
        _replace_typed(blanks, _l06_type(side), node, rc)
        return None
    # in_split (Oracle)
    subject, null_safe = _blank_subject(side)
    if not null_safe:
        _warn_blank(subject, rc)
    test = _blank_test(subject, null_safe)
    others = [i.copy() for i in items if not _empty(i)]
    if others:
        rest = node.copy()
        rest.set("expressions", others)
        if null_safe:
            _exact(list(rest.find_all(exp.Literal)))  # the '' of ISNULL(x, '') in the copy keeps its result
            if all((literal_text(unparen(i)) or "").strip(" ") for i in others):
                # only non-blank texts are left: '' and NULL of the subject both miss them, so the copy of the subject
                # is blank-safe too (no W01 of a string function that can return '')
                inner, _ = _blank_subject(rest.this)
                inner.meta["tsql_l06_blank_safe"] = True
        test = exp.Paren(this=exp.or_(test, rest))
    rc.applied("L06")
    return set_type(test, "bit")


def _in_constants(node, rc):
    items = node.expressions or []
    subject = unparen(node.this)
    text = literal_text(subject)
    if text is None:
        return None
    blanks = [i for i in items if _blank(i)]
    if not text.strip(" "):
        values = [i for i in items if literal_text(i) is None]
        if values and not blanks:
            if rc.postgres:
                return None
            comparisons = [exp.EQ(this=subject.copy(), expression=value.copy()) for value in values]
            rc.applied("L06")
            return set_type(exp.Paren(this=exp.or_(*(l06_compare(c, rc) or c for c in comparisons))), "bit")
        rc.applied("L06")
        return _truth(bool(blanks))
    if not blanks:
        return None
    rc.applied("L06")
    others = [i.copy() for i in items if not _blank(i)]
    if not others:
        return _truth(False)
    new = node.copy()
    new.set("expressions", others)
    return new


def l06_nullif(node, rc):
    """``NULLIF(x, '')`` (both targets) through l06_decide. Oracle: NULLIF(x, NULL) is x there, so a blank value
    stays: ``CASE WHEN <blank test of x> THEN NULL ELSE x END`` (exact for any x: a value that is '' on SQL Server and
    NULL here gives NULL on both). A constant x is folded (SQL Server: a blank text gives NULL, of the type of x)."""
    empty = node.args.get("expression")
    x = node.this
    if not _blanks_for(x, [empty]):
        return None
    cls, form = l06_decide(x, "nullif", rc, node=node)
    if form == "exact":
        _exact([empty])
        return None
    if form in ("pg_t02", None):
        return None
    if form == "typed_value":
        _replace_typed([empty], _l06_type(x), node, rc)
        return None
    if form == "fold":
        rc.applied("L06")
        if not _blank(unparen(x)):
            return x.copy()
        dtype = _type_of(x)
        stored = exp.DataType.build("varchar(4000)", dialect="tsql") \
            if rc.oracle and text_length(dtype) == "max" else dtype.copy()
        return set_type(exp.Cast(this=exp.Null(), to=stored), dtype.copy())
    dtype = _type_of(x)
    new = exp.Case(ifs=[exp.If(this=_blank_test(x, False), true=exp.Null())], default=x.copy())
    rc.applied("L06")
    if dtype is not None:
        set_type(new, dtype.copy())
    return new


def l06_between(node, rc):
    """``x BETWEEN '' AND y`` (both targets) through l06_decide: the two comparisons ``(x >= '' AND x <= y)`` with
    the forms of l06_compare (Oracle: a NULL bound is never TRUE there; PostgreSQL: the ordering form)."""
    low, high = node.args.get("low"), node.args.get("high")
    blanks = _blanks_for(node.this, [low, high])
    if not blanks:
        return None
    cls, form = l06_decide(node.this, "between", rc, node=node)
    if form == "exact":
        _exact([b for b in (low, high) if _empty(b)])
        return None
    if form is None:
        return None
    if form == "typed_value":
        _replace_typed(blanks, _l06_type(node.this), node, rc)
        return None
    parts = []
    for op, bound in ((exp.GTE, low), (exp.LTE, high)):
        cmp = op(this=node.this.copy(), expression=bound.copy())
        parts.append(l06_compare(cmp, rc) or cmp)  # a constant side folds both parts
    rc.applied("L06")
    new = exp.Paren(this=exp.and_(*parts))
    if node.args.get("symmetric"):
        return None
    return set_type(new, "bit")


def l06_like(node, rc):
    """``col LIKE ''`` and ``col NOT LIKE ''`` (both targets, also with ESCAPE) through l06_decide. SQL Server
    ignores the trailing blanks of a varchar value here (as ``col = ''``) but not of an nvarchar value (only an empty
    value matches, and Oracle has none: ``LENGTH(col) = 0`` keeps NULL as UNKNOWN)."""
    if isinstance(node, exp.Like) and isinstance(node.parent, exp.Escape):
        return None  # the Escape node is the comparison
    like = node.this if isinstance(node, exp.Escape) else node
    if not isinstance(like, exp.Like) or not _empty(like.expression):
        return None
    subject = unparen(like.this)
    cls, form = l06_decide(subject, "like", rc, node=like)
    if form == "exact":
        _exact([like.expression])
        return None
    if form in ("pg_t02", None):
        return None
    if form == "typed_value":
        return None
    _warn_blank(subject, rc)
    if form == "like_len0":
        new = exp.EQ(this=_func("LENGTH", subject.copy()), expression=exp.Literal.number(0))
    else:
        new = _blank_test(subject, False)
    if like.args.get("negate"):  # x NOT LIKE ''
        new = exp.Not(this=new)
    rc.applied("L06")
    return set_type(new, "bit")


def l06_simple_case(node, rc):
    """``CASE x WHEN '' THEN ..`` (both targets) through l06_decide: the searched form ``CASE WHEN x = '' THEN ..``
    with each WHEN an equality and the '' ones through l06_compare (a typed x reads '' as its type's value)."""
    subject = node.this
    ifs = node.args.get("ifs") or []
    if subject is None:
        return None
    blanks = _blanks_for(subject, [item.this for item in ifs])
    if not blanks:
        return None
    cls, form = l06_decide(subject, "case", rc, node=node)
    if form == "exact":
        _exact([item.this for item in ifs if _empty(item.this)])
        return None
    if form is None:
        return None
    if form == "typed_value":
        _replace_typed(blanks, _l06_type(subject), node, rc)
        return None
    new_ifs = []
    for item in ifs:
        cond = exp.EQ(this=subject.copy(), expression=item.this.copy())
        if _empty(item.this):
            cond = l06_compare(cond, rc) or cond
        new_ifs.append(exp.If(this=cond, true=item.args["true"].copy()))
    default = node.args.get("default")
    new = exp.Case(ifs=new_ifs, default=default.copy() if default is not None else None)
    if node.type is not None:
        new.type = node.type.copy()
    rc.applied("L06")
    return new


def l06_is_null(node, rc):
    """``'' IS NULL`` (a variable folded to '', also inside LTRIM, RTRIM, ISNULL ..) through l06_decide: FALSE on
    SQL Server (Oracle reads '' as NULL: TRUE there). The optional filter ``(@f IS NULL OR code = @f)``."""
    if not isinstance(node.expression, exp.Null):
        return None
    side = node.this
    bare = unparen(side)
    subject, null_safe = _blank_subject(side)
    if not (_blank(bare) or null_safe or (literal_text(unparen(subject)) is not None
                                          and _blank(unparen(subject)))):
        return None
    cls, form = l06_decide(side, "is_null", rc, node=node)
    if form not in ("fold", "fold_blankness"):
        return None
    rc.applied("L06")
    return _truth(False)


def l06_len_blank(node, rc):
    """``LEN(<blank text constant>)`` is 0 on SQL Server (LEN ignores trailing blanks): LEN(@f) with @f = '' or
    '   ' (the optional filter ``LEN(@f) = 0``); Oracle reads '' as NULL, PostgreSQL counts the blanks."""
    subject = node.this
    if isinstance(subject, exp.Cast) and subject.to.this == exp.DataType.Type.TEXT:
        subject = subject.this
    if not _blank(unparen(subject)):
        return None
    rc.applied("L06")
    return set_type(exp.Literal.number(0), "int")


def l06_typed_coalesce(node, rc):
    """``ISNULL(x, '')`` / ``COALESCE(x, '', ..)`` of a first argument of a known type that is not text (both
    targets) through l06_decide: SQL Server converts the '' to that type (an integer 0, a date 1900-01-01); Oracle
    reads '' as NULL and PostgreSQL raises an error. A text first argument keeps the '' (a value: W01 on Oracle)."""
    blanks = [a for a in node.expressions or () if _blank(a)]
    if not blanks:
        return None
    cls, form = l06_decide(node.this, "coalesce", rc, node=node)
    if form == "typed_value":
        _replace_typed(blanks, _l06_type(node.this), node, rc)
    info = rc.column(unparen(node.this))
    if form == "nvalue" and info is not None and (info.target_type or "").upper().startswith(NATIONAL_TYPES):
        for blank in blanks:
            national = exp.National(this=literal_text(blank))
            national.meta["tsql_raw"] = True
            blank.replace(set_type(national, "nvarchar(1)"))
        rc.applied("L06")
    return None


ENDS_BLANK = "tsql_l06_ends_blank"


def _ends_blank(node):
    node = unparen(node)
    found = _constant_text(node)
    return bool(node.meta_get(ENDS_BLANK)) or found is not None and found[0] == ""


def l06_coalesce_blank(node, rc):
    """``ISNULL(x, ..)`` / ``COALESCE(x, ..)`` of texts with a '' literal argument (Oracle): SQL Server stops at the ''
    (a value, not NULL) and Oracle reads it as NULL and goes on.
    The arguments after the first '' go (also after a CAST of '', and after an ISNULL or COALESCE that ends with ''),
    and a '' first argument is the result itself: the '' then shows as NULL, the W01 difference that l06_warn declares.
    Only when every argument is a text or NULL: with a number argument SQL Server converts the '' to that type
    (``l06_typed_coalesce``, X14)."""
    args = [node.this] + list(node.expressions)
    if not all(str_literal(a) or isinstance(a, exp.Null) or (_type_of(a) is not None and _type_of(a).this
                                                                 in TEXT_TYPES) for a in args):
        return None
    first = next((i for i, a in enumerate(args) if _ends_blank(a)), None)
    if first is None:
        return None
    if first < len(args) - 1:
        rc.applied("L06")
        dtype = _type_of(node)
        if first == 0:
            return _as_text(args[0].copy(), dtype)
        node.set("expressions", [a.copy() for a in args[1:first + 1]])
        _as_text(node, dtype)
    node.meta[ENDS_BLANK] = True
    return None


L06_LITERAL_CAUSE = "a '' literal"
L06_EXACT_BLANKS = "tsql_l06_exact_blanks"  # rc.data: a text rule reads a '' literal as SQL Server does


def l06_warn(root, rc):
    """W01 when a '' literal is left on Oracle (select list, ISNULL(x, ''), CASE, a write of ''); a '' that keeps the
    SQL Server result (NULL = '') does not count. Each such literal is marked, and the W01 has its own cause, so that
    l06_settle can withdraw it when a write rule (M02) has written the value that SQL Server stores instead."""
    if not (rc.oracle and rc.enabled("L06")):
        return
    left = [n for n in root.find_all(exp.Literal, exp.National) if _empty(n) and not n.meta_get("tsql_l06_exact")]
    for node in left:
        node.meta["tsql_l06_w01"] = True
    if left:
        rc.warn("W01", rule="L06", cause=L06_LITERAL_CAUSE)


def l06_settle(root, rc):
    """After the write rules: a write in which no marked '' literal is left (M02 wrote 0 or 1900-01-01 for a '' into a
    typed column that is not text, as SQL Server stores it) does not keep the W01 of l06_warn, nor does a statement
    whose '' literals a text rule reads as SQL Server does (``ISNULL(x, '') <> 'a'``: ``L06_EXACT_BLANKS``); a W01 of
    another cause (the L06 column form of col = '', a text function, a query rule) stays."""
    if not rc.oracle or "W01" not in rc.notes or not (rc.write or rc.data.get(L06_EXACT_BLANKS)):
        return
    if any(_empty(n) and n.meta_get("tsql_l06_w01") and not n.meta_get("tsql_l06_exact")
           for n in root.find_all(exp.Literal, exp.National)):
        return
    rc.drop_cause("W01", L06_LITERAL_CAUSE)


LITERAL_RULES = [
    Rule("L03", l03_odbc, nodes=(exp.Date, exp.Timestamp, exp.Time), name="ODBC date escapes"),
    Rule("L04", l04_nchar, nodes=(exp.National,), name="N'..' literals"),
    Rule("L04", l04_code_page, nodes=(exp.Literal,), name="varchar literals in code page 1252"),
    Rule("L04", l04_unicode_cast, nodes=(exp.Cast, exp.Convert), name="N'..' literals"),
    Rule("L05", l05_hex, nodes=(exp.HexString,), name="binary literals"),
    Rule("L05", l05_empty_hex, nodes=(exp.Column,), name="binary literals"),
    Rule("L05", l05_hex_int, nodes=(exp.Cast, exp.Convert), name="binary literals"),
    Rule("L05", l05_hex_text, nodes=(exp.Cast, exp.Convert), name="binary literals"),
    Rule("L06", l06_blank_operand, nodes=(exp.Paren, exp.Cast, exp.Convert, exp.Trim, exp.Upper, exp.Lower),
         name="'' as SQL Server reads it"),
    Rule("L06", l06_fold, nodes=(exp.Length, exp.Anonymous, exp.StrPosition, exp.Replace, exp.Trim, exp.Ascii,
                                 exp.Unicode), targets=("oracle",), name="'' on Oracle"),
    Rule("L06", l06_cast_blank, nodes=(exp.Cast, exp.Convert), name="'' as SQL Server reads it"),
    # the L06 decision table: every comparison entry point calls l06_decide (l06_len_blank and l06_cast_blank fold
    # a constant argument)
    Rule("L06", l06_len_blank, nodes=(exp.Length,), name="'' as SQL Server reads it"),
    Rule("L06", l06_typed_coalesce, nodes=(exp.Coalesce,), name="'' as SQL Server reads it"),
    Rule("L06", l06_coalesce_blank, nodes=(exp.Coalesce,), targets=("oracle",), name="'' on Oracle"),
    Rule("L06", l06_compare, nodes=COMPARISONS, name="'' as SQL Server reads it"),
    Rule("L06", l06_in, nodes=(exp.In,), name="'' as SQL Server reads it"),
    Rule("L06", l06_nullif, nodes=(exp.Nullif,), name="'' as SQL Server reads it"),
    Rule("L06", l06_between, nodes=(exp.Between,), name="'' as SQL Server reads it"),
    Rule("L06", l06_like, nodes=(exp.Like, exp.Escape), name="'' as SQL Server reads it"),
    Rule("L06", l06_simple_case, nodes=(exp.Case,), name="'' as SQL Server reads it"),
    Rule("L06", l06_is_null, nodes=(exp.Is,), name="'' as SQL Server reads it"),
]
