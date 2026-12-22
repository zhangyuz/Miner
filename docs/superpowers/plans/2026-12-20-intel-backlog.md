# Intel: remaining work (2026-12-20)

State: the Codex review (eight rounds) is approved and merged into `intel`; suite 1439 run, 1438 OK, 1 skipped. Not
deployed.

## Order
1. Done: Codex review of the whole branch, Critical and Important findings fixed.
2. GDELT download, replay run, report `docs/superpowers/reports/2026-12-intel-replay.md` (Chinese).
3. R1 deploy: needs the owner's `.env` values and approval, outside 17:00–20:30 ET.
4. Last Epic: WP8.2 offline end-to-end test and WP7.2 Discord bot are built (branch `intel-final`); minors below
   are open.
5. Final Codex review, then R2 deploy (owner approval).

## Replay
Run from `Intel/` with `PYTHONPATH` = `Intel:Detonator:MinerWorkers` of the worktree. Data lives in `~/miner-data/intel-replay/`.
1. `~/miner-data/intel-replay/gentle_fetch.py` writes `points.json`; it resumes from `gdelt-cache/`.
2. `python -m intel.evaluate.replay run --points ~/miner-data/intel-replay/points.json --bars-uri mongodb://127.0.0.1:27017 --bars-db mongogo --out ~/miner-data/intel-replay/out` (bars are read only).
3. Report: mark it "初步结果 (N/30 主题)" if themes are missing. State n, intervals, grid points tried, level caps, and that the per-rule-set fit tables have no embargo. Propose a config diff only if the check half supports it; the owner decides.

## Codex review 2026-12-20: accepted or postponed
Accepted, with the reason:
- X: after a long outage a list reads the newest `x.page_limit` (400) tweets and skips older ones. The skip is
  mailed; old tweets are of little use for breaking news, and reading further costs account rate limits.
- LLM caps: spend of a running annotation batch is booked when it is collected, and one synchronous call may pass a
  cap. `annotate.max_in_flight_items` (300) bounds the overshoot: the code's own upper-bound estimate is
  0.0017 USD an item, so at most about 0.51 USD. The Console limit is the hard stop.
- A batch that Anthropic accepted just before MongoDB failed is sent again (100 items, at most about 0.17 USD). Its id is logged.
- A crash between the mail server's acceptance and the stored "sent" sends that mail twice. Chosen over losing it.

For the owner to decide:
- The close report goes out at 17:30 ET (spec), but the day's bars are usually complete only near 20:31, so its theme
  lists are mostly the previous session's (the headings name the date). The new lists arrive in the 08:30 brief.

Postponed (minor):
- X query id: when X's current id fails with another error than 404, the round keeps it for the next lists.
- X query id: a failed lookup after a refusal and a due weekly check download the table twice in one round.
- X query id: after a switch to B and a twscrape release pinning C, one mail can name B for up to a week.
- X query id: a table that stays unreadable (moved, over 5 MB) is only logged until a retirement fails a round.
- X query id: its health mail is not under `runtime.health_mail_budget_s` (like the settings mail).
- `news.fetch_feed` checks its total deadline only between 64 KiB chunks, so a server that trickles bytes can
  hold a download until the stage's soft time limit.
- Health mail put off by the time budget is stored as a failed attempt although nothing was sent.
- `health._deliver` still returns a "settled" flag that no caller reads.
- Missing boundary tests in `breaking.py`: the update limit and the update window (seven surviving mutants).
- A skip note that a stage reports once is lost if the mail server is down at that moment; errors are not (health
  repeats them). If the whole daily chain is down, the calendar has no row for the day either, and the mail can only
  say "holiday, or bars very late".
- An item whose vector is lost again and again is embedded again each time; there is no limit on the attempts.
- `rs_turn` text: "刚转正" is derived from two measures that can cover different basket members.
- `story_detail` of a merged story shows the old story without its items instead of following `merged_into`.

## Minors: replay
- The 30 themes and their baskets were chosen in December 2026, knowing what happened. The report must call its result
  a conditional look back, and live results must confirm a threshold before it changes.
- The trend steps by calendar day, production by session hour (ratio differs by up to ~0.09).
- The sweep pools both polarities (7 of 30 themes are -1).
- Per-rule-set fit tables are not embargoed; the `break_start` cut drops ~20 sessions of calls.
- t quantile at df 1 is short (11.30, exact 12.71).
- Fade level factor depends on level on days without a share.
- `fetch_all` without `--until` retries forever; replay and production do not share a rate limiter.

## Minors: delivery
- A Discord post longer than 2000 characters goes out as several messages. If a later one fails, the whole post is
  sent again.
- `/search` matches words; search by meaning needs the embedding model, and the container has room for only one.
- A breaking story can merge into an older, more general one; its "首次" time is then the older story's.
- Breaking emails show an X source twice (`x:name · name`).
- When only Discord refuses a breaking alert, the email having gone out (updates still reach the mail), the enrich stage still records an error and
  the health mail calls the alert abandoned.
- The video query reads all of `intel_youtube` (with transcripts) on every Discord round; it needs a `published_at`
  index or a projection.
- The bot's heartbeat stays ok while discord.py is reconnecting; a long gateway outage is not reported.
- A long line split inside a URL can show the rest of that URL unescaped in the next message.
- Chinese text written directly after a URL becomes part of the link.
- `/search` has no time limit and no cap on the number of words.
- A post that Discord accepted while both immediate tries lost the answer can appear twice: a later round renders
  breaking alerts anew (new nonce), and other posts come back after 5 minutes, the edge of Discord's window. Chosen
  over losing the post; a nonce from the alert id and part number would narrow it.
- After Discord is switched off, the `discord_bot` stage in `intel_state` stays and is reported stale once.

## Minors: pipeline
- `record_family` can lose an update when rounds overlap; a catch-up rebuild can leave pre-merge rows.
- Hourly prune needs a `(period, ts)` index.
- A transient GDELT error stores None and is never retried.
- The scoring plan says `hourly_keep_days` 45; the code has 63.
- Heavy item reads need projections; `ann` index; poison-pill counter; Mongo retention; Qdrant size in health.
- Duplicate `story.breaking_*` settings; WP3.2 `title_zh` / `duplicate_of` LLM fields.
- News feed with no entries counts as a failure.

## Replay fetch from several machines

`replay fetch --nodes nodes.json` sends GDELT requests from the listed machines over ssh, one at a time, at one
pace shared by all of them. This machine coordinates; a node needs only `python3` and passwordless ssh.

`nodes.json` (kept outside git): `[{"name": "mac"}, {"name": "v1", "ssh": "user@host"}]`

1. `python -m intel.evaluate.replay check-nodes --nodes nodes.json` tests ssh, python3 and the route to GDELT
   without sending a GDELT request.
2. `python -m intel.evaluate.replay fetch --nodes nodes.json --cache <dir> --out <dir>/points.json
   --min-interval 600 --window-days 1200`

A 429 pauses every node and rests the limited one for 1, 2, then 4 hours. Eight refusals in a row end the fetch.
A 401/403 ends it at once and it stays stopped until someone deletes `nodes-state.json`. Finished themes are cached.

Open minors:
- A node request that ends itself by SIGALRM may look like an unreachable node (ssh exit 255); use a handler that
  exits 1.
- The longer-than-daily check uses the smallest gap; the median gap of sorted rows is sturdier. It should apply to
  DAY requests only.
- A `nodes-state.json` written before 7a3c5e12c6 fails to load with an unclear message.
- A node with ssh but no route to GDELT stays in rotation; run `check-nodes` before each fetch.
