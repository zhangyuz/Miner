"""Confirm panel for the overlay (overlay spec rev 3: Confirm data preparation; entry spec: Splits, Security identity).

build : both Databento feeds 2018-05..2025-11 for symbols ever in the fja S&P 500 list -> primary feed, identity
        chains, renames, Mongo match, splits, consolidated dollar volume -> panel.parquet, audit.txt,
        reuse_candidates.csv in ~/miner-data/research/kell_panel_v2/. Mongo is read only, bounded < 2025-12-01 in
        the query. v2 (edge spec "Data: panel v2"): dotted Mongo symbols, sequential implied events, factors applied
        per series, bars and auctions joined across months, dv_cons on one basis. v1 (overlay results) is commit
        0979623 with ~/miner-data/research/kell_overlay/; its rulings file is reused read-only.
freeze: write the reviewed rulings (rulings_draft.json, edited by hand from price/volume only) to the write-once
        reuse_rulings.json and rebuild the panel with them. A ruling is 'reuse' (break the chain), 'real' (a real
        move, nothing changes) or 'split' with k (adjust; for splits the Mongo reference itself never applied).

Run from examples/pit_data with PYTHONPATH=../..:../kell_validation
"""
import json
import os
import sys
from datetime import date

import numpy as np
import pandas as pd

from dataminer.pit._daily import DATASETS, folder_for, months
from dataminer.pit._panel import (SPLIT_RATIOS, TOL, chains, detect_splits, implied_events, jumps, link_renames, primary,
                                  series_factors, volume_confirms)
from dataminer.pit._select import write_picks
from dataminer.pit._venue import HOLDOUT, read_auctions, read_bars

ROOT = os.path.expanduser('~/miner-data/daily')
OUT = os.path.expanduser('~/miner-data/research/kell_panel_v2')
V1 = os.path.expanduser('~/miner-data/research/kell_overlay')
FJA = os.path.expanduser('~/miner-data/pit/sp500_fja05680/S&P 500 Historical Components & Changes (Updated).csv')
START, END = date(2018, 5, 1), date(2025, 12, 1)
MATCH_TOL = 0.002
ROSTER_AS_OF = '20261203'


def membership(sessions) -> pd.DataFrame:
    """(symbol, day) member pairs: the fja list as of each session (last row on or before it)."""
    sp = pd.read_csv(FJA)
    sp['date'] = pd.to_datetime(sp['date']).dt.date
    sp = sp.sort_values('date')
    rows, k, cur = [], 0, None
    dates, tick = sp['date'].tolist(), sp['tickers'].tolist()
    for d in sessions:
        while k < len(dates) and dates[k] <= d:
            cur, k = tick[k], k + 1
        rows += [(s, d) for s in cur.split(',')]
    return pd.DataFrame(rows, columns=['symbol', 'day'])


def load(symbols: set) -> pd.DataFrame:
    """Bars and auctions per feed, each concatenated over all months first, then joined on (symbol, New York day):
    an auction record filed in the next month's file still meets its bar."""
    parts = []
    for ds in DATASETS:
        b, s = folder_for(ROOT, ds, 'ohlcv-1d'), folder_for(ROOT, ds, 'statistics')
        bars, aucs = [], []
        for label, _, _ in months(START, END):
            x = read_bars(f'{b}/{label}.dbn.zst', f'{b}/{label}.symbology.json')
            y = read_auctions(f'{s}/{label}.dbn.zst', f'{s}/{label}.symbology.json')
            for z in (x, y):
                z['symbol'] = z['symbol'].str.replace(' ', '.', regex=False)
            bars.append(x[x.symbol.isin(symbols)])
            aucs.append(y[y.symbol.isin(symbols)])
            print(ds, label, len(bars[-1]), len(aucs[-1]), flush=True)
        bars = pd.concat(bars, ignore_index=True).drop_duplicates(['symbol', 'day'], keep='last')
        aucs = pd.concat(aucs, ignore_index=True).groupby(['symbol', 'day'], sort=False).last().reset_index()
        parts.append(bars.merge(aucs, on=['symbol', 'day'], how='outer').assign(feed=ds))
    f = pd.concat(parts, ignore_index=True)
    return f[f['day'] < HOLDOUT]


