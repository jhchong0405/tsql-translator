import re

from sqlglot import exp

from . import tsql_dialects
from . import tsql_owner
from .tsql_assign import COVERAGE, assignment_slots
from .tsql_base import node_position, tsql_name
from .tsql_casts import CAST_COVERAGE
from .tsql_ddl import DdlAlterColumn
from .tsql_nodes import made
from .tsql_outputs import _slot_key, _slot_value
from .tsql_volatile import (DERIVED_RANDOM_DETAIL, EMITTED_VOLATILE_RE, VOLATILE_DETAIL, _copy_counts,
                            _volatile_before, _volatile_copied, _volatile_refs, volatile_counts)


SUBQUERY_TEXT = re.compile(r"\(\s*SELECT\b")


def _default_nodes(root):
    """[(the column node, its DEFAULT value)] of a CREATE TABLE or ALTER TABLE on the final tree."""
    out = []
    for node in root.find_all(exp.DefaultColumnConstraint, exp.AlterColumn, DdlAlterColumn):
        if isinstance(node, exp.DefaultColumnConstraint):
            out.append((node.find_ancestor(exp.ColumnDef), node.this))
        else:
            out.append((node, node.args.get("default")))
    return [(column, value) for column, value in out if column is not None and isinstance(value, exp.Expression)]


def final_default_check(root, rc):
    """R25 for a DEFAULT whose translation holds a subquery: neither target takes one there (RAND(), and on
    PostgreSQL the reader of a text that is no literal date)."""
    if not isinstance(root, (exp.Create, exp.Alter)):
        return
    for column, value in _default_nodes(root):
        if any(isinstance(node, exp.Query) or type(node).__name__ in DATE_TEXT_CLASSES
               and SUBQUERY_TEXT.search(str(node.this)) for node in value.walk()):
            place = next((node for node in (value, column.this) if node_position(node)[0] is not None), column)
            rc.refuse("R25", node=place, detail="the DEFAULT of column %s needs a subquery on %s, which takes none in a "
                                                "DEFAULT (write the value in the INSERT)" % (column.name, rc.target))


def final_write_check(root, rc):
    """The checks of a write on the final tree (after P12, before the generator). Each INSERT,
    UPDATE and MERGE node carries the mark of the coverage check (``_covered``; a rule that builds a write node from
    a checked one copies it), no OUTPUT INTO is left, and no value waits for the rule that the conversion point left
    it to. The volatile check
    comes next, in ``final_volatile_check``. A DEFAULT is checked in ``final_default_check``."""
    if not rc.write:
        return
    final_default_check(root, rc)
    for node in root.find_all(exp.Insert, exp.Update, exp.Merge):
        if not node.meta_get("tsql_assign_checked"):
            rc.refuse("R25", node=node, detail=COVERAGE % ("a %s that a later step made"
                                                           % type(node).__name__.upper()))
    for returning in root.find_all(exp.Returning):
        if isinstance(returning.args.get("into"), exp.Expression):
            rc.refuse("R25", node=returning, detail=COVERAGE % "OUTPUT INTO writes values that no conversion saw")
    final_slots(root, rc)
    for _, name in list((rc.data.get("write_pending") or {}).values()):
        rc.refuse("R25", detail=COVERAGE % ("the value for column %s was left to a step that did not decide it" % name))


def final_volatile_check(root, rc):
    """The volatile check of the final tree (after ``final_write_check``, before the generator).
    As for a variable (V01), a value that is random keeps one evaluation: each rule application is counted
    (``once_rules``).

    In reads and writes, with the hole multiplicity of the DateSql nodes
    (``volatile_counts``). A random value of a derived table is evaluated there once on PostgreSQL (the planner
    does not pull up a subquery whose select list holds a volatile function), so there its column is what the forms
    copy. Oracle can merge such a derived table into the query (return-write C), so on Oracle every column of a
    derived table, a VALUES table or a CTE whose item holds a random value is named no more often than the T-SQL named
    it before the rule walks (at least once: a derived table that a rule made, M06, T05), else R25. The counts of the
    final tree are kept for ``emitted_volatile_check``."""
    before = _volatile_before(rc)
    if before is None or not any(_copy_counts(before, rc)):
        return
    after = volatile_counts(root)
    rc.data["volatile_final"] = after
    copied = _volatile_copied(_copy_counts(before, rc), _copy_counts(after, rc))
    if copied is not None:
        rc.refuse("R25", detail=VOLATILE_DETAIL % (("the complete statement",) + copied))
    if rc.oracle and before[0]:
        start = rc.data.get("volatile_refs") or {}
        for (alias, name), count in sorted(_volatile_refs(root, rc).items()):
            limit = max(1, start.get((alias, name), 0))
            if count > limit:
                rc.refuse("R25", detail=DERIVED_RANDOM_DETAIL % (name, alias, count, limit))


OWNER_COVERAGE = "internal: %s (the check of the writers: no owner made it)"
FINAL_CLASS_DETAIL = ("%s has no rule of the translator for %s: write it with a function or a form that the translator "
                      "knows")
