"""Shared runner code for the overlay explore and confirm runs (overlay v2 spec, amending overlay spec rev 3).

build_inputs: per-security adjusted OHLCV frames + ^SPX closes (+ an optional member mask) -> Market and the day x
security arrays the strategies need (production kell_frame signals with the market filter, RS rank among members
on full histories, RS line). run_all: every strategy on one input set; report: tables over the return window.
The 2026-12-06 (v1) results came from commit f62440c; this code does not reproduce them.
"""
import numpy as np
import pandas as pd

from dataminer.pit._edge import member_rs_rank
from dataminer.pit._overlay import a_fill_rate, cost_from_dv, strategy
from dataminer.pit._perf import monthly, summary
from dataminer.pit._portfolio import Market, run
from dataminer.swing import kell_frame
from dataminer.swing._kell import market_uptrend

STRATS = ('B0', 'A', 'B', 'C', 'K')


def build_inputs(fr: dict, spx: pd.Series, member: pd.DataFrame | None = None, days=None, floor: str = 'raw') -> dict:
    """spx: ^SPX closes on `days` (may start earlier for the regime and market-filter warm-up).
    Costs: 'dv_cons' (consolidated dollar volume) when every frame has it, else close x volume.
    floor: 'raw' = $5 on 'close_raw' (the traded close), 'none' = no floor (explore: no traded prices).
    Opens flagged 'official_open' feed the fill ledger; without the column every open counts as official."""
    days = spx.index if days is None else days
    tick = sorted(fr)
    col = lambda k: pd.DataFrame({t: fr[t][k] for t in tick}).reindex(days)
    panel = {k: col(k) for k in ('open', 'high', 'low', 'close', 'volume')}
    mem = (pd.DataFrame(True, days, tick) if member is None else member.reindex(index=days, columns=tick)
           .fillna(False).astype(bool))
    ranks = member_rs_rank(panel['close'], mem)
    market = market_uptrend(spx)
    T, N = len(days), len(tick)
    sig, stop, ema20, rs = (np.zeros((T, N), bool), np.full((T, N), np.nan), np.full((T, N), np.nan),
                            np.full((T, N), np.nan))
    for j, t in enumerate(tick):
        f = kell_frame(fr[t][['open', 'high', 'low', 'close', 'volume']], market_ok=market,
                       rs_rank=ranks[t].reindex(fr[t].index), market_close=spx).reindex(days)
        sig[:, j] = (f['wedge_pop'].fillna(False) | f['ema_crossback'].fillna(False)).to_numpy(bool)
        stop[:, j], ema20[:, j], rs[:, j] = f['stop'], f['ema20'], f['rs']
    dv = col('dv_cons') if all('dv_cons' in fr[t] for t in tick) else panel['close'] * panel['volume']
    official = (col('official_open').fillna(False).astype(bool).to_numpy()
                if all('official_open' in fr[t] for t in tick) else None)
    m = Market.of(list(days), tick, *(panel[k].to_numpy(float) for k in ('open', 'high', 'low', 'close')),
                  cost_from_dv(dv), official)
    regime = (spx > spx.rolling(200).mean()).reindex(days).fillna(False).to_numpy(bool)
    if floor == 'raw':
        assert all('close_raw' in fr[t] for t in tick), 'the $5 floor needs the traded close'
        price = col('close_raw').to_numpy(float)
    else:
        assert floor == 'none', floor
        price = False
    return {'price': price, 'market': m, 'member': mem.to_numpy(), 'signal': sig & mem.to_numpy(), 'stop': stop,
            'ema20': ema20, 'rs': rs, 'regime': regime, 'spx': spx.reindex(days)}


def first_decision(days) -> int:
    """Index of the first month-end whose 12-1 score exists (panel index >= 252; overlay v2 spec, Change 5)."""
    p = pd.DatetimeIndex(days).to_period('M')
    return next(t for t in range(252, len(days) - 1) if p[t] != p[t + 1])


def run_all(inp: dict, t0: int, names=STRATS, zero_payoff=False, stop_mode='low') -> dict:
    """Decisions from t0; the return window starts at t0 + 1."""
    m, out = inp['market'], {}
    for name in names:
        dec = strategy(name, m.close, inp['member'], inp['signal'], inp['stop'], inp['regime'], m.days,
                       ema20=inp['ema20'], rs=inp['rs'], price=inp.get('price'))
        r = run(m, lambda t, b, d=dec: d(t, b) if t >= t0 else [], zero_payoff=zero_payoff, stop_mode=stop_mode,
                start=t0 + 1)
        out[name] = (r, dec.stats)
    return out


def window(equity: pd.Series, t0: int) -> pd.Series:
    """Equity from t0 + 1, relative to the close of t0 (the decision day)."""
    return equity.iloc[t0 + 1:] / equity.iloc[t0]


def report(results: dict, inp: dict, t0: int, kinds: dict | None = None) -> tuple:
    """kinds: security -> None / 'terminated' / 'truncated' for labelling positions closed because a series ended."""
    m, spx = inp['market'], inp['spx']
    bench = window(spx, t0)
    rows, years = {}, {}
    for name, (r, stats) in results.items():
        e = window(r.equity, t0)
        s = summary(e, bench)
        tr = r.trades[r.trades.exit_day > t0]
        fl = r.fills[r.fills.day > t0]
        s.update({'turnover': r.turnover, 'invested': r.invested, 'cost_drag': r.cost_drag,
                  'time_in_cash': r.time_in_cash, 'min_cash': r.min_cash, 'trades_per_year': len(tr) / s['years'],
                  'stops': int((tr.reason == 'stop').sum()), 'ended': int((tr.reason == 'ended').sum()),
                  'fills': len(fl), 'proxy_open_fills': int((fl.at_open & ~fl.official).sum()),
                  'conservative_cost_fills': int(fl.conservative.sum())})
        if kinds is not None:
            ended = tr[tr.reason == 'ended'].sid.map(kinds)
            s['ended_terminated'] = int((ended == 'terminated').sum())
            s['ended_truncated'] = int((ended == 'truncated').sum())
        if name == 'A':
            sel = [(t, [m.sids[j] for j in S]) for t, S in stats['selections']]
            s['fill_rate'] = a_fill_rate(sel, r.fills, start=t0, end=len(m.days))
        rows[name] = s
        years[name] = e.groupby(e.index.year).last().pipe(lambda y: y / y.shift(1, fill_value=1.0) - 1)
    rows['SPX'] = summary(bench, bench)
    years['SPX'] = bench.groupby(bench.index.year).last().pipe(lambda y: y / y.shift(1, fill_value=1.0) - 1)
    return pd.DataFrame(rows).T, pd.DataFrame(years), {k: monthly(window(r.equity, t0)) for k, (r, _) in
                                                       results.items()} | {'SPX': monthly(bench)}
