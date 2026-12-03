import pyodbc
import os
import sys


def _conn_str() -> str:
    """ODBC connection string comes from the environment; credentials must never live in code."""
    value = os.environ.get("MEDIATE_ODBC_CONN_STR")
    if not value:
        sys.exit("Set the MEDIATE_ODBC_CONN_STR environment variable (ODBC connection string) first.")
    return value

conn = pyodbc.connect(_conn_str(), timeout=10)
cur = conn.cursor()
cur.execute("SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME IN ('financial_years', 'app_releases', 'whats_new', 'releases')")
tables = [row[0] for row in cur.fetchall()]
print("Existing matching tables:", tables)

for t in tables:
    cur.execute(f"SELECT column_name, data_type FROM INFORMATION_SCHEMA.COLUMNS WHERE table_name = '{t}'")
    cols = [(row[0], row[1]) for row in cur.fetchall()]
    print(f"{t} columns:", cols)

cur.close()
conn.close()
