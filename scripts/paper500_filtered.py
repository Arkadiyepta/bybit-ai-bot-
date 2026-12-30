#!/usr/bin/env python3
"""Separate prospective paper-only cohort for confirmed-only notifications.
Reads a private scanner journal; no exchange credentials, trades, Telegram
calls or active scanner changes. Initial silence is NOT message acceptance.
"""
import argparse,collections,json,os,statistics
from pathlib import Path
import paper500 as p
from paper500_server_runner import index_unique,jl
BASE=Path(__file__).parent
MAN=BASE/'filtered-manifest.json'
EVENTS=BASE/'filtered-events.jsonl'
COVER=BASE/'filtered-coverage.json'
OUT=BASE/'filtered-latest-summary.json'
SOURCE=Path('/var/lib/qub-scanner/impulse-events.jsonl')
PRIORITY={'BTC-USDT','ETH-USDT','ZEC-USDT','SOL-USDT'}

def source_rows(path):
    raw=Path(path).read_bytes().split(b'\n')
    if raw[-1]:raw.pop()
    return [json.loads(l) for l in raw if l.strip()]

def join(rows,start,end):
    initial=index_unique((x for x in rows if x.get('kind')=='dispatch' and x.get('phase')=='initial'
        and start<=x.get('dispatch_end_ms',0)<end and x.get('status')=='silent_initial'),
        lambda x:(x['symbol'],x['exchange_ms']),'silent initial')
    primary=index_unique((x for x in rows if x.get('kind')=='impulse' and (x.get('symbol'),x.get('exchange_ms')) in initial),
        lambda x:(x['symbol'],x['exchange_ms']),'primary')
    follow=index_unique((x for x in rows if x.get('kind')=='dispatch' and x.get('phase')=='followup' and
        (x.get('symbol'),x.get('initial_exchange_ms')) in initial),
        lambda x:(x['symbol'],x['initial_exchange_ms']),'followup')
    events=[]
    for k,i in sorted(initial.items(),key=lambda z:(z[1]['dispatch_end_ms'],z[0])):
        q=primary[k]; f=follow.get(k,{})
        cls=f.get('classification');status=f.get('status');fm=f.get('dispatch_end_ms')
        if status=='telegram_accepted' and (cls!='continuing' or fm is None):
            raise ValueError('unexpected unconfirmed notification '+str(k))
        if fm is not None and fm<i['dispatch_end_ms']:raise ValueError('noncausal followup '+str(k))
        events.append(dict(symbol=k[0],exchange_ms=k[1],direction=q['direction'],window_seconds=q['window_seconds'],
            silent_ms=i['dispatch_end_ms'],classification=cls,followup_status=status,followup_ms=fm,
            confirmed_api_ms=fm if status=='telegram_accepted' and cls=='continuing' else None))
    # Any post-change actual primary Telegram push is an invariant violation.
    stray=[x for x in rows if x.get('kind')=='dispatch' and x.get('phase')=='initial' and
        x.get('status')=='telegram_accepted' and start<=x.get('dispatch_end_ms',0)<end]
    if stray:raise ValueError('unexpected primary notification after scope start')
    return events

def preserve(events,old,coverage):
    previous_end=coverage['end_ms']
    a={(e['symbol'],e['exchange_ms']):e for e in old if e['silent_ms']<previous_end}
    b={(e['symbol'],e['exchange_ms']):e for e in events if e['silent_ms']<previous_end}
    if set(a)!=set(b) or len(a)!=coverage['events']:raise ValueError('prior source coverage missing')
    for k,e in a.items():
        for field in ('silent_ms','direction','window_seconds','classification','followup_status','followup_ms','confirmed_api_ms'):
            if e[field] is not None and e[field]!=b[k][field]:raise ValueError('prior source changed '+str(k))

def cohorts(es,cutoff):
    shadow=[dict(e,accepted_ms=e['silent_ms']) for e in es]
    actual=[dict(e,accepted_ms=e['confirmed_api_ms']) for e in es
            if e['confirmed_api_ms'] is not None and e['confirmed_api_ms']<=cutoff]
    return shadow,actual

def calculate(es,cutoff,fetcher):
    shadow,actual=cohorts(es,cutoff)
    models=[]
    for name,e in [('shadow_initial_not_sent',shadow),('confirmed_api_accepted',actual)]:
        obj=p.evaluate(e,'initial',cutoff,fetcher);obj['model']=name;obj['source_candidates']=len(es)
        models.append(obj)
    priority={}
    for s in sorted(PRIORITY):
        e=[x for x in es if x['symbol']==s]
        priority[s]={'initial':len(e),'accepted':sum(x['confirmed_api_ms'] is not None and x['confirmed_api_ms']<=cutoff for x in e),
                    'classifications':dict(collections.Counter(x['classification'] or 'missing' for x in e))}
    actual_ms=[e['confirmed_api_ms']-e['exchange_ms'] for e in actual]
    result=dict(source_candidates=len(es),actual_accepted=len(actual),followup_status=dict(collections.Counter(e['followup_status'] or 'missing' for e in es)),
        classification=dict(collections.Counter(e['classification'] or 'missing' for e in es)),priority=priority,
        trigger_to_api_ms=dict(min=min(actual_ms),median=statistics.median(actual_ms),max=max(actual_ms)) if actual_ms else None,
        models=models)
    for m in models:
        rec=m['records'];closed=[e for e in rec if e['status']!='OPEN'];opened=[e for e in rec if e['status']=='OPEN']
        assert len(closed)==m['closed'] and len(opened)==m['open']
        assert abs(sum(e['net_usd'] for e in closed)-m['net_usd'])<.01
    return result

