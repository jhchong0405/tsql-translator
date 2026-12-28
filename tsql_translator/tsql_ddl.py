import re
from decimal import Decimal, localcontext

from sqlglot import exp
from sqlglot.tokens import TokenType

from . import tsql_names
from .tsql_arithmetic import float_exit_guard
from .tsql_base import (DATE_TYPES, DECIMAL_TYPES, INT_RANGES, MONEY_RANGES, NUMERIC_TYPES, T, build_type,
                        fraction_digits, is_real, is_untyped_null, precision_scale, table_info, type_params, unparen)
from .tsql_dialects import MISSING_ITEM
from .tsql_nodes import INDEX_OPTIONS_DETAIL, INT_RANK, TSQL_INT, lit
from .tsql_numbers import raise_overflow
from .tsql_types import OPS, decimal_capped, decimal_result, kind_of
from .tsql_writes import (_int_text, _key_operand, _list_end, _literal_number, _made, _number_literal, _refuse_at)


class DdlAlterColumn(exp.Expression):
    """K02/K06: one column change of ``ALTER TABLE``: Oracle ``MODIFY (c type [DEFAULT d] [NULL|NOT NULL])``,
    PostgreSQL ``ALTER COLUMN c TYPE .., ALTER COLUMN c SET|DROP NOT NULL`` / ``SET DEFAULT``."""

    arg_types = {"this": True, "kind": False, "nullable": False, "default": False}


class DdlColumnList(exp.Expression):
    """K01: several columns that one ALTER TABLE adds or drops on Oracle: ``ADD (c1 .., c2 ..)``,
    ``DROP (c1, c2)``."""

    arg_types = {"this": True, "expressions": True}


class PlsqlDropIfExists(exp.Expression):
    """K03: Oracle 18c/19c have no ``DROP .. IF EXISTS``: a PL/SQL block that ignores ORA-00942 only."""

    arg_types = {"this": True}


# -- K rules: DDL ------------------------------------------------------------------------------------------------

def _ddl_ident(ident, rc, kind="column"):
    """A DDL name (column, constraint, index): unquoted when plain (T-SQL names compare without case)."""
    if not isinstance(ident, exp.Identifier):
        return ident
    new = tsql_names.free_ident(ident.name, rc.target, kind)
    return _made(new)


# K01: declared column types without a proved target type, with the reason. SQL Server
# smalldatetime rounds to the minute (Oracle DATE and PostgreSQL timestamp(0) keep seconds); datetimeoffset keeps the
# offset (PostgreSQL timestamptz does not: R42); time(7) has 100 ns; text/ntext/image are the deprecated LOB types
# (ntext is national text); binary(n) pads with zero bytes (RAW and bytea do not).
UNPROVEN_DDL_TYPES = {
    T.SMALLDATETIME: "smalldatetime rounds to the minute; use datetime2(0) or datetime",
    T.TIMESTAMPTZ: "datetimeoffset has no proven equal column type; use datetime2",
    T.TIME: "time has no proven equal column type; use datetime2",
    T.TEXT: "text and ntext are deprecated; use varchar(max) or nvarchar(max)",
    T.IMAGE: "image is deprecated; use varbinary(max)",
    T.BINARY: "binary(n) pads with zero bytes on SQL Server only; use varbinary",
}


def refuse_unproven_type(dtype, rc, node):
    """True (after the refusal) when K01 has no proven target type for the declared T-SQL type ``dtype``:
    PostgreSQL datetimeoffset R42, the other UNPROVEN_DDL_TYPES R25."""
    if dtype.this == T.TIMESTAMPTZ and rc.postgres:
        rc.refuse("R42", node=node)
        return True
    reason = UNPROVEN_DDL_TYPES.get(dtype.this)
    if reason is None:
        return False
    rc.refuse("R25", node=node, detail="the column type: " + reason)
    return True


# K01: a T-SQL type whose target type holds a wider range gets a CHECK with the SQL Server range (CHECK_RANGES; bit:
# 0/1 on Oracle, boolean on PostgreSQL). ALTER COLUMN to such a type is R25 (K02: the existing values and the later
# writes would need the CHECK). smallmoney is NUMBER(10,4) / numeric(10,4), up to 999999.9999; SQL Server raises
# Msg 8115 outside -214748.3648 .. 214748.3647.
CHECK_RANGES = {"tinyint": ("0", "255"), "smallmoney": ("-214748.3648", "214748.3647")}

# K01 on Oracle: the largest declared size of each text type when MAX_STRING_SIZE = STANDARD (the setting of XE 18c,
# and the default of 19c; the translator cannot read it): NVARCHAR2 and NCHAR count AL16UTF16 characters of two bytes. A
# larger size raises ORA-00910, so it is R25 with the size that fits (max keeps the LOB type).
ORACLE_TEXT_LIMITS = {T.VARCHAR: 4000, T.NVARCHAR: 2000, T.CHAR: 2000, T.NCHAR: 1000}


def oracle_size_problem(dtype, target):
    """The R25 reason for a text size that Oracle cannot declare (ORACLE_TEXT_LIMITS), else None."""
    params = type_params(dtype)
    limit = ORACLE_TEXT_LIMITS.get(dtype.this)
    if target != "oracle" or limit is None or not params or not isinstance(params[0], int) or params[0] <= limit:
        return None
    name = dtype.sql(dialect="tsql").split("(")[0].lower()
    hint = "%s(%d)%s" % (name, limit, " or %s(max)" % name if dtype.this in (T.VARCHAR, T.NVARCHAR) else "")
    return ("%s: Oracle declares at most %d characters for this type when MAX_STRING_SIZE is STANDARD (ORA-00910); "
            "write %s" % (dtype.sql(dialect="tsql").lower(), limit, hint))


DDL_TYPES = {
    T.INT: ("NUMBER(10)", "integer", None),
    T.BIGINT: ("NUMBER(19)", "bigint", None),
    T.SMALLINT: ("NUMBER(5)", "smallint", None),
    T.TINYINT: ("NUMBER(3)", "smallint", "tinyint"),
    T.UTINYINT: ("NUMBER(3)", "smallint", "tinyint"),
    T.MONEY: ("NUMBER(19,4)", "numeric(19,4)", None),
    T.SMALLMONEY: ("NUMBER(10,4)", "numeric(10,4)", "smallmoney"),
    T.DATETIME: ("TIMESTAMP(3)", "timestamp(3)", None),
    T.DATE: ("DATE", "date", None),
    T.UUID: ("VARCHAR2(36)", "uuid", None),
}
DDL_TEXT_TYPES = {
    T.VARCHAR: ("VARCHAR2(%d CHAR)", "varchar(%d)", "CLOB"),
    T.NVARCHAR: ("NVARCHAR2(%d)", "varchar(%d)", "NCLOB"),
    T.CHAR: ("CHAR(%d CHAR)", "char(%d)", None),
    T.NCHAR: ("NCHAR(%d)", "char(%d)", None),
}


def ddl_type(dtype, target):
    """K01: (target type text, check kind) of a T-SQL column type, or None when the target has no equal type (the
    types of UNPROVEN_DDL_TYPES never come here: ``refuse_unproven_type``). The check kind is "bit" (0/1), "tinyint"
    (0-255) or "smallmoney" for the CHECK constraint that keeps the SQL Server range (CHECK_RANGES)."""
    kind = dtype.this
    params = type_params(dtype)
    first = params[0] if params else None
    ora = target == "oracle"
    if kind in DDL_TYPES:
        oracle, postgres, check = DDL_TYPES[kind]
        return (oracle if ora else postgres), check
    if kind == T.BIT:
        return ("NUMBER(1)", "bit") if ora else ("boolean", None)
    if kind in (T.FLOAT, T.DOUBLE):
        if is_real(dtype):
            return ("BINARY_FLOAT" if ora else "real"), None
        return ("BINARY_DOUBLE" if ora else "double precision"), None
    if kind == T.DECIMAL:
        return ("NUMBER(%d,%d)" if ora else "numeric(%d,%d)") % precision_scale(dtype), None
    if kind in DDL_TEXT_TYPES:
        oracle, postgres, lob = DDL_TEXT_TYPES[kind]
        if first == "max":
            return ((lob if ora else "text"), None) if lob is not None else None
        return (oracle if ora else postgres) % (1 if first is None else first), None
    if kind == T.DATETIME2:
        digits = first if isinstance(first, int) else 7
        return ("TIMESTAMP(%d)" % digits if ora else "timestamp(%d)" % min(digits, 6)), None
    if kind == T.VARBINARY:
        if ora:
            return ("RAW(%d)" % first if isinstance(first, int) and first <= 2000 else "BLOB"), None
        return "bytea", None
    return None


