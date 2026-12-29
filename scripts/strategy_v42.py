"""Research v4.2: 6/12/24h barriers, optional synchronous public taker-flow.
Separate from the hourly scanner; no order APIs and no live approval.
"""
import math
from statistics import median
import strategy_v41 as v41
import strategy_v4 as v4
import strategy_v2 as v2

H,M,Q=v41.H,v41.M,v41.Q
COINS=v41.COINS
HORIZONS=(6,12,24)
VERSION='h1-multihorizon-flow-v4.2'
FEATURE_NAMES=v41.FEATURE_NAMES+('h4_reclaim',)
FLOW_NAMES=('taker_h1','taker_6h','taker_24h','taker_m45','taker_change','turnover_h1',
            'turnover_m45','binance_m45_impulse','basis','btc_taker_m45','venue_impulse_gap')
STRESS_PER_8H=.0003

def candidates(coin,t,hours,quarters,btc_hours,btc_quarters):
    ps=v41.candidates(coin,t,hours,quarters,btc_hours,btc_quarters)
    result=[dict(p,h4Reclaim=False) for p in ps]
    # Pre-observed, fully closed H4 range (three bars). Only test a nearby level.
    h4=v41.closed_h4(hours)[-3:];mid=quarters[-1]['close']
    for p in ps:
        if p['setup']!='sweep_reclaim':continue
        d=1 if p['side']=='LONG' else -1
        level=min(r['low'] for r in h4) if d==1 else max(r['high'] for r in h4)
        atr=p['atr']
        if abs(level-mid)>atr:continue
        stop=v4.price(coin,level-d*max(p['stopATR']*atr,.0015*level),-d)
        limit=v4.price(coin,level+d*.20*atr,-d)
        tp=v4.target_at_fill(coin,p['side'],limit,stop)
        if not tp or abs(limit-stop)/limit>.05 or abs(tp-limit)>3*atr:continue
        base=list(p['base']);base[9]=math.tanh(d*(level-mid)/atr)
        result.append(dict(p,h4Reclaim=True,trigger=level,stop=stop,entryLimit=limit,base=base))
    return result

def confirmed(p,rows):
    e=v41.confirmed(p,rows)
    if e is None:return None
    e['features']=e['features']+[float(p['h4Reclaim'])]
    if p['h4Reclaim']:e['setup']='h4_reclaim'
    return e

def flow_features(coin,side,t,flow,btc_flow,atr,bingx_quarters):
    """Only synchronous completed Binance H1 and M15, never fill or future data."""
    d=1 if side=='LONG' else -1
    def series(data,delta,a,b):return [data[delta][u] for u in range(a,b,delta)]
    def share(rows):return sum(r['buy'] for r in rows)/sum(r['quote'] for r in rows)
    hrs=series(flow,H,t-26*H,t-H)
    qs=series(flow,Q,t-25*H,t-Q)
    btcq=series(btc_flow,Q,t-H,t-Q)
    m45=qs[-3:];hh=hrs[-1:];last6=hrs[-6:];last24=hrs[-24:]
    close=m45[-1]['close'];bingx=bingx_quarters[-1]['close']
    if abs(bingx/close-1)>.05:raise ValueError('cross-venue basis exceeds 5% sanity bound')
    mp=qs[-4]['close'];binmove=(close-mp)/atr
    bingmove=(bingx-bingx_quarters[0]['open'])/atr
    def imbal(rs):return math.tanh(5*d*(2*share(rs)-1))
    turnover=hh[0]['quote']/max(median(r['quote'] for r in hrs[:-1]),1.)
    qturn=sum(r['quote'] for r in m45)/(3*max(median(r['quote'] for r in qs[:-3]),1.))
    out=[imbal(hh),imbal(last6),imbal(last24),imbal(m45),math.tanh(5*d*(share(m45)-share(hh))),
         math.tanh(math.log(turnover)),math.tanh(math.log(qturn)),math.tanh(d*binmove),
         math.tanh(1000*d*(bingx/close-1)),imbal(btcq),math.tanh(d*(bingmove-binmove))]
    if not all(math.isfinite(x) for x in out):raise ValueError('bad flow')
    return out

def outcome(entry,minute_bars,bad_hours,horizon):
    if horizon not in HORIZONS:raise ValueError('horizon')
    if horizon==6:return v41.outcome(entry,minute_bars,bad_hours,horizon)
    d=1 if entry['side']=='LONG' else -1
    e,sl,tp=entry['entry'],entry['stop'],entry['target']
    risk=-v2.pnl(entry['side'],e,sl)['net'];end=entry['start']+horizon*H
    def closed(px,when,reason):
        pnl=v2.pnl(entry['side'],e,px)
        if pnl['net']<=-.8/v4.LEVERAGE:
            return dict(status='liquidation_uncertain',reason='gap_liquidation_unknown',exitTime=when)
        return dict(status='closed',reason=reason,exit=px,exitTime=when,unitNet=pnl['net'],
                    unitFees=pnl['fees'],realizedR=pnl['net']/risk)
    for t in range(entry['entryTime'],end,M):
        if t//H*H in bad_hours or t not in minute_bars:
            return dict(status='unconfirmed',reason='quote_not_verified',exitTime=t)
        r=minute_bars[t];op=d*r['open'];lo,hi=sorted((d*r['low'],d*r['high']))
        if op<=d*sl:return closed(r['open'],t,'stopGap')
        if op>=d*tp:return closed(tp,t,'target')
        if lo<=d*sl and hi>=d*tp:return dict(status='ambiguous',reason='both',exitTime=t)
        if lo<=d*sl:return closed(sl,t,'stop')
        if hi>=d*tp:return closed(tp,t,'target')
    return closed(minute_bars[end-M]['close'],end,'time')

def portfolio(entries,scores,threshold,horizon,start,end):
    p=v41.replay_portfolio(entries,scores,threshold,horizon,start,end)
    # Sensitivity only, not a reconstruction of actual funding.
    for r in p['closed']:
        charges=max(1,math.ceil((r['exitTime']-r['entryTime'])/(8*H)))
        r['fundingStressUsd']=r['entryNotional']*STRESS_PER_8H*charges
    return p
