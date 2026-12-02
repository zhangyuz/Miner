# Vegas / wedge signal quality (2026-12-01)

Goal: fewer false alerts from the NDX Vegas tunnel emails. Signals are used for
short-term swing trading (holding for days).

## Findings

- Signals were computed on bars that had not closed. The run fired at the bar
  boundary and appended yfinance's live 5m bars, including the forming one, to the
  stored bars without de-duplication.
- `_has_recent_signal` looked at the last 2 bars, so each signal was emailed twice.
- The 576/676 trend filter and the retest logic were computed but never used.
- The wedge (EMA10/20) fired about 95 times a day across NDX at 30m, which was most of
  the alert volume.
- EMAs used `min_periods=1` with only about 17 months of 5m history, so EMA576/676 had
  not converged for early bars or for newly listed tickers.

## Backtest (101 NDX tickers, 2025-07-07 to 2026-12-01, data read through MinerMCP)

Outcome: entry at the signal bar's close, a hit if price reaches the target before a
1×ATR(14) stop. Baseline is an entry on every bar.

| 30m | per day | 1×ATR / 2 days | 3×ATR / 5 days |
|---|---|---|---|
| Baseline (long / short) | — | 46.8 / 48.6 | 26.5 / 26.7 |
| Vegas, before | 15.0 | 47.8 | 25.9 |
| Vegas, after | 2.8 | 47.3 | 24.5 |
| Wedge, before | 95.1 | 47.8 | 26.6 |
| Wedge, after | 11.7 | 49.0 | 27.3 |

At 65m, Vegas goes from 7.4 to 0.7 a day and the wedge from 44.8 to 2.5. Total alerts
across both intervals drop from about 161 to about 18 a day (−89%), before counting the
duplicate emails that are now removed.

No variant beat the baseline by more than noise. These changes cut noise and fix data
errors; they do not create an edge.

## Changes

1. Closed bars only (`get_intraday_bars(live=True, closed_only=True)`):
   - live and stored 5m bars are de-duplicated (live wins);
   - forming 5m bars are dropped;
   - a resampled bar is kept only once its end has passed (capped at the session
     close, so half days work) and its last 5m source bar exists.
2. The run waits `SETTLE_SECONDS = 60` after the boundary, and checks that the
   market was open one minute before the boundary, so the 16:00 bar is evaluated.
3. Alerts check the last 2 closed bars. Each `(interval, ticker, bar, signal)` is
   claimed in Redis (`vegas:alert:*`, 7 day TTL) and emailed once. If Redis is down,
   only the newest bar alerts.
4. Vegas buy/sell (±2) requires all of:
   - the EMA12 cross;
   - trend agreement (EMA576 vs EMA676);
   - the close beyond the tunnel;
   - EMA144 slope agreement over 10 bars;
   - a 26-bar same-direction cooldown;
   - 1352 warm-up bars.

   The ±1 "touch" codes are gone.
5. The wedge requires all of:
   - the close on the breakout side of the tunnel;
   - trend agreement;
   - a 13-bar cooldown;
   - warm-up.

## Next

- A repeatable evaluation harness in the repo (walk-forward, including costs) so rule
  changes are measured before they ship.
- Longer intraday history, or daily-timeframe Vegas, to test with more than one
  market regime.
