"""Phase-A research pipeline: snapshot → SCAN → SETUP → trades → controls, portfolio, statistics.

Setups are found once per segment; ablations change only entry/exit/regime settings and reuse them.
Signal-level rules (main, ablations, controls) apply the same regime filter, entry table, exits and costs.
"""

from __future__ import annotations

import dataclasses
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from typing import Callable

import numpy as np
import pandas as pd
from pandas import DataFrame

from ._config import MomentumConfig
from ._gates import breakout_health, qqq_fast_ok
from ._portfolio import PortfolioLimits, regime_ok, run_portfolio
from ._scan import eligible_mask, prepare_panel, scan_all
from ._setup import Setup, build_watchlist, detect_setup
from ._sim import Trade, simulate_trade
from ._validate import (assign_segment, block_bootstrap, control_setup, donchian_signals, matched_controls,
                        paired_diff, rs_trend_signals, veto)

INDEX_TICKERS = ('^SPX', 'SPY', 'QQQ')
RS_TREND_WINDOW = 10
ADR_BINS = [0.0, 0.04, 0.06, 0.08, 0.12, np.inf]
TRADING_DAYS = 252
Pairs = list[tuple[Setup, Trade]]


@dataclass
class Universe:
    panel: dict[str, DataFrame]
    quote_type: dict[str, str]
    sectors: dict[str, str]
    sessions: pd.DatetimeIndex
    spy: DataFrame
    qqq: DataFrame
    scans: DataFrame
    eligible: DataFrame
    health: pd.Series | None = None  # breakout health by session (program v2); see with_health


def build_universe(frame: DataFrame, cfg: MomentumConfig) -> Universe:
    """Everything derived once from a snapshot; the calendar is every date any index ticker has a bar."""
    missing = [t for t in INDEX_TICKERS if t not in set(frame['ticker'])]
    if missing:
        raise ValueError(f'{", ".join(missing)} missing from the snapshot: backfill and rebuild it first')
    sessions = pd.DatetimeIndex(sorted(frame.loc[frame['ticker'].isin(INDEX_TICKERS), 'date'].unique()))
    latest = frame.sort_values('date').groupby('ticker').last()
    quote_type = latest['quote_type'].dropna().to_dict()
    sectors = latest['sector'].fillna('').to_dict()
    panel = prepare_panel(frame[frame['ticker'].map(quote_type) == 'EQUITY'], sessions, cfg)

    def index_closes(ticker: str) -> DataFrame:
        rows = frame[frame['ticker'] == ticker].set_index('date').sort_index()
        return rows[['close']].reindex(sessions).ffill()

    return Universe(panel=panel, quote_type=quote_type, sectors=sectors, sessions=sessions,
                    spy=index_closes('SPY'), qqq=index_closes('QQQ'), scans=scan_all(panel, quote_type, cfg),
                    eligible=eligible_mask(panel, quote_type, cfg))


def regime_filter(u: Universe, mode: str) -> Callable[[pd.Timestamp], bool]:
    """REGIME-01 variants: both (SPY and QQQ), spy, qqq, off; program-v2 gates: health (breakout health > 0,
    needs with_health), qqq_fast (QQQ SMA10 > SMA20, both rising). Cached per day."""
    if mode == 'off':
        return lambda day: True
    if mode == 'health':
        if u.health is None:
            raise ValueError("regime 'health' needs the universe's breakout health: use with_health first")
        return lambda day: bool(u.health.get(day, np.nan) > 0)
    if mode == 'qqq_fast':
        return _cached(lambda day: qqq_fast_ok(u.qqq, day))
    a, b = {'both': (u.spy, u.qqq), 'spy': (u.spy, u.spy), 'qqq': (u.qqq, u.qqq)}[mode]
    return _cached(lambda day: regime_ok(a, b, day))


