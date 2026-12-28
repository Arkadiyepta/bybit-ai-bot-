"""Offline checks for timing, source quality, causal forecasts and audit history."""
import copy
import math
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import hourly as h
import hourly_model as m

T, H, Q = h.START, h.HOUR, h.QUARTER


def bar(t, o=100, c=101):
    return dict(time=t,open=o,high=max(o,c)+1,low=min(o,c)-1,close=c,volume=100)


def source(coin, dt, start, end):
    return {t:bar(t) for t in range(start,end,dt)}


def fake_model(rows):
    return dict(asOf=rows[-1]['time']+H, direction='LONG', previousRule='SHORT',stats={'n':m.TEST})


def step(state, now, provider=source, done=None):
    return h.advance(state,{},now,lambda:done if done is not None else now+1,provider)


class Journal(unittest.TestCase):
    def setUp(self):
        mock=patch.object(h,'forecast',side_effect=fake_model)
        self.model=mock.start()
        self.addCleanup(mock.stop)
        self.s = step(h.empty(), T-H+60_000)

    def test_once_and_in_advance(self):
        self.assertEqual(len(self.s['calls']),4)
        later = step(self.s,T-12*60_000)
        self.assertEqual(later,self.s)
        live = step(later,T+20_000)
        self.assertEqual(len(live['calls']),8)
        self.assertFalse(live['results'])
        self.assertEqual(len(self.s['calls']),4)
        self.assertFalse(step(h.empty(),T-91_000,done=T-89_000)['calls'])

    def test_cannot_rewrite_direction_on_repeat(self):
        earlier = copy.deepcopy(self.s['calls'])
        for c in earlier.values():
            c['direction']='SHORT'
        self.s['calls']=copy.deepcopy(earlier)
        done = step(self.s, T+2*H+60_000)
        self.assertTrue(all(done['calls'][k]==v for k,v in earlier.items()))
        self.assertEqual(len(done['results']),4)
        self.assertEqual(done['summary']['groups']['all']['hits'],0)
        self.assertEqual(len(done['summary']['missing']),8)
        self.assertEqual(done,step(done,T+2*H+70_000))

    def test_all_hours_and_stop(self):
        state=self.s
        for t in h.PERIODS:
            state=step(state,t+10_000)
        self.assertEqual(len(state['calls']),28)
        self.assertEqual(len(state['results']),24)
        self.assertEqual(state['summary']['phase'],'collecting')
        done=step(state,h.END+10_000)
        self.assertEqual(done['summary']['phase'],'complete')
        self.assertEqual(done['summary']['groups']['all']['hits'],28)
        self.assertEqual(done,step(done,h.END+H*24))
        self.assertEqual(max(v['start'] for v in done['calls'].values()),h.END-H)

    def test_outage_and_recovery(self):
        def bad(coin,dt,start,end):
            if coin=='BTC':
                raise OSError
            data=source(coin,dt,start,end)
            if coin=='ETH' and dt==Q:
                data.pop(start)
            if coin=='ZEC' and dt==Q:
                data[start]['low']-=1
            return data
        failed=step(self.s,T+H+10_000,bad)
        self.assertEqual(len(failed['results']),1)
        self.assertEqual(len(failed['summary']['pending']),3)
        recovered=step(failed,T+H+20_000)
        self.assertEqual(len(recovered['results']),4)
        self.assertEqual(len(recovered['calls']),8)
        self.assertEqual(len(recovered['summary']['missing']),4)

    def test_late_journal_and_false_hits_rejected(self):
        tampered=copy.deepcopy(self.s)
        tampered['calls'][h.key('ETH',T)]['issuedAt']=T
        with self.assertRaises(ValueError): h.validate(tampered)
        result=step(self.s,T+H+10_000)
        result['results'][h.key('ETH',T)]['hit']=False
        with self.assertRaises(ValueError): h.validate(result)
        with self.assertRaises(ValueError): step(self.s,T+10_000,done=T)

    def test_settle_uses_open_not_prior_close_and_counts_doji(self):
        c=self.s['calls'][h.key('BTC',T)]
        for close,actual in [(99,'SHORT'),(100,'FLAT'),(101,'LONG')]:
            hourly={T:bar(T,c=close)}
            q={i:bar(i,c=close) for i in range(T,T+H,Q)}
            self.assertIsNone(h.settle(c,hourly,q,T+H-1))
            settled=h.settle(c,hourly,q,T+H+h.LAG)
            self.assertEqual(settled['actual'],actual)
            self.assertEqual(settled['hit'],close>100)

    def test_context_time_and_fields(self):
        market={'symbols':{'BTC':{'coinglass':{'time':T-1,'change24h':-0.1,'other':1},
                                  'oiBingx':{'time':T+1,'usdt':100},
                                  'fundingBingx':{'time':T-13*H,'rate':0.02}}}}
        self.assertEqual(h.context(market,'BTC',T),{'coinglass':{'time':T-1,'change24h':-0.1}})


class Data(unittest.TestCase):
    def test_reject_bad_candles(self):
        self.assertFalse(h.parse([bar(T)],H,T+H-1))
        for bad in ([bar(T),bar(T)], [bar(T-1)], [bar(T,c=-4)], [dict(bar(T),high=99)],
                    [dict(bar(T),volume=float('nan'))],[dict(bar(T),volume=-1)]):
            with self.assertRaises(ValueError): h.parse(bad,H,T+H)

    def test_sweep_vs_break(self):
        rows=[bar(t) for t in range(0,m.WINDOW*H,H)]
        rows[-1]['high']=105
        self.assertEqual(m.indicators(rows)[2]['pattern'],'sweepHigh')
        rows[-1]['close']=104
        self.assertEqual(m.indicators(rows)[2]['pattern'],'breakHigh')
        rows[-1]['close']=102
        self.assertEqual(m.indicators(rows)[2]['pattern'],'range')

    def test_no_future_and_walk_forward(self):
        # Independent check: compare first point of the test with a direct fit
        # on a prefix. Both the intervening and target candles must be excluded.
        data=[bar(t*H,100+math.sin(t/3),100+math.cos(t/4)) for t in range(1450)]
        end=len(data)-m.TEST-1
        live=m.forecast(data[:end])
        expected=m.direction(live['score'])
        extended=m.forecast(data)
        self.assertEqual(extended['stats']['n'],m.TEST)
        self.assertEqual(extended['stats']['start'],data[end+1]['time'])
        self.assertEqual(live['asOf']+H,extended['stats']['start'])
        self.assertIn(expected,('LONG','SHORT'))
        # Replace the first target only. The prediction made before it
        # must stay identical even when the outcome changes.
        weights=[]
        orig=m.solve
        def log_fit(gram,cross):
            result=orig(gram,cross)
            weights.append(result)
            return result
        data[end]=bar(data[end]['time'],50,150)
        data[end+1]=bar(data[end+1]['time'],150,50)
        with patch.object(m,'solve',side_effect=log_fit):
            m.forecast(data)
        x=m.indicators(data[end-m.WINDOW:end])[0]
        self.assertAlmostEqual(sum(v*w for v,w in zip(x,weights[0])),live['score'],places=6)
        broken=data[:]
        del broken[-40]
        with self.assertRaises(ValueError): m.forecast(broken)
        with self.assertRaises(ValueError): m.forecast(data[:500])


if __name__ == '__main__':
    unittest.main()
