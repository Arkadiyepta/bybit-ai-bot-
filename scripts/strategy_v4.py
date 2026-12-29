"""Experimental, paper-only 2R breakout model. Predict TP-before-SL, not H1 colour.

All thresholds are fixed before the chronological evaluation. No order APIs.
"""
import math
from decimal import Decimal
from statistics import mean
import hourly_model as h
import strategy_v2 as v2
from paper import DECIMALS

H, M, Q = h.HOUR, 60_000, 900_000
VERSION = 'h1-outcome-2r-v4.0'
COINS = tuple(DECIMALS)
SIDES = ('LONG', 'SHORT')
SETUPS = ('breakout','sweep_reclaim')
LEAD = 90_000
TARGET_R = 2.
GOAL = .60
NEIGHBORS = 50
MIN_TEST_ENTRIES = 100
MIN_COIN_ENTRIES = 20
FEE, SLIP = v2.FEE, v2.SLIP
LEVERAGE, RISK_CAP, SLEEVE, MARGIN_SHARE = 10, 1., 25., .8
WINDOW = 200
PARAMETERS = dict(goal=GOAL, neighbors=NEIGHBORS, minimumTestEntries=MIN_TEST_ENTRIES,
                  minimumCoinEntries=MIN_COIN_ENTRIES, setups=list(SETUPS), targetR=TARGET_R, fee=FEE, slippage=SLIP, leverage=LEVERAGE,
                  riskCap=RISK_CAP, initialSleeve=SLEEVE, marginShare=MARGIN_SHARE,
                  cutoffMs=Q, leadMs=LEAD, window=WINDOW, stopATR=.30,
                  minStopFraction=.0015, maxStopFraction=.05, maxChaseATR=.15,
                  maxTargetATR=1.5, lastConfirmationMinute=20)

def exact_bars(rows, start, end, delta):
    if [r['time'] for r in rows] != list(range(start,end,delta)):
        raise ValueError('missing or misaligned candles')
    for r in rows:
        if not (all(math.isfinite(r[k]) for k in ('open','high','low','close','volume')) and
                0 < r['low'] <= min(r['open'],r['close']) <=
                max(r['open'],r['close']) <= r['high'] and r['volume'] >= 0):
            raise ValueError('invalid candle')

def price(coin, n, outward):
    return float(Decimal(str(n)).quantize(Decimal(1).scaleb(-DECIMALS[coin]),
                                        rounding='ROUND_CEILING' if outward > 0 else 'ROUND_FLOOR'))

def target_at_fill(coin, side, e, stop):
    """Solve exact net 2R at the actual entry, round outward by a price tick."""
    d = 1 if side == 'LONG' else -1
    if not (0 < min(e, stop) and d*(e-stop) > 0):
        return None
    loss = -v2.pnl(side,e,stop)['net']
    adjusted = e*(1+d*SLIP)
    raw = adjusted*(TARGET_R*loss+d+FEE)/((d-FEE)*(1-d*SLIP))
    if not (math.isfinite(raw) and raw>0 and loss>0):
        return None
    tp = price(coin,raw,d)
    tick = 10**(-DECIMALS[coin])
    for _ in range(3):
        if tp > 0 and d*(tp-e)>0 and v2.pnl(side,e,tp)['net']>=TARGET_R*loss:
            return tp
        tp = price(coin,tp+d*tick,d)
    return None

def size(e, stop, side, equity):
    risk = -v2.pnl(side,e,stop)['net']
    budget = min(RISK_CAP,.04*equity)
    if risk <= 0 or budget <= 0:
        return None
    notional = min(budget/risk, equity*MARGIN_SHARE*LEVERAGE)
    return dict(entryNotional=notional, margin=notional/LEVERAGE, riskUsd=notional*risk,
                quantity=notional/(e*(1+(1 if side=='LONG' else -1)*SLIP)))

