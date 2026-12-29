"""Frozen development comparison and nonoverlapping retrospective replication."""
import argparse, json, math
from pathlib import Path
import numpy as np
from sklearn.linear_model import LogisticRegression
import check_strategy_v4 as c4
import check_strategy_v41 as c
import strategy_v41 as v41
import strategy_v42 as v
import strategy_v4 as v4

MODES=('price','flow')
MODELS=c.MODELS
THRESHOLDS=c.THRESHOLDS
QUANTILES=c.QUANTILES

def load_flow(path):
    out={coin:{v.H:{},v.Q:{}} for coin in v.COINS}
    for p in sorted(Path(path).glob('*.json')):
        coin,dt,a,b=p.stem.split('-');delta,start,end=map(int,(dt,a,b))
        if coin not in out or delta not in out[coin]:raise ValueError('bad flow cache name')
        rows=json.loads(p.read_text())
        if [r['time'] for r in rows]!=list(range(start,end,delta)):raise ValueError('flow timestamps')
        for r in rows:
            if not (all(math.isfinite(r[k]) for k in ('close','quote','buy')) and r['close']>0 and r['quote']>0 and 0<=r['buy']<=r['quote']):
                raise ValueError('flow value')
            if r['time'] in out[coin][delta] and out[coin][delta][r['time']]!=r:raise ValueError('conflicting flow')
            out[coin][delta][r['time']]=r
    return out

def dataset(cache,flowcache,start,end,m5):
    data=c.load(cache,m5);flow=load_flow(flowcache)
    bad={coin:set() for coin in v.COINS};missing=[];entries=[];flow_missing=[]
    for t in range(start,end,v.H):
        for coin in v.COINS:
            try:c.verified(data,coin,t,m5)
            except (ValueError,KeyError) as err:
                bad[coin].add(t);missing.append(dict(coin=coin,start=t,reason=str(err)))
    for t in range(start,end-max(v.HORIZONS)*v.H+v.H,v.H):
        for coin in v.COINS:
            if t in bad[coin]:continue
            try:
                a,b=t-(v4.WINDOW+1)*v.H,t-v.H
                d,btc=data[coin],data['BTC'];qs=c4.sequence(d[v.Q],b,t-v.Q,v.Q)
                ps=v.candidates(coin,t,c4.sequence(d[v.H],a,b,v.H),qs,c4.sequence(btc[v.H],a,b,v.H),
                                c4.sequence(btc[v.Q],b,t-v.Q,v.Q))
                rows=c4.sequence(d[v.M],t,t+v.H,v.M)
            except (KeyError,ValueError) as err:
                missing.append(dict(coin=coin,start=t,reason=f'features: {err}'));continue
            ff={}
            for side in v4.SIDES:
                if not ps:continue
                try:ff[side]=v.flow_features(coin,side,t,flow[coin],flow['BTC'],ps[0]['atr'],qs)
                except (KeyError,ValueError,ZeroDivisionError) as err:
                    flow_missing.append(dict(coin=coin,start=t,side=side,reason=str(err)));ff[side]=None
            for p in ps:
                en=v.confirmed(p,rows)
                if en is None:continue
                en['flowFeatures']=ff.get(en['side'])
                en['outcomes']={str(h):v.outcome(en,d[v.M],bad[coin],h) for h in v.HORIZONS}
                entries.append(en)
    print(f'v4.2 entries={len(entries)} missing={len(missing)} flowMissing={len(flow_missing)}',flush=True)
    return entries,missing,flow_missing

def getx(entries,mode):
    return np.array([e['features']+(e['flowFeatures'] if mode=='flow' else []) for e in entries],dtype=float)

def fit(name,mode,h,entries,start,cal_start,eval_start):
    # Compare feature sets on the same available inputs; purge 24h at all splits.
    def mature(a,b):
        return [r for r in entries if a<=r['start'] and r['start']+max(v.HORIZONS)*v.H<=b
                and r['flowFeatures'] is not None and r['outcomes'][str(h)]['status']=='closed']
    train,cal=mature(start,cal_start),mature(cal_start,eval_start)
    yt,yc=c.labels(train,h),c.labels(cal,h)
    if len(train)<200 or len(cal)<100 or min(int(yt.sum()),len(yt)-int(yt.sum()),int(yc.sum()),len(yc)-int(yc.sum()))<15:
        raise ValueError('insufficient matured examples/classes')
    model=c.make_model(name);model.fit(getx(train,mode),yt)
    raw=model.predict_proba(getx(cal,mode))[:,1]
    calibrator=LogisticRegression(C=10.,max_iter=300,random_state=42).fit(c.logit(raw),yc)
    def predict(rows):
        if not rows:return np.array([],dtype=float)
        return calibrator.predict_proba(c.logit(model.predict_proba(getx(rows,mode))[:,1]))[:,1]
    p=predict(cal)
    return predict,p,dict(trainEntries=len(train),trainTargets=int(yt.sum()),calEntries=len(cal),
                          calTargets=int(yc.sum()),calBrier=float(np.mean((p-yc)**2)),
                          calMin=float(p.min()),calMax=float(p.max()))
def eval_rows(entries,start,end):
    return [e for e in entries if start<=e['start'] and e['start']+max(v.HORIZONS)*v.H<=end and e['flowFeatures'] is not None]

