"""A database built only from Alembic migrations must reach head and contain everything the models define.

Runs `alembic upgrade head` in a subprocess against a throw-away SQLite file (never a real database).
SQLite cannot prove SQL Server DDL; this guards the chain's logic (ordering, guards, missing objects).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

ROOT = Path(__file__).resolve().parents[1]
# Tables and columns must match exactly. Finer drift is known and documented in project-docs/DB_DRIFT_REPORT.md:
# a few unique indexes and FK `ondelete` options differ from the models; fixing them means altering existing
# constraints, which needs a separate, reviewed migration.
STRICT = {"add_table", "add_column"}


def test_fresh_database_builds_from_migrations_and_matches_models(tmp_path: Path) -> None:
    db = tmp_path / "fresh.db"
    url = f"sqlite:///{db.as_posix()}"
    env = {**os.environ, "ENVIRONMENT": "development", "DATABASE_URL": url}
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, result.stderr[-2000:]

    import app.db  # noqa: F401  (registers every model)
    from app.db.base import Base

    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            diffs = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    finally:
        engine.dispose()

    def kinds(d: object) -> set[str]:
        items = d if isinstance(d, list) else [d]
        return {i[0] for i in items if isinstance(i, tuple) and i and isinstance(i[0], str)}

    missing = [d for d in diffs if kinds(d) & STRICT]
    assert not missing, f"models define objects that migrations do not create: {missing[:5]}"
