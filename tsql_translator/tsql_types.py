import collections
import dataclasses
import re

from sqlglot import exp

from . import tsql_binding
from . import tsql_date_text
from . import tsql_owner
from .tsql_base import (BIT_TYPES, DATE_TYPES, FLOAT_TYPES, FROM_PARTS, INT_TYPES, NUMBER_KINDS, T, TEXT_TYPES,
                        TIME_TYPES, UNICODE_TYPES, active_context, build_type, fraction_digits, is_real, is_star,
                        is_untyped_null, literal_text, precision_scale, set_type_owner, str_literal, text_length,
                        text_limit, text_literal_type, text_units, tsql_name, tsql_type, type_params, unparen,
                        unwrap_query)
from .tsql_date_text import CLOCKS, type_text
from .tsql_nodes import (INT_RANK, MONEY_TYPES, TSQL_INT, _bare_null_value, _num_text, cast_parts, int_value, made,
                         null_constant, number_value, result_values, unwrap_text_cast)
from .tsql_schema import is_pg_money

_SHARED_TYPES = {}


def _shared_type(text):
    """The one ``exp.DataType`` of a T-SQL type text for the results of ``sql_type``: a reader of a type never
    changes it (``sql_type`` also gives the ``to`` of a CAST and the type of a column), so the types of literals and
    of arithmetic results are not copied at each of the many typing calls of a long expression."""
    built = _SHARED_TYPES.get(text)
    if built is None:
        built = build_type(text)
        if len(_SHARED_TYPES) < 4096:
            _SHARED_TYPES[text] = built
    return built


INT_MIN_DIGITS = "2147483648"


def _literal_type(node):
    """T-SQL type of a literal: ``7`` int, ``2.0`` decimal(2,1), ``1.5e0`` float, ``'ab'`` varchar(2), ``$2.5`` money
    (B08 marks a money literal ``tsql_money``: ``'1.25' * $1.1`` is money 1.3750, LEFT(s, $2.5) rounds the count).
    ``-2147483648`` is an int, as SQL Server types the negative literal; the
    unary minus of ``2147483648`` is typed so in ``sql_type``."""
    if not node.is_string and node.name == "-" + INT_MIN_DIGITS:
        return _shared_type("int")
    if node.is_string:
        return _shared_type(text_literal_type(node.name, bool(node.meta_get("tsql_national"))))
    if node.meta_get("tsql_money"):
        return _shared_type("money")
    if node.meta_get("tsql_v01_real"):
        return _shared_type("real")
    text = node.name.lstrip("+-")
    if re.search(r"[eE]", text):
        return _shared_type("float")
    if "." in text:
        whole, frac = text.split(".", 1)
        p = max(len(whole.lstrip("0")) + len(frac), len(frac), 1)
        return _shared_type("decimal(%d,%d)" % (min(p, 38), min(len(frac), 38)))
    if re.fullmatch(r"\d+", text):
        if int(text) <= 2147483647:
            return _shared_type("int")
        return _shared_type("decimal(%d,0)" % min(len(text.lstrip("0")) or 1, 38))
    return None


def kind(dtype):
    """Family of a T-SQL type: text, int, decimal, money, float, bit, date, time, uuid, other; None if unknown."""
    if dtype is None:
        return None
    k = dtype.this
    if k in TEXT_TYPES:
        return "text"
    if k in INT_TYPES:
        return "int"
    if k == T.DECIMAL:
        return "decimal"
    if k in MONEY_TYPES:
        return "money"
    if k in FLOAT_TYPES:
        return "float"
    if k in BIT_TYPES:
        return "bit"
    if k in DATE_TYPES:
        return "date"
    if k in TIME_TYPES:
        return "time"
    if k == T.UUID:
        return "uuid"
    if k in (T.UNKNOWN, T.NULL):
        return None
    return "other"


def kind_of(node):
    """``kind`` of an expression; "null" for the NULL literal, "text" for any string literal."""
    if isinstance(node, exp.Null):
        return "null"
    if str_literal(node):
        return "text"
    return kind(sql_type(node))


TYPED_LITERAL_MARKS = ("tsql_money", "tsql_type", "tsql_v01_value", "tsql_v01_real")


def _typed_literal(node):
    """True for a number literal that is no constant of the T-SQL text: the value of a variable, a value that a rule
    folded, or a money literal. It has the precision of its type."""
    while node is not None:
        if any(node.meta_get(mark) for mark in TYPED_LITERAL_MARKS):
            return True
        node = node.this if isinstance(node, (exp.Paren, exp.Neg)) else None
    return False


def num_ps(node, dtype=None):
    """T-SQL (precision, scale) of an exact numeric operand of decimal arithmetic: an integer constant of the text is
    decimal(digits, 0), an int column or variable decimal(10,0), money decimal(19,4); None when it is not exact
    numeric. ``dtype``: the ``sql_type`` of ``node`` when the caller has it (each node is typed once)."""
    value_text = _num_text(node)
    if value_text is not None and not _typed_literal(node):
        digits = value_text.lstrip("+-")
        if digits.isdigit() and int(digits) <= 2147483647:
            return max(len(digits.lstrip("0")), 1), 0
    return ps_of(sql_type(node) if dtype is None else dtype)


def operand_ps(a, b, ta, tb):
    """The (precision, scale) of the two operands of a decimal operator: SQL Server converts a bit to the type of the
    other operand (bit / decimal(5,2) has 8 decimals, bit * 1.5 is 1.50; measured on SQL Server 2022)."""
    pa, pb = num_ps(a, ta), num_ps(b, tb)
    return pb if kind(ta) == "bit" else pa, pa if kind(tb) == "bit" else pb


def ps_of(dtype):
    if dtype is not None and dtype.this in BIT_TYPES:
        return 1, 0
    return precision_scale(dtype)


def decimal_result(op, a, b):
    """T-SQL precision and scale of ``a op b`` for decimal operands (Precision, scale, and length; the 38-digit
    reduction keeps the integral part and at least 6 decimals for * and /). + and - keep the integral digits of the
    operands without the carry digit: the scale becomes 38 - max(p1 - s1, p2 - s2)."""
    p1, s1 = a
    p2, s2 = b
    if op in ("add", "sub"):
        s = max(s1, s2)
        p = s + max(p1 - s1, p2 - s2) + 1
        if p > 38:
            return 38, max(min(s, 38 - max(p1 - s1, p2 - s2)), 0)
    elif op == "mul":
        p, s = p1 + p2 + 1, s1 + s2
    elif op == "div":
        s = max(6, s1 + p2 + 1)
        p = p1 - s1 + s2 + s
    else:
        s = max(s1, s2)
        p = min(p1 - s1, p2 - s2) + s
    if p > 38:
        integral = p - s
        if integral < 32:
            s = min(s, 38 - integral)
        elif s > 6:
            s = 6
        p = 38
    return max(p, 1), max(s, 0)


OPS = {exp.Add: "add", exp.Sub: "sub", exp.Mul: "mul", exp.Div: "div", exp.Mod: "mod"}


def decimal_capped(op, a, b):
    """True when SQL Server caps the precision of the decimal result of ``a op b`` at 38 (``decimal_result``: the
    precision before the 38-digit reduction is above 38), so that a value of the operands can pass the result type
    and raise Msg 8115."""
    p1, s1 = a
    p2, s2 = b
    if op in ("add", "sub"):
        return max(s1, s2) + max(p1 - s1, p2 - s2) + 1 > 38
    if op == "mul":
        return p1 + p2 + 1 > 38
    if op == "div":
        return p1 - s1 + s2 + max(6, s1 + p2 + 1) > 38
    return False


def _arith_type(node):
    """T-SQL type of ``a op b``; each operand is typed once."""
    a, b = node.this, node.expression
    ta, tb = sql_type(a), sql_type(b)
    ka, kb = _kind_from(a, ta), _kind_from(b, tb)
    if "null" in (ka, kb):
        return tb if ka == "null" else ta
    if ka is None or kb is None:
        return tsql_type(node)
    if isinstance(node, exp.Add) and ka == "text" and kb == "text":
        return _concat_type([a, b], [ta, tb])
    if ka == "text" and kb in NUMBER_KINDS:
        return tb
    if kb == "text" and ka in NUMBER_KINDS:
        return ta
    if "date" in (ka, kb):
        return ta if ka == "date" else tb
    if ka not in NUMBER_KINDS + ("bit",) or kb not in NUMBER_KINDS + ("bit",):
        return tsql_type(node)
    if "float" in (ka, kb):
        return _float_union([t for k, t in ((ka, ta), (kb, tb)) if k == "float"])
    if "decimal" in (ka, kb):
        p, s = decimal_result(OPS[type(node)], *operand_ps(a, b, ta, tb))
        return _shared_type("decimal(%d,%d)" % (p, s))
    if "money" in (ka, kb):
        types = [t.this for k, t in ((ka, ta), (kb, tb)) if k == "money"]
        return _shared_type("money" if T.MONEY in types else "smallmoney")
    return int_union([ta, tb])


def int_union(dtypes):
    """The type of highest precedence of integer and bit types: a bit is below tinyint, and bits only give int."""
    integers = [dtype.this for dtype in dtypes if kind(dtype) != "bit"]
    return _shared_type(TSQL_INT.get(max(integers, key=lambda this: INT_RANK.get(this, 3), default=T.INT), "int"))


def _float_union(dtypes):
    """The type of highest precedence of float and real types: real only when each one is real."""
    return _shared_type("real" if all(is_real(dtype) for dtype in dtypes) else "float")


def _concat_type(parts, types=None):
    total, unicode, maximum = 0, False, False
    for part, dtype in zip(parts, types if types is not None else [sql_type(p) for p in parts]):
        if dtype is None:
            continue
        if dtype.this in UNICODE_TYPES:
            unicode = True
        length = text_length(dtype)
        if length == "max" or dtype.this == T.TEXT:
            maximum = True
        elif isinstance(length, int):
            total += length
        else:
            total += 30
    if maximum:
        return build_type("nvarchar(max)" if unicode else "varchar(max)")
    return build_type(("nvarchar(%d)" if unicode else "varchar(%d)") % max(min(total, text_limit(unicode)), 1))


PRECEDENCE = ("date", "time", "float", "decimal", "money", "int", "bit", "uuid", "text")
CONCRETE_RANK = {**INT_RANK, T.SMALLMONEY: 1, T.MONEY: 2, T.DATE: 1, T.SMALLDATETIME: 2, T.DATETIME: 3, T.DATETIME2: 4,
                 T.TIMESTAMP: 4, T.TIMESTAMPTZ: 5}
FRACTION_NAMES = {T.DATETIME2: "datetime2", T.TIMESTAMPTZ: "datetimeoffset", T.TIME: "time"}


