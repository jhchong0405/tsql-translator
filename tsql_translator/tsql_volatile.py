import dataclasses
import re

from sqlglot import exp

from . import tsql_binding
from .tsql_base import is_star, user_function
from .tsql_date_nodes import DateSql
from .tsql_outputs import _star_sources, derived_outputs

RANDOM_CALLS = frozenset({"NEWSEQUENTIALID", "CRYPT_GEN_RANDOM", "RANDOM", "GEN_RANDOM_UUID", "SYS_GUID"})
VOLATILE_DETAIL = ("a value is random or a sequence value (RAND, NEWID, CRYPT_GEN_RANDOM, NEXT VALUE FOR, ORDER BY "
                   "NEWID()): SQL Server computes it once, %s (a range check, a bit CASE or a text form) "
                   "would compute it %d times instead of %d; write it through a derived table (PostgreSQL) or a "
                   "variable of the column type")
ONCE_DETAIL = ("a value is random or a sequence value (RAND, NEWID, CRYPT_GEN_RANDOM, NEXT VALUE FOR, ORDER BY "
               "NEWID()): SQL Server computes it once, the translation of its conversion names it more than once and "
               "the target would compute it again at each name; convert a value that is not random, or write it "
               "through a derived table (PostgreSQL)")
DERIVED_RANDOM_DETAIL = ("the random value of column %s of the derived table %s is named %d times, the T-SQL names it "
                         "%d times: SQL Server computes it once for each row, Oracle can merge the derived table into "
                         "the query and compute the value again at each name; name the column once")
VOLATILE_NODES = (exp.NextValueFor, exp.Rand, exp.Uuid, exp.Anonymous, exp.Var, exp.Column)
VOLATILE_WORDS = re.compile(r"(?i)rand|newid|next|guid|crypt_gen|newsequential")
EMITTED_VOLATILE_RE = re.compile(
    r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|--[^\n]*|/\*.*?\*/"
    r"|(?P<random>\b(?:RANDOM|GEN_RANDOM_UUID|GEN_RANDOM_BYTES|SYS_GUID|CRYPT_GEN_RANDOM|NEWSEQUENTIALID|NEWID|RAND)"
    r"\s*\(|\bDBMS_RANDOM\s*\.\s*\w+|\bDBMS_CRYPTO\s*\.\s*RANDOMBYTES\b)"
    r"|(?P<sequence>\bNEXTVAL\s*\(|\.\s*NEXTVAL\b)", re.IGNORECASE | re.DOTALL)


def volatile_counts(node, rc=None):
    """(random, sequence), the numbers of values in ``node`` that are new at each evaluation:
    RAND, NEWID, NEWSEQUENTIALID and CRYPT_GEN_RANDOM and their target forms (X23 ``RANDOM()`` /
    ``DBMS_RANDOM.VALUE``,
    X24 ``SYS_GUID()``, PostgreSQL ``GEN_RANDOM_UUID()``; ORDER BY NEWID() is DBMS_RANDOM.VALUE on Oracle), and NEXT
    VALUE FOR (M14 ``seq.NEXTVAL`` / ``nextval``), counted apart. A
    child of a ``tsql_date_nodes.DateSql`` counts as often as the holes that it fills (``DateSql.hole_uses``; a DateSql
    inside such a child multiplies again), because ``_generate`` writes the child again in each hole: D14 names its
    value two times on PostgreSQL and four times on Oracle. With ``rc`` on Oracle, a
    column that names a column of a derived table, a VALUES table or a CTE whose item holds a random value
    (``rc.data["volatile_refs"]``, ``_volatile_refs``) counts as one random value too: Oracle can merge the derived
    table into the query and compute the item again at each name. The column is a random
    reference by its binding (``_random_reference``: any depth, the scoped relation and output, no alias key). The
    walk keeps its own stack (``_evaluations``, no recursion)."""
    keys = rc.data.get("volatile_ref_keys") if rc is not None and rc.oracle else None
    random = sequence = 0
    for n, times in _evaluations(node):
        if not isinstance(n, VOLATILE_NODES):
            continue
        if isinstance(n, exp.NextValueFor):
            sequence += times
        elif isinstance(n, (exp.Rand, exp.Uuid)):
            random += times
        else:
            name = (n.name or "").upper()
            if name == "NEXTVAL" and (isinstance(n, exp.Anonymous) or (isinstance(n, exp.Column) and n.table)):
                sequence += times
            elif (isinstance(n, exp.Anonymous) and name in RANDOM_CALLS and not user_function(n)) or (
                    isinstance(n, exp.Var) and name == "DBMS_RANDOM.VALUE"):
                random += times
            elif keys and isinstance(n, exp.Column) and _random_reference(n, keys, rc):
                random += times
    return random, sequence


