"""Chronological diagnostic on the same inspected historical data. No order placement."""
import argparse
from pathlib import Path
import check_strategy_v43 as c
import strategy_v43 as v
from check_strategy_v4 import write

STEP=14*24*v.H

def walk(events,funding,start,end):
    periods=[]; trades=[]; balance={coin:25. for coin in v.COINS}
    for cutoff in range(start+3*STEP,end,STEP):
        until=min(end,cutoff+STEP)
        pool=[]
        # Full settlement horizon, plus 15-minute decision lag, before selecting.
        for rule in v.RULES:
            rows,details=v.portfolio(events,rule,funding,start,cutoff-v.Q)
            pool.append(dict(rule=rule,metrics=v.metrics(rows),missingOI=details['missingOI']))
        choice=v.select(pool)
        record=dict(start=c.iso(cutoff),endExclusive=c.iso(until),eligibleRules=sum(
            x['metrics']['entries']>=v.MIN_DEV and not x['metrics']['unknown'] and not x['missingOI'] for x in pool),
            choice=choice)
        periods.append(record)
        if choice is None:continue
        record['training']=next(x['metrics'] for x in pool if x['rule']==choice)
        # Compare the selected research rule even if it failed the 60% goal.
        # Leave the final 11 plan slots unissued to avoid overlapping folds.
        rows,_=v.portfolio(events,choice,funding,cutoff,until)
        fold=[]
        for r in rows:
            coin=r['coin']
            if balance[coin] is None:continue
            if r['status']!='closed':
                balance[coin]=None
                fold.append(r)
                continue
            e={k:r[k] for k in ('coin','side','setup','entry','stop','target','start','entryTime','reserve','horizon','plannedRR','oiChange')}
            outcome={k:r[k] for k in ('exit','exitBar','knownBy','reason')}
            row=v.cash(e,outcome,balance[coin],funding[coin])
            if row['status']=='closed':balance[coin]+=row['netUsd']
            else:balance[coin]=None
            fold.append(row)
        record['test']=v.metrics(fold);trades.extend(fold)
    return dict(periods=periods,balances=balance,metrics=v.metrics(trades),
                passed=v.achieved(v.metrics(trades)),productionApproved=False,trades=trades)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path);parser.add_argument('output',type=Path)
    args=parser.parse_args();root=args.root
    f={coin:c.load_aux(root/'fund43',coin,'funding',c.A,c.D) for coin in v.COINS}
    events=[]
    for a,b,name in ((c.A,c.B,'new43'),(c.B,c.C,'v41-independent'),(c.C,c.D,'v4-candle-cache')):
        e,_=c.collect(root/name,root/'oi43',a,b)
        events.extend(e)
    report=walk(events,f,c.A,c.D);write(args.output,report)
    print(report['metrics'])
if __name__=='__main__':main()
