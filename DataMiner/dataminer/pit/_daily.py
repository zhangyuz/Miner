"""Survivorship-free daily bars bought from Databento, one calendar month per request.

Each month is stored as root/<dataset>/<YYYY-MM>.dbn.zst (raw vendor bars, ALL_SYMBOLS, ohlcv-1d, prices
unadjusted) plus <YYYY-MM>.symbology.json (raw symbol -> instrument_id intervals from the free symbology
endpoint; ALL_SYMBOLS bars carry no symbol mappings). The symbology file is written last and is the month's
completion marker, so a re-run (e.g. with a new API key after the credits ran out) buys only missing months.
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

SCHEMA = 'ohlcv-1d'
DATASETS = ('XNYS.PILLAR', 'XNAS.ITCH')  # venue feeds: bars are per UTC day incl. extended hours, this venue only
DATA_START = date(2018, 5, 1)
PUBLISHERS = {'XNYS.PILLAR': {9}, 'XNAS.ITCH': {2}}  # publisher_id of each venue feed
RTYPES = {'ohlcv-1d': {0x23}, 'statistics': {0x18}}  # record type each schema must contain


def months(start: date, end: date) -> list[tuple[str, str, str]]:
    """(label, first day, first day of next month) for every month in [start, end); bounds are month starts."""
    if start.day != 1 or end.day != 1 or end < start:
        raise ValueError(f'months needs month-start bounds with start <= end, got {start}..{end}')
    out, y, m = [], start.year, start.month
    while date(y, m, 1) < end:
        ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
        out.append((f'{y:04d}-{m:02d}', date(y, m, 1).isoformat(), date(ny, nm, 1).isoformat()))
        y, m = ny, nm
    return out


def folder_for(root: Path, dataset: str, schema: str = SCHEMA) -> Path:
    """ohlcv-1d keeps the original root/<dataset>; any other schema gets root/<dataset>.<schema>."""
    return Path(root) / (dataset if schema == SCHEMA else f'{dataset}.{schema}')


def dbn_ok(path, mappings=None, expect=None) -> bool:
    """True when the file decodes completely with no decoder warning (a truncated stream warns); with `expect` =
    (dataset, schema, start, end), the metadata must also show that exact ALL_SYMBOLS raw->instrument_id request with
    no record limit, and the file must hold records; with `mappings` (the symbology sidecar),
    every record's instrument_id falls in exactly one dated interval [d0, d1) on its UTC date."""
    import subprocess
    import warnings
    import databento
    import pandas as pd
    with open(path, 'rb') as fh:
        if fh.read(4) == b'\x28\xb5\x2f\xfd':  # zstd frame: check every frame end to end, not just the decoded prefix
            if subprocess.run(['zstd', '-t', '-q', str(path)], capture_output=True).returncode != 0:
                return False
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error')
            store = databento.DBNStore.from_file(path)
            meta = store.metadata
            if expect is not None:
                dataset, schema, start, end = expect
                if (meta.dataset != dataset or str(meta.schema) != schema
                        or pd.Timestamp(meta.start, unit='ns', tz='UTC') != pd.Timestamp(start, tz='UTC')
                        or pd.Timestamp(meta.end, unit='ns', tz='UTC') != pd.Timestamp(end, tz='UTC')
                        or list(meta.symbols) != ['ALL_SYMBOLS'] or str(meta.stype_in) != 'raw_symbol'
                        or str(meta.stype_out) != 'instrument_id' or meta.limit):
                    return False
            df = store.to_df(map_symbols=False)
    except Exception:
        return False
    if expect is not None:
        dataset, schema, start, end = expect
        if not len(df):
            return False  # an equity month always has records
        ts = df.index.to_series()  # the DBN index timestamp: ts_event for ohlcv, ts_recv for statistics
        if ts.isna().any():
            return False
        if (not df['rtype'].isin(RTYPES.get(schema, df['rtype'].unique())).all()
                or not df['publisher_id'].isin(PUBLISHERS.get(dataset, df['publisher_id'].unique())).all()
                or (ts < pd.Timestamp(start, tz='UTC')).any() or (ts >= pd.Timestamp(end, tz='UTC')).any()):
            return False
        if schema == SCHEMA and ((ts != ts.dt.normalize()).any()
                                 or pd.MultiIndex.from_arrays([df['instrument_id'], df.index]).duplicated().any()):
            return False  # daily bars sit at UTC midnight, one per instrument and day
    if mappings is None:
        return True
    if not len(df):
        return bool(mappings)
    try:
        iv = pd.DataFrame(_intervals(mappings), columns=['symbol', 'instrument_id', 'd0', 'd1'])
    except (KeyError, TypeError, ValueError, AttributeError):
        return False
    if iv.empty:
        return False
    rec = pd.DataFrame({'instrument_id': df['instrument_id'].to_numpy(),
                        'day': df.index.tz_convert('UTC').strftime('%Y-%m-%d')}).reset_index(drop=True)
    rec['row'] = range(len(rec))
    j = rec.merge(iv, on='instrument_id')
    hit = j[(j['d0'] <= j['day']) & (j['day'] < j['d1'])]
    per_row = hit.groupby('row').size()
    if len(per_row) != len(rec) or not bool((per_row == 1).all()):
        return False
    schema = expect[1] if expect is not None else SCHEMA
    return not (schema == SCHEMA and hit.duplicated(['symbol', 'day']).any())  # one daily bar per symbol-day


