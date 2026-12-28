"""UPDATE, DELETE, INSERT, MERGE and DDL: the parts of the translated text that decide the changed rows and values.

Each case gives, for each target, the parts that the translation must hold (``no(..)``: must not hold) or the
refusal (``refused(code, part of the message)``). A refusal has a near statement that translates in the same table.
"""

import json
from pathlib import Path

import pytest

from tsql_translator import Refused, translate

HERE = Path(__file__).resolve().parent
FIXTURE = json.loads((HERE / "tsql_corpus" / "schema_fixture.json").read_text(encoding="utf-8"))["catalogues"]


class no(str):
    """A part that the translation must not hold."""


class refused:
    def __init__(self, code, text=""):
        self.code, self.text = code, text


def run(sql, target, category="dml"):
    return translate(sql, target, schema=FIXTURE[category][target], mode="write")


def flat(sql):
    return " ".join(sql.split())


def check(sql, target, expected, category="dml"):
    if isinstance(expected, refused):
        with pytest.raises(Refused) as info:
            run(sql, target, category)
        assert info.value.code == expected.code and expected.text in info.value.message, str(info.value)
        return
    text = flat(run(sql, target, category).sql)
    for part in [expected] if isinstance(expected, str) else expected:
        assert (part in text) != isinstance(part, no), (part, text)


def table(cases):
    return pytest.mark.parametrize("sql, expected, target",
                                   [(sql, expected, target) for _, sql, both in cases
                                    for target, expected in both.items()],
                                   ids=["%s %s" % (name, target) for name, _, both in cases for target in both])


def int_tables(target, **tables):
    postgres = target == "postgres"
    kind, dtype = ("type", "integer") if postgres else ("data_type", "NUMBER(9)")
    rows = [{"name": name if postgres else name.upper(), "columns": [
        {"name": column if postgres else column.upper(), kind: dtype} for column in columns]}
        for name, columns in tables.items()]
    if postgres:
        return {"kind": "postgres", "database": "shop", "tables": rows}
    return {"kind": "oracle", "home": "HOME", "account": "APP", "objects": [dict(row, owner="APP") for row in rows]}


def pg_ora(postgres, oracle):
    return {"postgres": postgres, "oracle": oracle}


def both(expected):
    return pg_ora(expected, expected)


TARGETS = [
    ("one FROM reference", "UPDATE m_target SET qty = 1 FROM m_target t WHERE t.id = 3",
     pg_ora("UPDATE m_target AS t SET qty = 1 WHERE t.id = 3", "UPDATE M_TARGET t SET QTY = 1 WHERE t.ID = 3")),
    ("nested join in UPDATE", "UPDATE t SET qty = 5 FROM m_target t JOIN m_source s JOIN loc_part p "
     "ON p.id = s.id ON t.id = s.id",
     pg_ora("FROM m_source AS s, loc_part AS p WHERE t.id = s.id AND p.id = s.id",
            "FROM M_SOURCE s, LOC_PART p WHERE t.ID = s.ID AND p.ID = s.ID")),
    ("nested join in DELETE", "DELETE t FROM m_target t JOIN m_source s JOIN loc_part p ON p.id = s.id "
     "ON t.id = s.id",
     pg_ora("USING m_source AS s, loc_part AS p WHERE t.id = s.id AND p.id = s.id",
            "JOIN M_SOURCE s JOIN LOC_PART p ON p.ID = s.ID ON t.ID = s.ID")),
    ("nested join under LEFT JOIN", "UPDATE t SET qty = 0 FROM m_target t LEFT JOIN m_source s JOIN loc_part p "
     "ON p.id = s.id ON t.id = s.id WHERE s.id IS NULL",
     pg_ora("LEFT JOIN m_source AS s JOIN loc_part AS p ON p.id = s.id ON t.id = s.id",
            "LEFT JOIN M_SOURCE s JOIN LOC_PART p ON p.ID = s.ID ON t.ID = s.ID")),
    ("derived target", "UPDATE x SET x.qty = 1 FROM (SELECT id, qty FROM m_target) x WHERE x.id = 1",
     both(refused("R25", "is a derived table: write it as a CTE"))),
    ("derived target of DELETE", "DELETE x FROM (SELECT id FROM m_target) AS x",
     both(refused("R25", "is a derived table: write it as a CTE"))),
    ("the CTE form of a derived target", "WITH x AS (SELECT id, qty FROM m_target) UPDATE x SET qty = 1 WHERE id = 1",
     pg_ora("UPDATE m_target AS x SET qty = 1 WHERE (tableoid, ctid) IN", "UPDATE M_TARGET x SET QTY = 1 WHERE ROWID")),
    ("derived target after a comma", "UPDATE x SET qty = 1 FROM w_key k, (SELECT id, qty FROM m_target) x",
     both(refused("R25", "is a derived table: write it as a CTE"))),
    ("derived target after JOIN and OUTPUT", "UPDATE x SET qty = 1 OUTPUT inserted.id FROM w_key k "
     "JOIN (SELECT id, qty FROM m_target) AS x ON x.id = k.id",
     both(refused("R25", "is a derived table: write it as a CTE"))),
    ("OUTPUT of an expression with the name of the target", "UPDATE m_target SET qty = 1 OUTPUT inserted.id, "
     "(inserted.id + 1) AS m_target WHERE id = 1",
     pg_ora("RETURNING id, ( id + 1 ) AS m_target", "INTO :o1, :o2")),
    ("OUTPUT of DELETE with the name of the target", "DELETE m_target OUTPUT deleted.id, (deleted.id + 1) AS m_target "
     "WHERE id = 1", pg_ora("RETURNING id, ( id + 1 ) AS m_target", "INTO :o1, :o2")),
    ("OUTPUT of DELETE FROM with the name of the target", "DELETE FROM m_target OUTPUT deleted.id, "
     "(deleted.id) m_target WHERE id = 1", pg_ora("RETURNING id, ( id ) AS m_target", "INTO :o1, :o2")),
    ("target called s_", "UPDATE s_ SET qty = k.id FROM m_target s_ LEFT JOIN w_key k ON k.id = s_.id",
     {"oracle": [") s_1 ON ( s_.ROWID = s_1.rid_ )", "SET s_.QTY = s_1.v1_"]}),
    ("CTE target called x_", "WITH x_ AS (SELECT id, qty FROM m_target) UPDATE x_ SET qty = 1 WHERE qty = 2",
     pg_ora(") AS x_1 WHERE qty = 2", ") x_1 WHERE QTY = 2")),
]


@table(TARGETS)
def test_target_and_sources(sql, expected, target):
    check(sql, target, expected)


OTHER_OWNER = refused("R25", "have one name and are not one table")


@pytest.mark.parametrize("sql, expected", [
    ("UPDATE dbo.customers SET city = 'X' FROM probe_fixture.customers s WHERE s.customer_id = 3",
     "UPDATE CUSTOMERS SET CITY = 'X' WHERE EXISTS( SELECT 1 FROM PROBE_FIXTURE.CUSTOMERS s"),
    ("UPDATE customers SET city = 'X' FROM customers s WHERE s.customer_id = 3",
     "UPDATE CUSTOMERS s SET CITY = 'X' WHERE s.CUSTOMER_ID = 3"),
    ("UPDATE customers SET city = 'X' FROM probe_fixture.customers WHERE customer_id = 3", OTHER_OWNER),
    ("UPDATE customers SET city = 'X' FROM probe_fixture.customers s WHERE s.customer_id = 3",
     "UPDATE CUSTOMERS SET CITY = 'X' WHERE EXISTS( SELECT 1 FROM PROBE_FIXTURE.CUSTOMERS s"),
    ("UPDATE probe_fixture.customers SET city = 'X' FROM customers s WHERE s.customer_id = 3",
     "UPDATE PROBE_FIXTURE.CUSTOMERS SET CITY = 'X' WHERE EXISTS( SELECT 1 FROM CUSTOMERS s WHERE s.CUSTOMER_ID = 3 )"),
    ("DELETE customers FROM probe_fixture.customers s WHERE s.customer_id = 3",
     "DELETE FROM CUSTOMERS WHERE EXISTS( SELECT 1 FROM PROBE_FIXTURE.CUSTOMERS s"),
])
def test_target_and_a_table_of_another_owner(sql, expected):
    check(sql, "oracle", expected, "select")


NOT_UNIQUE = refused("R18")

