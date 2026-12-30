#!/usr/bin/env python3
"""Paper-only 5/15/60-minute context study of already dispatched impulses.
Reads private journals; fetches only public closed BingX 1m bars. No live changes.
Diagnostic retrospectively, not evidence that these exact thresholds generalize.
"""
import argparse,collections,json,math,os,urllib.parse,urllib.request
from pathlib import Path
import paper500 as p
import paper500_filtered as filtered

MIN=60000
RULE={"major_scale":.5,"other_scale":1,"15m_pct":.3,"60m_pct":.6}
MAJORS={"BTC-USDT","ETH-USDT"}
def bar_context(symbol,at,cache,cache_path,fetch=True):
    end=at//MIN*MIN;start=end-61*MIN
    needed=list(range(start,end,MIN))
    if any((symbol,t) not in cache for t in needed) and fetch:
        params=urllib.parse.urlencode(dict(symbol=symbol,interval="1m",startTime=start,endTime=end-1,limit=80))
        url="https://open-api.bingx.com/openApi/swap/v3/quote/klines?"+params
        with urllib.request.urlopen(url,timeout=12) as res:r=json.load(res)
        if r.get("code")!=0:raise ValueError("public candles not available")
        for b in r["data"]:
            t=int(b["time"]);c=float(b["close"])
            if t not in needed or not math.isfinite(c) or c<=0:continue
            if (symbol,t) not in cache:
                cache[symbol,t]=c
                with cache_path.open("a") as f:f.write(json.dumps([symbol,t,c])+"\n")
    if any((symbol,t) not in cache for t in needed):return None
    last=cache[symbol,end-MIN]
    return {str(w):round(100*(last/cache[symbol,end-(w+1)*MIN]-1),6) for w in (5,15,60)}
def classification(symbol,direction,ctx):
    if ctx is None:return "unknown"
    sign=1 if direction=="UP" else -1
    scale=RULE["major_scale"] if symbol in MAJORS else RULE["other_scale"]
    a=sign*ctx["15"];b=sign*ctx["60"]
    if a<=-RULE["15m_pct"]*scale and b<=-RULE["60m_pct"]*scale:return "countertrend"
    if a>=RULE["15m_pct"]*scale and b>=RULE["60m_pct"]*scale:return "aligned"
    return "mixed"
def old_events(path,end):
    return [dict(e,accepted_ms=e["followup_accepted_ms"]) for e in p.read_jsonl(path)
            if e.get("followup_classification")=="continuing" and e.get("followup_accepted_ms") is not None
            and e["followup_accepted_ms"]<end]
def new_events(path,start,end):
    e=filtered.join(filtered.source_rows(path),start,end)
    _,actual=filtered.cohorts(e,end)
    return actual
def run(x):
    cachefile=Path("context-5-15-60-candles.jsonl")
    cache={(s,t):c for s,t,c in p.read_jsonl(cachefile)}
    p.CACHE=Path("context-outcome-candles.jsonl")
    outcomes={(s,b[0]):b for s,b in p.read_jsonl(p.CACHE)}
    f=lambda s,a,b:p.fetch(s,a,b,outcomes)
    cohorts={"historical_confirmed":old_events(x.old_events,x.start_ms),"recent_confirmed":new_events(x.source,x.start_ms,x.end_ms)}
    result={"rule":RULE,"end_ms":x.end_ms,"evaluation_ms":x.evaluation_ms,"cohorts":{}}
    for name,events in cohorts.items():
        labeled=[]
        for e in events:
            try:ctx=bar_context(e["symbol"],e["accepted_ms"],cache,cachefile)
            except Exception:ctx=None
            k=classification(e["symbol"],e["direction"],ctx)
            labeled.append(dict(e,context=ctx,context_class=k))
        models={}
        for label,es in (("all",labeled),("omit_countertrend",[e for e in labeled if e["context_class"] in ("aligned","mixed")]),
                         ("only_aligned",[e for e in labeled if e["context_class"]=="aligned"])):
            models[label]=p.evaluate(es,"initial",x.evaluation_ms,f)
        result["cohorts"][name]={"counts":dict(collections.Counter(e["context_class"] for e in labeled)),"events":labeled,"models":models}
    p.dump(x.output,result)
    for name,r in result["cohorts"].items():
        compact={k:{i:v[i] for i in ("eligible","closed","open","status_counts","net_usd","blocked_on_data")} for k,v in r["models"].items()}
        print(name,json.dumps(r["counts"]),json.dumps(compact,separators=(",",":")),flush=True)
        for e in r["events"]:
            if e["symbol"]==x.inspect:print("inspect",json.dumps(e,separators=(",",":")),flush=True)
def test():
    assert classification("TAO-USDT","UP",{"5":1,"15":-1,"60":-5})=="countertrend"
    assert classification("TAO-USDT","DOWN",{"5":1,"15":-1,"60":-5})=="aligned"
    assert classification("TAO-USDT","UP",{"5":1,"15":1,"60":-5})=="mixed"
    assert classification("BTC-USDT","UP",None)=="unknown"
    end=61*MIN; cache={("BTC-USDT",t):100+t/MIN for t in range(0,end,MIN)}
    r=bar_context("BTC-USDT",end+10,cache,Path("unused"),False)
    assert r and r["60"]==60 and r["15"]>0
    assert bar_context("BTC-USDT",end+MIN,cache,Path("unused"),False) is None
    print("PASS: direction, closed bar cutoff, missing data and regime labels")
if __name__=="__main__":
    a=argparse.ArgumentParser();a.add_argument("--self-test",action="store_true")
    a.add_argument("--old-events",type=Path,default=Path("paper500-events.jsonl"));a.add_argument("--source",type=Path,default=Path("../impulse-events.jsonl"))
    a.add_argument("--start-ms",type=int);a.add_argument("--end-ms",type=int);a.add_argument("--evaluation-ms",type=int)
    a.add_argument("--output",type=Path);a.add_argument("--inspect",default="TAO-USDT")
    x=a.parse_args()
    if x.self_test:test()
    if x.end_ms:
        if os.geteuid()==0 or not x.start_ms<x.end_ms<=x.evaluation_ms<=p.now_ms():raise SystemExit("nonroot, explicit frozen cutoff")
        os.umask(0o077);run(x)
