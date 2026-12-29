# Epic: one mail an hour, ranked by how hot an event is and how far it has spread

**Goal:** The model no longer decides what is breaking news. Every hour one mail lists all news of that hour, graded by
the number of independent outlets that report it. Nothing a mail already told comes back, except in 今日总结 and, while
it is still 高 or 中, as one line under 持续发酵.

**Risk tier:** ordinary code (mutation checks on the touched functions). **Approval:** once, for the whole Epic,
with the deploy and the one-time change of stored data in Story 4.

## Terms
- **Outlet:** who reports. The website and the X accounts of one publisher are one outlet.
- **New:** a post that we fetched since the last hourly mail. The time of the fetch decides, because it says what we
  knew. So the mail of 06:00 holds the whole night, and the one after a brief holds the hour of the brief too.
- **Heat:** the most outlets that published on the event within any 60 minutes that hold a new post. **Speed:** the
  same within 30 minutes. **Spread:** outlets within 24 hours. The time of publication decides all three.
- **Level:** 高 with a heat of 4 or a speed of 3, 中 with a heat of 2, 低 with 1. Only posts that report a fact with a
  market angle count, and none that was older than 2 hours when we fetched it.

## What was measured (3,744 posts since 12-26; 42 hours up to 12-29 11:00 New York time)
- 高 26 entries, 中 62, 低 444. A daytime hour has 0 to 3 高 and 0 to 7 中. Five of 14 night hours had a 高.
- By full hours and without speed there were 13 高, all of them the strikes on Cuba. Speed adds the record trade
  deficit (third outlet after 7 minutes) and the break-in at Google (13), but also two Italian events (17 and 18).
  Every other event since 12-28 took 89 minutes or more to its third outlet.
- A post is fetched 2 minutes after its publication on X and 5 to 45 minutes after it on websites (medians). 109 of 804
  posts were published in one clock hour and known in a later one, 32 of 151 from websites: by publication alone the
  mail would lose them, by the fetch alone an event would look later and slower than it was.
- Spread cannot set the level: a story with 16 outlets in 24 hours stays on top for a day with trivial follow-ups.
  It is shown, and it orders events of one level.
- Bloomberg by RSS and on X counted twice before. Reposts change little (15 more 中) and are not counted.
- What heat misses: natural gas −15 % and the letter to Iran had one outlet per hour. They stay visible as 低.
- Likes, reposts and views come with every post that X returns, but only the first reading is kept, and it comes too
  early: under 3 minutes after the post 55 % have no like at all. After 30 to 60 minutes the median is 148 likes and
  13,467 views (16 posts only, most of them quoted by others). All 高, 52 of 53 中 and 79 % of the 低 have a post on X.
- Reading two hours back takes about 6 pages of 20 posts, at most 11, beside the 60 requests an hour of today.

## Story 1: one place that measures heat
New `deliver/heat.py`: `outlet(item: Item) -> str`, `level(heat: int, speed: int) -> Level`, and
`hot_events(db: Database, since: datetime, now: datetime) -> list[HotEvent]` with story, posts, heat, speed, spread and
the time of the first report, ordered by level, heat, speed, spread. Publishers with several
accounts are listed once in `sources.py`.
- [x] bloomberg.com and @business are one outlet; an unknown author is its own outlet.
- [x] Opinions, posts without a market angle, videos and reposts do not count.
- [x] A post without an annotation counts, so an outage of the model does not empty the list.
- [x] 1, 2, 3 and 4 outlets within 60 minutes give 低, 中, 中, 高; 3 within 30 minutes give 高.
- [x] Two outlets at 9:55 and two at 10:05 are one heat of 4 in the mail of 11:00.
- [x] A post published at 9:50 and fetched at 10:20 is new in the mail of 11:00 and counted at 9:50.
- [x] An old post that is fetched now, for instance because somebody quotes it, adds nothing.

## Story 2: the hourly mail
`run_digest_round` sends in the first round after every full hour from 06:00 to 22:00 New York time. At night it sends
only when there is a 高, in the next round of a quarter of an hour, and at most once an hour. The request numbers the
events; the answer names the numbers each line covers, so the model may join events that are the same, and the level is
computed from the joined outlets, never by the model.
- [x] Every event since the last hourly mail is in the mail: all posts that report a fact with a market angle. There were
      6 to 39 events an hour, 17 in the median. An event that the answer leaves out is added by the code with the first
      sentence of its annotation.
- [x] The parts are 热门 (高) and 升温 (中) as cards with headline, one sentence or up to three dated points, tickers and
      linked sources; 其他新闻 (低) with one line per event under 宏观, 地缘, 政策与贸易, 公司, 商品 and 市场与资金;
      持续发酵; then 今日总结. An empty part is left out. The head counts the events that are told, and outlets.
- [x] 今日总结 has a heading per topic and below it 1 to 6 facts, each in a line of its own and without a remark on the
      market; the code parts facts that the model joined by a semicolon. It is never shortened in a long mail.
- [x] An event told before that has only repeated reports is named in one last line, so nothing is missing. One of 高 or
      中 is a line of its own under 持续发酵 instead, with its headline and the link of its latest report: in the
      first mail in production the model called the theft of code at Google told, because the breach had been. These
      lines were not stored as told, so the theft came back in the next two mails; since the Epic "told once" they are.
