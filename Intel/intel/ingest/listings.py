from __future__ import annotations

import csv
from collections.abc import Callable, Iterator

from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import Listing, RoundResult
from intel.fetch import fetch
from intel.store import upsert_all

SYMBOL_DIRECTORY = 'https://www.nasdaqtrader.com/dynamic/SymDir/'
_SYMBOL_COLUMN = {'nasdaqlisted.txt': 'Symbol', 'otherlisted.txt': 'ACT Symbol'}


def _listings(table: str, symbol_column: str) -> Iterator[Listing]:
    for row in csv.DictReader(table.splitlines(), delimiter='|'):
        symbol = row[symbol_column]
        if row['Test Issue'] == 'N' and symbol.isalpha():
            yield Listing(symbol=symbol, name=row['Security Name'].split(' - ')[0].strip(), etf=row['ETF'] == 'Y')


def run_listings_round(db: Database, _settings: IntelSettings, read: Callable[[str], bytes] = fetch) -> RoundResult:
    listed = [listing for file, column in _SYMBOL_COLUMN.items()
              for listing in _listings(read(SYMBOL_DIRECTORY + file).decode(), column)]
    upsert_all(db, listed)
    return RoundResult(saved=len(listed))
