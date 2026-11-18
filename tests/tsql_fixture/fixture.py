"""probe_fixture: one logical data set, written as DDL + INSERT text for SQL Server, PostgreSQL and Oracle.

SQL Server types are the reference. Each column carries its type on the three engines and a "kind" that
selects the literal format. Values are Python values; the same rows go to every engine.
"""
import datetime as _dt
from decimal import Decimal as D

T = _dt.datetime
DT = _dt.date

# kind: int | dec | str | nstr | bit | dt (datetime, ms) | dt2 (datetime2(6)) | date | uuid | text (nvarchar(max)) | float
TABLES = [
    {
        "name": "customers",
        "pk": ["customer_id"],
        "columns": [
            ("customer_id", "int", "integer", "NUMBER(10)", "int", False),
            ("code", "varchar(20)", "varchar(20)", "VARCHAR2(20 CHAR)", "str", False),
            ("name", "nvarchar(100)", "varchar(100)", "VARCHAR2(100 CHAR)", "nstr", True),
            ("city", "varchar(50)", "varchar(50)", "VARCHAR2(50 CHAR)", "str", True),
            ("state", "varchar(30)", "varchar(30)", "VARCHAR2(30 CHAR)", "str", True),
            ("email", "varchar(100)", "varchar(100)", "VARCHAR2(100 CHAR)", "str", True),
            ("credit_limit", "money", "numeric(19,4)", "NUMBER(19,4)", "dec", True),
            ("is_active", "bit", "boolean", "NUMBER(1)", "bit", False),
            ("created_at", "datetime", "timestamp(3)", "DATE", "dt", True),
            ("customer_guid", "uniqueidentifier", "uuid", "VARCHAR2(36)", "uuid", True),
            ("note", "nvarchar(200)", "varchar(200)", "VARCHAR2(200 CHAR)", "nstr", True),
        ],
    },
    {
        "name": "products",
        "pk": ["product_id"],
        "columns": [
            ("product_id", "int", "integer", "NUMBER(10)", "int", False),
            ("parent_id", "int", "integer", "NUMBER(10)", "int", True),
            ("sku", "varchar(30)", "varchar(30)", "VARCHAR2(30 CHAR)", "str", False),
            ("name", "nvarchar(100)", "varchar(100)", "VARCHAR2(100 CHAR)", "nstr", False),
            ("unit_price", "decimal(12,2)", "numeric(12,2)", "NUMBER(12,2)", "dec", True),
            ("weight_kg", "decimal(10,3)", "numeric(10,3)", "NUMBER(10,3)", "dec", True),
            ("qty_on_hand", "int", "integer", "NUMBER(10)", "int", True),
            ("rating", "float", "double precision", "BINARY_DOUBLE", "float", True),
            ("is_active", "bit", "boolean", "NUMBER(1)", "bit", False),
            ("launched_on", "date", "date", "DATE", "date", True),
        ],
    },
    {
        "name": "orders",
        "pk": ["order_id"],
        "columns": [
            ("order_id", "int", "integer", "NUMBER(10)", "int", False),
            ("customer_id", "int", "integer", "NUMBER(10)", "int", True),
            ("order_no", "varchar(20)", "varchar(20)", "VARCHAR2(20 CHAR)", "str", False),
            ("status", "varchar(10)", "varchar(10)", "VARCHAR2(10 CHAR)", "str", True),
            ("order_date", "datetime", "timestamp(3)", "DATE", "dt", False),
            ("ordered_at", "datetime2(6)", "timestamp(6)", "TIMESTAMP(6)", "dt2", True),
            ("due_date", "date", "date", "DATE", "date", True),
            ("total_amount", "money", "numeric(19,4)", "NUMBER(19,4)", "dec", True),
            ("discount_pct", "decimal(5,2)", "numeric(5,2)", "NUMBER(5,2)", "dec", True),
            ("is_priority", "bit", "boolean", "NUMBER(1)", "bit", True),
            ("remarks", "nvarchar(max)", "text", "CLOB", "text", True),
        ],
    },
    {
        "name": "order_lines",
        "pk": ["order_id", "line_no"],
        "columns": [
            ("order_id", "int", "integer", "NUMBER(10)", "int", False),
            ("line_no", "int", "integer", "NUMBER(10)", "int", False),
            ("product_id", "int", "integer", "NUMBER(10)", "int", True),
            ("qty", "int", "integer", "NUMBER(10)", "int", True),
            ("unit_price", "decimal(12,4)", "numeric(12,4)", "NUMBER(12,4)", "dec", True),
            ("line_amount", "decimal(14,2)", "numeric(14,2)", "NUMBER(14,2)", "dec", True),
            ("discount", "decimal(5,2)", "numeric(5,2)", "NUMBER(5,2)", "dec", True),
            ("big_qty", "bigint", "bigint", "NUMBER(19)", "int", True),
        ],
    },
    {
        "name": "calendar",
        "pk": ["cal_date"],
        "columns": [
            ("cal_date", "date", "date", "DATE", "date", False),
            ("dt", "datetime", "timestamp(3)", "DATE", "dt", True),
            ("dt2", "datetime2(6)", "timestamp(6)", "TIMESTAMP(6)", "dt2", True),
            ("label", "nvarchar(40)", "varchar(40)", "VARCHAR2(40 CHAR)", "nstr", True),
            ("is_holiday", "bit", "boolean", "NUMBER(1)", "bit", False),
            ("day_offset", "int", "integer", "NUMBER(10)", "int", True),
        ],
    },
]

