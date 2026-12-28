import re

from sqlglot import exp

from . import tsql_binding
from .tsql_arguments import FLOAT_PARAMETERS
from .tsql_arithmetic import FLOAT_AGGREGATES, FLOAT_AGGREGATE_NAMES, VARIANCE_AGGREGATES
from .tsql_assign import (RAW_UUID_DETAIL, StarColumn, _binding_values, _fold_exact, _fold_float, _output_origin,
                          holds_raw_uuid, shown_outputs, uuid_storages)
from .tsql_base import (ARITHMETIC, COMPARISONS, NULL_COLUMN, NUMBER_KINDS, TEXT_TYPES, T, build_type, dtype_text,
                        is_star, is_untyped_null, node_position, text_length, text_literal_type, tsql_name, unparen,
                        unwrap_query, user_function)
from .tsql_codes import REFUSAL_VARIANTS
from .tsql_nodes import NULL_SAFE, _bare, is_aggregate, is_choose, made, own_parts, window_function
from .tsql_outputs import _select_sources, _source_name, _star_sources
from .tsql_types import _kind_from, _pg_derived_items, _width_parts, kind, kind_of, sql_type

# -- static errors of SQL Server --

CONDITIONS = (exp.Predicate, exp.Connector, exp.Not)
VALUE_PARENTS = (exp.Alias, exp.Select, exp.Cast, exp.TryCast, exp.Predicate, exp.Binary, exp.Func, exp.Tuple,
                 exp.Values, exp.Ordered, exp.Group, exp.Case, exp.Neg, exp.Bracket)
BIT_AGGREGATES = (exp.Max, exp.Min) + FLOAT_AGGREGATES
BIT_AGGREGATE_NAMES = {"STDEVP": "STDEVP", "VAR": "VAR", "VARP": "VARP", "STDDEV": "STDEV"}
NO_NUMBER_KINDS = ("text", "date", "time", "uuid")
NON_TEXT_KINDS = ("int", "float", "decimal", "money", "bit", "date", "time", "uuid")


def _slot(node):
    """(parent, arg key) of ``node`` above its parentheses."""
    child, parent = node, node.parent
    while isinstance(parent, (exp.Paren, exp.Escape)):
        child, parent = parent, parent.parent
    return parent, child.arg_key


def _value_slot(node):
    """True when the condition ``node`` stands where T-SQL takes a value (a select item, a CAST, an operand, a
    function argument, a CASE result, the value of SET): T-SQL has no boolean value there (Msg 102). A select item
    ``a = b`` is the T-SQL alias (or variable) form."""
    parent, key = _slot(node)
    if parent is None or isinstance(parent, (exp.Connector, exp.Not, exp.Where, exp.Having, exp.Join, exp.When,
                                             exp.Merge, exp.Exists)):
        return False
    if isinstance(parent, exp.If):
        return key != "this"
    if isinstance(parent, exp.SubqueryPredicate) or isinstance(parent, exp.Select) and isinstance(node, exp.EQ) \
            and node.parent is parent:
        return False
    return isinstance(parent, VALUE_PARENTS)


def _boolean_column(node, rc):
    """True when the TRUE or FALSE that SQLGlot read as a boolean ``node`` names a column in scope (the binding
    resolver): it becomes that column reference. ``x IS TRUE`` names no column."""
    if isinstance(node.parent, exp.Is):
        return False
    column = exp.Column(this=exp.to_identifier("TRUE" if node.this else "FALSE"))
    node.replace(column)
    try:
        found = tsql_binding.binding_of(column, rc) is not None
    except Exception:
        found = False
    if not found:
        column.replace(node)
    return found


SQLGLOT_VALUES_ALIAS = "_values"


def _is_values_body(query):
    source = query.args.get("from_") if isinstance(query, exp.Select) else None
    return source is not None and isinstance(source.this, exp.Values) \
        and source.this.alias == SQLGLOT_VALUES_ALIAS and not source.this.args["alias"].columns


def cte_queries(statement, rc):
    """R25 for a CTE whose body is an INSERT, UPDATE, DELETE, MERGE or DDL statement or a VALUES list (Msg 156;
    PostgreSQL runs a data-modifying CTE also in a Read, and both targets a VALUES list). Each statement of the batch
    is checked before the reduction, which drops a CTE that nothing reads."""
    for cte in statement.find_all(exp.CTE):
        body = unwrap_query(cte.this)
        if not isinstance(body, exp.Query) or _is_values_body(body):
            rc.refuse("R25", node=cte.args.get("alias") or cte, detail="the common table expression %s holds a "
                      "statement that is not a SELECT (Msg 156 on SQL Server)" % cte.alias_or_name)


def syntax_errors(root, rc):
    """P5 (before the structural rules make nodes): SQLGlot reads forms that SQL Server rejects at compile time, and
    PostgreSQL runs them: TRUE and FALSE are no T-SQL keywords (SQL Server reads a column name: Msg 207), and a
    condition in a value position (``SELECT (a > 1)``, ``CAST(a > 1 AS bit)``, ``SET b = a > 1``,
    ``WHERE b = (a > 1)``, ``IS TRUE``) is Msg 102. Each is R25 on both targets (PostgreSQL returned or wrote booleans)."""
    for node in list(root.walk()):
        if isinstance(node, exp.Boolean) and not _boolean_column(node, rc):
            rc.refuse("R25", node=node, detail="TRUE and FALSE are no T-SQL keywords: SQL Server reads a column name "
                                               "(Msg 207)")
        if isinstance(node, CONDITIONS) and not (isinstance(node, exp.SubqueryPredicate)
                                                 and not isinstance(node, exp.Exists)) and _value_slot(node):
            rc.refuse("R25", node=node, detail="a condition in a value position raises Msg 102 on SQL Server (T-SQL "
                                               "has no boolean value: write CASE WHEN .. THEN 1 ELSE 0 END)")
    return None


