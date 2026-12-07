"""Shared runner code for the overlay explore and confirm runs (overlay spec rev 3).

build_inputs: per-ticker adjusted OHLCV frames + ^SPX closes (+ an optional member mask) -> Market and the day x sid
arrays the strategies need (production kell_frame signals with market filter, RS rank among members, RS line).
run_all: every strategy on one input set; report: plain-text tables.
"""
import numpy as np
import pandas as pd

from dataminer.momentum import cost_per_side
from dataminer.pit._overlay import strategy
from dataminer.pit._perf import monthly, summary
from dataminer.pit._portfolio import Market, run
from dataminer.swing import kell_frame, relative_strength_rank
from dataminer.swing._kell import market_uptrend

STRATS = ('B0', 'A', 'B', 'C', 'K')


def build_inputs(fr: dict, spx: pd.Series, member: pd.DataFrame | None = None, days=None, fixed=False) -> dict:
    """spx: ^SPX closes (may start before `days` for the regime and market filter warm-up). A frame column
    'volume_cons' (consolidated estimate) is used for costs when present; 'volume' feeds the Kell signals.
    fixed: the $5 floor uses 'close_raw' (traded price) when every frame has it, else no floor; without it the floor
    uses the adjusted close (the behaviour of the frozen 2026-12-06 runs)."""
    days = spx.index if days is None else days
    tick = sorted(fr)
    panel = {k: pd.DataFrame({t: fr[t][k] for t in tick}).reindex(days) for k in ('open', 'high', 'low', 'close',
                                                                                    'volume')}
    mem = (pd.DataFrame(True, days, tick) if member is None else member.reindex(index=days, columns=tick)
           .fillna(False).astype(bool))
    ranks = relative_strength_rank(panel['close'].where(mem))
    market = market_uptrend(spx)
    T, N = len(days), len(tick)
    sig, stop, ema20, rs = np.zeros((T, N), bool), np.full((T, N), np.nan), np.full((T, N), np.nan), np.full((T, N),
                                                                                                           np.nan)
    for j, t in enumerate(tick):
        f = kell_frame(fr[t], market_ok=market, rs_rank=ranks[t], market_close=spx).reindex(days)
        sig[:, j] = (f['wedge_pop'].fillna(False) | f['ema_crossback'].fillna(False)).to_numpy(bool)
        stop[:, j], ema20[:, j], rs[:, j] = f['stop'], f['ema20'], f['rs']
    vol = (pd.DataFrame({t: fr[t]['volume_cons'] for t in tick}).reindex(days)
           if all('volume_cons' in fr[t] for t in tick) else panel['volume'])
    dv50 = (panel['close'] * vol).rolling(50, min_periods=50).mean().to_numpy()
    cost = np.where(np.isfinite(dv50), cost_per_side(np.nan_to_num(dv50)), np.nan)
    m = Market.of(list(days), tick, *(panel[k].to_numpy(float) for k in ('open', 'high', 'low', 'close')), cost)
    regime = (spx > spx.rolling(200).mean()).reindex(days).fillna(False).to_numpy(bool)
    price = None
    if fixed:
        price = (pd.DataFrame({t: fr[t]['close_raw'] for t in tick}).reindex(days).to_numpy(float)
                 if all('close_raw' in fr[t] for t in tick) else False)
    return {'price': price, 'market': m, 'member': mem.to_numpy(), 'signal': sig & mem.to_numpy(), 'stop': stop, 'ema20': ema20,
            'rs': rs, 'regime': regime, 'spx': spx.reindex(days)}


def run_all(inp: dict, t0: int, names=STRATS, zero_payoff=False, stop_mode='low') -> dict:
    m, out = inp['market'], {}
    for name in names:
        dec = strategy(name, m.close, inp['member'], inp['signal'], inp['stop'], inp['regime'], m.days,
                       ema20=inp['ema20'], rs=inp['rs'], price=inp.get('price'))
        r = run(m, lambda t, b, d=dec: d(t, b) if t >= t0 else [], zero_payoff=zero_payoff, stop_mode=stop_mode)
        out[name] = (r, dec.stats)
    return out


def window(equity: pd.Series, t0: int) -> pd.Series:
    e = equity.iloc[t0:]
    return e / equity.iloc[t0 - 1] if t0 > 0 else e


def report(results: dict, inp: dict, t0: int) -> tuple:
    spx = inp['spx']
    bench = window(spx / spx.iloc[0], t0)
    rows, years = {}, {}
    for name, (r, stats) in results.items():
        e = window(r.equity, t0)
        s = summary(e, bench)
        tr = r.trades
        s.update({'turnover': r.turnover, 'invested': r.invested, 'trades_per_year': len(tr) / s['years'],
                  'stops': int((tr.reason == 'stop').sum()), 'ended': int((tr.reason == 'ended').sum())})
        if name == 'A' and stats['selected']:
            s['fill_rate'] = stats['filled'] / stats['selected']
        rows[name] = s
        years[name] = e.groupby(e.index.year).last().pipe(lambda y: y / y.shift(1, fill_value=1.0) - 1)
    rows['SPX'] = summary(bench, bench)
    years['SPX'] = bench.groupby(bench.index.year).last().pipe(lambda y: y / y.shift(1, fill_value=1.0) - 1)
    return pd.DataFrame(rows).T, pd.DataFrame(years), {k: monthly(window(r.equity, t0)) for k, (r, _) in
                                                       results.items()} | {'SPX': monthly(bench)}
