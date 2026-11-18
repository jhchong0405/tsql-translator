"""Static checks of group GV of (numbers, sequences, uuid): the NEXT VALUE FOR placement,
NEWID on Oracle, the national character set of the TRY patterns, the integer result range
(no engine); the engine proof of each item is the measurement's (the SQL Server 2022 messages and values of
items Q1 to Q4, C3, C4 and F2 and the new forms of the rare group).

* ``sequence_places``: Q1, NEXT VALUE FOR in a statement with TOP or OFFSET or under SET ROWCOUNT (Msg 11739), as an
  aggregate argument (Msg 11725) and in a one-row VALUES table (Msg 11719) is refused; the allowed places translate;
  the control without the TOP check translates the TOP form.
* ``newid_upper``: Q4, NEWID on Oracle is the upper-case text, and so are the Oracle uuid rows of the engine fixture.
* ``national_patterns``: C3, every Oracle REGEXP_LIKE of a UNISTR pattern reads its source in the national character
  set (TO_NCLOB above 2000 characters); the control with the base match finds a VARCHAR2 source.
* ``float_literals``: C4 and F2, a T-SQL float literal is a BINARY_DOUBLE literal on Oracle (reads, the recipes that
  read it, writes), and so is the value of a float variable (V01 writes it without its exponent); a rule's own NUMBER
  constant, a decimal or int variable and PostgreSQL keep their form; the control without the owner gives the NUMBER
  literal.
* ``wide_int_literals``: the integer-literal form of Q3, a decimal operand past the int range is NUMERIC on
  PostgreSQL; a comparison and -2147483648 keep their literal.
* ``int_arith_guard``: Q3, the int arithmetic forms of SQL Server's Msg 8115 get the range guard (every int type on
  Oracle, tinyint on PostgreSQL) in reads and writes; steps whose range stays in the type (DATEPART, -DAY(d), the
  smallint minus of a tinyint), a GROUP BY key and a random value get none; a step that the V01 range guard checks
  gets no second guard (a chain of smallint variables keeps the base size), and the control without that reader gives
  the second guard; a long expression grows with the square of its steps, and past the limit is refused; the control
  without the rule has no guard.
* ``tiny_float_round``: the STR(1E-300) form of the rare group: the exact rounding of a float takes the plain branch
  below 1E-280 on PostgreSQL, before 2^e leaves the range; F2, CAST(float AS decimal(10,2)), is certified exactly
  when the required cells of the bounds design (step 4) hold (``gq.required_verdict``).
* ``uuid_order_cut``: Q2, ORDER BY, ranges, MIN, MAX, GREATEST and LEAST of a uniqueidentifier are refused, ORDER BY
  NEWID() alone and the equality forms translate.
* ``branch_order``: the rare group, an ORDER BY inside a set-operation branch without parentheses is refused (Msg
  156); a parenthesized branch, the ORDER BY of the set operation and a TOP alone translate.
"""

import re

from .gq import required_verdict


def _refused(result, needle=None):
    return not result.ok and result.refusal.id == "R25" and (needle is None or needle in result.refusal.message)


def _flat(result):
    return " ".join((result.sql or "").split())


