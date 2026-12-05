"""Run the book-rules test for one universe (docs/superpowers/specs/2026-12-05-kell-book-rules-design.md).

Definitions (one trade per ticker at a time within each definition):
  pop_old       production Wedge Pop (RS-line high) & ^SPX > SMA200
  pop_book      book Wedge Pop (no uptrend needed, first reclaim) & ^SPX > SMA200
  pop_median    pop_book with volume >= 2x the 50-session median
  cb_old        production EMA Crossback (the book's EMA Pullback) & RS top 20% & ^SPX > SMA200
  cb_book       book Crossback (first touch after a reclaim) & RS top 20% & ^SPX > SMA200
  all_nofilter  pop_book | cb_old without a market filter (rows carry spx_ok / qqq_ok)
Controls: same date, RS within 0.10, same stop distance in ATR, not signalling under any definition;
uptrend signals take uptrend controls, bottoming pops take any.

Read-only Mongo. Usage: python book_rules.py design|explored|fresh|mid [--limit N] [--out DIR]
       python book_rules.py design --limit 40 --check   (reproduce validate.py's lift)
"""
import argparse
import os
import time

import numpy as np
import pandas as pd
from validate import START, frames, universe

from dataminer.swing import kell_frame, relative_strength_rank
from dataminer.swing._kell import kell_trade_exits, market_uptrend, one_at_a_time
from dataminer.swing._kell_book import book_frame
from dataminer.swing._kell_research import match_controls, trade_r

OUT = os.path.expanduser('~/miner-data/research/kell_book')
RS_MIN = 0.8
TAGS = ('pop_uptrend', 'ema_tight', 'extensions', 'liquid_book', 'spx_ok', 'qqq_ok', 'rvol', 'rvol_median', 'rs')


def definitions(f: pd.DataFrame) -> dict:
    """definition -> (signal mask, is-pop mask)."""
    leader, spx = f['rs'] > RS_MIN, f['spx_ok']
    pull = f['ema_pullback'] & leader
    return {'pop_old': (f['wedge_pop'] & spx, f['wedge_pop']),
            'pop_book': (f['wedge_pop_book'] & spx, f['wedge_pop_book']),
            'pop_median': (f['wedge_pop_median'] & spx, f['wedge_pop_median']),
            'cb_old': (pull & spx, f['wedge_pop'] & False),
            'cb_book': (f['crossback_book'] & leader & spx, f['wedge_pop'] & False),
            'all_nofilter': (f['wedge_pop_book'] | pull, f['wedge_pop_book'])}


def run(which: str, limit=None, out=OUT) -> None:
    t0 = time.time()
    tickers = sorted(universe(which))
    fr = frames(tickers[:limit] if limit else tickers)
    idx_bars = frames({'^SPX', 'QQQ'})
    spx, qqq = idx_bars['^SPX']['close'], idx_bars['QQQ']['close']
    ranks = relative_strength_rank(pd.DataFrame({t: f.close for t, f in fr.items()}).sort_index())
    data, sigs, keep_pool = {}, [], {}
    for t, raw in fr.items():
        f = book_frame(raw, rs_rank=ranks[t], market_close=spx, spx_close=spx, qqq_close=qqq)
        idx = f.index
        o, lo, c, e20, atr = (f[k].to_numpy() for k in ('open', 'low', 'close', 'ema20', 'atr'))
        dv = (raw.close * raw.volume).rolling(50).mean().to_numpy()
        data[t] = (o, lo, c, e20, atr, dv)
        stop_pop = lo
        stop_cb = np.minimum(lo, e20) - 0.25 * atr
        exits_pop = kell_trade_exits(f, stops=stop_pop, cost=0)[1]
        exits_cb = kell_trade_exits(f, stops=stop_cb, cost=0)[1]
        defs = definitions(f)
        any_sig = np.zeros(len(f), bool)
        after = (idx >= START)
        for name, (mask, is_pop) in defs.items():
            m, p = mask.to_numpy(bool), is_pop.to_numpy(bool)
            any_sig |= m
            stop = np.where(p, stop_pop, stop_cb)
            taken = one_at_a_time(m, np.where(p, exits_pop, exits_cb)) & after
            for i in np.flatnonzero(taken):
                ret, risk = trade_r(o, lo, c, e20, atr, i, stop[i])
                if np.isnan(ret):
                    continue
                row = {'definition': name, 'stage': 'wedge_pop' if p[i] else 'ema_crossback', 'ticker': t, 'i': i,
                       'date': idx[i], 'd_atr': (c[i] - stop[i]) / atr[i], 'ret': ret, 'risk': risk, 'dv': dv[i],
                       'uptrend': bool(f['pop_uptrend'].iat[i]) or not p[i], 'atr_pct': atr[i] / c[i],
                       'ema_gap_pct': f['ema_gap_pct'].iat[i - 1], 'dist200_atr': (c[i] - f['sma200'].iat[i]) / atr[i]}
                row.update({k: f[k].iat[i] for k in TAGS})
                sigs.append(row)
        warm = (np.arange(len(f)) >= 250) & after & ~any_sig & f['rs'].notna().to_numpy()
        keep_pool[t] = (np.flatnonzero(warm), f['rs'].to_numpy(), f['pop_uptrend'].to_numpy(bool), idx)
    signals = pd.DataFrame(sigs)
    bottom_dates = set(signals.loc[~signals.uptrend, 'date'])
    pool = {}
    for t, (bars, rs, up, idx) in keep_pool.items():
        for i in bars:
            if up[i] or idx[i] in bottom_dates:
                pool.setdefault(idx[i], []).append((t, i, rs[i], bool(up[i])))
    results, fe_rows = [], []
    for name, g in signals.groupby('definition', sort=False):
        ctrls = []
        m = match_controls(g, pool, data, controls=ctrls)
        results.append(m)
        fe_rows.append(pd.DataFrame([{'definition': name, 'ticker': r['ticker'], 'date': r['date'], 'y': r['net_r'],
                                      'signal': 1, 'rs': r['rs'], 'stop_atr': r['d_atr'], 'atr_pct': r['atr_pct']}
                                     for r in m.to_dict('records')]))
        fe_rows.append(pd.DataFrame([{'definition': name, 'ticker': r['ticker'], 'date': r['date'], 'y': r['net_r'],
                                      'signal': 0, 'rs': r['rs'], 'stop_atr': r['d_atr'], 'atr_pct': r['atr_pct']}
                                     for r in ctrls]))
    df = pd.concat(results, ignore_index=True)
    suffix = f'_limit{limit}' if limit else ''
    os.makedirs(out, exist_ok=True)
    df.to_pickle(f'{out}/book_{which}{suffix}.pkl')
    pd.concat(fe_rows, ignore_index=True).to_pickle(f'{out}/book_{which}{suffix}_fe.pkl')
    print(which, len(fr), 'tickers;', f'{time.time() - t0:.0f}s')
    print(df.groupby('definition', sort=False).agg(n=('lift_r', 'size'), lift_r=('lift_r', 'mean')).to_string())
    print('signals without controls dropped:',
          (signals.groupby('definition').size() - df.groupby('definition').size()).to_dict())