def _cached(gate: Callable[[pd.Timestamp], bool]) -> Callable[[pd.Timestamp], bool]:
    cache: dict = {}

    def ok(day: pd.Timestamp) -> bool:
        if day not in cache:
            cache[day] = gate(day)
        return cache[day]
    return ok


def _in(lo, hi, rows: DataFrame) -> DataFrame:
    return rows[(rows['date'] >= lo) & (rows['date'] <= hi)]


def find_setups(u: Universe, cfg: MomentumConfig, lo, hi) -> tuple[list[Setup], dict]:
    """Daily watchlists (≤ 50 setups) over the segment's signal days, plus the funnel counts."""
    rows = _in(lo, hi, u.scans)
    rows = rows[(rows['rs_max'] >= cfg.rs_min) & (rows['adr20'] >= cfg.adr_min)]  # u may be scanned looser
    setups, funnel = [], {'scan_rows': len(rows), 'setups': 0, 'watchlist': 0}
    for day, day_rows in rows.groupby('date'):
        found, reasons = [], {}
        for row in day_rows.itertuples():
            bars = u.panel[row.ticker]
            setup, why = detect_setup(bars, bars.index.get_loc(day), row.rs_max, cfg, row.ticker)
            if setup is None:
                reasons[row.ticker] = why
            else:
                found.append(setup)
        watch, _ = build_watchlist(day_rows, found, cfg, reasons)
        keep = set(watch['ticker'])
        funnel['setups'] += len(found)
        funnel['watchlist'] += len(keep)
        setups += [s for s in found if s.ticker in keep]
    return setups, funnel


SEARCH_WORKERS = 4  # forked processes share the universe copy-on-write; ~3 GB each at most on real data
_FORKED: Universe | None = None


def _find_in_child(request: tuple) -> list[Setup]:
    return find_setups(_FORKED, *request)[0]


def find_setups_many(u: Universe, requests: list[tuple], workers: int = SEARCH_WORKERS) -> list[list[Setup]]:
    """find_setups(u, cfg, lo, hi)[0] for each (cfg, lo, hi) request, in forked processes when workers > 1.
    Setup search dominates run time (minutes per sample pass); simulation takes seconds."""
    if workers <= 1 or len(requests) <= 1:
        return [find_setups(u, *r)[0] for r in requests]
    global _FORKED
    _FORKED = u
    try:
        with ProcessPoolExecutor(min(workers, len(requests)), mp_context=multiprocessing.get_context('fork')) as pool:
            return list(pool.map(_find_in_child, requests))
    finally:
        _FORKED = None


MinuteLookup = Callable[[str, pd.Timestamp], DataFrame | None]


def _entry_minutes(bars: DataFrame, s: Setup, stop_mode: str, minutes: MinuteLookup | None) -> DataFrame | None:
    t = bars.index.get_loc(s.t)
    if stop_mode != 'minute' or minutes is None or t + 1 >= len(bars):
        return None
    return minutes(s.ticker, bars.index[t + 1])


def simulate_all(setups: list[Setup], panel: dict[str, DataFrame], cfg: MomentumConfig, *, stop_mode: str = 'open',
                 cost_mult: float = 1.0, regime: Callable[[pd.Timestamp], bool],
                 minutes: MinuteLookup | None = None) -> Pairs:
    """One trade per setup that enters; a setup_id triggers once and a name is not re-entered while held."""
    busy_until, used, out = {}, set(), []
    for s in sorted(setups, key=lambda s: (s.t, -s.score, s.ticker)):
        if s.setup_id in used or busy_until.get(s.ticker, pd.Timestamp.min) > s.t or not regime(s.t):
            continue
        bars = panel[s.ticker]
        trade = simulate_trade(bars, s, cfg, stop_mode=stop_mode, cost_mult=cost_mult,
                               minutes=_entry_minutes(bars, s, stop_mode, minutes))
        if trade is not None:
            used.add(s.setup_id)
            busy_until[s.ticker] = trade.exits[-1][0]
            out.append((s, trade))
    return out


