import copy,sys,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import strategy_v3 as v
import strategy_v3_run as live
H,M=v.H,v.M
T=1800000000000//H*H
def bar(t,o=100,c=100,lo=None,hi=None):
    return dict(time=t,open=o,close=c,low=min(o,c) if lo is None else lo,high=max(o,c) if hi is None else hi,volume=100)
def plan():
    return dict(coin='ETH',start=T,asOf=T-45*M,issuedAt=T-30*M,forecast='LONG',candidate='LONG',direction='LONG',
                shadowDirection='LONG',reasons=[],atr=2,reference=dict(trigger=100,entryLimit=100.7,stop=98.7,target=103.6))
class Retest(unittest.TestCase):
    def setUp(self):
        self.rows=[bar(t,100.2,100.2) for t in range(T,T+H,M)]
        self.rows[0]=bar(T,99.9,100.1,99.9,100.2)
        self.rows[4]=bar(T+4*M,100.2,100.4,100.2,100.5)
        self.rows[7]=bar(T+7*M,100.2,100.2,99.99,100.3)
    def test_confirm_then_delay(self):
        p=v.replay(plan(),self.rows)
        self.assertEqual(p['confirmedAt'],T+10*M)
        self.assertEqual(p['entryTime'],T+11*M)
        self.assertEqual(p['entry'],100.2)
        self.assertEqual(p['exitTime'],T+H)
    def test_no_entry_on_wick(self):
        rows=[bar(t,99.9,99.9,99.8,100.4) for t in range(T,T+H,M)]
        self.assertEqual(v.replay(plan(),rows)['reason'],'noConfirmation')
    def test_wait_for_closed_delay(self):
        p=v.replay(plan(),self.rows[:11]);self.assertEqual(p['status'],'waiting')
        self.assertNotIn('entry',p)
        self.assertEqual(v.replay(plan(),self.rows[:12])['status'],'open')
    def test_retest_failure(self):
        self.rows[10]=bar(T+10*M,100.2,99.9)
        self.assertEqual(v.replay(plan(),self.rows)['reason'],'retest_failed')
    def test_ambiguous_never_profit(self):
        self.rows[11]=bar(T+11*M,100.2,100.2,98,104)
        p=v.replay(plan(),self.rows);self.assertEqual(p['status'],'ambiguous');self.assertNotIn('net',p)
    def test_reject_gap_before_entry(self):
        self.rows[11]=bar(T+11*M,101,101)
        self.assertEqual(v.replay(plan(),self.rows)['reason'],'chase')
    def test_quality_gate_preserves_direction_and_shadow(self):
        p=v.apply_skill(plan(),dict(n=96,hits=40,passGate=False))
        self.assertEqual(p['forecast'],'LONG');self.assertEqual(p['shadowDirection'],'LONG')
        self.assertEqual(p['direction'],'WAIT')
    def test_skill_last_known_label(self):
        ts=range(T-(v.SKILL+1)*H,T-H,H)
        scores={t:1 for t in ts};hours={t:bar(t,100,101 if i<55 else 99) for i,t in enumerate(ts)}
        p=v.skill_at(scores,hours,T)
        self.assertFalse(p['passGate']) # equal to always LONG
        scores[T-H]=-999;hours[T-H]=bar(T-H,100,99)
        self.assertEqual(p,v.skill_at(scores,hours,T))
    def test_training_no_future_label(self):
        ts=range(T-(v.TRAIN+1)*H,T-H,H)
        x={t:((1.,.2),{}) for t in ts};x[T]=((1.,.2),{})
        hours={t:bar(t,100,101 if i%2 else 99) for i,t in enumerate(ts)}
        score=v.train(x,hours,T)[0]
        hours[T]=bar(T,100,1000);hours[T-H]=bar(T-H,100,1)
        self.assertEqual(score,v.train(x,hours,T)[0])
    def test_no_late_records(self):
        s=live.empty(T);p=plan();p['issuedAt']=T
        s['calls']['ETH-'+str(T)]=p
        with self.assertRaises(ValueError):live.validate(s)
    def test_retry_missing_only(self):
        s=live.empty(T);s['calls']['ETH-'+str(T)]=plan()
        with patch.object(live,'make_plans',return_value={}) as f,patch.object(live.market,'clock',return_value=T-30*M):
            result=live.advance(s,{},T-30*M)
        self.assertNotIn('ETH',f.call_args.args[3]);self.assertEqual(result['calls'],s['calls'])
    def test_no_pre_cutoff(self):
        s=live.empty(T)
        with patch.object(live,'make_plans') as f,patch.object(live.market,'clock',return_value=T-50*M):
            live.advance(s,{},T-50*M)
        f.assert_not_called()
    def test_shortened_window_is_terminal(self):
        state=live.empty(T)
        state['calls']['ETH-'+str(T)]=plan()
        end=T+6*H
        with patch.object(live.market,'clock',return_value=end-30*M),patch.object(live,'make_plans') as new,patch.object(live.market,'optional',return_value=None):
            got=live.advance(state,{},end-30*M,end)
            new.assert_not_called()
        self.assertEqual(got['end'],end)
        self.assertEqual(got['calls'],state['calls'])
        with patch.object(live.market,'clock',return_value=end+M),patch.object(live,'make_plans') as new,patch.object(live.market,'optional',return_value=None):
            got=live.advance(got,{},end+M,end+H)
            new.assert_not_called()
        self.assertEqual(got['end'],end)
        self.assertEqual(got['summary']['all']['missing'],23)

if __name__=='__main__':unittest.main()
