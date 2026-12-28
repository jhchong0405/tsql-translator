import re

BLANK_ROWS = "(1, NULL, NULL, NULL)", "(2, '   ', '    ', N'   ')", "(3, 'x', 'x', N'x')", "(4, ' x', ' x', N' x')"
BLANK_INSERTS = ["INSERT INTO blank_vals (id, s, c, n) VALUES %s" % row for row in BLANK_ROWS]
NUM_ROWS = "(1, 12.5, 3)", "(2, 0.125, 7)", "(3, -2.75, 1)", "(4, NULL, NULL)", "(5, 1234.5625, 2)"
NUM_INSERTS = ["INSERT INTO num_vals (id, amt, qty) VALUES %s" % row for row in NUM_ROWS]
QUERY_EXTRAS = {
    "mssql": ["CREATE VIEW v_paid AS SELECT order_id, customer_id, total_amount FROM orders WHERE status = 'PAID'",
              "CREATE TABLE blank_vals (id int NOT NULL PRIMARY KEY, s varchar(10) NULL, c char(4) NULL, "
              "n nvarchar(10) NULL)"] + BLANK_INSERTS
    + ["CREATE TABLE num_vals (id int NOT NULL PRIMARY KEY, amt float NULL, qty float NULL)"] + NUM_INSERTS,
    "postgres": ["CREATE VIEW v_paid AS SELECT order_id, customer_id, total_amount FROM orders WHERE status = 'PAID'",
                 "CREATE TABLE blank_vals (id integer NOT NULL PRIMARY KEY, s varchar(10) NULL, c char(4) NULL, "
                 "n varchar(10) NULL)"] + [i.replace("N'", "'") for i in BLANK_INSERTS]
    + ["CREATE TABLE num_vals (id integer NOT NULL PRIMARY KEY, amt numeric NULL, qty numeric NULL)"] + NUM_INSERTS,
    "oracle": ["CREATE VIEW v_paid AS SELECT order_id, customer_id, total_amount FROM orders WHERE status = 'PAID'",
               "CREATE TABLE blank_vals (id NUMBER(10) NOT NULL PRIMARY KEY, s VARCHAR2(10 CHAR), c CHAR(4 CHAR), "
               "n NVARCHAR2(10))"] + BLANK_INSERTS
    + ["CREATE TABLE num_vals (id NUMBER(10) NOT NULL PRIMARY KEY, amt NUMBER, qty NUMBER)"] + NUM_INSERTS,
}
_PG_STAMPS = [(1, "a", "2024-05-01 10:23:45.123456"), (2, "b", "2024-05-01 10:23:45.996666"),
              (3, "c", "2024-05-01 10:23:45.996667"), (4, "d", "2024-05-01 10:23:45.997"),
              (5, "e", "1999-12-31 23:59:59.999999"), (6, "f", "2024-05-01 10:23:45"), (7, "g", None),
              (8, "h", "2024-05-01 10:23:44.5"), (9, "i", "1999-06-30 08:00:00.5")]


def _pg_stamp_rows(literal):
    return ["INSERT INTO pg_stamps (id, s, write_date) VALUES (%d, '%s', %s)" % (i, s, literal(v) if v else "NULL")
            for i, s, v in _PG_STAMPS]


_PG_MOMENTS = [(1, "a", "2024-03-02 10:00:00"), (2, "b", "2024-02-03 10:00:00"), (3, "c", "2024-02-29 13:45:10"),
               (4, "d", "2024-12-31 00:00:00"), (5, "e", "2024-01-12 08:30:00"), (6, "f", "2024-02-28 23:59:59"),
               (7, "g", None), (8, "h", "2024-03-02 00:00:00"), (9, "i", "2024-02-03 00:00:00")]


def _pg_moment_rows(literal):
    return ["INSERT INTO pg_moments (id, s, dtm, t3) VALUES (%d, '%s', %s, %s)"
            % (i, s, literal(v) if v else "NULL", literal(v) if v else "NULL") for i, s, v in _PG_MOMENTS]


