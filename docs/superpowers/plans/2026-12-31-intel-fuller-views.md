# Intel: the views are told in full

Asked for by the owner on 2026-12-31. Risk: ordinary code.

**Goal.** The mails keep more of what the traders, the macro authors and the influencers say, and the points left open
by the last reviews are fixed.

**Why.** A view had 45 characters and one reason, and only a long post had a reason at all. Similar views of several
people became one. Half of the posts of Influencers never reached the model, because their annotation called them
irrelevant for US stocks. Of 50 quoted posts 22 were cut at 300 characters.

**Design.**

- Each person keeps their own view: one line with the judgement and as many points as the post has (reasons, numbers,
  levels, dates, conditions). A point that repeats the line is not shown.
- The model decides what is left out: adverts, greetings, private life, jokes without content, social news without
  relation to markets, and what the same person said in an earlier mail. The note of a section counts these.
- A request reads at most 12 posts or 8,000 characters. With 25 posts one answer reached its limit of 32,000 tokens.
  Low effort costs half, but it left out a third of the useful posts.
- The first part of a list is asked alone, so an outage costs one request a list.
- A mail above the size Gmail clips loses the appendix, links and rows of tables, never a view or its points. If that
  is not enough the whole mail goes out, because Gmail offers the whole of a mail it clips.

## Stories

- [x] **1. Fuller views** as designed above.
- [x] **2. Length of a mail.** Views keep their points, a table keeps its last row and the number of rows left out.
- [x] **3. Left from the last reviews.** A report starts where the last one that reached somebody ended, so videos of a
      day without a report are told. No request is begun when the time of the task is up. 本时段 in 市场热点 is the
      period of the mail. A missing summary at the weekend is reported in the same night.
- [x] **4. Sources.** Halts come from the public table of the NYSE, which lists all exchanges; the feed of Nasdaq
      answers most requests with a bot page. The two searches for Reuters are asked every 20 minutes instead of 15.
- [x] Independent review in two rounds, full suite on Python 3.12 (786 tests), cap of the views 0.80 USD a day.
- [x] Merge, push, update of miner-intel; `rss:nasdaq_halts` switched off and the interval of Reuters set in production.

**Left for the next batch.** A point with numbers of its own can count as nothing new. If both summaries of a weekend
are missing its videos are lost. One lost first request takes a list out of a report. Posts of an answer that is refused
twice count as chatter. Tests do not notice the lengths of posts and quotes. 要点见文末 in a shortened report.
