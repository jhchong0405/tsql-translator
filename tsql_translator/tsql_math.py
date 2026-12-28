import math
from fractions import Fraction

from sqlglot import exp

from .tsql_arithmetic import (_binary_double, as_operand, in_window, pg_underflow_tree, under_trunc,
                              zero_divide)
from .tsql_base import INT_RANGES, T, dtype_text
from .tsql_nodes import (POSTGRES_INT, STDEV_NAMES, _bare, case, cast_to, compare, dual, fn, is_null, lit,
                         literal_int, made, null_constant, num, number_value, own, paren, regex_match)
from .tsql_numbers import (_domain_fault, _smallmoney_guard, exact_integer_oracle, exact_round,
                           exact_round_oracle, float_to_decimal, overflow_case, raise_overflow)
from .tsql_types import (_power_type, bit_boolean, function_name, function_result_type, is_square, kind, kind_of,
                         ps_of, sql_type)
from .tsql_volatile import _copy_counts, volatile_counts

# X28: ISNUMERIC (W11)
ISNUMERIC_NUMBER = r"^[[:space:]]*[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eEdD][+-]?[0-9]+)? *$"
# the money form (SQL Server 2022): one sign, before or after one $ ('+$1', '$+1' and '-$' are 1; '+-1' and
# '+ $ - 1.5' are 0), digits and commas on both sides of one point ('1.,2' is 1)
ISNUMERIC_MONEY = r"^ *([+-] *[$]?|[$] *[+-]?)? *[0-9,]*\.?[0-9,]*[[:space:]]*$"
ISNUMERIC_NO_MONEY = r"^ *([+-]?([0-9]+\.?[0-9]*|\.[0-9]+)[[:space:]]*)? *$"


def x18_round_float(node, rc):
    """X18: ROUND(float, n) with the exact binary template on both targets: SQL Server rounds the binary value half
    away from zero (ROUND(4.45E0 * 0.3E0, 2) is 1.33), where Oracle ROUND of a BINARY_DOUBLE rounds its 17-digit
    decimal (1.34) and returns a NUMBER, and SQL Server returns float: ``TO_BINARY_DOUBLE(<exact_round_oracle>)``
    (``float_round_oracle``)."""
    if made(node) or node.args.get("truncate") is not None or kind_of(node.this) != "float":
        return None
    if rc.oracle:
        return float_round_oracle(node, rc)
    digits = node.args.get("decimals") or num(0)
    return pg_float_result(exact_round(node.this, digits), "X18")


def float_round_oracle(node, rc):
    """Oracle: ``TO_BINARY_DOUBLE(<exact_round_oracle of x at n>)`` for ROUND(x, n) of a float: the binary rounding
    and the float type of SQL Server's ROUND of a float, inside ``big_round_oracle`` (a value past the NUMBER range
    keeps its float)."""
    digits = node.args.get("decimals") or num(0)
    return own(big_round_oracle(node, node.this, node.args.get("decimals"),
                                fn("TO_BINARY_DOUBLE", exact_round_oracle(node.this, digits)), rc),
               "X18", "float", strict=True)


def big_round_oracle(node, value, digits, rounded, rc):
    """Oracle: ``CASE WHEN ABS(x) >= <bound> THEN x ELSE <rounded> END`` for ROUND(x, n) and ROUND(x, n, 1) of a
    float x: Oracle ROUND and TRUNC
    of a BINARY_DOUBLE with a scale return a NUMBER, which raises ORA-01426 past about 1E126, where SQL Server returns
    the float (ROUND(1E200, 2), ROUND(1E200, 2, 1) and ROUND(1E200, -2) are 1E200 bit for bit). A float with |x| >=
    2^52 is an integer, so a scale n >= 0 keeps it; a scale n < 0 keeps it when 10^-n * 2^55 <= |x| (the rounding
    moves the exact value by less than a quarter of its last place): a literal n folds the bound, another n is
    ``n IS NULL`` (NULL, as SQL Server gives; ROUND(1E200D, NULL) raised ORA-01426) and ``ABS(x) >= 2^52 AND (n >= 0
    OR ABS(x) >= POWER(10D, -n) * 2^55)``. ``node`` (the ROUND) with a value that is new at each evaluation keeps
    ``rounded`` (the CASE would read it again)."""
    if any(_copy_counts(volatile_counts(node, rc), rc)):
        return rounded
    digits = digits if digits is not None else num(0)
    scale = literal_int(digits)
    if scale is not None and scale < -ORACLE_ROUND_NUMBER_DIGITS:
        flag = node.args.get("truncate") if isinstance(node, exp.Round) else None
        return _far_round_oracle(value, -scale, rounded, rc, _round_cuts(flag))
    if scale is not None:
        bound = num(4503599627370496 if scale >= 0 else 10 ** -scale * 2 ** 55)
        return case([(compare(exp.GTE, fn("ABS", value.copy()), bound), value.copy())], rounded)
    far = exp.Mul(this=fn("POWER", exp.Var(this="10D"), exp.Neg(this=paren(digits.copy()))),
                  expression=num(2 ** 55))
    big = exp.and_(compare(exp.GTE, fn("ABS", value.copy()), num(4503599627370496)),
                   exp.or_(compare(exp.GTE, paren(digits.copy()), num(0)),
                           compare(exp.GTE, fn("ABS", value.copy()), far)))
    return case([(is_null(paren(digits.copy())), exp.Null()), (big, value.copy())], rounded)


ORACLE_ROUND_NUMBER_DIGITS = 108


