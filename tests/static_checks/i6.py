"""Static checks of group i6 (no engine, no database).
"""

import importlib
import sys


def _tool(env, name):
    path = str(env.tool_dir / "tools")
    if path not in sys.path:
        sys.path.insert(0, path)
    return importlib.import_module(name)


def _engines(env):
    path = str(env.tool_dir / "tests" / "engines")
    if path not in sys.path:
        sys.path.insert(0, path)
    return importlib.import_module("check_tsql_engines")


OVERFLOW_MSSQL = "Msg 8115: Arithmetic overflow error converting float to data type numeric."
JUDGE_CASES = (
    ("a PostgreSQL check error of the class of a SQL Server statement error", OVERFLOW_MSSQL,
     "check: NumericValueOutOfRange: numeric field overflow", "postgres", "SILENT"),
    ("two check errors of one class", "check: " + OVERFLOW_MSSQL,
     "check: NumericValueOutOfRange: numeric field overflow", "postgres", "PASS"),
    ("an Oracle check error of the class of a SQL Server statement error", OVERFLOW_MSSQL,
     "check: ORA-01438: value larger than specified precision allowed for this column", "oracle", "SILENT"),
    ("a PostgreSQL check error of another class", "check: " + OVERFLOW_MSSQL,
     "check: DivisionByZero: division by zero", "postgres", "ERR_CLASS"),
    ("a PostgreSQL check error of the syntax class", "check: " + OVERFLOW_MSSQL,
     "check: SyntaxError: syntax error at end", "postgres", "ERR_CLASS"),
    ("a PostgreSQL error of the statement itself", OVERFLOW_MSSQL, "NumericValueOutOfRange: numeric field overflow",
     "postgres", "PASS"),
    ("a refused check query (no engine error)", OVERFLOW_MSSQL, "check refused: R25 the conversion table refuses it",
     "postgres", "ERR_CLASS"),
)


def judge_check_error(env):
    matrix = _tool(env, "tsql_write_matrix")
    engines = _engines(env)
    got = []
    for name, ref_error, got_error, target, want in JUDGE_CASES:
        status, detail = matrix.judge({"ok": False, "error": ref_error}, {"ok": False, "error": got_error}, None,
                                      None, engines, False, target)
        got.append((name, status, want, detail == got_error[:160] or want == "SILENT"))
    env.check("judge: the class of a check-query error is the class of its engine text (a "
              "PostgreSQL check error of the class of a SQL Server check error is PASS, of another class ERR_CLASS; "
              "against a SQL Server statement error SILENT); the detail "
              "keeps the mark", all(s == w and kept for _, s, w, kept in got),
              [(n, s) for n, s, w, kept in got if s != w or not kept])
    marked = matrix._result({"ok": True}, {"ok": False, "error": "NumericValueOutOfRange: x"})
    env.check("judge: _result marks an error of the check query, and engine_error removes the mark once",
              marked["error"] == matrix.CHECK_ERROR + "NumericValueOutOfRange: x"
              and matrix.engine_error(marked["error"]) == "NumericValueOutOfRange: x"
              and matrix.engine_error("check: check: x") == "check: x" and matrix.engine_error(None) == "",
              marked["error"])


