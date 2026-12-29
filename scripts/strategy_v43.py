"""v4.3: conditional paper scanner, settled funding and non-overlapping sleeves.
No exchange account access or orders. All timestamps in epoch milliseconds.
"""
from math import fsum, isfinite
from statistics import median
import hourly_model as h
import strategy_v2 as v2
import strategy_v4 as v4
from strategy_v41 import closed_h4, H, M, Q, COINS

VERSION='v4.3-oi-funding'
FUNDING_PERIOD=8*H  # verified on these contracts in the study, not a universal schedule
HOLD=(6,12)
SETUPS=('continuation','reversal','pullback')
GATES=('all','expansion','contraction')
RULES=tuple((setup,gate,n) for setup in SETUPS for gate in GATES for n in HOLD)
RISK_ATR=.55
MIN_DISTANCE=.0037
MAX_DISTANCE=.05
OI_THRESHOLD=.003
RESERVE=.0003
LEAD=90000
MIN_DEV=100
MIN_TEST=100
TARGET=.60

def prepare(coin,t,hours,quarters,oi,issued=None):
    """Plan at T-15m. OI is lagged another 15 min to allow for publication."""
    if coin not in COINS or t%H:raise ValueError('symbol or hour')
    if issued is not None and not t-Q+5000<=issued<t-LEAD:raise ValueError('outside publication window')
    v4.exact_bars(hours,t-201*H,t-H,H)
    v4.exact_bars(quarters,t-H,t-Q,Q)
    _,_,f=h.indicators(hours)
    four=closed_h4(hours)
    px=[r['close'] for r in four]
    trend=h.sign(h.ema(px,8)-h.ema(px,21))
    a=f['atr'];last=quarters[-1]['close']
    t0=t-2*Q
    pair=[oi.get(x) for x in (t0-H,t0)]
    change=pair[1]/pair[0]-1 if all(x is not None and isfinite(x) and x>0 for x in pair) else None
    return dict(coin=coin,start=t,asOf=t-Q,issuedAt=issued,atr=a,trend=trend,
                move=(last-quarters[0]['open'])/a,hi=max(q['high'] for q in quarters),
                lo=min(q['low'] for q in quarters),last=last,
                oiAt=t0,oiChange=change,volumeRef=median(r['volume'] for r in hours[-24:])/12)

def gate_ok(p,gate):
    if gate=='all':return True
    if gate not in GATES:raise ValueError('gate')
    x=p['oiChange']
    if x is None:return False
    return x>=OI_THRESHOLD if gate=='expansion' else x<=-OI_THRESHOLD

def signal(p,setup,five):
    """First matching closed M5. No score, fill or outcome from later minutes."""
    if setup not in SETUPS:raise ValueError('setup')
    t=p['start']
    if five['time'] not in range(t,t+20*M,5*M):raise ValueError('confirmation time')
    v4.exact_bars([five],five['time'],five['time']+5*M,5*M)
    if five['volume']<.75*p['volumeRef']:return None
    d=h.sign(five['close']-five['open'])
    if not d:return None
    outside=p['hi'] if d>0 else p['lo']
    inside=p['lo'] if d>0 else p['hi']
    low=min(d*five['low'],d*five['high'])
    if setup=='continuation':
        if d!=p['trend'] or d*p['move']<0 or not low<=d*outside<d*five['close']:return None
        level=outside
    elif setup=='reversal':
        if not low<d*inside<d*five['close'] or d*p['move']>0:return None
        level=inside
    else:
        if d!=p['trend'] or d*p['move']>-.10 or not low<=d*p['last']<d*five['close']:return None
        level=p['last']
    return dict(coin=p['coin'],start=t,side='LONG' if d==1 else 'SHORT',setup=setup,
                level=level,atr=p['atr'],confirmedAt=five['time']+5*M,
                entryTime=five['time']+6*M,oiChange=p['oiChange'])