def check(which: str, limit: int, out=OUT) -> None:
    """validate.py's frozen-rule signals through match_controls must give validate.py's lift."""
    tickers = sorted(universe(which))
    fr = frames(tickers[:limit])
    spx = frames({'^SPX'})['^SPX']['close']
    ranks = relative_strength_rank(pd.DataFrame({t: f.close for t, f in fr.items()}).sort_index())
    data, sigs, pool = {}, [], {}
    for t, raw in fr.items():
        kf = kell_frame(raw, market_ok=market_uptrend(spx), rs_rank=ranks[t], market_close=None)
        idx = kf.index
        o, lo, c, e20, atr, rs, stop = (kf[k].to_numpy() for k in ('open', 'low', 'close', 'ema20', 'atr', 'rs', 'stop'))
        dv = (raw.close * raw.volume).rolling(50).mean().to_numpy()
        data[t] = (o, lo, c, e20, atr, dv)
        ret, exits = kell_trade_exits(kf, cost=0)
        any_sig = (kf['wedge_pop'] | kf['ema_crossback']).to_numpy()
        taken = one_at_a_time(any_sig, exits) & (idx >= START)
        up = ((kf.close > kf.sma200) & (kf.sma50 > kf.sma200)).to_numpy() & (np.arange(len(kf)) >= 250) & ~any_sig & ~np.isnan(rs)
        for i in np.flatnonzero(up & (idx >= START)):
            pool.setdefault(idx[i], []).append((t, i, rs[i], True))
        for i in np.flatnonzero(taken):
            r, risk = trade_r(o, lo, c, e20, atr, i, stop[i])
            sigs.append({'ticker': t, 'i': i, 'date': idx[i], 'rs': rs[i], 'd_atr': (c[i] - stop[i]) / atr[i],
                         'uptrend': True, 'ret': ret[i], 'risk': risk, 'dv': dv[i]})
    mine = match_controls(pd.DataFrame(sigs), pool, data).set_index(['ticker', 'date'])
    ref = pd.read_pickle(f'{out}/val_{which}_limit{limit}.pkl').set_index(['ticker', 'date'])
    both = mine.join(ref[['lift']].rename(columns={'lift': 'lift_ref'}), how='outer')
    diff = (both['lift'] - both['lift_ref']).abs()
    print(f'check: {len(mine)} mine, {len(ref)} validate.py, max |lift diff| {diff.max():.2e}, '
          f'missing {int(diff.isna().sum())}')
    assert len(mine) == len(ref) and diff.max() < 1e-9, 'book_rules measurement differs from validate.py'


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('which', choices=('design', 'explored', 'fresh', 'mid'))
    ap.add_argument('--limit', type=int)
    ap.add_argument('--out', default=OUT)
    ap.add_argument('--check', action='store_true')
    a = ap.parse_args()
    check(a.which, a.limit, a.out) if a.check else run(a.which, a.limit, a.out)
