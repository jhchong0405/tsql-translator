#!/usr/bin/env python3
"""Generate the finish cases of the date rules.

usage: python tools/tsql_dates_cases.py [--write] [--record] [--rerecord] [--list] [--only PREFIX]
                                        [--env-dir DIR] [--db-prefix NAME]

Each class of inputs that an earlier version got wrong (a NULL date in every CONVERT style, every fraction length of
every
date type, PARSE under every culture, ...) is a function here that makes one case per member of the class, from the
tables of ``tsql_dates.py`` where the rule has one. A case expects, per target, what its class row says: the SQL
Server rows (equal rows on the target), or a declared refusal (``refuse``). ``--write`` puts the cases into
``tools/tsql_dates_cases.json`` (ids ``t3r<round>_*``; a case keeps its recorded SQL Server result when its T-SQL and
check query did not change). ``--record`` runs every case without a result on SQL Server 2022 (``--rerecord``: every
case) in the private database ``<db-prefix>_dates`` (fixture and dates extras, as ``check_tsql_engines.py`` builds
it; ``--build-db`` builds it first on SQL Server) and writes ``mssql_result`` (and ``mssql_check`` for the check
query of a write) in the probe format. Then ``tools/tsql_corpus_from_probe.py`` adds the cases to
``tsql_corpus/dates.json`` and ``check_tsql_engines.py --only <ids>`` proves them on Oracle and PostgreSQL. Run it
with the probe venv (sqlglot 30.23.0, pymssql). The fixture is synthetic: no real data.
"""
import argparse
import json
import re
import sys
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOL_DIR))
sys.path.insert(1, str(TOOL_DIR / "tests" / "engines"))
CASES_FILE = TOOL_DIR / "tools" / "tsql_dates_cases.json"
ABOUT = ("Finish cases of the date rules (tools/tsql_corpus_from_probe.py adds them after the dates probe cases). "
         "mssql_result / mssql_check are the SQL Server 2022 results, written by tools/tsql_dates_cases.py --record.")
EQUAL = {}


def case(cid, tsql, rules, why, check=None, oracle=None, postgres=None, both=None, clock=False):
    """One case: ``oracle`` / ``postgres`` / ``both`` give the expectation of a target (refuse, warnings, known);
    an empty expectation means equal rows with SQL Server. ``clock``: the SQL Server result holds the date of the run
    (``--record`` writes that date as ``mssql_clock``; the engine harness compares the reference with the date of its
    own run)."""
    ora = dict(both or EQUAL, **(oracle or {}))
    pg = dict(both or EQUAL, **(postgres or {}))
    out = {"category": "dates", "id": cid, "tsql": tsql, "rules": sorted(set(rules)), "why": why,
           "expect": {"oracle": ora, "postgres": pg}}
    if check is not None:
        out["check"] = check
        out["mode"] = "write"
    if clock:
        out["clock"] = True
    return out


# -- B1: a NULL date in every CONVERT style ---------------------------------------------------------------------------

def b1_style_null_cases(tsql_dates):
    """Oracle || ignores NULL, so a style built with || gave '   ' for a NULL date. The class is every
    style of the D16 table on a NULL value of each date type (date, datetime2(3), datetime), also in IS NULL and
    COALESCE; non-NULL rows of the same columns keep their text."""
    out = []
    styles = sorted(set(tsql_dates.DATE_STYLES) | set(tsql_dates.TIME_STYLES) | set(tsql_dates.CLOCK_STYLES))
    for style in styles:
        date_ok = style not in tsql_dates.NO_DATE_STYLES
        cols = ["CONVERT(varchar(40), t, %d) AS b" % style, "CONVERT(varchar(40), dtm, %d) AS c" % style,
                "CASE WHEN CONVERT(varchar(40), t, %d) IS NULL THEN 1 ELSE 0 END AS tn" % style,
                "COALESCE(CONVERT(varchar(40), dtm, %d), 'no date') AS cz" % style]
        if date_ok:
            cols = ["CONVERT(varchar(40), d, %d) AS a" % style] + cols
        insert = ("INSERT INTO ev (id, d, t, dtm) VALUES (1, NULL, NULL, NULL)")
        out.append(case("b1_style_%03d_null" % style, insert, ["D16", "L01"],
                        "CONVERT style %d of a NULL date, datetime2(3) and datetime is NULL" % style,
                        check="SELECT id, %s FROM ev ORDER BY id" % ", ".join(cols)))
        if date_ok:
            out.append(case(
                "b1_style_%03d_date_rows" % style,
                "SELECT order_id, CONVERT(varchar(40), due_date, %d) AS a, CASE WHEN CONVERT(varchar(40), due_date, %d)"
                " IS NULL THEN 1 ELSE 0 END AS n FROM orders WHERE order_id IN (1001, 1002, 1008, 1016) ORDER BY "
                "order_id" % (style, style), ["D16"],
                "CONVERT style %d of a date column with NULL rows (orders 1008, 1016)" % style))
    out.append(case("b1_style_100_where_null",
                    "SELECT order_id FROM orders WHERE CONVERT(varchar(30), due_date, 100) IS NULL ORDER BY order_id",
                    ["D16"], "WHERE CONVERT(.., 100) IS NULL finds the NULL dates"))
    out.append(case("b1_style_109_coalesce",
                    "SELECT order_id, COALESCE(CONVERT(varchar(30), due_date, 109), 'no date') AS a FROM orders "
                    "WHERE order_id IN (1007, 1008) ORDER BY order_id", ["D16"],
                    "COALESCE over CONVERT(.., 109) of a NULL date gives the default"))
    return out


# -- F: the fraction of seconds in a date/time text, every length, every type, every context ---------------------------

ONE_ROW = "FROM calendar WHERE day_offset = 0"
# text forms of one moment (2024-02-10 09:30:00 + fraction); the ISO T form takes no ':' fraction
FORMS = {"ymd": "2024-02-10 09:30:00%s", "isot": "2024-02-10T09:30:00%s", "basic": "20240210 09:30:00%s",
         "time": "09:30:00%s", "mon": "Feb 10 2024 09:30:00%s", "mdy": "02/10/2024 09:30:00%s"}
DIGITS = "1234567895"
# time(6), not time(7): the Oracle time value is a text with every digit, but the SQL Server driver (pymssql) gives
# the reference time(7) with 6 digits, so a 7th digit would differ in the check and not in the value
FRACTION_TYPES = ["date", "datetime", "smalldatetime", "datetime2(0)", "datetime2(3)", "datetime2(6)", "datetime2",
                  "time(0)", "time(3)", "time(6)"]
# rounding edges: (text, why) -- once from all digits, a carry into the next second / day, the largest values
EDGES = [("2024-02-10 09:30:00.12349999", "datetime2(3) .123: no rounding to 7 digits first"),
         ("2024-02-10 09:30:00.49999995", "datetime2(0) :00, not :01"),
         ("2024-02-10 09:30:00.999999951", "datetime2(7) carries into the next second"),
         ("2024-02-10 23:59:59.999999951", "datetime2(7) carries into the next day; time stays 23:59:59.9999999"),
         ("2024-02-10 23:59:59.5", "time(0) stays 23:59:59; datetime2(0) is the next day"),
         ("9999-12-31 23:59:59.9995", "datetime2(3) stays at its largest value"),
         ("2024-02-10 09:30:00:5", "':5' is 5 milliseconds"),
         ("2024-02-10 09:30:00:12 PM", "milliseconds and PM")]


def _fraction(sep, length):
    return (sep + DIGITS[:length]) if length else ""


def _fraction_ok(tsql_dates, type_text, sep, length, form):
    """True when SQL Server reads the fraction (FRACTION_DIGITS / MILLI_DIGITS of tsql_dates)."""
    if length == 0:
        return True
    if sep == ":":
        return form != "isot" and length <= tsql_dates.MILLI_DIGITS
    new = not type_text.startswith(("datetime(", "smalldatetime")) and type_text not in ("datetime", "smalldatetime")
    return length <= tsql_dates.FRACTION_DIGITS["new" if new else "old"]


def fraction_cases(tsql_dates):
    """8 or 9 fraction digits gave a silent NULL or R50, and a text
    column with ':mmm' milliseconds gave NULL. The class: every fraction length (0 to 10 after '.', 1 to 4 after
    ':') x every text form x every date/time type, as a TRY_CAST literal, a CAST literal (R50 where SQL Server raises
    Msg 241), a text column (TRY_CAST, CAST and ISDATE) and the rounding edges; also a comparison, a V01 variable,
    an INSERT value and a DATEADD / DATEPART argument."""
    out = []
    for form, pattern in FORMS.items():
        for sep, lengths in ((".", range(0, 11)), (":", range(1, 5))):
            for length in lengths:
                text = pattern % _fraction(sep, length)
                tag = "%s_%s%d" % (form, "dot" if sep == "." else "ms", length)
                cols = ", ".join("TRY_CAST('%s' AS %s) AS c%d" % (text, t, i) for i, t in enumerate(FRACTION_TYPES))
                out.append(case("f_try_%s" % tag, "SELECT %s %s" % (cols, ONE_ROW), ["L01"],
                                "F: TRY_CAST of the text '%s' to every date/time type" % text))
                ok = [t for t in FRACTION_TYPES if _fraction_ok(tsql_dates, t, sep, length, form)]
                bad = [t for t in FRACTION_TYPES if t not in ok]
                if ok:
                    cols = ", ".join("CAST('%s' AS %s) AS c%d" % (text, t, i) for i, t in enumerate(ok))
                    out.append(case("f_cast_%s" % tag, "SELECT %s %s" % (cols, ONE_ROW), ["L01"],
                                    "F: CAST of the text '%s' to the types that read it" % text))
                if bad:
                    out.append(case("f_cast_bad_%s" % tag, "SELECT CAST('%s' AS %s) AS c %s" % (text, bad[0],
                                                                                                    ONE_ROW),
                                    ["L01"], "F: CAST of '%s' to %s is Msg 241 on SQL Server" % (text, bad[0]),
                                    both={"refuse": "R50"}))
                cols = ", ".join("TRY_CAST(s AS %s) AS c%d" % (t, i) for i, t in enumerate(FRACTION_TYPES))
                out.append(case("f_col_%s" % tag, "INSERT INTO samples (id, s) VALUES (90, '%s')" % text,
                                ["D17", "D20"], "F: a text column '%s' to every type, and ISDATE" % text,
                                check="SELECT id, %s, ISDATE(s) AS i FROM samples WHERE id = 90" % cols))
                strict = ok[-1] if ok else "datetime2(3)"
                if length in (0, 3, 8, 9, 10) or sep == ":":
                    out.append(case("f_colcast_%s" % tag, "INSERT INTO samples (id, s) VALUES (90, '%s')" % text,
                                    ["D17"], "F: CAST of a text column '%s' to %s (an error where SQL Server raises)"
                                    % (text, strict), check="SELECT id, CAST(s AS %s) AS c, CAST(s AS datetime2(3)) AS "
                                    "d FROM samples WHERE id = 90" % strict))
    for i, (text, why) in enumerate(EDGES):
        cols = ", ".join("TRY_CAST('%s' AS %s) AS c%d" % (text, t, j) for j, t in enumerate(FRACTION_TYPES))
        out.append(case("f_edge%d" % i, "SELECT %s %s" % (cols, ONE_ROW), ["L01"], "F edge: %s" % why))
        cols = ", ".join("TRY_CAST(s AS %s) AS c%d" % (t, j) for j, t in enumerate(FRACTION_TYPES))
        expect = {}
        if "M" in text:  # W10: a text column with AM/PM does not convert (NULL), a declared difference
            expect = {"known": "W10: a text column with AM/PM does not convert"}
        # A text column rounding past 9999-12-31 23:59:59 keeps the largest value on both targets, as SQL Server
        out.append(case("f_coledge%d" % i, "INSERT INTO samples (id, s) VALUES (90, '%s')" % text, ["D17"],
                        "F edge on a text column: %s" % why,
                        check="SELECT id, %s FROM samples WHERE id = 90" % cols, both=expect))
    nine = "2024-02-10 09:30:00.123456789"
    out += [
        case("f_cmp_nine", "SELECT cal_date, dt2 FROM calendar WHERE dt2 < '2024-02-10 09:30:00.12345678' AND "
             "day_offset BETWEEN -40 AND 10 ORDER BY cal_date", ["L01"], "F: a comparison with 8 fraction digits"),
        case("f_cmp_ms", "SELECT order_id FROM orders WHERE ordered_at = '2024-06-30 08:15:30:500' ORDER BY "
             "order_id", ["L01"], "F: a comparison with ':mmm' milliseconds"),
        case("f_v01_nine", "DECLARE @a datetime2 = '%s'; DECLARE @b datetime2(3) = '2024-02-10 09:30:00.12349999';"
             " DECLARE @c time(0) = '23:59:59.5'; SELECT @a AS a, @b AS b, @c AS c %s" % (nine, ONE_ROW),
             ["L01", "V01"], "F: V01 date variables with 8 and 9 fraction digits (parse_literal)"),
        case("f_insert_nine", "INSERT INTO ev (id, d, t, dtm) VALUES (1, '%s', '%s', '2024-02-10 09:30:00')"
             % (nine, "2024-02-10 09:30:00.12349999"), ["L01"], "F: INSERT values with 8 and 9 fraction digits",
             check="SELECT id, d, t, dtm FROM ev ORDER BY id"),
        case("f_insert_ms", "INSERT INTO ev (id, d, t, dtm) VALUES (1, '2024-02-10 09:30:00:5', "
             "'2024-02-10 09:30:00:12', NULL)", ["L01"], "F: INSERT values with ':mmm' milliseconds (the Oracle "
             "DATE storage of the datetime column ev.dtm keeps no fraction, so dtm is NULL here)",
             check="SELECT id, d, t, dtm FROM ev ORDER BY id"),
        case("f_dateadd_text", "SELECT DATEADD(day, 1, '2024-02-29 23:59:59.999') AS a, DATEADD(minute, 1, "
             "'2024-02-29 10:00:00.002') AS b, DATEPART(millisecond, '%s') AS c, DATEPART(microsecond, '%s') AS d %s"
             % (nine, nine, ONE_ROW), ["L01", "D02", "D03", "D06"],
             "DATEADD converts its text to datetime (1/300 s), DATEPART to datetime2(7)"),
        case("f_dateadd_text_range", "SELECT DATEADD(day, 1, '1700-01-01') AS a %s" % ONE_ROW, ["L01", "D03"],
             "F: DATEADD of a text before 1753 is Msg 242", both={"refuse": "R50"}),
    ]
    return out


# -- D19: PARSE / TRY_PARSE under every culture ------------------------------------------------------------------

