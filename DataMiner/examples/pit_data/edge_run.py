"""Kell signal edge on survivorship-free S&P 500 data (docs/superpowers/specs/2026-12-07-kell-pit-edge-design.md).

dry : signals and next-session entry eligibility only -> counts (never an exit, R or return) and the write-once
      manifest_<hash>.json pinning inputs, code and settings.
run : refuses unless the manifest for the current inputs exists; primary PIT replay, the two stresses, the roster arm;
      edge_report.md, trades_<arm>.pkl and the write-once edge_result.json in ~/miner-data/research/kell_edge/.

Run from examples/pit_data with PYTHONPATH=../..:../kell_validation
"""
import hashlib
import json
import os
import subprocess
import sys
from datetime import date

import numpy as np
import pandas as pd

from dataminer.pit._edge import diff_bootstrap, mean_bootstrap, member_rs_rank, verdict
from dataminer.pit._lift import entry_status, match, pit_exit, trade
from dataminer.pit._select import write_picks
from dataminer.swing import kell_frame
from dataminer.swing._kell import MIN_RISK_ATR, market_uptrend, one_at_a_time

PANEL = os.path.expanduser('~/miner-data/research/kell_panel_v2')
OUT = os.path.expanduser('~/miner-data/research/kell_edge')
HOLDOUT, LAST = pd.Timestamp('2025-12-01'), pd.Timestamp('2025-11-28')
START = pd.Timestamp('2018-05-01')
E0 = ('ema20', 30)
MIN_BARS, TAIL, K, BAND = 252, 32, 10, 0.10
BLOCKS = (40, 60, 90)
SPX_GAPS = ['2023-05-24', '2025-07-23']                          # XNYS sessions without a Mongo ^SPX bar
HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = os.path.join(HERE, '../../../docs/superpowers/specs/2026-12-07-kell-pit-edge-design.md')
ROSTER_AS_OF = '20261203'
CODE = [os.path.join(HERE, 'edge_run.py'), SPEC] + sorted(
    os.path.join(HERE, '../../dataminer', p) for p in ('pit/_edge.py', 'pit/_lift.py', 'pit/_select.py',
                                                       'swing/_kell.py', 'swing/_rules.py', 'swing/_kell_research.py',
                                                       'swing/_kell_loose.py', 'momentum/_costs.py')
    if os.path.exists(os.path.join(HERE, '../../dataminer', p)))
SETTINGS = {'exit': E0, 'min_bars': MIN_BARS, 'tail_sessions': TAIL, 'controls': K, 'rs_band': BAND,
            'blocks': BLOCKS, 'draws': 10_000, 'seed': 20261206, 'min_lift': 0.05, 'min_risk_atr': MIN_RISK_ATR}


# ---------------------------------------------------------------- inputs

def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def load():
    from validate import frames
    c = pd.read_parquet(f'{PANEL}/panel.parquet')
    mem = pd.read_parquet(f'{PANEL}/members.parquet')
    roster = json.load(open(f'{PANEL}/roster.json'))
    assert roster['as_of_date'] == ROSTER_AS_OF, roster['as_of_date']
    from validate import db
    spx = frames({'^SPX'}, end=HOLDOUT.date(), min_bars=0)['^SPX']['close']
    assert spx.index.max() == LAST, spx.index.max()
    cal = db['trade_calendar'].find({'exchange': 'XNYS', 'is_open': True, 'cal_date': {
        '$gte': START.strftime('%Y%m%d'), '$lt': HOLDOUT.strftime('%Y%m%d')}}, {'cal_date': 1})
    sessions = pd.DatetimeIndex(sorted(pd.to_datetime([d['cal_date'] for d in cal], format='%Y%m%d')))
    missing = sessions.difference(spx.index)
    assert [str(d.date()) for d in missing] == SPX_GAPS, f'^SPX lacks {list(missing)}'
    spx = spx.reindex(spx.index.union(sessions)).ffill()      # two missing ^SPX closes carried forward (stated)
    assert set(pd.to_datetime(mem['day'].unique())) == set(sessions), 'membership must cover every XNYS session'
    have = pd.to_datetime(c['day'].unique())
    assert set(have) == set(sessions), f'panel lacks sessions {sorted(set(sessions) - set(have))[:5]}'
    return c, mem, roster, spx, sessions


