"""Static checks of the read-CAST matrix and its generator (shape keys, parameter domains, the LOUD switch, the
held-out cells), the judge of the write matrix and the compare rules of the engine harness.

* ``error_classes``: Msg 248, 292 and 294 are overflows, Msg 293 a conversion error, Msg 292 and 8115 also a
  truncation, and Msg 8115 meets DatetimeFieldOverflow, ORA-01873 and ORA-01841; two errors that do not mean the same
  (Msg 245 against ORA-01438) stay without a common class.
* ``strict_compare``: the strict compare of the harness compares floats at 17 significant digits, the scale of a
  decimal (not on an Oracle NUMBER without a scale), the case of a uniqueidentifier text, and a date with a datetime
  at midnight only on an Oracle DATE; the corpus compare keeps its rules; a PostgreSQL real is read as its binary32
  value with extra_float_digits 3 (an environment without psycopg names that check NOT RUN).
* ``judge_rules``: the judge of the matrices uses the strict compare, and its KNOWN classes have bounds (fixture-date:
  less than one second and no fraction on the target; pg_precision: one microsecond).
* ``read_cells``: the cast cells have edge values in every shape, the shape key of their shape, the nchar census, every
  typed-text source in the shapes that need no row, and no LOWER around a uniqueidentifier.
* ``shape_keys_owner``: the shape key of every (shape, source) and of the implicit operands is the shape that the edge
  pass gives the operand (``tsql_edges.shape_of``; a money literal in the form of B08). This check fails while
  ``shape_of`` gives N'..' the shape "expression".
* ``implicit_cells``: two-type cells for every context of the edge pass, only the pairs that SQL Server converts
  implicitly, a type query of both values and of the edge result, and T-SQL that parses.
* ``held_out``: the held-out cells are disjoint from the training cells, ``--allowlist`` never reads them (negative
  control), and ``--held-out-gate`` fails a SILENT held-out cell.
* ``generator_rules``: negative controls of ``allowlist_entries``: an ERR_CLASS cell stops the run; REFUSED cells
  never certify; a SILENT member refuses its family for its shape only; a family without a PASS of a shape is refused
  for it; the LOUD switch; a literal-only failure refuses the literal shape and is a literal defect; a context-shape
  failure with a passing sibling is a context defect; an unmeasured read entry is refused; the parameter domain of a
  certified family; implicit cells refuse their context, not the CAST; the script stops on a measurement of another
  table and on one that names no table.
* ``measured_table``: ``--measure`` writes the digest of the table that the measuring translator loaded.
"""

import ast
import contextlib
import hashlib
import io
import json
import re
import tempfile
from pathlib import Path

from .helpers import tool


def error_classes(env):
    engines = tool("check_tsql_engines")
    pairs = [("Msg 248: The conversion of the varchar value '3000000000' overflowed an int column.", "postgres",
              "NumericValueOutOfRange: integer out of range"),
             ("Msg 248: The conversion of the varchar value overflowed an int column.", "oracle",
              "ORA-01438: value larger than specified precision allowed for this column"),
             ("Msg 294: The conversion from char data type to money resulted in a money overflow error.", "postgres",
              "NumericValueOutOfRange: numeric field overflow"),
             ("Msg 293: Cannot convert char value to money. The char value has incorrect syntax.", "oracle",
              "ORA-01722: invalid number"),
             ("Msg 293: Cannot convert char value to money. The char value has incorrect syntax.", "postgres",
              "InvalidTextRepresentation: invalid input syntax for type numeric"),
             ("Msg 292: There is insufficient result space to convert a smallmoney value to varchar.", "oracle",
              "ORA-12899: value too large for column"),
             ("Msg 292: There is insufficient result space to convert a smallmoney value to char.", "postgres",
              "NumericValueOutOfRange: value overflows numeric format"),
             ("Msg 8115: Arithmetic overflow error converting expression to data type datetime.", "postgres",
              "DatetimeFieldOverflow: date/time field value out of range"),
             ("Msg 8115: Arithmetic overflow error converting expression to data type datetime.", "oracle",
              "ORA-01873: the leading precision of the interval is too small"),
             ("Msg 8115: Arithmetic overflow error converting expression to data type datetime.", "oracle",
              "ORA-01841: (full) year must be between -4713 and +9999, and not be 0"),
             ("Msg 8115: Arithmetic overflow error converting numeric to data type varchar.", "oracle",
              "ORA-12899: value too large for column"),
             ("Msg 8115: Arithmetic overflow error converting numeric to data type varchar.", "postgres",
              "StringDataRightTruncation: value too long for type character varying(5)")]
    missing = [(m[:8], t, g[:24]) for m, t, g in pairs
               if not engines.error_classes("mssql", m) & engines.error_classes(t, g)]
    env.check("Msg 248, 292, 293, 294 and the 8115 pairs have a class in common with the target errors",
              not missing, missing)
    controls = [("Msg 245: Conversion failed when converting the varchar value '1e5' to data type tinyint.", "oracle",
                 "ORA-01438: value larger than specified precision allowed for this column"),
                ("Msg 8134: Divide by zero error encountered.", "postgres", "InvalidTextRepresentation: x")]
    joined = [(m[:8], t) for m, t, g in controls if engines.error_classes("mssql", m) & engines.error_classes(t, g)]
    env.check("errors of different meaning still have no common class (Msg 245 against ORA-01438: the target "
              "accepted a text that SQL Server rejects)", not joined, joined)


