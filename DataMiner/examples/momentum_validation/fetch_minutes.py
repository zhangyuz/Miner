"""Buy the 1-minute bars of every entry day the registered rules need, within a budget (Databento XNAS.ITCH).

    python fetch_minutes.py --snapshot ~/miner-data/momentum/snapshot-<hash>.parquet            # free estimate
    python fetch_minutes.py --snapshot ... --buy --budget 20                                     # buy
    python fetch_minutes.py --snapshot ... --program program.yaml [--buy --budget 15]            # research program
With --program the days are exactly those the development run asks for (it is run with recording sources), plus
every grid point's entry days in the holdout window; nothing about results is printed.
Rules are simulated over sample_start..end only to find entry days; no statistics are computed or printed.
Rounds repeat until no entry day is missing, since minute-resolved trades change which later setups are tried.
The API key is read from DATABENTO_API_KEY or ~/.config/databento/key and is never printed.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import pandas as pd
import yaml

from dataminer.momentum import MomentumConfig, read_snapshot, segments
from dataminer.momentum._minute import (DATA_START, BudgetExceeded, MinuteSource, MinuteStore, VenueDaily, estimate, fetch,
                                       fetch_venue_daily, plan_requests, volume_profile)
from dataminer.momentum._minute import merge_wants
from dataminer.momentum._program import load_program, trade_table
from dataminer.momentum._program_run import develop, scan_config
from dataminer.momentum._research import build_universe, rule_pairs

HERE = Path(__file__).resolve().parent
KEY_FILE = Path.home() / '.config' / 'databento' / 'key'
MAX_ROUNDS = 5


def client():
    import databento
    key = os.environ.get('DATABENTO_API_KEY') or KEY_FILE.read_text().strip()
    return databento.Historical(key)


def _venue_round(vendor, venue, tickers, sessions, args, spent) -> float:
    """Daily venue volume (RVOL baseline) for every setup ticker, from 45 days before the sample or DATA_START."""
    start = max(DATA_START, (sessions[0] - pd.Timedelta(days=45)).date())  # vendor history begins at DATA_START
    missing = sorted(set(tickers) - venue.requested())
    print(f'venue daily: {len(missing)} new symbols', flush=True)
    if not missing or not args.buy:
        return 0.0
    return fetch_venue_daily(vendor, missing, start, sessions[-1].date(), venue, budget=args.budget - spent)


def _program_wants(program, frame, store, venue) -> tuple[dict, set[str], object]:
    """Entry days the development run and the holdout window ask for; the tickers traded; the universe."""
    minutes, sources = MinuteSource(store), []

    def minutes_for(fold):
        source = MinuteSource(store, venue=venue,
                              profile=volume_profile(store, program.folds.train_start, fold.cutoff.date()))
        sources.append(source)
        return source

    _, tables = develop(program, frame, minutes, minutes_for)
    universe = build_universe(frame, scan_config(program))
    hold = MinuteSource(store)
    lo, hi = (pd.Timestamp(d) for d in program.holdout)
    held = trade_table(program, universe, hold, lo, hi)
    tickers = set(held['ticker']).union(*(set(t['ticker']) for t in tables.values() if len(t)))
    return merge_wants(minutes, hold, *sources), tickers, universe


def program_main(args) -> int:
    program, frame = load_program(args.program), read_snapshot(args.snapshot)
    store, venue, vendor, spent = MinuteStore(args.minutes), VenueDaily(args.minutes), client(), 0.0
    for round_no in range(1, MAX_ROUNDS + 1):
        wants, tickers, universe = _program_wants(program, frame, store, venue)
        sessions = universe.sessions[universe.sessions >= pd.Timestamp(program.folds.train_start)]
        spent += _venue_round(vendor, venue, sorted(tickers), sessions, args, spent)
        plan = plan_requests(wants, store)
        costs = estimate(vendor, plan)
        total = sum(c for c in costs.values() if c is not None)
        print(f'round {round_no}: {len(plan)} days, {sum(map(len, plan.values()))} ticker-days, '
              f'estimated ${total:.2f}; spent so far ${spent:.2f}', flush=True)
        if not plan or not args.buy:
            return 0
        try:
            spent += fetch(vendor, plan, store, budget=args.budget - spent, costs=costs)
        except BudgetExceeded as refused:
            print(f'refused: {refused}', file=sys.stderr)
            return 2
    print(f'still missing after {MAX_ROUNDS} rounds', file=sys.stderr)
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--snapshot', type=Path, required=True)
    parser.add_argument('--registry', type=Path, default=HERE / 'experiments.yaml')
    parser.add_argument('--minutes', type=Path, default=Path.home() / 'miner-data' / 'minute')
    parser.add_argument('--buy', action='store_true')
    parser.add_argument('--budget', type=float, default=0.0, help='USD cap for this invocation')
    parser.add_argument('--program', type=Path, help='research-program registry (program.yaml)')
    args = parser.parse_args()
    if args.program:
        return program_main(args)
    registry, cfg = yaml.safe_load(args.registry.read_text()), MomentumConfig()
    universe = build_universe(read_snapshot(args.snapshot), cfg)
    sessions = universe.sessions[universe.sessions >= pd.Timestamp(registry['sample_start'])]
    store, venue, vendor, spent = MinuteStore(args.minutes), VenueDaily(args.minutes), client(), 0.0
    train = segments(universe.sessions, start=sessions[0])['train']
    profile = volume_profile(store, train[0].date(), train[1].date()) if any(store.dir.glob('*.parquet')) else None
    for round_no in range(1, MAX_ROUNDS + 1):
        source = MinuteSource(store, venue=venue, profile=profile)
        _, _, setups = rule_pairs(universe, cfg, registry, sessions[0], sessions[-1], source)
        spent += _venue_round(vendor, venue, sorted({s.ticker for s in setups}), sessions, args, spent)
        plan = plan_requests(source.wants, store)
        costs = estimate(vendor, plan)
        total = sum(c for c in costs.values() if c is not None)
        print(f'round {round_no}: {len(plan)} days, {sum(map(len, plan.values()))} ticker-days, '
              f'estimated ${total:.2f}; spent so far ${spent:.2f}', flush=True)
        if not plan or not args.buy:
            return 0
        try:
            spent += fetch(vendor, plan, store, budget=args.budget - spent, costs=costs)
        except BudgetExceeded as refused:
            print(f'refused: {refused}', file=sys.stderr)
            return 2
    print(f'still missing after {MAX_ROUNDS} rounds', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
