"""Research/development then locked earlier, non-overlapping historical replication."""
import argparse, hashlib, json, os
from pathlib import Path
from statistics import mean
os.environ.setdefault('OMP_NUM_THREADS','1')
os.environ.setdefault('OPENBLAS_NUM_THREADS','1')
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
import check_strategy_v4 as check
import strategy_v4 as v4
import strategy_v41 as v
import strategy_v2 as v2

MODELS=('logistic','boosting')
THRESHOLDS=(.25,.35,.45,.55,.60,.65)
QUANTILES=(.75,.90)
MIN_DEV=40
MIN_DAYS=(21,7,14)

def load(cache, require_m5):
    out={coin:{} for coin in v.COINS}
    for path in sorted(Path(cache).glob('*.json')):
        coin,dt,a,b=path.stem.split('-');delta,start,end=map(int,(dt,a,b))
        if coin not in v.COINS or delta not in check.DELTAS:continue
        if not require_m5 and delta==5*v.M:continue
        rows=json.loads(path.read_text());v4.exact_bars(rows,start,end,delta)
        d=out[coin].setdefault(delta,{})
        for r in rows:
            if r['time'] in d and r!=d[r['time']]:raise ValueError('conflicting cache candles')
            d[r['time']]=r
    for coin in v.COINS:
        if not all(d in out[coin] for d in (v.H,v.Q,v.M)+( (5*v.M,) if require_m5 else ())):
            raise ValueError(f'{coin} missing timeframe')
    return out

def verified(data,coin,t,require_m5):
    if require_m5:return check.verified(data,coin,t)
    d=data[coin];rows=check.sequence(d[v.M],t,t+v.H,v.M)
    v4.exact_bars(rows,t,t+v.H,v.M)
    for delta,n in ((v.H,60),(v.Q,15)):
        for i in range(0,60,n):
            expected={k:d[delta][t+i*v.M][k] for k in ('open','high','low','close')}
            if v2.aggregate(rows[i:i+n])!=expected:raise ValueError(f'OHLC mismatch {coin} {t} {delta} {i}')
    return rows

def dataset(cache,start,end,require_m5):
    data=load(cache,require_m5)
    bad={c:set() for c in v.COINS};missing=[];entries=[]
    for t in range(start,end,v.H):
        for c in v.COINS:
            try:verified(data,c,t,require_m5)
            except (ValueError,KeyError) as err:
                bad[c].add(t);missing.append(dict(coin=c,start=t,reason=str(err)))
    for t in range(start,end-max(v.HORIZONS)*v.H+v.H,v.H):
        for c in v.COINS:
            if t in bad[c]:continue
            try:
                a,b=t-(v4.WINDOW+1)*v.H,t-v.H
                d,btc=data[c],data['BTC']
                ps=v.candidates(c,t,check.sequence(d[v.H],a,b,v.H),check.sequence(d[v.Q],b,t-v.Q,v.Q),
                                check.sequence(btc[v.H],a,b,v.H),check.sequence(btc[v.Q],b,t-v.Q,v.Q))
                rows=check.sequence(d[v.M],t,t+v.H,v.M)
            except (KeyError,ValueError) as err:
                missing.append(dict(coin=c,start=t,reason=f'features: {err}'));continue
            for p in ps:
                e=v.confirmed(p,rows)
                if e is None:continue
                e['outcomes']={str(horizon):v.outcome(e,d[v.M],bad[c],horizon) for horizon in v.HORIZONS}
                entries.append(e)
    print(f'Candidate entries {len(entries)}; unverified hours/features {len(missing)}',flush=True)
    return entries,missing

def arr(entries):return np.array([r['features'] for r in entries],dtype=float)
def labels(entries,horizon):return np.array([int(r['outcomes'][str(horizon)]['reason']=='target') for r in entries])

def make_model(name):
    if name=='logistic':return make_pipeline(StandardScaler(),LogisticRegression(C=.25,max_iter=400,random_state=42))
    if name=='boosting':return HistGradientBoostingClassifier(max_iter=100,max_leaf_nodes=7,min_samples_leaf=40,
                                                            learning_rate=.05,l2_regularization=2.,random_state=42)
    raise ValueError('model')

def logit(p):
    p=np.clip(p,1e-5,1-1e-5)
    return np.log(p/(1-p)).reshape(-1,1)

