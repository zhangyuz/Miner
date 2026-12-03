"""Momentum breakout: portfolio simulation with PRD §08 limits (spec §6.5). No database."""
import dataclasses
import math
from unittest import TestCase

import numpy as np
import pandas as pd
from dataminer.momentum import PortfolioLimits, Setup, Trade, regime_ok, run_portfolio

CAL = pd.bdate_range('2024-01-01', periods=120)
LIMITS = PortfolioLimits()
LOOSE = dataclasses.replace(LIMITS, max_name_notional=1.0, max_gross=1.0, max_heat=1.0, max_group_notional=1.0,
                            max_group_heat=1.0, stress_portfolio=1.0)


def index(rising=True):
    c = np.linspace(100, 200, len(CAL)) if rising else np.linspace(200, 100, len(CAL))
    return pd.DataFrame({'close': c}, index=CAL)


SPY, QQQ = index(), index()


def candidate(ticker, signal, emax=40.0, stop=38.75, cost_side=0.0, exit_at=None, exit_price=None,
              marks=None, score=80.0, atr14=0.5, adv20=1e9):
    """(Setup, Trade) signalled on CAL[signal], entered next session; held to exit_at (else open at end)."""
    entry = signal + 1
    last = exit_at if exit_at is not None else len(CAL) - 1
    mark_values = marks if marks is not None else [emax] * (last - entry + 1)
    trade = Trade(ticker=ticker, setup_id=f'sid-{ticker}-{signal}', signal_date=CAL[signal], entry_date=CAL[entry],
                  entry_price=emax, stop0=stop, shares_frac=1.0, cost_side=cost_side,
                  marks=pd.Series(mark_values, index=CAL[entry:last + 1], dtype=float))
    if exit_at is None:
        trade.exits, trade.open_at_end = [(CAL[last], mark_values[-1], 1.0, 'open_at_end')], True
    else:
        trade.exits = [(CAL[exit_at], exit_price, 1.0, 'stop')]
    setup = Setup(ticker=ticker, t=CAL[signal], b=20, p=CAL[signal - 20], q=CAL[signal - 40], h_p=emax, l_q=30.0,
                  impulse=0.4, pullback=0.1, contraction=0.5, pivot=emax - 0.3, close_t=emax - 1, adr20=0.05,
                  rs_max=0.99, score=score, setup_id=trade.setup_id, atr14=atr14, adv20=adv20)
    return setup, trade


def run(cands, sectors=None, limits=LIMITS, **kw):
    by_day = {}
    for s, t in cands:
        by_day.setdefault(s.t.date(), []).append((s, t))
    sectors = sectors if sectors is not None else {s.ticker: f'sec-{s.ticker}' for s, _ in cands}
    return run_portfolio(by_day, sectors, kw.pop('spy', SPY), kw.pop('qqq', QQQ), limits, **kw)


def buys(result):
    return result.fills[result.fills.side == 'buy'].set_index('ticker')['shares'].to_dict()


def skips(result):
    return result.skipped.set_index('ticker')['reason'].to_dict()


class TestSizing(TestCase):
    def test_sizing_takes_minimum_term(self):
        # PRD §08: E=100k, Emax=50.36, S=48.99, c=0.08 → d=1.45 → risk cap 172 (name cap 198)
        result = run([candidate('A', 60, emax=50.36, stop=48.99, cost_side=0.08 / (2 * 50.36))])
        self.assertEqual(buys(result), {'A': 172})

    def test_name_cap_binds_for_tight_stops(self):
        result = run([candidate('A', 60, emax=40.0, stop=39.90)])  # d=0.10 → risk 2500, name 250
        self.assertEqual(buys(result), {'A': 250})

    def test_adv_cap(self):
        result = run([candidate('A', 60, adv20=150_000)])  # 0.001 × ADV20 = 150
        self.assertEqual(buys(result), {'A': 150})

    def test_adv_too_small_is_skipped(self):
        self.assertEqual(skips(run([candidate('A', 60, adv20=900)])), {'A': 'adv'})

    def test_cash_limits_size(self):
        big = dataclasses.replace(LOOSE, risk_per_trade=0.05)  # risk cap 4000 shares × 40 > 100k cash
        self.assertEqual(buys(run([candidate('A', 60)], limits=big)), {'A': 2500})

    def test_cash_term_includes_entry_cost(self):
        big = dataclasses.replace(LOOSE, risk_per_trade=0.10)
        self.assertEqual(buys(run([candidate('A', 60, cost_side=0.01)], limits=big)), {'A': 2475})  # 100k / 40.40

    def test_cash_exhausted_is_skipped(self):
        big = dataclasses.replace(LOOSE, risk_per_trade=0.05)
        result = run([candidate('A', 60, score=90), candidate('B', 60, score=80)], limits=big)
        self.assertEqual(skips(result), {'B': 'cash'})

    def test_min_qty_when_one_share_is_too_risky(self):
        self.assertEqual(skips(run([candidate('A', 60, emax=400.0, stop=100.0)])), {'A': 'min_qty'})

    def test_entry_cost_reduces_cash(self):
        result = run([candidate('A', 60, cost_side=0.001, exit_at=70, exit_price=40.0)])
        q = buys(result)['A']
        self.assertAlmostEqual(result.equity.iloc[-1], 100_000 - q * 40 * 0.001 * 2)


