import collections
import re
from decimal import Decimal
from decimal import Context as DecimalContext

from sqlglot import exp

from . import tsql_literals
from ._contract import MAX_BYTES
from .tsql_assign import _fold_exact
from .tsql_base import (INT_RANGES, INT_TYPES, REFUSAL_VARIANTS, TEXT_TYPES, T, _func, build_type, is_real,
                        literal_text, str_literal, text_length, tsql_name, unparen)
from .tsql_binding import set_leaves
from .tsql_date_math import _date_arguments
from .tsql_date_parse import FORMAT_NAME
from .tsql_date_text import (WRAPPERS, _style_value, _target_kind, kind_of, offset_match, part_of, plain_blanks,
                             read_text, text_mode)
from .tsql_date_values import precise_parse
from .tsql_nodes import cast_parts, is_aggregate, is_choose, own, own_parts
from .tsql_setops import _union_rows
from .tsql_types import function_result_type, sql_type
from .tsql_typing import type_tree
from .tsql_variable_folds import (BASIC_DATE, ISO_DATETIME, MONEY_LIMITS, SEPARATED_DATE, V01_FOLDS, _decimal_overflow,
                                  _int_min, _literal_digits, _number, _text, _v01_shown)
from .tsql_volatile import volatile_counts

# the size of a translation that copies variable values is estimated before V01 builds the forms (the bytes of
# the names, literals and operators, plus the bytes that the form of each pending value adds around its source: a
# range guard with its inline view, the money guard, the bit CASE, a CAST, with the indentation of a select list).
# the form bytes are measured on flat copies (101 uses of one variable, per copy: Oracle guard
# 358 B, money 463 B, bit 288 B, cast 95 B with a source of about 60 B; PostgreSQL 346, 434, 257, 94 B)
# had about twice that, so flat copies that fit the limit were refused. A value over 1.2 times the size limit of P15
# (MAX_BYTES) stops at once; below that the build goes on, and P15 measures the built SQL: over the limit it refuses
# with the cause (the copies of a variable) and the real size. A statement without copies of a variable value gets
# the plain R51 of P15 (the copies are not its cause).
V01_FORM_BYTES = {("guard", True): 340, ("guard", False): 300, ("money", True): 410, ("money", False): 380,
                  ("bit", True): 240, ("bit", False): 210, ("cast", True): 40, ("cast", False): 40}


def _v01_risky(entry):
    """True when the value of a variable is computed by the target (a query or a pending V01 value), so that an
    error of SQL Server at the assignment has no counterpart when the value is never read."""
    value = entry.get("value")
    if value is None:
        return False
    return bool(entry.get("query")) or any(n.meta_get("tsql_v01_pending") is not None
                                           for n in value.find_all(exp.Anonymous))


V01_WEEK_PARTS = (None, "weekday", "week")
V01_CULTURE_FUNCTIONS = ("PARSE", "TRY_PARSE", FORMAT_NAME)
V01_ONE_TYPE = (exp.Binary, exp.Between, exp.In, exp.Nullif, exp.Coalesce, exp.Greatest, exp.Least)
V01_APART = (exp.Connector, exp.Like, exp.Escape)


def _v01_reads_setting(value, name):
    calls = list(value.find_all(exp.Anonymous))
    if name == "language":
        return value.find(exp.NumberToStr) is not None or any(
            tsql_name(call) in V01_CULTURE_FUNCTIONS and len(call.expressions) < 3 for call in calls)
    parts = [node.this if isinstance(node, exp.Extract) else node.args.get("unit")
             for node in value.find_all(exp.Extract, exp.TimestampTrunc)]
    parts += [call.expressions[0] for call in calls if tsql_name(call) in ("DATEPART", "DATENAME") and call.expressions]
    return value.find(exp.Parameter) is not None or any(
        part is None or part_of(part) in V01_WEEK_PARTS for part in parts)


def _v01_settings(root, rc):
    def given(node):
        return node.meta_get("tsql_v01_format")

    if not rc.data.get("v01_formats"):
        return
    for value in [node for node in root.walk(prune=given) if given(node)]:
        for place, *text in _v01_date_texts(value, rc):
            while not given(place):
                place = place.parent
            dateformat, refusal = given(place)
            if _v01_reads_format(*text, dateformat, rc.session["dateformat"]):
                rc.refuse("R25", **refusal)


def _v01_reads_format(node, kind, style, given, now):
    text, local = literal_text(node), kind == "datetimeoffset"
    if text is not None and local:
        offset = offset_match(plain_blanks(text, False))
        text, kind = offset.group("dt") if offset else text, "datetime2"
    modes = [text_mode(kind, style, dateformat) for dateformat in (given, now)]
    if text is None:
        return modes[0] != modes[1]
    return read_text(text, kind, 7, modes[0], local=local) != read_text(text, kind, 7, modes[1], local=local)


def _v01_date_texts(value, rc):
    for node in value.find_all(exp.Cast, exp.TryCast, exp.Convert):
        source, dtype, _, style = cast_parts(node)
        side, family = _v01_side(source, rc)
        kind = _target_kind(dtype)[0]
        if kind is not None and family == "text":
            yield node, side, kind, _style_value(style)
    slots = [(call, name, holder.args.get(key) if index is None else holder.expressions[index])
             for name, call, holder, key, index in _date_arguments(value)]
    slots += [(call, "dateadd", call.expressions[0]) for call in value.find_all(exp.Anonymous)
              if tsql_name(call) == "ISDATE" and call.expressions]
    for call, name, source in slots:
        side, family = _v01_side(source, rc)
        if family == "text":
            yield call, side, "datetime" if name == "dateadd" else "datetime2", None
    for place, group in _v01_groups(value, rc):
        sides = [_v01_side(node, rc) for node in group]
        kinds = {precise_parse(side, rc)[2] for side, family in sides if family == "date"}
        guessed = {"date", "datetime"} if any(family == "unknown" for _, family in sides) else set()
        for side in (side for side, family in sides if family == "text"):
            for kind in kinds | guessed if literal_text(side) is not None else kinds:
                yield place, side, kind, None


def _v01_groups(value, rc):
    for node in value.walk():
        if isinstance(node, exp.In) and isinstance(node.parent, exp.Pivot):
            yield node, [node.this] + [exp.Literal.string(entry.alias_or_name) for entry in node.expressions]
        elif isinstance(node, V01_ONE_TYPE) and not isinstance(node, V01_APART):
            yield node, list(node.iter_expressions())
        elif isinstance(node, (exp.Lag, exp.Lead)):
            yield node, [node.this, node.args.get("default")]
        elif isinstance(node, exp.If):
            yield node, [node.args.get("true"), node.args.get("false")]
        elif isinstance(node, exp.Case):
            branches = node.args.get("ifs") or ()
            yield node, [branch.args.get("true") for branch in branches] + [node.args.get("default")]
            if node.this is not None:
                yield node, [node.this] + [branch.this for branch in branches]
        elif is_choose(node):
            yield node, node.expressions[1:]
    for query, typed in _union_rows(value, rc):
        yield from ((query, [row[index] for row in typed.rows]) for index in range(len(typed.types)))


V01_SIDES = ("date", "unknown", "text", None)


def _v01_side(node, rc):
    while isinstance(node, (exp.Paren, exp.Any, exp.All, exp.Alias, *WRAPPERS)):
        node = node.this
    node = _v01_bare(node)
    if node is None or isinstance(node, exp.Null):
        return node, None
    queries = [query for query in set_leaves(node) if isinstance(query, exp.Select) and query.expressions] \
        if isinstance(node, exp.Query) else ()
    if queries:
        sides = [_v01_side(query.expressions[0], rc) for query in queries]
        side, family = min(sides, key=lambda found: V01_SIDES.index(found[1]))
        return node if family == "text" else side, family
    if str_literal(node):
        return node, "text"
    if kind_of(node, rc)[0] is not None:
        return node, "date"
    dtype = rc.type_of(node)
    return node, "unknown" if dtype is None else "text" if dtype.this in TEXT_TYPES else None


V01_INT_KINDS = {"tinyint": exp.DataType.Type.TINYINT, "smallint": exp.DataType.Type.SMALLINT,
                 "int": exp.DataType.Type.INT, "bigint": exp.DataType.Type.BIGINT}


def _v01_const_overflow(value, rc):
    """SQL Server computes constant arithmetic in the type of its operands (tinyint * tinyint is tinyint, 255 *
    255 is Msg 8115; 2147483647 + 1 is int, Msg 8115; a decimal step has at most 38 digits); V01 folds such a value
    now, so a step out of the range of its type is refused (the fold would give the wide value)."""
    for node in value.find_all(exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod):
        if isinstance(node, (exp.Div, exp.Mod)) and _number(node.expression) == 0:
            # SQL Server raises Msg 8134 for a constant divisor 0 (Oracle MOD(x, 0) is x)
            rc.refuse("R25", node=node, detail="SQL Server raises a divide by zero error (Msg 8134) for this value")
        kind = _v01_tsql_kind(node, rc)
        if kind == "decimal" and (_decimal_overflow(node) or _fold_exact(node) == "overflow"):
            rc.refuse("R25", node=node, detail="SQL Server raises an arithmetic overflow (Msg 8115) for this constant "
                                               "decimal or money expression")
        number = _number(node) if kind in V01_INT_KINDS else None
        if number is None:
            continue
        low, high = INT_RANGES[V01_INT_KINDS[kind]]
        if not low <= number <= high:
            rc.refuse("R25", node=node, detail="SQL Server computes this constant expression in %s and raises an "
                                               "arithmetic overflow (Msg 8115) for the value %s" % (kind, number))


def _v01_size(node, rc):
    """(estimated bytes after V01 builds the forms, copies of each variable) of ``node``."""
    size, copies = 0, collections.Counter()
    for item in node.walk():
        if isinstance(item, (exp.Identifier, exp.Var, exp.Literal)):
            size += len(item.name or "") + 3
        elif not isinstance(item, (exp.Column, exp.Table, exp.Alias, exp.TableAlias)):
            size += 6
        dtype = item.meta_get("tsql_v01_pending") if isinstance(item, exp.Anonymous) else None
        if item.meta_get("tsql_v01_var"):
            copies[item.meta["tsql_v01_var"]] += 1
        if dtype is not None:
            cls = _v01_class(dtype)
            kind = "money" if dtype.this in MONEY_LIMITS else "guard" if cls == "int" else \
                "bit" if cls == "bit" else "cast"
            size += V01_FORM_BYTES[(kind, bool(rc.oracle))]
    return size, copies


