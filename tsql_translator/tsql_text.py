import re

from sqlglot import exp

from . import tsql_binding
from . import tsql_owner
from .tsql_base import (T, TEXT_TYPES, Kept, dtype_text, fraction_digits, literal_text, set_type, str_literal,
                        text_length, text_limit, text_units, type_params)
from .tsql_date_values import ora_storage
from .tsql_literals import _bytes_text
from .tsql_nodes import (ALWAYS, any_of, case, cast_parts, cast_to, compare, dpipe, fn, is_null, lit, null_condition,
                         null_constant, null_union, num, number_value, own, paren, placed, typed_null, w01,
                         wrap_in_place)
from .tsql_types import (PART_RESULTS, _concat_type, _part_count, _pg_derived_items, kind, kind_of, most_decimals,
                         ps_of, result_text_width, sql_type, unicode_text, value_size)


# -- X10 to_text --------------------------------------------------------------------------------------------------

def explicit_ps(dtype):
    """True for a decimal type with a written precision (a type without one has no known scale)."""
    return dtype is not None and len([p for p in type_params(dtype) if isinstance(p, int)]) >= 1


def _decimal_mask(p, s):
    digits = max(p - s, 1)
    return "FM" + "9" * (digits - 1) + "0" + ("." + "0" * s if s else "")


def _float_text(x, rc):
    """Float text (CONVERT style 0: 6 significant digits, e+NNN outside 1e-4 .. 1e6)."""
    def t():
        return fn("TRIM", fn("TO_CHAR", x.copy(), lit("9.99999EEEE")))
    if rc.oracle:
        def epos():
            return fn("INSTR", fn("UPPER", t()), lit("E"))
        mant = fn("SUBSTR", t(), num(1), exp.Sub(this=epos(), expression=num(1)))
        def ex():
            return fn("TO_NUMBER", fn("SUBSTR", t(), exp.Add(this=epos(), expression=num(1))))
        abs_text = fn("TO_CHAR", fn("ABS", ex()))
        number = fn("TO_NUMBER", mant.copy())
    else:
        def epos():
            return fn("STRPOS", fn("UPPER", t()), lit("E"))
        mant = exp.Substring(this=t(), start=num(1), length=exp.Sub(this=epos(), expression=num(1)))
        def ex():
            return exp.Cast(this=exp.Substring(this=t(), start=exp.Add(this=epos(), expression=num(1))),
                            to=exp.DataType.build("INTEGER", dialect="postgres"))
        abs_text = exp.Cast(this=fn("ABS", ex()), to=exp.DataType.build("TEXT", dialect="postgres"))
        number = exp.Cast(this=mant.copy(), to=exp.DataType.build("NUMERIC", dialect="postgres"))
    mtrim = fn("RTRIM", fn("RTRIM", mant, lit("0")), lit("."))
    sign = case([(compare(exp.LT, ex(), num(0)), lit("-"))], lit("+"))
    sci = dpipe([mtrim, lit("e"), sign, fn("LPAD", abs_text, num(3), lit("0"))])
    fixed = fn("RTRIM", fn("TO_CHAR", exp.Mul(this=number, expression=fn("POWER", num(10), ex())),
                           lit("FM999990.99999999999")), lit("."))
    body = case([(exp.or_(compare(exp.LT, ex(), num(-4)), compare(exp.GTE, ex(), num(6))), sci)], fixed)
    return case([(is_null(x.copy()), exp.Null())], body)


def _datetime_text(x, rc):
    """SQL Server style 0 of datetime / smalldatetime: ``Mon dd yyyy hh:miAM`` (day and hour space-padded)."""
    if rc.oracle:
        lang = lit("NLS_DATE_LANGUAGE=AMERICAN")
        return dpipe([fn("TO_CHAR", x.copy(), lit("Mon "), lang), fn("LPAD", fn("TO_CHAR", x.copy(), lit("FMDD")),
                                                                     num(2)),
                      fn("TO_CHAR", x.copy(), lit(" YYYY ")), fn("LPAD", fn("TO_CHAR", x.copy(), lit("FMHH")), num(2)),
                      fn("TO_CHAR", x.copy(), lit(":MIAM"), lang.copy())])
    return dpipe([fn("TO_CHAR", x.copy(), lit("Mon ")), fn("LPAD", fn("TO_CHAR", x.copy(), lit("FMDD")), num(2)),
                  fn("TO_CHAR", x.copy(), lit(" YYYY ")), fn("LPAD", fn("TO_CHAR", x.copy(), lit("FMHH12")), num(2)),
                  fn("TO_CHAR", x.copy(), lit(":MIAM"))])


