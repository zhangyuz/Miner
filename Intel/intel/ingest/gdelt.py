"""GDELT DOC 2.0 API client (free, no key): news-volume timelines for theme attention and replay.

``build_query`` turns theme keywords into a GDELT query; ``GdeltClient.timeline`` returns per-bucket
article counts (``value``) and GDELT's total monitored articles (``norm``) for a half-open window
``[start, end)`` at day, hour or 15-minute resolution. Everything is naive UTC. No Mongo: settled
responses are cached on disk (one JSON file per request), recent ones in memory for a short TTL. Plan: docs/superpowers/plans/2026-12-13-intel-wp1.4.md.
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
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from pathlib import Path

import requests

from intel.config.defaults import GdeltClient as GdeltClientCfg
from intel.config.defaults import IntelSettings
from intel.contracts import utcnow

log = logging.getLogger(__name__)

ENGLISH = 'sourcelang:english'
_QUERY_SYNTAX_OR_OTHER = re.compile(r"[^A-Za-z0-9 .&'\-]")
_SPACES = re.compile(r'\s+')
_BARE_WORDS_READ_AS_OPERATORS = frozenset({'AND', 'OR', 'NOT'})


def _clean(keyword: str) -> str:
    """``keyword`` without quotes, parentheses, colons or other query syntax."""
    words = _SPACES.sub(' ', _QUERY_SYNTAX_OR_OTHER.sub(' ', keyword)).split(' ')
    return ' '.join(w.strip(".-'") for w in words if w.strip(".-'"))


def query_terms(keywords: Iterable[str], cfg: GdeltClientCfg, *, english: bool = True) -> list[str]:
    """The usable keywords as GDELT query terms; ``ValueError`` if none is usable.

    Non-ASCII keywords are dropped (they cannot match English sources), single words shorter than
    ``min_keyword_chars`` (GDELT rejects them) and bare AND/OR/NOT are dropped, phrases and words with
    punctuation (GLP-1, AT&T) are quoted so GDELT reads them as one term, duplicates are removed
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
        single_word = ' ' not in cleaned
        if single_word and (len(cleaned) < cfg.min_keyword_chars
                            or cleaned.upper() in _BARE_WORDS_READ_AS_OPERATORS):
            continue
        term = cleaned if cleaned.isalnum() else f'"{cleaned}"'
        candidate = terms + [term]
        if len(candidate) > cfg.max_terms or len(_join(candidate) + suffix) > cfg.max_query_chars:
            break
        terms = candidate
        seen.add(cleaned.lower())
    if not terms:
        raise ValueError('no usable GDELT keyword')
    return terms


def build_query(keywords: Iterable[str], cfg: GdeltClientCfg, *, english: bool = True) -> str:
    """One GDELT query OR-ing ``query_terms``."""
    return _join(query_terms(keywords, cfg, english=english)) + (f' {ENGLISH}' if english else '')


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

    def wait(self, min_interval_s: float, max_wait_s: float | None = None) -> bool:
        """Sleep until this caller may start a request and reserve the slot. If that would take longer
        than ``max_wait_s``, return False at once without sleeping or reserving."""
        with self._lock:
            now = self._monotonic()
            if self._next is not None and now < self._next:
                if max_wait_s is not None and self._next - now > max_wait_s:
                    return False
                self._sleep(self._next - now)
                now = self._next
            self._next = now + min_interval_s
            return True

    def defer(self, seconds: float) -> None:
        with self._lock:
            target = self._monotonic() + seconds
            self._next = target if self._next is None else max(self._next, target)


LIMITER = RateLimiter()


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

    def get(self, params: dict, max_age_s: float | None,
            final_after: datetime | None = None) -> dict | None:
        """The cached body, or None if absent, unreadable or for other params. An entry fetched at or
        after ``final_after`` is final (served forever); any other is served for ``max_age_s``."""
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
        if final_after is not None and fetched_at >= final_after:
            return body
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


class Resolution(StrEnum):
    DAY = 'day'
    HOUR = 'hour'
    MIN15 = '15min'


_STEP = {Resolution.DAY: timedelta(days=1), Resolution.HOUR: timedelta(hours=1),
         Resolution.MIN15: timedelta(minutes=15)}
