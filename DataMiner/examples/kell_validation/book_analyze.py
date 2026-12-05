"""Decisions for the book-rules test (adoption rules fixed in docs/superpowers/specs/2026-12-05-kell-book-rules-design.md).

A change is adopted only if the group it keeps beats the group it replaces in R lift in `design`
and `mid`, the sign holds in `explored` or `fresh`, the kept group's `mid` lift is > 0, and the
pooled design+mid one-sided p survives Holm over the 7 decisions at 10%. Fewer than 30 kept `mid`
signals: too few to judge. Usage: python book_analyze.py [--suffix _limit40] [--out DIR]
"""
import argparse
import os

import numpy as np
import pandas as pd
from scipy import stats

from dataminer.swing._kell_research import clustered_diff, clustered_mean, dose_response, fe_two_way, holm

UNIVERSES = ('design', 'mid', 'explored', 'fresh')
PERIODS = (('00-12', '2000-01-01', '2012-12-31'), ('13-19', '2013-01-01', '2019-12-31'),
           ('20-26', '2020-01-01', '2026-12-31'))
MIN_MID = 30
ALPHA = 0.10


def month(df):
    return df['date'].dt.to_period('M').astype(str).to_numpy()


def of(df, name):
    return df[df.definition == name]


def decisions(d: pd.DataFrame) -> dict:
    """name -> (kept rows, compared rows, kind). kind 'diff' compares means; 'level' tests kept > 0."""
    pb, cb = of(d, 'pop_book'), of(d, 'cb_old')
    both = pd.concat([pb, cb])
    nf = of(d, 'all_nofilter')
    return {
        '1 bottoming pops': (pb[~pb.pop_uptrend.astype(bool)], pb[pb.pop_uptrend.astype(bool)], 'level'),
        '2 EMA convergence': (pb[pb.ema_tight.astype(bool)], pb[~pb.ema_tight.astype(bool)], 'diff'),
        '3 crossback after reclaim': (of(d, 'cb_book'), cb, 'diff'),
        '4 early (<2 extensions)': (both[both.extensions < 2], both[both.extensions >= 2], 'diff'),
        '5a liquid (>=$10, >=1M sh)': (both[both.liquid_book.astype(bool)], both[~both.liquid_book.astype(bool)], 'diff'),
        '5b QQQ>EMA20 vs SPX>SMA200': (nf[nf.qqq_ok.astype(bool)], nf[nf.spx_ok.astype(bool)], 'diff'),
        '6 median pop volume': (of(d, 'pop_median'), pb, 'diff'),
    }


def effect(kept, other, kind):
    """(effect, t): kept mean lift for 'level', kept minus other for 'diff' (month-clustered)."""
    if kind == 'level':
        return clustered_mean(kept.lift_r.to_numpy(), month(kept)) if len(kept) else (np.nan, np.nan)
    rows = pd.concat([kept, other])
    flag = np.r_[np.ones(len(kept), bool), np.zeros(len(other), bool)]
    return clustered_diff(rows.lift_r.to_numpy(), flag, month(rows)) if len(rows) else (np.nan, np.nan)


def period_lifts(g):
    return {lbl: g[(g.date >= lo) & (g.date <= hi)].lift_r.mean() for lbl, lo, hi in PERIODS}