def _udt(text):
    return _made(exp.DataType(this=T.USERDEFINED, kind=text))


def _check(kind, column_ident):
    column = _made(exp.Column(this=column_ident.copy()))
    if kind == "bit":
        cond = exp.In(this=column, expressions=[exp.Literal.number(0), exp.Literal.number(1)])
    else:
        low, high = CHECK_RANGES[kind]
        cond = exp.Between(this=column, low=_number_literal(low), high=_number_literal(high))
    return exp.ColumnConstraint(kind=exp.CheckColumnConstraint(this=cond))


def _bool_default(value):
    if isinstance(unparen(value), exp.Boolean) or is_untyped_null(value):
        return value
    number = _literal_number(unparen(value))
    if number is None:
        return value if kind_of(value) == "bit" else None
    return exp.Boolean(this=number != 0)


IDENTITY_KINDS = (exp.GeneratedAsIdentityColumnConstraint, exp.AutoIncrementColumnConstraint)
NOT_NULL_KINDS = (exp.NotNullColumnConstraint, exp.PrimaryKeyColumnConstraint) + IDENTITY_KINDS
KEY_NULL_PROBLEM = "stands in the primary key (SQL Server raises Msg 8111)"
NULL_PROBLEMS = ((IDENTITY_KINDS, "is an IDENTITY column (SQL Server raises Msg 8147)"),
                 (exp.PrimaryKeyColumnConstraint, KEY_NULL_PROBLEM))


def _allows_null(coldef):
    return any(isinstance(c.kind, exp.NotNullColumnConstraint) and c.kind.args.get("allow_null")
               for c in coldef.args.get("constraints") or ())


def _unique_column(constraints, computed, rc):
    filled = computed is not None and bool(computed.args.get("not_null")) or any(
        isinstance(c.kind, NOT_NULL_KINDS) and not c.kind.args.get("allow_null") for c in constraints)
    for constraint in constraints:
        if isinstance(constraint.kind, exp.UniqueColumnConstraint) and constraint.kind.this is None:
            constraint.kind.set("nulls", _unique_nulls([not filled], rc))


def _column_def(coldef, rc, siblings):
    """K01/K05 for one column definition: the target type, IDENTITY as GENERATED ALWAYS, bit and tinyint CHECK,
    DEFAULT before the other constraints (Oracle, without the name of a named DEFAULT: ``CONSTRAINT df DEFAULT v``
    raised ORA-02253), no NULL constraint; a computed column: Oracle virtual column,
    PostgreSQL ``<type> GENERATED ALWAYS AS (expr) STORED``."""
    ident = _ddl_ident(coldef.this, rc)
    coldef.set("this", ident)
    constraints = list(coldef.args.get("constraints") or ())
    computed = next((c.kind for c in constraints if isinstance(c.kind, exp.ComputedColumnConstraint)), None)
    if _allows_null(coldef):
        problem = next((text for kinds, text in NULL_PROBLEMS if any(isinstance(c.kind, kinds) for c in constraints)),
                       None)
        if problem is not None:
            rc.refuse("R25", node=coldef, detail="NULL for the column %s, which %s" % (ident.name, problem))
            return False
    _unique_column(constraints, computed, rc)
    if computed is not None:
        return _computed_column(coldef, computed, rc, siblings)
    dtype = coldef.args.get("kind")
    if not isinstance(dtype, exp.DataType):
        rc.refuse("R25", node=coldef, detail="column %s has no type" % ident.name)
        return False
    if refuse_unproven_type(dtype, rc, coldef):
        return False
    size_problem = oracle_size_problem(dtype, rc.target)
    if size_problem:
        rc.refuse("R25", node=coldef, detail="column %s %s" % (ident.name, size_problem))
        return False
    mapped = ddl_type(dtype, rc.target)
    if mapped is None:
        rc.refuse("R25", node=coldef, detail="type %s has no equal type on the target" % dtype.sql(dialect="tsql"))
        return False
    text, check = mapped
    coldef.set("kind", _udt(text))
    first, rest = [], []
    for constraint in constraints:
        kind = constraint.kind
        if isinstance(kind, exp.NotNullColumnConstraint) and kind.args.get("allow_null"):
            continue  # NULL: the default of both targets
        if isinstance(kind, IDENTITY_KINDS):
            first.append(exp.ColumnConstraint(kind=_identity(kind, dtype, coldef, rc)))
            continue
        if isinstance(kind, exp.DefaultColumnConstraint):
            if dtype.this == T.BIT and rc.postgres:
                value = _bool_default(kind.this)
                if value is None:
                    rc.refuse("R25", node=coldef, detail="DEFAULT of a bit column must be 0 or 1")
                    return False
                constraint = exp.ColumnConstraint(kind=exp.DefaultColumnConstraint(this=value))
            elif rc.oracle and constraint.this is not None:
                constraint = exp.ColumnConstraint(kind=kind)
            first.append(constraint)
            continue
        if isinstance(kind, exp.ClusteredColumnConstraint):
            continue
        rest.append(constraint)
    if check is not None:
        rest.append(_check(check, ident))
    coldef.set("constraints", (first + rest) or None)
    return True


def _identity(kind, dtype, coldef, rc):
    """K01: ``IDENTITY(seed, step)``, or IDENTITY alone for (1, 1), as GENERATED ALWAYS AS IDENTITY. The default bounds
    of both targets start an ascending identity at 1 and a descending one at -1, so another seed gets the bounds of
    the column type. Oracle has no int types: each identity of one ends at its largest value there."""
    bounds = _sequence_range(dtype)
    if bounds is None:
        rc.refuse("R25", node=coldef, detail="the IDENTITY column %s of type %s (SQL Server raises Msg 2749: it must "
                  "be an integer type or a decimal type with a scale of 0)" % (coldef.name,
                                                                            dtype.sql(dialect="tsql").lower()))
        bounds = INT_RANGES[T.BIGINT]
    if rc.postgres and dtype.this == T.DECIMAL:
        rc.refuse("R25", node=coldef, detail="the IDENTITY column %s of type %s: PostgreSQL has smallint, integer and "
                  "bigint identity columns only (use bigint)" % (coldef.name, dtype.sql(dialect="tsql").lower()))
    new = exp.GeneratedAsIdentityColumnConstraint(this=True)
    start, increment = kind.args.get("start"), kind.args.get("increment")
    seed, step = _literal_number(start), _literal_number(increment)
    widened = (seed is not None and seed < 1) or (step is not None and step < 0)
    ends = widened or rc.oracle and dtype.this in INT_RANGES
    if ends or seed not in (None, 1) or step not in (None, 1):
        new.set("start", start.copy() if start is not None else _int_text(1))
        new.set("increment", increment.copy() if increment is not None else _int_text(1))
    if widened:
        new.set("minvalue", _int_text(bounds[0]))
    if ends:
        new.set("maxvalue", _int_text(bounds[1]))
    return new


def _sequence_range(dtype):
    kind = dtype.this if dtype is not None else T.BIGINT
    if kind in INT_RANGES:
        return INT_RANGES[kind]
    if kind == T.DECIMAL and not precision_scale(dtype)[1]:
        limit = 10 ** precision_scale(dtype)[0] - 1
        return -limit, limit
    return None


