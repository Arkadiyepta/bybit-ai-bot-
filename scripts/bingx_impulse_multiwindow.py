"""Read-only, prospective impulse detection. No trading or account access."""
import argparse, asyncio, collections, gzip, json, math, os, statistics, time, urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path

REST = "https://open-api.bingx.com"
WS = "wss://open-api-swap.bingx.com/swap-market"
WINDOW = 15
QUOTE_WINDOWS = ((15,.40),(60,.40),(180,.80))
QUOTE_HISTORY_SECONDS = 185
BASELINE = 120
MIN_TURNOVER = 5_000_000
COOLDOWN = 120
FOLLOWUP_SECONDS = 30
MSK = timezone(timedelta(hours=3))

def get(url):
    with urllib.request.urlopen(url, timeout=10) as res:
        return json.load(res)

def liquid_pairs():
    contracts = get(REST + "/openApi/swap/v2/quote/contracts")
    tickers = get(REST + "/openApi/swap/v2/quote/ticker")
    spot = get(REST + "/openApi/spot/v1/common/symbols")
    if any(x.get("code") != 0 for x in (contracts, tickers, spot)):
        raise RuntimeError("market discovery failed")
    # Require an active matching spot listing to exclude TradFi instruments.
    crypto = {x["symbol"] for x in spot["data"]["symbols"] if x["status"]==1 and x["symbol"].endswith("-USDT")}
    eligible = {x["symbol"] for x in contracts["data"] if x["status"]==1 and x["currency"]=="USDT"} & crypto
    now = int(time.time()*1000)
    return sorted(x["symbol"] for x in tickers["data"] if x["symbol"] in eligible and float(x["quoteVolume"]) >= MIN_TURNOVER and abs(now-int(x["closeTime"])) < 90000)

@dataclass
class Bucket:
    second: int
    price: float
    turnover: float
    buy: float
    high: float
    low: float

@dataclass
class Quote:
    ts: int
    mid: float
    spread_bps: float
    imbalance: float

class BookTracker:
    def __init__(self):
        self.quotes=collections.deque()
    def update(self, ts, bids, asks, received):
        if not -1000 <= received-ts <= 2000 or (self.quotes and ts<=self.quotes[-1].ts):
            return False
        try:
            def clean(rows):
                return [(float(p),float(q)) for p,q in rows[:20] if math.isfinite(float(p)) and math.isfinite(float(q)) and float(p)>0 and float(q)>0]
            bs,as_=clean(bids),clean(asks)
            if not bs or not as_: return False
            bid=max(p for p,q in bs); ask=min(p for p,q in as_)
            if not 0<bid<ask: return False
            mid=(bid+ask)/2
            # Symmetric 10 bps near-mid band, limited by available top 20 levels.
            bv=sum(p*q for p,q in bs if p>=mid*.999)
            av=sum(p*q for p,q in as_ if p<=mid*1.001)
            if min(bv,av)<=0: return False
            quote=Quote(ts,mid,10000*(ask-bid)/mid,(bv-av)/(bv+av))
        except (ValueError,TypeError,IndexError,OverflowError):
            return False
        if self.quotes and ts-self.quotes[-1].ts>3000:
            self.quotes.clear()
        self.quotes.append(quote)
        while self.quotes and ts-self.quotes[0].ts>QUOTE_HISTORY_SECONDS*1000:self.quotes.popleft()
        return True
    def initial_gate(self,event,now):
        if not self.quotes or now-self.quotes[-1].ts>2000:
            return False,"quote_stale",{}
        q=self.quotes[-1]
        sign=1 if event["direction"]=="UP" else -1
        threshold=event["threshold_pct"]
        past=[x for x in self.quotes if x.ts<=event["reference_ms"]]
        last=[x for x in self.quotes if q.ts-3000<=x.ts<=q.ts]
        if not past or event["reference_ms"]-past[-1].ts>2000 or len(last)<3:
            return False,"quote_gap",{}
        mid_move=sign*(q.mid/past[-1].mid-1)*100
        signed_imbalance=sign*statistics.median(x.imbalance for x in last)
        signed_short=sign*(q.mid/last[0].mid-1)*100
        data=dict(book_mid=q.mid,book_ts=q.ts,book_spread_bps=round(q.spread_bps,4),book_move_pct=round(mid_move*sign,4),book_signed_imbalance=round(signed_imbalance,4),book_short_move_pct=round(signed_short,4))
        if q.spread_bps>min(12,threshold*25):
            return False,"spread_wide",data
        if abs(event["price"]/q.mid-1)*100>max(.10,.30*threshold):
            return False,"trade_quote_disagree",data
        if mid_move<.65*abs(event["change_pct"]) or signed_short<=0:
            return False,"midprice_not_confirmed",data
        if signed_imbalance<-.25:
            return False,"book_opposing",data
        return True,"pass",data
    def followup(self,event,now):
        if not self.quotes or now-self.quotes[-1].ts>2000 or "book_mid" not in event:
            return {"book_classification":"insufficient"}
        q=self.quotes[-1]
        samples=[x for x in self.quotes if event["exchange_ms"]<x.ts<=now]
        if len(samples)<20 or samples[0].ts-event["exchange_ms"]>2000 or any(b.ts-a.ts>3000 for a,b in zip(samples,samples[1:])):
            return {"book_classification":"insufficient"}
        old=event["book_mid"]; sign=1 if event["direction"]=="UP" else -1
        gain=sign*(q.mid/old-1)*100
        extreme=max([old]+[x.mid for x in samples]) if sign>0 else min([old]+[x.mid for x in samples])
        retrace=max(0,sign*(extreme-q.mid)/old*100)
        recent=[s for s in samples if q.ts-s.ts<=3000]
        if len(recent)<3: return {"book_classification":"insufficient"}
        pressure=sign*statistics.median(s.imbalance for s in recent)
        cont=gain>=max(.05,.10*abs(event["change_pct"])) and retrace<=max(.08,.25*abs(event["change_pct"])) and q.spread_bps<=min(12,event["threshold_pct"]*25) and pressure>=-.25
        reversal=(retrace>=max(.10,.25*abs(event["change_pct"])) and -sign*(q.mid/recent[0].mid-1)*100>=.035 and pressure<0)
        return dict(book_classification="reversing" if reversal else "continuing" if cont else "weakening",
                    book_mid=q.mid,book_change_pct=round((q.mid/old-1)*100,4),
                    book_retrace_pct=round(retrace,4),book_signed_imbalance=round(pressure,4),
                    quote_count=len(samples),book_spread_bps=round(q.spread_bps,4))

