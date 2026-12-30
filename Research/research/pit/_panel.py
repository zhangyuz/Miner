"""Security panel: primary feed per security-day, identity chains, renames, splits (entry spec: Security identity,
Splits, Stage-2 price conventions; overlay spec rev 3).

All functions are pure on DataFrames with a `day` column of `datetime.date`.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from pandas import DataFrame

NYS = 'XNYS.PILLAR'
GAP, TRANSFER, RENAME, JUMP, TOL, VOL_WIN = 10, 0.20, 0.05, 3.0, 0.03, 10
_FORWARD = (2, 3, 4, 5, 6, 8, 10, 15, 20, 25, 30, 50)
SPLIT_RATIOS = _FORWARD + tuple(1 / k for k in _FORWARD)   # no 3:2 — measured: it flags crash days (2026-12-06)
PRICES = ('open', 'high', 'low', 'close')


def primary(feeds: DataFrame) -> DataFrame:
    """One row per (symbol, day): the feed with a priced auction (close first, then open); among feeds tied on that,
    the previous day's chosen feed (the listing venue is known before the open), then the larger volume over the
    symbol's previous 20 sessions on that feed, then XNYS.PILLAR. Official prices replace the venue open/close where
    present; high/low are widened to cover them."""
    f = feeds.sort_values(['feed', 'symbol', 'day']).copy()
    f['pc'], f['po'] = f['auc_close'].notna(), f['auc_open'].notna()
    f['prior'] = (f.groupby(['feed', 'symbol'], sort=False)['volume']
                  .transform(lambda v: v.fillna(0).rolling(20, min_periods=1).sum().shift(1)).fillna(0))
    f['nys'] = f['feed'] == NYS
    f = f.sort_values(['symbol', 'day', 'pc', 'po', 'prior', 'nys'], ascending=[True, True, False, False, False, False])
    top = f.groupby(['symbol', 'day'], sort=False)[['pc', 'po']].transform('first')
    tied = f[(f['pc'] == top['pc']) & (f['po'] == top['po'])]
    p = tied.drop_duplicates(['symbol', 'day'], keep='first').copy()
    multi = tied.groupby(['symbol', 'day'], sort=False)['feed'].agg(set)
    multi = multi[multi.map(len) > 1]
    if len(multi):
        p = p.set_index(['symbol', 'day'])
        for sym in multi.index.get_level_values(0).unique():
            days = p.loc[sym].index
            for i in range(1, len(days)):
                opts = multi.get((sym, days[i]))
                prev = p.at[(sym, days[i - 1]), 'feed']
                if opts is not None and prev in opts and p.at[(sym, days[i]), 'feed'] != prev:
                    p.loc[(sym, days[i])] = tied[(tied['symbol'] == sym) & (tied['day'] == days[i])
                                                 & (tied['feed'] == prev)].iloc[0].drop(['symbol', 'day'])
        p = p.reset_index()
    p['official_open'], p['official_close'] = p['po'], p['pc']
    p['open'] = p['auc_open'].fillna(p['open'])
    p['close'] = p['auc_close'].fillna(p['close'])
    p = p.dropna(subset=['open', 'close'])
    p['high'] = np.fmax(np.fmax(p['high'].to_numpy(float), p['open']), p['close'])
    p['low'] = np.fmin(np.fmin(p['low'].to_numpy(float), p['open']), p['close'])
    cols = ['symbol', 'day', 'feed', 'open', 'high', 'low', 'close', 'volume', 'official_open', 'official_close']
    return p[cols].sort_values(['symbol', 'day']).reset_index(drop=True)


def _pos(days, sessions) -> np.ndarray:
    return pd.Index(sessions).get_indexer(pd.Index(days))


def chains(panel: DataFrame, sessions, reuse: dict) -> DataFrame:
    """Adds `sid` = symbol@first-day. A new sid starts at a gap of more than 10 sessions, on a reuse day, or on a
    feed change whose open is more than 20% from the previous close (a listing transfer within 20% continues).
    Rows on days that are not sessions (a venue's UTC day after a Friday's late after-hours) are dropped."""
    c = panel[pd.Index(panel['day']).isin(pd.Index(sessions))]   # UTC-day bars spill onto non-sessions
    c = c.sort_values(['symbol', 'day']).reset_index(drop=True)
    pos = _pos(c['day'], sessions)
    g = c.groupby('symbol', sort=False)
    first = (c['symbol'] != c['symbol'].shift()).to_numpy()
    prev_pos = pd.Series(pos).groupby(c['symbol']).shift().to_numpy()
    prev_close, prev_feed = g['close'].shift().to_numpy(), g['feed'].shift().to_numpy()
    gap = (pos - prev_pos - 1) > GAP
    jump = (c['feed'].to_numpy() != prev_feed) & (np.abs(c['open'].to_numpy() / prev_close - 1) > TRANSFER)
    pairs = {(s, d) for s, ds in reuse.items() for d in ds}
    re = np.array([(s, d) in pairs for s, d in zip(c['symbol'], c['day'])]) if pairs else np.zeros(len(c), bool)
    brk = first | (~first & (gap | jump | re))
    start = c['day'].where(brk).ffill()
    c['sid'] = c['symbol'] + '@' + pd.to_datetime(start).dt.strftime('%Y%m%d')
    return c


def link_renames(c: DataFrame, sessions):
    """({new sid: old sid}, ambiguous count): a sid ending on session t links to one of another symbol starting on
    t+1 on the same feed with its open within 5% of the old close, when each side has exactly one candidate."""
    last = c.groupby('sid', sort=False).tail(1)[['sid', 'symbol', 'feed', 'day', 'close']]
    first = c.groupby('sid', sort=False).head(1)[['sid', 'symbol', 'feed', 'day', 'open']]
    last = last.assign(nxt=_pos(last['day'], sessions) + 1)
    first = first.assign(pos=_pos(first['day'], sessions))
    m = last.merge(first, left_on=['nxt', 'feed'], right_on=['pos', 'feed'], suffixes=('_a', '_b'))
    m = m[(m['symbol_a'] != m['symbol_b']) & (np.abs(m['open'] / m['close'] - 1) <= RENAME)]
    na, nb = m.groupby('sid_a')['sid_b'].transform('size'), m.groupby('sid_b')['sid_a'].transform('size')
    ok = (na == 1) & (nb == 1)
    return dict(zip(m.loc[ok, 'sid_b'], m.loc[ok, 'sid_a'])), int(m.loc[~ok, 'sid_a'].nunique())


def jumps(c: DataFrame, explained: set) -> DataFrame:
    """Overnight open / previous close above 3x or below 1/3x within a sid, not in `explained` {(sid, day)}."""
    c = c.sort_values(['sid', 'day'])
    prev = c.groupby('sid', sort=False)['close'].shift()
    ratio = c['open'] / prev
    hit = (ratio > JUMP) | (ratio < 1 / JUMP)
    out = c.loc[hit, ['symbol', 'sid', 'day']].assign(ratio=ratio[hit])
    keep = [(s, d) not in explained for s, d in zip(out['sid'], out['day'])]
    return out[keep].reset_index(drop=True)


def detect_splits(frame: DataFrame) -> list:
    """[(day, k)]: open / previous close = 1/k within 3% and the median volume of the 10 sessions from that day over
    the 10 before lies in (k/2, 2k), open: unchanged volume on a 2:1 move is not a split."""
    o, c, v = (frame[k].to_numpy(float) for k in ('open', 'close', 'volume'))
    days = list(frame['day'])
    r = np.full(len(o), np.nan)
    r[1:] = o[1:] / c[:-1]
    out = []
    for t in np.flatnonzero((r < 0.69) | (r > 1.94)):
        before, after = v[max(0, t - VOL_WIN):t], v[t:t + VOL_WIN]
        vb = np.median(before) if len(before) else np.nan
        for k in SPLIT_RATIOS:
            if abs(r[t] * k - 1) <= TOL:
                if vb > 0 and k / 2 < np.median(after) / vb < 2 * k:
                    out.append((days[t], k))
                break
    return out


def implied_events(raw: pd.Series, ref: pd.Series, win: int = 5) -> list:
    """[(day, k)] where an adjusted reference series disagrees with the raw one by more than 3% on a day and the
    level ratio raw/ref shifts persistently: k = median(ratio over the `win` bars before) / median(ratio over the
    `win` bars from that day), both sides needing at least 3 bars. Catches splits, spin-offs and large special
    dividends; a single bad reference bar (which reverts) and days lacking the previous bar are ignored. Events are
    found in date order and the ratio before each found event is rescaled by its k, so a wobble right after an event
    cannot report it again; the event day's own ratio move must match k within 3% and the ratio must not return to
    its old level within the window, so a wobble before an event cannot carry its date."""
    ref = ref.reindex(raw.index)
    k_day = (1 + ref.pct_change(fill_method=None)) / (1 + raw.pct_change(fill_method=None))
    level = (raw / ref).to_numpy(float, copy=True)
    out = []
    for t in np.flatnonzero((k_day.notna() & ((k_day - 1).abs() > TOL)).to_numpy()):
        before, after = level[max(0, t - win):t], level[t:t + win]
        before, after = before[np.isfinite(before)], after[np.isfinite(after)]
        if len(before) < 3 or len(after) < 3:
            continue
        k = float(np.median(before) / np.median(after))
        back = np.any(np.abs(after / np.median(before) - 1) <= TOL)       # returns to the old level: not the step
        if abs(k - 1) > TOL and abs(float(k_day.iloc[t]) / k - 1) <= TOL and not back:
            out.append((raw.index[t], k))
            level[:t] = level[:t] / k
    return out


def volume_confirms(frame: DataFrame, d, k: float, win: int = 10) -> bool:
    """Share volume moved inversely with the price factor k at day d, as a split does: the median volume of the
    `win` sessions from d over the `win` before lies in (k^0.5, k^1.5) (or the reverse band for k < 1)."""
    day = np.array(frame['day'].tolist(), dtype=object)
    v = frame['volume'].to_numpy(float)
    before, after = v[day < d][-win:], v[day >= d][:win]
    if len(before) < 3 or len(after) < 3 or not np.median(before) > 0:
        return False
    x = np.log(np.median(after) / np.median(before)) / np.log(k)
    return bool(0.5 < x < 1.5)


def series_factors(c: DataFrame, events: dict) -> np.ndarray:
    """Cumulative adjustment factor per row of `c` (sid, series, day): each (day, k) found on a sid divides every
    earlier row of that sid's *series* (all linked segments), so a rename splice stays continuous."""
    f = np.ones(len(c))
    series = c.groupby('sid', sort=False)['series'].first()
    day = np.array(c['day'].tolist(), dtype=object)
    ser = c['series'].to_numpy()
    for sid, evs in events.items():
        on = ser == series[sid]
        for d, k in evs:
            f[on & (day < d)] *= k
    return f


def adjust(frame: DataFrame, events) -> DataFrame:
    """Prices before each event day divided by k, volumes multiplied by k."""
    a = frame.copy()
    day = np.array(a['day'].tolist(), dtype=object)
    cols = [k for k in PRICES + ('auc_open', 'auc_close') if k in a]
    for d, k in events:
        m = day < d
        a.loc[m, cols] = a.loc[m, cols] / k
        a.loc[m, 'volume'] = a.loc[m, 'volume'] * k
    return a