def manifest(c, mem, roster, spx, sessions) -> dict:
    files = {k: sha(open(f'{PANEL}/{k}', 'rb').read()) for k in
             ('panel.parquet', 'members.parquet', 'reuse_rulings_r2.json', 'roster.json')}
    code = {os.path.relpath(p, HERE): sha(open(p, 'rb').read()) for p in CODE}
    return {'files': files, 'code': code, 'settings': json.loads(json.dumps(SETTINGS)),
            'sessions': sha(','.join(d.strftime('%Y-%m-%d') for d in sessions).encode()),
            'spx': sha(spx.to_csv().encode()), 'roster_as_of': roster['as_of_date']}


def manifest_path(m: dict) -> str:
    return f'{OUT}/manifest_{sha(json.dumps(m, sort_keys=True).encode())[:12]}.json'


# ---------------------------------------------------------------- panel -> series

def series_frames(c: pd.DataFrame) -> dict:
    fr = {}
    for s, g in c.groupby('series', sort=False):
        f = g.set_index(pd.to_datetime(g['day']))[['open', 'high', 'low', 'close', 'volume', 'dv_cons', 'symbol',
                                                   'official_open', 'official_close']]
        fr[s] = f[~f.index.duplicated(keep='last')].sort_index()
    return fr


def ended_kind(c: pd.DataFrame, fr: dict) -> dict:
    """series -> None (reaches the panel end), 'terminated' (its last symbol never trades again) or 'truncated'."""
    last_day = c.groupby('symbol')['day'].max()
    out = {}
    for s, f in fr.items():
        end = f.index[-1]
        out[s] = None if end == LAST else (
            'terminated' if pd.Timestamp(last_day[f['symbol'].iloc[-1]]) <= end else 'truncated')
    return out


def roster_map(fr: dict, roster: list) -> tuple:
    """roster ticker -> the one series whose last symbol is the ticker and whose bars reach the panel end."""
    live = {}
    for s, f in fr.items():
        if f.index[-1] == LAST:
            live.setdefault(f['symbol'].iloc[-1], []).append(s)
    mapped = {t: live[t][0] for t in roster if len(live.get(t, [])) == 1}
    return mapped, sorted(set(roster) - set(mapped))


def pit_mask(c: pd.DataFrame, mem: pd.DataFrame, sessions) -> pd.DataFrame:
    on = c[['symbol', 'day', 'series']].merge(mem.assign(m=True), on=['symbol', 'day'], how='left')
    on = on[on['m'].fillna(False).astype(bool)]
    m = pd.crosstab(pd.to_datetime(on['day']), on['series']).gt(0)
    return m.reindex(index=sessions, columns=sorted(c['series'].unique())).fillna(False).astype(bool)


# ---------------------------------------------------------------- arms

