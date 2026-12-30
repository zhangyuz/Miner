from __future__ import annotations

import csv
from collections.abc import Iterator
from urllib.request import urlopen

from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import Listing, RoundResult
from intel.store import upsert_all

SYMBOL_DIRECTORY = 'ftp://ftp.nasdaqtrader.com/symboldirectory/'
TIMEOUT_S = 20.0
_SYMBOL_COLUMN = {'nasdaqlisted.txt': 'Symbol', 'otherlisted.txt': 'ACT Symbol'}


def _listings(file: str, symbol_column: str) -> Iterator[Listing]:
    with urlopen(SYMBOL_DIRECTORY + file, timeout=TIMEOUT_S) as answer:
        *rows, end = answer.read().decode().splitlines()
    if not end.startswith('File Creation Time'):
        raise ValueError(f'{file} is not complete')
    for row in csv.DictReader(rows, delimiter='|'):
        symbol = row[symbol_column]
        if row['Test Issue'] == 'N' and symbol.isalpha():
            yield Listing(symbol=symbol, name=row['Security Name'].split(' - ')[0].strip(), etf=row['ETF'] == 'Y')


def run_listings_round(db: Database, _settings: IntelSettings) -> RoundResult:
    listed = [listing for file, column in _SYMBOL_COLUMN.items() for listing in _listings(file, column)]
    upsert_all(db, listed)
    return RoundResult(saved=len(listed))
