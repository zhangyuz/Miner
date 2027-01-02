# Intel: a week of told headlines, and every report of an event in exactly one point

Owner, 2027-01-01: "思考下 我们是否存续同一个事件 但是id不一致的情况", then "同意" to the three points below. Ordinary tier.

## What was found

- The ids of events are sound: no dangling id, no wrong count. One event has several ids when it goes on for more than 48
  hours or is told in other words. The reader does not see ids, but sees the effect: 12 of 486 lines called 新事件 in 39
  hourly mails had been told more than a day before. The mail knew the headlines of one day only.
- The mail of 1 January 20:00 told the same facts of the strikes on Iran several times and left out others (the missiles
  on Israel, the attacks on US bases and on the embassy in Baghdad). An event of more than 3,000 characters lost its
  oldest reports, and the model wrote the points without first sorting 53 reports by what they say.

## Decided

- Every event is compared with the headlines of a week: the 5 nearest of the last day and the 3 nearest older ones. The
  known repeats were at the first or second place among the older ones; one common list of 5 would have pushed out lines
  of the last day.
- The 48 hours of an event stay, and what the model joins in a mail is not written back to the database.
- Each report of an event has a number. The model puts every number in one group per fact and writes one text per group.
  The text stays empty when the headline or an earlier mail has the fact. The program writes the time of the first report
  and sorts. When several events become one, the headlines of the others are facts too. A report in no group is shown in
  its own words. No report is cut off.

## Tried with real mails, 0.13 USD

| mail | events | reports | seconds | USD | before |
|---|---|---|---|---|---|
| 1 January 20:00, twice | 49 | 136 | 127, 119 | 0.020, 0.020 | |
| 1 January 12:32 | 17 | 22 | 69 | 0.010 | |
| 31 December 17:00, twice | 19 | 37 | 86, 67 | 0.012, 0.010 | 0.008 to 0.017 |
| 31 December 05:05, the busiest | 82 | 129 | 249 | 0.038 | 164 s, 0.026 |

No report was left out or in two groups. The busiest mail takes longer, so one request has at most 75 events (100 before)
and waits 460 seconds (420 before). A busy day stays near 0.2 USD; the cap of 0.50 USD is unchanged.

## Known and left for the next batch

- The model may move the only report of an event to another event and still write a line for it: the fact is told twice.
- A group with words in a line called 已说过 is not shown.
- The first mail after a restart computes the vectors of a week, about 80 seconds.