def mongo(symbols: set):
    from validate import frames
    mt = {s: s for s in symbols}                    # Mongo stores dotted tickers (BRK.B)
    return mt, frames(set(mt.values()), end=HOLDOUT, min_bars=0)


def match(c: pd.DataFrame, mt: dict, fr: dict) -> dict:
    """sid -> Mongo ticker when the median |daily close-to-close return difference| over the overlap < 0.2%."""
    out = {}
    for sid, g in c.groupby('sid', sort=False):
        t = mt.get(g['symbol'].iloc[0])
        if t not in fr:
            continue
        m = pd.Series(fr[t]['close'].to_numpy(), index=fr[t].index.date)     # never mutate the cached frame
        x = pd.Series(g['close'].to_numpy(), index=g['day']).pct_change()
        y = m.reindex(g['day']).pct_change()
        d = (x - y.to_numpy()).abs().dropna()
        if len(d) >= 20 and d.median() < MATCH_TOL:
            out[sid] = t
    return out


def db_calendar() -> list:
    from validate import db
    rows = db['trade_calendar'].find({'exchange': 'XNYS', 'is_open': True, 'cal_date': {
        '$gte': START.strftime('%Y%m%d'), '$lt': END.strftime('%Y%m%d')}}, {'cal_date': 1})
    return sorted(date(int(r['cal_date'][:4]), int(r['cal_date'][4:6]), int(r['cal_date'][6:])) for r in rows)


def lo_hi(g, d) -> bool:
    return g['day'].iloc[0] < d <= g['day'].iloc[-1]


SHARE_RATIOS = SPLIT_RATIOS + tuple(x for k in (1.5, 1.25, 4 / 3) for x in (k, 1 / k))   # incl. 3:2, 5:4, 4:3


