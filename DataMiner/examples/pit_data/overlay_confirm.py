"""Overlay confirm run, v2 (overlay v2 spec; overlay spec rev 3: Decision rule, Reported numbers).

Survivorship-free S&P 500 panel v2 (~/miner-data/research/kell_panel_v2: official auction prices, PIT membership,
XNYS sessions; loaded and checked by edge_run.load). First decision = first month-end with a 12-1 score
(2019-05-31); returns to 2025-11-28; nothing on or after 2025-12-01 is read. Runs B0, the gated variants
(overlay_gate_v2.json), K and ^SPX; scenarios zero payoff, linked renames excluded and close-only stops (when A is
gated), each judged on its own re-bootstrapped returns; the same strategies on today's roster (2026-12-03, one series
per ticker) for the survivorship gap. --dry prints counts only. Writes confirm_report_v2.md and the write-once
confirm_result_v2.json to ~/miner-data/research/kell_overlay_v2/.

Run from examples/pit_data with PYTHONPATH=../..:../kell_validation
"""
import json
import os
import subprocess
import sys
from datetime import date

import pandas as pd

from dataminer.pit._overlay import decide_all
from dataminer.pit._select import write_picks
from edge_run import PANEL, ended_kind, load, pit_mask, roster_map
from overlay_common import build_inputs, first_decision, report, run_all

OUT = os.path.expanduser('~/miner-data/research/kell_overlay_v2')
COLS = ['open', 'high', 'low', 'close', 'volume', 'dv_cons', 'close_raw', 'official_open', 'symbol']


def frames_of(c: pd.DataFrame) -> dict:
    fr = {}
    for s, g in c.groupby('series', sort=False):
        f = g.set_index(pd.to_datetime(g['day']))[COLS]
        fr[s] = f[~f.index.duplicated(keep='last')].sort_index()
    return fr


def run_set(fr, member, spx, days, t0, names, kinds, zero=False, stop_mode='low'):
    inp = build_inputs({s: f.drop(columns='symbol') for s, f in fr.items()}, spx, member=member, days=days)
    return report(run_all(inp, t0, names=names, zero_payoff=zero, stop_mode=stop_mode), inp, t0, kinds)


def main(dry: bool):
    c, mem, roster, spx, days = load()
    detected = pd.read_csv(f'{PANEL}/detected_splits.csv')
    assert len(detected) == 0, 'detected splits on unmatched identities: run the "left as real moves" scenario'
    fr = frames_of(c)
    kinds = ended_kind(c, fr)
    pit = pit_mask(c, mem, days)
    mapped, unmapped = roster_map(fr, roster['tickers'])
    today = pd.DataFrame(False, index=days, columns=sorted(fr))
    today[sorted(set(mapped.values()))] = True
    linked = set(c.loc[c['series'] != c['sid'], 'series'])
    t0 = first_decision(days)
    gate = json.load(open(f'{OUT}/overlay_gate_v2.json'))
    gated = [v for v, ok in gate['to_confirm'].items() if ok]
    names = ['B0'] + gated + ['K']
    head = [f'Window: first decision {days[t0].date()}, returns {days[t0 + 1].date()} .. {days[-1].date()}. '
            'Price return; official auction opens/closes; panel v2.',
            f'Gate (explore v2, frozen {gate["frozen"]}): {gate["to_confirm"]} -> confirm: {gated or "none"}',
            f'Series {len(fr)} (linked renames {len(linked)}; ended: terminated '
            f'{sum(k == "terminated" for k in kinds.values())}, truncated {sum(k == "truncated" for k in kinds.values())}); '
            f'PIT member-days {int(pit.to_numpy().sum())}; roster {roster["as_of_date"]}: {len(mapped)} mapped, '
            f'unmapped {unmapped}',
            'Scenario "detected splits left as real moves" = main: 0 detected splits on unmatched identities.']
    if dry:
        print('\n'.join(head))
        return
    assert not os.path.exists(f'{OUT}/confirm_result_v2.json'), 'confirm v2 already ran'
    main_t, years, mon = run_set(fr, pit, spx, days, t0, names, kinds)
    scen = {'zero_payoff': run_set(fr, pit, spx, days, t0, names, kinds, zero=True),
            'renames_excluded': run_set({s: f for s, f in fr.items() if s not in linked},
                                        pit[[s for s in pit.columns if s not in linked]], spx, days, t0, names, kinds)}
    if 'A' in gated:
        scen['close_stops'] = run_set(fr, pit, spx, days, t0, names, kinds, stop_mode='close')
    today_t = run_set(fr, today, spx, days, t0, names, kinds)[0]
    dec = decide_all({'main': mon, **{k: v[2] for k, v in scen.items()}},
                     {'main': main_t.T.to_dict(), **{k: v[0].T.to_dict() for k, v in scen.items()}}, gated)
    gap = main_t - today_t.reindex(main_t.index)
    cols = ['cagr', 'vol', 'sharpe', 'maxdd', 'beta', 'alpha_ann', 'turnover', 'cost_drag', 'invested',
            'time_in_cash', 'min_cash', 'trades_per_year', 'fill_rate', 'stops', 'ended', 'ended_terminated',
            'ended_truncated', 'fills', 'proxy_open_fills', 'conservative_cost_fills']
    pick = lambda t: t[[k for k in cols if k in t]]
    lines = ['# Kell overlay — confirm v2 (survivorship-free S&P 500, panel v2, fixed engine)', '', *head, '',
             '## Main (PIT membership)', '', pick(main_t).round(4).to_string(), '',
             '## Calendar years', '', years.round(3).to_string(), '',
             '## Survivorship gap (PIT minus today\'s roster, same bars)', '',
             gap[[k for k in cols if k in gap]].round(4).to_string(), '',
             '## Today\'s roster', '', pick(today_t).round(4).to_string(), '']
    for k, (t, _, _) in scen.items():
        lines += [f'## Scenario: {k}', '', t[['cagr', 'sharpe', 'maxdd', 'ended']].round(4).to_string(), '',
                  f'verdict in this scenario: {dec["scenarios"][k]["result"]}', '']
    share = (main_t['proxy_open_fills'] / main_t['fills'].where(main_t['fills'] > 0)).fillna(0)
    proxy = sorted(share[share > 0.01].index)
    lines += [f'Proxy fills (> 1% of fills from proxy opens): {proxy or "none"}', '']
    lines += ['## Verdict', '', f'Sharpe-difference tests (main): {dec["tests"]["main"] or "none"}', '',
              f'**{dec["verdict"]["result"]}** — detail {dec["verdict"]["detail"]}']
    text = '\n'.join(lines)
    with open(f'{OUT}/confirm_report_v2.md', 'w') as fh:
        fh.write(text + '\n')
    print(text)
    commit = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
    write_picks(f'{OUT}/confirm_result_v2.json', {
        'commit': commit, 'frozen': date.today().isoformat(), 'verdict': dec['verdict'],
        'scenarios': dec['scenarios'], 'tests': dec['tests'], 'main': main_t.to_dict(),
        'today_roster': today_t.to_dict(), 'gap': gap.to_dict()})


if __name__ == '__main__':
    pd.set_option('display.width', 250)
    main('--dry' in sys.argv)
