#!/usr/bin/env python3
"""Offline evaluator for completed paired threshold and trend shadow runs.
No live scanner changes or message/order transport. Threshold uses received
bid/ask snapshots and recorded local dispatch; trend uses closed 1m OHLC.
Different sources/entry clocks, so never pool P&L across experiments.
"""
import argparse,collections,json,math,os,statistics
from pathlib import Path
import paper500 as p
from paper500_threshold_backtest import simulate
from paper500_threshold_compare import SYMBOLS

def load(path):
    if not path.exists():return []
    raw=path.read_bytes().split(b"\n")
    if raw[-1]:raw.pop()
    return [json.loads(l) for l in raw if l.strip()]
def idx(rows,fn):
    d={}
    for r in rows:
        k=fn(r)
        if k in d and r!=d[k]:raise ValueError("conflicting duplicate")
        d[k]=r
    return d
def key_initial(r):return r["symbol"],r["exchange_ms"]
def key_follow(r):return r["symbol"],r["initial_exchange_ms"]
def compact(r):return {k:v for k,v in r.items() if k!="records"}
def quote_samples(path):
    by=collections.defaultdict(list)
    for r in load(path):
        s=r["symbol"];t=r["received_ms"];b=float(r["bid"]);a=float(r["ask"])
        if s not in SYMBOLS or not 0<b<a or not all(math.isfinite(x) for x in (b,a)):continue
        if not -1000<=t-r["exchange_ms"]<=2000:continue
        if by[s] and t<=by[s][-1][0]:continue
        by[s].append((t,b,a,(b+a)/2))
    if set(by)!=set(SYMBOLS):raise ValueError("missing quote coverage")
    return by
def parse_arm(path):
    rows=load(path)
    initial=idx((r for r in rows if r["kind"]=="impulse"),key_initial)
    dispatched=idx((r for r in rows if r["kind"]=="dispatch" and r["phase"]=="initial" and r["status"]=="silent_initial"),key_initial)
    follow=idx((r for r in rows if r["kind"]=="dispatch" and r["phase"]=="followup"),key_follow)
    es=[]
    for k,d in dispatched.items():
        i=initial[k];f=follow.get(k)
        t=d["dispatch_end_ms"];c=None
        if f and f["status"]=="paper_eligible":
            if f["classification"]!="continuing" or f["dispatch_end_ms"]<t:raise ValueError("invalid followup")
            c=f["dispatch_end_ms"]
        es.append(dict(symbol=k[0],exchange_ms=k[1],initial_ms=t,confirm_ms=c,direction=i["direction"],reference_ms=i["reference_ms"],window_seconds=i["window_seconds"],
                       follow_status=f["status"] if f else "missing",confirmed_class=f.get("classification") if f else None))
    counts={s:{"initial":sum(e["symbol"]==s for e in es),"confirmed":sum(e["symbol"]==s and e["confirm_ms"] is not None for e in es),
               "status":dict(collections.Counter(e["follow_status"] for e in es if e["symbol"]==s))} for s in SYMBOLS}
    return sorted(es,key=lambda e:e["initial_ms"]),counts
def episodes(arms):
    groups=collections.defaultdict(list)
    for arm,es in arms.items():
        for e in es:groups[e["symbol"],e["direction"]].append((e["reference_ms"],e["exchange_ms"],arm,e))
    # Interval clustering uses observed reference-to-trigger windows, no
    # proximity tolerance. Descriptive only: not independent observations.
    result=[]
    for (s,d),xs in groups.items():
        clusters=[]
        for start,end,arm,e in sorted(xs,key=lambda z:(z[0],z[1],z[2])):
            if not clusters or start>clusters[-1]["end"]:
                clusters.append({"start":start,"end":end,"events":{}})
            c=clusters[-1];c["end"]=max(c["end"],end)
            c["events"].setdefault(arm,[]).append(e)
        for c in clusters:
            first={k:min(v,key=lambda e:e["exchange_ms"]) for k,v in c["events"].items()}
            rec=dict(symbol=s,direction=d,start_ms=c["start"],end_ms=c["end"],
                     first={k:e["exchange_ms"] for k,e in first.items()},
                     raw_counts={k:len(v) for k,v in c["events"].items()})
            if len(first)==2:rec["lower_lead_ms"]=first["current"]["exchange_ms"]-first["lower"]["exchange_ms"]
            result.append(rec)
    return sorted(result,key=lambda r:r["start_ms"])
