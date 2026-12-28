import collections
import json
import re

from sqlglot import exp
from sqlglot.dialects.dialect import groupconcat_sql
from sqlglot.tokens import TokenType

from . import tsql_binding, tsql_collation, tsql_dialects
from .tsql_base import (CASTS, COMPARISONS, FLOAT_TYPES, REFUSAL_VARIANTS, T, TEXT_TYPES, Kept, build_type,
                        dtype_text, fraction_digits, is_assignment, is_parser_text_cast, is_real, literal_text,
                        set_type, text_length, text_units, tsql_name, user_function)
from .tsql_binding import merges_rows
from .tsql_casts import _text_target
from .tsql_collation import (COLLATION_STOPS, CONFLICT, LOB_CALLS, _holds_text, _lob_type, _set_item, _value_parts,
                             early_collation)
from .tsql_like import (REGEX_META, BadPattern, holds_all_letters, letter_ranges, like_tokens, pattern_text,
                        runtime_escape, set_regex)
from .tsql_literals import NATIONAL_TYPES, l04_nchar
from .tsql_names import free_ident
from .tsql_nodes import (LATIN1_LETTERS, _result_branches, any_of, case, cast_parts, compare, dpipe, dual, fn,
                         folded_number, has_letters, ident, is_literal, is_null, keep_place, level, lit, literal_int,
                         made, not_null, null_literal, num, number_value, oracle_lob_of_null, own, own_aggregates,
                         own_parts, paren, substr, typed_null, unwrap_text_cast, upper_of, w01, wrap_in_place)
from .tsql_numbers import ORACLE_TEXT_BYTES, lob_text, raise_argument, raise_overflow
from .tsql_outputs import _source_output_items
from .tsql_text import _binary_text, _postgres_char_padded, concat_cut, explicit_ps, text_arg, to_text
from .tsql_types import (SPLIT_TYPES, _concat_type, column_info, derived_column_type, is_clob, kind, kind_of,
                         max_input, ps_of, result_text_type, result_text_width, split_output_type, sql_type, text_size,
                         unicode_text)

# S02: storage size of the fixed-size types
DATALENGTH_FIXED = {T.INT: 4, T.BIGINT: 8, T.SMALLINT: 2, T.TINYINT: 1, T.UTINYINT: 1, T.BIT: 1, T.BOOLEAN: 1,
                    T.MONEY: 8, T.SMALLMONEY: 4, T.DATETIME: 8, T.SMALLDATETIME: 4, T.DATE: 3, T.UUID: 16}
# S18: code page 1252 bytes 0x80-0x9F (the other bytes are Latin-1)
CP1252 = {}
for _byte in range(0x80, 0xA0):
    try:
        CP1252[ord(bytes([_byte]).decode("cp1252"))] = _byte
    except UnicodeDecodeError:
        pass
NUMERIC_KINDS = ("bit", "int", "decimal", "money", "float")
NOT_NUMBER_KINDS = ("date", "time", "uuid", "other")
NOT_TEXT_KINDS = NUMERIC_KINDS + NOT_NUMBER_KINDS
SOUNDEX_FROM = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
SOUNDEX_TO = "01230120022455012623010202"
# S15: QUOTENAME quote characters -> (left, right)
QUOTE_PAIRS = {"[": ("[", "]"), "]": ("[", "]"), "'": ("'", "'"), '"': ('"', '"'), "(": ("(", ")"), ")": ("(", ")"),
               "<": ("<", ">"), ">": ("<", ">"), "{": ("{", "}"), "}": ("{", "}"), "`": ("`", "`")}


def written_name(node):
    written = tsql_dialects.written_names(node)
    return written[0][1] if written else tsql_name(node) or type(node).__name__.upper()


def value_kind(node):
    """``kind_of``, but the declared type decides for a text literal: a time value is a text literal on Oracle."""
    return kind(sql_type(node)) or kind_of(node)


def refuse_kinds(node, kinds, args, rc):
    """R25 for an argument ``{place: value}`` of the function ``node`` whose ``value_kind`` is in ``kinds``: SQL Server
    raises Msg 8116 for it, or its result is not recorded. True when it refused."""
    for place, value in args.items():
        if value is not None and value_kind(value) in kinds:
            rc.refuse("R25", node=node, detail="%s as %s of %s; CONVERT it to varchar" % (
                dtype_text(sql_type(value)), place, written_name(node)))
            return True
    return False


def re_escape(text):
    return "".join("\\" + c if c in REGEX_META else c for c in text)


# -- S01 LEN, S02 DATALENGTH -----------------------------------------------------------------------------------------

def count_value(new, node, rule, rc, strict=None):
    """The number ``new`` in place of LEN, DATALENGTH, CHARINDEX or PATINDEX ``node``, with the type of the function:
    int, or bigint for a max text, where PostgreSQL gets a CAST (its LENGTH and POSITION are integers)."""
    if getattr(sql_type(node), "this", None) != T.BIGINT:
        return own(new, rule, "int", strict=strict)
    if rc.postgres:
        new = exp.Cast(this=new, to=exp.DataType.build("BIGINT", dialect="postgres"))
    return own(new, rule, "bigint", strict=strict)


TEXT_OF_JSONB = ("%s of the jsonb column %s: PostgreSQL reads the JSON object there, and SQL Server the text; a "
                 "translated or company column of Odoo needs the Odoo profile")


def refuse_jsonb(node, values, rc):
    for value in values if rc.postgres else ():
        info = rc.column(value) if isinstance(value, exp.Column) else None
        if info is not None and info.jsonb_kind is not None:
            rc.refuse("R25", node=node, detail=TEXT_OF_JSONB % (written_name(node), value.name))
            return True
    return False


