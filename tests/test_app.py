import time
from pathlib import Path
import sys
import pytest
from fastapi.testclient import TestClient
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import db
import seed
import ml
from app import app, append_event

@pytest.fixture(scope='module')
def environment(tmp_path_factory):
    path=tmp_path_factory.mktemp('metricflow')/'test.db'
    db.DB=seed.DB=ml.DB=path
    seed.seed()
    passwords=dict(line.split(': ',1) for line in (path.parent/'demo_accounts.txt').read_text().splitlines())
    with TestClient(app) as client: yield client,passwords


def sign_in(client,passwords,username):
    client.cookies.clear()
    assert client.post('/api/v1/auth/login',json={'username':username,'password':passwords[username]}).status_code==200
    me=client.get('/api/v1/auth/me').json()
    return me,{'X-CSRF-Token':me['csrf']}


def test_roles_and_scopes(environment):
    client,pw=environment
    assert client.get('/api/v1/dashboard').status_code==401
    expected={'super_admin':'system','org_admin':'users','executive':'sales','analyst':'datasets','scientist':'runs','finance':'sales','sales':'sales','marketing':'marketing','inventory':'inventory','support':'tickets','auditor':'audit','viewer':'shared'}
    for role,section in expected.items():
        u,h=sign_in(client,pw,'platform' if role=='super_admin' else 'meridian.'+role)
        d=client.get('/api/v1/dashboard').json(); assert section in d
        if role=='sales': assert {r['region'] for r in d['sales']['regions']}=={'South'} and 'gross_profit' not in d['sales']['totals']
        if role=='inventory': assert {r['region'] for r in d['inventory']}=={'South'}
        if role=='support': assert {r['region'] for r in d['tickets']}=={'South'}
        if role!='analyst': assert client.post('/api/v1/sql',headers=h,json={'query':'SELECT COUNT(*) FROM sales'}).status_code==403
        if role=='viewer': assert set(d)=={'role','region','days','shared'}
        if role=='super_admin': assert 'sales' not in d
    u,h=sign_in(client,pw,'meridian.org_admin'); harbor=next(i for i in pw if i.startswith('harbor.'))
    with db.connect() as conn: other=conn.execute('SELECT id FROM users WHERE username=?',(harbor,)).fetchone()[0]
    assert client.post(f'/api/v1/users/{other}',headers=h,json={'active':False}).status_code==404


def test_sql_dataset_security(environment):
    c,pw=environment; u,h=sign_in(c,pw,'meridian.analyst')
    assert c.post('/api/v1/sql',json={'query':'SELECT 1'}).status_code==403
    r=c.post('/api/v1/sql',headers=h,json={'query':'SELECT COUNT(*) AS n FROM sales'}); assert r.status_code==200 and r.json()['rows']==[[11000]]
    for q in ['DROP TABLE sales','SELECT * FROM sqlite_master','ATTACH DATABASE \'/tmp/a\' AS x','SELECT load_extension(\'x\')','SELECT 1; SELECT 2']:
        assert c.post('/api/v1/sql',headers=h,json={'query':q}).status_code==400
    r=c.post('/api/v1/datasets',headers=h,files={'file':('sample.csv',b'x,y\n1,a\n1,a\n,b\n','text/csv')}); assert r.status_code==200; did=r.json()['id']
    assert c.get(f'/api/v1/datasets/{did}').json()['duplicates']==1
    rid=c.post(f'/api/v1/datasets/{did}/clean',headers=h).json()['id']; assert c.get(f'/api/v1/datasets/{rid}').json()['missing']==0
    assert c.get(f'/api/v1/datasets/{did}').json()['rows']==3
    sign_in(c,pw,'harbor.analyst'); assert c.get(f'/api/v1/datasets/{did}').status_code==404


def test_live_reports_and_mutations(environment):
    c,pw=environment; u,h=sign_in(c,pw,'meridian.org_admin')
    assert c.post('/api/v1/simulator',headers=h,json={'running':True,'interval_seconds':60}).status_code==200
    with db.connect() as conn: before=conn.execute('SELECT COUNT(*) FROM orders WHERE org_id=1').fetchone()[0]
    append_event(1)
    assert c.post('/api/v1/simulator',headers=h,json={'running':False}).status_code==200
    with db.connect() as conn:
        assert conn.execute('SELECT COUNT(*) FROM orders WHERE org_id=1').fetchone()[0]>before
        assert conn.execute('SELECT COUNT(*) FROM orders WHERE org_id=2').fetchone()[0]==11000
        assert conn.execute('PRAGMA foreign_key_check').fetchall()==[]
    u,h=sign_in(c,pw,'meridian.inventory'); d=c.get('/api/v1/dashboard').json()['inventory'][0]
    assert c.post('/api/v1/inventory/'+str(d['product_id']),headers=h,json={'quantity':77}).status_code==200
    assert c.get('/api/v1/reports.csv').status_code==200
    with db.connect() as conn: assert conn.execute("SELECT stock FROM inventory WHERE org_id=1 AND region='South' AND product_id=?",(d['product_id'],)).fetchone()[0]==77
    u,h=sign_in(c,pw,'meridian.support'); ticket=next(r for r in c.get('/api/v1/dashboard').json()['tickets'] if r['status']=='open'); assert c.post(f'/api/v1/tickets/{ticket["id"]}/resolve',headers=h).status_code==200
    with c.websocket_connect('/api/v1/live') as ws: assert ws.receive_json()['type']=='refresh'
    assert c.post('/api/v1/auth/logout',headers=h).status_code==204
    assert c.get('/api/v1/dashboard').status_code==401


def test_model_training(environment):
    c,pw=environment; u,h=sign_in(c,pw,'meridian.scientist'); r=c.post('/api/v1/models/train',headers=h); assert r.status_code==200; rid=r.json()['id']
    for _ in range(120):
        result=c.get(f'/api/v1/models/{rid}').json()
        if result['state']!='running': break
        time.sleep(.5)
    assert result['state']=='completed',result
    assert len(result['metrics']['models'])==7 and len(result['metrics']['forecast'])==30
    assert (db.DB.parent/'models'/f'1-{rid}.joblib').exists()
    sign_in(c,pw,'harbor.scientist'); assert c.get(f'/api/v1/models/{rid}').status_code==404
