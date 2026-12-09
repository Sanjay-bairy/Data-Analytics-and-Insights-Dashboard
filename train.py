import argparse
import json
from db import connect, init
from ml import train

if __name__ == '__main__':
    parser=argparse.ArgumentParser(description='Train all seven analytics capabilities on a seeded organization.')
    parser.add_argument('--org',type=int,default=1,choices=[1,2])
    org=parser.parse_args().org
    init()
    with connect() as conn:
        if not conn.execute('SELECT 1 FROM organizations WHERE id=?',(org,)).fetchone(): raise SystemExit('Run seed.py first.')
        if conn.execute("SELECT 1 FROM model_runs WHERE org_id=? AND state='running'",(org,)).fetchone(): raise SystemExit('Training already running.')
        run=conn.execute("INSERT INTO model_runs(org_id,state) VALUES (?,'running')",(org,)).lastrowid
    try:
        result=train(org,run)
        with connect() as conn: conn.execute("UPDATE model_runs SET state='completed',metrics=? WHERE id=?",(json.dumps(result,allow_nan=False),run))
        print(json.dumps(result['models'],indent=2))
    except Exception as exc:
        with connect() as conn: conn.execute("UPDATE model_runs SET state='failed',error=? WHERE id=?",(type(exc).__name__,run))
        raise