COMPUTED_NODES = (exp.Column, exp.Literal, exp.Paren, exp.Add, exp.Sub, exp.Mul, exp.Neg, exp.Identifier)

# K05: the SQL Server result type of a computed column of + - * over numeric columns and number literals (the type
# that SQL Server stores and returns; the targets declare it, so that they keep its scale and rounding). Measured on
# SQL Server 2022 (SQL_VARIANT_PROPERTY):
#   operands                         result                       rule
#   float (53) with anything         float                        float
#   real (float(24))                 -                            R25 (single precision is not proven)
#   bit                              -                            R25 (SQL Server: Msg 402 for bit + bit)
#   decimal with int/money/decimal   decimal(p, s)                + -: s = max(s1, s2), p = s + max(p1-s1, p2-s2) + 1
#                                                                 *  : p = p1 + p2 + 1, s = s1 + s2
#                                    (int types as (3|5|10|19, 0), an int literal as (its digits, 0), money as
#                                    (19, 4), smallmoney as (10, 4), 1.50 as (3, 2))
#                                    p > 38: R25 (SQL Server then cuts the scale, the targets do not)
#   money with int / money           money                        money * money rounds to 4 places (half away
#                                                                 from zero): R25 when it is not the whole
#                                                                 expression (the targets round only at the end)
#   smallmoney with int/smallmoney   smallmoney                   R25 (its range is not the numeric(10,4) range)
#   int types only                   the larger type              an int literal counts as int; tinyint result: R25
#                                                                 (the targets have no 0-255 type); -tinyint is smallint
# Oracle and PostgreSQL get the declared type of the result (Oracle ``c NUMBER(p,s) AS (expr)``, PostgreSQL ``c
# numeric(p,s) GENERATED ALWAYS AS (expr) STORED``): both compute the expression exactly and round to its scale once.
INT_OF_RANK = {INT_RANK[kind]: (name, precision_scale(exp.DataType(this=kind))[0]) for kind, name in TSQL_INT.items()}


class _NotProven(Exception):
    pass


def _computed_operand(node, types):
    """(kind, a, b) of a leaf: ("int", rank, digits), ("decimal", p, s), ("money" | "smallmoney", p, s), ("float",
    0, 0). Raises _NotProven."""
    if isinstance(node, exp.Column):
        dtype = build_type(types[node.name.lower()])
        kind = dtype.this
        if kind in INT_RANK:
            return "int", INT_RANK[kind], precision_scale(dtype)[0]
        if kind == T.DECIMAL:
            return ("decimal",) + tuple(precision_scale(dtype))
        if kind in (T.MONEY, T.SMALLMONEY):
            return ("money" if kind == T.MONEY else "smallmoney",) + tuple(precision_scale(dtype))
        if kind in (T.FLOAT, T.DOUBLE):
            if is_real(dtype):
                raise _NotProven("real (float(24)) arithmetic")
            return "float", 0, 0
        raise _NotProven("type %s" % types[node.name.lower()])
    text = node.name
    if re.search(r"[eE]", text):
        return "float", 0, 0
    whole, _, fraction = text.partition(".")
    digits = len(whole.lstrip("0")) + len(fraction)
    if "." in text:
        return "decimal", max(digits, 1), len(fraction)
    if Decimal(text) > 2147483647:
        return "decimal", max(digits, 1), 0
    return "int", 3, max(digits, 1)


def _computed_type(node, types, top=True):
    """(kind, a, b) of a computed expression by the table above; raises _NotProven."""
    if isinstance(node, exp.Paren):
        return _computed_type(node.this, types, top)
    if isinstance(node, exp.Neg):
        t = _computed_type(node.this, types, False)
        return ("int", 2, 5) if t[0] == "int" and t[1] == 1 else t
    if isinstance(node, (exp.Column, exp.Literal)):
        return _computed_operand(node, types)
    left, right = _computed_type(node.this, types, False), _computed_type(node.expression, types, False)
    kinds = {left[0], right[0]}
    if "float" in kinds:
        return "float", 0, 0
    if "decimal" in kinds:
        operands = [(digits, 0) if kind == "int" else (a, digits) for kind, a, digits in (left, right)]
        if decimal_capped(OPS[type(node)], *operands):
            raise _NotProven("a result precision over 38 (SQL Server cuts the scale)")
        return ("decimal",) + decimal_result(OPS[type(node)], *operands)
    if kinds & {"money", "smallmoney"}:
        if isinstance(node, exp.Mul) and left[0] in ("money", "smallmoney") and right[0] in ("money", "smallmoney") \
                and not top:
            raise _NotProven("money * money inside a larger expression (SQL Server rounds it to 4 places)")
        return ("money", 19, 4) if "money" in kinds else ("smallmoney", 10, 4)
    rank = max(left[1], right[1])
    return "int", rank, INT_OF_RANK[rank][1]


def computed_result_type(expr, types):
    """K05: the T-SQL result type text of a computed expression (``decimal(21,5)``, ``money``, ``int``, ``float``)
    or raises _NotProven (the table above)."""
    kind, a, b = _computed_type(expr, types)
    if kind == "decimal":
        return "decimal(%d,%d)" % (a, b)
    if kind == "smallmoney":
        raise _NotProven("a smallmoney result")
    if kind == "int":
        if a == 1:
            raise _NotProven("a tinyint result")
        return INT_OF_RANK[a][0]
    return kind


TWIN_COLUMN_DETAIL = ("the computed columns %s and %s have one expression: Oracle keeps an expression in one virtual "
                      "column of a table only (ORA-54015)")


def _columns_of_one_expression(coldefs):
    seen = {}
    for coldef in coldefs:
        for constraint in coldef.args.get("constraints") or ():
            if isinstance(constraint.kind, exp.ComputedColumnConstraint):
                expression = unparen(constraint.kind.this).copy()
                for ident in expression.find_all(exp.Identifier):
                    ident.set("quoted", True)
                first = seen.setdefault(expression.sql().lower(), coldef)
                if first is not coldef:
                    return first, coldef
    return None


PERSISTED_FLOAT_DETAIL = ("the PERSISTED computed column %s of float arithmetic on Oracle: SQL Server computes it "
                          "when it writes the row and raises an overflow there (Msg 8115), an Oracle virtual column "
                          "computes it when it is read (drop PERSISTED or compute the value in the INSERT)")


def _computed_column(coldef, computed, rc, siblings):
    """K05: a computed column of + - * over numeric columns and number literals, declared in its result type. On
    Oracle a float result is BINARY_DOUBLE arithmetic, which gives Infinity where SQL Server raises Msg 8115: the
    expression gets the float exit guard of X05 (``float_exit_guard``; the
    virtual column computes it when it is read, as SQL Server computes a computed column that is not PERSISTED), and
    a PERSISTED one is refused (R25: SQL Server raises when it writes the row). An integer or money result, whose
    Oracle type holds more than the SQL Server type, gets a range guard (``_range_guard``)."""
    expr = computed.this
    for node in expr.walk():
        if not isinstance(node, COMPUTED_NODES) or (isinstance(node, exp.Literal) and node.is_string):
            rc.refuse("R25", node=coldef, detail="a computed column of + - * over numeric columns only")
            return False
    types = {}
    for sibling in siblings:
        kind = sibling.args.get("kind")
        if isinstance(kind, exp.DataType) and kind.this != T.USERDEFINED:
            types[sibling.name.lower()] = kind.sql(dialect="tsql")
        elif sibling.meta.get("tsql_ddl_type"):
            types[sibling.name.lower()] = sibling.meta["tsql_ddl_type"]
    for column in expr.find_all(exp.Column):
        found = types.get(column.name.lower())
        if found is None or build_type(found).this not in NUMERIC_TYPES:
            rc.refuse("R25", node=coldef, detail="a computed column of + - * over numeric columns only")
            return False
    try:
        result = computed_result_type(expr, types)
    except _NotProven as reason:
        rc.refuse("R25", node=coldef, detail="the type of computed column %s is not proven: %s" % (coldef.name,
                                                                                                    reason))
        return False
    if rc.oracle and result == "float" and computed.args.get("persisted"):
        rc.refuse("R25", node=coldef, detail=PERSISTED_FLOAT_DETAIL % coldef.name)
        return False
    mapped = ddl_type(build_type(result), rc.target)
    for column in expr.find_all(exp.Column):
        column.set("this", _ddl_ident(column.this, rc))
        _made(column)
    if rc.oracle and not isinstance(computed.this, exp.Paren):
        computed.set("this", exp.Paren(this=computed.this))
    if rc.oracle and result == "float":
        float_exit_guard(computed.this.this, raise_overflow(lit("x"), rc), "float")
    elif rc.oracle:
        _range_guard(computed.this, build_type(result), types, rc)
    coldef.set("kind", _udt(mapped[0]))
    # PERSISTED: Oracle has no such word (its virtual column gives the same value: the expression is exact), PostgreSQL
    # stores every generated column (STORED). PERSISTED NOT NULL: both targets keep NOT NULL as a column constraint
    # after the expression (SQL Server raises Msg 515 for a NULL result; the generators do not write ``not_null``).
    computed.set("persisted", True if rc.postgres else None)
    if computed.args.get("not_null"):
        computed.set("not_null", None)
        constraints = list(coldef.args.get("constraints") or ())
        at = next(i for i, c in enumerate(constraints) if c.kind is computed) + 1
        constraints.insert(at, exp.ColumnConstraint(kind=exp.NotNullColumnConstraint()))
        coldef.set("constraints", constraints)
    return True


