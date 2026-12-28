"""The facts of the schema document, the types of the columns and the steps of the pipeline."""

import copy
import json
import logging
import re
import sys
from pathlib import Path

import pytest

from tsql_translator import Refused, embed, translate, tsql, tsql_final, tsql_types

FIXTURE = json.loads((Path(__file__).resolve().parent / "tsql_corpus" / "schema_fixture.json").read_text(
    encoding="utf-8"))["catalogues"]
TARGETS = ("oracle", "postgres")
LIMITS = {"varchar(8000)": "varchar(8000)", "varchar(8001)": "varchar(max)", "char(8000)": "char(8000)",
          "char(8001)": "varchar(max)", "nvarchar(4000)": "nvarchar(4000)", "nvarchar(4001)": "nvarchar(max)",
          "nchar(4000)": "nchar(4000)", "nchar(4001)": "nvarchar(max)", "varbinary(8000)": "varbinary(8000)",
          "varbinary(8001)": "varbinary(max)", "binary(8000)": "binary(8000)", "binary(8001)": "varbinary(max)",
          "decimal(38,10)": "decimal(38,10)", "decimal(39,10)": "float", "decimal(5,5)": "decimal(5,5)",
          "decimal(5,6)": "float", "datetime2(7)": "datetime2(7)", "datetime2(8)": "datetime2(7)", "time(7)": "time(7)",
          "time(8)": "time(7)", "datetimeoffset(7)": "datetimeoffset(7)", "datetimeoffset(8)": "datetimeoffset(7)",
          "float(53)": "float(53)", "float(54)": "float"}
SQL_SERVER_TYPES = {
    "integer": "integer", "numeric(10, 2)": "numeric(10, 2)", "float(24)": "float(24)", "varchar(max)": "varchar(max)",
    "sysname": "nvarchar(128)", "rowversion": "binary(8)", "timestamp": "binary(8)", "dec(5,2)": "decimal(5,2)",
    "character varying(3)": "varchar(3)", "national character varying(3)": "nvarchar(3)", "double precision": "float",
    "national text": "ntext", "binary varying(8)": "varbinary(8)"}
ORACLE_TYPES = {
    "NUMBER": "float", "NUMBER(9)": "int", "NUMBER(10)": "bigint", "NUMBER(18)": "bigint",
    "NUMBER(19)": "decimal(19,0)", "NUMBER(10,2)": "decimal(10,2)", "NUMBER(38,38)": "decimal(38,38)",
    "NUMBER(5,6)": "float", "NUMBER(12,-2)": "float", "NUMBER(*,0)": "decimal(38,0)", "INTEGER": "decimal(38,0)",
    "DECIMAL": "decimal(38,0)", "DECIMAL(5,2)": "decimal(5,2)", "FLOAT(126)": "float", "BINARY_FLOAT": "real",
    "VARCHAR2(20 CHAR)": "varchar(20)", "VARCHAR(20)": "varchar(20)", "VARCHAR2(8000)": "varchar(8000)",
    "VARCHAR2(8001)": "varchar(max)", "NVARCHAR2(4000)": "nvarchar(4000)", "NVARCHAR2(4001)": "nvarchar(max)",
    "RAW(16)": "varbinary(16)", "RAW(8000)": "varbinary(8000)", "RAW(8001)": "varbinary(max)",
    "TIMESTAMP(7)": "datetime2(7)", "TIMESTAMP(9)": "datetime2(7)", "TIMESTAMP(6) WITH TIME ZONE": "datetimeoffset",
    "CLOB": "varchar(max)", "DATE": "datetime"}
POSTGRES_TYPES = {
    "numeric": "float", "numeric(38,10)": "decimal(38,10)", "numeric(39,10)": "float", "numeric(2,2)": "decimal(2,2)",
    "numeric(2,3)": "float", "numeric(10,-2)": "float", "dec(10,2)": "decimal(10,2)", "money": "money",
    "smallserial": "smallint", "serial": "int", "oid": "bigint", "float": "float", "float(24)": "real",
    "float(25)": "float", "character varying(4000)": "nvarchar(4000)", "character varying(4001)": "nvarchar(max)",
    "character varying": "nvarchar(4000)", "character(4000)": "nchar(4000)", "character(4001)": "nvarchar(max)",
    "national character varying(9)": "nvarchar(9)", "bpchar": "nvarchar(max)", "text": "nvarchar(max)",
    "public.citext": "nvarchar(max)", "name": "nvarchar(max)", "jsonb": "nvarchar(max)", "pg_catalog.int4": "int",
    "timestamp(3) without time zone": "datetime", "timestamp with time zone": "datetimeoffset",
    "time without time zone": "time", "  NUMERIC ( 12 , 2 )  ": "decimal(12,2)", "boolean": "bit"}
UNKNOWN_SQL_SERVER = ("dbo.PhoneNumber", "itn", "varchr(20)", "bogus((", "xml", "sql_variant", "hierarchyid",
                      "geography", "varchar(0)", "int(4)", "decimal(1,2,3)", "char(max)")
UNKNOWN_ORACLE = ("", None, "XMLTYPE", "INTERVAL DAY(2) TO SECOND(6)", "SHOP.PRICE_TYPE")
UNKNOWN_POSTGRES = ("", None, "mood", "shop.price_domain", "json", "xml", "inet", "interval", "bit(1)", "integer[]",
                    "character varying(20)[]", '"char"', "time with time zone", "interger")


def one_line(sql):
    return re.sub(r"\s+", " ", sql)


def spelled(target, name):
    return name.upper() if target == "oracle" and name.islower() else name


def table(target, name, columns, **extra):
    """A table of a schema document: ``columns`` is a list of names, of (name, type) or of column objects."""
    out = []
    for column in columns:
        if isinstance(column, str):
            column = (column, "integer" if target == "postgres" else "NUMBER(9)")
        if isinstance(column, tuple):
            column = {"name": column[0], "type" if target == "postgres" else "data_type": column[1]}
        out.append(dict(column, name=spelled(target, column["name"])))
    return dict({"name": spelled(target, name), "columns": out}, **(
        extra if target == "postgres" else {"owner": "APP", **extra}))


def document(target, *tables, **extra):
    if target == "postgres":
        return dict({"kind": "postgres", "database": "shop", "tables": list(tables)}, **extra)
    return dict({"kind": "oracle", "home": "HOME", "account": "APP", "objects": list(tables)}, **extra)


def fixture(target, category="query"):
    return FIXTURE[category][target]


def sql_of(sql, target, schema=None, mode="read"):
    return one_line(translate(sql, target, schema=schema, mode=mode).sql)


def refusal(sql, target, schema=None, mode="read"):
    with pytest.raises(Refused) as info:
        translate(sql, target, schema=schema, mode=mode)
    return info.value