DATES_EXTRAS = {
    "mssql": ["CREATE TABLE pg_stamps (id int PRIMARY KEY, s varchar(10) NULL, write_date datetime2(6) NULL)"]
    + _pg_stamp_rows(lambda v: "'%s'" % v)
    + ["CREATE TABLE pg_moments (id int PRIMARY KEY, s varchar(10) NULL, dtm datetime NULL, t3 datetime NULL)"]
    + _pg_moment_rows(lambda v: "'%s'" % v),
    "postgres": ["CREATE TABLE pg_stamps (id integer PRIMARY KEY, s varchar(10) NULL, write_date timestamp NULL)"]
    + _pg_stamp_rows(lambda v: "TIMESTAMP '%s'" % v)
    + ["CREATE TABLE pg_moments (id integer PRIMARY KEY, s varchar(10) NULL, dtm timestamp NULL, t3 timestamp(3) "
       "NULL)"] + _pg_moment_rows(lambda v: "TIMESTAMP '%s'" % v),
    "oracle": ["CREATE TABLE pg_stamps (id NUMBER(10) PRIMARY KEY, s VARCHAR2(10 CHAR) NULL, write_date TIMESTAMP(6) "
               "NULL)"] + _pg_stamp_rows(lambda v: "TIMESTAMP '%s'" % v)
    + ["CREATE TABLE pg_moments (id NUMBER(10) PRIMARY KEY, s VARCHAR2(10 CHAR) NULL, dtm DATE NULL, t3 DATE NULL)"]
    + _pg_moment_rows(lambda v: "TO_DATE('%s', 'YYYY-MM-DD HH24:MI:SS')" % v),
}
ORDER_NOTES_EXTRAS = {
    "mssql": [
        '-- order_notes: foreign keys, a UNIQUE and a CHECK constraint for the '
        'INFORMATION_SCHEMA\n-- constraint views; on Oracle the materialized view MV_NOTES and the '
        'trigger ORDER_NOTES share a table name (OBJECT_ID).\nCREATE TABLE order_notes (note_id int NOT '
        'NULL, order_id int NOT NULL, line_no int NULL, customer_id int NULL, note varchar(40) NULL, '
        'CONSTRAINT pk_order_notes PRIMARY KEY (note_id), CONSTRAINT uq_order_notes UNIQUE (order_id, '
        'note_id), CONSTRAINT fk_order_notes_line FOREIGN KEY (order_id, line_no) REFERENCES order_lines '
        '(order_id, line_no), CONSTRAINT fk_order_notes_customer FOREIGN KEY (customer_id) REFERENCES '
        "customers (customer_id) ON DELETE SET NULL, CONSTRAINT ck_order_notes_note CHECK (note <> 'x'))",
        'CREATE TABLE mv_notes (note_id int NOT NULL, note varchar(40) NULL)',
    ],
    "postgres": [
        '-- order_notes: foreign keys, a UNIQUE and a CHECK constraint for the '
        'INFORMATION_SCHEMA\n-- constraint views; on Oracle the materialized view MV_NOTES and the '
        'trigger ORDER_NOTES share a table name (OBJECT_ID).\nCREATE TABLE order_notes (note_id integer '
        'NOT NULL, order_id integer NOT NULL, line_no integer NULL, customer_id integer NULL, note '
        'varchar(40) NULL, CONSTRAINT pk_order_notes PRIMARY KEY (note_id), CONSTRAINT uq_order_notes '
        'UNIQUE (order_id, note_id), CONSTRAINT fk_order_notes_line FOREIGN KEY (order_id, line_no) '
        'REFERENCES order_lines (order_id, line_no), CONSTRAINT fk_order_notes_customer FOREIGN KEY '
        '(customer_id) REFERENCES customers (customer_id) ON DELETE SET NULL, CONSTRAINT '
        "ck_order_notes_note CHECK (note <> 'x'))",
        'CREATE TABLE mv_notes (note_id integer NOT NULL, note varchar(40) NULL)',
    ],
    "oracle": [
        '-- order_notes: foreign keys, a UNIQUE and a CHECK constraint for the '
        'INFORMATION_SCHEMA\n-- constraint views; on Oracle the materialized view MV_NOTES and the '
        'trigger ORDER_NOTES share a table name (OBJECT_ID).\nCREATE TABLE order_notes (note_id '
        'NUMBER(10) NOT NULL, order_id NUMBER(10) NOT NULL, line_no NUMBER(10) NULL, customer_id '
        'NUMBER(10) NULL, note VARCHAR2(40 CHAR) NULL, CONSTRAINT pk_order_notes PRIMARY KEY (note_id), '
        'CONSTRAINT uq_order_notes UNIQUE (order_id, note_id), CONSTRAINT fk_order_notes_line FOREIGN '
        'KEY (order_id, line_no) REFERENCES order_lines (order_id, line_no), CONSTRAINT '
        'fk_order_notes_customer FOREIGN KEY (customer_id) REFERENCES customers (customer_id) ON DELETE '
        "SET NULL, CONSTRAINT ck_order_notes_note CHECK (note <> 'x'))",
        'CREATE MATERIALIZED VIEW mv_notes AS SELECT note_id, note FROM order_notes',
        'CREATE TRIGGER order_notes BEFORE INSERT ON order_notes FOR EACH ROW BEGIN NULL; END;',
    ],
}
_W_MATRIX_COLUMNS = [
    ("t_vc5", "varchar(5)", "varchar(5)", "VARCHAR2(5 CHAR)"),
    ("t_vc40", "varchar(40)", "varchar(40)", "VARCHAR2(40 CHAR)"),
    ("t_nvc5", "nvarchar(5)", "varchar(5)", "VARCHAR2(5 CHAR)"),
    ("t_nvc40", "nvarchar(40)", "varchar(40)", "VARCHAR2(40 CHAR)"),
    ("t_ch10", "char(10)", "char(10)", "CHAR(10 CHAR)"), ("t_int", "int", "integer", "NUMBER(10)"),
    ("t_si", "smallint", "smallint", "NUMBER(5)"), ("t_ti", "tinyint", "smallint", "NUMBER(3)"),
    ("t_bi", "bigint", "bigint", "NUMBER(19)"), ("t_dec", "decimal(10,3)", "numeric(10,3)", "NUMBER(10,3)"),
    ("t_mon", "money", "numeric(19,4)", "NUMBER(19,4)"), ("t_flt", "float", "double precision", "BINARY_DOUBLE"),
    ("t_bit", "bit", "boolean", "NUMBER(1)"), ("t_date", "date", "date", "DATE"),
    ("t_dtm", "datetime", "timestamp(3)", "DATE"), ("t_dt2", "datetime2(6)", "timestamp(6)", "TIMESTAMP(6)"),
    ("t_uid", "uniqueidentifier", "uuid", "VARCHAR2(36)"),
    ("s_int", "int", "integer", "NUMBER(10)"), ("s_dec", "decimal(7,2)", "numeric(7,2)", "NUMBER(7,2)"),
    ("s_mon", "money", "numeric(19,4)", "NUMBER(19,4)"), ("s_flt", "float", "double precision", "BINARY_DOUBLE"),
    ("s_bit", "bit", "boolean", "NUMBER(1)"), ("s_date", "date", "date", "DATE"),
    ("s_dtm", "datetime", "timestamp(3)", "DATE"), ("s_dt2", "datetime2(6)", "timestamp(6)", "TIMESTAMP(6)"),
    ("s_uid", "uniqueidentifier", "uuid", "VARCHAR2(36)"), ("s_vc", "varchar(40)", "varchar(40)", "VARCHAR2(40 CHAR)"),
    ("s_si", "smallint", "smallint", "NUMBER(5)"), ("s_ti", "tinyint", "smallint", "NUMBER(3)"),
    ("s_bi", "bigint", "bigint", "NUMBER(19)"),
]
_W_MATRIX_ROW = {
    "mssql": ("1, 42, 12.50, 1234.5678, 1.5, 1, '2024-02-29', '2024-02-29 13:45:10', '2024-02-29 13:45:10.123456', "
              "'6F9619FF-8B86-D011-B42D-00C04FC964FF', '17', 256, 200, 3000000000"),
    "postgres": ("1, 42, 12.50, 1234.5678, 1.5, true, DATE '2024-02-29', TIMESTAMP '2024-02-29 13:45:10', "
                 "TIMESTAMP '2024-02-29 13:45:10.123456', '6f9619ff-8b86-d011-b42d-00c04fc964ff', '17', 256, 200, "
                 "3000000000"),
    "oracle": ("1, 42, 12.50, 1234.5678, 1.5, 1, DATE '2024-02-29', TIMESTAMP '2024-02-29 13:45:10', "
               "TIMESTAMP '2024-02-29 13:45:10.123456', '6F9619FF-8B86-D011-B42D-00C04FC964FF', '17', 256, 200, "
               "3000000000"),
}
_W_MATRIX_ROWS = ["INSERT INTO w_matrix (id, s_int, s_dec) VALUES (2, 9, 9.00)",
                  "INSERT INTO w_matrix (id, s_int, s_dec) VALUES (3, 10, 10.00)"]


