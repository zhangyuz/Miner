"""Run the Kell exits test for one universe (docs/superpowers/specs/2026-12-06-kell-exits-design.md).

Trades: production signals (kell_frame with the ^SPX market filter, RS and the RS line), one trade per
ticker at a time under the production exit E0, from 2000. Every trade is replayed under each rule in
RULES with the same entry and initial stop; trades unfinished under any rule are dropped from all.
Realistic check: per rule, one trade per ticker at a time under that rule's own exits.

Read-only Mongo. Usage: python exit_rules.py design|mid|explored|fresh [--limit N] [--out DIR]
"""
import argparse
import os
import time

import numpy as np
import pandas as pd
from validate import START, frames, universe

from dataminer.momentum import cost_per_side
from dataminer.swing import kell_frame, relative_strength_rank
from dataminer.swing._kell import kell_trade_exits, market_uptrend, one_at_a_time
from dataminer.swing._kell_research import RULES, exit_bars, exit_trade, net_r, trade_r

OUT = os.path.expanduser('~/miner-data/research/kell_exits')
FINISHED = ('stop', 'ratchet', 'trail', 'time')


def record(which, t, f, i, stage, rule, res, dv):
    cost = cost_per_side(dv)
    return {'universe': which, 'stage': stage, 'rule': rule, 'ticker': t, 'date': f.index[i], 'i': int(i),
            'ret': res.ret, 'risk': res.risk, 'net_r': net_r(res.ret, res.risk, cost), 'exit': res.exit,
            'reason': res.reason, 'hold': res.exit - i, 'dv': dv}


def run(which: str, limit=None, out=OUT) -> None:
    t0 = time.time()
    tickers = sorted(universe(which))
    fr = frames(tickers[:limit] if limit else tickers)
    spx = frames({'^SPX'})['^SPX']['close']
    market = market_uptrend(spx)
    ranks = relative_strength_rank(pd.DataFrame({t: f.close for t, f in fr.items()}).sort_index())
    paired, realistic, dropped, parity = [], [], 0, 0.0
    for t, raw in fr.items():
        f = kell_frame(raw, market_ok=market, rs_rank=ranks[t], market_close=spx)
        b = exit_bars(f)
        stop = f['stop'].to_numpy()
        pop = f['wedge_pop'].to_numpy(bool)
        signals = (pop | f['ema_crossback'].to_numpy(bool)) & (f.index >= START)
        dv = (raw.close * raw.volume).rolling(50).mean().to_numpy()
        results = {i: {r: exit_trade(b, i, stop[i], r) for r in RULES} for i in np.flatnonzero(signals)}
        taken = one_at_a_time(signals, kell_trade_exits(f, cost=0)[1])
        for i in np.flatnonzero(taken):
            res = results[i]
            if any(x.reason not in FINISHED for x in res.values()):
                dropped += 1
                continue
            ref = trade_r(b.open, b.low, b.close, b.ema20, b.atr, i, stop[i])
            parity = max(parity, abs(res['E0'].ret - ref[0]), abs(res['E0'].risk - ref[1]))
            stage = 'wedge_pop' if pop[i] else 'ema_crossback'
            paired += [record(which, t, f, i, stage, r, x, dv[i]) for r, x in res.items()]
        for r in RULES:
            exits = np.full(len(f), -1)
            for i, res in results.items():
                if res[r].reason in FINISHED:
                    exits[i] = res[r].exit
            for i in np.flatnonzero(one_at_a_time(signals, exits)):
                realistic.append(record(which, t, f, i, 'wedge_pop' if pop[i] else 'ema_crossback', r,
                                        results[i][r], dv[i]))
    assert parity < 1e-12, f'E0 differs from trade_r by {parity}'
    p, q = pd.DataFrame(paired), pd.DataFrame(realistic)
    suffix = f'_limit{limit}' if limit else ''
    os.makedirs(out, exist_ok=True)
    p.to_pickle(f'{out}/exits_{which}{suffix}.pkl')
    q.to_pickle(f'{out}/exits_{which}{suffix}_realistic.pkl')
    print(which, len(fr), 'tickers;', f'{time.time() - t0:.0f}s;', 'dropped unfinished:', dropped,
          f'E0 parity max diff {parity:.1e}')
    pd.set_option('display.width', 200)
    print(p.pivot_table(index='rule', columns='stage', values='net_r', aggfunc=['size', 'mean']).round(3).to_string())


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('which', choices=('design', 'explored', 'fresh', 'mid'))
    ap.add_argument('--limit', type=int)
    ap.add_argument('--out', default=OUT)
    a = ap.parse_args()
    run(a.which, a.limit, a.out)