def built_type(target, column):
    schema = embed.build_schema(document(target, table(target, "t", [dict(column, name="c")])))
    return schema.table(None, None, "t").columns["c"]


def order_by(sql):
    return sql.rpartition("ORDER BY")[2]


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("text", sorted({**SQL_SERVER_TYPES, **LIMITS}))
def test_tsql_type(target, text):
    column = built_type(target, {"tsql_type": text})
    assert column.known and column.tsql == {**SQL_SERVER_TYPES, **LIMITS}[text]


@pytest.mark.parametrize("target, key, types", [("oracle", "data_type", ORACLE_TYPES),
                                                ("postgres", "type", POSTGRES_TYPES)])
def test_target_type(target, key, types):
    found = {text: built_type(target, {key: text}) for text in types}
    assert {text: column.tsql for text, column in found.items()} == types
    assert all(column.known for column in found.values())


@pytest.mark.parametrize("target, key, types", [
    ("oracle", "tsql_type", UNKNOWN_SQL_SERVER), ("postgres", "tsql_type", UNKNOWN_SQL_SERVER),
    ("oracle", "data_type", UNKNOWN_ORACLE), ("postgres", "type", UNKNOWN_POSTGRES)])
def test_unknown_type(target, key, types):
    for text in types:
        column = built_type(target, {key: text})
        assert not column.known and not column.tsql, (text, column)
        schema = document(target, table(target, "t", ["id", {"name": "c", key: text}]))
        assert translate("SELECT c FROM t WHERE c IS NULL", target, schema=schema).warnings == ()
        result = translate("SELECT MAX(c) AS m FROM t", target, schema=schema)
        assert one_line(result.sql).upper() == 'SELECT MAX(C) AS %s FROM T' % ('"M"' if target == "oracle" else "M")
        assert [n.code for n in result.warnings] == ["W19"] and result.schema_state == "partial"


def test_spatial_type_is_not_unknown():
    for text in ("SDO_GEOMETRY", "MDSYS.SDO_GEOMETRY"):
        schema = document("oracle", table("oracle", "T", ["ID", ("SHAPE", text)]))
        assert translate("SELECT shape FROM t", "oracle", schema=schema).warnings == ()
        assert refusal("SELECT id FROM t WHERE shape = 'x'", "oracle", schema).code == "R45"


@pytest.mark.parametrize("target", TARGETS)
def test_limits_in_a_translation(target):
    schema = document(target, table(target, "t", [{"name": "w", "tsql_type": "decimal(38,10)"},
                                                  {"name": "x", "tsql_type": "decimal(39,10)"},
                                                  {"name": "s", "tsql_type": "nvarchar(4000)"},
                                                  {"name": "l", "tsql_type": "nvarchar(4001)"}]))
    assert "(38, 10))" in sql_of("SELECT w + 1 AS a FROM t", target, schema)
    assert "(38" not in sql_of("SELECT x + 1 AS a FROM t", target, schema)
    if target == "postgres":
        assert "4000" in sql_of("SELECT REPLICATE(s, 9000) AS a FROM t", target, schema)
        assert "4000" not in sql_of("SELECT REPLICATE(l, 9000) AS a FROM t", target, schema)


def test_oracle_timestamp_shows_seven_digits():
    schema = document("oracle", table("oracle", "T", [("A", "TIMESTAMP(9)")]))
    assert ".FF7'" in sql_of("SELECT CONVERT(varchar(40), a, 121) AS v FROM t", "oracle", schema)


def test_an_expression_reads_a_postgres_money_column_as_a_number():
    schema = document("postgres", table("postgres", "t", ["id", ("m", "money")]))
    for sql, want in (
            ("SELECT m FROM t WHERE m IS NOT NULL", "SELECT m FROM t WHERE NOT m IS NULL"),
            ("SELECT m * 1.5 AS a FROM t WHERE m = 5",
             "SELECT CAST(m AS DECIMAL) * 1.5 AS a FROM t WHERE CAST(m AS DECIMAL) = 5"),
            ("SELECT x.m * 1.5 AS a FROM (SELECT * FROM t) x",
             "SELECT CAST(x.m AS DECIMAL) * 1.5 AS a FROM ( SELECT * FROM t ) AS x"),
            ("SELECT m, COUNT(m) AS n FROM t GROUP BY m", "SELECT m, COUNT(m) AS n FROM t GROUP BY m"),
            ("SELECT m AS k FROM t ORDER BY k", "SELECT m AS k FROM t ORDER BY k NULLS FIRST")):
        assert sql_of(sql, "postgres", schema) == want
    assert sql_of("UPDATE t SET m = 5 WHERE m > 1", "postgres", schema, "write") == \
        "UPDATE t SET m = 5 WHERE CAST(m AS DECIMAL) > 1"


MONEY = ("postgres", document("postgres", table("postgres", "t", ["id", ("m", "money"), ("k", "money"), (
    "c", "numeric(10,2)"), ("d", "numeric(19,4)"), ("v", "character varying(20)")])))
MONEY_ONLY = ("postgres", document("postgres", table("postgres", "t", ["id", ("m", "money")])))
MONEY_KEYS = [
    "SELECT DISTINCT * FROM t ORDER BY m", "SELECT DISTINCT t.* FROM t ORDER BY m",
    "SELECT DISTINCT m, id FROM t ORDER BY m", "SELECT DISTINCT m AS x FROM t ORDER BY m",
    "SELECT id FROM t ORDER BY m", "SELECT q.id FROM ( SELECT DISTINCT * FROM t ORDER BY m NULLS FIRST LIMIT 3 ) AS q",
    "SELECT m, COUNT(*) AS n FROM t GROUP BY m ORDER BY m", "SELECT m, COUNT(*) AS n FROM t GROUP BY ROLLUP ( m )",
    "SELECT m, id, COUNT(*) AS n FROM t GROUP BY CUBE ( m, id )",
    "SELECT m, id, COUNT(*) AS n FROM t GROUP BY ROLLUP ( (m, id) )",
    "SELECT m, COUNT(*) AS n FROM t GROUP BY GROUPING SETS ( ( m ), () )",
    "SELECT m, GROUPING(m) AS g, COUNT(*) AS n FROM t GROUP BY m",
    "SELECT m, GROUPING(m) AS g, COUNT(*) AS n FROM t GROUP BY ROLLUP ( m )"]


@pytest.mark.parametrize("want", MONEY_KEYS)
def test_a_money_column_is_its_own_sort_and_group_key_on_postgres(want):
    text = want.replace("DISTINCT * FROM t ORDER BY m NULLS FIRST LIMIT 3", "DISTINCT TOP 3 * FROM t ORDER BY m")
    assert sql_of(text, *MONEY_ONLY) == re.sub(r"ORDER BY m$", "ORDER BY m NULLS FIRST", want)


