"""Static checks of group GE (single evaluation) of.

Its levers: the volatile check (every random, NEWID and sequence value is evaluated once in the emitted SQL, counted
with hole multiplicity, or the statement is refused).

* ``volatile_owner``: ``tsql_expr.volatile_counts`` is the one counter of volatile values: the GE checks count
  through it, no other function of a rule module reads ``RANDOM_CALLS`` or tests ``exp.Rand`` with ``exp.Uuid``
 , and no GE check
  tests the mode (``rc.write``, ``rc.mode``): they run in reads and writes.
* ``hole_multiplicity``: ``DateSql.hole_uses`` and ``volatile_counts`` count a child once for each of its holes, a
  nested DateSql multiplies again, and a set operation of 1,000 branches is counted without recursion.
* ``once_value_contract``: ``once_value`` gives the node itself when its copies give one value, else R25.
* ``volatile_column``: for every random source kind (a random row of each source column, RAND, NEXT VALUE FOR) and
  every conversion target (a CAST in a read, an UPDATE of each column in a write), on both targets: the translation
  is refused, or its SQL names each kind of volatile value at most as often as the T-SQL. The conversion table of
  ``tsql_convert`` adds its target types when it holds entries.
* ``named_forms``: the forms of Q3, V8, K3 and return-write C, refused or translated with one evaluation.
* ``two_level_forms``: a random column read through two levels of CTEs
  or derived tables is refused on Oracle, in reads and writes.
* ``layers``: the negative controls of the three layers: without the rule check the final tree refuses a copy,
  without both the SQL text refuses it, and a copy that only the generator makes is refused by the SQL text check.
* ``emitted_text``: the text check reads no string literal, quoted name or comment, and counts the sequences only on
  PostgreSQL.
"""

import ast
import re
import sys

RANDOM_SQL = re.compile(r"(?i)\bRANDOM\(|\bGEN_RANDOM_UUID\(|\bDBMS_RANDOM\.VALUE\b|\bSYS_GUID\(")
SEQUENCE_SQL = re.compile(r"(?i)\bNEXTVAL\b")
RULE_MODULES = ("tsql_expr.py", "tsql_dates.py", "tsql_query.py", "tsql_dml.py", "tsql_odoo.py", "tsql_literals.py",
                "tsql_names.py", "tsql.py", "tsql_edges.py", "tsql_binding.py", "tsql_owner.py")
TWO_LEVEL_FORMS = (
    ("read", "WITH d AS (SELECT RAND()*1000 AS r), e AS (SELECT r FROM d) "
             "SELECT CAST(x.r AS tinyint) AS v FROM e AS x"),
    ("read", "SELECT CAST(b.r AS tinyint) AS v FROM (SELECT a.r FROM (SELECT RAND()*1000 AS r) AS a) AS b"),
    ("write", "INSERT INTO w_bag (t_ti) SELECT b.r FROM (SELECT a.r FROM (SELECT RAND()*1000 AS r) AS a) AS b"),
    ("write", "WITH d AS (SELECT RAND()*1000 AS r), e AS (SELECT r FROM d) INSERT INTO w_bag (t_ti) SELECT r FROM e"),
)
GE_CHECKS = ("volatile_counts", "_volatile_start", "_counted", "once_value", "final_volatile_check",
             "emitted_volatile_check", "once_rules")
KNOWN_SECOND_COUNTERS = set()
SOURCES = tuple(("row_" + c, "(SELECT TOP 1 %s FROM w_matrix ORDER BY NEWID())" % c, "random")
                for c in ("s_int", "s_si", "s_ti", "s_bi", "s_dec", "s_mon", "s_flt", "s_bit", "s_date", "s_dtm",
                          "s_dt2", "s_uid", "s_vc")) + (
    ("rand", "RAND() * 1000", "random"), ("seq", "NEXT VALUE FOR seq_dml", "sequence"))
