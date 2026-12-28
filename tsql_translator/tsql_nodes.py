from decimal import Decimal, InvalidOperation

import sqlglot
from sqlglot import exp

from . import tsql_dialects
from . import tsql_owner
from .tsql_base import (BIT_TYPES, FLOAT_TYPES, INT_TYPES, MONEY_RANGES, T, TEXT_TYPES, UNICODE_TYPES, build_type,
                        is_real, literal_text, node_position, precision_scale, raw, set_type, str_literal, tsql_name,
                        type_params)
from .tsql_base import owner_type as tsql_type

PAD_TYPES = frozenset({T.VARCHAR, T.CHAR, T.TEXT})
NULL_SAFE = (exp.NullSafeEQ, exp.NullSafeNEQ)  # IS NOT DISTINCT FROM, IS DISTINCT FROM
WRAPPER_ALIAS = "u_"


# -- shared helpers -----------------------------------------------------------------------------------------------

def _shim(node):
    return node is not None and bool(node.meta_get("tsql_shim"))


def _mark_shim(tree):
    """Mark a tree of target SQL that a rule made: the T rules leave it alone (``tsql_shim``) and the rename pass
    writes it as made (``tsql_raw``; the pipeline numbers every node again after P10, so without the mark a
    dictionary name such as USER or ROWNUM would be quoted as a reserved word)."""
    for node in tree.walk():
        node.meta["tsql_shim"] = True
        node.meta["tsql_raw"] = True
    return tree


def _ident(name, quoted=False):
    return exp.Identifier(this=name, quoted=quoted)


def _ref(name, table=None, dtype=None, late=False):
    """A column reference that the rename pass writes like the user's names (catalogue spelling, or the spelling of
    the derived table or CTE that it reads).

    A P10 rule (``late`` False) leaves it without a node number: the pipeline numbers and types every new node
    after P10 (``type_tree``), which binds it to its own catalogue column. A P11 rule (``late`` True) runs after
    that pass, so the reference carries the number -1 that makes the rename pass treat it as the user's (several
    nodes with -1 before ``type_tree`` would all take the catalogue key of one of them)."""
    column = exp.Column(this=_ident(name), table=_ident(table) if table else None)
    if late:
        for node in column.walk():
            node.meta["nid"] = -1
    if dtype is not None:
        set_type(column, dtype.copy())
    return column


def _dual():
    return raw(exp.From(this=exp.Table(this=_ident("DUAL"))))


NAMED_AGGREGATES = ("STDEVP", "VAR", "VARP", "CHECKSUM_AGG")


def is_aggregate(node):
    return isinstance(node, exp.AggFunc) \
        or isinstance(node, exp.Anonymous) and tsql_name(node) in NAMED_AGGREGATES


def window_function(agg):
    """True for the function of ``agg OVER (..)``, also under WITHIN GROUP, FILTER, IGNORE NULLS or RESPECT NULLS: it
    reads the rows after GROUP BY and makes no group."""
    while isinstance(agg.parent, tsql_dialects.WINDOW_WRAPPERS) and agg.arg_key == "this":
        agg = agg.parent
    return isinstance(agg.parent, exp.Window) and agg.arg_key == "this"


def own_parts(node, *kinds):
    """The nodes of ``kinds`` in ``node``, a SELECT or a part of one, that belong to that SELECT: none of a subquery."""
    return [part for part in node.walk(prune=lambda item: isinstance(item, exp.Query) and item is not node)
            if isinstance(part, kinds)]


def own_aggregates(node):
    """The aggregates in ``node`` over the rows of its own SELECT: no ``window_function`` and none of a subquery."""
    return [part for part in own_parts(node, exp.AggFunc, exp.Anonymous)
            if is_aggregate(part) and not window_function(part)]


def keys_cover(keys, names):
    """True when the lower column names ``names`` hold every column of one P/U key."""
    return any(key.get("columns") and all(c.lower() in names for c in key["columns"]) for key in keys or ())


def _type_copy(node, default=None):
    dtype = tsql_type(node)
    while dtype is None and isinstance(node, (exp.Collate, exp.Paren)):
        node = node.this  # T05 runs before T06 drops a COLLATE: the value keeps its type
        dtype = tsql_type(node)
    if dtype is not None:
        return dtype.copy()
    return exp.DataType.build(default, dialect="tsql") if default else None


