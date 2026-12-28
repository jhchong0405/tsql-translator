import re
from decimal import ROUND_HALF_UP, Decimal, localcontext
from fractions import Fraction

from sqlglot import exp

from . import tsql_names
from .tsql_assign import assignments
from .tsql_base import (DATE_TYPES, INT_RANGES, NUMERIC_TYPES, T, TEXT_TYPES, build_type, insert_columns,
                        is_default, is_real, keep_slot, literal_text, set_type, settle_write, table_info, text_length,
                        unparen, unwrap_query)
from .tsql_base import owner_type as tsql_type
from .tsql_facts import DECIMAL_TEXT, Raise, convert, one_space, read_number_text
from .tsql_nodes import MONEY_TRY_RANGE, TSQL_INT, _bare, null_constant, to_binary
from .tsql_numbers import _float_text_value, bit_text_flag
from .tsql_outputs import _leftmost_select, _output_name
from .tsql_rows import _push_names
from .tsql_types import ps_of, values_type
from .tsql_writes import (_alias, _col, _ident, _literal_number, _made, _number_literal, _target_table)

# -- M02 / M01 / M03: INSERT .. VALUES ------------------------------------------------------------------------------

# SQL Server data type precedence of the literal kinds (higher wins).
RANK = {"float": 9, "decimal": 7, "int": 3, "bit": 2.5, "nvarchar": 2, "varchar": 1}


def _null_cell(node):
    if isinstance(node, exp.Anonymous) and (node.name or "").upper() in ("TO_BINARY_DOUBLE", "TO_BINARY_FLOAT"):
        node = node.expressions[0]
    return null_constant(node)


def _value_kind(node):
    """(kind, decimal value or text, scale) of one VALUES item, also in parentheses: kind "null", "int", "decimal",
    "float", "varchar", "nvarchar", or ("expr", T-SQL class)."""
    dtype = tsql_type(node)
    node = unparen(node)
    if isinstance(node, exp.Null) or is_default(node):
        return ("null", None, 0)  # no type of its own (DEFAULT takes the column default)
    number = _literal_number(node)
    if number is not None:
        text = _bare(node).name
        if re.search(r"[eE]", text):
            return ("float", number, 0)
        if "." in text:
            return ("decimal", number, len(text.split(".", 1)[1]))
        if -2147483648 <= number <= 2147483647:
            return ("int", number, 0)
        return ("decimal", number, 0)
    dtype = dtype or tsql_type(node)
    if literal_text(node) is not None and not (dtype is not None and dtype.this == T.UUID):
        return ("nvarchar" if isinstance(node, exp.National) else "varchar", node.name, 0)
    if isinstance(node, exp.Boolean):
        return ("bit", None, 0)
    if dtype is None:
        return ("expr", None, 0)
    kind = dtype.this
    cls = "numeric" if kind in NUMERIC_TYPES else "text" if kind in TEXT_TYPES else "date" if kind in DATE_TYPES \
        else "bit" if kind in (T.BIT, T.BOOLEAN) else str(kind)
    return ("expr", cls, 0)


def _bit_typed(node):
    """True for a number literal of the T-SQL type bit (the value of a bit variable, V01): next to bit expressions it
    is a bit value of the column. A number
    literal of a bit column is one too: X15 decides each value of a bit column, as SQL Server converts the union
    value (``VALUES (~@b), (1)`` stores 0 and 1, measured)."""
    dtype = tsql_type(node)
    return dtype is not None and dtype.this in (T.BIT, T.BOOLEAN)


def _class(kind):
    if kind in ("int", "decimal", "float"):
        return "numeric"
    if kind in ("varchar", "nvarchar"):
        return "text"
    return kind


def _decimal_text(text):
    return Decimal(text.replace(" ", "")) if re.fullmatch(DECIMAL_TEXT, one_space(text)) else None


def _o03_value(item):
    """The value of a written item: the value inside the ``jsonb_build_object('<key>', v)`` or the ``jsonb_set(..,
    '{<key>}', to_jsonb(v))`` that O03 wrote for a translated or company jsonb column of PostgreSQL, and inside the
    ``CAST(v AS TEXT)`` that O03 wrote there around a value that is not a text literal (a rule-made cast that no
    conversion lowered); else the item itself."""
    name = (item.name or "").lower() if isinstance(item, exp.Anonymous) and item.meta_get("tsql_raw") else ""
    if name == "jsonb_build_object":
        inner = item.expressions[1]
    elif name == "jsonb_set":
        inner = item.expressions[2]
        inner = inner.this if isinstance(inner, exp.Coalesce) else inner
        if not isinstance(inner, exp.Anonymous):
            return item
        inner = inner.expressions[0]
    else:
        return item
    if isinstance(inner, exp.Cast) and inner.meta_get("tsql_rule_made") and not inner.meta_get("tsql_lowered") \
            and not inner.meta_get("tsql_cast_src") and inner.to.this == T.TEXT \
            and _literal_number(inner.this) is not None:
        return inner.this
    return inner


