# Market Intel Collection (P1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Continuously collect tweets from configured X lists, new videos (with transcripts) from configured YouTube channels, and headlines from configured news RSS feeds into Mongo, in a separate `miner-intel` container, with an email alert when a collector is down for too long.

**Architecture:** New uv workspace package `Intel/` (package `intel`) with one module per collector (`x`, `news`, `youtube`), a shared store, a source-config module with a CLI, and a health module. Celery tasks run on a new `intel` queue; the `miner-intel` container runs that queue's worker **and its own beat** (only intel schedules), so nothing in `minerservice` imports `intel`. Everything is configuration in the Mongo collection `intel_source`; burner-account cookies live in `Deploy/.env`.

**Tech Stack:** Python 3.12 (containers), mongoengine/pymongo, Celery, twscrape 0.21.1, youtube-transcript-api 1.2.6, feedparser 6.0.14, requests.

**Spec:** `docs/superpowers/specs/2026-12-12-market-intel-and-site-upgrade-design.md` §2.1–2.4a, §2.7, §2.9 (P1 only; analysis, summaries, Gemini, delivery, API are P2/P3).

## Global Constraints

- No paid data service of any kind (spec §2.1). Never call a paid Databento API.
- X: burner accounts only, read-only (no posting, liking, following); **never the user's main account** (§2.3).
- Never read `Deploy/.env`, `~/.config/databento/key` or any secret; never print cookies or passwords. The user adds the env lines themselves.
- Intel raw text and the X list membership never go into the public repo or the GitHub Pages export (§2.2, §2.9): no seed data with list IDs or accounts in code; YouTube channels and X lists are added at deploy time with the CLI.
- A collector failure must not affect other Miner tasks: own queue, own container, failures only alert (§2.2).
- Tests never touch production Mongo (port 27017) or Redis, and never the network. Test Mongo: `DATAMINER_TEST_MONGO_URI`, default `mongodb://127.0.0.1:27028` (container `miner-mcp-test-mongo`); refuse port 27017.
- Run tests with `cd Intel/test && PYTHON=/Users/yuz/bin/conda/envs/miner/bin/python ./run.sh <module>`; never `run.sh` without a module.
- All stored datetimes are naive UTC. Celery's timezone is `America/Toronto` (= ET); crontabs below are ET.
- Tweet IDs compare as integers, never as strings.
- Production writes and deploys need the user's explicit approval; deploy window rule does not apply to `miner-intel` alone (§2.7), but a full `deploy.sh` run rebuilds every service, so it does apply to that.
- Schedules (spec §2.3, §2.4, plus my calls for RSS and health): X every 3 min 04:00–19:59 ET Mon–Fri, every 10 min otherwise; news RSS every 5 min; YouTube every 30 min; health check every 10 min. US market holidays are treated as weekdays (accepted).
- Alert thresholds: X 30 min (spec), news 30 min, YouTube 90 min (three missed rounds). One email per outage and one on recovery, to `INTEL_MAIL_RECEIVERS` only (spec §2.6: user only).

## Decisions this plan makes (beyond the spec)

