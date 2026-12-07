# Kell as an overlay on a momentum portfolio — design

Date: 2026-12-06. Branch `kell-pit-data` (unmerged). Revision 3 (self-reviews: confirm warm-up, venue volume; auction records, adjusted Mongo prices).

## Intent

**The user's goal, in priority order:**

1. An **automatically runnable portfolio strategy**.
2. If that fails: Kell stays an **alert** source for manual trading. Deciding which alerts are worth taking is a
   follow-up spec.

**Why an overlay.** Earlier research showed two things:

- On its own, Kell has a small but stable per-trade edge, about +0.09R over same-day random uptrend stocks. Stage 1
  measured this again on 2026-12-06.
- As a stand-alone portfolio it is not fund-grade: Sharpe 0.24 on the least-biased universe. No entry filter
  improves it (2026-12-06 stage 1).

**The question.** Does Kell add value inside a simple, well-known momentum portfolio?

## Strategies (all long-only, equal slots, no leverage)

**B0: base momentum.**

- **Rebalance timing.** Decided on the last session of each month, using closes up to that session. Executed at the
  next session's official open, as market-on-open orders. Those fill at the auction price, so they are tradable as
  modelled.
- **Eligible names.**
  - S&P 500 members on the decision day.
  - At least 252 sessions of history.
  - Close ≥ $5.
- **Score.** 12-1 momentum: close[t−21] / close[t−252] − 1.
- **Holdings.** The top **20** by score, each at 5% of equity at the rebalance.
- **Regime filter.** If ^SPX closes below its SMA200 on the decision day, the next month is all cash. Cash earns 0;
  Sharpe uses rf = 0, stated.
- **Within the month.** Weights drift. A name that leaves the index is held until the next rebalance.

**A: Kell timing + stop.** The month's top-20 selection is the same as B0, but a selected name is bought only after a
production Kell signal (wedge pop or crossback).

- The signal must come on or after the decision day while the name is selected; the signal-day close counts.
- The buy is market-on-open the next session.
- There is **no `MIN_RISK_ATR` skip**: the order is decided at the prior close.
- The position uses the Kell initial stop:
  - it exits at min(stop, open) on the first session after the entry day whose low ≤ stop; on the entry day only
    the close is checked, and a close ≤ stop exits at that close;
  - it is then not re-entered that month without a new signal.
- At each rebalance, a name that is no longer selected is sold at the open; a selected name already held is kept.
- An unfilled slot holds cash.
- Each slot is 5% of equity at its entry.

**B: Kell ranking.**

- Candidates are B0's top **40**.
- Names with a production Kell signal in the 20 sessions up to the decision day are ranked first, by score; the rest
  follow by score.
- The top 20 are held. Everything else is as B0.

**C: Kell weighting.**

- The holdings are as B0.
- At each rebalance, names with a Kell signal in the 20 sessions up to the decision day get weight 2; the others get
  weight 1. Weights are renormalised to 100%.

**References (decide nothing):**

- K: pure Kell, the 2026-12-06 fund-evaluation engine with 20 slots and the E0 exit;
- SPX: buy and hold, using the ^SPX price index (no dividends, stated). Every strategy here is price return too
  (bars are split-adjusted only), so condition 4 below compares like with like.

**Costs.** `cost_per_side(50-session dollar volume)` on every traded notional, at entry, exit and rebalance trims.

**Fixed in advance and not tuned:** N = 20, the 40-name candidate set, the 20-session look-back, weight 2 and the
monthly rebalance. No parameter is searched.

## Data and periods

| Stage | Period | Data | Role |
|---|---|---|---|
| Explore | 2000-01 → 2018-04 (marked to market and closed at the 2018-04-30 close) | Mongo bars; today's `spx` snapshot as the roster (survivorship-biased, stated) | sanity gate: which variants go to confirm |
| Confirm | bars from 2018-05-01; first decision 2019-04-30 (the first month-end with 252 sessions of Databento history); returns 2019-05-01 → 2025-11-28 (closed at the last close), about 79 months | Databento PIT S&P 500 (fja list, as-of join); bars from the entry-research data preparation | the decision |
| Untouched | from 2025-12-01 | — | the momentum holdout stays unused; no price on or after 2025-12-01 is read |

**Return basis.** Mongo bars are split- and dividend-adjusted, so explore returns are close to total return.
Databento bars are raw; confirm adjusts splits only, so confirm returns are price return. Every comparison is made
within one stage, on one basis: explore V against explore B0, confirm V against confirm B0 and the ^SPX price index.
No number is compared across the two stages.

**Confirm data preparation.** This follows the entry-research spec
(`2026-12-06-kell-entry-research-design.md`), sections *Splits*, *Security identity* and *Stage-2 price
conventions*. The differences:

