"""Fixed-cutoff H1 directional model + separately filtered retest plan, paper only."""
import math
from decimal import Decimal
from statistics import mean
import hourly_model as h
import strategy_v2 as v2
from paper import DECIMALS

H,M=h.HOUR,60_000
Q=15*M
VERSION='h1-retest-v3.1'
TRAIN=432
SKILL=96
WINDOW=h.WINDOW
SCORE_MIN=.08
MIN_RR=1.5
MIN_TARGET=.002
FEE,SLIP=v2.FEE,v2.SLIP

def bounds(target):
    return target-(TRAIN+SKILL+WINDOW+3)*H,target-H

def evidence(t,hours,quarters,btc_h,btc_q,flow):
    # The forecast target t starts 45 min after the last known M15 close.
    bars=[hours[u] for u in range(t-(WINDOW+1)*H,t-H,H)]
    btc=[btc_h[u] for u in range(t-(WINDOW+1)*H,t-H,H)]
    q, bq=quarters[t-H],btc_q[t-H]
    x,old,f=h.indicators(bars)
    bx,_,bf=h.indicators(btc)
    a,ba=f['atr'],bf['atr']
    corr=v2.correlation(bars,btc)
    px,quote,buy=flow[t-2*H]
    typical=mean(flow[u][1] for u in range(t-26*H,t-2*H,H))
    if not (a>0 and ba>0 and quote>0 and typical>0 and 0<=buy<=quote and abs(px/f['close']-1)<.01):
        raise ValueError('bad or unsynchronized features')
    share=buy/quote
    rel=quote/typical
    drift=(q['close']-q['open'])/a
    btc_drift=(bq['close']-bq['open'])/ba
    pos=2*(q['close']-q['low'])/(q['high']-q['low'])-1 if q['high']>q['low'] else 0
    inputs=x+(math.tanh(2*drift),pos,math.tanh(q['volume']/max(bars[-1]['volume']/4,1e-12)-1),
              math.tanh(2*btc_drift)*(corr or 0),bx[1]*(corr or 0),math.tanh(5*(2*share-1)),math.tanh(math.log(rel)))
    if not all(math.isfinite(z) for z in inputs):raise ValueError('bad feature')
    return inputs,dict(atr=a,features=f,previousRule=old,correlation=corr,btcTrend=v2.trend(bf),
                       partial=q,btcPartial=bq,partialMoveATR=drift,btcMoveATR=btc_drift,
                       takerBuyShare=share,relativeTurnover=rel)

def train(samples, hours, target):
    # Labels for t+1H must be closed before target-45m. Last training label target-2H.
    x,info=samples[target]
    d=len(x); gram=[[0.]*d for _ in range(d)]; cross=[0.]*d
    for t in range(target-(TRAIN+1)*H,target-H,H):
        a=samples[t][0]; label=hours[t]
        y=h.sign(label['close']-label['open'])
        for i,z in enumerate(a):
            cross[i]+=z*y
            for j,u in enumerate(a):gram[i][j]+=z*u
    weights=h.solve(gram,cross)
    score=math.fsum(a*b for a,b in zip(x,weights))
    return score,info

def skill_at(scores,hours,target):
    ts=list(range(target-(SKILL+1)*H,target-H,H))
    signs=[h.sign(hours[t]['close']-hours[t]['open']) for t in ts]
    hits=sum(h.sign(scores[t])==y and y!=0 for t,y in zip(ts,signs))
    up=sum(y>0 for y in signs); down=sum(y<0 for y in signs)
    return dict(n=len(ts),hits=hits,alwaysLong=up,alwaysShort=down,passGate=hits>=math.ceil(.55*SKILL) and hits>max(up,down))


def apply_skill(p,skill):
    result=dict(p,shadowDirection=p['direction'],skill=skill,reasons=list(p['reasons']))
    if not skill['passGate']:
        result['direction']='WAIT'
        result['reasons'].append('weak_skill')
    return result


def price(coin,n,rounding):
    return float(Decimal(str(n)).quantize(Decimal(1).scaleb(-DECIMALS[coin]),rounding=rounding))

def reward(coin,side,entry,stop,target):
    d=1 if side=='LONG' else -1
    if not (d*(entry-stop)>0 and d*(target-entry)>0 and min(entry,stop,target)>0):return None
    gain=v2.pnl(side,entry,target)['net']; loss=-v2.pnl(side,entry,stop)['net']
    return dict(entry=entry,stop=stop,target=target,netRR=round(gain/loss,6),targetNet=gain)

