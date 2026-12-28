import functools
import re
from decimal import Decimal, InvalidOperation

from sqlglot import exp

from .tsql_base import ARITHMETIC, T, literal_text, text_length
from .tsql_facts import TRY_LEAD_WHITE, Raise, read_number_text
from .tsql_nodes import (DBL_MIN, MONEY_TRY_RANGE, TSQL_INT, case, cast_parts, cast_to, compare, dpipe, fn, is_null,
                         lit, not_null, num, oracle_lob_of_null, own, paren, result_values)
from .tsql_types import _pg_integer_form, bit_value, kind, kind_of, sql_type


def int_text_value(text, int_kind):
    """SQL Server CAST(text AS int type) of a literal (``tsql_facts.read_number_text``): spaces around the number and
    after the sign are ignored, '' and a lone sign are 0; None when SQL Server raises (not an integer, out of range)."""
    value = read_number_text(text, TSQL_INT.get(int_kind, "int"))
    return None if isinstance(value, Raise) else int(value)


def bit_text_flag(text):
    """SQL Server CAST(text AS bit) of a literal: True, False, or None when it raises."""
    value = read_number_text(text, "bit")
    return None if isinstance(value, Raise) else value != 0


def _pg_late_zero():
    """``0 * PG_BACKEND_PID()``: a zero that PostgreSQL does not fold when it plans the statement (a STABLE
    function). PostgreSQL folds a constant expression in every branch of a CASE at plan time, also in a branch that
    never runs (the PostgreSQL manual, 4.2.14), so the error branch of a constant value raised before the CASE ran:
    a VALUES row, a variable or a literal of a MERGE source or a CTE. The run-time errors of
    this module add it on PostgreSQL."""
    return exp.Mul(this=num(0), expression=fn("PG_BACKEND_PID"))


def raise_text(value, rc, kind_text):
    """A run-time error for a text that SQL Server cannot convert (a value no number or boolean accepts). On
    PostgreSQL the text gets an empty suffix of a STABLE function (``_pg_late_zero``), so the error waits for the
    run time."""
    if rc.oracle:
        return fn("TO_NUMBER", dpipe([lit("x"), value]))
    late = fn("SUBSTR", lit("x"), num(1), _pg_late_zero())
    return exp.Cast(this=dpipe([lit("x"), value, late]), to=exp.DataType.build(kind_text, dialect="postgres"))


def raise_overflow(value, rc, pg_type="INTEGER"):
    """A run-time overflow error where SQL Server raises one (8115, 232, 234): ``CAST(LENGTH(<text of value>) + 10 AS
    NUMBER(1))`` (Oracle ORA-01438, PostgreSQL numeric field overflow: the same error class as SQL Server, which the
    engine checks compare), typed ``pg_type`` on PostgreSQL ("TEXT" for a text branch; Oracle: TO_CHAR for it); on
    PostgreSQL the length gets ``_pg_late_zero``. Its nodes are target SQL, made by X05. The nodes are NULL exactly
    when the value is
    NULL (``tsql_strict``): a NULL test of the guard never reads the error itself (SPACE(2.7) raised ORA-01438)."""
    if kind_of(value) == "text":
        text = value
    else:
        text = own(fn("TO_CHAR", value) if rc.oracle else exp.Cast(this=value, to=exp.DataType.build(
            "TEXT", dialect="postgres")), "X05", strict=True)
    length = exp.Add(this=own(fn("LENGTH", text), "X05", "int", strict=True), expression=num(10))
    if not rc.oracle:
        length = exp.Add(this=length, expression=_pg_late_zero())
    too_big = own(exp.Cast(this=length, to=exp.DataType.build("NUMBER(1)" if rc.oracle else "NUMERIC(1, 0)",
                                                              dialect="oracle" if rc.oracle else "postgres")), "X05",
                  strict=True)
    if rc.oracle:
        return own(fn("TO_CHAR", too_big), "X05", strict=True) if pg_type == "TEXT" else too_big
    return own(exp.Cast(this=too_big, to=exp.DataType.build(pg_type, dialect="postgres")), "X05", strict=True)


