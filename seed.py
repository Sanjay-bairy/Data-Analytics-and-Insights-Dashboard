import argparse
import math
import random
import secrets
from datetime import date, timedelta
from pathlib import Path
from argon2 import PasswordHasher
from db import connect, init, ROLES, REGIONS, DB


def seed(profile='small'):
    init()
    rng = random.Random(42)
    counts = {'small': (800,80,11000), 'medium': (5000,500,100000), 'large': (25000,2000,150000)}
    ncustomers, nproducts, norders = counts[profile]
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=1095)
    credentials = []
    with connect() as conn:
        if conn.execute('SELECT COUNT(*) FROM organizations').fetchone()[0]:
            raise SystemExit('Database already initialized. No existing data was modified.')
        ph = PasswordHasher()
        for org, name in [(1,'Meridian Retail'),(2,'Harbor Commerce')]:
            conn.execute('INSERT INTO organizations VALUES (?,?)',(org,name))
            conn.execute('INSERT INTO simulator(org_id) VALUES (?)',(org,))
            for role in ROLES:
                if role == 'super_admin' and org == 2: continue
                username = 'platform' if role == 'super_admin' else f'{"meridian" if org==1 else "harbor"}.{role}'
                password = secrets.token_urlsafe(15)
                scope = 'South' if role in ('sales','inventory','support') else None
                conn.execute('INSERT INTO users(org_id,username,password_hash,role,region) VALUES (?,?,?,?,?)',(None if role=='super_admin' else org,username,ph.hash(password),role,scope))
                credentials.append(f'{username}: {password}')
            customers = [(org,i,rng.choice(REGIONS),(start-timedelta(days=rng.randrange(730))).isoformat()) for i in range(1,ncustomers+1)]
            conn.executemany('INSERT INTO customers VALUES (?,?,?,?)',customers)
            categories = ['Electronics','Home & living','Apparel','Grocery','Sports']
            products=[]
            for i in range(1,nproducts+1):
                category=categories[i%len(categories)]
                price=rng.randint(150,6500)*100
                products.append((org,i,f'{category} / SKU-{i:04}',category,price,int(price*rng.uniform(.48,.82))))
            conn.executemany('INSERT INTO products VALUES (?,?,?,?,?,?)',products)
            conn.executemany('INSERT INTO inventory VALUES (?,?,?,?,?)',[(org,p[1],r,rng.randrange(3,180),25) for p in products for r in REGIONS])
            weights=[(1+d/1600)*(1.4 if (start+timedelta(days=d)).month in (10,11,12) else 1)*(1.18 if (start+timedelta(days=d)).weekday()>=5 else 1) for d in range(1096)]
            days=rng.choices(range(1096),weights=weights,k=norders)
            order_rows=[]
            customer_weights=[1/(1+i/200) for i in range(ncustomers)]
            for i,(day,c) in enumerate(zip(days,rng.choices(customers,weights=customer_weights,k=norders)),1):
                p=rng.choice(products); qty=rng.choices([1,2,3,4],[65,25,8,2])[0]
                discount=rng.choice([0,0,.05,.1,.2]); amount=round(qty*p[4]*(1-discount)); status=rng.choices(['paid','failed','refunded'],[92,5,3])[0]
                order_rows.append((org,i,c[1],p[1],c[2],(start+timedelta(days=day)).isoformat(),qty,amount,qty*p[5],status,None))
            conn.executemany('INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?,?)',order_rows)
            for i in range(1,31):
                spend=rng.randint(10000,150000)*100; impressions=rng.randint(10000,150000); clicks=int(impressions*rng.uniform(.015,.09)); conversions=int(clicks*rng.uniform(.025,.12))
                conn.execute('INSERT INTO campaigns VALUES (?,?,?,?,?,?,?,?,?)',(org,i,f'Campaign {i:02}',rng.choice(['Search','Email','Social']),spend,impressions,clicks,conversions,conversions*rng.randint(1500,6500)*100))
            conn.executemany('INSERT INTO tickets VALUES (?,?,?,?,?,?,?)',[(org,i,c[1],c[2],rng.choice(['Delivery enquiry','Return request','Order status']),rng.choice(['Normal','High']),rng.choice(['open','resolved','resolved'])) for i,c in enumerate(rng.choices(customers,k=400),1)])
            conn.executemany('INSERT INTO expenses VALUES (?,?,?)',[(org,(start+timedelta(days=i)).isoformat(),rng.randint(3000,9000)*100) for i in range(1096)])
    path=DB.parent/'demo_accounts.txt'; path.write_text('\n'.join(credentials)+'\n'); path.chmod(0o600)
    print(f'Initialized {profile} synthetic dataset. Local credentials: {path}')

if __name__=='__main__':
    parser=argparse.ArgumentParser(); parser.add_argument('--profile',choices=['small','medium','large'],default='small'); seed(parser.parse_args().profile)
