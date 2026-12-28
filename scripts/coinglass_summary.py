"""Read the timestamped, public futures overview for a coin on CoinGlass."""
from datetime import datetime
from html.parser import HTMLParser
import math
import re
from urllib.request import Request, urlopen

BASE = "https://www.coinglass.com/currencies/"
MONEY = r"\$\s*([\d,]+(?:\.\d+)?)\s*([KMBT]?)\b"
SCALE = {"": 1, "K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = False

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript"}:
            self.hidden = True

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript"}:
            self.hidden = False

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def money(match, offset=1):
    value = float(match[offset].replace(",", "")) * SCALE[match[offset+1]]
    if not math.isfinite(value):
        raise ValueError("Invalid USD value")
    return value


def parse_summary(coin, html, now):
    parser = VisibleText()
    parser.feed(html)
    text = " ".join(" ".join(parser.parts).split()).replace("−", "-")
    marker = re.search(r"Data updated (\d{4}-\d\d-\d\d \d\d:\d\d) \(UTC([+-]\d{1,2})\)", text)
    if not marker:
        return None
    date = datetime.strptime(f"{marker[1]} {int(marker[2]):+03d}00", "%Y-%m-%d %H:%M %z")
    stamp = int(date.timestamp() * 1000)
    if not now - 86_400_000 <= stamp <= now + 60_000:
        return None
    summary = text[marker.end():marker.end()+2400]
    _, heading, overview = summary.partition(coin + " Futures Market Overview")
    if not heading:
        return None
    overview = overview.split("What Is ", 1)[0][:1250]
    result = {"time": stamp}
    oi = re.search(rf"Total {coin} futures open interest is {MONEY}", overview)
    volume = re.search(rf"past 24 hours, {coin} futures volume was {MONEY}", overview)
    funding = re.search(r"OI-weighted funding rate is ([+-]?\d+(?:\.\d+)?)\s*%", overview)
    if oi:
        result["openInterestUsd"] = money(oi)
        change = re.match(r"\s*, (up|down) (\d+(?:\.\d+)?)% over 24 hours", overview[oi.end():])
        if change:
            result["change24h"] = float(change[2]) / 100 * (1 if change[1] == "up" else -1)
    if volume:
        result["volume24hUsd"] = money(volume)
    if funding:
        result["weightedFunding"] = float(funding[1]) / 100
    liquidations = re.search(
        rf"past 24 hours, tracked {coin} futures liquidations totaled {MONEY}\s*, "
        rf"including {MONEY} in longs and {MONEY} in shorts", overview)
    if liquidations:
        total, longs, shorts = (money(liquidations, i) for i in (1, 3, 5))
        if abs(total-longs-shorts) <= max(total * 0.02, 1):
            result.update(liquidatedLongUsd=longs, liquidatedShortUsd=shorts, liquidated24hUsd=total)
    return result if len(result) > 1 else None


def summary(coin, now):
    request = Request(BASE + coin, headers={"User-Agent": "PublicMarketScanner/1.3", "Accept-Language": "en"})
    with urlopen(request, timeout=12) as response:
        return parse_summary(coin, response.read(2_000_000).decode("utf-8"), now)
