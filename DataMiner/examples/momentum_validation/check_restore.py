"""Spot-check restored closes against Yahoo's dividend-unadjusted closes (spec §6.2 step 5).

Yahoo's auto_adjust=False "Close" is still split-adjusted to today, so it is compared with our
`close` (raw, split-adjusted to the sample end) — equal as long as no split happened after it.

Samples 30 tickers that had a split or dividend after 2015, fetches Yahoo with auto_adjust=False,
and reports the absolute relative error of close vs Close on common dates. Writes the result
into the snapshot's JSON summary under "restore_check".

    python DataMiner/examples/momentum_validation/check_restore.py ~/miner-data/momentum/snapshot-<hash>.parquet
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

from dataminer.momentum import read_snapshot

SAMPLE, SEED, SINCE = 30, 0, pd.Timestamp('2015-01-01')


def sample_tickers(frame: pd.DataFrame) -> list[str]:
    events = frame[(frame['date'] >= SINCE) & ((frame['stock_splits'] > 0) | (frame['dividends'] > 0))]
    names = sorted(set(events['ticker']) - {'^SPX'})
    return list(np.random.default_rng(SEED).permutation(names))  # caller takes the first SAMPLE that Yahoo serves


def errors_for(frame: pd.DataFrame, ticker: str) -> np.ndarray:
    ours = frame[(frame['ticker'] == ticker) & (frame['date'] >= SINCE)].set_index('date')['close']
    history = yf.Ticker(ticker).history(start=str(SINCE.date()), auto_adjust=False)
    if history.empty:  # delisted: Yahoo no longer serves it
        return np.array([])
    theirs = history['Close']
    theirs.index = theirs.index.tz_localize(None).normalize()
    common = ours.index.intersection(theirs.index)
    return np.abs(ours.loc[common].to_numpy() / theirs.loc[common].to_numpy() - 1)


def main(path: Path) -> None:
    frame = read_snapshot(path)
    per_ticker = {}
    for ticker in sample_tickers(frame):
        if len(per_ticker) == SAMPLE:
            break
        err = errors_for(frame, ticker)
        if len(err):
            per_ticker[ticker] = {'median': float(np.median(err)), 'max': float(err.max()), 'n': len(err)}
        time.sleep(1)
    medians = [v['median'] for v in per_ticker.values()]
    result = {'tickers': len(per_ticker), 'median_of_medians': float(np.median(medians)),
              'worst_median': max(per_ticker.items(), key=lambda kv: kv[1]['median']),
              'worst_max': max(per_ticker.items(), key=lambda kv: kv[1]['max']), 'per_ticker': per_ticker}
    summary_path = path.with_suffix('.json')
    summary = json.loads(summary_path.read_text())
    summary['restore_check'] = result
    summary_path.write_text(json.dumps(summary, indent=2, default=str))
    print(json.dumps({k: v for k, v in result.items() if k != 'per_ticker'}, indent=2, default=str))


if __name__ == '__main__':
    main(Path(sys.argv[1]).expanduser())
