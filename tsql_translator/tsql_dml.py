"""Write and DDL rules of the T-SQL translator: M and K.

Hard rule of Write mode: a T-SQL write runs only when its translation is proved to change exactly the rows,
and write exactly the values, that SQL Server changes on the same data. A form without a proof is
refused, never guessed. The corpus cases (tests/tsql_corpus/dml.json) hold the proof of each form.

Steps:

* P2 (``PREPASS_RULES``): forms that SQLGlot cannot parse. ``DELETE .. OUTPUT .. WHERE`` (M04: the OUTPUT clause
  moves to the end of the statement), ``PRIMARY KEY CLUSTERED`` / ``UNIQUE NONCLUSTERED`` (K04: the word goes), the
  storage clauses of a table, key or index (K04: they go), ``ADD .. DEFAULT .. WITH VALUES`` (K01) and the type
  ``real`` in DDL (K01: ``float(24)``, the same T-SQL type; SQLGlot reads ``real`` and ``float`` as one type). A
  derived table as the target of an UPDATE or DELETE is refused there (M07). The core pre-pass of ``tsql.py`` already makes ``DELETE FROM t FROM ..`` readable (M10) and turns ``ADD
  CONSTRAINT df DEFAULT v FOR c`` into ``ALTER COLUMN c SET DEFAULT v`` (K06); it refuses ``UPDATE/DELETE/INSERT/
  MERGE TOP`` (R16).
* P12 (``WRITE_RULES``): the statement rules, in this order: M08 (text comparisons of a write; W15), M04 (OUTPUT),
  M16, M15, M02, M01, M03, M07, M06, M10, M09, M12, M13, M11, K01-K07, M05, then M14 (``NEXT VALUE FOR`` nodes).
  T02 itself (SQL Server text rules) is the rule of ``tsql_query`` (P11); in Write ``RuleContext.text_rules`` is
  always True. M08 refuses a comparison that cannot be typed (R19), and refuses every text comparison, grouping or
  sort of a write while T02 is disabled (R19: the rows would differ from SQL Server). A build without T02 is refused
  by a caller (``tsql.write_problem``).
* M15 on Oracle refuses TRUNCATE unless the catalogue proves that the table has no identity column (R47): an
  unknown flag (``ColumnInfo.identity`` None) counts as "may have one".

M04 on Oracle: the translation is ``<DML> RETURNING <cols> INTO :o1, :o2, ..`` and ``Translation.returning`` lists
the out-bind columns in that order (``[{"name", "type"}]``, ``type`` an Oracle type text such as ``NUMBER`` or
``VARCHAR2(20)``; the name of an expression without an alias is ""). A caller binds one ``cursor.var`` per entry
(bind names ``o1`` .. ``oN``) and shows the returned values as rows.

Names that the rules make (``ROWID``, ``ctid``, ``tableoid``, ``dual``, ``rid_``, ``tid_``, ``v1_``, ``s_``,
``u_``, ``x_``, ``o_``, ``n_``, ``act_``, ``src_``, ``NEXTVAL``) are written as made (``tsql_base.raw``); copies of
the user's nodes keep their ``nid`` so that the rename pass (P13) writes them in the catalogue spelling.

Rule interface: ``tsql_base.Rule``.

Steps P2 to P15: see ``tsql.py``.
"""

from sqlglot import exp

from .tsql_base import ORACLE, POSTGRES, Rule
from .tsql_ddl import (DdlAlterColumn, DdlColumnList, PlsqlDropIfExists, _oracle_alter_column, _oracle_column_list,
                       _oracle_drop_if_exists, _pg_alter_column, _pg_index_parameters, k01_alter_lists,
                       k01_create_table, k02_alter_column, k03_drop_if_exists, k04_create_index,
                       k07_create_sequence, prepass_clustered, prepass_real, prepass_storage, prepass_with_values)
from .tsql_merge import (OracleMatchedUpdate, _oracle_matched, _pg_merge, m11_joined_source, m11_merge_oracle,
                         m12_by_source, m13_merge_actions)
from .tsql_write_values import (m01_values_rows, m02_text_values, m02_values_types, m03_default_values,
                                m14_next_value, m17_limited_names)
from .tsql_writes import (_oracle_returning, m04_output, m05_cte_into_queries, m06_update_from, m07_cte_target,
                          m08_write_text, m09_delete_without_from, m10_delete_from, m15_truncate, m16_select_into,
                          prepass_delete_output, prepass_derived_target)