def _condition_values(root):
    """The nodes in the condition slots of ``root`` (WHERE, HAVING, JOIN .. ON, CASE WHEN, IIF, NOT, AND, OR, MERGE
    ON and its WHEN .. AND), above their parentheses."""
    for node in root.find_all(exp.Where, exp.Having, exp.Join, exp.If, exp.Not, exp.Connector, exp.Merge, exp.When):
        if isinstance(node, (exp.Where, exp.Having, exp.Not)):
            slots = [node.this]
        elif isinstance(node, (exp.Join, exp.Merge)):
            slots = [node.args.get("on")]
        elif isinstance(node, exp.When):
            slots = [node.args.get("condition")]
        elif isinstance(node, exp.If):
            if isinstance(node.parent, exp.Case) and node.parent.this is not None:
                continue
            slots = [node.this]
        else:
            slots = [node.this, node.expression]
        for value in slots:
            if value is not None:
                yield unparen(value)


def _condition_errors(root, rc):
    """A value of a known type (a bit column, a variable, a number, a text) in a condition slot (WHERE, HAVING, ON,
    CASE WHEN, IIF, NOT, AND, OR): Msg 4145 (PostgreSQL read a boolean bit column as the condition; DELETE ..
    WHERE is_active deleted rows). NULL there is no condition either, where both targets read it as unknown."""
    for value in _condition_values(root):
        if made(value) or isinstance(value, (exp.Boolean, exp.Escape, exp.Exists) + CONDITIONS):
            continue
        if isinstance(value, exp.Null):
            rc.refuse("R25", node=value.parent, detail="NULL as a condition is an error on SQL Server (write a "
                                                       "comparison, for example x IS NULL)")
        k = kind_of(value)
        if k in NON_TEXT_KINDS + ("text",) or isinstance(value, (exp.Column, exp.Literal)):
            rc.refuse("R25", node=value, detail="a %s value as a condition raises Msg 4145 on SQL Server (write a "
                                                "comparison, for example x = 1)" % (k or "column"))


def _branch_values(origin, rc):
    if origin is None or origin.kind not in ("derived", "values"):
        return ()
    count = len(tsql_binding.set_leaves(origin.source) if origin.kind == "derived" else origin.source.expressions)
    items = _binding_values(origin, rc)
    if len(items) < count and origin.index is not None:
        items = tsql_binding._output_items(origin, rc)
    return items if len(items) == count else ()


def _only_nulls(column, rc):
    waiting, read = [column], set()
    while waiting:
        value = waiting.pop()
        if isinstance(value, exp.Expression):
            value = unparen(value.unalias())
            if is_untyped_null(value) or value.meta_get(NULL_COLUMN):
                continue
        origin = _output_origin(value, rc) if isinstance(value, (exp.Column, StarColumn)) else None
        key = (id(origin.source), origin.columns, origin.name) if origin is not None else None
        if key is not None and key in read:
            continue
        read.add(key)
        items = _branch_values(origin, rc)
        if not items:
            return False
        waiting.extend(items)
    return True


def _aggregate_errors(root, rc):
    """MAX, MIN, SUM, AVG, STDEV, STDEVP, VAR and VARP of a bit value (also DISTINCT and OVER): Msg 8117 (Oracle
    returned a number; COUNT, COUNT(DISTINCT) and GROUPING take a bit). These and COUNT of a NULL without a type and of
    a column that holds only such NULLs (measured for COUNT, MAX, SUM and AVG): Msg 8117 (both targets gave NULL or 0).
    SUM, AVG, STDEV, STDEVP, VAR and VARP take a number only: a text, a date or time and a uniqueidentifier are Msg 8117
    too (Oracle converted the text)."""
    for node in root.find_all(*BIT_AGGREGATES, exp.Count, exp.Anonymous):
        if made(node) or user_function(node):
            continue
        if isinstance(node, exp.Anonymous):
            name = BIT_AGGREGATE_NAMES.get((node.name or "").upper())
            arg = node.expressions[0] if name and node.expressions else None
        else:
            name = BIT_AGGREGATE_NAMES.get(node.key.upper(), node.key.upper())
            arg = node.this
        if isinstance(arg, exp.Distinct):
            arg = arg.expressions[0] if arg.expressions else None
        if arg is not None and not isinstance(node, exp.Count) and kind_of(arg) == "bit":
            rc.refuse("R25", node=node, detail="%s of a bit value raises Msg 8117 on SQL Server (operand data type bit "
                                               "is invalid; CAST it to int)" % name)
        if arg is not None and not isinstance(node, (exp.Max, exp.Min, exp.Count)) \
                and _typed_kind(arg) in NO_NUMBER_KINDS:
            rc.refuse("R25", node=node, detail="%s of a %s value raises Msg 8117 on SQL Server (CAST it to a number)"
                                               % (name, dtype_text(sql_type(arg))))
        nulls = arg is not None and name is not None and (
            "a column that holds only NULL without a type"
            if isinstance(unparen(arg), exp.Column) and _only_nulls(unparen(arg), rc)
            else is_untyped_null(arg) and "NULL")
        if nulls:
            rc.refuse("R25", node=node, detail="%s of %s raises Msg 8117 on SQL Server (operand data type NULL is "
                                               "invalid; CAST the NULL to a type)" % (name, nulls))


def _aggregated_value(node):
    value = node.expressions[0] if isinstance(node, exp.Anonymous) and node.expressions else node.this
    return value.this if isinstance(value, exp.Order) else value


def _outer_aggregate_errors(root, rc):
    for node in root.find_all(exp.AggFunc, exp.Anonymous):
        if made(node) or not is_aggregate(node) or window_function(node):
            continue
        value = _aggregated_value(node)
        columns = own_parts(value, exp.Column) if isinstance(value, exp.Expression) else []
        if len(columns) < 2:
            continue
        bindings = [tsql_binding.resolve(column, rc, keys=False) for column in columns]
        read = {(column.name.lower(), None if binding is None else id(binding.origin.scope))
                for column, binding in zip(columns, bindings)}
        if len(read) > 1 and any(binding is not None and binding.kind == "outer" for binding in bindings):
            rc.refuse("R25", node=node, detail="an aggregate of a column of an outer query together with another "
                                               "column raises Msg 8124 on SQL Server; join the two sources in a "
                                               "derived table and aggregate there")


