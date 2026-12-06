# Kell loose exits: longer trails and holding caps (design, 2026-12-06)

## Why

The 12-06 exits test rejected every tighter exit from the book (ignition-bar stop, Darvas
reconfirmation, adaptive EMA10/20 trail). The trades are heavy-tailed. The top 5% of E0 trades
carry 8× the total R, and the median trade is −0.57R. Every rule that tightened the exit cut
the right tail and lost more than it saved. Early research (2026-12-01, S&P, % lift vs random
entries) found that wider trails (SMA50, 60 sessions) gave larger lifts.

The user wants two things (2026-12-06):

- looser exits, if they raise the R a trade keeps;
- fewer trades.

With one trade per ticker at a time, a longer hold skips the signals that fire during it, so
looser exits lower trade frequency by themselves. The user asked for three holding horizons
to be researched and compared:

- **A** — at most 60 sessions (about 3 months);
- **B** — at most 120 sessions (about 6 months);
- **C** — no cap: the trail alone decides.

## Goals, non-goals, anti-goals

- **Goal:** for each horizon and each stage (Wedge Pop, EMA Crossback), measure whether a
  looser exit raises average net R per trade over production E0 (EMA20 trail, 30-session
  cap). Report how trade frequency, holding time and concurrent positions change, so the
  user can pick a horizon.
- **Decision metric:** average net R per trade (as in the 12-06 exits test). The frequency
  and capital measures below are reported for the user's choice between horizons. They do
  not enter the verdict.
- **Non-goal:**
  - entries and filters (dropping crossbacks to cut frequency is a separate, later question);
  - position sizing, portfolio simulation (P2);
  - partial sells and pyramiding;
  - production, email or tracking changes. These follow only if the user picks a horizon
    after the results.
- **Anti-goal:** choosing a trail on the confirmation data. The grid, the selection rule and
  the adoption rule are fixed here. The confirmation step tests exactly one trail per
  (horizon, stage).

## Approach (user picked, 2026-12-06)

The four universes are split in two halves:

- **Explore on `design` + `explored`** (S&P 500 + NDX; R2000 ex): run the whole grid and pick
  one trail per (horizon, stage).
- **Confirm on `mid` + `fresh`** (R1000 ex SPX/NDX/IWM; dropped index names): test only the
  picked trail.

Considered and not chosen:

- one pre-registered rule per horizon tested on all four universes (no room to explore; a
  wrong pick kills a horizon);
- a portfolio simulation first (larger; needs candidate exits to compare).

All four universes were read by the 12-06 exits test, but only for tighter exits. No loose
exit has been run on `mid`, `explored` or `fresh`.

## Trades under test

- **Signals and entry:** production signals, exactly as in the 12-06 exits runner
  (`kell_frame` with the ^SPX market filter, RS rank and the RS line). Production entry and
  initial stop are unchanged:
  - entry at the next open, skipped within 0.25 ATR of the stop;
  - pop stop = the pop day's low;
  - crossback stop = min(low, EMA20) − 0.25 ATR.
- **Signal dates:** from `START` (2000-01-01) to **2026-05-31**. The cut-off leaves at least
  about 6 months of bars after the last signal, so few no-cap trades are still open at the
  end of the data.
- **Paired trade set:** the trades E0 takes under one trade per ticker at a time, over the
  combined pop + crossback stream (as production does). Every exit is replayed on exactly
  these trades.
- **Unfinished trades:** a trade still open under any exit at the last bar is dropped from
  every exit (as in 12-06). The dropped count is reported per universe.

## The exits (fixed here)

The initial stop is hit intraday and fills at min(stop, open), as in E0. The stop never moves.

The trail is checked at each close. A close below the trail line sells at the next open. So
does the close of the cap-th session after the signal bar (`j == i + cap`). With no cap, only
the stop and the trail end the trade.

| Trail | Line |
|---|---|
| `ema20` | EMA20 (production) |
| `sma50` | min(EMA20, SMA50) |

| Cap | Sessions |
|---|---|
| 30 | production |
| 60 | horizon A |
| 120 | horizon B |
| none | horizon C |

