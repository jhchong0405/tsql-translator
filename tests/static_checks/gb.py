"""Static checks of the conversion owner: ``final_cast_check`` (no T-SQL CAST reaches the generator without the
lowered mark of the owner) and the table check (every census pair has an entry; ``_typed_cast_needed`` and
``_may_convert`` hold no type-pair logic of their own).

* ``owner_registration``: the CAST rules of ``tsql_expr.EXPR_RULES`` are S02 (it only refuses), S23 (Oracle CLOB) and
  the one owner ``lower_cast``, registered under the ids of its lowerings in the order of the base; every recipe of
  the table is a lowering of ``CONVERSION_RECIPES``, ``RECIPE_DATE`` or a recipe of ``tsql_convert``; only the owner
  functions read ``tsql_convert.lookup``.
* ``table_check``: every pair of ``tsql_convert.CENSUS`` (CAST and TRY_CAST, both targets) has an entry of the
  committed table, or is a pair that the seed leaves uncertified on purpose (it is then refused as not proven); each
  entry has the recipe of the seed or ``RECIPE_REFUSE`` (a measurement may only take a certification away).
* ``no_pair_logic``: ``_typed_cast_needed`` and ``_may_convert`` read no type kind, rank or type class (an AST scan)
  and ask the owner (``assign_needs_cast``, ``assign_converts``).
* ``assign_decisions``: the "assign" decisions of the table equal the decisions of the base ``_typed_cast_needed`` (a
  frozen copy here) on the census types, except the conversions that the table adds (a float into decimal or money, a
  source wider than money or smallmoney) and the time column (the base wrote no CAST into time).
* ``conversion_forms``: the forms of Q4, Q5, Q6, Q7, V1 and of the judges, read and write, on both targets.
* ``negative_controls``: a table without one entry refuses its form; an empty table refuses every typed conversion; a
  disabled lowering leaves its CAST unlowered and ``final_cast_check`` refuses it (and without the final check the
  native CAST would pass: the check is what refuses).
* ``pg_cast_hook``: the PostgreSQL generator writes a CAST of a boolean value to a number type through INT, and leaves
  a CAST of an integer value as it is.
"""

import ast
import re
from types import SimpleNamespace

from . import source_index
from .gq import required_verdict
from .helpers import refused, sql_of


def _refusal(result):
    return None if result.ok else (result.refusal.id, result.refusal.message)


def owner_registration(env):
    from sqlglot import exp

    from tsql_translator import tsql_convert
    from tsql_translator import tsql_expr
    from tsql_translator import tsql_base
    from tsql_translator import tsql_casts
    from tsql_translator import tsql_concat
    from tsql_translator import tsql_numbers
    casts = set(tsql_base.CASTS)
    found = [(r.id, r.fn.__name__) for r in tsql_expr.EXPR_RULES if casts & set(r.nodes or ())
             and r.fn is not tsql_concat.x11_char_reader]
    want = [("S02", "s02_utf8_cast"), ("S23", "s23_clob_cast")] + [
        (rid, "lower_cast_%s" % rid.lower()) for rid in tsql_casts.LOWERING_IDS]
    env.check("the CAST rules of tsql_expr.EXPR_RULES are S02 (a refusal), S23 and the conversion owner lower_cast "
              "under the ids of its lowerings, in the order of the base (X11 x11_char_reader pads a char value that a "
              "CAST reads; it lowers no conversion)", found == want, found)
    ids = {rid for rid, _ in tsql_casts.CONVERSION_RECIPES.values()}
    env.check("every lowering of the owner has a registration (X05, X07, X08, X09, X17, X24)",
              ids == set(tsql_casts.LOWERING_IDS), sorted(ids))
    names = set(tsql_convert.LOWERINGS) - {tsql_convert.RECIPE_DATE}
    env.check("tsql_convert.LOWERINGS (but the D rules) are the keys of tsql_casts.CONVERSION_RECIPES",
              names == set(tsql_casts.CONVERSION_RECIPES), sorted(names ^ set(tsql_casts.CONVERSION_RECIPES)))
    readers = []
    for node in (n for name in source_index.modules() for n in ast.walk(source_index.tree_of(name))):
        if isinstance(node, ast.FunctionDef):
            for inner in ast.walk(node):
                if isinstance(inner, ast.Attribute) and inner.attr == "lookup" and isinstance(inner.value, ast.Name) \
                        and inner.value.id == "tsql_convert":
                    readers.append(node.name)
    env.check("only the owner functions read the conversion table (_conversion, _assign_entry, and lookup of the edge "
              "pass)", sorted(set(readers)) == ["_assign_entry", "_conversion", "lookup"], sorted(set(readers)))
    env.check("tsql_expr registers the PostgreSQL cast hook for bit and boolean (CAST and TRY_CAST)",
              tsql_expr.GENERATOR_POSTGRES.get(exp.Cast) is tsql_numbers.pg_cast_sql
              and tsql_expr.GENERATOR_POSTGRES.get(exp.TryCast) is tsql_numbers.pg_cast_sql)


