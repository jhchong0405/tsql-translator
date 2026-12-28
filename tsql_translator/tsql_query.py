"""Query-structure and text-semantics rules of the T-SQL translator: Q and T.

Steps: P10 (``QUERY_RULES``: Q01-Q22) and P11 (``TEXT_RULES``: T01-T06, then ``ORDER_RULES``). The B05/B06 hint and
OPTION removal and the R15 refusal are in ``tsql_structure``. The corpus cases (tests/tsql_corpus/query.json and
select.json) hold the proof of each form.

Q rules (P10, whole-statement rules in this order, because later rules need the shape the earlier ones make):

* Q20 / Q21 ``INFORMATION_SCHEMA`` views and ``sys.*`` views become derived tables over the target dictionary
  (``tsql_catalogue``); Q22 the metadata functions (``OBJECT_ID``, ``DB_NAME()``, ``@@VERSION`` ..). The
  shim nodes carry ``meta["tsql_shim"]`` (the T rules leave them alone) and ``meta["tsql_raw"]`` (the rename pass
  writes them as made). PostgreSQL also has the constraint views KEY_COLUMN_USAGE, TABLE_CONSTRAINTS,
  REFERENTIAL_CONSTRAINTS and CONSTRAINT_COLUMN_USAGE, built from pg_constraint with the SQL Server rows (Oracle
  refuses them, R32). ``OBJECT_ID`` without a type finds the object of the table namespace first. ``SCHEMA_NAME(id)``
  reads the schema id of the sys.schemas shim; ``SUSER_NAME(id)`` / ``SUSER_SNAME(sid)`` are refused (R25). W07,
  also for a metadata function that the target keeps as written.
* Q15 named ``WINDOW``, Q16 ``WITH ROLLUP / CUBE`` and ``GROUP BY ALL``, Q17 ``GROUPING_ID`` (PostgreSQL), Q06
  ``ORDER BY (SELECT NULL)`` (Oracle), Q13 ``PERCENTILE_* .. OVER`` and Q14 ``IGNORE NULLS``, Q18 PIVOT,
  Q19 UNPIVOT, Q10 CTEs (R26), Q12 set-operation precedence, Q11 ``EXCEPT`` -> ``MINUS`` (Oracle), Q04 the check of
  each row count, Q02 ``TOP n PERCENT``, Q03 ``TOP n WITH TIES``, Q04 ``TOP (subquery)`` and non-literal OFFSET / FETCH
  counts, Q05 TOP in a UNION branch (Oracle), Q09 derived-table column lists (Oracle, R29), Q04 repeated names under a
  row limit (Oracle), Q08 ``VALUES`` tables, Q07 the condition of a FULL JOIN (PostgreSQL) and APPLY (Oracle), Q09
  aggregates beside a subquery (Oracle), and Q01 ``FROM DUAL`` (Oracle) last.

Column references that a P10 rule makes have no node number: the pipeline numbers and types the new nodes after
P10, and the rename pass then writes them like the user's names (``_ref``, and ``user_ref`` for a name of the user).

T rules (P11): ``rc.text_rules`` is the "SQL Server text rules" switch (on by default in Read, always on in
Write, where the text comparisons are also M08). With the switch off, a text comparison, ORDER BY, GROUP BY or
DISTINCT adds W02 and is left as it is.

* T05 (whole statement, first): GROUP BY, DISTINCT, UNION and window PARTITION BY keys of text become
  ``UPPER(RTRIM(x))`` (``RTRIM(x)`` under a case-sensitive COLLATE); a select item, HAVING, ORDER BY or window
  reference to a merged key shows ``MIN(x)`` (a key inside ROLLUP / CUBE / GROUPING SETS: ``CASE WHEN
  GROUPING(<key>) = 1 THEN NULL ELSE MIN(x) END``), also an outer reference in a correlated subquery (PostgreSQL).
  ``*`` of a select that merges rows is expanded from its sources (a table function there is refused, R25). A
  DISTINCT select with a window or subquery item becomes the derived table ``u_`` of a GROUP BY select; the deepest
  select is merged first. EXCEPT / INTERSECT with text columns: ``SELECT MIN(u_.a) .. FROM (<left>) u_ WHERE EXISTS
  (SELECT UPPER(RTRIM(u_.a)) EXCEPT|INTERSECT <right, folded>) GROUP BY UPPER(RTRIM(u_.a))``. A set-operation column
  without a name gets ``c<n>_``. W03.
* T03 (whole statement): a set operation whose ORDER BY sorts text is wrapped (``SELECT <names> FROM (..) u_ ORDER
  BY ..``) so that the sort key can be an expression.
* T06 ``COLLATE``: ``*_CS_*``, ``*_BIN``, ``*_BIN2`` are dropped and mark the expression case-sensitive (trailing
  spaces are still ignored); an order (ORDER BY, <, >, BETWEEN, MIN, MAX) under ``*_CS_*`` is refused (R30: SQL
  Server sorts 'a' < 'B' < 'b' there), and so is one under a ``*_CI_*`` collation of another language; ``*_CI_*``
  marks it case-insensitive (also with the switch off); DATABASE_DEFAULT is dropped; other collations, Turkish and
  Azeri ``*_CI_*`` and accent-insensitive ones are refused (R30). A column of a derived table, a CTE or a set
  operation has the collation of the output that it reads; two collations in one comparison are refused (Msg 468).
* T02 text ``=``, ``<>``, ``<``, ``>``, IN (lists and subqueries), BETWEEN, ANY/ALL, simple CASE, NULLIF,
  IS [NOT] DISTINCT FROM and ``COUNT(DISTINCT x)``: both sides ``UPPER(RTRIM(..))`` (literals folded at translation
  time when ASCII); ``column = 'literal'`` in a WHERE or ON keeps the index: ``(col LIKE 'pai%' OR .. the case
  variants of the first three characters) AND UPPER(RTRIM(col)) = 'PAID'`` (catalogue columns only). W03 for a
  column-to-column comparison.
  An operand of unknown type against a date-like or number-like literal (``'2024-03-02'``, ``'5'``) is no text
  evidence: Read leaves it as written. In Write, a comparison whose operands have no known type is refused (R19).
  An IN list of more than 1,000 items is split on Oracle. A Unicode constant whose letters SQL Server compares
  without width or kana type gives W25, or R25 against another constant.
  An order (``<``, ``>``, BETWEEN, ``> ALL`` / ``ANY``) compares the T03 sort keys of both sides, so that a filter
  and an ORDER BY of the same column agree, as on SQL Server ('Ébène' sorts with E, punctuation before the
  letters). IN / ANY / ALL subqueries fold every branch of a set operation. Oracle: RTRIM of an all-blank value is
  NULL, so every RTRIM is ``NVL2(x, NVL(RTRIM(x), ' '), NULL)`` there (``_rtrim``).
* T01 LIKE with T-SQL patterns: single-character sets become LIKE with ``ESCAPE
  '\\'``, real sets a regular expression (``REGEXP_LIKE(x, '^..$', 'cn')`` / ``x ~ '^..$'``), an unclosed ``[``
  never matches, a varchar match expression ignores its trailing blanks (also before an empty pattern: ``x LIKE
  ''`` matches the all-blank values; every rewritten form is UNKNOWN for a NULL value, as the LIKE), ``[]`` or a
  trailing escape character is refused (R27); with T02 the match is case-insensitive (``UPPER(x) LIKE 'PAT'`` or
  the regex flag ``i`` / ``~*``). W05 for a range or a non-literal pattern.
* T03 ORDER BY (also window and WITHIN GROUP ORDER BY) of text, in its own walk (``ORDER_RULES``) after the other T
  rules, so that a position or an output name sorts the changed select item; trailing blanks removed: Oracle
  ``NLSSORT(RTRIM(x), 'NLS_SORT=UCA0700_DUCET_CI_VN')``, PostgreSQL ``LOWER(RTRIM(x)) COLLATE "und-x-icu"``
  (``LOWER(RTRIM(x))`` with W25 when the database has no ``und-x-icu``: ``Options.icu_collations``); a ``*_BIN`` /
  ``*_BIN2`` key ``NLSSORT(RTRIM(x), 'NLS_SORT=BINARY')`` / ``RTRIM(x) COLLATE "C"``. W03.
* T04 ``MIN`` / ``MAX`` of text by the T03 key, the binary-smallest value of a tie shown: Oracle ``MIN(x) KEEP
  (DENSE_RANK FIRST|LAST ORDER BY <T03 key>)`` (W25), PostgreSQL ``(array_agg(x ORDER BY <T03 key> [DESC], x
  COLLATE "C") FILTER (WHERE x IS NOT NULL))[1]``; in a window ``MIN(x COLLATE "en-US-x-icu")`` (without that
  collation: W25).

Rule interface: ``tsql_base.Rule``. This module registers the generator methods ``("oracle", "lateral_sql")`` (Q07) and
``("oracle", "set_operation")`` (Q11).

Steps P2 to P15: see ``tsql.py``.
"""