PARSE_TEXTS = [
    "2024-02-03", "2024/02/03", "2024.02.03", "2024-2-3", "2024-02/03", "20240203", "03/02/2024", "3/2/2024",
    "03-02-2024", "03.02.2024", "3.2.2024", "3/2/24", "03/02/29", "03/02/30", "03/02/49", "03/02/50", "13/02/2024",
    "02/13/2024", "31/12/2024", "12/31/2024", "Feb 3 2024", "feb 3 2024", "FEB 3 2024", "Feb. 3 2024", "Sep 3 2024",
    "Sept 3 2024", "Febr 3 2024", "3 Feb 2024", "3-Feb 2024", "03-Feb-2024", "February 3, 2024", "3 February 2024",
    "2024 Feb 3", "Feb 3 24", "3 Feb 24", "Feb 3, 24", "Saturday, February 3, 2024", "Feb 2024", "2024-02", "02/2024",
    "Feb 3", "3/2", "2024-02-03T10:30:00", "2024/02/03T10:30", "2024-02-03T10:30", "2024-02-03T10", "2024-02-03 10",
    "2024-02-03 10:30:00", "2024-02-03 10:30", "2024-02-03 9:5", "2024-02-03  10:30", "2024-02-03 10:30:00.",
    "2024-02-03 10:30:00.5", "2024-02-03 10:30:00.1234567", "2024-02-03 10:30:00.12349999",
    "2024-02-03 10:30:00.123456789", "2024-02-03 10:30:00.12345678901", "2024-02-03 10:30:00.99999995",
    "2024-02-03 10:30:00.9999999", "2024-02-03 10:30 PM", "2024-02-03 10:30:00 AM", "2024-02-03 10 PM",
    "2024-02-03 22:30:00:123", "03/02/2024 10:30", "03/02/2024 10:30:15 PM", "03/02/2024T10:30",
    "Feb 3 2024 10:30:00.5",
    "3 Feb 2024 22:30", "13:45", "10:30 PM", "12:30 AM", "0:30 AM", "13:00 PM", "", "   ", "  2024-02-03  ", "2024",
    "202402", "123", "abc", "February", "now", "-", "2024-02-30", "2024-13-01", "2024-02-03 24:00", "2024-02-03Z",
    "2024-02-03T10:30:00Z", "2024-02-03T10:30:00+08:00", "0001-01-01", "1752-12-31", "1/1/0001", "9999-12-31",
    "9999-12-31 23:59:59.99999995"]
PARSE_TYPES = ["date", "datetime", "datetime2(3)", "datetime2", "time(3)"]
PARSE_CONTEXTS = [("us", "", None), ("gb", "SET LANGUAGE british; ", None), ("enus", "", "en-US"),
                  ("engb", "", "en-GB")]


def _parse_outcome(tsql_dates, text, order, type_text):
    """'value', 'null' or 'refuse' of a PARSE literal (the NET_FORMS table of tsql_dates)."""
    kind = type_text.split("(")[0]
    try:
        moment = tsql_dates.net_parse(text, order, kind)
    except tsql_dates.NetRefused:
        return "refuse"
    if moment is None:
        return "null"
    digits = int(type_text[type_text.index("(") + 1:-1]) if "(" in type_text else {"datetime": 3}.get(kind, 7)
    return "value" if tsql_dates.fit(moment, kind, digits) is not None else "null"


CLOCK_TEXT = re.compile(r"^\s*\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:\s*[AP]M)?\s*$", re.I)


def _clock(text, types):
    """True for a case whose SQL Server result holds the date of the run: a time-only text parsed to a type with a
    date part."""
    return bool(CLOCK_TEXT.match(text)) and any(not t.startswith("time") for t in types)


def _column_branch(tsql_dates, text, order, kind):
    """The branch kind of the PARSE column parse for ``text``, or None (the target raises: fail closed)."""
    import re
    s = text.strip(" ")
    if s == "":
        return "null"
    for rx, branch in tsql_dates._net_branches(order, kind):
        if re.search(rx, s.upper()):
            return branch
    return None


def parse_cases(tsql_dates):
    """PARSE / TRY_PARSE read yyyy-m-d under en-GB as year, day, month,
    and followed the CONVERT rules (yyyymmdd, '' and a time alone gave a value). The class: every text form of the
    measured .NET table (NET_FORMS) x every culture context (session us_english, session british, USING 'en-US',
    USING 'en-GB') x every date/time type, as a TRY_PARSE literal (the value, NULL, or R25 for a form that the table
    refuses), a PARSE literal (R50 where SQL Server raises), and a text column (TRY_PARSE; a form that the column
    parse does not reproduce raises on the target: KNOWN, fail closed), plus TRY_PARSE to smalldatetime."""
    out = []
    for n, text in enumerate(PARSE_TEXTS):
        q = text.replace("'", "''")
        for tag, prefix, culture in PARSE_CONTEXTS:
            order = "dmy" if tag in ("gb", "engb") else "mdy"
            using = " USING '%s'" % culture if culture else ""
            outcome = {t: _parse_outcome(tsql_dates, text, order, t) for t in PARSE_TYPES}
            ok = [t for t in PARSE_TYPES if outcome[t] != "refuse"]
            if ok:
                cols = ", ".join("TRY_PARSE('%s' AS %s%s) AS c%d" % (q, t, using, i) for i, t in enumerate(ok))
                out.append(case("p_try_%s_%02d" % (tag, n), "%sSELECT %s %s" % (prefix, cols, ONE_ROW),
                                ["D19"], "D19: TRY_PARSE of '%s' (%s) to every type that the table reads"
                                % (text, tag)))
            bad = [t for t in PARSE_TYPES if outcome[t] == "refuse"]
            if bad:
                out.append(case("p_refuse_%s_%02d" % (tag, n), "%sSELECT TRY_PARSE('%s' AS %s%s) AS c %s" % (
                    prefix, q, bad[0], using, ONE_ROW), ["D19"],
                    "D19: TRY_PARSE of '%s' (%s) to %s is a form that the table refuses" % (text, tag, bad[0]),
                    both={"refuse": "R25"}, clock=_clock(text, bad[:1])))
            if tag in ("us", "engb"):
                values = [t for t in PARSE_TYPES if outcome[t] == "value"]
                nulls = [t for t in PARSE_TYPES if outcome[t] == "null"]
                if values:
                    cols = ", ".join("PARSE('%s' AS %s%s) AS c%d" % (q, t, using, i) for i, t in enumerate(values))
                    out.append(case("p_parse_%s_%02d" % (tag, n), "SELECT %s %s" % (cols, ONE_ROW), ["D19"],
                                    "D19: PARSE of '%s' (%s)" % (text, tag)))
                if nulls:
                    out.append(case("p_parse_bad_%s_%02d" % (tag, n), "SELECT PARSE('%s' AS %s%s) AS c %s" % (
                        q, nulls[0], using, ONE_ROW), ["D19"], "D19: PARSE of '%s' (%s) to %s raises on SQL Server"
                        % (text, tag, nulls[0]), both={"refuse": "R50"}))
            if tag in ("us", "enus", "engb") and len(text) <= 40:
                kinds = ["date", "datetime2(3)", "time(3)"]
                branches = [_column_branch(tsql_dates, text, order, k.split("(")[0]) for k in kinds]
                cols = ", ".join("TRY_PARSE(s AS %s%s) AS c%d" % (k, using, i) for i, k in enumerate(kinds))
                expect = {}
                if any(b is None for b in branches):
                    expect = {"known": "fail closed: the PARSE column parse raises for a form it does not reproduce",
                          "known_error": "conversion"}
                out.append(case("p_col_%s_%02d" % (tag, n), "INSERT INTO samples (id, s) VALUES (90, '%s')" % q,
                                ["D19", "D17"], "D19: TRY_PARSE of a text column '%s' (%s)" % (text, tag),
                                check="SELECT id, %s FROM samples WHERE id = 90" % cols, both=expect,
                                clock=_clock(text, kinds)))
    # SQL Server gives the value
    out.append(case("p_smalldatetime", "SELECT TRY_PARSE('2024-02-03' AS smalldatetime) AS a %s" % ONE_ROW,
                    ["D19"], "D19: TRY_PARSE to smalldatetime gives the value (the range class is n3_*)"))
    return out


# -- D18: FORMAT under every culture context ------------------------------------------------------------------------

FORMAT_CONTEXTS = [("us", "", None), ("gb", "SET LANGUAGE british; ", None), ("enus", "", "en-US"),
                   ("engb", "", "en-GB"), ("engbcase", "", "EN-gb")]
FORMAT_CUSTOM = ["hh:mm tt", "h:mm:ss tt", "dd/MM/yyyy", "MMM d, yyyy", "dddd", "ddd", "MMMM", "yy", "tt",
                 "HH:mm:ss.fff", "M/d/yyyy", "d MMMM yyyy"]
FORMAT_ROWS = "FROM calendar WHERE day_offset BETWEEN -60 AND 10 ORDER BY cal_date"


def format_cases(tsql_dates):
    """FORMAT without a culture used en-US under SET LANGUAGE british, and the
    culture '' gave en-US where SQL Server raises Msg 9818. The class: every standard pattern of STANDARD_FORMATS
    and the culture-sensitive custom patterns x every culture context (session us_english, session british,
    'en-US', 'en-GB', 'EN-gb') x date, datetime2 and datetime values; the cultures '' and 'invariant' are R36."""
    out = []
    patterns = sorted(set(tsql_dates.STANDARD_FORMATS["us"]) | set(tsql_dates.STANDARD_FORMATS["gb"])) + FORMAT_CUSTOM
    for tag, prefix, culture in FORMAT_CONTEXTS:
        arg = ", '%s'" % culture if culture else ""
        for column in ("cal_date", "dt2", "dt"):
            # dt is an Oracle DATE (no fraction) where SQL Server keeps .997: no fraction pattern on it
            used = [p for p in patterns if not (column == "dt" and "f" in p)]
            cols = ", ".join("FORMAT(%s, '%s'%s) AS c%d" % (column, p, arg, i) for i, p in enumerate(used))
            out.append(case("fmt_%s_%s" % (tag, column), "%sSELECT cal_date, %s %s" % (prefix, cols, FORMAT_ROWS),
                            ["D18"], "D18: every FORMAT pattern of %s values (%s)" % (column, tag)))
    for culture in ("", "invariant"):
        out.append(case("fmt_culture_%s" % (culture or "empty"),
                        "SELECT FORMAT(cal_date, 'd', '%s') AS a %s" % (culture, ONE_ROW), ["D18"],
                        "D18: FORMAT culture '%s' raises Msg 9818 on SQL Server" % culture, both={"refuse": "R36"}))
    return out


# -- more classes: the SQL Server errors of the type table, DATEADD rounding, the exact datetime value, ... ------------

VALUES = {"date": "CAST('2024-02-10' AS date)", "datetime": "CAST('2024-02-10 13:45:10.997' AS datetime)",
          "smalldatetime": "CAST('2024-02-10 13:45:00' AS smalldatetime)",
          "datetime2(0)": "CAST('2024-02-10 13:45:10' AS datetime2(0))",
          "datetime2(2)": "CAST('2024-02-10 13:45:10.12' AS datetime2(2))",
          "datetime2(3)": "CAST('2024-02-10 13:45:10.123' AS datetime2(3))",
          "datetime2(6)": "CAST('2024-02-10 13:45:10.123456' AS datetime2(6))",
          "datetime2": "CAST('2024-02-10 13:45:10.1234567' AS datetime2)"}
PARTS = ["year", "quarter", "month", "dayofyear", "day", "week", "weekday", "hour", "minute", "second", "millisecond",
         "microsecond", "nanosecond"]
TRUNC_PARTS = ["year", "quarter", "month", "dayofyear", "day", "week", "iso_week", "hour", "minute", "second",
               "millisecond", "microsecond", "nanosecond"]


def _type_parts(type_text):
    return type_text.split("(")[0], (int(type_text[type_text.index("(") + 1:-1]) if "(" in type_text else
                                     {"datetime": 3, "datetime2": 7}.get(type_text, 0))


