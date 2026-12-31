"""Bars stored on the evening of their session are corrected once Yahoo's values are final (disposable MongoDB)."""
import itertools
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch
from urllib.parse import urlparse

import pandas as pd
from bson import ObjectId
from dataminer import MarketDataShovel, WedgePop
from dataminer._wedge_pop import WedgeConfig
from mongoengine import disconnect

from test.market_data._mongo import TestDatabase, available, test_mongo_uri

SESSIONS = ['20261218', '20261217', '20261216', '20261215']
EVENING = datetime(2026, 12, 18, 22, 30, tzinfo=timezone.utc)
_serial = itertools.count()


def key(day):
    return f'{day[:4]},{day[4:6]},{day[6:]},00,00,00,000000'


def stored_at(when):
    return ObjectId(f'{int(when.timestamp()):08x}{next(_serial):016x}')


def yahoo(**tickers):
    """{'AME': {'20261218': (o, h, l, c, v)}} as yf.download(group_by='ticker') returns it."""
    days = sorted({d for rows in tickers.values() for d in rows})
    names = ('Open', 'High', 'Low', 'Close', 'Volume')
    data = {(t.replace('_', '-').replace('IDX', '^'), n): [rows.get(d, (float('nan'),) * 5)[i] for d in days]
            for t, rows in tickers.items() for i, n in enumerate(names)}
    return pd.DataFrame(data, index=pd.DatetimeIndex(days))


@unittest.skipUnless(available(), 'test MongoDB not running (see test/market_data/_mongo.py)')
class StoredBarsTest(unittest.TestCase):
    def setUp(self):
        self.ctx = TestDatabase()
        self.db = self.ctx.__enter__()
        uri = urlparse(test_mongo_uri())
        self.calendar = Mock()
        self.calendar.us_trade_dates_since.side_effect = lambda start: [d for d in SESSIONS if d > start]
        self.patches = [patch.dict(os.environ, {'RUNTIME_ENV': 'TEST', 'MONGO_HOST': uri.hostname,
                                                'MONGO_PORT': str(uri.port), 'MONGO_DB': self.db.name}),
                        patch('dataminer._market_data_shovel.sleep')]
        for p in self.patches:
            p.start()
        disconnect()
        self.shovel = MarketDataShovel.get_instance()
        self.patches.append(patch.object(self.shovel, '_tcs', self.calendar))
        self.patches[-1].start()

    def tearDown(self):
        disconnect()
        for p in reversed(self.patches):
            p.stop()
        self.ctx.__exit__(None, None, None)

    def store(self, ticker, day, ohlcv, when=EVENING, **extra):
        o, h, l, c, v = ohlcv
        self.db.ticker_daily_info.insert_one({
            '_id': stored_at(when), 'ticker': ticker, 'trade_date': key(day), 'interval': '1d',
            'open': o, 'high': h, 'low': l, 'close': c, 'volume': v, **extra})

    def bar(self, ticker, day='20261218'):
        return self.db.ticker_daily_info.find_one({'ticker': ticker, 'trade_date': key(day)})


class WedgeAgainTest(StoredBarsTest):
    """The states of the last sessions are judged again from the settled bars."""

    def update(self, bars, again):
        """The states of so many stored bars, all marked as judged before their volume was final."""
        days = [f'{day:%Y%m%d}' for day in pd.bdate_range(end='2026-12-18', periods=bars)]
        for i, day in enumerate(days):
            state = {'wedge_status': 'evening'} if i >= 2 * WedgeConfig.VOLUME_ROLLING_WINDOW else {}
            self.store('AME', day, (10.0, 10.5, 9.5, 10.0, 1000), ema10=10.0, ema20=10.0, **state)
        with patch('dataminer._wedge_pop.TradeCalendarShovel') as calendar:
            calendar.get_instance.return_value.get_last_closed_trade_date_before.return_value = days[-1]
            self.assertTrue(WedgePop.get_instance().update_wedge_pop('AME', again))
        return [self.bar('AME', day).get('wedge_status') for day in days[2 * WedgeConfig.VOLUME_ROLLING_WINDOW - 1:]]

    def test_only_the_last_sessions_are_judged_again(self):
        self.assertEqual(self.update(50, again=3), [None, 'evening', 'evening', 'evening', 'none', 'none', 'none'])

    def test_a_new_listing_without_enough_bars_is_no_failure(self):
        self.assertEqual(self.update(43, again=3), [])

    def test_a_ticker_with_fewer_judged_sessions_is_no_failure(self):
        self.assertEqual(self.update(46, again=3), [None, 'none', 'none'])


