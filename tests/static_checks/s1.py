"""Static checks of variables without a catalogue, of the type of AT TIME ZONE, and of the output names in ORDER BY.
No engine: the engine proof is the corpus cases (measured on SQL Server 2022, Oracle XE 18c and PostgreSQL 16).

* ``no_catalogue_variable_forms`` (both targets): with no catalogue (``schema`` None, W19 "all tables") the value of a
  variable keeps its declared type (``tsql_typing._take_type``: the branch of ``p7_types`` with no catalogue annotates
  a copy and takes its types, as ``type_tree`` does, so the ``tsql_type`` mark of a V01 value survives). For each
  declared type family the translation of the value with no catalogue equals its translation with the fixture
  catalogue (names compared in upper case) in the select list, in WHERE against a column and inside arithmetic.
  Measured: ``DECLARE @x decimal(10,2) = 1.10; SELECT @x`` is 1.10 on SQL Server; with no catalogue the translator
  wrote ``1.1D`` on Oracle and ``CAST(1.1 AS DOUBLE PRECISION)`` on PostgreSQL, and 12345678901234567.89 became
  1.2345678901234568e+16. The named differences (``NOCAT_DIFFERENCES``) are of the column, not of the value: the
  catalogue types the column. The time family is compared against a column of a VALUES table (the fixture has no time
  column); a uniqueidentifier has no arithmetic (SQL Server Msg 8117).
* ``zone_value_typed`` (both targets): ``x AT TIME ZONE 'zone'`` has the type datetimeoffset(n) of SQL Server
  (``tsql_types._zone_type``; measured with ``sys.dm_exec_describe_first_result_set``: datetime gives
  datetimeoffset(3), smalldatetime and datetime2(0) datetimeoffset(0), datetime2(6) datetimeoffset(6), datetime2
  datetimeoffset(7), datetimeoffset(2) datetimeoffset(2); a date, a time and a text raise Msg 8116 and keep no type),
  so the edge pass plans the edges above it with the datetimeoffset rules. The comparisons (cases a1, a2, a3, a4, a8,
  a12, a13, a14: ``<``, ``>``, ``>=``, ``=``, BETWEEN and IN against a datetimeoffset value, SYSDATETIMEOFFSET() or
  another AT TIME ZONE value) translate on both targets (measured: each passes on SQL Server 2022, Oracle and
  PostgreSQL); they were refused before (R25, the type of the value is not known). A comparison with a datetime2 value
  stays refused (R25), and the other functions of unknown type stay refused (the owner is not wider than AT TIME
  ZONE).
* ``order_output_names`` (both targets): in the saved select items of the ORDER BY check (``r1.order_twice_refused``)
  an item has an output name only when it is a column reference or has an alias (also the string form ``'v' = expr``,
  whose source is its expression); a literal, a variable, an expression and a function call have none
  (``tsql_windows._order_items``). Measured on SQL Server 2022: ``SELECT 'status', status FROM orders ORDER BY status,
  1``, ``DECLARE @order_id int = 7; SELECT TOP 3 @order_id, order_id .. ORDER BY order_id, 1`` and ``CAST(order_id AS
  varchar(10)), order_id .. ORDER BY order_id, 1`` return rows (they were refused with Msg 169 before); ``'order_id',
  order_id .. ORDER BY order_id, 2``, ``@v, order_id AS v .. ORDER BY v, order_id`` and ``'v' = order_id .. ORDER BY
  v, order_id`` are Msg 169 (they were translated before).
"""