ROW_PROOF = [
    ("group key", "UPDATE t SET qty = s.q FROM m_target t JOIN (SELECT id, MAX(qty) AS q FROM m_source GROUP BY id) s "
     "ON s.id = t.id", "s.id = t.id"),
    ("second group key", "UPDATE a SET a.qty = d.sid FROM m_target a JOIN (SELECT s.id AS sid, t.id AS tid "
     "FROM m_source s CROSS JOIN m_target t GROUP BY s.id, t.id) d ON d.tid = a.id", NOT_UNIQUE),
    ("alias list names the aggregate id", "UPDATE t SET qty = s.v FROM m_target t JOIN (SELECT id, MAX(grp) "
     "FROM loc_part GROUP BY id) AS s(v, id) ON s.id = t.id", NOT_UNIQUE),
    ("CTE list names the aggregate id", "WITH s(v, id) AS (SELECT id, MAX(grp) FROM loc_part GROUP BY id) "
     "UPDATE t SET qty = s.v FROM m_target t JOIN s ON s.id = t.id", NOT_UNIQUE),
    ("CTE list names the key", "WITH s(k, v) AS (SELECT id, MAX(qty) FROM m_source GROUP BY id) "
     "UPDATE t SET qty = s.v FROM m_target t JOIN s ON s.k = t.id", "FROM s WHERE s.k = t.id"),
    ("text group key", "UPDATE t SET qty = s.q FROM m_target t JOIN (SELECT val, MAX(qty) AS q FROM m_source "
     "GROUP BY val) s ON s.val = t.val", "UPPER(RTRIM(s.val)) = UPPER(RTRIM(t.val))"),
    ("text key", "UPDATE t SET val = k.v FROM m_target t JOIN t_kv k ON k.k = t.val",
     "UPPER(RTRIM(k.k)) = UPPER(RTRIM(t.val))"),
    ("LTRIM of a text key", "UPDATE t SET val = k.v FROM m_target t JOIN t_kv k ON LTRIM(k.k) = t.val", NOT_UNIQUE),
    ("aggregate without GROUP BY", "UPDATE t SET qty = s.q FROM m_target t CROSS JOIN (SELECT MAX(qty) AS q "
     "FROM m_source) s", "SET qty = s.q FROM ( SELECT MAX(qty) AS q FROM m_source ) AS s"),
    ("windowed aggregate", "UPDATE t SET qty = s.q FROM m_target t CROSS JOIN (SELECT MAX(qty) OVER () AS q "
     "FROM m_source) s", NOT_UNIQUE),
    ("aggregate under APPLY", "UPDATE t SET qty = x.q FROM m_target t CROSS APPLY (SELECT MAX(s.qty) AS q "
     "FROM m_source s WHERE s.id = t.id) x", "INNER JOIN LATERAL ( SELECT MAX(s.qty) AS q"),
    ("TOP 1", "UPDATE t SET val = x.val FROM m_target t OUTER APPLY (SELECT TOP 1 d.val FROM m_source_dup d "
     "WHERE d.id = t.id ORDER BY d.val DESC) x", "LIMIT 1 ) AS x"),
    ("TOP 1 WITH TIES", "UPDATE t SET val = x.val FROM m_target t OUTER APPLY (SELECT TOP 1 WITH TIES d.val "
     "FROM m_source_dup d WHERE d.id = t.id ORDER BY d.id) x", NOT_UNIQUE),
    ("TOP 2", "UPDATE t SET val = x.val FROM m_target t OUTER APPLY (SELECT TOP 2 d.val FROM m_source_dup d "
     "WHERE d.id = t.id ORDER BY d.id) x", NOT_UNIQUE),
    ("VALUES of one row", "UPDATE t SET qty = v.q FROM m_target t CROSS APPLY (VALUES (t.qty * 2)) v(q)",
     "( VALUES (t.qty * 2) ) AS v(q)"),
    ("VALUES with different keys", "UPDATE t SET qty = v.q FROM m_target t JOIN (VALUES (1, 100), (2, 200)) v(id, q) "
     "ON v.id = t.id", "ON v.id = t.id"),
    ("VALUES with equal numbers", "UPDATE t SET qty = v.q FROM m_target t JOIN (VALUES (1, 100), (1.0, 200)) v(id, q) "
     "ON v.id = t.id", NOT_UNIQUE),
    ("VALUES with equal texts", "UPDATE t SET qty = v.q FROM m_target t JOIN (VALUES ('a', 1), ('A ', 2)) v(k, q) "
     "ON v.k = t.val", NOT_UNIQUE),
    ("row number of the partition", "UPDATE t SET val = x.val FROM m_target t JOIN (SELECT id, val, ROW_NUMBER() OVER "
     "(PARTITION BY id ORDER BY val) AS rn FROM m_source_dup) x ON x.id = t.id AND x.rn = 1", "x.rn = 1"),
    ("row number without its partition", "UPDATE t SET val = x.val FROM m_target t JOIN (SELECT id, val, ROW_NUMBER() "
     "OVER (PARTITION BY id ORDER BY val) AS rn FROM m_source_dup) x ON x.rn = t.id", NOT_UNIQUE),
    ("projection of a key", "UPDATE t SET qty = x.qty FROM m_target t JOIN (SELECT id, qty FROM m_source "
     "WHERE qty > 0) x ON x.id = t.id", "WHERE x.id = t.id"),
    ("key of the target in APPLY", "UPDATE t SET val = x.val FROM m_target t CROSS APPLY (SELECT t.id, s.val "
     "FROM m_source s) x WHERE x.id = t.id", NOT_UNIQUE),
    ("duplicate source", "UPDATE t SET val = d.val FROM m_target t JOIN m_source_dup d ON d.id = t.id", NOT_UNIQUE),
]


@pytest.mark.parametrize("sql, expected", [case[1:] for case in ROW_PROOF], ids=[case[0] for case in ROW_PROOF])
def test_one_source_row_on_postgres(sql, expected):
    check(sql, "postgres", expected)


def test_a_text_key_as_the_proof_has_a_warning():
    """PostgreSQL can hold two keys that SQL Server compares as equal; a group key cannot repeat so."""
    key = run("UPDATE t SET val = k.v FROM m_target t JOIN t_kv k ON k.k = t.val", "postgres")
    group = run("UPDATE t SET qty = s.q FROM m_target t JOIN (SELECT val, MAX(qty) AS q FROM m_source GROUP BY val) s "
                "ON s.val = t.val", "postgres")
    assert "W15" in [note.code for note in key.warnings] and "W15" not in [note.code for note in group.warnings]


JOINED_VALUES = [
    ("constant with a duplicate LEFT JOIN", "UPDATE a SET a.qty = 1 FROM m_target a LEFT JOIN m_source_dup d "
     "ON d.id = a.id",
     {"oracle": ["UPDATE M_TARGET a SET a.QTY = 1 WHERE ROWID IN ( SELECT a.ROWID FROM", no("MERGE")]}),
    ("constant with a duplicate CTE", "WITH s AS (SELECT id FROM m_source_dup) UPDATE a SET a.qty = 1 "
     "FROM m_target a JOIN s ON s.id = a.id",
     {"oracle": ["WHERE EXISTS( WITH s AS (", no("MERGE")]}),
    ("value of the target with a duplicate APPLY", "UPDATE a SET a.qty = a.id FROM m_target a CROSS APPLY "
     "(SELECT d.val FROM m_source_dup d WHERE d.id = a.id) x",
     {"oracle": ["SET a.QTY = a.ID WHERE ROWID IN ( SELECT a.ROWID FROM M_TARGET a CROSS APPLY", no("MERGE")]}),
    ("subquery that reads no source", "UPDATE t SET qty = (SELECT MAX(id) FROM w_key) FROM m_target t "
     "JOIN m_source_dup d ON d.id = t.id",
     pg_ora("SET qty = ( SELECT MAX(id) FROM w_key ) FROM m_source_dup AS d",
            ["SET QTY = ( SELECT MAX(ID) FROM W_KEY ) WHERE EXISTS( SELECT 1 FROM M_SOURCE_DUP d", no("MERGE")])),
    ("subquery that reads the target", "UPDATE t SET qty = (SELECT MAX(k.id) FROM w_key k WHERE k.id = t.id) "
     "FROM m_target t JOIN m_source_dup d ON d.id = t.id",
     pg_ora("WHERE k.id = t.id ) FROM m_source_dup AS d", no("MERGE"))),
    ("subquery that reads the source", "UPDATE t SET qty = (SELECT MAX(k.id) FROM w_key k WHERE k.id = d.id) "
     "FROM m_target t JOIN m_source_dup d ON d.id = t.id", pg_ora(refused("R18"), "MERGE INTO")),
    ("subquery with a source of the same name", "UPDATE t SET qty = (SELECT COUNT(*) FROM w_key d WHERE d.id = t.id) "
     "FROM m_target t JOIN m_source_dup d ON d.id = t.id",
     pg_ora("FROM w_key AS d WHERE d.id = t.id ) FROM m_source_dup AS d", no("MERGE"))),
    ("value of the source", "UPDATE t SET qty = s.qty FROM m_target t LEFT JOIN m_source s ON s.id = t.id",
     pg_ora("SET qty = s_.v1_ FROM (", "WHEN MATCHED THEN UPDATE SET t.QTY = s_.v1_")),
    ("DEFAULT with LEFT JOIN", "UPDATE d SET d.b = DEFAULT, d.a = s.qty FROM t_def d LEFT JOIN m_source s "
     "ON s.id = d.a WHERE d.id = 2",
     pg_ora(["SET b = DEFAULT, a = s_.v2_ FROM (", no("DEFAULT AS")],
            ["SET d.B = DEFAULT, d.A = s_.v2_", no("DEFAULT AS")])),
    ("NULL with LEFT JOIN", "UPDATE a SET a.qty = NULL FROM m_target a LEFT JOIN m_source s ON s.id = a.id "
     "WHERE s.id IS NULL",
     pg_ora(["SET qty = NULL FROM (", no("NULL AS v1_")], "SET a.QTY = NULL WHERE ROWID IN")),
    ("CREATE INDEX with a WHERE and a WITH clause", "CREATE INDEX i1 ON t_kv (k) WHERE n > 1 WITH (FILLFACTOR = 80)",
     both(refused("R25", "index options"))),
    ("CASE with NULL in every branch", "UPDATE a SET a.qty = CASE WHEN s.id IS NULL THEN NULL ELSE NULL END "
     "FROM m_target a LEFT JOIN m_source s ON s.id = a.id", both(refused("R25", "Msg 8133"))),
    ("CASE with one value", "UPDATE a SET a.qty = CASE WHEN s.id IS NULL THEN NULL ELSE s.qty END "
     "FROM m_target a LEFT JOIN m_source s ON s.id = a.id",
     both("THEN NULL ELSE")),
    ("sequence value with a join", "UPDATE t SET qty = NEXT VALUE FOR seq_dml FROM m_target t JOIN m_source s "
     "ON s.id = t.id",
     pg_ora("SET qty = CAST(NEXTVAL('seq_dml') AS INT) FROM m_source AS s", ["seq_dml.NEXTVAL", no("MERGE")])),
    ("sequence value with a duplicate join", "UPDATE t SET qty = NEXT VALUE FOR seq_dml FROM m_target t "
     "JOIN m_source_dup d ON d.id = t.id", pg_ora(refused("R18"), ["seq_dml.NEXTVAL", "WHERE EXISTS(", no("MERGE")])),
    ("sequence value with a duplicate LEFT JOIN", "UPDATE t SET qty = NEXT VALUE FOR seq_dml + 1 FROM m_target t "
     "LEFT JOIN m_source_dup d ON d.id = t.id", pg_ora(refused("R18"), ["seq_dml.NEXTVAL + 1", "WHERE ROWID IN"])),
    ("sequence value with a LEFT JOIN of a key", "UPDATE t SET qty = NEXT VALUE FOR seq_dml FROM m_target t "
     "LEFT JOIN m_source s ON s.id = t.id", pg_ora("NEXTVAL('seq_dml')", ["seq_dml.NEXTVAL", "WHERE ROWID IN"])),
    ("sequence value with FROM without the target", "UPDATE m_target SET qty = NEXT VALUE FOR seq_dml "
     "FROM m_source_dup d WHERE d.id = m_target.id", pg_ora(refused("R18"), ["seq_dml.NEXTVAL", "WHERE EXISTS("])),
    ("constant with a duplicate join", "UPDATE t SET qty = 5 FROM m_target t LEFT JOIN m_source_dup d ON d.id = t.id",
     both("5")),
    ("sequence value beside a source value", "UPDATE t SET qty = NEXT VALUE FOR seq_dml, val = s.val "
     "FROM m_target t JOIN m_source s ON s.id = t.id",
     pg_ora("NEXTVAL('seq_dml')", refused("R25", "NEXTVAL is not allowed in a subquery"))),
]


