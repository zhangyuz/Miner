# Intel: the five points left by the late news

**Goal:** late news is neither told twice nor told before it is sorted, and the numbers and sources of a mail fit together.

**Before (`2026-12-31-intel-late-news.md`):** late news reaches back three days but was compared with the mails of one; the
line of an event could leave out the report it tells; after hours without service posts came into a mail before their
annotation, small talk included; a card could show `24 小时 2 家` above four sources; no test held the period of 市场热点.

**In production (39 hourly mails, 29 to 31 December, read-only):** 31 late events in 10 mails, 4 of them over a day old. No
post was told before its annotation and no card contradicted itself: both need hours without service, or a late report of a
hot event.

## Stories

1. **A late event is compared with every mail since the day before its first report.** The other events are compared as
   before, with the mails since a day before the last one. No further request to the model.
2. **A post is told when it is clustered and annotated.** One that still waits for its annotation comes with the next mail
   after it. After an hour it is told in its own words, so nothing waits for ever while the model that annotates fails or
   has used up its day. It is told once, whenever its annotation comes.
3. **Numbers and sources fit together.** The line of an event with several outlets names first the report whose time and
   headline it shows. `24 小时 N 家` and the sums of likes count every report of the day, also those read late; heat, speed
   and level still do not.
4. **The period of 市场热点 is held by a test.**

Risk: ordinary code. Mutation checks on the functions touched.

- [x] Stories 1 to 4, tests first.
- [x] Prompts and answer schemas compared: unchanged. The 1104 events of the 39 real mails compared, before and after: the
      same events, heat, levels and text for the model; `24 小时 N 家` differs in 18. A late event is compared with at most
      570 older lines.
- [x] Full suite (813 tests) and independent review: approved, nothing that blocks.
- [ ] Merge, push, update of miner-intel.

## For the next batch

1. A post that waits for its annotation at one mail and is more than three days old at the next is told by neither. It takes
   an outage of more than three days, or a post read 72 hours late. Bound the delay of the post itself
   (`fetched_at - published_at`), not its distance from the last mail.
2. Tests for choices that none holds: a timely event keeps its recent told lines beside many older ones; `known` goes by the
   ready time; the oldest of several late events sets the reach; what a brief told long ago counts; the first source of a
   late line; the likes of late reports.
3. `long_ago` is a range of dates in `digest.py` and a number of lines in `hourly.py`: two names.
