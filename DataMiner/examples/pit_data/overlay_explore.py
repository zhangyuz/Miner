"""Overlay explore run, v2 (overlay v2 spec: Changes 1-5; overlay spec rev 3: Data and periods / Explore gate).

Mongo bars read with an exclusive upper bound of 2018-05-01 and no loader-wide history screen; today's spx roster
(survivorship-biased, stated); decisions from the first month-end on or after 2000-01-03; every position closed at
the 2018-04-30 close. No $5 floor (Mongo has no traded prices: a protocol change from rev 3, stated). Writes
explore_report_v2.txt and the write-once overlay_gate_v2.json to ~/miner-data/research/kell_overlay_v2/.

Run from examples/pit_data with PYTHONPATH=../..:../kell_validation
"""
import os
import subprocess
import sys
from datetime import date

import pandas as pd

from dataminer.pit._overlay import gate, month_ends
from dataminer.pit._select import write_picks
from overlay_common import build_inputs, report, run_all

OUT = os.path.expanduser('~/miner-data/research/kell_overlay_v2')
START, END = pd.Timestamp('2000-01-03'), pd.Timestamp('2018-05-01')


def main(dry: bool):
    from validate import frames, latest
    roster = latest('spx')
    fr = {t: f for t, f in frames(roster, end=END, min_bars=0).items() if len(f)}
    spx = frames({'^SPX'}, end=END, min_bars=0)['^SPX']['close']
    spx = spx[spx.index >= pd.Timestamp('1998-01-01')]
    assert max(f.index[-1] for f in fr.values()) < END and spx.index[-1] < END
    days = spx.index
    t0 = min(t for t in month_ends(days) if days[t] >= START)
    os.makedirs(OUT, exist_ok=True)
    head = [f'roster: today\'s spx ({len(roster)} names, {len(fr)} with bars before {END.date()}); '
            'survivorship-biased (stated)',
            f'first decision {days[t0].date()}; returns {days[t0 + 1].date()} .. {days[-1].date()}; '
            'Mongo bars split+dividend adjusted; no $5 floor (protocol change, overlay v2 spec Change 4)']
    if dry:
        print('\n'.join(head))
        return
    inp = build_inputs(fr, spx, floor='none')
    table, years, _ = report(run_all(inp, t0), inp, t0)
    text = '\n'.join(head + ['', table.round(4).to_string(), '', '== calendar-year returns',
                             years.round(3).to_string()])
    with open(f'{OUT}/explore_report_v2.txt', 'w') as fh:
        fh.write(text + '\n')
    print(text)
    sharpes = {k: float(table.loc[k, 'sharpe']) for k in ('B0', 'A', 'B', 'C', 'K')}
    g = gate(sharpes)
    commit = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
    write_picks(f'{OUT}/overlay_gate_v2.json', {'commit': commit, 'frozen': date.today().isoformat(),
                                                'explore_sharpe': sharpes, 'to_confirm': g})
    print('\ngate:', g)


if __name__ == '__main__':
    pd.set_option('display.width', 250)
    main('--dry' in sys.argv)
