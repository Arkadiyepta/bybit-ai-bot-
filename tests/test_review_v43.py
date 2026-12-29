import sys,unittest,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import review_strategy_v43 as review
import strategy_v43 as v
from test_strategy_v43 import plan,close,funding,F
class Review(unittest.TestCase):
    def test_published_report(self):
        d=Path(__file__).resolve().parent
        r=json.loads((d/'strategy-v43-history.json').read_text())
        s=json.loads((d/'strategy-v43-screen.json').read_text())
        self.assertEqual(review.screening(r)['reasons'],s['reasons'])
        self.assertEqual(s['decision'],'WAIT')
        self.assertEqual(len(s['walkDecisions']),6)
        for out,p in zip(s['walkDecisions'],r['walk']['periods']):
            self.assertEqual(out['reasons'],review.issues(p['training']))
            self.assertEqual(out['decision'],'WAIT')
    def test_empty_and_too_small(self):
        self.assertEqual(review.screening({})['decision'],'WAIT')
        m=dict(entries=4,unknown=0,winRate=1.,fullRate=1.,netUsd=8.,stressUsd=7.)
        self.assertEqual(review.issues(m),['small_sample'])
        self.assertEqual(review.issues(dict(m,entries=100,fullRate=.59)),['full_2R_rate'])
    def test_reject_duplicate_and_unverified_profit(self):
        e=v.reserve_target(plan(),6)
        r=v.cash(e,close(e,F),25,funding())
        review.audit([r],v.metrics([r]))
        with self.assertRaises(ValueError):review.audit([r,r],v.metrics([r,r]))
        changed=dict(r,netUsd=r['netUsd']+1)
        with self.assertRaises(ValueError):review.audit([changed],v.metrics([changed]))
