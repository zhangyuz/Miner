# Kell exits: test the book's sell rules on the production signals (design, 2026-12-06)

## Why

The 12-05 test left the entries as they ship: Wedge Pop needs an RS-line high, and EMA
Crossback needs RS in the top 20%. Lift in R is heavy-tailed. The median lift is negative,
so the averages come from a minority of large winners. Exits decide how much of those
winners a trade keeps.

Production uses one exit for both stages:

- the stop is hit intraday;
- a close below EMA20 sells at the next open;
- so does the 30th session.

*Victory in Stock Trading* (Kell 2021, "Stop Loss Placement & Selling") names three ways to
manage a stop that production does not use:

| Book | Text (abridged) |
|---|---|
| Ignition-bar low | "An ignition bar is some sort of wide range bar or heavy volume continuation bar … those daily lows should not be violated … adjust our stops to the low of that bar." |
| Reconfirming price strength | Darvas box: "After resting, when a stock trades back through the highs that initiated the pullback … Stops are raised to below the new pivot low … over and over." |
| 10/20 EMA trail | "Sell when [it] closes below the 10/20 EMA … based on whatever moving average the stock is showing respect for … As a trend extends, price may accelerate and it may be worth moving to a shorter moving average." |

The Wedge Drop (a close back below the 10/20 EMA) almost always fires the same day as
production's trail: in a trade's uptrend EMA10 > EMA20, so a close below EMA20 is a close below
both. It is reported as a diagnostic, not tested as a change.

These were tested before and rejected (12-02): scaling out at the 2nd exhaustion extension
(H2), a breakeven stop after +1R (H3), and Exhaustion Extension as an exit. They are not
repeated.

## Goals, non-goals, anti-goals

- **Goal:** fix the exit rules in this document before any run. For each stage, measure
  whether each rule raises the average net R per trade on the *same* production trades.
  Adopt only the rules that pass.
- **Decision metric (user, 2026-12-06):** average net R per trade. R per holding day,
  holding time, win rate and the share of ≥ 3R trades are reported but do not decide.
  Capital efficiency is judged later, in the portfolio simulation.
- **Non-goal:** entries, filters, position sizing, pyramiding, partial sells, intraday
  entry. Re-testing H2/H3.
- **Anti-goal:** tuning a threshold after seeing results. Every number below is fixed now.
  A rule that fails is reported, not re-tuned.

## Trades under test

The production signals, with the 12-05 definitions `pop_old` and `cb_old`:

- Wedge Pop: RS-line high, ^SPX > SMA200;
- EMA Crossback: RS top 20%, ^SPX > SMA200.

Production entry and initial stop are unchanged:

- entry at the next open, skipped within 0.25 ATR of the stop;
- pop stop = the pop day's low;
- crossback stop = min(low, EMA20) − 0.25 ATR.

The trade set is fixed by one-trade-per-ticker *under the production exit (E0)*: the
trades production would actually take. Every exit rule is applied to exactly these trades.

Universes and periods are as on 12-05:

- `design` (S&P 500 + NDX), `mid` (R1000 ex SPX/NDX/IWM), `explored` (R2000 ex), `fresh`;
- 2000 → last bar; sub-periods 2000–12, 2013–19, 2020–26.

`mid` was read once, for entries. No exit rule was shaped on it.

## Exit rules (fixed here)

Common to all rules:

- **Bars.** Signal bar `i`, entry at `open[i+1]`, trade bars `j = i+1 …`.
- **Knowledge.** A stop change decided from bar `j` takes effect from bar `j+1`. It is known
  only at `j`'s close.
- **Stops only rise.** `stop = max(stop, new)`.
- **Stop fills.** A stop hit on bar `j` fills at `min(stop, open[j])`.
- **Close signals.** A close-based signal on bar `j` sells at `open[j+1]`.
- **Time cap.** The 30-session cap is unchanged.
- **Measures.** EMA, ATR (Wilder 14) and the 50-day average volume are the `kell_frame`
  columns.
- **R.** R is always measured against the *initial* risk `entry − initial stop`, net of the
  12-05 per-side liquidity costs.