def sequence_places(env):
    from tsql_translator import tsql_dml
    refused = [
        ("read", "SELECT TOP 1 NEXT VALUE FOR seq_dml AS v FROM w_matrix", 11739),
        ("write", "INSERT INTO w_bag (t_bi) SELECT TOP (5) NEXT VALUE FOR seq_dml FROM w_matrix", 11739),
        ("read", "SET ROWCOUNT 2; SELECT NEXT VALUE FOR seq_dml AS v FROM w_matrix; SET ROWCOUNT 0", 11739),
        ("read", "SELECT NEXT VALUE FOR seq_dml AS v FROM w_matrix ORDER BY id OFFSET 1 ROWS", 11723),
        ("read", "SELECT COUNT(NEXT VALUE FOR seq_dml) AS v FROM w_matrix", 11725),
        ("read", "SELECT MAX(NEXT VALUE FOR seq_dml) AS v FROM w_matrix", 11725),
        ("write", "INSERT INTO w_bag (t_bi) SELECT MAX(NEXT VALUE FOR seq_dml) FROM w_matrix", 11725),
        ("read", "SELECT d.v FROM (VALUES (NEXT VALUE FOR seq_dml)) AS d(v)", 11719)]
    for mode, text, number in refused:
        for target in env.targets:
            result = env.translate(text, target, mode)
            env.check("%s .. is refused with Msg %d on %s" % (text[:70], number, target),
                      _refused(result, "Msg %d" % number), result.sql or result.refusal)
    allowed = [
        ("read", "SELECT NEXT VALUE FOR seq_dml AS v, s_int FROM w_matrix"),
        ("read", "SET ROWCOUNT 0; SELECT NEXT VALUE FOR seq_dml AS v FROM w_matrix"),
        ("write", "INSERT INTO w_bag (t_bi) VALUES (NEXT VALUE FOR seq_dml)"),
        ("write", "INSERT INTO w_bag (t_bi, t_int) VALUES (NEXT VALUE FOR seq_dml, 1), (NEXT VALUE FOR seq_dml, 2)"),
        ("write", "INSERT INTO w_bag (t_bi) SELECT NEXT VALUE FOR seq_dml FROM w_matrix"),
        ("write", "UPDATE w_matrix SET t_bi = NEXT VALUE FOR seq_dml WHERE id = 1")]
    for mode, text in allowed:
        for target in env.targets:
            result = env.translate(text, target, mode)
            env.check("%s .. translates on %s (NEXT VALUE FOR is allowed there)" % (text[:70], target),
                      result.ok, result.refusal)
    original = tsql_dml.SEQUENCE_LIMITS
    try:
        tsql_dml.SEQUENCE_LIMITS = (type("NoLimit", (), {}),)
        result = env.translate(refused[0][1], "postgres")
        env.check("control: without the TOP check SELECT TOP 1 NEXT VALUE FOR .. translates (the check sees the TOP)",
                  result.ok, result.refusal)
    finally:
        tsql_dml.SEQUENCE_LIMITS = original


def newid_upper(env):
    import importlib.util
    for mode, text in (("read", "SELECT NEWID() AS g"), ("write", "INSERT INTO w_bag (t_uid) VALUES (NEWID())")):
        result = env.translate(text, "oracle", mode)
        env.check("%s is the upper-case text on oracle (UPPER, no LOWER)" % text,
                  result.ok and "UPPER(" in result.sql and "LOWER(" not in result.sql, result.sql or result.refusal)
    spec = importlib.util.spec_from_file_location("gv_fixture", env.tool_dir / "tests" / "tsql_fixture" /
                                                  "fixture.py")
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    guid = "9ded433b-4916-51e1-a48e-2e443f1266b3"
    env.check("the Oracle uuid rows of the engine fixture are upper case (the X24 literal compares upper case)",
              fixture.literal("oracle", "uuid", guid) == "'%s'" % guid.upper()
              and fixture.literal("postgres", "uuid", guid) == "'%s'::uuid" % guid
              and fixture.literal("mssql", "uuid", guid) == "'%s'" % guid,
              [fixture.literal(e, "uuid", guid) for e in ("oracle", "postgres", "mssql")])


def _pattern_sources(sql):
    """The first argument of every Oracle REGEXP_LIKE whose pattern holds UNISTR, as SQL text."""
    import sqlglot
    from sqlglot import exp
    from tsql_translator import tsql_dialects
    out = []
    for node in sqlglot.parse_one(sql, read=tsql_dialects.OracleX).walk():
        if isinstance(node, exp.RegexpLike) and "UNISTR" in node.expression.sql(dialect="oracle").upper():
            out.append(node.this.sql(dialect="oracle"))
        elif isinstance(node, exp.Anonymous) and node.name.upper() == "REGEXP_LIKE" and len(node.expressions) > 1 \
                and "UNISTR" in node.expressions[1].sql(dialect="oracle").upper():
            out.append(node.expressions[0].sql(dialect="oracle"))
    return out


