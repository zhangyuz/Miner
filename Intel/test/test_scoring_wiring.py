"""The three scoring task hooks call the scoring rounds (no NotWired left)."""
from datetime import datetime
from unittest.mock import patch

from intel.config import DEFAULTS
from intel.contracts import RoundResult
from intel.tasks import process

from _intel_testdb import IntelDbTestCase


class ScoringHooksTest(IntelDbTestCase):
    def test_theme_metrics_hook_runs_the_hourly_round(self):
        self.assertEqual(process.run_theme_metrics_round(self.db, DEFAULTS), RoundResult())

    def test_after_close_hook_runs_the_after_close_round(self):
        with patch('intel.scoring.daily.utcnow', return_value=datetime(2026, 12, 10, 22, 30)):
            result = process.run_after_close_round(self.db, DEFAULTS)
        self.assertEqual((result.trade_date, result.saved), ('20261210', 0))
        self.assertTrue(result.skipped)

    def test_grade_calls_hook_runs_the_grading_round(self):
        self.assertEqual(process.run_grade_calls_round(self.db, DEFAULTS), RoundResult())
