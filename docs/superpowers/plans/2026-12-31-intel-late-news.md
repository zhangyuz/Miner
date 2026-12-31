# Intel: late news, one word for a mixed stance, one timetable

**Goal:** news that is read late reaches the reader; one mail uses one word for one thing; the times of the reports are
decided in one place.

**Found in production (29 to 31 December, read-only):** 28 annotated reports were read more than two hours after their
time. Mails left them out of every event, because old news must not look hot. 15 belonged to events that nobody had
reported in time. Causes: a list that was set up anew, a website that publishes late, a post that others refer to.
23 of the 28 were at most a day old. An outage of more than two hours would have lost all news that was older than that when it was read.

## Stories

1. **Late news has its own place in the hourly mail.**
   - An event whose new reports were all read more than two hours after their time stands under 迟到的消息, by category,
     with its time (and date, if it is not from today), its sources, and the number of outlets when there were several.
   - It never counts as 热门 or 升温 and sends no mail at night; the next mail of the day has it.
   - It is compared with what was told before like any other event, so nothing is told twice.
   - A late report of an event that is also reported in time is read with it, without making it hotter.
   - It reaches back a day, or to the last hourly mail when that is longer ago (at most three days).
   - The brief and the reports leave late events to the next hourly mail.
2. **A mixed stance is called 分歧 everywhere** (before: 多空 in the views, 分歧 in the videos).
3. **The times of the reports are decided in one module**, used by the schedule, the window of a report, the hourly mail
   that gives way, and the health check. No time changes: old and new are compared minute by minute over weeks.
4. **Two values without a test get one:** the length of a report the model reads, the hours that are counted again.

Risk: ordinary code. Mutation checks on the functions touched.

- [x] Stories 1 to 4, tests first.
- [x] Prompts and answer schemas compared: unchanged.
- [x] Story 1 replayed with the 36 mails of 29 to 31 December: 17 of 861 events are late, at most one in a usual mail,
      12 in the one after the lists were set up anew. That mail drawn and read, on a phone too.
- [x] Story 3: identical decisions for every five minutes of 78 days, with two settings.
- [ ] Full suite, independent review, merge, push, update of miner-intel.
