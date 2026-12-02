"""Pullback rules, scanner and backtest on synthetic daily bars. No database."""
from datetime import date
from unittest import TestCase

import numpy as np
import pandas as pd
from dataminer.swing import (MAX_HOLD, Setup, ScanResult, add_indicators, evaluate,
                             rs_tier, scan, shown_setups, simulate_trade, to_payload,
                             trade_returns)


def bars_from_closes(closes, start='2024-01-02') -> pd.DataFrame:
    closes = np.asarray(closes, dtype=float)
    opens = np.r_[closes[0], closes[:-1]]
    idx = pd.bdate_range(start, periods=len(closes))
    return pd.DataFrame({'open': opens, 'high': np.maximum(opens, closes) * 1.002,
                         'low': np.minimum(opens, closes) * 0.998, 'close': closes,
                         'volume': 1e6}, index=idx)


def uptrend_then_dip(n_up=300, dips=3, after=()):
    closes = list(100 + 0.2 * np.arange(n_up))
    for _ in range(dips):
        closes.append(closes[-1] * 0.97)
    closes += list(after)
    return bars_from_closes(closes)


def random_walk(n=900, seed=1, drift=0.0004):
    rng = np.random.default_rng(seed)
    return bars_from_closes(100 * np.exp(np.cumsum(rng.normal(drift, 0.015, n))))


class RulesTest(TestCase):
    def test_rsi2_matches_reference(self):
        bars = add_indicators(random_walk())
        delta = bars['close'].diff()
        gain = delta.clip(lower=0).ewm(alpha=0.5, adjust=False).mean()
        loss = (-delta).clip(lower=0).ewm(alpha=0.5, adjust=False).mean()
        np.testing.assert_allclose(bars['rsi2'].iloc[5:], (100 - 100 / (1 + gain / loss)).iloc[5:])

    def test_setup_after_dip_in_uptrend(self):
        bars = add_indicators(uptrend_then_dip())
        self.assertTrue(bars['setup'].iat[-1])
        self.assertLess(bars['rsi2'].iat[-1], 10)
        self.assertGreater(bars['close'].iat[-1], bars['ema200'].iat[-1])

    def test_no_setup_without_history(self):
        bars = add_indicators(uptrend_then_dip(n_up=150))
        self.assertFalse(bars['setup'].any())

    def test_no_setup_below_ema200(self):
        closes = list(200 - 0.2 * np.arange(300)) + [140 * 0.97 ** k for k in range(1, 4)]
        self.assertFalse(add_indicators(bars_from_closes(closes))['setup'].iat[-1])


class TradeTest(TestCase):
    def test_exit_on_first_close_above_ema5(self):
        bars = add_indicators(uptrend_then_dip(after=[155, 156, 170]))
        i = len(bars) - 4
        trade = simulate_trade(bars, i)
        self.assertEqual(trade.entry, bars['open'].iat[i + 1])
        self.assertEqual(trade.reason, 'ema5')
        self.assertEqual(trade.exit_index, int(np.argmax(
            (bars['close'] > bars['ema5']).to_numpy()[i + 1:])) + i + 1)

    def test_time_exit(self):
        after = [150 * 0.99 ** k for k in range(1, MAX_HOLD + 3)]  # keeps falling
        bars = add_indicators(uptrend_then_dip(after=after))
        i = len(bars) - len(after) - 1
        trade = simulate_trade(bars, i)
        self.assertEqual((trade.reason, trade.exit_index), ('time', i + 1 + MAX_HOLD))

    def test_open_when_not_finished(self):
        bars = add_indicators(uptrend_then_dip(after=[150 * 0.99]))
        trade = simulate_trade(bars, len(bars) - 2)
        self.assertEqual((trade.reason, trade.exit_index), ('open', None))

    def test_fast_returns_match_simulation(self):
        bars = add_indicators(random_walk())
        for use_stop in (False, True):
            fast = trade_returns(bars, use_stop=use_stop, cost=0)
            for i in range(250, len(bars) - MAX_HOLD - 2, 7):
                t = simulate_trade(bars, i, use_stop=use_stop)
                self.assertAlmostEqual(fast[i], t.exit / t.entry - 1, places=12, msg=(i, use_stop))


