"""Forward-only diagnostics. Never submit/cancel orders or rewrite the control plans."""
from concurrent.futures import ThreadPoolExecutor
from math import tanh, log, isfinite
from statistics import mean

import hourly_model as model
from hourly_model import HOUR
from market_snapshot import BINGX, BINANCE, fetch, number, optional

SIZE = model.WINDOW + model.TRAIN + model.TEST + 3
POLICY = 'depth-1'
LEAD = 90_000
MAX_AGE = 60_000
BAND = 0.001


def book(data):
    """Sum base quantity × price on both sides within ten bps of the midpoint."""
    bids, asks = [], []
    for name, levels, sign in [('bids', bids, -1), ('asks', asks, 1)]:
        for px, qty in data[name]:
            price, size = number(px), number(qty)
            if price <= 0 or size <= 0 or (levels and sign*(price-levels[-1][0]) <= 0):
                raise ValueError('Bad or unordered depth')
            levels.append((price, size))
    bid, ask = bids[0][0], asks[0][0]
    mid = (bid+ask)/2
    if bid >= ask or not isfinite(mid):
        raise ValueError('Crossed book')
    lower, upper = mid*(1-BAND), mid*(1+BAND)
    if bids[-1][0] > lower or asks[-1][0] < upper:
        raise ValueError('Insufficient depth coverage')
    buy = number(sum(p*q for p,q in bids if p >= lower))
    sell = number(sum(p*q for p,q in asks if p <= upper))
    return dict(time=int(data['T']), bid=bid, ask=ask, spreadBps=round(10000*(ask-bid)/mid, 6),
                bidUsdt=round(buy, 2), askUsdt=round(sell, 2))


def current_book(coin):
    return book(fetch(BINGX+'/openApi/swap/v2/quote/depth', symbol=coin+'-USDT', limit=1000)['data'])


