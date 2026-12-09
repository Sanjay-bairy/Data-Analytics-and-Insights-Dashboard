import os
import sqlite3
from pathlib import Path
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parent
DB = Path(os.environ.get('METRICFLOW_DB', ROOT / 'runtime' / 'metricflow.db'))
REGIONS = ('South', 'North', 'West', 'East')
ROLES = {
    'super_admin': ('Super Admin', ('system.read',)),
    'org_admin': ('Organization Admin', ('users.read','users.manage','audit.read','simulator.manage')),
    'executive': ('Executive / CEO', ('sales.read','finance.read','marketing.read','inventory.read','support.read','forecast.read','reports.export')),
    'analyst': ('Data Analyst', ('sales.read','datasets.read','datasets.write','sql.execute','reports.export')),
    'scientist': ('Data Scientist', ('models.read','models.train','forecast.read','datasets.read')),
    'finance': ('Finance Manager', ('finance.read','reports.export','forecast.read')),
    'sales': ('Sales Manager', ('sales.read','reports.export')),
    'marketing': ('Marketing Manager', ('marketing.read','reports.export')),
    'inventory': ('Inventory Manager', ('inventory.read','inventory.update','reports.export')),
    'support': ('Customer Support Executive', ('support.read','support.update')),
    'auditor': ('Auditor', ('audit.read',)),
    'viewer': ('Viewer', ('shared.read',)),
}

@contextmanager
def connect():
    DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def init():
    with connect() as conn:
        conn.executescript((ROOT / 'database/schema.sql').read_text())


def rows(conn, sql, args=()):
    return [dict(row) for row in conn.execute(sql, args)]
