"""Engine helper of the T-SQL engine checks: connections, runs and result compare on the three engines.

The API: the connections, ``run``, ``session``, ``normalise``, ``compare``, ``tsql_order_info``, ``create_db`` /
``drop_db`` (mkdb, dropdb), ``load_fixture``, ``fixture_digest`` / ``verify_fixture`` / ``build_fixture``.

* The connection settings come from ``dbs.env`` (``PG_*``, ``ORA_*``) and ``dbs-mssql.env`` (``MSSQL_*``) in the
  folder of ``TSQL_ENV_DIR`` (``run_engines.sh`` writes them), or of ``set_env_dir()``. The passwords are read in
  code and never printed.
* The fixture is ``tests/tsql_fixture/fixture.py`` (a copy of the harness fixture) and its digest
  ``tests/tsql_fixture/fixture_digest.json`` (``build_fixture`` does not write it; ``check_tsql_engines.py
  --private-fixture --write-fixture-digest`` writes it after a change of the fixture).
* ``load_extras()`` runs ``tests/tsql_fixture/extras/<category>.<engine>.sql`` (one statement per block; a
  block ends with a line that holds only ``/``). The step ``-- @loopback_link NAME`` makes the Oracle loopback
  database link NAME in the user with a new random password (never printed).
* ``ALTER SESSION`` is not Oracle DDL here, and
  ``ORACLE_TSQL_SESSION`` holds that statement. No SQLGlot transpile (the checks translate with ``tsql``).
* ``explicit_aliases()``: the explicit aliases of the top-level SELECT list of a T-SQL text (rule N02 check).

Engine sessions as in the harness README: SQL Server SSMS options, us_english, DATEFORMAT mdy, DATEFIRST 7; Oracle
``TIME_ZONE = '+00:00'`` and the database NLS defaults; PostgreSQL ``TimeZone`` of the server (UTC), DateStyle ISO,
MDY, extra_float_digits 3 (the shortest-precise float text, as the default 1 of PostgreSQL 12 and later), and a
real (float4) read as its binary32 value (``float4_loader``). Each run is one transaction that is rolled back. A
result has the normalised rows (``normalise``: the corpus gate) and the exact values of the strict compare of the
matrices (``exact``, ``types``, ``scales``: ``exact_text``, ``column_info``, ``compare(.., strict=True)``). The
shared ``probe_fixture`` is read only: Oracle DDL there is refused, and ``drop_db`` refuses it.
"""
import collections
import datetime as _dt
import importlib.util
import json
import math
import os
import re
import secrets
import string
import struct
import sys
import time
import uuid as _uuid
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURE_DIR = HERE.parent / "tsql_fixture"
ENV_DIR = os.environ.get("TSQL_ENV_DIR") or str(HERE / "env")
ENGINES = ("mssql", "oracle", "postgres")
TARGETS = ("oracle", "postgres")
DEFAULT_DB = "probe_fixture"
SHARED_DBS = {"probe_fixture"}
STATEMENT_TIMEOUT_S = int(os.environ.get("TSQL_TIMEOUT") or "30")
MAX_FETCH = 5000
PG_EXTRA_FLOAT_DIGITS = 3
EXACT_PRECISION = 400

MSSQL_SESSION = (
    "SET ANSI_NULLS ON; SET ANSI_PADDING ON; SET ANSI_WARNINGS ON; SET ARITHABORT ON; "
    "SET CONCAT_NULL_YIELDS_NULL ON; SET QUOTED_IDENTIFIER ON; SET NUMERIC_ROUNDABORT OFF; "
    "SET LANGUAGE us_english; SET DATEFORMAT mdy; SET DATEFIRST 7; SET LOCK_TIMEOUT 10000; "
    "SET NOCOUNT OFF; SET XACT_ABORT OFF; SET IMPLICIT_TRANSACTIONS OFF; SET TEXTSIZE 2147483647"
)
MSSQL_SET_RE = re.compile(
    r"\bSET\s+(DATEFIRST|DATEFORMAT|LANGUAGE|ANSI_\w+|ARITHABORT|ARITHIGNORE|CONCAT_NULL_YIELDS_NULL|"
    r"QUOTED_IDENTIFIER|NOCOUNT|ROWCOUNT|TEXTSIZE|LOCK_TIMEOUT|XACT_ABORT|TRANSACTION|IDENTITY_INSERT|"
    r"NUMERIC_ROUNDABORT|IMPLICIT_TRANSACTIONS|STATISTICS|SHOWPLAN_\w+|FMTONLY|PARSEONLY|NOEXEC|"
    r"CONTEXT_INFO|DEADLOCK_PRIORITY|FORCEPLAN|QUERY_GOVERNOR_COST_LIMIT)\b",
    re.I,
)
ORACLE_DDL_WORDS = {"CREATE", "ALTER", "DROP", "TRUNCATE", "GRANT", "REVOKE", "RENAME", "COMMENT",
                    "ANALYZE", "AUDIT", "NOAUDIT", "FLASHBACK", "PURGE", "ASSOCIATE", "DISASSOCIATE"}
TX_END_WORDS = {"COMMIT", "END"}
# The Oracle session settings of a T-SQL run, before the statement.
ORACLE_TSQL_SESSION = ("ALTER SESSION SET NLS_DATE_FORMAT = 'YYYY-MM-DD HH24:MI:SS' NLS_TIMESTAMP_FORMAT = "
                       "'YYYY-MM-DD HH24:MI:SS.FF' NLS_DATE_LANGUAGE = 'AMERICAN' NLS_NUMERIC_CHARACTERS = '.,'")
ALTER_SESSION = re.compile(r"(?is)^\s*ALTER\s+SESSION\b")
LOOPBACK = re.compile(r"^--\s*@loopback_link\s+([A-Za-z][A-Za-z0-9_]*)\s*$")


