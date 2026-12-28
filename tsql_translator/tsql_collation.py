import collections
import re
import unicodedata

from sqlglot import exp

from . import tsql_binding
from . import tsql_convert
from . import tsql_dialects
from .tsql_base import (COMPARISONS, REFUSAL_VARIANTS, T, TEXT_TYPES, UNICODE_TYPES, WARNING_VARIANTS, _func,
                        int_literal, is_assignment, is_star, literal_text, set_type, str_literal, text_length, unparen,
                        unwrap_query)
from .tsql_base import owner_type as tsql_type
from .tsql_binding import first_select, merges_rows, set_leaves
from .tsql_literals import HEX_VALUE, L06_EXACT_BLANKS, _truth
from .tsql_names import catalogue_ident, free_ident
from .tsql_nodes import (NULL_SAFE, WRAPPER_ALIAS, _constant, _dual, _has_modifiers, _ident, _ref, _shim, _swap,
                         _template, _type_copy, fn, is_choose, null_class, oracle_lob_of_null, own_aggregates, placed,
                         result_values, typed_null, window_function)
from .tsql_outputs import (STAR_FUNCTION, STAR_UNKNOWN, _expand_set_stars, _function_source, _kind, _merges_rows,
                           _output_name, _select_sources, _source_name, _source_output, _source_output_items,
                           expand_star, quoted_names)
from .tsql_types import _precedence_type, is_clob, null_pairs, set_operation_types


def _merge_kinds(kinds):
    kinds = [k for k in kinds if k != "null"]
    if "other" in kinds:
        return "other"
    if "text" in kinds:
        return "text"
    return "unknown" if kinds else "null"


def _rules_on(rc):
    """T02 is active: SQL Server text rules apply by default (the switch is on and, in Write, M08 is enabled)."""
    return rc.text_rules and rc.enabled("T02") and not (rc.write and not rc.enabled("M08"))


GUARD_FREE = (exp.Column, exp.Literal, exp.Null, exp.National, exp.Boolean, exp.Var, exp.Parameter, exp.Placeholder,
              exp.Subquery, exp.Query, exp.Star, exp.Tuple, exp.DataType, exp.Identifier, exp.Predicate, exp.Connector,
              exp.Not)
MADE_MARKS = ("tsql_made", "tsql_raw", "tsql_shim", "tsql_rule_made")
UNTYPED_OPERAND = ("the type of %s is not known to the translator, so the SQL Server text rules (comparison, sort and "
                   "grouping without case and trailing blanks) cannot be applied to it; CAST it to its type")


def _untyped_operand(node, rc):
    """``node`` (under its parentheses and COLLATE) when it is an expression of the user (a function, an operator, a
    CASE) whose T-SQL type the type owner does not know while every column in it has a type, else None. The type decides
    whether the text rules apply; a T rule that
    skips such an operand compares, sorts or groups it as the target does. A column (its type is the catalogue's: W19
    in Read, R19 in Write), a literal,
    a NULL, a variable, a subquery, a constant and a node that a rule made are not guarded, nor is a statement that
    P7 did not type (``rc.typed``)."""
    while isinstance(node, (exp.Paren, exp.Collate)):
        node = node.this
    if node is None or not rc.typed or isinstance(node, GUARD_FREE) or _constant(node):
        return None
    if any(node.meta_get(mark) for mark in MADE_MARKS) or tsql_type(node) is not None:
        return None
    if any(tsql_type(column) is None for column in node.find_all(exp.Column)):
        return None
    return node


def _guard_untyped(operands, rc, extra_kinds=()):
    """R25 (``UNTYPED_OPERAND``) when an operand of a text rule has no T-SQL type (``_untyped_operand``) and no other
    operand shows that the rule compares numbers or dates (kind "other"; ``extra_kinds``: the projection kind of an
    IN or ANY / ALL subquery). The operands are the two sides of a comparison, IS [NOT] DISTINCT FROM or NULLIF, the
    subject and the values of IN, BETWEEN and a simple CASE, or one value: COUNT(DISTINCT), an ORDER BY item, MIN /
    MAX, a GROUP BY, DISTINCT or PARTITION BY key, a column of a set operation that merges or sorts its rows. In Write
    the comparisons whose operands have no text evidence stay with the R19 of the T02 helpers. Only while the
    text rules are on (``_rules_on``). It raises the refusal; with R25 in ``_disabled`` (a negative control) it returns
    False and the rule goes on as before the guard."""
    if not _rules_on(rc):
        return False
    operands = [o for o in operands if o is not None]
    untyped = [o for o in operands if _untyped_operand(o, rc) is not None]
    if not untyped:
        return False
    kinds = [_kind(o) for o in operands if not any(o is u for u in untyped)] + list(extra_kinds)
    if "other" in kinds:
        return False
    if rc.write and len(operands) > 1 and ("text" not in kinds or _literal_only_evidence(operands, [_kind(o) for o in
                                                                                                    operands])):
        return False
    node = _untyped_operand(untyped[0], rc)
    rc.refuse("R25", node=node, detail=UNTYPED_OPERAND % node.sql(dialect="tsql")[:80])
    return False


def _set_columns(setop):
    """The values of each output column of the set operation ``setop``, one for each branch; [] with a ``*`` or a branch
    of another width."""
    selects = [first_select(leaf) for leaf in set_leaves(setop)]
    if any(s is None or any(is_star(i) for i in s.expressions) for s in selects):
        return []
    if len({len(s.expressions) for s in selects}) != 1:
        return []
    return [[item.unalias() for item in items] for items in zip(*(s.expressions for s in selects))]


def _merged_values(root, rc):
    """The values that SQL Server groups or merges by equality: each GROUP BY, DISTINCT and PARTITION BY key, and each
    column of a set operation that merges rows."""
    for select in root.find_all(exp.Select):
        if _shim(select):
            continue
        if select.args.get("group") is not None:
            yield from ([key] for key in _group_keys(select.args["group"]))
        if select.args.get("distinct") is not None:
            for item in select.expressions:
                values = _star_values(item, select, rc) if is_star(item) else [item.unalias()]
                yield from ([value] for value in values)
    for setop in root.find_all(exp.SetOperation):
        if not _shim(setop) and not isinstance(_outside(setop), exp.SetOperation) and merges_rows(setop):
            yield from _set_columns(setop)
    for window in root.find_all(exp.Window):
        if not _shim(window):
            yield from ([key] for key in window.args.get("partition_by") or ())


def _star_values(star, select, rc):
    values = _mark_star(expand_star(star, select, rc, True), select, rc) or []
    for value in values:
        value.parent = select
    return values


def _guard_merged_keys(root, rc):
    """The fail-closed guard of T05: every GROUP BY, DISTINCT and PARTITION BY key and every column of a set operation
    that merges rows has a T-SQL type, or the statement is refused (``_guard_untyped``)."""
    for values in _merged_values(root, rc):
        _guard_untyped(values, rc)


TRAILING_BYTES = ("the binary values 0x%s and 0x%s differ only in 0x00 bytes at the end: SQL Server takes the shorter "
                  "one as if it had them, and the target compares the bytes; write the two with the same length")


def l05_trailing_bytes(root, rc):
    """L05 (whole statement): R25 where two binary constants that differ only in 0x00 bytes at the end are compared,
    grouped or merged. The constants of a column are those of the outputs that it reads."""
    if not rc.data.get(HEX_VALUE):
        return None
    compared = []
    for node in root.find_all(*COMPARED):
        operands, query = _compared(node)
        compared.append(operands + (_set_columns(query)[0] if query is not None and _set_columns(query) else []))
    for values in compared + list(_merged_values(root, rc)):
        found = {}
        for text in _constants(values, rc, lambda node: node.meta_get(HEX_VALUE)):
            trimmed = re.sub(r"(?:00)+$", "", text) if len(text) % 2 == 0 else text
            other = found.setdefault(trimmed, text)
            if other != text:
                rc.refuse("R25", node=placed(values[0]), detail=TRAILING_BYTES % (other, text))
                return None
    return None


def _constants(values, rc, read):
    out, seen, stack = [], set(), list(values)
    while stack:
        node = stack.pop()
        if isinstance(node, (exp.Paren, exp.Subquery)):
            stack.append(node.this)
        elif isinstance(node, exp.Query):
            stack.extend((_set_columns(node) or [[]])[0])
        elif isinstance(node, exp.Column):
            origin = tsql_binding.origin_behind_stars(tsql_binding.binding_of(node, rc), rc)
            items = _source_output_items(origin) if origin is not None else None
            if items is not None and origin.identity not in seen:
                seen.add(origin.identity)
                stack.extend(items)
        elif isinstance(node, exp.Expr) and read(node) is not None:
            out.append(read(node))
    return out


COLLATION_STOPS = (exp.Predicate, exp.Connector, exp.Not)
SOURCE_COLLATION = "tsql_source_collate"
PENDING = "pending"
COLLATION_GROUP = {"default": "ci", "ci": "ci", "ci_language": "ci", "cs": "cs", "bin": "bin"}
CONFLICT = "conflict"
FIRST_PART = (exp.Window, exp.Order, exp.Nullif) + tsql_dialects.WINDOW_WRAPPERS


def _value_parts(node):
    """The parts of the text value ``node`` that give it its text: the results of a CASE, IIF, CHOOSE, COALESCE,
    GREATEST or LEAST without the subject and the conditions, the first value of a NULLIF, the function of a window
    without PARTITION BY and ORDER BY, the value before the ORDER BY of an aggregate; every argument of another node."""
    if isinstance(node, FIRST_PART):
        parts = [node.this]
    elif is_choose(node):
        parts = node.expressions[1:]
    else:
        parts = result_values(node) or node.iter_expressions()
    return [part for part in parts if part is not None]


def _collation_labels(node):
    """The collation kinds in ``node`` by their precedence on SQL Server: {"explicit": the kind of a COLLATE (also after
    T06 dropped it), "implicit": the kinds of the text columns (``t06_source_collations`` marks a column of a derived
    table)}. An operand whose collation flows into ``node`` counts (a function or CASE result keeps the collation of its
    text values, ``_value_parts``: ``LEFT(code COLLATE Latin1_General_BIN2, 3) = 'abc'`` is case-sensitive; also MIN /
    MAX), and a subquery has the labels of its output; a condition and an argument of another type (``LEFT('abc',
    LEN(code))``) do not pass a collation on, and an explicit COLLATE wins."""
    labels = {"explicit": set(), "implicit": set()}
    queue = collections.deque([node])
    while queue:
        part = queue.popleft()
        if part is not node and isinstance(part, COLLATION_STOPS):
            continue
        kind = _collation_kind(part.expression) if isinstance(part, exp.Collate) and not _shim(part) \
            else part.meta_get("tsql_collate")
        if kind:
            return {"explicit": {kind}, "implicit": set()}
        dtype = tsql_type(part)
        if dtype is not None and dtype.this not in TEXT_TYPES:
            continue
        if isinstance(part, exp.Column):
            kind = part.meta_get(SOURCE_COLLATION) or "default"
            if kind != PENDING:
                labels["implicit"].add(kind)
        elif isinstance(part, exp.Query):
            for key, kinds in _query_labels(part).items():
                labels[key] |= kinds
        else:
            queue.extend(_value_parts(part))
    return labels


def _shared_collation(nodes):
    """The one collation kind of values that are compared, sorted or merged together: that of the COLLATE, else that of
    their columns ("default" without one); CONFLICT when two of one precedence differ."""
    found = [_collation_labels(node) for node in nodes if node is not None]
    explicit, implicit = (set().union(*(labels[key] for labels in found)) for key in ("explicit", "implicit"))
    kinds = explicit or implicit or {"default"}
    groups = {COLLATION_GROUP.get(kind, kind) for kind in kinds}
    if len(groups) > 1 or CONFLICT in groups:
        return CONFLICT
    return next(kind for kind in ("ci_language", "ci", "cs", "bin", "default") if kind in kinds)


def _query_labels(query):
    found = [_collation_labels(select.expressions[0].unalias()) for select in map(first_select, set_leaves(query))
             if select is not None and select.expressions and not is_star(select.expressions[0])]
    return {key: set().union(*(labels[key] for labels in found)) for key in ("explicit", "implicit")}


def _resolved_collation(nodes, rc):
    """``_shared_collation`` with R30 for a conflict."""
    if rc.data.get(SOURCE_COLLATION) is False:
        return "default"
    kind = _shared_collation(nodes)
    if kind == CONFLICT:
        rc.refuse("R30", node=placed(next(node for node in nodes if node is not None)),
                  message=REFUSAL_VARIANTS["R30_conflict"])
        return "default"
    return kind


def _collate_mark(node):
    """The collation kind of ``node`` (``_shared_collation``), or None for the default collation."""
    kind = _shared_collation([node]) if node is not None else "default"
    return None if kind == "default" else kind


def _mode(nodes, rc):
    """"ci" (case-insensitive, trailing spaces ignored), "cs" (case-sensitive, trailing spaces ignored) or None
    (leave the text comparison as it is)."""
    kind = _resolved_collation(nodes, rc)
    if kind in ("ci", "ci_language"):
        return "ci" if rc.enabled("T02") else None
    if kind in ("cs", "bin"):
        return "cs" if _rules_on(rc) else None
    return "ci" if _rules_on(rc) else None


def _fold_mode(nodes, rc, rule="T02"):
    """``_mode``, with W02 for ``rule`` when the text rules are off."""
    mode = _mode(nodes, rc)
    if mode is None:
        _note_off(rc, rule)
    return mode


def _linguistic_order(nodes, rc):
    """R30 for an order (ORDER BY, <, >, BETWEEN, MIN, MAX) under a case-sensitive linguistic collation (*_CS_*):
    SQL Server sorts 'a' < 'B' < 'b' there, and the binary order of the targets differs; also under a collation of
    another language (Chinese_PRC_CI_AS sorts by the pronunciation). Equality, IN, LIKE, GROUP BY and DISTINCT under
    *_CS_* are exact (binary with RTRIM: q h01); *_BIN / *_BIN2 orders are binary on every engine. Returns True when
    the caller must stop."""
    kind = _resolved_collation(nodes, rc)
    if kind not in ("cs", "ci_language"):
        return False
    rc.refuse("R30", node=placed(nodes[0]),
              message=REFUSAL_VARIANTS["R30_case_order" if kind == "cs" else "R30_language_order"])
    return True