def test_the_other_forms_of_a_grouped_money_column_on_postgres():
    rollup = "SELECT m, COUNT(*) AS n FROM t GROUP BY m WITH ROLLUP"
    assert sql_of(rollup, *MONEY).endswith("GROUP BY ROLLUP ( m )")
    assert "GROUPING(m, id) AS g" in sql_of("SELECT GROUPING_ID(m, id) AS g FROM t GROUP BY ROLLUP(m, id)", *MONEY)
    for sql, want in (
            ("SELECT m FROM t UNION SELECT k FROM t",
             "SELECT CAST(m AS DECIMAL) FROM t UNION SELECT CAST(k AS DECIMAL)"),
            ("SELECT m * 1.5 AS v FROM t GROUP BY ROLLUP(m)",
             "CAST(m AS DECIMAL) * 1.5 AS v FROM t GROUP BY ROLLUP ( m )"),
            ("SELECT DISTINCT m * 1.5 AS v FROM t ORDER BY m * 1.5", "ORDER BY CAST(m AS DECIMAL) * 1.5"),
            ("SELECT DISTINCT (m) AS v FROM t ORDER BY (m)", "SELECT DISTINCT ( m ) AS v FROM t ORDER BY ( m ) NULLS FIRST"),
            ("SELECT DISTINCT ((m)) AS v FROM t ORDER BY m", "SELECT DISTINCT ( ( m ) ) AS v FROM t ORDER BY m NULLS FIRST"),
            ("SELECT DISTINCT (m) * 1.5 AS v FROM t ORDER BY (m) * 1.5", "ORDER BY ( CAST(m AS DECIMAL) ) * 1.5"),
            ("SELECT q.m * 1.5 AS v FROM (SELECT DISTINCT m FROM t) q", "SELECT CAST(q.m AS DECIMAL) * 1.5 AS v")):
        assert want in sql_of(sql, *MONEY), sql


def test_a_money_type_with_its_schema_name_is_the_money_type():
    named = document("postgres", table("postgres", "t", ["id", ("m", "pg_catalog.money")]))
    assert sql_of("SELECT m * 1.5 AS v, m / 3 AS w FROM t WHERE m = 5", "postgres", named) == \
        "SELECT CAST(m AS DECIMAL) * 1.5 AS v, DIV(CAST(m AS DECIMAL) * 10000, 3) * 0.0001 AS w FROM t " \
        "WHERE CAST(m AS DECIMAL) = 5"
    assert "more than two decimals" in refusal("INSERT INTO t (m) VALUES (0.1234)", "postgres", named, "write").message


LOST_DECIMALS = [
    "INSERT INTO t (m) VALUES (0.1234)", "INSERT INTO t (m) VALUES (0.12), (0.125)",
    "INSERT INTO t (m) VALUES ('0.1234')", "INSERT INTO t (m) VALUES ($0.1234)", "UPDATE t SET m = m * 1.5",
    "UPDATE t SET m = m / 3", "UPDATE t SET m *= 1.1", "UPDATE t SET m = CASE WHEN id = 1 THEN m ELSE 0.125 END",
    "UPDATE t SET m = (SELECT AVG(k) FROM t)", "UPDATE t SET m = CAST('1.255' AS money)", "UPDATE t SET m = v",
    "INSERT INTO t (m) SELECT d FROM t", "INSERT INTO t (m) SELECT q.w FROM (SELECT k * 1.5 AS w FROM t) q",
    "INSERT INTO t (m) SELECT k FROM t UNION ALL SELECT 0.125",
    "INSERT INTO t (m) SELECT q.a FROM (VALUES (0.5), (1.255)) q (a)", "DECLARE @x money = 0.1234; UPDATE t SET m = @x",
    "MERGE INTO t USING (SELECT id, d FROM t) s ON t.id = s.id WHEN MATCHED THEN UPDATE SET m = s.d;",
    "MERGE INTO t USING (SELECT id, d FROM t) s ON t.id = s.id WHEN NOT MATCHED THEN INSERT (m) VALUES (s.d);",
    "ALTER TABLE t ADD CONSTRAINT df DEFAULT 0.1234 FOR m", "ALTER TABLE t ADD CONSTRAINT df DEFAULT '0.1234' FOR m",
    "INSERT INTO t (id, m) VALUES (1, CAST(16384.01 AS real))", "UPDATE t SET m = CAST(1000000.2 AS real)",
    "UPDATE t SET m = CONVERT(real, c)", "UPDATE t SET m = CAST(CAST(c AS real) AS money)",
    "UPDATE t SET m = c * CAST(2 AS real)", "UPDATE t SET m = 0.5 + CAST(2 AS real)",
    "UPDATE t SET m = CAST(CAST(0.5 AS float) + 1 AS real)", "UPDATE t SET m = ISNULL(CAST(id AS real), c)",
    "UPDATE t SET m = (SELECT SUM(CAST(0.1 AS real)) FROM t)", "UPDATE t SET m = CAST('1000000.2' AS real)",
    "UPDATE t SET m = CAST(90071992547409.93 AS float)", "UPDATE t SET m = CAST(k AS float)",
    "UPDATE t SET m = 90071992547409.93E0"]