def _load_fixture_module():
    spec = importlib.util.spec_from_file_location("tsql_fixture_rows", FIXTURE_DIR / "fixture.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_fx = _load_fixture_module()


# -- config --------------------------------------------------------------------------------------------------------

def _read_env(path):
    out = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                out[k.strip()] = v
    except FileNotFoundError:
        pass
    return out


_CFG = None


def set_env_dir(path):
    """Read the connection settings from another folder (the --env-dir option)."""
    global ENV_DIR, _CFG
    ENV_DIR = str(path)
    _CFG = None
    close_all()


def config():
    global _CFG
    if _CFG is None:
        cfg = {}
        cfg.update(_read_env(os.path.join(ENV_DIR, "dbs.env")))
        cfg.update(_read_env(os.path.join(ENV_DIR, "dbs-mssql.env")))
        _CFG = cfg
    return _CFG


def missing_settings():
    """The connection keys that the env files do not give (names only, never values)."""
    need = ("MSSQL_HOST", "MSSQL_PORT", "MSSQL_USER", "MSSQL_PASSWORD", "PG_HOST", "PG_PORT", "PG_USER",
            "PG_PASSWORD", "ORA_HOST", "ORA_PORT", "ORA_SYSTEM_PASSWORD")
    cfg = config()
    return [k for k in need if not cfg.get(k)]


def db_name(engine, db):
    db = db or DEFAULT_DB
    return db.upper() if engine == "oracle" else db.lower()


# -- connections ---------------------------------------------------------------------------------------------------

class _Conn:
    def __init__(self, engine, db, tds=None):
        self.engine, self.db, self.tds = engine, db, tds
        self.raw = None
        self.dirty = False

    def open(self):
        cfg = config()
        if self.engine == "mssql":
            import pymssql
            self.raw = pymssql.connect(
                server=cfg["MSSQL_HOST"], port=str(cfg["MSSQL_PORT"]), user=cfg["MSSQL_USER"],
                password=cfg["MSSQL_PASSWORD"], database=self.db, autocommit=True, login_timeout=15,
                timeout=STATEMENT_TIMEOUT_S, tds_version=self.tds or "7.4", charset="UTF-8", appname="tsql-translator-check")
            cur = self.raw.cursor()
            cur.execute(MSSQL_SESSION)
            cur.close()
        elif self.engine == "postgres":
            import psycopg
            self.raw = psycopg.connect(
                host=cfg["PG_HOST"], port=int(cfg["PG_PORT"]), user=cfg["PG_USER"], password=cfg["PG_PASSWORD"],
                dbname=self.db, connect_timeout=15, autocommit=False, prepare_threshold=None,
                options="-c statement_timeout=%d -c lock_timeout=10000 -c DateStyle=ISO,MDY -c extra_float_digits=%d"
                        % (STATEMENT_TIMEOUT_S * 1000, PG_EXTRA_FLOAT_DIGITS),
                application_name="tsql-translator-check")
            self.raw.adapters.register_loader("float4", float4_loader())
        elif self.engine == "oracle":
            import oracledb
            oracledb.defaults.fetch_lobs = False
            user = "system" if self.db == "SYSTEM" else "system[%s]" % self.db
            self.raw = oracledb.connect(user=user, password=cfg["ORA_SYSTEM_PASSWORD"], dsn=_oracle_dsn(cfg),
                                        tcp_connect_timeout=15, stmtcachesize=0)
            self.raw.outputtypehandler = console_number_rule()
            self.raw.call_timeout = STATEMENT_TIMEOUT_S * 1000
            cur = self.raw.cursor()
            cur.execute("ALTER SESSION SET TIME_ZONE = '+00:00'")  # the SQL Server and PostgreSQL engines run in UTC
            cur.close()
        else:
            raise ValueError(engine)
        self.dirty = False
        return self

    def close(self):
        if self.raw is not None:
            try:
                self.raw.close()
            except Exception:
                pass
        self.raw = None


def console_number_rule():
    """The Oracle NUMBER fetch rule of the judge (``oracle_binds.oracle_number_var``): every NUMBER value is read as
    a Decimal, for every precision and scale."""
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import oracle_binds
    return oracle_binds.oracle_number_var


def _oracle_dsn(cfg):
    return "%s:%s/%s" % (cfg["ORA_HOST"], cfg["ORA_PORT"], cfg.get("ORA_SERVICE") or "XEPDB1")


_POOL = {}


def _conn(engine, db, tds=None):
    key = (engine, db, tds)
    c = _POOL.get(key)
    if c is None or c.raw is None or c.dirty:
        if c is not None:
            c.close()
        c = _Conn(engine, db, tds).open()
        _POOL[key] = c
    return c


def close_all():
    for c in list(_POOL.values()):
        c.close()
    _POOL.clear()


def _err_text(engine, e):
    if engine == "mssql" and getattr(e, "args", None):
        a = e.args
        if len(a) == 1 and isinstance(a[0], tuple):
            a = a[0]
        if len(a) >= 2 and isinstance(a[1], (bytes, str)):
            msg = a[1].decode("utf-8", "replace") if isinstance(a[1], bytes) else a[1]
            head = re.split(r"DB-Lib error message", msg)[0].strip()
            if not head:
                head = re.sub(r"DB-Lib error message \d+, severity \d+:\s*", "", msg).strip()
            return "Msg %s: %s" % (a[0], " ".join(head.split()))
        return " ".join(str(a[0] if len(a) == 1 else a).split())
    text = str(e).strip()
    if engine == "oracle":
        text = "\n".join(line for line in text.splitlines() if not line.startswith("Help:"))
    if engine == "postgres":
        text = text.split("\nLINE ")[0]
    return "%s: %s" % (type(e).__name__, " ".join(text.split()))


def _fatal(engine, text):
    t = text or ""
    if engine == "oracle":
        return any(k in t for k in ("DPY-4011", "DPY-4024", "DPI-1080", "DPY-1001", "ORA-03113", "ORA-03114",
                                    "ORA-01013", "DPY-4005"))
    if engine == "mssql":
        return any(k in t for k in ("timed out", "Adaptive Server connection", "20003", "20006", "20047",
                                    "not connected", "Write to the server failed", "DBPROCESS is dead"))
    if engine == "postgres":
        return any(k in t for k in ("OperationalError", "server closed", "terminating connection",
                                    "connection is closed", "InterfaceError"))
    return False


# -- T-SQL shape ---------------------------------------------------------------------------------------------------

def _parse_tsql(tsql):
    import logging
    import sqlglot
    logger = logging.getLogger("sqlglot")
    level = logger.level
    logger.setLevel(logging.CRITICAL)
    try:
        return [s for s in sqlglot.parse(tsql, read="tsql") if s is not None]
    finally:
        logger.setLevel(level)


def _last_query(tsql):
    from sqlglot import exp
    for s in reversed(_parse_tsql(tsql)):
        if isinstance(s, exp.Query):
            return s
    return None


def tsql_order_info(tsql):
    """(ordered, notes): ordered when the last query statement of the T-SQL has a top-level ORDER BY."""
    notes = []
    try:
        q = _last_query(tsql)
    except Exception as e:
        return False, ["order: T-SQL did not parse (%s); compared as unordered" % type(e).__name__]
    if q is None:
        return False, notes
    ordered = q.args.get("order") is not None
    if not ordered and (q.args.get("limit") is not None or q.args.get("offset") is not None
                        or q.args.get("fetch") is not None):
        notes.append("TOP/OFFSET without top-level ORDER BY: the row set is not deterministic")
    return ordered, notes


def explicit_aliases(tsql):
    """[(index, alias)]: the explicit aliases of the top-level SELECT list of the last query of the T-SQL (the first
    branch of a set operation). Empty when the list has a star or the text does not parse."""
    from sqlglot import exp
    try:
        q = _last_query(tsql)
    except Exception:
        return []
    while isinstance(q, exp.SetOperation):
        q = q.this
    if not isinstance(q, exp.Select):
        return []
    out = []
    for i, e in enumerate(q.expressions):
        if isinstance(e, exp.Star) or (isinstance(e, exp.Column) and isinstance(e.this, exp.Star)):
            return []
        if isinstance(e, exp.Alias) and e.args.get("alias") is not None:
            out.append((i, e.alias))
    return out


# -- normalise -----------------------------------------------------------------------------------------------------

def _dec_text(d):
    if not d.is_finite():
        return str(d)
    if d == 0:
        return "0"
    s = format(d, "f")  # no normalize(): it would round to the 28-digit context precision
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


def _float_text(f):
    if math.isnan(f) or math.isinf(f):
        return str(f)
    if f == 0:
        return "0"
    return _dec_text(Decimal(format(f, ".9g")))


def _frac(us):
    return ("." + ("%06d" % us).rstrip("0")) if us else ""


def _dt_text(v):
    s = v.strftime("%Y-%m-%d %H:%M:%S") if v.year >= 1000 else "%04d-%02d-%02d %02d:%02d:%02d" % (
        v.year, v.month, v.day, v.hour, v.minute, v.second)
    s += _frac(v.microsecond)
    if v.tzinfo is not None:
        off = v.utcoffset()
        if off is not None:
            mins = int(off.total_seconds() // 60)
            sign = "+" if mins >= 0 else "-"
            mins = abs(mins)
            s += "%s%02d:%02d" % (sign, mins // 60, mins % 60)
    return s


def kind_text(v):
    """(kind, text) of one value. kind in null num float str date datetime time interval bytes uuid json other."""
    if v is None:
        return "null", None
    if isinstance(v, bool):
        return "num", "1" if v else "0"
    if isinstance(v, int):
        return "num", str(v)
    if isinstance(v, Decimal):
        return "num", _dec_text(v)
    if isinstance(v, float):
        return "float", _float_text(v)
    if isinstance(v, _dt.datetime):
        return "datetime", _dt_text(v)
    if isinstance(v, _dt.date):
        return "date", "%04d-%02d-%02d" % (v.year, v.month, v.day)
    if isinstance(v, _dt.time):
        return "time", v.strftime("%H:%M:%S") + _frac(v.microsecond)
    if isinstance(v, _dt.timedelta):
        secs = Decimal(v.days) * 86400 + Decimal(v.seconds) + Decimal(v.microseconds) / Decimal(1000000)
        return "interval", _dec_text(secs) + "s"
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "bytes", "0x" + bytes(v).hex()
    if isinstance(v, _uuid.UUID):
        return "uuid", str(v)
    if isinstance(v, str):
        return "str", v
    if isinstance(v, (dict, list, tuple)):
        return "json", json.dumps(v, sort_keys=True, ensure_ascii=False, default=str)
    return "other", str(v)


def normalise(value):
    """Decimal/int -> canonical text without trailing zeros; float -> 9 significant digits; date/datetime -> ISO
    text; bool/bit -> '1'/'0'; bytes -> 0x hex; text exact; NULL stays None (distinct from '')."""
    return kind_text(value)[1]


def binary32(value):
    """The binary32 value nearest to ``value`` (a Python float), as a Python float: the value of a SQL Server real,
    an Oracle BINARY_FLOAT and a PostgreSQL real."""
    return struct.unpack("<f", struct.pack("<f", value))[0]


def float4_loader():
    """The psycopg loader of the PostgreSQL type float4 (real) that the harness connections use: the text of the
    server (shortest-precise, extra_float_digits ``PG_EXTRA_FLOAT_DIGITS``) read as its binary32 value, the value
    that pymssql gives for a SQL Server real and oracledb for an Oracle BINARY_FLOAT. The default loader reads the
    text as the nearest binary64 value (12.345, not 12.345000267028809), so a real compared as different from the
    same real of SQL Server."""
    from psycopg.adapt import Loader

    class Float4Loader(Loader):
        def load(self, data):
            return binary32(float(bytes(data)))
    return Float4Loader


def exact_text(value, scale="value"):
    """The text of one value for the strict compare (``compare(.., strict=True)``, the judge of the matrices): a
    float with the digits that give back its binary value (repr, up to 17 significant digits), a decimal with its
    scale (``scale``: "value" keeps the exponent of the value, an int is the scale of the column, None strips the
    trailing zeros: an Oracle NUMBER whose column has no scale), a uniqueidentifier in the upper case of SQL Server's
    text; every other value as ``kind_text``."""
    if isinstance(value, float) and not isinstance(value, bool):
        if math.isnan(value) or math.isinf(value):
            return str(value)
        return "0" if value == 0 else repr(value)
    if isinstance(value, Decimal):
        if not value.is_finite() or scale is None:
            return _dec_text(value)
        with localcontext() as context:
            context.prec = EXACT_PRECISION
            if isinstance(scale, int) and not isinstance(scale, bool) and scale >= 0:
                value = value.quantize(Decimal(1).scaleb(-scale))
            return format(value, "f")
    if isinstance(value, _uuid.UUID):
        return str(value).upper()
    return kind_text(value)[1]


ORACLE_DATE = "DB_TYPE_DATE"
PG_TYPE_NAMES = {16: "bool", 20: "int8", 21: "int2", 23: "int4", 25: "text", 700: "float4", 701: "float8",
                 1042: "bpchar", 1043: "varchar", 1082: "date", 1083: "time", 1114: "timestamp", 1184: "timestamptz",
                 1700: "numeric", 2950: "uuid", 3802: "jsonb"}


def column_info(engine, description, count):
    """(types, scales) of the columns of a result: the type name of each column (Oracle: the DbType name;
    PostgreSQL: the name of the type oid; SQL Server: the pymssql type code) and the scale rule of ``exact_text``
    for its decimals ("value" on SQL Server and PostgreSQL, whose decimals carry their scale; on Oracle the scale of
    the column when the column has a precision, else None)."""
    types, scales = [None] * count, ["value" if engine != "oracle" else None] * count
    for index, item in enumerate((description or ())[:count]):
        if engine == "oracle":
            types[index] = getattr(item[1], "name", None) or str(item[1])
            precision, scale = item[4], item[5]
            scales[index] = scale if precision and scale is not None and scale >= 0 else None
        elif engine == "postgres":
            oid = getattr(item, "type_code", None)
            types[index] = PG_TYPE_NAMES.get(oid, str(oid))
        else:
            types[index] = str(item[1]) if len(item) > 1 else None
    return types, scales


def own_scales(engine, info, rows):
    """(types, scales) of ``column_info`` with the scale rule of an Oracle column described with scale 0 that holds a
    value with a fraction: the value at its own scale (None), not quantized to 0. Oracle describes a CASE or COALESCE
    of decimals as NUMBER(38,0) and returns 12.35."""
    types, scales = info
    if engine != "oracle":
        return types, scales
    return types, [None if scale == 0 and any(isinstance(row[index], Decimal) and row[index].is_finite()
                                               and row[index] != row[index].to_integral_value() for row in rows)
                   else scale for index, scale in enumerate(scales)]


FINE_TEXT =re.compile(r"^(-?[0-9]{4}-[0-9]{2}-[0-9]{2}[ T])?([0-9]{2}:[0-9]{2}:[0-9]{2})(?:[.]([0-9]+))? *"
                       r"([+-][0-9]{2}:[0-9]{2})?$")
MSSQL_FINE_CODE = "2"
ORACLE_FINE_TYPES = {"DB_TYPE_TIMESTAMP": "", "DB_TYPE_TIMESTAMP_TZ": "TZH:TZM", "DB_TYPE_TIMESTAMP_LTZ": "TZH:TZM"}


def fine_columns(engine, description, rows):
    """The columns of a result whose values the driver reads with 6 fraction digits although the value may have more:
    SQL Server time, datetime2 and datetimeoffset (pymssql type code 2 with a time or datetime value: pymssql cuts the
    7th digit), Oracle TIMESTAMP, TIMESTAMP WITH TIME ZONE and WITH LOCAL TIME ZONE of more than 6 digits (oracledb
    cuts the digits after the 6th and gives no offset). ``exact7_patch`` and ``oracle_fine_read`` read them again with
    every digit."""
    if not description or not rows:
        return []
    out = []
    for index, item in enumerate(description):
        if engine == "mssql":
            if str(item[1]) == MSSQL_FINE_CODE and any(isinstance(r[index], (_dt.datetime, _dt.time)) for r in rows):
                out.append(index)
        elif engine == "oracle":
            name = getattr(item[1], "name", None) or str(item[1])
            if name in ORACLE_FINE_TYPES and (item[5] is None or item[5] > 6) \
                    and any(r[index] is not None for r in rows):
                out.append(index)
    return out


def fine_text(text):
    """The harness text (``kind_text``) of a date and time text with every fraction digit: trailing zeros of the
    fraction dropped, the offset after the time with no blank; None for a text that is not such a value."""
    found = FINE_TEXT.match(text) if isinstance(text, str) else None
    if not found:
        return None
    day, clock, fraction, offset = found.groups()
    fraction = (fraction or "").rstrip("0")
    return "%s%s%s%s" % ((day or "")[:-1] + " " if day else "", clock, "." + fraction if fraction else "",
                         offset or "")


def _cut6(text, offset=True):
    found = FINE_TEXT.match(text) if isinstance(text, str) else None
    if not found:
        return text
    day, clock, fraction, zone = found.groups()
    fraction = (fraction or "")[:6].rstrip("0")
    return "%s%s%s%s" % ((day or "")[:-1] + " " if day else "", clock, "." + fraction if fraction else "",
                         (zone or "") if offset else "")


def _patch_fine(res, columns, texts, offset_read=True):
    """Put the texts ``texts`` ({(row, column): text}) of a second read into the exact values of ``res`` when each one,
    cut to 6 digits, is the value of the first read (the same rows in the same order); the notes of a mismatch."""
    exact = res.get("exact") or []
    fine = {}
    for (i, j), text in texts.items():
        first = exact[i][j] if i < len(exact) and j < len(exact[i]) else None
        if text is None and first is None:
            continue
        value = fine_text(text)
        if value is None or _cut6(value, offset_read) != first:
            return ["fine read: row %d col %d %r is not %r cut to 6 digits (kept the 6 digits)" % (i + 1, j + 1,
                                                                                                  text, first)]
        fine[(i, j)] = value
    for (i, j), value in fine.items():
        exact[i][j] = value
    res["fine_read"] = sorted({j for _, j in fine})
    return []


def oracle_fine_read(raw, stmt, names, res):
    """Oracle: the fine columns of the result of the query ``stmt`` (``fine_columns``) read again in the same
    transaction as TO_CHAR text with 9 fraction digits and the offset, so that their exact values keep every digit
    (``_patch_fine``); the notes of a read that was not possible (a name twice, a statement that is no query)."""
    columns = res.get("fine") or []
    if not columns or len(set(names)) != len(names) or not all(names):
        return ["fine read: not possible for the columns %s" % names] if columns else []
    items = []
    for index, name in enumerate(names):
        quoted = 'q."%s"' % name.replace('"', '""')
        if index in columns:
            zone = ORACLE_FINE_TYPES.get(res["types"][index], "")
            items.append("TO_CHAR(%s, 'YYYY-MM-DD HH24:MI:SS.FF9%s')" % (quoted, (" " + zone) if zone else ""))
        else:
            items.append(quoted)
    cur = raw.cursor()
    try:
        cur.execute("SELECT %s FROM (%s) q" % (", ".join(items), stmt.rstrip().rstrip(";")))
        rows = cur.fetchmany(MAX_FETCH + 1)
    except Exception as e:
        return ["fine read: %s" % _err_text("oracle", e)[:160]]
    finally:
        cur.close()
    if len(rows) != len(res.get("exact") or []):
        return ["fine read: %d rows, not %d" % (len(rows), len(res.get("exact") or []))]
    texts = {(i, j): rows[i][j] for i in range(len(rows)) for j in columns}
    return _patch_fine(res, columns, texts, offset_read=False)


def exact7_patch(res, second):
    """SQL Server: the fine columns of ``res`` (``fine_columns``) from ``second``, the same statements run again on a
    TDS 7.2 connection (FreeTDS gives time, datetime2 and datetimeoffset as text with 7 digits there); the notes of a
    mismatch."""
    columns = (res or {}).get("fine") or []
    if not columns:
        return []
    if not second or not second.get("ok") or second.get("columns") != res.get("columns"):
        return ["fine read: the TDS 7.2 read gave no matching result"]
    rows = second.get("exact") or []
    if len(rows) != len(res.get("exact") or []):
        return ["fine read: %d rows, not %d" % (len(rows), len(res.get("exact") or []))]
    texts = {(i, j): rows[i][j] for i in range(len(rows)) for j in columns}
    return _patch_fine(res, columns, texts)


# -- run -----------------------------------------------------------------------------------------------------------

def oracle_statement(stmt):
    """The statement as python-oracledb runs it: no last SQL*Plus "/" line, no last ";" outside PL/SQL. A translation
    must already be in this form (the engine check fails a translation that is not)."""
    return _split_oracle(stmt)


def _split_oracle(stmt):
    s = stmt.strip()
    lines = s.split("\n")
    if len(lines) > 1 and lines[-1].strip() == "/":
        s = "\n".join(lines[:-1]).rstrip()  # a last line "/" (SQL*Plus)
    head = s.lstrip("(").split(None, 1)[0].upper() if s else ""
    plsql = head in ("BEGIN", "DECLARE") or re.match(
        r"(?is)^CREATE\s+(OR\s+REPLACE\s+)?(EDITIONABLE\s+|NONEDITIONABLE\s+)?"
        r"(PROCEDURE|FUNCTION|PACKAGE|TRIGGER|TYPE\s+BODY|TYPE)\b", s)
    if not plsql:
        while s.endswith(";"):
            s = s[:-1].rstrip()
    return s


def _first_word(stmt):
    s = re.sub(r"(?s)^(\s*(--[^\n]*\n|/\*.*?\*/))*\s*", "", stmt or "")
    m = re.match(r"\(*\s*([A-Za-z_]+)", s)
    return m.group(1).upper() if m else ""


def _as_list(sql):
    if sql is None:
        return []
    if isinstance(sql, str):
        return [sql]
    return list(sql)


def _cols_kinds(desc_names, rows_kt):
    kinds = []
    for j in range(len(desc_names)):
        ks = collections.Counter(r[j][0] for r in rows_kt if r[j][0] != "null")
        if not ks:
            kinds.append("null")
        elif len(ks) == 1:
            kinds.append(next(iter(ks)))
        else:
            kinds.append("mixed:" + "/".join(sorted(ks)))
    return kinds


def _empty_result():
    return {"ok": False, "columns": [], "kinds": [], "rows": [], "row_count": 0, "rowcount": None,
            "affected": None, "error": None, "notes": [], "elapsed_ms": 0, "truncated": False, "result_sets": 0}


class _Session:
    """One transaction on one engine/db. execute() runs one unit (a T-SQL batch or a list of statements)."""

    def __init__(self, engine, db, shared, tds=None):
        self.engine, self.db, self.shared = engine, db, shared
        self.c = _conn(engine, db, tds)
        self.notes = []
        self.reconnect_after = False

    def begin(self):
        if self.engine == "mssql":
            cur = self.c.raw.cursor()
            cur.execute(MSSQL_SESSION + "; BEGIN TRANSACTION")
            cur.close()
        # postgres / oracle: a transaction starts with the first statement

    def end(self):
        try:
            if self.engine == "mssql":
                cur = self.c.raw.cursor()
                cur.execute("SELECT @@TRANCOUNT")
                n = cur.fetchone()[0]
                if n == 0:
                    self.notes.append("WARNING: the case ended the check transaction (COMMIT/ROLLBACK in the "
                                      "T-SQL); its changes may persist")
                cur.execute("IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION")
                cur.close()
            else:
                self.c.raw.rollback()
        except Exception as e:
            self.notes.append("rollback failed: %s" % _err_text(self.engine, e))
            self.c.dirty = True
        if self.reconnect_after:
            self.c.dirty = True

    def execute(self, sql, returning=None):
        """``returning`` (Oracle): the out-bind columns of a translation that ends with ``RETURNING .. INTO :o1, ..``
        (``Translation.returning``, M04); the last statement then runs with the out binds of a caller
        (``oracle_binds.oracle_out_binds``) and their values are its rows."""
        res = _empty_result()
        t0 = time.time()
        try:
            if self.engine == "mssql":
                self._exec_mssql(sql, res)
            else:
                self._exec_stmts(_as_list(sql), res, returning if self.engine == "oracle" else None)
            res["ok"] = res["error"] is None
        except Exception as e:
            res["error"] = str(e) if isinstance(e, RuntimeError) else _err_text(self.engine, e)
            res["ok"] = False
            if _fatal(self.engine, res["error"]):
                self.c.dirty = True
            if time.time() - t0 >= STATEMENT_TIMEOUT_S - 0.05 and not isinstance(e, RuntimeError):
                res["error"] = "TIMEOUT (%d s statement limit): %s" % (STATEMENT_TIMEOUT_S, res["error"])
                self.c.dirty = True
        res["elapsed_ms"] = int((time.time() - t0) * 1000)
        return res

    def _take(self, cur, res, names):
        rows = cur.fetchmany(MAX_FETCH + 1) if self.engine != "mssql" else self._mssql_fetch(cur)
        self._take_rows(cur, res, names, rows)

    def _take_rows(self, cur, res, names, rows):
        if len(rows) > MAX_FETCH:
            rows = rows[:MAX_FETCH]
            res["truncated"] = True
            if self.engine == "mssql":
                try:
                    cur.fetchall()
                except Exception:
                    pass
        kt = [tuple(kind_text(v) for v in r) for r in rows]
        description = cur.description if len(cur.description or ()) == len(names) else None
        types, scales = own_scales(self.engine, column_info(self.engine, description, len(names)), rows)
        res["columns"] = names
        res["kinds"] = _cols_kinds(names, kt)
        res["rows"] = [[t for (_, t) in r] for r in kt]
        res["exact"] = [[exact_text(v, s) for v, s in zip(r, scales)] for r in rows]
        res["types"] = types
        res["scales"] = scales
        res["fine"] = fine_columns(self.engine, description, rows)
        res["row_count"] = len(rows)
        res["result_sets"] += 1

    @staticmethod
    def _mssql_fetch(cur):
        """The rows of the current result set only (at most MAX_FETCH + 1). pymssql fetchmany() goes on into the next
        result set after a short chunk (two SELECTs gave one set of two rows); fetchone() stops at the end of a set."""
        out = []
        while len(out) <= MAX_FETCH:
            row = cur.fetchone()
            if row is None:
                break
            out.append(row)
        return out

    def _exec_mssql(self, sql, res):
        batch = "\n;\n".join(_as_list(sql)) if not isinstance(sql, str) else sql
        if MSSQL_SET_RE.search(batch):
            self.reconnect_after = True
        cur = self.c.raw.cursor()
        try:
            cur.execute(batch)
            while True:
                if cur.description:
                    names = [d[0] or "" for d in cur.description]
                    self._take(cur, res, names)
                if not cur.nextset():
                    break
            rc = cur.rowcount
            res["rowcount"] = rc if rc is not None and rc >= 0 else None
            if res["result_sets"] == 0:
                res["affected"] = res["rowcount"]
            elif res["rowcount"] is not None and res["rowcount"] != res["row_count"]:
                res["affected"] = res["rowcount"]
        finally:
            try:
                cur.close()
            except Exception:
                pass

    def _exec_stmts(self, stmts, res, returning=None):
        raw = self.c.raw
        affected = None
        for index, stmt in enumerate(stmts):
            word = _first_word(stmt)
            if word in TX_END_WORDS and (self.engine == "oracle" or word == "COMMIT" or
                                         re.match(r"(?is)^\s*END\s*(TRANSACTION|WORK)?\s*;?\s*$", stmt)):
                raise RuntimeError("refused by the check: %s would commit the case transaction" % word)
            if self.engine == "oracle":
                session_change = bool(ALTER_SESSION.match(stmt))
                if word in ORACLE_DDL_WORDS and not session_change:
                    if self.shared:
                        raise RuntimeError("refused by the check: Oracle DDL (%s) commits at once; the shared "
                                           "probe_fixture is read only" % word)
                    self.notes.append("Oracle DDL (%s) committed the transaction (not rolled back)" % word)
                if session_change and stmt.strip() != ORACLE_TSQL_SESSION:
                    self.reconnect_after = True  # the T-SQL settings of spec 1.8 are the same for every run here
                stmt = _split_oracle(stmt)
            elif self.engine == "postgres":
                if re.match(r"(?is)^\s*(SET\s+SESSION\b|RESET\b|DISCARD\b|LISTEN\b|PREPARE\b)", stmt):
                    self.reconnect_after = True
            cur = raw.cursor()
            try:
                if returning and index == len(stmts) - 1:
                    import oracle_binds  # the out binds of M04 (this folder is on sys.path)
                    binds = oracle_binds.oracle_out_binds(cur, returning, MAX_FETCH + 1)
                    cur.execute(stmt, binds)
                    self._take_rows(cur, res, [column["name"] for column in returning],
                                    oracle_binds.oracle_returning_rows(binds))
                    res["rowcount"] = cur.rowcount
                    affected = None  # as SQL Server OUTPUT: the rows are the result set
                    continue
                cur.execute(stmt)
                if cur.description:
                    names = [d[0] if self.engine == "oracle" else d.name for d in cur.description]
                    self._take(cur, res, names)
                    if self.engine == "oracle" and res.get("fine") and not res.get("truncated"):
                        self.notes.extend(oracle_fine_read(raw, stmt, names, res))
                    res["rowcount"] = res["row_count"]
                    affected = None  # as on SQL Server: the count of the last statement only
                else:
                    rc = cur.rowcount
                    if rc is not None and rc >= 0:
                        affected = rc
                        res["rowcount"] = rc
            finally:
                try:
                    cur.close()
                except Exception:
                    pass
        res["affected"] = affected
        if self.engine == "postgres":
            import psycopg
            st = raw.info.transaction_status
            if st == psycopg.pq.TransactionStatus.IDLE and stmts:
                self.notes.append("WARNING: no open transaction after the case (COMMIT/ROLLBACK ran?)")


@contextmanager
def session(engine, db=None, tds=None):
    """A rolled-back transaction: ``with session('oracle', 'PROBE_DML') as s: r1 = s.execute(sql); r2 = s.execute(chk)``."""
    name = db_name(engine, db)
    s = _Session(engine, name, (db or DEFAULT_DB).lower() in SHARED_DBS, tds)
    try:
        s.begin()
    except Exception as e:
        s.c.dirty = True
        raise RuntimeError("cannot begin on %s/%s: %s" % (engine, name, _err_text(engine, e)))
    try:
        yield s
    finally:
        s.end()


def run(engine, sql, db=None):
    """Run sql (str, or a list of statements) on engine in its own transaction, then roll back.
    -> {ok, columns, kinds, rows, row_count, rowcount, affected, error, notes, elapsed_ms, truncated}"""
    try:
        with session(engine, db) as s:
            r = s.execute(sql)
        r["notes"] = r["notes"] + s.notes
        return r
    except Exception as e:
        r = _empty_result()
        r["error"] = str(e) if isinstance(e, RuntimeError) else _err_text(engine, e)
        return r


# -- compare -------------------------------------------------------------------------------------------------------

def _sig9(text):
    if text is None:
        return None
    try:
        d = Decimal(text)
    except InvalidOperation:
        return text
    if not d.is_finite() or d == 0:
        return _dec_text(d)
    return _float_text(float(d))


def _sig17(text):
    """The text of a number as the binary64 value nearest to it (repr: up to 17 significant digits)."""
    if text is None:
        return None
    try:
        d = Decimal(text)
    except InvalidOperation:
        return text
    if not d.is_finite():
        return _dec_text(d)
    value = float(d)
    return "0" if value == 0 else repr(value)


def _no_trailing_zeros(text):
    if text is None:
        return None
    try:
        return _dec_text(Decimal(text))
    except InvalidOperation:
        return text


def _upper(text):
    """The text of a uniqueidentifier value as SQL Server shows it (upper case; ``kind_text`` gives the lower case text
    of a driver UUID), for the corpus compare of a uniqueidentifier against a text. Only the
    side with the uniqueidentifier is shown so: a lower case text on the other side stays different."""
    return text.upper() if isinstance(text, str) else text


def _strip_midnight(text):
    if text is not None and text.endswith(" 00:00:00"):
        return text[:-9]
    return text


def _base_kinds(k):
    if k.startswith("mixed:"):
        return set(k[6:].split("/"))
    if k == "null":
        return set()
    return {k}


def hint(a, b):
    """The diff hint of two normalised values (harness README "Diff hints")."""
    if a is None and b == "" or a == "" and b is None:
        return "empty_vs_null"
    if a is None or b is None:
        return "null"
    if a.lower() == b.lower():
        return "case"
    if a.rstrip() == b.rstrip():
        return "trailing_spaces"
    if a.strip() == b.strip():
        return "spaces"
    if a.strip().lower() == b.strip().lower():
        return "case+spaces"
    try:
        da, db_ = Decimal(a), Decimal(b)
        if da == db_:
            return "same_number"
        return "numeric (%s)" % ("rounding" if abs(da - db_) < 1 else "value")
    except (InvalidOperation, ValueError):
        pass
    try:
        ia, ib = _dt.datetime.fromisoformat(a), _dt.datetime.fromisoformat(b)
        if ia.tzinfo and ib.tzinfo and ia == ib:
            return "same_instant_other_offset"
        if (ia.tzinfo is None) != (ib.tzinfo is None):
            return "tz_lost"
    except (ValueError, TypeError):
        pass
    if a[:10] == b[:10] and len(a) >= 10 and len(b) >= 10 and a[4:5] == "-" and b[4:5] == "-":
        return "time_part"
    return "value"


def _fmt_row(row):
    s = "(" + ", ".join("NULL" if v is None else repr(v) for v in row) + ")"
    return s if len(s) <= 160 else s[:157] + "...)"


def _sort_key(row):
    return tuple((v is None, v or "") for v in row)


def _strict_funcs(ref, got, rk, gk, count, notes):
    """The value functions of the strict compare, one per column (None: the exact texts must be equal)."""
    funcs = []
    ref_scales = ref.get("scales") or [None] * count
    got_scales = got.get("scales") or [None] * count
    got_types = got.get("types") or [None] * count
    for j in range(count):
        a, b = _base_kinds(rk[j]), _base_kinds(gk[j])
        both = a | b
        f = None
        if "float" in both and both <= {"float", "num"} and a and b and a != b:
            f = _sig17
            notes.append("col %d: float vs number compared at 17 significant digits" % (j + 1))
        elif a == b == {"num"} and (ref_scales[j] is None or got_scales[j] is None):
            f = _no_trailing_zeros
            notes.append("col %d: a decimal column without a scale (Oracle NUMBER): trailing zeros ignored" % (j + 1))
        elif a == {"date"} and b == {"datetime"} or a == {"datetime"} and b == {"date"}:
            if got_types[j] == ORACLE_DATE:
                f = _strip_midnight
                notes.append("col %d: date vs Oracle DATE (midnight time ignored: the type has a time)" % (j + 1))
            else:
                notes.append("col %d: date vs datetime: the types differ" % (j + 1))
        elif a and b and a != b:
            notes.append("col %d: kind %s vs %s" % (j + 1, rk[j], gk[j]))
        funcs.append(f)
    return funcs


def compare(ref, got, ordered, strict=False):
    """Compare two run() results. -> {"equal": bool, "diff": short text or None, "notes": [..]}

    ``strict`` (the judge of the read-CAST and write matrices): the values of ``exact_text`` (``run()`` gives them
    as ``exact``) instead of the normalised rows: floats at 17 significant digits (a float against a number too),
    decimals with their scale (trailing zeros count, except on a column without a scale: Oracle NUMBER), the text of
    a uniqueidentifier with its case, and a date not equal to a datetime at midnight unless the target column is an
    Oracle DATE (the type of a T-SQL date on Oracle). Without ``strict`` the rules of the corpus gate: floats at 9
    significant digits, no trailing zeros, a date equal to a datetime at midnight."""
    notes = []
    rc, gc = ref.get("columns") or [], got.get("columns") or []
    if len(rc) != len(gc):
        return {"equal": False, "diff": "column count %d vs %d: %s vs %s" % (len(rc), len(gc), rc, gc), "notes": notes}
    if [c.lower() for c in rc] != [c.lower() for c in gc]:
        notes.append("column names differ: %s vs %s" % (rc, gc))
    elif rc != gc:
        if gc == [c.upper() for c in rc]:
            notes.append("column names upper-case")
        elif gc == [c.lower() for c in rc]:
            notes.append("column names lower-case")
        else:
            notes.append("column name case differs: %s vs %s" % (rc, gc))
    rk, gk = ref.get("kinds") or ["null"] * len(rc), got.get("kinds") or ["null"] * len(gc)
    rows_key = "rows"
    sides = {}
    if strict:
        lacking = [side for side, result in (("reference", ref), ("target", got))
                   if result.get("rows") and result.get("exact") is None]
        if lacking:
            return {"equal": False, "diff": "strict compare: the %s result has no exact values" % " and ".join(lacking),
                    "notes": notes}
        rows_key = "exact"
        funcs = _strict_funcs(ref, got, rk, gk, len(rc), notes)
    else:
        funcs = []
        for j in range(len(rc)):
            a, b = _base_kinds(rk[j]), _base_kinds(gk[j])
            both = a | b
            f = None
            if "float" in both and both <= {"float", "num"} and a and b and a != b:
                f = _sig9
                notes.append("col %d: float vs number compared at 9 significant digits" % (j + 1))
            elif a == {"date"} and b == {"datetime"} or a == {"datetime"} and b == {"date"}:
                f = _strip_midnight
                notes.append("col %d: date vs datetime (midnight time ignored)" % (j + 1))
            elif a and b and "uuid" in both and both <= {"uuid", "str"} and a != b:
                sides[j] = ("ref" if "uuid" in a else "got")
                notes.append("col %d: uniqueidentifier (shown in upper case) vs text" % (j + 1))
            elif a and b and a != b:
                notes.append("col %d: kind %s vs %s" % (j + 1, rk[j], gk[j]))
            funcs.append(f)

    def key(row, side):
        return tuple(_upper(v) if sides.get(j) == side else (f(v) if f else v)
                     for j, (f, v) in enumerate(zip(funcs, row)))

    rrows = [key(r, "ref") for r in ref.get(rows_key) or []]
    grows = [key(r, "got") for r in got.get(rows_key) or []]
    if ref.get("truncated") or got.get("truncated"):
        notes.append("result truncated at %d rows" % MAX_FETCH)
    if ordered:
        if rrows == grows:
            return {"equal": True, "diff": None, "notes": notes, "keyed": (rrows, grows)}
        same_set = collections.Counter(rrows) == collections.Counter(grows)
        if len(rrows) != len(grows):
            d = "rows %d vs %d" % (len(rrows), len(grows))
        else:
            d = "same rows, different order" if same_set else None
        ndiff = sum(1 for x, y in zip(rrows, grows) if x != y)
        for i, (x, y) in enumerate(zip(rrows, grows)):
            if x != y:
                j = next(k for k in range(len(x)) if x[k] != y[k])
                part = "row %d col %d (%s): ref=%r got=%r [%s]" % (
                    i + 1, j + 1, rc[j] if j < len(rc) else "?", x[j], y[j], hint(x[j], y[j]))
                if ndiff > 1:
                    part += " (+%d more rows differ)" % (ndiff - 1)
                d = part if d is None else d + "; first diff " + part
                break
        else:
            if len(rrows) > len(grows):
                d += "; missing " + _fmt_row(rrows[len(grows)])
            elif len(grows) > len(rrows):
                d += "; extra " + _fmt_row(grows[len(rrows)])
        return {"equal": False, "diff": d, "notes": notes, "keyed": (rrows, grows)}
    cr, cg = collections.Counter(rrows), collections.Counter(grows)
    if cr == cg:
        return {"equal": True, "diff": None, "notes": notes, "keyed": (rrows, grows)}
    missing = list((cr - cg).elements())
    extra = list((cg - cr).elements())
    parts = []
    if len(rrows) != len(grows):
        parts.append("rows %d vs %d" % (len(rrows), len(grows)))
    if missing:
        parts.append("%d missing e.g. %s" % (len(missing), _fmt_row(sorted(missing, key=_sort_key)[0])))
    if extra:
        parts.append("%d extra e.g. %s" % (len(extra), _fmt_row(sorted(extra, key=_sort_key)[0])))
    if missing and extra and len(missing[0]) == len(extra[0]):
        m, x = sorted(missing, key=_sort_key)[0], sorted(extra, key=_sort_key)[0]
        for j in range(len(m)):
            if m[j] != x[j]:
                parts.append("col %d (%s) [%s]" % (j + 1, rc[j] if j < len(rc) else "?", hint(m[j], x[j])))
                break
    return {"equal": False, "diff": "; ".join(parts), "notes": notes, "keyed": (rrows, grows)}


# -- databases (mkdb / dropdb), fixture, extras --------------------------------------------------------------------

def _admin_conn(engine):
    cfg = config()
    if engine == "mssql":
        import pymssql
        return pymssql.connect(server=cfg["MSSQL_HOST"], port=str(cfg["MSSQL_PORT"]), user=cfg["MSSQL_USER"],
                               password=cfg["MSSQL_PASSWORD"], database="master", autocommit=True,
                               login_timeout=15, timeout=300, tds_version="7.4", charset="UTF-8")
    if engine == "postgres":
        import psycopg
        return psycopg.connect(host=cfg["PG_HOST"], port=int(cfg["PG_PORT"]), user=cfg["PG_USER"],
                               password=cfg["PG_PASSWORD"], dbname="postgres", autocommit=True, connect_timeout=15)
    import oracledb
    return oracledb.connect(user="system", password=cfg["ORA_SYSTEM_PASSWORD"], dsn=_oracle_dsn(cfg), stmtcachesize=0)


def valid_name(name):
    if not re.match(r"^[A-Za-z][A-Za-z0-9_]{0,29}$", name or ""):
        raise ValueError("database/user name must match [A-Za-z][A-Za-z0-9_]{0,29}: %r" % name)
    return name


def _random_password():
    return "P" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(24)) + "_9"


def _forget(engine, name):
    for key in [k for k in _POOL if k[0] == engine and k[1] == db_name(engine, name)]:
        _POOL.pop(key).close()


def create_db(engine, name, drop_first=False):
    """Create an empty database (mssql/postgres) or user (oracle) NAME, ready for the fixture (harness mkdb)."""
    name = valid_name(name)
    if drop_first and name.lower() in SHARED_DBS:
        raise ValueError("refusing to rebuild the shared fixture %s" % name)
    _forget(engine, name)
    c = _admin_conn(engine)
    cur = c.cursor()
    try:
        if engine == "mssql":
            n = name.lower()
            if drop_first:
                cur.execute("IF DB_ID('%s') IS NOT NULL BEGIN ALTER DATABASE [%s] SET SINGLE_USER WITH ROLLBACK "
                            "IMMEDIATE; DROP DATABASE [%s]; END" % (n, n, n))
            cur.execute("CREATE DATABASE [%s]" % n)
        elif engine == "postgres":
            n = name.lower()
            if drop_first:
                cur.execute('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % n)
            cur.execute("CREATE DATABASE \"%s\" TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' "
                        "LC_CTYPE 'en_US.utf8'" % n)
        else:
            n = name.upper()
            cur.execute("SELECT COUNT(*) FROM dba_roles WHERE role = 'PROBE_READ'")
            if cur.fetchone()[0] == 0:
                try:
                    cur.execute("CREATE ROLE probe_read")
                except Exception as e:  # another run created it at the same moment
                    if "ORA-01921" not in str(e):
                        raise
            cur.execute("SELECT COUNT(*) FROM dba_users WHERE username = :u", u=n)
            exists = cur.fetchone()[0] > 0
            if exists and drop_first:
                _kill_sessions(cur, n)
                cur.execute("DROP USER %s CASCADE" % n)
                exists = False
            if not exists:
                cur.execute('CREATE USER %s IDENTIFIED BY "%s" DEFAULT TABLESPACE users TEMPORARY TABLESPACE temp '
                            'QUOTA UNLIMITED ON users' % (n, _random_password()))
            for g in ("CREATE SESSION", "CREATE TABLE", "CREATE VIEW", "CREATE SEQUENCE", "CREATE PROCEDURE",
                      "CREATE SYNONYM", "CREATE TRIGGER", "CREATE TYPE", "CREATE MATERIALIZED VIEW"):
                cur.execute("GRANT %s TO %s" % (g, n))
            cur.execute("GRANT probe_read TO %s" % n)
            cur.execute("GRANT SELECT_CATALOG_ROLE TO %s" % n)
            cur.execute("ALTER USER %s GRANT CONNECT THROUGH system" % n)
    finally:
        cur.close()
        c.close()


def _kill_sessions(cur, user):
    cur.execute("SELECT sid, serial# FROM v$session WHERE username = :u", u=user)
    for sid, serial in cur.fetchall():
        try:
            cur.execute("ALTER SYSTEM KILL SESSION '%d,%d' IMMEDIATE" % (sid, serial))
        except Exception:
            pass


def drop_db(engine, name):
    """Drop the database (mssql/postgres) or user (oracle) NAME (harness dropdb). Never the shared fixture."""
    name = valid_name(name)
    if name.lower() in SHARED_DBS:
        raise ValueError("refusing to drop the shared fixture %s" % name)
    _forget(engine, name)
    c = _admin_conn(engine)
    cur = c.cursor()
    try:
        if engine == "mssql":
            n = name.lower()
            cur.execute("IF DB_ID('%s') IS NOT NULL BEGIN ALTER DATABASE [%s] SET SINGLE_USER WITH ROLLBACK "
                        "IMMEDIATE; DROP DATABASE [%s]; END" % (n, n, n))
        elif engine == "postgres":
            cur.execute('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % name.lower())
        else:
            _kill_sessions(cur, name.upper())
            cur.execute("SELECT COUNT(*) FROM dba_users WHERE username = :u", u=name.upper())
            if cur.fetchone()[0]:
                cur.execute("DROP USER %s CASCADE" % name.upper())
    finally:
        cur.close()
        c.close()


def load_fixture(engine, name):
    """Create the fixture tables and rows in database/user NAME (which must exist and be empty)."""
    c = _Conn(engine, db_name(engine, name)).open()
    raw = c.raw
    try:
        cur = raw.cursor()
        for stmt in _fx.statements(engine):
            cur.execute(stmt)
        if engine == "postgres":
            for t in _fx.TABLES:
                cur.execute("ANALYZE %s" % t["name"])
        if engine == "oracle":
            cur.execute("BEGIN DBMS_STATS.GATHER_SCHEMA_STATS(USER); END;")
        if engine != "mssql":
            raw.commit()
        cur.close()
    finally:
        c.close()


def extras_blocks(category, engine):
    """The blocks of ``extras/<category>.<engine>.sql``: ("sql", text) or ("loopback_link", NAME)."""
    path = FIXTURE_DIR / "extras" / ("%s.%s.sql" % (category, engine))
    if not path.exists():
        return []
    out, current = [], []
    for line in path.read_text(encoding="utf-8").splitlines() + ["/"]:
        if line.strip() != "/":
            current.append(line)
            continue
        lines, current = current, []
        while lines and lines[0].lstrip().startswith("--") and not LOOPBACK.match(lines[0].strip()):
            lines.pop(0)
        if not lines:
            continue
        found = LOOPBACK.match(lines[0].strip())
        if found:
            out.append(("loopback_link", found.group(1).upper()))
            continue
        text = "\n".join(lines).strip()
        if text:
            out.append(("sql", text))
    return out


# -- identity and sequence counters -------------------------------------------------------------------------------
# Identity and sequence values are not rolled back on any engine: a case that inserts into an identity table or reads
# NEXT VALUE FOR moves the counter for every later case of the run, on SQL Server too. The probe ran those cases on
# fresh objects (expect.mssql holds those values), so the check puts the counters back before such a case.

SEQUENCE_START = re.compile(r"(?is)\bCREATE\s+SEQUENCE\s+(\w+)\b[^;/]*?\bSTART\s+WITH\s+(-?\d+)")


def sequence_starts(category, engine):
    """{lower sequence name: START WITH} of the extras of a category (the Oracle catalogue keeps no start value)."""
    out = {}
    for kind, text in extras_blocks(category, engine):
        if kind == "sql":
            for name, start in SEQUENCE_START.findall(text):
                out[name.lower()] = int(start)
    return out


def counter_objects(engine, name):
    """Lower names of the identity tables and the sequences of database/user NAME."""
    queries = {
        "mssql": ["SELECT OBJECT_NAME(object_id) FROM sys.identity_columns WHERE OBJECTPROPERTY(object_id, "
                  "'IsUserTable') = 1", "SELECT name FROM sys.sequences"],
        "oracle": ["SELECT table_name FROM user_tab_identity_cols", "SELECT sequence_name FROM user_sequences"],
        "postgres": ["SELECT table_name FROM information_schema.columns WHERE table_schema = 'public' AND "
                     "(is_identity = 'YES' OR column_default LIKE 'nextval(%')",
                     "SELECT sequencename FROM pg_sequences WHERE schemaname = 'public'"],
    }[engine]
    c = _conn(engine, db_name(engine, name))
    cur = c.raw.cursor()
    try:
        out = set()
        for sql in queries:
            cur.execute(sql)
            out |= {str(row[0]).lower() for row in cur.fetchall()}
        if engine == "postgres":
            c.raw.rollback()
        return out
    finally:
        cur.close()


def reset_counters(engine, name, starts):
    """Put the identity columns of database/user NAME back to MAX + increment (the seed when the table is empty)
    and its sequences back to their start (``starts``: sequence_starts, for Oracle). Runs outside a case
    transaction; Oracle DDL commits at once (the private databases only)."""
    c = _conn(engine, db_name(engine, name))
    cur = c.raw.cursor()
    try:
        if engine == "mssql":
            cur.execute("SELECT QUOTENAME(SCHEMA_NAME(o.schema_id)) + '.' + QUOTENAME(o.name), QUOTENAME(i.name), "
                        "CAST(i.seed_value AS bigint), CAST(i.increment_value AS bigint), CAST(i.last_value AS "
                        "bigint) FROM sys.identity_columns i JOIN sys.objects o ON o.object_id = i.object_id "
                        "WHERE o.type = 'U'")
            for table, column, seed, step, last in cur.fetchall():
                if last is None:
                    continue  # never used: the next value is the seed
                cur.execute("DECLARE @m bigint = (SELECT MAX(%s) FROM %s); SET @m = COALESCE(@m, %d); "
                            "DBCC CHECKIDENT ('%s', RESEED, @m) WITH NO_INFOMSGS"
                            % (column, table, seed - step, table.replace("'", "''")))
            cur.execute("SELECT QUOTENAME(SCHEMA_NAME(schema_id)) + '.' + QUOTENAME(name) FROM sys.sequences")
            for (sequence,) in cur.fetchall():
                cur.execute("ALTER SEQUENCE %s RESTART" % sequence)
        elif engine == "oracle":
            cur.execute("SELECT table_name, column_name, generation_type FROM user_tab_identity_cols")
            for table, column, generation in cur.fetchall():
                cur.execute('ALTER TABLE "%s" MODIFY ("%s" GENERATED %s AS IDENTITY (START WITH LIMIT VALUE))'
                            % (table, column, "ALWAYS" if generation == "ALWAYS" else "BY DEFAULT"))
            cur.execute("SELECT sequence_name FROM user_sequences")
            for (sequence,) in cur.fetchall():
                if sequence.lower() in starts and not sequence.startswith("ISEQ$$"):
                    cur.execute('ALTER SEQUENCE "%s" RESTART START WITH %d' % (sequence, starts[sequence.lower()]))
        else:
            cur.execute("SELECT s.sequencename, s.start_value, s.increment_by, d.refobjid::regclass::text, a.attname "
                        "FROM pg_sequences s JOIN pg_class c ON c.relname = s.sequencename AND c.relkind = 'S' "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = s.schemaname "
                        "LEFT JOIN pg_depend d ON d.objid = c.oid AND d.classid = 'pg_class'::regclass "
                        "AND d.deptype IN ('a', 'i') LEFT JOIN pg_attribute a ON a.attrelid = d.refobjid "
                        "AND a.attnum = d.refobjsubid WHERE s.schemaname = 'public'")
            for sequence, start, step, table, column in cur.fetchall():
                if table and column:
                    cur.execute('SELECT setval(\'"%s"\', COALESCE(MAX("%s") + %d, %d), false) FROM %s'
                                % (sequence, column, step, start, table))
                else:
                    cur.execute('ALTER SEQUENCE "%s" RESTART' % sequence)
            c.raw.commit()
    except Exception:
        if engine == "postgres":
            c.raw.rollback()
        c.dirty = True
        raise
    finally:
        cur.close()


# -- Oracle DDL leftovers ------------------------------------------------------------------------------------------
# Oracle DDL commits at once, so a table, view, sequence or index that a case creates stays for the cases after it
# (SELECT INTO t_new1 of one case and CREATE TABLE t_new1 of another). The check drops what a DDL case created.

def oracle_objects(name):
    """{(object_type, object_name)} of the Oracle user NAME (tables, views, sequences, indexes)."""
    c = _conn("oracle", db_name("oracle", name))
    cur = c.raw.cursor()
    try:
        cur.execute("SELECT object_type, object_name FROM user_objects WHERE object_type IN "
                    "('TABLE', 'VIEW', 'SEQUENCE', 'INDEX')")
        return set(cur.fetchall())
    finally:
        cur.close()


def drop_new_oracle_objects(name, before):
    """Drop the objects of the Oracle user NAME that are not in ``before`` (oracle_objects); tables first (their
    indexes and identity sequences go with them). Returns the dropped names."""
    dropped = []
    order = {"TABLE": 0, "VIEW": 1, "SEQUENCE": 2, "INDEX": 3}
    for kind, obj in sorted(oracle_objects(name) - set(before), key=lambda item: (order[item[0]], item[1])):
        if obj.startswith("ISEQ$$") or obj.startswith("SYS_"):
            continue
        c = _conn("oracle", db_name("oracle", name))
        cur = c.raw.cursor()
        try:
            cur.execute('DROP %s "%s"%s' % (kind, obj, " CASCADE CONSTRAINTS PURGE" if kind == "TABLE" else ""))
            dropped.append(obj)
        except Exception as e:  # noqa: BLE001 -- an index that went with its table
            if "ORA-01418" not in str(e) and "ORA-02289" not in str(e) and "ORA-00942" not in str(e):
                raise
        finally:
            cur.close()
    return dropped


def load_extras(engine, name, category):
    """Run the extras of a category in database/user NAME (after load_fixture). Returns the number of blocks."""
    blocks = extras_blocks(category, engine)
    c = _Conn(engine, db_name(engine, name)).open()
    try:
        cur = c.raw.cursor()
        for kind, text in blocks:
            if kind == "loopback_link":
                if engine == "oracle":
                    c.raw.commit()
                    make_loopback_link(name, text)
                continue
            try:
                cur.execute(_split_oracle(text) if engine == "oracle" else text)
            except Exception as e:
                raise RuntimeError("extras %s.%s: %s -> %s" % (category, engine, " ".join(text.split())[:120],
                                                               _err_text(engine, e)))
        if engine != "mssql":
            c.raw.commit()
        cur.close()
    finally:
        c.close()
    return len(blocks)


def make_loopback_link(user, link):
    """Oracle database link LINK in USER that connects back to USER in the same database, with a new random
    password of USER (as the select probe set-up; never printed)."""
    user, link = valid_name(user).upper(), valid_name(link).upper()
    password = _random_password()
    admin = _admin_conn("oracle")
    cur = admin.cursor()
    try:
        cur.execute("GRANT CREATE DATABASE LINK TO %s" % user)
        cur.execute('ALTER USER %s IDENTIFIED BY "%s"' % (user, password))
    except Exception as e:
        raise RuntimeError("loopback link %s: %s" % (link, _err_text("oracle", e).replace(password, "***")))
    finally:
        cur.close()
        admin.close()
    service = config().get("ORA_SERVICE") or "XEPDB1"
    c = _Conn("oracle", user).open()
    cur = c.raw.cursor()
    try:
        cur.execute("SELECT COUNT(*) FROM user_db_links WHERE db_link = :l OR db_link LIKE :p", l=link, p=link + ".%")
        if cur.fetchone()[0]:
            cur.execute("DROP DATABASE LINK %s" % link)
        cur.execute("CREATE DATABASE LINK %s CONNECT TO %s IDENTIFIED BY \"%s\" USING 'localhost:1521/%s'"
                    % (link, user, password, service))
    except Exception as e:
        raise RuntimeError("loopback link %s: %s" % (link, _err_text("oracle", e).replace(password, "***")))
    finally:
        cur.close()
        c.close()
    del password


def fixture_digest(engine, name=None):
    """{table: [row_count, sha1 of normalised rows ordered by pk]} for the fixture tables in NAME."""
    import hashlib
    out = {}
    for t in _fx.TABLES:
        cols = ", ".join(c[0] for c in t["columns"])
        r = run(engine, "SELECT %s FROM %s ORDER BY %s" % (cols, t["name"], ", ".join(t["pk"])), db=name)
        if not r["ok"]:
            out[t["name"]] = ["error", r["error"]]
            continue
        h = hashlib.sha1(json.dumps(r["rows"], ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
        out[t["name"]] = [r["row_count"], h]
    return out


DIGEST_FILE = FIXTURE_DIR / "fixture_digest.json"


def verify_fixture(engines=ENGINES, name=DEFAULT_DB, log=None, exact=False):
    """True when the fixture tables of NAME hold the rows of the digest file (row counts for another name, unless
    ``exact``: a private fixture that the check built itself)."""
    ok = True
    expected = {}
    if DIGEST_FILE.exists():
        with open(DIGEST_FILE, encoding="utf-8") as fh:
            expected = json.load(fh)
    counts = _fx.row_counts()
    for eng in engines:
        d = fixture_digest(eng, name)
        for t, v in d.items():
            want = expected.get(eng, {}).get(t)
            good = v[0] == counts[t] and (want is None or list(want) == list(v)
                                          or (name.lower() != DEFAULT_DB and not exact))
            if not good:
                ok = False
            if log:
                log("%-8s %-12s rows=%-5s digest=%s %s" % (eng, t, v[0], v[1], "ok" if good else "CHANGED"))
    return ok


def build_fixture(engines=ENGINES, name=DEFAULT_DB):
    """Build the shared fixture NAME on fresh engines (throwaway containers only: run_tsql_engines.sh --containers)."""
    for eng in engines:
        _forget(eng, name)
        c = _admin_conn(eng)
        cur = c.cursor()
        try:
            if eng == "mssql":
                cur.execute("SELECT COUNT(*) FROM sys.databases WHERE name = '%s'" % name.lower())
            elif eng == "postgres":
                cur.execute("SELECT COUNT(*) FROM pg_database WHERE datname = %s", (name.lower(),))
            else:
                cur.execute("SELECT COUNT(*) FROM dba_users WHERE username = :u", u=name.upper())
            exists = cur.fetchone()[0] > 0
        finally:
            cur.close()
            c.close()
        if exists:
            raise ValueError("%s already exists on %s: build_fixture is for fresh engines only" % (name, eng))
        create_db(eng, name)
        load_fixture(eng, name)
    close_all()


def exists_db(engine, name):
    """True when database/user NAME answers a trivial query."""
    r = run(engine, "SELECT 1 FROM dual" if engine == "oracle" else "SELECT 1", db=name)
    return bool(r["ok"])


def server_versions():
    out = {}
    for eng, sql in (("mssql", "SELECT @@VERSION"), ("postgres", "SELECT version()"),
                     ("oracle", "SELECT banner_full FROM v$version")):
        r = run(eng, sql)
        out[eng] = " ".join(str(r["rows"][0][0]).split()) if r["ok"] and r["rows"] else r["error"]
    return out


def package_versions():
    import importlib.metadata as md
    pk = {}
    for p in ("sqlglot", "oracledb", "psycopg", "psycopg-binary", "pymssql"):
        try:
            pk[p] = md.version(p)
        except md.PackageNotFoundError:
            pk[p] = None
    pk["python"] = sys.version.split()[0]
    return pk
