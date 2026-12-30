#!/usr/bin/env python3
"""Fixed paper-only reversal study. Does not send alerts or place orders."""
import argparse, collections, json, math, os
from pathlib import Path

RULE = dict(version="reversal_v1", confirmed_book="reversing_book",
    max_original_trade_flow_pct=40, min_turnover_ratio=.60,
    max_original_signed_book=-.10,max_book_spread_bps=8,
    min_book_retrace_pct=.10,min_cross_pct=.10,
    max_followup_latency_ms=34000, decision="local followup dispatch end",
    crossing="both trades and book at least 0.10% against original from first price",
    pullback="both trades and book still at or beyond first price in original direction",
    note="independent paper arms, one combined arm with a shared $500 portfolio; no real orders")

def numeric(e, key):
    x=e.get(key)
    return float(x) if type(x) in (float,int) and math.isfinite(x) else None

def classify(e):
    if e.get("direction") not in ("UP","DOWN"): return "missing"
    if e.get("classification")!="reversing_book" or e.get("book_classification")!="reversing":
        return "not_reversing"
    if e.get("trade_classification") not in ("weakening","continuing"): return "missing"
    keys=("directional_flow_pct","volume_vs_signal","book_signed_imbalance","book_spread_bps",
          "book_retrace_pct","change_since_signal_pct","book_change_pct")
    values=[numeric(e,k) for k in keys]
    if any(v is None for v in values):return "missing"
    flow,volume,imbalance,spread,retrace,trade,book=values
    if not (0<=flow<=40 and volume>=.60 and -1<=imbalance<=-.10 and
            0<=spread<=8 and retrace>=.10):return "gate_reject"
    sign=1 if e["direction"]=="UP" else -1
    t,b=trade*sign,book*sign
    if t<=-.10 and b<=-.10:return "crossed"
    if t>=0 and b>=0:return "pullback"
    return "ambiguous"

def join_followups(rows, start, end):
    import paper500_filtered as filtered
    from paper500_server_runner import index_unique
    es=filtered.join(rows,start,end)
    keys={(e["symbol"],e["exchange_ms"]) for e in es}
    fs=index_unique((x for x in rows if x.get("kind")=="followup" and
       (x.get("symbol"),x.get("initial_exchange_ms")) in keys),
       lambda x:(x["symbol"],x["initial_exchange_ms"]),"followup measurement")
    baseline=[];tested=[];rejected=collections.Counter()
    for e in es:
        fm=e.get("followup_ms")
        if fm is None or not start<=fm<end:
            rejected["outside_or_pending"]+=1;continue
        if e["confirmed_api_ms"] is not None:
            baseline.append(dict(e,accepted_ms=fm))
        f=fs.get((e["symbol"],e["exchange_ms"]))
        if not f or f.get("direction")!=e["direction"] or f.get("classification")!=e["classification"]:
            rejected["missing_or_mismatched"]+=1;continue
        dm=f.get("detected_ms")
        if not isinstance(dm,int) or not e["silent_ms"]<=dm<=fm or not 0<=fm-e["silent_ms"]<=34000:
            rejected["stale_or_noncausal"]+=1;continue
        kind=classify(f)
        if e["followup_status"]!="suppressed_unconfirmed" or kind not in ("crossed","pullback"):
            rejected[kind]+=1;continue
        tested.append(dict(symbol=e["symbol"],exchange_ms=e["exchange_ms"],
            direction="DOWN" if e["direction"]=="UP" else "UP",original_direction=e["direction"],
            accepted_ms=fm,reversal_class=kind,book_change_pct=f["book_change_pct"],
            trade_change_pct=f["change_since_signal_pct"],book_retrace_pct=f["book_retrace_pct"]))
    return baseline,tested,dict(rejected),len(es)

def run(x):
    import paper500 as p
    import paper500_filtered as filtered
    if os.geteuid()==0 or not x.start_ms<x.end_ms<=x.evaluation_ms<=p.now_ms():
        raise SystemExit("nonroot, explicit frozen cutoff")
    os.umask(0o077)
    rows=filtered.source_rows(x.source)
    baseline,tested,rejected,n=join_followups(rows,x.start_ms,x.end_ms)
    if x.output.exists():raise SystemExit("output exists; use a different file")
    p.CACHE=Path("reversal-v1-outcome-candles.jsonl")
    cache={(s,b[0]):b for s,b in p.read_jsonl(p.CACHE)}
    f=lambda s,a,b:p.fetch(s,a,b,cache)
    models={}
    crossed=[e for e in tested if e["reversal_class"]=="crossed"]
    pullback=[e for e in tested if e["reversal_class"]=="pullback"]
    combined=sorted(baseline+tested,key=lambda e:(e["accepted_ms"],e["symbol"],e["exchange_ms"]))
    for label,es in (("current_confirmed",baseline),("crossed",crossed),("pullback",pullback),
                     ("reversal_combined",tested),("current_plus_reversal",combined)):
        models[label]=p.evaluate(es,"initial",x.evaluation_ms,f)
    out=dict(rule=RULE,source_start_ms=x.start_ms,source_end_ms=x.end_ms,
        evaluation_ms=x.evaluation_ms,source_candidates=n,excluded=rejected,
        counts=dict(collections.Counter(e["reversal_class"] for e in tested)),eligible=tested,models=models)
    p.dump(x.output,out)
    print("counts",json.dumps(out["counts"]), "excluded",json.dumps(rejected), "total",n)
    for label,r in models.items():
        print(label,json.dumps({k:v for k,v in r.items() if k!="records"},separators=(",",":")))

def test():
    e=dict(direction="UP",classification="reversing_book",book_classification="reversing",
      trade_classification="weakening",directional_flow_pct=30,volume_vs_signal=.8,
      book_signed_imbalance=-.2,book_spread_bps=3,book_retrace_pct=.2,
      change_since_signal_pct=-.15,book_change_pct=-.14)
    assert classify(e)=="crossed"
    assert classify(dict(e,direction="DOWN",change_since_signal_pct=.15,book_change_pct=.14))=="crossed"
    assert classify(dict(e,change_since_signal_pct=.15,book_change_pct=.14))=="pullback"
    assert classify(dict(e,change_since_signal_pct=.15))=="ambiguous"
    assert classify(dict(e,change_since_signal_pct=-.05))=="ambiguous"
    assert classify(dict(e,trade_classification="insufficient"))=="missing"
    assert classify(dict(e,book_signed_imbalance=0))=="gate_reject"
    assert classify(dict(e,book_spread_bps=9))=="gate_reject"
    assert classify(dict(e,directional_flow_pct=float("nan")))=="missing"
    assert classify(dict(e,classification="weakening_book"))=="not_reversing"
    print("PASS reversal gate: both directions, crossing, pullback, ambiguous, stale/missing and contradictory data")

if __name__=="__main__":
    a=argparse.ArgumentParser()
    a.add_argument("--self-test",action="store_true")
    a.add_argument("--source",type=Path,default=Path("../impulse-events.jsonl"))
    a.add_argument("--start-ms",type=int)
    a.add_argument("--end-ms",type=int)
    a.add_argument("--evaluation-ms",type=int)
    a.add_argument("--output",type=Path)
    x=a.parse_args()
    if x.self_test:test()
    if x.end_ms:
        if x.start_ms is None or x.evaluation_ms is None or x.output is None: a.error("cutoffs and output required")
        run(x)
