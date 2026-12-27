"""Replay attention counted from GDELT's Article List (GAL) instead of its search API, which refuses most requests.

GAL lists every article GDELT saw (title, summary, language, URL) as one static file a minute, back to 2020. A day is
about 1440 requests and 150 MB. A theme's ``value`` is the number of the day's distinct English articles whose title or
summary has one of its keywords, ``norm`` the number of distinct English articles. The search API reads whole
articles, so its values are higher: never mix the two in one points file.

Each counted day is one small JSON file, so an interrupted run continues where it stopped.
"""
from __future__ import annotations

import fcntl
import gzip
import hashlib
import json
import logging
import os
import re
import unicodedata
import zlib
from collections import deque
from collections.abc import Iterable, Iterator
from concurrent.futures import Executor, ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from time import sleep

import requests
from requests.adapters import HTTPAdapter

from intel.config.defaults import IntelSettings
from intel.evaluate.replay_data import Fetched, ReplayPlan, write_whole
from intel.ingest.gdelt import VolumePoint, query_terms

log = logging.getLogger(__name__)

BASE_URL = 'https://data.gdeltproject.org/gdeltv3/gal'
USER_AGENT = 'miner-intel/0.1'
MINUTES_A_DAY = 24 * 60
TIMEOUT_S = (10, 60)
RETRY_WAITS_S = (2, 10, 30)
REFUSALS = frozenset({401, 403, 429})
MAX_INCOMPLETE_IN_A_ROW = 5
MINUTES_AHEAD = 4
ENGLISH = 'en'
COUNTING_RULES = 1
END_OF_DAY = b'\x1f\x8b\x08\x00DAY.\x00\xff\x03\x00' + bytes(8)
_WORD = re.compile(r'[^\W_]+')


class Refused(Exception):
    """GDELT refused a file; asking on would only make it worse, so nothing more is asked."""


class AlreadyRunning(Exception):
    """Another run is using the directory."""


class DayIncomplete(Exception):
    """A file of the day could not be downloaded or read, so the day was not counted."""


def _spaced_words(text: str) -> str:
    return f' {" ".join(_WORD.findall(unicodedata.normalize("NFC", text.lower())))} '


@dataclass(frozen=True)
class Matcher:
    """``narrow``: theme key → the terms of its GDELT query; ``wide``: all its keywords, the dropped ones too."""
    narrow: dict[str, tuple[str, ...]]
    wide: dict[str, tuple[str, ...]]

    @property
    def fingerprint(self) -> str:
        """Stored with a count. Raise ``COUNTING_RULES`` when the matching or ``count_file`` changes, so that the
        counts made before are made again."""
        return hashlib.sha256(json.dumps([COUNTING_RULES, asdict(self)], sort_keys=True).encode()).hexdigest()[:16]

    def counted(self, title: str, summary: str) -> Iterator[tuple[str, bool]]:
        """(theme key, whether its narrow terms match) of every theme the article belongs to."""
        texts = _spaced_words(title), _spaced_words(summary)
        for key, terms in self.wide.items():
            if any(term in text for term in terms for text in texts):
                yield key, any(term in text for term in self.narrow[key] for text in texts)


def matcher_for(plan: ReplayPlan, settings: IntelSettings) -> Matcher:
    def spaced(keywords: Iterable[str]) -> tuple[str, ...]:
        return tuple(words for keyword in keywords if (words := _spaced_words(keyword)).strip())

    return Matcher(narrow={t.key: spaced(query_terms(t.keywords, settings.gdelt_client)) for t in plan.themes},
                   wide={t.key: spaced([*t.keywords, *t.dropped_keywords]) for t in plan.themes})


@dataclass(frozen=True)
class DayCount:
    """``counts``: theme key → [narrow, wide]; ``unreadable``: lines that are not an article."""
    articles: int
    unreadable: int
    counts: dict[str, list[int]]


