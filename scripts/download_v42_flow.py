"""Public Binance USD-M historical taker-volume candles, no authentication."""
import argparse,time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import market_snapshot as m
import check_strategy_v4 as c
import strategy_v4 as v4
D={v4.H:'1h',v4.Q:'15m'}
def collect(coin,delta,start,end,cache):
    for a in range(start,end,1000*delta):
        b=min(a+1000*delta,end);p=cache/f'{coin}-{delta}-{a}-{b}.json'
        if p.exists():continue
        for attempt in range(3):
            try:
                raw=m.fetch(m.BINANCE+'/fapi/v1/klines',symbol=coin+'USDT',interval=D[delta],startTime=a,endTime=b-1,limit=(b-a)//delta)
                mapped={}
                for x in raw:
                    t=int(x[0]);close,quote,buy=map(m.number,(x[4],x[7],x[10]))
                    if t in mapped or int(x[6])!=t+delta-1 or not (close>0 and quote>0 and 0<=buy<=quote):
                        raise ValueError('bad flow candle')
                    mapped[t]=dict(time=t,close=close,quote=quote,buy=buy)
                if set(mapped)!=set(range(a,b,delta)):raise ValueError('flow timestamps incomplete')
                c.write(p,[mapped[t] for t in range(a,b,delta)]);break
            except (OSError,ValueError,TypeError,KeyError,IndexError) as err:
                if attempt==2:raise RuntimeError(f'{coin} {D[delta]} {a}–{b}') from err
                time.sleep(2**attempt)
        time.sleep(.25)
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--start',required=True);p.add_argument('--end',required=True);p.add_argument('--cache',required=True)
    a=p.parse_args();start,end=map(c.stamp,(a.start,a.end));cache=Path(a.cache);cache.mkdir(parents=True,exist_ok=True)
    if end+5000>c.public_clock('binance'):raise ValueError('only completed history')
    def coin(cn):
        for d in D:collect(cn,d,start-26*v4.H,end,cache)
        print('Flow complete',cn,flush=True)
    with ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(coin,v4.COINS))
if __name__=='__main__':main()