def _note_off(rc, rule):
    """W02: the switch is off and a text comparison, sort or grouping was left case-sensitive."""
    if not rc.text_rules:
        rc.warn("W02", rule=rule)


def _record(rc):
    rc.applied("T02")
    if rc.write:
        rc.applied("M08")


def _strip_folds(node, ci):
    """The operand under redundant UPPER( ) / LOWER( ) / RTRIM( ) wrappers (UPPER(RTRIM(UPPER(x))) =
    UPPER(RTRIM(x))), also under the Oracle blank guard of ``_rtrim``."""
    while True:
        if ci and isinstance(node, (exp.Upper, exp.Lower)):
            node = node.this
        elif isinstance(node, exp.Trim) and node.args.get("position") == "TRAILING" \
                and node.args.get("expression") is None:
            node = node.this
        elif isinstance(node, exp.Anonymous) and (node.name or "").upper() == "RTRIM" and len(node.expressions) == 1:
            node = node.expressions[0]
        elif isinstance(node, exp.Anonymous) and node.meta_get("tsql_rtrim"):
            node = node.expressions[0]
        else:
            return node


def _fold_text(text, mode):
    text = text.rstrip(" ")
    return text.upper() if mode == "ci" else text


LOB_CALLS = {"TO_CLOB": "CLOB", "TO_NCLOB": "NCLOB"}
LOB_ENDS = (exp.Cast, exp.TryCast, exp.Predicate, exp.Connector, exp.DataType, exp.Literal)
LOB_READS = ("TO_CHAR", "TO_NCHAR", "DBMS_LOB.SUBSTR", "DBMS_LOB.COMPARE", "LENGTH", "LENGTH2", "LENGTHB", "INSTR",
             "ASCII", "REGEXP_INSTR", "REGEXP_COUNT", "TO_NUMBER", "TO_BINARY_DOUBLE", "TO_BINARY_FLOAT", "TO_DATE",
             "TO_TIMESTAMP", "TO_TIMESTAMP_TZ", "NLSSORT", "HEXTORAW", "RAWTOHEX")


def _lob_type(node, rc):
    """"CLOB" or "NCLOB" for a text value of that type on Oracle, else None: a column of the type (also behind the
    output of a derived table, each output read one time), TO_CLOB / TO_NCLOB, the NULL of the type, or a text function
    or CASE result over one of them (SUBSTR of a CLOB is a CLOB)."""
    stack, seen = [node], set()
    while stack:
        node = stack.pop()
        dtype = tsql_type(node)
        if oracle_lob_of_null(node) in LOB_CALLS.values():
            return oracle_lob_of_null(node)
        if isinstance(node, LOB_ENDS) or (dtype is not None and dtype.this not in TEXT_TYPES):
            continue
        name = (node.name or "").upper() if isinstance(node, exp.Anonymous) else ""
        if name in LOB_CALLS:
            return LOB_CALLS[name]
        if name in LOB_READS:
            continue
        if isinstance(node, exp.Column):
            info = rc.column(node)
            if info is not None:
                if is_clob(node, rc):
                    return info.target_type.upper()
            elif dtype is not None and (dtype.this == T.TEXT or text_length(dtype) == "max"
                                        or tsql_convert.long_varchar(dtype)):
                binding = tsql_binding.binding_of(node, rc)
                items = _source_output_items(binding.origin) if binding is not None else None
                if items is None and not tsql_convert.long_varchar(dtype):
                    return "CLOB"
                if items and binding.origin.identity not in seen:
                    seen.add(binding.origin.identity)
                    stack.extend(items)
        elif isinstance(node, exp.Query):
            stack.extend(s.expressions[0].unalias() for s in map(first_select, set_leaves(node))
                         if s is not None and s.expressions)
        else:
            stack.extend(_value_parts(node))
    return None


def clob_text(node, rc):
    """Oracle: ``TO_CHAR(node)`` for a CLOB or NCLOB value (``_lob_type``), else ``node``: Oracle has no comparison,
    sort, group, MIN / MAX or DISTINCT of a LOB (ORA-00932). ORA-22835 above 4,000 bytes."""
    if not rc.oracle or _lob_type(node, rc) is None:
        return node
    return set_type(fn("TO_CHAR", node), "nvarchar(4000)")


def _never_null(node):
    """True for a value that is never NULL on SQL Server, whatever its columns hold: a literal, CONCAT, ISNULL(x, 'a'),
    a CASE without a NULL branch, a text function or a + of such values (``tsql_nodes.null_class``)."""
    if node is None or node.meta_get("tsql_null_cond"):
        return False
    if isinstance(node, (exp.Min, exp.Max)) and node.meta_get("tsql_t05"):
        return _never_null(node.this)
    known = null_class(node)
    if known == "never":
        return True
    if known == "coalesce":
        return any(_never_null(value) for value in [node.this] + list(node.expressions))
    if known == "branch":
        return all(_never_null(value) for value in result_values(node))
    return (known == "strict" or isinstance(node, exp.DPipe)) and not node.meta_get("tsql_null_when") and all(
        _never_null(child) for child in node.iter_expressions() if not isinstance(child, exp.DataType))


def _holds_text(node):
    """True for a value that is never '' and never NULL: a text literal that is not '', or a value that always holds one
    (``ISNULL(x, 'a')``, ``x || 'a'``)."""
    if isinstance(node, (exp.Coalesce, exp.DPipe)):
        return any(_holds_text(child) for child in node.iter_expressions())
    if isinstance(node, exp.Case):
        return all(value is not None and _holds_text(value) for value in result_values(node))
    if isinstance(node, (exp.Paren, exp.Upper, exp.Lower, exp.Cast, exp.Min, exp.Max)):
        return _holds_text(node.this)
    return bool(literal_text(node))


def _empty_is_null(node):
    """Oracle: True for a value whose only NULL is the '' of SQL Server (``ISNULL(x, '')``). A '' that a COALESCE
    replaces by a later argument on Oracle (``COALESCE(x, '', y)``) is none."""
    return _never_null(node) and not _holds_text(node) and not any(replaced for _, replaced in _shown_blanks(node))


def _shown_blanks(node):
    found, stack = [], [(node, False)]
    while stack:
        value, replaced = stack.pop()
        if literal_text(value) is not None:
            if literal_text(value) == "":
                found.append((value, replaced))
        elif isinstance(value, exp.Coalesce):
            values = result_values(value)
            last = max((i for i, item in enumerate(values) if literal_text(item) != ""), default=0)
            stack.extend((item, replaced or i < last) for i, item in enumerate(values))
        elif isinstance(value, (exp.Case, exp.If)):
            stack.extend((item, replaced) for item in result_values(value) if item is not None)
        elif isinstance(value, exp.Select):
            stack.extend((item, replaced) for item in value.expressions)
        elif not isinstance(value, (exp.Predicate, exp.Connector, exp.Not)):
            stack.extend((item, replaced) for item in value.iter_expressions())
    return found


def _exact_blanks(node, rc):
    """The '' literals that ``node``, a value that a rule reads as SQL Server does, can show do not count for W01; a ''
    in a condition inside ``node`` does."""
    literals = [literal for literal, _ in _shown_blanks(node)]
    for literal in literals:
        literal.meta["tsql_l06_exact"] = True
    if literals:
        rc.data[L06_EXACT_BLANKS] = True


def _blank_results(node, rc):
    """Oracle: ``node`` with ' ' for each '' that a CASE of it can give, so that this value is not NULL there."""
    stack = [node]
    while stack:
        value = stack.pop()
        if isinstance(value, exp.Paren):
            stack.append(value.this)
        elif isinstance(value, (exp.Case, exp.If)):
            stack.extend(v for v in result_values(value) if v is not None)
        elif value is not node and literal_text(value) == "":
            value.replace(set_type(type(value)(**{**value.args, "this": BLANK}), _type_copy(value, "varchar(1)")))
            rc.data[L06_EXACT_BLANKS] = True
    return node


BLANK = " "


def _rtrim(node, rc):
    """``RTRIM(node)``. Oracle: ``NVL2(node, NVL(RTRIM(node), ' '), NULL)``: RTRIM of an all-blank value is NULL there
    ('' is NULL), where SQL Server compares it as ''. The single blank keeps such a value non-NULL, equal to the other
    blank values and below every other text (an RTRIM result never ends with a blank), so ``<>``, NOT, GROUP BY,
    COUNT(DISTINCT) and joins treat it as SQL Server does. Also a NOT NULL catalogue column keeps the NVL2 test: on
    the NULL side of an outer join or OUTER APPLY it is NULL, and SQL Server compares that NULL as UNKNOWN. A value
    whose only NULL is a '' of SQL Server (``ISNULL(x, '')``: ``_empty_is_null``) is ``NVL(RTRIM(node), ' ')``, and a ''
    branch of a CASE that can also be NULL is ' '. A CLOB is read as text (``clob_text``)."""
    if not rc.oracle:
        return _func("RTRIM", node)
    node = clob_text(node, rc)
    if _empty_is_null(node):
        _exact_blanks(node, rc)
        new = _func("NVL", _func("RTRIM", node), exp.Literal.string(BLANK))
        new.meta["tsql_rtrim"] = True
        return new
    node = _blank_results(node, rc)
    new = _func("NVL2", node, _func("NVL", _func("RTRIM", node.copy()), exp.Literal.string(BLANK)), exp.Null())
    new.meta["tsql_rtrim"] = True
    return new


def _order_key(node, mode, rc):
    """The operand of a text order (<, >, <=, >=, BETWEEN, > ALL / ANY): the T03 sort key (``_sort_key``), so that
    a filter keeps the rows that ORDER BY puts on the same side ('Ébène' sorts with E, punctuation before the
    letters, case ignored), as SQL Server orders them. Oracle ``NLSSORT(<blank-guarded RTRIM>,
    'NLS_SORT=UCA0700_DUCET_CI_VN')``, PostgreSQL ``LOWER(RTRIM(x)) COLLATE "und-x-icu"``; a string literal is
    trimmed now (an all-blank one is ' ' on Oracle) and lower-cased when it is ASCII; on PostgreSQL it takes the
    collation of the other side (``x BETWEEN 'a' COLLATE .. AND ..`` is a syntax error there); "cs" (T06 BIN): the
    BINARY / "C" key."""
    text = literal_text(node)
    if text is None:
        return set_type(_sort_key(_strip_folds(node, mode == "ci"), mode, rc), _type_copy(node, "nvarchar(4000)"))
    trimmed = text.rstrip(" ")
    if rc.oracle:
        value = exp.Literal.string(trimmed or BLANK)
        if isinstance(node, exp.National) or node.meta_get("tsql_national"):
            value = exp.National(this=trimmed or BLANK)
            value.meta["tsql_national"] = True
        collation = "NLS_SORT=UCA0700_DUCET_CI_VN" if mode == "ci" else "NLS_SORT=BINARY"
        return set_type(_func("NLSSORT", value, exp.Literal.string(collation)), _type_copy(node, "varchar(8000)"))
    if mode == "cs":
        value = exp.Literal.string(trimmed)
    else:
        value = exp.Literal.string(trimmed.lower()) if trimmed.isascii() \
            else exp.Lower(this=exp.Literal.string(trimmed))
    return set_type(value, _type_copy(node, "varchar(8000)"))


def _fold(node, mode, rc, order=False):
    """``UPPER(RTRIM(node))`` ("ci") or ``RTRIM(node)`` ("cs"), with the Oracle blank guard of ``_rtrim``; for an order
    (<, >, BETWEEN) the T03 sort key (``_order_key``). A string literal is folded now when it is ASCII (the engines
    fold non-ASCII letters with their own rules, so both sides then use the engine's UPPER); an all-blank literal is
    ' ' on Oracle."""
    if order:
        return _order_key(node, mode, rc)
    text = literal_text(node)
    if text is not None and (text.isascii() or mode == "cs"):
        folded = _fold_text(text, mode)
        if rc.oracle and folded == "":
            folded = BLANK
        new = exp.National(this=folded) if isinstance(node, exp.National) else exp.Literal.string(folded)
        if node.meta_get("tsql_national"):
            new.meta["tsql_national"] = True
        return set_type(new, _type_copy(node, "varchar(8000)"))
    inner = _strip_folds(node, mode == "ci")
    new = _rtrim(inner.copy(), rc)
    if mode == "ci":
        new = exp.Upper(this=new)
    return set_type(new, _type_copy(node, "nvarchar(4000)"))


def _min(node, rc):
    """``MIN(node)``: the value shown for a group merged by T02 (T05; T04 leaves it alone)."""
    new = exp.Min(this=clob_text(node, rc))
    new.meta["tsql_t05"] = True
    return set_type(new, _type_copy(node, "nvarchar(4000)"))


def _same(a, b, exact=False):
    """True when two expressions name the same value as T-SQL compares them: the same structure, names without case,
    and each column with or without its table qualifier (``exact``: with equal qualifiers). Two different qualifiers
    are two columns, also inside an expression (``LEFT(a.name, 1)`` and ``LEFT(b.name, 1)``)."""
    stack = [(a, b)]
    while stack:
        a, b = stack.pop()
        if isinstance(a, list) and isinstance(b, list):
            if len(a) != len(b):
                return False
            stack.extend(zip(a, b))
        elif not isinstance(a, exp.Expr) or not isinstance(b, exp.Expr):
            if (a or None) != (b or None):
                return False
        elif type(a) is not type(b):
            return False
        elif isinstance(a, exp.Identifier):
            if a.name.lower() != b.name.lower():
                return False
        elif isinstance(a, exp.Column):
            left, right = (a.table or "").lower(), (b.table or "").lower()
            if a.name.lower() != b.name.lower() or (left != right and (exact or (left and right))):
                return False
        else:
            stack.extend((a.args.get(key), b.args.get(key)) for key in a.args.keys() | b.args.keys())
    return True


