"""Number, conversion, bit, NULL-function and string rules of the T-SQL translator: X and S.

Step: P9 (``EXPR_RULES``: X01-X30 and S01-S25, deepest node first, before the D and O rules of the same walk).
``LITERAL_RULES`` (P8) marks the queries with one group (X03); the literal folds of X07, X12, X15, X17, S01, S02 and
S18 need the type of the other operand or of the conversion, so they run in P9 inside their rule (the '' folds of L06
stay in ``tsql_literals``). ``PREPASS_RULES`` (P2) has one S14 edit: ``(SELECT .. FOR XML PATH(''), TYPE).value('.', ..)``
becomes ``TSQL_XML_VALUE((SELECT ..), '.', ..)``, because SQLGlot reads the ``.value`` method call by turning every
column of the subquery into a bare identifier.

What this module holds besides the rules:

* ``sql_type(node)``: the T-SQL type of an expression. It starts from the pipeline type (``tsql_base.tsql_type``)
  and corrects the places where SQLGlot's ``annotate_types`` differs from SQL Server: numeric literals (``2.0`` is
  decimal(2,1), not float; an integer literal is decimal(digits, 0) in decimal arithmetic), AVG and SUM, POWER
  (decimal(38,s)), the precision and scale of decimal ``+ - * / %``, ISNULL, CASE and COALESCE, string functions
  (a char(n) argument gives varchar(n), measured on SQL Server 2022), and the columns of a derived table, a CTE or
  VALUES (``derived_column_type``: the type of the source item; a UNION or VALUES the union of its branches; a
  recursive CTE its anchor member; SQLGlot types AVG and ROUND there as float).
* ``to_text(node, rc)``: X10, the SQL Server text of a value (decimal keeps its scale, money 2 decimals, float style
  0, datetime ``Mon dd yyyy hh:miAM``, datetime2(n) n digits, bit 1/0, uniqueidentifier upper case) for CONCAT,
  ``+``, STRING_AGG, LEN/LEFT/REPLACE of a non-text value and ``CAST(x AS varchar)``.
* ``avg_scale(arg_type)``: X04 for other modules. X03/X04 leave an AVG or a SUM inside PIVOT to Q18 (Oracle PIVOT
  needs a bare aggregate); Q18 applies them per pivot cell (tsql_pivot._pivot_cell, through the registered X03 / X04
  rules).
* the warning-only rule ``W01``: on Oracle a string function that reads a nullable text column or
  can return '' (Oracle shows NULL there) adds W01.

Every node that a rule makes is marked with ``meta["tsql_raw"]`` (on that node only, never on the user's nodes
inside it) and ``meta["tsql_made"]`` (the rule id): the rename pass writes it as made, the later rules of the walk
skip it, and the T rules can tell a comparison that a rule made (``UPPER(TRIM(s)) = 'TRUE'``, ``pat = ''``, marked
``"cmp"``) from a comparison of the user. A made text result carries its T-SQL type (``varchar(n)``), so that the T
rules of P11 apply the SQL Server text rules to it. X11 builds its Oracle NULL test from the NULL class of each
operand (``NULL_CLASSES``), read from these marks first: ``meta["tsql_strict"]`` True says that the T-SQL value is
NULL exactly when one of its arguments is NULL (the search goes on into the node), and ``meta["tsql_null_when"]``
adds the extra NULL condition of such a node (REPLICATE with a computed count: n < 0); a made node that can be NULL
for a non-NULL argument (TRY_CAST of text, QUOTENAME over 128 characters) has ``tsql_strict`` False and is its own
NULL test; ``meta["tsql_nonnull"]`` marks a value that is never NULL (CONCAT, CONCAT_WS). ``meta["tsql_outer_null"]``
marks a column on the NULL side of an outer join: X11 tests it also when the catalogue says NOT NULL.
``meta["tsql_group_null"]`` marks a use of a GROUP BY item (the parentheses around it when it is not a column): X11
tests the item itself, and always for an item of ROLLUP, CUBE or GROUPING SETS (True). An X11 chain
keeps the condition that it tested in ``meta["tsql_null_cond"]``: a chain inside another chain (through RIGHT, LTRIM
..) is tested by that condition, never by a walk into its CASE; a predicate of the user inside a made node (the WHEN of
an IIF) is never a NULL value. On PostgreSQL a char(n) value that a string function, CAST AS varchar or STRING_AGG
reads is padded again (``x11_char_reader``; bpchar becomes text without its blanks there).

Interfaces with other modules: S22 under CROSS APPLY keeps the ``exp.Lateral`` node (only its ``this`` changes), so
the APPLY is written by Q07's ``lateral_sql`` hook of ``tsql_query`` (SQLGlot alone writes ``INNER JOIN LATERAL``
without ON on Oracle: ORA-00905). S16 leaves FORMAT of a date value (``exp.TimeToStr``, ``exp.NumberToStr`` with a date)
to the D rules, except a culture that ``format_culture`` does not know: R36. S23's ORDER BY form
is typed text, so T03 can add its sort key to it.

The class cases (``tools/tsql_funcs_cases.py``, funcs cases ``*``) prove the tables of this
module (NULL_CLASSES, the text plan of the target finalizer, the decimal union of ``_precedence_type``,
DECIMAL_TEXT, ISNUMERIC_MONEY) against SQL Server 2022 on Oracle XE 18c and PostgreSQL 16. The edge pass
(``tsql_edges``) converts the first-type values of ISNULL and LAG through the conversion owner.

Rule interface: ``tsql_base.Rule``.

Steps P2 to P15: see ``tsql.py``.
"""