READ_TYPES = ("tinyint", "smallint", "int", "bigint", "decimal(10,3)", "money", "smallmoney", "float", "real", "bit",
              "varchar(1)", "varchar(40)", "nvarchar(5)", "char(10)", "date", "datetime", "datetime2(6)", "time",
              "uniqueidentifier")
WRITE_COLUMNS = ("t_vc5", "t_vc40", "t_nvc5", "t_nvc40", "t_ch10", "t_int", "t_si", "t_ti", "t_bi", "t_dec", "t_mon",
                 "t_flt", "t_bit", "t_date", "t_dtm", "t_dt2", "t_uid")


def _calls(function):
    return {node.func.id if isinstance(node.func, ast.Name) else node.func.attr
            for node in ast.walk(function) if isinstance(node, ast.Call)
            and isinstance(node.func, (ast.Name, ast.Attribute))}


def _names(function):
    return {node.id for node in ast.walk(function) if isinstance(node, ast.Name)} | {
        node.attr for node in ast.walk(function) if isinstance(node, ast.Attribute)}


def _mode_reads(function):
    return sorted({ast.unparse(node) for node in ast.walk(function) if isinstance(node, ast.Attribute)
                   and node.attr in ("write", "mode") and isinstance(node.value, ast.Name) and node.value.id == "rc"})