def national_patterns(env):
    from tsql_translator import tsql_expr
    forms = [("read", "SELECT TRY_CAST(s_vc AS money) AS v FROM w_matrix"),
             ("read", "SELECT CAST(s_vc AS float) AS v FROM w_matrix"),
             ("read", "SELECT TRY_CAST(s_vc AS real) AS v FROM w_matrix"),
             ("read", "SELECT TRY_CAST(e_nvc AS float) AS v FROM w_edge"),
             ("read", "SELECT CAST(CAST(s_vc AS varchar(max)) AS float) AS v FROM w_matrix"),
             ("write", "UPDATE w_matrix SET t_mon = s_vc WHERE id = 1")]
    for mode, text in forms:
        result = env.translate(text, "oracle", mode)
        sources = _pattern_sources(result.sql) if result.ok else []
        env.check("%s .. reads the source of each UNISTR pattern in the national character set on oracle "
                  "(TO_NCHAR / TO_NCLOB)" % text[:70],
                  result.ok and sources and all(re.match(r"(?i)TO_NC(HAR|LOB)\(", s) for s in sources),
                  sources or result.refusal or result.sql)
        result = env.translate(text, "postgres", mode)
        env.check("%s .. has no national conversion on postgres" % text[:70],
                  not result.ok or "TO_NCHAR" not in result.sql.upper(), result.sql)
    for text, wanted in (("SELECT TRY_CAST(CAST(s_vc AS varchar(4000)) AS money) AS v FROM w_matrix", "TO_NCLOB"),
                         ("SELECT TRY_CAST(CAST(s_vc AS varchar(2000)) AS money) AS v FROM w_matrix", "TO_NCHAR")):
        result = env.translate(text, "oracle")
        sources = _pattern_sources(result.sql) if result.ok else []
        env.check("%s .. reads the source with %s on oracle (an NVARCHAR2 holds 2000 characters)"
                  % (text[:70], wanted), result.ok and sources and all(s.upper().startswith(wanted + "(")
                                                                        for s in sources), sources or result.refusal)
    original = tsql_expr._try_match

    def base_match(value, template, rc):
        return tsql_expr.fn("REGEXP_LIKE", value, tsql_expr._try_pattern(template, rc)) if rc.oracle else \
            original(value, template, rc)
    try:
        tsql_expr._try_match = base_match
        result = env.translate(forms[0][1], "oracle")
        sources = _pattern_sources(result.sql) if result.ok else []
        env.check("control: with the base match the Oracle pattern source is the VARCHAR2 column",
                  result.ok and any(not re.match(r"(?i)TO_NC(HAR|LOB)\(", s) for s in sources),
                  sources or result.refusal)
    finally:
        tsql_expr._try_match = original