from sqlglot import exp

from . import tsql_strings
from .tsql_base import Rule
from .tsql_catalogue import q20_information_schema, q21_sys_views, q22_metadata_functions
from .tsql_collation import (COMPARED, UUID_ORDER_NODES, l05_trailing_bytes, t01_empty_subjects, t02_approx_distinct,
                             t02_compare, t02_long_list, t02_unicode_columns, t02_unicode_letters, t03_order,
                             t03_outer_order,
                             t03_set_operation_order, t03_uuid_order, t04_min_max, t05_merged_groups,
                             t05_outer_aggregates, t05_outer_keys, t06_collate, t06_source_collations)
from .tsql_like import t01_like, t02_like
from .tsql_literals import l04_long_literal
from .tsql_pivot import q18_pivot, q19_unpivot
from .tsql_rows import (_oracle_lateral, _oracle_set_operation, q01_from_dual, q01_star_without_from, q02_top_percent,
                        q03_top_ties, q04_limited_names, q04_row_counts, q04_top_expression, q05_branch_order,
                        q05_union_branch_top, q07_apply, q07_full_join, q07_source_types, q08_values_table,
                        q09_aggregates_beside_subqueries, q09_derived_columns, q10_recursive_cte, q11_except,
                        q12_set_precedence)
from .tsql_windows import (q06_order_by_select_null, q13_percentile_over, q14_ignore_nulls, q14_ignore_nulls_offset,
                           q15_window_clause, q16_with_rollup, q17_grouping_id)


