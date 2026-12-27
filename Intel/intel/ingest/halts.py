"""Nasdaq's trade halt feed (every US exchange): one readable news item per halt that concerns a company.

An entry's title is only the symbol and it has no id; the facts are in ``ndaq:`` fields. Pauses for volatility, new
issues and market-wide halts are left out: a busy day has hundreds, one per symbol. The feed updates a halt's row
(news released, resumption), which stays the same item.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from intel.contracts import Item, ItemKind, Source

_ET = ZoneInfo('America/New_York')
_PAGE = 'https://www.nasdaqtrader.com/Trader.aspx?id=TradeHalts'
_COMPANY_REASONS = {
    'T1': 'news pending',
    'T2': 'news released',
    'T6': 'extraordinary market activity',
    'T12': 'additional information requested by the exchange',
    'H4': 'non-compliance with listing rules',
    'H9': 'not current in its filings',
    'H10': 'SEC trading suspension',
    'H11': 'regulatory concern',
}


def is_halt(entry) -> bool:
    return 'ndaq_reasoncode' in entry


def halt_item(entry, source: Source, now: datetime) -> Item | None:
    """The item of one halt, or None when its reason is not about the company. KeyError or ValueError when a fact is
    missing or its time cannot be read."""
    code = entry['ndaq_reasoncode'].strip()
    reason = _COMPANY_REASONS.get(code)
    if reason is None:
        return None
    symbol, name = entry['ndaq_issuesymbol'].strip(), entry['ndaq_issuename'].strip()
    exchange = entry['ndaq_market'].strip()
    day, time = entry['ndaq_haltdate'].strip(), entry['ndaq_halttime'].strip().split('.')[0]
    halted = datetime.strptime(f'{day} {time}', '%m/%d/%Y %H:%M:%S').replace(tzinfo=_ET)
    return Item(item_id='rss:' + hashlib.sha1(f'nasdaq-halt:{symbol}:{day}:{time}'.encode()).hexdigest(),
                kind=ItemKind.NEWS, source_key=source.key, author='nasdaqtrader.com',
                published_at=min(halted.astimezone(timezone.utc).replace(tzinfo=None), now), fetched_at=now,
                title=f'Trading halt: {name} (${symbol}), {reason}',
                text=f'Trading in {name} (${symbol}, {exchange}) was halted at {halted:%H:%M} ET on {halted:%Y-%m-%d}: '
                     f'{reason} (code {code}).',
                url=_PAGE, lang='en')