def class_bound_cover(env):
    from tsql_translator import tsql_convert as tc
    from .gq import _measured, _plain, _table, _state
    reads = _tool(env, "tsql_read_cast_matrix")
    cells = reads.required_cells()
    measured = {}
    for c in cells:
        measured.setdefault(c["source"], set()).add(c["type"])
    gaps, ends = [], []
    for target in reads.REQUIRED_DECIMAL_TARGETS:
        members = reads._class_members(target)
        scales = sorted({int(m.rstrip(")").split(",")[1]) for m in members})
        wanted = {members[0], members[-1]}
        for scale in (scales[0], scales[-1]):
            at = [m for m in members if int(m.rstrip(")").split(",")[1]) == scale]
            wanted |= {at[0], at[-1]}
        ends += [(target, m, s) for m in sorted(wanted) for s in reads.REQUIRED_SOURCES if m not in measured[s]]
        for source in reads.REQUIRED_SOURCES:
            relation = [reads._passes(source, m) for m in members]
            covered = [i for i, m in enumerate(members) if m in measured[source]]
            for i, m in enumerate(members):
                below = [j for j in covered if j <= i]
                above = [j for j in covered if j >= i]
                if not below or not above or relation[below[-1]] != relation[i] or relation[above[0]] != relation[i]:
                    gaps.append((source, m))
    env.check("4b: the required cells measure the members with the least and the greatest bound of each decimal "
              "class, at its least and its greatest scale, for every source", not ends, ends[:6])
    env.check("4b: for each source every member of a decimal class lies between two measured members with its bound "
              "relation (the source passes the bound of both, or of neither): %d classes, %d sources"
              % (len(reads.REQUIRED_DECIMAL_TARGETS), len(reads.REQUIRED_SOURCES)), not gaps, gaps[:6])
    key = reads.required_key("bit", "decimal(1,1)", "column", "try_cast")
    index = reads.required_index(cells)
    own = [c for c in index.get(key, []) if c["type"] == "decimal(1,1)" and c["required"]["value"] == "1/1"]
    env.check("4b: the key of TRY_CAST(is_active AS decimal(1,1)) (bit, class p1_9s1, column) holds the cell of the "
              "bit value 1, past the bound of decimal(1,1) (NULL)", key[3] == "p1_9s1" and own
              and own[0]["required"]["expect"] == "null", [c["id"] for c in own])

    keyed = [c for c in index.get(reads.required_key("bit", "decimal(5,2)", "column", "cast"), [])]
    entry = tc.Conversion("bit", "decimal", "postgres", tc.ANY, "cast", "x00_decimal_cast", evidence=("seed",))
    rows = [_measured(c) for c in keyed] + [_plain("b1", "col", "bit", "decimal(5,2)")]
    full, _, _ = _table(tc, reads, [entry], rows, index)
    without = [r for r in rows if r.get("type") != "decimal(1,1)"]
    cut, _, details = _table(tc, reads, [entry], without, index)
    got = [_state(tc, reads, full, "bit", "decimal(5,2)", "column"), _state(tc, reads, cut, "bit", "decimal(5,2)",
                                                                          "column")]
    env.check("4b: generator: the key bit to class p1_9s1 certifies with the cells of every measured member (%d) "
              "and is refused without the cells of decimal(1,1) (%d), the other members passing"
              % (len(rows) - 1, len(rows) - len(without)),
              got == [("x00_decimal_cast", "certified", False), (tc.RECIPE_REFUSE, "refused", True)]
              and len(without) < len(rows), (got, details["required_problems"][:2]))