def raise_argument(value, rc):
    """A run-time error for an invalid argument (SQL Server 9828, TRANSLATE): ``LN(LENGTH(value) * 0)`` (Oracle
    ORA-01428, PostgreSQL cannot take logarithm of zero), as text."""
    zero = exp.Mul(this=fn("LENGTH", value), expression=num(0))
    if rc.oracle:
        return fn("TO_CHAR", fn("LN", zero))
    return exp.Cast(this=fn("LN", exp.Add(this=zero, expression=_pg_late_zero())),
                    to=exp.DataType.build("TEXT", dialect="postgres"))


NCHAR_LIMIT = 2000


def _const_text(node):
    """The text of a string literal, also of CAST(literal AS varchar(n)), TRY_CAST and CONVERT (cut to n, or to 30
    without a length, as SQL Server cuts it); else None. A constant must fold: PostgreSQL evaluates CAST(constant AS
    DOUBLE PRECISION) at plan time, also in a CASE branch that the row never takes."""
    text = literal_text(node)
    if text is not None:
        return text
    while isinstance(node, exp.Paren):
        node = node.this
    value, to, _, _ = cast_parts(node)
    text = literal_text(value)
    if text is None or not isinstance(to, exp.DataType) or to.this not in (T.VARCHAR, T.NVARCHAR):
        return None
    length = text_length(to)
    return text if length == "max" else text[:30 if length is None else length]


def _float_text_value(text, real):
    """SQL Server TRY_CAST(text AS float | real) of a literal: ("number", cleaned text), ("zero", None) or ("null",
    None)."""
    value = read_number_text(text, "real" if real else "float")
    if isinstance(value, Raise):
        return "null", None
    if value == 0:
        return "zero", None
    return "number", text.lstrip(TRY_LEAD_WHITE).rstrip(" ").replace("d", "e").replace("D", "e")


MONEY_ZERO = Decimal("0.0000")
"""The money value of a text without a digit ('', '   ', '$'): 0 with the 4 decimals of money (finish 1c, the class
cells of the read-CAST matrix: PostgreSQL showed 0 where SQL Server shows 0.0000)."""


def _money_text_value(text, to):
    """SQL Server TRY_CAST(text AS money | smallmoney) of a literal: the Decimal, or None."""
    value = read_number_text(text, MONEY_TRY_RANGE[to][0])
    if isinstance(value, Raise):
        return None
    return (Decimal(value.numerator) / value.denominator).quantize(MONEY_ZERO)


GUID_RE = r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
UUID_PATTERN = r"^(\{%s\}|%s)" % (GUID_RE, GUID_RE)
UUID_PREFIX = re.compile(r"^(?:\{(%s)\}|(%s))" % (GUID_RE, GUID_RE))


def uuid_text_value(text):
    """The uniqueidentifier that SQL Server reads from ``text`` (measured on SQL Server 2022): the 8-4-4-4-12 hex
    form at the start, or that form in braces at the start; every character after it is ignored ('<guid>wrong',
    '<guid> x', '{<guid>}x' and '<guid>}' are that guid); a blank or another character before it, a brace that is not
    closed, or fewer digits raise Msg 8169 (TRY_CAST: NULL). None when the text is not one."""
    found = UUID_PREFIX.match(text)
    return (found.group(1) or found.group(2)) if found else None


def overflow_case(value, low, high, rc, result=None, pg_type="INTEGER"):
    return case([(exp.Between(this=value.copy(), low=num(low), high=num(high)),
                  value.copy() if result is None else result),
                 (not_null(value.copy()), raise_overflow(value.copy(), rc, pg_type))])


def _smallmoney_guard(value, rc, to=T.SMALLMONEY, low=None, high=None):
    """``CASE WHEN v BETWEEN -214748.3648 AND 214748.3647 THEN v WHEN v IS NOT NULL THEN <overflow> END``; ``to``
    T.MONEY: the range of money; ``low`` and
    ``high``: the range of the plan of the target finalizer (``finalize``)."""
    if low is None:
        _, low, high = MONEY_TRY_RANGE[to]
    value = value.copy()
    value.meta["tsql_made"] = "X05"  # the rules of this walk have seen it
    return overflow_case(value, low, high, rc, pg_type="NUMERIC")


