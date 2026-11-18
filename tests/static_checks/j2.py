"""Static checks of group j2 (no engine, no database).

* ``planned_param_domain``: ``_planned_write_cut`` (tools/tsql_read_cast_matrix.py) checks every "assign"
  entry of a planned pair against the write set, also an entry of ``--allow-base`` with a ``param_domain`` (the
  committed table holds such entries, for example decimal into real, postgres, shape column, ``required:186``). With
  no write cell of the shape measured, or with a failing one, the entry is refused; with complete write keys it
  certifies again from the current cells.
* ``plus1000_exception``: two accepted exceptions of the one-case rule of the perf lanes
  (tools/tsql_perf_lanes.py) keeps 300 ms for every case and 20 ms for the p95 rule; the two declared exceptions are
  corpus cases: plus1000 (dml/mx_deep_plus1000) with 500 ms on each target (501 ms fails, 400 ms passes) and
  union1000x2 (dml/mx_deep_union1000x2) with 400 ms on each target (401 ms fails, 350 ms passes); another case
  at 301 ms fails and at 300 ms passes.
"""
import importlib
import sys


def _reads(env):
    path = str(env.tool_dir / "tools")
    if path not in sys.path:
        sys.path.insert(0, path)
    return importlib.import_module("tsql_read_cast_matrix")


def planned_param_domain(env):
    from tsql_translator import tsql_convert as tc
    reads = _reads(env)
    from .gq import _measured, _table
    source, target = "decimal", "real"
    writes = [c for c in reads.required_write_cells() if tc.type_family(tc.type_key(c["source_type"])) == source
              and c["type"] == target]
    casts = [c for c in reads.required_cells() if tc.type_family(tc.type_key(c["source_type"])) == source
             and c["type"] == target and c["syntax"] == "cast"]
    cells = casts + writes
    index = reads.required_index(cells)
    column = [c for c in writes if c["shape"] == "req_col"]
    pairs = {(tc.type_key(c["source_type"]), tc.type_key(c["type"])) for c in column}
    cast = tc.Conversion(source, target, "postgres", tc.ANY, "cast", "x00_float_cast", evidence=("seed",))
    native = tc.Conversion(source, target, "postgres", "write", "assign", tc.RECIPE_NATIVE, evidence=())
    held = tc.Conversion(source, target, "postgres", "write", "assign", tc.RECIPE_NATIVE,
                         evidence=("required:186", "%s@postgres" % column[0]["id"]), shape="column",
                         param_domain=tc.param_domain_text(source, target, pairs))
    probe = next(c for c in column if tc.type_key(c["source_type"]) == "decimal(38,0)")

    def state(rows):
        table, _, _ = _table(tc, reads, [cast, native, held], rows, index)
        entry = tc.lookup(probe["source_type"], target, "postgres", "write", "assign", table, "column")
        return None if entry is None else (entry.recipe, reads.required_mark(entry)[0])

    every = [_measured(c) for c in cells]
    failing = [dict(row, targets={"postgres": {"status": "SILENT"}, "oracle": {"status": "PASS"}})
               if row["id"] == probe["id"] else row for row in every]
    got = [state(every), state([_measured(c) for c in casts]), state(failing)]
    env.check("an assign entry of a planned pair with a param_domain in --allow-base (decimal into real, "
              "postgres, column) certifies from complete write keys, and is refused without the write cells of its "
              "shape or with a failing one",
              got == [(tc.RECIPE_NATIVE, "certified"), (tc.RECIPE_REFUSE, "refused"), (tc.RECIPE_REFUSE, "refused")],
              got)


def plus1000_exception(env):
    import json
    path = str(env.tool_dir / "tools")
    if path not in sys.path:
        sys.path.insert(0, path)
    perf = importlib.import_module("tsql_perf_lanes")
    plus, union = "dml/mx_deep_plus1000", "dml/mx_deep_union1000x2"
    other = "dml/mx_deep_rows1000"
    with open(env.tool_dir / "tests" / "tsql_corpus" / "dml.json", encoding="utf-8") as handle:
        ids = {case["id"] for case in json.load(handle)["cases"]}
    env.check("perf rule: one case at most 300 ms, the p95 rule 20 ms, the declared exceptions (corpus cases) "
              "plus1000 at 500 ms and union1000x2 at 400 ms",
              (perf.CASE_LIMIT_MS, perf.P5_LIMIT_MS, perf.CASE_LIMITS) == (300.0, 20.0, {plus: 500.0, union: 400.0})
              and {plus, union, other} <= ids, (perf.CASE_LIMIT_MS, perf.P5_LIMIT_MS, perf.CASE_LIMITS))
    got = [[row[:2] for row in perf.over_case_limit([(case_id, target, ms)])]
           for case_id, ms in ((plus, 501.0), (plus, 400.0), (plus, 500.0), (union, 401.0), (union, 350.0),
                               (union, 400.0), (other, 301.0), (other, 300.0))
           for target in ("oracle", "postgres")]
    want = [[[plus, "oracle"]], [[plus, "postgres"]], [], [], [], [], [[union, "oracle"]], [[union, "postgres"]],
            [], [], [], [], [[other, "oracle"]], [[other, "postgres"]], [], []]
    env.check("perf rule: plus1000 at 501 ms fails and at 400 or 500 ms passes on each target; union1000x2 at 401 ms "
              "fails and at 350 or 400 ms passes; another case at 301 ms fails and at 300 ms passes", got == want, got)
    mixed = perf.over_case_limit([(plus, "oracle", 405.0), (union, "oracle", 333.0), (union, "postgres", 410.0),
                                  (other, "oracle", 311.0), (plus, "postgres", 520.0), (other, "postgres", 141.0)])
    env.check("perf rule: the cases over their limit, the slowest first, with the limit of each",
              mixed == [[plus, "postgres", 520.0, 500.0], [union, "postgres", 410.0, 400.0],
                        [other, "oracle", 311.0, 300.0]], mixed)


CHECKS = [planned_param_domain, plus1000_exception]
