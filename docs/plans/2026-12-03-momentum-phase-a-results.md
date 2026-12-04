# Momentum breakout — Phase A results and verdict

Date: 2026-12-03 · Branch: `feat/momentum-breakout` · Spec: `docs/superpowers/specs/2026-12-02-momentum-breakout-design.md` ·
Plan: `docs/superpowers/plans/2026-12-02-momentum-breakout-phase-a.md`

## Verdict

**VETOED on the train segment** (few_trades, negative_ci, nonpositive_mean, cost_2x, no_gain_vs_rs_trend).
No variant cleared the pre-registered promotion bar (train lo95 > 0), so the registry was **not frozen** and the
validation and final segments were **never run**; they remain untouched for a later phase. Task 12 (watchlist task
and email) is not built.

## What was run

- Snapshot `snapshot-41d95126eeb5.parquet` (sha256 `41d95126…c851`), 3,431 tickers, sample from 2018-05-01
  (first Databento XNAS 1-minute date), 60/20/20 split with a 126-session embargo; train = 2018-05 … 2023-07.
- Entry day resolved from XNAS.ITCH 1-minute bars (97.7% of main-rule trades; the rest fall back to the daily open
  proxy). Databento spend: $43.07 of the $45 approved.
- Registry `experiments.yaml` v3; final run `train-3e9f9ad6d55b4070`, re-run after the final-review fixes (RVOL
  look-ahead removed; minute bars must match the daily bar). orh5, rvol15, qm_combo and regime_off_trigger moved; the first three's earlier
  figures (+0.01, −0.04, +0.14) were optimistic.

## Train results (net R per trade, month-block bootstrap 95% interval)

| rule | mean | lo95 | hi95 | trades | win rate | same-day stop |
|---|---|---|---|---|---|---|
| main (minute entry, fill at Emax) | −0.35 | −0.60 | −0.05 | 131 | 21% | 37% |
| main, 2× costs | −0.40 | −0.63 | −0.11 | 131 | 20% | 37% |
| rs_trend control | −0.29 | −0.45 | −0.08 | 4,525 | 20% | 46% |
| donchian_20 control | −0.56 | −0.61 | −0.51 | 35,331 | 15% | 55% |
| daily_open (daily proxy stop) | −0.89 | −0.97 | −0.80 | 141 | 4% | 90% |
| stop_low (stop at day low) | −0.12 | −0.41 | +0.19 | 119 | 30% | 0% |
| no_reduce | −0.44 | −0.70 | −0.13 | 131 | 15% | 37% |
| trend_sma20 | −0.42 | −0.67 | −0.09 | 131 | 21% | 37% |
| regime_off | −0.28 | −0.56 | +0.06 | 193 | 23% | 38% |
| fill_trigger | −0.20 | −0.54 | +0.20 | 131 | 23% | 37% |
| orh5 | +0.00 | −0.40 | +0.48 | 132 | 25% | 31% |
| orh30 | +0.03 | −0.32 | +0.46 | 102 | 31% | 18% |
| cutoff60 | −0.27 | −0.69 | +0.27 | 97 | 16% | 53% |
| cutoff90 | −0.31 | −0.68 | +0.18 | 107 | 17% | 52% |
| rvol15 | −0.14 | −0.76 | +0.73 | 54 | 17% | 56% |
| regime_off_trigger | −0.14 | −0.50 | +0.28 | 195 | 24% | 39% |
| qm_combo (orh5 + rvol 1.5 + regime off) | +0.06 | −0.61 | +0.92 | 76 | 22% | 50% |

Paired, same resampled months: main − donchian_20 +0.21 [−0.04, +0.50]; main − rs_trend −0.06 [−0.26, +0.12];
orh5 − main +0.36 [+0.11, +0.69]; orh30 − main +0.38 [+0.12, +0.78]; orh5 − fill_trigger +0.22 [−0.02, +0.54];
orh30 − fill_trigger +0.23 [−0.06, +0.66]. Portfolio (main): CAGR −2.2%, max drawdown −12.3%, 121 entries.

## What we learned

1. **The daily proxy was the wrong instrument.** Using the day's open/low as the entry-day stop gave 90% same-day
   stops; resolving the entry day from 1-minute bars cut that to 37% and moved the mean from −0.89R to −0.35R.
2. **Exits are not the problem.** Removing the day-4 reduction or trailing with the 20-day average made things
   worse. The gap is in which setups are taken and when on the day they are entered.
3. **Entry on an opening-range break is the one change with directional evidence**, significantly better than main
   (+0.36 / +0.38R), mostly through fewer same-day stops (37% → 18% for orh30). It is not significantly better than
   simply filling at the trigger price, and on its own it is only break-even.
4. **The edge, where it shows, is two trades.** Without their best two trades orh5 is −0.28R, orh30 −0.20R and
   qm_combo is negative too. That is the shape the method describes (25–30% winners, a few 10–20R outliers), but ~25 trades a
   year cannot tell such a tail from luck.
5. **Time cutoffs hurt and RVOL ≥ 1.5× starves the sample** (55 trades). The index regime filter barely binds; the
   gap-up rule never bound on this sample (no_gap_rule identical to main).
6. **Sample size is structural.** About 25 trades a year against a 300-trade gate means validation and final would
   be vetoed for `few_trades` whatever the edge. About 16 variants have now been tried on train, so any future pass
   needs a multiple-testing discount.

## Known limits (unchanged from the report cover)

Survivorship bias before 2025-03-18 (today's index names); dividend-adjusted source restored to raw per fetch time;
no earnings filter; Nasdaq-venue minute bars only (RVOL baseline is Nasdaq-venue daily volume for that reason);
spread, quote age and 15 s cancel untested; portfolio liquidity cap and half-day sessions not applied.

## Suggested Phase B starting points (not decided)

- Widen the setup definition (prior-move percentile, base length and tightness) to reach 100+ trades a year before
  testing entries again; keep the ORH entry as the leading entry candidate.
- A point-in-time universe, to remove survivorship bias.
- Keep validation and final untouched until a rule clears train under a pre-registered bar.
