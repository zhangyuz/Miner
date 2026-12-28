# Intel: remaining work (2026-12-20)

State (2026-12-27): everything built is merged into the local branch `intel`; the reviews are approved. `miner-intel`
and Qdrant run in production, since 2026-12-27 18:52 ET from `709f96489b`. The next image brings full video summaries
and speech recognition; it needs the container's new memory limit (5.5 GB), so recreate it from `compose.yaml`.

## Order
1. Done: Codex review of the whole branch, Critical and Important findings fixed.
2. GDELT download, replay run, report `docs/superpowers/reports/2026-12-intel-replay.md` (Chinese).
3. Done: R1 deploy (2026-12-27).
4. Done: last Epic (WP8.2, WP7.2), the X query id batch, the Epics `intel-ready` and `intel-sources`, and two batches of
   minors (`intel-tail`, `intel-minors`). The minors below are open.
5. Done: Epic YouTube content (full video summaries; speech recognition of videos without subtitles; the minors of
   `intel-sources`). Trial of 2026-12-27: Whisper `small` made 3.4 to 3.8 % character errors against the human subtitles
   of a 20 minute video, in 7 to 11 minutes with at most 2.1 GB; the larger `turbo` was no better on two minutes and
   needed more than 3 GB for the whole video. A summary cost 0.04 to 0.12 USD.
6. Final independent review (our own reviewer), then R2 deploy (owner approval).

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
- X query id: after X's current id is found, an error other than 404 keeps it for the round's other lists. Going back
  to the refused id cannot read them; the new id is remembered only once it has read a list.
- The skip note of a day on which the whole daily chain is down can only say "holiday, or bars very late": the
  calendar has no row for that day either.
- `resend_skip_notes` sends the stored subject and body; a skip-note row written before these fields existed would
  give an empty mail. There are none: the first deployed version had these fields.

## Minors: replay
- The 30 themes and their baskets were chosen in December 2026, knowing what happened. The report must call its result
  a conditional look back, and live results must confirm a threshold before it changes.
- The trend steps by calendar day, production by session hour (ratio differs by up to ~0.09).
- The sweep pools both polarities (7 of 30 themes are -1).
- Per-rule-set fit tables are not embargoed; the `break_start` cut drops ~20 sessions of calls.
- Fade level factor depends on level on days without a share.
- `fetch_all` without `--until` retries forever; replay and production do not share a rate limiter.

## Minors: delivery
- A post that Discord accepted can appear twice when no answer comes back for longer than the few minutes it remembers
  a nonce. Chosen over losing the post.
- A crash between two parts of a long Discord post, or between two receivers of a close mail, is not remembered: the
  first parts are posted again; the next brief leaves the first receiver a gap up to the retry.
- After Discord was off for more than `health.stale_minutes`, switching it on can mail "down" and then "recovered".
- `/search` matches words; search by meaning needs the embedding model, and the container has room for only one.

## Minors: pipeline
- A cashtag names an exchange only from the lists in `ticker_data` (`OTHER_EXCHANGES`, `OTHER_COUNTRIES`), in upper
  case: `$SHOP.tsx` and `$shop:ca` still give the US company.
- `news.fetch_feed`: the total timeout does not cover response headers, so a server that trickles them can hold a
  download until the stage's soft time limit.
- `gdelt_breadth`: an outage that looks like a rejected query for every theme (a 404, or plain text instead of JSON)
  is noted for the first `attention.gdelt_failed_runs_noted` runs only, and its days are stored as None. A second run
  on one day that asks only themes that always fail ends as failed.
- Video summaries: a lost connection books its estimate (about 0.4 USD for the longest transcript) against the daily
  cap, so some hours without a network use up that day's cap; the videos wait for the next day. A video whose answer
  always takes longer than `llm_runtime.timeout_s` fails every round and holds up the older ones until it is 7 days old
  (never seen; the stage's errors would show it).
- Video summaries: "about 0.15 USD" is typical, not a limit: the longest transcript and answer cost about 0.6 USD. The
  daily cap holds, with an overshoot of one request.
- `audio_formats`: a video with several audio tracks names them `233-0`, `233-1`, so `worstaudio` picks a dub. Use
  `233/139/249/worstaudio[language_preference>=5]/worstaudio`.
- Speech recognition: one subtitle error at 3 hours or later is enough to hand a video over (`min_attempts` does not
  count), and a stream that still runs costs a model load before the round finds out.
- `recent_videos` loads the transcript of every video annotated in the window; use `omit=['transcript']`.
- `render_brief` halves every list, breaking news too, when long video points push the mail past its size limit;
  shorten the video points first.
- News: with fewer than about five feeds, a majority that fails while the healthy ones are asked rarely looks like an
  outage until a healthy one is due.
- The `EmailCfg` docstring still says that summaries in `intel_youtube` have no timestamp.
- Speech recognition cuts the audio every `youtube.speech.chunk_minutes` (5), wherever that falls: a word can be lost
  at each cut.
- USTR: the text of an entry begins with its title, the name of the editor and the date.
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
- A node request that ends itself by SIGALRM may look like an unreachable node (ssh exit 255); use a handler that
  exits 1.
- The longer-than-daily check uses the smallest gap; the median gap of sorted rows is sturdier. It should apply to
  DAY requests only.
- A `nodes-state.json` written before 7a3c5e12c6 fails to load with an unclear message.
- A node with ssh but no route to GDELT stays in rotation; run `check-nodes` before each fetch.
