"""Static checks of group GF (levers and tools) of.

Its levers are the tools themselves; these checks prove that the tools measure what the round needs, with no engine:

* ``edge_fixture``: the edge-value table ``w_edge`` and the PostgreSQL tables ``w_pg`` / ``w_rpbag`` of
  ``tools/tsql_corpus_from_probe.py`` are in the extras SQL of the three engines and in the dml catalogue with the
  SQL Server types, no text is '' and ``w_pg.name`` is an Odoo translated jsonb
  column on PostgreSQL.
* ``read_matrix_cells``: ``tools/tsql_read_cast_matrix.py`` has one cell id per cell, every (source type, target
  type) pair of the census with CAST and TRY_CAST, every one-value shape for every column type, every edge row read
  by a column cell, a SQL Server type probe for every cell but NEXT VALUE FOR, and T-SQL that parses.
* ``allowlist_tool``: ``--allowlist`` with the generator rules: a family with a silent member is refused for its
shape (also the family of a passing pair,
  with the silent cell as evidence), a KNOWN cell that differs by more than a microsecond is silent, a measured pair
  that only refuses is refused, a pair that the base does not certify is never admitted, an entry that no cell
  measured is refused ("unmeasured"), the assignment of a pair whose SQL Server assignment differs from its CAST is
  refused, and the file is written only through ``tsql_convert.allow_text`` (``load_allow`` reads it back).
* ``write_matrix_v3``: the new cells of ``tools/tsql_write_matrix.py`` (CTE shadows, nested set operations, bit
  pairs, text pairs, edge sources, PostgreSQL writes) have unique ids; a shadow CTE has the name of a catalogue table
  and a decoy column of another type; the PostgreSQL target is a translated jsonb column; a sequence value is checked by
  its value and both matrices reset the sequence counters; the corpus exporter writes one case per new cell; the shapes
  that
  ``check_tsql.py`` reads (SYNTAXES, PAIR_SYNTAXES) did not change.
* ``internal_gate``: Part A of ``check_tsql.py`` and the static gates of the matrices use one pattern of an internal
  refusal and find it in a coverage refusal and an internal error; a sample of every write-matrix syntax, pair group,
  new cell kind and read-matrix shape translates with no internal refusal on both targets.
* ``clock_marks``: item H3: the 35 TRY_PARSE cases of a time-only text read as a date are marked as clock cases in
  ``tools/tsql_dates_cases.json`` (``clock``, ``mssql_clock``) and in the dates corpus (``expect.mssql.clock_date``),
  the case tool marks the same cases, and the engine harness compares such a reference with the date of its run and
  every other value unchanged.
* ``perf_lanes``: ``tools/tsql_perf_lanes.py`` times every call statement of ``tsql._pipeline``, restores the
  functions it patches
  perf tools do.
* ``measure_tools``: the finish fixes of the measurement (step 2): the type probe reads each SQL_VARIANT_PROPERTY
  value as a typed value, the judge gets the rows of the cell SELECT itself, an assignment DIFF leaves a native or
  later assign entry of the base, and two SQL Server errors with one message number are SAME.
"""

import ast
import copy
import importlib.util
import json
import re
import sys
import tempfile
from pathlib import Path

_TOOLS = {}


def _tool(env, name):
    module = _TOOLS.get(name)
    if module is None:
        path = env.tool_dir / "tools" / ("%s.py" % name)
        spec = importlib.util.spec_from_file_location(name, str(path))
        module = importlib.util.module_from_spec(spec)
        sys.modules.setdefault(name, module)
        spec.loader.exec_module(module)
        _TOOLS[name] = module
    return module


def _harness(env):
    path = str(env.tool_dir / "tests")
    if path not in sys.path:
        sys.path.insert(0, path)
    import check_tsql_engines
    return check_tsql_engines


