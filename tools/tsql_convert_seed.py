"""Write the seed of the conversion table of the T-SQL translator.

usage: python tools/tsql_convert_seed.py --out FILE [--matrix FILE]

The seed (``tsql_convert.seed_conversions``) holds the recipe that the X and D rules give each pair of the census, a
refusal for the pairs that SQL Server rejects (Msg 529) and the "assign" entries of the conversion point. It is no
measurement: ``tools/tsql_read_cast_matrix.py --allowlist --allow-base FILE`` reads it as the table that a
certification starts from, and the package reads ``tsql_translator/tsql_convert_allow.py``. ``--matrix`` names a
measurement of ``tools/tsql_write_matrix.py --measure`` (one JSON line per cell), whose PASS cells are the evidence ids.
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tsql_translator.tsql_convert import (TARGETS, UUID, allow_text, seed_conversions, type_family,  # noqa: E402
                                          type_key)

MATRIX_SOURCE_TYPES = {
    "lit_int": "int", "lit_bigint": "decimal", "lit_dec": "decimal", "lit_money": "money", "lit_float": "float",
    "lit_text_num": "varchar", "lit_text_date": "varchar", "lit_text_uid": "varchar", "lit_bit": "bit",
    "lit_date": "date", "lit_datetime": "datetime", "lit_datetime2": "datetime2", "lit_time": "time",
    "lit_uid": UUID, "var_int": "int", "var_dec": "decimal", "var_money": "money", "var_float": "float",
    "var_bit": "bit", "var_date": "date", "var_datetime": "datetime", "var_datetime2": "datetime2",
    "var_time": "time", "var_uid": UUID, "var_text": "varchar", "getdate": "datetime", "sysdatetime": "datetime2",
    "newid": UUID, "dateadd_col": "datetime", "dateadd_text": "datetime", "col_int": "int", "col_dec": "decimal",
    "col_money": "money", "col_float": "float", "col_bit": "bit", "col_date": "date", "col_datetime": "datetime",
    "col_datetime2": "datetime2", "col_uid": UUID, "col_text": "varchar", "subquery": "decimal", "case": "decimal",
    "cast": "decimal", "text_dmy": "varchar", "text_999": "varchar", "isnull_ti_si": "tinyint",
    "lag_ti_si": "tinyint", "isnull_int_bit_bi": "int", "rand": "float", "rand_row": "int", "chain_int_40": "int",
    "chain_dec_40": "decimal", "seq": "bigint", "chain_text_80": "varchar", "csv_40": "varchar"}
EVIDENCE_CELLS = 3
GENERATED_BY = ("tools/tsql_convert_seed.py: the recipes of the X and D rules, Msg 529 refusals and the assign "
                "entries; evidence: the write-matrix PASS cells of %s and the census J2 of the judges")


def matrix_evidence(path):
    """{(source family, target family, engine): [cell id]} of the PASS cells of the measurement ``path``, at most
    ``EVIDENCE_CELLS`` per key."""
    out = {}
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            cell = json.loads(line)
            source = MATRIX_SOURCE_TYPES.get(cell.get("source"))
            if source is None or not cell.get("type"):
                continue
            target = type_family(type_key(cell["type"]))
            for engine, result in (cell.get("targets") or {}).items():
                if engine in TARGETS and (result or {}).get("status") == "PASS":
                    cells = out.setdefault((source, target, engine), [])
                    if len(cells) < EVIDENCE_CELLS:
                        cells.append("matrix:%s" % cell["id"])
    return out


def seed_text(matrix=None):
    """(the text of the seed table, the number of its entries)."""
    conversions = seed_conversions(matrix_evidence(matrix) if matrix else None)
    origin = "%s/%s" % (Path(matrix).parent.name, Path(matrix).name) if matrix else "no measurement"
    return allow_text(conversions, GENERATED_BY % origin), len(conversions)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True, help="the file to write")
    parser.add_argument("--matrix", help="a write-matrix measurement (JSON lines) for the evidence ids")
    args = parser.parse_args(argv)
    text, count = seed_text(args.matrix)
    args.out.write_text(text, encoding="utf-8")
    print("wrote %d entries" % count)
    return 0


if __name__ == "__main__":
    sys.exit(main())
