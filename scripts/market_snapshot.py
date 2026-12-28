"""Public USDT perpetual data, aligned to one completed 15-minute candle."""
import json
import math
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import coinglass_summary
import market_news

SYMBOLS = ("BTC", "ETH", "ZEC", "SOL")
BINGX = "https://open-api.bingx.com"
BYBIT = "https://api.bytick.com"
BINANCE = "https://fapi.binance.com"
BAR = 15 * 60_000
CLOCKS = {
    "bingx": (BINGX + "/openApi/swap/v2/server/time", lambda p: p["data"]["serverTime"]),
    "binance": (BINANCE + "/fapi/v1/time", lambda p: p["serverTime"]),
}


def fetch(url, **params):
    if params:
        url += "?" + urlencode(params)
    req = Request(url, headers={"Accept": "application/json", "User-Agent": "PublicMarketScanner/1.3"})
    with urlopen(req, timeout=8) as response:
        payload = json.load(response)
    if isinstance(payload, dict) and any(str(payload[k]) != "0" for k in ("code", "retCode") if k in payload):
        raise ValueError("Exchange returned an error")
    return payload


def optional(fn, *args):
    try:
        return fn(*args)
    except (OSError, URLError, ValueError, TypeError, KeyError, IndexError, OverflowError, AttributeError):
        return None


def number(value):
    if isinstance(value, bool):
        raise ValueError("Expected number")
    n = float(value)
    if not math.isfinite(n):
        raise ValueError("Expected finite number")
    return n


def clock(venue):
    url, parse = CLOCKS[venue]
    stamp = int(parse(fetch(url)))
    if abs(stamp - time.time() * 1000) > 90_000:
        raise ValueError("Clock is stale")
    return stamp


def price_structure(series):
    # The last bar is tested against pivots that were already confirmed before it opened.
    high, low, close = series[-1]
    result = {"high": high, "low": low,
              "priorHigh": max(bar[0] for bar in series[-17:-1]),
              "priorLow": min(bar[1] for bar in series[-17:-1])}
    for side, index, extreme in (("High", 0, max), ("Low", 1, min)):
        for i in range(len(series)-4, 1, -1):
            level = series[i][index]
            nearby = series[i-2:i] + series[i+1:i+3]
            if level == extreme(level, *(bar[index] for bar in nearby)) and all(
                    level != bar[index] for bar in nearby):
                previous_closes = [bar[2] for bar in series[i+1:-1]]
                if (index == 0 and max(previous_closes) <= level) or (
                        index == 1 and min(previous_closes) >= level):
                    result["pivot" + side] = level
                break
    return result


def candles(venue, coin, end):
    sym = coin + "USDT"
    if venue == "bingx":
        rows = fetch(BINGX + "/openApi/swap/v3/quote/klines", symbol=coin+"-USDT", interval="15m",
                     startTime=end-18*BAR, endTime=end-1, limit=20)["data"]
        items = ((r["time"], r["high"], r["low"], r["close"]) for r in rows)
    elif venue == "bybit":
        reply = fetch(BYBIT + "/v5/market/kline", category="linear", symbol=sym,
                      interval=15, start=end-2*BAR, end=end-1, limit=4)
        if int(reply["time"]) < end or reply["result"]["symbol"] != sym:
            return None
        rows = reply["result"]["list"]
        items = ((r[0], r[2], r[3], r[4]) for r in rows)
    else:
        rows = fetch(BINANCE + "/fapi/v1/klines", symbol=sym, interval="15m",
                     startTime=end-2*BAR, endTime=end-1, limit=4)
        items = ((r[0], r[2], r[3], r[4]) for r in rows)

    bars = {}
    for stamp, h, l, c in items:
        stamp = int(stamp)
        if stamp % BAR or stamp >= end:
            continue
        high, low, close = number(h), number(l), number(c)
        if 0 < low <= close <= high:
            bars[stamp] = (high, low, close)
    last = bars.get(end-BAR)
    if last is None:
        return None
    high, low, close = last
    result = {"close": close}
    if venue != "bingx":
        return result
    result.update(high=high, low=low)
    history = [bars.get(t) for t in range(end-17*BAR, end-BAR, BAR)]
    if all(history):
        result.update(price_structure(history + [last]))
    return result


