"""Replay attention counted from GDELT's Article List (GAL) instead of its search API, which refuses most requests.

GAL lists every article GDELT saw (title, summary, language, URL) as one static file a minute, back to 2020. A day is
about 1440 requests and 150 MB. A theme's ``value`` is the number of the day's distinct English articles whose title or
summary has one of its keywords, ``norm`` the number of distinct English articles. The search API reads whole
articles, so its values are higher: never mix the two in one points file.

Each counted day is one small JSON file, so an interrupted run continues where it stopped.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import re
import zlib
from collections import deque
from collections.abc import Iterator
from concurrent.futures import Executor, ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from time import sleep

import requests
from requests.adapters import HTTPAdapter

from intel.config.defaults import IntelSettings
from intel.evaluate.replay_data import Fetched, ReplayPlan
from intel.ingest.gdelt import VolumePoint, query_terms

log = logging.getLogger(__name__)

BASE_URL = 'https://data.gdeltproject.org/gdeltv3/gal'
USER_AGENT = 'miner-intel/0.1'
MINUTES_A_DAY = 24 * 60
TIMEOUT_S = (10, 60)
RETRY_WAITS_S = (2, 10, 30)
REFUSALS = frozenset({401, 403, 429})
MAX_INCOMPLETE_IN_A_ROW = 5
ENGLISH = 'en'
_WORD = re.compile(r'[a-z0-9]+')


class Refused(Exception):
    """GDELT refused a file; asking on would only make it worse."""


class DayIncomplete(Exception):
    """A file of the day could not be downloaded, so the day was not counted."""


def _spaced_words(text: str) -> str:
    return f' {" ".join(_WORD.findall(text.lower()))} '


@dataclass(frozen=True)
class Matcher:
    """``narrow``: theme key → the terms of its GDELT query; ``wide``: those and its dropped keywords."""
    narrow: dict[str, tuple[str, ...]]
    wide: dict[str, tuple[str, ...]]

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()[:16]

    def counted(self, title: str, summary: str) -> Iterator[tuple[str, bool]]:
        """(theme key, whether its narrow terms match) of every theme the article belongs to."""
        texts = _spaced_words(title), _spaced_words(summary)
        for key, terms in self.wide.items():
            if any(term in text for term in terms for text in texts):
                yield key, any(term in text for term in self.narrow[key] for text in texts)


def matcher_for(plan: ReplayPlan, settings: IntelSettings) -> Matcher:
    cfg = settings.gdelt_client
    unlimited = cfg.model_copy(update={'max_terms': 1000, 'max_query_chars': 100_000})

    def spaced(keywords: list[str], limits) -> tuple[str, ...]:
        return tuple(_spaced_words(term) for term in query_terms(keywords, limits))

    return Matcher(narrow={t.key: spaced(t.keywords, cfg) for t in plan.themes},
                   wide={t.key: spaced([*t.keywords, *t.dropped_keywords], unlimited) for t in plan.themes})


@dataclass(frozen=True)
class DayCount:
    """``counts``: theme key → [narrow, wide]; ``unreadable``: lines that are not an article."""
    articles: int
    unreadable: int
    counts: dict[str, list[int]]


def count_file(path: Path, matcher: Matcher) -> DayCount:
    seen, unreadable, counts = set(), 0, {key: [0, 0] for key in matcher.wide}
    with gzip.open(path, 'rt', encoding='utf-8', errors='replace') as lines:
        for line in lines:
            try:
                article = json.loads(line)
                url, language = article['url'], article['lang']
            except (ValueError, KeyError, TypeError):
                unreadable += 1
                continue
            if language != ENGLISH or url in seen:
                continue
            seen.add(url)
            for key, narrow in matcher.counted(article.get('title') or '', article.get('desc') or ''):
                counts[key][0] += narrow
                counts[key][1] += 1
    return DayCount(len(seen), unreadable, counts)


def _download(session: requests.Session, url: str) -> bytes | None:
    """The file at ``url``, checked to be whole; None when GDELT has none for that minute."""
    for wait in (*RETRY_WAITS_S, None):
        try:
            reply = session.get(url, headers={'User-Agent': USER_AGENT}, timeout=TIMEOUT_S)
            if reply.status_code == 404:
                return None
            if reply.status_code in REFUSALS:
                raise Refused(f'{url}: HTTP {reply.status_code}')
            if reply.status_code == 200:
                gzip.decompress(reply.content)
                return reply.content
            problem = f'HTTP {reply.status_code}'
        except (OSError, EOFError, zlib.error) as exc:
            problem = repr(exc)
        if wait is not None:
            sleep(wait)
    raise DayIncomplete(f'{url}: {problem}')


@dataclass(frozen=True)
class ArticleFiles:
    """One file a day in ``root``: the day's minute files joined. ``keep``: leave it there after counting."""
    root: Path
    connections: int
    keep: bool

    def day_file(self, day: date) -> Path:
        path = self.root / f'{day:%Y%m%d}.jsonl.gz'
        if path.exists():
            return path
        part = self.root / f'{day:%Y%m%d}.part'
        try:
            with part.open('wb') as out:
                for body in self._minutes(day):
                    out.write(body)
            os.replace(part, path)
        finally:
            part.unlink(missing_ok=True)
        return path

    def _minutes(self, day: date) -> Iterator[bytes]:
        midnight = datetime(day.year, day.month, day.day)
        urls = [f'{BASE_URL}/{midnight + timedelta(minutes=n):%Y%m%d%H%M}00.gal.json.gz' for n in range(MINUTES_A_DAY)]
        with requests.Session() as session, ThreadPoolExecutor(self.connections) as pool:
            session.mount('https://', HTTPAdapter(pool_maxsize=self.connections))
            try:
                for body in pool.map(partial(_download, session), urls):
                    if body is not None:
                        yield body
            finally:
                pool.shutdown(cancel_futures=True)

    def release(self, day: date) -> None:
        if not self.keep:
            (self.root / f'{day:%Y%m%d}.jsonl.gz').unlink(missing_ok=True)