def with_health(u: Universe, cfg: MomentumConfig, lo, hi, minutes: MinuteLookup | None) -> Universe:
    """`u` with breakout health over sessions lo..hi: B0 setups (`cfg`), no index gate, only trades entered on
    matching 1-minute bars — the daily proxy stops most entries on day one and would read every market as bad."""
    setups = find_setups(u, cfg, lo, hi)[0]
    pairs = [(s, t) for s, t in simulate_all(setups, u.panel, cfg, stop_mode='minute', regime=lambda day: True,
                                             minutes=minutes) if t.entry_basis == 'minute']
    sessions = u.sessions[(u.sessions >= lo) & (u.sessions <= hi)]
    return dataclasses.replace(u, health=breakout_health(pairs, sessions))


def control_setups(u: Universe, signals: dict[str, list[int]], window: int, cfg: MomentumConfig, lo, hi) -> list[Setup]:
    """Control signals inside the segment, with a full pivot window, on SCAN-eligible days."""
    out = []
    for ticker, positions in signals.items():
        bars = u.panel[ticker]
        for t in positions:
            day = bars.index[t]
            if t < window - 1 or not lo <= day <= hi:
                continue
            if not bool(u.eligible.at[day, ticker]):
                continue
            out.append(control_setup(bars, t, ticker, window, cfg))
    return out


META_COLUMNS = ['ticker', 'entry_date', 'adr20', 'cost_side', 'signal_date', 'hold_days', 'same_day_stop',
                'entry_basis']


def _trade_meta(s: Setup, t: Trade) -> dict:
    first = t.exits[0]
    same_day_stop = first[0] == t.entry_date and first[3] == 'stop'
    return {'ticker': t.ticker, 'entry_date': t.entry_date, 'adr20': s.adr20, 'cost_side': t.cost_side,
            'signal_date': t.signal_date, 'hold_days': len(t.marks), 'same_day_stop': same_day_stop,
            'entry_basis': t.entry_basis}


def r_frame(pairs: Pairs, segs: dict, segment: str, u: Universe) -> DataFrame:
    """Segment trades with grouping columns: year, regime, sector, ADR bucket, liquidity tier, holding days."""
    r = assign_segment([t for _, t in pairs], {segment: segs[segment]})
    meta = pd.DataFrame([_trade_meta(s, t) for s, t in pairs], columns=META_COLUMNS)
    r = r.merge(meta, on=['ticker', 'entry_date'], how='left')
    both = regime_filter(u, 'both')
    r['entry_date'] = pd.to_datetime(r['entry_date'])  # keeps the datetime dtype when there are no trades
    r['year'] = r['entry_date'].dt.year
    r['regime'] = [('on' if both(d) else 'off') for d in r['signal_date']]
    r['sector'] = r['ticker'].map(u.sectors).fillna('')
    r['adr_bucket'] = pd.cut(r['adr20'], ADR_BINS).astype(str)
    r['liquidity'] = (r['cost_side'].astype(float) * 1e4).round().astype(int).astype(str) + 'bp'
    return r


def _ratio(num: float, den: float) -> float:
    return float(num / den) if den > 0 else np.nan


def _mean(values: pd.Series) -> float:
    return float(values.mean()) if len(values) else np.nan


def trade_metrics(r: DataFrame) -> dict:
    """RESEARCH-04 trade statistics in R."""
    r_net = r['r_net'].astype(float)
    wins, losses = r_net[r_net > 0], r_net[r_net <= 0]
    top = r_net.nlargest(int(np.ceil(len(r) * 0.05))).sum()  # top 5% of trades, at least one
    return {'win_rate': _ratio(len(wins), len(r)), 'avg_win_r': _mean(wins), 'avg_loss_r': _mean(losses),
            'profit_factor': _ratio(wins.sum(), -losses.sum()), 'top5pct_share': _ratio(top, r_net.sum()),
            'avg_hold_days': _mean(r['hold_days']), 'open_at_end': int(r['open_at_end'].sum()),
            'same_day_stop': _mean(r['same_day_stop']),  # entry-day stop share
            'minute_share': _mean(r['entry_basis'] == 'minute')}  # entry day resolved from minute bars


