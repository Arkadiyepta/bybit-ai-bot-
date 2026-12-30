#!/usr/bin/env python3
"""Read-only, bounded shadow test of accumulated trends on every eligible pair.
No Telegram, no credentials, no trading, no mutation of the running scanner.
5/15/30 min trend candidates; same strict 30s trade+book confirmation.
"""
import argparse,asyncio,collections,importlib.util,json,math,os,statistics,sys,time
from pathlib import Path
MAJORS={'BTC-USDT','ETH-USDT'}
WINS=((300,.35,.60),(900,.60,1.00),(1800,1.00,1.40))
COOLDOWN=600
FOLLOW=30
def now():return time.time_ns()//1_000_000

class Trend:
    def __init__(self,symbol):
        self.symbol=symbol;self.samples=collections.deque();self.last_eval=-1
        self.last={};self.armed={'UP':True,'DOWN':True}
    def update(self,ts,mid):
        if not (math.isfinite(mid) and mid>0):return False
        if self.samples and ts<=self.samples[-1][0]:return False
        if self.samples and ts-self.samples[-1][0]>20_000:
            self.samples.clear();self.armed={'UP':True,'DOWN':True}
        if not self.samples or ts-self.samples[-1][0]>=5000:self.samples.append((ts,mid))
        while self.samples and ts-self.samples[0][0]>1_810_000:self.samples.popleft()
        return True
    def anchor(self,t):
        x=next((x for x in reversed(self.samples) if x[0]<=t),None)
        return x if x and t-x[0]<=10000 else None
    def candidate(self,ts,mid):
        if not self.update(ts,mid) or ts//1000<=self.last_eval:return None
        self.last_eval=ts//1000
        recent=self.anchor(ts-60_000)
        if not recent:return None
        major=self.symbol in MAJORS
        measured=[]
        for sec,mt,at in WINS:
            base=self.anchor(ts-sec*1000)
            if base:
                th=mt if major else at
                measured.append((sec,th,base,100*(mid/base[1]-1)))
        if not measured:return None
        for direction in self.armed:
            sign=1 if direction=='UP' else -1
            if all(sign*pct<th*.5 for _,th,_,pct in measured):self.armed[direction]=True
        for sec,th,base,pct in measured:
            if abs(pct)<th:continue
            sign=1 if pct>0 else -1;direction='UP' if sign>0 else 'DOWN'
            if sign*100*(mid/recent[1]-1)<(.02 if major else .03):continue
            previous=self.last.get(direction)
            if previous:
                elapsed=(ts-previous[0])/1000
                if elapsed<COOLDOWN:continue
                if not self.armed[direction] and sign*100*(mid/previous[1]-1)<(.35 if major else .60):continue
            checkpoints=[base]
            for i in range(1,5):
                x=self.anchor(ts-sec*1000+i*sec*200)
                if x is None:break
                checkpoints.append(x)
            if len(checkpoints)!=5:continue
            prices=[x[1] for x in checkpoints]+[mid]
            if sum(sign*(b-a)>0 for a,b in zip(prices,prices[1:]))<3:continue
            values=[p for t,p in self.samples if t>=base[0]]+[mid]
            extreme=max(values) if sign>0 else min(values)
            retrace=max(0,sign*(extreme-mid)/base[1]*100)
            if retrace>min(.35,.25*abs(pct)):continue
            self.armed[direction]=False;self.last[direction]=(ts,mid)
            return dict(direction=direction,window_seconds=sec,threshold_pct=th,change_pct=round(pct,4),
                        reference_ms=base[0],reference_price=base[1],price=mid,trend_retrace_pct=round(retrace,4))
        return None

def load_scanner(path):
    spec=importlib.util.spec_from_file_location('scanner_readonly',path)
    m=importlib.util.module_from_spec(spec);sys.modules[spec.name]=m;spec.loader.exec_module(m);return m
class State:
    def __init__(self,symbol,m):
        self.symbol=symbol;self.book=m.BookTracker();self.bars=collections.deque();self.last_id=-1
        self.connected=True;self.trend=Trend(symbol);self.m=m
        self.pending=set()
    def trade(self,ts,price,qty,ident,received,maker):
        if ident<=self.last_id or not -1000<=received-ts<=2000 or not min(price,qty)>0 or not all(map(math.isfinite,(price,qty))):return
        sec=ts//1000
        if self.bars and sec<self.bars[-1].second:return
        self.last_id=ident
        if self.bars and sec-self.bars[-1].second>15:self.bars.clear()
        if self.bars and sec==self.bars[-1].second:
            b=self.bars[-1];b.price=price;b.turnover+=price*qty;b.buy+=0 if maker else price*qty;b.high=max(b.high,price);b.low=min(b.low,price)
        else:self.bars.append(self.m.Bucket(sec,price,price*qty,0 if maker else price*qty,price,price))
        while self.bars and sec-self.bars[0].second>1935:self.bars.popleft()
    def event(self,q,received):
        c=self.trend.candidate(q.ts,q.mid)
        if c is None:return
        if c['direction'] in self.pending:return
        sec=q.ts//1000
        bars=[b for b in self.bars if sec-c['window_seconds']<b.second<=sec]
        turnover=sum(b.turnover for b in bars)
        gate=('insufficient_trade_history' if not bars or bars[0].second>sec-c['window_seconds']+15 or sec-bars[-1].second>2 or turnover<=0
              else 'spread_wide' if q.spread_bps>min(12,c['threshold_pct']*25) else 'pass')
        c.update(initial_gate=gate,symbol=self.symbol,venue='BingX USDT-M',origin='trend_shadow',phase='initial',exchange_ms=q.ts,
            detected_ms=received,book_mid=q.mid,book_ts=q.ts,book_spread_bps=q.spread_bps,turnover_usdt=turnover)
        return c

