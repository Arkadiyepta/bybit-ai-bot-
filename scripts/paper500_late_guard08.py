#!/usr/bin/env python3
"""Paper-only comparison of current 1.14% late guard vs pre-registered 0.8%.
No network except existing public candle fetcher; no alerts, credentials or orders.
"""
import argparse, json, math, os, collections
from pathlib import Path
LIMIT=0.008
OLD_LIMIT=0.0114

def cumulative(f):
    a,b=f.get("initial_change_pct"),f.get("change_since_signal_pct")
    if type(a) not in (int,float) or type(b) not in (int,float) or not all(math.isfinite(x) for x in (a,b)):
        return None
    if a<=-100 or b<=-100:return None
    return abs((1+a/100)*(1+b/100)-1)

def select(rows,start,end):
    import paper500_filtered as filtered
    from paper500_server_runner import index_unique
    es=filtered.join(rows,start,end)
    es=[e for e in es if e.get("confirmed_api_ms") is not None and start<=e["confirmed_api_ms"]<end]
    keys={(e["symbol"],e["exchange_ms"]) for e in es}
    fs=index_unique((x for x in rows if x.get("kind")=="followup" and (x.get("symbol"),x.get("initial_exchange_ms")) in keys),
        lambda x:(x["symbol"],x["initial_exchange_ms"]),"followup")
    baseline=[]; tighter=[];counts=collections.Counter()
    for e in es:
        fm=e["confirmed_api_ms"];f=fs.get((e["symbol"],e["exchange_ms"]))
        v=cumulative(f or {})
        if not f or f.get("classification")!="continuing" or f.get("direction")!=e["direction"] or not isinstance(f.get("detected_ms"),int) or not e["silent_ms"]<=f["detected_ms"]<=fm or v is None:
            counts["unresolved"]+=1; continue
        if v>=OLD_LIMIT:
            counts["unexpected_current_guard"]+=1;continue
        row=dict(e,accepted_ms=fm,cumulative_pct=v*100)
        baseline.append(row)
        if v<LIMIT:tighter.append(row);counts["retained"]+=1
        else:counts["excluded_early_guard"]+=1
    return baseline,tighter,dict(counts),len(es)

def run(x):
    import paper500 as p
    import paper500_filtered as filtered
    if os.geteuid()==0 or not x.start_ms<x.end_ms<=x.evaluation_ms<=p.now_ms():raise SystemExit("nonroot, explicit frozen cutoff")
    if x.output.exists():raise SystemExit("output exists")
    os.umask(0o077)
    rows=filtered.source_rows(x.source)
    base,tight,counts,total=select(rows,x.start_ms,x.end_ms)
    p.CACHE=Path("late-guard-08-candles.jsonl")
    c={(s,b[0]):b for s,b in p.read_jsonl(p.CACHE)}
    f=lambda s,a,b:p.fetch(s,a,b,c)
    models={n:p.evaluate(es,"initial",x.evaluation_ms,f) for n,es in (("current_matched",base),("limit_08",tight))}
    out=dict(rule="only actual confirmed alerts; reject compounded abs move at >=0.8%; compare exact previously accepted set; unmatched excluded from both",
        source_start_ms=x.start_ms,source_end_ms=x.end_ms,evaluation_ms=x.evaluation_ms,source_total=total,counts=counts,baseline=base,models=models)
    p.dump(x.output,out)
    print("counts",counts,"total",total)
    for name,m in models.items():print(name,json.dumps({k:v for k,v in m.items() if k!="records"},separators=(",",":")))

def test():
    assert LIMIT==.008 and OLD_LIMIT==.0114
    x=cumulative(dict(initial_change_pct=-.5057,change_since_signal_pct=-.6054))
    assert LIMIT<x<OLD_LIMIT
    assert cumulative(dict(initial_change_pct=.4,change_since_signal_pct=.2))<LIMIT
    assert cumulative(dict(initial_change_pct=.8,change_since_signal_pct=.01))>=LIMIT
    assert cumulative(dict(initial_change_pct=-.4,change_since_signal_pct=-.5))>=LIMIT
    assert cumulative({}) is None and cumulative(dict(initial_change_pct=1,change_since_signal_pct=float("nan"))) is None
    print("PASS compounded guard, both directions, missing values and STRK regression")

if __name__=="__main__":
    a=argparse.ArgumentParser();a.add_argument("--self-test",action="store_true");a.add_argument("--source",type=Path,default=Path("../impulse-events.jsonl"));a.add_argument("--start-ms",type=int);a.add_argument("--end-ms",type=int);a.add_argument("--evaluation-ms",type=int);a.add_argument("--output",type=Path);x=a.parse_args()
    if x.self_test:test()
    if x.end_ms:
        if x.start_ms is None or x.evaluation_ms is None or x.output is None:a.error("explicit cutoffs/output required")
        run(x)
