# Intel: remaining work (2026-12-20)

State: the Codex review (eight rounds) is approved and merged into `intel`; suite 1439 run, 1438 OK, 1 skipped. Not
deployed.

## Order
1. Done: Codex review of the whole branch, Critical and Important findings fixed.
2. GDELT download, replay run, report `docs/superpowers/reports/2026-12-intel-replay.md` (Chinese).
3. R1 deploy: needs the owner's `.env` values and approval, outside 17:00–20:30 ET.
4. Done: last Epic (WP8.2, WP7.2), the X query id batch, and the first batch of minors (branch `intel-tail`). The
   minors below are open.
5. Final independent review (our own reviewer), then R2 deploy (owner approval).

## Replay
Run from `Intel/` with `PYTHONPATH` = `Intel:Detonator:MinerWorkers` of the worktree. Data lives in `~/miner-data/intel-replay/`.
1. Points: GDELT's search API refuses most requests (429 even for the first one from a new address), so the themes are
   counted in its Article List files, one static file a minute with each article's title and summary:
   `python -m intel.evaluate.replay articles --raw <existing directory> --counts ~/miner-data/intel-replay/articles-counts
   --out ~/miner-data/intel-replay/points_articles.json`. About 180 GB and 6-10 hours for the whole plan; it needs no
   disk space beyond four days (~600 MB) unless `--keep` leaves the days in `--raw`, so that new keywords can be counted
   without a download. An interrupted run continues where it stopped; about 14 minutes
   without a network end it (five days in a row that cannot be downloaded). Exit code 3 means that GDELT refused: wait
   some hours before the next run. `--wide` writes the points that count the dropped
   keywords too, from the same counts.
   Counts of titles and summaries are lower than the API's, which reads whole articles: use the points of all 30 themes
   from one source. `glp1`, `nuclear` and `ai_compute` are in `points.json` from the API, for comparison only. Themes
   with a handful of articles a day (`optics`, `steel`, `meme_stocks`, `regional_banks`, `deepseek`, `memory`) are
   noisy; the report must say so.
   Look at the days with far fewer English articles than their neighbours before the replay: GDELT had real outages, but
   a wrong 404 would look the same. Delete such a day's file in `--counts`, and in `--raw` with
   `--keep`, and run the command again.
   The other ways stay: `urls` and `import` (answers saved by hand from a browser) and `fetch --nodes`.
   Before the replay, list the days per weekday that the `norm` gate of `gdelt_breadth` drops: English article counts fall
   further at weekends than the API's norm (a Sunday was 0.58 of the next Tuesday, the gate is 0.5 of the 90-day median).
   Another gate needs no new download. The report must also name the themes whose counts are too low for `attn_ratio`
   (likely `optics`, `meme_stocks`, `steel`) or for the fading peak of 20 per 100,000.
2. `python -m intel.evaluate.replay run --points ~/miner-data/intel-replay/points_articles.json --bars-uri mongodb://127.0.0.1:27017 --bars-db mongogo --out ~/miner-data/intel-replay/out` (bars are read only).
3. Report: mark it "初步结果 (N/30 主题)" if themes are missing. State n, intervals, grid points tried, level caps, and that the per-rule-set fit tables have no embargo. Propose a config diff only if the check half supports it; the owner decides.

## Codex review 2026-12-20: accepted or postponed
Accepted, with the reason:
- X: after a long outage a list reads the newest `x.page_limit` (400) tweets and skips older ones. The skip is
  mailed; old tweets are of little use for breaking news, and reading further costs account rate limits.
- LLM caps: spend of a running annotation batch is booked when it is collected, and one synchronous call may pass a
  cap. `annotate.max_in_flight_items` (300) bounds the overshoot: the code's own upper-bound estimate is
  0.0017 USD an item, so at most about 0.51 USD. The Console limit is the hard stop.
- A Claude batch is recorded before it is sent. After a lost reply or a server error its items wait about 3 minutes
  (`request_timeout_s` + 2 minutes) for the batch to appear before they are sent again. One that cannot be told from
  another of the same size keeps its items in flight for `llm_runtime.batch_give_up_hours` (30), then they are sent
  again.
- The close report goes out once the day is scored (near 20:45 ET), not at the spec's 17:30 (owner, 2026-12-27). On a
  holiday, or when the scores never come, it goes out at `after_close.last_run_time` with the last session's lists.
