from sqlglot import exp

from . import tsql_edges
from .tsql_base import (ARITHMETIC, CASTS, NUMBER_KINDS, T, TEXT_TYPES, build_type, is_assignment, is_untyped_null,
                        literal_text, set_type, str_literal, text_length, tsql_name)
from .tsql_casts import lower_cast
from .tsql_literals import fit_text
from .tsql_nodes import _result_branches, cast_parts, dpipe, fn, is_choose, made, own, paren, wrap_in_place
from .tsql_text import _oracle_char_padded, _postgres_char_padded, blank_number, blank_text, concat
from .tsql_types import _arith_type, _kind_from, kind, kind_of, sql_type


def _char_literal_padded(value, width):
    dtype = build_type(("nchar(%d)" if sql_type(value).this == T.NCHAR else "char(%d)") % width)
    new = value.copy()
    new.set("this", fit_text(literal_text(value), dtype, width))
    return set_type(new, dtype)


def x11_char_branches(node, rc):
    """X11: a char(n) value that COALESCE, ISNULL, CASE, IIF or CHOOSE returns as a varchar keeps its trailing blanks on
    SQL Server (COALESCE(char(10), '') + '|' is 'SKU-1     |'); PostgreSQL computes the result as bpchar or text and
    drops them in ||, in a string function and in its text output: each char(n) branch is padded again
    (``_postgres_char_padded``). When every branch is char, the result is char (nchar when one branch is nchar) of the
    longest length, and SQL Server pads the shorter values to it: PostgreSQL pads each branch to that length, Oracle
    casts the shorter branches to it (``_oracle_char_padded``; Oracle keeps the blanks of a CHAR value but not the
    result length). The WHEN of a CASE (an exp.If in its ``ifs``) is not a result of its own: the CASE pads all its
    branches; an IIF in the ELSE of a CASE is. The node gets the char type (``_precedence_type`` gives it too), so that
    a CASE or IIF inside another one counts
    as a char branch. The comparisons keep their SQL Server meaning through T02 (RTRIM)."""
    if made(node):
        return None
    if isinstance(node, exp.If) and isinstance(node.parent, exp.Case) and node.arg_key == "ifs":
        return None  # a WHEN .. THEN of the CASE: the CASE pads its branches together
    if isinstance(node, exp.Coalesce) and node.args.get("is_null") and sql_type(node.this) is not None \
            and sql_type(node.this).this in (T.CHAR, T.NCHAR):
        return None  # ISNULL(char(n), x) is char(n): the readers pad the whole value (x12_isnull types it)
    results = node.expressions[1:] if is_choose(node) else _result_branches(node) or ()
    branches = [v for v in results if v is not None and not is_untyped_null(v)]
    chars = [v for v in branches if sql_type(v) is not None and sql_type(v).this in (T.CHAR, T.NCHAR)
             and isinstance(text_length(sql_type(v)), int)]
    if not chars:
        return None
    # all branches char: the result is char of the longest length (SQL Server pads the shorter values to it)
    all_char = len(chars) == len(branches)
    width = max(text_length(sql_type(v)) for v in chars) if all_char else None
    unicode = any(sql_type(v).this == T.NCHAR for v in chars)
    if rc.oracle and not all_char:
        return None
    changed = False
    for value in chars:
        if value.parent is None or (str_literal(value) and not all_char):
            continue
        if str_literal(value):
            value.replace(_char_literal_padded(value, width))
        elif rc.oracle:
            wrap_in_place(value, lambda v: _oracle_char_padded(v, width, unicode, rc))
        else:
            wrap_in_place(value, lambda v: _postgres_char_padded(v, width))
        changed = True
    if all_char:
        set_type(node, build_type(("nchar(%d)" if unicode else "char(%d)") % width))
    if changed:
        rc.applied("X11")
    return None


# PostgreSQL: SQL Server reads a char(n) value with its trailing blanks in a string function, in
# CAST AS varchar and in STRING_AGG (measured on SQL Server 2022: LTRIM(char(7) '  ab') is 'ab   '); PostgreSQL turns
# bpchar into text without them before LTRIM, SUBSTRING, UPPER .. run. The argument is padded again
# (``_postgres_char_padded``). String + pads in ``concat``; CONCAT and CONCAT_WS read the bpchar text with its blanks
# (measured on PostgreSQL 16; the separator of CONCAT_WS is a text argument); RTRIM and TRIM without a character set,
# LEN, DATALENGTH and the comparisons do not depend on them.
CHAR_READ_SLOTS = {exp.Substring: ("this",), exp.Left: ("this",), exp.Right: ("this",), exp.Reverse: ("this",),
                   exp.Upper: ("this",), exp.Lower: ("this",), exp.Initcap: ("this",), exp.Repeat: ("this",),
                   exp.Ascii: ("this",), exp.Unicode: ("this",), exp.StrPosition: ("this", "substr"),
                   exp.Replace: ("this", "expression", "replacement"), exp.Stuff: ("this", "expression"),
                   exp.Translate: ("this", "from_", "to")}