def _union_ps(items, kinds, result):
    """(precision, scale) of the decimal type of a VALUES column whose rows are literals (``kinds`` of
    ``_value_kind``; ``result`` "decimal"), from the owner of the VALUES type (``tsql_types.values_type`` of the rows:
    an int literal is int there), measured on SQL Server 2022: ``(1.0),
    ('123456789012345678901234567890')`` is decimal(2,1) and raises Msg 8115, ``(1), (2.5), ('123')`` stores '123.0'.
    None for another result or when the owner gives no decimal type."""
    if result != "decimal":
        return None
    union = values_type([item for item, kind in zip(items, kinds) if kind[0] != "null"], written=True)
    return ps_of(union) if union is not None and union.this == T.DECIMAL else None


def m02_values_types(root, rc):
    """M02: SQL Server types each column of a multi-row VALUES by data type precedence over all rows
    (``(1), (2.5)`` into varchar stores '1.0'; ``('7'), (8)`` is int). The literals are rewritten to the value that
    SQL Server stores: a text target column gets the SQL Server text of the converted value, a numeric target the
    number. A column that mixes expressions of different types: R25. Both targets. Each value of a column that it
    reads is decided here (``settle_write``: the literal rows that the conversion point left to M02).

    A text converts to the union type of the column (``_union_ps``: the union owner
    ``tsql_types._precedence_type`` of the rows, where an int literal is int: the integral digits of the decimal
    literals, 10 with an int literal, the largest scale, the scale that gives way over 38 digits), so a text with
    more integral digits raises Msg 8115 and a text outside the int range of an int column raises Msg 248; the value
    of an O03 jsonb wrapper of PostgreSQL is the value inside it (``_o03_value``), and the rule
    settles the written value inside the wrapper too."""
    if not isinstance(root, exp.Insert) or not isinstance(root.args.get("expression"), exp.Values):
        return None
    rows = root.args["expression"].expressions
    if len(rows) < 2 or not all(isinstance(r, exp.Tuple) for r in rows):
        return None
    width = len(rows[0].expressions)
    if any(len(r.expressions) != width for r in rows):
        rc.refuse("R25", node=root, detail="the VALUES rows have different numbers of values")
        return None
    info = table_info(rc, _target_table(root.this))
    columns = insert_columns(root, info) if info is not None else None
    changed = False
    for j in range(width):
        target = columns[j] if columns is not None and j < len(columns) else None
        target_type = build_type(target.tsql) if target is not None and target.tsql else None
        changed |= _type_values_column(j + 1, [r.expressions[j] for r in rows], target_type, rc)
    if changed:
        rc.applied("M02")
    return None


def _mixed_problem(items, kinds, target_type):
    exprs = [k for k in kinds if k[0] == "expr"]
    literal = [(item, k) for item, k in zip(items, kinds) if k[0] not in ("null", "expr")]
    if not literal and len({item.sql(dialect="tsql") for item, k in zip(items, kinds) if k[0] == "expr"}) == 1:
        return None  # the same expression in every row (NEXT VALUE FOR seq): one type
    to_bit = target_type is not None and target_type.this in (T.BIT, T.BOOLEAN)
    classes = {k[1] for k in exprs} | {"bit" if _bit_typed(item) or (to_bit and _class(k[0]) == "numeric")
                                       else _class(k[0]) for item, k in literal}
    if len(classes) > 1 or None in classes:
        return "mixes expressions of different types"
    if literal and classes == {"numeric"} and (target_type is None or target_type.this not in NUMERIC_TYPES):
        return "mixes numeric expressions and literals for a column that is not numeric"
    return None


