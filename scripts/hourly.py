"""Append-only, finite BingX USDT forecasting experiment. No authenticated endpoints."""
import argparse
import copy
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from paper import MINUTE, sync_paper
import liquidity
from hourly_model import HOUR, VERSION, TEST, TRAIN, WINDOW, direction, forecast
from market_snapshot import BINGX, SYMBOLS, clock, fetch, number

START = int(datetime.fromisoformat('2026-12-29T02:00:00+03:00').timestamp()*1000)
END = int(datetime.fromisoformat('2026-12-29T09:00:00+03:00').timestamp()*1000)
PERIODS = range(START, END, HOUR)
META = dict(version=1, venue="BingX", instrument="USDT perpetual", model=VERSION,
            start=START, end=END, step=HOUR, symbols=list(SYMBOLS))
QUARTER = HOUR//4
LAG = 5_000  # Let the exchange finish the bar.
LEAD = 90_000  # Don't race the target open with a late publication.


def key(coin, t):
    return f"{coin}-{t}"


def empty():
    return dict(META, calls={}, results={})


def validate(state):
    if any(state[k] != v for k,v in META.items()):
        raise ValueError("Unexpected journal version, venue or window")
    for group in ('calls', 'results'):
        if not isinstance(state[group], dict):
            raise ValueError("Corrupt journal")
        for code, row in state[group].items():
            coin, t = row['coin'], row['start']
            if coin not in SYMBOLS or t not in PERIODS or code != key(coin,t):
                raise ValueError("Unexpected contract or timestamp")
            if group == 'calls':
                if not (row['asOf'] == t-HOUR <= row['issuedAt'] < t-LEAD and
                        row['direction'] in ('LONG','SHORT') and row['stats']['n'] == TEST):
                    raise ValueError("Invalid forecast cutoff")
            else:
                call = state['calls'][code]
                actual = direction(number(row['close'])-number(row['open']))
                if (row['checkedAt'] < t+HOUR+LAG or row['actual'] != actual or
                        row['hit'] != (actual == call['direction']) or row['verified15m'] != 4):
                    raise ValueError("Invalid settlement")
    return state


def parse(rows, delta, end):
    bars = {}
    for raw in rows:
        t = int(raw['time'])
        if t+delta > end:
            continue
        if t % delta or t in bars:
            raise ValueError("Duplicate or misaligned candle")
        r = {k:number(raw[k]) for k in ('open','high','low','close','volume')}
        if not (0 < r['low'] <= min(r['open'],r['close']) <=
                max(r['open'],r['close']) <= r['high'] and r['volume'] >= 0):
            raise ValueError("Invalid OHLCV")
        bars[t] = dict(time=t, **r)
    return bars


def candles(coin, delta, start, end):
    interval = {HOUR:'1h', QUARTER:'15m', MINUTE:'1m'}[delta]
    limit = (end-start)//delta
    if not (1 <= limit <= 1000):
        raise ValueError('Bad request length')
    rows = fetch(BINGX+'/openApi/swap/v3/quote/klines', symbol=coin+'-USDT',
                 interval=interval, startTime=start, endTime=end-1, limit=limit)['data']
    return parse(rows, delta, end)


def settle(call, bars, quarters, now):
    t = call['start']
    if t+HOUR+LAG > now or t not in bars:
        return None
    hourly = bars[t]
    parts = [quarters.get(t+i*QUARTER) for i in range(4)]
    if not all(parts):
        return None
    check = dict(open=parts[0]['open'], close=parts[-1]['close'],
                 high=max(p['high'] for p in parts), low=min(p['low'] for p in parts))
    # Keep pending on any mismatch. Never substitute another market.
    if any(hourly[k] != v for k,v in check.items()):
        return None
    actual = direction(hourly['close'] - hourly['open'])
    return dict(coin=call['coin'], start=t, checkedAt=now, actual=actual, verified15m=4,
                hit=actual == call['direction'], **check)


def context(market, coin, now):
    """Archive optional scanner readings without inventing backtest histories."""
    row = market.get("symbols", {}).get(coin, {})
    out = {}
    for name, age, fields in [
        ("coinglass", 2*HOUR, ("openInterestUsd","change24h","weightedFunding",
                               "liquidatedLongUsd","liquidatedShortUsd","volume24hUsd")),
        ("oiBingx", HOUR, ("usdt",)), ("fundingBingx", 12*HOUR, ("rate",))]:
        sample = row.get(name, {})
        if not isinstance(sample, dict) or type(sample.get("time")) is not int:
            continue
        if 0 <= now-sample['time'] <= age:
            values = {k:sample[k] for k in fields if type(sample.get(k)) in (int,float)}
            if values:
                out[name] = dict(time=sample['time'], **values)
    return out


