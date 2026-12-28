"""Reproduce the two directional models on identical BingX hours. No historical books."""
from concurrent.futures import ProcessPoolExecutor
from statistics import mean
import json

import hourly_model as model
from hourly import candles, HOUR, MINUTE, SYMBOLS
from liquidity import SIZE, binance_hours, features
from check_paper_history import BEGIN, END, history
from paper import make_plan, replay


def paired(coin, source=candles, other=binance_hours):
    first = BEGIN-(SIZE+1)*HOUR
    hours = history(coin, HOUR, first, source)
    minutes = history(coin, MINUTE, BEGIN, source)
    external = {}
    for start in range(first, END, 900*HOUR):
        external.update(other(coin, start, min(start+900*HOUR, END)))
    extra = features([hours[t] for t in sorted(hours)], external)
    data = []
    for t in range(BEGIN, END, HOUR):
        history_end = t-HOUR
        bars = [hours[u] for u in range(history_end-SIZE*HOUR, history_end, HOUR)]
        sub = [minutes[t+i*MINUTE] for i in range(60)]
        ohlc = (sub[0]['open'], max(x['high'] for x in sub), min(x['low'] for x in sub), sub[-1]['close'])
        if ohlc != tuple(hours[t][k] for k in ('open', 'high', 'low', 'close')):
            raise ValueError(f'Inconsistent prices at {t}')
        row = dict(t=t, coin=coin, actual=model.direction(ohlc[3]-ohlc[0]))
        for name, additions in [('base', None), ('new', extra)]:
            f = model.forecast(bars, additions)
            at = history_end+MINUTE
            p = make_plan(dict(f, coin=coin, start=t, issuedAt=at), at)
            row[name] = f['direction']
            row[name+'Trade'] = replay(p, sub)
        data.append(row)
    return data


def report(rows):
    if (len(rows) != len(SYMBOLS)*((END-BEGIN)//HOUR) or
            {(r['coin'],r['t']) for r in rows} != {(c,t) for c in SYMBOLS for t in range(BEGIN,END,HOUR)}):
        raise ValueError('Missing or repeated contract hour')

    def group(part):
        value = dict(hours=len(part))
        for key, name in [('base', 'baseline'), ('new', 'withBinance')]:
            trades = [r[key+'Trade'] for r in part]
            net = [v['afterFee'] for v in trades if v['status']=='closed']
            value[name] = dict(hits=sum(r['actual']==r[key] for r in part), closed=len(net),
                               wins=sum(x>0 for x in net), meanNetPct=round(100*mean(net),7) if net else None,
                               noEntry=sum(v['status']=='noEntry' for v in trades),
                               ambiguous=sum(v['status']=='ambiguous' for v in trades))
        return value

    return dict(startMs=BEGIN, endExclusiveMs=END, historicBooks=False, simulation=True,
                reference='BingX USDT perpetual', extraFeatures='Binance USD-M H1 flow, activity, basis',
                full=group(rows), first7d=group([r for r in rows if r['t'] < END-24*HOUR]),
                last24h=group([r for r in rows if r['t'] >= END-24*HOUR]),
                contracts={s:group([r for r in rows if r['coin']==s]) for s in SYMBOLS})


if __name__ == '__main__':
    with ProcessPoolExecutor(max_workers=4) as pool:
        samples = [r for part in pool.map(paired, SYMBOLS) for r in part]
    print(json.dumps(report(samples), allow_nan=False, sort_keys=True, indent=2))
