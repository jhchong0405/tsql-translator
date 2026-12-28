import math
import re
from decimal import ROUND_HALF_UP, Context, Decimal, InvalidOperation, localcontext
from fractions import Fraction

from sqlglot import exp

from . import tsql_binding
from . import tsql_convert
from . import tsql_edges
from . import tsql_facts
from . import tsql_owner
from .tsql_base import (FLOAT_TYPES, INT_RANGES, INT_TYPES, MONEY_RANGES, NUMBER_KINDS, REFUSAL_VARIANTS, T, TEXT_TYPES,
                        UNICODE_TYPES, build_type, dtype_text, is_parser_text_cast, is_real, literal_text, set_type,
                        text_length, type_params, unparen)
from .tsql_date_text import literal_for, text_kind
from .tsql_date_values import (classify_cast, day_node, days_moment, grid_guard, overflow_moment, typed_day_null,
                               units_moment)
from .tsql_facts import DECIMAL_TEXT, FLOAT_TRY_TEXT, INTEGER_TEXT, MONEY_TRY_TEXT, TRY_CURRENCY, TRY_WHITE, _try_set
from .tsql_nodes import (BINARY_TYPES, DBL_MIN, FOLDED_TEXT, INT_RANK, MONEY_TRY_RANGE, MONEY_TYPES, POSTGRES_INT,
                         TSQL_INT, _num_text, bit_literal, case, cast_parts, cast_to, compare, dpipe, fn, int_value,
                         is_null, lit, made, not_null, null_constant, num, number_value, oracle_end, own, paren, placed,
                         regex_match, result_values, target_type, to_binary, typed_null, w01, wrap_in_place)
from .tsql_numbers import (GUID_RE, INT_TEXT_SIZE, MONEY_ZERO, NCHAR_LIMIT, UUID_PATTERN, Readers, _const_text,
                           _float_text_value, _money_text_value, _smallmoney_guard, binary_parts, bit_text_flag,
                           exact_float, float_to_decimal, lob_text, raise_overflow, raise_text, text_cut,
                           uuid_text_value, wide_decimal_operand)
from .tsql_outputs import _source_output_items
from .tsql_text import _oracle_char_assigned, _postgres_char_padded, blank_text, group_item_uses, to_text
from .tsql_types import (_write_function_type, bit_boolean, derived_column_type, is_clob, kind, kind_of, ps_of,
                         split_output_type, sql_type, value_size)
from .tsql_volatile import _copy_counts, _volatile_copied, once_value, volatile_counts


def _int_text_cast(s, int_kind, safe, rc):
    """X07 (CAST) and X08 (TRY_CAST) of a text expression to an integer type. The CAST form checks the range of the
    type too: an overflow raises, as the TRY form gives NULL there. On PostgreSQL each branch of a smallint has that
    type: a CASE with an int4 branch is int4, and the sum of two smallint values passed 32767 without an error."""
    cleaned = fn("REPLACE", s.copy(), lit(" "), lit(""))
    low, high = INT_RANGES[int_kind]
    pg_name = {T.BIGINT: "bigint", T.SMALLINT: "smallint", T.TINYINT: "smallint", T.UTINYINT: "smallint"}.get(
        int_kind, "integer")
    if rc.oracle:
        number = fn("TO_NUMBER", cleaned)
        no_digit = exp.Not(this=regex_match(s.copy(), "[0-9]", rc))
        if safe:
            inner = case([(no_digit, num(0)),
                          (exp.Between(this=number.copy(), low=num(low), high=num(high)), number)])
            return case([(exp.and_(is_null(fn("TRIM", s.copy())), not_null(s.copy())), num(0)),
                         (regex_match(s.copy(), INTEGER_TEXT, rc), inner)])
        inner = case([(no_digit, num(0)), (exp.Between(this=number.copy(), low=num(low), high=num(high)),
                                           number.copy())], raise_overflow(number, rc))
        return case([(regex_match(s.copy(), INTEGER_TEXT, rc), inner),
                     (not_null(s.copy()), raise_text(s.copy(), rc, "INTEGER"))])
    target = exp.DataType.build(POSTGRES_INT[int_kind], dialect="postgres")
    number = exp.Cast(this=cleaned, to=target)
    small = int_kind == T.SMALLINT
    zero = _typed_number(0, "smallint", rc) if small else num(0)
    if safe:
        valid = fn("pg_input_is_valid", cleaned.copy(), lit(pg_name))
        if int_kind in (T.TINYINT, T.UTINYINT):
            valid = exp.and_(valid, exp.Between(this=number.copy(), low=num(low), high=num(high)))
        return case([(regex_match(s.copy(), r"^ *[+-]? *$", rc), zero),
                     (exp.and_(regex_match(s.copy(), INTEGER_TEXT, rc), valid), number)])
    whens = [(exp.Not(this=regex_match(s.copy(), "[0-9]", rc)), zero)]
    if int_kind in (T.TINYINT, T.UTINYINT):
        whens.append((exp.Between(this=number.copy(), low=num(low), high=num(high)), number.copy()))
        inner = case(whens, raise_overflow(number, rc, "SMALLINT"))
    else:
        inner = case(whens, number)
    return case([(regex_match(s.copy(), INTEGER_TEXT, rc), inner),
                 (not_null(s.copy()), raise_text(s.copy(), rc, "SMALLINT" if small else "INTEGER"))])


def _decimal_text_cast(s, p, scale, rc, safe=True):
    """X08 TRY_CAST(text AS decimal(p,s)): DECIMAL_TEXT without its spaces, rounded to s, NULL
    over p - s integral digits; a blank text is NULL (only the integer types read it as 0). ``safe`` False: the CAST
    form: the text that DECIMAL_TEXT does not take raises, and the
    target CAST to (p,s) rounds half away from zero and raises its own overflow (Msg 8115 there)."""
    def cleaned():
        return fn("REPLACE", s.copy(), lit(" "), lit(""))
    if not safe:
        if rc.oracle:
            number = exp.Cast(this=fn("TO_NUMBER", cleaned()),
                              to=exp.DataType.build("NUMBER(%d, %d)" % (p, scale), dialect="oracle"))
        else:
            number = exp.Cast(this=cleaned(), to=exp.DataType.build("NUMERIC(%d, %d)" % (p, scale), dialect="postgres"))
        return case([(regex_match(s.copy(), DECIMAL_TEXT, rc), number),
                     (not_null(s.copy()), raise_text(s.copy(), rc, "NUMERIC"))])
    if rc.oracle:
        rounded = fn("ROUND", fn("TO_NUMBER", cleaned()), num(scale))
        inner = case([(compare(exp.LT, fn("ABS", rounded.copy()), exp.Literal.number("1E%d" % (p - scale))),
                       rounded)])
        return case([(regex_match(s.copy(), DECIMAL_TEXT, rc), inner)])
    type_text = "numeric(%d,%d)" % (p, scale)
    valid = fn("pg_input_is_valid", cleaned(), lit(type_text))
    number = exp.Cast(this=cleaned(), to=exp.DataType.build("NUMERIC(%d, %d)" % (p, scale), dialect="postgres"))
    return case([(exp.and_(regex_match(s.copy(), DECIMAL_TEXT, rc), valid), number)])


def _try_pattern(template, rc):
    """The pattern ``template`` (W: TRY_WHITE, C: TRY_CURRENCY inside its brackets) as a target text: PostgreSQL one
    literal of ARE escapes; Oracle literals joined with UNISTR (a VARCHAR2 literal of a WE8MSWIN1252 database cannot
    hold U+3000), an NVARCHAR2 pattern that ``_try_match`` compares with a source in the national character set."""
    sets = {"W": TRY_WHITE, "C": TRY_CURRENCY}
    if not rc.oracle:
        return lit(re.sub(r"\[([WC])\]", lambda m: "[%s]" % _try_set(sets[m.group(1)]), template))
    parts = []
    for i, piece in enumerate(re.split(r"\[([WC])\]", oracle_end(template))):
        if i % 2:
            parts.extend([lit("["), fn("UNISTR", lit(_try_set(sets[piece], oracle=True))), lit("]")])
        elif piece:
            parts.append(lit(piece))
    merged = []
    for part in parts:  # join the neighbouring plain literals
        if merged and isinstance(merged[-1], exp.Literal) and isinstance(part, exp.Literal):
            merged[-1] = lit(merged[-1].name + part.name)
        else:
            merged.append(part)
    return dpipe(merged)


def _try_match(value, template, rc):
    """``value`` matches the TRY pattern ``template`` (Oracle ``REGEXP_LIKE``, PostgreSQL ``~``).

    Oracle converts the pattern of REGEXP_LIKE to the data type of the
    source, so with a VARCHAR2 source the UNISTR sets of the pattern became the database character set (WE8MSWIN1252:
    U+20A7 is 'P', the unmapped currency and white characters are the replacement character), and '¿5' or 'P5' read
    as 5 where SQL Server raises Msg 235 or 8114 (or gives NULL). The source is compared in the national character
    set: ``REGEXP_LIKE(TO_NCHAR(value), ..)``, ``TO_NCLOB`` for a max or text type and for a declared length above
    ``NCHAR_LIMIT`` (an NVARCHAR2 of STANDARD holds 2000 characters; a WE8MSWIN1252 text converts to AL16UTF16 without
    loss, so those characters stay themselves and do not match). Every source is converted: a catalogue gives
    nvarchar to VARCHAR2 columns too, and the conversion of an NVARCHAR2 value changes nothing."""
    pattern = _try_pattern(template, rc)
    if rc.oracle:
        dtype = sql_type(value)
        length = text_length(dtype) if dtype is not None else None
        wide = dtype is not None and (dtype.this == T.TEXT or length == "max"
                                      or (isinstance(length, int) and length > NCHAR_LIMIT))
        return fn("REGEXP_LIKE", fn("TO_NCLOB" if wide else "TO_NCHAR", value), pattern)
    node = exp.RegexpLike(this=value, expression=pattern)
    node.meta["tsql_raw"] = True
    node.meta["tsql_made"] = "cmp"
    return node


def _float_text_cast(s, real, rc, safe=True):
    """X08 TRY_CAST(text AS float | real) of a column: FLOAT_TRY_TEXT; blanks are 0; a float overflow is NULL and a
    float below DBL_MIN is 0 (a real keeps its subnormal values). Oracle: TO_BINARY_DOUBLE / TO_BINARY_FLOAT of the
    text without its white space and with e for d, NULL when it is infinite; PostgreSQL: the CAST when
    pg_input_is_valid, else 0 for a value below 1 (an underflow) and NULL for an overflow. ``safe`` False: the CAST
    form: every NULL exit raises (a text that FLOAT_TRY_TEXT does not take: raise_text; an overflow: raise_overflow)."""
    lead = _try_pattern(r"^[W]+", rc)
    stripped = fn("REGEXP_REPLACE", s.copy(), lead, lit(""))

    def cleaned():
        return fn("TRANSLATE", stripped.copy(), lit("dD"), lit("ee"))
    blank = regex_match(s.copy(), r"^ *$", rc)
    tsql = "real" if real else "float"
    pg_type = "REAL" if real else "DOUBLE PRECISION"
    if rc.oracle:
        def number():  # typed: M08 refuses a comparison of a write whose operands have no type (R19)
            return own(to_binary(cleaned(), rc, real), "X08", tsql)
        whens = [(exp.Is(this=number(), expression=exp.Var(this="INFINITE")),
                  exp.Null() if safe else raise_overflow(number(), rc))]
        if not real:
            whens.append((compare(exp.LT, own(fn("ABS", number()), "X08", tsql),
                                  own(to_binary(lit(DBL_MIN), rc), "X08", tsql)), num(0)))
        inner = case(whens, number())
    else:
        def number():
            return to_binary(cleaned(), rc, real)
        value = number()
        if not real:
            value = case([(compare(exp.LT, fn("ABS", number()), to_binary(num(DBL_MIN), rc)), num(0))], number())
        numeric = exp.Cast(this=cleaned(), to=exp.DataType.build("NUMERIC", dialect="postgres"))
        overflow = None if safe else raise_overflow(numeric.copy(), rc, pg_type)
        inner = case([(fn("pg_input_is_valid", cleaned(), lit("real" if real else "double precision")), value),
                      (fn("pg_input_is_valid", cleaned(), lit("numeric")),
                       case([(compare(exp.LT, fn("ABS", numeric), num(1)), num(0))], overflow)),
                      (regex_match(cleaned(), "[eE]-", rc), num(0))],
                     None if safe else raise_text(s.copy(), rc, pg_type))
    whens = [(blank, num(0)), (_try_match(s.copy(), FLOAT_TRY_TEXT, rc), inner)]
    if not safe:
        whens.append((not_null(s.copy()), raise_text(s.copy(), rc, "INTEGER" if rc.oracle else pg_type)))
    return case(whens)