def _same_key(node, keys):
    """The group key that ``node`` names, first one with the same qualifiers, else one that matches a column without
    a qualifier; None when no key matches."""
    return next((key for exact in (True, False) for key in keys if _same(node, key, exact)), None)


def _header_alias(item, rc):
    """The alias that keeps the output name of a select item that a rule rewrites: a copy of the user's alias (the
    rename pass then applies the header names of N02), else the catalogue spelling of a bare column. None for an item
    that has no name (an expression without an alias: SQL Server gives it none, and AS "" is invalid SQL on both
    targets): the rewritten item stays without an alias (``_named``)."""
    if isinstance(item, exp.Alias):
        return item.args["alias"].copy()
    if _output_name(item) is None:
        return None
    info = rc.column(item)
    ident = catalogue_ident(info.name, rc.target, "alias") if info is not None \
        else free_ident(item.name, rc.target, "alias")
    ident.meta["tsql_raw"] = True
    return ident


def _named(new, item, rc):
    """``new`` (the rewritten select item ``item``) with the output name of ``item`` (``_header_alias``), or ``new``
    itself when ``item`` has no name."""
    alias = _header_alias(item, rc)
    return new if alias is None else exp.Alias(this=new, alias=alias)


# == T rules ======================================================================================================

# -- T06 COLLATE --------------------------------------------------------------------------------------------------

DEFAULT_COLLATIONS = frozenset({"DATABASE_DEFAULT", "CATALOG_DEFAULT"})
GENERAL_ORDER = re.compile(r"LATIN1_GENERAL(?:_90|_100)?|SQL_LATIN1_GENERAL_CP1")
DOTLESS_I = re.compile(r"TURKISH|AZERI|_CP1254")
EXPANDED_UMLAUT = re.compile(r"^GERMAN_PHONEBOOK")
WINDOWS_FAMILIES = """ALBANIAN ARABIC ASSAMESE AZERI_CYRILLIC AZERI_LATIN BASHKIR BENGALI BOSNIAN_CYRILLIC BOSNIAN_LATIN
BRETON CHINESE_HONG_KONG_STROKE CHINESE_PRC CHINESE_PRC_STROKE CHINESE_SIMPLIFIED_PINYIN CHINESE_SIMPLIFIED_STROKE_ORDER
CHINESE_TAIWAN_BOPOMOFO CHINESE_TAIWAN_STROKE CHINESE_TRADITIONAL_BOPOMOFO CHINESE_TRADITIONAL_PINYIN
CHINESE_TRADITIONAL_STROKE_COUNT CHINESE_TRADITIONAL_STROKE_ORDER CORSICAN CROATIAN CYRILLIC_GENERAL CZECH
DANISH_GREENLANDIC DANISH_NORWEGIAN DARI DIVEHI ESTONIAN FINNISH_SWEDISH FRENCH FRISIAN GEORGIAN_MODERN_SORT
GERMAN_PHONEBOOK GREEK HEBREW HUNGARIAN HUNGARIAN_TECHNICAL ICELANDIC INDIC_GENERAL JAPANESE JAPANESE_BUSHU_KAKUSU
JAPANESE_UNICODE JAPANESE_XJIS KAZAKH KHMER KOREAN KOREAN_WANSUNG LAO LATIN1_GENERAL LATVIAN LITHUANIAN
MACEDONIAN_FYROM MALTESE MAORI MAPUDUNGAN MODERN_SPANISH MOHAWK NEPALI NORWEGIAN PASHTO PERSIAN POLISH ROMANIAN ROMANSH
SAMI_NORWAY SAMI_SWEDEN_FINLAND SERBIAN_CYRILLIC SERBIAN_LATIN SLOVAK SLOVENIAN SYRIAC TAMAZIGHT TATAR THAI TIBETAN
TRADITIONAL_SPANISH TURKISH TURKMEN UIGHUR UKRAINIAN UPPER_SORBIAN URDU UZBEK_LATIN VIETNAMESE WELSH YAKUT""".split()
SQL_FAMILIES = """1XCOMPAT ALTDICTION ALTDICTION_PREF ALTDICTION2 CROATIAN CZECH DANISH_PREF ESTONIAN HUNGARIAN
ICELANDIC_PREF LATIN1_GENERAL LATIN1_GENERAL_PREF LATVIAN LITHUANIAN MIXDICTION POLISH ROMANIAN SCANDINAVIAN
SCANDINAVIAN_PREF SLOVAK SLOVENIAN SWEDISHPHONE_PREF SWEDISHSTD_PREF UKRAINIAN""".split()
COLLATION_NAME = re.compile(
    r"(?=.*_(?:1[046]0_BIN2|(?:90|100)_C\w*_SC|1[46]0_C\w*)_UTF8$|(?!.*_UTF8))"
    r"(?P<family>(?:%s)(?:_(?:90|100|140|160))?|SQL_(?:%s|EBCDIC\d+(?:_2)?)_CP\d+)"
    r"_(?:(?P<binary>BIN2?)|C(?P<case>[IS])_A(?P<accent>[IS])(?:_KS)?(?:_WS)?(?:_SC)?(?:_VSS)?)(?:_UTF8)?"
    % ("|".join(WINDOWS_FAMILIES), "|".join(SQL_FAMILIES)))


def _collation_name(node):
    return (node.name if isinstance(node, exp.Expr) else str(node or "")).upper()


def _collation_kind(name_node):
    """The kind of a T-SQL collation name: "ci" (the case-insensitive collations with the general Latin order,
    ``GENERAL_ORDER``), "ci_language" (the other ``*_CI_*`` ones: equality as "ci", an order by the rules of the
    language), "cs" (case-sensitive linguistic), "bin" (*_BIN, *_BIN2: code-point order), "default"
    (DATABASE_DEFAULT / CATALOG_DEFAULT: the default text rules) or None (no equivalent, or no name of a SQL Server
    collation, R30). An accent-insensitive collation (``_AI``) has no equivalent: UPPER() does not fold accents. Nor has a
    case-insensitive Turkish or Azeri one (``DOTLESS_I``): i and I are two letters there. Nor has a German phone book
    one (``EXPANDED_UMLAUT``): ä is equal to ae there."""
    name = _collation_name(name_node)
    if name in DEFAULT_COLLATIONS:
        return "default"
    found = COLLATION_NAME.fullmatch(name)
    if found is None:
        return None
    if found["binary"]:
        return "bin"
    if found["accent"] == "I" or EXPANDED_UMLAUT.search(found["family"]):
        return None
    if found["case"] == "S":
        return "cs"
    if DOTLESS_I.search(found["family"]):
        return None
    return "ci" if GENERAL_ORDER.fullmatch(found["family"]) else "ci_language"


def t06_collate(node, rc):
    """T06: ``x COLLATE *_CS_* / *_BIN / *_BIN2`` -> x marked case-sensitive (binary comparisons are native, trailing
    spaces still ignored; ORDER BY of *_BIN / *_BIN2 ``NLSSORT(x, 'NLS_SORT=BINARY')`` / ``x COLLATE "C"``; an order
    under *_CS_* is refused, ``_linguistic_order``); ``*_CI_*`` -> x marked case-insensitive (T02 applies to it,
    also with the switch off; an order under a collation of another language is refused); DATABASE_DEFAULT -> x (the
    default rules, also for a column of another collation); other collations, also accent-insensitive ones,
    ``Turkish_CI_AS`` and ``German_PhoneBook_CI_AS``, and a name that is no collation (Msg 448) are refused (R30). The
    ``x COLLATE "C"`` of the L06 order forms is target SQL that L06 marks (``tsql_shim``): T06 and T02 leave it
    alone."""
    if _shim(node):
        return None
    kind = _collation_kind(node.expression)
    if kind is None:
        name = node.expression.name
        rc.refuse("R30", node=node, message=None if COLLATION_NAME.fullmatch(name.upper()) else
                  REFUSAL_VARIANTS["R30_unknown"].format(name=name))
        return None
    inner = node.this.copy()
    inner.meta["tsql_collate"] = kind
    if tsql_type(node.this) is not None:
        set_type(inner, tsql_type(node.this).copy())
    return inner


def t06_source_collations(root, rc):
    """T06 (whole statement, first): a column that reads a derived table, a CTE, an APPLY query or a VALUES list has the
    collation of the output that it reads (SQL Server: the implicit collation of a column, which wins over a literal):
    ``meta[SOURCE_COLLATION]``, read by ``_collation_labels``. A mark of an earlier step (``early_collation``) is made
    again: a PIVOT is a derived table now."""
    rc.data[SOURCE_COLLATION] = _has_collation(root)
    if rc.data[SOURCE_COLLATION]:
        columns = list(root.find_all(exp.Column))
        for column in columns:
            if column.meta_get(SOURCE_COLLATION) is not None:
                del column.meta[SOURCE_COLLATION]
        for column in columns:
            _mark_source(column, tsql_binding.binding_of(column, rc), rc)
    return None


def _has_collation(root):
    return any(_collation_kind(c.expression) != "default" for c in root.find_all(exp.Collate))


def _collates(rc):
    """True when the statement holds a COLLATE, also for a rule that runs before T06."""
    if SOURCE_COLLATION not in rc.data:
        rc.data[SOURCE_COLLATION] = _has_collation(rc.root)
    return rc.data[SOURCE_COLLATION]


def early_collation(nodes, rc):
    """``_shared_collation`` of ``nodes`` for a rule that runs before T06: their columns get the marks first."""
    if not _collates(rc):
        return "default"
    nodes = [node for node in nodes if node is not None]
    for node in nodes:
        for column in node.find_all(exp.Column):
            _mark_source(column, tsql_binding.binding_of(column, rc), rc)
    return _shared_collation(nodes)


def output_collation(source, name, rc):
    """The collation kind of the output ``name`` that the FROM or JOIN source ``source`` shows to its own PIVOT."""
    if not _collates(rc):
        return "default"
    bare = source.copy()
    bare.set("pivots", None)
    bare.parent = source.parent
    column = exp.Column(this=_ident(name))
    tsql_binding.record(column, _found(tsql_binding.output(bare, name.lower(), rc)))
    return early_collation([column], rc)


def _mark_source(column, binding, rc):
    """Mark ``column`` with the collation of the output that ``binding`` names. While its items are read it is PENDING:
    the reference of a recursive CTE to itself has the collation of the other branches."""
    if column.meta_get(SOURCE_COLLATION) is not None:
        return
    column.meta[SOURCE_COLLATION] = PENDING
    origin = tsql_binding.origin_behind_stars(binding, rc)
    items = _source_output_items(origin) if origin is not None else None
    for item in items or ():
        for inner in item.find_all(exp.Column):
            _mark_source(inner, tsql_binding.binding_of(inner, rc), rc)
    column.meta[SOURCE_COLLATION] = _shared_collation(items) if items else "default"


def _mark_star(refs, select, rc):
    """``refs``, the columns of a ``*`` of ``select``, with the collation of the outputs that they read."""
    if rc.data.get(SOURCE_COLLATION):
        for ref in refs or ():
            _mark_source(ref, _found(tsql_binding.lookup(select, (ref.table or "").lower(), ref.name.lower(), rc)), rc)
    return refs


def _found(binding):
    return None if binding is tsql_binding.MISSING else binding


# -- T01 LIKE of a value that can be '' ------------------------------------------------------------------------------

def t01_empty_subjects(root, rc):
    """T01 (Oracle, whole statement, before the patterns): ``ISNULL(x, '') LIKE 'a%'`` is FALSE where x is NULL on SQL
    Server, and UNKNOWN on Oracle, which loses the row under NOT: ``(NOT v IS NULL AND v LIKE 'a%')``, NOT LIKE ``(v IS
    NULL OR NOT v LIKE 'a%')``, for a value v whose only NULL is '' (``_empty_is_null``). The pattern ``%`` matches
    every value: TRUE. A pattern that is not a literal keeps the LIKE and W01."""
    for like in list(root.find_all(exp.Like)):
        node = like.parent if isinstance(like.parent, exp.Escape) else like
        pattern = literal_text(like.expression)
        if not pattern or _shim(node) or not _empty_is_null(like.this):
            continue
        negate = bool(like.args.get("negate"))
        escape = node.expression.name if node is not like else None
        if not pattern.strip("%"):
            if escape == "%":
                continue
            new = _truth(not negate)
        else:
            _exact_blanks(like.this, rc)
            if not negate and _unknown_is_false(node):
                continue
            empty = exp.Is(this=like.this.copy(), expression=exp.Null())
            new = exp.Paren(this=exp.Or(this=empty, expression=exp.Placeholder()) if negate
                            else exp.And(this=exp.Not(this=empty), expression=exp.Placeholder()))
        root = _swap(node, new, root)
        if isinstance(new, exp.Paren):
            new.this.set("expression", node)
        else:
            rc.data[L06_EXACT_BLANKS] = True
        rc.applied("T01")
    return root


def _unknown_is_false(condition):
    """True for a condition whose UNKNOWN has the effect of FALSE: a WHERE, ON, HAVING or WHEN, or an AND / OR part of
    one, not under NOT."""
    parent = condition.parent
    while isinstance(parent, (exp.And, exp.Or, exp.Paren)):
        condition, parent = parent, parent.parent
    if isinstance(parent, exp.If):
        return condition.arg_key == "this"
    return isinstance(parent, (exp.Where, exp.Having)) or (isinstance(parent, exp.Join) and condition.arg_key == "on")


# -- T05 merged groups ---------------------------------------------------------------------------------------------

def _shown_value(node, key, rolled, rc):
    """MIN(node) for a merged key; a key inside ROLLUP / CUBE / GROUPING SETS shows NULL on its super-aggregate
    rows, as the key itself does: ``CASE WHEN GROUPING(<folded key>) = 1 THEN NULL ELSE MIN(node) END``."""
    new = _min(node.copy(), rc)
    folded = (rolled or {}).get(id(key))
    if folded is None:
        return new
    test = exp.EQ(this=exp.Grouping(expressions=[folded.copy()]), expression=exp.Literal.number(1))
    return set_type(exp.Case(ifs=[exp.If(this=test, true=exp.Null())], default=new),
                    _type_copy(node, "nvarchar(4000)"))