class Detector:
    def __init__(self, symbol):
        self.symbol = symbol
        self.bars = collections.deque()
        self.last_id = -1
        self.last_eval = -1
        self.last_alert = {}
        self.armed = {"UP": True, "DOWN": True}
        self.connected = True
        self.book = BookTracker()
        self.primary_last={}
        self.primary_armed={"UP":True,"DOWN":True}
        self.last_quote_eval=-1

    def trade(self, ts, price, qty, trade_id, receive_ms, buyer_maker=False):
        if not (math.isfinite(price) and math.isfinite(qty) and price > 0 and qty > 0):
            return
        if trade_id <= self.last_id or not (-1000 <= receive_ms-ts <= 2000):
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
            self.bars[-1].buy += 0 if buyer_maker else price * qty
            self.bars[-1].high = max(self.bars[-1].high, price)
            self.bars[-1].low = min(self.bars[-1].low, price)
            return
        self.bars.append(Bucket(sec, price, price * qty, 0 if buyer_maker else price*qty, price, price))
        while self.bars and self.bars[0].second < sec - (QUOTE_WINDOWS[-1][0] + BASELINE + 15):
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
        threshold = .20 if self.symbol in ("BTC-USDT", "ETH-USDT") else .40
        direction = "UP" if change > 0 else "DOWN"
        for d in self.armed:
            if abs(change) < threshold/2 or direction != d:
                self.armed[d] = True
        if abs(change) < threshold or ratio < 1.8 or not self.armed[direction] or sec-self.last_alert.get(direction,-10000)<COOLDOWN:
            return
        # No alert after a material retracement or a fading final five seconds.
        current = [b for b in self.bars if sec-WINDOW < b.second <= sec]
        last5 = [b for b in current if b.second > sec-5]
        anchor5 = [b for b in current if b.second <= sec-5]
        if not anchor5 or sec-anchor5[-1].second > 8 or not last5 or recent < 3500:
            return
        sign = 1 if direction=="UP" else -1
        extreme = max(b.high for b in current) if sign>0 else min(b.low for b in current)
        retrace = max(0, sign*(extreme-price)/anchor.price*100)
        momentum5 = sign*(price/anchor5[-1].price-1)*100
        buy = sum(b.buy for b in last5)
        total5 = sum(b.turnover for b in last5)
        pressure = buy/total5 if sign>0 else 1-buy/total5
        if retrace > abs(change)*.20 or momentum5 < max(.025,abs(change)*.08) or pressure < .55 or len(current)<2 or sign*(price-current[-2].price)<0:
            return
        self.armed[direction] = False
        self.last_alert[direction] = sec
        return dict(symbol=self.symbol,venue="BingX USDT-M",direction=direction,change_pct=round(change,4),window_seconds=WINDOW,reference_price=anchor.price,reference_ms=anchor.second*1000,price=price,exchange_ms=ts,detected_ms=receive_ms,turnover_usdt=round(recent,2),volume_multiple=round(ratio,2),threshold_pct=threshold, retrace_pct=round(retrace,4), momentum5_pct=round(momentum5,4), directional_flow_pct=round(100*pressure,1))

