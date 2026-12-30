# Intel: what still came twice

Approved by the owner on 2026-12-30. Risk: ordinary code. Follows `2026-12-29-intel-next-fixes.md`.

The mails of 06:00 and 07:00 on 2026-12-30 told 4 of 84 lines again, and gave Sumitomo Mitsui the code of Southern
Missouri Bancorp. Causes:
- The lines told before hold the titles of themes, videos and addresses of the reports; they took the places of the
  headlines most like an event.
- Only the first 60 characters of the newest report were compared. With whole sentences of every new report 9 of 10 known
  repeats stand among the first five.
- The model sees only numbers and has to look them up among 500 lines; what it judged is not kept.
- The model that annotates a post is told "detected: SMBC" without the company, and repeats it.

## Story 1: each event stands beside what was told before
- [x] Only the news of a report counts as told: the summary of the day, the first lines and the events.
- [x] Every new report of an event is compared; the five nearest lines stand under the event with their text.
- [x] Without the comparison the mail goes out with the whole list, as today.

## Story 2: the program checks the judgement
- [x] A "new event" for which the model itself names the line that told it is not told again.
- [x] What the model judged of every event is kept with the mail.

## Story 3: a code belongs to the company that is meant
- [x] The model that annotates sees the company of each detected code and names those that mean another one.
- [x] Such a code is taken from the post and its story.

## Story 4: proof
- [x] The mails of 06:00 (half of its events) and 07:00 again with the real model: the four repeats are not told as new.
      One line of the 06:00 mail is held back wrongly: the European futures of the day, taken for those of the day before.
- [x] 23 posts with doubtful and with right codes annotated again: SMBC, BYD, EQT AB, MTN, TFC, NXT and SSP are taken
      back, the right codes stay (0.05 USD in all).

## Afterwards
- [ ] Independent review, full suite on Python 3.12, merge, push, update of miner-intel.