PG_NO_BOOLEAN_CAST = frozenset({T.SMALLINT, T.TINYINT, T.UTINYINT, T.BIGINT, T.DECIMAL, T.DOUBLE, T.FLOAT, T.MONEY,
                                T.SMALLMONEY})


def _pg_boolean(node):
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, (exp.Predicate, exp.Connector, exp.Not, exp.Boolean)):
        return True
    return bit_value(node) and not _pg_integer_form(node)


def pg_cast_sql(generator, node):
    """The PostgreSQL 16 cast hook for bit and boolean: PostgreSQL
    has a cast from boolean to integer only, so a CAST of a boolean value (a bit column, a comparison, TRUE / FALSE;
    not the INT of a bit variable) to SMALLINT, BIGINT, NUMERIC, DOUBLE PRECISION or REAL is written through INT
    (``CAST(CAST(b AS INT) AS SMALLINT)``), the value SQL Server gives (1 or 0). Every other CAST is the generator's."""
    to = node.args.get("to")
    if isinstance(to, exp.DataType) and to.this in PG_NO_BOOLEAN_CAST and isinstance(node.this, exp.Expression) \
            and _pg_boolean(node.this):
        return "CAST(CAST(%s AS INT) AS %s)" % (generator.sql(node, "this"), generator.sql(node, "to"))
    return generator.cast_sql(node)


ORACLE_LOB_NULLS = {"CLOB": "TO_CLOB(NULL)", "NCLOB": "TO_NCLOB(NULL)", "BLOB": "TO_BLOB(HEXTORAW(NULL))"}


def oracle_cast_sql(generator, node):
    return ORACLE_LOB_NULLS.get(oracle_lob_of_null(node)) or generator.cast_sql(node)


def oracle_minus_sql(generator, node):
    text = generator.sql(node, "this")
    return "-(%s)" % text if text.startswith("-") else "-" + text


FLOAT_LITERAL_TEXT = re.compile(r"(?:[0-9]+\.?[0-9]*|\.[0-9]+)[eE][+-]?[0-9]+")
WIDE_INT_RANGE = (2147483648, 9223372036854775807)


def user_number_literal(node):
    """True for a number literal of the user's T-SQL text or a copy of one (the node number of P7, not a node that a
    rule made: ``tsql_rule_made``); a literal that a rule builds (the bounds of a range guard, ``1E19`` of a decimal
    check) is the rule's own NUMBER constant."""
    return isinstance(node, exp.Literal) and not node.is_string and node.meta_get("nid") is not None \
        and not node.meta_get("tsql_rule_made") and not node.meta_get("tsql_money")


def float_literal(node):
    """True for a T-SQL float literal (a number with an exponent: ``1E-300``, ``2.5e0``) of the user, or a number
    literal that a rule typed float (the ``tsql_type`` mark: the value of a V01 float variable, which V01 writes
    without its exponent), that is still a float (``sql_type``: a rule that typed the literal otherwise is followed)."""
    if not isinstance(node, exp.Literal) or node.is_string or kind(sql_type(node)) != "float":
        return False
    return bool(node.meta_get("tsql_type")) or (
        user_number_literal(node) and FLOAT_LITERAL_TEXT.fullmatch(node.name or "") is not None)


def _double_text(text):
    """The shortest text of the double value of the number text ``text`` (``1e-300`` for the 300 decimals that V01
    writes), or None when it is not a finite double."""
    try:
        value = float(Decimal(text))
    except (InvalidOperation, ValueError, OverflowError):
        return None
    return repr(value) if value not in (float("inf"), float("-inf")) else None


def subnormal_literal(node):
    """True for a float literal whose text is not 0 and whose binary64 value is below ``DBL_MIN`` in size (subnormal,
    or 0 below the binary64 range): SQL Server reads it as 0, the targets
    keep the subnormal value and raise for a value below the range (ORA-01426, PostgreSQL 'out of range')."""
    try:
        number = Decimal(node.name)
        value = float(number)
    except (InvalidOperation, ValueError, OverflowError):
        return False
    return number != 0 and abs(value) < float(DBL_MIN)