def write_set(env):
    from tsql_translator import tsql_convert as tc
    from .gq import _measured, _plain, _table
    reads = _tool(env, "tsql_read_cast_matrix")
    writes = reads.required_write_cells()
    ids = [c["id"] for c in writes]
    others = (reads.PREFIX, reads.IMPLICIT_PREFIX, reads.HELD_PREFIX, reads.REQUIRED_PREFIX)
    pairs = {(c["source"], c["type"]) for c in writes}
    planned = {(s, t) for t, sources in reads.required_pairs() for s in sources if reads.required_pair(s, t, tc)}
    env.check("write set: unique ids under %s (%d cells), the planned pairs of the required cells (%d pairs), "
              "and the set required-write" % (reads.WRITE_PREFIX, len(ids), len(planned)),
              writes and len(ids) == len(set(ids)) and all(i.startswith(reads.WRITE_PREFIX) for i in ids)
              and not any(p.startswith(reads.WRITE_PREFIX) for p in others) and pairs == planned
              and "required-write" in reads.SETS, (len(ids) - len(set(ids)), sorted(planned - pairs)[:4]))
    forms = {(c["shape"], c["form"]) for c in writes if c["source"] == "float" and c["type"] == "real"}
    reads_by = {(c["source"], c["type"], c["shape"], c["tag"]): c for c in reads.required_cells()
                if c["syntax"] == "cast"}
    wrong = [c["id"] for c in writes
             if reads_by.get((c["source"], c["type"], c["shape"], c["tag"]), {}).get("required", {}).get("expect")
             != c["required"]["expect"] or c["required"]["key"][5] != "assign"
             or c["column"] not in reads.write_target_columns(c["type"])
             or c["check"] != "SELECT %s AS v FROM w_req WHERE id = %d" % (c["column"], reads.WRITE_ROWS[c["form"]])]
    env.check("write set: float into real has the literal and expression shapes by INSERT and UPDATE and the column "
              "shape by INSERT .. SELECT; each cell expects the model of the CAST cell of its value (SQL Server's "
              "assignment is its CAST), has the key of the syntax class assign and reads its row back",
              forms == {("req_lit", "insert"), ("req_lit", "update"), ("req_expr", "insert"), ("req_expr", "update"),
                        ("req_col", "insert")} and not wrong, (sorted(forms), wrong[:4]))
    from tsql_translator import tsql
    from tsql_translator import tsql_schema
    seed = {c.key: c for c in tc.seed_conversions()}
    env.check("seed: a float into a real column has no native assign entry on either target (the write takes the "
              "CAST entry and its finalizer)", not any(k[:2] == ("float", "real") and k[4] == "assign" for k in seed))
    before = tc.install(seed)
    try:
        contexts = reads.static_contexts(tsql, tsql_schema, "write")
        ddl = {e: reads.write_table_ddl(e, tsql, contexts) for e in ("mssql", "postgres", "oracle")}
        broken, guards = [], []
        for c in writes[::97]:
            for target in env.targets:
                result = tsql.translate(c["tsql"], contexts[target])
                if not result.ok and reads.INTERNAL.search(result.refusal.message):
                    broken.append((c["id"], target, result.refusal.message[:100]))
        for target, needle in (("postgres", "3.4028235677973366E38"), ("oracle", "3.4028235677973366E38")):
            result = tsql.translate("UPDATE w_edge SET e_real = e_flt * 2 WHERE id = 1", contexts[target])
            guards.append(result.ok and needle in result.sql)
    finally:
        tc.install(before)
    columns = reads.write_columns()
    env.check("write table: SQL Server has a column of each target type of the write set (%d), the targets the "
              "translated DDL and smalldatetime as the fixture holds it, each with row 0; the catalogue of the write "
              "contexts holds it" % len(columns),
              all(c in ddl["mssql"][0] for c, _ in columns) and ddl["postgres"][-1] == ddl["oracle"][-1]
              == "INSERT INTO w_req (id) VALUES (0)" and "timestamp(0)" in ddl["postgres"][-2]
              and "DATE" in ddl["oracle"][-2] and contexts["oracle"] is not None, ddl["postgres"][:1])
    env.check("write set: a sample of the cells (%d) translates with the seed table and no internal refusal on both "
              "targets, and with the seed a float written into a real column goes through the finalizer on both "
              "targets (the range guard of Msg 232)" % len(writes[::97]), not broken and all(guards), (broken[:3], guards))

    read_cells = [c for c in reads.required_cells() if c["source"] == "float" and c["type"] == "real"]
    write_cells = [c for c in writes if c["source"] == "float" and c["type"] == "real"]
    index = reads.required_index(read_cells + write_cells)
    cast = tc.Conversion("float", "real", "postgres", tc.ANY, "cast", "x00_float_cast", evidence=("seed",))
    native = tc.Conversion("float", "real", "postgres", "write", "assign", tc.RECIPE_NATIVE, evidence=("seed",))
    text_int = tc.Conversion("varchar", "int", "postgres", tc.ANY, "cast", "x07_cast_text_int", evidence=("seed",))
    plain = [_plain("w1", "col", "float", "real"), _plain("w2", "expr", "float", "real"),
             _plain("w3", "lit", "float", "real"), _plain("w4", "col", "varchar(40)", "int")]
    full = [_measured(c) for c in read_cells + write_cells] + plain

    def states(rows, entries=(cast, text_int)):
        table, _, _ = _table(tc, reads, list(entries), rows, index)
        out = []
        for source, target, syntax, mode, shape in (("float", "real", "assign", "write", "column"),
                                                    ("float", "real", "assign", "write", "expression"),
                                                    ("float", "real", "cast", "read", "column"),
                                                    ("float", "real", "compare", "read", "column"),
                                                    ("float", "real", "assign", "read", "column"),
                                                    ("varchar(40)", "int", "compare", "read", "column")):
            entry = tc.lookup(source, target, "postgres", mode, syntax, table, shape)
            out.append(None if entry is None else (entry.recipe, entry.syntax, reads.required_mark(entry)[0]))
        return out
    certified = ("x00_float_cast", "assign", "certified")
    refused = (tc.RECIPE_REFUSE, "assign", "refused")
    got = states(full)
    env.check("generator: complete read and write keys certify the CAST entry and an assign entry per shape (the "
              "recipe of the CAST, mark required:<cells>); a context of the pair and a read-mode assign are refused "
              "by the floor; a pair outside the rule keeps its fallback to the CAST entry",
              got[:3] == [certified, certified, ("x00_float_cast", "cast", "certified")]
              and got[3] == (tc.RECIPE_REFUSE, "compare", "refused") and got[4] == refused
              and got[5] == ("x07_cast_text_int", "cast", None), got)
    reads_only = [r for r in full if r.get("kind") != "required_write"]
    no_column = [r for r in full if not (r.get("kind") == "required_write" and r["shape"] == "req_col"
                                         and r["tag"] == write_cells[0]["tag"])]
    failing = [dict(r, targets={"postgres": {"status": "LOUD"}, "oracle": {"status": "PASS"}})
               if r.get("kind") == "required_write" and r["shape"] == "req_expr" and r["tag"] == "grid2_at" else r
               for r in full]
    got = [states(reads_only)[:3], states(no_column)[:2], states(failing)[:2],
           states(full, (cast, native, text_int))[:2]]
    env.check("generator: without the write set the assign entry is refused although the CAST entry is certified (no "
              "fallback); a missing write cell refuses its shape only; a LOUD write cell (the PostgreSQL underflow "
              "of 2^-150) refuses its shape; a native assign entry in the base is no measured CAST and certifies "
              "nothing", got[0] == [refused, refused, ("x00_float_cast", "cast", "certified")]
              and got[1] == [refused, certified] and got[2] == [certified, refused]
              and [g[:2] for g in got[3]] == [refused[:2], refused[:2]], got)


