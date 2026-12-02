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
- **Ranking**: 63-session return minus the equal-weight universe return, as a percentile.
  A "leader" ranks in the top 30%.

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

## Delivery

- **Daily scan**: `swing_pullback_scan_task` is a step of `run_us_daily_updates_task`
  (16:05 ET, Monday to Friday). It is not on a fixed clock: it starts once the NDX and
  S&P 500 daily bars, the SPX moving averages, market breadth and the index bars have
  synced, which is around 16:45 ET. It runs before the Russell updates, which take hours.
  - It scans the latest closed NYSE session, so a run that slips past midnight ET still
    covers the right session.
  - It emails once per session. The `swing:pullback:sent:<date>` key in Redis prevents
    repeats, including on holidays.
  - If more than 20% of stocks have no bar for that session, the sync is treated as
    incomplete: nothing is sent and the key is not set, so a later run can still send.
- **Email contents**:
  - index setups, to trade via SPY, QQQ or IWM;
  - the top 15 stock setups by RS;
  - open trades from earlier top-15 setups, each marked hold or sell (sell at the next
    open);
  - tickers whose daily bar is missing.
- **Redis key** `swing:pullback:latest`: stores the emailed setups and holdings. The
  intraday Vegas email shows them in a "Swing list" column. That combination has not
  been backtested.
