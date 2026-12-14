"""Bounds of every intel read (the services cannot read ``intel.config``).

- ``MAX_LIMIT``: rows per list answer; ``MAX_DETAIL_ITEMS``: items of one story; ``MAX_METRICS``:
  metric rows of one theme detail.
- ``TEXT_PREVIEW_CHARS``: item text in lists (transcripts can be 100 kB).
- ``MAX_TIME_MS``: per Mongo query, so a slow read fails instead of loading the server.
- ``POLL_SETTLE_S``: fetch-time polling skips items fetched this recently (a round saves late).
- ``MAX_MERGE_HOPS``: ``merged_into`` links followed to the surviving theme.
- ``MAX_CONCURRENT_QUERIES``: per process, because intel reads share the production MongoDB with the
  daily chain; a read waits ``QUERY_SLOT_WAIT_S`` for a slot, then fails as ``Busy`` (retryable).
"""

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_DETAIL_ITEMS = 500
DEFAULT_DETAIL_ITEMS = 100
DEFAULT_THEMES = 100
DEFAULT_METRICS = 60
MAX_METRICS = 500
TEXT_PREVIEW_CHARS = 600
MAX_TIME_MS = 5_000
POLL_SETTLE_S = 120
MAX_ITEM_ID_CHARS = 300
MAX_MERGE_HOPS = 10
SEARCH_DEFAULT_DAYS = 30
SEARCH_MAX_DAYS = 365
SEARCH_MAX_TERMS = 5
SEARCH_MAX_TERM_CHARS = 64
MAX_CONCURRENT_QUERIES = 2
QUERY_SLOT_WAIT_S = 5.0