def paired(folder,output):
    manifest=load(folder/"manifest.jsonl")
    if not manifest or manifest[0]["kind"]!="start" or manifest[-1]["kind"]!="end":raise ValueError("study incomplete")
    end=manifest[-1];coverage=end["coverage"]
    same=all(x["current_book"]==x["lower_book"] and x["current_trade"]==x["lower_trade"] for x in coverage.values()) and set(coverage)==set(SYMBOLS)
    if not same:raise ValueError("different feed coverage")
    quotes=quote_samples(folder/"quotes.jsonl")
    arms={};result={"manifest":manifest,"same_coverage":same,"quotes":{s:len(a) for s,a in quotes.items()},"arms":{}}
    for arm in ("current","lower"):
        es,c=parse_arm(folder/(arm+".jsonl"));arms[arm]=es
        result["arms"][arm]=dict(counts=c,events=es,immediate=simulate(quotes,es,False),confirmed=simulate(quotes,es,True))
    eps=episodes(arms);result["episodes"]=eps
    lead=[e["lower_lead_ms"] for e in eps if "lower_lead_ms" in e]
    result["episode_summary"]=dict(matched=len(lead),current_only=sum(set(e["first"])=={"current"} for e in eps),
                         lower_only=sum(set(e["first"])=={"lower"} for e in eps),
                         median_lower_lead_ms=statistics.median(lead) if lead else None,
                         lower_earlier=sum(t>0 for t in lead),current_earlier=sum(t<0 for t in lead),same=sum(t==0 for t in lead))
    p.dump(output,result)
    print("COVERAGE",json.dumps(result["quotes"]),json.dumps(end["stats"]))
    print("EPISODES",json.dumps(result["episode_summary"]))
    for arm,r in result["arms"].items():
        print(arm,json.dumps(r["counts"],separators=(",",":")))
        print(arm,"immediate",json.dumps(compact(r["immediate"]),separators=(",",":")))
        print(arm,"confirmed",json.dumps(compact(r["confirmed"]),separators=(",",":")))
def trend(path,output,evaluation):
    rows=load(path)
    if not rows or rows[-1]["kind"]!="end":raise ValueError("trend study incomplete")
    initial=idx((r for r in rows if r["kind"]=="trend_initial"),key_initial)
    follow=idx((r for r in rows if r["kind"]=="trend_followup"),key_follow)
    es=[]
    for k,i in initial.items():
        f=follow.get(k);t=i["detected_ms"]
        c=f["at_ms"] if f and f["classification"]=="continuing" else None
        if c is not None and c<t:raise ValueError("noncausal followup")
        es.append(dict(symbol=k[0],exchange_ms=k[1],accepted_ms=t,direction=i["direction"],window_seconds=i["window_seconds"],
                       followup_classification=f["classification"] if f else None,followup_accepted_ms=c))
    p.CACHE=Path("trend-outcome-candles.jsonl")
    cache={(s,b[0]):b for s,b in p.read_jsonl(p.CACHE)}
    f=lambda s,a,b:p.fetch(s,a,b,cache)
    models={k:p.evaluate(es,k,evaluation,f) for k in ("initial","confirmed_only")}
    priority={s:dict(initial=sum(e["symbol"]==s for e in es),confirmed=sum(e["symbol"]==s and e["followup_accepted_ms"] is not None for e in es)) for s in SYMBOLS}
    result=dict(manifest=rows[-1],events=es,priority=priority,models=models,evaluation_ms=evaluation)
    p.dump(output,result)
    print("trend priority",json.dumps(priority))
    for k,v in models.items():print(k,json.dumps(compact(v),separators=(",",":")))
def test():
    es={"current":[dict(symbol="BTC-USDT",direction="UP",reference_ms=1000,exchange_ms=5000)],"lower":[dict(symbol="BTC-USDT",direction="UP",reference_ms=500,exchange_ms=2500)]}
    x=episodes(es);assert len(x)==1 and x[0]["lower_lead_ms"]==2500
    es["lower"].append(dict(symbol="BTC-USDT",direction="DOWN",reference_ms=500,exchange_ms=2000))
    assert len(episodes(es))==2
    print("PASS: episode matching with overlapping intervals and separate directions")
if __name__=="__main__":
    a=argparse.ArgumentParser();a.add_argument("--self-test",action="store_true");a.add_argument("--paired",type=Path);a.add_argument("--trend",type=Path);a.add_argument("--output",type=Path);a.add_argument("--evaluation-ms",type=int)
    x=a.parse_args()
    if x.self_test:test()
    if x.paired or x.trend:
        if os.geteuid()==0 or not x.output:raise SystemExit("nonroot, explicit output required")
        os.umask(0o077)
        if x.paired:paired(x.paired,x.output)
        if x.trend:
            if not x.evaluation_ms or x.evaluation_ms>p.now_ms():raise ValueError("explicit past cutoff")
            trend(x.trend,x.output,x.evaluation_ms)