def silent_cases(tsql_dates):
    """The inputs that gave a silent wrong result in the date module, each as a class:
    Msg 9810 / 8114 / 281 / 8116 of the type table: DATEADD, DATETRUNC, CONVERT styles and ISDATE
    (DATEADD of a part finer than the datetime2 precision rounds; smalldatetime + seconds rounds to the minute),
    a datetime next to a datetime2, time or datetimeoffset value is its exact value: comparisons and CAST,
    ISDATE of a value, DATETIMEFROMPARTS milliseconds on the 1/300 s grid,
    CONVERT / CAST on the other side of a date literal, DATEDIFF of a
    datetimeoffset in UTC and FORMAT of a number with a date-like pattern."""
    out = []
    for type_text, value in VALUES.items():
        kind, digits = _type_parts(type_text)
        tag = type_text.replace("(", "").replace(")", "")
        ok, bad = [], []
        for part in PARTS:
            finest = tsql_dates.DATEADD_FINEST.get(kind)
            refused = (kind == "date" and part in tsql_dates.TIME_OF_DAY_PARTS) or \
                (finest is not None and tsql_dates._finer_than(part, finest, kind, digits))
            (bad if refused else ok).append(part)
        cols = ", ".join("DATEADD(%s, 1, %s) AS %s" % (p, value, p) for p in ok)
        out.append(case("x_dateadd_%s" % tag, "SELECT %s %s" % (cols, ONE_ROW), ["D02", "D03"],
                        "DATEADD of every part that SQL Server takes for %s" % type_text))
        for part in bad:
            out.append(case("x_dateadd_%s_%s" % (tag, part), "SELECT DATEADD(%s, 1, %s) AS a %s" % (
                part, value, ONE_ROW), ["D03"], "DATEADD(%s) of %s raises Msg 9810" % (part, type_text),
                both={"refuse": "R25"}))
        ok, bad = [], []
        for part in TRUNC_PARTS:
            refused = tsql_dates._finer_than(part, tsql_dates.DATETRUNC_FINEST.get(kind), kind, digits)
            (bad if refused else ok).append(part)
        if kind != "datetimeoffset":
            cols = ", ".join("DATETRUNC(%s, %s) AS %s" % (p, value, p) for p in ok)
            out.append(case("x_datetrunc_%s" % tag, "SELECT %s %s" % (cols, ONE_ROW), ["D12"],
                            "DATETRUNC of every part that SQL Server takes for %s" % type_text))
            for part in bad:
                out.append(case("x_datetrunc_%s_%s" % (tag, part), "SELECT DATETRUNC(%s, %s) AS a %s" % (
                    part, value, ONE_ROW), ["D12"], "DATETRUNC(%s) of %s raises Msg 9810" % (part, type_text),
                    both={"refuse": "R25"}))
        if kind in tsql_dates.ISDATE_VALUE_KINDS:
            out.append(case("x_isdate_%s" % tag, "SELECT ISDATE(%s) AS a %s" % (value, ONE_ROW), ["D20"],
                            "ISDATE of a %s value is 1" % type_text))
        else:
            out.append(case("x_isdate_%s" % tag, "SELECT ISDATE(%s) AS a %s" % (value, ONE_ROW), ["D20"],
                            "ISDATE of a %s value raises Msg 8116" % type_text,
                            both={"refuse": "R25"}))
    for style in sorted(tsql_dates.NO_DATE_STYLES):
        out.append(case("x_style_%03d_date" % style, "SELECT CONVERT(varchar(30), cal_date, %d) AS a %s" % (
            style, ONE_ROW), ["D16"], "CONVERT style %d of a date raises on SQL Server" % style,
            both={"refuse": "R25"}))
    out.append(case("x_isdate_time", "SELECT ISDATE(CAST('10:30' AS time)) AS a %s" % ONE_ROW, ["D20"],
                    "ISDATE of a time value raises Msg 8116", both={"refuse": "R25"}))
    out.append(case("x_isdate_dto", "SELECT ISDATE(SYSDATETIMEOFFSET()) AS a %s" % ONE_ROW, ["D20", "D01"],
                    "ISDATE of a datetimeoffset value raises Msg 8116", both={"refuse": "R25"}))
    out.append(case("x_isdate_columns", "SELECT order_id, ISDATE(order_date) AS a, ISDATE(CAST(order_date AS "
                    "smalldatetime)) AS b FROM orders ORDER BY order_id", ["D20"],
                    "ISDATE of datetime and smalldatetime columns"))
    # DATEADD rounding to the datetime2 precision (half up, also for a negative count)
    for type_text, part, counts in (("datetime2(0)", "millisecond", (499, 500, 600, -499, -500, -501, 1500)),
                                    ("datetime2(2)", "millisecond", (4, 5, -5, 994, 995)),
                                    ("datetime2(3)", "microsecond", (1499, 1500, -1500, -1501, 999500)),
                                    ("datetime2(6)", "nanosecond", (499, 500, -500, 1500))):
        cols = ", ".join("DATEADD(%s, %d, %s) AS c%d" % (part, n, VALUES[type_text], i) for i, n in enumerate(counts))
        out.append(case("x_dateadd_round_%s" % type_text.replace("(", "").replace(")", ""),
                        "SELECT %s %s" % (cols, ONE_ROW), ["D03"],
                        "DATEADD(%s) of a %s value rounds half up to the precision" % (part, type_text)))
    out.append(case("x_dateadd_round_columns",
                    "SELECT order_id, DATEADD(millisecond, 500, CAST(ordered_at AS datetime2(0))) AS a, "
                    "DATEADD(microsecond, 1500, CAST(ordered_at AS datetime2(3))) AS b, DATEADD(millisecond, -500, "
                    "CAST(ordered_at AS datetime2(0))) AS c, DATEADD(millisecond, 500, ordered_at) AS d FROM orders "
                    "ORDER BY order_id", ["D03", "D14"], "DATEADD rounding on datetime2 columns"))
    out.append(case("x_dateadd_sdt_round",
                    "SELECT order_id, DATEADD(second, 29, CAST(order_date AS smalldatetime)) AS a, DATEADD(second, 30, "
                    "CAST(order_date AS smalldatetime)) AS b, DATEADD(millisecond, 29999, CAST(order_date AS "
                    "smalldatetime)) AS c, DATEADD(millisecond, -30000, CAST(order_date AS smalldatetime)) AS d FROM "
                    "orders ORDER BY order_id", ["D03", "D14"],
                    "smalldatetime plus seconds or milliseconds is rounded to the minute"))
    # the exact datetime value next to datetime2, time and datetimeoffset values
    for i, other in enumerate(("CAST('2024-01-31 23:59:59.997' AS datetime)", "{ts '2024-01-31 23:59:59.997'}",
                               "CAST('2024-01-31 23:59:59.003' AS datetime)", "DATEADD(day, -1, CAST('2024-02-01 "
                               "23:59:59.997' AS datetime))")):
        out.append(case("x_exact_cmp%d" % i, "SELECT order_id FROM orders WHERE ordered_at <= %s ORDER BY "
                        "order_id" % other, ["D14", "L01"], "datetime2 <= a datetime (its exact value)"))
        out.append(case("x_exact_between%d" % i, "SELECT order_id FROM orders WHERE %s BETWEEN ordered_at AND "
                        "DATEADD(day, 1, ordered_at) ORDER BY order_id" % other, ["D14"],
                        "a datetime BETWEEN datetime2 values"))
    out.append(case("x_exact_v01", "DECLARE @to datetime = '2024-01-31 23:59:59.997'; DECLARE @from datetime = "
                    "'2023-12-31 23:59:59.997'; SELECT order_id FROM orders WHERE ordered_at > @from AND ordered_at "
                    "<= @to ORDER BY order_id", ["D14", "V01"], "datetime variables against a datetime2 column"))
    out.append(case("x_exact_cast", "SELECT CAST(CAST('2024-01-31 23:59:59.997' AS datetime) AS datetime2(7)) AS "
                    "a, CAST(CAST('2024-01-31 23:59:59.997' AS datetime) AS datetime2(4)) AS b, CAST(CAST("
                    "'2024-01-31 23:59:59.997' AS datetime) AS datetime2(3)) AS c, CAST(CAST('2024-01-31 23:59:59.003'"
                    " AS datetime) AS time(6)) AS d, CAST(CAST('2024-01-31 23:59:59.007' AS datetime) AS time(3)) AS e "
                    "%s" % ONE_ROW, ["D14", "D15"], "CAST of a datetime to datetime2(n) and time(n) is exact"))
    out.append(case("x_exact_columns", "SELECT order_id, CAST(order_date AS datetime2(7)) AS a, CAST(order_date "
                    "AS datetime2(4)) AS b, CAST(order_date AS time(6)) AS c FROM orders ORDER BY order_id",
                    ["D14", "D15"], "CAST of a datetime column (PostgreSQL timestamp(3)) is exact",
                    oracle={"known": "fixture: the Oracle DATE twin of a datetime column keeps no fraction"}))
    out.append(case("x_exact_column_cmp", "SELECT order_id FROM orders WHERE ordered_at = order_date ORDER BY "
                    "order_id", ["D14"], "a datetime2 column = a datetime column",
                    oracle={"known": "fixture: the Oracle DATE twin of a datetime column keeps no fraction"}))
    # Oracle 18c gives every CAST(<one expression> AS TIMESTAMP(n)) of a statement one precision (found by the
    # fraction class): the rules round by arithmetic, so precisions of one column side by side stay apart
    out.append(case("x_oracle_cast_precisions", "SELECT order_id, CAST(ordered_at AS datetime2(0)) AS a, "
                    "CAST(ordered_at AS datetime2(3)) AS b, DATEPART(microsecond, ordered_at) AS c, CAST(ordered_at AS "
                    "time(1)) AS d, CAST(ordered_at AS datetime2(6)) AS e FROM orders ORDER BY order_id",
                    ["D14", "D15", "D06"], "Oracle CAST merge: datetime2(0), datetime2(3), time(1) and DATEPART of "
                    "one column in one statement"))
    # DATETIMEFROMPARTS with a column as milliseconds
    out.append(case("x_fromparts_ms", "SELECT order_id, DATETIMEFROMPARTS(2024, 2, 10, 13, 45, 10, order_id - "
                    "1000) AS a, DATETIMEFROMPARTS(2024, 2, 10, 13, 45, 10, 1000 - (order_id - 1000)) AS b FROM orders "
                    "ORDER BY order_id", ["D11"], "DATETIMEFROMPARTS milliseconds go to the grid"))
    # a conversion on the other side of a date literal
    for i, form in enumerate(("CONVERT(date, dt)", "CAST(dt AS date)", "TRY_CONVERT(date, dt)", "CONVERT(datetime, "
                                                                                                "cal_date)")):
        out.append(case("x_cmp_conversion%d" % i, "SET DATEFORMAT dmy; SELECT cal_date FROM calendar WHERE %s = "
                        "'29/02/2024' ORDER BY cal_date" % form, ["L01", "D13", "D14"],
                        "%s = a dmy date text" % form))
    # DATEDIFF of a datetimeoffset value counts in UTC
    for part in ("year", "month", "day", "hour", "minute"):
        out.append(case("x_datediff_dto_%s" % part, "SELECT cal_date, DATEDIFF(%s, TODATETIMEOFFSET(dt2, "
                        "'+08:00'), dt2) AS a, DATEDIFF(%s, dt2 AT TIME ZONE 'Singapore Standard Time', dt2) AS b, "
                        "DATEDIFF(%s, dt2, TODATETIMEOFFSET(dt2, '-05:00')) AS c FROM calendar WHERE day_offset "
                        "BETWEEN -800 AND 10 ORDER BY cal_date" % (part, part, part), ["D05", "D22"],
                        "DATEDIFF(%s) of a datetimeoffset counts in UTC" % part,
                        postgres={"warnings": ["W26"]}))
    # FORMAT of a number with a date-like pattern goes to S16, never to a date TO_CHAR
    out.append(case("x_format_number_d", "SELECT product_id, FORMAT(product_id, 'D3') AS a FROM products WHERE "
                    "product_id IN (1, 2) ORDER BY product_id", ["D18", "S16"],
                    "FORMAT(int, 'D3') is a number pattern (S16 translates it)",
                    both={"skip": "needs S16 (P2): until it lands the NumberToStr fails loudly (check_tsql holds "
                                  "the translation)"}))
    return out


# -- reported inputs and open items, each as a class ----------------------------------------------------

STAMPS = "FROM pg_stamps"
STAMP_OPS = ("=", "<>", "<", "<=", ">", ">=")
# datetime2 and datetime values next to the PostgreSQL twin column (rows 2-4 sit around 299/300 s)
STAMP_DT2 = ("CAST('2024-05-01 10:23:45.996667' AS datetime2)", "CAST('2024-05-01 10:23:45.123456' AS datetime2(6))",
             "DATEADD(hour, -1, CAST('2024-05-01 11:23:45.996666' AS datetime2))")
STAMP_DT = ("{ts '2024-05-01 10:23:45.997'}", "CAST('2024-05-01 10:23:45.997' AS datetime)",
            "CAST('1999-12-31 23:59:59.997' AS datetime)")


def stamp_cases():
    """A PostgreSQL timestamp column holds microseconds, but the catalogue types it datetime; the
    rules moved its value to the 1/300 s grid in a comparison with a datetime2 value and in a CAST to datetime2 or
    time. The class: the PostgreSQL twin ``pg_stamps.write_date`` (SQL Server datetime2(6): the value the target
    stores) in every comparison operator with datetime2 values and with datetime values (converted exactly, as SQL
    Server does next to a datetime2), BETWEEN, a variable, a write, CAST to every datetime2(n) and time(n), DATEPART,
    DATEDIFF, datetimeoffset, a DATEADD of the column, and the derived forms (derived table, CTE, MAX, CASE, scalar
    subquery). A string literal with more than 3 fraction digits next to the column is read with the digits that the
    column
    stores (AO10, n1_text_micro)"""
    out = []
    for i, other in enumerate(STAMP_DT2 + STAMP_DT):
        for j, op in enumerate(STAMP_OPS):
            out.append(case("n1_cmp%d_%d" % (i, j), "SELECT id FROM pg_stamps WHERE write_date %s %s ORDER BY id"
                            % (op, other), ["D14", "L03"] if "{ts" in other else ["D14"],
                            "the PostgreSQL twin column %s %s (the stored microseconds)" % (op, other)))
        out.append(case("n1_rev%d" % i, "SELECT id FROM pg_stamps WHERE %s > write_date ORDER BY id" % other,
                        ["D14"], "%s > the PostgreSQL twin column" % other))
        out.append(case("n1_between%d" % i, "SELECT id FROM pg_stamps WHERE write_date BETWEEN %s AND DATEADD("
                        "year, 1, %s) ORDER BY id" % (other, other), ["D14", "D02"],
                        "the PostgreSQL twin column BETWEEN %s and a year later" % other))
    out += [
        case("n1_text_cmp", "SELECT id FROM pg_stamps WHERE write_date >= '2024-05-01 10:23:45.997' AND "
             "write_date < '2024-05-01 10:23:46' ORDER BY id", ["L01"],
             "a datetime text next to the PostgreSQL twin column keeps its value"),
        case("n1_text_micro", "SELECT id FROM pg_stamps WHERE write_date >= '2024-05-01 10:23:45.123456' "
             "ORDER BY id", ["L01"], "AO10: a text with 6 fraction digits next to the PostgreSQL twin column is read as the "
             "datetime2 of the stored digits"),
        case("n1_text_write", "UPDATE pg_stamps SET write_date = '2024-05-01 10:23:45.998001' WHERE id = 1",
             ["L01"], "an UPDATE SET text of the PostgreSQL twin column stores its value (no 1/300 s grid)",
             check="SELECT id, write_date FROM pg_stamps WHERE id = 1"),
        case("n1_text_insert", "INSERT INTO pg_stamps (id, s, write_date) VALUES (20, 'n', '2024-05-01 "
             "10:23:45.998')", ["L01"], "an INSERT text of the PostgreSQL twin column stores its value",
             check="SELECT id, write_date FROM pg_stamps WHERE id = 20"),
        case("n1_sysdatetime", "SELECT id FROM pg_stamps WHERE write_date < SYSDATETIME() AND write_date > "
             "DATEADD(year, -100, SYSDATETIME()) ORDER BY id", ["D14", "D01"],
             "the PostgreSQL twin column against SYSDATETIME()", both={"warnings": ["W08"]}),
        case("n1_variable", "DECLARE @t datetime2(6) = '2024-05-01 10:23:45.996667'; SELECT id FROM pg_stamps "
             "WHERE write_date >= @t ORDER BY id", ["D14", "V01"], "the PostgreSQL twin column against a datetime2 variable"),
        case("n1_dt_variable", "DECLARE @t datetime = '2024-05-01 10:23:45.997'; SELECT id FROM pg_stamps "
             "WHERE write_date >= @t ORDER BY id", ["D14", "V01"],
             "the PostgreSQL twin column against a datetime variable (its exact value)"),
        case("n1_update", "UPDATE pg_stamps SET s = 'x' WHERE write_date = CAST('2024-05-01 10:23:45.123456' AS "
             "datetime2)", ["D14"], "UPDATE .. WHERE the PostgreSQL twin column = a datetime2 value",
             check="SELECT id, s FROM pg_stamps ORDER BY id"),
        case("n1_update_dt", "UPDATE pg_stamps SET s = 'x' WHERE write_date >= CAST('2024-05-01 10:23:45.997' AS "
             "datetime)", ["D14"], "UPDATE .. WHERE the PostgreSQL twin column >= a datetime value (exact)",
             check="SELECT id, s FROM pg_stamps ORDER BY id"),
        case("n1_cast_dt2", "SELECT id, CAST(write_date AS datetime2) AS a, CAST(write_date AS datetime2(6)) AS b, "
             "CAST(write_date AS datetime2(5)) AS c, CAST(write_date AS datetime2(4)) AS d, CAST(write_date AS "
             "datetime2(3)) AS e, CAST(write_date AS datetime2(1)) AS f, CAST(write_date AS datetime2(0)) AS g, "
             "CONVERT(datetime2(2), write_date) AS h %s ORDER BY id" % STAMPS, ["D14"],
             "CAST of the PostgreSQL twin column to every datetime2(n) (rounded once from the stored value)"),
        case("n1_cast_time", "SELECT id, CAST(write_date AS time) AS a, CAST(write_date AS time(6)) AS b, "
             "CAST(write_date AS time(4)) AS c, CAST(write_date AS time(3)) AS d, CAST(write_date AS time(1)) AS e, "
             "CAST(write_date AS time(0)) AS f %s ORDER BY id" % STAMPS, ["D15"],
             "CAST of the PostgreSQL twin column to every time(n)"),
        case("n1_parts", "SELECT id, DATEPART(microsecond, write_date) AS a, DATEPART(millisecond, write_date) AS "
             "b, DATEDIFF(microsecond, write_date, CAST('2024-05-01 10:23:46' AS datetime2)) AS c, DATEDIFF(millisecond,"
             " CAST('2024-05-01 10:23:45' AS datetime2), write_date) AS d %s WHERE id <> 5 AND id <> 9 ORDER BY id"
             % STAMPS, ["D05", "D06"], "DATEPART and DATEDIFF of the PostgreSQL twin column"),
        case("n1_dateadd_cmp", "SELECT id FROM pg_stamps WHERE DATEADD(hour, 1, write_date) > CAST('2024-05-01 "
             "11:23:45.996666' AS datetime2) AND DATEADD(day, -1, write_date) < CAST('2024-05-01 00:00:00' AS "
             "datetime2) ORDER BY id", ["D03", "D14"], "a DATEADD of the PostgreSQL twin column keeps the stored value"),
        case("n1_dateadd_cast", "SELECT id, CAST(DATEADD(minute, 1, write_date) AS datetime2(6)) AS a, CAST("
             "DATEADD(month, 1, write_date) AS time(6)) AS b %s ORDER BY id" % STAMPS, ["D02", "D03", "D14", "D15"],
             "CAST of a DATEADD of the PostgreSQL twin column"),
        case("n1_derived", "SELECT id FROM (SELECT id, write_date AS w FROM pg_stamps) AS x WHERE w = CAST("
             "'2024-05-01 10:23:45.123456' AS datetime2) ORDER BY id", ["D14"],
             "a derived-table column of the PostgreSQL twin column"),
        case("n1_cte", "WITH x AS (SELECT id, write_date AS w FROM pg_stamps) SELECT id, CAST(w AS datetime2(6)) "
             "AS a FROM x WHERE w > CAST('2024-05-01 10:23:45.996666' AS datetime2) ORDER BY id", ["D14"],
             "a CTE column of the PostgreSQL twin column"),
        case("n1_aggregate", "SELECT CAST(MAX(write_date) AS datetime2(6)) AS a, CAST(MIN(write_date) AS time(6)) "
             "AS b, COUNT(CASE WHEN write_date > CAST('2024-05-01 10:23:45.996666' AS datetime2) THEN 1 END) AS c "
             "FROM pg_stamps WHERE id < 5", ["D14", "D15"], "MAX, MIN and CASE over the PostgreSQL twin column"),
        case("n1_case", "SELECT id, CAST(CASE WHEN id > 1 THEN write_date END AS datetime2(6)) AS a, CAST(COALESCE"
             "(write_date, write_date) AS time(6)) AS b %s ORDER BY id" % STAMPS, ["D14", "D15"],
             "CASE and COALESCE of the PostgreSQL twin column"),
        case("n1_subquery", "SELECT id FROM pg_stamps WHERE CAST('2024-05-01 10:23:45.996667' AS datetime2) = "
             "(SELECT MAX(write_date) FROM pg_stamps WHERE id < 4) ORDER BY id", ["D14"],
             "a scalar subquery over the PostgreSQL twin column against a datetime2 value"),
        case("n1_dto", "SELECT id, CAST(write_date AS datetimeoffset) AS a, TODATETIMEOFFSET(write_date, '+08:00') "
             "AS b %s WHERE id <> 5 AND id <> 9 ORDER BY id" % STAMPS, ["D22"],
             "the PostgreSQL twin column to datetimeoffset", postgres={"warnings": ["W26"]}),
    ]
    return out


