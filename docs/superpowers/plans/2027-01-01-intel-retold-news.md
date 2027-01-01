# Intel: told headlines most like the news are read first

Owner, 2027-01-01: "继续" (the next batch). Ordinary tier. The batch became smaller than proposed; what was dropped is below.

## Done

- Reports: the model reads 6,000 characters of told headlines. They came with the alike ones first (half of the words) and
  the newest next; what it did not read is compared by words, which cannot tell a new value from a repeat (SOFR 4.22% after
  4.19%). Now they come in the order of their likeness to the events of the report. In the reports of 30 and 31 December the
  unread headlines were like an event by up to 0.28 before and by at most 0.07 now (a repeat needs 0.5).
- Effort, wait, length and cap of the hourly mail have a test: each old value put back is noticed.

## Tried and dropped

The mail of 1 January 14:00 called an event told at 06:00 and 10:00 a new development. Its new fact (more lawsuits) was
real, but headline and points told the old facts again. 14 real answers, 0.130 USD:

The first column counts the points only, not the headlines.

| instructions | that event: told facts again in the points | the close of 31 December called a mere detail |
|---|---|---|
| as they are | 2 of 3, and in the mail itself | 0 of 8 |
| the model names the new fact first | 2 of 2, about a fifth dearer | not tried |
| a rule against writing told facts again (two wordings) | 0 of 4 | 2 of 5 |

A close in the small print is worse than a fact told twice, so the instructions stay.

## Not done, with the reason

- A second request that runs into the time limit loses the first answer: none of 25 answers with `medium` left events out,
  the longest took 164 of 420 s, and the mail would come half an hour later, not get lost.
- Told headlines cut off with a request over 60,000 characters count as read: real ones have 4,100 to 7,200.
