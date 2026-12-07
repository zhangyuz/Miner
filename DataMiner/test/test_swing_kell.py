"""Kell Wedge Pop / EMA Crossback rules, trade simulation and scan output. No database."""
from datetime import date
from unittest import TestCase

import numpy as np
import pandas as pd
from dataminer.swing import (KELL_STAGES, evaluate_kell, kell_frame,
                             kell_trade_returns, scan, simulate_kell_trade)
from dataminer.swing._kell import (MAX_HOLD, kell_positions, kell_trade_exits, market_uptrend, one_at_a_time,
                                   rs_line_high)

NO_FILTERS = {'market_ok': None, 'rs_rank': None, 'market_close': None}


def ohlcv(closes, volumes=None, start='2023-01-02', spread=0.01):
    closes = np.asarray(closes, float)
    opens = np.r_[closes[0], closes[:-1]]
    vol = np.full(len(closes), 1e6) if volumes is None else np.asarray(volumes, float)
    return pd.DataFrame({'open': opens, 'high': np.maximum(opens, closes) * (1 + spread),
                         'low': np.minimum(opens, closes) * (1 - spread), 'close': closes, 'volume': vol},
                        index=pd.bdate_range(start, periods=len(closes)))


def wedge_pop_bars(pop_volume=3e6, trend=1):
    """Steady uptrend, a 6-bar drift down into the EMAs, then a strong close above them."""
    base = list(100 * np.exp(trend * 0.003 * np.arange(320)))
    top = base[-1]
    drift = [top * (1 - 0.012 * k) for k in range(1, 7)]
    closes = base + drift + [top * 1.01]
    vols = [1e6] * (len(closes) - 1) + [pop_volume]
    bars = ohlcv(closes, vols)
    bars.iloc[-1, bars.columns.get_loc('high')] = top * 1.012   # close near the high
    bars.iloc[-1, bars.columns.get_loc('low')] = drift[-1] * 0.995
    return bars


class WedgePopRuleTest(TestCase):
    def test_pop_detected_with_stop_at_low(self):
        frame = kell_frame(wedge_pop_bars(), **NO_FILTERS)
        self.assertTrue(frame['wedge_pop'].iat[-1])
        self.assertEqual(frame['stop'].iat[-1], frame['low'].iat[-1])
        self.assertEqual(int(frame['wedge_pop'].sum()), 1)

    def test_needs_double_volume(self):
        self.assertFalse(kell_frame(wedge_pop_bars(pop_volume=1.5e6), **NO_FILTERS)['wedge_pop'].iat[-1])

    def test_needs_uptrend(self):
        self.assertFalse(kell_frame(wedge_pop_bars(trend=-1), **NO_FILTERS)['wedge_pop'].any())

    def test_needs_history(self):
        self.assertFalse(kell_frame(wedge_pop_bars().iloc[-200:], **NO_FILTERS)['wedge_pop'].any())


def crossback_bars():
    closes = list(100 * np.exp(0.002 * np.arange(300)))
    closes += [closes[-1] * (1 + 0.02 * k) for k in range(1, 9)]
    closes += [closes[-1] * (1 - 0.015 * k) for k in range(1, 5)]
    return ohlcv(closes, spread=0.002)