class ScanTest(TestCase):
    def setUp(self):
        self.new = uptrend_then_dip()
        flat = bars_from_closes(100 + 0.05 * np.arange(len(self.new)))
        # signal 3 bars before the end, still falling: an open trade
        self.held = bars_from_closes(list(self.new['close'].iloc[:-3]) + [145, 143, 141] + [140, 139, 138])
        self.held = self.held.iloc[-len(self.new):].set_axis(self.new.index)
        # signal earlier, today's close jumps above EMA5: sell today
        sold = list(self.new['close'])[:-3] + [150, 147, 146, 160]
        self.sold = bars_from_closes(sold).iloc[-len(self.new):].set_axis(self.new.index)
        self.stocks = {'NEW': self.new, 'FLAT': flat, 'HELD': self.held, 'SOLD': self.sold,
                       'OLD': self.new.iloc[:-1]}

    def test_scan(self):
        result = scan(self.stocks, {'NEW': ('SPX',), 'HELD': ('SPX', 'NDX')},
                      indexes={'^SPX': self.new}, as_of=self.new.index[-1].date())
        self.assertIn('NEW', [s.ticker for s in result.setups])
        self.assertNotIn('FLAT', [s.ticker for s in result.setups])
        self.assertEqual(result.stale, ['OLD'])
        self.assertEqual(result.scanned, 5)
        self.assertAlmostEqual(result.stale_stock_share(), 0.2)
        gone = scan(self.stocks, {'NEW': ('SPX',), 'GONE': ('NDX',)}, as_of=self.new.index[-1].date())
        self.assertEqual((gone.stale, gone.scanned), (['GONE', 'OLD'], 6))  # member without any bars
        actions = {p.ticker: p.action for p in result.positions}
        self.assertEqual(actions.get('HELD'), 'hold')
        self.assertEqual(actions.get('SOLD'), 'sell_ema5')
        held = next(p for p in result.positions if p.ticker == 'HELD')
        self.assertEqual(held.indexes, ('SPX', 'NDX'))
        self.assertLess(held.pnl_pct, 0)
        self.assertEqual([s.ticker for s in result.index_setups], ['^SPX'])
        self.assertEqual(result.index_setups[0].indexes, ('SPY',))
        self.assertEqual(held.list_rank, 1)  # only setup on its day
        payload = to_payload(result, top_n=15)
        self.assertEqual(payload['as_of'], self.new.index[-1].date().isoformat())
        self.assertIn('HELD', payload['holding'])
        self.assertNotIn('SOLD', payload['holding'])

    def test_setups_sorted_by_relative_strength(self):
        strong = uptrend_then_dip()
        strong['close'] *= np.linspace(1, 1.6, len(strong))  # stronger 63-day trend
        strong[['open', 'high', 'low']] = strong[['open', 'high', 'low']].mul(np.linspace(1, 1.6, len(strong)), axis=0)
        result = scan({'NEW': self.new, 'STRONG': strong, 'FLAT': self.stocks['FLAT']}, {})
        self.assertEqual([s.ticker for s in result.setups], ['STRONG', 'NEW'])
        self.assertGreater(result.setups[0].rs_rank, result.setups[1].rs_rank)
        self.assertGreater(result.setups[0].tier, 0)


class EvaluateTest(TestCase):
    def test_tables(self):
        frames = {f'T{k}': random_walk(seed=k) for k in range(4)}
        table = evaluate(frames, periods=(('early', '2024-01-01', '2025-12-31'), ('late', '2026-01-01', '2100-01-01')))
        self.assertEqual(set(table.setup), {'baseline (close > EMA200)', 'pullback (RSI2 < 10)', 'pullback ★ (RS top 20%)', 'pullback ★★ (RS top 10%)'})
        base = table[(table.setup == 'baseline (close > EMA200)') & (table.period == 'all')].iloc[0]
        pull = table[(table.setup == 'pullback (RSI2 < 10)') & (table.period == 'all')].iloc[0]
        self.assertGreater(base.n, pull.n)
        self.assertGreater(pull.n, 0)
        early_late = table[(table.setup == 'pullback (RSI2 < 10)') & (table.period != 'all')].n.sum()
        self.assertEqual(early_late, pull.n)


def fake_setup(ticker, rank):
    return Setup(ticker=ticker, indexes=(), signal_date=date(2026, 12, 1), close=1, rsi2=5, ema5=1, ema200=1,
                 atr=1, stop=1, rs_rank=rank, tier=rs_tier(rank), holding=False)


class TierTest(TestCase):
    def test_rs_tier_bounds(self):
        self.assertEqual([rs_tier(x) for x in (None, float('nan'), 0.5, 0.8, 0.81, 0.9, 0.95)], [0, 0, 0, 0, 1, 1, 2])

    def test_shown_setups_keeps_every_starred_one(self):
        result = ScanResult(as_of=date(2026, 12, 1))
        result.setups = [fake_setup(f'T{k}', 0.99 - k * 0.01) for k in range(30)]  # 19 starred (rank > 0.8)
        self.assertEqual(len(shown_setups(result, 15)), 19)
        result.setups = [fake_setup(f'T{k}', 0.6 - k * 0.01) for k in range(30)]   # none starred
        self.assertEqual(len(shown_setups(result, 15)), 15)