def float_literals(env):
    from tsql_translator import tsql_expr
    reads = [("SELECT 1E-300 AS a, 1E308 AS b, -1.5E-200 AS c, 2e0 AS d", ("1E-300D", "1E308D", "-1.5E-200D", "2e0D")),
             ("SELECT CONCAT(1E-300, '|') AS v", ("1E-300D",)),
             ("SELECT LEFT(1E-300, 30) AS v", ("1E-300D",)),
             ("SELECT CASE WHEN 1E-300 > 0 THEN 'pos' ELSE 'zero' END AS v", ("1E-300D > 0",))]
    reads += [("DECLARE @f float = 1E-300; SELECT @f AS v", ("1e-300D",)),
              ("DECLARE @f float = 1E308; SELECT @f AS v", ("1e+308D",)),
              ("DECLARE @f float; SET @f = 1E2; SELECT @f / 3 AS v", ("100.0E0D / 3",))]
    writes = [("INSERT INTO w_bag (t_flt) VALUES (1E-300)", ("1E-300D",)),
              ("DECLARE @f float = 1E-300; INSERT INTO w_bag (t_flt) VALUES (@f)", ("1e-300D",)),
              ("UPDATE w_matrix SET t_flt = 1E-300 WHERE id = 1", ("1E-300D",)),
              ("INSERT INTO w_bag (t_flt, t_int) VALUES (1E-300, 1), (2.5E0, 2)", ("1E-300D", "2.5E0D"))]
    for mode, forms in (("read", reads), ("write", writes)):
        for text, needles in forms:
            result = env.translate(text, "oracle", mode)
            sql = _flat(result)
            bare = [n for n in re.findall(r"\b[0-9.]+[eE][+-]?[0-9]+(?![0-9dD])", sql)
                    if not tsql_expr.number_holds(n)]
            env.check("%s .. writes every float literal as a BINARY_DOUBLE literal on oracle" % text[:70],
                      result.ok and all(n in sql for n in needles) and not bare, bare or sql or result.refusal)
            result = env.translate(text, "postgres", mode)
            env.check("%s .. keeps the literal on postgres (no D suffix)" % text[:70],
                      result.ok and not re.search(r"[0-9][eE][+-]?[0-9]+[dD]\b", result.sql), _flat(result))
    result = env.translate("SELECT s_flt * 1E-300 AS v FROM w_matrix", "oracle")
    env.check("the Infinity or NaN of the arithmetic of a BINARY_DOUBLE literal raises at its exit on oracle "
              "(x05_float_exit)", result.ok and "IS NAN OR" in _flat(result) and "IS INFINITE" in _flat(result),
              _flat(result) or result.refusal)
    result = env.translate("DECLARE @d decimal(5,2) = 1.5; DECLARE @i int = 3; SELECT @d AS a, @i * 2 AS b",
                           "oracle")
    env.check("the value of a decimal or an int variable stays a NUMBER literal on oracle (only float values)",
              result.ok and "1.50" in result.sql and "3 * 2" in result.sql and not re.search(r"[0-9][dD]\b",
                                                                                             result.sql),
              _flat(result) or result.refusal)
    result = env.translate("SELECT TRY_CAST(s_vc AS decimal(29,0)) AS v FROM w_matrix", "oracle")
    env.check("a rule's own NUMBER constant (1E29 of the decimal range check) stays a NUMBER literal on oracle",
              result.ok and "1E29" in result.sql and "1E29D" not in result.sql, _flat(result) or result.refusal)
    original = tsql_expr.float_literal
    try:
        tsql_expr.float_literal = lambda node: False
        result = env.translate(reads[0][0], "oracle")
        env.check("control: without the literal owner the Oracle literal is the NUMBER 1E-300",
                  result.ok and "1E-300D" not in result.sql and "1E-300" in result.sql, _flat(result))
    finally:
        tsql_expr.float_literal = original


def wide_int_literals(env):
    forms = [("SELECT 9223372036854775807 + 1 AS v", "CAST(9223372036854775807 AS NUMERIC) + 1"),
             ("SELECT 3000000000 * s_int AS v FROM w_matrix", "CAST(3000000000 AS NUMERIC) * s_int"),
             ("SELECT -3000000000 + 1 AS v", "-CAST(3000000000 AS NUMERIC) + 1")]
    for text, needle in forms:
        result = env.translate(text, "postgres")
        env.check("%s is a NUMERIC operand on postgres (SQL Server types the literal decimal)" % text,
                  result.ok and needle in _flat(result), _flat(result) or result.refusal)
        result = env.translate(text, "oracle")
        env.check("%s keeps the literal on oracle (NUMBER)" % text,
                  result.ok and "AS NUMERIC" not in result.sql, _flat(result) or result.refusal)
    for text in ("SELECT id FROM w_matrix WHERE s_bi = 3000000000", "SELECT -2147483648 - 1 AS v",
                 "SELECT 2147483647 + 1 AS v"):
        result = env.translate(text, "postgres")
        env.check("%s keeps its literals on postgres" % text,
                  result.ok and "NUMERIC" not in result.sql, _flat(result) or result.refusal)


