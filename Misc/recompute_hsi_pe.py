#!/usr/bin/env python3
"""Rebuild the stored Hang Seng PE series from every value Gurufocus publishes.

Until 2026-12 the daily update dropped a monthly value dated on a non-trading day and one published after its
day had already been derived, so most months since 2025-06 were derived from a stale anchor. This script reads
every page of the Gurufocus HSI table (a browser window opens), then:

  dry run (default): no write. Lists the Gurufocus values missing from Mongo, stored values Gurufocus no longer
                     lists, and the 15 largest changes the rebuild would make.
  --write:           marks every hsi document 'derived', stores every Gurufocus value as an anchor (replacing the
                     derived document of the same day; non-trading days kept out of the series), then re-derives
                     every HK trading day from the anchors. Back up market_pe first.

    RUNTIME_ENV=PROD MONGO_HOST=127.0.0.1 MONGO_PORT=27017 MONGO_DB=mongogo \\
        PYTHONPATH=Detonator:DataMiner:BrowserScraper python Misc/recompute_hsi_pe.py [--write]
"""
import argparse
from datetime import timedelta

import pandas as pd

from browserscraper import MarketValuationScraper
from browserscraper._hsi_pe import (_dt, _hk_trade_days, _mds, derive_daily_pe, parse_pe_table,
                                    recompute_hsi_derived, store_hsi_anchors)
from dataminer.models import MarketPe
from detonator import make_db_connection


def gurufocus_rows() -> pd.DataFrame:
    pages = [parse_pe_table(raw) for raw in MarketValuationScraper.get_instance()._iter_pe_pages('hsi')]
    rows = pd.concat(pages).drop_duplicates('day').sort_values('day').reset_index(drop=True)
    print(f'Gurufocus: {len(rows)} values {rows.day.iloc[0]} .. {rows.day.iloc[-1]}')
    return rows


def stored() -> dict[str, dict]:
    return {doc.trade_date.strftime('%Y%m%d'): {'pe': doc.pe, 'yoy_change': doc.yoy_change}
            for doc in MarketPe.objects(idx='hsi')}


def closes_since(first: str, last: str) -> dict[str, float]:
    daily = _mds().get_ticker_daily_info('^HSI', start_date=_dt(first) - timedelta(days=15), end_date=_dt(last))
    return {pd.to_datetime(t, format='%Y,%m,%d,%H,%M,%S,%f').strftime('%Y%m%d'): float(c)
            for t, c in zip(daily['trade_date'], daily['close'])}


def dry_run(rows: pd.DataFrame, old: dict[str, dict]) -> None:
    anchors = dict(zip(rows.day, rows.pe))
    missing = [d for d in rows.day if d not in old or abs(old[d]['pe'] - anchors[d]) > 0.005]
    print(f'Gurufocus values not stored (or stored with another value): {len(missing)}')
    for d in missing:
        print(f'  {d}: gurufocus {anchors[d]:.2f}  stored {old[d]["pe"] if d in old else "-"}')
    gone = [d for d, doc in old.items() if doc.get('yoy_change') and d not in anchors]
    print(f'Stored values with yoy_change != 0 that Gurufocus no longer lists: {len(gone)} {gone[:20]}')

    trade_days = _hk_trade_days((_dt(rows.day.iloc[0]) - timedelta(days=1)).strftime('%Y%m%d'))
    new = derive_daily_pe(anchors, closes_since(rows.day.iloc[0], trade_days[-1]), trade_days)
    new |= {d: pe for d, pe in anchors.items()}
    diffs = sorted(((abs(new[d] - old[d]['pe']), d, old[d]['pe'], new[d]) for d in new if d in old), reverse=True)
    print(f'Days whose PE would change by > 0.005: {sum(1 for x in diffs if x[0] > 0.005)} of {len(new)}')
    print(f'Days that would be added: {sum(1 for d in new if d not in old)}')
    print('Largest changes:')
    for diff, d, a, b in diffs[:15]:
        print(f'  {d}: {a:.2f} -> {b:.2f}  ({diff:+.2f})')
    days = sorted(anchors)
    gaps = []
    for prev, nxt in zip(days, days[1:]):
        before = [t for t in trade_days if prev <= t < nxt and t in new]
        if before:
            gaps.append(abs(new[before[-1]] / anchors[nxt] - 1))
    print(f'Month boundaries: mean |last derived / next anchor - 1| = {sum(gaps) / len(gaps):.2%}, max {max(gaps):.2%}')
    untouched = [d for d in old if d not in new]
    print(f'Stored days the rebuild would not rewrite (before the first anchor or without a close): {len(untouched)}'
          f' {untouched[:10]}')


def write(rows: pd.DataFrame) -> None:
    marked = MarketPe._get_collection().update_many({'idx': 'hsi'}, {'$set': {'source': 'derived', 'in_series': True}})
    print(f'Marked {marked.modified_count} hsi documents derived')
    print(f'Stored {len(store_hsi_anchors(rows))} anchors')
    print(f'Derived {recompute_hsi_derived(None)} trading days')
    col = MarketPe._get_collection()
    dups = list(col.aggregate([{'$group': {'_id': {'i': '$idx', 't': '$trade_date'}, 'n': {'$sum': 1}}},
                               {'$match': {'n': {'$gt': 1}}}]))
    print(f'Duplicate (idx, trade_date): {len(dups)}')
    for idx in ('spx', 'qqq', 'ndx', 'hsi'):
        print(f'  {idx}: {col.count_documents({"idx": idx})} documents, '
              f'{col.count_documents({"idx": idx, "source": "gurufocus"})} gurufocus')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--write', action='store_true', help='apply the rebuild (back up market_pe first)')
    args = parser.parse_args()
    make_db_connection()
    rows = gurufocus_rows()
    if args.write:
        write(rows)
    else:
        dry_run(rows, stored())


if __name__ == '__main__':
    main()