def prepare(fr: dict, member: pd.DataFrame, spx: pd.Series, sessions, kinds: dict) -> tuple:
    """Per series, arrays on the session calendar between its first and last bar, plus signal / pool masks."""
    closes = pd.DataFrame({s: f['close'] for s, f in fr.items()}).reindex(sessions)
    ranks = member_rs_rank(closes, member)
    market = market_uptrend(spx)
    hi = sessions[len(sessions) - 1 - TAIL]
    lo = sessions[MIN_BARS - 1]
    arrays, masks = {}, {}
    for s, raw in fr.items():
        f = kell_frame(raw[['open', 'high', 'low', 'close', 'volume']], market_ok=market,
                       rs_rank=ranks[s].reindex(raw.index), market_close=spx)
        f['nbars'] = np.arange(1, len(f) + 1)
        f['dv'] = raw['dv_cons'].rolling(50, min_periods=50).mean()
        cal = sessions[(sessions >= raw.index[0]) & (sessions <= raw.index[-1])]
        p = f.reindex(cal)
        a = {k: p[k].to_numpy(float) for k in ('open', 'low', 'close', 'ema20', 'sma50', 'atr', 'rs', 'dv', 'stop')}
        a['days'] = cal
        a['off_open'] = raw['official_open'].reindex(cal).fillna(False).to_numpy(bool)
        a['ended'] = kinds[s] is not None
        mem_s = member[s].reindex(cal).fillna(False).to_numpy(bool) if s in member else np.zeros(len(cal), bool)
        flag = (p['wedge_pop'].fillna(False) | p['ema_crossback'].fillna(False)).to_numpy(bool)
        enough = (p['nbars'].fillna(0) >= MIN_BARS).to_numpy()
        inwin = ((cal >= lo) & (cal <= hi))
        arrays[s] = a
        masks[s] = {'signal': flag & mem_s & enough & inwin,
                    'pool': (((p['close'] > p['sma200']) & (p['sma50'] > p['sma200'])).to_numpy() & ~flag & mem_s
                             & enough & inwin & np.isfinite(a['rs'])),
                    'pop': p['wedge_pop'].fillna(False).to_numpy(bool)}
    return arrays, masks, sessions[(sessions >= lo) & (sessions <= hi)]


def pool_of(arrays: dict, masks: dict) -> dict:
    pool = {}
    for s, m in masks.items():
        a = arrays[s]
        for i in np.flatnonzero(m['pool']):
            pool.setdefault(a['days'][i], []).append((s, int(i), float(a['rs'][i])))
    return pool


def replay(arrays: dict, masks: dict, kinds: dict, stop_mode: str, zero_signals: bool) -> tuple:
    rows, counts = [], {'raw_signals': 0, 'taken': 0, 'unresolved_signals': 0}
    for s, m in masks.items():
        a = arrays[s]
        sig = m['signal']
        counts['raw_signals'] += int(sig.sum())
        res, ex = {}, np.full(len(sig), -1)
        for i in np.flatnonzero(sig):
            r = pit_exit(a, int(i), a['stop'][i], *E0, stop_mode, zero_signals)
            res[int(i)] = r
            if entry_status(a, int(i), a['stop'][i]) == 'entered':
                ex[i] = r.exit if r.exit >= 0 else len(sig)          # unresolved: occupied to the end
        for i in np.flatnonzero(one_at_a_time(sig, ex)):
            t = trade(a, int(i), a['stop'][i], *E0, stop_mode, zero_signals)
            if t is None:
                counts['unresolved_signals'] += 1
            else:
                counts['taken'] += 1
            rows.append({'ticker': s, 'i': int(i), 'date': a['days'][i], 'rs': float(a['rs'][i]),
                         'd_atr': float((a['close'][i] - a['stop'][i]) / a['atr'][i]),
                         'net_r': np.nan if t is None else t['net_r'], 'reason': 'open' if t is None else t['reason'],
                         'stage': 'wedge_pop' if m['pop'][i] else 'ema_crossback',
                         'ended': kinds[s] if t is not None and t['reason'] == 'ended' else None,
                         'official_entry': bool(a['off_open'][i + 1]),
                         'official_exit': (None if t is None or t['reason'] not in ('trail', 'time')
                                           else bool(a['off_open'][t['exit_bar']]))})
    cols = ['ticker', 'i', 'date', 'rs', 'd_atr', 'net_r', 'reason', 'stage', 'ended', 'official_entry', 'official_exit']
    allsig = pd.DataFrame(rows, columns=cols)
    # controls are chosen for every entered signal, resolved or not; unresolved signals' lift is dropped afterwards
    mt = match(allsig, pool_of(arrays, masks), arrays, *E0, k=K, band=BAND + 1e-9, stop_mode=stop_mode, zero=False)
    attrs = dict(mt.attrs)
    mt = mt.dropna(subset=['lift'])
    mt.attrs.update(attrs)
    sigs = allsig.dropna(subset=['net_r'])
    counts.update({'no_control': mt.attrs['no_control'], 'unresolved_controls': mt.attrs['unresolved'],
                   'controls_entered': len(mt.attrs['controls']), 'matched': len(mt),
                   'truncated_ended': int((sigs['ended'] == 'truncated').sum())})
    return sigs, mt, counts


