import json
from datetime import date, datetime, timezone
from unittest import TestCase
from unittest.mock import MagicMock

from dataminer.swing import KellPosition, KellSetup, Position, ScanResult, Setup, rs_tier
from minerservice.services import swing_pullback as sp
from minerservice.utils.swing_email import render_swing_html


class FakeRedis:
    def __init__(self):
        self.data = {}

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.data:
            return None
        self.data[key] = value
        return True

    def get(self, key):
        return self.data.get(key)

    def delete(self, key):
        self.data.pop(key, None)


def setup(ticker, rank, holding=False, indexes=('SPX',)):
    return Setup(ticker=ticker, indexes=indexes, signal_date=date(2026, 11, 30), close=100.0, rsi2=4.2,
                 ema5=103.0, ema200=90.0, atr=2.0, stop=94.0, rs_rank=rank,
                 tier=rs_tier(rank), holding=holding)


def position(ticker, action, list_rank=1, tier=0):
    return Position(ticker=ticker, indexes=('NDX',), signal_date=date(2026, 11, 25), entry_date=date(2026, 11, 26),
                    entry=50.0, sessions=4, last_close=51.0, pnl_pct=2.0, ema5=50.5, stop=44.0,
                    action=action, stop_breached=False, list_rank=list_rank, tier=tier)


def result():
    r = ScanResult(as_of=date(2026, 11, 30))
    r.setups = [setup(f'T{k}', 1 - k / 20) for k in range(17)] + [setup('<X>', None)]
    r.positions = [position('HOLDME', 'hold'), position('SELLME', 'sell_ema5'), position('DEEP', 'hold', 40),
                   position('STAR', 'hold', 30, tier=1)]
    r.index_setups = [setup('^SPX', None, indexes=('SPY',))]
    r.kell_setups = [KellSetup(ticker='POPX', indexes=('SPX',), stage='wedge_pop', signal_date=date(2026, 11, 30),
                               close=50.0, stop=47.5, risk_pct=5.0, ema20=48.0, rvol=2.4, rs_rank=0.95, holding=False,
                               rs_line_high=True)]
    r.kell_positions = [KellPosition(ticker='TRAIL', indexes=(), stage='ema_crossback', signal_date=date(2026, 11, 20),
                                     entry_date=date(2026, 11, 21), entry=100.0, stop=95.0, sessions=6,
                                     last_close=97.0, pnl_pct=-3.0, r_multiple=-0.6, ema20=98.0, action='sell_trail'),
                        KellPosition(ticker='RIDE', indexes=(), stage='wedge_pop', signal_date=date(2026, 11, 10),
                                     entry_date=date(2026, 11, 11), entry=20.0, stop=19.0, sessions=14,
                                     last_close=23.0, pnl_pct=15.0, r_multiple=3.0, ema20=21.5, action='hold')]
    r.kell_market = 'up'
    r.stale = ['OLD']
    r.scanned = 500
    return r


# 2026-11-30 is a Monday session; 21:30 UTC is 16:30 ET.
AFTER_CLOSE = datetime(2026, 11, 30, 21, 30, tzinfo=timezone.utc)


class SessionTest(TestCase):
    def test_after_close_on_session(self):
        self.assertEqual(sp.session_to_scan(AFTER_CLOSE), date(2026, 11, 30))

    def test_before_close_uses_previous_session(self):
        self.assertEqual(sp.session_to_scan(datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc)), date(2026, 11, 27))

    def test_late_run_after_midnight_et(self):
        # Daily sync slipped past midnight ET: still the session that just closed.
        self.assertEqual(sp.session_to_scan(datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)), date(2026, 11, 30))

    def test_holiday_and_weekend(self):
        self.assertEqual(sp.session_to_scan(datetime(2026, 11, 26, 22, 0, tzinfo=timezone.utc)), date(2026, 11, 25))
        self.assertEqual(sp.session_to_scan(datetime(2026, 11, 28, 22, 0, tzinfo=timezone.utc)), date(2026, 11, 27))