# -- registration --------------------------------------------------------------------------------------------------

QUERY_RULES = [
    Rule("Q05", q05_branch_order, name="TOP in a UNION branch"),
    Rule("Q07", q07_source_types, name="column types of APPLY sources"),
    Rule("Q20", q20_information_schema, name="INFORMATION_SCHEMA views"),
    Rule("Q21", q21_sys_views, name="sys catalog views"),
    Rule("Q22", q22_metadata_functions, name="metadata functions"),
    Rule("Q15", q15_window_clause, name="named WINDOW"),
    Rule("Q16", q16_with_rollup, name="WITH ROLLUP / CUBE"),
    Rule("Q17", q17_grouping_id, targets=("postgres",), name="GROUPING_ID"),
    Rule("Q06", q06_order_by_select_null, targets=("oracle",), name="ORDER BY (SELECT NULL)"),
    Rule("Q13", q13_percentile_over, name="PERCENTILE .. OVER"),
    Rule("Q14", q14_ignore_nulls_offset, name="IGNORE NULLS offset"),
    Rule("Q14", q14_ignore_nulls, targets=("postgres",), name="IGNORE NULLS"),
    Rule("Q18", q18_pivot, name="PIVOT"),
    Rule("Q19", q19_unpivot, name="UNPIVOT"),
    Rule("Q10", q10_recursive_cte, name="recursive CTE"),
    Rule("Q12", q12_set_precedence, name="INTERSECT precedence"),
    Rule("Q11", q11_except, targets=("oracle",), name="EXCEPT as MINUS"),
    Rule("Q04", q04_row_counts, name="TOP / OFFSET / FETCH counts"),
    Rule("Q02", q02_top_percent, name="TOP PERCENT"),
    Rule("Q03", q03_top_ties, name="TOP WITH TIES"),
    Rule("Q04", q04_top_expression, name="TOP / OFFSET / FETCH expressions"),
    Rule("Q05", q05_union_branch_top, targets=("oracle",), name="TOP in a UNION branch"),
    Rule("Q09", q09_derived_columns, targets=("oracle",), name="derived-table column list"),
    Rule("Q04", q04_limited_names, targets=("oracle",), name="repeated names under a row limit"),
    Rule("Q08", q08_values_table, name="VALUES table"),
    Rule("Q07", q07_full_join, targets=("postgres",), name="FULL JOIN condition"),
    Rule("Q07", q07_apply, targets=("oracle",), name="CROSS / OUTER APPLY"),
    Rule("Q09", q09_aggregates_beside_subqueries, targets=("oracle",), name="aggregates beside a subquery"),
    Rule("Q01", q01_star_without_from, name="SELECT * without FROM"),
    Rule("Q01", q01_from_dual, targets=("oracle",), name="FROM DUAL"),
]