def _constant(node):
    """True for a literal or an expression without a column or a subquery (GROUP BY must not list it)."""
    return node.find(exp.Column, exp.Query) is None


def _swap(node, new, root):
    """Put ``new`` where ``node`` is; returns the statement root (``new`` when ``node`` was the root)."""
    if node is root:
        return new
    node.replace(new)
    return root


def _has_modifiers(node):
    return any(node.args.get(key) is not None for key in ("order", "limit", "offset"))


def _template(sql, rc, **subs):
    """A tree of target SQL (parsed with the target dialect, marked as shim) with the placeholder columns ``subs``
    (bare column names) replaced by copies of the given nodes."""
    cache = rc.data.setdefault("tsql_query_templates", {})
    key = (rc.target, sql)
    if key not in cache:
        cache[key] = _mark_shim(sqlglot.parse_one(sql, read=tsql_dialects.target_dialect(rc.target)))
    tree = cache[key].copy()
    for column in list(tree.find_all(exp.Column)):
        if not column.table and column.name in subs:
            new = subs[column.name].copy()
            if column is tree:
                tree = new
            else:
                column.replace(new)
    return tree


LATIN1_LETTERS = "A-Za-zÀ-ÖØ-öø-ÿ"
ORACLE_INT = {T.INT: "NUMBER(10)", T.BIGINT: "NUMBER(19)", T.SMALLINT: "NUMBER(5)", T.TINYINT: "NUMBER(3)",
              T.UTINYINT: "NUMBER(3)"}
POSTGRES_INT = {T.INT: "INT", T.BIGINT: "BIGINT", T.SMALLINT: "SMALLINT", T.TINYINT: "SMALLINT",
                T.UTINYINT: "SMALLINT"}
TSQL_INT = {T.INT: "int", T.BIGINT: "bigint", T.SMALLINT: "smallint", T.TINYINT: "tinyint", T.UTINYINT: "tinyint"}
INDEX_OPTIONS_DETAIL = "index options (WHERE, WITH, ON)"
INT_RANK = {T.UTINYINT: 1, T.TINYINT: 1, T.SMALLINT: 2, T.INT: 3, T.BIGINT: 4}
MONEY_TYPES = frozenset({T.MONEY, T.SMALLMONEY})
BINARY_TYPES = frozenset({T.BINARY, T.VARBINARY, T.ROWVERSION})
ORACLE_RAW_MAX = 2000
ORACLE_LOBS = ("CLOB", "NCLOB", "BLOB")
MONEY_TRY_RANGE = {T.MONEY: ("money", *MONEY_RANGES[T.MONEY]),
                   T.SMALLMONEY: ("smallmoney", *MONEY_RANGES[T.SMALLMONEY])}
DBL_MIN = "2.2250738585072014E-308"  # SQL Server reads a float text below it as 0 (no subnormal float; real keeps them)
# SUBSTR/INSTR... that SQL Server returns NULL for exactly when an argument is NULL (X11 Oracle NULL check)
STRICT_CLASSES = (exp.Upper, exp.Lower, exp.Substring, exp.Left, exp.Right, exp.Trim, exp.Replace, exp.Cast,
                  exp.Length, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Neg, exp.Paren, exp.StrPosition,
                  exp.Repeat, exp.Reverse, exp.Abs, exp.Round, exp.Ceil, exp.Floor, exp.Translate, exp.Pow,
                  exp.Initcap)


# -- node builders ------------------------------------------------------------------------------------------------

def made(node):
    """True for a node that a rule of this walk made (the later rules leave it as it is)."""
    return node is not None and node.meta_get("tsql_made") is not None


def own(node, rule, tsql=None, strict=None, nonnull=False):
    """Mark ``node`` as made by ``rule`` (see the module text) and give it the T-SQL type ``tsql``."""
    node.meta["tsql_raw"] = True
    node.meta["tsql_made"] = rule
    if strict is not None:
        node.meta["tsql_strict"] = strict
    if nonnull:
        node.meta["tsql_nonnull"] = True
    if tsql is not None:
        set_type(node, tsql)
    return node


