"""Public book, out-of-time comparisons and strictly forward adaptation tests."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import liquidity as l
from hourly import START, HOUR, key
from paper import make_plan

T = START
S = T+2*HOUR
A, B = key('BTC', T), key('BTC', S)


def bidask(at):
    return dict(T=at, bids=[[99.99,2],[99.91,1],[99.8,100]], asks=[[100.01,2],[100.09,1],[100.2,100]])


def trial(hit=False, pnl=0.01, volume=.3, settled=True):
    journal = dict(start=T, calls={}, plans={}, results={}, positions={})
    for t,k in [(T,A),(S,B)]:
        call = dict(coin='BTC', issuedAt=t-HOUR+8000, start=t, direction='LONG', asOf=t-HOUR,
                    features=dict(close=100, atr=2, relativeVolume=volume))
        journal['calls'][k] = call
        journal['plans'][k] = make_plan(call,call['issuedAt'])
    journal['results'][A] = dict(hit=hit, start=T, actual='LONG' if hit else 'SHORT', checkedAt=T+HOUR+7000)
    journal['positions'][A] = dict(status='closed', final=settled, afterFee=pnl, gross=pnl+.001,
                                   checkedAt=T+HOUR+7000, reason='time')
    return journal


def run(j, at=S-HOUR+15000, offset=0, finish=None):
    def depth(_):
        return l.book(bidask(at+offset))
    def compare(_, call, src):
        return dict(asOf=call['asOf'], direction='SHORT')
    l.update(j, at, lambda:finish or at, None, depth=depth, alternative=compare)
    return j['quality']


class Liquidity(unittest.TestCase):
    def test_base_asset_notional_and_range(self):
        snap=l.book(bidask(1))
        self.assertAlmostEqual(snap['spreadBps'], 2)
        self.assertEqual(snap['bidUsdt'], 299.89)
        self.assertEqual(snap['askUsdt'], 300.11)
        for bids in ([[99.99,2]], [[100.3,1],[99,1]], [[99.99,1],[99.99,1],[99,1]], [[99.99,-1],[99,1]]):
            with self.assertRaises(ValueError):
                l.book(dict(bidask(1), bids=bids))

    def test_closed_flow_only(self):
        r = [T,0,0,0,100,0,T+HOUR-1,2000,0,0,750,0]
        self.assertEqual(l.parse_flow([r],T,T+HOUR)[T],(100,2000,750))
        for bad in ([], [r,r], [r[:10]+[2001,0]], [r[:6]+[T+HOUR]+r[7:]]):
            with self.assertRaises(ValueError):
                l.parse_flow(bad,T,T+HOUR)
        bars=[dict(time=T+i*HOUR, close=100) for i in range(26)]
        data={b['time']:(100,100,50) for b in bars}
        before=l.features(bars,data)
        data[T+25*HOUR]=(101,500,450)
        after=l.features(bars,data)
        self.assertEqual(before[T+24*HOUR],after[T+24*HOUR])
        self.assertGreater(after[T+25*HOUR]['flow'],0)

    def test_miss_or_net_loss_independently_activates(self):
        for hit,net,cause in [(False,.01,['miss']),(True,-.0005,['loss']),(False,-.01,['miss','loss']),(True,.01,[])]:
            j=trial(hit,net)
            initial=copy.deepcopy(j)
            q=run(j)
            self.assertEqual(q['checks'][B]['triggers'],cause)
            self.assertEqual(q['checks'][B]['decision'],'skip' if cause else 'keep')
            self.assertEqual(q['reviews'][A]['feeOnly'],net==-.0005)
            self.assertNotIn(A,q['checks'])
            for k in initial:
                self.assertEqual(j[k],initial[k])
            self.assertEqual(q,run(j,at=S-300_000))
        self.assertEqual(run(trial(volume=.8))['checks'][B]['decision'],'keep')

    def test_no_hindsight_or_stale_book(self):
        for offset in (-60001,1):
            self.assertFalse(run(trial(),offset=offset)['checks'])
        q=run(trial(),finish=S-80_000)
        self.assertFalse(q['checks'])
        self.assertFalse(q['alternatives'])
        j=trial(settled=False)
        self.assertFalse(run(j)['checks'])
        j['positions'][A]['final']=True
        self.assertIn(B,run(j)['checks'])
        self.assertFalse(run(trial(),at=S+1000)['checks'])

    def test_skip_counts_both_losses_and_wins(self):
        for net in (-.02,.03):
            j=trial()
            frozen=copy.deepcopy(run(j)['checks'])
            j['positions'][B]=dict(j['positions'][A],afterFee=net,gross=net+.001,checkedAt=S+HOUR+9000)
            j['results'][B]=dict(j['results'][A],start=S,checkedAt=S+HOUR+9000)
            q=run(j,at=S+HOUR+10000)
            self.assertEqual(frozen,q['checks'])
            s=q['summary']
            self.assertEqual(s['avoidedLosses'],int(net<0))
            self.assertEqual(s['missedWins'],int(net>0))
            self.assertEqual(s['comparable'],1)
            self.assertEqual(s['baselinePerPlan'],net)
            self.assertEqual(s['filteredPerPlan'],0)
            self.assertEqual((s['paired'],s['baselineHits'],s['alternativeHits']),(1,0,1))

    def test_strict_book_guards_and_coin_isolation(self):
        j=trial(volume=1)
        q=run(j)
        at=S-HOUR+20_000
        for changes,reason in [({'ask':100.2},'spread'),({'askUsdt':10000},'depth')]:
            decision=l.assess(j,B,dict(l.book(bidask(at)),**changes),at)
            self.assertEqual(decision['flags'],[reason])
            self.assertEqual(decision['decision'],'skip')
        alt=key('ETH',S)
        j['plans'][alt]=dict(j['plans'][B],coin='ETH')
        j['calls'][alt]=dict(j['calls'][B],coin='ETH')
        self.assertNotIn(alt,run(j)['checks'])
        self.assertEqual(q['checks'][B]['previous'],T)

    def test_unavailable_optional_sources(self):
        def outage(*args):
            raise OSError()
        j=trial()
        l.update(j,S-HOUR+20_000,outage,None,depth=outage,alternative=outage)
        self.assertFalse(j['quality']['checks'])
        self.assertTrue(j['quality']['reviews'][A]['miss'])
        j['positions'][A]['status']='noEntry'
        j['results'][A]['hit']=True
        with self.assertRaises(ValueError):
            run(j)


if __name__=='__main__':
    unittest.main()