def _kind_from(node, dtype, written=False):
    """``kind_of`` of ``node`` whose ``sql_type`` is ``dtype``; with ``written`` the ``written_kind`` (a text literal
    that V01 or a rule typed has the kind of its type). The value of a variable has the kind of its declared type in
    every context, also when its target form is a text literal (a time value on Oracle): SQL Server converts the text
    side of ``order_no > @t`` to time (Msg 241 for a text that is no time)."""
    if isinstance(node, exp.Null):
        return "null"
    if str_literal(node):
        typed = node.meta_get("tsql_v01_value") or (written and node.meta_get("tsql_type"))
        return (kind(dtype) or "text") if typed else "text"
    return kind(dtype)


def _precedence_type(nodes, written=False, vtypes=None):
    """T-SQL type of CASE / IIF / COALESCE results and of the rows of a UNION or VALUES column: the highest data type
    precedence; None when one is unknown. Inside a family the higher concrete type wins. A decimal result is the union
    of the exact numeric branches (SQL Server, measured
    on 2022: CASE WHEN
    .. THEN int ELSE 0.5 END is decimal(11,1)): scale max(s), integral digits max(p - s), an int column (10,0), an
    integer literal (digits,0), money (19,4), bit (1,0); over 38 digits the scale gives way (min(s, 38 - integral)). A
    text result is ntext or text when one branch is, else it has the longest length (max when one is max), nvarchar when
    one branch is Unicode; it is char(n)
    (nchar(n)) when every branch is char or nchar (SQL Server: CASE of char(5) and char(10) is char(10), and the
    shorter value is padded to it; a literal or a varchar branch makes it varchar). ``written``: the
    kinds of written values (``written_kind``; the conversion point, with ``vtypes`` the types of its values). Each node
    is typed once. The integer literal rule holds in every context, VALUES included."""
    best_rank, values = len(PRECEDENCE), []
    for node in nodes:
        if node is None or (null_constant(node) and _bare_null_value(node)):
            continue
        dtype = vtypes[id(node)] if vtypes is not None and id(node) in vtypes else sql_type(node)
        k = _kind_from(node, dtype, written)
        if k is None or k not in PRECEDENCE:
            return None
        values.append((node, k, dtype))
        best_rank = min(best_rank, PRECEDENCE.index(k))
    if not values:
        return None
    family = PRECEDENCE[best_rank]
    members = [(node, dtype) for node, k, dtype in values if k == family]
    best = members[0][1]
    if family == "decimal":
        parts = [num_ps(node, dtype) for node, k, dtype in values if k in ("decimal", "int", "money", "bit")]
        if all(parts):
            scale = max(s for _, s in parts)
            integral = max(p - s for p, s in parts)
            scale = min(scale, max(38 - integral, 0))
            return build_type("decimal(%d,%d)" % (max(min(integral + scale, 38), 1), scale))
        return best
    if family == "text":
        sizes = [_sized_text(node, dtype) for node, dtype in members]
        unicode = any(isinstance(node, exp.National) or node.meta_get("tsql_national")
                      or (dtype is not None and dtype.this in UNICODE_TYPES) for node, dtype in members)
        if sizes and all(sizes):
            if "max" in sizes:
                return build_type("nvarchar(max)" if unicode else "varchar(max)")
            fixed = all(not str_literal(node) and dtype is not None and dtype.this in (T.CHAR, T.NCHAR)
                        for node, dtype in members)
            return build_type(("%schar(%d)" if fixed else "%svarchar(%d)") % ("n" if unicode else "", max(sizes)))
        legacy = [dtype for _, dtype in members if dtype is not None and dtype.this == T.TEXT]
        return max(legacy, key=lambda dtype: bool(dtype.meta_get("tsql_national")), default=best)
    if family == "float":
        return _float_union([dtype for _, dtype in members])
    if family == "int" and all(dtype is not None for _, dtype in members):
        return int_union([dtype for _, dtype in members])
    for _, dtype in members[1:]:
        if dtype is not None and CONCRETE_RANK.get(dtype.this, 0) > CONCRETE_RANK.get(best.this, 0):
            best = dtype
    if best is not None and best.this in FRACTION_NAMES:
        digits = max(fraction_digits(dtype) for _, dtype in members if dtype is not None and dtype.this == best.this)
        if best.this != T.TIME and any(dtype is not None and dtype.this == T.DATETIME for _, dtype in members):
            digits = max(digits, 3)
        if digits != fraction_digits(best):
            return build_type("%s(%d)" % (FRACTION_NAMES[best.this], digits))
    return best


def values_type(cells, written=False, vtypes=None):
    """The T-SQL type of a column of a VALUES list from its rows ``cells``, the one owner of the VALUES type:
    ``_precedence_type``, with the integer literal rule of every context. M02 (``tsql_write_values._union_ps``), the
    conversion point (``_group_union``), a derived VALUES column (``_source_output_type``,
    ``tsql_outputs._values_output``), the VALUES unions of X29 and of the edge pass (``_values_types``) and the sequence
    check of a VALUES column (``sequence_union_problem``) ask it."""
    return _precedence_type(cells, written, vtypes)


FUNCTION_RESULTS = {
    "ROUND": ("int", "money", "same", "float"), "SIGN": ("int", "money", "same", "float"),
    "ABS": ("int", "money", "same", "float"), "CEILING": ("int", "money", "scale0", "float"),
    "FLOOR": ("int", "money", "scale0", "float"), "DEGREES": ("int", "money", "38,18", "float"),
    "RADIANS": ("int", "money", "38,18", "float"), "POWER": ("int", "money", "38,s", "float"),
}
FUNCTION_NODES = ((exp.Round, "ROUND"), (exp.Sign, "SIGN"), (exp.Abs, "ABS"), (exp.Ceil, "CEILING"),
                  (exp.Floor, "FLOOR"), (exp.Degrees, "DEGREES"), (exp.Radians, "RADIANS"), (exp.Pow, "POWER"))


def function_result_type(name, dtype):
    """The T-SQL result type of the number function ``name`` (FUNCTION_RESULTS) of an argument of type ``dtype``, as
    SQL Server 2022 returns it: tinyint, smallint and int give int, bigint bigint; money
    and smallmoney give money; float, real, bit and a text give float; decimal(p,s) keeps it (ROUND, SIGN, ABS), gives
    decimal(p,0) (CEILING, FLOOR), decimal(38,18) (DEGREES, RADIANS) or decimal(38,s) (POWER). The cast, the range
    guard and the type mark of a rewrite of these functions read it. None for another argument type."""
    k = kind(dtype)
    integer, money, decimal, floating = FUNCTION_RESULTS[name]
    if k == "int":
        return build_type("bigint" if dtype.this == T.BIGINT else integer)
    if k == "money":
        return build_type(money)
    if k in ("float", "bit", "text"):
        return build_type(floating)
    if k == "decimal":
        p, sc = ps_of(dtype)
        return build_type({"same": "decimal(%d,%d)" % (p, sc), "scale0": "decimal(%d,0)" % p, "38,18": "decimal(38,18)",
                           "38,s": "decimal(38,%d)" % sc}[decimal])
    return None


def function_name(node):
    for cls, name in FUNCTION_NODES:
        if isinstance(node, cls):
            return name
    return None


def _power_type(node):
    """POWER(x, y) has the type of x, a decimal(p,s) x gives decimal(38,s) (measured on SQL Server 2022: POWER(d, 2)
    of decimal(12,3) is decimal(38,3), of int int, of money money); a tinyint or smallint x gives int; SQUARE(x) is
    float."""
    if is_square(node):
        return build_type("float")
    return function_result_type("POWER", sql_type(node.this)) or tsql_type(node)


UNSIZED_CASTS = {T.CHAR: "char(30)", T.VARCHAR: "varchar(30)", T.NCHAR: "nchar(30)", T.NVARCHAR: "nvarchar(30)"}


def _cast_type(dtype):
    """The type of a CAST or CONVERT to ``dtype``: a character type without a length has the length 30 there (1 in a
    declaration)."""
    unsized = UNSIZED_CASTS.get(dtype.this) if isinstance(dtype, exp.DataType) and not dtype.expressions else None
    return dtype if unsized is None else _shared_type(unsized)


def sql_type(node, rc=None):
    """The T-SQL type of ``node`` (``exp.DataType``) or None. A call of ``sql_type(node)``, ``RuleContext.type_of``
    (this module registers this function with ``tsql_base.set_type_owner`` at import) and the name ``tsql_type`` of
    ``tsql_query`` and ``tsql_dml`` (``tsql_base.owner_type``) give the same answer. ``rc`` is the RuleContext of the
    translation, or None when the caller has none (then ``tsql_base.active_context``). The pipeline type
    (``tsql_base.tsql_type``: SQLGlot's annotate type, or a type that a rule set) is where it starts; the corrections
    below are the T-SQL rules. NEXT VALUE FOR has the declared type of its sequence when the catalogue holds it
    (``sequence_type``), else no type.

    Cost: a node whose type needs the types of its operands (``TYPE_MEMO_CLASSES``) is
    typed once per translation (``rc.data[TYPE_MEMO]``, after P7 typed the statement). The entry holds the node and
    its operands (the objects, so that no new node takes the id of a replaced one): a rule that puts another operand
    in its place makes the next reader type the node again; the second typing pass after P10 empties the memo
    (``tsql_typing.type_tree``).

    A ``tsql_type`` mark is the answer only when an owner wrote it
    (``tsql_owner.type_owned``, while the provenance is instrumented: ``tsql_owner.instrumented``); an unowned mark is
    recorded for ``final_cast_check`` (R25 internal) and the node is typed as an unmarked node."""
    if node is None:
        return None
    if node.meta_get("tsql_type"):
        if not tsql_owner.active() or tsql_owner.type_owned(node):
            return tsql_type(node)
        tsql_owner.unowned(rc if rc is not None else active_context(), "type mark",
                           tsql_owner.type_provenance(node))
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal) and not node.this.is_string \
            and node.this.name == INT_MIN_DIGITS and not node.this.meta_get("tsql_type") \
            and not node.this.meta_get("tsql_money"):
        return _shared_type("int")
    if isinstance(node, exp.Neg):
        dtype = sql_type(node.this)
        return _shared_type("smallint") if dtype is not None and dtype.this in (T.TINYINT, T.UTINYINT) else dtype
    if isinstance(node, exp.Paren):
        return sql_type(node.this)
    if isinstance(node, exp.Literal):
        return _literal_type(node)
    if isinstance(node, exp.National):
        return _shared_type(text_literal_type(node.name, True))
    if isinstance(node, exp.Null):
        return None
    if isinstance(node, (exp.Cast, exp.TryCast)):
        return node.to if made(node) else _cast_type(node.to)
    if isinstance(node, exp.Convert):
        return _cast_type(node.this) if isinstance(node.this, exp.DataType) else None
    if isinstance(node, exp.Column):
        derived = derived_column_type(node)
        return derived if derived is not None else tsql_type(node)
    if isinstance(node, exp.NextValueFor):
        return sequence_type(node, rc)
    if not isinstance(node, TYPE_MEMO_CLASSES):
        return _plain_type(node)
    memo = _type_memo(rc)
    if memo is None:
        return _operand_type(node)
    operands = tuple(node.iter_expressions())
    ids = tuple(map(id, operands))
    entry = memo.get(id(node))
    if entry is not None and entry[0] is node and entry[2] == ids:
        return entry[1]
    dtype = _operand_type(node)
    memo[id(node)] = (node, dtype, ids, operands)
    return dtype