def _result(rows, exact, kinds, scales=None, types=None):
    return {"ok": True, "error": None, "columns": ["v"], "rows": rows, "exact": exact, "kinds": kinds,
            "scales": scales or ["value"], "types": types or [None]}


def strict_compare(env):
    eng = tool("tsql_engine")
    from decimal import Decimal
    import uuid
    texts = [eng.exact_text(1.5000000000000002), eng.exact_text(Decimal("12.50")), eng.exact_text(Decimal("12.5"), 2),
             eng.exact_text(Decimal("12.500"), None), eng.exact_text(uuid.UUID("6f9619ff-8b86-d011-b42d-00c04fc964ff")),
             eng.exact_text(eng.binary32(12.345))]
    env.check("exact_text keeps 17 digits of a float, the scale of a decimal (of the value or of the column), "
              "strips it without a column scale, and gives a uniqueidentifier in upper case",
              texts == ["1.5000000000000002", "12.50", "12.50", "12.5", "6F9619FF-8B86-D011-B42D-00C04FC964FF",
                        "12.345000267028809"], texts)
    cases = [
        ("float at the 16th digit", _result([["1.5"]], [["1.5"]], ["float"]),
         _result([["1.5"]], [["1.5000000000000002"]], ["float"]), True, False),
        ("decimal scale", _result([["12.5"]], [["12.50"]], ["num"]), _result([["12.5"]], [["12.5"]], ["num"]),
         True, False),
        ("Oracle NUMBER without a scale", _result([["12.5"]], [["12.50"]], ["num"]),
         _result([["12.5"]], [["12.5"]], ["num"], scales=[None]), True, True),
        ("date against a PostgreSQL timestamp at midnight", _result([["2024-02-29"]], [["2024-02-29"]], ["date"]),
         _result([["2024-02-29 00:00:00"]], [["2024-02-29 00:00:00"]], ["datetime"], types=["timestamp"]),
         True, False),
        ("date against an Oracle DATE at midnight", _result([["2024-02-29"]], [["2024-02-29"]], ["date"]),
         _result([["2024-02-29 00:00:00"]], [["2024-02-29 00:00:00"]], ["datetime"], types=[eng.ORACLE_DATE]),
         True, True),
        ("uniqueidentifier text in lower case", _result([["6F9619FF-8B86-D011-B42D-00C04FC964FF"]],
                                                        [["6F9619FF-8B86-D011-B42D-00C04FC964FF"]], ["str"]),
         _result([["6f9619ff-8b86-d011-b42d-00c04fc964ff"]], [["6f9619ff-8b86-d011-b42d-00c04fc964ff"]], ["str"]),
         False, False),
        ("float against a NUMBER of 38 digits", _result([["0.333333333"]], [["0.3333333333333333"]], ["float"]),
         _result([["0.33333333333333333333333333333333333333"]], [["0.33333333333333333333333333333333333333"]],
                 ["num"], scales=[None]), True, True),
    ]
    wrong = []
    for name, ref, got, lax, strict in cases:
        found = (eng.compare(ref, got, False)["equal"], eng.compare(ref, got, False, strict=True)["equal"])
        if found != (lax, strict):
            wrong.append((name, found))
    env.check("the strict compare finds the float, scale, case and date differences that the corpus compare "
              "accepts, and keeps the equal values of an Oracle NUMBER and an Oracle DATE", not wrong, wrong)
    lacking = eng.compare(_result([["1"]], [["1"]], ["num"]), {"columns": ["v"], "rows": [["1"]], "kinds": ["num"]},
                          False, strict=True)
    env.check("a strict compare of a result without exact values is not equal (no silent fallback)",
              not lacking["equal"] and "no exact values" in (lacking["diff"] or ""), lacking)
    name = "a PostgreSQL real is read as its binary32 value (the value of a SQL Server real)"
    try:
        loader = eng.float4_loader()(700)
    except ImportError as exc:
        env.not_run(name, "the psycopg loader needs the module psycopg, which this environment does not have (%s)"
                    % exc)
    else:
        values = [loader.load(b"12.345"), loader.load(memoryview(b"-Infinity"))]
        env.check(name, values[0] == eng.binary32(12.345) and values[0] != 12.345 and values[1] == float("-inf"),
                  values)
    opener = env.function("tests/engines/tsql_engine.py", "open")
    text = ast.unparse(opener) if opener else ""
    env.check("the harness connection of PostgreSQL sets extra_float_digits %d and registers the float4 loader"
              % eng.PG_EXTRA_FLOAT_DIGITS,
              "extra_float_digits" in text and "register_loader('float4', float4_loader())" in text
              and eng.PG_EXTRA_FLOAT_DIGITS == 3, opener is not None)
    take = env.function("tests/engines/tsql_engine.py", "_take_rows")
    env.check("every fetched result carries the exact values, the column types and the scales",
              take is not None and all("res['%s']" % k in ast.unparse(take) for k in ("exact", "types", "scales")))