def _money_text_cast(s, to, rc, safe=True):
    """X08 TRY_CAST(text AS money | smallmoney) of a column: MONEY_TRY_TEXT; the digits, the point and the sign
    of the text as a number, rounded half away from zero to 4 decimals; NULL outside the range; 0.0000 without a digit.
    ``safe`` False: the CAST form: a text
    that MONEY_TRY_TEXT does not take raises, and so does a value outside the range."""
    tsql, low, high = MONEY_TRY_RANGE[to]
    half = Decimal("0.00005")

    def number():
        if rc.oracle:
            return own(fn("TO_NUMBER", fn("REGEXP_REPLACE", s.copy(), lit("[^0-9.-]"), lit(""))), "X08",
                       "decimal(38,10)")
        return own(exp.Cast(this=fn("REGEXP_REPLACE", s.copy(), lit("[^0-9.-]"), lit(""), lit("g")),
                            to=exp.DataType.build("NUMERIC", dialect="postgres")), "X08", "decimal(38,10)")
    in_range = exp.and_(compare(exp.GT, number(), num(low - half)), compare(exp.LT, number(), num(high + half)))
    overflow = None if safe else raise_overflow(number(), rc, "NUMERIC")
    digits = case([(regex_match(s.copy(), "[0-9]", rc), case([(in_range, cast_to(number(), tsql, rc))], overflow))],
                  num(MONEY_ZERO))
    whens = [(_try_match(s.copy(), MONEY_TRY_TEXT, rc), digits)]
    if not safe:
        whens.append((not_null(s.copy()), raise_text(s.copy(), rc, "NUMERIC")))
    return case(whens)


# -- the target finalizer -----------------------------------

FINAL_NUMBERS = ("tinyint", "smallint", "int", "bigint", "decimal", "money", "smallmoney", "bit", "real", "float")
FINAL_DAYS = ("datetime", "smalldatetime")
FINAL_TEXTS = ("char", "nchar", "varchar", "nvarchar")
FINAL_TARGETS = FINAL_NUMBERS + FINAL_DAYS + FINAL_TEXTS + ("uniqueidentifier",)
FINAL_NAMES = {T.TINYINT: "tinyint", T.UTINYINT: "tinyint", T.SMALLINT: "smallint", T.INT: "int", T.BIGINT: "bigint",
               T.DECIMAL: "decimal", T.MONEY: "money", T.SMALLMONEY: "smallmoney", T.BIT: "bit", T.BOOLEAN: "bit",
               T.DOUBLE: "float", T.DATETIME: "datetime", T.SMALLDATETIME: "smalldatetime", T.CHAR: "char",
               T.NCHAR: "nchar", T.VARCHAR: "varchar", T.NVARCHAR: "nvarchar", T.TEXT: "varchar",
               T.UUID: "uniqueidentifier", T.DATE: "date", T.DATETIME2: "datetime2", T.TIMESTAMP: "datetime2",
               T.TIMESTAMPTZ: "datetimeoffset", T.TIME: "time"}
FINAL_PG_TYPES = {"tinyint": "SMALLINT", "smallint": "SMALLINT", "int": "INTEGER", "bigint": "BIGINT",
                  "decimal": "NUMERIC", "money": "NUMERIC", "smallmoney": "NUMERIC", "real": "REAL",
                  "float": "DOUBLE PRECISION"}
REAL_OVERFLOW = "3.4028235677973366E38"
REAL_UNDERFLOW = "7.006492321624085E-46"
DAY_FLOAT_TINY = "1.4901161193847656E-8"
DAY_FLOAT_BIG = 4194304
DAY_DECIMAL_DIGITS = 34
FINAL_TEXT_FAMILIES = {"int": "int", "decimal": "decimal", "money": "money", "float": "float", "bit": "bit",
                       "text": "text", "date": "datetime", "uuid": "uniqueidentifier"}


def final_name(dtype):
    """The finalizer name of a T-SQL type (``FINAL_TARGETS``, or a date family: date, datetime2, datetimeoffset,
    time): real for a float of at most 24 bits; None for another type."""
    if dtype is None:
        return None
    if dtype.this == T.FLOAT:
        return "real" if is_real(dtype) else "float"
    return FINAL_NAMES.get(dtype.this)


def final_family(dtype):
    """The source family of the facts (``tsql_facts``) of a T-SQL type: int (tinyint, smallint, int), bigint,
    decimal, money, smallmoney, float, real, bit, text, uniqueidentifier, or a date family; None when unknown."""
    name = final_name(dtype)
    if name in ("tinyint", "smallint"):
        return "int"
    if name in FINAL_TEXTS:
        return "text"
    return name


def final_target(to):
    """The facts target text of a target type (``tsql_facts.final``, ``tsql_facts.text_final``): "tinyint",
    "decimal(18,0)" (a decimal without a precision), "money", "real", "datetime", "char(30)" (a text type without a
    length); None for a type outside ``FINAL_TARGETS``."""
    name = final_name(to)
    if name not in FINAL_TARGETS:
        return None
    if name == "decimal":
        p, scale = ps_of(to) or (18, 0)
        return "decimal(%d,%d)" % (p, scale)
    if name in FINAL_TEXTS:
        length = text_length(to)
        return "%s(%s)" % (name, 30 if length is None else length)
    return name


def finalize(value, to, rc, safe=False, family=None, text=None, kind_text=None, checked=False, node=None,
             rounded=None, rule="X05", fold=True):
    """The target finalizer of the T-SQL translator: every
    conversion owner of a listed target type (``FINAL_TARGETS``: tinyint, smallint, int, bigint, decimal(p,s),
    money, smallmoney, bit, real, float, datetime, smalldatetime, char(n), nchar(n), varchar(n), nvarchar(n),
    uniqueidentifier) builds the rounding and the range guard of its result here, from the facts of
    ``tsql_facts`` (``final``: the rounding, its step, the range, the error of each side, "round, then check";
    ``grid_bounds``; ``text_final``; ``UUID_TEXT``). ``value`` is the source value, ``to`` the target type,
    ``family`` the facts family of the source (``final_family`` of its type by default); ``safe`` is TRY_CAST and
    TRY_CONVERT: NULL where SQL Server raises; ``node`` the cast (the position of a refusal); ``rule`` the rule id
    of a folded text constant; ``fold`` False for the value of a variable (``tsql_v01_value``: V01 converted it
    already, and its node keeps the type of the variable), which takes the run-time path. The result is the lowered
    node, or None when the target CAST of the cast node is final (a decimal target of an exact source: the target
    CAST rounds half away from zero at the scale and raises its overflow, as SQL Server).

    * A number target of a number family (``_final_number``): a literal folds through ``tsql_facts.source_value``
      and ``tsql_facts.convert`` (a float literal is its binary64 value: CAST(1.00105E0 AS smallmoney) is 1.0010); a
      value out of the range raises at run time (``raise_overflow``) or is NULL (TRY). A run-time value is rounded
      as the plan says (TRUNC, the exact binary round of a float, the target CAST) and checked against the range of
      the plan (``checked``: a V01 range guard checked it already).
    * datetime and smalldatetime of a number family (``_final_days``, the run time of D21): the day number rounded
      half away from zero to a whole tick of 1/300 s or a whole minute in exact NUMERIC / NUMBER integers, the range
      check on that count (Msg 8115), then the datetime of the count.
    * A text target (``_final_text``): ``text`` is the SQL Server text of the value of the kind ``kind_text``
      (``to_text``); a text longer than n is cut, '*' or the error of the facts (TRY: NULL); char(n) and nchar(n)
      pad to n (money right-justified).
    * uniqueidentifier (``_final_uuid``): the uniqueidentifier that SQL Server reads from a text literal (the guid
      of its first 36 characters, or in braces; the rest is ignored), or None when it is no guid.
    * datetime and smalldatetime of a date or text family (D14, D17, D22: ``tsql_date_values.grid_guard``): the range of
      the facts around ``rounded`` (the grid rounding of the D rule): the pieces of a CASE; for a text (D17) the
      condition of its window.
    * An int or decimal target of a constant text ``text`` (X07, X08, the text path of x00_decimal_cast;
      ``_final_text_number``): the value of the SQL Server text grammar in the range of the facts model, NULL (TRY)
      or the refusal with the SQL Server message outside it, None for a text that is not of the grammar (the owner
      raises or gives NULL as before)."""
    name = final_name(to)
    family = family or final_family(sql_type(value) if value is not None else None)
    if name in FINAL_TEXTS:
        return _final_text(text, kind_text, sql_type(value) if value is not None else None, to, rc, safe)
    if name == "uniqueidentifier":
        return _final_uuid(text)
    if name in FINAL_DAYS and family not in tsql_facts.NUMBER_FAMILIES:
        return grid_guard(value, name, family, rc, safe, rounded)
    if name in FINAL_DAYS:
        return _final_days(value, to, name, family, rc, safe, node)
    if name in FINAL_NUMBERS and family == "text":
        return _final_text_number(to, name, text, rc, safe, node, rule)
    if name in FINAL_NUMBERS:
        return _final_number(value, to, name, family, rc, safe, checked, node, fold)
    return None


def _final_plan(to, family):
    target = final_target(to)
    return tsql_facts.final(target, family) if target is not None and family is not None else None


def _final_source(value, family):
    """The exact SQL Server value of a number literal ``value`` of ``family`` (``tsql_facts.source_value``: a float
    literal is its binary64 value, a decimal literal its digits), or None for a value that is no literal."""
    text = _num_text(value)
    if text is None or family not in tsql_facts.NUMBER_FAMILIES:
        return None
    parts = ps_of(sql_type(value)) or (None, None)
    exact = tsql_facts.source_value(family, text, parts[0], parts[1])
    return None if isinstance(exact, tsql_facts.Raise) else exact


def _final_decimal_text(exact):
    """The decimal text of an exact Fraction whose denominator divides a power of ten."""
    sign = "-" if exact < 0 else ""
    exact = abs(exact)
    digits = 0
    while (exact * 10 ** digits).denominator != 1:
        digits += 1
    whole = exact * 10 ** digits
    text = str(whole.numerator).rjust(digits + 1, "0")
    return sign + (text[:-digits] + "." + text[-digits:] if digits else text)


def _final_raise(text, name, tsql, plan, rc, safe, node):
    """The result of a literal whose conversion SQL Server raises: NULL (TRY), the refusal of a money or smallmoney
    target, else the overflow at run time (SQL
    Server raises it when the value is read)."""
    if safe:
        return typed_null(rc, tsql)
    if name in ("money", "smallmoney"):
        rc.refuse("R25", node=node, detail="CAST(%s AS %s): SQL Server raises Msg %s there (arithmetic overflow "
                  "converting to %s)" % (text, tsql, plan.msg_high or 8115, tsql))
        return None
    return own(raise_overflow(num(text), rc, FINAL_PG_TYPES.get(name, "NUMERIC")), "X05", tsql, strict=True)


def _final_fold(value, to, name, tsql, family, plan, rc, safe, node):
    """The result of a number literal ``value`` (``_final_source``) converted as ``plan`` says
    (``tsql_facts.convert``): ``_final_raise`` outside the range; inside it the target form of the literal where the
    target computes the value of the plan from its text (TRUNC and the CAST of an int type, the CAST of an exact
    literal to decimal or money), else the literal of the planned value; None for a value that is no
    literal; a float or a real literal into an int type is the integer of the plan (Oracle converts a BINARY_DOUBLE to
    NUMBER at 17 significant digits: CAST(TRUNC(9223372036854774784E0D) AS NUMBER(19)) is 9223372036854774800)."""
    exact = _final_source(value, family)
    if exact is None:
        return None
    result = tsql_facts.convert(final_target(to), family, exact)
    text = _num_text(value)
    if isinstance(result, tsql_facts.Raise):
        return _final_raise(text, name, tsql, plan, rc, safe, node)
    if name == "bit":
        return own(bit_literal(result != 0, rc), "X17", "bit")
    if name in ("real", "float"):
        parsed = Fraction(Decimal(text))
        if family in ("float", "real"):
            parsed = tsql_facts.binary64(parsed)
        if family == "real":
            parsed = tsql_facts.binary32(parsed)
        if (tsql_facts.binary32(parsed) if name == "real" else tsql_facts.binary64(parsed)) == result \
                and not (result == 0 and parsed != 0):
            return None
        return num(_final_binary_text(result, name == "real"))
    if name in ("decimal", "money", "smallmoney"):
        shown = num(_final_decimal_text(result)) if family in ("float", "real") else value
        return own(cast_to(shown, tsql, rc), "X05", tsql, strict=True)
    if family in ("float", "real") and result.denominator == 1:
        return own(cast_to(num(str(result.numerator)), tsql, rc), "X05", tsql, strict=not safe)
    if plan.rounding == "truncate" and not re.fullmatch(r"-?\d+", text or ""):
        value = fn("TRUNC", value)
    return own(cast_to(value, tsql, rc), "X05", tsql, strict=not safe)


