#!/usr/bin/env python3
"""Paper-only context-aligned early impulse. No alerts, account access or orders.
Retrospective diagnostic; fixed rule for subsequent prospective collection.
"""
import argparse,collections,json,os
from pathlib import Path
import paper500 as p
import paper500_filtered as filtered
from paper500_context_study import bar_context,classification,RULE

def accepts(e):
    return (e.get("trade_confirmed") is True and e.get("book_conflict") is False
            and e.get("extended") is False and e.get("volume_multiple") is not None
            and e["volume_multiple"]>=1.8 and e.get("directional_flow_pct") is not None
            and e["directional_flow_pct"]>=55 and e.get("book_signed_imbalance") is not None
            and e["book_signed_imbalance"]>=0 and e.get("book_spread_bps") is not None
            and 0<=e["book_spread_bps"]<=8)
def run(x):
    rows=filtered.source_rows(x.source);events=filtered.join(rows,x.start_ms,x.end_ms)
    shadow,actual=filtered.cohorts(events,x.end_ms)
    src={(r["symbol"],r["exchange_ms"]):r for r in rows if r.get("kind")=="impulse"}
    context_file=Path("context-5-15-60-candles.jsonl")
    cache={(s,t):c for s,t,c in p.read_jsonl(context_file)}
    p.CACHE=Path("aligned-initial-outcome-candles.jsonl")
    outcome_cache={(s,b[0]):b for s,b in p.read_jsonl(p.CACHE)}
    f=lambda s,a,b:p.fetch(s,a,b,outcome_cache)
    tested=[];eligible=[];unknown=0
    for e in shadow:
        i=src[(e["symbol"],e["exchange_ms"])]
        if not accepts(i):continue
        try:c=bar_context(e["symbol"],e["accepted_ms"],cache,context_file)
        except Exception:c=None
        k=classification(e["symbol"],e["direction"],c)
        tested.append(dict(e,context=c,context_class=k))
        if k=="aligned":eligible.append(tested[-1])
    models={}
    for name,val in (("current_confirmed",actual),("all_initial",shadow),("aligned_early",eligible)):
        models[name]=p.evaluate(val,"initial",x.evaluation_ms,f)
    out=dict(source_start_ms=x.start_ms,source_end_ms=x.end_ms,evaluation_ms=x.evaluation_ms,rule=RULE,initial_gate="trade_confirmed, 1.8x volume, >=55% flow, nonnegative book imbalance, spread <=8bps, not extended/conflict",
             counts=dict(collections.Counter(e["context_class"] for e in tested)),tested=tested,eligible=eligible,models=models)
    p.dump(x.output,out)
    print("counts",json.dumps(out["counts"]))
    for label,r in models.items():print(label,json.dumps({k:v for k,v in r.items() if k!="records"},separators=(",",":")))
    for e in tested:
        if e["symbol"]==x.inspect:print("inspect",json.dumps(e,separators=(",",":")))
def test():
    e=dict(trade_confirmed=True,book_conflict=False,extended=False,volume_multiple=2.49,directional_flow_pct=100,book_signed_imbalance=.3142,book_spread_bps=.622)
    assert accepts(e) and not accepts(dict(e,trade_confirmed=False)) and not accepts(dict(e,book_signed_imbalance=-.0001))
    print("PASS: fixed aligned early gate, reject missing/conflict")
if __name__=="__main__":
    a=argparse.ArgumentParser();a.add_argument("--self-test",action="store_true");a.add_argument("--source",type=Path,default=Path("../impulse-events.jsonl"));a.add_argument("--start-ms",type=int);a.add_argument("--end-ms",type=int);a.add_argument("--evaluation-ms",type=int);a.add_argument("--output",type=Path);a.add_argument("--inspect",default="TAO-USDT");x=a.parse_args()
    if x.self_test:test()
    if x.end_ms:
        if os.geteuid()==0 or not x.start_ms<x.end_ms<=x.evaluation_ms<=p.now_ms():raise SystemExit("nonroot, explicit frozen cutoff")
        os.umask(0o077);run(x)
