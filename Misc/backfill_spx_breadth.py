#!/usr/bin/env python3
"""Score the SPX market-breadth days the daily job skipped (2026-04-02 .. 2026-11-30).

Since 2026-12-01 SPX breadth is only scored on a day with a same-day IVV constituent snapshot, and the job only moves
forward, so days without one stay empty: no snapshot was stored from 2026-04-02 to 2026-09-30, and a few later days
(10-05, 10-28, 10-29, 11-11) have none. This script supplies each such day's constituents from sources that agree
with the stored snapshots, checks that agreement before writing, and scores the days with the daily job's own code
(MarketBreadth.backfill_index_breadth; days already scored are skipped, so re-running writes nothing twice).

Constituents of a missing day:
  - up to 2026-09-18: the point-in-time S&P 500 list (fja05680/sp500, ~/miner-data/pit); it matches the 2026-04-01
    snapshot exactly and has no change after 2026-08-18;
  - 2026-09-21 .. 09-30: that list with the September rebalance (S&P DJI release 2026-09-04, effective before the
    open on 09-21: BE, P, ILMN replace TAP, TTD, BLDR); the result must equal the 2026-10-01 snapshot;
  - from 2026-10-01: the latest earlier snapshot, if the next snapshot holds the same tickers or its changes took
    effect only on its own date (CHANGES_EFFECTIVE).

    RUNTIME_ENV=PROD MONGO_HOST=127.0.0.1 MONGO_PORT=27017 MONGO_DB=mongogo python Misc/backfill_spx_breadth.py
    ... --write
"""
import argparse
import csv
import os
from datetime import datetime

from dataminer.models import IndexTickers, TradeCalendar
from detonator import make_db_connection
from marketbreadth import MarketBreadth
from marketbreadth.models import MarketBreadthScore

PIT_CSV = os.path.expanduser('~/miner-data/pit/sp500_fja05680/S&P 500 Historical Components & Changes (Updated).csv')
FIRST, LAST = '20260402', '20261130'
PIT_VALID_UNTIL = '20260918'
SEPT_REBALANCE = ('20260921', {'TAP', 'TTD', 'BLDR'}, {'BE', 'P', 'ILMN'})
# snapshot date -> the exact change it shows and that took effect that day, so the earlier snapshot still holds the
# days before it. 10-06: S&P DJI 2026-10-01 release, effective before the open on 10-06: TWLO joins, CTVA leaves
# (VYLR, spun off from CTVA, stays); IVV shows the same move with PSKY out (the WBD acquirer) one day ahead of WBD.
CHANGES_EFFECTIVE = {'20261006': {'CTVA', 'PSKY', 'TWLO', 'VYLR'}}


def read_pit(path: str = PIT_CSV) -> dict:
    with open(path, newline='') as f:
        rows = list(csv.reader(f))[1:]
    return {day.replace('-', ''): set(tickers.split(',')) for day, tickers in rows}


def pit_on(pit: dict, day: str) -> set:
    return pit[max(d for d in pit if d <= day)]


def members_for(day: str, pit: dict, snaps: dict) -> set:
    if day <= PIT_VALID_UNTIL:
        return pit_on(pit, day)
    effective, out, into = SEPT_REBALANCE
    if day < '20261001':
        assert day >= effective, day
        return (pit_on(pit, PIT_VALID_UNTIL) - out) | into
    before = max(d for d in snaps if d <= day)
    if before == day:
        return snaps[day]
    after = min(d for d in snaps if d > day)
    if snaps[before] ^ snaps[after] not in (set(), CHANGES_EFFECTIVE.get(after)):
        raise ValueError(f'{day}: constituents change between snapshots {before} and {after}; effective date unknown')
    return snaps[before]


def check_sources(pit: dict, snaps: dict) -> None:
    assert max(pit) <= PIT_VALID_UNTIL, f'PIT list has changes after {PIT_VALID_UNTIL}; revisit the rules'
    assert pit_on(pit, '20260401') == snaps['20260401'], 'PIT list disagrees with the 2026-04-01 snapshot'
    assert members_for('20260921', pit, snaps) == snaps['20261001'], 'September rebalance does not give 2026-10-01'


def missing_days() -> list:
    scored = {d.trade_date.strftime('%Y%m%d') for d in MarketBreadthScore.objects(index_name='spx').only('trade_date')}
    open_days = TradeCalendar.objects(exchange='XNYS', is_open=True, cal_date__gte=FIRST, cal_date__lte=LAST)
    return sorted(d.cal_date for d in open_days if d.cal_date not in scored)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--write', action='store_true', help='score and store the days (default: dry run)')
    args = parser.parse_args()
    make_db_connection()
    pit = read_pit()
    snaps = {s.as_of_date: set(s.tickers) for s in IndexTickers.objects(index_name='spx', as_of_date__gte='20260401')}
    check_sources(pit, snaps)
    days = missing_days()
    members_on = {day: sorted(members_for(day, pit, snaps)) for day in days}
    print(f'{len(days)} missing days {days[0] if days else "-"} .. {days[-1] if days else "-"}; '
          f'constituents per day: {sorted({len(m) for m in members_on.values()})}')
    if not args.write:
        print('dry run; pass --write to store')
        return
    written = MarketBreadth.get_instance().backfill_index_breadth('spx', members_on)
    print(f'wrote {len(written)} days; not written: {sorted(set(days) - set(written))}')


if __name__ == '__main__':
    main()
