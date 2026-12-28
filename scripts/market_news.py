"""Short links to recent public headlines. The source supplies each publication time."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import json
import re
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from xml.etree import ElementTree

FEEDS = {
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "Cointelegraph": "https://cointelegraph.com/rss",
    "Telegram · Binance": "https://t.me/s/binance_announcements",
}
PROJECTS = {"BTC": "bitcoin/bitcoin", "ETH": "ethereum/go-ethereum", "ZEC": "zcash/zcash", "SOL": "anza-xyz/agave"}
NAMES = {"BTC": "Bitcoin", "ETH": "Ethereum", "SOL": "Solana", "ZEC": "Zcash"}


class Announcements(HTMLParser):
    def __init__(self):
        super().__init__()
        self.posts = []
        self.post = None
        self.in_text = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        link = attributes.get("data-post", "")
        if re.fullmatch(r"binance_announcements/\d+", link, re.I):
            self.post = {"url": "https://t.me/" + link, "text": ""}
            self.in_text = False
        if self.post is None:
            return
        if "tgme_widget_message_text" in attributes.get("class", "").split():
            self.in_text = True
        if self.in_text and tag == "br":
            self.post["text"] += "\n"
        if tag == "time" and "datetime" in attributes:
            self.post["time"] = datetime.fromisoformat(attributes["datetime"]).timestamp()
            self.posts.append(self.post)
            self.post = None

    def handle_data(self, data):
        if self.post and self.in_text:
            self.post["text"] += data

    def handle_endtag(self, tag):
        if tag == "div":
            self.in_text = False


def stories(source, address):
    request = Request(address, headers={"User-Agent": "PublicMarketScanner/1.3"})
    with urlopen(request, timeout=7) as response:
        body = response.read(2_000_000)
    if source.startswith("Telegram"):
        parser = Announcements()
        parser.feed(body.decode())
        for post in parser.posts:
            yield post["text"].strip().split("\n")[0], post["url"], post["time"]
    elif source in PROJECTS:
        for release in json.loads(body):
            if release.get("published_at") and not release.get("draft"):
                yield (source + " · " + PROJECTS[source] + " " + release["tag_name"],
                       release["html_url"], datetime.fromisoformat(release["published_at"]).timestamp())
    else:
        for item in ElementTree.fromstring(body).iter("item"):
            if not item.findtext("pubDate"):
                continue
            yield item.findtext("title"), item.findtext("link"), parsedate_to_datetime(item.findtext("pubDate")).timestamp()


def recent(source_url, now):
    source, address = source_url
    result = []
    try:
        for title, url, seconds in stories(source, address):
            if not title or not url or not now-48*3600 <= seconds <= now:
                continue
            host = urlparse(url).hostname
            if host not in {"www.coindesk.com", "coindesk.com", "cointelegraph.com", "t.me", "github.com"}:
                continue
            coins = [ticker for ticker, name in NAMES.items() if re.search(
                rf"\b(?:{ticker}(?:USDT)?|{name})\b", title, re.I)]
            if coins:
                label = "GitHub" if source in PROJECTS else source
                result.append({"title": title.strip()[:170], "url": url, "time": int(seconds*1000),
                               "source": label, "coins": coins})
    except (OSError, ValueError, TypeError, KeyError, ElementTree.ParseError):
        pass
    return result


def headlines(now):
    sources = {**FEEDS, **{c: f"https://api.github.com/repos/{project}/releases?per_page=3"
                           for c, project in PROJECTS.items()}}
    with ThreadPoolExecutor(max_workers=4) as pool:
        groups = pool.map(lambda entry: recent(entry, now), sources.items())
    items = {article["url"]: article for group in groups for article in group}
    return sorted(items.values(), key=lambda article: article["time"], reverse=True)[:40]
