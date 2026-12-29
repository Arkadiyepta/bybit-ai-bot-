"""Forward-only 100 USDT paper accounts, 10x, cost-adjusted >=2R. No order placement."""
import argparse, copy, hashlib, json, math
from pathlib import Path
import strategy_v3 as v
import strategy_v3_run as live
import strategy_v2 as v2
import strategy_v2_run as checks
import market_snapshot as market

H=v.H
VERSION='rr2-100-10x-v1'
START=1798538400000  # 29 December 2026 13:00 Moscow
END=1798556400000    # 18:00 Moscow
COINS=tuple(live.SYMBOLS)
TRACKS=('filtered','research')
LEVERAGE=10
INITIAL=100.0
SLEEVE=INITIAL/len(COINS)
RISK=1.0
MARGIN_SHARE=.8  # per 25 USDT sleeve: initial cap 20 USDT margin
STOP_MAX=.05     # reject wide stops at 10x; liquidation is not modeled

def fingerprint(p):
    return hashlib.sha256(json.dumps(p,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()).hexdigest()

def target_for(p):
    side=p['forecast']; r=p.get('reference')
    if side not in ('LONG','SHORT') or not r:return None
    d=1 if side=='LONG' else -1
    e,s,trigger=r['entryLimit'],r['stop'],r['trigger']
    if not (min(e,s,trigger)>0 and d*(e-trigger)>=0 and d*(trigger-s)>0 and abs(e-s)/e<=STOP_MAX):return None
    # pnl is affine in exit price. Solve for after-cost reward at the worst
    # permitted entry, then round outward to a valid price tick.
    risk=-v2.pnl(side,e,s)['net']
    fee,slip=v2.FEE,v2.SLIP
    adjusted=e*(1+d*slip)
    raw=adjusted*(2*risk+d+fee)/((d-fee)*(1-d*slip))
    if not math.isfinite(raw) or raw<=0:return None
    tp=v.price(p['coin'],raw,'ROUND_CEILING' if d==1 else 'ROUND_FLOOR')
    tick=10**(-v.DECIMALS[p['coin']])
    for _ in range(3):
        gain=v2.pnl(side,e,tp)['net']
        if gain>=2*risk and d*(tp-e)>0:
            return dict(trigger=trigger,entryLimit=e,stop=s,target=tp,worstNetRR=gain/risk)
        tp=v.price(p['coin'],tp+d*tick,'ROUND_CEILING' if d==1 else 'ROUND_FLOOR')
        if tp<=0:return None
    return None

def empty():
    return dict(version=VERSION,start=START,end=END,initial=INITIAL,leverage=LEVERAGE,
                riskCap=RISK,marginShare=MARGIN_SHARE,fee=v2.FEE,slip=v2.SLIP,
                calls={},results={})

def make_plan(p,now):
    if not START<=p['start']<END or not p['issuedAt']<=now<p['start']-live.LEAD:
        raise ValueError('late or outside experiment')
    ref=target_for(p)
    raw=p['forecast'] if ref else 'WAIT'
    filtered=p['direction'] if ref else 'WAIT'
    if filtered not in (raw,'WAIT'):raise ValueError('side mismatch')
    return dict(coin=p['coin'],start=p['start'],issuedAt=now,sourceIssuedAt=p['issuedAt'],
                sourceSha256=fingerprint(p),forecast=p['forecast'],atr=p['atr'],reference=ref,
                filtered=filtered,research=raw,reasons=p['reasons'])

def balance_before(state,coin,track,t):
    eq=SLEEVE
    for k,p in sorted(state['calls'].items(),key=lambda kv:kv[1]['start']):
        if p['coin']!=coin or p['start']>=t:continue
        pos=state['results'].get(k,{}).get(track)
        if pos is None:return None,'pending_prior'
        if pos['status'] in ('ambiguous','blocked','liquidation_uncertain'):
            return None,'uncertain_prior'
        eq+=pos.get('netUsd',0)
    return max(0,eq),None

def simulate(p,rows,track,equity,block):
    side=p[track]
    if side=='WAIT':return dict(status='skip',reason='filters',netUsd=0)
    if block:return dict(status='blocked',reason=block)
    if equity<=0:return dict(status='skip',reason='depleted',netUsd=0)
    pos=v.replay(dict(p,direction=side),rows)
    if 'entry' not in pos:return dict(pos,netUsd=0)
    e=pos['entry']; ref=p['reference']; sl=ref['stop']; tp=ref['target']
    risk=-v2.pnl(side,e,sl)['net']; gain=v2.pnl(side,e,tp)['net']
    if risk<=0 or gain<2*risk:return dict(status='noEntry',reason='rr_below_2',netUsd=0)
    if abs(e-sl)/e>STOP_MAX:return dict(status='noEntry',reason='wide_stop',netUsd=0)
    adjusted=e*(1+(1 if side=='LONG' else -1)*v2.SLIP)
    notional=min(RISK/risk,(equity*.04)/risk,equity*MARGIN_SHARE*LEVERAGE)
    margin=notional/LEVERAGE
    pos.update(quantity=notional/adjusted,entryNotional=notional,margin=margin,
               riskUsd=notional*risk,targetUsd=notional*gain,plannedRR=gain/risk)
    if pos['status']=='closed':
        net=pos['net']*notional
        # A gap could exceed the isolated margin; do not pretend to know the fill/liquidation.
        if net<=-.8*margin:
            return dict(pos,status='liquidation_uncertain',reason='gap_liquidation_unknown')
        pos.update(netUsd=net,feeUsd=pos['fees']*notional,realizedR=net/pos['riskUsd'])
    return pos

def summary(state,now):
    done=max(0,min((now//H*H-START)//H,(END-START)//H))*len(COINS)
    out={}
    for track in TRACKS:
        rows=[r[track] for r in state['results'].values()]
        trades=[r for r in rows if r['status']=='closed']
        uncertain=sum(r['status'] in ('ambiguous','liquidation_uncertain') for r in rows)
        net=math.fsum(r['netUsd'] for r in trades)
        out[track]=dict(initial=INITIAL,balance=None if uncertain else INITIAL+net,confirmedNet=net,
                        published=len(state['calls']),verified=len(rows),
                        missing=max(0,done-sum(p['start']<now//H*H for p in state['calls'].values())),
                        pending=sum(p['start']+H+5000<=now and k not in state['results'] for k,p in state['calls'].items()),
                        trades=len(trades),wins=sum(r['netUsd']>0 for r in trades),
                        losses=sum(r['netUsd']<0 for r in trades),targets=sum(r['reason']=='target' for r in trades),
                        skips=sum(r['status']=='skip' for r in rows),noEntry=sum(r['status']=='noEntry' for r in rows),
                        ambiguous=uncertain,blocked=sum(r['status']=='blocked' for r in rows),
                        meanR=math.fsum(r['realizedR'] for r in trades)/len(trades) if trades else None,
                        totalFees=math.fsum(r['feeUsd'] for r in trades))
    return out

def validate(s,source=None):
    base=empty()
    for k in ('version','start','end','initial','leverage','riskCap','marginShare','fee','slip'):
        if s[k]!=base[k]:raise ValueError('changed experiment settings')
    for k,p in s['calls'].items():
        if k!=live.key(p['coin'],p['start']) or p['coin'] not in COINS or p['start']%H or not START<=p['start']<END or not p['sourceIssuedAt']<=p['issuedAt']<p['start']-live.LEAD:
            raise ValueError('invalid plan')
        if source is not None and (k not in source['calls'] or fingerprint(source['calls'][k])!=p['sourceSha256']):
            raise ValueError('source record changed')
    for k,r in s['results'].items():
        if k not in s['calls'] or r['verifiedAt']<s['calls'][k]['start']+H or r['verifiedMinutes']!=60 or r['verified5m']!=12 or r['verified15m']!=4:
            raise ValueError('invalid result')
    return s

def advance(previous,source,now):
    s=copy.deepcopy(previous) if previous else empty()
    validate(s,source)
    for k,p in source['calls'].items():
        if k not in s['calls'] and START<=p['start']<END and p['issuedAt']<=now<p['start']-live.LEAD:
            s['calls'][k]=make_plan(p,now)
    # Complete in chronological order for each sleeve. Prior missing data may recover.
    for k,p in sorted(s['calls'].items(),key=lambda kv:(kv[1]['start'],kv[1]['coin'])):
        if k in s['results'] or p['start']+H+5000>now:continue
        accounts={track:balance_before(s,p['coin'],track,p['start']) for track in TRACKS}
        if any(reason=='pending_prior' for eq,reason in accounts.values()):continue
        data=market.optional(checks.completed,p['coin'],p['start'])
        if data is None:continue
        h,rows,_=data
        try:
            r={track:simulate(p,rows,track,*accounts[track]) for track in TRACKS}
        except (ValueError,TypeError,KeyError,ArithmeticError):continue
        s['results'][k]=dict(r,verifiedAt=market.clock('bingx'),verifiedMinutes=60,verified5m=12,verified15m=4,
                             actual=v.h.direction(h['close']-h['open']))
    s['summary']=summary(s,now)
    if s!=previous:s['updatedAt']=market.clock('bingx')
    return validate(s,source)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('previous');parser.add_argument('output');parser.add_argument('--source',required=True)
    args=parser.parse_args()
    prior=None if args.previous=='-' else json.loads(Path(args.previous).read_text())
    source=json.loads(Path(args.source).read_text())
    new=advance(prior,source,market.clock('bingx'))
    Path(args.output).write_text(json.dumps(new,ensure_ascii=False,allow_nan=False,indent=2,sort_keys=True)+'\n')
    print(new['summary'])

if __name__=='__main__':main()