def _type_values_column(number, holders, target_type, rc):
    """M02 for the values ``holders`` of the VALUES column ``number``: True when a literal changed. A value that the
    conversion point left to M02 is settled only where its stored value is decided. An int longer than a varchar(n) or
    char(n) column is ``*`` there, as in SQL Server (Msg 8115 for nvarchar and nchar)."""
    items = [_o03_value(item) for item in holders]
    kinds = [_value_kind(item) for item in items]
    literal = {k[0] for k in kinds if k[0] not in ("null", "expr")}
    if literal and all(k[0] != "expr" or _null_cell(unparen(item)) for item, k in zip(items, kinds)):
        kinds = [("null", None, 0) if k[0] == "expr" else k for k in kinds]
    if any(k[0] == "expr" for k in kinds):
        problem = _mixed_problem(items, kinds, target_type)
        if problem:
            rc.refuse("R25", node=items[0], detail="VALUES column %d %s" % (number, problem))
        return False
    result = max(literal, key=lambda k: RANK.get(k, 0), default=None)
    to_text = target_type is not None and target_type.this in TEXT_TYPES
    if _class(result) != "numeric" or (not to_text and literal <= {"int", "decimal", "float"}):
        return False
    if result == "float":
        rc.refuse("R25", node=items[0], detail="VALUES column %d converts float values to text" % number)
        return False
    integral, scale = None, 0
    if result == "decimal":
        union = _union_ps(items, kinds, result)
        integral, scale = (union[0] - union[1], union[1]) if union is not None else (
            None, max(k[2] for k in kinds if k[0] in ("decimal", "int")))
    changed = False
    for holder, item, kind in zip(holders, items, kinds):
        if kind[0] == "null":
            continue
        value, problem = kind[1], None
        if _class(kind[0]) == "text":
            value, problem = _union_number(kind[1], result, integral, scale)
        if not problem and not to_text and target_type is not None:
            problem = _column_range_problem(value, result, target_type)
        if problem:
            rc.refuse("R25", node=item, detail="VALUES column %d: %s" % (number, problem))
            return False
        for written in {id(holder): holder, id(item): item}.values():
            settle_write(written, "M02", rc)
        with localcontext() as context:
            context.prec = 400
            text = str(int(value))
            if result == "decimal":
                text = format((value + 0).quantize(Decimal(1).scaleb(-scale), rounding=ROUND_HALF_UP), "f")
        if result == "int" and to_text and _star_for_int(text, target_type):
            text = "*"
        new = exp.Literal.string(text) if to_text else _number_literal(text)
        if new.sql(dialect="tsql") != item.sql(dialect="tsql"):
            item.replace(keep_slot(item, new))
            changed = True
    return changed


def _star_for_int(text, target_type):
    length = text_length(target_type)
    return target_type.this in (T.VARCHAR, T.CHAR) and isinstance(length, int) and len(text) > length


def _union_number(text, result, integral, scale):
    if result == "int":
        value = read_number_text(text, "int")
        if not isinstance(value, Raise):
            return Decimal(int(value)), None
        if value.msg == 248:
            return None, "SQL Server raises Msg 248 (the conversion of the varchar value '%s' overflowed an int " \
                "column, the type of the VALUES column)" % text[:40]
        return None, "SQL Server cannot convert '%s' to int" % text
    value = _decimal_text(text)
    if value is None:
        return None, "SQL Server cannot convert '%s' to decimal" % text
    with localcontext() as context:
        context.prec = 400
        rounded = value.quantize(Decimal(1).scaleb(-scale), rounding=ROUND_HALF_UP)
    if value != rounded:
        return None, "'%s' would be rounded" % text
    if integral is not None and rounded.copy_abs() >= Decimal(10) ** integral:
        return None, "SQL Server raises Msg 8115 (the value '%s' does not fit decimal(%d,%d), the type of the VALUES " \
            "column)" % (text[:40], integral + scale, scale)
    return value, None


def _column_range_problem(value, result, target_type):
    """Why SQL Server raises for the union value ``value`` (int or decimal) in a column of an integer or money type,
    or None. The target column can be wider: tinyint is SMALLINT or NUMBER(3), smallmoney NUMERIC(10,4)."""
    kind = target_type.this
    name = TSQL_INT.get(kind) or (MONEY_TRY_RANGE[kind][0] if kind in MONEY_TRY_RANGE else None)
    if name is None:
        return None
    found = convert(name, result, Fraction(value))
    if isinstance(found, Raise):
        return "SQL Server raises Msg %s (the value %s is out of the range of %s)" % (found.msg, format(value, "f"),
                                                                                      name)
    return None