class FilterTest(TestCase):
    def test_market_filter_blocks_both_stages(self):
        pop = wedge_pop_bars()
        self.assertFalse(kell_frame(pop, market_ok=pd.Series(False, index=pop.index), rs_rank=None, market_close=None)['wedge_pop'].any())
        self.assertTrue(kell_frame(pop, market_ok=pd.Series(True, index=pop.index), rs_rank=None, market_close=None)['wedge_pop'].iat[-1])
        cb = crossback_bars()
        self.assertFalse(kell_frame(cb, market_ok=pd.Series(False, index=cb.index), rs_rank=None, market_close=None)['ema_crossback'].any())

    def test_missing_market_dates_fail_the_filter(self):
        pop = wedge_pop_bars()
        partial = pd.Series(True, index=pop.index[:-1])  # no flag for the pop day
        self.assertFalse(kell_frame(pop, market_ok=partial, rs_rank=None, market_close=None)['wedge_pop'].iat[-1])

    def test_crossback_needs_top_20_percent_rs(self):
        cb = crossback_bars()
        strong = kell_frame(cb, market_ok=None, rs_rank=pd.Series(0.85, index=cb.index), market_close=None)
        weak = kell_frame(cb, market_ok=None, rs_rank=pd.Series(0.8, index=cb.index), market_close=None)
        self.assertTrue(strong['ema_crossback'].any())
        self.assertFalse(weak['ema_crossback'].any())

    def test_wedge_pop_needs_rs_line_high(self):
        pop = wedge_pop_bars()
        flat = pd.Series(100.0, index=pop.index)
        rising = pd.Series(np.r_[np.full(len(pop) - 60, 100.0), np.linspace(100, 130, 60)], index=pop.index)
        leader = kell_frame(pop, market_ok=None, rs_rank=None, market_close=flat)
        lagger = kell_frame(pop, market_ok=None, rs_rank=None, market_close=rising)
        self.assertTrue(leader['wedge_pop'].iat[-1] and leader['rs_line_high'].iat[-1])
        self.assertFalse(lagger['wedge_pop'].iat[-1])
        self.assertFalse(kell_frame(pop, market_ok=None, rs_rank=None,
                                    market_close=pd.Series(dtype=float))['wedge_pop'].any())  # no ^SPX: no pops

    def test_wedge_pop_does_not_need_rs(self):
        pop = wedge_pop_bars()
        self.assertTrue(kell_frame(pop, market_ok=None, rs_rank=pd.Series(0.1, index=pop.index), market_close=None)['wedge_pop'].iat[-1])

    def test_rs_line_high(self):
        idx = pd.bdate_range('2024-01-01', periods=80)
        market = pd.Series(100.0, index=idx)
        lagging = pd.Series(np.linspace(100, 90, 80), index=idx)
        leading = pd.Series(np.linspace(90, 100, 80), index=idx)
        self.assertFalse(rs_line_high(lagging, market).iat[-1])
        self.assertTrue(rs_line_high(leading, market).iat[-1])
        self.assertFalse(rs_line_high(leading, market).iloc[:49].any())   # needs a full window
        gappy = market.drop(idx[-1])                                     # missing market bar: forward-filled
        self.assertTrue(rs_line_high(leading, gappy).iat[-1])

    def test_market_uptrend(self):
        close = pd.Series(np.r_[np.linspace(100, 200, 250), np.linspace(200, 120, 60)],
                          index=pd.bdate_range('2020-01-01', periods=310))
        flags = market_uptrend(close)
        self.assertFalse(flags.iloc[:199].any())   # not enough history yet
        self.assertTrue(flags.iat[249])
        self.assertFalse(flags.iat[-1])


class CrossbackRuleTest(TestCase):
    def test_first_touch_of_ema10_after_advance(self):
        closes = list(100 * np.exp(0.002 * np.arange(300)))
        closes += [closes[-1] * (1 + 0.02 * k) for k in range(1, 9)]          # sharp advance (> 2 ATR over EMA10)
        closes += [closes[-1] * (1 - 0.015 * k) for k in range(1, 5)]         # pullback into EMA10
        bars = ohlcv(closes, spread=0.002)
        frame = kell_frame(bars, **NO_FILTERS)
        hits = np.flatnonzero(frame['ema_crossback'].to_numpy())
        self.assertGreater(len(hits), 0)
        i = hits[0]
        self.assertLessEqual(frame['low'].iat[i], frame['ema10'].iat[i])
        self.assertGreater(frame['close'].iat[i], frame['ema20'].iat[i])
        self.assertGreater(frame['low'].iat[i - 1], frame['ema10'].iat[i - 1])
        expected = min(frame['low'].iat[i], frame['ema20'].iat[i]) - 0.25 * frame['atr'].iat[i]
        self.assertAlmostEqual(frame['stop'].iat[i], expected)

    def test_second_touch_is_not_a_crossback(self):
        closes = list(100 * np.exp(0.002 * np.arange(300)))
        closes += [closes[-1] * (1 + 0.02 * k) for k in range(1, 9)]
        closes += [closes[-1] * (1 - 0.015 * k) for k in range(1, 5)]          # first touch on the last bar
        closes += [closes[-1] * 1.01, closes[-1] * 1.005]                       # lifts off, then touches again
        bars = ohlcv(closes, spread=0.002)
        bars.iloc[-2, bars.columns.get_loc('low')] = bars['close'].iat[-2] - 0.02   # yesterday stayed above EMA10
        f = kell_frame(bars, **NO_FILTERS)
        self.assertTrue(f['ema_crossback'].iat[-3])
        # yesterday above EMA10, today at it, close above EMA20, extension 3 bars back...
        self.assertGreater(f['low'].iat[-2], f['ema10'].iat[-2])
        self.assertLessEqual(f['low'].iat[-1], f['ema10'].iat[-1])
        self.assertGreater(f['close'].iat[-1], f['ema20'].iat[-1])
        # ...but EMA10 was already touched after that extension
        self.assertFalse(f['ema_crossback'].iat[-1])


