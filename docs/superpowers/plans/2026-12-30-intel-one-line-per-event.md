# Intel: one event, one line in a mail

Approved by the owner on 2026-12-30. Risk: ordinary code. Follows `2026-12-30-intel-told-twice.md`.

The mail of 11:00 on 2026-12-30 told in two lines that SpaceX trained Grok with Claude, and gave five lines to that one
report of the New York Times. The mail of 14:00 on 2026-12-29 did so with about ten events. Reports of one event stand in
several stories when their words differ, and the model, which may merge events, has to find them among up to 100.
Likeness of meaning alone cannot decide: real pairs lie between 0.66 and 0.89, the stocks of aluminium and of copper at
0.96. It can bring the candidates together. Asked only to merge while it writes, the model merged them in one run and
not a single one in the next, with the same request. So it first names the events that are the same, in a field of its
own, and the program joins them.

## Story 1: events alike in meaning stand together
- [x] The events of a mail that are alike in meaning stand one after the other under a line that says so, behind the
      hottest of them.
- [x] The model first names the events that are the same; the program makes one line of them, also when the model writes
      more. It is told what is one event: the facts of one report or speech, one set of figures, one market at one time.
- [x] Without the comparison the mail goes out as before.

## Story 2: a line told before counts only when the model saw it
- [x] The number of a told line that stood nowhere in the request is ignored.
- [x] The topics of the summary of the day and the foot of a report are no told news; a headline that begins with `$` is.

## Story 3: codes taken back leave nothing behind
- [x] The story of a post is brought up to date whenever the post is annotated, also after an interruption.
- [x] A text that breaks the search for codes costs one post, not the round.

## Story 4: proof
- [x] The numbering after a cut, the whole first sentence and a code that stands only in a title are tested.
- [x] Five runs with the real model (0.055 USD). Without the field of its own: the mails of 11:00 and 06:00 on
      2026-12-30 and of 14:00 on 2026-12-29 merged 18 lines, half of the last one again merged none. With it: 27 events
      of 14:00 that stand in groups; the five that were told more than once are one line each, the others stay apart.
- [x] Production, 14:00 on 2026-12-30: 23 events, the one that stood twice is one line, a near one stays apart.

## Afterwards
- [x] Independent review, full suite on Python 3.12, merge, push, update of miner-intel.