def _final_binary_text(value, real):
    """The shortest decimal text of the binary32 (``real``) or binary64 value ``value`` (a Fraction) that a correctly
    rounded parse to that format gives back."""
    import struct
    number = float(value)
    if not real:
        return repr(number).replace("e", "E")
    for digits in range(1, 10):
        text = "%.*E" % (digits - 1, number)
        if struct.unpack("f", struct.pack("f", float(text)))[0] == number:
            return text
    return "%.9E" % number


def _final_number(value, to, name, family, rc, safe, checked, node=None, fold=True):
    """A number target of a number family (``finalize``): the literal fold (``_final_fold``), then the run-time
    rounding and range guard of the plan for each target class; None when the plan is unknown (a value of unknown
    type keeps the base path of its owner) or the target CAST is final."""
    plan = _final_plan(to, family)
    if plan is None:
        return None
    tsql = final_target(to) if name not in FINAL_NUMBERS[:4] else name
    folded = _final_fold(value, to, name, tsql, family, plan, rc, safe, node) if fold else None
    if folded is not None:
        return folded
    if name in FINAL_NUMBERS[:4]:
        return _final_int(value, to, plan, family, rc, safe, checked)
    if name == "decimal":
        return _final_decimal(value, to, plan, family, rc, safe)
    if name in ("money", "smallmoney"):
        return _final_money(value, to, plan, family, rc, safe)
    if name == "bit":
        return own(bit_of_number(value, rc), "X17", "bit", strict=True)
    return _final_binary(value, name, family, rc, safe)


def _final_bounds(plan):
    return int(plan.low), int(plan.high)


def _final_int(value, to, plan, family, rc, safe, checked):
    """An int target (X05): TRUNC of a decimal or a float ("truncate"; an integer literal of a decimal type has
    nothing to truncate), the CAST, and the range of the plan for a source whose range is wider. A calculation of
    RAND() that stays in the range (``_random_range``) is the CAST alone, which names the random value one time."""
    tsql = TSQL_INT[to.this]
    source = value
    if plan.rounding == "truncate" and not re.fullmatch(r"-?\d+", _num_text(value) or ""):
        value = fn("TRUNC", value)
    low, high = _final_bounds(plan)
    span = _random_range(source)
    if span is not None and max(low, -BINARY_EXACT) <= span[0] and span[1] <= min(high, BINARY_EXACT) \
            and any(map(_random_fraction, source.walk())):
        return own(cast_to(value, tsql, rc), "X05", tsql, strict=True)
    if safe:
        return own(_int_try_guard(source, value, to, rc, low, high), "X05", tsql, strict=False)
    if checked:
        return own(_int_cast(source, value, to, rc), "X05", tsql, strict=True)
    return own(_int_range_guard(_int_cast(source, value, to, rc), source, to, rc, value, low, high), "X05", tsql,
               strict=True)


BINARY_SPLIT = 4294967296
BINARY_EXACT = 2 ** 53


def _random_fraction(node):
    return isinstance(node, exp.Rand) and node.this is None or node.meta_get("tsql_made") == "X23"


def _random_range(node):
    """The lowest and the highest value of a calculation of RAND() and number literals, else None. The operands and the
    value of each float step are rounded to binary64, which keeps the order of two values: 1E17 + RAND() * 255 - 1E17
    reaches 256; an int or decimal step is exact."""
    span = _calculated_range(node)
    return span if span is None or _exact_step(node) else tuple(map(tsql_facts.binary64, span))


def _exact_step(node):
    return kind_of(node) in ("int", "decimal", "money", "bit")


def _calculated_range(node):
    if isinstance(node, exp.Paren):
        return _random_range(node.this)
    if _random_fraction(node):
        return Fraction(0), Fraction(1)
    number = number_value(node)
    if number is not None:
        return Fraction(number), Fraction(number)
    if isinstance(node, (exp.Neg, exp.Floor, exp.Ceil)):
        inner = _random_range(node.this)
        if inner is None:
            return None
        low, high = inner
        if isinstance(node, exp.Neg):
            return -high, -low
        rounded = math.floor if isinstance(node, exp.Floor) else math.ceil
        return Fraction(rounded(low)), Fraction(rounded(high))
    if not isinstance(node, (exp.Add, exp.Sub, exp.Mul)):
        return None
    left, right = _random_range(node.this), _random_range(node.expression)
    if left is None or right is None:
        return None
    if not _exact_step(node):
        left, right = (tuple(map(tsql_facts.binary64, span)) for span in (left, right))
    if isinstance(node, exp.Mul):
        ends = [a * b for a in left for b in right]
        return min(ends), max(ends)
    if isinstance(node, exp.Sub):
        right = -right[1], -right[0]
    return left[0] + right[0], left[1] + right[1]


def _int_cast(source, value, to, rc):
    """The CAST of the integral value ``value`` (the TRUNC of ``source``) to the int type ``to``. Oracle converts a
    BINARY_FLOAT to NUMBER at 9 significant digits and a BINARY_DOUBLE at 17 (measured, Oracle 19c:
    CAST(TRUNC(TO_BINARY_FLOAT(-2147483648)) AS NUMBER(10)) is -2147483650, CAST(TO_BINARY_DOUBLE(9223372036854774784)
    AS NUMBER(19)) is 9223372036854774800; SQL Server gives -2147483648 and 9223372036854774784): a real is read as
    its BINARY_DOUBLE (exact), and a bigint target takes the value in two exact halves, ``CAST(TRUNC(v / 2^32) AS
    NUMBER(10)) * 2^32 + CAST(v - TRUNC(v / 2^32) * 2^32 AS NUMBER(10))`` (every part an exact binary64 integer)."""
    tsql = TSQL_INT[to.this]
    if not rc.oracle or kind(sql_type(source)) != "float":
        return cast_to(value, tsql, rc)
    if is_real(sql_type(source)):
        value = fn("TO_BINARY_DOUBLE", value)
    if to.this != T.BIGINT:
        return cast_to(value, tsql, rc)
    high = fn("TRUNC", exp.Div(this=value.copy(), expression=num(BINARY_SPLIT)))
    low = exp.Sub(this=value.copy(), expression=exp.Mul(this=high.copy(), expression=num(BINARY_SPLIT)))
    return cast_to(exp.Add(this=exp.Mul(this=cast_to(high, "int", rc), expression=num(BINARY_SPLIT)),
                           expression=cast_to(low, "int", rc)), tsql, rc)


def _int_range_test(source, checked, low, high):
    """The test that the integral value ``checked`` is in ``low`` .. ``high``: ``BETWEEN`` for an exact source; for a
    float or real source ``checked >= low AND checked < high + 1``."""
    if kind(sql_type(source)) != "float":
        return exp.Between(this=checked.copy(), low=num(low), high=num(high))
    return exp.and_(exp.GTE(this=checked.copy(), expression=num(low)),
                    exp.LT(this=checked.copy(), expression=num(high + 1)))


def _final_decimal(value, to, plan, family, rc, safe):
    """decimal(p,s) (X05): a float or a real rounds its exact binary value half away from zero at s
    (``float_to_decimal``; the targets CAST a 15-17 digit text), an exact source is the target CAST (it rounds half
    away from zero and raises its overflow, as SQL Server); TRY: NULL over the range of the plan
    (``_decimal_try``)."""
    p, scale = ps_of(to)
    tsql = "decimal(%d,%d)" % (p, scale)
    binary = family in ("float", "real") and not exact_float(value, rc)
    if safe:
        return own(_decimal_try(value, p, scale, rc, plan), "X05", tsql, strict=False)
    if binary:
        return own(float_to_decimal(value, p, scale, rc), "X05", tsql, strict=True)
    return None


MONEY_RANGE_DIGITS = 16


def _final_money(value, to, plan, family, rc, safe):
    """money and smallmoney (X05): a float or a real rounds its exact binary value at 4 decimals, an exact source is
    the CAST (half away from zero); the range of the plan for a source whose range is wider (Msg 8115, 232 or 220
    there; TRY: NULL)."""
    tsql = "money" if to.this == T.MONEY else "smallmoney"
    low, high = (Decimal(plan.low.numerator) / plan.low.denominator, Decimal(plan.high.numerator)
                 / plan.high.denominator)
    vtype = sql_type(value)
    if vtype is None or _money_fits(vtype, to.this):
        return own(cast_to(value, tsql, rc), "X05", tsql, strict=True)
    p = 19 if to.this == T.MONEY else 10
    binary = family in ("float", "real") and not exact_float(value, rc)
    rounded = float_to_decimal(value, p, 4, rc) if binary else cast_to(value, tsql, rc)
    if safe:
        pre = float_to_decimal(value.copy(), 38, 4, rc) if binary else fn("ROUND", value.copy(), num(4))
        inner = case([(exp.Between(this=pre, low=num(low), high=num(high)), rounded)])
        if binary:
            inner = _binary_range_first(value, MONEY_RANGE_DIGITS, inner, rc)
        return own(inner, "X05", tsql, strict=False)
    return own(_smallmoney_guard(rounded, rc, to.this, low, high), "X05", tsql, strict=True)


def _final_binary(value, name, family, rc, safe):
    """real and float (X05): the nearest binary value (TO_BINARY_FLOAT, TO_BINARY_DOUBLE, CAST AS REAL or DOUBLE
    PRECISION). A float into real raises Msg 232 from the binary64 midpoint above the largest real
    (``REAL_OVERFLOW``; Oracle gave Inf; TRY: NULL), and a float at or below 2^-150 is 0 (``REAL_UNDERFLOW``;
    PostgreSQL raised its underflow; SQL Server 2022 gives -0 for CAST(-1E-50 AS real))."""
    real = name == "real"
    new = to_binary(value, rc, real)
    if not real or family != "float" or exact_float(value, rc) or _num_text(value) is not None:
        return own(new, "X05", name, strict=True)
    whens = []
    if rc.postgres:
        zero = exp.Cast(this=exp.Mul(this=paren(value.copy()), expression=num(0)),
                        to=exp.DataType.build("REAL", dialect="postgres"))
        whens.append((compare(exp.LTE, fn("ABS", value.copy()), num(REAL_UNDERFLOW)), zero))
    whens.append((compare(exp.LT, fn("ABS", value.copy()), num(REAL_OVERFLOW)), new))
    default = None if safe else raise_overflow(value.copy(), rc, "REAL")
    return own(case(whens, default), "X05", name, strict=not safe)


def _final_days(value, to, name, family, rc, safe, node):
    """datetime and smalldatetime of a number family (D21; ``finalize``): a literal folds through the facts model
    (``tsql_date_text.literal_for`` of the rounded day number; SQL Server Msg 8115 outside the range: R50, TRY NULL). A
    run-time value: the whole units of the day number (``_final_units``: ticks of 1/300 s, minutes), rounded half
    away from zero (measured), checked against ``tsql_facts.grid_bounds`` (Msg 8115; TRY: NULL),
    then the datetime of the count (``tsql_date_values.units_moment``)."""
    plan = _final_plan(to, family)
    if plan is None:
        return None
    tsql = name
    exact = _final_source(value, family)
    if exact is not None:
        result = tsql_facts.convert(name, family, exact)
        if isinstance(result, tsql_facts.Raise):
            if safe:
                return typed_day_null(name, rc)
            rc.refuse("R50", node=node, message=REFUSAL_VARIANTS["R50_overflow"].format(type=name))
            return None
        return literal_for(days_moment(result, name), name, 3, rc)
    units, low, high = tsql_facts.grid_bounds(name)
    count = _final_units(value, family, units, rc, node, name)
    if count is None:
        return None
    whens = [(exp.Between(this=count.copy(), low=num(low), high=num(high)), units_moment(count, name, rc))]
    default = None if safe else overflow_moment(value.copy(), name, rc)
    return day_node(case(whens, default), tsql, rc)


def _constant_decimal(value, rc, depth=0):
    """The exact SQL Server value of the decimal constant ``value`` (a Fraction): a number literal, a CAST of one to
    decimal(p, s) that keeps its digits, or a column of a derived table whose output is such a constant; else None."""
    node = value
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Column):
        try:
            binding = tsql_binding.resolve(node, rc, keys=False)
        except Exception:
            return None
        if depth > 3 or binding is None or binding.kind != "derived" or binding.index is None \
                or not isinstance(binding.source, exp.Select):
            return None
        items = binding.source.expressions
        item = tsql_binding.item_at(items, binding.index, binding.columns or items)
        return None if item is None else _constant_decimal(item.unalias(), rc, depth + 1)
    if isinstance(node, exp.Cast) and not isinstance(node, exp.TryCast):
        parts = ps_of(node.to) if isinstance(node.to, exp.DataType) and node.to.this in (T.DECIMAL, T.BIGDECIMAL) \
            else None
        inner = _constant_decimal(node.this, rc, depth)
        if parts is None or inner is None or (inner * 10 ** parts[1]).denominator != 1 \
                or abs(inner) >= 10 ** (parts[0] - parts[1]):
            return None
        return inner
    text = _num_text(node)
    if text is None or "e" in text.lower():
        return None
    try:
        return Fraction(Decimal(text))
    except (InvalidOperation, ValueError):
        return None


