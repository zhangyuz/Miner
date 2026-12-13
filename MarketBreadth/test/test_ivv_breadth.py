import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from pandas import DataFrame

from marketbreadth import MarketBreadth
from marketbreadth.models import MarketBreadthScore


class IVVBreadthTestCase(unittest.TestCase):
    def test_breadth_excludes_members_without_complete_moving_averages(self):
        snapshot = SimpleNamespace(as_of_date='20261007', tickers=['AAPL', 'NEW'])
        tickers = DataFrame({'ticker': ['AAPL', 'NEW'],
                             'sectorKey': ['Technology', 'Technology']})
        daily = DataFrame({
            'ticker': ['AAPL', 'NEW'], 'close': [3, 3],
            'sma20': [2, 2], 'sma50': [2, 2], 'sma200': [2, None],
        })
        saved = []

        with patch('marketbreadth._market_breadth.make_db_connection'), \
                patch('marketbreadth._market_breadth._tcs') as calendar, \
                patch('marketbreadth._market_breadth._mds') as market_data, \
                patch('marketbreadth._market_breadth.MarketBreadthScore.objects') as scores, \
                patch('marketbreadth._market_breadth.Ticker.objects'), \
                patch('marketbreadth._market_breadth.mongo_2_df', return_value=tickers), \
                patch.object(MarketBreadthScore, 'save', autospec=True,
                             side_effect=lambda score: saved.append(score)):
            scores.return_value.order_by.return_value.limit.return_value.first.return_value = (
                SimpleNamespace(trade_date=datetime(2026, 10, 6))
            )
            calendar.us_trade_dates_since.return_value = ['20261007']
            calendar.last_closed_us_trade_date.return_value = '20261007'
            market_data.get_index_tickers_on.return_value = snapshot
            market_data.get_tickers_daily_info_on.return_value = daily
            MarketBreadth.get_instance()._do_update_index_breadth('spx')

        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].score_sma200, 100)

    def test_missing_and_future_holdings_do_not_fill_historical_gap(self):
        snapshot = SimpleNamespace(as_of_date='20261001', tickers=['AAPL'])
        tickers = DataFrame({'ticker': ['AAPL'], 'sectorKey': ['Technology']})
        daily = DataFrame({
            'ticker': ['AAPL'], 'close': [3], 'sma20': [2],
            'sma50': [2], 'sma200': [2],
        })
        saved_dates = []

        def record_score(score):
            saved_dates.append(score.trade_date)

        with patch('marketbreadth._market_breadth.make_db_connection'), \
                patch('marketbreadth._market_breadth._tcs') as calendar, \
                patch('marketbreadth._market_breadth._mds') as market_data, \
                patch('marketbreadth._market_breadth.MarketBreadthScore.objects') as scores, \
                patch('marketbreadth._market_breadth.Ticker.objects'), \
                patch('marketbreadth._market_breadth.mongo_2_df', return_value=tickers), \
                patch.object(MarketBreadthScore, 'save', autospec=True, side_effect=record_score):
            scores.return_value.order_by.return_value.limit.return_value.first.return_value = (
                SimpleNamespace(trade_date=datetime(2026, 4, 1))
            )
            calendar.us_trade_dates_since.return_value = [
                '20260402', '20260403', '20261001',
            ]
            calendar.last_closed_us_trade_date.return_value = '20261001'
            market_data.get_index_tickers_on.side_effect = [None, snapshot, snapshot]
            market_data.get_tickers_daily_info_on.return_value = daily

            MarketBreadth.get_instance()._do_update_index_breadth('spx')

        self.assertEqual(saved_dates, [datetime(2026, 10, 1)])


class BackfillBreadthTestCase(unittest.TestCase):
    """Days the daily job skipped (no same-day IVV snapshot) are scored from constituents the caller supplies."""
    TICKERS = DataFrame({'ticker': ['AAPL', 'MSFT', 'XOM'],
                         'sectorKey': ['technology', 'technology', 'energy']})
    DAILY = DataFrame({'ticker': ['AAPL', 'MSFT', 'XOM'], 'close': [3, 1, 3],
                       'sma20': [2, 2, 2], 'sma50': [2, 2, 4], 'sma200': [2, 2, 2]})

    def run_backfill(self, members_on, stored=()):
        saved = []
        with patch('marketbreadth._market_breadth.make_db_connection'), \
                patch('marketbreadth._market_breadth._tcs') as calendar, \
                patch('marketbreadth._market_breadth._mds') as market_data, \
                patch('marketbreadth._market_breadth.MarketBreadthScore.objects') as scores, \
                patch('marketbreadth._market_breadth.Ticker.objects'), \
                patch('marketbreadth._market_breadth.mongo_2_df', return_value=self.TICKERS), \
                patch.object(MarketBreadthScore, 'save', autospec=True, side_effect=saved.append):
            scores.side_effect = lambda **kw: SimpleNamespace(
                first=lambda: object() if kw.get('index_name') == 'spx' and kw.get('trade_date') in stored else None)
            calendar.last_closed_us_trade_date.return_value = '20261211'
            market_data.get_tickers_daily_info_on.return_value = self.DAILY
            written = MarketBreadth.get_instance().backfill_index_breadth('spx', members_on)
            market_data.get_index_tickers_on.assert_not_called()
            daily_calls = [c.kwargs for c in market_data.get_tickers_daily_info_on.call_args_list]
        return written, saved, daily_calls

    def test_gap_day_is_scored_from_the_supplied_constituents(self):
        written, saved, daily_calls = self.run_backfill({'20260615': ['AAPL', 'MSFT', 'XOM']})
        self.assertEqual(written, ['20260615'])
        self.assertEqual(daily_calls, [{'tickers': ['AAPL', 'MSFT', 'XOM'], 'trade_date': '20260615'}])
        score = saved[0]
        self.assertEqual((score.index_name, score.trade_date), ('spx', datetime(2026, 6, 15)))
        # per-sector share above the average, summed over sectors (same scale as the daily job)
        self.assertEqual([(s.sector_key, s.score) for s in score.sector_score20],
                         [('energy', 100.0), ('technology', 50.0)])
        self.assertEqual((score.score_sma20, score.score_sma50, score.score_sma200), (150.0, 50.0, 150.0))

    def test_days_already_scored_and_unclosed_days_are_left_alone(self):
        written, saved, _ = self.run_backfill(
            {'20260615': ['AAPL'], '20260616': ['AAPL'], '20261214': ['AAPL']}, stored={datetime(2026, 6, 15)})
        self.assertEqual(written, ['20260616'])
        self.assertEqual([s.trade_date for s in saved], [datetime(2026, 6, 16)])


if __name__ == '__main__':
    unittest.main()