def edge_fixture(env):
    from tsql_translator import tsql_convert
    from tsql_translator import tsql_schema
    fixture = _tool(env, "tsql_corpus_from_probe")
    columns = fixture.W_EDGE_COLUMNS
    keys = [c[0] for c in columns]
    tags = {k: [t for key, t, _ in fixture.W_EDGE_ROWS if key == k] for k in keys}
    env.check("w_edge: every source type has the values v1 and v2", all({"v1", "v2"} <= set(t) for t in tags.values()),
              {k: t[:3] for k, t in tags.items() if not {"v1", "v2"} <= set(t)})
    env.check("w_edge: one row id per (type, tag), from 1 in list order",
              sorted(fixture.W_EDGE_ID.values()) == list(range(1, len(fixture.W_EDGE_ROWS) + 1)),
              len(fixture.W_EDGE_ID))
    env.check("w_edge: no value is '' (Oracle stores it as NULL)", all(v != "" for _, _, v in fixture.W_EDGE_ROWS))
    extras = env.tool_dir / "tests" / "tsql_fixture" / "extras"
    missing = []
    for engine in ("mssql", "postgres", "oracle"):
        text = (extras / ("dml.%s.sql" % engine)).read_text(encoding="utf-8")
        for n, (key, _, value) in enumerate(fixture.W_EDGE_ROWS, 1):
            row = "INSERT INTO w_edge (id, %s) VALUES (%d, %s)" % (fixture.W_EDGE_COLUMN[key][1], n,
                                                                  fixture.edge_literal(key, value, engine))
            if row not in text:
                missing.append((engine, n))
        for table in ("CREATE TABLE w_edge (", "CREATE TABLE w_pg (", "CREATE TABLE w_rpbag ("):
            if table not in text:
                missing.append((engine, table))
    env.check("w_edge, w_pg and w_rpbag: every table and edge row is in the dml extras SQL of the three engines",
              not missing, missing[:6])
    docs = json.loads((env.corpus / "schema_fixture.json").read_text(encoding="utf-8"))["catalogues"]["dml"]
    wrong = []
    for target in env.targets:
        for key, column, mssql_type, _, _, _ in columns:
            found = _catalogue_type(docs[target], "w_edge", column)
            if found is None or tsql_convert.type_key(found) != tsql_convert.type_key(mssql_type):
                wrong.append((target, column, found, mssql_type))
    env.check("w_edge: the dml catalogue of both targets types every column with its SQL Server type", not wrong,
              wrong[:5])
    pg = [c for t in docs["postgres"]["tables"] if t["name"] in ("w_pg", "w_rpbag") for c in t["columns"]
          if c["name"] == "name"]
    kinds = [(c["type"], tsql_schema.jsonb_kind(c.get("field")) if c["type"] == "jsonb" else None) for c in pg]
    env.check("w_pg and w_rpbag: name is an Odoo translated jsonb column on PostgreSQL",
              kinds == [("jsonb", "translate"), ("jsonb", "translate")], kinds)
    ora = [c for o in docs["oracle"]["objects"] if o["name"] in ("W_PG", "W_RPBAG") for c in o["columns"]
           if c["name"] == "NAME"]
    env.check("w_pg and w_rpbag: name is a text column on Oracle",
              [c["data_type"].startswith("VARCHAR2") for c in ora] == [True, True], [c["data_type"] for c in ora])


def _catalogue_type(doc, table, column):
    if doc.get("kind") == "oracle":
        for obj in doc["objects"]:
            if obj["name"].lower() == table:
                for c in obj["columns"]:
                    if c["name"].lower() == column:
                        return c.get("tsql_type")
        return None
    for t in doc["tables"]:
        if t["name"] == table:
            for c in t["columns"]:
                if c["name"] == column:
                    return c.get("tsql_type")
    return None


CENSUS_SOURCES = ("tinyint", "smallint", "int", "bigint", "decimal(7,2)", "money", "float", "bit", "date", "datetime",
                  "datetime2(6)", "uniqueidentifier", "varchar(40)", "time(3)", "smallmoney", "real",
                  "datetimeoffset(3)", "smalldatetime")
CENSUS_TARGETS = ("tinyint", "smallint", "int", "bigint", "decimal(5,2)", "decimal(38,0)", "money", "smallmoney",
                  "float", "real", "bit", "char(5)", "varchar(5)", "varchar(40)", "nvarchar(40)", "varchar(max)",
                  "date",
                  "time(3)", "datetime", "smalldatetime", "datetime2(3)", "datetimeoffset(3)", "uniqueidentifier")