def fn(name, *args):
    """A target function call ``NAME(args)``, written as it is. A target conversion function
    (``tsql_owner.CONVERSION_FUNCTIONS``: TO_NUMBER, TO_CHAR, TO_DATE ..) gets the owner mark of its builder
    (``tsql_owner.mark``: the open owner scope and the site that called this), which ``final_cast_check`` reads."""
    node = exp.Anonymous(this=name, expressions=[a for a in args if a is not None])
    node.meta["tsql_raw"] = True
    if isinstance(name, str) and name.upper() in tsql_owner.CONVERSION_FUNCTIONS:
        tsql_owner.mark(node, 2)
    return node


def lit(text):
    return exp.Literal.string(text)


def num(value):
    """A number literal (int, Decimal or text); a negative value is ``-n``."""
    text = value if isinstance(value, str) else (format(value, "f") if isinstance(value, Decimal) else str(value))
    if text.startswith("-"):
        return exp.Neg(this=exp.Literal.number(text[1:]))
    return exp.Literal.number(text)


def placed(node):
    place = node
    while place.parent is not None and node_position(place)[0] is None:
        place = place.parent
    return place


PLACE_ARGS = ("joins", "laterals")


def keep_place(source, new, keys=PLACE_ARGS):
    """``new``, the node that takes the place of the FROM or JOIN source ``source``, with the arguments of that place:
    SQLGlot keeps a nested join (``a JOIN b JOIN c ON <b-c> ON <a-b>``, ``(a JOIN b ON ..)``) on the source before
    it."""
    for key in keys:
        value = source.args.get(key)
        if value:
            source.set(key, None)
            new.set(key, value)
    return new


def typed_null(rc, tsql):
    """``CAST(NULL AS <target type of tsql>)``: a NULL that keeps the column type of the result."""
    return own(exp.Cast(this=exp.Null(), to=target_type(tsql, rc)), "X00", tsql)


def paren(node):
    """``node`` in parentheses when it is an operator (the generator does not add precedence parentheses)."""
    if isinstance(node, (exp.Binary, exp.Not, exp.Neg)) and not isinstance(node, exp.Paren):
        return exp.Paren(this=node)
    return node


def is_null(node):
    return exp.Is(this=node, expression=exp.Null())


def not_null(node):
    return exp.Not(this=is_null(node))


def any_of(conditions):
    return conditions[0] if len(conditions) == 1 else exp.or_(*conditions)


def case(whens, default=None, subject=None):
    """``CASE [subject] WHEN c THEN v .. [ELSE d] END``."""
    node = exp.Case(ifs=[exp.If(this=c, true=v) for c, v in whens])
    if subject is not None:
        node.set("this", subject)
    if default is not None:
        node.set("default", default)
    return node


def compare(cls, left, right):
    """A comparison that a rule made (the T rules leave it as it is: ``tsql_shim``, the mark that they read)."""
    node = cls(this=left, expression=right)
    node.meta["tsql_raw"] = True
    node.meta["tsql_made"] = "cmp"
    node.meta["tsql_shim"] = True
    return node


def dpipe(parts):
    node = parts[0]
    for part in parts[1:]:
        node = exp.DPipe(this=node, expression=part, safe=True)
    return node


def oracle_end(pattern):
    return pattern[:-1] + r"\z" if pattern.endswith(" *$") else pattern


def regex_match(subject, pattern, rc, flags=None):
    """Oracle ``REGEXP_LIKE(s, p[, flags])`` (``oracle_end``); PostgreSQL ``s ~ p`` (``~*`` with the flag i)."""
    if rc.oracle:
        return fn("REGEXP_LIKE", subject, lit(oracle_end(pattern)), lit(flags) if flags else None)
    cls = exp.RegexpILike if flags and "i" in flags else exp.RegexpLike
    node = cls(this=subject, expression=lit(pattern))
    node.meta["tsql_raw"] = True
    node.meta["tsql_made"] = "cmp"
    return node


def wrap_in_place(child, build):
    """Replace ``child`` in its parent by ``build(child)``, a new node that holds the child itself."""
    holder = exp.Null()
    child.replace(holder)
    new = build(child)
    holder.replace(new)
    for key in ("tsql_slot", "tsql_assign_pending"):
        mark = child.meta_get(key)
        if mark is not None and new is not child and new.meta_get(key) is None:
            new.meta[key] = mark
    return new


