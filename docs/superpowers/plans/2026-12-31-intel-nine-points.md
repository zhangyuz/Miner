# Intel: the nine points left by intel-true-news

Owner, 2026-12-31: "修复". Ordinary tier: mutation checks on the functions the change touches.

| # | point | change | test |
|---|---|---|---|
| 1 | A post that waited for days stands in the brief without its day | each event of a brief names the time of its first report, with the day when it is not today | test_brief_mail |
| 2 | A new detail of a quiet event is not shown | section 补充细节 with the details; the note holds only what has nothing new | test_digest |
| 3 | Several reports of one outlet have neither text nor points | the instructions go by the number of reports, not of outlets | real trial |
| 4 | An event of last evening may be told again in the morning | the instructions: the time after # is that of the mail, not of the event | real trial |
| 5 | An answer that ends with `schema_enforcement_failed` was refused only because its text does not parse | only an answer with `end_turn` is used | test_llm_claude |
| 6 | The instructions called every time inside a told line earlier than its mail | only the times of reports | reading |
| 7 | Opus 5 and 4.8, the models a refused request falls back to, were booked too low | their prices, 5 / 25 / 0.50 USD | test_llm_quota |
| 8 | Exports and trade balance of Korea were two lines | the instructions name the case and ask to look beyond the groups | real trial |
| 9 | News that only repeats told lines was called new | a headline with four fifths of its words and all its numbers in told lines of the last 12 hours is no news | test_digest |

Point 9 on the mails of 29 to 31 December: 505 lines were called new, 9 change; 8 repeat what was told, one (the copper
tariff with the rise of copper) adds a fact and stays visible under 持续发酵.

## Trials with the real model (three mails, 0.038 USD)

- Point 8: the exports and the trade balance of Korea are one line in the 20:00 mail of 31 December.
- Point 3: events of several reports have a text or points, except where the headline holds all there is.
- Point 4: in the 05:05 mail of 31 December no event of the evening before is told again without a new development. The
  mail really sent had no clear repeat either, so this shows no harm, not an improvement.
- Point 9: the jobless claims stand under 补充细节. Their text repeats a fact of another told line; one of nine details did.