def _literal_precision(text):
    """The precision that SQL Server gives the number literal ``text`` without an exponent: its integer digits after
    the leading zeros and all its fraction digits (0 for another text)."""
    found = re.fullmatch(r"([0-9]*)(?:\.([0-9]*))?", text or "")
    if found is None:
        return 0
    return len(found.group(1).lstrip("0")) + len(found.group(2) or "")


def zero_subnormal_literals(root, rc=None):
    """P5: a
    float literal of the user's text whose binary64 value is subnormal is 0 there (``SELECT 1E-310``, ``DECLARE @f
    float = 1E-310``), while a computed value keeps it (``DECLARE @f float = 1E-300 * 1E-10`` is 1E-310): the literal
    becomes 0E0 before V01 folds, so a value that V01 computes is written as it is (the generators zeroed every
    subnormal literal, also the value that V01 wrote for the product). A literal below the binary64 range is 0E0 too
    (``subnormal_literal``).

    A float
    literal above the binary64 range is Msg 168 when SQL Server compiles the batch, also in a predicate that no row
    reaches and in TRY_CAST (1E309, -1E309, 1.8E308, 100E307, 1E99999, 1.7976931348623159E308; the text
    1.797693134862315807E308 rounds to the maximum, 1.797693134862315808E308 does not): with ``rc``, R25 with that
    message. Oracle raised ORA-01426 and PostgreSQL 'out of range' (an error class that is no Msg 168). A number
    literal without an exponent whose precision passes 38 is Msg 1007 there (``_literal_precision``: 39 integer
    digits, 0. and 39 fraction digits, 1. and 38 zeros, also in a predicate that no row reaches and in TRY_CAST; 38
    digits and leading zeros are read), where both targets returned the number: R25 with that message."""
    for node in list(root.find_all(exp.Literal)):
        if node.is_string:
            continue
        if rc is not None and not node.meta_get("tsql_money") and _literal_precision(node.name) > 38:
            rc.refuse("R25", node=node, detail="SQL Server raises an error here (Msg 1007: the number '%s' is out of "
                                               "the range for numeric representation (maximum precision 38))"
                                               % node.name[:40])
        if not FLOAT_LITERAL_TEXT.fullmatch(node.name or ""):
            continue
        if rc is not None and _double_text(node.name) is None:
            rc.refuse("R25", node=node, detail="SQL Server raises an error here (Msg 168: the floating point value "
                                               "'%s' is out of the range of computer representation (8 bytes))"
                                               % node.name[:40])
        if subnormal_literal(node):
            new = exp.Literal.number("0E0")
            new.meta.update(node.meta)
            node.replace(new)
    return None


def oracle_literal_sql(generator, node):
    """The owner of the Oracle spelling of a T-SQL float literal: a BINARY_DOUBLE
    literal (``1.5E0D``), the binary64 value that SQL Server rounds the literal to (``9007199254740993E0 =
    9007199254740992E0`` is true there; a NUMBER literal kept the decimal text and was false). The Infinity and NaN
    of its arithmetic raise where the value leaves the arithmetic (``x05_float_exit``). A float value that a rule
    wrote without an exponent (V01: DECLARE @f float = 1E-300 gave 300 decimals, ORA-00923, and 1E308 309 digits,
    ORA-01426) is the shortest text of its double. Every other literal is the generator's."""
    text = generator.literal_sql(node)
    if not float_literal(node):
        return text
    if FLOAT_LITERAL_TEXT.fullmatch(node.name or "") is None:
        text = _double_text(node.name) or text
    return text + ("F" if node.meta_get("tsql_v01_real") else "D")


class Readers:
    def __init__(self, root):
        self.root, self.operands = root, {}

    @functools.cached_property
    def named(self):
        found = {}
        for node in self.root.find_all(exp.Column, exp.Table):
            found.setdefault((type(node), node.name.lower()), []).append(node)
        return found

    def of(self, table, name):
        readers = {table.alias_or_name.lower()}
        if isinstance(table, exp.CTE):
            readers |= {source.alias_or_name.lower() for source in self.named.get((exp.Table, table.alias.lower()), ())}
        return [column for column in self.named.get((exp.Column, name), ())
                if not column.table or column.table.lower() in readers]