def target_type(tsql, rc):
    """``exp.DataType`` of the target for a T-SQL type text or DataType (the casts that the rules write)."""
    dtype = build_type(tsql) if isinstance(tsql, str) else tsql
    kind = dtype.this
    params = [p for p in type_params(dtype)]
    if kind in INT_TYPES:
        text = ORACLE_INT[kind] if rc.oracle else POSTGRES_INT[kind]
    elif kind in (T.DECIMAL,):
        p, s = precision_scale(dtype) or (18, 0)
        text = "NUMBER(%d, %d)" % (p, s) if rc.oracle else "NUMERIC(%d, %d)" % (p, s)
    elif kind in MONEY_TYPES:
        text = ("NUMBER(19, 4)" if kind == T.MONEY else "NUMBER(10, 4)") if rc.oracle else \
            ("NUMERIC(19, 4)" if kind == T.MONEY else "NUMERIC(10, 4)")
    elif kind in FLOAT_TYPES:
        if rc.oracle:
            return exp.DataType.build("BINARY_FLOAT" if is_real(dtype) else "BINARY_DOUBLE", udt=True)
        text = "REAL" if is_real(dtype) else "DOUBLE PRECISION"
    elif kind in BIT_TYPES:
        text = "NUMBER(1)" if rc.oracle else "BOOLEAN"
    elif kind in TEXT_TYPES:
        length = params[0] if params else 30
        unicode = kind in UNICODE_TYPES
        if length == "max" or kind == T.TEXT:
            if unicode and rc.oracle:
                return exp.DataType.build("NCLOB", udt=True)
            text = "CLOB" if rc.oracle else "TEXT"
        elif kind in (T.CHAR, T.NCHAR):
            if rc.oracle:
                text = "CHAR(%d CHAR)" % min(length, 2000)
            else:
                text = "CHAR(%d)" % length
        elif rc.oracle:
            text = "VARCHAR2(%d CHAR)" % min(length, 4000)
        else:
            text = "VARCHAR(%d)" % length
    elif kind == T.UUID:
        text = "VARCHAR2(36)" if rc.oracle else "UUID"
    elif kind in BINARY_TYPES:
        length = params[0] if params else 8 if kind == T.ROWVERSION else 30
        if rc.oracle and isinstance(length, int) and length <= ORACLE_RAW_MAX:
            return exp.DataType.build("RAW(%d)" % length, udt=True)
        text = "BLOB" if rc.oracle else "BYTEA"
    else:
        return dtype.copy()
    return exp.DataType.build(text, dialect="oracle" if rc.oracle else "postgres")


def to_binary(value, rc, real=False):
    if rc.oracle:
        return fn("TO_BINARY_FLOAT" if real else "TO_BINARY_DOUBLE", value)
    return exp.Cast(this=value, to=exp.DataType.build("REAL" if real else "DOUBLE PRECISION", dialect="postgres"))


def cast_to(node, tsql, rc):
    """``CAST(node AS <target type of tsql>)``, with the owner mark of its builder (``tsql_owner.mark``: the open
    owner scope and the site that called this)."""
    return tsql_owner.mark(exp.Cast(this=node, to=target_type(tsql, rc)), 2)


# -- T-SQL types --------------------------------------------------------------------------------------------------

def _num_text(node):
    """Text of a number literal expression (``-`` sign included), or None."""
    if isinstance(node, exp.Paren):
        return _num_text(node.this)
    if isinstance(node, exp.Neg):
        inner = _num_text(node.this)
        return None if inner is None or inner.startswith("-") else "-" + inner
    if isinstance(node, exp.Literal) and not node.is_string:
        return node.name
    return None


def number_value(node):
    """Decimal value of a number literal (also ``-n`` and ``(n)``), or None."""
    text = _num_text(node)
    if text is None:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def int_value(node):
    value = number_value(node)
    return int(value) if value is not None and value == value.to_integral_value() else None


def has_letters(text):
    return any(c.upper() != c.lower() for c in text)


def w01(rc, rule):
    """W01 on Oracle: SQL Server text functions return or read '' where Oracle has NULL."""
    if rc.oracle:
        rc.warn("W01", rule=rule)


def unwrap_text_cast(node):
    """The argument of LEN / LEFT / RIGHT without the CAST(x AS TEXT) that the SQLGlot T-SQL parser adds."""
    if isinstance(node, exp.Cast) and node.to.this == T.TEXT and not made(node):
        return node.this
    return node


# -- X11: Oracle NULL check of string + -------------------------------------------------------------------------