| Id | Rule |
|---|---|
| **E0** | Production: initial stop; close < EMA20 → next open; 30-session cap. |
| **E1 ignition-bar stop** | E0, plus: when trade bar `j` is an ignition bar, raise the stop to `low[j]`. Ignition bar = `close[j] > close[j−1]`, close in the upper half of the bar (`clv ≥ 0.5`), and either range `high − low ≥ 1.5 × ATR[j−1]` or volume `≥ 2 ×` the prior 50-session average (the pop's volume threshold). |
| **E2 reconfirmation stop** | E0, plus a Darvas ratchet. `H` = highest high from the signal bar `i` onward, with `h` its bar. A *rest* is ≥ 3 sessions after `h` with no high above `H`. When, after a rest, bar `j` makes a high above `H`, raise the stop to the lowest low of bars `h+1 … j−1` (the pivot low). Then `H`, `h` follow the new highs and the cycle repeats. |
| **E3 adaptive trail** | E0 until the first trade bar with `close ≥ EMA10 + 2 × ATR` (production's extension threshold). From the next bar on, the trail is close < EMA10 (instead of EMA20). The stop is unchanged. |
| **E4 book combined** | E1 + E2 + E3 together. The stop is the max of the E1 and E2 ratchets. |

Diagnostics only (no decision, not in the Holm family):

- **Wedge Drop:** close < min(EMA10, EMA20). Report how many trades exit on a different day
  from E0, and their ΔR.
- **Plain EMA10 trail from entry:** brackets E3.
- **Exit reasons** per rule: stop, ratcheted stop, trail, time.

## Measurement

- **Primary: paired difference.** For each trade, `ΔR = R(rule) − R(E0)`, both net. The mean
  ΔR has standard errors clustered by calendar month. No matched controls are needed, since
  the trades are identical.
- **Complete trades only.** A trade enters the comparison only if it is closed by the last
  bar under E0 *and* under every rule. Trades still open under any rule are dropped from all
  rules, so every rule is compared on the same trades.
- **Realistic check (report only).** Re-apply one-trade-per-ticker under each rule, so a
  shorter exit frees the ticker for later signals. Report mean R, trade count and the total
  R per universe.
- **Per rule × stage × universe:**
  - n, mean R(E0), mean R(rule), ΔR (t);
  - median ΔR; share of trades with ΔR ≠ 0;
  - mean holding sessions; R per holding session;
  - win rate; share of trades ≥ 3R;
  - by sub-period.
- **Cross-check.** For each decision, also report the pooled design+mid ΔR with ticker
  clustering instead of month clustering.

## Adoption rules (fixed here)

Decisions are per stage: the four rules × two stages give **8 decisions**. A rule is
adopted for a stage only if all of these hold:

- mean ΔR > 0 in `design` **and** in `mid`;
- the same sign in at least one of `explored` / `fresh`;
- the pooled design+mid ΔR (month-clustered) has a one-sided p-value that survives Holm
  over the 8 decisions at a family-wise 10%;
- the stage has ≥ 30 `mid` trades whose exit changes (ΔR ≠ 0). Otherwise the result is
  "too few to judge".

If several rules pass for a stage, the one with the largest pooled ΔR is adopted. E4 wins a
tie with its parts only if it is larger. Adoption means a proposal to the user. Production,
the e-mail and tracking change only after the user approves the results.

## Approaches considered

- **Research exit simulator beside production (chosen).**
  - A pure function in `dataminer/swing/_kell_research.py` simulates one trade under a named
    exit rule and returns (gross return, risk, exit bar, reason). It has hermetic tests on
    hand-built bars, one per rule edge.
  - A new `examples/kell_validation/exit_rules.py` loads the trades as `book_rules.py` does.
    A new `exit_analyze.py` applies the decisions.
  - Production `_kell.py` is untouched until a rule is adopted.
- **Exit options on `kell_trade_exits`:** rejected. It puts research branches into the
  function the scanner, e-mail and tracking share.
- **Matched controls (12-05 method):** rejected for this question. The trades are fixed, so a
  paired difference answers it directly with much less noise.

## Constraints

- Read-only production Mongo for research ([[mongo-direct-read-for-research]]). Tests use no
  Mongo.
- No production, deploy or e-mail change without the user's approval of the results.
- Python 3.14 env `miner`; pandas 3.
- The momentum holdout (2025-12..2026-11) is not touched.
- E0 must reproduce `trade_r` / `kell_trade_exits` exactly on every trade. This is checked
  before any rule result is read.

## Left to the builder

Output layout, caching of loaded frames, and numba for the trade loop. Use numba only if a
full run of the four universes takes longer than about 30 minutes.