# the fraction digits of a PARSE text (.NET rounds to 7 digits, then SQL Server to the type: datetime and
# smalldatetime through SqlDateTime, the 1/300 s grid) and the smalldatetime range (Msg 6521, also for TRY_PARSE)
NET_FRACTIONS = [
    ("2024-02-03 10:30:00.0016", "datetime .000: one rounding to the grid, not 3 digits first"),
    ("2024-02-03 10:30:00.0016666", "datetime .000 (0.49998 of a grid step)"),
    ("2024-02-03 10:30:00.00166666", ".NET rounds to .0016667 first: datetime .003"),
    ("2024-02-03 10:30:00.0016667", "datetime .003"),
    ("2024-02-03 10:30:00.0049999", "datetime .003"), ("2024-02-03 10:30:00.005", "datetime .007"),
    ("2024-02-03 23:59:59.99999995", ".NET carries into the next day: date 2024-02-04"),
    ("2024-02-03 23:59:59.99999994", "date stays 2024-02-03"),
    ("2024-02-03 10:30:29.998", "smalldatetime 10:30 (grid 29.997)"),
    ("2024-02-03 10:30:29.9985", "smalldatetime 10:31 (grid 30.000)"),
    ("2024-02-03 10:30:29.99833", "smalldatetime 10:30 (grid 29.997)"),
    ("2024-02-03 10:30:59.9999999", "datetime and smalldatetime carry into the next minute"),
    ("1900-01-01 00:00:00", "the smallest smalldatetime"), ("2079-06-06 23:59:29.998", "the largest smalldatetime"),
    ("1753-01-01 00:00:00.001", "the smallest datetime, grid .000"),
    ("9999-12-31 23:59:59.998", "datetime 23:59:59.997"),
    ("03/02/2024 10:30:00.0016", "mdy with 4 fraction digits"),
]
NET_OUT_OF_RANGE = [("2079-06-06 23:59:30", "smalldatetime rounds past 2079-06-06: Msg 6521"),
                    ("1899-12-31 23:59:29.998", "smalldatetime before 1900: Msg 6521"),
                    ("1899-12-31 23:59:59", "smalldatetime rounds up to 1900-01-01 00:00")]
NET_TYPES = ["date", "datetime", "datetime2(3)", "datetime2", "time(3)", "time(6)"]


def net_parse_cases(tsql_dates):
    """PARSE / TRY_PARSE of a text column AS datetime rounded twice on PostgreSQL (3
    digits, then the grid), and AS date it lost the .NET carry into the next day. N3: TRY_PARSE to smalldatetime was
    refused (SQL Server gives a value). The class: texts with 4 to 8 fraction digits around the grid steps, the
    carries, the smalldatetime range x every date/time type, as a text column (TRY_PARSE and PARSE) and as a literal;
    smalldatetime alone in its own query, because SQL Server raises Msg 6521 for a smalldatetime out of range also in
    TRY_PARSE."""
    out = []
    for n, (text, why) in enumerate(NET_FRACTIONS):
        cols = ", ".join("TRY_PARSE(s AS %s USING 'en-US') AS c%d" % (t, i) for i, t in enumerate(NET_TYPES))
        out.append(case("n2_col%02d" % n, "INSERT INTO samples (id, s) VALUES (90, '%s')" % text, ["D19", "D17"],
                        "TRY_PARSE of a text column '%s' to every type (%s)" % (text, why),
                        check="SELECT id, %s FROM samples WHERE id = 90" % cols))
        out.append(case("n2_colsdt%02d" % n, "INSERT INTO samples (id, s) VALUES (90, '%s')" % text,
                        ["D19", "D17"], "TRY_PARSE and PARSE of a text column '%s' to smalldatetime" % text,
                        check="SELECT id, TRY_PARSE(s AS smalldatetime USING 'en-US') AS a, PARSE(s AS smalldatetime) "
                              "AS b FROM samples WHERE id = 90"))
        cols = ", ".join("TRY_PARSE('%s' AS %s) AS c%d" % (text, t, i) for i, t in enumerate(NET_TYPES))
        out.append(case("n2_lit%02d" % n, "SELECT %s %s" % (cols, ONE_ROW), ["D19"],
                        "TRY_PARSE of the literal '%s' to every type" % text))
    for n, (text, why) in enumerate(NET_FRACTIONS + NET_OUT_OF_RANGE):
        moment = tsql_dates.net_parse(text, "mdy", "smalldatetime")
        raises = moment is not None and tsql_dates.fit(moment, "smalldatetime", 0) is None
        out.append(case("n3_litsdt%02d" % n, "SELECT TRY_PARSE('%s' AS smalldatetime) AS a %s" % (text, ONE_ROW),
                        ["D19"], "TRY_PARSE of '%s' AS smalldatetime %s" % (
                            text, "raises Msg 6521 (out of range, also in TRY_PARSE)" if raises else "(%s)" % why),
                        both={"refuse": "R50"} if raises else None))
    for n, (text, why) in enumerate(NET_OUT_OF_RANGE):
        out.append(case("n3_colrange%d" % n, "INSERT INTO samples (id, s) VALUES (90, '%s')" % text,
                        ["D19", "D17"], "TRY_PARSE of a text column '%s' AS smalldatetime (%s)" % (text, why),
                        check="SELECT id, TRY_PARSE(s AS smalldatetime) AS a FROM samples WHERE id = 90"))
    out += [
        case("n3_lit_values", "SELECT TRY_PARSE('2024-02-03' AS smalldatetime) AS a, TRY_PARSE('abc' AS "
             "smalldatetime) AS b, TRY_PARSE('' AS smalldatetime) AS c, PARSE('Feb 3 2024 10:30:29.999' AS "
             "smalldatetime USING 'en-US') AS d, TRY_PARSE('03/02/2024 10:30' AS smalldatetime USING 'en-GB') AS e %s"
             % ONE_ROW, ["D19"], "TRY_PARSE / PARSE literals to smalldatetime"),
        case("n3_parse_bad", "SELECT PARSE('abc' AS smalldatetime) AS a %s" % ONE_ROW, ["D19"],
             "PARSE of a text that .NET cannot read raises", both={"refuse": "R50"}),
        case("n3_col_rows", "SELECT id, TRY_PARSE(s AS smalldatetime) AS a FROM samples WHERE id IN (7, 8, 10, "
             "11, 12, 13, 22) ORDER BY id", ["D19", "D17"], "TRY_PARSE of the samples text column to smalldatetime",
             both={"known": "fail closed: the PARSE column parse raises for a form it does not reproduce",
                          "known_error": "conversion"}),
    ]
    return out


def reported_input_cases():
    """The other reported inputs (N5 a literal that rounds past 9999-12-31; N9 the PostgreSQL comparison of a
    datetime with a datetime2 value at the 6-digit cut) and the open items that stay in
    this module (F3 run-time overflow, F4 a text next to a date in COALESCE/ISNULL, F6 styles 22/24/25, AO7 DATEPART
    of a TIME on Oracle, AO8 CONVERT of a TIME on Oracle)."""
    out = []
    # a comparison literal whose 7-digit rounding passes 9999-12-31 23:59:59 (SQL Server keeps the largest value)
    for i, (column, op, text) in enumerate((("ordered_at", "<", "9999-12-31 23:59:59.99999999"),
                                            ("ordered_at", "<", "9999-12-31 23:59:59.99999995"),
                                            ("dt2", "<=", "9999-12-31 23:59:59.999999951"),
                                            ("dt2", "<", "9999-12-31 23:59:59.999999951"))):
        table = "orders" if column == "ordered_at" else "calendar"
        key = "order_id" if column == "ordered_at" else "cal_date"
        expect = {"warnings": ["W09"]} if op == "<" else {}
        if column == "dt2" and op == "<":
            expect["known"] = ("W09: no microsecond lies above 9999-12-31 23:59:59.9999999, so PostgreSQL cuts the "
                               "literal and leaves out a datetime2(6) value of 23:59:59.999999")
        out.append(case("n5_cmp%d" % i, "SELECT %s FROM %s WHERE %s %s '%s' AND %s IS NOT NULL ORDER BY %s" % (
            key, table, column, op, text, column, key), ["L01"],
            "%s %s '%s' (the literal rounds past the largest datetime2(7) value)" % (column, op, text),
            postgres=expect))
    # the 7th fraction digit of a comparison literal on PostgreSQL: the microsecond below or above (no W09)
    for i, op in enumerate(STAMP_OPS[2:]):
        out.append(case("n5_bound%d" % i, "SELECT id FROM pg_stamps WHERE write_date %s '2024-05-01 "
                        "10:23:45.1234561' ORDER BY id" % op, ["L01"],
                        "a 7-digit literal %s a microsecond value" % op))
    out.append(case("n5_bound_between", "SELECT id FROM pg_stamps WHERE write_date BETWEEN '2024-05-01 "
                    "10:23:45.1234559' AND '2024-05-01 10:23:45.9966669' ORDER BY id", ["L01"],
                    "7-digit BETWEEN bounds next to microsecond values"))
    out.append(case("n5_forms", "SELECT CASE WHEN CAST('9999-12-31 23:59:59.999' AS datetime2(3)) < '9999-12-31 "
                    "23:59:59.99999999' THEN 1 ELSE 0 END AS a, DATEPART(year, '9999-12-31 23:59:59.99999999') AS b, "
                    "CAST('9999-12-31 23:59:59.99999999' AS datetime2(3)) AS c %s" % ONE_ROW, ["L01", "D06", "D14"],
                    "the other literal forms of a text past the largest value", postgres={"warnings": ["W09"]}))
    # datetime (k/300 s) against datetime2(6) values at the 6-digit cut, every operator, both sides
    values = ("2024-05-01 10:23:45.996666", "2024-05-01 10:23:45.996667", "2024-05-01 10:23:45.997",
              "2024-05-01 10:23:45.01", "2024-05-01 10:23:45.009999", "2024-05-01 10:23:45.010001")
    for i, value in enumerate(values):
        dt = "{ts '2024-05-01 10:23:45.010'}" if ".0" in value[19:22] else "{ts '2024-05-01 10:23:45.997'}"
        v = "CAST('%s' AS datetime2(6))" % value
        cols = ["CASE WHEN %s %s %s THEN 1 ELSE 0 END AS c%d" % (v, op, dt, j) for j, op in enumerate(STAMP_OPS)]
        cols += ["CASE WHEN %s %s %s THEN 1 ELSE 0 END AS r%d" % (dt, op, v, j) for j, op in enumerate(STAMP_OPS)]
        cols += ["CASE WHEN %s BETWEEN %s AND %s THEN 1 ELSE 0 END AS b0" % (v, dt, dt),
                 "CASE WHEN %s BETWEEN %s AND %s THEN 1 ELSE 0 END AS b1" % (dt, v, v)]
        out.append(case("n9_cmp%d" % i, "SELECT %s %s" % (", ".join(cols), ONE_ROW), ["D14", "L03"],
                        "datetime2(6) %s against the datetime %s, every operator" % (value, dt)))
    # a text next to a date value in COALESCE, ISNULL, NULLIF, IIF and CASE takes the date type
    out += [
        case("f4_coalesce", "SELECT order_id, COALESCE(due_date, '1900-01-01') AS a, ISNULL(due_date, '2024-02-29')"
             " AS b, COALESCE(ordered_at, '20240229 10:00:00.1234567') AS d FROM orders ORDER BY order_id", ["L01"],
             "COALESCE / ISNULL of a date column and a date text (datetime2(6): the text rounds to 6 digits)"),
        case("f4_coalesce_dt", "SELECT order_id, ISNULL(order_date, '2024-02-29 10:00:00.998') AS c, ISNULL("
             "order_date, '2024-02-29 10:00') AS e FROM orders ORDER BY order_id", ["L01"],
             "ISNULL of a datetime column and a text with a fraction (1/300 s)",
             oracle={"known": "fixture: the Oracle DATE twin of a datetime column keeps no fraction"}),
        case("f4_case", "SELECT order_id, CASE WHEN due_date IS NULL THEN '1900-01-01' ELSE due_date END AS a, "
             "IIF(due_date IS NULL, '2024-02-29', due_date) AS b, NULLIF(due_date, '2024-03-15') AS c FROM orders "
             "ORDER BY order_id", ["L01"], "CASE, IIF and NULLIF of a date column and a date text"),
        case("f4_bad_text", "SELECT order_id, COALESCE(due_date, 'n/a') AS a FROM orders ORDER BY order_id",
             ["L01"], "a text that SQL Server cannot convert to the date (Msg 241)"),
        case("f4_where", "SELECT order_id FROM orders WHERE ISNULL(due_date, '1900-01-01') < '2024-03-01' ORDER BY "
             "order_id", ["L01"], "ISNULL with a date text in WHERE"),
    ]
    # CONVERT styles 22, 24 and 25
    out.append(case("f6_styles", "SELECT cal_date, CONVERT(varchar(30), dt, 22) AS a, CONVERT(varchar(30), dt, 24) "
                    "AS b, CONVERT(varchar(30), dt, 25) AS c, CONVERT(varchar(30), dt2, 22) AS d, CONVERT(varchar(30), "
                    "dt2, 24) AS e, CONVERT(varchar(30), dt2, 25) AS f, CONVERT(varchar(30), cal_date, 22) AS g, "
                    "CONVERT(varchar(30), cal_date, 25) AS h %s" % FORMAT_ROWS, ["D16"], "CONVERT styles 22, 24 "
                    "and 25 of datetime, datetime2 and date values",
                    oracle={"known": "fixture: the Oracle DATE twin of a datetime column keeps no fraction"}))
    # style 24 of a date (Msg 8114) and a NULL date in styles 22, 24, 25: the B1 and F3 classes take the new styles
    # AO7 / AO8: a TIME value on Oracle (a text there) in DATEPART, DATENAME and CONVERT
    out.append(case("ao7_datepart_time", "SELECT DATEPART(hour, CAST('10:30:15.1234567' AS time)) AS a, DATEPART("
                    "minute, CAST(dt2 AS time)) AS b, DATEPART(second, CAST(dt2 AS time(0))) AS c, DATEPART(millisecond,"
                    " CAST('10:30:15.1234567' AS time)) AS d, DATEPART(microsecond, CAST(dt2 AS time(6))) AS e, "
                    "DATENAME(hour, CAST(dt2 AS time)) AS f %s" % FORMAT_ROWS, ["D06", "D09", "D15"],
                    "AO7: DATEPART and DATENAME of a TIME value"))
    out.append(case("ao8_convert_time", "SELECT cal_date, CONVERT(varchar(30), CAST(dt2 AS time), 108) AS a, "
                    "CONVERT(varchar(30), CAST(dt2 AS time(3)), 114) AS b, CONVERT(varchar(30), CAST(dt2 AS time(0)), "
                    "8) AS c, CONVERT(varchar(30), CAST('10:30:15.123456' AS time), 14) AS d, CONVERT(varchar(30), "
                    "CAST(dt2 AS time(0)), 114) AS e, CONVERT(varchar(30), CAST(dt2 AS time(6)), 24) AS f %s"
                    % FORMAT_ROWS,
                    ["D16", "D15"], "AO8: CONVERT of a TIME value with the time styles"))
    # run-time errors of SQL Server that the targets would turn into a value
    out += [
        case("f3_dateadd_overflow", "SELECT DATEADD(year, 1, CAST('9999-06-01' AS datetime2)) AS a %s" % ONE_ROW,
             ["D02"], "DATEADD past 9999-12-31 raises Msg 517"),
        case("f3_dateadd_overflow_col", "SELECT cal_date, DATEADD(year, 8000, dt2) AS a FROM calendar WHERE "
             "day_offset BETWEEN -2 AND 2 ORDER BY cal_date", ["D02"], "DATEADD of a column past 9999 (Msg 517)"),
        case("f3_dateadd_overflow_text", "SELECT CONVERT(varchar(30), DATEADD(day, 1, CAST('9999-12-31' AS "
             "datetime2)), 120) AS a, CASE WHEN DATEADD(month, 1, CAST('9999-12-15' AS date)) > '2024-01-01' THEN 1 "
             "ELSE 0 END AS b %s" % ONE_ROW, ["D03", "D02", "D16"],
             "a DATEADD past 9999 in a text and in a comparison (no year 10000 on PostgreSQL)"),
        case("f3_dateadd_low", "SELECT DATEADD(year, -300, CAST('1900-06-01' AS datetime)) AS a %s" % ONE_ROW,
             ["D02"], "DATEADD of a datetime before 1753 raises Msg 517"),
        case("f3_dateadd_sdt", "SELECT DATEADD(year, 100, CAST('2000-01-01' AS smalldatetime)) AS a %s" % ONE_ROW,
             ["D02"], "DATEADD of a smalldatetime past 2079 raises Msg 517"),
        case("f3_dateadd_inside", "SELECT cal_date, DATEADD(year, -5, dt2) AS a, DATEADD(day, 30, cal_date) AS b, "
             "DATEADD(month, 1, CAST(cal_date AS smalldatetime)) AS c, DATEADD(year, 1, CAST(cal_date AS datetime)) AS d "
             "%s" % FORMAT_ROWS, ["D02", "D03"], "DATEADD inside the type ranges keeps its value (the guard adds 0)"),
        case("f3_datediff_overflow", "SELECT DATEDIFF(second, '1900-01-01', '2024-01-01') AS a %s" % ONE_ROW,
             ["D05"], "DATEDIFF(second) past the int range raises Msg 535"),
        case("f3_datediff_ok", "SELECT DATEDIFF(second, '1960-01-01', '2024-01-01') AS a, DATEDIFF_BIG(second, "
             "'1900-01-01', '2024-01-01') AS b, DATEDIFF(millisecond, dt2, DATEADD(day, 20, dt2)) AS c FROM calendar "
             "WHERE day_offset = 0", ["D05"], "DATEDIFF values inside the int range, and DATEDIFF_BIG"),
    ]
    # realistic queries with many converted columns stay below the size limit
    cols = ", ".join("TRY_CONVERT(datetime, s, 103) AS c%d" % i for i in range(9))
    out.append(case("n4_many_convert", "SELECT id, %s FROM samples WHERE id IN (7, 9, 13) ORDER BY id" % cols,
                    ["D17"], "9 x TRY_CONVERT(datetime, text column, 103) in one query", both={"warnings": ["W10"]}))
    cols = ", ".join("TRY_CAST(s AS time(0)) AS c%d" % i for i in range(6))
    out.append(case("n4_many_time", "SELECT id, %s FROM samples WHERE id IN (7, 12, 13) ORDER BY id" % cols,
                    ["D17"], "6 x TRY_CAST(text column AS time(0)) in one query", both={"warnings": ["W10"]}))
    return out