# The uniqueidentifier values of the fixture rows (fixed values: the rows, their digest and the expected rows of
# the corpus depend on them)
GUIDS = {
    "C001": "9ded433b-4916-51e1-a48e-2e443f1266b3",
    "C002": "c075b9f8-89ed-5d63-b310-64a7eb6826b5",
    "C003": "828f767b-0a91-5bfd-bfee-95c7049fc9f9",
    "C004": "363f9297-dbf0-5563-a08c-e3aa21c43e4d",
    "C006": "b86cc84e-3499-5188-94b2-11f2874ee14c",
    "C007": "37fe9958-f34b-5d01-a5dc-e19168e7dd70",
    "C008": "27d8840d-0c0f-5a45-a1b5-ad3084c8930e",
    "C009": "0c829dc5-80bb-58f0-ad4b-be68909c3a30",
    "C010": "a47a294e-04a4-511f-8c57-eb2751b29959",
    "C011": "fc44fa8a-a3d5-56f1-8650-f58ce3d0b4ea",
    "C012": "4e9dbc71-325f-5e3e-af9b-3274f3f1c078",
    "C013": "d10e477f-6423-524b-add6-52a085ad7c60",
    "C014": "55b933c6-790a-518a-a449-b714e5b5e40e",
    "C015": "63ddf34f-efb2-50f8-9570-396043511a2b",
    "C016": "58ada6bf-d011-5dd5-a206-b39cda90c47d",
}


def _g(code):
    return GUIDS[code]