def oracle_date_writes(env):
    import json
    from tsql_translator import tsql_convert as tc
    from .gq import _measured, _table
    reads = _tool(env, "tsql_read_cast_matrix")
    writes = reads.required_write_cells()
    odate = reads.WRITE_ORACLE_DATE["datetime"]
    twin = {(c["source"], c["shape"], c["form"], c["tag"]): c for c in writes if c["column"] == odate}
    base = [c for c in writes if c["type"] == "datetime" and c["column"] == reads.write_column("datetime")]
    unpaired = [c["id"] for c in base if (c["source"], c["shape"], c["form"], c["tag"]) not in twin
                or twin[(c["source"], c["shape"], c["form"], c["tag"])]["required"] != c["required"]]
    env.check("G6-3: every write cell of datetime (%d) has a twin with the same key, value and form in the column "
              "%s, and no other target type has that column" % (len(base), odate),
              base and not unpaired and len(twin) == len(base)
              and all(c["type"] == "datetime" for c in writes if c["column"] == odate), (len(twin), unpaired[:3]))
    with open(env.tool_dir / "tests" / "tsql_corpus" / "schema_fixture.json", encoding="utf-8") as handle:
        docs = json.load(handle)["catalogues"]["dml"]
    held = [(c["data_type"], c["tsql_type"]) for o in docs["oracle"]["objects"] for c in o.get("columns", [])
            if c.get("tsql_type") == "datetime"]
    ora = next(o for o in reads.write_catalogue(docs["oracle"], "oracle")["objects"] if o["name"] == "W_REQ")
    columns = {c["name"]: (c["data_type"], c["tsql_type"]) for c in ora["columns"]}
    pg = next(t for t in reads.write_catalogue(docs["postgres"], "postgres")["tables"] if t["name"] == "w_req")
    pg_columns = {c["name"]: (c["type"], c["tsql_type"]) for c in pg["columns"]}
    from tsql_translator import tsql
    from tsql_translator import tsql_schema
    contexts = reads.static_contexts(tsql, tsql_schema, "write")
    ddl = {e: reads.write_table_ddl(e, tsql, contexts) for e in ("mssql", "postgres", "oracle")}
    env.check("G6-3: the Oracle catalogue of the fixture holds each datetime column as DATE; the write table has the "
              "datetime column as TIMESTAMP(3) (the translated DDL) and as DATE on Oracle, timestamp(3) twice on "
              "PostgreSQL, datetime twice on SQL Server",
              held and set(held) == {("DATE", "datetime")}
              and columns.get("C_DATETIME") == ("TIMESTAMP(3)", "datetime")
              and columns.get(odate.upper()) == ("DATE", "datetime")
              and pg_columns.get(odate) == pg_columns.get("c_datetime") == ("timestamp(3)", "datetime")
              and "ALTER TABLE w_req ADD %s DATE" % odate in ddl["oracle"]
              and "%s datetime NULL" % odate in ddl["mssql"][0] and odate in ddl["postgres"][0].lower(),
              (sorted(set(held)), columns.get(odate.upper()), pg_columns.get(odate), ddl["oracle"][1:]))

    pairs = [("int", "datetime"), ("float", "datetime")]
    rows = [c for c in reads.required_cells() + writes if (c["source"], c["type"]) in pairs]
    index = reads.required_index(rows)
    seed = [e for e in tc.seed_conversions() if (e.source, e.target_type) in pairs and e.engine == "oracle"]
    full = [_measured(c) for c in rows]

    def assign(found, source, shape):
        table, _, _ = _table(tc, reads, seed, found, index)
        entry = tc.lookup(source, "datetime", "oracle", "write", "assign", table, shape)
        return None if entry is None else (entry.recipe, entry.syntax, reads.required_mark(entry)[0])
    lost = [dict(r, targets=dict(r["targets"], oracle={"status": "KNOWN", "rows": [["1900-01-01 00:00:00"]]}))
            if r.get("column") == odate and r["source"] == "float" and r["shape"] == "req_lit" and r["tag"] ==
            next(c["tag"] for c in rows if c.get("column") == odate and c["source"] == "float"
                 and c["required"]["expect"].startswith("value:")) else r for r in full]
    missing = [r for r in full if not (r.get("column") == odate and r["source"] == "int")]
    got = [assign(full, "int", "literal"), assign(lost, "float", "literal"), assign(lost, "int", "literal"),
           assign(missing, "int", "literal")]
    env.check("G6-3 generator: complete write keys of both columns certify the Oracle assign entry of int into "
              "datetime; a KNOWN cell of the DATE column (fixture-date: the fraction lost) refuses the key of float "
              "into datetime; without the DATE column cells the key of int into datetime is refused",
              got[0] is not None and got[0][1:] == ("assign", "certified") and got[2] == got[0]
              and got[1] is not None and got[1][0] == tc.RECIPE_REFUSE and got[3] is not None
              and got[3][0] == tc.RECIPE_REFUSE, got)