# X11 (Oracle): the SQL Server NULL condition of an operand of string ``+``, by the NULL class of the expression.
# Oracle ``||`` ignores NULL and reads '' as NULL, so ``e IS NULL`` is the SQL Server condition only for a value that
# SQL Server never makes '' (a column: a stored '' is NULL on Oracle, the empty_vs_null difference of W01). The table
# names the class of each expression; ``null_class`` reads the marks of the rules first (see the module text).
NULL_CLASSES = {
    "never": "never NULL: a literal, a typed literal, a node marked tsql_nonnull (CONCAT, CONCAT_WS)",
    "always": "always NULL: NULL, CAST(NULL AS t) (also a typed NULL of a rule)",
    "column": "a column: NULL when the catalogue says nullable, on the NULL side of an outer join, or as an item of "
              "ROLLUP, CUBE or GROUPING SETS",
    "strict": "NULL exactly when an argument is NULL (STRICT_CLASSES, a rule's node with tsql_strict True): the "
              "conditions of the arguments, plus the extra condition of the node (tsql_null_when: n < 0)",
    "coalesce": "COALESCE / ISNULL: NULL when every argument is NULL (never when one argument is never NULL)",
    "branch": "CASE / IIF: NULL when the chosen branch is NULL (an indicator CASE; never when no branch is NULL)",
    "own": "any other value (subquery, TRY_CAST, QUOTENAME, a function of the user): its own test e IS NULL",
}
NULL_CLASS_OF = (((exp.Literal, exp.National, exp.Var, exp.DataType), "never"), ((exp.Column,), "column"),
                 ((exp.Coalesce,), "coalesce"), ((exp.Case, exp.If), "branch"), (STRICT_CLASSES, "strict"))
ALWAYS = "always"


def _bare_null_value(node):
    """True for NULL and (NULL); False for a typed NULL, CAST(NULL AS t), whose type takes part in the type of highest
    precedence as on SQL Server (COALESCE(CAST(NULL AS tinyint), '300') is tinyint and
    raises Msg 244; the result was the text '300' on PostgreSQL)."""
    while isinstance(node, exp.Paren):
        node = node.this
    return isinstance(node, exp.Null)


def null_constant(node):
    """True for NULL, (NULL) and CAST(NULL AS t) (a typed NULL of the user or of a rule)."""
    while isinstance(node, (exp.Paren, exp.Cast)) and not isinstance(node, exp.TryCast):
        node = node.this
    return isinstance(node, exp.Null)


def oracle_lob_of_null(node):
    name = node.to.sql(dialect="oracle") if isinstance(node, exp.Cast) and null_constant(node) else None
    return name if name in ORACLE_LOBS else None


def null_class(node):
    """The NULL class of ``node`` (a key of NULL_CLASSES)."""
    if node.meta_get("tsql_typed_literal") or node.meta_get("tsql_nonnull"):
        return "never"
    if null_constant(node):
        return ALWAYS
    if isinstance(node, (exp.Subquery, exp.Select)):
        return "own"
    strict = node.meta_get("tsql_strict")
    if strict is True:
        return "strict"
    if strict is False or made(node) or safe_cast(node):
        return "own"
    for classes, name in NULL_CLASS_OF:
        if isinstance(node, classes):
            return name
    return "own"


def null_union(parts):
    """The OR of NULL conditions: ALWAYS when one is ALWAYS, else the predicates without repeats."""
    out = []
    for part in parts:
        if part is ALWAYS:
            return ALWAYS
        out += part
    return null_leaves_unique(out)