def run(start,end,evaluation=None,path=SOURCE):
    if os.geteuid()==0:raise SystemExit('Refuse root')
    cutoff=p.now_ms() if evaluation is None else evaluation
    if not start<end<=cutoff<=p.now_ms():raise ValueError('invalid cutoff')
    if MAN.exists():
        manifest=json.loads(MAN.read_text())
        if manifest['start_ms']!=start:raise ValueError('immutable start mismatch')
    else:
        manifest=dict(version='filtered_v1',start_ms=start,initial_balance=p.BALANCE,margin=p.MARGIN,leverage=10,
            notional=p.NOTIONAL,max_open=p.MAX_OPEN,target_net=p.TARGET,stop_net=p.STOP,cost_roundtrip=p.COST,
            max_hold_minutes=p.HOLD,entry='next full one-minute open strictly after silent local processing for shadow or actual Telegram API acceptance for confirmed',
            note='Two independent simulated $500 balances; no real orders, no phone receipt or executable fill assertion')
        p.dump(MAN,manifest)
    rows=source_rows(path);events=join(rows,start,end)
    if COVER.exists():
        old=json.loads(COVER.read_text())
        if old['end_ms']>end:raise ValueError('cutoff cannot go backwards')
        preserve(events,p.read_jsonl(EVENTS),old)
    jl(EVENTS,events);p.dump(COVER,dict(start_ms=start,end_ms=end,events=len(events)))
    p.CACHE=BASE/'filtered-candles.jsonl'
    cache={(s,a[0]):a for s,a in p.read_jsonl(p.CACHE)}
    result=calculate(events,cutoff,lambda s,a,b:p.fetch(s,a,b,cache))
    result.update(manifest=manifest,source_end_ms=end,evaluation_ms=cutoff)
    p.dump(BASE/f'filtered-cutoff-{end}.json',result);p.dump(OUT,result)
    compact=dict(result,models=[{k:v for k,v in m.items() if k!='records'} for m in result['models']])
    print(json.dumps(compact,ensure_ascii=False));print('COMPLETE FILTERED',end)

def test():
    e=dict(kind='impulse',symbol='BTC-USDT',exchange_ms=100,direction='UP',window_seconds=15)
    a=dict(kind='dispatch',phase='initial',status='silent_initial',symbol='BTC-USDT',exchange_ms=100,dispatch_end_ms=200)
    f=dict(kind='dispatch',phase='followup',status='telegram_accepted',symbol='BTC-USDT',initial_exchange_ms=100,classification='continuing',dispatch_end_ms=30200)
    b=dict(e,symbol='ETH-USDT');c=dict(a,symbol='ETH-USDT');g=dict(f,symbol='ETH-USDT',status='suppressed_unconfirmed',classification='weakening')
    result=join([e,a,f,b,c,g,e,a],0,40000)
    assert len(result)==2 and len(cohorts(result,40000)[1])==1
    assert len(cohorts(result,1000)[1])==0
    assert {x['symbol']:x['confirmed_api_ms'] for x in result}=={'BTC-USDT':30200,'ETH-USDT':None}
    def bars(s,a,b):return [[t,100,102,100,101] for t in range(a,b,p.MIN)]
    r=calculate(result,200000,bars);assert r['source_candidates']==2 and r['actual_accepted']==1
    assert r['models'][0]['net_usd']==20 and r['models'][1]['net_usd']==10
    preserve(result,result,{'end_ms':40000,'events':2})
    try:preserve(result[:1],result,{'end_ms':40000,'events':2})
    except ValueError:pass
    else:raise AssertionError('history loss not caught')
    try:join([e,a,dict(f,classification='weakening')],0,40000)
    except ValueError:pass
    else:raise AssertionError('unexpected notification not caught')
    print('PASS: silent initial vs actual full confirmation, suppression, cutoff, replay dedup, coverage and simulated P&L')

if __name__=='__main__':
    a=argparse.ArgumentParser()
    a.add_argument('--self-test',action='store_true');a.add_argument('--start-ms',type=int);a.add_argument('--end-ms',type=int)
    a.add_argument('--evaluation-ms',type=int);a.add_argument('--source',type=Path,default=SOURCE);x=a.parse_args()
    if x.self_test:test()
    if x.end_ms is not None:run(x.start_ms,x.end_ms,x.evaluation_ms,x.source)