async def run(m,symbols,seconds,out):
    counts=collections.Counter();seen_books=set();seen_trades=set();states={};tasks=set();started=now()
    def record(data):
        out.write(json.dumps(data,separators=(',',':'),ensure_ascii=False)+'\n');out.flush()
    async def confirm(s,e):
        try:
            await asyncio.sleep(FOLLOW)
            t=now()
            f=({'classification':'insufficient','reason':e['initial_gate']} if e['initial_gate']!='pass' else
               m.combined_followup(e,s,t) if t-e['detected_ms']<=34000 else {'classification':'expired'})
            record(dict(kind='trend_followup',symbol=s.symbol,initial_exchange_ms=e['exchange_ms'],at_ms=t,**{k:v for k,v in f.items() if k not in ('symbol','initial_exchange_ms','at_ms')}))
            counts['followup_'+f['classification']]+=1
        finally:s.pending.discard(e['direction'])
    async def stream(group):
        import websockets
        while True:
            ss={s:State(s,m) for s in group};states.update(ss)
            try:
                async with websockets.connect(m.WS,open_timeout=10,max_size=2**20,ping_interval=20,ping_timeout=15) as ws:
                    for i,s in enumerate(group):
                        for topic in ('trade','depth20'):
                            await ws.send(json.dumps(dict(id=f'{i}-{topic}',reqType='sub',dataType=s+'@'+topic)))
                            await asyncio.sleep(.035)
                    record(dict(kind='connected',symbols=group,at_ms=now()))
                    while True:
                        raw=m.decode(await asyncio.wait_for(ws.recv(),30));t=now()
                        if raw.lower()=='ping':await ws.send('Pong');continue
                        data=json.loads(raw);typ=data.get('dataType','');sym=typ.split('@')[0]
                        if data.get('code',0)!=0 or sym not in ss:continue
                        s=ss[sym]
                        if typ.endswith('@depth20') and isinstance(data.get('data'),dict):
                            d=data['data']
                            if s.book.update(int(data['ts']),d['bids'],d['asks'],t):
                                counts['book']+=1;seen_books.add(sym);e=s.event(s.book.quotes[-1],t)
                                if e:
                                    s.pending.add(e['direction']);counts['candidates']+=1
                                    record(dict(kind='trend_initial',**e))
                                    task=asyncio.create_task(confirm(s,e));tasks.add(task);task.add_done_callback(tasks.discard)
                        elif typ.endswith('@trade') and isinstance(data.get('data'),list):
                            for d in data['data']:
                                if d.get('s')==sym and isinstance(d.get('m'),bool):
                                    s.trade(int(d['T']),float(d['p']),float(d['q']),int(d['t']),t,d['m']);counts['trades']+=1;seen_trades.add(sym)
            except asyncio.CancelledError:raise
            except Exception as exc:
                counts['gaps']+=1;record(dict(kind='gap',at_ms=now(),error=type(exc).__name__))
                await asyncio.sleep(5)
            finally:
                for s in ss.values():s.connected=False;s.book.quotes.clear()
    record(dict(kind='start',at_ms=started,seconds=seconds,symbols=symbols,mode='shadow_only',windows=WINS,confirmation='same strict trade+book 30s'))
    streams=[asyncio.create_task(stream(symbols[i:i+20])) for i in range(0,len(symbols),20)]
    try:await asyncio.sleep(seconds)
    finally:
        for t in streams:t.cancel()
        await asyncio.gather(*streams,return_exceptions=True)
        for t in list(tasks):t.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        record(dict(kind='end',at_ms=now(),counts=dict(counts),seen_books=sorted(seen_books),seen_trades=sorted(seen_trades),seconds=(now()-started)/1000))
        print(json.dumps(dict(counts),sort_keys=True),flush=True)

def test():
    for direction in (1,-1):
        for sym,change in [('BTC-USDT',.004),('ZEC-USDT',.007)]:
            k=Trend(sym);found=[]
            for sec in range(0,901,5):
                mid=100*(1+direction*change*sec/300)
                e=k.candidate(sec*1000,mid)
                if e:found.append(e)
            assert found and found[0]['window_seconds']==300 and found[0]['direction']==('UP' if direction>0 else 'DOWN'),found
            assert len(found)<=2,found
            k.candidate(960000,100);assert len(k.samples)==1
    k=Trend('ZEC-USDT');assert not any(k.candidate(i*5000,100) for i in range(500))
    print('PASS: accumulated 5m trend up/down, all eligible symbols, cooldown, flat rejection, gap reset')

if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('--self-test',action='store_true');a.add_argument('--seconds',type=int)
    a.add_argument('--scanner',type=Path);a.add_argument('--output',type=Path);a.add_argument('--symbols',nargs='*')
    x=a.parse_args()
    if x.self_test:test()
    if x.seconds:
        if os.geteuid()==0 or not 1<=x.seconds<=7200:raise SystemExit('nonroot bounded study required')
        m=load_scanner(x.scanner)
        symbols=x.symbols or m.liquid_pairs()
        if {'BTC-USDT','ETH-USDT','ZEC-USDT','SOL-USDT'}-set(symbols) and not x.symbols:raise RuntimeError('priority symbols missing')
        if not symbols:raise RuntimeError('no eligible symbols')
        os.umask(0o077)
        with x.output.open('x') as out:asyncio.run(run(m,symbols,x.seconds,out))