TYPE_MEMO = "tsql_type_memo"
TYPING_ENDED = "tsql_typing_ended_without_schema"


def _type_memo(rc):
    """The per-translation memo of ``sql_type`` ({id(node): (node, type, operand ids, operands)}), or None before P7
    ended (``rc.data[TYPING_ENDED]``), for a statement whose types it knows in part only, and outside a translation."""
    if rc is None:
        rc = active_context()
    if rc is None or not (rc.typed or rc.data.get(TYPING_ENDED)):
        return None
    memo = rc.data.get(TYPE_MEMO)
    if memo is None:
        memo = rc.data[TYPE_MEMO] = {}
    return memo


def sequence_type(node, rc=None):
    """The declared T-SQL type of the sequence of ``NEXT VALUE FOR`` (``node``) when the catalogue holds it
    (``schema.sequences``: {"schema.name" in lower case: T-SQL type text}, the schema dbo when the name has none),
    else None: SQL Server gives the value the type of its sequence (tinyint .. bigint, decimal(p,0)), and a guess
    changes the precision of a union or of an arithmetic result."""
    rc = rc if rc is not None else active_context()
    sequences = getattr(rc.schema, "sequences", None) if rc is not None and rc.schema is not None else None
    seq = node.this
    if not sequences or not isinstance(seq, exp.Column) or not seq.name:
        return None
    text = sequences.get("%s.%s" % ((seq.table or "dbo").lower(), seq.name.lower()))
    return build_type(text) if isinstance(text, str) else None


INT_PREDICATES = frozenset({"ISNUMERIC", "ISDATE"})
OFFSET_FUNCTIONS = frozenset({"TODATETIMEOFFSET", "SWITCHOFFSET"})
OFFSET_DIGITS = {T.DATETIME: 3, T.SMALLDATETIME: 0, T.DATE: 0}


def _offset_type(node):
    """TODATETIMEOFFSET(x, offset) and SWITCHOFFSET(x, offset): datetimeoffset with the fraction digits of x (3 for a
    datetime, 0 for a smalldatetime or a date, n for a datetime2(n) or datetimeoffset(n), 7 else), as SQL Server
    types them."""
    dtype = sql_type(node.expressions[0]) if node.expressions else None
    if dtype is None:
        digits = 7
    elif dtype.this in OFFSET_DIGITS:
        digits = OFFSET_DIGITS[dtype.this]
    elif dtype.this in (T.DATETIME2, T.TIMESTAMP, T.TIMESTAMPTZ):
        digits = min(fraction_digits(dtype), 7)
    else:
        digits = 7
    return build_type("datetimeoffset(%d)" % digits)


ZONE_SOURCES = frozenset({T.DATETIME, T.SMALLDATETIME, T.DATETIME2, T.TIMESTAMP, T.TIMESTAMPTZ})


def _zone_type(node):
    """``x AT TIME ZONE 'zone'``: datetimeoffset with the fraction digits of x (3 for a datetime, 0 for a
    smalldatetime, n for a datetime2(n) or a datetimeoffset(n)), as SQL Server 2022 types it. None for another x: a
    date, a time and a text raise Msg 8116 there, and x of unknown type stays unknown."""
    dtype = sql_type(node.this)
    if dtype is None or dtype.this not in ZONE_SOURCES:
        return None
    digits = OFFSET_DIGITS.get(dtype.this)
    return build_type("datetimeoffset(%d)" % (min(fraction_digits(dtype), 7) if digits is None else digits))


def _plain_type(node):
    """``sql_type`` of a node whose type needs no walk of its operands. YEAR, MONTH and DAY are int, as DATEPART
    (``exp.Extract``) is; ISNUMERIC and ISDATE are int, TODATETIMEOFFSET and SWITCHOFFSET datetimeoffset
    (``_offset_type``), and so is ``x AT TIME ZONE 'zone'`` (``_zone_type``): the edge pass refuses an edge of a child
    of unknown type in a typed statement, and ``ISNUMERIC(x) = 1`` and
    ``order_date AT TIME ZONE 'UTC' < SYSDATETIMEOFFSET()`` are common idioms."""
    if isinstance(node, exp.Count):
        return build_type("bigint" if node.args.get("big_int") else "int")
    if isinstance(node, (exp.Length, exp.StrPosition)) and not made(node):
        return _length_type(sql_type(unwrap_text_cast(node.this)))
    if isinstance(node, (exp.Length, exp.StrPosition, exp.Year, exp.Month, exp.Day)):
        return build_type("int")
    if isinstance(node, exp.Anonymous) and (node.name or "").upper() in INT_PREDICATES:
        return build_type("int")
    if isinstance(node, exp.Anonymous) and (node.name or "").upper() in OFFSET_FUNCTIONS and not node.meta_get(
            "tsql_made"):
        return _offset_type(node)
    if isinstance(node, exp.AtTimeZone) and not made(node):
        return _zone_type(node)
    if isinstance(node, exp.Anonymous) and (node.name or "").upper() == "TRUNC" and node.expressions:
        return sql_type(node.expressions[0])  # a TRUNC that another rule wrote (V01: TRUNC(AVG(int))) keeps the type
    dtype = tsql_type(node)
    return dtype if dtype is not None else _function_type(node)


FIXED_FUNCTION_TYPES = {"DATENAME": "nvarchar(30)", "QUOTENAME": "nvarchar(258)", "NCHAR": "nchar(1)",
                        "TSQLX_FORMAT": "nvarchar(4000)", "DB_NAME": "nvarchar(128)", "USER_NAME": "nvarchar(128)",
                        "HOST_NAME": "nvarchar(128)",
                        "SMALLDATETIMEFROMPARTS": "smalldatetime", "LOG10": "float", "VAR": "float", "VARP": "float",
                        "STDEVP": "float"}
PARTS_PRECISION = {name: (parts.kind, parts.precision) for name, parts in FROM_PARTS.items()
                   if parts.precision is not None}
LENGTH_FUNCTIONS = frozenset({"DATALENGTH", "PATINDEX"})


def _length_type(dtype):
    """The type of LEN, CHARINDEX (the searched text), DATALENGTH and PATINDEX of a text of the type ``dtype``: bigint
    for a max text, else int, also for text and ntext."""
    return build_type("bigint" if dtype is not None and text_length(dtype) == "max" else "int")


def _function_type(node):
    """The T-SQL type of a function of the user that the annotate pass leaves untyped, as SQL Server 2022 types it
    (measured with ``sys.dm_exec_describe_first_result_set``): a clock (GETDATE datetime, SYSDATETIME datetime2(7) ..);
    DATEADD and DATETRUNC the type of the date argument (a text datetime or datetime2(7), a number datetime for
    DATEADD), so that ``DATEADD(day, -30, GETDATE())`` and ``GETDATE() - 1`` are datetime; STR varchar(length) (10
    without a length, 8000 for a length that is no literal); FORMAT nvarchar(4000); DATENAME nvarchar(30); QUOTENAME
    nvarchar(258); NCHAR nchar(1); DATALENGTH and PATINDEX int (bigint of a max text); NEWID uniqueidentifier; ``x
    COLLATE c`` the type of x; GROUPING tinyint and GROUPING_ID int; PARSE and TRY_PARSE their type; the FROMPARTS
    functions their type and precision; DB_NAME, USER_NAME and HOST_NAME nvarchar(128); VAR, VARP and STDEVP float. None
    for a node that a rule made and for any other node."""
    if made(node):
        return None
    name = tsql_name(node)
    if isinstance(node, (exp.CurrentTimestamp, exp.CurrentTimestampLTZ)) or name in CLOCKS:
        found, digits = tsql_date_text.kind_of(node, None)
        return build_type(type_text(found, digits)) if found is not None else None
    if isinstance(node, (exp.DateAdd, exp.TimestampTrunc)):
        inner = sql_type(node.this)
        if inner is None:
            return None
        if inner.this in DATE_TYPES or inner.this in TIME_TYPES:
            return inner
        if kind(inner) == "text":
            return build_type("datetime" if isinstance(node, exp.DateAdd) else "datetime2(7)")
        if isinstance(node, exp.DateAdd) and kind(inner) in NUMBER_KINDS:
            return build_type("datetime")
        return None
    if isinstance(node, exp.NumberToStr):
        return build_type("nvarchar(4000)")
    if isinstance(node, exp.Collate):
        return sql_type(node.this)
    if isinstance(node, exp.Grouping):
        return build_type("tinyint")
    if isinstance(node, exp.GroupingId):
        return build_type("int")
    if isinstance(node, exp.Uuid):
        return build_type("uniqueidentifier")
    if isinstance(node, exp.TimestampFromParts):
        return build_type("datetime")
    if name in FIXED_FUNCTION_TYPES:
        return build_type(FIXED_FUNCTION_TYPES[name])
    args = list(node.expressions) if isinstance(node, exp.Anonymous) else []
    if name in LENGTH_FUNCTIONS and args:
        dtype = sql_type(args[-1])
        return _length_type(dtype) if dtype is not None else None
    if name == "STR" and args:
        if len(args) < 2:
            return build_type("varchar(10)")
        length = number_value(args[1])
        if length is not None and length == length.to_integral_value() and 1 <= length <= 8000:
            return build_type("varchar(%d)" % int(length))
        return build_type("varchar(8000)")
    if name in ("PARSE", "TRY_PARSE") and len(args) >= 2 and isinstance(args[1], exp.DataType):
        return args[1]
    if name in PARTS_PRECISION:
        family, slot = PARTS_PRECISION[name]
        digits = number_value(args[slot]) if len(args) > slot else None
        if digits is None or digits != digits.to_integral_value() or not 0 <= digits <= 7:
            return None
        return build_type("%s(%d)" % (family, int(digits)))
    return None