def make_levels(coin,side,q,a):
    d=1 if side=='LONG' else -1
    level=q['high'] if d==1 else q['low']
    # Stop beyond level by 0.65 ATR, TP fixed before target starts.
    stop=price(coin,level-d*.65*a,'ROUND_FLOOR' if d==1 else 'ROUND_CEILING')
    tp=price(coin,level+d*1.8*a,'ROUND_FLOOR' if d==1 else 'ROUND_CEILING')
    ref=reward(coin,side,level,stop,tp)
    if ref:ref.update(trigger=level,entryLimit=price(coin,level+d*.35*a,'ROUND_FLOOR' if d==1 else 'ROUND_CEILING'))
    return ref

def plan(coin,target,score,info):
    side='LONG' if score>0 else 'SHORT' if score<0 else 'WAIT'
    flags=[]
    if abs(score)<SCORE_MIN:flags.append('weak_score')
    d=1 if side=='LONG' else -1
    if info['features']['relativeVolume']<.35 or info['relativeTurnover']<.35:flags.append('volume')
    if side!='WAIT' and coin!='BTC' and info['correlation'] is not None and abs(info['correlation'])>=.35:
        if d*info['correlation']*info['btcMoveATR']<-.20:flags.append('btc_conflict')
    if side!='WAIT' and (d*info['partialMoveATR']<-.30 or d*(2*info['takerBuyShare']-1)<-.10):
        flags.append('flow_conflict')
    ref=make_levels(coin,side,info['partial'],info['atr']) if side!='WAIT' else None
    if not ref or ref['targetNet']<MIN_TARGET or ref['netRR']<MIN_RR:flags.append('cost')
    return dict(info,coin=coin,start=target,asOf=target-45*M,modelScore=round(score,8),
                forecast=side,candidate=side,direction=side if not flags else 'WAIT',reasons=flags,reference=ref)

def replay(p,rows,until=None):
    """Fixed level, M5 breakout then M5 retest. One minute latency after close.
    No price from target hour is used in the published direction/plan.
    """
    t=p['start']; side=p['direction']
    if side=='WAIT':return dict(status='skip',reason='filters',net=0)
    if [r['time'] for r in rows]!=list(range(t,t+len(rows)*M,M)) or len(rows)>60:raise ValueError('minute series')
    final=len(rows)==60
    if not rows:return dict(status='waiting',reason='pending_confirmation')
    d=1 if side=='LONG' else -1
    r=p['reference']; level=r['trigger']; sl=r['stop']; tp=r['target']; a=p['atr']
    breakout=None
    for n in (5,10,15,20,25,30):
        if len(rows)<n:break
        q=v2.aggregate(rows[n-5:n])
        low=min(q['low']*d,q['high']*d)
        if low<=sl*d:return dict(status='noEntry',reason='invalidated_before_entry')
        if breakout is None:
            if d*(q['close']-level)>0 and d*(q['close']-q['open'])>0:breakout=n
            continue
        if d*(q['close']-level)<=0:
            breakout=None
            continue
        # This second closed candle returns to near breakout and holds it.
        if low>level*d+.10*a:continue
        i=n+1
        if len(rows)<=i:return dict(status='waiting',reason='pending_entry',confirmedAt=t+n*M)
        e=rows[i]['open']
        # The intervening minute must also hold and not breach SL; avoid retroactive fill.
        hold=rows[n]
        if min(d*hold['low'],d*hold['high'])<=sl*d or d*(hold['close']-level)<0:
            return dict(status='noEntry',reason='retest_failed')
        if not 0<=d*(e-level)<=d*(r['entryLimit']-level):
            return dict(status='noEntry',reason='chase')
        rr=reward(p['coin'],side,e,sl,tp)
        if not rr or rr['netRR']<MIN_RR or rr['targetNet']<MIN_TARGET:return dict(status='noEntry',reason='cost')
        trade=dict(entry=e,entryTime=t+i*M,confirmedAt=t+n*M,stop=sl,target=tp,breakLevel=level)
        def close(px,when,why):return dict(trade,status='closed',exit=px,exitTime=when,reason=why,**v2.pnl(side,e,px))
        for bar in rows[i:]:
            op=d*bar['open']; lo,hi=sorted((d*bar['low'],d*bar['high']))
            if op<=sl*d:return close(bar['open'],bar['time'],'stopGap')
            if op>=tp*d:return close(tp,bar['time'],'target')
            if lo<=sl*d and hi>=tp*d:return dict(trade,status='ambiguous',reason='both',uncertainAt=bar['time'])
            if lo<=sl*d:return close(sl,bar['time'],'stop')
            if hi>=tp*d:return close(tp,bar['time'],'target')
        return close(rows[-1]['close'],t+H,'time') if final else dict(trade,status='open',reason='active')
    if final or len(rows)>=32:return dict(status='noEntry',reason='noConfirmation')
    return dict(status='waiting',reason='pending_confirmation')