def _datetime2_text(x, digits, rc):
    """``yyyy-mm-dd hh:mi:ss[.f(n)]`` of datetime2(n); PostgreSQL keeps 6 digits (W09 for the 7th); an Oracle DATE
    column is read as a TIMESTAMP (a DATE has no FF element: ORA-01821)."""
    if digits == 0:
        return fn("TO_CHAR", x, lit("YYYY-MM-DD HH24:MI:SS"))
    if rc.oracle:
        if ora_storage(x, rc) == "DATE":
            x = exp.Cast(this=x, to=exp.DataType.build("TIMESTAMP", dialect="oracle"))
        return fn("TO_CHAR", x, lit("YYYY-MM-DD HH24:MI:SS.FF%d" % digits))
    text = fn("TO_CHAR", x, lit("YYYY-MM-DD HH24:MI:SS.US"))
    if digits < 6:
        return exp.Substring(this=text, start=num(1), length=num(20 + digits))
    if digits > 6:
        rc.warn("W09", rule="X10")
        return dpipe([text, lit("0" * (digits - 6))])
    return text


NO_TEXT_FORM = ("the text of a %s value: SQL Server converts the value to varchar here, and this translation does not "
                "make that text; CAST the value to varchar(n) or nvarchar(n)")


def _no_text_form(node, dtype, rc):
    rc.refuse("R25", node=placed(node), detail=NO_TEXT_FORM % dtype_text(dtype))


def signed_money(node, text, scale, rc):
    decimals = most_decimals(node, rc, {})
    if scale != 2 or decimals is not None and decimals <= scale:
        return text
    hidden = exp.and_(compare(exp.LT, node.copy(), num(0)), compare(exp.GT, node.copy(), num("-0.005")))
    return case([(hidden, lit("-0.00"))], text)


def to_text(node, rc, dtype=None):
    """X10: the SQL Server text of a value of T-SQL type ``dtype`` (default ``sql_type(node)``), as a made node;
    a text value is returned as it is, and None for a time or datetimeoffset value (D23 makes its text). A value of
    another type without a text form here (varbinary: SQL Server reads its bytes, the targets write its hexadecimal
    digits) is refused."""
    dtype = dtype if dtype is not None else sql_type(node)
    k = kind(dtype)
    if k == "text" or (k is None and str_literal(node)):
        return node
    if isinstance(node, exp.Null):
        return node
    if k == "int":
        new = fn("TO_CHAR", node) if rc.oracle else exp.Cast(this=node, to=exp.DataType.build("TEXT",
                                                                                           dialect="postgres"))
        tsql = "varchar(12)"
    elif k == "bit":
        if rc.oracle:
            new = fn("TO_CHAR", node)
        else:
            new = exp.Cast(this=exp.Cast(this=node, to=exp.DataType.build("INTEGER", dialect="postgres")),
                           to=exp.DataType.build("TEXT", dialect="postgres"))
        tsql = "varchar(1)"
    elif k == "decimal":
        p, s = ps_of(dtype)
        if rc.oracle:
            new = fn("TO_CHAR", node, lit(_decimal_mask(p, s)))
        else:  # the text keeps the T-SQL scale (a PostgreSQL numeric value keeps its own: ROUND(1.234, 2) = 1.23)
            value = node
            if explicit_ps(dtype):
                value = exp.Cast(this=node, to=exp.DataType.build("NUMERIC(%d, %d)" % (p, s), dialect="postgres"))
            new = exp.Cast(this=value, to=exp.DataType.build("TEXT", dialect="postgres"))
        tsql = "varchar(%d)" % (p + 2)
    elif k == "money":
        rounded = fn("ROUND", node, num(2))
        new = fn("TO_CHAR", rounded, lit(_decimal_mask(19, 2))) if rc.oracle else \
            exp.Cast(this=rounded, to=exp.DataType.build("TEXT", dialect="postgres"))
        new = signed_money(node, new, 2, rc)
        tsql = "varchar(30)"
    elif k == "float":
        new = _float_text(node, rc)
        tsql = "varchar(30)"
    elif k == "date":
        t = dtype.this
        if t == T.DATE:
            new = fn("TO_CHAR", node, lit("YYYY-MM-DD"))
            tsql = "varchar(10)"
        elif t in (T.DATETIME, T.SMALLDATETIME):
            new = _datetime_text(node, rc)
            tsql = "varchar(19)"
        elif t == T.DATETIME2:
            digits = fraction_digits(dtype)
            new = _datetime2_text(node, digits, rc)
            tsql = "varchar(%d)" % (19 + (digits + 1 if digits else 0))
        else:
            return None
    elif k == "uuid":
        new = fn("UPPER", node if rc.oracle else exp.Cast(this=node, to=exp.DataType.build("VARCHAR",
                                                                                         dialect="postgres")))
        tsql = "varchar(36)"
    elif k == "other":
        return _no_text_form(node, dtype, rc)
    elif k is None and rc.oracle:
        return node
    elif k is None:
        new = exp.Cast(this=node, to=exp.DataType.build("TEXT", dialect="postgres"))
        tsql = "nvarchar(4000)"
    else:
        return None
    return own(new, "X10", tsql, strict=True)