class TestLimits(TestCase):
    def test_max_positions_and_heat(self):
        # each: Emax 40, S 38.75 → 200 shares, heat $250; 1.5% heat = 6 positions
        cands = [candidate(f'T{i}', 60, score=90 - i) for i in range(9)]
        self.assertEqual(skips(run(cands)), {'T6': 'heat', 'T7': 'heat', 'T8': 'heat'})
        self.assertEqual(skips(run(cands, limits=LOOSE)), {'T8': 'positions'})

    def test_group_limits_and_unknown_sector(self):
        cands = [candidate(f'T{i}', 60, score=90 - i) for i in range(4)] + [candidate('U', 60, score=10)]
        result = run(cands, sectors={f'T{i}': 'Tech' for i in range(4)})  # group heat 0.75% = 3 × $250
        self.assertEqual(skips(result), {'T3': 'group', 'U': 'group'})

    def test_group_notional(self):
        cands = [candidate(f'T{i}', 60, emax=40.0, stop=39.90, score=90 - i) for i in range(4)]  # 250 sh = $10k
        limits = dataclasses.replace(LIMITS, max_heat=1.0, max_group_heat=1.0)
        result = run(cands, sectors={f'T{i}': 'Tech' for i in range(4)}, limits=limits)
        self.assertEqual(buys(result), {'T0': 250, 'T1': 250, 'T2': 125})  # $25k group cap
        self.assertEqual(skips(result), {'T3': 'group'})

    def test_gross_limit(self):
        cands = [candidate(f'T{i}', 60, emax=40.0, stop=39.90, score=90 - i) for i in range(7)]  # $10k each
        limits = dataclasses.replace(LOOSE, max_name_notional=0.10, max_gross=0.60)
        self.assertEqual(skips(run(cands, limits=limits)), {'T6': 'gross'})
        partial = dataclasses.replace(limits, max_gross=0.65)
        self.assertEqual(buys(run(cands, limits=partial))['T6'], 125)  # $5k left / $40

    def test_stress_budget_binds(self):
        # 2·ATR/Emax = 0.5 → $20 stress per share; 6% budget = $6,000 → 200 then 100 shares
        cands = [candidate('A', 60, atr14=10.0, score=90), candidate('B', 60, atr14=10.0, score=80),
                 candidate('C', 60, atr14=10.0, score=70)]
        result = run(cands)
        self.assertEqual(buys(result), {'A': 200, 'B': 100})
        self.assertEqual(skips(result), {'C': 'stress'})

    def test_one_position_per_ticker(self):
        result = run([candidate('A', 60), candidate('A', 70)])
        self.assertEqual(skips(result), {'A': 'holding'})
        again = run([candidate('A', 60, exit_at=65, exit_price=40.0), candidate('A', 70)])
        self.assertEqual(len(again.fills[again.fills.side == 'buy']), 2)

    def test_candidates_ranked_by_score(self):
        cands = [candidate('LOW', 60, score=10), candidate('HIGH', 60, score=90)]
        result = run(cands, limits=dataclasses.replace(LIMITS, max_positions=1))
        self.assertEqual(buys(result), {'HIGH': 200})
        self.assertEqual(skips(result), {'LOW': 'positions'})