def scale_cover(env):
    from tsql_translator import tsql_convert as tc
    from .gq import _measured, _table
    reads = _tool(env, "tsql_read_cast_matrix")
    pairs = dict(reads.required_pairs()[:len(reads.REQUIRED_TARGETS)])
    uncovered, ends = [], []
    for target in reads.REQUIRED_TARGETS:
        grid = reads.exact_scale(target)

        def behaviour(ps):
            return (ps[1] > 0, reads._passes("decimal(%d,%d)" % ps, target), ps[1] > grid)
        measured = {}
        for source in pairs[target]:
            if source.startswith("decimal("):
                p, sc = (int(x) for x in source[8:-1].split(","))
                measured.setdefault(reads._band(p), set()).add(behaviour((p, sc)))
        for low, high in tc.DECIMAL_BANDS:
            for ps in [(p, 0) for p in range(low, high + 1)] + [(p, sc) for p in range(low, high + 1)
                                                                for sc in range(1, p + 1)]:
                if behaviour(ps) not in measured.get((low, high), set()):
                    uncovered.append((target, "decimal(%d,%d)" % ps, behaviour(ps)))
            for ps in ((high, 1), (high, high)):
                if "decimal(%d,%d)" % ps not in pairs[target]:
                    ends.append((target, ps))
    env.check("G6-4: for each target of the required cells, every member of each decimal source class has a measured "
              "source of its class with its scale behaviour (scale 0 or not, the bounds it passes, rounding at the "
              "exact scale of the target or not), and the least and the greatest scale of the widest precision of "
              "each band are sources", not uncovered and not ends, (len(uncovered), uncovered[:3], ends[:3]))

    cells = [c for c in reads.required_cells() if c["type"] == "datetime" and c["shape"] == "req_lit"
             and c["syntax"] == "cast" and c["source"].startswith("decimal(")
             and reads.required_key(c["source_type"], "datetime", "literal", "cast")[1] == "p29_38s1"]
    index = reads.required_index(cells)
    seed = [e for e in tc.seed_conversions() if (e.source, e.target_type, e.engine) == ("decimal", "datetime",
                                                                                       "postgres")]
    full = [_measured(c) for c in cells]

    def state(rows):
        table, _, _ = _table(tc, reads, seed, rows, index)
        entry = tc.lookup("decimal(38,38)", "datetime", "postgres", "read", "cast", table, "literal")
        return None if entry is None else (entry.recipe, reads.required_mark(entry)[0])
    got = [state(full), state([r for r in full if r["source"] != "decimal(38,38)"])]
    env.check("G6-4 generator: the key of a decimal literal of class p29_38s1 to datetime holds the cells of "
              "decimal(38,38); complete cells certify it, and without the decimal(38,38) cells it is refused",
              any(c["source"] == "decimal(38,38)" for c in cells) and got[0] is not None
              and got[0][1] == "certified" and got[1] is not None and got[1][0] == tc.RECIPE_REFUSE, got)