def table_check(env):
    from tsql_translator import tsql_convert
    env.check("the committed tsql_convert_allow.py loads (%s)" % (tsql_convert.ALLOW_PROBLEM or "no problem"),
              tsql_convert.ALLOW_PROBLEM is None, tsql_convert.ALLOW_PROBLEM)
    missing, unknown = [], []
    for engine in tsql_convert.TARGETS:
        for source in tsql_convert.CENSUS:
            for target in tsql_convert.CENSUS:
                for syntax in ("cast", "try_cast"):
                    entry = next((found for found in (tsql_convert.lookup(source, target, engine, "read", syntax,
                                                                          shape=shape)
                                                      for shape in tsql_convert.SHAPES) if found is not None), None)
                    seeded = tsql_convert._seed_cast(source, target, syntax == "try_cast")
                    if entry is None and seeded is not None:
                        missing.append((source, target, engine, syntax))
    env.check("every census pair (%d types, CAST and TRY_CAST, both targets) has an entry (of any shape), or the seed "
              "leaves it uncertified on purpose" % len(tsql_convert.CENSUS), not missing, missing[:8])
    seed = {c.key: c for c in tsql_convert.seed_conversions()}
    for key, entry in tsql_convert.CONVERSIONS.items():
        if entry.recipe not in tsql_convert.RECIPES:
            unknown.append((key, entry.recipe))
        elif key in seed and entry.recipe not in (seed[key].recipe, tsql_convert.RECIPE_REFUSE):
            unknown.append((key, entry.recipe, seed[key].recipe))
    env.check("every entry has a recipe of tsql_convert.RECIPES, the recipe of the seed or RECIPE_REFUSE",
              not unknown, unknown[:6])
    later = [c.key for c in tsql_convert.CONVERSIONS.values()
             if c.recipe == tsql_convert.RECIPE_LATER and c.syntax != "assign"]
    env.check("RECIPE_LATER is an assign entry only", not later, later[:4])


READ_TYPE_NAMES = {"kind", "kind_of", "_kind_from", "written_kind", "_type_clash", "INT_RANK", "NUMBER_KINDS",
                   "INTO_TEXT_KINDS", "NUMERIC_KINDS", "UNION_CAST_KINDS", "T", "_fraction_digits", "derived_column_type",
                   "_clock", "_precedence_type", "fraction_digits", "is_real", "EXACT_NUMBER_KINDS",
                   "NUMBER_OR_BIT_KINDS"}


def no_pair_logic(env):
    for name, owner in (("_typed_cast_needed", "assign_needs_cast"), ("_may_convert", "assign_converts")):
        function = source_index.function(name)
        env.check("tsql_assign.%s exists" % name, function is not None)
        if function is None:
            continue
        names = {n.id for n in ast.walk(function) if isinstance(n, ast.Name)}
        attributes = {n.attr for n in ast.walk(function) if isinstance(n, ast.Attribute)}
        env.check("tsql_assign.%s reads no type kind, rank or type class (the conversion table decides)" % name,
                  not names & READ_TYPE_NAMES and "this" not in attributes, sorted(names & READ_TYPE_NAMES))
        env.check("tsql_assign.%s asks the owner (%s)" % (name, owner), owner in names, sorted(names))