def trade_frame(opens, lows, closes, ema20, stop=90.0, atr=4.0):
    n = len(closes)
    f = pd.DataFrame({'open': opens, 'low': lows, 'close': closes, 'ema20': ema20,
                      'stop': [stop] * n, 'atr': [atr] * n, 'wedge_pop': [True] + [False] * (n - 1),
                      'ema_crossback': [False] * n}, index=pd.bdate_range('2024-01-02', periods=n))
    return f


class TradeTest(TestCase):
    def test_stop_hit_intraday(self):
        f = trade_frame([100, 100, 99], [98, 95, 89], [100, 99, 92], [95, 95, 95])
        t = simulate_kell_trade(f, 0)
        self.assertEqual((t.reason, t.exit_index, t.exit), ('stop', 2, 90.0))

    def test_gap_through_stop_fills_at_open(self):
        f = trade_frame([100, 100, 85], [98, 95, 80], [100, 99, 84], [95, 95, 95])
        self.assertEqual(simulate_kell_trade(f, 0).exit, 85.0)

    def test_trail_sells_next_open_or_pending(self):
        f = trade_frame([100, 100, 101, 97], [98, 97, 96, 95], [100, 102, 94, 96], [95, 95, 95, 95])
        t = simulate_kell_trade(f, 0)
        self.assertEqual((t.reason, t.exit_index, t.exit), ('trail', 3, 97.0))
        pending = simulate_kell_trade(f.iloc[:3], 0)
        self.assertEqual((pending.reason, pending.exit_index, pending.exit), ('trail', 3, None))

    def test_skip_when_open_is_near_stop(self):
        f = trade_frame([100, 90.5, 95], [98, 90.2, 94], [100, 95, 96], [95, 95, 95])
        self.assertEqual(simulate_kell_trade(f, 0).reason, 'skipped')

    def test_time_exit_sells_next_open(self):
        n = MAX_HOLD + 3
        f = trade_frame([100] * (n - 1) + [104], [99] * n, [101] * n, [95] * n)
        f.iloc[MAX_HOLD + 1, f.columns.get_loc('open')] = 103
        t = simulate_kell_trade(f, 0)
        self.assertEqual((t.reason, t.exit_index, t.exit), ('time', MAX_HOLD + 1, 103))
        pending = simulate_kell_trade(f.iloc[:MAX_HOLD + 1], 0)
        self.assertEqual((pending.reason, pending.exit_index, pending.exit), ('time', MAX_HOLD + 1, None))

    def test_one_trade_per_ticker(self):
        signals = np.array([1, 1, 0, 1, 0, 1, 1, 0], bool)
        exits = np.array([3, 4, -1, 5, -1, -1, 7, -1])
        # 0 open until bar 3: 1 ignored; 3 open until 5; 5 skipped (no exit) does not block 6
        self.assertEqual(np.flatnonzero(one_at_a_time(signals, exits)).tolist(), [0, 3, 6])

    def test_vectorised_returns_match_simulation(self):
        rng = np.random.default_rng(4)
        bars = ohlcv(100 * np.exp(np.cumsum(rng.normal(0.0005, 0.02, 900))), rng.uniform(5e5, 3e6, 900))
        frame = kell_frame(bars, **NO_FILTERS)
        fast = kell_trade_returns(frame, cost=0)
        _, exits = kell_trade_exits(frame, cost=0)
        for i in range(260, len(frame) - 1, 7):
            t = simulate_kell_trade(frame, i)
            if t.reason == 'skipped' or t.exit is None:
                self.assertTrue(np.isnan(fast[i]), msg=i)
                self.assertEqual(exits[i], -1)
            else:
                self.assertAlmostEqual(fast[i], t.exit / t.entry - 1, places=12, msg=i)
                self.assertEqual(exits[i], t.exit_index)