class SettleDailyBarsTest(StoredBarsTest):

    def ohlcv(self, ticker, day='20261218'):
        d = self.bar(ticker, day)
        return tuple(d[k] for k in ('open', 'high', 'low', 'close', 'volume'))

    def settle(self, frame, before='20261219', **kw):
        with patch('dataminer._market_data_shovel.yf_download', return_value=frame) as self.download:
            return self.shovel.settle_us_daily_bars(before=before, **kw)

    def test_range_and_volume_take_the_final_values_and_averages_stay(self):
        self.store('AME', '20261218', (232.57, 243.22, 238.19, 240.0, 2651889), sma20=230.0, wedge_status='none')
        result = self.settle(yahoo(AME={'20261218': (232.57, 243.22, 232.57, 240.0, 2651900)}))
        self.assertEqual(self.ohlcv('AME'), (232.57, 243.22, 232.57, 240.0, 2651900))
        self.assertEqual((self.bar('AME')['sma20'], self.bar('AME')['wedge_status']), (230.0, 'none'))
        self.assertEqual((result.corrected, result.reclosed, result.unresolved), (1, [], []))

    def test_changed_close_clears_averages_from_that_day_on(self):
        for day, close in (('20261216', 99.0), ('20261217', 100.0), ('20261218', 101.0)):
            self.store('AME', day, (100.0, 102.0, 98.0, close, 10),
                       datetime.strptime(day + '2230+0000', '%Y%m%d%H%M%z'), sma20=90.0, ema10=91.0)
        result = self.settle(yahoo(AME={'20261216': (100.0, 102.0, 98.0, 99.0, 10),
                                        '20261217': (100.0, 102.0, 98.0, 100.5, 10),
                                        '20261218': (100.0, 102.0, 98.0, 101.0, 10)}))
        self.assertEqual(result.reclosed, ['AME'])
        self.assertEqual([('sma20' in self.bar('AME', d), 'ema10' in self.bar('AME', d))
                          for d in ('20261216', '20261217', '20261218')], [(True, True), (False, False), (False, False)])

    def test_second_run_changes_nothing(self):
        final = yahoo(AME={'20261218': (232.57, 243.22, 232.57, 240.5, 2651900)})
        self.store('AME', '20261218', (232.57, 243.22, 238.19, 240.0, 2651889))
        self.settle(final)
        before = self.bar('AME')
        self.assertEqual(self.settle(final).corrected, 0)
        self.assertEqual(self.bar('AME'), before)

    def test_only_the_requested_sessions_before_today_are_fetched(self):
        for day in SESSIONS:
            self.store('AME', day, (1.0, 1.0, 1.0, 1.0, 1), datetime.strptime(day + '2230+0000', '%Y%m%d%H%M%z'))
        self.settle(yahoo(AME={d: (1.0, 2.0, 1.0, 1.0, 1) for d in SESSIONS}), before='20261218', sessions=2)
        self.assertEqual([self.bar('AME', d)['high'] for d in SESSIONS], [1.0, 2.0, 2.0, 1.0])
        self.assertEqual((self.download.call_args.kwargs['start'], self.download.call_args.kwargs['end']),
                         ('2026-12-16', '2026-12-18'))

    def test_a_long_repair_asks_the_calendar_far_enough_back(self):
        sessions = [d.strftime('%Y%m%d') for d in pd.bdate_range('2026-09-01', '2026-12-18')][::-1]
        self.calendar.us_trade_dates_since.side_effect = lambda start: [d for d in sessions if d > start]
        oldest = sessions[39]
        self.store('AME', oldest, (1.0, 1.0, 1.0, 1.0, 1), datetime.strptime(oldest + '2230+0000', '%Y%m%d%H%M%z'))
        self.assertEqual(self.settle(yahoo(AME={oldest: (1.0, 2.0, 1.0, 1.0, 1)}), sessions=40).corrected, 1)

    def test_bars_fetched_after_their_session_was_final_are_left_alone(self):
        next_morning = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
        self.store('LATE', '20261218', (1.0, 1.0, 1.0, 1.0, 1), next_morning)
        self.store('SPLIT', '20261218', (1.0, 1.0, 1.0, 1.0, 1), refreshed_at=next_morning)
        self.store('^HSI', '20261218', (1.0, 1.0, 1.0, 1.0, 1))
        result = self.settle(yahoo(LATE={'20261218': (1.0, 2.0, 1.0, 1.0, 1)}))
        self.download.assert_not_called()
        self.assertEqual(result.corrected, 0)

    def test_late_evening_in_new_york_still_counts_as_the_session_evening(self):
        self.store('AME', '20261218', (1.0, 1.0, 1.0, 1.0, 1), datetime(2026, 12, 19, 1, 44, tzinfo=timezone.utc))
        self.assertEqual(self.settle(yahoo(AME={'20261218': (1.0, 2.0, 1.0, 1.0, 1)})).corrected, 1)

    def test_share_class_and_index_symbols_are_mapped(self):
        self.store('BRK.B', '20261218', (1.0, 1.0, 1.0, 1.0, 1))
        self.store('^SPX', '20261218', (1.0, 1.0, 1.0, 1.0, 1))
        self.settle(yahoo(BRK_B={'20261218': (1.0, 2.0, 1.0, 1.0, 1)}, IDXSPX={'20261218': (1.0, 3.0, 1.0, 1.0, 1)}))
        self.assertEqual(sorted(self.download.call_args.args[0]), ['BRK-B', '^SPX'])
        self.assertEqual((self.bar('BRK.B')['high'], self.bar('^SPX')['high']), (2.0, 3.0))
        self.assertFalse(self.download.call_args.kwargs['auto_adjust'])

    def test_a_rescaled_close_is_not_written(self):
        self.store('NFLX', '20261218', (1100.0, 1110.0, 1090.0, 1102.9, 10))
        result = self.settle(yahoo(NFLX={'20261218': (110.0, 111.0, 109.0, 110.29, 100)}))
        self.assertEqual(self.ohlcv('NFLX'), (1100.0, 1110.0, 1090.0, 1102.9, 10))
        self.assertEqual((result.corrected, result.unresolved), (0, ['NFLX']))

    def test_a_bar_stored_without_prices_is_filled_in(self):
        # 13 tickers on 2026-09-03 were stored with empty OHLC
        self.store('ROKU', '20261218', (None, None, None, None, 2026722.0), sma20=float('nan'))
        self.store('BARE', '20261218', (1.0, 1.0, 1.0, 1.0, 1))
        self.db.ticker_daily_info.update_one({'ticker': 'BARE'}, {'$unset': {'close': ''}})
        final = (90.0, 92.0, 89.0, 91.0, 2026800)
        result = self.settle(yahoo(ROKU={'20261218': final}, BARE={'20261218': final}))
        self.assertEqual((self.ohlcv('ROKU'), self.ohlcv('BARE')), (final, final))
        self.assertEqual((result.corrected, result.reclosed, result.unresolved), (2, ['BARE', 'ROKU'], []))
        self.assertNotIn('sma20', self.bar('ROKU'))

    def test_missing_or_incomplete_yahoo_rows_leave_the_bar_for_the_next_run(self):
        nan = float('nan')
        for t in ('GONE', 'HALF', 'GOOD'):
            self.store(t, '20261218', (1.0, 1.0, 1.0, 1.0, 1))
        result = self.settle(yahoo(HALF={'20261218': (1.0, nan, 1.0, 1.0, 1)}, GOOD={'20261218': (1.0, 2.0, 1.0, 1.0, 1)}))
        self.assertEqual((result.corrected, result.unresolved), (1, ['GONE', 'HALF']))
        self.assertEqual(self.ohlcv('HALF'), (1.0, 1.0, 1.0, 1.0, 1))

    def test_zeros_from_yahoo_never_replace_real_values(self):
        # seen for BLFS and SLP on 2026-10-05 (open and volume 0) and LBRDK on 2026-08-19 (volume 0)
        good = (20.0, 21.0, 19.0, 20.5, 1000.0)
        for t in ('BLFS', 'LBRDK', 'CALM'):
            self.store(t, '20261218', good)
        self.store('^SPX', '20261218', (20.0, 21.0, 19.0, 20.5, 0.0))
        result = self.settle(yahoo(BLFS={'20261218': (0.0, 21.0, 19.0, 20.5, 0)},
                                   LBRDK={'20261218': (20.0, 21.5, 19.0, 20.5, 0)},
                                   CALM={'20261218': (20.0, 21.5, 19.0, 20.5, 1100)},
                                   IDXSPX={'20261218': (20.0, 21.5, 19.0, 20.5, 0)}))
        self.assertEqual((self.ohlcv('BLFS'), self.ohlcv('LBRDK')), (good, good))
        self.assertEqual((result.corrected, result.unresolved), (2, ['BLFS', 'LBRDK']))

    def test_stops_asking_when_yahoo_answers_nothing_for_a_whole_batch(self):
        for i in range(120):
            self.store(f'T{i:03}', '20261218', (1.0, 1.0, 1.0, 1.0, 1))
        with self.assertLogs('MarketDataShovel', 'ERROR'):
            result = self.settle(pd.DataFrame())
        self.assertEqual(self.download.call_count, 1)
        self.assertEqual(len(result.unresolved), 120)

    def test_one_failed_batch_does_not_lose_the_others(self):
        for i in range(60):
            self.store(f'T{i:03}', '20261218', (1.0, 1.0, 1.0, 1.0, 1))
        final = yahoo(**{f'T{i:03}': {'20261218': (1.0, 2.0, 1.0, 1.0, 1)} for i in range(50)})
        with patch('dataminer._market_data_shovel.yf_download', side_effect=[final, ConnectionError('reset')]):
            result = self.shovel.settle_us_daily_bars(before='20261219')
        self.assertEqual((result.corrected, len(result.unresolved)), (50, 10))

    def test_unavailable_calendar_is_an_error(self):
        self.calendar.us_trade_dates_since.side_effect = None
        self.calendar.us_trade_dates_since.return_value = None
        with self.assertRaises(RuntimeError):
            self.settle(pd.DataFrame())


if __name__ == '__main__':
    unittest.main()