from sqlglot import exp

from .tsql_arguments import x12_isnull, x13_lag_default, x13_lag_offset, x27_choose
from .tsql_arithmetic import (DECIMAL_CAP_STEPS, FLOAT_AGGREGATES, PG_UNDERFLOW_STEPS, x01_int_division,
                              x02_decimal_cap, x02_decimal_division, x02_decimal_scale, x02_money_product,
                              x02_sequence_scale, x03_avg_int, x03_keep_one_group, x03_mark_one_group, x03_sum_int,
                              x04_avg_decimal, x05_float_exit, x05_int_arith, x05_log, x05_money_arith, x05_ntile,
                              x05_pg_float_avg, x05_pg_underflow, x05_prepass_real,
                              x05_rank_fraction, x05_real_aggregate, x05_real_function, x05_real_operands,
                              x05_smallmoney_arith, x30_greatest_least)
from .tsql_assign import x06_into_int, x15_into_bit, x24_newid
from .tsql_base import ARITHMETIC, CASTS, COMPARISONS, ORACLE, POSTGRES, Rule
from .tsql_bits import x15_compare_bit
from .tsql_casts import _lowering, x00_decimal_operands, x00_money_literal
from .tsql_concat import (CHAR_READERS, x11_char_branches, x11_char_reader, x11_string_plus, x14_text_number,
                          x14_text_operand)
from .tsql_math import (BIT_FUNCTION_NODES, NUMBER_RESULT_NODES, x18_round_float, x19_round_truncate,
                        x20_bit_function, x20_int_function, x20_number_result, x20_power, x21_angle, x21_arc_domain,
                        x21_atan2, x21_cot, x21_pi, x21_sign, x22_mod_zero, x23_rand, x25_stdev,
                        x26_approx_count_distinct, x28_isnumeric)
from .tsql_number_format import s16_format, s17_str
from .tsql_numbers import (oracle_cast_sql, oracle_literal_sql, oracle_minus_sql, pg_cast_sql,
                           postgres_literal_sql)
from .tsql_setops import x10_derived_types, x29_union_types
from .tsql_strings import (BINARY_READERS, NO_TARGET_NODES, TEXT_FUNCTIONS, postgres_string_agg_sql, s01_len,
                           s02_datalength, s02_utf8_cast, s03_charindex, s04_patindex, s05_pg_int_counts, s05_substring,
                           s06_left_right, s07_replace, s08_stuff, s09_replicate, s10_grouped_reverse, s10_reverse,
                           s11_trim_set, s12_concat, s13_concat_ws, s14_prepass_xml_value, s14_string_agg,
                           s14_stuff_idiom, s14_xml_items, s15_quotename, s18_ascii, s18_char, s19_nchar,
                           s19_surrogate_pairs, s19_unicode, s20_soundex, s21_translate, s22_string_split,
                           s23_clob_cast, s23_clob_compare, s23_clob_group, s23_clob_order, s24_string_escape,
                           s25_binary_argument, s25_no_target_function, text_argument, w01_text_data)
from .tsql_text import x11_mark_outer_null

LITERAL_RULES = [Rule("X03", x03_mark_one_group, name="AVG and SUM of int")]


