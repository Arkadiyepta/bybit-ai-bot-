#!/usr/bin/env python3
"""Paper-only experiment for unusually strong *initial* evidence.
No live push, trading, keys, or changing the scanner. Historical replay is
diagnostic; a separately registered prospective cohort uses only new events.
"""
import argparse,json,os,collections,math
from pathlib import Path
import paper500 as p
import paper500_filtered as filtered
import paper500_server_runner as runner
BASE=Path(__file__).parent
MAN=BASE/'strong-initial-manifest.json'
RULE=dict(min_volume_multiple=5.0,min_directional_flow_pct=70.0,min_book_signed_imbalance=0.0,
          min_book_short_move_pct=.02,require_primary_trade_confirmation=True,
          require_no_book_conflict=True,require_not_extended=True,max_book_spread_bps=8.0)
def num(x,default=float('-inf')):
    if isinstance(x,(int,float)) and math.isfinite(x):return x
    return default
def accepts(e):
    return (e.get('trade_confirmed') is True and e.get('book_conflict') is False and e.get('extended') is False
        and num(e.get('volume_multiple'))>=RULE['min_volume_multiple']
        and num(e.get('directional_flow_pct'))>=RULE['min_directional_flow_pct']
        and num(e.get('book_signed_imbalance'))>=RULE['min_book_signed_imbalance']
        and num(e.get('book_short_move_pct'))>=RULE['min_book_short_move_pct']
        and 0<=num(e.get('book_spread_bps'))<=RULE['max_book_spread_bps'])
def calculate(rows,start,end,cutoff,mode):
    if mode=='historical':
        events,_=runner.join(rows,start,end)
        actual=[e for e in events if e.get('followup_classification')=='continuing' and e.get('followup_accepted_ms')<=cutoff]
        actual=[dict(e,accepted_ms=e['followup_accepted_ms']) for e in actual]
    else:
        events=filtered.join(rows,start,end)
        events,actual=filtered.cohorts(events,cutoff)
    keys={(e['symbol'],e['exchange_ms']) for e in events}
    src=runner.index_unique((e for e in rows if e.get('kind')=='impulse' and (e.get('symbol'),e.get('exchange_ms')) in keys),
        lambda e:(e['symbol'],e['exchange_ms']),'source')
    if set(src)!=keys:raise ValueError('missing primary')
    eligible=[e for e in events if accepts(src[e['symbol'],e['exchange_ms']])]
    p.CACHE=BASE/'strong-initial-candles.jsonl'
    cache={(s,b[0]):b for s,b in p.read_jsonl(p.CACHE)}
    f=lambda s,a,b:p.fetch(s,a,b,cache)
    models=[]
    for name,val in [('all_initial',events),('strong_initial',eligible),('confirmed_after_30s',actual)]:
        obj=p.evaluate(val,'initial',cutoff,f);obj['model']=name;obj['source_candidates']=len(events)
        models.append(obj)
    return dict(mode=mode,source_candidates=len(events),strong_count=len(eligible),confirmed_count=len(actual),
        strong_symbols=dict(collections.Counter(e['symbol'] for e in eligible)),
        eligible=[dict(symbol=e['symbol'],exchange_ms=e['exchange_ms'],direction=e['direction'],accepted_ms=e['accepted_ms']) for e in eligible],
        rule=RULE,models=models)
def run(start,end,mode,evaluation=None,path=filtered.SOURCE):
    if os.geteuid()==0:raise SystemExit('nonroot only')
    cutoff=p.now_ms() if evaluation is None else evaluation
    if not start<end<=cutoff<=p.now_ms():raise ValueError('invalid cutoff')
    if mode=='prospective':
        if MAN.exists():
            m=json.loads(MAN.read_text())
            if m['start_ms']!=start or m['rule']!=RULE:raise ValueError('immutable rule mismatch')
        else:p.dump(MAN,dict(start_ms=start,rule=RULE,version='strong_initial_v1',note='Registered prospectively; silent processing timestamps are hypothetical early notifications, NOT sends'))
    result=calculate(filtered.source_rows(path),start,end,cutoff,mode)
    result.update(source_start_ms=start,source_end_ms=end,evaluation_ms=cutoff)
    p.dump(BASE/f'strong-{mode}-{end}.json',result)
    report=dict(result,models=[{k:v for k,v in m.items() if k!='records'} for m in result['models']])
    if len(report['eligible'])>50:report['eligible']=report['eligible'][:50]
    print(json.dumps(report,separators=(',',':')));print('COMPLETE STRONG',mode,end)
def test():
    e=dict(trade_confirmed=True,book_conflict=False,extended=False,volume_multiple=8.0,
           directional_flow_pct=82.0,book_signed_imbalance=.2,book_short_move_pct=.05,book_spread_bps=1.0)
    assert accepts(e)
    for k,v in [('trade_confirmed',False),('volume_multiple',4.99),('directional_flow_pct',69.9),('book_conflict',True),
        ('extended',True),('book_signed_imbalance',-.0001),('book_short_move_pct',.019),('book_spread_bps',8.01)]:
        assert not accepts(dict(e,**{k:v})),k
    assert not accepts({})
    print('PASS: strict actual primary trade and book agreement; missing values rejected')
if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('--self-test',action='store_true');a.add_argument('--start-ms',type=int)
    a.add_argument('--end-ms',type=int);a.add_argument('--mode',choices=['historical','prospective'])
    a.add_argument('--evaluation-ms',type=int);a.add_argument('--source',type=Path,default=filtered.SOURCE);x=a.parse_args()
    if x.self_test:test()
    if x.end_ms is not None:run(x.start_ms,x.end_ms,x.mode,x.evaluation_ms,x.source)
