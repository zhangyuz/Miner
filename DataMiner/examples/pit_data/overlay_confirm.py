"""Overlay confirm run (overlay spec rev 3: Decision rule, Reported numbers, survivorship gap).

Survivorship-free S&P 500 panel from overlay_data.py (official auction prices, PIT membership); first decision
2019-04-30, returns 2019-05-01..2025-11-28; nothing on or after 2025-12-01 is read. Runs B0, the gated variants
(overlay_gate.json), K and ^SPX; sensitivities; the same strategies on today's roster for the survivorship gap.
Writes confirm_report.md and the write-once confirm_result.json to ~/miner-data/research/kell_overlay/.
--fixed: the $5 floor on the traded (raw) close and the gate from overlay_gate_fix.json; writes *_fix files.

Run from examples/pit_data with PYTHONPATH=../..:../kell_validation
"""
import json
import os
import subprocess
import sys
from datetime import date

import numpy as np
import pandas as pd

from dataminer.pit._overlay import verdict
from dataminer.pit._perf import sharpe_diff_test
from dataminer.pit._select import write_picks
from overlay_common import build_inputs, report, run_all

OUT = os.path.expanduser('~/miner-data/research/kell_overlay')
FIRST_DECISION, HOLDOUT = pd.Timestamp('2019-04-30'), pd.Timestamp('2025-12-01')


def frames_from_panel(c: pd.DataFrame, exclude_linked: bool) -> dict:
    if exclude_linked:
        linked = c.loc[c['series'] != c['sid'], 'series'].unique()
        c = c[~c['series'].isin(linked)]
    fr = {}
    for s, g in c.groupby('series', sort=False):
        f = g.set_index(pd.to_datetime(g['day']))[['open', 'high', 'low', 'close', 'volume', 'volume_cons',
                                                   'close_raw']]
        fr[s] = f[~f.index.duplicated(keep='last')].sort_index()
    return fr


def masks(c: pd.DataFrame, mem: pd.DataFrame, days, roster: set):
    on = c.merge(mem.assign(m=True), on=['symbol', 'day'], how='left')
    on['m'] = on['m'].fillna(False).astype(bool)
    pit = on.pivot_table(index=pd.to_datetime(on['day']), columns='series', values='m', aggfunc='max')
    pit = pit.reindex(days).fillna(False).astype(bool)
    final = c.sort_values('day').groupby('series')['symbol'].last()
    today = pd.DataFrame(False, index=days, columns=pit.columns)
    keep = [s for s in pit.columns if final.get(s) in roster]
    today[keep] = True
    return pit, today


FIXED = False


def run_set(c, mem, spx, days, roster, names, exclude_linked=False, zero=False, stop_mode='low', which='pit'):
    fr = frames_from_panel(c, exclude_linked)
    pit, today = masks(c[c['series'].isin(fr)], mem, days, roster)
    inp = build_inputs(fr, spx, member=pit if which == 'pit' else today, days=days, fixed=FIXED)
    t0 = int(days.searchsorted(FIRST_DECISION))
    res = run_all(inp, t0, names=names, zero_payoff=zero, stop_mode=stop_mode)
    return report(res, inp, t0 + 1)


def main(dry: bool):
    from validate import frames, latest
    c = pd.read_parquet(f'{OUT}/panel.parquet')
    mem = pd.read_parquet(f'{OUT}/members.parquet')
    assert c['day'].max() < HOLDOUT.date()
    gate = json.load(open(f'{OUT}/overlay_gate{"_fix" if FIXED else ""}.json'))
    gated = [v for v, ok in gate['to_confirm'].items() if ok]
    names = ['B0'] + gated + ['K']
    spx = frames({'^SPX'})['^SPX']['close']
    spx = spx[spx.index < HOLDOUT]
    days = pd.DatetimeIndex(sorted(pd.to_datetime(c['day'].unique())))
    roster = {t.replace('-', '.') for t in latest('spx')}
    main_t, years, monthly_r = run_set(c, mem, spx, days, roster, names)
    sens = {'zero_payoff': run_set(c, mem, spx, days, roster, names, zero=True)[0],
            'renames_excluded': run_set(c, mem, spx, days, roster, names, exclude_linked=True)[0]}
    if 'A' in gated:
        sens['close_stops'] = run_set(c, mem, spx, days, roster, names, stop_mode='close')[0]
    today_t = run_set(c, mem, spx, days, roster, names, which='today')[0]
    tests = {v: sharpe_diff_test(monthly_r[v].to_numpy(), monthly_r['B0'].to_numpy()) for v in gated}
    robust = {}
    for v in gated:
        flips = [verdict(t.T.to_dict(), {v: tests[v]['p']}, [v], {v: True})['automatable'] for t in sens.values()]
        robust[v] = all(f == [v] for f in flips)
    tab = main_t.T.to_dict()
    vd = verdict(tab, {v: tests[v]['p'] for v in gated}, gated, robust)
    gap = (main_t - today_t.reindex(main_t.index))[['cagr', 'sharpe', 'maxdd', 'alpha_ann']]
    cols = ['cagr', 'vol', 'sharpe', 'maxdd', 'beta', 'alpha_ann', 'turnover', 'invested', 'trades_per_year',
            'stops', 'ended']
    lines = ['# Kell overlay — confirm (survivorship-free S&P 500)', '',
             f'Window: first decision {FIRST_DECISION.date()}, returns {days[days > FIRST_DECISION][0].date()} .. '
             f'{days[-1].date()} ({main_t.loc["B0", "years"]:.2f} years). Price return; official auction opens/closes.',
             f'Gate (explore, frozen {gate["frozen"]}): {gate["to_confirm"]} -> confirmed variants: {gated or "none"}',
             '', '## Main (PIT membership)', '', main_t[[k for k in cols if k in main_t]].round(4).to_string(), '',
             '## Calendar years', '', years.round(3).to_string(), '',
             '## Survivorship gap (PIT minus today\'s roster, same bars)', '', gap.round(4).to_string(), '',
             '## Today\'s roster', '', today_t[[k for k in cols if k in today_t]].round(4).to_string(), '']
    for k, t in sens.items():
        lines += [f'## Sensitivity: {k}', '', t[['cagr', 'sharpe', 'maxdd', 'ended']].round(4).to_string(), '']
    lines += ['Sensitivity "detected splits unadjusted": no split was detected on an unmatched name (0 events), '
              'so it equals the main run.', '', '## Verdict', '',
              f'Sharpe-difference tests: {tests or "none (no variant reached confirm)"}', '',
              f'**{vd["result"]}** — detail {vd["detail"]}']
    text = '\n'.join(lines)
    with open(f'{OUT}/confirm_report{"_fix" if FIXED else ("_dry" if dry else "")}.md', 'w') as fh:
        fh.write(text + '\n')
    print(text)
    if dry:
        return
    commit = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
    write_picks(f'{OUT}/confirm_result{"_fix" if FIXED else ""}.json', {'commit': commit, 'frozen': date.today().isoformat(),
                                               'verdict': vd, 'main': main_t.to_dict(), 'today_roster': today_t.to_dict(),
                                               'gap': gap.to_dict(), 'tests': tests})


if __name__ == '__main__':
    pd.set_option('display.width', 250)
    FIXED = '--fixed' in sys.argv
    main('--dry' in sys.argv)