def read_matrix_cells(env):
    import sqlglot
    from tsql_translator import tsql_convert
    from tsql_translator import tsql_dialects
    reads = _tool(env, "tsql_read_cast_matrix")
    cells = reads.cells()
    ids = [c["id"] for c in cells]
    env.check("read-CAST matrix: one id per cell (%d cells)" % len(cells), len(ids) == len(set(ids)) and cells,
              len(ids) - len(set(ids)))
    keys = {}
    for c in cells:
        if c["shape"] in ("col", "expr"):
            keys.setdefault((tsql_convert.type_key(c["source_type"]), tsql_convert.type_key(c["type"])), set()).add(
                c["form"])
    missing = [(s, t) for s in CENSUS_SOURCES for t in CENSUS_TARGETS
               if not {"cast", "try_cast"} <= keys.get((tsql_convert.type_key(s), tsql_convert.type_key(t)), set())]
    env.check("read-CAST matrix: every pair of the census (%d source x %d target types) has CAST and TRY_CAST cells"
              % (len(CENSUS_SOURCES), len(CENSUS_TARGETS)), not missing, missing[:6])
    shapes = {(c["shape"], c["source"], c["type"]) for c in cells}
    absent = [(shape, key, t) for shape in reads.ONE_VALUE_SHAPES for key in reads.COLUMN_SOURCES
              for t in reads.TARGET_TYPES if (shape, key, t) not in shapes]
    absent += [("seq", "seq", t) for t in reads.TARGET_TYPES if ("seq", "seq", t) not in shapes]
    env.check("read-CAST matrix: every one-value shape (%s) and NEXT VALUE FOR has a cell for every column type and "
              "target type" % ", ".join(reads.ONE_VALUE_SHAPES), not absent, absent[:6])
    fixture = _tool(env, "tsql_corpus_from_probe")
    read_rows = {(c["source"], c["tag"]) for c in cells if c["shape"] == "col"}
    unread = [(k, t) for k, t, _ in fixture.W_EDGE_ROWS if (k, t) not in read_rows and t != reads.VOLATILE_PARTNER]
    env.check("read-CAST matrix: every edge row of w_edge is read by a column cell (the row %s is the partner of the "
              "random pick of a volatile cell)" % reads.VOLATILE_PARTNER, not unread, unread[:6])
    probes = [c["id"] for c in cells if (c["type_probe"] is None) != (c["shape"] == "seq")]
    env.check("read-CAST matrix: every cell but NEXT VALUE FOR has a SQL Server type probe of its source value",
              not probes, probes[:4])
    sample = {}
    for c in cells:
        sample.setdefault((c["shape"], c["form"]), c)
    broken = []
    for c in sample.values():
        for text in (c["tsql"], c["type_probe"]):
            if text is None:
                continue
            try:
                sqlglot.parse(text, read=tsql_dialects.TsqlX)
            except Exception as exc:
                broken.append((c["id"], repr(exc)[:120]))
    env.check("read-CAST matrix: the T-SQL and the type probe of a cell of each shape and form parse (%d cells)"
              % len(sample), not broken, broken[:3])
    env.check("read-CAST matrix: the variant type of a SQL_VARIANT_PROPERTY row gives the type key text",
              [reads.variant_type(r) for r in (("numeric", "38", "4", "17"), ("datetime2", "27", "6", "8"),
                                               ("nvarchar", "0", "0", "80"), ("real", "24", "0", "4"),
                                               ("tinyint", "3", "0", "1"), (None, None, None, None))]
              == ["decimal(38,4)", "datetime2(6)", "nvarchar(40)", "real", "tinyint", None])


def _row(cell_id, source_type, target_type, syntax, statuses, assign=None, rows=None):
    row = {"id": cell_id, "mssql_source_type": source_type, "type": target_type, "syntax": syntax,
           "targets": {t: {"status": s} for t, s in statuses.items()}}
    if assign:
        row["assign"] = {"status": assign}
    if rows:
        row["mssql"] = {"rows": rows[0]}
        for t, s in statuses.items():
            if s == "KNOWN":
                row["targets"][t]["rows"] = rows[1]
    return row