def _operand_type(node):
    """``sql_type`` of a node of ``TYPE_MEMO_CLASSES``: from the types of its operands (``OPERAND_TYPES``)."""
    for cls in type(node).__mro__:
        if cls in OPERAND_TYPES:
            return OPERAND_TYPES[cls](node)
    return tsql_type(node)


def _subquery_type(node):
    if isinstance(node.this, exp.Subquery) and not node.alias:
        return sql_type(node.this)  # ((SELECT ..)): the parentheses around a scalar subquery (B11 writes them)
    if isinstance(node.this, exp.Select) and len(node.this.expressions) == 1 \
            and not is_star(node.this.expressions[0]):
        item = node.this.expressions[0]  # a scalar subquery has the type of its one item
        return sql_type(item.this if isinstance(item, exp.Alias) else item)
    return tsql_type(node)


def _total_type(node):
    """SUM and AVG: tinyint, smallint and int give int, bigint bigint, smallmoney and money money, float and real
    float, and a decimal has 38 digits with the scale of the argument (AVG: ``avg_scale``)."""
    dtype = sql_type(_agg_arg(node))
    family = kind(dtype)
    if is_real(dtype):
        return build_type("float")
    if family == "decimal":
        return build_type("decimal(38,%d)" % (avg_scale(dtype) if isinstance(node, exp.Avg) else ps_of(dtype)[1]))
    if family == "int":
        return build_type("bigint" if dtype.this == T.BIGINT else "int")
    return build_type("money") if family == "money" else dtype


def _aggregate_argument_type(node):
    return sql_type(_agg_arg(node))


def _number_function_type(node):
    return function_result_type(function_name(node), sql_type(node.this))


def _first_operand_type(node):
    return sql_type(node.this)


def _coalesce_type(node):
    if node.args.get("is_null") and not is_untyped_null(node.this):
        return sql_type(node.this)  # ISNULL(NULL, b) has the type of b
    return _values_precedence(node)


def _values_precedence(node):
    return _precedence_type([node.this] + list(node.expressions))


def _case_type(node):
    return _precedence_type([i.args.get("true") for i in node.args.get("ifs") or ()] + [node.args.get("default")])


def _if_type(node):
    return _precedence_type([node.args.get("true"), node.args.get("false")])


def _within_group_type(node):
    """PERCENTILE_DISC(p) WITHIN GROUP (ORDER BY key) has the type of ``key``; the type of any other ordered-set
    function is its own (PERCENTILE_CONT: float)."""
    order = node.expression
    if isinstance(node.this, exp.PercentileDisc) and isinstance(order, exp.Order) and len(order.expressions) == 1:
        key = order.expressions[0]
        return sql_type(key.this if isinstance(key, exp.Ordered) else key)
    return sql_type(node.this)


set_type_owner(sql_type)


DERIVED_NONE = "none"  # meta["tsql_derived_type"] of a column that reads no derived source


def derived_column_type(column):
    """The T-SQL type of a column that reads a derived table, a CTE or VALUES (it has no
    catalogue key): the type of the matching item of its source as SQL Server types it. SQLGlot's
    annotate_types gives such a column the type of its own rules (AVG and ROUND are float there), and the X rules read
    this type. None for any other column (a base table column keeps the catalogue type). The answer is kept in
    ``meta["tsql_derived_type"]`` (``x10_derived_types`` resolves every column while the tree is whole; a copy that a
    rule makes keeps the mark). A set-operation source is typed by its owner ``set_operation_types``
    (``_derived_output_type``).

    The source is the binding of the column, so a cell column of a lateral VALUES and the value and ordinal columns of
    STRING_SPLIT are typed too. A copy of the column keeps the binding, so a detached copy is typed when its binding is
    known. An output column of a PIVOT has no binding: ``_pivot_column_type`` types it, and a column of its aggregate
    reads the relation that the PIVOT turns (``_pivot_input``)."""
    known = column.meta_get("tsql_derived_type")
    if known is not None:
        return None if isinstance(known, str) else known
    if column.meta_get("tsql_col") is not None or column.meta_get("tsql_expr_typing") or not column.name:
        return None
    source = _column_source(column) or _pivot_argument_source(column)
    dtype = None
    column.meta["tsql_expr_typing"] = True  # a CTE that reads itself (the recursive member)
    try:
        dtype = _derived_output_type(source, column.name.lower()) if source is not None else (
            _pivot_column_type(column) or _recursive_catalogue_type(column))
    finally:
        column.meta.pop("tsql_expr_typing", None)
    if column.parent is not None or source is not None:
        column.meta["tsql_derived_type"] = dtype if dtype is not None else DERIVED_NONE
    return dtype


def _derived_output_type(source, name):
    """The T-SQL type of the output column ``name`` of a derived source (``_column_source``): a set operation that is
    not the body of a recursive CTE gets the root type of that column from ``set_operation_types`` (the column that
    its leftmost SELECT names); every other source, and a set operation with a ``*`` or leaves of different widths,
    gets ``_source_output_type``. A STRING_SPLIT source gets the types
    of its outputs (``split_output_type``)."""
    kind_name, node, columns, recursive = source
    if kind_name == "function":
        return split_output_type(node, columns, name)
    if kind_name != "query" or recursive or not isinstance(unwrap_query(node), exp.SetOperation):
        return _source_output_type(source, name)
    first = unwrap_query(node)
    while isinstance(first, exp.SetOperation):
        first = unwrap_query(first.this)
    index = _item_index(first, columns, name) if isinstance(first, exp.Select) else None
    if index is None:
        return _source_output_type(source, name)
    typed = set_operation_types(node, written=True, columns=(index,), inner=False)
    if typed.rows is None:
        return _source_output_type(source, name)
    return typed.types[index]


def _pivot_input(pivot):
    """``tsql_binding.describe`` of the relation that ``pivot`` turns, without the PIVOT."""
    relation = pivot.parent
    pivots, relation.args["pivots"] = relation.args.get("pivots"), None
    try:
        return tsql_binding.describe(relation, active_context())
    finally:
        relation.args["pivots"] = pivots


def _one_pivot(relation):
    """The PIVOT of a relation that has one PIVOT of one aggregate and one IN list, and no UNPIVOT, or None."""
    pivots = relation.args.get("pivots") or ()
    if len(pivots) != 1 or pivots[0].args.get("unpivot"):
        return None
    fields = pivots[0].args.get("fields") or ()
    if len(fields) != 1 or not isinstance(fields[0], exp.In) or len(pivots[0].expressions) != 1:
        return None
    return pivots[0]


def _pivot_argument_source(column):
    """The derived source of a column of the aggregate of a PIVOT, or None."""
    pivot = tsql_binding.pivot_of(column)
    if pivot is None or pivot.parent is None or _one_pivot(pivot.parent) is not pivot \
            or column.find_ancestor(exp.In, exp.Pivot) is not pivot:
        return None
    kind_name, node, columns, recursive, _ = _pivot_input(pivot)
    return ("query" if kind_name == "derived" else kind_name, node, list(columns), recursive) \
        if kind_name in tsql_binding.RELATION_KINDS else None


def _pivot_output_type(relation, name):
    """The T-SQL type of the output column ``name`` of a relation with a PIVOT: a column of the IN list has the type of
    the aggregate, a kept column the type of its source column. ``tsql_binding.MISSING`` when the relation does not
    show the name, None when that or the type is not known."""
    pivot = _one_pivot(relation)
    alias = pivot.args.get("alias") if pivot is not None else None
    if pivot is None or (isinstance(alias, exp.TableAlias) and alias.columns):
        return None
    field, aggregate = pivot.args["fields"][0], pivot.expressions[0]
    if name in (entry.alias_or_name.lower() for entry in field.expressions):
        return sql_type(aggregate)
    if name in {column.name.lower() for column in (field.this, *aggregate.find_all(exp.Column))}:
        return tsql_binding.MISSING
    kind_name, node, columns, recursive, info = _pivot_input(pivot)
    if kind_name == "catalogue":
        return None if name in info.columns else tsql_binding.MISSING
    if kind_name not in tsql_binding.RELATION_KINDS:
        return None
    names = tsql_binding.outputs(kind_name, node, columns)
    if names is not None and name not in names:
        return tsql_binding.MISSING
    return _derived_output_type(("query" if kind_name == "derived" else kind_name, node, list(columns), recursive),
                                name)


def _pivot_column_type(column):
    """The T-SQL type of a column that reads the output of a relation with a PIVOT (``_pivot_output_type``), found in
    the innermost query of the scope chain that holds its name; None for every other column."""
    rc, name, qualifier = active_context(), column.name.lower(), (column.table or "").lower()
    holders, node = [], column.parent
    while node is not None and not isinstance(node, exp.CTE):
        if isinstance(node, exp.Pivot):
            return None
        if tsql_binding.is_holder(node):
            holders.append(node)
        node = node.parent
    if not any(relation.args.get("pivots") for holder in holders for relation in tsql_binding.relations(holder)) \
            or (not qualifier and tsql_binding.order_alias(column, holders[0], name)):
        return None
    for holder in holders:
        relations = [relation for relation in tsql_binding.relations(holder)
                     if not qualifier or _reader_name(relation) == qualifier]
        found = [_pivot_output_type(relation, name) if relation.args.get("pivots") else
                 tsql_binding.output(relation, name, rc) for relation in relations]
        held = [item for item in found if item is not tsql_binding.MISSING]
        if held or (qualifier and relations):
            return held[0] if len(held) == 1 and isinstance(held[0], exp.DataType) else None
    return None


def _reader_name(relation):
    """The name that qualifies the columns of a relation: the alias of its last PIVOT or UNPIVOT, else its own."""
    pivots = relation.args.get("pivots")
    return pivots[-1].alias.lower() if pivots else tsql_binding.relation_name(relation)


SPLIT_TYPES = "tsql_split_types"


def split_output_type(call, columns, name):
    """The T-SQL type of the output ``name`` of ``STRING_SPLIT(string, separator [,
    enable_ordinal])`` (``call``; ``columns`` the column list of its alias, else ``value`` and ``ordinal``), as SQL
    Server types it: ``value`` is nvarchar when the string or the separator is nvarchar or nchar, else varchar, of
    the length of the string (max for a max string); ``ordinal`` is bigint. None for another output and for a string
    that is not text, or text of no declared length (its type is unknown, and its conversion is refused)."""
    names = list(columns) if columns else list(tsql_binding.function_outputs(call))
    if name not in names or not call.expressions:
        return None
    index = names.index(name)
    if index == 1:
        return build_type("bigint")
    if index != 0:
        return None
    string = call.expressions[0]
    dtype = sql_type(string)
    length = text_length(dtype) if kind(dtype) == "text" else None
    if length is None:
        return None
    unicode = any(unicode_text(arg) for arg in call.expressions[:2])
    if unicode and isinstance(length, int) and length > 4000:
        length = "max"
    return build_type("%s(%s)" % ("nvarchar" if unicode else "varchar", length))


