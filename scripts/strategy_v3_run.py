"""Append-only prospective v3. Public market data; Bounded test window (up to 168 hours)."""
import argparse,copy,json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import hourly,liquidity,market_snapshot as market
import strategy_v2 as v2, strategy_v2_run as oldrun, strategy_v2_macro as macro
import strategy_v3 as v

H,M,Q=v.H,v.M,v.Q
DURATION=168*H
LEAD=90_000
SYMBOLS=hourly.SYMBOLS
key=oldrun.key

def empty(target):return dict(version=v.VERSION,start=target,end=target+DURATION,calls={},results={},progress={})

def validate(s):
    if s['version']!=v.VERSION or not 0<s['end']-s['start']<=DURATION or s['start']%H or s['end']%H:raise ValueError('window')
    for k,p in s['calls'].items():
        if (p['coin'] not in SYMBOLS or k!=key(p['coin'],p['start']) or p['start']%H or not s['start']<=p['start']<s['end']
            or p['asOf']!=p['start']-45*M or not p['asOf']<=p['issuedAt']<p['start']-LEAD
            or p['forecast'] not in ('WAIT','LONG','SHORT') or p['direction'] not in ('WAIT','LONG','SHORT')
            or p['direction']!='WAIT' and p['forecast']!=p['direction']):
            raise ValueError('invalid plan or late')
    for k,r in s['results'].items():
        p=s['calls'][k]
        actual=v.h.direction(r['close']-r['open'])
        if (r['verifiedAt']<p['start']+H or r['actual']!=actual or r['hit']!=(p['forecast']==actual if p['forecast']!='WAIT' else None)
            or r['eligibleHit']!=(p['direction']==actual if p['direction']!='WAIT' else None) or r['verifiedMinutes']!=60 or r['verified5m']!=12 or r['verified15m']!=4):
            raise ValueError('invalid result')
    return s

def series(coin,target):
    begin,end=v.bounds(target)
    hours=hourly.candles(coin,H,begin,end)
    qs={}
    qb=target-(v.TRAIN+v.SKILL+3)*H; qe=target-45*M
    for t in range(qb,qe,900*Q):qs.update(hourly.candles(coin,Q,t,min(qe,t+900*Q)))
    flow=liquidity.binance_hours(coin,target-(v.TRAIN+v.SKILL+29)*H,end)
    return hours,qs,flow

def make_plans(target,snapshot,now,coins):
    with ThreadPoolExecutor(max_workers=5) as pool:
        jobs={c:pool.submit(market.optional,series,c,target) for c in set(coins)|{'BTC'}}
        cal_job=pool.submit(macro.collect,target)
        data={c:job.result() for c,job in jobs.items()}
        cal=cal_job.result()
        computed={}
        for c in coins:
            try:
                hours,qs,flow=data[c]; bh,bq,_=data['BTC']
                samples={t:v.evidence(t,hours,qs,bh,bq,flow) for t in range(target-(v.TRAIN+v.SKILL+2)*H,target+H,H)}
                scores={t:v.train(samples,hours,t)[0] for t in range(target-(v.SKILL+1)*H,target-H,H)}
                score,info=v.train(samples,hours,target)
                computed[c]=v.apply_skill(v.plan(c,target,score,info),v.skill_at(scores,hours,target))
            except (ValueError,TypeError,KeyError,IndexError,ArithmeticError):continue
        # Depth timestamps should be captured after all expensive historical operations.
        books=dict(zip(coins,pool.map(lambda c:market.optional(liquidity.current_book,c),coins)))
    at=market.clock('bingx')
    if not now<=at<target-LEAD:return {}
    out={}
    for c,p in computed.items():
        try:
            gated=v2.live_gate(p,snapshot,books[c],at,cal)
            out[key(c,target)]=gated
        except (ValueError,TypeError,KeyError,IndexError,ArithmeticError):
            # Preserve the calculated direction; absence of live evidence only blocks entry.
            out[key(c,target)]=dict(p,issuedAt=at,direction='WAIT',reasons=p['reasons']+['live_data_invalid'])
    # Missing inputs may recover on the next run before cutoff. Never synthesize a prediction.
    return out

def settle(p,now):
    bar,rows,_=oldrun.completed(p['coin'],p['start'])
    actual=v.h.direction(bar['close']-bar['open']); position=v.replay(p,rows)
    shadow=v.replay(dict(p,direction=p['shadowDirection']),rows)
    return dict(actual=actual,hit=p['forecast']==actual if p['forecast']!='WAIT' else None,
                eligibleHit=p['direction']==actual if p['direction']!='WAIT' else None,
                open=bar['open'],high=bar['high'],low=bar['low'],close=bar['close'],
                verifiedAt=market.clock('bingx'),verifiedMinutes=60,verified5m=12,verified15m=4,position=position,shadowPosition=shadow)