def _count_path(counts: Path, day: date) -> Path:
    return counts / f'{day:%Y%m%d}.json'


def _read_count(counts: Path, day: date, matcher: Matcher) -> DayCount | None:
    path = _count_path(counts, day)
    if not path.exists():
        return None
    body = json.loads(path.read_text())
    return DayCount(**body['count']) if body['keywords'] == matcher.fingerprint else None


def _count_day(day: date, matcher: Matcher, files: ArticleFiles, counts: Path) -> DayCount:
    got = count_file(files.day_file(day), matcher)
    path = _count_path(counts, day)
    fresh = path.with_suffix('.new')
    fresh.write_text(json.dumps({'keywords': matcher.fingerprint, 'count': asdict(got)}))
    os.replace(fresh, path)
    files.release(day)
    return got


def _days(plan: ReplayPlan) -> list[date]:
    return [plan.fetch_start + timedelta(days=n) for n in range((plan.end - plan.fetch_start).days)]


def _pool(workers: int) -> Executor:
    return ProcessPoolExecutor(workers) if workers > 1 else ThreadPoolExecutor(1)


def count_days(plan: ReplayPlan, matcher: Matcher, files: ArticleFiles, counts: Path, workers: int) -> list[date]:
    """Count every day of the plan that has no count for these keywords, ``workers`` days at a time, and return the
    days still without one. ``MAX_INCOMPLETE_IN_A_ROW`` incomplete days end the run; so does ``Refused``, raised."""
    counts.mkdir(parents=True, exist_ok=True)
    waiting = deque(day for day in _days(plan) if _read_count(counts, day, matcher) is None)
    incomplete, in_a_row, running = [], 0, deque()
    with _pool(workers) as pool:
        while running or waiting:
            while waiting and len(running) < workers and in_a_row < MAX_INCOMPLETE_IN_A_ROW:
                day = waiting.popleft()
                running.append((day, pool.submit(_count_day, day, matcher, files, counts)))
            if not running:
                break
            day, future = running.popleft()
            try:
                got = future.result()
            except DayIncomplete as exc:
                incomplete.append(day)
                in_a_row += 1
                log.warning('%s not counted: %s', day, exc)
                continue
            in_a_row = 0
            log.info('%s: %d English articles, %d unreadable lines; %d days to go', day, got.articles, got.unreadable,
                     len(waiting) + len(running))
    return incomplete + list(waiting)


def article_points(plan: ReplayPlan, matcher: Matcher, counts: Path, *, wide: bool) -> Fetched:
    """Every theme's daily points; a day without English articles has none, like a day GDELT has no data for."""
    out = Fetched(points={theme.key: [] for theme in plan.themes})
    for day in _days(plan):
        got = _read_count(counts, day, matcher)
        if got is None:
            raise FileNotFoundError(f'{day} is not counted for these keywords')
        if got.articles:
            for key, points in out.points.items():
                points.append(VolumePoint(datetime(day.year, day.month, day.day), got.counts[key][wide], got.articles))
    return out