class RunDailyTest(TestCase):
    def test_emails_once_and_publishes(self):
        redis, mailer = FakeRedis(), MagicMock()
        out = sp.run_daily(AFTER_CLOSE, scanner=lambda d: result(), redis_client=redis, mailer=mailer)
        self.assertTrue(out['emailed'])
        mailer.assert_called_once()
        self.assertIn('18 pullbacks, 1 Kell setups, 2 exits', mailer.call_args.kwargs['subject'])
        self.assertEqual(json.loads(redis.get(sp.LATEST_KEY))['kell'], ['POPX', 'RIDE'])  # setups + holds
        latest = json.loads(redis.get(sp.LATEST_KEY))
        self.assertEqual(len(latest['setups']), sp.TOP_N)
        self.assertEqual(latest['holding'], ['HOLDME', 'STAR'])  # DEEP: neither starred nor top N
        again = sp.run_daily(AFTER_CLOSE, scanner=lambda d: result(), redis_client=redis, mailer=mailer)
        self.assertEqual(again['skipped'], 'already sent')
        mailer.assert_called_once()

    def test_failed_send_is_not_marked_sent_and_retried(self):
        redis = FakeRedis()
        failing = MagicMock(return_value=False)
        out = sp.run_daily(AFTER_CLOSE, scanner=lambda d: result(), redis_client=redis, mailer=failing)
        self.assertEqual((out['emailed'], out['error']), (False, 'send failed'))
        self.assertIsNone(redis.get(sp.SENT_KEY + '2026-11-30'))
        working = MagicMock(return_value=True)
        again = sp.run_daily(AFTER_CLOSE, scanner=lambda d: result(), redis_client=redis, mailer=working)
        self.assertTrue(again['emailed'])
        working.assert_called_once()

    def test_holiday_run_after_sent_session_does_nothing(self):
        redis, scanner, mailer = FakeRedis(), MagicMock(), MagicMock()
        redis.set(sp.SENT_KEY + '2026-11-25', '1')
        out = sp.run_daily(datetime(2026, 11, 26, 22, 0, tzinfo=timezone.utc), scanner=scanner,
                           redis_client=redis, mailer=mailer)  # Thanksgiving
        self.assertEqual(out['skipped'], 'already sent')
        scanner.assert_not_called()
        mailer.assert_not_called()

    def test_incomplete_sync_not_sent_and_retried(self):
        redis, mailer = FakeRedis(), MagicMock()
        stale = result()
        stale.stale = [f'S{k}' for k in range(150)]  # 30% of 500 without today's bar
        out = sp.run_daily(AFTER_CLOSE, scanner=lambda d: stale, redis_client=redis, mailer=mailer)
        self.assertEqual(out['skipped'], 'stale data')
        mailer.assert_not_called()
        self.assertIsNone(redis.get(sp.SENT_KEY + '2026-11-30'))
        sp.run_daily(AFTER_CLOSE, scanner=lambda d: result(), redis_client=redis, mailer=mailer)
        mailer.assert_called_once()

    def test_load_latest(self):
        redis = FakeRedis()
        today = date.today().isoformat()
        redis.set(sp.LATEST_KEY, json.dumps({'as_of': today, 'setups': ['A'], 'holding': ['A', 'B'], 'kell': ['B', 'C']}))
        self.assertEqual(sp.load_latest(redis), {'A': 'setup', 'B': 'holding', 'C': 'kell'})
        redis.set(sp.LATEST_KEY, json.dumps({'as_of': '2020-01-01', 'setups': ['A'], 'holding': []}))
        self.assertEqual(sp.load_latest(redis), {})
        broken = MagicMock()
        broken.get.side_effect = ConnectionError('down')
        self.assertEqual(sp.load_latest(broken), {})