def fill(s,hold,entry_open):
    """Wait a full minute after confirmation. Use only M1 open at execution."""
    e=entry_open
    if hold['time']!=s['confirmedAt'] or hold['time']+M!=s['entryTime']:raise ValueError('latency')
    if not isfinite(e) or e<=0:raise ValueError('entry price')
    d=1 if s['side']=='LONG' else -1
    if d*(hold['close']-s['level'])<0 or not 0<=d*(e-s['level'])<=.35*s['atr']:return None
    stop=v4.price(s['coin'],e-d*max(RISK_ATR*s['atr'],MIN_DISTANCE*e),-d)
    if abs(e-stop)/e>MAX_DISTANCE or min(d*hold['low'],d*hold['high'])<=d*stop:return None
    tp=v4.target_at_fill(s['coin'],s['side'],e,stop)
    if not tp:return None
    risk=-v2.pnl(s['side'],e,stop)['net']
    return dict(s,entry=e,stop=stop,target=tp,plannedRR=v2.pnl(s['side'],e,tp)['net']/risk)

def probe(p,setup,rows):
    """Historical adapter for the same signal/hold/fill operations."""
    t=p['start']
    v4.exact_bars(rows,t,t+H,M)
    for n in (5,10,15,20):
        q=rows[n-5:n]
        five=dict(time=q[0]['time'],volume=fsum(x['volume'] for x in q),**v2.aggregate(q))
        s=signal(p,setup,five)
        if s:return fill(s,rows[n],rows[n+1]['open'])
    return None

