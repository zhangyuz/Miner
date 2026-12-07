"""Readers for the purchased Databento venue files (spec: overlay design, Confirm data preparation).

ohlcv-1d bars are one venue's UTC day; `statistics` gives the official auction prices: stat_type 1 (opening) and
11 (closing). Only records with a defined price count — Nasdaq ITCH carries NaN-priced auction records for names
listed elsewhere. Nothing dated on or after HOLDOUT is returned.
"""

from __future__ import annotations

import bisect
import json
import warnings
from datetime import date
from pathlib import Path

import pandas as pd
from pandas import DataFrame

from dataminer.pit._daily import folder_for, months

HOLDOUT = date(2025, 12, 1)
OPEN, CLOSE = 1, 11
NY = 'America/New_York'


def invert(mapping: dict) -> dict:
    """{symbol: [{'d0','d1','s'}]} -> {instrument_id: sorted [(d0, d1, symbol)]}."""
    out: dict = {}
    for sym, ivs in mapping.items():
        for iv in ivs:
            out.setdefault(int(iv['s']), []).append((date.fromisoformat(iv['d0']), date.fromisoformat(iv['d1']), sym))
    for v in out.values():
        v.sort()
    return out


def symbol_at(inv: dict, instrument_id: int, day: date):
    ivs = inv.get(int(instrument_id))
    if not ivs:
        return None
    k = bisect.bisect_right([iv[0] for iv in ivs], day) - 1
    if k >= 0 and ivs[k][0] <= day < ivs[k][1]:
        return ivs[k][2]
    return None


def _records(dbn_path) -> DataFrame:
    import databento as db
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        return db.DBNStore.from_file(str(dbn_path)).to_df(map_symbols=False, pretty_ts=True, price_type='float')


def _map(df: DataFrame, sym_path, days) -> pd.Series:
    inv = invert(json.loads(Path(sym_path).read_text()))
    return pd.Series([symbol_at(inv, i, d) for i, d in zip(df['instrument_id'], days)], index=df.index)


def read_bars(dbn_path, sym_path) -> DataFrame:
    cols = ['symbol', 'day', 'open', 'high', 'low', 'close', 'volume']
    df = _records(dbn_path)
    if df.empty:
        return DataFrame(columns=cols)
    df = df.reset_index()
    df['day'] = df['ts_event'].dt.tz_convert('UTC').dt.date
    df['symbol'] = _map(df, sym_path, df['day'])
    return df.dropna(subset=['symbol'])[cols].reset_index(drop=True)


def read_auctions(dbn_path, sym_path) -> DataFrame:
    cols = ['symbol', 'day', 'auc_open', 'auc_close']
    df = _records(dbn_path)
    if df.empty:
        return DataFrame(columns=cols)
    df = df.reset_index()
    df = df[df['stat_type'].isin([OPEN, CLOSE]) & df['price'].notna()]
    if df.empty:
        return DataFrame(columns=cols)
    df = df.sort_values('ts_event')
    df['day'] = df['ts_event'].dt.tz_convert(NY).dt.date
    last = df.groupby(['instrument_id', 'day', 'stat_type'], sort=False)['price'].last().unstack('stat_type')
    last = last.reindex(columns=[OPEN, CLOSE]).rename(columns={OPEN: 'auc_open', CLOSE: 'auc_close'}).reset_index()
    last['symbol'] = _map(last, sym_path, last['day'])
    return last.dropna(subset=['symbol'])[cols].reset_index(drop=True)


def load_feed(root, dataset: str, start: date, end: date) -> DataFrame:
    """Bars outer-joined with auctions on (symbol, day) for the months in [start, end); days >= HOLDOUT dropped."""
    parts = []
    for label, _, _ in months(start, end):
        b = Path(folder_for(root, dataset, 'ohlcv-1d'))
        s = Path(folder_for(root, dataset, 'statistics'))
        bars = read_bars(b / f'{label}.dbn.zst', b / f'{label}.symbology.json')
        auc = read_auctions(s / f'{label}.dbn.zst', s / f'{label}.symbology.json')
        parts.append(bars.merge(auc, on=['symbol', 'day'], how='outer'))
    f = pd.concat(parts, ignore_index=True)
    f = f[f['day'] < HOLDOUT].copy()
    f.insert(0, 'feed', dataset)
    return f.sort_values(['symbol', 'day']).reset_index(drop=True)