CHAR_READ_ARGUMENTS = {"QUOTENAME": (0,), "PATINDEX": (1,), "STRING_SPLIT": (0, 1)}
CHAR_READERS = tuple(CHAR_READ_SLOTS) + CASTS + (exp.Trim, exp.GroupConcat, exp.ConcatWs, exp.Anonymous)


def _char_read_args(node):
    """The arguments of ``node`` that it reads as text with their trailing blanks (see CHAR_READ_SLOTS)."""
    if isinstance(node, CASTS):
        value, to, _, _ = cast_parts(node)
        if value is None or to is None or to.this not in TEXT_TYPES or to.this in (T.CHAR, T.NCHAR) \
                or node.meta_get("tsql_cast_src") == "assign":
            return []
        return [value]
    if isinstance(node, exp.Trim):
        characters = node.args.get("expression")
        leading = (node.args.get("position") or "").upper() == "LEADING"
        return [node.this, characters] if leading or characters is not None else []
    if isinstance(node, exp.GroupConcat):
        value = node.this.this if isinstance(node.this, exp.Order) else node.this
        return [value, node.args.get("separator")]
    if isinstance(node, exp.ConcatWs):
        return node.expressions[:1]
    if isinstance(node, exp.Anonymous):
        args = node.expressions
        return [args[i] for i in CHAR_READ_ARGUMENTS.get(tsql_name(node), ()) if i < len(args)]
    return [node.args.get(slot) for cls, slots in CHAR_READ_SLOTS.items() if isinstance(node, cls) for slot in slots]


def x11_char_reader(node, rc):
    """X11 (PostgreSQL): pad a char(n) argument that ``node`` reads with its blanks (CHAR_READ_SLOTS)."""
    if made(node):
        return None
    changed = False
    for value in _char_read_args(node):
        if value is None or value.parent is None or str_literal(value):
            continue
        dtype = sql_type(value)
        if dtype is None or dtype.this not in (T.CHAR, T.NCHAR) or not isinstance(text_length(dtype), int):
            continue
        wrap_in_place(value, _postgres_char_padded)
        changed = True
    if changed:
        rc.applied("X11")
    return None


def _text_number(node, num_kind, num_type, rc):
    """A text operand of a + run converted to the number type of the run: the conversion owner (``_owner_number``)
    when that type is known, a blank text by ``blank_number``, else ``to_number``."""
    if num_type is None or blank_text(node):
        return to_number(node, num_kind, num_type, rc)
    return _owner_number(node, num_type, rc)


def to_number(node, num_kind, num_type, rc):
    """A text operand converted to the number type of the other operand (T-SQL type precedence). A blank text is the
    number SQL Server makes of it (``blank_number``: 0, or R25 for decimal)."""
    if blank_text(node):
        return blank_number(node, num_kind, num_type, rc, "X11")
    if rc.oracle:
        new = fn("TO_NUMBER", node)
    else:
        text = {"int": "BIGINT" if num_type is not None and num_type.this == T.BIGINT else "INTEGER",
                "decimal": "NUMERIC", "money": "NUMERIC", "float": "DOUBLE PRECISION"}[num_kind]
        new = exp.Cast(this=node, to=exp.DataType.build(text, dialect="postgres"))
    return own(new, "X11", num_type.sql(dialect="tsql") if num_type is not None else None, strict=True)


# -- X11, X14, X16: mixed operand types ---------------------------------------------------------------------------

def _add_operands(node):
    out = []
    while isinstance(node, exp.Add) and not made(node):
        out.append(node.expression)
        node = node.this
    out.append(node)
    out.reverse()
    return out


def _bare_null(operand):
    if isinstance(operand, exp.Paren) and is_untyped_null(operand):
        return operand.replace(exp.Null())
    return operand


NUMBER_CHAINS = "x11_number_chains"


def _ends_number_chain(node, rc):
    chains, left = rc.data.setdefault(NUMBER_CHAINS, {}), node.this
    if chains.get(id(left)) is not left or made(left) or kind_of(node.expression) not in NUMBER_KINDS:
        return False
    chains[id(node)] = node
    return True


