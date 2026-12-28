from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

import requests

log = logging.getLogger(__name__)

URL = 'https://api.gdeltproject.org/api/v2/doc/doc'
USER_AGENT = 'miner-intel/0.1'
TIMEOUT_S = 60
SECONDS_BETWEEN_REQUESTS = 30
SECONDS_BEFORE_RETRIES = (30, 60, 120)
MIN_WORD_CHARS = 3
MAX_TERMS = 20
MAX_QUERY_CHARS = 500

ENGLISH = 'sourcelang:english'
_QUERY_SYNTAX_OR_OTHER = re.compile(r"[^A-Za-z0-9 .&'\-]")
_BARE_WORDS_READ_AS_OPERATORS = frozenset({'AND', 'OR', 'NOT'})
_EMAIL = re.compile(r'\S+@\S+')
_REQUEST_TIME = '%Y%m%d%H%M%S'
_ROW_TIME = '%Y%m%dT%H%M%SZ'


def _clean(keyword: str) -> str:
    words = (w.strip(".-'") for w in _QUERY_SYNTAX_OR_OTHER.sub(' ', keyword).split())
    return ' '.join(w for w in words if w)


def _usable(cleaned: str) -> bool:
    return ' ' in cleaned or (len(cleaned) >= MIN_WORD_CHARS and cleaned.upper() not in _BARE_WORDS_READ_AS_OPERATORS)


def query_terms(keywords: Iterable[str]) -> list[str]:
    cleaned = [_clean(k) for k in keywords if k.isascii()]
    distinct: dict[str, str] = {}
    for word in filter(_usable, cleaned):
        distinct.setdefault(word.lower(), word)
    terms: list[str] = []
    for word in distinct.values():
        term = word if word.isalnum() else f'"{word}"'
        if len(terms) == MAX_TERMS or len(_joined([*terms, term])) > MAX_QUERY_CHARS:
            break
        terms.append(term)
    if not terms:
        raise ValueError('no usable GDELT keyword')
    return terms


def _joined(terms: list[str]) -> str:
    return (terms[0] if len(terms) == 1 else f'({" OR ".join(terms)})') + f' {ENGLISH}'


def build_query(keywords: Iterable[str]) -> str:
    return _joined(query_terms(keywords))


@dataclass(frozen=True)
class VolumePoint:
    ts: datetime
    value: int
    norm: int


class GdeltError(RuntimeError):
    pass


class GdeltQueryError(GdeltError):
    pass


class GdeltRefused(GdeltError):
    pass


class _Transient(Exception):
    def __init__(self, reason: str, refused: bool = False):
        super().__init__(reason)
        self.refused = refused


class GdeltClient:
    def __init__(self, session: requests.Session | None = None, monotonic: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self._session = session or requests.Session()
        self._monotonic = monotonic
        self._sleep = sleep
        self._next_request = monotonic()

    def daily(self, query: str, start: datetime, end: datetime) -> list[VolumePoint]:
        inclusive_end = end - timedelta(seconds=1)
        body = self._fetch({'query': query, 'mode': 'TimelineVolRaw', 'format': 'json',
                            'startdatetime': start.strftime(_REQUEST_TIME),
                            'enddatetime': inclusive_end.strftime(_REQUEST_TIME)})
        return [p for p in parse_daily(body) if start <= p.ts < end]

    def _fetch(self, params: dict) -> dict:
        for delay in (*SECONDS_BEFORE_RETRIES, None):
            if (wait := self._next_request - self._monotonic()) > 0:
                self._sleep(wait)
            self._next_request = self._monotonic() + SECONDS_BETWEEN_REQUESTS
            try:
                return self._request(params)
            except _Transient as exc:
                if delay is None:
                    raise (GdeltRefused if exc.refused else GdeltError)(f'GDELT gave no answer: {exc}') from None
                log.warning('GDELT request failed (%s); next try in %d s', exc, delay)
                self._next_request = self._monotonic() + delay

    def _request(self, params: dict) -> dict:
        try:
            resp = self._session.get(URL, params=params, timeout=TIMEOUT_S, headers={'User-Agent': USER_AGENT})
        except requests.RequestException as exc:
            raise _Transient(type(exc).__name__) from exc
        status, text = resp.status_code, (resp.text or '').strip()
        is_json = text.startswith('{')
        if status == 429 or (not is_json and 'limit requests' in text.lower()):
            raise _Transient(f'HTTP {status} rate limited', refused=True)
        if status in (401, 403):
            raise GdeltRefused(f'GDELT HTTP {status}')
        if status >= 500 or not text or text.startswith('<'):
            raise _Transient(f'HTTP {status} without data')
        if status != 200 or not is_json:
            raise GdeltQueryError(f'GDELT HTTP {status}: {_EMAIL.sub("<email>", text)[:200]}')
        try:
            return json.loads(text)
        except ValueError:
            raise _Transient('truncated JSON body') from None


def parse_daily(body: dict) -> list[VolumePoint]:
    try:
        series = body.get('timeline') or [{'data': []}]
        points = [VolumePoint(datetime.strptime(r['date'], _ROW_TIME), int(r['value']), int(r['norm']))
                  for r in series[0]['data']]
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise GdeltError(f'unexpected GDELT timeline shape: {exc!r}') from exc
    days = [p.ts for p in points]
    one_day = timedelta(days=1)
    if any(d.hour or d.minute for d in days) or (len(days) > 2 and min(b - a for a, b in zip(days, days[1:])) > one_day):
        raise GdeltQueryError('GDELT did not return daily buckets')
    return points
