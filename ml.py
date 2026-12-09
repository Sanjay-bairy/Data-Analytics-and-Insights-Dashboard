import json
from datetime import timedelta
from pathlib import Path
import joblib
import numpy as np
import pandas as pd
from sklearn.cluster import KMeans
from sklearn.ensemble import IsolationForest, RandomForestRegressor, RandomForestClassifier
from sklearn.linear_model import LogisticRegression, LinearRegression
from sklearn.metrics import mean_absolute_error, mean_squared_error, accuracy_score, f1_score, roc_auc_score, silhouette_score
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline
from db import connect, DB


def regression(y, pred):
    return {'MAE': round(float(mean_absolute_error(y,pred)),2), 'RMSE': round(float(np.sqrt(mean_squared_error(y,pred))),2)}


def classification(y, pred, prob):
    return {'accuracy':round(float(accuracy_score(y,pred)),4),'F1':round(float(f1_score(y,pred,zero_division=0)),4),'ROC AUC':round(float(roc_auc_score(y,prob)),4) if len(np.unique(y))>1 else None}


def train(org, run):
    with connect() as conn:
        data=pd.read_sql_query('SELECT * FROM orders WHERE org_id=? ORDER BY day,id',conn,params=(org,))
    data['day']=pd.to_datetime(data.day)
    paid=data[data.status=='paid'].copy()
    daily=paid.groupby('day').amount.sum().asfreq('D',fill_value=0)/100
    table=pd.DataFrame({'y':daily,'lag7':daily.shift(7),'lag14':daily.shift(14),'avg7':daily.shift(1).rolling(7).mean(),'weekday':daily.index.dayofweek,'month':daily.index.month}).dropna()
    x=table.drop(columns='y'); y=table.y; cut=int(len(table)*.8)
    forecast=RandomForestRegressor(n_estimators=60,min_samples_leaf=5,random_state=42,n_jobs=2).fit(x.iloc[:cut],y.iloc[:cut])
    pred=forecast.predict(x.iloc[cut:]); baseline=x.lag7.iloc[cut:]
    result={'Revenue forecasting':{'algorithm':'Random Forest / seasonal naive baseline','metrics':regression(y.iloc[cut:],pred),'baseline':regression(y.iloc[cut:],baseline),'test_rows':len(pred),'evaluation':'Chronological one-step predictions with observed prior days'}}
    # Refit on all observations for a recursive future forecast, separate from evaluation.
    forecast.fit(x,y); hist=daily.tolist(); future=[]
    for i in range(1,31):
        day=daily.index[-1]+timedelta(days=i)
        features=pd.DataFrame([[hist[-7],hist[-14],np.mean(hist[-7:]),day.dayofweek,day.month]],columns=x.columns)
        val=max(0,float(forecast.predict(features)[0])); hist.append(val); future.append({'day':day.date().isoformat(),'value':round(val,2)})
    cutoff=paid.day.max()-timedelta(days=90); past=paid[paid.day<=cutoff]; later=paid[paid.day>cutoff]
    rfm=past.groupby('customer_id').agg(last=('day','max'),frequency=('id','count'),monetary=('amount','sum'))
    rfm['recency']=(cutoff-rfm.pop('last')).dt.days; rfm.monetary/=100
    features=rfm[['recency','frequency','monetary']]; labels=(~rfm.index.isin(later.customer_id)).astype(int)
    from sklearn.model_selection import train_test_split
    a,b,c,d=train_test_split(features,labels,test_size=.25,random_state=42,stratify=labels)
    churn=make_pipeline(StandardScaler(),LogisticRegression(max_iter=500)).fit(a,c)
    result['Customer churn']={'algorithm':'Logistic Regression','metrics':classification(d,churn.predict(b),churn.predict_proba(b)[:,1]),'test_rows':len(b),'evaluation':'90-day inactivity label; earlier features; held-out customers'}
    scaler=StandardScaler(); scaled=scaler.fit_transform(features); cluster=KMeans(n_clusters=4,n_init=10,random_state=42).fit(scaled)
    result['Customer segmentation']={'algorithm':'K-Means / RFM','metrics':{'silhouette':round(float(silhouette_score(scaled,cluster.labels_,sample_size=min(2000,len(scaled)),random_state=42)),4)},'segments':[{ 'cluster':int(k),'customers':int((cluster.labels_==k).sum()),'mean_recency':round(float(features.loc[cluster.labels_==k,'recency'].mean()),1)} for k in range(4)],'evaluation':'In-sample cluster separation'}
    vals=daily.to_numpy().reshape(-1,1); cut2=int(len(vals)*.8); anomaly=IsolationForest(n_estimators=80,contamination=.03,random_state=42).fit(vals[:cut2]); flags=anomaly.predict(vals[cut2:]); result['Anomaly detection']={'algorithm':'Isolation Forest','metrics':{'flagged days':int((flags==-1).sum()),'evaluated days':len(flags)},'evaluation':'Unlabelled historical flags, not accuracy'}
    weekly=paid.assign(week=paid.day.dt.to_period('W').dt.start_time).groupby(['product_id','week']).quantity.sum().reset_index(); weekly['lag']=weekly.groupby('product_id').quantity.shift(); weekly['month']=weekly.week.dt.month; weekly=weekly.dropna().sort_values('week'); boundary=weekly.week.quantile(.8); tr=weekly.week<boundary; cols=['product_id','lag','month']; demand=RandomForestRegressor(n_estimators=40,min_samples_leaf=5,random_state=42,n_jobs=2).fit(weekly.loc[tr,cols],weekly.loc[tr,'quantity']); result['Product demand']={'algorithm':'Random Forest','metrics':regression(weekly.loc[~tr,'quantity'],demand.predict(weekly.loc[~tr,cols])),'baseline':regression(weekly.loc[~tr,'quantity'],weekly.loc[~tr,'lag']),'evaluation':'Next observed selling week, not latent demand or stockout-adjusted demand'}
    split=data.day.quantile(.8); cols2=['amount','quantity','product_id']; train_rows=data[data.day<split]; test_rows=data[data.day>=split]; payment=make_pipeline(StandardScaler(),LogisticRegression(max_iter=500)).fit(train_rows[cols2],train_rows.status.eq('failed')); target=test_rows.status.eq('failed'); result['Payment failure']={'algorithm':'Logistic Regression','metrics':classification(target,payment.predict(test_rows[cols2]),payment.predict_proba(test_rows[cols2])[:,1]),'evaluation':'Chronological holdout; no outcome features; synthetic failures are mostly random'}
    history=paid[paid.day<cutoff]; held=paid[paid.day>cutoff]; popular=history.product_id.value_counts().head(5).index.tolist(); actual=held.groupby('customer_id').product_id.apply(set); hits=[len(set(popular)&s) for s in actual]; result['Product recommendations']={'algorithm':'Popularity baseline','metrics':{'precision@5':round(float(np.mean(hits)/5),4),'recall@5':round(float(np.mean([h/len(s) for h,s in zip(hits,actual)])),4)},'evaluation':'Future purchased products; non-personalized baseline'}
    artifact=DB.parent/'models'/f'{org}-{run}.joblib'; artifact.parent.mkdir(exist_ok=True)
    joblib.dump({'forecast':forecast,'churn':churn,'scaler':scaler,'cluster':cluster,'anomaly':anomaly,'demand':demand,'payment':payment,'popular':popular},artifact)
    return {'models':result,'forecast':future,'history':[{'day':d.date().isoformat(),'value':round(float(v),2)} for d,v in daily.tail(60).items()]}
