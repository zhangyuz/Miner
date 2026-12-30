from unittest import TestCase

import numpy as np
import pandas as pd
from dataminer.swing import KELL_STAGES, MAX_HOLD, add_indicators, simulate_trade
from research.swing._backtest import evaluate, evaluate_kell, trade_returns


def bars_from_closes(closes, start='2024-01-02') -> pd.DataFrame:
    closes = np.asarray(closes, dtype=float)
    opens = np.r_[closes[0], closes[:-1]]
    idx = pd.bdate_range(start, periods=len(closes))
    return pd.DataFrame({'open': opens, 'high': np.maximum(opens, closes) * 1.002,
                         'low': np.minimum(opens, closes) * 0.998, 'close': closes,
                         'volume': 1e6}, index=idx)


def random_walk(n=900, seed=1, drift=0.0004):
    rng = np.random.default_rng(seed)
    return bars_from_closes(100 * np.exp(np.cumsum(rng.normal(drift, 0.015, n))))


def ohlcv(closes, volumes=None, start='2023-01-02', spread=0.01):
    closes = np.asarray(closes, float)
    opens = np.r_[closes[0], closes[:-1]]
    vol = np.full(len(closes), 1e6) if volumes is None else np.asarray(volumes, float)
    return pd.DataFrame({'open': opens, 'high': np.maximum(opens, closes) * (1 + spread),
                         'low': np.minimum(opens, closes) * (1 - spread), 'close': closes, 'volume': vol},
                        index=pd.bdate_range(start, periods=len(closes)))


class TradeReturnsTest(TestCase):
    def test_fast_returns_match_simulation(self):
        bars = add_indicators(random_walk())
        for use_stop in (False, True):
            fast = trade_returns(bars, use_stop=use_stop, cost=0)
            for i in range(250, len(bars) - MAX_HOLD - 2, 7):
                t = simulate_trade(bars, i, use_stop=use_stop)
                self.assertAlmostEqual(fast[i], t.exit / t.entry - 1, places=12, msg=(i, use_stop))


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