def fit(name,horizon,entries,start,cal_start,eval_start):
    # All labels in training and calibration are mature by their split, including full 6h purge.
    train=[r for r in v.matured(entries,horizon,start,cal_start) if r['start']+max(v.HORIZONS)*v.H<=cal_start]
    cal=[r for r in v.matured(entries,horizon,cal_start,eval_start) if r['start']+max(v.HORIZONS)*v.H<=eval_start]
    yt,yc=labels(train,horizon),labels(cal,horizon)
    if len(train)<200 or len(cal)<100 or min(int(yt.sum()),len(yt)-int(yt.sum()),int(yc.sum()),len(yc)-int(yc.sum()))<15:
        raise ValueError('not enough matured examples/classes')
    model=make_model(name);model.fit(arr(train),yt)
    raw=model.predict_proba(arr(cal))[:,1]
    calibrator=LogisticRegression(C=10.,max_iter=300,random_state=42).fit(logit(raw),yc)
    def predict(rows):
        if not rows:return np.array([],dtype=float)
        return calibrator.predict_proba(logit(model.predict_proba(arr(rows))[:,1]))[:,1]
    p=predict(cal)
    return predict,p,dict(trainEntries=len(train),trainTargets=int(yt.sum()),calEntries=len(cal),
                          calTargets=int(yc.sum()),calBrier=float(np.mean((p-yc)**2)),
                          calMin=float(p.min()),calMax=float(p.max()))

def eval_rows(entries,start,end):
    return [r for r in entries if start<=r['start'] and r['start']+max(v.HORIZONS)*v.H<=end]

def score_config(entries, scores, threshold, horizon, start, end):
    p=v.replay_portfolio(entries,scores,threshold,horizon,start,end)
    m=v.metrics(p['closed'],p['unknown'])
    return m, p

def raw(entries,horizon):
    rs=[r['outcomes'][str(horizon)] for r in entries]
    known=[r for r in rs if r['status']=='closed']
    tp=sum(r['reason']=='target' for r in known); n=len(rs)
    return dict(entries=n,closed=len(known),targets=tp,tpRate=tp/n if n else None,
                wins=sum(r['realizedR']>0 for r in known),winRate=sum(r['realizedR']>0 for r in known)/n if n else None,
                stops=sum(r['reason'] in ('stop','stopGap') for r in known),timeExits=sum(r['reason']=='time' for r in known),
                unknown=n-len(known),meanKnownR=mean(r['realizedR'] for r in known) if known else None)

def passed(m,minimum=v.MIN_ENTRY_COUNT):
    return (m['entries']>=minimum and m['tpRate'] is not None and m['tpRate']>=v.GOAL
            and m['winRate']>=v.GOAL and m['unknown']==0 and m['netUsd']>0 and m['stressNetUsd']>0)

def summaries(p):
    return dict(perCoin={c:v.metrics([r for r in p['closed'] if r['coin']==c],[r for r in p['unknown'] if r['coin']==c]) for c in v.COINS},
                perSide={s:v.metrics([r for r in p['closed'] if r['side']==s],[r for r in p['unknown'] if r['side']==s]) for s in v4.SIDES},
                balances=p['balances'],qualified=p['qualified'],skippedActive=p['skippedActive'],
                skippedBlocked=p['skippedBlocked'],closed=p['closed'],unknown=p['unknown'])

def params(args):
    a,b,c,e=map(check.stamp,(args.start,args.cal_start,args.eval_start,args.end))
    if not (b-a>=MIN_DAYS[0]*24*v.H and c-b>=MIN_DAYS[1]*24*v.H and e-c>=MIN_DAYS[2]*24*v.H):
        raise ValueError('requires 21d fit + 7d calibration + 14d evaluation')
    return a,b,c,e

def cache_digest(path):
    manifest=[(p.name,hashlib.sha256(p.read_bytes()).hexdigest()) for p in sorted(Path(path).glob('*.json'))]
    return check.digest(manifest)