def s01_len(node, rc):
    """S01: LEN(x) ignores trailing spaces (SQLGlot writes LENGTH(CAST(x AS CLOB)): ORA-00932). Oracle ``CASE WHEN x
    IS NULL THEN NULL ELSE NVL(LENGTH(RTRIM(x, ' ')), 0) END`` (also for a CLOB), PostgreSQL
    ``LENGTH(RTRIM(CAST(x AS TEXT), ' '))``; a non-text x through X10. Literals fold (``LEN('abc  ')`` = 3, ``LEN('')``
    = 0, ``LEN(NULL)`` is NULL). A Unicode text counts its UTF-16 units (``utf16_units``), under a collation with
    supplementary characters (``pairs_are_characters``) its code points."""
    if made(node):
        return None
    arg = unwrap_text_cast(node.this)
    if null_literal(arg):
        return typed_null(rc, "int")
    if refuse_jsonb(node, [arg], rc):
        return None
    text = literal_text(arg)
    if text is not None:
        kept = text.rstrip(" ")
        return own(num(len(kept.encode("utf-16-le")) // 2 if unicode_text(arg) else len(kept)), "S01", "int")
    if kind_of(arg) == "int" and literal_int(arg) is not None:
        return own(num(len(str(literal_int(arg)))), "S01", "int")
    unicode = unicode_text(arg)
    in_units = unicode and not pairs_are_characters(arg, rc)
    arg = text_arg(arg, rc, "S01")
    if rc.oracle:
        if arg.meta_get(LOB_RESULT):
            arg = arg.expressions[0]
        trimmed = fn("RTRIM", arg.copy(), lit(" "))
        length = utf16_units(trimmed, rc) if in_units else \
            fn("LENGTH4" if unicode and _lob_type(trimmed, rc) is None else "LENGTH", trimmed)
        new = case([(is_null(arg), exp.Null())], fn("NVL", length, num(0)))
    else:
        trimmed = fn("RTRIM", exp.Cast(this=arg, to=exp.DataType.build("TEXT", dialect="postgres")), lit(" "))
        new = paren(utf16_units(trimmed, rc)) if in_units else fn("LENGTH", trimmed)
    return count_value(new, node, "S01", rc, strict=True)


PAIR_COLLATIONS = re.compile(r"_SC(_|$)|_140_(?!BIN)", re.IGNORECASE)
UTF8_COLLATIONS = re.compile(r"_UTF8$", re.IGNORECASE)


def pairs_are_characters(node, rc):
    """True when the text ``node`` has a collation with supplementary characters (``_SC``, or a linguistic one of
    version 140), under which SQL Server reads a surrogate pair as one character. A COLLATE inside ``node`` decides,
    else the outputs that its columns read, each one time."""
    return _reads_collation(node, PAIR_COLLATIONS, rc)


def _reads_collation(node, names, rc):
    if names not in rc.data:
        rc.data[names] = any(names.search(c.expression.name) for c in node.root().find_all(exp.Collate))
    if not rc.data[names]:
        return False
    read, values = set(), [node]
    while values:
        collation, sources = _written_collation(values.pop())
        if collation is not None:
            if names.search(collation):
                return True
            continue
        for source in sources:
            key, items = (id(source), _source_values(source, rc)) if isinstance(source, exp.Subquery) \
                else _column_items(source, rc)
            if key not in read:
                read.add(key)
                values.extend(items or ())
    return False


def _written_collation(value):
    sources, parts = [], collections.deque([value])
    while parts:
        part = parts.popleft()
        if isinstance(part, exp.Collate):
            return part.expression.name, []
        dtype = sql_type(part)
        if isinstance(part, COLLATION_STOPS) or (dtype is not None and dtype.this not in TEXT_TYPES):
            continue
        if isinstance(part, (exp.Column, exp.Subquery)):
            sources.append(part)
        else:
            parts.extend(_value_parts(part))
    return None, sources


def _column_items(column, rc):
    origin = tsql_binding.origin_behind_stars(tsql_binding.binding_of(column, rc), rc)
    return (origin.identity, _source_output_items(origin)) if origin is not None else (None, None)


CHAR_TYPES = ("VARCHAR2", "VARCHAR", "CHAR", "CLOB")
CHARSET_KEEPING = ("UPPER", "LOWER", "TRIM", "LTRIM", "RTRIM", "SUBSTR", "SUBSTRING", "REPLACE",
                   "REGEXP_REPLACE", "LPAD", "RPAD", "NVL", "MIN", "MAX", "LAG", "LEAD", "FIRST_VALUE", "LAST_VALUE")


def _source_values(node, rc):
    if isinstance(node, exp.Subquery):
        rows = _set_columns(node)
        return [row[0].unalias() for row in rows] if rows and all(len(row) == 1 for row in rows) else None
    binding = tsql_binding.resolve(node, rc, keys=False)
    return _source_output_items(binding.origin) if binding is not None else None


def _oracle_charset(node, rc, known=None):
    """The character set of an Oracle text value of the final tree: "N" (NVARCHAR2, NCHAR, NCLOB: a catalogue
    column of such a type, a CAST to it, TO_NCHAR, NCHR, an N'' literal), "C" (VARCHAR2, CHAR, CLOB, a text literal,
    TO_CHAR), or None (not a text, a NULL, or not known). A derived column and a scalar subquery have the one of their
    source items (``_source_values``), "N" when a branch has it. Each value is read one time; ``known`` keeps the sets
    of the values that a caller asked for, until it changes a value."""
    known = {} if known is None else known
    found, read, stack = set(), {}, [node]
    while stack and "N" not in found:
        value = stack.pop()
        if id(value) in read:
            continue
        read[id(value)] = value
        charset = known[id(value)] if id(value) in known else _value_charset(value, rc)
        if isinstance(charset, list):
            stack.extend(item for item in charset if item is not None)
        else:
            found.add(charset)
    known[id(node)] = "N" if "N" in found else "C" if "C" in found else None
    return known[id(node)]


def _value_charset(node, rc):
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.National):
        return "N"
    if isinstance(node, exp.Literal):
        return "C" if node.is_string else None
    if isinstance(node, exp.Column):
        info = rc.column(node)
        if info is None:
            return _source_values(node, rc) or []
        target = (info.target_type or "").upper()
        return "N" if target.startswith(NATIONAL_TYPES) else "C" if target.startswith(CHAR_TYPES) else None
    if isinstance(node, exp.Cast):
        target = node.to.sql(dialect="oracle").upper() if node.to is not None else ""
        return "N" if target.startswith(NATIONAL_TYPES) else "C" if target.startswith(CHAR_TYPES) else None
    if isinstance(node, (exp.DPipe, exp.Concat, exp.Case, exp.Coalesce, exp.If)):
        return list(_result_branches(node) or node.iter_expressions())
    if isinstance(node, exp.Subquery):
        return _source_values(node, rc) or []
    if isinstance(node, exp.Window):
        return [node.this]
    name = (node.name if isinstance(node, exp.Anonymous) else node.sql_name() if isinstance(node, exp.Func)
            else "").upper()
    if name in ("TO_NCHAR", "TO_NCLOB", "NCHR"):
        return "N"
    if name in ("TO_CHAR", "TO_CLOB"):
        return "C"
    if isinstance(node, exp.Func) and name in CHARSET_KEEPING:
        first = node.this if isinstance(node.args.get("this"), exp.Expression) \
            else next(iter(node.iter_expressions()), None)
        return [first]
    return None


def _compared_values(node):
    if isinstance(node, exp.SetOperation):
        merged = not isinstance(node.parent, exp.SetOperation) and any(
            n.args.get("distinct") for n in node.find_all(exp.SetOperation))
        return [item.unalias() for row in _set_columns(node) or () for item in row] if merged else []
    if isinstance(node, (exp.In, exp.Between)):
        return [node.this] + list(node.expressions) + [node.args.get(key) for key in ("low", "high", "query")]
    if isinstance(node, exp.Case):
        return [node.this] + [i.this for i in node.args["ifs"]] if node.this is not None else []
    if isinstance(node, exp.Distinct):
        return node.expressions if isinstance(node.parent, exp.Count) else []
    if isinstance(node, (exp.Min, exp.Max)):
        return [node.this]
    if isinstance(node, exp.Window):
        return node.args.get("partition_by") or []
    if isinstance(node, exp.Group):
        return node.expressions
    if isinstance(node, exp.Select):
        return [item.unalias() for item in node.expressions] if node.args.get("distinct") else []
    return [] if is_assignment(node) else [node.this, node.expression]


LOB_COMPARERS = COMPARISONS + (exp.In, exp.Between, exp.Case, exp.Nullif, exp.NullSafeEQ, exp.NullSafeNEQ, exp.Distinct,
                               exp.Min, exp.Max, exp.Window, exp.Group, exp.Select, exp.SetOperation)


def _is_text_key(column, rc):
    return isinstance(column.parent, exp.Anonymous) and column.parent.name.upper() == "TO_CHAR" and is_clob(column, rc)


def _reads_grouped_lob(select, rc):
    """A CLOB column that ``select`` groups by (``TO_CHAR(c)``, S23) and reads again as the CLOB in its select list,
    HAVING or ORDER BY, or None. An aggregate reads the rows, and a bare ORDER BY name reads the select item."""
    group, order = select.args.get("group"), select.args.get("order")
    keys = {c.name.lower() for key in (group.expressions if group is not None else ()) for c in key.find_all(exp.Column)
            if _is_text_key(c, rc)}
    if not keys:
        return None
    parts = select.expressions + [select.args.get("having")] + [
        o.this for o in (order.expressions if order is not None else ()) if o.this.args.get("table") is not None
        or not isinstance(o.this, exp.Column)]
    for part in parts:
        for column in part.find_all(exp.Column) if part is not None else ():
            if column.name.lower() in keys and is_clob(column, rc) and not _is_text_key(column, rc) \
                    and column.find_ancestor(exp.AggFunc, exp.Select) is select:
                return column
    return None


def refuse_lob_operands(root, rc):
    """R25 on Oracle for a LOB value in a place where Oracle needs a comparable value (ORA-00932). The text rules read
    it as text (``tsql_collation.clob_text``); without them a function of a CLOB column is refused."""
    for node in root.find_all(*LOB_COMPARERS):
        values = [] if rc.text_rules else [
            v for v in _compared_values(node) if v is not None and not isinstance(v, (exp.Column, exp.Star))]
        if any(_lob_type(value, rc) for value in values):
            rc.refuse("R25", node=node, detail="a varchar(max) or nvarchar(max) value in a comparison, a group or MIN "
                                               "and MAX on Oracle (ORA-00932); CAST the column to nvarchar(4000) first")
        if isinstance(node, exp.Select) and _reads_grouped_lob(node, rc) is not None:
            rc.refuse("R25", node=node, detail="a grouped varchar(max) or nvarchar(max) column that the query reads "
                                               "again on Oracle (ORA-00979); CAST the column to nvarchar(4000) in a "
                                               "derived table and group its column")


def _set_columns(node):
    """The select items of each operand of the set operation ``node`` (its leaf SELECTs), or None."""
    selects, stack = [], [node]
    while stack:
        item = stack.pop()
        while isinstance(item, exp.Subquery):
            item = item.this
        if isinstance(item, exp.SetOperation):
            stack.extend([item.right, item.this])
        elif isinstance(item, exp.Select):
            selects.append(item)
        else:
            return None
    return [list(select.expressions) for select in selects]


def _set_result(value, new, rc):
    if isinstance(value.parent, exp.Select):
        _set_item(value, new, rc)
    else:
        value.replace(new)


def _lob_results(values, rc, known):
    """The text results ``values`` of one CASE, COALESCE or UNION ALL column as LOBs when one of them is a LOB:
    ``TO_CLOB(v)``, or ``TO_NCLOB(v)`` when one is national. A NULL literal has no type. True when it changed one."""
    lobs = [value is not None and _lob_type(value, rc) is not None for value in values]
    if not any(lobs):
        return False
    sets = [_oracle_charset(value, rc, known) if value is not None else None for value in values]
    name, charset = ("TO_NCLOB", "N") if "N" in sets else ("TO_CLOB", "C")
    changed = False
    for value, lob, own_set in zip(values, lobs, sets):
        if value is not None and not isinstance(value, exp.Null) and not (lob and own_set in (charset, None)):
            _set_result(value, own(fn(name, value.copy()), "X09", "nvarchar(max)", strict=True), rc)
            changed = True
    if changed:
        known.clear()
    return changed


def x09_national_results(root, rc):
    """X09 on Oracle: an nvarchar value is a VARCHAR2 on Oracle (many catalogues have no NVARCHAR2 column), but a result
    of CASE, COALESCE, IIF, GREATEST, LEAST or a set operation that mixes an NVARCHAR2, NCHAR or NCLOB value with a
    VARCHAR2, CHAR or text literal raises ORA-12704 (character set mismatch; COALESCE(n, CAST(N'fallback' AS
    nvarchar(10))) of an NVARCHAR2 column, measured on XE): there each value of the other character set is
    ``TO_NCHAR(value)`` (``_oracle_charset``). A result with a LOB raises ORA-00932 beside a VARCHAR2 (UNION ALL:
    ORA-01790): ``_lob_results``. The first text rule of Oracle, so it also refuses the comparisons of a
    LOB value (``refuse_lob_operands``) before the text rules fold them."""
    has_lob = any(is_clob(node, rc) if isinstance(node, exp.Column) else oracle_lob_of_null(node) in LOB_CALLS.values()
                  or node.name.upper() in LOB_CALLS for node in root.find_all(exp.Column, exp.Anonymous, exp.Cast))
    if has_lob:
        refuse_lob_operands(root, rc)
    changed, known = False, {}
    for node in list(root.find_all(exp.Case, exp.If, exp.Coalesce, exp.Greatest, exp.Least, exp.SetOperation)):
        if isinstance(node, exp.SetOperation):
            if isinstance(node.parent, exp.SetOperation):
                continue
            rows = _set_columns(node)
            if not rows or len({len(r) for r in rows}) != 1:
                continue
            groups = [[(row[i].this if isinstance(row[i], exp.Alias) else row[i]) for row in rows]
                      for i in range(len(rows[0]))]
        else:
            groups = [_result_branches(node)]
        for values in groups:
            if has_lob and not (isinstance(node, exp.SetOperation) and merges_rows(node)):
                changed = _lob_results(values, rc, known) or changed
            sets = [_oracle_charset(v, rc, known) if v is not None else None for v in values]
            if "N" not in sets or "C" not in sets:
                continue
            known.clear()
            for value, charset in zip(values, sets):
                if charset == "C":
                    _set_result(value, own(fn("TO_NCHAR", value.copy()), "X09", "nvarchar(4000)", strict=True), rc)
                    changed = True
    if changed:
        rc.applied("X09")
    return None


def utf16_units(value, rc):
    """The UTF-16 code units of the text ``value``, which SQL Server's LEN and DATALENGTH count in an nvarchar value
    : Oracle ``LENGTH2`` (UCS-2 code units, measured on XE: 3 for 'a' and an emoji, NULL for NULL),
    PostgreSQL ``LENGTH(v) + LENGTH(REGEXP_REPLACE(v, '[\\u0001-\\uffff]', '', 'g'))`` (the characters past U+FFFF
    count twice). Oracle LENGTH2 does not take a LOB (ORA-00932 on a CLOB column: funcs len_clob): a max or text
    value or a CLOB column keeps LENGTH (known difference: a character past U+FFFF in a LOB counts once)."""
    if rc.oracle:
        return fn("LENGTH" if _lob_type(value, rc) is not None else "LENGTH2", value)
    beyond = fn("REGEXP_REPLACE", value.copy(), lit("[\\u0001-\\uffff]"), lit(""), lit("g"))
    return exp.Add(this=fn("LENGTH", value), expression=fn("LENGTH", beyond))


def _datalength_fixed(dtype):
    """S02: the storage size of a fixed-size T-SQL type, or None."""
    k = dtype.this
    if k in DATALENGTH_FIXED:
        return DATALENGTH_FIXED[k]
    if k in FLOAT_TYPES:
        return 4 if is_real(dtype) else 8
    if k == T.DECIMAL:
        p = ps_of(dtype)[0]
        return 5 if p <= 9 else 9 if p <= 19 else 13 if p <= 28 else 17
    if k == T.DATETIME2:
        n = fraction_digits(dtype)
        return 6 if n < 3 else 7 if n < 5 else 8
    if k == T.TIME:
        n = fraction_digits(dtype)
        return 3 if n < 3 else 4 if n < 5 else 5
    if k == T.TIMESTAMPTZ:
        n = fraction_digits(dtype)
        return 8 if n < 3 else 9 if n < 5 else 10
    return None


UTF8_CHARACTER_BYTES = 3
UTF8_DETAIL = ("%s of a varchar text under a UTF-8 collation: SQL Server counts the bytes of a character there, and the "
               "target counts characters; CONVERT the text to nvarchar first")


def _utf8_bytes_and_ascii(value):
    inner = value
    while isinstance(inner, CASTS + (exp.Paren, exp.Collate)):
        inner = cast_parts(inner)[0] if isinstance(inner, CASTS) else inner.this
    text = pattern_text(inner)
    if text is not None:
        return len(text.encode("utf-8")), text.isascii()
    width = result_text_width(value)
    return width * UTF8_CHARACTER_BYTES if isinstance(width, int) else None, False


def s02_utf8_cast(node, rc):
    value, to, _, _ = cast_parts(node)
    if made(node) or to is None or to.this not in (T.VARCHAR, T.CHAR) or is_parser_text_cast(node) \
            or not _reads_collation(value, UTF8_COLLATIONS, rc):
        return None
    (size, ascii_text), (target, length) = _utf8_bytes_and_ascii(value), _text_target(to)
    if not ascii_text and length != "max" and (to.this == T.CHAR or size is None or size > length):
        rc.refuse("R25", node=node, detail=UTF8_DETAIL % ("CAST to " + target))
    return None


def s02_datalength(node, rc):
    """S02: DATALENGTH(x) (not translated by SQLGlot): varchar ``LENGTH(x)``, nvarchar 2 * its UTF-16 code units
    (``utf16_units``), char(n) and
    the fixed-size types ``CASE WHEN x IS NULL THEN NULL ELSE k END`` (int 4, bigint 8, smallint 2, tinyint 1, bit 1,
    float 8, real 4, money 8, datetime 8, date 3, uniqueidentifier 16, decimal 5/9/13/17 by precision). Literals fold
    (``'abc  '`` = 5, ``N'abc'`` = 6, ``''`` = 0). The type decides before the literal: a time value is a text literal
    on Oracle. A value of unknown type, or of a type without a size here (varbinary, xml), is R25."""
    if made(node) or tsql_name(node) != "DATALENGTH" or len(node.expressions) != 1:
        return None
    arg = node.expressions[0]
    if null_literal(arg):
        return typed_null(rc, "int")
    dtype = sql_type(arg)
    text = literal_text(arg) if kind(dtype) in ("text", None) else None
    if text is not None:
        if unicode_text(arg):
            return own(num(len(text.encode("utf-16-le")) if text else 0), "S02", "int")
        return own(num(len(text)), "S02", "int")
    if kind(dtype) == "text":
        length = text_length(dtype)
        unicode = unicode_text(arg)
        if dtype.this in (T.CHAR, T.NCHAR) and isinstance(length, int):
            size = length * (2 if unicode else 1)
            return own(case([(is_null(arg), exp.Null())], num(size)), "S02", "int", strict=True)
        if not unicode and _reads_collation(arg, UTF8_COLLATIONS, rc) and not _utf8_bytes_and_ascii(arg)[1]:
            rc.refuse("R25", node=node, detail=UTF8_DETAIL % "DATALENGTH")
            return None
        measured = fn("LENGTH", arg)
        if unicode:
            measured = paren(exp.Mul(this=num(2), expression=paren(utf16_units(arg, rc))))
        return count_value(measured, node, "S02", rc, strict=True)
    size = _datalength_fixed(dtype) if dtype is not None else None
    if size is None:
        rc.refuse("R25", node=node, detail="DATALENGTH of %s (no target has this function); CAST the value to its "
                                           "type, or pass the schema" % dtype_text(dtype))
        return None
    if number_value(arg) is not None:
        return own(num(size), "S02", "int")
    return own(case([(is_null(arg), exp.Null())], num(size)), "S02", "int", strict=True)


# -- S03 CHARINDEX, S04 PATINDEX -------------------------------------------------------------------------------------

def search_collation(node, args, rc):
    """The collation kind of the text search ``node`` over ``args``: "ci" (the default text rules) or the kind of an
    explicit COLLATE of an argument, else of a column that reads one, "cs" or "bin" (SQL Server: the search compares by
    the collation of its input). R25 for two collations of different kinds (Msg 468)."""
    kind = early_collation(args, rc)
    if kind == CONFLICT:
        rc.refuse("R25", node=node, detail="two arguments with different collations raise Msg 468 on SQL Server "
                                           "(cannot resolve the collation conflict)")
    return kind if kind in ("cs", "bin") else "ci"


def _unchanged(node):
    return node


def s03_charindex(node, rc):
    """S03: CHARINDEX(sub, s [, start]) is case-insensitive (without an explicit case-sensitive COLLATE:
    ``search_collation``), a start <= 0 means 1 and ``CHARINDEX('', s)`` is 0.
    Oracle ``INSTR(UPPER(s), UPPER(sub) [, GREATEST(start, 1)])``; PostgreSQL ``POSITION(UPPER(sub) IN UPPER(s))``,
    with a start ``CASE WHEN POSITION(.. IN UPPER(SUBSTRING(s FROM g))) = 0 THEN 0 ELSE that + g - 1 END``, ``g =
    CASE WHEN start < 1 THEN 1 ELSE start END`` (PostgreSQL GREATEST skips a NULL start, which gave a position where
    SQL Server gives NULL); a non-literal sub adds ``WHEN s IS NULL OR g IS NULL THEN NULL WHEN sub = '' THEN 0``. No
    UPPER for a literal without letters. A number as sub is R25 (Msg 8116)."""
    if made(node):
        return None
    s, sub, start = node.this, node.args.get("substr"), node.args.get("position")
    if s is None or sub is None or refuse_kinds(node, NUMERIC_KINDS, {"argument 1": sub}, rc):
        return None
    if any(null_literal(a) for a in (s, sub, start) if a is not None):
        return typed_null(rc, "int")
    if literal_text(sub) == "":
        if is_literal(s):
            return own(num(0), "S03", "int")
        return own(case([(is_null(s), exp.Null())], num(0)), "S03", "int")
    wide = max_input(node)
    folded = upper_of if search_collation(node, (s, sub), rc) == "ci" else _unchanged
    s = text_arg(s, rc, "S03")
    sub = text_arg(sub, rc, "S03")
    first = literal_int(start) if start is not None else None
    if start is None or (first is not None and first <= 1):
        g = None
    elif first is not None:
        g = num(first)
    elif rc.oracle:
        g = fn("GREATEST", start, num(1))
    elif wide and getattr(sql_type(start), "this", None) == T.BIGINT:
        g = pg_int_clamp(start, low=1)
    else:
        g = start_at_least_one(start)
    if rc.oracle:
        new = fn("INSTR", folded(s), folded(sub), g)
        return count_value(new, node, "S03", rc, strict=True)
    if g is None:
        new = exp.StrPosition(this=folded(s), substr=folded(sub))
    else:
        def position():
            return exp.StrPosition(this=folded(exp.Substring(this=s.copy(), start=g.copy())),
                                   substr=folded(sub.copy()))
        new = case([(compare(exp.EQ, position(), num(0)), num(0))],
                   exp.Sub(this=exp.Add(this=position(), expression=g.copy()), expression=num(1)))
    if literal_text(sub) is None:
        nulls = [is_null(v.copy()) for v in (s, g) if v is not None and not is_literal(v)]
        first_test = [(any_of(nulls), exp.Null())] if nulls else []
        new = case(first_test + [(compare(exp.EQ, sub.copy(), lit("")), num(0))], new)
    return count_value(new, node, "S03", rc, strict=True)


def s04_patindex(node, rc):
    """S04: PATINDEX('%pat%', s) with a constant pattern (else R37): Oracle ``REGEXP_INSTR(s, rx, 1, 1, 0, 'in')``,
    PostgreSQL ``REGEXP_INSTR(s, rx, 1, 1, 0, 'i')``; rx is the regular expression of the LIKE rule (``set_regex``)
    without the anchor at a ``%``, with `` *`` before ``$`` (the trailing blanks of a varchar text do not count; they
    count when the pattern or the text is Unicode). A pattern of ``%`` alone is at position 1 of each text. A pattern
    with an unclosed ``[`` matches no text: 0. An empty set is R27; ``[^]`` is each character, as in LIKE. Under an
    explicit case-sensitive COLLATE (``search_collation``) the flag is ``c``; a letter range is right under a binary
    collation only. A COLLATE of the pattern without an equivalent is R30 (T06 no longer finds it)."""
    if made(node) or tsql_name(node) != "PATINDEX" or len(node.expressions) != 2:
        return None
    pattern, s = node.expressions
    if null_literal(pattern) or null_literal(s):
        return typed_null(rc, "int")
    text = pattern_text(pattern)
    if text is None:
        rc.refuse("R37", node=node)
        return None
    unknown = next((c for c in pattern.find_all(exp.Collate)
                    if tsql_collation._collation_kind(c.expression) is None), None)
    if unknown is not None:
        rc.refuse("R30", node=unknown)
        return None
    try:
        tokens = like_tokens(text)
    except BadPattern:
        rc.refuse("R27", node=node)
        return None
    collation, ranges = search_collation(node, (pattern, s), rc), letter_ranges(tokens)
    if ranges and early_collation((pattern, s), rc) == "ci_language":
        rc.refuse("R30", node=node, message=REFUSAL_VARIANTS["R30_language_order"])
        return None
    if collation == "cs" and ranges:
        rc.refuse("R25", node=node, detail="a letter range of PATINDEX under a case-sensitive collation follows the "
                                           "order a, A, b, B on SQL Server; use a _BIN2 collation")
        return None
    pad = not (unicode_text(pattern) or unicode_text(s))
    s = text_arg(s, rc, "S04")
    if tokens is None or tokens and all(t[0] == "any" for t in tokens):
        position = num(0 if tokens is None else 1)
        if is_literal(s):
            return own(position, "S04", "int")
        return count_value(case([(is_null(s), exp.Null())], position), node, "S04", rc, strict=True)
    ci = collation == "ci"
    if ci and not all(holds_all_letters(i) for i in ranges):
        rc.warn("W05", rule="S04")
    regex = set_regex(tokens, ci, rc, node, pad=pad, search=True)
    if regex is None:
        return None
    new = fn("REGEXP_INSTR", s, lit(regex), num(1), num(1), num(0), lit(("i" if ci else "c") + ("n" if rc.oracle else
                                                                                               "")))
    return count_value(new, node, "S04", rc, strict=True)


# -- S05 SUBSTRING, S06 LEFT / RIGHT ---------------------------------------------------------------------------------

def start_at_least_one(start):
    """``CASE WHEN start < 1 THEN 1 ELSE start END``: NULL stays NULL (PostgreSQL GREATEST skips it)."""
    return case([(compare(exp.LT, start.copy(), num(1)), num(1))], start)


def pg_int_count(node, rc, wide=False):
    """A count or position argument as PostgreSQL reads it: LEFT, RIGHT, REPEAT and SUBSTRING take integer there
    (``left(text, bigint)`` does not exist). ``tsql_arguments.int_parameter_casts`` converted each bit, float, decimal
    and money argument before the S rules, so a count is int, bigint, text or of unknown type here. A value that is
    not an integer literal or an int / smallint / tinyint value gets ``CAST(.. AS INT)``. ``wide``: the bigint count
    of a max input (``max_input``) is held in the int range (``pg_int_clamp``): a text holds fewer characters than
    that range, so a count past it reads as the end of the range."""
    if not rc.postgres or node is None or literal_int(node) is not None or null_literal(node):
        return folded_number(node)
    dtype = sql_type(node)
    if dtype is not None and dtype.this in (T.INT, T.SMALLINT, T.TINYINT, T.UTINYINT):
        return node
    if wide and dtype is not None and dtype.this == T.BIGINT:
        return pg_int_clamp(node)
    return own(exp.Cast(this=node, to=exp.DataType.build("INT")), "S06", "int", strict=True)


INT_MAX, INT_MIN = 2 ** 31 - 1, -2 ** 31


def pg_int_clamp(node, low=INT_MIN):
    """PostgreSQL: the bigint ``node`` held in ``low`` .. 2147483647 as an integer, ``CAST(CASE WHEN n > 2147483647
    THEN 2147483647 WHEN n < low THEN low ELSE n END AS INT)``; NULL stays NULL. The CHARINDEX start and the
    SUBSTRING start of a max input have ``low`` 1 (a start below 1 is 1 there)."""
    bound = case([(compare(exp.GT, node.copy(), num(INT_MAX)), num(INT_MAX)),
                  (compare(exp.LT, node.copy(), num(low)), num(low))], node)
    return own(exp.Cast(this=bound, to=exp.DataType.build("INT")), "S06", "int", strict=True)


def _negative_count(n):
    """The SQL Server condition of a length that raises Msg 536 / 537."""
    return exp.LT(this=paren(n.copy()), expression=num(0))


def length_guard(n, rc, rule, msg):
    """S05 / S06: SQL Server raises Msg 536 (RIGHT) or 537 (LEFT, SUBSTRING) for a negative length; the targets give
    a string (PostgreSQL LEFT and RIGHT count from the other end, Oracle SUBSTR gives NULL). A negative literal is
    refused; a value that is not a literal gets ``CASE WHEN n < 0 THEN <error> ELSE n END``, whose error is LN of zero
    (ORA-01428, PostgreSQL "cannot take logarithm of zero": the invalid-argument class of Msg 536 and 537); a NULL
    length stays NULL, as on SQL Server."""
    if n is None or null_literal(n) or n.meta_get("tsql_length_guard"):
        return n
    value = number_value(folded_number(n))
    if value is not None:
        if value < 0:
            rc.refuse("R25", node=n, detail="a negative length raises Msg %d on SQL Server (Invalid length parameter "
                                            "passed to the %s function)" % (msg, "RIGHT" if msg == 536 else
                                                                            "LEFT or SUBSTRING"))
        return n
    error = fn("LN", exp.Mul(this=num(0), expression=paren(n.copy())))
    if rc.postgres:
        error = exp.Cast(this=error, to=exp.DataType.build("INT"))
    guard = case([(_negative_count(n), error)], n)
    guard.meta["tsql_length_guard"] = True
    return own(guard, rule, (sql_type(n) or build_type("int")).sql(dialect="tsql"))


def guard_substring_length(node, rc):
    length = node.args.get("length")
    guarded = length_guard(length, rc, "S05", 537)
    if guarded is length:
        return False
    node.set("length", guarded)
    rc.applied("S05")
    return True


def s05_pg_int_counts(node, rc):
    """S05 (PostgreSQL): the start and length of SUBSTRING as integers (``pg_int_count``); a negative length raises
    (``length_guard``). A float or money argument is refused before (Msg 8116, ``static_type_errors``)."""
    if made(node):
        return None
    guard_substring_length(node, rc)
    if _pg_wide_substring(node, rc):
        rc.applied("S05")
        return None
    for key in ("start", "length"):
        value = node.args.get(key)
        new = pg_int_count(value, rc)
        if new is not value:
            node.set(key, new)
            rc.applied("S05")
    return None


def _pg_wide_substring(node, rc):
    """S05 (PostgreSQL), a max input with a bigint start or length (``max_input``): SQL Server returns the positions
    start .. start + length - 1 inside the text; PostgreSQL substring takes integers. The start becomes ``a0 = CASE
    WHEN start < 1 THEN 1 ELSE start END`` and the length the rest of that range, ``start + length - a0`` (in numeric),
    both held in the int range (``pg_int_clamp``, the start at least 1): SUBSTRING(s, -2147483649, 2147483652) is
    'ab'. A literal start of 1 .. 2147483647 keeps its place."""
    start, length = node.args.get("start"), node.args.get("length")
    if start is None or length is None or null_literal(start) or null_literal(length) or not max_input(node):
        return False
    if not any(getattr(sql_type(v), "this", None) == T.BIGINT for v in (start, length)):
        return False
    first = literal_int(start)
    if first is not None and 1 <= first <= INT_MAX:
        node.set("start", folded_number(start))
        node.set("length", pg_int_count(length, rc, wide=True))
        return True
    a0 = start_at_least_one(start.copy())
    end = exp.Add(this=exp.Cast(this=paren(start.copy()), to=exp.DataType.build("NUMERIC")), expression=paren(length))
    rest = exp.Sub(this=paren(end), expression=paren(a0))
    node.set("start", pg_int_clamp(start, low=1))
    node.set("length", pg_int_clamp(rest, low=0))
    return True


def s05_substring(node, rc):
    """S05 (Oracle): SUBSTRING(s, start, len) with start <= 0 returns only the positions start .. start+len-1 inside
    the string (Oracle SUBSTR treats 0 as 1 and counts a negative start from the end): ``SUBSTR(s, GREATEST(start, 1),
    len + LEAST(start, 1) - 1)``; a literal start >= 1 needs no change. PostgreSQL SUBSTRING FROM/FOR has the SQL
    Server rule."""
    if made(node):
        return None
    start = node.args.get("start")
    if start is None or node.args.get("length") is None:
        return None
    guard_substring_length(node, rc)
    first = literal_int(start)
    if first is not None and first >= 1:
        return None
    if null_literal(start):
        return None
    s = text_arg(node.this, rc, "S05")
    fixed = fn("GREATEST", start.copy(), num(1))
    end = exp.Add(this=paren(node.args["length"]), expression=fn("LEAST", start, num(1)))
    count = exp.Sub(this=end, expression=num(1))
    return own(fn("SUBSTR", s, fixed, count), "S05", result_text_type(node.this), strict=True)


def s06_left_right(node, rc):
    """S06: LEFT(s, n) / RIGHT(s, n). Oracle has neither (and SQLGlot casts to CLOB): ``SUBSTR(s, 1, n)``, ``SUBSTR(s,
    GREATEST(LENGTH(s) - n + 1, 1))``. PostgreSQL LEFT/RIGHT are right for n >= 0; a negative n raises on SQL Server
    (``length_guard``); a non-text s goes through X10 on both."""
    if made(node):
        return None
    s, n = unwrap_text_cast(node.this), node.expression
    if refuse_jsonb(node, [s], rc):
        return None
    size = literal_int(n)
    tsql = result_text_type(s, size if size is not None and size >= 0 else None)
    wide = max_input(node)
    n = length_guard(n, rc, "S06", 536 if isinstance(node, exp.Right) else 537)
    if rc.postgres:
        count = pg_int_count(n, rc, wide=wide)
        if kind_of(s) in ("text", "null", "int", "decimal", None):
            if count is not node.expression:
                node.set("expression", count)
                rc.applied("S06")
            return None
        new = node.__class__(this=text_arg(s, rc, "S06"), expression=count)
        return own(new, "S06", tsql, strict=True)
    s = text_arg(s, rc, "S06")
    if isinstance(node, exp.Left):
        new = fn("SUBSTR", s, num(1), n)
    else:
        start = exp.Add(this=exp.Sub(this=fn("LENGTH", s.copy()), expression=paren(n)), expression=num(1))
        new = fn("SUBSTR", s, fn("GREATEST", start, num(1)))
    return own(new, "S06", tsql, strict=True)


# -- S07 REPLACE, S08 STUFF and the S14 FOR XML idiom ----------------------------------------------------------------

def replacement_text(node):
    """The replacement of REGEXP_REPLACE: a backslash is doubled (a literal at translation time)."""
    text = literal_text(node)
    if text is not None:
        return lit(text.replace("\\", "\\\\"))
    return fn("REPLACE", node, lit("\\"), lit("\\\\"))


LETTER_BYTES = 3
LOB_RESULT = "tsql_lob_result"


def _text_bounds(value):
    text = literal_text(value)
    if text is not None:
        return len(text), len(text.encode("utf-8"))
    width = result_text_width(value)
    return (width, min(width * LETTER_BYTES, ORACLE_TEXT_BYTES)) if isinstance(width, int) else (None, None)


def _replace_passes_oracle_text(s, pattern, replacement):
    """True when REPLACE(s, pattern, replacement) of texts of known lengths can pass 4,000 bytes. Oracle REPLACE of a
    VARCHAR2 leaves out the replacements that do not fit, without an error (measured: a length of 2,001 where SQL Server
    gives 4,002)."""
    (length, size), (_, written) = _text_bounds(s), _text_bounds(replacement)
    if size is None or written is None:
        return False
    wanted, text = literal_text(pattern) or "?", literal_text(s)
    times = text.upper().count(wanted.upper()) if text is not None and literal_text(pattern) else length // len(wanted)
    growth = written - len(wanted.encode("utf-8"))
    return growth > 0 and size + times * growth > ORACLE_TEXT_BYTES


def _text_of_lob(new, name):
    """The LOB ``new`` as text: the exact value, ORA-22835 for more than 4,000 bytes. LEN reads the LOB itself."""
    new = fn(name, new)
    new.meta[LOB_RESULT] = True
    return new


def s07_replace(node, rc):
    """S07: REPLACE(s, pat, rep) is case-insensitive (the native REPLACE under an explicit case-sensitive COLLATE:
    ``search_collation``) and NULL when the pattern or the replacement is NULL. A literal
    pattern with letters: ``REGEXP_REPLACE(s, escaped, rep, 1, 0, 'i')`` (PostgreSQL ``'gi'``); without letters
    REPLACE; a column pattern: the escape at run time inside ``CASE WHEN pat IS NULL OR rep IS NULL THEN NULL ..``
    (PostgreSQL ``CASE WHEN rep IS NULL THEN NULL WHEN pat = '' THEN s ..``). The result is nvarchar when one argument
    is Unicode. A NULL literal argument folds to NULL, a ``''`` pattern to s (``CASE WHEN rep IS NULL THEN NULL ELSE s
    END`` for a replacement that is not a literal). A result that can pass 4,000 bytes on Oracle is computed as a CLOB:
    ``TO_CHAR(REPLACE(TO_CLOB(s), pat, rep))`` (``_replace_passes_oracle_text``)."""
    if made(node):
        return None
    s, pattern, replacement = node.this, node.args.get("expression"), node.args.get("replacement")
    if pattern is None or replacement is None:
        return None
    tsql = result_text_type(s, others=(pattern, replacement))
    if any(null_literal(a) for a in (s, pattern, replacement)):
        return typed_null(rc, tsql)
    exact = search_collation(node, (s, pattern, replacement), rc) != "ci"
    s = text_arg(s, rc, "S07")
    if refuse_kinds(node, ("time",), {"argument 2": pattern, "argument 3": replacement}, rc):
        return None
    pattern, replacement = text_arg(pattern, rc, "S07"), text_arg(replacement, rc, "S07")
    text = literal_text(pattern)
    rep_text = literal_text(replacement)
    if text == "":
        if rep_text is None:
            w01(rc, "S07")
            return own(case([(is_null(replacement), exp.Null())], s), "S07", tsql, strict=True)
        return s if s is node.this else own(s, "S07", tsql)
    reader = None
    if rc.oracle and _replace_passes_oracle_text(s, pattern, replacement):
        lob, reader = ("TO_NCLOB", "TO_NCHAR") if _oracle_charset(s, rc) == "N" else ("TO_CLOB", "TO_CHAR")
        s = s.expressions[0] if s.meta_get(LOB_RESULT) else fn(lob, s)
    if text is not None:
        if exact or not has_letters(text):
            new = fn("REPLACE", s, pattern, replacement)
        elif rc.oracle:
            new = fn("REGEXP_REPLACE", s, lit(re_escape(text)), replacement_text(replacement), num(1), num(0),
                     lit("i"))
        else:
            new = fn("REGEXP_REPLACE", s, lit(re_escape(text)), replacement_text(replacement), lit("gi"))
        if rc.oracle and rep_text is None:
            new = case([(is_null(replacement.copy()), exp.Null())], new)
        return own(_text_of_lob(new, reader) if reader else new, "S07", tsql, strict=True)
    if exact and rc.postgres:
        return own(fn("REPLACE", s, pattern, replacement), "S07", tsql, strict=True)
    if rc.oracle:
        body = fn("REPLACE", s, pattern.copy(), replacement.copy()) if exact else \
            fn("REGEXP_REPLACE", s, runtime_escape(pattern.copy(), rc), replacement_text(replacement), num(1), num(0),
               lit("i"))
        nulls = [is_null(pattern.copy())] + ([] if rep_text is not None else [is_null(replacement.copy())])
        new = case([(any_of(nulls), exp.Null())], body)
        new = _text_of_lob(new, reader) if reader else new
    else:
        body = fn("REGEXP_REPLACE", s.copy(), runtime_escape(pattern.copy(), rc), replacement_text(replacement),
                  lit("gi"))
        nulls = [] if rep_text is not None else [(is_null(replacement.copy()), exp.Null())]
        new = case(nulls + [(compare(exp.EQ, pattern.copy(), lit("")), s)], body)
    return own(new, "S07", tsql, strict=True)


XML_VALUE = "TSQL_XML_VALUE"


def s14_prepass_xml_value(text, tokens, rc):
    """S14 pre-pass: ``(SELECT .. FOR XML PATH(''), TYPE).value('.', 'nvarchar(max)')`` -> ``TSQL_XML_VALUE((SELECT ..
    FOR XML PATH(''), TYPE), '.', 'nvarchar(max)')``. SQLGlot reads ``(..).value(..)`` as a method call and turns
    every column of the subquery into a bare identifier (no types, no catalogue names); the wrapper keeps the
    subquery as it is. Only a parenthesised group with FOR XML is changed."""
    edits = []
    for i in range(len(tokens) - 3):
        close, dot, name, open_ = tokens[i:i + 4]
        if close.token_type != TokenType.R_PAREN or dot.token_type != TokenType.DOT \
                or name.text.lower() != "value" or open_.token_type != TokenType.L_PAREN:
            continue
        depth, start = 0, None
        for j in range(i, -1, -1):
            if tokens[j].token_type == TokenType.R_PAREN:
                depth += 1
            elif tokens[j].token_type == TokenType.L_PAREN:
                depth -= 1
                if depth == 0:
                    start = j
                    break
        if start is None:
            continue
        words = [t.text.upper() for t in tokens[start:i]]
        if not any(a == "FOR" and b == "XML" for a, b in zip(words, words[1:])):
            continue
        edits.append((tokens[start].start, tokens[start].start, XML_VALUE + "("))
        edits.append((dot.start, open_.end + 1, ", "))
    return edits


ForXml = collections.namedtuple("ForXml", "subquery entities path value_type")
XML_ALL_TEXT = (".", "(.)[1]")
XML_VALUE_TYPE = re.compile(r"n?varchar\((max|[1-9][0-9]{0,3})\)")
XML_FIRST_TEXT = ("text()[1]", "(text())[1]", "./text()[1]", "(./text())[1]")


def for_xml_source(node):
    """The ``ForXml`` of the S14 idiom argument of STUFF: ``(SELECT .. FOR XML PATH(''))`` (also with ``, TYPE``: the
    xml converts to text with its entities) or ``TSQL_XML_VALUE((SELECT .. FOR XML PATH(''), TYPE), '.', ..)`` from
    the pre-pass (``.value`` gives the plain text: no entities; ``path`` and ``value_type`` are its arguments); else
    None."""
    subquery, entities, path, value_type = node, True, None, None
    if isinstance(node, exp.Anonymous) and (node.name or "").upper() == XML_VALUE and node.expressions:
        subquery, entities = node.expressions[0], False
        path, value_type = ([literal_text(a) for a in node.expressions[1:]] + [None, None])[:2]
    if not isinstance(subquery, exp.Subquery) or not isinstance(subquery.this, exp.Select):
        return None
    select = subquery.this
    for_ = select.args.get("for_")
    if for_ is None or len(select.expressions) != 1 or isinstance(select.expressions[0], exp.Alias):
        return None
    text = " ".join(i.sql(dialect="tsql").upper() for i in (for_ if isinstance(for_, list) else [for_]))
    if "XML" not in text or "PATH('')" not in text.replace(" ", ""):
        return None
    if not entities and "TYPE" not in text.split():
        return None
    return ForXml(subquery, entities, "".join((path or "").split()), "".join((value_type or "").split()).lower())


def xml_entities(value):
    """``REPLACE(REPLACE(REPLACE(REPLACE(v, '&', '&amp;'), '<', '&lt;'), '>', '&gt;'), CHR(13), '&#x0D;')``: the text
    FOR XML writes."""
    for char, entity in (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;")):
        value = fn("REPLACE", value, lit(char), lit(entity))
    return fn("REPLACE", value, fn("CHR", num(13)), lit("&#x0D;"))


def aggregate_text(value, separator, order, rc):
    """Oracle ``LISTAGG(value, sep) WITHIN GROUP (ORDER BY order | NULL)``; PostgreSQL ``STRING_AGG(value, sep ORDER
    BY order)`` (S14). ``order`` is a list of ``exp.Ordered`` or None."""
    if rc.oracle:
        rc.warn("W16", rule="S14")
        items = order or [exp.Ordered(this=exp.Null())]
        return exp.WithinGroup(this=fn("LISTAGG", value, separator), expression=exp.Order(expressions=items))
    if order:
        value = exp.Order(this=value, expressions=order)
    return exp.GroupConcat(this=value, separator=separator)


FOR_XML_REFUSED = ("distinct", "limit", "group", "having", "qualify", "offset", "fetch")


XML_OWN_TEXT_KINDS = ("money", "float", "date", "time")


def refused_xml_item(item, node, rc):
    """R31 for an item of the FOR XML idiom that the user did not convert to a text and whose xml text is not its
    varchar text: money has 4 decimals there, a float an exponent and a datetime a ``T``. A time has a text here
    (``xml_time_that_raises_for_a_fraction``). True when it refused."""
    if value_kind(item) not in XML_OWN_TEXT_KINDS or sql_type(item).this in (T.DATE, T.TIME):
        return False
    rc.refuse("R31", node=node, message=REFUSAL_VARIANTS["R31_own_text"].format(type=dtype_text(sql_type(item))))
    return True


def xml_time_that_raises_for_a_fraction(value, rc):
    if rc.oracle:
        text = fn("TO_CHAR", fn("TO_DATE", value, lit("HH24:MI:SS")), lit("HH24:MI:SS"))
    else:
        text = fn("REPLACE", exp.Cast(this=value, to=exp.DataType.build("TEXT")), lit("."), lit(" and the fraction "))
        text = exp.Cast(this=exp.Cast(this=text, to=exp.DataType.build("TIME")), to=exp.DataType.build("TEXT"))
    return own(text, "S14", "varchar(16)", strict=True)


def can_be_empty(value):
    return not _holds_text(value) and value_kind(value) not in NUMERIC_KINDS + ("date", "time")


def can_be_blanks(value):
    if isinstance(value, exp.Paren):
        return can_be_blanks(value.this)
    if isinstance(value, (exp.Add, exp.DPipe)):
        return can_be_blanks(value.this) and can_be_blanks(value.expression)
    if isinstance(value, exp.Case):
        return any(can_be_blanks(result) for result in _result_branches(value)
                   if result is not None and not isinstance(result, exp.Null))
    text = literal_text(value)
    return not text.strip(" ") if text is not None else value_kind(value) == "text"


def s14_xml_items(root, rc):
    """S14 (whole statement, before the node rules change the user's functions): ``refused_xml_item``; the item and the
    sort keys of the FOR XML idiom become the argument of LISTAGG or STRING_AGG, so an aggregate or a window function
    there is R31 (its own query runs it before FOR XML). An aggregate in STRING_AGG itself is R25: Msg 130 on SQL
    Server."""
    for node in root.find_all(exp.Stuff, exp.GroupConcat):
        if isinstance(node, exp.GroupConcat):
            if own_aggregates(node.this):
                rc.refuse("R25", node=node, detail="STRING_AGG of an aggregate function (Msg 130 on SQL Server); "
                                                   "compute the aggregate in a derived table")
            continue
        source = for_xml_source(node.this)
        if source is None:
            continue
        select = source.subquery.this
        if refused_xml_item(select.expressions[0], node, rc):
            continue
        order = select.args.get("order")
        items = select.expressions + (order.expressions if order is not None else [])
        if any(own_aggregates(item) or own_parts(item, exp.Window) for item in items):
            rc.refuse("R31", node=node, message=REFUSAL_VARIANTS["R31_aggregate"])
    return None


def s14_stuff_idiom(node, rc):
    """S14: the FOR XML idiom inside STUFF (``s14_for_xml``); None for any other STUFF (S08). DISTINCT, TOP, GROUP BY,
    HAVING or OFFSET in the subquery, or ORDER BY a position other than 1, is R31: LISTAGG / STRING_AGG would aggregate
    before these clauses, so the list would be wrong. ``.value`` with another path than the whole text or the first
    text node, or with a type that is no varchar or nvarchar, is R31 too."""
    if made(node):
        return None
    source = for_xml_source(node.this)
    if source is None:
        return None
    select = source.subquery.this
    order = select.args.get("order")
    positions = [literal_int(o.this) for o in (order.expressions if order is not None else [])
                 if isinstance(o.this, exp.Literal) and not o.this.is_string]
    if any(select.args.get(key) for key in FOR_XML_REFUSED) or any(p != 1 for p in positions):
        rc.refuse("R31", node=node)
        return None
    item = select.expressions[0]
    while isinstance(item, exp.Paren):
        item = item.this
    if isinstance(item, exp.Column) and (source.entities or source.path in XML_FIRST_TEXT):
        # a bare column is a named column for FOR XML: SQL Server writes <s>a</s><s>b</s> (the .value('.') form
        # reads the text without the tags, as the idiom)
        rc.refuse("R31", node=node)
        return None
    if not source.entities and (source.path not in XML_ALL_TEXT + XML_FIRST_TEXT
                                or not XML_VALUE_TYPE.fullmatch(source.value_type)):
        rc.refuse("R31", node=node, message=REFUSAL_VARIANTS["R31_value"])
        return None
    return s14_for_xml(node, rc, source)


def s14_for_xml(node, rc, source):
    """S14: ``STUFF((SELECT sep + x .. FOR XML PATH('')), 1, k, '')``: Oracle ``SUBSTR((SELECT LISTAGG(ent(x), '')
    WITHIN GROUP (ORDER BY ..) FROM ..), k + 1)``, PostgreSQL ``SUBSTRING((SELECT STRING_AGG(ent(x), '' ORDER BY ..)
    FROM ..) FROM k + 1)``; ``ent`` writes the &amp; &lt; &gt; &#x0D; entities of FOR XML (W22) and the last blank of
    an item of blanks as &#x20;, the TYPE form has none. STUFF from 1 of an empty list, and a path of the first text
    node, give NULL for it: ``NULLIF(.., '')`` on PostgreSQL. A value type with a length cuts the list."""
    select = source.subquery.this
    value = select.expressions[0]
    order = select.args.get("order")
    items = [o for o in order.expressions] if order is not None else None
    for item in items or ():
        if isinstance(item.this, exp.Literal) and not item.this.is_string:
            item.set("this", value.copy())  # ORDER BY 1: the one column of the subquery
    select.set("order", None)
    select.set("for_", None)
    value.pop()
    blanks, empty = can_be_blanks(value), can_be_empty(value)
    if sql_type(value) is not None and sql_type(value).this == T.TIME:
        value = xml_time_that_raises_for_a_fraction(value, rc)
    else:
        value = to_text(value, rc) or value
    if source.entities:
        value = xml_entities(value)
        if blanks:
            value = fn("REGEXP_REPLACE", value, lit("^( *) $"), lit("\\1&#x20;"))
        rc.warn("W22", rule="S14")
    select.set("expressions", [own(aggregate_text(value, lit(""), items, rc), "S14", "nvarchar(max)")])
    aggregated = own(exp.Subquery(this=select), "S14", "nvarchar(max)")
    start, length, insert = node.args.get("start"), node.args.get("length"), node.args.get("expression")
    k = literal_int(length)
    deletes = literal_int(start) == 1 and literal_text(insert) == "" and k is not None and k >= 0
    if rc.postgres and (source.path in XML_FIRST_TEXT or deletes and empty):
        aggregated = own(fn("NULLIF", aggregated, lit("")), "S14", "nvarchar(max)")
    size = XML_VALUE_TYPE.fullmatch(source.value_type)
    if size is not None and size.group(1) != "max":
        aggregated = own(substr(aggregated, num(1), num(int(size.group(1))), rc), "S14", source.value_type)
    if deletes:
        return own(substr(aggregated, num(k + 1), rc=rc), "S14", "nvarchar(max)")
    rc.applied("S08")
    return stuff_generic(aggregated, start, length, insert, rc)


def stuff_generic(s, start, length, insert, rc, wide=False):
    """S08 body: NULL when start < 1, start > LENGTH(s) or len < 0 (also for a constant '', whose LENGTH is NULL on
    Oracle); a NULL r deletes. PostgreSQL OVERLAY adds the
    start and the length as integers ("integer out of range" for STUFF('abc', 2, 2147483647, 'x'), which is 'ax' on
    SQL Server, measured): the length is held at LENGTH(s) (a longer one deletes the same rest); ``wide``: the bigint
    start and length of a max input (``max_input``) are held in the int range (``pg_int_count``)."""
    tsql = result_text_type(s, others=(insert,))
    first, count = literal_int(start), literal_int(length)
    if null_literal(s) or null_literal(start) or null_literal(length) or rc.oracle and literal_text(s) == "" \
            or (first is not None and first < 1) or (count is not None and count < 0):
        return typed_null(rc, tsql)
    conditions = []
    if rc.oracle and not is_literal(s):
        conditions.append(is_null(s.copy()))
    if rc.oracle and first is None:
        conditions.append(is_null(start.copy()))
    if rc.oracle and count is None:
        conditions.append(is_null(length.copy()))
    if first is None:
        conditions.append(compare(exp.LT, start.copy(), num(1)))
    conditions.append(compare(exp.GT, start.copy(), fn("LENGTH", s.copy())))
    if count is None:
        conditions.append(compare(exp.LT, length.copy(), num(0)))
    if rc.oracle:
        head = fn("SUBSTR", s.copy(), num(1), num(first - 1) if first is not None else
                  exp.Sub(this=start.copy(), expression=num(1)))
        rest = num(first + count) if first is not None and count is not None else \
            exp.Add(this=paren(start.copy()), expression=paren(length.copy()))
        body = dpipe([head, insert, fn("SUBSTR", s, rest)])
    else:
        if count is None or count > 0:
            length = case([(compare(exp.GT, length.copy(), fn("LENGTH", s.copy())), fn("LENGTH", s.copy()))], length)
        body = exp.Overlay(this=s, expression=fn("COALESCE", insert, lit("")), from_=pg_int_count(start, rc, wide=wide),
                           for_=pg_int_count(length, rc, wide=wide) if count is None or count > 0 else length)
    return own(case([(any_of(conditions), exp.Null())], body), "S08", tsql)


def s08_stuff(node, rc):
    """S08: STUFF(s, start, len, r) (not translated by SQLGlot): NULL when start < 1, start > length or len < 0; a NULL
    r deletes. Oracle ``CASE WHEN .. THEN NULL ELSE SUBSTR(s, 1, start - 1) || r || SUBSTR(s, start + len) END``,
    PostgreSQL ``CASE WHEN .. THEN NULL ELSE OVERLAY(s PLACING COALESCE(r, '') FROM start FOR len) END``. The FOR XML
    idiom inside STUFF is S14 (the rule before this one)."""
    if made(node) or for_xml_source(node.this) is not None:
        return None
    wide = max_input(node)
    s = text_arg(node.this, rc, "S08")
    insert = node.args.get("expression")
    insert = text_arg(insert, rc, "S08") if insert is not None else exp.Null()
    start, length = folded_number(node.args.get("start")), folded_number(node.args.get("length"))
    return stuff_generic(s, start, length, insert, rc, wide=wide)


# -- S09 REPLICATE / SPACE, S10 REVERSE, S11 TRIM sets -----------------------------------------------------------------

def s09_replicate(node, rc):
    """S09: REPLICATE(s, n), SPACE(n). Oracle ``REGEXP_REPLACE(RPAD('x', n, 'x'), 'x', REPLACE(s, '\\', '\\\\'))``
    (RPAD of s counts display width: wrong for CJK; ``TO_CLOB(RPAD(..))`` for a max text: the result of a VARCHAR2 ends
    at 4,000 bytes without an error), ``SPACE(n)`` ``RPAD(' ', n)``; PostgreSQL ``CASE WHEN n < 0 THEN
    NULL ELSE REPEAT(s, n) END`` (no CASE for a literal n >= 0). SQL Server cuts the result of a text that is not max
    at 8000 bytes (nvarchar: 4000 characters): PostgreSQL ``LEFT(REPEAT(s, <n, at most the limit>), limit)``; Oracle
    SQL holds at most 4000 bytes and RPAD cuts there without an error, so a result longer than that raises
    (REPLICATE('x', POWER(2, 30)) gave 4000 characters where SQL Server gives 8000), and so do more than 4000 copies of
    a CLOB."""
    if made(node):
        return None
    if isinstance(node, exp.Space):
        s, n = lit(" "), node.this
    else:
        s, n = node.this, node.args.get("times")
    if n is None:
        return None
    count = literal_int(n)
    size = len(literal_text(s) or "") * count if count is not None and literal_text(s) is not None else None
    tsql = result_text_type(s, size if size else None)
    if null_literal(s) or null_literal(n) or (count is not None and count < 0):
        return typed_null(rc, tsql)
    maximum = text_size(s) == "max" and (rc.postgres or literal_text(s) is None)
    limit = None if maximum else 4000 if unicode_text(s) else 8000
    declared = text_size(s) if isinstance(text_size(s), int) else None
    most = size if size is not None else declared * count if declared is not None and count is not None else None
    long = limit is not None and (most is None or most > (4000 if rc.oracle else limit))
    if rc.oracle and long and count is not None and size is not None:
        rc.refuse("R25", node=node, detail="the result of REPLICATE has %d characters; an Oracle text in SQL holds "
                                           "at most 4000 bytes" % size)
    many_copies = rc.oracle and limit is None and (count is None or count > 4000) \
        and [literal_text(part) for part in s.iter_expressions()] != [""]
    if many_copies and count is not None:
        rc.refuse("R25", node=node, detail="REPLICATE makes %d copies of a max text; an Oracle text in SQL holds at "
                                           "most 4000 bytes" % count)
    s = text_arg(s, rc, "S09")
    if rc.oracle:
        if long:  # a result past 4000 bytes: an error, not a cut text
            unit = lit(" ") if isinstance(node, exp.Space) else s.copy()
            n = case([(compare(exp.GT, exp.Mul(this=paren(n.copy()), expression=fn("LENGTHB", unit)), num(4000)),
                       raise_overflow(n.copy(), rc))], n)
        elif many_copies:
            n = case([(exp.and_(compare(exp.GT, n.copy(), num(4000)), compare(exp.GT, fn("LENGTH", s.copy()), num(0))),
                       raise_overflow(n.copy(), rc))], n)
        negative = _negative_count(n)
        if isinstance(node, exp.Space):
            new = fn("RPAD", lit(" "), n)
        else:
            copies = fn("RPAD", lit("x"), n, lit("x"))
            new = fn("REGEXP_REPLACE", copies if limit is not None else fn("TO_CLOB", copies), lit("x"),
                     replacement_text(s))
        if count is None:  # n < 0 is NULL; n = 0 is '' (RPAD gives NULL, which || ignores as SQL Server's '')
            new.meta["tsql_null_when"] = Kept([negative])
        return own(new, "S09", tsql, strict=True)
    count_int = pg_int_count(n.copy(), rc, wide=max_input(node))  # REPEAT(text, bigint) does not exist
    times = case([(compare(exp.GT, count_int.copy(), num(limit)), num(limit))], count_int) if long and count is None \
        else num(limit) if long and count > limit else count_int
    repeat = fn("REPEAT", s, times)
    if long:
        repeat = fn("LEFT", repeat, num(limit))
    if count is not None:
        return own(repeat, "S09", tsql, strict=True)
    return own(case([(_negative_count(n), exp.Null())], repeat), "S09", tsql, strict=False)


def s10_grouped_reverse(root, rc):
    """S10 (Oracle, whole statement): R25 for REVERSE of a column in a query with GROUP BY or HAVING, outside WHERE, ON
    and the argument of an aggregate, and for REVERSE of an aggregate: ``s10_reverse`` writes a correlated subquery,
    which cannot read an aggregate or be a group key (ORA-00979, ORA-22818)."""
    for node in root.find_all(exp.Reverse):
        select, ungrouped = node.parent, False
        while select is not None and not isinstance(select, exp.Select):
            ungrouped = ungrouped or isinstance(select, (exp.Where, exp.Join, exp.AggFunc))
            select = select.parent
        if select is None or ungrouped:
            continue
        grouped = select.args.get("group") is not None or select.args.get("having") is not None
        if own_aggregates(node.this) or grouped and node.this.find(exp.Column) is not None:
            rc.refuse("R25", node=node, detail="REVERSE in a grouped query on Oracle; compute REVERSE in a derived "
                                               "table and group its column")
    return None


def s10_reverse(node, rc):
    """S10 (Oracle): REVERSE(s) reverses bytes on Oracle (invalid UTF-8): ``(SELECT LISTAGG(SUBSTR(s, LEVEL, 1)) WITHIN
    GROUP (ORDER BY LEVEL DESC) FROM dual CONNECT BY LEVEL <= LENGTH(s))``."""
    if made(node):
        return None
    tsql = result_text_type(node.this)
    if null_literal(node.this):
        return typed_null(rc, tsql)
    s = text_arg(node.this, rc, "S10")
    piece = fn("LISTAGG", fn("SUBSTR", s.copy(), level(), num(1)))
    ordered = exp.Ordered(this=level(), desc=True, nulls_first=True)
    select = exp.Select(expressions=[exp.WithinGroup(this=piece, expression=exp.Order(expressions=[ordered]))])
    select.set("from_", exp.From(this=dual()))
    select.set("connect", exp.Connect(connect=compare(exp.LTE, level(), fn("LENGTH", s))))
    return own(exp.Subquery(this=select), "S10", tsql, strict=True)


def case_variants(char):
    """``char`` and its other case form, for a set or a map without case. Only a pair of single characters that maps
    both ways counts: the upper case of ß is the two letters SS, and I is not a case form of the dotless ı."""
    out = [char]
    for variant in (char.lower(), char.upper()):
        if variant not in out and len(variant) == 1 and variant.lower() == char.lower() \
                and variant.upper() == char.upper():
            out.append(variant)
    return out


def both_cases(text):
    """S11: each character of a trim set in both cases (``'ab'`` -> ``'aAbB'``)."""
    return "".join(dict.fromkeys(variant for char in text for variant in case_variants(char)))


def text_argument(node, rc):
    """S10, S11: UPPER, LOWER, LTRIM, RTRIM and, on PostgreSQL, REVERSE convert a non-text argument to its varchar text
    (CONVERT style 0: UPPER(1.5E0) is '1.5', LTRIM(1E15) '1e+015', UPPER(1234567.0E0) '1.23457E+006', UPPER(datetime)
    'JAN  1 2020 12:00AM'), where Oracle read a BINARY_DOUBLE as '1.5E+000' and PostgreSQL had no such function for the
    type: the argument goes through X10 (``text_arg``). A type with no X10 text (time, datetimeoffset) is R25. TRIM of
    a non-text raises Msg 8116 (``static_type_errors``); LTRIM and RTRIM with a set are S11."""
    if made(node) or node.this is None:
        return None
    if isinstance(node, exp.Reverse):
        node.set("this", text_arg(node.this, rc, "S10"))
        return None
    if isinstance(node, exp.Trim) and (node.args.get("expression") is not None
                                       or (node.text("position") or "BOTH").upper() == "BOTH"):
        return None
    k = kind_of(node.this)
    if k in ("text", "null", None):
        return None
    new = to_text(node.this, rc)
    if new is None or new is node.this:
        rc.refuse("R25", node=node, detail="%s of a %s value (SQL Server converts it to its varchar text, which the "
                                           "translator does not write for this type)" % (node.key.upper(), k))
        return None
    node.set("this", new)
    rc.applied("X10")
    return None


def s11_trim_set(node, rc):
    """S11: TRIM(chars FROM s), LTRIM(s, chars), RTRIM(s, chars), TRIM(LEADING | TRAILING | BOTH ..): the set is
    case-insensitive (both cases added: literal ``'ab'`` -> ``'aAbB'``, column ``set || UPPER(set) || LOWER(set)``).
    Oracle TRIM takes one character (ORA-30001): BOTH ``LTRIM(RTRIM(s, set), set)``, LEADING LTRIM, TRAILING RTRIM;
    PostgreSQL ``TRIM(BOTH | LEADING | TRAILING set FROM s)``. A ``''`` set folds to s, a NULL set to NULL."""
    if made(node):
        return None
    chars = node.args.get("expression")
    if chars is None:
        return None
    s = node.this
    tsql = result_text_type(s)
    if null_literal(chars) or null_literal(s):
        return typed_null(rc, tsql)
    exact = search_collation(node, (s, chars), rc) != "ci"
    if refuse_kinds(node, NOT_TEXT_KINDS, {"the character set": chars}, rc):
        return None
    text = literal_text(chars)
    if text == "":
        return own(text_arg(s, rc, "S11"), "S11", tsql) if kind_of(s) != "text" else s
    s = text_arg(s, rc, "S11")
    if text is not None:
        def charset():
            return lit(text if exact else both_cases(text))
    else:
        def charset():
            if exact:
                return chars.copy()
            return dpipe([chars.copy(), fn("UPPER", chars.copy()), fn("LOWER", chars.copy())])
    where = (node.args.get("position") or "BOTH")
    where = (where.name if isinstance(where, exp.Expr) else str(where)).upper()
    if rc.oracle:
        if where == "LEADING":
            new = fn("LTRIM", s, charset())
        elif where == "TRAILING":
            new = fn("RTRIM", s, charset())
        else:
            new = fn("LTRIM", fn("RTRIM", s, charset()), charset())
    else:
        new = exp.Trim(this=s, expression=charset(), position=where)
    return own(new, "S11", tsql, strict=True)


# -- S12 CONCAT, S13 CONCAT_WS, S14 STRING_AGG -----------------------------------------------------------------------

def _postgres_text_differs(node):
    """True when PostgreSQL writes the text of a value unlike SQL Server (money, float, bit, dates, uniqueidentifier, a
    binary literal, and a decimal expression: its numeric value keeps its own scale, not the T-SQL one): the S12, S13
    and S14 arguments that need X10 on PostgreSQL. A decimal column of a table keeps the scale of its type."""
    k = kind_of(node)
    if k == "decimal":
        if isinstance(node, exp.Literal) or (isinstance(node, exp.Column) and derived_column_type(node) is None):
            return False  # a column of a derived table or CTE is an expression there (ROUND(SUM(d), 2))
        return explicit_ps(sql_type(node))
    return k in ("money", "float", "bit", "date", "uuid") or _binary_text(node, False) is not None


def _concat_result(chain, parts, rc):
    """The CONCAT or CONCAT_WS ``chain`` with the cut of SQL Server at 8000 bytes (``concat_cut``); no cut for a part
    that reads a PostgreSQL text column without a length (its nvarchar(4000) type is an assumption of the schema) and
    for a text or ntext value (``_concat_type``: a max result)."""
    columns = [rc.column(column) for part in parts for column in part.find_all(exp.Column)]
    if any(info is not None and info.target_type in ("character varying", "jsonb") for info in columns) \
            or any(getattr(sql_type(part), "this", None) == T.TEXT for part in parts):
        return chain
    return concat_cut(chain, parts, rc)


def s12_concat(node, rc):
    """S12: CONCAT(a, b, ..). Oracle CONCAT takes 2 arguments (and SQLGlot wraps COALESCE): ``a || b || c`` (Oracle
    ``||`` ignores NULL), non-text arguments through X10; PostgreSQL CONCAT is right (it ignores NULL), only bit,
    money, float, date and uniqueidentifier arguments need X10 and a long result the cut (``_concat_result``).
    (CONCAT_WS is S13: ``exp.ConcatWs`` is a subclass of ``exp.Concat``.)"""
    if made(node) or isinstance(node, exp.ConcatWs):
        return None
    parts = list(node.expressions)
    if refuse_jsonb(node, parts, rc):
        return None
    if rc.oracle:
        texts = [text_arg(p, rc, "S12") for p in parts]
        chain = dpipe([paren(p) if isinstance(p, exp.Binary) else p for p in texts])
        return own(chain, "S12", _concat_type(texts).sql(dialect="tsql"), nonnull=True)  # a NULL part is ''
    changed = False
    for part in parts:
        if _postgres_text_differs(part) and (kind_of(part) == "other" or to_text(part.copy(), rc) is not None):
            wrap_in_place(part, lambda p: text_arg(p, rc, "S12"))
            changed = True
    if changed:
        set_type(node, _concat_type(list(node.expressions)))
        rc.applied("S12")
    tsql = _concat_type(list(node.expressions)).sql(dialect="tsql")
    chain = own(node.copy(), "S12", tsql, nonnull=True)
    cut = _concat_result(chain, node.expressions, rc)
    return None if cut is chain else own(cut, "S12", tsql, nonnull=True)


def s13_concat_ws(node, rc):
    """S13: CONCAT_WS(sep, ..) skips NULL arguments and reads a NULL separator as ``''``. Oracle ``SUBSTR(CASE WHEN a
    IS NOT NULL THEN sep || a END || .., NVL(LENGTH(sep), 0) + 1)``; PostgreSQL ``CONCAT_WS(COALESCE(sep, ''), a, b,
    ..)`` (COALESCE only for a non-literal separator; none on the arguments)."""
    if made(node) or len(node.expressions) < 2:
        return None
    separator, args = node.expressions[0], list(node.expressions[1:])
    if refuse_kinds(node, NOT_NUMBER_KINDS, {"the separator": separator}, rc) or refuse_jsonb(node, node.expressions, rc):
        return None
    separator = text_arg(separator, rc, "S13")
    tsql = _concat_type(args + [separator]).sql(dialect="tsql")
    if rc.oracle:
        values = [text_arg(a, rc, "S13") for a in args if not null_literal(a)]
        if not values:
            return typed_null(rc, tsql)
        pieces = []
        for value in values:
            joined = dpipe([separator.copy(), paren(value.copy())])
            pieces.append(joined if is_literal(value) else case([(not_null(value), joined)]))
        sep_text = literal_text(separator)
        if sep_text is not None:
            skip = num(len(sep_text) + 1)
        elif null_literal(separator):
            skip = num(1)
        else:
            skip = exp.Add(this=fn("NVL", fn("LENGTH", separator.copy()), num(0)), expression=num(1))
        return own(fn("SUBSTR", dpipe(pieces), skip), "S13", tsql, nonnull=True)  # all parts NULL: ''
    values = [text_arg(a, rc, "S13") if _postgres_text_differs(a) else a for a in args]
    parts = values + [separator] * max(len(values) - 1, 1)
    if null_literal(separator):
        separator = lit("")
    elif literal_text(separator) is None:
        separator = fn("COALESCE", separator, lit(""))
    return own(_concat_result(fn("CONCAT_WS", separator, *values), parts, rc), "S13", tsql)


def postgres_string_agg_sql(generator, node):
    """The PostgreSQL text of STRING_AGG. SQLGlot takes the first ORDER BY anywhere in the argument for the one of the
    aggregate; an ORDER BY of a nested query stays where it is here."""
    if not isinstance(node.this, exp.Order) and node.this.find(exp.Order) is not None:
        return generator.func("STRING_AGG", node.this, node.args.get("separator"))
    return groupconcat_sql(generator, node, func_name="STRING_AGG", within_group=False)


def s14_string_agg(node, rc):
    """S14: STRING_AGG(x, sep) [WITHIN GROUP (ORDER BY ..)]: Oracle ``LISTAGG(to_text(x), sep) WITHIN GROUP (ORDER BY
    <order> or NULL)`` (W16: 4,000 bytes); PostgreSQL ``STRING_AGG(CAST(x AS TEXT), sep ORDER BY ..)`` for a non-text
    x (X10 forms for money, float, bit and dates). A type without an X10 text (time, datetimeoffset) is R25."""
    if made(node):
        return None
    value, order = node.this, None
    if isinstance(value, exp.Order):
        order = [o for o in value.expressions]
        value = value.this
    separator = node.args.get("separator") or lit(",")
    if refuse_kinds(node, NOT_TEXT_KINDS, {"the separator": separator}, rc):
        return None
    has_text = value_kind(value) in ("text", "null", None)
    if rc.postgres and has_text:
        return None
    text = to_text(value, rc)
    if (text is None or text is value) and not has_text:
        rc.refuse("R25", node=node, detail="STRING_AGG of a %s value; CONVERT it to varchar" % dtype_text(
            sql_type(value)))
        return None
    if rc.oracle:
        text = text or value
        if text is not value:
            rc.applied("X10")
        return own(aggregate_text(text, separator, order, rc), "S14", "nvarchar(max)")
    rc.applied("X10")
    if order is not None:
        node.this.set("this", text)
    else:
        node.set("this", text)
    set_type(node, "nvarchar(max)")
    rc.applied("S14")
    return None


# -- S15 QUOTENAME, S16 FORMAT, S17 STR ------------------------------------------------------------------------------

def s15_quotename(node, rc):
    """S15: QUOTENAME(s [, q]) with a literal q (else R38): ``CASE WHEN s IS NULL OR LENGTH(s) > 128 THEN NULL ELSE '['
    || REPLACE(s, ']', ']]') || ']' END`` (PostgreSQL: ``||`` keeps NULL, no IS NULL test); the pairs '', "", (),
    <>, {}, ``; another q gives NULL."""
    if made(node) or tsql_name(node) != "QUOTENAME" or len(node.expressions) not in (1, 2):
        return None
    s = node.expressions[0]
    quote = node.expressions[1] if len(node.expressions) == 2 else lit("[")
    text = literal_text(quote)
    if text is None and not null_literal(quote):
        rc.refuse("R38", node=node)
        return None
    if null_literal(s) or text is None or text[:1] not in QUOTE_PAIRS:
        return typed_null(rc, "nvarchar(258)")
    left, right = QUOTE_PAIRS[text[:1]]
    s = text_arg(s, rc, "S15")
    body = dpipe([lit(left), fn("REPLACE", s.copy(), lit(right), lit(right + right)), lit(right)])
    too_long = compare(exp.GT, fn("LENGTH", s.copy()), num(128))
    test = exp.or_(is_null(s), too_long) if rc.oracle and not is_literal(s) else too_long
    return own(case([(test, exp.Null())], body), "S15", "nvarchar(258)", strict=is_literal(s))  # > 128: NULL


# -- S18 CHAR / ASCII, S19 NCHAR / UNICODE ---------------------------------------------------------------------------

def cp1252_to_unicode(n):
    """``CASE WHEN n BETWEEN 0 AND 127 OR n BETWEEN 160 AND 255 THEN n ELSE CASE n WHEN 128 THEN 8364 .. END END``."""
    inner = case([(num(byte), num(code)) for code, byte in sorted(CP1252.items(), key=lambda item: item[1])],
                 subject=n.copy())
    return case([(exp.or_(exp.Between(this=n.copy(), low=num(0), high=num(127)),
                          exp.Between(this=n.copy(), low=num(160), high=num(255))), n.copy())], inner)


def unicode_to_cp1252(u):
    """``CASE WHEN u IS NULL THEN NULL WHEN u < 128 OR u BETWEEN 160 AND 255 THEN u ELSE CASE u WHEN 8364 THEN 128 ..
    ELSE 63 END END`` (63 is '?', the SQL Server replacement character)."""
    inner = case([(num(code), num(byte)) for code, byte in sorted(CP1252.items())], num(63), subject=u.copy())
    return case([(is_null(u.copy()), exp.Null()),
                 (exp.or_(compare(exp.LT, u.copy(), num(128)), exp.Between(this=u.copy(), low=num(160),
                                                                             high=num(255))), u.copy())], inner)


def s18_char(node, rc):
    """S18: CHAR(n) uses code page 1252 (CHAR(128) = '€', CHAR(256) is NULL): a literal 0-127 is ``CHR(n)``; else
    Oracle ``CASE WHEN n BETWEEN 0 AND 127 THEN CHR(n) ELSE TO_CHAR(NCHR(cp1252_to_unicode(n))) END``, PostgreSQL
    ``CHR(cp1252_to_unicode(n))`` (W24 above 127). CHAR(0) is the NUL character on SQL Server (LEN 1, ASCII 0), which
    PostgreSQL text cannot hold (CHR(0) raised 'null character not permitted'): a constant 0 is R25 there
    (``nul_refusal``)."""
    if made(node) or len(node.expressions) != 1:
        return None
    n = folded_number(node.expressions[0])
    if null_literal(n):
        return typed_null(rc, "varchar(1)")
    value = literal_int(n)
    if nul_refusal(node, value, rc):
        return None
    if value is not None and 0 <= value <= 127:
        return own(fn("CHR", num(value)), "S18", "varchar(1)", strict=True)
    if value is not None and not 0 <= value <= 255:
        return typed_null(rc, "varchar(1)")
    rc.warn("W24", rule="S18")
    if rc.oracle:
        new = case([(exp.Between(this=n.copy(), low=num(0), high=num(127)), fn("CHR", n.copy()))],
                   fn("TO_CHAR", fn("NCHR", cp1252_to_unicode(n))))
    else:
        new = fn("CHR", cp1252_to_unicode(n))
    return own(new, "S18", "varchar(1)", strict=value is not None)  # n > 255: NULL


def first_char_code(node):
    """(code point of the first character, national) of a string literal, or (None, None)."""
    text = literal_text(node)
    if text is None:
        return None, None
    return (ord(text[0]) if text else -1), unicode_text(node)


def _first_code(text, rc):
    if rc.oracle:
        return fn("ASCII", fn("TO_NCHAR", fn("SUBSTR", text, num(1), num(1))))
    return fn("NULLIF", fn("ASCII", text), num(0))


def s18_ascii(node, rc):
    """S18: ASCII(s) gives the code page 1252 byte of the first character (ASCII(N'陈') = 63, ASCII('') is NULL):
    Oracle ``unicode_to_cp1252(ASCII(TO_NCHAR(SUBSTR(s, 1, 1))))``, PostgreSQL ``unicode_to_cp1252(NULLIF(ASCII(s),
    0))`` (W24: above 127 SQL Server uses best-fit characters too). A literal below 128 folds."""
    if made(node):
        return None
    s = node.this
    if null_literal(s):
        return typed_null(rc, "int")
    code, _national = first_char_code(s)
    if code == -1:
        return typed_null(rc, "int")
    if code is not None and code < 128:
        return own(num(code), "S18", "int")
    s = text_arg(s, rc, "S18")
    rc.warn("W24", rule="S18")
    return own(unicode_to_cp1252(_first_code(s, rc)), "S18", "int", strict=rc.oracle)


def nul_refusal(node, value, rc):
    """R25 on PostgreSQL for CHAR(0) and NCHAR(0) of a constant 0 (``value``,
    the literal or folded integer of the argument), the NUL character that PostgreSQL text cannot hold. True when it
    refused."""
    if value != 0 or not rc.postgres:
        return False
    rc.refuse("R25", node=node, detail="%s(0) is the NUL character, which PostgreSQL text cannot hold"
              % (tsql_name(node) or "CHAR"))
    return True


HIGH_HALVES = range(0xD800, 0xDC00)
LOW_HALVES = range(0xDC00, 0xE000)


def _half(node, halves):
    if isinstance(node, exp.Anonymous) and tsql_name(node) == "NCHAR" and len(node.expressions) == 1 and not made(node):
        value = literal_int(node.expressions[0])
        if value is not None and value in halves:
            return value
    return None


def national_literal(text, tsql, rc):
    node = set_type(exp.National(this=text), tsql)
    return l04_nchar(node, rc) or node


def s19_surrogate_pairs(root, rc):
    for node in list(root.find_all(exp.Add, exp.DPipe)):
        before, low = node.this, _half(node.expression, LOW_HALVES)
        last = before.expression if isinstance(before, (exp.Add, exp.DPipe)) else before
        high = _half(last, HIGH_HALVES) if low is not None else None
        if high is None:
            continue
        char = chr(0x10000 + (high - HIGH_HALVES.start) * 0x400 + low - LOW_HALVES.start)
        pair = national_literal(char, "nvarchar(2)", rc)
        rc.applied("S19")
        if last is before:
            if node is root:
                return pair
            node.replace(pair)
        else:
            node.set("this", before.this)
            node.set("expression", pair)
    return None


def s19_nchar(node, rc):
    """S19: NCHAR(n): Oracle ``NCHR(n)``, PostgreSQL ``CHR(n)`` (``CASE WHEN n BETWEEN 0 AND 65535 THEN .. END`` for a
    value that is not a constant). A constant outside 0 to 65535 is NULL, a constant half
    of a surrogate pair is R25 (no target has this character) and NCHAR(0) is R25 on PostgreSQL (``nul_refusal``)."""
    if made(node) or tsql_name(node) != "NCHAR" or len(node.expressions) != 1:
        return None
    n = folded_number(node.expressions[0])
    if null_literal(n):
        return typed_null(rc, "nvarchar(1)")
    value = literal_int(n)
    if value is not None and not 0 <= value <= 0xFFFF:
        return typed_null(rc, "nvarchar(1)")
    if value is not None and 0xD800 <= value <= 0xDFFF:
        rc.refuse("R25", node=node, detail="NCHAR(%d) is one half of a surrogate pair, which a text of the target "
                                           "cannot hold; write the character as N'..'" % value)
        return None
    if nul_refusal(node, value, rc):
        return None
    new = fn("NCHR" if rc.oracle else "CHR", n)
    if value is not None:
        return own(new, "S19", "nvarchar(1)", strict=True)
    return own(case([(exp.Between(this=n.copy(), low=num(0), high=num(0xFFFF)), new)]), "S19", "nvarchar(1)",
               strict=False)


def s19_unicode(node, rc):
    """S19: UNICODE(s): Oracle ``ASCII(TO_NCHAR(SUBSTR(s, 1, 1)))`` (SQLGlot's ASCII(UNISTR(s)) reads backslash
    escapes), PostgreSQL ``NULLIF(ASCII(s), 0)`` (ASCII('') is 0 there). A Unicode literal or one below 128 folds (a
    character above U+FFFF to its first UTF-16 unit). A run-time value above 65535 gives that unit too: PostgreSQL
    from the code point, Oracle from the four bytes of the AL16UTF16 character. Under a collation with supplementary
    characters (``pairs_are_characters``) it is the code point on both."""
    if made(node):
        return None
    s = node.this
    if null_literal(s):
        return typed_null(rc, "int")
    text = _binary_text(s, True)
    if text is not None:
        rc.applied("X10")
        s = exp.National(this=text)
    code, national = first_char_code(s)
    if code == -1:
        return typed_null(rc, "int")
    if code is not None and (code < 128 or national):
        return own(num(code if code <= 0xFFFF else 0xD800 + (code - 0x10000) // 0x400), "S19", "int")
    wide = unicode_text(s) or sql_type(s) is None
    code_point = wide and pairs_are_characters(s, rc)
    s = text_arg(s, rc, "S19")
    new = _first_code(s, rc)
    if rc.oracle:
        above = fn("TRUNC", exp.Div(this=new.copy(), expression=num(0x10000)))
        if code_point:
            high = exp.Mul(this=paren(exp.Sub(this=above, expression=num(0xD800))), expression=num(0x400))
            low = exp.Add(this=high, expression=fn("MOD", new.copy(), num(0x10000)))
            above = exp.Add(this=low, expression=num(0x10000 - 0xDC00))
    else:
        above = paren(exp.Sub(this=new.copy(), expression=num(0x10000)))
        above = exp.Add(this=num(0xD800), expression=exp.Div(this=above, expression=num(0x400), typed=True))
    if wide and not (code_point and rc.postgres):
        new = case([(compare(exp.GT, new.copy(), num(0xFFFF)), above)], new)
    return own(new, "S19", "int", strict=rc.oracle)  # UNICODE('') is NULL


# -- S20 SOUNDEX, S21 TRANSLATE --------------------------------------------------------------------------------------

def s20_soundex(node, rc):
    """S20: SOUNDEX(s) stops at the first non-letter, keeps an accented first letter and gives '0000' when the first
    character is not a letter (Oracle SOUNDEX skips non-letters; PostgreSQL needs fuzzystrmatch, not in Odoo):
    ``w = REGEXP_SUBSTR(s, '^[A-Za-zÀ-ÖØ-öø-ÿ]+')``; ``CASE WHEN s IS NULL THEN NULL WHEN w IS NULL THEN '0000'
    ELSE SUBSTR(UPPER(SUBSTR(w, 1, 1)) || REPLACE(SUBSTR(<codes of w with runs merged>, 2), '0', '') || '000', 1, 4)
    END``."""
    if made(node):
        return None
    s = node.this
    if null_literal(s):
        return typed_null(rc, "varchar(4)")
    s = text_arg(s, rc, "S20")
    letters = "^[%s]+" % LATIN1_LETTERS

    def word():
        if rc.oracle:
            return fn("REGEXP_SUBSTR", s.copy(), lit(letters))
        return fn("SUBSTRING", s.copy(), lit(letters))

    flags = [] if rc.oracle else [lit("g")]
    codes = fn("TRANSLATE", fn("UPPER", word()), lit(SOUNDEX_FROM), lit(SOUNDEX_TO))
    codes = fn("REGEXP_REPLACE", codes, lit("[^0-9]"), lit("0"), *flags)
    codes = fn("REGEXP_REPLACE", codes, lit("([0-9])\\1+"), lit("\\1"), *[f.copy() for f in flags])
    head = fn("UPPER", substr(word(), num(1), num(1), rc))
    tail = fn("REPLACE", substr(codes, num(2), rc=rc), lit("0"), lit(""))
    padded = dpipe([head, tail, lit("000")])
    code = fn("SUBSTR", padded, num(1), num(4)) if rc.oracle else fn("LEFT", padded, num(4))
    new = case([(is_null(s.copy()), exp.Null()), (is_null(word()), lit("0000"))], code)
    return own(new, "S20", "varchar(4)", strict=True)


def s21_translate(node, rc):
    """S21: TRANSLATE(s, from, to) is case-insensitive: the other case of each letter is added to from with its target
    repeated (``'abc', 'xyz'`` -> ``'aAbBcC', 'xxyyzz'``; a column ``from || UPPER(from) || LOWER(from)``, ``to || to ||
    to``)."""
    if made(node):
        return None
    s, source, target = node.this, node.args.get("from_"), node.args.get("to")
    if source is None or target is None:
        return None
    tsql = result_text_type(s, others=(target,))
    if unicode_text(source) and not tsql.startswith("n") and tsql_name(node.parent) == "DATALENGTH":
        rc.refuse("R25", node=node, detail="DATALENGTH of a TRANSLATE whose second argument alone is Unicode (the type "
                                           "of its result is not measured; CAST the result)")
    if any(null_literal(a) for a in (s, source, target)):
        return typed_null(rc, tsql)
    exact = search_collation(node, (s, source, target), rc) != "ci"
    if refuse_kinds(node, NOT_TEXT_KINDS, {"argument 2": source, "argument 3": target}, rc):
        return None
    s = text_arg(s, rc, "S21")
    source_text, target_text = literal_text(source), literal_text(target)
    if source_text is not None and target_text is not None and len(source_text) != len(target_text):
        rc.refuse("R25", node=node, detail="TRANSLATE with a second and third argument of different lengths (SQL "
                                           "Server error 9828)")
        return None
    if source_text == "":
        return own(s, "S21", tsql) if s is not node.this else s
    if source_text is not None and target_text is not None:
        frm, to = [], []
        for a, b in zip(source_text, target_text):
            for variant in [a] if exact else case_variants(a):
                if variant not in frm:
                    frm.append(variant)
                    to.append(b)
        new = fn("TRANSLATE", s, lit("".join(frm)), lit("".join(to)))
    else:
        frm, to = source.copy(), target.copy()
        if not exact:
            frm = dpipe([frm, fn("UPPER", source.copy()), fn("LOWER", source.copy())])
            to = dpipe([to, target.copy(), target.copy()])
        new = fn("TRANSLATE", s, frm, to)
        # SQL Server raises 9828 when the lengths differ (Oracle and PostgreSQL drop the extra characters)
        unequal = compare(exp.NEQ, fn("LENGTH", source.copy()), fn("LENGTH", target.copy()))
        new = case([(unequal, raise_argument(source.copy(), rc))], new)
    return own(new, "S21", tsql, strict=True)


# -- S22 STRING_SPLIT ------------------------------------------------------------------------------------------------

def _string_split_call(node):
    """The STRING_SPLIT call of a FROM table or a CROSS / OUTER APPLY, else None."""
    call = node.this
    if isinstance(call, exp.Anonymous) and (call.name or "").upper() == "STRING_SPLIT":
        return call
    return None


def s22_string_split(node, rc):
    """S22: STRING_SPLIT(s, sep [, 1]) in FROM or CROSS APPLY. Oracle: the derived table ``(SELECT REGEXP_SUBSTR(s,
    '(.*?)(' || esc(sep) || '|\\z)', 1, LEVEL, 'n', 1) AS value [, LEVEL AS ordinal] FROM dual WHERE s IS NOT NULL
    CONNECT BY LEVEL <= REGEXP_COUNT(s, esc(sep), 1, 'c') + 1)`` (CROSS APPLY stays); PostgreSQL
    ``REGEXP_SPLIT_TO_TABLE(s, esc(sep)) [WITH ORDINALITY] AS t(value [, ordinal])``. A column list on the alias is
    R25: SQL Server raises Msg 195 for it. A separator with a letter
    matches without case (flags ``in`` / ``i``). The Oracle items have the types of the STRING_SPLIT
    outputs, the types that a column reading them had before this rule (its binding); the PostgreSQL function keeps
    them as T-SQL type texts (``SPLIT_TYPES``) for ``tsql_outputs._split_columns``."""
    if made(node):
        return None
    call = _string_split_call(node)
    if call is None or not 2 <= len(call.expressions) <= 3:
        return None
    alias = node.args.get("alias")
    if isinstance(alias, exp.TableAlias) and alias.columns:
        rc.refuse("R25", node=node, detail="STRING_SPLIT with a column list on its alias (Msg 195 on SQL Server); read "
                                           "the columns value and ordinal")
        return None
    s, separator = call.expressions[0], call.expressions[1]
    ordinal = False
    if len(call.expressions) == 3:
        flag = literal_int(call.expressions[2])
        if flag not in (0, 1):
            rc.refuse("R25", node=node, detail="STRING_SPLIT with an enable_ordinal argument that is not 0 or 1")
            return None
        ordinal = flag == 1
    sep_text = literal_text(separator)
    if null_literal(separator) or sep_text is not None and len(sep_text.encode("utf-16-le")) != 2 \
            or refuse_kinds(call, NOT_TEXT_KINDS, {"the separator": separator}, rc):
        rc.refuse("R25", node=node, detail="STRING_SPLIT with a separator that is not one character (Msg 214 on SQL "
                                           "Server)")
        return None
    s = text_arg(s, rc, "S22")
    insensitive = (sep_text is None or has_letters(sep_text)) and search_collation(
        call, call.expressions[:2], rc) == "ci"
    escaped = lit(re_escape(sep_text)) if sep_text is not None else runtime_escape(separator.copy(), rc)
    outputs = tsql_binding.function_outputs(call)
    names = [ident(name) for name in outputs]
    types = [split_output_type(call, (), name) for name in outputs]
    alias_name = alias.this if isinstance(alias, exp.TableAlias) and alias.this is not None else None
    if rc.oracle:
        if sep_text is not None:
            pattern = lit("(.*?)(" + re_escape(sep_text) + r"|\z)")
        else:
            pattern = dpipe([lit("(.*?)("), escaped.copy(), lit(r"|\z)")])
        value = fn("REGEXP_SUBSTR", s.copy(), pattern, num(1), level(), lit("in" if insensitive else "n"), num(1))
        set_type(value, types[0] if types[0] is not None else result_text_type(call.expressions[0]))
        items = [exp.Alias(this=value, alias=names[0])]
        if ordinal:
            items.append(exp.Alias(this=set_type(level(), types[1]), alias=names[1]))
        count = fn("REGEXP_COUNT", s.copy(), escaped, num(1), lit("i" if insensitive else "c"))
        select = exp.Select(expressions=items)
        select.set("from_", exp.From(this=dual()))
        if not is_literal(s) or null_literal(s):  # STRING_SPLIT(NULL, ..) has no rows (CONNECT BY gives one)
            select.set("where", exp.Where(this=not_null(s.copy())))
        select.set("connect", exp.Connect(connect=compare(exp.LTE, level(), exp.Add(this=count, expression=num(1)))))
        if isinstance(node, exp.Lateral):
            # the APPLY keeps its alias; the generator of the APPLY is Q07's (CROSS APPLY stays on Oracle)
            node.set("this", own(exp.Subquery(this=select), "S22"))
            rc.applied("S22")
            return None
        table_alias = exp.TableAlias(this=alias_name) if alias_name is not None else None
        return keep_place(node, own(exp.Subquery(this=select, alias=table_alias), "S22"))
    args = [s, escaped] + ([lit("i")] if insensitive else [])
    args[0] = _postgres_char_padded(s)
    function = fn("REGEXP_SPLIT_TO_TABLE", *args)
    function.meta[SPLIT_TYPES] = tuple(t.sql(dialect="tsql") if t is not None else None for t in types)
    table_alias = exp.TableAlias(this=alias_name if alias_name is not None else ident("string_split"),
                                 columns=names)
    if isinstance(node, exp.Lateral):
        node.set("this", function)
        node.set("alias", table_alias)
        node.set("ordinality", ordinal)
        rc.applied("S22")
        return None
    table = exp.Table(this=function, alias=table_alias)
    if ordinal:
        table.set("ordinality", True)
    return keep_place(node, own(table, "S22"))


# -- S23 Oracle CLOB columns -----------------------------------------------------------------------------------------

def clob_fold(node, rc):
    """The CLOB side of a comparison under the SQL Server text rules: ``UPPER(RTRIM(c))``."""
    if rc.text_rules:
        return fn("UPPER", fn("RTRIM", node))
    return node


def s23_clob_compare(node, rc):
    """S23 (Oracle): a CLOB column compared with text (``c = 'x'``, ``c <> 'x'``): ``DBMS_LOB.COMPARE(c, TO_CLOB('x'))
    = 0`` (ORA-00932 otherwise), with the T02 fold ``UPPER(RTRIM(..))`` on both sides under the text rules. An UPDATE
    SET ``c = ..`` is an assignment, not a comparison."""
    if made(node) or is_assignment(node):
        return None
    for clob, other in ((node.this, node.expression), (node.expression, node.this)):
        if not is_clob(clob, rc) or is_clob(other, rc) or kind_of(other) not in ("text", None) \
                or null_literal(other):
            continue
        text = literal_text(other)
        if text is not None and rc.text_rules:
            other = lit(text.rstrip(" "))
        right = fn("TO_CLOB", other)
        left = clob_fold(clob, rc)
        if rc.text_rules:
            right = fn("UPPER", fn("RTRIM", right)) if text is None else fn("UPPER", right)
        comparison = fn("DBMS_LOB.COMPARE", left, right)
        cls = exp.EQ if isinstance(node, exp.EQ) else exp.NEQ
        return own(compare(cls, comparison, num(0)), "S23", "bit")
    return None


def s23_clob_cast(node, rc):
    """S23 (Oracle): CAST/CONVERT(clob AS varchar(n)) is ``DBMS_LOB.SUBSTR(c, n, 1)`` (CAST to VARCHAR2(n) raises
    ORA-22835); no length is 30; MAX keeps the CLOB. A CAST to char(n), which pads, stays with X09."""
    if made(node) or is_parser_text_cast(node):
        return None
    value, to, safe, style = cast_parts(node)
    if to is None or to.this not in TEXT_TYPES or to.this in (T.CHAR, T.NCHAR) or style is not None \
            or not is_clob(value, rc):
        return None
    tsql, length = _text_target(to)
    if length == "max":
        return value
    return own(lob_text(node, value, length), "S23", tsql)


def s23_clob_group(node, rc):
    """S23 (Oracle): a CLOB in a DISTINCT select list or in GROUP BY: ``TO_CHAR(c)`` (the select item keeps the column
    name as its alias); ORA-22835 above 4,000 characters."""
    if not (node.args.get("distinct") or node.args.get("group")):
        return None
    changed = False
    group = node.args.get("group")
    grouped = []
    if group is not None:
        for item in group.expressions:
            if is_clob(item, rc):
                grouped.append(item.sql(dialect="tsql").lower())
                wrap_in_place(item, lambda c: own(fn("TO_CHAR", c), "S23", "nvarchar(4000)"))
                changed = True
    for item in list(node.expressions):
        column = item.this if isinstance(item, exp.Alias) else item
        if not is_clob(column, rc):
            continue
        if not node.args.get("distinct") and column.sql(dialect="tsql").lower() not in grouped:
            continue
        if isinstance(item, exp.Alias):
            wrap_in_place(column, lambda c: own(fn("TO_CHAR", c), "S23", "nvarchar(4000)"))
        else:
            name = column.name
            wrap_in_place(column, lambda c: exp.Alias(this=own(fn("TO_CHAR", c), "S23", "nvarchar(4000)"),
                                                      alias=free_ident(name, "oracle", "alias")))
        changed = True
    if changed:
        rc.applied("S23")
    return None


def s23_clob_order(node, rc):
    """S23 (Oracle): ORDER BY a CLOB column uses ``DBMS_LOB.SUBSTR(c, 4000, 1)`` (W17)."""
    if made(node.this) or not is_clob(node.this, rc):
        return None
    rc.warn("W17", rule="S23")
    wrap_in_place(node.this, lambda c: own(fn("DBMS_LOB.SUBSTR", c, num(4000), num(1)), "S23", "nvarchar(4000)"))
    rc.applied("S23")
    return None


# -- W01: '' data and '' results on Oracle ------------------------------------------------------------------------

def s24_string_escape(node, rc):
    """S24: ``STRING_ESCAPE(text, 'json')`` has no
    translation. Neither target has the function or its JSON escape table, and the call went to the target as it was
    (invalid SQL on both): it is refused with a reason (R25)."""
    if tsql_name(node) != "STRING_ESCAPE":
        return None
    rc.refuse("R25", node=node, detail="STRING_ESCAPE has no translation: PostgreSQL and Oracle have no function "
                                       "with its JSON escape rules; escape the text in the script (REPLACE)")
    return None


NO_TARGET_FUNCTIONS = {
    "DIFFERENCE": "Oracle has no DIFFERENCE, and PostgreSQL has it only in the fuzzystrmatch extension",
    "ISJSON": "neither target has the JSON test of SQL Server",
    "CRYPT_GEN_RANDOM": "neither target has a function for its random bytes",
    "FORMATMESSAGE": "neither target has its message formats",
    "COMPRESS": "neither target writes the GZIP value of SQL Server",
    "ERROR_MESSAGE": "neither target has the error state of a CATCH block",
    "COL_LENGTH": "neither target gives the byte length of a column definition",
    "DATETIMEOFFSETFROMPARTS": "neither target builds a value from its offset parts",
    "CONTEXT_INFO": "neither target has the context information of a SQL Server session",
}
JSON_FUNCTIONS = {
    exp.JSONExtractScalar: ("JSON_VALUE", "the path, type and error rules of SQL Server are not tested for it"),
    exp.JSONExtract: ("JSON_QUERY", "the path, type and error rules of SQL Server are not tested for it"),
}
ONE_TARGET_FUNCTIONS = {
    "oracle": {
        exp.SessionUser: ("SESSION_USER", "Oracle has no SESSION_USER; write USER_NAME()"),
        **JSON_FUNCTIONS,
    },
    "postgres": JSON_FUNCTIONS,
}
NO_TARGET_NODES = (exp.Anonymous, exp.Compress, exp.Column, *{c for t in ONE_TARGET_FUNCTIONS.values() for c in t})


def _bare_user(node):
    """True for the T-SQL niladic function USER: an unquoted, unqualified name USER (a keyword of SQL Server, never
    a column there)."""
    return isinstance(node, exp.Column) and not node.table and isinstance(node.this, exp.Identifier) \
        and not node.this.quoted and node.name.upper() == "USER"


JSON_PATH = re.compile(r"(?:lax )?\$((?:\.[A-Za-z_][A-Za-z0-9_]*)+)")
JSON_VALUE_LENGTH = 4000


class JsonNumber(str):
    pass


def _first_keys(pairs):
    return dict(reversed(pairs))


def _no_json(text):
    raise ValueError(text)


def constant_json_value(node, rc):
    text, path = literal_text(node.this), JSON_PATH.fullmatch(literal_text(node.expression) or "")
    if text is None or path is None:
        return None
    try:
        value = json.loads(text, object_pairs_hook=_first_keys, parse_int=JsonNumber, parse_constant=_no_json)
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, dict):
        return None
    for key in path.group(1).split(".")[1:]:
        value = value.get(key) if isinstance(value, dict) else None
    if value is None or isinstance(value, (dict, list)):
        return typed_null(rc, "nvarchar(%d)" % JSON_VALUE_LENGTH)
    if not isinstance(value, str) or text_units(value) > JSON_VALUE_LENGTH or "\0" in value \
            or any("\ud800" <= c <= "\udfff" for c in value) or rc.oracle and not value:
        return None
    return national_literal(str(value), "nvarchar(%d)" % JSON_VALUE_LENGTH, rc)


def s25_no_target_function(node, rc):
    """S25: a T-SQL
    function that neither target has (``NO_TARGET_FUNCTIONS``) went to the target as it was written, which is invalid
    SQL there: it is refused with a reason (R25), as STRING_ESCAPE (S24). Measured on the
    engines: DATETIMEOFFSETFROMPARTS and CONTEXT_INFO() reached both targets as written (ORA-00904,
    UndefinedFunction), the niladic USER reached them as a quoted column, and on Oracle SESSION_USER does not exist.
    JSON_VALUE and JSON_QUERY are refused on both targets: the SQLGlot forms read ``lax`` and ``strict`` as a key, give
    a value where the lax mode gives NULL (JSON_VALUE of an object, JSON_QUERY of a scalar) and take no text column
    (``ONE_TARGET_FUNCTIONS``). JSON_VALUE of a constant is folded (``constant_json_value``). The Odoo profile makes its
    JSONExtractScalar nodes after this rule."""
    if made(node) or node.meta_get("tsql_raw"):
        return None
    folded = constant_json_value(node, rc) if isinstance(node, exp.JSONExtractScalar) else None
    if folded is not None:
        return folded
    if isinstance(node, exp.Column):
        if _bare_user(node):
            rc.refuse("R25", node=node, detail="USER has no translation: neither target reads the niladic USER of "
                                               "SQL Server; write USER_NAME()")
        return None
    one = ONE_TARGET_FUNCTIONS.get(rc.target, {}).get(type(node))
    if one is not None:
        rc.refuse("R25", node=node, detail="%s has no translation on %s: %s" % (one[0], rc.target, one[1]))
        return None
    name = "COMPRESS" if isinstance(node, exp.Compress) else tsql_name(node)
    reason = NO_TARGET_FUNCTIONS.get(name or "")
    if reason is None:
        return None
    rc.refuse("R25", node=node, detail="%s has no translation: %s" % (name, reason))
    return None


TEXT_FUNCTIONS = (exp.Upper, exp.Lower, exp.Initcap, exp.Substring, exp.Trim, exp.Length, exp.Left, exp.Right,
                  exp.Replace, exp.StrPosition, exp.Repeat, exp.Space, exp.Reverse, exp.Translate, exp.Soundex,
                  exp.Concat, exp.GroupConcat, exp.Stuff, exp.Ascii, exp.Unicode, exp.Anonymous, exp.Lateral,
                  exp.Table)
# functions whose SQL Server result is '' for some non-empty arguments (SUBSTRING past the end, REPLICATE(s, 0),
# SPACE(0), TRIM of spaces, CONCAT(NULL, NULL), an empty STRING_SPLIT part ..): Oracle shows NULL there
EMPTY_RESULTS = (exp.Substring, exp.Left, exp.Right, exp.Repeat, exp.Space, exp.Replace, exp.Stuff, exp.Trim,
                 exp.Concat)
TEXT_ANONYMOUS = frozenset({"DATALENGTH", "PATINDEX", "QUOTENAME", "STRING_SPLIT"})


BINARY_VALUE_TYPES = (T.BINARY, T.VARBINARY, T.IMAGE, T.ROWVERSION)
BINARY_REFUSED = frozenset({"PATINDEX", "QUOTENAME", "STR", "NCHAR", "CHAR"})
BINARY_READERS = tuple(c for c in TEXT_FUNCTIONS if c not in (exp.Length, exp.Left, exp.Right)) + (
    exp.NumberToStr, exp.TimeToStr, exp.Chr)


BINARY_TEXT_READERS = frozenset({"CHARINDEX", "REPLACE", "STUFF", "REVERSE", "ASCII", "UNICODE", "CONCAT", "CONCAT_WS"})


def _read_as_binary(node):
    parent = node.parent
    while isinstance(parent, (exp.Paren, exp.Alias)):
        parent = parent.parent
    return isinstance(parent, exp.Select) or isinstance(parent, COMPARISONS) and not is_assignment(parent)


def s25_binary_argument(node, rc):
    """S25: R25 for a binary value as an argument of a text function. SQL Server reads its bytes as characters of code
    page 1252; Oracle reads the text of its hexadecimal digits and PostgreSQL the text ``\\x41``, or neither has the
    function for it. SUBSTRING of a binary value counts bytes and is right on PostgreSQL where no conversion reads its
    binary result. The functions of ``BINARY_TEXT_READERS`` read a binary literal as its text (``text_arg``)."""
    call = _string_split_call(node) if isinstance(node, (exp.Table, exp.Lateral)) else node
    if call is None or made(node) or isinstance(call, exp.Anonymous) and call is node \
            and tsql_name(node) not in BINARY_REFUSED:
        return None
    for value in call.iter_expressions():
        value = value.this if isinstance(value, exp.Order) else value
        dtype = sql_type(value)
        if dtype is None or dtype.this not in BINARY_VALUE_TYPES:
            continue
        if isinstance(node, exp.Substring) and rc.postgres and _read_as_binary(node):
            return None
        name = written_name(call).upper()
        if name in BINARY_TEXT_READERS and _binary_text(value, name == "UNICODE") is not None:
            continue
        rc.refuse("R25", node=node, detail="a binary value as an argument of %s; CONVERT it to varchar(n) first"
                  % written_name(call))
        return None
    return None


def w01_text_data(node, rc):
    """W01: on Oracle a string function sees NULL where SQL Server has '' (Oracle stores '' as NULL),
    and a SQL Server result '' shows as NULL. There is no fix for '' data, so the user sees W01 when a string
    function reads a nullable text column or can return '' (SUBSTRING, LEFT, RIGHT, REPLICATE, SPACE, REPLACE, STUFF,
    TRIM, CONCAT, CONCAT_WS, STRING_SPLIT). The rule only warns. The subject of a null-safe L06 blank test
    (``ISNULL(SUBSTRING(x, 1, 2), '') = ''`` is ``RTRIM(SUBSTR(x, 1, 2)) IS NULL``, mark ``tsql_l06_blank_safe``) gives
    the SQL Server result for NULL and '' alike, so it gets no W01."""
    if node.meta_get("tsql_l06_blank_safe") or user_function(node):
        return None
    if isinstance(node, (exp.Anonymous, exp.Lateral, exp.Table)):
        call = node if isinstance(node, exp.Anonymous) else node.this
        name = (call.meta.get("tsql") or call.name or "").upper() if isinstance(call, exp.Anonymous) else ""
        if name not in TEXT_ANONYMOUS:
            return None
        if name == "STRING_SPLIT":
            rc.warn("W01", rule="S22")
            return None
        args = list(call.expressions)
    else:
        if isinstance(node, EMPTY_RESULTS):
            rc.warn("W01", rule="L06")
            return None
        args = [a for a in node.iter_expressions() if not isinstance(a, exp.DataType)]
    for arg in args:
        for column in [arg] if isinstance(arg, exp.Column) else arg.find_all(exp.Column):
            info = column_info(column, rc)
            if kind_of(column) == "text" and (info is None or info.nullable):
                rc.warn("W01", rule="L06")
                return None
    return None
