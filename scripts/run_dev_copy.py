"""Run the dev backend against the scratch database mediate_mr_db_copy (never the original).

Usage (from the backend folder, venv active):
    python scripts/run_dev_copy.py            # port 8001, auto-reload
    python scripts/run_dev_copy.py 8002

.env is not modified: the database name in the configured connection string is swapped in-process only.
"""
import os
import sys

COPY = "mediate_mr_db_copy"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from sqlalchemy.engine import make_url  # noqa: E402

from app.core.config import get_settings  # noqa: E402

port = int(sys.argv[1]) if len(sys.argv) > 1 else 8001
url = make_url(get_settings().DATABASE_URL).set(database=COPY)
os.environ["DATABASE_URL"] = url.render_as_string(hide_password=False)  # inherited by the reloader, never printed
get_settings.cache_clear()
if make_url(get_settings().DATABASE_URL).database != COPY:
    raise SystemExit(f"Refusing to start: settings did not resolve to {COPY}")

print(f"Backend -> database '{COPY}' on http://0.0.0.0:{port}", flush=True)

import uvicorn  # noqa: E402

if __name__ == "__main__":
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, reload=True)