@table(JOINED_VALUES)
def test_values_of_a_joined_update(sql, expected, target):
    check(sql, target, expected)


OUTPUT_DELETED = [
    ("sequence", "UPDATE m_target SET qty = NEXT VALUE FOR seq_dml OUTPUT deleted.qty WHERE id = 2",
     ["NEXTVAL('seq_dml')", "n_.id = 2 RETURNING o_.qty"]),
    ("bare name of the changed row in a subquery", "UPDATE t_kv SET n = 100 OUTPUT deleted.n "
     "WHERE EXISTS (SELECT 1 FROM m_source s WHERE s.qty = n + 40)", "WHERE s.qty = n_.n + 40"),
    ("the subquery has the name", "UPDATE m_target SET qty = 1 OUTPUT deleted.qty "
     "WHERE EXISTS (SELECT 1 FROM m_source s WHERE s.id = m_target.id AND qty = 0)", "s.id = n_.id AND qty = 0"),
    ("a source called n_", "UPDATE m_target SET qty = 1 OUTPUT deleted.qty "
     "WHERE EXISTS (SELECT 1 FROM m_source n_ WHERE n_.id = m_target.id)",
     ["UPDATE m_target AS n_1", "WHERE n_.id = n_1.id"]),
]


@pytest.mark.parametrize("sql, expected", [case[1:] for case in OUTPUT_DELETED],
                         ids=[case[0] for case in OUTPUT_DELETED])
def test_output_of_the_old_row(sql, expected):
    check(sql, "postgres", expected)
    check(sql, "oracle", refused("R20"))


def test_out_binds_of_an_oracle_output():
    result = run("UPDATE w_edge SET e_bit = 1 OUTPUT inserted.e_flt, inserted.e_real, inserted.e_vc, inserted.id + 1, "
                 "inserted.id * 2 AS d, inserted.e_flt / 2 AS f WHERE id = 64", "oracle")
    assert [column["name"] for column in result.returning] == ["E_FLT", "E_REAL", "E_VC", "", "d", "f"]
    assert [column["type"] for column in result.returning] == ["BINARY_DOUBLE", "BINARY_FLOAT", "VARCHAR2(40)",
                                                               "NUMBER", "NUMBER", "BINARY_DOUBLE"]


CTE_TARGETS = [
    ("ORDER BY a position", "WITH x AS (SELECT TOP 2 product_id, sku, qty_on_hand FROM products "
     "ORDER BY 3 DESC, product_id) DELETE FROM x",
     pg_ora("SELECT product_id, sku, qty_on_hand, tableoid AS tid_, ctid AS rid_ FROM products ORDER BY 3 DESC",
            "SELECT PRODUCT_ID, SKU, QTY_ON_HAND, ROWID AS rid_ FROM PRODUCTS ORDER BY 3 DESC")),
    ("a position that names the key", "WITH x AS (SELECT TOP 2 id, qty FROM m_target ORDER BY 1) DELETE FROM x",
     pg_ora("ORDER BY 1", "ORDER BY 1")),
    ("a sequence value", "WITH x AS (SELECT id, qty FROM m_target WHERE id = 2) UPDATE x SET qty = NEXT VALUE FOR "
     "seq_dml", pg_ora("SET qty = CAST(NEXTVAL('seq_dml') AS INT) WHERE (tableoid, ctid) IN", "WHERE ROWID IN")),
    ("a computed value", "WITH x AS (SELECT id, qty, ROW_NUMBER() OVER (ORDER BY id) AS rn FROM m_target) "
     "UPDATE x SET qty = rn WHERE rn > 1",
     pg_ora(["UPDATE m_target AS x SET qty = s_.v1_ FROM ( SELECT x.tid_, x.rid_,", ") AS x WHERE rn > 1 ) AS s_",
             "WHERE x.ctid = s_.rid_ AND x.tableoid = s_.tid_"],
            ["MERGE INTO M_TARGET x USING ( SELECT x.rid_,", ") x WHERE rn > 1 ) s_ ON ( x.ROWID = s_.rid_ )"])),
    ("a computed value of tied rows", "WITH x AS (SELECT id, grp, qty, ROW_NUMBER() OVER (ORDER BY grp) AS rn "
     "FROM loc_part) UPDATE x SET qty = rn", both(refused("R25", "tied rows"))),
    ("a position after the select list", "WITH x AS (SELECT TOP 1 id, qty FROM m_target ORDER BY 3, 1) DELETE FROM x",
     both(refused("R25", "position 3 is out of the range"))),
    ("the position 0", "WITH x AS (SELECT TOP 1 id, qty FROM m_target ORDER BY 0, id) UPDATE x SET qty = 1",
     both(refused("R25", "position 0 is out of the range"))),
    ("a position after a star", "WITH x AS (SELECT TOP 1 * FROM m_target ORDER BY id, 4) DELETE FROM x",
     both(refused("R25", "position 4 is out of the range"))),
    ("a position with OFFSET", "WITH x AS (SELECT id, qty FROM m_target ORDER BY 3, id OFFSET 0 ROWS FETCH NEXT 1 ROWS "
     "ONLY) UPDATE x SET qty = 1", both(refused("R25", "Msg 108"))),
    ("a position in a star", "WITH x AS (SELECT TOP 1 *, qty + 1 AS q FROM m_target ORDER BY id, 4) DELETE FROM x",
     both("ORDER BY")),
    ("a column called rid_", "WITH x AS (SELECT TOP 1 id, qty AS rid_ FROM m_target ORDER BY 1) DELETE FROM x",
     both(refused("R25", "the column rid_ of the CTE"))),
    ("a computed column called RID_", "WITH x AS (SELECT id, qty, ROW_NUMBER() OVER (ORDER BY id) AS [RID_] "
     "FROM m_target) UPDATE x SET qty = [RID_]", both(refused("R25", "the column rid_ of the CTE"))),
    ("a column called tid_", "WITH x AS (SELECT id, qty AS tid_ FROM m_target) DELETE FROM x WHERE id = 1",
     pg_ora(refused("R25", "the column tid_ of the CTE"), "QTY AS tid_, ROWID AS rid_")),
    ("a position that names no key", "WITH x AS (SELECT TOP 2 id, grp FROM loc_part ORDER BY 2) DELETE FROM x",
     both(refused("R17"))),
]


@table(CTE_TARGETS)
def test_cte_target(sql, expected, target):
    check(sql, target, expected)


TIED = [
    ("row number", "WITH x AS (SELECT id, val, ROW_NUMBER() OVER (PARTITION BY id ORDER BY id) AS rn "
     "FROM m_source_dup) DELETE FROM x WHERE rn > 1", True),
    ("row number with the key", "WITH x AS (SELECT id, grp, ROW_NUMBER() OVER (PARTITION BY grp ORDER BY id) AS rn "
     "FROM loc_part) DELETE FROM x WHERE rn > 1", False),
    ("row number that WHERE does not read", "WITH x AS (SELECT id, grp, ROW_NUMBER() OVER (ORDER BY grp) AS rn "
     "FROM loc_part) DELETE FROM x WHERE grp = 1", False),
    ("rank", "WITH x AS (SELECT id, RANK() OVER (ORDER BY grp) AS rk FROM loc_part) DELETE FROM x WHERE rk > 1",
     False),
    ("running total by rows", "WITH x AS (SELECT id, SUM(qty) OVER (ORDER BY grp ROWS UNBOUNDED PRECEDING) AS s "
     "FROM loc_part) DELETE FROM x WHERE s > 10", True),
    ("running total by range", "WITH x AS (SELECT id, SUM(qty) OVER (ORDER BY grp) AS s FROM loc_part) "
     "DELETE FROM x WHERE s > 10", False),
]


