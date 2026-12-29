"""Research v4.1: conditional hourly entries and 1/3/6h barriers, paper only.

All decision features precede the hypothetical entry. Risk and 2R target use
v4's fee/slippage accounting. No order placement, no real-time model approval.
"""
import math
from statistics import median, mean
import hourly_model as h
import strategy_v2 as v2
import strategy_v4 as v4

H,M,Q=v4.H,v4.M,v4.Q
COINS=v4.COINS
VERSION='h1-multihorizon-outcome-v4.1'
HORIZONS=(1,3,6)
SETUPS=('breakout','sweep_reclaim','momentum')
STOP_ATR=(.30,.60)
GOAL=.60
MIN_ENTRY_COUNT=100
MIN_COIN_COUNT=20
# Illustrative adverse funding stress per entry; not actual historical funding.
STRESS_FUNDING=.0003
FEATURE_NAMES=(
    'h1_ema','h1_rsi','h1_momentum','m45_move','btc_m45_corr','btc_h1_corr',
    'm45_range','atr_pct','hour_volume','trigger_distance','h4_trend','h4_momentum',
    'btc_h4_trend','h4_range_position','atr_regime','h1_structure','entry_impulse',
    'entry_volume','confirm_vs_trigger','planned_stop_pct','cost_to_planned_risk','planned_target_atr',
    'minute_in_hour','long','breakout','sweep','momentum','wide_stop',
    'BTC','ETH','ZEC','SOL','utc_sin','utc_cos')

def squash(x):return math.tanh(x)

def closed_h4(hours):
    # Aggregate only complete UTC-aligned blocks; never use the in-progress H4.
    out=[]
    by={r['time']:r for r in hours}
    for t in sorted(by):
        if t%(4*H):continue
        g=[by.get(t+i*H) for i in range(4)]
        if all(r is not None for r in g):out.append(dict(time=t,**v2.aggregate(g),volume=sum(r['volume'] for r in g)))
    if len(out)<35:raise ValueError('insufficient H4')
    return out

def context(hours,btc_hours,quarters,btc_quarters):
    x,_,f=h.indicators(hours);bx,_,bf=h.indicators(btc_hours)
    atr,ba=f['atr'],bf['atr']; hp=closed_h4(hours);bp=closed_h4(btc_hours)
    def trend4(rows,a):
        p=[r['close'] for r in rows]
        return (h.ema(p,8)-h.ema(p,21))/(2*a),(p[-1]-p[-4])/(2*a)
    ht,hm=trend4(hp,atr);bt,_=trend4(bp,ba)
    rng=hp[-12:]; lo=min(r['low'] for r in rng);hi=max(r['high'] for r in rng)
    mid=quarters[-1]['close']
    ranges=[max(r['high']-r['low'],abs(r['high']-p['close']),abs(r['low']-p['close']))
            for p,r in zip(hours[-97:-1],hours[-96:])]
    regime=atr/max(median(ranges),1e-12)
    return dict(x=x,bx=bx,atr=atr,ba=ba,corr=v2.correlation(hours,btc_hours) or 0.,
                drift=(mid-quarters[0]['open'])/atr,
                bdrift=(btc_quarters[-1]['close']-btc_quarters[0]['open'])/ba,
                span=(max(r['high'] for r in quarters)-min(r['low'] for r in quarters))/atr,
                mid=mid,vol=f['relativeVolume'],ht=ht,hm=hm,bt=bt,
                hpos=2*(mid-lo)/max(hi-lo,1e-12)-1,regime=regime,
                recent_m5_volume=mean(r['volume'] for r in quarters)/3,
                h1_structure=x[-1])