- X list IDs live in `intel_source` (added with the CLI), not in the env file as spec §2.7 says: §2.3 asks for lists as runtime configuration with an enabled flag, and Mongo is private too. The env file keeps only the burner cookies.
- "账户清单从 X 列表自动同步" is done by registering every author seen in a list timeline as an `x_account` source (twscrape has no list-members call); flags are never overwritten.
- New collection `intel_state` for collector health (not in the spec's list).
- News RSS every 5 min; health check every 10 min; worker concurrency 1 (rounds never overlap; YouTube transcribes at most 5 videos per round to keep the queue short).
- P1 stores transcripts only; video summaries and the Gemini fallback for videos without transcripts are P2.
- Source management in P1 is the CLI; MCP tools and Discord `/source` commands come in P3.

## User prerequisites (block only the X part of Task 7)

1. Register 2–3 X burner accounts; log each in once in a browser; copy the `auth_token` and `ct0` cookies.
2. Add to `Deploy/.env` (the user edits it; we never read it):
   `INTEL_X_ACCOUNTS=[{"username":"...","cookies":"auth_token=...; ct0=..."}, ...]` and `INTEL_MAIL_RECEIVERS=<own address>`.
3. Make the X list(s) public (private lists are unreadable for burners, spec §2.3), or give a public test list first; give the list IDs in the chat (they go into Mongo, not the repo).

## Review Focus

1. An enabled X list whose timeline comes back empty (list private, burner suspended or logged out) → the round reports that list as failed, so the 30-minute alert fires; "nothing new" (only already-stored tweets) is success. (Task 3 `test_empty_timeline_fails_the_list_but_not_the_others`)
2. No usable burner account → twscrape must fail fast (`raise_when_no_account=True`), not wait forever and block the queue. (Task 3 `test_make_api_fails_fast_without_accounts`)
3. The same tweet arriving from two lists, or first as a quoted/retweeted original and later on its own → one `intel_item`, `list_ids` merged, first stored text kept. (Task 1 `test_save_items_dedups_and_merges_list_ids`)
4. A video without a transcript yet (live, premiere, captions still processing) stays `pending` and is retried; after 24 h it becomes `no_transcript` (for P2's Gemini fallback); when YouTube blocks our IP the round stops without counting attempts. (Task 5 tests)
5. A news feed that is down or malformed, or items without `guid`/`pubDate` → that feed is skipped with an error, the others still run; items fall back to the link as identity and fetch time as date. (Task 4 tests)

---

### Task 1: `Intel` package, models, store, test-DB helper, `intel` queue

**Files:**
- Create: `Intel/pyproject.toml`, `Intel/README.md`, `Intel/intel/__init__.py`, `Intel/intel/_version.py`, `Intel/intel/models.py`, `Intel/intel/store.py`
- Create: `Intel/test/run.sh` (copy of `MarketBreadth/test/run.sh`, unchanged), `Intel/test/_intel_testdb.py`, `Intel/test/test_store.py`
- Modify: `pyproject.toml` (root: dependency `intel`, `[tool.uv.sources] intel = { workspace = true }`, member `"Intel"`), `uv.lock` (`uv lock`), `MinerWorkers/minerworkers/celeryconfig.py`

**Interfaces:**
- Produces (`intel.models`, mongoengine `Document`s, collection names fixed):
  - `IntelSource` → `intel_source`: `key` (unique; `xlist:<id>`, `x:<username lowercased>`, `yt:<channel_id>`, `rss:<slug>`), `kind` ∈ `x_list|x_account|youtube|rss`, `name`, `url=''`, `enabled=True`, `flash=False` (快讯源), `languages: list[str]=[]`, `cursor: str|None` (X lists: newest tweet id stored), `added_at`.
  - `IntelItem` → `intel_item`: `item_id` (unique; `x:<tweet id>`, `yt:<video id>`, `rss:<sha1 hex of guid or link>`), `kind` ∈ `tweet|video|news`, `source_key`, `author`, `published_at`, `text`, `url`, `links: list[str]`, `media: list[str]`, `quoted_id`, `retweeted_id`, `reply_to_id` (item ids or None), `list_ids: list[str]`, `lang`, `fetched_at`. Indexes: `item_id` unique, `-published_at`, `(kind, -published_at)`.
  - `IntelYoutube` → `intel_youtube`: `video_id` unique, `channel_id`, `title`, `description`, `url`, `published_at`, `status` ∈ `pending|transcribed|no_transcript` (default `pending`), `transcript`, `transcript_lang`, `transcript_generated: bool`, `attempts=0`, `last_attempt_at`, `last_error`.
  - `IntelState` → `intel_state`: `collector` unique ∈ `x|news|youtube`, `last_ok_at`, `last_error`, `last_error_at`, `alerted=False`.
- Produces (`intel.store`):
  - `@dataclass RoundResult: ok: bool = True; saved: int = 0; errors: list[str] = field(default_factory=list)` with `fail(msg)` appending and setting `ok=False`.
  - `save_items(items: list[dict]) -> int` — bulk upsert by `item_id`: every field except `list_ids` via `$setOnInsert`, `list_ids` via `$addToSet {$each}`; returns the number newly inserted.
  - `upsert_x_authors(usernames: Iterable[str]) -> int` — creates missing `x:<lower>` `x_account` sources (`name` = username as given); never changes an existing source's `enabled`/`flash`.
- Produces (tests): `_intel_testdb.IntelDbTestCase(unittest.TestCase)` — skips unless the test Mongo answers; refuses port 27017; `setUp` connects mongoengine to a fresh `minertest_<uuid>` db and ensures indexes for all four models; `tearDown` drops it, closes and disconnects.

- [ ] **Step 1: Package skeleton.** `Intel/pyproject.toml` mirrors `MarketBreadth/pyproject.toml` (name `intel`, packages `intel*`) with dependencies `detonator`, `minerworkers`, `mongoengine`, `pymongo`, `requests`, `feedparser>=6.0.14`, `twscrape==0.21.1`, `youtube-transcript-api==1.2.6`. Add the workspace entries to the root `pyproject.toml`, run `uv lock`, add `Queue('intel')` and route `'intel.tasks.*': {'queue': 'intel'}` in `celeryconfig.py`. Install the three new libraries into the local conda env `miner` for tests.
- [ ] **Step 2: Write the failing tests** in `test_store.py` (`IntelDbTestCase`):
  - `test_save_items_dedups_and_merges_list_ids`: save `x:1` with `list_ids=['L1']`, text `'a'`; save `x:1` again with `list_ids=['L2']`, text `'b'` → returns 1 then 0; one document; `list_ids == ['L1','L2']`; `text == 'a'`.
  - `test_save_items_empty_is_noop`: `save_items([]) == 0`.
  - `test_upsert_x_authors_keeps_flags`: existing `x:reuters` with `flash=True, enabled=False`; `upsert_x_authors(['Reuters', 'NewGuy'])` returns 1; `x:reuters` still `flash=True, enabled=False`; `x:newguy` exists with `enabled=True, flash=False, name='NewGuy'`.
- [ ] **Step 3: Run** `./run.sh test_store` → Expected: ERROR (no module `intel.store`).
- [ ] **Step 4: Implement** `models.py`, `store.py`, `_intel_testdb.py`.
- [ ] **Step 5: Run** `./run.sh test_store` → Expected: 3 OK.
- [ ] **Step 6: Commit** `feat(intel): package, models and item store`.

### Task 2: Source configuration and CLI

**Files:** Create `Intel/intel/sources.py` (also the CLI: `python -m intel.sources`); Test `Intel/test/test_sources.py`

**Interfaces:**
- Consumes: `IntelSource`.
- Produces (`intel.sources`):
  - `DEFAULT_RSS: dict[str, str]` — exactly these (verified 2026-12-13, all return current items):
    `cnbc_top` https://www.cnbc.com/id/100003114/device/rss/rss.html ·
    `cnbc_markets` https://www.cnbc.com/id/20910258/device/rss/rss.html ·
    `marketwatch_top` https://feeds.content.dowjones.io/public/rss/mw_topstories ·
    `wsj_markets` https://feeds.content.dowjones.io/public/rss/RSSMarketsMain ·
    `ft_markets` https://www.ft.com/markets?format=rss ·
    `bloomberg_markets` https://feeds.bloomberg.com/markets/news.rss ·
    `bloomberg_economics` https://feeds.bloomberg.com/economics/news.rss ·
    `reuters_markets` https://news.google.com/rss/search?q=site:reuters.com/markets+when:1d&hl=en-US&gl=US&ceid=US:en ·
    `reuters_business` https://news.google.com/rss/search?q=site:reuters.com/business+when:1d&hl=en-US&gl=US&ceid=US:en
  - `LANGUAGES = {'zh': ['zh-Hans', 'zh-CN', 'zh', 'zh-Hant', 'zh-TW', 'en'], 'en': ['en', 'en-US', 'en-GB']}`
  - `parse_channel_id(html: str) -> str | None` — from `<link rel="canonical" href="https://www.youtube.com/channel/UC…">` (`UC` + 22 chars of `[A-Za-z0-9_-]`).
  - `resolve_youtube_channel(handle: str) -> str` — GET `https://www.youtube.com/@<handle without @>` with a desktop browser User-Agent, timeout 20 s; raises `ValueError` if no id.
  - `add_source(kind: str, ident: str, name: str, url: str = '', flash: bool = False, languages: list[str] | None = None) -> IntelSource` — idempotent by key; re-adding updates `name`/`url`/`languages` but never `enabled`/`flash`.
  - `set_enabled(key: str, enabled: bool) -> bool`, `set_flash(key: str, flash: bool) -> bool` — False if the key does not exist.
  - `enabled_sources(kind: str) -> list[IntelSource]` — ordered by `added_at`.
  - CLI: `python -m intel.sources list | seed-rss | add-xlist <id> <name> | add-youtube <@handle> [--lang zh|en] | add-rss <slug> <url> [--no-flash] | enable <key> | disable <key> | flag <key> | unflag <key>`. RSS sources default to `flash=True` (spec §2.4a: news feeds are 快讯源). Uses `make_db_connection()` (env decides the DB).

- [ ] **Step 1: Failing tests** (`test_sources.py`; DB tests use `IntelDbTestCase`):
  - `test_parse_channel_id`: html containing `<link rel="canonical" href="https://www.youtube.com/channel/UCcQYrNiWlG7XQyooF4-b0iA">` → `'UCcQYrNiWlG7XQyooF4-b0iA'`; html without it → `None`.
  - `test_add_source_is_idempotent_and_keeps_flags`: add rss `cnbc_top` (flash True), `set_enabled('rss:cnbc_top', False)`, add again with a new url → one doc, `enabled=False`, `flash=True`, url updated.
  - `test_enabled_sources_filters_kind_and_enabled`: two youtube, one disabled, one rss → `enabled_sources('youtube')` has one.
  - `test_seed_rss_adds_every_default_once`: run the `seed-rss` command function twice → `len(DEFAULT_RSS)` rss sources, all `flash=True`.
  - `test_set_flash_unknown_key_returns_false`.
- [ ] **Step 2: Run** `./run.sh test_sources` → Expected: ERROR (no module).
- [ ] **Step 3: Implement** `sources.py` (CLI with `argparse`, command functions callable from tests).
- [ ] **Step 4: Run** → Expected: 5 OK.
- [ ] **Step 5: Commit** `feat(intel): source configuration and CLI`.

### Task 3: X list collector

**Files:** Create `Intel/intel/x.py`; Test `Intel/test/test_x.py`

**Interfaces:**
- Consumes: `save_items`, `upsert_x_authors`, `RoundResult`, `enabled_sources('x_list')`, `IntelSource.cursor`.
- Produces (`intel.x`):
  - `tweet_to_items(tweet, list_id: str) -> list[dict]` — `tweet` is a twscrape `Tweet` (fields used: `id`, `url`, `date`, `user.username`, `lang`, `rawContent`, `links[].url`, `media.photos[].url`, `media.videos` thumbnails ignored, `quotedTweet`, `retweetedTweet`, `inReplyToTweetId`). Returns the tweet's item first, then items for its quoted and retweeted originals (recursively one level), each with `kind='tweet'`, `source_key='x:<username lower>'`, `list_ids=[list_id]`, `published_at` = tweet date as naive UTC, `fetched_at` = now naive UTC.
  - `async collect_list(api, list_id: str, cursor: str | None, max_tweets: int = 400) -> tuple[list, int, str | None]` — iterates `api.list_timeline(int(list_id), limit=max_tweets)`; stops at the first tweet with `int(id) <= int(cursor)`; returns (new tweets newest first, number of tweets seen including the stopping one, newest id as str or the old cursor).
  - `async run_x_round(api, jitter: bool = True) -> RoundResult` — if `jitter`, sleep `random.uniform(0, 20)` s first and `random.uniform(2, 6)` s between lists. Per enabled `x_list` source: collect; `seen == 0` → `result.fail(f'{key}: empty timeline')`; else save items (all tweets' items), `upsert_x_authors`, then set the source's `cursor` (only after the save succeeds). Any exception on one list → `fail(f'{key}: {exc!r}')` and continue with the next list. No enabled lists → `ok=True, saved=0`.
  - Account rotation and cool-down after errors (spec §2.3) are twscrape's account pool: it rotates accounts per request and locks an account until its rate-limit reset or marks it inactive on auth errors. We add no second mechanism.
  - `make_api(db_file: str | None = None) -> twscrape.API` — `db_file` defaults to env `INTEL_TWSCRAPE_DB` or `~/intel/accounts.db`; `API(db_file, raise_when_no_account=True)`.
  - `async ensure_accounts(api, raw: str) -> int` — `raw` is the JSON of env `INTEL_X_ACCOUNTS`; for each `{"username","cookies"}` call `api.pool.add_account_cookies(username, cookies)`; returns count; empty/blank `raw` → 0; never logs cookies.

- [ ] **Step 1: Failing tests** (fakes: `SimpleNamespace` tweets shaped like twscrape's; `FakeApi.list_timeline` is an async generator over a fixed list and counts how many it yielded):
  - `test_tweet_to_items_maps_fields_and_originals`: a retweet (id 300) of tweet 200 that quotes 100 → items `x:300`, `x:200`, `x:100`; `x:300.retweeted_id == 'x:200'`; `x:200.quoted_id == 'x:100'`; links/media/author/`published_at` (naive UTC) mapped; `list_ids == ['L1']`.
  - `test_collect_stops_at_cursor_comparing_ints`: timeline ids `[1000, 999, 998]`, cursor `'999'` → new `[1000]`, seen 2, newest `'1000'` and the fake yielded only 2 (string comparison would have stopped wrongly or not at all).
  - `test_collect_first_run_without_cursor_reads_up_to_max`: 5 tweets, `max_tweets=3` passed through as `limit` → 3 new.
  - DB (`IntelDbTestCase`): `test_round_saves_new_tweets_and_advances_cursor`: list `L1` cursor `'10'`, timeline `[12, 11, 10]` → saved 2, cursor `'12'`, authors upserted.
  - `test_empty_timeline_fails_the_list_but_not_the_others`: lists `L1` (empty) and `L2` (one new tweet) → `ok False`, errors mention `xlist:L1`, `L2` saved and its cursor advanced.
  - `test_list_exception_does_not_advance_cursor`: timeline raises after yielding one tweet → cursor unchanged, `ok False`.
  - `test_make_api_fails_fast_without_accounts`: `make_api(tmp file)` → `api.pool` has `raise_when_no_account` true (no network).
  - `test_ensure_accounts_parses_env_json`: fake pool records calls; two accounts → 2 calls; `''` → 0.
- [ ] **Step 2: Run** `./run.sh test_x` → Expected: ERROR (no module).
- [ ] **Step 3: Implement** `x.py`.
- [ ] **Step 4: Run** → Expected: 8 OK.
- [ ] **Step 5: Commit** `feat(intel): X list collector`.

### Task 4: News RSS collector

**Files:** Create `Intel/intel/news.py`; Test `Intel/test/test_news.py`

**Interfaces:**
- Consumes: `save_items`, `RoundResult`, `enabled_sources('rss')`.
- Produces (`intel.news`):
  - `fetch_feed(url: str) -> bytes` — `requests.get` with a desktop browser User-Agent, timeout 20 s, `raise_for_status()`. (Also used by Task 5.)
  - `parse_feed(xml: bytes | str, source_key: str, author: str, now: datetime) -> list[dict]` — `feedparser.parse`; raises `ValueError` if the feed is `bozo` **and** has no entries. Per entry: `item_id = 'rss:' + sha1(entry.id or entry.link)`; skip entries with neither; `text` = title, plus `'\n' + summary` with HTML tags stripped when a summary exists; `url` = link; `published_at` = `published_parsed` (or `updated_parsed`) as naive UTC, else `now`; `kind='news'`.
  - `run_news_round(fetch=fetch_feed, now: datetime | None = None) -> RoundResult` — each enabled rss source independently; failure → `fail(f'{key}: {exc!r}')`, continue.

- [ ] **Step 1: Failing tests** (XML fixtures as strings in the test file):
  - `test_parse_rss_item_fields`: one RSS 2.0 item with guid, pubDate `Sun, 13 Dec 2026 13:41:00 GMT`, title, `<description><p>Body</p></description>` → `item_id` = `'rss:' + sha1(guid)`, `published_at == datetime(2026,12,13,13,41)`, `text == 'Title\nBody'`.
  - `test_parse_item_without_guid_or_date_uses_link_and_now`.
  - `test_parse_garbage_raises`: `b'<html>nope'` → `ValueError`.
  - DB: `test_round_continues_after_a_failing_feed`: two rss sources, fetch raises for the first → `ok False`, error names the first key, the second's items saved.
  - DB: `test_round_twice_saves_nothing_new`: same fixture twice → saved n then 0.
- [ ] **Step 2: Run** `./run.sh test_news` → Expected: ERROR.
- [ ] **Step 3: Implement** `news.py`.
- [ ] **Step 4: Run** → Expected: 5 OK.
- [ ] **Step 5: Commit** `feat(intel): news RSS collector`.

### Task 5: YouTube collector (new videos + transcripts)

**Files:** Create `Intel/intel/youtube.py`; Test `Intel/test/test_youtube.py`

**Interfaces:**
- Consumes: `fetch_feed` (Task 4), `save_items`, `RoundResult`, `enabled_sources('youtube')`, `IntelYoutube`, `LANGUAGES`.
- Produces (`intel.youtube`):
  - `FEED_URL = 'https://www.youtube.com/feeds/videos.xml?channel_id={}'`
  - `parse_channel_feed(xml: bytes | str) -> list[dict]` — per entry: `video_id` (`yt_videoid`), `channel_id` (`yt_channelid`), `title`, `description` (`media_description`, '' if absent), `url` (link), `published_at` (naive UTC).
  - `poll_channels(fetch=fetch_feed) -> RoundResult` — for each enabled youtube source: parse; insert missing `IntelYoutube` (`pending`) and an `IntelItem` (`kind='video'`, `item_id='yt:<id>'`, `source_key=<source key>`, `author=<source name>`, `text = title + '\n' + description`). Per-channel failures continue.
  - `fetch_transcript(video_id: str, languages: list[str]) -> tuple[str, str, bool]` — `YouTubeTranscriptApi().list(video_id).find_transcript(languages).fetch()`; returns (snippet texts joined by `'\n'`, `language_code`, `is_generated`).
  - `transcribe_pending(now: datetime, fetch=fetch_transcript, limit: int = 5) -> RoundResult` — oldest `pending` first, at most `limit`. Success → `transcribed` with text/lang/generated. `RequestBlocked` (incl. `IpBlocked`) → `fail('youtube blocked')`, stop the round, no attempt counted. Any other `CouldNotRetrieveTranscript` → `attempts += 1`, `last_error`, `last_attempt_at = now`; if `now - published_at > 24 h` → `no_transcript`. Languages come from the video's channel source (`LANGUAGES['zh']` when empty).
  - `run_youtube_round(now: datetime | None = None) -> RoundResult` — poll, then transcribe; merged result.

- [ ] **Step 1: Failing tests** (feed fixture: a trimmed copy of a real Atom feed entry with `yt:videoId`, `yt:channelId`, `media:group/media:description`):
  - `test_parse_channel_feed_fields`.
  - DB: `test_poll_adds_each_video_once`: poll twice → 1 `IntelYoutube` pending, 1 `IntelItem` `yt:<id>`.
  - DB: `test_transcript_success_marks_transcribed`: fake fetch → `('line1\nline2', 'zh-Hans', False)` stored.
  - DB: `test_missing_transcript_stays_pending_then_gives_up_after_24h`: fake raises `NoTranscriptFound`-like `CouldNotRetrieveTranscript` subclass; at published+1h → pending, attempts 1; at published+25h → `no_transcript`.
  - DB: `test_blocked_stops_round_without_counting`: two pending, fake raises `IpBlocked` → `ok False`, fake called once, both attempts 0.
  - DB: `test_transcribe_uses_channel_languages`: channel source with `LANGUAGES['en']` → fake receives that list.
- [ ] **Step 2: Run** `./run.sh test_youtube` → Expected: ERROR.
- [ ] **Step 3: Implement** `youtube.py` (construct the library's exceptions in tests through their real classes; check each constructor's signature in 1.2.6 before using it).
- [ ] **Step 4: Run** → Expected: 6 OK.
- [ ] **Step 5: Commit** `feat(intel): YouTube new videos and transcripts`.

### Task 6: Health alerts, Celery tasks and schedules

**Files:** Create `Detonator/detonator/_mail.py` (export from `detonator/__init__.py`), `Intel/intel/health.py`, `Intel/intel/tasks.py`; Modify `Intel/intel/__init__.py`; Test `Intel/test/test_health.py`, `Intel/test/test_tasks.py`

**Interfaces:**
- Produces (`detonator`): `send_plain_email(subject: str, body: str, receivers: list[str]) -> bool` — Gmail SMTP_SSL like `minerservice.utils.send_email`, credentials from env `MAIL_SENDER`/`MAIL_SENDER_PWD`; returns False (no network) when credentials or receivers are missing. `env_list(name: str) -> list[str]` — comma-separated env var, blanks dropped.
- Produces (`intel.health`):
  - `THRESHOLDS = {'x': timedelta(minutes=30), 'news': timedelta(minutes=30), 'youtube': timedelta(minutes=90)}`; `COLLECTOR_KIND = {'x': 'x_list', 'news': 'rss', 'youtube': 'youtube'}`.
  - `record_round(collector: str, result: RoundResult, now: datetime) -> None` — ok → `last_ok_at = now`; else `last_error`, `last_error_at`. Upsert `IntelState`.
  - `check_health(now: datetime, send=send_plain_email) -> list[str]` — for each collector with ≥1 enabled source of its kind: down when `last_error_at` is set and (`last_ok_at` is None or `now - last_ok_at > threshold`) and the latest error is newer than the latest ok. Down and not `alerted` → one email (subject `Intel: <collector> collector down`, body: last ok time, last error), `alerted=True`. Up and `alerted` → one recovery email, `alerted=False`. Receivers `env_list('INTEL_MAIL_RECEIVERS')`; returns the subjects sent.
- Produces (`intel.tasks`): `collect_x_task`, `collect_news_task`, `collect_youtube_task`, `check_intel_health_task` (Celery tasks on `minerworkers.app`; each runs its round — X via `asyncio.run` with `make_api()` + `ensure_accounts(api, os.environ.get('INTEL_X_ACCOUNTS',''))` — then `record_round`, returns `result.ok`). `SCHEDULES: list[tuple[str, crontab, Task, int]]` (name, schedule, task, expires seconds):
  `intel-x-intraday` `crontab(minute='*/3', hour='4-19', day_of_week='mon-fri')` 150 ·
  `intel-x-offhours` `crontab(minute='*/10', hour='0-3,20-23', day_of_week='mon-fri')` 540 ·
  `intel-x-weekend` `crontab(minute='*/10', day_of_week='sat,sun')` 540 ·
  `intel-news` `crontab(minute='*/5')` 240 ·
  `intel-youtube` `crontab(minute='*/30')` 1500 ·
  `intel-health` `crontab(minute='*/10')` 540.
  `intel/__init__.py` exposes `app` and connects `setup_periodic_tasks` (`app.on_after_configure`) that adds `SCHEDULES` only when `is_prod()`.

- [ ] **Step 1: Failing tests:**
  - `test_health.py` (DB; `send` is a recording fake; one enabled source per kind): `test_alerts_once_after_threshold` (ok at 10:00, errors 10:05–10:40; check at 10:20 → nothing; 10:35 → one x alert; 10:40 → nothing more); `test_recovery_mail_once`; `test_no_alert_without_enabled_sources`; `test_youtube_uses_90_minutes`; `test_missing_receivers_does_not_mark_alerted` (`send` returns False → `alerted` stays False so it retries).
  - `test_tasks.py` (no DB): `test_every_weekday_hour_has_exactly_one_x_schedule` (for each `dow` 0–6 and hour 0–23 exactly one `intel-x-*` crontab's `hour` and `day_of_week` contain it; Celery `crontab.day_of_week` uses 0 = Sunday); `test_intraday_is_every_three_minutes` (`minute == set(range(0, 60, 3))` and `hour == set(range(4, 20))`); `test_intel_tasks_route_to_intel_queue` (`app.amqp.router.route({}, 'intel.tasks.collect_x_task')['queue'].name == 'intel'`); `test_send_plain_email_without_credentials_returns_false` (env cleared, `smtplib.SMTP_SSL` patched to fail if called).
- [ ] **Step 2: Run** `./run.sh test_health test_tasks` → Expected: ERROR.
- [ ] **Step 3: Implement** `_mail.py`, `health.py`, `tasks.py`, `__init__.py` wiring.
- [ ] **Step 4: Run** `./run.sh test_store test_sources test_x test_news test_youtube test_health test_tasks` → Expected: all OK.
- [ ] **Step 5: Commit** `feat(intel): health alerts, tasks and schedules`.

### Task 7: `miner-intel` container, local smoke, production rollout

**Files:** Create `Deploy/intel/Dockerfile`, `Deploy/intel/docker_entry.sh`; Modify `Deploy/compose.yaml`, `Deploy/deploy.sh`, `Intel/README.md`

**Interfaces:**
- Consumes: everything above; CLI from Task 2.
- Produces: container `miner-intel` (service `intel`).

- [ ] **Step 1: Container.** `Dockerfile` like `Deploy/mcp/Dockerfile` (no Chrome): `uv pip install /miner_release/Detonator /miner_release/MinerWorkers /miner_release/Intel`. `docker_entry.sh` like `Deploy/browserscraper/docker_entry.sh` but: `mkdir -p ~/intel`; worker `celery --app=intel worker -Q intel --concurrency=1 --hostname=celery@miner-intel --logfile ~/intel/worker.log --detach`; beat `celery --app=intel beat -s ~/intel/celerybeat-schedule --logfile ~/intel/beat.log --detach` (this container's beat schedules only intel tasks; `minerservice` never imports `intel`). Compose service `intel`: `container_name: miner-intel`, `mem_limit: 1g`, depends on redis/rabbitmq(healthy)/mongodb, named volume `intel-data:/home/miner/intel`, environment `RUNTIME_ENV`, `MAIL_SENDER`, `MAIL_SENDER_PWD`, `INTEL_MAIL_RECEIVERS=${INTEL_MAIL_RECEIVERS:-}`, `INTEL_X_ACCOUNTS=${INTEL_X_ACCOUNTS:-}`. `deploy.sh`: `INTEL_RELEASE_DIR=$MY_DIR/intel/release`, created/cleaned like the others, copies `Detonator`, `MinerWorkers`, `Intel`, `intel/docker_entry.sh`. The INTEL_* variables are optional (not added to the required-variable check).
- [ ] **Step 2: Local smoke (network, test Mongo, no X).** With `MONGO_HOST=127.0.0.1 MONGO_PORT=27028 MONGO_DB=minertest_intel_smoke`: `python -m intel.sources seed-rss`, `add-youtube @zrzjpl --lang zh`, `add-youtube @MeiTouJun --lang zh`; then run `run_news_round()` and `run_youtube_round()` once from a scratch script. Expected: every feed ok (or a named failing feed to drop from `DEFAULT_RSS` with a ledger ruling); both channels resolve to `UCcQYrNiWlG7XQyooF4-b0iA` / `UCBUH38E0ngqvmTqdchWunwQ`; ≥15 videos pending per channel; at least one transcript fetched (`transcribed`, Chinese). Drop `minertest_intel_smoke`.
- [ ] **Step 3: Commit** `feat(intel): miner-intel container`.
- [ ] **Step 4: STOP — ask the user** to approve the production deploy (and confirm the `.env` lines from the prerequisites are in place, without us reading the file). Respect the deploy window (full `deploy.sh` rebuilds everything), check `celery inspect active` first, afterwards `docker builder prune -af` and `docker exec miner-redis df -h /`.
- [ ] **Step 5: Production seed and check.** `docker exec miner-intel python -m intel.sources seed-rss`, the two `add-youtube` commands, and `add-xlist <id> <name>` for each list the user gave. After 35 min: `intel_item` has news and video items, `intel_state` shows `news`/`youtube` ok, worker log has no tracebacks. X: once cookies and a public list exist, `x` ok, tweets arriving every 3 min intraday, authors appearing as `x_account` sources. Report counts to the user.
- [ ] **Step 6: Commit** README (how to add/disable sources, env variables, where logs are).