def summary(journal, now):
    calls, results = journal['calls'], journal['results']
    groups = {}
    for group in ('all', *SYMBOLS, 'LONG', 'SHORT'):
        matched = [k for k,c in calls.items() if group in ('all',c['coin'],c['direction'])]
        scored = [k for k in matched if k in results]
        paired = [k for k in scored if calls[k]['previousRule'] != 'WAIT']
        groups[group] = dict(issued=len(matched), scored=len(scored),
            hits=sum(results[k]['hit'] for k in scored),
            flat=sum(results[k]['actual']=='FLAT' for k in scored),
            up=sum(results[k]['actual']=='LONG' for k in scored),
            down=sum(results[k]['actual']=='SHORT' for k in scored),
            originalN=len(paired), pairedHits=sum(results[k]['hit'] for k in paired),
            originalHits=sum(calls[k]['previousRule']==results[k]['actual'] for k in paired))
    finished = now >= END+LAG
    missing = [key(c,t) for t in PERIODS if t <= now for c in SYMBOLS if key(c,t) not in calls]
    pending = [k for k,v in calls.items() if v['start']+HOUR+LAG <= now and k not in results]
    phase = 'collecting'
    if finished:
        phase = 'incomplete' if missing or pending else 'complete'
    return dict(groups=groups, pending=pending, missing=missing, phase=phase)


def plan(state, coin, cutoff, now):
    due = [c for k,c in state['calls'].items() if c['coin']==coin
           and k not in state['results'] and c['start']+HOUR <= cutoff]
    target = cutoff+HOUR
    make = target in PERIODS and now < target-LEAD and key(coin,target) not in state['calls']
    return due, make


def calculate(coin, due, make, cutoff, now, source):
    call, records = None, {}
    if not make and not due:
        return call, records
    first = cutoff-1000*HOUR if make else min(d['start'] for d in due)
    bars = source(coin, HOUR, first, cutoff)
    if due:
        qstart = min(d['start'] for d in due)
        try:
            quarters = source(coin, QUARTER, qstart, cutoff)
        except (OSError, KeyError, ValueError, TypeError):
            quarters = {}
        for d in due:
            result = settle(d, bars, quarters, now)
            if result:
                records[key(coin,d['start'])] = result
    if make:
        try:
            n = WINDOW+TRAIN+TEST+3
            history = [bars[t] for t in range(cutoff-n*HOUR,cutoff,HOUR)]
            call = forecast(history)
        except (ValueError, KeyError):
            print(coin, 'incomplete hourly input; skipping issuance')
    return call, records


def advance(state, market, before, read_clock, source=candles):
    """All network reads precede issuance. Closed calls and results are immutable."""
    validate(state)
    out = copy.deepcopy(state)
    cutoff = min((before-LAG)//HOUR*HOUR, END)
    jobs = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for coin in SYMBOLS:
            due, make = plan(out,coin,cutoff,before)
            if make or due:
                jobs[coin] = pool.submit(calculate,coin,due,make,cutoff,before,source)
    after = read_clock() if jobs else before
    if after < before:
        raise ValueError("Exchange clock moved backwards")
    target = cutoff+HOUR
    for coin,job in jobs.items():
        try:
            call, records = job.result()
        except (ValueError, TypeError, KeyError, OSError, OverflowError) as exc:
            print(coin, 'source unavailable', type(exc).__name__)
            continue
        out['results'].update(records)
        if call and after < target-LEAD:
            out['calls'][key(coin,target)] = dict(coin=coin,start=target,issuedAt=after,
                context=context(market,coin,after), **call)
    out['summary'] = summary(out,after)
    if out != state:
        out['updatedAt'] = after
    return validate(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", help="Existing journal. Use - only for the first publication.")
    parser.add_argument("output")
    parser.add_argument("--market", type=Path)
    args = parser.parse_args()
    state = empty() if args.input == '-' else validate(json.loads(Path(args.input).read_text()))
    market = {}
    if args.market and args.market.exists():
        market = json.loads(args.market.read_text())
    # No network requests after all outstanding labels have been checked.
    if (state.get('summary',{}).get('phase') in ('complete','incomplete')
            and not state['summary']['pending'] and 'paper' in state and not state['paper']['pending']):
        out = state
    else:
        now = clock('bingx')
        out = advance(state,market,now,lambda:clock('bingx'))
        at = max(now, out.get('updatedAt',0))
        sync_paper(out,at,candles)
        at = liquidity.update(out, at, lambda: clock('bingx'), candles)
        if out != state:
            out['updatedAt'] = at
    if args.input == '-' and not out['calls']:
        raise RuntimeError("No forward forecasts issued; retry on the next run")
    Path(args.output).write_text(json.dumps(out,indent=2,allow_nan=False,sort_keys=True)+'\n')
    print("BingX H1",out['summary']['phase'],out['summary']['groups']['all'])
    print("Pending checks",out['summary']['pending'],"Missing",out['summary']['missing'])


if __name__ == '__main__':
    main()
