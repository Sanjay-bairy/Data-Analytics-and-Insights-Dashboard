import asyncio
import csv
import hashlib
import io
import json
import random
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Thread

import pandas as pd
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import FastAPI, Request, HTTPException, Depends, UploadFile, File, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from db import ROOT, ROLES, REGIONS, connect, init, rows
from analytics import scope, sales, sql_query
from ml import train

ph=PasswordHasher()
SESSION_SECONDS=8*3600

def digest(value): return hashlib.sha256(value.encode()).hexdigest()

def audit(conn,user,action,detail=''):
    conn.execute('INSERT INTO audit(org_id,user_id,action,detail) VALUES (?,?,?,?)',(user.get('org_id'),user.get('id'),action,detail[:200]))

def identity(token):
    if not token: return None
    with connect() as conn:
        row=conn.execute('SELECT u.id,u.org_id,u.username,u.role,u.region,o.name organization FROM sessions s JOIN users u ON u.id=s.user_id LEFT JOIN organizations o ON o.id=u.org_id WHERE s.token_hash=? AND s.expires>? AND u.active=1',(digest(token),int(time.time()))).fetchone()
    if not row: return None
    user=dict(row); user['permissions']=ROLES[user['role']][1]; user['title']=ROLES[user['role']][0]; return user

def current(request: Request):
    user=identity(request.cookies.get('mf_session'))
    if not user: raise HTTPException(401,'Sign in to continue')
    return user

def require(permission):
    def check(user=Depends(current)):
        if permission not in user['permissions']: raise HTTPException(403,'Permission denied')
        return user
    return check


def append_event(org):
    with connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        setting=conn.execute('SELECT running,interval_seconds FROM simulator WHERE org_id=?',(org,)).fetchone()
        if not setting or not setting['running']: return
        customer=conn.execute('SELECT id,region FROM customers WHERE org_id=? ORDER BY RANDOM() LIMIT 1',(org,)).fetchone()
        if not customer: return
        p=conn.execute('SELECT p.id,p.price,p.cost,i.stock FROM products p JOIN inventory i ON i.org_id=p.org_id AND i.product_id=p.id WHERE p.org_id=? AND i.region=? AND i.stock>0 ORDER BY RANDOM() LIMIT 1',(org,customer['region'])).fetchone()
        if not p: return
        oid=conn.execute('SELECT COALESCE(MAX(id),0)+1 FROM orders WHERE org_id=?',(org,)).fetchone()[0]
        event=secrets.token_hex(16); status=random.choices(['paid','failed'],[95,5])[0]
        conn.execute('INSERT INTO events(id,org_id,kind) VALUES (?,?,?)',(event,org,'order.'+status))
        conn.execute('INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?,?)',(org,oid,customer['id'],p['id'],customer['region'],datetime.now(timezone.utc).date().isoformat(),1,p['price'],p['cost'],status,event))
        if status=='paid': conn.execute('UPDATE inventory SET stock=stock-1 WHERE org_id=? AND product_id=? AND region=?',(org,p['id'],customer['region']))

async def simulator_loop():
    last={}
    while True:
        with connect() as conn: settings=rows(conn,'SELECT * FROM simulator WHERE running=1')
        for s in settings:
            if time.monotonic()-last.get(s['org_id'],0)>=s['interval_seconds']:
                await asyncio.to_thread(append_event,s['org_id']); last[s['org_id']]=time.monotonic()
        await asyncio.sleep(1)

@asynccontextmanager
async def lifespan(app):
    init()
    with connect() as conn:
        conn.execute("UPDATE model_runs SET state='failed',error='Server restarted' WHERE state='running'")
        conn.execute('UPDATE simulator SET running=0')
    task=asyncio.create_task(simulator_loop())
    try: yield
    finally:
        task.cancel()
        try: await task
        except asyncio.CancelledError: pass

app=FastAPI(title='MetricFlow',lifespan=lifespan)
app.mount('/static',StaticFiles(directory=ROOT/'static'),name='static')

@app.middleware('http')
async def protections(request,call_next):
    if request.method not in ('GET','HEAD','OPTIONS'):
        origin=request.headers.get('origin')
        if origin and origin!=str(request.base_url).rstrip('/'):
            return Response('Origin rejected',403)
        if request.url.path!='/api/v1/auth/login' and request.cookies.get('mf_session') and request.headers.get('x-csrf-token')!=digest(request.cookies['mf_session']+'csrf'):
            return Response('CSRF token rejected',403)
    response=await call_next(request)
    response.headers['X-Content-Type-Options']='nosniff'; response.headers['X-Frame-Options']='DENY'; response.headers['Referrer-Policy']='no-referrer'
    response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    if request.url.path.startswith('/api/'): response.headers['Cache-Control']='no-store'
    return response