class TestMoreLimits(TestCase):
    def test_heat_counts_exit_cost(self):
        # cs=1%: d = 1.25 + 0.80 → 121 shares; heat/position = 121 × (1.25 + 0.40) = 199.65 → 8th gets 49
        cands = [candidate(f'T{i}', 60, cost_side=0.01, score=90 - i) for i in range(8)]
        self.assertEqual(buys(run(cands))['T7'], 49)

    def test_reduce_sells_floor_40pct_and_moves_stop_to_breakeven(self):
        a_setup, a_trade = candidate('A', 60, marks=[41.0] * 59)
        a_trade.exits, a_trade.open_at_end = [(CAL[65], 41.0, 0.4, 'reduce'), (CAL[70], 40.0, 0.6, 'stop')], False
        a_trade.marks = a_trade.marks.loc[:CAL[70]]
        limits = dataclasses.replace(LIMITS, max_heat=0.0028)  # $280 heat budget
        result = run([(a_setup, a_trade), candidate('B', 65)], limits=limits)
        sells = result.fills[result.fills.side == 'sell'][['shares', 'reason']].values.tolist()
        self.assertEqual(sells, [[80, 'reduce'], [120, 'stop']])
        self.assertEqual(buys(result)['B'], 128)  # A's heat after reduce: 120 × (41 − 40) = 120 → (280−120)/1.25

    def test_one_share_is_enough(self):
        self.assertEqual(buys(run([candidate('A', 60, adv20=1000)])), {'A': 1})

    def test_sizing_uses_prior_close_equity(self):
        limits = dataclasses.replace(LIMITS, max_heat=1.0, max_gross=1.0, stress_portfolio=1.0)  # A's open profit is heat
        result = run([candidate('A', 60, marks=[90.0] * 59), candidate('B', 61)], limits=limits)  # +$10k on day 61
        self.assertEqual(buys(result)['B'], 220)  # 0.25% × 110k / 1.25

    def test_daily_loss_from_the_second_session(self):
        crash = candidate('A', 0, marks=[39.6] * 119)  # entered session 1, −$1,000 at its close
        big = dataclasses.replace(LOOSE, risk_per_trade=0.05)
        result = run([crash, candidate('B', 1)], limits=big, use_regime=False)
        self.assertEqual(skips(result), {'B': 'daily_loss'})

    def test_stats_count_entries_and_final_equity(self):
        stats = run([candidate('A', 60, marks=[41.0] * 59), candidate('B', 60)]).stats
        self.assertEqual(stats['entries'], 2)
        self.assertAlmostEqual(stats['final_equity'], 100_000 + 200)


class TestEquityRules(TestCase):
    def setUp(self):
        self.big = dataclasses.replace(LOOSE, risk_per_trade=0.05)  # 2,500 shares × $40 = all cash

    def test_daily_loss_blocks_entries(self):
        marks = [40.0] * 5 + [39.5] * 54  # day 66 close: −$1,250 = −1.25%
        crash = candidate('A', 60, marks=marks)
        result = run([crash, candidate('B', 66), candidate('C', 67)], limits=self.big)
        self.assertEqual(skips(result)['B'], 'daily_loss')
        self.assertNotEqual(skips(result).get('C'), 'daily_loss')

    def test_drawdown_freeze_20_sessions(self):
        marks = [40.0] * 5 + [37.9] * 54  # −5.25% on day 66, then flat
        result = run([candidate('A', 60, marks=marks), candidate('B', 70), candidate('C', 85), candidate('D', 86)],
                     limits=self.big)
        reasons = skips(result)
        self.assertEqual(reasons['B'], 'frozen')
        self.assertEqual(reasons['C'], 'frozen')         # entry day 86 = 20th session after the day-66 close
        self.assertNotEqual(reasons.get('D'), 'frozen')  # entry day 87: freeze over
        self.assertEqual(result.stats['freezes'], 1)

    def test_equity_marks_open_positions(self):
        result = run([candidate('A', 60, marks=[41.0] * 59)])
        self.assertAlmostEqual(result.equity.iloc[-1], 100_000 + 200 * 1.0)
        self.assertAlmostEqual(result.equity.loc[CAL[60]], 100_000)


class TestRegime(TestCase):
    def test_regime_ok_rules(self):
        self.assertTrue(regime_ok(SPY, QQQ, CAL[60]))
        self.assertFalse(regime_ok(index(rising=False), QQQ, CAL[60]))
        self.assertFalse(regime_ok(SPY, index(rising=False), CAL[60]))
        self.assertFalse(regime_ok(SPY, QQQ, CAL[30]))  # SMA50 undefined

    def test_spy_sma20_must_not_fall(self):
        spy = SPY.copy()
        spy.iloc[36:41, 0] += 60  # a spike that leaves the SMA20 window between days 55 and 60
        self.assertGreater(spy['close'].iloc[60], spy['close'].rolling(50).mean().iloc[60])
        self.assertFalse(regime_ok(spy, QQQ, CAL[60]))

    def test_regime_filter_toggle(self):
        falling = index(rising=False)
        self.assertEqual(skips(run([candidate('A', 60)], spy=falling)), {'A': 'regime'})
        self.assertEqual(buys(run([candidate('A', 60)], spy=falling, use_regime=False)), {'A': 200})


class TestReport(TestCase):
    def test_not_modelled_listed(self):
        stats = run([candidate('A', 60)]).stats
        self.assertEqual(set(stats['not_modelled']), {'0.05x_minute_volume', 'settlement'})

    def test_fills_record_sells(self):
        result = run([candidate('A', 60, exit_at=65, exit_price=41.0)])
        sells = result.fills[result.fills.side == 'sell']
        self.assertEqual(sells[['date', 'ticker', 'shares', 'price', 'reason']].values.tolist(),
                         [[CAL[65], 'A', 200, 41.0, 'stop']])
        self.assertAlmostEqual(result.equity.iloc[-1], 100_000 + 200)