def keeps_check(rule):
    """A statement rule that builds new INSERT, UPDATE or MERGE nodes from a write that the
    coverage check of the conversion point checked (``tsql_assign_checked``) gives them the mark: their values are
    the checked values of that write. The final check refuses a write node without the mark, so a rule that makes a
    new write path must name itself here."""
    def run(root, rc):
        checked = root.meta_get("tsql_assign_checked")
        new = rule(root, rc)
        if checked and new is not None:
            for node in new.walk():
                if isinstance(node, (exp.Insert, exp.Update, exp.Merge)):
                    node.meta["tsql_assign_checked"] = True
        return new
    run.__name__ = rule.__name__
    run.__doc__ = rule.__doc__
    return run


# -- registration --------------------------------------------------------------------------------------------------

WRITE = ("write",)
WRITE_RULES = [
    Rule("M08", m08_write_text, modes=WRITE, name="SQL Server text rules in a write"),
    Rule("M04", m04_output, modes=WRITE, name="OUTPUT"),
    Rule("M16", m16_select_into, modes=WRITE, name="SELECT INTO as CREATE TABLE AS"),
    Rule("M15", m15_truncate, modes=WRITE, name="TRUNCATE"),
    Rule("M02", m02_values_types, modes=WRITE, name="VALUES column types"),
    Rule("M02", m02_text_values, modes=WRITE, name="text values into typed columns"),
    Rule("M01", m01_values_rows, targets=ORACLE, modes=WRITE, name="multi-row VALUES"),
    Rule("M17", m17_limited_names, targets=ORACLE, modes=WRITE, name="names of a limited INSERT source"),
    Rule("M03", m03_default_values, targets=ORACLE, modes=WRITE, name="DEFAULT VALUES"),
    Rule("M14", m14_next_value, nodes=(exp.NextValueFor,), name="NEXT VALUE FOR"),
    Rule("M07", keeps_check(m07_cte_target), modes=WRITE, name="UPDATE/DELETE through a CTE"),
    Rule("M06", keeps_check(m06_update_from), modes=WRITE, name="UPDATE .. FROM"),
    Rule("M10", m10_delete_from, modes=WRITE, name="DELETE .. FROM"),
    Rule("M09", m09_delete_without_from, targets=POSTGRES, modes=WRITE, name="DELETE without FROM"),
    Rule("M11", m11_joined_source, modes=WRITE, name="joined source of MERGE"),
    Rule("M12", keeps_check(m12_by_source), modes=WRITE, name="MERGE BY SOURCE"),
    Rule("M13", keeps_check(m13_merge_actions), targets=ORACLE, modes=WRITE, name="MERGE matched clauses"),
    Rule("M11", m11_merge_oracle, targets=ORACLE, modes=WRITE, name="MERGE syntax"),
    Rule("K01", k01_create_table, modes=WRITE, name="CREATE TABLE types"),
    Rule("K02", k02_alter_column, modes=WRITE, name="ALTER COLUMN"),
    Rule("K01", k01_alter_lists, modes=WRITE, name="column lists of ALTER TABLE"),
    Rule("K03", k03_drop_if_exists, targets=ORACLE, modes=WRITE, name="DROP IF EXISTS"),
    Rule("K04", k04_create_index, modes=WRITE, name="CREATE INDEX"),
    Rule("K07", k07_create_sequence, modes=WRITE, name="CREATE SEQUENCE AS type"),
    Rule("M05", m05_cte_into_queries, modes=WRITE, name="WITH before a write"),
]

PREPASS_RULES = [
    Rule("M07", prepass_derived_target, name="UPDATE/DELETE of a derived table"),
    Rule("M04", prepass_delete_output, name="DELETE .. OUTPUT"),
    Rule("K04", prepass_clustered, name="PRIMARY KEY CLUSTERED"),
    Rule("K04", prepass_storage, name="storage clauses"),
    Rule("K01", prepass_real, name="real as float(24)"),
    Rule("K01", prepass_with_values, name="ADD .. DEFAULT .. WITH VALUES"),
]

GENERATOR_ORACLE = {
    exp.Returning: _oracle_returning,
    OracleMatchedUpdate: _oracle_matched,
    DdlAlterColumn: _oracle_alter_column,
    DdlColumnList: _oracle_column_list,
    PlsqlDropIfExists: _oracle_drop_if_exists,
}
GENERATOR_POSTGRES = {
    DdlAlterColumn: _pg_alter_column,
    exp.IndexParameters: _pg_index_parameters,
    exp.Merge: _pg_merge,
}
GENERATOR_METHODS = {}