def _final_units(value, family, units, rc, node, name=None):
    """The whole ``units`` of a day number (exact NUMERIC / NUMBER), rounded half away from zero (measured,
    also a tie): an integer family times ``units``; a decimal or money ROUND(x * units) (Oracle: the
    whole days and the fraction apart for a precision over ``DAY_DECIMAL_DIGITS``, so that each product is exact;
    a scale over it is refused, with the SQL Server message where the value is a constant that SQL Server rejects,
    ``_constant_decimal``: CAST(-0.99999999999999999999999999999999999999 AS
    decimal(38,38)) to smalldatetime raises Msg 8115); a float or real from its exact binary value
    (``_float_units``)."""
    vtype = sql_type(value)
    number = "NUMBER" if rc.oracle else "NUMERIC"
    if family in ("int", "bigint", "bit"):
        return exp.Mul(this=exp.Cast(this=value.copy(), to=exp.DataType.build(number, dialect=rc.target)),
                       expression=num(units))
    if family in ("float", "real") and not exact_float(value, rc):
        return _float_units(value, units, rc)
    parts = ps_of(vtype) or (38, 38)
    if rc.oracle and parts[0] > DAY_DECIMAL_DIGITS:
        if parts[1] > DAY_DECIMAL_DIGITS:
            constant = _constant_decimal(value, rc) if family == "decimal" and name else None
            if constant is not None and isinstance(tsql_facts.convert(name, family, constant), tsql_facts.Raise):
                rc.refuse("R50", node=node, message=REFUSAL_VARIANTS["R50_overflow"].format(type=name))
                return None
            rc.refuse("R25", node=node, detail="a decimal(%d,%d) day number on Oracle: its product with the units of "
                      "a day has more than 38 digits, so the 1/300 second grid of SQL Server is not exact there"
                      % parts)
            return None
        whole = fn("TRUNC", value.copy())
        rest = exp.Sub(this=paren(value.copy()), expression=fn("TRUNC", value.copy()))
        return exp.Add(this=exp.Mul(this=whole, expression=num(units)),
                       expression=fn("ROUND", exp.Mul(this=paren(rest), expression=num(units))))
    return fn("ROUND", exp.Mul(this=exp.Cast(this=value.copy(), to=exp.DataType.build(number, dialect=rc.target)),
                               expression=num(units)))


def _float_units(value, units, rc):
    """The whole ``units`` of the exact binary64 day number ``value``, rounded half away from zero, as an exact
    NUMERIC / NUMBER integer. ``x = m / 2^e`` with the 53-bit integer mantissa ``m`` (``exact_round``): PostgreSQL
    ``SIGN(x) * DIV(2 * m * units + 2^e, 2^(e + 1))`` in NUMERIC integers; Oracle ``SIGN(x) * ROUND(m * units /
    2^e)`` in NUMBER (the 38 digits of the quotient are exact enough: its fraction is a multiple of 2^-e). |x| below
    2^-26 (``DAY_FLOAT_TINY``) is 0 units; from 2^22 days (``DAY_FLOAT_BIG``) it is outside the range of both
    targets (a count past the bounds)."""
    if not rc.oracle:
        x = exp.Cast(this=value.copy(), to=exp.DataType.build("DOUBLE PRECISION", dialect="postgres"))
    elif final_name(sql_type(value)) == "float":
        x = value.copy()
    else:
        x = fn("TO_BINARY_DOUBLE", value.copy())
    sign, mantissa, power = binary_parts(x, rc.oracle)
    if rc.oracle:
        count = fn("ROUND", exp.Div(this=exp.Mul(this=mantissa(), expression=num(units)), expression=power()))
    else:
        twice = exp.Add(this=exp.Mul(this=num(2 * units), expression=mantissa()), expression=power())
        count = fn("DIV", twice, power(1))
    past = num(10 * (DAY_FLOAT_BIG * units))
    return case([(compare(exp.LT, fn("ABS", x.copy()), num(DAY_FLOAT_TINY)), num(0)),
                 (compare(exp.GTE, fn("ABS", x.copy()), num(DAY_FLOAT_BIG)), exp.Mul(this=sign(),
                                                                                     expression=past))],
                exp.Mul(this=sign(), expression=paren(count)))


def _final_text_number(to, name, text, rc, safe, node, rule):
    """A constant text into an int type or decimal(p,s) (``finalize``): the value of ``tsql_facts.read_number_text``
    (the integer or the decimal text grammar, then the range of ``tsql_facts.final``: SQL Server Msg 244 / 248 and
    8115 there: TRY NULL, else R25); a smallint or bigint is typed on PostgreSQL (``_typed_number``). None for
    another target or a text outside the grammar."""
    if text is None or name not in FINAL_NUMBERS[:4] + ("decimal",):
        return None
    target = final_target(to)
    tsql = name if name != "decimal" else target
    result = tsql_facts.read_number_text(text, target)
    if isinstance(result, tsql_facts.Raise):
        if result.msg == tsql_facts.TEXT_ERRORS[name]:
            return None
        message = "SQL Server raises Msg %s" % TEXT_NUMBER_FAULTS["decimal"] if name == "decimal" else \
            "SQL Server raises Msg 244 / 248 (the conversion of the varchar value overflowed the %s column)" % tsql
        if safe:
            return typed_null(rc, tsql)
        rc.refuse("R25", node=node, detail="CAST('%s' AS %s): %s" % (text[:40], tsql, message))
        return None
    if name == "decimal":
        with localcontext() as context:
            context.prec = 400
            shown = Decimal(_final_decimal_text(result)).quantize(Decimal(1).scaleb(-final_scale(to)))
        return own(_typed_number(shown, tsql, rc), rule, tsql)
    if rc.postgres and name in ("smallint", "bigint"):
        typed = own(_typed_number(int(result), tsql, rc), rule, tsql)
        typed.meta[FOLDED_TEXT] = True
        return typed
    return own(num(int(result)), rule, tsql)


def final_scale(to):
    """The scale of a decimal target type (0 without one)."""
    return (ps_of(to) or (18, 0))[1]


def _final_text(text, kind_text, value_type, to, rc, safe=False):
    """A text target (X09, X10, X12; ``finalize``): the SQL Server text ``text`` of a value of kind ``kind_text`` in
    the text type ``to`` (length n), by the plan of ``tsql_facts.text_final``: as it is when it fits, else cut,
    '*' or the error of the facts (TRY_CAST and TRY_CONVERT: NULL); char(n) and nchar(n) pad to n (money and
    smallmoney before the text). A type without a plan (a max type) keeps the text."""
    length = text_length(to)
    if not isinstance(length, int):
        return text
    family = final_family(value_type)
    if family not in tsql_facts.TEXT_FAMILIES:
        family = FINAL_TEXT_FAMILIES.get(kind_text, "text")
    plan = tsql_facts.text_final(final_target(to), family)
    if kind_text == "int":
        natural = INT_TEXT_SIZE.get(value_type.this if value_type is not None else None, 20)
    elif kind_text == "text":
        natural = value_size(text)
    elif kind_text == "uuid":
        natural = tsql_facts.UUID_TEXT
    else:
        natural = text_length(sql_type(text))
    how = plan.too_long if plan is not None else "cut"
    if isinstance(natural, int) and natural <= length:
        fitted = text
    elif how == "cut":
        fitted = text_cut(text, length, rc)
    elif how == "star":
        fitted = case([(compare(exp.GT, fn("LENGTH", text.copy()), num(length)), lit("*"))], text)
    elif safe:
        fitted = case([(compare(exp.LTE, fn("LENGTH", text.copy()), num(length)), text)])
    elif kind_text == "uuid" and isinstance(natural, int):
        fitted = raise_overflow(text, rc, "TEXT")
    else:
        fitted = case([(compare(exp.GT, fn("LENGTH", text.copy()), num(length)), raise_overflow(text.copy(), rc,
                                                                                               "TEXT"))], text)
    if plan is not None and plan.pad:
        if plan.right:
            fitted = fn("LPAD", fitted, num(length))
        fitted = cast_to(fitted, to, rc)
    return fitted


def _final_uuid(text):
    """The uniqueidentifier that SQL Server reads from the text ``text`` (``tsql_facts.UUID_TEXT``: the 8-4-4-4-12
    form of its first 36 characters, or that form in braces; every character after it is ignored), or None."""
    guid = uuid_text_value(text) if text is not None else None
    return guid if guid is not None and len(guid) == tsql_facts.UUID_TEXT else None


# -- X05, X07, X08, X09, X17: CAST / CONVERT ----------------------------------------------------------------------

def x05_cast_int(node, rc):
    """X05: CAST/CONVERT(non-integer AS int | bigint | smallint | tinyint) truncates in T-SQL: Oracle
    ``CAST(TRUNC(x) AS NUMBER(10))`` (19, 5, 3), PostgreSQL ``CAST(TRUNC(x) AS INT)`` (BIGINT, SMALLINT; TINYINT is
    SMALLINT). money rounds on all three (no TRUNC); text input is X07/X08. The CAST of a variable value of the core
    (``tsql_v01_value``: a bit variable is CAST(.. AS INT) on PostgreSQL) is its target form already and keeps its
    T-SQL type (X12 then reads ISNULL(@bit, -1) as a bit). The range of the int type is checked for every source
    whose range is wider, in reads and writes (``_int_range_guard``), and TRY_CAST / TRY_CONVERT of a number is NULL
    outside it (``_int_try_guard``; the targets returned the value or raised). The in-range CAST of a V01 range guard
    (``tsql_range_checked``: the guard checks the same range) gets no second guard.
    The target finalizer (``finalize``) folds a literal and builds the TRUNC and the range of
    a value of a known number family from the facts (``tsql_facts.final``); a value of unknown type (W19) keeps the
    base form (TRUNC of a number shape, the CAST)."""
    if made(node) or node.meta_get("tsql_v01_value"):
        return None
    value, to, safe, style = cast_parts(node)
    if to is None or to.this not in INT_TYPES or style is not None:
        return None
    k = kind_of(value)
    if k in ("text", "date", "time", "uuid", "other"):
        return None
    final = finalize(value, to, rc, safe=safe, checked=bool(node.meta_get("tsql_range_checked")), node=node)
    if final is not None:
        return final
    tsql = TSQL_INT[to.this]
    if k is None and numeric_shape(value) and not re.fullmatch(r"-?\d+", _num_text(value) or ""):
        value = fn("TRUNC", value)  # another value of unknown type (no catalogue: W19) can be text: no TRUNC
    return own(cast_to(value, tsql, rc), "X05", tsql, strict=not safe)


def _int_try_guard(source, value, to, rc, low, high):
    """TRY_CAST / TRY_CONVERT(number AS int type): NULL outside the range ``low`` ..
    ``high`` of ``to`` (the plan of the target finalizer, ``finalize``), as SQL Server gives it (TRY_CAST(300 AS
    tinyint) is NULL; the targets gave 300, or raised the overflow of a PostgreSQL INT). ``value`` is the source as
    the CAST reads it (TRUNC of a decimal or a float); a money value rounds half away from zero first. ``CASE WHEN v
    BETWEEN low AND high THEN CAST(v AS <type>) END``; the CAST alone for a type that fits or an unknown type (W19)
    (the finalizer folded a literal)."""
    tsql = TSQL_INT[to.this]
    vtype = sql_type(source)
    if vtype is None or kind(vtype) == "bit" or (kind(vtype) == "int" and INT_RANK[vtype.this] <= INT_RANK[to.this]):
        return cast_to(value, tsql, rc)
    if kind(vtype) == "money":
        value = fn("ROUND", value)
    return case([(_int_range_test(source, value, low, high), _int_cast(source, value.copy(), to, rc))])


def _int_range_guard(cast, source, to, rc, value, low, high):
    """The range ``low`` .. ``high`` of the int type ``to`` (the plan of the target finalizer, ``finalize``) for a
    value converted to it: SQL Server raises Msg 220 / 232 / 8115 outside it; Oracle
    NUMBER(3), NUMBER(5) and NUMBER(10) hold more, and PostgreSQL SMALLINT holds a tinyint over 255 (the write
    matrix: money 1234.5678 into tinyint, 3000000000 into int). ``CASE WHEN v BETWEEN low AND high THEN c ELSE
    <overflow of v> END``: ``v`` is the integral value that the CAST ``c`` reads (``value``: the TRUNC of a decimal or
    a float), else the CAST itself (money: the CAST rounds it first); the overflow of NULL is NULL, so a NULL
    needs no branch of its own. None for a
    value whose type fits (an int type of the same or a smaller range, a bit), a value of unknown type (no
    catalogue: W19 keeps the base form) (the finalizer folded a literal)."""
    vtype = sql_type(source)
    if vtype is None or kind(vtype) == "bit" or (kind(vtype) == "int" and INT_RANK[vtype.this] <= INT_RANK[to.this]):
        return cast
    if rc.postgres and to.this not in (T.TINYINT, T.UTINYINT) and kind(vtype) in ("int", "decimal", "float",
                                                                                   "money"):
        return cast  # PostgreSQL SMALLINT, INT and BIGINT raise their own overflow
    checked = value if value is not None and value is not source and kind(vtype) != "money" else cast
    return case([(_int_range_test(source, checked, low, high), cast)], raise_overflow(checked.copy(), rc))


