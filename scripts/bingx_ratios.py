"""Publish the latest verified ACCOUNT reading for each requested BingX perpetual."""
import hashlib
import hmac
import json
import math
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

SYMBOLS = ("BTC-USDT", "ETH-USDT", "ZEC-USDT", "SOL-USDT")
BASE_URL = "https://open-api.bingx.com"
RATIO_PATH = "/openApi/swap/v1/longShortRatio/history"
WINDOW = "12h"


class NoRedirect(HTTPRedirectHandler):
    # A signed request and its API key are only for the official endpoint.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def account_history(symbol, key, secret):
    params = {"interval": WINDOW, "ratioType": "ACCOUNT", "symbol": symbol,
              "timestamp": str(time.time_ns() // 1_000_000)}
    query = urlencode(sorted(params.items()))
    signature = hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()
    request = Request(f"{BASE_URL}{RATIO_PATH}?{query}&signature={signature}",
                      headers={"X-BX-APIKEY": key, "Accept": "application/json"})
    with build_opener(NoRedirect()).open(request, timeout=10) as response:
        return json.load(response)


def identifier(value):
    return "".join(ch for ch in str(value or "").upper() if ch.isalnum())


def scope_of(series, data):
    # The chart also carries market-wide observations. A BingX URL or an
    # ACCOUNT label on its own does not identify which exchange's accounts it counts.
    venue = identifier(series.get("exchange") or data.get("exchange"))
    scope = identifier(series.get("sourceScope") or data.get("sourceScope"))
    if venue and venue != "BINGX":
        return "other"
    if scope in {"AGGREGATE", "AGGREGATED", "MARKETWIDE", "NETWORKWIDE", "ALL",
                 "MARKET", "GLOBAL", "ALLEXCHANGES", "CROSSEXCHANGE", "MULTIEXCHANGE"}:
        return "market"
    if scope in {"BINGX", "BINGXONLY"}:
        return "bingx"
    if venue == "BINGX" and scope in {"", "EXCHANGE", "SINGLEEXCHANGE", "EXCHANGEONLY", "VENUE", "LOCAL"}:
        return "bingx"
    return "unverified"


def ratio_point(series, now):
    best = None
    points = series.get("points")
    if not isinstance(points, list):
        return None
    for point in points:
        if not isinstance(point, dict):
            continue
        try:
            if isinstance(point.get("ratio"), bool) or isinstance(point.get("time"), bool):
                continue
            ratio = float(point["ratio"])
            stamp = int(point["time"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(ratio) or ratio < 0 or not 1_000_000_000_000 <= stamp <= now + 60_000:
            continue
        if best is None or stamp > best["time"]:
            best = {"time": stamp, "ratio": ratio}
    return best


def reading(payload, symbol, now):
    if isinstance(payload, dict) and str(payload.get("code")) == "100413":
        return {"status": "access_denied"}
    if not isinstance(payload, dict) or str(payload.get("code")) != "0":
        return {"status": "api_error"}
    data = payload.get("data") or {}
    if not isinstance(data, dict) or not data:
        return {"status": "no_data"}
    if data.get("symbol") != symbol or data.get("interval") != WINDOW:
        return {"status": "invalid_data"}
    series = data.get("series")
    if not isinstance(series, list):
        return {"status": "invalid_data"}
    accounts = [s for s in series if isinstance(s, dict)
                and s.get("ratioType") == "ACCOUNT"]
    if not accounts:
        return {"status": "no_data"}
    local = [s for s in accounts if scope_of(s, data) == "bingx"]
    if not local:
        return {"status": "no_venue_data"}
    points = [p for s in local if (p := ratio_point(s, now)) is not None]
    if not points:
        return {"status": "no_data"}
    point = max(points, key=lambda p: p["time"])
    step = str(data.get("pointInterval") or "")
    return {"status": "ok", "scope": "bingx", "pointInterval": step, **point}


def collect(key, secret):
    if not key or not secret:
        return {"version": 1, "status": "needs_key", "symbols": {}}
    rows = {}
    for symbol in SYMBOLS:
        if rows:
            time.sleep(0.65)
        try:
            payload = account_history(symbol, key, secret)
            rows[symbol] = reading(payload, symbol, time.time_ns() // 1_000_000)
        except HTTPError as exc:
            rows[symbol] = {"status": "access_denied" if exc.code in (401, 403) else "api_error"}
        except (URLError, OSError, ValueError):
            rows[symbol] = {"status": "api_error"}
    return {"version": 1, "status": "ready", "symbols": rows}


if __name__ == "__main__":
    snapshot = collect(os.getenv("BINGX_API_KEY"), os.getenv("BINGX_API_SECRET"))
    Path(sys.argv[1]).write_text(json.dumps(snapshot, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print("BingX:", snapshot["status"], {k: v["status"] for k, v in snapshot["symbols"].items()})