@pytest.mark.parametrize("sql, warned", [case[1:] for case in TIED], ids=[case[0] for case in TIED])
@pytest.mark.parametrize("target", ["postgres", "oracle"])
def test_tied_rows_of_a_cte_target_have_a_warning(sql, warned, target):
    assert ("W31" in [note.code for note in run(sql, target).warnings]) == warned


VALUES = [
    ("numbers in parentheses", "INSERT INTO m_target (id, val) VALUES (11, (1)), (12, (2.5))",
     both(["'1.0'", "'2.5'"])),
    ("half away from zero", "INSERT INTO m_target (id, val) VALUES (11, 1%s), (12, 0.5), (13, (2.5)), (14, -0.5)"
     % ("0" * 18), both(["'0.5'", "'2.5'"])),
    ("half away from zero in a wide union", "INSERT INTO w_matrix (id, t_vc40) VALUES (11, 1%s), (12, 0.5), "
     "(13, (2.5)), (14, -0.5)" % ("0" * 37), both(["12, '1'", "13, '3'", "14, '-1'"])),
    ("half away from zero at one decimal", "INSERT INTO w_matrix (id, t_vc40) VALUES (11, %s), (12, 0.25)"
     % "1234567890123456789012345678901234567", both("12, '0.3'")),
    ("a long int into varchar(n)", "INSERT INTO w_matrix (id, t_vc5) VALUES (11, 123456), (12, (-12345)), (13, 12345), "
     "(14, '123456'), (15, NULL)", both(["11, '*'", "12, '*'", "13, '12345'", "14, '*'", "15, NULL"])),
    ("a long int into char(n)", "INSERT INTO w_matrix (id, t_ch10) VALUES (11, -2147483648), (12, 2)",
     both(["11, '*'", "12, '2'"])),
    ("a long int into nvarchar(n)", "INSERT INTO w_matrix (id, t_nvc5) VALUES (11, 123456), (12, 2)",
     both(["11, '123456'", "12, '2'"])),
    ("a text beside a typed NULL", "INSERT INTO w_matrix (id, t_int) VALUES (11, '7'), (12, CAST(NULL AS varchar(9)))",
     pg_ora("(11, 7), (12, CAST(NULL AS INT))", ["11, 7", "CAST(NULL AS NUMBER(10))"])),
    ("a decimal text beside a typed NULL", "INSERT INTO w_matrix (id, t_dec) VALUES (11, CAST(NULL AS varchar(9))), "
     "(12, '7.5')", pg_ora("CAST(NULL AS DECIMAL(10, 3))), (12, 7.5)", ["CAST(NULL AS NUMBER(10, 3))", "12, 7.5"])),
    ("a float text beside a typed NULL", "INSERT INTO w_matrix (id, t_flt) VALUES (11, '7.5'), "
     "(12, CAST(NULL AS varchar(9)))", pg_ora("CAST(NULL AS DOUBLE PRECISION)", "TO_BINARY_DOUBLE(NULL)")),
    ("a bad text beside a typed NULL", "INSERT INTO w_matrix (id, t_int) VALUES (11, 'x'), "
     "(12, CAST(NULL AS varchar(9)))", both(refused("R25", "cannot convert 'x'"))),
    ("typed NULLs of two types", "INSERT INTO w_matrix (id, t_int) VALUES (11, CAST(NULL AS varchar(9))), "
     "(12, CAST(NULL AS int))", both(refused("R25", "mixes expressions of different types"))),
    ("a typed NULL beside the NULL of a subquery", "INSERT INTO w_matrix (id, t_bit) VALUES (11, (SELECT NULL)), "
     "(12, CAST(NULL AS varchar(9)))", {"oracle": refused("R25", "mixes expressions of different types")}),
    ("signs", "INSERT INTO m_target (id, val) VALUES (11, -(1)), (12, -(2.5)), (13, -(-(3)))",
     both(["'-1.0'", "'-2.5'", "'3.0'"])),
    ("int beside a text", "INSERT INTO m_target (id, val) VALUES (11, (1)), (12, ('7'))", both(["'1'", "'7'"])),
    ("a number expression beside a bit", "INSERT INTO w_bag (t_bit) VALUES (CAST(1 AS bit)), (CAST(2 AS int))",
     pg_ora("(TRUE), (( CAST(2 AS INT) <> 0 ))", "CASE WHEN CAST(2 AS NUMBER(10)) IS NULL THEN NULL")),
    ("money and float texts", "UPDATE w_edge SET e_mon = '$5', e_smon = '1,000.50', e_flt = '1d2' WHERE id = 1",
     pg_ora("e_mon = 5, e_smon = 1000.5, e_flt = CAST(1e2 AS DOUBLE PRECISION)",
            "E_MON = 5, E_SMON = 1000.5, E_FLT = 1e2D")),
    ("int text with a tab", "UPDATE m_target SET qty = '5\t' WHERE id = 1", both(refused("R25", "cannot convert"))),
    ("int text with blanks", "UPDATE m_target SET qty = ' 5 ' WHERE id = 1", pg_ora("qty = 5", "QTY = 5")),
    ("text over tinyint", "INSERT INTO w_edge (id, e_ti) VALUES (200, '300'), (201, 1)",
     both(refused("R25", "out of the range of tinyint"))),
    ("text in tinyint", "INSERT INTO w_edge (id, e_ti) VALUES (200, '255'), (201, 1)", both("200, 255")),
    ("text over the int column of a union", "INSERT INTO w_edge (id, e_bi) VALUES (200, '3000000000'), (201, 1)",
     both(refused("R25", "Msg 248"))),
    ("real text over real", "UPDATE w_edge SET e_real = '3.5e38' WHERE id = 67",
     both(refused("R25", "Msg 8115"))),
]


TRUE_OF_A_TEXT = "WHEN UPPER(TRIM(%s)) = 'TRUE' THEN"

BIT_OF_A_TEXT = [
    ("text column", "UPDATE w_matrix SET t_bit = s_vc", pg_ora(TRUE_OF_A_TEXT % "s_vc", TRUE_OF_A_TEXT % "S_VC")),
    ("CASE of texts", "UPDATE w_matrix SET t_bit = CASE WHEN s_int = 42 THEN 'true' ELSE 'false' END",
     both("THEN 'true' ELSE 'false' END)) = 'TRUE' THEN")),
    ("comparison", "DELETE FROM w_matrix WHERE s_bit = s_vc",
     pg_ora(TRUE_OF_A_TEXT % "s_vc", TRUE_OF_A_TEXT % "S_VC")),
]


@table(BIT_OF_A_TEXT)
def test_bit_of_a_text_expression(sql, expected, target):
    check(sql, target, expected)


@table(VALUES)
def test_values(sql, expected, target):
    check(sql, target, expected)


IDENTITY_VALUES = [
    ("VALUES without a list", "INSERT INTO t_ident VALUES ('a', 5), ('b', 6)",
     pg_ora("INSERT INTO t_ident ( name, qty ) VALUES", "INSERT INTO T_IDENT ( NAME, QTY ) SELECT")),
    ("SELECT without a list", "INSERT INTO t_ident SELECT val, qty FROM m_source WHERE id = 4",
     pg_ora("INSERT INTO t_ident ( name, qty ) SELECT", "INSERT INTO T_IDENT ( NAME, QTY ) SELECT")),
    ("a value for each column", "INSERT INTO t_ident VALUES (1, 'a', 5)",
     both(refused("R25", "without its identity column"))),
    ("UPDATE of the identity", "UPDATE t_ident SET id = 7 WHERE id = 3",
     both(refused("R25", "a value for the identity column"))),
    ("UPDATE of another column", "UPDATE t_ident SET qty = 7 WHERE id = 3", pg_ora("qty = 7", "QTY = 7")),
    ("MERGE with an identity value", "MERGE t_ident AS t USING m_source AS s ON t.id = s.id "
     "WHEN NOT MATCHED THEN INSERT (id, name) VALUES (s.id, s.val);",
     both(refused("R25", "a value for the identity column"))),
    ("MERGE without an identity value", "MERGE t_ident AS t USING m_source AS s ON t.id = s.id "
     "WHEN NOT MATCHED THEN INSERT (name) VALUES (s.val);", pg_ora("INSERT (name)", "INSERT (NAME)")),
]


MISSING_VALUES = [
    ("fewer values than columns", "INSERT INTO t_kv VALUES ('a')",
     {"postgres": refused("R25", "SQL Server skips a computed column and raises Msg 213 when another value is missing")}),
    ("a value for each column of the table", "INSERT INTO t_kv VALUES ('a', 'b', 1)", both("('a', 'b', 1)")),
]


@table(MISSING_VALUES)
def test_values_without_a_column_list(sql, expected, target):
    check(sql, target, expected)


@table(IDENTITY_VALUES)
def test_identity_columns_of_a_write(sql, expected, target):
    check(sql, target, expected)