def _value_bounds(node, types):
    if isinstance(node, exp.Paren):
        return _value_bounds(node.this, types)
    if isinstance(node, exp.Literal):
        return Decimal(node.name), Decimal(node.name)
    if isinstance(node, exp.Column):
        dtype = build_type(types[node.name.lower()])
        if dtype.this in INT_RANGES or dtype.this in MONEY_RANGES:
            return tuple(map(Decimal, INT_RANGES.get(dtype.this) or MONEY_RANGES[dtype.this]))
        p, s = precision_scale(dtype)
        limit = (Decimal(10) ** p - 1).scaleb(-s)
        return -limit, limit
    if isinstance(node, exp.Neg):
        low, high = _value_bounds(node.this, types)
        return -high, -low
    a, b = _value_bounds(node.this, types), _value_bounds(node.expression, types)
    if isinstance(node, exp.Add):
        return a[0] + b[0], a[1] + b[1]
    if isinstance(node, exp.Sub):
        return a[0] - b[1], a[1] - b[0]
    products = [x * y for x in a for y in b]
    return min(products), max(products)


def _range_guard(paren, dtype, types, rc):
    """K05 on Oracle: the value of an int, bigint, smallint or money computed column in ``CASE WHEN NOT <expr> BETWEEN
    <low> AND <high> THEN <error> ELSE <expr> END``, because NUMBER(10) holds 3000000000 where SQL Server raises Msg
    8115. No guard for a decimal result (its type is the declared type) or when the ranges of the operands cannot
    leave the type. Oracle raises when the column is read; SQL Server raises for a PERSISTED column when the row is
    written."""
    bounds = INT_RANGES.get(dtype.this) or MONEY_RANGES.get(dtype.this)
    if bounds is None:
        return
    with localcontext() as context:
        context.prec = 100
        low, high = _value_bounds(paren.this, types)
        if Decimal(bounds[0]) <= low and high <= Decimal(bounds[1]):
            return
    value = paren.this.copy()
    if dtype.this in MONEY_RANGES:
        value = exp.Round(this=value, decimals=exp.Literal.number(4))
    test = exp.Not(this=exp.Between(this=value, low=_number_literal(str(bounds[0])),
                                    high=_number_literal(str(bounds[1]))))
    paren.set("this", exp.Case(ifs=[exp.If(this=test, true=raise_overflow(lit("x"), rc))],
                               default=paren.this.copy()))


def _nullable(coldefs, ident):
    coldef = next((c for c in coldefs if c.name.lower() == ident.name.lower()), None)
    return coldef is None or not any(isinstance(c.kind, NOT_NULL_KINDS) for c in coldef.args.get("constraints") or ())


def _unique_nulls(nullable, rc):
    """True when a unique key needs NULLS NOT DISTINCT on PostgreSQL (``nullable``: for each key column, may it hold
    NULL). SQL Server takes NULL as one key value: the second row with the same key raises Msg 2627 or 2601. Oracle
    does the same as long as one key column has a value; rows whose key columns are all NULL repeat there: W32."""
    if rc.oracle and nullable and all(nullable):
        rc.warn("W32", rule="K04")
    return True if rc.postgres and any(nullable) else None


def _key_columns(constraint, rc):
    """PRIMARY KEY / UNIQUE column lists without ASC/DESC and NULLS FIRST (K04)."""
    for key in constraint.find_all(exp.PrimaryKey, exp.UniqueColumnConstraint):
        items = []
        for item in key.expressions or ():
            node = item.this if isinstance(item, exp.Ordered) else item
            if isinstance(node, exp.Column):
                node = exp.Column(this=_ddl_ident(node.this, rc))
                _made(node)
            items.append(node)
        if items:
            key.set("expressions", items)
        if isinstance(key.this, exp.Schema):
            key.this.set("expressions", [_ddl_ident(ident, rc) for ident in key.this.expressions])
        include = key.args.get("include")
        if isinstance(include, exp.IndexParameters) and not any(v for k, v in include.args.items()
                                                                if k != "with_storage"):
            key.set("include", None)


def _added_column(action, rc):
    """The actions of one column of ALTER TABLE .. ADD. A new column that allows NULL is NULL in the existing rows on
    SQL Server, also with a DEFAULT (only WITH VALUES stores the default there: ``prepass_with_values``); the DEFAULT
    of an added column fills them on both targets. PostgreSQL: ``ADD COLUMN c type, ALTER COLUMN c SET DEFAULT v``;
    Oracle has no such statement: R25."""
    constraints = list(action.args.get("constraints") or ()) if isinstance(action, exp.ColumnDef) else []
    default = next((c for c in constraints if isinstance(c.kind, exp.DefaultColumnConstraint)), None)
    if default is None or is_untyped_null(default.kind.this) or any(isinstance(c.kind, NOT_NULL_KINDS)
                                                                    for c in constraints) \
            or action.name.lower() in rc.data.get("with_values", ()):
        return [action]
    if rc.oracle:
        rc.refuse("R25", node=action, detail="ADD of the column %s that allows NULL with a DEFAULT: SQL Server leaves "
                  "the existing rows NULL, Oracle stores the default there. Write NOT NULL or DEFAULT .. WITH VALUES "
                  "to fill the rows, or add the column without the DEFAULT" % action.name)
        return [action]
    action.set("constraints", [c for c in constraints if c is not default] or None)
    return [action, DdlAlterColumn(this=action.this.copy(), default=default.kind.this.copy())]


def _second_identity(root, coldefs, rc):
    info = table_info(rc, root.this) if isinstance(root, exp.Alter) else None
    known = sum(1 for column in info.columns.values() if column.identity) if info is not None else 0
    added = [d for d in coldefs for c in d.args.get("constraints") or () if isinstance(c.kind, IDENTITY_KINDS)]
    return added[-1] if added and known + len(added) > 1 else None


def _spell_as_declared(root, coldefs):
    declared = {coldef.name.lower(): coldef.name for coldef in coldefs}
    names = [column.this for column in root.find_all(exp.Column)]
    names += [ident for key in root.find_all(exp.UniqueColumnConstraint) if isinstance(key.this, exp.Schema)
              for ident in key.this.expressions]
    for ident in names:
        if ident.name.lower() in declared:
            ident.set("this", declared[ident.name.lower()])


def _nullable_key(item, nullable):
    names = [(key.this if isinstance(key, exp.Ordered) else key).name for found in item.find_all(exp.PrimaryKey)
             for key in found.expressions]
    return next((name for name in names if name.lower() in nullable), None)