def build(reuse: dict, ruled_splits: dict | None = None, ruled_links: dict | None = None) -> None:
    """ruled_links {new sid: old sid}: verified ticker changes the price rule could not link (exchange change at
    the rename, or two candidates)."""
    ruled_splits, ruled_links = ruled_splits or {}, ruled_links or {}
    from validate import frames
    spx = frames({'^SPX'}, end=HOLDOUT)['^SPX']['close']
    cal = db_calendar()
    sessions = [d for d in cal if START <= d < END]                 # XNYS open days (^SPX lacks two of them)
    mem = membership(sessions)
    from validate import db
    snap = db['index_tickers'].find_one({'index_name': 'spx', 'as_of_date': ROSTER_AS_OF})   # pinned (edge spec)
    roster = sorted(snap['tickers'])
    symbols = set(mem['symbol']) | set(roster)        # PIT members and today's roster (edge spec: roster arm)
    feeds = load(symbols)
    feeds = feeds[feeds['day'].isin(set(sessions))]        # drop UTC spill-over bars on non-sessions
    p = primary(feeds)
    c = chains(p, sessions, reuse)
    links, ambiguous = link_renames(c, sessions)
    links.update(ruled_links)
    root = {}
    for sid in c['sid'].unique():
        r, seen = sid, set()
        while r in links and r not in seen:
            seen.add(r)
            r = links[r]
        root[sid] = r
    c['series'] = c['sid'].map(root)
    mt, fr = mongo(symbols)
    matched = match(c, mt, fr)
    c['mongo'] = c['sid'].map(matched)
    # adjustments: implied from Mongo's adjusted closes for matched sids (splits, spin-offs, special dividends);
    # detected splits otherwise. Detector recall / false positives measured on matched sids against the implied
    # events whose k is a split ratio.
    hits = misses = false = 0
    known_days, detected_log, implied_log = set(), [], []
    known, detected = {}, {}
    for sid, g in c.groupby('sid', sort=False):
        det = detect_splits(g)
        if sid in matched:
            m = pd.Series(fr[matched[sid]]['close'].to_numpy(), index=fr[matched[sid]].index.date)
            ev = implied_events(pd.Series(g['close'].to_numpy(), index=g['day']), m)
            split_days = {d for d, k in ev if any(abs(k / r - 1) <= TOL for r in SPLIT_RATIOS)}
            got = {d for d, _ in det}
            hits += len(split_days & got)
            misses += len(split_days - got)
            false += len(got - {d for d, _ in ev})
            target = known
            implied_log += [(sid, d, round(k, 3)) for d, k in ev]
        else:
            ev, target = det, detected
            detected_log += [(sid, d, k) for d, k in det]
        ev = list(ev) + [(d, k) for d, k in ruled_splits.get(sid, []) if lo_hi(g, d)]
        target[sid] = ev
        known_days |= {(root[sid], d) for d, _ in ev}
    c['f_known'], c['f_detected'] = series_factors(c, known), series_factors(c, detected)
    # share volume: detected and ruled splits, and implied events at a share ratio whose volume moved inversely
    is_split = lambda k: any(abs(k / r - 1) <= TOL for r in SHARE_RATIOS)
    by_sid = {sid: g for sid, g in c.groupby('sid', sort=False)}
    ruled = {(sid, d) for sid, evs in ruled_splits.items() for d, _ in evs}
    c['f_split'] = series_factors(c, {sid: [(d, k) for d, k in ev if is_split(k) and (
        sid in detected or (sid, d) in ruled or volume_confirms(by_sid[sid], d, k))]
        for sid, ev in {**known, **detected}.items()})
    f = c['f_known'] * c['f_detected']
    for k in ('open', 'high', 'low', 'close'):
        c[f'{k}_raw'] = c[k]
        c[k] = c[k] / f
    c['venue_volume'] = c['volume']
    c['volume'] = c['volume'] * c['f_split']          # share volume moves with splits only, not spin-offs/dividends
    # consolidated dollar volume, basis-free: Mongo close x Mongo volume for matched sids; otherwise raw venue dollar
    # volume x that day's and feed's median (Mongo dollar volume / raw venue dollar volume)
    mdv = []
    for sid, t in matched.items():
        x = fr[t]
        s_ = pd.Series((x['close'] * x['volume']).to_numpy(), index=x.index.date)
        g = c[c['sid'] == sid]
        mdv.append(pd.Series(s_.reindex(g['day']).to_numpy(), index=g.index))
    c['mongo_dv'] = pd.concat(mdv) if mdv else np.nan
    venue_dv = c['close_raw'] * c['venue_volume']
    ratio = (c['mongo_dv'] / venue_dv).replace([np.inf, -np.inf], np.nan)
    med = ratio.groupby([c['day'], c['feed']]).transform('median')
    c['dv_cons'] = c['mongo_dv'].fillna(venue_dv * med)
    scaled = c['mongo_dv'].isna()
    # splice continuity: adjusted / raw ratio across each linked rename
    splice_bad = 0
    for s_, g in c.sort_values('day').groupby('series', sort=False):
        b = g['sid'].ne(g['sid'].shift()) & g['sid'].shift().notna()
        for i in np.flatnonzero(b.to_numpy()):
            adj = g['close'].iloc[i] / g['close'].iloc[i - 1]
            raw = g['close_raw'].iloc[i] / g['close_raw'].iloc[i - 1]
            splice_bad += int(abs(adj / raw - 1) > 0.01)
    # audit
    on = mem.merge(c[['symbol', 'day']].drop_duplicates(), how='left', indicator=True)
    unmatched = (on['_merge'] == 'left_only').mean()
    memrows = c.merge(mem, on=['symbol', 'day'])
    j = jumps(c.rename(columns={'sid': 'sid_'}).rename(columns={'series': 'sid'}), known_days)
    os.makedirs(OUT, exist_ok=True)
    j.to_csv(f'{OUT}/reuse_candidates.csv', index=False)
    first_member = mem.groupby('symbol')['day'].min()
    nbars = c.groupby('series').size()
    lines = [f'sessions {sessions[0]}..{sessions[-1]} ({len(sessions)}); member-days {len(mem)}; symbols loaded {len(symbols)} '
             f'(PIT {mem.symbol.nunique()}, roster {len(roster)} as of {snap["as_of_date"]}, roster-only {len(set(roster) - set(mem.symbol))})',
             f'unmatched member-days: {unmatched:.4%} (target < 2%)',
             f'sids {c.sid.nunique()}, series {c.series.nunique()}; linked renames {len(links)}, ambiguous {ambiguous}',
             f'Mongo-matched sids {len(matched)}; detected splits on unmatched sids {len(detected_log)}: {detected_log[:20]}',
             f'implied adjustments on matched sids: {len(implied_log)}',
             f'detector on matched sids: recall {hits}/{hits + misses}, false positives {false}',
             f'reuse candidates (unexplained >3x / <1/3x overnight): {len(j)}',
             f'proxy fills on member days: open {1 - memrows.official_open.mean():.3%}, close {1 - memrows.official_close.mean():.3%}',
             f'consolidated dollar volume scaled from venue (member days): {memrows.merge(c[["symbol", "day"]].assign(s=scaled), on=["symbol", "day"]).s.mean():.3%}',
             f'rename splices with adjusted/raw ratio off by > 1%: {splice_bad}',
             f'rulings applied: reuse {sum(len(v) for v in reuse.values())}, split {sum(len(v) for v in ruled_splits.values())}',
             f'series with < 252 sessions: {(nbars < 252).sum()} of {len(nbars)}',
             f'listing transfers (feed changes inside a sid): {int((c.groupby("sid")["feed"].nunique() > 1).sum())}']
    unmatched_syms = on[on['_merge'] == 'left_only'].groupby('symbol').size().sort_values(ascending=False)
    lines.append(f'top unmatched symbols (member-days): {unmatched_syms.head(25).to_dict()}')
    text = '\n'.join(lines)
    with open(f'{OUT}/audit.txt', 'w') as fh:
        fh.write(text + '\n')
    print(text)
    c.drop(columns=[x for x in ('mongo_dv',) if x in c]).to_parquet(f'{OUT}/panel.parquet')
    mem.to_parquet(f'{OUT}/members.parquet')
    pd.DataFrame(implied_log, columns=['sid', 'day', 'k']).to_csv(f'{OUT}/implied_adjustments.csv', index=False)
    pd.DataFrame(detected_log, columns=['sid', 'day', 'k']).to_csv(f'{OUT}/detected_splits.csv', index=False)
    with open(f'{OUT}/links.json', 'w') as fh:
        json.dump(links, fh)
    with open(f'{OUT}/roster.json', 'w') as fh:
        json.dump({'as_of_date': str(snap['as_of_date']), 'tickers': roster}, fh)


def freeze() -> None:
    """v2: rulings_draft.json = the v1 rulings plus v2's, frozen to the write-once reuse_rulings_<rev>.json (rev from
    the draft). 'link' rulings join a verified ticker change (new sid -> old sid)."""
    draft = json.load(open(f'{OUT}/rulings_draft.json'))
    frozen = f'{OUT}/reuse_rulings_{draft["rev"]}.json'
    if os.path.exists(frozen):
        assert json.load(open(frozen)) == json.loads(json.dumps(draft, default=str)), f'{frozen} differs from the draft'
    else:
        write_picks(frozen, draft)
    reuse, splits, links = {}, {}, {}
    for r in draft['rulings']:
        d = date.fromisoformat(r['day'])
        if r['ruling'] == 'reuse':
            reuse.setdefault(r['symbol'], set()).add(d)
        elif r['ruling'] == 'split':
            splits.setdefault(r['sid'], []).append((d, float(r['k'])))
        elif r['ruling'] == 'link':
            links[r['sid']] = r['old_sid']
    build(reuse, splits, links)


if __name__ == '__main__':
    pd.set_option('display.width', 250)
    build({}) if sys.argv[1] == 'build' else freeze()