def _guards(sql):
    return re.findall(r"WHEN NOT (.+?) BETWEEN (-?[0-9]+) AND (-?[0-9]+) THEN", sql)


def int_arith_guard(env):
    oracle = [("SELECT s_int * s_int AS v FROM w_matrix", "2147483647"),
              ("SELECT 2147483647 + 1 AS v", "2147483647"),
              ("SELECT -s_int AS v FROM w_matrix", "2147483647"),
              ("SELECT ABS(s_int) AS v FROM w_matrix", "2147483647"),
              ("SELECT s_si + s_si AS v FROM w_matrix", "32767"),
              ("SELECT s_ti + s_ti AS v FROM w_matrix", "255"),
              ("SELECT s_bi * s_bi AS v FROM w_matrix", "9223372036854775807"),
              ("DECLARE @a int = 2147483647; SELECT @a + 1 AS v", "2147483647")]
    for text, high in oracle:
        result = env.translate(text, "oracle")
        found = _guards(_flat(result))
        env.check("%s has the range guard of its int type on oracle (high %s, the overflow of NUMBER(1))"
                  % (text, high), result.ok and len(found) == 1 and found[0][2] == high
                  and "AS NUMBER(1))" in result.sql, _flat(result) or result.refusal)
    writes = ["INSERT INTO w_bag (t_bi) SELECT s_int * s_int FROM w_matrix",
              "UPDATE w_matrix SET t_bi = s_int * s_int WHERE id = 1",
              "INSERT INTO w_bag (t_bi, t_int) VALUES (2147483647 + 1, 1), (5, 2)",
              "UPDATE w_matrix SET t_int = t_int + 1"]
    for text in writes:
        result = env.translate(text, "oracle", "write")
        env.check("%s .. has the int range guard on oracle (write)" % text[:70],
                  result.ok and len(_guards(_flat(result))) == 1, _flat(result) or result.refusal)
    result = env.translate("SELECT s_ti + s_ti AS a, s_int * s_int AS b FROM w_matrix", "postgres")
    found = _guards(_flat(result))
    env.check("postgres guards tinyint + tinyint (0 to 255, SMALLINT holds more) and not int * int (INT raises)",
              result.ok and [(low, high) for _, low, high in found] == [("0", "255")], _flat(result) or result.refusal)
    result = env.translate("INSERT INTO w_bag (t_ti) SELECT s_ti + s_ti FROM w_matrix", "postgres", "write")
    env.check("postgres guards tinyint + tinyint in a write", result.ok and len(_guards(_flat(result))) == 1,
              _flat(result) or result.refusal)
    safe = ["SELECT YEAR(s_date) * 100 + MONTH(s_date) AS ym FROM w_matrix",
            "SELECT DATEADD(day, -DAY(s_date) + 1, s_date) AS d, -s_ti - s_ti AS n FROM w_matrix",
            "SELECT DATEPART(weekday, s_date) + 1 AS a, DATEPART(hour, s_dtm) * 60 + DATEPART(minute, s_dtm) AS b "
            "FROM w_matrix",
            "SELECT ROW_NUMBER() OVER (ORDER BY id) - 1 AS r FROM w_matrix",
            "SELECT s_si * 2 AS a, s_ti * 2 AS b, s_int + 0 AS c, s_int / 2 + 1 AS d, LEN(s_vc) + 1 AS e FROM w_matrix",
            "SELECT -1 AS a, 5 + 3 AS b, -2147483648 AS c"]
    for text in safe:
        result = env.translate(text, "oracle")
        env.check("%s .. needs no guard on oracle (every step stays in its type)" % text[:70],
                  result.ok and not _guards(_flat(result)), _flat(result) or result.refusal)
    narrow = ["SELECT -s_ti AS a, -DAY(s_date) AS b, ROUND(s_ti, 0) + ROUND(s_ti, 0) AS c FROM w_matrix",
              "SELECT DATEADD(dd, -(DAY(s_date) - 1), s_date) AS d, DAY(s_date) * DAY(s_date) AS e FROM w_matrix"]
    for text in narrow:
        result = env.translate(text, "postgres")
        env.check("%s .. has no tinyint guard on postgres (the minus of a tinyint is a smallint, DAY and ROUND "
                  "are int)" % text[:70], result.ok and not _guards(_flat(result)), _flat(result) or result.refusal)
    from tsql_translator import tsql_expr
    from sqlglot import exp
    original = tsql_expr._int_leaf_type
    plain = tsql_expr._plain_type

    def owner_type(node, rc):
        dtype = tsql_expr.sql_type(node, rc)
        return dtype.this if dtype is not None and dtype.this in tsql_expr.INT_RANGES else None

    def sqlglot_day(node):
        return tsql_expr.tsql_type(node) if isinstance(node, (exp.Year, exp.Month, exp.Day)) else plain(node)
    try:
        tsql_expr._int_leaf_type = owner_type
        tsql_expr._plain_type = sqlglot_day
        result = env.translate(narrow[1], "postgres")
        env.check("control: with SQLGlot's type of DAY (tinyint) in the owner and the owner type as the leaf type, "
                  "DAY(d) * DAY(d) gets the 0 to 255 guard on postgres",
                  result.ok and _guards(_flat(result)), _flat(result) or result.refusal)
    finally:
        tsql_expr._int_leaf_type = original
        tsql_expr._plain_type = plain
    chains = ["DECLARE @a smallint = 1; SELECT @a + s_si + s_si + s_si + s_si + s_si AS n FROM w_matrix",
              "DECLARE @a tinyint = 200; SELECT @a + @a AS n"]
    for text in chains:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s .. has the V01 range guard and no second guard on %s" % (text[:70], target),
                      result.ok and not _guards(_flat(result)) and "BETWEEN" in result.sql,
                      _flat(result)[:300] or result.refusal)
    result = env.translate("DECLARE @a smallint = 1; SELECT @a + (s_si + s_si) AS n FROM w_matrix", "oracle")
    env.check("the top under a V01 guard (@a + (s_si + s_si)) is checked by the V01 guard alone on oracle (the "
              "guard checks the top, not each inner step)",
              result.ok and not _guards(_flat(result)) and "BETWEEN" in result.sql, _flat(result) or result.refusal)
    original = tsql_expr._v01_guard_range
    try:
        tsql_expr._v01_guard_range = lambda node: None
        result = env.translate(chains[1], "oracle")
        env.check("control: without the V01 guard reader @a + @a of a tinyint gets a second guard on oracle",
                  result.ok and _guards(_flat(result)), _flat(result) or result.refusal)
    finally:
        tsql_expr._v01_guard_range = original
    result = env.translate("SELECT s_int + s_si AS k, COUNT(*) AS n FROM w_matrix GROUP BY s_int + s_si", "oracle")
    flat = _flat(result)
    env.check("the GROUP BY key stays bare and the select item is guarded on oracle (built from the key)",
              result.ok and len(_guards(flat)) == 1 and flat.endswith("GROUP BY S_INT + S_SI"), flat or result.refusal)
    result = env.translate("SELECT (s_int + s_si) * 2 - s_ti AS v FROM w_matrix", "oracle")
    env.check("an expression of 3 steps has one guard of its top on oracle (no guard inside a guard)",
              result.ok and len(_guards(_flat(result))) == 1 and _flat(result).count("CASE") == 1,
              _flat(result) or result.refusal)
    sizes = []
    for steps in (2, 4, 8, 16):
        text = "SELECT %s AS v FROM w_matrix" % " + ".join(["s_int"] * (steps + 1))
        result = env.translate(text, "oracle")
        sizes.append(len(result.sql or "") if result.ok and len(_guards(_flat(result))) == 1 else None)
    env.check("a chain of 2, 4, 8 and 16 steps translates with one guard of its top and grows linearly with its "
              "steps (sizes %s)" % sizes,
              None not in sizes and sizes[3] < 2.5 * sizes[2] and sizes[3] < 4000, sizes)
    text = "SELECT %s AS v FROM w_matrix" % " + ".join(["s_int"] * 40)
    result = env.translate(text, "oracle")
    env.check("an int expression of 39 steps translates with one guard on oracle (no step limit)",
              result.ok and len(_guards(_flat(result))) == 1, result.refusal or _flat(result)[:200])
    result = env.translate("SELECT CAST(s_int * s_int AS bigint) AS v FROM w_matrix", "oracle")
    env.check("the int step inside a CAST to bigint is guarded on oracle (SQL Server raises before the CAST)",
              result.ok and len(_guards(_flat(result))) == 1, _flat(result) or result.refusal)
    result = env.translate("SELECT s_int * s_int AS v FROM w_matrix", "oracle", disabled=("X05",))
    env.check("control: without the X05 rules s_int * s_int has no guard on oracle",
              result.ok and not _guards(_flat(result)), _flat(result) or result.refusal)