def _w_matrix(engine):
    """The w_matrix block of the write matrix: a target column of each type (t_*) and a source column of each type
    (s_*, row 1; rows 2 and 3 for an order). ``w_bag`` has the target columns and no key (a UNION, INTERSECT, EXCEPT
    or DISTINCT shows its row count there), ``w_key`` one int column (the * of a catalogue table)."""
    index = {"mssql": 1, "postgres": 2, "oracle": 3}[engine]
    key = {"mssql": "int", "postgres": "integer", "oracle": "NUMBER(10)"}[engine]
    columns = ", ".join("%s %s NULL" % (c[0], c[index]) for c in _W_MATRIX_COLUMNS)
    bag = ", ".join("%s %s NULL" % (c[0], c[index]) for c in _W_MATRIX_COLUMNS if c[0].startswith("t_"))
    sources = ", ".join(["id"] + [c[0] for c in _W_MATRIX_COLUMNS if c[0].startswith("s_")])
    return ["CREATE TABLE w_matrix (id %s NOT NULL PRIMARY KEY, %s)" % (key, columns),
            "INSERT INTO w_matrix (%s) VALUES (%s)" % (sources, _W_MATRIX_ROW[engine])] + _W_MATRIX_ROWS + [
        "CREATE TABLE w_bag (%s)" % bag, "CREATE TABLE w_key (id %s NOT NULL)" % key,
        "INSERT INTO w_key (id) VALUES (9)"]