def review_cases(tsql_dates):
    return stamp_cases() + net_parse_cases(tsql_dates) + reported_input_cases()


# -- D1 and D2 ---------------------------------------------------------------

MOMENTS = "FROM pg_moments"
# SET DATEFORMAT values whose datetime reading of yyyy-n-n is year, day, month and the controls that read it as
# year, month, day for every type; SET LANGUAGE british sets dmy
DAY_FIRST_FORMATS = ("dmy", "ydm", "dym")
MONTH_FIRST_FORMATS = ("mdy", "ymd", "myd")
V1_OPS = ("=", "<>", "<", "<=", ">", ">=")


def moment_cases():
    """A text next to a PostgreSQL timestamp column (6 stored
    digits, T-SQL type datetime) was read with the datetime2 rules, which read yyyy-n-n as year, month, day under every
    DATEFORMAT. SQL Server converts the text to the declared type datetime: under SET DATEFORMAT dmy, ydm and dym it
    reads yyyy-n-n (with -, / or .) as year, day, month. The class: the PostgreSQL twin ``pg_moments.dtm`` (SQL Server
    datetime, PostgreSQL timestamp, Oracle DATE; whole seconds) under the three DATEFORMATs and SET LANGUAGE british,
    in every context that converts a text to the type of the column (comparison operators on both sides, BETWEEN, IN,
    searched and simple CASE, COALESCE / ISNULL / IIF / NULLIF results, a derived-table, CTE and scalar-subquery
    value, a variable, UPDATE SET, INSERT VALUES of one and of many rows, UPDATE and DELETE .. WHERE, MERGE, INSERT ..
    SELECT), a text that only the datetime reading accepts (refused before) and one that only the datetime2
    reading accepts (SQL Server Msg 241). Controls: the same inputs under mdy, ymd and myd, the timestamp(3) column
    t3, the ISO T and yyyymmdd forms and dd/mm/yyyy. A text with more than 3 fraction digits next to the column is
    read with up to 9 digits (AO10: the stored digits; SQL Server datetime raises Msg 241): KNOWN on PG."""
    out = []
    for df in DAY_FIRST_FORMATS + MONTH_FIRST_FORMATS + ("british",):
        set_ = "SET LANGUAGE british;\n" if df == "british" else "SET DATEFORMAT %s;\n" % df
        day_first = df not in MONTH_FIRST_FORMATS
        p = "d1_%s_" % df
        why = "under %s" % ("SET LANGUAGE british (dmy)" if df == "british" else "SET DATEFORMAT " + df)
        out.append(case(p + "range", set_ + "SELECT id %s WHERE dtm >= '2024-02-03' AND dtm < '2024-03-03' ORDER BY id"
                        % MOMENTS, ["L01"], why + ": a yyyy-mm-dd range next to the PostgreSQL timestamp column"))
        out.append(case(p + "ops", set_ + "SELECT id, %s %s ORDER BY id" % (", ".join(
            ["CASE WHEN dtm %s '2024-02-03 10:00:00' THEN 1 ELSE 0 END AS c%d" % (op, i) for i, op in enumerate(V1_OPS)]
            + ["CASE WHEN '2024-03-02 10:00:00' %s dtm THEN 1 ELSE 0 END AS r%d" % (op, i)
               for i, op in enumerate(V1_OPS)]), MOMENTS), ["L01"],
            why + ": every comparison operator, the text on either side"))
        if df == "british":
            continue
        out.append(case(p + "sep", set_ + "SELECT id %s WHERE dtm >= '2024/02/03' AND dtm < '2024.03.03 00:00:00' ORDER "
                        "BY id" % MOMENTS, ["L01"], why + ": the / and . separators of yyyy-n-n"))
        out.append(case(p + "fraction", set_ + "SELECT id %s WHERE dtm < '2024-02-03 10:00:00.5' OR dtm >= '2024-%s "
                        "00:00:00.003' ORDER BY id" % (MOMENTS, "31-12" if day_first else "12-31"), ["L01"],
                        why + ": texts with a fraction"))
        out.append(case(p + "between", set_ + "SELECT id %s WHERE dtm BETWEEN '2024-01-12' AND '2024-%s' ORDER BY id"
                        % (MOMENTS, "31-12" if day_first else "12-31"), ["L01"], why + ": BETWEEN bounds"))
        out.append(case(p + "in", set_ + "SELECT id %s WHERE dtm IN ('2024-%s 13:45:10', '2024-%s 23:59:59') ORDER BY id"
                        % (MOMENTS, "29-02" if day_first else "02-29", "28-02" if day_first else "02-28"), ["L01"],
                        why + ": an IN list"))
        out.append(case(p + "only_dt", set_ + "SELECT id %s WHERE dtm = '2024-29-02 13:45:10' ORDER BY id" % MOMENTS,
                        ["L01"], why + ": a text that only the year, day, month reading accepts",
                        both=None if day_first else {"refuse": "R50"}))
        out.append(case(p + "only_dt2", set_ + "SELECT id %s WHERE dtm = '2024-02-29 13:45:10' ORDER BY id" % MOMENTS,
                        ["L01"], why + ": a text that only the year, month, day reading accepts (Msg 241 under a "
                        "day-first DATEFORMAT)", both={"refuse": "R50"} if day_first else None))
        out.append(case(p + "values", set_ + "SELECT id, CASE WHEN dtm < '2024-02-03' THEN 'before' ELSE 'after' END AS "
                        "k, CASE dtm WHEN '2024-02-03 10:00:00' THEN 1 ELSE 0 END AS m, ISNULL(dtm, '2024-02-03') AS a, "
                        "COALESCE(dtm, '2024-01-12 08:30') AS b, IIF(dtm IS NULL, '2024-02-03', dtm) AS c, NULLIF(dtm, "
                        "'2024-03-02 10:00:00') AS e %s ORDER BY id" % MOMENTS, ["L01"],
                        why + ": searched and simple CASE, ISNULL, COALESCE, IIF and NULLIF"))
        out.append(case(p + "derived", set_ + "SELECT id FROM (SELECT id, dtm AS w %s) AS x WHERE w >= '2024-02-03' AND "
                        "w < '2024-03-03' ORDER BY id" % MOMENTS, ["L01"], why + ": a derived-table column"))
        out.append(case(p + "cte", set_ + "WITH x AS (SELECT id, MAX(dtm) AS w %s GROUP BY id) SELECT id FROM x WHERE w "
                        ">= '2024-02-03' AND w < '2024-03-03' ORDER BY id" % MOMENTS, ["L01"],
                        why + ": a CTE column of MAX"))
        out.append(case(p + "subquery", set_ + "SELECT COUNT(*) AS n %s WHERE (SELECT MAX(dtm) %s WHERE id < 4) >= "
                        "'2024-03-02 10:00:01'" % (MOMENTS, MOMENTS), ["L01"], why + ": a scalar subquery value"))
        out.append(case(p + "variable", set_ + "DECLARE @d varchar(30) = '2024-02-03'; SELECT id %s WHERE dtm >= @d AND "
                        "dtm < '2024-03-03' ORDER BY id" % MOMENTS, ["L01", "V01"], why + ": a varchar variable"))
        out.append(case(p + "t3", set_ + "SELECT id %s WHERE t3 >= '2024-02-03' AND t3 < '2024-03-03' ORDER BY id"
                        % MOMENTS, ["L01"], why + ": control, the timestamp(3) column"))
        out.append(case(p + "iso", set_ + "SELECT id %s WHERE dtm >= '2024-02-03T00:00:00' AND dtm < '20240303' ORDER BY "
                        "id" % MOMENTS, ["L01"], why + ": control, the ISO T and yyyymmdd forms"))
        out.append(case(p + "update", set_ + "UPDATE pg_moments SET dtm = '2024-02-03 10:30:00', t3 = '2024-02-03 "
                        "10:30:00' WHERE id = 5", ["L01"], why + ": UPDATE SET texts",
                        check="SELECT id, dtm, t3 %s WHERE id = 5" % MOMENTS))
        out.append(case(p + "insert", set_ + "INSERT INTO pg_moments (id, s, dtm, t3) VALUES (20, 'n', '2030-05-01', "
                        "'2030-05-01 08:00')", ["L01"], why + ": INSERT VALUES texts",
                        check="SELECT id, dtm, t3 %s WHERE id = 20" % MOMENTS))
        out.append(case(p + "update_where", set_ + "UPDATE pg_moments SET s = 'x' WHERE dtm >= '2024-03-02'", ["L01"],
                        why + ": UPDATE .. WHERE", check="SELECT id, s %s ORDER BY id" % MOMENTS))
        out.append(case(p + "delete", set_ + "DELETE FROM pg_moments WHERE dtm < '2024-02-03'", ["L01"],
                        why + ": DELETE .. WHERE", check="SELECT id %s ORDER BY id" % MOMENTS))
        if df != "dmy":
            continue
        out.append(case(p + "insert_rows", set_ + "INSERT INTO pg_moments (id, s, dtm) VALUES (21, 'p', '2030-05-01 "
                        "08:00'), (22, 'q', '2030-06-01')", ["L01", "M02"], why + ": INSERT VALUES of two rows",
                        check="SELECT id, dtm %s WHERE id > 20 ORDER BY id" % MOMENTS))
        out.append(case(p + "insert_select", set_ + "INSERT INTO pg_moments (id, s, dtm) SELECT 23, 'r', '2030-05-01'",
                        ["L01"], why + ": INSERT .. SELECT of a text",
                        check="SELECT id, dtm %s WHERE id = 23" % MOMENTS))
        out.append(case(p + "merge", set_ + "MERGE INTO pg_moments AS t USING (SELECT 1 AS id) AS s ON t.id = s.id WHEN "
                        "MATCHED THEN UPDATE SET dtm = '2024-02-03 11:00:00';", ["L01", "M12"], why + ": MERGE UPDATE SET",
                        check="SELECT id, dtm %s WHERE id = 1" % MOMENTS))
        out.append(case(p + "variable_write", set_ + "DECLARE @d varchar(30) = '2024-02-03 10:30:00'; UPDATE pg_moments "
                        "SET dtm = @d WHERE id = 5", ["L01", "V01"], why + ": UPDATE SET a varchar variable",
                        check="SELECT id, dtm %s WHERE id = 5" % MOMENTS))
        out.append(case(p + "daymonth", set_ + "SELECT id %s WHERE dtm >= '03/02/2024' AND dtm < '04/02/2024' ORDER BY id"
                        % MOMENTS, ["L01"], why + ": control, dd/mm/yyyy"))
        out.append(case(p + "micro", set_ + "SELECT id %s WHERE dtm >= '2024-02-03 09:59:59.123456' ORDER BY id"
                        % MOMENTS, ["L01"], why + ": a text with 6 fraction digits (AO10)",
                        oracle={"refuse": "R50"},
                        postgres={"known": "pg_precision: the PostgreSQL timestamp column keeps microseconds, so a text next to it is "
                                           "read with up to 9 fraction digits (SQL Server datetime raises Msg 241)",
                                  "known_rows": [["1"], ["4"]]}))
        out.append(case(p + "insert_union", set_ + "INSERT INTO pg_moments (id, s, dtm) SELECT 24, 's', '2030-05-01' AS d "
                        "UNION ALL SELECT 25, 't', '2030-06-01 08:00'", ["L01"],
                        why + ": INSERT .. SELECT texts in UNION ALL branches, with an alias",
                        check="SELECT id, dtm %s WHERE id > 23 ORDER BY id" % MOMENTS))
    # the range of the declared type: SQL Server converts the text to it (Msg 242 outside it)
    for key, test in (("dtm", "dtm >= '1700-01-01'"), ("t3", "t3 < '1752-12-31 23:59:59'"),
                      ("datetime", "dt > '1600-06-01'"), ("sdt", "CAST(dt AS smalldatetime) > '1899-12-31'"),
                      ("sdt_high", "CAST(dt AS smalldatetime) < '2079-06-07'"), ("max", "dt <= '9999-12-31 23:59:59.999'")):
        table = MOMENTS if key in ("dtm", "t3") else "FROM calendar"
        key_col = "id" if key in ("dtm", "t3") else "cal_date"
        out.append(case("d1_range_%s" % key, "SELECT %s %s WHERE %s ORDER BY %s" % (key_col, table, test, key_col),
                        ["L01"], "a text outside the range of the declared type (%s; Msg 242)" % test,
                        both={"refuse": "R50"}))
    out.append(case("d1_range_inside", "SELECT cal_date FROM calendar WHERE dt > '1753-01-01' AND dt < '9999-12-31 "
                    "23:59:59' ORDER BY cal_date", ["L01"],
                    "control, datetime texts at the edges inside the range (no text with a fraction next to "
                    "the 9999-12-31 23:59:59.997 row: the Oracle DATE twin keeps no fraction)"))
    out.append(case("d1_range_inside_sdt", "SELECT CASE WHEN CAST('2000-01-01' AS smalldatetime) > '1900-01-01' AND "
                    "CAST('2000-01-01' AS smalldatetime) < '2079-06-06 23:59' THEN 1 ELSE 0 END AS a, CASE WHEN CAST("
                    "'2000-01-01' AS datetime) < '9999-12-31 23:59:59.997' THEN 1 ELSE 0 END AS b %s" % ONE_ROW,
                    ["L01"], "control, smalldatetime and datetime texts at the edges inside the ranges (on "
                    "literals: no calendar row of year 9999 reaches the smalldatetime CAST, which SQL Server and "
                    "Oracle filter in another order)"))
    return out