# M02: a text literal that a write puts into a column of another type (INSERT VALUES, UPDATE SET, the UPDATE and
# INSERT of a MERGE). SQL Server converts the text to the column type (measured on SQL Server 2022); Oracle stores
# '' as NULL and rounds '12.5' into an int column, PostgreSQL raises for ''. The literal becomes the value that SQL
# Server stores:
#   column type        text                                          SQL Server stores      translation
#   int types          '', blanks, '+', '-'                          0                      0
#   int types          an integer with blanks or a sign ('- 5')      the integer            the number
#   int types          anything else ('12.5', '1 2', '1e3'), or      Msg 245 / 248          R25
#                      out of the range of the type
#   decimal            a number ('2.345', ' -1.5 ')                  rounded to the scale   the number (both targets
#                                                                                           round half away from zero)
#   decimal            '' or anything else                           Msg 8114               R25
#   money              '' / a number, also with a currency sign      0 / the number         0 / the number
#                      or thousands separators ('$5', '1,000.50')
#   money              anything else ('1e3', '(5)'), or out of the   Msg 235 / 8115         R25
#                      range of the type
#   float              '' / a number (also 1e2, 1d2, ' -5 ', '-.5')  0 / the number         0 / the number (with an
#                                                                                           exponent a float literal)
#   float              anything else ('-', '.', a blank after the    Msg 8114               R25
#                      sign: '- 5', '+ 5', '- 5e1'), or out of the
#                      range of float or real
#   bit                '', 'TRUE', 'FALSE' (any case), an integer    0 / 1 / 0 / 0 or 1     0 or 1 (PostgreSQL FALSE /
#                      (blanks may follow the sign: '- 1')                                  TRUE)
#   bit                anything else                                 Msg 245                R25
#   date, datetime,    '' (blanks)                                   1900-01-01             DATE '1900-01-01' /
#   datetime2, small-                                                                       TIMESTAMP '1900-01-01
#   datetime                                                                                00:00:00'
#   time, datetimeoff. ''                                            00:00:00 / 1900-01-01  R25 (not proven)
#   other non-text     ''                                            an error               R25
# Other texts into date and other non-text columns stay for the L and D rules; a text column takes any text. A literal
# in parentheses (``SET qty = ('')``) is converted as the bare literal.
# '' (or blanks) into a date column: SQL Server stores 1900-01-01 (measured: class_txt_date_blank); the typed literal
# is the same on both targets (the date and timestamp literals of the core, L01 / L06).
BLANK_DATES = {T.DATE: "DATE '1900-01-01'", T.DATETIME: "TIMESTAMP '1900-01-01 00:00:00'",
               T.DATETIME2: "TIMESTAMP '1900-01-01 00:00:00'", T.SMALLDATETIME: "TIMESTAMP '1900-01-01 00:00:00'"}


def _float_text(text, real, rc):
    """(node, None) of a text literal in a float or real column, or (None, reason). A text with an exponent, or with
    more digits than a NUMBER keeps, is a float literal, as the bare number is: 1e200 is no Oracle NUMBER."""
    state, number = _float_text_value(text, real)
    if state == "zero":
        return exp.Literal.number(0), None
    if state == "null":
        name = "real" if real else "float"
        return None, "SQL Server cannot convert '%s' to %s (Msg %s)" % (text, name, read_number_text(text, name).msg)
    literal = exp.Literal.number(number.lstrip("+-"))
    exact = "e" not in number.lower() and len(literal.name) <= 38
    value = literal if exact else set_type(literal, "float")
    if number.startswith("-"):
        value = exp.Neg(this=value)
    return (value if exact or not real else to_binary(value, rc, real=True)), None


def _text_value(dtype, text, rc):
    """(node, None) with the value that SQL Server stores for the text literal ``text`` written into a column of
    T-SQL type ``dtype``; (None, reason) for R25; (None, None) to leave the literal (the table above)."""
    kind = dtype.this
    name = dtype.sql(dialect="tsql")
    blank = not text.strip(" ")
    if kind in INT_RANGES:
        value = read_number_text(text, TSQL_INT[kind])
        if isinstance(value, Raise):
            return None, "SQL Server cannot convert '%s' to %s" % (text, name)
        return _number_literal(str(int(value))), None
    if kind == T.DECIMAL:
        value = _decimal_text(text)
        if value is None:
            return None, "SQL Server cannot convert '%s' to %s (Msg 8114)" % (text, name)
        return _number_literal(format(value, "f")), None
    if kind in MONEY_TRY_RANGE:
        value = read_number_text(text, MONEY_TRY_RANGE[kind][0])
        if isinstance(value, Raise):
            return None, "SQL Server cannot convert '%s' to %s (Msg %s%s)" % (
                text, MONEY_TRY_RANGE[kind][0], value.msg, "" if value.msg in (235, 293) else ": arithmetic overflow")
        plain = _decimal_text(text)
        if plain is None:
            plain = Decimal(int(value * 10000)).scaleb(-4).normalize()
        return _number_literal(format(plain, "f")), None
    if kind in (T.FLOAT, T.DOUBLE):
        return _float_text(text, is_real(dtype), rc)
    if kind == T.BIT:
        bit = bit_text_flag(text)
        if bit is None:
            return None, "SQL Server cannot convert '%s' to bit (Msg 245)" % text
        return (exp.Boolean(this=bit) if rc.postgres else exp.Literal.number(int(bit))), None
    if kind in TEXT_TYPES:
        return None, None
    if blank:
        if kind in BLANK_DATES:
            node = exp.Var(this=BLANK_DATES[kind])
            node.meta["tsql_raw"] = True
            return node, None
        if kind in DATE_TYPES or kind == T.TIME:
            return None, "'' into a %s column (SQL Server stores 1900-01-01 or 00:00:00; not proven for this type): " \
                "write the value" % dtype.sql(dialect="tsql").lower()
        return None, "'' into a %s column (SQL Server raises an error)" % dtype.sql(dialect="tsql").lower()
    return None, None