def _binary_text(node, unicode):
    if not isinstance(node, exp.Anonymous) or node.name.upper() not in ("HEXTORAW", "DECODE") or not node.expressions:
        return None
    digits = literal_text(node.expressions[0])
    if digits is None or re.fullmatch(r"(?:[0-9A-Fa-f]{2})*", digits) is None:
        return None
    return _bytes_text(bytes.fromhex(digits), unicode)


def text_arg(node, rc, rule):
    """A string-function argument: a non-text value goes through X10 (records X10); a value of a known type without
    a text form here is refused, never read as the target reads it. Oracle holds a time value as its text without the
    zeros at the end of the fraction: that of time(0) is the SQL Server text."""
    dtype = sql_type(node)
    k = "time" if kind(dtype) == "time" else kind_of(node)
    if k in ("text", "null", None) or (rc.oracle and k == "time" and fraction_digits(dtype) == 0):
        return node
    text = _binary_text(node, rule == "S19") if k == "other" else None
    if text is not None:
        rc.applied("X10")
        return lit(text)
    new = to_text(node, rc, dtype if k == "time" else None)
    if new is node:
        return node
    if new is None:
        new = _time_text(node, rc)
    if new is None:
        _no_text_form(node, dtype, rc)
        return node
    rc.applied("X10")
    return new


def _time_text(node, rc):
    from .tsql_date_format import _d23
    with tsql_owner.owner_scope("date"):
        return _d23(node, rc, node, None)


JOIN_HOLDERS = (exp.Select, exp.Update, exp.Delete, exp.Merge)


def x11_mark_outer_null(root, rc):
    """X11 (whole statement, before the node rules): ``meta["tsql_outer_null"]`` on each column that can come from
    the NULL side of an outer join, and the marks of ``mark_group_items``, while the columns are still in the tree (a
    rule moves them into new nodes)."""
    for select in root.find_all(exp.Select):
        mark_group_items(select)
    names = {id(scope): outer_null_names(scope) for scope in root.find_all(*JOIN_HOLDERS)}
    if any(names.values()):
        for column in root.find_all(exp.Column):
            if outer_join_null(column, names):
                column.meta["tsql_outer_null"] = True
    return None


def outer_join_null(column, names):
    """True when ``column`` can come from the NULL side of an outer join (LEFT / RIGHT / FULL JOIN, OUTER APPLY) of a
    statement that holds it (``names``: the ``outer_null_names`` of each one): a NOT NULL column of the catalogue is
    NULL there. A column without a table name is NULL when the statement has an outer join."""
    name = (column.table or "").lower()
    scope = column.parent
    while scope is not None:
        found = names.get(id(scope))
        if found and (found is ALL_NAMES or not name or name in found):
            return True
        scope = scope.parent
    return False


ALL_NAMES = frozenset(["*"])


