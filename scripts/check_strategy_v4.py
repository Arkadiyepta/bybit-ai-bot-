"""Chronological research/holdout of v4. Public BingX only, never publishes forecasts.

Example (timestamps must have timezone):
 python3 -B scripts/check_strategy_v4.py backtest report.json \
   --train-start 2026-11-17T00:00:00+03:00 --split 2026-12-15T00:00:00+03:00 \
   --end 2026-12-29T00:00:00+03:00 --cache .v4-cache
 python3 -B scripts/check_strategy_v4.py scan report.json prospective.json
"""
import argparse, hashlib, json, time
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import hourly
import market_snapshot as market
import strategy_v2 as v2
import strategy_v4 as v

MIN_TRAIN=28*24*v.H
MIN_TEST=14*24*v.H
DELTAS={v.H:'1h',v.Q:'15m',5*v.M:'5m',v.M:'1m'}


def stamp(s):
    d=datetime.fromisoformat(s)
    if d.tzinfo is None:raise ValueError('include timezone')
    t=int(d.timestamp()*1000)
    if t%v.H:raise ValueError('must be whole hour')
    return t

def write(path, obj):
    path=Path(path)
    tmp=path.with_suffix(path.suffix+'.tmp')
    tmp.write_text(json.dumps(obj,ensure_ascii=False,allow_nan=False,indent=2,sort_keys=True)+'\n')
    tmp.replace(path)