_GDELT_LABELS = {'day': Resolution.DAY, 'hour': Resolution.HOUR, '15m': Resolution.MIN15}
CACHE_SCHEMA = 1
GDELT_TIME = '%Y%m%d%H%M%S'
_GDELT_ROW_TIME = '%Y%m%dT%H%M%SZ'
_EMAIL = re.compile(r'\S+@\S+')


@dataclass(frozen=True)
class VolumePoint:
    """One bucket: ``value`` matching articles, ``norm`` all articles GDELT monitored then (as GDELT
    reports it; the replay's own count of the article lists: all English ones). Compare across time with ``share``: GDELT's coverage fell ~15x during late 2026.
    ``ts`` is the bucket start, naive UTC."""
    ts: datetime
    value: int
    norm: int

    @property
    def share(self) -> float | None:
        return self.value / self.norm if self.norm else None


class GdeltError(RuntimeError):
    """GDELT did not give a usable answer (after retries, or a response of an unexpected shape)."""


class GdeltQueryError(GdeltError):
    """GDELT rejected the query itself; retrying cannot help."""


class GdeltRateLimited(GdeltError):
    """Retries ran out on GDELT's rate limit. Callers should stop the run, not try the next query."""


class GdeltBlocked(GdeltError):
    """GDELT refuses this client (401/403), or nothing is left to ask with. Stop; asking again makes it worse."""


class GdeltCoarseResolution(GdeltError):
    """GDELT answered with buckets longer than asked for; the same window will always do so."""


class GdeltDeadlineExceeded(GdeltError):
    """The caller's deadline passed (or the next wait would pass it); nothing was slept or sent."""


BLOCKED_STATUSES = (401, 403)


def is_rate_limited(status: int, text: str) -> bool:
    """A 429, or GDELT's limit notice sent as plain text with another status."""
    return status == 429 or (not text.lstrip().startswith('{') and 'limit requests' in text.lower())


class _Transient(Exception):
    def __init__(self, reason: str, rate_limited: bool = False):
        super().__init__(reason)
        self.rate_limited = rate_limited


def _scrub(text: str, limit: int = 200) -> str:
    return _EMAIL.sub('<email>', text.strip())[:limit]


def _naive_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def gdelt_time(text: str) -> datetime:
    """A ``startdatetime`` / ``enddatetime`` request parameter as naive UTC."""
    return datetime.strptime(text, GDELT_TIME)


def _floor(value: datetime, step: timedelta) -> datetime:
    return datetime.min + (value - datetime.min) // step * step


def _ceil(value: datetime, step: timedelta) -> datetime:
    floored = _floor(value, step)
    return floored if floored == value else floored + step


