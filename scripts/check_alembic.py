import pyodbc
import os
import sys


def _conn_str() -> str:
    """ODBC connection string comes from the environment; credentials must never live in code."""
    value = os.environ.get("MEDIATE_ODBC_CONN_STR")
    if not value:
        sys.exit("Set the MEDIATE_ODBC_CONN_STR environment variable (ODBC connection string) first.")
    return value

conn = pyodbc.connect(_conn_str())
cur = conn.cursor()
cur.execute("SELECT version_num FROM alembic_version")
print("Alembic current version:", cur.fetchall())
conn.close()