def count_file(path: Path, matcher: Matcher) -> DayCount:
    """An article listed more than once counts once, for the themes of all its listings."""
    articles, unreadable = set(), 0
    matched: dict[str, tuple[set[str], set[str]]] = {key: (set(), set()) for key in matcher.wide}
    with gzip.open(path, 'rt', encoding='utf-8', errors='replace') as lines:
        for line in lines:
            try:
                article = json.loads(line)
                url, language = article['url'], article['lang']
            except (ValueError, KeyError, TypeError):
                unreadable += 1
                continue
            if language != ENGLISH:
                continue
            articles.add(url)
            for key, is_narrow in matcher.counted(article.get('title') or '', article.get('desc') or ''):
                narrow, wide = matched[key]
                wide.add(url)
                if is_narrow:
                    narrow.add(url)
    return DayCount(len(articles), unreadable, {key: [len(n), len(w)] for key, (n, w) in matched.items()})


def _article_lines(body: bytes) -> bytes:
    """``body``, one minute's gzip file, with its last line ended; ``ValueError`` when it is something else."""
    text = gzip.decompress(body)
    if not body or text[:1] not in (b'', b'{'):
        raise ValueError(f'{len(body)} bytes that are not an article list')
    return body if text[-1:] in (b'', b'\n') else body + gzip.compress(b'\n')


@dataclass
class _Downloader:
    """The connections of one day share it: ``refusal`` is GDELT's first one, and after it none asks again."""
    session: requests.Session
    refusal: str = ''

    def get(self, url: str) -> bytes | None:
        """The whole file at ``url``, its last line ended; None when GDELT has none for that minute."""
        for wait in (*RETRY_WAITS_S, None):
            if self.refusal:
                raise Refused(self.refusal)
            try:
                reply = self.session.get(url, headers={'User-Agent': USER_AGENT}, timeout=TIMEOUT_S)
                if reply.status_code == 404:
                    return None
                if reply.status_code in REFUSALS:
                    self.refusal = f'{url}: HTTP {reply.status_code}'
                    raise Refused(self.refusal)
                if reply.status_code == 200:
                    return _article_lines(reply.content)
                problem = f'HTTP {reply.status_code}'
            except (OSError, EOFError, ValueError, zlib.error) as exc:
                problem = repr(exc)
            if wait is not None:
                sleep(wait)
        raise DayIncomplete(f'{url}: {problem}')


@contextmanager
def only_run(root: Path) -> Iterator[None]:
    """Keep other runs out of ``root`` until this one ends or dies: two would write into the same file."""
    directory = os.open(root, os.O_RDONLY)
    try:
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise AlreadyRunning(f'another run is using {root}') from exc
        yield
    finally:
        os.close(directory)


def _is_whole(path: Path) -> bool:
    if not path.exists():
        return False
    with path.open('rb') as file:
        file.seek(max(0, path.stat().st_size - len(END_OF_DAY)))
        return file.read() == END_OF_DAY


@dataclass(frozen=True)
class ArticleFiles:
    """One file a day in ``root``: the day's minute files joined, then ``END_OF_DAY``, an empty gzip member without
    which the file was cut off. ``keep``: leave it there after counting."""
    root: Path
    connections: int
    keep: bool

    def path(self, day: date) -> Path:
        return self.root / f'{day:%Y%m%d}.jsonl.gz'

    def fetch(self, day: date) -> Path:
        path = self.path(day)
        if _is_whole(path):
            return path
        part = self.root / f'{day:%Y%m%d}.part'
        try:
            with part.open('wb') as out:
                for body in self._minutes(day):
                    out.write(body)
                out.write(END_OF_DAY)
            os.replace(part, path)
        finally:
            part.unlink(missing_ok=True)
        return path

    def _minutes(self, day: date) -> Iterator[bytes]:
        midnight = datetime(day.year, day.month, day.day)
        with requests.Session() as session:
            session.mount('https://', HTTPAdapter(pool_maxsize=self.connections))
            downloader, coming = _Downloader(session), deque()
            try:
                with ThreadPoolExecutor(self.connections) as pool:
                    for n in range(MINUTES_A_DAY):
                        url = f'{BASE_URL}/{midnight + timedelta(minutes=n):%Y%m%d%H%M}00.gal.json.gz'
                        coming.append(pool.submit(downloader.get, url))
                        if len(coming) == self.connections * MINUTES_AHEAD:
                            yield coming.popleft().result() or b''
                    while coming:
                        yield coming.popleft().result() or b''
            except DayIncomplete as exc:
                if downloader.refusal:
                    raise Refused(downloader.refusal) from exc
                raise


