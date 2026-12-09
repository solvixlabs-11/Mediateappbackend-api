"""Base utilities for modular database seeders."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

DATA_DIR = Path(__file__).resolve().parent / "data"


@dataclass
class SeedResult:
    """Standard seeder return object reporting mutation counts."""

    name: str
    created: int = 0
    updated: int = 0
    unchanged: int = 0

    @property
    def total(self) -> int:
        return self.created + self.updated + self.unchanged

    def __str__(self) -> str:
        return (
            f"[{self.name}] Total: {self.total} | "
            f"Created: {self.created} | Updated: {self.updated} | Unchanged: {self.unchanged}"
        )


def load_json(filename: str) -> Any:
    """Load JSON file from seed/data/ directory."""
    path = DATA_DIR / filename
    if not path.exists():
        raise FileNotFoundError(f"Seed data file not found: {path}")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def sync_dedicated_master(
    session: Session, model: Any, filename: str, name: str, prune: bool = False
) -> SeedResult:
    """Upsert rows of a dedicated master table (designations, qualifications, specializations).

    Rows come from ``seed/data/<filename>``. With ``prune=True`` any active row whose code is not
    in the file is soft-deleted, so the table holds exactly what the file lists.
    """
    result = SeedResult(name=name)
    data = load_json(filename)
    for row in data:
        code = row["code"].upper()
        wanted = {
            "name": row["name"],
            "description": row.get("description"),
            "sort_order": row.get("sort_order", 0),
        }
        existing = session.query(model).filter(model.code == code).first()
        if not existing:
            session.add(model(code=code, **wanted))
            result.created += 1
            continue
        changed = False
        for field, value in wanted.items():
            if getattr(existing, field) != value:
                setattr(existing, field, value)
                changed = True
        if existing.is_deleted:
            existing.is_deleted = False
            existing.is_active = True
            changed = True
        if changed:
            result.updated += 1
        else:
            result.unchanged += 1
    if prune:
        keep = {row["code"].upper() for row in data}
        for stale in session.query(model).filter(
            model.is_deleted == False,  # noqa: E712
            model.code.notin_(keep),
        ):
            stale.is_deleted = True
            stale.is_active = False
            result.updated += 1
    session.flush()
    return result
