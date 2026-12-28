"""Offline checks for clock conversions, late news, revisions and untrusted links."""
import copy
from datetime import datetime
import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import events as e

T = e.START
H = e.HOUR


def ms(value):
    return int(datetime.fromisoformat(value).timestamp()*1000)


class Calendars(unittest.TestCase):
    def test_japan_timezone_and_rollover(self):
        data = b'''last update: December 25, 2026)<h2 id="p01">
        <table><tr><td>Dec. 28</td><td> 8:50 </td><td>Before</td></tr>
        <tr><td>29</td><td>8:50</td><td>Average Contract Interest Rates on Loans and Discounts (Nov.)</td></tr>
        <tr><td>30</td><td>around 9:00</td><td>Approx.</td></tr>
        <tr><td>Jan. 1</td><td>7:00</td><td>New year</td></tr></table>'''
        jp=list(e.schedule('Банк Японии',data))
        self.assertEqual(len(jp),2)
        self.assertEqual(jp[0]['scheduled'],ms('2026-12-29T02:50+03:00'))
        self.assertEqual(jp[1]['scheduled'],ms('2027-01-01T01:00+03:00'))
        self.assertNotIn('published',jp[0])

    def test_fomc_ignore_rows_without_month(self):
        rows=b'''{"events":[{"title":"FOMC Minutes","time":"2:00 p.m.","month":"","days":"4"},
            {"title":"FOMC Minutes","month":"2026-12","days":"30","time":"2:00 p.m.","type":"FOMC"}]}'''
        output=list(e.schedule('ФРС',rows))
        self.assertEqual(output[0]['scheduled'],ms('2026-12-30T22:00+03:00'))

    def test_local_and_utc_ical(self):
        rows='''BEGIN:VEVENT
DTSTART;TZID=US-Eastern:20261230T100000
SUMMARY:Example
END:VEVENT
BEGIN:VEVENT
DTSTART:20261230T150000Z
SUMMARY:Folded
  title
END:VEVENT
BEGIN:VEVENT
DTSTART:20261230T150000Z
STATUS:CANCELLED
SUMMARY:Gone
END:VEVENT'''
        events=list(e.ical(rows))
        self.assertEqual(len(events),2)
        self.assertEqual(events[0][0],events[1][0])
        self.assertEqual(events[1][1],'Folded title')


class News(unittest.TestCase):
    def test_atom_timestamp_and_unsafe_link(self):
        data=b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>CPI</title>
          <published>2026-12-28T15:00:00-05:00</published>
          <link href="https://www.bls.gov/news.release/archives/cpi.htm"/></entry></feed>'''
        r=list(e.feed('BLS · CPI',data,T))[0]
        self.assertEqual(r['published'],T-3*H)
        for link in ['javascript:alert(1)','https://www.bls.gov@other.com/x','https://other.com@www.bls.gov/x','https://www.bls.gov.attacker.net/x']:
            with self.assertRaises(ValueError):
                e.link(link)
        self.assertEqual(e.link('http://www.boj.or.jp/a.htm'),'https://www.boj.or.jp/a.htm')

    def test_future_and_out_of_scope_stories(self):
        data=b'''<rss><channel><item><title>Oil supplies</title>
            <pubDate>Mon, 28 Dec 2026 22:30:00 GMT</pubDate><link>https://www.ft.com/one</link></item>
           <item><title>Inflation</title><pubDate>Tue, 29 Dec 2026 05:30:00 GMT</pubDate>
            <link>https://www.ft.com/two</link></item>
           <item><title>Football</title><pubDate>Mon, 28 Dec 2026 22:30:00 GMT</pubDate>
            <link>https://www.ft.com/three</link></item></channel></rss>'''
        r=list(e.feed('Financial Times',data,T))
        self.assertEqual([x['title'] for x in r],['Oil supplies'])
        self.assertEqual(r[0]['kind'],'media')

    def test_first_seen_preserved_and_delayed(self):
        a=dict(title='Story',url='https://www.ft.com/story',published=T-1000,firstSeen=T+500)
        z=e.merge({}, {'FT':[a],'BLS':None}, T+1000, {})
        saved=copy.deepcopy(z)
        again=e.merge(z,{'FT':[dict(a,firstSeen=T+5000,title='Edited')]}, T+6000,{})
        self.assertEqual(z,saved)
        self.assertEqual(again['stories'],[a])
        self.assertGreater(a['firstSeen'],T)
        self.assertEqual(z['checks'][0]['failed'],['BLS'])
        self.assertFalse(z['checks'][0]['cryptoSnapshot'])
        self.assertEqual(e.merge(again,{},T,{}),again)

    def test_calendar_outage_is_not_cancellation(self):
        src='Календарь · BLS'
        event=dict(scheduled=T+H,source='BLS',original='release',firstSeen=T-1000)
        first=e.merge({}, {src:[event]}, T,{})
        outage=e.merge(first, {src:None},T+1,{})
        self.assertNotIn('retired',outage['calendar'][0])
        moved=e.merge(outage, {src:[dict(event,scheduled=T+2*H,firstSeen=T+2)]},T+3,{})
        self.assertEqual(moved['calendar'][0]['retired'],T+3)
        self.assertEqual(moved['calendar'][1]['scheduled'],T+2*H)

    def test_crypto_links_and_stale_data(self):
        item=dict(url='https://github.com/bitcoin/bitcoin/releases/tag/a',time=T-1,
                  title='release',coins=['BTC','OTHER'],source='GitHub')
        market=dict(closeTime=T-900000,news=[item,dict(item,url='javascript:void(0)')])
        state=e.merge({}, {}, T, market)
        self.assertEqual(len(state['stories']),1)
        self.assertEqual(state['stories'][0]['coins'],['BTC'])
        self.assertFalse(e.merge({}, {}, T+H,market)['stories'])
