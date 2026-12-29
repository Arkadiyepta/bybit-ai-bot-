"""One-shot diagnostic. Python 3.9+, public HTTPS GET only. JSON stdout."""
import io
import json
import math
import time
import zipfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request, urlopen
from urllib.error import HTTPError

COINS = ('BTC', 'ETH', 'ZEC', 'SOL')
BING = 'https://open-api.bingx.com/openApi/swap/v2/'
FEEDS = {
    'Fed': 'https://www.federalreserve.gov/feeds/press_monetary.xml',
    'BBC': 'https://feeds.bbci.co.uk/news/business/rss.xml',
    'CNBC': 'https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100727362',
    'FT': 'https://www.ft.com/world?format=rss',
}


def get(url):
    req = Request(url, headers={'User-Agent': 'PublicMarketScanner/1.7'})
    with urlopen(req, timeout=7) as f:
        data = f.read(4000001)
    if len(data) > 4000000:
        raise ValueError('size')
    return data


def bing(path):
    result = json.loads(get(BING + path))
    if result['code'] != 0:
        raise ValueError('exchange')
    return result['data']


def inspect(source, coin, cut):
    if source == 'clock':
        t = int(bing('server/time')['serverTime'])
        return dict(exchangeMs=t)
    if source == 'BingX':
        book = bing(f'quote/depth?symbol={coin}-USDT&limit=1000')
        b, a = float(book['bids'][0][0]), float(book['asks'][0][0])
        if not 0 < b < a or not math.isfinite(a):
            raise ValueError('crossed')
        return dict(exchangeMs=int(book['T']), spreadBps=round(20000*(a-b)/(a+b),3))
    if source == 'Gate':
        url = ('https://api.gateio.ws/api/v4/futures/usdt/liq_orders'
               f'?contract={coin}_USDT&limit=1000&from={cut-900}&to={cut}')
        rows = json.loads(get(url))
        if not isinstance(rows,list) or len(rows)>=1000:
            raise ValueError('coverage')
        if any(x['contract']!=coin+'_USDT' or not cut-900<=int(x['time'])<=cut for x in rows):
            raise ValueError('window')
        return dict(records15m=sum(int(x['time'])<cut for x in rows),cutSeconds=cut)
    if source == 'Binance':
        symbol = coin+'USDT'
        name = symbol+'-bookDepth-2026-11-18'
        base = 'https://data.binance.vision/data/futures/um/daily/bookDepth/'
        raw = get(base+symbol+'/'+name+'.zip')
        with zipfile.ZipFile(io.BytesIO(raw)) as z, z.open(name+'.csv') as f:
            if f.readline(128).strip()!=b'timestamp,percentage,depth,notional':
                raise ValueError('archive')
        return dict(archiveBytes=len(raw))
    raw = get(FEEDS[source])
    if b'<!ENTITY' in raw.upper():
        raise ValueError('XML')
    feed = ET.fromstring(raw)
    n = len(feed.findall('.//item')) + len(feed.findall('{http://www.w3.org/2005/Atom}entry'))
    if not n:
        raise ValueError('feed')
    return dict(items=n)


def sample(job):
    source, coin, cut = job
    start = time.monotonic()
    report = dict(source=source, coin=coin)
    try:
        report.update(inspect(source, coin, cut))
        report['ok'] = True
    except Exception as exc:
        report['ok'] = False
        report['error'] = ('HTTP '+str(exc.code) if isinstance(exc,HTTPError)
                           else type(exc).__name__)
    report['receivedMs'] = int(time.time()*1000)
    report['elapsedMs'] = round((time.monotonic()-start)*1000)
    return report


def run():
    clock = sample(('clock',None,None))
    offset = None
    if clock['ok']:
        offset = round(clock['exchangeMs']-clock['receivedMs']+clock['elapsedMs']/2)
    cut = int(time.time()+(offset or 0)/1000)-60
    report = [clock]
    with ThreadPoolExecutor(4) as pool:
        for i in range(3):
            books = list(pool.map(sample,[('BingX',c,cut) for c in COINS]))
            for row in books:
                if row['ok'] and offset is not None:
                    row['estimatedAgeMs'] = row['receivedMs']+offset-row['exchangeMs']
            report.extend(books)
            if i<2:
                time.sleep(1)
        jobs = [(s,c,cut) for s in ('Gate','Binance') for c in COINS]
        report.extend(pool.map(sample,jobs+[(s,None,cut) for s in FEEDS]))
    return dict(estimatedClockOffsetMs=offset, observations=report)


if __name__ == '__main__':
    print(json.dumps(run(),allow_nan=False))
