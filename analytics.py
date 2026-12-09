from contextlib import closing
import sqlite3
import time
from db import rows


def scope(user, alias=''):
    p=alias+'.' if alias else ''
    sql=f'{p}org_id=?'; args=[user['org_id']]
    if user['region']:
        sql+=f' AND {p}region=?'; args.append(user['region'])
    return sql,args


def sales(conn,user,days=365,finance=False):
    where,args=scope(user,'o'); where+=' AND o.day>=date(\'now\',?)'; args.append(f'-{days} days')
    totals=conn.execute(f'''SELECT COUNT(*) orders, COUNT(DISTINCT customer_id) customers, COALESCE(SUM(CASE WHEN status='paid' THEN amount ELSE 0 END),0) revenue, COALESCE(SUM(CASE WHEN status='paid' THEN amount-cost ELSE 0 END),0) gross_profit, SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) failures FROM orders o WHERE {where}''',args).fetchone()
    out=dict(totals); out['revenue']/=100; out['gross_profit']/=100; out['failures']=out['failures'] or 0
    trend=rows(conn,f"SELECT substr(o.day,1,7) period, SUM(o.amount)/100.0 value FROM orders o WHERE {where} AND o.status='paid' GROUP BY period ORDER BY period",args)
    categories=rows(conn,f"SELECT p.category label, SUM(o.amount)/100.0 value FROM orders o JOIN products p ON p.org_id=o.org_id AND p.id=o.product_id WHERE {where} AND o.status='paid' GROUP BY p.category ORDER BY value DESC",args)
    regional=rows(conn,f"SELECT o.region, COUNT(*) orders, SUM(CASE WHEN status='paid' THEN amount ELSE 0 END)/100.0 revenue FROM orders o WHERE {where} GROUP BY o.region",args)
    recent=rows(conn,f'SELECT o.id,o.day,o.region,p.category,o.quantity,o.amount/100.0 amount,o.status FROM orders o JOIN products p ON p.org_id=o.org_id AND p.id=o.product_id WHERE {where} ORDER BY o.day DESC,o.id DESC LIMIT 20',args)
    if finance:
        out['expenses']=conn.execute("SELECT COALESCE(SUM(amount),0)/100.0 FROM expenses WHERE org_id=? AND day>=date('now',?)",(user['org_id'],f'-{days} days')).fetchone()[0]
        out['net_profit']=round(out['gross_profit']-out['expenses'],2)
    else: out.pop('gross_profit')
    return {'totals':out,'trend':trend,'categories':categories,'regions':regional,'recent':recent}


def sql_query(conn,user,query):
    # Execute only against an isolated in-memory snapshot of the authorized sales view.
    if len(query)>5000: raise ValueError('Query too long')
    where,args=scope(user,'o')
    data=conn.execute(f'SELECT o.id,o.day,o.region,p.category,o.quantity,o.amount/100.0,o.status FROM orders o JOIN products p ON p.org_id=o.org_id AND p.id=o.product_id WHERE {where} LIMIT 200000',args)
    with closing(sqlite3.connect(':memory:')) as sandbox:
        sandbox.execute('CREATE TABLE sales(order_id INTEGER, day TEXT, region TEXT, category TEXT, quantity INTEGER, amount REAL, status TEXT)')
        sandbox.executemany('INSERT INTO sales VALUES (?,?,?,?,?,?,?)',data)
        allowed={sqlite3.SQLITE_SELECT,sqlite3.SQLITE_READ,sqlite3.SQLITE_FUNCTION,sqlite3.SQLITE_RECURSIVE}
        functions={'sum','avg','count','min','max','round','substr','strftime','date','coalesce','abs','lower','upper','length','rank','dense_rank','row_number','lag','lead','nullif','total','trim'}
        def authorize(action,a,b,*rest):
            if action not in allowed or (action==sqlite3.SQLITE_READ and a!='sales') or (action==sqlite3.SQLITE_FUNCTION and (b or '').lower() not in functions): return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        sandbox.set_authorizer(authorize); started=time.monotonic(); sandbox.set_progress_handler(lambda: int(time.monotonic()-started>1.5),1000)
        try:
            cur=sandbox.execute(query); result=cur.fetchmany(501)
            if cur.description is None: raise ValueError('Only analytical queries are allowed')
            return {'columns':[d[0] for d in cur.description],'rows':result[:500],'truncated':len(result)>500,'ms':round((time.monotonic()-started)*1000,1)}
        finally: sandbox.close()