NOCAT_FAMILIES = (
    ("decimal", "decimal(20,2)", "12345678901234567.89", "e_dec > @v", "@v + 1"),
    ("decimal(10,2)", "decimal(10,2)", "1.10", "total_amount > @v", "@v * 2"),
    ("numeric", "numeric(5,1)", "2.5", "e_dec > @v", "@v / 3"),
    ("money", "money", "123456789012.3456", "e_mon > @v", "@v * 2"),
    ("smallmoney", "smallmoney", "2.5", "e_smon > @v", "@v + 1"),
    ("float", "float", "1.1", "e_flt > @v", "@v * 2"),
    ("real", "real", "1.1", "e_real > @v", "@v * 2"),
    ("tinyint", "tinyint", "7", "e_ti > @v", "@v + 1"),
    ("smallint", "smallint", "7", "e_si > @v", "@v / 2"),
    ("int", "int", "7", "e_int > @v", "@v / 2"),
    ("bigint", "bigint", "9007199254740993", "e_bi > @v", "@v + 1"),
    ("bit", "bit", "1", "e_bit = @v", "@v + 1"),
    ("char", "char(5)", "'ab'", "e_ch > @v", "@v + 'x'"),
    ("varchar", "varchar(10)", "'ab'", "e_vc > @v", "@v + 'x'"),
    ("nvarchar", "nvarchar(10)", "N'ab'", "e_nvc > @v", "@v + N'x'"),
    ("date", "date", "'2024-01-31'", "e_date > @v", "DATEADD(day, 1, @v)"),
    ("time", "time", "'10:11:12.1234567'", None, "DATEADD(hour, 1, @v)"),
    ("datetime", "datetime", "'2024-01-31 10:11:12.123'", "e_dtm > @v", "@v + 1"),
    ("datetime2", "datetime2", "'2024-01-31 10:11:12.1234567'", "e_dt2 > @v", "DATEADD(day, 1, @v)"),
    ("smalldatetime", "smalldatetime", "'2024-01-31 10:11'", "e_sdt > @v", "@v + 1"),
    ("datetimeoffset", "datetimeoffset", "'2024-01-31 10:11:12 +08:00'", "e_dt2 > @v", "DATEADD(day, 1, @v)"),
    ("uniqueidentifier", "uniqueidentifier", "'6F9619FF-8B86-D011-B42D-00C04FC964FF'", "e_uid = @v", None),
)
NOCAT_DIFFERENCES = {
    ("bit", "where", "postgres"): ("E_BIT = 1", "E_BIT = TRUE",
                                   "the catalogue types e_bit as bit, a boolean on PostgreSQL; with no catalogue the "
                                   "column type is unknown and the value keeps its select-list form"),
}


def _nocat_forms():
    for family, declared, literal, where, arith in NOCAT_FAMILIES:
        head = "DECLARE @v %s = %s; " % (declared, literal)
        yield family, "select", head + "SELECT @v AS v"
        if where is not None and where.startswith("total_amount"):
            yield family, "where", head + "SELECT order_id FROM orders WHERE " + where
        elif where is not None:
            yield family, "where", head + "SELECT id FROM w_edge WHERE " + where
        else:
            yield family, "where", head + "SELECT t.v FROM (VALUES (CAST('11:00:00' AS %s))) AS t(v) WHERE t.v > @v" % (
                declared)
        if arith is not None:
            yield family, "arith", head + "SELECT %s AS v" % arith


def _form(result):
    if not result.ok:
        return "R %s %s" % (result.refusal.id, result.refusal.message)
    return " ".join(result.sql.split()).upper()


def no_catalogue_variable_forms(env):
    from tsql_translator import tsql
    count = 0
    for family, place, text in _nocat_forms():
        for target in env.targets:
            bare = tsql.translate(text, tsql.Context(target=target, mode="read", schema=None, options=tsql.Options()))
            typed = env.translate(text, target)
            nocat, cat = _form(bare), _form(typed)
            named = NOCAT_DIFFERENCES.get((family, place, target))
            if named is not None:
                env.check("%s: %s (%s, %s) with no catalogue differs from the fixture form only by the column: %s" % (
                    target, text, family, place, named[2]),
                    nocat != cat and named[0] in nocat and nocat.replace(named[0], named[1]) == cat,
                    "no catalogue: %s; catalogue: %s" % (nocat[:300], cat[:300]))
            else:
                env.check("%s: %s (%s, %s) with no catalogue translates as with the fixture catalogue (the declared "
                          "type of the variable value survives the typing pass with no catalogue)" % (
                              target, text, family, place),
                          nocat == cat, "no catalogue: %s; catalogue: %s" % (nocat[:300], cat[:300]))
            count += 1
    env.check("the family table covers every declared type family",
              {f for f, *_ in NOCAT_FAMILIES} >= {
                  "decimal", "numeric", "money", "smallmoney", "float", "real", "tinyint", "smallint", "int", "bigint",
                  "bit", "char", "varchar", "nvarchar", "date", "time", "datetime", "datetime2", "smalldatetime",
                  "datetimeoffset", "uniqueidentifier"} and count >= 120, count)