def reserve_target(e,n):
    """Fixed at entry. Reserve 3 bp per potential funding boundary on entry notional."""
    if n not in HOLD:raise ValueError('horizon')
    first=(e['entryTime']//FUNDING_PERIOD+1)*FUNDING_PERIOD
    count=len(range(first,e['start']+n*H,FUNDING_PERIOD))
    reserve=RESERVE*count
    side=e['side'];d=1 if side=='LONG' else -1
    risk=-v2.pnl(side,e['entry'],e['stop'])['net']+reserve
    fee,slip=v4.FEE,v4.SLIP
    adjusted=e['entry']*(1+d*slip)
    raw=adjusted*(2*risk+reserve+d+fee)/((d-fee)*(1-d*slip))
    tp=v4.price(e['coin'],raw,d)
    tick=10**(-v4.DECIMALS[e['coin']])
    for _ in range(3):
        gain=v2.pnl(side,e['entry'],tp)['net']-reserve
        if gain>=2*risk and tp>0:
            return dict(e,target=tp,plannedRR=gain/risk,reserve=reserve,horizon=n)
        tp=v4.price(e['coin'],tp+d*tick,d)
    raise ValueError('invalid target')

def settle(e,minutes,bad,horizon):
    if horizon not in HOLD:raise ValueError('horizon')
    d=1 if e['side']=='LONG' else -1
    stop,tp=e['stop'],e['target']
    end=e['start']+horizon*H
    for t in range(e['entryTime'],end,M):
        if t//H*H in bad or t not in minutes:
            return dict(reason='unverified',knownBy=t+M)
        r=minutes[t];op=d*r['open'];low,high=sorted((d*r['low'],d*r['high']))
        if op<=d*stop:px,why=r['open'],'stopGap'
        elif op>=d*tp:px,why=tp,'target'
        elif low<=d*stop and high>=d*tp:return dict(reason='ambiguous',knownBy=t+M)
        elif low<=d*stop:px,why=stop,'stop'
        elif high>=d*tp:px,why=tp,'target'
        else:continue
        return dict(reason=why,exit=px,exitBar=t,knownBy=t+M)
    return dict(reason='time',exit=minutes[end-M]['close'],exitBar=end-M,knownBy=end)

def cash(e,outcome,equity,funding):
    """Funding at boundary belongs to positions already open entering its minute.
    Timeout at the previous minute close excludes a subsequent settlement.
    """
    s=v4.size(e['entry'],e['stop'],e['side'],equity)
    if not s:raise ValueError('exhausted sleeve')
    if e.get('reserve',0):
        risk=-v2.pnl(e['side'],e['entry'],e['stop'])['net']+e['reserve']
        cap=min(v4.RISK_CAP,.04*equity)/risk
        scale=min(1.,cap/s['entryNotional'])
        for key in ('entryNotional','margin','quantity'):s[key]*=scale
        s['riskUsd']=risk*s['entryNotional']
    r=dict(e,**outcome,**s,status='unknown')
    if 'exit' not in outcome:return r
    pnl=v2.pnl(e['side'],e['entry'],r['exit'])
    if pnl['net']<=-.8/v4.LEVERAGE:return dict(r,reason='liquidation_uncertain')
    start=(e['entryTime']//FUNDING_PERIOD+1)*FUNDING_PERIOD
    payments=[]
    d=1 if e['side']=='LONG' else -1
    for u in range(start,r['knownBy'],FUNDING_PERIOD):
        if u not in funding:return dict(r,reason='funding_missing')
        x=funding[u]
        if x['time']!=u or not isfinite(x['rate']) or not isfinite(x['mark']) or x['mark']<=0:raise ValueError('funding')
        payments.append(-d*x['mark']*x['rate']*s['quantity'])
    before=pnl['net']*s['entryNotional']
    net=before+fsum(payments)
    return dict(r,status='closed',netUsd=net,beforeFundingUsd=before,fundingUsd=fsum(payments),
                feeUsd=s['entryNotional']*pnl['fees'],realizedR=net/s['riskUsd'],
                stressUsd=net-.0004*s['entryNotional'])

def portfolio(events,rule,funding,start,end):
    setup,gate,n=rule
    eq={c:v4.SLEEVE for c in COINS};busy={c:0 for c in COINS};blocked=set()
    out=[];skipped=missing=0
    for e in sorted(events,key=lambda x:(x['entryTime'],x['coin'])):
        if e['setup']!=setup or e['start']<start or e['start']+max(HOLD)*H>end:continue
        c=e['coin']
        if gate!='all' and e['oiChange'] is None:missing+=1;continue
        if not gate_ok(e,gate):continue
        if c in blocked or busy[c]>e['entryTime']:skipped+=1;continue
        data={k:z for k,z in e.items() if k!='outcomes'}
        r=cash(reserve_target(data,n),e['outcomes'][n],eq[c],funding[c])
        busy[c]=r['knownBy'];out.append(r)
        if r['status']!='closed':blocked.add(c)
        else:eq[c]+=r['netUsd']
    return out,dict(skipped=skipped,missingOI=missing,balances={c:None if c in blocked else eq[c] for c in COINS})

def metrics(rows):
    n=len(rows);known=sorted([r for r in rows if r['status']=='closed'],key=lambda x:x['knownBy'])
    targets=sum(r['reason']=='target' for r in known)
    full=sum(r['reason']=='target' and r['realizedR']>=2-1e-9 for r in known)
    wins=sum(r['netUsd']>0 for r in known)
    complete=n==len(known)
    balance=peak=100.;draw=0.
    for r in known:
        balance+=r['netUsd'];peak=max(peak,balance);draw=max(draw,peak-balance)
    return dict(entries=n,unknown=n-len(known),wins=wins,targets=targets,full2R=full,
                timeExits=sum(x['reason']=='time' for x in known),
                stops=sum(x['reason'] in ('stop','stopGap') for x in known),
                beyondRisk=sum(x['realizedR']<-1-1e-9 for x in known),
                winRate=wins/n if n else None,tpRate=targets/n if n else None,fullRate=full/n if n else None,
                fullWilson95=v4.wilson(full,n),closedDrawdownUsd=draw if complete else None,
                **{k:fsum(r[k] for r in known) if complete else None for k in
                   ('netUsd','feeUsd','fundingUsd','stressUsd','beforeFundingUsd')})

def select(variants):
    # Unknown outcomes cannot win selection. No test-period inputs here.
    valid=[r for r in variants if r['metrics']['entries']>=MIN_DEV and not r['metrics']['unknown']
           and not r['missingOI']]
    if not valid:return None
    def key(r):
        m=r['metrics']
        return (m['stressUsd']>0,m['fullWilson95'][0],m['netUsd'],-m['closedDrawdownUsd'])
    return max(valid,key=key)['rule']

def achieved(m):
    return bool(m['entries']>=MIN_TEST and not m['unknown'] and m['fullRate']>=TARGET
                and m['winRate']>=TARGET and m['netUsd']>0 and m['stressUsd']>0)