class GdeltClient:
    """DOC 2.0 ``TimelineVolRaw`` client. Shares ``LIMITER`` with every client in the process.

    A chunk is final once GDELT had ``settle_hours`` to fill it, judged by the fetch time of the cache
    entry itself, so a chunk fetched while still filling is never promoted by today's clock. Final
    chunks go to the disk cache; chunks fetched before they settled are kept for ``recent_ttl_s`` in
    memory only, so the disk does not grow with every hourly run. ``CACHE_SCHEMA`` is part of every
    cache key: bump it when the meaning of a cached body changes (mode, parsing assumptions), so old
    entries miss. A fetched body is parsed (validated) before it is cached.
    """

    MODE = 'TimelineVolRaw'

    def __init__(self, settings: IntelSettings, *, session: requests.Session | None = None,
                 limiter: RateLimiter = LIMITER, cache: DiskCache | None = None,
                 now: Callable[[], datetime] = utcnow):
        self._rate = settings.gdelt
        self._cfg = settings.gdelt_client
        self._session = session or requests.Session()
        self._limiter = limiter
        self._cache = cache or DiskCache(self._cfg.cache_dir, now=now)
        self._now = now
        self._recent: dict[str, tuple[datetime, dict]] = {}
        self._recent_lock = threading.Lock()

    def timeline(self, query: str, start: datetime, end: datetime,
                 resolution: Resolution | str = Resolution.DAY, *,
                 deadline: datetime | None = None) -> list[VolumePoint]:
        """Buckets of ``[start, end)`` at ``resolution``, oldest first. Buckets GDELT has no data for are
        absent (not zero). ``start`` is floored and ``end`` ceiled to the bucket size; a bucket that
        contains "now" is partial.

        ``deadline`` (naive UTC) bounds the run: a request or wait that would start or end after it
        raises ``GdeltDeadlineExceeded`` instead; cached chunks are still served.

        Hour/15-min chunks sit on a fixed grid so a sliding window (the hourly theme run) asks the same
        settled chunks again and finds them cached. Daily chunks start at the window instead: extending
        back to a grid point could cross GDELT's one-year horizon."""
        resolution = Resolution(resolution)
        step = _STEP[resolution]
        start, end = _naive_utc(start), _naive_utc(end)
        if end <= start:
            raise ValueError(f'empty GDELT window: {start} .. {end}')
        if end - start > timedelta(days=self._rate.max_timespan_days):
            raise ValueError(f'GDELT window longer than {self._rate.max_timespan_days} days: {start} .. {end}')
        start, end = _floor(start, step), _ceil(end, step)
        chunk = timedelta(hours=self._cfg.chunk_hours[resolution.value])
        lo = start if resolution is Resolution.DAY else _floor(start, chunk)
        buckets: dict[datetime, list[int]] = {}
        while lo < end:
            hi = min(lo + chunk, end)
            for ts, value, norm in self._chunk(query, lo, hi, resolution, deadline):
                if ts >= start:
                    bucket = buckets.setdefault(_floor(ts, step), [0, 0])
                    bucket[0] += value
                    bucket[1] += norm
            lo = hi
        return [VolumePoint(ts, v, n) for ts, (v, n) in sorted(buckets.items())]

    def timeline_volume(self, query: str, start: datetime, end: datetime,
                        resolution: Resolution | str = Resolution.DAY, *, normalized: bool = False,
                        deadline: datetime | None = None) -> list[tuple[datetime, float]]:
        """``(bucket start, article count)``, or with ``normalized`` the share of all monitored
        articles (``value / norm``; use it to compare across time, GDELT's coverage varies a lot)."""
        points = self.timeline(query, start, end, resolution, deadline=deadline)
        if normalized:
            return [(p.ts, p.share) for p in points if p.share is not None]
        return [(p.ts, p.value) for p in points]

    def _chunk(self, query: str, lo: datetime, hi: datetime, resolution: Resolution,
               deadline: datetime | None) -> list[tuple[datetime, int, int]]:
        gdelt_inclusive_end = hi - timedelta(seconds=1)
        params = {'query': query, 'mode': self.MODE, 'format': 'json',
                  'startdatetime': lo.strftime(GDELT_TIME),
                  'enddatetime': gdelt_inclusive_end.strftime(GDELT_TIME)}
        final_after = hi + timedelta(hours=self._cfg.settle_hours)
        key = {'schema': CACHE_SCHEMA, 'base_url': self._cfg.base_url, **params}
        body = self._cache.get(key, self._cfg.recent_ttl_s, final_after=final_after)
        if body is None:
            body = self._recent_get(key)
        if body is None:
            body = self._fetch(params, deadline)
            rows = parse_timeline(body, resolution)
            if self._now() >= final_after:
                self._cache.put(key, body)
            else:
                self._recent_put(key, body)
        else:
            rows = parse_timeline(body, resolution)
        return [r for r in rows if lo <= r[0] < hi]

    def _recent_get(self, cache_key: dict) -> dict | None:
        key = DiskCache._canonical(cache_key)
        with self._recent_lock:
            hit = self._recent.get(key)
        if hit is None or (self._now() - hit[0]).total_seconds() > self._cfg.recent_ttl_s:
            return None
        return hit[1]

    def _recent_put(self, cache_key: dict, body: dict) -> None:
        now, ttl = self._now(), self._cfg.recent_ttl_s
        with self._recent_lock:
            for key in [k for k, (at, _) in self._recent.items() if (now - at).total_seconds() > ttl]:
                del self._recent[key]
            self._recent[DiskCache._canonical(cache_key)] = (now, body)

    def _fetch(self, params: dict, deadline: datetime | None) -> dict:
        cfg = self._cfg
        last: _Transient | None = None
        for attempt in range(cfg.max_attempts):
            max_wait = None if deadline is None else (deadline - self._now()).total_seconds()
            if (max_wait is not None and max_wait <= 0) or \
                    not self._limiter.wait(self._rate.min_interval_s, max_wait):
                raise GdeltDeadlineExceeded(f'GDELT deadline {deadline} reached'
                                            + (f' after: {last}' if last else ''))
            try:
                return self._request(params)
            except _Transient as exc:
                last = exc
            delay = min(cfg.backoff_max_s, cfg.backoff_base_s * 2 ** attempt)
            if attempt + 1 < cfg.max_attempts:
                log.warning('GDELT attempt %d/%d failed (%s); next try in >= %.0f s',
                            attempt + 1, cfg.max_attempts, last, delay)
                self._limiter.defer(delay)
        error = GdeltRateLimited if last.rate_limited else GdeltError
        raise error(f'GDELT failed after {cfg.max_attempts} attempts: {last}')

    def _request(self, params: dict) -> dict:
        """One GET. A rate-limit error carries no body text: GDELT's body has a contact address."""
        try:
            resp = self._session.get(self._cfg.base_url, params=params, timeout=self._cfg.timeout_s,
                                     headers={'User-Agent': self._cfg.user_agent})
        except requests.RequestException as exc:
            raise _Transient(f'{type(exc).__name__}') from exc
        status, text = resp.status_code, (resp.text or '').strip()
        if is_rate_limited(status, text):
            raise _Transient(f'HTTP {status} rate limited', rate_limited=True)
        if status >= 500:
            raise _Transient(f'HTTP {status}')
        if status in BLOCKED_STATUSES:
            raise GdeltBlocked(f'GDELT HTTP {status}')
        if status != 200:
            raise GdeltQueryError(f'GDELT HTTP {status}: {_scrub(text)}')
        if not text:
            raise _Transient('empty body')
        if text.startswith('<'):
            raise _Transient('HTML body')
        try:
            body = json.loads(text)
        except ValueError:
            if text.startswith('{'):
                raise _Transient('truncated JSON body') from None
            raise GdeltQueryError(f'GDELT rejected the query: {_scrub(text)}') from None
        if not isinstance(body, dict):
            raise GdeltError(f'unexpected GDELT body: {_scrub(text, 80)}')
        return body