UUID_COMPARISONS = COMPARISONS + NULL_SAFE
UUID_CHOICES = (exp.Case, exp.If, exp.Coalesce, exp.Nullif, exp.Lag, exp.Lead)
UUID_CARRIERS = UUID_COMPARISONS + UUID_CHOICES + (
    exp.Is, exp.In, exp.Between, exp.Count, exp.Exists, exp.Connector, exp.Max, exp.Min, exp.FirstValue, exp.LastValue,
    exp.IgnoreNulls, exp.RespectNulls, exp.Any, exp.All, exp.Dot)


def _uuid_meetings(node, rc):
    """The groups of values of ``node`` that SQL Server compares or that share one result."""
    if isinstance(node, UUID_COMPARISONS + (exp.Nullif,)):
        if isinstance(node, exp.EQ) and isinstance(node.parent, exp.Update):
            return []
        return [[node.this, node.expression]]
    if isinstance(node, exp.In):
        return [[node.this, node.args.get("query")] + node.expressions]
    if isinstance(node, exp.Between):
        return [[node.this, node.args.get("low"), node.args.get("high")]]
    if isinstance(node, exp.SetOperation) and not isinstance(node.parent, exp.SetOperation):
        leaves = [shown_outputs(leaf, rc) for leaf in tsql_binding.set_leaves(node) if isinstance(leaf, exp.Select)]
        return [[row[i] for row in leaves if i < len(row)] for i in range(max(map(len, leaves), default=0))]
    if isinstance(node, exp.Case) and node.this is not None:
        return [[node.this] + [i.this for i in node.args.get("ifs") or ()], [node]]
    return [[node]] if isinstance(node, UUID_CHOICES) else []


def _uuid_storage_errors(root, rc):
    """Oracle: a uniqueidentifier of a RAW(16) column that meets a text: compared with it, in one CASE, COALESCE or set
    operation with it, or read as text (a CAST, a function, an operator). Oracle writes a RAW value as 32 digits
    without hyphens, so the comparison and the text differ from SQL Server (R25). A RAW value beside a RAW value,
    COUNT, GROUP BY and IS NULL need no text; the writes are ``_raw_uuid_write``'s."""
    if not holds_raw_uuid(root, rc):
        return
    for node in root.walk():
        if made(node):
            continue
        for values in _uuid_meetings(node, rc):
            if set().union(*(uuid_storages(v, rc) for v in values if v is not None)) == {"raw", "text"}:
                rc.refuse("R25", node=node, detail=RAW_UUID_DETAIL % "meets a value of another form")
        if isinstance(node, (exp.Cast, exp.Func, exp.Binary)) and not isinstance(node, UUID_CARRIERS):
            if any("raw" in uuid_storages(v, rc) for v in node.iter_expressions()
                   if not isinstance(v, (exp.DataType, exp.Identifier))):
                rc.refuse("R25", node=node, detail=RAW_UUID_DETAIL % "is read as text")


def _typed_kind(node):
    return _kind_from(node, sql_type(node), True)


def _text_argument_errors(root, rc):
    """Argument 1 of SUBSTRING and of TRIM (no LEADING, TRAILING or set: LTRIM and RTRIM convert) that is no text:
    Msg 8116 (Oracle read the number or date as its text). UPPER, LOWER and TRIM of a time or datetimeoffset value
    are refused because their varchar text is not written here."""
    for node in root.find_all(exp.Substring, exp.Trim):
        if made(node) or isinstance(node, exp.Trim) and (node.args.get("expression") is not None or (
                node.text("position") or "BOTH").upper() != "BOTH"):
            continue
        k = kind_of(node.this)
        if k in NON_TEXT_KINDS:
            rc.refuse("R25", node=node, detail="a %s argument 1 of %s raises Msg 8116 on SQL Server (CAST it to "
                                               "varchar)" % (k, "SUBSTRING" if isinstance(node, exp.Substring)
                                                             else "TRIM"))
    for node in root.find_all(exp.Upper, exp.Lower, exp.Trim):
        dtype = sql_type(node.this) if node.this is not None and not made(node) else None
        if dtype is not None and (kind(dtype) == "time" or dtype.this == T.TIMESTAMPTZ):
            rc.refuse("R25", node=node, detail="%s of a %s value (SQL Server converts it to its varchar text, which "
                                               "the translator does not write for this type)" % (
                                                   node.key.upper(), dtype.sql(dialect="tsql")))


def _top_count_errors(root, rc):
    """A TOP count of a bit, float, decimal or money type without PERCENT: Msg 1060 (Oracle read TOP (-1E0) as no
    rows)."""
    for limit in root.find_all(exp.Limit):
        options = limit.args.get("limit_options")
        if options is not None and options.args.get("percent") or limit.expression is None:
            continue
        k = kind_of(_bare(limit.expression))
        if k in ROW_COUNT_REJECTED:
            rc.refuse("R25", node=limit, detail="a TOP count of a %s value raises Msg 1060 on SQL Server (the count "
                                                "must be an integer)" % k)


def _window_arg(window, key):
    """The part ``key`` ("spec", "order") of the window ``window``: its own, else the one of the named window that it
    uses (``Select.args["windows"]``, also through a chain of names), else None."""
    select, seen = window.find_ancestor(exp.Select), set()
    while window is not None:
        if window.args.get(key) is not None:
            return window.args[key]
        name = (window.alias or "").lower()
        if not name or name in seen:
            return None
        seen.add(name)
        window = next((w for w in (select.args.get("windows") or () if select is not None else ())
                       if w.name.lower() == name), None)
    return None