def m02_text_values(root, rc):
    """M02 (the table above): a text literal written into a column of another type, also inside parentheses, gets
    the value that SQL Server stores, or R25 (it decides the literal: ``settle_write``).

    The warnings stay as they are: a W01 can come from another rule that leaves no '' literal (the L06 column form of
    ``col = ''``, LEN of a text column, the query rules), and a note does not say which rule raised it, so removing
    W01 here would hide a known Oracle difference. A W01 of a '' that M02 turned into 0 stays too."""
    if not isinstance(root, (exp.Update, exp.Merge)) and not (
            isinstance(root, exp.Insert) and isinstance(root.args.get("expression"), exp.Values)):
        return None
    changed = False
    for col, value in assignments(root, rc):
        value = _o03_value(value)
        text = literal_text(unparen(value))
        if text is None or not col.tsql:
            continue
        settle_write(value, "M02", rc)
        new, reason = _text_value(build_type(col.tsql), text, rc)
        if reason:
            rc.refuse("R25", node=value, detail="%s (column %s)" % (reason, col.name))
            return None
        if new is not None:
            value.replace(keep_slot(value, new))
            changed = True
    if changed:
        rc.applied("M02")
    return None


def m01_values_rows(root, rc):
    """M01 and M14 multi-row, Oracle: ``INSERT .. VALUES (..), (..)`` -> ``INSERT INTO t (cols)
    SELECT <row1> FROM dual UNION ALL SELECT <row2> FROM dual ..``; never INSERT ALL (identity and NEXTVAL are
    evaluated once per source row: ORA-00001). Rows with ``NEXT VALUE FOR seq``: ``SELECT seq.NEXTVAL, v_.c2_ ..
    FROM (SELECT .. FROM dual UNION ALL ..) v_`` (NEXTVAL is not allowed in a UNION branch); the same value of a
    sequence in each row, also in the range guard of a narrower int column, moves there.
    Each value moves into its branch with its marks; the VALUES list leaves the tree."""
    if not isinstance(root, exp.Insert) or not isinstance(root.args.get("expression"), exp.Values):
        return None
    rows = root.args["expression"].expressions
    if len(rows) < 2:
        return None
    if any(is_default(item) for row in rows for item in row.expressions):
        rc.refuse("R25", node=root, detail="DEFAULT in a VALUES list with several rows")
        return None
    width = len(rows[0].expressions)
    seq_cols = [j for j in range(width) if rows[0].expressions[j].find(exp.NextValueFor) is not None]
    for row in rows:
        for j, item in enumerate(row.expressions):
            named = item.find(exp.NextValueFor) is not None
            if named != (j in seq_cols) or (
                    named and item.sql(dialect="tsql") != rows[0].expressions[j].sql(dialect="tsql")):
                rc.refuse("R25", node=row, detail="NEXT VALUE FOR must stand in the same column of every VALUES row")
                return None
    _national_columns(rows, width)
    selects = []
    for n, row in enumerate(rows):
        items = []
        for j, item in enumerate(row.expressions):
            if j in seq_cols:
                continue
            value = item
            if seq_cols and n == 0:
                value = exp.Alias(this=value, alias=_made(_ident("c%d_" % (j + 1))))
            items.append(value)
        if not items:
            items = [exp.Alias(this=exp.Literal.number(1), alias=_made(_ident("d_")))] if n == 0 \
                else [exp.Literal.number(1)]
        select = exp.Select(expressions=items)
        select.set("from_", exp.From(this=_made(exp.Table(this=_ident("dual")))))
        selects.append(select)
    query = selects[0]
    for select in selects[1:]:
        query = exp.Union(this=query, expression=select, distinct=False)
    if seq_cols:
        outer_items = []
        for j in range(width):
            if j in seq_cols:
                outer_items.append(rows[0].expressions[j].copy())
            else:
                outer_items.append(_col("c%d_" % (j + 1), "v_"))
        outer = exp.Select(expressions=outer_items)
        outer.set("from_", exp.From(this=exp.Subquery(this=query, alias=_alias("v_"))))
        query = outer
    root.set("expression", query)
    rc.applied("M14" if seq_cols else "M01")
    if seq_cols:
        rc.applied("M01")
    return None