def _source_tuple(binding):
    """(kind, node, alias column names, cte recursive) of a relation binding (kind "query" for a derived table, a
    CTE or an APPLY query, "values" for VALUES, "function" for STRING_SPLIT)."""
    kind_name = "query" if binding.kind == "derived" else binding.kind
    return kind_name, binding.source, list(binding.columns), binding.recursive


def _recursive_catalogue_type(column):
    """The catalogue type of a column that a member of a recursive CTE reads through a ``*`` of the anchor, and of a
    text or ntext column behind any ``*`` (SQLGlot types both as TEXT)."""
    rc, dtype = active_context(), tsql_type(column)
    binding, read = tsql_binding.binding_of(column, rc), dtype is not None and dtype.this == T.TEXT
    for _ in range(tsql_binding.STAR_DEPTH):
        origin = binding.origin if binding is not None else None
        if origin is None or origin.kind == "catalogue":
            info = rc.schema.side.get(tuple(origin.key)) if read and origin is not None else None
            return build_type(info.tsql) if info is not None and info.tsql else None
        read = read or origin.recursive
        binding = tsql_binding.through_star(origin, rc) if origin.index is None else None
    return None


def _column_source(column):
    """(kind, node, alias column names, cte recursive) of the derived source that ``column`` reads, from its binding
    (``tsql_binding.binding_of``: the innermost query that holds it outwards, a correlated reference to an outer
    query, a MERGE USING source, the FROM sources of an UPDATE; an output that the ``*`` of the first branch of a
    derived source shows is the output of the relation behind that ``*``); None for a catalogue column and an
    unknown name."""
    rc = active_context()
    binding = tsql_binding.binding_of(column, rc)
    for _ in range(tsql_binding.STAR_DEPTH):
        origin = binding.origin if binding is not None else None
        if origin is None or origin.kind not in tsql_binding.RELATION_KINDS:
            return None
        if origin.kind != "derived" or origin.index is not None:
            return _source_tuple(origin)
        binding = tsql_binding.through_star(origin, rc)
    return None


def _branches(query, recursive):
    """The SELECT branches of a query (a UNION: every branch, left first; a recursive CTE: its anchor), or None when
    a branch is not a SELECT. Parentheses around a branch do not count. The walk keeps its own stack, so a chain of
    1,000 branches needs no recursion."""
    query = unwrap_query(query.this if isinstance(query, exp.Subquery) else query)
    if recursive:
        while isinstance(query, exp.SetOperation):
            query = unwrap_query(query.this)
        return [query] if isinstance(query, exp.Select) else None
    out = []
    stack = [query]
    while stack:
        node = unwrap_query(stack.pop())
        if isinstance(node, exp.SetOperation):
            stack.append(node.expression)
            stack.append(node.this)
        elif isinstance(node, exp.Select):
            out.append(node)
        else:
            return None
    return out


SET_OPERATORS = {exp.Union: "UNION", exp.Intersect: "INTERSECT", exp.Except: "EXCEPT"}


@dataclasses.dataclass(eq=False)
class SetOpEdge:
    """One node of a set-operation tree and the edges to its two operands.
    ``node`` is the ``exp.SetOperation``; ``operator`` "UNION", "UNION ALL", "INTERSECT" or "EXCEPT" (with " ALL"
    when the node keeps duplicates); ``children`` its two operands in order (left, right), each without the
    parentheses that have no alias: an ``exp.SetOperation`` (it has its own record) or a leaf query (a SELECT, a
    VALUES); ``parent`` the index of the record of the parent node in the list of ``setop_edges``, None for the root;
    ``types`` the type slot: one T-SQL type per output column of the node, None until ``set_operation_types``
    fills it."""
    node: exp.Expr
    operator: str
    children: tuple
    parent: int = None
    types: list = None


SETOP_MODIFIERS = ("order", "limit", "offset")


def _setop_group(operand):
    """One operand of a set operation as SQL Server evaluates it: the operand without its unaliased parentheses (a
    leaf query), or for a set operation the group (node, left group, right group) of its chain. The chain is the
    left spine of set operations without parentheses and without ORDER BY, TOP or OFFSET below its top (the chain of
    Q12, ``tsql_rows._flatten_set_chain``, here without recursion); INTERSECT goes before UNION and EXCEPT, the
    others from left to right."""
    top = unwrap_query(operand)
    if not isinstance(top, exp.SetOperation):
        return top
    ops, node = [], top
    while True:
        ops.append((node, node.expression))
        left = node.this
        if not isinstance(left, exp.SetOperation) or any(left.args.get(k) is not None for k in SETOP_MODIFIERS):
            break
        node = left
    ops.reverse()
    terms, pending, current = [], [], left
    for node, right in ops:
        if isinstance(node, exp.Intersect):
            current = (node, current, right)
        else:
            terms.append(current)
            pending.append(node)
            current = right
    terms.append(current)
    group = terms[0]
    for node, right in zip(pending, terms[1:]):
        group = (node, group, right)
    return group


def setop_edges(query):
    """The records (``SetOpEdge``) of the set-operation tree of ``query`` as SQL Server evaluates it, parent before
    child, the left operand before the right one: [] when ``query`` (without its parentheses) is not a set operation.
    Parentheses first, then INTERSECT before UNION and EXCEPT, then from left to right. Each record is the node of the
    tree that holds its operator, and ``children`` are its
    operands in SQL Server's order, which can differ from the node's own ``this`` and ``expression``. The walk keeps
    its own stack, so a chain of 1,000 branches needs no recursion."""
    root = _setop_group(query)
    if not isinstance(root, tuple):
        return []
    edges = []
    stack = [(root, None)]
    while stack:
        (node, left, right), parent = stack.pop()
        sides = [side if isinstance(side, tuple) else _setop_group(side) for side in (left, right)]
        children = tuple(side[0] if isinstance(side, tuple) else side for side in sides)
        name = SET_OPERATORS.get(type(node), type(node).__name__.upper())
        edges.append(SetOpEdge(node, name if node.args.get("distinct") else name + " ALL", children, parent))
        index = len(edges) - 1
        for side in reversed(sides):
            if isinstance(side, tuple):
                stack.append((side, index))
    return edges


def setop_leaves(edges, query=None):
    """[(leaf query, index of the record that holds it)] of the records of ``setop_edges``, from left to right; for a
    query that is no set operation (no records) [(``query`` without its parentheses, None)]."""
    if not edges:
        return [(unwrap_query(query), None)] if query is not None else []
    index_of = {id(edge.node): i for i, edge in enumerate(edges)}
    leaves, stack = [], [0]
    while stack:
        item = stack.pop()
        if isinstance(item, tuple):
            leaves.append(item)
            continue
        for child in reversed(edges[item].children):
            found = index_of.get(id(child))
            stack.append(found if found is not None else (child, item))
    return leaves


SetOpTypes = collections.namedtuple("SetOpTypes", "edges leaves rows vtypes types lossy")


def _setop_skip(value, skip):
    return skip is not None and skip(value)


def set_operation_types(query, written=False, prepare=None, skip=None, columns=None, inner=True):
    """The one owner of the types of a set operation and of its edges. Returns
    ``SetOpTypes(edges, leaves, rows, vtypes, types, lossy)``:

    * ``edges``: ``setop_edges(query)`` with the type slot of each record filled, one T-SQL type per output column
      (None when unknown). The root record has the union type of all its leaves: the union rules are associative,
      and a literal keeps its own digits there (the type that X29 and the conversion point always used). A record
      below the root has the union type of its own two operands (``_precedence_type``; an operand that is a set
      operation takes part with its type), as SQL Server types each set operation, in each column where a leaf
      value converts with a loss to the root type (``_merges_values``): only there can an edge below the root
      differ, because the union types only grow toward the root; its other columns stay None. ``inner`` False
      leaves every record below the root untyped.
    * ``leaves``: ``setop_leaves``; ``rows``: the select-list values of each leaf (None when a leaf is no SELECT, has
      a ``*``, or the leaves differ in width); ``vtypes``: {id(value): ``sql_type``}, after ``prepare(value)`` (the
      conversion point first types the clock functions, NEWID and NEXT VALUE FOR of a written value).
    * ``types``: the root type of each column; for a query that is no set operation the type of its one value.
    * ``lossy``: the indexes of the columns typed below the root (a leaf value there converts with a loss).

    ``written``: the kinds of written values (``_precedence_type``); ``skip(value)``: a value that takes no part in
    the union (at the conversion point NULL, DEFAULT and an untyped variable); ``columns``: the column indexes to
    type (the others stay None). The records are typed from the last to the first (each child before its parent),
    with no recursion."""
    edges = setop_edges(query)
    leaves = setop_leaves(edges, query)
    rows = []
    for leaf, _ in leaves:
        if not isinstance(leaf, exp.Select) or any(is_star(i) for i in leaf.expressions):
            rows = None
            break
        rows.append([i.unalias() for i in leaf.expressions])
    if rows is not None and (not rows or any(len(row) != len(rows[0]) for row in rows)):
        rows = None
    if rows is None:
        return SetOpTypes(edges, leaves, None, {}, None, ())
    width = len(rows[0])
    wanted = range(width) if columns is None else [i for i in columns if 0 <= i < width]
    vtypes = {}
    for row in rows:
        for i in wanted:
            if prepare is not None:
                prepare(row[i])
            vtypes[id(row[i])] = sql_type(row[i])
    types = [None] * width
    for i in wanted:
        values = [row[i] for row in rows if not _setop_skip(row[i], skip)]
        if values:
            types[i] = vtypes[id(values[0])] if len(rows) == 1 else _precedence_type(values, written, vtypes)
    lossy = ()
    if edges:
        for edge in edges:
            edge.types = [None] * width
        edges[0].types = list(types)
        if inner and len(edges) > 1:
            lossy = tuple(i for i in wanted if types[i] is not None and any(
                not _setop_skip(row[i], skip) and _merges_values(
                    vtypes[id(row[i])], _kind_from(row[i], vtypes[id(row[i])], written), types[i]) for row in rows))
            if lossy:
                _type_inner_edges(edges, leaves, rows, vtypes, lossy, written, skip)
    return SetOpTypes(edges, leaves, rows, vtypes, types, lossy)


def null_pairs(typed, index):
    """The ids of the first NULL of each set operation of two branches that are both a bare NULL in the column ``index``
    of ``typed``, whose union type is known and no text: PostgreSQL resolves a chain of UNION in pairs, two untyped NULL
    give text, and the number or date of a later branch does not match it; Oracle then loses the names of its ORDER
    BY."""
    union = typed.types[index] if typed.types is not None else None
    if not typed.edges or union is None or kind(union) == "text":
        return frozenset()
    branches = {}
    for (_, record), row in zip(typed.leaves, typed.rows):
        branches.setdefault(record, []).append(row[index])
    return frozenset(id(values[0]) for values in branches.values()
                     if len(values) == 2 and all(is_untyped_null(value) for value in values))