def x09_national_results(root, rc):
    """X09 of the conversion owner on the Oracle results of the final text step
    (``tsql_strings.x09_national_results``)."""
    return tsql_strings.x09_national_results(root, rc)


TEXT_RULES = [
    Rule("X09", x09_national_results, targets=("oracle",), name="national results"),
    Rule("L05", l05_trailing_bytes, name="binary constants with 0x00 at the end"),
    Rule("T06", t06_source_collations, name="COLLATE of a source column"),
    Rule("T03", t03_outer_order, name="ORDER BY after a query in parentheses"),
    Rule("T01", t01_empty_subjects, targets=("oracle",), name="LIKE of a value that can be ''"),
    Rule("T05", t05_outer_aggregates, targets=("oracle",), name="aggregate of an outer query"),
    Rule("T02", t02_unicode_columns, name="width and kana of Unicode constants"),
    Rule("T05", t05_merged_groups, name="merged text groups"),
    Rule("T03", t03_set_operation_order, name="text ORDER BY of a set operation"),
    Rule("T06", t06_collate, nodes=(exp.Collate,), name="COLLATE"),
    Rule("T02", t02_unicode_letters, nodes=COMPARED + (exp.Like,), name="width and kana of Unicode constants"),
    Rule("T02", t02_compare, nodes=COMPARED, name="SQL Server text rules"),
    Rule("T02", t02_approx_distinct, nodes=(exp.Anonymous,), targets=("oracle",), name="APPROX_COUNT_DISTINCT"),
    Rule("T02", t02_long_list, nodes=(exp.In,), targets=("oracle",), name="IN list over 1,000 items"),
    Rule("T01", t01_like, nodes=(exp.Like, exp.Escape), name="LIKE patterns"),
    Rule("T02", t02_like, nodes=(exp.Like, exp.Escape), name="SQL Server text rules"),
    Rule("T03", t03_uuid_order, nodes=UUID_ORDER_NODES, name="uniqueidentifier order"),
    Rule("T04", t04_min_max, nodes=(exp.Min, exp.Max), name="MIN / MAX of text"),
]
ORDER_RULES = [
    Rule("T05", t05_outer_keys, targets=("oracle",), name="merged key in a subquery"),
    Rule("T03", t03_order, nodes=(exp.Ordered,), name="text ORDER BY"),
    Rule("L04", l04_long_literal, nodes=(exp.Literal, exp.National), targets=("oracle",),
         name="text literals over 4,000 bytes"),
]

GENERATOR_ORACLE = {}
GENERATOR_POSTGRES = {}
GENERATOR_METHODS = {
    ("oracle", "lateral_sql"): _oracle_lateral,
    ("oracle", "set_operation"): _oracle_set_operation,
}
