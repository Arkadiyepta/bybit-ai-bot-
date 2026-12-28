"""Public price-path replay and plan commitments, independent of direction scoring."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from paper import HOUR, MINUTE, make_plan, replay, sync_paper
from hourly import START as T

CALL=dict(coin='ETH',start=T,direction='LONG',issuedAt=T-120_000,
          features=dict(close=100,atr=2))
K='ETH-'+str(T)


def plan(direction='LONG'):
    return make_plan(dict(CALL,direction=direction),T-100_000)


def m(i,o=100.5,h=101,l=99.5,c=100.0):
    return dict(time=T+i*MINUTE,open=o,high=h,low=l,close=c)


def minutes(coin,dt,start,end):
    return {t:m((t-T)//dt) for t in range(start,end,dt)}


class Paper(unittest.TestCase):
    def test_precommitted(self):
        for d,s,t in [('LONG',99,102),('SHORT',101,98)]:
            p=plan(d)
            self.assertEqual((p['entry'],p['stop'],p['target']),(100,s,t))
        with self.assertRaises(ValueError): make_plan(CALL,T)
        journal={'calls':{K:CALL},'results':{}}
        sync_paper(journal,T+30_000,minutes)
        self.assertFalse(journal['plans'])
        self.assertEqual(journal['paper']['missing'],[K])

    def test_touch_is_not_enough(self):
        data=[m(i,l=100) for i in range(15)]+[m(15)]
        tr=replay(plan(),data)
        self.assertEqual(tr['status'],'noEntry')
        self.assertTrue(tr['touchOnly'])
        self.assertEqual(replay(plan(),data[:14])['status'],'waiting')
        self.assertEqual(replay(plan(),data[:14]+[m(14)])['entryTime'],T+14*MINUTE)

    def test_stop_first_and_fees(self):
        r=replay(plan(),[m(0,l=98),m(1,h=103)])
        self.assertEqual((r['entryPrice'],r['exitPrice'],r['reason']),(100,99,'stop'))
        self.assertEqual(r['afterFee'],-0.010995)
        r=replay(plan('SHORT'),[m(0,o=99.5,h=100.5),m(1,o=99,h=99,l=97,c=98)])
        self.assertEqual((r['exitPrice'],r['reason']),(98,'target'))
        self.assertAlmostEqual(r['afterFee'],0.01901)

    def test_same_minute_uncertainty(self):
        for rows,reason in [([m(0,h=103,l=98)],'both'),([m(0,h=103)],'entryTarget'),
                            ([m(0,l=100),m(1,o=98,l=97)],'gap')]:
            tr=replay(plan(),rows)
            self.assertEqual(tr['status'],'ambiguous')
            self.assertEqual(tr['reason'],reason)
            self.assertNotIn('afterFee',tr)
        self.assertEqual(replay(plan(),[m(0,h=103,c=102)])['reason'],'target')
        # Reaching the target before an entry minute does not close a trade.
        self.assertEqual(replay(plan(),[m(0,h=103,l=100.1,c=101),m(1)])['status'],'open')

    def test_gap_and_improvement(self):
        self.assertEqual(replay(plan(),[m(0,o=103,h=104)])['reason'],'outside')
        trade=replay(plan(),[m(0,o=99.6,l=99.3),m(1,o=98,l=97)])
        self.assertEqual(trade['entryPrice'],99.6)
        self.assertEqual(trade['exitPrice'],98)
        self.assertEqual(trade['reason'],'stopGap')

    def test_time_exit(self):
        rows=[m(i) for i in range(60)]
        self.assertEqual(replay(plan(),rows[:59])['status'],'open')
        r=replay(plan(),rows)
        self.assertEqual((r['reason'],r['exitTime'],r['exitPrice']),('time',T+HOUR,100))
        self.assertAlmostEqual(r['afterFee'],-0.001)
        with self.assertRaises(ValueError): replay(plan(),rows[1:])

    def test_minute_verification_and_immutability(self):
        j={'calls':{K:CALL},'results':{}}
        sync_paper(j,T-100_000,minutes)
        locked=copy.deepcopy(j['plans'])
        self.assertEqual(len(locked),1)
        sync_paper(j,T+MINUTE+10_000,minutes)
        self.assertFalse(j['positions'][K]['final'])
        self.assertEqual(j['positions'][K]['minutes'],1)
        end=T+HOUR+10_000
        sync_paper(j,end,minutes)
        self.assertEqual(j['paper']['pending'],[K])
        j['results'][K]=dict(m(0),high=102)
        sync_paper(j,end,minutes)
        self.assertFalse(j['positions'][K]['final'])
        j['results'][K]=m(0)
        def missing(*args):
            data=minutes(*args)
            del data[T+MINUTE]
            return data
        sync_paper(j,end,missing)
        self.assertEqual(j['paper']['checked'],0)
        sync_paper(j,end,minutes)
        self.assertTrue(j['positions'][K]['final'])
        self.assertEqual(j['paper']['losses'],1)
        self.assertEqual(j['plans'],locked)
        before=copy.deepcopy(j)
        sync_paper(j,end+HOUR,missing)
        self.assertEqual(j,before)
        j['plans'][K]['stop']=80
        with self.assertRaises(ValueError): sync_paper(j,end+HOUR,minutes)


if __name__=='__main__':
    unittest.main()