def allowlist_tool(env):
    from tsql_translator import tsql_convert as tc
    reads = _tool(env, "tsql_read_cast_matrix")
    family = tc.Conversion("decimal", "varchar", "postgres", tc.ANY, "cast", tc.RECIPE_NATIVE, failure="none",
                           evidence=("seed",))
    guard = tc.Conversion("int", "tinyint", "postgres", tc.ANY, "cast", "int_range_guard", bounds="tinyint",
                          evidence=("seed",))
    other = tc.Conversion("money", "bit", "oracle", tc.ANY, "cast", tc.RECIPE_NATIVE, evidence=("seed",))
    base = {e.key: e for e in (family, guard, other)}
    measured = {
        "a": _row("a", "decimal(7,2)", "varchar(40)", "cast", {"oracle": "REFUSED", "postgres": "PASS"}),
        "b": _row("b", "decimal(38,4)", "varchar(40)", "cast", {"oracle": "REFUSED", "postgres": "SILENT"}),
        "c": _row("c", "int", "tinyint", "cast", {"oracle": "REFUSED_OK", "postgres": "PASS"}, assign="DIFF"),
        "d": _row("d", "date", "int", "cast", {"oracle": "REFUSED_OK", "postgres": "REFUSED_OK"}),
        "e": _row("e", "bit", "money", "cast", {"oracle": "PASS", "postgres": "PASS"}),
        "f": _row("f", "datetime2(7)", "varchar(40)", "cast", {"oracle": "REFUSED", "postgres": "KNOWN"},
                  rows=([["2024-02-29 13:45:10.1234567"]], [["2024-02-29 13:45:10.123457"]])),
        "g": _row("g", "datetime2(6)", "varchar(40)", "cast", {"oracle": "REFUSED", "postgres": "KNOWN"},
                  rows=([["2024-02-29 13:45:10.123456"]], [["2024-02-29 13:46:10.123456"]])),
    }
    time_text = tc.Conversion("datetime2", "varchar", "postgres", tc.ANY, "cast", "d23_text", evidence=("seed",))
    base[time_text.key] = time_text
    entries, _ = reads.allowlist_entries(measured, base, tc)
    with tempfile.TemporaryDirectory(prefix="ov-v3-gf-") as tmp:
        path = Path(tmp) / "allow.py"
        path.write_text(tc.allow_text(entries, "gf check", "gf measurement"), encoding="utf-8")
        table = tc.load_allow(path)

    def found(source, target, engine, mode="read", syntax="cast"):
        entry = tc.lookup(source, target, engine, mode, syntax, table)
        return (entry.recipe, entry.mode) if entry is not None else None
    want = [(("decimal(7,2)", "varchar(40)", "postgres"), (tc.RECIPE_REFUSE, tc.ANY)),
            (("decimal(38,4)", "varchar(40)", "postgres"), (tc.RECIPE_REFUSE, tc.ANY)),
            (("int", "tinyint", "postgres"), ("int_range_guard", tc.ANY)),
            (("int", "tinyint", "postgres", "write", "assign"), (tc.RECIPE_REFUSE, "write")),
            (("int", "tinyint", "oracle", "write", "assign"), (tc.RECIPE_REFUSE, "write")),
            (("date", "int", "postgres"), (tc.RECIPE_REFUSE, "read")),
            (("bit", "money", "postgres"), None), (("bit", "money", "oracle"), None),
            (("datetime2(7)", "varchar(40)", "postgres"), (tc.RECIPE_REFUSE, tc.ANY)),
            (("datetime2(6)", "varchar(40)", "postgres"), (tc.RECIPE_REFUSE, tc.ANY))]
    got = [(args, found(*args)) for args, _ in want]
    env.check("allowlist: a family with a silent member is refused (the passing decimal(7,2) pair too), an assignment "
              "DIFF refuses the assignment, a refused-only pair is refused, an uncertified pair is never admitted, a "
              "KNOWN cell of a minute is silent and refuses the d23_text family",
              got == want, [g for g, w in zip(got, want) if g != w])
    kept = table.get(family.key)
    env.check("allowlist: a family refused for a silent member carries that cell as evidence (not the passing one)",
              kept is not None and kept.recipe == tc.RECIPE_REFUSE and tuple(kept.evidence) == ("b@postgres",),
              kept and (kept.recipe, kept.evidence))
    unmeasured = table.get(other.key)
    env.check("allowlist: an entry that no cell measured is refused with the evidence 'unmeasured'",
              unmeasured is not None and unmeasured.recipe == tc.RECIPE_REFUSE
              and tuple(unmeasured.evidence) == ("unmeasured",), unmeasured)
    tree = env.tree("tools/tsql_read_cast_matrix.py")
    writer = env.function("tools/tsql_read_cast_matrix.py", "allowlist")
    calls = {ast.unparse(n.func) for n in ast.walk(writer) if isinstance(n, ast.Call)} if writer else set()
    literal = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
               and re.search(r"\b(ENTRIES|FORMAT|FIELDS) = ", n.value)]
    env.check("allowlist: the tool writes the file through tsql_convert.allow_text and reads it back with load_allow, "
              "and holds no text of the file format", {"tc.allow_text", "tc.load_allow"} <= calls and not literal,
              (sorted(calls), literal[:2]))