def _evaluations(node):
    """(n, times) for ``node`` and each node under it: ``times`` is the number of places where the generated SQL
    names ``n``. A child of a ``tsql_date_nodes.DateSql`` fills as many places as its holes (``DateSql.hole_uses``, at
    least one: a form of ``meta["tsql_forms"]`` may write it), and the places multiply down the tree. The walk keeps
    its own stack (no recursion)."""
    date_sql = DateSql
    stack = [(node, 1)]
    while stack:
        n, times = stack.pop()
        yield n, times
        if isinstance(n, date_sql):
            stack.extend((child, times * max(uses, 1)) for child, uses in zip(n.expressions, n.hole_uses())
                         if isinstance(child, exp.Expr))
            continue
        for value in n.args.values():
            if type(value) is list:
                stack.extend((child, times) for child in value if isinstance(child, exp.Expr))
            elif isinstance(value, exp.Expr):
                stack.append((value, times))


def _random_reference(column, keys, rc):
    """True when ``column`` reads a random output (``_random_output``) through its binding
    (``tsql_binding.binding_of``); a column without a binding (unknown: a detached node, a bare ORDER BY name of a
    select-list alias) is a random reference when its name is one of a random output (``_names_random_column``, fail
    closed)."""
    binding = tsql_binding.binding_of(column, rc)
    if binding is None:
        return _names_random_column(column, keys)
    return _random_output(binding, rc)


def _names_random_column(column, keys):
    """True when ``column`` names a random column of ``keys`` (the (qualified, bare) sets of
    ``rc.data["volatile_ref_keys"]``) by the text of its table alias and its name, or by its name alone when it has no
    table: the fallback of a column without a binding."""
    qualified, bare = keys
    name = column.name.lower()
    if column.table:
        table = column.table.lower()
        return any(str(alias) == table and str(key) == name for alias, key in qualified)
    return name in {str(key) for key in bare}


RANDOM_OUTPUTS = "tsql_random_outputs"


def _random_output(binding, rc, memo=None):
    """True when the output that ``binding`` reads holds a random value in any row or branch: an item that names RAND,
    NEWID .. itself (``volatile_counts``), or a column of it that reads a random output (any depth, through the bindings
    of the item's columns: the static rule of ``final_volatile_check`` holds for chains of derived tables and CTEs). The
    answer is kept per scoped output identity (``Binding.identity``: the random positions of each relation) in
    ``rc.data[RANDOM_OUTPUTS]``; a cycle (a recursive CTE) counts as not random until its items say so."""
    origin = binding.origin
    if origin.kind not in ("derived", "values"):
        return False
    if memo is None:
        memo = rc.data.setdefault(RANDOM_OUTPUTS, {}) if rc is not None else {}
    if origin.index is None:
        inner = tsql_binding.through_star(origin, rc)
        return inner is not None and _random_output(inner, rc, memo)
    relation = origin.identity[0]
    found = memo.get(relation)
    if found is None:
        memo[relation] = frozenset()
        found = memo[relation] = frozenset(_random_columns(origin, rc, memo))
    return origin.index in found


