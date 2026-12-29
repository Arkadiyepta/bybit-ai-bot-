import copy
import math
import sys
import unittest
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import strategy_v2 as v2
import strategy_v4 as v
import check_strategy_v4 as check

T=1798556400000
def bar(t,e=100,close=None,lo=None,hi=None):
    c=e if close is None else close
    return dict(time=t,open=e,close=c,low=min(e,c) if lo is None else lo,
                high=max(e,c) if hi is None else hi,volume=100)
def plan(side):
    d=1 if side=='LONG' else -1
    return dict(coin='ETH',start=T,asOf=T-v.Q,side=side,features=[0.]*10,
                atr=5.,trigger=100.,stop=100.-d,entryLimit=100.+d*.5)
def confirmed(side):
    d=1 if side=='LONG' else -1
    e=100.+d*.2
    rows=[bar(T+i*v.M,e) for i in range(60)]
    rows[0]=bar(T,100.-d*.1,e)
    return rows

class V4(unittest.TestCase):
    def test_exact_target_both_directions_and_entries(self):
        for side in v.SIDES:
            p=plan(side); d=1 if side=='LONG' else -1
            for e in (100.,100.+d*.2,100.+d*.5):
                tp=v.target_at_fill(p['coin'],side,e,p['stop'])
                risk=-v2.pnl(side,e,p['stop'])['net']
                gain=v2.pnl(side,e,tp)['net']
                self.assertGreaterEqual(gain,2*risk)
                self.assertLess(v2.pnl(side,e,tp-d*.01)['net'],2*risk+1e-10)
    def test_tp_costs_risk_margin_latency(self):
        for side in v.SIDES:
            p=plan(side);rows=confirmed(side)
            d=1 if side=='LONG' else -1; e=rows[6]['open']
            tp=v.target_at_fill('ETH',side,e,p['stop'])
            rows[6]=bar(T+6*v.M,e,lo=min(e,tp),hi=max(e,tp))
            x=v.replay(p,rows)
            self.assertEqual(x['entryTime'],T+6*v.M)
            self.assertEqual(x['confirmedAt'],T+5*v.M)
            self.assertEqual(x['reason'],'target')
            self.assertGreaterEqual(x['realizedR'],2)
            self.assertLessEqual(x['riskUsd'],1.00000000001)
            self.assertLessEqual(x['margin'],20)
            self.assertGreater(x['feeUsd'],0)
    def test_sweep_requires_actual_wick_reclaim(self):
        for side in v.SIDES:
            p=dict(plan(side),setup='sweep_reclaim');d=1 if side=='LONG' else -1
            rows=confirmed(side)
            hit=v.replay(p,rows)
            self.assertIn('entry',hit)
            flat=[bar(T+i*v.M,100+d*.2) for i in range(60)]
            self.assertEqual(v.replay(p,flat)['status'],'noEntry')
    def test_sl_and_gap(self):
        p=plan('LONG');rows=confirmed('LONG')
        rows[6]=bar(T+6*v.M,100.2,lo=98.8,hi=100.2)
        x=v.replay(p,rows)
        self.assertEqual(x['reason'],'stop');self.assertAlmostEqual(x['realizedR'],-1)
        rows=confirmed('LONG')
        rows[7]=bar(T+7*v.M,98.5)
        x=v.replay(p,rows)
        self.assertEqual(x['reason'],'stopGap')
        self.assertLess(x['realizedR'],-1)
        rows[7]=bar(T+7*v.M,70)
        x=v.replay(p,rows)
        self.assertEqual(x['status'],'liquidation_uncertain')
        self.assertNotIn('netUsd',x)
    def test_ambiguous_never_wins(self):
        p=plan('LONG');rows=confirmed('LONG')
        tp=v.target_at_fill('ETH','LONG',100.2,99)
        rows[6]=bar(T+6*v.M,100.2,lo=99,hi=tp)
        x=v.replay(p,rows)
        self.assertEqual(x['status'],'ambiguous')
        self.assertFalse(v.example(p,x)['tp'])
        m=v.metrics([x],1)
        self.assertEqual(m['tpRate'],0)
        self.assertIsNone(m['netUsd'])
        self.assertFalse(v.validated(m))
    def test_time_exit_not_target(self):
        p=plan('LONG');rows=confirmed('LONG')
        for i in range(7,60):rows[i]=bar(T+i*v.M,100.8)
        x=v.replay(p,rows)
        self.assertEqual(x['reason'],'time')
        self.assertGreater(x['netUsd'],0)
        m=v.metrics([x],1)
        self.assertEqual(m['tpRate'],0);self.assertEqual(m['winRate'],1)
    def test_fees_margin_and_sleeve(self):
        for e,stop,equity in [(100,99,25),(100,99.99,25),(100,99,10)]:
            s=v.size(e,stop,'LONG',equity)
            self.assertLessEqual(s['riskUsd'],min(1,.04*equity)+1e-12)
            self.assertLessEqual(s['margin'],.8*equity+1e-12)
    def test_invalid_prior_and_gap_data(self):
        rows=confirmed('LONG');rows[5]=bar(T+5*v.M,98)
        self.assertEqual(v.replay(plan('LONG'),rows)['reason'],'breakout_failed')
        with self.assertRaises(ValueError):v.replay(plan('LONG'),rows[:-1])
    def test_no_future_or_cross_side_labels(self):
        p=plan('LONG')
        examples=[dict(coin='ETH',side='LONG',start=T-(2+i)*v.H,features=p['features'],
                       tp=i<30,realizedR=2 if i<30 else -1,status='closed') for i in range(v.NEIGHBORS)]
        future=dict(examples[0],start=T-v.H)
        other=dict(examples[0],side='SHORT')
        different_setup=dict(examples[0],setup='sweep_reclaim')
        score=v.estimate(p,examples+[future,other],p['asOf'])
        self.assertEqual(score['rate'],.6)
        self.assertIsNone(v.estimate(p,examples[:-1]+[future,other,different_setup],p['asOf']))
        self.assertIsNotNone(v.choose([p],examples,p['asOf'])[0])
        with self.assertRaises(ValueError):v.estimate(p,examples,T)
    def test_goal_requires_enough_known_entries(self):
        win=dict(status='closed',entry=1,reason='target',netUsd=2,realizedR=2)
        loss=dict(status='closed',entry=1,reason='stop',netUsd=-1,realizedR=-1)
        self.assertTrue(v.validated(v.metrics([win]*60+[loss]*40,100)))
        self.assertFalse(v.validated(v.metrics([win]*6+[loss]*4,10)))
        self.assertFalse(v.validated(v.metrics([],100)))
        self.assertFalse(v.validated(v.metrics([dict(win,reason='time')]*100,100)))
        self.assertFalse(v.validated(v.metrics([win]*60+[loss]*39+[dict(status='ambiguous',entry=1)],100)))
    def test_fail_closed_without_report(self):
        out=check.scan({},T-v.Q+6000,clock=lambda _:self.fail('clock'),fetch=lambda *a:self.fail('fetch'))
        self.assertEqual(len(out),4)
        self.assertTrue(all(p['direction']=='WAIT' for p in out))
    def test_missing_holdout_is_not_wait_or_win(self):
        def verified(data,coin,t):
            if coin=='ETH' and t==T+v.H:raise ValueError('OHLC mismatch')
            return []
        with patch.object(check,'MIN_TRAIN',v.H), patch.object(check,'MIN_TEST',v.H), \
             patch.object(check,'verified',side_effect=verified), patch.object(check,'features',return_value=[]):
            r=check.backtest({},T,T+v.H,T+2*v.H)
        self.assertEqual(r['holdout']['missing'],1)
        self.assertEqual(r['holdout']['wait'],3)
        self.assertEqual(r['holdout']['verifiedSlots'],3)
        self.assertFalse(r['passed'])
        self.assertIsNone(r['holdout']['winRate'])

    def test_multi_timeframe_mismatch(self):
        data={'ETH':{v.M:{r['time']:r for r in confirmed('LONG')}}}
        rows=confirmed('LONG')
        for delta,n in ((v.H,60),(v.Q,15),(5*v.M,5)):
            data['ETH'][delta]={T+i*v.M:dict(time=T+i*v.M,**v2.aggregate(rows[i:i+n])) for i in range(0,60,n)}
        self.assertEqual(check.verified(data,'ETH',T),rows)
        bad=copy.deepcopy(data);bad['ETH'][5*v.M][T]['high']+=1
        with self.assertRaises(ValueError):check.verified(bad,'ETH',T)

if __name__=='__main__':unittest.main()