def _national_columns(rows, width):
    """M01: a VALUES column that holds an N'..' literal (L04 kept the N: a character outside the database character
    set, an NCHAR or NVARCHAR2 column, or nchar_keep) and a plain text literal gets N'..' on every text literal: in
    the UNION ALL of the rows an NVARCHAR2 branch next to a VARCHAR2 branch raises ORA-12704 (measured on XE 18c).
    The column stores the same text (Oracle converts the value to the column type, as for the plain literal)."""
    for j in range(width):
        items = [row.expressions[j] for row in rows]
        if not any(isinstance(i, exp.National) for i in items):
            continue
        for item in items:
            if isinstance(item, exp.Literal) and item.is_string:
                national = exp.National(this=item.name)
                national.meta.update(item.meta)
                item.replace(national)


def m03_default_values(root, rc):
    """M03, Oracle: ``INSERT INTO t DEFAULT VALUES`` -> ``INSERT INTO t (<identity column, else the first
    column>) VALUES (DEFAULT)``."""
    if not isinstance(root, exp.Insert) or not root.args.get("default"):
        return None
    table = _target_table(root.this)
    info = table_info(rc, table)
    if info is None or not info.columns:
        rc.refuse("R19", node=root)
        return None
    columns = list(info.columns.values())
    chosen = next((c for c in columns if c.identity), columns[0])
    ident = _made(tsql_names.catalogue_ident(chosen.name, "oracle", "column"))
    root.set("this", exp.Schema(this=table, expressions=[ident]))
    default = _made(exp.Var(this="DEFAULT"))
    root.set("expression", exp.Values(expressions=[exp.Tuple(expressions=[default])]))
    root.set("default", None)
    rc.applied("M03")
    return None


# -- M14: NEXT VALUE FOR ------------------------------------------------------------------------------------------

def m17_limited_names(root, rc):
    """M17 (Oracle): a SELECT of an INSERT source with a row limit (TOP, OFFSET / FETCH) whose items have one output
    name twice, or one unnamed expression twice, gets the item names f1_ .. fn_: Oracle raises ORA-00918 (column
    ambiguously defined) for the row limit of such a select list (``INSERT .. SELECT TOP 1 9, r.s_dec, r.s_dec ..``),
    and the names of an INSERT source are not shown. A bare ORDER BY name keeps its binding
    (``tsql_rows._push_names``)."""
    if not isinstance(root, exp.Insert):
        return None
    source = unwrap_query(root.expression)
    if not isinstance(source, (exp.Select, exp.SetOperation)):
        return None
    changed = False
    for query in [source] + list(source.find_all(exp.Select)):
        if not any(query.args.get(k) is not None for k in ("limit", "offset", "fetch")):
            continue
        select = _leftmost_select(query)
        if select is None:
            continue
        names = [(_output_name(i) or i.unalias().sql(dialect="oracle")).lower() for i in select.expressions]
        if len(set(names)) == len(names):
            continue
        if _push_names(query, [_ident("f%d_" % (k + 1)) for k in range(len(names))], rc):
            changed = True
    if changed:
        rc.applied("M17")
    return None


SEQUENCE_PLACE_DETAIL = {
    11719: "in a subquery, a derived table or a CTE",
    11720: "in a TOP, OVER, OUTPUT, ON, WHERE, GROUP BY, HAVING or ORDER BY clause",
    11721: "in a statement with DISTINCT, UNION, UNION ALL, EXCEPT or INTERSECT",
    11723: "in a statement with an ORDER BY clause (without OVER)",
    11725: "as an argument of an aggregate function (COUNT, MAX, SUM ..)",
    11739: "in a statement with TOP, OFFSET or FETCH, or while SET ROWCOUNT is set",
    11741: "inside CASE, CHOOSE, COALESCE, IIF, ISNULL or NULLIF",
    11742: "in a MERGE statement (SQL Server allows it there only in a default constraint of the target)",
}
SEQUENCE_CLAUSES = {exp.Select: ("where", "group", "having", "order", "limit", "offset", "qualify"),
                    exp.Update: ("where",), exp.Delete: ("where",), exp.Join: ("on",)}
