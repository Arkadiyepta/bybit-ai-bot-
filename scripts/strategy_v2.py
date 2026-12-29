"""Experimental, deterministic H1 rule with a pre-published plan and M5 confirmation.

The strategy observes H1 candles through T-1h, where T is the target hour.
All P&L is per unit of entry notional, with no leverage.
"""
from math import isfinite, sqrt
from statistics import mean
from decimal import Decimal
import hourly_model as h
from paper import DECIMALS

H, M = h.HOUR, 60_000
VERSION = 'trend-confirm-v2.0'
FEE, SLIP = .0005, .0002
MIN_RR, MIN_EDGE = 1.5, .002
MIN_VOLUME = .5


def correlation(a, b):
    x = [v['close']/u['close']-1 for u,v in zip(a[-49:-1],a[-48:])]
    y = [v['close']/u['close']-1 for u,v in zip(b[-49:-1],b[-48:])]
    mx, my = mean(x), mean(y)
    xx, yy = [i-mx for i in x], [i-my for i in y]
    den = sqrt(sum(i*i for i in xx)*sum(i*i for i in yy))
    return max(-1., min(1.,sum(i*j for i,j in zip(xx,yy))/den)) if den else None


def trend(detail):
    if detail['ema20'] > detail['ema50'] and detail['change6h'] > 0:
        return 'LONG'
    if detail['ema20'] < detail['ema50'] and detail['change6h'] < 0:
        return 'SHORT'
    return 'WAIT'


def pnl(side, entry, exit):
    d = 1 if side == 'LONG' else -1
    # Adverse execution on each side, including stop, target, time exits.
    bought = entry*(1+d*SLIP)
    sold = exit*(1-d*SLIP)
    gross = d*(sold-bought)/bought
    costs = FEE*(sold+bought)/bought
    return dict(gross=round(gross,10), fees=round(costs,10), net=round(gross-costs,10))


def levels(coin, side, entry, atr):
    tick = Decimal(1).scaleb(-DECIMALS[coin])
    d = 1 if side == 'LONG' else -1
    # Round distance outward for stop and inward for target.
    distance = float(Decimal(str(atr*.6)).quantize(tick,rounding='ROUND_CEILING'))
    stop = float(Decimal(str(entry-d*distance)).quantize(tick))
    target = float(Decimal(str(entry+d*2*distance)).quantize(tick))
    if min(entry,stop,target)>0 and stop!=entry and target!=entry:
        reward = pnl(side,entry,target)['net']
        risk = -pnl(side,entry,stop)['net']
        return dict(entry=entry,stop=stop,target=target,netRR=round(reward/risk,4),targetNet=reward)


def core(coin, target, bars, btc, flow):
    """Fixed thresholds. Shared by historical and prospective tests."""
    expected = list(range(target-H-200*H,target-H,H))
    if [r['time'] for r in bars]!=expected or [r['time'] for r in btc]!=expected:
        raise ValueError('H1 input cutoff or missing bars')
    _, old, f = h.indicators(bars)
    _, _, bf = h.indicators(btc)
    side, bt = trend(f), trend(bf)
    corr = correlation(bars,btc)
    flags = []
    if side == 'WAIT': flags.append('trend')
    if side != 'WAIT':
        if old != side: flags.append('ema_rsi')
        if coin != 'BTC':
            if corr is None: flags.append('correlation_missing')
            elif abs(corr)>=.35 and (bt=='WAIT' or (side==bt)!=(corr>0)):
                flags.append('btc_conflict')
        if f['pattern'] in ({'sweepHigh','breakLow'} if side=='LONG' else {'sweepLow','breakHigh'}):
            flags.append('structure')
    if f['relativeVolume']<MIN_VOLUME: flags.append('volume')
    share, relative = None,None
    if flow is None:
        flags.append('flow_missing')
    else:
        px, quote, buys = flow[target-2*H]
        prev = mean(flow[t][1] for t in range(target-26*H,target-2*H,H))
        if not (quote>0 and prev>0 and 0<=buys<=quote and abs(px/f['close']-1)<.01):
            flags.append('flow_invalid')
        else:
            share,relative=buys/quote,quote/prev
            if (side=='LONG' and share<.5) or (side=='SHORT' and share>.5) or relative<MIN_VOLUME:
                flags.append('flow')
    plan = levels(coin,side,f['close'],f['atr']) if side!='WAIT' else None
    if side!='WAIT' and (not plan or plan['netRR']<MIN_RR or plan['targetNet']<MIN_EDGE):
        flags.append('cost')
    return dict(coin=coin,start=target,asOf=target-H,candidate=side,
                direction=side if not flags else 'WAIT',reasons=flags,reference=plan,
                atr=f['atr'],features=f,btcTrend=bt,correlation=corr,takerBuyShare=share,
                relativeTurnover=relative,previousRule=old)