# ---------------------------------------------------------------- commands

def build(which: str, c, mem, roster, spx, sessions, fr, kinds):
    if which == 'pit':
        member = pit_mask(c, mem, sessions)
    else:
        mapped, _ = roster_map(fr, roster['tickers'])
        member = pd.DataFrame(False, index=sessions, columns=sorted(fr))
        member[sorted(set(mapped.values()))] = True
    return prepare(fr, member, spx, sessions, kinds)


def dry() -> None:
    c, mem, roster, spx, sessions = load()
    m = manifest(c, mem, roster, spx, sessions)
    fr = series_frames(c)
    kinds = ended_kind(c, fr)
    mapped, unmapped = roster_map(fr, roster['tickers'])
    lines = [f'sessions {sessions[0].date()}..{sessions[-1].date()} ({len(sessions)}); series {len(fr)}',
             f'ended series: terminated {sum(v == "terminated" for v in kinds.values())}, '
             f'truncated {sum(v == "truncated" for v in kinds.values())}',
             f'roster {len(roster["tickers"])} as of {roster["as_of_date"]}: mapped {len(mapped)}, unmapped {unmapped}']
    for which in ('pit', 'roster'):
        arrays, masks, window = build(which, c, mem, roster, spx, sessions, fr, kinds)
        pool = pool_of(arrays, masks)
        raw = elig = 0
        cands = []
        for s, mk in masks.items():
            a = arrays[s]
            for i in np.flatnonzero(mk['signal']):
                raw += 1
                elig += entry_status(a, int(i), a['stop'][i]) == 'entered'
                cands.append(sum(abs(p[2] - a['rs'][i]) <= BAND + 1e-9 and p[0] != s for p in pool.get(a['days'][i], [])))
        cands = np.asarray(cands)
        lines.append(f'{which}: window {window[0].date()}..{window[-1].date()} ({len(window)} sessions); raw signals '
                     f'{raw}, next-session eligible {elig}; control candidates per signal: median '
                     f'{np.median(cands) if len(cands) else 0:.0f}, signals with < {K}: {int((cands < K).sum())}')
    text = '\n'.join(lines)
    print(text)
    os.makedirs(OUT, exist_ok=True)
    m['commit'] = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
    m['dry_counts'] = text
    path = manifest_path({k: v for k, v in m.items() if k not in ('commit', 'dry_counts')})
    write_picks(path, m)
    print('manifest', path)


def unmatched_share(c: pd.DataFrame, mem: pd.DataFrame) -> float:
    """Member-days without a panel row, from the frozen panel and membership files."""
    on = mem.merge(c[['symbol', 'day']].drop_duplicates(), how='left', indicator=True)
    return float((on['_merge'] == 'left_only').mean())


def checks_for(cnt: dict) -> dict:
    entered = cnt['taken'] + cnt['unresolved_signals'] + cnt['controls_entered']
    return {'no_control': cnt['no_control'] <= 0.05 * max(cnt['taken'], 1),
            'unresolved': cnt['unresolved_signals'] + cnt['unresolved_controls'] <= 0.001 * entered,
            'truncated_ended': cnt['truncated_ended'] <= 0.01 * max(cnt['taken'], 1),
            'non_empty': cnt['matched'] > 0}