def x11_string_plus(node, rc):
    """X11: ``a + b`` with a string operand (SQLGlot keeps ``+``: ORA-01722, "operator does not exist"). string +
    string concatenates with NULL propagation (Oracle: ``CASE WHEN <nullable leaf> IS NULL .. THEN NULL ELSE a || b
    END``; PostgreSQL ``a || b``); string + number converts the string to the number type (``TO_NUMBER(s) + n``,
    ``CAST(s AS INTEGER | NUMERIC) + n``). A chain ``a + b + c`` is evaluated and typed left to right as in SQL Server:
    ``'' + 1 + 2.5`` is a decimal."""
    if made(node):
        return None
    if isinstance(node.parent, exp.Add) and node.arg_key == "this" and not made(node.parent) \
            and kind_of(node) not in NUMBER_KINDS:
        return None
    if _ends_number_chain(node, rc):
        return None
    operands = _add_operands(node)
    kinds = ["null" if is_untyped_null(o) else kind_of(o) for o in operands]
    if "text" in kinds and "bit" in kinds and all(k in ("text", "null", "bit") + NUMBER_KINDS for k in kinds):
        # SQL Server: "The data types bit and varchar are incompatible in the add operator" (Msg 402); the targets
        # would add the text as a number (Oracle: '' is NULL)
        rc.refuse("R25", node=node, detail="a bit value and a text in one + raise Msg 402 on SQL Server; CAST the bit "
                                           "value to int or to varchar")
    if "text" in kinds and "uuid" in kinds:
        rc.refuse("R25", node=node, detail="a text and a uniqueidentifier value in one + raise Msg 402 on SQL Server; "
                                           "CAST the uniqueidentifier value to varchar(36)")
        return None
    if all(k in NUMBER_KINDS for k in kinds):
        rc.data[NUMBER_CHAINS][id(node)] = node
        return None
    if "text" not in kinds or any(k not in ("text", "null") + NUMBER_KINDS for k in kinds):
        return None
    operands = [_bare_null(o) for o in operands]
    run, acc, acc_type = [], None, None
    for operand, k in zip(operands, kinds):
        if acc is None and k in ("text", "null"):
            run.append(operand)
            continue
        if acc is None:
            if run and all(blank_text(r) for r in run):
                acc = exp.Add(this=blank_number(run[0], k, sql_type(operand), rc, "X11"), expression=paren(operand))
            elif run and any(kind_of(r) == "text" for r in run):
                text = concat(run, rc) if len(run) > 1 else run[0]
                acc = exp.Add(this=paren(_text_number(text, k, sql_type(operand), rc)), expression=paren(operand))
            elif run:
                acc = exp.Add(this=dpipe(run) if len(run) > 1 else run[0], expression=paren(operand))
            else:
                acc = operand
            acc_type = sql_type(operand)
            set_type(acc, acc_type) if acc_type is not None and acc is not operand else None
            run = []
            continue
        right = _text_number(operand, kind(acc_type), acc_type, rc) if k == "text" else paren(operand)
        acc = exp.Add(this=acc, expression=right)
        acc_type = _arith_type(acc) or acc_type
        if acc_type is not None:
            set_type(acc, acc_type)
    if acc is None:
        return concat(run, rc)
    return own(acc, "X11", acc_type.sql(dialect="tsql") if acc_type is not None else None, strict=True)


def _blank_operand(node):
    """True for a blank text or a + run of blank texts (``'' + ''``): blank_number gives the SQL Server 0 for it."""
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Add) and not made(node):
        return all(_blank_operand(o) for o in _add_operands(node))
    return blank_text(node)