def parse_timeline(body: dict, wanted: Resolution) -> list[tuple[datetime, int, int]]:
    """Rows of a ``TimelineVolRaw`` JSON body; ``GdeltError`` on any unexpected shape or a resolution
    coarser than ``wanted`` (finer rows are summed up by the caller). ``_GDELT_LABELS`` holds the
    ``query_details.date_resolution`` labels seen live 2026-12-13; other resolutions are inferred from
    the timestamps."""
    try:
        series = body.get('timeline') or []
        data = series[0]['data'] if series else []
        rows = [(datetime.strptime(r['date'], _GDELT_ROW_TIME), int(r['value']), int(r['norm']))
                for r in data]
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise GdeltError(f'unexpected GDELT timeline shape: {exc!r}') from exc
    if rows:
        label = (body.get('query_details') or {}).get('date_resolution')
        got = _GDELT_LABELS.get(label)
        if got is None:
            got = _infer_resolution([r[0] for r in rows])
            log.warning('unknown GDELT date_resolution %r; timestamps suggest %s', label, got)
        if _STEP[got] > _STEP[wanted]:
            raise GdeltCoarseResolution(f'GDELT returned {got} buckets, {wanted} requested')
        if _longer_than_daily([r[0] for r in rows]):
            raise GdeltCoarseResolution(f'GDELT returned buckets longer than a day (labelled {label!r})')
    return rows


def _longer_than_daily(stamps: list[datetime]) -> bool:
    """No two neighbours within a day: single missing days cannot explain that over several rows."""
    return len(stamps) > 2 and min(b - a for a, b in zip(stamps, stamps[1:])) > _STEP[Resolution.DAY]


def _infer_resolution(stamps: list[datetime]) -> Resolution:
    """The finest bucket size the timestamps prove. All-midnight rows count as daily (the safe side)."""
    if any(ts.minute for ts in stamps):
        return Resolution.MIN15
    if any(ts.hour for ts in stamps):
        return Resolution.HOUR
    return Resolution.DAY