# PARSE / TRY_PARSE to a number type is .NET parsing with the culture (SQL Server 2022 measured): int, bigint,
# smallint, tinyint, decimal and numeric take NumberStyles.Number (white space, a leading or a trailing sign, group
# separators after the first digit, a decimal point; an integer type needs a zero fraction), float and real
# NumberStyles.Float (an exponent; no group separator, no trailing sign), money and smallmoney NumberStyles.Currency
# (the currency symbol of the culture, parentheses); a value outside the type is NULL (TRY_PARSE) or Msg 9819.
PARSE_NUMBER_TYPES = ["int", "bigint", "smallint", "tinyint", "decimal(10,2)", "numeric(18,4)", "decimal",
                      "decimal(38,10)", "float", "money", "smallmoney"]
PARSE_NUMBER_TEXTS = [
    "1234", "1,234", "1,234,567", "12,34", "1,,234", "12,", ",12", "1,234.5", "1.234,5", "2.0", "2.00", "2.5", "-2.5",
    "0.0", "-0.0", ".5", "5.", ".", "-0", "+0", "-", "+", "12-", "12+", "-12-", "+12-", "- 12", "12 -", " 12 ", "1 2",
    "(12)", "(12", "12)", "$12", "12$", "$1,234.50", "-$12", "$-12", "$ 12", "- $12", "$ - 12", "-$ 12", "(-12)",
    "($12)", "12 $", "$12-", "£12", "1e3", "1E3", "1.5e2", "1e-2", "1e", "e3", "1e+3", "1.e1", ".e1", "0x1A",
    "1_000", "abc", "", " ", "2147483647", "2147483648", "-2147483648", "-2147483649", "255", "256", "-1", "32767",
    "32768", "9223372036854775807", "9223372036854775808", "1.235", "1.225", "-1.235", "0.005", "-0.005", "123456.7",
    "99999999999999999999999999999", "0.1234567890123456789012345678901", "Infinity", "NaN", "1e308", "1e309",
    "1e-50", "922337203685477.5807", "922337203685477.5808", "214748.3647", "214748.3648", "1.23455", "-1.23455",
    "0000012", "1.000", "1,000.001", "+-12", "--12", "1,234e2"]
PARSE_NUMBER_CULTURES = [("us", "", None), ("enus", "", "en-US"), ("engb", "", "en-GB"),
                         ("gb", "SET LANGUAGE british; ", None)]


def parse_number_cases():
    """PARSE and TRY_PARSE to a number type followed the CONVERT rules (CAST /
    TRY_CAST), not .NET parsing: TRY_PARSE('1,234' AS int) was NULL (SQL Server 1234), '2.0' AS int NULL (2), '12-'
    NULL (-12), '' 0 (NULL). The class: every text form of the .NET number grammar (signs, group separators, the
    decimal point, white space, parentheses, currency symbols, exponents, the type ranges and the rounding to the
    scale) x every number type, as TRY_PARSE under the session language, en-US, en-GB and SET LANGUAGE british (the
    culture-dependent texts); PARSE of good and bad texts (Msg 9819); the result in arithmetic and in a write; a NULL
    or non-text argument (Msg 8116) and a type that PARSE does not take (Msg 10761); a text column (refused: the
    targets cannot read .NET number parsing per row)."""
    out = []
    for n, text in enumerate(PARSE_NUMBER_TEXTS):
        lit = "'%s'" % text.replace("'", "''")
        cols = ", ".join("TRY_PARSE(%s AS %s) AS c%d" % (lit, t, i) for i, t in enumerate(PARSE_NUMBER_TYPES))
        out.append(case("d2_lit%03d" % n, "SELECT %s %s" % (cols, ONE_ROW), ["D19"],
                        "TRY_PARSE of the text %r to every number type" % text))
    culture_texts = [t for t in PARSE_NUMBER_TEXTS if any(c in t for c in "$£(),-")]
    for key, prefix, culture in PARSE_NUMBER_CULTURES[1:]:
        using = " USING '%s'" % culture if culture else ""
        for n, text in enumerate(culture_texts):
            lit = "'%s'" % text.replace("'", "''")
            cols = ", ".join("TRY_PARSE(%s AS %s%s) AS c%d" % (lit, t, using, i) for i, t in enumerate(PARSE_NUMBER_TYPES))
            out.append(case("d2_%s%03d" % (key, n), "%sSELECT %s %s" % (prefix, cols, ONE_ROW), ["D19"],
                            "TRY_PARSE of the text %r to every number type (%s)" % (text, key)))
    good = [("'1,234'", "int"), ("'12-'", "int"), ("'2.0'", "int"), ("' 1,234.5 '", "decimal(10,2)"),
            ("'(12)'", "money"), ("'$1,234.5678'", "money"), ("'1.5e2'", "float"), ("'0.005'", "decimal")]
    out.append(case("d2_parse_good", "SELECT %s %s" % (", ".join(
        "PARSE(%s AS %s) AS c%d" % (text, t, i) for i, (text, t) in enumerate(good)), ONE_ROW), ["D19"],
        "PARSE of texts that .NET reads"))
    for n, (text, t) in enumerate((("'abc'", "int"), ("'2.5'", "int"), ("'2147483648'", "int"), ("''", "int"),
                                   ("'123456.7'", "decimal(5,2)"), ("'1e309'", "float"), ("'12-'", "float"),
                                   ("'922337203685477.5808'", "money"), ("'1,234'", "tinyint"))):
        out.append(case("d2_parse_bad%d" % n, "SELECT PARSE(%s AS %s) AS a %s" % (text, t, ONE_ROW), ["D19"],
                        "PARSE(%s AS %s) raises Msg 9819" % (text, t), both={"refuse": "R50"}))
    out += [
        case("d2_arith", "SELECT PARSE('7' AS int) / 2 AS a, PARSE('7' AS decimal(5,2)) / 2 AS b, PARSE('1,234' AS "
             "int) + 1 AS c, TRY_PARSE('7' AS decimal) * 3 AS d, TRY_PARSE('12-' AS bigint) * 2 AS e %s" % ONE_ROW,
             ["D19"], "the type of a PARSE result in arithmetic"),
        case("d2_where", "SELECT id, s FROM samples WHERE id = TRY_PARSE('1,0' AS int) OR id = PARSE(' 2- ' AS "
             "int) * -1 ORDER BY id", ["D19"], "TRY_PARSE and PARSE values in a WHERE"),
        case("d2_write", "INSERT INTO samples (id, s) VALUES (TRY_PARSE('1,090' AS int), 'n')", ["D19"],
             "a TRY_PARSE value in an INSERT", check="SELECT id, s FROM samples WHERE id > 1000 ORDER BY id"),
        case("d2_variable", "DECLARE @s varchar(20) = '1,234'; SELECT TRY_PARSE(@s AS int) AS a %s" % ONE_ROW,
             ["D19", "V01"], "TRY_PARSE of a varchar variable"),
        case("d2_typed_null", "SELECT TRY_PARSE(CAST(NULL AS varchar(10)) AS int) AS a, TRY_PARSE(CAST(NULL AS "
             "nvarchar(10)) AS money) AS b %s" % ONE_ROW, ["D19"], "TRY_PARSE of a typed NULL text is NULL"),
        case("d2_null", "SELECT TRY_PARSE(NULL AS int) AS a %s" % ONE_ROW, ["D19"],
             "TRY_PARSE(NULL ..) raises Msg 8116", both={"refuse": "R25"}),
        case("d2_null_date", "SELECT TRY_PARSE(NULL AS date) AS a %s" % ONE_ROW, ["D19"],
             "TRY_PARSE(NULL AS date) raises Msg 8116", both={"refuse": "R25"}),
        case("d2_number_arg", "SELECT TRY_PARSE(123 AS int) AS a %s" % ONE_ROW, ["D19"],
             "TRY_PARSE of an int value raises Msg 8116", both={"refuse": "R25"}),
        case("d2_int_column", "SELECT TRY_PARSE(id AS int) AS a FROM samples WHERE id = 1", ["D19"],
             "TRY_PARSE of an int column raises Msg 8116", both={"refuse": "R25"}),
        case("d2_date_arg", "SELECT TRY_PARSE(cal_date AS date) AS a %s" % ONE_ROW, ["D19"],
             "TRY_PARSE of a date column raises Msg 8116", both={"refuse": "R25"}),
        case("d2_bit", "SELECT TRY_PARSE('1' AS bit) AS a %s" % ONE_ROW, ["D19"],
             "PARSE to bit raises Msg 10761", both={"refuse": "R25"}),
        case("d2_varchar", "SELECT TRY_PARSE('1' AS varchar(10)) AS a %s" % ONE_ROW, ["D19"],
             "PARSE to varchar raises Msg 10761", both={"refuse": "R25"}),
        case("d2_column", "SELECT id, TRY_PARSE(s AS int) AS a FROM samples ORDER BY id", ["D19"],
             "TRY_PARSE of a text column to a number type is refused (.NET number parsing per row)",
             both={"refuse": "R25"}),
        case("d2_column_parse", "SELECT id, PARSE(s AS decimal(10,2) USING 'en-US') AS a FROM samples WHERE id = 1",
             ["D19"], "PARSE of a text column to a number type is refused", both={"refuse": "R25"}),
    ]
    return out


# CONVERT(varchar, <number>, style) (SQL Server 2022 measured: an integer, decimal or bit value
# ignores the style; money and float values have their own number styles)
NUMBER_STYLE_VALUES = [("int", "qty_on_hand", "products"), ("intlit", "1234", None), ("bigint", "big_qty", "order_lines"),
                       ("dec", "unit_price", "products"), ("declit", "1234.50", None), ("bit", "is_active", "products"),
                       ("money", "credit_limit", "customers"), ("moneylit", "$1234.5678", None),
                       ("float", "rating", "products")]
NUMBER_STYLES = (0, 1, 2, 3, 21, 120, 126, 128)


def number_style_cases():
    """CONVERT(varchar, <number>, style) got SQLGlot's date masks (an
    error on both targets). The class: an int, bigint, decimal and bit value (column and literal) in every style
    class (SQL Server ignores the style: the plain conversion), a money and a float value (their number styles:
    commas, 4 digits, scientific notation; refused R25)."""
    out = []
    for key, value, table in NUMBER_STYLE_VALUES:
        cols = ", ".join("CONVERT(varchar(40), %s, %d) AS s%d" % (value, style, style) for style in NUMBER_STYLES)
        source = ("FROM %s ORDER BY 1" % table) if table else ONE_ROW
        first = "%s, " % value if table else ""
        refused = key.startswith(("money", "float"))
        out.append(case("f1_style_%s" % key, "SELECT %s%s %s" % (first, cols, source), ["D16"],
                        "CONVERT(varchar, %s, style) of a %s value" % (value, key),
                        both={"refuse": "R25"} if refused else None))
    out.append(case("f1_style_try", "SELECT TRY_CONVERT(varchar(40), qty_on_hand, 1) AS a, CONVERT(nvarchar(40), "
                    "unit_price, 101) AS b FROM products ORDER BY qty_on_hand, unit_price", ["D16"],
                    "TRY_CONVERT and nvarchar with a style of an integer and a decimal value"))
    return out


# the DATEADD number is an int (SQL Server 2022 measured: Msg 8115 past the int range, after
# the truncation of a fraction; Msg 232 for a float literal; a text is Msg 8116)
DATEADD_COUNTS = [("ms_big", "ms", "3000000000"), ("day_big", "day", "2147483648"), ("day_neg", "day", "-2147483649"),
                  ("day_frac", "day", "2147483648.5"), ("day_float", "day", "1e10"), ("text", "ms", "'30'")]