def _min_over_keys(node, keys, rolled, outer):
    """Each sub-expression of ``node`` equal to a merged key (outside aggregates and subqueries, but also in the
    arguments, PARTITION BY and ORDER BY of a window function, which reads the rows after GROUP BY, and an outer
    reference inside a subquery: ``_outer_key_refs`` with ``outer`` = (the grouped select, rc)) becomes MIN(sub)
    (``_shown_value``); returns the new node (``node`` itself when only its children changed)."""
    key = _same_key(node, keys)
    if key is not None:
        return _shown_value(node, key, rolled, outer[1])
    if isinstance(node, exp.Window):
        children = _window_operands(node)
    elif isinstance(node, (exp.Subquery, exp.Query)):
        _outer_key_refs(node, keys, rolled, *outer)
        return node
    elif isinstance(node, (exp.AggFunc, exp.Grouping, exp.GroupingId)):
        return node
    else:
        children = list(node.iter_expressions())
    for child in children:
        if child is None:
            continue
        new = _min_over_keys(child, keys, rolled, outer)
        if new is not child:
            child.replace(new)
    return node


def _window_operands(window):
    """The operands of ``window``: the arguments of its function (also the ORDER BY of WITHIN GROUP), PARTITION BY and
    ORDER BY."""
    out, function = [], window.this
    while isinstance(function, tsql_dialects.WINDOW_WRAPPERS):
        out.append(function.args.get("expression"))
        function = function.this
    return list(function.iter_expressions()) + out + list(window.args.get("partition_by") or ()) \
        + [window.args.get("order")]


def _binds_inside(column, query, rc):
    """True when the unqualified ``column`` of the subquery ``query`` names a column of a source inside it (T-SQL
    binds a name to the nearest scope), False when no source there has it, None when a source is not known (no
    catalogue, a table function: ``_source_output``)."""
    name = column.name.lower()
    node = column.parent
    while node is not None:
        if isinstance(node, exp.Select):
            for source in _select_sources(node):
                columns = _source_output(source, rc)
                if columns is None:
                    return None
                if name in [n.lower() for n, _, _ in columns]:
                    return True
        if node is query:
            return False
        node = node.parent
    return None


OUTER_KEY = "tsql_outer_key"


def _outer_key_refs(query, keys, rolled, select, rc):
    """A correlated subquery that reads a merged key of the outer select (``(SELECT COUNT(*) FROM customers c2 WHERE
    c2.city = c.city)`` with ``GROUP BY c.city`` or ``GROUP BY city``) shows MIN(key) there too: the outer rows are
    grouped by the folded key, and PostgreSQL refuses the bare column ("subquery uses ungrouped column"). Oracle
    refuses an outer aggregate there (ORA-00934) and accepts the bare column where T02 folds it into the GROUP BY
    expression itself: the column gets the mark ``OUTER_KEY``, which ``t05_outer_keys`` reads after T02. An outer
    reference is a qualified column whose qualifier names no source inside the subquery, or an unqualified one that no
    source inside it has (``_binds_inside``); it is the key when the two name the same column of the grouped select (an
    unqualified name takes the qualifier of the one source of ``select`` that has it: ``_source_qualifier``). An
    aggregate of the subquery that reads outer references only belongs to the outer select and reads its rows."""
    inner = {(_source_name(s) or "").lower() for s in query.find_all(exp.Table, exp.Subquery, exp.Lateral, exp.Values)
             if s is not query}

    def qualifier(column):
        found = column.table or _source_qualifier(column, select, rc)
        return found.lower() if found else None

    def inside(column):
        return column.table.lower() in inner if column.table else _binds_inside(column, query, rc) is not False

    for column in list(query.find_all(exp.Column)):
        if isinstance(column.this, exp.Star) or inside(column):
            continue
        aggregate = _aggregate_of(column, query)
        if aggregate is not None and not any(inside(c) for c in aggregate.find_all(exp.Column)):
            continue
        for key in keys:
            if not isinstance(key, exp.Column) or key.name.lower() != column.name.lower():
                continue
            if column.table and key.table and column.table.lower() != key.table.lower():
                continue
            if (not column.table or not key.table) and (qualifier(column) is None
                                                       or qualifier(column) != qualifier(key)):
                continue
            if rc.postgres:
                column.replace(_shown_value(column, key, rolled, rc))
            else:
                column.meta[OUTER_KEY] = True
            break


def _aggregate_of(column, query):
    node = column.parent
    while node is not None and node is not query:
        if isinstance(node, exp.AggFunc) and not window_function(node):
            return node
        node = node.parent
    return None


OUTER_AGGREGATE_DETAIL = ("an aggregate in a subquery that reads columns of its outer query only: SQL Server computes "
                          "it over the rows of the outer query, Oracle over the rows of the subquery (or ORA-00934). "
                          "Compute the aggregate in a derived table of the outer query and read its column")


def t05_outer_aggregates(root, rc):
    """Oracle: R25 for an aggregate in a subquery whose columns are all outer references (``(SELECT MAX(o.a) FROM
    x)``, ``WHERE x.a > MAX(o.a)``). It belongs to the outer query on SQL Server and PostgreSQL, and on Oracle in the
    WHERE of ``HAVING EXISTS (..)`` only (measured)."""
    for aggregate in root.find_all(exp.AggFunc):
        select = aggregate.find_ancestor(exp.Select)
        if select is None or select.parent is None or _shim(aggregate) or window_function(aggregate):
            continue
        columns = [c for c in aggregate.find_all(exp.Column) if not isinstance(c.this, exp.Star)]
        scopes = {id(_outer_scope(column, rc)) for column in columns}
        if columns and id(None) not in scopes and scopes != {id(_exists_of_having(aggregate, select))}:
            rc.refuse("R25", node=aggregate, detail=OUTER_AGGREGATE_DETAIL)
            return None
    return None


def _outer_scope(column, rc):
    binding = tsql_binding.resolve(column, rc, keys=False)
    return binding.scope if binding is not None and binding.kind == "outer" else None


def _exists_of_having(aggregate, select):
    having = select.parent.find_ancestor(exp.Having, exp.Select) if isinstance(select.parent, exp.Exists) else None
    in_where = isinstance(aggregate.find_ancestor(exp.Where, exp.Select), exp.Where)
    return having.parent if in_where and isinstance(having, exp.Having) else None


OUTER_KEY_DETAIL = ("a subquery that reads the text GROUP BY key %s of its outer query other than in an equality "
                    "comparison: Oracle knows only the folded key there (ORA-00979). Group in a derived table and read "
                    "its column in the subquery")


def t05_outer_keys(root, rc):
    """T05 (Oracle, after T02): a reference of a subquery to a merged text key of its outer query (``OUTER_KEY``)
    is valid only inside the GROUP BY expression itself, else the statement is refused (R25)."""
    for column in root.find_all(exp.Column):
        if column.meta_get(OUTER_KEY) and not _reads_group_key(column):
            rc.refuse("R25", node=column, detail=OUTER_KEY_DETAIL % column.sql(dialect="tsql"))
            return None
    return None


def _reads_group_key(column):
    path, node = [column], column.parent
    while node is not None:
        if isinstance(node, exp.Select):
            keys = [unparen(key) for key in _group_keys(node.args["group"])] if node.args.get("group") else []
            if any(_same_key(step, keys) is not None for step in path):
                return True
        elif not isinstance(node, (exp.Subquery, exp.SetOperation)):
            path.append(node)
        node = node.parent
    return False


def _source_qualifier(column, select, rc):
    """The name that qualifies an unqualified column of ``select`` (its only source, else the one source whose columns
    have it: ``_source_output``, also an APPLY query); None when it is not clear. The name of a PIVOT / UNPIVOT
    source is the alias of its result (``_source_name``)."""
    sources = _select_sources(select)
    if len(sources) != 1:
        name = column.name.lower()
        found = []
        for source in sources:
            columns = _source_output(source, rc)
            if columns is not None and any(n.lower() == name for n, _, _ in columns):
                found.append(source)
        sources = found
    if len(sources) != 1:
        return None
    return _source_name(sources[0])


def _order_safe(expr, select, rc):
    """Oracle binds a name inside an ORDER BY expression to a select-list alias first: after T05 the select item
    ``MIN(STATE) AS STATE`` turns ``ORDER BY NLSSORT(MIN(STATE), ..)`` into MIN(MIN(STATE)) (ORA-00935). The columns
    inside a T05 MIN of an ORDER BY get their table qualifier, which never names an alias."""
    if not rc.oracle or not isinstance(select, exp.Select):
        return expr
    for agg in expr.find_all(exp.Min):
        if not agg.meta_get("tsql_t05"):
            continue
        for column in agg.find_all(exp.Column):
            if not column.table:
                qualifier = _source_qualifier(column, select, rc)
                if qualifier:
                    column.set("table", quoted_names(_ident(qualifier)))
    return expr


def _show_min(select, keys, rc, rolled=None):
    """T05: the select items, HAVING and ORDER BY of a select whose text keys were merged show MIN(key). An ORDER BY
    position or output name stays: T03 sorts the value of the changed item."""
    outer = (select, rc)
    for index, item in enumerate(list(select.expressions)):
        inner = item.this if isinstance(item, exp.Alias) else item
        new = _min_over_keys(inner, keys, rolled, outer)
        if new is inner:
            continue
        if isinstance(item, exp.Alias):
            item.set("this", new)
        else:
            select.expressions[index].replace(_named(new, item, rc))
    having = select.args.get("having")
    if having is not None:
        new = _min_over_keys(having.this, keys, rolled, outer)
        if new is not having.this:
            having.set("this", new)
    order = select.args.get("order")
    if order is not None:
        for ordered in order.expressions:
            if order_binding(ordered.this, select.expressions) is not SOURCE:
                continue
            new = _min_over_keys(ordered.this, keys, rolled, outer)
            if new is not ordered.this:
                ordered.set("this", _order_safe(new, select, rc))


SOURCE = "source"
AMBIGUOUS = "ambiguous"
UNLISTED = "unlisted"
ORDER_SOURCE_DETAIL = ("the ORDER BY expression %s, which is not in the select list of its DISTINCT, UNION, EXCEPT or "
                       "INTERSECT (SQL Server: Msg 145 or Msg 104)")
ORDER_UNLISTED_DETAIL = ("an ORDER BY position over a * whose columns are not known: a text or uniqueidentifier column "
                         "sorts differently on the target; name the columns instead of *")


def _listed_items(select, rc):
    out = []
    for item in select.expressions:
        out.extend((_mark_star(expand_star(item, select, rc, True), select, rc) or [None]) if is_star(item) else [item])
    return out


def _unlisted(ordered, rc):
    """R25 for an ORDER BY position behind a ``*`` whose columns are not known, when every table is typed (W19 names
    a table that is not): the position can be a text or a uniqueidentifier column."""
    if rc.typed and not rc.untyped_tables:
        rc.refuse("R25", node=ordered, detail=ORDER_UNLISTED_DETAIL)


def order_binding(expr, items):
    """What the ORDER BY value ``expr`` of a query with the select list ``items`` sorts, as SQL Server binds it: the
    index of the item of its position, else of the item that has the bare name as its output name (before a column
    of the FROM sources); AMBIGUOUS for a name of two different items (Msg 209); UNLISTED for a position behind a
    ``*`` whose columns are not known (None in ``items``); SOURCE for every other value, which reads the FROM
    sources."""
    if int_literal(expr):
        index = int(expr.name) - 1
        if any(item is None for item in items[:index + 1]):
            return UNLISTED
        return index if 0 <= index < len(items) else SOURCE
    if not isinstance(expr, exp.Column) or expr.table or is_star(expr):
        return SOURCE
    name = expr.name.lower()
    named = [i for i, item in enumerate(items) if item is not None and (_output_name(item) or "").lower() == name]
    if not named:
        return SOURCE
    values = [items[i].unalias() for i in named]
    return named[0] if all(_same(values[0], value) for value in values[1:]) else AMBIGUOUS


def _equal_item(expr, items):
    expr, values = unparen(expr), [unparen(item.unalias()) for item in items]
    return next((i for exact in (True, False) for i, value in enumerate(values) if _same(value, expr, exact)), None)


def _group_keys(group):
    return [item for item, _ in tsql_binding.group_items(group)]


def _t05_group(select, rc, on):
    keys = [(key, total) for key, total in tsql_binding.group_items(select.args["group"])
            if _kind(key) == "text" and not _constant(key)]
    if not keys:
        return
    if not on:
        _note_off(rc, "T05")
        return
    merged, rolled = [], {}
    for key, total in keys:
        mode = _mode([key], rc) or "ci"
        original = key.copy()
        folded = _fold(key, mode, rc)
        merged.append(original)
        if total:
            rolled[id(original)] = folded
        key.replace(folded)
    for grouping in list(select.find_all(exp.Grouping, exp.GroupingId)):
        if grouping.find_ancestor(exp.Select) is not select:
            continue
        for arg in list(grouping.expressions):
            if _same_key(unparen(arg), merged) is not None:
                arg.replace(_fold(unparen(arg), _mode([arg], rc) or "ci", rc))
    _show_min(select, merged, rc, rolled)
    rc.applied("T05")
    _record(rc)
    rc.warn("W03", rule="T05")


def _text_items(select):
    return [i for i in select.expressions if _kind(i.unalias()) == "text" and not _constant(i.unalias())]


def _shows_its_keys(select):
    """True when every key of a plain GROUP BY is a select item: no two groups show equal rows."""
    group = select.args.get("group")
    if group is None or group.args.get("all"):
        return False
    values = [unparen(item.unalias()) for item in select.expressions]
    return all(not total and _same_key(key, values) is not None for key, total in tsql_binding.group_items(group))


