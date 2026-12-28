from datetime import date, datetime, timedelta
from unittest.mock import patch

from intel.config import DEFAULTS
from intel.contracts import BasketMember, Call, ThemeMetric
from intel.store import find, insert_new
from intel.tasks import process

from _intel_testdb import IntelDbTestCase
from _scoring_kit import item, store, story, theme
from test_after_close import AS_OF, BASKET, NOW, T1, TRADE, bars, buzz


class ScoringHooksTest(IntelDbTestCase):
    def test_theme_metrics_hook_writes_the_hourly_rows(self):
        st = story(1, AS_OF - timedelta(hours=3), AS_OF, primary=T1)
        store(self.db, themes=[theme(1, AS_OF - timedelta(hours=3))], stories=[st],
              items=[item(st.story_id, AS_OF - timedelta(hours=1, minutes=30), 'syn_alice')])
        with patch('intel.scoring.attention.utcnow', return_value=AS_OF + timedelta(minutes=5)):
            result = process.run_theme_metrics_round(self.db, DEFAULTS)
        rows = {r.ts: r.mentions_w for r in find(self.db, ThemeMetric, {'theme_id': T1, 'period': 'hour'})}
        self.assertEqual(rows, {AS_OF - timedelta(hours=2): 1.0, AS_OF - timedelta(hours=1): 0.0})
        self.assertEqual(result.saved, 2)

    def test_after_close_hook_scores_the_session(self):
        bars(self.db)
        st = story(1, datetime(2026, 12, 7), AS_OF, primary=T1)
        store(self.db, themes=[theme(1, datetime(2026, 12, 7), basket=BASKET)], stories=[st],
              items=buzz(st.story_id))
        with patch('intel.scoring.daily.utcnow', return_value=NOW):
            result = process.run_after_close_round(self.db, DEFAULTS)
        self.assertEqual((result.scored, result.saved), ([TRADE], 1))
        self.assertEqual(len(find(self.db, ThemeMetric, {'theme_id': T1, 'period': 'day'})), 1)

    def test_grade_calls_hook_grades_a_due_call(self):
        bars(self.db, last=date(2026, 12, 17))
        insert_new(self.db, [Call(theme_id=T1, trade_date=TRADE, as_of=AS_OF, created_at=NOW, direction='rise',
                                  score=0.6, stage='emerging', reasons=['理由'], contributions={},
                                  basket=[BasketMember(symbol=s, weight=w) for s, w in BASKET])])
        with patch('intel.evaluate.forward.utcnow', return_value=datetime(2026, 12, 18, 1)):
            result = process.run_grade_calls_round(self.db, DEFAULTS)
        graded, = find(self.db, Call, {})
        self.assertEqual(result.saved, 1)
        self.assertIsNotNone(graded.excess_5d)