def _double_at_least(exact):
    """The text of the least BINARY_DOUBLE literal >= the exact positive ``exact`` (``ABS(x) >= it`` is ``|x| >=
    exact`` for every binary64 x), or None past the binary64 range."""
    try:
        value = float(exact)
    except OverflowError:
        return None
    if Fraction(value) < exact:
        value = math.nextafter(value, math.inf)
    return None if math.isinf(value) else repr(value).upper() + "D"


def _far_round_oracle(value, places, rounded, rc, trunc):
    """Oracle ROUND(x, -d) of a float with d > ``ORACLE_ROUND_NUMBER_DIGITS``: SQL Server rounds the exact binary value half
    away from zero at 10^d
    and converts the result to the nearest float (ROUND(1E0, -120), ROUND(1E200, -300) and ROUND(1E0, -400) are 0,
    ROUND(5E307, -308) is 1E308, ROUND(1.5E200, -200) is 1E200 as 1.5E200 is below 1.5 * 10^200, ROUND(1E300, -299)
    1E300; ROUND(1.7E308, -308) raises Msg 8115; ROUND(x, -d, 1) truncates). A NUMBER bound past 1E126 raised
    ORA-01426 there for every x
    (also for 1E0), and so does the NUMBER route of ``exact_round_oracle`` for |x| or the result past it. ``CASE
    WHEN ABS(x) >= <10^d * 2^55> THEN x WHEN ABS(x) < <10^d / 2 (10^d for ``trunc``)> THEN 0 ELSE <rounded> END``
    (``trunc`` None for a flag that is no literal), each bound the least
    BINARY_DOUBLE at or above the exact value (no bound past the float range: 0 for every finite x); a float
    literal x folds to its SQL Server result (the raise of an overflow past the float range). The NUMBER route of
    the ELSE stays for another x between the bounds (ORA-01426 for |x| from about 1E125: loud)."""
    step = Fraction(10) ** places
    literal = number_value(_exit_inner(value))
    if literal is not None and kind_of(_bare(_exit_inner(value))) == "float" and trunc is not None:
        exact = Fraction(float(literal))
        quotient = abs(exact) / step
        whole = int(quotient)
        whole += 1 if not trunc and quotient - whole >= Fraction(1, 2) else 0
        try:
            result = math.copysign(float(whole * step), float(literal)) if whole else 0.0
        except OverflowError:
            return raise_overflow(value.copy(), rc)
        return exp.Var(this=repr(result).upper() + "D")
    whens = []
    keep = _double_at_least(step * 2 ** 55)
    if keep is not None:
        whens.append((compare(exp.GTE, fn("ABS", value.copy()), exp.Var(this=keep)), value.copy()))
    half = _double_at_least(step if trunc else step / 2)
    small = compare(exp.LT if half is not None else exp.LTE, fn("ABS", value.copy()),
                    exp.Var(this=half or "1.7976931348623157E+308D"))
    whens.append((small, exp.Var(this="0D")))
    return case(whens, rounded)


def _exit_inner(value):
    """The value under the float exit guard of X05 (``float_exit_guard``: ``CASE WHEN v IS NAN OR v IS INFINITE THEN
    <fault> ELSE v END``), else ``value``."""
    ifs = value.args.get("ifs") if isinstance(value, exp.Case) else None
    if ifs and len(ifs) == 1 and value.args.get("default") is not None:
        test = ifs[0].this
        if isinstance(test, exp.Or) and isinstance(test.this, exp.Is) and test.this.expression.name == "NAN":
            return value.args["default"]
    return value


def pg_float_result(new, rule):
    """PostgreSQL: the NUMERIC result of ``exact_round`` of ROUND(x, n) or ROUND(x, n, f) of a float as DOUBLE
    PRECISION, the float that SQL Server returns. The CAST also raises the overflow of a scale that rounds past the
    float range."""
    return own(exp.Cast(this=new, to=exp.DataType.build("DOUBLE PRECISION", dialect="postgres")), rule, "float",
               strict=True)


def _round_cuts(flag):
    if flag is None or null_constant(flag):
        return False
    value = number_value(flag)
    return None if value is None else value != 0