def outer_null_names(scope):
    """The lower-case names of the relations on the NULL side of the outer joins of a SELECT, UPDATE, DELETE or MERGE
    (ALL_NAMES when one of them has no name)."""
    if isinstance(scope, (exp.Delete, exp.Merge)):
        sources = [scope.this, scope.args.get("using")]
    else:
        sources = [scope.args["from_"].this] if scope.args.get("from_") is not None else []
    names, outer = [], set()
    for source in sources:
        if isinstance(source, exp.Expression):
            names += _source_names(source, outer)
    _join_names(names, scope.args.get("joins"), outer)
    return ALL_NAMES if "" in outer else outer


def _source_names(source, outer):
    group = isinstance(source, (exp.Subquery, exp.Paren)) and not source.alias \
        and isinstance(source.this, (exp.Table, exp.Subquery, exp.Paren, exp.Lateral))
    names = _source_names(source.this, outer) if group else [(source.alias_or_name or "").lower()]
    _join_names(names, source.args.get("joins"), outer)
    return names


def _join_names(names, joins, outer):
    """Add the names of each source of ``joins`` to ``names`` (those to their left) and the names of the NULL side of
    each outer join to ``outer``: every name inside the right operand of LEFT and FULL JOIN and OUTER APPLY, every
    name to the left of RIGHT and FULL JOIN."""
    for join in joins or ():
        joined = _source_names(join.this, outer) if join.this is not None else [""]
        side = (join.side or "").upper()
        apply = isinstance(join.this, exp.Lateral) and join.this.args.get("cross_apply") is False
        if side in ("RIGHT", "FULL"):
            outer.update(names)
        if side in ("LEFT", "FULL") or apply:
            outer.update(joined)
        names += joined


def mark_group_items(select):
    """``meta["tsql_group_null"]`` on each use of a GROUP BY item outside an aggregate function (``null_condition``
    tests the item itself, never a column inside it, which is no GROUP BY expression): True for an item of ROLLUP,
    CUBE or GROUPING SETS, which is NULL on a subtotal row also when its columns are NOT NULL, else False. An item
    that is not a column gets its mark on parentheses around it, inside a string ``+`` only (a rule that rewrites
    the item keeps them)."""
    group = select.args.get("group")
    if group is None:
        return
    items = {}
    for item, total in tsql_binding.group_items(group):
        if item.find(exp.Column) is not None and (total or not isinstance(item, exp.Column)):
            key = _unqualified(item)[0]
            items[key] = total or items.get(key, False)
    if not items:
        return
    for output in [*select.expressions, select.args.get("having"), select.args.get("order")]:
        if output is None:
            continue
        nodes = list(output.dfs(prune=_aggregate))
        for node, key in zip(nodes, _unqualified(output)):
            total = items.get(key)
            if total is None or _aggregate(node):
                continue
            if isinstance(node, exp.Column):
                node.meta["tsql_group_null"] = total
            elif _in_text_chain(node, output):
                holder = node.parent if isinstance(node.parent, exp.Paren) else wrap_in_place(
                    node, lambda item: set_type(exp.Paren(this=item), sql_type(item)))
                holder.meta["tsql_group_null"] = total


def _aggregate(node):
    return isinstance(node, exp.AggFunc)


def _unqualified(node):
    nodes = list(node.copy().dfs(prune=_aggregate))
    for column in nodes:
        if isinstance(column, exp.Column):
            for key in ("table", "db", "catalog"):
                column.set(key, None)
            column.set("this", exp.Identifier(this=column.name.lower(), quoted=False))
    return nodes


def group_item_uses(select):
    uses = {}
    for item, _ in tsql_binding.group_items(select.args["group"]):
        uses.setdefault(_unqualified(item)[0], []).append(item)
    for output in (*select.expressions, select.args.get("having"), select.args.get("order")):
        if output is None:
            continue
        for node, key in zip(list(output.dfs(prune=_aggregate)), _unqualified(output)):
            if key in uses and not _aggregate(node):
                uses[key].append(node)
    return [nodes for nodes in uses.values() if len(nodes) > 1]


def _in_text_chain(node, output):
    while node is not output:
        node = node.parent
        if isinstance(node, exp.Add) and kind_of(node) == "text":
            return True
    return False


ASSUMED_TEXT = "nvarchar(4000)"