def _decimal_operand(node, readers=None):
    """True when the value of the integer literal ``node`` is a decimal operand of + - * / %: directly, under its
    parentheses and its minus, or as the result of a CASE, COALESCE, NULLIF, MIN, MAX or scalar subquery that is a
    decimal (``ISNULL(<bigint>, 9223372036854775807)`` is a bigint and ``-2147483648`` an int by ``sql_type``: their
    literals stay). With ``readers`` (``Readers`` of the statement) also as the output column of a derived table, CTE
    or VALUES table that is such an operand; each output is read one time."""
    known, outputs, stack = {} if readers is None else readers.operands, {}, [node]
    while stack:
        use = _operand_use(stack.pop())
        found = use is True
        if readers is not None and isinstance(use, tuple):
            output = id(use[0]), use[1]
            found = known.get(output)
            if found is None and output not in outputs:
                outputs[output] = False
                stack.extend(readers.of(*use))
        if found:
            known.update(dict.fromkeys(list(outputs)[:1], True))
            return True
    known.update(outputs)
    return False


def _operand_use(operand):
    while operand.parent is not None:
        parent = operand.parent
        if isinstance(parent, ARITHMETIC):
            return True
        if isinstance(parent, (exp.Select, exp.Tuple)) and operand.arg_key == "expressions":
            table, name = _output_of(parent, operand)
            if table is None or name is not None:
                return None if table is None else (table, name)
            operand, parent = table.this, table
        if not _passes_value(parent, operand):
            return None
        operand = parent
    return None


def _passes_value(parent, operand):
    if isinstance(parent, exp.If) and isinstance(parent.parent, exp.Case):
        return operand.arg_key == "true"
    if isinstance(parent, exp.Alias):
        return True
    if isinstance(parent, exp.Nullif):
        passes = operand.arg_key == "this"
    elif isinstance(operand, exp.If) and isinstance(parent, exp.Case):
        passes = operand.arg_key == "ifs"
    else:
        passes = isinstance(parent, (exp.Paren, exp.Neg, exp.Min, exp.Max, exp.Subquery)) \
            or any(value is operand for value in result_values(parent))
    return passes and kind(sql_type(parent)) == "decimal"


def _output_of(row, item):
    name, table = item.alias_or_name, row.parent
    while isinstance(table, exp.SetOperation) or (
            isinstance(table, (exp.Values, exp.Subquery)) and not table.alias
            and isinstance(table.parent, (exp.SetOperation, exp.Subquery, exp.Lateral))):
        table = table.parent
    if not isinstance(table, (exp.Subquery, exp.CTE, exp.Values, exp.Lateral)):
        return None, None
    if isinstance(table, exp.Subquery) and not isinstance(table.parent, (exp.From, exp.Join, exp.Merge)):
        return table, None
    columns = table.args["alias"].args.get("columns") if table.args.get("alias") is not None else None
    if columns and item.index < len(columns):
        name = columns[item.index].name
    return table, name.lower()


def wide_decimal_operand(node, readers=None):
    return user_number_literal(node) and re.fullmatch(r"[0-9]+", node.name or "") is not None \
        and WIDE_INT_RANGE[0] <= int(node.name) <= WIDE_INT_RANGE[1] and kind(sql_type(node)) == "decimal" \
        and _decimal_operand(node, readers)