def null_condition(node, rc):
    """The SQL Server NULL condition of ``node`` on Oracle: a list of predicates (NULL when one is true), [] for a
    value that is never NULL, or ALWAYS."""
    if node is None:
        return ALWAYS
    known = node.meta_get("tsql_null_cond")
    if known is not None:  # an X11 chain: the condition that it tested (never a walk into its CASE)
        return [c.copy() for c in known]
    total = node.meta_get("tsql_group_null")
    if total or total is not None and isinstance(node, exp.Paren):
        condition = True if total else _made_strict_condition(node, rc)
        return [is_null(node.copy())] if condition and condition is not ALWAYS else condition
    cls = null_class(node)
    if cls == "never":
        return []
    if cls == ALWAYS:
        return ALWAYS
    if cls == "column":
        info = rc.column(node)
        if info is None or info.nullable or node.meta_get("tsql_outer_null"):
            return [is_null(node.copy())]
        return []
    if cls == "strict":
        if made(node):
            parts = [_made_strict_condition(node, rc)]
        else:
            parts = [null_condition(child, rc) for child in node.iter_expressions()
                     if not isinstance(child, exp.DataType)]
        parts += [[when.copy()] for when in node.meta_get("tsql_null_when") or ()]
        return null_union(parts)
    if cls == "coalesce":
        conditions = [null_condition(arg, rc) for arg in [node.this] + list(node.expressions)]
        if any(c == [] for c in conditions):
            return []
        conditions = [c for c in conditions if c is not ALWAYS]
        if not conditions:
            return ALWAYS
        tests = [exp.Paren(this=any_of(c)) if len(c) > 1 else c[0] for c in conditions]
        return [exp.and_(*tests) if len(tests) > 1 else tests[0]]
    if cls == "branch":
        return _branch_condition(node, rc)
    return [is_null(node.copy())]


def _branch_condition(node, rc):
    """CASE / IIF: ``CASE WHEN c1 THEN <1 when v1 is NULL, else 0> .. ELSE .. END = 1`` (no ELSE: NULL)."""
    tests = [node.this] if isinstance(node, exp.If) else [i.this for i in node.args.get("ifs") or ()]
    conditions = [null_condition(value, rc) for value in result_values(node)]
    if all(c == [] for c in conditions):
        return []
    if all(c is ALWAYS for c in conditions):
        return ALWAYS

    def flag(c):
        if c is ALWAYS:
            return num(1)
        return case([(any_of(c), num(1))], num(0)) if c else num(0)
    subject = node.this.copy() if isinstance(node, exp.Case) and node.this is not None else None
    indicator = case([(when.copy(), flag(c)) for when, c in zip(tests, conditions)], flag(conditions[-1]),
                     subject=subject)
    return [compare(exp.EQ, indicator, num(1))]


def _template_null(node):
    """True for a NULL that is part of a rule's SQL: ``x IS NULL``, ``THEN NULL``, ``ELSE NULL``."""
    parent = node.parent
    return isinstance(parent, exp.Is) or (isinstance(parent, exp.If) and node.arg_key == "true") or \
        (isinstance(parent, exp.Case) and node.arg_key == "default")


USER_PREDICATES = (exp.Predicate, exp.Connector, exp.Not, exp.Exists)


def _made_strict_condition(node, rc):
    """The condition inside a node that a rule made with ``strict`` True: the SQL of the rule passes NULL through, so
    the search goes on into it (also into the comparisons it made, ``tsql_made`` "cmp"); a user expression inside it
    (it has a ``nid`` from P7) and a value that another rule made follow their own class; a subquery, an aggregate
    and a window function are their own test (a column of their argument is no value of the row); a NULL argument (not
    a NULL of the rule's SQL) makes it NULL."""
    parts = []
    for child in node.iter_expressions():
        if isinstance(child, (exp.Literal, exp.National, exp.Var, exp.DataType)):
            continue
        if isinstance(child, exp.Null):
            if not _template_null(child):
                return ALWAYS
            continue
        if isinstance(child, USER_PREDICATES) and not made(child) and child.meta_get("nid") is not None:
            continue  # a predicate of the user (the WHEN of an IIF): it picks a branch, it is never a NULL value
        if isinstance(child, (exp.Subquery, exp.Select)):
            parts.append([is_null(child.copy() if isinstance(child, exp.Subquery) else
                                  exp.Subquery(this=child.copy()))])
        elif isinstance(child, (exp.AggFunc, exp.Window)) and child.meta_get("nid") is None:
            parts.append([is_null(child.copy())])
        elif made(child) and child.meta_get("tsql_made") == "cmp":
            parts.append(_made_strict_condition(child, rc))
        elif made(child) or child.meta_get("nid") is not None or child.meta_get("tsql_group_null") is not None:
            parts.append(null_condition(child, rc))
        else:
            parts.append(_made_strict_condition(child, rc))
    return null_union(parts)


def safe_cast(node):
    """True for TRY_CAST / TRY_CONVERT: NULL also for a value that does not convert."""
    return isinstance(node, exp.TryCast) or (isinstance(node, (exp.Cast, exp.Convert)) and bool(node.args.get("safe")))