def _intervals(mappings: dict) -> list[tuple[str, int, str, str]]:
    """Parse the symbology sidecar strictly: non-empty symbols, exact uint32 ids, ISO dates with d0 < d1."""
    import re
    out = []
    for symbol, xs in mappings.items():
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError(f'bad symbol {symbol!r}')
        for x in xs:
            sid, d0, d1 = x['s'], x['d0'], x['d1']
            if not (isinstance(sid, str) and re.fullmatch(r'\d+', sid) and int(sid) < 2 ** 32):
                raise ValueError(f'bad instrument id {sid!r}')
            if (date.fromisoformat(d0).isoformat() != d0 or date.fromisoformat(d1).isoformat() != d1
                    or d0 >= d1):
                raise ValueError(f'bad interval {d0}..{d1}')
            out.append((symbol, int(sid), d0, d1))
    return out


def month_check(dataset: str, schema: str, start: str, end: str):
    """dbn_ok bound to the request a month's file must come from."""
    return lambda path, mappings=None: dbn_ok(path, mappings, (dataset, schema, start, end))


def validate_month(folder: Path, label: str, valid=dbn_ok) -> str:
    """'ok' (bars + covering mappings), 'resolve' (paid bars stored or a complete staged download, free mappings
    missing), 'buy' (nothing usable stored) or 'invalid' (a marker without good bars, corrupt bars, or mappings that
    do not cover every record)."""
    bars, marker, part = (folder / f'{label}.dbn.zst', folder / f'{label}.symbology.json',
                          folder / f'{label}.dbn.zst.part')
    if not marker.exists():
        if bars.exists():
            return 'resolve' if valid(bars) else 'invalid'
        return 'resolve' if part.exists() and valid(part) else 'buy'
    try:
        mappings = json.loads(marker.read_text())
    except ValueError:
        return 'invalid'
    if not isinstance(mappings, dict) or not mappings or not bars.exists() or not valid(bars, mappings):
        return 'invalid'
    return 'ok'


def fetch_months(client, dataset: str, wanted: list[tuple[str, str, str]], root: Path,
                 schema: str = SCHEMA, valid=None) -> list[str]:
    """Complete every month in `wanted`; returns the labels completed now.

    A download is staged at <label>.dbn.zst.part and promoted only once it decodes, so a killed run never forces a
    re-buy of a complete file. Paid bars are kept when the free symbology call fails; the next run only resolves.
    An invalid stored month raises ValueError instead of being skipped or silently re-bought. An advisory lock
    (released by the OS if the process dies) stops two runs working on one month.
    """
    import fcntl
    folder = folder_for(root, dataset, schema)
    folder.mkdir(parents=True, exist_ok=True)
    done = []
    for label, start, end in wanted:
        check = valid or month_check(dataset, schema, start, end)
        state = validate_month(folder, label, check)
        if state == 'ok':
            continue
        if state == 'invalid':
            raise ValueError(f'{folder / label}: stored month is invalid; inspect it before buying again')
        bars, marker, part = (folder / f'{label}.dbn.zst', folder / f'{label}.symbology.json',
                              folder / f'{label}.dbn.zst.part')
        with open(folder / f'{label}.lock', 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not bars.exists():
                if not (part.exists() and check(part)):
                    part.unlink(missing_ok=True)
                    client.timeseries.get_range(dataset=dataset, schema=schema, symbols='ALL_SYMBOLS', start=start,
                                                end=end, path=str(part))
                    if not check(part):
                        raise ValueError(f'{part}: download does not decode; kept for inspection')
                os.replace(part, bars)
            sym = client.symbology.resolve(dataset=dataset, symbols='ALL_SYMBOLS', stype_in='raw_symbol',
                                           stype_out='instrument_id', start_date=start, end_date=end)
            if not isinstance(sym.get('result'), dict) or not sym['result']:
                raise ValueError(f'{bars}: symbology resolve returned no mappings; not marked complete')
            if not check(bars, sym['result']):
                raise ValueError(f'{bars}: symbology does not map every record to one symbol; not marked complete')
            mtmp = folder / f'{label}.symbology.json.part'
            mtmp.write_text(json.dumps(sym['result']))
            os.replace(mtmp, marker)
        done.append(label)
    return done