KEPT_DECIMALS = [
    "INSERT INTO t (m) VALUES (0.12)", "INSERT INTO t (m) VALUES (0.1200)", "INSERT INTO t (m) VALUES (5), (NULL)",
    "INSERT INTO t (m) VALUES ('0.12')", "INSERT INTO t (m) VALUES ('1,234.5')", "UPDATE t SET m = NULL",
    "UPDATE t SET m = DEFAULT", "UPDATE t SET m = k", "UPDATE t SET m = m + k - 0.5", "UPDATE t SET m = m * 2",
    "UPDATE t SET m += 1", "UPDATE t SET m = -ABS(k)", "UPDATE t SET m = ISNULL(k, 0)",
    "UPDATE t SET m = IIF(id > 1, m, k)", "UPDATE t SET m = ROUND(m * 1.5, 2)",
    "UPDATE t SET m = CAST(m * 1.5 AS decimal(19,2))", "UPDATE t SET m = FLOOR(m / 3)",
    "UPDATE t SET m = (SELECT SUM(k) FROM t)", "UPDATE t SET m = (SELECT ROUND(AVG(k), 2) FROM t)",
    "INSERT INTO t (m) SELECT c FROM t", "INSERT INTO t (m) SELECT id * 0.5 FROM t",
    "INSERT INTO t (m) SELECT q.m FROM (SELECT m FROM t) q",
    "WITH q AS (SELECT k FROM t) INSERT INTO t (m) SELECT k FROM q",
    "INSERT INTO t (m) SELECT k FROM t UNION ALL SELECT 0.25", "DECLARE @x money = 0.12; UPDATE t SET m = @x",
    "ALTER TABLE t ADD CONSTRAINT df DEFAULT 0.12 FOR m", "ALTER TABLE t ADD CONSTRAINT df DEFAULT 0 FOR m",
    "ALTER TABLE t ADD CONSTRAINT df DEFAULT NULL FOR m", "ALTER TABLE t ADD x money DEFAULT 0.1234",
    "UPDATE t SET d = 0.1234", "UPDATE t SET m = CAST(c AS float)", "UPDATE t SET m = CAST(12345678901.23 AS float)",
    "UPDATE t SET m = CAST(c AS float) * 2", "UPDATE t SET m = CAST(id AS real)", "UPDATE t SET m = CAST(id AS float)",
    "UPDATE t SET m = CAST(999.99 AS real)", "UPDATE t SET m = CAST('-100.2' AS real)",
    "UPDATE t SET m = ABS(CAST(CAST(2.5 AS real) AS float))", "UPDATE t SET m = ROUND(CAST(1000000.2 AS real), 2)",
    "UPDATE t SET m = CAST(CAST(c AS real) AS decimal(18,2))", "UPDATE t SET m = 1.5E0",
    "UPDATE t SET m = FLOOR(d * 1E0)", "UPDATE t SET m = id * CAST(2 AS real)"]


@pytest.mark.parametrize("sql", LOST_DECIMALS)
def test_a_write_that_loses_decimals_of_a_postgres_money_column_is_refused(sql):
    refused = refusal(sql, *MONEY, "write")
    assert refused.code == "R25" and "column m can have more than two decimals" in refused.message


@pytest.mark.parametrize("sql", KEPT_DECIMALS)
def test_a_write_of_two_decimals_into_a_postgres_money_column_translates(sql):
    assert translate(sql, MONEY[0], schema=MONEY[1], mode="write").sql


def test_the_decimals_of_a_written_value_are_read_once_for_each_node():
    def reads(count):
        calls = []
        value = "CASE WHEN id = 1 THEN %s ELSE k END" % " + ".join(["m"] * count)
        sys.setprofile(lambda frame, event, arg: calls.append(event) if event == "call"
                       and frame.f_code is tsql_types._value_decimals.__code__ else None)
        try:
            assert translate("UPDATE t SET m = " + value, MONEY[0], schema=MONEY[1], mode="write").sql
        finally:
            sys.setprofile(None)
        return len(calls)

    assert 20 <= reads(20) and reads(80) <= 4 * reads(20)


@pytest.mark.parametrize("target, dtype", [("postgres", "real"), ("postgres", "float(24)"), ("oracle", "BINARY_FLOAT")])
def test_the_length_of_a_real_column_is_four(target, dtype):
    schema = document(target, table(target, "t", ["id", ("r", dtype)]))
    for sql in ("SELECT DATALENGTH(r) AS n FROM t", "SELECT DATALENGTH(q.r) AS n FROM (SELECT r FROM t) q"):
        assert "ELSE 4 END" in sql_of(sql, target, schema)


@pytest.mark.parametrize("column", [{"type": "real"}, {"type": "real", "tsql_type": "real"},
                                    {"type": "real", "tsql_type": "REAL"}])
def test_a_number_beside_a_real_column_is_a_real_on_postgres(column):
    schema = document("postgres", table("postgres", "t", ["id", dict(column, name="r"), ("n", "numeric(8,2)")]))
    for condition, want in (("r = 0.1", "r = CAST(0.1 AS REAL)"), ("r <> 0.1", "r <> CAST(0.1 AS REAL)"),
                            ("r IN (0.1, 0.2)", "r IN (CAST(0.1 AS REAL), CAST(0.2 AS REAL))"),
                            ("r = n", "r = CAST(n AS REAL)")):
        assert sql_of("SELECT id FROM t WHERE " + condition, "postgres", schema).endswith("WHERE " + want)
        assert want in sql_of("INSERT INTO t (id) SELECT id FROM t WHERE " + condition, "postgres", schema, "write")
    assert "r + CAST(0.1 AS REAL)" in sql_of("SELECT r + 0.1 AS v FROM t", "postgres", schema)


@pytest.mark.parametrize("dtype", ["NUMBER(max)", "NUMBER(10,max)", "NUMBER(*,max)", "DECIMAL(max)", "NUMBER(-3)",
                                   "TIMESTAMP(*)", "TIMESTAMP(max)", "RAW(-1)", "VARCHAR2(-1)"])
def test_an_oracle_type_with_a_size_that_is_no_size_is_unknown(dtype):
    assert not built_type("oracle", {"data_type": dtype}).known
    schema = document("oracle", table("oracle", "T", ["ID", ("X", dtype)]))
    assert sql_of("SELECT id FROM t WHERE id = 18", "oracle", schema) == "SELECT ID FROM T WHERE ID = 18"
    assert sql_of("SELECT x FROM t", "oracle", schema) == "SELECT X FROM T"


def test_a_postgres_type_with_a_size_below_zero_is_unknown():
    for text in ("numeric(-1)", "character varying(-1)", "timestamp(-1) without time zone"):
        assert not built_type("postgres", {"type": text}).known, text


REAL_READS = ["SELECT 1 AS x FROM t WHERE r = 1.1", "SELECT id FROM t WHERE r IN (1.1, 2)",
              "SELECT SUM(r) AS v FROM t", "SELECT AVG(r) AS v FROM t", "SELECT r + 1 AS v FROM t",
              "SELECT d.r + 1 AS v FROM (SELECT * FROM t) AS d", "SELECT SUM(d.r) AS v FROM (SELECT * FROM t) AS d",
              "WITH c AS (SELECT * FROM t) SELECT id FROM c WHERE r = 1.1",
              "SELECT * FROM t PIVOT (SUM(r) FOR id IN ([1], [2])) AS p"]


@pytest.mark.parametrize("target, dtype", [("postgres", "real"), ("oracle", "BINARY_FLOAT")])
@pytest.mark.parametrize("sql", REAL_READS)
def test_a_real_column_is_the_float_24_column(sql, target, dtype):
    declared = document(target, table(target, "t", ["id", ("r", dtype)]))
    sized = document(target, table(target, "t", ["id", {"name": "r", "tsql_type": "float(24)"}]))
    assert sql_of(sql, target, declared) == sql_of(sql, target, sized)


