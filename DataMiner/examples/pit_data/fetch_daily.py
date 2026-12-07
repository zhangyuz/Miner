"""Buy survivorship-free daily bars (Databento ohlcv-1d, ALL_SYMBOLS) month by month into ~/miner-data/daily.

Resumable: months already stored are skipped, so when the credits of one key run out, re-run with another:
    DATABENTO_KEY_FILE=/path/to/other/key python fetch_daily.py [schema]      (schema: ohlcv-1d default, statistics)
The key is read from the file and never printed. Purchased files must never be deleted or moved.
"""
import os
import sys
from datetime import date
from pathlib import Path

import databento as db

from dataminer.pit._daily import DATA_START, DATASETS, SCHEMA, fetch_months, folder_for, month_check, months, validate_month

ROOT = Path(os.path.expanduser('~/miner-data/daily'))
END = date(2026, 12, 1)


def main(schema: str = SCHEMA) -> int:
    key_file = os.path.expanduser(os.environ.get('DATABENTO_KEY_FILE', '~/.config/databento/key'))
    client = db.Historical(Path(key_file).read_text().strip())
    for ds in DATASETS:
        wanted = months(DATA_START, END)
        state = {m: validate_month(folder_for(ROOT, ds, schema), m[0], month_check(ds, schema, m[1], m[2]))
                 for m in wanted}
        bad = [m[0] for m, st in state.items() if st == 'invalid']
        if bad:
            print(f'{ds}: invalid stored months {bad}; inspect before buying again', flush=True)
            return 2
        buy = [m for m, st in state.items() if st == 'buy']
        resolve = [m for m, st in state.items() if st == 'resolve']
        cost = sum(client.metadata.get_cost(dataset=ds, schema=schema, symbols='ALL_SYMBOLS', start=s, end=e)
                   for _, s, e in buy) if buy else 0.0
        print(f'{ds} {schema}: {len(wanted) - len(buy) - len(resolve)} ok, {len(resolve)} need free symbology, '
              f'{len(buy)} to buy (estimated ${cost:.2f})', flush=True)
        try:
            done = fetch_months(client, ds, buy + resolve, ROOT, schema)
        except Exception as e:  # out of credits or vendor error: what was bought is stored
            print(f'{ds}: stopped ({type(e).__name__}: {str(e)[:200]}); re-run with another key to resume', flush=True)
            return 1
        print(f'{ds}: completed {len(done)} months', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main(*sys.argv[1:2]))