def judge_rules(env):
    eng = tool("tsql_engine")
    matrix = tool("tsql_write_matrix")
    ref = _result([["2024-02-29 13:45:10.123"]], [["2024-02-29 13:45:10.123"]], ["datetime"])
    cases = [("fixture-date, the fraction dropped", ref,
              _result([["2024-02-29 13:45:10"]], [["2024-02-29 13:45:10"]], ["datetime"]), "oracle", True, (),
              "KNOWN"),
             ("fixture-date, one minute off", ref,
              _result([["2024-02-29 13:46:10"]], [["2024-02-29 13:46:10"]], ["datetime"]), "oracle", True, (),
              "SILENT"),
             ("fixture-date, a fraction on the target", ref,
              _result([["2024-02-29 13:45:10.5"]], [["2024-02-29 13:45:10.5"]], ["datetime"]), "oracle", True, (),
              "SILENT"),
             ("pg_precision, one microsecond", _result([["2024-02-29 13:45:10.1234567"]],
                                                       [["2024-02-29 13:45:10.1234567"]], ["datetime"]),
              _result([["2024-02-29 13:45:10.123457"]], [["2024-02-29 13:45:10.123457"]], ["datetime"]), "postgres",
              False, ("W09",), "KNOWN"),
             ("pg_precision, one millisecond", ref,
              _result([["2024-02-29 13:45:10.124"]], [["2024-02-29 13:45:10.124"]], ["datetime"]), "postgres", False,
              ("W09",), "SILENT"),
             ("decimal scale", _result([["12.5"]], [["12.50"]], ["num"]), _result([["12.5"]], [["12.5"]], ["num"]),
              "postgres", False, (), "SILENT")]
    got = [(name, matrix.judge(r, g, None, eng, None, False, t, fixture_date=f, warnings=w)[0], want)
           for name, r, g, t, f, w, want in cases]
    env.check("the judge compares strictly and bounds its KNOWN classes (fixture-date below one second with no "
              "fraction on the target, pg_precision one microsecond)", all(g == w for _, g, w in got),
              [(n, g) for n, g, w in got if g != w])
    result = env.function("tools/tsql_write_matrix.py", "_result")
    env.check("the result of a matrix cell keeps the exact values, types and scales of the harness",
              result is not None and all(k in ast.unparse(result) for k in ("'exact'", "'types'", "'scales'")))
    reads = tool("tsql_read_cast_matrix")
    assign = env.function("tools/tsql_read_cast_matrix.py", "assign_cell")
    env.check("the assignment column of the read matrix compares strictly too",
              assign is not None and "strict=True" in ast.unparse(assign) and reads.LOUD_DEFAULT == "refuse")


def read_cells(env):
    from tsql_translator import tsql_convert
    reads = tool("tsql_read_cast_matrix")
    cells = reads.cells()
    tags = {}
    for c in cells:
        tags.setdefault((c["shape"], c["source"]), set()).add(c["tag"])
    short = [(shape, key) for (shape, key), found in tags.items()
             if shape not in ("volatile", "seq") + reads.LISTED_SHAPES and found != set(reads.edges(key))]
    env.check("every shape of the cast cells reads every edge value of its source",
              not short and tags.get(("volatile", "si")) == {"v1"}, short[:6])
    keys = [c["id"] for c in cells if c["shape_key"] != reads.SHAPE_KEYS[c["shape"]]
            or c["shape_key"] not in tsql_convert.SHAPES]
    env.check("shape keys: every cast cell carries the shape key of its shape", not keys and set(reads.SHAPE_KEYS)
              == set(reads.SHAPES), keys[:4])
    typed = [(shape, key) for key in reads.EXPR_SOURCES for shape in ("derived", "cte", "values", "case", "iif",
                                                                      "coalesce", "subq", "cte_shadow")
             if (shape, key) not in tags]
    env.check("shape keys: every typed-text source (time, datetimeoffset, nchar) has the column and expression "
              "shapes that need no row of w_edge", not typed, typed)
    families = {tsql_convert.type_family(tsql_convert.type_key(c["source_type"])) for c in cells
                if c["source"] != "seq"}
    targets = {tsql_convert.type_family(tsql_convert.type_key(c["type"])) for c in cells}
    census = set(tsql_convert.CENSUS)
    env.check("every family of the census is a source and a target of the cast cells (nchar included)",
              census <= families and census <= targets, (sorted(census - families), sorted(census - targets)))
    lowered = [c["id"] for c in cells if "LOWER(" in c["tsql"].upper()]
    uid = [c for c in cells if c["type"] == "uniqueidentifier"]
    env.check("no cell reads a uniqueidentifier through LOWER; it reads CAST(.. AS varchar(36)) with its case",
              not lowered and uid and all(c["tsql"].count("AS varchar(36))") >= 1 for c in uid), lowered[:3])
    text, check = reads.assign_text({"source": "uid", "type": "uniqueidentifier", "tag": "v1"})
    env.check("the assignment column reads a uniqueidentifier without LOWER", "LOWER(" not in check.upper(), check)
    pairs = reads.load_siblings()
    listed = {(c["source"], c["type"], c["syntax"]) for c in cells if c["shape"] in reads.LISTED_SHAPES}
    missing = [pair for pair in pairs if pair not in listed]
    env.check("every sibling pair of the read-CAST census (%d) has cells "
              "in the cast set" % len(pairs), pairs and not missing, missing[:6])
    requested = {(c["source"], c["type"]) for c in cells if c["id"].startswith(reads.PREFIX + "req_")}
    want = {("varchar(40)", "datetime2(7)"), ("varchar(40)", "time(0)"), ("datetimeoffset(7)", "smalldatetime"),
            ("datetimeoffset(7)", "datetimeoffset(0)"), ("time(7)", "datetimeoffset(7)"), ("varchar(40)", "date")}
    env.check("the AM/PM, datetimeoffset, time to datetimeoffset and offset cells are in the cast set",
              want <= requested, sorted(want - requested))
    ids = [c["id"] for c in cells]
    env.check("the listed cells keep the cell ids unique", len(ids) == len(set(ids)), len(ids) - len(set(ids)))