def _type_inner_edges(edges, leaves, rows, vtypes, wanted, written, skip):
    """The type slots of the records below the root (``set_operation_types``): each record over its two operands, a
    set-operation operand by a stand-in column of its type; an operand that is NULL in every row takes no part."""
    leaf_rows = {id(leaf): row for (leaf, _), row in zip(leaves, rows)}
    index_of = {id(edge.node): j for j, edge in enumerate(edges)}
    stand = [exp.column("u_") for _ in edges]
    empty = [set() for _ in edges]
    for j in range(len(edges) - 1, 0, -1):
        edge = edges[j]
        for i in wanted:
            pairs, unknown = [], False
            for child in edge.children:
                k = index_of.get(id(child))
                if k is not None:
                    if i in empty[k]:
                        continue
                    if edges[k].types[i] is None:
                        unknown = True
                        break
                    pairs.append((stand[k], edges[k].types[i]))
                    continue
                value = leaf_rows[id(child)][i]
                if not _setop_skip(value, skip) and not null_constant(value):
                    pairs.append((value, vtypes[id(value)]))
            if unknown:
                continue
            if not pairs:
                empty[j].add(i)
                continue
            edge.types[i] = _precedence_type([m for m, _ in pairs], written, {id(m): t for m, t in pairs})


def _float_digits(dtype):
    """The decimal digits that a float type keeps: 7 for real (float(1) to float(24)), else 15."""
    return 7 if is_real(dtype) else 15


def _merges_values(vtype, vkind, union):
    """True when SQL Server's conversion of values of the type ``vtype`` (of the kind ``vkind``; a text
    literal is text) to the type ``union`` can give two different values one value, so that a set operation keeps
    them apart at ``vtype`` and merges them at ``union``: a text into another family ('1' and '01' are 1), a
    decimal, money or integer into a decimal of a smaller scale (the 38-digit limit: 1.11 and 1.12 of decimal(38,2)
    are 1 in decimal(38,0)), a decimal or float into money with more than 4 decimals, an exact number of more digits
    than a float (15) or a real (7) keeps, a time into datetime, smalldatetime or fewer fraction digits, a date or
    time value into fewer fraction digits."""
    if vtype is None or union is None or vtype is union or (
            vtype.this == union.this and type_params(vtype) == type_params(union)):
        return False
    uk = kind(union)
    if vkind == "text":
        return uk != "text"
    if uk == "decimal" and vkind in ("decimal", "money", "int", "bit"):
        pv, pu = ps_of(vtype), ps_of(union)
        return pv is not None and pu is not None and pv[1] > pu[1]
    if uk == "money" and vkind in ("decimal", "float"):
        pv = ps_of(vtype) if vkind == "decimal" else None
        return pv is None or pv[1] > 4
    if uk == "float" and vkind in ("decimal", "money", "int", "bit"):
        pv = ps_of(vtype)
        return pv is None or pv[0] > _float_digits(union)
    if vkind == "time" and uk == "date":
        return union.this not in (T.DATETIME2, T.TIMESTAMPTZ) or fraction_digits(vtype) > fraction_digits(union)
    if vkind == uk and uk in ("date", "time"):
        return union.this in FINE_TYPES and vtype.this == union.this and \
            fraction_digits(vtype) > fraction_digits(union)
    return False


def _setop_problem(typed, written=False, skip=None):
    """(column index, record, type before, type after) of the first edge where SQL
    Server's conversion at each set operation and the translation's one conversion of every leaf to the root type
    (X29, the conversion point) can give other rows or values; None when every edge agrees. Two cases:

    * a set operation inside another one that compares its rows (UNION, INTERSECT, EXCEPT) at a type whose
      conversion to the root type merges values. A
      UNION under another UNION, INTERSECT or EXCEPT is exempt: that operation compares the same rows again at its
      own type, so the inner merge changes nothing (a flat chain of UNION);
    * a value that two edges on its way to the root convert with a loss (1.45 of decimal(38,2) is 1.5 in decimal(38,1)
      and then 2 in decimal(38,0); one conversion gives 1), also under UNION ALL alone.

    Only the columns of ``typed.lossy`` can have such an edge (no leaf value of the others converts with a loss). A
    column of unknown type is not decided here (the path of the flat union stays). Until a measured set-operation
    matrix certifies SQL Server's behaviour for such a tree, the caller refuses it."""
    edges, rows = typed.edges, typed.rows
    if len(edges) < 2 or rows is None or typed.types is None or not typed.lossy:
        return None
    index_of = {id(edge.node): j for j, edge in enumerate(edges)}
    leaf_rows = {id(leaf): row for (leaf, _), row in zip(typed.leaves, rows)}
    merged_above = [False] * len(edges)
    for j in range(1, len(edges)):
        parent = edges[j].parent
        merged_above[j] = merged_above[parent] or not edges[parent].operator.endswith(" ALL")
    for i in typed.lossy:
        root_type = typed.types[i]
        steps = [0] * len(edges)
        for j in range(len(edges) - 1, -1, -1):
            edge = edges[j]
            here = root_type if j == 0 else edge.types[i]
            if here is None:
                continue
            best = 0
            for child in edge.children:
                k = index_of.get(id(child))
                if k is not None:
                    before, before_kind, count = edges[k].types[i], kind(edges[k].types[i]), steps[k]
                else:
                    value = leaf_rows[id(child)][i]
                    if _setop_skip(value, skip) or null_constant(value):
                        continue
                    before = typed.vtypes.get(id(value))
                    before_kind, count = _kind_from(value, before, written), 0
                if before is None:
                    continue
                if _merges_values(before, before_kind, here):
                    count += 1
                    if count >= 2:
                        return i, edge, before, here
                best = max(best, count)
            steps[j] = best
            if j and not edge.operator.endswith(" ALL") and not (edge.operator == "UNION" and merged_above[j]) \
                    and _merges_values(here, kind(here), root_type):
                return i, edge, here, root_type
    return None


def _item_index(select, columns, name):
    """Index of the item named ``name`` in ``select`` (by the alias column list when there is one), or None."""
    if columns:
        if any(is_star(i) for i in select.expressions):
            return None
        return columns.index(name) if name in columns else None
    for index, item in enumerate(select.expressions):
        if not is_star(item) and (item.alias_or_name or "").lower() == name:
            return index
    return None


def _source_items(source, name):
    """The values of the output column ``name`` of a derived source (``_column_source``): the cells of a VALUES
    column, or the item of each branch of a query (the first branch gives the name, its position the item; a ``*`` of
    the first branch leads to the source that it shows). None when they are not known."""
    while True:
        kind_name, node, columns, recursive = source
        if kind_name == "values":
            if name not in columns or not isinstance(node, exp.Values):
                return None
            index = columns.index(name)
            rows = [row.expressions if isinstance(row, exp.Tuple) else [row] for row in node.expressions]
            return [row[index] for row in rows if len(row) > index] or None
        branches = _branches(node, recursive) if kind_name == "query" else None
        if not branches:
            return None
        index = _item_index(branches[0], columns, name)
        if index is not None:
            items = [tsql_binding.item_at(branch.expressions, index, columns or branches[0].expressions)
                     for branch in branches]
            return None if None in items else [item.unalias() for item in items]
        found = None if columns else tsql_binding.behind_stars(branches[0], name, active_context())
        if found in (None, tsql_binding.MISSING) or found.origin.kind not in tsql_binding.RELATION_KINDS:
            return None
        source = _source_tuple(found.origin)


def _source_output_type(source, name):
    values = _source_items(source, name)
    if not values:
        return None
    if source[0] == "values" or len(values) > 1:
        return values_type(values, written=True)
    return sql_type(values[0])


# string functions whose T-SQL result type follows their text argument
TEXT_RESULT_CLASSES = (exp.Left, exp.Right, exp.Substring, exp.Upper, exp.Lower, exp.Initcap, exp.Trim, exp.Replace,
                       exp.Reverse, exp.Translate, exp.Repeat, exp.Stuff, exp.Concat)


UNICODE_PARTS = {exp.Replace: ("expression", "replacement"), exp.Stuff: ("expression",), exp.Translate: ("to",)}


def _written_count(node):
    return None if node is None or _typed_literal(node) else int_value(node)


def _operand_width(node, widths, least=False):
    if node is None:
        return None
    text = unwrap_text_cast(node)
    if least and literal_text(text) == "" and not text.meta_get("tsql_v01_value"):
        return 0
    query = text.this if isinstance(text, exp.Subquery) else None
    if isinstance(query, exp.Select) and query.args.get("for_"):
        return "max"
    return result_text_width(text, widths, least)


def _operand_size(node, widths):
    width = _operand_width(node, widths)
    return width if isinstance(width, int) and width == text_size(unwrap_text_cast(node)) else None


def _measured_size(node, unicode, widths=None):
    size = _operand_size(node.this, widths) if isinstance(node, (exp.Repeat, exp.Stuff)) else None
    if size is None:
        return None
    if isinstance(node, exp.Repeat):
        times = _written_count(node.args.get("times"))
        return min(size * times, text_limit(unicode)) if times is not None and times > 0 else None
    start, length = _written_count(node.args.get("start")), _written_count(node.args.get("length"))
    insert = _operand_size(node.expression, widths)
    if None in (start, length, insert) or not 1 <= start <= size or not 0 <= length <= size - start + 1:
        return None
    return min(max(size - length + insert, 1), text_limit(unicode))