def write_matrix_v3(env):
    from tsql_translator import tsql_schema
    matrix = _tool(env, "tsql_write_matrix")
    cells = matrix.cells()
    ids = [c["id"] for c in cells]
    env.check("write matrix: one id per cell (%d cells)" % len(cells), len(ids) == len(set(ids)),
              len(ids) - len(set(ids)))
    new = matrix.cte_cells()
    kinds = {c["syntax"] for c in new}
    env.check("write matrix: the v3 cells have every shadow syntax, every set-operation syntax, the fixed CTE and PostgreSQL "
              "writes and the fixed star (V5), two-sequence (V8) and deep (H2) writes",
              set(matrix.SHADOW_SYNTAX) | set(matrix.TRIPLE_SYNTAX) | {"shadow", "pg", "star", "seq2", "deep"} <= kinds,
              sorted(kinds))
    docs = json.loads((env.corpus / "schema_fixture.json").read_text(encoding="utf-8"))["catalogues"]["dml"]
    tables = {t["name"]: {c["name"]: c for c in t["columns"]} for t in docs["postgres"]["tables"]}
    shadows = []
    for syntax, template, _, _, _ in matrix.SHADOW_SYNTAXES:
        name = re.match(r"WITH (\w+) AS", template).group(1)
        if name not in tables and "{d}" not in template:
            shadows.append((syntax, name))
    decoys = [(f, d) for f, d in matrix.DECOY.items() if d not in tables["w_bag"]
              or _family(tables["w_bag"][d]["tsql_type"]) == f]
    env.check("write matrix: a shadow CTE has the name of a catalogue table or a decoy column of w_bag of another "
              "type than the target", not shadows and not decoys, (shadows, decoys))
    kind = tsql_schema.jsonb_kind(tables["w_rpbag"]["name"].get("field"))
    targets = {re.match(r"INSERT INTO (\w+) \(code, name\)", tsql).group(1) if re.match(
        r"INSERT INTO (\w+) \(code, name\)", tsql) else None for _, tsql in matrix.PG_WRITES}
    env.check("write matrix: the PostgreSQL writes insert into the translated jsonb column w_rpbag.name",
              kind == "translate" and targets == {"w_rpbag"}, (kind, targets))
    seq_items = [matrix._shown("t_int", "int", ("seq",)), matrix._shown("t_dt2", "date", ("member:dtm",)),
                 matrix._shown("t_vc40", "text", ("ci",))]
    env.check("write matrix: a sequence value is checked by its value, a random row by its membership, a text by "
              "UPPER(RTRIM(..))", seq_items[0] == "t_int AS v" and "'member'" in seq_items[1]
              and seq_items[2] == "UPPER(RTRIM(t_vc40)) AS v", seq_items)
    seq = [c["id"] for c in cells if "seq" in (matrix.PAIR[c["pair"]][4] if c.get("pair") else
                                               matrix.SOURCE.get(c["source"], (None,) * 5)[4] or ())
           and "'set'" in c["check"]]
    env.check("write matrix: no cell of a sequence source or pair shows the value as set or NULL only", not seq,
              seq[:4])
    resets = []
    for file_name in ("tools/tsql_write_matrix.py", "tools/tsql_read_cast_matrix.py"):
        fn = env.function(file_name, "measure")
        if fn is None or "reset_counters" not in ast.unparse(fn):
            resets.append(file_name)
    env.check("write and read matrices: --measure puts the sequence counters back before a NEXT VALUE FOR cell",
              not resets, resets)
    measured = {}
    for c in new:
        measured[c["id"]] = dict(c, mssql={"ok": True, "error": None, "columns": ["v"], "rows": [["1"]],
                                           "row_count": 1},
                                 targets={t: {"status": "PASS", "detail": None, "sql": "x", "warnings": [],
                                              "refuse": None, "rows": None} for t in env.targets})
    cases = matrix.corpus_cases(measured)
    env.check("write matrix: the corpus exporter writes one case per passing v3 cell (ids %s..)" % matrix.PREFIX,
              len(cases) == len(new) and all(c["id"].startswith(matrix.PREFIX) for c in cases),
              (len(cases), len(new)))
    env.check("write matrix: SYNTAXES rows have 5 fields and PAIR_SYNTAXES rows 6 (the shape that check_tsql.py "
              "write_conversion_check reads)", all(len(r) == 5 for r in matrix.SYNTAXES)
              and all(len(r) == 6 for r in matrix.PAIR_SYNTAXES))


