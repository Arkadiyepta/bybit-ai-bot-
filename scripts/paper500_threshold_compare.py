#!/usr/bin/env python3
"""Paired, bounded, read-only threshold comparison on four BingX pairs.
Uses one public websocket; never sends alerts or trades. Private outputs.
"""
import argparse,asyncio,bisect,collections,hashlib,json,math,os,sys,time,types
from pathlib import Path
SYMBOLS=("BTC-USDT","ETH-USDT","SOL-USDT","ZEC-USDT")
MAJORS=set(SYMBOLS[:2])

def now():return time.time_ns()//1_000_000
def emit(path,row):
    with path.open("a",encoding="utf-8") as f:f.write(json.dumps(row,separators=(",",":"))+"\n")

def modules(path,expected):
    raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=expected:raise ValueError("unexpected scanner source")
    source=raw.decode()
    def replace_one(s,a,b):
        if s.count(a)!=1:raise ValueError("unexpected scanner threshold")
        return s.replace(a,b)
    lower=replace_one(source,"QUOTE_WINDOWS = ((15,.40),(60,.40),(180,.80))","QUOTE_WINDOWS = ((15,.20),(60,.20),(180,.40))")
    lower=replace_one(lower,'threshold = .20 if self.symbol in ("BTC-USDT", "ETH-USDT") else .40',
                            'threshold = .10 if self.symbol in ("BTC-USDT", "ETH-USDT") else .20')
    result=[]
    for arm,code in (("current",source),("lower",lower)):
        name="paired_"+arm
        m=types.ModuleType(name);m.__file__=str(path);sys.modules[name]=m
        exec(compile(code,str(path),"exec"),m.__dict__)
        # Replace transport with a local-only record, preserving classification.
        m.telegram_send=lambda msg:{"status":"paper_eligible"}
        result.append((arm,m))
    assert result[0][1].QUOTE_WINDOWS==((15,.4),(60,.4),(180,.8))
    assert result[1][1].QUOTE_WINDOWS==((15,.2),(60,.2),(180,.4))
    return result

async def run(mods,seconds,folder,expected):
    import websockets
    folder.mkdir(mode=0o700)
    start=now();end=start+seconds*1000
    arms=[(label,m,folder/(label+".jsonl"),asyncio.Queue(maxsize=30),set()) for label,m in mods]
    stats=collections.Counter();coverage=collections.defaultdict(collections.Counter)
    prices=folder/"quotes.jsonl"; last_saved={}
    manifest=folder/"manifest.jsonl"
    emit(manifest,dict(kind="start",start_ms=start,end_ms=end,seconds=seconds,scanner_sha256=expected,symbols=SYMBOLS,mode="paper_only",same_stream=True))
    senders=[asyncio.create_task(m.sender(q,p,tasks)) for _,m,p,q,tasks in arms]
    async def stream():
        while True:
            states=[(arm,m,p,q,{s:m.Detector(s) for s in SYMBOLS}) for arm,m,p,q,_ in arms]
            try:
                async with websockets.connect(mods[0][1].WS,open_timeout=10,max_size=2**20,ping_interval=20,ping_timeout=15) as ws:
                    for i,s in enumerate(SYMBOLS):
                        for topic in ("trade","depth20"):
                            await ws.send(json.dumps(dict(id=f"{i}-{topic}",reqType="sub",dataType=f"{s}@{topic}")))
                            await asyncio.sleep(.035)
                    emit(manifest,dict(kind="connected",at_ms=now()))
                    while True:
                        raw=mods[0][1].decode(await asyncio.wait_for(ws.recv(),30));t=now()
                        if raw.lower()=="ping":await ws.send("Pong");continue
                        d=json.loads(raw);typ=d.get("dataType","");sym=typ.split("@")[0]
                        if d.get("code",0)!=0:
                            stats["subscription_error"]+=1;continue
                        if sym not in SYMBOLS:continue
                        if typ.endswith("@depth20") and isinstance(d.get("data"),dict):
                            v=d["data"];ts=int(d["ts"])
                            for i,(arm,m,p,q,detectors) in enumerate(states):
                                det=detectors[sym]
                                if det.book.update(ts,v["bids"],v["asks"],t):
                                    coverage[sym][arm+"_book"]+=1
                                    if i==0 and last_saved.get(sym)!=ts//1000:
                                        last_saved[sym]=ts//1000
                                        bid=max(float(x[0]) for x in v["bids"] if float(x[1])>0)
                                        ask=min(float(x[0]) for x in v["asks"] if float(x[1])>0)
                                        emit(prices,dict(symbol=sym,exchange_ms=ts,received_ms=t,bid=bid,ask=ask))
                                    e=m.quote_event(det,t)
                                    if e:m.primary_queue(e,det,q,p)
                        elif typ.endswith("@trade") and isinstance(d.get("data"),list):
                            for v in d["data"]:
                                if v.get("s")!=sym or not isinstance(v.get("m"),bool):continue
                                args=(int(v["T"]),float(v["p"]),float(v["q"]),int(v["t"]),t,v["m"])
                                for arm,m,p,q,detectors in states:
                                    det=detectors[sym];coverage[sym][arm+"_trade"]+=1
                                    e=det.trade(*args)
                                    if e:
                                        ok,reason,fields=det.book.initial_gate(e,t)
                                        e.update(fields,origin="trade",trade_confirmed=ok,extended=abs(e["change_pct"])>2.5*e["threshold_pct"],book_conflict=reason=="book_opposing")
                                        if ok or reason in ("quote_stale","quote_gap"):m.primary_queue(e,det,q,p)
                                        else:m.journal(p,dict(kind="book_trade_disagreement",reason=reason,**e))
            except asyncio.CancelledError:raise
            except Exception as exc:
                stats["gaps"]+=1;emit(manifest,dict(kind="gap",at_ms=now(),error=type(exc).__name__))
                await asyncio.sleep(5)
            finally:
                for _,_,_,_,detectors in states:
                    for det in detectors.values():det.connected=False;det.book.quotes.clear()
    task=asyncio.create_task(stream())
    try:await asyncio.sleep(seconds)
    finally:
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)
        for t in senders:t.cancel()
        await asyncio.gather(*senders,return_exceptions=True)
        for _,_,_,_,tasks in arms:
            xs=list(tasks)
            for x in xs:x.cancel()
            await asyncio.gather(*xs,return_exceptions=True)
        emit(manifest,dict(kind="end",at_ms=now(),coverage={s:dict(c) for s,c in coverage.items()},stats=dict(stats)))
    print(json.dumps(summarize(folder),ensure_ascii=False),flush=True)

