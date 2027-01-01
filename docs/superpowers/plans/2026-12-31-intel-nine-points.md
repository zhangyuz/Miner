# Intel: the nine points left by intel-true-news

Owner, 2026-12-31: "修复". Ordinary tier: mutation checks on the functions the change touches.

| # | point | change | test |
|---|---|---|---|
| 1 | A post that waited for days stands in the brief without its day | each event of a brief names the time of its first report, with the day when it is not today | test_brief_mail |
| 2 | A new detail of a quiet event is not shown | section 补充细节 with the details; the note holds only what has nothing new | test_digest |
| 3 | Several reports of one outlet have neither text nor points | the instructions go by the number of reports, not of outlets | real trial |
| 4 | An event of last evening may be told again in the morning | none: the mail of 1 January 06:00 knew what the evening had told | the real mail |
| 5 | An answer that ends with `schema_enforcement_failed` was refused only because its text does not parse | only an answer with `end_turn` is used | test_llm_claude |
| 6 | The instructions called every time inside a told line earlier than its mail | only the times of reports | reading |
| 7 | Opus 5 and 4.8, the models a refused request falls back to, were booked too low | their prices, 5 / 25 / 0.50 USD | test_llm_quota |
| 8 | Exports and trade balance of Korea were two lines | the instructions name the case and ask to look beyond the groups | real trial |
| 9 | News that only repeats told lines was called new | the instructions above; no rule in code | real trial |

## What the trials with the real model showed (16 answers, 0.109 USD)

- Point 3: events of several reports have a text or points, except where the headline holds all there is (one
  event of 95 lacked its reason).
- Point 8: the exports and the trade balance of Korea are one line in all three answers for the 20:00 mail of 31 December.
- Point 9: the jobless claims were a detail once and "already told" twice. Most other events with a repeated headline had
  new facts below it, but not all (see the next batch). A first version turned a headline made of told words into a
  detail. The review showed that it held back a whole night mail (31 December 05:05) and hid reversals, so it is gone.
- A sentence for point 4 ("what was told last evening is the same event this morning") is gone too: with it one answer
  of three called the close of the day a detail of the close of the day before.
- One answer of nine named told lines in `same` and had no events. Since `same` asks for the numbers of events only, none
  of seven did. Such an answer sends no mail; the next round asks again.

## For the next batch

- A repeat can still be called a new development: Trump undecided on Iran, 31 December 17:00, in both
  answers without the sentence on last evening and in none of the three with it. A wording that keeps both right is open.
- Event numbers and # numbers share one range; only the instructions keep told lines out of `same`.
- The text of a detail can repeat a fact of another told line (one of nine).
- `says_nothing_new` is a comparison of words, so a point of a view that reverses a told one can be left out (views.py).