def x19_round_truncate(node, rc):
    """X19: ROUND(x, n, f) with f <> 0 truncates (Oracle ORA-00939; SQLGlot's PostgreSQL output rounds): ``TRUNC(x,
    n)``; f = 0 and a NULL f round; a non-literal f: ``CASE WHEN f <> 0 THEN TRUNC(..) ELSE ROUND(..) END``; a float
    uses the exact binary template of X18 (PostgreSQL ``exact_round``, Oracle ``exact_round_oracle``), without the
    half-up term for TRUNC: SQL Server truncates the binary value (ROUND(12.97195E0, 5, 1) is 12.97194), Oracle TRUNC
    of a BINARY_DOUBLE its 17-digit decimal (12.97195). The result has the type of ROUND(x, n)
    (``function_result_type``): an integer x gives its integer type (PostgreSQL ``CAST(TRUNC(x, n) AS INT)``, whose
    TRUNC is numeric; Oracle the range guard where the value can be rounded)."""
    if made(node):
        return None
    flag = node.args.get("truncate")
    if flag is None:
        return None
    x, digits = node.this, node.args.get("decimals") or num(0)
    floating = kind_of(x) == "float"
    result = function_result_type("ROUND", sql_type(x)) or sql_type(x)
    tsql = result.sql(dialect="tsql") if result is not None else None

    def rounded():
        if floating:
            return exact_round_oracle(x, digits) if rc.oracle else exact_round(x, digits)
        return exp.Round(this=x.copy(), decimals=digits.copy())

    def truncated():
        if floating:
            return exact_round_oracle(x, digits, trunc=True) if rc.oracle else exact_round(x, digits, trunc=True)
        return fn("TRUNC", x.copy(), digits.copy())

    cuts = _round_cuts(flag)
    if cuts is None:
        new = case([(compare(exp.NEQ, flag.copy(), num(0)), truncated())], rounded())
    else:
        new = truncated() if cuts else rounded()
    if rc.oracle and floating:
        new = big_round_oracle(node, x, digits, fn("TO_BINARY_DOUBLE", new), rc)
    elif floating:
        new = pg_float_result(new, "X19")
    if kind(result) == "int":
        if rc.postgres:
            new = exp.Cast(this=new, to=exp.DataType.build(POSTGRES_INT[result.this], dialect="postgres"))
        elif not cuts:
            if _volatile_refusal(node, rc, "ROUND"):
                return None
            new = overflow_case(new, *INT_RANGES[result.this], rc)
    if kind(result) in ("decimal", "money"):
        if kind(result) == "money" and not cuts and _volatile_refusal(node, rc, "ROUND"):
            return None
        new = number_result(own(new, "X19", tsql, strict=cuts is not None), result, rc, "SIGN" if cuts else "ROUND")
    return own(new, "X19", tsql, strict=cuts is not None)


POWER_NEAR_ZERO = -200
POWER_EXPONENT_KINDS = ("int", "decimal", "money", "float", "bit")


def to_double(value, rule, rc):
    if rc.oracle:
        return own(fn("TO_BINARY_DOUBLE", value), rule, "float", strict=True)
    if bit_boolean(value, rc):
        value = _bit_int(value, rule)
    return own(exp.Cast(this=value, to=exp.DataType.build("DOUBLE PRECISION", dialect="postgres")), rule, "float",
               strict=True)


def _bit_int(value, rule):
    return own(exp.Cast(this=value, to=exp.DataType.build("INT", dialect="postgres")), rule, "int", strict=True)


def _power_faults(x, y, p, scale, rc):
    """The errors of POWER of the binary64 values ``x`` and ``y`` in SQL Server 2022, as the WHEN branches of a CASE whose
    ELSE is the decimal(p, scale) result: a negative x and a y that is
    no integer raise Msg 3623 (``_domain_fault``), x = 0 and y < 0 Msg 8134 (a division by zero), a result past the
    float range Msg 8115 (PostgreSQL raises its own overflow; Oracle gives Infinity: ``raise_overflow``). PostgreSQL
    raises an underflow for a result below the double range where SQL Server gives 0: a result whose y * LN |x| (|x|
    at least 1E-300, y clipped to 1E300) is below ``POWER_NEAR_ZERO`` is 0 there (below 1E-86, it rounds to 0 at every
    decimal scale). The two clamps are CASE forms: PostgreSQL GREATEST and LEAST skip a NULL argument, and a NULL x or
    y then took the 0 branch where SQL Server gives NULL."""
    def a():
        return paren(x.copy())

    def b():
        return paren(y.copy())
    whens = [(exp.And(this=compare(exp.LT, a(), num(0)), expression=compare(exp.NEQ, b(), fn("FLOOR", b()))),
              _domain_fault(rc, "NUMERIC")),
             (exp.And(this=compare(exp.EQ, a(), num(0)), expression=compare(exp.LT, b(), num(0))),
              zero_divide(rc))]
    if rc.oracle:
        power = fn("POWER", x.copy(), y.copy())
        whens.append((exp.Is(this=paren(power), expression=exp.Var(this="INFINITE")), raise_overflow(lit("x"), rc)))
        return whens
    size = fn("LN", case([(compare(exp.LT, fn("ABS", a()), num("1E-300")), num("1E-300"))], fn("ABS", a())))
    clipped = case([(compare(exp.LT, b(), num("-1E300")), num("-1E300")),
                    (compare(exp.GT, b(), num("1E300")), num("1E300"))], b())
    whens.append((compare(exp.LT, exp.Mul(this=size, expression=clipped), num(POWER_NEAR_ZERO)),
                  exp.Cast(this=num(0), to=exp.DataType.build("NUMERIC(%d, %d)" % (p, scale), dialect="postgres"))))
    return whens


def _power_exact(node, dtype, rc):
    """POWER of a decimal or money x: SQL Server
    converts x and y to float, computes POWER in binary64 and converts the result to the type of x (decimal(38,s),
    money) by its exact binary value, half away from zero (POWER(CAST(0.1 AS decimal(20,18)), 1) is
    0.100000000000000006, POWER(CAST(10 AS decimal(5,0)), 38E0) 99999999999999997748809823456034029568,
    POWER(CAST(92233720368547.758 AS money), 1) 92233720368547.7656, POWER(1.9 of decimal(5,1), 0.5E0) 1.4), Msg 8115
    past decimal(38,s) and Msg 232 past money; also for an int or decimal y. The targets computed in NUMBER (Oracle
    POWER(NUMBER, NUMBER), PostgreSQL power(numeric, numeric)) and PostgreSQL raised for a float y
    (round(double precision, integer) does not exist): ``CASE <_power_faults> ELSE <float_to_decimal of POWER(x, y)>
    END`` of the binary64 values (and the money range guard). A y that is no number or bit is R25 (SQL Server reads a
    text y with its float grammar)."""
    x, y = node.this, node.expression
    if not (isinstance(y, exp.Null) or null_constant(y) or kind(sql_type(y)) in POWER_EXPONENT_KINDS):
        rc.refuse("R25", node=node, detail="POWER of a %s value with a %s exponent (CAST the exponent to float)"
                  % (kind(dtype), dtype_text(sql_type(y))))
        return None
    if _volatile_refusal(node, rc, "POWER"):
        return None
    xd, yd = to_double(x, "X20", rc), to_double(y, "X20", rc)
    p, scale = (19, 4) if kind(dtype) == "money" else (38, ps_of(dtype)[1])
    value = float_to_decimal(fn("POWER", xd.copy(), yd.copy()), p, scale, rc)
    if kind(dtype) == "money":
        value = _smallmoney_guard(value, rc, T.MONEY)
    return case(_power_faults(xd, yd, p, scale, rc), value)