def summarize(folder):
    result={}
    for arm in ("current","lower"):
        p=folder/(arm+".jsonl"); by={s:collections.Counter() for s in SYMBOLS}
        for line in p.open() if p.exists() else ():
            try:r=json.loads(line)
            except json.JSONDecodeError:continue
            s=r.get("symbol")
            if s not in by:continue
            if r["kind"]=="impulse":by[s]["initial"]+=1
            if r["kind"]=="book_trade_disagreement":by[s]["trade_book_rejected"]+=1
            if r["kind"]=="followup":by[s]["follow_"+r["classification"]]+=1
            if r["kind"]=="dispatch":by[s]["dispatch_"+r["status"]]+=1
        result[arm]={s:dict(c) for s,c in by.items()}
    return result

def historical(path):
    # Price-only crossings; not full depth, trade-flow, or paper fills.
    xs=collections.defaultdict(list)
    for line in path.open():
        try:r=json.loads(line)
        except json.JSONDecodeError:continue
        s=r.get("symbol")
        if r.get("kind")=="book" and s in SYMBOLS:
            ts=r["exchange_ms"];m=(r["bid"]+r["ask"])/2
            if not xs[s] or ts>xs[s][-1][0]:xs[s].append((ts,m))
    result={}
    for s,rows in xs.items():
        times=[x[0] for x in rows]; prices=[x[1] for x in rows];result[s]={}
        for name,factor in (("current",1),("lower",.5)):
            armed={"UP":True,"DOWN":True};last={};counts=collections.Counter();first={};outcomes=collections.Counter();last_sec=-1;segment=0
            for i,(ts,price) in enumerate(rows):
                if i and ts-times[i-1]>3000:segment=i;armed={"UP":True,"DOWN":True};last={}
                if ts//1000==last_sec:continue
                last_sec=ts//1000;measured=[]
                for sec,base in ((15,.4),(60,.4),(180,.8)):
                    threshold=base*factor*(.5 if s in MAJORS else 1)
                    k=bisect.bisect_right(times,ts-sec*1000,segment,i)-1
                    if k>=segment and ts-sec*1000-times[k]<=2000:
                        measured.append((sec,threshold,100*(price/prices[k]-1)))
                if not measured:continue
                for direction,sign in (("UP",1),("DOWN",-1)):
                    if all(sign*pct<th/2 for _,th,pct in measured):armed[direction]=True
                    if not armed[direction] or ts-last.get(direction,-10000000)<120000:continue
                    cand=next(((w,th,pct) for w,th,pct in measured if sign*pct>=th),None)
                    if cand:
                        armed[direction]=False;last[direction]=ts;counts[direction]+=1
                        first.setdefault(direction,dict(at_ms=ts,price=price,window=cand[0],change_pct=round(cand[2],4)))
                        j=bisect.bisect_left(times,ts+30000,i)
                        if j<len(times) and times[j]-ts<=32000 and all(b-a<=3000 for a,b in zip(times[i:j],times[i+1:j+1])):
                            g=sign*100*(prices[j]/price-1)
                            outcomes["more_same_direction" if g>=.05 else "opposite" if g<0 else "flat_or_small"]+=1
                        else:outcomes["no_30s_data"]+=1
            result[s][name]=dict(counts=dict(counts),first=first,after_30s=dict(outcomes),snapshots=len(rows))
    return result

if __name__=="__main__":
    a=argparse.ArgumentParser()
    a.add_argument("--scanner",type=Path);a.add_argument("--sha");a.add_argument("--seconds",type=int)
    a.add_argument("--folder",type=Path);a.add_argument("--historical",type=Path);a.add_argument("--summary",type=Path)
    a.add_argument("--self-test",action="store_true");x=a.parse_args()
    if x.historical:print(json.dumps(historical(x.historical),separators=(",",":")))
    if x.summary:print(json.dumps(summarize(x.summary),separators=(",",":")))
    if x.self_test:
        ms=modules(x.scanner,x.sha)
        assert ms[0][1].telegram_send("")==ms[1][1].telegram_send("")=={"status":"paper_eligible"}
        for s in SYMBOLS:
            events=[]
            for arm,m in ms:
                d=m.Detector(s);e=None
                for j in range(31):
                    ts=j*500
                    price=100*(1+(.0015 if s in MAJORS else .003)*j/30)
                    assert d.book.update(ts,[[price-.005,100]],[[price+.005,100]],ts)
                e=m.quote_event(d,15000);events.append(e)
            assert events[0] is None and events[1] and events[1]["direction"]=="UP",s
        print("PASS: verified source, paired lower-only synthetic crossing and local-only transport")
    if x.seconds:
        if os.geteuid()==0 or not 1<=x.seconds<=7200:raise SystemExit("nonroot bounded study required")
        os.umask(0o077);asyncio.run(run(modules(x.scanner,x.sha),x.seconds,x.folder,x.sha))
