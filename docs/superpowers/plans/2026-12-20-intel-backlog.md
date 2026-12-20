# Intel: remaining work (2026-12-20)

State: `intel` @ 73a2319243, strict suite 1304 OK (skipped=1). Not deployed.

## Order
1. Codex review of the whole branch; fix Critical and Important findings.
2. GDELT download, replay run, report `docs/superpowers/reports/2026-12-intel-replay.md` (Chinese).
3. R1 deploy: needs the owner's `.env` values and approval, outside 17:00–20:30 ET.
4. Last Epic: WP7.2 Discord bot, WP8.2 offline end-to-end test, minors below.
5. Final Codex review, then R2 deploy (owner approval).

## Replay
Run from `Intel/` with `PYTHONPATH` = `Intel:Detonator:MinerWorkers` of the worktree. Data lives in `~/miner-data/intel-replay/`.
1. `~/miner-data/intel-replay/gentle_fetch.py` writes `points.json`; it resumes from `gdelt-cache/`.
2. `python -m intel.evaluate.replay run --points ~/miner-data/intel-replay/points.json --bars-uri mongodb://127.0.0.1:27017 --bars-db mongogo --out ~/miner-data/intel-replay/out` (bars are read only).
3. Report: mark it "初步结果 (N/30 主题)" if themes are missing. State n, intervals, grid points tried, level caps, and that the per-rule-set fit tables have no embargo. Propose a config diff only if the check half supports it; the owner decides.

## Minors: replay
- The trend steps by calendar day, production by session hour (ratio differs by up to ~0.09).
- The sweep pools both polarities (7 of 30 themes are -1).
- Per-rule-set fit tables are not embargoed; the `break_start` cut drops ~20 sessions of calls.
- t quantile at df 1 is short (11.30, exact 12.71).
- Fade level factor depends on level on days without a share.
- `fetch_all` without `--until` retries forever; replay and production do not share a rate limiter.

## Minors: pipeline
- `record_family` can lose an update when rounds overlap; a catch-up rebuild can leave pre-merge rows.
- Hourly prune needs a `(period, ts)` index.
- A transient GDELT error stores None and is never retried.
- The scoring plan says `hourly_keep_days` 45; the code has 63.
- Heavy item reads need projections; `ann` index; poison-pill counter; Mongo retention; Qdrant size in health.
- Duplicate `story.breaking_*` settings; WP3.2 `title_zh` / `duplicate_of` LLM fields.
- News feed with no entries counts as a failure.
