from __future__ import annotations

import csv
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from feedparser import FeedParserDict

from intel.contracts import Item, ItemKind, Source

_ET = ZoneInfo('America/New_York')
_PAGE = 'https://www.nyse.com/trade-halt'
_FIRST_COLUMNS = b'Halt Date,Halt Time,Symbol,'
_COMPANY_REASONS = ('news pending', 'news released', 'news dissemination', 'regulatory concern')


def is_table_of_halts(body: bytes) -> bool:
    return body.startswith(_FIRST_COLUMNS)


def table_of_halts(body: bytes) -> FeedParserDict:
    rows = csv.DictReader(body.decode(errors='replace').splitlines())
    given = [{column: text for column, text in row.items() if text is not None} for row in rows]
    return FeedParserDict(feed={}, entries=given)


def is_halt(entry) -> bool:
    return 'Halt Date' in entry


def halt_key(entry) -> str:
    return f'halt:{entry["Symbol"]}:{entry["Halt Date"]}:{entry["Halt Time"]}'


def halt_item(entry, item_id: str, source: Source, now: datetime) -> Item | None:
    reason = entry['Reason'].lower()
    if reason not in _COMPANY_REASONS:
        return None
    halted = datetime.strptime(f'{entry["Halt Date"]} {entry["Halt Time"]}', '%Y-%m-%d %H:%M:%S').replace(tzinfo=_ET)
    symbol, name = entry['Symbol'], entry['Name'].strip('"')
    return Item(item_id=item_id, kind=ItemKind.NEWS, source_key=source.key, author='nyse.com',
                published_at=min(halted.astimezone(timezone.utc).replace(tzinfo=None), now), fetched_at=now,
                title=f'Trading halt: {name} (${symbol}), {reason}',
                text=f'Trading in {name} (${symbol}, {entry["Exchange"]}) was halted at {halted:%H:%M} ET on '
                     f'{halted:%Y-%m-%d}: {reason}.',
                url=_PAGE, lang='en')