def _gate_sample(matrix, reads):
    cells = matrix.cells()
    picked, seen = [], set()

    def take(cell, key):
        if key not in seen:
            seen.add(key)
            picked.append(("write", cell["id"], cell["tsql"]))
    cte_pairs = {"txt_case", "txt_blank", "bit_mon", "col_bit_int", "dec38_20_seq"}
    for c in cells:
        syntax, source = c["syntax"], c["source"]
        pair = c.get("pair")
        if syntax in matrix.SYNTAX:
            if source in matrix.EDGE_KEYS or source in ("seq_div", "rand_row_dtm"):
                take(c, ("source", source))
            take(c, ("syntax", syntax))
        elif syntax in matrix.PAIR_SYNTAX:
            take(c, ("pair", syntax, pair if pair in cte_pairs else None))
        elif syntax in matrix.SHADOW_SYNTAX:
            take(c, ("shadow", syntax, c["target"] in ("vc40", "int") and c["target"]))
        elif syntax in matrix.TRIPLE_SYNTAX:
            take(c, ("triple", syntax, source))
        else:
            take(c, ("fixed", c["id"]))
    for c in reads.cells():
        if c["type"] in ("varchar(40)", "tinyint") and c["source"] in ("vc", "int", "dec", "dtm", "seq", "time3"):
            key = ("read", c["shape"], c["form"], c["type"])
            if key not in seen:
                seen.add(key)
                picked.append(("read", c["id"], c["tsql"]))
    return picked


def internal_gate(env):
    import check_tsql
    from tsql_translator import tsql
    reads = _tool(env, "tsql_read_cast_matrix")
    matrix = _tool(env, "tsql_write_matrix")
    env.check("internal gate: Part A of check_tsql.py and the static gates of the matrices use one pattern",
              (check_tsql.INTERNAL.pattern, check_tsql.INTERNAL.flags)
              == (reads.INTERNAL.pattern, reads.INTERNAL.flags),
              (check_tsql.INTERNAL.pattern, reads.INTERNAL.pattern))
    refusal = tsql.Refusal("R25", "This T-SQL construct is not supported by the translator: internal: an INSERT value "
                                  "for column t_vc40 on the final tree (write coverage: the conversion point gave it no "
                                  "decision)")
    error = tsql.Refusal("R25", "This T-SQL construct is not supported by the translator: internal error KeyError")
    plain = tsql.Refusal("R25", "This T-SQL construct is not supported by the translator: TOP .. PERCENT needs rule "
                                "Q02")

    class Result:
        def __init__(self, refusal):
            self.ok, self.refusal = refusal is None, refusal
    found = [bool(fn(Result(r))) for fn in (check_tsql.internal_refusal, reads.internal_refusal)
             for r in (refusal, error, plain, None)]
    env.check("internal gate: a coverage refusal and an internal error are internal refusals, an ordinary refusal and "
              "a translation are not (both gates)", found == [True, True, False, False] * 2, found)
    part_a = env.function("tests/check_tsql.py", "part_a_corpus")
    env.check("internal gate: Part A judges every corpus translation with internal_refusal",
              part_a is not None and "internal_refusal(result)" in ast.unparse(part_a))
    contexts = {(mode, t): env_context(env, t, mode) for mode in ("read", "write") for t in env.targets}
    failing = []
    sample = _gate_sample(matrix, reads)
    for mode, cell_id, text in sample:
        for target in env.targets:
            result = tsql.translate(text, contexts[(mode, target)])
            message = reads.internal_refusal(result)
            if message:
                failing.append("%s %s: %s" % (cell_id, target, message[message.find("internal"):][:90]))
    env.check("internal gate: a sample of every write-matrix syntax, pair group, cell kind and read-matrix shape "
              "(%d statements) has no internal refusal on both targets"
              % len(sample), not failing, failing[:6])


def env_context(env, target, mode):
    from tsql_translator import tsql
    return tsql.Context(target=target, mode=mode, schema=env.schema("dml", target), options=tsql.Options())


