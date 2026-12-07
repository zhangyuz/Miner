# Kell signal edge on survivorship-free data — design

Revision 6 (after Codex design reviews 1-5 and the Codex final review of the overlay work). Date: 2026-12-07. Branch `kell-pit-data`. This is the "survivorship gap" deliverable of the entry-research spec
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

1. **Holdout bound in the query.** Every Mongo read (bars for matching, ^SPX) has `trade_date < '2025,12,01'` in the
   query (Mongo's string format `YYYY,MM,DD,...`), and no loader-wide minimum-history screen; history requirements
   apply per decision date. The runner asserts the last ^SPX date is 2025-11-28.
2. **Mongo symbols.** Mongo stores dotted tickers (`BRK.B`); the match uses them as is (v1 turned them into dashes and
   so never matched BRK.B or BF.B).
3. **One event per corporate action.** `implied_events` finds events sequentially: once an event is found, the level
   ratio before it is rescaled, so a later wobble inside the window cannot report the same event again.
4. **Adjustments across renames.** Factors are applied per series: an event found on a later segment also adjusts the
   earlier segments of the same series (v1 left JEC unadjusted for J's 2024 spin-off: a false −15% splice).
5. **Bars and auctions joined across months** on (feed, symbol, New York date) after all months are read.
6. **Jump audit** sorted by series and day; explained events keyed by series.
7. **Dollar volume.** `dv_cons` = Mongo close × Mongo volume for matched segments (split-invariant; Mongo's close is
   also dividend-adjusted, so older dollar volume is understated by the cumulative dividend factor, a few percent —
   immaterial for the coarse cost tiers, stated); otherwise raw venue close × raw venue volume × that day and feed's
   median ratio. Costs use the 50-session mean of `dv_cons` through the signal day.
8. **Share volume** (signals' RVOL) is scaled by split factors only (2..50, 3:2, 5:4, 4:3 and reverses), not by
   spin-off or dividend factors.
11. **Venue stickiness.** When two feeds tie on official prices, the previous day's venue is kept (v2 r1 flipped NCLH
    between feeds 32 times on days both reported 'official' prices). Removing those flips removed 67 spurious implied
    events (228 → 161; split recall unchanged at 50/51).
12. **Verified ticker changes** the price rule could not link (exchange move at the rename, or two candidates) are
    ruled links: CBS→VIAC, FISV→FI, FLT→CPAY, DISCA→WBD (the 99 ended series were audited for a successor starting
    within 5 sessions at ±25%; the other matches are acquisitions, mergers or spin-offs and stay ended).
9. **Symbols** are the PIT members' and today's roster's (snapshot 2026-12-03, `roster.json`), so roster names that
   joined the index after the panel's end still have their pre-cutoff bars.
10. **Rulings** in `reuse_rulings_r2.json` (write-once): the v1 rulings, the links in item 12, plus CZR 2020-07-21 (ticker reuse when Eldorado
    took the CZR ticker; ruled from price only).

13. **Event dates.** An implied event is booked only on a day whose own ratio move matches its k within 3% and after
    which the ratio does not return to its old level within the window.
14. **Share-volume factors** apply to detected and ruled splits, and to implied events at a share ratio only when the
    volume moved inversely (median of the 10 sessions after over the 10 before in (k^0.5, k^1.5)); a spin-off with a
    split-like price factor leaves volume alone.
15. **Roster pinned** to the 2026-12-03 snapshot in the builder and the runner.

**Rulings on inputs (Codex round 4).**

- *Venue from auction records.* The listing venue, including a transfer date, is announced before it happens;
  the auction record only identifies it in this data. Stickiness (item 11) keeps a same-day second record from
  moving the venue. Cost if wrong: an open from the wrong venue on a transfer day, a handful of security-days.
- *Pre-cutoff panel inputs used whole.* Rename links, the Mongo match and the consolidated-volume calibration use
  the whole pre-cutoff panel and the roster symbols, not information as of each signal date. They are prices and
  volumes, never outcomes; the roster symbols did not change the link count (21 price-rule links with and without
  them). Cost if wrong: a cost tier or an identity that a trader could not have known on the day, in a few cases.

**Sessions** come from Mongo `trade_calendar` (XNYS, open days), for the panel and the runner. Mongo ^SPX lacks two
of them (2023-05-24, 2025-07-23); their ^SPX close is carried forward from the previous session for the market filter
and RS line (stated), and the runner asserts those are the only gaps. (Panel v2 before this fix took its sessions
from ^SPX and so dropped those two days for every stock.)

Also: `members.parquet` (fja S&P 500 list by symbol and day); ^SPX closes from Mongo for the market filter. The panel
is rebuilt from prices and counts only; the audit prints no returns.

## Universes

- **PIT (primary).** A signal counts when its series is an S&P member on the signal date. Controls are drawn from
  that day's members. **RS rank:** each series' 63-session return is computed on its full price history; the
  equal-weight market return uses that day's members; the excess return is ranked (pandas average rank, pct) among
  that day's members with a finite value. (The overlay code masked prices first, which dropped new members' RS for
  63 sessions.)
- **Roster (survivorship comparison).** Membership is today's roster: the Mongo `spx` snapshot of 2026-12-03,
  applied to every day. Each roster ticker maps to exactly one series: the series whose last symbol is the ticker and
  whose bars reach the panel's last session. Unmapped roster tickers are counted and the gap is reported on the
  mapped roster. The gap measures the effect of changing the universe, ranks and control pool included.
- A trade keeps its full path after its series leaves the index.

## Signals, trades, controls

As the entry spec ("Signals, trades and lift"), with these PIT specifics:

- Production `kell_frame` (wedge pop | EMA crossback) called with `market_ok` and `market_close=^SPX` (RS-line gate
  on); ≥ 252 sessions of the series' own history on the signal date. Indicators are computed on observed bars, then
  placed on the session calendar.
- **Timing (proxy, labelled).** A signal uses the day's official close and the venue's full UTC-day high, low and
  volume, which can include prints after the close. The primary venue is the listing venue, public before the open
  (ruling: the data identifies it by its auction records, which may be filed after the close; the listing itself is
  not new information).
- **Window.** Signal dates from the first date with 252 sessions of history through the 32nd session before the
  panel's last session, so every E0 trade (at most 31 sessions) resolves inside the panel. Nothing is dropped as open.
- **Calendar.** Each series is placed on the XNYS session calendar between its first and last bar. Entry is at the
  next *session's* open; if that session has no bar the signal is skipped and counted. The 30-session cap counts
  calendar sessions. On a missing session inside a trade nothing is checked; a pending exit (trail, or the cap even
  when the cap session is missing) fills at the next valid open. Precedence on a bar: a pending exit fills at the
  open first, then the stop, then the trail/cap check for the next open. The primary venue of a day is the listing venue (public before the open), identified in
  the data by its auction records; fills are labelled proxies when no official price exists.
- One trade per series at a time on the unfiltered signals (`one_at_a_time`); a position stays occupied until its
  exit.
- E0 exit (close < EMA20 or the 30th session → next open). Tradable fill: open × (1 + `cost_per_side`), net R after
  two cost sides.
- **Stops (proxy).** The venue low can include extended-hours prints. On the entry day only the close is checked and
  the stop fills at that close. Later days: low ≤ stop fills at min(stop, open).
- **Ended.** A series whose bars end before the panel's last session has ended. A trade still open after its last
  bar settles at the last close, reason `ended`, signals and controls alike. Merger consideration is not available;
  the last close stands in for it (stated). An ended series is **terminated** when its last symbol never trades
  again in the panel, else **truncated** (an identity-chain break); both are counted.
- **Controls.** Same day, same universe, uptrend (close > SMA200, SMA50 > SMA200), no raw Kell flag that day (wedge
  pop or crossback from `kell_frame`, before occupancy or entry filters), ≥ 252 sessions, RS within ±0.10; sorted by
  series id, shuffled with `default_rng(crc32(f'{signal series id}{date:%Y-%m-%d}'))`. In that order each is traded
  with the signal's stop distance in ATR under the same calendar, exit, stop and ended rules; a candidate is chosen
  when its trade is entered (a next-session bar and `MIN_RISK_ATR` passed at that open — one `entry_status` check
  shared by the dry run, signals and controls; a candidate on its series' last bar has no next-session bar), up
  to 10. Selection uses no
  outcome. Lift = signal net R − mean of the chosen controls' resolved net R. A signal with no resolved control is
  excluded and counted. An entered trade that is still open at the panel's end is **unresolved** and counted.

## Pre-registered verdict (PIT, E0, proxy stops, ended at last close)

**Inference.** Circular moving-block bootstrap over the XNYS session calendar of the window, zero-trade sessions
included. A draw concatenates ceil(T / L) blocks of L consecutive sessions, each starting uniformly in [0, T) and
wrapping past the end, the last truncated so the draw has T sessions. The statistic is the drawn sessions' sum of
lifts divided by their number of trades; a draw without a trade is redrawn, counted only up to the last required
accepted draw. An empty cohort in any replay is a failed data check. 10,000 draws, seed 20261206.
LB = 5th percentile, UB = 95th percentile of the draws; the bootstrap tail fraction (1 + #{draw ≤ 0}) / (1 + draws)
is reported. L = 40 primary; 60 and 90 are checks.

**Replays.** Primary: proxy stops, ended at the last close. Two stresses, each a full replay including trade
selection: **recovery** — signals' `ended` trades pay −100% (controls' settle at the last close), primary stops;
**close stops** — stops checked on the close only and filled at that close.

**Data checks** (any failure → inconclusive, written as the result): panel unmatched member-days < 2%, computed from
the frozen panel and membership; and for each PIT replay (primary and both stresses): signals without a resolved
control ≤ 5% of taken signals, unresolved entered trades (signals and controls) ≤ 0.1%, signals' `ended` trades on
truncated series ≤ 1% of taken signals, a non-empty matched cohort; a non-empty roster cohort; bootstrap redraws ≤ 1%
of draws. Controls are chosen for every entered signal, resolved or not; an unresolved signal's lift is dropped
after matching. The RS band is inclusive. Later-membership groups use PIT membership on 2025-11-28. Control raw R is
the mean over individual control trades.

**Verdict, in this order.**

1. A failed data check: **inconclusive**.
2. *Holds*: primary mean ≥ 0.05R and LB > 0 at L = 40, 60 and 90, and each stress mean > 0 and LB > 0 at L = 40.
   *None*: primary UB < 0.05R at L = 40.
3. Holds and not none: **edge holds** — evidence of a positive lift with a point estimate of at least 0.05R.
   None and not holds: **no worthwhile edge**. Both or neither: **inconclusive**.

0.05R is half the edge measured on current members; below it, after costs, an alert is not worth a manual trade. The
rule asks for a material point estimate and a lower bound above zero, not a lower bound above 0.05R (ruling: the
user's decision is keep vs drop the alerts, and a positive lift of material size is the bar for keeping them).

## Reported, not gating

- Raw net R per trade, signals and controls, both universes, for all taken trades and for the matched cohort; the
  survivorship gap (PIT − roster) in raw R and lift: the same drawn sessions for both arms, each arm's ratio computed
  separately, sessions where only one arm traded retained.
- Lift by stage (wedge pop, crossback), by calendar year, and for signals from names that later left the index vs
  names still members at the panel end (and, of the departed, those whose bars ended).
- Counts: signals, taken, skipped (`MIN_RISK_ATR`), no control, ended, dropped open, proxy fills.

## Outputs

`~/miner-data/research/kell_edge/`:

- `manifest.json`, write-once, written by `--dry` before any outcome is computed: commit, sha256 of the panel v2 and
  members files, ^SPX bound, roster snapshot date and its series map, window, every setting above.
- `--dry` computes signals and next-session entry eligibility only (before occupancy, which needs exits) and prints
  counts — raw signals, eligible entries, ended series (terminated / truncated), roster mapping, control candidates
  per signal — never an exit, an R or a return. It writes the manifest: commit, sha256 of the runner and
  `dataminer/pit` modules, of the panel, members, rulings, roster map and session calendar, and of the ^SPX series.
- The hashed code includes this spec, the runner, `dataminer/pit` edge modules and every Kell/cost module the
  replay calls. The runner asserts membership and the panel cover every XNYS session of the period.
- The report gives fill provenance: entries and trail/time exits at an official opening price vs proxies.
- The full run recomputes every hash and refuses to start on any mismatch; it writes
  `trades_<universe>.pkl`, `edge_report.md` and write-once `edge_result.json` (estimates, bounds, verdict).
- The result is appended to `docs/plans/2026-12-01-kell-stages.md`.

## Non-goals

- No production, email or deploy change. What to do with the alerts is the user's decision after the verdict.
- No new features or filters; no data purchase.
