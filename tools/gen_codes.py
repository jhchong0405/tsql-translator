"""Write docs/codes.md: every refusal code and warning code with its text and one example.

usage: python tools/gen_codes.py [--check]

The texts come from ``tsql_translator.tsql_base`` (REFUSALS, REFUSAL_VARIANTS, WARNINGS, WARNING_VARIANTS). The
example of a code is the shortest corpus case that expects it (``tests/tsql_corpus``), or an entry of ``EXTRA``.
``--check`` exits 1 when docs/codes.md differs from the text that the generator writes (tests/test_codes_doc.py).
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "codes.md"
CORPUS = ROOT / "tests" / "tsql_corpus"
CATEGORIES = ("select", "funcs", "dates", "query", "dml")
MAX_EXAMPLE = 160
# Examples for the codes that no corpus case expects: (target, mode, T-SQL, options).
EXTRA = {
    "R02": ("postgres", "read", "SELECT 1 AS a\nGO 2", {}),
    "R08": ("postgres", "read", "SET LANGUAGE French; SELECT 1 AS a", {}),
    "R13": ("oracle", "read", "SELECT id FROM docs", {}),
    "R17": ("postgres", "write", "WITH t AS (SELECT TOP 2 * FROM customers ORDER BY city) DELETE FROM t", {}),
    "R26": ("postgres", "read", "WITH r (n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 3 UNION ALL "
            "SELECT n + 2 FROM r WHERE n < 3) SELECT n FROM r", {}),
    "R27": ("postgres", "read", "SELECT 1 AS a WHERE 'x' LIKE 'x[]'", {}),
    "R28": ("postgres", "read", "SELECT * FROM (SELECT city, customer_id FROM customers) s PIVOT (COUNT(customer_id), "
            "MAX(customer_id) FOR city IN ([A])) p", {}),
    "R30": ("postgres", "read", "SELECT customer_id FROM customers WHERE name = 'x' COLLATE Latin1_General_CI_AI", {}),
    "R33": ("postgres", "read", "SELECT OBJECT_ID(name) AS i FROM customers", {}),
    "R37": ("postgres", "read", "SELECT PATINDEX(name, 'abc') AS p FROM customers", {}),
    "R38": ("postgres", "read", "SELECT QUOTENAME(name, code) AS q FROM customers", {}),
    "R39": ("postgres", "read", "SELECT CONVERT(varchar(30), GETDATE(), 130) AS d", {}),
    "R40": ("postgres", "read", "SELECT TRY_PARSE('1,5' AS decimal(5,1) USING 'de-DE') AS v", {}),
    "R41": ("postgres", "read", "SELECT DATEADD(hour, 1, CAST('23:30' AS time)) AS t", {}),
    "R42": ("postgres", "read", "SELECT DATEPART(hour, COALESCE(CAST(NULL AS datetimeoffset(0)), "
            "CAST('2024-01-01 01:00:00 +08:00' AS datetimeoffset(0)))) AS h", {}),
    "R43": ("postgres", "read", "DECLARE @d datetime2 = '2024-01-01'; SELECT @d + 1 AS d", {}),
    "R44": ("oracle", "read", "SELECT id FROM sales.docs WHERE note = 'x'", {}),
    "R45": ("oracle", "read", "SELECT id FROM sales.docs WHERE shape IS NULL", {}),
    "R46": ("postgres", "write", "UPDATE product_template SET name = 'x' WHERE id = 1", {}),
    "R51": ("postgres", "read", "SELECT ((((...1...)))) AS v", {}),
    "W02": ("postgres", "read", "SELECT name FROM customers WHERE name = 'x'", {"text_rules": False}),
    "W12": ("postgres", "read", "SELECT standard_price FROM product_product WHERE id = 1", {"profile": "odoo"}),
    "W13": ("postgres", "read", "SELECT name FROM product_template WHERE id = 1", {"profile": "odoo"}),
    "W17": ("oracle", "read", "SELECT id FROM sales.docs ORDER BY body", {}),
}
# The codes without a fixed example: R29 (a column list over SELECT * that the translator cannot push into an APPLY
# subquery) and W27 (a message of the SQLGlot logger).
NO_EXAMPLE = {"R29", "W27"}
# The real text of an example that the file shows short.
BUILT = {"R51": "SELECT " + "(" * 3000 + "1" + ")" * 3000 + " AS v"}
# The catalogue of the examples on the Oracle tables SALES.DOCS and HR.DOCS.
EXTRA_ORACLE = {"kind": "oracle", "home": "APP", "account": "APP", "links": {}, "synonyms": [], "objects": [
    {"db": "APP", "owner": "SALES", "name": "DOCS", "type": "TABLE", "keys": [{"type": "P", "columns": ["ID"]}],
     "columns": [{"name": "ID", "data_type": "NUMBER", "precision": 10, "scale": 0, "nullable": False},
                 {"name": "NOTE", "data_type": "LONG", "nullable": True},
                 {"name": "SHAPE", "data_type": "SDO_GEOMETRY", "nullable": True},
                 {"name": "BODY", "data_type": "CLOB", "nullable": True}]},
    {"db": "APP", "owner": "HR", "name": "DOCS", "type": "TABLE", "keys": [],
     "columns": [{"name": "ID", "data_type": "NUMBER", "precision": 10, "scale": 0, "nullable": False}]}]}
# The catalogue of the EXTRA examples (Odoo-style columns of a PostgreSQL database).
EXTRA_SCHEMA = {"kind": "postgres", "database": "app", "tables": [
    {"name": "product_template", "kind": "table", "model": "product.template",
     "keys": [{"type": "P", "columns": ["id"]}],
     "columns": [{"name": "id", "type": "integer", "not_null": True},
                 {"name": "name", "type": "jsonb", "not_null": True,
                  "field": {"ttype": "char", "translate": True, "company_dependent": False}}]},
    {"name": "product_product", "kind": "table", "model": "product.product",
     "keys": [{"type": "P", "columns": ["id"]}],
     "columns": [{"name": "id", "type": "integer", "not_null": True},
                 {"name": "standard_price", "type": "jsonb", "not_null": False,
                  "field": {"ttype": "float", "translate": False, "company_dependent": True}}]}]}


def examples():
    """{code: (target, mode, T-SQL, options, category)} from the corpus (the shortest case per code)."""
    out = {}
    for category in CATEGORIES:
        doc = json.loads((CORPUS / ("%s.json" % category)).read_text(encoding="utf-8"))
        for case in doc["cases"]:
            text = case["tsql"].strip()
            if "\n" in text or len(text) > MAX_EXAMPLE or "`" in text or "|" in text or "  " in text:
                continue
            for target in ("postgres", "oracle"):
                expect = case["expect"].get(target) or {}
                if expect.get("skip"):
                    continue
                codes = [expect["refuse"]] if expect.get("refuse") else list(expect.get("warnings") or ())
                for code in codes:
                    have = out.get(code)
                    if have is None or len(text) < len(have[2]):
                        out[code] = (target, case["mode"], text, dict(case.get("options") or {}), category)
    return out


def text():
    sys.path.insert(0, str(ROOT))
    from tsql_translator import tsql_base
    found = examples()
    lines = ["# Refusal and warning codes", "",
             "This file is generated by `python tools/gen_codes.py` from `tsql_translator/tsql_base.py` and the corpus.",
             "Do not edit it by hand: `tests/test_codes_doc.py` compares it with the generator and translates every",
             "example.", "",
             "A refusal raises `Refused` with the code: the statement has no translation with a proved equal result.",
             "A warning is a `Note` of the `Translation`: the statement runs, and the text says what can differ.",
             "`{name}` in a text is filled in for the statement. R01, R03 and R10 name the usual forms around the",
             "statement; the complete list of what may come before or around it is the section \"One statement, and",
             "what may come with it\" of the [README](../README.md#one-statement-and-what-may-come-with-it).", ""]
    for title, table, variants in (("Refusals", tsql_base.REFUSALS, tsql_base.REFUSAL_VARIANTS),
                                   ("Warnings", tsql_base.WARNINGS, tsql_base.WARNING_VARIANTS)):
        lines += ["## %s" % title, "", "| Code | Text | Example |", "|---|---|---|"]
        for code in sorted(table):
            texts = [table[code]] + [v for k, v in sorted(variants.items()) if k.split("_", 1)[0] == code]
            shown = "<br>".join(t.replace("|", "\\|") for t in texts)
            example = found.get(code) or EXTRA.get(code)
            if example is None and code in NO_EXAMPLE:
                lines.append("| %s | %s | (no fixed example) |" % (code, shown))
                continue
            if example is None:
                raise SystemExit("no example for %s: add one to EXTRA" % code)
            target, mode, sql, options = example[:4]
            extra = []
            if mode == "write":
                extra.append("write")
            if options.get("profile"):
                extra.append("profile %s" % options["profile"])
            label = ", ".join([target] + extra)
            lines.append("| %s | %s | `%s` (%s) |" % (code, shown, sql.replace("|", "\\|").replace("\n", "\\n"),
                                                       label))
        lines.append("")
    return "\n".join(lines)


def all_examples():
    """[(code, target, mode, T-SQL, options, schema)] of the file (the codes of NO_EXAMPLE have none)."""
    found = examples()
    fixture = json.loads((CORPUS / "schema_fixture.json").read_text(encoding="utf-8"))["catalogues"]
    sys.path.insert(0, str(ROOT))
    from tsql_translator import tsql_base
    out = []
    for code in sorted(tsql_base.REFUSALS) + sorted(tsql_base.WARNINGS):
        if code in found:
            target, mode, sql, options, category = found[code]
            out.append((code, target, mode, sql, options, fixture[category][target]))
        elif code in EXTRA:
            target, mode, sql, options = EXTRA[code]
            if target == "oracle":
                schema = EXTRA_ORACLE
            elif "product_" in sql:
                schema = EXTRA_SCHEMA
            else:
                schema = fixture["dml" if mode == "write" else "select"][target]
            out.append((code, target, mode, BUILT.get(code, sql), options, schema))
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    new = text()
    if "--check" in argv:
        old = DOC.read_text(encoding="utf-8") if DOC.exists() else ""
        if old != new:
            print("docs/codes.md differs from the generator: run python tools/gen_codes.py")
            return 1
        print("docs/codes.md matches the generator")
        return 0
    DOC.parent.mkdir(parents=True, exist_ok=True)
    DOC.write_text(new, encoding="utf-8")
    print("wrote %s" % DOC)
    return 0


if __name__ == "__main__":
    sys.exit(main())