class EmailTest(TestCase):
    def test_html(self):
        r = result()
        from dataminer.swing import tracked_positions
        body = render_swing_html(r, tracked_positions(r, sp.TOP_N), sp.TOP_N)
        self.assertIn('>T0 ★★<', body)      # rank 1.0
        self.assertIn('>T2 ★<', body)       # rank 0.9: top 20%, not top 10%
        self.assertIn('>T4<', body)         # rank 0.8: no star
        self.assertIn('★★ 2, ★ 2', body)
        self.assertIn('>STAR ★<', body)     # tracked although outside its day's top N
        self.assertIn('Also: T15, T16, &lt;X&gt;', body)  # beyond top N, escaped
        self.assertNotIn('<X>', body)
        self.assertIn('SELL – closed above EMA5', body)
        self.assertNotIn('DEEP', body)
        self.assertIn('^SPX', body)
        self.assertIn('SPY', body)
        self.assertIn('OLD', body)
        self.assertIn('SELL at next open – closed below EMA20', body)
        self.assertIn('-0.60R', body)
        self.assertIn('>Wedge Pop ▲<', body)      # signalled before the watch-only cutover: still tradable
        self.assertIn('Holding (1, R since entry): RIDE +3.0R', body)
        self.assertIn('Kell setups active', body)

    def test_wedge_pop_listed_as_watch_only(self):
        import dataclasses
        from dataminer.swing import tracked_positions
        r = result()
        r.kell_setups = [dataclasses.replace(s, signal_date=date(2026, 12, 8)) for s in r.kell_setups]
        body = render_swing_html(r, tracked_positions(r, sp.TOP_N), sp.TOP_N)
        self.assertIn('Watch only', body)
        self.assertIn('POPX', body.split('Watch only')[1])
        self.assertNotIn('>Wedge Pop ▲<', body.split('Watch only')[0])     # not among tradable setups

    def test_kell_paused_below_200_day_average(self):
        from dataminer.swing import tracked_positions
        r = result()
        r.kell_market, r.kell_setups = 'down', []
        body = render_swing_html(r, tracked_positions(r, sp.TOP_N), sp.TOP_N)
        self.assertIn('below its 200-day average: no new Kell setups', body)
        self.assertNotIn('No Kell setup today', body)
        self.assertIn('SELL at next open – closed below EMA20', body)   # open trades still managed


class TaskTest(TestCase):
    def test_task_never_raises(self):
        from unittest.mock import patch
        from minerservice import tasks
        with patch('minerservice.services.swing_pullback.run_daily', side_effect=RuntimeError('boom')), \
                patch('minerservice.services.swing_pullback.session_to_scan', return_value=date(2026, 11, 30)), \
                patch.object(tasks.swing_pullback_retry_task, 'apply_async') as retry:
            self.assertEqual(tasks.swing_pullback_scan_task.run(),
                             {'as_of': '2026-11-30', 'error': "RuntimeError('boom')"})
        retry.assert_called_once_with(('2026-11-30', 1), countdown=tasks.SWING_RETRY_SECONDS)

    def test_retry_until_sent_then_fail_loudly(self):
        from unittest.mock import patch
        from minerservice import tasks
        stale = {'as_of': '2026-11-30', 'skipped': 'stale data'}
        with patch('minerservice.services.swing_pullback.run_daily', return_value=stale) as run, \
                patch.object(tasks.swing_pullback_retry_task, 'apply_async') as retry:
            self.assertEqual(tasks.swing_pullback_retry_task.run('2026-11-30', 1), stale)
            self.assertEqual(run.call_args.kwargs['as_of'], date(2026, 11, 30))
            retry.assert_called_once_with(('2026-11-30', 2), countdown=tasks.SWING_RETRY_SECONDS)
            with self.assertRaises(RuntimeError):
                tasks.swing_pullback_retry_task.run('2026-11-30', tasks.SWING_RETRIES)
        sent = {'as_of': '2026-11-30', 'emailed': True}
        with patch('minerservice.services.swing_pullback.run_daily', return_value=sent), \
                patch.object(tasks.swing_pullback_retry_task, 'apply_async') as retry:
            self.assertEqual(tasks.swing_pullback_scan_task.run(), sent)
            retry.assert_not_called()
        self.assertFalse(sp.needs_retry({'as_of': 'x', 'skipped': 'already sent'}))
        self.assertTrue(sp.needs_retry({'as_of': 'x', 'emailed': False, 'error': 'send failed'}))
