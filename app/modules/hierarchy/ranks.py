"""Designation seniority (1 = most senior) and the login role each designation maps to.

The client's reporting chart (owner-approved 2026-12-24) is ZBH > RBH > ARBH > BH, where BH is the field level
(the MR role: visits, attendance). ZBH, RBH and ARBH use the MANAGER role (team scoping, approvals).

A designation is NOT a role: it only decides where a person sits in the reporting chain. MD, DIRECTOR, ZBM and DBH
are older designations kept so existing master rows stay valid; ZBM is the same level as ZBH.
"""

from __future__ import annotations

DESIGNATION_RANK: dict[str, int] = {
    "MD": 1,
    "DIRECTOR": 2,
    "ZBH": 3,
    "ZBM": 3,
    "RBH": 4,
    "DBH": 5,
    "ARBH": 6,
    "BH": 7,
    "MR": 8,
}
FIELD_DESIGNATIONS = frozenset({"BH", "MR"})  # sign in with the MR role
DESIGNATION_ROLE: dict[str, str] = {
    "ADMIN": "ADMIN",
    **{k: ("MR" if k in FIELD_DESIGNATIONS else "MANAGER") for k in DESIGNATION_RANK},
}
SUPPORTED_DESIGNATIONS = ("ADMIN", *DESIGNATION_RANK)


def rank_of(name: str | None) -> int | None:
    return DESIGNATION_RANK.get((name or "").strip().upper())