def _base_typed_cast_needed(vtype, dtype):
    """The decision of ``_typed_cast_needed`` before the change for a non-literal value of type ``vtype`` written
    into a column of ``dtype`` in an INSERT .. query (``in_set`` True), frozen here as the reference of the table."""
    from tsql_translator import tsql_assign
    from tsql_translator import tsql_base
    from tsql_translator import tsql_nodes
    from tsql_translator import tsql_types
    from sqlglot import exp
    T = exp.DataType.Type
    digits = tsql_base.fraction_digits
    value_kind, column_kind = tsql_types.kind(vtype), tsql_types.kind(dtype)
    if value_kind is None or tsql_assign._type_clash(value_kind, dtype):
        return False
    if column_kind in ("int", "decimal", "money", "float"):
        if value_kind in ("text", "bit"):
            return True
        if column_kind == "int":
            if value_kind in ("decimal", "float", "money"):
                return True
            return value_kind == "int" and tsql_nodes.INT_RANK[vtype.this] > tsql_nodes.INT_RANK[dtype.this]
        return False
    if column_kind == "bit":
        return value_kind == "text"
    if column_kind == "date":
        if value_kind in ("int", "decimal", "money", "float", "bit", "text"):
            return True
        return value_kind in ("date", "time") and (vtype.this != dtype.this or (
            vtype.this == T.DATETIME2 and digits(vtype) > digits(dtype)))
    return False


def _gb_change(vtype, dtype):
    """The decisions that the table changes on purpose: a float into decimal or money, a decimal into money or
    smallmoney (the recipe checks the range when its integral digits can pass it), another source wider than money or
    smallmoney (the range), a value into a time column (the D rules now lower it)
    into a real column (Oracle BINARY_FLOAT gives Inf where SQL Server raises Msg 232)."""
    from tsql_translator import tsql_base
    from tsql_translator import tsql_casts
    from tsql_translator import tsql_types
    value_kind, column_kind = tsql_types.kind(vtype), tsql_types.kind(dtype)
    if column_kind == "time":
        return True
    if column_kind == "decimal" and value_kind == "float":
        return True
    if column_kind == "money":
        return value_kind == "decimal" or (value_kind in ("int", "money", "float")
                                           and not tsql_casts._money_fits(vtype, dtype.this))
    if column_kind == "float" and value_kind == "float" and tsql_base.type_params(dtype) == [24] and \
            not tsql_base.type_params(vtype):
        return True
    return False