SELECT_INTO = [
    ("NULL is int", "SELECT id, NULL AS note INTO s_new FROM m_source",
     pg_ora("CAST(NULL AS INT) AS note", "CAST(NULL AS NUMBER(10)) AS note")),
    ("empty text", "SELECT id, '' AS tag INTO s_new FROM m_source", {"oracle": "CAST('' AS VARCHAR2(1 CHAR)) AS tag"}),
    ("empty variable", "DECLARE @v varchar(10) = ''; SELECT id, @v AS v INTO s_new FROM m_source",
     {"oracle": "AS VARCHAR2(10 CHAR)) AS v"}),
    ("NULL in each branch is int", "SELECT NULL AS note INTO s_new UNION ALL SELECT NULL UNION ALL SELECT NULL",
     pg_ora("SELECT CAST(NULL AS INT) AS note UNION ALL SELECT CAST(NULL AS INT) UNION ALL SELECT CAST(NULL AS INT) )",
            "SELECT CAST(NULL AS NUMBER(10)) AS note FROM DUAL UNION ALL SELECT CAST(NULL AS NUMBER(10)) FROM DUAL")),
    ("NULL beside a number", "SELECT NULL AS note INTO s_new UNION ALL SELECT 2",
     pg_ora("( SELECT NULL AS note UNION ALL SELECT 2 )",
            "( SELECT NULL AS note FROM DUAL UNION ALL SELECT 2 FROM DUAL )")),
    ("empty text in each branch", "SELECT '' AS tag INTO s_new UNION ALL SELECT ''",
     pg_ora("( SELECT '' AS tag UNION ALL SELECT '' )",
            "SELECT CAST('' AS VARCHAR2(1 CHAR)) AS tag FROM DUAL UNION ALL SELECT CAST('' AS VARCHAR2(1 CHAR)) "
            "FROM DUAL")),
    ("empty text and NULL", "SELECT NULL AS tag INTO s_new UNION ALL SELECT ''",
     {"oracle": "SELECT CAST(NULL AS VARCHAR2(1 CHAR)) AS tag FROM DUAL"}),
    ("a bit in each branch", "DECLARE @b bit = 1; SELECT @b AS flag INTO s_new UNION ALL SELECT @b",
     pg_ora("SELECT TRUE AS flag UNION ALL SELECT TRUE",
            "SELECT CAST(1 AS NUMBER(1)) AS flag FROM DUAL UNION ALL SELECT CAST(1 AS NUMBER(1)) FROM DUAL")),
    ("~ of a bit in each branch", "SELECT ~CAST(1 AS bit) AS flag INTO s_new UNION SELECT ~CAST(0 AS bit)",
     pg_ora(("AS BOOLEAN) AS flag UNION SELECT CAST(", "AS BOOLEAN) ) AS u_"),
            "AS NUMBER(1)) AS flag FROM DUAL UNION")),
    ("a bit behind the star of a derived table",
     "DECLARE @b bit = 1; SELECT * INTO s_new FROM (SELECT @b AS flag, id, @b AS [Two Words] FROM m_source) AS d",
     pg_ora('SELECT CAST(flag AS BOOLEAN) AS flag, id, CAST("Two Words" AS BOOLEAN) AS "Two Words" INTO s_new FROM (',
            'SELECT CAST(flag AS NUMBER(1)) AS flag, ID, CAST("Two Words" AS NUMBER(1)) AS "Two Words" FROM (')),
    ("a bit behind two stars", "SELECT * INTO s_new FROM (SELECT * FROM (SELECT ~CAST(id AS bit) AS flag FROM m_source) "
     "AS a) AS b", pg_ora("SELECT CAST(flag AS BOOLEAN) AS flag INTO s_new FROM (",
                          "SELECT CAST(flag AS NUMBER(1)) AS flag FROM (")),
    ("a bit of a CTE beside a table", "WITH c AS (SELECT ~CAST(id AS bit) AS flag FROM m_source) SELECT c.*, m.id "
     "INTO s_new FROM m_source AS m CROSS JOIN c",
     pg_ora("SELECT CAST(c.flag AS BOOLEAN) AS flag, m.id INTO s_new FROM",
            "SELECT CAST(c.flag AS NUMBER(1)) AS flag, m.ID FROM")),
    ("a star without a bit value", "SELECT * INTO s_new FROM (SELECT id, 1 AS n FROM m_source) AS d",
     pg_ora("SELECT * INTO s_new FROM (", "SELECT * FROM (")),
    ("the case of an alias of a union",
     "SELECT 1 AS [OrderId], 2 AS n INTO s_new UNION ALL SELECT 2, 3 ORDER BY orderid",
     pg_ora(('SELECT 1 AS "OrderId", 2 AS n UNION ALL', 'ORDER BY "OrderId" NULLS FIRST'),
            ("SELECT 1 AS OrderId, 2 AS n FROM DUAL", "ORDER BY OrderId NULLS FIRST"))),
    ("empty national variable", "DECLARE @v nvarchar(40) = N''; SELECT id, @v AS v INTO s_new FROM m_source",
     {"oracle": "CAST('' AS VARCHAR2(40 CHAR)) AS v"}),
    ("empty national variable without a length", "DECLARE @v nvarchar(max) = N''; SELECT id, @v AS v INTO s_new "
     "FROM m_source", {"oracle": "TO_CLOB('') AS v"}),
    ("CASE of an empty national variable", "DECLARE @v nvarchar(40) = N''; SELECT CASE WHEN id = 1 THEN @v "
     "ELSE N'' END AS v INTO s_new FROM m_source", {"oracle": "END AS VARCHAR2(40 CHAR)) AS v"}),
    ("empty national text", "SELECT id, N'' AS tag INTO s_new FROM m_source",
     {"oracle": "CAST('' AS VARCHAR2(1 CHAR)) AS tag"}),
]


@table(SELECT_INTO)
def test_empty_columns_of_select_into(sql, expected, target):
    check(sql, target, expected)


MATCHED = "WHEN MATCHED THEN UPDATE SET qty = s.qty WHEN NOT MATCHED BY SOURCE THEN DELETE;"
NO_FULL_JOIN = refused("R25", "PostgreSQL has no FULL JOIN for it")
VALUES_SOURCE = ("MERGE m_target AS t USING (VALUES (3, 7)) AS %s (id, qty) ON t.id = %s.id WHEN MATCHED THEN "
                 "UPDATE SET qty = %s.qty WHEN NOT MATCHED BY SOURCE THEN DELETE;")
MADE_SOURCE = "MERGE m_target AS t USING (SELECT id, qty AS %s FROM m_source) AS s ON t.id = s.id "
MADE_NAME = MADE_SOURCE + "WHEN MATCHED THEN UPDATE SET qty = s.%s WHEN NOT MATCHED BY SOURCE THEN DELETE;"
MADE_TWO = MADE_SOURCE + "WHEN MATCHED AND s.id > 2 THEN UPDATE SET qty = s.%s WHEN MATCHED THEN DELETE;"


@pytest.mark.parametrize("name, shown", [("[Src]", "Src"), ('"Src"', "Src"), ("Limit", '"Limit"'),
                                         ("[order]", '"order"'), ("[My Src]", '"My Src"')])
def test_the_name_of_a_values_source_has_one_spelling(name, shown):
    check(VALUES_SOURCE % (name, name, name), "postgres",
          "SELECT %s.*, 1 AS src_ FROM (VALUES (3, 7)) AS %s(id, qty)" % (shown, shown))


@pytest.mark.parametrize("sql, name, targets", [
    (MADE_NAME, "src_", ("postgres", "oracle")), (MADE_NAME, "rid_", ("postgres", "oracle")),
    (MADE_NAME, "tid_", ("postgres",)), (MADE_NAME, "act_", ("oracle",)),
    (MADE_TWO, "rid_", ("oracle",)), (MADE_TWO, "act_", ("oracle",))])
def test_a_source_column_with_the_name_of_a_made_column(sql, name, targets):
    for target in ("postgres", "oracle"):
        check(sql % (name, name), target, refused("R25", "the column %s of the source of the MERGE" % name)
              if target in targets else ".%s" % name)
    check(sql % ("q", "q"), "oracle", "u_.q")


def test_a_source_with_a_star_and_the_name_of_a_made_column():
    merge = ("MERGE m_target AS t USING (SELECT s.*, s.qty AS %s FROM m_source s) AS u ON t.id = u.id WHEN MATCHED "
             "THEN UPDATE SET qty = u.id WHEN NOT MATCHED BY SOURCE THEN DELETE;")
    clash = "the column %s of the source of the MERGE"
    check(merge % "src_", "postgres", refused("R25", clash % "src_"))
    check(merge % "src_", "oracle", refused("R25", clash % "src_"))
    check(merge % "rid_", "postgres", refused("R25", clash % "rid_"))
    for name, target in (("rid_", "oracle"), ("extra", "postgres"), ("extra", "oracle")):
        check(merge % name, target, "FULL JOIN")