def _t05_distinct(select, rc, on, root):
    """DISTINCT of text: ``GROUP BY UPPER(RTRIM(x))`` with MIN(x) shown. A select item with a window function or a
    subquery cannot go into GROUP BY, and a grouped select has one already: the select (without DISTINCT, ORDER BY and
    TOP) becomes the derived table ``u_`` of a DISTINCT select of its output columns, which then merges the same way
    (SQL Server computes the groups and the window before DISTINCT). An aggregate without GROUP BY gives one row:
    nothing to merge. Returns the statement root."""
    distinct = select.args.get("distinct")
    items = select.expressions
    grouped = select.args.get("group") is not None
    if distinct.args.get("on") is not None or any(is_star(i) for i in items) \
            or (not grouped and any(map(own_aggregates, items))):
        return root
    text = _text_items(select)
    if not text:
        return root
    if not on:
        _note_off(rc, "T05")
        return root
    if grouped or any(i.find(exp.Window, exp.Query) is not None for i in items):
        inner = select.copy()
        for key in ("distinct", "order", "limit", "offset", "with_", "options"):
            inner.set(key, None)
        wrapped = _wrap_set_operation(select, inner, rc)
        if wrapped is None:
            return root
        wrapped.set("distinct", exp.Distinct())
        _order_refs(wrapped, select, rc)
        if isinstance(select.parent, exp.SetOperation):
            root = _swap(select, exp.Subquery(this=wrapped), root)
        else:
            root = _swap(select, wrapped, root)
        return _t05_distinct(wrapped, rc, on, root)
    keys, merged = [], []
    for item in items:
        expr = item.unalias()
        if _constant(expr):
            continue
        if any(item is t for t in text):
            keys.append(_fold(expr, _mode([expr], rc) or "ci", rc))
            merged.append(expr.copy())
        else:
            keys.append(expr.copy())
    select.set("distinct", None)
    select.set("group", exp.Group(expressions=keys))
    _show_min(select, merged, rc)
    rc.applied("T05")
    _record(rc)
    rc.warn("W03", rule="T05")
    return root


def _t05_stars(root, rc, on):
    """``*`` / ``t.*`` of a select that merges rows (``_merges_rows``) is expanded from the catalogue, the derived
    table, the CTE or the VALUES list it reads, when it covers a text column: then DISTINCT, UNION, EXCEPT,
    INTERSECT and IN fold its text columns as they fold a named column; also the query of a CROSS / OUTER APPLY. A
    table whose columns are unknown leaves the ``*`` as written (W19 names an untyped table); a table function (its
    columns are never known) and, when every table is typed, another source without known columns are refused (R25).
    """
    seen = {}
    for select in list(root.find_all(exp.Select)):
        if _shim(select) or not any(is_star(i) for i in select.expressions) or not _merges_rows(select):
            continue
        items, text = [], False
        for item in select.expressions:
            refs = _mark_star(expand_star(item, select, rc, True, seen), select, rc) if is_star(item) else None
            if refs is None:
                known = rc.typed and not rc.untyped_tables
                function = is_star(item) and _function_source(item, select) is not None
                if on and is_star(item) and (function or known):
                    rc.refuse("R25", node=item, detail=STAR_FUNCTION if function else STAR_UNKNOWN)
                    return
                items.append(item)
                continue
            items.extend(refs)
            text = text or any(ref.type is not None and ref.type.this in TEXT_TYPES for ref in refs)
        if not text:
            continue
        if not on:
            _note_off(rc, "T05")
            continue
        select.set("expressions", items)
        rc.applied("T05")


def _t05_lobs(root, rc):
    """Oracle: a text column that holds a CLOB is text (``clob_text``) in every branch of a set operation that merges
    rows, which Oracle does not do with a LOB. X09 gives the branches of a UNION ALL one type."""
    for setop in root.find_all(exp.SetOperation):
        if _shim(setop) or isinstance(_outside(setop), exp.SetOperation) or not merges_rows(setop):
            continue
        leaves = set_leaves(setop)
        if _column_kinds(leaves) is None:
            continue
        for items in zip(*(first_select(leaf).expressions for leaf in leaves)):
            if any(_lob_type(item.unalias(), rc) for item in items):
                for item in items:
                    _set_item(item, clob_text(item.unalias().copy(), rc), rc)
                rc.applied("T05")


def _outside(query):
    node = query.parent
    while isinstance(node, exp.Subquery) and not node.alias:
        node = node.parent
    return node


def _set_item(item, value, rc):
    if value == item.unalias():
        return
    if isinstance(item, exp.Alias):
        item.set("this", value)
    else:
        item.replace(_named(value, item, rc))


def _t05_partitions(root, rc, on):
    """A window PARTITION BY key of text partitions as SQL Server groups (case-insensitive, trailing blanks ignored:
    'Kuala Lumpur' and 'kuala lumpur ' are one partition): ``UPPER(RTRIM(x))``. W03."""
    for window in list(root.find_all(exp.Window)):
        if _shim(window):
            continue
        keys = [k for k in window.args.get("partition_by") or () if _kind(k) == "text" and not _constant(k)]
        if not keys:
            continue
        if not on:
            _note_off(rc, "T05")
            continue
        for key in keys:
            key.replace(_fold(key, _mode([key], rc) or "ci", rc))
        rc.applied("T05")
        _record(rc)
        rc.warn("W03", rule="T05")


def _union_leaves(node, top=True):
    """The branches of the UNION tree ``node`` from left to right (a UNION with ORDER BY, OFFSET or FETCH below the
    top is one branch), with an explicit stack (a chain of 1,000 branches)."""
    leaves, stack = [], [(node, top)]
    while stack:
        current, first = stack.pop()
        if isinstance(current, exp.Union) and (first or not _has_modifiers(current)):
            stack.append((current.expression, False))
            stack.append((current.this, False))
        else:
            leaves.append(current)
    return leaves


def _column_kinds(leaves):
    """Per output column, the merged text kind over the set-operation branches; None with SELECT * or a branch of
    another width."""
    selects = [first_select(leaf) for leaf in leaves]
    if any(s is None or any(is_star(i) for i in s.expressions) for s in selects):
        return None
    width = len(selects[0].expressions)
    if any(len(s.expressions) != width for s in selects):
        return None
    return [_merge_kinds([_kind(s.expressions[i].unalias()) for s in selects]) for i in range(width)]


def _column_marks(leaves, kinds, rc):
    """Per output column of a set operation, the collation kind that its branches give it (``_resolved_collation``: SQL
    Server gives the explicit collation of one branch to the whole column); "default" for a column that is not text."""
    selects = [first_select(leaf) for leaf in leaves]
    return [_resolved_collation([s.expressions[index].unalias() for s in selects], rc) if kind == "text" else "default"
            for index, kind in enumerate(kinds)]


def _carry_mark(ref, mark):
    """Give the column ``ref`` of a T05 wrapper the collation kind of the column it reads, so that every later fold of
    it (the GROUP BY of the wrapper, T02, T03) keeps the case rule of the user's COLLATE."""
    if mark != "default":
        ref.meta["tsql_collate"] = mark
    return ref


def used_names(query):
    """The lower-case names that a private name of an item of ``query`` cannot have: the output names of its first
    select, and the columns of its ORDER BY, which reads an output name before a column of the FROM sources."""
    select, order = first_select(query), query.args.get("order")
    return {(_output_name(item) or "").lower() for item in (select.expressions if select is not None else ())} | {
        column.name.lower() for column in (order.find_all(exp.Column) if order is not None else ())}


def private_name(prefix, index, used):
    """``<prefix><n>_`` for the item at ``index``, with more ``_`` while it is one of ``used`` (``used_names``)."""
    name = "%s%d_" % (prefix, index + 1)
    while name in used:
        name += "_"
    return name


def _wrap_set_operation(setop, inner, rc):
    """``SELECT u_.c1 AS c1, .. FROM (inner) u_`` with the ORDER BY / OFFSET / FETCH / WITH of ``setop`` moved to it.
    An output column of the first branch without a name, or with the name of an earlier column, gets the name
    ``c<n>_`` inside ``inner`` (as Q05: ``private_name``), so that the wrapper can read it; the wrapper shows it without
    an alias (unnamed) or with its first-branch name (duplicate). None with SELECT *."""
    first = first_select(setop)
    inner_first = first_select(inner)
    if first is None or inner_first is None or any(is_star(i) for i in first.expressions) \
            or len(first.expressions) != len(inner_first.expressions):
        return None
    names = [_output_name(i) for i in first.expressions]
    seen, inner_names, used = set(), [], used_names(inner)
    for index, (item, name) in enumerate(zip(list(inner_first.expressions), names)):
        if name is None or name.lower() in seen:
            inner_name = private_name("c", index, used)
            item.replace(exp.Alias(this=item.unalias().copy(), alias=_ident(inner_name)))
        else:
            inner_name = name
        inner_names.append(inner_name)
        if name is not None:
            seen.add(name.lower())
    projections = []
    for item, name, inner_name in zip(first.expressions, names, inner_names):
        ref = _carry_mark(quoted_names(_ref(inner_name, WRAPPER_ALIAS, _type_copy(item.unalias()), late=True)),
                          _collate_mark(item.unalias()) or "default")
        projections.append(_named(ref, item, rc))
    outer = exp.Select(expressions=projections)
    outer.set("from_", exp.From(this=exp.Subquery(this=inner, alias=exp.TableAlias(this=_ident(WRAPPER_ALIAS)))))
    for key in OUTER_MODIFIERS:
        value = setop.args.get(key)
        if value is not None:
            outer.set(key, value.copy())
    return outer


def bound_item(ordered, items, rc):
    """``order_binding`` of the ORDER BY item ``ordered``, with R49 for a name of two different items (Msg 209)."""
    index = order_binding(ordered.this, items)
    if index is AMBIGUOUS:
        rc.refuse("R49", node=ordered, message=REFUSAL_VARIANTS["R49_ambiguous"].format(column=ordered.this.name))
    return index


def _order_refs(outer, query, rc):
    """The ORDER BY items of ``outer``, the wrapper of ``query`` (``_wrap_set_operation``), read its columns: a
    position, an output name of ``query`` or an expression of its select list is the column ``u_.name`` of that item;
    another expression has no source outside the wrapper and is refused (R25), as SQL Server refuses it."""
    order = outer.args.get("order")
    if order is None:
        return
    items = first_select(query).expressions
    for ordered in order.expressions:
        index = bound_item(ordered, items, rc)
        if index is AMBIGUOUS:
            continue
        if index is SOURCE:
            index = _equal_item(ordered.this, items)
        if index is None:
            rc.refuse("R25", node=ordered, detail=ORDER_SOURCE_DETAIL % ordered.this.sql(dialect="tsql")[:80])
            continue
        ordered.set("this", outer.expressions[index].unalias().copy())


def _t05_unions(root, rc, on):
    for union in reversed(list(root.find_all(exp.Union))):
        if (union is not root and union.parent is None) or not union.args.get("distinct") or _shim(union):
            continue
        parent = union.parent
        if isinstance(parent, exp.Union) and parent.args.get("distinct") and not _has_modifiers(union):
            continue  # the enclosing UNION dedupes these rows
        if isinstance(parent, exp.Subquery) and isinstance(parent.parent, (exp.In, exp.Exists)):
            continue  # duplicates do not matter in IN / EXISTS
        leaves = _union_leaves(union)
        kinds = _column_kinds(leaves)
        if kinds is None or "text" not in kinds:
            continue
        if not on:
            _note_off(rc, "T05")
            continue
        inner = None
        for leaf in leaves:
            part = leaf.copy()
            if inner is not None and isinstance(part, exp.SetOperation):
                part = exp.Subquery(this=part)
            inner = part if inner is None else exp.Union(this=inner, expression=part, distinct=False)
        outer = _wrap_set_operation(union, inner, rc)
        if outer is None:
            continue
        keys, merged = [], []
        for item, kind, mark in zip(outer.expressions, kinds, _column_marks(leaves, kinds, rc)):
            ref = _carry_mark(item.unalias(), mark)
            if kind == "text":
                keys.append(_fold(ref, _mode([ref], rc) or "ci", rc))
                merged.append(ref.copy())
            else:
                keys.append(ref.copy())
        outer.set("group", exp.Group(expressions=keys))
        _order_refs(outer, union, rc)
        _show_min(outer, merged, rc)
        if isinstance(parent, exp.SetOperation):
            outer = exp.Subquery(this=outer)
        root = _swap(union, outer, root)
        rc.applied("T05")
        _record(rc)
        rc.warn("W03", rule="T05")
    return root


def _in_tree(node, root):
    """True while ``node`` is still reachable from ``root`` (an earlier rewrite may have replaced an ancestor)."""
    while node is not root:
        parent = node.parent
        if parent is None:
            return False
        value = parent.args.get(node.arg_key)
        if value is not node and not (isinstance(value, list) and any(v is node for v in value)):
            return False
        node = parent
    return True


def _fold_positions(query, positions, rc):
    """Fold the projections at ``positions`` ({index: T02 mode}) of every branch of ``query`` in place."""
    for leaf in set_leaves(query):
        select = first_select(leaf)
        if select is None or any(is_star(i) for i in select.expressions):
            continue
        for index, mode in positions.items():
            if index < len(select.expressions):
                item = select.expressions[index]
                if isinstance(item, exp.Alias):
                    item.set("this", _fold(item.this, mode, rc))
                else:
                    item.replace(_fold(item, mode, rc))


def _membership_only(setop):
    """True for a set operation whose rows only feed ``x IN (..)`` or ``x = ANY (..)``: T02 folds every branch
    there (``_fold_projection``)."""
    parent = setop.parent
    if isinstance(parent, exp.Subquery):
        parent = parent.parent
    return isinstance(parent, (exp.In, exp.Any, exp.All))


def _type_nulls(setop, rc):
    """A bare NULL of a branch gets the type of its column in the other branches (``CAST(NULL AS int)``): the wrapper
    reads the left branches as a derived table, where a NULL without a type is text on both targets."""
    selects = [first_select(leaf) for leaf in set_leaves(setop)]
    for index in range(len(selects[0].expressions)):
        items = [select.expressions[index] for select in selects]
        nulls = [item for item in items if isinstance(unparen(item.unalias()), exp.Null)]
        dtype = _precedence_type([item.unalias() for item in items], True) if nulls else None
        if dtype is None or dtype.this in TEXT_TYPES:
            continue
        for item in nulls:
            item.unalias().replace(typed_null(rc, dtype.sql(dialect="tsql")))


