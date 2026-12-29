import copy,sys,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import strategy_rr_run as rr
import strategy_v2 as v2

T,H,M=rr.START,rr.H,60_000
def source(side='LONG',start=T,filtered=None):
    d=1 if side=='LONG' else -1
    return dict(coin='ETH',start=start,issuedAt=start-30*M,forecast=side,
                direction=side if filtered is None else filtered,atr=2,reasons=[],
                reference=dict(trigger=100,entryLimit=100+d*.5,stop=100-d*2,target=100+d*4))
def bar(t,o=100.2,c=100.2,lo=None,hi=None):
    return dict(time=t,open=o,close=c,low=min(o,c) if lo is None else lo,high=max(o,c) if hi is None else hi,volume=100)
class RR(unittest.TestCase):
    def test_exact_or_better_net_rr_both_sides(self):
        for side in ('LONG','SHORT'):
            p=source(side);r=rr.target_for(p)
            for e in (r['trigger'],r['entryLimit']):
                self.assertGreaterEqual(v2.pnl(side,e,r['target'])['net'],-2*v2.pnl(side,e,r['stop'])['net'])
    def test_forward_only_and_separate_filter(self):
        p=source(filtered='WAIT')
        j={'calls':{'ETH-'+str(T):p}}
        with patch.object(rr.market,'clock',return_value=T-25*M):
            s=rr.advance(None,j,T-25*M)
        call=s['calls']['ETH-'+str(T)]
        self.assertEqual(call['filtered'],'WAIT');self.assertEqual(call['research'],'LONG')
        self.assertEqual(p['reference']['target'],104)
        with patch.object(rr.market,'clock',return_value=T+M):
            late=rr.advance(None,j,T+M)
        self.assertFalse(late['calls'])
        bad=copy.deepcopy(j);bad['calls']['ETH-'+str(T)]['atr']=3
        with self.assertRaises(ValueError):rr.validate(s,bad)
    def test_no_after_end(self):
        j={'calls':{'ETH-'+str(rr.END):source(start=rr.END)}}
        with patch.object(rr.market,'clock',return_value=rr.END-30*M):
            s=rr.advance(None,j,rr.END-30*M)
        self.assertFalse(s['calls'])
    def test_replay_size_cost_risk_and_target(self):
        p=rr.make_plan(source(),T-25*M)
        rows=[bar(t) for t in range(T,T+H,M)]
        rows[0]=bar(T,99.9,100.1,99.9,100.2)
        rows[4]=bar(T+4*M,100.2,100.4,100.2,100.5)
        rows[7]=bar(T+7*M,100.2,100.2,99.99,100.3)
        rows[12]=bar(T+12*M,100.2,100.2,100.1,p['reference']['target']+.1)
        pos=rr.simulate(p,rows,'filtered',25,None)
        self.assertEqual(pos['status'],'closed'); self.assertEqual(pos['reason'],'target')
        self.assertLessEqual(pos['riskUsd'],1.000000001);self.assertLessEqual(pos['margin'],20)
        self.assertGreaterEqual(pos['realizedR'],2)
        self.assertAlmostEqual(pos['entryNotional']/10,pos['margin'])
        self.assertGreater(pos['feeUsd'],0)
        self.assertEqual(rr.simulate(p,rows,'filtered',None,'uncertain_prior')['status'],'blocked')
    def test_rounding_and_margin_cap(self):
        p=source();p['reference']['stop']=99.98;p['reference']['entryLimit']=100.01
        self.assertIsNotNone(rr.target_for(p))
        p['reference']['stop']=90
        self.assertIsNone(rr.target_for(p))
if __name__=='__main__':unittest.main()