def _text_function_type(node):
    """T-SQL type of a string function that no rule changed (LEFT, UPPER ..): the type of its text argument (LEFT and
    RIGHT of a text that is not max with a literal length: that length; SUBSTRING with a literal length: at most that
    length; REPLICATE with a literal count and STUFF with a literal start and length: ``_measured_size``; REPLACE, STUFF
    and TRANSLATE are nvarchar when an argument of ``UNICODE_PARTS`` is Unicode); CONCAT the sum of its parts."""
    if isinstance(node, exp.Concat):
        return _concat_type(list(node.expressions[1:] if isinstance(node, exp.ConcatWs) else node.expressions))
    arg = unwrap_text_cast(node.this)
    dtype = sql_type(arg)
    if kind(dtype) != "text" and not str_literal(arg):
        return tsql_type(node) if kind(tsql_type(node)) == "text" else build_type("varchar(8000)")
    unicode = unicode_text(arg)
    parts = [node.args.get(key) for key in UNICODE_PARTS.get(type(node), ())] if not unicode else []
    wide = any(part is not None and unicode_text(unwrap_text_cast(part)) for part in parts)
    measured = _measured_size(node, unicode or wide)
    if wide or measured is not None:
        length = measured if measured is not None else text_size(arg)
        length = min(length, text_limit(True)) if wide and isinstance(length, int) else length or text_limit(True)
        return build_type("%s(%s)" % ("nvarchar" if unicode or wide else "varchar", length))
    if isinstance(node, (exp.Left, exp.Right)) and text_size(arg) != "max" \
            and _written_count(node.expression) is not None:
        size = max(_written_count(node.expression), 1)
        return build_type(("nvarchar(%d)" if unicode else "varchar(%d)") % min(size, 4000 if unicode else 8000))
    count = _written_count(node.args.get("length")) if isinstance(node, exp.Substring) else None
    if count is not None and isinstance(text_size(arg), int):
        return build_type(("nvarchar(%d)" if unicode else "varchar(%d)") % min(text_size(arg), max(count, 1)))
    if dtype is None:
        size = max(len(literal_text(arg) or ""), 1)
        return build_type(("nvarchar(%d)" if unicode else "varchar(%d)") % size)
    if dtype.this in (T.CHAR, T.NCHAR):  # SQL Server 2022: RTRIM, SUBSTRING, UPPER .. of char(n) are varchar(n)
        length = text_length(dtype)
        return build_type(("nvarchar(%s)" if dtype.this == T.NCHAR else "varchar(%s)") % length)
    return dtype


FIRST_VALUE_CLASSES = (exp.Window, exp.Nullif, exp.Lag, exp.Lead, exp.FirstValue, exp.LastValue, exp.IgnoreNulls,
                       exp.RespectNulls)
OPERAND_TYPES = {
    **dict.fromkeys(OPS, _arith_type), exp.Subquery: _subquery_type, exp.Sum: _total_type, exp.Avg: _total_type,
    exp.Min: _aggregate_argument_type, exp.Max: _aggregate_argument_type, exp.Pow: _power_type,
    **{cls: _number_function_type for cls, _ in FUNCTION_NODES if cls is not exp.Pow},
    **dict.fromkeys(FIRST_VALUE_CLASSES, _first_operand_type),
    exp.WithinGroup: _within_group_type, exp.Greatest: _values_precedence, exp.Least: _values_precedence,
    exp.Coalesce: _coalesce_type, exp.Case: _case_type, exp.If: _if_type,
    **dict.fromkeys(TEXT_RESULT_CLASSES, _text_function_type)}
TYPE_MEMO_CLASSES = tuple(OPERAND_TYPES)


def _agg_arg(node):
    arg = node.this
    if isinstance(arg, exp.Distinct) and arg.expressions:
        return arg.expressions[0]
    return arg


def text_size(node):
    """Declared length of a text expression (int), "max", or None; of a literal its own length, "max" for a max text
    (a literal over 8,000 characters or 4,000 Unicode ones, the value of a max variable); of the value of a variable
    the length of its type."""
    return _sized_text(node, sql_type(node))


def _sized_text(node, dtype):
    declared = text_length(dtype)
    if declared == "max" or not str_literal(node) or (declared is not None and node.meta_get("tsql_v01_value")):
        return declared
    return max(text_units(literal_text(node)), 1)


def value_size(node):
    size = text_size(node)
    return max(text_units(literal_text(node)), 1) if str_literal(node) and size != "max" else size


WIDE_TEXT_RESULTS = (exp.Replace, exp.Repeat, exp.Stuff, exp.Translate)
SAME_WIDTH_RESULTS = (exp.Upper, exp.Lower, exp.Trim, exp.Reverse, exp.Max, exp.Min, exp.Subquery, *FIRST_VALUE_CLASSES)
PART_RESULTS = (exp.Substring, exp.Left, exp.Right)


def _part_count(node):
    return _written_count(node.args.get("length") if isinstance(node, exp.Substring) else node.expression)


def _longest_result(node, limit, widths):
    size = _operand_width(node.this, widths, least=True)
    if not isinstance(size, int) or isinstance(node, (exp.Replace, exp.Translate)):
        return limit
    if isinstance(node, exp.Repeat):
        times = _written_count(node.args.get("times"))
        return limit if times is None else min(max(size * times, 1), limit)
    start, length = _written_count(node.args.get("start")), _written_count(node.args.get("length"))
    insert = _operand_width(node.expression, widths, least=True)
    if start is not None and not 1 <= start <= size or length is not None and length < 0:
        return 1
    deleted = min(length or 0, 1 if start is None else size - start + 1)
    return min(max(size - deleted + (insert if isinstance(insert, int) else 0), 1), limit)


def result_text_width(node, widths=None, least=False):
    """The length that the text result of ``node`` can have (an int, "max" or None): ``text_size``, but the SQL Server
    limit for REPLACE, REPLICATE, STUFF and TRANSLATE, whose type has the length of their text argument here
    (``_measured_size`` gives the length of a REPLICATE and a STUFF with literal numbers), also inside UPPER, LOWER, a
    TRIM, REVERSE, NULLIF, ISNULL, SUBSTRING, LEFT, RIGHT, MAX, MIN, a window function and a scalar subquery, in a
    CONCAT or string ``+``, and behind a derived column.
    ``least``: the length that SQL Server gives it at least, also where its type is not measured: the length of the
    longest text that it can give (``_longest_result``)."""
    node = unparen(unwrap_text_cast(node))
    widths = {} if widths is None else widths
    if id(node) in widths:
        return widths[id(node)]
    size = widths[id(node)] = text_size(node)
    if not isinstance(size, int):
        if size is None and isinstance(node, WIDE_TEXT_RESULTS):
            widths[id(node)] = text_limit(unicode_text(node))
        return widths[id(node)]
    limit = text_limit(unicode_text(node))
    if isinstance(node, WIDE_TEXT_RESULTS):
        widths[id(node)] = _longest_result(node, limit, widths) if least \
            else _measured_size(node, unicode_text(node), widths) or limit
        return widths[id(node)]
    values = _width_parts(node)
    parts = [result_text_width(value, widths, least) for value in values]
    if parts and all(isinstance(part, int) for part in parts):
        joined = sum(parts) if isinstance(node, (exp.Concat, exp.Add)) else max(parts)
        if least and isinstance(node, (exp.Concat, exp.Add)):
            joined += max(size - sum(text_size(value) or 0 for value in values), 0)
        count = _part_count(node) if isinstance(node, PART_RESULTS) else None
        size = 1 if least or isinstance(node, SAME_WIDTH_RESULTS + PART_RESULTS) else size
        widths[id(node)] = max(size, min(joined, limit if count is None else max(count, 1), limit))
    return widths[id(node)]


def _width_parts(node):
    if isinstance(node, exp.Subquery):
        query = node.this
        single = isinstance(query, exp.Select) and len(query.expressions) == 1 and not query.args.get("for_")
        return [query.expressions[0].unalias()] if single else []
    if isinstance(node, (exp.Max, exp.Min)):
        return [_agg_arg(node)]
    if isinstance(node, SAME_WIDTH_RESULTS) or (isinstance(node, exp.Coalesce) and node.args.get("is_null")):
        return [node.this]
    if isinstance(node, PART_RESULTS):
        return [] if isinstance(node, (exp.Left, exp.Right)) and _part_count(node) is not None else [node.this]
    if isinstance(node, (exp.Case, exp.If, exp.Coalesce)):
        return [value for value in result_values(node) if value is not None and not is_untyped_null(value)]
    if isinstance(node, exp.Concat) and not isinstance(node, exp.ConcatWs):
        return [part for part in node.expressions if kind_of(part) == "text"]
    if isinstance(node, exp.Add) and not made(node):
        operands = []
        while isinstance(node, exp.Add) and not made(node):
            operands.append(node.expression)
            node = unparen(node.this)
        return operands + [node]
    if isinstance(node, exp.Column) and node.meta_get("tsql_col") is None:
        return [item for item in _pg_derived_items(node) or () if not is_untyped_null(item)]
    return []


def unicode_text(node):
    if isinstance(node, exp.National) or node.meta_get("tsql_national"):
        return True
    dtype = sql_type(node)
    return dtype is not None and (dtype.this in UNICODE_TYPES or bool(dtype.meta_get("tsql_national")))


def bit_value(node):
    """True for a bit / boolean value (a column or a converted value), not for a predicate."""
    if isinstance(node, (exp.Predicate, exp.Connector, exp.Not, exp.Is)):
        return False
    return kind_of(node) == "bit"


def bit_boolean(node, rc):
    """True for a bit value that is a boolean on the target. On PostgreSQL a bit column is boolean, but the value of a
    bit variable is an INT: the core marks it ``tsql_v01_value`` and writes it as a number, ``CAST(.. AS INT)`` or a
    CASE of 1 and 0 (``_pg_integer_form``). ISNULL / COALESCE and NULLIF of such a value have its type: NULLIF the
    type of its first value, COALESCE the type of its first value that is no NULL of the user's text."""
    if not bit_value(node):
        return False
    if rc.postgres:
        inner = node
        while isinstance(inner, (exp.Paren, exp.Coalesce, exp.Nullif)):
            if isinstance(inner, exp.Coalesce):
                values = [inner.this] + list(inner.expressions)
                inner = next((v for v in values if not (isinstance(v, exp.Null) and not v.meta_get(
                    "tsql_v01_value"))), inner.this)
            else:
                inner = inner.this
        if _pg_integer_form(inner):
            return False
    return True


def _pg_integer_form(node, known=None):
    """True for a bit value written as an integer on PostgreSQL: a variable value of the core, a number, a CAST to a
    type that is not boolean (a T-SQL CAST to bit is a boolean there), a CASE whose results are numbers, NULL or
    such values, a scalar subquery of such a value (the core reads a variable that a query assigns through one), or
    arithmetic (the ~ & | ^ forms of the core for a bit value: ~@b is 1 - b, an integer). ``known``: the answers of one
    call, so that a CTE that several references read is read one time."""
    known = {} if known is None else known
    while isinstance(node, exp.Paren):
        node = node.this
    if id(node) not in known:
        known[id(node)] = _integer_form(node, known)
    return known[id(node)]