MERGES = [
    ("the names t2, s2 and u_ are free", "MERGE m_target AS t USING m_source AS s ON t.id = s.id " + MATCHED,
     pg_ora([") AS s2 FULL JOIN m_target AS t2 ON t2.id = s2.id ) AS u_ ON"],
            [") s2 FULL JOIN M_TARGET t2 ON t2.ID = s2.ID ) u_ ON"])),
    ("a subquery called t2", "MERGE m_target AS t USING m_source AS s ON t.id = s.id WHEN MATCHED AND EXISTS "
     "(SELECT 1 FROM loc_part AS t2 WHERE t2.id = t.id) THEN DELETE;",
     {"oracle": ["LOC_PART t2 WHERE t2.ID = t2_1.ID", "JOIN M_TARGET t2_1 ON t2_1.ID = s.ID"]}),
    ("a source called t2", "MERGE m_target AS t1 USING m_source AS t2 ON t1.id = t2.id "
     "WHEN MATCHED AND t1.qty <> t2.qty THEN DELETE;",
     {"oracle": ["t2_1.QTY <> t2.QTY", "FROM M_SOURCE t2 JOIN M_TARGET t2_1 ON t2_1.ID = t2.ID"]}),
    ("a subquery called S2", "MERGE m_target AS t USING m_source AS s ON t.id = s.id WHEN MATCHED AND EXISTS "
     "(SELECT 1 FROM loc_part S2 WHERE S2.id = s.id) THEN UPDATE SET qty = -1 WHEN NOT MATCHED BY SOURCE THEN DELETE;",
     pg_ora(") AS s2_1 FULL JOIN", "S2.ID = s2_1.ID")),
    ("a set operation in a condition", "MERGE m_target AS t USING m_source AS s ON t.id = s.id WHEN MATCHED "
     "AND EXISTS (SELECT t.val EXCEPT SELECT s.val) THEN UPDATE SET qty = s.qty "
     "WHEN NOT MATCHED BY SOURCE THEN DELETE;",
     pg_ora(") AS u_1 ON t.ctid = u_1.rid_", ") u_1 ON ( t.ROWID = u_1.rid_ )")),
    ("bare source names", "MERGE m_target AS t USING (SELECT id AS sid, qty AS sq FROM m_source) AS s ON t.id = s.sid "
     "WHEN MATCHED THEN UPDATE SET qty = sq WHEN NOT MATCHED BY SOURCE AND qty > 15 THEN DELETE;",
     pg_ora(["SET qty = u_.sq", "t.qty > 15"], ["u_.sq", "t2.QTY > 15"])),
    ("a bare name of both sides", "MERGE m_target AS t USING m_source AS s ON t.id = s.id "
     "WHEN MATCHED AND qty > 0 THEN DELETE;", both(refused("R19"))),
    ("a target without an alias", "MERGE m_target USING m_source AS s ON m_target.id = s.id "
     "WHEN MATCHED AND s.qty = 0 THEN DELETE WHEN MATCHED THEN UPDATE SET qty = s.qty;",
     {"oracle": "THEN u_.QTY ELSE M_TARGET.QTY END"}),
    ("a source in brackets", "MERGE m_target AS t USING (VALUES (3, 'q', 7)) AS [Src] ([Id], [Val], [Qty]) "
     "ON t.id = [Src].[Id] WHEN MATCHED THEN UPDATE SET qty = [Src].[Qty] WHEN NOT MATCHED BY SOURCE THEN DELETE;",
     pg_ora('t2.id = s2."Id"', "s2.Qty")),
    ("no equality and an INSERT", "MERGE m_target AS t USING m_source AS s ON t.id > s.id "
     "WHEN MATCHED THEN UPDATE SET qty = s.qty WHEN NOT MATCHED THEN INSERT (id, qty) VALUES (s.id + 100, s.qty) "
     "WHEN NOT MATCHED BY SOURCE THEN DELETE;", pg_ora(NO_FULL_JOIN, "FULL JOIN")),
    ("no equality and no INSERT", "MERGE m_target AS t USING m_source AS s ON t.id > s.id " + MATCHED,
     pg_ora([") AS s2 RIGHT JOIN m_target AS t2 ON t2.id > s2.id", no("FULL JOIN")], "FULL JOIN")),
    ("two equalities with OR", "MERGE m_target AS t USING m_source AS s ON t.id = s.id OR t.qty = s.qty "
     "WHEN MATCHED THEN UPDATE SET val = s.val WHEN NOT MATCHED THEN INSERT (id) VALUES (s.id) "
     "WHEN NOT MATCHED BY SOURCE THEN DELETE;", pg_ora(NO_FULL_JOIN, "FULL JOIN")),
    ("an equality and a range", "MERGE m_target AS t USING m_source AS s ON t.id = s.id AND t.qty > s.qty "
     + MATCHED, both("FULL JOIN")),
    ("DEFAULT with two matched clauses", "MERGE t_def AS t USING m_source AS s ON t.id = s.id "
     "WHEN MATCHED AND s.id > 2 THEN UPDATE SET b = DEFAULT WHEN MATCHED THEN DELETE;",
     pg_ora("SET b = DEFAULT", refused("R25", "DEFAULT"))),
    ("a joined source", "MERGE m_target AS t USING (m_source c LEFT JOIN t_kv p ON p.n = c.id + 10) ON t.id = c.id "
     "WHEN MATCHED THEN UPDATE SET val = p.v;",
     pg_ora("USING ( m_source AS c LEFT JOIN t_kv AS p ON p.n = c.id + 10 ) ON t.id = c.id",
            ["USING ( SELECT c.ID AS v1_, p.V AS v2_ FROM M_SOURCE c LEFT JOIN T_KV p ON p.N = ",
             ") s_ ON ( t.ID = s_.v1_ ) WHEN MATCHED THEN UPDATE SET VAL = s_.v2_"])),
    ("a joined source with an INSERT and a DELETE", "MERGE m_target AS t USING (m_source c JOIN t_kv p ON p.n = c.id) "
     "ON t.id = c.id WHEN MATCHED AND c.qty > 1 THEN DELETE WHEN MATCHED THEN UPDATE SET val = v "
     "WHEN NOT MATCHED THEN INSERT (id, val, qty) VALUES (c.id, p.v, c.qty);",
     {"oracle": ["FROM ( SELECT c.ID AS v1_, c.QTY AS v2_, p.V AS v3_ FROM M_SOURCE c JOIN T_KV p ON p.N = c.ID ) s_ "
                 "LEFT JOIN M_TARGET t2 ON t2.ID = s_.v1_", "CASE WHEN s_.v2_ > 1 THEN 'D1' ELSE 'U1' END",
                 "INSERT (ID, VAL, QTY) VALUES (u_.v1_, u_.v3_, u_.v2_) WHERE u_.act_ = 'I1'"]}),
    ("two joins in the source", "MERGE m_target AS t USING ((m_source c JOIN t_kv p ON p.n = c.id) LEFT JOIN w_key w "
     "ON w.id = c.id) ON t.id = c.id WHEN MATCHED THEN UPDATE SET val = p.v, qty = w.id;",
     pg_ora(["USING ( SELECT c.id AS v1_, p.v AS v2_, w.id AS v3_ FROM ( m_source AS c JOIN t_kv AS p ON p.n = c.id ) "
             "LEFT JOIN w_key AS w ON w.id = c.id ) AS s_ ON t.id = s_.v1_", "SET val = s_.v2_, qty = s_.v3_"],
            "LEFT JOIN W_KEY w ON w.ID = c.ID ) s_ ON ( t.ID = s_.v1_ )")),
    ("a joined source with BY SOURCE", "MERGE m_target AS t USING (m_source c LEFT JOIN t_kv p ON p.n = c.id) ON "
     "t.id = c.id WHEN MATCHED THEN UPDATE SET val = p.v WHEN NOT MATCHED BY SOURCE THEN DELETE;",
     pg_ora(["FROM ( SELECT c.id AS v1_, p.v AS v2_ FROM m_source AS c LEFT JOIN t_kv AS p ON p.n = c.id ) AS s_",
             "ON t2.id = s2.v1_", "SET val = u_.v2_", no('"".')],
            ["FROM ( SELECT c.ID AS v1_, p.V AS v2_ FROM M_SOURCE c LEFT JOIN T_KV p ON p.N = c.ID ) s_",
             "ON t2.ID = s2.v1_", no('"".')])),
    ("a subquery with a name of the joined source", "MERGE m_target AS t USING (m_source c JOIN t_kv p ON p.n = c.id) "
     "ON t.id = c.id WHEN MATCHED AND EXISTS (SELECT 1 FROM w_key p WHERE p.id = c.id) THEN UPDATE SET val = p.v;",
     {"oracle": "EXISTS( SELECT 1 FROM W_KEY p WHERE p.ID = s_.v1_ )"}),
    ("a recursive CTE", "WITH r AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM r WHERE n < 6) MERGE m_target AS t "
     "USING r ON t.id = r.n WHEN NOT MATCHED THEN INSERT (id) VALUES (r.n);",
     pg_ora("MERGE INTO m_target AS t USING ( WITH RECURSIVE r AS (", "USING ( WITH r(n) AS (")),
]


@table(MERGES)
def test_merge(sql, expected, target):
    check(sql, target, expected)


@pytest.mark.parametrize("target", ["postgres", "oracle"])
def test_a_bare_target_column_with_the_name_of_a_made_column(target):
    schema = int_tables(target, dst=["v1_", "qty"], src=["id", "amount"], w_key=["id"])
    merge = "MERGE dst AS t USING (src c JOIN w_key w ON w.id = c.id) ON %s = c.id %s;"
    for name in ("v1_", "t.v1_"):
        for clauses, part in (("WHEN NOT MATCHED BY SOURCE THEN DELETE", "where t.v1_ = s_.v1_ )"),
                              ("WHEN MATCHED THEN UPDATE SET qty = c.amount WHEN NOT MATCHED BY SOURCE THEN DELETE",
                               "on t2.v1_ = s2.v1_ )")):
            assert part in flat(translate(merge % (name, clauses), target, schema=schema, mode="write").sql).lower()


@pytest.mark.parametrize("column, value", [("n", "THEN TO_NCHAR('q') ELSE t.N END"), ("s", "THEN 'q' ELSE t.S END")])
def test_character_set_of_a_merged_value(column, value):
    """An Oracle CASE takes one character set: a varchar value of an nvarchar column is TO_NCHAR."""
    check("MERGE INTO blank_vals AS t USING num_vals AS s ON t.id = s.id WHEN MATCHED AND s.id > 2 "
          "THEN UPDATE SET %s = 'q' WHEN MATCHED THEN DELETE;" % column, "oracle", value, "query")


RANGE = "MINVALUE -2147483648 MAXVALUE 2147483647"