def x20_power(node, rc):
    """X20: POWER(x, y) returns the type of x (``POWER(2, 0.5)`` = 1, ``POWER(2.5, 0.5)`` = 1.6): an integer x
    ``TRUNC(POWER(x, y))`` (PostgreSQL: CAST AS INT), a decimal(p,s) x decimal(38,s) and a money x money of the binary64
    POWER (``_power_exact``, typed by ``_power_type``), float unchanged. SQL Server raises Msg 232 when the POWER of an
    integer leaves the range of int (bigint for a bigint x): PostgreSQL raises it in the CAST, Oracle (NUMBER) in a
    range guard (``POWER(2, 40)`` gave 1099511627776 there; a bigint: ``_oracle_bigint_power``). SQL Server computes
    in float: for a bigint x a decimal or money y is a DOUBLE PRECISION on PostgreSQL, whose power(numeric, numeric)
    keeps every digit (9 and 17.5 give 50031545098999704, there 50031545098999707). PostgreSQL raises an
    underflow where the float result is 0 (POWER(2, -2000)): an integer above 1 in size with an exponent of -1 or below
    is 0 (``_may_underflow``)."""
    if made(node) or is_square(node):
        return None
    dtype = sql_type(node.this)
    k = kind(dtype)
    if k not in ("int", "decimal", "money"):
        return None
    tsql = _power_type(node).sql(dialect="tsql")
    if k in ("decimal", "money"):
        new = _power_exact(node, dtype, rc)
        return own(new, "X20", tsql, strict=True) if new is not None else None
    exponent = node.expression
    if rc.postgres and dtype.this == T.BIGINT and kind(sql_type(exponent)) in ("decimal", "money"):
        exponent = to_double(exponent.copy(), "X20", rc)
    power = exp.Pow(this=node.this, expression=exponent)
    trunc = fn("TRUNC", power)
    if rc.oracle:
        trunc = _oracle_bigint_power(node, trunc, rc) if dtype.this == T.BIGINT \
            else overflow_case(trunc, *INT_RANGES[T.INT], rc)
    elif not under_trunc(node):
        trunc = cast_to(trunc, tsql, rc)
    if rc.postgres and _may_underflow(node, rc):
        trunc = case([(_pg_below_one(node.this, node.expression), num(0))], trunc)
    return own(trunc, "X20", tsql, strict=True)


def _pg_below_one(x, y):
    """The test that POWER(x, y) of an integer x is below 1 in size without an error: x is above 1 in size and y at most
    -1 (a negative x with a y that is no integer raises Msg 3623)."""
    test = exp.And(this=exp.Not(this=exp.Between(this=paren(x.copy()), low=num(-1), high=num(1))),
                   expression=compare(exp.LTE, paren(y.copy()), num(-1)))
    value = number_value(y)
    if kind(sql_type(y)) == "int" or value is not None and value == int(value):
        return test
    whole = compare(exp.EQ, paren(y.copy()), fn("FLOOR", y.copy()))
    return exp.And(this=test, expression=paren(exp.Or(this=compare(exp.GT, paren(x.copy()), num(0)), expression=whole)))


ORACLE_EXACT_DOUBLE = 2 ** 53
BIGINT_DOUBLE_HIGH = 2 ** 63 - 513


def _oracle_bigint_power(node, trunc, rc):
    """Oracle: POWER of a bigint is the float result of SQL Server from 2^53 up (POWER(3, 35) is 50031545098999704, the
    NUMBER 50031545098999707): the exact integer of the BINARY_DOUBLE POWER; below 2^53 the NUMBER is the same value. A
    NUMBER above ``BIGINT_DOUBLE_HIGH`` rounds to 2^63: Msg 8115."""
    double = fn("POWER", to_double(node.this.copy(), "X20", rc), to_double(node.expression.copy(), "X20", rc))
    large = overflow_case(trunc, INT_RANGES[T.BIGINT][0], BIGINT_DOUBLE_HIGH, rc, exact_integer_oracle(double))
    return case([(compare(exp.LT, fn("ABS", trunc.copy()), num(ORACLE_EXACT_DOUBLE)), trunc.copy())], large)


PG_POWER_SAFE = -17


def _may_underflow(node, rc):
    """True for POWER of an integer whose exponent can be so far below 0 that the double of PostgreSQL is 0 (a literal
    from ``PG_POWER_SAFE`` up keeps each bigint above it)."""
    exponent = number_value(node.expression)
    if exponent is not None and exponent >= PG_POWER_SAFE \
            or kind(sql_type(node.expression)) not in ("int", "decimal", "money", "float"):
        return False
    return not any(_copy_counts(volatile_counts(node, rc), rc))


