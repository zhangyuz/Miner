# Intel: remaining work (2026-12-28)

`miner-intel` runs in production from the commit that tags its image (`docker image ls miner-intel`).

## Next
1. R2: the intel endpoints of MinerService and MinerMCP (owner approval).
2. After about three months of live calls: evaluate them against the thresholds. The replay of three years of GDELT found
   no edge in news volume alone (`docs/superpowers/reports/2026-12-intel-replay.md`), so calls mean "worth a look".
3. Owner decides whether the replay code (`intel/evaluate/replay*.py`) stays.
4. From 2027-01-04 on: delete `BURST_OF_OLD_ALERTS` in `breaking.py`; by then every unsent breaking alert stores its start.

## Accepted, with the reason
- X: after a long outage a list reads its newest 400 tweets and skips older ones; the skip is mailed.
- LLM caps: calls that run at the same time may pass a cap by their own cost. The Console limit is the hard stop.
- A post that never gets an answer (its requests always time out) is asked about again for 14 days, because an outage
  must not cost any post. Each try books its estimate, together about 0.3 USD a day (never seen).
- A backup dated more than 14 nights back is removed at once: a clock that wrong stops the feeds first, which is mailed.
- Of a story the newest 10,000 characters are read for a summary or digest, of a day the most reported 60,000.
- The close report goes out once the bars of all theme tickers are in (18:15 to 20:45 ET); on a holiday, or without
  scores, at 22:15 ET with the last session's lists.
- A crash between a mail server's or Discord's acceptance and the stored "sent" sends the message twice. Chosen over
  losing it.
- After a crash between a breaking alert and the flag on its story, the alert is labelled unconfirmed.
- One mail per event: the updates at 6, 12 and 24 authors and for related stories are gone since 2026-12-28, because the
  owner found the mails repeat. A brief lists no event that a breaking mail, a digest or an earlier brief told in the
  48 hours before it, so later developments are in the digests and in the summary of the day only. The premarket brief
  has no such summary, so the next digest also tells the news from before that brief.
- An event that was told by a digest is known by its words, because the rows of a digest name no story. The same event in
  other words can come again: gold after the strike on Cuba shared a third of the words on 2026-12-28.
- An event of an earlier brief is compared by the first post of its story, which need not be the title the brief showed.
  Next batch: store the shown titles in `Brief` beside `story_ids`.
- The basket of a theme holds the tickers that at least two and 15 % of its stories name. Chosen on the seven themes of
  2026-12-28: Cuba loses COIN, MU, NVDA and NYT, the chip export bills keep NVDA and lose ASML. Check it with more themes.
- A theme without a basket has no price confirmation and gets no rise or fade call. A theme with fewer than five stories
  in its 14 days keeps the basket it has.
- Posts count as the same news when they share a quarter of the words of the shorter one. On 1,023 pairs of real
  summaries this finds 88 % of the repeats and wrongly drops 15 % of the pairs of different news. A contradiction with
  the same words ("raises" / "cuts") is dropped too.
- An event counts as told when half of the words of the shorter text are the same, compared with the titles in the brief
  and with the mailed titles and digest lines of the 48 hours before. Short headlines of one pattern ("<company> beats
  estimates") or the opposite of yesterday's news ("indices close up" / "down") could be taken for one event: none in 945
  pairs of real titles and lines, check it in the earnings season (January 2027).
- An event with one author before a brief and one after it is in no brief.
- A story shows only the tickers that a quarter of its authors name: a story of 53 authors about Cuba carried ABNB and
  AMD from single posts. The story itself keeps all of them for `/ticker`.
- The short headlines of a brief come from one model call. Without an answer the collected texts stay, without the box
  of what matters most.

## Live quotes of MinerService (review of 2026-12-30)
- A page that closes while Redis is away leaves its rooms behind: `BarsManager.unsubscribe` raises at its first call.
- Redis away when the service starts: no live quotes until the service starts again.
- One page that stops reading holds up the messages to all pages: `_send` has no time limit.
- `BarsManager` turns the dot of a code into a dash: `0700.HK` has its history but no live quotes, and `BRK.B` and `BRK-B`
  are two rooms on one source ticker, so the last page that leaves one of them stops the other.

## Minors: delivery
- A digest may come shortly before the close report, whose time depends on the bars. Holding digests back until it is out
  could mean hours without one.
- A story whose judgment keeps failing is asked about up to 30 times in two hours.
- While the model is down, one event that fell into two stories can alert twice (at most 3 unconfirmed alerts an hour).
- After Discord was off for more than an hour, switching it on can mail "down" and then "recovered".
- `/search` matches words; search by meaning needs a second embedding model, and the container has room for one.

## Minors: breaking news
- The judge reads the first eight posts of a burst, so it may not see why a story grew: show some old and some new ones.
- A marked post uses one of the three judgments of its story: after three rejections, one of them for growth, a further
  surge waits up to two hours.
- A story rejected as a repeat of a mailed event is judged again for a new marked post; watch for a second mail.

## Minors: pipeline
- A post that waits for the page behind its link has no annotation yet, so a story with such a post goes to the breaking
  judge although no post is marked. On 2026-12-28: 13 posts in 12 stories. After a round of pages with refusals only, the
  post waits for the next round of `enrich`.
- An address that can never be read (IPv6 only) is asked for six times.
- An answer with a hundred `Set-Cookie` lines of 64 KB costs up to 5 s, although cookies are of no use to us.
- A feed that answers now and then is never reported, because one success ends its failure. `nasdaq_halts` got a bot page
  in 12 of 13 rounds on 2026-12-28; its halts arrive with the next good answer, so they are late and not lost. The
  owner keeps it: the public table of NYSE names the reasons less precisely.
- A cashtag names an exchange only from the lists in `ticker_data`, in upper case: `$SHOP.tsx` and `$shop:ca` still give
  the US company.
- The total timeout of a feed does not cover its response headers: a server that trickles them can hold a download until
  the soft time limit of the stage.
- `gdelt_breadth`: an outage that looks like a rejected query for every theme stores the days as None.
- Video summaries: a lost connection books its estimate (up to about 0.4 USD) against the daily cap; a video whose answer
  always takes too long holds up the older ones until it is 7 days old (never seen).
- Speech recognition cuts the audio every 5 minutes: a word can be lost at each cut.
- Speech recognition: an unexpected error of the subtitle lookup counts as "there are none", so a video may be listened
  to although subtitles exist.
- Theme rounds have no time budget of their own: five naming calls that all time out would hold the worker that also sends
  breaking alerts for up to 15 minutes, once in two hours.
- `attention.py` loads the whole items of 30 days per theme every hour, and clustering all items of each near story for
  every new item: measure both once there are themes, then read only the fields they need.
- An ambiguous story is judged again with each new item, and loses its secondary themes while the judge is down.
- When X refuses the list query and publishes no newer one, the public table is fetched once per list and round.
- USTR: the text of an entry begins with its title, the name of the editor and the date.
- Mongo has no retention for old items; Qdrant's size is not watched.
