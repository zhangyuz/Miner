"""Analysis for the Kell loose-exits test (docs/superpowers/specs/2026-12-06-kell-loose-exits-design.md).

explore: design + explored only -> grid table and picks.json (written once).
confirm: reads picks.json -> verdicts on mid + fresh, then mid + fresh grid diagnostics, then each
horizon's per-stage policy on all four universes beside E0 (frequency, R, concurrency).

Usage: python loose_analyze.py explore|confirm [--suffix _limit40] [--out DIR]
"""
import argparse
import os

import numpy as np
import pandas as pd
from loose_exits import END, OUT
from validate import START

from dataminer.swing._kell_loose import (E0, GRID, HORIZONS, concurrency, confirm_verdicts, paired_set,
                                         pick_trails, policy_trades, read_picks, top_share, write_picks)

EXPLORE, CONFIRM_U = ('design', 'explored'), ('mid', 'fresh')
PERIODS = (('00-12', '2000-01-01', '2012-12-31'), ('13-19', '2013-01-01', '2019-12-31'),
           ('20-26', '2020-01-01', '2026-12-31'))
YEARS = (END - START).days / 365.25
DAYS = pd.bdate_range(START, END)


def load(universes, suffix, out):
    return pd.concat([pd.read_pickle(f'{out}/signals_{u}{suffix}.pkl') for u in universes], ignore_index=True)


def trade_stats(g: pd.DataFrame) -> dict:
    hold = g['exit_bar'] - g['i']
    r = g['net_r']
    return {'n': len(g), 'R': r.mean(), 'median R': r.median(), 'win %': 100 * (r > 0).mean(),
            '% >=3R': 100 * (r >= 3).mean(), 'hold': hold.mean(), 'R/session': r.sum() / hold.sum(),
            'top5% share': top_share(r) if r.sum() > 0 else np.nan,
            '% stop': 100 * (g['reason'] == 'stop').mean(), '% time': 100 * (g['reason'] == 'time').mean()}


def grid_table(d: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for (u, stage, e), g in d.groupby(['universe', 'stage', 'exit'], sort=False):
        row = {'universe': u, 'stage': stage, 'exit': e, **trade_stats(g), 'dR': g['dr'].mean(),
               '% changed': 100 * (g['dr'] != 0).mean()}
        for lbl, lo, hi in PERIODS:
            row[f'dR {lbl}'] = g.loc[(g['date'] >= lo) & (g['date'] <= hi), 'dr'].mean()
        rows.append(row)
    order = {e: k for k, e in enumerate(GRID)}
    return pd.DataFrame(rows).sort_values(['universe', 'stage', 'exit'], key=lambda c: c.map(order)
                                          if c.name == 'exit' else c)


def realistic(s: pd.DataFrame, policies: dict) -> pd.DataFrame:
    rows = []
    for label, policy in policies.items():
        for u, su in s.groupby('universe', sort=False):
            t = policy_trades(su, policy)
            done = t[t['reason'].isin(('stop', 'trail', 'time'))]
            mean, p95 = concurrency(done, DAYS)
            rows.append({'policy': label, 'universe': u, 'trades/yr': len(done) / YEARS,
                         'unfinished': int((t['reason'] == 'open').sum()), **trade_stats(done),
                         'total R': done['net_r'].sum(), 'open mean': mean, 'open p95': p95})
    return pd.DataFrame(rows)


def show(title, df):
    print(f'\n== {title}')
    print(df.round(3).to_string(index=False))


def explore(suffix, out):
    s = load(EXPLORE, suffix, out)
    d = paired_set(s)
    print('paired trades per universe:', d[d['exit'] == E0].groupby('universe').size().to_dict(),
          '| dropped (unfinished under some exit):',
          s[s['exit'] == E0].groupby('universe').size().sub(d[d['exit'] == E0].groupby('universe').size()).to_dict(),
          '(includes trades E0 does not take)')
    show('Grid on design + explored (paired E0 trades; dR = exit - E0)', grid_table(d))
    pool = d.groupby(['stage', 'exit'], sort=False)['dr'].mean().unstack(0)
    show('Pooled design + explored mean dR (the pick reads this)', pool.reset_index())
    picks = pick_trails(d)
    write_picks(picks, f'{out}/picks{suffix}.json')
    print('\npicks:', picks)
    show('Realistic per grid exit (one trade per ticker at a time, both stages)',
         realistic(s, {e: {'wedge_pop': e, 'ema_crossback': e} for e in GRID}))


def confirm(suffix, out):
    picks = read_picks(f'{out}/picks{suffix}.json')
    print('picks:', picks)
    s = load(CONFIRM_U, suffix, out)
    d = paired_set(s)
    v = confirm_verdicts(d, picks)
    show('Verdicts (6 decisions, Holm at 10%)', v)
    show('Diagnostics: grid on mid + fresh (decides nothing)', grid_table(d))
    everything = load(EXPLORE + CONFIRM_U, suffix, out)
    policies = {'E0': {'wedge_pop': E0, 'ema_crossback': E0}, **{h: picks[h] for h in HORIZONS}}
    show('Horizon policies, all four universes (realistic, decides nothing)', realistic(everything, policies))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=('explore', 'confirm'))
    ap.add_argument('--suffix', default='')
    ap.add_argument('--out', default=OUT)
    a = ap.parse_args()
    pd.set_option('display.width', 300)
    pd.set_option('display.max_columns', 40)
    pd.set_option('display.max_rows', 300)
    (explore if a.cmd == 'explore' else confirm)(a.suffix, a.out)