FRAME_SUM_AGGREGATES = (exp.Sum, exp.Avg)


def _frame_bound(spec, side):
    """(the text of the bound, its side) of the window frame ``spec`` at ``side`` ("start" or "end")."""
    value = spec.args.get(side)
    text = value if isinstance(value, str) or value is None else value.sql(dialect="tsql")
    return (text.upper() if text else None), spec.args.get(side + "_side")


FRAME_DETAIL = {
    "oracle": "%s in a window frame that does not start at UNBOUNDED PRECEDING: Oracle moves the frame by "
              "adding the new row and taking away the old one, where SQL Server adds the rows of each frame (SUM(x) "
              "OVER (ORDER BY k ROWS 2 PRECEDING) of 2.45, 2.55 and 15.5 after the rows 1E16, 1 and -1E16 is 17.5 on "
              "Oracle, 20.5 on SQL Server)",
    "postgres": "%s in a window frame that ends at UNBOUNDED FOLLOWING and does not start at UNBOUNDED "
                "PRECEDING: SQL Server adds the rows from the last row of the partition back to the first row of the "
                "frame, where PostgreSQL adds them from the first row (SUM(x) OVER (ORDER BY k ROWS BETWEEN CURRENT "
                "ROW AND UNBOUNDED FOLLOWING) is 28.6 on SQL Server and 26.20099983215332 on PostgreSQL for the same "
                "16 rows)",
}


def float_frame_order(root, rc):
    """Measured on SQL Server 2022, Oracle 19c and
    PostgreSQL 16 with 16 float rows that hold 1E16, -1E16, 1E10 and -1E10, and 14 frames): SUM and AVG of a float,
    and STDEV, STDEVP, VAR and VARP of a number (which SQL Server and the translation compute in float), in a window
    frame. SQL Server adds the rows of each frame in the order of the window; a frame that ends at UNBOUNDED FOLLOWING
    and starts after UNBOUNDED PRECEDING it adds from the last row back. Oracle gave the SQL Server bits only for a
    frame that starts at UNBOUNDED PRECEDING and for a frame of one row (ROWS CURRENT ROW, ROWS BETWEEN 1 FOLLOWING
    AND 1 FOLLOWING); it moves every other frame by addition and subtraction (R25);
    PostgreSQL gave them for every frame but one that ends at UNBOUNDED FOLLOWING after a moving start (R25). The
    order of the rows of a partition without ORDER BY is a known difference (row OV23). The frame can stand in a
    named window (``_window_arg``)."""
    for window in root.find_all(exp.Window):
        spec = _window_arg(window, "spec")
        aggregate = window.this
        if made(window) or spec is None or aggregate is None:
            continue
        start, end = _frame_bound(spec, "start"), _frame_bound(spec, "end")
        if start == ("UNBOUNDED", "PRECEDING") or start == (end if end[0] is not None else ("CURRENT ROW", None)):
            continue
        if rc.postgres and not (spec.args.get("end") == "UNBOUNDED" and spec.args.get("end_side") == "FOLLOWING"):
            continue
        if isinstance(aggregate, exp.Anonymous) and (aggregate.name or "").upper() in FLOAT_AGGREGATE_NAMES:
            name, args, numbers = aggregate.name, list(aggregate.expressions), NUMBER_KINDS
        elif isinstance(aggregate, VARIANCE_AGGREGATES):
            name, args, numbers = "stdev", [aggregate.this], NUMBER_KINDS
        elif isinstance(aggregate, FRAME_SUM_AGGREGATES):
            name, args, numbers = aggregate.key, [aggregate.this], ("float",)
        else:
            continue
        value = args[0] if len(args) == 1 else None
        if isinstance(value, exp.Distinct):
            value = value.expressions[0] if len(value.expressions) == 1 else None
        if value is not None and kind_of(_bare(value)) in numbers:
            rc.refuse("R25", node=window, detail=FRAME_DETAIL[rc.target] % ("%s of a %s" % (
                name.upper(), "float" if kind_of(_bare(value)) == "float" else "number (read as float)")))


ROW_COUNT_REJECTED = ("bit", "float", "decimal", "money")
ARGUMENT_KIND_ERRORS = (
    (exp.Substring, "SUBSTRING", ("start", "length"), ("bit", "float", "money"), "8116"),
    (exp.Stuff, "STUFF", ("start", "length"), ("bit", "float", "money"), "8116"),
    (exp.StrPosition, "CHARINDEX", ("position",), ("bit", "float", "money"), "8116"),
    (exp.DateAdd, "DATEADD", ("expression",), ("bit",), "8116"),
    (exp.Round, "ROUND", ("decimals", "truncate"), ("bit",), "8116"),
    (exp.Ntile, "NTILE", ("this",), ROW_COUNT_REJECTED, "4116"),
    (exp.Offset, "OFFSET", ("expression",), ROW_COUNT_REJECTED, "10743"),
    (exp.Fetch, "FETCH", ("count",), ROW_COUNT_REJECTED, "1060"),
    (exp.Anonymous, "STR", (1, 2), ROW_COUNT_REJECTED, "8116"),
)


def _constant_literal(node):
    """The literal of an ORDER BY, GROUP BY or window item that is a constant that the user wrote (a number or a text
    literal, also in parentheses; not the value of a variable that V01 folded, which SQL Server accepts there), else
    None."""
    while isinstance(node, exp.Paren):
        node = node.this
    return node if isinstance(node, exp.Literal) and not node.meta_get("tsql_v01_value") else None