NUMERIC_SHAPES = (exp.Div, exp.Mul, exp.Sub, exp.Mod, exp.Neg, exp.Avg, exp.Sum, exp.Round, exp.Abs, exp.Ceil,
                  exp.Floor, exp.Pow)


def numeric_shape(node):
    """True for an expression that is a number whatever the types of its operands (-, *, /, %, AVG, SUM, ROUND ..)."""
    while isinstance(node, exp.Paren):
        node = node.this
    return isinstance(node, NUMERIC_SHAPES)


def x07_cast_text_int(node, rc):
    """X07: CAST(text AS INT): ``' 42 '`` = 42, ``'- 7'`` = -7, ``''`` / ``' '`` / ``'-'`` = 0, ``'2.5'`` raises.
    A literal folds; a column: the integer regex guard of X08, a sign-only text 0
    : the range of the type too (``_int_text_cast``); a constant text (also CAST('256' AS varchar(3))) that is an
    integer outside the range is refused (R25: SQL Server raises Msg 244 / 248 there, and PostgreSQL would raise
    the folded constant at plan time, also where no row reads it). The constant goes through the target finalizer."""
    if made(node):
        return None
    value, to, safe, style = cast_parts(node)
    if safe or to is None or to.this not in INT_TYPES or style is not None or kind_of(value) != "text":
        return None
    return _text_to_number(value, to, rc, False, node, "X07")


def x08_try_cast(node, rc):
    """X08: TRY_CAST/TRY_CONVERT(text AS INT | BIGINT | SMALLINT | TINYINT | DECIMAL(p,s)) (Oracle DEFAULT NULL ON
    CONVERSION ERROR accepts '2.5' and '1e5': not enough); FLOAT | REAL | MONEY | SMALLMONEY (SQLGlot kept the
    PostgreSQL REAL and MONEY and the Oracle TRY_CAST; ``_float_text_cast``, ``_money_text_cast``). Literals fold;
    an int or decimal literal through the target finalizer."""
    if made(node):
        return None
    value, to, safe, style = cast_parts(node)
    if not safe or to is None or style is not None or kind_of(value) != "text":
        return None
    if final_name(to) not in TEXT_NUMBERS:
        return None
    return _text_to_number(value, to, rc, True, node, "X08")


TEXT_NUMBERS = FINAL_NUMBERS[:4] + ("decimal", "money", "smallmoney", "real", "float")
MONEY_TEXT_FAULT = "235 or 8115 there (the text is no %(type)s value, or it is outside the range)"
FLOAT_TEXT_FAULT = "8114 or an overflow there (error converting data type varchar to float)"
TEXT_NUMBER_FAULTS = {
    "decimal": "8114 or 8115 there (error converting data type varchar to numeric, or an overflow)",
    "money": MONEY_TEXT_FAULT, "smallmoney": MONEY_TEXT_FAULT, "real": FLOAT_TEXT_FAULT, "float": FLOAT_TEXT_FAULT}


def _blank_results(value, rc):
    pending = [value] if rc.oracle else []
    while pending:
        node = pending.pop()
        for result in result_values(node) if isinstance(node, (exp.Case, exp.If, exp.Coalesce)) else ():
            result = unparen(result) if result is not None else None
            if result is not None and literal_text(result) == "":
                result.set("this", " ")
            elif result is not None:
                pending.append(result)


def _text_to_number(value, to, rc, safe, node, rule):
    """The text ``value`` converted to the number type ``to`` (``TEXT_NUMBERS``), made by ``rule``: a constant text
    folds to its SQL Server value (``_fold_constant_number``); one that SQL Server does not convert is NULL (``safe``,
    TRY_CAST) or R25, and a constant that is no integer text raises at run time; another text gets the run-time cast
    of its type (``safe`` False: it raises where SQL Server raises)."""
    name = final_name(to)
    tsql = final_target(to) if name == "decimal" else name
    whole = name in FINAL_NUMBERS[:4]
    text = _const_text(value)
    if text is not None:
        folded = _fold_constant_number(text, value, to, name, tsql, rc, safe, node, rule)
        if folded is not None:
            return folded
        if safe:
            return typed_null(rc, tsql)
        if not whole:
            rc.refuse("R25", node=node, detail="CAST('%s' AS %s): SQL Server raises Msg %s" % (
                text[:40], tsql, TEXT_NUMBER_FAULTS[name] % {"type": tsql}))
            return None
    if not safe:
        w01(rc, rule)
    _blank_results(value, rc)
    if whole:
        new = _int_text_cast(value, to.this, safe, rc)
    elif name == "decimal":
        new = _decimal_text_cast(value, *ps_of(to), rc, safe=safe)
    elif name in ("money", "smallmoney"):
        new = _money_text_cast(value, to.this, rc, safe=safe)
    else:
        new = _float_text_cast(value, name == "real", rc, safe=safe)
    return own(new, rule, tsql, strict=not safe)


def _fold_constant_number(text, value, to, name, tsql, rc, safe, node, rule):
    if name in ("money", "smallmoney"):
        folded = _money_text_value(text, to.this)
        return own(num(folded), rule, tsql) if folded is not None else None
    if name not in ("real", "float"):
        return finalize(value, to, rc, safe=safe, family="text", text=text, node=node, rule=rule)
    state, cleaned = _float_text_value(text, name == "real")
    if state == "null":
        return None
    if safe and state == "zero":
        return own(num(0), rule, tsql)
    return own(to_binary(lit(cleaned or "0"), rc, name == "real"), rule, tsql, strict=None if safe else True)


def _text_target(to):
    """(T-SQL type text, length or "max") of a CAST to a text type (no length: 30, as SQL Server)."""
    if to.this == T.TEXT:
        return "ntext" if to.meta_get("tsql_national") else "text", "max"
    length = text_length(to)
    if length is None:
        length = 30
    name = {T.VARCHAR: "varchar", T.NVARCHAR: "nvarchar", T.CHAR: "char", T.NCHAR: "nchar"}[to.this]
    return "%s(%s)" % (name, length), length


def x09_cast_text(node, rc):
    """X09/X10: CAST/CONVERT to VARCHAR / NVARCHAR / CHAR without a style. No length means 30 (SQL Server cuts);
    MAX is ``TO_CLOB`` / ``TO_NCLOB`` on Oracle and TEXT on PostgreSQL. A non-text value gets the SQL Server text
    (X10; bit on PostgreSQL X16, uniqueidentifier upper case X24). An Oracle CLOB is S23. On PostgreSQL the cast of
    the conversion point (``tsql_cast_src`` "assign") of a char(n) or nchar(n) value into a varchar or nvarchar column
    is the padded text ``RPAD(CAST(x AS TEXT), n)`` with no cast to the column type: the assignment of bpchar drops
    the trailing blanks that SQL Server keeps, and PostgreSQL's own assignment then checks the length as SQL Server
    does (blanks over the length go, other characters raise)., the padding and
    the TRY NULL of a number, date or uniqueidentifier text come from the target finalizer (``finalize``,
    ``tsql_facts.text_final``): a uniqueidentifier in char(n) over 36 is padded, in a shorter text it raises Msg
    8170 / 8115 (TRY: NULL); an Oracle CLOB (a max text) into a text of length n is its first n characters
    (``DBMS_LOB.SUBSTR``; CAST of a CLOB raised ORA-25137), char(n) and nchar(n) padded."""
    if made(node) or is_parser_text_cast(node):
        return None
    value, to, safe, style = cast_parts(node)
    if to is None or to.this not in TEXT_TYPES or style is not None:
        return None
    tsql, length = _text_target(to)
    if rc.oracle and is_clob(value, rc) and not isinstance(length, int):
        return None
    if rc.oracle and (is_clob(value, rc) or _max_text(value)) and isinstance(length, int):
        part = own(lob_text(node, value, length), "S23", "nvarchar(%d)" % length)
        return own(finalize(value, build_type(tsql), rc, safe=safe, text=part, kind_text="text"), "X09", tsql,
                   strict=True)
    k = kind_of(value)
    explicit = text_length(to) is not None and to.this != T.TEXT
    if rc.postgres and k == "text" and node.meta_get("tsql_cast_src") == "assign" and to.this not in (T.CHAR, T.NCHAR):
        padded = _postgres_char_padded(value)
        if padded is not value:
            return padded
    if rc.oracle and k == "text" and node.meta_get("tsql_cast_src") == "assign" and to.this not in (T.CHAR, T.NCHAR):
        kept = _oracle_char_assigned(value, to)
        if kept is not None:
            return kept
    if k in ("text", "null") or k is None:
        if length == "max":
            if rc.oracle:
                new = fn("TO_NCLOB" if to.this in UNICODE_TYPES else "TO_CLOB", value)
            else:
                new = exp.Cast(this=value, to=exp.DataType.build("TEXT", dialect="postgres"))
        elif rc.postgres and explicit:
            return None
        else:
            new = cast_to(value, tsql, rc)
        return own(new, "X09", tsql, strict=True)
    if k == "uuid":
        text = fn("UPPER", value) if rc.oracle else fn("UPPER", cast_to(value, "varchar(36)", rc))
        target = build_type(tsql) if length != "max" else to
        return own(finalize(value, target, rc, safe=safe, text=text, kind_text="uuid"), "X24", tsql,
                   strict=not safe)
    if k in ("int", "bit", "decimal", "money", "float", "date"):
        dtype = sql_type(value)
        text = to_text(value, rc, dtype)  # the SQL Server text (X10), then the length (the target finalizer)
        if text is None:
            return None
        rule = "X16" if k == "bit" and rc.postgres else ("X09" if k in ("int", "bit") else "X10")
        target = build_type(tsql) if length != "max" else to
        return own(finalize(value, target, rc, safe=safe, text=text, kind_text=k), rule, tsql, strict=not safe)
    return None


def _uuid_null(rc):
    """The NULL of a uniqueidentifier: Oracle holds it as VARCHAR2(36) (CAST(NULL AS UUID) is ORA-00902)."""
    return own(typed_null(rc, "uniqueidentifier"), "X24")


def _null_without_recipe(node, to, rc):
    """A NULL constant converted to a type of no number, text or date family: the NULL of the target type of a
    uniqueidentifier or a binary type; an xml NULL stays on PostgreSQL, which has the type; every other type (image,
    sql_variant ..) has no target type (R25)."""
    if to.this == T.UUID:
        return _uuid_null(rc)
    if to.this in BINARY_TYPES:
        return own(typed_null(rc, to), "X24")
    if rc.oracle or to.this != T.XML:
        rc.refuse("R25", node=placed(node), detail="a NULL of the type %s: %s has no type for it" % (
            dtype_text(to), "Oracle" if rc.oracle else "PostgreSQL"))
    return None


def x24_cast_uuid(node, rc):
    """X24: CAST / CONVERT(text AS uniqueidentifier). Oracle (SQLGlot writes the type UUID: ORA-00902; the catalogue
    holds a uniqueidentifier as VARCHAR2(36)): a literal is checked now (SQL Server Msg 8169 for a text that is not a
    uniqueidentifier: R25) and written ``UPPER('<text>')``, typed uniqueidentifier (the SQL Server text is upper
    case); another text gets R25 (SQL Server checks it at run time). PostgreSQL: a literal is checked the same way and
    written ``CAST('<text>' AS UUID)``; another text is checked at
    run time against UUID_TEXT (``UUID_PATTERN``: 8-4-4-4-12, the braces, the blanks after it that SQL Server
    ignores) and raises outside it (22P02, the class of Msg 8169). TRY_CAST and TRY_CONVERT give NULL for a text
    outside it. SQL Server reads the guid at the start and ignores every character after it; a blank before it is not
    taken. A literal reads the
    uniqueidentifier of the target finalizer. A NULL constant to uniqueidentifier or to a type without a recipe of its
    own (varbinary): ``_null_without_recipe``."""
    if made(node):
        return None
    value, to, safe, style = cast_parts(node)
    if to is not None and null_constant(value) and kind(to) in ("uuid", "other"):
        return _null_without_recipe(node, to, rc)
    if to is None or to.this != T.UUID or kind_of(value) != "text":
        return None
    text = _const_text(value)
    if text is None and rc.postgres:
        def checked():
            return regex_match(value.copy(), UUID_PATTERN, rc)
        good = exp.Cast(this=fn("REGEXP_SUBSTR", value.copy(), lit(GUID_RE)),
                        to=exp.DataType.build("UUID", dialect="postgres"))
        if safe:
            return own(case([(checked(), good)]), "X24", "uniqueidentifier", strict=False)
        bad = exp.Cast(this=dpipe([lit("x"), value.copy()]), to=exp.DataType.build("UUID", dialect="postgres"))
        return own(case([(checked(), good), (not_null(value.copy()), bad)]), "X24", "uniqueidentifier", strict=True)
    clean = finalize(value, to, rc, safe=safe, text=text)
    if clean is None:
        if safe and text is not None:
            return _uuid_null(rc)
        rc.refuse("R25", node=node, detail="CAST(%s AS uniqueidentifier) on %s: SQL Server checks the text "
                  "(Msg 8169); write a uniqueidentifier literal" % (("'%s'" % text[:40]) if text is not None else
                                                                    "a text value",
                                                                    "Oracle" if rc.oracle else "PostgreSQL"))
        return None
    if rc.postgres:
        return own(exp.Cast(this=lit(clean), to=exp.DataType.build("UUID", dialect="postgres")), "X24",
                   "uniqueidentifier")
    return own(fn("UPPER", lit(clean.upper())), "X24", "uniqueidentifier")


