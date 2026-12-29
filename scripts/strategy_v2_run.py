"""Prospective experiment (up to 168 hours). No backfill, account access, or order placement."""
import argparse, copy, json, time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import hourly, liquidity, market_snapshot as market, strategy_v2 as v, strategy_v2_macro as macro

H,M=v.H,v.M
LEAD=90_000
DURATION=168*H
SYMBOLS=hourly.SYMBOLS


def key(c,t): return f'{c}-{t}'


def empty(target):
    return dict(version=v.VERSION,start=target,end=target+DURATION,calls={},results={})


def validate(state):
    if state['version']!=v.VERSION or not 0<state['end']-state['start']<=DURATION or state['start']%H or state['end']%H:
        raise ValueError('Journal version or window')
    for k,p in state['calls'].items():
        if (p['coin'] not in SYMBOLS or k!=key(p['coin'],p['start']) or p['start']%H
            or not state['start']<=p['start']<state['end'] or p['asOf']!=p['start']-H
            or not p['asOf']<=p['issuedAt']<p['start']-LEAD or p['direction'] not in ('LONG','SHORT','WAIT')):
            raise ValueError('Invalid or late forecast')
    for k,r in state['results'].items():
        p=state['calls'][k]
        if r['verifiedAt']<p['start']+H or r['actual'] not in ('LONG','SHORT','FLAT') or r['hit']!=(p['direction']==r['actual'] if p['direction']!='WAIT' else None):
            raise ValueError('Invalid result')
    return state


def completed(c,t,source=hourly.candles):
    all_rows=source(c,M,t-15*M,t+H)
    h=source(c,H,t,t+H)[t]
    q=source(c,15*M,t,t+H)
    raw=market.fetch(market.BINGX+'/openApi/swap/v3/quote/klines',symbol=c+'-USDT',interval='5m',startTime=t,endTime=t+H-1,limit=12)['data']
    five=hourly.parse(raw,5*M,t+H)
    if set(five)!=set(range(t,t+H,5*M)): raise ValueError('Missing M5')
    for i in range(0,60,5):
        group=[all_rows[u] for u in range(t+i*M,t+(i+5)*M,M)]
        if v.aggregate(group)!={k:five[t+i*M][k] for k in ('open','high','low','close')}: raise ValueError('M5 mismatch')
    rows=[all_rows[u] for u in range(t,t+H,M)]
    prior=[all_rows[u] for u in range(t-15*M,t,M)]
    quarters=[q[u] for u in range(t,t+H,15*M)]
    if not v.aggregate(rows)==v.aggregate(quarters)=={k:h[k] for k in ('open','high','low','close')}:
        raise ValueError('OHLC mismatch')
    return h,rows,prior


def input_for(coin,target):
    begin,end=target-201*H,target-H
    data=hourly.candles(coin,H,begin,end)
    return [data[t] for t in range(begin,end,H)]


def plans(target, snapshot, now):
    def get_inputs(c):
        return market.optional(input_for,c,target),market.optional(liquidity.binance_hours,c,target-26*H,target-H)
    with ThreadPoolExecutor(max_workers=5) as pool:
        inputs=dict(zip(SYMBOLS,pool.map(get_inputs,SYMBOLS)))
        cal=pool.submit(macro.collect,target).result()
        # Fetch books last so their timestamps stay fresh.
        books=dict(zip(SYMBOLS,pool.map(lambda c:market.optional(liquidity.current_book,c),SYMBOLS)))
    at=market.clock('bingx')
    if not now<=at<target-LEAD: return {}
    out={}
    for c in SYMBOLS:
        bars,flow=inputs[c]
        try:
            if bars is None or inputs['BTC'][0] is None: raise ValueError('missing H1')
            base=v.core(c,target,bars,inputs['BTC'][0],flow)
            out[key(c,target)]=v.live_gate(base,snapshot,books[c],at,cal)
        except (ValueError,KeyError,TypeError,IndexError,ArithmeticError) as exc:
            out[key(c,target)]=dict(coin=c,start=target,asOf=target-H,issuedAt=at,candidate='WAIT',direction='WAIT',
                                    reasons=['data_missing'],reference=None,error=type(exc).__name__)
    return out


def summary(state,now):
    rows=list(state['results'].values())
    trades=[r['position'] for r in rows if r['position']['status']=='closed']
    valid=[r for r in rows if r['position']['status']!='ambiguous']
    signed=[r for r in rows if r['hit'] is not None]
    expected=4*max(0,min((now//H*H-state['start'])//H,(state['end']-state['start'])//H))
    return dict(issued=len(state['calls']),verified=len(rows),missing=max(0,expected-sum(p['start']<now//H*H for p in state['calls'].values())),
                pending=sum(p['start']+H+5000<=now and k not in state['results'] for k,p in state['calls'].items()),
                directional=len(signed),hits=sum(r['hit'] for r in signed),
                alwaysLong=sum(r['actual']=='LONG' for r in rows),alwaysShort=sum(r['actual']=='SHORT' for r in rows),
                alwaysLongOnSignals=sum(r['actual']=='LONG' for r in signed),alwaysShortOnSignals=sum(r['actual']=='SHORT' for r in signed),wait=sum(p['direction']=='WAIT' for p in state['calls'].values()),
                closed=len(trades),wins=sum(p['net']>0 for p in trades),
                ambiguous=sum(r['position']['status']=='ambiguous' for r in rows),
                noEntry=sum(r['position']['status']=='noEntry' for r in rows),
                meanPerPlanPct=round(100*sum(p['net'] for p in trades)/len(valid),6) if valid else None)


def advance(previous,snapshot,now,end=None):
    target=(now//H+1)*H
    state=copy.deepcopy(previous) if previous else empty(target)
    if end is not None:
        state['end']=min(state['end'],end)
    validate(state)
    due=[(k,p) for k,p in state['calls'].items() if k not in state['results'] and p['start']+H+5000<=now]
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs={k:pool.submit(market.optional,completed,p['coin'],p['start']) for k,p in due[:12]}
        if state['start']<=target<state['end'] and now<target-LEAD and not any(p['start']==target for p in state['calls'].values()):
            new=plans(target,snapshot,now)
            state['calls'].update(new)
        for k,job in jobs.items():
            val=job.result()
            if val is None: continue
            p=state['calls'][k]
            bar,rows,prior=val
            try: pos=v.replay(p,rows,prior)
            except (ValueError,KeyError,TypeError,ArithmeticError): continue
            actual=v.h.direction(bar['close']-bar['open'])
            state['results'][k]=dict(actual=actual,hit=p['direction']==actual if p['direction']!='WAIT' else None,
                                     open=bar['open'],close=bar['close'],high=bar['high'],low=bar['low'],
                                     verifiedAt=market.clock('bingx'),verifiedMinutes=60,verified15m=4,verified5m=12,position=pos)
    state['summary']=summary(state,now)
    if state!=previous: state['updatedAt']=market.clock('bingx')
    return validate(state)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('previous');parser.add_argument('output');parser.add_argument('--market',required=True)
    parser.add_argument('--end-ms',type=int,help='Shorten the journal end; never extend it')
    args=parser.parse_args()
    prior=None if args.previous=='-' else json.loads(Path(args.previous).read_text())
    snapshot=json.loads(Path(args.market).read_text()) if Path(args.market).exists() else {}
    new=advance(prior,snapshot,market.clock('bingx'),args.end_ms)
    Path(args.output).write_text(json.dumps(new,ensure_ascii=False,allow_nan=False,indent=2,sort_keys=True)+'\n')
    print(new['summary'])
if __name__=='__main__':main()
