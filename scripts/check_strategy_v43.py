"""Reproducible retrospective scanner v4.3. Local caches only, no order APIs."""
import argparse, csv, hashlib, json
from datetime import datetime, timezone, timedelta
from pathlib import Path
import strategy_v43 as v
import strategy_v2 as v2
import strategy_v4 as v4
from check_strategy_v4 import stamp,write,digest,sequence

H,Q,M,COINS=v.H,v.Q,v.M,v.COINS
A=stamp('2026-08-25T00:00+03:00')
B=stamp('2026-10-06T00:00+03:00')
C=stamp('2026-11-17T00:00+03:00')
D=stamp('2026-12-29T00:00+03:00')
PARTIAL=stamp('2026-09-22T00:00+03:00')
MSK=timezone(timedelta(hours=3))

def iso(t):return datetime.fromtimestamp(t/1000,MSK).isoformat(timespec='minutes')

def load_aux(folder,coin,kind,a,b):
    out={}
    for path in sorted(Path(folder).glob(coin+'-*.json')):
        _,start,end=path.stem.split('-')
        if int(start)>=b or int(end)<=a:continue
        for r in json.loads(path.read_text()):
            t=r['time']
            if t<a or t>=b:continue
            val=r if kind=='funding' else r['oi']
            if t in out and out[t]!=val:raise ValueError('conflicting '+kind)
            out[t]=val
    if kind=='funding' and set(out)!=set(range(-(-a//v.FUNDING_PERIOD)*v.FUNDING_PERIOD,b,v.FUNDING_PERIOD)):
        raise ValueError(f'{coin}: missing funding boundary')
    return out

def load_prices(folder,coin):
    data={d:{} for d in (H,Q,5*M,M)}
    for path in sorted(Path(folder).glob(coin+'-*.json')):
        _,d,a,b=path.stem.split('-');d,a,b=map(int,(d,a,b))
        rows=json.loads(path.read_text());v4.exact_bars(rows,a,b,d)
        for r in rows:
            if r['time'] in data[d] and r!=data[d][r['time']]:raise ValueError('conflicting market cache')
            data[d][r['time']]=r
    return data

def aggregate(rows):
    return dict(time=rows[0]['time'],volume=sum(r['volume'] for r in rows),**v2.aggregate(rows))

def verify(data,t,deltas):
    rows=sequence(data[M],t,t+H,M)
    for d in deltas:
        n=d//M
        for i in range(0,60,n):
            expected=data[d][t+i*M]
            if any(expected[k]!=x for k,x in v2.aggregate(rows[i:i+n]).items()):
                raise ValueError('OHLC mismatch '+str(n)+'m '+iso(t+i*M))
    return rows

def collect(folder,oi_dir,a,b):
    events=[];errors=[];counts={'H1_M1':0,'H1_M15_M1':0,'H1_M15_M5_M1':0}
    fingerprints={};oi_gaps=0
    for coin in COINS:
        data=load_prices(folder,coin);oi=load_aux(oi_dir,coin,'oi',a-2*H,b)
        fingerprints[coin]=digest(sorted(oi.items()))
        bad=set()
        for t in range(a,b,H):
            deltas=(H,Q,5*M) if a==C else (H,Q) if t>=PARTIAL else (H,)
            try:
                rows=verify(data,t,deltas)
                counts[{1:'H1_M1',2:'H1_M15_M1',3:'H1_M15_M5_M1'}[len(deltas)]]+=1
            except (KeyError,ValueError) as err:
                errors.append(dict(coin=coin,start=iso(t),reason=str(err)));bad.add(t)
        for t in range(a,b-max(v.HOLD)*H+H,H):
            if t in bad:continue
            # Keep all independent H1 for history. Build absent early M15 from closed M1 only.
            qs=[data[Q].get(u) or aggregate(sequence(data[M],u,u+Q,M)) for u in range(t-H,t-Q,Q)]
            hours=sequence(data[H],t-201*H,t-H,H)
            p=v.prepare(coin,t,hours,qs,oi)
            if p['oiChange'] is None:oi_gaps+=1
            rows=sequence(data[M],t,t+H,M)
            for setup in v.SETUPS:
                e=v.probe(p,setup,rows)
                if e:
                    e['outcomes']={n:v.settle(v.reserve_target(e,n),data[M],bad,n) for n in v.HOLD}
                    events.append(e)
    if oi_gaps:raise ValueError(f'{oi_gaps} missing OI inputs, inspect or retry archive')
    print(iso(a),len(events),'candidates;',counts,'unverified',len(errors),'OI gaps',oi_gaps,flush=True)
    return events,dict(verified=counts,errors=errors,oiGaps=oi_gaps,oiSHA256=fingerprints,
                       candlesSHA256=digest([(p.name,hashlib.sha256(p.read_bytes()).hexdigest()) for p in sorted(Path(folder).glob('*.json'))]))

def summarize(rows):
    return dict(metrics=v.metrics(rows),coins={x:v.metrics([r for r in rows if r['coin']==x]) for x in COINS},
                sides={x:v.metrics([r for r in rows if r['side']==x]) for x in ('LONG','SHORT')})

def analyze(events,funding,a,b,rule):
    rows,details=v.portfolio(events,rule,funding,a,b)
    return dict(rule=rule,**details,**summarize(rows)),rows

def prior(path,funding):
    """Fixed prior quantities from the published CSV. No re-sizing of old positions."""
    groups={}
    with open(path,newline='') as f:
        for r in csv.DictReader(f):
            key=r['version']+'_'+r['period'];g=groups.setdefault(key,dict(before=0.,funding=0.,known=0,unknown=0))
            if r['status']!='closed':g['unknown']+=1;continue
            start,end=[int(datetime.fromisoformat(r[k]).timestamp()*1000) for k in ('entryMsk','exitKnownByMsk')]
            g['before']+=float(r['netUsd']);g['known']+=1
            for t in range((start//v.FUNDING_PERIOD+1)*v.FUNDING_PERIOD,end,v.FUNDING_PERIOD):
                row=funding[r['coin']][t]
                g['funding']+=(-1 if r['side']=='LONG' else 1)*float(r['quantity'])*row['rate']*row['mark']
    for g in groups.values():g['after']=None if g['unknown'] else g['before']+g['funding']
    return groups

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage',choices=['develop','replicate'])
    parser.add_argument('root',type=Path);parser.add_argument('output',type=Path)
    parser.add_argument('--locked',type=Path)
    args=parser.parse_args();root=args.root
    dev=args.stage=='develop'
    a,b=(B,D) if dev else (A,B)
    funding={coin:load_aux(root/'fund43',coin,'funding',a,b) for coin in COINS}
    out=dict(version=v.VERSION,stage=args.stage,start=iso(a),endExclusive=iso(b),
             productionApproved=False,fundingDigest=digest(funding))
    if dev:
        ev1,v1=collect(root/'v41-independent',root/'oi43',B,C)
        ev2,v2_=collect(root/'v4-candle-cache',root/'oi43',C,D)
        events=ev1+ev2
        variants=[]
        for rule in v.RULES:
            result,_=analyze(events,funding,a,b,rule)
            variants.append({k:result[k] for k in ('rule','metrics','missingOI','skipped')})
        winner=v.select(variants)
        if winner is None:raise ValueError('no eligible development rule')
        out.update(coverage=[v1,v2_],variants=variants,locked=winner,
                   previousFundingCheck=prior(Path(__file__).resolve().parents[1]/'tests/strategy-v41-v42-trades.csv',funding))
    else:
        if not args.locked:raise ValueError('requires development report')
        lock=json.loads(args.locked.read_text());winner=tuple(lock['locked'])
        if lock['stage']!='develop' or lock['version']!=v.VERSION or lock['start']!=iso(B) or list(winner)!=v.select(lock['variants']):
            raise ValueError('development selection mismatch')
        if lock['code']!=code():raise ValueError('rules changed')
        events,info=collect(root/'new43',root/'oi43',A,B)
        out.update(coverage=[info],locked=winner,developmentDigest=digest(lock))
    result,rows=analyze(events,funding,a,b,winner)
    out.update(result=result,code=code(),trades=rows,goalReached=v.achieved(result['metrics']))
    out['byWindow']={iso(t):summarize([r for r in rows if t<=r['start']<t+14*24*H])['metrics']
                     for t in range(a,b,14*24*H)}
    # Same entry setup and holding horizon with and without OI; no holdout reselection.
    out['pairedGates']={g:analyze(events,funding,a,b,(winner[0],g,winner[2]))[0]['metrics'] for g in v.GATES}
    write(args.output,out)
    print(winner,result['metrics'],flush=True)

def code():
    return {f:hashlib.sha256(Path(__file__).with_name(f).read_bytes()).hexdigest()
            for f in ('check_strategy_v43.py','strategy_v43.py')}

if __name__=='__main__':main()
