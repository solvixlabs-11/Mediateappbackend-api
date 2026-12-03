"""S4 Phase A: read-only schema discovery and model comparison.

Subcommands
  dump     connect to a database and write a JSON description of its SCHEMA (no row data).
  compare  compare such a JSON file with the SQLAlchemy models (`Base.metadata`) and print Markdown.

Safety design
  * The connection string is read ONLY from an environment variable (default `S4_DATABASE_URL`);
    it is never accepted as an argument, never printed and never written to the output.
  * Every statement sent to the database passes a guard that allows only SELECT / WITH (and read-only
    PRAGMA on SQLite). Anything else raises before it reaches the server.
  * The work runs inside one transaction that is always rolled back; nothing is committed.
  * Only metadata is exported. The data checks return COUNTS ONLY (number of duplicate groups, rows
    involved, largest group) - never ids, names, dates or any other row content.

Usage (PowerShell)
  $env:S4_DATABASE_URL = "<connection string>"      # set by you; do not put it in a file
  python scripts/s4_schema_dump.py dump --label staging --out schema_staging.json
  python scripts/s4_schema_dump.py compare schema_staging.json
Keep the JSON files out of git.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine

ENV_DEFAULT = "S4_DATABASE_URL"
_ALLOWED = re.compile(r"^\s*(SELECT|WITH)\b", re.IGNORECASE)
_SQLITE_PRAGMA = re.compile(r"^\s*PRAGMA\s+[\w.]+\s*\(.*\)\s*;?\s*$|^\s*PRAGMA\s+[\w.]+\s*;?\s*$", re.IGNORECASE)
_FORBIDDEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|MERGE|EXEC|EXECUTE|GRANT|REVOKE)\b", re.IGNORECASE
)


class ReadOnlyViolation(RuntimeError):
    pass


def _guard(statement: str) -> None:
    first = statement.strip()
    if _ALLOWED.match(first):
        # a SELECT must not smuggle in a second statement or a write keyword outside identifiers/strings
        stripped = re.sub(r"'(?:[^']|'')*'|\[[^\]]*\]|\"[^\"]*\"", "", first)
        if ";" in stripped.rstrip().rstrip(";") or _FORBIDDEN.search(stripped):
            raise ReadOnlyViolation("blocked: multi-statement or write keyword inside SELECT")
        return
    if _SQLITE_PRAGMA.match(first) and "=" not in first:
        return
    raise ReadOnlyViolation(f"blocked non-SELECT statement starting with: {first.split()[0] if first else ''!r}")


def make_engine(env_name: str) -> Engine:
    url = os.environ.get(env_name)
    if not url:
        sys.exit(f"Environment variable {env_name} is not set. Nothing was done.")
    engine = create_engine(url)

    @event.listens_for(engine, "before_cursor_execute")
    def _before(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
        _guard(statement)

    return engine


def _q(engine: Engine, name: str) -> str:
    return engine.dialect.identifier_preparer.quote(name)


def _dup_count_checks(engine: Engine, insp, conn) -> dict:
    """Aggregate-only duplicate checks. Return counts, never row values."""
    out: dict = {}
    tables = set(insp.get_table_names())

    def run(sql: str) -> dict:
        row = conn.execute(text(sql)).one()
        return {"duplicate_groups": int(row[0] or 0), "rows_in_duplicate_groups": int(row[1] or 0), "largest_group": int(row[2] or 0)}

    def agg(inner: str) -> str:
        return (
            "SELECT COUNT(*) AS g, COALESCE(SUM(c), 0) AS r, COALESCE(MAX(c), 0) AS m FROM ("
            f"{inner}) d"
        )

    if "attendances" in tables:
        cols = {c["name"] for c in insp.get_columns("attendances")}
        if {"user_id", "date"} <= cols:
            t, u, d = _q(engine, "attendances"), _q(engine, "user_id"), _q(engine, "date")
            out["attendances_user_date"] = run(
                agg(f"SELECT COUNT(*) AS c FROM {t} GROUP BY {u}, {d} HAVING COUNT(*) > 1")
            )
        else:
            out["attendances_user_date"] = {"skipped": "columns user_id/date not found"}
    else:
        out["attendances_user_date"] = {"skipped": "table attendances not found"}

    out["client_uuid"] = {}
    for table in sorted(tables):
        if "client_uuid" in {c["name"] for c in insp.get_columns(table)}:
            t, c = _q(engine, table), _q(engine, "client_uuid")
            out["client_uuid"][table] = run(
                agg(f"SELECT COUNT(*) AS c FROM {t} WHERE {c} IS NOT NULL GROUP BY {c} HAVING COUNT(*) > 1")
            )

    if "manager_mr_assignments" in tables:
        cols = {c["name"] for c in insp.get_columns("manager_mr_assignments")}
        t, m = _q(engine, "manager_mr_assignments"), _q(engine, "mr_id")
        if {"mr_id", "is_active"} <= cols:
            a = _q(engine, "is_active")
            out["active_manager_assignments_per_mr"] = run(
                agg(f"SELECT COUNT(*) AS c FROM {t} WHERE {a} = 1 GROUP BY {m} HAVING COUNT(*) > 1")
            )
        else:
            out["active_manager_assignments_per_mr"] = {"skipped": "columns mr_id/is_active not found"}
    else:
        out["active_manager_assignments_per_mr"] = {"skipped": "table manager_mr_assignments not found"}
    return out


def cmd_dump(args: argparse.Namespace) -> None:
    engine = make_engine(args.env)
    result: dict = {
        "label": args.label,
        "generated_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "read_only_guard": "SELECT/WITH only; transaction rolled back",
    }
    failures: dict[str, str] = {}
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            result["dialect"] = engine.dialect.name
            try:
                result["server_version"] = ".".join(str(p) for p in (engine.dialect.server_version_info or ()))
            except Exception as exc:  # noqa: BLE001
                failures["server_version"] = type(exc).__name__
            if engine.dialect.name == "mssql":
                try:
                    result["engine_banner"] = str(conn.execute(text("SELECT @@VERSION")).scalar()).splitlines()[0]
                except Exception as exc:  # noqa: BLE001
                    failures["engine_banner"] = type(exc).__name__
            insp = inspect(conn)
            tables = sorted(insp.get_table_names())
            result["tables"] = {}
            for name in tables:
                try:
                    result["tables"][name] = {
                        "columns": [
                            {
                                "name": c["name"],
                                "type": str(c["type"]),
                                "nullable": bool(c["nullable"]),
                                "default": None if c.get("default") is None else str(c["default"]),
                            }
                            for c in insp.get_columns(name)
                        ],
                        "primary_key": insp.get_pk_constraint(name).get("constrained_columns", []),
                        "foreign_keys": [
                            {
                                "columns": fk["constrained_columns"],
                                "referred_table": fk["referred_table"],
                                "referred_columns": fk["referred_columns"],
                            }
                            for fk in insp.get_foreign_keys(name)
                        ],
                        "indexes": [
                            {
                                "name": i["name"],
                                "columns": i["column_names"],
                                "unique": bool(i.get("unique")),
                                "dialect_options": {k: str(v) for k, v in (i.get("dialect_options") or {}).items()},
                            }
                            for i in insp.get_indexes(name)
                        ],
                        "unique_constraints": [
                            {"name": u.get("name"), "columns": u["column_names"]}
                            for u in insp.get_unique_constraints(name)
                        ],
                    }
                except Exception as exc:  # noqa: BLE001
                    failures[f"table:{name}"] = type(exc).__name__
            if "alembic_version" in tables:
                try:
                    result["alembic_revisions"] = [r[0] for r in conn.execute(text("SELECT version_num FROM alembic_version"))]
                except Exception as exc:  # noqa: BLE001
                    failures["alembic_version"] = type(exc).__name__
            else:
                result["alembic_revisions"] = None  # table absent = database was never stamped
            try:
                result["data_checks_counts_only"] = _dup_count_checks(engine, insp, conn)
            except Exception as exc:  # noqa: BLE001
                failures["data_checks"] = type(exc).__name__
        finally:
            trans.rollback()
    result["failures"] = failures
    Path(args.out).write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
    print(f"Wrote {args.out}: {len(result.get('tables', {}))} tables, {len(failures)} failed probes. Nothing was written to the database.")


# ---------------------------------------------------------------------------------------------- compare
def _family(type_str: str) -> str:
    t = type_str.upper()
    for key, fam in (
        ("BIGINT", "int"), ("SMALLINT", "int"), ("TINYINT", "int"), ("INT", "int"),
        ("BOOL", "bool"), ("BIT", "bool"),
        ("DATETIME", "datetime"), ("TIMESTAMP", "datetime"), ("DATE", "date"), ("TIME", "time"),
        ("NUMERIC", "decimal"), ("DECIMAL", "decimal"), ("FLOAT", "float"), ("REAL", "float"),
        ("TEXT", "text"), ("JSON", "text"), ("CLOB", "text"),
        ("VARCHAR", "str"), ("CHAR", "str"), ("UNIQUEIDENTIFIER", "uuid"), ("BLOB", "bin"), ("BINARY", "bin"),
    ):
        if key in t:
            return fam
    return t


def cmd_compare(args: argparse.Namespace) -> None:
    os.environ.setdefault("ENVIRONMENT", "development")  # settings import only; no DB access happens
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import app.db  # noqa: F401
    from app.db.base import Base

    data = json.loads(Path(args.json).read_text(encoding="utf-8"))
    db_tables: dict = data["tables"]
    meta = Base.metadata.tables
    ignore = {"alembic_version"}
    lines: list[str] = []
    w = lines.append
    w(f"### {data.get('label', '?')} — {data.get('dialect')} {data.get('server_version', '')}")
    w(f"- Captured (UTC): {data.get('generated_at_utc')}; Alembic revision(s): `{data.get('alembic_revisions')}`")
    if data.get("failures"):
        w(f"- Probes that failed: {data['failures']}")
    missing = sorted(set(meta) - set(db_tables) - ignore)
    extra = sorted(set(db_tables) - set(meta) - ignore)
    w(f"- Tables: model {len(meta)}, database {len(set(db_tables) - ignore)}")
    w(f"- **In models, missing in database ({len(missing)}):** {', '.join(missing) or 'none'}")
    w(f"- **In database, not in models ({len(extra)}):** {', '.join(extra) or 'none'}")
    col_missing, col_extra, col_null, col_type, idx_missing, uq_missing, fk_missing = [], [], [], [], [], [], []
    for name in sorted(set(meta) & set(db_tables)):
        mt, dt = meta[name], db_tables[name]
        dcols = {c["name"]: c for c in dt["columns"]}
        for col in mt.columns:
            if col.name not in dcols:
                col_missing.append(f"{name}.{col.name}")
                continue
            d = dcols[col.name]
            if bool(col.nullable) != d["nullable"] and not col.primary_key:
                col_null.append(f"{name}.{col.name} (model nullable={bool(col.nullable)}, db={d['nullable']})")
            mf, df = _family(str(col.type)), _family(d["type"])
            if mf != df:
                col_type.append(f"{name}.{col.name} (model {col.type}, db {d['type']})")
        col_extra += [f"{name}.{c}" for c in dcols if c not in mt.columns]
        db_idx_cols = {tuple(i["columns"]) for i in dt["indexes"]} | {tuple(u["columns"]) for u in dt["unique_constraints"]}
        db_unique_cols = {tuple(i["columns"]) for i in dt["indexes"] if i["unique"]} | {tuple(u["columns"]) for u in dt["unique_constraints"]}
        for ix in mt.indexes:
            cols = tuple(c.name for c in ix.columns)
            if cols not in db_idx_cols:
                idx_missing.append(f"{name}({', '.join(cols)}){' UNIQUE' if ix.unique else ''}")
            elif ix.unique and cols not in db_unique_cols:
                uq_missing.append(f"{name}({', '.join(cols)}) exists but is not unique")
        for c in mt.constraints:
            if c.__class__.__name__ == "UniqueConstraint":
                cols = tuple(x.name for x in c.columns)
                if cols not in db_unique_cols:
                    uq_missing.append(f"{name}({', '.join(cols)})")
        db_fk = {(tuple(f["columns"]), f["referred_table"]) for f in dt["foreign_keys"]}
        for fk in mt.foreign_key_constraints:
            key = (tuple(c.name for c in fk.columns), fk.referred_table.name)
            if key not in db_fk:
                fk_missing.append(f"{name}({', '.join(key[0])}) -> {key[1]}")
    for title, items in (
        ("Columns in models, missing in database", col_missing),
        ("Columns in database, not in models", col_extra),
        ("Nullability differences", col_null),
        ("Type-family differences", col_type),
        ("Indexes in models, missing in database", idx_missing),
        ("Unique constraints missing / not unique", uq_missing),
        ("Foreign keys in models, missing in database", fk_missing),
    ):
        w(f"- **{title} ({len(items)}):** " + ("none" if not items else ""))
        lines.extend(f"  - {i}" for i in items)
    w(f"- Data checks (counts only): `{json.dumps(data.get('data_checks_counts_only'), sort_keys=True)}`")
    print("\n".join(lines))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dump", help="read-only schema dump to JSON")
    d.add_argument("--env", default=ENV_DEFAULT, help="name of the environment variable holding the connection string")
    d.add_argument("--label", required=True, help="environment label, e.g. dev / staging / production")
    d.add_argument("--out", required=True)
    d.set_defaults(func=cmd_dump)
    c = sub.add_parser("compare", help="compare a dump with the SQLAlchemy models (offline, no database access)")
    c.add_argument("json")
    c.set_defaults(func=cmd_compare)
    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