ROWS = {
    "customers": [
        (1, "C001", "Ali Bin Abu", "Kuala Lumpur", "Wilayah Persekutuan", "ali@example.com", D("5000.0000"), True,
         T(2024, 2, 29, 0, 0, 0), _g("C001"), "Pelanggan setia sejak 2010"),
        (2, "C002", "ali bin abu", "kuala lumpur", "Wilayah Persekutuan", "ALI2@Example.com", D("5000.0000"), True,
         T(2024, 1, 31, 23, 59, 59, 997000), _g("C002"), "same name, lower case"),
        (3, "C003", "  Siti Nurhaliza  ", "Shah Alam", "Selangor", "siti@example.com", D("12500.5000"), True,
         T(2024, 3, 31, 12, 30, 45), _g("C003"), "  padded  "),
        (4, "C004", "", "Shah Alam", "Selangor", None, D("0.0000"), True,
         T(2024, 4, 30, 0, 0, 0), _g("C004"), ""),
        (5, "C005", None, "George Town", "Pulau Pinang", "nobody@example.com", None, False,
         None, None, None),
        (6, "C006", "陈大文", "Johor Bahru", "Johor", "chen@example.org", D("8000.0000"), True,
         T(2023, 12, 31, 23, 59, 59, 997000), _g("C006"), "华人客户，优先处理"),
        (7, "C007", "Tan Ah Kow (陈阿九)", "Kuala Lumpur", "Wilayah Persekutuan", "tan@example.com", D("1500.2500"), True,
         T(2024, 12, 31, 0, 0, 0), _g("C007"), "Kedai di Jalan Petaling 茨厂街"),
        (8, "C008", "100% Pure Oil Sdn Bhd", "Klang", "Selangor", "sales@example.org", D("25000.0000"), True,
         T(2024, 6, 15, 8, 0, 0), _g("C008"), "Diskaun 10%_off [promo]"),
        (9, "C009", "Under_Score Trading", "Ipoh", "Perak", "us@example.com", D("3000.0000"), False,
         T(2024, 7, 1, 0, 0, 0), _g("C009"), "name has _"),
        (10, "C010", "[Bracket] Motors", "Ipoh", "Perak", "bracket@example.com", D("3000.0000"), True,
         T(2024, 2, 28, 23, 59, 59), _g("C010"), "name has [ ]"),
        (11, "C011", "O'Brien Parts", "Kuala Lumpur", "Wilayah Persekutuan", "o'brien@example.com", D("7500.7500"), True,
         T(2025, 2, 28, 17, 45, 0), _g("C011"), "it's ok"),
        (12, "C012", "Kedai Runcit Pak Mat", "Kota Bharu", "Kelantan", None, D("-250.5000"), True,
         T(2024, 11, 30, 23, 59, 59, 997000), _g("C012"), "baki negatif"),
        (13, "C013", "ZULKIFLI ENTERPRISE", "Kuantan", "Pahang", "zul@example.com", D("4500.0000"), True,
         T(2024, 5, 31, 0, 0, 0), _g("C013"), None),
        (14, "C014", "Zulkifli Enterprise ", "Kuantan", "Pahang", "zul2@example.com", D("4500.0000"), False,
         T(2024, 5, 31, 0, 0, 0), _g("C014"), "trailing space in name"),
        (15, "C015", "Ébène Café", "Melaka", None, "cafe@example.com", D("999.9950"), True,
         T(2024, 8, 31, 12, 0, 0), _g("C015"), "accented é"),
        (16, "C016", "Mega Motor", "Seremban", "Negeri Sembilan", "mega@example.com", D("2147483647.0000"), True,
         T(2024, 10, 31, 0, 0, 0), _g("C016"), "large credit"),
    ],
    "products": [
        (1, None, "CAT-ENG", "Engine", None, None, None, None, True, None),
        (2, None, "CAT-BODY", "Body", None, None, None, None, True, None),
        (3, 1, "CAT-FLT", "Filters", None, None, None, None, True, None),
        (4, 1, "CAT-SPK", "Spark Plugs", None, None, None, None, True, None),
        (5, 3, "OF-001", "Oil Filter A", D("15.50"), D("0.250"), 120, 4.5, True, DT(2024, 2, 29)),
        (6, 3, "OF-002", "oil filter b", D("15.50"), D("0.255"), 0, 4.25, True, DT(2024, 1, 31)),
        (7, 3, "AF-001", "Air Filter 空气滤清器", D("2.45"), D("0.125"), -5, 3.75, True, DT(2023, 12, 31)),
        (8, 4, "SP-IR1", "Spark Plug Iridium", D("2.55"), D("0.045"), 2147483647, 5.0, True, DT(2024, 5, 31)),
        (9, 2, "BP-F01", "Bumper Front", D("1250000.00"), D("12.500"), 3, 2.5, True, DT(2024, 6, 30)),
        (10, 2, "BP-R01", "Bumper Rear", D("0.50"), D("12.500"), 3, None, False, DT(2024, 6, 30)),
        (11, 2, "MR-L01", "Side Mirror 后视镜", D("1.50"), D("1.005"), 7, 0.1, True, DT(2025, 2, 28)),
        (12, 9, "CL-M6", "Clip [M6]", D("2.50"), D("0.005"), 1000, 3.0, True, DT(2024, 12, 31)),
        (13, 2, "WB_001", "Wiper_Blade 100%", D("0.00"), D("0.335"), 15, 4.5, True, DT(2024, 3, 31)),
        (14, None, "MISC-01", " Misc Part ", D("-2.50"), D("2.675"), None, -1.5, False, None),
    ],
    "orders": [
        (1001, 1, "SO-1001", "PAID", T(2024, 2, 29), T(2024, 2, 29), DT(2024, 3, 31), D("155.0000"), D("0.00"), True, "Leap day order"),
        (1002, 1, "SO-1002", "NEW", T(2024, 1, 31, 23, 59, 59, 997000), T(2024, 1, 31, 23, 59, 59, 997000), DT(2024, 2, 29), D("31.0000"), None, False, None),
        (1003, 2, "SO-1003", "paid", T(2024, 3, 1), T(2024, 3, 1), DT(2024, 3, 31), D("2.4500"), D("5.50"), None, ""),
        (1004, 3, "SO-1004", "SHIPPED", T(2023, 12, 31, 23, 59, 59, 997000), T(2023, 12, 31, 23, 59, 59, 997000), DT(2024, 1, 31), D("1250000.0000"), D("12.50"), True, "Pesanan besar 大订单"),
        (1005, 6, "SO-1005", "CANCEL", T(2024, 4, 30, 12, 0, 0), T(2024, 4, 30, 12, 0, 0, 123456), DT(2024, 5, 31), D("-15.5000"), None, False, "refund"),
        (1006, 6, "SO-1006", "PAID", T(2024, 5, 31, 23, 59, 59), T(2024, 5, 31, 23, 59, 59, 999999), DT(2024, 6, 30), D("77.5000"), D("10.00"), True, None),
        (1007, 7, "SO-1007", "Paid ", T(2024, 6, 30, 8, 15, 30, 500000), T(2024, 6, 30, 8, 15, 30, 500000), DT(2024, 7, 31), D("10.5000"), D("0.50"), False, "O'Brien's note"),
        (1008, 8, "SO-1008", "NEW", T(2024, 7, 31), T(2024, 7, 31), None, D("2.5000"), None, None, "100% off? no_"),
        (1009, 8, "SO-1009", "SHIPPED", T(2024, 8, 31, 23, 59, 59, 997000), T(2024, 8, 31, 23, 59, 59, 997000), DT(2024, 9, 30), D("3.5000"), D("2.50"), True, None),
        (1010, 11, "SO-1010", "PAID", T(2024, 9, 30), T(2024, 9, 30), DT(2024, 10, 31), D("1000000.0000"), D("0.00"), False, None),
        (1011, 12, "SO-1011", None, T(2024, 10, 31, 10, 10, 10), T(2024, 10, 31, 10, 10, 10), DT(2024, 11, 30), D("0.0000"), None, None, None),
        (1012, 13, "SO-1012", "NEW", T(2024, 11, 30), T(2024, 11, 30), DT(2024, 12, 31), D("44.4450"), D("3.33"), False, None),
        (1013, 14, "SO-1013", "PAID", T(2024, 12, 31, 23, 59, 59, 997000), T(2024, 12, 31, 23, 59, 59, 997000), DT(2025, 1, 31), D("44.4450"), D("3.33"), True, None),
        (1014, 15, "SO-1014", "SHIPPED", T(2025, 1, 1), T(2025, 1, 1), DT(2025, 1, 31), D("5.5000"), None, False, "Bon année"),
        (1015, 16, "SO-1015", "PAID", T(2025, 2, 28, 23, 59, 59, 997000), T(2025, 2, 28, 23, 59, 59, 997000), DT(2025, 3, 31), D("99999999.9999"), D("99.99"), True, None),
        (1016, None, "SO-1016", "NEW", T(2025, 3, 31), T(2025, 3, 31), None, D("12.0000"), None, None, "walk-in"),
        (1017, 1, "SO-1017", "PAID", T(2024, 2, 29, 13, 45, 0), T(2024, 2, 29, 13, 45, 0), DT(2024, 3, 29), D("155.0000"), D("0.00"), True, "same total as SO-1001"),
        (1018, 4, "SO-1018", "NEW", T(2024, 3, 10), T(2024, 3, 10), DT(2024, 4, 10), D("20.0000"), None, False, None),
        (1019, 99, "SO-1019", "NEW", T(2024, 3, 15, 9, 0, 0), T(2024, 3, 15, 9, 0, 0), DT(2024, 4, 15), D("7.0000"), None, False, "customer 99 does not exist"),
        (1020, 9, "SO-1020", "CANCEL", T(2024, 2, 1), T(2024, 2, 1), DT(2024, 2, 29), D("0.5000"), None, False, None),
    ],
    "order_lines": [
        (1001, 1, 5, 10, D("15.5000"), D("155.00"), None, None),
        (1001, 2, 7, 0, D("2.4500"), D("0.00"), None, None),
        (1002, 1, 6, 2, D("15.5000"), D("31.00"), None, None),
        (1003, 1, 7, 1, D("2.4500"), D("2.45"), None, None),
        (1003, 2, 4, 1, D("0.0000"), D("0.00"), None, None),
        (1004, 1, 9, 1, D("1250000.0000"), D("1250000.00"), D("12.50"), None),
        (1004, 2, 12, 100, D("2.5000"), D("250.00"), None, 1000000),
        (1005, 1, 5, -1, D("15.5000"), D("-15.50"), None, None),
        (1006, 1, 11, 5, D("1.5000"), D("7.50"), None, None),
        (1006, 2, 13, 10, D("0.0000"), D("0.00"), None, None),
        (1006, 3, 8, 25, D("2.5500"), D("63.75"), None, None),
        (1006, 4, 10, 12, D("0.5000"), D("6.00"), None, None),
        (1007, 1, 12, 3, D("2.5000"), D("7.50"), D("0.50"), None),
        (1007, 2, 11, 2, D("1.5000"), D("3.00"), None, None),
        (1008, 1, 12, 1, D("2.5000"), D("2.50"), None, None),
        (1009, 1, 7, 1, D("2.4500"), D("2.45"), None, None),
        (1009, 2, 14, -1, D("-2.5000"), D("2.50"), None, None),
        (1010, 1, 9, 1, D("1000000.0000"), D("1000000.00"), None, 9007199254740993),
        (1010, 2, 12, 2147483647, D("0.0001"), D("214748.36"), None, 2147483648),
        (1011, 1, 5, 0, D("15.5000"), D("0.00"), None, None),
        (1012, 1, 7, 3, D("2.4500"), D("7.35"), None, None),
        (1012, 2, 8, 15, D("2.5550"), D("38.33"), D("3.33"), None),
        (1012, 3, 14, 2, D("-2.5000"), D("-5.00"), None, None),
        (1013, 1, 7, 3, D("2.4500"), D("7.35"), None, None),
        (1013, 2, 8, 15, D("2.5550"), D("38.33"), D("3.33"), None),
        (1014, 1, 6, 1, D("5.5000"), D("5.50"), None, None),
        (1014, 2, 5, 1, D("15.5000"), D("15.50"), D("10.00"), None),
        (1015, 1, 9, 80, D("1249999.9999"), D("99999999.99"), D("99.99"), 9223372036854775807),
        (1015, 2, 13, 1, D("0.0000"), D("0.00"), None, -9007199254740993),
        (1016, 1, 10, 24, D("0.5000"), D("12.00"), None, None),
        (1017, 1, 5, 10, D("15.5000"), D("155.00"), None, None),
        (1017, 2, 6, 10, D("15.5000"), D("155.00"), None, None),
        (1018, 1, 13, 4, D("5.0000"), D("20.00"), None, None),
        (1019, 1, 11, 1, D("7.0000"), D("7.00"), None, None),
        (1020, 1, 10, 1, D("0.5000"), D("0.50"), None, None),
    ],
}

