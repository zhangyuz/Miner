import json
import re
from email import message_from_string
from unittest import TestCase
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
from minerservice import utils
from minerservice.services.vegas_tunnel_integration import VegasTunnelIntegration
from minerservice.utils.vegas_chart import (CHART_BARS, EMA_COLUMNS, SIGNAL_MARKERS, THEMES,
                                            build_chart_payload, render_charts_html,
                                            render_summary_html, summary_row)

SPANS = [10, 12, 20, 144, 169, 576, 676]


def make_bars(n: int, seed: int = 0) -> pd.DataFrame:
    """Synthetic 30m bars with EMAs computed over the FULL history, like VegasTunnel._prepare_data."""
    rng = np.random.default_rng(seed)
    close = 100 + np.cumsum(rng.normal(0, 1, n))
    open_ = close + rng.normal(0, 0.3, n)
    # Naive UTC index, as produced by MarketDataShovel.get_intraday_bars
    index = pd.date_range('2025-01-02 14:30', periods=n, freq='30min')
    df = pd.DataFrame({
        'open': open_,
        'high': np.maximum(open_, close) + 0.5,
        'low': np.minimum(open_, close) - 0.5,
        'close': close,
        'volume': rng.integers(1_000, 10_000, n).astype(float),
    }, index=index)
    for span in SPANS:
        df[f'ema{span}'] = df['close'].ewm(span=span, adjust=False, min_periods=1).mean()
    df['vegas_signal'] = 0
    df['wedge_signal'] = 0
    return df


class TestChartPayload(TestCase):
    def test_limits_to_last_256_bars(self):
        p = build_chart_payload(make_bars(3000), 'AAPL', '30m')
        self.assertEqual(len(p['candles']), CHART_BARS)
        self.assertEqual(len(p['labels']), CHART_BARS)
        for col in EMA_COLUMNS:
            self.assertEqual(len(p['emas'][col]), CHART_BARS)

    def test_short_history_shows_all_bars(self):
        p = build_chart_payload(make_bars(100), 'AAPL', '30m')
        self.assertEqual(len(p['candles']), 100)

    def test_emas_come_from_full_history(self):
        full = make_bars(3000)
        p = build_chart_payload(full, 'AAPL', '30m')
        tail = full.iloc[-CHART_BARS:]
        for col in EMA_COLUMNS:
            np.testing.assert_allclose(p['emas'][col], tail[col].to_numpy(), rtol=0, atol=1e-9)
        # Recomputing on the 256-bar window would give a different long EMA;
        # this guards against anyone "simplifying" to that.
        recomputed = tail['close'].ewm(span=676, adjust=False, min_periods=1).mean().to_numpy()
        self.assertGreater(np.max(np.abs(np.array(p['emas']['ema676']) - recomputed)), 0.5)

    def test_labels_are_new_york_time(self):
        p = build_chart_payload(make_bars(5), 'AAPL', '30m')
        self.assertEqual(p['labels'][0], '2025-01-02 09:30')  # 14:30 UTC in winter

    def test_markers_follow_signals(self):
        df = make_bars(300)
        df.iloc[-1, df.columns.get_loc('vegas_signal')] = 2
        df.iloc[-3, df.columns.get_loc('wedge_signal')] = -1
        df.iloc[-5, df.columns.get_loc('vegas_signal')] = 1  # not drawn, same as old PNG chart
        p = build_chart_payload(df, 'AAPL', '30m')
        self.assertEqual([(m['time'], m['shape']) for m in p['markers']],
                         [(CHART_BARS - 2, 'arrowDown'), (CHART_BARS, 'arrowUp')])
        self.assertEqual(p['markers'][1]['text'], 'Buy')
        self.assertEqual([m['kind'] for m in p['markers']], ['wedgeDown', 'buy'])

    def test_nan_becomes_null(self):
        df = make_bars(10)
        df.iloc[-1, df.columns.get_loc('volume')] = np.nan
        df.iloc[-2, df.columns.get_loc('close')] = np.nan
        p = build_chart_payload(df, 'AAPL', '30m')
        self.assertIsNone(p['volume'][-1])
        self.assertIsNone(p['candles'][-2])
        json.dumps(p, allow_nan=False)

    def test_missing_ema_column_raises(self):
        with self.assertRaises(ValueError):
            build_chart_payload(make_bars(10).drop(columns=['ema676']), 'AAPL', '30m')


