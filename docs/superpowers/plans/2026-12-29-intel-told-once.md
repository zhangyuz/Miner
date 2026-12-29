# Epic: news is told once, with the right codes, and no page starts a task

**Goal:** A mail tells an event again only when something happened, a headline carries the codes of its own subject, the
titles under 持续发酵 state facts, and opening an address of the web service no longer starts a production task.

**Risk tier:** high because of Story 4 (mutation checks on every guard). **Approval:** once by the owner on 2026-12-29,
with the trial on the real model (at most 1 USD), the merge and the update of miner-intel and minerservice. The fifth
problem, summaries of videos in traditional characters, was dropped by the owner.

## What was found on 2026-12-29
- The mails of 15:00, 16:00 and 17:00 told three events twice: the FBI on the theft at Google, the lunar satellites of
  SpaceX, the inquiry into Gucci. The posts of each were in one story, so the code knew; the request did not say it, and
  the rule let any number that had not been mailed count as news.
- `$TTRX` (Turn Therapeutics) came from the word "Turn" in headlines, `$HAS` (Hasbro) from "HAS" in capitals. `$NYT` was
  the source of a report. `$FUL` stood at "US stocks under pressure" because one joined post also named H.B. Fuller.
- A title under 持续发酵 is the first sentence of the annotation, and annotations judge the effect on the market.
- 19 addresses under `/api/v1/tasks` and 2 under `/api/v1/diagnostics` act on a GET. No page and no script uses them.

## Story 1: the codes belong to the headline
- [x] The words "Turn" and "HAS" are no companies; `$TTRX`, `$HAS`, "Hasbro" and "Turn Therapeutics" still are.
- [x] The request lists the codes of every event, and the answer names those of the subject of its headline. A source of
      the report is no subject. A code that is not in the list is ignored.
- [x] An event that the answer leaves out keeps the codes that its posts share.

## Story 2: an event is told once
- [x] The request shows, for every event, what its posts said before the last mail.
- [x] The answer calls every event one of four things: a new event, a new development, added detail, told already. Only
      the first two are news. A development is a decision, an action, a statement, a result or a number that changed.
- [x] A line under 持续发酵 counts as told in the next mail.
- [x] The close report counts as told up to 6,000 characters, so the longer summary pushes no event out.
- [x] While a report can still be tried again, no hourly mail goes out: 08:30, 09:00 and 09:30, then 22:15 to 23:15.
- [x] A brief drops the events called repeated also when the answer has no top part.

## Story 3: the titles under 持续发酵
- [x] The title is the headline of the model: the key fact of the latest report, without a judgment.

## Story 4: opening an address starts nothing
- [x] Every address that starts a task or cleans up answers only to POST; a GET is refused and queues nothing.
- [x] A request that a page of another site sends is refused, and so is one to a foreign host name. Scripts without the
      header of a browser and the page `/docs` work.
- [x] `tasksApi` of the web page has no user and is removed.

## Found on the way
- An answer about 100 events came to the limit of 32,000 tokens; a cut answer sends no mail. The limit is 64,000.
- The API refused every request when the limit set in the Claude Console was reached, and the client took it for a bad
  request. It is now reported like missing credits and costs no post one of its attempts.
- The test databases were asked for a sign of life within 10 seconds, which a loaded computer missed.

## Trial with the real model
The four mails of 14:00 to 17:00 of 12-29 were replayed as a chain on a copy in the test database, each reading what the
one before it had told. A yes-or-no question about repetition, and a question for the new fact itself, still told Google
twice; the four choices did not. Of 21 events whose answer was clear, each of two runs judged 19 as expected: Google and
Gucci were told once, SpaceX once in one run and again in the other because its shares had risen. The death toll in
Yemen, the vote of 31 countries and the seven days for the CFTC were told. A mail costs about 0.006 USD, as before.
