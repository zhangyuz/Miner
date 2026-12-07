"""Overlay explore run (overlay spec rev 3: Data and periods / Explore gate).

Mongo bars (read-only) truncated before 2018-05-01; today's spx roster (survivorship-biased, stated); decisions from
2000-01-03; every position closed at the 2018-04-30 close. --fixed: no $5 floor (Mongo has no traded prices;
its split-adjusted history put NVDA/AAPL/AMZN under $5 for years), report to explore_report_fix.txt, write-once gate overlay_gate_fix.json. Writes explore_report.txt and the write-once
overlay_gate.json to ~/miner-data/research/kell_overlay/.

Run from examples/pit_data with PYTHONPATH=../..:../kell_validation
"""
import os
import subprocess
import sys
from datetime import date

import pandas as pd

from dataminer.pit._overlay import gate
from dataminer.pit._select import write_picks
from overlay_common import build_inputs, report, run_all

OUT = os.path.expanduser('~/miner-data/research/kell_overlay')
START, END = pd.Timestamp('2000-01-03'), pd.Timestamp('2018-05-01')


def main(dry: bool, fixed: bool = False):
    from validate import frames, latest
    roster = latest('spx')
    fr = {t: f[f.index < END] for t, f in frames(roster).items()}
    fr = {t: f for t, f in fr.items() if len(f)}
    spx = frames({'^SPX'})['^SPX']['close']
    spx = spx[(spx.index >= pd.Timestamp('1998-01-01')) & (spx.index < END)]
    inp = build_inputs(fr, spx, fixed=fixed)
    t0 = int(spx.index.searchsorted(START))
    res = run_all(inp, t0)
    table, years, _ = report(res, inp, t0)
    last = max(r.equity.index[-1] for r, _ in res.values())
    assert last < END, last
    lines = [f'roster: today\'s spx ({len(roster)} names, {len(fr)} with bars); survivorship-biased (stated)',
             f'window {spx.index[t0].date()} .. {last.date()}; Mongo bars split+dividend adjusted (total-return basis)',
             '', table.round(4).to_string(), '', '== calendar-year returns', years.round(3).to_string()]
    text = '\n'.join(lines)
    os.makedirs(OUT, exist_ok=True)
    suffix = '_fix' if fixed else ('_dry' if dry else '')
    with open(f'{OUT}/explore_report{suffix}.txt', 'w') as fh:
        fh.write(text + '\n')
    print(text)
    sharpes = {k: float(table.loc[k, 'sharpe']) for k in ('B0', 'A', 'B', 'C', 'K')}
    g = gate(sharpes)
    if dry:
        print('\ndry run: gate (not written):', g)
        return
    commit = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
    write_picks(f'{OUT}/overlay_gate{"_fix" if fixed else ""}.json', {'commit': commit, 'frozen': date.today().isoformat(),
                                             'explore_sharpe': sharpes, 'to_confirm': g})
    print('\ngate:', g)


if __name__ == '__main__':
    pd.set_option('display.width', 250)
    main('--dry' in sys.argv, '--fixed' in sys.argv)