def _t05_except_intersect(root, rc, on):
    """EXCEPT / INTERSECT with text columns compare the rows as SQL Server does (case-insensitive, trailing blanks
    ignored): ``SELECT MIN(u_.a) AS a, u_.n AS n FROM (<left>) u_ WHERE EXISTS (SELECT UPPER(RTRIM(u_.a)), u_.n
    EXCEPT|INTERSECT <right with its text projections folded>) GROUP BY UPPER(RTRIM(u_.a)), u_.n`` (Oracle: FROM DUAL
    and MINUS). The EXCEPT / INTERSECT inside EXISTS keeps the NULL semantics of the set operation; the GROUP BY
    removes the duplicates as the set operation does and MIN shows one member of a merged group (T05)."""
    for setop in reversed(list(root.find_all(exp.Except, exp.Intersect))):
        if not _in_tree(setop, root) or _shim(setop) or _membership_only(setop):
            continue
        leaves = set_leaves(setop.this) + set_leaves(setop.expression)
        kinds = _column_kinds(leaves)
        if kinds is None or "text" not in kinds:
            continue
        if not on:
            _note_off(rc, "T05")
            continue
        marks = _column_marks(leaves, kinds, rc)
        modes = [_mode([_carry_mark(exp.Column(this=_ident("m_")), mark)], rc) or "ci" for mark in marks]
        _type_nulls(setop, rc)
        parent = setop.parent
        right = setop.expression.copy()
        _fold_positions(right, {i: modes[i] for i, k in enumerate(kinds) if k == "text"}, rc)
        outer = _wrap_set_operation(setop, setop.this.copy(), rc)
        if outer is None:
            continue
        refs = [_carry_mark(item.unalias(), mark) for item, mark in zip(outer.expressions, marks)]
        keys = [_fold(ref, mode, rc) if kind == "text" else ref.copy() for ref, kind, mode in zip(refs, kinds, modes)]
        probe = exp.Select(expressions=[key.copy() for key in keys])
        if rc.oracle:
            probe.set("from_", _dual())
        check = type(setop)(this=probe, expression=right, distinct=True)
        if rc.oracle and isinstance(check, exp.Except):
            check.meta["tsql_minus"] = True
        outer.set("where", exp.Where(this=exp.Exists(this=check)))
        outer.set("group", exp.Group(expressions=keys))
        _order_refs(outer, setop, rc)
        _show_min(outer, [ref.copy() for ref, kind in zip(refs, kinds) if kind == "text"], rc)
        if isinstance(parent, exp.SetOperation):
            outer = exp.Subquery(this=outer)
        root = _swap(setop, outer, root)
        rc.applied("T05")
        _record(rc)
        rc.warn("W03", rule="T05")
    return root


def t05_merged_groups(root, rc):
    """T05 (with T02): GROUP BY, DISTINCT and UNION keys of text become ``UPPER(RTRIM(x))`` (SQL Server merges
    'Kuala Lumpur' and 'kuala lumpur ') and the merged group shows ``MIN(x)``; a UNION becomes a GROUP BY over UNION
    ALL; an EXCEPT / INTERSECT a GROUP BY with an EXISTS test (``_t05_except_intersect``). ``*`` of such a select is
    expanded first (``_t05_stars``); window PARTITION BY keys of text are folded last (``_t05_partitions``). W03. With
    the switch off: W02. A key without a T-SQL type is refused first. A select is
    tested for being still in the tree (``_in_tree``) only after a GROUP BY or DISTINCT rewrite of this loop: before
    it, every select of the list is in the tree, and the walk up from each branch of a chain of n branches is n * n
    steps."""
    if not rc.enabled("T02"):
        return None
    _guard_merged_keys(root, rc)
    on = _rules_on(rc)
    _t05_stars(root, rc, on)
    if rc.oracle:
        _t05_lobs(root, rc)
    root = _t05_unions(root, rc, on)
    root = _t05_except_intersect(root, rc, on)
    # deepest select first: a DISTINCT select with a window or subquery item becomes the derived table of a wrapper
    # (``_t05_distinct``) as a copy, so every select nested in it (an IN / EXISTS / scalar subquery, a derived table,
    # a CTE body, the Q02 count body) is merged before the copy is made
    moved = False
    for select in reversed(list(root.find_all(exp.Select))):
        if _shim(select) or (moved and not _in_tree(select, root)):
            continue
        grouped, distinct = select.args.get("group") is not None, select.args.get("distinct") is not None
        moved = moved or grouped or distinct
        if grouped:
            if distinct and on and _shows_its_keys(select) and _text_items(select):
                select.set("distinct", None)
                rc.applied("T05")
            _t05_group(select, rc, on)
        if select.args.get("distinct") is not None:
            root = _t05_distinct(select, rc, on, root)
    _t05_partitions(root, rc, on)
    return root


OUTER_MODIFIERS = ("order", "limit", "offset", "with_", "options")


def t03_outer_order(root, rc):
    """T03: the ORDER BY, OFFSET and FETCH after a query in parentheses (``(SELECT ..) ORDER BY 1``) go to that query,
    or to a wrapper of it (``SELECT u_.a AS a, .. FROM (..) u_ ORDER BY ..``) when it has its own TOP, ORDER BY, OFFSET
    or WITH, so that every later rule sees the ORDER BY of a SELECT or of a set operation."""
    for outer in reversed(list(root.find_all(exp.Subquery))):
        query = unwrap_query(outer)
        if outer.args.get("order") is None or outer.args.get("joins") or not isinstance(query, exp.Query) \
                or isinstance(query, exp.Subquery) or _shim(outer):
            continue
        if any(query.args.get(key) is not None for key in OUTER_MODIFIERS):
            first = first_select(query)
            items = _listed_items(first, rc)
            if any(item is None for item in items):
                _unlisted(outer, rc)
                continue
            first.set("expressions", items)
            new = _wrap_set_operation(outer, query.copy(), rc)
            _order_refs(new, outer, rc)
        else:
            new = query.pop()
            for key in OUTER_MODIFIERS:
                value = outer.args.get(key)
                if value is not None:
                    new.set(key, value)
        root = _swap(outer, new, root)
        rc.applied("T03")
    return root


def _has_null_pair(setop):
    typed = set_operation_types(setop)
    return typed.rows is not None and any(null_pairs(typed, index) for index in range(len(typed.types)))


def t03_set_operation_order(root, rc):
    """T03: a set operation whose ORDER BY sorts a text column is wrapped (``SELECT u_.a AS a, .. FROM (..) u_ ORDER
    BY ..``): the sort key of a set operation cannot be an expression, and it has the collation of every branch. So is
    one on Oracle that begins with two untyped NULL of a number or date column (ORA-00904 for the sort name). The
    ``*`` of its branches is written out first (``_expand_set_stars``). A sorted column without a T-SQL type is
    refused."""
    for setop in reversed(list(root.find_all(exp.SetOperation))):
        if (setop is not root and setop.parent is None) or setop.args.get("order") is None or _shim(setop):
            continue
        _expand_set_stars(setop, rc)
        for column in setop.find_all(exp.Column) if rc.data.get(SOURCE_COLLATION) else ():
            _mark_source(column, tsql_binding.binding_of(column, rc), rc)
        kinds = _column_kinds(_union_leaves(setop) if isinstance(setop, exp.Union) else [setop])
        first = first_select(setop)
        if kinds is None or first is None:
            continue
        bound = [order_binding(ordered.this, first.expressions) for ordered in setop.args["order"].expressions]
        sorted_columns = [i for i in bound if isinstance(i, int)]
        columns = _set_columns(setop)
        for index in sorted_columns if columns else ():
            _guard_untyped(columns[index], rc)
        texts = any(kinds[i] == "text" for i in sorted_columns)
        if texts and _mode([], rc) is None:
            _note_off(rc, "T03")
            texts = False
        if not texts and not (rc.oracle and _has_null_pair(setop)):
            continue
        inner = setop.copy()
        for key in OUTER_MODIFIERS:
            inner.set(key, None)
        outer = _wrap_set_operation(setop, inner, rc)
        if outer is None:
            continue
        leaves = set_leaves(setop)
        even = _column_kinds(leaves) is not None
        wanted = [kind if even and i in sorted_columns else None for i, kind in enumerate(kinds)]
        for item, kind, mark in zip(outer.expressions, kinds, _column_marks(leaves, wanted, rc)):
            if kind == "text" and tsql_type(item.unalias()) is None:
                set_type(item.unalias(), "nvarchar(4000)")
            _carry_mark(item.unalias(), mark)
        _order_refs(outer, setop, rc)
        if isinstance(setop.parent, exp.SetOperation):
            outer = exp.Subquery(this=outer)
        root = _swap(setop, outer, root)
        rc.applied("T03")
    return root


def _order_target(ordered, rc):
    """The expression that an ORDER BY item sorts: a position (also of a column that a ``*`` shows) or an output name
    of a plain select resolves to the select item; None when it cannot carry a function (a DISTINCT select)."""
    expr = ordered.this
    order = ordered.parent
    select = order.parent if isinstance(order, exp.Order) else None
    if not isinstance(select, exp.Select) or select.args.get("order") is not order:
        return expr
    if select.args.get("distinct") is not None:
        return None
    items = _order_list(expr, select, rc)
    index = order_binding(expr, items)
    if index is SOURCE:
        return expr
    if index is UNLISTED:
        _unlisted(ordered, rc)
    if not isinstance(index, int):
        return None  # two outputs carry the name: SQL Server Msg 209 (the B1 check refuses it, R49)
    if isinstance(items[index], exp.Column) and not int_literal(expr) and len(_select_sources(select)) < 2:
        return expr
    return items[index].unalias()


def _order_list(expr, select, rc):
    items = select.expressions
    if not any(is_star(i) for i in items):
        return items
    if int_literal(expr) or (isinstance(expr, exp.Column) and not expr.table and len(_select_sources(select)) > 1):
        return _listed_items(select, rc)
    return [None if is_star(i) else i for i in items]


def _sort_key(expr, mode, rc):
    """The sort key of a text value: trailing blanks removed (SQL Server ignores them: 'Paid ' sorts with 'PAID',
    query t09_order_nulls), then Oracle ``NLSSORT(.., 'NLS_SORT=UCA0700_DUCET_CI_VN')`` / PostgreSQL ``LOWER(..)
    COLLATE "und-x-icu"`` (``LOWER(..)`` without ICU); a case-sensitive key ``NLSSORT(.., 'NLS_SORT=BINARY')`` /
    ``.. COLLATE "C"``."""
    trimmed = _rtrim(_strip_folds(expr, False).copy(), rc)
    if rc.oracle:
        collation = "NLS_SORT=UCA0700_DUCET_CI_VN" if mode == "ci" else "NLS_SORT=BINARY"
        return _func("NLSSORT", trimmed, exp.Literal.string(collation))
    return _collated(trimmed if mode == "cs" else exp.Lower(this=trimmed), mode, rc)


def _collated(node, mode, rc):
    """PostgreSQL: ``node`` with the collation of its sort key: "C" (*_BIN) or und-x-icu (W25 without it)."""
    if mode != "cs" and not _icu(rc):
        return node
    new = exp.Collate(this=node, expression=_ident("C" if mode == "cs" else "und-x-icu", quoted=True))
    new.meta["tsql_shim"] = True
    return new


def _icu(rc):
    """True when the PostgreSQL database has the ICU collation of the T03 key; else W25 (the order of accented letters
    and punctuation then differs from SQL Server, with no other sign)."""
    if "und-x-icu" in (rc.options.icu_collations or ()):
        return True
    rc.warn("W25", rule="T03", text=WARNING_VARIANTS["W25_order"])
    return False


def t03_order(node, rc):
    """T03: ORDER BY (also window ORDER BY, TOP n ORDER BY, WITHIN GROUP ORDER BY) on text sorts as SQL Server
    (case-insensitive, accent-sensitive, linguistic): Oracle ``NLSSORT(x, 'NLS_SORT=UCA0700_DUCET_CI_VN')``,
    PostgreSQL ``LOWER(x) COLLATE "und-x-icu"`` (``LOWER(x)`` without ICU). A case-sensitive key (T06):
    ``NLSSORT(x, 'NLS_SORT=BINARY')`` / ``x COLLATE "C"``. The COLLATE of the ORDER BY item wins over the collation of
    the select item that it names. W03. An ORDER BY value without a T-SQL type is refused."""
    if _shim(node):
        return None
    target = _order_target(node, rc)
    _guard_untyped([target], rc)
    key = node.this if node.this.meta_get("tsql_collate") else target
    if target is None or _kind(target) != "text" or str_literal(target) or _linguistic_order([key], rc):
        return None
    mode = _fold_mode([key], rc, "T03")
    if mode is None:
        return None
    order = node.parent
    select = order.parent if isinstance(order, exp.Order) else None
    node.set("this", _sort_key(_order_safe(target.copy(), select, rc), mode, rc))
    rc.applied("T03" if mode == "ci" else "T06")
    rc.warn("W03", rule="T03")
    return None


UUID_ORDER_DETAIL = ("%s of a uniqueidentifier: SQL Server orders uniqueidentifier values by their last group first "
                     "(bytes 10 to 15, then 8-9, 6-7, 4-5 and 0-3), Oracle by the text and PostgreSQL by the bytes in "
                     "order, so the order, the TOP rows, the range and MIN / MAX would differ; ORDER BY NEWID() alone "
                     "is kept (uniqueidentifier order is not translated)")
UUID_RANGES = (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between)
UUID_ORDER_NODES = (exp.Ordered, exp.Min, exp.Max, exp.Greatest, exp.Least) + UUID_RANGES
UUID_MADE_MARKS = ("tsql_made", "tsql_shim", "tsql_rule_made")


def _uuid_typed(node):
    while isinstance(node, (exp.Paren, exp.Distinct)):
        node = node.this if isinstance(node, exp.Paren) else (node.expressions[0] if len(node.expressions) == 1
                                                              else None)
    if isinstance(node, exp.Uuid):
        return True
    dtype = tsql_type(node) if node is not None else None
    return dtype is not None and dtype.this == T.UUID


