import sys,unittest,copy
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import strategy_v41 as v
import strategy_v4 as v4
import strategy_v2 as v2
try:
    import check_strategy_v41 as check
except ModuleNotFoundError as e:
    if e.name not in ('numpy','sklearn'):raise
    check=None

T=1798556400000
def bar(t,o=100.2,c=None,lo=None,hi=None):
    c=o if c is None else c
    return dict(time=t,open=o,close=c,low=min(o,c) if lo is None else lo,high=max(o,c) if hi is None else hi,volume=100)
def plan(side='LONG',setup='breakout'):
    d=1 if side=='LONG' else -1
    return dict(coin='ETH',start=T,asOf=T-v.Q,side=side,setup=setup,stopATR=.3,
                atr=5.,trigger=100.,stop=100.-d,entryLimit=100.+d*.5,
                volumeRef=500,base=[0.]*16)
def rows(side='LONG'):
    d=1 if side=='LONG' else -1
    r=[bar(T+i*v.M,100+d*.2) for i in range(60)]
    r[0]=bar(T,100-d*.1,100+d*.2)
    return r
def entry(side='LONG'):
    return v.confirmed(plan(side),rows(side))
def future(e,n=6):
    return {t:bar(t,e['entry']) for t in range(T,T+n*v.H,v.M)}
def annotated(e,reason='target',duration=5):
    e=copy.deepcopy(e)
    x=e['target'] if reason=='target' else e['stop']
    pnl=v2.pnl(e['side'],e['entry'],x)
    risk=-v2.pnl(e['side'],e['entry'],e['stop'])['net']
    e['outcomes']={str(h):dict(status='closed',reason=reason,exit=x,exitTime=e['entryTime']+duration*v.M,
                             unitNet=pnl['net'],unitFees=pnl['fees'],realizedR=pnl['net']/risk) for h in v.HORIZONS}
    return e
class V41(unittest.TestCase):
    def test_features_do_not_use_fill_or_future(self):
        for s in v4.SIDES:
            p=plan(s);r=rows(s);a=v.confirmed(p,r);self.assertIsNotNone(a)
            d=1 if s=='LONG' else -1
            r[6]=bar(T+6*v.M,100+d*.3,lo=98,hi=102)
            r[40]=bar(T+40*v.M,150)
            b=v.confirmed(p,r)
            self.assertIsNotNone(b);self.assertNotEqual(a['entry'],b['entry'])
            self.assertEqual(a['features'],b['features'])
            self.assertEqual(a['entryTime'],T+6*v.M)
            self.assertEqual(a['confirmedAt'],T+5*v.M)
            self.assertGreaterEqual(a['plannedRR'],2)
    def test_target_after_one_hour_and_before_six(self):
        for s in v4.SIDES:
            e=entry(s);r=future(e)
            t=T+2*v.H
            r[t]=bar(t,e['entry'],lo=min(e['entry'],e['target']),hi=max(e['entry'],e['target']))
            self.assertEqual(v.outcome(e,r,set(),1)['reason'],'time')
            result=v.outcome(e,r,set(),3)
            self.assertEqual(result['reason'],'target')
            self.assertGreaterEqual(result['realizedR'],2)
    def test_stop_and_ambiguous_gap(self):
        e=entry();r=future(e);t=e['entryTime']
        r[t]=bar(t,e['entry'],lo=e['stop'],hi=e['entry'])
        x=v.outcome(e,r,set(),6);self.assertEqual(x['reason'],'stop');self.assertAlmostEqual(x['realizedR'],-1)
        r[t]=bar(t,e['entry'],lo=e['stop'],hi=e['target'])
        self.assertEqual(v.outcome(e,r,set(),6)['status'],'ambiguous')
        r[t]=bar(t,98.5)
        self.assertLess(v.outcome(e,r,set(),6)['realizedR'],-1)
        r[t]=bar(t,70)
        self.assertEqual(v.outcome(e,r,set(),6)['status'],'liquidation_uncertain')
    def test_unknown_before_target(self):
        e=entry();r=future(e)
        t=T+2*v.H;r[t]=bar(t,e['entry'],lo=e['entry'],hi=e['target'])
        self.assertEqual(v.outcome(e,r,{T+v.H},6)['status'],'unconfirmed')
    def test_no_overlapping_portfolio_and_dollar_risk(self):
        a=annotated(entry(),duration=100)
        b=copy.deepcopy(a);b['start']+=v.H;b['entryTime']+=v.H
        p=v.replay_portfolio([b,a],[.9,.8],.6,6,T,T+8*v.H)
        self.assertEqual(len(p['closed']),1);self.assertEqual(p['skippedActive'],1)
        r=p['closed'][0];self.assertLessEqual(r['riskUsd'],1.00000000001)
        self.assertLessEqual(r['margin'],20)
        self.assertGreaterEqual(r['netUsd'],2*r['riskUsd']-1e-10)
    def test_same_minute_highest_score_first(self):
        a=annotated(entry(),reason='stop')
        b=annotated(entry(),reason='target')
        p=v.replay_portfolio([a,b],[.61,.8],.6,6,T,T+8*v.H)
        self.assertEqual(p['closed'][0]['reason'],'target')
    def test_unknown_blocks_and_isnt_profit(self):
        a=annotated(entry());a['outcomes']['6']=dict(status='ambiguous',reason='both',exitTime=T+v.H)
        b=annotated(entry());b.update(start=T+2*v.H,entryTime=T+2*v.H+6*v.M)
        b['outcomes']['6']['exitTime']=T+2*v.H+10*v.M
        p=v.replay_portfolio([a,b],[.9,.9],.6,6,T,T+9*v.H)
        self.assertEqual(len(p['unknown']),1);self.assertEqual(p['skippedBlocked'],1)
        m=v.metrics(p['closed'],p['unknown']);self.assertIsNone(m['netUsd']);self.assertEqual(m['tpRate'],0)
    def test_label_maturity_purge(self):
        a=annotated(entry());b=copy.deepcopy(a);b['start']+=v.H
        self.assertEqual(v.matured([a,b],6,T,T+6*v.H),[a])
    def test_h4_only_complete_utc_aligned(self):
        hours=[bar(T+i*v.H) for i in range(201)]
        agg=v.closed_h4(hours)
        self.assertTrue(all(r['time']%(4*v.H)==0 for r in agg))
        self.assertLessEqual(agg[-1]['time']+4*v.H,hours[-1]['time']+v.H)
    @unittest.skipIf(check is None, "optional research requirements absent")
    def test_zero_entries_not_passed(self):
        self.assertFalse(check.passed(v.metrics([])))
if __name__=='__main__':unittest.main()