DDL = [
    ("real after a keyword name", "CREATE TABLE t (offset real, [b] [real] NULL, real real, value real)",
     pg_ora(['"offset" real', " b real", "real real", "value real"],
            ["offset BINARY_FLOAT", " b BINARY_FLOAT", "real BINARY_FLOAT", "value BINARY_FLOAT"])),
    ("a column called real in an expression", "CREATE TABLE t ([real] int, a AS (-[real]), b AS (+[real]), "
     "CHECK (NOT [real] > 0), CHECK (CASE [real] WHEN 1 THEN 1 ELSE 0 END = 1))",
     both(["-real", "CHECK (NOT real > 0)", "CASE real WHEN 1", no("BINARY_FLOAT"), no("double")])),
    ("real in ALTER TABLE", "ALTER TABLE t_alt ADD a real, real real",
     pg_ora("ADD COLUMN a real, ADD COLUMN real real", "a BINARY_FLOAT, real BINARY_FLOAT")),
    ("key without a null order", "CREATE TABLE t (a int NOT NULL, b int NOT NULL, "
     "PRIMARY KEY CLUSTERED (a ASC, b DESC))",
     both("PRIMARY KEY (a, b)")),
    ("index with a null order", "CREATE INDEX i ON t_kv (n DESC)",
     pg_ora("t_kv(n DESC NULLS LAST)", ["T_KV(N DESC)", no("NULLS")])),
    ("identity from 0", "CREATE TABLE t (id int IDENTITY(0,1) NOT NULL)",
     both("IDENTITY (START WITH 0 INCREMENT BY 1 %s)" % RANGE)),
    ("identity that goes down", "CREATE TABLE t (id smallint IDENTITY(100,-1) NOT NULL)",
     both("IDENTITY (START WITH 100 INCREMENT BY -1 MINVALUE -32768 MAXVALUE 32767)")),
    ("identity from 1", "CREATE TABLE t (id int IDENTITY(1,1) NOT NULL)",
     pg_ora("AS IDENTITY NOT NULL", "IDENTITY (START WITH 1 INCREMENT BY 1 MAXVALUE 2147483647) NOT NULL")),
    ("identity without arguments", "CREATE TABLE t (id smallint IDENTITY NOT NULL)",
     pg_ora("AS IDENTITY NOT NULL", "IDENTITY (START WITH 1 INCREMENT BY 1 MAXVALUE 32767) NOT NULL")),
    ("identity from 5", "CREATE TABLE t (id bigint IDENTITY(5,2))",
     pg_ora("IDENTITY (START WITH 5 INCREMENT BY 2)",
            "IDENTITY (START WITH 5 INCREMENT BY 2 MAXVALUE 9223372036854775807)")),
    ("two identity columns", "CREATE TABLE t (id int IDENTITY, v int IDENTITY)", both(refused("R25", "Msg 2744"))),
    ("two identity columns with arguments", "CREATE TABLE t (id int IDENTITY(1,1), v int IDENTITY(1,1))",
     both(refused("R25", "the second IDENTITY column v"))),
    ("an identity column beside the one of the table", "ALTER TABLE t_trunc ADD v2 int IDENTITY(1,1)",
     both(refused("R25", "Msg 2744"))),
    ("an added identity column", "ALTER TABLE t_alt ADD v2 int IDENTITY(1,1)", both("v2 ")),
    ("identity with NULL", "CREATE TABLE t (id int IDENTITY(1,1) NULL)", both(refused("R25", "Msg 8147"))),
    ("NULL before identity", "CREATE TABLE t (id int NULL IDENTITY)", both(refused("R25", "Msg 8147"))),
    ("a key column with NULL", "CREATE TABLE t (id int NULL PRIMARY KEY)", both(refused("R25", "Msg 8111"))),
    ("a key list with a column with NULL", "CREATE TABLE t (a int NOT NULL, b int NULL, "
     "CONSTRAINT p PRIMARY KEY (a, b))", both(refused("R25", "NULL for the column b"))),
    ("a key beside a column with NULL", "CREATE TABLE t (a int, b int NULL, PRIMARY KEY (a))", both("PRIMARY KEY (a)")),
    ("identity of a decimal", "CREATE TABLE t (id numeric(18,0) IDENTITY(1,1) NOT NULL)",
     pg_ora(refused("R25", "use bigint"), "NUMBER(18,0) GENERATED ALWAYS AS IDENTITY")),
    ("identity of a decimal with a scale", "CREATE TABLE t (id decimal(9,2) IDENTITY(1,1))",
     both(refused("R25", "Msg 2749"))),
    ("sequence options", "CREATE SEQUENCE s AS int START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE NO CACHE "
     "NO CYCLE",
     pg_ora([RANGE, "CACHE 1", "NO CYCLE", no("NO M"), no("NO CACHE")], [RANGE, "NOCACHE", "NOCYCLE", no("NO ")])),
    ("sequence with a bare CACHE", "CREATE SEQUENCE s AS int START WITH 7 INCREMENT BY 1 CACHE",
     both(["START WITH 7", no("CACHE")])),
    ("sequence with numbers", "CREATE SEQUENCE s AS int START WITH 3 INCREMENT BY 2 MINVALUE 1 MAXVALUE 1000 CACHE 10 "
     "CYCLE", both("MINVALUE 1 MAXVALUE 1000 CACHE 10 CYCLE")),
    ("sequence over bigint", "CREATE SEQUENCE s AS decimal(38,0) START WITH 1 INCREMENT BY 1",
     pg_ora(refused("R25", "over bigint"), "MAXVALUE " + "9" * 38)),
    ("two added columns", "ALTER TABLE t_alt ADD a int NULL, b varchar(5) NULL",
     pg_ora("ADD COLUMN a integer, ADD COLUMN b varchar(5)", "ADD (a NUMBER(10), b VARCHAR2(5 CHAR))")),
    ("two dropped columns", "ALTER TABLE order_lines DROP COLUMN line_amount, discount",
     pg_ora("DROP COLUMN line_amount, DROP COLUMN discount", "DROP (LINE_AMOUNT, DISCOUNT)")),
    ("dropped columns with IF EXISTS", "ALTER TABLE order_lines DROP COLUMN IF EXISTS line_amount, discount",
     pg_ora("DROP COLUMN IF EXISTS line_amount, DROP COLUMN IF EXISTS discount", refused("R25", "IF EXISTS"))),
    ("one dropped column", "ALTER TABLE order_lines DROP COLUMN discount",
     pg_ora("DROP COLUMN discount", "DROP COLUMN DISCOUNT")),
    ("two dropped tables", "DROP TABLE t_alt, t_trunc",
     pg_ora("DROP TABLE t_alt, t_trunc", refused("R25", "more than one object"))),
    ("a text column to max", "ALTER TABLE t_trunc ALTER COLUMN v nvarchar(max)",
     pg_ora("TYPE text", refused("R25", "ORA-22858"))),
    ("a text column to a longer text", "ALTER TABLE t_trunc ALTER COLUMN v varchar(40)",
     pg_ora("TYPE varchar(40)", "VARCHAR2(40 CHAR)")),
    ("a default of a nullable added column", "ALTER TABLE t_alt ADD a int DEFAULT 5",
     pg_ora("ADD COLUMN a integer, ALTER COLUMN a SET DEFAULT 5", refused("R25", "leaves the existing rows NULL"))),
    ("a default WITH VALUES", "ALTER TABLE t_alt ADD a int NULL DEFAULT 5 WITH VALUES",
     pg_ora("ADD COLUMN a integer DEFAULT 5", "ADD a NUMBER(10) DEFAULT 5")),
    ("a default WITH VALUES of a column called add", "ALTER TABLE t_alt ADD x int NULL, [add] int NULL DEFAULT 5 WITH "
     "VALUES", pg_ora("ADD COLUMN add integer DEFAULT 5", '"add" NUMBER(10) DEFAULT 5')),
    ("a default WITH VALUES of a column called index", "ALTER TABLE t_alt ADD [index] int NULL DEFAULT 5 WITH VALUES",
     pg_ora("ADD COLUMN index integer DEFAULT 5", 'ADD "index" NUMBER(10) DEFAULT 5')),
    ("a default WITH VALUES of a column called constraint", "ALTER TABLE t_alt ADD \"constraint\" int NULL DEFAULT 5 "
     "WITH VALUES", pg_ora('ADD COLUMN "constraint" integer DEFAULT 5', "ADD constraint NUMBER(10) DEFAULT 5")),
    ("a default without VALUES beside one with VALUES", "ALTER TABLE t_alt ADD [add] int NULL DEFAULT 5, b int NULL "
     "DEFAULT 6 WITH VALUES", {"postgres": ["ADD COLUMN add integer, ALTER COLUMN add SET DEFAULT 5",
                                            "ADD COLUMN b integer DEFAULT 6"]}),
    ("a default of a NOT NULL added column", "ALTER TABLE t_alt ADD a int NOT NULL DEFAULT 5",
     pg_ora("ADD COLUMN a integer DEFAULT 5 NOT NULL", "ADD a NUMBER(10) DEFAULT 5 NOT NULL")),
    ("a NULL default of a bit column", "CREATE TABLE t (a bit DEFAULT NULL)", both("DEFAULT NULL")),
    ("computed int", "CREATE TABLE t (a int, b int, c AS (a * b))",
     {"oracle": "CASE WHEN NOT a * b BETWEEN -2147483648 AND 2147483647 THEN CAST(LENGTH('x') + 10 AS NUMBER(1)) "
      "ELSE a * b END"}),
    ("two computed columns with one expression", "CREATE TABLE t (a int, b int, c AS (a * b), "
     "d AS ([A] * b) PERSISTED)",
     pg_ora(["c integer GENERATED ALWAYS AS (( a * b )) STORED, d integer GENERATED"],
            refused("R25", "the computed columns c and d have one expression"))),
    ("a computed column of a name with the text of another one", "CREATE TABLE t (a int, b int, [a + b] int, "
     "c AS (a + b + 1), d AS ([a + b] + 1))", both(["a + b + 1", '"a + b" + 1'])),
    ("two computed columns of the same columns", "CREATE TABLE t (a int, b int, c AS (a * b), d AS (a + b), e AS (a))",
     both(["a * b", "a + b"])),
    ("computed money", "CREATE TABLE t (m money, c AS (m * m))",
     {"oracle": "WHEN NOT ROUND(m * m, 4) BETWEEN -922337203685477.5808 AND 922337203685477.5807"}),
    ("computed value that stays in its type", "CREATE TABLE t (a smallint, b int, c AS (a - 1), d AS (b))",
     {"oracle": ["a - 1", no("BETWEEN")]}),
    ("unique column that allows NULL", "CREATE TABLE t (a int NOT NULL UNIQUE, b int NULL UNIQUE)",
     {"postgres": ["a integer NOT NULL UNIQUE,", "b integer UNIQUE NULLS NOT DISTINCT"]}),
    ("unique computed column", "CREATE TABLE t (n int NULL, c AS (n + 1) PERSISTED UNIQUE)",
     {"postgres": "STORED UNIQUE NULLS NOT DISTINCT"}),
    ("unique computed column without NULL", "CREATE TABLE t (n int NULL, c AS (n + 1) PERSISTED NOT NULL UNIQUE)",
     {"postgres": ["STORED NOT NULL UNIQUE", no("DISTINCT")]}),
    ("unique identity column", "CREATE TABLE t (id int IDENTITY UNIQUE)", {"postgres": ["UNIQUE", no("DISTINCT")]}),
    ("reserved names in a unique list", "CREATE TABLE t (Limit int, Offset int, Level int, [My Col] int, "
     "CONSTRAINT u UNIQUE (Limit DESC, Offset, Level, [My Col]))",
     pg_ora('( "Limit", "Offset", Level, "My Col" )', '( Limit, Offset, "Level", "My Col" )')),
    ("a key in another case than its column", "CREATE TABLE t (Limit int NOT NULL, Level int NOT NULL, "
     "[First Name] int, größe int NOT NULL, x AS (LIMIT + LEVEL), CONSTRAINT p PRIMARY KEY (limit, level), "
     "UNIQUE ([first name], Größe), CHECK (LIMIT > LEVEL))",
     pg_ora(['PRIMARY KEY ("Limit", Level)', 'UNIQUE NULLS NOT DISTINCT ( "First Name", "größe" )',
             '( "Limit" + Level )', 'CHECK ("Limit" > Level)'],
            ['PRIMARY KEY (Limit, "Level")', 'UNIQUE ( "First Name", "größe" )', 'Limit + "Level"',
             'CHECK (Limit > "Level")'])),
    ("unique index that allows NULL", "CREATE UNIQUE INDEX i ON order_lines (order_id, discount)",
     pg_ora("(order_id, discount) NULLS NOT DISTINCT", "ON ORDER_LINES(ORDER_ID, DISCOUNT)")),
    ("unique index of columns that all allow NULL", "CREATE UNIQUE INDEX i ON t_kv (n DESC)",
     pg_ora("(n DESC NULLS LAST) NULLS NOT DISTINCT", "ON T_KV(N DESC, 0)")),
    ("unique index of one column that allows NULL", "CREATE UNIQUE INDEX i ON t_kv (n)",
     pg_ora("t_kv(n) NULLS NOT DISTINCT", "ON T_KV(N, 0)")),
    ("unique index of a text that allows NULL", "CREATE UNIQUE INDEX i ON customers (email)",
     pg_ora("NULLS NOT DISTINCT", "'NLS_SORT=UCA0700_DUCET_CI_VN'), 0)")),
    ("index that is not unique", "CREATE INDEX i ON t_kv (n)", pg_ora([no("DISTINCT")], "ON T_KV(N)")),
    ("storage of a key and a table", "CREATE TABLE t (id int NOT NULL, a int NOT NULL, CONSTRAINT p PRIMARY KEY "
     "CLUSTERED (id ASC) WITH (PAD_INDEX = OFF, IGNORE_DUP_KEY = OFF, ALLOW_ROW_LOCKS = ON) ON [PRIMARY], "
     "CONSTRAINT u UNIQUE NONCLUSTERED (a ASC) ON [PRIMARY]) ON [PRIMARY] TEXTIMAGE_ON [PRIMARY]",
     both(["PRIMARY KEY (id), CONSTRAINT u UNIQUE ( a ) )", no("WITH"), no(" ON ")])),
    ("storage of an index", "CREATE INDEX i ON t_kv (n) WITH (FILLFACTOR = 80, ONLINE = OFF) ON [PRIMARY]",
     pg_ora([no("FILLFACTOR"), no("PRIMARY")], [no("FILLFACTOR"), no("PRIMARY")])),
    ("storage options with a group", "CREATE INDEX i ON t_kv (n) WITH (ONLINE = ON (WAIT_AT_LOW_PRIORITY (MAX_DURATION "
     "= 1 MINUTES, ABORT_AFTER_WAIT = SELF)), DATA_COMPRESSION = PAGE ON PARTITIONS (1, 3 TO 5), fillfactor = 100, "
     "MAXDOP = 0)", pg_ora([no("ONLINE"), no("PAGE")], [no("ONLINE"), no("PAGE")])),
    ("an option list that is not closed", "CREATE INDEX i ON t_kv (n) WITH (FILLFACTOR = 80; DROP TABLE t_kv;",
     both(refused("R49"))),
    ("a table option list that is not closed", "CREATE TABLE t (n int) WITH (DATA_COMPRESSION = PAGE; DROP TABLE t_kv;",
     both(refused("R49"))),
    ("an option group that is not closed", "CREATE INDEX i ON t_kv (n) ON [PRIMARY] WITH (ONLINE = ON ()",
     both(refused("R49"))),
    ("a comma after the last option", "CREATE TABLE t (n int NOT NULL) WITH (DATA_COMPRESSION = PAGE,)",
     both(refused("R49", "a value is missing next to the comma"))),
    ("a comma after the last option of a key", "CREATE TABLE t (n int NOT NULL, PRIMARY KEY (n) WITH (PAD_INDEX = "
     "ON,))", both(refused("R49", "a value is missing next to the comma"))),
    ("a comma after the last partition", "CREATE TABLE t (n int NOT NULL) WITH (DATA_COMPRESSION = PAGE ON PARTITIONS "
     "(1, 2,))", both(refused("R49", "a value is missing next to the comma"))),
    ("a comma after the last column beside an option", "CREATE TABLE t (n int NOT NULL,) WITH (DATA_COMPRESSION = "
     "PAGE)", both([no("WITH"), no(", )")])),
    ("another filegroup", "CREATE TABLE t (id int NOT NULL) ON FG2", both(refused("R25", "partition scheme FG2"))),
    ("IGNORE_DUP_KEY", "CREATE TABLE t (id int NOT NULL, PRIMARY KEY (id) WITH (IGNORE_DUP_KEY = ON))",
     both(refused("R25", "IGNORE_DUP_KEY"))),
]


