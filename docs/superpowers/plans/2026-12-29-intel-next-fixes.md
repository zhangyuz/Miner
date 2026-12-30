# News told once across languages, and a safer web service

**Goal:** the same matter is not mailed twice when two posts in different languages report it; other web sites can
neither act on nor read the private parts of the web service; the watchlist survives an update of the service; the small
findings of the last reviews are gone.

**Tier:** the guards of the web service are high (mutation checks on every guard), the rest is ordinary code.

## What was found on 2026-12-29
- 21:00 "五角大楼年度评估称中国已具备跨海峡入侵台湾所需能力", 22:00 "美国国防部发布2026年度中国军力报告". Two stories: the English
  and the Chinese post have a similarity of 0.57 (a story needs 0.62), and five unrelated posts are more alike, so the
  threshold is not the place to repair it. The model had the first line before it, among 339 others, and overlooked it.
- The words of the two headlines share almost nothing. Our local language model puts the right one of the 339 third.
- The watchlist is a file in the container and was lost with every update; the page then empties its own copy too.
- Three addresses that clean up connections call a function that does not exist.

## Story 1: the mail compares each event with the headlines most like it
- [x] The lines told before are numbered, and each event names the line that told the same matter before it is judged.
- [x] The lines most like an event in meaning stand beside it, whatever their language or wording.
- [x] Without the language model the mail goes out as today.
- [ ] A replay of the mails of 2026-12-29 with the real model shows the Pentagon report once and loses no news.
  Not done: the mails of 2026-12-30 were replayed instead, in `2026-12-30-intel-told-twice.md`.

## Story 2: only our own pages use the private parts of the web service
- [x] A page of another site is refused by its `Origin` where the browser sends no `Sec-Fetch-Site`.
- [x] The addresses of the watchlist and of the connections, and the live connection itself, are guarded as the tasks are.
- [x] A request through a tunnel without Cloudflare Access is refused at all of them.
- [x] The three cleaning addresses that never worked are gone; the heartbeat cleans every minute anyway.

## Story 3: the watchlist is in the database
- [x] Adding, listing and removing work as before; the list is there after a restart of the service.
- [x] A database that does not answer is an error, not an empty list.

## Story 4: small findings
- [x] A video that YouTube always refuses is given up after a week.
- [x] An episode in which nobody speaks, or that cannot be read, is fetched three times at most.
- [x] While YouTube refuses, videos not worth listening to do not hold up the others; a podcast with odd durations still
      serves; a podcast address can be removed by command.
- [x] The codes most reports of an event name are listed first; the waits of a brief are written down once.
- [x] No test of any package can reach the production queue.

## Afterwards
- [x] Independent review, full suites on Python 3.12, merge, push, update of miner-intel and minerservice.
