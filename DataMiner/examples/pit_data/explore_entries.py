"""Stage 1 of the Kell entry research (docs/superpowers/specs/2026-12-06-kell-entry-research-design.md).

run <universe>: design | explored | mid. Read-only Mongo bars truncated to dates < 2018-05-01; production signals
(market filter, RS rank, RS line) dated < 2018-03-01; trades taken one at a time per ticker on E0 exits; tradable
fill; frozen matched controls under E0 (decides) and sma50/120 (diagnostic). Writes explore_<universe>.pkl.
analyze: pooled cutoffs, quintile tables, date-block bootstrap, pick rule -> analysis_explore.txt and the write-once
entry_picks.json.

Run from examples/pit_data with PYTHONPATH=../..:../kell_validation
"""
import os
import subprocess
import sys
from datetime import date

import numpy as np
import pandas as pd

from dataminer.momentum import cost_per_side
from dataminer.pit._features import DIRECTION, FEATURES, entry_features, sector_breadth
from dataminer.pit._lift import match, trade
from dataminer.pit._select import (EXIT_END, SIGNAL_END, block_bootstrap, cutoffs, explore_window, favourable, pick,
                                   quintile, write_picks)
from dataminer.swing import kell_frame, relative_strength_rank
from dataminer.swing._kell import market_uptrend, one_at_a_time

OUT = os.path.expanduser('~/miner-data/research/kell_entry')
UNIVERSES = ('design', 'explored', 'mid')
E0, DIAG = ('ema20', 30), ('sma50', 120)
MIN_BARS = 252


def sectors(tickers) -> dict:
    from validate import db
    return {d['ticker']: d.get('sector') for d in db['ticker'].find({'ticker': {'$in': sorted(tickers)}},
                                                                     {'_id': 0, 'ticker': 1, 'sector': 1})}


def run(which: str) -> None:
    from validate import START, frames, universe
    cut = pd.Timestamp(EXIT_END)
    fr = {t: f[f.index < cut] for t, f in frames(sorted(universe(which))).items()}
    fr = {t: f for t, f in fr.items() if len(f) > MIN_BARS}
    spx = frames({'^SPX'})['^SPX']['close']
    spx = spx[spx.index < cut]
    market = market_uptrend(spx)
    closes = pd.DataFrame({t: f.close for t, f in fr.items()}).sort_index()
    ranks = relative_strength_rank(closes)
    breadth = sector_breadth(closes, sectors(fr))
    sect = sectors(fr)
    arrays, sigs, pool = {}, [], {}
    counts = {'signals': 0, 'taken': 0, 'outside_window': 0}
    for t, raw in fr.items():
        f = kell_frame(raw, market_ok=market, rs_rank=ranks[t], market_close=spx)
        a = {k: f[k].to_numpy(float) for k in ('open', 'low', 'close', 'ema20', 'sma50', 'atr', 'rs')}
        a['dv'] = (raw.close * raw.volume).rolling(50).mean().to_numpy()
        arrays[t] = a
        idx = f.index
        pop = f['wedge_pop'].to_numpy(bool)
        sig = (pop | f['ema_crossback'].to_numpy(bool)) & (idx >= START) & (idx < pd.Timestamp(SIGNAL_END))
        up = (((f.close > f.sma200) & (f.sma50 > f.sma200)).to_numpy() & (np.arange(len(f)) >= MIN_BARS) & ~sig
              & ~np.isnan(a['rs']) & (idx >= START) & (idx < pd.Timestamp(SIGNAL_END)))
        for i in np.flatnonzero(up):
            pool.setdefault(idx[i], []).append((t, int(i), float(a['rs'][i])))
        counts['signals'] += int(sig.sum())
        stop = f['stop'].to_numpy()
        res = {int(i): trade(a, int(i), stop[i], *E0) for i in np.flatnonzero(sig)}
        ex = np.full(len(f), -1)
        for i, r in res.items():
            if r is not None:
                ex[i] = r['exit_bar']
        feats = entry_features(raw)
        sb = breadth[sect[t]] if sect.get(t) in breadth else None
        for i in np.flatnonzero(one_at_a_time(sig, ex)):
            r = res[int(i)]
            if r is None:
                continue
            counts['taken'] += 1
            exit_date = idx[r['exit_bar']]
            if not explore_window(idx[i], exit_date):
                counts['outside_window'] += 1
                continue
            row = {'universe': which, 'ticker': t, 'i': int(i), 'date': idx[i],
                   'stage': 'wedge_pop' if pop[i] else 'ema_crossback', 'rs': float(a['rs'][i]),
                   'd_atr': float((a['close'][i] - stop[i]) / a['atr'][i]), 'exit_bar': r['exit_bar'],
                   'exit_date': exit_date, 'reason': r['reason'], 'net_r': r['net_r'],
                   'cost': cost_per_side(a['dv'][i])}
            row.update({k: float(feats[k].iloc[i]) for k in FEATURES[:-1]})
            row['F8'] = float(sb.get(idx[i], np.nan)) if sb is not None else np.nan
            d = trade(a, int(i), stop[i], *DIAG)
            row['net_r_sma50'] = d['net_r'] if d is not None and explore_window(idx[i], idx[d['exit_bar']]) else np.nan
            sigs.append(row)
    s = pd.DataFrame(sigs)
    m = match(s, pool, arrays, *E0)
    diag = s.dropna(subset=['net_r_sma50']).drop(columns='net_r').rename(columns={'net_r_sma50': 'net_r'})
    md = match(diag, pool, arrays, *DIAG)[['ticker', 'i', 'lift']].rename(columns={'lift': 'lift_sma50'})
    m = m.merge(md, on=['ticker', 'i'], how='left')
    counts.update({'no_control': len(s) - len(m), 'rows': len(m), 'tickers': len(fr),
                   'last_signal': str(m['date'].max().date()) if len(m) else None})
    counts.update({f'nan_{k}': int(m[k].isna().sum()) for k in FEATURES})
    os.makedirs(OUT, exist_ok=True)
    m.to_pickle(f'{OUT}/explore_{which}.pkl')
    print(which, counts)