def postgres_literal_sql(generator, node):
    """SQL Server types an integer literal
    past the int range as decimal(p,0) (``sql_type``), PostgreSQL types one up to 9223372036854775807 as bigint. An
    operand of + - * / % then overflows the bigint range on PostgreSQL where SQL Server computes the decimal
    (``SELECT 9223372036854775807 + 1`` is 9223372036854775808 on SQL Server and Oracle, 'bigint out of range' on
    PostgreSQL): such a user literal is ``CAST(n AS NUMERIC)`` there, also when a CASE, COALESCE or derived table
    stands between it and the operator (``wide_decimal_operand``; ``x00_decimal_operands`` marks it in the T-SQL tree,
    because the generator takes an IIF out of its parent). A literal in a comparison, an IN list, a TOP or
    a function keeps its bigint form (PostgreSQL compares a bigint and a numeric by value, and a bigint key keeps its
    index). A float literal or float variable value is a double precision value."""
    text = generator.literal_sql(node)
    if float_literal(node):
        if FLOAT_LITERAL_TEXT.fullmatch(node.name or "") is None:
            text = _double_text(node.name) or text
        return "CAST(%s AS DOUBLE PRECISION)" % text
    if node.meta_get("tsql_decimal_operand") or wide_decimal_operand(node):
        return "CAST(%s AS NUMERIC)" % text
    return text


# -- X12, X13: the type of the first argument -----------------------------------------------------------------------

# the longest SQL Server text of an integer type (sign included)
INT_TEXT_SIZE = {T.INT: 11, T.BIGINT: 20, T.SMALLINT: 6, T.TINYINT: 3, T.UTINYINT: 3, T.BIT: 1, T.BOOLEAN: 1}


ORACLE_TEXT_BYTES = 4000


def text_cut(value, length, rc):
    """The first ``length`` characters (Oracle SUBSTR: CAST to a shorter NVARCHAR2 raises ORA-01401)."""
    if rc.oracle:
        return fn("SUBSTR", value, num(1), num(length))
    return exp.Cast(this=value, to=exp.DataType.build("VARCHAR(%d)" % length, dialect="postgres"))


def lob_text(cast, value, length):
    if length > ORACLE_TEXT_BYTES and cast.meta_get("tsql_cast_src") == "implicit:first":
        return fn("SUBSTR", value, num(1), num(length))
    return fn("DBMS_LOB.SUBSTR", value, num(length), num(1))


def exact_float_column(node, rc):
    """True for a column that the catalogue types as float but the target holds as exact decimals: Oracle NUMBER or
    FLOAT, PostgreSQL numeric without a precision (tsql_schema; the V01 rule of the core reads them the same way)."""
    info = rc.column(node) if isinstance(node, exp.Column) else None
    if info is None:
        return False
    target = (info.target_type or "").strip().upper()
    return (target == "FLOAT" or bool(re.match(r"(NUMBER|NUMERIC|DECIMAL)\b", target))) \
        and (info.tsql or "").strip().lower().startswith(("float", "real"))


def exact_float(value, rc):
    """True when every float part of ``value`` is an ``exact_float_column``, so the
    binary-float rounding of SQL Server (``float_to_decimal``) does not apply: the value is an exact decimal on the
    target, as in the base translation."""
    origins = []
    for node in value.walk():
        if kind(sql_type(node)) == "float" and not any(kind(sql_type(c)) == "float" for c in node.iter_expressions()):
            origins.append(node)
    return bool(origins) and all(exact_float_column(n, rc) for n in origins)


def float_to_decimal(value, p, scale, rc):
    """CAST(float AS decimal(p,s)): SQL Server rounds the binary value half away from zero at s (the Oracle and
    PostgreSQL CAST, and Oracle ROUND(BINARY_DOUBLE, s), round a 15-17 digit decimal text instead: 1.005 gives 1.01,
    4.45 * 0.3 gives 1.34; SQL Server 1.00 and 1.33): ``CAST(<exact round> AS NUMBER(p, s) | NUMERIC(p, s))``."""
    if rc.oracle:
        return cast_to(exact_round_oracle(value, scale), "decimal(%d,%d)" % (p, scale), rc)
    return exp.Cast(this=exact_round(value, num(scale)),
                    to=exp.DataType.build("NUMERIC(%d, %d)" % (p, scale), dialect="postgres"))


ORACLE_TINY_FLOAT = "1E-100"
POSTGRES_TINY_FLOAT = "1E-280"