def _operand_shape(tsql_edges, sqlglot, dialect, operand):
    from sqlglot import exp
    if operand.startswith("$") or operand.startswith("-$"):
        operand = operand.replace("$", "", 1)
    tree = sqlglot.parse_one("SELECT CAST(%s AS int) AS v" % operand, read=dialect)
    return tsql_edges.shape_of(tree.find(exp.Cast).this)


def shape_keys_owner(env):
    import sqlglot
    from tsql_translator import tsql_dialects
    from tsql_translator import tsql_edges
    reads = tool("tsql_read_cast_matrix")
    seen, wrong = set(), []
    for shape in reads.SHAPES:
        for key in reads._shape_sources(shape):
            for tag in reads._shape_tags(shape, key)[:1]:
                operands = []
                reads.shape_text(shape, key, tag, lambda x: operands.append(x) or "1")
                if not operands or (shape, key) in seen:
                    continue
                seen.add((shape, key))
                found = _operand_shape(tsql_edges, sqlglot, tsql_dialects.TsqlX, operands[0])
                if found != reads.SHAPE_KEYS[shape]:
                    wrong.append((shape, key, operands[0][:40], found))
    implicit = {}
    for c in reads.implicit_cells():
        implicit.setdefault((c["template"], c["form"], c["source"]), c)
    for (name, form, key), c in implicit.items():
        operand = reads.literal(key, c["tag"]) if form == "lit" else (
            reads.typed_text(key, c["tag"]) if name == "values" or key in reads.EXPR_SOURCES else reads._col(key))
        found = _operand_shape(tsql_edges, sqlglot, tsql_dialects.TsqlX, operand)
        if found != c["shape_key"]:
            wrong.append(("implicit:" + name, key, operand[:40], found))
    env.check("shape keys: the shape key of every (shape, source) of the cast cells and of the implicit operands is "
              "tsql_edges.shape_of of the operand (fails while shape_of gives N'..' the shape "
              "expression)", not wrong, sorted(set((w[0].split(":")[0], w[1], w[3]) for w in wrong))[:8])


def implicit_cells(env):
    import sqlglot
    from tsql_translator import tsql_convert
    from tsql_translator import tsql_dialects
    reads = tool("tsql_read_cast_matrix")
    cells = reads.implicit_cells()
    contexts = {c["context"] for c in cells}
    env.check("implicit: two-type cells for every context of the edge pass (%d cells)" % len(cells),
              set(tsql_convert.EDGE_CONTEXTS) <= contexts, sorted(set(tsql_convert.EDGE_CONTEXTS) - contexts))
    two = [c for c in cells if c["partner"] is not None]
    same = [c["id"] for c in two if reads.source_type(c["source"]) == reads.source_type(c["partner"])]
    env.check("implicit: a cell of two values has two different types", two and not same, same[:4])
    pairs = {(reads.implicit_family(c["source"]), reads.implicit_family(c["partner"])) for c in two}
    env.check("implicit: only the pairs that SQL Server converts implicitly (no uuid with a number, no date with a "
              "time), and a text with a date, a number with a datetime",
              ("uuid", "int") not in pairs and ("date", "time") not in pairs and ("text", "datetime") in pairs
              and ("int", "datetime") in pairs and ("date", "datetime") in pairs, sorted(pairs)[:4])
    probes = [c["id"] for c in two if c["rule"] in ("precedence", "first") and not (
        c["type_probe"] and c["partner_probe"] and c["required_probe"])]
    single = [c["id"] for c in cells if c["partner"] is None and not c["required_type"]]
    env.check("implicit: a type query of both values and of the edge result (or the declared result of a function "
              "argument)", not probes and not single, (probes[:3], single[:3]))
    edges = {}
    for c in cells:
        if c["form"] == "col":
            edges.setdefault((c["context"], c["source"], c["partner"]), set()).add(c["tag"])
    missing = [(c, k) for c in tsql_convert.EDGE_CONTEXTS for k in ("dtm", "date", "vc")
               if c not in ("argument", "like") and not (c == "arithmetic" and k == "date")
               and not any(x == c and y == k and set(reads.implicit_tags(k, b)) <= found
                           for (x, y, b), found in edges.items())]
    env.check("implicit: the date, datetime and text sources of every context have their edge values (a date has no "
              "arithmetic: Msg 206)", not missing, missing[:4])
    e1 = [c for c in cells if c["template"] == "isnull" and c["source"] == "dtm" and c["partner"] == "date"]
    env.check("implicit: there is a cell of this form (ISNULL of a date column that is NULL with a datetime value)",
              e1 and e1[0]["tsql"].startswith("SELECT ISNULL(e.e_date, e.e_dtm)"), e1[:1] and e1[0]["tsql"])
    sample, broken = {}, []
    for c in cells:
        sample.setdefault((c["template"], c["form"]), c)
    for c in sample.values():
        for text in (c["tsql"], c["type_probe"], c["partner_probe"], c["required_probe"]):
            if text is None:
                continue
            try:
                sqlglot.parse(text, read=tsql_dialects.TsqlX)
            except Exception as exc:
                broken.append((c["id"], repr(exc)[:100]))
    env.check("implicit: the T-SQL and the type queries of a cell of each template parse (%d cells)" % len(sample),
              not broken, broken[:3])


