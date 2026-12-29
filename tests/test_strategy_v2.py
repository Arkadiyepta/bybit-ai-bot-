import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import strategy_v2 as v
import strategy_v2_run as run

H,M=v.H,v.M
T=1800000000000//H*H

def bar(t,o=100,c=100,lo=None,hi=None):
    return dict(time=t,open=o,close=c,low=min(o,c) if lo is None else lo,
                high=max(o,c) if hi is None else hi,volume=100)

def plan(direction='LONG'):
    return dict(coin='ETH',start=T,asOf=T-H,issuedAt=T-H+M,candidate=direction,
                direction=direction,reasons=[],atr=2,reference=v.levels('ETH',direction,100,2))

class Strategy(unittest.TestCase):
    def setUp(self):
        self.prior=[bar(t,100,100,99.9,100.1) for t in range(T-15*M,T,M)]
        self.rows=[bar(t) for t in range(T,T+H,M)]
    def test_confirmation_enters_next_minute(self):
        self.rows[4]=bar(T+4*M,100,100.3,100,100.4)
        self.rows[5]=bar(T+5*M,100.3,100.3)
        p=v.replay(plan(),self.rows,self.prior)
        self.assertEqual(p['entryTime'],T+5*M)
        self.assertEqual(p['entry'],100.3)
        self.assertEqual(p['exitTime'],T+H)
    def test_wick_does_not_confirm(self):
        self.rows[4]=bar(T+4*M,100,100,99.9,101)
        self.assertEqual(v.replay(plan(),self.rows,self.prior)['reason'],'noConfirmation')
    def test_both_hit_is_ambiguous(self):
        self.rows[4]=bar(T+4*M,100,100.3,100,100.4)
        self.rows[5]=bar(T+5*M,100.3,100.3,98,104)
        p=v.replay(plan(),self.rows,self.prior)
        self.assertEqual(p['status'],'ambiguous')
        self.assertNotIn('net',p)
    def test_short_next_open_and_stop(self):
        self.rows[4]=bar(T+4*M,100,99.7,99.6,100)
        self.rows[5]=bar(T+5*M,99.7,100,99.6,101)
        p=v.replay(plan('SHORT'),self.rows,self.prior)
        self.assertEqual(p['entryTime'],T+5*M)
        self.assertEqual(p['reason'],'stop')
        self.assertLess(p['net'],0)
    def test_wait_and_incomplete_minutes(self):
        self.assertEqual(v.replay(plan('WAIT'),[],[])['net'],0)
        with self.assertRaises(ValueError):v.replay(plan(),self.rows[:-1],self.prior)
    def test_costs_and_low_rr(self):
        self.assertLess(v.pnl('LONG',100,100)['net'],-.001)
        self.assertLess(v.pnl('SHORT',100,100)['net'],-.001)
        self.assertLess(v.levels('ETH','LONG',100,.1)['netRR'],v.MIN_RR)
    def test_missing_and_stale_sources_are_wait(self):
        p=v.live_gate(plan(),{},None,T-H+M,{'events':[],'failed':['BLS']})
        self.assertEqual(p['direction'],'WAIT')
        self.assertIn('coinglass_missing',p['reasons'])
        self.assertIn('book_missing',p['reasons'])
        self.assertIn('calendar_missing',p['reasons'])
    def test_core_rejects_misaligned_cutoff(self):
        b=[bar(t) for t in range(T-201*H,T-H,H)]
        b[-1]['time']+=H
        with self.assertRaises(ValueError):v.core('ETH',T,b,b,None)
    def test_late_forecasts_invalid(self):
        state=run.empty(T);p=plan()
        p['issuedAt']=T
        state['calls']['ETH-'+str(T)]=p
        with self.assertRaises(ValueError):run.validate(state)
    def test_append_only_and_no_duplicate(self):
        state=run.empty(T);p=plan()
        state['calls']['ETH-'+str(T)]=p
        old=copy.deepcopy(state['calls'])
        with patch.object(run.market,'clock',return_value=T-H+2*M),patch.object(run,'plans') as new:
            got=run.advance(state,{},T-H+2*M)
            new.assert_not_called()
        self.assertEqual(old,got['calls'])
    def test_no_new_after_window(self):
        s=run.empty(T)
        with patch.object(run.market,'clock',return_value=s['end']+M),patch.object(run,'plans') as new:
            got=run.advance(s,{},s['end']+M)
            new.assert_not_called()
        self.assertFalse(got['calls'])
        self.assertEqual(got['summary']['missing'],672)

    def test_shortened_window_is_terminal(self):
        state=run.empty(T)
        state['calls']['ETH-'+str(T)]=plan()
        end=T+6*H
        with patch.object(run.market,'clock',return_value=end-30*M),patch.object(run,'plans') as new,patch.object(run.market,'optional',return_value=None):
            got=run.advance(state,{},end-30*M,end)
            new.assert_not_called()
        self.assertEqual(got['end'],end)
        self.assertEqual(got['calls'],state['calls'])
        with patch.object(run.market,'clock',return_value=end+M),patch.object(run,'plans') as new,patch.object(run.market,'optional',return_value=None):
            got=run.advance(got,{},end+M,end+H)
            new.assert_not_called()
        self.assertEqual(got['end'],end)
        self.assertEqual(got['summary']['missing'],23)

if __name__=='__main__':unittest.main()