def assign_decisions(env):
    from sqlglot import exp

    from tsql_translator import tsql_convert
    from tsql_translator import tsql_assign
    from tsql_translator import tsql_types
    from tsql_translator.tsql_base import build_type, set_type
    types = ["tinyint", "smallint", "int", "bigint", "decimal(7,2)", "decimal(38,6)", "money", "smallmoney", "float",
             "real", "bit", "varchar(40)", "nvarchar(10)", "char(5)", "date", "time(3)", "datetime", "smalldatetime",
             "datetime2(6)", "datetime2(3)", "datetime2", "datetimeoffset(3)", "uniqueidentifier"]
    columns = [t for t in types if t not in ("varchar(40)", "nvarchar(10)", "char(5)", "uniqueidentifier")]
    contexts = [SimpleNamespace(target=engine) for engine in tsql_convert.TARGETS]
    differ, unexpected, measured = [], [], []
    for source in types:
        vtype = build_type(source)
        for column in columns:
            dtype = build_type(column)
            if tsql_assign._type_clash(tsql_types.kind(vtype), dtype):
                continue
            probe = set_type(exp.Cast(this=exp.Null(), to=vtype.copy()), vtype.copy())
            now = any(tsql_assign._typed_cast_needed(probe, dtype, rc, True) for rc in contexts)
            base = _base_typed_cast_needed(vtype, dtype)
            if now != base:
                refused = any((tsql_convert.lookup(tsql_convert.exact_type(vtype), tsql_convert.exact_type(dtype),
                                                   engine, "write", "assign", shape="expression") or
                               tsql_convert.Conversion("", "", engine, "write", "assign", "native")).recipe
                              == tsql_convert.RECIPE_REFUSE for engine in tsql_convert.TARGETS)
                (differ if _gb_change(vtype, dtype) else measured if refused and now else unexpected).append(
                    (source, column, base, now))
    env.check("the assign decisions of the conversion table equal the base _typed_cast_needed on the census types "
              "(not the clashes of Msg 206, which assign_conversion refuses first), but for the conversions that "
              "this group names (%d), and the pairs whose assign entry the generated table refuses from the write set "
              "(%d, a CAST that the conversion owner refuses)" % (len(differ), len(measured)),
              not unexpected, unexpected[:8])
    env.check("the conversion table adds the CAST of a float into decimal and money and of bigint into money", all(
        (s, c) in {(d[0], d[1]) for d in differ} for s, c in (("float", "decimal(7,2)"), ("float", "money"),
                                                               ("bigint", "money"))), differ[:6])
    vtype, dtype = build_type("bit"), build_type("bit")
    probe_int = set_type(exp.Cast(this=exp.Null(), to=build_type("int")), build_type("int"))
    env.check("a number into a bit column is RECIPE_LATER (X15 of P12): no CAST, but a conversion for the source "
              "boundary", all(
                  not tsql_assign.assign_needs_cast(probe_int, build_type("int"), dtype, rc)
                  and tsql_assign.assign_converts(probe_int, build_type("int"), dtype, rc) for rc in contexts)
              and tsql_convert.lookup("int", "bit", "postgres", "write", "assign", shape="expression").recipe
              == tsql_convert.RECIPE_LATER)