def quote_event(detector,now):
    if not detector.book.quotes: return None
    q=detector.book.quotes[-1]
    sec=q.ts//1000
    if sec<=detector.last_quote_eval: return None
    detector.last_quote_eval=sec
    if now-q.ts>2000:return None
    quotes=detector.book.quotes
    recent=[x for x in quotes if q.ts-3000<=x.ts<=q.ts]
    if len(recent)<3:return None
    major=detector.symbol in ("BTC-USDT","ETH-USDT")
    measured=[]
    for window,raw_threshold in QUOTE_WINDOWS:
        boundary=q.ts-window*1000
        base=next((x for x in reversed(quotes) if x.ts<=boundary),None)
        if base is None or boundary-base.ts>2000:continue
        threshold=raw_threshold*(.5 if major else 1)
        pct=100*(q.mid/base.mid-1)
        measured.append((window,threshold,base,pct))
    if not measured:return None
    # Rearm only after the accumulated movement has faded in all valid windows.
    # Direction is independent: a real reversal can be detected without waiting.
    for d in detector.primary_armed:
        sg=1 if d=="UP" else -1
        if all(sg*m[3]<m[1]/2 for m in measured):detector.primary_armed[d]=True
    if q.spread_bps>min(12,(.20 if major else .40)*25):return None
    candidate=None
    for window,threshold,base,pct in measured:
        sign=1 if pct>0 else -1
        direction="UP" if pct>0 else "DOWN"
        short_momentum=sign*(q.mid/recent[0].mid-1)*100
        # A slower trend should not require the same recent acceleration as a flash move.
        minimum=max(.015,.05*threshold) if window==15 else .008
        if abs(pct)<threshold or short_momentum<minimum:continue
        if not detector.primary_armed[direction] or sec-detector.primary_last.get(direction,-10000)<COOLDOWN:continue
        candidate=(window,threshold,base,pct,sign,direction,short_momentum)
        break
    if candidate is None:return None
    window,threshold,base,pct,sign,direction,short_momentum=candidate
    pressure=sign*statistics.median(x.imbalance for x in recent)
    # Observe a strongly opposing book rather than silently presenting it as confident.
    bars=list(detector.bars)
    current=[b for b in bars if sec-window<b.second<=sec]
    turnover=sum(b.turnover for b in current)
    history=[sum(b.turnover for b in bars if sec-window-(i+1)*WINDOW<b.second<=sec-window-i*WINDOW) for i in range(BASELINE//WINDOW)]
    baseline=statistics.median(history)*(window/WINDOW) if bars and bars[0].second<=sec-window-BASELINE else 0
    last5=[b for b in current if b.second>sec-5]
    recent_vol=sum(b.turnover for b in last5)
    buy=sum(b.buy for b in last5)
    flow=(buy/recent_vol if sign>0 else 1-buy/recent_vol) if recent_vol>0 else None
    ratio=turnover/baseline if baseline>0 else None
    trade_ok=(ratio is not None and ratio>=1.8 and turnover>=3500*window/WINDOW and flow is not None and flow>=.55 and bars and sec-bars[-1].second<=2 and sign*(bars[-1].price/base.mid-1)*100>=threshold*.65)
    return dict(symbol=detector.symbol,venue="BingX USDT-M",direction=direction,
                phase="initial",origin="quote",reference_price=base.mid,reference_ms=base.ts,price=q.mid,
                exchange_ms=q.ts,detected_ms=now,change_pct=round(pct,4),window_seconds=window,threshold_pct=threshold,
                turnover_usdt=round(turnover,2),volume_multiple=round(ratio,2) if ratio is not None else None,
                directional_flow_pct=round(100*flow,1) if flow is not None else None,
                trade_confirmed=bool(trade_ok),book_mid=q.mid,book_ts=q.ts,book_spread_bps=round(q.spread_bps,4),
                book_signed_imbalance=round(pressure,4),book_short_move_pct=round(short_momentum,4),
                extended=abs(pct)>2.5*threshold,book_conflict=pressure<-.25)

def primary_queue(event,detector,queue,path):
    direction=event["direction"]; sec=event["exchange_ms"]//1000
    if not detector.primary_armed[direction] or sec-detector.primary_last.get(direction,-10000)<COOLDOWN:
        return False
    if queue.full():
        journal(path,{"kind":"dispatch","phase":"initial","symbol":event["symbol"],"exchange_ms":event["exchange_ms"],"status":"queue_full"})
        return False
    detector.primary_armed[direction]=False;detector.primary_last[direction]=sec
    journal(path,{"kind":"impulse",**event})
    queue.put_nowait((event,detector))
    return True

def classify_followup(event, detector, now_ms):
    """Describe the observed 30 seconds; never predict or place a trade."""
    start = event["exchange_ms"] // 1000
    bars = [b for b in detector.bars if start < b.second <= now_ms//1000]
    result = {"phase":"followup","symbol":event["symbol"],"venue":event["venue"],
              "direction":event["direction"],"initial_exchange_ms":event["exchange_ms"],
              "initial_price":event["price"],"initial_change_pct":event["change_pct"],
              "exchange_ms":now_ms,"detected_ms":now_ms,"followup_seconds":FOLLOWUP_SECONDS,
              "classification":"insufficient"}
    missing = (not detector.connected or len(bars)<10 or bars[0].second-start>5
        or now_ms-bars[-1].second*1000>4000 or bars[-1].second-start<25
        or any(b.second-a.second>8 for a,b in zip(bars,bars[1:])))
    if missing:
        result.update(trade_seconds=len(bars),trade_data_age_ms=now_ms-bars[-1].second*1000 if bars else None,
                      trade_data_reason="disconnected" if not detector.connected else "too_few_seconds" if len(bars)<10 else "late_start" if bars[0].second-start>5 else "stale_last_trade" if now_ms-bars[-1].second*1000>4000 else "short_window_or_gap")
        return result
    last=bars[-1]
    ref=event["price"]
    sign=1 if event["direction"]=="UP" else -1
    signed_gain=sign*(last.price/ref-1)*100
    extreme=(max([ref]+[b.high for b in bars]) if sign>0 else min([ref]+[b.low for b in bars]))
    pullback=max(0,sign*(extreme-last.price)/ref*100)
    recent=[b for b in bars if b.second>last.second-5]
    turnover=sum(b.turnover for b in bars)
    recent_turnover=sum(b.turnover for b in recent)
    if recent_turnover<=0 or event["turnover_usdt"]<=0:
        return result
    buys=sum(b.buy for b in recent)
    pressure=buys/recent_turnover if sign>0 else 1-buys/recent_turnover
    volume_ratio=(turnover/FOLLOWUP_SECONDS)/(event["turnover_usdt"]/event["window_seconds"])
    required_gain=max(.05,.10*abs(event["change_pct"]))
    max_pullback=max(.08,.25*abs(event["change_pct"]))
    confirmed=(signed_gain>=required_gain and pullback<=max_pullback and
               pressure>=.55 and volume_ratio>=.60)
    result.update(classification="continuing" if confirmed else "weakening",
                  price=last.price,change_since_signal_pct=round((last.price/ref-1)*100,4),
                  pullback_pct=round(pullback,4),directional_flow_pct=round(100*pressure,1),
                  volume_vs_signal=round(volume_ratio,3),last_trade_second=last.second)
    return result

def combined_followup(event,detector,now):
    follow=classify_followup(event,detector,now)
    trade_class=follow["classification"]
    quote=detector.book.followup(event,now)
    follow.update(quote,trade_classification=trade_class)
    if quote["book_classification"]=="insufficient":
        # A fresh trade-based warning still matters; never mark continuation without book data.
        if trade_class=="continuing":
            follow["classification"]="trade_only"
    elif quote["book_classification"]=="reversing":
        follow["classification"]="reversing_book"
    elif quote["book_classification"]=="weakening":
        follow["classification"]="weakening_book" if trade_class=="insufficient" else "weakening"
    elif trade_class=="insufficient":
        follow["classification"]="quote_only"
    elif trade_class!="continuing":
        follow["classification"]="mixed"
    # Only combined trade and book agreement is full continuation.
    return follow

async def delayed_followup(event, detector, queue, path, accepted_ms):
    await asyncio.sleep(FOLLOWUP_SECONDS)
    now=int(time.time()*1000)
    # Do not deliver a stale follow-up if the event loop was suspended.
    if now-accepted_ms>(FOLLOWUP_SECONDS+4)*1000:
        journal(path,{"kind":"followup_skipped","symbol":event["symbol"],"initial_exchange_ms":event["exchange_ms"],"reason":"late"})
        return
    follow=combined_followup(event,detector,now)
    follow["first_dispatch_end_ms"]=accepted_ms
    journal(path,{"kind":"followup",**follow})
    if queue.full():
        journal(path,{"kind":"dispatch","phase":"followup","symbol":event["symbol"],"initial_exchange_ms":event["exchange_ms"],"status":"queue_full"})
    else:
        queue.put_nowait((follow,None))

def event_message(event):
    if event.get("phase")=="followup":
        direction="ВВЕРХ" if event["direction"]=="UP" else "ВНИЗ"
        original=datetime.fromtimestamp(event["initial_exchange_ms"]/1000,MSK).strftime("%H:%M:%S")
        header=f'{event["symbol"]} • BingX | {direction} | сигнал {original} МСК'
        if event["classification"] in ("weakening_book","quote_only","trade_only","mixed","reversing_book"):
            cls=event["classification"]
            if cls=="reversing_book":
                return f'⚠️ НАБЛЮДАЕТСЯ ОТКАТ ОТ ЭКСТРЕМУМА\n{header}\nСередина стакана: {event["book_change_pct"]:+.2f}% с первого сигнала; откат {event["book_retrace_pct"]:.2f}%. Последние котировки пошли против первого импульса. Не прогноз и не указание входить.'
            if cls=="mixed":
                return f'⚠️ НЕТ СОГЛАСОВАННОГО ПОДТВЕРЖДЕНИЯ\n{header}\nСередина стакана: {event["book_change_pct"]:+.2f}% | сделки: {event["change_since_signal_pct"]:+.2f}%\nДанные по движению и обороту расходятся. Не прогноз.'
            if cls=="trade_only":
                return f'ℹ️ СДЕЛКИ В ТОМ ЖЕ НАПРАВЛЕНИИ, СТАКАН НЕ ПОДТВЕРЖДЁН\n{header}\nЗа {FOLLOWUP_SECONDS} сек: {event["change_since_signal_pct"]:+.2f}% | цена {event["price"]}\nНе подтверждение входа.'
            label="⚠️ СТАКАН: ИМПУЛЬС ОСЛАБ" if cls=="weakening_book" else "ℹ️ ЦЕНА ПРОДОЛЖАЕТСЯ, ОБЪЁМ НЕ ПОДТВЕРЖДЁН"
            return f'{label}\n{header}\nЗа {FOLLOWUP_SECONDS} сек: {event["book_change_pct"]:+.2f}% | середина стакана {event["book_mid"]:.8g}\nНедостаточно свежих сделок для полной проверки. Не прогноз.'
        if event["classification"]=="insufficient":
            return f'ℹ️ НЕТ ПОДТВЕРЖДЕНИЯ: недостаточно свежих данных\n{header}\nЧерез {FOLLOWUP_SECONDS} сек после сигнала. Не прогноз.'
        prefix="✅ ИМПУЛЬС ПРОДОЛЖАЕТСЯ" if event["classification"]=="continuing" else "⚠️ ИМПУЛЬС ОСЛАБ — РИСК РАЗВОРОТА"
        return (f'{prefix}\n{header}\nЗа {FOLLOWUP_SECONDS} сек: {event["change_since_signal_pct"]:+.2f}% | цена {event["price"]}\n'
                f'Темп оборота ×{event["volume_vs_signal"]:.2f} от первого окна; объём по направлению {event["directional_flow_pct"]:.0f}% за 5 сек\n'
                'Наблюдение, не прогноз и не указание входить.')
    when = datetime.fromtimestamp(event["exchange_ms"]/1000,MSK).strftime("%H:%M:%S МСК")
    prefix = "🟢 ВОЗМОЖНЫЙ ВЫНОС ВВЕРХ" if event["direction"]=="UP" else "🔴 ВОЗМОЖНЫЙ ПРОЛИВ"
    if event.get("window_seconds",15)>15: prefix += " — НАКОПЛЕННОЕ ДВИЖЕНИЕ"
    if event.get("extended"): prefix += " — ДВИЖЕНИЕ УЖЕ РАЗВИЛОСЬ"
    is_quote=event.get("origin")=="quote"
    price_label="середина стакана" if is_quote else "цена сделки"
    v=event.get("volume_multiple"); vol=f' | оборот ×{v:.1f}' if v is not None else ""
    flow=event.get("directional_flow_pct")
    flowline=f'\nДоля объёма по направлению: {flow:.0f}% за 5 сек' if flow is not None else ""
    source="Сделки и котировки в направлении импульса." if event.get("trade_confirmed") else ("Раннее наблюдение по стакану: объём сделок ещё не подтверждён." if is_quote else "Торговый поток; подтверждение стаканом пока отсутствует.")
    if event.get("book_conflict"): source += " ⚠️ Стакан против направления."
    return f'{prefix} {event["symbol"]} • {event["venue"]}\n{event["change_pct"]:+.2f}% / {event["window_seconds"]} сек | {price_label} {event["price"]:.8g}\n{when}{vol}{flowline}\n{source}\nПроверка через 30 сек. Это наблюдение, не прогноз.'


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

async def sender(queue,path,follow_tasks):
    while True:
        event, detector = await queue.get()
        try:
            started = int(time.time()*1000)
            age = started-event["exchange_ms"]
            r = {"status":"expired"} if age>5_000 else await asyncio.to_thread(telegram_send,event_message(event))
            completed = int(time.time()*1000)
            phase=event.get("phase","initial")
            record={"kind":"dispatch","phase":phase,"symbol":event["symbol"],"dispatch_start_ms":started,"dispatch_end_ms":completed,"queue_ms":started-event["detected_ms"],**r}
            if phase=="initial":
                record.update(exchange_ms=event["exchange_ms"],exchange_to_dispatch_end_ms=completed-event["exchange_ms"])
            else:
                record.update(initial_exchange_ms=event["initial_exchange_ms"],classification=event["classification"],first_to_followup_dispatch_end_ms=completed-event["first_dispatch_end_ms"])
            journal(path,record)
            # Follow up only on an initial notification accepted by Telegram (or explicit dry-run).
            if phase=="initial" and detector is not None and r["status"] in ("telegram_accepted","dry_run"):
                task=asyncio.create_task(delayed_followup(event,detector,queue,path,completed))
                follow_tasks.add(task)
                task.add_done_callback(follow_tasks.discard)
        finally:
            queue.task_done()

def decode(message):
    if isinstance(message,bytes):
        message=gzip.decompress(message).decode() if message[:2]==b"\x1f\x8b" else message.decode()
    return message

async def stream(symbols, queue, path, stats):
    import websockets
    while True:
        detectors={s:Detector(s) for s in symbols}
        try:
            async with websockets.connect(WS,open_timeout=10,max_size=2**20,ping_interval=20,ping_timeout=15) as ws:
                for i,s in enumerate(symbols):
                    for topic in ("trade","depth20"):
                        await ws.send(json.dumps({"id":str(i)+"-"+topic,"reqType":"sub","dataType":s+"@"+topic}))
                        await asyncio.sleep(.035)
                journal(path,{"kind":"connected","symbols":len(symbols),"at_ms":int(time.time()*1000)})
                while True:
                    message=decode(await asyncio.wait_for(ws.recv(),timeout=30))
                    received=int(time.time()*1000)
                    if message.lower()=="ping":
                        await ws.send("Pong")
                        continue
                    payload=json.loads(message)
                    if payload.get("code",0)!=0:
                        journal(path,{"kind":"subscription_error","code":payload.get("code"),"at_ms":received})
                        continue
                    typ=payload.get("dataType","")
                    if typ.endswith("@depth20"):
                        s=typ.split("@")[0]
                        data=payload.get("data")
                        if s in detectors and isinstance(data,dict):
                            ts=int(payload["ts"])
                            if detectors[s].book.update(ts,data["bids"],data["asks"],received):
                                stats["book_seen"].add(s)
                                stats["book_count"]+=1
                                stats["book_delays"].append(received-ts)
                                qevent=quote_event(detectors[s],received)
                                if qevent:
                                    primary_queue(qevent,detectors[s],queue,path)
                            else:
                                stats["book_invalid"]+=1
                        continue
                    if not payload.get("dataType","").endswith("@trade") or not isinstance(payload.get("data"),list):
                        continue
                    for d in payload["data"]:
                        if d.get("s") not in detectors or not isinstance(d.get("m"),bool):
                            continue
                        ts=int(d["T"])
                        stats["seen"].add(d["s"]); stats["count"]+=1
                        delay=received-ts
                        if 0<=delay<2000:
                            stats["delays"].append(delay)
                        else:
                            stats["invalid_delays"]+=1
                        event=detectors[d["s"]].trade(ts,float(d["p"]),float(d["q"]),int(d["t"]),received,d["m"])
                        if event:
                            detector=detectors[d["s"]]
                            ok,reason,fields=detector.book.initial_gate(event,received)
                            event.update(fields,origin="trade",trade_confirmed=ok,
                                         extended=abs(event["change_pct"])>2.5*event["threshold_pct"],
                                         book_conflict=reason=="book_opposing")
                            if ok or reason in ("quote_stale","quote_gap"):
                                primary_queue(event,detector,queue,path)
                            else:
                                journal(path,{"kind":"book_trade_disagreement","reason":reason,**event})
        except asyncio.CancelledError:
            for detector in detectors.values():
                detector.connected=False
                detector.book.quotes.clear()
            raise
        except Exception as e:
            for detector in detectors.values():
                detector.connected=False
                detector.book.quotes.clear()
            journal(path,{"kind":"gap","error_type":type(e).__name__,"at_ms":int(time.time()*1000)})
            await asyncio.sleep(5)

async def heartbeat(path,stats):
    while True:
        await asyncio.sleep(60)
        delay=sorted(stats["delays"])
        journal(path,{"kind":"health","at_ms":int(time.time()*1000),"seen":len(stats["seen"]),"trades":stats["count"],"book_seen":len(stats["book_seen"]),"book_count":stats["book_count"],"book_invalid":stats["book_invalid"],"book_p50_ms":statistics.median(stats["book_delays"]) if stats["book_delays"] else None,"exchange_to_process_p50_ms":statistics.median(delay) if delay else None,"p95_ms":delay[min(len(delay)-1,int(.95*len(delay)))] if delay else None,"stale_or_clock_skew_trades":stats["invalid_delays"]})

async def run(symbols,path,seconds):
    queue=asyncio.Queue(maxsize=30)
    stats={"seen":set(),"count":0,"invalid_delays":0,"delays":collections.deque(maxlen=20000),"book_seen":set(),"book_count":0,"book_invalid":0,"book_delays":collections.deque(maxlen=20000)}
    follow_tasks=set()
    tasks=[asyncio.create_task(sender(queue,path,follow_tasks)),asyncio.create_task(heartbeat(path,stats))]
    tasks.extend(asyncio.create_task(stream(symbols[i:i+20],queue,path,stats)) for i in range(0,len(symbols),20))
    try:
        if seconds: await asyncio.sleep(seconds)
        else: await asyncio.Event().wait()
    finally:
        for t in tasks:t.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        remaining=list(follow_tasks)
        for task in remaining: task.cancel()
        await asyncio.gather(*remaining,return_exceptions=True)
        delay=sorted(stats["delays"])
        print(json.dumps({"subscribed":len(symbols),"seen":len(stats["seen"]),"trades":stats["count"],"stale_or_clock_skew_trades":stats["invalid_delays"],"exchange_to_process_p50_ms":statistics.median(delay) if delay else None,"p95_ms":delay[min(len(delay)-1,int(.95*len(delay)))] if delay else None,"note":"not phone receipt latency"}),flush=True)

def self_test():
    for sign in (-1,1):
        d=Detector("ALT-USDT")
        def feed(s,p,q,i=None):
            return d.trade(s*1000,p,q,s if i is None else i,s*1000+100,buyer_maker=sign<0)
        for t in range(201):
            assert not feed(t,100,10)
        found=[]
        for t in range(201,231):
            e=feed(t,100+sign*(t-200)*.1,100)
            if e: found.append(e)
        assert len(found)==1 and found[0]["direction"]==("UP" if sign>0 else "DOWN")
        assert not feed(231,100+sign*3.1,100,i=230)
        assert not feed(300,100+sign*9,99) # gap removes baseline
    for sign in (-1,1):
        d=Detector("ALT-USDT")
        def feed(s,p,q,maker=False):
            return d.trade(s*1000,p,q,s,s*1000+100,maker)
        for t in range(201): assert not feed(t,100,10)
        # Cross threshold with opposite aggressor imbalance: no alert.
        for t in range(201,211):
            assert not feed(t,100+sign*(t-200)*.1,100,maker=sign>0)
        # Price retraces even though the direction flow now supports the impulse.
        for t in range(211,216):
            assert not feed(t,100+sign*(1-(t-210)*.04),100,maker=sign<0)
    for sign in (-1,1):
        for case in ("continuing","weakening","insufficient"):
            d=Detector("ALT-USDT")
            for t in range(201):
                d.trade(t*1000,100,10,t,t*1000+100,buyer_maker=sign<0)
            event=None
            for t in range(201,231):
                event=d.trade(t*1000,100+sign*(t-200)*.1,100,t,t*1000+100,buyer_maker=sign<0)
                if event: break
            assert event and event_message(event).startswith("🟢" if sign>0 else "🔴")
            start=event["exchange_ms"]//1000
            for k in range(1,31):
                if case=="insufficient" and k>10: break
                movement=sign*.04*k if case=="continuing" else -sign*.04*k
                d.trade((start+k)*1000,event["price"]+movement,100,start+k,(start+k)*1000+100,buyer_maker=(sign<0 if case=="continuing" else sign>0))
            f=classify_followup(event,d,(start+30)*1000+200)
            assert f["classification"]==case,(sign,case,f)
            assert event_message(f).startswith({"continuing":"✅","weakening":"⚠️","insufficient":"ℹ️"}[case])
            assert f["followup_seconds"]==30
    for sign in (-1,1):
        d=Detector("ALT-USDT")
        q=asyncio.Queue()
        for k in range(361):
            ts=k*500
            price=100
            assert d.book.update(ts,[[price-.005,100]],[[price+.005,100]],ts+100)
            assert quote_event(d,ts+100) is None
        # 0.01%/s: never reaches 0.4% in 15s but crosses it in 60s.
        first=None
        for k in range(361,501):
            ts=k*500; price=100*(1+sign*(k-360)*.00005)
            assert d.book.update(ts,[[price-.005,100]],[[price+.005,100]],ts+100)
            e=quote_event(d,ts+100)
            if e and first is None:
                first=e; d.primary_armed[e["direction"]]=False; d.primary_last[e["direction"]]=ts//1000
            elif e: raise AssertionError("duplicate")
        assert first and first["window_seconds"]==60,(sign,first)
        assert first["direction"]==("UP" if sign>0 else "DOWN")
        assert abs(first["change_pct"])<.43
        assert "НАКОПЛЕННОЕ" in event_message(first)
        # Data gap cannot be bridged.
        ts=260000; price=100
        d.book.update(ts,[[price-.005,100]],[[price+.005,100]],ts+100)
        assert quote_event(d,ts+100) is None
    for sign in (-1,1):
        d=Detector("ALT-USDT")
        first=None
        for k in range(801):
            ts=k*500; price=100*(1+sign*max(k-360,0)*.000025)
            assert d.book.update(ts,[[price-.005,100]],[[price+.005,100]],ts+100)
            first=quote_event(d,ts+100)
            if first:break
        assert first and first["window_seconds"]==180,(sign,first)
        assert abs(first["change_pct"])<.83 and first["direction"]==("UP" if sign>0 else "DOWN")
    print("PASS: 60s and 180s slow movement, both directions, gap and dedup")
    print("PASS: initial colors, both directions, duplicate, cooldown, gap, opposing flow, retracement; 30s followup continuation, weakening, no data")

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