def _sets_length(node):
    return isinstance(text_length(cast_parts(node)[1]), int) or (
        isinstance(node, PART_RESULTS) and _part_count(node) is not None)


def _declared_width(part, rc):
    """The declared length of an operand of string ``+``; "max" also for a text of a catalogue column whose target type
    has no length (its nvarchar(4000) is an assumption of the catalogue, no limit of the user), and for a derived column
    that reads one, but not below a CAST, LEFT, RIGHT or SUBSTRING with a length of the user (``_sets_length``)."""
    width = value_size(part) if str_literal(part) else result_text_width(part)
    read, values = {}, [part] if width == 4000 else []
    while values:
        value = values.pop()
        if id(value) in read:
            continue
        read[id(value)] = value
        for column in value.dfs(prune=_sets_length):
            if not isinstance(column, exp.Column):
                continue
            info = rc.column(column)
            if info is None:
                values.extend(_pg_derived_items(column) or ())
            elif info.length is None and info.tsql == ASSUMED_TEXT and "(" not in (info.target_type or ""):
                return "max"
    return width


def concat_cut(chain, parts, rc):
    """PostgreSQL: the complete ``chain`` of a string concatenation cut to the limit of SQL Server, 8,000 characters
    or 4,000 UTF-16 units with a Unicode operand, when the declared lengths of ``parts`` pass it and no part is or can
    be a max type."""
    if not rc.postgres:
        return chain
    widths = [_declared_width(part, rc) for part in parts]
    unicode = any(unicode_text(part) for part in parts)
    limit = text_limit(unicode)
    if "max" in widths or sum(30 if width is None else width for width in widths) <= limit:
        return chain
    return utf16_sized("LEFT", chain, limit, unicode and any(map(_past_bmp, parts)))


UTF16_SECOND_UNIT = 0xFFFF


def utf16_sized(function, text, length, past_bmp):
    """PostgreSQL ``LEFT(text, length)`` or ``RPAD(text, length)``; with ``past_bmp`` in UTF-16 units, as SQL Server
    counts: each character past U+FFFF gets the noncharacter U+FFFF as its second unit for the count. Only that unit
    is removed after it, no U+FFFF of the text."""
    if not past_bmp:
        return fn(function, text, num(length))
    unit = fn("CHR", num(UTF16_SECOND_UNIT))
    counted = fn("REGEXP_REPLACE", text, lit("([^\\u0001-\\uffff])"), dpipe([lit("\\1"), unit]), lit("g"))
    return fn("REGEXP_REPLACE", fn(function, counted, num(length)), lit("([^\\u0001-\\uffff])\\uffff"), lit("\\1"),
              lit("g"))


def _past_bmp(value):
    for node in value.walk():
        text = literal_text(node)
        if text is not None and text_units(text) > len(text):
            return True
        if isinstance(node, (exp.Column, exp.Dot, exp.Query)) and unicode_text(node):
            return True
    return False


def concat(parts, rc, rule="X11"):
    """String ``+`` of SQL Server: NULL when an operand is NULL (Oracle ``||`` ignores NULL: a CASE tests the SQL
    Server NULL condition of the operands, NULL_CLASSES; a '' literal is not NULL). Without an operand of a max type
    the result ends at 8,000 characters, 4,000 with a Unicode operand (``concat_cut``; Oracle raises over its own
    limit of a VARCHAR2 there)."""
    tsql = _concat_type(parts).sql(dialect="tsql")
    if any(null_constant(p) for p in parts):
        return typed_null(rc, tsql)
    if rc.postgres:  # PostgreSQL || reads char(n) as text without its trailing spaces: pad it again
        parts = [_postgres_char_padded(p) for p in parts]
    operands = [paren(p) if isinstance(p, exp.Binary) and not isinstance(p, exp.DPipe) else p for p in parts]
    if rc.postgres:
        late = next((i for i, p in enumerate(parts) if result_text_width(p) == "max"), len(parts))
        if late:
            operands[:late] = [concat_cut(dpipe(operands[:late]), parts[:late], rc)]
        return own(dpipe(operands), rule, tsql, strict=True)
    chain = dpipe(operands)
    condition = null_union([null_condition(part, rc) for part in parts])
    w01(rc, rule)
    if condition is ALWAYS:
        return typed_null(rc, tsql)
    if not condition:
        new = own(chain, rule, tsql, strict=True)
    else:
        new = own(case([(any_of(condition), exp.Null())], chain), rule, tsql, strict=True)
    new.meta["tsql_null_cond"] = Kept(c.copy() for c in condition)  # its SQL Server NULL condition
    return new