@app.get('/')
def home(): return FileResponse(ROOT/'static/index.html')

@app.get('/api/v1/health')
def health():
    with connect() as conn: conn.execute('SELECT 1')
    return {'status':'ok','database':'SQLite','data':'synthetic demo'}

class Login(BaseModel):
    username:str=Field(min_length=1,max_length=100)
    password:str=Field(min_length=1,max_length=200)

@app.post('/api/v1/auth/login')
def login(body:Login, request:Request):
    now=int(time.time()); username=body.username.strip().lower()
    with connect() as conn:
        conn.execute('DELETE FROM login_attempts WHERE at<?',(now-600,))
        if conn.execute('SELECT COUNT(*) FROM login_attempts WHERE username=?',(username,)).fetchone()[0]>=8: raise HTTPException(429,'Try again in ten minutes')
        row=conn.execute('SELECT * FROM users WHERE username=?',(username,)).fetchone()
        valid=False
        if row and row['active']:
            try: valid=ph.verify(row['password_hash'],body.password)
            except VerificationError: pass
        if not valid:
            conn.execute('INSERT INTO login_attempts(username,at) VALUES (?,?)',(username,now))
            if row: audit(conn,dict(row),'login.failed')
            conn.commit(); raise HTTPException(401,'Invalid credentials')
        conn.execute('DELETE FROM login_attempts WHERE username=?',(username,)); conn.execute('DELETE FROM sessions WHERE expires<?',(now,))
        token=secrets.token_urlsafe(32); conn.execute('INSERT INTO sessions VALUES (?,?,?)',(digest(token),row['id'],now+SESSION_SECONDS)); audit(conn,dict(row),'login.success')
    from fastapi.responses import JSONResponse
    response=JSONResponse({'ok':True}); response.set_cookie('mf_session',token,max_age=SESSION_SECONDS,httponly=True,samesite='strict',secure=request.url.scheme=='https'); return response

@app.get('/api/v1/auth/me')
def me(request:Request,user=Depends(current)): return {**user,'csrf':digest(request.cookies['mf_session']+'csrf')}

@app.post('/api/v1/auth/logout')
def logout(request:Request,user=Depends(current)):
    with connect() as conn:
        conn.execute('DELETE FROM sessions WHERE token_hash=?',(digest(request.cookies['mf_session']),)); audit(conn,user,'logout')
    response=Response(status_code=204); response.delete_cookie('mf_session'); return response

@app.get('/api/v1/dashboard')
def dashboard(days:int=365,user=Depends(current)):
    if days not in (30,90,365,1096): raise HTTPException(422,'Unsupported period')
    perms=user['permissions']; org=user['org_id']; result={'role':user['title'],'region':user['region'],'days':days}
    with connect() as conn:
        if 'system.read' in perms:
            result['system']={'organizations':rows(conn,'SELECT id,name FROM organizations'),'accounts':conn.execute('SELECT COUNT(*) FROM users').fetchone()[0],'database':'Connected','failed_jobs':conn.execute("SELECT COUNT(*) FROM model_runs WHERE state='failed'").fetchone()[0]}
        if 'users.read' in perms:
            result['users']=rows(conn,'SELECT id,username,role,region,active FROM users WHERE org_id=? ORDER BY id',(org,)); result['simulator']=dict(conn.execute('SELECT running,interval_seconds FROM simulator WHERE org_id=?',(org,)).fetchone())
        if 'sales.read' in perms or 'finance.read' in perms: result['sales']=sales(conn,user,days,'finance.read' in perms)
        if 'marketing.read' in perms: result['marketing']=rows(conn,'SELECT id,name,channel,spend/100.0 spend,impressions,clicks,conversions,revenue/100.0 revenue,ROUND(1.0*revenue/spend,2) roas FROM campaigns WHERE org_id=?',(org,))
        if 'inventory.read' in perms:
            where,args=scope(user,'i'); result['inventory']=rows(conn,f'SELECT i.product_id,p.name,i.region,i.stock,i.reorder_level FROM inventory i JOIN products p ON p.org_id=i.org_id AND p.id=i.product_id WHERE {where} ORDER BY i.stock LIMIT 500',args)
        if 'support.read' in perms:
            where,args=scope(user); result['tickets']=rows(conn,f'SELECT id,region,subject,priority,status FROM tickets WHERE {where} ORDER BY id DESC LIMIT 500',args)
        if 'audit.read' in perms: result['audit']=rows(conn,'SELECT a.created,u.username,a.action,a.detail FROM audit a LEFT JOIN users u ON u.id=a.user_id WHERE a.org_id=? ORDER BY a.id DESC LIMIT 200',(org,))
        if 'datasets.read' in perms: result['datasets']=rows(conn,'SELECT id,name,parent_id,created FROM datasets WHERE org_id=? ORDER BY id DESC',(org,))
        if 'models.read' in perms: result['runs']=rows(conn,'SELECT id,state,created,error FROM model_runs WHERE org_id=? ORDER BY id DESC LIMIT 20',(org,))
        if 'forecast.read' in perms:
            m=conn.execute("SELECT metrics FROM model_runs WHERE org_id=? AND state='completed' ORDER BY id DESC LIMIT 1",(org,)).fetchone()
            result['forecast']=json.loads(m[0])['forecast'] if m else []
        if 'shared.read' in perms: result['shared']=dict(conn.execute("SELECT COUNT(*) orders, COUNT(DISTINCT region) regions FROM orders WHERE org_id=? AND status='paid'",(org,)).fetchone())
    return result