CONSTANT_KEY_NODES = (exp.Literal, exp.Null, exp.HexString, exp.Paren, exp.Neg, exp.Add, exp.Sub, exp.Mul, exp.Div,
                      exp.Mod, exp.Cast, exp.TryCast, exp.DataType, exp.DataTypeParam, exp.Abs, exp.Coalesce, exp.Case,
                      exp.If, exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.And, exp.Or, exp.Not,
                      exp.National, exp.Ascii, exp.Chr, exp.StrPosition, exp.Concat, exp.ConcatWs, exp.Left,
                      exp.Length, exp.Trim, exp.Replace, exp.Repeat, exp.Reverse, exp.Right, exp.Soundex, exp.Space,
                      exp.Stuff, exp.Substring, exp.Translate, exp.Unicode, exp.Acos, exp.Asin, exp.Atan, exp.Atan2,
                      exp.Ceil, exp.Cos, exp.Cot, exp.Degrees, exp.Exp, exp.Floor, exp.Ln, exp.Log, exp.Pi, exp.Pow,
                      exp.Radians, exp.Round, exp.Sign, exp.Sin, exp.Sqrt, exp.Tan, exp.DateAdd, exp.DateDiff,
                      exp.TimeStrToTime, exp.TsOrDsToDate, exp.DateFromParts, exp.Extract, exp.TimestampFromParts,
                      exp.TimestampTrunc, exp.Day, exp.Month, exp.Year, exp.LastDay, exp.Greatest, exp.Least,
                      exp.Convert, exp.Nullif, exp.JSONExtractScalar, exp.JSONExtract, exp.JSONPath,
                      exp.JSONPathKey, exp.JSONPathRoot)
CONSTANT_KEY_FUNCTIONS = frozenset({"NCHAR", "PATINDEX", "STR", "LOG10", "DATENAME", "DATETIME2FROMPARTS",
                                    "SMALLDATETIMEFROMPARTS", "TIMEFROMPARTS", "TODATETIMEOFFSET", "ISNUMERIC",
                                    "DATALENGTH"})


def _constant_key_node(item):
    """True for a node of a constant ORDER BY key (``_constant_key``): a node of ``CONSTANT_KEY_NODES``, a kept
    function of ``CONSTANT_KEY_FUNCTIONS``, or the date part of a date function (not the name of a @@ variable)."""
    if isinstance(item, exp.Anonymous):
        return (item.name or "").upper() in CONSTANT_KEY_FUNCTIONS
    if isinstance(item, exp.Var):
        return not isinstance(item.parent, exp.Parameter)
    return isinstance(item, CONSTANT_KEY_NODES)


def _constant_key(node):
    """True for an ORDER BY key that SQL Server reads as a constant expression: NULL, CAST(NULL AS int), 1 + 1, 'a' +
    'b', ABS(1), COALESCE(NULL, 1), CASE WHEN 1 = 1 THEN 1 END, 0x01 and -1 raise Msg 408 in the ORDER BY of a query
    (-1 Msg 108) and Msg 5308 or 5309 in the ORDER BY of a window or of WITHIN GROUP. The value of a variable (V01:
    ORDER BY @a + 1, OVER (ORDER BY @a)), ISNULL(NULL, 1), GETDATE(), NEWID() and (SELECT NULL) are accepted there,
    so a key with such a node, a column or a node that a rule made is no constant.

    The functions that SQL Server folds: ASCII, CHAR, NCHAR, CHARINDEX, PATINDEX, CONCAT,
    CONCAT_WS, LEFT, RIGHT, LEN, DATALENGTH, LTRIM, RTRIM, TRIM, REPLACE, REPLICATE, REVERSE, SOUNDEX, SPACE, STR,
    STUFF, SUBSTRING, TRANSLATE, UNICODE, the math functions (ABS, ACOS .. TAN, CEILING, FLOOR, LOG, LOG10, PI,
    POWER, SQUARE, ROUND, SIGN, SQRT), DATEADD, DATEDIFF, DATEDIFF_BIG, DATEPART, DATENAME, DAY, MONTH, YEAR, EOMONTH,
    DATETRUNC, the FROMPARTS functions, TODATETIMEOFFSET, GREATEST, LEAST, CONVERT, TRY_CONVERT, NULLIF, ISNUMERIC,
    JSON_VALUE and JSON_QUERY raise Msg 408 in the ORDER BY of a query and Msg 5308 or 5309 in a window; UPPER,
    LOWER, FORMAT, QUOTENAME, ISDATE, PARSE, TRY_PARSE, CHOOSE, AT TIME ZONE, OBJECT_ID, OBJECT_NAME, DB_NAME, the
    user and the clock functions, NEWID and @@VERSION are accepted there (no node of the list)."""
    for item in node.walk():
        if not _constant_key_node(item) or item.meta_get("tsql_v01_value") or made(item) \
                or (isinstance(item, exp.Coalesce) and item.args.get("is_null")):
            return False
    return True


KEY_FAULTS = {"zero": "8134", "overflow": "8115", "invalid": "3623"}
KEY_DOMAIN_STEPS = (exp.Sqrt, exp.Ln, exp.Log)


def _constant_function_key(key):
    """True for a key of constants: the nodes of ``_constant_key`` and the float functions of ``FLOAT_PARAMETERS``,
    LOG and POWER (no column, variable value, subquery or other function)."""
    for item in key.walk():
        if not (_constant_key_node(item) or isinstance(item, FLOAT_PARAMETERS + (exp.Log, exp.Pow))) \
                or item.meta_get("tsql_v01_value") or made(item) \
                or (isinstance(item, exp.Coalesce) and item.args.get("is_null")):
            return False
    return True


