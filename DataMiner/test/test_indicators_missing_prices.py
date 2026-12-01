import unittest
from datetime import datetime
from unittest.mock import patch

import numpy as np
from pandas import DataFrame

from dataminer import _indicators


class IndicatorsMissingPricesTestCase(unittest.TestCase):
    def test_missing_close_in_latest_window_marks_sma_update_failed(self):
        bars = DataFrame({
            'close': [10.0, 11.0, np.nan, 13.0, 14.0],
            'sma3': [np.nan] * 5,
        })

        class Query:
            def order_by(self, field):
                return self

        with patch.object(_indicators, '_get_since_trade_date_for_indicator',
                          return_value=datetime(2026, 10, 1)), \
                patch.object(_indicators.TickerDailyInfo, 'objects', return_value=Query()), \
                patch.object(_indicators, 'mongo_2_df', return_value=bars):
            result = _indicators._update_indicator_with_details(
                'AAPL', indicator='sma', period=3)

        self.assertFalse(result)


if __name__ == '__main__':
    unittest.main()
