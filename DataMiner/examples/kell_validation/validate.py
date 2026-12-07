"""Frozen-rule validation of the Kell stages (production rules at commit 945e454).

Pre-registered before running (2026-12-02):
  Universes  design = S&P 500 + NDX (current); explored = Russell 2000 ex SPX/NDX (used to pick filters);
             fresh = names in some index list 2025-26 but in none today (R1000 mid caps, names dropped
             from indexes), never used in any earlier research. Verdict comes from `fresh`.
  Trades     production kell_frame + market filter + RS; one trade per ticker at a time; exits as production.
  Control    for each signal, up to 10 other tickers on the SAME date (same market regime), in an uptrend
             (close > SMA200, SMA50 > SMA200), not signalling, RS within +-0.10 of the signal's, traded with
             the SAME stop distance in ATR and the same entry/exit rules.  lift = signal - mean(controls).
  Costs      per side by 50-day average dollar volume: >= $50M 5 bp, $10-50M 15 bp, $2-10M 30 bp, < $2M 60 bp.
  Inference  standard errors clustered by calendar month of the signal.
  Pass       fresh lift > 0 with t >= 2 for the stage (net of costs), and positive in >= 2 of 3 periods.
  Wedge      converging-wedge variant of Wedge Pop: slope of the previous 10 lows > slope of the previous
             10 highs (range narrowing) and the close above the upper line projected to today. Adopt only if
             its lift beats the other pops in design AND fresh.
Read-only Mongo. Usage: python validate.py design|explored|fresh|mid [--limit N] [--out DIR]
"""
import sys
import zlib

import numpy as np
import pandas as pd
from pymongo import MongoClient

from dataminer.momentum import cost_per_side
from dataminer.swing import kell_frame, relative_strength_rank
from dataminer.swing._kell import (MAX_HOLD, MIN_RISK_ATR, STAGES, _rolling_slope, kell_trade_exits,
                                   market_uptrend, one_at_a_time, rs_line_high)

db = MongoClient('mongodb://127.0.0.1:27017', serverSelectionTimeoutMS=5000)['mongogo']
K, RS_BAND, START = 10, 0.10, pd.Timestamp('2000-01-01')


def latest(name):
    return set(db['index_tickers'].find_one({'index_name': name}, sort=[('as_of_date', -1)])['tickers'])


def universe(which):
    spx, ndx, iwm = latest('spx'), latest('ndx'), latest('iwm')
    if which == 'design':
        return spx | ndx
    if which == 'explored':
        return iwm - spx - ndx
    if which == 'mid':   # R1000 names outside SPX/NDX/IWM: never read by Kell research before 2026-12-05
        return (latest('iwd') | latest('iwf')) - spx - ndx - iwm
    ever = set()
    for d in db['index_tickers'].find({}, {'tickers': 1}):
        ever |= set(d['tickers'])
    current = set()
    for name in db['index_tickers'].distinct('index_name'):
        current |= latest(name)
    return ever - current


def frames(tickers, end=None, min_bars=400):
    """Daily bars by ticker from 1998; `end` (date) bounds the query itself (trade_date < end); tickers with
    `min_bars` valid bars or fewer are dropped."""
    span = {'$gte': '1998,01,01'}
    if end is not None:
        span['$lt'] = f'{end:%Y,%m,%d}'
    d = pd.DataFrame(list(db['ticker_daily_info'].find(
        {'ticker': {'$in': sorted(tickers)}, 'interval': '1d', 'trade_date': span},
        {'_id': 0, 'ticker': 1, 'trade_date': 1, 'open': 1, 'high': 1, 'low': 1, 'close': 1, 'volume': 1})))
    d['date'] = pd.to_datetime(d.trade_date.astype(str).str[:10], format='%Y,%m,%d', errors='coerce')
    out = {}
    for t, g in d.dropna(subset=['date']).groupby('ticker'):
        f = g.drop_duplicates('date', keep='last').set_index('date').sort_index()[
            ['open', 'high', 'low', 'close', 'volume']].astype(float)
        f = f[(f[['open', 'high', 'low', 'close']] > 0).all(axis=1) & (f.high >= f.low) & (f.volume > 0)]
        if len(f) > min_bars:
            out[t] = f
    return out


