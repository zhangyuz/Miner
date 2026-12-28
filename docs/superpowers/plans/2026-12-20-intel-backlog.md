# Intel: remaining work (2026-12-28)

`miner-intel` and Qdrant run in production from `94f88647ec` since 2026-12-28 08:36 ET.

## Next
1. R2: the intel endpoints of MinerService and MinerMCP (owner approval).
2. After about three months of live calls: evaluate them against the thresholds. The replay of three years of GDELT found
   no edge in news volume alone (`docs/superpowers/reports/2026-12-intel-replay.md`), so calls mean "worth a look".
3. Owner decides whether the replay code (`intel/evaluate/replay*.py`) stays.
4. From 2027-01-04 on: delete `BURST_OF_OLD_ALERTS` in `breaking.py`; by then every alert in a brief stores its start.

## Accepted, with the reason
- X: after a long outage a list reads its newest 400 tweets and skips older ones; the skip is mailed.
- LLM caps: a running annotation batch is booked when it is collected, and one synchronous call may pass a cap. At most
  300 items are in flight (about 0.51 USD). The Console limit is the hard stop.
- A Claude batch is recorded before it is sent. One whose fate is unknown keeps its items in flight for 30 hours when
  another batch of the same size makes it impossible to tell them apart.
- The close report goes out once the day is scored (near 20:45 ET); on a holiday, or without scores, at 22:15 ET with the
  last session's lists.
- A crash between a mail server's or Discord's acceptance and the stored "sent" sends the message twice. Chosen over
  losing it.
- After a crash between a breaking alert and the flag on its story, the alert is labelled unconfirmed.
- One mail per event: the updates at 6, 12 and 24 authors and for related stories are gone since 2026-12-28, because the
  owner found the mails repeat. Later developments are in the briefs. A post is in one brief only.
- Posts count as the same news when they share a quarter of the words of the shorter one. On 1,023 pairs of real
  summaries this finds 88 % of the repeats and wrongly drops 15 % of the pairs of different news. A contradiction with
  the same words ("raises" / "cuts") is dropped too.
- Events of one brief count as the same when half of the words of the shorter title are the same. Short headlines of one
  pattern ("<company> beats estimates") could be taken for one event: check it in the earnings season (January 2027).
- An event with one author before a brief and one after it is in no brief.
- A story shows only the tickers that a quarter of its authors name: a story of 53 authors about Cuba carried ABNB and
  AMD from single posts. The story itself keeps all of them for `/ticker`.
- The short headlines of a brief come from one model call. Without an answer the collected texts stay, without the box
  of what matters most.

## Minors: delivery
- While the model is down, one event that fell into two stories can alert twice (at most 3 unconfirmed alerts an hour).
- After Discord was off for more than an hour, switching it on can mail "down" and then "recovered".
- `/search` matches words; search by meaning needs a second embedding model, and the container has room for one.

## Minors: pipeline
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