@table(DDL)
def test_ddl(sql, expected, target):
    check(sql, target, expected)


@pytest.mark.parametrize("option", [
    "FILLFACTOR = 150", "FILLFACTOR = 0", "FILLFACTOR = ABC", "FILLFACTOR", "FILLFACTOR = %s" % ("9" * 5000),
    "PAD_INDEX = MAYBE", "PAD_INDEX = 'ON'", "FILLFACTOR = 80 PAD_INDEX = ON", "IGNORE_DUP_KEY = OFF garbage here",
    "MAXDOP = -4", "ONLINE = ON garbage", "DATA_COMPRESSION = SQUEEZE", "DATA_COMPRESSION = PAGE ON PARTITIONS",
    "PAD_INDEX = ON, SORT_IN_TEMPDB = 1"])
def test_a_storage_option_with_a_value_that_sql_server_rejects(option):
    for sql in ("CREATE INDEX i ON t_kv (n) WITH (%s)", "CREATE TABLE t (n int NOT NULL, PRIMARY KEY (n) WITH (%s))"):
        check(sql % option, "postgres", refused("R25", "SQL Server does not take this value"))


@pytest.mark.parametrize("sql, warned", [
    ("CREATE TABLE t (n int, c AS (n + 1) PERSISTED UNIQUE)", True),
    ("CREATE TABLE t (n int, c AS (n + 1) PERSISTED NOT NULL UNIQUE)", False),
    ("CREATE TABLE t (id int IDENTITY UNIQUE)", False),
    ("CREATE TABLE t (a int NULL UNIQUE)", True),
    ("CREATE TABLE t (a int NOT NULL UNIQUE)", False),
    ("CREATE UNIQUE INDEX i ON customers (email)", False),
    ("CREATE UNIQUE INDEX i ON order_lines (order_id, discount)", False),
])
def test_unique_key_of_nulls_has_a_warning_on_oracle(sql, warned):
    assert ("W32" in [note.code for note in run(sql, "oracle").warnings]) == warned
    assert "W32" not in [note.code for note in run(sql, "postgres").warnings]


@pytest.mark.parametrize("columns, warned", [(31, False), (32, True)])
def test_a_unique_index_of_the_most_columns_that_oracle_takes(columns, warned):
    names = ["c%d" % (number + 1) for number in range(columns)]
    found = translate("CREATE UNIQUE INDEX i ON wide (%s)" % ", ".join(names), "oracle",
                      schema=int_tables("oracle", wide=names), mode="write")
    assert flat(found.sql).endswith("C%d)" % columns if warned else "C%d, 0)" % columns)
    assert ("W32" in [note.code for note in found.warnings]) == warned


def test_position_of_a_refused_storage_clause():
    with pytest.raises(Refused) as info:
        run("CREATE TABLE t (\n  id int NOT NULL,\n  PRIMARY KEY (id) ON FG2)", "postgres")
    assert (info.value.line, info.value.column) == (3, 23)
