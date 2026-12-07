# Kell signal edge on survivorship-free data — design

Date: 2026-12-07. Branch `kell-pit-data`. This is the "survivorship gap" deliverable of the entry-research spec
(`2026-12-06-kell-entry-research-design.md`, section "Survivorship gap"), run on the unfiltered signal set because
stage 1 picked no feature. It reuses that spec's conventions unless this document says otherwise.

## Intent

Kell cannot be automated as a portfolio strategy (overlay verdict "no overlay", 2026-12-06), so it serves as alerts
for manual trading. Every earlier measurement of its edge, about +0.1R per trade over matched same-day controls, used
universes made of *current* index members. The overlay work showed that survivorship inflates momentum-type results
by about 15 points of CAGR. The user's question: **does the alert still carry an edge once survivorship is removed?**
The answer decides whether the alerts stay, or are demoted to a watch list or stopped.

## What has been seen on this data

- 2018-2026 whole-strategy results on *current* members (loose-exits test, fund evaluation).
- The overlay confirm run on this panel: the pure-Kell portfolio K, PIT membership, Sharpe 0.41, and on today's roster
  0.58. That is a portfolio result with 20 slots and RS-ordered entries; per-signal lift over matched controls was
  never computed on PIT data.

So the test is not on untouched outcomes. It is pre-registered here before any lift is computed.

## Data

- `~/miner-data/research/kell_overlay/panel.parquet`: series-level bars, 2018-05-01 → 2025-11-28, official
  auction open and close where present, split-adjusted (`implied_events`, detector, six ruled splits), renames linked
  into `series`. `members.parquet`: S&P 500 PIT membership (fja list), by symbol and day.
- ^SPX closes from Mongo, read-only, for the market filter.
- The 2025-12-01 onward holdout is not read.
- `volume` (venue, adjusted) feeds the signals; `volume_cons` feeds the 50-session dollar volume for costs.

## Universes

- **PIT (primary).** A signal counts when its series is an S&P member on the signal date. Controls are drawn from
  that day's members. RS rank is computed among that day's members.
- **Roster (survivorship comparison).** Membership is today's roster: the latest Mongo `spx` snapshot, mapped to
  series through the linked renames, applied to every day. Same bars, same pipeline. A roster ticker with no series
  is counted.
- A trade keeps its full path after its series leaves the index.

## Signals, trades, controls

As the entry spec ("Signals, trades and lift"), with these PIT specifics:

- Production `kell_frame` (wedge pop | EMA crossback), market filter, RS line; ≥ 252 sessions of history.
- One trade per series at a time on the unfiltered signals (`one_at_a_time`).
- E0 exit (close < EMA20 or the 30th session → next open). Tradable fill: open × (1 + `cost_per_side`), net R after
  two cost sides.
- **Stops (proxy).** The venue low can include extended-hours prints. On the entry day only the close is checked and
  the stop fills at that close. Later days: low ≤ stop fills at min(stop, open).
- **Ended.** When a series' bars end (before the last panel session) while a trade is open, the trade exits at the
  last close, reason `ended`. Signals and controls alike. Trades still open at the panel's last session are dropped
  and counted.
- **Controls.** Same day, same universe, uptrend (close > SMA200, SMA50 > SMA200), not signalling, ≥ 252 sessions,
  RS within ±0.10; sorted, shuffled with the frozen crc32 seed, traded with the signal's stop distance in ATR and the
  same exit and stop and ended rules; the first 10 finished trades. Lift = signal net R − mean control net R.

## Pre-registered verdict (PIT, E0, proxy stops, ended at last close)

Inference: one-sample block bootstrap of the mean lift over signal dates, 40-session blocks, 10,000 draws, seed
20261206; one-sided p = (1 + #{mean* ≤ 0}) / (1 + draws); 90% two-sided percentile interval.

- **Edge holds:** mean lift ≥ 0.05R **and** p < 0.10, **and** both sensitivities keep p < 0.10 with a positive
  mean: (a) stops on the close only, (b) `ended` trades pay zero.
- **No edge:** the upper end of the 90% interval is below 0.05R.
- **Inconclusive:** anything else.

0.05R is half the edge measured on current members; below it, after costs, an alert is not worth a manual trade.

## Reported, not gating

- Raw net R per trade, signals and controls, both universes; the survivorship gap (PIT − roster) in raw R and lift,
  with a paired block-bootstrap interval over dates.
- Lift by stage (wedge pop, crossback), by calendar year, and for signals from names that later left the index vs
  names still members at the panel end (and, of the departed, those whose bars ended).
- Counts: signals, taken, skipped (`MIN_RISK_ATR`), no control, ended, dropped open, proxy fills.
- Block-length sensitivity: 20 and 60 sessions.
- The `sma50/120` exit as a diagnostic.

## Outputs

`~/miner-data/research/kell_edge/`: `trades_<universe>.pkl`, `edge_report.md`, write-once `edge_result.json`
(commit, date, estimates, p-values, verdict). A `--dry` run writes `edge_report_dry.md` only. The result is appended
to `docs/plans/2026-12-01-kell-stages.md`.

## Non-goals

- No production, email or deploy change. What to do with the alerts is the user's decision after the verdict.
- No new features or filters; no data purchase.