class Simulator(BaseModel):
    running:bool
    interval_seconds:int=Field(default=3,ge=1,le=60)

@app.post('/api/v1/simulator')
def simulator(body:Simulator,user=Depends(require('simulator.manage'))):
    with connect() as conn:
        conn.execute('UPDATE simulator SET running=?,interval_seconds=? WHERE org_id=?',(int(body.running),body.interval_seconds,user['org_id'])); audit(conn,user,'simulator.changed',str(body.running))
    return {'ok':True}

class UserChange(BaseModel):
    active:bool

@app.post('/api/v1/users/{uid}')
def change_user(uid:int,body:UserChange,user=Depends(require('users.manage'))):
    with connect() as conn:
        target=conn.execute('SELECT * FROM users WHERE id=? AND org_id=?',(uid,user['org_id'])).fetchone()
        if not target: raise HTTPException(404,'User not found')
        if target['role']=='org_admin': raise HTTPException(403,'Administrator accounts cannot be changed here')
        conn.execute('UPDATE users SET active=? WHERE id=?',(int(body.active),uid)); conn.execute('DELETE FROM sessions WHERE user_id=?',(uid,)); audit(conn,user,'account.changed',str(uid))
    return {'ok':True}

class Stock(BaseModel):
    quantity:int=Field(ge=0,le=1000000)

@app.post('/api/v1/inventory/{pid}')
def stock(pid:int,body:Stock,user=Depends(require('inventory.update'))):
    with connect() as conn:
        cur=conn.execute('UPDATE inventory SET stock=? WHERE org_id=? AND region=? AND product_id=?',(body.quantity,user['org_id'],user['region'],pid))
        if not cur.rowcount: raise HTTPException(404,'Inventory not found')
        audit(conn,user,'inventory.updated',str(pid))
    return {'ok':True}

@app.post('/api/v1/tickets/{tid}/resolve')
def resolve(tid:int,user=Depends(require('support.update'))):
    with connect() as conn:
        cur=conn.execute("UPDATE tickets SET status='resolved' WHERE org_id=? AND region=? AND id=?",(user['org_id'],user['region'],tid))
        if not cur.rowcount: raise HTTPException(404,'Ticket not found')
        audit(conn,user,'ticket.resolved',str(tid))
    return {'ok':True}

class Query(BaseModel): query:str=Field(min_length=1,max_length=5000)

@app.post('/api/v1/sql')
def query(body:Query,user=Depends(require('sql.execute'))):
    with connect() as conn:
        try: result=sql_query(conn,user,body.query)
        except (sqlite3.Error,ValueError) as exc: raise HTTPException(400,str(exc))
        audit(conn,user,'sql.executed',f'{len(result["rows"])} result rows')
    return result

@app.post('/api/v1/datasets')
async def upload(file:UploadFile=File(...),user=Depends(require('datasets.write'))):
    raw=await file.read(5_000_001)
    if len(raw)>5_000_000: raise HTTPException(413,'Maximum file size is 5 MB')
    name=Path(file.filename or '').name
    try:
        if name.lower().endswith('.csv'): df=pd.read_csv(io.BytesIO(raw),nrows=20001)
        elif name.lower().endswith('.json'): df=pd.read_json(io.BytesIO(raw))
        else: raise ValueError('CSV and JSON only')
        if len(df)>20000 or len(df.columns)>60 or not len(df.columns): raise ValueError('Maximum 20,000 rows and 60 columns')
    except Exception: raise HTTPException(422,'Invalid or oversized CSV/JSON dataset')
    with connect() as conn:
        cur=conn.execute('INSERT INTO datasets(org_id,owner,name,content) VALUES (?,?,?,?)',(user['org_id'],user['id'],name[:120],df.to_json(orient='split',date_format='iso'))); audit(conn,user,'dataset.imported',str(cur.lastrowid)); return {'id':cur.lastrowid}

def dataset(conn,user,did):
    row=conn.execute('SELECT * FROM datasets WHERE id=? AND org_id=?',(did,user['org_id'])).fetchone()
    if not row: raise HTTPException(404,'Dataset not found')
    return row,pd.read_json(io.StringIO(row['content']),orient='split')

