"""Designation seniority (1 = most senior) and the login role each designation maps to.

A designation is NOT a role: ``MD..ARBH`` all use the MANAGER role (team scoping, approvals) so every existing
permission gate keeps working; the designation only decides where a person sits in the reporting chain.
"""

from __future__ import annotations

DESIGNATION_RANK: dict[str, int] = {
    "MD": 1,
    "DIRECTOR": 2,
    "RBH": 3,
    "ZBM": 4,
    "DBH": 5,
    "BH": 6,
    "ARBH": 7,
    "MR": 8,
}
DESIGNATION_ROLE: dict[str, str] = {"ADMIN": "ADMIN", "MR": "MR", **{k: "MANAGER" for k in DESIGNATION_RANK if k != "MR"}}
SUPPORTED_DESIGNATIONS = ("ADMIN", *DESIGNATION_RANK)


def rank_of(name: str | None) -> int | None:
    return DESIGNATION_RANK.get((name or "").strip().upper())
