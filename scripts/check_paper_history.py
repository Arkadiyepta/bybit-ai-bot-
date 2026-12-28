"""Reproduce the fixed eight-day comparison printed in the scanner.

Run manually from the project root. Only public last-trade candles are used.
The historical data and this report are never written to the forward journal.
"""
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from statistics import mean

import hourly_model as model
from hourly import START, HOUR, SYMBOLS, MINUTE, candles
from paper import FEE, MODEL, make_plan, performance, replay

END = START - HOUR
BEGIN = END - 8*24*HOUR
METHODS = ('control', 'limit', 'confirmation')


def confirmation(plan, rows):
    """Check up to three five-minute closes, then buy/sell at the next open."""
    d = 1 if plan['direction'] == 'LONG' else -1
    sl, level, tp = [d*plan[k] for k in ('stop', 'entry', 'target')]

    def bounds(r):
        return sorted((d*r['low'], d*r['high']))

    for n in (5, 10, 15):
        group = [bounds(r) for r in rows[n-5:n]]
        if any(low <= sl or high >= tp for low, high in group):
            return dict(status='noEntry', reason='breach')
        if min(low for low, _ in group) > level or d*rows[n-1]['close'] <= level:
            continue
        entry = rows[n]['open']
        if not level <= entry*d <= (sl+tp)/2:
            return dict(status='noEntry', reason='risk')

        def close(price, reason):
            return dict(status='closed', reason=reason, **performance(plan, entry, price))

        for r in rows[n:]:
            low, high = bounds(r)
            if not sl < r['open']*d < tp:
                return close(r['open'], 'gap')
            if low <= sl and high >= tp:
                return dict(status='ambiguous', reason='both')
            if low <= sl:
                return close(plan['stop'], 'stop')
            if high >= tp:
                return close(plan['target'], 'target')
        return close(rows[-1]['close'], 'time')
    return dict(status='noEntry', reason='noSignal')


def history(coin, step, begin, source):
    bars = {}
    batch = (900 if step == HOUR else 720)*step
    for start in range(begin, END, batch):
        end = min(start+batch, END)
        data = source(coin, step, start, end)
        if set(data) != set(range(start, end, step)):
            raise ValueError(f'Incomplete {coin} series from {start} through {end}')
        bars.update(data)
    return bars


def run(coin, source=candles):
    size = model.WINDOW + model.TRAIN + model.TEST + 3
    hours = history(coin, HOUR, BEGIN-(size+1)*HOUR, source)
    minutes = history(coin, MINUTE, BEGIN, source)
    results = []
    for t in range(BEGIN, END, HOUR):
        cutoff = t-HOUR
        inputs = [hours[u] for u in range(cutoff-size*HOUR, cutoff, HOUR)]
        f = model.forecast(inputs)
        if f['asOf'] != cutoff:
            raise ValueError('Forecast input cutoff changed')
        stamp = cutoff + MINUTE
        p = make_plan(dict(f, issuedAt=stamp, start=t, coin=coin), stamp)
        rows = [minutes[t+i*MINUTE] for i in range(60)]
        b = hours[t]
        check = (rows[0]['open'], max(x['high'] for x in rows),
                 min(x['low'] for x in rows), rows[-1]['close'])
        if (b['open'], b['high'], b['low'], b['close']) != check:
            raise ValueError(f'OHLC mismatch for {coin} at {t}')
        control = dict(status='closed', reason='time', **performance(p, b['open'], b['close']))
        results.append(dict(t=t, coin=coin, side=f['direction'], limit=replay(p, rows),
                            control=control, confirmation=confirmation(p, rows)))
    return results


def stats(rows, method):
    outcomes = [r[method] for r in rows]
    closed = [v for v in outcomes if v['status'] == 'closed']

    def average(key):
        return round(100*mean(x[key] for x in closed), 7) if closed else None

    return dict(closed=len(closed), profitable=sum(x['afterFee'] > 0 for x in closed),
                noEntry=sum(x['status'] == 'noEntry' for x in outcomes),
                ambiguous=sum(x['status'] == 'ambiguous' for x in outcomes),
                meanGrossPct=average('gross'), meanAfterFeePct=average('afterFee'),
                outcomes=dict(Counter(v['reason'] for v in outcomes)))


def report(rows):
    expected = {(c,t) for c in SYMBOLS for t in range(BEGIN, END, HOUR)}
    if len(rows) != len(expected) or {(r['coin'], r['t']) for r in rows} != expected:
        raise ValueError('Comparison must cover all hours for each contract exactly once')

    def group(part):
        return dict(hours=len(part), **{m:stats(part, m) for m in METHODS})

    split = END-24*HOUR
    return dict(venue='BingX USDT perpetual', price='last trade', simulation=True,
                startMs=BEGIN, endExclusiveMs=END, last24hStartMs=split,
                directionModel=model.VERSION, limitModel=MODEL, feeRatePerSide=FEE,
                verifiedMinutes=len(rows)*60, full=group(rows),
                first7d=group([r for r in rows if r['t'] < split]),
                last24h=group([r for r in rows if r['t'] >= split]),
                contracts={c:group([r for r in rows if r['coin'] == c]) for c in SYMBOLS})


if __name__ == '__main__':
    with ProcessPoolExecutor(max_workers=4) as pool:
        data = [row for part in pool.map(run, SYMBOLS) for row in part]
    print(json.dumps(report(data), allow_nan=False, indent=2, sort_keys=True))