def clock_marks(env):
    dates_tool = _tool(env, "tsql_dates_cases")
    from tsql_translator import tsql_dates
    generated = {c["id"] for c in dates_tool.parse_cases(tsql_dates) if c.get("clock")}
    records = json.loads((env.tool_dir / "tools" / "tsql_dates_cases.json").read_text(encoding="utf-8"))["cases"]
    marked = {r["id"]: r for r in records if r.get("clock")}
    env.check("the case tool marks the 35 TRY_PARSE cases of a time-only text read as a date as clock cases",
              len(generated) == 35 and set(marked) == generated, (len(generated), sorted(generated ^ set(marked))[:4]))
    stale = [cid for cid, r in marked.items() if not re.match(r"^\d{4}-\d{2}-\d{2}$", r.get("mssql_clock") or "")
             or r["mssql_clock"] not in json.dumps([r.get("mssql_result"), r.get("mssql_check")])]
    env.check("every clock case records the SQL Server date of its reference (mssql_clock, in its rows)",
              not stale, stale[:4])
    corpus = json.loads((env.corpus / "dates.json").read_text(encoding="utf-8"))["cases"]
    clocked = {c["id"]: c["expect"]["mssql"]["clock_date"] for c in corpus
               if c["expect"]["mssql"].get("clock_date")}
    want = {"dates/" + cid: r["mssql_clock"] for cid, r in marked.items()}
    env.check("the dates corpus carries expect.mssql.clock_date on exactly these cases", clocked == want,
              sorted(set(clocked) ^ set(want))[:4])
    fixture = _tool(env, "tsql_corpus_from_probe")
    import sqlglot
    item = fixture.finish_items("dates", [dict(records[0], **{"mssql_clock": "2026-11-08"})], sqlglot)
    env.check("the corpus tool writes mssql_clock as expect.mssql.clock_date",
              item and item[0]["expect"]["mssql"].get("clock_date") == "2026-11-08")
    engines = _harness(env)
    exp = {"columns": [], "rows": [], "row_count": 0, "affected": 1, "check_columns": ["id", "c0", "c1", "c2"],
           "check_rows": [["90", "2026-11-08", "2026-11-08 13:45:00", "13:45:00"]], "check_row_count": 1,
           "error": None, "truncated": False, "clock_date": "2026-11-08"}
    ref = {"ok": True, "columns": [], "rows": [], "row_count": 0, "affected": 1}
    today = {"ok": True, "columns": ["id", "c0", "c1", "c2"], "rows": [["90", "2026-11-09", "2026-11-09 13:45:00",
                                                                       "13:45:00"]], "row_count": 1}
    moved = copy.deepcopy(today)
    moved["rows"][0][3] = "13:46:00"
    before = copy.deepcopy(exp)
    results = [engines.expected_problem(engines.with_clock(exp, "2026-11-09"), ref, today, False, False),
               engines.expected_problem(engines.with_clock(exp, "2026-11-09"), ref, moved, False, False),
               engines.expected_problem(exp, ref, today, False, False),
               engines.expected_problem(engines.with_clock(exp, None), ref, today, False, False)]
    env.check("the harness compares a clock reference with the date of its run (equal), and still finds a change "
              "of another value, and the date of the recording alone is a change",
              results[0] is None and all(r is not None for r in results[1:]) and exp == before, results)
    run_case = env.function("tests/engines/check_tsql_engines.py", "run_case")
    text = ast.unparse(run_case) if run_case else ""
    env.check("run_case applies with_clock to a case with a clock date before it compares the reference",
              0 <= text.find("with_clock(") < text.find("expected_problem("), run_case is not None)


def perf_lanes(env):
    import inspect

    from tsql_translator import tsql
    perf = _tool(env, "tsql_perf_lanes")
    pipeline = env.function("tsql.py", "_pipeline")
    names = perf.steps_of(pipeline) if pipeline is not None else []
    functions = [n for n in names if inspect.isfunction(_resolve(tsql, n))
                 and ("." not in n or inspect.ismodule(getattr(tsql, n.split(".")[0], None)))]
    before = {n: _resolve(tsql, n) for n in functions}
    timer = perf.StepTimer()
    patched, restore = perf.patch_steps(tsql, timer)
    try:
        missing = [n for n in functions if n not in patched]
    finally:
        restore()
    after = {n: _resolve(tsql, n) for n in functions}
    hooks = ["walk", "type_tree", "tsql_expr.assign_conversion", "tsql_expr.final_write_check",
             "tsql_expr.final_volatile_check", "tsql_expr.final_cast_check", "output_check",
             "tsql_expr.emitted_volatile_check"]
    env.check("perf lanes: the step table times every function that tsql._pipeline calls (%d), the G0 hooks too"
              % len(functions), functions and not missing and all(h in patched for h in hooks),
              (missing, [h for h in hooks if h not in patched]))
    env.check("perf lanes: the tool puts back every function that it patches", before == after,
              [n for n in functions if before[n] is not after[n]])
    env.check("perf lanes: the write and read matrix cases are generated, the others hand-written",
              [perf.group_of(i) for i in ("dml/mx_upd_lit_int_all", "dml/rcm_cx_1", "dml/u15_update", "dml/class_x")]
              == ["generated", "generated", "hand", "hand"])
    samples = [list(range(1, 101)), [5.0], list(range(1, 21)), [3.0, 1.0, 2.0]]
    env.check("perf lanes: the p95 is the nearest rank (as the perf report tools compute it)",
              [perf.pct(s, 95) for s in samples] == [_verdict_p95(s) for s in samples] == [96, 5.0, 20, 3.0],
              [perf.pct(s, 95) for s in samples])