def develop(args):
    a,b,d,e=c.params(args);entries,missing,flow_missing=dataset(args.cache,args.flow_cache,a,e,True)
    evaluation=eval_rows(entries,d,e);variants=[];ports={};failures=[]
    for horizon in v.HORIZONS:
        for mode in MODES:
            for name in MODELS:
                try:pred,cal,info=fit(name,mode,horizon,entries,a,b,d)
                except ValueError as exc:failures.append(dict(horizon=horizon,mode=mode,model=name,reason=str(exc)));continue
                scores=pred(evaluation)
                options=[('score',x,x) for x in THRESHOLDS]+[('calQuantile',q,float(np.quantile(cal,q))) for q in QUANTILES]
                for kind,val,thr in options:
                    key=f'{horizon}/{mode}/{name}/{kind}/{val}'
                    p=v.portfolio(evaluation,scores,thr,horizon,d,e);m=v41.metrics(p['closed'],p['unknown'])
                    variant=dict(key=key,horizon=horizon,featureMode=mode,model=name,thresholdKind=kind,thresholdValue=val,
                                 threshold=thr,fit=info,metrics=m,passed=c.passed(m))
                    variants.append(variant);ports[key]=p
                print(f'v4.2 compared {horizon} {mode} {name}',flush=True)
    adequate=[r for r in variants if r['metrics']['entries']>=c.MIN_DEV]
    success=[r for r in adequate if r['passed']]
    # Prefer robust TP rate (Wilson lower bound), not a 1-trade winner.
    pool=success or adequate
    selected=max(pool,key=lambda r:(r['metrics']['tpRateWilson95'][0],r['metrics']['stressNetUsd'] if r['metrics']['stressNetUsd'] is not None else -1e99,r['metrics']['entries'])) if pool else None
    locked=({k:selected[k] for k in ('horizon','featureMode','model','thresholdKind','thresholdValue')} if selected else None)
    if locked:locked['digest']=c4.digest(locked)
    report=dict(version=v.VERSION,mode='development_reused_history',start=a,calStart=b,evalStart=d,end=e,
                independentlyVerifiedM5=True,cacheSha256=c.cache_digest(args.cache),flowCacheSha256=c.cache_digest(args.flow_cache),
                candidateEntries=len(entries),missing=missing,flowMissing=flow_missing,
                raw={str(h):c.raw(evaluation,h) for h in v.HORIZONS},variants=variants,fitFailures=failures,
                selected=selected,locked=locked,selectedPortfolio=c.summaries(ports[selected['key']]) if selected else None,
                productionApproved=False)
    c4.write(args.output,report)
    print(json.dumps(dict(raw=report['raw'],selected=selected),indent=2),flush=True)

def validate(args):
    a,b,d,e=c.params(args)
    dev=json.loads(Path(args.development).read_text());lock=dev.get('locked')
    if dev.get('version')!=v.VERSION or not lock or e>dev['start']:raise ValueError('locked nonoverlapping earlier history required')
    payload={k:x for k,x in lock.items() if k!='digest'}
    if c4.digest(payload)!=lock['digest']:raise ValueError('changed config')
    entries,missing,flow_missing=dataset(args.cache,args.flow_cache,a,e,args.independent_m5)
    horizon=lock['horizon'];pred,cal,info=fit(lock['model'],lock['featureMode'],horizon,entries,a,b,d)
    thr=lock['thresholdValue'] if lock['thresholdKind']=='score' else float(np.quantile(cal,lock['thresholdValue']))
    evaluation=eval_rows(entries,d,e)
    p=v.portfolio(evaluation,pred(evaluation),thr,horizon,d,e);m=v41.metrics(p['closed'],p['unknown'])
    port=c.summaries(p)
    report=dict(version=v.VERSION,mode='earlier_nonoverlapping_retro_replication',start=a,calStart=b,evalStart=d,end=e,
                independentlyVerifiedM5=args.independent_m5,cacheSha256=c.cache_digest(args.cache),flowCacheSha256=c.cache_digest(args.flow_cache),
                candidateEntries=len(entries),missing=missing,flowMissing=flow_missing,locked=lock,fit=info,threshold=thr,
                metrics=m,portfolio=port,raw={str(h):c.raw(evaluation,h) for h in v.HORIZONS},
                achievedStatisticalTarget=c.passed(m),productionApproved=False,
                perCoinAchieved={coin:c.passed(row,v41.MIN_COIN_COUNT) for coin,row in port['perCoin'].items()})
    c4.write(args.output,report)
    print(json.dumps(dict(metrics=m,fit=info,threshold=thr,perCoin=port['perCoin'],raw=report['raw']),indent=2),flush=True)
def main():
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='cmd',required=True)
    for name in ('develop','validate'):
        p=sub.add_parser(name);p.add_argument('output')
        for x in ('start','cal-start','eval-start','end','cache','flow-cache'):p.add_argument('--'+x,required=True)
        if name=='validate':
            p.add_argument('--development',required=True);p.add_argument('--independent-m5',action='store_true')
    args=parser.parse_args()
    (develop if args.cmd=='develop' else validate)(args)
if __name__=='__main__':main()