def funding(coin, end):
    sym = coin + "-USDT"
    rows = fetch(BINGX + "/openApi/swap/v2/quote/fundingRate", symbol=sym, startTime=end-86_400_000,
                 endTime=end, limit=32)["data"]
    rows = [r for r in rows if r.get("symbol") == sym and 0 < int(r["fundingTime"]) <= end]
    if rows:
        last = max(rows, key=lambda x: int(x["fundingTime"]))
        return {"rate": number(last["fundingRate"]), "time": int(last["fundingTime"])}


def open_interest(coin, end):
    sym = coin + "USDT"
    rows = fetch(BINANCE + "/futures/data/openInterestHist", symbol=sym, period="15m",
                 startTime=end-5*BAR, endTime=end, limit=8)
    pts = {int(r["timestamp"]):r for r in rows if r.get("symbol") == sym}
    if end not in pts:
        return None
    result = {"usd": number(pts[end]["sumOpenInterestValue"]), "time": end}
    if end-4*BAR in pts:
        old = number(pts[end-4*BAR]["sumOpenInterest"])
        if old > 0:
            result["change1h"] = number(pts[end]["sumOpenInterest"]) / old - 1
    return result


def bingx_interest(coin):
    symbol = coin + "-USDT"
    payload = fetch(BINGX + "/openApi/swap/v2/quote/openInterest", symbol=symbol)["data"]
    if payload.get("symbol") != symbol:
        return None
    stamp = int(payload["time"])
    value = number(payload["openInterest"])
    if value >= 0 and abs(time.time()*1000 - stamp) < 300_000:
        # The exchange already returns a one-sided quote-currency notional.
        return {"usdt": value, "time": stamp}


def shares(coin, end, series):
    sym = coin + "USDT"
    rows = fetch(BINANCE + "/futures/data/" + series, symbol=sym, period="15m",
                 startTime=end-BAR, endTime=end, limit=3)
    for r in rows:
        if r.get("symbol") == sym and int(r["timestamp"]) == end:
            long, short = number(r["longAccount"]), number(r["shortAccount"])
            if 0 <= long <= 1 and 0 <= short <= 1 and abs(long+short-1) < 0.001:
                return {"long": long, "short": short, "time": end}


def collect():
    with ThreadPoolExecutor(max_workers=6) as pool:
        clocks = dict(zip(CLOCKS, pool.map(lambda v: optional(clock, v), CLOCKS)))
        valid = [t for t in clocks.values() if t is not None]
        now = int(time.time() * 1000)
        end = min(valid, default=now) // BAR * BAR
        tasks = {}
        news = pool.submit(optional, market_news.headlines, now / 1000)
        for coin in SYMBOLS:
            tasks[coin, "coinglass"] = pool.submit(optional, coinglass_summary.summary, coin, now)
            tasks[coin, "bybit"] = pool.submit(optional, candles, "bybit", coin, end)
            for venue in CLOCKS:
                if clocks[venue]:
                    tasks[coin, venue] = pool.submit(optional, candles, venue, coin, end)
            tasks[coin, "oiBingx"] = pool.submit(optional, bingx_interest, coin)
            if clocks["bingx"]:
                tasks[coin, "fundingBingx"] = pool.submit(optional, funding, coin, end)
            if clocks["binance"]:
                tasks[coin, "oiBinance"] = pool.submit(optional, open_interest, coin, end)
                tasks[coin, "accountsBinance"] = pool.submit(
                    optional, shares, coin, end, "globalLongShortAccountRatio")
                tasks[coin, "positionsTopBinance"] = pool.submit(
                    optional, shares, coin, end, "topLongShortPositionRatio")
        symbols = {coin: {} for coin in SYMBOLS}
        for (coin, key), job in tasks.items():
            value = job.result()
            if value is not None:
                symbols[coin][key] = value
    if not any(any(v in row for v in ("coinglass", "bingx", "binance")) for row in symbols.values()):
        raise RuntimeError("No primary market data")
    return {"version": 1, "closeTime": end, "symbols": symbols, "news": news.result() or []}


if __name__ == "__main__":
    snapshot = collect()
    Path(sys.argv[1]).write_text(json.dumps(snapshot, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    print("Candle close", snapshot["closeTime"], {s:list(row) for s,row in snapshot["symbols"].items()})