def _key_fault(key):
    """The SQL Server error number of the constant fold of the ORDER BY or PARTITION BY key ``key`` when the fold
    raises, else None: such a key
    is no constant there. A window takes it without evaluating it (ROW_NUMBER() OVER (ORDER BY 1 / 0) numbers the
    rows; 1 % 0, 2147483647 + 1, 1E308 * 10, 0 * (1 / 0), CAST(1 / 0 AS int), SQRT(-1) and LOG(0) too; RANK() and
    SUM() OVER (ORDER BY 1 / 0) see one peer group; PARTITION BY 1 / 0 one partition), where both targets raised;
    the ORDER BY of a query and WITHIN GROUP evaluate it for each row (Msg 8134, 8115, 3623; no error without a
    row). A step that ``_fold_exact`` or ``_fold_float`` sees raise, through parentheses, unary minus, + - * / %, CAST
    and the argument of SQRT, LN and LOG (a value at or below 0 for LN and LOG, below 0 for SQRT); not the branches
    of CASE or COALESCE, which SQL Server folds only where it takes them (CASE WHEN 1 = 0 THEN 1 / 0 ELSE 2 END and
    COALESCE(1, 1 / 0) raise Msg 5308), and not NULL / 0 (Msg 5309)."""
    pending = [key]
    while pending:
        node = pending.pop()
        if isinstance(node, (exp.Paren, exp.Cast)):
            pending.append(node.this)
        elif isinstance(node, KEY_DOMAIN_STEPS) and len(node.args.get("expressions") or ()) == 0 \
                and node.args.get("expression") is None:
            folded = _fold_float(node.this)
            folded = _fold_exact(node.this) if folded is None else folded
            if isinstance(folded, str):
                return KEY_FAULTS[folded]
            number = folded[0] if isinstance(folded, tuple) else folded
            if number is not None and (number < 0 or number == 0 and not isinstance(node, exp.Sqrt)):
                return KEY_FAULTS["invalid"]
            pending.append(node.this)
        elif isinstance(node, (exp.Neg,) + ARITHMETIC):
            folded = _fold_float(node)
            folded = _fold_exact(node) if folded is None else folded
            if isinstance(folded, str):
                return KEY_FAULTS[folded]
            if folded is None:
                pending.extend(c for c in (node.this, node.args.get("expression")) if isinstance(c, exp.Expression))
    return None


def _user_nodes(item):
    """The nodes of ``item`` outside the values of variables (V01 marks the root of each value ``tsql_v01_value``:
    a value from a query is a subquery that the user did not write in the GROUP BY)."""
    if item.meta_get("tsql_v01_value"):
        return []
    out, pending = [], [item]
    while pending:
        node = pending.pop()
        out.append(node)
        pending.extend(child for child in node.iter_expressions() if not child.meta_get("tsql_v01_value"))
    return out


def _group_key_error(item, rc):
    """The SQL Server error of a GROUP BY expression, or None (measured on SQL Server 2022): Msg 144 for a subquery,
    Msg 164 for an expression without a column of the query itself (a constant, NULL, GETDATE(), the value of a
    variable, also @a + 1 and an item of ROLLUP; only columns of an enclosing query: the "outer" bindings of the
    resolver ``tsql_binding``). ``customer_id + @a`` is accepted, also when the value of @a comes from a query (the
    subquery and its columns that V01 wrote for it are no part of the user's expression)."""
    nodes = _user_nodes(item)
    if any(isinstance(node, (exp.Select, exp.Subquery)) for node in nodes):
        return "144"
    columns = [node for node in nodes if isinstance(node, exp.Column)]
    if not columns:
        return "164"
    bindings = [tsql_binding.resolve(column, rc, keys=False) for column in columns]
    if all(binding is not None and binding.kind == "outer" for binding in bindings):
        return "164"
    return None


def _argument_kind_errors(root, rc):
    """SQL Server rejects
    an argument of these kinds before it reads a row, where both targets returned rows (R25 on both):

    * argument 2 or 3 of SUBSTRING and STUFF and argument 3 of CHARINDEX of a bit, float, real or money value (Msg
      8116; decimal and the int types are accepted); argument 2 of DATEADD and argument 2 or 3 of ROUND of a bit
      value (Msg 8116, ROUND(1.25, 0, CAST(1 AS bit)) raises,
      ROUND(1.25, 0, 1.5), 1E0, money, bigint and tinyint are accepted; both targets gave 1);
      argument 2 or 3 of STR of any type but an int type (Msg 8116);
    * the count of NTILE (Msg 4116), OFFSET (Msg 10743), FETCH and TOP (Msg 1060) of a bit, float, real, decimal or
      money value (also an integral 1E0).

    LEFT, RIGHT, REPLICATE, SPACE, CHAR, LAG and DATEFROMPARTS accept every number kind (measured), and so does the
    month count of EOMONTH (the DATEADD that the parser makes directly under it
    ``EOMONTH(d, CAST(1 AS bit))`` is the end of the next month)."""
    for cls, name, slots, kinds, number in ARGUMENT_KIND_ERRORS:
        for node in root.find_all(cls):
            if made(node) or user_function(node) \
                    or (isinstance(node, exp.DateAdd) and isinstance(node.parent, exp.LastDay)) \
                    or cls is exp.Anonymous and (node.name or "").upper() != name:
                continue
            for slot in slots:
                if isinstance(slot, str):
                    arg, place = node.args.get(slot), "an argument"
                else:
                    arg = node.expressions[slot] if slot < len(node.expressions) else None
                    place = "argument %d" % (slot + 1)
                k = kind_of(_bare(arg)) if isinstance(arg, exp.Expression) else None
                if k in kinds:
                    rc.refuse("R25", node=node, detail="a %s value as %s of %s raises Msg %s on SQL Server (CAST it to "
                                                       "int)" % (k, place, name, number))


def _neutral_key(key):
    return key is not None and _constant_function_key(key) and _key_fault(key) is not None