def test_a_comparison_and_a_sum_of_a_real_column():
    schema = document("postgres", table("postgres", "t", ["id", ("r", "real")]))
    assert sql_of(REAL_READS[0], "postgres", schema).endswith("WHERE r = CAST(1.1 AS REAL)")
    assert "SUM(CAST(r AS DOUBLE PRECISION))" in sql_of(REAL_READS[2], "postgres", schema)
    assert "SUM(TO_BINARY_DOUBLE(R))" in sql_of(
        REAL_READS[2], "oracle", document("oracle", table("oracle", "T", [("R", "BINARY_FLOAT")])))


@pytest.mark.parametrize("text", ["a" + " " * 4000 + "!", "ab " * 1300 + "!", "a" * 4000 + "(" * 40])
def test_a_long_type_text_is_read_in_linear_time(text):
    assert not built_type("postgres", {"type": text}).known


@pytest.mark.parametrize("target", TARGETS)
def test_unknown_type_in_read(target):
    schema = document(target, table(target, "t", ["id", {"name": "k", "tsql_type": "dbo.PhoneNumber"}]))
    for sql in ("SELECT k FROM t", "SELECT * FROM t", "SELECT COUNT(k) AS n FROM t WHERE k IS NOT NULL",
                "SELECT x.k FROM (SELECT k, id FROM t) x ORDER BY x.id"):
        result = translate(sql, target, schema=schema)
        assert result.warnings == () and result.schema_state == "loaded", sql
    for sql in ("SELECT k / 2 AS h FROM t", "SELECT id FROM t ORDER BY k", "SELECT DISTINCT k FROM t",
                "SELECT x.id FROM (SELECT id, k AS s FROM t) x WHERE s > 1"):
        result = translate(sql, target, schema=schema)
        assert [n.code for n in result.warnings] == ["W19"] and result.schema_state == "partial", sql
        assert "column k of t (type dbo.phonenumber)" in result.warnings[0].text.lower()
    assert refusal("SELECT CAST(k AS varchar(10)) AS s FROM t", target, schema).code == "R25"
    assert ("TRUNC" in sql_of("SELECT id / 2 AS h, k FROM t", target, schema)) == (target == "oracle")


@pytest.mark.parametrize("target", TARGETS)
def test_unknown_type_in_write(target):
    schema = document(target, table(target, "t", ["id", {"name": "k", "tsql_type": "dbo.PhoneNumber"}]),
                      table(target, "u", ["id"]))
    for sql in ("DELETE FROM t WHERE id = 1", "DELETE FROM t WHERE k IS NULL", "UPDATE t SET k = NULL WHERE id = 1",
                "INSERT INTO t (id) VALUES (1)", "INSERT INTO u (id) SELECT id FROM t WHERE k IS NOT NULL"):
        assert translate(sql, target, schema=schema, mode="write").schema_state == "loaded", sql
    for sql in ("DELETE FROM t WHERE k = 1", "UPDATE t SET k = 1 WHERE id = 1", "UPDATE t SET id = k",
                "INSERT INTO t (id, k) VALUES (1, 2)", "INSERT INTO t VALUES (1, 2)",
                "INSERT INTO u (id) SELECT k FROM t",
                "MERGE INTO t USING u ON t.id = u.id WHEN NOT MATCHED THEN INSERT (id, k) VALUES (u.id, 1);"):
        refused = refusal(sql, target, schema, "write")
        assert refused.code == "R19" and "dbo.PhoneNumber" in refused.message, sql


def test_unknown_type_of_a_sequence():
    schema = document("oracle", table("oracle", "t", ["id"]),
                      sequences={"dbo.s": "dbo.PhoneNumber", "dbo.n": "bigint"})
    assert translate("SELECT 1.0 / NEXT VALUE FOR n AS a", "oracle", schema=schema).schema_state == "loaded"
    assert "internal error" not in refusal("SELECT 1.0 / NEXT VALUE FOR s AS a", "oracle", schema).message


ORDERS = {"postgres": (("Orders", ("id", "a")), ("orders", ("id", "b"))),
          "oracle": (("Orders", ("ID", "A")), ("ORDERS", ("ID", "B")))}


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("reverse", [False, True])
def test_tables_whose_names_differ_in_case_only(target, reverse):
    pair = [table(target, name, columns) for name, columns in ORDERS[target]]
    schema = document(target, *(pair[::-1] if reverse else pair), table(target, "OTHER", ["ID"]))
    other = ORDERS[target][1][0]
    want = {"DELETE FROM [Orders] WHERE a = 1": 'DELETE FROM "Orders" WHERE a = 1',
            "DELETE FROM %s WHERE b = 1" % other: "DELETE FROM %s WHERE b = 1" % other,
            "TRUNCATE TABLE [Orders]": 'TRUNCATE TABLE "Orders"', "DROP TABLE [Orders]": 'DROP TABLE "Orders"',
            "DROP TABLE %s" % other: "DROP TABLE %s" % other,
            "ALTER TABLE [Orders] ADD c int": 'ALTER TABLE "Orders" ADD',
            "INSERT INTO [Orders] (id, a) VALUES (1, 2)": 'INSERT INTO "Orders" ( id, a ) VALUES (1, 2)'}
    if target == "oracle":
        for one in schema["objects"]:
            for column in one["columns"]:
                column["identity"] = False
    for schema_of in (lambda sql: translate(sql, target, schema=schema, mode="write"),
                      lambda sql: embed.translate(sql, embed.Context(target, "write", embed.build_schema(schema)))):
        for sql, expected in want.items():
            found = one_line(schema_of(sql).sql)
            assert found.lower().startswith(expected.lower()) and ('"Orders"' in found) == ("Orders" in sql), found
    for sql in ("DELETE FROM oRDERS WHERE id = 1", "DROP TABLE oRDERS", "CREATE TABLE oRDERS (x int)",
                "SELECT id INTO oRDERS FROM other", "TRUNCATE TABLE oRDERS",
                "DELETE FROM [Orders] WHERE id IN (SELECT id FROM %s)" % other):
        refused = refusal(sql, target, schema, "write")
        assert refused.code == "R13" and "Orders" in refused.message and other in refused.message, sql
    assert translate("SELECT id FROM other", target, schema=schema).schema_state == "loaded"


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("names", [("Name", "name"), ("name", "Name")])
def test_columns_whose_names_differ_in_case_only(target, names):
    schema = document(target, table(target, "t", ("id",) + names), table(target, "u", ["id"]))
    for mode, sql in (("read", "SELECT id FROM t"), ("read", "SELECT * FROM t"), ("write", "DROP TABLE t"),
                      ("write", "DELETE FROM t WHERE id = 1"), ("write", "INSERT INTO u (id) SELECT id FROM t"),
                      ("write", "ALTER TABLE t DROP COLUMN name")):
        refused = refusal(sql, target, schema, mode)
        assert refused.code == "R13" and ", ".join(names).lower() in refused.message.lower(), sql
        result = embed.translate(sql, embed.Context(target, mode, embed.build_schema(schema)))
        assert not result.ok and result.refusal.id == "R13"
    assert translate("SELECT id FROM u", target, schema=schema).schema_state == "loaded"