def _oracle_char_assigned(value, to):
    """The assignment of a char(n) or nchar(n) value to a varchar(m) or nvarchar(m) column on Oracle: SQL Server drops the
    blanks over the length m and raises Msg 2628 for any
    other character there; Oracle's assignment of the CHAR value raised ORA-12899 for the blanks too. m >= n: the
    value itself (Oracle keeps the blanks, as SQL Server); m < n: ``CASE WHEN RTRIM(SUBSTR(v, m + 1)) IS NULL THEN
    SUBSTR(v, 1, m) ELSE v END`` (the column raises for the other characters). None for another value."""
    dtype = sql_type(value)
    width, length = text_length(dtype), text_length(to)
    if dtype is None or dtype.this not in (T.CHAR, T.NCHAR) or not isinstance(width, int) or str_literal(value):
        return None
    if not isinstance(length, int) or length >= width:
        return value
    rest = fn("RTRIM", fn("SUBSTR", value.copy(), num(length + 1)))
    return own(case([(exp.Is(this=rest, expression=exp.Null()), fn("SUBSTR", value.copy(), num(1), num(length)))],
                    value), "X09", to.sql(dialect="tsql"), strict=True)


def _postgres_char_padded(part, width=None):
    """``RPAD(CAST(x AS TEXT), n)`` for a char(n) / nchar(n) value of string + (SQL Server keeps its padding),
    typed varchar(n) / nvarchar(n): the text with its blanks (``width``: the n of a wider char result)."""
    dtype = sql_type(part)
    length = text_length(dtype)
    if str_literal(part) or dtype is None or dtype.this not in (T.CHAR, T.NCHAR) or not isinstance(length, int):
        return part
    length = max(length, width or 0)
    unicode = dtype.this == T.NCHAR
    past_bmp = unicode and _past_bmp(part)
    text = exp.Cast(this=part, to=exp.DataType.build("TEXT", dialect="postgres"))
    tsql = ("nvarchar(%d)" if unicode else "varchar(%d)") % length
    return own(utf16_sized("RPAD", text, length, past_bmp), "X11", tsql, strict=True)


def _oracle_char_padded(part, width, unicode, rc):
    """``CAST(x AS CHAR(n CHAR))`` (``NCHAR(n)``) for a char value shorter than the char(n) result of its CASE,
    COALESCE or IIF: Oracle returns each CHAR branch with its own length (RPAD counts the display width there)."""
    if text_length(sql_type(part)) >= width:
        return part
    tsql = ("nchar(%d)" if unicode else "char(%d)") % width
    return own(cast_to(part, tsql, rc), "X11", tsql, strict=True)


def blank_text(node):
    """True for a text that holds only blanks: a literal ('', '   ', N''), also in parentheses or in a CAST or CONVERT
    to a text type. SQL Server converts it to 0 for an int, float or money value (``7 + ''`` is 7) and raises Msg 8114
    for a decimal (measured on SQL Server 2022); Oracle reads '' as NULL and PostgreSQL raises (invalid input
    syntax)."""
    while isinstance(node, exp.Paren):
        node = node.this
    value, to, _, style = cast_parts(node)
    if isinstance(to, exp.DataType) and to.this in TEXT_TYPES:
        return blank_text(value) and (style is None or number_value(style) is not None)
    text = literal_text(node)
    return text is not None and not text.strip(" ")


def blank_number(node, num_kind, num_type, rc, rule):
    """The number that SQL Server makes of the blank text ``node`` for a value of ``num_kind``: 0 for int, float and
    money; a decimal raises Msg 8114 there (R25: the translation would give NULL on Oracle)."""
    if num_kind == "decimal":
        rc.refuse("R25", node=node, detail="a blank text converted to decimal raises Msg 8114 on SQL Server (Error "
                                           "converting data type varchar to numeric)")
    tsql = num_type.sql(dialect="tsql") if num_type is not None else {"money": "money", "float": "float"}.get(
        num_kind, "int")
    return own(num(0), rule, tsql)
