#!/usr/bin/env python3
"""Quote-only historical paper model; not a replay of unrecorded trade/depth.
Uses same crossing logic as paper500_threshold_compare.historical. Uniform
2-second entry delay, top of book, $100 margin, 10x, $1.40 round trip assumed,
net target $10/stop $5, 15-minute timeout, five slots and no overlapping pair.
Only samples available at the time are used. Missing or open results separate.
"""
import bisect,collections,json,argparse
from pathlib import Path
from paper500_threshold_compare import SYMBOLS,MAJORS

def read(path):
    xs=collections.defaultdict(list)
    for l in path.open():
        try:r=json.loads(l)
        except json.JSONDecodeError:continue
        s=r.get("symbol")
        if r.get("kind")=="book" and s in SYMBOLS:
            t=r["exchange_ms"];b=r["bid"];a=r["ask"]
            if not xs[s] or t>xs[s][-1][0]:xs[s].append((t,b,a,(b+a)/2))
    return xs

def events(xs,factor):
    es=[]
    for s,rows in xs.items():
        times=[r[0] for r in rows];prices=[r[3] for r in rows]
        armed={"UP":True,"DOWN":True};last={};last_sec=-1;segment=0
        for i,(ts,_,_,price) in enumerate(rows):
            if i and ts-times[i-1]>3000:segment=i;armed={"UP":True,"DOWN":True};last={}
            if ts//1000==last_sec:continue
            last_sec=ts//1000;measured=[]
            for sec,base in ((15,.4),(60,.4),(180,.8)):
                threshold=base*factor*(.5 if s in MAJORS else 1)
                k=bisect.bisect_right(times,ts-sec*1000,segment,i)-1
                if k>=segment and ts-sec*1000-times[k]<=2000:
                    measured.append((sec,threshold,100*(price/prices[k]-1)))
            if not measured:continue
            for direction,sign in (("UP",1),("DOWN",-1)):
                if all(sign*pct<th/2 for _,th,pct in measured):armed[direction]=True
                if not armed[direction] or ts-last.get(direction,-10000000)<120000:continue
                cand=next(((w,th,pct) for w,th,pct in measured if sign*pct>=th),None)
                if cand:
                    armed[direction]=False;last[direction]=ts
                    j=bisect.bisect_left(times,ts+30000,i);confirm=None
                    if j<len(times) and times[j]-ts<=32000 and all(b-a<=3000 for a,b in zip(times[i:j],times[i+1:j+1])):
                        gain=sign*100*(prices[j]/price-1)
                        if gain>=.05:confirm=times[j]
                    es.append(dict(symbol=s,initial_ms=ts,direction=direction,confirm_ms=confirm,initial_price=price))
    return sorted(es,key=lambda e:e["initial_ms"])

def simulate(xs,es,confirmed):
    timestamps={s:[r[0] for r in a] for s,a in xs.items()}
    active=[];records=[];skips=collections.Counter();cash=500
    def settle(t):
        nonlocal cash
        for a in active[:]:
            if a["exit_ms"] is not None and a["exit_ms"]<=t:
                active.remove(a);cash+=100+a["net"]
    cohort=[e for e in es if not confirmed or e["confirm_ms"] is not None]
    for e in sorted(cohort,key=lambda e:(e["confirm_ms"] if confirmed else e["initial_ms"],e["symbol"])):
        s=e["symbol"];sign=1 if e["direction"]=="UP" else -1
        decision=e["confirm_ms"] if confirmed else e["initial_ms"]
        t=decision+2000;settle(t)
        if any(a["symbol"]==s for a in active):skips["pair_open"]+=1;continue
        if cash<100 or len(active)>=5:skips["capital"]+=1;continue
        times=timestamps[s];rows=xs[s];i=bisect.bisect_left(times,t)
        if i>=len(times) or times[i]-t>2000:skips["entry_data"]+=1;continue
        entry=rows[i][2 if sign>0 else 1];start=times[i];deadline=start+900000
        def net(r):return sign*(r[1 if sign>0 else 2]/entry-1)*1000-1.4
        status="OPEN";exit_ms=None;pn=None
        for j in range(i+1,len(rows)):
            if times[j]-times[j-1]>3000:status="GAP_UNKNOWN";break
            pnl=net(rows[j])
            if pnl>=10:status="TP";exit_ms=times[j];pn=pnl;break
            if pnl<=-5:status="SL";exit_ms=times[j];pn=pnl;break
            if times[j]>=deadline:status="TIME";exit_ms=times[j];pn=pnl;break
        rec=dict(symbol=s,initial_ms=e["initial_ms"],decision_ms=decision,entry_ms=start,entry=entry,direction=e["direction"],status=status,exit_ms=exit_ms,net=round(pn,4) if pn is not None else None)
        records.append(rec);active.append(rec);cash-=100
    settle(max(t[-1] for t in timestamps.values() if t))
    net=sum(r["net"] for r in records if r["net"] is not None)
    return dict(candidates=len(cohort),executions=len(records),counts=dict(collections.Counter(r["status"] for r in records)),net_closed=round(net,2),balance_realized=round(500+net,2),skips=dict(skips),records=records)

def report(path):
    xs=read(path);out={}
    for arm,factor in (("current",1),("lower",.5)):
        es=events(xs,factor)
        out[arm]={"price_initial":simulate(xs,es,False),"price_30s":simulate(xs,es,True)}
    return out

if __name__=="__main__":
    a=argparse.ArgumentParser();a.add_argument("input",type=Path);a.add_argument("output",type=Path);x=a.parse_args()
    o=report(x.input);x.output.write_text(json.dumps(o,separators=(",",":")))
    print(json.dumps({arm:{k:{i:j for i,j in v.items() if i!="records"} for k,v in m.items()} for arm,m in o.items()},separators=(",",":")))