def k01_create_table(root, rc):
    """K01, K04, K05: CREATE TABLE and ALTER TABLE ADD column types,
    IDENTITY as GENERATED ALWAYS AS IDENTITY, bit / tinyint CHECK, Oracle DEFAULT before NOT NULL; PRIMARY KEY
    without CLUSTERED and NULLS FIRST; computed columns. A key, a CHECK and a computed column name a column of the
    statement as its definition spells it: a quoted name of a target has one spelling."""
    if isinstance(root, exp.Create) and (root.kind or "").upper() == "TABLE" and isinstance(root.this, exp.Schema):
        if root.args.get("expression") is not None:
            return None  # CREATE TABLE .. AS SELECT
        items = root.this.expressions
    elif isinstance(root, exp.Alter) and (root.args.get("kind") or "").upper() == "TABLE":
        items = [a for a in root.args.get("actions") or () if isinstance(a, exp.ColumnDef)]
        if not items:
            return None
    else:
        return None
    coldefs = [i for i in items if isinstance(i, exp.ColumnDef)]
    _spell_as_declared(root, coldefs)
    nullable = {c.name.lower() for c in coldefs if _allows_null(c)}
    second = _second_identity(root, coldefs, rc)
    if second is not None:
        rc.refuse("R25", node=second, detail="the second IDENTITY column %s of a table (SQL Server raises Msg 2744)"
                  % second.name)
        return None
    twins = _columns_of_one_expression(coldefs) if rc.oracle else None
    if twins is not None:
        rc.refuse("R25", node=twins[1], detail=TWIN_COLUMN_DETAIL % tuple(twin.name for twin in twins))
        return None
    for coldef in coldefs:
        kind = coldef.args.get("kind")
        if isinstance(kind, exp.DataType):
            coldef.meta["tsql_ddl_type"] = kind.sql(dialect="tsql")
    for coldef in [c for c in coldefs if not any(isinstance(x.kind, exp.ComputedColumnConstraint)
                                                 for x in c.args.get("constraints") or ())] + \
            [c for c in coldefs if any(isinstance(x.kind, exp.ComputedColumnConstraint)
                                       for x in c.args.get("constraints") or ())]:
        if not _column_def(coldef, rc, coldefs):
            return None
    if isinstance(root, exp.Alter):
        root.set("actions", [a for action in root.args["actions"] for a in _added_column(action, rc)])
    for item in items:
        if isinstance(item, exp.ColumnDef):
            continue
        if isinstance(item, exp.Constraint):
            if isinstance(item.this, exp.Identifier):
                item.set("this", _ddl_ident(item.this, rc, "table"))
            if any(isinstance(e, exp.ClusteredColumnConstraint) for e in item.expressions):
                rc.refuse("R25", node=item, detail="PRIMARY KEY CLUSTERED")
                return None
        name = _nullable_key(item, nullable)
        if name is not None:
            rc.refuse("R25", node=item, detail="NULL for the column %s, which %s" % (name, KEY_NULL_PROBLEM))
            return None
        _key_columns(item, rc)
        for key in item.find_all(exp.UniqueColumnConstraint):
            if isinstance(root, exp.Create) and isinstance(key.this, exp.Schema):
                key.set("nulls", _unique_nulls([_nullable(coldefs, ident) for ident in key.this.expressions], rc))
    if any(isinstance(c.kind, exp.ComputedColumnConstraint) for d in coldefs for c in d.args.get("constraints") or ()):
        rc.applied("K05")
    rc.applied("K01")
    return None


# K02: ALTER COLUMN from the catalogue type to the new type. A change runs only when SQL Server and the targets keep
# the same values (measured on SQL Server 2022, PostgreSQL 16 and Oracle XE 18c; Oracle raises ORA-01439 / ORA-01440
# for most changes of a column that holds data, which is safe):
#   from                     to                        values                                          rule
#   any type                 the same type and size    unchanged (only NULL / NOT NULL)                runs
#   varchar / nvarchar       varchar / nvarchar        same text; a shorter size cuts trailing blanks  runs (to or from
#                                                      on both, raises for other characters            max, Oracle: R25)
#   nvarchar                 varchar                   SQL Server writes '?' outside its code page     R25
#   int types                int types, decimal        same value, or an overflow error on both        runs
#   decimal, money           decimal, money            rounded half away from zero on both             runs
#   money                    int types                 rounded half away from zero on both             runs
#   decimal                  int types                 SQL Server truncates, PostgreSQL rounds         R25
#   date / time types        the same type, more       unchanged                                       runs
#                            fractional digits
#   anything else (float, char, text <-> number or date, date <-> another date type, ..)              R25
TEXT_FAMILY = (T.VARCHAR, T.NVARCHAR)


def k02_change_problem(old, new):
    """None when ALTER COLUMN from the T-SQL type ``old`` to ``new`` keeps the values on every engine (the table
    above), else the reason for R25."""
    if old.this == new.this and type_params(old) == type_params(new):
        return None
    if old.this in TEXT_FAMILY and new.this in TEXT_FAMILY:
        return "nvarchar to varchar (SQL Server writes '?' for characters outside its code page)" \
            if old.this == T.NVARCHAR and new.this == T.VARCHAR else None
    if old.this in INT_RANK and (new.this in INT_RANK or new.this == T.DECIMAL):
        return None
    if old.this in DECIMAL_TYPES and new.this in DECIMAL_TYPES:
        return None
    if old.this in (T.MONEY, T.SMALLMONEY) and new.this in INT_RANK:
        return None
    if old.this == T.DECIMAL and new.this in INT_RANK:
        return "decimal to an int type (SQL Server truncates, the targets round)"
    if old.this == new.this and old.this in DATE_TYPES and fraction_digits(new) >= fraction_digits(old):
        return None
    return "from %s to %s (this change has no tested translation)" % (old.sql(dialect="tsql"),
                                                                   new.sql(dialect="tsql"))


def k02_alter_column(root, rc):
    """K02, K06: ``ALTER TABLE t ALTER COLUMN c type [NOT] NULL`` (SQL Server makes the column
    nullable without NULL / NOT NULL) and ``.. SET DEFAULT v`` (from ``ADD CONSTRAINT df DEFAULT v FOR c``).
    Oracle: ``MODIFY (c type [NULL|NOT NULL])`` (the NULL part only when it changes: ORA-01451 / ORA-01442);
    PostgreSQL: ``ALTER COLUMN c TYPE .., ALTER COLUMN c SET|DROP NOT NULL``. The type change follows the table above
    ``k02_change_problem`` (a column whose type the catalogue does not give: R19)."""
    if not isinstance(root, exp.Alter):
        return None
    actions = list(root.args.get("actions") or ())
    if not any(isinstance(a, exp.AlterColumn) for a in actions):
        return None
    info = table_info(rc, root.this)
    new_actions = []
    rule = None
    for action in actions:
        if not isinstance(action, exp.AlterColumn):
            new_actions.append(action)
            continue
        col = info.columns.get(action.name.lower()) if info is not None else None
        ident = _made(tsql_names.catalogue_ident(col.name, rc.target, "column")) if col is not None \
            else _ddl_ident(action.this, rc)
        default = action.args.get("default")
        dtype = action.args.get("dtype")
        if default is not None and dtype is None:
            value = default.copy()
            if rc.postgres and col is not None and col.tsql and build_type(col.tsql).this == T.BIT:
                value = _bool_default(default)
                if value is None:
                    rc.refuse("R25", node=action, detail="DEFAULT of a bit column must be 0 or 1")
                    return None
            if rc.postgres and value.sql() == default.sql():
                new_actions.append(action)
                continue
            new_actions.append(DdlAlterColumn(this=ident, default=value))
            rule = rule or "K06"
            continue
        if dtype is None or action.args.get("collate") or action.args.get("using"):
            rc.refuse("R25", node=action, detail="this ALTER COLUMN form")
            return None
        if refuse_unproven_type(dtype, rc, action):
            return None
        size_problem = oracle_size_problem(dtype, rc.target)
        if size_problem:
            rc.refuse("R25", node=action, detail="ALTER COLUMN to " + size_problem)
            return None
        mapped = ddl_type(dtype, rc.target)
        if mapped is None or mapped[1] is not None or (rc.postgres and dtype.this == T.BIT):
            # a type with a range CHECK (tinyint, smallmoney, the Oracle bit) or the PostgreSQL boolean
            rc.refuse("R25", node=action, detail="ALTER COLUMN to type %s (the target type holds other values)"
                      % dtype.sql(dialect="tsql"))
            return None
        if col is None or not col.tsql:
            rc.refuse("R19", node=action)  # the current type decides whether the values stay (the K02 table)
            return None
        problem = k02_change_problem(build_type(col.tsql), dtype)
        if not problem and rc.oracle and ("max" in type_params(dtype)) != ("max" in type_params(build_type(col.tsql))):
            problem = "to %s: Oracle does not change a column to or from a LOB type (ORA-22858, ORA-22859); add a " \
                "new column and copy the values" % dtype.sql(dialect="tsql").lower()
        if problem:
            rc.refuse("R25", node=action, detail="ALTER COLUMN %s %s" % (col.name, problem))
            return None
        nullable = action.args.get("allow_null")
        wanted_null = True if nullable is None else bool(nullable)
        if rc.oracle:
            null_part = None if col.nullable == wanted_null else wanted_null
        else:
            null_part = wanted_null
        new_actions.append(DdlAlterColumn(this=ident, kind=_udt(mapped[0]), nullable=null_part))
        rule = "K02"
    root.set("actions", new_actions)
    if rule:
        rc.applied(rule)
    return None