def develop(args):
    a,b,c,e=params(args); entries,missing=dataset(args.cache,a,e,True)
    evaluation=eval_rows(entries,c,e);variants=[];portfolios={};fit_failures=[]
    for horizon in v.HORIZONS:
        for name in MODELS:
            try:predict,cal,fit_info=fit(name,horizon,entries,a,b,c)
            except ValueError as exc:
                fit_failures.append(dict(model=name,horizon=horizon,reason=str(exc)));continue
            scores=predict(evaluation)
            options=[('score',x,x) for x in THRESHOLDS]+[('calQuantile',q,float(np.quantile(cal,q))) for q in QUANTILES]
            for kind,value,threshold in options:
                key=f'{horizon}/{name}/{kind}/{value}'
                m,p=score_config(evaluation,scores,threshold,horizon,c,e)
                variant=dict(key=key,horizon=horizon,model=name,thresholdKind=kind,thresholdValue=value,
                             threshold=threshold,fit=fit_info,metrics=m,passed=passed(m))
                variants.append(variant);portfolios[key]=p
            print(f'Compared {name} horizon={horizon}',flush=True)
    adequate=[r for r in variants if r['metrics']['entries']>=MIN_DEV]
    successful=[r for r in adequate if r['passed']]
    # If none clears target, keep one explicitly exploratory best TP-rate comparator
    # with a minimum sample. No zero-entry "win rate" and no test retuning.
    pool=successful or adequate
    selected=max(pool,key=lambda r:(r['metrics']['tpRate'],r['metrics']['stressNetUsd'] if r['metrics']['stressNetUsd'] is not None else -1e99,r['metrics']['entries'])) if pool else None
    locked=({k:selected[k] for k in ('horizon','model','thresholdKind','thresholdValue')} if selected else None)
    if locked is not None:locked['digest']=check.digest(locked)
    report=dict(version=v.VERSION,mode='development_reused_history',start=a,calStart=b,evalStart=c,end=e,
                independentlyVerifiedM5=True,cacheSha256=cache_digest(args.cache),candidateEntries=len(entries),
                missing=missing,raw={str(h):raw(evaluation,h) for h in v.HORIZONS},
                rawByCoin={str(h):{coin:raw([r for r in evaluation if r['coin']==coin],h) for coin in v.COINS} for h in v.HORIZONS},
                variants=variants,fitFailures=fit_failures,selected=selected,locked=locked,
                selectedPortfolio=summaries(portfolios[selected['key']]) if selected else None,
                # Development includes previously inspected dates; never permits trading.
                productionApproved=False)
    check.write(args.output,report)
    print(json.dumps(dict(raw=report['raw'],selected=selected),indent=2),flush=True)

def validate(args):
    a,b,c,e=params(args)
    dev=json.loads(Path(args.development).read_text()); locked=dev.get('locked')
    if dev.get('version')!=v.VERSION or not locked or e>dev['start']:raise ValueError('requires locked nonoverlap earlier history')
    payload={k:x for k,x in locked.items() if k!='digest'}
    if locked['digest']!=check.digest(payload):raise ValueError('changed config')
    entries,missing=dataset(args.cache,a,e,args.independent_m5)
    horizon=locked['horizon'];name=locked['model']
    pred,cal,info=fit(name,horizon,entries,a,b,c)
    threshold=locked['thresholdValue'] if locked['thresholdKind']=='score' else float(np.quantile(cal,locked['thresholdValue']))
    evaluation=eval_rows(entries,c,e)
    m,p=score_config(evaluation,pred(evaluation),threshold,horizon,c,e)
    port=summaries(p)
    # Earlier historical period is a retrospective replication, not prospective proof.
    # No deployment is allowed by this research program, even if a point estimate passes.
    report=dict(version=v.VERSION,mode='earlier_nonoverlapping_retro_replication',start=a,calStart=b,evalStart=c,end=e,
                independentlyVerifiedM5=args.independent_m5,cacheSha256=cache_digest(args.cache),candidateEntries=len(entries),
                locked=locked,fit=info,threshold=threshold,metrics=m,portfolio=port,missing=missing,
                raw={str(h):raw(evaluation,h) for h in v.HORIZONS},
                achievedStatisticalTarget=passed(m),productionApproved=False,
                perCoinAchieved={coin:passed(x,v.MIN_COIN_COUNT) for coin,x in port['perCoin'].items()})
    check.write(args.output,report)
    print(json.dumps(dict(metrics=m,fit=info,threshold=threshold,perCoin=port['perCoin'],raw=report['raw']),indent=2),flush=True)

def main():
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='cmd',required=True)
    for name in ('develop','validate'):
        p=sub.add_parser(name);p.add_argument('output')
        for x in ('start','cal-start','eval-start','end','cache'):p.add_argument('--'+x,required=True)
        if name=='validate':
            p.add_argument('--development',required=True);p.add_argument('--independent-m5',action='store_true')
    args=parser.parse_args()
    if args.cmd=='develop':develop(args)
    else:validate(args)
if __name__=='__main__':main()