FN03_CASES = (
    "SELECT TRY_CAST(1.005E0 AS DECIMAL(10,2)) AS v",
    "SELECT TRY_CAST(9999999.995E0 AS DECIMAL(9,2)) AS v",
    "SELECT TRY_CAST(2.675E0 AS DECIMAL(10,2)) AS v",
    "DECLARE @f float = 1.005; SELECT TRY_CAST(@f AS DECIMAL(10,2)) AS v",
    "SELECT TRY_CAST(99999999.995E0 AS DECIMAL(10,2)) AS v",
    "SELECT CAST(1.005E0 AS DECIMAL(10,2)) AS v",
    "SELECT TRY_CONVERT(DECIMAL(10,2), 1.005E0) AS v",
    "SELECT CAST(e_flt AS decimal(10,2)) AS v FROM w_edge",
)


def fn03_keys(env):
    from tsql_translator import tsql
    from tsql_translator import tsql_schema
    from tsql_translator import tsql_convert as tc
    reads = _tool(env, "tsql_read_cast_matrix")
    index = reads.required_index(reads.required_cells())
    seed = {c.key: c for c in tc.seed_conversions()}
    looked = []
    real = tc.lookup

    def recording(source, target_type, engine, mode, syntax="cast", table=None, shape=tc.SHAPE_ANY):
        looked.append((tc.type_key(source), tc.type_key(target_type), engine, syntax, shape))
        return real(source, target_type, engine, mode, syntax, table, shape)
    before = tc.install(seed)
    keys, missing, refused = set(), [], []
    try:
        contexts = reads.static_contexts(tsql, tsql_schema, "read")
        tc.lookup = recording
        for text in FN03_CASES:
            for target in env.targets:
                del looked[:]
                result = tsql.translate(text, contexts[target])
                found = {(reads.required_key(s, t, shape, syntax), engine) for s, t, engine, syntax, shape in looked
                         if s and t and tc.type_family(s) == "float" and tc.type_family(t) == "decimal"}
                if not result.ok or not found:
                    missing.append((text, target, result.ok))
                keys |= found
        tc.lookup = real
        for key, engine in sorted(keys):
            cells = index.get(key) or []
            if not cells:
                missing.append((key, engine))
            for c in cells:
                result = tsql.translate(c["tsql"], contexts[engine])
                if not result.ok:
                    refused.append((c["id"], engine, result.refusal.message[:80]))
    finally:
        tc.lookup = real
        tc.install(before)
    env.check("FN-03: the cases look up %d required keys of float to decimal (with the engine), each with required "
              "cells (literal, expression and column shapes, CAST and TRY_CAST)" % len(keys), keys and not missing,
              missing[:4])
    env.check("FN-03: every required cell of those keys translates with the seed table on its engine (%d cells): a "
              "measurement can certify the keys" % sum(len(index.get(k) or []) for k, _ in keys), not refused,
              refused[:4])


CHECKS = [judge_check_error, class_bound_cover, write_set, oracle_date_writes, scale_cover, fn03_keys]