def x17_cast_bit(node, rc):
    """X17: CAST/TRY_CAST(x AS BIT) (SQLGlot keeps BIT: ORA-00902, a PostgreSQL bit string). Numbers: n <> 0 is 1;
    text: 'TRUE' / 'FALSE' (any case, trimmed), an integer text is 1 when it has a digit 1-9; CAST raises for other
    text, TRY_CAST gives NULL. Literals fold; PostgreSQL returns booleans. A number goes through the target
    finalizer."""
    if made(node):
        return None
    value, to, safe, style = cast_parts(node)
    if to is None or to.this != T.BIT or style is not None:
        return None
    if null_constant(value):
        return typed_null(rc, "bit")
    number = number_value(value)
    if number is not None:
        return finalize(value, to, rc, safe=safe, family=final_family(sql_type(value)) or "decimal", node=node)
    text = literal_text(value)
    if text is not None:
        flag = bit_text_flag(text)
        if flag is not None:
            return own(bit_literal(flag, rc), "X17", "bit")
        if safe:
            return typed_null(rc, "bit")
    k = kind_of(value)
    if k == "bit":
        if rc.postgres and isinstance(value, exp.Column) and derived_column_type(value) is not None:
            # a bit of a derived source: a V01 bit value there is an INT on PostgreSQL, a column a boolean
            as_int = exp.Cast(this=value, to=exp.DataType.build("INT", dialect="postgres"))
            return own(exp.Paren(this=compare(exp.NEQ, as_int, num(0))), "X17", "bit")
        return value
    if k in NUMBER_KINDS:
        return finalize(value, to, rc, safe=safe, node=node)
    if k != "text":
        return None
    _blank_results(value, rc)
    return own(bit_of_text(value, safe, rc), "X17", "bit", strict=not safe)  # TRY: NULL for bad text


def bit_of_number(value, rc):
    """CAST(number AS bit): 1 for a value <> 0 (Oracle 1 / 0, PostgreSQL a boolean)."""
    nonzero = compare(exp.NEQ, paren(value.copy()), num(0))
    if rc.oracle:
        return case([(is_null(value.copy()), exp.Null()), (nonzero, num(1))], num(0))
    return exp.Paren(this=nonzero)


def bit_of_text(value, safe, rc):
    """CAST / TRY_CAST(text AS bit): 'TRUE' / 'FALSE' (any case, trimmed), an integer text is 1 when it has a digit
    1-9; another text raises (CAST) or is NULL (TRY_CAST)."""
    word = fn("UPPER", fn("TRIM", value.copy()))
    one, zero = (num(1), num(0)) if rc.oracle else (exp.true(), exp.false())
    whens = [(compare(exp.EQ, word, lit("TRUE")), one), (compare(exp.EQ, word.copy(), lit("FALSE")), zero.copy())]
    if rc.oracle:
        whens.append((exp.and_(is_null(fn("TRIM", value.copy())), not_null(value.copy())), num(0)))
        digit = case([(regex_match(value.copy(), "[1-9]", rc), num(1))], num(0))
    else:
        digit = regex_match(value.copy(), "[1-9]", rc)
    whens.append((regex_match(value.copy(), INTEGER_TEXT, rc), digit))
    if not safe:
        whens.append((not_null(value.copy()), raise_text(value.copy(), rc, "BOOLEAN") if rc.postgres else
                      raise_text(value.copy(), rc, "INTEGER")))
    return case(whens)


def x00_float_cast(node, rc):
    """CAST/CONVERT to float (T-SQL float is 8 bytes): Oracle ``TO_BINARY_DOUBLE(x)``, PostgreSQL ``DOUBLE
    PRECISION`` (SQLGlot writes Oracle FLOAT, a decimal NUMBER, and PostgreSQL REAL, 4 bytes); real (float(1..24)):
    ``TO_BINARY_FLOAT`` / REAL. A text value too (CAST('1.23456789' AS float) gave REAL 1.2345679 on PostgreSQL); a
    blank text literal is 0 there (SQL Server converts '' and blanks to 0; Oracle reads '' as NULL, PostgreSQL
    raises). TRY_CAST and TRY_CONVERT of a text are X08. CAST of a text reads the same grammar (``_float_text_cast``
    with ``safe`` False): 'NaN', 'Infinity' and 'inf' raise Msg 8114 on SQL Server (both targets stored NaN); a constant
    text folds (``_float_text_value``), or is refused (R25) where SQL Server raises. through the target finalizer
    (``finalize``): a literal is the binary value of the facts (a subnormal float literal is 0, a real of a float
    literal rounds twice), a float into real raises Msg 232 from the midpoint above
    the largest real and is 0 at or below 2^-150, TRY: NULL."""
    if made(node):
        return None
    value, to, safe, style = cast_parts(node)
    if to is None or to.this not in FLOAT_TYPES or style is not None or kind_of(value) in ("date", "time") \
            or (safe and kind_of(value) == "text"):
        return None
    tsql = final_name(to)
    if blank_text(value):
        value = num(0)
    elif kind_of(value) == "text":
        return _text_to_number(value, to, rc, False, node, "X05")
    family = final_family(sql_type(value)) if kind_of(value) in NUMBER_KINDS + ("bit",) else None
    if family is not None:
        folded = finalize(value, to, rc, safe=safe, family=family, node=node,
                          fold=not node.meta_get("tsql_v01_value"))
        if isinstance(folded, exp.Literal) or isinstance(folded, exp.Neg):
            value = folded
        elif folded is not None:
            return folded
    return own(to_binary(value, rc, tsql == "real"), "X05", tsql, strict=True)


def x00_decimal_cast(node, rc):
    """CAST/CONVERT(x AS decimal | numeric [(p[,s])]). A type without a precision is decimal(18,0) in T-SQL, which
    rounds (CAST(2.5 AS decimal) is 3, measured on SQL Server 2022); the targets keep the fraction (Oracle NUMBER,
    PostgreSQL NUMERIC): the type gets (18,0), also in TRY_CAST. float: SQL Server rounds the binary value of the
    float (``float_to_decimal``; the Oracle and PostgreSQL CAST round a 15-17 digit decimal text: 1.005 is 1.01 on
    PostgreSQL, 1.00 on SQL Server). A CONVERT without a style is a CAST (SQLGlot writes the Oracle TRY_CAST, which
    does not exist). SQL Server ignores the style of a number value (CONVERT(decimal, total_amount, 0) is
    decimal(18,0)). TRY_CAST and TRY_CONVERT of a number are NULL over p - s integral
    digits (``_decimal_try``; Oracle has no TRY_CAST, the PostgreSQL CAST raised); CAST of a text reads the SQL
    Server grammar (``_decimal_text_cast`` with ``safe`` False; a constant text folds, or is refused where SQL
    Server raises Msg 8114 / 8115). TRY_CAST of a text is X08.
    target finalizer (``finalize``): a literal folds through the facts (a float literal is its binary64 value), a
    float rounds its binary value, TRY reads the range of the plan; an exact source keeps the target CAST. A bit
    source goes through the finalizer too (TRY_CAST(CAST(1 AS bit) AS
    decimal(1,1)) is NULL on SQL Server, the PostgreSQL CAST raised its overflow)."""
    if made(node):
        return None
    value, to, safe, style = cast_parts(node)
    if style is not None and kind_of(value) in NUMBER_KINDS + ("bit",):
        style = None  # SQL Server ignores the style of a conversion of a number to decimal
    if to is None or to.this != T.DECIMAL or style is not None:
        return None
    defaulted = not type_params(to)
    if defaulted:
        to.set("expressions", [exp.DataTypeParam(this=exp.Literal.number(18)),
                               exp.DataTypeParam(this=exp.Literal.number(0))])
        if node.meta_get("tsql_type") is None:
            set_type(node, "decimal(18,0)")
    p, scale = ps_of(to)
    tsql = "decimal(%d,%d)" % (p, scale)
    k = kind_of(value)
    if k in NUMBER_KINDS + ("bit",):
        final = finalize(value, to, rc, safe=safe, node=node, fold=not node.meta_get("tsql_v01_value"))
        if final is not None:
            return final
    if safe and null_constant(value):
        return typed_null(rc, tsql)
    if safe:
        if defaulted:
            rc.applied("X05")
        return None
    if k == "text":
        return _text_to_number(value, to, rc, False, node, "X05")
    if defaulted or isinstance(node, exp.Convert):
        return own(exp.Cast(this=value, to=target_type(tsql, rc)), "X05", tsql, strict=True)
    return None


def _typed_number(value, tsql, rc):
    """A folded constant with its target type: ``CAST(<value> AS NUMERIC(p, s))`` / ``NUMBER(p, s)``, so that the
    arithmetic around it is decimal arithmetic (a bare 2147483647 is an integer on PostgreSQL); a smallint or bigint
    constant on PostgreSQL (a bare literal is an int4 there), whose operator then raises the overflow of its type."""
    return exp.Cast(this=num(value), to=target_type(tsql, rc))


def _integral_fits(vtype, p, scale):
    """True when every value of the exact type ``vtype`` (an int type, bit, decimal, money) fits decimal(p, scale)
    after its rounding to ``scale``; False for another type."""
    parts = ps_of(vtype)
    if parts is None:
        return False
    q, t = parts
    return q - t < p - scale or (q - t <= p - scale and t <= scale)


def _decimal_try(value, p, scale, rc, plan):
    """TRY_CAST / TRY_CONVERT(number AS decimal(p,s)): NULL when the value rounded half away
    from zero to s is outside the range of the plan (``tsql_facts.final``: p - s integral digits), as SQL Server
    gives it (Oracle has no TRY_CAST, and the PostgreSQL CAST raised its overflow); a float rounds its binary value
    (``float_to_decimal``). A type that always fits is the CAST alone (the target finalizer folded a literal)."""
    tsql = "decimal(%d,%d)" % (p, scale)
    vtype = sql_type(value)
    top = plan.high + plan.step
    limit = Decimal(top.numerator) / Decimal(top.denominator)
    if _integral_fits(vtype, p, scale):
        return cast_to(value, tsql, rc)
    binary = kind(vtype) == "float" and not exact_float(value, rc)
    if binary:
        rounded = float_to_decimal(value.copy(), 38, scale, rc)
    else:
        rounded = fn("ROUND", value, num(scale))
    inner = case([(compare(exp.LT, fn("ABS", rounded.copy()), exp.Literal.number("1E%d" % (limit.adjusted()))),
                   cast_to(rounded.copy(), tsql, rc))])
    return _binary_range_first(value, limit.adjusted(), inner, rc) if binary else inner


def _binary_below(digits):
    """The text of the largest binary64 value below 10 ** ``digits`` (a decimal literal that both targets read as
    that binary value when they compare it with a float)."""
    bound = 10 ** digits
    value = float(bound)
    if Fraction(value) >= bound:
        value = math.nextafter(value, 0.0)
    return repr(value).replace("e", "E")