def _order_key_errors(root, rc):
    """A constant in ORDER BY that is no integer ordinal, and a constant in the ORDER BY of a window (an integer: Msg
    5308, another constant: Msg 5309). A window key whose constant fold raises is no constant there
    (``neutral_window_keys``)."""
    for order in root.find_all(exp.Order):
        window = isinstance(order.parent, (exp.Window, exp.WithinGroup)) or order.this is not None
        for item in order.expressions:
            key = item.this if isinstance(item, exp.Ordered) else item
            literal = _constant_literal(key)
            if literal is None or made(literal):
                if _neutral_key(key):
                    if not isinstance(order.parent, exp.Window):
                        rc.refuse("R25", node=key, detail="the constant expression %s in the ORDER BY of a %s raises "
                                  "Msg %s on SQL Server for each row" % (key.sql(dialect="tsql")[:60], "query" if not
                                                                         window else "WITHIN GROUP", _key_fault(key)))
                elif key is not None and _constant_key(key):
                    bare = unparen(key)
                    number = "5308 or 5309" if window else "108" if isinstance(bare, exp.Neg) and isinstance(
                        bare.this, exp.Literal) and re.fullmatch(r"\d+", bare.this.name or "") else "408"
                    rc.refuse("R25", node=key, detail="the constant expression %s in the ORDER BY of a %s raises Msg "
                              "%s on SQL Server" % (key.sql(dialect="tsql")[:60], "window" if window else "query",
                                                     number))
                continue
            integer = not literal.is_string and re.fullmatch(r"\d+", literal.name or "") is not None \
                and not literal.meta_get("tsql_v02_value")
            if window:
                rc.refuse("R25", node=literal, detail="a constant in the ORDER BY of a window raises Msg %s on SQL "
                                                      "Server" % ("5308" if integer else "5309"))
            elif not integer:
                rc.refuse("R25", node=literal, detail="the constant %s in ORDER BY raises Msg 408 on SQL Server (an "
                                                      "ordinal is an integer)" % literal.sql(dialect="tsql"))


def _group_key_errors(root, rc):
    """A constant (1, 1E0, 'a': Msg 164) or a subquery (Msg 144) in GROUP BY."""
    for group in root.find_all(exp.Group):
        for item, _ in tsql_binding.group_items(group):
            if made(item):
                continue
            number = _group_key_error(item, rc)
            if number is not None:
                rc.refuse("R25", node=item, detail="the GROUP BY expression %s raises Msg %s on SQL Server (%s)" % (
                    item.sql(dialect="tsql")[:60], number, "a subquery in GROUP BY" if number == "144" else
                    "each GROUP BY expression needs a column of the query"))


FRAMELESS_FUNCTIONS = (exp.RowNumber, exp.Rank, exp.DenseRank, exp.Ntile, exp.Lag, exp.Lead, exp.CumeDist,
                       exp.PercentRank)


def _frame_offset_error(spec):
    for side in ("start", "end"):
        bound = spec.args.get(side)
        if not isinstance(bound, exp.Expression):
            continue
        if bound.meta_get("tsql_v01_value"):
            return "the value of a variable as a window frame offset is an error on SQL Server (write the integer)"
        if not (isinstance(bound, exp.Literal) and not bound.is_string and re.fullmatch(r"\d+", bound.name or "")):
            return "the window frame offset %s raises Msg 102 on SQL Server (an offset is an integer)" % (
                bound.sql(dialect="tsql")[:60])
        if (spec.args.get("kind") or "").upper() == "RANGE":
            return ("RANGE with the offset %s is an error on SQL Server (RANGE takes only UNBOUNDED and CURRENT ROW; "
                    "ROWS takes an offset)" % bound.name)
    return None


def _frame_errors(root, rc):
    """The frames (ROWS, RANGE) that SQL Server rejects, where both targets returned rows: an offset that is not an
    unsigned integer literal (ROWS BETWEEN 1E0 PRECEDING: Msg 102), RANGE with an offset, a frame of a window
    without ORDER BY, and a frame of a ranking or offset function. The frame and the ORDER BY can stand in a named
    window (``_window_arg``)."""
    for window in root.find_all(exp.Window):
        spec = _window_arg(window, "spec")
        if made(window) or spec is None:
            continue
        error = _frame_offset_error(spec)
        function = window.this.this if isinstance(window.this, (exp.IgnoreNulls, exp.RespectNulls)) else window.this
        if error is None and isinstance(function, FRAMELESS_FUNCTIONS):
            error = "a window frame of %s is an error on SQL Server (the function takes no ROWS or RANGE)" % (
                function.sql_name())
        if error is None and _window_arg(window, "order") is None:
            error = "a window frame without ORDER BY is an error on SQL Server (ROWS and RANGE need an ORDER BY)"
        if error is not None:
            rc.refuse("R25", node=spec if node_position(spec)[0] is not None else window, detail=error)


def _bit_modulo_errors(root, rc):
    """bit % bit in every operand form (Msg 402; bit % int and int % bit are accepted; V01 refuses bit + - * / bit of
    variables)."""
    for node in root.find_all(exp.Mod):
        if not made(node) and kind_of(_bare(node.this)) == "bit" and kind_of(_bare(node.expression)) == "bit":
            rc.refuse("R25", node=node, detail="bit % bit raises Msg 402 on SQL Server (the data types bit and bit are "
                                               "incompatible in the modulo operator)")


def _star_prefix_errors(root, rc):
    for item in root.find_all(exp.Column):
        if not isinstance(item.this, exp.Star) or not item.table or not isinstance(item.parent, exp.Select) \
                or item.find_ancestor(exp.Update, exp.Delete, exp.Merge) is not None:
            continue
        select = item.parent
        names = set()
        while isinstance(select, exp.Select):
            names |= {(_source_name(source) or "").lower() for source in _select_sources(select)}
            select = select.find_ancestor(exp.Select)
        if item.table.lower() not in names:
            rc.refuse("R25", node=item, detail="the prefix %s of the * is no table and no alias of the query (Msg 107): a "
                                               "table with an alias has the name of the alias only" % item.table)


SIZED_CARRIERS = (exp.Upper, exp.Lower, exp.Left, exp.Right, exp.Substring, exp.Trim, exp.Concat, exp.Repeat, exp.Add,
                  exp.Coalesce, exp.Max, exp.Min, exp.Replace, exp.Stuff, exp.GroupConcat)
SIZED_VALUES = (exp.Null, exp.Chr, exp.Space, exp.CurrentUser, exp.CurrentSchema, exp.SessionUser, exp.Soundex,
                exp.JSONExtractScalar, exp.NextValueFor, exp.ObjectId, exp.Parameter)
