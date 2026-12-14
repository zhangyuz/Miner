"""Bounds of every intel read (the services cannot read ``intel.config``)."""

DEFAULT_LIMIT = 50
MAX_LIMIT = 200                 # rows per list answer
MAX_DETAIL_ITEMS = 500          # items of one story
DEFAULT_DETAIL_ITEMS = 100
DEFAULT_THEMES = 100
DEFAULT_METRICS = 60
MAX_METRICS = 500               # metric rows of one theme detail
TEXT_PREVIEW_CHARS = 600        # item text in lists (transcripts can be 100 kB)
MAX_TIME_MS = 5_000             # per Mongo query: a slow read fails instead of loading the server
POLL_SETTLE_S = 120             # fetch-time polling skips items fetched this recently (a round saves late)
MAX_ITEM_ID_CHARS = 300
MAX_MERGE_HOPS = 10             # merged_into chain followed to the surviving theme
SEARCH_DEFAULT_DAYS = 30
SEARCH_MAX_DAYS = 365
SEARCH_MAX_TERMS = 5
SEARCH_MAX_TERM_CHARS = 64
MAX_CONCURRENT_QUERIES = 2      # per process: intel reads share the production MongoDB with the daily chain
QUERY_SLOT_WAIT_S = 5.0         # a read waits this long for a slot, then fails as Busy (retryable)