def tiny_float_round(env):
    result = env.translate("SELECT ROUND(1E-300, 2) AS s", "postgres")
    flat = _flat(result)
    env.check("rare: ROUND(1E-300, 2) rounds below 1E-280 as NUMERIC on postgres, before POWER(2, e) leaves the "
              "double range", result.ok and "OR ABS(CAST(1E-300 AS DOUBLE PRECISION)) < 1E-280 THEN "
                                            "ROUND(CAST(CAST(1E-300 AS DOUBLE PRECISION) AS DECIMAL), 2)" in flat,
              flat or result.refusal)
    result = env.translate("SELECT 'x' + STR(1E-300) AS s", "postgres")
    flat = _flat(result)
    env.check("rare: STR(1E-300) reads the 17-digit decimal on postgres (no POWER(2, e) to leave the double range)",
              result.ok and "CAST(TO_CHAR(CAST(1E-300 AS DOUBLE PRECISION), '9.9999999999999999EEEE') AS DECIMAL)"
              in flat and "POWER(" not in flat, flat or result.refusal)
    for target in env.targets:
        ok, detail = required_verdict(env, "SELECT CAST(s_flt AS decimal(10,2)) AS v FROM w_matrix", target, "read",
                                      "float", "decimal(10,2)", "cast", "column")
        env.check("CAST(float AS decimal(10,2)) is certified exactly when the required cells of the binary64 "
                  "rounding and the bounds of decimal hold (the bounds design, step 4) "
                  "on %s" % target, ok, detail)