FORMS = [
    ("text into tinyint", "write", "INSERT INTO w_bag(t_ti) SELECT CAST('256' AS varchar(3))", "both", "R25",
     "Msg 244"),
    ("text column into tinyint", "read", "SELECT CAST(t_vc5 AS tinyint) FROM w_bag", "both", "sql",
     "BETWEEN 0 AND 255"),
    ("text column into smallint on Oracle", "write", "UPDATE w_bag SET t_si = t_vc40", "oracle", "sql",
     "BETWEEN -32768 AND 32767"),
    ("text over the money range", "write", "INSERT INTO w_bag(t_mon) SELECT CAST('950000000000000' AS varchar(15))",
     "both", "R25", "money"),
    ("bigint into money", "write", "INSERT INTO w_bag(t_mon) SELECT t_bi FROM w_bag", "both", "sql",
     "922337203685477.5807"),
    ("bigint into smallmoney", "read", "SELECT CAST(t_bi AS smallmoney) FROM w_bag", "both", "sql",
     "214748.3647"),
    ("a money literal over the range", "read", "SELECT CAST(950000000000000 AS money)", "both", "R25", "Msg 8115"),
    ("NaN into decimal", "write", "INSERT INTO w_bag(t_dec) SELECT CAST('NaN' AS varchar(3))", "both", "R25",
     "Msg 8114"),
    ("a text column into decimal", "read", "SELECT CAST(s_vc AS decimal(10,3)) FROM w_matrix", "both", "sql",
     "'x' ||"),
    ("a text column into float", "read", "SELECT CAST(s_vc AS float) FROM w_matrix", "both", "sql", "'x' ||"),
    ("a text column into money", "write", "UPDATE w_bag SET t_mon = t_vc40", "both", "sql", "'x' ||"),
    ("NaN into float", "write", "INSERT INTO w_bag(t_flt) SELECT 'NaN'", "both", "R25", "Msg 8114"),
    ("the money text grammar ($5, 1,000)", "read", "SELECT CAST('$5' AS money), CAST('1,000' AS money)", "both",
     "sql", "5.0000, 1000.0000"),
    ("32 hex digits into uniqueidentifier", "write",
     "INSERT INTO w_bag(t_uid) SELECT CAST('6F9619FF8B86D011B42D00C04FC964FF' AS varchar(32))", "both", "R25",
     "Msg 8169"),
    ("a 32-hex literal of VALUES", "write", "INSERT INTO w_bag(t_uid) VALUES ('6F9619FF8B86D011B42D00C04FC964FF')",
     "both", "R25", "Msg 8169"),
    ("a text column into uniqueidentifier on PostgreSQL", "write", "UPDATE w_bag SET t_uid = t_vc40", "postgres",
     "sql", "~ '^(\\{[0-9A-Fa-f]{8}"),
    ("TRY_CONVERT of a text column on PostgreSQL", "read", "SELECT TRY_CONVERT(uniqueidentifier, s_vc) FROM w_matrix",
     "postgres", "sql", "AS UUID) END"),
    ("bit next to tinyint in a UNION into int", "write",
     "INSERT INTO w_bag (t_int) SELECT s_bit FROM w_matrix UNION SELECT s_ti FROM w_matrix", "postgres", "sql",
     "CAST(CAST(s_bit AS INT) AS SMALLINT)"),
    ("bit next to bigint in VALUES into int", "write", "INSERT INTO w_bag (t_int) VALUES (CAST(1 AS bit)), "
     "(CAST(2 AS bigint))", "postgres", "sql", "CAST(CAST(TRUE AS INT) AS BIGINT)"),
    ("read: bit to smallint", "read", "SELECT CAST(s_bit AS smallint) FROM w_matrix", "postgres", "sql",
     "CAST(CAST(s_bit AS INT) AS SMALLINT)"),
    ("read: bit to decimal", "read", "SELECT CAST(s_bit AS decimal(5,2)) FROM w_matrix", "postgres", "sql",
     "CAST(CAST(s_bit AS INT) AS DECIMAL(5, 2))"),
    ("bit into a datetime column is certified exactly when the required cells of datetime hold", "write",
     "UPDATE w_matrix SET t_dtm = s_bit WHERE id = 1", "both",
     "required", ("bit", "datetime", "assign", "column")),
    ("judges: CAST(300 AS tinyint) raises", "read", "SELECT CAST(300 AS tinyint)", "both", "sql", "+ 10 "),
    ("judges: TRY_CAST of a number into a narrower type is NULL outside it", "read",
     "SELECT TRY_CAST(s_int AS tinyint) FROM w_matrix", "both", "sql", "BETWEEN 0 AND 255 THEN"),
    ("judges: Oracle writes no TRY_CAST for a number into decimal", "read",
     "SELECT TRY_CAST(s_dec AS decimal(3,1)) FROM w_matrix", "oracle", "sql", "1E2"),
    ("judges: float into a decimal(10,3) column is certified exactly when the required cells of the binary64 "
     "rounding and the bounds of decimal hold", "write",
     "INSERT INTO w_bag (t_dec) SELECT s_flt FROM w_matrix", "both", "required",
     ("float", "decimal(10,3)", "assign", "column")),
    ("Msg 529: int to date is refused", "read", "SELECT CAST(s_int AS date) FROM w_matrix", "both", "R25", "Msg 529"),
    ("a pair outside the table is refused", "read", "SELECT CAST(s_vc AS varbinary(10)) FROM w_matrix", "both", "R25",
     "no tested translation"),
]