def candidates(coin,t,hours,quarters,btc_hours,btc_quarters):
    if coin not in COINS or t%H:raise ValueError('coin or time')
    for rows in (hours,btc_hours):v4.exact_bars(rows,t-(v4.WINDOW+1)*H,t-H,H)
    for rows in (quarters,btc_quarters):v4.exact_bars(rows,t-H,t-Q,Q)
    f=context(hours,btc_hours,quarters,btc_quarters)
    hi=max(r['high'] for r in quarters);lo=min(r['low'] for r in quarters)
    out=[]
    for side,d in (('LONG',1),('SHORT',-1)):
        for setup in SETUPS:
            trigger=((hi if d==1 else lo) if setup=='breakout' else
                     (lo if d==1 else hi) if setup=='sweep_reclaim' else f['mid'])
            base=[d*f['x'][1],d*f['x'][2],d*f['x'][4],squash(d*f['drift']),
                  squash(d*f['bdrift'])*f['corr'],d*f['bx'][1]*f['corr'],
                  squash(f['span']-1),squash(100*f['atr']/f['mid']-1),
                  squash(f['vol']-1),squash(d*(trigger-f['mid'])/f['atr']),
                  squash(d*f['ht']),squash(d*f['hm']),squash(d*f['bt'])*f['corr'],
                  squash(d*f['hpos']),squash(f['regime']-1),d*f['h1_structure']]
            for width in STOP_ATR:
                stop=v4.price(coin,trigger-d*max(width*f['atr'],.0015*trigger),-d)
                chase=.35 if setup=='momentum' else .20
                limit=v4.price(coin,trigger+d*chase*f['atr'],-d)
                tp=v4.target_at_fill(coin,side,limit,stop)
                if not tp or abs(limit-stop)/limit>.05 or abs(tp-limit)>3*f['atr']:continue
                out.append(dict(coin=coin,start=t,asOf=t-Q,side=side,setup=setup,stopATR=width,
                                atr=f['atr'],trigger=trigger,stop=stop,entryLimit=limit,
                                volumeRef=f['recent_m5_volume'],base=base,
                                targetRule='2R_after_fee_slippage_at_fill'))
    return out