W_EDGE_COLUMNS = [
    ("ti", "e_ti", "tinyint", "smallint", "NUMBER(3)", "num"),
    ("si", "e_si", "smallint", "smallint", "NUMBER(5)", "num"),
    ("int", "e_int", "int", "integer", "NUMBER(10)", "num"),
    ("bi", "e_bi", "bigint", "bigint", "NUMBER(19)", "num"),
    ("dec", "e_dec", "decimal(7,2)", "numeric(7,2)", "NUMBER(7,2)", "num"),
    ("d38", "e_d38", "decimal(38,4)", "numeric(38,4)", "NUMBER(38,4)", "num"),
    ("mon", "e_mon", "money", "numeric(19,4)", "NUMBER(19,4)", "num"),
    ("smon", "e_smon", "smallmoney", "numeric(10,4)", "NUMBER(10,4)", "num"),
    ("flt", "e_flt", "float", "double precision", "BINARY_DOUBLE", "double"),
    ("real", "e_real", "float(24)", "real", "BINARY_FLOAT", "single"),
    ("bit", "e_bit", "bit", "boolean", "NUMBER(1)", "bit"),
    ("date", "e_date", "date", "date", "DATE", "date"),
    ("dtm", "e_dtm", "datetime", "timestamp(3)", "DATE", "ts"),
    ("sdt", "e_sdt", "smalldatetime", "timestamp(0)", "DATE", "ts"),
    ("dt2", "e_dt2", "datetime2(6)", "timestamp(6)", "TIMESTAMP(6)", "ts"),
    ("uid", "e_uid", "uniqueidentifier", "uuid", "VARCHAR2(36)", "uid"),
    ("vc", "e_vc", "varchar(40)", "varchar(40)", "VARCHAR2(40 CHAR)", "text"),
    ("nvc", "e_nvc", "nvarchar(40)", "varchar(40)", "VARCHAR2(40 CHAR)", "text"),
    ("ch", "e_ch", "char(10)", "char(10)", "CHAR(10 CHAR)", "text"),
]
_EDGE_UID = "6F9619FF-8B86-D011-B42D-00C04FC964FF"
_EDGE_TEXTS = [
    ("v1", "17"), ("v2", "42"), ("zero", "0"), ("one", "1"), ("two", "2"), ("neg", "-1"), ("n255", "255"),
    ("n256", "256"), ("n300", "300"), ("n40000", "40000"), ("n3e9", "3000000000"), ("bi_over", "9223372036854775808"),
    ("smon_over", "300000"), ("mon_over", "950000000000000"), ("nan", "NaN"), ("inf", "Infinity"), ("ninf", "-inf"),
    ("exp", "1e5"), ("expp", "1E+05"), ("pad", " 12 "), ("comma", "1,000"), ("dollar", "$5"), ("dollar_dec", "$1.50"),
    ("hex", "0x10"), ("under", "1_000"), ("dec", "12.345"), ("r1005", "1.005"), ("half", "2.5"), ("neghalf", "-2.5"),
    ("plus", "+7"), ("lead0", "007"), ("dot", ".5"), ("tdot", "5."), ("blank", "   "), ("alpha", "abc"),
    ("true", "true"), ("uid", _EDGE_UID), ("uid_lower", _EDGE_UID.lower()), ("uid32", _EDGE_UID.replace("-", "")),
    ("uid_brace", "{%s}" % _EDGE_UID), ("uid_long", _EDGE_UID + "xyz"), ("uid_pad", " %s " % _EDGE_UID),
    ("date", "2024-02-29"), ("dtm", "2024-02-29 13:45:10.999"), ("dt7", "2024-02-29 13:45:10.1234567"),
    ("dmy", "29/02/2024"), ("ymd", "20240229"), ("time", "13:45:10"), ("dto", "2024-02-29 13:45:10 +08:00"),
]
W_EDGE_ROWS = [
    ("ti", "v1", "17"), ("ti", "v2", "200"), ("ti", "zero", "0"), ("ti", "max", "255"),
    ("si", "v1", "17"), ("si", "v2", "300"), ("si", "neg", "-1"), ("si", "n256", "256"), ("si", "max", "32767"),
    ("si", "min", "-32768"),
    ("int", "v1", "17"), ("int", "v2", "42"), ("int", "zero", "0"), ("int", "two", "2"), ("int", "neg", "-1"),
    ("int", "n256", "256"), ("int", "n40000", "40000"), ("int", "smon_over", "300000"), ("int", "max", "2147483647"),
    ("int", "min", "-2147483648"),
    ("bi", "v1", "17"), ("bi", "v2", "3000000000"), ("bi", "int_over", "2147483648"),
    ("bi", "mon_over", "950000000000000"), ("bi", "max", "9223372036854775807"), ("bi", "min", "-9223372036854775808"),
    ("dec", "v1", "12.50"), ("dec", "v2", "9.00"), ("dec", "half", "2.50"), ("dec", "neghalf", "-2.50"),
    ("dec", "frac", "0.05"), ("dec", "d255_5", "255.50"), ("dec", "max", "99999.99"), ("dec", "neg", "-1.00"),
    ("d38", "v1", "12.5000"), ("d38", "v2", "9.0000"), ("d38", "r1005", "1.0050"), ("d38", "r1004", "1.0049"),
    ("d38", "negr", "-1.0050"), ("d38", "mon_max", "922337203685477.5807"), ("d38", "mon_over", "922337203685477.5808"),
    ("d38", "big", "99999999999999999999.9999"),
    ("mon", "v1", "1234.5678"), ("mon", "v2", "9.0000"), ("mon", "half", "2.5000"), ("mon", "frac", "0.0050"),
    ("mon", "ti_over", "256.0000"), ("mon", "smon_max", "214748.3647"), ("mon", "smon_over", "214748.3648"),
    ("mon", "max", "922337203685477.5807"), ("mon", "min", "-922337203685477.5808"),
    ("smon", "v1", "1234.5678"), ("smon", "v2", "9.0000"), ("smon", "half", "2.5000"), ("smon", "frac", "0.0050"),
    ("smon", "max", "214748.3647"), ("smon", "min", "-214748.3648"),
    ("flt", "v1", "1.5"), ("flt", "v2", "0.1"), ("flt", "half", "2.5"), ("flt", "f10005", "1.0005"),
    ("flt", "f255_5", "255.5"), ("flt", "neg", "-1.5"), ("flt", "e15", "1E15"), ("flt", "big", "1E308"),
    ("flt", "tiny", "1E-300"),
    ("real", "v1", "1.5"), ("real", "v2", "0.1"), ("real", "half", "2.5"), ("real", "big", "3.4E38"),
    ("bit", "v1", "1"), ("bit", "v2", "0"),
    ("date", "v1", "2024-02-29"), ("date", "v2", "2024-02-01"), ("date", "min", "0001-01-01"),
    ("date", "max", "9999-12-31"), ("date", "d1752", "1752-12-31"), ("date", "d1900", "1900-01-01"),
    ("date", "d2079", "2079-06-07"),
    ("dtm", "v1", "2024-02-29 13:45:10"), ("dtm", "v2", "2024-02-01 04:05:06"), ("dtm", "min", "1753-01-01 00:00:00"),
    ("dtm", "max", "9999-12-31 23:59:59"), ("dtm", "s29", "2024-02-29 13:45:29"), ("dtm", "s30", "2024-02-29 13:45:30"),
    ("dtm", "sdt_max", "2079-06-06 23:59:29"), ("dtm", "sdt_over", "2079-06-06 23:59:30"),
    ("dtm", "sdt_under", "1899-12-31 23:59:59"),
    ("sdt", "v1", "2024-02-29 13:45:00"), ("sdt", "v2", "2024-02-01 04:05:00"), ("sdt", "min", "1900-01-01 00:00:00"),
    ("sdt", "max", "2079-06-06 23:59:00"),
    ("dt2", "v1", "2024-02-29 13:45:10.123456"), ("dt2", "v2", "2024-02-01 04:05:06.500000"),
    ("dt2", "s29", "2024-02-29 13:45:29.999999"), ("dt2", "min", "0001-01-01 00:00:00.000000"),
    ("dt2", "max", "9999-12-31 23:59:59.999999"), ("dt2", "d1752", "1752-12-31 23:59:59.999999"),
    ("dt2", "day_carry", "2024-02-29 23:59:59.999999"), ("dt2", "f9995", "2024-02-29 13:45:10.999500"),
    ("dt2", "f1235", "2024-02-29 13:45:10.123500"),
    ("uid", "v1", _EDGE_UID), ("uid", "v2", "0E984725-C51C-4BF4-9960-E1C80E27ABA0"),
] + [("vc", tag, text) for tag, text in _EDGE_TEXTS] + [
    ("nvc", "v1", "17"), ("nvc", "v2", "42"), ("nvc", "alpha", "abc"), ("nvc", "nan", "NaN"), ("nvc", "exp", "1e5"),
    ("nvc", "pad", " 12 "), ("nvc", "n256", "256"), ("nvc", "uid32", _EDGE_UID.replace("-", "")),
    ("nvc", "dmy", "29/02/2024"),
    ("ch", "v1", "17"), ("ch", "v2", "42"), ("ch", "alpha", "abc"), ("ch", "pad", " 12"), ("ch", "nan", "NaN"),
    ("ch", "n256", "256"), ("ch", "neg", "-1"), ("ch", "date", "2024-02-29"),
    ("si", "vol2", "42"), ("bi", "vol2", "42"),
]
W_EDGE_COLUMN = {row[0]: row for row in W_EDGE_COLUMNS}
W_EDGE_ID = {(key, tag): n for n, (key, tag, _) in enumerate(W_EDGE_ROWS, 1)}
_PG_NAMES = [(1, "ab", "Abc"), (2, "AB", "ABC"), (3, "ab ", "abc "), (4, "cd", "apple"), (5, "CD", "Banana"),
             (6, "ef", "cherry")]


