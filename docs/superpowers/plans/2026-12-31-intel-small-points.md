# Small points of the intel mails

Approved by the owner on 2026-12-31 ("修复情报邮件的小问题"). Risk: ordinary code.

**Goal.** Nothing somebody said gets lost without a word, and a mail says nothing untrue about itself.

| Point | Acceptance |
|---|---|
| Days without a summary | A report starts after the last one that reached somebody, up to four days back: the videos of a weekend whose summaries failed are in the brief of the next trading day, also over a holiday |
| One lost request | The first request of a list gets a second try; an outage costs two requests a list |
| Posts no answer could be read about | They are told as annotated and are not counted as chatter |
| Points with numbers | A point with a number that was not said before is told, however many of its words were |
| Shortened report | 要点见文末 is true: every video keeps its summary at the end; only tables lose rows |
| Tests | They notice a change of the lengths of posts and quotes, the overlap of a repeated point, the size of the second round and the time in the key of a halt |

- [x] Six points, each with a test that failed first (the last one: a test that fails when the value changes).
- [x] Independent review, full suite on Python 3.12 (793 tests).
- [x] Merge, push, update of miner-intel (live since 14:16 ET).

**Left for the next batch.** After a 429 or 529 the second try of a request is refused by the backoff of 60 seconds, and
the note names the backoff instead of the cause. Of more than five videos in a long period the older ones are left out
without a word.