def dateadd_count_cases():
    """DATEADD(ms, 3000000000, x) gave a value; SQL Server raises Msg 8115,
    because the number is an int. The class: integer, decimal and float literals past the int range on both sides, a
    text number (Msg 8116), EOMONTH's month count; controls inside the range."""
    out = []
    for key, part, n in DATEADD_COUNTS:
        out.append(case("f5_dateadd_%s" % key, "SELECT DATEADD(%s, %s, ordered_at) AS a FROM orders WHERE order_id "
                        "= 1001" % (part, n), ["D03"], "DATEADD(%s, %s, x) raises" % (part, n),
                        both={"refuse": "R25"}))
    out += [
        case("f5_eomonth_big", "SELECT EOMONTH(due_date, 3000000000) AS a FROM orders WHERE order_id = 1001",
             ["D10"], "EOMONTH with a month count past the int range raises Msg 8115", both={"refuse": "R25"}),
        case("f5_inside", "SELECT DATEADD(second, 2147483647, CAST('2024-01-01' AS datetime2)) AS a, DATEADD(ms, "
             "-2147483647, CAST('2024-06-01' AS datetime2)) AS b, DATEADD(day, 1.9, CAST('2024-01-01' AS date)) AS c %s"
             % ONE_ROW, ["D02", "D03"], "DATEADD numbers inside the int range keep their value"),
    ]
    return out


def audit_cases(tsql_dates):
    return moment_cases() + parse_number_cases() + number_style_cases() + dateadd_count_cases()


# -- D3, D4: a date or time value converted to text without a style -----------------------------------------

# Every text form of a conversion without a style (SQL Server 2022 measured: each form gives the same text, cut to the
# length of the target without an error; char and nchar pad it; no length is 30; CONCAT and CONCAT_WS do not cut).
TEXT_FORMS = [("a", "CAST({x} AS varchar(40))"), ("b", "CAST({x} AS varchar)"), ("c", "CAST({x} AS varchar(12))"),
              ("d", "CAST({x} AS nvarchar(40))"), ("e", "CAST({x} AS char(40))"), ("f", "CAST({x} AS nchar(12))"),
              ("g", "CAST({x} AS varchar(max))"), ("h", "CONVERT(varchar(40), {x})"), ("i", "CONVERT(nvarchar, {x})"),
              ("j", "TRY_CAST({x} AS varchar(40))"), ("k", "TRY_CONVERT(nvarchar(40), {x})"),
              ("l", "CONCAT('<', {x}, '>')"), ("m", "CONCAT_WS('|', {x}, 'z')"), ("n", "CAST({x} AS varchar(40)) + '|'")]
# (tag, type, text): every date and time type, the default and the measured digits, the padding of style 0 (a day and
# an hour of one digit, noon and 00:30), a rounding of the value to its type, and the largest time(n) value
TEXT_VALUES = [("date", "date", "2024-02-09"), ("dt_am", "datetime", "2024-02-09 01:05:09.997"),
               ("dt_pm", "datetime", "2024-02-29 13:45:10"), ("dt_noon", "datetime", "2024-02-29 12:00:00"),
               ("dt_mid", "datetime", "2024-12-01 00:30:00"), ("sdt", "smalldatetime", "2024-02-09 13:45"),
               ("sdt_mid", "smalldatetime", "2024-02-29 00:05"), ("dt2", "datetime2", "2024-02-29 13:45:10.123456"),
               ("dt2_0", "datetime2(0)", "2024-02-29 13:45:10.5"), ("dt2_1", "datetime2(1)", "2024-02-29 13:45:10.15"),
               ("dt2_3", "datetime2(3)", "2024-02-09 01:05:09.1234"),
               ("dt2_4", "datetime2(4)", "2024-02-29 13:45:10.12345"),
               ("dt2_6", "datetime2(6)", "2024-02-29 13:45:10.123456"), ("dt2_7", "datetime2(7)", "0001-01-01"),
               ("t", "time", "13:45:10.123456"), ("t_whole", "time", "13:45:10"), ("t0", "time(0)", "01:05:09.5"),
               ("t1", "time(1)", "13:45:10.15"), ("t3", "time(3)", "13:45:10.5"), ("t4", "time(4)", "13:45:10.12345"),
               ("t6", "time(6)", "23:59:59.9999999"), ("t7", "time(7)", "00:00:00")]
# datetimeoffset values (no text literal: L01 does not read an offset text): TODATETIMEOFFSET of each precision and
# offset, of a datetime (datetimeoffset(3)), CAST to datetimeoffset (+00:00, the declared digits: a datetime is its
# exact k/300 s value) and AT TIME ZONE
DTO_VALUES = [("o_530", "TODATETIMEOFFSET(CAST('2024-02-29 13:45:10.123456' AS datetime2), '+05:30')"),
              ("o_m8", "TODATETIMEOFFSET(CAST('2024-02-09 01:05:09.5' AS datetime2(3)), '-08:00')"),
              ("o_0", "TODATETIMEOFFSET(CAST('2024-02-29 13:45:10.5' AS datetime2(0)), '+00:00')"),
              ("o_14", "TODATETIMEOFFSET(CAST('2024-12-31 23:59:59' AS datetime2(1)), '+14:00')"),
              ("o_dt", "TODATETIMEOFFSET(CAST('2024-02-29 13:45:10.997' AS datetime), '+05:30')"),
              ("o_cast", "CAST(CAST('2024-02-29 13:45:10.123456' AS datetime2) AS datetimeoffset)"),
              ("o_cast3", "CAST(CAST('2024-02-29 13:45:10.123456' AS datetime2) AS datetimeoffset(3))"),
              ("o_cast_dt", "CAST(CAST('2024-02-29 13:45:10.997' AS datetime) AS datetimeoffset)"),
              ("o_zone_dt", "CAST('2024-02-29 13:45:10.997' AS datetime) AT TIME ZONE 'India Standard Time'"),
              ("o_zone_dt2", "CAST('2024-02-29 13:45:10.123456' AS datetime2) AT TIME ZONE 'Pacific Standard Time'")]
TEXT_ROWS = "FROM orders WHERE order_id IN (1001, 1002, 1005, 1006, 1008, 1016) ORDER BY order_id"
# a column of each type of the fixture, and a column converted to every other type. The
# datetime column order_date of order 1002 is .997: its exact fraction (.9966667) is the col_dt_exact case
TEXT_COLUMNS = [("col_date", "due_date"), ("col_dt", "order_date"), ("col_dt2_6", "ordered_at"),
                ("col_time", "CAST(ordered_at AS time)"), ("col_time0", "CAST(ordered_at AS time(0))"),
                ("col_time3", "CAST(ordered_at AS time(3))"), ("col_time6", "CAST(ordered_at AS time(6))"),
                ("col_dt2_0", "CAST(ordered_at AS datetime2(0))"), ("col_dt2_3", "CAST(ordered_at AS datetime2(3))"),
                ("col_dt2_7", "CAST(ordered_at AS datetime2)"), ("col_sdt", "CAST(ordered_at AS smalldatetime)"),
                ("col_dt_cast", "CAST(ordered_at AS datetime)"), ("col_date_cast", "CAST(ordered_at AS date)"),
                ("col_dto", "TODATETIMEOFFSET(ordered_at, '+05:30')"),
                ("col_dto_zone", "CAST(ordered_at AS datetime) AT TIME ZONE 'India Standard Time'")]
# clock functions: the text has the shape of its type (length and separators; the value changes from run to run)
CLOCK_SHAPES = [("getdate", "GETDATE()", 19), ("current_timestamp", "CURRENT_TIMESTAMP", 19),
                ("getutcdate", "GETUTCDATE()", 19), ("sysdatetime", "SYSDATETIME()", 27),
                ("sysutcdatetime", "SYSUTCDATETIME()", 27), ("sysdatetimeoffset", "SYSDATETIMEOFFSET()", 34),
                ("clock_time", "CAST(SYSDATETIME() AS time)", 16), ("clock_time3", "CAST(GETDATE() AS time(3))", 12),
                ("clock_date", "CAST(GETDATE() AS date)", 10), ("clock_sdt", "CAST(GETDATE() AS smalldatetime)", 19)]
CLOCK_MARKS = {19: [(4, " "), (7, " "), (12, " "), (15, ":")], 27: [(5, "-"), (11, " "), (14, ":"), (20, ".")],
               34: [(5, "-"), (11, " "), (20, "."), (28, " "), (32, ":")], 16: [(3, ":"), (6, ":"), (9, ".")],
               12: [(3, ":"), (9, ".")], 10: [(5, "-"), (8, "-")]}


def _text_cols(x, forms=None):
    return ", ".join("%s AS %s" % (form.format(x=x), name) for name, form in TEXT_FORMS
                     if forms is None or name in forms)


def _pg_seventh(type_text, text):
    """True when a value of 7 digits has a 7th fraction digit that is not 0 (PostgreSQL keeps 6: W09,
    pg_precision)."""
    fraction = text.split(".")[1] if "." in text else ""
    seven = "(" not in type_text or type_text.endswith("(7)")
    return seven and len(fraction) >= 7 and fraction[6:7] != "0"


def text_cases():
    """ v2 D3 and D4 (every
    date and time type converted to text without a style gives the SQL Server text). The class: every date and time
    type and precision x every text form of a conversion without a style (CAST, CONVERT, TRY_CAST, TRY_CONVERT to
    varchar, nvarchar, char, nchar of every length, CONCAT, CONCAT_WS) x every source kind (a literal, a variable, a
    CASE, a column, a column converted to the type, a function, a clock, NULL), and the explicit conversion of a
    write (UPDATE SET, INSERT VALUES, INSERT .. SELECT into a text column: the form of the write conversion point)."""
    out = []
    for tag, type_text, text in TEXT_VALUES:
        lit = "CAST('%s' AS %s)" % (text, type_text)
        pg = {"known": "pg_precision", "warnings": ["W09"]} if _pg_seventh(type_text, text) else None
        out.append(case("d4_lit_%s" % tag, "SELECT %s %s" % (_text_cols(lit), ONE_ROW), ["D23", "L01"],
                        "a %s literal converted to text without a style" % type_text, postgres=pg))
        out.append(case("d4_var_%s" % tag, "DECLARE @x %s = '%s'; SELECT %s %s" % (type_text, text,
                                                                                         _text_cols("@x"), ONE_ROW),
                        ["D23", "L01", "V01"], "a %s variable converted to text without a style" % type_text,
                        postgres=pg))
        out.append(case("d4_case_%s" % tag, "SELECT %s %s" % (
            _text_cols("CASE WHEN day_offset = 0 THEN %s END" % lit, "abceln"), ONE_ROW), ["D23", "L01"],
            "a CASE of a %s value converted to text without a style" % type_text, postgres=pg))
    for tag, value in DTO_VALUES:
        pg = {"known": "pg_precision", "warnings": ["W09"]} if tag == "o_cast_dt" else None
        out.append(case("d4_%s" % tag, "SELECT %s %s" % (_text_cols(value), ONE_ROW), ["D23", "D22", "L01"],
                        "a datetimeoffset value (%s) converted to text with its offset" % value, postgres=pg))
    # LEN, LEFT and RIGHT read the text of a date or time value (the SQLGlot parser puts CAST(x AS TEXT) around it)
    lens = [(tag, "CAST('%s' AS %s)" % (text, type_text), _pg_seventh(type_text, text))
            for tag, type_text, text in TEXT_VALUES] + [(tag, value, tag == "o_cast_dt") for tag, value in DTO_VALUES]
    for tag, value, seventh in lens:
        pg = {"known": "pg_precision", "warnings": ["W09"]} if seventh else None
        out.append(case("d4_len_%s" % tag, "SELECT LEN(%s) AS a, LEFT(%s, 12) AS b, RIGHT(%s, 9) AS c %s"
                        % (value, value, value, ONE_ROW), ["D23", "S01", "S06"],
                        "LEN, LEFT and RIGHT of %s read its SQL Server text" % value, postgres=pg))
    for tag, column in TEXT_COLUMNS:
        out.append(case("d4_%s" % tag, "SELECT order_id, %s %s" % (_text_cols(column), TEXT_ROWS),
                        ["D23", "D13", "D14", "D15", "D22"],
                        "%s of the fixture rows (NULL rows, .997, .123456, .999999) converted to text" % column))
    for tag, clock, length in CLOCK_SHAPES:
        x = "CAST(%s AS varchar(40))" % clock
        marks = " AND ".join("SUBSTRING(%s, %d, 1) = '%s'" % (x, at, char) for at, char in CLOCK_MARKS[length])
        cols = ["LEN(%s) AS n" % x, "CASE WHEN %s THEN 1 ELSE 0 END AS s" % marks,
                "LEN(CONCAT(%s, '')) AS cn" % clock]
        if length == 19:
            cols.append("CASE WHEN RIGHT(%s, 2) IN ('AM', 'PM') THEN 1 ELSE 0 END AS m" % x)
        out.append(case("d4_clock_%s" % tag, "SELECT %s %s" % (", ".join(cols), ONE_ROW), ["D23", "D01"],
                        "%s converted to text has the length and the separators of its type" % clock))
    nulls = ["date", "datetime", "smalldatetime", "datetime2(3)", "time", "time(0)"]
    cols = []
    for i, type_text in enumerate(nulls):
        cols += ["CAST(CAST(NULL AS %s) AS varchar(30)) AS a%d" % (type_text, i),
                 "CONCAT('a', CAST(NULL AS %s), 'b') AS b%d" % (type_text, i),
                 "CASE WHEN CAST(CAST(NULL AS %s) AS varchar(30)) IS NULL THEN 1 ELSE 0 END AS c%d" % (type_text, i)]
    out.append(case("d4_null", "SELECT %s %s" % (", ".join(cols), ONE_ROW), ["D23"],
                    "a NULL date or time value converted to text is NULL; CONCAT reads it as ''"))
    out.append(case("d4_null_offset", "SELECT CAST(TODATETIMEOFFSET(CAST(NULL AS datetime2), '+05:30') AS "
                    "varchar(40)) AS a, CONCAT('a', TODATETIMEOFFSET(CAST(NULL AS datetime2), '+05:30')) AS b %s"
                    % ONE_ROW, ["D23", "D22"], "a NULL datetimeoffset converted to text"))
    for target in ("text", "ntext"):
        out.append(case("d4_to_%s" % target, "SELECT CAST(CAST('13:45:10' AS time) AS %s) AS a %s"
                        % (target, ONE_ROW), ["D23"], "CAST of a date or time value to %s is SQL Server Msg 529"
                        % target, both={"refuse": "R25"}))
    out.append(case("d4_to_text_dt", "SELECT CAST(order_date AS text) AS a FROM orders", ["D23"],
                    "CAST of a datetime column to text is SQL Server Msg 529", both={"refuse": "R25"}))
    # blocking inputs as they were reported
    gate = [("cast", "CAST(CAST('13:45:10' AS time) AS varchar(20))"),
            ("convert", "CONVERT(varchar(20), CAST('13:45:10.5' AS time))"),
            ("time0", "CAST(CAST('13:45:10' AS time(0)) AS varchar(20))"),
            ("time3", "CAST(CAST('13:45:10.5' AS time(3)) AS varchar(20))"),
            ("concat", "CONCAT('at ', CAST('13:45:10' AS time))"),
            ("convert108", "CONVERT(varchar(20), CAST('13:45:10' AS time), 108)")]
    for tag, expr in gate:
        out.append(case("d3_%s" % tag, "SELECT %s AS a %s" % (expr, ONE_ROW), ["D23", "D16", "L01"],
                        "%s" % expr))
    out.append(case("d3_column", "SELECT order_id, CAST(CAST(order_date AS time) AS varchar(20)) AS a FROM "
                    "orders WHERE order_id IN (1001, 1005, 1006, 1008) ORDER BY order_id", ["D23", "D15"],
                    "a datetime column cast to time, then to text"))
    out.append(case("d4_col_dt_exact", "SELECT order_id, CAST(CAST(order_date AS time) AS varchar(20)) AS a, "
                    "CAST(CAST(order_date AS datetime2) AS varchar(30)) AS b, CAST(CAST(order_date AS time(3)) AS "
                    "varchar(20)) AS c FROM orders WHERE order_id = 1002", ["D23", "D14", "D15"],
                    "a datetime .997 in 7 digits is its exact fraction .9966667",
                    oracle={"known": "fixture: the Oracle DATE twin of a datetime column keeps no fraction"},
                    postgres={"known": "pg_precision", "warnings": ["W09"]}))
    out.append(case("d3_types", "SELECT CAST(CASE WHEN day_offset = 0 THEN CAST('13:45:10' AS time(2)) ELSE "
                    "CAST('13:45:10' AS time(5)) END AS varchar(30)) AS a, CAST(ISNULL(CAST(NULL AS time(1)), "
                    "CAST('13:45:10' AS time(5))) AS varchar(30)) AS b, CAST(COALESCE(CAST(NULL AS time(4)), "
                    "CAST('13:45:10' AS time(4))) AS varchar(30)) AS c, CAST(TIMEFROMPARTS(13, 45, 10, 5, 1) AS "
                    "varchar(20)) AS d %s" % ONE_ROW, ["D23", "D11", "D15"],
                    "the digits of a time value are those of its type (CASE: the larger, ISNULL: the first)"))
    out.append(case("d4_funcs", "SELECT CAST(DATETIME2FROMPARTS(2024, 2, 29, 13, 45, 10, 5, 2) AS varchar(30)) "
                    "AS a, CAST(DATEFROMPARTS(2024, 2, 29) AS varchar(20)) AS b, CAST(SMALLDATETIMEFROMPARTS(2024, 2, "
                    "9, 1, 5) AS varchar(20)) AS c, CAST(DATETIMEFROMPARTS(2024, 2, 29, 13, 45, 10, 997) AS "
                    "varchar(30)) AS d, CAST(DATEADD(hour, 1, CAST('2024-02-29 13:45:10.12345' AS datetime2(4))) AS "
                    "varchar(40)) AS e, CAST(DATEADD(day, 1, CAST('2024-02-29' AS date)) AS varchar(40)) AS f, "
                    "CAST(EOMONTH(CAST('2024-02-01' AS date)) AS varchar(40)) AS g, CAST(DATEADD(minute, 1, "
                    "CAST('2024-02-29 12:59:00' AS datetime)) AS varchar(40)) AS h %s" % ONE_ROW,
                    ["D23", "D02", "D03", "D10", "D11"], "the result of a date function converted to text"))
    out.append(case("d4_types", "SELECT CAST(CASE WHEN day_offset = 0 THEN CAST('2024-02-29 13:45:10' AS "
                    "datetime2(2)) ELSE CAST('2024-02-29' AS datetime) END AS varchar(30)) AS a, CAST(CASE WHEN "
                    "day_offset = 0 THEN CAST('2024-02-29' AS date) ELSE CAST('2024-02-29 13:45:10' AS datetime) END "
                    "AS varchar(30)) AS b, CAST((SELECT MAX(due_date) FROM orders) AS varchar(20)) AS c, "
                    "CAST(COALESCE(CAST(NULL AS datetime), CAST('2024-02-29' AS date)) AS varchar(30)) AS d %s"
                    % ONE_ROW, ["D23"], "the type of a CASE, a scalar subquery and COALESCE of date values"))
    # writes: the explicit conversion to the text column (the form of the write conversion point of the write group)
    for tag, type_text, text in [TEXT_VALUES[i] for i in (0, 1, 5, 7, 9, 12, 14, 15, 16, 18, 21)]:
        lit = "CAST('%s' AS %s)" % (text, type_text)
        pg = {"known": "pg_precision", "warnings": ["W09"]} if _pg_seventh(type_text, text) else None
        out.append(case("d4_upd_%s" % tag, "DECLARE @x %s = '%s'; UPDATE samples SET s = CAST(@x AS "
                        "varchar(40)) WHERE id = 1" % (type_text, text), ["D23", "V01"],
                        "UPDATE SET of a %s variable converted to text" % type_text,
                        check="SELECT id, s FROM samples WHERE id = 1", postgres=pg))
        out.append(case("d4_ins_%s" % tag, "INSERT INTO samples (id, s) VALUES (91, CAST(%s AS varchar(12))), "
                        "(92, CONVERT(nvarchar(40), %s))" % (lit, lit), ["D23", "L01"],
                        "INSERT VALUES of a %s literal converted to text (cut to 12)" % type_text,
                        check="SELECT id, s FROM samples WHERE id IN (91, 92) ORDER BY id", postgres=pg))
        out.append(case("d4_insel_%s" % tag, "INSERT INTO samples (id, s) SELECT 93, CONCAT('at ', %s) %s"
                        % (lit, ONE_ROW), ["D23", "L01"],
                        "INSERT .. SELECT of CONCAT with a %s literal" % type_text,
                        check="SELECT id, s FROM samples WHERE id = 93", postgres=pg))
    out.append(case("d4_upd_dto", "UPDATE samples SET s = CAST(%s AS varchar(40)) WHERE id = 1" % DTO_VALUES[0][1],
                    ["D23", "D22"], "UPDATE SET of a datetimeoffset value converted to text",
                    check="SELECT id, s FROM samples WHERE id = 1"))
    out.append(case("d4_upd_col", "UPDATE samples SET s = (SELECT CAST(MAX(CAST(ordered_at AS time(3))) AS "
                    "varchar(40)) FROM orders) WHERE id = 1", ["D23", "D15"],
                    "UPDATE SET of a column value converted to time and to text",
                    check="SELECT id, s FROM samples WHERE id = 1"))
    return out


