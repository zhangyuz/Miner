"""Decisions for the Kell exits test (adoption rules fixed in docs/superpowers/specs/2026-12-06-kell-exits-design.md).

dr = net R(rule) - net R(E0) on the same trade. A rule is adopted for a stage only if mean dr > 0 in
design and mid, > 0 in explored or fresh, the pooled design+mid one-sided p (month-clustered) survives
Holm over the 8 decisions at 10%, and >= 30 mid trades change. Usage: python exit_analyze.py
[--suffix _limit40] [--out DIR]
"""
import argparse
import os

import numpy as np
import pandas as pd

from dataminer.swing._kell_research import DECIDED, clustered_mean, paired_verdicts

UNIVERSES = ('design', 'mid', 'explored', 'fresh')
PERIODS = (('00-12', '2000-01-01', '2012-12-31'), ('13-19', '2013-01-01', '2019-12-31'),
           ('20-26', '2020-01-01', '2026-12-31'))
KEY = ['universe', 'stage', 'ticker', 'i']


def months(d):
    return d['date'].dt.to_period('M').astype(str).to_numpy()


def with_dr(p: pd.DataFrame) -> pd.DataFrame:
    base = p[p.rule == 'E0'].set_index(KEY)['net_r'].rename('r0')
    d = p.join(base, on=KEY)
    d['dr'] = d['net_r'] - d['r0']
    return d


def per_cell(d: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for (rule, stage, u), g in d.groupby(['rule', 'stage', 'universe'], sort=False):
        dr, t = clustered_mean(g.dr.to_numpy(), months(g))
        row = {'rule': rule, 'stage': stage, 'universe': u, 'n': len(g), 'R E0': g.r0.mean(), 'R rule': g.net_r.mean(),
               'dR': dr, 't': t, 'median dR': g.dr.median(), '% changed': 100 * (g.dr != 0).mean(),
               'hold': g.hold.mean(), 'R/session': g.net_r.sum() / g.hold.sum(), 'win %': 100 * (g.net_r > 0).mean(),
               '% >=3R': 100 * (g.net_r >= 3).mean()}
        for lbl, lo, hi in PERIODS:
            row[f'dR {lbl}'] = g[(g.date >= lo) & (g.date <= hi)].dr.mean()
        rows.append(row)
    return pd.DataFrame(rows)


def main(suffix: str, out: str) -> None:
    found = [u for u in UNIVERSES if os.path.exists(f'{out}/exits_{u}{suffix}.pkl')]
    p = pd.concat([pd.read_pickle(f'{out}/exits_{u}{suffix}.pkl') for u in found], ignore_index=True)
    q = pd.concat([pd.read_pickle(f'{out}/exits_{u}{suffix}_realistic.pkl') for u in found], ignore_index=True)
    d = with_dr(p)
    pd.set_option('display.width', 260)
    pd.set_option('display.max_columns', 40)
    pd.set_option('display.max_rows', 200)
    print('universes:', found)

    print('\n== 1. Per rule x stage x universe (net R; dR = rule - E0 on the same trades, month-clustered t)')
    print(per_cell(d).round(3).to_string(index=False))

    print('\n== 2. Verdicts (8 decisions, Holm at 10%)')
    v = paired_verdicts(d)
    cols = ['stage', 'rule'] + [f'dr_{u}' for u in UNIVERSES] + ['changed_mid', 'dr_pool', 't_pool', 'p', 'holm',
                                                                  'verdict', 'failed', 'chosen']
    print(v[[c for c in cols if c in v]].round(4).to_string(index=False))

    print('\n== 3. Cross-check: pooled design+mid dR clustered by ticker')
    pool = d[d.universe.isin(('design', 'mid')) & d.rule.isin(DECIDED)]
    for (stage, rule), g in pool.groupby(['stage', 'rule'], sort=False):
        m, t = clustered_mean(g.dr.to_numpy(), g.ticker.to_numpy())
        print(f'{stage:13s} {rule}: dR {m:+.4f} (t {t:.2f}) n={len(g)}')

    print('\n== 4. Realistic check: one trade per ticker at a time under each rule (report only)')
    real = q.groupby(['universe', 'stage', 'rule'], sort=False).agg(
        n=('net_r', 'size'), mean_R=('net_r', 'mean'), total_R=('net_r', 'sum'), hold=('hold', 'mean'))
    print(real.round(3).to_string())

    print('\n== 5. Diagnostics: wedge_drop and ema10 vs E0; exit reasons per rule')
    for rule in ('wedge_drop', 'ema10'):
        g = d[d.rule == rule]
        for (u, stage), h in g.groupby(['universe', 'stage'], sort=False):
            changed = int((h.exit != p[(p.rule == 'E0') & (p.universe == u) & (p.stage == stage)].exit.to_numpy()).sum())
            m, t = clustered_mean(h.dr.to_numpy(), months(h)) if len(h) > 1 else (np.nan, np.nan)
            print(f'{rule:10s} {u:8s} {stage:13s} exit day changed {changed:5d}/{len(h):5d}  dR {m:+.4f} (t {t:.2f})')
    reasons = p.groupby(['stage', 'rule']).reason.value_counts(normalize=True).unstack().fillna(0)
    print((100 * reasons).round(1).to_string())


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--suffix', default='')
    ap.add_argument('--out', default=os.path.expanduser('~/miner-data/research/kell_exits'))
    a = ap.parse_args()
    main(a.suffix, a.out)
