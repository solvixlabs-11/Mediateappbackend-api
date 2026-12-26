"""Migration h4d5e6f7a8b9 on a throw-away SQLite file. A smoke test only: it proves nothing about SQL Server."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREVIOUS = "g3c4d5e6f7a8"
THIS = "h4d5e6f7a8b9"
NOTE = ("INSERT INTO app_releases (version, title, release_date, release_type, summary, target_audience, is_published, "
        "apk_download_url, created_at, updated_at, is_active, is_deleted, row_version) VALUES "
        "('v2.2.0', 'Old', '2026-11-21', 'MAJOR_RELEASE', 'Old text', 'ALL', 1, 'https://old.example/a.apk', "
        "'2026-11-21', '2026-11-21', 1, 0, 1)")


def _alembic(db: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "ENVIRONMENT": "development", "DATABASE_URL": f"sqlite:///{db.as_posix()}"}
    return subprocess.run([sys.executable, "-m", "alembic", *args], cwd=ROOT, env=env, capture_output=True,
                          text=True, timeout=300)


def _run(db: Path, sql: str) -> list[tuple]:
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute(sql).fetchall()
        conn.commit()
        return rows


def test_upgrade_keeps_old_notes_and_downgrade_protects_history(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    assert _alembic(db, "upgrade", PREVIOUS).returncode == 0
    for _ in range(2):  # two old notes: both have NULL versionCode, which the unique index must accept
        _run(db, NOTE)
    old = _run(db, "SELECT * FROM app_releases ORDER BY id")

    done = _alembic(db, "upgrade", THIS)
    assert done.returncode == 0, done.stderr[-2000:]
    rows = _run(db, "SELECT * FROM app_releases ORDER BY id")
    assert [r[: len(old[0])] for r in rows] == old
    assert all(v is None for r in rows for v in r[len(old[0]):])
    assert _run(db, "SELECT COUNT(*) FROM app_version_policies") == [(0,)]

    # An interrupted run can be repeated: every object that already exists is skipped
    _run(db, f"UPDATE alembic_version SET version_num = '{PREVIOUS}'")
    again = _alembic(db, "upgrade", THIS)
    assert again.returncode == 0, again.stderr[-2000:]

    _run(db, "UPDATE app_releases SET platform = 'ANDROID', version_code = 3 WHERE id = 1")
    refused = _alembic(db, "downgrade", PREVIOUS)
    assert refused.returncode != 0 and "managed releases" in refused.stderr
    _run(db, "UPDATE app_releases SET platform = NULL, version_code = NULL")
    undone = _alembic(db, "downgrade", PREVIOUS)
    assert undone.returncode == 0, undone.stderr[-2000:]
    assert _run(db, "SELECT * FROM app_releases ORDER BY id") == old