def uuid_order_cut(env):
    refused = [("read", "SELECT TOP 1 customer_id FROM customers ORDER BY customer_guid", "ORDER BY"),
               ("write", "INSERT INTO t_ident (name) SELECT TOP 1 code FROM customers ORDER BY customer_guid",
                "ORDER BY"),
               ("read", "SELECT ROW_NUMBER() OVER (ORDER BY customer_guid) AS r FROM customers", "ORDER BY"),
               ("read", "SELECT customer_guid FROM customers ORDER BY 1", "ORDER BY"),
               ("read", "SELECT customer_guid AS g FROM customers ORDER BY g", "ORDER BY"),
               ("read", "SELECT customer_guid FROM customers UNION SELECT customer_guid FROM customers ORDER BY 1",
                "ORDER BY"),
               ("read", "SELECT NEWID() AS g ORDER BY 1", "ORDER BY"),
               ("read", "SELECT MIN(customer_guid) AS m FROM customers", "MIN"),
               ("read", "SELECT MAX(customer_guid) AS m FROM customers", "MAX"),
               ("read", "SELECT customer_id FROM customers WHERE customer_guid > CAST('00000000-0000-0000-0000-"
                        "000000000001' AS uniqueidentifier)", "a range comparison"),
               ("read", "SELECT customer_id FROM customers WHERE customer_guid BETWEEN '00000000-0000-0000-0000-"
                        "000000000001' AND '10000000-0000-0000-0000-000000000000'", "BETWEEN"),
               ("read", "SELECT customer_id FROM customers WHERE customer_guid > ALL (SELECT customer_guid FROM "
                        "customers WHERE customer_id = 1)", "a range comparison")]
    for mode, text, what in refused:
        for target in env.targets:
            result = env.translate(text, target, mode)
            env.check("%s .. is refused (%s of a uniqueidentifier) on %s" % (text[:70], what, target),
                      _refused(result, "%s of a uniqueidentifier" % what), _flat(result) or result.refusal)
    allowed = [("read", "SELECT TOP 3 customer_id FROM customers ORDER BY NEWID()"),
               ("read", "SELECT customer_id, ROW_NUMBER() OVER (ORDER BY NEWID()) AS r FROM customers"),
               ("write", "INSERT INTO t_ident (name) SELECT TOP 1 code FROM customers ORDER BY NEWID()"),
               ("read", "SELECT customer_id FROM customers WHERE customer_guid = '9ded433b-4916-51e1-a48e-"
                        "2e443f1266b3'"),
               ("read", "SELECT customer_guid, COUNT(*) AS n FROM customers GROUP BY customer_guid"),
               ("read", "SELECT DISTINCT customer_guid FROM customers"),
               ("read", "SELECT customer_id FROM customers ORDER BY CAST(customer_guid AS varchar(36))")]
    for mode, text in allowed:
        for target in env.targets:
            result = env.translate(text, target, mode)
            env.check("%s .. translates on %s (not a uniqueidentifier order)" % (text[:70], target),
                      result.ok, result.refusal)


