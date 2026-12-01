"""Intraday bars must follow the New York session in both EDT and EST."""
from datetime import datetime, time, timezone
from unittest import TestCase

import pandas as pd
import pytz
from detonator import IntradayTaskScheduler, resample_ohlcv
from detonator._run_utils import _convert_to_utc_time

NY = pytz.timezone('America/New_York')


def five_minute_session(day: str, close: str = '16:00', utc_index: bool = True) -> pd.DataFrame:
    """Regular-session 5m bars for one NY day; naive-UTC index like stored Bars."""
    local = pd.date_range(f'{day} 09:30', f'{day} {close}', freq='5min', inclusive='left',
                          tz='America/New_York')
    index = local.tz_convert('UTC').tz_localize(None) if utc_index else local
    return pd.DataFrame({'ticker': 'X', 'open': 1.0, 'high': 2.0, 'low': 0.5, 'close': 1.5,
                         'volume': 1.0}, index=index)


def ny_labels(frame: pd.DataFrame) -> list:
    index = frame.index if frame.index.tz else frame.index.tz_localize('UTC')
    return [t.strftime('%H:%M') for t in index.tz_convert('America/New_York')]


class ResampleSessionTest(TestCase):
    SIXTY_FIVE = ['09:30', '10:35', '11:40', '12:45', '13:50', '14:55']

    def test_65m_aligned_in_summer_and_winter(self):
        for day in ('2026-07-01', '2026-12-01'):  # EDT, EST
            with self.subTest(day=day):
                out = resample_ohlcv(five_minute_session(day), '65min')
                self.assertEqual(ny_labels(out), self.SIXTY_FIVE)
                self.assertEqual(out['volume'].tolist(), [13.0] * 6)

    def test_multi_day_across_dst_switch(self):
        bars = pd.concat([five_minute_session('2026-10-30'), five_minute_session('2026-11-02')])
        out = resample_ohlcv(bars, '65min')
        self.assertEqual(ny_labels(out), self.SIXTY_FIVE * 2)
        self.assertEqual(out['volume'].tolist(), [13.0] * 12)
        self.assertIsNone(out.index.tz)  # stays naive UTC like the input

    def test_half_day_truncates_last_bucket(self):
        out = resample_ohlcv(five_minute_session('2026-11-27', close='13:00'), '65min')
        self.assertEqual(ny_labels(out), ['09:30', '10:35', '11:40', '12:45'])
        self.assertEqual(out['volume'].tolist(), [13.0, 13.0, 13.0, 3.0])

    def test_30m_and_aggregation(self):
        out = resample_ohlcv(five_minute_session('2026-12-01'), '30min')
        self.assertEqual(len(out), 13)
        self.assertEqual(ny_labels(out)[0], '09:30')
        self.assertEqual(out.iloc[0][['open', 'high', 'low', 'close', 'volume']].tolist(),
                         [1.0, 2.0, 0.5, 1.5, 6.0])

    def test_tz_aware_index_is_preserved(self):
        out = resample_ohlcv(five_minute_session('2026-12-01', utc_index=False), '65min')
        self.assertEqual(str(out.index.tz), 'America/New_York')
        self.assertEqual(ny_labels(out), self.SIXTY_FIVE)


class SchedulerWindowTest(TestCase):
    def scheduler(self):
        return IntradayTaskScheduler(['30m', '65m'], func=lambda _: None,
                                     start_time=time(9, 30, tzinfo=NY), end_time=time(16, tzinfo=NY))

    def test_window_follows_dst_in_one_process(self):
        s = self.scheduler()  # one instance, as in a long-running service
        summer = s._session_window(datetime(2026, 7, 1, 15, tzinfo=timezone.utc))
        winter = s._session_window(datetime(2026, 12, 1, 15, tzinfo=timezone.utc))
        self.assertEqual([t.strftime('%H:%M') for t in summer], ['13:30', '20:00'])
        self.assertEqual([t.strftime('%H:%M') for t in winter], ['14:30', '21:00'])
        self.assertEqual(winter[0].date().isoformat(), '2026-12-01')

    def test_convert_to_utc_time_on_date(self):
        open_ = time(9, 30, tzinfo=NY)
        self.assertEqual(_convert_to_utc_time(open_, datetime(2026, 7, 1).date()), time(13, 30))
        self.assertEqual(_convert_to_utc_time(open_, datetime(2026, 12, 1).date()), time(14, 30))

    def test_rejects_naive_times(self):
        with self.assertRaises(ValueError):
            IntradayTaskScheduler(['30m'], func=lambda _: None, start_time=time(9, 30), end_time=time(16))
