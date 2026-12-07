# Kell signal edge on survivorship-free data — design

Revision 2 (after Codex design review 1 and the Codex final review of the overlay work). Date: 2026-12-07. Branch `kell-pit-data`. This is the "survivorship gap" deliverable of the entry-research spec
(`2026-12-06-kell-entry-research-design.md`, section "Survivorship gap"), run on the unfiltered signal set because
stage 1 picked no feature. It reuses that spec's conventions unless this document says otherwise.

## Intent

Kell cannot be automated as a portfolio strategy (overlay verdict "no overlay", 2026-12-06), so it serves as alerts
for manual trading. Every earlier measurement of its edge, about +0.1R per trade over matched same-day controls, used
universes made of *current* index members. The overlay work showed that survivorship inflates momentum-type results
by about 15 points of CAGR. The user's question: **does the alert still carry an edge once survivorship is removed?**
The answer decides whether the alerts stay, or are demoted to a watch list or stopped.

**What the result is.** The lift of an S&P 500 point-in-time replay of the production Kell signal formula under the
execution and position rules below. Production also scans Nasdaq-100 names and ranks RS across both indexes; a claim
about the production alert stream itself would need PIT Nasdaq-100 inputs, which this study does not have.

## What has been seen on this data

- 2018-2026 whole-strategy results on *current* members (loose-exits test, fund evaluation).
- The overlay confirm run on this panel: the pure-Kell portfolio K, PIT membership, Sharpe 0.41, and on today's roster
  0.58. That is a portfolio result with 20 slots and RS-ordered entries; per-signal lift over matched controls was
  never computed on PIT data.

So the test is not on untouched outcomes. It is pre-registered here before any lift is computed.

## Data: panel v2

The overlay panel is rebuilt as v2 in `~/miner-data/research/kell_panel_v2/`; the v1 files stay untouched because the
frozen overlay results were computed from them. Same sources and rules as v1 (overlay spec, `overlay_data.py`), with
these fixes from the overlay final review:

1. **Holdout bound in the query.** Every Mongo read (bars for matching, ^SPX) has `trade_date < 2025-12-01` in the
   query, and no loader-wide minimum-history screen; history requirements apply per decision date.
2. **Mongo symbols.** Mongo stores dotted tickers (`BRK.B`); the match uses them as is (v1 turned them into dashes and
   so never matched BRK.B or BF.B).
3. **One event per corporate action.** `implied_events` finds events sequentially: once an event is found, the level
   ratio before it is rescaled, so a later wobble inside the window cannot report the same event again.
4. **Adjustments across renames.** Factors are applied per series: an event found on a later segment also adjusts the
   earlier segments of the same series (v1 left JEC unadjusted for J's 2024 spin-off: a false −15% splice).
5. **Bars and auctions joined across months** on (feed, symbol, New York date) after all months are read.
6. **Jump audit** sorted by series and day; explained events keyed by series.
7. **Dollar volume on one basis.** `dv_cons` = Mongo close × Mongo volume (invariant to Mongo's adjustment basis)
   for matched segments; otherwise raw venue close × raw venue volume × that day and feed's median consolidated/venue
   ratio. Costs use the 50-session mean of `dv_cons` through the signal day.

Also: `members.parquet` (fja S&P 500 list by symbol and day); ^SPX closes from Mongo for the market filter. The panel
is rebuilt from prices and counts only; the audit prints no returns.

## Universes

- **PIT (primary).** A signal counts when its series is an S&P member on the signal date. Controls are drawn from
  that day's members. **RS rank:** each series' 63-session return is computed on its full price history; the
  equal-weight market return uses that day's members; the excess return is ranked (pandas average rank, pct) among
  that day's members with a finite value. (The overlay code masked prices first, which dropped new members' RS for
  63 sessions.)
- **Roster (survivorship comparison).** Membership is today's roster: the latest Mongo `spx` snapshot (its date is
  reported), applied to every day. Each roster ticker maps to exactly one series: the series whose last symbol is the
  ticker and whose bars reach the panel's last session. Unmapped roster tickers are counted. The gap measures the
  effect of changing the universe, ranks and control pool included.
- A trade keeps its full path after its series leaves the index.

## Signals, trades, controls

As the entry spec ("Signals, trades and lift"), with these PIT specifics:

- Production `kell_frame` (wedge pop | EMA crossback), market filter, RS line; ≥ 252 sessions of the series' own
  history on the signal date.
- **Window.** Signal dates from the first date with 252 sessions of history through the 32nd session before the
  panel's last session, so every E0 trade (at most 31 sessions) resolves inside the panel. Nothing is dropped as open.