ZONE_TYPES = (("datetime", "datetimeoffset(3)"), ("smalldatetime", "datetimeoffset(0)"),
              ("datetime2(0)", "datetimeoffset(0)"), ("datetime2(6)", "datetimeoffset(6)"),
              ("datetime2", "datetimeoffset(7)"), ("datetimeoffset(2)", "datetimeoffset(2)"),
              ("datetimeoffset", "datetimeoffset(7)"), ("date", None), ("time", None), ("varchar(20)", None))
ZONE_COMPARED = (
    "SELECT order_id, IIF(order_date AT TIME ZONE 'UTC' < SYSDATETIMEOFFSET(), 1, 0) AS p FROM orders ORDER BY order_id",
    "SELECT order_id FROM orders WHERE order_date AT TIME ZONE 'UTC' BETWEEN CAST('2024-01-01 00:00:00 +08:00' AS "
    "datetimeoffset) AND SYSDATETIMEOFFSET() ORDER BY order_id",
    "SELECT order_id FROM orders WHERE order_date AT TIME ZONE 'UTC' AT TIME ZONE 'Singapore Standard Time' >= "
    "CAST('2024-01-01 00:00:00 +08:00' AS datetimeoffset) ORDER BY order_id",
    "SELECT COUNT(*) AS n FROM orders WHERE SYSDATETIMEOFFSET() AT TIME ZONE 'UTC' > CAST('2024-01-01 00:00:00 +08:00' "
    "AS datetimeoffset)",
    "SELECT order_id FROM orders WHERE order_date AT TIME ZONE 'UTC' > CAST('2024-01-15 08:00:00 +08:00' AS "
    "datetimeoffset) ORDER BY order_id",
    "SELECT order_id FROM orders WHERE order_date AT TIME ZONE 'UTC' >= SYSDATETIMEOFFSET() ORDER BY order_id",
    "SELECT order_id FROM orders WHERE order_date AT TIME ZONE 'UTC' = order_date AT TIME ZONE 'UTC' ORDER BY order_id",
    "SELECT order_id FROM orders WHERE order_date AT TIME ZONE 'UTC' IN (CAST('2024-01-15 08:00:00 +08:00' AS "
    "datetimeoffset)) ORDER BY order_id",
    "SELECT o.order_id FROM orders o JOIN customers c ON c.customer_id = o.customer_id AND o.order_date AT TIME ZONE "
    "'UTC' > CAST('2024-03-01 08:00:00 +08:00' AS datetimeoffset) ORDER BY o.order_id",
    "SELECT order_id FROM orders WHERE ordered_at AT TIME ZONE 'UTC' NOT BETWEEN CAST('2024-03-01 08:00:00 +08:00' AS "
    "datetimeoffset) AND CAST('2024-08-01 00:00:00 +08:00' AS datetimeoffset) ORDER BY order_id",
)
ZONE_REFUSED = (
    ("SELECT order_id FROM orders WHERE order_date AT TIME ZONE 'UTC' > SYSUTCDATETIME() ORDER BY order_id",
     "not measured (not supported yet"),
    ("SELECT order_id FROM orders WHERE ordered_at AT TIME ZONE 'UTC' > ordered_at ORDER BY order_id",
     "not measured (not supported yet"),
    ("SELECT order_id FROM orders WHERE APP_NAME() = 'x'", "is not known here"),
    ("SELECT order_id FROM orders WHERE dbo.fn_x(order_id) = 1", "is not known here"),
    ("SELECT order_id FROM orders WHERE DATE_BUCKET(week, 1, order_date) = '2024-01-01'", "is not known here"),
)