def null_leaves_unique(leaves):
    """The leaves without repeats (the same column twice is one NULL test). The key is the tree itself (SQLGlot
    compares and hashes the structure; an unquoted name in any case is the same column), not its SQL text."""
    seen, unique = set(), []
    for leaf in leaves:
        if leaf not in seen:
            seen.add(leaf)
            unique.append(leaf)
    return unique


# -- casts: shared parts ------------------------------------------------------------------------------------------

def cast_parts(node):
    """(value, T-SQL target DataType, safe, style) of CAST, TRY_CAST, CONVERT and TRY_CONVERT."""
    if isinstance(node, exp.Convert):
        to = node.this if isinstance(node.this, exp.DataType) else None
        return node.expression, to, bool(node.args.get("safe")), node.args.get("style")
    if isinstance(node, exp.TryCast):
        return node.this, node.to, True, None
    if isinstance(node, exp.Cast):
        return node.this, node.to, bool(node.args.get("safe")), None
    return None, None, False, None


def bit_literal(flag, rc):
    """A bit constant: Oracle 1 / 0 (NUMBER(1)), PostgreSQL TRUE / FALSE (Odoo boolean)."""
    if rc.oracle:
        return own(num(1 if flag else 0), "X15", "bit")
    return own(exp.true() if flag else exp.false(), "X15", "bit")


def _bare(node):
    """``node`` without its parentheses and its minus signs: the kind and the type of -x are those of x (a kind or
    type lookup, a literal test, a sequence or clock value)."""
    while isinstance(node, (exp.Paren, exp.Neg)):
        node = node.this
    return node


STDEV_NAMES = {"STDEVP": "STDDEV_POP", "VAR": "VAR_SAMP", "VARP": "VAR_POP"}
WRITTEN_AGGREGATES = frozenset({"LISTAGG", "STDDEV_SAMP", "APPROX_COUNT_DISTINCT", *STDEV_NAMES.values()})


def null_literal(node):
    return isinstance(node, exp.Null)


def is_literal(node):
    """A literal value (string, number, NULL): its NULL test is known at translation time."""
    return str_literal(node) or number_value(node) is not None or null_literal(node)


def upper_of(node):
    """``UPPER(node)``; a literal without letters stays as it is (S03)."""
    text = literal_text(node)
    if text is not None and not has_letters(text):
        return node
    return fn("UPPER", node)


FOLDED_TEXT = "tsql_folded_text"


def folded_number(node):
    return node.this if isinstance(node, exp.Cast) and node.meta_get(FOLDED_TEXT) else node


def literal_int(node):
    """The value of an integer literal (also ``-n``), also in the type that a rule gave the number of a constant text
    (``folded_number``), else None."""
    value = number_value(folded_number(node))
    if value is None or value != value.to_integral_value():
        return None
    return int(value)


def ident(name):
    node = exp.Identifier(this=name, quoted=False)
    node.meta["tsql_raw"] = True
    return node


def dual():
    return raw(exp.Table(this=exp.Identifier(this="dual", quoted=False)))


def level():
    return own(exp.Var(this="LEVEL"), "S00", "int")


def substr(node, start, length=None, rc=None):
    """Oracle ``SUBSTR(s, start[, length])``; PostgreSQL ``SUBSTRING(s FROM start [FOR length])``."""
    if rc is not None and rc.postgres:
        return exp.Substring(this=node, start=start, length=length)
    return fn("SUBSTR", node, start, length)


def result_values(node):
    """The result values of a CASE, COALESCE (ISNULL), IIF, GREATEST or LEAST node (None for a missing ELSE), or []
    for another node."""
    if isinstance(node, exp.Case):
        return [i.args.get("true") for i in node.args.get("ifs") or ()] + [node.args.get("default")]
    if isinstance(node, exp.If):
        return [node.args.get("true"), node.args.get("false")]
    if isinstance(node, (exp.Coalesce, exp.Greatest, exp.Least)):
        return [node.this] + list(node.expressions)
    return []


_result_branches = result_values


def is_choose(node):
    return isinstance(node, exp.Anonymous) and tsql_name(node) == "CHOOSE" and len(node.expressions) >= 2


# -- registration (tsql.py reads these names) -----------------------------------------------------------------------