def table(d: pd.DataFrame, by) -> pd.DataFrame:
    d = d.assign(ctrl_sum=d['ctrl_r'] * d['n_ctrl'])
    t = d.groupby(by).agg(n=('lift', 'size'), net_r=('net_r', 'mean'), ctrl_sum=('ctrl_sum', 'sum'),
                          n_ctrl=('n_ctrl', 'sum'), lift=('lift', 'mean'))
    t['ctrl_trade_r'] = t.pop('ctrl_sum') / t['n_ctrl']
    return t.round(3)


def run() -> None:
    if os.path.exists(f'{OUT}/edge_result.json'):
        raise SystemExit('edge_result.json exists: the result is write-once')
    c, mem, roster, spx, sessions = load()
    now = manifest(c, mem, roster, spx, sessions)
    path = manifest_path(now)
    if not os.path.exists(path):
        raise SystemExit(f'no manifest for these inputs and code ({path}): run dry first')
    saved = json.load(open(path))
    assert all(saved[k] == v for k, v in json.loads(json.dumps(now)).items()), 'manifest contents differ'
    fr = series_frames(c)
    kinds = ended_kind(c, fr)
    mapped, unmapped = roster_map(fr, roster['tickers'])
    arrays, masks, window = build('pit', c, mem, roster, spx, sessions, fr, kinds)
    runs = {'primary': replay(arrays, masks, kinds, 'low', False),
            'recovery': replay(arrays, masks, kinds, 'low', True),
            'close_stops': replay(arrays, masks, kinds, 'close', False)}
    ra, rm, _ = build('roster', c, mem, roster, spx, sessions, fr, kinds)
    runs['roster'] = replay(ra, rm, kinds, 'low', False)
    checks = {'unmatched_member_days': unmatched_share(c, mem) < 0.02}
    for k in ('primary', 'recovery', 'close_stops'):
        checks.update({f'{k}_{n}': ok for n, ok in checks_for(runs[k][2]).items()})
    checks['roster_non_empty'] = runs['roster'][2]['matched'] > 0
    commit = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
    if not all(checks.values()):
        write_picks(f'{OUT}/edge_result.json', {'commit': commit, 'date': date.today().isoformat(),
                                                 'manifest': os.path.basename(path), 'verdict': 'inconclusive',
                                                 'checks': checks, 'counts': {k: r[2] for k, r in runs.items()}})
        raise SystemExit(f'data check failed -> inconclusive: {checks}')
    boot = {L: mean_bootstrap(window, runs['primary'][1]['date'], runs['primary'][1]['lift'], block=L)
            for L in BLOCKS}
    stress = {k: mean_bootstrap(window, runs[k][1]['date'], runs[k][1]['lift']) for k in ('recovery', 'close_stops')}
    sig, mt, cnt = runs['primary']
    trunc = cnt['truncated_ended']
    redraw = max(b['redrawn'] / (b['redrawn'] + b['draws']) for b in list(boot.values()) + list(stress.values()))
    checks['redraws'] = redraw <= 0.01
    v = verdict(boot, stress['recovery'], stress['close_stops'], all(checks.values()))
    # survivorship gap: same drawn sessions, each arm's ratio separately
    pm, rmt = runs['primary'][1], runs['roster'][1]
    both = pd.concat([pm.assign(arm=True), rmt.assign(arm=False)], ignore_index=True)
    gap = {k: diff_bootstrap(window, both['date'], both[k], both['arm']) for k in ('lift', 'net_r')}
    ps, rs_ = runs['primary'][0], runs['roster'][0]
    alltaken = pd.concat([ps.assign(arm=True), rs_.assign(arm=False)], ignore_index=True)
    gap['net_r_all_taken'] = diff_bootstrap(window, alltaken['date'], alltaken['net_r'], alltaken['arm'])
    end_syms = set(mem.loc[pd.to_datetime(mem['day']) == LAST, 'symbol'])
    cont = {s for s, f in fr.items() if f['symbol'].iloc[-1] in end_syms and kinds[s] is None}
    pm = pm.assign(year=pd.DatetimeIndex(pm['date']).year,
                   group=[('member on 2025-11-28' if t in cont else ('left the index, ' + (kinds[t] or 'still trading')))
                          for t in pm['ticker']])
    fmt = lambda b: f"{b['est']:+.4f}R [LB {b['lo']:+.4f}, UB {b['hi']:+.4f}], tail {b['p']:.4f}, redrawn {b['redrawn']}"
    lines = ['# Kell signal edge on survivorship-free S&P 500 data', '',
             f'Spec: docs/superpowers/specs/2026-12-07-kell-pit-edge-design.md (rev 6). Manifest {os.path.basename(path)}.',
             f'Window: signals {window[0].date()} .. {window[-1].date()} ({len(window)} sessions). Panel v2.',
             f'Roster {roster["as_of_date"]}: {len(mapped)} mapped, unmapped {unmapped}.', '',
             f'## Verdict: **{v}**', '',
             *[f'- primary lift, L={L}: {fmt(boot[L])}' for L in BLOCKS],
             *[f'- stress {k}, L=40: {fmt(b)}' for k, b in stress.items()],
             f'- data checks: all passed {all(checks.values())} {checks} (truncated ended signals {trunc}, '
             f'max redraw share {redraw:.4f})', '',
             '## Counts', '', *[f'- {k}: {v_}' for k, (_, _, v_) in runs.items()], '',
             '## Raw net R per trade', '',
             '| arm | taken signals: mean net R | matched signals: net R | control trades: net R | lift |', '|---|---|---|---|---|',
             *[f'| {k} | {runs[k][0]["net_r"].mean():+.4f} (n={len(runs[k][0])}) | {runs[k][1]["net_r"].mean():+.4f} | '
               f'{(runs[k][1]["ctrl_r"] * runs[k][1]["n_ctrl"]).sum() / runs[k][1]["n_ctrl"].sum():+.4f} | '
               f'{runs[k][1]["lift"].mean():+.4f} (n={len(runs[k][1])}) |'
               for k in runs], '',
             '## Survivorship gap (PIT − roster, same drawn sessions)', '',
             *[f'- {k}: {fmt(b)}' for k, b in gap.items()], '',
             '## Lift by stage (primary)', '', table(pm, 'stage').to_string(), '',
             '## Lift by year (primary)', '', table(pm, 'year').to_string(), '',
             '## Lift by later membership (primary)', '', table(pm, 'group').to_string(), '',
             '## Exit reasons (primary signals)', '', sig['reason'].value_counts().to_string(), '',
             '## Fill provenance (primary signals; others are proxy prices)', '',
             f'- entries at an official opening price: {sig["official_entry"].mean():.2%}',
             f'- trail/time exits at an official opening price: '
             f'{sig["official_exit"].dropna().astype(bool).mean():.2%} of {sig["official_exit"].notna().sum()}',
             '- stop fills are proxies by construction (venue low, min(stop, open)); entry-day stops fill at the close']
    text = '\n'.join(lines)
    with open(f'{OUT}/edge_report.md', 'w') as fh:
        fh.write(text + '\n')
    for k, (s_, m_, _) in runs.items():
        m_.to_pickle(f'{OUT}/trades_{k}.pkl')
    write_picks(f'{OUT}/edge_result.json', {'commit': commit, 'date': date.today().isoformat(),
                                             'manifest': os.path.basename(path), 'verdict': v, 'checks': checks,
                                             'primary': boot, 'stresses': stress, 'gap': gap,
                                             'counts': {k: r[2] for k, r in runs.items()}})
    print(text)


if __name__ == '__main__':
    pd.set_option('display.width', 250)
    {'dry': dry, 'run': run}[sys.argv[1]]()
