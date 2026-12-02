# Oliver Kell price-cycle stages (2026-12-01)

## Why

A review of the existing implementation found these problems:

- `WedgePop` (`_wedge_pop.py`) detects only a cross back above EMA10/20.
- It has a loose volume test: any volume spike within 22 days.
- It requires falling ATR on the pop day itself.
- It has no wedge detection: the `WedgeConfig` fields are unused.
- It has no trend context.

Stored `wedge_status` pops on S&P 500 names (2000–2026) did no better than random entries.
The averages were +0.07% vs 0.00% per trade, using a Kell-style exit (stop at the pop low,
trail on EMA10). Wedge drops lost money as shorts.

## Method

- **Stages as explicit daily rules.** Parameters were taken from Kell's descriptions, not
  fitted.
- **Execution model, shared by every setup and baseline**:
  - entry at the next open, 5 bp per side;
  - intraday stop;
  - after a close below the trail, sell at the next open;
  - time cap.
- **Baseline**: random uptrend days with a 1.25 ATR stop and the same exits.
- **Design period**: 2000–2014 (S&P 500 + NDX current members).
- **Hold-out period**: 2015–2026. Every variant was reported, not just the winners.
- **Third check**: 1,793 current Russell 2000 names outside the S&P 500 and NDX. This
  universe was never used for design, and the rules were frozen before it was run.

## Results

Lift is the average return per trade minus the baseline, with an EMA20 trail and a
30-session cap unless noted.

| Stage | Design lift | Hold-out lift | Russell 2000 lift (se) | Verdict |
|---|---|---|---|---|
| Wedge Pop: wedge + pop on ≥2× volume + uptrend | +0.61% | +0.50% | +0.31% (0.11) | **ship** |
| EMA Crossback | +0.15% | +0.17% | +0.36% (0.06) | **ship** |
| Wedge Pop with ATR contraction before the pop | +1.15% | −0.37% | — | rejected (overfit) |
| Base n Break | +0.10% | +0.10% | — | rejected (≈ baseline) |
| Exhaustion Extension as an exit (close ≥ 3 ATR over EMA10) | worse | worse | — | rejected |

- The pop-volume threshold behaves monotonically in both periods: lift rises from
  1.2× to 1.5× to 2×. This matches Kell's emphasis on pop volume.
- Wider trails (SMA50, 60 sessions) give larger lifts, but they hold for months.
  EMA20 over 30 sessions fits short-term swing trading and Kell's own 10/20 EMA
  management.
- The production backtest (`python -m dataminer.swing.backtest --kell`) on
  S&P 500 + NDX gives these returns per trade:
  - baseline +0.13%;
  - Wedge Pop +0.78% (by period: +0.71%, +1.14% and +0.50%, against a baseline of
    +0.04%, +0.20% and +0.17% for 2000–12, 2013–19 and 2020–now);
  - EMA Crossback +0.30%.
- About 30–35% of trades are winners: this is trend following, where the gains come
  from a few large trades.
- Caveats:
  - The universes are today's members, so they carry survivorship bias. The useful
    numbers are the lifts over the matched baseline.
  - Wedge Pop lift was positive in 18 of 27 years. EMA Crossback is weaker on large
    caps (14 of 27 years) but strong on small caps.
  - The production CLI on 1,892 Russell 2000 names (`--kell --indexes iwm`) returns
    these figures per trade:

    | | All | 2000–12 | 2013–19 | 2020–now |
    |---|---|---|---|---|
    | Baseline | +0.03% | −0.02% | +0.02% | +0.07% |
    | Wedge Pop | +0.30% | −0.08% | +0.72% | +0.43% |
    | EMA Crossback | +0.35% | +0.39% | +0.26% | +0.37% |

    For small caps, Wedge Pop shows no edge before 2013; its edge comes from 2013 onward.

## Implementation

- `DataMiner/dataminer/swing/_kell.py` holds the rules, trade simulation and live
  position tracking. The scanner, the backtest and the email all use it.
- `scan()` adds `kell_setups` and `kell_positions`.
- The daily swing email gains a Kell section:
  - setups, with stop, risk %, volume and RS;
  - exits due (closed below EMA20, time limit, stopped);
  - one line listing holdings and their R since entry.
- Kell tickers are published in `swing:pullback:latest` (`kell`) and show as `kell` in
  the Vegas "Swing list" column.
- The legacy `WedgePop` (`wedge_status`, used by StkGuru and the API) and the Gemini
  analysis are unchanged. Replacing them is a separate decision.