def one_trade(o, lo, c, e20, atr, i, stop):
    """Gross return of a trade signalled on bar i with the given stop (production exits), or nan."""
    n = len(c)
    if i + 1 >= n:
        return np.nan
    entry = o[i + 1]
    if not entry - stop >= MIN_RISK_ATR * atr[i]:
        return np.nan
    for j in range(i + 1, min(i + MAX_HOLD, n - 1) + 1):
        if lo[j] <= stop:
            return min(stop, o[j]) / entry - 1
        if c[j] < e20[j] or j == i + MAX_HOLD:
            return o[j + 1] / entry - 1 if j + 1 < n else np.nan
    return np.nan


def main(which, limit=None, out='.'):
    tickers = sorted(universe(which))
    fr = frames(tickers[:limit] if limit else tickers)
    spx = frames({'^SPX'})['^SPX']['close']
    market_ok = market_uptrend(spx)
    ranks = relative_strength_rank(pd.DataFrame({t: f.close for t, f in fr.items()}).sort_index())
    data, signals, pool = {}, [], {}
    for t, raw in fr.items():
        kf = kell_frame(raw, market_ok=market_ok, rs_rank=ranks[t], market_close=None)  # frozen rules: all pops
        idx = kf.index
        o, lo, c, h = (kf[k].to_numpy() for k in ('open', 'low', 'close', 'high'))
        e20, atr, rs, stop = (kf[k].to_numpy() for k in ('ema20', 'atr', 'rs', 'stop'))
        dv = (raw.close * raw.volume).rolling(50).mean().to_numpy()
        data[t] = (o, lo, c, e20, atr, dv)
        ret, exits = kell_trade_exits(kf, cost=0)
        any_sig = np.any([kf[s].to_numpy() for s in STAGES], axis=0)
        taken = one_at_a_time(any_sig, exits) & (idx >= START)
        warm = np.arange(len(kf)) >= 250
        up = ((kf.close > kf.sma200) & (kf.sma50 > kf.sma200)).to_numpy() & warm & ~any_sig & ~np.isnan(rs)
        for i in np.flatnonzero(up & (idx >= START)):
            pool.setdefault(idx[i], []).append((t, i, rs[i]))
        at_high = rs_line_high(kf.close, spx).to_numpy(bool)
        sh, sl = _rolling_slope(kf.high.shift()) / atr, _rolling_slope(kf.low.shift()) / atr
        upper = kf.high.shift().rolling(10).mean() + _rolling_slope(kf.high.shift()) * 5.5
        conv = ((sl > sh) & (kf.close > upper)).to_numpy()
        for i in np.flatnonzero(taken):
            stage = 'wedge_pop' if kf['wedge_pop'].iat[i] else 'ema_crossback'
            signals.append({'stage': stage, 'ticker': t, 'i': i, 'date': idx[i], 'ret': ret[i],
                            'd_atr': (c[i] - stop[i]) / atr[i], 'rs': rs[i], 'rs_high': at_high[i],
                            'conv_wedge': conv[i], 'dv': dv[i]})
    rows = []
    for s in signals:
        cands = [p for p in pool.get(s['date'], []) if p[0] != s['ticker'] and abs(p[2] - s['rs']) <= RS_BAND]
        rng = np.random.default_rng(zlib.crc32(f"{s['ticker']}{s['date']}".encode()))
        rng.shuffle(cands)
        ctrl, ccost = [], []
        for t, i, _ in cands:
            o, lo, c, e20, atr, dv = data[t]
            r = one_trade(o, lo, c, e20, atr, i, c[i] - s['d_atr'] * atr[i])
            if not np.isnan(r):
                ctrl.append(r)
                ccost.append(cost_per_side(dv[i]))
            if len(ctrl) == K:
                break
        if ctrl:
            net = s['ret'] - 2 * cost_per_side(s['dv'])
            rows.append({**s, 'net': net, 'ctrl_net': np.mean(np.array(ctrl) - 2 * np.array(ccost)), 'n_ctrl': len(ctrl)})
    df = pd.DataFrame(rows)
    df['lift'] = df.net - df.ctrl_net
    df.to_pickle(f"{out}/val_{which}{f'_limit{limit}' if limit else ''}.pkl")
    last = pd.Series({t: f.index[-1] for t, f in fr.items()})
    print(which, len(fr), 'tickers;', int((last < '2026-11-01').sum()), 'stopped trading before Nov 2026;',
          len(df), 'signals with controls')


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('which', choices=('design', 'explored', 'fresh', 'mid'))
    ap.add_argument('--limit', type=int)
    ap.add_argument('--out', default='.')
    a = ap.parse_args()
    main(a.which, a.limit, a.out)
