import os
import sys

from sqlalchemy import create_engine, text

_URL = os.environ.get("S4_DATABASE_URL") or sys.exit("Set S4_DATABASE_URL (SQLAlchemy URL) first; credentials must not be stored in code.")

for url in [_URL]:
    try:
        eng = create_engine(url, connect_args={"timeout": 3})
        with eng.connect() as c:
            r = c.execute(text("SELECT 1")).scalar()
            print("SUCCESS:", url.split("@")[1].split("?")[0], "->", r, flush=True)
            break
    except Exception as e:
        print("FAIL:", url.split("@")[1].split("?")[0], "->", str(e)[:120], flush=True)