def x14_text_operand(root, rc):
    """X14 (whole statement, before the node walk): a text operand of + - * / % whose other operand is a number is
    converted to the type of that number, as SQL Server does (type precedence; measured on SQL Server 2022: '5' / 2
    is 2, 10 / '3' is 3, '5.55' * 1.5 is 8.40 (numeric(2,1)), '5.12345' * CAST(2 AS money) is 10.247, '1e2' * 2E0 is
    200; '5.5' / 2 and '5.5' + 2 raise Msg 245, '55.5' * 1.5 Msg 8115). The targets read the text as a NUMBER of its
    own. The text is wrapped
    in the T-SQL ``CAST(text AS <type of the number>)``, which the CAST rules of the node walk translate (X07, X05,
    X00); the operator then has two numbers (X01 truncates the int division). % of a text and a number that is not
    an integer raises Msg 402 on SQL Server: R25. A blank text or a + run of blank texts stays with blank_number
    (X11, X14: 0, or R25 for a decimal; Oracle reads '' || '' as NULL); a + run of blank texts in parentheses gets it
    here (the node walk would join the run first), and a bit or NULL operand stays with X11 and X14.

    The edge pass (``tsql_edges``) records each text operand of a number operand as a parent
    obligation of X14; this rule discharges it when it takes the operand (the CAST, or the blank text that it leaves
    to ``blank_number``), and ``tsql_edges.ledger_check`` refuses an obligation that no rule discharged. The CAST is
    the child recipe of the edge context "arithmetic" (``tsql_edges.implicit_cast``), which the conversion owner
    looks up in that context on the edge table."""
    changed = False
    for node in list(root.find_all(*ARITHMETIC)):
        if made(node):
            continue
        sides = (node.this, node.expression)
        types = [sql_type(side) for side in sides]
        kinds = [_kind_from(side, dtype) for side, dtype in zip(sides, types)]
        for text_index, number_index in ((0, 1), (1, 0)):
            text_side, number_side = sides[text_index], sides[number_index]
            if kinds[text_index] != "text" or made(text_side):
                continue
            if kinds[number_index] in NUMBER_KINDS and types[number_index] is not None:
                tsql_edges.discharge(node, "X14", rc)
            if _blank_operand(text_side):
                if isinstance(text_side, exp.Paren) and not blank_text(text_side) \
                        and kinds[number_index] in NUMBER_KINDS:
                    # qty * (@a + @b) with two blank texts is qty * 0 on SQL Server;
                    # the node walk would make the run '' || '' first (NULL on Oracle, an error on PostgreSQL)
                    text_side.replace(blank_number(text_side, kinds[number_index], types[number_index], rc, "X14"))
                    changed = True
                    break
                continue
            dtype = types[number_index]
            if kinds[number_index] not in NUMBER_KINDS or dtype is None:
                continue
            if isinstance(node, exp.Mod) and kinds[number_index] != "int":
                rc.refuse("R25", node=node, detail="%% of a text and a %s value raises Msg 402 on SQL Server (the data "
                                                   "types are incompatible in the modulo operator)" % kind(dtype))
            wrap_in_place(text_side, lambda t: tsql_edges.implicit_cast(t, dtype, "arithmetic"))
            changed = True
            break
    if changed:
        rc.applied("X14")
    return None


def x14_text_number(node, rc):
    """X14: a blank text operand of * - / % next to a number (``7E0 * ''``): SQL Server converts the blank text to 0
    for an int, float or money operand and raises Msg 8114 for a decimal operand (``blank_number``: R25); a bit
    operand next to a blank text raises Msg 402 (R25). Oracle reads '' as NULL, PostgreSQL raises.

    The conversion of a varchar against a number (a comparison, IN, BETWEEN, a CASE, IIF or
    COALESCE result) is an edge of the edge pass (``tsql_edges``): its child recipe ``CAST(text AS <number type>)``
    goes through the conversion owner (``lower_cast``: the grammar, the range and the rounding of SQL Server; a
    literal folds to the value of the result type, R25 where SQL Server raises), so this rule no longer folds a
    literal to its own value or converts those edges itself."""
    if made(node) or is_assignment(node) or not isinstance(node, (exp.Mul, exp.Sub, exp.Div, exp.Mod)):
        return None
    for blank, number in ((node.this, node.expression), (node.expression, node.this)):
        bare = blank
        while isinstance(bare, exp.Paren):
            bare = bare.this
        if blank_text(bare) and kind_of(number) in ("bit",):
            rc.refuse("R25", node=node, detail="a bit value and a text in one operator raise Msg 402 on SQL "
                                               "Server; CAST the bit value to int")
        if blank_text(bare) and kind_of(number) in NUMBER_KINDS:
            blank.replace(blank_number(bare, kind_of(number), sql_type(number), rc, "X14"))
            rc.applied("X14")
            return None
    return None


def _owner_number(value, target, rc):
    """X14: the text ``value`` converted to the number type ``target`` of the
    other side, as SQL Server converts it (type precedence), by the conversion owner: the T-SQL ``CAST(value AS
    <target>)``, lowered now by ``lower_cast`` (the SQL Server text grammar, the range and the rounding of its recipe:
    Msg 8114, 8115, 244, 245 raise; a literal folds or is refused). Before, ``to_number`` wrote a bare CAST AS NUMERIC
    / INTEGER or TO_NUMBER with no grammar and no range, and Oracle compared with its implicit conversion. The cast
    is the child recipe of the edge context "arithmetic" (``tsql_edges.implicit_cast``; a text operand of a + run is
    an arithmetic operand), so the edge table decides it, not the syntax class "branch"."""
    cast = tsql_edges.implicit_cast(value, target, "arithmetic")
    new = lower_cast(cast, rc)
    return new if new is not None else cast
