"""Public macro calendar and news timeline for the seven-hour forward check.

No forecast reads this file. Calendar times, publisher timestamps and the
first successful observation by this collector are three different fields.
"""
import argparse
import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
import json
from pathlib import Path
import re
import time
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

HOUR = 3600000
START = int(datetime.fromisoformat('2026-12-29T02:00:00+03:00').timestamp()*1000)
END = START + 7*HOUR
NY = ZoneInfo('America/New_York')
TOKYO = ZoneInfo('Asia/Tokyo')
CAL = {
    'ФРС': ('https://www.federalreserve.gov/json/calendar.json', 'https://www.federalreserve.gov/newsevents/calendar.htm'),
    'BLS': ('https://www.bls.gov/schedule/news_release/bls.ics', 'https://www.bls.gov/schedule/'),
    'BEA': ('https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics', 'https://www.bea.gov/news/schedule'),
    'Банк Японии': ('https://www.boj.or.jp/en/about/calendar/index.htm', 'https://www.boj.or.jp/en/about/calendar/index.htm'),
}
OFFICIAL = {
    'ФРС': 'https://www.federalreserve.gov/feeds/press_monetary.xml',
    'ФРС · речи': 'https://www.federalreserve.gov/feeds/speeches_and_testimony.xml',
    'ЕЦБ': 'https://www.ecb.europa.eu/rss/press.html',
    'Банк Японии': 'https://www.boj.or.jp/en/rss/whatsnew.xml',
    'Банк Японии · данные': 'https://www.boj.or.jp/en/rss/statistics.xml',
    'BEA': 'https://apps.bea.gov/rss/rss.xml',
    'BLS · CPI': 'https://www.bls.gov/feed/cpi.rss',
    'BLS · PPI': 'https://www.bls.gov/feed/ppi.rss',
    'BLS · занятость': 'https://www.bls.gov/feed/empsit.rss',
    'BLS · вакансии': 'https://www.bls.gov/feed/jolts.rss',
    'Банк России': 'https://www.cbr.ru/rss/RssPress',
}
PRESS = {
    'Новости ООН': 'https://news.un.org/feed/subscribe/ru/news/all/rss.xml',
    'BBC · русский': 'https://feeds.bbci.co.uk/russian/rss.xml',
    'BBC · экономика': 'https://feeds.bbci.co.uk/news/business/rss.xml',
    'CNBC · мир': 'https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100727362',
    'CNBC · политика': 'https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000113',
    'Financial Times': 'https://www.ft.com/world?format=rss',
    'Al Jazeera': 'https://www.aljazeera.com/xml/rss/all.xml',
}
TOPICS = [
    ('Торговля и санкции', r'sanction|embargo|tariff|export (?:ban|limit|control|curb)|chip export|trade (?:deal|war|talk)|санкци|эмбарго|пошлин|тариф|экспорт'),
    ('Энергия и поставки', r'\boil\b|\bgas\b|brent|crude|opec|pipeline|hormuz|red sea|shipping|energy|нефт|газопровод|опек|энерго|ормуз|судоход'),
    ('Политика и конфликты', r'airstrike|military|missile|ceasefire|invasion|\bwar\b|peace talks|nuclear|\b(?:us|u\.s\.|israel|iran|china|russia|nato) (?:attacks?|strikes?)|strikes? (?:on|in)|election|government shutdown|white house|geopolit|taiwan|войн|ракет|обстрел|перемир|удар\w* (?:сша|по|израил)|выбор\w* (?:в|президент)|военн|ядерн|тайван|конфликт|белый дом|мирн\w* переговор'),
    ('Ставки и экономика', r'\bfed\b|fomc|federal reserve|central bank|interest rate|rate (?:cuts?|hikes?)|unemployment|payroll|\b(?:pce|cpi|ppi|gdp|ecb|boj|pmi)\b|inflation|jobs report|recession|bond yield|treasur(?:y|ies)|фрс|центробанк|ввп|инфляц|безработиц|ключев\w* ставк|ецб|рецесси'),
    ('Рынки', r'\bdollar\b|\byen\b|\bstocks?\b|nasdaq|s&p 500|\byields\b|\bmarkets\b|биржев|индекс доллар|облигаци|фондов\w* рын'),
]
HOSTS = {
    'www.federalreserve.gov', 'www.bls.gov', 'www.bea.gov', 'apps.bea.gov', 'www.boj.or.jp',
    'www.ecb.europa.eu', 'www.cbr.ru', 'news.un.org', 'www.bbc.com', 'www.bbc.co.uk',
    'www.cnbc.com', 'www.ft.com', 'www.aljazeera.com', 'www.coindesk.com', 'coindesk.com',
    'cointelegraph.com', 't.me', 'github.com'
}
LABELS = {
    'FOMC Minutes':'Протокол заседания FOMC', 'FOMC Meeting':'Заседание FOMC',
    'FOMC Press Conference':'Пресс-конференция ФРС', 'H.15 - Selected Interest Rates':'Справочные ставки H.15',
    'H.4.1 - Factors Affecting Reserve Balances':'Баланс ФРС H.4.1',
    'Metropolitan Area Employment and Unemployment (Monthly)':'Занятость и безработица в городских агломерациях США',
    'Consumer Price Index':'Потребительская инфляция США (CPI)',
    'Producer Price Index':'Цены производителей США (PPI)',
    'Employment Situation':'Занятость в США (включая NFP)',
    'Job Openings and Labor Turnover Survey':'Вакансии и движение рабочей силы (JOLTS)',
    'Personal Income and Outlays':'Личные доходы и расходы США (включая PCE)',
    'GDP':'ВВП США', 'Gross Domestic Product':'ВВП США',
    'Average Contract Interest Rates on Loans and Discounts':'Средние ставки по кредитам и учёту векселей',
    'Payment and Settlement Statistics':'Статистика платежей и расчётов',
    'Summary of Opinions at the Monetary Policy Meeting':'Мнения участников заседания по денежной политике',
    'Monetary Base':'Денежная база',
}
ATOM = '{http://www.w3.org/2005/Atom}'


