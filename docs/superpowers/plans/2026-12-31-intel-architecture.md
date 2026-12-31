# Intel: one place for each thing

**Goal:** the same service in clearer code. Nothing the model, the database or a reader sees changes.

| Found | Now |
|---|---|
| `contracts.py` at 498 of 500 lines | a package: `base`, `items`, `themes`, `mails`, `rounds`; `from intel.contracts import …` as before |
| The prompts and answers of the annotation and the videos lay in `llm/`, all others beside their use | `process/annotation.py`, `process/videos.py`; `llm/` is only the client |
| Hourly mail, daily summary and views imported the brief for a few helpers about posts | `deliver/posts.py` |
| The live theme states were written out four times, the lengths of a headline and of a line twice | `LIVE_THEMES`, `HEADLINE_CHARS`, `LINE_CHARS` |
| `run_brief` and `retell` were the functions with the most branches | `_outside_window`; `_top`, `_by_number`, `_with_lines` |
| `scoring/attention.py` at 485 of 500 lines held the measures and the hourly round with its database work | `attention.py` measures, `hourly.py` runs beside `daily.py` |
| `render.py`, which draws the mail, also judged whether two texts tell the same news | `deliver/same_news.py` |
| Two functions called `item_text` with different meanings | the one of the embedding is `text_to_embed` |
| Values the last review found without a test | held: the wait of a mail against the task limits, `retry-after`, the annotation does not wait, every video on Discord |

Left as it is, after a look: functions with 11 to 14 branches that read from top to bottom (`collect_list`, `_cashtags`,
`GdeltClient._request`, `run_annotate_round`, `run_assign_round`); `forward_excess_from_bars`, which Research uses.

- [x] Prompts, answer schemas and stored documents compared before and after: identical.
- [x] First review of 5340b10af7: approved, 5 Minor, settled in the next commit together with the rows on `scoring/attention.py` and `render.py`.
- [x] Independent review of that commit.
- [x] Merge, push, update of miner-intel (31 December, 16:02 New York time).
