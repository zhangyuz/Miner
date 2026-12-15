"""The scoring task hooks run the scoring rounds: rows written, a session scored, a call graded."""
from datetime import date, datetime, timedelta
from unittest.mock import patch

from intel.config import DEFAULTS
from intel.contracts import BasketMember, Call, StageState, ThemeMetric
from intel.scoring.gdelt_breadth import STATE_NAME
from intel.store import find, get, insert_new
from intel.tasks import build_schedules, ingest, process

from _intel_testdb import IntelDbTestCase
from _scoring_kit import hexid, item, store, story, theme
from test_after_close import AS_OF, BASKET, NOW, T1, TRADE, bars, buzz
from test_gdelt_breadth import FakeGdelt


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


class GdeltHookTest(IntelDbTestCase):
    def test_gdelt_hook_builds_the_client_from_settings_and_writes_the_breadth(self):
        store(self.db, themes=[theme(1, datetime(2026, 11, 1)).model_copy(update={'keywords': ['nuclear']})])
        fake = FakeGdelt()
        with patch('intel.ingest.gdelt.GdeltClient', return_value=fake) as client, \
                patch('intel.scoring.gdelt_breadth.utcnow', return_value=datetime(2026, 12, 10, 6)):
            result = ingest.run_gdelt_round(self.db, DEFAULTS)
        client.assert_called_once_with(DEFAULTS)
        self.assertEqual((result.ok, result.saved), (True, 1))
        state = get(self.db, StageState, name=STATE_NAME)
        self.assertEqual(state.data['days']['20261209'], {hexid('th', 1): 0.01})
        self.assertEqual(len(fake.queries), 1)

    def test_beat_entry_still_runs_the_gdelt_task(self):
        entry = {e.name: e for e in build_schedules(DEFAULTS)}['intel-gdelt']
        self.assertIs(entry.task, ingest.collect_gdelt)