@pytest.mark.parametrize("target", TARGETS)
def test_the_alias_of_a_write_target_is_no_table_with_twin_names(target):
    schema = document(target, table(target, "t", ["id", "v"]), table(target, "FOO", ["ID"]), dict(
        table(target, "x", ["id"]), name="foo"), dict(table(target, "x", ["id"]), columns=table(
            target, "x", ["ID"])["columns"] + [dict(c, name=name) for name in ("Name", "NAME")
                                               for c in table(target, "x", ["id"])["columns"]]))
    t = spelled(target, "t")
    for sql, want in (("UPDATE x SET v = 1 FROM t AS x WHERE x.id = 2", "UPDATE %s( AS)? x SET v = 1 WHERE x.id = 2"),
                      ("DELETE x FROM t AS x WHERE x.id = 2", "DELETE FROM %s( AS)? x WHERE x.id = 2"),
                      ("UPDATE Foo SET v = 1 FROM t AS Foo WHERE Foo.id = 2",
                       "UPDATE %s( AS)? Foo SET v = 1 WHERE Foo.id = 2")):
        assert re.fullmatch("(?i)" + want % t, sql_of(sql, target, schema, "write"))
    for sql in ("UPDATE x SET id = 1 WHERE id = 2", "UPDATE dbo.x SET id = 1 FROM t AS x WHERE x.id = 2",
                "UPDATE x SET v = (SELECT MAX(id) FROM x) FROM t AS x WHERE x.id = 2"):
        assert refusal(sql, target, schema, "write").code == "R13", sql


def test_synonyms_whose_names_differ_in_case_only():
    schema = document("oracle", table("oracle", "ORDERS", ["ID", "A"], owner="S1"),
                      table("oracle", "Orders", ["ID", "B"], owner="S2"),
                      synonyms=[{"owner": "APP", "name": "ORD", "target": "HOME:S1.ORDERS"},
                                {"owner": "APP", "name": "Ord", "target": "HOME:S2.Orders"}])
    assert sql_of("SELECT a FROM ORD", "oracle", schema) == "SELECT A FROM ORD"
    assert sql_of("SELECT b FROM [Ord]", "oracle", schema) == 'SELECT B FROM "Ord"'
    assert refusal("SELECT id FROM ord", "oracle", schema).code == "R13"
    assert refusal("SELECT x.id FROM ORD x JOIN [Ord] y ON x.id = y.id", "oracle", schema).code == "R13"


def test_the_same_exact_name_twice_is_no_twin():
    schema = document("postgres", table("postgres", "t", ["id"]), table("postgres", "t", ["id"]))
    assert sql_of("SELECT id FROM t", "postgres", schema) == "SELECT id FROM t"


def test_a_new_name_beside_a_name_of_another_case():
    schema = document("postgres", table("postgres", "Widgets", ["id", "Qty"]), table("postgres", "plain", ["id"]))
    for sql in ("CREATE TABLE widgets (x int)", "SELECT id INTO widgets FROM plain"):
        refused = refusal(sql, "postgres", schema, "write")
        assert refused.code == "R25" and "Msg 2714" in refused.message
    refused = refusal("ALTER TABLE Widgets ADD qty int", "postgres", schema, "write")
    assert refused.code == "R25" and "Msg 2705" in refused.message
    assert refusal("CREATE TABLE fresh ([a b] int, [A b] int)", "postgres", schema, "write").code == "R25"
    for sql, want in (("CREATE TABLE fresh (x int)", "CREATE TABLE fresh"),
                      ("DROP TABLE IF EXISTS widgets", 'DROP TABLE IF EXISTS "Widgets"'),
                      ("ALTER TABLE widgets ADD price int", 'ALTER TABLE "Widgets" ADD COLUMN price')):
        assert sql_of(sql, "postgres", schema, "write").startswith(want)


@pytest.mark.parametrize("target", ["oracle", "postgres"])
def test_a_column_name_that_stands_two_times_is_refused(target):
    schema = document(target, table(target, "plain", ["id"]))
    for sql in ("CREATE TABLE fresh (id int NULL, [ID] int NULL)", "CREATE TABLE fresh (id int, v int, id int)",
                "ALTER TABLE plain ADD x int, X int"):
        refused = refusal(sql, target, schema, "write")
        assert refused.code == "R25" and "Msg 2705" in refused.message, sql
    assert sql_of("CREATE TABLE fresh (id int, id2 int)", target, schema, "write").startswith("CREATE TABLE fresh")


@pytest.mark.parametrize("synonym", [{}, {"db": "HOME"}, {"target": "SALES.ORDERS"},
                                     {"db": "HOME", "target": "SALES.ORDERS"}])
def test_synonym_of_the_home_database(synonym):
    schema = document("oracle", table("oracle", "ORDERS", ["ID"], owner="SALES"), synonyms=[
        dict({"owner": "APP", "name": "ORDERS", "target": "HOME:SALES.ORDERS"}, **synonym)])
    result = translate("SELECT id / 2 AS h FROM orders", "oracle", schema=schema)
    assert one_line(result.sql) == 'SELECT TRUNC(ID / 2) AS "h" FROM ORDERS' and result.schema_state == "loaded"


def test_postgres_table_of_another_schema():
    def orders(**extra):
        return table("postgres", "orders", ["id"], **extra)
    for extra in ({}, {"schema": None}, {"schema": "public"}, {"schema": "dbo"}):
        assert sql_of("SELECT id FROM orders", "postgres", document("postgres", orders(**extra)))
    both = document("postgres", table("postgres", "orders", [("id", "text")], schema="sales"), orders())
    with pytest.raises(ValueError, match=r'tables\[0\]\.schema must be "public"'):
        translate("SELECT id FROM orders", "postgres", schema=both)
    assert embed.build_schema(both).table(None, None, "orders").columns["id"].tsql == "int"
    assert embed.build_schema(document("postgres", orders(schema="sales"))).table(None, None, "orders") is None


