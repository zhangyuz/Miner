# Qullamaggie source review — what our breakout rule misses (2026-12-04)

Context: the research program's development run (commit 96fe167) found no stable edge: development tier fail,
confirmatory inconclusive (+2.25R on 38 trades, 25 of 28 months bull), no better than Donchian-20 / RS-trend
controls on daily entries. The user chose not to freeze; the holdout 2025-12..2026-11 stays unused.

Our trades already match his *shape*: win rate 27.9% (he reports ~25% in 2019, ~35% in 2020), median trade -1R,
and the top 2% of trades carry more than all of the net R (median over grid points: 273% of total).

## His own words (qullamaggie.com, Jan 2021 "3 timeless setups"; Nov 2021 "Episodic pivots")

| rule | his words | ours |
|---|---|---|
| scan | top 1–2% on 1, 3, 6-month return | top 1–2% on ANY of 1/3/6 (rs 0.98/0.99) — same |
| prior move | 30–100%+ in the past 1–3 months | impulse ≥ 30% / 50% — same |
| base | 2 weeks–2 months, higher lows, tightening, surfing rising 10/20 SMA | Phase A gates — close |
| entry | ORH of 1/5/60-min; choice = when the breakout becomes obvious; market orders | one fixed ORH per grid point (1/5/30) |
| stop | low of day; never wider than ADR | same (risk check) |
| partial | sell 1/3–1/2 after 3–5 days, **stop to break-even** | sell at day 3–5 if above entry; stop raised to entry — same |
| trail | first CLOSE below 10 or 20 SMA, **"depends on how fast the stock is"** | one fixed SMA per grid point |
| market | "breakouts don't exist in a falling market"; "best time … just after a market pullback"; 10/20 SMA as the guide; "individual/group stock action trumps all" | SPY+QQQ > SMA50 & SPY SMA20 rising (failed Holm) |
| sizing | 0.25–1% risk, positions 10–20% (≤30%) of account; 15–20 positions, 30 = market top | not modelled (per-trade R only) |
| EP | gap ≥ 10%, ADV traded in first 15–20 min, sideways 3–6 months before, triple-digit EPS/sales growth, ORH entry, LOD stop ≤ 1–1.5 ADR | not built |

Since 2023 he says he "pretty much only trades EPs" (stream notes, May 2023).

## Mechanical replications by others

- quant4free (S&P 1500, 2015–2026, daily bars): 2,288 trades, win 37%, PF 1.03; removing the best 10 trades turns
  the total negative; breakeven at ~10 bp/side; best lever = market filter, but a 200-DMA gate *lowered* CAGR
  (missed V-bottoms); improved build still below SPY. Verdict "No-Go"; "the edge is in the wrapper"
  (sizing up in strong markets, hand-picking the cleanest setups, partials).
- Stonks Capital: top-100 ROC universe + SPY > EMA140 gate, 2008–2025, 19% CAGR (rules partly undisclosed);
  a stop wider than 1 ATR worked better; 3-day partials underperformed.
- FinancialWisdom: hindsight case study of top-100 winners; ~60% of the best setups in Jul–Oct 2025.

## Candidate improvements, first principles (each a hypothesis for a NEW pre-registered program)

1. **Exposure follows the market of leaders, not the index** — trade only when breakouts are working: e.g. the
   recent (20-session) mean R of all closed breakouts is positive, or the index 10 SMA > 20 SMA and both rising
   (QQQ), with re-entry allowed right after a pullback. Our SMA50 gate is slow and misses V-bottoms.
2. **Adaptive opening range** (his rule): gap over the pivot → 1-min ORH; breaks in the first 5 min → 5-min;
   else the 60-min ORH. Reduces the 1-min false breaks he names.
3. **Adaptive trail**: 10 SMA for fast names, 20 SMA for slow (speed = ADR or slope), instead of a grid axis.
4. **Episodic pivots** as a separate setup (his current focus): needs gap/volume from minute bars plus an
   earnings date/growth source; minute bars for gap days would have to be bought.
5. **Position-level portfolio**: risk 0.25–1%, cap 20–25% per name, 15–20 names; when concurrent setups pile up
   (≈30), stop adding. The per-trade R test cannot see the "size up when it works" effect others say is the edge.

Risks: every extra axis widens the search; the holdout is single-use, so pick at most 2–3 hypotheses and
pre-register them before any run.

Sources: qullamaggie.com (3 timeless setups; How to master a setup: Episodic Pivots; NASDAQ comparison);
tradingresourcehub.substack.com (Chat With Traders transcript, part 1 notes, stream notes 18 May 2023);
retailtradersrepository.substack.com (streams 41–45); quant4free.com (backtest, stress test, improved);
stonkscapital.substack.com (Modeling Kullamägi part 2); financialwisdomtv.com (top-100 winners case study);
x.com/Qullamaggie/status/1331878176818159617 (risk 0.2–0.5%, ≤20–25% per stock overnight; quoted via search).
