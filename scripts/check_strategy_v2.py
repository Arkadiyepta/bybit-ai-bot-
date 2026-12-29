"""Fixed pre-night out-of-window historical comparison; no live depth/funding/news replay."""
import argparse, datetime, json
from pathlib import Path
from statistics import mean
from collections import Counter
import hourly, hourly_model as m, liquidity, strategy_v2 as v, paper

H,M=v.H,v.M
BEGIN=int(datetime.datetime.fromisoformat('2026-12-10T00:00:00+00:00').timestamp()*1000)
END=BEGIN+240*H
START=BEGIN-(m.WINDOW+m.TRAIN+m.TEST+5)*H


def history(coin, dt, start, end, cache=None, flow=False):
    data={}
    if cache:
        for path in Path(cache).glob(f'{coin}-{dt}-*.json'):
            if path.stem.endswith('-flow')!=flow: continue
            data.update({int(t):r for t,r in json.loads(path.read_text()).items()})
    missing=[t for t in range(start,end,dt) if t not in data]
    if missing:
        runs=[]
        for t in missing:
            if runs and runs[-1][1]==t and t-runs[-1][0]<900*dt: runs[-1]=(runs[-1][0],t+dt)
            else:runs.append((t,t+dt))
        for a,b in runs:
            new=liquidity.binance_hours(coin,a,b) if flow else hourly.candles(coin,dt,a,b)
            data.update(new)
    if any(t not in data for t in range(start,end,dt)):raise ValueError(f'Incomplete {coin} {dt}')
    return {t:data[t] for t in range(start,end,dt)}


def ridge_at(hours, xs, target):
    """Same 432 resolved examples and 2-hour lead as hourly_model.forecast."""
    last=target-2*H
    d=len(m.NAMES); gram=[[0.]*d for _ in range(d)]; cross=[0.]*d
    for t in range(last-(m.TRAIN+1)*H,last-H,H):
        x=xs[t]; r=hours[t+2*H]; y=m.sign(r['close']-r['open'])
        for j,a in enumerate(x):
            cross[j]+=a*y
            for k,b in enumerate(x):gram[j][k]+=a*b
    x=xs[last]; w=m.solve(gram,cross)
    score=m.fsum(a*b for a,b in zip(w,x))
    return 'LONG' if (score or x[3] or x[1] or 1)>0 else 'SHORT'


def stats(rows):
    signed=[r for r in rows if r['core']!='WAIT']
    pairs=[r for r in rows if r['ema']!='WAIT']
    comparable=[r for r in rows if r['trade']['status']!='ambiguous' and r['oldLimit']['status']!='ambiguous']
    trades=[r['trade'] for r in comparable if r['trade']['status']=='closed']
    def baseline(side):
        return round(100*mean(v.pnl(r[side] if side in r else side,r['open'],r['close'])['net'] if r.get(side,side)!='WAIT' else 0 for r in comparable),6)
    return dict(hours=len(rows),signals=len(signed),hits=sum(r['core']==r['actual'] for r in signed),
                ridgeHits=sum(r['ridge']==r['actual'] for r in rows),
                ridgeHitsOnSignals=sum(r['ridge']==r['actual'] for r in signed),
                alwaysLong=sum(r['actual']=='LONG' for r in rows),alwaysShort=sum(r['actual']=='SHORT' for r in rows),
                emaSignals=len(pairs),emaHits=sum(r['ema']==r['actual'] for r in pairs),
                comparable=len(comparable),closed=len(trades),wins=sum(t['net']>0 for t in trades),
                meanTradePct=round(100*mean(t['net'] for t in trades),6) if trades else None,
                meanPerPlanPct=round(100*sum(t['net'] for t in trades)/len(comparable),6) if comparable else None,
                ridgeOpenClosePct=baseline('ridge'),alwaysLongPct=baseline('LONG'),alwaysShortPct=baseline('SHORT'),
                emaOpenClosePct=baseline('ema'),
                ridgeLimitPct=round(100*sum(r['oldLimit'].get('net',0) for r in comparable)/len(comparable),6),
                ridgeLimitClosed=sum(r['oldLimit']['status']=='closed' for r in comparable),
                excludedAmbiguous=len(rows)-len(comparable),outcomes=dict(Counter(r['trade']['reason'] for r in rows)),
                reasons=dict(Counter(x for r in rows for x in r['reasons'])))


def run(cache):
    hours={c:history(c,H,START,END,cache) for c in hourly.SYMBOLS}
    rows=[]
    for c,series in hours.items():
        print('Checking',c,flush=True)
        minutes=history(c,M,BEGIN-15*M,END,cache)
        flow=history(c,H,BEGIN-26*H,END,cache,True)
        xs={t:m.indicators([series[u] for u in range(t-199*H,t+H,H)])[0] for t in range(START+199*H,END,H)}
        t=BEGIN
        bars=[series[u] for u in range(t-H-(m.WINDOW+m.TRAIN+m.TEST+3)*H,t-H,H)]
        assert ridge_at(series,xs,t)==m.forecast(bars)['direction']
        for t in range(BEGIN,END,H):
            seq=[minutes[u] for u in range(t,t+H,M)]
            prior=[minutes[u] for u in range(t-15*M,t,M)]
            bar=series[t]
            if v.aggregate(seq)!={k:bar[k] for k in ('open','high','low','close')}:
                raise ValueError(f'OHLC mismatch {c} {t}')
            h=[series[u] for u in range(t-201*H,t-H,H)]
            btc=[hours['BTC'][u] for u in range(t-201*H,t-H,H)]
            p=v.core(c,t,h,btc,flow)
            ridge=ridge_at(series,xs,t)
            _,_,details=m.indicators(h)
            old_plan=paper.make_plan(dict(coin=c,start=t,direction=ridge,issuedAt=t-H,features=details),t-H)
            old_trade=paper.replay(old_plan,seq)
            if old_trade['status']=='closed':
                old_trade.update(v.pnl(ridge,old_trade['entryPrice'],old_trade['exitPrice']))
            r=dict(coin=c,start=t,actual=m.direction(bar['close']-bar['open']),open=bar['open'],close=bar['close'],
                   core=p['direction'],ema=p['previousRule'],ridge=ridge,reasons=p['reasons'],oldLimit=old_trade,
                   trade=v.replay(p,seq,prior))
            rows.append(r)
    return dict(version=v.VERSION,simulation=True,start=BEGIN,end=END,venue='BingX USDT',
                fee=v.FEE,slippage=v.SLIP,minutesVerified=len(rows)*60,
                limitations=['Historical test, before changes; no historical book, CoinGlass, funding, open interest or news.',
                             'Rule frozen before this run, no optimization on these observations.',
                             'Direction accuracy among non-WAIT signals; fees and slippage included in P&L.'],
                full=stats(rows),coins={c:stats([r for r in rows if r['coin']==c]) for c in hourly.SYMBOLS},
                rows=rows)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('output');parser.add_argument('--cache')
    args=parser.parse_args()
    out=run(args.cache)
    Path(args.output).write_text(json.dumps(out,allow_nan=False,indent=2,sort_keys=True)+'\n')
    print(json.dumps(out['full'],indent=2))