@pytest.mark.parametrize("target", TARGETS)
def test_create_and_drop_table_without_a_schema(target):
    for sql in ("CREATE TABLE t (a int NOT NULL, b nvarchar(50) NULL)", "DROP TABLE t", "DROP TABLE IF EXISTS t",
                "CREATE TABLE t (a int CHECK (a > 1))"):
        result = translate(sql, target, mode="write")
        assert result.schema_state == "missing" and "W19" not in [n.code for n in result.warnings]
        assert result.sql == translate(sql, target, schema=document(target), mode="write").sql
    for sql in ("DELETE FROM t WHERE a = 1", "SELECT a INTO t FROM u", "TRUNCATE TABLE t", "ALTER TABLE t ADD b int",
                "CREATE TABLE t (a int REFERENCES u (a))"):
        assert refusal(sql, target, mode="write").code == "R19", sql
    assert "Pass the schema of the target" in refusal("UPDATE t SET a = 1", target, mode="write").message


UNTYPED = "Column types are unknown: type rules are off for %s."
CAN_DIFFER = " The result of these forms can differ from SQL Server: %s."


@pytest.mark.parametrize("sql, forms", [
    ("SELECT order_id FROM orders WHERE city = 'x'", None), ("SELECT LEN(city) AS v FROM orders", None),
    ("SELECT city FROM a UNION ALL SELECT city FROM b", None),
    ("SELECT AVG(qty) AS v FROM orders", "AVG"), ("SELECT DISTINCT * FROM orders", "DISTINCT"),
    ("SELECT COUNT(DISTINCT city) AS n FROM orders", "DISTINCT"), ("SELECT name + city AS v FROM orders", "+"),
    ("SELECT city, MIN(name) AS v FROM orders GROUP BY city ORDER BY city", "MIN, GROUP BY, ORDER BY"),
    ("SELECT city FROM a UNION SELECT city FROM b", "UNION"), ("SELECT city FROM a EXCEPT SELECT city FROM b", "EXCEPT"),
    ("SELECT a.id FROM a JOIN b ON a.city = b.city", "a comparison of two columns")])
def test_w19_names_the_forms_that_need_a_type(sql, forms):
    for target in TARGETS:
        texts = [note.text for note in translate(sql, target).warnings if note.code == "W19"]
        assert texts == [UNTYPED % "all tables" + (CAN_DIFFER % forms if forms else "")]


def test_w19_names_the_division_on_oracle_only():
    for target, forms in (("oracle", CAN_DIFFER % "/"), ("postgres", "")):
        notes = translate("SELECT (order_id + 1) / 2 AS v FROM orders", target).warnings
        assert [note.text for note in notes] == [UNTYPED % "all tables" + forms]


@pytest.mark.parametrize("target", TARGETS)
def test_w19_reads_the_typed_tables_of_the_schema(target):
    schema = document(target, table(target, "orders", ["id"]))
    for sql, forms in (("SELECT o.id, n.a FROM orders o JOIN n ON n.a = 1 ORDER BY o.id", ""),
                       ("SELECT o.id, n.a FROM orders o JOIN n ON n.a = 1 ORDER BY n.a", CAN_DIFFER % "ORDER BY")):
        assert [note.text for note in translate(sql, target, schema=schema).warnings] == [UNTYPED % "n" + forms]


@pytest.mark.parametrize("target", TARGETS)
def test_a_statement_without_a_table_has_no_w19(target):
    for sql in ("SELECT 1 AS a", "SELECT v / 2 AS w FROM (SELECT 7 AS v) t", "SELECT v / 2 AS w FROM (VALUES (7)) t(v)"):
        result = translate(sql, target)
        assert result.schema_state == "missing" and not result.warnings, sql


@pytest.mark.parametrize("target", TARGETS)
def test_a_failed_schema_keeps_the_text_of_w19(target):
    context = embed.Context(target, "read", embed.TsqlSchema(target, None, failed="a reason"))
    for sql in ("SELECT DISTINCT city FROM orders", "SELECT 1 AS a"):
        assert [note.text for note in embed.translate(sql, context).warnings] == [UNTYPED % "all tables"]


@pytest.mark.parametrize("target", TARGETS)
def test_r19_names_what_the_schema_does_not_give(target):
    schema = document(target, table(target, "a", ["id", "x"]), table(target, "b", ["id", "y"]))
    for sql, text, column in (
            ("UPDATE nosuch SET a = 1 WHERE id = 2", "Table nosuch is not in the schema", 13),
            ("UPDATE a SET nocol = 1 WHERE id = 2", "no column nocol in a", 18),
            ("UPDATE a SET x = 1 WHERE a.nocol = 2", "no column nocol in a", 32),
            ("DELETE FROM a WHERE x IN (SELECT q FROM b)", "no column q in b, a", 34),
            ("INSERT INTO a (id) SELECT id FROM a, b", "in more than one table (a, b)", 28),
            ("DELETE FROM a WHERE x IN (SELECT q FROM (SELECT y FROM b) z)", "The type of q is not known", 34)):
        refused = refusal(sql, target, schema, "write")
        assert refused.code == "R19" and text.lower() in refused.message.lower(), sql
        assert "Pass the schema" not in refused.message
        assert refused.line == 1 and refused.column + (refused.length or 1) - 1 == column, sql


@pytest.mark.parametrize("target", TARGETS)
def test_a_name_in_an_order_by_expression_is_a_source_column(target):
    schema = fixture(target)
    qty = "QTY" if target == "oracle" else "qty"
    sql = sql_of("SELECT order_id, CAST(qty AS varchar(10)) AS qty FROM order_lines ORDER BY ABS(qty), order_id",
                 target, schema)
    assert "ABS(%s)" % qty in order_by(sql) and not re.search("LOWER|NLSSORT|COLLATE", order_by(sql))
    sql = sql_of("SELECT status AS qty, order_id FROM (SELECT 'a' AS status, qty, order_id FROM order_lines) d "
                 "ORDER BY CASE WHEN qty > 5 THEN 0 ELSE 1 END, order_id", target, schema)
    assert re.search(r"(?i)CASE WHEN qty > 5 THEN 0 ELSE 1 END", order_by(sql))
    sql = sql_of("SELECT order_id, CAST(qty AS varchar(10)) AS qty FROM order_lines ORDER BY qty, order_id", target,
                 schema)
    assert re.search("LOWER|NLSSORT|COLLATE", order_by(sql))


def test_postgres_unnamed_item_does_not_take_the_order_by_name():
    schema = fixture("postgres")
    sql = sql_of("SELECT order_id, (SELECT MAX(qty) FROM order_lines l WHERE l.order_id = o.order_id) FROM orders o "
                 "ORDER BY status, order_id", "postgres", schema)
    assert ') AS "?column?" FROM orders' in sql
    assert '?column?' not in sql_of("SELECT order_id, 1 + 1 FROM orders ORDER BY orders.order_id", "postgres", schema)
    assert '?column?' not in sql_of("SELECT order_id, 1 + 1 AS n FROM orders ORDER BY order_id", "postgres", schema)
    assert '?column?' not in sql_of("SELECT order_id, 1 + 1 FROM orders", "postgres", schema)
    for name, alias in (("[?column?]", "?column?_"), ("[?column?], [?column?_]", "?column?__"), ("k", "?column?")):
        found = sql_of("SELECT ABS(k) FROM (VALUES (-2, 1, 3)) AS t (k, [?column?], [?column?_]) ORDER BY " + name,
                       "postgres")
        assert 'SELECT ABS(k) AS "%s" FROM' % alias in found