def candidates(coin, t, hours, quarters, btc_hours, btc_quarters):
    """Observable at T-15m: 200 H1 ending T-1h, three M15 ending T-15m."""
    if coin not in COINS or t%H: raise ValueError('coin or hour')
    for rows in (hours,btc_hours):exact_bars(rows,t-(WINDOW+1)*H,t-H,H)
    for rows in (quarters,btc_quarters):exact_bars(rows,t-H,t-Q,Q)
    x,_,f=h.indicators(hours); bx,_,bf=h.indicators(btc_hours)
    atr,ba=f['atr'],bf['atr']
    corr=v2.correlation(hours,btc_hours)
    recent=(quarters[-1]['close']-quarters[0]['open'])/atr
    btc_move=(btc_quarters[-1]['close']-btc_quarters[0]['open'])/ba
    mid=quarters[-1]['close']
    span=(max(r['high'] for r in quarters)-min(r['low'] for r in quarters))/atr
    out=[]
    hi=max(r['high'] for r in quarters);lo=min(r['low'] for r in quarters)
    for side in SIDES:
        d=1 if side=='LONG' else -1
        for setup in SETUPS:
            # Breakout of the far edge, or sweep/reclaim of the near edge.
            trigger=(hi if d==1 else lo) if setup=='breakout' else (lo if d==1 else hi)
            stop=price(coin,trigger-d*max(.30*atr,.0015*trigger),-d)
            limit=price(coin,trigger+d*.15*atr,-d)
            tp=target_at_fill(coin,side,limit,stop)
            if not tp or abs(limit-stop)/limit>.05 or abs(tp-limit)>1.5*atr:continue
            # Direction-normalized context; independent of future candles.
            features=[d*x[1],d*x[2],d*x[4],math.tanh(d*recent),
                      math.tanh(d*btc_move)*(corr or 0), d*bx[1]*(corr or 0),
                      math.tanh(span-1),math.tanh(100*atr/mid-1),
                      math.tanh(f['relativeVolume']-1), math.tanh(d*(trigger-mid)/atr)]
            out.append(dict(coin=coin,start=t,asOf=t-Q,side=side,setup=setup,features=features,atr=atr,
                            trigger=trigger,entryLimit=limit,stop=stop,
                            targetRule='2R_after_costs_at_fill'))
    return out

def replay(p, rows, equity=SLEEVE):
    """One completed M5 breakout, one complete latency minute, then M1 open.
    Stop is fixed in advance. TP uses only the actual entry and published stop.
    The whole target hour must be present for a final historical result.
    """
    t=p['start']; exact_bars(rows,t,t+H,M)
    side=p['side']; d=1 if side=='LONG' else -1
    trigger,stop=p['trigger'],p['stop']
    for n in (5,10,15,20):
        q=v2.aggregate(rows[n-5:n])
        if min(d*q['low'],d*q['high'])<=d*stop:
            return dict(status='noEntry',reason='invalidated_before_entry')
        if not (d*(q['close']-trigger)>0 and d*(q['close']-q['open'])>0):
            continue
        if p.get('setup','breakout')=='sweep_reclaim':
            # Reclaim must actually sweep the old level and close back inside.
            if min(d*q['low'],d*q['high'])>=d*trigger:continue
        elif p.get('setup','breakout')=='breakout':
            if d*q['open']>d*trigger and min(d*q['low'],d*q['high'])>d*trigger:continue
        else:raise ValueError('unknown setup')
        hold=rows[n]
        if min(d*hold['low'],d*hold['high'])<=d*stop or d*(hold['close']-trigger)<0:
            return dict(status='noEntry',reason='breakout_failed')
        entry=rows[n+1]['open']
        if not 0<=d*(entry-trigger)<=d*(p['entryLimit']-trigger):
            return dict(status='noEntry',reason='chase')
        tp=target_at_fill(p['coin'],side,entry,stop)
        sized=size(entry,stop,side,equity)
        if not tp or not sized or abs(entry-stop)/entry>.05 or abs(tp-entry)>1.5*p['atr']:
            return dict(status='noEntry',reason='risk_or_cost')
        trade=dict(side=side,setup=p.get('setup','breakout'),entry=entry,entryTime=t+(n+1)*M,confirmedAt=t+n*M,
                   stop=stop,target=tp,**sized)
        unitrisk=-v2.pnl(side,entry,stop)['net']
        trade['plannedRR']=v2.pnl(side,entry,tp)['net']/unitrisk
        def close(px,when,reason):
            pnl=v2.pnl(side,entry,px)
            net=pnl['net']*sized['entryNotional']
            result=dict(trade,status='closed',exit=px,exitTime=when,reason=reason,
                        netUsd=net,realizedR=net/sized['riskUsd'],
                        feeUsd=pnl['fees']*sized['entryNotional'])
            if net<=-.8*sized['margin']:
                result.update(status='liquidation_uncertain',reason='gap_liquidation_unknown')
                for k in ('netUsd','realizedR','feeUsd'):result.pop(k)
            return result
        for r in rows[n+1:]:
            op=d*r['open']; lo,hi=sorted((d*r['low'],d*r['high']))
            if op<=d*stop:return close(r['open'],r['time'],'stopGap')
            if op>=d*tp:return close(tp,r['time'],'target')
            if lo<=d*stop and hi>=d*tp:
                return dict(trade,status='ambiguous',reason='both',uncertainAt=r['time'])
            if lo<=d*stop:return close(stop,r['time'],'stop')
            if hi>=d*tp:return close(tp,r['time'],'target')
        return close(rows[-1]['close'],t+H,'time')
    return dict(status='noEntry',reason='noConfirmation')