def binance_hours(coin, start, end):
    rows = fetch(BINANCE+'/fapi/v1/klines', symbol=coin+'USDT', interval='1h',
                 startTime=start, endTime=end-1, limit=(end-start)//HOUR)
    return parse_flow(rows, start, end)


def parse_flow(rows, start, end):
    out = {}
    for row in rows:
        t = int(row[0])
        if t in out or int(row[6]) != t+HOUR-1:
            raise ValueError('Bad candle timestamp')
        close, quote, taker = map(number, (row[4], row[7], row[10]))
        if close <= 0 or quote <= 0 or not 0 <= taker <= quote:
            raise ValueError('Invalid turnover or taker buy value')
        out[t] = (close, quote, taker)
    if set(out) != set(range(start, end, HOUR)):
        raise ValueError('Incomplete time series')
    return out


def features(bars, external):
    """Only synchronous, closed bars. Take the trailing 24h excluding the current hour."""
    extra = {}
    for r in bars[24:]:
        t = r['time']
        close, quote, buy = external[t]
        relative = quote/mean(external[u][1] for u in range(t-24*HOUR, t, HOUR))
        share = buy/quote
        gap = r['close']/close-1
        extra[t] = dict(flow=tanh(5*(2*share-1)), activity=tanh(log(relative)), basis=tanh(1000*gap))
    return extra


def comparison(coin, call, source):
    end = call['asOf']
    begin = end-SIZE*HOUR
    rows = source(coin, HOUR, begin, end)
    bars = [rows[t] for t in range(begin, end, HOUR)]
    external = binance_hours(coin, begin, end)
    # A revision of the original input must not be used as if it were the initial sample.
    old = model.forecast(bars)
    for k in ('direction', 'score', 'stats', 'features', 'asOf'):
        if old[k] != call[k]:
            raise ValueError('BingX forecast input changed')
    alt = model.forecast(bars, features(bars, external))
    t = end-HOUR
    px, quote, buy = external[t]
    return dict(asOf=end, quoteUsdt=quote, takerBuyUsdt=buy, takerSellUsdt=round(quote-buy, 8),
                close=px, buyShare=round(buy/quote, 7), direction=alt['direction'],
                hits=alt['stats']['correct'], n=model.TEST)


def review(journal, k):
    """Only a verified body and finalized replay can supply a financial label."""
    result = journal['results'].get(k)
    if not result:
        return None
    pos = journal['positions'].get(k, {})
    if k in journal['plans'] and not pos.get('final'):
        return None
    negative = pos.get('status') == 'closed' and pos['afterFee'] < 0
    return dict(miss=not result['hit'], loss=negative,
                feeOnly=negative and pos['gross'] >= 0, outcome=pos.get('reason', 'noPlan'),
                closedAt=result['start']+HOUR, checkedAt=max(result['checkedAt'], pos.get('checkedAt', 0)))


def assess(journal, k, snapshot, at):
    """After a missed H1 or negative net result, shadow-test tighter entry conditions."""
    p = journal['plans'][k]
    if not (p['plannedAt'] <= at < p['start']-LEAD and 0 <= at-snapshot['time'] <= MAX_AGE):
        raise ValueError('Unusable book time')
    previous = p['start']-2*HOUR
    key = p['coin']+'-'+str(previous)
    last = journal['quality']['reviews'].get(key)
    if last and last['checkedAt'] > at:
        raise ValueError('Result not yet observable')
    causes = [v for v in ('miss','loss') if last and last[v]]
    mode = 'strict' if causes else 'base'
    if previous >= journal['start'] and last is None:
        # Retry while there is time. A stale/absent outcome never counts as a win.
        raise ValueError('Previous result not verified yet')
    risk = abs(p['entry']-p['stop'])
    depth = min(snapshot['bidUsdt'], snapshot['askUsdt'])
    other = max(snapshot['bidUsdt'], snapshot['askUsdt'])
    flags = []
    if snapshot['ask']-snapshot['bid'] > risk*0.1:
        flags.append('spread')
    if depth <= 0 or depth*5 < other:
        flags.append('depth')
    if journal['calls'][k]['features']['relativeVolume'] < .5:
        flags.append('volume')
    decision = 'skip' if mode == 'strict' and flags else 'keep'
    return dict(at=at, book=snapshot, previous=previous if previous >= journal['start'] else None,
                mode=mode, triggers=causes, flags=flags, decision=decision)


def counts(journal):
    q = journal['quality']
    pairs = [k for k in q['alternatives'] if k in journal['results']]
    def hit(k):
        return q['alternatives'][k]['direction'] == journal['results'][k]['actual']
    checks = q['checks']
    comparable = [k for k,v in checks.items() if v['decision'] in ('keep','skip')
                  and journal['positions'].get(k,{}).get('final')
                  and journal['positions'][k]['status'] in ('closed','noEntry')]
    trades = {k:journal['positions'][k]['afterFee'] for k in comparable
              if journal['positions'][k]['status']=='closed'}
    excluded = [v for k,v in trades.items() if checks[k]['decision']=='skip']
    kept = [v for k,v in trades.items() if checks[k]['decision']=='keep']
    n = len(comparable)
    return dict(paired=len(pairs), baselineHits=sum(journal['results'][k]['hit'] for k in pairs),
                alternativeHits=sum(hit(k) for k in pairs), strict=sum(v['mode']=='strict' for v in checks.values()),
                skipped=sum(v['decision']=='skip' for v in checks.values()),
                missing=sum(k not in checks for k in journal['plans']),
                avoidedLosses=sum(v < 0 for v in excluded), missedWins=sum(v > 0 for v in excluded),
                comparable=n, baselineTrades=len(trades), keptTrades=len(kept),
                baselinePerPlan=round(sum(trades.values())/n, 10) if n else None,
                filteredPerPlan=round(sum(kept)/n, 10) if n else None)


def update(journal, before, read_clock, source, depth=current_book, alternative=comparison):
    """Store evidence separately, with its own timestamp even for pre-existing plans."""
    q = journal.setdefault('quality', dict(version=POLICY, reviews={}, checks={}, alternatives={}))
    if q['version'] != POLICY:
        raise ValueError('Unknown policy')
    for k in journal['results']:
        item = review(journal, k)
        if item:
            if q['reviews'].setdefault(k, item) != item:
                raise ValueError('Changed verified outcome')
    jobs = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for k,p in journal['plans'].items():
            if not p['plannedAt'] <= before < p['start']-LEAD:
                continue
            if k not in q['checks']:
                jobs[k,'checks'] = pool.submit(optional, depth, p['coin'])
            if k not in q['alternatives']:
                jobs[k,'alternatives'] = pool.submit(optional, alternative, p['coin'], journal['calls'][k], source)
    at = optional(read_clock) if jobs else before
    for (k,name),job in jobs.items():
        p = journal['plans'][k]
        data = job.result()
        if data is None or at is None or not before <= at < p['start']-LEAD:
            print(p['coin'], name, 'unavailable or late')
            continue
        if name == 'checks':
            evaluated = optional(assess, journal, k, data, at)
            if evaluated:
                q[name][k] = evaluated
        elif data['asOf'] == p['start']-HOUR:
            q[name][k] = dict(data, at=at)
    q['summary'] = counts(journal)
    return max(before, at or before)
