# Intel: every view is told, what the lists talk about most, and days without trading

Approved by the owner on 2026-12-31. Risk: ordinary code.

**Goal.** Every mail sums up everything the lists Influencers, Traders and Macro said in its period, shows what most of
their members talk about, and mails go on every two hours when the exchange is closed, with a summary at 22:00.

**Why.** The premarket brief of 2026-12-31 told 8 subjects of 65 posts by 26 influencers. A cap on subjects hides views,
and a prompt that is cut loses posts without a trace.

**Design.**

- Each post is either behind a view or named in `left_out` by the model. Posts in neither are asked about once more, and
  what is still missing is told in the words of its annotation. Long periods are asked in several requests.
- Macro tells facts, statistics and charts too, also those the media report. For Macro and Traders the annotation's
  `market_relevant` does not matter, since it misses statistics and charts without words.
- Hot spots count people, not posts, and the program counts: stocks by the tickers of the posts, themes by the posts the
  model names. News keeps its own heat by outlets.
- A day without trading comes from `exchange_calendars`: the calendar in MongoDB ends with the last session. Its evening
  report has the kind `close`, so that readers and the next brief need no third kind.

## Stories

- [x] **1. Days without trading.** Mails at even hours from 06:00 to 20:00, the summary of the day at 22:00 with events,
      hot spots, views and videos, no premarket brief, no scores of an old close. At night only hot events, as before.
- [x] **2. Every view is told.** No cap on subjects or views, the section says how many people and posts it sums up and
      how many were left out. What one person said once stands in one line under 一人谈到. Views without
      news wait for the next mail, as before.
- [x] **3. 市场热点.** Before the views: how many people talk about a stock or theme in the period, in 24 hours and the
      day before, how many are for or against, and what they talk about. The day before is shown once the lists are
      two days old. Of the 0.50 USD a day the views may use 0.30 and the hot spots 0.20.
- [x] **4. Left from the last batch.** A failure drops one section, not all; the end of the time of a task is no missing
      section; the summary of the day is asked before the views; a list that is turned off does not become news; a mail
      that needed two attempts told what the second one read; a post whose picture is refused is tried without it also
      when it is alone; links stay in a full mail as long as possible; the model may say that `$ES` or one of five
      other codes means the future and not the company; irony counts for what its author means.
- [ ] Independent review, full suite on Python 3.12, merge, push, update of miner-intel.
