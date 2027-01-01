# Intel: what differs in one word is no repeat

Owner, 2027-01-01: "继续修复" (the points left by intel-nine-points). Ordinary tier: mutation checks on the functions
the change touches.

| # | point | change | test |
|---|---|---|---|
| 1 | A point of a view that reverses a told one in nearly the same words was left out | a point is a repeat only when each of its parts was said word for word | test_render, test_views |
| 2 | The same rule in the reports: an event with half its words in a told headline was left out before the model saw it | the model judges; the rule holds only for an event without an answer. The told headlines alike to an event come first, so that they are never cut off | test_brief_mail |
| 3 | A repeat called a new development ("Trump undecided on Iran") | the instructions: the same position again, or still no decision, is already told | real trial |
| 4 | The text of a detail repeated a told fact | the instructions: what stands in none of the told lines | real trial |
| 5 | Event numbers and # numbers shared one range | the numbers of told lines begin above those of the events | test_digest |
| 6 | Found in the trials: an answer with one line for 19 events; the rest stood in the mail as news, told or not | events without a line are asked about once more | test_digest, real trial |

## What was measured

- Point 1: of 1,904 recorded points the old rule left out 11, all near repeats of the headline above them. The new rule
  leaves out none of them, so now and then a point says again what its headline says.
- Point 2: since 28 December the old rule left out 5 of 47 events of the reports. None was a reversal; one had a new
  fact (Strategy bought back preferred shares). In the replay of the close report of 28 December the model shows that one
  and leaves out the other. On 31 December only 226 of 954 told headlines reached the model: an event it calls new is
  compared in words with the headlines it did not read.
- Point 3: in eleven of twelve answers with a line for it (14:00 and 17:00, 31 December) the undecided Trump is
  already told; the twelfth is the answer without thinking below. A first wording also called new numbers told (platinum
  down 29%), so the rule now says "no fact more".
- Point 6: none of the 35 hourly mails sent so far had such an answer. Of 22 first answers for the 17:00 mail four were
  bad, one of them with the old instructions: one had one line for 19 events, two had none, one had a line for each
  event but compared nothing with what was told. All four used few output tokens: the model had not thought. Asked
  again, it answered for all events that were left.
- 16 answers of the real model, 0.142 USD.

## For the next batch

- The hourly mail asks with effort `low`. With `medium` the answers without thinking may end, at a higher cost a day (now
  about 0.11 USD, cap 0.25): to be measured, and the owner decides.
- An answer with a line for each event that compares nothing is still taken as it is.
- From the review: the parts of a point are compared without their order ("NVDA：目标价 300" after "NVDA：目标价 200；AMD：
  目标价 300"); two events of one report retold in the same words both stand; the second question does not show what the
  first answer wrote, and a time limit during it loses the first answer; the lines at the top of a report still go
  through the comparison of words, also when they tell a development.