def example(p,result):
    if 'entry' not in result:return None
    return dict(coin=p['coin'],side=p['side'],setup=p.get('setup','breakout'),start=p['start'],features=p['features'],
                tp=result['status']=='closed' and result['reason']=='target',
                realizedR=result.get('realizedR'),status=result['status'])

def estimate(p, examples, before):
    """Nearest confirmed-entry outcomes, same contract, side and setup, no future labels.
    Ambiguous/liquidation-unknown entries count as non-TP, not as profits.
    This is an empirical neighbour frequency, not a calibrated probability.
    """
    if before>p['asOf']:raise ValueError('future training cutoff')
    pool=[r for r in examples if r['coin']==p['coin'] and r['side']==p['side'] and r.get('setup','breakout')==p.get('setup','breakout') and r['start']+H<=before]
    if len(pool)<NEIGHBORS:return None
    def order(r):
        return (sum((a-b)**2 for a,b in zip(p['features'],r['features'])),r['start'])
    nearest=sorted(pool,key=order)[:NEIGHBORS]
    tp=sum(r['tp'] for r in nearest)
    return dict(n=len(nearest),targets=tp,rate=tp/len(nearest),
                meanR=mean(r['realizedR'] if r['realizedR'] is not None else -1. for r in nearest),
                uncertain=sum(r['realizedR'] is None for r in nearest))

def choose(plans, examples, before):
    eligible=[]
    assessed=[]
    for p in plans:
        est=estimate(p,examples,before)
        assessed.append(dict(p,estimate=est))
        if est and est['rate']>=GOAL and est['meanR']>0 and not est['uncertain']:
            eligible.append(dict(p,estimate=est))
    eligible.sort(key=lambda p:(p['estimate']['rate'],p['estimate']['meanR']),reverse=True)
    if len(eligible)>1 and eligible[0]['estimate']==eligible[1]['estimate']:
        return None,assessed
    return (eligible[0] if eligible else None),assessed

def wilson(hits,n,z=1.96):
    if not n:return None
    p=hits/n
    center=(p+z*z/(2*n))/(1+z*z/n)
    radius=z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/(1+z*z/n)
    return [max(0.,center-radius),min(1.,center+radius)]

def metrics(results, expected):
    entered=[r for r in results if 'entry' in r]
    closed=[r for r in entered if r['status']=='closed']
    tp=sum(r['reason']=='target' for r in closed)
    unknown=len(entered)-len(closed)
    wins=sum(r['netUsd']>0 for r in closed)
    return dict(hours=expected,plans=len(results),entries=len(entered),closed=len(closed),
                targets=tp,stops=sum(r['reason'] in ('stop','stopGap') for r in closed),
                timeExits=sum(r['reason']=='time' for r in closed),
                wins=wins,losses=sum(r['netUsd']<0 for r in closed),
                tpRate=tp/len(entered) if entered else None,
                tpRateWilson95=wilson(tp,len(entered)),
                winRate=wins/len(entered) if entered else None,
                ambiguous=unknown,wait=expected-len(results),
                noEntry=len(results)-len(entered),
                netUsd=sum(r['netUsd'] for r in closed) if not unknown else None,
                meanR=mean(r['realizedR'] for r in closed) if closed and not unknown else None)

def validated(report, minimum=MIN_TEST_ENTRIES):
    """Require the independent test itself, not the training score, to meet goal."""
    return (report['entries']>=minimum and report['tpRate'] is not None and
            report['tpRate']>=GOAL and report['winRate']>=GOAL and not report['ambiguous'] and
            report['meanR'] is not None and report['meanR']>0 and report['netUsd']>0)