def _verdict_p95(values):
    s = sorted(values)
    return s[max(0, min(len(s) - 1, int(round(0.95 * len(s) + 0.5)) - 1))]


def _family(tsql_type):
    from tsql_translator import tsql_convert
    name = tsql_convert.type_family(tsql_convert.type_key(tsql_type))
    if name in ("tinyint", "smallint", "int", "bigint"):
        return "int"
    if name in ("varchar", "nvarchar", "char", "nchar"):
        return "text"
    if name in ("date", "datetime", "datetime2", "smalldatetime", "time", "datetimeoffset"):
        return "date"
    return {"uniqueidentifier": "uuid", "real": "float"}.get(name, name)


def _resolve(module, name):
    owner, _, attr = name.rpartition(".")
    target = getattr(module, owner, None) if owner else module
    return getattr(target, attr, None) if target is not None else None


def measure_tools(env):
    from tsql_translator import tsql_convert as tc
    reads = _tool(env, "tsql_read_cast_matrix")
    probes = [c["type_probe"] for c in reads.cells() if c["type_probe"]]
    bare = [p for p in probes if p.count("SQL_VARIANT_PROPERTY(") != p.count("CAST(SQL_VARIANT_PROPERTY(")]
    env.check("measure (step 2): the type probe of every cell reads each SQL_VARIANT_PROPERTY value as a typed value "
              "(%d probes)" % len(probes), probes and not bare, bare[:2])

    class Matrix:
        @staticmethod
        def _result(result, check):
            return {"ok": result["ok"], "error": result.get("error"), "rows": (check or {}).get("rows")}
    rows = (reads._rows({"ok": True, "rows": [["17"]]}, Matrix)["rows"],
            reads._rows({"ok": False, "error": "Msg 220"}, Matrix)["rows"])
    measure = env.function("tools/tsql_read_cast_matrix.py", "measure")
    calls = [ast.unparse(n.func) for n in ast.walk(measure) if isinstance(n, ast.Call)] if measure else []
    env.check("measure (step 2): the judge gets the rows of the cell SELECT itself on SQL Server and on both targets",
              rows == ([["17"]], None) and calls.count("_rows") >= 2 and "matrix._result" not in calls,
              (rows, calls.count("_rows")))

    native = tc.Conversion("varchar", "char", "postgres", "write", "assign", tc.RECIPE_NATIVE, evidence=("seed",))
    measured = {"h": _row("h", "varchar(40)", "char(5)", "cast", {"oracle": "PASS", "postgres": "PASS"},
                          assign="DIFF")}
    entries, _ = reads.allowlist_entries(measured, {native.key: native}, tc)
    with tempfile.TemporaryDirectory(prefix="ov-v3-gf-") as tmp:
        path = Path(tmp) / "allow.py"
        path.write_text(tc.allow_text(entries, "gf check", "gf measurement"), encoding="utf-8")
        table = tc.load_allow(path)
    got = []
    for engine in ("postgres", "oracle"):
        entry = tc.lookup("varchar(40)", "char(5)", engine, "write", "assign", table)
        got.append((entry.recipe, entry.mode) if entry is not None else None)
    env.check("measure (step 2): an assignment DIFF leaves a native assign entry of the base and refuses the "
              "assignment without one", got == [(tc.RECIPE_NATIVE, "write"), (tc.RECIPE_REFUSE, "write")], got)

    class Engines:
        error = None

        @classmethod
        def go(cls, target, text, check, db):
            return {"ok": False, "error": cls.error}, None

        @staticmethod
        def error_classes(target, error):
            return []
    cell = {"source": "vc", "type": "int", "tag": "v1"}
    ref = {"ok": False, "error": "Msg 248: The conversion of the varchar value '9999999999' overflowed an int column."}
    statuses = []
    for error in ("Msg 248: The conversion of the varchar value overflowed an int column.",
                  "Msg 245: Conversion failed when converting the varchar value 'x' to data type int."):
        Engines.error = error
        statuses.append(reads.assign_cell(Engines, Matrix, None, cell, ref, "db")["status"])
    env.check("measure (step 2): two SQL Server errors with one message number are SAME, two numbers DIFF",
              statuses == ["SAME", "DIFF"], statuses)


CHECKS = [edge_fixture, read_matrix_cells, allowlist_tool, write_matrix_v3, internal_gate, clock_marks, perf_lanes,
          measure_tools]
