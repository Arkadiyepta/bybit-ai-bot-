"""Read-only, prospective impulse detection. No trading or account access."""
import argparse, asyncio, collections, json, math, os, statistics, time, urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path

REST = "https://fapi.binance.com"
WS = "wss://fstream.binance.com/market/stream?streams="
WINDOW = 30
BASELINE = 120
MIN_TURNOVER = 5_000_000
COOLDOWN = 120
MSK = timezone(timedelta(hours=3))

def get(url):
    with urllib.request.urlopen(url, timeout=10) as res:
        return json.load(res)

def liquid_pairs():
    contracts = get(REST + "/fapi/v1/exchangeInfo")["symbols"]
    eligible = {x["symbol"] for x in contracts if x["status"] == "TRADING" and x["quoteAsset"] == "USDT" and x["contractType"] == "PERPETUAL"}
    return sorted(x["symbol"] for x in get(REST + "/fapi/v1/ticker/24hr") if x["symbol"] in eligible and float(x["quoteVolume"]) >= MIN_TURNOVER)

@dataclass
class Bucket:
    second: int
    price: float
    turnover: float

class Detector:
    def __init__(self, symbol):
        self.symbol = symbol
        self.bars = collections.deque()
        self.last_id = -1
        self.last_eval = -1
        self.last_alert = {}
        self.armed = {"UP": True, "DOWN": True}

    def trade(self, ts, price, qty, trade_id, receive_ms):
        if not (math.isfinite(price) and math.isfinite(qty) and price > 0 and qty > 0):
            return
        if trade_id <= self.last_id or abs(receive_ms-ts) > 10_000:
            return
        sec = ts // 1000
        if self.bars and sec < self.bars[-1].second:
            return
        self.last_id = trade_id
        if self.bars and sec - self.bars[-1].second > 15:
            self.bars.clear()  # don't bridge a data gap
        if self.bars and self.bars[-1].second == sec:
            self.bars[-1].price = price
            self.bars[-1].turnover += price * qty
            return
        self.bars.append(Bucket(sec, price, price * qty))
        while self.bars and self.bars[0].second < sec - (WINDOW + BASELINE + 15):
            self.bars.popleft()
        if self.bars[0].second > sec - WINDOW - BASELINE or sec <= self.last_eval:
            return
        self.last_eval = sec
        previous = [b for b in self.bars if b.second <= sec-WINDOW]
        if not previous or previous[-1].second < sec-WINDOW-5:
            return
        anchor = previous[-1]
        change = 100 * (price/anchor.price - 1)
        recent = sum(b.turnover for b in self.bars if sec-WINDOW < b.second <= sec)
        history = [sum(b.turnover for b in self.bars if sec-WINDOW-(i+1)*WINDOW < b.second <= sec-WINDOW-i*WINDOW) for i in range(BASELINE//WINDOW)]
        baseline = statistics.median(history)
        if baseline <= 0:
            return
        ratio = recent/baseline
        threshold = .35 if self.symbol in ("BTCUSDT", "ETHUSDT") else .8
        direction = "UP" if change > 0 else "DOWN"
        for d in self.armed:
            if abs(change) < threshold/2 or direction != d:
                self.armed[d] = True
        if abs(change) < threshold or ratio < 2 or not self.armed[direction] or sec-self.last_alert.get(direction,-10000)<COOLDOWN:
            return
        self.armed[direction] = False
        self.last_alert[direction] = sec
        return dict(symbol=self.symbol,venue="Binance USD-M",direction=direction,change_pct=round(change,4),window_seconds=WINDOW,reference_price=anchor.price,reference_ms=anchor.second*1000,price=price,exchange_ms=ts,detected_ms=receive_ms,turnover_usdt=round(recent,2),volume_multiple=round(ratio,2),threshold_pct=threshold)

def event_message(event):
    when = datetime.fromtimestamp(event["exchange_ms"]/1000,MSK).strftime("%H:%M:%S МСК")
    prefix = "🟢 ВЫНОС ВВЕРХ" if event["direction"]=="UP" else "🔴 ПРОЛИВ"
    return f'{prefix} {event["symbol"]} • {event["venue"]}\n{event["change_pct"]:+.2f}% / {WINDOW} сек | цена {event["price"]}\n{when}; оборот ×{event["volume_multiple"]:.1f}\nЭто наблюдение, не рекомендация входа.'

def journal(path, data):
    with open(path,"a",encoding="utf-8") as file:
        file.write(json.dumps(data,ensure_ascii=False)+"\n")

def telegram_send(msg):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return {"status":"dry_run"}
    # Never print token, URL, or credentials. Only the preconfigured private chat.
    payload = json.dumps({"chat_id":chat,"text":msg}).encode()
    req = urllib.request.Request("https://api.telegram.org/bot"+token+"/sendMessage", data=payload,headers={"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req,timeout=8) as response:
            result = json.load(response)
        return {"status":"telegram_accepted" if result.get("ok") else "telegram_failed"}
    except Exception:
        return {"status":"telegram_unconfirmed"}  # do not retry an uncertain send

async def sender(queue,path):
    while True:
        event = await queue.get()
        try:
            started = int(time.time()*1000)
            age = started-event["exchange_ms"]
            r = {"status":"expired"} if age>45_000 else await asyncio.to_thread(telegram_send,event_message(event))
            completed = int(time.time()*1000)
            journal(path,{"kind":"dispatch","symbol":event["symbol"],"exchange_ms":event["exchange_ms"],"dispatch_start_ms":started,"dispatch_end_ms":completed,"queue_ms":started-event["detected_ms"],"exchange_to_dispatch_end_ms":completed-event["exchange_ms"],**r})
        finally:
            queue.task_done()

async def stream(symbols, queue, path, stats):
    import websockets
    url=WS+"/".join(s.lower()+"@aggTrade" for s in symbols)
    while True:
        detectors={s:Detector(s) for s in symbols}
        try:
            async with websockets.connect(url,open_timeout=10,max_size=2**20,ping_interval=20,ping_timeout=15) as ws:
                journal(path,{"kind":"connected","symbols":len(symbols),"at_ms":int(time.time()*1000)})
                while True:
                    message=json.loads(await asyncio.wait_for(ws.recv(),timeout=20))
                    received=int(time.time()*1000)
                    d=message.get("data",message)
                    if d.get("e")!="aggTrade" or d.get("s") not in detectors:
                        continue
                    ts=int(d["T"])
                    stats["seen"].add(d["s"]); stats["count"]+=1
                    delay=received-ts
                    if 0<=delay<10_000:
                        stats["delays"].append(delay)
                    else:
                        stats["invalid_delays"]+=1
                    event=detectors[d["s"]].trade(ts,float(d["p"]),float(d["q"]),int(d["a"]),received)
                    if event:
                        journal(path,{"kind":"impulse",**event})
                        if queue.full():
                            journal(path,{"kind":"dispatch","symbol":event["symbol"],"exchange_ms":ts,"status":"queue_full"})
                        else:
                            queue.put_nowait(event)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            journal(path,{"kind":"gap","error_type":type(e).__name__,"at_ms":int(time.time()*1000)})
            await asyncio.sleep(5)

async def run(symbols,path,seconds):
    queue=asyncio.Queue(maxsize=30)
    stats={"seen":set(),"count":0,"invalid_delays":0,"delays":collections.deque(maxlen=20000)}
    tasks=[asyncio.create_task(sender(queue,path))]
    tasks.extend(asyncio.create_task(stream(symbols[i:i+35],queue,path,stats)) for i in range(0,len(symbols),35))
    try:
        if seconds: await asyncio.sleep(seconds)
        else: await asyncio.Event().wait()
    finally:
        for t in tasks:t.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        delay=sorted(stats["delays"])
        print(json.dumps({"subscribed":len(symbols),"seen":len(stats["seen"]),"trades":stats["count"],"stale_or_clock_skew_trades":stats["invalid_delays"],"exchange_to_process_p50_ms":statistics.median(delay) if delay else None,"p95_ms":delay[min(len(delay)-1,int(.95*len(delay)))] if delay else None,"note":"not phone receipt latency"}),flush=True)

def self_test():
    for sign in (-1,1):
        d=Detector("ALTUSDT")
        def feed(s,p,q,i=None):
            return d.trade(s*1000,p,q,s if i is None else i,s*1000+100)
        for t in range(201):
            assert not feed(t,100,1)
        found=[]
        for t in range(201,231):
            e=feed(t,100+sign*(t-200)*.1,10)
            if e: found.append(e)
        assert len(found)==1 and found[0]["direction"]==("UP" if sign>0 else "DOWN")
        assert not feed(231,100+sign*3.1,10,i=230)
        assert not feed(300,100+sign*9,99) # gap removes baseline
    print("PASS: upward/downward impulse, duplicate, cooldown, gap reset")

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--seconds",type=int,default=0)
    p.add_argument("--symbols",nargs="*")
    p.add_argument("--journal",default="impulse-events.jsonl")
    args=p.parse_args()
    if args.self_test: self_test()
    else:
        symbols=args.symbols or liquid_pairs()
        print(f"Starting read-only stream: {len(symbols)} symbols",flush=True)
        asyncio.run(run(symbols,args.journal,args.seconds))
