"""Chronological walk-forward test Dec 2–10 UTC, before the v2 and night tests.
No current/future derivative snapshots or book/news reconstructed."""
import argparse,datetime,json
from pathlib import Path
from statistics import mean
from collections import Counter
import hourly, strategy_v3 as v, strategy_v2 as v2, check_strategy_v2 as old
H,M,Q=v.H,v.M,v.Q
BEGIN=int(datetime.datetime.fromisoformat('2026-12-02T00:00:00+00:00').timestamp()*1000)
END=BEGIN+192*H
START=v.bounds(BEGIN)[0]

def stats(rows):
    comparable=[r for r in rows if r['trade']['status']!='ambiguous' and r['oldTrade']['status']!='ambiguous' and r['shadowTrade']['status']!='ambiguous']
    trades=[r['trade'] for r in comparable if r['trade']['status']=='closed']
    shadow=[r['shadowTrade'] for r in comparable if r['shadowTrade']['status']=='closed']
    prev=[r['oldTrade'] for r in comparable if r['oldTrade']['status']=='closed']
    signed=[r for r in rows if r['forecast']!='WAIT']
    eligible=[r for r in rows if r['direction']!='WAIT']
    old_signed=[r for r in rows if r['oldDirection']!='WAIT']
    return dict(n=len(rows),forecastN=len(signed),hits=sum(r['forecast']==r['actual'] for r in signed),
        longHits=sum(r['actual']=='LONG' for r in signed),shortHits=sum(r['actual']=='SHORT' for r in signed),
        eligible=len(eligible),eligibleHits=sum(r['direction']==r['actual'] for r in eligible),
        oldEligible=len(old_signed),oldHits=sum(r['oldDirection']==r['actual'] for r in old_signed),
        newHitsOnOld=sum(r['forecast']==r['actual'] for r in old_signed),
        closed=len(trades),wins=sum(r['net']>0 for r in trades),oldClosed=len(prev),oldWins=sum(r['net']>0 for r in prev),
        comparable=len(comparable),ambiguous=len(rows)-len(comparable),
        meanPerPlanPct=round(100*sum(r['net'] for r in trades)/len(comparable),6) if comparable else None,
        oldMeanPerPlanPct=round(100*sum(r['net'] for r in prev)/len(comparable),6) if comparable else None,
        meanTradePct=round(100*mean(r['net'] for r in trades),6) if trades else None,
        shadowClosed=len(shadow),shadowWins=sum(r['net']>0 for r in shadow),shadowMeanPerPlanPct=round(100*sum(r['net'] for r in shadow)/len(comparable),6) if comparable else None,
        skillPassed=sum(r['skill']['passGate'] for r in rows),
        reasons=dict(Counter(r['trade']['reason'] for r in rows)))

def run(cache):
    hours={c:old.history(c,H,START,END,cache) for c in hourly.SYMBOLS}
    qs={c:old.history(c,Q,BEGIN-(v.TRAIN+v.SKILL+3)*H,END,cache) for c in hourly.SYMBOLS}
    rows=[]
    for c,series in hours.items():
        print('Checking',c,flush=True)
        minutes=old.history(c,M,BEGIN-15*M,END,cache)
        flow=old.history(c,H,BEGIN-(v.TRAIN+v.SKILL+29)*H,END,cache,True)
        samples={t:v.evidence(t,series,qs[c],hours['BTC'],qs['BTC'],flow) for t in range(BEGIN-(v.TRAIN+v.SKILL+2)*H,END,H)}
        scores={t:v.train(samples,series,t)[0] for t in range(BEGIN-(v.SKILL+1)*H,END,H)}
        for t in range(BEGIN,END,H):
            seq=[minutes[u] for u in range(t,t+H,M)]
            prior=[minutes[u] for u in range(t-15*M,t,M)]
            bar=series[t]; agg=v2.aggregate(seq)
            if agg!={k:bar[k] for k in ('open','high','low','close')}:raise ValueError(f'OHLC mismatch {c} {t}')
            for i in range(0,60,15):
                q=qs[c][t+i*M]
                if v2.aggregate(seq[i:i+15])!={k:q[k] for k in ('open','high','low','close')}:raise ValueError(f'M15 mismatch {c} {t}')
            score,info=scores[t],samples[t][1];raw=v.plan(c,t,score,info);p=v.apply_skill(raw,v.skill_at(scores,series,t))
            bars=[series[u] for u in range(t-201*H,t-H,H)]
            btc=[hours['BTC'][u] for u in range(t-201*H,t-H,H)]
            prev=v2.core(c,t,bars,btc,flow)
            rows.append(dict(coin=c,start=t,actual=v.h.direction(bar['close']-bar['open']),forecast=p['forecast'],direction=p['direction'],
                oldDirection=prev['direction'],score=p['modelScore'],trade=v.replay(p,seq),shadowTrade=v.replay(raw,seq),skill=p["skill"],oldTrade=v2.replay(prev,seq,prior)))
    return dict(version=v.VERSION,start=BEGIN,end=END,simulation=True,fee=v.FEE,slippage=v.SLIP,minutesVerified=len(rows)*60,
             full=stats(rows),coins={c:stats([r for r in rows if r['coin']==c]) for c in hourly.SYMBOLS},
             rows=rows,limitations='Historical price and flow only; no reconstructed CoinGlass, book, OI, funding or macro gates. Direction and P&L separate. Original v3 rule frozen before initial run; v3.1 quality gate added after initial result, so retest is exploratory. Prospective data separate.')
if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('output');parser.add_argument('--cache')
    args=parser.parse_args();a=run(args.cache)
    Path(args.output).write_text(json.dumps(a,allow_nan=False,indent=2,sort_keys=True)+'\n')
    print(json.dumps(a['full'],indent=2))