def volatile_owner(env):
    tree = env.tree("tsql_expr.py")
    functions = {node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
    readers = sorted(name for name, fn in functions.items() if "RANDOM_CALLS" in _names(fn))
    env.check("tsql_expr: only volatile_counts reads RANDOM_CALLS (one counter of volatile values)",
              readers == ["volatile_counts"], readers)
    counting = {"_volatile_start": "volatile_counts", "_counted": "volatile_counts", "once_value": "volatile_counts",
                "final_volatile_check": "volatile_counts", "emitted_volatile_check": "emitted_volatile_counts"}
    missing = sorted(name for name, call in counting.items() if name not in functions
                     or call not in _calls(functions[name]))
    env.check("the GE checks count through the owner (volatile_counts, emitted_volatile_counts for the SQL text)",
              not missing, missing)
    modes = {name: _mode_reads(functions[name]) for name in GE_CHECKS if name in functions}
    env.check("no GE check tests the mode (reads and writes): %s" % ", ".join(GE_CHECKS),
              len(modes) == len(GE_CHECKS) and not any(modes.values()), modes)
    second = []
    for file_name in RULE_MODULES:
        for node in ast.walk(env.tree(file_name)):
            if not isinstance(node, ast.FunctionDef) or (file_name, node.name) == ("tsql_expr.py", "volatile_counts"):
                continue
            text = ast.unparse(node)
            if "RANDOM_CALLS" in _names(node) and file_name != "tsql_expr.py":
                second.append((file_name, node.name))
            elif re.search(r"isinstance\([^()]*, \((?:[^()]*\bexp\.Rand\b[^()]*\bexp\.Uuid\b|[^()]*\bexp\.Uuid\b"
                           r"[^()]*\bexp\.Rand\b)", text) and "walk(" in text:
                second.append((file_name, node.name))
    unknown = sorted(set(second) - KNOWN_SECOND_COUNTERS)
    env.check("no rule module has a second counter of random values (known: %s)"
              % ", ".join("%s %s" % k for k in sorted(KNOWN_SECOND_COUNTERS)), not unknown, unknown)


def hole_multiplicity(env):
    import sqlglot
    from sqlglot import exp

    from tsql_translator import tsql_dates
    from tsql_translator import tsql_dialects
    from tsql_translator import tsql_expr
    rand = sqlglot.parse_one("SELECT RAND()", read=tsql_dialects.TsqlX).expressions[0]
    two = tsql_dates._node(["DATE_TRUNC('minute', ", rand, ") + EXTRACT(SECOND FROM ", rand, ")"])
    env.check("DateSql.hole_uses: a child in two holes has the multiplicity 2", two.hole_uses() == [2],
              two.hole_uses())
    env.check("volatile_counts counts a random value in two holes of a DateSql twice (Q3)",
              tsql_expr.volatile_counts(two) == (2, 0), tsql_expr.volatile_counts(two))
    four = tsql_dates._node(["LEAST(", two, ", ", two, ")"])
    env.check("volatile_counts multiplies the holes of a DateSql inside a DateSql (2 x 2)",
              tsql_expr.volatile_counts(four) == (4, 0), tsql_expr.volatile_counts(four))
    seq = sqlglot.parse_one("SELECT NEXT VALUE FOR s", read=tsql_dialects.TsqlX).expressions[0]
    one = tsql_dates._node(["CAST(", seq, " AS INT)"])
    env.check("volatile_counts counts a child of one hole once (a sequence value)",
              tsql_expr.volatile_counts(one) == (0, 1), tsql_expr.volatile_counts(one))
    kept = tsql_dates.DateSql(this="(1)", expressions=[rand.copy()])
    env.check("a DateSql child that no hole of this names still counts once (a form may write it)",
              kept.hole_uses() == [0] and tsql_expr.volatile_counts(kept) == (1, 0), kept.hole_uses())
    node = sqlglot.parse_one("SELECT RAND(), NEWID(), NEXT VALUE FOR s, RAND()", read=tsql_dialects.TsqlX)
    env.check("volatile_counts keeps the two kinds apart", tsql_expr.volatile_counts(node) == (3, 1),
              tsql_expr.volatile_counts(node))
    chain = exp.Select(expressions=[exp.Rand()])
    for _ in range(1, 1000):
        chain = exp.Union(this=chain, expression=exp.Select(expressions=[exp.Rand()]), distinct=False)
    depth, frame = 0, sys._getframe()
    while frame is not None:
        depth, frame = depth + 1, frame.f_back
    limit = sys.getrecursionlimit()
    try:
        sys.setrecursionlimit(depth + 100)
        try:
            found = tsql_expr.volatile_counts(chain)
        except RecursionError as exc:
            found = repr(exc)
    finally:
        sys.setrecursionlimit(limit)
    env.check("volatile_counts of a UNION ALL of 1,000 random branches needs no recursion", found == (1000, 0),
              found)


def _context(env, target):
    from tsql_translator import tsql
    from tsql_translator import tsql_base
    return tsql_base.RuleContext(target, "read", tsql.Options(), env.schema("dml", target))


def once_value_contract(env):
    import sqlglot
    from sqlglot import exp

    from tsql_translator import tsql_base
    from tsql_translator import tsql_dialects
    from tsql_translator import tsql_expr

    def parsed(text):
        return sqlglot.parse_one("SELECT " + text, read=tsql_dialects.TsqlX).expressions[0]

    def outcome(node, rc):
        try:
            return "same" if tsql_expr.once_value(node, rc) is node else "other"
        except tsql_base.RefuseError as exc:
            return exc.id
    for target in env.targets:
        rc = _context(env, target)
        rows = [("s_int + 1", "same"), ("RAND() * 1000", "R25"), ("(SELECT TOP 1 s_int FROM w_matrix ORDER BY "
                "NEWID())", "R25"), ("NEXT VALUE FOR seq_dml", "R25" if target == "postgres" else "same")]
        for text, want in rows:
            found = outcome(parsed(text), rc)
            env.check("once_value of %s on %s: %s" % (text, target, want), found == want, found)
    rc = _context(env, "oracle")
    rc.data["volatile_ref_keys"] = (frozenset({("s", "v")}), frozenset({"v"}))
    found = outcome(exp.column("v", table="s"), rc)
    env.check("once_value of a name of a random derived-table column on oracle: R25", found == "R25", found)


def _counts(sql):
    return len(RANDOM_SQL.findall(sql or "")), len(SEQUENCE_SQL.findall(sql or ""))


def _target_types():
    from tsql_translator import tsql_convert
    found = set(READ_TYPES)
    for entry in getattr(tsql_convert, "CONVERSIONS", {}).values():
        target = getattr(entry, "target_type", "")
        if target and re.fullmatch(r"[a-z0-9]+(\(\d+(,\d+)?\))?", target) and target not in ("varchar", "nvarchar",
                                                                                               "char", "nchar"):
            found.add(target)
    return sorted(found)


def volatile_column(env):
    cases = []
    for name, value, kind in SOURCES:
        for dtype in _target_types():
            cases.append(("read", "SELECT CAST(%s AS %s) AS v" % (value, dtype), kind, name, dtype))
        for column in WRITE_COLUMNS:
            cases.append(("write", "UPDATE w_matrix SET %s = %s WHERE id = 1" % (column, value), kind, name, column))
    bad = []
    count = 0
    for mode, text, kind, name, dtype in cases:
        for target in env.targets:
            result = env.translate(text, target, mode)
            count += 1
            if not result.ok:
                continue
            random, sequence = _counts(result.sql)
            if random > (1 if kind == "random" else 0) or (target == "postgres" and sequence > (
                    1 if kind == "sequence" else 0)):
                bad.append((mode, target, name, dtype, random, sequence))
    env.check("the volatile column: %d translations of a random or sequence source under every conversion are "
              "refused or name each kind once" % count, not bad, bad[:12])


def _refused(result):
    return not result.ok and result.refusal.id == "R25"


def named_forms(env):
    refused = [
        ("write", "INSERT INTO w_bag (t_dt2) SELECT (SELECT TOP 1 t_dtm FROM w_bag ORDER BY NEWID())", "Q3"),
        ("write", "INSERT INTO w_bag (t_dt2) VALUES ((SELECT TOP 1 t_dtm FROM w_bag ORDER BY NEWID()))", "Q3"),
        ("write", "UPDATE w_matrix SET t_dt2 = (SELECT TOP 1 s_dtm FROM w_matrix ORDER BY NEWID()) WHERE id = 1", "Q3"),
        ("write", "UPDATE w_matrix SET t_dtm = (SELECT TOP 1 s_dt2 FROM w_matrix ORDER BY NEWID()) WHERE id = 1", "Q3",
         "the range guard of a datetime conversion"),
        ("write", "UPDATE w_matrix SET t_dt2 = DATEADD(second, CAST(RAND() * 3600 AS int), s_dtm) WHERE id = 1", "Q3"),
        ("write", "INSERT INTO w_bag (t_dt2) SELECT DATEADD(second, CAST(RAND() * 86400 AS int), GETDATE())", "Q3"),
        ("read", "SELECT CAST((SELECT TOP 1 s_dtm FROM w_matrix ORDER BY NEWID()) AS datetime2(6))", "Q3 read"),
        ("read", "SELECT CAST((SELECT TOP 1 s_int FROM w_matrix ORDER BY NEWID()) AS varchar(1))", "read copy"),
        ("write", "UPDATE w_matrix SET t_ti = RAND() * 1000, t_vc40 = REPLICATE(CONCAT(RAND(), RAND(), RAND()), -1) "
                  "WHERE id = 1", "K3"),
        ("write", "UPDATE w_matrix SET t_ti = RAND() * 1000 WHERE id = 1 AND REPLICATE(CONCAT(NEWID(), NEWID(), "
                  "NEWID()), -1) IS NULL", "K3"),
        ("write", "UPDATE w_matrix SET t_ti = RAND() * 1000, t_vc40 = CAST(RAND() AS varchar(20)) + CAST(RAND() AS "
                  "varchar(20)) + CAST(RAND() AS varchar(20)) + NULL WHERE id = 1", "K3")]
    for mode, text, item, *why in refused:
        needle = why[0] if why else "random"
        for target in env.targets:
            result = env.translate(text, target, mode)
            env.check("%s: %s .. is refused (R25, %s) on %s" % (item, text[:70], needle if why else "a random value",
                                                               target),
                      _refused(result) and needle in result.refusal.message, result.sql or result.refusal)
    sequence_rows = ["UPDATE w_matrix SET t_int = NEXT VALUE FOR seq_dml, t_bi = NEXT VALUE FOR seq_dml WHERE id = 1",
                     "INSERT INTO m_target (id, val, qty) VALUES (NEXT VALUE FOR seq_dml, 'x', NEXT VALUE FOR seq_dml)",
                     "INSERT INTO w_matrix (id, t_int, t_bi) SELECT 9, NEXT VALUE FOR seq_dml, NEXT VALUE FOR "
                     "dbo.seq_dml FROM w_matrix WHERE id = 1"]
    for text in sequence_rows:
        result = env.translate(text, "postgres", "write")
        env.check("%s .. (one sequence twice in one row) is refused on postgres" % text[:70],
                  _refused(result) and "in one row" in result.refusal.message, result.sql or result.refusal)
        result = env.translate(text, "oracle", "write")
        env.check("%s .. translates on oracle (every NEXTVAL of one row is one value)" % text[:70], result.ok,
                  result.refusal)
    result = env.translate("SELECT NEXT VALUE FOR seq_dml AS a, NEXT VALUE FOR seq_dml AS b", "postgres")
    env.check("SELECT NEXT VALUE FOR s, NEXT VALUE FOR s is refused on postgres (read)",
              _refused(result) and "in one row" in result.refusal.message, result.sql or result.refusal)
    for text, rows in (("INSERT INTO m_target (id, val, qty) VALUES (NEXT VALUE FOR seq_dml, 'x', 1), (NEXT VALUE "
                        "FOR seq_dml, 'y', 2)", 2),
                       ("INSERT INTO m_target (id, val, qty) VALUES (NEXT VALUE FOR seq_dml, 'x', 1)", 1),
                       ("INSERT INTO m_target (id, val, qty) SELECT NEXT VALUE FOR seq_dml, code, customer_id FROM "
                        "customers WHERE customer_id <= 3", 1)):
        result = env.translate(text, "postgres", "write")
        env.check("%s .. names nextval() once in each row on postgres (%d)" % (text[:70], rows),
                  result.ok and _counts(result.sql)[1] == rows, result.sql or result.refusal)
    derived = ["INSERT INTO w_bag (t_ti, t_int) SELECT RAND() * 1000 AS v, s_int FROM w_matrix ORDER BY v",
               "MERGE INTO w_matrix AS t USING (SELECT id, RAND() * 100 AS v FROM w_matrix WHERE id = 1) AS s ON t.id "
               "= s.id WHEN MATCHED THEN UPDATE SET t_ti = s.v;",
               "INSERT INTO w_bag (t_ti) SELECT DISTINCT RAND() * 100",
               "INSERT INTO w_bag (t_dt2) SELECT d.v FROM (SELECT (SELECT TOP 1 t_dtm FROM w_bag ORDER BY NEWID()) AS "
               "v) AS d"]
    for text in derived:
        result = env.translate(text, "oracle", "write")
        env.check("return-write C: %s .. (a random derived-table column that the conversion names again) is refused "
                  "on oracle" % text[:70], _refused(result) and "random" in result.refusal.message,
                  result.sql or result.refusal)
        result = env.translate(text, "postgres", "write")
        env.check("return-write C: %s .. translates on postgres with one random value (no pull-up of a volatile "
                  "derived table)" % text[:70], result.ok and _counts(result.sql)[0] == 1,
                  result.sql or result.refusal)


def two_level_forms(env):
    """A random value read
    through two levels of CTEs or derived tables, which a conversion names again, is refused on Oracle as the
    one-level form is (``DERIVED_RANDOM_DETAIL``: Oracle can merge the derived tables)."""
    for mode, text in TWO_LEVEL_FORMS:
        result = env.translate(text, "oracle", mode)
        env.check("L1.4: %s .. (a random column read through two levels) is refused on oracle" % text[:80],
                  _refused(result) and "random" in result.refusal.message, result.sql or result.refusal)


def layers(env):
    from tsql_translator import tsql_base
    from tsql_translator import tsql_expr
    from tsql_translator import tsql_names
    from sqlglot import exp
    text = "INSERT INTO w_bag (t_dt2) SELECT (SELECT TOP 1 t_dtm FROM w_bag ORDER BY NEWID())"
    once_rules = tsql_expr.once_rules
    final = tsql_expr.final_volatile_check
    try:
        tsql_expr.once_rules = lambda rules, rc: rules
        result = env.translate(text, "postgres", "write")
        env.check("layer control: without the rule check, the final tree refuses the D14 copy (Q3)",
                  _refused(result) and "the final tree" in result.refusal.message, result.sql or result.refusal)
        tsql_expr.final_volatile_check = lambda root, rc: None
        result = env.translate(text, "postgres", "write")
        env.check("layer control: without the rule and final checks, the SQL text refuses the D14 copy (Q3)",
                  _refused(result) and "the SQL text" in result.refusal.message, result.sql or result.refusal)
    finally:
        tsql_expr.once_rules = once_rules
        tsql_expr.final_volatile_check = final
    rename = tsql_names.rename

    def copying(root, rc):
        root = rename(root, rc)
        for node in root.find_all(exp.Anonymous):
            if (node.name or "").upper() == "RANDOM":
                node.replace(exp.Add(this=node.copy(), expression=node.copy()))
                break
        return root
    try:
        tsql_names.rename = copying
        result = env.translate("SELECT RAND() * 2 AS r", "postgres")
        env.check("layer control: a copy that only the generator side makes is refused by the SQL text check",
                  _refused(result) and "the SQL text" in result.refusal.message, result.sql or result.refusal)
    finally:
        tsql_names.rename = rename
    result = env.translate("SELECT RAND() * 2 AS r", "postgres")
    env.check("the same read translates with one random value", result.ok and _counts(result.sql) == (1, 0),
              result.sql or result.refusal)
    rc = _context(env, "postgres")
    rc.data["volatile_start"] = (0, 0)
    try:
        tsql_expr.emitted_volatile_check("SELECT RANDOM(), RANDOM()", rc)
        quiet = True
    except tsql_base.RefuseError:
        quiet = False
    env.check("the SQL text check is quiet when the T-SQL holds no volatile value", quiet)


def emitted_text(env):
    from tsql_translator import tsql_base
    from tsql_translator import tsql_expr
    rows = [("SELECT RANDOM(), 'random()', \"random(\" FROM t -- RANDOM()\n/* SYS_GUID() */", (1, 0)),
            ("SELECT DBMS_RANDOM.VALUE, LOWER(RAWTOHEX(SYS_GUID())), GEN_RANDOM_UUID() FROM DUAL", (3, 0)),
            ("SELECT NEXTVAL('s'), s.NEXTVAL, 'it''s nextval(' FROM t", (0, 2)),
            ("SELECT my_random(1), randomize(2), RAND_X FROM t", (0, 0))]
    for sql, want in rows:
        found = tsql_expr.emitted_volatile_counts(sql)
        env.check("emitted_volatile_counts of %r: %s" % (sql[:60], want), found == want, found)
    for target, want in (("postgres", "R25"), ("oracle", "ok")):
        rc = _context(env, target)
        rc.data["volatile_start"] = (0, 1)
        try:
            tsql_expr.emitted_volatile_check("SELECT NEXTVAL('s'), NEXTVAL('s')", rc)
            found = "ok"
        except tsql_base.RefuseError as exc:
            found = exc.id
        env.check("the SQL text check counts the sequences on postgres only (%s: %s)" % (target, want),
                  found == want, found)


CHECKS = [volatile_owner, hole_multiplicity, once_value_contract, volatile_column, named_forms, two_level_forms, layers,
          emitted_text]