def _binary_range_first(value, digits, inner, rc):
    """The TRY form of a float into decimal or money tests the range on the binary
    source first: ``CASE WHEN ABS(value) <= <the largest binary64 below 10 ** digits> THEN inner END``. ``inner``
    builds the exact decimal of the value (``float_to_decimal`` in NUMERIC(38, s)), which overflows on PostgreSQL
    and Oracle for a large value (1E40: numeric field overflow, ORA-01438; about 1E126 and more: ORA-01426 of
    POWER(2, n)) where SQL Server gives NULL. A value above the bound is at least 10 ** digits, outside the range
    of the type, so NULL there is SQL Server's result; a NULL value stays NULL. The bound is a binary64 value on
    both targets: PostgreSQL compares a real with a numeric literal in float8; Oracle converted a NUMBER literal to
    BINARY_FLOAT for a real value, which rounded the bound up to 10 ** digits or above (measured: TRY_CAST(CAST(1E8 AS
    real) AS decimal(38,30)) is NULL on SQL Server and raised
    ORA-01438), so the Oracle bound is a BINARY_DOUBLE literal (``99999999.99999999D``)."""
    bound = _binary_below(digits)
    limit = exp.Var(this=bound + "D") if rc.oracle else num(bound)
    return case([(compare(exp.LTE, fn("ABS", value.copy()), limit), inner)])


MONEY_LITERAL_MAX = MONEY_RANGES[T.MONEY][1]  # also for -$: -$922337203685477.5808 raises Msg 151 (measured)


def x00_decimal_operands(root, rc):
    """X05 (PostgreSQL, whole statement): the mark ``tsql_decimal_operand`` of each integer literal past int that is a
    decimal operand (``wide_decimal_operand``). PostgreSQL compares a GROUP BY item with its uses in the select list,
    HAVING and ORDER BY by their trees, so the literal at the same place of each of them gets the same mark."""
    readers, groups = Readers(root), {}
    for literal in root.find_all(exp.Literal):
        if wide_decimal_operand(literal, readers):
            literal.meta["tsql_decimal_operand"] = True
            select = literal.find_ancestor(exp.Select)
            while select is not None:
                if select.args.get("group") is not None:
                    groups[id(select)] = select
                select = select.find_ancestor(exp.Select)
    places = [place for select in groups.values() for uses in group_item_uses(select)
              for place in zip(*([node for node in use.dfs() if isinstance(node, exp.Literal)] for use in uses))]
    changed = True
    while changed:
        changed = False
        for place in places:
            marks = [bool(literal.meta_get("tsql_decimal_operand")) for literal in place]
            if any(marks) and not all(marks):
                changed = True
                for literal in place:
                    literal.meta["tsql_decimal_operand"] = True
    return None


def _money_rounded(value):
    return value.quantize(Decimal("0.0001"), ROUND_HALF_UP, Context(prec=max(value.adjusted(), 0) + 6))


def mark_money_literal(literal, rc):
    literal.meta["tsql_money"] = True
    if _money_rounded(number_value(literal)) > MONEY_LITERAL_MAX:
        rc.refuse("R25", node=literal, detail="the money literal $%s is past the money range (Msg 151 on SQL Server)" %
                  literal.name)


def x00_money_literal(node, rc):
    """X05: a money literal of the text ($1.23456; B08 marks it ``tsql_money``) is money: SQL
    Server rounds it half away from zero to 4 decimals ($1.23455 is 1.2346, -$1.23455 is -1.2346, measured on SQL Server
    2022) and raises Msg 151 for one past the money range (R25: ``mark_money_literal``, before a variable takes the
    value). PostgreSQL: an operand of + - * without a fraction is ``5.0``, because ``5 * qty`` is an int there."""
    if node.is_string or not node.meta_get("tsql_money"):
        return None
    value = number_value(node)
    if value is None:
        return None
    rounded = _money_rounded(value)
    text = node.name if rounded == value else format(rounded, "f")
    if rc.postgres and text.isdigit():
        top = node
        while isinstance(top.parent, (exp.Paren, exp.Neg)):
            top = top.parent
        text += ".0" if isinstance(top.parent, (exp.Add, exp.Sub, exp.Mul)) else ""
    if text == node.name:
        return None
    new = exp.Literal.number(text)
    new.meta.update(node.meta)
    return new


def x00_money_cast(node, rc):
    """CAST/CONVERT to money / smallmoney (4 decimals, rounded): ``NUMBER(19, 4)`` / ``NUMERIC(19, 4)`` (SQLGlot
    keeps MONEY: ORA-00902; PostgreSQL money is locale text); a blank text literal is 0.0000. TRY_CAST and TRY_CONVERT
    of a text are X08. The value rounded to 4 decimals is checked against the range of money or smallmoney for a source
    whose range is wider (bigint, a decimal with more integral digits, float, an int into smallmoney: ``_money_fits``),
    which SQL Server raises Msg 8115 outside (NUMERIC(19, 4) and NUMERIC(10, 4) hold more); TRY_CAST of a number is NULL
    there; a float rounds its binary value (``float_to_decimal``); a text reads MONEY_TRY_TEXT (``_money_text_cast``
    with ``safe`` False: '$5' and '1,000' are 5.0000 and 1000.0000 as on SQL Server, '1e5' raises); a constant folds or
    is refused (R25) where SQL Server raises. A number goes through the target finalizer (``finalize``): a literal folds
    through the facts (CAST(1.00105E0 AS smallmoney) is 1.0010: the binary64 value) and one outside
    the range raises at run time (TRY: NULL); the range and its error are the plan of ``tsql_facts.final``."""
    if made(node):
        return None
    value, to, safe, style = cast_parts(node)
    if to is None or to.this not in MONEY_TYPES or style is not None or kind_of(value) in ("date", "time") \
            or (safe and kind_of(value) == "text"):
        return None
    tsql = "money" if to.this == T.MONEY else "smallmoney"
    if blank_text(value):
        return own(num(MONEY_ZERO), "X05", tsql)
    if kind_of(value) == "text":
        return _text_to_number(value, to, rc, False, node, "X05")
    final = finalize(value, to, rc, safe=safe, node=node, fold=not node.meta_get("tsql_v01_value"))
    if final is not None:
        return final
    return own(cast_to(value, tsql, rc), "X05", tsql, strict=True)


def _money_fits(vtype, to):
    """True when every value of ``vtype`` is inside the range of ``to`` (money or smallmoney) after its rounding to
    4 decimals: the int types of at most 10 digits (money) or 5 (smallmoney), bit, smallmoney, money into money, a
    decimal with at most 14 (money) or 5 (smallmoney) integral digits."""
    if kind(vtype) == "bit" or vtype.this == T.SMALLMONEY or (vtype.this == T.MONEY and to == T.MONEY):
        return True
    return _integral_fits(vtype, 18 if to == T.MONEY else 9, 4)


# -- the conversion owner ------------------------------------------------

CONVERSION_RECIPES = {
    "x05_cast_int": ("X05", x05_cast_int), "x07_cast_text_int": ("X07", x07_cast_text_int),
    "x08_try_cast": ("X08", x08_try_cast), "x17_cast_bit": ("X17", x17_cast_bit),
    "x09_cast_text": ("X09", x09_cast_text), "x24_cast_uuid": ("X24", x24_cast_uuid),
    "x00_float_cast": ("X05", x00_float_cast), "x00_money_cast": ("X05", x00_money_cast),
    "x00_decimal_cast": ("X05", x00_decimal_cast)}
LOWERING_IDS = ("X17", "X05", "X07", "X08", "X24", "X09")
UNTYPED_RECIPES = {"int": "x05_cast_int", "bit": "x17_cast_bit", "decimal": "x00_decimal_cast",
                   "money": "x00_money_cast", "float": "x00_float_cast", "text": "x09_cast_text",
                   "uuid": "x24_cast_uuid", "other": "x24_cast_uuid",
                   "date": tsql_convert.RECIPE_DATE, "time": tsql_convert.RECIPE_DATE}
SOURCE_FORM_KINDS = ("int", "decimal", "money", "float", "date")
STYLE_FREE_TARGETS = ("int", "decimal", "money", "float", "bit", "uuid")
STYLE_FREE_TEXT_SOURCES = ("int", "bit", "decimal", "text", "uuid")
REFUSED = "the conversion of %s to %s: %s"
CAST_COVERAGE = "internal: %s (the check of the final conversions)"
UNTYPED_DETAIL = ("the type of %s is unknown here (a table without column types, W19, or a function without a type "
                  "rule), and SQL Server's conversion to %s depends on it: CAST a value of a known type, or read a "
                  "table of the catalogue")


def source_form(value, rc, number=False):
    """The form of a source value that the lowerings of a number or date type read: on PostgreSQL a bit value that is a
    boolean there (``bit_boolean``: a bit column,
    a comparison; not the INT of a bit variable) is ``CAST(v AS INT)`` first, typed bit (PostgreSQL has a cast from
    boolean to integer only: CAST(boolean AS SMALLINT | NUMERIC | DOUBLE PRECISION) raises, also in the union cast of
    a set operation). ``number``: a D rule reads the bit as a number (D21, a bit into datetime: days since
    1900-01-01, the write matrix measured it): ``CAST(v AS INT)`` on both targets, typed int. ``value`` itself
    elsewhere."""
    if number:
        return own(cast_to(value, "int", rc), "X05", "int", strict=True)
    if rc.postgres and bit_boolean(value, rc):
        return own(exp.Cast(this=value, to=exp.DataType.build("INT", dialect="postgres")), "X05", "bit", strict=True)
    return value


def _date_rule_takes(node, value, to, rc):
    """True when a D rule of ``tsql_dates`` lowers the cast ``node`` later in P9: D23 for a text type (the date or
    time value has a text kind), else the D rule that ``classify_cast`` names (not one that the negative control
    disabled)."""
    if kind(to) == "text":
        return text_kind(value, rc)[0] is not None and "D23" not in rc.disabled
    found = classify_cast(node, rc)
    return found is not None and found[0] not in rc.disabled


STYLE_CONSTANTS = (exp.Literal, exp.Paren, exp.Neg, exp.Add, exp.Sub, exp.Mul, exp.Cast, exp.DataType)


def _strip_style(node, value, to, stype, style, rc):
    """CONVERT with a style: SQL Server reads no style for a number, bit or uniqueidentifier
    target and for the text of an int, bit, decimal, text or uniqueidentifier value (style 0 is the default of
    money and float too): the style goes, and the CONVERT is a CAST. A style that can be NULL (NULL, a column, a
    query) refuses: SQL Server documents NULL for a NULL style. Another style of a money or float value refuses
    (R25: its text is not built here). A date or time style stays for the D rules (D16). True when it went."""
    target_kind, source_kind = kind(to), kind(stype)
    if target_kind in STYLE_FREE_TARGETS or (target_kind == "text" and source_kind in STYLE_FREE_TEXT_SOURCES) or (
            target_kind == "text" and source_kind in ("money", "float") and int_value(style) == 0):
        if not all(isinstance(part, STYLE_CONSTANTS) for part in style.walk()):
            rc.refuse("R25", node=node, detail="CONVERT(%s, .., %s): SQL Server gives NULL for a NULL style, and only "
                      "a constant number is a style here" % (dtype_text(to), style.sql(dialect="tsql")[:40]))
            return False
        node.set("style", None)
        return True
    if target_kind == "text" and source_kind in ("money", "float"):
        rc.refuse("R25", node=node, detail="CONVERT(%s, <a %s value>, %s): SQL Server writes the text of that style, "
                  "which this translation does not make" % (dtype_text(to), source_kind, style.sql(dialect="tsql")))
    return False


