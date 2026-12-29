import sys,unittest,copy
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import strategy_v42 as v
import strategy_v41 as v41
import strategy_v2 as v2
from test_strategy_v41 import T,bar,entry,annotated,future
class V42(unittest.TestCase):
    def test_six_hour_unchanged(self):
        e=entry();r=future(e)
        self.assertEqual(v.outcome(e,r,set(),6),v41.outcome(e,r,set(),6))
    def test_extended_hit_with_same_stop_rr(self):
        e=entry();r=future(e,24);t=T+9*v.H
        r[t]=bar(t,e['entry'],lo=e['entry'],hi=e['target'])
        self.assertEqual(v.outcome(e,r,set(),6)['reason'],'time')
        for h in (12,24):
            o=v.outcome(e,r,set(),h);self.assertEqual(o['reason'],'target');self.assertGreaterEqual(o['realizedR'],2)
    def test_flow_uses_only_closed_bars(self):
        def row(t):return dict(time=t,close=100.,quote=1000.,buy=600.)
        f={v.H:{t:row(t) for t in range(T-26*v.H,T+v.H,v.H)},
           v.Q:{t:row(t) for t in range(T-25*v.H,T+v.H,v.Q)}}
        q=[bar(t,100) for t in range(T-v.H,T-v.Q,v.Q)]
        a=v.flow_features('ETH','LONG',T,f,f,5,q)
        f[v.Q][T-v.Q]['buy']=0;f[v.H][T-v.H]['buy']=0;f[v.Q][T]['close']=10000
        self.assertEqual(a,v.flow_features('ETH','LONG',T,f,f,5,q))
        f[v.Q][T-2*v.Q]['buy']=0
        self.assertNotEqual(a,v.flow_features('ETH','LONG',T,f,f,5,q))
    def test_stress_scales_with_hold(self):
        e=entry();r=future(e,24);t=T+18*v.H
        r[t]=bar(t,e['entry'],lo=e['entry'],hi=e['target'])
        e['outcomes']={'24':v.outcome(e,r,set(),24)}
        p=v.portfolio([e],[.7],.6,24,T,T+24*v.H)
        pos=p['closed'][0]
        self.assertAlmostEqual(pos['fundingStressUsd'],pos['entryNotional']*.0009)
        self.assertGreaterEqual(pos['realizedR'],2)
if __name__=='__main__':unittest.main()