def _row(cell_id, shape, source_type, target_type, statuses, syntax="cast", source="x", tag="v1", form="cast",
         **extra):
    reads_keys = {"col": "column", "lit": "literal", "expr": "expression", "subq": "expression",
                  "coalesce": "expression", "derived": "column"}
    row = {"id": cell_id, "kind": "cast", "shape": shape, "shape_key": reads_keys.get(shape), "source": source,
           "tag": tag, "form": form, "syntax": syntax, "type": target_type, "mssql_source_type": source_type,
           "targets": {t: {"status": statuses.get(t, "REFUSED_OK")} for t in ("oracle", "postgres")}}
    row.update(extra)
    return row


def _generate(tc, reads, entries, rows, loud="refuse"):
    base = {e.key: e for e in entries}
    details = {}
    made, summary = reads.allowlist_entries({r["id"]: r for r in rows}, base, tc, loud=loud, details=details)
    with tempfile.TemporaryDirectory(prefix="tsqlt-gm-") as tmp:
        path = Path(tmp) / "allow.py"
        path.write_text(tc.allow_text(made, "gm check", "gm measurement"), encoding="utf-8")
        table = tc.load_allow(path)
    return table, summary, details


def _found(tc, table, source, target, engine, shape, syntax="cast", mode="read"):
    entry = tc.lookup(source, target, engine, mode, syntax, table, shape)
    return entry.recipe if entry is not None else None


