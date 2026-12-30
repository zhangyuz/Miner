"""Summarise val_*.pkl: lift vs same-date matched controls, net of liquidity costs, month-clustered SE."""
import numpy as np
import pandas as pd

PERIODS = (('2000-12', '2000-01-01', '2012-12-31'), ('2013-19', '2013-01-01', '2019-12-31'),
           ('2020-26', '2020-01-01', '2026-12-31'))


def clustered(g):
    if len(g) < 2:
        return np.nan, np.nan
    e = g.lift - g.lift.mean()
    sums = e.groupby(g.date.dt.to_period('M')).sum()
    se = np.sqrt((sums ** 2).sum()) / len(g)
    return g.lift.mean(), g.lift.mean() / se if se > 0 else np.nan


rows = []
for u in ('design', 'explored', 'fresh'):
    df = pd.read_pickle(f'val_{u}.pkl')
    groups = {'wedge_pop': df.stage == 'wedge_pop', 'ema_crossback': df.stage == 'ema_crossback',
              'pop ▲ RS-line high': (df.stage == 'wedge_pop') & df.rs_high,
              'pop not ▲': (df.stage == 'wedge_pop') & ~df.rs_high,
              'pop converging wedge': (df.stage == 'wedge_pop') & df.conv_wedge,
              'pop not converging': (df.stage == 'wedge_pop') & ~df.conv_wedge,
              'wedge_pop liquid (>= $20M)': (df.stage == 'wedge_pop') & (df.dv >= 20e6),
              'ema_crossback liquid (>= $20M)': (df.stage == 'ema_crossback') & (df.dv >= 20e6)}
    for name, m in groups.items():
        g = df[m]
        lift, t = clustered(g)
        rec = {'universe': u, 'group': name, 'n': len(g), 'net %': 100 * g.net.mean(), 'ctrl %': 100 * g.ctrl_net.mean(),
               'lift %': 100 * lift, 't': t}
        for lbl, lo, hi in PERIODS:
            gg = g[(g.date >= lo) & (g.date <= hi)]
            rec[f'{lbl} lift'] = 100 * gg.lift.mean() if len(gg) else np.nan
            rec[f'{lbl} n'] = len(gg)
        rows.append(rec)
pd.set_option('display.width', 250)
pd.set_option('display.max_columns', 30)
print(pd.DataFrame(rows).round(2).to_string(index=False))