def binary_parts(value, oracle):
    """The builders (sign, mantissa, power) of a binary64 ``value`` other than 0 as exact target integers: ``value =
    sign() * mantissa() / power()`` with the 53-bit mantissa ``|x| * 2^k``, k = 53 - FLOOR(LOG2 |x|), and
    ``power(extra)`` = 2^(k + extra). Each call gives new nodes."""
    exact = "NUMBER" if oracle else "NUMERIC"

    def cast(node, type_text):
        return exp.Cast(this=node, to=exp.DataType.build(type_text, dialect="oracle" if oracle else "postgres"))

    def size():
        return fn("ABS", value.copy())

    def exponent(extra=0):
        log = fn("LOG", num(2), size()) if oracle else exp.Div(this=fn("LN", size()), expression=fn("LN", num(2)))
        shift = exp.Sub(this=num(53 + extra), expression=fn("FLOOR", log))
        return shift if oracle else cast(shift, "INTEGER")

    def sign():
        return cast(fn("SIGN", value.copy()), exact)

    def mantissa():
        two = exp.Var(this="2D") if oracle else cast(num(2), "DOUBLE PRECISION")
        scaled = exp.Mul(this=size(), expression=fn("POWER", two, exponent()))
        return cast(scaled if oracle else cast(scaled, "BIGINT"), exact)

    def power(extra=0):
        if oracle:
            return fn("POWER", num(2), cast(exponent(extra), exact))
        return fn("POWER", cast(num(2), exact), exponent(extra))
    return sign, mantissa, power


def exact_round_oracle(value, scale, trunc=False):
    """Oracle: ROUND of the exact binary value of a BINARY_DOUBLE, half away from zero: the 53-bit mantissa
    ``m = |x| * 2^k`` is an exact integer (k = 53 - FLOOR(LOG(2, |x|))), and NUMBER divides it by 2^k with 38
    digits: ``SIGN(x) * ROUND(m / 2^k, s)``; 0 rounds as it is, and so does |x| below ``ORACLE_TINY_FLOAT``. |x| >=
    2^52 is an integer: ``exact_integer_oracle``. ``scale`` is an
    int or an expression (ROUND(x, @n)); ``trunc`` truncates with TRUNC in each branch (ROUND(x, n, 1)). Oracle
    ROUND and TRUNC of a BINARY_DOUBLE read its 17-digit decimal instead."""
    def v():
        return value.copy()

    def s():
        return num(scale) if isinstance(scale, int) else scale.copy()

    sign, mantissa, power = binary_parts(value, True)
    exact = fn("TRUNC" if trunc else "ROUND", exp.Div(this=mantissa(), expression=power()), s())
    plain = fn("TRUNC" if trunc else "ROUND", exp.Cast(this=v(), to=exp.DataType.build("NUMBER", dialect="oracle")),
               s())
    return case([(is_null(v()), exp.Null()),
                 (exp.or_(compare(exp.EQ, v(), num(0)), compare(exp.LT, fn("ABS", v()), num(ORACLE_TINY_FLOAT))),
                  plain),
                 (compare(exp.GTE, fn("ABS", v()), num(4503599627370496)),
                  fn("TRUNC" if trunc else "ROUND", exact_integer_oracle(v()), s()))],
                exp.Mul(this=sign(), expression=exact))


def exact_integer_oracle(value):
    """Oracle: the exact NUMBER of a BINARY_DOUBLE ``value`` that is an integer: CAST(x AS NUMBER) keeps 17 significant
    digits (160978210179491616 gave 160978210179491620, SQL
    Server converts the binary value). ``j = FLOOR(LOG(2, |x|)) - 53`` makes ``x / 2^j`` an integer below 2^55 (also
    when FLOOR(LOG) is one off), which NUMBER holds exactly, and NUMBER multiplies it by the exact 2^j:
    ``CAST(x / POWER(2D, j) AS NUMBER) * POWER(2, CAST(j AS NUMBER))``."""
    def j():
        return exp.Sub(this=fn("FLOOR", fn("LOG", num(2), fn("ABS", value.copy()))), expression=num(53))
    quotient = exp.Cast(this=exp.Div(this=paren(value.copy()), expression=fn("POWER", exp.Var(this="2D"), j())),
                        to=exp.DataType.build("NUMBER", dialect="oracle"))
    return exp.Mul(this=quotient, expression=fn("POWER", num(2), exp.Cast(this=j(), to=exp.DataType.build(
        "NUMBER", dialect="oracle"))))