def _random_columns(binding, rc=None, memo=None):
    """The output positions of the relation of ``binding`` (a derived table, a VALUES table or a CTE) whose item holds
    a random value in any row or branch, itself or through a column that reads a random output; the items come from
    ``derived_outputs`` (the one reader of a derived source's output), with the outputs of a ``*`` in its place."""
    holder = binding.source.parent if isinstance(binding.source.parent, exp.CTE) else binding.scope
    if holder is None:
        return []
    memo = {} if memo is None else memo
    names, rows, _ = derived_outputs(holder)
    if not rows:
        return []
    shown = [_shown_values(row, rc) for row in rows]
    head = binding.columns or shown[0]
    places = [index if binding.columns else len(_shown_values(rows[0][:index], rc)) for index in range(len(names))]
    return [index for index, place in enumerate(places) if any(
        _is_random(value, rc, memo) for row in shown for value in tsql_binding.items_at(row, place, head))]


def _shown_values(items, rc):
    """The outputs of the select items ``items`` in their order: an item, for a ``*`` the binding of each column that
    it shows, or the ``*`` itself when its columns are unknown."""
    out = []
    for item in items:
        columns = _star_sources(item, item.parent, rc) if is_star(item) else None
        out += [item] if columns is None else [
            tsql_binding.output(source, name.lower(), rc) for _, name, _, _, source in columns]
    return out


def _is_random(value, rc, memo):
    if isinstance(value, tsql_binding.Binding):
        return _random_output(value, rc, memo)
    return isinstance(value, exp.Expr) and (volatile_counts(value)[0] > 0 or any(
        _reads_random(column, rc, memo) for column in value.find_all(exp.Column)))


def _reads_random(column, rc, memo):
    binding = tsql_binding.binding_of(column, rc)
    return binding is not None and _random_output(binding, rc, memo)


def _volatile_refs(root, rc):
    """Return-write C of {(relation, column): the number of places where the SQL of ``root``
    names it (``_evaluations``: with the holes of a DateSql)} for each output of a derived table, a VALUES table or a
    CTE whose item holds a random value (``_random_output``). The key is the scoped output
    identity of the bindings (``Binding.identity``: the relation is a ``tsql_binding.Relation``, the alias text that
    compares by the relation node), so a column counts for the output that it reads and no other, at any depth (a
    column of an outer derived table that reads a random column of an inner one is random too); an output of a
    relation of the statement (``tsql_binding.relations``) that the SQL does not name counts 0."""
    refs = {}
    relations = [r for holder in root.find_all(*tsql_binding.HOLDERS) if tsql_binding.is_holder(holder)
                 for r in tsql_binding.relations(holder)]
    for relation in relations:
        kind_name, source, columns, recursive, _ = tsql_binding.describe(relation, rc)
        if kind_name not in ("derived", "values"):
            continue
        for index, name in enumerate(tsql_binding.item_names(kind_name, source, columns) or []):
            binding = tsql_binding.Binding(kind_name, source=source, index=index, scope=relation, name=name,
                                           columns=columns, recursive=recursive)
            if name is not None and _random_output(binding, rc):
                refs.setdefault(binding.identity, 0)
    for column, times in _evaluations(root):
        if not isinstance(column, exp.Column) or isinstance(column.this, exp.Star) or not column.name:
            continue
        binding = tsql_binding.binding_of(column, rc)
        if binding is None:
            for key in _unbound_random_keys(column, refs):
                refs[key] += times
            continue
        if binding.origin.kind not in ("derived", "values") or not _random_output(binding, rc):
            continue
        key = binding.identity
        refs[key] = refs.get(key, 0) + times
    return refs


def _unbound_random_keys(column, refs):
    """The random outputs of ``refs`` that a column without a binding may name (a bare ORDER BY name of a select-list
    alias, a detached node): those of its table alias text and name, or of its name alone when it has no table."""
    name = column.name.lower()
    table = (column.table or "").lower()
    return [key for key in refs if str(key[1]) == name and (not table or str(key[0]) == table)]


def _volatile_copied(before, after):
    """The (after, before) count of the kind of volatile value that ``after`` names more often, or None."""
    return next(((a, b) for a, b in zip(after, before) if a > b), None)


def _copy_counts(counts, rc):
    """The volatile counts that a copy can change: Oracle gives every NEXTVAL of a sequence in one row of a statement
    the same value (and SQL Server every NEXT VALUE FOR of it), so there only the random values count."""
    return (counts[0], 0) if rc.oracle else counts


