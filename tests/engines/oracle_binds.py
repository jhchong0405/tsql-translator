"""Oracle helpers of the engine judge: the NUMBER fetch rule and the out binds of an OUTPUT translation (M04).

An Oracle translation with ``Translation.returning`` ends with ``RETURNING <cols> INTO :o1, :o2, ..``: a caller binds
one ``cursor.var`` per entry (``oracle_out_binds``) and reads the returned rows from them (``oracle_returning_rows``).
"""

import decimal
import re

ORACLE_OUT_TYPE = re.compile(r"\s*([A-Z_][A-Z_ 0-9]*?)\s*(?:\(.*\))?\s*$")
ORACLE_OUT_KINDS = {"VARCHAR2": "DB_TYPE_VARCHAR", "VARCHAR": "DB_TYPE_VARCHAR", "NVARCHAR2": "DB_TYPE_NVARCHAR",
                    "CHAR": "DB_TYPE_CHAR", "NCHAR": "DB_TYPE_NCHAR", "RAW": "DB_TYPE_RAW", "DATE": "DB_TYPE_DATE",
                    "TIMESTAMP": "DB_TYPE_TIMESTAMP", "CLOB": "DB_TYPE_CLOB", "NCLOB": "DB_TYPE_NCLOB",
                    "BLOB": "DB_TYPE_BLOB", "BINARY_DOUBLE": "DB_TYPE_BINARY_DOUBLE",
                    "BINARY_FLOAT": "DB_TYPE_BINARY_FLOAT", "ROWID": "DB_TYPE_ROWID", "UROWID": "DB_TYPE_ROWID"}
ORACLE_OUT_NUMBERS = ("NUMBER", "INTEGER", "FLOAT")


def oracle_number_var(cursor, metadata):
    """The Oracle NUMBER fetch rule of the engine judge: every DB_TYPE_NUMBER value is a Decimal, for every precision
    and scale. The default fetch of a column that Oracle describes as NUMBER(p,0) is an int or a float, and Oracle
    describes CASE WHEN 1 = 1 THEN 12.35 ELSE unit_price END as NUMBER(38,0): the default fetch gives the float of
    12345678901234567.89 there as 12345678901234568 (measured). None for every other type."""
    import oracledb
    if metadata.type_code is oracledb.DB_TYPE_NUMBER:
        return cursor.var(decimal.Decimal, arraysize=cursor.arraysize)
    return None


def oracle_out_binds(cursor, returning, arraysize):
    """M04: {"o1": var, "o2": var, ..} for ``RETURNING <cols> INTO :o1, :o2, ..``, one ``cursor.var`` per entry of
    ``returning`` ([{name, type}], in the order of the INTO list) with room for ``arraysize`` rows. Without the
    driver the type is passed by its name."""
    try:
        import oracledb
    except ImportError:
        oracledb = None
    binds = {}
    for position, column in enumerate(returning, start=1):
        found = ORACLE_OUT_TYPE.match(str(column.get("type") or "").upper())
        base = found.group(1).strip() if found else "VARCHAR2"
        if base in ORACLE_OUT_NUMBERS:
            var = cursor.var(decimal.Decimal, arraysize=arraysize)
        else:
            name = ORACLE_OUT_KINDS.get(base, "DB_TYPE_VARCHAR")
            var = cursor.var(getattr(oracledb, name) if oracledb is not None else name, arraysize=arraysize)
        binds["o%d" % position] = var
    return binds


def oracle_returning_rows(binds):
    """The rows of the out binds of one DML RETURNING (oracle_out_binds): each var holds the list of the returned
    values of its column, so the rows are the zip of the lists."""
    columns = []
    for name in sorted(binds, key=lambda key: int(key[1:])):
        values = binds[name].getvalue()
        columns.append(list(values) if isinstance(values, (list, tuple)) else ([] if values is None else [values]))
    return [list(row) for row in zip(*columns)]