class TestHtml(TestCase):
    def test_page_is_self_contained_and_script_safe(self):
        p = build_chart_payload(make_bars(50), '</script><b>', '30m')
        page = render_charts_html([p], 'Vegas test')
        self.assertIn('TradingView Lightweight Charts', page)  # library inlined
        self.assertNotIn('<script src=', page)
        self.assertEqual(len(re.findall(r'</script>', page, flags=re.I)), 5)  # only our own 5 tags
        self.assertIn('&lt;/script&gt;&lt;b&gt;', page)  # server-rendered ticker is escaped

    def test_static_fallback_without_javascript(self):
        # iOS Mail/Files preview does not run JS: everything must be in the HTML itself.
        df = make_bars(400)
        df.iloc[-1, df.columns.get_loc('vegas_signal')] = 2
        payloads = [build_chart_payload(df, 'AAPL', '30m'), build_chart_payload(make_bars(50, 1), 'MU', '65m')]
        page = render_charts_html(payloads, 'Vegas test')
        body = page[:page.index('<script')]        # what a no-JS viewer gets
        self.assertEqual(body.count('<svg class="static-chart"'), 2)
        self.assertEqual(body.count('<section id="c'), 2)
        self.assertIn('href="#c0">30m AAPL</a>', body)
        self.assertIn('href="#c1">65m MU</a>', body)
        self.assertEqual(body.count('class="s-up"') + body.count('class="s-down"'), 2 * (256 + 50))
        self.assertEqual(body.count('<polyline class="s-ema'), 2 * len(EMA_COLUMNS))
        self.assertIn('class="s-m-buy"', body)
        self.assertIn('class="nojs-hint"', body)
        self.assertIn('.js .nojs-hint', page)

    def test_attribution_moved_to_footer(self):
        page = render_charts_html([build_chart_payload(make_bars(20), 'AAPL', '30m')], 'Vegas test')
        self.assertIn('attributionLogo: false', page)
        # License requires the NOTICE text and a link to tradingview.com on the page.
        footer = page[page.index('<footer>'):page.index('</footer>')]
        self.assertIn('TradingView Lightweight Charts™ Copyright (c) 2024 TradingView, Inc.', footer)
        self.assertIn('href="https://www.tradingview.com/"', footer)

    def test_both_themes_define_every_color(self):
        light, dark = THEMES['light'], THEMES['dark']
        self.assertEqual(set(light), set(dark))
        self.assertEqual(set(light['ema']), set(EMA_COLUMNS))
        self.assertEqual(set(dark['ema']), set(EMA_COLUMNS))
        kinds = {m['kind'] for m in SIGNAL_MARKERS.values()}
        self.assertEqual(set(light['marker']), kinds)
        self.assertEqual(set(dark['marker']), kinds)
        page = render_charts_html([build_chart_payload(make_bars(20), 'AAPL', '30m')], 'Vegas test')
        self.assertIn('prefers-color-scheme: dark', page)
        self.assertIn('max-width: 640px', page)

    def test_summary_table(self):
        df = make_bars(300)
        df.iloc[-1, df.columns.get_loc('vegas_signal')] = -2
        row = summary_row(df, 'MSFT', '65m')
        self.assertEqual(row['signal'], 'Sell')
        body = render_summary_html([row], 'vegas-x.html')
        self.assertIn('MSFT', body)
        self.assertIn('vegas-x.html', body)
        self.assertNotIn('<img', body)

    def test_summary_row_tolerates_nan_signal(self):
        df = make_bars(300)
        df['wedge_signal'] = df['wedge_signal'].astype(float)
        df.iloc[-2, df.columns.get_loc('wedge_signal')] = np.nan
        self.assertEqual(summary_row(df, 'MSFT', '65m')['prev_signal'], '-')


