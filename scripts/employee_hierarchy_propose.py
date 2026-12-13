"""Propose designations + reporting lines for the 56 active employees. READ-ONLY (xlsx in, CSV out).

The client workbook has NO designation / manager column, so every row here is a PROPOSAL ("needs review"):
    python scripts/employee_hierarchy_propose.py "<ExportXLS_users.xlsx>"
writes seed/data/client_employees/hierarchy_proposed.csv. The importer reads that file (edit it to change anything;
refuses to overwrite a file whose `reviewed` column was filled in).

Heuristic (deterministic, documented so it can be challenged):
* MED01 = ADMIN (untouched). Seniority = registration-code number (lower = earlier = more senior).
* MD = the most senior non-admin; DIRECTOR x2 = the next two (West: Gujarat+Maharashtra, East/North: the rest).
* RBH = the most senior employee of each State. ZBM/DBH/BH/ARBH counts per State grow with headcount; they are
  filled in seniority order; everyone left is an MR.
* Manager = a more-senior person in the same State: same City first, then the closest designation, then fewest reports.
* Jharkhand (3 people) has no state-level headcount for a full ladder: its RBH reports to the East/North Director.
Geography is NOT used to invent anything: a person's territory is only their own City (exact master match).
"""
from __future__ import annotations

import csv
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.employee_audit import code_of, load_sheet  # noqa: E402

OUT = ROOT / "seed" / "data" / "client_employees" / "hierarchy_proposed.csv"
RANK = {"MD": 1, "DIRECTOR": 2, "RBH": 3, "ZBM": 4, "DBH": 5, "BH": 6, "ARBH": 7, "MR": 8}
STATE = {"ORISSA": "ODISHA", "UTTARPRADESH": "UTTAR PRADESH", "CHHATTISGARGH": "CHHATTISGARH", "GUJARAT.": "GUJARAT"}
WEST = {"GUJARAT", "MAHARASHTRA"}
FIELDS = ["reg_code", "name", "state", "city", "area", "designation", "reports_to", "basis", "reviewed"]


def num(code: str) -> int:
    m = re.search(r"(\d+)$", code)
    return int(m.group(1)) if m else 10**9


def counts(m: int) -> dict[str, int]:
    return {"ZBM": (1 if m >= 3 else 0) + (1 if m >= 12 else 0), "DBH": (1 if m >= 4 else 0) + (1 if m >= 9 else 0),
            "BH": (1 if m >= 5 else 0) + (1 if m >= 8 else 0), "ARBH": (1 if m >= 6 else 0) + (1 if m >= 11 else 0)}


def propose(xlsx: str) -> list[dict]:
    header, data, _ = load_sheet(xlsx)
    col = {h: i for i, h in enumerate(header)}
    people = []
    for r in data:
        code = code_of(r[col["Reg.Code"]])[0]
        st = str(r[col["State"]]).strip().upper()
        people.append({"reg_code": code, "name": re.sub(r"\s+", " ", str(r[col["Name"]])).strip(),
                       "state": STATE.get(st, st), "city": re.sub(r"\s+", " ", str(r[col["City"]])).strip().upper(),
                       "area": re.sub(r"\s+", " ", str(r[col["Area"]])).strip().upper()})
    people.sort(key=lambda p: num(p["reg_code"]))
    admin = next(p for p in people if p["reg_code"] == "MED01")
    rest = [p for p in people if p is not admin]
    desig: dict[str, str] = {admin["reg_code"]: "ADMIN"}
    boss: dict[str, str | None] = {admin["reg_code"]: None}
    basis: dict[str, str] = {admin["reg_code"]: "permanent Admin (untouched)"}
    md, d_west, d_east = rest[0], rest[1], rest[2]
    for p, d, b, why in ((md, "MD", None, "most senior non-admin"), (d_west, "DIRECTOR", md, "West director"),
                         (d_east, "DIRECTOR", md, "East/North director")):
        desig[p["reg_code"]], boss[p["reg_code"]] = d, b["reg_code"] if b else None
        basis[p["reg_code"]] = f"seniority ({why})"
    pool = rest[3:]
    by_state: dict[str, list[dict]] = {}
    for p in pool:
        by_state.setdefault(p["state"], []).append(p)
    rank_of = lambda c: RANK[desig[c]]  # noqa: E731
    for st, group in sorted(by_state.items()):
        rbh, others = group[0], group[1:]
        desig[rbh["reg_code"]] = "RBH"
        boss[rbh["reg_code"]] = (d_west if st in WEST else d_east)["reg_code"]
        basis[rbh["reg_code"]] = f"most senior in {st}"
        plan = counts(len(others))
        i = 0
        for d in ("ZBM", "DBH", "BH", "ARBH"):
            for _ in range(plan[d]):
                desig[others[i]["reg_code"]] = d
                basis[others[i]["reg_code"]] = f"seniority slot {d} in {st}"
                i += 1
        for p in others[i:]:
            desig[p["reg_code"]] = "MR"
            basis[p["reg_code"]] = f"remaining {st} headcount"
        load: dict[str, int] = {}
        for p in others:  # most senior first, so managers are decided before their reports
            c = p["reg_code"]
            above = [q for q in group if rank_of(q["reg_code"]) < rank_of(c)]
            above.sort(key=lambda q: (q["city"] != p["city"], -rank_of(q["reg_code"]), load.get(q["reg_code"], 0), num(q["reg_code"])))
            boss[c] = above[0]["reg_code"]
            load[boss[c]] = load.get(boss[c], 0) + 1
    rows = [{**p, "designation": desig[p["reg_code"]], "reports_to": boss[p["reg_code"]] or "", "basis": basis[p["reg_code"]],
             "reviewed": ""} for p in people]
    return rows


def main() -> int:
    if OUT.exists() and any(r.get("reviewed") for r in csv.DictReader(open(OUT, encoding="utf-8"))):
        print("REFUSING: the proposal file has reviewed rows; not overwriting.")
        return 2
    rows = propose(sys.argv[1])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        w.writerows(rows)
    from collections import Counter
    print(Counter(r["designation"] for r in rows), len(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