def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def download(coin, delta, start, end, cache=None):
    """Chunked, exact timestamp coverage; retries do not fabricate bars."""
    out={}
    if start%delta or end%delta or end<=start:raise ValueError('bad range')
    if cache is not None:cache=Path(cache); cache.mkdir(parents=True,exist_ok=True)
    for a in range(start,end,1000*delta):
        b=min(a+1000*delta,end)
        path=cache/f'{coin}-{delta}-{a}-{b}.json' if cache is not None else None
        if path is not None and path.exists():
            rows=json.loads(path.read_text())
        else:
            for attempt in range(3):
                try:
                    raw=market.fetch(market.BINGX+'/openApi/swap/v3/quote/klines',
                                     symbol=coin+'-USDT',interval=DELTAS[delta],
                                     startTime=a,endTime=b-1,limit=(b-a)//delta)['data']
                    parsed=hourly.parse(raw,delta,b)
                    rows=[parsed[t] for t in range(a,b,delta)]
                    v.exact_bars(rows,a,b,delta)
                    break
                except (OSError,ValueError,TypeError,KeyError,IndexError) as err:
                    if attempt==2:raise RuntimeError(f'{coin} {DELTAS[delta]} {a}–{b}: incomplete public data') from err
                    time.sleep(2**attempt)
            if path is not None:write(path,rows)
            time.sleep(.4)
        v.exact_bars(rows,a,b,delta)
        out.update((r['time'],r) for r in rows)
    return out

def sequence(data,a,b,delta):
    return [data[t] for t in range(a,b,delta)]

def features(data, coin,t):
    h,q=data[coin][v.H],data[coin][v.Q]
    bh,bq=data['BTC'][v.H],data['BTC'][v.Q]
    a,b=t-(v.WINDOW+1)*v.H,t-v.H
    return v.candidates(coin,t,sequence(h,a,b,v.H),sequence(q,b,t-v.Q,v.Q),
                        sequence(bh,a,b,v.H),sequence(bq,b,t-v.Q,v.Q))

def verified(data,coin,t):
    d=data[coin]
    rows=sequence(d[v.M],t,t+v.H,v.M)
    refs=[(v.H,60),(v.Q,15),(5*v.M,5)]
    for delta,n in refs:
        for i in range(0,60,n):
            actual=v2.aggregate(rows[i:i+n])
            expected={k:d[delta][t+i*v.M][k] for k in ('open','high','low','close')}
            if actual!=expected:raise ValueError(f'OHLC mismatch {coin} {t} {delta} {i}')
    return rows

def reconcile(data,start,end):
    """Retry inconsistent slots. Replace only whole, independently reconciled hours."""
    attempts=[]
    for t in range(start,end,v.H):
        for coin in v.COINS:
            try:verified(data,coin,t)
            except (ValueError,KeyError) as original:
                try:
                    fresh={coin:{d:download(coin,d,t,t+v.H) for d in DELTAS}}
                    verified(fresh,coin,t)
                    for d in DELTAS:data[coin][d].update(fresh[coin][d])
                    attempts.append(dict(coin=coin,start=t,status='recovered',original=str(original)))
                except (ValueError,KeyError,RuntimeError,OSError) as exc:
                    attempts.append(dict(coin=coin,start=t,status='unresolved',original=str(original),retry=str(exc)))
    return attempts

def backtest(data,start,split,end):
    if not (split-start>=MIN_TRAIN and end-split>=MIN_TEST and all(t%v.H==0 for t in (start,split,end))):
        raise ValueError('require at least 28d training + 14d holdout')
    training=[]; train_missing=[]; holdout_missing=[]
    # Only training outcomes are retained as model labels.
    for t in range(start,split,v.H):
        for c in v.COINS:
            try:
                rows=verified(data,c,t)
                ps=features(data,c,t)
            except (ValueError,KeyError) as exc:
                train_missing.append(dict(coin=c,start=t,reason=str(exc)))
                continue
            for p in ps:
                r=v.replay(p,rows)
                ex=v.example(p,r)
                if ex:training.append(ex)
    results=[]; bycoin={c:[] for c in v.COINS}
    equity={c:v.SLEEVE for c in v.COINS}
    blocked=set(); diagnostic=[]
    # Frozen training set; no tuning, updating, or selection using holdout labels.
    for t in range(split,end,v.H):
        for c in v.COINS:
            try:
                rows=verified(data,c,t)
                ps=features(data,c,t)
            except (ValueError,KeyError) as exc:
                holdout_missing.append(dict(coin=c,start=t,reason=str(exc)))
                continue
            # Hypothetical independent candidate outcomes, not a simultaneous account.
            for candidate in ps:
                r=v.replay(candidate,rows)
                diagnostic.append(dict(r,coin=c,start=t,side=candidate['side'],setup=candidate['setup']))
            plan,_=v.choose(ps,training,min(split,t-v.Q))
            if plan is None:continue
            if c in blocked:
                r=dict(status='blocked',reason='uncertain_prior')
            else:
                r=v.replay(plan,rows,equity[c])
                if r['status']=='closed':equity[c]+=r['netUsd']
                elif r['status'] in ('ambiguous','liquidation_uncertain'):blocked.add(c)
            r=dict(r,coin=c,start=t,side=plan['side'],setup=plan['setup'],estimate=plan['estimate'])
            results.append(r); bycoin[c].append(r)
    slots=(end-split)//v.H
    summary=v.metrics(results,slots*len(v.COINS))
    summary['blocked']=sum(r['status']=='blocked' for r in results)
    summary['missing']=len(holdout_missing)
    summary['wait']-=summary['missing']
    summary['verifiedSlots']=summary['hours']-summary['missing']
    percoin={c:v.metrics(rs,slots) for c,rs in bycoin.items()}
    for c,m in percoin.items():
        m['missing']=sum(r['coin']==c for r in holdout_missing)
        m['wait']-=m['missing']
        m['verifiedSlots']=slots-m['missing']
    perside={s:v.metrics([r for r in results if r['side']==s],slots*len(v.COINS)) for s in v.SIDES}
    for s in perside:
        # directional slices are not separate opportunities; avoid mislabeled WAIT rates
        for k in ('wait','hours'):perside[s].pop(k)
    persetup={s:v.metrics([r for r in results if r['setup']==s],slots*len(v.COINS)) for s in v.SETUPS}
    for s in persetup:
        for k in ('wait','hours'):persetup[s].pop(k)
    def raw_metrics(rows):
        m=v.metrics(rows,len(rows))
        for k in ('hours','wait','netUsd'):m.pop(k)  # overlapping hypotheticals, not portfolio P&L
        return m
    baseline=dict(all=raw_metrics(diagnostic),
                  byCoin={c:raw_metrics([r for r in diagnostic if r['coin']==c]) for c in v.COINS},
                  bySide={side:raw_metrics([r for r in diagnostic if r['side']==side]) for side in v.SIDES},
                  bySetup={setup:raw_metrics([r for r in diagnostic if r['setup']==setup]) for setup in v.SETUPS})
    # Training diagnostics, not validation results.
    cohorts={}
    for c in v.COINS:
        for side in v.SIDES:
            for setup in v.SETUPS:
                ex=[r for r in training if r['coin']==c and r['side']==side and r['setup']==setup]
                cohorts[f'{c}/{side}/{setup}']=dict(entries=len(ex),targets=sum(r['tp'] for r in ex),
                                                    tpRate=sum(r['tp'] for r in ex)/len(ex) if ex else None)
    return dict(version=v.VERSION,parameters=v.PARAMETERS,trainStart=start,split=split,end=end,
                source='BingX USDT perp H1/M15/M5/M1',mode='historical_only',
                training=training,trainingSha256=digest(training),
                holdout=summary,perCoin=percoin,perSide=perside,perSetup=persetup,trainingCohorts=cohorts,ungatedHypothetical=baseline,holdoutResults=results,
                holdoutSha256=digest(results),trainingMissing=train_missing,holdoutMissing=holdout_missing,
                passed=v.validated(summary) and not blocked and not holdout_missing,
                coinPassed={c:v.validated(percoin[c],v.MIN_COIN_ENTRIES) for c in v.COINS},
                balances={c:None if c in blocked else eq for c,eq in equity.items()})

def public_clock(venue):
    for attempt in range(3):
        try:return market.clock(venue)
        except (OSError,ValueError,TypeError,KeyError):
            if attempt==2:raise
            time.sleep(2**attempt)

def run_history(args):
    a,b,e=map(stamp,(args.train_start,args.split,args.end))
    if not (b-a>=MIN_TRAIN and e-b>=MIN_TEST):raise ValueError('require 28d/14d')
    now=public_clock('bingx')
    if e+5000>now:raise ValueError('only completed history')
    def collect(c):
        print('Downloading',c,flush=True)
        result={d:download(c,d,a-(v.WINDOW+1)*v.H if d==v.H else a-v.H if d==v.Q else a,e,args.cache)
                for d in DELTAS}
        print('Verified download',c,flush=True)
        return result
    with ThreadPoolExecutor(max_workers=4) as pool:
        data=dict(zip(v.COINS,pool.map(collect,v.COINS)))
    recovery=reconcile(data,a,e)
    report=backtest(data,a,b,e)
    report['dataRecovery']=recovery
    write(args.output,report)
    print(json.dumps(dict(passed=report['passed'],holdout=report['holdout'],perCoin=report['perCoin']),indent=2))

def scan(report, now, clock=market.clock, fetch=download):
    """Research only. Fail closed if model is not validated; never send orders."""
    target=(now//v.H+1)*v.H
    def waits(reason):
        return [dict(coin=c,start=target,direction='WAIT',reason=reason) for c in v.COINS]
    if (report.get('version')!=v.VERSION or report.get('parameters')!=v.PARAMETERS or
        report.get('source')!='BingX USDT perp H1/M15/M5/M1' or
        report.get('trainingSha256')!=digest(report.get('training')) or
        report.get('holdoutSha256')!=digest(report.get('holdoutResults')) or
        not 0<=target-v.Q-report.get('end',target)<=7*24*v.H or
        report.get('end',0)-report.get('split',0)<MIN_TEST or
        report.get('split',0)-report.get('trainStart',0)<MIN_TRAIN or
        report.get('passed') is not True or report.get('holdoutMissing')!=[]):
        return waits('validation_not_passed')
    summary=v.metrics(report['holdoutResults'],(report['end']-report['split'])//v.H*len(v.COINS))
    if summary['wait']<0 or any(r['status']=='blocked' for r in report['holdoutResults']) or not v.validated(summary):
        return waits('validation_not_passed')
    if not target-v.Q+5000<=now<target-v.LEAD:return waits('outside_publication_window')
    coin_ok={c:v.validated(v.metrics([r for r in report['holdoutResults'] if r['coin']==c],
                                       (report['end']-report['split'])//v.H),v.MIN_COIN_ENTRIES)
             for c in v.COINS}
    inputs={}
    for c in v.COINS:
        if c!='BTC' and not coin_ok[c]:continue
        try:
            inputs[c]={v.H:fetch(c,v.H,target-(v.WINDOW+1)*v.H,target-v.H),
                       v.Q:fetch(c,v.Q,target-v.H,target-v.Q)}
        except (RuntimeError,ValueError,KeyError,OSError):pass
    plans=[]
    for c in v.COINS:
        if not coin_ok[c]:
            plans.append(dict(coin=c,start=target,direction='WAIT',reason='coin_validation_not_passed'))
            continue
        try:
            chosen,assessed=v.choose(features(inputs,c,target),report['training'],report['split'])
            plans.append(dict(chosen, direction=chosen['side'], researchOnly=True) if chosen else
                         dict(coin=c,start=target,direction='WAIT',reason='outcome_filter',assessed=assessed))
        except (ValueError,KeyError,ArithmeticError):plans.append(dict(coin=c,start=target,direction='WAIT',reason='missing_data'))
    at=clock('bingx')
    if not now<=at<target-v.LEAD:return waits('late_calculation')
    return [dict(p,calculatedAt=at) for p in plans]

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='cmd',required=True)
    p=sub.add_parser('backtest');p.add_argument('output')
    for s in ('train-start','split','end'):p.add_argument('--'+s,required=True)
    p.add_argument('--cache',default='.v4-cache')
    p=sub.add_parser('scan');p.add_argument('report');p.add_argument('output')
    args=parser.parse_args()
    if args.cmd=='backtest':run_history(args)
    else:
        report=json.loads(Path(args.report).read_text())
        plans=scan(report,public_clock('bingx'),clock=public_clock)
        write(args.output,dict(version=v.VERSION,researchOnly=True,plans=plans))
        print(json.dumps(plans,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