- **Calendar.** Each series is placed on the XNYS session calendar between its first and last bar. Entry is at the
  next *session's* open; if that session has no bar the signal is skipped and counted. The 30-session cap counts
  calendar sessions. On a missing session inside a trade nothing is checked; an exit due at a missing open fills at
  the next available open. The primary venue of a day is the listing venue (public before the open), identified in
  the data by its auction records; fills are labelled proxies when no official price exists.
- One trade per series at a time on the unfiltered signals (`one_at_a_time`); a position stays occupied until its
  exit.
- E0 exit (close < EMA20 or the 30th session → next open). Tradable fill: open × (1 + `cost_per_side`), net R after
  two cost sides.
- **Stops (proxy).** The venue low can include extended-hours prints. On the entry day only the close is checked and
  the stop fills at that close. Later days: low ≤ stop fills at min(stop, open).
- **Ended.** A series whose bars end before the panel's last session has ended. A trade open on its last bar exits at
  the last close, reason `ended`, signals and controls alike. Merger consideration is not available; the last close
  stands in for it (stated).
- **Controls.** Same day, same universe, uptrend (close > SMA200, SMA50 > SMA200), no raw Kell flag that day, ≥ 252
  sessions, RS within ±0.10; sorted, shuffled with the frozen crc32 seed. In that order each is traded with the
  signal's stop distance in ATR under the same calendar, exit, stop and ended rules; a candidate is used when its
  trade is entered (passes `MIN_RISK_ATR` at its next-session open), up to 10. Inside the window every entered trade
  resolves, so selection uses no outcome. Lift = signal net R − mean control net R. A signal with 1-9 controls uses
  their mean; with none it is excluded and counted.

## Pre-registered verdict (PIT, E0, proxy stops, ended at last close)

**Inference.** Moving-block bootstrap over the XNYS session calendar of the window, zero-trade sessions included.
A draw concatenates blocks of L consecutive sessions, each starting uniformly in [0, T − L], until it has T sessions
(the last block truncated). The statistic is (sum of the drawn sessions' lifts) / (number of drawn trades); draws with
no trade are redrawn and counted. 10,000 draws, seed 20261206. Lower bound LB = 5th percentile, upper bound UB = 95th
percentile of the draws (one-sided 95% bounds; together a 90% interval); p = (1 + #{draw ≤ 0}) / (1 + draws).
L = 40 primary; L = 60 and 90 are checks.

- **Edge holds:** primary mean ≥ 0.05R and LB > 0 at L = 40, 60 and 90; and in the **joint stress** — stops on the
  close only (fills at that close) and signals' `ended` trades paying −100% (controls' at the last close), a full
  replay including trade selection — mean > 0 and LB > 0 at L = 40.
- **No worthwhile edge:** primary UB < 0.05R at L = 40.
- **Inconclusive:** anything else, or a failed data check (panel audit: unmatched member-days ≥ 2%; or signals
  without controls > 5%).

0.05R is half the edge measured on current members; below it, after costs, an alert is not worth a manual trade. The
rule requires a material point estimate and a lower bound above zero, not a lower bound above 0.05R: the user's
decision is keep vs drop, and a bound above 0.05R would need about twice the sample this window has.

## Reported, not gating

- Raw net R per trade, signals and controls, both universes, for all taken trades and for the matched cohort; the
  survivorship gap (PIT − roster) in raw R and lift: the same drawn sessions for both arms, each arm's ratio computed
  separately, sessions where only one arm traded retained.
- Lift by stage (wedge pop, crossback), by calendar year, and for signals from names that later left the index vs
  names still members at the panel end (and, of the departed, those whose bars ended).
- Counts: signals, taken, skipped (`MIN_RISK_ATR`), no control, ended, dropped open, proxy fills.
- The `sma50/120` exit as a diagnostic.

## Outputs

`~/miner-data/research/kell_edge/`:

- `manifest.json`, write-once, written by `--dry` before any outcome is computed: commit, sha256 of the panel v2 and
  members files, ^SPX bound, roster snapshot date and its series map, window, every setting above.
- `--dry` computes signals and entries only and prints counts (signals, taken, skipped, no next-session bar, ended
  series, roster mapping, controls available) — never an R or a return.
- The full run refuses to start unless `manifest.json` matches the current inputs and commit's settings; it writes
  `trades_<universe>.pkl`, `edge_report.md` and write-once `edge_result.json` (estimates, bounds, verdict).
- The result is appended to `docs/plans/2026-12-01-kell-stages.md`.

## Non-goals

- No production, email or deploy change. What to do with the alerts is the user's decision after the verdict.
- No new features or filters; no data purchase.
