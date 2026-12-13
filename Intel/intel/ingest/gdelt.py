"""GDELT DOC 2.0 API client (free, no key): news-volume timelines for theme attention and replay.

``build_query`` turns theme keywords into a GDELT query; ``GdeltClient.timeline`` returns per-bucket
article counts (``value``) and GDELT's total monitored articles (``norm``) for a half-open window
``[start, end)`` at day, hour or 15-minute resolution. Everything is naive UTC. No Mongo: responses
are cached on disk, one JSON file per request. Plan: docs/superpowers/plans/2026-12-13-intel-wp1.4.md.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path

from intel.config.defaults import GdeltClient as GdeltClientCfg
from intel.contracts import utcnow

log = logging.getLogger(__name__)

ENGLISH = 'sourcelang:english'
_NOT_ALLOWED = re.compile(r"[^A-Za-z0-9 .&'\-]")   # quotes, parens, colons and other syntax go
_SPACES = re.compile(r'\s+')


def _clean(keyword: str) -> str:
    words = _SPACES.sub(' ', _NOT_ALLOWED.sub(' ', keyword)).split(' ')
    return ' '.join(w.strip(".-'") for w in words if w.strip(".-'"))


def build_query(keywords: Iterable[str], cfg: GdeltClientCfg, *, english: bool = True) -> str:
    """One GDELT query OR-ing the usable keywords; ``ValueError`` if none is usable.

    Non-ASCII keywords are dropped (they cannot match English sources), single words shorter than
    ``min_keyword_chars`` are dropped (GDELT rejects them), phrases are quoted, duplicates are removed
    case-insensitively, and terms stop at ``max_terms`` or before the query passes ``max_query_chars``.
    GDELT allows one flat OR group in parentheses and no parentheses around a single term.
    """
    suffix = f' {ENGLISH}' if english else ''
    terms: list[str] = []
    seen: set[str] = set()
    for raw in keywords:
        if not raw.isascii():
            continue
        cleaned = _clean(raw)
        if not cleaned or cleaned.lower() in seen:
            continue
        if ' ' not in cleaned and len(cleaned) < cfg.min_keyword_chars:
            continue
        term = f'"{cleaned}"' if ' ' in cleaned else cleaned
        candidate = terms + [term]
        if len(candidate) > cfg.max_terms or len(_join(candidate) + suffix) > cfg.max_query_chars:
            break
        terms = candidate
        seen.add(cleaned.lower())
    if not terms:
        raise ValueError('no usable GDELT keyword')
    return _join(terms) + suffix


def _join(terms: list[str]) -> str:
    return terms[0] if len(terms) == 1 else f'({" OR ".join(terms)})'


class RateLimiter:
    """Strict spacing between request starts, shared by every caller holding this instance.

    ``wait`` holds the lock while sleeping so concurrent callers queue one interval apart;
    ``defer`` (after a 429 or a failure) pushes the next allowed start out for everyone.
    """

    def __init__(self, monotonic: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self._monotonic = monotonic
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next: float | None = None

    def wait(self, min_interval_s: float) -> None:
        with self._lock:
            now = self._monotonic()
            if self._next is not None and now < self._next:
                self._sleep(self._next - now)
                now = self._next
            self._next = now + min_interval_s

    def defer(self, seconds: float) -> None:
        with self._lock:
            target = self._monotonic() + seconds
            self._next = target if self._next is None else max(self._next, target)


LIMITER = RateLimiter()   # one per process: every GdeltClient shares it by default


class DiskCache:
    """One JSON file per request: ``<root>/<key[:2]>/<key>.json`` = {params, fetched_at, body}."""

    def __init__(self, root: Path | str, now: Callable[[], datetime] = utcnow):
        self.root = Path(root).expanduser()
        self._now = now

    @staticmethod
    def _canonical(params: dict) -> str:
        return json.dumps(params, sort_keys=True, separators=(',', ':'))

    def path(self, params: dict) -> Path:
        key = hashlib.sha256(self._canonical(params).encode()).hexdigest()
        return self.root / key[:2] / f'{key}.json'

    def get(self, params: dict, max_age_s: float | None) -> dict | None:
        """The cached body, or None if absent, unreadable, for other params, or older than ``max_age_s``."""
        path = self.path(params)
        try:
            entry = json.loads(path.read_text())
            if self._canonical(entry['params']) != self._canonical(params):
                return None
            fetched_at = datetime.fromisoformat(entry['fetched_at'])
            body = entry['body']
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning('ignoring unreadable GDELT cache file %s: %s', path, exc)
            return None
        if max_age_s is not None and (self._now() - fetched_at).total_seconds() > max_age_s:
            return None
        return body

    def put(self, params: dict, body: dict) -> None:
        path = self.path(params)
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = {'params': params, 'fetched_at': self._now().isoformat(), 'body': body}
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.tmp-', suffix='.json')
        try:
            with os.fdopen(fd, 'w') as fh:
                json.dump(entry, fh, separators=(',', ':'))
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
