# Intel: what is new is told as new, and nothing gets too old while it waits

**Goal:** no post is lost because it waited, no new event stands among what was told, one event has one line.

**Before (`2026-12-31-intel-late-rest.md`):** the three points of its review, and two seen in the mail of 17:00 ET on
31 December. `彭博：分散投资在波动剧烈的一年再次跑输股票` was judged a new event, but the model also named a line about short
sellers, so the program put it under `已报过`. The close of the American market stood in five lines, although the program had
shown the model six of its reports side by side as close in meaning.

**In production (26 mails that kept their judgements, read-only):** 609 judgements, one new event with a told line, the one
above. Of the news read since 30 December none came 3 to 6 days after its publication; on the days new feeds were added about 70
did, and several hundred came later than that.

## Stories

1. **How old a post may be goes by its own delay.** News read at most six days after its publication is told, however long
   it then waits. Six days is as far as the first mail after an outage reached before, so nothing told before is lost. The
   archive of a new feed stays out.
2. **A new event is told as new**, whatever line the model names beside it.
3. **One event, one line.** The instructions say that the close of the S&P, the Dow and the Nasdaq is one event, and that a
   decision, its content and its date are one. Tried with the real model (owner: about 0.05 USD, 0.045 used): the mail of
   17:00 asked six times. With the old words the reports of the close were joined in one of two answers, and in none of the
   real mail; with the new words in four of four. Three other mails: nothing joined that does not belong together.
4. **A point of a card tells a new report.** Found in the trials: one answer gave yesterday's close of the Dow, from a line
   told before, as today's. In 53 stored answers 66 of 259 points had the time of an earlier report or a told line, and the
   other 193 that of a new report of the event. The instructions now say that what was told is only for comparing, and a
   point whose time is that of no new report is left out.
5. **The choices of the last batch are held by tests, and the two meanings of `long_ago` have two names.**

Risk: ordinary code. Mutation checks on the functions touched.

- [x] Stories 1 to 5, tests first; story 3 by trials.
- [ ] The events of the real mails compared, before and after. Full suite, independent review, merge, push, update.

## After the first review

- A told line stands in the request with the time of its mail, and with the day when that is not today. Before, the close
  of today was judged a detail of the close of yesterday in two of four answers, and its numbers were lost. Asked once
  more with the day (0.006 USD): a new development, on a card with today's numbers.
- What is new in an event that was told before and is still hot or rising stands in the mail, and so does what the model
  writes about the reports of one outlet. Only for an event that is merely said again there is no text, and none is kept as told.
- A point that names a day is a new report only when day and time agree.
- The posts of the stories are found by story: 1,071 documents read instead of 9,844 in production.

## Opus 5.6 (owner, 2026-12-31: compare for about 0.2 USD, and change over what is not worse)

Same price as Opus 5.5. 0.22 USD for real requests: the stories were given to both versions, the other three jobs to 5.6
alone, once each, and read beside what 5.5 had written in production:

| job | result | model now |
|---|---|---|
| stories to themes | 12 of 12 judged the same by both | 5.6 |
| name of a theme | the same conflict, named more narrowly; the rest stands in the description | 5.6 |
| brief | what was told before is left out rightly; beside the mail of the morning, whose request was not quite the same | 5.6 |
| summary of a video | no error, but shorter: VIX, sectors, gold, silver, bitcoin and oil of the day and three more facts are missing | stays on 5.5 |

## For the next batch

1. A post that waited for days in the pipeline stands in the brief without its day.
2. A new detail of a quiet event that was told before is not shown: the mail only names the event as told.
3. An event of several reports by one outlet has neither text nor points, because the instructions ask for none.
4. To watch in the first morning mails: whether an event of the evening before is told again because its line has another day.
5. An answer that ends with `schema_enforcement_failed` is refused only because its text does not parse: name the reason.
6. The instructions call every time inside a told line earlier than its mail; announced dates are later.
7. The models a refused request falls back to (Opus 5 and 4.8) are booked one fifth too low.