def generator_rules(env):
    from tsql_translator import tsql_convert as tc
    reads = tool("tsql_read_cast_matrix")
    any_ = tc.ANY
    text_int = tc.Conversion("varchar", "int", "postgres", any_, "cast", "x07_cast_text_int", evidence=("seed",))
    money_bit = tc.Conversion("money", "bit", "oracle", any_, "cast", "x17_cast_bit", evidence=("seed",))
    assign = tc.Conversion("int", "int", "postgres", "write", "assign", tc.RECIPE_NATIVE, evidence=("seed",))
    rows = [_row("r1", "col", "varchar(40)", "int", {"postgres": "REFUSED"}),
            _row("r2", "expr", "varchar(40)", "int", {"postgres": "REFUSED_OK"})]
    table, _, _ = _generate(tc, reads, [text_int, money_bit, assign], rows)
    got = [_found(tc, table, "varchar(40)", "int", "postgres", "column"),
           _found(tc, table, "varchar(40)", "int", "postgres", tc.SHAPE_ANY),
           (table.get(money_bit.key) or money_bit).evidence,
           _found(tc, table, "int", "int", "postgres", tc.SHAPE_ANY, "assign", "write")]
    env.check("generator: REFUSED and REFUSED_OK cells never certify a recipe, an allowed read entry that no cell "
              "measured is refused (evidence unmeasured), an assign entry stays",
              got == [tc.RECIPE_REFUSE, None, (reads.UNMEASURED,), tc.RECIPE_NATIVE], got)

    dec_text = tc.Conversion("decimal", "varchar", "postgres", any_, "cast", "x09_cast_text", evidence=("seed",))
    rows = [_row("s1", "col", "decimal(7,2)", "varchar(40)", {"postgres": "PASS"}),
            _row("s2", "col", "decimal(38,4)", "varchar(40)", {"postgres": "SILENT"}),
            _row("s3", "expr", "decimal(7,2)", "varchar(40)", {"postgres": "PASS"}),
            _row("s4", "lit", "decimal(4,2)", "varchar(40)", {"postgres": "PASS"}),
            _row("s5", "expr", "decimal(38,4)", "varchar(5)", {"postgres": "PASS"})]
    table, _, _ = _generate(tc, reads, [dec_text], rows)
    got = [_found(tc, table, "decimal(5,2)", "varchar(40)", "postgres", "column"),
           _found(tc, table, "decimal(5,2)", "varchar(30)", "postgres", "expression"),
           _found(tc, table, "decimal(4,2)", "varchar(40)", "postgres", "literal"),
           _found(tc, table, "decimal(5,2)", "varchar(30)", "postgres", tc.SHAPE_ANY)]
    env.check("generator: a SILENT member refuses its family for its shape only; the family is written per shape "
              "(no shape-free entry: a lookup without a shape refuses)",
              got == [tc.RECIPE_REFUSE, "x09_cast_text", "x09_cast_text", None], got)
    expression = tc.lookup("decimal(5,2)", "varchar(30)", "postgres", "read", "cast", table, "expression")
    domain = expression.param_domain if expression is not None else None
    env.check("generator: a certified family gets the parameter classes of the passing cells of its kept shapes as "
              "its param_domain",
              domain == "source.dclass=p1_9s1|p29_38s1; target.lclass=holds|short; pair=p1_9s1/holds|p29_38s1/short"
              and tc.param_admits(domain, "decimal(7,2)", "varchar(40)")
              and not tc.param_admits(domain, "decimal(7,2)", "varchar(3)")
              and not tc.param_admits(domain, "decimal(38,2)", "varchar(60)")
              and tc.param_admits(domain, "decimal(5,2)", "varchar(30)")
              and tc.param_admits(domain, "decimal(38,2)", "varchar(3)")
              and not tc.param_admits(domain, "decimal(10,2)", "varchar(30)")
              and not tc.param_admits(domain, "decimal(7,2)", "varchar(max)"), domain)
    outside = [_found(tc, table, "decimal(12,2)", "varchar(30)", "postgres", "expression"),
               _found(tc, table, "decimal(5,0)", "varchar(30)", "postgres", "expression"),
               _found(tc, table, "decimal(7,2)", "varchar(max)", "postgres", "literal"),
               _found(tc, table, "decimal(7,2)", "varchar(5000)", "postgres", "expression")]
    env.check("lookup enforces the param_domain: a parameter class that no cell measured (precision 10-18, scale 0, "
              "max, a length over the Oracle bound) refuses", outside == [None, None, None, None], outside)
    try:
        tc.parse_param_domain("source.length<=10")
        grammar = False
    except ValueError:
        grammar = True
    env.check("generator: a param_domain outside the grammar is an error", grammar)
    vc_dto = tc.Conversion("varchar", "datetimeoffset", "postgres", any_, "cast", tc.RECIPE_DATE, evidence=("seed",))
    dto_rows = [_row("z1", "col", "varchar(40)", "datetimeoffset(3)", {"postgres": "PASS"}),
                _row("z2", "lit", "varchar(30)", "datetimeoffset(3)", {"postgres": "PASS"})]
    dto_table, _, _ = _generate(tc, reads, [vc_dto], dto_rows)
    got = [_found(tc, dto_table, "varchar(30)", "datetimeoffset(3)", "postgres", "literal"),
           _found(tc, dto_table, "varchar(40)", "datetimeoffset(3)", "postgres", "column")]
    env.check("generator: a text family to datetimeoffset is certified for the literal shape only "
              "(dto_scope)", got == [tc.RECIPE_DATE, tc.RECIPE_REFUSE], got)
    held = _row("rch_s6", "expr", "decimal(7,2)", "varchar(100)", {"postgres": "SILENT"}, kind="held_out")
    with_held, _, _ = _generate(tc, reads, [dec_text], rows + [held])
    trained, _, _ = _generate(tc, reads, [dec_text], rows + [_row("s6", "expr", "decimal(7,2)", "varchar(100)",
                                                                  {"postgres": "SILENT"})])
    env.check("held-out: --allowlist never reads a held-out cell (the same table), and the same SILENT cell in the "
              "training set refuses the family (negative control)",
              with_held == table and _found(tc, trained, "decimal(10,2)", "varchar(100)", "postgres",
                                            "expression") == tc.RECIPE_REFUSE)

    dates = tc.Conversion("datetime2", "datetime", "postgres", any_, "cast", tc.RECIPE_DATE, evidence=("seed",))
    rows = [_row("l1", "col", "datetime2(6)", "datetime", {"postgres": "LOUD"}, tag="max"),
            _row("l2", "col", "datetime2(6)", "datetime", {"postgres": "PASS"}),
            _row("l3", "expr", "datetime2(6)", "datetime", {"postgres": "PASS"}),
            _row("l4", "col", "datetime2(3)", "datetime", {"postgres": "PASS"})]
    refused, summary, details = _generate(tc, reads, [dates], rows, "refuse")
    allowed, _, _ = _generate(tc, reads, [dates], rows, "allow")
    got = [_found(tc, refused, "datetime2(6)", "datetime", "postgres", "column"),
           _found(tc, refused, "datetime2(3)", "datetime", "postgres", "column"),
           summary.get("pairs refused by the LOUD rule only"), len(details["loud_pairs"]),
           _found(tc, allowed, "datetime2(6)", "datetime", "postgres", "column")]
    env.check("generator: the LOUD switch refuses a pair whose bad cells are only LOUD (default refuse, counted) and "
              "keeps it with --loud allow; the family stays",
              got == [tc.RECIPE_REFUSE, tc.RECIPE_DATE, 1, 1, tc.RECIPE_DATE], got)

    floats = tc.Conversion("float", "float", "oracle", any_, "cast", "x00_float_cast", evidence=("seed",))
    rows = [_row("f1", "lit", "float", "float", {"oracle": "SILENT"}, tag="tiny"),
            _row("f2", "lit", "float", "float", {"oracle": "PASS"}),
            _row("f3", "col", "float", "float", {"oracle": "PASS"}),
            _row("f4", "expr", "float", "float", {"oracle": "PASS"})]
    table, _, details = _generate(tc, reads, [floats], rows)
    got = [_found(tc, table, "float", "float", "oracle", "literal"),
           _found(tc, table, "float", "float", "oracle", "column"),
           _found(tc, table, "float", "float", "oracle", "expression"), len(details["literal_defects"])]
    env.check("generator: literal-only bad cells refuse the literal shape and are listed as a literal defect; the "
              "column and expression conversions stay", got == [tc.RECIPE_REFUSE, "x00_float_cast",
                                                                     "x00_float_cast", 1], got)

    ntext = tc.Conversion("nvarchar", "int", "oracle", any_, "cast", "x07_cast_text_int", evidence=("seed",))
    rows = [_row("k1", "coalesce", "nvarchar(40)", "int", {"oracle": "LOUD"}, source="nvc"),
            _row("k2", "subq", "nvarchar(40)", "int", {"oracle": "PASS"}, source="nvc"),
            _row("k3", "col", "nvarchar(40)", "int", {"oracle": "PASS"}, source="nvc"),
            _row("k4", "lit", "nvarchar(2)", "int", {"oracle": "PASS"}, source="nvc")]
    table, _, details = _generate(tc, reads, [ntext], rows)
    got = [_found(tc, table, "nvarchar(40)", "int", "oracle", "expression"),
           [(d["cell"], d["context"]) for d in details["context_defects"]]]
    env.check("generator: a failure of a context shape whose isolating sibling passes is a context defect of its "
              "edge context, not a refusal of the conversion pair",
              got == ["x07_cast_text_int", [("k1@oracle", "result")]], got)
    rows = [_row("g1", "col", "nvarchar(40)", "int", {"oracle": "PASS"}, source="nvc"),
            _row("g2", "expr", "nvarchar(40)", "int", {"oracle": "REFUSED"}, source="nvc"),
            _row("g3", "lit", "nvarchar(2)", "int", {"oracle": "PASS"}, source="nvc")]
    table, _, _ = _generate(tc, reads, [ntext], rows)
    env.check("generator: a family without a PASS of a shape is refused for that shape (each lookup inside the "
              "measured parameter classes of the kept shapes)",
              [_found(tc, table, source, "int", "oracle", s) for source, s in (
                  ("nvarchar(40)", "column"), ("nvarchar(40)", "expression"), ("nvarchar(2)", "literal"))]
              == ["x07_cast_text_int", tc.RECIPE_REFUSE, "x07_cast_text_int"])

    to_dec = tc.Conversion("int", "decimal", "postgres", any_, "cast", "x00_decimal_cast", evidence=("seed",))
    to_dtm = tc.Conversion("date", "datetime", "postgres", any_, "cast", tc.RECIPE_DATE, evidence=("seed",))
    rows = [_row("c1", "col", "int", "decimal(10,3)", {"postgres": "PASS"}),
            _row("c2", "expr", "int", "decimal(10,3)", {"postgres": "PASS"}),
            _row("c3", "lit", "int", "decimal(10,3)", {"postgres": "PASS"}),
            _row("c4", "col", "date", "datetime", {"postgres": "PASS"}),
            _row("c5", "expr", "date", "datetime", {"postgres": "PASS"})]

    def implicit(cell_id, context, source, partner, required, status):
        return _row(cell_id, "imp_col", source, partner, {"postgres": status}, syntax=context, kind="implicit",
                    context=context, shape_key="column", partner_shape_key="expression", mssql_partner_type=partner,
                    mssql_required_type=required)
    rows += [implicit("i1", "first", "datetime", "date", "date", "SILENT"),
             implicit("i2", "compare", "int", "decimal(7,2)", "decimal(12,2)", "PASS"),
             implicit("i3", "result", "int", "decimal(7,2)", "decimal(12,2)", "LOUD"),
             implicit("i4", "first", "date", "datetime", "datetime", "SILENT")]
    table, _, details = _generate(tc, reads, [to_dec, to_dtm], rows)
    got = [_found(tc, table, "date", "datetime", "postgres", "column", "first"),
           _found(tc, table, "date", "datetime2(3)", "postgres", "column", "first"),
           _found(tc, table, "date", "datetime", "postgres", "column", "cast"),
           _found(tc, table, "int", "decimal(12,2)", "postgres", "column", "result"),
           _found(tc, table, "int", "decimal(10,3)", "postgres", "column", "result"),
           _found(tc, table, "int", "decimal(10,3)", "postgres", "column", "compare"),
           details["implicit_evidence"].get("compare", {}).get("pass"),
           _found(tc, table, "int", "decimal(12,2)", "postgres", "column", "compare")]
    env.check("generator: an implicit SILENT cell refuses its context for the family of the edge (ISNULL of a "
              "date with a datetime), a LOUD one the exact edge, and the CAST and the other contexts stay for the "
              "measured parameter class (decimal(10,3): precision 10-18, scale above 0, which holds decimal(12,2) "
              "in the compare context)",
              got == [tc.RECIPE_REFUSE, None, tc.RECIPE_DATE, tc.RECIPE_REFUSE, "x00_decimal_cast",
                      "x00_decimal_cast", 1, "x00_decimal_cast"], got)

    try:
        _generate(tc, reads, [text_int], [_row("e1", "col", "varchar(40)", "int", {"postgres": "ERR_CLASS"})])
        stopped = False
    except reads.JudgeGap as gap:
        stopped = gap.cells == ["e1@postgres"]
    env.check("generator: an ERR_CLASS cell stops the run as a judge gap", stopped)
    with tempfile.TemporaryDirectory(prefix="tsqlt-gm-") as tmp:
        base_path, out_path, measured = Path(tmp) / "base.py", Path(tmp) / "out.py", Path(tmp) / "m.jsonl"
        base_path.write_text(tc.allow_text([text_int], "gm base", None), encoding="utf-8")
        rows = [_row("p1", "col", "varchar(40)", "int", {"postgres": "PASS"})]

        def run(meta, row):
            measured.write_text("\n".join(json.dumps(x) for x in ({"meta": meta}, row)) + "\n", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                return reads.main(["--allowlist", "--measured", str(measured), "--allow-base", str(base_path),
                                   "--allow-out", str(out_path)])
        codes = [run({"allow_sha256": "0" * 64}, rows[0]), out_path.exists(), run({}, rows[0]), out_path.exists(),
                 run({"allow_sha256": reads.allow_digest(base_path)},
                     _row("e2", "col", "varchar(40)", "int", {"postgres": "ERR_CLASS"})), out_path.exists()]
    env.check("generator: the tool stops on a measurement of another table or of no named table (exit 2) and on a "
              "judge gap (exit 1), and writes no table", codes == [2, False, 2, False, 1, False], codes)
    writer = env.function("tools/tsql_read_cast_matrix.py", "allowlist")
    calls = {ast.unparse(n.func) for n in ast.walk(writer) if isinstance(n, ast.Call)} if writer else set()
    env.check("generator: the tool writes the table through tsql_convert.allow_text and reads it back with "
              "load_allow, with the LOUD switch (default refuse) and the details file",
              {"tc.allow_text", "tc.load_allow"} <= calls and reads.LOUD_RULES == {"refuse": ("SILENT", "LOUD"),
                                                                                  "allow": ("SILENT",)})


def measured_table(env):
    from tsql_translator import tsql_convert as tc
    digest = tool("tsql_read_cast_matrix").allow_digest(tc.ALLOW_PATH)
    measure = env.function("tools/tsql_read_cast_matrix.py", "measure")
    env.check("measure: the meta of a measurement has the SHA-256 of the table of the imported translator",
              re.fullmatch("[0-9a-f]{64}", digest) is not None
              and digest == hashlib.sha256(tc.ALLOW_PATH.read_bytes()).hexdigest()
              and measure is not None
              and "'allow_sha256': allow_digest(tsql_convert.ALLOW_PATH)" in ast.unparse(measure), digest)


def held_out(env):
    reads = tool("tsql_read_cast_matrix")
    held = reads.held_out_cells()
    train = {c["id"] for c in reads.cells()} | {c["id"] for c in reads.implicit_cells()}
    groups = {c["group"] for c in held}
    env.check("held-out: %d cells with their own prefix, disjoint from the training cells, with sibling sources and "
              "targets, new texts, bare literals and partner edge values" % len(held),
              all(c["id"].startswith(reads.HELD_PREFIX) for c in held) and not train & {c["id"] for c in held}
              and {"sibling_source", "sibling_target", "text_varchar", "text_nvarchar", "literal", "union_partner",
                   "coalesce_partner"} <= groups, sorted(groups))
    with tempfile.TemporaryDirectory(prefix="tsqlt-gm-") as tmp:
        path = Path(tmp) / "held.jsonl"

        class Args:
            held_out_gate = str(path)

        def gate(status):
            rows = [{"meta": {}}, {"id": held[0]["id"], "kind": "held_out",
                                   "targets": {"oracle": {"status": "PASS"}, "postgres": {"status": status}}}]
            path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                return reads.held_out_gate(Args)
        codes = [gate("PASS"), gate("LOUD"), gate("SILENT"), gate("ERR_CLASS")]
    env.check("held-out: the gate passes PASS and LOUD (friction) cells and fails a SILENT or ERR_CLASS cell",
              codes == [0, 0, 1, 1], codes)


CHECKS = [error_classes, strict_compare, judge_rules, read_cells, shape_keys_owner, implicit_cells, held_out,
          generator_rules, measured_table]