def _integer_form(node, known):
    if node.meta_get("tsql_v01_value") or number_value(node) is not None:
        return True
    if isinstance(node, exp.Subquery) and isinstance(node.this, exp.Select) and len(node.this.expressions) == 1:
        return _pg_integer_form(node.this.expressions[0].unalias(), known)
    if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Neg, exp.BitwiseAnd, exp.BitwiseOr,
                         exp.BitwiseXor, exp.BitwiseNot)):
        return True
    if isinstance(node, exp.Cast):
        return node.to is not None and node.to.this not in (T.BOOLEAN, T.BIT)
    if isinstance(node, FIRST_VALUE_CLASSES):
        return _pg_integer_form(node.this, known)
    results = result_values(node)
    if results:
        return all(r is None or isinstance(r, exp.Null) or _pg_integer_form(r, known) for r in results)
    if isinstance(node, exp.Column) and node.meta_get("tsql_col") is None:
        items = _pg_derived_items(node)
        values = [i for i in items or () if not isinstance(i, exp.Null)]
        return bool(values) and all(_pg_integer_form(i, known) for i in values)
    return False


def _pg_derived_items(column):
    """The items of the derived source of ``column`` that give its value, through the binding
    resolver (``_column_source``), or None when the source is unknown or not a query or VALUES."""
    if column.meta_get("tsql_pg_items"):
        return None
    source = _column_source(column)
    if source is None:
        return None
    column.meta["tsql_pg_items"] = True
    try:
        return _source_items(source, column.name.lower())
    finally:
        column.meta.pop("tsql_pg_items", None)


PG_MONEY_DECIMALS = 2
BINARY_WHOLE_DIGITS = {True: 3, False: 11}
MONEY_DECIMALS_DETAIL = ("a value of column %s can have more than two decimals: the column has the type money of "
                         "PostgreSQL, which rounds it to two, and SQL Server keeps four; write ROUND(value, 2), or "
                         "give the column the type numeric(19,4)")
TEXT_DECIMALS = re.compile(r"[^.eE]*(?:\.(\d*))?\s*")
WHOLE_RESULTS = (exp.Ceil, exp.Floor, exp.Sign)
OPERAND_DECIMALS = (exp.Paren, exp.Neg, exp.Abs, exp.Sum, exp.Min, exp.Max, *FIRST_VALUE_CLASSES)


def refuse_money_decimals(value, column, rc):
    if not rc.postgres or not is_pg_money(column.target_type) or isinstance(value, (exp.Null, exp.Var)):
        return
    decimals = most_decimals(value, rc, {})
    if decimals is None or decimals > PG_MONEY_DECIMALS:
        rc.refuse("R25", node=value, detail=MONEY_DECIMALS_DETAIL % column.name)


def most_decimals(node, rc, seen):
    if id(node) not in seen:
        exact = ps_of(sql_type(node))
        seen[id(node)] = exact[1] if exact is not None else None
        bounds = seen[id(node)], _value_decimals(node, rc, seen)
        seen[id(node)] = min((digits for digits in bounds if digits is not None), default=None)
    return seen[id(node)]


def _binary_loses_decimals(value, real):
    number, exact = number_value(value), ps_of(sql_type(value))
    if number is not None:
        digits = number.adjusted() + 1
    elif str_literal(value):
        digits = len(literal_text(value).strip().lstrip("+-").split(".")[0])
    elif exact is not None:
        digits = exact[0] - exact[1]
    else:
        return real and not _real_typed(value)
    return digits > BINARY_WHOLE_DIGITS[real]


def _value_decimals(node, rc, seen):
    dtype = sql_type(node)
    binary, real = kind(dtype) == "float", is_real(dtype)

    def most(parts):
        parts = [part for part in parts if part is not None and not null_constant(part)]
        found = [most_decimals(part, rc, seen) for part in parts]
        if None in found or binary and any(
                digits and _binary_loses_decimals(part, real) for part, digits in zip(parts, found)):
            return None
        return max(found, default=0)
    number = number_value(node)
    if number is not None:
        digits = max(-number.normalize().as_tuple().exponent, 0)
        return None if binary and digits and _binary_loses_decimals(node, real) else digits
    if null_constant(node) or isinstance(node, WHOLE_RESULTS):
        return 0
    if str_literal(node):
        found = TEXT_DECIMALS.fullmatch(literal_text(node))
        return len((found.group(1) or "").rstrip("0")) if found is not None else None
    if isinstance(node, exp.Column):
        info = rc.column(node)
        if info is not None:
            return PG_MONEY_DECIMALS if rc.postgres and is_pg_money(info.target_type) else None
        items = _pg_derived_items(node)
        return most(items) if items else None
    if isinstance(node, exp.Mul):
        parts = [most([node.this]), most([node.expression])]
        found = None if None in parts else sum(parts)
        return None if real and found else found
    if isinstance(node, (exp.Add, exp.Sub, exp.Mod)):
        found = most([node.this, node.expression])
        return None if real and found else found
    if isinstance(node, OPERAND_DECIMALS):
        found = most([_agg_arg(node), node.args.get("default")])
        return None if found and isinstance(node, exp.Sum) and _real_typed(_agg_arg(node)) else found
    if isinstance(node, exp.Round):
        digits = int_value(node.args.get("decimals"))
        bounds = most([node.this]), max(digits, 0) if digits is not None else None
        return min((bound for bound in bounds if bound is not None), default=None)
    if isinstance(node, (exp.Cast, exp.Convert)):
        return most([cast_parts(node)[0]])
    if isinstance(node, exp.Subquery) and isinstance(node.this, exp.Select) and len(node.this.expressions) == 1:
        return most([node.this.expressions[0].unalias()])
    results = result_values(node)
    return most(results) if results else None


def column_info(node, rc):
    return rc.column(node) if isinstance(node, exp.Column) else None


def is_clob(node, rc):
    info = column_info(node, rc)
    return info is not None and (info.target_type or "").upper() in ("CLOB", "NCLOB")


def avg_scale(arg_type):
    """X03/X04: the TRUNC scale of AVG(x) for the T-SQL type of x: 0 for an integer type, max(s, 6) for
    decimal(p,s), 4 for money; None when SQL Server does not truncate (float) or the type is unknown."""
    k = kind(arg_type)
    if k == "int":
        return 0
    if k == "decimal":
        return max(ps_of(arg_type)[1], 6)
    if k == "money":
        return 4
    return None


CLOCK_TYPES = {"GETDATE": "datetime", "GETUTCDATE": "datetime", "SYSDATETIME": "datetime2(7)",
               "SYSUTCDATETIME": "datetime2(7)", "SYSDATETIMEOFFSET": "datetimeoffset(7)"}


def _write_function_type(node):
    """The T-SQL type of a clock function, NEWID or DATEADD that has no type yet (P7 types only the queries):
    GETDATE() datetime, SYSDATETIME() datetime2(7), NEWID() uniqueidentifier, DATEADD the type of its date argument
    (a text is datetime). NEXT VALUE FOR is bigint, the widest integer type of a sequence and the type of a sequence
    without AS: the catalogue does not know the sequence types, and SQL Server checks the value against the column type.
    that bigint is for the range check only. The node gets the mark
    ``tsql_seq_assumed``: a union whose type depends on the declared type of the sequence is refused
    (``sequence_union_problem``; SQL Server refuses NEXT VALUE FOR in a set operation itself). None for any other
    node."""
    if isinstance(node, exp.NextValueFor):
        node.meta["tsql_seq_assumed"] = True
        return build_type("bigint")
    if isinstance(node, exp.Uuid):
        return build_type("uniqueidentifier")
    if isinstance(node, exp.CurrentTimestamp):
        return build_type("datetime")
    if isinstance(node, exp.Anonymous) and (node.name or "").upper() in CLOCK_TYPES and not node.expressions:
        return build_type(CLOCK_TYPES[node.name.upper()])
    if isinstance(node, exp.DateAdd):
        if str_literal(node.this):
            return build_type("datetime")
        dtype = sql_type(node.this)
        return dtype.copy() if kind(dtype) in ("date", "time") else None
    return None


WRITE_FUNCTION_CLASSES = (exp.Uuid, exp.CurrentTimestamp, exp.Anonymous, exp.DateAdd, exp.NextValueFor)


def _same_type(a, b):
    return a is not None and b is not None and a.sql(dialect="tsql") == b.sql(dialect="tsql")


FINE_TYPES = (T.DATETIME2, T.TIMESTAMPTZ, T.TIME)


MAX_INPUT_ARGS = {exp.Substring: ("this",), exp.Left: ("this",), exp.Right: ("this",), exp.Repeat: ("this",),
                  exp.Stuff: ("this", "expression"), exp.StrPosition: ("this",)}
MAX_INPUT_TYPES = (T.VARCHAR, T.NVARCHAR, T.VARBINARY)


def max_input(node):
    """True when the text input of SUBSTRING, LEFT, RIGHT, REPLICATE, STUFF (the text or the inserted text) or CHARINDEX
    (the searched text) has a max type (varchar(max), nvarchar(max), varbinary(max)): SQL Server converts the count, the
    start and the length to bigint then (measured on SQL Server 2022: SUBSTRING(CAST('abc' AS varchar(max)), 1,
    CAST(2147483648 AS bigint)) is 'abc', a start of 2147483648 gives '', -2147483649 with the length 2147483652 gives
    'ab', LEFT and RIGHT give 'abc', CHARINDEX with the start 2147483648 is 0, STUFF with that start is NULL and with
    that length 'x', REPLICATE of '' is ''; a value past the bigint range raises Msg 8115 for bigint, 2147483648.7 is
    2147483648). The other inputs, text and ntext included, take int (Msg 8115 for int; also CHARINDEX of a max text in
    a text that is not max)."""
    for slot in MAX_INPUT_ARGS.get(type(node), ()):
        dtype = sql_type(unwrap_text_cast(node.args.get(slot)))
        if dtype is not None and dtype.this in MAX_INPUT_TYPES and text_length(dtype) == "max":
            return True
    return False


UNION_CAST_KINDS = ("int", "decimal", "money", "float", "date", "time")


def is_square(node):
    """True for the POWER node that the parser builds for SQUARE(x) (float in T-SQL, so X20 leaves it)."""
    return node.meta_get("tsql") == "SQUARE"


# -- S: string functions --------------------------------------------------------------------------------------------

STRING_TYPES_MAX = {True: "nvarchar(4000)", False: "varchar(8000)"}


def result_text_type(node, size=None, others=()):
    """T-SQL type of a string-function result over ``node``: nvarchar when ``node`` or one of ``others`` is Unicode,
    max when ``node`` is max, else ``size`` (default the SQL Server limit 8000 / 4000)."""
    unicode = any(value is not None and unicode_text(value) for value in (node, *others))
    length = text_size(node) if node is not None else None
    if length == "max":
        return "nvarchar(max)" if unicode else "varchar(max)"
    if isinstance(size, int):
        return ("nvarchar(%d)" if unicode else "varchar(%d)") % max(min(size, 4000 if unicode else 8000), 1)
    return STRING_TYPES_MAX[unicode]


def _real_typed(node):
    return is_real(sql_type(node))
