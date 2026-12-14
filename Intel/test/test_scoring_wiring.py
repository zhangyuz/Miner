"""The scoring task hooks call the scoring rounds (no NotWired left)."""
from datetime import datetime
from unittest.mock import patch

from intel.config import DEFAULTS
from intel.contracts import RoundResult, StageState
from intel.scoring.gdelt_breadth import STATE_NAME
from intel.store import get
from intel.tasks import build_schedules, ingest, process

from _intel_testdb import IntelDbTestCase
from _scoring_kit import hexid, store, theme
from test_gdelt_breadth import FakeGdelt


class ScoringHooksTest(IntelDbTestCase):
    def test_theme_metrics_hook_runs_the_hourly_round(self):
        self.assertEqual(process.run_theme_metrics_round(self.db, DEFAULTS), RoundResult())

    def test_after_close_hook_runs_the_after_close_round(self):
        with patch('intel.scoring.daily.utcnow', return_value=datetime(2026, 12, 10, 22, 30)):
            result = process.run_after_close_round(self.db, DEFAULTS)
        self.assertEqual((result.scored, result.saved, result.skipped), ([], 0, []))
        self.assertTrue(result.waiting)

    def test_grade_calls_hook_runs_the_grading_round(self):
        self.assertEqual(process.run_grade_calls_round(self.db, DEFAULTS), RoundResult())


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
        self.assertEqual(state.data['days'], {'20261209': {hexid('th', 1): 0.01}})
        self.assertEqual(len(fake.queries), 1)

    def test_beat_entry_still_runs_the_gdelt_task(self):
        entry = {e.name: e for e in build_schedules(DEFAULTS)}['intel-gdelt']
        self.assertIs(entry.task, ingest.collect_gdelt)