- [x] A mail of 39 events, and the one of 06:00 with about 60, stays below the size at which Gmail cuts it.
- [x] After an outage of a day about 300 events are in one mail: the model writes the first 100, the code the rest,
      without a comparison with what was told; the mail gives up points and links but no event, and Gmail offers the
      rest behind "view entire message".
- [x] A card shows category, time of the first report, heat and spread; a line shows time and source. Times are New York
      time, sources carry their display names.
- [x] An event told before appears as a card or among 其他新闻 only with its new development, and only that is written.
- [x] No second mail within one clock hour, none in an hour in which a brief or the close report goes out, and none
      when nothing is new.
- [x] A number that is not in the request is ignored; a line without a valid number is dropped.
- [x] Without an answer of the model the next round, 15 minutes later, tries again.
- The layout is the sample of 12-29, built from the posts of 12-28 10:00 to 11:00; it uses the present styles of
  `templates.py`.

## Story 3: briefs use the same ranking and repeat nothing
热门事件 takes its order from `hot_events` and holds what came after the last hourly mail, because that mail told
everything until its time. The comparison of headlines below catches the rest. `Brief` gets
`titles: list[str] = []`. `retell` writes headlines for up to 15 events, then `fresh(blocks: Sequence[Block],
told: Sequence[Block], limit: int) -> tuple[Block, ...]` drops repeats and keeps 10. Two headlines repeat each other
when they share half of their words and their tickers do not contradict it. Only headlines are compared, neither the
text below them nor the story: a new fact in a told story is news. The model marks an entry that only says a told fact
in other words, and the code drops it.
- [x] A headline that repeats the previous brief or a line of an hourly mail of the 48 hours before is dropped.
- [x] "英伟达财报超预期" (NVDA) stays after "博通财报超预期" (AVGO) was told.
- [x] A dropped event makes room for the next one.
- [x] "先看这 N 条" gets the told headlines in its request and passes through `fresh`; an empty box is left out.
- [x] A brief stored before this change is compared by its story titles.

## Story 4: the breaking judgment is removed
`process/breaking.py`, `process/breaking_prompt.py`, `deliver/breaking_mail.py`, `deliver/channels.py`, their tests,
the purpose `breaking_confirm`, `BreakingCfg`, the fields `Story.breaking*`, the flash mark of a source and the Discord
channel for breaking news go. Stored alerts and usage rows stay readable.
- [x] No round asks the model for a breaking verdict, and no mail with 【突发】 is sent.
- [x] One-time change at the deploy: the text of the breaking mails of the last 48 hours is copied into
      `Alert.body`, so the first hourly mail does not tell them again; once the new image runs, the `breaking*` fields
      are removed from `intel_story`. A backup is taken before, and running it twice changes nothing.
- [x] `/stories` of the web API and `intel_read` work without the fields.

## Story 5: likes, reposts and views
Once an hour, in the first X round from ten minutes before the full hour, the lists are read a second time, two hours
back. The numbers
go to a new collection `intel_reach` (item, time of the reading, likes, reposts, replies, quotes, views), one row per
reading, so a later study sees what was known at the time. No post is requested one by one.
- [x] A post read in two hours has two rows; a repeated round adds none.
- [x] A repost has no numbers of its own and gets no row.
- [x] A line of the mail shows the sums over the posts of the event, from the last reading before the mail; an event
      known from websites only shows none.
- [x] Events of one level with the same heat and speed are ordered by reposts per hour since publication, so an older
      post has no advantage. The level does not depend on the numbers.
- [x] A failed or refused reading leaves the mail without numbers and does not delay it; the normal collection goes on.
- [x] A normal round neither moves its cursor nor counts posts as new because of the longer reading.

After two weeks the numbers are compared with the usual ones of the same author; then the owner decides whether an
unusual number may raise a level.

## Not part of it
- Prices after a mail, and a search for the cause of a sudden move.
- Small problems 2, 3, 5 and 8 of the report of 12-29. Number 1 is solved by Story 1; 4, 6 and 7 end with the
  judgment.

## Review focus
- One event split into several stories: the joined line must count each outlet once.
- A very busy hour: every event is still there, with shorter cards rather than missing lines.
- The hour of the clock change, a restart in the middle of an hour, and a late round must not give two mails or
  none.
- A development of a told event ("开始谈判" → "达成协议") must stay.
- Text of a post must not be able to change the numbers or the level.

## Checks before the merge
- Full Intel suite on Python 3.12 before the first review and on the head to be merged; mutation checks; one
  independent reviewer per round.
- Replay of 12-28 06:00 to 12-29 12:00 with the real model, 26 mails read one by one, 0.17 USD with all trials. It led
  to three changes: room for a night of 124 events in the answer, a stricter rule for what was told before, and briefs
  that begin after the last hourly mail.
- Cost in production: about 0.06 USD on 12-28 for the hourly mails and 0.04 for their summaries of the day; the judgment
  cost 0.46 USD on 12-28 and 0.98 USD on 12-29 until 11:45.
- Way back: the images of today and the backup.
