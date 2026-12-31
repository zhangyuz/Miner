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
   - A late report of an event that is also reported in time is read with it, without making it hotter, in the brief too.
     Its sources stand in the line of the event.
   - Every hourly mail tells what was read since the last one (at most three days ago) and published up to three days before
     that, so a report cannot grow too old while it waits for its mail. It is compared with what was mailed since a day
     before the last mail, and with the earlier reports of the same event of the day before it.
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
- [x] Story 3: identical decisions for every five minutes of 78 days, with the settings in use and one other. Not the same:
      a last run set later than 22:15, which nobody uses.
- [x] First review: late news could still be lost after a quiet evening and in the second mail after an outage, and a late
      report made an event of the brief hotter. Both corrected, with tests that failed first.
- [x] Full suite (811 tests), second review: approved. miner-intel updated on 31 December, 16:36 New York time.

## For the next batch

- After hours without service posts are clustered oldest first and annotated newest first, so late posts can reach a mail
  before they are annotated, small talk included.
- Late news reaches back three days, but is compared with the mails of one day. An event mailed longer ago is told again
  when its late report does not join the story of the earlier ones.
- The line of an event with several outlets names the first report of each outlet, at most four, and so can leave out the
  one whose time and headline it shows.
- No test holds the period of 市场热点 in the hourly mail.
- A card can show `24 小时 2 家` above four sources when two of them were read late.