def _uuid_order_target(ordered, rc):
    """The value that an ORDER BY item of a select or of a set operation sorts: a position or an output name resolves
    to the select item (of the left-most select of a set operation), else the item itself."""
    expr = ordered.this
    order = ordered.parent
    query = order.parent if isinstance(order, exp.Order) else None
    if not isinstance(query, (exp.Select, exp.SetOperation)) or query.args.get("order") is not order:
        return expr
    select = first_select(query)
    items = _order_list(expr, select, rc) if select is not None else []
    index = order_binding(expr, items)
    return items[index].unalias() if isinstance(index, int) else expr


def t03_uuid_order(node, rc):
    """An ORDER
    BY (also of a window, a TOP, a set operation and WITHIN GROUP), a range comparison (``<``, ``<=``, ``>``, ``>=``,
    BETWEEN, also with ANY and ALL), MIN, MAX, GREATEST or LEAST of a uniqueidentifier value of the user is refused
    (R25). SQL Server compares two uniqueidentifier values from their last group (rows 00000000-..-000000000001 and
    10000000-..-000000000000: TOP 1 .. ORDER BY gave the second on SQL Server, the first on both targets; MIN gave the
    second on SQL Server, the first on Oracle). ORDER BY NEWID() alone, the random-order idiom, is kept (Oracle
    DBMS_RANDOM.VALUE, PostgreSQL GEN_RANDOM_UUID()); equality, IN, GROUP BY, DISTINCT and PARTITION BY are not orders.
    A node that a rule made is not read; the text rules switch does not apply here."""
    if node.meta_get("nid") is None or any(node.meta_get(mark) for mark in UUID_MADE_MARKS):
        return None
    if isinstance(node, exp.Ordered):
        target = node.this
        while isinstance(target, exp.Paren):
            target = target.this
        if isinstance(target, exp.Uuid):
            return None
        values, what = [node.this, _uuid_order_target(node, rc)], "ORDER BY"
    elif isinstance(node, (exp.Min, exp.Max)):
        values, what = [node.this], node.key.upper()
    elif isinstance(node, (exp.Greatest, exp.Least)):
        values, what = [node.this] + list(node.expressions), node.key.upper()
    elif isinstance(node, exp.Between):
        values, what = [node.this, node.args.get("low"), node.args.get("high")], "BETWEEN"
    else:
        other = node.expression.this if isinstance(node.expression, (exp.Any, exp.All)) else node.expression
        values, what = [node.this, other], "a range comparison"
    if any(_uuid_typed(value) for value in values if value is not None):
        rc.refuse("R25", node=node, detail=UUID_ORDER_DETAIL % what)
    return None


# -- T04 MIN / MAX of text -----------------------------------------------------------------------------------------

MIN_MAX_PG = {
    "min": '(array_agg(p__x ORDER BY p__k, p__x COLLATE "C") FILTER (WHERE p__x IS NOT NULL))[1]',
    "max": '(array_agg(p__x ORDER BY p__k DESC, p__x COLLATE "C") FILTER (WHERE p__x IS NOT NULL))[1]',
}


def t04_min_max(node, rc):
    """T04: MIN / MAX of text compare as SQL Server compares them (case-insensitive, trailing blanks ignored, the T03
    linguistic order); among the values that compare equal the binary-smallest one shows (query g18_max_text_ci:
    'ZULKIFLI ENTERPRISE' / 'Zulkifli Enterprise '). Oracle: ``MIN(x) KEEP (DENSE_RANK FIRST ORDER BY <T03 key of
    x> NULLS LAST)``, MAX ``MIN(x) KEEP (DENSE_RANK LAST ORDER BY <key> NULLS FIRST)`` (W25). PostgreSQL:
    ``(array_agg(x ORDER BY <T03 key of x> [DESC], x COLLATE "C") FILTER (WHERE x IS NOT NULL))[1]``; in a window
    (no ORDER BY inside a window aggregate) ``MIN(x COLLATE "en-US-x-icu")``, and without that collation W25 (the
    window keeps the binary order); an Oracle window with ORDER BY or a frame (KEEP takes only PARTITION BY) keeps
    the binary order with W25. Under a *_BIN / *_BIN2 collation PostgreSQL takes ``MIN(x COLLATE "C")``, also in a
    window (the default collation of the database can be linguistic); Oracle compares in binary order. A value without
    a T-SQL type is refused."""
    if _shim(node) or node.meta_get("tsql_t05") or node.args.get("expressions"):
        return None
    value = node.this
    if isinstance(value, exp.Distinct):
        value = value.expressions[0] if len(value.expressions) == 1 else None
    _guard_untyped([value], rc)
    if value is None or _kind(value) != "text" or _linguistic_order([value], rc):
        return None
    value = clob_text(value, rc)
    mode = _fold_mode([value], rc, "T04")
    if mode is None:
        return None
    if mode == "cs":
        if rc.oracle:
            node.set("this", value)
            return None
        new = node.copy()
        new.set("this", _collated(value.copy(), mode, rc))
        new.meta["tsql_t05"] = True
        return set_type(new, _type_copy(value, "nvarchar(4000)"))
    is_min = isinstance(node, exp.Min)
    windowed = isinstance(node.parent, exp.Window) and node.arg_key == "this"
    if rc.oracle:
        if windowed and (node.parent.args.get("order") is not None or node.parent.args.get("spec") is not None):
            rc.warn("W25", rule="T04", text=WARNING_VARIANTS["W25_ordered_window"])
            return None
        sort = exp.Ordered(this=_sort_key(value.copy(), "ci", rc), nulls_first=not is_min)
        sort.meta["tsql_shim"] = True
        shown = exp.Min(this=value.copy())
        shown.meta["tsql_t05"] = True
        new = exp.Window(this=shown, order=exp.Order(expressions=[sort]), alias=_ident("DENSE_RANK"), over="KEEP",
                         first=is_min)
        rc.warn("W25", rule="T04")
    elif windowed:
        if "en-US-x-icu" not in (rc.options.icu_collations or ()):
            rc.warn("W25", rule="T04", text=WARNING_VARIANTS["W25_window"])
            return None
        new = node.copy()
        new.set("this", exp.Collate(this=value.copy(), expression=_ident("en-US-x-icu", quoted=True)))
        new.meta["tsql_t05"] = True
    else:
        new = _template(MIN_MAX_PG["min" if is_min else "max"], rc, p__x=value, p__k=_sort_key(value, "ci", rc))
    return set_type(new, _type_copy(value, "nvarchar(4000)"))


# -- T02 comparisons -----------------------------------------------------------------------------------------------


def _quantified_query(node):
    """The query of ``ANY (subquery)`` / ``ALL (subquery)``, else None."""
    if isinstance(node, (exp.Any, exp.All)):
        inner = node.this
        if isinstance(inner, exp.Subquery):
            inner = inner.this
        return inner if isinstance(inner, exp.Query) else None
    return None


def _projection_kind(query):
    kinds = []
    for leaf in set_leaves(query):
        select = first_select(leaf)
        if select is None or not select.expressions or is_star(select.expressions[0]):
            return "unknown"
        kinds.append(_kind(select.expressions[0].unalias()))
    return _merge_kinds(kinds)


def _fold_projection(query, mode, rc, order=False):
    """Fold the (single) projection of every branch of a subquery in place: all branches of a UNION, EXCEPT or
    INTERSECT, so that the set operation itself compares the folded values (``x IN (SELECT a FROM t EXCEPT SELECT b
    FROM u)``: SQL Server removes 'x1' when u holds 'X1')."""
    for leaf in set_leaves(query):
        select = first_select(leaf)
        if select is None or not select.expressions or is_star(select.expressions[0]):
            continue
        item = select.expressions[0]
        if isinstance(item, exp.Alias):
            item.set("this", _fold(item.this, mode, rc, order))
        else:
            item.replace(_fold(item, mode, rc, order))


def _text_operands(kinds):
    """True when a comparison of these operand kinds compares text (a string literal on one side is enough)."""
    kinds = [k for k in kinds if k != "null"]
    return bool(kinds) and "text" in kinds and "other" not in kinds


def _unknown_operands(nodes, kinds):
    return all(k == "unknown" for k in kinds) and not any(isinstance(n, exp.Literal) for n in nodes)