def k01_alter_lists(root, rc):
    """K01: the lists of ALTER TABLE. SQL Server adds or drops several columns with one word (``ADD c1 int, c2 int``,
    ``DROP COLUMN c1, c2``); PostgreSQL needs the word for each column (SQLGlot writes it for ADD), Oracle one pair of
    parentheses. Oracle 18c/19c have no IF EXISTS there: R25."""
    if not isinstance(root, exp.Alter):
        return None
    actions = list(root.args.get("actions") or ())
    if rc.oracle and len(actions) > 1 and all(isinstance(a, exp.ColumnDef) for a in actions):
        root.set("actions", [DdlColumnList(this="ADD", expressions=[a.copy() for a in actions])])
        rc.applied("K01")
        return None
    out = []
    for action in actions:
        if not isinstance(action, exp.Drop):
            out.append(action)
            continue
        kind = (action.args.get("kind") or "").upper()
        names = action.args.get("tables") or []
        if rc.oracle and action.args.get("exists"):
            rc.refuse("R25", node=action, detail="ALTER TABLE .. DROP %s IF EXISTS on Oracle" % kind)
            return None
        if len(names) < 2:
            out.append(action)
        elif rc.oracle and kind == "COLUMN":
            out.append(DdlColumnList(this="DROP", expressions=[name.copy() for name in names]))
        else:
            for name in names:
                single = action.copy()
                single.set("tables", [name.copy()])
                out.append(single)
    if len(out) != len(actions) or any(new is not old for new, old in zip(out, actions)):
        root.set("actions", out)
        rc.applied("K01")
    return None


def k03_drop_if_exists(root, rc):
    """K03, Oracle: ``DROP TABLE IF EXISTS t`` -> ``BEGIN EXECUTE IMMEDIATE 'DROP TABLE t'; EXCEPTION WHEN
    OTHERS THEN IF SQLCODE != -942 THEN RAISE; END IF; END;`` (18c/19c have no IF EXISTS). Views: the same code.
    Other objects with IF EXISTS: R25."""
    if not isinstance(root, exp.Drop):
        return None
    kind = (root.args.get("kind") or "").upper()
    if not root.args.get("exists"):
        return None
    if kind not in ("TABLE", "VIEW"):
        rc.refuse("R25", node=root, detail="DROP %s IF EXISTS on Oracle" % kind)
        return None
    drop = root.copy()
    drop.set("exists", False)
    return PlsqlDropIfExists(this=drop)


ORACLE_INDEX_COLUMNS = 32


def k04_create_index(root, rc):
    """K04: ``CREATE [UNIQUE] [NON]CLUSTERED INDEX .. INCLUDE (..)``: no CLUSTERED / NONCLUSTERED and no
    NULLS FIRST; Oracle has no INCLUDE: the columns become key columns of a non-unique index, a unique index drops
    them (the key stays the SQL Server key); PostgreSQL keeps INCLUDE. A unique index over a column that allows NULL
    takes NULL as one value (``_unique_nulls``; Oracle keeps no key that is all NULL and compares a key that is partly
    NULL, so a key whose columns all allow NULL ends with the constant 0; a key of 32 columns has no place for it: W32).
    A filtered index: R25."""
    if not isinstance(root, exp.Create) or "INDEX" not in (root.kind or "").upper():
        return None
    index = root.this
    params = index.args.get("params") if isinstance(index, exp.Index) else None
    if not isinstance(params, exp.IndexParameters):
        return None
    if any(v for k, v in params.args.items() if k not in ("columns", "include", "with_storage")) \
            or params.args.get("with_storage"):
        rc.refuse("R25", node=root, detail=INDEX_OPTIONS_DETAIL)
        return None
    root.set("kind", "INDEX")
    if isinstance(index.this, exp.Identifier):
        index.set("this", _ddl_ident(index.this, rc, "table"))
    info = table_info(rc, index.args.get("table"))
    columns = []
    for item in params.args.get("columns") or ():
        new = item.copy()
        if isinstance(new, exp.Ordered):
            if new.args.get("desc"):
                new.set("nulls_first", True if rc.oracle else None)
            else:
                new = new.this
        columns.append(new)
    include = list(params.args.get("include") or ())
    if include:
        if rc.oracle:
            if not root.args.get("unique"):
                for ident in include:
                    col = info.columns.get(ident.name.lower()) if info is not None else None
                    name = tsql_names.catalogue_ident(col.name, "oracle", "column") if col is not None \
                        else _ddl_ident(ident, rc)
                    columns.append(_made(exp.Column(this=name)))
            params.set("include", None)
        else:
            params.set("include", [_made(tsql_names.catalogue_ident(info.columns[i.name.lower()].name, "postgres",
                                                                    "column"))
                                   if info is not None and i.name.lower() in info.columns else _ddl_ident(i, rc)
                                   for i in include])
    if root.args.get("unique"):
        keys = [_key_operand(c.this if isinstance(c, exp.Ordered) else c) for c in columns]
        found = [info.columns.get(k.name.lower()) if info is not None and isinstance(k, exp.Column) else None
                 for k in keys]
        nullable = [col is None or col.nullable is not False for col in found]
        if rc.oracle and all(nullable) and len(columns) < ORACLE_INDEX_COLUMNS:
            columns.append(_made(exp.Literal.number(0)))
        elif _unique_nulls(nullable, rc):
            params.meta["tsql_nulls_not_distinct"] = True
    params.set("columns", columns)
    rc.applied("K04")
    return None


SEQUENCE_OPTIONS = {
    "oracle": {"CYCLE": "CYCLE", "NO CYCLE": "NOCYCLE", "NO CACHE": "NOCACHE", "NO MINVALUE": None,
               "NO MAXVALUE": None},
    "postgres": {"CYCLE": "CYCLE", "NO CYCLE": "NO CYCLE", "NO CACHE": "CACHE 1", "NO MINVALUE": None,
                 "NO MAXVALUE": None},
}