def conversion_forms(env):
    for name, mode, text, targets, want, needle in FORMS:
        for target in env.targets if targets == "both" else (targets,):
            if want == "required":
                ok, detail = required_verdict(env, text, target, mode, *needle)
                env.check("%s on %s" % (name, target), ok, detail)
                continue
            result = env.translate(text, target, mode)
            if want == "sql":
                ok = result.ok and needle in sql_of(result) and "TRY_CAST" not in sql_of(result)
            else:
                ok = not result.ok and result.refusal.id == want and needle in result.refusal.message
            env.check("%s on %s" % (name, target), ok, _refusal(result) or sql_of(result)[:300])
    result = env.translate("SELECT CAST(s_bit AS smallint), CAST(s_bit AS money), CAST(s_bit AS float) FROM w_matrix",
                           "postgres")
    env.check("no bit column of PostgreSQL reaches a number CAST without INT",
              result.ok and not re.search(r"CAST\(s_bit AS (SMALLINT|DECIMAL|NUMERIC|DOUBLE)", sql_of(result)),
              _refusal(result) or sql_of(result)[:300])


def negative_controls(env):
    from tsql_translator import tsql_convert
    text = "SELECT CAST(s_vc AS tinyint) FROM w_matrix"
    key = ("varchar", "tinyint", "postgres", tsql_convert.ANY, "cast")
    before = tsql_convert.install({k: v for k, v in tsql_convert.CONVERSIONS.items() if k != key})
    try:
        result = env.translate(text, "postgres")
        env.check("negative control: the table without the entry %s refuses its form (R25 not proven)" % (key,),
                  refused(result, tsql_convert.UNTESTED),
                  _refusal(result) or sql_of(result)[:200])
        tsql_convert.install({})
        result = env.translate("SELECT CAST(s_int AS bigint) FROM w_matrix", "oracle")
        env.check("negative control: an empty table (a missing allowlist) refuses every typed conversion",
                  refused(result), _refusal(result) or sql_of(result)[:200])
    finally:
        tsql_convert.install(before)
    result = env.translate(text, "postgres")
    env.check("the restored table translates the form again", result.ok, _refusal(result))
    text = "SELECT CAST(s_dec AS int) FROM w_matrix"
    for target in env.targets:
        result = env.translate(text, target, disabled=("X05",))
        env.check("negative control: with the lowering X05 disabled the CAST is unlowered and final_cast_check "
                  "refuses it (R25 internal) on %s" % target,
                  refused(result, "check of the final conversions", internal=True) and "internal:" in result.refusal.message,
                  _refusal(result) or sql_of(result)[:200])
    with env.patched("final_cast_check", lambda root, rc: None):
        result = env.translate(text, "postgres", disabled=("X05",))
    env.check("mutant: without final_cast_check the unlowered CAST reaches the generator as the native CAST (the "
              "check is what refuses it)", result.ok and "CAST(s_dec AS INT)" in sql_of(result),
              _refusal(result) or sql_of(result)[:200])


def pg_cast_hook(env):
    import sqlglot
    from sqlglot import exp

    from tsql_translator import tsql
    from tsql_translator import tsql_dialects
    from tsql_translator.tsql_base import set_type
    env.check("tsql loads (it installs the generator transforms)", tsql.AVAILABLE, getattr(tsql, "AVAILABLE", None))
    postgres = tsql_dialects.target_dialect("postgres")
    boolean = set_type(exp.column("flag"), "bit")
    cast = exp.Cast(this=boolean, to=exp.DataType.build("SMALLINT", dialect="postgres"))
    text = cast.sql(dialect=postgres)
    env.check("the PostgreSQL cast hook writes CAST(boolean AS SMALLINT) through INT", text ==
              "CAST(CAST(flag AS INT) AS SMALLINT)", text)
    number = set_type(exp.column("n"), "int")
    text = exp.Cast(this=number, to=exp.DataType.build("SMALLINT", dialect="postgres")).sql(dialect=postgres)
    env.check("the PostgreSQL cast hook leaves CAST(int AS SMALLINT)", text == "CAST(n AS SMALLINT)", text)
    predicate = sqlglot.parse_one("SELECT CAST(a = b AS NUMERIC)", read="postgres").expressions[0]
    text = predicate.sql(dialect=postgres)
    env.check("the PostgreSQL cast hook writes a comparison through INT", "CAST(CAST(a = b AS INT) AS" in text, text)


CHECKS = [owner_registration, table_check, no_pair_logic, assign_decisions, conversion_forms, negative_controls,
          pg_cast_hook]
