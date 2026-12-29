import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import strategy_v43 as v
import check_strategy_v43 as chk

T=(chk.B//v.FUNDING_PERIOD)*v.FUNDING_PERIOD-v.H
F=T+v.H
def plan(side='LONG'):
    d=1 if side=='LONG' else -1
    return dict(coin='ETH',side=side,start=T,setup='reversal',entryTime=T+6*v.M,entry=100.,
                stop=100-d,oiChange=.005,target=100+d*3,plannedRR=2.)
def quote(t,price=100):
    return dict(open=price,close=price,high=price+.05,low=price-.05,time=t,volume=200)
def funding(rate=.0001):return {F:dict(rate=rate,mark=100,time=F)}
def close(e,t):return dict(exit=e['target'],exitBar=t,knownBy=t+v.M,reason='target')

class Test43(unittest.TestCase):
    def test_exact_costs_with_reserve(self):
        for side in ('LONG','SHORT'):
            e=v.reserve_target(plan(side),6)
            self.assertAlmostEqual(e['reserve'],.0003)
            fee=.0003 if side=='LONG' else -.0003
            f=funding(fee);f[F]['mark']=100*(1+(.0002 if side=='LONG' else -.0002))
            r=v.cash(e,close(e,F),25,f)
            self.assertGreaterEqual(r['realizedR'],2-1e-10)
            r=v.cash(e,dict(exit=e['stop'],knownBy=F+v.M,reason='stop'),25,f)
            self.assertAlmostEqual(r['realizedR'],-1)
            self.assertLessEqual(r['riskUsd'],1+1e-10);self.assertLessEqual(r['margin'],20)
    def test_funding_direction(self):
        for side,d in [('LONG',1),('SHORT',-1)]:
            e=v.reserve_target(plan(side),6)
            r=v.cash(e,close(e,F),10,funding())
            self.assertAlmostEqual(r['fundingUsd'],-d*r['quantity']*.01)
            self.assertLessEqual(r['riskUsd'],.4+1e-10)
            self.assertLessEqual(r['margin'],8)
    def test_boundary_and_unknown(self):
        e=v.reserve_target(plan(),6)
        self.assertEqual(v.cash(e,close(e,F-v.M),25,{})['fundingUsd'],0)
        self.assertEqual(v.cash(e,close(e,F),25,{})['reason'],'funding_missing')
        self.assertEqual(v.reserve_target(plan(),12)['reserve'],2*v.RESERVE)
    def test_nominal_target_not_full(self):
        e=v.reserve_target(plan(),6)
        r=v.cash(e,close(e,F),25,funding(.003))
        m=v.metrics([r]);self.assertEqual(m['targets'],1);self.assertEqual(m['full2R'],0)
    def test_oi_cutoff(self):
        rows=[quote(t,100+i*.01) for i,t in enumerate(range(T-201*v.H,T-v.H,v.H))]
        qs=[quote(t) for t in range(T-v.H,T-v.Q,v.Q)]
        oi={T-2*v.Q:101,T-2*v.Q-v.H:100,T-v.Q:1000}
        p=v.prepare('ETH',T,rows,qs,oi)
        self.assertAlmostEqual(p['oiChange'],.01)
        self.assertTrue(v.gate_ok(p,'expansion'));self.assertFalse(v.gate_ok(p,'contraction'))
        self.assertFalse(v.gate_ok(dict(p,oiChange=None),'expansion'))
        with self.assertRaises(ValueError):v.prepare('ETH',T,rows,qs,oi,T-30000)
    def test_skip_unknown_selection(self):
        m=dict(entries=110,unknown=0,stressUsd=1.,netUsd=2.,fullWilson95=[.2,.3],closedDrawdownUsd=2.)
        a=dict(metrics=m,missingOI=0,rule='a')
        b=dict(a,metrics=dict(m,unknown=1,fullWilson95=[.7,.8]),rule='b')
        self.assertEqual(v.select([a,b]),'a');self.assertIsNone(v.select([b]))
        self.assertFalse(v.achieved(v.metrics([])))
    def test_barrier_and_gap(self):
        e=v.reserve_target(plan(),6);t=e['entryTime'];bar=quote(t)
        self.assertEqual(v.settle(e,{t:dict(bar,low=98,high=109)},set(),6)['reason'],'ambiguous')
        self.assertEqual(v.settle(e,{t:quote(t,98)},set(),6)['reason'],'stopGap')
        self.assertEqual(v.settle(e,{t:quote(t,98)},{T},6)['reason'],'unverified')
    def test_no_concurrent_entries(self):
        a=plan();b=dict(a,start=F,entryTime=F+6*v.M)
        a['outcomes']={6:close(v.reserve_target(a,6),F+12*v.M)}
        chosen,out=v.portfolio([b,a],('reversal','all',6),{'ETH':funding()},T,T+24*v.H)
        self.assertEqual(len(chosen),1);self.assertEqual(out['skipped'],1)
    def test_confirmation_does_not_read_future(self):
        p=dict(coin='ETH',start=T,atr=2.,lo=100.,hi=101.,trend=1,move=-.5,volumeRef=50.,oiChange=.01)
        rows=[quote(t,100.1) for t in range(T,T+v.H,v.M)]
        rows[0]=quote(T,99.9)
        s=v.probe(p,'reversal',rows)
        self.assertIsNotNone(s);self.assertEqual(s['entryTime'],T+6*v.M)
        rows[6].update(high=150,low=50,close=130)
        self.assertEqual(s,v.probe(p,'reversal',rows))
if __name__=='__main__':unittest.main()