def x20_int_function(node, rc):
    """X20:
    CEILING, FLOOR, SIGN and ROUND of an integer return its integer type (CEILING(7) / 2 is 3), and ROUND raises Msg
    8115 past its range (ROUND(2147483647, -1)). PostgreSQL resolved them to double precision or numeric (3.5):
    ``CAST(f(x) AS <integer type>)``, which raises past the range itself; Oracle NUMBER keeps the integer and the
    division (X01), and ROUND of an integer gets the range of its type (a value that is new at each evaluation is
    R25 there)."""
    if made(node) or node.this is None or node.args.get("truncate") is not None:
        return None
    if kind(sql_type(node.this)) != "int":
        return None
    dtype = function_result_type(function_name(node), sql_type(node.this))
    tsql = dtype.sql(dialect="tsql")
    inner = node.copy()
    inner.meta["tsql_made"] = "X20"
    if rc.oracle:
        if not isinstance(node, exp.Round) or node.args.get("decimals") is None:
            return None
        if _volatile_refusal(node, rc, "ROUND"):
            return None
        low, high = INT_RANGES.get(dtype.this, INT_RANGES[T.INT])
        return own(overflow_case(inner, low, high, rc), "X20", tsql, strict=True)
    target = exp.DataType.build(POSTGRES_INT.get(dtype.this, "INT"), dialect="postgres")
    if isinstance(node, (exp.Ceil, exp.Floor)):
        inner = node.this
    return own(exp.Cast(this=inner, to=target), "X20", tsql, strict=True)


NUMBER_RESULT_NODES = (exp.Round, exp.Ceil, exp.Floor, exp.Sign, exp.Abs)


def number_result(value, dtype, rc, name):
    """The result form of a number function of a decimal or money argument: the result type ``dtype``
    (``function_result_type``)
    holds the value or SQL Server raises Msg 8115 (ROUND(CAST(922337203685477.5807 AS money), -1) and
    ROUND(999.99 of decimal(5,2), -1)); PostgreSQL shows the scale of that type (ROUND(214748.3647 of smallmoney, -1)
    is 214750.0000, SIGN(-2.5 of decimal(5,2)) -1.00, where PostgreSQL showed 214750 and -1). money: the money range
    guard (``_smallmoney_guard``), then PostgreSQL CAST AS NUMERIC(19, 4); decimal(p,s): CAST AS NUMBER(p, s) /
    NUMERIC(p, s) (it raises past the precision; ROUND only on Oracle, where NUMBER shows no scale). ``name`` is the
    function (SIGN and CEILING and FLOOR of a decimal cannot leave their type on Oracle)."""
    k = kind(dtype)
    if k == "money":
        value = _smallmoney_guard(value, rc, T.MONEY) if name != "SIGN" else value
        if rc.postgres:
            value = exp.Cast(this=value, to=exp.DataType.build("NUMERIC(19, 4)", dialect="postgres"))
        return value
    p, sc = ps_of(dtype)
    if rc.oracle and name != "ROUND":
        return value
    return exp.Cast(this=value, to=exp.DataType.build("%s(%d, %d)" % ("NUMBER" if rc.oracle else "NUMERIC", p, sc),
                                                      dialect="oracle" if rc.oracle else "postgres"))


def x20_number_result(node, rc):
    """X20: ROUND, CEILING, FLOOR, SIGN and ABS of a decimal or money value in the result type of SQL Server
    (``number_result``: the range of money, the precision of the decimal, the scale on PostgreSQL). A value that is
    new at each evaluation is R25 where the money guard copies it."""
    if made(node) or node.this is None or node.args.get("truncate") is not None:
        return None
    k = kind(sql_type(node.this))
    if k not in ("decimal", "money"):
        return None
    name = function_name(node)
    dtype = function_result_type(name, sql_type(node.this))
    if dtype is None:
        return None
    if k == "money" and name != "SIGN" and _volatile_refusal(node, rc, name):
        return None
    inner = node.copy()
    inner.meta["tsql_made"] = "X20"
    tsql = dtype.sql(dialect="tsql")
    new = number_result(own(inner, "X20", tsql), dtype, rc, name)
    if new is inner:
        return None
    return own(new, "X20", tsql, strict=True)


BIT_FUNCTION_NODES = (exp.Round, exp.Ceil, exp.Floor, exp.Sign, exp.Abs, exp.Pow)


def x20_bit_function(node, rc):
    """X20: ROUND,
    CEILING, FLOOR, SIGN, ABS, POWER and SQUARE of a bit return float (``function_result_type``: ABS(CAST(1 AS bit)) /
    7 is 0.14285714285714285). PostgreSQL has none of them for a boolean (round(boolean, integer) does not exist), and
    the Oracle NUMBER result divided as an integer (ABS(1) / 7 was 0): the function of the integer value of the bit (0
    or 1, exact; ROUND(x, n, f) of 0 or 1 is ROUND(x, n) for every f) in the double type of the
    target, Oracle ``TO_BINARY_DOUBLE(f(x))``, PostgreSQL ``CAST(f(x) AS DOUBLE PRECISION)`` (a boolean x through
    INT)."""
    if made(node) or node.this is None or kind(sql_type(node.this)) != "bit":
        return None
    x = node.this
    if rc.postgres and bit_boolean(x, rc):
        x = _bit_int(x, "X20")
    inner = node.copy()
    inner.set("this", x)
    if isinstance(inner, exp.Round):
        inner.set("truncate", None)
    inner.meta["tsql_made"] = "X20"
    return to_double(inner, "X20", rc)