def main(suffix: str, out: str) -> None:
    data = {u: pd.read_pickle(f'{out}/book_{u}{suffix}.pkl') for u in UNIVERSES
            if os.path.exists(f'{out}/book_{u}{suffix}.pkl')}
    fe = {u: pd.read_pickle(f'{out}/book_{u}{suffix}_fe.pkl') for u in data}
    per = {u: decisions(d) for u, d in data.items()}
    names = list(next(iter(per.values())))
    rows, pvals, verdict_inputs = [], {}, {}
    for name in names:
        info = {}
        for u in data:
            kept, other, kind = per[u][name]
            eff, t = effect(kept, other, kind)
            info[u] = (eff, kept.lift_r.mean() if len(kept) else np.nan, len(kept))
            rows.append({'decision': name, 'universe': u, 'n kept': len(kept), 'n other': len(other),
                         'kept R': kept.lift_r.mean(), 'other R': other.lift_r.mean(), 'kept %': 100 * kept.lift.mean(),
                         'effect R': eff, 't': t, **{f'kept {k}': v for k, v in period_lifts(kept).items()}})
        kept_p = [per[u][name][0] for u in ('design', 'mid') if u in data]
        other_p = [per[u][name][1] for u in ('design', 'mid') if u in data]
        kind = per[next(iter(per))][name][2]
        _, t_pool = effect(pd.concat(kept_p), pd.concat(other_p), kind)
        pvals[name] = float(stats.norm.sf(t_pool)) if np.isfinite(t_pool) else 1.0
        verdict_inputs[name] = (info, kind, t_pool)
    holm_ok = holm(pvals, ALPHA)
    pd.set_option('display.width', 250)
    pd.set_option('display.max_columns', 30)
    print('== Decisions by universe (lift in R vs matched controls; effect = kept-other, or kept for 1)')
    print(pd.DataFrame(rows).round(3).to_string(index=False))
    print('\n== Verdicts')
    for name in names:
        info, kind, t_pool = verdict_inputs[name]
        d_eff, d_kept, _ = info.get('design', (np.nan,) * 3)
        m_eff, m_kept, m_n = info.get('mid', (np.nan, np.nan, 0))
        checks = {'design>0': d_eff > 0, 'mid>0': m_eff > 0,
                  'explored|fresh>0': any(info[u][0] > 0 for u in ('explored', 'fresh') if u in info),
                  'mid kept>0': m_kept > 0, f'Holm@{ALPHA:.0%}': holm_ok[name]}
        if name.startswith('1 '):
            up = {u: per[u][name][1].lift_r.mean() for u in ('design', 'mid') if u in per}
            checks['uptrend pops > 0'] = all(up[u] > 0 for u in up)
            checks['>= half uptrend pops'] = all(info[u][1] >= 0.5 * up[u] for u in up)
        if m_n < MIN_MID:
            verdict = f'too few to judge (mid n={m_n})'
        else:
            verdict = 'ADOPT' if all(checks.values()) else 'reject'
        failed = [k for k, v in checks.items() if not v]
        print(f'{name:32s} pooled t={t_pool:5.2f} p={pvals[name]:.4f}  {verdict:12s} failed: {failed}')

    print('\n== Per stage for decisions 4 and 5a (report only; not in the Holm family): kept - other, R (t)')
    for name in ('4 early (<2 extensions)', '5a liquid (>=$10, >=1M sh)'):
        for stage in ('wedge_pop', 'ema_crossback'):
            cells = []
            for u in data:
                kept, other, kind = per[u][name]
                eff, t = effect(kept[kept.stage == stage], other[other.stage == stage], kind)
                cells.append(f'{u} {eff:+.3f} ({t:.1f}) n={int((kept.stage == stage).sum())}/{int((other.stage == stage).sum())}')
            print(f'{name:28s} {stage:13s} ' + ' | '.join(cells))

    print('\n== Overlap (decisions 3 and 6): mean lift R and n by bar membership')
    for u, d in data.items():
        for a, b in (('cb_book', 'cb_old'), ('pop_median', 'pop_book')):
            A, B = of(d, a).set_index(['ticker', 'date']), of(d, b).set_index(['ticker', 'date'])
            shared = A.index.intersection(B.index)
            only_a, only_b = A.index.difference(B.index), B.index.difference(A.index)
            print(f'{u:8s} {a} vs {b}: shared n={len(shared)} R={A.loc[shared].lift_r.mean():.3f} | '
                  f'only {a} n={len(only_a)} R={A.loc[only_a].lift_r.mean():.3f} | '
                  f'only {b} n={len(only_b)} R={B.loc[only_b].lift_r.mean():.3f}')
        nf = of(d, 'all_nofilter')
        q, s = nf.qqq_ok.astype(bool), nf.spx_ok.astype(bool)
        print(f'{u:8s} QQQ vs SPX filter: both n={int((q & s).sum())} R={nf[q & s].lift_r.mean():.3f} | '
              f'QQQ only n={int((q & ~s).sum())} R={nf[q & ~s].lift_r.mean():.3f} | '
              f'SPX only n={int((~q & s).sum())} R={nf[~q & s].lift_r.mean():.3f}')

    print('\n== Fixed-effects cross-check: net R ~ signal + rs + stop_atr + atr_pct | date FE, clustered date x ticker')
    for u, f in fe.items():
        out_row = []
        for name, g in f.groupby('definition', sort=False):
            g = g.dropna(subset=['y', 'rs', 'stop_atr', 'atr_pct'])
            X = g[['signal', 'rs', 'stop_atr', 'atr_pct']].to_numpy(float)
            coef, se = fe_two_way(g.y.to_numpy(), X, g.date.to_numpy(), g.date.to_numpy(), g.ticker.to_numpy())
            out_row.append(f'{name} {coef[0]:+.3f} (t {coef[0] / se[0]:.1f})')
        print(f'{u:8s} ' + ' | '.join(out_row))

    print('\n== Dose-response (quintile mean lift R; Spearman rho, p over rows) — diagnostic only')
    for u in ('design', 'mid'):
        if u not in data:
            continue
        for defn, measures in (('pop_book', ('ema_gap_pct', 'extensions', 'rvol', 'rs', 'dist200_atr')),
                               ('cb_old', ('extensions', 'rs', 'dist200_atr'))):
            g = of(data[u], defn)
            for m in measures:
                table, rho, p = dose_response(g[m].to_numpy(float), g.lift_r.to_numpy())
                q = ' '.join(f'{v:+.2f}' for v in table['lift'])
                print(f'{u:6s} {defn:8s} {m:12s} rho={rho:+.3f} p={p:.3f}  quintiles: {q}')


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--suffix', default='')
    ap.add_argument('--out', default=os.path.expanduser('~/miner-data/research/kell_book'))
    a = ap.parse_args()
    main(a.suffix, a.out)
