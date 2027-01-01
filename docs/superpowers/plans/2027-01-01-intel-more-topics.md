# Intel: more topics, all developments of an event, no word rules for the first lines

Owner, 2027-01-01: "继续开发下一批". Ordinary tier. Measured on the real data of 29 December to 1 January.

## Done

- **Theme discovery.** No theme was found after 30 December 00:00. HDBSCAN took the most stable cluster: with 3,000 stories
  all are densely connected, and it was one of 2,526 stories with a cohesion of 0.375, far too loose for a theme. Now the
  largest branches of the same tree are taken that are cohesive (`min_cohesion`) and hold one topic: no two groups of
  `min_cluster_size` stories in it lie farther apart than `merge_threshold`. Both settings are the old ones.

  | 3,680 unassigned stories of seven days | usable clusters |
  |---|---|
  | as it was, newest 3,000 | 1, which the model had turned down that day |
  | as it was, all | 1 |
  | cohesive branches | 22, one of them a mix of 35 stories |
  | cohesive branches with one topic (the same for a `merge_threshold` of 0.7, 0.8 and 0.9) | 25 |

  All stories of the week are read that the judge is through with. 3,680 take 0.3 s; the bound of 10,000 (0.7 s, 950 MB) protects the memory.
- **Hourly mail.** 61 of 95 events with points had exactly the three allowed. The limit is gone; the instructions ask for one
  point per development, each with a new fact. Without that sentence the model wrote a point per message (11 for the
  close of 31 December, 11 for the car tariffs); with it none and 4, one of which still repeats another.
- **First lines of a report.** Like words took out lines that the model had written as new. Each line now carries the same
  verdict as the events; words count only against told headlines that the model did not read.
- **Judge of the themes.** A story it could not look at (out of reach, budget of the day spent) was filed without an answer.
  It waits a day after its last post. A refusal or an unusable answer is no reason to wait: the same question would be
  paid again every half hour. The latest stories are judged first, so a queue never holds up the news of now.
- Prompts may have 150,000 instead of 60,000 characters: the summary of a day reached 46,045, and the reader is not told
  of the rest, which is cut.
- The tests are started by `run.sh` only; 58 unused start blocks are gone.

## Cost

Trials: 0.127 USD (five hourly mails, one report). Running: naming about 0.4 USD on the first day, then 0.2 to 0.35 a day; the
judge up to its cap of 0.70 a day, which trading days nearly reach already. All within the caps.

## Not done, with the reason

- Posts read more than 12 hours late are missing in the views: these were the first posts of new lists, nothing else.
- Transcripts over 60,000 characters: one video in all, which is never summarised.