def clean(text):
    return ' '.join(unescape(text or '').split())[:170]


def link(url):
    u = urlsplit(url)
    if u.hostname not in HOSTS or u.netloc != u.hostname or not u.path:
        raise ValueError('Unknown link')
    if u.scheme != 'https' and not (u.scheme == 'http' and u.hostname == 'www.boj.or.jp'):
        raise ValueError('Unsafe scheme')
    return urlunsplit(('https', u.netloc, u.path, u.query if u.hostname == 'www.cbr.ru' else '', ''))


def stamp(dt):
    if dt.tzinfo is None:
        raise ValueError('Missing timezone')
    return int(dt.timestamp()*1000)


def load(address):
    request = Request(address, headers={'User-Agent':'PublicMarketScanner/1.7'})
    with urlopen(request, timeout=7) as response:
        body = response.read(2_000_001)
    if len(body) > 2_000_000:
        raise ValueError('Oversize feed')
    return body


def ical(text):
    text = re.sub(r'\r?\n[ \t]', '', text)
    if 'BEGIN:VEVENT' not in text:
        raise ValueError('Empty calendar')
    for section in text.split('BEGIN:VEVENT')[1:]:
        lines = section.split('END:VEVENT', 1)[0].splitlines()
        data = {s.split(':',1)[0]:s.split(':',1)[1] for s in lines if ':' in s}
        if data.get('STATUS') == 'CANCELLED' or not data.get('SUMMARY'):
            continue
        for key, raw in data.items():
            if key.split(';')[0] != 'DTSTART' or 'T' not in raw:
                continue
            if raw.endswith('Z'):
                tz = timezone.utc
            elif key.split('TZID=')[-1] in ('US-Eastern', 'America/New_York'):
                tz = NY
            else:
                continue
            point = datetime.strptime(raw.rstrip('Z'), '%Y%m%dT%H%M%S').replace(tzinfo=tz)
            yield point, data['SUMMARY'].replace('\\,', ',')


def fed(text):
    for row in json.loads(text)['events']:
        title = row.get('title','')
        if not re.fullmatch(r'20[0-9]{2}-[0-9]{2}', row.get('month') or ''):
            continue
        if row.get('type') not in ('FOMC','Speeches','Testimony') and title not in LABELS:
            continue
        clock = row.get('time','').replace('.', '').strip().upper()
        if not re.fullmatch(r'\d{1,2}:\d\d [AP]M',clock):
            continue
        for day in (row.get('days') or '').split(','):
            if day.strip().isdigit():
                point = datetime.strptime(row['month']+'-'+day.strip()+' '+clock,'%Y-%m-%d %I:%M %p')
                yield point.replace(tzinfo=NY),title


def japan(text):
    year = int(re.search(r'last update:[^)]*?(20\d\d)',text,re.I).group(1))
    table = text.split('id="p01"',1)[1].split('</table>',1)[0]
    month = day = None
    for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>',table,re.S|re.I):
        cells = [clean(re.sub('<[^>]+>', ' ', c)) for c in re.findall(r'<td\b[^>]*>(.*?)</td>',row,re.S|re.I)]
        if len(cells)!=3:
            continue
        date, clock, title = cells
        if date:
            m = re.fullmatch(r'(?:([a-zA-Z]{3,})\.? )?(\d{1,2})', date)
            if not m:
                day = None
                continue
            if m[1]:
                new = datetime.strptime(m[1][:3],'%b').month
                if month is not None and new < month:
                    year += 1
                month = new
            day = int(m[2])
        if not month or not day or not re.fullmatch(r'\d{1,2}:\d\d',clock):
            continue
        hour,minute = map(int,clock.split(':'))
        yield datetime(year,month,day,hour,minute,tzinfo=TOKYO),title


def schedule(name, body):
    parser = {'ФРС':fed, 'Банк Японии':japan}.get(name,ical)
    events = list(parser(body.decode('utf-8-sig')))
    if not events:
        raise ValueError('Unrecognized calendar')
    for point, title in events:
        t = stamp(point)
        if START-HOUR <= t < END+72*HOUR:
            label = next((v for k,v in LABELS.items() if title==k or title.startswith((k+' (', k+','))), clean(title))
            yield dict(scheduled=t, title=label, original=clean(title), source=name, url=CAL[name][1])