CONVERSION_TEXT = re.compile(r"\bCAST\s*\(|\b(%s)\s*\(" % "|".join(sorted(tsql_owner.CONVERSION_FUNCTIONS)), re.I)
DATE_TEXT_CLASSES = ("DateSql", "DateText")


def _rule_built(node):
    """True for a node that a rule built (no node number of P7, or numbered by the second typing pass), not a cast of
    the conversion point (``tsql_cast_src``)."""
    return node.meta_get("tsql_cast_src") is None and (node.meta_get("nid") is None
                                                       or bool(node.meta_get("tsql_rule_made")))


def _user_node(node):
    """True for a node of the user's statement as the parser made it (a node number of P7, not made by a rule)."""
    return node.meta_get("nid") is not None and not node.meta_get("tsql_rule_made") and not node.meta_get(
        "tsql_raw") and not node.meta_get("tsql_shim") and not made(node)


def _final_class(node, rc):
    """The node-class whitelist of the final tree: a node of the user's statement whose
    class no rule knows for the target (``tsql_owner.FINAL_CLASSES``), or a call of a function that SQLGlot keeps
    as it was written (``exp.Anonymous``, not a schema-qualified user function or a table source) whose name is not
    known for the target, would pass to the target unchecked: R25 with the reason. A call with
    the name that the user wrote (``tsql_dialects.written_names``) is known only by the strict list of T-SQL names
    of the target (``tsql_owner.FINAL_FUNCTIONS``); a user call that a rule renamed is known by the names that the
    rules write (``tsql_owner.RULE_FUNCTIONS``)."""
    name = type(node).__name__
    if name not in tsql_owner.FINAL_CLASSES.get(rc.target, ()):
        rc.refuse("R25", node=node, detail=FINAL_CLASS_DETAIL % (tsql_dialects.source_name(node), rc.target))
        return
    if isinstance(node, exp.Anonymous) and not isinstance(node.parent, (exp.Dot, exp.Table)):
        call = (tsql_name(node) or "").upper()
        written = {written_name for _, written_name in tsql_dialects.written_names(node)}
        known = tsql_owner.FINAL_FUNCTIONS if not written or call in written else tsql_owner.RULE_FUNCTIONS
        if call not in known.get(rc.target, ()):
            rc.refuse("R25", node=node, detail=FINAL_CLASS_DETAIL % ("the function " + call, rc.target))


def _final_owner(node, rc):
    """The run-time provenance of one node of the final tree: a CAST or
    TRY_CAST that a rule built, a target conversion function (``fn``: TO_NUMBER, TO_CHAR ..), a DateSql with a
    conversion text when its class is watched, and a ``tsql_type`` mark carry the mark of an owner, else R25
    internal. Only while the provenance is instrumented (``tsql_owner.instrumented``, the checks): the default path
    writes no marks."""
    if not tsql_owner.active():
        return
    if isinstance(node, exp.Cast) and _rule_built(node):
        record = tsql_owner.provenance(node)
        if not tsql_owner.owned(record, tsql_owner.KIND_CAST):
            rc.refuse("R25", node=node, detail=OWNER_COVERAGE % (
                "the CAST %s that %s built" % (" ".join(node.sql(dialect="tsql").split())[:60],
                                               tsql_owner.describe(record))))
    elif isinstance(node, exp.Anonymous) and node.meta_get("tsql_raw"):
        name = (node.name or "").upper()
        if name in tsql_owner.CONVERSION_FUNCTIONS:
            record = tsql_owner.provenance(node)
            if not tsql_owner.owned(record, "fn:%s" % name):
                rc.refuse("R25", node=node, detail=OWNER_COVERAGE % (
                    "the conversion function %s that %s built" % (name, tsql_owner.describe(record))))
    elif type(node).__name__ in DATE_TEXT_CLASSES and tsql_owner.watched(node) == tsql_owner.KIND_DATE \
            and CONVERSION_TEXT.search(node.this if isinstance(node.this, str) else ""):
        record = tsql_owner.provenance(node)
        if not tsql_owner.owned(record, tsql_owner.KIND_DATE):
            rc.refuse("R25", node=node, detail=OWNER_COVERAGE % (
                "the date text %s that %s built" % (type(node).__name__, tsql_owner.describe(record))))
    if node.meta_get("tsql_type") and not tsql_owner.type_owned(node):
        rc.refuse("R25", node=node, detail=OWNER_COVERAGE % (
            "the T-SQL type mark of a %s that %s wrote" % (type(node).__name__,
                                                           tsql_owner.describe(tsql_owner.type_provenance(node)))))