PREPASS_RULES = [Rule("S14", s14_prepass_xml_value, name="STRING_AGG"),
                 Rule("X05", x05_prepass_real, name="CAST to a number type")]


# P9: the whole-statement rule (X11 outer-join marks) first; then deepest node first, and for one node the rules run
# in this order (W01 first: it reads the node before an S rule replaces it; X14 before X01/X02/X22: the text side is
# converted before the division is typed).
EXPR_RULES = [
    Rule("S10", s10_grouped_reverse, targets=ORACLE, name="REVERSE"),
    Rule("S14", s14_xml_items, name="STRING_AGG"),
    Rule("S19", s19_surrogate_pairs, name="NCHAR, UNICODE"),
    Rule("X10", x10_derived_types, name="derived column types"),
    Rule("X29", x29_union_types, name="union type of a set operation"),
    Rule("X14", x14_text_operand, name="varchar against a number"),
    Rule("X05", x05_real_operands, nodes=COMPARISONS + ARITHMETIC + (exp.In, exp.Between, exp.Nullif, exp.Case),
         targets=POSTGRES, name="CAST to a number type"),
    Rule("X05", x05_real_aggregate, nodes=FLOAT_AGGREGATES + (exp.Anonymous,), name="CAST to a number type"),
    Rule("X05", x05_real_function, nodes=(exp.Func,), name="CAST to a number type"),
    Rule("X11", x11_mark_outer_null, targets=ORACLE, name="string +"),
    Rule("X05", x05_int_arith, name="CAST to a number type"),
    Rule("X05", x05_money_arith, name="CAST to a number type"),
    Rule("X05", x05_log, name="CAST to a number type"),
    Rule("X05", x05_float_exit, targets=ORACLE, name="CAST to a number type"),
    Rule("X05", x00_decimal_operands, targets=POSTGRES, name="CAST to a number type"),
    Rule("X11", x11_char_reader, nodes=CHAR_READERS, targets=POSTGRES, name="string +"),
    Rule("X11", x11_char_branches, nodes=(exp.Coalesce, exp.Case, exp.If, exp.Anonymous), name="string +"),
    Rule("S25", s25_binary_argument, nodes=BINARY_READERS, name="functions without a target"),
    Rule("W01", w01_text_data, nodes=TEXT_FUNCTIONS, targets=ORACLE, name="'' data on Oracle"),
    # conversions
    Rule("S02", s02_utf8_cast, nodes=CASTS, name="DATALENGTH"),
    Rule("X05", x00_money_literal, nodes=(exp.Literal,), name="CAST to a number type"),
    Rule("S23", s23_clob_cast, nodes=CASTS, targets=ORACLE, name="CLOB columns"),
    Rule("X17", _lowering("X17"), nodes=CASTS, name="CAST to bit"),
    Rule("X05", _lowering("X05"), nodes=CASTS, name="CAST to a number type"),
    Rule("X07", _lowering("X07"), nodes=CASTS, name="CAST(text AS INT)"),
    Rule("X08", _lowering("X08"), nodes=CASTS, name="TRY_CAST of text"),
    Rule("X24", _lowering("X24"), nodes=CASTS, name="NEWID"),
    Rule("X09", _lowering("X09"), nodes=CASTS, name="CAST to varchar"),
    Rule("X05", x05_smallmoney_arith, nodes=(exp.Add, exp.Sub, exp.Mul, exp.Div), name="CAST to a number type"),
    # mixed operand types and arithmetic
    Rule("X14", x14_text_number, nodes=(exp.Mul, exp.Sub, exp.Div, exp.Mod), name="varchar against a number"),
    Rule("X02", x02_sequence_scale, nodes=(exp.Div, exp.Mul, exp.Add, exp.Sub), name="decimal division scale"),
    Rule("X01", x01_int_division, nodes=(exp.Div,), targets=ORACLE, name="int / int truncates"),
    Rule("X02", x02_decimal_division, nodes=(exp.Div,), name="decimal division scale"),
    Rule("X02", x02_decimal_scale, nodes=(exp.Mul, exp.Add, exp.Sub), name="decimal division scale"),
    Rule("X02", x02_money_product, nodes=(exp.Mul,), name="decimal division scale"),
    Rule("X02", x02_decimal_cap, nodes=DECIMAL_CAP_STEPS, name="decimal division scale"),
    Rule("X22", x22_mod_zero, nodes=(exp.Mod,), targets=ORACLE, name="% by zero raises"),
    Rule("X11", x11_string_plus, nodes=(exp.Add,), name="string +"),
    Rule("X15", x15_compare_bit, nodes=(exp.EQ, exp.NEQ, exp.In, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between,
                                           exp.Nullif, exp.Case, exp.NullSafeEQ, exp.NullSafeNEQ),
         name="bit literals"),
    Rule("S23", s23_clob_compare, nodes=(exp.EQ, exp.NEQ), targets=ORACLE, name="CLOB columns"),
    Rule("X12", x12_isnull, nodes=(exp.Coalesce,), name="ISNULL keeps the first type"),
    Rule("X13", x13_lag_offset, nodes=(exp.Lag, exp.Lead), targets=POSTGRES, name="LAG/LEAD default type"),
    Rule("X13", x13_lag_default, nodes=(exp.Lag, exp.Lead), name="LAG/LEAD default type"),
    Rule("X05", x05_rank_fraction, nodes=(exp.Window,), targets=ORACLE, name="CAST to a number type"),
    Rule("X05", x05_ntile, nodes=(exp.Window,), targets=POSTGRES, name="CAST to a number type"),
    Rule("X03", x03_avg_int, nodes=(exp.Avg, exp.Window), name="AVG and SUM of int"),
    Rule("X03", x03_sum_int, nodes=(exp.Sum, exp.Window), name="AVG and SUM of int"),
    Rule("X04", x04_avg_decimal, nodes=(exp.Avg, exp.Window), name="AVG(decimal) scale"),
    Rule("X05", x05_pg_float_avg, nodes=(exp.Avg, exp.Window), targets=POSTGRES, name="CAST to a number type"),
    # numeric functions
    Rule("X20", x20_bit_function, nodes=BIT_FUNCTION_NODES, name="POWER keeps the type of x"),
    Rule("X19", x19_round_truncate, nodes=(exp.Round,), name="ROUND(x, n, 1) truncates"),
    Rule("X18", x18_round_float, nodes=(exp.Round,), name="ROUND(float, n)"),
    Rule("X20", x20_power, nodes=(exp.Pow,), name="POWER keeps the type of x"),
    Rule("X20", x20_int_function, nodes=(exp.Ceil, exp.Floor, exp.Sign, exp.Round), name="POWER keeps the type of x"),
    Rule("X20", x20_number_result, nodes=NUMBER_RESULT_NODES, name="POWER keeps the type of x"),
    Rule("X30", x30_greatest_least, nodes=(exp.Greatest, exp.Least), name="GREATEST, LEAST"),
    Rule("X21", x21_pi, nodes=(exp.Pi,), targets=ORACLE, name="PI, COT, DEGREES"),
    Rule("X21", x21_cot, nodes=(exp.Cot,), name="PI, COT, DEGREES"),
    Rule("X21", x21_angle, nodes=(exp.Degrees, exp.Radians), name="PI, COT, DEGREES"),
    Rule("X21", x21_atan2, nodes=(exp.Atan2,), name="PI, COT, DEGREES"),
    Rule("X21", x21_sign, nodes=(exp.Sign,), targets=ORACLE, name="PI, COT, DEGREES"),
    Rule("X21", x21_arc_domain, nodes=(exp.Asin, exp.Acos), targets=POSTGRES, name="PI, COT, DEGREES"),
    Rule("X23", x23_rand, nodes=(exp.Rand,), name="RAND once per query"),
    Rule("X24", x24_newid, nodes=(exp.Uuid,), targets=ORACLE, name="NEWID"),
    Rule("X25", x25_stdev, nodes=(exp.Stddev, exp.Anonymous, exp.Window), name="STDEV, VAR"),
    Rule("X26", x26_approx_count_distinct, nodes=(exp.ApproxDistinct,), name="APPROX_COUNT_DISTINCT"),
    Rule("X27", x27_choose, nodes=(exp.Anonymous,), name="CHOOSE"),
    Rule("X28", x28_isnumeric, nodes=(exp.Anonymous,), name="ISNUMERIC"),
    Rule("X05", x05_pg_underflow, nodes=PG_UNDERFLOW_STEPS, targets=POSTGRES, name="CAST to a number type"),
    # string functions
    Rule("S01", s01_len, nodes=(exp.Length,), name="LEN"),
    Rule("S02", s02_datalength, nodes=(exp.Anonymous,), name="DATALENGTH"),
    Rule("S03", s03_charindex, nodes=(exp.StrPosition,), name="CHARINDEX"),
    Rule("S04", s04_patindex, nodes=(exp.Anonymous,), name="PATINDEX"),
    Rule("S05", s05_substring, nodes=(exp.Substring,), targets=ORACLE, name="SUBSTRING start <= 0"),
    Rule("S05", s05_pg_int_counts, nodes=(exp.Substring,), targets=POSTGRES, name="SUBSTRING start <= 0"),
    Rule("S06", s06_left_right, nodes=(exp.Left, exp.Right), name="LEFT, RIGHT"),
    Rule("S07", s07_replace, nodes=(exp.Replace,), name="REPLACE"),
    Rule("S14", s14_stuff_idiom, nodes=(exp.Stuff,), name="STRING_AGG"),
    Rule("S08", s08_stuff, nodes=(exp.Stuff,), name="STUFF"),
    Rule("S09", s09_replicate, nodes=(exp.Repeat, exp.Space), name="REPLICATE, SPACE"),
    Rule("S10", s10_reverse, nodes=(exp.Reverse,), targets=ORACLE, name="REVERSE"),
    Rule("S10", text_argument, nodes=(exp.Reverse,), targets=POSTGRES, name="REVERSE"),
    Rule("S11", text_argument, nodes=(exp.Upper, exp.Lower, exp.Trim), name="TRIM sets"),
    Rule("S11", s11_trim_set, nodes=(exp.Trim,), name="TRIM sets"),
    Rule("S12", s12_concat, nodes=(exp.Concat,), name="CONCAT"),
    Rule("S13", s13_concat_ws, nodes=(exp.ConcatWs,), name="CONCAT_WS"),
    Rule("S14", s14_string_agg, nodes=(exp.GroupConcat,), name="STRING_AGG"),
    Rule("S15", s15_quotename, nodes=(exp.Anonymous,), name="QUOTENAME"),
    Rule("S16", s16_format, nodes=(exp.NumberToStr, exp.TimeToStr), name="FORMAT"),
    Rule("S17", s17_str, nodes=(exp.Anonymous,), name="STR"),
    Rule("S18", s18_char, nodes=(exp.Chr,), name="CHAR, ASCII"),
    Rule("S18", s18_ascii, nodes=(exp.Ascii,), name="CHAR, ASCII"),
    Rule("S19", s19_nchar, nodes=(exp.Anonymous,), name="NCHAR, UNICODE"),
    Rule("S19", s19_unicode, nodes=(exp.Unicode,), name="NCHAR, UNICODE"),
    Rule("S20", s20_soundex, nodes=(exp.Soundex,), name="SOUNDEX"),
    Rule("S21", s21_translate, nodes=(exp.Translate,), name="TRANSLATE"),
    Rule("S22", s22_string_split, nodes=(exp.Table, exp.Lateral), name="STRING_SPLIT"),
    Rule("S23", s23_clob_group, nodes=(exp.Select,), targets=ORACLE, name="CLOB columns"),
    Rule("S23", s23_clob_order, nodes=(exp.Ordered,), targets=ORACLE, name="CLOB columns"),
    Rule("S24", s24_string_escape, nodes=(exp.Anonymous,), name="STRING_ESCAPE"),
    Rule("S25", s25_no_target_function, nodes=NO_TARGET_NODES, name="functions without a target"),
    Rule("X03", x03_keep_one_group, nodes=(exp.Select,), name="AVG and SUM of int"),
    # writes (the statement root is the last node of the walk)
    Rule("X06", x06_into_int, nodes=(exp.Insert, exp.Update, exp.Merge), modes=("write",),
         name="decimal into an int column"),
    Rule("X15", x15_into_bit, nodes=(exp.Insert, exp.Update, exp.Merge), modes=("write",), name="bit literals"),
]

GENERATOR_ORACLE = {exp.Cast: oracle_cast_sql, exp.Literal: oracle_literal_sql, exp.Neg: oracle_minus_sql}
GENERATOR_POSTGRES = {exp.Cast: pg_cast_sql, exp.TryCast: pg_cast_sql, exp.Literal: postgres_literal_sql,
                      exp.GroupConcat: postgres_string_agg_sql}
GENERATOR_METHODS = {}