@app.get('/api/v1/datasets/{did}')
def preview(did:int,user=Depends(require('datasets.read'))):
    with connect() as conn: row,df=dataset(conn,user,did)
    return {'name':row['name'],'rows':len(df),'columns':len(df.columns),'duplicates':int(df.duplicated().sum()),'missing':int(df.isna().sum().sum()),'profile':[{'column':str(c),'type':str(df[c].dtype),'missing':int(df[c].isna().sum()),'unique':int(df[c].nunique())} for c in df.columns],'preview':json.loads(df.head(30).to_json(orient='records',date_format='iso'))}

@app.post('/api/v1/datasets/{did}/clean')
def clean(did:int,user=Depends(require('datasets.write'))):
    with connect() as conn:
        row,df=dataset(conn,user,did); df=df.drop_duplicates().copy()
        for c in df.select_dtypes(include='number').columns:
            median=df[c].median()
            if pd.notna(median): df[c]=df[c].fillna(median)
        cur=conn.execute('INSERT INTO datasets(org_id,owner,name,content,parent_id) VALUES (?,?,?,?,?)',(user['org_id'],user['id'],row['name']+' / cleaned',df.to_json(orient='split'),did)); audit(conn,user,'dataset.cleaned',str(did)); return {'id':cur.lastrowid}

@app.post('/api/v1/models/train')
def start_training(user=Depends(require('models.train'))):
    org=user['org_id']
    with connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute("SELECT 1 FROM model_runs WHERE org_id=? AND state='running'",(org,)).fetchone(): raise HTTPException(409,'Training already running')
        run=conn.execute("INSERT INTO model_runs(org_id,state) VALUES (?,'running')",(org,)).lastrowid; audit(conn,user,'model.training',str(run))
    def work():
        try:
            metrics=train(org,run)
            with connect() as conn: conn.execute("UPDATE model_runs SET state='completed',metrics=? WHERE id=?",(json.dumps(metrics,allow_nan=False),run))
        except Exception as exc:
            with connect() as conn: conn.execute("UPDATE model_runs SET state='failed',error=? WHERE id=?",(type(exc).__name__,run))
    Thread(target=work,daemon=True).start(); return {'id':run,'state':'running'}

@app.get('/api/v1/models/{rid}')
def model(rid:int,user=Depends(require('models.read'))):
    with connect() as conn: row=conn.execute('SELECT id,state,created,metrics,error FROM model_runs WHERE org_id=? AND id=?',(user['org_id'],rid)).fetchone()
    if not row: raise HTTPException(404,'Run not found')
    out=dict(row); out['metrics']=json.loads(out['metrics']) if out['metrics'] else None; return out

@app.get('/api/v1/reports.csv')
def report(days:int=365,user=Depends(require('reports.export'))):
    if days not in (30,90,365,1096): raise HTTPException(422,'Unsupported period')
    with connect() as conn:
        perms=user['permissions']
        if 'sales.read' in perms or 'finance.read' in perms: data=sales(conn,user,days,'finance.read' in perms)['regions']
        elif 'marketing.read' in perms: data=rows(conn,'SELECT name,channel,spend/100.0 spend,revenue/100.0 revenue FROM campaigns WHERE org_id=?',(user['org_id'],))
        elif 'inventory.read' in perms:
            where,args=scope(user); data=rows(conn,f'SELECT product_id,region,stock,reorder_level FROM inventory WHERE {where}',args)
        else: raise HTTPException(403,'No exportable data')
        audit(conn,user,'report.exported')
    buffer=io.StringIO()
    if data:
        writer=csv.DictWriter(buffer,fieldnames=data[0].keys()); writer.writeheader(); writer.writerows([{k:("'"+v if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@')) else v) for k,v in row.items()} for row in data])
    return Response(buffer.getvalue(),media_type='text/csv',headers={'Content-Disposition':'attachment; filename=metricflow-report.csv'})

@app.websocket('/api/v1/live')
async def live(ws:WebSocket):
    token=ws.cookies.get('mf_session'); user=identity(token)
    origin=ws.headers.get('origin'); host=ws.headers.get('host')
    if not user or not user['org_id'] or (origin and origin not in ('http://'+str(host),'https://'+str(host))):
        await ws.close(code=1008); return
    await ws.accept()
    try:
        while True:
            new=identity(token)
            if not new or new['id']!=user['id'] or new['role']!=user['role'] or new['region']!=user['region']: await ws.close(code=1008); return
            # Refresh signal carries no business data; REST rechecks current permissions.
            await ws.send_json({'type':'refresh','at':datetime.now(timezone.utc).isoformat()}); await asyncio.sleep(5)
    except (WebSocketDisconnect,RuntimeError): pass