def _v01_budget(node, what, rc, limit=MAX_BYTES * 6 // 5):
    size, copies = _v01_size(node, rc)
    rc.data["v01_size"] = (what, size, copies.most_common(1)[0] if copies else ("?", 0))
    if size > limit and copies:
        _v01_too_long(rc, size)


def _v01_too_long(rc, size):
    what, _, (most, count) = rc.data["v01_size"]
    rc.refuse("R51", message=REFUSAL_VARIANTS["R51_variable"].format(
        what=what, size=size // 1024, limit=MAX_BYTES // 1024, var="@" + most, count=count))


# -- V01 decision table: the value that SQL Server stores in a variable ------------------------------
#
# V01_TABLE[declared class][(source kind, source family)] is an action or a refusal ("R25", reason key). Source
# kinds: "null" (NULL, CAST(NULL AS ..), a variable that holds NULL), "literal" (a constant that the translator
# computes now; the action names the fold of _v01_fold) and "value" (an expression, a scalar subquery, a SELECT
# assignment or another variable; decided after P7 by the type of the source, the action names the form of
# _v01_build). ``_v01_decide`` is the one decision function: a combination that is not a row is refused (fail
# closed). tools/tsql_matrix_cases.py makes the cases of every row (edge values, SQL Server 2022 reference).
V01_CLASSES = {T.TINYINT: "int", T.UTINYINT: "int", T.SMALLINT: "int", T.INT: "int", T.BIGINT: "int",
               T.DECIMAL: "decimal", T.MONEY: "money", T.SMALLMONEY: "money", T.BIT: "bit",
               T.FLOAT: "float", T.DOUBLE: "float", T.DATE: "date", T.DATETIME: "datetime",
               T.DATETIME2: "datetime2", T.SMALLDATETIME: "smalldatetime", T.TIME: "time",
               T.VARCHAR: "varchar", T.NVARCHAR: "varchar", T.CHAR: "char", T.NCHAR: "char"}
V01_FAMILIES = {T.TINYINT: "int", T.UTINYINT: "int", T.SMALLINT: "int", T.INT: "int", T.BIGINT: "int",
                T.DECIMAL: "decimal", T.MONEY: "money", T.SMALLMONEY: "money", T.FLOAT: "float",
                T.DOUBLE: "float", T.BIT: "bit", T.BOOLEAN: "bit", T.DATE: "date", T.DATETIME: "datetime",
                T.SMALLDATETIME: "datetime", T.DATETIME2: "datetime2", T.TIMESTAMP: "datetime2",
                T.TIME: "time", T.VARCHAR: "text", T.NVARCHAR: "text", T.CHAR: "text", T.NCHAR: "text",
                T.TEXT: "text", T.VARBINARY: "binary", T.BINARY: "binary", T.NULL: "null"}
V01_REASONS = {
    "error": "SQL Server raises a conversion error for this value, or reads it with rules that are not "
             "translated; CAST the value in the query",
    "days": "SQL Server reads a number as a count of days from 1900-01-01 (and a datetime as a number of days); "
            "CAST the value in the query",
    "style": "SQL Server writes this value as text in its own format (style 0); convert it with CONVERT or "
             "FORMAT in the query",
    "text_date": "SQL Server reads the text with its DATEFORMAT and language; CAST the column to a date type in "
                 "the query",
    "rounding": "SQL Server rounds the value to that type (1/300 second, or the minute); declare the variable as "
                "datetime2(n)",
    "unknown": "the type of the value is not known (a table that is not in the schema, or an expression "
               "without a type), so its conversion cannot be chosen; CAST the value in the query",
    "unproved": "this conversion is not proved equal to SQL Server on the target; CAST the value in the query",
    "time": "a time variable gets only a time text here (Oracle has no TIME type); write the time in the query",
    "float_round": "SQL Server rounds the exact binary value of a float; the target rounds a 15-digit "
                   "(PostgreSQL) or 17-digit (Oracle) form of it, so a value such as 2.675E0 can round the other "
                   "way; declare the variable as float",
}
V01_UNSUPPORTED = ("uniqueidentifier, binary, varbinary, datetimeoffset, text, ntext, image, xml and sql_variant "
                   "variables are not translated")


def _v01_table():
    E, D, S, TD = ("R25", "error"), ("R25", "days"), ("R25", "style"), ("R25", "text_date")
    RND, U, NP, TM = ("R25", "rounding"), ("R25", "unknown"), ("R25", "unproved"), ("R25", "time")
    FR = ("R25", "float_round")
    numbers = ("int", "decimal", "money", "float")
    dates = ("date", "datetime", "datetime2")

    def row(null="null_cast", literal=None, value=None):
        out = {("null", "null"): null}
        for family, cell in (literal or {}).items():
            out[("literal", family)] = cell
        for family, cell in (value or {}).items():
            out[("value", family)] = cell
        return out

    def each(families, cell):
        return {f: cell for f in families}

    table = {
        "int": row(literal=dict(each(("int", "decimal", "float"), "fold_int"), money="fold_int_round",
                                text="fold_int_text",
                                date_text=E, binary="fold_int_binary", date_value=E),
                   value=dict(int="keep", decimal="trunc_int", float="trunc_int", money="round_int",
                              bit="cast_int", text=E, date=E, datetime=D, datetime2=E, time=E, binary=NP,
                              null="null_cast", unknown="trunc_int")),
        "decimal": row(literal=dict(each(numbers, "fold_decimal"), text="fold_decimal_text",
                                    date_text=E, binary=NP, date_value=E),
                       value=dict(each(("int", "decimal", "money"), "cast"), float=FR, bit=NP, text=NP, date=E,
                                  datetime=D, datetime2=E, time=E, binary=NP, null="null_cast", unknown="cast")),
        "bit": row(literal=dict(each(numbers, "fold_bit"), text="fold_bit_text",
                                date_text=E, binary=NP, date_value=E),
                   value=dict(each(numbers, "bit_case"), bit="keep", text=NP, date=E, datetime=E, datetime2=E,
                              time=E, binary=NP, null="null_cast", unknown="bit_case")),
        "float": row(literal=dict(each(numbers, "fold_float"), text="fold_float_text",
                                  date_text=E, binary=NP, date_value=E),
                     value=dict(int="cast", decimal="cast", money="cast", float="keep", bit=NP, text=NP,
                                date=E, datetime=D, datetime2=E, time=E, binary=NP, null="null_cast",
                                unknown="cast")),
        "date": row(literal=dict(text="fold_date", date_text="fold_date", date_value="fold_date_value",
                                 **each(numbers, E), binary=NP),
                    value=dict(date="keep", datetime="date_trunc", datetime2="date_trunc", time=NP, text=TD,
                               bit=E, binary=NP, null="null_cast", unknown="date_trunc_strict",
                               **each(numbers, E))),
        "datetime": row(literal=dict(text="fold_date", date_text="fold_date", date_value="fold_date_value",
                                     **each(numbers, D), binary=NP),
                        value=dict(date="to_timestamp", datetime="keep", datetime2=RND, time=NP, text=TD,
                                   bit=E, binary=NP, null="null_cast", unknown=U, **each(numbers, D))),
        "datetime2": row(literal=dict(text="fold_date", date_text="fold_date", date_value="fold_date_value",
                                      **each(numbers, E), binary=NP),
                         value=dict(each(dates, "to_timestamp"), time=NP, text=TD, bit=E, binary=NP,
                                    null="null_cast", unknown=U, **each(numbers, E))),
        "smalldatetime": row(literal=dict(text="fold_date", date_text="fold_date", date_value="fold_date_value",
                                          **each(numbers, D), binary=NP),
                             value=dict(date="to_timestamp", datetime=RND, datetime2=RND, time=NP, text=TD,
                                        bit=E, binary=NP, null="null_cast", unknown=U, **each(numbers, D))),
        "time": row(null="null_cast_time",
                    literal=dict(text="fold_time", date_text=TM, date_value=TM, binary=NP, **each(numbers, E)),
                    value=dict(each(numbers + dates + ("time", "text", "bit", "binary", "unknown"), TM),
                               null="null_cast_time")),
    }
    text_literal = dict(text="fold_text", date_text="fold_text", int="fold_number_text",
                        decimal="fold_number_text", float=S, money=S, binary="fold_binary_text", date_value=S)
    for cls, text_cell in (("varchar", "substr"), ("char", "substr"), ("text_max", "keep")):
        table[cls] = row(literal=text_literal,
                         value=dict(text=text_cell, int="int_text", null="null_cast", unknown=U, binary=NP,
                                    **each(("decimal", "money", "float", "bit", "date", "datetime", "datetime2",
                                            "time"), S)))
    table["money"] = table["decimal"]
    # SELECT NULL is an int NULL on SQL Server: a NULL query value follows the int cell (Msg 206 for a date),
    # and an action of that cell is CAST(NULL AS <type>)
    for row in table.values():
        if ("value", "int") in row:
            cell = row[("value", "int")]
            row[("value", "null")] = cell if isinstance(cell, tuple) or row[("null", "null")] != "null_cast" \
                else "null_cast"
    return table


V01_TABLE = _v01_table()
if {cell for row in V01_TABLE.values() for (kind, _), cell in row.items() if kind == "literal"
        and isinstance(cell, str)} != set(V01_FOLDS):
    raise RuntimeError("the literal actions of V01_TABLE and the folds of V01_FOLDS are not the same names")


def _v01_class(dtype):
    cls = V01_CLASSES.get(dtype.this) if isinstance(dtype, exp.DataType) else None
    if cls in ("varchar", "char") and text_length(dtype) == "max":
        return "text_max"
    return cls


def _v01_decide(dtype, kind, family, rc, node=None):
    """The one V01 decision: the action of the table cell (declared class, source kind, source family), or the
    refusal of that cell, or a refusal for a combination that is not a row (fail closed)."""
    cls = _v01_class(dtype)
    if cls is None:
        rc.refuse("R25", node=node, detail="%s (@variable of type %s)" % (V01_UNSUPPORTED, _v01_shown(dtype)))
        return None
    cell = V01_TABLE.get(cls, {}).get((kind, family))
    if cell is None:
        rc.refuse("R25", node=node, detail="a variable of type %s gets a %s %s: this conversion is not in the "
                                           "translation table; CAST the value in the query"
                  % (_v01_shown(dtype), family, "literal" if kind == "literal" else "value"))
        return None
    if isinstance(cell, tuple):
        rc.refuse(cell[0], node=node, detail="a variable of type %s gets a %s %s: %s"
                  % (_v01_shown(dtype), family, "literal" if kind == "literal" else "value",
                     V01_REASONS[cell[1]]))
        return None
    return cell


def _v01_is_null(value):
    return isinstance(value, exp.Null) or _is_null_cast(value) or (
        isinstance(value, exp.Paren) and _v01_is_null(value.this))


def _v01_literal_family(value):
    """The family of a constant that V01 computes now (int, decimal, float, text, date_text, binary, date_value),
    or None for a value that is not a constant (decided after P7)."""
    if isinstance(value, exp.Var) and value.meta_get("tsql_typed_literal") in ("DATE", "TIMESTAMP"):
        return "date_value"
    bare = value.this if isinstance(value, exp.Neg) else value
    if isinstance(bare, exp.Literal) and bare.meta_get("tsql_v01_money"):
        return "money"  # the value of a money variable (money -> integer rounds)
    if tsql_literals.hex_text(value) is not None:
        return "binary"
    if _number(value) is not None:
        # SQL Server types arithmetic of constants by precedence (float > decimal > money > int): the value of a
        # money variable times 2 is money, so an integer variable rounds it (12.3456 * 2 -> 25, not 24)
        leaves = [n for n in value.find_all(exp.Literal) if not n.is_string]
        digits = _literal_digits(value)
        if re.search(r"[eE]", digits):
            return "float"
        # a money literal of the text ($2.5, B08 marks it tsql_money) is money like the value of a money
        # variable: 1 + $2.5 is money 3.5, an int variable rounds it to 4
        money = [n.meta_get("tsql_v01_money") or n.meta_get("tsql_money") for n in leaves]
        if any("." in n.name and not m for n, m in zip(leaves, money)):
            return "decimal"
        return "money" if any(money) else "int"
    text = _text(value)
    if text is not None:
        stripped = text.strip()
        dated = BASIC_DATE.fullmatch(stripped) or SEPARATED_DATE.fullmatch(stripped) \
            or ISO_DATETIME.fullmatch(stripped)
        return "date_text" if dated else "text"
    return None


def _v01_money_literal(value, batch, rc):
    """True for a money literal of the T-SQL text ($2.5, -$15; B08 removes the $ and records where it was)."""
    bare = value.this if isinstance(value, exp.Neg) else value
    if not isinstance(bare, exp.Literal) or bare.is_string:
        return False
    offsets = rc.data.get("batch_offsets") or []
    key = (offsets[batch] if batch < len(offsets) else 0, bare.meta_get("line"), bare.meta_get("col"))
    return key in rc.data.get("money_ends", ())


def _v01_null_query(source):
    """True for a scalar subquery whose one value is NULL (SELECT NULL FROM ..): its family is "null"."""
    query = source.this if isinstance(source, exp.Subquery) else None
    return isinstance(query, exp.Select) and len(query.expressions) == 1 \
        and _v01_is_null(query.expressions[0].unalias())


V01_UNTYPED_FAMILIES = ("date", "datetime", "datetime2", "time", "text")


def _v01_value_family(source, rc=None):
    dtype = getattr(source, "type", None)
    if dtype is None or dtype.this == exp.DataType.Type.UNKNOWN:
        # P7 gives no type to an expression over a V01 value (@m / 100 with @m money): its parts can still tell
        # the family (money: an integer variable rounds it, it does not truncate it)
        found = sql_type(source, rc)
        family = V01_FAMILIES.get(found.this) if isinstance(found, exp.DataType) else None
        return _v01_number_family(source, rc) or (family if family in V01_UNTYPED_FAMILIES else "unknown")
    family = V01_FAMILIES.get(dtype.this, "other")
    if family in V01_NUMBER_RANK:
        # P7 types a decimal literal, AVG, a division, POWER and the date and text functions without a set type as
        # DOUBLE: the family of a number is read as SQL Server types it, when that can be told
        tsql_family = _v01_number_family(source, rc)
        if tsql_family in V01_NUMBER_RANK:
            family = tsql_family
    return family


# SQL Server data type precedence of the number families (float > decimal > money > int > bit)
V01_NUMBER_RANK = {"bit": 0, "int": 1, "money": 2, "decimal": 3, "float": 4}
V01_FLOAT_FUNCS = (exp.Sqrt, exp.Ln, exp.Log, exp.Exp, exp.Rand, exp.Stddev, exp.StddevPop, exp.StddevSamp,
                   exp.Variance, exp.VariancePop)
# LEN, DATALENGTH, CHARINDEX, DATEDIFF, DATEPART, YEAR, MONTH, DAY, ASCII and UNICODE return int
V01_INT_FUNCS = (exp.Length, exp.StrPosition, exp.DateDiff, exp.Extract, exp.Year, exp.Month, exp.Day, exp.Ascii,
                 exp.Unicode)
V01_INT_NAMES = {"DATALENGTH", "DATEPART", "YEAR", "MONTH", "DAY", "ASCII", "UNICODE"}
V01_FLOAT_NAMES = {"SIN", "COS", "TAN", "ASIN", "ACOS", "ATAN", "ATN2", "COT", "LOG10", "PI", "VAR", "VARP",
                   "STDEVP", "SQUARE"}


def _v01_number_family(node, rc=None):
    """The family of a number value as SQL Server types it (the precedence of its parts: float > decimal > money
    > int > bit), or None when that cannot be told (the P7 type stays). A column of the catalogue that is an
    Oracle NUMBER or FLOAT or a PostgreSQL numeric without a precision holds exact decimals (the catalogue types
    it as float: tsql_schema), so it is a decimal value here: the binary-float rounding of the float cells does
    not apply to it. LEN, DATALENGTH, CHARINDEX, DATEDIFF, DATEPART, YEAR, MONTH, DAY, ASCII and UNICODE are int;
    POWER has the type of its first argument; AVG(DISTINCT x) reads x; CONVERT(type, x) has the type it names."""
    def best(nodes):
        families = [_v01_number_family(n, rc) for n in nodes if not isinstance(n, exp.Null)]
        if not families or None in families:
            return None
        return max(families, key=V01_NUMBER_RANK.get)

    if isinstance(node, (exp.Paren, exp.Alias)):
        return _v01_number_family(node.this, rc)
    if node.meta_get("tsql_type") and isinstance(getattr(node, "type", None), exp.DataType):
        # a value that V01 or a rule typed (the form of an earlier variable): its declared type, not its parts
        family = V01_FAMILIES.get(node.type.this)
        return family if family in V01_NUMBER_RANK else None
    if isinstance(node, exp.Subquery):
        query = node.this
        if isinstance(query, exp.Select) and len(query.expressions) == 1:
            return _v01_number_family(query.expressions[0], rc)
        return None
    if isinstance(node, exp.Column) and rc is not None:
        info = rc.column(node)
        kind = (info.target_type or "").strip().upper() if info is not None else ""
        if (kind == "FLOAT" or re.match(r"(NUMBER|NUMERIC|DECIMAL)\b", kind)) \
                and (info.tsql or "").strip().lower().startswith(("float", "real")):
            return "decimal"  # an exact decimal of the target that the catalogue types as float
    if node.meta_get("tsql_type") or isinstance(node, (exp.Column, exp.Cast, exp.TryCast)):
        dtype = node.to if isinstance(node, (exp.Cast, exp.TryCast)) else getattr(node, "type", None)
        family = V01_FAMILIES.get(dtype.this) if isinstance(dtype, exp.DataType) else None
        return family if family in V01_NUMBER_RANK else None
    if isinstance(node, exp.Window):
        return _v01_number_family(node.this, rc)  # AVG(x) OVER (..): the type of the function
    if isinstance(node, exp.Distinct) and len(node.expressions) == 1:
        return _v01_number_family(node.expressions[0], rc)  # AVG(DISTINCT x), SUM(DISTINCT x): the type of x
    if isinstance(node, exp.Convert) and isinstance(node.this, exp.DataType):
        family = V01_FAMILIES.get(node.this.this)  # CONVERT(int, x): the type it names
        return family if family in V01_NUMBER_RANK else None
    if isinstance(node, V01_INT_FUNCS) or (
            isinstance(node, exp.Anonymous) and (node.meta_get("tsql") or node.name).upper() in V01_INT_NAMES):
        return "int"
    if isinstance(node, exp.Pow):
        return _v01_number_family(node.this, rc)
    if isinstance(node, exp.Literal):
        if node.is_string:
            return None
        if node.meta_get("tsql_money") or node.meta_get("tsql_v01_money"):
            return "money"
        digits = node.name or ""
        if re.search(r"[eE]", digits):
            return "float"
        if "." in digits:
            return "decimal"
        return "int" if digits.isdigit() and int(digits) < 2 ** 31 else "decimal"
    if isinstance(node, exp.Neg):
        return _v01_number_family(node.this, rc)
    if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
        return best([node.this, node.expression])
    if isinstance(node, exp.Count):
        return "int"
    if isinstance(node, (exp.Sum, exp.Min, exp.Max, exp.Avg, exp.Abs, exp.Round, exp.Floor, exp.Ceil, exp.Sign,
                         exp.Nullif)):
        return _v01_number_family(node.this, rc)
    if isinstance(node, exp.Coalesce):
        return best([node.this] + list(node.expressions))
    if isinstance(node, exp.Case):
        return best([i.args.get("true") for i in node.args.get("ifs") or ()]
                    + ([node.args["default"]] if node.args.get("default") is not None else []))
    if isinstance(node, exp.If):
        return best([node.args.get("true")] + ([node.args["false"]] if node.args.get("false") is not None
                                               else []))
    if isinstance(node, V01_FLOAT_FUNCS) or (isinstance(node, exp.Anonymous)
                                            and node.name.upper() in V01_FLOAT_NAMES):
        return "float"
    return None


def _v01_target_type(dtype, rc):
    """The target type of a CAST that V01 writes for a declared type: tinyint is SMALLINT (Oracle has no
    UTINYINT), money DECIMAL(19, 4), smallmoney DECIMAL(10, 4), bit INT (the 0/1 of the literal path), float
    DOUBLE PRECISION (PostgreSQL FLOAT is REAL), real (float(1..24)) the T-SQL real, which the conversion owner
    writes REAL on PostgreSQL and TO_BINARY_FLOAT on Oracle, datetime
    TIMESTAMP, smalldatetime TIMESTAMP(0), nchar and nvarchar CHAR and VARCHAR (NVARCHAR2 next to VARCHAR2 raises
    ORA-12704), varchar(max) VARCHAR2(4000) on Oracle and TEXT on PostgreSQL."""
    T = exp.DataType.Type
    cls, kind = _v01_class(dtype), dtype.this
    build = exp.DataType.build
    if kind in (T.TINYINT, T.UTINYINT):
        return build("SMALLINT")
    if kind == T.MONEY:
        return build("DECIMAL(19, 4)")
    if kind == T.SMALLMONEY:
        return build("DECIMAL(10, 4)")
    if cls == "bit":
        return build("INT")
    if is_real(dtype):
        return build("float(24)", dialect="tsql")
    if cls == "float":
        return build("DOUBLE")
    if cls == "datetime":
        return build("TIMESTAMP")
    if cls == "smalldatetime":
        return build("TIMESTAMP(0)")
    if cls == "text_max":
        return build("VARCHAR(4000)") if rc.oracle else build("TEXT")
    if cls in ("varchar", "char"):
        length = text_length(dtype)
        return build("%s(%d)" % ("VARCHAR" if cls == "varchar" else "CHAR", length if isinstance(length, int)
                                 else 1))
    return dtype.copy()


# tinyint and smallint get the range guard for any value that is not a narrower integer on both targets; int and
# bigint on Oracle only (INT and BIGINT are NUMBER(38) there; PostgreSQL CAST AS INT/BIGINT raises the overflow);
# money and smallmoney on both (NUMBER(19, 4) and NUMBER(10, 4) hold values above the money limits)
V01_GUARDED = {exp.DataType.Type.TINYINT, exp.DataType.Type.UTINYINT, exp.DataType.Type.SMALLINT}
V01_GUARDED_ORACLE = {exp.DataType.Type.INT, exp.DataType.Type.BIGINT}


def _v01_guarded(dtype, rc):
    return dtype.this in V01_GUARDED or (rc.oracle and dtype.this in V01_GUARDED_ORACLE)


def _v01_guard(value, dtype, target):
    """``CASE WHEN v BETWEEN low AND high THEN v ELSE CAST(v * 1000 AS DECIMAL(2)) END``: SQL Server raises an
    overflow (Msg 220, 232, 8115) for a value out of the range of the declared integer type; the ELSE raises the
    overflow on both targets for every such value (ORA-01438, numeric field overflow). Money and smallmoney: the
    values that round (to 4 places, half away from zero) into the money range, with bounds one unit of the 38th
    digit inside the half points (no decimal value of 38 digits lies between a bound and its half point).
    ``target``: the CAST of the in-range value, or None to keep it."""
    # the value in parentheses: ``CASE .. END + 0 * 1000`` is the value itself and raises nothing (fuzzer gate
    # seed 4198551527: @b = @a + @b of a tinyint gave -1 where SQL Server raises Msg 220)
    guard = exp.Cast(this=exp.Mul(this=_v01_atom(value.copy()), expression=exp.Literal.number(1000)),
                     to=exp.DataType.build("DECIMAL(2)"))
    kept = value if target is None else exp.Cast(this=value, to=target)
    if target is not None:
        kept.meta["tsql_range_checked"] = True
    if dtype.this in MONEY_LIMITS:
        limit = MONEY_LIMITS[dtype.this]
        exact = DecimalContext(prec=60)
        unit = Decimal(1).scaleb(-(38 - len(str(int(limit)))))
        low = exact.add(exact.minus(exact.add(limit, Decimal("0.00015"))), unit)
        high = exact.subtract(exact.add(limit, Decimal("0.00005")), unit)
    else:
        low, high = INT_RANGES[dtype.this]
    inside = exp.Between(this=value.copy(), low=_v01_int(low), high=_v01_int(high))
    case = exp.Case(ifs=[exp.If(this=inside, true=kept)], default=guard)
    case.meta["tsql_v01_guard"] = True  # its ELSE only raises: the value is the one of the THEN
    return case


def _v01_once(source, form, rc, fence=False):
    """A form that names its value more than once (the range guard: 3 times, the bit CASE: 2 times) names a
    value that holds a query once: ``(SELECT <form of v01_x> FROM (SELECT <source> AS v01_x FROM DUAL WHERE
    ROWNUM = 1) v01_gN)`` on Oracle, ``(SELECT <form of v01_x> FROM (SELECT <source> AS v01_x OFFSET 0) AS
    v01_gN)`` on PostgreSQL. The fence (ROWNUM = 1, OFFSET 0) keeps the planner from merging the view, so the
    source is evaluated one time and a chain of guarded variables grows linearly (a copy of the source in each
    place grew the SQL about 3 times per link: R51 at 5 or 6 links). A value without a query (a literal, NULL) is
    named in place, and so is a value that reads a column of the statement row outside its subqueries (the new
    value of an earlier target of a SELECT assignment): a view in FROM cannot read that row. Any other value
    of a variable reads no column of the statement, so the view is uncorrelated."""
    if not fence and source.find(exp.Query, exp.Subquery) is None:
        return form(source)
    if not isinstance(source, exp.Subquery) and own_parts(source, exp.Column):
        rc.data["v01_copied"] = True
        return form(source)
    rc.data["v01_once"] = rc.data.get("v01_once", 0) + 1
    rc.data["v01_copied"] = True
    alias = "v01_g%d" % rc.data["v01_once"]
    ref = exp.column("v01_x", table=alias)
    ref.meta["tsql_v01_int"] = bool(rc.postgres and _v01_pg_int(source, rc))  # integral on PostgreSQL
    # the T-SQL type of the source when the expression rules know it (P7 types AVG and a division of decimals as
    # DOUBLE, and X05 of P2 then rounded the binary value of the view column into money: 0.56875 gave 0.5687)
    known = sql_type(source)
    if isinstance(known, exp.DataType) or getattr(source, "type", None) is not None:
        ref.meta["tsql_type"] = True
        ref.type = (known if isinstance(known, exp.DataType) else source.type).copy()
    inner = exp.Select(expressions=[exp.Alias(this=source, alias=exp.to_identifier("v01_x"))])
    # the planner must keep the inline view: merged, it puts the source in each place of the form again, and the
    # plan of a chain grows about 8 times per link on PostgreSQL (30 s at 8 links) and 3 times on Oracle. A view
    # with ROWNUM (Oracle) or OFFSET (PostgreSQL) is not merged.
    if rc.oracle:
        inner.set("from_", exp.From(this=exp.Table(this=exp.to_identifier("DUAL"))))
        fence = own(exp.EQ(this=exp.column("ROWNUM"), expression=exp.Literal.number(1)), "V01")
        inner.set("where", exp.Where(this=fence))
    else:
        inner.set("offset", exp.Offset(expression=exp.Literal.number(0)))
    view = exp.Subquery(this=inner, alias=exp.TableAlias(this=exp.to_identifier(alias)))
    outer = exp.Select(expressions=[form(ref)])
    outer.set("from_", exp.From(this=view))
    return exp.Subquery(this=outer)


def _v01_row_column(column, top):
    """True when ``column`` (or another node) sits in ``top`` outside every subquery of ``top`` (it reads the statement
    row)."""
    node = column.parent
    while node is not None and node is not top:
        if isinstance(node, (exp.Query, exp.Subquery)):
            return False
        node = node.parent
    return True


def _v01_int(value):
    node = exp.Literal.number(format(value.copy_abs(), "f") if isinstance(value, Decimal) else abs(value))
    return exp.Neg(this=node) if value < 0 else node


def _v01_typed(node, dtype):
    node.meta["tsql_type"] = True
    node.type = dtype.copy()
    return node


def _v01_exact(node, dtype, rc, integral=False):
    """PostgreSQL computes in the type of a value, so an integer variable keeps its declared integer type there
    (the range guard is numeric on PostgreSQL: @a / 2 kept the fraction; TRUNC and AVG are numeric, POWER double
    precision, COUNT and SUM bigint), and a bit variable is INT there (a bit column is boolean: a range guard reads a
    bit variable as an integer). Oracle computes every number as NUMBER and writes TRUNC for an integer division of
    typed integers, so it needs no CAST."""
    if not rc.postgres or _v01_class(dtype) not in ("int", "bit"):
        return node
    target = _v01_target_type(dtype, rc)
    # the type is known exactly for a CAST, a catalogue column (also as the one value of a scalar subquery) and
    # the value of an earlier variable (its declared type, which is exact on PostgreSQL when it is an integer);
    # the P7 type of another expression (a division, a window, COUNT) is not the PostgreSQL type
    bare = node.this.expressions[0].unalias() if isinstance(node, exp.Subquery) \
        and isinstance(node.this, exp.Select) and len(node.this.expressions) == 1 else node
    stype = None
    if isinstance(node, exp.Cast):
        stype = node.to
    elif node.meta_get("tsql_type") and isinstance(getattr(node, "type", None), exp.DataType) \
            and not node.meta_get("tsql_v01_bit"):
        # (not a ~ & | ^ result or a small-int guard of the operator pass: their PostgreSQL type is wider)
        stype = _v01_target_type(node.type, rc) if _v01_class(node.type) == "int" else None
    elif (isinstance(bare, exp.Column) and rc.column(bare) is not None) or (
            isinstance(bare, (exp.Min, exp.Max)) and isinstance(bare.this, exp.Column)
            and rc.column(bare.this) is not None):
        # a catalogue column (MIN and MAX keep its type); a column of a derived table has P7's type only
        stype = getattr(bare if isinstance(bare, exp.Column) else bare.this, "type", None)
    if isinstance(stype, exp.DataType) and stype.this == target.this:
        return node
    if _v01_class(dtype) == "int" and not integral and not _v01_pg_int(bare, rc):
        # a value that can hold a fraction on PostgreSQL (EXTRACT, a division of numeric values, POWER) is
        # truncated before the CAST, which rounds (SQL Server keeps the integer part of an int expression); the
        # TRUNC is typed bigint, so that X05 of P2 (CAST of a non-integer AS int) adds no second TRUNC
        exact = exp.Cast(this=node, to=exp.DataType.build("NUMERIC"))
        return exp.Cast(this=_v01_typed(_func("TRUNC", exact), build_type("bigint")), to=target)
    if _v01_class(dtype) == "int" and not isinstance(node, exp.Column) and stype is None:
        # an integer value (a value of the int family, the range guard, TRUNC or ROUND): typed bigint, so that
        # X05 of P2 adds no TRUNC around it
        node = _v01_typed(node, build_type("bigint"))
    return exp.Cast(this=node, to=target)


def _v01_pg_date(node):
    """True when the PostgreSQL value of ``node`` is a date: a date column, a CAST to DATE, a V01 date value, the
    one value of a scalar subquery of these."""
    while isinstance(node, exp.Paren) or (isinstance(node, exp.Subquery) and isinstance(node.this, exp.Select)
                                          and len(node.this.expressions) == 1):
        node = node.this if isinstance(node, exp.Paren) else node.this.expressions[0].unalias()
    if isinstance(node, (exp.Cast, exp.TryCast)):
        return node.to.this == exp.DataType.Type.DATE
    if isinstance(node, (exp.Column, exp.Min, exp.Max)) or node.meta_get("tsql_type"):
        column = node.this if isinstance(node, (exp.Min, exp.Max)) else node
        return isinstance(getattr(column, "type", None), exp.DataType) and column.type.this == exp.DataType.Type.DATE
    return False


def _v01_pg_int(node, rc):
    """True when the PostgreSQL value of ``node`` never holds a fraction: an integer literal, column, CAST or V01
    value, and the integer arithmetic, COUNT, SUM, MIN, MAX, ABS, LENGTH, ASCII, CASE and windows of them
    (PostgreSQL divides integers as SQL Server does)."""
    if isinstance(node, (exp.Paren, exp.Alias, exp.Neg)):
        return _v01_pg_int(node.this, rc)
    if isinstance(node, exp.Literal):
        return not node.is_string and node.name.isdigit()
    if isinstance(node, (exp.Cast, exp.TryCast)):
        return node.to.this in INT_TYPES
    if isinstance(node, exp.Column) and node.meta_get("tsql_v01_int") is not None:
        return node.meta["tsql_v01_int"]  # the value of the inline view of _v01_once: its source decides
    if node.meta_get("tsql_type") and isinstance(getattr(node, "type", None), exp.DataType):
        return node.type.this in INT_TYPES
    if isinstance(node, exp.Column):
        return isinstance(node.type, exp.DataType) and node.type.this in INT_TYPES
    if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
        return _v01_pg_int(node.this, rc) and _v01_pg_int(node.expression, rc)
    if isinstance(node, (exp.Count, exp.Length, exp.Ascii, exp.StrPosition)):
        return True
    if isinstance(node, (exp.Sum, exp.Min, exp.Max, exp.Abs, exp.Window)):
        return _v01_pg_int(node.this, rc)
    if isinstance(node, (exp.Avg, exp.Pow)) and _v01_number_family(node.this, rc) == "int":
        return True  # X03 / X20 of P2 write CAST(TRUNC(..) AS INT) for the AVG and POWER of an integer
    if isinstance(node, exp.Distinct) and len(node.expressions) == 1:
        return _v01_pg_int(node.expressions[0], rc)
    if isinstance(node, exp.Subquery):
        query = node.this
        return isinstance(query, exp.Select) and len(query.expressions) == 1 \
            and _v01_pg_int(query.expressions[0].unalias(), rc)
    if isinstance(node, exp.Case):
        parts = [i.args.get("true") for i in node.args.get("ifs") or ()]
        if not node.meta_get("tsql_v01_guard"):
            parts.append(node.args.get("default"))
        return all(p is None or isinstance(p, exp.Null) or _v01_pg_int(p, rc) for p in parts)
    return False


def _v01_exact_literal(node, dtype, rc):
    """The literal of a tinyint, smallint or bigint variable is SMALLINT or BIGINT on PostgreSQL (a bare integer
    literal is INTEGER there), and a char(n) text is CHAR(n) on Oracle (blank-padded comparison, as on SQL Server:
    Oracle XE compares the literal 'ab    ' with 'ab' as not equal, CAST('ab' AS CHAR(6)) as equal; measured).
    On PostgreSQL a char(n) literal stays text: bpchar loses its blanks in a text context (COALESCE with varchar,
    concatenation); an nchar literal keeps its
    N'..' for L04. The cast is marked, so that the literal readers of V01 (``_number``, ``_text``) still read the
    constant."""
    if node is None:
        return node
    T = exp.DataType.Type
    if (rc.postgres and dtype.this in (T.TINYINT, T.UTINYINT, T.SMALLINT, T.BIGINT)) or (
            rc.oracle and _v01_class(dtype) == "char" and isinstance(node, exp.Literal) and node.is_string):
        node = exp.Cast(this=node, to=_v01_target_type(dtype, rc))
        node.meta["tsql_v01_cast"] = True
    return node


def _v01_bare(node):
    """The constant inside a marked V01 cast (``_v01_exact_literal``), else the node."""
    while isinstance(node, exp.Cast) and node.meta_get("tsql_v01_cast"):
        node = node.this
    return node


# a value that takes the place of a variable (or of a V01 marker) is an operand of whatever holds that place:
# sqlglot writes the tree as it is, so (x - 1) * 2 becomes x - 1 * 2 when the value x - 1 goes in unwrapped.
# Every substitution goes through _v01_put, which wraps a value that is not atomic in parentheses (the Paren keeps
# the type of the value, so the typed division of Oracle still sees an integer).
V01_ATOMS = (exp.Literal, exp.National, exp.HexString, exp.BitString, exp.ByteString, exp.Null, exp.Boolean,
             exp.Column, exp.Var, exp.Identifier, exp.Parameter, exp.Paren, exp.Subquery, exp.Func, exp.Window,
             exp.Tuple, exp.Star, exp.Placeholder)


def _v01_atom(value):
    """``value``, or ``(value)`` when it is not atomic (an operator, a comparison, a unary minus of a non-literal,
    a CASE is a function and stays as it is)."""
    if isinstance(value, V01_ATOMS) or (isinstance(value, exp.Neg) and isinstance(value.this, exp.Literal)):
        return value
    wrapped = exp.Paren(this=value)
    if value.meta_get("tsql_type") and isinstance(getattr(value, "type", None), exp.DataType):
        wrapped.meta["tsql_type"] = True
        wrapped.type = value.type.copy()
    elif getattr(value, "type", None) is not None:
        wrapped.type = value.type.copy()
    return wrapped


def _v01_put(old, value):
    """The one substitution of V01: ``value`` takes the place of ``old`` (a Parameter or a V01 marker),
    wrapped by _v01_atom; returns the node that now holds the place."""
    new = _v01_atom(value)
    if isinstance(new, exp.Neg) and isinstance(old.parent, exp.Neg):
        new = exp.Paren(this=new)  # - -245 is ORA-00936 on Oracle: -(-245)
    old.replace(new)
    return new


def _v01_null(dtype, rc, node=None):
    action = _v01_decide(dtype, "null", "null", rc, node=node)
    if action == "null_cast_time" and rc.oracle:
        rc.refuse("R25", node=node, detail="a time variable: %s" % V01_REASONS["time"])
    return _v01_typed(exp.Cast(this=exp.Null(), to=_v01_target_type(dtype, rc)), dtype)


def _v01_pending(value, dtype, var, rc):
    """A value that V01 converts after P7 (when the type of its source is known): typed as the declared type
    for P7, resolved by ``_v01_sources``. Every copy of it (one per use of the variable) keeps the id of the
    assignment and the variable name."""
    node = exp.Anonymous(this="V01", expressions=[value])
    node.meta["tsql_raw"] = True
    node.meta["tsql_v01_pending"] = dtype.copy()
    rc.data["v01_ids"] = rc.data.get("v01_ids", 0) + 1
    node.meta["tsql_v01_id"] = rc.data["v01_ids"]
    node.meta["tsql_v01_var"] = var
    return _v01_typed(node, dtype)


def _v01_depth(top):
    """The depth of each node under ``top``, as a sort key."""
    depths, stack = {}, [(top, 0)]
    while stack:
        node, depth = stack.pop()
        depths[id(node)] = depth
        stack.extend((child, depth + 1) for child in node.iter_expressions())
    return lambda node: depths.get(id(node), 0)


def _v01_dead_values(rc):
    """A value that the statement never reads (an unread variable, or a value that a later assignment replaces)
    is still computed by SQL Server: a cell of the V01 table where SQL Server raises a conversion error (an int
    value into a date variable: Msg 206) is refused; any other error of that value gets W30."""
    if rc.schema is None or rc.schema.failed:
        return
    for var, value in rc.data.pop("v01_dead", ()):
        markers = [n for n in value.find_all(exp.Anonymous) if n.meta_get("tsql_v01_pending") is not None
                   and n.meta_get("tsql_v01_var") == var]
        if not markers:
            continue
        holder = exp.Select(expressions=[value.copy()])
        type_tree(holder, rc)
        _v01_bitwise(holder, rc)  # the operator errors of SQL Server (Msg 8117, 402) also in a value never read
        for node in holder.find_all(exp.Anonymous):
            dtype = node.meta_get("tsql_v01_pending")
            if dtype is None or node.meta_get("tsql_v01_var") != var:
                continue
            source = node.expressions[0]
            if _v01_is_null(source):
                continue
            family = "null" if _v01_null_query(source) else _v01_value_family(source, rc)
            cell = V01_TABLE.get(_v01_class(dtype), {}).get(("value", family))
            if isinstance(cell, tuple) and cell[1] == "error":
                _v01_decide(dtype, "value", family, rc, node=source)


def _v01_sources(root, rc):
    """After P7: each pending V01 value gets the form of its table cell, chosen by the type of its source. The
    deepest pending value goes first: a form that copies its source (the range guard, the bit CASE) then copies
    a source whose inner values (a variable that uses an earlier variable) are already decided. A pending value
    that is still left after that is refused (fail closed): the marker never reaches the SQL."""
    uses = None
    _v01_dead_values(rc)
    _v01_budget(root, "the statement", rc)
    _v01_settings(root, rc)
    for _ in range(2):
        pending = [n for n in root.find_all(exp.Anonymous) if n.meta_get("tsql_v01_pending") is not None]
        if not pending:
            _v01_bitwise(root, rc)
            return root
        if uses is None:  # the uses of each assignment, counted before a form copies a value
            uses = collections.Counter(n.meta_get("tsql_v01_id") for n in pending)
        for node in sorted(pending, key=_v01_depth(root), reverse=True):
            if node.parent is None and node is not root:
                continue
            root = _v01_resolve(node, root, rc, uses)
        if not any(n.meta_get("tsql_v01_pending") is not None for n in root.find_all(exp.Anonymous)):
            _v01_bitwise(root, rc)
            return root
    rc.refuse("R25", detail="internal: a value of a variable is left without a translation")
    return root


def _v01_resolve(node, root, rc, uses):
    dtype = node.meta_get("tsql_v01_pending")
    source = _v01_bitwise(node.expressions[0], rc)
    if _v01_is_null(source):
        new = _v01_null(dtype, rc, node=source)
    else:
        family = "null" if _v01_null_query(source) else _v01_value_family(source, rc)
        action = _v01_decide(dtype, "value", family, rc, node=source)
        # every copy of one assignment has the same source; its random count is counted once per assignment
        counted = rc.data.setdefault("v01_random_counts", {})
        key = node.meta_get("tsql_v01_id")
        if key not in counted:
            counted[key] = volatile_counts(source)
        randoms, sequences = counted[key]
        rc.data["v01_rows"] = node.meta_get("tsql_v01_var") if node.meta_get("tsql_v01_rows") else None
        _v01_power_guard(source, rc)
        rc.data["v01_copied"] = False
        new = _v01_build(action, source, dtype, family, rc)
        rc.data["v01_rows"] = None
        after = volatile_counts(new)
        copied = randoms and (rc.data["v01_copied"] or after[0] > randoms)
        if randoms and (not isinstance(source, exp.Subquery) or uses[node.meta_get("tsql_v01_id")] > 1 or copied):
            # a form that names the value more than once (the range guard, the bit CASE) is refused too: the
            # fence of the inline view of _v01_once kept both planners from merging it in the measured plans, but
            # neither target documents that it computes such a view once, so a random value is not trusted there
            rc.refuse("R25", node=source, detail=V01_RANDOM % ("@" + (node.meta_get("tsql_v01_var") or "?")))
        if sequences and (_v01_reads_rows(node) or (rc.postgres and (uses[key] > 1 or after[1] > sequences))):
            rc.refuse("R25", node=source, detail=V01_SEQUENCE % ("@" + (node.meta_get("tsql_v01_var") or "?")))
    if node.meta_get("tsql_v01_value"):
        new.meta["tsql_v01_value"] = True  # the built form is still the value of a variable (_value_node)
    new.meta["tsql_v01_done"] = True  # its parts were checked (the operator pass does not enter it again)
    if node is root:
        return new
    _v01_put(node, new)
    return root


# ~, &, | and ^ compute on the two's complement of an integer type, with the result of SQL Server on both
# targets: ~ on bit is NOT (1 - x), on tinyint 255 - x (unsigned), on smallint, int and bigint -1 - x (no overflow:
# ~(-2^63) is 2^63 - 1); a & b is BITAND(a, b) on Oracle (two's complement up to 64 bits, measured), a | b is
# ~(~a & ~b) and a ^ b is a + b - 2 * BITAND(a, b); PostgreSQL keeps & | # on integers (a bit column is
# boolean there: CAST to INT first). The result has the type of SQL Server (bit & bit is bit, else the wider
# integer type). A value whose type is not an integer type (SQL Server Msg 402 or 8117) or is not known is
# refused, and so are the operator errors of SQL Server on typed values: unary minus of a bit (Msg 8117),
# bit + - * / bit and % of a float (Msg 402). The pass runs on each V01 source before its family is read and on
# the statement after the V01 forms.
V01_BIT_RANK = ("bit", "tinyint", "smallint", "int", "bigint")
V01_BIT_TYPES = {exp.DataType.Type.BIT: "bit", exp.DataType.Type.BOOLEAN: "bit", exp.DataType.Type.TINYINT: "tinyint",
                 exp.DataType.Type.UTINYINT: "tinyint", exp.DataType.Type.SMALLINT: "smallint",
                 exp.DataType.Type.INT: "int", exp.DataType.Type.BIGINT: "bigint",
                 exp.DataType.Type.FLOAT: "float", exp.DataType.Type.DOUBLE: "float",
                 exp.DataType.Type.DECIMAL: "decimal", exp.DataType.Type.MONEY: "decimal",
                 exp.DataType.Type.SMALLMONEY: "decimal"}
V01_BIT_SQL = {"bit": "BIT", "tinyint": "TINYINT", "smallint": "SMALLINT", "int": "INT", "bigint": "BIGINT"}
V01_BITWISE = (exp.BitwiseNot, exp.BitwiseAnd, exp.BitwiseOr, exp.BitwiseXor)
V01_OPERATOR_ERROR = ("SQL Server raises Msg %s for this operator on these types (%s); the target would compute a "
                      "value. CAST the operand in the query")


def _v01_kind(node, rc, memo):
    if memo is None:
        return _v01_tsql_kind(node, rc)
    known = memo.get(id(node))
    if known is None:
        known = memo[id(node)] = (node, _v01_tsql_kind(node, rc, memo))
    return known[1]


def _v01_tsql_kind(node, rc, memo=None):
    """The T-SQL type class of a value for the operator rules: bit, tinyint, smallint, int, bigint, decimal,
    float, text, or None when it is not known."""
    if node.meta_get("tsql_type") and isinstance(getattr(node, "type", None), exp.DataType):
        return V01_BIT_TYPES.get(node.type.this, "other")
    if isinstance(node, (exp.Paren, exp.Alias)):
        return _v01_kind(node.this, rc, memo)
    if isinstance(node, exp.Column):
        info = rc.column(node)
        if info is not None and info.tsql:
            return V01_BIT_TYPES.get(build_type(info.tsql).this, "other")
    if isinstance(node, exp.Literal):
        if node.is_string:
            return "text"
        digits = node.name or ""
        if re.search(r"[eE]", digits):
            return "float"
        if node.meta_get("tsql_money") or node.meta_get("tsql_v01_money"):
            return "decimal"  # a money literal ($10, B08)
        return "int" if digits.isdigit() and int(digits) < 2 ** 31 else "decimal"
    if isinstance(node, exp.Neg):
        if _int_min(node):
            return "int"
        kind = _v01_kind(node.this, rc, memo)
        return "smallint" if kind == "tinyint" else kind
    if isinstance(node, (exp.Cast, exp.TryCast)):
        return V01_BIT_TYPES.get(node.to.this, "other")
    if isinstance(node, exp.Convert) and isinstance(node.this, exp.DataType):
        return V01_BIT_TYPES.get(node.this.this, "other")
    if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
        # a NULL literal is an int on SQL Server (@v %= NULL is @v % NULL)
        kinds = ["int" if k == "null" else k for k in (_v01_kind(node.this, rc, memo),
                                                       _v01_kind(node.expression, rc, memo))]
        if None in kinds:
            return None
        for kind in ("other", "text", "float", "decimal"):
            if kind in kinds:
                return kind
        return max(kinds, key=V01_BIT_RANK.index)
    if isinstance(node, exp.Subquery):
        query = node.this
        while isinstance(query, (exp.Subquery, exp.Paren)):  # ((SELECT ..)) of a compound SET
            query = query.this
        if isinstance(query, exp.Select) and len(query.expressions) == 1:
            return _v01_kind(query.expressions[0].unalias(), rc, memo)
    if isinstance(node, (exp.Count, exp.Length, exp.Ascii, exp.StrPosition, exp.DateDiff, exp.Year, exp.Month,
                         exp.Day, exp.Extract)):
        return "int"
    if isinstance(node, exp.Sum):
        kind = _v01_kind(node.this, rc, memo)
        return "int" if kind in ("bit", "tinyint", "smallint") else kind
    if isinstance(node, exp.Avg):
        kind = _v01_kind(node.this, rc, memo)
        return "int" if kind in ("tinyint", "smallint") else kind
    if isinstance(node, exp.Abs):
        kind = _v01_kind(node.this, rc, memo)
        return V01_BIT_TYPES[function_result_type("ABS", build_type(kind)).this] if kind in V01_BIT_RANK else kind
    if isinstance(node, (exp.Min, exp.Max, exp.Window)):
        return _v01_kind(node.this, rc, memo)
    if isinstance(node, exp.Distinct) and len(node.expressions) == 1:
        return _v01_kind(node.expressions[0], rc, memo)
    if isinstance(node, exp.Case):
        kinds = [_v01_kind(i.args.get("true"), rc, memo) for i in node.args.get("ifs") or ()]
        if node.args.get("default") is not None and not isinstance(node.args["default"], exp.Null):
            kinds.append(_v01_kind(node.args["default"], rc, memo))
        kinds = [k for k in kinds if k != "null"]
        if kinds and all(k in V01_BIT_RANK for k in kinds):
            return max(kinds, key=V01_BIT_RANK.index)
    if isinstance(node, exp.Null):
        return "null"
    dtype = sql_type(node, rc)
    return V01_BIT_TYPES.get(dtype.this, "other") if isinstance(dtype, exp.DataType) else None


V01_OPERATOR_SIGNS = {exp.Add: "+", exp.Sub: "-", exp.Mul: "*", exp.Div: "/", exp.Mod: "%"}


def _v01_operator_error(item, rc, memo=None):
    """The operator errors of SQL Server on typed values: unary minus of a bit or of a text (Msg 8117), bit + - * /
    bit and % of a float (Msg 402), - * / % of two texts (Msg 8117, 402). The targets convert the texts to numbers
    (fuzzer seed 372185970: -@a with @a nchar(4) = 1 gave -1)."""
    if isinstance(item, exp.Neg):
        if _v01_kind(item.this, rc, memo) == "bit":
            rc.refuse("R25", node=item, detail=V01_OPERATOR_ERROR % ("8117", "unary minus of a bit"))
        if _v01_is_text(item.this, rc):
            rc.refuse("R25", node=item, detail=V01_OPERATOR_ERROR % ("8117", "unary minus of a text"))
        return
    if not isinstance(item, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
        return
    kinds = (_v01_kind(item.this, rc, memo), _v01_kind(item.expression, rc, memo))
    if kinds == ("bit", "bit"):
        rc.refuse("R25", node=item, detail=V01_OPERATOR_ERROR % ("402", "bit and bit"))
    if isinstance(item, exp.Mod) and "float" in kinds:
        rc.refuse("R25", node=item, detail=V01_OPERATOR_ERROR % ("402", "% of a float"))
    sides = (item.this, item.expression)
    if isinstance(item, exp.Sub) and any(_v01_is_time(side, rc) for side in sides):
        return
    if set(kinds) <= {"text", "other", None} and not isinstance(item, exp.Add) and all(
            _v01_is_text(side, rc) for side in sides):
        rc.refuse("R25", node=item, detail=V01_OPERATOR_ERROR % (
            "402" if isinstance(item, exp.Mod) else "8117", "%s of two texts" % V01_OPERATOR_SIGNS[type(item)]))


def _v01_is_time(node, rc):
    dtype = sql_type(unparen(node), rc)
    return isinstance(dtype, exp.DataType) and dtype.this == T.TIME


def _v01_is_text(node, rc):
    bare = unparen(node)
    dtype = sql_type(bare, rc)
    return isinstance(bare, exp.National) or (isinstance(bare, exp.Literal) and bare.is_string) or (
        isinstance(dtype, exp.DataType) and dtype.this in TEXT_TYPES)


def _v01_bit_operand(node, rc):
    """The operand as an integer of the target: a bit value of PostgreSQL is boolean there (a column, a CAST, ISNULL of
    a bit column) and gets CAST to INT; a literal, the value of a variable and the result of a bit operator are
    integers already."""
    value = node.copy()
    bare = unparen(value)
    if rc.postgres and _v01_tsql_kind(value, rc) == "bit" and not (
            isinstance(bare, exp.Literal) or bare.meta_get("tsql_v01_value") or bare.meta_get("tsql_v01_bit")):
        value = exp.Cast(this=value, to=exp.DataType.build("INT"))
    return _v01_atom(value)


def _v01_null_folds(value, kinds, rc):
    """True when the target folds ``NULL op value`` to NULL without computing ``value`` while SQL Server computes
    it and can raise its error: a POWER or a range guard in it (Msg 232, 220, 8115), or a text that SQL Server
    converts to the number of the other operand and that is not a number literal (Msg 245, 8114: SET @v -=
    '2024-02-29' with @v NULL). Oracle folds every such operation, and so does PostgreSQL: it folds a strict
    operator with a NULL constant at plan time, and the error branches of the run-time errors wait for the run
    time, so a constant value is lost there too."""
    raises = any(isinstance(n, exp.Pow) or n.meta_get("tsql_v01_guard") for n in value.find_all(exp.Case, exp.Pow))
    if not raises and "text" in kinds and set(kinds) & (set(V01_BIT_RANK) | {"decimal", "float"}):
        # (a text against a typed NULL number; text + text is a concatenation)
        bare = unparen(value)
        number = r"\s*[+-]?\d+\s*" if not set(kinds) & {"decimal", "float"} else r"\s*[+-]?(\d+\.?\d*|\.\d+)\s*"
        raises = not (isinstance(bare, exp.Literal) and bare.is_string and re.fullmatch(number, bare.name))
    return raises


def _bits_from(top, operand):
    left = exp.Literal.number(top) if top >= 0 else exp.Neg(this=exp.Literal.number(-top))
    return exp.Sub(this=left, expression=operand)


def _read_masks(item, rc, memo):
    for side, other in (("this", "expression"), ("expression", "this")):
        mask, kind = unparen(item.args[side]), _v01_kind(item.args[other], rc, memo)
        if not isinstance(mask, exp.HexString) or kind not in ("int", "bigint"):
            continue
        bits = 32 if kind == "int" else 64
        value = int(mask.name or "0", 16) % 2 ** bits
        value -= 2 ** bits if value >= 2 ** (bits - 1) else 0
        number = exp.Literal.number(abs(value))
        item.set(side, _v01_typed(exp.Neg(this=number) if value < 0 else number, build_type(kind)))
        memo.clear()


def _xor_bytes(node):
    total, open_nodes = 0, [(node, 1)]
    while open_nodes:
        item, copies = open_nodes.pop()
        copies *= 2 if isinstance(item, exp.BitwiseXor) else 1
        children = list(item.iter_expressions())
        total += 0 if children else copies * len(item.name)
        open_nodes += [(child, copies) for child in children]
    return total


def _v01_bitwise(node, rc):
    """The ~ & | ^ nodes of ``node`` (deepest first) and the operator errors; returns the node
    that holds the place of ``node``."""
    kinds_of = V01_BITWISE + (exp.Neg, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)
    found = [n for n in node.walk(prune=lambda n: n is not node and n.meta_get("tsql_v01_done"))
             if isinstance(n, kinds_of)]
    if rc.oracle and any(isinstance(n, exp.BitwiseXor) for n in found) and _xor_bytes(node) > MAX_BYTES:
        rc.refuse("R51", node=node)
    memo = {}
    for item in sorted(found, key=_v01_depth(node), reverse=True):
        if item.meta_get("tsql_v01_bit") or (item is not node and item.parent is None):
            continue
        _v01_operator_error(item, rc, memo)
        if isinstance(item, exp.Neg):
            continue
        if not isinstance(item, V01_BITWISE):
            kinds = (_v01_kind(item.this, rc, memo), _v01_kind(item.expression, rc, memo))
            if isinstance(item, exp.Div) and all(k in V01_BIT_RANK for k in kinds):
                # an integer division of SQL Server: an operand that P7 did not type (a parenthesised subquery of a
                # compound SET: @v /= (SELECT ..)) gets its integer type, so the typed division of Oracle
                # truncates (5 / 87 is 0 on SQL Server)
                for operand, kind in zip((item.this, item.expression), kinds):
                    if not operand.is_type(*exp.DataType.INTEGER_TYPES):
                        operand.type = exp.DataType.build(V01_BIT_SQL["int" if kind == "bit" else kind])
                        memo.clear()
            others = [o for o in (item.this, item.expression) if not _v01_is_null(unparen(o))]
            if len(others) == 1 and _v01_null_folds(others[0], kinds, rc):
                # Oracle folds NULL - x to NULL and never computes x: a range guard in x cannot raise there, where
                # SQL Server raises the error of x (NULL - POWER(2, 40) is Msg 232; the range guard of a POWER comes
                # after this pass, so a POWER counts as a guard); PostgreSQL folds it too when x is not constant
                rc.refuse("R25", node=item, detail="NULL %s a value that SQL Server computes and can raise an error "
                                                   "for; %s folds the NULL and never computes it. Remove the "
                                                   "NULL operand" % (V01_OPERATOR_SIGNS.get(type(item), "op"),
                                                                     "Oracle" if rc.oracle else "PostgreSQL"))
            if set(kinds) <= {"bit", "tinyint", "smallint"} and not isinstance(item, (exp.Div, exp.Mod)) and any(
                    o.meta_get("tsql_type") for o in (unparen(item.this), unparen(item.expression))):
                # SQL Server computes tinyint and smallint arithmetic in that type (200 + 200 as tinyint is
                # Msg 8115); the targets compute wider, so the result gets the range guard of its type
                kind = max(kinds, key=V01_BIT_RANK.index)
                dtype = exp.DataType.build(V01_BIT_SQL[kind])
                guarded = _v01_once(item.copy(), lambda v: _v01_guard(v, dtype, None), rc)
                guarded = _v01_typed(_v01_exact(guarded, dtype, rc, integral=True), dtype)
                if _v01_size(guarded, rc)[0] > MAX_BYTES:
                    rc.refuse("R51", node=node)
                guarded.meta["tsql_v01_bit"] = True
                if item is node:
                    node = guarded
                else:
                    _v01_put(item, guarded)
                memo.clear()
            continue
        if not isinstance(item, exp.BitwiseNot):
            _read_masks(item, rc, memo)
        operands = [item.this] if isinstance(item, exp.BitwiseNot) else [item.this, item.expression]
        kinds = [_v01_kind(o, rc, memo) for o in operands]
        if any(k not in V01_BIT_RANK for k in kinds):
            shown = ", ".join(k or "not known" for k in kinds)
            rc.refuse("R25", node=item, detail="the operator %s needs integer values (SQL Server raises Msg 402 or "
                                               "8117 for other types; the type here: %s); CAST the operand to an "
                                               "integer type in the query" % (
                                                   {exp.BitwiseNot: "~", exp.BitwiseAnd: "&", exp.BitwiseOr: "|",
                                                    exp.BitwiseXor: "^"}[type(item)], shown))
        kind = max(kinds, key=V01_BIT_RANK.index)
        ints = [_v01_bit_operand(o, rc) for o in operands]
        if rc.oracle and isinstance(item, exp.BitwiseXor) and any(_v01_randoms(o) for o in operands):
            rc.refuse("R25", node=item, detail=V01_RANDOM % "the operand of ^")
        if isinstance(item, exp.BitwiseNot):
            new = _bits_from({"bit": 1, "tinyint": 255}.get(kind, -1), ints[0])
        elif rc.postgres:
            new = type(item)(this=ints[0], expression=ints[1])
        elif isinstance(item, exp.BitwiseAnd):
            new = _func("BITAND", *ints)
        elif isinstance(item, exp.BitwiseOr):
            new = _bits_from(-1, _func("BITAND", *(_bits_from(-1, operand) for operand in ints)))
        else:
            band = _func("BITAND", ints[0].copy(), ints[1].copy())
            new = exp.Sub(this=exp.Add(this=ints[0], expression=ints[1]),
                          expression=exp.Mul(this=exp.Literal.number(2), expression=band))
        new.meta["tsql_v01_bit"] = True
        new = _v01_typed(new, exp.DataType.build(V01_BIT_SQL[kind]))
        if item is node:
            node = _v01_atom(new)
            node.meta["tsql_v01_bit"] = True
        else:
            _v01_put(item, new).meta["tsql_v01_bit"] = True
        memo.clear()
        rc.applied("V01")
    return node


# a random value (RAND, NEWID, NEWSEQUENTIALID, CRYPT_GEN_RANDOM, also a TOP 1 .. ORDER BY NEWID()) is
# computed once by SQL Server. On both targets an uncorrelated scalar subquery runs once per statement (Oracle
# scalar subquery caching, the PostgreSQL InitPlan; measured), a bare function runs at each use and each row.
# So the value is translated only when it is a scalar subquery that the statement uses once and whose form names
# it once (the range guard and the bit CASE name it more than once: they read the inline view of
# _v01_once, which sets v01_copied). The clock functions are not random: SYSDATE,
# SYSTIMESTAMP, CURRENT_TIMESTAMP, LOCALTIMESTAMP (Oracle) and now(), CURRENT_TIMESTAMP, LOCALTIMESTAMP
# (PostgreSQL) keep one value in a statement (measured).
V01_RANDOM = ("the value of %s is random (RAND, NEWID or ORDER BY NEWID()): SQL Server computes it once, the "
              "target would compute it again at each use or row; use a scalar subquery value once, in a "
              "variable of the type of that value")
V01_RANDOM_WHERE = ("a random value (RAND or NEWID) decides whether SELECT @a = .. finds a row: SQL Server tests it "
                    "once for all the variables, the target would test it again for each variable and at each use; "
                    "assign the variables without the random condition")
V01_RANDOM_ROW = ("SELECT @a = .., @b = .. reads a random row (RAND, NEWID or ORDER BY NEWID()): SQL Server assigns "
                  "every variable from the same row, the target would pick a row for each variable; assign one "
                  "variable, or order the rows by a column")

V01_SEQUENCE = ("the value of %s is a sequence value (NEXT VALUE FOR): SQL Server takes one value for the "
                "variable, the target would take a new value at each use or row; name the variable once, in a "
                "statement that reads no rows")


def _v01_randoms(node):
    """The random values of ``node`` (RAND, NEWID, ORDER BY NEWID(), NEWSEQUENTIALID, CRYPT_GEN_RANDOM), counted by
    the one counter of volatile values (``tsql_volatile.volatile_counts``: with the holes of a DateSql)."""
    return volatile_counts(node)[0]


def _v01_reads_rows(node):
    """True when the place of a V01 value is evaluated once for each row of a statement: inside a SELECT with a
    FROM clause, or in an UPDATE, DELETE or MERGE. A variable whose value holds NEXT VALUE FOR is refused there on
    both targets (each row takes a new value, SQL Server one value for the
    variable), and on PostgreSQL also when the statement names it more than once or its form copies it (nextval()
    is new at each name; Oracle gives every NEXTVAL of one row the same value)."""
    parent = node.parent
    while parent is not None:
        if isinstance(parent, (exp.Update, exp.Delete, exp.Merge)) or (
                isinstance(parent, exp.Select) and parent.args.get("from_") is not None):
            return True
        parent = parent.parent
    return False


def _v01_power_guard(source, rc):
    if any(not _v01_in_aggregate(part) and _v01_number_family(part.this, rc) == "int"
           for part in source.find_all(exp.Pow)):
        # X20 of P2 writes the int form of this POWER with the range check of each row (PostgreSQL: CAST
        # AS INT; Oracle: its range guard), so the same rule holds for its row guard: a sorted TOP or a
        # last-row assignment is refused
        _v01_guard_check(rc)


def _v01_in_aggregate(node):
    """True when ``node`` is inside an aggregate of its own SELECT."""
    parent = node.parent
    while parent is not None and not isinstance(parent, exp.Select):
        if is_aggregate(parent):
            return True
        parent = parent.parent
    return False


INT_TEXT_WIDTH = {exp.DataType.Type.TINYINT: 3, exp.DataType.Type.UTINYINT: 3, exp.DataType.Type.SMALLINT: 6,
                  exp.DataType.Type.INT: 11, exp.DataType.Type.BIGINT: 20}

V01_ROWS_GUARD = ("{var} gets one row of a SELECT assignment over more rows (TOP n, or the last row), and the "
                  "type of the value can hold values outside the range of the declared type: SQL Server can "
                  "convert the value of every row before it takes that row (it does when it sorts the rows) and "
                  "stops on the first one out of the range, the target converts only the row that it assigns; "
                  "assign it from an aggregate or from a WHERE on a unique key, or declare a type that holds every "
                  "value")


def _v01_guard_check(rc):
    """A range guard in the value of a SELECT assignment that takes one row of more rows would test only that row:
    refused."""
    if rc.data.get("v01_rows"):
        rc.refuse("R25", detail=V01_ROWS_GUARD.format(var="@" + rc.data["v01_rows"]))


def _v01_range_of(text):
    """(low, high) of a T-SQL type text (int types, decimal(p, s), numeric(p, s), money, smallmoney, bit), or
    None."""
    found = re.match(r"\s*(\w+)\s*(?:\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\))?", (text or "").lower())
    if not found:
        return None
    name, precision, scale = found.group(1), found.group(2), found.group(3)
    kinds = {"tinyint": exp.DataType.Type.TINYINT, "smallint": exp.DataType.Type.SMALLINT,
             "int": exp.DataType.Type.INT, "integer": exp.DataType.Type.INT, "bigint": exp.DataType.Type.BIGINT}
    if name in kinds:
        low, high = INT_RANGES[kinds[name]]
        return Decimal(low), Decimal(high)
    if name == "bit":
        return Decimal(0), Decimal(1)
    if name in ("money", "smallmoney"):
        limit = MONEY_LIMITS[exp.DataType.Type.MONEY if name == "money" else exp.DataType.Type.SMALLMONEY]
        return -limit - Decimal("0.0001"), limit
    if name in ("decimal", "numeric") and precision:
        p, sc = int(precision), int(scale or 0)
        top = Decimal(10) ** (p - sc) - Decimal(1).scaleb(-sc)
        return -top, top
    return None


def _v01_source_range(node, rc):
    """The range of the values that ``node`` can hold by its type (a catalogue column, a typed value, a
    CAST, a literal, MIN, MAX or ABS of them, the one value of a scalar subquery), or None."""
    while isinstance(node, (exp.Paren, exp.Alias)) or (isinstance(node, exp.Subquery) and isinstance(
            node.this, exp.Select) and len(node.this.expressions) == 1):
        node = node.this if not isinstance(node, exp.Subquery) else node.this.expressions[0]
    if isinstance(node, (exp.Min, exp.Max)):
        return _v01_source_range(node.this, rc)
    if isinstance(node, exp.Abs):
        inner = _v01_source_range(node.this, rc)
        return (Decimal(0), max(abs(inner[0]), abs(inner[1]))) if inner else None
    if isinstance(node, exp.Neg):
        inner = _v01_source_range(node.this, rc)
        return (-inner[1], -inner[0]) if inner else None
    if isinstance(node, exp.Literal) and not node.is_string:
        value = _number(node)
        return (value, value) if value is not None else None
    if isinstance(node, exp.Column):
        info = rc.column(node)
        return _v01_range_of(info.tsql) if info is not None else None
    if isinstance(node, (exp.Cast, exp.TryCast)) or node.meta_get("tsql_type"):
        dtype = node.to if isinstance(node, (exp.Cast, exp.TryCast)) else node.type
        if isinstance(dtype, exp.DataType):
            return _v01_range_of(dtype.sql(dialect="tsql"))
    return None


def _v01_fits(source, dtype, rc, margin):
    """True when every value of the type of ``source`` (moved by at most ``margin`` by the rounding of the form)
    lies in the range of the declared type, so the form needs no range guard (and a last-row assignment is not
    refused)."""
    found = _v01_source_range(source, rc)
    own = _v01_range_of(dtype.sql(dialect="tsql"))
    return found is not None and own is not None and own[0] <= found[0] - margin and found[1] + margin <= own[1]


def _v01_scale(text):
    """The scale of a decimal / numeric type text, 0 for an integer type, or None."""
    found = re.match(r"\s*(\w+)\s*(?:\(\s*\d+\s*(?:,\s*(\d+)\s*)?\))?", (text or "").lower())
    if not found:
        return None
    if found.group(1) in ("tinyint", "smallint", "int", "integer", "bigint", "bit"):
        return 0
    return int(found.group(2) or 0) if found.group(1) in ("decimal", "numeric") else None


def _v01_type_fits(source, dtype, rc):
    """True when every value of the source lies in the range of the decimal(p, s) ``dtype`` after the rounding to
    s places (moved by half a unit of the last place when the source has more places): by ``_v01_fits`` (the
    catalogue range) or by the type of the source (``_v01_source_type``: the last-row or TOP form of a SELECT
    assignment reads a column of its own view, whose type P7 gives)."""
    text = dtype.sql(dialect="tsql")
    scale = _v01_scale(text) or 0
    half = Decimal(1).scaleb(-scale) / 2
    if _v01_fits(source, dtype, rc, half):
        return True
    stype = _v01_source_type(source)
    stext = stype.sql(dialect="tsql") if isinstance(stype, exp.DataType) else None
    found, own = _v01_range_of(stext), _v01_range_of(text)
    sscale = _v01_scale(stext)
    margin = Decimal(0) if sscale is not None and sscale <= scale else half
    return found is not None and own is not None and own[0] <= found[0] - margin and found[1] + margin <= own[1]


V01_INT_DATE_PARTS = (exp.Year, exp.Month, exp.Day, exp.Extract, exp.DateDiff)


def _v01_source_type(source):
    """The T-SQL type of a value for the range and width rules: P7's type, except that YEAR, MONTH, DAY, DATEPART
    and DATEDIFF are int on SQL Server (sqlglot types YEAR as TINYINT, so a tinyint variable got no range
    guard for YEAR(order_date) = 2024, which is Msg 220 on SQL Server)."""
    node = source
    while True:
        if isinstance(node, exp.Paren):
            node = node.this
        elif isinstance(node, exp.Subquery) and isinstance(node.this, exp.Select) \
                and len(node.this.expressions) == 1:
            node = node.this.expressions[0].unalias()
        else:
            break
    if isinstance(node, V01_INT_DATE_PARTS) or (
            isinstance(node, exp.Anonymous) and (node.meta_get("tsql") or node.name).upper() in V01_INT_NAMES):
        return exp.DataType.build("INT")
    return getattr(source, "type", None)


def _v01_build(action, source, dtype, family, rc):
    """The target form of a "value" cell of the V01 table (source: the value node, moved into the form). A real
    variable (float(1..24)) holds the binary32 of its value: every
    value is ``CAST(v AS real)`` (``_v01_target_type``), also a float value that the table keeps, so the
    conversion owner rounds it to binary32 or refuses the source that its table does not certify."""
    target = _v01_target_type(dtype, rc)
    if action == "null_cast":
        return _v01_typed(exp.Cast(this=source, to=target), dtype)
    if action == "keep" and is_real(dtype):
        return _v01_typed(exp.Cast(this=source, to=target), dtype)
    if action == "keep" and _v01_class(dtype) == "float" and is_real(sql_type(source)):
        return _v01_typed(exp.Cast(this=source, to=target), dtype)
    if action == "keep":
        stype = _v01_source_type(source)
        # an integer value of a type that P7 does not give (AVG, POWER, a division: DOUBLE) can be any bigint
        srange = INT_RANGES.get(stype.this if stype is not None else None, INT_RANGES[exp.DataType.Type.BIGINT])
        if _v01_class(dtype) == "int" and not (INT_RANGES[dtype.this][0] <= srange[0]
                                               and srange[1] <= INT_RANGES[dtype.this][1]):
            _v01_guard_check(rc)
            # the guard keeps the value of its source (its ELSE only raises): integral when the source is
            integral = rc.postgres and _v01_pg_int(source, rc)
            return _v01_typed(_v01_exact(_v01_once(source, lambda v: _v01_guard(v, dtype, None), rc), dtype, rc,
                                         integral=integral), dtype)  # narrower
        if _v01_class(dtype) == "date" and rc.postgres and not _v01_pg_date(source):
            # a date value of SQL Server whose PostgreSQL form can be a timestamp (DATEADD writes + INTERVAL)
            return _v01_typed(exp.Cast(this=source, to=exp.DataType.build("DATE")), dtype)
        return _v01_typed(_v01_exact(source, dtype, rc), dtype)  # an integer or bit value
    if action == "cast":
        if dtype.this in MONEY_LIMITS and _v01_fits(source, dtype, rc, Decimal(0)):
            # a value whose type cannot leave the money range (decimal(12,2), money) needs no guard
            return _v01_typed(exp.Cast(this=source, to=target), dtype)
        if dtype.this in MONEY_LIMITS:  # SQL Server Msg 8115 above the limit
            _v01_guard_check(rc)
            return _v01_typed(_v01_once(source, lambda v: _v01_guard(v, dtype, target), rc), dtype)
        if dtype.this == exp.DataType.Type.DECIMAL and not _v01_type_fits(source, dtype, rc):
            # a decimal(p, s) that can overflow (Msg 8115): the CAST raises for the assigned row only; SQL Server
            # converts every row of a TOP n or last-row assignment (fuzzer gate seed 4198551529: TOP (2) @a =
            # CONVERT(int, unit_price) with @a decimal(6,3))
            _v01_guard_check(rc)
        return _v01_typed(exp.Cast(this=source, to=target), dtype)
    if action == "cast_int":
        # a bit (boolean on PostgreSQL, which casts it to INT only) to an integer type
        return _v01_typed(_v01_exact(exp.Cast(this=source, to=exp.DataType.build("INT")), dtype, rc), dtype)
    if action in ("trunc_int", "round_int"):
        # an integer type truncates toward zero (CAST alone rounds on both targets); money -> integer rounds half
        # away from zero on SQL Server (measured: $2.5 -> 3, -$15.5 -> -16; Oracle and PostgreSQL ROUND do the same)
        def rounded(value):
            # an integer value (typed bigint): the X05 rule of P2 (CAST of a non-integer AS int) adds no second
            # TRUNC around it
            node = _func("TRUNC", value) if action == "trunc_int" else \
                _func("ROUND", value, exp.Literal.number(0))
            return _v01_typed(node, build_type("bigint"))
        if _v01_guarded(dtype, rc) and not _v01_fits(source, dtype, rc, Decimal("0.5")):
            _v01_guard_check(rc)
            return _v01_typed(_v01_exact(_v01_once(source, lambda v: _v01_guard(rounded(v), dtype, target), rc),
                                         dtype, rc), dtype)
        return _v01_typed(exp.Cast(this=rounded(source), to=target), dtype)
    if action == "bit_case":
        def case(value):
            return exp.Case(ifs=[exp.If(this=exp.NEQ(this=value, expression=exp.Literal.number(0)),
                                        true=exp.Literal.number(1)),
                                 exp.If(this=exp.EQ(this=value.copy(), expression=exp.Literal.number(0)),
                                        true=exp.Literal.number(0))])
        return _v01_typed(_v01_once(source, case, rc), dtype)
    if action == "date_trunc":
        # DATE drops the time: Oracle CAST AS DATE keeps it, TRUNC drops it
        new = _func("TRUNC", source) if rc.oracle else exp.Cast(this=source, to=exp.DataType.build("DATE"))
        return _v01_typed(new, dtype)
    if action == "date_trunc_strict":
        # a source of unknown type: forms that raise an error for a text source (PostgreSQL CAST AS DATE would
        # read the text with its DateStyle, not with the DATEFORMAT of SQL Server)
        if rc.oracle:
            return _v01_typed(_func("TRUNC", source), dtype)
        inner = _func("DATE_TRUNC", exp.Literal.string("day"), source)
        return _v01_typed(exp.Cast(this=inner, to=exp.DataType.build("DATE")), dtype)
    if action == "to_timestamp" and family == "date" and _v01_class(dtype) != "datetime2":
        def ranged(value):
            node = exp.Cast(this=value, to=dtype.copy())
            node.meta["tsql_v01_ranged"] = True
            return node
        if rc.data.get("v01_rows"):
            rc.warn("W30", rule="V01", names="@%s (the rows that the assignment does not take)" % rc.data["v01_rows"])
        fence = any(part.meta_get("tsql_v01_ranged") for part in source.find_all(exp.Cast))
        return _v01_typed(_v01_once(source, ranged, rc, fence), dtype)
    if action == "to_timestamp":
        return _v01_typed(exp.Cast(this=source, to=target), dtype)

    if action == "substr":
        length = text_length(dtype)
        length = 1 if length is None else length
        stype = sql_type(source, rc)
        padded = text_length(stype) if stype is not None and stype.this in (exp.DataType.Type.CHAR,
                                                                            exp.DataType.Type.NCHAR) else None
        if rc.postgres and isinstance(padded, int):
            # a char(n) value keeps its blanks on SQL Server; PostgreSQL drops them when bpchar becomes text
            source = _func("RPAD", source, exp.Literal.number(padded))
        inner = _func("SUBSTR", source, exp.Literal.number(1), exp.Literal.number(length))
        if _v01_class(dtype) == "char":
            inner = exp.Cast(this=inner, to=target)  # char(n) pads with blanks
        return _v01_typed(inner, dtype)
    if action == "int_text":
        length = text_length(dtype)
        length = 1 if length is None else length
        stype = _v01_source_type(source)
        digits = INT_TEXT_WIDTH.get(stype.this if stype is not None else None, 20)
        known = sql_type(source, rc)
        if isinstance(length, int) and length < digits and isinstance(known, exp.DataType) \
                and INT_TEXT_WIDTH.get(known.this, digits) < digits:
            source, digits = _v01_build("keep", source, known, family, rc), INT_TEXT_WIDTH[known.this]
        if isinstance(length, int) and length < digits:
            rc.refuse("R25", node=source, detail="a variable of type %s gets an integer value of up to %d "
                                                 "characters (SQL Server gives '*' or Msg 8115 when it does not "
                                                 "fit); declare a longer variable"
                      % (_v01_shown(dtype), digits))
        cast_to = target if _v01_class(dtype) != "text_max" else exp.DataType.build("VARCHAR(20)")
        return _v01_typed(exp.Cast(this=source, to=cast_to), dtype)
    rc.refuse("R25", node=source, detail="internal: the action %s for a value of a variable has no code" % action)
    return source


def _is_null_cast(node):
    return isinstance(node, exp.Cast) and isinstance(node.this, exp.Null)