SIZED_FUNCTIONS = ("DB_ID", "OBJECT_NAME")
SIZED_TYPES = TEXT_TYPES - {T.TEXT} | {T.BINARY, T.VARBINARY}


def _size_parts(value):
    if isinstance(value, (exp.Concat, exp.ConcatWs)):
        return value.expressions
    if isinstance(value, exp.Column):
        return _pg_derived_items(value) or ()
    if isinstance(value, (exp.GroupConcat, exp.WithinGroup)):
        return [value.this]
    return value.expressions[1:] if is_choose(value) else _width_parts(value)


def _has_a_size(value, known):
    value = _bare(value.unalias())
    if id(value) not in known:
        known[id(value)] = False
        known[id(value)] = _reads_a_size(value, known)
    return known[id(value)]


def _reads_a_size(value, known):
    dtype = sql_type(value)
    if dtype is not None and text_length(dtype) == "max" or value.find(exp.ForClause) is not None:
        return _kind_from(None, dtype, True) in NON_TEXT_KINDS
    if _type_has_a_size(dtype) or isinstance(value, SIZED_VALUES) or tsql_name(value) in SIZED_FUNCTIONS:
        return True
    if isinstance(value, exp.HexString):
        return len(value.name) <= 16000
    if isinstance(value, (exp.National, exp.Literal)):
        return "max" not in text_literal_type(value.name, isinstance(value, exp.National))
    if isinstance(value, exp.Cast):
        return value.to.this in SIZED_TYPES and text_length(value.to) is None
    parts = _size_parts(value) or (value.iter_expressions() if isinstance(value, SIZED_CARRIERS) else ())
    return bool(parts) and all(_has_a_size(part, known) for part in parts)


def _joined_values(item, rc):
    waiting, read = [item], set()
    while waiting:
        value = _bare(waiting.pop().unalias())
        if id(value) in read:
            continue
        read.add(id(value))
        if is_star(value):
            waiting.extend(found for found in tsql_binding._star_items(value, rc) if isinstance(found, exp.Expression))
            continue
        parts = _size_parts(value)
        if isinstance(value, (exp.Concat, exp.ConcatWs)) or is_choose(value):
            yield from parts
        waiting.extend(parts)


def _type_has_a_size(dtype):
    return dtype is not None and (_kind_from(None, dtype, True) in NON_TEXT_KINDS
                                  or dtype.this in SIZED_TYPES and isinstance(text_length(dtype), int))


def _star_types(item, select, root, rc):
    if select is not None:
        columns = _star_sources(item, select, rc)
        return None if columns is None else [column[2] for column in columns]
    target = root.this.this if isinstance(root.this, exp.Schema) else root.this
    info = rc.table(target) if isinstance(target, exp.Table) else None
    return None if info is None else [column.tsql for column in info.columns.values()]


def _cut_values(root, rc):
    """SET TEXTSIZE with a limit cuts the max values of the result only, and no value that a write stores or an
    expression reads (measured). A result column without a known size is refused."""
    if rc.session.get("textsize") is None:
        return
    returning = root.args.get("returning")
    if isinstance(root, exp.Query) and not root.args.get("into"):
        items = [(item, leaf) for leaf in tsql_binding.set_leaves(root) for item in leaf.expressions]
    else:
        items = [(item, None) for item in (returning.expressions if returning is not None
                                           and not returning.args.get("into") else ())]
    known = {}
    for item, select in items:
        if is_star(item):
            types = _star_types(item, select, root, rc)
            sized = types is not None and all(_type_has_a_size(build_type(tsql) if tsql else None) for tsql in types)
        else:
            sized = _has_a_size(item, known)
        if not sized or not all(_has_a_size(value, known) for value in _joined_values(item, rc)):
            rc.refuse("R24", message=REFUSAL_VARIANTS["R24_textsize"].format(value=rc.session["textsize"]),
                      **rc.session["textsize_at"])
            return


OPERATOR_NAMES = {exp.Sub: "subtract", exp.Mul: "multiply", exp.Div: "divide", exp.Mod: "modulo"}


def _null_operand_errors(root, rc):
    for node in root.find_all(*OPERATOR_NAMES):
        for value, other in ((node.this, node.expression), (node.expression, node.this)):
            if not made(node) and is_untyped_null(value) and _typed_kind(unparen(other)) == "text":
                rc.refuse("R25", node=node, detail="a text and NULL in one %s operator raise Msg 402 on SQL Server "
                                                   "(the data types are incompatible)" % OPERATOR_NAMES[type(node)])


STATIC_CHECKS = (_condition_errors, _aggregate_errors, _text_argument_errors, _top_count_errors,
                 _argument_kind_errors, _order_key_errors, _group_key_errors, _frame_errors, _bit_modulo_errors,
                 _null_operand_errors, _uuid_storage_errors, _star_prefix_errors, _cut_values, _outer_aggregate_errors)


def static_type_errors(root, rc):
    """After the types and the V01 values: SQL Server rejects the typed forms of ``STATIC_CHECKS`` for every
    value, where a target returned or changed rows. Each is R25 on both targets, and the first refusal decides the
    message, so the order of the checks is part of the result."""
    for check in STATIC_CHECKS:
        check(root, rc)


def neutral_window_keys(root):
    """A PARTITION BY or window ORDER BY key whose constant fold raises (``_key_fault``: 1 / 0) puts every row in one
    group on SQL Server, which does not evaluate it: NULL and (SELECT NULL) are written in its place."""
    for window in root.find_all(exp.Window):
        for key in list(window.args.get("partition_by") or ()):
            if _neutral_key(key):
                key.replace(exp.Null())
        order = window.args.get("order")
        for item in order.expressions if isinstance(order, exp.Order) else ():
            key = item.this if isinstance(item, exp.Ordered) else item
            if _neutral_key(key):
                key.replace(exp.Subquery(this=exp.Select(expressions=[exp.Null()])))
