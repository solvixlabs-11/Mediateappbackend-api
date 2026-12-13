"""Extract the ORIGINAL client Excel (Area | Pin Code | City | District) into a traceable staging CSV.

    python scripts/geo_extract_xlsx.py "<path to ExportXLS_areas.xlsx>"

The Excel is the source of truth: every row carries its own Area, PIN, City and District, so the
Area->City link is the client's own and is never inferred. (The earlier PDF text extraction split
this table into two column blocks and mis-aligned the PINs - do not use it.)
The workbook is only read; an unmodified copy and its SHA-256 are kept beside the staging CSV.
"""
import csv
import hashlib
import shutil
import sys
from pathlib import Path

import openpyxl

OUT = Path(__file__).resolve().parent.parent / "seed" / "data" / "client_geo"


def cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def main(xlsx: str) -> None:
    src = Path(xlsx)
    sha = hashlib.sha256(src.read_bytes()).hexdigest()
    ws = openpyxl.load_workbook(src, read_only=True, data_only=True).active
    rows = list(ws.iter_rows(values_only=True))
    header = [cell(c) for c in rows[0][:4]]
    assert header == ["Area", "Pin Code", "City", "District"], header
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "original").mkdir(exist_ok=True)
    shutil.copy2(src, OUT / "original" / "ExportXLS_areas.xlsx")
    (OUT / "original" / "ExportXLS_areas.sha256").write_text(f"{sha}  ExportXLS_areas.xlsx\n")
    with open(OUT / "client_areas_source.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["excel_row", "area", "pincode", "city", "district"])
        for i, r in enumerate(rows[1:], start=2):
            w.writerow([i, *(cell(c) for c in r[:4])])
    print(f"{len(rows) - 1} rows, sha256={sha}")


if __name__ == "__main__":
    main(sys.argv[1])