def _sequence_options(seq, root, rc):
    """K07: the options without a value in the words of the target (SEQUENCE_OPTIONS). NO MINVALUE and NO MAXVALUE are
    the bounds of the type, which the rule writes; CACHE without a number is the default of the server; Oracle has no
    CACHE 1 (ORA-04010)."""
    known = SEQUENCE_OPTIONS[rc.target]
    words = []
    for option in seq.args.get("options") or ():
        if option.name.upper() not in known:
            rc.refuse("R25", node=root, detail="the sequence option %s" % option.name)
            continue
        words.append(known[option.name.upper()])
    cache = seq.args.get("cache")
    if cache is True:
        seq.set("cache", None)
    elif rc.oracle and cache is not None and _literal_number(cache) == 1:
        seq.set("cache", None)
        words.append("NOCACHE")
    seq.set("options", [_made(exp.Var(this=word)) for word in words if word])


def k07_create_sequence(root, rc):
    """K07: ``CREATE SEQUENCE s AS int ..``: Oracle has no AS type: drop it; both targets get the MINVALUE
    and MAXVALUE of the type when the statement has none (SQL Server defaults: the range of the type, bigint
    without AS; an ascending sequence starts at MINVALUE as on both targets)."""
    if not isinstance(root, exp.Create) or (root.kind or "").upper() != "SEQUENCE":
        return None
    dtype = root.args.get("expression")
    if dtype is not None and not isinstance(dtype, exp.DataType):
        return None
    kind = dtype.this if dtype is not None else T.BIGINT
    bounds = _sequence_range(dtype)
    if bounds is None:
        rc.refuse("R25", node=root, detail="a sequence of a decimal type with a scale" if kind == T.DECIMAL
                  else "sequence type %s" % dtype.sql(dialect="tsql"))
        return None
    low, high = bounds
    props = root.args.get("properties")
    seq = None
    if isinstance(props, exp.Properties):
        seq = next((p for p in props.expressions if isinstance(p, exp.SequenceProperties)), None)
    if seq is None:
        seq = exp.SequenceProperties()
        props = props if isinstance(props, exp.Properties) else exp.Properties(expressions=[])
        props.append("expressions", seq)
        root.set("properties", props)
    if seq.args.get("minvalue") is None:
        seq.set("minvalue", _int_text(low))
    if seq.args.get("maxvalue") is None:
        seq.set("maxvalue", _int_text(high))
    if rc.postgres and any(value is not None and not INT_RANGES[T.BIGINT][0] <= value <= INT_RANGES[T.BIGINT][1]
                           for value in map(_literal_number, map(seq.args.get, ("minvalue", "maxvalue")))):
        rc.refuse("R25", node=root, detail="a sequence of type %s: its range is over bigint, the only wide sequence of "
                  "PostgreSQL (use AS bigint, or MINVALUE and MAXVALUE inside it)" % dtype.sql(dialect="tsql").lower())
        return None
    _sequence_options(seq, root, rc)
    if rc.oracle or kind not in (T.SMALLINT, T.INT, T.BIGINT):
        root.set("expression", None)  # Oracle has no AS type; PostgreSQL has no tinyint / decimal sequences
    rc.applied("K07")
    return None


SWITCHES = ("ON", "OFF")
STORAGE_OPTIONS = {
    "PAD_INDEX": SWITCHES, "FILLFACTOR": range(1, 101), "STATISTICS_NORECOMPUTE": SWITCHES,
    "STATISTICS_INCREMENTAL": SWITCHES, "ALLOW_ROW_LOCKS": SWITCHES, "ALLOW_PAGE_LOCKS": SWITCHES,
    "OPTIMIZE_FOR_SEQUENTIAL_KEY": SWITCHES, "SORT_IN_TEMPDB": SWITCHES, "ONLINE": SWITCHES, "MAXDOP": range(2 ** 31),
    "DATA_COMPRESSION": ("NONE", "ROW", "PAGE", "COLUMNSTORE", "COLUMNSTORE_ARCHIVE"), "XML_COMPRESSION": SWITCHES,
    "IGNORE_DUP_KEY": SWITCHES, "DROP_EXISTING": SWITCHES}
OPTIONS_WHEN_OFF = ("IGNORE_DUP_KEY", "DROP_EXISTING")
PARTITION_OPTIONS = ("DATA_COMPRESSION", "XML_COMPRESSION")
STORAGE_PLACES = ("ON", "TEXTIMAGE_ON", "FILESTREAM_ON")


def _word(tok):
    return "" if tok.token_type in (TokenType.IDENTIFIER, TokenType.STRING) else (tok.text or "").upper()


def _storage_value(name, value):
    known, words = STORAGE_OPTIONS[name], [_word(tok) for tok in value]
    first = words[0] if words else ""
    if isinstance(known, range) and not (first.isdigit() and len(first) < 11 and int(first) in known) \
            or isinstance(known, tuple) and first not in known:
        return False
    at = 3 if name in PARTITION_OPTIONS and words[1:3] == ["ON", "PARTITIONS"] else 1
    if at == len(words) == 1:
        return True
    group = at == 3 or name == "ONLINE" and first == "ON"
    return group and words[at:at + 1] == ["("] and _list_end(value, at) == len(value)


def _storage_options(tokens, start, end, rc):
    for tok, following in zip(tokens[start:end], tokens[start + 1:end + 1]):
        if tok.token_type == TokenType.COMMA and following.token_type == TokenType.R_PAREN:
            rc.refuse(MISSING_ITEM[0], line=tok.line, col=tok.col, detail=MISSING_ITEM[1])
    parts, depth = [[]], 0
    for tok in tokens[start:end]:
        depth += (tok.token_type == TokenType.L_PAREN) - (tok.token_type == TokenType.R_PAREN)
        if tok.token_type == TokenType.COMMA and not depth:
            parts.append([])
        else:
            parts[-1].append(tok)
    for part in filter(None, parts):
        name = _word(part[0])
        if name not in STORAGE_OPTIONS or name in OPTIONS_WHEN_OFF and [_word(t) for t in part[2:3]] != ["OFF"]:
            _refuse_at(part[0], rc, "the option %s of a table, key or index (only options that set the storage, the "
                       "locks or the plans can go)" % part[0].text)
        elif len(part) < 3 or part[1].token_type != TokenType.EQ or not _storage_value(name, part[2:]):
            _refuse_at(part[0], rc, "the option %s of a table, key or index: SQL Server does not take this value"
                       % " ".join(tok.text for tok in part)[:60])


def _storage_clauses(tokens, at, rc):
    """The edits that remove the WITH options and the filegroup clauses that start at token ``at``. [PRIMARY] and
    "default" set only the place of the data; another filegroup or a partition scheme is refused by its name. A list
    of options that no parenthesis closes stays: it is a syntax error of the parser."""
    edits = []
    while at + 1 < len(tokens):
        tok, following = tokens[at], tokens[at + 1]
        if tok.token_type == TokenType.WITH and following.token_type == TokenType.L_PAREN:
            end = _list_end(tokens, at + 1)
            types = [t.token_type for t in tokens[at:end]]
            if types.count(TokenType.L_PAREN) != types.count(TokenType.R_PAREN) or TokenType.SEMICOLON in types:
                break
            _storage_options(tokens, at + 2, end - 1, rc)
        elif (tok.text or "").upper() in STORAGE_PLACES:
            if following.token_type != TokenType.IDENTIFIER or following.text.upper() not in ("PRIMARY", "DEFAULT"):
                _refuse_at(following, rc, "the filegroup or partition scheme %s: the target has no such place (remove "
                           "the clause, or write ON [PRIMARY])" % following.text)
            end = at + 2
        else:
            break
        edits.append((tok.start, tokens[end - 1].end + 1, " " * (tokens[end - 1].end + 1 - tok.start)))
        at = end
    return edits


