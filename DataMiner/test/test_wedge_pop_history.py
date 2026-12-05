"""WedgePop.update_wedge_pop outcome for tickers with short or missing history. No database."""
from unittest import TestCase
from unittest.mock import patch

import pandas as pd
from dataminer import WedgePop
from dataminer._wedge_pop import WedgeConfig


def history(n: int) -> pd.DataFrame:
    return pd.DataFrame({'_id': [{'$oid': f'{i:024x}'} for i in range(n)],
                         'trade_date': pd.bdate_range('2026-01-01', periods=n), 'ticker': 'NEW',
                         'open': 10.0, 'high': 10.5, 'low': 9.5, 'close': 10.0, 'volume': 1000.0,
                         'ema10': 10.0, 'ema20': 10.0})


class UpdateWedgePopHistoryTest(TestCase):
    def run_update(self, data: pd.DataFrame) -> tuple[bool, int]:
        with patch.object(WedgePop, '_prepare_data', return_value=data), \
                patch('dataminer._wedge_pop.retry_mongo_operation') as write:
            return WedgePop.get_instance().update_wedge_pop('NEW'), write.call_count

    def test_a_new_listing_is_skipped_not_failed(self):
        """A ticker listed a few weeks ago has nothing to compute yet; that must not fail the index task."""
        ok, writes = self.run_update(history(2 * WedgeConfig.VOLUME_ROLLING_WINDOW - 1))
        self.assertTrue(ok)
        self.assertEqual(writes, 0)

    def test_no_data_is_a_failure(self):
        ok, writes = self.run_update(pd.DataFrame())
        self.assertFalse(ok)
        self.assertEqual(writes, 0)

    def test_enough_history_writes_each_new_day(self):
        n = 2 * WedgeConfig.VOLUME_ROLLING_WINDOW + 3
        ok, writes = self.run_update(history(n))
        self.assertTrue(ok)
        self.assertEqual(writes, 3)
