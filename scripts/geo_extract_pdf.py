"""Extract the client areas PDF into traceable staging CSVs (no DB access).

Usage:
    python scripts/geo_extract_pdf.py "<path to ExportXLS_areas.pdf>"

Requires the `pdftotext` command (poppler). The PDF holds two independent tables
(Area/Pin Code, then City/District); rows are NOT aligned between them, so they are
written to two separate files and never paired.
"""
import csv
import re
import subprocess
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "seed" / "data" / "client_geo"


def main(pdf: str) -> None:
    text = subprocess.run(
        ["pdftotext", "-layout", pdf, "-"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=True
    ).stdout
    pages = text.split("\f")
    area_rows, city_rows, section = [], [], "area"
    for pno, page in enumerate(pages, start=1):
        for line in page.split("\n"):
            if not line.strip():
                continue
            if line.startswith("Area") and "Pin Code" in line:
                section = "area"
                continue
            if line.startswith("City") and "District" in line:
                section = "city"
                continue
            if section == "area":
                m = re.match(r"^(.*?)\s{2,}(\S+)\s*$", line)
                name, pin = (m[1].strip(), m[2]) if m else (line.strip(), "")
                area_rows.append((pno, len(area_rows) + 1, name, pin))
            else:
                parts = re.split(r"\s{2,}", line.strip())
                city, district = (parts + [""])[:2]
                city_rows.append((pno, len(city_rows) + 1, city, district))
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / "areas_source.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["source_page", "source_row", "area", "pincode"])
        w.writerows(area_rows)
    with open(OUT / "city_district_source.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["source_page", "source_row", "city", "district"])
        w.writerows(city_rows)
    print(f"areas={len(area_rows)} city_district={len(city_rows)} -> {OUT}")


if __name__ == "__main__":
    main(sys.argv[1])