_CAL = [
    (DT(1753, 1, 1), T(1753, 1, 1), "SQL Server datetime minimum", False),
    (DT(1900, 1, 1), T(1900, 1, 1), "SQL Server day zero", False),
    (DT(2000, 2, 29), T(2000, 2, 29), "Century leap day", False),
    (DT(2023, 12, 31), T(2023, 12, 31, 23, 59, 59, 997000), "Year end 2023", False),
    (DT(2024, 1, 1), T(2024, 1, 1), "Tahun Baru 元旦", True),
    (DT(2024, 1, 31), T(2024, 1, 31, 23, 59, 59, 997000), "Month end Jan", False),
    (DT(2024, 2, 1), T(2024, 2, 1), "Feb first", False),
    (DT(2024, 2, 10), T(2024, 2, 10, 9, 30, 0), "Tahun Baru Cina 春节", True),
    (DT(2024, 2, 28), T(2024, 2, 28, 23, 59, 59), "Day before leap day", False),
    (DT(2024, 2, 29), T(2024, 2, 29), "Leap day", False),
    (DT(2024, 3, 1), T(2024, 3, 1), "After leap day", False),
    (DT(2024, 3, 31), T(2024, 3, 31, 23, 59, 59, 997000), "Month end Mar (Sunday)", False),
    (DT(2024, 4, 10), T(2024, 4, 10), "Hari Raya Aidilfitri", True),
    (DT(2024, 4, 30), T(2024, 4, 30, 12, 0, 0), "Month end Apr noon", False),
    (DT(2024, 6, 30), T(2024, 6, 30, 23, 59, 59, 997000), "Half year end", False),
    (DT(2024, 8, 31), T(2024, 8, 31), "Hari Merdeka", True),
    (DT(2024, 9, 16), T(2024, 9, 16), "Hari Malaysia", True),
    (DT(2024, 12, 25), T(2024, 12, 25, 18, 0, 0, 500000), "Christmas", True),
    (DT(2024, 12, 31), T(2024, 12, 31, 23, 59, 59, 997000), "Year end 2024", False),
    (DT(2025, 1, 1), T(2025, 1, 1), "Tahun Baru 2025", True),
    (DT(2025, 2, 28), T(2025, 2, 28, 23, 59, 59, 997000), "Month end Feb 2025", False),
    (DT(2025, 3, 1), T(2025, 3, 1), "March 2025", False),
    (DT(9999, 12, 31), T(9999, 12, 31, 23, 59, 59, 997000), "Maximum date", False),
]
_BASE = DT(2024, 2, 29)