def final_cast_check(root, rc):
    """The cast check of the final tree (after
    ``final_volatile_check``, before the generator, in both modes): no T-SQL conversion reaches the generator
    without the lowered mark of the conversion owner (``tsql_convert``, ``lower_cast``). A T-SQL conversion is a
    CAST, TRY_CAST, CONVERT or TRY_CONVERT of the user's text (it has the node number of P7 and is not one that a rule
    made: ``tsql_made``, ``tsql_rule_made``) or of the conversion point (``tsql_cast_src``). It carries
    ``tsql_lowered``, or the translation is refused (R25 internal): a rule that drops the owner or a disabled lowering
    would else reach the native CAST of the target. A cast of ``RECIPE_DATE`` that its D rule kept (D15 of a time
    value to time) is the D rule's form.

    In the same walk, every CAST and
    TRY_CAST that a rule built, every target conversion function that ``fn`` built (TO_NUMBER, TO_CHAR, TO_DATE,
    TO_TIMESTAMP, TO_BINARY_DOUBLE, TO_BINARY_FLOAT, TO_NCHAR, TO_CLOB, FROM_TZ ..) and every ``tsql_type`` mark
    carries the mark of an owner (an owner scope, or a reviewed builder site of ``tsql_owner_sites``), and a type mark
    that ``sql_type`` refused to honour during the translation is refused here too (R25 internal: a second owner).
    Then the node-class whitelist of the target (``_final_class``) for the nodes of the user's statement."""
    for node in root.walk():
        if isinstance(node, (exp.Cast, exp.Convert)) and not made(node) \
                and node.meta_get("tsql_lowered") is None and (
                    node.meta_get("tsql_cast_src") is not None or (node.meta_get("nid") is not None
                                                                   and not node.meta_get("tsql_rule_made"))):
            what = "the %s %s" % ("conversion" if node.meta_get("tsql_cast_src") else "T-SQL",
                                  " ".join(node.sql(dialect="tsql").split())[:80])
            rc.refuse("R25", node=node, detail=CAST_COVERAGE % (what + " reached the generator"))
        _final_owner(node, rc)
        if rc.oracle and (isinstance(node, exp.TryCast) or (isinstance(node, (exp.Cast, exp.Convert))
                                                             and node.args.get("safe"))):
            rc.refuse("R25", node=node, detail="internal: a TRY_CAST or TRY_CONVERT reached the Oracle generator "
                      "(Oracle 19c has neither)")
        if _user_node(node):
            _final_class(node, rc)
    for (what, site), count in sorted((rc.data.get(tsql_owner.UNOWNED) or {}).items()):
        rc.refuse("R25", detail=OWNER_COVERAGE % ("%d read(s) of a T-SQL %s that %s wrote" % (count, what, site)))


def emitted_volatile_check(sql, rc):
    """The volatile check of the emitted SQL text ``sql`` (after the
    output check of P15, in both modes), the backstop of the tree checks for a copy that the generator makes: when the
    T-SQL holds a random or a sequence value, the text must not name the random values (``RANDOM(``,
    ``GEN_RANDOM_UUID(``, ``DBMS_RANDOM.VALUE``, ``SYS_GUID(`` ..) or the sequence values (``NEXTVAL``) more often
    than the T-SQL and the final tree (``final_volatile_check``) name them, each kind on its own and with the
    sequences only on PostgreSQL (``_copy_counts``), else R25. String literals, quoted names and comments are not
    read (``emitted_volatile_counts``)."""
    before = _volatile_before(rc)
    if before is None or not any(_copy_counts(before, rc)):
        return
    final = rc.data.get("volatile_final") or before
    limit = tuple(min(a, b) for a, b in zip(_copy_counts(before, rc), _copy_counts(final, rc)))
    copied = _volatile_copied(limit, _copy_counts(emitted_volatile_counts(sql), rc))
    if copied is not None:
        rc.refuse("R25", detail=VOLATILE_DETAIL % (("the SQL text",) + copied))


def emitted_volatile_counts(sql):
    """(random, sequence): the names of random values and of sequence values in the SQL text ``sql``, outside its
    string literals, quoted names and comments."""
    random = sequence = 0
    for match in EMITTED_VOLATILE_RE.finditer(sql or ""):
        if match.group("random"):
            random += 1
        elif match.group("sequence"):
            sequence += 1
    return random, sequence


def final_slots(root, rc):
    """The assignment targets of the final tree (``assignment_slots`` again,
    after P12) each hold a value that the conversion point decided for that column: the value or a node inside it
    (a rule that converts a value keeps it in its form: ``(v <> 0)``, ``TO_CHAR(v)``) carries the slot mark of its
    column, or it is NULL or
    DEFAULT, the column itself, a CASE whose results are such
    values (M13), a column of a derived table of the statement whose items in every branch are such values (the
    USING source of M06, the rows of M01 around NEXTVAL), or MIN / MAX of such a column (the T05 wrapper of a
    UNION, EXCEPT or INTERSECT shows ``MIN(u_.c)`` of the merged rows, one of the decided values). A rule that builds
    a SET or INSERT value of its own (M06, M07, M12 and M13 copy the converted values; ``keeps_check`` marks only the
    write nodes) is refused (R25), so an unconverted value cannot pass."""
    for column, node, merged, what in assignment_slots(root, rc):
        if column is None:
            continue
        if not _slot_value(node, _slot_key(column), root, 0):
            rc.refuse("R25", node=node, detail=COVERAGE % ("%s for column %s on the final tree" % (what, column.name)))