def quintile_rows(d: pd.DataFrame, f: str, cuts: np.ndarray, label: str) -> list:
    q = quintile(d[f].to_numpy(), cuts)
    return [{'feature': f, 'universe': label, 'quintile': k, 'lift_mean': float(d['lift'][q == k].mean()),
             'n': int((q == k).sum())} for k in range(5)]


def analyze() -> None:
    d = pd.concat([pd.read_pickle(f'{OUT}/explore_{u}.pkl') for u in UNIVERSES], ignore_index=True)
    lines, rows, meta = [], [], {}
    lines.append(f'rows per universe: {d.groupby("universe").size().to_dict()}; last signal {d.date.max().date()}; '
                 f'last exit {d.exit_date.max().date()}')
    lines.append(f'all-signal lift (E0): mean {d.lift.mean():+.3f}; sma50/120 diagnostic {d.lift_sma50.mean():+.3f}')
    for f in FEATURES:
        cuts = cutoffs(d[f].to_numpy())
        for u in UNIVERSES:
            rows += quintile_rows(d[d.universe == u], f, cuts, u)
        q = quintile(d[f].to_numpy(), cuts)
        ok = q >= 0
        fav = favourable(q, DIRECTION[f])
        b = block_bootstrap(d['date'].to_numpy()[ok], d['lift'].to_numpy()[ok], fav[ok])
        rows.append({'feature': f, 'universe': 'pooled', 'quintile': -1, 'p': b['p'], 'status': b['status'],
                     'est': b['est'], 'redraw_share': b['redraw_share'], 'n': int(ok.sum())})
        per_stage = {}
        for st in ('wedge_pop', 'ema_crossback'):
            sel = ok & (d['stage'] == st).to_numpy()
            bs = block_bootstrap(d['date'].to_numpy()[sel], d['lift'].to_numpy()[sel], fav[sel], draws=2000)
            per_stage[st] = (bs['est'], bs['p'])
        dsel = ok & d['lift_sma50'].notna().to_numpy()
        bd = block_bootstrap(d['date'].to_numpy()[dsel], d['lift_sma50'].to_numpy()[dsel], fav[dsel], draws=2000)
        meta[f] = {'direction': DIRECTION[f], 'cutoffs': cuts.tolist(),
                   'favourable_quintiles': [3, 4] if DIRECTION[f] > 0 else [0, 1], 'est': b['est'], 'p': b['p'],
                   'status': b['status'], 'redraw_share': b['redraw_share'], 'n': int(ok.sum()),
                   'per_stage': per_stage, 'sma50_diag': (bd['est'], bd['p'])}
    t = pd.DataFrame(rows)
    decisions = pick(t)
    grid = t[t.universe != 'pooled'].pivot_table(index=['feature', 'universe'], columns='quintile', values='lift_mean')
    lines.append('\n== mean lift (R) by quintile (cutoffs pooled; Q0 lowest feature value)')
    lines.append(grid.round(3).to_string())
    lines.append('\n== n by quintile')
    lines.append(t[t.universe != 'pooled'].pivot_table(index=['feature', 'universe'], columns='quintile',
                                                       values='n').to_string())
    lines.append('\n== favourable-2 vs other-3, pooled (40-session date blocks, 10k draws)')
    for f in FEATURES:
        m = meta[f]
        ps = ', '.join(f'{k} {e:+.3f} (p {p:.3f})' for k, (e, p) in m['per_stage'].items())
        lines.append(f"{f} dir {m['direction']:+d} n {m['n']} diff {m['est']:+.3f} p {m['p']:.4f} {m['status']} "
                     f"redraw {m['redraw_share']:.4f} | per stage: {ps} | sma50/120 diag {m['sma50_diag'][0]:+.3f} "
                     f"(p {m['sma50_diag'][1]:.3f}) -> {'PICKED' if decisions[f]['picked'] else 'no'}: "
                     f"{decisions[f]['reason']}")
    text = '\n'.join(lines)
    with open(f'{OUT}/analysis_explore.txt', 'w') as fh:
        fh.write(text + '\n')
    print(text)
    commit = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
    picks = {f: {**meta[f], **decisions[f]} for f in FEATURES}
    write_picks(f'{OUT}/entry_picks.json', {'commit': commit, 'frozen': date.today().isoformat(),
                                             'signal_end': SIGNAL_END, 'exit_end': EXIT_END, 'features': picks})
    print('\npicked:', [f for f in FEATURES if decisions[f]['picked']])


if __name__ == '__main__':
    pd.set_option('display.width', 250)
    if sys.argv[1] == 'run':
        run(sys.argv[2])
    else:
        analyze()
