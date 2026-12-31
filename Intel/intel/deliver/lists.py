from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial

from pymongo.database import Database

from intel.contracts import Alert, Desk, Item, RoundResult, SourceKind
from intel.deliver.desks import DESKS, posts_of_lists
from intel.deliver.hotspots import DAY, hot_spots
from intel.deliver.mailing import last_attempt
from intel.deliver.optional import optional
from intel.deliver.render import Section
from intel.deliver.side_by_side import side_by_side
from intel.deliver.views import views_of
from intel.llm.base import LLMClient
from intel.sources import enabled_sources

LATE_BY = timedelta(hours=12)
REQUESTS_AT_ONCE = 8
NO_VIEWS_NOTE = 'a mail went out without the views of a list'
NO_SPOTS_NOTE = 'a mail went out without the hot spots'


@dataclass(frozen=True)
class Lists:
    sections: list[Section] = field(default_factory=list)
    told: dict[Desk, list[str]] = field(default_factory=dict)


def last_told(mails: Iterable[Alert], start: datetime) -> dict[Desk, datetime]:
    """A mail without the views of a list, because the model gave no answer, leaves them to the next mail."""
    mails = list(mails)
    return {desk: max((last_attempt(m) for m in mails if desk in m.views), default=start) for desk in DESKS}


def views_in(mails: Iterable[Alert]) -> dict[Desk, list[str]]:
    told: dict[Desk, list[str]] = defaultdict(list)
    for mail in mails:
        for desk, lines in mail.views.items():
            told[desk] += lines
    return told


def _known_for_two_days(db: Database, now: datetime) -> bool:
    return all(s.added_at <= now - 2 * DAY for s in enabled_sources(db, SourceKind.X_LIST) if s.desk in DESKS)


def _spots(db: Database, client: LLMClient, posts: Mapping[Desk, Sequence[Item]], since: datetime, now: datetime,
           result: RoundResult) -> Section | None:
    section, problem = hot_spots(db, client, [p for found in posts.values() for p in found], since, now,
                                 _known_for_two_days(db, now))
    if problem:
        result.skip(f'{NO_SPOTS_NOTE}: {problem}')
    return section


def tell_lists(db: Database, client: LLMClient, start: datetime, since: Mapping[Desk, datetime], now: datetime,
               told: Mapping[Desk, Sequence[str]], result: RoundResult) -> Lists:
    posts = optional(partial(posts_of_lists, db, now), NO_VIEWS_NOTE, result)
    if posts is None:
        return Lists()
    new = {desk: [p for p in found if since[desk] < p.ann.annotated_at <= now
                  and p.published_at >= since[desk] - LATE_BY] for desk, found in posts.items()}
    with side_by_side(1 + len(new)) as sections, side_by_side(REQUESTS_AT_ONCE) as requests:
        spots = sections.submit(optional, partial(_spots, db, client, posts, start, now, result), NO_SPOTS_NOTE, result)
        views = {desk: sections.submit(
            optional, partial(views_of, db, client, requests, desk, found, now, told.get(desk, [])),
            NO_VIEWS_NOTE, result) for desk, found in new.items()}
        read = {desk: got for desk, work in views.items() if (got := work.result())}
        return Lists([s for s in (spots.result(), *(section for section, _ in read.values())) if s],
                     {desk: lines for desk, (_, lines) in read.items()})
