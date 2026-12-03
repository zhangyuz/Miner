"""Build the frozen phase-A snapshot from MongoDB (read-only).

Universe: every ticker that appears in any index_tickers document, plus ^SPX, SPY, QQQ.
Range: 2009-01-01 .. 2026-11-30 (2009 is warm-up for the 127-session minimum).
Output: ~/miner-data/momentum/snapshot-<hash12>.parquet (+ .issues.parquet, .json summary).

    python DataMiner/examples/momentum_validation/build_snapshot.py [--uri mongodb://127.0.0.1:27017]
"""
from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

import pandas as pd
from pymongo import MongoClient

from dataminer.momentum import audit_frame, read_raw_docs, restore_prices, write_snapshot

START, END = date(2009, 1, 1), date(2026, 11, 30)
EXTRA = ('^SPX', 'SPY', 'QQQ')
BATCH = 200
OUT_DIR = Path.home() / 'miner-data' / 'momentum'


def universe(db) -> list[str]:
    tickers = set(EXTRA)
    for doc in db['index_tickers'].find({}, {'tickers': 1}):
        tickers |= set(doc['tickers'])
    return sorted(tickers)


def calendar(db) -> pd.DatetimeIndex:
    docs = db['trade_calendar'].find({'country': 'us', 'exchange': 'XNYS', 'is_open': True,
                                      'cal_date': {'$gte': START.strftime('%Y%m%d'),
                                                   '$lte': END.strftime('%Y%m%d')}}, {'cal_date': 1})
    return pd.DatetimeIndex(sorted(pd.to_datetime([d['cal_date'] for d in docs], format='%Y%m%d')))


def build(db) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    cal, names = calendar(db), universe(db)
    frames, issues, failed_dv, total_dv = [], [], 0.0, 0.0
    for i in range(0, len(names), BATCH):
        raw = read_raw_docs(db, names[i:i + BATCH], START, END)
        if raw.empty:
            continue
        clean, batch_issues = audit_frame(raw, cal)
        restored = restore_prices(clean)
        kept = set(zip(restored['ticker'], restored['date']))
        lost = clean[[k not in kept for k in zip(clean['ticker'], clean['date'])]]
        failed_dv += float((lost['close'] * lost['volume']).sum())
        total_dv += float((clean['close'] * clean['volume']).sum())
        issues.append(pd.concat([batch_issues, lost[['ticker', 'date']].assign(code='restore_failed')]))
        frames.append(restored)
        print(f'{min(i + BATCH, len(names))}/{len(names)} tickers', flush=True)
    frame, issue_frame = pd.concat(frames, ignore_index=True), pd.concat(issues, ignore_index=True)
    summary = {'tickers_requested': len(names), 'tickers_with_bars': int(frame['ticker'].nunique()),
               'rows': len(frame), 'issues': issue_frame['code'].value_counts().to_dict(),
               'restore_failed_dollar_volume_share': failed_dv / total_dv if total_dv else None,
               'coverage_99pct': 'untestable (no point-in-time universe)',
               'range': [str(START), str(END)], 'sessions': len(cal)}
    return frame, issue_frame, summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--uri', default='mongodb://127.0.0.1:27017')
    parser.add_argument('--db', default='mongogo')
    args = parser.parse_args()
    frame, issues, summary = build(MongoClient(args.uri)[args.db])
    tmp = OUT_DIR / 'snapshot-tmp.parquet'
    digest = write_snapshot(frame, issues, tmp)
    final = OUT_DIR / f'snapshot-{digest[:12]}.parquet'
    tmp.rename(final)
    tmp.with_suffix('.issues.parquet').rename(final.with_suffix('.issues.parquet'))
    summary['sha256'] = digest
    final.with_suffix('.json').write_text(json.dumps(summary, indent=2, default=str))
    print(final, json.dumps(summary, indent=2, default=str))


if __name__ == '__main__':
    main()
