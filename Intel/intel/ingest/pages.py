from __future__ import annotations

import re
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any

from pymongo.database import Database
from trafilatura import bare_extraction
from trafilatura.utils import detect_encoding

from intel.config import IntelSettings
from intel.contracts import Download, DownloadKind, RoundResult, utcnow
from intel.ingest._downloads import Downloader, Refused, round_result
from intel.ingest._public_web import Page, Robots, fetch_public
from intel.ingest.entries import host_of
from intel.originals import Original, OriginalPart, page_id
from intel.store import due_urls, find, get, save_originals, upsert

LOOKED_AT = 500
PER_SITE = 2
SITES_AT_ONCE = 4
LONGEST_S = 120
MIN_TEXT_CHARS = 200
REFUSALS_A_DAY = 3
NOT_ASKED = 'not asked: the site refuses today'
ASK_ANEW = timedelta(days=1)
_REFUSAL = re.compile(r'^(401|402|403|406|429|451) ')
_ONE_EXTRACTION = threading.Lock()
_NOT_FREE = re.compile(rb'"isAccessibleForFree"\s*:\s*"?false', re.IGNORECASE)


def _decoded(body: bytes) -> str:
    """trafilatura gets no bytes: it would unpack a compressed body to any size."""
    return body.decode(next(iter(detect_encoding(body)), 'utf-8'), 'replace')


def page_original(url: str, page: Page) -> Original:
    if page.content_type not in ('text/html', 'application/xhtml+xml'):
        raise Refused(f'{page.content_type or "an unnamed type"} is no web page')
    if _NOT_FREE.search(page.body):
        raise Refused('paywall')
    with _ONE_EXTRACTION:
        found = bare_extraction(_decoded(page.body), url=page.url, with_metadata=True)
    if found is None or len(found.text or '') < MIN_TEXT_CHARS:
        raise Refused('no article text')
    return Original(item_id=page_id(url), part=OriginalPart.PAGE, source_key=f'web:{host_of(page.url)}',
                    fetched_at=utcnow(), author=found.author or '', title=found.title or '', text=found.text,
                    url=page.url, raw={'stated_date': found.date})


def _refusing(db: Database, now: datetime) -> set[str]:
    refusals = Counter(host_of(d.error.split(' for url: ')[-1]) for d in find(db, Download, {
        'kind': DownloadKind.PAGE.value, 'asked_at': {'$gt': now - ASK_ANEW}, 'error': _REFUSAL}))
    return {host for host, times in refusals.items() if times >= REFUSALS_A_DAY}


def run_pages_round(db: Database, _settings: IntelSettings, now: datetime | None = None) -> RoundResult:
    now = now or utcnow()
    robots, refusing = Robots(), _refusing(db, now)
    by_site: dict[str, list[str]] = defaultdict(list)
    for url in due_urls(db, DownloadKind.PAGE, now, LOOKED_AT):
        by_site[host_of(url)].append(url)
    for url in [url for site in refusing for url in by_site.pop(site, [])]:
        held_back = get(db, Download, url=url) or Download(
            url=url, kind=DownloadKind.PAGE, attempts=0, asked_at=now, error=NOT_ASKED)
        upsert(db, held_back.model_copy(update={'retry_at': now + ASK_ANEW}))

    def read(url: str) -> Original:
        return page_original(url, fetch_public(url, robots.check))

    def keep(page: Original) -> dict[str, Any]:
        save_originals(db, [page])
        return {'size': len(page.text)}

    download = Downloader(db, DownloadKind.PAGE, read, keep, now, time.monotonic() + LONGEST_S)
    with ThreadPoolExecutor(SITES_AT_ONCE) as pool:
        done = pool.map(lambda urls: [download(url) for url in urls[:PER_SITE]], by_site.values())
        return round_result([d for site in done for d in site])