def edge_literal(key, value, engine):
    """The literal of the w_edge value ``value`` of the column ``key`` on ``engine``."""
    kind = W_EDGE_COLUMN[key][5]
    if kind == "num":
        return value
    if kind in ("double", "single"):
        if engine == "oracle":
            return "%s('%s')" % ("TO_BINARY_DOUBLE" if kind == "double" else "TO_BINARY_FLOAT", value)
        return value
    if kind == "bit":
        return ("true" if value == "1" else "false") if engine == "postgres" else value
    if kind in ("date", "ts"):
        if engine == "mssql":
            return "'%s'" % value
        return "%s '%s'" % ("DATE" if kind == "date" else "TIMESTAMP", value)
    if kind == "uid":
        return "'%s'" % (value.lower() if engine == "postgres" else value)
    return "'%s'" % value.replace("'", "''")


def _w_edge(engine):
    """The edge-value fixture of ``tools/tsql_read_cast_matrix.py`` and of the edge sources of
    ``tools/tsql_write_matrix.py``. ``w_edge`` has one source column per T-SQL type (W_EDGE_COLUMNS: key, column,
    SQL Server, PostgreSQL and Oracle type, literal kind) and one row per edge value of a type (W_EDGE_ROWS: column
    key, tag, the SQL Server literal text of the value; ids from 1 in list order, W_EDGE_ID; the other columns of the
    row are NULL), so that a cell reads exactly one value and SQL Server stops at its error. The values are the range
    ends, the rounding edges and the text grammars (_EDGE_TEXTS: numbers, uniqueidentifiers and dates) of each type,
    the same value on the three engines (an Oracle datetime is DATE, so the datetime rows have whole seconds; no text
    is '', which Oracle stores as NULL; a SQL Server real is float(24), the type text that the catalogue keeps). The
    tags v1 and v2 are two ordinary values of every type: the shapes of the read-CAST matrix read v1, and a random
    choice between v1 and v2 is the volatile source. ``w_pg`` (and ``w_rpbag``, no key) has an Odoo translated name:
    jsonb on PostgreSQL (a translated field in its catalogue), text on SQL Server and Oracle, with names that differ
    in case and trailing blanks only and names whose binary and case-insensitive orders differ."""
    index = {"mssql": 2, "postgres": 3, "oracle": 4}[engine]
    key = {"mssql": "int", "postgres": "integer", "oracle": "NUMBER(10)"}[engine]
    columns = ", ".join("%s %s NULL" % (c[1], c[index]) for c in W_EDGE_COLUMNS)
    out = ["CREATE TABLE w_edge (id %s NOT NULL PRIMARY KEY, %s)" % (key, columns)]
    for n, (column, _, value) in enumerate(W_EDGE_ROWS, 1):
        out.append("INSERT INTO w_edge (id, %s) VALUES (%d, %s)" % (W_EDGE_COLUMN[column][1], n,
                                                                  edge_literal(column, value, engine)))
    text = {"mssql": "varchar(10)", "postgres": "varchar(10)", "oracle": "VARCHAR2(10 CHAR)"}[engine]
    name = {"mssql": "nvarchar(40)", "postgres": "jsonb", "oracle": "VARCHAR2(40 CHAR)"}[engine]
    out.append("CREATE TABLE w_pg (id %s NOT NULL PRIMARY KEY, code %s NULL, name %s NULL)" % (key, text, name))
    for n, code, label in _PG_NAMES:
        value = "'{\"en_US\": \"%s\"}'" % label if engine == "postgres" else "'%s'" % label
        out.append("INSERT INTO w_pg (id, code, name) VALUES (%d, '%s', %s)" % (n, code, value))
    out.append("CREATE TABLE w_rpbag (code %s NULL, name %s NULL)" % (text, name))
    return out


