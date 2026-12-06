"""Run every Kell signal of one universe under the 8 loose exits (docs/superpowers/specs/2026-12-06-kell-loose-exits-design.md).

Signals: production (kell_frame with the ^SPX market filter, RS rank and the RS line), pop | crossback,
START <= date <= END. Each signal is replayed under every exit in GRID; which trades are taken (E0's
paired set, realistic per exit, per-horizon policies) is decided in loose_analyze.py.

Read-only Mongo. Usage: python loose_exits.py design|explored|mid|fresh [--limit N] [--out DIR]
"""
import argparse
import os
import time

import numpy as np
import pandas as pd
from validate import START, frames, universe

from dataminer.momentum import cost_per_side
from dataminer.swing import kell_frame, relative_strength_rank
from dataminer.swing._kell import market_uptrend
from dataminer.swing._kell_loose import GRID, loose_exit, parse
from dataminer.swing._kell_research import net_r, trade_r

OUT = os.path.expanduser('~/miner-data/research/kell_loose_exits')
END = pd.Timestamp('2026-05-31')


def run(which: str, limit=None, out=OUT) -> None:
    t0 = time.time()
    tickers = sorted(universe(which))
    fr = frames(tickers[:limit] if limit else tickers)
    spx = frames({'^SPX'})['^SPX']['close']
    market = market_uptrend(spx)
    ranks = relative_strength_rank(pd.DataFrame({t: f.close for t, f in fr.items()}).sort_index())
    rows, parity, pops, pops_below = [], 0.0, 0, 0
    exits = [(e, *parse(e)) for e in GRID]
    for t, raw in fr.items():
        f = kell_frame(raw, market_ok=market, rs_rank=ranks[t], market_close=spx)
        a = {k: f[k].to_numpy(float) for k in ('open', 'low', 'close', 'ema20', 'sma50', 'atr')}
        stop = f['stop'].to_numpy()
        pop = f['wedge_pop'].to_numpy(bool)
        signals = (pop | f['ema_crossback'].to_numpy(bool)) & (f.index >= START) & (f.index <= END)
        dv = (raw.close * raw.volume).rolling(50).mean().to_numpy()
        idx = f.index
        for i in np.flatnonzero(signals):
            stage = 'wedge_pop' if pop[i] else 'ema_crossback'
            if pop[i]:
                pops += 1
                pops_below += bool(a['close'][i] < a['sma50'][i])
            cost = cost_per_side(dv[i])
            for e, trail, cap in exits:
                res = loose_exit(a['open'], a['low'], a['close'], a['ema20'], a['sma50'], a['atr'], i, stop[i],
                                 trail, cap)
                if e == 'ema20/30':
                    ref = trade_r(a['open'], a['low'], a['close'], a['ema20'], a['atr'], i, stop[i])
                    if not (np.isnan(ref[0]) and np.isnan(res.ret)):
                        parity = max(parity, abs(res.ret - ref[0]), abs(res.risk - ref[1]))
                rows.append({'universe': which, 'ticker': t, 'i': int(i), 'date': idx[i], 'stage': stage, 'exit': e,
                             'exit_bar': res.exit, 'reason': res.reason,
                             'entry_date': idx[i + 1] if i + 1 < len(idx) else pd.NaT,
                             'exit_date': idx[res.exit] if res.exit >= 0 else pd.NaT,
                             'ret': res.ret, 'risk': res.risk, 'net_r': net_r(res.ret, res.risk, cost),
                             'dv': dv[i]})
    assert parity < 1e-12, f'E0 differs from trade_r by {parity}'
    s = pd.DataFrame(rows)
    suffix = f'_limit{limit}' if limit else ''
    os.makedirs(out, exist_ok=True)
    s.to_pickle(f'{out}/signals_{which}{suffix}.pkl')
    print(which, len(fr), 'tickers;', f'{time.time() - t0:.0f}s;', len(s) // len(GRID), 'signals;',
          f'E0 parity max diff {parity:.1e};', f'pops closing below SMA50: {pops_below}/{pops}')
    print(s.groupby(['exit', 'reason']).size().unstack(fill_value=0).to_string())


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('which', choices=('design', 'explored', 'fresh', 'mid'))
    ap.add_argument('--limit', type=int)
    ap.add_argument('--out', default=OUT)
    a = ap.parse_args()
    run(a.which, a.limit, a.out)