- Opens and closes are the official auction prices from Databento `statistics`, bought 2026-12-06: `stat_type` 1
  (opening price) and 11 (closing price), the last record per (instrument, New York date, stat type).
  - **Only a record with a defined price counts.** Nasdaq ITCH carries opening and closing records for NYSE-listed
    names with an undefined (NaN) price (checked: JPM and KO on 2025-03-05). So the primary feed of a security-day is
    the feed with a *priced* auction record, not just any auction record.
  - Checked against Mongo on 2025-03-05: JPM open/close 251.25/251.53, AAPL close 235.74, MSFT close 401.02 all
    match.
  - Where an auction price is missing, the venue bar is used and counted.
  - Above 1% of fills, the result carries "proxy fills".
- The venue low is used only for the stop in variant A ("proxy stops"). The sensitivity checks the stop on the
  official close only.
- Delistings exit at the last official close. A zero-payoff stress is reported.
- **Warm-up.** The 252-session score, SMA200 and RS ranks are computed only from Databento bars, so no decision is
  made before 2019-04-30. Mongo history is not spliced in for the warm-up: delisted names have none, and splicing
  only the survivors would bring the bias back.
- **Volume.** A venue bar carries that venue's volume only, which understates consolidated volume and so overstates
  `cost_per_side` and the $-volume floor.
  - Where the security identity matches a Mongo ticker, the 50-session dollar volume uses Mongo's consolidated volume.
  - Otherwise it is venue dollar volume × the day's median consolidated/venue ratio over the matched names on the
    same venue. The share of name-days scaled this way is reported.
  - Kell's volume tests (RVOL) are ratios of a name's own volume, so the venue volume is used for them as is.

**Kell signals in confirm.** Production `kell_frame` at commit 6e1ab93 on the adjusted bars:

- the ^SPX market filter, from Mongo closes;
- the RS rank within the PIT universe on each day;
- the RS-line filter on.

## Decision rule (pre-registered)

**Explore gate.** A variant goes to confirm if its explore Sharpe ≥ B0's explore Sharpe. If none does, confirm still
runs B0, K and SPX for the survivorship report, and the result is "no overlay".

**Confirm: a variant V is "automatable" when all four hold.**

1. Sharpe(V) − Sharpe(B0) ≥ 0.10.
2. That difference is significant: a paired stationary block bootstrap of the monthly returns of V and B0, mean block
   6 months, 10,000 draws, one-sided p. Holm across the variants that reached confirm, at 10%.
3. MaxDD(V) ≥ MaxDD(B0) − 2 percentage points. Drawdowns are negative numbers, so V's may be at most 2 pp deeper.
   (A variant that holds more cash, such as A, passes this more easily; condition 1 is the binding one, and the
   average invested share is reported beside it.)
4. Sharpe(V) > Sharpe(SPX buy and hold) over the same months.

**Robustness.** The verdict must also hold under each sensitivity:

- detected splits left as real moves;
- names with linked renames excluded;
- the zero-payoff stress;
- close-only stops (variant A).

**Outcome.**

- If a variant passes, it is the candidate for a paper-trading stage. That stage needs its own reviewed protocol and
  the user's go-ahead; no production change.
- If none passes, the fallback is alerts, in the follow-up spec.
- **Power is reported honestly.** The confirm window is about 79 months. A Sharpe difference of 0.10 is detectable
  only because V and B0 overlap heavily, so their paired returns are highly correlated. The bootstrap half-width of
  the difference is reported. A wide interval is reported as "inconclusive", not as "no effect".

## Reported numbers (every strategy, explore and confirm)

- CAGR, volatility, Sharpe, MaxDD, β and α against ^SPX, and calendar-year returns.
- Turnover per year, cost drag and average invested share.
- Trades per year. For A: the fill rate, meaning the share of selected slots that got a signal.
- The confirm-only results:
  - **The survivorship gap.** B0, the variants and K rerun with today's roster, identity-keyed, on the same Databento
    bars. Each metric is reported PIT minus today's roster.
  - **Audit counts**: unmatched member-days, renames, reuse rulings, proxy fills.

## Non-goals and anti-goals

- No production, alert, order or deploy change.
- No parameter search. Adding variants after seeing confirm results is an anti-goal.
- Prices on or after 2025-12-01 are never read for returns.
- No further data purchase without the user's approval.

## Left to the builder

- **Module layout.** A portfolio engine (`dataminer/pit/_portfolio.py`, pure: daily weights → daily returns with
  costs) and a runner under `examples/pit_data/`.
- **Reuse.** The 2026-12-06 fund-evaluation engine for K. A copy is in `~/miner-data/research/kell_fund/`
  (`fund_eval.py`); it moves into the branch with tests.
- **Calendar.** The trading calendar is Mongo `trade_calendar` (XNYS).