class PositionsTest(TestCase):
    def test_actions(self):
        hold = trade_frame([100, 100, 101], [98, 97, 99], [100, 102, 103], [95, 95, 95])
        self.assertEqual([p.action for p in kell_positions('X', (), hold)], ['hold'])
        trail_today = trade_frame([100, 100, 101], [98, 97, 93], [100, 102, 94], [95, 95, 95])
        p, = kell_positions('X', (), trail_today)
        self.assertEqual(p.action, 'sell_trail')
        self.assertAlmostEqual(p.r_multiple, (94 - 100) / 10)
        stopped = trade_frame([100, 100, 95], [98, 97, 88], [100, 102, 91], [95, 95, 95])
        self.assertEqual([p.action for p in kell_positions('X', (), stopped)], ['stopped'])
        sold_earlier = trade_frame([100, 100, 101, 97, 98], [98, 97, 96, 95, 96], [100, 102, 94, 96, 97],
                                   [95] * 5)
        self.assertEqual(kell_positions('X', (), sold_earlier), [])
        n = MAX_HOLD + 1
        day_30 = trade_frame([100] * n, [99] * n, [101] * n, [95] * n)
        p, = kell_positions('X', (), day_30)
        self.assertEqual((p.action, p.sessions), ('sell_time', MAX_HOLD))   # sell at the next open
        sold_at_open = trade_frame([100] * (n + 1), [99] * (n + 1), [101] * (n + 1), [95] * (n + 1))
        self.assertEqual(kell_positions('X', (), sold_at_open), [])


class WatchStageTest(TestCase):
    def frame_at(self, start, pop=True, cross=False):
        f = trade_frame([100, 100, 101], [98, 97, 99], [100, 102, 103], [95, 95, 95])
        f.index = pd.bdate_range(start, periods=3)
        f['wedge_pop'], f['ema_crossback'] = [pop, False, False], [cross, False, False]
        return f

    def test_wedge_pop_after_cutover_is_watch_only(self):
        self.assertEqual(kell_positions('X', (), self.frame_at('2026-12-08')), [])

    def test_wedge_pop_before_cutover_still_managed(self):
        self.assertEqual([p.action for p in kell_positions('X', (), self.frame_at('2026-12-04'))], ['hold'])

    def test_watch_only_wedge_pop_does_not_hide_a_crossback(self):
        from dataminer.swing._kell import resolve_stages
        days = pd.DatetimeIndex(['2026-12-04', '2026-12-07'])
        both = np.array([True, True])
        cross, pop_stop = resolve_stages(days, both, both)
        self.assertEqual(cross.tolist(), [False, True])      # before the cutover the wedge pop wins, as before
        self.assertEqual(pop_stop.tolist(), [True, False])   # the tracked crossback keeps its own stop
        cross, pop_stop = resolve_stages(days, both, np.array([False, False]))
        self.assertEqual((cross.tolist(), pop_stop.tolist()), ([False, False], [True, True]))

    def test_payload_leaves_out_watch_only_setups(self):
        from dataminer.swing import to_payload
        from dataminer.swing._kell import KellSetup
        from dataminer.swing._scan import ScanResult
        mk = lambda t, stage: KellSetup(ticker=t, indexes=(), stage=stage, signal_date=date(2026, 12, 8), close=10,
                                        stop=9, risk_pct=10, ema20=9.5, rvol=2, rs_rank=0.9, holding=False)
        result = ScanResult(as_of=date(2026, 12, 8), kell_setups=[mk('W', 'wedge_pop'), mk('C', 'ema_crossback')])
        self.assertEqual(to_payload(result, 15)['kell'], ['C'])

    def test_crossback_on_the_same_bar_is_tracked(self):
        p, = kell_positions('X', (), self.frame_at('2026-12-08', pop=True, cross=True))
        self.assertEqual(p.stage, 'ema_crossback')


