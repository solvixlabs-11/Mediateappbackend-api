import pyodbc
import os
import sys


def _conn_str() -> str:
    """ODBC connection string comes from the environment; credentials must never live in code."""
    value = os.environ.get("MEDIATE_ODBC_CONN_STR")
    if not value:
        sys.exit("Set the MEDIATE_ODBC_CONN_STR environment variable (ODBC connection string) first.")
    return value

conn_strings = [_conn_str()]

for cs in conn_strings:
    try:
        cn = pyodbc.connect(cs)
        print("SUCCESS:", cs.split(";")[1], flush=True)
        cn.close()
        break
    except Exception as e:
        print("FAIL:", cs.split(";")[1], "->", str(e)[:120], flush=True)