def _pi(rc):
    return own(fn("ACOS", exp.Var(this="-1D")), "X21", "float")


DEGREES_FACTOR = "57.29577951308232"
RADIANS_FACTOR = "0.017453292519943295"


def _float_factor(text, rc):
    """The double ``text`` as a float literal of the target (Oracle ``<text>D``, PostgreSQL ``CAST(<text> AS DOUBLE
    PRECISION)``)."""
    if rc.oracle:
        return own(exp.Var(this=text + "D"), "X21", "float")
    return own(exp.Cast(this=exp.Literal.number(text), to=exp.DataType.build("DOUBLE PRECISION", dialect="postgres")),
               "X21", "float")


def x21_pi(node, rc):
    """X21: PI() is ``ACOS(-1D)`` on Oracle, which has no PI."""
    return None if made(node) else _pi(rc)


def x21_cot(node, rc):
    """X21: COT(x) is COS(x) / SIN(x) in binary64 on SQL Server 2022: ``COS(x) / SIN(x)`` on both targets; on PostgreSQL
    cot(0) is Infinity where SQL Server raises Msg 3623: ``CASE WHEN x = 0 THEN <error> ELSE COS(x) / SIN(x) END`` (a
    value that is new at each evaluation is R25: x is named twice)."""
    if made(node) or _volatile_refusal(node, rc, "COT"):
        return None
    x = node.this
    if rc.oracle:
        ratio = exp.Div(this=fn("COS", fn("TO_BINARY_DOUBLE", x.copy())), expression=fn("SIN", fn(
            "TO_BINARY_DOUBLE", x)))
        return as_operand(own(ratio, "X21", "float", strict=True), node)
    ratio = exp.Div(this=fn("COS", x.copy()), expression=fn("SIN", x))
    new = case([(compare(exp.EQ, paren(x.copy()), num(0)), _domain_fault(rc))], ratio)
    return own(new, "X21", "float", strict=True)


def x21_angle(node, rc):
    """X21: DEGREES(x) and RADIANS(x) (Oracle has none) multiply by one double, as SQL Server 2022 does: a float x
    ``x * <factor>``
    in binary double (PostgreSQL RADIANS is its own, the same product); an integer x returns its integer type:
    ``TRUNC(x * <factor>)`` with the range of that type (SQL Server: DEGREES(2147483647) is Msg 8115; PostgreSQL
    CAST AS the integer type, which also keeps an integer division after it: DEGREES(180) / 7 is 1473); a money x
    returns money (4 decimals: DEGREES($1) is 57.2958)."""
    if made(node):
        return None
    x = node.this
    dtype = sql_type(x)
    k = kind(dtype)
    factor = _float_factor(DEGREES_FACTOR if isinstance(node, exp.Degrees) else RADIANS_FACTOR, rc)
    if k not in ("int", "money", "decimal"):
        if rc.postgres and k == "float":
            if isinstance(node, exp.Radians):
                return None
            value = x
        else:
            value = to_double(x, "X21", rc)
        return as_operand(own(exp.Mul(this=paren(value), expression=factor), "X21", "float", strict=True), node)
    product = exp.Mul(this=to_double(x, "X21", rc), expression=factor)
    dtype = function_result_type(function_name(node), dtype)
    tsql = dtype.sql(dialect="tsql")
    if k in ("money", "decimal"):
        if k == "money" and _volatile_refusal(node, rc, function_name(node)):
            return None
        p, sc = (19, 4) if k == "money" else ps_of(dtype)
        value = float_to_decimal(product, p, sc, rc)
        return own(_smallmoney_guard(value, rc, T.MONEY) if k == "money" else value, "X21", tsql, strict=True)
    trunc = fn("TRUNC", product)
    if rc.oracle:
        low, high = INT_RANGES.get(dtype.this, INT_RANGES[T.INT])
        exact = case([(compare(exp.LT, fn("ABS", trunc.copy()), num(4503599627370496)),
                       exp.Cast(this=trunc.copy(), to=exp.DataType.build("NUMBER", dialect="oracle")))],
                     exact_integer_oracle(trunc.copy()))
        return own(overflow_case(trunc, low, high, rc, exact), "X21", tsql, strict=True)
    return own(exp.Cast(this=trunc, to=exp.DataType.build(POSTGRES_INT.get(dtype.this, "INT"), dialect="postgres")),
               "X21", tsql, strict=True)


def _volatile_refusal(node, rc, what):
    if any(_copy_counts(volatile_counts(node, rc), rc)):
        rc.refuse("R25", node=node, detail="%s of a value that is new at each evaluation" % what)
        return True
    return False


def x21_atan2(node, rc):
    """X21: ATN2(0,
    0) raises Msg 3623 (also with -0), where both targets return 0: ``CASE WHEN y = 0 AND x = 0 THEN <error> ELSE
    ATAN2(y, x) END`` (a value that is new at each evaluation is R25)."""
    if made(node) or node.this is None or node.expression is None:
        return None
    if _volatile_refusal(node, rc, "ATN2"):
        return None
    y, x = node.this, node.expression
    zero = exp.And(this=compare(exp.EQ, paren(y.copy()), num(0)), expression=compare(exp.EQ, paren(x.copy()), num(0)))
    new = case([(zero, _domain_fault(rc))], exp.Atan2(this=y, expression=x))
    return own(new, "X21", "float", strict=True)


