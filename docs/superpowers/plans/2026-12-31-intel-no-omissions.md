# Nothing left out of the intel mails

Asked for by the owner on 2026-12-31 ("把这两个小问题也修复了吧，不要做硬的数量限制，优先保证没有遗漏"). Risk: ordinary code.

**Goal.** A mail leaves out nothing because of a number that somebody chose, and a busy model costs time, not a part.

| Point | Acceptance |
|---|---|
| Busy model | A request of a mail that meets a 429 or 529 is sent again every 15 seconds; all requests of one mail share 8 minutes, so that the task ends before its time limit. Only a busy model is waited for: no budget, no key or a refusal is an answer |
| Cause in the note | While the model is held back the note says why: `529 overloaded_error; asked again after 15:01:00 UTC` |
| Reports | Every video, event, theme and call of the period is listed. The limit of 10 events was reached in the reports of 12-28 and 12-29: 15 and 11 events belonged there |
| Long mails | A mail goes out whole. Gmail folds what comes after 102 KB behind a link; the points of the videos stand last |

Rankings and summaries keep their size: 先看这 (5 of the events listed below it), 市场热点 (8) and 今日总结 (8 topics,
the 6 points each that the owner chose).

- [x] Tests first, then the code; full suite on Python 3.12 (794 tests).
- [x] Independent review.
- [x] Merge, push, update of miner-intel (live since 2026-12-31 15:17 ET).