DATE_TIMES = (T.DATE, T.DATETIME, T.DATETIME2, T.SMALLDATETIME)
NUMBER_LIKE = re.compile(r"[+-]?\$?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
DATE_LIKE = re.compile(r"\d[\d\s,:/.\-]*(?:T[\d:.]+)?(?:\s*[AaPp][Mm])?")
MONTH_NAME = re.compile(r"(?i)\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
                        r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?")


def _typeless_literal(node):
    """True for a string literal that reads as a date or a number (``'2024-03-02'``, ``'20240302'``, ``'Mar 2
    2024'``, ``'10:30 PM'``, ``'5'``). Compared with an operand of unknown type it is no evidence of a text
    comparison: the operand can be a date or a number (a recursive CTE column, a column of an untyped table), and
    UPPER(RTRIM()) would turn a date comparison into a text comparison."""
    text = literal_text(node)
    stripped = (text or "").strip()
    if not any(c.isdigit() for c in stripped):
        return False
    if NUMBER_LIKE.fullmatch(stripped):
        return True
    return bool(DATE_LIKE.fullmatch(MONTH_NAME.sub(" ", stripped, count=1).strip()))


def _literal_only_evidence(nodes, kinds):
    """True when the only evidence of text is a date-like or number-like string literal and the other operands
    have no known type (see ``_typeless_literal``)."""
    known = [n for n, k in zip(nodes, kinds) if k not in ("unknown", "null")]
    return bool(known) and "unknown" in kinds and all(str_literal(n) and _typeless_literal(n) for n in known)


def _untyped_text(node, nodes, kinds, rc):
    """The comparison is text only by a date-like or number-like literal: Read leaves it as written, Write refuses
    it (R19). Returns True when the caller must stop."""
    if not _literal_only_evidence(nodes, kinds):
        return False
    if rc.write:
        rc.refuse("R19", node=node)
    return True


def _index_context(node):
    anchor = node.find_ancestor(exp.Where, exp.Join, exp.Having, exp.Select, exp.Case, exp.If, exp.Window,
                                exp.Filter, exp.Update, exp.Merge)
    return isinstance(anchor, exp.Join) or (isinstance(anchor, exp.Where)
                                             and not isinstance(anchor.parent, exp.Filter))


def _like_literal(text):
    return re.sub(r"([%_\\])", r"\\\1", text)


def _index_form(column, literal, mode, rc):
    """``(col LIKE 'pai%' OR .. ) AND UPPER(RTRIM(col)) = 'PAID'``: the prefix filter keeps an index range scan.
    The caller uses it only for a catalogue column in a WHERE or ON
    (an index exists only on a base table), else the plain fold."""
    trimmed = literal_text(literal).rstrip(" ")
    prefix = trimmed[:3]
    if not trimmed or not trimmed.isascii():
        return None
    variants = [""]
    for char in prefix:
        options = [char.lower(), char.upper()] if mode == "ci" and char.lower() != char.upper() else [char]
        variants = [v + _like_literal(o) for v in variants for o in options]
    likes = []
    for variant in variants:
        like = exp.Like(this=column.copy(), expression=exp.Literal.string(variant + "%"))
        if "\\" in variant:
            like = exp.Escape(this=like, expression=exp.Literal.string("\\"))
        likes.append(like)
    prefilter = likes[0]
    for like in likes[1:]:
        prefilter = exp.Or(this=prefilter, expression=like)
    if len(likes) > 1:
        prefilter = exp.Paren(this=prefilter)
    check = exp.EQ(this=_fold(column, mode, rc), expression=_fold(literal, mode, rc))
    return set_type(exp.Paren(this=exp.And(this=prefilter, expression=check)), "bit")


def _compare(node, rc):
    a, b = node.this, node.expression
    qa, qb = _quantified_query(a), _quantified_query(b)
    kinds = [_projection_kind(qa) if qa is not None else _kind(a), _projection_kind(qb) if qb is not None
             else _kind(b)]
    if not _text_operands(kinds):
        if rc.write and _unknown_operands([a, b], kinds) and qa is None and qb is None:
            rc.refuse("R19", node=node)
        return None
    if qa is None and qb is None and _untyped_text(node, [a, b], kinds, rc):
        return None
    values = [qa if qa is not None else a, qb if qb is not None else b]
    if isinstance(node, (exp.GT, exp.GTE, exp.LT, exp.LTE)) and _linguistic_order(values, rc):
        return None
    mode = _fold_mode(values, rc)
    if mode is None:
        return None
    if str_literal(a) and str_literal(b) and isinstance(node, (exp.EQ, exp.NEQ)):
        ta, tb = literal_text(a), literal_text(b)
        if ta.isascii() and tb.isascii():
            equal = _fold_text(ta, mode) == _fold_text(tb, mode)
            truth = equal if isinstance(node, exp.EQ) else not equal
            _record(rc)
            return set_type(exp.EQ(this=exp.Literal.number(1), expression=exp.Literal.number(1 if truth else 0)),
                            "bit")
    # an all-blank literal on Oracle folds to ' ' and meets the blank guard of the other side, so ``col = ''`` keeps
    # the all-blank values and stays UNKNOWN for a NULL col (also under NOT: the SCHEMAS-24 form RTRIM(col) IS NULL
    # AND col IS NOT NULL made NOT (col = '') true for a NULL)
    column, literal = (a, b) if str_literal(b) and not str_literal(a) else (b, a) if str_literal(a) else (None, None)
    if isinstance(node, exp.EQ) and isinstance(column, exp.Column) and rc.column(column) is not None \
            and _index_context(node):
        new = _index_form(column, literal, mode, rc)
        if new is not None:
            _record(rc)
            return new
    order = isinstance(node, (exp.GT, exp.GTE, exp.LT, exp.LTE))
    for side, query in ((a, qa), (b, qb)):
        if query is not None:
            _fold_projection(query, mode, rc, order)
        else:
            node.set("this" if side is a else "expression", _fold(side, mode, rc, order))
    if order:
        _order_literals(node, [a, b], mode, rc)
    if not str_literal(a) and not str_literal(b):
        rc.warn("W03", rule="T02")
    _record(rc)
    return None


def _order_literals(node, sides, mode, rc):
    """PostgreSQL: a range of literals only, also with the literals of an ANY or ALL subquery, has no side with a
    collation; its first one gets that of the sort key."""
    if rc.postgres and _quantified_query(node.this) is None and all(
            literal_text(side) is not None or isinstance(side, (exp.Null, exp.Any, exp.All)) for side in sides):
        node.set("this", _collated(node.this.copy(), mode, rc))


def _in(node, rc):
    operands, inner = _compared(node)
    subject = operands[0]
    kinds = [_kind(subject), _projection_kind(inner) if inner is not None
             else _merge_kinds([_kind(e) for e in node.expressions])]
    if not _text_operands(kinds):
        if rc.write and kinds[0] == "unknown" and kinds[1] in ("unknown", "null"):
            rc.refuse("R19", node=node)
        return None
    if inner is None and _untyped_text(node, operands, [_kind(value) for value in operands], rc):
        return None
    mode = _fold_mode(operands + [inner], rc)
    if mode is None:
        return None
    node.set("this", _fold(subject, mode, rc))
    if inner is not None:
        _fold_projection(inner, mode, rc)
        rc.warn("W03", rule="T02")
    else:
        node.set("expressions", [e.copy() if isinstance(e, exp.Null) else _fold(e, mode, rc)
                                 for e in node.expressions])
    _record(rc)
    return None


WIDTH_FORMS = ("<wide>", "<narrow>", "<super>", "<sub>")
EXPANSIONS = {"ß": "ss", "æ": "ae", "œ": "oe", "þ": "th"}
KATAKANA = range(0x30A1, 0x30F7)
KANA_SHIFT = 0x60
LOOSE_REFUSAL = ("a comparison of Unicode constants (%s) that differ only in the width, the kana type or the expansion "
                 "of a letter: SQL Server can compare them as equal, and the target compares the characters")


def _plain_text(text):
    return "".join(char.upper() if len(char.upper()) == 1 else char for char in text).rstrip(" ")


def _loose_text(text):
    """``text`` as the width-insensitive and kana-insensitive rules of the default collation read Unicode text: one form
    for the width variants, for hiragana and katakana, for an expanded letter and for a letter with a combining mark; a
    character over U+FFFF has no weight."""
    out = []
    for char in unicodedata.normalize("NFC", text):
        if unicodedata.decomposition(char).startswith(WIDTH_FORMS):
            char = unicodedata.normalize("NFKC", char)
        if len(char) == 1 and ord(char) in KATAKANA:
            char = chr(ord(char) - KANA_SHIFT)
        if len(char) > 1 or ord(char) <= 0xFFFF:
            out.append(EXPANSIONS.get(char.lower(), char))
    return _plain_text("".join(out))


def t02_unicode_letters(node, rc):
    """T02: a Unicode constant with a letter that SQL Server compares by its class (``_loose_text``: N'Ａ' = N'A',
    N'あ' = N'ア'). Two constants that differ only so are refused (R25); a constant against another value gets W25."""
    operands = [node.this, node.expression] if isinstance(node, exp.Like) else _compared(node)[0]
    texts = [literal_text(unparen(value)) for value in operands if value is not None]
    if _shim(node) or is_assignment(node) or all(text is None or text.isascii() for text in texts):
        return None
    if not any(_unicode_text(value) for value in operands if value is not None) or not _text_operands(
            [_kind(value) for value in operands if value is not None]):
        return None
    loose = [text for text in texts if text is not None and _loose_text(text) != _plain_text(text)]
    if not loose or not _rules_on(rc) or _resolved_collation(operands, rc) == "bin":
        return None
    if None in texts:
        rc.warn("W25", rule="T02", text=WARNING_VARIANTS["W25_letters"])
    elif isinstance(node, exp.Like) or any(_loose_text(texts[0]) == _loose_text(text)
                                           and _plain_text(texts[0]) != _plain_text(text) for text in texts[1:]):
        rc.refuse("R25", node=placed(node), detail=LOOSE_REFUSAL % ", ".join("N'%s'" % text[:20] for text in texts[:3]))
    return None


def _unicode_constant(node):
    return literal_text(node) if _unicode_text(node) else None


def t02_unicode_columns(root, rc):
    if not _rules_on(rc) or not any(_loose_text(text) != _plain_text(text) for text in (
            _unicode_constant(node) or "" for node in root.find_all(exp.National, exp.Literal)) if not text.isascii()):
        return None
    compared = []
    for node in root.find_all(*COMPARED):
        operands, query = _compared(node)
        compared.append(operands + (_set_columns(query)[0] if query is not None and _set_columns(query) else []))
    for values in compared + list(_merged_values(root, rc)):
        found = {}
        for text in _constants(values, rc, _unicode_constant):
            other = found.setdefault(_loose_text(text), text)
            if _plain_text(other) != _plain_text(text) and _shared_collation(values) != "bin":
                rc.refuse("R25", node=placed(values[0]),
                          detail=LOOSE_REFUSAL % ("N'%s', N'%s'" % (other[:20], text[:20])))
                return None
    return None


def _unicode_text(node):
    dtype = tsql_type(node)
    return isinstance(node, exp.National) or bool(node.meta_get("tsql_national")) \
        or (dtype is not None and dtype.this in UNICODE_TYPES)


LIST_ITEMS = 1000


def t02_long_list(node, rc):
    """Oracle: an IN list of more than 1,000 items (ORA-01795) becomes ``(x IN (<1,000 items>) OR x IN (..))``, also
    under NOT."""
    items = node.expressions
    if len(items) <= LIST_ITEMS or isinstance(node.parent, exp.Pivot):
        return None
    parts = [exp.In(this=node.this.copy(), expressions=items[start:start + LIST_ITEMS])
             for start in range(0, len(items), LIST_ITEMS)]
    return set_type(exp.Paren(this=exp.or_(*parts, copy=False)), "bit")


def _between(node, rc):
    parts, _ = _compared(node)
    kinds = [_kind(p) for p in parts]
    if not _text_operands(kinds):
        if rc.write and _unknown_operands(parts, kinds):
            rc.refuse("R19", node=node)
        return None
    if _untyped_text(node, parts, kinds, rc) or _linguistic_order(parts, rc):
        return None
    mode = _fold_mode(parts, rc)
    if mode is None:
        return None
    for key in ("this", "low", "high"):
        value = node.args.get(key)
        if not isinstance(value, exp.Null):
            node.set(key, _fold(value, mode, rc, order=True))
    _order_literals(node, parts, mode, rc)
    if not any(str_literal(p) for p in parts):
        rc.warn("W03", rule="T02")
    _record(rc)
    return None


def _nullif(node, rc):
    a, b = node.this, node.expression
    kinds = [_kind(a), _kind(b)]
    if not _text_operands(kinds) or _untyped_text(node, [a, b], kinds, rc):
        return None
    mode = _fold_mode([a, b], rc)
    if mode is None:
        return None
    test = exp.EQ(this=_fold(a, mode, rc), expression=_fold(b, mode, rc))
    new = exp.Case(ifs=[exp.If(this=test, true=exp.Null())], default=a.copy())
    _record(rc)
    return set_type(new, _type_copy(a, "nvarchar(4000)"))


def _simple_case(node, rc):
    operands, _ = _compared(node)
    subject = operands[0]
    kinds = [_kind(value) for value in operands]
    if not _text_operands([kinds[0], _merge_kinds(kinds[1:])]) or _untyped_text(node, operands, kinds, rc):
        return None
    mode = _fold_mode(operands, rc)
    if mode is None:
        return None
    node.set("this", _fold(subject, mode, rc))
    for branch in node.args.get("ifs") or ():
        if not isinstance(branch.this, exp.Null):
            branch.set("this", _fold(branch.this, mode, rc))
    _record(rc)
    return None


APPROXIMATE = "X26"
EMPTY_APART_FROM_BLANKS = "CASE WHEN RTRIM(p__x) = '' THEN LEFT(p__x, 1) ELSE p__k END"


def _count_distinct(node, rc):
    """T02: COUNT(DISTINCT) counts the folded values. APPROX_COUNT_DISTINCT, which X26 writes as one on PostgreSQL, also
    counts '' apart from the all-blank texts on SQL Server (measured: 3 for '', '  ', 'A' and 'a')."""
    distinct = node.this
    value = distinct.expressions[0]
    if _kind(value) != "text" or str_literal(value):
        return None
    mode = _fold_mode([value], rc)
    if mode is None:
        return None
    key = _fold(value, mode, rc)
    if mode == "ci" and node.meta_get("tsql_made") == APPROXIMATE:
        key = _template(EMPTY_APART_FROM_BLANKS, rc, p__x=value, p__k=key)
    distinct.set("expressions", [key])
    rc.warn("W03", rule="T02")
    if rc.oracle and not _never_null(value):
        rc.warn("W01", rule="T02")  # '' is NULL on Oracle: SQL Server counts it as one more distinct value
    _record(rc)
    return None


def _oracle_date(node, rc):
    """True for a date value that is a DATE on Oracle, False for one that is a TIMESTAMP, None for another value."""
    info = rc.column(node)
    target = (info.target_type or "").upper() if info is not None else ""
    dtype = tsql_type(node)
    if dtype is None or dtype.this not in DATE_TIMES:
        return None
    return target == "DATE" if target else dtype.this == T.DATE


def t02_approx_distinct(node, rc):
    """T02 (Oracle): APPROX_COUNT_DISTINCT of text counts the folded values, as ``COUNT(DISTINCT x)`` does."""
    if (node.name or "").upper() != "APPROX_COUNT_DISTINCT" or len(node.expressions) != 1:
        return None
    value = node.expressions[0]
    mode = _fold_mode([value], rc) if _kind(value) == "text" and not _constant(value) else None
    if mode is not None:
        node.set("expressions", [_fold(value, mode, rc)])
        rc.warn("W03", rule="T02")
        if not _never_null(value):
            rc.warn("W01", rule="T02")
        _record(rc)
    return None


def _null_safe(node, rc):
    """``a IS [NOT] DISTINCT FROM b`` of text: both sides folded as for ``=``. Oracle 19c has no IS DISTINCT FROM:
    ``DECODE(a, b, 1, 0) = 1`` (IS NOT DISTINCT FROM) / ``= 0`` (DECODE treats two NULLs as equal), also for the
    operands of the other types; a DATE against a TIMESTAMP is cast to it (DECODE converts to the type of its first
    search value, and a DATE has no fraction of a second)."""
    a, b = node.this, node.expression
    kinds = [_kind(a), _kind(b)]
    if _text_operands(kinds):
        if _untyped_text(node, [a, b], kinds, rc):
            return None
        mode = _fold_mode([a, b], rc)
        if mode is None:
            return None
        folded = [e.copy() if isinstance(e, exp.Null) else _fold(e, mode, rc) for e in (a, b)]
        if not str_literal(a) and not str_literal(b):
            rc.warn("W03", rule="T02")
        _record(rc)
        if not rc.oracle:
            node.set("this", folded[0])
            node.set("expression", folded[1])
            return None
        a, b = folded
    elif not rc.oracle:
        return None
    dates = [_oracle_date(side, rc) for side in (a, b)]
    if set(dates) == {True, False}:
        a, b = (exp.Cast(this=side.copy(), to=exp.DataType.build("TIMESTAMP")) if date else side
                for side, date in zip((a, b), dates))
    same = isinstance(node, exp.NullSafeEQ)
    decode = _func("DECODE", a, b, exp.Literal.number(1), exp.Literal.number(0))
    return set_type(exp.EQ(this=decode, expression=exp.Literal.number(1 if same else 0)), "bit")


COMPARED = COMPARISONS + NULL_SAFE + (exp.In, exp.Between, exp.Nullif, exp.Case, exp.Count)


def _compared(node):
    """(operands, query) of a node that compares values (``COMPARED``): the values that SQL Server compares with each
    other, and the query of an IN (SELECT ..), ANY or ALL side; ([], None) for one that compares nothing (a searched
    CASE, a COUNT without DISTINCT, the IN list of a PIVOT, which names columns)."""
    if isinstance(node, COMPARISONS + NULL_SAFE + (exp.Nullif,)):
        sides = [node.this, node.expression]
        query = _quantified_query(sides[0]) or _quantified_query(sides[1])
        return [side for side in sides if _quantified_query(side) is None], query
    if isinstance(node, exp.In) and not isinstance(node.parent, exp.Pivot):
        query = node.args.get("query")
        return [node.this] + list(node.expressions), query.this if isinstance(query, exp.Subquery) else query
    if isinstance(node, exp.Between):
        return [node.this, node.args.get("low"), node.args.get("high")], None
    if isinstance(node, exp.Case) and node.this is not None:
        return [node.this] + [i.this for i in node.args.get("ifs") or ()], None
    if isinstance(node, exp.Count) and isinstance(node.this, exp.Distinct) and len(node.this.expressions) == 1:
        return list(node.this.expressions), None
    return [], None


def t02_compare(node, rc):
    """T02: SQL Server text rules for text comparisons (``=``, ``<>``, ``<``, ``>``, IS [NOT] DISTINCT FROM, IN,
    BETWEEN, ANY/ALL, simple CASE, NULLIF, COUNT(DISTINCT)): both sides ``UPPER(RTRIM(..))``; ``column = 'literal'``
    in WHERE / ON keeps the index (prefix LIKE filter). In Write this is M08; an untyped comparison is refused there
    (R19). An operand without a T-SQL type next to text is refused in both modes."""
    if _shim(node) or is_assignment(node):
        return None
    operands, query = _compared(node)
    if not operands:
        return None
    _guard_untyped(operands, rc, [_projection_kind(query)] if query is not None else [])
    if isinstance(node, COMPARISONS):
        return _compare(node, rc)
    if isinstance(node, NULL_SAFE):
        return _null_safe(node, rc)
    if isinstance(node, exp.In):
        return _in(node, rc)
    if isinstance(node, exp.Between):
        return _between(node, rc)
    if isinstance(node, exp.Nullif):
        return _nullif(node, rc)
    if isinstance(node, exp.Case):
        return _simple_case(node, rc)
    if isinstance(node, exp.Count):
        return _count_distinct(node, rc)
    return None