def preview(p,now):
    if p['direction']=='WAIT':return dict(status='skip',reason='filters',observedThrough=p['start'])
    end=min(p['start']+H,(now-5000)//M*M)
    if end<=p['start']:return None
    raw=hourly.candles(p['coin'],M,p['start'],end)
    seq=[raw[t] for t in range(p['start'],end,M)]
    r=v.replay(p,seq)
    return dict(r,observedThrough=end,checkedAt=market.clock('bingx'))

def summary(s,now):
    by={}
    for c in ('all',*SYMBOLS):
        ks=[k for k,p in s['calls'].items() if c=='all' or p['coin']==c]
        rows=[s['results'][k] for k in ks if k in s['results']]
        sig=[r for r in rows if r['hit'] is not None]; elig=[r for r in rows if r['eligibleHit'] is not None]
        valid=[r for r in rows if r['position']['status']!='ambiguous']; paired=[r for r in valid if r['shadowPosition']['status']!='ambiguous']; trades=[r['position'] for r in valid if r['position']['status']=='closed']
        expected=(4 if c=='all' else 1)*max(0,min((now//H*H-s['start'])//H,(s['end']-s['start'])//H))
        by[c]=dict(issued=len(ks),verified=len(rows),missing=max(0,expected-sum(s['calls'][k]['start']<now//H*H for k in ks)),
            pending=sum(s['calls'][k]['start']+H+5000<=now and k not in s['results'] for k in ks),
            directional=len(sig),hits=sum(r['hit'] for r in sig),eligible=len(elig),eligibleHits=sum(r['eligibleHit'] for r in elig),
            alwaysLong=sum(r['actual']=='LONG' for r in sig),alwaysShort=sum(r['actual']=='SHORT' for r in sig),
            wait=sum(s['calls'][k]['direction']=='WAIT' for k in ks),closed=len(trades),wins=sum(r['net']>0 for r in trades),
            noEntry=sum(r['position']['status']=='noEntry' for r in rows),ambiguous=len(rows)-len(valid),
            comparisonN=len(paired),meanPerPlanPct=round(100*sum(r['position'].get('net',0) for r in paired)/len(paired),6) if paired else None,
            shadowClosed=sum(r['shadowPosition']['status']=='closed' for r in rows),
            shadowMeanPerPlanPct=round(100*sum(r['shadowPosition'].get('net',0) for r in paired)/len(paired),6) if paired else None)
    return by

def advance(previous,snapshot,now,end=None):
    target=(now//H+1)*H
    s=copy.deepcopy(previous) if previous else empty(target)
    if end is not None:
        s['end']=min(s['end'],end)
    validate(s)
    due=[(k,p) for k,p in s['calls'].items() if k not in s['results'] and p['start']+H+5000<=now]
    active=[(k,p) for k,p in s['calls'].items() if p['start']<=now<p['start']+H and k not in s['results']]
    with ThreadPoolExecutor(max_workers=5) as pool:
        jobs={k:pool.submit(market.optional,settle,p,now) for k,p in due[:8]}
        if s['start']<=target<s['end'] and target-45*M+5000<=now<target-LEAD:
            coins=[c for c in SYMBOLS if key(c,target) not in s['calls']]
            if coins:
                s['calls'].update(make_plans(target,snapshot,now,coins))
        for k,job in jobs.items():
            r=job.result()
            if r is not None:s['results'][k]=r
        jobs={k:pool.submit(market.optional,preview,p,now) for k,p in active}
        s['progress']={k:r for k,job in jobs.items() if (r:=job.result()) is not None}
    s['summary']=summary(s,now)
    if s!=previous:s['updatedAt']=market.clock('bingx')
    return validate(s)

def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('previous');parser.add_argument('output');parser.add_argument('--market',required=True)
    parser.add_argument('--end-ms',type=int,help='Shorten the journal end; never extend it')
    args=parser.parse_args()
    prior=None if args.previous=='-' else json.loads(Path(args.previous).read_text())
    snapshot=json.loads(Path(args.market).read_text()) if Path(args.market).exists() else {}
    new=advance(prior,snapshot,market.clock('bingx'),args.end_ms)
    Path(args.output).write_text(json.dumps(new,ensure_ascii=False,allow_nan=False,indent=2,sort_keys=True)+'\n')
    print(new['summary']['all'])
if __name__=='__main__':main()
