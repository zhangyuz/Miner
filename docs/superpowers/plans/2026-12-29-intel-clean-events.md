# Epic: hot events that are events, and briefs that repeat nothing

**Goal:** Every entry of 热门事件 is one real event, and nothing a mail already told comes back in the next brief,
neither in 热门事件 nor in "先看这 N 条".

**Risk tier:** ordinary code (mutation checks on the touched functions). **Approval:** once, for the whole Epic.

## What was measured (4,552 posts, 2,503 stories; the premarket brief of 12-29 and the close brief of 12-28)
- Wrong entries come from opinions: year-end reviews and similar posts resemble each other and fall into one story. Real
  events consist almost only of posts that report facts (11 of 12, 13 of 13), mixed stories hardly at all (4 of 33,
  1 of 18).
- Counting only the authors of fact posts makes all 20 entries of the two briefs one real event each. It leaves 30 and 15
  events to choose 10 from.
- Stricter similarity thresholds do not help: they split the largest event into 55 to 97 stories (37 today) and lose
  others.
- Repeats come through because the comparison reads the first post of a story, while the reader sees the headline that the
  model wrote. Comparing the shown headlines gives 0.86 and 0.60 for the two real repeats and at most 0.45 for the other
  eight, so the present limit of 0.5 separates them.
- Short headlines bring a new risk: "英伟达财报超预期" and "博通财报超预期" share 0.67 of their words. Tickers tell them
  apart, and the two real repeats have none, so they are still found.
- "先看这 N 条" is written without knowing what was told, so it repeated two older events.

## Story 1: only posts that report the event make it hot
`brief._top_stories` reads the posts with `ann.is_fact` not false, as it already does for `ann.market_relevant`.
- [ ] A story with five authors of opinions and one of a fact is not listed.
- [ ] A story with two authors of facts and three of opinions is listed as "2 位作者", with title, tickers, points and
      sources from the fact posts only.
- [ ] A post without an annotation still counts, so an outage of the model does not empty the section.
- [ ] Order and minimum (2 authors) follow the counted authors.

## Story 2: a brief compares what the reader saw
`Brief` gets `titles: list[str] = []`, the shown headlines in the order of `story_ids`. `story_section` offers up to 15
events that no mail has told by id; `retell` writes their headlines; one function in `brief.py` then drops the repeats and
keeps 10: `def fresh(blocks: Sequence[Block], told: Sequence[Block], limit: int) -> tuple[Block, ...]`. A told line is a
`Block` with its headline and, for a story, its tickers. The filter by words leaves `story_section`, so there is one place
that decides. Two headlines repeat each other when their words do (limit 0.5, as today) and their tickers do not
contradict it: two sets of tickers without a common one are two events.
- [ ] An event whose headline repeats a headline of the previous brief, a breaking mail or a digest line of the 48 hours
      before is dropped, although its first post reads differently.
- [ ] Two candidates of one brief with the same headline appear once.
- [ ] "英伟达财报超预期" (NVDA) stays after "博通财报超预期" (AVGO) was told; without tickers on one side words decide.
- [ ] A dropped event makes room for the next one: 12 candidates with 2 repeats give 10 entries.
- [ ] Without an answer of the model the collected titles go through the same filter.
- [ ] A brief stored before this change has no `titles`: its stories are compared by `story_title`, as today.
- [ ] A second attempt at a brief that reached one receiver keeps the first list of ids and titles.

## Story 3: "先看这 N 条" tells only what is new
The request to the model gets a part "已经发过的" with the same lines as Story 2; the prompt allows an older event only
with a new fact. The answer then goes through `fresh` too.
- [ ] The request holds the told headlines, and "无" when there are none.
- [ ] A line that repeats a told headline is dropped, and the heading counts the lines that are left.
- [ ] If nothing is left the box is missing and the rest of the brief is sent.

## Story 4: the small problems the owner picks
Chosen from the numbered list in the report of 12-29. Each becomes an acceptance criterion here before work starts.

## Not part of it
- Vectors, thresholds and the breaking mails stay as they are: counting facts would change 2 of 97 marked posts there.
- Mixed stories still exist in the database and in `/stories`; the brief no longer lists them.

## Review focus
- A real event told in opinions only (a rumour that many discuss): it is missing from 热门事件; 今日总结 has the same rule.
- Two companies without tickers on one side (a foreign company) still count as one event when their headlines share a
  pattern: count such cases in the replay.
- A development of a told event ("开始谈判" → "达成协议") must stay: test with the wording of a real pair.
- An event dropped as a repeat is not stored in `story_ids` or `titles`.

## Checks before the merge
- Full Intel suite on Python 3.12 before the first review and on the head to be merged; mutation checks on
  `_top_stories`, `_told_before`, `story_section`, `fresh`, `retell`, `run_brief`; one independent reviewer per round.
- Replay of all stored briefs since 12-26 with real headlines, old against new, entries read one by one.
- Extra cost: about 0.03 USD a day (five more headlines and at most 2,500 more tokens per brief).
- Production: only the intel service is updated; the way back is the image tag of today.