def x21_sign(node, rc):
    """X21: SIGN of a BINARY_DOUBLE is
    the sign bit there (SIGN(0D) is 1), where SQL Server gives the float 0 (and -1.0, 1.0): ``CASE WHEN x > 0 THEN 1D
    WHEN x < 0 THEN -1D WHEN x = 0 THEN 0D END`` (a value that is new at each evaluation is R25)."""
    if made(node) or kind_of(node.this) != "float" or not _binary_double(node.this, rc):
        return None
    if _volatile_refusal(node, rc, "SIGN"):
        return None
    x = node.this
    new = case([(compare(exp.GT, paren(x.copy()), num(0)), exp.Var(this="1D")),
                (compare(exp.LT, paren(x.copy()), num(0)), exp.Var(this="-1D")),
                (compare(exp.EQ, paren(x.copy()), num(0)), exp.Var(this="0D"))])
    return own(new, "X21", "float", strict=True)


def x21_arc_domain(node, rc):
    """X21: ASIN and ACOS outside -1 .. 1 raise Msg 3623 on SQL
    Server, PostgreSQL raises "input is out of range" (an overflow class): ``CASE WHEN x < -1 OR x > 1 THEN <error>
    ELSE ASIN(x) END`` (a value that is new at each evaluation is R25). Oracle: ``x05_float_exit`` (NaN)."""
    if made(node) or node.this is None:
        return None
    if _volatile_refusal(node, rc, node.key.upper()):
        return None
    x = node.this
    outside = exp.Or(this=compare(exp.LT, paren(x.copy()), num(-1)), expression=compare(exp.GT, paren(x.copy()),
                                                                                         num(1)))
    new = case([(outside, _domain_fault(rc))], node.__class__(this=x))
    return own(new, "X21", "float", strict=True)


def x22_mod_zero(node, rc):
    """X22 (Oracle): ``a % b`` with b = 0 raises in SQL Server (Msg 8134) while Oracle MOD(a, 0) returns a:
    ``CASE WHEN b = 0 THEN a / 0 ELSE MOD(a, b) END`` (ORA-01476); no CASE for a non-zero literal b."""
    if made(node):
        return None
    a, b = node.this, node.expression
    value = number_value(b)
    if value is not None and value != 0:
        return None
    dtype = sql_type(node)
    division = exp.Div(this=paren(a.copy()), expression=num(0))
    new = case([(compare(exp.EQ, paren(b.copy()), num(0)), division)], fn("MOD", a, b))
    return own(new, "X22", dtype.sql(dialect="tsql") if dtype is not None else None, strict=True)


def x23_rand(node, rc):
    """X23: RAND() is one value per query in SQL Server: Oracle ``(SELECT DBMS_RANDOM.VALUE FROM dual)`` (W23),
    PostgreSQL ``(SELECT RANDOM())``. RAND(seed) is refused at P5 (R35)."""
    if made(node):
        return None
    if node.this is not None:
        rc.refuse("R35", node=node)
        return None
    if rc.oracle:
        rc.warn("W23", rule="X23")
        select = exp.Select(expressions=[exp.Var(this="DBMS_RANDOM.VALUE")])
        select.set("from_", exp.From(this=dual()))
    else:
        select = exp.Select(expressions=[fn("RANDOM")])
    return own(exp.Subquery(this=select), "X23", "float")


STDEV_DISTINCT_DETAIL = ("%s with DISTINCT: Oracle STDDEV_SAMP, STDDEV_POP, VAR_SAMP and VAR_POP take no DISTINCT "
                         "(ORA-30482), and PostgreSQL stddev_samp and var_samp of the distinct values differ from SQL "
                         "Server in the last digits (SQL Server reads each value as float in its own variance formula)")


def x25_stdev(node, rc):
    """X25: STDEV, STDEVP, VAR, VARP (SQLGlot maps STDEV to STDDEV: one row gives 0, SQL Server NULL):
    STDDEV_SAMP, STDDEV_POP, VAR_SAMP, VAR_POP. An aggregate inside PIVOT is left to Q18, which applies X25 to each
    cell of its CASE form. An integer, decimal or money argument is read as float
    (``to_double``). DISTINCT is R25 on both targets."""
    window = node if isinstance(node, exp.Window) else None
    target = node.this if window is not None else node
    if made(node) or made(target) or target.find_ancestor(exp.Pivot) is not None:
        return None
    name = "stdev" if isinstance(target, exp.Stddev) else target.meta_get("tsql") \
        if isinstance(target, exp.Anonymous) else None
    if name not in STDEV_NAMES and name != "stdev":
        return None
    args = [target.this] if isinstance(target, exp.Stddev) else list(target.expressions)
    if any(isinstance(arg, exp.Distinct) for arg in args):
        rc.refuse("R25", node=target, detail=STDEV_DISTINCT_DETAIL % name.upper())
        return None
    if len(args) == 1 and args[0] is not None and kind_of(_bare(args[0])) in ("int", "decimal", "money"):
        args = [to_double(args[0].copy(), "X25", rc)]
    outer = window if window is not None else target.parent \
        if isinstance(target.parent, exp.Window) and target.arg_key == "this" else None
    sums = _stdev_sums(name, args, outer, rc)
    if outer is not None and (window is None) == (sums is not None):
        return None
    return own(sums if sums is not None else fn(STDEV_NAMES.get(name, "STDDEV_SAMP"), *args), "X25", "float")