SEQUENCE_CONDITIONALS = (exp.Case, exp.If, exp.Coalesce, exp.Nullif)
SEQUENCE_LIMITS = (exp.Limit, exp.Offset, exp.Fetch)


def _sequence_place(node, root, rc=None):
    """The SQL Server message number that rejects the place of ``node`` (a NEXT VALUE FOR of ``root``), or None.

    An argument of an aggregate (Msg 11725),
    a VALUES table of FROM or APPLY, also of one row (Msg 11719), and a statement with TOP, OFFSET or FETCH or under SET
    ROWCOUNT (``rc.session``, a read: Msg 11739). The ORDER BY, TOP, OFFSET and FETCH of a subquery, a derived table or
    a CTE do not count (``_own_clause``)."""
    if isinstance(root, exp.Merge):
        return 11742
    child, parent = node, node.parent
    while parent is not None:
        if isinstance(parent, SEQUENCE_CONDITIONALS) or (
                isinstance(parent, exp.Anonymous) and str(parent.this).upper() == "CHOOSE"):
            return 11741
        if isinstance(parent, exp.AggFunc):
            return 11725
        if isinstance(parent, (exp.Subquery, exp.CTE)) or (
                isinstance(parent, exp.Values) and (parent.args.get("alias") is not None
                                                    or isinstance(parent.parent, (exp.From, exp.Join)))):
            return 11719
        if isinstance(parent, (exp.Window, exp.Returning)) or child.arg_key in next(
                (keys for cls, keys in SEQUENCE_CLAUSES.items() if isinstance(parent, cls)), ()):
            return 11720
        if parent is root:
            break
        child, parent = parent, parent.parent
    if any(isinstance(s, exp.SetOperation) or (isinstance(s, exp.Select) and s.args.get("distinct"))
           for s in root.find_all(exp.SetOperation, exp.Select)):
        return 11721
    if any(not isinstance(o.parent, exp.Window) and _own_clause(o, root) for o in root.find_all(exp.Order)):
        return 11723
    rowcount = rc is not None and rc.session.get("rowcount") and isinstance(root, (exp.Select, exp.SetOperation))
    if rowcount or any(_own_clause(limit, root) for limit in root.find_all(*SEQUENCE_LIMITS)):
        return 11739
    return None


def _own_clause(clause, root):
    """True when the ORDER BY, TOP, OFFSET or FETCH ``clause`` belongs to the statement ``root`` itself, not to a
    subquery, a derived table or a CTE of it."""
    parent = clause.parent
    while parent is not None and parent is not root:
        if isinstance(parent, (exp.Subquery, exp.CTE)):
            return False
        parent = parent.parent
    return True


def _variable_value(node):
    """True when ``node`` is the value of a variable that V01 puts where the variable stands (SQL Server evaluates it
    once in the DECLARE or SET, where NEXT VALUE FOR is allowed; V01 decides each use)."""
    parent = node.parent
    while parent is not None:
        if parent.meta_get("tsql_v01_pending") is not None:
            return True
        parent = parent.parent
    return False


def sequence_placement(root, rc):
    """SQL Server rejects NEXT VALUE FOR in a MERGE (Msg 11742), in
    CASE, CHOOSE, COALESCE, IIF, ISNULL and NULLIF (Msg 11741), in a subquery, derived table or CTE (Msg 11719), in the
    TOP, OVER, OUTPUT, ON, WHERE, GROUP BY, HAVING and ORDER BY clauses (Msg 11720), and in a statement with DISTINCT
    or a set operation (Msg 11721) or with an ORDER BY clause (Msg 11723); PostgreSQL and Oracle run most of these
    forms. Each such NEXT VALUE FOR of the statement as written (before a rule moves it) is refused (R25) with the
    message number, in reads and writes on both targets. DDL (a DEFAULT constraint), the OVER form (R21) and the value
    of a variable (V01 decides its uses) are not checked here. Also an aggregate argument
    (Msg 11725), a VALUES table of one row (Msg 11719) and a statement with TOP, OFFSET or FETCH or under SET ROWCOUNT
    (Msg 11739); PostgreSQL wrote the rows and used the sequence values there."""
    if isinstance(root, (exp.Create, exp.Alter, exp.Drop)):
        return
    for node in root.find_all(exp.NextValueFor):
        if node.args.get("order") or _variable_value(node):
            continue
        number = _sequence_place(node, root, rc)
        if number is not None:
            rc.refuse("R25", node=node, detail="NEXT VALUE FOR %s: SQL Server raises Msg %d (NEXT VALUE FOR is not "
                      "allowed there)" % (SEQUENCE_PLACE_DETAIL[number], number))
            return


