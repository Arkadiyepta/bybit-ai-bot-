"""A separate pre-committed limit plan and minute replay. No order placement."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, ROUND_HALF_UP

from hourly_model import HOUR

MINUTE = 60_000
# BingX public /openApi/swap/v2/quote/contracts, checked 2026-12-29.
# Freeze the test convention for all seven hours, including both taker fees.
DECIMALS = dict(BTC=1, ETH=2, ZEC=2, SOL=3)
FEE = 0.0005
MODEL = "limit15-atr14-v1"


def make_plan(call, stamp):
    """Use only the original H1 forecast and information known before opening."""
    start = call['start']
    if not call['issuedAt'] <= stamp < start-90_000:
        raise ValueError('Late plan')
    tick = Decimal(1).scaleb(-DECIMALS[call['coin']])
    price = Decimal(str(call['features']['close']))
    atr = Decimal(str(call['features']['atr']))
    step = (atr / 2).quantize(tick, rounding=ROUND_HALF_UP)
    if not price.is_finite() or not step.is_finite() or price != price.quantize(tick):
        raise ValueError('Check contract precision')
    if step <= 0 or price <= step*2 or call['direction'] not in ('LONG','SHORT'):
        raise ValueError('Unsupported price or direction')
    move = step if call['direction']=='LONG' else -step
    return dict(model=MODEL,coin=call['coin'],start=start,direction=call['direction'],
                plannedAt=stamp,entry=float(price),stop=float(price-move),target=float(price+2*move),
                expires=start+15*MINUTE,deadline=start+HOUR,fee=FEE)


def performance(plan, entry, exit_price):
    side = 1 if plan['direction']=='LONG' else -1
    gross = side*(exit_price-entry)/entry
    costs = plan['fee']*(entry+exit_price)/entry
    return dict(gross=round(gross,10),fees=round(costs,10),afterFee=round(gross-costs,10))


def replay(plan, rows):
    """Rows are consecutive, complete minutes. Without an unambiguous exit no return is scored."""
    if len(rows)>60 or any(r['time']!=plan['start']+i*MINUTE for i,r in enumerate(rows)):
        raise ValueError('Non-contiguous minutes')
    d = 1 if plan['direction']=='LONG' else -1
    limit, sl, tp = [d*plan[k] for k in ('entry','stop','target')]
    trade = dict(status='waiting',touchOnly=False)

    def close(price, at, reason):
        return dict(trade,status='closed',exitPrice=price,exitTime=at,reason=reason,
                    **performance(plan,trade['entryPrice'],price))

    for row in rows:
        t = row['time']
        o = d*row['open']
        lo,hi = sorted([d*row['low'],d*row['high']])
        crossed_inside = False
        if trade['status']=='waiting':
            if t==plan['start'] and not sl < o < tp:
                return dict(trade,status='noEntry',reason='outside')
            if t>=plan['expires']:
                return dict(trade,status='noEntry',reason='expired')
            if lo==limit:
                trade['touchOnly']=True
            # A trade at the limit alone does not establish a fill. Require a
            # strict trade-through. At a better opening price use that price.
            if lo>=limit:
                continue
            if o<=sl:  # an already resting limit was jumped along with its stop
                return dict(trade,status='ambiguous',reason='gap',uncertainAt=t)
            crossed_inside = o>=limit
            trade = dict(status='open',entryPrice=plan['entry'] if crossed_inside else row['open'],
                         entryTime=t,entryAtOpen=not crossed_inside,touchOnly=False)
        if not crossed_inside:
            if o<=sl:
                return close(row['open'],t,'stopGap' if o<sl else 'stop')
            if o>=tp:
                return close(row['open'],t,'targetGap' if o>tp else 'target')
        # In a limit-fill minute the high may be BEFORE the fill. If the
        # minute ends at/above TP, it necessarily reached TP after entry too.
        if lo<=sl and hi>=tp:
            return dict(trade,status='ambiguous',reason='both',uncertainAt=t)
        if crossed_inside and hi>=tp and d*row['close']<tp:
            return dict(trade,status='ambiguous',reason='entryTarget',uncertainAt=t)
        if lo<=sl:
            return close(plan['stop'],t,'stop')
        if hi>=tp:
            return close(plan['target'],t,'target')
    if len(rows)>=15 and trade['status']=='waiting':
        return dict(trade,status='noEntry',reason='expired')
    if len(rows)==60 and trade['status']=='open':
        return close(rows[-1]['close'],plan['deadline'],'time')
    return trade


def sync_paper(journal, now, source):
    """Add new plans; never backfill a plan for a candle already in progress."""
    plans = journal.setdefault('plans',{})
    positions = journal.setdefault('positions',{})
    for k,p in plans.items():
        if p!=make_plan(journal['calls'][k],p['plannedAt']):
            raise ValueError('Plan changed')
    for k,call in journal['calls'].items():
        if k not in plans and call['issuedAt']<=now<call['start']-90_000:
            plans[k]=make_plan(call,now)
    # Fetch a contiguous block per coin, even when several checks are due.
    until=(now-5000)//MINUTE*MINUTE
    batches={}
    for k,p in plans.items():
        if positions.get(k,{}).get('final'):
            continue
        finish=min(p['deadline'],until)
        if finish<=p['start'] or (finish==positions.get(k,{}).get('through') and k not in journal['results']):
            continue
        batches.setdefault(p['coin'],[]).append((k,p,finish))
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs={coin:pool.submit(source,coin,MINUTE,min(x[1]['start'] for x in work),max(x[2] for x in work))
              for coin,work in batches.items()}
        for coin,job in jobs.items():
            try:
                minutes=job.result()
            except (ValueError,TypeError,KeyError,OSError,OverflowError) as exc:
                print(coin,'minute data unavailable',type(exc).__name__)
                continue
            for k,p,finish in batches[coin]:
                if finish<positions.get(k,{}).get('through',0):
                    continue
                rows=[minutes.get(t) for t in range(p['start'],finish,MINUTE)]
                if not all(rows):
                    continue
                result=journal['results'].get(k)
                final=finish==p['deadline']
                if final:
                    # Do not settle on an incomplete or inconsistent feed.
                    actual=dict(open=rows[0]['open'],close=rows[-1]['close'],
                                high=max(a['high'] for a in rows), low=min(a['low'] for a in rows))
                    if not result or any(result[f]!=v for f,v in actual.items()):
                        continue
                trade=replay(p,rows)
                positions[k]=dict(trade,final=final,through=finish,checkedAt=now,minutes=len(rows))
    checked=[v for v in positions.values() if v['final']]
    closed=[v for v in checked if v['status']=='closed']
    pending=[k for k,p in plans.items() if p['deadline']+5000<=now and not positions.get(k,{}).get('final')]
    paper=dict(planned=len(plans),checked=len(checked),closed=len(closed),
               wins=sum(v['afterFee']>0 for v in closed),
               losses=sum(v['afterFee']<0 for v in closed),
               noEntry=sum(v['status']=='noEntry' for v in checked),
               ambiguous=sum(v['status']=='ambiguous' for v in checked),
               meanAfterFee=(round(sum(v['afterFee'] for v in closed)/len(closed),10) if closed else None),
               pending=pending,missing=[k for k,c in journal['calls'].items() if k not in plans and c['start']<=now])
    journal['paper']=paper