# -- X18 .. X28: numeric functions --------------------------------------------------------------------------------

def exact_round(value, digits, trunc=False):
    """PostgreSQL: ROUND (or truncate) of the exact binary value of a float, half away from zero, as SQL
    Server (PostgreSQL has no ROUND(double precision, int); ROUND(CAST(x AS NUMERIC), n) is wrong on 9 of 25
    values). The 53-bit mantissa ``m = |x| * 2^e`` (e = 53 - FLOOR(LOG2 |x|)) is an exact integer; with ``X = m *
    10^n`` and ``P = 2^e`` the rounded value is ``DIV(2X + P, 2P) * 10^-n`` (``DIV(X, P) * 10^-n`` truncated), in
    exact NUMERIC integers; 0 and |x| >= 2^52 (an integer) round as NUMERIC, and so does |x| below
    ``POSTGRES_TINY_FLOAT``. A NULL x
    is NULL in every branch (no IS NULL branch, and P once per term keep the SQL small: STR wrote 40-51 KB).
    |x| >= 2^52 is an integer, which CAST AS NUMERIC cut to 15 digits: ``CAST(CAST(x / 2^j AS BIGINT) AS NUMERIC) *
    2^j`` with
    ``j = FLOOR(LOG2 |x|) - 53`` (an integer below 2^55 times the exact NUMERIC power)."""
    pg = "postgres"

    def v():
        return value.copy()

    def raised(base, exponent, type_text):
        return fn("POWER", exp.Cast(this=num(base), to=exp.DataType.build(type_text, dialect=pg)), exponent)

    sign, mantissa, power = binary_parts(value, False)
    x = exp.Mul(this=mantissa(), expression=raised(10, digits.copy(), "NUMERIC"))
    if trunc:
        quotient = fn("DIV", x, power())
    else:
        quotient = fn("DIV", exp.Add(this=exp.Mul(this=num(2), expression=x), expression=power()), power(1))
    body = exp.Mul(this=quotient, expression=raised(10, exp.Neg(this=paren(digits.copy())), "NUMERIC"))
    as_numeric = exp.Cast(this=v(), to=exp.DataType.build("NUMERIC", dialect=pg))
    small = fn("TRUNC" if trunc else "ROUND", as_numeric, digits.copy())
    j = exp.Cast(this=exp.Sub(this=fn("FLOOR", exp.Div(this=fn("LN", fn("ABS", v())), expression=fn("LN", num(2)))),
                              expression=num(53)), to=exp.DataType.build("INTEGER", dialect=pg))
    reduced = exp.Div(this=paren(v()), expression=raised(2, j, "DOUBLE PRECISION"), typed=True)
    integer = exp.Mul(this=exp.Cast(this=exp.Cast(this=reduced, to=exp.DataType.build("BIGINT", dialect=pg)),
                                    to=exp.DataType.build("NUMERIC", dialect=pg)),
                      expression=raised(2, j.copy(), "NUMERIC"))
    big = fn("TRUNC" if trunc else "ROUND", integer, digits.copy())
    return case([(exp.or_(compare(exp.EQ, v(), num(0)), compare(exp.LT, fn("ABS", v()), num(POSTGRES_TINY_FLOAT))),
                  small), (compare(exp.GTE, fn("ABS", v()), num(4503599627370496)), big)],
                exp.Mul(this=sign(), expression=paren(body)))


def _domain_fault(rc, pg_type="DOUBLE PRECISION"):
    """The invalid floating point operation of SQL Server (Msg 3623): LN of zero (ORA-01428; PostgreSQL cannot take
    the logarithm of zero, with ``_pg_late_zero``)."""
    if rc.oracle:
        return fn("LN", exp.Mul(this=fn("LENGTH", lit("x")), expression=num(0)))
    return exp.Cast(this=fn("LN", _pg_late_zero()), to=exp.DataType.build(pg_type, dialect="postgres"))