def _count_path(counts: Path, day: date) -> Path:
    return counts / f'{day:%Y%m%d}.json'


def _read_count(counts: Path, day: date, matcher: Matcher) -> DayCount | None:
    """None when the day has no count for these keywords, or one that cannot be read."""
    path = _count_path(counts, day)
    if not path.exists():
        return None
    try:
        body = json.loads(path.read_text())
        return DayCount(**body['count']) if body['keywords'] == matcher.fingerprint else None
    except (ValueError, KeyError, TypeError) as exc:
        log.warning('%s cannot be read, the day is counted again: %r', path, exc)
        return None


def _count_day(day: date, matcher: Matcher, files: ArticleFiles, counts: Path) -> DayCount:
    raw = files.path(day)
    try:
        got = count_file(raw, matcher)
    except (EOFError, zlib.error, gzip.BadGzipFile) as exc:
        raw.unlink()
        raise DayIncomplete(f'{raw} was damaged and is deleted: {exc!r}') from exc
    write_whole(_count_path(counts, day), json.dumps({'keywords': matcher.fingerprint, 'count': asdict(got)}))
    if not files.keep:
        raw.unlink()
    return got


def _days(plan: ReplayPlan) -> list[date]:
    return [plan.fetch_start + timedelta(days=n) for n in range((plan.end - plan.fetch_start).days)]


def _pool(workers: int) -> Executor:
    return ProcessPoolExecutor(workers) if workers > 1 else ThreadPoolExecutor(1)


def count_days(plan: ReplayPlan, matcher: Matcher, files: ArticleFiles, counts: Path, workers: int) -> list[date]:
    """Download one day after the other and count them in ``workers`` processes, skipping the days that have a count
    for these keywords. Returns the days still without one. ``MAX_INCOMPLETE_IN_A_ROW`` days that cannot be
    downloaded end the run; so does ``Refused``, raised once the downloaded days are counted."""
    counts.mkdir(exist_ok=True)
    waiting = deque(day for day in _days(plan) if _read_count(counts, day, matcher) is None)
    incomplete, in_a_row, counting = [], 0, deque()

    def leave_out(day: date, why: DayIncomplete) -> None:
        incomplete.append(day)
        log.warning('%s not counted: %s', day, why)

    def settle_oldest() -> None:
        day, count = counting.popleft()
        try:
            got = count.result()
            log.info('%s: %d English articles, %d unreadable lines; %d days to go', day, got.articles, got.unreadable,
                     len(waiting) + len(counting))
        except DayIncomplete as exc:
            leave_out(day, exc)

    with _pool(workers) as pool:
        while waiting and in_a_row < MAX_INCOMPLETE_IN_A_ROW:
            day = waiting.popleft()
            try:
                files.fetch(day)
                in_a_row = 0
                counting.append((day, pool.submit(_count_day, day, matcher, files, counts)))
            except DayIncomplete as exc:
                in_a_row += 1
                leave_out(day, exc)
            while counting and (len(counting) > workers or counting[0][1].done()):
                settle_oldest()
        while counting:
            settle_oldest()
    return sorted([*incomplete, *waiting])


def article_points(plan: ReplayPlan, matcher: Matcher, counts: Path, *, wide: bool) -> Fetched:
    """Every theme's daily points; a day without English articles has none, like a day GDELT has no data for."""
    out = Fetched(points={theme.key: [] for theme in plan.themes}, source='articles-wide' if wide else 'articles')
    for day in _days(plan):
        got = _read_count(counts, day, matcher)
        if got is None:
            raise FileNotFoundError(f'{day} is not counted for these keywords')
        if got.articles:
            for key, points in out.points.items():
                points.append(VolumePoint(datetime(day.year, day.month, day.day), got.counts[key][wide], got.articles))
    return out
