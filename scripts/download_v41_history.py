"""Public historical data collection only; reuses v4's verified chunk reader."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import check_strategy_v4 as c
import strategy_v4 as v
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--start',required=True);p.add_argument('--end',required=True);p.add_argument('--cache',required=True);p.add_argument('--without-independent-m5',action='store_true')
    a=p.parse_args();start,end=map(c.stamp,(a.start,a.end))
    if end+5000>c.public_clock('bingx') or end<=start:raise ValueError('only completed history')
    def collect(coin):
        print('Downloading',coin,flush=True)
        for d in c.DELTAS:
            if a.without_independent_m5 and d==5*v.M:continue
            begin=start-(v.WINDOW+1)*v.H if d==v.H else start-v.H if d==v.Q else start
            c.download(coin,d,begin,end,a.cache)
        print('Complete',coin,flush=True)
    with ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(collect,v.COINS))
if __name__=='__main__':main()