def _dt2(d, t):
    """datetime2(6) twin of a datetime value: .997 (the datetime maximum) becomes .999999."""
    return t.replace(microsecond=999999) if t.microsecond == 997000 else t


ROWS["calendar"] = [
    (d, t, _dt2(d, t), label, hol, (d - _BASE).days) for (d, t, label, hol) in _CAL
]


# ---------------------------------------------------------------- literal text per engine

def _q(s):
    return s.replace("'", "''")


def literal(engine, kind, v):
    if v is None:
        return "NULL"
    if kind == "int":
        return str(int(v))
    if kind == "dec":
        return format(v, "f")
    if kind == "float":
        return repr(float(v))
    if kind == "bit":
        if engine == "postgres":
            return "TRUE" if v else "FALSE"
        return "1" if v else "0"
    if kind in ("str", "nstr", "text", "uuid"):
        if engine == "mssql":
            return ("N'%s'" if kind in ("nstr", "text") else "'%s'") % _q(str(v))
        if engine == "postgres" and kind == "uuid":
            return "'%s'::uuid" % v
        if engine == "oracle" and kind == "uuid":
            return "'%s'" % str(v).upper()
        return "'%s'" % _q(str(v))
    if kind == "date":
        if engine == "mssql":
            return "'%s'" % v.isoformat()
        if engine == "postgres":
            return "DATE '%s'" % v.isoformat()
        return "DATE '%s'" % v.isoformat()
    if kind == "dt":
        # SQL Server datetime keeps milliseconds; Oracle DATE keeps whole seconds (truncated).
        if engine == "mssql":
            return "'%s.%03d'" % (v.strftime("%Y-%m-%dT%H:%M:%S"), v.microsecond // 1000)
        if engine == "postgres":
            return "TIMESTAMP '%s.%03d'" % (v.strftime("%Y-%m-%d %H:%M:%S"), v.microsecond // 1000)
        return "TO_DATE('%s', 'YYYY-MM-DD HH24:MI:SS')" % v.strftime("%Y-%m-%d %H:%M:%S")
    if kind == "dt2":
        s = "%s.%06d" % (v.strftime("%Y-%m-%d %H:%M:%S"), v.microsecond)
        if engine == "mssql":
            return "CAST('%s' AS datetime2(6))" % s
        return "TIMESTAMP '%s'" % s
    raise ValueError(kind)


def _coltype(engine, col):
    return {"mssql": col[1], "postgres": col[2], "oracle": col[3]}[engine]


def ddl(engine, table):
    cols = []
    for col in table["columns"]:
        cols.append("    %s %s%s" % (col[0], _coltype(engine, col), "" if col[5] else " NOT NULL"))
    cols.append("    CONSTRAINT pk_%s PRIMARY KEY (%s)" % (table["name"], ", ".join(table["pk"])))
    return "CREATE TABLE %s (\n%s\n)" % (table["name"], ",\n".join(cols))


def inserts(engine, table):
    names = [c[0] for c in table["columns"]]
    kinds = [c[4] for c in table["columns"]]
    out = []
    for row in ROWS[table["name"]]:
        vals = ", ".join(literal(engine, k, v) for k, v in zip(kinds, row))
        out.append("INSERT INTO %s (%s) VALUES (%s)" % (table["name"], ", ".join(names), vals))
    return out


def statements(engine):
    """DDL + INSERT statements (no trailing semicolons) that build the fixture in the current db/schema."""
    out = []
    for t in TABLES:
        out.append(ddl(engine, t))
    for t in TABLES:
        out.extend(inserts(engine, t))
    if engine == "oracle":
        for t in TABLES:
            out.append("GRANT SELECT ON %s TO probe_read" % t["name"])
    return out


def script(engine):
    sep = {"mssql": ";\n", "postgres": ";\n", "oracle": ";\n"}[engine]
    return sep.join(statements(engine)) + ";\n"


def row_counts():
    return {t["name"]: len(ROWS[t["name"]]) for t in TABLES}