@pytest.mark.parametrize("target", TARGETS)
def test_a_cte_is_not_visible_before_it(target):
    schema = document(target, table(target, "b", [("x", "text" if target == "postgres" else "CLOB")]))
    sql = "WITH a AS (SELECT x FROM b), b AS (SELECT 1 AS x) SELECT a.x FROM a CROSS JOIN b WHERE a.x = 'k'"
    found = sql_of(sql, target, schema)
    if target == "postgres":
        assert "FROM public.b ), b AS (" in found and "CROSS JOIN b WHERE" in found
    else:
        assert "FROM B ), b_cte AS (" in found and "CROSS JOIN b_cte b WHERE" in found
    assert re.search(r"(?i)(UPPER|LOWER)\(", found.rpartition("WHERE")[2])
    found = sql_of("WITH b AS (SELECT 1 AS x), a AS (SELECT x FROM b) SELECT x FROM a", target, schema)
    assert "." not in found


@pytest.mark.parametrize("target", TARGETS)
def test_insert_values_with_a_scalar_subquery(target):
    schema = document(target, table(target, "t", ["id", "n"]), table(target, "u", ["id", "k"]))
    for sql in ("INSERT INTO t (id, n) VALUES (1, (SELECT MAX(k) FROM u))",
                "INSERT INTO t (id, n) VALUES (1, (SELECT id FROM u WHERE k = 2))",
                "INSERT INTO t (id, n) VALUES (1, (SELECT id FROM u WHERE id = 2)), (2, 3)"):
        assert translate(sql, target, schema=schema, mode="write").schema_state == "loaded", sql
    refused = refusal("INSERT INTO t (id, n) VALUES (1, (SELECT k FROM u WHERE n = 2))", target, schema, "write")
    assert refused.code == "R19"


@pytest.mark.parametrize("target", TARGETS)
def test_check_of_a_column_of_the_same_statement(target):
    schema = document(target, table(target, "old", ["id"]))
    sql = sql_of("CREATE TABLE t (id int NOT NULL, qty int CHECK (qty > 0), s varchar(5), CHECK (s IN ('A', 'B')))",
                 target, schema, "write")
    assert "CHECK (qty > 0)" in sql and re.search(r"(?i)UPPER\(|LOWER\(", sql)
    assert "CHECK" in sql_of("ALTER TABLE old ADD c int NULL CHECK (c > 0)", target, schema, "write")


def test_oracle_clock_in_a_check():
    refused = refusal("CREATE TABLE t (d datetime CHECK (d < GETDATE()))", "oracle", document("oracle"), "write")
    assert refused.code == "R25" and "ORA-02436" in refused.message


def test_oracle_long_column():
    schema = document("oracle", table("oracle", "DOCS", ["ID", ("NOTE", "LONG"), ("NAME", "VARCHAR2(20)")]))
    for sql in ("SELECT note FROM docs", "SELECT * FROM docs", "SELECT x.note FROM (SELECT id, note FROM docs) x",
                "SELECT DISTINCT id FROM (SELECT id, note FROM docs) x",
                "SELECT id FROM docs d WHERE EXISTS (SELECT note FROM docs WHERE id = d.id)"):
        assert translate(sql, "oracle", schema=schema).schema_state == "loaded", sql
    for sql in ("SELECT DISTINCT note FROM docs", "SELECT DISTINCT * FROM docs", "SELECT id FROM docs WHERE note = 'x'",
                "SELECT x.id FROM (SELECT id, note FROM docs) x WHERE x.note = 'a'",
                "SELECT note AS n FROM docs ORDER BY n", "SELECT (SELECT TOP 1 note FROM docs) AS n",
                "SELECT id, note FROM docs UNION ALL SELECT id, note FROM docs",
                "WITH a AS (SELECT id, note FROM docs) SELECT LEN(note) AS l FROM a"):
        assert refusal(sql, "oracle", schema).code == "R44", sql
    assert refusal("SELECT note INTO copy FROM docs", "oracle", schema, "write").code == "R44"


@pytest.mark.parametrize("target", TARGETS)
def test_a_write_and_a_query_give_dateadd_of_a_text_one_type(target):
    schema = fixture(target, "dml")
    for mode, sql in (
            ("read", "SELECT CAST(DATEADD(day, 1, '2024-02-28') AS varchar(40)) AS v FROM m_target"),
            ("write", "UPDATE t SET val = DATEADD(day, 1, '2024-02-28') FROM m_target t JOIN m_source s ON s.id = t.id "
                      "WHERE s.id = 3"),
            ("write", "INSERT INTO m_target (id, val, qty) VALUES (111, DATEADD(day, 1, '2024-02-28'), "
                      "(SELECT MAX(qty) FROM m_source))")):
        assert "'FMHH12" in sql_of(sql, target, schema, mode), sql


def test_a_deep_statement_is_translated_whole_or_refused():
    schema = fixture("postgres")
    outcomes = set()
    for depth in range(4, 90, 3):
        sql = "SELECT %sstatus%s AS v FROM orders" % ("REPLACE(" * depth, ", 'a', 'b')" * depth)
        try:
            result = translate(sql, "postgres", schema=schema)
        except Refused as refused:
            outcomes.add(refused.code)
        else:
            assert result.schema_state == "loaded" and "W19" not in [n.code for n in result.warnings]
            assert result.sql.count("REGEXP_REPLACE") == depth
            outcomes.add("ok")
    assert outcomes == {"ok", "R51"}


def test_an_internal_error_logs_no_text_of_the_statement(monkeypatch, caplog):
    def broken(root, rc):
        raise KeyError(root.sql())
    monkeypatch.setattr(tsql_final, "final_cast_check", broken)
    with caplog.at_level(logging.ERROR):
        refused = refusal("SELECT 'private text' AS a", "postgres")
    assert refused.code == "R25" and "internal error KeyError" in refused.message
    assert [record.name for record in caplog.records] == ["tsql_translator"]
    assert "KeyError" in caplog.text and "broken" in caplog.text and "private text" not in caplog.text


def test_the_fixture_catalogues_keep_their_types():
    for documents in FIXTURE.values():
        for target in TARGETS:
            schema = embed.build_schema(copy.deepcopy(documents[target]))
            assert not schema.twins and all(column.known for one in schema.tables.values()
                                            for column in one.columns.values())