DML_EXTRAS = {
    "mssql": [
        'CREATE TABLE loc_part (id int NOT NULL PRIMARY KEY, grp int NOT NULL, qty int NULL)',
        'INSERT INTO loc_part VALUES (1,1,10),(2,1,20),(101,2,30),(102,2,40)',
    ] + _w_matrix("mssql") + _w_edge("mssql"),
    "postgres": [
        'CREATE TABLE loc_part (id integer NOT NULL PRIMARY KEY, grp integer NOT NULL, qty integer) '
        'PARTITION BY RANGE (id)',
        'CREATE TABLE loc_part_a PARTITION OF loc_part FOR VALUES FROM (MINVALUE) TO (100)',
        'CREATE TABLE loc_part_b PARTITION OF loc_part FOR VALUES FROM (100) TO (MAXVALUE)',
        'INSERT INTO loc_part VALUES (1,1,10),(2,1,20),(101,2,30),(102,2,40)',
    ] + _w_matrix("postgres") + _w_edge("postgres"),
    "oracle": [
        'CREATE TABLE loc_part (id NUMBER(10) NOT NULL PRIMARY KEY, grp NUMBER(10) NOT NULL, qty '
        'NUMBER(10))',
        'INSERT INTO loc_part (id, grp, qty) VALUES (1,1,10)',
        'INSERT INTO loc_part (id, grp, qty) VALUES (2,1,20)',
        'INSERT INTO loc_part (id, grp, qty) VALUES (101,2,30)',
        'INSERT INTO loc_part (id, grp, qty) VALUES (102,2,40)',
    ] + _w_matrix("oracle") + _w_edge("oracle"),
}


def extras_text(category, engine, statements):
    """The text of ``tsql_fixture/extras/<category>.<engine>.sql``: one statement per block, each ended by '/'."""
    out = ["-- %s extras for %s (generated by tools/tsql_corpus_from_probe.py from the probe set-up scripts).\n-- One "
           "statement per block; blocks end with a line holding only '/'.\n" % (category, engine)]
    for statement in statements:
        text = statement.rstrip()
        if not re.search(r"\bEND;$", text, re.I):
            text = text.rstrip(";")
        out.append(text + "\n/\n")
    return "".join(out)