SEQUENCE_ROW_DETAIL = ("NEXT VALUE FOR %s stands %d times in one row: SQL Server gives every NEXT VALUE FOR of one "
                       "sequence in one row of a statement the same value, PostgreSQL's nextval() gives a new value at "
                       "each call; name the sequence once in the row")


def _sequence_names(node):
    """The identifiers of the sequence name of a NEXT VALUE FOR node, or None when it is not a name."""
    seq = node.this
    if not isinstance(seq, (exp.Column, exp.Identifier, exp.Table)):
        return None
    return [p for p in (seq.parts if isinstance(seq, (exp.Column, exp.Table)) else [seq])
            if isinstance(p, exp.Identifier)]


def _sequence_key(node):
    """The sequence of a NEXT VALUE FOR node as one lower-case text (``dbo.s`` and ``s`` are one sequence)."""
    names = [p.name.lower() for p in (_sequence_names(node) or ())]
    if len(names) == 2 and names[0] == "dbo":
        names = names[1:]
    return ".".join(names)


def _sequence_row(node):
    """The row scope of a NEXT VALUE FOR node: its VALUES row, else the SELECT, else the statement that holds it."""
    scope = node.parent
    while scope is not None:
        if (isinstance(scope, exp.Tuple) and isinstance(scope.parent, exp.Values)) or isinstance(
                scope, (exp.Select, exp.Update, exp.Insert, exp.Merge, exp.Delete)) or scope.parent is None:
            return scope
        scope = scope.parent
    return node


def m14_next_value(node, rc):
    """M14: ``NEXT VALUE FOR seq`` -> Oracle ``seq.NEXTVAL`` (a SELECT without FROM gets ``FROM dual``),
    PostgreSQL ``nextval('seq')`` (``dbo`` is dropped on Oracle and becomes ``public`` on PostgreSQL). ``.. OVER
    (ORDER BY ..)`` is refused by the core (R21). Multi-row VALUES on Oracle: M01.

    SQL Server gives every NEXT VALUE FOR of one sequence in one row of a
    statement the same value, and Oracle every NEXTVAL of it. PostgreSQL's nextval() gives a new value at each call,
    so on PostgreSQL a sequence named more than once in one row scope (``_sequence_row``: a VALUES row, a select
    list, an UPDATE SET list, in reads and writes) is refused (R25). The rows of a multi-row VALUES are rows of their
    own: one nextval() each is the SQL Server result."""
    if node.args.get("order"):
        return None
    seq = node.this
    if not isinstance(seq, (exp.Column, exp.Identifier, exp.Table)):
        rc.refuse("R25", node=node, detail="NEXT VALUE FOR needs a sequence name")
        return None
    names = _sequence_names(node)
    if len(names) > 2 or not names:
        rc.refuse("R11", node=node)
        return None
    name = names[-1]
    owner = names[0] if len(names) == 2 else None
    if rc.postgres:
        key = _sequence_key(node)
        count = sum(1 for other in _sequence_row(node).find_all(exp.NextValueFor)
                    if not other.args.get("order") and _sequence_key(other) == key)
        if count > 1:
            rc.refuse("R25", node=node, detail=SEQUENCE_ROW_DETAIL % (name.name, count))
            return None
    if rc.oracle:
        out = exp.Column(this=_ident("NEXTVAL"), table=tsql_names.free_ident(name.name, "oracle", "table"))
        if owner is not None and owner.name.lower() != "dbo":
            out.set("db", tsql_names.free_ident(owner.name, "oracle", "table"))
        select = node.parent_select
        if isinstance(select, exp.Select) and select.args.get("from_") is None:
            # M14: SELECT seq.NEXTVAL FROM dual (Oracle 18c/19c need a FROM)
            select.set("from_", exp.From(this=_made(exp.Table(this=_ident("dual")))))
        return _made(out)
    text = tsql_names.regclass_part(name.name)
    if owner is not None:
        text = "%s.%s" % ("public" if owner.name.lower() == "dbo" else tsql_names.regclass_part(owner.name), text)
    return _made(exp.Anonymous(this="nextval", expressions=[exp.Literal.string(text)]))