class MemoryAlertStore:
    def __init__(self, fail: bool = False):
        self.seen, self.fail = set(), fail

    def claim(self, key: str) -> bool:
        if self.fail:
            raise ConnectionError('redis down')
        if key in self.seen:
            return False
        self.seen.add(key)
        return True


class TestCallbackAndEmail(TestCase):
    def _integration(self, store=None):
        with patch('minerservice.services.vegas_tunnel_integration.VegasTunnel'), \
                patch('minerservice.services.vegas_tunnel_integration.IntradayTaskScheduler'), \
                patch('minerservice.services.vegas_tunnel_integration.TradeCalendarShovel'):
            return VegasTunnelIntegration(alert_store=store or MemoryAlertStore(), swing_list=dict)

    def test_same_signal_is_emailed_once(self):
        integration = self._integration()
        bars = make_bars(400)
        bars.iloc[-1, bars.columns.get_loc('vegas_signal')] = 2
        with patch('minerservice.services.vegas_tunnel_integration.send_email') as send:
            integration._default_callback({'30m': {'AAPL': bars}})
            # Next run: one more closed bar, the signal bar is now second to last.
            later = pd.concat([bars, make_bars(401).iloc[[-1]].set_axis(
                [bars.index[-1] + pd.Timedelta(minutes=30)])])
            integration._default_callback({'30m': {'AAPL': later}})
        send.assert_called_once()

    def test_signal_on_late_bar_still_sent(self):
        # A bar that was incomplete on the last run shows up as second to last now.
        bars = make_bars(400)
        bars.iloc[-2, bars.columns.get_loc('wedge_signal')] = 1
        with patch('minerservice.services.vegas_tunnel_integration.send_email') as send:
            self._integration()._default_callback({'30m': {'AAPL': bars}})
        send.assert_called_once()

    def test_store_down_falls_back_to_newest_bar(self):
        integration = self._integration(MemoryAlertStore(fail=True))
        older = make_bars(400)
        older.iloc[-2, older.columns.get_loc('vegas_signal')] = 2
        newest = make_bars(400)
        newest.iloc[-1, newest.columns.get_loc('vegas_signal')] = -2
        with patch('minerservice.services.vegas_tunnel_integration.send_email') as send:
            integration._default_callback({'30m': {'AAPL': older, 'MSFT': newest}})
        self.assertEqual(send.call_args.args[0], {'30m': ['MSFT']})

    def test_callback_sends_html_attachment_and_skips_bad_ticker(self):
        good = make_bars(400)
        good.iloc[-1, good.columns.get_loc('vegas_signal')] = 2
        quiet = make_bars(400)
        bad = make_bars(400).drop(columns=['ema144'])
        bad.iloc[-1, bad.columns.get_loc('vegas_signal')] = 2
        with patch('minerservice.services.vegas_tunnel_integration.send_email') as send:
            self._integration()._default_callback({'30m': {'AAPL': good, 'NVDA': quiet, 'BAD': bad}})
        send.assert_called_once()
        message = send.call_args.args[0]
        self.assertEqual(message, {'30m': ['AAPL']})
        (name, content), = send.call_args.kwargs['attachments']
        self.assertTrue(name.endswith('.html'))
        self.assertIn('"AAPL"', content)
        self.assertIn('AAPL', send.call_args.kwargs['html_body'])

    def test_swing_list_column(self):
        bars = make_bars(400)
        bars.iloc[-1, bars.columns.get_loc('vegas_signal')] = 2
        with patch('minerservice.services.vegas_tunnel_integration.VegasTunnel'), \
                patch('minerservice.services.vegas_tunnel_integration.IntradayTaskScheduler'), \
                patch('minerservice.services.vegas_tunnel_integration.TradeCalendarShovel'):
            integration = VegasTunnelIntegration(alert_store=MemoryAlertStore(),
                                                 swing_list=lambda: {'BRK.B': 'setup'})
        with patch('minerservice.services.vegas_tunnel_integration.send_email') as send:
            integration._default_callback({'30m': {'BRK-B': bars, 'AAPL': bars.copy()}})
        body = send.call_args.kwargs['html_body']
        self.assertIn('Swing list', body)
        self.assertIn('>setup<', body)

    def test_no_swing_column_without_list(self):
        rows = [summary_row(make_bars(300), 'AAPL', '30m')]
        self.assertNotIn('Swing list', render_summary_html(rows, None))

    def test_callback_without_signals_sends_nothing(self):
        with patch('minerservice.services.vegas_tunnel_integration.send_email') as send:
            self._integration()._default_callback({'30m': {'AAPL': make_bars(400)}})
        send.assert_not_called()

    def test_email_has_html_attachment_and_no_images(self):
        smtp = MagicMock()
        with patch.object(utils, 'app_password', 'pw'), patch.object(utils, 'mail_sender', 'a@example.com'), \
                patch.object(utils, 'mail_receivers', ['b@example.com']), \
                patch('minerservice.utils.smtplib.SMTP_SSL') as ssl_cls:
            ssl_cls.return_value.__enter__.return_value = smtp
            utils.send_email({'30m': ['AAPL']}, html_body='<p>hi</p>',
                             attachments=[('vegas.html', '<html>chart</html>')])
        raw = smtp.sendmail.call_args.args[2]
        parsed = message_from_string(raw)
        types = [part.get_content_type() for part in parsed.walk()]
        self.assertNotIn('image/png', types)
        self.assertIn('text/html', types)
        names = [part.get_filename() for part in parsed.walk() if part.get_filename()]
        self.assertEqual(names, ['vegas.html'])