class ScanAndBacktestTest(TestCase):
    def test_scan_reports_today_and_payload(self):
        from dataminer.swing import to_payload
        bars = wedge_pop_bars()
        flat = ohlcv(np.linspace(100, 110, len(bars)))
        result = scan({'POP': bars, 'FLAT': flat}, {'POP': ('SPX',)}, indexes={'^SPX': bars})
        self.assertEqual(result.kell_market, 'up')
        stronger_market = bars.copy()
        stronger_market['close'] = bars['close'] * np.r_[np.ones(len(bars) - 60), np.linspace(1, 1.3, 60)]
        lagging = scan({'POP': bars}, {}, indexes={'^SPX': stronger_market})
        self.assertEqual(lagging.kell_setups, [])   # market outran the stock: RS line falling, no Wedge Pop
        flat_market = bars.copy()
        flat_market['close'] = np.r_[bars['close'].iloc[:-60].to_numpy(), np.full(60, bars['close'].iat[-61])]
        leader = scan({'POP': bars}, {}, indexes={'^SPX': flat_market})
        self.assertTrue(leader.kell_setups[0].rs_line_high)
        self.assertEqual([(s.ticker, s.stage, s.indexes) for s in result.kell_setups], [('POP', 'wedge_pop', ('SPX',))])
        setup = result.kell_setups[0]
        self.assertAlmostEqual(setup.risk_pct, 100 * (setup.close - setup.stop) / setup.close)
        self.assertEqual(to_payload(result, 15)['kell'], ['POP'])

    def test_no_kell_setups_without_current_market_data(self):
        bars = wedge_pop_bars()
        missing = scan({'POP': bars}, {})
        self.assertEqual((missing.kell_market, missing.kell_setups), ('unavailable', []))
        stale = scan({'POP': bars}, {}, indexes={'^SPX': bars.iloc[:-1]})
        self.assertEqual((stale.kell_market, stale.kell_setups), ('unavailable', []))
        falling = bars.copy()
        falling['close'] = np.linspace(200, 100, len(bars))
        down = scan({'POP': bars}, {}, indexes={'^SPX': falling})
        self.assertEqual((down.kell_market, down.kell_setups), ('down', []))

    def test_stale_market_keeps_open_trades(self):
        pop = wedge_pop_bars()
        last = pop.iloc[-1]
        nxt = pd.DataFrame({'open': last.close, 'high': last.close * 1.02, 'low': last.close * 0.995,
                            'close': last.close * 1.015, 'volume': 1e6},
                           index=[pop.index[-1] + pd.offsets.BDay()])
        held = pd.concat([pop, nxt])
        result = scan({'POP': held}, {}, indexes={'^SPX': pop})   # ^SPX missing today's bar
        self.assertEqual((result.kell_market, result.kell_setups), ('unavailable', []))
        self.assertEqual([(p.ticker, p.stage, p.action) for p in result.kell_positions],
                         [('POP', 'wedge_pop', 'hold')])

    def test_evaluate_kell_tables(self):
        rng = np.random.default_rng(9)
        frames = {f'T{k}': ohlcv(100 * np.exp(np.cumsum(rng.normal(0.0006, 0.02, 1200))), rng.uniform(5e5, 4e6, 1200))
                  for k in range(3)}
        table = evaluate_kell(frames, frames['T0']['close'],
                              periods=(('a', '2023-01-01', '2025-12-31'), ('b', '2026-01-01', '2100-01-01')))
        self.assertEqual(set(table.setup) - set(KELL_STAGES),
                         {'baseline (uptrend day, 1.25 ATR stop)', 'baseline, market filter on',
                          'wedge_pop without RS-line high (not emailed)'})
        base = table[(table.setup.str.startswith('baseline')) & (table.period == 'all')].n.iat[0]
        self.assertGreater(base, 0)
