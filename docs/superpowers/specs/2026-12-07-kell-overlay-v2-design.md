# Kell overlay — rerun on panel v2 with engine fixes (rev 2)

Date: 2026-12-07. Branch `kell-pit-data` (unmerged). Amends `2026-12-06-kell-portfolio-overlay-design.md` (rev 3);
everything not named here is unchanged (strategies B0/A/B/C/K, N = 20, 40 candidates, 20-session look-back, weight 2,
monthly rebalance, regime filter, the four confirm conditions, Holm at 10%, block 6 / 10,000 draws).

## Why

The user asked (2026-12-07) to fix the backtest-engine defects found by the Codex final review of the overlay and
rerun the validation. The 2026-12-06 verdict ("no overlay": B failed confirm, B0 Sharpe 0.49 vs SPX 0.85) used a panel
with duplicate split events, missing sessions and unlinked renames, and an engine that sized orders from the auction
price it traded at. The frozen v1 files in `~/miner-data/research/kell_overlay/` stay untouched; v2 writes to
`~/miner-data/research/kell_overlay_v2/`.

## Changes

1. **Bounded explore data.** Mongo bars are read with an exclusive upper bound of 2018-05-01 and no loader-wide
   history screen (`frames(end=..., min_bars=0)`); the 252-session history rule applies per decision day.
2. **Orders are fixed before the auction.** At the decision close t the engine turns each target weight into a
   signed share quantity from the close-t marks: target shares = w × 0.99 × equity(close t) / close[t]; the order is
   target − held. The 1% is a cash buffer. At the open of t+1 sells fill first, then buys, both at the open with
   costs, quantities unchanged. Cash may go below zero when the open gaps up; the minimum cash share is reported.
   Entries of A and K (weight 1/n, mid-month) follow the same rule.
3. **Costs from completed sessions.** `cost_per_side` uses the mean consolidated dollar volume (`dv_cons`; explore:
   Mongo close × volume) of the 50 sessions before the fill day, at least 40 present. Otherwise the highest tier
   (`cost_per_side(0)`) is charged and the fill is counted as "conservative cost".
4. **$5 floor.** Confirm uses the traded close (`close_raw`) on the decision day. Explore has no traded prices (Mongo
   history is split-adjusted, so old prices of later winners sit below $5): explore runs **without** the floor. This is
   a protocol change from rev 3, stated in the report.
5. **First decision.** The 12-1 score needs 253 closes. The first decision is the first month-end whose panel index is
   ≥ 252 (2019-05-31); every strategy and ^SPX are measured from the next session to 2025-11-28.
6. **Ranks and roster.** PIT RS ranks use `member_rs_rank` (returns on full histories, ranked among members). The
   today's-roster rerun maps each roster ticker to one series (`edge_run.roster_map`, roster 2026-12-03) and reports the
   unmapped ones.
7. **Sensitivities decide on their own returns.** Each scenario (zero payoff, linked renames excluded, close-only
   stops) reruns every gated variant and B0, re-bootstraps each paired monthly series, applies Holm to the gated family
   and applies all four conditions against that scenario's SPX. Robust = automatable in every scenario. "Detected splits
   left as real moves" equals the main run when the panel has no detected split on an unmatched identity; the runner
   asserts that count from `detected_splits.csv` and states it.
8. **Reported measures over the return window.** Turnover, invested share, cost drag (costs paid / mean equity /
   years), time in cash (sessions with invested share < 5%), minimum cash share, and A's fill rate = filled selected
   slots / selected slots, all over the return window. Proxy fills are counted from executed fills (official open
   flag). Series that end are labelled terminated or truncated (`edge_run.ended_kind`), not "delistings". The
   survivorship gap reports every summary metric.

9. **Codex review 2 fixes (rev 2).** A sell whose stock has no open waits for the next session with one (unless a
   new order for it replaces it). Without the $5 floor a close on the decision day is still required. The fill
   ledger marks open fills (`at_open`); proxy opens = open fills without an official open; close fills count as
   official closes. The report labels "proxy fills" for strategies above 1%. The minimum cash share is also taken
   right after the open fills, marked at the open. K ranks candidates with a missing RS last.

## Rulings (Codex review 2, not changed)

- **Returns use the panel's adjustments.** Panel v2 adjusts splits and also the spin-offs and special dividends
  implied by Mongo's adjusted closes; ordinary dividends are not added back. Confirm returns are price return in
  that sense (rev 3 said "splits only"): a spin-off left unadjusted would book a false loss for the holder.
- **Series that end** are closed at their last close on that day (zero in the zero-payoff scenario). This uses the
  knowledge that the series ends, as every survivorship-free backtest does; the report counts terminated and
  truncated endings, and the renames-excluded scenario bounds the effect of rename links.
- **Explore window** starts with the first month-end decision (2000-01-31), as confirm does; January 2000 is not
  measured.

## Gate and pre-registration

Explore reruns first and writes the write-once `overlay_gate_v2.json`; confirm runs the gated variants. No parameter
changes. A dry run prints counts only (no returns). Results go to `confirm_report_v2.md` and the write-once
`confirm_result_v2.json`, and are compared with v1 in the stage write-up.

## Not changed / out of scope

Stage-1 entry research (Codex findings 11 and 13) is not rerun here. No production change.