def equity_metrics(equity: pd.Series) -> dict:
    """CAGR, max drawdown, Sharpe and Sortino (risk-free 0, daily returns × √252), Calmar."""
    rets = equity.pct_change().dropna()
    years = len(equity) / TRADING_DAYS
    cagr = float((equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1) if len(equity) > 1 else np.nan
    max_dd = float((equity / equity.cummax() - 1).min()) if len(equity) else np.nan
    sd, down = rets.std(), rets[rets < 0].std()
    return {'cagr': cagr, 'max_dd': max_dd,
            'sharpe': float(rets.mean() / sd * np.sqrt(TRADING_DAYS)) if sd > 0 else np.nan,
            'sortino': float(rets.mean() / down * np.sqrt(TRADING_DAYS)) if down > 0 else np.nan,
            'calmar': float(cagr / -max_dd) if max_dd < 0 else np.nan}


def _rule(pairs: Pairs, segs, segment, u, registry) -> dict:
    r = r_frame(pairs, segs, segment, u)
    return {'pairs': pairs, 'r': r, 'boot': block_bootstrap(r, registry['n_boot'], registry['seed']),
            'metrics': trade_metrics(r)}


def _control_setups(name: str, u: Universe, cfg, lo, hi) -> list[Setup] | None:
    if name.startswith('donchian_'):
        n = int(name.split('_')[1])
        return control_setups(u, donchian_signals(u.panel, n), n, cfg, lo, hi)
    if name == 'rs_trend':
        return control_setups(u, rs_trend_signals(u.panel, _in(lo, hi, u.scans)), RS_TREND_WINDOW, cfg, lo, hi)
    return None  # portfolio-level benchmark


def _benchmarks(u: Universe, lo, hi) -> dict:
    spy = u.spy['close'].loc[lo:hi]
    return {'spy_buy_hold': equity_metrics(spy),
            'cash': equity_metrics(pd.Series(1.0, index=spy.index))}


def _portfolio(pairs: Pairs, u: Universe, lo, hi) -> dict:
    by_day: dict = {}
    for s, t in pairs:
        by_day.setdefault(s.t.date(), []).append((s, t))
    window = u.spy.loc[lo:hi]
    result = run_portfolio(by_day, u.sectors, window, u.qqq.loc[lo:hi], PortfolioLimits(), use_regime=False)
    return {'equity': result.equity, **equity_metrics(result.equity), 'entries': result.stats['entries'],
            'freezes': result.stats['freezes'], 'skips': result.skipped['reason'].value_counts().to_dict()}


def _worst_diff(main: DataFrame, controls: list[DataFrame], registry) -> dict:
    diffs = [paired_diff(main, c, registry['n_boot'], registry['seed']) for c in controls]
    valid = [d for d in diffs if not np.isnan(d['mean'])]
    return min(valid, key=lambda d: d['mean']) if valid else {'mean': np.nan, 'lo95': np.nan, 'hi95': np.nan}


def rule_pairs(u: Universe, cfg: MomentumConfig, registry: dict, lo, hi,
               minutes: MinuteLookup | None = None) -> tuple[dict[str, Pairs], dict, list[Setup]]:
    """Trades of every registered signal-level rule over signal days lo..hi, plus the SETUP funnel.
    Controls share the main rule's regime filter and entry mode, so paired differences compare like with like."""
    setups, funnel = find_setups(u, cfg, lo, hi)
    main = registry['main']
    mode, regime = main['stop_mode'], main.get('regime', 'both')
    main_regime = regime_filter(u, regime)
    pairs = {'main': simulate_all(setups, u.panel, cfg, stop_mode=mode, regime=main_regime, minutes=minutes)}
    if 2 in registry['cost_mult']:
        pairs['main_cost2x'] = simulate_all(setups, u.panel, cfg, stop_mode=mode, cost_mult=2.0, regime=main_regime,
                                            minutes=minutes)
    for name in registry['controls']:
        control = _control_setups(name, u, cfg, lo, hi)
        if control is not None:
            pairs[name] = simulate_all(control, u.panel, cfg, stop_mode=mode, regime=main_regime, minutes=minutes)
    for name, spec in registry.get('ablations', {}).items():
        cfg_a = dataclasses.replace(cfg, **spec.get('config', {}))
        pairs[name] = simulate_all(setups, u.panel, cfg_a, stop_mode=spec.get('stop_mode', mode),
                                   regime=regime_filter(u, spec.get('regime', regime)), minutes=minutes)
    return pairs, funnel, setups


def run_segment(u: Universe, segs: dict, segment: str, cfg: MomentumConfig, registry: dict,
                minutes: MinuteLookup | None = None) -> dict:
    """All registered rules on one segment; signal days are the segment's sessions."""
    lo, hi = segs[segment]
    pairs, funnel, _ = rule_pairs(u, cfg, registry, lo, hi, minutes)
    rules = {name: _rule(p, segs, segment, u, registry) for name, p in pairs.items()}
    donchians = [rules[n]['r'] for n in rules if n.startswith('donchian_')]
    paired = {'vs_donchian': _worst_diff(rules['main']['r'], donchians, registry),
              'vs_rs_trend': _worst_diff(rules['main']['r'], [rules['rs_trend']['r']] if 'rs_trend' in rules else [],
                                         registry)}
    matched = matched_controls([t for _, t in rules['main']['pairs']], u.panel, _in(lo, hi, u.scans), cfg)
    cost2x = rules.get('main_cost2x', {'boot': {'mean': np.nan}})['boot']
    return {'rules': rules, 'funnel': funnel, 'paired': paired, 'matched': matched,
            'portfolio': {'main': _portfolio(rules['main']['pairs'], u, lo, hi)},
            'benchmarks': _benchmarks(u, lo, hi),
            'veto': veto(rules['main']['boot'], cost2x, paired['vs_donchian'], paired['vs_rs_trend'])}


def fallback_count(result: dict, registry: dict) -> int:
    """Trades of minute-mode rules whose entry day was not resolved from matching minute bars."""
    main_mode = registry['main'].get('stop_mode', 'open')
    ablations = registry.get('ablations', {})
    total = 0
    for name, rule in result['rules'].items():
        if ablations.get(name, {}).get('stop_mode', main_mode) == 'minute':
            total += int((rule['r']['entry_basis'] != 'minute').sum())
    return total


GROUP_BY = ('year', 'regime', 'sector', 'adr_bucket', 'liquidity')


def _group_rows(r: DataFrame, by: str) -> list[dict]:
    rows = []
    for key, g in r.groupby(by):
        rows.append({by: str(key), 'trades': int(len(g)), 'mean_r': float(g['r_net'].mean()),
                     'win_rate': float((g['r_net'] > 0).mean())})
    return rows


def summarise(result: dict) -> dict:
    """JSON-able summary for report rendering."""
    r = result['rules']['main']['r']
    groups = {by: _group_rows(r, by) for by in GROUP_BY}
    matched = result['matched']
    portfolio = {k: {m: v for m, v in p.items() if m not in ('equity', 'skips')} | {'skips': str(p['skips'])}
                 for k, p in result['portfolio'].items()}
    return {'funnel': result['funnel'],
            'rules': {k: {'boot': v['boot'], 'metrics': v['metrics']} for k, v in result['rules'].items()},
            'paired': result['paired'], 'portfolio': portfolio, 'benchmarks': result['benchmarks'], 'groups': groups,
            'matched': {'trades': int(len(matched)), 'mean_r': float(matched['r_net'].mean()) if len(matched)
                        else float('nan')},
            'veto': result['veto']}