`sma50` sells on a close below both EMA20 and SMA50, so it is never tighter than E0. A
pop can close above EMA20 but below SMA50 (the uptrend test needs only close > SMA200 and
SMA50 > SMA200). A literal SMA50 trail would sell those pops at the second open, which would
test a quirk of the definition rather than a looser exit. With min(EMA20, SMA50) the trail is
EMA20 until EMA20 rises above SMA50. *(Builder's call after the review; the share of pops
closing below SMA50 at the signal is reported.)*

Grid = 2 trails × 4 caps = 8 exits. `ema20/30` is E0 and must reproduce `trade_r` exactly.
`sma50/30` is reported only: it belongs to no horizon.

## Measurement

The same as the 12-06 exits test:

- per trade: net R against the initial risk, with `cost_per_side` by 50-day dollar volume;
- ΔR = R(exit) − R(E0) on the same trade;
- month-clustered mean and t; one-sided p from the normal distribution.

### Exploration (`design` + `explored`)

For each (horizon, stage), the trail with the larger pooled design + explored mean ΔR is
picked. Two candidates per horizon (`ema20` / `sma50` at that horizon's cap). The pick is made
even if both are ≤ 0, so that every horizon reaches confirmation. Ties go to `ema20`.

The pick is written to a file (`picks.json`) before the confirmation run reads it.

### Confirmation (`mid` + `fresh`)

All 8 exits are run on `mid` and `fresh` too, so the unfinished-trade drop is the same set
as in exploration. The verdict reads only the picks. The unpicked trail's numbers appear only
after the verdict table, as diagnostics. *(Builder's call.)*

There are 6 decisions (3 horizons × 2 stages). A pick is adopted as better than E0 for its
stage only if all of these hold:

- mean ΔR > 0 in `mid` **and** in `fresh`;
- the pooled mid + fresh one-sided p survives Holm over the 6 decisions at a family-wise 10%;
- ≥ 30 `mid` trades change exit.

"Adopted" here means "beats E0 on R per trade". Whether production switches to a horizon is
the user's call, made from these results.

### Reported for every exit × stage × universe (decides nothing)

- **Per trade:** n, mean R, median R, win %, % ≥ 3R, mean hold in sessions, R per held session.
- **Tail:** the share of total R from the top 5% of trades.
- **Periods:** ΔR in 2000–12, 2013–19 and 2020–26.
- **Realistic:**
  - one trade per ticker at a time under that exit's own exits, over the combined stream;
  - trades per year;
  - total R;
  - mean hold;
  - **concurrent open positions** per universe: the mean and 95th percentile over trading days
    of the count of trades open that day (entry bar through exit bar).
- **Exit reasons:** % stop / trail / time.
- **Concurrency:** counted over both stages together, per universe, over trading days from
  2000-01-01 to 2026-05-31. *(Builder's call.)*

### Horizon policies (what the user chooses from)

A horizon's picks may differ by stage, for example `sma50/120` for pops and `ema20/120` for
crossbacks. One trade per ticker at a time links the two stages, so the grid rows cannot give
that policy's frequency. After the picks, each horizon's mixed policy runs as its own realistic
check:

- pop trades exit under the pop pick, and crossback trades under the crossback pick;
- one trade per ticker at a time over the combined stream;
- on all four universes, beside E0.

It reports trades per year, total R, mean R, mean hold, R per held session and concurrency.
*(Builder's call after the review.)*

## Constraints

- Read-only production Mongo; tests use no Mongo and no Redis.
- No production, email, tracking or deploy change.
- Python 3.14 env `miner`; pandas 3.
- The momentum holdout is not touched.
- The work lives on branch `kell-loose-exits`, cut from `kell-exits`. It reuses that branch's
  runner and statistics. `kell-exits` itself is left as it is.

## Left to the builder

- whether the loose exits extend `exit_trade` or live in a new function (E0 parity is required
  either way);
- file layout and output format;
- output directory `~/miner-data/research/kell_loose_exits/`.
