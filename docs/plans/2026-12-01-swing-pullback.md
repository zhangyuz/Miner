# Daily swing pullback scan (2026-12-01)

Purpose: short-term swing trading signals. The intraday Vegas and wedge triggers did
no better than random entry, with or without extra indicators; see
[vegas-signal-quality](2026-12-01-vegas-signal-quality.md). This scan replaces them as
the primary swing signal.

## Rule (`DataMiner/dataminer/swing/_rules.py`)

- **Setup** on a completed daily bar: close above EMA200, RSI(2) below 10, and at least
  200 bars of history.
- **Entry**: the next session's open.
- **Exit**: the first close above EMA5 from the entry session on, or the close
  10 sessions after the entry session.
- **Optional stop**: 3×ATR(14) below the entry.
- **Ranking**: 63-session return minus the equal-weight universe return, as a percentile
  (RS). Tiers: ★★ top 10%, ★ top 20%.

## Evidence

All results use next-open entry and a cost of 5 bp per side.

| Universe | Setup | n | Win% | Avg % per trade |
|---|---|---|---|---|
| S&P 500 + NDX (518 current names) | baseline: any day above EMA200, same exit | 2.0M | 59.3 | +0.08 |
| | pullback | 166k | 69.2 | +0.41 |
| | pullback + RS leader | 54k | 70.5 | +0.60 |
| ^SPX ^NDX ^RUT (no survivorship) | baseline | 14.7k | 58.9 | +0.05 |
| | pullback | 1.1k | 74.6 | +0.40 |

- Results hold in each period: 2000–12, 2013–19 and 2020–now. In 2020–now, stocks
  show 67.3% vs 58.6%.
- Results hold on the roughly 400 non-NDX names, which were not used to design the
  rule (69.1%).
- Results are stable for RSI thresholds 5 to 20, EMA100 or EMA200, and an exit on
  EMA5 or on the previous high.
- A 3 ATR stop and a 5-session cap both lower the average return. A market filter
  (above EMA50) did not help.
- The stock universe contains today's members only, so absolute returns are inflated.
  The useful numbers are the gap to the baseline and the index results.
- Losing trades are larger than winning trades on average.

Reproduce with `python -m dataminer.swing.backtest` (add `--index-series` or `--stop`).
It is read-only and uses the `MONGO_*` settings.

## RS tiers (2026-12-01)

Same data, per trade:

| Selection | Setups per day | Win% | Avg % | PF |
|---|---|---|---|---|
| all pullbacks | 24.8 | 69.2 | +0.39 | 1.40 |
| RS top 30% | 8.1 | 70.5 | +0.56 | 1.52 |
| ★ RS top 20% | 5.1 | 70.7 | +0.64 | 1.57 |
| ★★ RS top 10% | 2.4 | 71.1 | +0.83 | 1.70 |
| RS bottom 50% | 10.6 | 68.3 | +0.30 | 1.32 |

- RS barely helps the baseline (top 20%: 58.4% win, +0.11%), but it widens the
  pullback's edge over the baseline from +0.31% to +0.53% (top 20%) and +0.69%
  (top 10%). It holds in 2000–12, 2013–19 and 2020–26.
- RS cannot be checked on the index series, so this evidence is weaker than for the
  pullback rule itself.
- Ranking by RSI2 instead did not help: the lowest RSI2 among setups gave 68.6%, and a
  cross-sectional RSI2 cut gave 67.1%.
- A fixed top 15 a day earns slightly less per trade (+0.37%) than all setups. Broad
  sell-off days have the most setups and the strongest rebounds, and a cap cuts them,
  so the email keeps every starred setup.

## Delivery

- **Daily scan**: `swing_pullback_scan_task` is a step of `run_us_daily_updates_task`
  (17:00 ET, Monday to Friday; 16:05 until 2026-12-02). It is not on a fixed clock: it
  starts once the NDX and S&P 500 daily bars, the SPX moving averages, market breadth and
  the index bars have synced, which is around 17:40 ET. It runs before the Russell updates, which take hours.
  - It scans the latest closed NYSE session, so a run that slips past midnight ET still
    covers the right session.
  - It emails once per session. The `swing:pullback:sent:<date>` key in Redis prevents
    repeats, including on holidays.
  - If more than 20% of stocks have no bar for that session, the sync is treated as
    incomplete: nothing is sent and the key is not set, so a later run can still send.
- **Email contents**:
  - index setups, to trade via SPY, QQQ or IWM;
  - every ★★/★ setup, topped up to 15 with the next strongest by RS;
  - open trades from earlier setups that were starred or in their day's top 15, each
    marked hold or sell (sell at the next open);
  - tickers whose daily bar is missing.
- **Redis key** `swing:pullback:latest`: stores the emailed setups and holdings. The
  intraday Vegas email shows them in a "Swing list" column. That combination has not
  been backtested.