def feed(name, body, now, start=START-12*HOUR, end=END):
    root = ET.fromstring(body)
    atom = root.tag == ATOM+'feed'
    items = root.findall(ATOM+'entry') if atom else root.findall('.//item')
    if not items:
        raise ValueError('Unrecognized feed')
    official = name in OFFICIAL
    parsed = 0
    for item in items:
        try:
            if atom:
                date = datetime.fromisoformat(item.findtext(ATOM+'published').replace('Z','+00:00'))
                title, url = item.findtext(ATOM+'title'), item.find(ATOM+'link').get('href')
            else:
                date = parsedate_to_datetime(item.findtext('pubDate'))
                title, url = item.findtext('title'),item.findtext('link')
            when, title, url = stamp(date),clean(title),link(url)
        except (ValueError,TypeError,AttributeError,OverflowError,IndexError):
            continue
        parsed += 1
        if not title or not start <= when <= min(now, end-1):
            continue
        topic = 'Официально' if official else next((tag for tag,pat in TOPICS if re.search(pat,title,re.I)),None)
        if topic:
            yield dict(published=when, title=title, url=url, source=name, topic=topic,
                       kind='official' if official else 'media')
    if not parsed:
        raise ValueError('No valid dated records')


def collect_one(job):
    name,url,calendar = job
    label = ('Календарь · ' if calendar else '')+name
    try:
        body = load(url)
        at = int(time.time()*1000)
        rows = list(schedule(name,body) if calendar else feed(name,body,at))
        return label, [dict(item, firstSeen=at) for item in rows]
    except (OSError,ValueError,KeyError,AttributeError,IndexError,TypeError,OverflowError,ET.ParseError):
        return label, None


def collect():
    sources = [(name,urls[0],True) for name,urls in CAL.items()]
    sources += [(name,url,False) for name,url in {**OFFICIAL,**PRESS}.items()]
    with ThreadPoolExecutor(max_workers=8) as pool:
        return dict(pool.map(collect_one, sources))


def merge(previous, batches, now, market):
    state = copy.deepcopy(previous or dict(version=1,start=START,end=END,calendar=[],stories=[],checks=[]))
    if (state['version'],state['start'],state['end']) != (1,START,END):
        raise ValueError('Wrong observation window')
    if state['checks'] and state['checks'][-1]['at'] >= now:
        return state
    known = {(r['url'],r['published']) for r in state['stories']}
    active = {(r['source'],r['original'],r['scheduled']):r for r in state['calendar'] if 'retired' not in r}
    failed = []
    for label,batch in batches.items():
        if batch is None:
            failed.append(label)
            continue
        if label.startswith('Календарь · '):
            source = label.split(' · ',1)[1]
            current = {(n['source'],n['original'],n['scheduled']):n for n in batch}
            for k,old in active.items():
                if k[0]==source and k not in current and old['scheduled']>now:
                    old['retired'] = now
            for k,item in current.items():
                if k not in active and item['firstSeen'] <= now:
                    state['calendar'].append(item)
            continue
        for item in batch:
            k = item['url'],item['published']
            if k not in known and item['published']<=item['firstSeen']<=now:
                state['stories'].append(item)
                known.add(k)
    crypto = market.get('news',[])
    fresh = 0 <= now-market.get('closeTime',0) < HOUR
    if fresh and isinstance(crypto,list):
        for item in crypto:
            try:
                url, published = link(item['url']), int(item['time'])
                coins = [s for s in ('BTC','ETH','ZEC','SOL') if s in item['coins']]
                if not coins or not START-12*HOUR <= published <= min(now,END-1) or (url,published) in known:
                    continue
                state['stories'].append(dict(published=published,firstSeen=now,url=url,title=clean(item['title']),
                                             source=clean(item['source']),topic='Крипто',kind='crypto',coins=coins))
                known.add((url,published))
            except (TypeError,AttributeError,KeyError,ValueError):
                continue
    state['checks'].append(dict(at=now, sources=len(batches), failed=failed, cryptoSnapshot=fresh))
    state['updatedAt']=now
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input',help='Previous events.json or - for the first run')
    parser.add_argument('output')
    parser.add_argument('--market',type=Path)
    args=parser.parse_args()
    state = {} if args.input=='-' else json.loads(Path(args.input).read_text())
    market = json.loads(args.market.read_text()) if args.market and args.market.exists() else {}
    if state.get('updatedAt',0) < END and int(time.time()*1000) < END+HOUR:
        batches = collect()
        state = merge(state,batches,int(time.time()*1000),market)
    if state:
        Path(args.output).write_text(json.dumps(state,ensure_ascii=False,allow_nan=False,sort_keys=True,indent=2)+'\n')
        print('Calendar',len(state['calendar']),'News',len(state['stories']),'Last poll',state['checks'][-1])


if __name__ == '__main__':
    main()