def confirmed(p, rows):
    """First 20 min of the plan hour; one complete hold minute, then M1 open.
    No high/low/close of entry bar is read. Returns a conditional paper entry.
    """
    t=p['start'];v4.exact_bars(rows,t,t+H,M)
    d=1 if p['side']=='LONG' else -1
    trigger,stop=p['trigger'],p['stop'];a=p['atr']
    for n in (5,10,15,20):
        q=v2.aggregate(rows[n-5:n])
        if min(d*q['low'],d*q['high'])<=d*stop:return None
        if d*(q['close']-trigger)<=0 or d*(q['close']-q['open'])<=0:continue
        crossed=min(d*q['low'],d*q['high'])<=d*trigger
        if p['setup']=='sweep_reclaim' and not min(d*q['low'],d*q['high'])<d*trigger:continue
        if p['setup']=='breakout' and not crossed:continue
        if p['setup']=='momentum' and d*(q['close']-q['open'])<.08*a:continue
        hold=rows[n]
        if min(d*hold['low'],d*hold['high'])<=d*stop or d*(hold['close']-trigger)<0:return None
        e=rows[n+1]['open']
        if not 0<=d*(e-trigger)<=d*(p['entryLimit']-trigger):return None
        target=v4.target_at_fill(p['coin'],p['side'],e,stop)
        if not target or abs(e-stop)/e>.05 or abs(target-e)>3*a:return None
        loss=-v2.pnl(p['side'],e,stop)['net']
        if loss<=0:return None
        estcost=(v4.FEE+v4.SLIP)*2
        # Score uses only the completed M5 and prepublished maximum entry.
        # Hold minute and actual open are execution constraints, not score inputs.
        proxy=p['entryLimit']; proxy_target=v4.target_at_fill(p['coin'],p['side'],proxy,stop)
        proxy_risk=-v2.pnl(p['side'],proxy,stop)['net']
        if not proxy_target or proxy_risk<=0:return None
        hr=(t//H)%24
        additional=[squash(d*(q['close']-q['open'])/a),
                    squash(sum(r['volume'] for r in rows[n-5:n])/max(p['volumeRef'],1e-12)-1),
                    squash(d*(q['close']-trigger)/a),squash(100*abs(proxy-stop)/proxy),estcost/proxy_risk,
                    squash(abs(proxy_target-proxy)/a), (n+1)/60, float(d==1)]
        additional+= [float(p['setup']==s) for s in SETUPS]+[float(p['stopATR']>.3)]
        additional+= [float(p['coin']==c) for c in COINS]
        additional+= [math.sin(2*math.pi*hr/24),math.cos(2*math.pi*hr/24)]
        features=p['base']+additional
        if len(features)!=len(FEATURE_NAMES) or not all(math.isfinite(x) for x in features):raise ValueError('features')
        return dict(coin=p['coin'],start=t,asOf=p['asOf'],side=p['side'],setup=p['setup'],stopATR=p['stopATR'],
                    entry=e,entryTime=t+(n+1)*M,confirmedAt=t+n*M,stop=stop,target=target,
                    features=features,plannedRR=v2.pnl(p['side'],e,target)['net']/loss)
    return None

def outcome(entry,minute_bars,bad_hours,horizon):
    """First barrier hit. A missing/inconsistent hour encountered before exit
    is unknown, even when later candles look favourable. No same-minute optimism.
    Position expires at plan start + horizon hours, at most six hours.
    """
    if horizon not in HORIZONS:raise ValueError('horizon')
    d=1 if entry['side']=='LONG' else -1
    e,sl,tp=entry['entry'],entry['stop'],entry['target']
    risk=-v2.pnl(entry['side'],e,sl)['net']
    end=entry['start']+horizon*H
    def closed(px,when,reason):
        pnl=v2.pnl(entry['side'],e,px)
        # liquidation uncertain if gap would consume >=80% of 10x margin
        if pnl['net']<=-.8/v4.LEVERAGE:
            return dict(status='liquidation_uncertain',reason='gap_liquidation_unknown',exitTime=when)
        return dict(status='closed',reason=reason,exit=px,exitTime=when,
                    unitNet=pnl['net'],unitFees=pnl['fees'],realizedR=pnl['net']/risk)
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

def matured(entries, horizon, start, end):
    """Purge the full maximum label horizon at split boundaries, even early exits."""
    return [r for r in entries if start<=r['start'] and r['start']+horizon*H<=end
            and r['outcomes'][str(horizon)]['status']=='closed']

def replay_portfolio(entries, scores, threshold, horizon, start, end):
    """Chronological one-position-per-coin account. Score is observed at entry.
    Selection never uses future scores from a later entry minute.
    """
    if len(entries)!=len(scores):raise ValueError('score length')
    eq={c:v4.SLEEVE for c in COINS};active={};blocked=set();closed=[];unknown=[]
    nsignal=nactive=nblocked=0
    chosen_slots=set()
    ordered=sorted(zip(entries,scores),key=lambda x:(x[0]['entryTime'],-float(x[1]),x[0]['coin'],x[0]['side'],x[0]['setup'],x[0]['stopATR']))
    def settle(coin,now):
        if coin not in active:return
        r=active[coin]
        if r['exitTime']>now:return
        del active[coin]
        if r['status']!='closed':blocked.add(coin);unknown.append(r);return
        eq[coin]+=r['netUsd'];closed.append(r)
    for r,score in ordered:
        if not (start<=r['start'] and r['start']+horizon*H<=end):continue
        coin=r['coin']; at=r['entryTime'];settle(coin,at)
        if not math.isfinite(float(score)) or score<threshold:continue
        nsignal+=1
        if coin in blocked:nblocked+=1;continue
        if coin in active or (coin,r['start']) in chosen_slots:nactive+=1;continue
        size=v4.size(r['entry'],r['stop'],r['side'],eq[coin])
        if not size:continue
        o=r['outcomes'][str(horizon)]
        result={k:r[k] for k in ('coin','start','side','setup','stopATR','entry','entryTime','stop','target','plannedRR')}
        result.update(o,score=float(score),**size)
        if o['status']=='closed':
            result['netUsd']=size['entryNotional']*o['unitNet']
            result['feeUsd']=size['entryNotional']*o['unitFees']
            result['fundingStressUsd']=size['entryNotional']*STRESS_FUNDING
        else:result['netUsd']=None
        # OHLC intraminute exit time is a minute index; settle only at its close.
        if o.get('reason')!='time':result['exitTime']+=M
        active[coin]=result;chosen_slots.add((coin,r['start']))
    for c in COINS:settle(c,end+M)
    if active:raise ValueError('unmatured position')
    return dict(closed=closed,unknown=unknown,balances={c:None if c in blocked else eq[c] for c in COINS},
                qualified=nsignal,skippedActive=nactive,skippedBlocked=nblocked)

def metrics(results, unknown=()):
    n=len(results)+len(unknown);wins=sum(r['netUsd']>0 for r in results);tp=sum(r['reason']=='target' for r in results)
    net=sum(r['netUsd'] for r in results)
    return dict(entries=n,closed=len(results),targets=tp,stops=sum(r['reason'] in ('stop','stopGap') for r in results),
                timeExits=sum(r['reason']=='time' for r in results),wins=wins,
                losses=sum(r['netUsd']<0 for r in results),unknown=len(unknown),
                tpRate=tp/n if n else None,winRate=wins/n if n else None,tpRateWilson95=v4.wilson(tp,n),
                netUsd=None if unknown else net,confirmedNetUsd=net,
                stressNetUsd=None if unknown else net-sum(r['fundingStressUsd'] for r in results),
                meanR=mean(r['realizedR'] for r in results) if results and not unknown else None)
