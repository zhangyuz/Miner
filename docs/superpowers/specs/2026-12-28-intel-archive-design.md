# Intel: an archive of originals for later backtests

Owner, 2026-12-28: every original is saved to the database as soon as it is fetched, with title, text, publication time,
author, source and whatever else is needed, so that point-in-time data is available when we need it.

## What is missing today
`intel_item` is insert-only, and says when we fetched each item. But it cuts news texts to 2,000 characters, drops entries
that a filter rejects, never sees a later change of a headline, keeps no counts of likes or followers, and does not tell
"no news" from "we were not reading". A transcript does not say when we got it.

## Stories
1. **Every original is kept in full.** Each post, feed entry, video listing and transcript goes to `intel_original` before
   any filter: title, text, author (id, handle, shown name), source, link, language, stated publication time, time of
   fetching, and `raw`: all fields that the source sent. Nothing in the collection is ever changed.
2. **A change is a new version.** When title or text differ from the newest version of the same source, another document is
   added. Changed counters alone add nothing.
3. **Reading as of a moment.** `originals_as_of(db, at)` gives, for each original, the newest version fetched up to `at`.
   It never looks at the publication time, which a source can set to anything.
4. **Gaps are visible.** `intel_reading` holds, per source, the spans in which it was read without a break.
5. **A backup every night** of all `intel_*` collections, read back after writing, outside Docker on the internal disk. A
   missing backup is mailed by the health check. The copy on the external disk is a job of the host.

## Shape
| `intel_original` | |
|---|---|
| key | `item_id`, `part` (`entry` or `transcript`), `source_key`, `fetched_at` |
| content | `title`, `text`, `url`, `lang`, `published_at` (empty when the source states none) |
| author | `author_id`, `author`, `author_name` |
| `version` | hash of title and text |
| `raw` | the fields as sent: for a post also likes, views, followers, links and media |

| `intel_reading` | |
|---|---|
| key | `source_key`, `since` |
| `until` | last successful reading; a pause of more than an hour starts a new span |

`store/originals.py` saves and reads both. The ingest modules only build `Original` objects. Items, stories and mails do
not read the archive.

## Decisions
- Database instead of files: one place, indexed, covered by the same backup.
- The parsed fields of a post instead of X's whole answer: they hold all that X shows of a post, at a third of the size.
- News: what the feeds send. Most send a summary, Reuters and the Fed only a title. Pages behind a subscription are not
  fetched.
- The items stored since 2026-12-27 are copied once, with an empty `version` and `raw`, and their own time of fetching.
- Stories, themes and scores are not archived: a backtest computes them again from the originals.

## Not in this batch
Full text of public government releases; pictures and videos; the archive in the API or on the website.