def _volatile_before(rc):
    """The volatile counts of the T-SQL statement: the counts of a write before its conversion point
    (``assign_conversion``), else the counts before the rule walks (``once_rules``); None before both."""
    counts = rc.data.get("write_volatile")
    return counts if counts is not None else rc.data.get("volatile_start")


def _volatile_start(rc):
    """The counts of the statement before the rule walks of P8, the
    names of the random derived-table columns on Oracle, and the check of the conversion point: a write whose
    statement names a volatile value more often after the conversion point than before it is refused (R25). A
    statement whose T-SQL text has none of the words of a volatile value (``VOLATILE_WORDS``: RAND, NEWID, NEXT
    VALUE FOR, NEWSEQUENTIALID, CRYPT_GEN_RANDOM, the GUID and NEXTVAL forms) counts (0, 0) without a walk."""
    root = rc.root
    texts = rc.data.get("batch_texts")
    written = rc.data.get("write_volatile")
    if root is None or (texts is not None and not any(VOLATILE_WORDS.search(t or "") for t in texts)):
        counts = (0, 0)
    else:
        counts = volatile_counts(root)
    rc.data["volatile_start"] = counts
    rc.data["volatile_refs"] = {}
    rc.data["volatile_ref_keys"] = None
    if written is not None:
        copied = _volatile_copied(_copy_counts(written, rc), _copy_counts(counts, rc))
        if copied is not None:
            rc.refuse("R25", detail=VOLATILE_DETAIL % (("its conversion",) + copied))
    if rc.oracle and counts[0] and root is not None:
        refs = _volatile_refs(root, rc)
        rc.data["volatile_refs"] = refs
        if refs:
            rc.data["volatile_ref_keys"] = (frozenset(refs), frozenset(name for _, name in refs))


def once_rules(rules, rc):
    """In a statement whose values hold a random or a
    sequence value, each rule application of P8 to P12 must not name such a value more often than its input did (the
    range guard of X05 names its value four times, the Oracle bit CASE of X15 twice, the float and int texts of X09,
    the text conversions of X07 and of the D rules several times): ``rules`` with each rule wrapped, else ``rules``
    itself. The rule's own input is the count, so a rule that drops values elsewhere cannot hide a copy.

    In reads too. The first call (P8) counts the
    statement (``_volatile_start``); a value counts once for each hole of a DateSql that names it, and on Oracle a
    name of a random derived-table column counts as the value (``volatile_counts``)."""
    if "volatile_start" not in rc.data:
        _volatile_start(rc)
    if not any(_copy_counts(rc.data["volatile_start"], rc)):
        return rules
    return [dataclasses.replace(rule, fn=_counted(rule)) for rule in rules]


def _counted(rule):
    def run(node, rc):
        before = _copy_counts(volatile_counts(node, rc), rc)
        new = rule.fn(node, rc)
        if any(before):
            copied = _volatile_copied(before, _copy_counts(volatile_counts(new if new is not None else node, rc), rc))
            if copied is not None:
                rc.refuse("R25", node=node, detail=VOLATILE_DETAIL % (("its translation",) + copied))
        return new
    run.__name__ = rule.fn.__name__
    return run


def once_value(node, rc):
    """``node`` in a form that the target evaluates once, for a lowering
    that names its input more than once (``tsql_convert.Conversion.copies`` > 1). The caller builds its copies from
    the node that this returns, so the copies give one value only when ``node`` holds no value that is new at each
    evaluation: ``node`` itself when it holds no random value, no sequence value on PostgreSQL (Oracle gives every
    NEXTVAL of a sequence in one row the same value) and on Oracle no name of a random derived-table column; else
    R25 (fail closed). The fenced once-form of V01 (``tsql_variable_values._v01_once``) is not used: V01 refuses a
    random value in it too, because neither target documents that it computes such a view once."""
    if any(_copy_counts(volatile_counts(node, rc), rc)):
        rc.refuse("R25", node=node, detail=ONCE_DETAIL)
    return node