# datetimeoffset texts (SQL Server 2022 measured): the date and time as datetime2, then +hh:mm, +h:mm, Z or none
DTO_TEXTS = [("space", "2024-01-02 13:05:00 +08:00"), ("t_form", "2024-01-02T13:05:00+08:00"),
             ("joined", "2024-01-02 13:05:00+08:00"), ("frac_neg", "2024-01-02 13:05:00.1234567 -05:00"),
             ("z", "2024-01-02T13:05:00Z"), ("z_space", "2024-01-02 13:05:00 Z"), ("date_only", "2024-01-02"),
             ("none", "2024-01-02 13:05"), ("p14", "2024-01-02 13:05 +14:00"), ("m14", "2024-01-02 13:05 -14:00"),
             ("one_digit", "2024-01-02 13:05 +5:30"), ("mdy", "01/02/2024 13:05 +08:00"),
             ("basic", "20240102 13:05:00 +08:00"), ("round", "2024-01-02 13:05:00.5 +00:00"),
             ("blanks", "  2024-01-02 13:05:00 +08:00  "), ("month", "Jan 2 2024 1:05PM +08:00")]
DTO_BAD_TEXTS = [("p1401", "2024-01-02 13:05 +14:01"), ("no_colon", "2024-01-02 13:05 +0530"),
                 ("gmt", "2024-01-02 13:05:00 GMT"), ("seconds", "2024-01-02 13:05:00 +08:00:00")]


def text_cases_2():
    """More inputs of the dates group. An UPDATE or MERGE SET of a PostgreSQL timestamp
    column to a datetime value that is not a column was read as a comparison by D14 and refused R25 on PostgreSQL.
    a datetimeoffset text kept no offset (PostgreSQL wrote the UTC time, Oracle ORA-01830):
    every text form with an offset, Z or none, under SET DATEFORMAT dmy too, and the forms SQL Server refuses."""
    out = [
        case("f1_set_dateadd", "UPDATE pg_moments SET dtm = DATEADD(day, 1, '2024-02-03') WHERE id = 1",
             ["D03", "D14", "L01"], "SET of a PostgreSQL timestamp column to DATEADD of a text",
             check="SELECT id, dtm, t3 FROM pg_moments WHERE id = 1"),
        case("f1_set_variable", "DECLARE @x datetime = '2024-02-03 10:30'; UPDATE pg_moments SET dtm = @x, t3 = @x "
             "WHERE id = 2", ["D14", "V01"], "SET of a PostgreSQL timestamp column to a datetime variable",
             check="SELECT id, dtm, t3 FROM pg_moments WHERE id = 2"),
        case("f1_set_cast", "UPDATE pg_moments SET dtm = DATEADD(day, 1, CAST('2024-02-03' AS datetime)), t3 = "
             "CAST('2024-02-03 10:30:05' AS datetime) WHERE id = 3", ["D03", "D14", "L01"],
             "SET of PostgreSQL timestamp columns to datetime values", check="SELECT id, dtm, t3 FROM pg_moments WHERE id = 3"),
        case("f1_merge_set", "MERGE INTO pg_moments AS t USING (SELECT 4 AS id) AS s ON t.id = s.id WHEN MATCHED "
             "THEN UPDATE SET dtm = DATEADD(day, 1, CAST('2024-02-03' AS datetime));", ["D03", "D14", "L01"],
             "MERGE UPDATE SET of a PostgreSQL timestamp column", check="SELECT id, dtm FROM pg_moments WHERE id = 4"),
        case("f1_where_control", "UPDATE pg_moments SET s = 'z' WHERE dtm = CAST('2024-02-03 10:00:00' AS "
             "datetime)", ["D14", "L01"], "control: a WHERE comparison of the same column keeps D14",
             check="SELECT id, s FROM pg_moments ORDER BY id"),
    ]
    for tag, text in DTO_TEXTS:
        cols = ", ".join("CAST(CAST('%s' AS %s) AS varchar(40)) AS %s" % (text, t, c) for t, c in
                         (("datetimeoffset", "a"), ("datetimeoffset(3)", "b"), ("datetimeoffset(0)", "c")))
        cols += ", CAST(TRY_CAST('%s' AS datetimeoffset(2)) AS varchar(40)) AS d" % text
        pg = {"known": "pg_precision", "warnings": ["W09"]} if _pg_seventh("datetimeoffset", text.split(" -")[0]) \
            else None
        out.append(case("f2_dto_%s" % tag, "SELECT %s %s" % (cols, ONE_ROW), ["D22", "D23", "L01"],
                        "the datetimeoffset text '%s' keeps its offset" % text, postgres=pg))
    out.append(case("f2_dto_dmy", "SET DATEFORMAT dmy; SELECT CAST(CAST('01/02/2024 13:05 +08:00' AS datetimeoffset) "
                    "AS varchar(40)) AS a, CAST(CAST('2024-01-02 13:05 +08:00' AS datetimeoffset) AS varchar(40)) AS b "
                    "%s" % ONE_ROW, ["D22", "D23", "L01"], "SET DATEFORMAT dmy reads the numeric date of the text"))
    out.append(case("f2_dto_write", "UPDATE samples SET s = CAST(CAST('2024-01-02 13:05:00 +08:00' AS "
                    "datetimeoffset) AS varchar(40)) WHERE id = 1", ["D22", "D23"],
                    "the write of a datetimeoffset text into a text column (explicit conversion)",
                    check="SELECT id, s FROM samples WHERE id = 1"))
    for tag, text in DTO_BAD_TEXTS:
        out.append(case("f2_bad_%s" % tag, "SELECT CAST('%s' AS datetimeoffset) AS a %s" % (text, ONE_ROW),
                        ["D22"], "CAST of '%s' to datetimeoffset is SQL Server Msg 241" % text,
                        both={"refuse": "R50"}))
        out.append(case("f2_try_%s" % tag, "SELECT CAST(TRY_CAST('%s' AS datetimeoffset) AS varchar(40)) AS a, "
                        "CASE WHEN TRY_CAST('%s' AS datetimeoffset) IS NULL THEN 1 ELSE 0 END AS n %s"
                        % (text, text, ONE_ROW), ["D22", "D23"], "TRY_CAST of '%s' is NULL" % text))
    return out


GENERATORS = [b1_style_null_cases, fraction_cases, parse_cases, format_cases, silent_cases, review_cases,
              audit_cases, lambda tsql_dates: text_cases() + text_cases_2()]


# -- SQL Server references ---------------------------------------------------------------------------------------------

def record(cases, args):
    import check_tsql_engines as cte
    import tsql_engine as eng
    if args.env_dir:
        eng.set_env_dir(args.env_dir)
    names = cte.Names(args.db_prefix)
    db = names.private("probe_dates", "dates")
    if args.build_db:
        eng.create_db("mssql", db, drop_first=True)
        eng.load_fixture("mssql", db)
        eng.load_extras("mssql", db, "dates")
    done = 0
    try:
        for item in cases:
            if item.get("mssql_result") is not None and not args.rerecord:
                continue
            ref, ref_chk = cte.go("mssql", item["tsql"], item.get("check"), db)
            item["mssql_result"] = _probe_format(ref)
            if item.get("clock"):
                today, _ = cte.go("mssql", cte.CLOCK_QUERY, None, db)
                item["mssql_clock"] = str(today["rows"][0][0]).strip() if today.get("ok") and today.get("rows") \
                    else None
            if item.get("check"):
                item["mssql_check"] = _probe_format(ref_chk) if ref_chk is not None else None
                if ref_chk is not None and not ref_chk.get("ok") and item["mssql_result"]["error"] is None:
                    # the error of the check query is the error of the case (the probe format has one error)
                    item["mssql_result"]["error"] = item["mssql_check"]["error"]
            done += 1
    finally:
        eng.close_all()
    return done


def _probe_format(result):
    if result is None:
        return None
    if not result.get("ok"):
        return {"columns": None, "rows": None, "row_count": None, "affected": None,
                "error": (result.get("error") or "error")[:300]}
    return {"columns": result.get("columns"), "rows": result.get("rows"), "row_count": result.get("row_count"),
            "affected": result.get("affected"), "error": None}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--record", action="store_true")
    parser.add_argument("--rerecord", action="store_true")
    parser.add_argument("--build-db", action="store_true")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--only", help="only the cases whose id starts with this prefix (with --record)")
    parser.add_argument("--env-dir")
    parser.add_argument("--db-prefix", default="tsqlt")
    args = parser.parse_args(argv)
    from tsql_translator import tsql_dates
    cases = []
    for make in GENERATORS:
        cases += make(tsql_dates)
    ids = [c["id"] for c in cases]
    if len(ids) != len(set(ids)):
        raise SystemExit("duplicate case ids: %s" % sorted({i for i in ids if ids.count(i) > 1}))
    doc = json.loads(CASES_FILE.read_text(encoding="utf-8")) if CASES_FILE.exists() else \
        {"format": 1, "about": ABOUT, "cases": []}
    old = {c["id"]: c for c in doc["cases"]}
    for item in cases:
        before = old.get(item["id"])
        if before and before["tsql"] == item["tsql"] and before.get("check") == item.get("check"):
            item["mssql_result"] = before.get("mssql_result")
            if item.get("check"):
                item["mssql_check"] = before.get("mssql_check")
            if item.get("clock") and before.get("mssql_clock"):
                item["mssql_clock"] = before["mssql_clock"]
        else:
            item["mssql_result"] = None
    if args.list:
        for item in cases:
            print(item["id"], "|", item["tsql"], "|", item.get("check") or "")
    if args.record or args.rerecord:
        chosen = [c for c in cases if not args.only or c["id"].startswith(args.only)]
        print("recorded: %d" % record(chosen, args))
    missing = [c["id"] for c in cases if c.get("mssql_result") is None]
    if args.write:
        doc = {"format": 1, "about": ABOUT, "cases": cases}
        CASES_FILE.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("dates finish cases: %d (%d without a SQL Server result)" % (len(cases), len(missing)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