def branch_order(env):
    refused = [("read", "SELECT TOP 3 id, val FROM m_source ORDER BY id UNION ALL SELECT id + 100, val FROM m_source"),
               ("read", "SELECT id FROM m_source EXCEPT SELECT TOP 1 id FROM m_source ORDER BY id INTERSECT SELECT id "
                        "FROM m_source"),
               ("write", "INSERT INTO m_target (id, val) SELECT TOP 3 id, val FROM m_source ORDER BY id UNION ALL "
                         "SELECT id + 100, val FROM m_source")]
    for mode, text in refused:
        for target in env.targets:
            result = env.translate(text, target, mode)
            env.check("rare: %s .. is refused (Msg 156) on %s" % (text[:70], target),
                      _refused(result, "Msg 156"), _flat(result) or result.refusal)
    allowed = ["(SELECT TOP 3 id, val FROM m_source ORDER BY id) UNION ALL SELECT id + 100, val FROM m_source",
               "SELECT id, val FROM m_source UNION ALL SELECT id + 100, val FROM m_source ORDER BY id",
               "SELECT id, val FROM m_source UNION ALL SELECT TOP 2 id, val FROM m_source ORDER BY id",
               "SELECT TOP 3 id, val FROM m_source UNION ALL SELECT id + 100, val FROM m_source"]
    for text in allowed:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("rare: %s .. translates on %s" % (text[:70], target), result.ok, result.refusal)


CHECKS = [sequence_places, newid_upper, national_patterns, float_literals, wide_int_literals, int_arith_guard,
          tiny_float_round, uuid_order_cut, branch_order]