def _stdev_sums(name, args, window, rc):
    """SQL Server computes VAR and VARP of a
    float as ``(SUM(x * x) - SUM(x) * SUM(x) / COUNT(x)) / (COUNT(x) - 1)`` (``/ COUNT(x)``), 0 when the numerator
    is below 0, NULL for fewer than 2 (VARP: 1) values, and STDEV and STDEVP as their SQRT: measured on 9 value sets
    (36 aggregates), this formula gives the SQL Server bits on both targets (1E10 + 1, + 2, + 3 cancels to -65536,
    and SQL Server gives 0). Oracle STDDEV, VARIANCE, STDDEV_POP and VAR_POP of a BINARY_DOUBLE gave the SQL Server
    bits for all 36, so Oracle keeps them; the PostgreSQL STDDEV_SAMP and VAR_SAMP differed in the last bits for 27.
    PostgreSQL: the formula, for a float argument outside a window, without DISTINCT, whose value is not new at each
    evaluation (it is read three times). Its products and divisions have the underflow guard of
    PostgreSQL. In a window (``window``, the OVER node) each aggregate
    of the formula takes its OVER clause."""
    if not rc.postgres or len(args) != 1:
        return None
    x = args[0]
    if isinstance(x, exp.Distinct) or kind_of(_bare(x)) != "float" or any(_copy_counts(volatile_counts(x, rc), rc)):
        return None
    population = name in ("STDEVP", "VARP")
    count = in_window(exp.Count(this=x.copy()), window)
    total = in_window(exp.Sum(this=x.copy()), window)
    squares = in_window(exp.Sum(this=exp.Mul(this=paren(x.copy()), expression=paren(x.copy()))), window)
    numerator = exp.Sub(this=squares, expression=exp.Div(this=exp.Mul(this=total, expression=total.copy()),
                                                         expression=count.copy()))
    divisor = count.copy() if population else paren(exp.Sub(this=count.copy(), expression=num(1)))
    variance = case([(compare(exp.LT, paren(numerator.copy()), num(0)), num(0))],
                    exp.Div(this=paren(numerator), expression=divisor))
    if name in ("stdev", "STDEVP"):
        variance = fn("SQRT", variance)
    return pg_underflow_tree(case([(compare(exp.GT, count, num(0 if population else 1)), variance)]), rc)


def x26_approx_count_distinct(node, rc):
    """X26: APPROX_COUNT_DISTINCT(x) (SQLGlot writes APPROX_DISTINCT): Oracle ``APPROX_COUNT_DISTINCT(x)``,
    PostgreSQL ``COUNT(DISTINCT x)`` (exact)."""
    if made(node):
        return None
    if rc.oracle:
        return own(fn("APPROX_COUNT_DISTINCT", node.this), "X26", "bigint")
    return own(exp.Count(this=exp.Distinct(expressions=[node.this])), "X26", "bigint")


ISNUMERIC_NUMBER_KINDS = ("int", "bit", "decimal", "money", "float")
ISNUMERIC_ZERO_TYPES = (T.DATETIME, T.SMALLDATETIME, T.UUID)


def x28_isnumeric(node, rc):
    """X28: ISNUMERIC(x): the two SQL Server number forms as regular expressions (W11: currency symbols other than $
    are not modelled) for a text; '' and blanks are 0, and so is a plain number with a tab or a line break after it,
    where '$5' and '5,' are 1 (``ISNUMERIC_NO_MONEY``). A value of a number type is 1, and NULL 0 (PostgreSQL
    raised 'operator does not exist: double precision ~ unknown' on the expression): ``CASE WHEN x IS NULL THEN 0
    ELSE 1 END``; datetime, smalldatetime and uniqueidentifier are 0 (``CASE WHEN x IS NULL THEN 0 ELSE 0 END``,
    which still reads x); date, time, datetime2, datetimeoffset, sql_variant and xml raise Msg 8116 (R25); a binary
    value is the text of its bytes there (0x31 is 1, 0x41 0), which Oracle reads as hex digits and PostgreSQL not at
    all (R25). The kind is the one of the T-SQL type: a time value is a text literal on Oracle."""
    if made(node) or node.meta_get("tsql") != "ISNUMERIC" or len(node.expressions) != 1:
        return None
    value = node.expressions[0]
    k = kind(sql_type(value)) or kind_of(value)
    if k in ISNUMERIC_NUMBER_KINDS:
        return own(case([(is_null(value.copy()), num(0))], num(1)), "X28", "int")
    if k in ("date", "time", "uuid", "other"):
        dtype = sql_type(value)
        if dtype.this in ISNUMERIC_ZERO_TYPES:
            return own(case([(is_null(value.copy()), num(0))], num(0)), "X28", "int")
        binary = dtype.this in (T.BINARY, T.VARBINARY)
        rc.refuse("R25", node=node, detail="ISNUMERIC of a %s value %s" % (
            dtype.sql(dialect="tsql"), "reads the text of its bytes on SQL Server, which neither target writes"
            if binary else "raises Msg 8116 on SQL Server"))
        return None
    rc.warn("W11", rule="X28")
    number, money, no_money = (regex_match(value.copy(), form if rc.oracle else form.replace("[[:space:]]", r"\s"), rc)
                               for form in (ISNUMERIC_NUMBER, ISNUMERIC_MONEY, ISNUMERIC_NO_MONEY))
    test = exp.or_(number, exp.and_(money, exp.Not(this=no_money)))
    return own(case([(test, num(1))], num(0)), "X28", "int")
