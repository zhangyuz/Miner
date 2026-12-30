# TODO

## Daily bars may be stored before they are final (data-finality)

Status: stored history fixed on 2026-12-20, evening signals still open.

- The US daily chain starts at 17:00 ET instead of 16:05.
- `settle_us_daily_bars_task` (07:00 ET, Tue–Sat) overwrites OHLCV of the bars stored on the last
  three evenings with Yahoo's final values and recomputes the averages of changed closes.
- Still open: the scans that run in the evening chain read that evening's preliminary bars, and a
  `wedge_status` computed from them is not recomputed.
- Still open: SPX breadth already stored for a session is not recomputed when a close changes.
- Follow-ups for the settling task: recompute averages per batch, so a crash does not leave them
  missing until the evening chain (and test that they are cleared before the closes are written);
  report failed recomputes; detect rescales under 5% (a 1.05 stock dividend is written a day before
  the evening refresh rescales the rest).
- Follow-up for the split refresh: if Yahoo permanently lacks the session just before a split, the
  refresh is refused every evening and the ticker gets no new bars (ERROR in the log).

**Problem (before the settling task)**

- The chain stores Yahoo's daily bar for the session once the exchange has closed.
- It never re-fetches a stored bar: the next update starts the day after the latest stored
  date, and `ticker_daily_info` has a unique index on (ticker, trade_date, interval).
- A bar fetched too early stays wrong for good, in the live scan and in every later
  backtest.

**Evidence**

On 2026-12-02 we compared about 2000 stored bars (60 S&P 500 names, sessions since
2026-10-15) with Yahoo's current bars, by how long after the close each was stored:

| Stored after the close | Volume / final, median | Volume short by > 5% | Close off by > 5 bp |
|---|---|---|---|
| < 15 min (NDX names at 16:05) | 0.91–0.92 | 60–70% | 3–9% (max 93 bp) |
| 15–30 min | 0.995 | 18% | 1% |
| 30–60 min | 0.997 | 9% | 0% |
| 1–2 h | 0.999 | 0% (only n = 17) | 0% |
| 2–4 h | 1.000 | 13% (n = 90) | 0% |
| next day or later | 1.000 | 0% | ~0% |

- Index bars (^SPX, ^NDX, ^RUT) are worse. Their volume was still 5–60% of final 3–5 h
  after the close. Index volume is not used by any rule.
- What is affected: the Wedge Pop volume test (≥ 2× the 50-day average) and anything
  else built on stored volume. Closes are almost always final, so RSI2 and the EMA
  Crossback are barely affected.

**Options considered**

1. **In-chain refresh.** Add a task after the SPX moving averages and before market
   breadth. It batch re-fetches the last 3 sessions for NDX + SPX with `yf.download` and
   upserts OHLCV only. Moving averages and breadth use closes only, so neither needs
   recomputing. Optionally run the same refresh again at the end of the chain, so the
   stored history is final.
2. **Settle gate.** Poll sentinel tickers until two polls agree, then start the chain;
   every update also re-fetches the last 3 sessions. This was implemented and then
   reverted on the same day (362cef1, fc2468a).
3. **Measure first.** Fetch about 100 names at 16:05, 16:30, 17:00, 17:30 and 18:00, and
   again the next morning as the final value. That shows whether 17:00 alone is enough.

Whichever option is chosen, an upsert path is needed to correct bars already stored
early.

## Publish stk.guru through Cloudflare Tunnel (cloudflare-tunnel)

Status: open, parked on 2026-12-12 at the user's request (not to be implemented yet).

- Serve the live StkGuru site and the minerservice API through a Cloudflare Tunnel, so there is
  no separate local and GitHub Pages version any more.
- Put the market-intelligence page, `/api/v1/intel/*` and the addresses under `OWN_PAGES_ONLY` (tasks, diagnostics,
  watchlist, websocket and the live connection `/ws/`) behind Cloudflare Access (email one-time code, free tier); they
  refuse a tunnel without it, and the public host name must be in `INTEL_ALLOWED_HOSTS`. Everything else stays public.
- **Blocking before the tunnel goes live:** replace the intel tripwire (`exposure_tripwire` in
  `MinerService/minerservice/api/v1/_own_pages.py`, which only checks that the header exists) with Cloudflare
  Access JWT validation (RS256 vs team certs, aud from env).
- See `docs/superpowers/specs/2026-12-12-market-intel-and-site-upgrade-design.md` §2.9.

## US index P/E history follows Gurufocus

Gurufocus recalculates many months at once (seen 2026-12-20: S&P 500 back to 2025-04-30, Nasdaq 100 for years).
- `update_market_pe_task` (hourly) corrects the last 14 days; `resync_us_market_pe_task` (Sunday 06:20 ET) corrects older rows.
- Open: values before 2026-08-03 are still the old ones until the first weekly run or a run by hand.
