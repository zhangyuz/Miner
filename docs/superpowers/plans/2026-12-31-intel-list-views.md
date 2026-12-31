# Intel: each X list is treated in its own way

Approved by the owner on 2026-12-30. Risk: ordinary code.

**Goal.** The lists Official and Breaking stay news. What the lists Macro, Influencers and Traders say goes into sections
of its own, in the hourly mail, the premarket brief and the close report, each for its own period.

**Why.** Heat counts how many media report an event, so a blogger must not count as one. Opinions were left out of every
mail, although they are the use of these three lists: of 190 relevant posts of Influencers in four days the media had
told 107. Two thirds of the relevant posts of Traders carry a picture, often the chart with the levels.

**Design.**

- `Source.desk` says how a list is treated: `news` (default), `macro`, `influencers` or `traders`. The command
  `python -m intel.sources desk <key> <desk>` sets it. A post that is in a list of the desk `news` is news, whatever
  other list it is in.
- A list also stores the posts its members quote or repost. A member of a list is an author with a post of the last 14
  days nobody in the list refers to; only posts of members are views, the quoted text is read with them.
- Views are chosen by the time of their annotation. The hourly mail tells those since the last mail of any kind; the
  brief and the report sum up their whole period and may repeat the hourly mails, like the summary of the day.
- `Alert.views` keeps the lines of a mail, so that the same view of the same person is not written again.
- A fact the media tell too is left out of the views.

## Stories

- [x] **1. Only news makes heat.** Events, their heat and the summary of the day leave out posts that only the lists of
      the other desks have.
- [x] **2. Pictures are read.** Posts of these desks are annotated together with their pictures; what a chart shows is
      kept in `Item.chart_zh`. A picture that cannot be loaded costs nothing but itself.
- [x] **3. Three sections.** 交易员看法 by stock, with our own signal of the stock (close against EMA10 and EMA20, last
      Wedge Pop or Drop within ten sessions, watchlist); 宏观看法 by topic, with where they disagree; 大V看法 by stock and
      theme, with the count of bulls and bears and what changed. A section that fails is left out with a note.
- [x] **4. Left from the last batches.** Tests of the feed intervals: a connection error keeps the interval, refused and
      then old news, `failing` ends with the recovery. The README says the back-off is per feed with an own interval.
- [ ] Independent review, full suite on Python 3.12, merge, push, update of miner-intel, desks set in production.