def prepass_storage(text, tokens, rc):
    """K04: the clauses that place a table, a key or an index (``WITH (PAD_INDEX = OFF, ..) ON [PRIMARY]``,
    ``TEXTIMAGE_ON [PRIMARY]``: the text of the usual scripting tool). They change no value and go; SQLGlot writes ON
    after a key, which no target reads, and cannot parse the other places. The ASC and DESC of a UNIQUE column list go
    too (SQLGlot cannot read them; a key of the targets has names only)."""
    first = _table_ddl(tokens)
    edits = []
    if first is None:
        index = next((i for i, tok in enumerate(tokens) if tok.token_type == TokenType.INDEX and any(
            t.token_type == TokenType.CREATE for t in tokens[max(i - 3, 0):i])), None)
        opening = next((i for i in range(index or 0, len(tokens)) if tokens[i].token_type == TokenType.L_PAREN), None)
        if index is None or opening is None:
            return []
        at = _list_end(tokens, opening)
        if at + 1 < len(tokens) and (tokens[at].text or "").upper() == "INCLUDE":
            at = _list_end(tokens, at + 1)
        return _storage_clauses(tokens, at, rc)
    for i in range(first, len(tokens)):
        if tokens[i].token_type not in (TokenType.PRIMARY_KEY, TokenType.UNIQUE):
            continue
        at = i + 1
        if at < len(tokens) and (tokens[at].text or "").upper() in ("CLUSTERED", "NONCLUSTERED"):
            at += 1
        if at < len(tokens) and tokens[at].token_type == TokenType.L_PAREN:
            end = _list_end(tokens, at)
            if tokens[i].token_type == TokenType.UNIQUE:
                edits += [(t.start, t.end + 1, " " * (t.end + 1 - t.start)) for t in tokens[at:end]
                          if t.token_type in (TokenType.ASC, TokenType.DESC)]
            at = end
        edits += _storage_clauses(tokens, at, rc)
    if tokens[first].token_type == TokenType.CREATE:
        opening = next((i for i in range(first, len(tokens)) if tokens[i].token_type == TokenType.L_PAREN), None)
        if opening is not None:
            edits += _storage_clauses(tokens, _list_end(tokens, opening), rc)
    return edits


def prepass_clustered(text, tokens, rc):
    """K04: ``PRIMARY KEY CLUSTERED (..)`` / ``UNIQUE NONCLUSTERED`` (SQLGlot cannot read the column form and
    writes ``PRIMARY KEY, CLUSTERED (..)`` for the table form): the word goes (no clustered index on the targets)."""
    edits = []
    for i, tok in enumerate(tokens):
        if i == 0 or tok.token_type != TokenType.VAR or (tok.text or "").upper() not in ("CLUSTERED", "NONCLUSTERED"):
            continue
        if tokens[i - 1].token_type in (TokenType.PRIMARY_KEY, TokenType.UNIQUE):
            edits.append((tok.start, tok.end + 1, " " * (tok.end + 1 - tok.start)))
    return edits


def _table_ddl(tokens):
    return next((i for i, tok in enumerate(tokens[:-1]) if tok.token_type in (TokenType.CREATE, TokenType.ALTER)
                 and tokens[i + 1].token_type == TokenType.TABLE
                 and (i == 0 or tokens[i - 1].token_type == TokenType.SEMICOLON or tokens[i - 1].line < tok.line)),
                None)


COLUMN_STARTS = ("(", ",", "ADD", "COLUMN")
NO_COLUMN_NAME = COLUMN_STARTS + (")", "CONSTRAINT", "INDEX")


def prepass_real(text, tokens, rc):
    """K01: SQLGlot reads the types ``real`` and ``float`` as one type; ``real`` is ``float(24)`` in T-SQL
    (the same type), written so in a column definition of CREATE TABLE or ALTER TABLE: the word ``real``, ``[real]`` or
    ``"real"`` after one name (of any token type: ``range real``, ``real real``) that follows ``(``, a comma, ADD or
    COLUMN. A definition stands in the parentheses of CREATE TABLE and outside parentheses in ALTER TABLE; in deeper
    ones ``-[real]`` is an expression. A CAST AS real in the statement has its own rule."""
    first = _table_ddl(tokens)
    if first is None:
        return []
    edits = []
    depth = level = 0
    for i in range(first, len(tokens)):
        tok, name, before = tokens[i], tokens[i - 1], tokens[i - 2]
        depth += (tok.token_type == TokenType.L_PAREN) - (tok.token_type == TokenType.R_PAREN)
        if tok.token_type == TokenType.TABLE and name.token_type in (TokenType.CREATE, TokenType.ALTER):
            level = int(name.token_type == TokenType.CREATE)
        if depth != level or i < first + 3 or (tok.text or "").upper() != "REAL" \
                or tok.token_type not in (TokenType.FLOAT, TokenType.IDENTIFIER) \
                or _word(before) not in COLUMN_STARTS or _word(name) in NO_COLUMN_NAME:
            continue
        if name.token_type == TokenType.FLOAT:
            edits.append((name.start, name.end + 1, "[%s]" % name.text))
        edits.append((tok.start, tok.end + 1, "float(24)"))
    return edits


def prepass_with_values(text, tokens, rc):
    """K01: ``ALTER TABLE t ADD c int DEFAULT 5 WITH VALUES`` (SQLGlot cannot read the clause): the words go, and
    ``rc.data["with_values"]`` keeps the lower names of these columns (``_added_column``)."""
    first = _table_ddl(tokens)
    if first is None or tokens[first].token_type != TokenType.ALTER:
        return []
    edits = []
    depth, start, column = 0, False, None
    for tok, following in zip(tokens[first:], tokens[first + 1:]):
        word = _word(tok)
        if tok.token_type == TokenType.SEMICOLON:
            break
        if start:
            start, column = False, tok.text if word not in NO_COLUMN_NAME else None
        depth += (tok.token_type == TokenType.L_PAREN) - (tok.token_type == TokenType.R_PAREN)
        if depth:
            continue
        if column is None and word == "ADD" or tok.token_type == TokenType.COMMA:
            start = True
        elif column is not None and tok.token_type == TokenType.WITH and following.token_type == TokenType.VALUES:
            rc.data.setdefault("with_values", set()).add(column.lower())
            edits.append((tok.start, following.end + 1, " " * (following.end + 1 - tok.start)))
    return edits


def _oracle_alter_column(gen, node):
    parts = [gen.sql(node, "this")]
    if node.args.get("kind") is not None:
        parts.append(gen.sql(node, "kind"))
    if node.args.get("default") is not None:
        parts.append("DEFAULT %s" % gen.sql(node, "default"))
    nullable = node.args.get("nullable")
    if nullable is not None:
        parts.append("NULL" if nullable else "NOT NULL")
    return "MODIFY (%s)" % " ".join(parts)


def _oracle_column_list(gen, node):
    return "%s (%s)" % (node.this, gen.expressions(node, flat=True))


def _pg_index_parameters(gen, node):
    """K04: ``CREATE UNIQUE INDEX .. (key) INCLUDE (..) NULLS NOT DISTINCT`` (an index with WITH, WHERE or ON is
    refused, so nothing follows it)."""
    return gen.indexparameters_sql(node) + (" NULLS NOT DISTINCT" if node.meta_get("tsql_nulls_not_distinct") else "")


def _pg_alter_column(gen, node):
    column = gen.sql(node, "this")
    if node.args.get("default") is not None:
        return "ALTER COLUMN %s SET DEFAULT %s" % (column, gen.sql(node, "default"))
    out = ["ALTER COLUMN %s TYPE %s" % (column, gen.sql(node, "kind"))]
    nullable = node.args.get("nullable")
    if nullable is not None:
        out.append("ALTER COLUMN %s %s NOT NULL" % (column, "DROP" if nullable else "SET"))
    return ", ".join(out)


def _oracle_drop_if_exists(gen, node):
    """K03: the PL/SQL block as a driver runs it: it ends with ``END;`` (``tsql.py`` keeps that last ``;``) and has
    no SQL*Plus "/" line. The DROP text goes into the string as the generator writes it: a quoted name keeps every
    space (a pretty newline inside a quoted name is the generator's line-break mark, restored at the end)."""
    drop = gen.sql(node, "this").replace("'", "''")
    return ("BEGIN\n  EXECUTE IMMEDIATE '%s';\nEXCEPTION\n  WHEN OTHERS THEN\n    IF SQLCODE != -942 THEN\n"
            "      RAISE;\n    END IF;\nEND;" % drop)