def _conversion(node, rc):
    """The decision of the conversion owner for the cast ``node`` (CAST, TRY_CAST, CONVERT, TRY_CONVERT; also a cast
    of the conversion point, ``tsql_cast_src`` "assign" or "edge"): (recipe, rule id, entry). The entry of
    ``tsql_convert.lookup`` for (``sql_type`` of the value, the target type, the target, the mode, the syntax class)
    decides: no entry or ``RECIPE_REFUSE`` refuses (R25), ``RECIPE_NATIVE`` keeps the target CAST, ``RECIPE_DATE``
    leaves the cast to the D rule that takes it (refused when none does), another recipe is the X rule function of
    ``CONVERSION_RECIPES``. NULL gets the recipe of its target family (``UNTYPED_RECIPES``: its result is the NULL of
    the target type whatever its own type and the style of a CONVERT); a NULL style makes the value NULL. A NULL of a
    type that SQL Server does not convert to the target type (Msg 529, ``tsql_edges.rejected_types``) is refused.
    A value whose source has no type (W19: a table
    that the catalogue does not hold, an untyped statement; a function without a type rule: ``_unknown_source``) is
    refused: SQL Server's conversion depends on the source type (a text
    grammar, a number rounding, a date style), which nobody knows there. A value that the type owner does not type
    although its parts are typed (a node that a rule made) keeps the base path of its target family (a residual). A
    NEXT VALUE FOR
    of a sequence that the catalogue does not declare is an exact integer of some type: its conversion depends only
    on the value, so it is converted as the assumed bigint of the range guard (``_write_function_type``, the mark
    ``tsql_seq_assumed``). The kept and the D-rule casts get the lowered mark here.

    Every lookup names the source shape (``tsql_edges.cast_shape``: the edge shape of a cast of the
    edge pass, else ``shape_of`` of the value), so a family that the generated table certifies or refuses for one
    shape only decides by the shape that the value has. A cast of the edge pass (``tsql_cast_src``
    "implicit:<context>", ``tsql_edges.implicit_context``) is looked up in its edge context on
    ``tsql_edges.edge_table`` (the entries of the edge contexts before the generated table; a context falls back to
    the CAST entry of the pair), and so is an assignment of the conversion point (``tsql_cast_src`` "assign"). A
    date or datetime2 value of a result edge or
    an assignment into datetime or smalldatetime gets the range guard first
    (``tsql_edges.range_guard``, built in the owner scope of its recipe), which the D14 cast then lowers. The source
    type is the source fact of the edge pass (``tsql_edges.cast_source_type``: the T-SQL type of the value before a
    rule lowered it), else ``sql_type`` of the value."""
    value, to, safe, style = cast_parts(node)
    if value is None or to is None or is_parser_text_cast(node):
        node.meta["tsql_lowered"] = "untouched"
        return ("untouched", None, None)
    stype = tsql_edges.cast_source_type(node) or sql_type(value)
    no_style = style is not None and null_constant(style) and kind(to) not in ("date", "time")
    if (no_style or null_constant(value)) and tsql_edges.rejected_types(stype, to, safe, rc):
        rc.refuse("R25", node=node, detail=REFUSED % (dtype_text(stype), dtype_text(to), tsql_convert.MSG_529))
        return ("refused", None, None)
    if no_style:
        node.set("expression", exp.Null())
        value = node.expression
    if style is not None and null_constant(value):
        node.set("style", None)
        style = None
    if style is not None and stype is not None and _strip_style(node, value, to, stype, style, rc):
        style = None
    syntax = node.meta_get("tsql_cast_src") or ("try_cast" if safe else "cast")
    context = tsql_edges.implicit_context(node)
    table = None
    if context is not None:
        syntax, table = context, tsql_edges.edge_table()
    elif syntax == "assign":
        context, table = syntax, tsql_edges.edge_table()
    entry = None
    if isinstance(value, exp.Null) or null_constant(value):
        recipe = UNTYPED_RECIPES.get(kind(to), tsql_convert.RECIPE_NATIVE)
    else:
        if stype is None and isinstance(value, exp.NextValueFor) and not value.args.get("order"):
            stype = _write_function_type(value)
            set_type(value, stype)
        if stype is None and _unknown_source(value, rc):
            rc.refuse("R25", node=node, detail=UNTYPED_DETAIL % (value.sql(dialect="tsql")[:60], dtype_text(to)))
            return ("refused", None, None)
    if stype is None:
        recipe = UNTYPED_RECIPES.get(kind(to), tsql_convert.RECIPE_NATIVE)
    elif not (isinstance(value, exp.Null) or null_constant(value)):
        shape = tsql_edges.cast_shape(node, value)
        entry = tsql_convert.lookup(stype, to, rc.target, rc.mode, syntax, table=table, shape=shape)
        if entry is not None and entry.syntax in ("assign", "edge") and entry.recipe in (
                tsql_convert.RECIPE_NATIVE, tsql_convert.RECIPE_LATER):
            entry = tsql_convert.lookup(stype, to, rc.target, rc.mode, "cast", shape=shape)
        if entry is None:
            rc.refuse("R25", node=node, detail=REFUSED % (dtype_text(stype), dtype_text(to), tsql_convert.UNTESTED))
            return ("refused", None, None)
        recipe = entry.recipe
        if recipe == tsql_convert.RECIPE_REFUSE:
            rc.refuse("R25", node=node, detail=REFUSED % (dtype_text(stype), dtype_text(to),
                                                         entry.validation or tsql_convert.UNTESTED))
            return ("refused", None, None)
        if recipe == tsql_convert.RECIPE_DATE and kind(stype) == "bit" and kind(to) == "date":
            value = wrap_in_place(value, lambda v: source_form(v, rc, number=True))
        if recipe == tsql_convert.RECIPE_DATE and tsql_edges.needs_guard(stype, to, context):
            with tsql_owner.owner_scope(recipe):
                value = wrap_in_place(value, lambda v: tsql_edges.range_guard(v, to, rc))
        if recipe == tsql_convert.RECIPE_DATE:
            value = _clob_text(value, to, recipe, "D17", rc)
        if recipe == tsql_convert.RECIPE_DATE and not _date_rule_takes(node, value, to, rc):
            rc.refuse("R25", node=node, detail=REFUSED % (dtype_text(stype), dtype_text(to), tsql_convert.UNTESTED))
            return ("refused", None, None)
    if recipe in (tsql_convert.RECIPE_NATIVE, tsql_convert.RECIPE_DATE):
        node.meta["tsql_lowered"] = recipe
        return (recipe, None, entry)
    if recipe not in CONVERSION_RECIPES:
        rc.refuse("R25", node=node, detail=CAST_COVERAGE % ("the conversion %s has no code" % recipe))
        return ("refused", None, None)
    return (recipe, CONVERSION_RECIPES[recipe][0], entry)


def _untyped_call(node):
    return isinstance(node, (exp.Dot, exp.Anonymous)) and not made(node) and not node.meta_get("tsql_raw")


def _unknown_source(value, rc):
    """True when the type of ``value`` is unknown because the translator has no type for its source: the statement is untyped
    (W19 for every table, or qualify failed), a column of it reads a table
    that the catalogue does not hold (W19), or it holds a call of a function without a type rule (a UDF
    ``dbo.fn(..)``, an unknown function name). A value that the type owner merely does not type (a node that a rule
    made from typed parts, a target function that V01 wrote: ``tsql_raw``) keeps the base path.

    A column of the user's text that has no type and whose
    binding is unknown (``_unbound_column``: a bare name that an unknown relation or two relations may hold, a table
    function other than STRING_SPLIT, a PIVOT output) or whose source items have an unknown source is unknown too;
    it no longer takes the base lowering of its target family."""
    if not rc.typed or (rc.untyped_tables and "all tables" in rc.untyped_tables):
        return True
    missing = {str(t).lower() for t in rc.untyped_tables or ()}
    for node in value.walk():
        if _untyped_call(node):
            return True
        if missing and isinstance(node, exp.Column) and node.table and node.table.lower() in missing:
            return True
        if missing and isinstance(node, exp.Column) and not node.table and rc.column(node) is None:
            return True
        if isinstance(node, exp.Column) and _unbound_column(node, rc):
            return True
    return False


UNBOUND_DEPTH = 8


def _unbound_column(column, rc, depth=0):
    """True for a column of the user's text without a type whose source is unknown (``_unknown_source``): no
    binding, a source item with an unknown source, an output behind a ``*`` that no relation shows, a STRING_SPLIT
    of a string of unknown type. Not for a column that a rule made, a catalogue column, a name of NEXT VALUE FOR,
    OUTPUT or MERGE ``$action`` and a typed column."""
    if made(column) or column.meta_get("tsql_raw") or isinstance(column.this, exp.Star) or not column.name \
            or column.meta_get("tsql_col") is not None or column.meta_get("tsql_expr_typing"):
        return False
    if column.find_ancestor(exp.NextValueFor, exp.Returning) is not None or column.name.lower() == "$action":
        return False
    if sql_type(column) is not None:
        return False
    binding = tsql_binding.binding_of(column, rc)
    origin = binding.origin if binding is not None else None
    if origin is None:
        return True
    if origin.kind == "catalogue":
        return False
    if depth >= UNBOUND_DEPTH:
        return True
    if origin.kind == "derived" and origin.index is None:
        inner = tsql_binding.through_star(origin, rc)
        return inner is None or (inner.origin.kind != "catalogue" and _unbound_items(inner.origin, column, rc, depth))
    return _unbound_items(origin, column, rc, depth)


def _unbound_items(origin, column, rc, depth):
    """True when the output of ``origin`` (a relation binding) has an item with an unknown source, or no items."""
    if origin.kind == "function":
        return split_output_type(origin.source, origin.columns, origin.name) is None
    items = _source_output_items(origin)
    if items is None:
        return True
    column.meta["tsql_expr_typing"] = True
    try:
        for item in items:
            if null_constant(item):
                continue
            for node in item.walk():
                if _untyped_call(node):
                    return True
                if isinstance(node, exp.Column) and _unbound_column(node, rc, depth + 1):
                    return True
    finally:
        column.meta.pop("tsql_expr_typing", None)
    return False


def _volatile_names(value, rc):
    """The volatile counts of ``value`` that a copy can change, or
    None when the statement holds no random or sequence value (the counts of P8, ``volatile_start``)."""
    start = rc.data.get("volatile_start")
    if start is not None and not any(_copy_counts(start, rc)):
        return None
    counts = _copy_counts(volatile_counts(value, rc), rc)
    return counts if any(counts) else None


def lower_cast(node, rc, rule_id=None):
    """The one conversion rule of P9: every CAST, TRY_CAST, CONVERT and
    TRY_CONVERT that no rule made goes through the conversion table (``_conversion``), and the X rule function that
    the table names lowers it; the table is the only place that names a lowering for a type pair, and a pair that it
    does not certify is refused, never left to the native CAST of the target. It is registered once for each rule id
    of its lowerings (``LOWERING_IDS``, in the order of the base): the first registration that sees the cast
    decides (the decision stays in ``meta["tsql_conversion"]``), the registration of the recipe's id applies it,
    so the applied rules, the volatile counts of ``once_rules`` ("X05: a range check") and the negative
    controls keep the rule ids of the base (a disabled lowering leaves its casts without the lowered mark, and
    ``final_cast_check`` refuses them). Before the lowering: ``source_form`` for a number or date target. After it:
    ``once_value`` of the value when the entry says that its recipe can name the value more than once
    (``copies`` > 1) and the lowered form does name a random or sequence value of it more often (the counts of group
    GE; the copies of a recipe depend on the engine, the source and the parameters, and the seed gives an upper
    bound). A D rule lowers a ``RECIPE_DATE`` cast later, and the rule check of ``once_rules`` counts its copies. The
    result (or the kept cast) carries ``meta["tsql_lowered"]``, the recipe name. The lowering runs in the scope of
    the conversion owner."""
    if made(node):
        return None
    decided = node.meta_get("tsql_conversion")
    if decided is None:
        decided = _conversion(node, rc)
        node.meta["tsql_conversion"] = decided
    recipe, recipe_id, entry = decided
    if recipe_id is None or (rule_id is not None and rule_id != recipe_id):
        return None
    value, to, _, _ = cast_parts(node)
    formed = False
    if kind(to) in SOURCE_FORM_KINDS and rc.postgres and bit_boolean(value, rc):
        value = wrap_in_place(value, lambda v: source_form(v, rc))
        rc.applied(recipe_id)
        formed = True
    before = _volatile_names(value, rc) if entry is not None and entry.copies > 1 else None
    with tsql_owner.owner_scope(recipe):
        value = _clob_text(value, to, recipe, recipe_id, rc)
        if formed and recipe == "x05_cast_int" and to.this == T.INT and tsql_edges.implicit_context(node):
            new = set_type(value, to.copy())
        else:
            new = CONVERSION_RECIPES[recipe][1](node, rc)
    if new is None and cast_parts(node)[3] is not None:
        rc.refuse("R25", node=node, detail=CAST_COVERAGE % (
            "a CONVERT kept its style after the conversion %s" % recipe))
        return None
    if before is not None and new is not None and _volatile_copied(
            before, _copy_counts(volatile_counts(new, rc), rc)) is not None:
        once_value(value, rc)
    (new if new is not None else node).meta["tsql_lowered"] = recipe
    return new


CLOB_TEXT_KINDS = ("date", "time", "bit")


def _max_text(value):
    """True for a value of a max text type (varchar(max), nvarchar(max), text, ntext): a CLOB on Oracle, which the
    date and time parse (TO_TIMESTAMP) and the bit test (=) do not take: ``lower_cast`` reads it through ``TO_CHAR``
    (a text over 4,000
    bytes raises ORA-22835 there; such a text is no date, time or bit)."""
    dtype = sql_type(value)
    return dtype is not None and (dtype.this == T.TEXT or kind(dtype) == "text" and (
        text_length(dtype) == "max" or tsql_convert.long_varchar(dtype)))


def _clob_text(value, to, recipe, rule_id, rc):
    """Oracle: ``TO_CHAR(value)`` for a max text value (``_max_text``) converted to a date, time or bit type, in the
    scope of the conversion owner; the value itself else."""
    if not (rc.oracle and kind(to) in CLOB_TEXT_KINDS and _max_text(value)):
        return value
    with tsql_owner.owner_scope(recipe):
        value = wrap_in_place(value, lambda v: own(fn("TO_CHAR", v), rule_id, "nvarchar(4000)"))
    rc.applied(rule_id)
    return value


def _lowering(rule_id):
    def rule(node, rc):
        return lower_cast(node, rc, rule_id)
    rule.__name__ = "lower_cast_%s" % rule_id.lower()
    return rule
