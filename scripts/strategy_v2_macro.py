"""Public calendar and significant confirmed official headlines, live only."""
from concurrent.futures import ThreadPoolExecutor
from time import time
import re
import events

H=3_600_000
RISK=re.compile(r'FOMC|rate (?:decision|statement)|monetary policy|Consumer Price Index|Producer Price Index|Employment Situation|Personal Income and Outlays|GDP|Gross Domestic Product|inflation|jobless|payroll|press conference|interest rates|speeches|testimony',re.I)


def collect(target):
    def one(name):
        try:
            parser={'ФРС':events.fed,'Банк Японии':events.japan}.get(name,events.ical)
            parsed=list(parser(events.load(events.CAL[name][0]).decode('utf-8-sig')))
            if not parsed: raise ValueError('calendar empty')
            now=int(time()*1000)
            return name,[dict(source=name,title=events.clean(title),time=events.stamp(point),seenAt=now,url=events.CAL[name][1])
                         for point,title in parsed if target-H/2 <= events.stamp(point)<target+H+H/2 and RISK.search(title)]
        except (OSError,ValueError,TypeError,KeyError,AttributeError,IndexError):
            return name,None
    def news(job):
        name,url=job
        try:
            now=int(time()*1000)
            rows=list(events.feed(name,events.load(url),now,start=now-2*H,end=now+1))
            return name,[dict(row,firstSeen=int(time()*1000)) for row in rows][:4]
        except (OSError,ValueError,TypeError,KeyError,AttributeError,IndexError,events.ET.ParseError):
            return name,None
    with ThreadPoolExecutor(max_workers=8) as pool:
        cal=pool.submit(lambda:dict(map(one,events.CAL)))
        collected=dict(pool.map(news,{**events.OFFICIAL,**events.PRESS}.items()))
        data=cal.result()
    now=int(time()*1000)
    headlines=sorted([row for rows in collected.values() if rows is not None for row in rows],key=lambda r:r['published'],reverse=True)
    return dict(events=[event for rows in data.values() if rows is not None for event in rows],
                recentOfficial=[row for row in headlines if row['kind']=='official' and now-row['published']<=30*60_000 and RISK.search(row['title'])],
                headlines=headlines[:6],newsFailed=[name for name,rows in collected.items() if rows is None],
                failed=[name for name,rows in data.items() if rows is None],checkedAt=now)