class TestScheduledRun(TestCase):
    def _integration(self):
        with patch('minerservice.services.vegas_tunnel_integration.VegasTunnel'), \
                patch('minerservice.services.vegas_tunnel_integration.IntradayTaskScheduler'), \
                patch('minerservice.services.vegas_tunnel_integration.TradeCalendarShovel'):
            integration = VegasTunnelIntegration(callback=MagicMock(), alert_store=MemoryAlertStore(), swing_list=dict)
        integration.trade_calendar = MagicMock()
        return integration

    def test_waits_then_reads_closed_bars_only(self):
        integration = self._integration()
        integration.trade_calendar.is_mkt_open.return_value = True
        with patch('minerservice.services.vegas_tunnel_integration.MarketDataShovel') as mds, \
                patch('minerservice.services.vegas_tunnel_integration.time_module.sleep') as sleep:
            mds.get_instance.return_value.get_latest_index_tickers.return_value.tickers = ['AAPL', 'BRK.B']
            integration._interval_callback(['30m'])
        sleep.assert_called_once_with(VegasTunnelIntegration.SETTLE_SECONDS)
        integration.vegas.update_signals.assert_called_once_with(
            tickers=['AAPL', 'BRK-B'], intervals=['30m'], live=True, closed_only=True)
        integration.callback.assert_called_once()
        # Market state is checked just before the boundary, so the 16:00 run still happens.
        checked = integration.trade_calendar.is_mkt_open.call_args.args[0]
        self.assertLess(checked, pd.Timestamp.now(tz='UTC') - pd.Timedelta(seconds=50))

    def test_skips_when_market_was_closed(self):
        integration = self._integration()
        integration.trade_calendar.is_mkt_open.return_value = False
        with patch('minerservice.services.vegas_tunnel_integration.time_module.sleep') as sleep:
            integration._interval_callback(['30m'])
        sleep.assert_not_called()
        integration.vegas.update_signals.assert_not_called()