def live_gate(plan, market, book, now, macro):
    """Live-only gates; never patch future/historical values into a plan."""
    p=dict(plan, reasons=list(plan['reasons']))
    flags=p['reasons']; side=p['candidate']
    row=market.get('symbols',{}).get(p['coin'],{})
    def fresh(obj,age):
        return isinstance(obj,dict) and isinstance(obj.get('time'),int) and 0<=now-obj['time']<=age
    cg=row.get('coinglass'); oi=row.get('oiBinance'); fr=row.get('fundingBingx')
    cg_ok=fresh(cg,30*M) and all(k in cg and isfinite(cg[k]) for k in ('openInterestUsd','weightedFunding','liquidatedLongUsd','liquidatedShortUsd','volume24hUsd')) and cg['openInterestUsd']>0 and cg['volume24hUsd']>0
    oi_ok=fresh(oi,30*M) and 'change1h' in oi and isfinite(oi['change1h'])
    fr_ok=fresh(fr,12*H) and 'rate' in fr and isfinite(fr['rate'])
    if not cg_ok: flags.append('coinglass_missing')
    if not oi_ok: flags.append('oi_missing')
    if not fr_ok: flags.append('funding_missing')
    if not fresh(book, M): flags.append('book_missing')
    elif book['spreadBps']>4 or min(book['bidUsdt'],book['askUsdt'])<=0 or max(book['bidUsdt'],book['askUsdt'])>5*min(book['bidUsdt'],book['askUsdt']):
        flags.append('book')
    if cg_ok and fr_ok and side!='WAIT':
        d=1 if side=='LONG' else -1
        if d*cg['weightedFunding']>.0005 or d*fr['rate']>.0005: flags.append('funding_crowded')
    if oi_ok and oi['change1h']<-.02: flags.append('oi_falling')
    # 24h liquidation values are context, not a directional signal or a heatmap.
    if macro.get('failed'): flags.append('calendar_missing')
    if macro.get('events') or macro.get('recentOfficial'): flags.append('macro')
    p.update(direction=side if not flags else 'WAIT',issuedAt=now,marketEvidence={
        'coinglass':cg if cg_ok else None,'oiBinance':oi if oi_ok else None,
        'fundingBingx':fr if fr_ok else None,'book':book if fresh(book,M) else None,
        'macro':macro,
        'crypto':[x for x in market.get('news',[]) if p['coin'] in x.get('coins',[]) and 0<=now-x.get('time',0)<2*H][:4]})
    return p


def aggregate(rows):
    return dict(open=rows[0]['open'],high=max(r['high'] for r in rows),
                low=min(r['low'] for r in rows),close=rows[-1]['close'])


def replay(plan, rows, prior):
    """Confirm a close beyond preceding three M5 ranges, not just a wick.
    First three completed M5 candles only; enter at the following M1 open.
    A minute hitting both levels is unresolved, never counted as a win.
    """
    t=plan['start']; side=plan['direction']
    if side=='WAIT': return dict(status='skip',reason='filters',net=0)
    if [r['time'] for r in rows]!=list(range(t,t+H,M)) or [r['time'] for r in prior]!=list(range(t-15*M,t,M)):
        raise ValueError('Incomplete minute series')
    d=1 if side=='LONG' else -1
    combined=prior+rows
    for n in (5,10,15):
        a=aggregate(combined[n-5:n+10]); signal=aggregate(rows[n-5:n])
        boundary=a['high'] if d==1 else a['low']
        if d*(signal['close']-boundary)<=0 or d*(signal['close']-signal['open'])<=0:
            continue
        entry=rows[n]['open']
        # Reject a gap back through the breakout, or an overextended chase.
        if d*(entry-boundary)<0 or abs(entry-plan['reference']['entry'])>plan['atr']:
            return dict(status='noEntry',reason='chase')
        p=levels(plan['coin'],side,entry,plan['atr'])
        if not p or p['netRR']<MIN_RR or p['targetNet']<MIN_EDGE:
            return dict(status='noEntry',reason='cost')
        trade=dict(entry=entry,entryTime=t+n*M,confirmedAt=t+n*M,breakLevel=boundary,
                   stop=p['stop'],target=p['target'])
        def close(px,when,reason):
            return dict(trade,status='closed',exit=px,exitTime=when,reason=reason,**pnl(side,entry,px))
        for r in rows[n:]:
            op=d*r['open']; lo,hi=sorted((d*r['low'],d*r['high']))
            sl,tp=d*p['stop'],d*p['target']
            if op<=sl: return close(r['open'],r['time'],'stopGap')
            if op>=tp: return close(p['target'],r['time'],'target')
            if lo<=sl and hi>=tp:
                return dict(trade,status='ambiguous',reason='both',uncertainAt=r['time'])
            if lo<=sl: return close(p['stop'],r['time'],'stop')
            if hi>=tp: return close(p['target'],r['time'],'target')
        return close(rows[-1]['close'],t+H,'time')
    return dict(status='noEntry',reason='noConfirmation')