def zone_value_typed(env):
    from tsql_translator import tsql_base
    from tsql_translator import tsql_types
    from sqlglot import exp
    for source, expected in ZONE_TYPES:
        node = exp.AtTimeZone(this=exp.Cast(this=exp.Literal.string("2024-01-01"), to=tsql_base.build_type(source)),
                              zone=exp.Literal.string("UTC"))
        found = tsql_types.sql_type(node)
        found = found.sql(dialect="tsql").lower() if found is not None else None
        env.check("x AT TIME ZONE 'UTC' of a %s value has the type %s (SQL Server 2022 measured)" % (source, expected),
                  found == expected, found)
    for text in ZONE_COMPARED:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s translates (the AT TIME ZONE value is a datetimeoffset in the edge pass)" % (
                target, text), result.ok, result.refusal)
    for text, reason in ZONE_REFUSED:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s stays R25 (%s)" % (target, text, reason),
                      not result.ok and result.refusal.id == "R25" and reason in result.refusal.message,
                      result.refusal or " ".join((result.sql or "").split())[-200:])


ORDER_NAMED_KEPT = (
    "SELECT 'status', status FROM orders ORDER BY status, 1",
    "SELECT 'status', status, order_id FROM orders ORDER BY status, 1, order_id",
    "SELECT TOP 3 'order_id', order_id FROM orders ORDER BY order_id, 1",
    "SELECT TOP 3 'order_id', order_id FROM orders ORDER BY 1, order_id",
    "SELECT TOP 3 N'order_id', order_id FROM orders ORDER BY order_id, 1",
    "SELECT TOP 3 'status', status, order_id FROM orders ORDER BY 1, status, order_id",
    "DECLARE @order_id int = 7; SELECT TOP 3 @order_id, order_id FROM orders ORDER BY order_id, 1",
    "DECLARE @v int = 7; SELECT TOP 3 @v, order_id AS v FROM orders ORDER BY v, 1",
    "SELECT TOP 3 CAST(order_id AS varchar(10)), order_id FROM orders ORDER BY order_id, 1",
    "SELECT 'order_id', order_id FROM orders WHERE order_id < 1003 UNION ALL SELECT 'x', 0 ORDER BY order_id, 1",
    "SELECT 'status', status, order_id FROM orders ORDER BY status, 1, order_id OFFSET 0 ROWS FETCH NEXT 3 ROWS ONLY",
    "SELECT TOP 3 'v' = order_id, customer_id FROM orders ORDER BY v, 2",
    "DECLARE @x int = 7; SELECT TOP 3 'v' = @x, order_id FROM orders ORDER BY v, 2",
)
ORDER_NAMED_TWICE = (
    "SELECT TOP 3 'order_id', order_id FROM orders ORDER BY order_id, 2",
    "DECLARE @v int = 7; SELECT TOP 3 @v, order_id AS v FROM orders ORDER BY v, order_id",
    "DECLARE @v int = 7; SELECT TOP 3 @v, order_id AS v FROM orders ORDER BY v, 2",
    "SELECT TOP 3 'v' = order_id FROM orders ORDER BY v, order_id",
    "SELECT TOP 3 'v' = order_id + 1, order_id FROM orders ORDER BY v, order_id + 1",
    "SELECT TOP 3 'v' = order_id, customer_id FROM orders ORDER BY v, 1",
    "DECLARE @x int = 7; SELECT TOP 3 'v' = @x, order_id FROM orders ORDER BY v, 1",
    "SELECT TOP 3 v = order_id FROM orders ORDER BY v, order_id",
    "SELECT TOP 3 order_id + 0, order_id FROM orders ORDER BY 2, order_id",
    "SELECT 'order_id', order_id FROM orders WHERE order_id < 1003 UNION ALL SELECT 'x', 0 ORDER BY order_id, 2",
)


def order_output_names(env):
    for text in ORDER_NAMED_KEPT:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s translates (an item that is not a column and has no alias has no output name)" % (
                target, text), result.ok, result.refusal)
    for text in ORDER_NAMED_TWICE:
        for target in env.targets:
            result = env.translate(text, target)
            env.check("%s: %s is R25 (Msg 169: an alias or a column named twice)" % (target, text),
                      not result.ok and result.refusal.id == "R25" and "Msg 169" in result.refusal.message,
                      result.refusal or " ".join((result.sql or "").split())[-300:])


CHECKS = [no_catalogue_variable_forms, zone_value_typed, order_output_names]
