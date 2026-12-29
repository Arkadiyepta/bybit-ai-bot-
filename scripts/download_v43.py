"""Fetch historical public BingX price/funding data and optional Binance OI archives."""
import argparse, time, io, zipfile, csv
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone,timedelta
from pathlib import Path
from urllib.request import urlopen
import market_snapshot as market
import check_strategy_v4 as c
from strategy_v41 import M,H,COINS

def funding(coin,a,b):
    rows=market.fetch(market.BINGX+'/openApi/swap/v2/quote/fundingRate',
                      symbol=coin+'-USDT',startTime=a,endTime=b-1,limit=1000)['data']
    out=[]
    for r in rows:
        t=int(r['fundingTime']); rate=market.number(r['fundingRate']);mark=market.number(r['markPrice'])
        if r['symbol']!=coin+'-USDT' or not a<=t<b or abs(rate)>.1 or mark<=0:raise ValueError('funding row')
        out.append(dict(time=t,rate=rate,mark=mark))
    if not out or len(out)>=1000 or len({r['time'] for r in out})!=len(out):raise ValueError('funding coverage')
    return sorted(out,key=lambda r:r['time'])

def oi(coin,date):
    symbol=coin+'USDT'
    name=f'{symbol}-metrics-{date}'
    url=f'https://data.binance.vision/data/futures/um/daily/metrics/{symbol}/{name}.zip'
    with urlopen(url,timeout=12) as res:raw=res.read(2000000)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        info=z.getinfo(name+'.csv')
        if info.file_size>2000000:raise ValueError('metrics size')
        data=csv.DictReader(io.StringIO(z.read(info).decode('utf-8-sig')))
        rows=[]
        for r in data:
            t=int(datetime.fromisoformat(r['create_time']).replace(tzinfo=timezone.utc).timestamp()*1000)
            n=market.number(r['sum_open_interest'])
            if r['symbol']!=symbol:raise ValueError('metrics')
            if n<=0:continue
            rows.append(dict(time=t,oi=n))
        return rows

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kind',choices=['prices','funding','oi','m15'])
    parser.add_argument('cache',type=Path)
    parser.add_argument('start',type=c.stamp);parser.add_argument('end',type=c.stamp)
    args=parser.parse_args();a,b=args.start,args.end
    if not a<b<=c.public_clock('bingx')-5000:raise ValueError('closed windows only')
    folder=args.cache;folder.mkdir(parents=True,exist_ok=True)
    def collect(coin):
        if args.kind in ('prices','m15'):
            for delta in ((H,M) if args.kind=='prices' else (15*M,)):
                c.download(coin,delta,a-(201*H if delta==H else H),b,folder)
            print('price complete',coin,flush=True)
            return
        step=14*24*H if args.kind=='funding' else 24*H
        for t in range(a if args.kind=='funding' else a//step*step,b,step):
            end=min(b,t+step);path=folder/f'{coin}-{t}-{end}.json'
            if path.exists():continue
            for attempt in range(3):
                try:
                    rows=funding(coin,t,end) if args.kind=='funding' else oi(coin,datetime.fromtimestamp(t/1000,timezone.utc).date())
                    c.write(path,rows);break
                except (OSError,ValueError,KeyError,zipfile.BadZipFile):
                    if attempt==2:
                        if args.kind=='oi':print('missing',coin,t,flush=True)
                        else:raise
                    time.sleep(2**attempt)
            time.sleep(.35)
        print('complete',args.kind,coin,flush=True)
    with ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(collect,COINS))
if __name__=='__main__':main()