- A crash between the mail server's acceptance and the stored "sent" sends that mail twice. Chosen over losing it.

Postponed (minor):
- X query id: after a switch to B and a twscrape release pinning C, one mail can name B for up to a week.
- X query id: after X's current id is found, an error other than 404 keeps it for the round's other lists. Going back
  to the refused id cannot read them; the new id is remembered only once it has read a list.
- The skip note of a day on which the whole daily chain is down can only say "holiday, or bars very late": the
  calendar has no row for that day either.
- GDELT: a theme whose query always times out or gets a 5xx is asked again on every daily run, and the note goes out
  each day. Count the tries per theme and day, and store None after a few.
- News: a feed that answers for weeks without an entry is only in the info log, so a publisher that stopped goes
  unnoticed. Keep the time each source last had entries and add a note after some days.
- Discord: a URL whose host name is in Chinese is shown as text, not as a link.
- `resend_skip_notes` sends the stored subject and body; a skip-note row written before these fields existed would
  give an empty mail. There are none: the module was never deployed.
- `news.fetch_feed` checks its total deadline only between 64 KiB chunks, so a server that trickles bytes can
  hold a download until the stage's soft time limit.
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
- When only Discord refuses a breaking alert, the email having gone out (updates still reach the mail), the enrich stage still records an error and
  the health mail calls the alert abandoned.
- The video query reads all of `intel_youtube` (with transcripts) on every Discord round; it needs a `published_at`
  index or a projection.
- The bot's heartbeat stays ok while discord.py is reconnecting; a long gateway outage is not reported.
- A post that Discord accepted while both immediate tries lost the answer can appear twice: a later round renders
  breaking alerts anew (new nonce), and other posts come back after 5 minutes, the edge of Discord's window. Chosen
  over losing the post; a nonce from the alert id and part number would narrow it.
- A close mail that only some receivers got before a retry leaves those receivers a gap: the next brief starts at the
  retry, not at the first attempt.
- A breaking alert claimed too late to send is dated when it was found: the next mail lists the old story as breaking,
  it takes one of the unconfirmed alerts allowed per hour, and the LLM sees it as a recent alert for 24 hours.
- `email.max_calls` (10) can cut the day's own calls when a session scored late and the day are scored in one round
  (more than 10 calls in one evening): sort by trade date first and say how many are left out.
- After Discord is switched off, the `discord_bot` stage in `intel_state` stays and is reported stale once.

## Minors: pipeline
- When both the batch create and the batch list fail for hours, 300 held items make every annotate round a skip, so
  "annotate down" is not mailed (only the `max_in_flight_items` note). Fail the round while a submission older than
  its window cannot be settled.
- Cashtags: `$(` still marks a text as code, so "EPS $(1.08)" loses its cashtags. `$AMD.I think`, `$GME.WS`, `$BAC-PL`
  and `$AAPL.O` give nothing instead of the root; `$SHOP.TSX` and `$SHOP:CA` still link to the US listing.
- `record_family` can lose an update when rounds overlap; a catch-up rebuild can leave pre-merge rows.
- The scoring plan says `hourly_keep_days` 45; the code has 63.
- Heavy item reads need projections; `ann` index; poison-pill counter; Mongo retention; Qdrant size in health.
- Duplicate `story.breaking_*` settings; WP3.2 `title_zh` / `duplicate_of` LLM fields.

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
- `replay articles`: an empty or half-written count file (power cut) stops each later run with an error that does not name
  it; a full or unplugged disk ends the run with a traceback; a refusal and an incomplete run both exit with 1.
- `replay articles` tests miss: more than one counting process, `--wide` and `--workers` through the command, the request
  timeout, the count file replaced in one step, a retry after `zlib.error`.
- Stale text: `dropped_keywords` in `replay_data.py`, the help of `run --points`, `norm` of `VolumePoint` in `gdelt.py`.
- `write_points` overwrites the old points file in place, so a full disk can leave half a file (the day counts stay).
- A points file does not say where its counts come from (search API, or Article List, narrow or wide).
- A node request that ends itself by SIGALRM may look like an unreachable node (ssh exit 255); use a handler that
  exits 1.
- The longer-than-daily check uses the smallest gap; the median gap of sorted rows is sturdier. It should apply to
  DAY requests only.
- A `nodes-state.json` written before 7a3c5e12c6 fails to load with an unclear message.
- A node with ssh but no route to GDELT stays in rotation; run `check-nodes` before each fetch.
